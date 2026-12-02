"""Opt-in original-extension observation and notification-only integration.

Only a live, explicitly bound Windows extension callback may create a current
span. No executable ticket, native continuation or original-GUI wake is exposed.
"""
import hashlib
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import time
import uuid

from .antigravity_cursor import TranscriptFile, begin_span, finish_span, sha
from .antigravity_windows import (CallbackRefused, KIND, WindowsCallbackReader,
    private_path, require)
from .storage import FileLock, InstructionStore

MAX_STATE_BYTES = 300000
MODEL = 'gemini-4-neon-high'
PHASES = ('SessionStart', 'PreInvocation', 'PostInvocation', 'Stop')


def exact_uuid(value):
    try:
        require(isinstance(value, str) and str(uuid.UUID(value)) == value, 'conversation_uuid')
    except (ValueError, AttributeError):
        raise CallbackRefused('conversation_uuid') from None
    return value


def safe_path(path):
    path = Path(path)
    require(path.is_absolute() and path.resolve() == path and not path.is_symlink(), 'unsafe_observer_path')
    for parent in (path,) + tuple(path.parents):
        if parent.exists():
            require(not parent.is_symlink() and
                not getattr(parent.lstat(), 'st_file_attributes', 0) & 1024, 'reparse_observer_path')
    return path


def decode(raw, limit):
    require(type(raw) is bytes and 0 < len(raw) <= limit, 'observer_json_budget')
    def pairs(items):
        value = {}
        for key, item in items:
            require(key not in value, 'duplicate_observer_state_key')
            value[key] = item
        return value
    def bad(_):
        raise CallbackRefused('nonfinite_observer_state')
    def number(token):
        require(len(token) <= 128, 'observer_number_budget')
        value = float(token)
        require(math.isfinite(value), 'nonfinite_observer_state')
        return value
    def integer(token):
        require(len(token) <= 128, 'observer_number_budget')
        return int(token)
    value = json.loads(raw.decode('utf8'), object_pairs_hook=pairs, parse_constant=bad,
        parse_float=number, parse_int=integer)
    require(type(value) is dict, 'observer_state_object')
    return value


def read_json(path, limit, *, private=private_path):
    path = safe_path(path)
    require(private(path) and private(path.parent), 'observer_acl_untrusted')
    with TranscriptFile(path, max_read=limit) as file:
        require(file.size <= limit, 'observer_state_budget')
        raw = file.read(0, file.size)
        file.stable()
    return decode(raw, limit)


def capabilities():
    return dict(agent_kind=KIND, supported_platforms=['win32'], opt_in=True,
        observation='authenticated original-extension callback and bounded no-tool span',
        notifications=True, native_turn_ids=False, native_writer_exclusive=False,
        executable_reply_ticket=False, in_loop_continuation=False, parked_wake=False,
        native_approval=False, cli_worker_is_separate_backend=True)


def binding_path(runtime, conversation):
    return Path(runtime) / 'antigravity/vscode' / (exact_uuid(conversation) + '.binding.json')


def load_binding(path, *, private=private_path):
    value = read_json(path, 32768, private=private)
    require(set(value) == {'schema_version','agent_kind','generation','conversation_id',
        'workspace','runtime','model','transcript','native','hook_file','hook_sha256'}, 'binding_schema')
    require(type(value['schema_version']) is int and value['schema_version'] == 1 and
        value['agent_kind'] == KIND and value['model'] == MODEL, 'binding_schema')
    exact_uuid(value['generation']); exact_uuid(value['conversation_id'])
    runtime, workspace = safe_path(value['runtime']), safe_path(value['workspace'])
    require(private(runtime) and private(workspace) and
        Path(path) == binding_path(runtime, value['conversation_id']), 'binding_scope_or_acl')
    require(Path(value['hook_file']) == workspace / '.agents/hooks.json', 'binding_hook_path')
    expected = Path.home() / '.gemini/antigravity/brain' / value['conversation_id'] / '.system_generated/logs/transcript_full.jsonl'
    require(Path(value['transcript']) == expected, 'original_extension_transcript_only')
    hook = safe_path(value['hook_file'])
    require(hook.stat().st_size <= 65536 and private(hook) and private(hook.parent), 'hook_file_acl_or_budget')
    require(sha(hook.read_bytes()) == value['hook_sha256'], 'installed_hook_changed')
    return value


def install(runtime, workspace, conversation, *, hwnd, renderer_pid, host_pid, backend_pid,
            reader=None, status=None, launch_argv=None, private=private_path):
    """Explicit opt-in; retain user hooks and snapshot before material changes."""
    runtime, workspace = safe_path(runtime), safe_path(workspace)
    require(runtime.is_dir() and workspace.is_dir() and private(runtime) and private(workspace),
            'private_existing_runtime_and_workspace_required')
    require(runtime != workspace and workspace not in runtime.parents, 'runtime_outside_workspace_required')
    conversation = exact_uuid(conversation)
    reader = reader or WindowsCallbackReader()
    target = binding_path(runtime, conversation)
    if target.exists():
        existing = load_binding(target, private=private)
        native = existing['native']
        require(Path(existing['workspace']) == workspace and native['hwnd'] == hwnd and
            all(native['processes'][name]['pid'] == pid for name, pid in
                (('renderer',renderer_pid),('host',host_pid),('backend',backend_pid))),
            'existing_binding_target_changed')
        reader.current(native)
        return dict(status='reused', binding=str(target), capabilities=capabilities())
    if status is None:
        from .platform_adapters import detect_platform_adapter, run_vscode_status
        status = run_vscode_status(detect_platform_adapter()).output
    native = reader.bind(hwnd=hwnd, renderer_pid=renderer_pid, host_pid=host_pid,
        backend_pid=backend_pid, workspace=workspace, status=status)
    directory = workspace / '.agents'
    directory.mkdir(mode=0o700, exist_ok=True)
    require(private(directory), 'workspace_hook_directory_acl')
    hook = directory / 'hooks.json'
    previous = hook.read_bytes() if hook.exists() and hook.stat().st_size <= 65536 else None
    require(not hook.exists() or previous is not None, 'existing_hook_budget')
    definition = read_json(hook, 65536, private=private) if previous is not None else {}
    require('codex-watchdog-antigravity-observer' not in definition, 'existing_observer_requires_review')
    require(not target.exists(), 'existing_binding_preserved')
    launch_argv = launch_argv or ([sys.executable] if getattr(sys, 'frozen', False)
        else [sys.executable, '-I', '-B', '-m', 'codex_watchdog'])
    argv = list(launch_argv) + ['--runtime', str(runtime), 'antigravity-hook', '--binding', str(target)]
    require(all(isinstance(a, str) and a and not any(c in a for c in '&|<>%^!\r\n"')
                for a in argv), 'unsafe_hook_command_argument')
    command = subprocess.list2cmdline(argv)
    definition['codex-watchdog-antigravity-observer'] = {
        phase: [dict(type='command', command=command, timeout=5)] for phase in PHASES}
    hook_bytes = (json.dumps(definition, sort_keys=True, indent=2) + '\n').encode()
    require(len(hook_bytes) <= 65536, 'merged_hook_budget')
    value = dict(schema_version=1, agent_kind=KIND, generation=str(uuid.uuid4()),
        conversation_id=conversation, workspace=str(workspace), runtime=str(runtime), model=MODEL,
        transcript=str(Path.home()/'.gemini/antigravity/brain'/conversation/
            '.system_generated/logs/transcript_full.jsonl'), native=native,
        hook_file=str(hook), hook_sha256=sha(hook_bytes))
    target.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    require(private(target.parent), 'observer_runtime_acl')
    with FileLock(target.parent / 'binding-install.lock'):
        require(not target.exists() and (hook.read_bytes() if hook.exists() else None) == previous,
                'concurrent_binding_or_hook_change')
        if previous is not None:
            backup = hook.with_name('hooks.json.watchdog-backup-' + value['generation'])
            with backup.open('xb') as stream:
                stream.write(previous); stream.flush(); os.fsync(stream.fileno())
        InstructionStore._atomic_json(target, value)
        # Same deterministic JSON encoding as the hash pinned above.
        temporary = hook.with_name('.watchdog-' + value['generation'] + '.tmp')
        with temporary.open('xb') as stream:
            stream.write(hook_bytes); stream.flush(); os.fsync(stream.fileno())
        os.replace(temporary, hook)
    return dict(status='installed', binding=str(target), capabilities=capabilities())


def _payload(data, binding):
    value = decode(data, 65536)
    common = {'artifactDirectoryPath','conversationId','cwd','hookEventName','lastUserInput',
        'modelName','transcriptPath','workspacePaths'}
    extra = {'initialNumSteps','invocationNum'} if value.get('hookEventName') in (
        'PreInvocation','PostInvocation') else {'continuationActive','error','executionNum',
        'fullyIdle','terminationReason'} if value.get('hookEventName') == 'Stop' else set()
    require(set(value) <= common | extra and common <= set(value) and value['hookEventName'] in PHASES,
            'unsupported_hook_schema')
    require(value['conversationId'] == binding['conversation_id'] and value['modelName'] == binding['model']
        and Path(value['cwd']) == Path(binding['workspace']) and
        type(value['workspacePaths']) is list and len(value['workspacePaths']) == 1 and
        Path(value['workspacePaths'][0]) == Path(binding['workspace']) and
        Path(value['transcriptPath']) == Path(binding['transcript']) and
        Path(value['artifactDirectoryPath']) == Path(binding['transcript']).parents[2], 'foreign_hook_scope')
    require(isinstance(value['lastUserInput'], str) and 0 < len(value['lastUserInput'].encode('utf8')) <= 32768,
            'hook_prompt_budget')
    return value


def cursor_path(binding):
    return Path(binding['runtime'])/'antigravity/vscode'/('cursor-' + binding['generation'] + '.json')


def validate_state(state, binding):
    require(set(state) == {'schema_version','generation','cursor','completions'} and
        type(state['schema_version']) is int and state['schema_version'] == 1 and
        state['generation'] == binding['generation'] and type(state['cursor']) is dict and
        type(state['completions']) is list and len(state['completions']) <= 4, 'cursor_schema')
    digest = lambda v: isinstance(v,str) and len(v)==64 and all(c in '0123456789abcdef' for c in v)
    number = lambda v: type(v) in (int,float) and math.isfinite(v) and v >= 0
    cursor = state['cursor']
    if cursor:
        require(set(cursor) == {'file_identity','offset','last_user_index','user_content_sha256',
            'prompt_sha256','source_born','pending'} and type(cursor['file_identity']) is list and
            len(cursor['file_identity']) == 2 and all(type(v) is int and v >= 0 for v in cursor['file_identity'])
            and type(cursor['offset']) is int and cursor['offset'] >= 0 and
            type(cursor['last_user_index']) is int and cursor['last_user_index'] >= 0 and
            type(cursor['pending']) is bool and number(cursor['source_born']) and
            digest(cursor['user_content_sha256']) and digest(cursor['prompt_sha256']), 'cursor_record_schema')
    for item in state['completions']:
        require(type(item) is dict and set(item) == {'schema_version','agent_kind','correlation_kind',
            'conversation_id','effect_fingerprint','source_born','observed_at','response','response_sha256',
            'response_bytes','span_sha256','native_turn_id','native_event_id','executable_reply_ticket',
            'native_control','native_writer_exclusive'}, 'completion_schema')
        require(type(item['schema_version']) is int and item['schema_version'] == 1 and
            item['agent_kind'] == KIND and item['conversation_id'] == binding['conversation_id'] and
            item['correlation_kind'] == 'authenticated_callback_transcript_span' and
            item['native_turn_id'] is None and item['native_event_id'] is None and
            all(item[k] is False for k in ('executable_reply_ticket','native_control','native_writer_exclusive'))
            and number(item['source_born']) and number(item['observed_at']) and digest(item['span_sha256']) and
            item['effect_fingerprint'] == sha((binding['conversation_id'] + '\n' + item['span_sha256']).encode()) and
            isinstance(item['response'], str) and type(item['response_bytes']) is int and
            len(item['response'].encode()) == item['response_bytes'] <= 65536 and
            sha(item['response'].encode()) == item['response_sha256'], 'completion_integrity')


def observe(path, data, *, reader=None, private=private_path, callback_pid=None, now=None):
    binding = load_binding(path, private=private)
    reader = reader or WindowsCallbackReader()
    payload = _payload(data, binding)
    target = cursor_path(binding)
    with reader.guard(binding['native'], callback_pid=os.getpid() if callback_pid is None else callback_pid) as proof:
        require(proof.get('callback_authenticated') is True, 'unauthenticated_callback')
        with FileLock(target.with_suffix('.lock')):
            state = read_json(target, MAX_STATE_BYTES, private=private) if target.exists() else dict(
                schema_version=1, generation=binding['generation'], cursor={}, completions=[])
            validate_state(state, binding)
            phase = payload['hookEventName']
            if phase not in ('PreInvocation','Stop'):
                return dict(status='authenticated_callback', phase=phase, reply_enabled=False)
            transcript = Path(binding['transcript'])
            require(private(transcript) and private(transcript.parent), 'native_transcript_acl')
            with TranscriptFile(transcript) as file:
                if phase == 'PreInvocation':
                    current = begin_span(file, payload, state['cursor'])
                    if current is None:
                        return dict(status='duplicate_preinvocation', reply_enabled=False)
                    state['cursor'] = current
                else:
                    if state['cursor'].get('pending') is False:
                        return dict(status='duplicate_stop', reply_enabled=False)
                    state['cursor'], completion = finish_span(file, payload, state['cursor'], now=now)
                    state['completions'] = (state['completions'] + [completion])[-4:]
            reader.current(binding['native'], callback_pid=os.getpid() if callback_pid is None else callback_pid)
            encoded_size = lambda: len((json.dumps(state, sort_keys=True, indent=2, ensure_ascii=False) + '\n').encode())
            while encoded_size() > MAX_STATE_BYTES and len(state['completions']) > 1:
                state['completions'].pop(0)
            require(encoded_size() <= MAX_STATE_BYTES, 'serialized_observer_state_budget')
            InstructionStore._atomic_json(target, state)
            return dict(status='span_pending' if phase == 'PreInvocation' else 'completion_staged',
                callback_authenticated=True, native_writer_exclusive=False, reply_enabled=False)


def notify_once(path, *, reader=None, notifier=None, private=private_path, now=None):
    binding = load_binding(path, private=private)
    reader = reader or WindowsCallbackReader()
    target = cursor_path(binding)
    reader.current(binding['native'])
    if not target.exists():
        return dict(status='no_current_span', attempted=0, reply_enabled=False)
    state = read_json(target, MAX_STATE_BYTES, private=private)
    validate_state(state, binding)
    from .notifications import EnvironmentNotifier, NotificationEvent
    notifier = notifier or EnvironmentNotifier(Path(binding['runtime']))
    results = []
    for item in state['completions']:
        current_time = time.time() if now is None else now
        if not 0 <= current_time - item['source_born'] <= 72 * 3600:
            continue
        reader.current(binding['native'])  # Immediately before existing claim/sender fences.
        event = NotificationEvent(workspace_id=KIND + ':' + sha(binding['workspace'].encode()),
            event_type='antigravity_completed', transition_fingerprint=item['effect_fingerprint'],
            subject='Antigravity completed', message=item['response'],
            source_born=item['source_born'], source_observer=True)
        result = notifier.notify(event)
        results.append(dict(fingerprint=item['effect_fingerprint'], status=result.status,
            attempted_channels=list(result.attempted_channels), duplicate=result.duplicate))
    return dict(status='notification_only', results=results, reply_enabled=False)
