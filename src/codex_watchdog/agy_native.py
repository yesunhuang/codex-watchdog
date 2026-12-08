"""Official agy text-only protocol. No GUI attach, credentials or shell bridge."""
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import threading
import time
import uuid

from .agent_dispatch import AgentUnavailable
from .antigravity_hook import decode, safe_path
from .antigravity_windows import private_path

MODEL = 'gemini-4-neon-high'
_LEGACY_ATTEMPT = object()
MAX_NATIVE_EVENTS = 1024  # Includes bounded progress deltas, not history.
POLICY = {
    'agentMode': '', 'toolPermission': 'strict', 'allowNonWorkspaceAccess': False,
    'useG1Credits': False, 'modelProvider': '', 'disableSlashCommands': True,
    'statusLine': False, 'title': False,
    'permissions': {'deny': [name + '(*)' for name in
        ('read_file', 'write_file', 'read_url', 'execute_url', 'command', 'unsandboxed', 'mcp')],
        'allow': [], 'ask': []},
}
ENV_KEYS = frozenset(name.casefold() for name in (
    'SystemRoot', 'WINDIR', 'SystemDrive', 'COMSPEC', 'PATHEXT', 'PATH',
    'USERPROFILE', 'APPDATA', 'LOCALAPPDATA', 'TEMP', 'TMP', 'HOMEDRIVE', 'HOMEPATH',
    'USERNAME', 'USERDOMAIN', 'HOME', 'LANG', 'LC_ALL', 'HTTP_PROXY', 'HTTPS_PROXY',
    'NO_PROXY', 'SSL_CERT_FILE', 'SSL_CERT_DIR', 'NODE_EXTRA_CA_CERTS'))


def child_environment():
    environment = {key: value for key, value in os.environ.items() if key.casefold() in ENV_KEYS}
    # The operator approved exact executable bytes. Prevent this managed child
    # from changing them; do not alter the user's normal CLI/update settings.
    environment['AGY_CLI_DISABLE_AUTO_UPDATE'] = 'true'
    return environment


def sha(data):
    return hashlib.sha256(data).hexdigest()


def user_message(prompt):
    return (json.dumps(dict(event='user', message=dict(content=prompt))) + '\n').encode('utf8')


def executable_hash(path):
    before = path.stat()
    if not path.is_file() or not 0 < before.st_size <= 300000000:
        raise AgentUnavailable('headless_executable_budget')
    hasher = hashlib.sha256()
    total = 0
    with path.open('rb') as stream:
        while True:
            block = stream.read(1048576)
            if not block:
                break
            total += len(block)
            if total > before.st_size:
                raise AgentUnavailable('headless_executable_changed')
            hasher.update(block)
    after = path.stat()
    if (total != before.st_size or (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns)
            != (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns)):
        raise AgentUnavailable('headless_executable_changed')
    return hasher.hexdigest()


def process_identity(pid):
    if os.name == 'nt':
        from .windows_vscode_discovery import Win32ProcessReader
        value = Win32ProcessReader().identity(pid)
        if value is None or not value.alive or not value.same_user:
            raise AgentUnavailable('headless_process_unavailable')
        return dict(pid=pid, birth=str(value.birth), image=value.image)
    from .observed_writer import _linux_birth, _darwin_birth
    import sys
    birth = _linux_birth(pid) if sys.platform == 'linux' else _darwin_birth(pid)
    return dict(pid=pid, birth=birth)


def _file_stamp(value):
    return (value.st_dev, value.st_ino, value.st_mode, value.st_size,
            value.st_mtime_ns, value.st_ctime_ns)


def _customization_read(path):
    """Bounded stable regular-file read, including substitution/growth checks."""
    path = safe_path(path)
    before = path.lstat()
    if not stat.S_ISREG(before.st_mode) or before.st_size > 262144:
        raise AgentUnavailable('headless_customization_budget')
    # O_NONBLOCK prevents a raced FIFO from blocking before fstat on POSIX.
    flags = os.O_RDONLY | getattr(os, 'O_BINARY', 0) | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_NONBLOCK', 0)
    with os.fdopen(os.open(path, flags), 'rb') as stream:
        if _file_stamp(os.fstat(stream.fileno())) != _file_stamp(before):
            raise AgentUnavailable('headless_customization_changed')
        raw = stream.read(262145)
        opened_after = os.fstat(stream.fileno())
    safe_path(path)
    after = path.lstat()
    if (len(raw) != before.st_size or len(raw) > 262144
            or _file_stamp(before) != _file_stamp(opened_after)
            or _file_stamp(before) != _file_stamp(after)):
        raise AgentUnavailable('headless_customization_changed')
    return raw


def _customization_names(path):
    names = []
    with os.scandir(path) as entries:
        for entry in entries:
            if len(names) >= 64:
                raise AgentUnavailable('headless_customization_budget')
            names.append(entry.name)
    return sorted(names)


def _customization_tree(path, budget, *, depth=0):
    """V3 security content only: finite depth/nodes/bytes, no transcript walk."""
    safe_path(path)
    before = path.lstat()
    if not stat.S_ISDIR(before.st_mode) or depth > 8:
        raise AgentUnavailable('headless_customization_type_or_depth')
    rows = []
    for name in _customization_names(path):
        budget['nodes'] += 1
        if budget['nodes'] > 512:
            raise AgentUnavailable('headless_customization_budget')
        entry = safe_path(path / name)  # Reject even dangling symlinks.
        info = entry.lstat()
        if stat.S_ISDIR(info.st_mode):
            rows.append([name, 'directory', _customization_tree(entry, budget, depth=depth+1)])
        elif stat.S_ISREG(info.st_mode):
            raw = _customization_read(entry)
            budget['bytes'] += len(raw)
            if budget['bytes'] > 8388608:
                raise AgentUnavailable('headless_customization_budget')
            rows.append([name, 'file', sha(raw)])
        else:
            raise AgentUnavailable('headless_customization_type')
    safe_path(path)
    if _file_stamp(before) != _file_stamp(path.lstat()):
        raise AgentUnavailable('headless_customization_changed')
    return rows


def customization_snapshot(home=None, *, version=1):
    """Version1 retains exact historical pins; v2 separates trust UI metadata.

    Version2 excludes only workspace-trust metadata. Version3 additionally
    excludes the documented native model preference, which can change across
    unrelated sessions. Per-attempt native selection must be verified separately.
    Permissions, billing, provider, hooks, MCP and unknown settings stay pinned.
    """
    if type(version) is not int or version not in (1,2,3):
        raise AgentUnavailable('headless_configuration_snapshot_version_unsupported')
    home = Path.home() if home is None else Path(home)
    rows = []
    budget = dict(nodes=0, bytes=0)
    for name in ('.agents/AGENTS.md', '.agents/GEMINI.md', '.gemini/AGENTS.md',
                 '.gemini/GEMINI.md', '.gemini/config/AGENTS.md', '.gemini/config/GEMINI.md',
                 '.gemini/config/config.json', '.gemini/config/hooks.json',
                 '.gemini/config/mcp_config.json', '.gemini/antigravity-cli/settings.json'):
        path = safe_path(home / name)
        exists = path.exists()
        row = [name, exists]
        if exists:
            raw = _customization_read(path)
            if version in (2,3) and name == '.gemini/antigravity-cli/settings.json':
                settings = decode(raw,262144)
                trusted = settings.pop('trustedWorkspaces',[])
                if (not isinstance(trusted,list) or len(trusted)>1024
                        or any(not isinstance(value,str) or len(value)>4096 for value in trusted)):
                    raise AgentUnavailable('headless_workspace_trust_metadata_invalid')
                if version==3:
                    model=settings.pop('model','')
                    if (not isinstance(model,str) or len(model)>160
                            or any(ord(c)<32 or ord(c)==127 for c in model)):
                        raise AgentUnavailable('headless_native_model_preference_invalid')
                raw = json.dumps(settings,sort_keys=True,separators=(',',':')).encode()
            row.append(sha(raw))
        rows.append(row)
    for name in ('.gemini/config/plugins', '.gemini/config/sidecars', '.gemini/config/agents',
                 '.gemini/config/rules', '.gemini/config/skills', '.gemini/skills',
                 '.gemini/antigravity-cli/skills'):
        path = safe_path(home / name)
        names = []
        exists = path.exists()
        if exists:
            if not path.is_dir():
                raise AgentUnavailable('headless_customization_type')
            names = _customization_tree(path, budget) if version == 3 else _customization_names(path)
        rows.append([name, exists, names])
    value = rows if version == 1 else dict(schema_version=version,rows=rows)
    return sha(json.dumps(value, sort_keys=True).encode())


def advisory_customization_snapshot(home=None, *, version=1):
    """Populate legacy audit fields; evolving instruction content cannot veto."""
    try:
        return customization_snapshot(home, version=version)
    except Exception:
        return sha(b'native-customization-unavailable-advisory-v1')


def exact_attempt_model(model):
    if (not isinstance(model, str) or not 0 < len(model) <= 160
            or re.fullmatch(r'gemini-[a-z0-9]+(?:-[a-z0-9]+)*', model) is None
            or any(part in ('auto','latest','default') for part in model.split('-'))):
        raise AgentUnavailable('headless_exact_attempt_model_required')
    return model


def resolved_returned_model(model):
    """Validate a concrete resolved vendor model ID returned in init.model."""
    if (not isinstance(model, str) or not 0 < len(model) <= 160
            or re.fullmatch(r'[a-z0-9]+(?:[-_.:][a-z0-9]+)+', model) is None):
        raise AgentUnavailable('headless_returned_model_unverified')
    parts = re.split(r'[-_.:]', model)
    if any(part in ('auto', 'default', 'latest', 'unknown', 'none', 'null') for part in parts):
        raise AgentUnavailable('headless_returned_model_unverified')
    return model


def attempt_model_plan(selection_resolution):
    """Translate a Solution A resolution into CLI flags without granting authority."""
    if not isinstance(selection_resolution, dict) or selection_resolution.get('execution_authorized') is not False:
        raise AgentUnavailable('headless_exact_attempt_model_required')
    mode = selection_resolution.get('mode')
    if mode == 'observed_latest' and selection_resolution.get('omit_model_flags') is False:
        model = exact_attempt_model(selection_resolution.get('model'))
        return dict(mode='observed_latest', expected_model=model, cli_args=['--model', model],
                    allow_vendor_default=False, warning=None, fallback_reason=None,
                    may_differ_from_last_human_selection=False)
    if mode == 'vendor_default_fallback' and selection_resolution.get('omit_model_flags') is True:
        return dict(mode='vendor_default_fallback', expected_model=None, cli_args=[],
                    allow_vendor_default=True, warning=selection_resolution.get('warning'),
                    fallback_reason=selection_resolution.get('fallback_reason'),
                    may_differ_from_last_human_selection=True)
    raise AgentUnavailable('headless_exact_attempt_model_required')


MAX_DELIVERY_TEXT = 16384


def recoverable_output(stdout, stderr, returncode, *, expected_session=None,
                       expected_model=None, expected_effort=None, stdout_limit=262144):
    """Extract bounded current-attempt prose independently of certification.

    Only explicit assistant text and safe tool-activity metadata are eligible.
    User inputs, parameters, system text, reasoning and raw JSON/config dumps
    are never copied. A foreign UUID suppresses all recovered content.
    """
    warnings = []
    def warn(value):
        if value not in warnings:
            warnings.append(value)
    if stderr:
        warn('stderr_present')
        if b'print_timeout' in stderr.lower():
            warn('print_timeout')
    if returncode not in (0, None):
        warn('nonzero_exit')
    if len(stdout) > stdout_limit:
        warn('output_truncated')
    rows = []
    lines = stdout[:min(stdout_limit, 1048576)].splitlines()
    for line in lines[:MAX_NATIVE_EVENTS]:
        if len(line) > 65536:
            warn('parse_uncertain')
            continue
        try:
            row = decode(line, 65536)
            if not isinstance(row, dict):
                raise ValueError()
            rows.append(row)
        except (ValueError, TypeError, RecursionError):
            warn('parse_uncertain')
    if not rows or len(lines) > MAX_NATIVE_EVENTS:
        warn('parse_uncertain')
    session = expected_session
    if session is None:
        for row in rows:
            if row.get('event') == 'init':
                candidate = row.get('conversation_id')
                try:
                    if str(uuid.UUID(candidate)) == candidate:
                        session = candidate
                except (ValueError, TypeError, AttributeError):
                    pass
                break
    foreign = False
    for row in rows:
        values = [row.get('conversation_id')]
        for key in ('step_update', 'result'):
            value = row.get(key)
            if isinstance(value, dict):
                values.append(value.get('conversation_id'))
        if session is not None and any(value is not None and value != session for value in values):
            foreign = True
    if foreign or session is None:
        warn('foreign_session_output' if foreign else 'session_unconfirmed')
        return dict(delivery_text='', delivery_kind='none', verification_warnings=warnings)
    inputs = [row['step_update'].get('step_index') for row in rows
              if row.get('event') == 'step_update' and isinstance(row.get('step_update'), dict)
              and row['step_update'].get('step_type') == 'user_input'
              and type(row['step_update'].get('step_index')) is int]
    latest_input = max(inputs) if inputs else -1
    final, chunks, progress, envelope = None, {}, [], {}
    for row in rows:
        if row.get('event') == 'init' and isinstance(row.get('init'), dict):
            init = row['init']
            if (not init.get('model') or expected_model is not None and init.get('model') != expected_model
                    or expected_effort is not None and init.get('effort') is not None
                    and str(init['effort']).strip().lower() != expected_effort):
                warn('model_or_effort_unconfirmed')
            if expected_model is None:
                try:
                    resolved_returned_model(init.get('model'))
                except AgentUnavailable:
                    warn('model_or_effort_unconfirmed')
        elif row.get('event') == 'result' and isinstance(row.get('result'), dict):
            value = row['result']
            if value.get('status') in ('SUCCESS', 'ERROR', 'FAILED', 'CANCELLED', 'INTERRUPTED', 'TIMEOUT', 'PARTIAL', 'UNKNOWN'):
                envelope['native_status'] = value['status']
            if value.get('finish_reason') in ('stop', 'end_turn', 'max_tokens', 'length', 'print_timeout',
                    'timeout', 'deadline_exceeded', 'cancelled', 'interrupted', 'error', 'tool_error'):
                envelope['native_finish_reason'] = value['finish_reason']
            text = value.get('response')
            if isinstance(text, str) and text.strip():
                final = text
            if value.get('status') != 'SUCCESS':
                warn('native_status_not_success')
            if value.get('error') or value.get('denied_actions'):
                warn('tool_error_or_denial')
            if value.get('finish_reason') in ('print_timeout', 'timeout', 'deadline_exceeded'):
                warn(value['finish_reason'])
        elif row.get('event') == 'step_update' and isinstance(row.get('step_update'), dict):
            step = row['step_update']; index = step.get('step_index')
            if type(index) is not int or index <= latest_input:
                continue
            if step.get('step_type') == 'agent_response' and not step.get('subagent_info'):
                part = chunks.setdefault(index, dict(parts=[], snapshot=None))
                if isinstance(step.get('text_delta'), str):
                    part['parts'].append(step['text_delta'])
                for key in ('text', 'content'):
                    if isinstance(step.get(key), str):
                        part['snapshot'] = step[key]
            elif step.get('step_type') == 'tool':
                info = step.get('tool_info')
                if not isinstance(info, dict):
                    warn('parse_uncertain')
                    continue
                name = step.get('tool_name', info.get('name', 'native_tool'))
                name = name if isinstance(name, str) and re.fullmatch(r'[A-Za-z][A-Za-z0-9_.:/-]{0,127}', name) else 'native_tool'
                status = str(info.get('status', step.get('state', 'observed'))).upper()
                status = status if status in ('ACTIVE', 'DONE', 'ERROR', 'FAILED', 'DENIED', 'CANCELLED') else 'OBSERVED'
                output = info.get('output', '')
                denied = isinstance(output, str) and re.search(r'permission[_ ]denied|denied by policy|tool call (?:was )?denied|user denied', output, re.I)
                exits = re.findall(r'(?:^|\r?\n)Command exited with code (-?\d+)\.?', output) if isinstance(output, str) else []
                if (info.get('error') or info.get('denied') or step.get('error') or denied
                        or status in ('ERROR', 'FAILED', 'DENIED', 'CANCELLED') or any(int(code) != 0 for code in exits)):
                    warn('tool_error_or_denial')
                if len(progress) < 16:
                    progress.append('Tool ' + name + ': ' + status + (('; exit ' + exits[-1]) if exits else ''))
    text = final
    kind = 'assistant_text'
    if text is None:
        warn('missing_final_response')
        text = '\n\n'.join(part['snapshot'] if part['snapshot'] is not None else ''.join(part['parts'])
                            for _, part in sorted(chunks.items())).strip()
        kind = 'progress'
        if not text:
            text = '\n'.join(progress)
    if not text:
        kind = 'none'
        text = ''
    # Explicitly label a bounded excerpt; do not silently truncate user content.
    if len(text) > MAX_DELIVERY_TEXT:
        text = text[:MAX_DELIVERY_TEXT - 44] + '\n[Truncated: bounded native-output excerpt]'
        warn('output_truncated')
    return dict(envelope, delivery_text=text, delivery_kind=kind, verification_warnings=warnings)


def parse_capture(stdout, stderr, returncode, *, expected_session=None, cwd=None,
                  expected_permission_mode='strict', expected_model=MODEL, allow_vendor_default=False,
                  expected_effort=None, qualified_join_override=False):
    result = _parse_verified_capture(stdout, stderr, returncode, expected_session=expected_session,
        cwd=cwd, expected_permission_mode=expected_permission_mode, expected_model=expected_model,
        allow_vendor_default=allow_vendor_default, expected_effort=expected_effort,
        qualified_join_override=qualified_join_override)
    result.update(recoverable_output(stdout, stderr, returncode, expected_session=expected_session,
        expected_model=expected_model, expected_effort=expected_effort))
    if result['outcome'] != 'completed' and not result['verification_warnings']:
        result['verification_warnings'].append('parse_uncertain')
    return result


def _parse_verified_capture(stdout, stderr, returncode, *, expected_session=None, cwd=None,
                  expected_permission_mode='strict', expected_model=MODEL, allow_vendor_default=False,
                  expected_effort=None, qualified_join_override=False):
    """Fail the one action on any native error/tool/identity ambiguity."""
    base = dict(outcome='uncertain', stdout_sha256=sha(stdout), stderr_sha256=sha(stderr),
                stdout_bytes=len(stdout), stderr_bytes=len(stderr), returncode=returncode)
    if returncode != 0 or stderr or not 0 < len(stdout) <= 262144:
        return dict(base, reason='native_error_or_diagnostic')
    try:
        if allow_vendor_default:
            if expected_model is not None:
                raise ValueError()
        else:
            exact_attempt_model(expected_model)
        lines = stdout.splitlines()
        if not 2 <= len(lines) <= MAX_NATIVE_EVENTS or any(len(line) > 65536 for line in lines):
            raise ValueError()
        rows = [decode(line, 65536) for line in lines]
        if (rows[0].get('event') != 'init' or rows[-1].get('event') != 'result'
                or any(row.get('event') != 'step_update' for row in rows[1:-1])):
            raise ValueError()
        session = rows[0]['conversation_id']
        if str(uuid.UUID(session)) != session or expected_session is not None and session != expected_session:
            raise ValueError()
        init, result = rows[0]['init'], rows[-1]['result']
        returned_model = init.get('model')
        # The default/text parser cannot opt itself into elevated native policy.
        # Only the reviewed v3 Join adapter passes this explicit parsing context.
        modes = ('strict', 'request-review', 'proceed-in-sandbox')
        if qualified_join_override is True and not allow_vendor_default:
            modes += ('always-proceed',)
        if (expected_permission_mode not in modes
                or init.get('permission_mode') != expected_permission_mode
                or cwd is not None and (not isinstance(init.get('cwd'),str) or not init['cwd'] or safe_path(init['cwd'])!=Path(cwd))
                or result.get('conversation_id') != session or result.get('status') != 'SUCCESS'
                or result.get('error') or result.get('denied_actions') or type(result.get('num_turns')) is not int
                or result['num_turns'] < 1):
            raise ValueError()
        for row in rows[1:-1]:
            step = row['step_update']
            if (step.get('conversation_id') != session
                    or step.get('step_type') not in ('user_input', 'agent_response', 'checkpoint', 'system_message')
                    or step.get('state') not in ('ACTIVE', 'DONE')
                    or type(step.get('step_index')) is not int or step['step_index'] < 0
                    or step.get('step_type') == 'system_message' and step.get('state') != 'DONE'
                    or step.get('error') or step.get('tool_info') or step.get('subagent_info')):
                raise ValueError()
        responses = [row['step_update'] for row in rows[1:-1]
                     if row['step_update'].get('step_type') == 'agent_response'
                     and row['step_update'].get('state') == 'DONE']
        inputs = [row['step_update'] for row in rows[1:-1]
                  if row['step_update'].get('step_type') == 'user_input'
                  and row['step_update'].get('state') == 'DONE']
        response = result['response']
        if (len(inputs) != 1 or len(responses) != 1
                or type(inputs[0].get('step_index')) is not int
                or type(responses[0].get('step_index')) is not int
                or not 0 <= inputs[0]['step_index'] < responses[0]['step_index']
                or not isinstance(response, str) or not response.strip()
                or len(response.encode('utf8')) > 8192):
            raise ValueError()
        if allow_vendor_default:
            try:
                resolved_returned_model(returned_model)
            except AgentUnavailable:
                # Native protocol, exact target, strict permissions, turn shape
                # and no-tool guarantees verified, but vendor omitted or did not
                # resolve an actual model ID. Remain terminal uncertain/no-replay.
                return dict(
                    base,
                    outcome='uncertain',
                    reason='native_actual_model_unavailable',
                    automatic_retry=False,
                    conversation_id=session,
                    permission_mode=init['permission_mode'],
                    native_protocol_verified=True,
                    actual_model_verified=False,
                    model=None,
                    returned_effort='unknown',
                    actual_model_status='absent' if returned_model is None else 'unresolved',
                    response_sha256=sha(response.encode('utf8')),
                    native_num_turns=result['num_turns'],
                    native_user_step_index=inputs[0]['step_index'],
                    native_response_step_index=responses[0]['step_index'],
                    used_vendor_default=True,
                    original_gui_attach=False,
                )
        elif returned_model != expected_model:
            raise ValueError()
        completed = dict(base, outcome='completed', conversation_id=session, model=returned_model,
                         permission_mode=init['permission_mode'], response=response,
                         response_sha256=sha(response.encode('utf8')), native_num_turns=result['num_turns'],
                         native_user_step_index=inputs[0]['step_index'],
                         native_response_step_index=responses[0]['step_index'],
                         usage=result.get('usage', {}), original_gui_attach=False)
        if expected_effort is not None:
            native_effort = init.get('effort')
            if native_effort is not None:
                if not isinstance(native_effort, str) or native_effort.strip().lower() != expected_effort:
                    raise ValueError()
                completed.update(returned_effort=expected_effort, effort_evidence='native-init-field')
            else:
                completed.update(returned_effort=expected_effort, effort_evidence='returned-model-catalog-variant')
        if allow_vendor_default:
            from .agy_session_selection import infer_effort_from_model
            completed.update(returned_effort=infer_effort_from_model(returned_model, init.get('effort')),
                             used_vendor_default=True)
        return completed
    except (ValueError, TypeError, KeyError, AttributeError, RecursionError, AgentUnavailable):
        return dict(base, reason='native_stream_unverified')


class AgyNative:
    def __init__(self, executable, executable_sha256, configuration_sha256, cwd, *, timeout=120,
                 configuration_version=1):
        self.executable = safe_path(executable)
        self.executable_sha256 = executable_sha256
        self.configuration_sha256 = configuration_sha256
        self.cwd = safe_path(cwd)
        if type(configuration_version) is not int or configuration_version not in (1,2,3):
            raise AgentUnavailable('headless_configuration_snapshot_version_unsupported')
        self.configuration_version = configuration_version
        if not 1 <= timeout <= self._timeout_limit():
            raise ValueError('headless_deadline_invalid')
        self.timeout = timeout
        self.terminate_owned_child = True

    def _timeout_limit(self):
        return 300

    def _stdout_limit(self):
        return 262144

    def preflight(self):
        if (executable_hash(self.executable) != self.executable_sha256
                or not self.cwd.is_dir() or not private_path(self.cwd)):
            raise AgentUnavailable('headless_executable_configuration_or_cwd_changed')
        # The historical broad customization hash includes ordinary AGENTS,
        # GEMINI and skill content. It is provenance, not tool authorization.
        # Exact literal session permissions remain sealed by HeadlessBackend.
        self.context_preflight()

    def context_preflight(self):
        # The denied-tools tier receives only inline context. Never implicitly load
        # an unreviewed repository's rules, hooks, plugins or arbitrary local files.
        if next(self.cwd.iterdir(), None) is not None:
            raise AgentUnavailable('headless_inline_cwd_must_be_empty')
        for parent in (self.cwd,) + tuple(self.cwd.parents):
            if (parent / '.git').exists() or (parent / '.agents').exists():
                raise AgentUnavailable('headless_inline_cwd_inherits_workspace')

    def session_policy(self):
        return POLICY

    def extra_cli_args(self):
        return []


    def environment(self):
        return child_environment()

    def parse_result(self,stdout,stderr,returncode,session,*,expected_model=MODEL,allow_vendor_default=False):
        return parse_capture(stdout,stderr,returncode,expected_session=session,cwd=self.cwd,
            expected_model=expected_model,allow_vendor_default=allow_vendor_default)

    def attempt_preflight(self, expected_model, *, allow_vendor_default=False):
        # This is an individual attempt pin, never a session identity or a
        # model selector. Callers still need current provenance and authority.
        if allow_vendor_default and expected_model is None:
            return
        exact_attempt_model(expected_model)

    def check_session(self, session):
        from .agy_catalog import vendor_session
        return vendor_session(session, self.cwd)

    def run(self, prompt, *, session=None, before_feed, capture_sink=None,
            expected_model=_LEGACY_ATTEMPT, selection_resolution=None):
        plan = None
        if selection_resolution is not None:
            if expected_model is not _LEGACY_ATTEMPT:
                raise AgentUnavailable('headless_attempt_model_ambiguous')
            plan = attempt_model_plan(selection_resolution)
            expected_model = plan['expected_model']
            allow_vendor_default = plan['allow_vendor_default']
        else:
            allow_vendor_default = False
            if expected_model is _LEGACY_ATTEMPT:
                if type(self.configuration_version) is not int or self.configuration_version not in (1,2):
                    raise AgentUnavailable('headless_exact_attempt_model_required')
                expected_model=MODEL  # Retain v1/v2 execution semantics only.
        self.attempt_preflight(expected_model, allow_vendor_default=allow_vendor_default)
        self.preflight()
        if session is not None:
            from .agy_presence import busy
            if busy(session):
                raise AgentUnavailable('headless_native_conversation_already_open')
            self.check_session(session)
        if not isinstance(prompt, str) or not 0 < len(prompt.encode('utf8')) <= 32768:
            raise ValueError('headless_prompt_budget')
        model_args = ([] if allow_vendor_default else ['--model', expected_model])
        argv = [str(self.executable)] + model_args + ['--input-format', 'stream-json',
                '--output-format', 'stream-json', '--print-timeout', str(self.timeout) + 's',
                '--disable-slash-commands', '--settings', json.dumps(self.session_policy(), separators=(',', ':'))]
        argv += self.extra_cli_args()
        if session is not None:
            if str(uuid.UUID(session)) != session:
                raise ValueError('headless_conversation_uuid')
            argv += ['--conversation', session]
        environment = self.environment()
        options = dict(cwd=str(self.cwd), env=environment, shell=False, stdin=subprocess.PIPE,
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        if os.name == 'nt':
            options['creationflags'] = subprocess.CREATE_NO_WINDOW
        child = subprocess.Popen(argv, **options)
        started = time.monotonic()
        buffers = {'stdout': bytearray(), 'stderr': bytearray()}
        failed = threading.Event()
        output_limited = threading.Event()
        deadline_exceeded = False

        def drain(name, pipe, limit):
            try:
                while True:
                    data = pipe.read(4096)
                    if not data:
                        break
                    if len(buffers[name]) + len(data) > limit:
                        buffers[name].extend(data[:max(0, limit-len(buffers[name]))])
                        output_limited.set()
                        failed.set()
                        if self.terminate_owned_child:
                            break
                        continue  # Drain/discard; never deadlock a graceful-only child.
                    buffers[name].extend(data)
            except OSError:
                failed.set()

        threads = [threading.Thread(target=drain, args=(name, getattr(child, name), limit), daemon=True)
                   for name, limit in (('stdout', self._stdout_limit()), ('stderr', 65536))]
        for thread in threads:
            thread.start()
        try:
            # No input is written until the exact child PID/birth is durably saved.
            # A crash in the Popen->record gap closes stdin with no submitted turn.
            identity = process_identity(child.pid)
            before_feed(identity)
            data = user_message(prompt)

            def feed():
                try:
                    child.stdin.write(data)
                    child.stdin.close()
                except (OSError, ValueError):
                    failed.set()

            feeder = threading.Thread(target=feed, daemon=True)
            feeder.start()
            while child.poll() is None:
                expired = time.monotonic() - started >= self.timeout + 5
                if failed.wait(0.02) or expired:
                    deadline_exceeded = deadline_exceeded or expired
                    failed.set()
                    if self.terminate_owned_child:
                        child.kill()  # Only this owned child handle.
                        break
                    # This explicitly selected policy never signals the native
                    # writer. Its live fence remains held until natural exit.
                    time.sleep(0.05)
            child.wait(timeout=5)
            feeder.join(timeout=1)
            for thread in threads:
                thread.join(timeout=1)
            stdout, stderr = bytes(buffers['stdout']), bytes(buffers['stderr'])
            capture_failed = False
            if capture_sink is not None:
                try:
                    capture_sink(dict(stdout=stdout.decode('utf8', errors='replace'),
                        stderr=stderr.decode('utf8', errors='replace'),
                        returncode=child.returncode, native_process=identity))
                except Exception:
                    # Optional private diagnostics must not erase current output.
                    capture_failed = True
            if failed.is_set() or feeder.is_alive() or any(thread.is_alive() for thread in threads):
                result = dict(outcome='uncertain', reason='native_pipe_or_deadline',
                    conversation_id=session, automatic_retry=False, returncode=child.returncode,
                    stdout_bytes=len(stdout), stderr_bytes=len(stderr), stdout_sha256=sha(stdout),
                    stderr_sha256=sha(stderr), native_process=identity)
                result.update(recoverable_output(stdout, stderr, child.returncode, expected_session=session,
                    expected_model=expected_model, stdout_limit=self._stdout_limit()))
                result['verification_warnings'].append('deadline_exceeded' if deadline_exceeded else 'native_pipe_or_output_limit')
                if output_limited.is_set():
                    result['verification_warnings'].append('output_truncated')
                if capture_failed:
                    result['verification_warnings'].append('diagnostic_capture_unavailable')
                return result
            if allow_vendor_default:
                result = self.parse_result(bytes(buffers['stdout']),bytes(buffers['stderr']),child.returncode,session,
                    expected_model=expected_model,allow_vendor_default=True)
            else:
                result = self.parse_result(bytes(buffers['stdout']),bytes(buffers['stderr']),child.returncode,session,
                    expected_model=expected_model)
            if plan is not None:
                result.update(model_selection_mode=plan['mode'],
                              model_effort_warning=plan['warning'],
                              fallback_reason=plan['fallback_reason'],
                              may_differ_from_last_human_selection=plan['may_differ_from_last_human_selection'])
                if result.get('outcome') == 'completed' and 'returned_effort' not in result:
                    from .agy_session_selection import infer_effort_from_model
                    result['returned_effort'] = infer_effort_from_model(result.get('model'))
            result['native_process'] = identity
            if capture_failed:
                result.setdefault('verification_warnings', []).append('diagnostic_capture_unavailable')
            return result
        finally:
            if child.poll() is None:
                if self.terminate_owned_child:
                    child.kill()
                    child.wait(timeout=5)
                else:
                    if child.stdin and not child.stdin.closed:
                        child.stdin.close()
                    child.wait()
            for pipe in (child.stdin, child.stdout, child.stderr):
                pipe.close()
