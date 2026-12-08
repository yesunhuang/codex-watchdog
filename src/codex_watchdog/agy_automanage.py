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
from .agy_headless import HeadlessBackend,qualify_owned_native,write_new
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


def explicitly_disabled(control):
    """An authenticated operator opt-out, never an inference from a check error."""
    state=read_json(control/'enabled.json',4096)
    if state.get('enabled') is not False:return False
    if (state.get('schema_version')!=1
            or state.get('consent_sha256')!=sha((control/'consent.json').read_bytes())):return False
    try:consent(control,enabled=False)
    except AgentUnavailable:
        # Match canonical disable(): reducing authority may use the sealed
        # owner/root/catalog proof without granting a drifted execution policy.
        from .agy_existing_native import verify_pause_authority
        verify_pause_authority(control)
    return True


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


def _canonical_notifier(backend):
    from dataclasses import replace
    from .messaging_setup import prepare_launch
    from .notifications import EnvironmentNotifier, NotificationConfig
    env = prepare_launch(backend.runtime, allow_auto=False, output=lambda text: None)
    config = NotificationConfig.from_environment(env)
    if (not config.slack_relay_configured or config.slack_reply_mode != 'poll'
            or 'slack' not in config.interactive_providers):
        raise AgentUnavailable('headless_requires_existing_slack_poll_configuration')
    config = replace(config, interactive_transport='slack')
    return EnvironmentNotifier(backend.runtime, config)


def _discover_new_session_in_index(
    control, value, verified_cid, workspace, vendor_database, *, start_cursor=None
):
    from .agy_discovery_index import page, validate_key, watermark
    cursor = list(start_cursor) if start_cursor is not None else list(value['initial_watermark'])
    validate_key(cursor)
    upper = watermark(vendor_database)
    found = False
    for _ in range(8):
        rows = page(vendor_database, cursor, upper, 64)
        if not rows:
            cursor = upper
            break
        for entry in rows:
            cursor = entry['cursor']
            if entry['conversation_id'] == verified_cid:
                found = True
        if len(rows) < 64:
            cursor = upper
            break
    with FileLock(control / 'control.lock'):
        with database(control) as db, db:
            row = db.execute("SELECT value FROM metadata WHERE key='cursor'").fetchone()
            shared = json.loads(row[0]) if row else list(value['initial_watermark'])
            if cursor > shared:
                db.execute("INSERT OR REPLACE INTO metadata VALUES('cursor',?)", (encoded(cursor),))
    vendor_cursor = vendor_session(verified_cid, workspace, database=vendor_database)
    return found, vendor_cursor


def launch_managed_session(
    control,
    *,
    request_id,
    prompt,
    model,
    effort,
    conversation=None,
    timeout=120,
    vendor_database=None,
    provider_api=None,
    notifier=None,
    native_factory=None,
    clock=time.time,
):
    """Launch a new or existing consented text-only CLI session in the canonical WatchDog lifecycle."""
    from .agy_enrollment import bind_new_text_only_session, enroll_existing_text_only
    from .agy_external_output import ExternalConsentedNative
    from .agy_local_route import bind as bind_slack_route, provider_context
    from .agy_native import exact_attempt_model, user_message
    from .agy_presence import busy as native_busy
    from .agy_session_selection import validate_selection
    from .session_routes import SessionRoutes
    from .slack_poll import SlackPollingThreadStore

    control = safe_path(control)
    value = consent(control)
    is_existing_native = value.get('schema_version') == 3 and value.get('mode') == 'existing-native'
    is_text_only = value.get('schema_version') == 2 and value.get('mode') == 'text-only'
    if not (is_text_only or is_existing_native):
        raise AgentUnavailable('headless_workspace_text_only_consent_required')
    req_id = exact_uuid(request_id)
    model, effort = validate_selection(model, effort)
    exact_attempt_model(model)
    if type(timeout) is not int or not 1 <= timeout <= 300:
        raise AgentUnavailable('headless_timeout_invalid')
    if not isinstance(prompt, str) or not prompt.strip():
        raise AgentUnavailable('headless_prompt_required')
    user_message(prompt)
    cid = exact_uuid(conversation) if conversation is not None else None
    if is_existing_native and (cid is None or cid != value.get('qualified_conversation_id')):
        raise AgentUnavailable('headless_workspace_existing_native_uuid_mismatch')

    requests_dir = control / 'requests'
    targets_dir = control / 'targets'
    requests_dir.mkdir(mode=0o700, exist_ok=True)
    targets_dir.mkdir(mode=0o700, exist_ok=True)
    if not private_path(requests_dir) or not private_path(targets_dir):
        raise AgentUnavailable('headless_workspace_auto_targets_untrusted')

    req_key = sha(req_id.encode())
    claim_path = requests_dir / (req_key + '.claim.json')
    receipt_path = requests_dir / (req_key + '.receipt.json')
    request_mode = 'existing-native' if is_existing_native else ('existing-text-only' if cid is not None else 'new-text-only')
    def duplicate_request():
        claimed = read_json(claim_path, 8192)
        expected = dict(request_id=req_id, mode=request_mode,
                        conversation_id=cid, model=model, effort=effort, prompt_sha256=sha(prompt.encode()))
        if any(claimed.get(key) != field for key, field in expected.items()):
            raise AgentUnavailable('headless_workspace_request_identity_changed')
        if receipt_path.exists():
            return dict(
                status='duplicate_suppressed',
                request_id=req_id,
                automatic_retry=False,
                prior_receipt=read_json(receipt_path, 32768),
            )
        return dict(
            status='duplicate_uncertain_suppressed',
            request_id=req_id,
            automatic_retry=False,
        )
    if claim_path.exists():
        return duplicate_request()

    ws = Path(value['root']['path'])
    vdb = vendor_database or Path.home() / '.gemini/antigravity-cli/conversation_summaries.db'
    if provider_context(control, value['provider']['channel'], api=provider_api, require_private=True) != value['provider']:
        raise AgentUnavailable('headless_slack_workspace_authorized_provider_changed')

    if native_factory is not None:
        child = native_factory(value, model=model, effort=effort, timeout=timeout, vendor_database=vdb)
    elif is_existing_native:
        from .agy_existing_native import ExistingNativeQualified
        child = ExistingNativeQualified(
            Path(value['executable']),
            value['executable_sha256'],
            value['configuration_sha256'],
            ws,
            expected_workspace_identity=value['root'],
            expected_context_sha256=value['workspace_context_sha256'],
            native_policy=value['native_policy'],
            timeout=timeout,
            vendor_database=vdb,
        )
    else:
        child = ExternalConsentedNative(
            Path(value['executable']),
            value['executable_sha256'],
            value['configuration_sha256'],
            ws,
            expected_workspace_identity=value['root'],
            expected_context_sha256=value['workspace_context_sha256'],
            effort=effort,
            timeout=timeout,
            configuration_version=3,
            vendor_database=vdb,
        )
    child.terminate_owned_child = False
    child.preflight()
    qualify_owned_native(child)
    consent_sha = sha((control / 'consent.json').read_bytes())

    if cid is not None:
        target_runtime = targets_dir / cid
        already_enrolled = (target_runtime / 'agy-headless' / 'binding.json').exists()
        if already_enrolled:
            backend = HeadlessBackend(target_runtime)
            require(backend)
            backend._check_paths()
            if backend.binding['model'] != model or backend.binding['effort'] != effort:
                raise AgentUnavailable('headless_existing_enrollment_binding_changed')
        elif is_existing_native:
            raise AgentUnavailable('headless_existing_native_target_not_migrated')
        else:
            if native_busy(cid):
                save(
                    control,
                    cid,
                    'held_native_writer_unsupported',
                    dict(
                        reason='headless_native_conversation_already_open',
                        at=float(clock()),
                        workspace=value['root'],
                    ),
                )
                raise AgentUnavailable('headless_native_conversation_already_open')
            vendor_session(cid, ws, database=vdb)
            enroll_existing_text_only(
                target_runtime,
                ws,
                child,
                cid,
                version=value['cli_version'],
                model=model,
                effort=effort,
                workspace_context_sha256=value['workspace_context_sha256'],
                vendor_database=vdb,
                workspace_auto_acceptance=dict(control=str(control), consent_sha256=consent_sha),
            )
            backend = HeadlessBackend(target_runtime)
            register(backend)
        if native_factory is not None:
            backend.native = child
        elif vendor_database is not None and hasattr(backend.native, 'vendor_database'):
            backend.native.vendor_database = vdb

        routes = SessionRoutes(SlackPollingThreadStore(backend.runtime), scope=value['provider']['scope'])
        existing_destination = routes.destination(backend.target)
        if existing_destination is None:
            bind_slack_route(
                backend,
                value['provider']['channel'],
                value['instruction_reference'],
                str(uuid.uuid4()),
                api=provider_api,
                expected_provider=value['provider'],
                require_private=True,
            )
        elif existing_destination != value['provider']['channel']:
            raise AgentUnavailable('headless_slack_workspace_authorized_provider_changed')

        active_notifier = notifier if notifier is not None else _canonical_notifier(backend)
        from .agy_handoff import paused as handoff_paused
        with backend.own_worker():
            with FileLock(control / 'control.lock'), FileLock(backend.directory / 'admission.lock'):
                consent(control)
                require(backend)
                if claim_path.exists():
                    return duplicate_request()
                if handoff_paused(backend):
                    raise AgentUnavailable('headless_handoff_paused')
                backend.available(backend.target, for_admission=True)
                if backend.queue.has_pending():
                    raise AgentUnavailable('headless_existing_session_fifo_not_empty')
                write_new(
                    claim_path,
                    dict(
                        schema_version=1,
                        request_id=req_id,
                        mode=request_mode,
                        conversation_id=cid,
                        model=model,
                        effort=effort,
                        target=backend.target.to_dict(),
                        prompt_sha256=sha(prompt.encode()),
                        at=float(clock()),
                        automatic_retry=False,
                    ),
                )
                if backend.queue.enqueue(req_id, prompt, 'bootstrap') != 'enqueued':
                    raise AgentUnavailable('headless_existing_session_fifo_already_recorded')
            work_result = backend.work_once(active_notifier)
        if work_result.get('input_id') != req_id:
            raise AgentUnavailable('headless_existing_session_work_mismatch')
        save(
            control,
            cid,
            'active',
            dict(
                runtime=str(target_runtime),
                target=backend.target.to_dict(),
                model=model,
                effort=effort,
                mode='existing-native' if is_existing_native else 'text-only',
                updated_at=float(clock()),
            ),
        )
        receipt_status = (
            'delivery_withheld_no_notification'
            if work_result.get('delivery_withheld')
            else work_result.get('outcome', work_result.get('status', 'unknown'))
        )
        receipt = dict(
            schema_version=1,
            status=receipt_status,
            mode=request_mode,
            request_id=req_id,
            conversation_id=cid,
            target=backend.target.to_dict(),
            runtime=str(target_runtime),
            model=model,
            effort=effort,
            work_result=work_result,
            at=float(clock()),
            automatic_retry=False,
        )
        write_new(receipt_path, receipt)
        return receipt

    from .agy_discovery_index import watermark as index_watermark
    pre_launch_watermark = index_watermark(vdb)
    generation = str(uuid.uuid4())
    with FileLock(control / 'control.lock'):
        consent(control)
        if claim_path.exists():
            return duplicate_request()
        write_new(
            claim_path,
            dict(
                schema_version=1,
                request_id=req_id,
                mode='new-text-only',
                conversation_id=None,
                generation=generation,
                controller=process_identity(os.getpid()),
                pre_launch_watermark=pre_launch_watermark,
                model=model,
                effort=effort,
                prompt_sha256=sha(prompt.encode()),
                at=float(clock()),
                automatic_retry=False,
            ),
        )

    process_path = requests_dir / (req_key + '.process.json')

    def before_feed(process):
        consent(control)
        proof = qualify_owned_native(child, child=process)
        if proof is not None:
            write_new(requests_dir / (req_key + '.darwin.json'), proof)
        write_new(process_path, process)

    from .agy_headless import TEXT_INPUT_PREFIX
    native_result = child.run(TEXT_INPUT_PREFIX + prompt, session=None, before_feed=before_feed, expected_model=model)
    verified_cid = native_result.get('conversation_id')
    valid_cid = False
    if isinstance(verified_cid, str):
        try:
            valid_cid = exact_uuid(verified_cid) == verified_cid
        except AgentUnavailable:
            valid_cid = False
    if (
        native_result.get('outcome') != 'completed'
        or not valid_cid
        or native_result.get('model') != model
        or native_result.get('permission_mode') != 'strict'
        or not isinstance(native_result.get('response'), str)
        or not native_result['response'].strip()
    ):
        receipt = dict(
            schema_version=1,
            status='native_failed_no_notification',
            mode='new-text-only',
            request_id=req_id,
            conversation_id=verified_cid if valid_cid else None,
            outcome=native_result.get('outcome'),
            model=model,
            effort=effort,
            notification_attempted=False,
            at=float(clock()),
            automatic_retry=False,
        )
        write_new(receipt_path, receipt)
        return receipt

    found_in_index, vendor_cursor = _discover_new_session_in_index(
        control, value, verified_cid, ws, vdb, start_cursor=pre_launch_watermark
    )
    if not found_in_index:
        receipt = dict(
            schema_version=1,
            status='discovery_unverified_no_notification',
            mode='new-text-only',
            request_id=req_id,
            conversation_id=verified_cid,
            model=model,
            effort=effort,
            notification_attempted=False,
            at=float(clock()),
            automatic_retry=False,
        )
        write_new(receipt_path, receipt)
        raise AgentUnavailable('headless_new_session_not_in_vendor_index')

    target_runtime = targets_dir / verified_cid
    bind_new_text_only_session(
        target_runtime,
        ws,
        child,
        verified_cid,
        version=value['cli_version'],
        model=model,
        effort=effort,
        workspace_context_sha256=value['workspace_context_sha256'],
        request_id=req_id,
        vendor_cursor=vendor_cursor,
        workspace_auto_acceptance=dict(control=str(control), consent_sha256=consent_sha),
        generation=generation,
    )
    backend = HeadlessBackend(target_runtime)
    if native_factory is not None:
        backend.native = child
    elif vendor_database is not None and hasattr(backend.native, 'vendor_database'):
        backend.native.vendor_database = vdb
    register(backend)
    route_receipt = bind_slack_route(
        backend,
        value['provider']['channel'],
        value['instruction_reference'],
        str(uuid.uuid4()),
        api=provider_api,
        expected_provider=value['provider'],
        require_private=True,
    )
    active_notifier = notifier if notifier is not None else _canonical_notifier(backend)
    with backend.own_worker():
        work_result = backend.complete_owned_bootstrap(req_id, prompt, native_result, active_notifier)
    notice_path = backend.directory / 'notifications' / (sha(req_id.encode()) + '.receipt.json')
    notification_results = (
        read_json(notice_path, 32768)
        if work_result.get('outcome') == 'completed' and notice_path.exists()
        else None
    )
    save(control, verified_cid, 'active', dict(runtime=str(target_runtime),
        target=backend.target.to_dict(), model=model, effort=effort, mode='text-only', updated_at=float(clock())))
    receipt = dict(
        schema_version=1,
        status='delivery_withheld_no_notification' if work_result.get('delivery_withheld') else 'completed',
        mode='new-text-only',
        request_id=req_id,
        conversation_id=verified_cid,
        target=backend.target.to_dict(),
        runtime=str(target_runtime),
        model=model,
        effort=effort,
        route=route_receipt,
        notification_results=notification_results,
        notification_attempted=notification_results is not None,
        work_result=work_result,
        response_sha256=native_result['response_sha256'],
        at=float(clock()),
        automatic_retry=False,
    )
    write_new(receipt_path, receipt)
    return receipt


class WorkspaceObserver:
    def __init__(self,control,*,diagnostic_capture=False):
        if type(diagnostic_capture) is not bool:
            raise ValueError('headless_diagnostic_capture_flag_invalid')
        self.diagnostic_capture=diagnostic_capture
        self.control=safe_path(control);self.stop=threading.Event();self.jobs={};self.workers={};self.provider_retry_after=0

    def _activate(self,value,cid,item):
        try:activate(self.control,value,cid,item)
        except Exception as error:
            from .agy_catalog import reason
            item=dict(item,reason=reason(error))
            claimed=(Path(item['runtime'])/'agy-headless/workspace-activation.claim.json').exists()
            save(self.control,cid,'activation_uncertain' if claimed else 'waiting',item)

    def _worker(self,cid,item):
        from .agy_commands import monitor
        try:
            backend=HeadlessBackend(Path(item['runtime']))
            backend.diagnostic_capture=self.diagnostic_capture
            self.workers[cid]['backend']=backend
            monitor(backend,None,None,None,poll_seconds=3)
            # A normal return is an explicit stop/handoff, not a failed check.
            self.workers[cid]['stopped']=True
        except MemoryError as error:
            self.workers[cid]['fatal']=error
            raise
        except Exception as error:
            from .agy_catalog import reason
            self.workers[cid]['error']=reason(error)
            self.workers[cid]['retry_after']=time.time()+3

    def tick(self):
        for worker in self.workers.values():
            if worker.get('fatal') is not None:raise worker['fatal']
        value=consent(self.control)
        (self.control/'targets').mkdir(mode=0o700,exist_ok=True)
        if not private_path(self.control/'targets'):raise AgentUnavailable('headless_workspace_auto_targets_untrusted')
        if value.get('schema_version') in (2,3):
            outcomes=[]
        else:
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
                item=None
                try:
                    with database(self.control) as db,db:
                        if not db.execute('UPDATE sessions SET touched=? WHERE cid=? AND state=?',
                            (time.time(),cid,phase)).rowcount:continue
                    try:item=json.loads(payload)
                    except (ValueError,TypeError):
                        outcomes.append(dict(session=cid,status='malformed_state_preserved'));continue
                    if not isinstance(item,dict):raise AgentUnavailable('headless_workspace_session_state_invalid')
                    if phase=='waiting':
                        self.jobs={key:thread for key,thread in self.jobs.items() if thread.is_alive()}
                        if cid not in self.jobs and len(self.jobs)<4:
                            job=threading.Thread(target=self._activate,args=(value,cid,item),daemon=True)
                            self.jobs[cid]=job;job.start()
                    else:
                        if phase=='ready':
                            if time.time()<max(self.provider_retry_after,item.get('route_retry_after',0)):continue
                            from .agy_local_route import bind
                            bind(HeadlessBackend(Path(item['runtime'])),value['provider']['channel'],
                                value['instruction_reference'],item['route_request_id'],expected_provider=value['provider'],
                                require_private=value.get('schema_version') in (2,3))
                            save(self.control,cid,'active',item)
                        previous=self.workers.get(cid)
                        if previous and previous.get('error'):
                            outcomes.append(dict(session=cid,status='route_or_worker_unavailable',reason=previous['error']))
                        if (previous is None or (not previous['thread'].is_alive() and not previous.get('stopped')
                                and time.time()>=previous.get('retry_after',0))):
                            self.workers[cid]={}
                            worker=threading.Thread(target=self._worker,args=(cid,item),daemon=True)
                            self.workers[cid]['thread']=worker;worker.start()
                except MemoryError:raise
                except Exception as error:
                    from .agy_catalog import reason
                    if phase=='ready' and isinstance(item,dict):
                        if getattr(error,'code',None)==429:
                            try:delay=min(300,max(1,int((getattr(error,'headers',None) or {}).get('Retry-After','30'))))
                            except (TypeError,ValueError):delay=30
                            self.provider_retry_after=time.time()+delay
                        item['route_retry_after']=time.time()+30
                        try:save(self.control,cid,'ready',item)
                        except MemoryError:raise
                        except Exception:pass  # Keep the original row/claim; another target still gets its turn.
                    outcomes.append(dict(session=cid,status='route_or_worker_unavailable',reason=reason(error)))
        return dict(status='observed',outcomes=outcomes,live_workers=sum(v['thread'].is_alive() for v in self.workers.values()),
            native_identity_jobs=sum(t.is_alive() for t in self.jobs.values()))

    def run(self,*,once=False,poll_seconds=3):
        if not .5<=poll_seconds<=60:raise ValueError('headless_workspace_poll_interval')
        with FileLock(self.control/'observer.lock'):
            last=None
            try:
                while not self.stop.is_set():
                    try:result=self.tick()
                    except MemoryError:raise
                    except Exception as error:
                        from .agy_catalog import reason
                        # Only a validated operator opt-out drains these workers.
                        # Malformed/missing consent or enabled metadata is a check
                        # warning and cannot tear down healthy session monitors.
                        disabled=False
                        try:disabled=explicitly_disabled(self.control)
                        except MemoryError:raise
                        except Exception:pass
                        result=dict(status='workspace_auto_disabled' if disabled else 'workspace_observation_refused',
                            reason=reason(error),recovery='next_monitor_cycle' if not disabled else 'explicit_enable')
                        if disabled:
                            print(encoded(result),flush=True)
                            break
                    if result!=last:print(encoded(result),flush=True)
                    last=result
                    if once:break
                    self.stop.wait(poll_seconds)
            finally:
                for value in self.workers.values():
                    if value.get('backend') is not None:value['backend'].stop.set()
                # No native force termination or replay on stop/disable/crash.
                for thread in list(self.jobs.values())+[value['thread'] for value in self.workers.values()]:thread.join(timeout=310)
