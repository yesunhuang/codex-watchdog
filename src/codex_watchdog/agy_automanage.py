"""Small opt-in workspace observer; exact native sessions use existing workers.

The vendor index is read-only and paged. This state is local, versioned and
indexed; failed/crash-left activation claims never cause another native call.
"""
from contextlib import ExitStack,contextmanager
import json
import os
from pathlib import Path
import sqlite3
import threading
import time
import uuid

from .agent_dispatch import AgentUnavailable
from .agy_catalog import vendor_session,reserve_session,register,exact_uuid
from .agy_headless import HeadlessBackend,write_new
from .agy_native import process_identity,sha,MODEL
from .agy_queue import encoded
from .agy_workspace import WorkspaceNative
from .agy_workspace_authority import consent,require
from .antigravity_hook import safe_path,read_json
from .antigravity_windows import private_path
from .storage import FileLock,InstructionStore


class WorkspaceIdentityNative(WorkspaceNative):
    def parse_result(self,stdout,stderr,returncode,session,*,expected_model=MODEL,allow_vendor_default=False):
        if allow_vendor_default:
            raise AgentUnavailable('headless_coding_attempt_model_not_authorized')
        from .agy_native import parse_capture
        result=parse_capture(stdout,stderr,returncode,expected_session=session,cwd=self.cwd,
            expected_permission_mode='request-review',expected_model=expected_model)
        if result['outcome']=='completed':result['coding_tools']=[]  # The text parser rejected every tool event.
        return result


def native(value,*,identity_only=False):
    kind=WorkspaceIdentityNative if identity_only else WorkspaceNative
    child=kind(Path(value['executable']),value['executable_sha256'],
        value['configuration_sha256'],Path(value['root']['path']),value['grant'])
    # No automatic discovery/activation path may force-terminate native writers.
    child.terminate_owned_child=False
    return child


@contextmanager
def database(control):
    path=safe_path(control/'sessions.sqlite3')
    if path.exists() and (not private_path(path) or path.stat().st_nlink!=1):
        raise AgentUnavailable('headless_workspace_auto_state_untrusted')
    db=sqlite3.connect(path,timeout=.1)
    try:
        version=db.execute('PRAGMA user_version').fetchone()[0]
        if version not in (0,1):raise AgentUnavailable('headless_workspace_auto_state_version')
        with db:
            db.execute('CREATE TABLE IF NOT EXISTS sessions(cid TEXT PRIMARY KEY,state TEXT NOT NULL,touched REAL NOT NULL,payload TEXT NOT NULL)')
            db.execute('CREATE INDEX IF NOT EXISTS sessions_state ON sessions(state,touched,cid)')
            db.execute('CREATE TABLE IF NOT EXISTS metadata(key TEXT PRIMARY KEY,value TEXT NOT NULL)')
            db.execute('PRAGMA user_version=1')
        yield db
    finally:db.close()


def save(control,cid,state,value):
    with database(control) as db,db:
        db.execute('INSERT OR REPLACE INTO sessions VALUES(?,?,?,?)',(cid,state,time.time(),encoded(value)))


def current_native_owner(session,child):
    """Read the sole native kernel holder, never process-name/history guessing."""
    from .agy_presence import busy,presence_path
    from .agy_enrollment import interactive_owner
    if os.name!='nt':raise AgentUnavailable('headless_workspace_discovery_windows_only')
    if not busy(session):return None
    from .writer_process import windows_resource_identity
    pid,birth=windows_resource_identity(presence_path(session))
    expected=process_identity(pid)
    if expected['birth']!=str(birth):raise AgentUnavailable('headless_discovery_native_birth_changed')
    return interactive_owner(session,child,expected)


def observe(control,value,*,vendor_database=None,limit=8):
    from .agy_discovery_index import watermark,page
    from .agy_enrollment import enroll_existing
    vendor_database=vendor_database or Path.home()/'.gemini/antigravity-cli/conversation_summaries.db'
    with database(control) as db:
        row=db.execute("SELECT value FROM metadata WHERE key='cursor'").fetchone()
        cursor=json.loads(row[0]) if row else value['initial_watermark']
        row=db.execute("SELECT value FROM metadata WHERE key='upper'").fetchone()
        upper=json.loads(row[0]) if row else watermark(vendor_database)
    rows=page(vendor_database,cursor,upper,limit)
    outcomes=[]
    for row in rows:
        cid=row['conversation_id'];cursor=row['cursor']
        try:
            exact_uuid(cid)
            with database(control) as db:
                if db.execute('SELECT 1 FROM sessions WHERE cid=?',(cid,)).fetchone():continue
            vendor_session(cid,Path(value['root']['path']),database=vendor_database)
            child=native(value);holder=current_native_owner(cid,child)
            if holder is None:continue  # No proof of local origin; a later real reopen may qualify.
            runtime=control/'targets'/cid
            # Claim before enrollment. Crash-left enrollment is terminal locally;
            # no reservation, unknown file or existing target is overwritten.
            item=dict(runtime=str(runtime),discovered_native_process=holder,discovered_at=time.time())
            save(control,cid,'enrolling',item)
            binding=enroll_existing(runtime,Path(value['root']['path']),child,cid,
                version=value['cli_version'],expected_native=holder,grant=value['grant'])
            register(HeadlessBackend(runtime))
            item.update(target=binding['target'],route_request_id=str(uuid.uuid4()))
            save(control,cid,'waiting',item)
            outcomes.append(dict(session=cid,status='enrolled_waiting_for_native_exit'))
        except Exception as error:
            from .agy_catalog import reason
            with database(control) as db:
                claimed=db.execute('SELECT state,payload FROM sessions WHERE cid=?',(cid,)).fetchone()
            if claimed and claimed[0]=='enrolling':save(control,cid,'enrollment_uncertain',json.loads(claimed[1]))
            outcomes.append(dict(session=cid,status='excluded',reason=reason(error)))
    # Completing an empty/filtered finite page still advances to its upper bound.
    if len(rows)<limit:cursor=upper
    with database(control) as db,db:
        db.execute("INSERT OR REPLACE INTO metadata VALUES('cursor',?)",(encoded(cursor),))
        if cursor>=upper:db.execute("DELETE FROM metadata WHERE key='upper'")
        else:db.execute("INSERT OR REPLACE INTO metadata VALUES('upper',?)",(encoded(upper),))
    return outcomes


def activate(control,value,cid,item):
    """Fresh identity handshake, not a copied per-session native coding proof."""
    from .agy_presence import busy
    from .agy_coding_grant import basis
    backend=HeadlessBackend(Path(item['runtime']));child=native(value,identity_only=True)
    with ExitStack() as locks:
        for path in (reserve_session(backend.binding),backend.directory/'worker.lock',backend.directory/'admission.lock'):
            locks.enter_context(FileLock(path))
        consent(control);backend._check_paths();child.preflight()
        if busy(cid) or not vendor_session(cid,child.cwd)['idle']:
            return dict(status='waiting')
        old=item['discovered_native_process']
        try:
            if process_identity(old['pid'])==old:return dict(status='waiting')
        except AgentUnavailable as error:
            if str(error)!='headless_process_unavailable':raise
        before=vendor_session(cid,child.cwd);nonce='WATCHDOG_WORKSPACE_IDENTITY_'+uuid.uuid4().hex
        claim=dict(schema_version=1,target=backend.target.to_dict(),at=time.time(),nonce=nonce,
            native_before=before,old_native_process=old,automatic_retry=False)
        with FileLock(control/'control.lock'):
            consent(control)
            write_new(backend.directory/'workspace-activation.claim.json',claim)
            save(control,cid,'activating',item)
        def before_feed(process):
            consent(control);backend._check_paths()
            write_new(backend.directory/'workspace-activation.process.json',process)
        def capture(value):write_new(backend.directory/'workspace-activation.capture.json',value)
        result=child.run('This is the explicit workspace opt-in identity handshake for this exact existing session. '
            'Use no tools, make no file or Git changes. Reply with exactly '+nonce,session=cid,
            before_feed=before_feed,capture_sink=capture)
        write_new(backend.directory/'workspace-activation.result.json',result)
        if (result.get('outcome')!='completed' or result.get('response','').strip()!=nonce
                or result.get('coding_tools')!=[] or result.get('native_user_step_index',-1)<before['step_count']):
            raise AgentUnavailable('headless_workspace_auto_handshake_uncertain_no_replay')
        receipt=dict(schema_version=1,basis=basis(backend,value['grant']),
            consent_sha256=sha((control/'consent.json').read_bytes()),qualification=value['qualification'],
            fresh_native_identity=True,coding_tools=[],repeated_per_session_code_tests=False,
            native_user_step_index=result['native_user_step_index'],native_response_step_index=result['native_response_step_index'],
            stdout_sha256=result['stdout_sha256'],stderr_sha256=result['stderr_sha256'],model=result.get('model'),at=time.time())
        write_new(backend.directory/'workspace-activation.json',receipt)
        previous=backend.binding_path.read_bytes()
        with (backend.directory/'binding.before-workspace-activation.json').open('xb') as stream:stream.write(previous)
        marker=dict(control=str(control),consent_sha256=receipt['consent_sha256'],
            activation_sha256=sha((backend.directory/'workspace-activation.json').read_bytes()))
        InstructionStore._atomic_json(backend.binding_path,dict(backend.binding,workspace_auto_acceptance=marker))
        register(HeadlessBackend(backend.runtime),previous_binding_sha256=sha(previous))
        require(HeadlessBackend(backend.runtime))
        save(control,cid,'ready',item)
        return dict(status='ready',session=cid)


class WorkspaceObserver:
    def __init__(self,control):
        self.control=safe_path(control);self.stop=threading.Event();self.jobs={};self.workers={};self.provider_retry_after=0

    def _activate(self,value,cid,item):
        try:activate(self.control,value,cid,item)
        except Exception as error:
            from .agy_catalog import reason
            item=dict(item,reason=reason(error))
            claimed=(Path(item['runtime'])/'agy-headless/workspace-activation.claim.json').exists()
            save(self.control,cid,'activation_uncertain' if claimed else 'waiting',item)

    def _worker(self,cid,item):
        from .agy_commands import services,monitor
        backend=HeadlessBackend(Path(item['runtime']))
        self.workers[cid]['backend']=backend
        try:
            notifier,relay,poller=services(backend)
            monitor(backend,notifier,relay,poller,poll_seconds=3)
        except Exception as error:
            from .agy_catalog import reason
            self.workers[cid]['error']=reason(error)

    def tick(self):
        value=consent(self.control)
        (self.control/'targets').mkdir(mode=0o700,exist_ok=True)
        if not private_path(self.control/'targets'):raise AgentUnavailable('headless_workspace_auto_targets_untrusted')
        try:outcomes=observe(self.control,value)
        except Exception as error:
            from .agy_catalog import reason
            outcomes=[dict(status='vendor_index_unavailable',reason=reason(error))]
        # Each state has an indexed fair round-robin page independent of all
        # historical terminal rows. A busy/bad parent rotates after one check.
        for phase in ('waiting','ready','active'):
            with database(self.control) as db:
                rows=db.execute('SELECT cid,payload FROM sessions WHERE state=? ORDER BY touched,cid LIMIT 4',(phase,)).fetchall()
            for cid,payload in rows:
                try:item=json.loads(payload)
                except (ValueError,TypeError):
                    with database(self.control) as db,db:
                        db.execute("UPDATE sessions SET state='malformed' WHERE cid=? AND state=?",(cid,phase))
                    outcomes.append(dict(session=cid,status='malformed_state_preserved'));continue
                with database(self.control) as db,db:
                    if not db.execute('UPDATE sessions SET touched=? WHERE cid=? AND state=?',
                            (time.time(),cid,phase)).rowcount:continue
                if phase=='waiting':
                    self.jobs={key:thread for key,thread in self.jobs.items() if thread.is_alive()}
                    if cid not in self.jobs and len(self.jobs)<4:
                        job=threading.Thread(target=self._activate,args=(value,cid,item),daemon=True)
                        self.jobs[cid]=job;job.start()
                else:
                    try:
                        if phase=='ready':
                            if time.time()<max(self.provider_retry_after,item.get('route_retry_after',0)):continue
                            from .agy_local_route import bind
                            bind(HeadlessBackend(Path(item['runtime'])),value['provider']['channel'],
                                value['instruction_reference'],item['route_request_id'],expected_provider=value['provider'])
                            save(self.control,cid,'active',item)
                        if cid not in self.workers:
                            self.workers[cid]={}
                            worker=threading.Thread(target=self._worker,args=(cid,item),daemon=True)
                            self.workers[cid]['thread']=worker;worker.start()
                    except Exception as error:
                        from .agy_catalog import reason
                        if phase=='ready':
                            if getattr(error,'code',None)==429:
                                try:delay=min(300,max(1,int(error.headers.get('Retry-After','30'))))
                                except (TypeError,ValueError):delay=30
                                self.provider_retry_after=time.time()+delay
                            item['route_retry_after']=time.time()+30;save(self.control,cid,'ready',item)
                        outcomes.append(dict(session=cid,status='route_or_worker_unavailable',reason=reason(error)))
        return dict(status='observed',outcomes=outcomes,live_workers=sum(v['thread'].is_alive() for v in self.workers.values()),
            native_identity_jobs=sum(t.is_alive() for t in self.jobs.values()))

    def run(self,*,once=False,poll_seconds=3):
        if not .5<=poll_seconds<=60:raise ValueError('headless_workspace_poll_interval')
        consent(self.control)
        with FileLock(self.control/'observer.lock'):
            last=None
            try:
                while not self.stop.is_set():
                    result=self.tick()
                    if result!=last:print(encoded(result),flush=True)
                    last=result
                    if once:break
                    self.stop.wait(poll_seconds)
            finally:
                for value in self.workers.values():
                    if value.get('backend') is not None:value['backend'].stop.set()
                # No native force termination or replay on stop/disable/crash.
                for thread in list(self.jobs.values())+[value['thread'] for value in self.workers.values()]:thread.join(timeout=310)
