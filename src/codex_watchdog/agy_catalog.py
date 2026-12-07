"""Exact, read-only vendor metadata and explicit bounded target discovery.

Never inspect titles, prompts, transcript bodies, latest-session caches or GUI
RPC. Unknown vendor metadata is a target-specific refusal, never a new session.
"""
from contextlib import contextmanager
import json
import re
import os
from pathlib import Path
import sqlite3
import stat
import sys
import time
from urllib.parse import urlsplit
from urllib.request import url2pathname
import uuid

from .agent_dispatch import AgentUnavailable
from .agy_native import process_identity, sha
from .antigravity_hook import read_json, safe_path
from .antigravity_windows import private_path


def exact_uuid(value):
    try:
        if not isinstance(value, str) or str(uuid.UUID(value)) != value:
            raise ValueError()
    except (ValueError, AttributeError):
        raise AgentUnavailable('headless_exact_conversation_uuid_required') from None
    return value


def directory_identity(path):
    path = safe_path(path)
    value = path.stat()
    if not stat.S_ISDIR(value.st_mode) or not private_path(path):
        raise AgentUnavailable('headless_workspace_untrusted')
    canonical = os.path.normcase(str(path))
    return dict(path=str(path), device=value.st_dev, inode=value.st_ino,
                identity=sha((canonical + '\0' + str(value.st_dev) + ':' + str(value.st_ino)).encode()))


@contextmanager
def readonly_database(path):
    path = safe_path(path)
    value = path.lstat()
    if (not stat.S_ISREG(value.st_mode) or value.st_nlink != 1
            or not private_path(path) or not private_path(path.parent)):
        raise AgentUnavailable('headless_metadata_database_untrusted')
    db = sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, timeout=0.1)
    try:
        db.execute('PRAGMA query_only=ON')
        yield db
    finally:
        db.close()


def vendor_session(session, cwd, *, database=None, allow_empty=False):
    """One PK lookup, selecting only identity, cursor and idle metadata."""
    exact_uuid(session)
    cwd = safe_path(cwd)
    database = database or Path.home()/'.gemini/antigravity-cli/conversation_summaries.db'
    query = ('SELECT conversation_id,step_count,CASE WHEN length(workspace_uris)<=16384 THEN workspace_uris END,'
             'status,not_fully_idle,killed,'
             'last_user_input_step_index,app_data_dir FROM conversation_summaries WHERE conversation_id=?')
    with readonly_database(database) as db:
        plan = db.execute('EXPLAIN QUERY PLAN ' + query, (session,)).fetchall()
        # SQLite before 3.24 includes TABLE in this exact indexed equality plan.
        # Keep refusing scans, automatic indexes, extra nodes and other terms.
        if len(plan) != 1 or re.fullmatch(
                r'SEARCH (?:TABLE )?conversation_summaries USING INDEX [^ ]+ \(conversation_id=\?\)',
                plan[0][-1]) is None:
            raise AgentUnavailable('headless_vendor_index_unavailable')
        row = db.execute(query, (session,)).fetchone()
    if row is None:
        raise AgentUnavailable('headless_vendor_session_missing_explicit_new_target_required')
    if (row[0] != session or type(row[1]) is not int or not (0 if allow_empty else 1) <= row[1] <= 10**9
            or not isinstance(row[2], str) or len(row[2].encode()) > 16384
            or row[4] not in (0, 1) or row[5] != 0 or row[7] != 'antigravity-cli'
            or type(row[6]) is not int or not -1 <= row[6] < row[1]):
        raise AgentUnavailable('headless_vendor_session_metadata_invalid')
    try:
        uris = json.loads(row[2])
        if not isinstance(uris, list) or len(uris) != 1 or not isinstance(uris[0], str):
            raise ValueError()
        uri = urlsplit(uris[0])
        if uri.scheme != 'file' or uri.netloc or uri.query or uri.fragment:
            raise ValueError()
        workspace = safe_path(Path(url2pathname(uri.path)))
        if workspace != cwd:
            raise ValueError()
    except (ValueError, TypeError, OSError):
        raise AgentUnavailable('headless_vendor_workspace_mismatch') from None
    return dict(conversation_id=session, native_cwd=str(cwd), step_count=row[1],
                last_user_step_index=row[6], status=row[3],
                idle=row[3] == 'CASCADE_RUN_STATUS_IDLE' and row[4] == 0,
                indexed_exact_lookup=True)


def worker_owner(backend):
    """Associate the advertised generation with the actual kernel holder."""
    from .observed_writer import _sample
    owner = read_json(backend.directory/'owner.json', 8192)
    if (owner.get('target') != backend.target.to_dict() or owner.get('owner') != backend.binding['owner']
            or owner.get('state') != 'running'):
        raise AgentUnavailable('headless_worker_not_running')
    exact_uuid(owner.get('worker_epoch'))
    process = owner['process']
    if process_identity(process['pid']) != process:
        raise AgentUnavailable('headless_worker_generation_not_current')
    expected = 'win32:' + process['birth'] if os.name == 'nt' else process['birth']
    paths=[backend.directory/'worker.lock']
    # Older v1 workers predate global custody. New workers publish both held
    # resources; schema2 enrollment always requires the cross-runtime fence.
    if backend.binding['schema_version']==2 or 'custody_resource' in owner:
        shared=custody_path(backend.binding)
        if owner.get('custody_resource')!=str(shared):
            raise AgentUnavailable('headless_worker_custody_resource_changed')
        paths.append(shared)
    for resource in paths:
        path=safe_path(resource);identity=path.lstat()
        if not stat.S_ISREG(identity.st_mode) or identity.st_nlink!=1 or not private_path(path):
            raise AgentUnavailable('headless_worker_resource_untrusted')
        pid,birth=_sample(path,identity,process['pid'],sys.platform)
        if pid!=process['pid'] or birth!=expected or path.lstat()!=identity:
            raise AgentUnavailable('headless_worker_resource_not_current')
    return owner


def local_status(backend):
    """No writes, CLI/model calls or transcript/history scan."""
    backend._check_paths()
    binding = backend.binding
    from .agy_headless import tool_policy_label
    result = dict(schema_version=1, status='bound', agent_kind='agy-headless', target=backend.target.to_dict(),
        workspace=directory_identity(Path(binding['workspace'])),
        native_workspace=directory_identity(Path(binding['inline_cwd'])),
        conversation_id=backend.target.thread_id, generation=binding['generation'],
        owner=binding['owner'], model=binding['model'], tool_policy=tool_policy_label(binding),
        safely_attachable=False, attach_command=None, original_gui_attach=False)
    if binding.get('tool_tier'):
        from .agy_workspace import require_native_acceptance
        try:
            require_native_acceptance(backend)
            result['native_coding_acceptance']='accepted_for_this_exact_binding_and_policy'
        except Exception:
            result['native_coding_acceptance']='incomplete_dispatch_blocked_before_claim'
    try:
        owner = worker_owner(backend)
        result.update(worker_state='running', worker_process=owner['process'], worker_epoch=owner['worker_epoch'])
    except Exception as error:
        result.update(worker_state='unverified', worker_reason=reason(error))
    try:
        result['vendor'] = vendor_session(backend.target.thread_id, Path(binding['inline_cwd']))
        from .agy_presence import busy
        result['native_presence'] = 'busy' if busy(backend.target.thread_id) else 'idle'
    except Exception as error:
        result['vendor_reason'] = reason(error)
    with readonly_database(backend.queue.path) as db:
        schema = db.execute("SELECT value FROM metadata WHERE key='schema_version'").fetchone()
        target = db.execute("SELECT value FROM metadata WHERE key='target'").fetchone()
        from .agy_queue import encoded
        if schema != ('1',) or target != (encoded(backend.target.to_dict()),):
            raise AgentUnavailable('headless_queue_target_changed')
        # Queue is capped at32. PK last-row lookup does not traverse old work.
        pending = db.execute("SELECT seq,source FROM work WHERE state='queued' ORDER BY seq LIMIT 33").fetchall()
        if len(pending) > 32:
            raise AgentUnavailable('headless_fifo_invalid')
        last = db.execute('SELECT seq,state,CASE WHEN length(receipt)<=32768 THEN receipt END '
                          'FROM work ORDER BY seq DESC LIMIT 1').fetchone()
        result['queue'] = dict(pending=len(pending), sources=[v[1] for v in pending])
        if last:
            result['last_attempt'] = dict(seq=last[0], state=last[1])
            if last[2]:
                if len(last[2].encode()) > 32768:
                    raise AgentUnavailable('headless_receipt_metadata_budget')
                receipt = json.loads(last[2])
                result['last_attempt'].update({key: receipt[key] for key in
                    ('native_user_step_index','native_response_step_index','native_num_turns','completed_at','outcome')
                    if key in receipt})
    git = backend.directory/'git-current.json'
    if git.exists():
        value = read_json(git, 8192)
        if value.get('target') != backend.target.to_dict():
            raise AgentUnavailable('headless_git_target_changed')
        result['git'] = value.get('identity')
    result['slack_threads'] = slack_routes(backend)
    from .agy_handoff import state, attach_command
    result['handoff'] = state(backend)
    result['attach_command'] = attach_command(backend, result)
    result['safely_attachable'] = result['attach_command'] is not None
    return result


def slack_routes(backend):
    path = backend.runtime/'slack/reply-tickets.sqlite3'
    if not path.exists():
        return []
    with readonly_database(path) as db:
        if db.execute('PRAGMA user_version').fetchone()[0] not in (2, 3):
            raise AgentUnavailable('headless_ticket_schema_unsupported')
        rows = db.execute("SELECT CASE WHEN length(value)<=16384 THEN value END FROM records INDEXED BY session_active_tickets "
            "WHERE namespace='slack/poll-relay-state.json' AND kind='threads' AND active=1 AND thread_id=? LIMIT 5",
            (backend.target.thread_id,)).fetchall()
    if len(rows) > 4:
        raise AgentUnavailable('headless_ticket_active_scope_invalid')
    result = []
    for (raw,) in rows:
        if not isinstance(raw,str) or len(raw.encode()) > 16384:
            raise AgentUnavailable('headless_ticket_metadata_budget')
        value = json.loads(raw)
        if value.get('target') != backend.target.to_dict():
            continue
        from .recent_state import epoch
        created = epoch(value['created_at'])
        if created is not None and 0 <= time.time() - created < 72*3600:
            result.append({key: value[key] for key in ('channel_id','thread_ts','created_at')})
    return result


def reason(error):
    value = str(error)
    if isinstance(error, AgentUnavailable) and value.startswith('headless_') and all(c.isalnum() or c == '_' for c in value):
        return value
    return 'headless_metadata_unavailable'


def registry_path():
    from .messaging_profile import config_directory
    return config_directory()/'agy-headless/targets.sqlite3'


def reserve_session(binding):
    """One durable local target per exact vendor session, across runtimes.

    This claims local custody only; it never creates/resumes a vendor session.
    A mismatching or crash-left reservation is retained and fails closed.
    """
    from .storage import FileLock
    from .agy_headless import write_new, owner_identity
    exact_uuid(binding['conversation_id'])
    if binding['owner']!=owner_identity():
        raise AgentUnavailable('headless_custody_foreign_owner')
    root=safe_path(registry_path().parent/'custody')
    root.mkdir(parents=True,exist_ok=True,mode=0o700)
    if not private_path(root):
        raise AgentUnavailable('headless_custody_directory_untrusted')
    key=custody_key(binding)
    claim=root/(key+'.json')
    value=dict(schema_version=1,target=binding['target'],owner=binding['owner'],
        runtime=binding['runtime'],workspace=binding.get('workspace_identity') or directory_identity(Path(binding['workspace'])))
    with FileLock(root/(key+'.reservation.lock')):
        if claim.exists():
            if read_json(claim,32768)!=value:
                raise AgentUnavailable('headless_vendor_session_already_bound')
        else:write_new(claim,value)
    return root/(key+'.worker.lock')


def custody_key(binding):
    return sha(json.dumps(dict(owner=binding['owner'],conversation_id=binding['conversation_id']),sort_keys=True).encode())


def custody_path(binding):
    return safe_path(registry_path().parent/'custody'/(custody_key(binding)+'.worker.lock'))


def register(backend, *, path=None,previous_binding_sha256=None):
    """Explicit local enrollment of an existing binding; never a native call."""
    backend._check_paths()
    reserve_session(backend.binding)
    path = safe_path(path or registry_path())
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if not private_path(path.parent) or path.exists() and not private_path(path):
        raise AgentUnavailable('headless_registry_untrusted')
    workspace = directory_identity(Path(backend.binding['workspace']))
    key = sha(json.dumps(backend.target.to_dict(), sort_keys=True).encode())
    value = dict(runtime=str(backend.runtime), target=backend.target.to_dict(),
                 owner=backend.binding['owner'], workspace=workspace,
                 binding_sha256=sha(backend.binding_path.read_bytes()))
    if path.exists():
        with readonly_database(path) as db:
            if db.execute("SELECT value FROM metadata WHERE key='schema_version'").fetchone() != ('1',):
                raise AgentUnavailable('headless_registry_schema_unsupported')
    with sqlite3.connect(str(path), timeout=0.1) as db:
        db.execute('PRAGMA synchronous=FULL')
        db.execute('CREATE TABLE IF NOT EXISTS metadata(key TEXT PRIMARY KEY,value TEXT NOT NULL)')
        db.execute("INSERT OR IGNORE INTO metadata VALUES ('schema_version','1')")
        if db.execute("SELECT value FROM metadata WHERE key='schema_version'").fetchone() != ('1',):
            raise AgentUnavailable('headless_registry_schema_unsupported')
        db.execute('CREATE TABLE IF NOT EXISTS targets(key TEXT PRIMARY KEY,value TEXT NOT NULL)')
        encoded = json.dumps(value, sort_keys=True, separators=(',', ':'))
        old = db.execute('SELECT value FROM targets WHERE key=?', (key,)).fetchone()
        if old and old != (encoded,):
            expected=dict(value,binding_sha256=previous_binding_sha256)
            if previous_binding_sha256 is None or json.loads(old[0])!=expected:
                raise AgentUnavailable('headless_registry_binding_changed')
            db.execute('UPDATE targets SET value=? WHERE key=? AND value=?',(encoded,key,old[0]))
        db.execute('INSERT OR IGNORE INTO targets VALUES (?,?)', (key, encoded))
    return dict(status='registered', key=key, target=backend.target.to_dict())


def list_sessions(*, path=None, after='', limit=20):
    if (type(limit) is not int or not 1 <= limit <= 64
            or after and (len(after) != 64 or any(c not in '0123456789abcdef' for c in after))):
        raise ValueError('headless_registry_page_invalid')
    path = safe_path(path or registry_path())
    if not path.exists():
        return dict(schema_version=1, sessions=[], next_cursor=None)
    with readonly_database(path) as db:
        if db.execute("SELECT value FROM metadata WHERE key='schema_version'").fetchone() != ('1',):
            raise AgentUnavailable('headless_registry_schema_unsupported')
        rows = db.execute('SELECT key,CASE WHEN length(value)<=32768 THEN value END '
                          'FROM targets WHERE key>? ORDER BY key LIMIT ?', (after, limit+1)).fetchall()
    result = []
    from .agy_headless import HeadlessBackend
    from .agy_headless import owner_identity
    for key, raw in rows[:limit]:
        item = dict(key=key, status='unavailable')
        try:
            if not isinstance(raw,str) or len(raw.encode()) > 32768:
                raise AgentUnavailable('headless_registry_entry_budget')
            entry = json.loads(raw)
            if entry['owner'] != owner_identity():
                raise AgentUnavailable('headless_registry_foreign_owner')
            backend = HeadlessBackend(Path(entry['runtime']))
            if (backend.target.to_dict() != entry['target']
                    or sha(backend.binding_path.read_bytes()) != entry['binding_sha256']
                    or directory_identity(Path(backend.binding['workspace'])) != entry['workspace']):
                raise AgentUnavailable('headless_registry_binding_changed')
            item.update(status='bound', session=local_status(backend))
        except Exception as error:
            item['reason'] = reason(error)
        result.append(item)
    return dict(schema_version=1, sessions=result,
                next_cursor=rows[limit-1][0] if len(rows) > limit else None)
