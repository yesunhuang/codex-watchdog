"""Official agy text-only protocol. No GUI attach, credentials or shell bridge."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import threading
import time
import uuid

from .agent_dispatch import AgentUnavailable
from .antigravity_hook import decode, safe_path
from .antigravity_windows import private_path

MODEL = 'gemini-4-neon-high'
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


def customization_snapshot(home=None, *, version=1):
    """Version1 retains exact historical pins; v2 separates trust UI metadata.

    Only the vendor's workspace-trust list is excluded in v2. Permissions,
    model, billing, hooks, MCP, rules and unknown settings remain pinned.
    """
    if type(version) is not int or version not in (1,2):
        raise AgentUnavailable('headless_configuration_snapshot_version_unsupported')
    home = Path.home() if home is None else Path(home)
    rows = []
    for name in ('.agents/AGENTS.md', '.agents/GEMINI.md', '.gemini/AGENTS.md',
                 '.gemini/GEMINI.md', '.gemini/config/AGENTS.md', '.gemini/config/GEMINI.md',
                 '.gemini/config/config.json', '.gemini/config/hooks.json',
                 '.gemini/config/mcp_config.json', '.gemini/antigravity-cli/settings.json'):
        path = home / name
        row = [name, path.exists()]
        if path.exists():
            safe_path(path)
            if not path.is_file() or path.stat().st_size > 262144:
                raise AgentUnavailable('headless_customization_budget')
            raw = path.read_bytes()
            if version == 2 and name == '.gemini/antigravity-cli/settings.json':
                settings = decode(raw,262144)
                trusted = settings.pop('trustedWorkspaces',[])
                if (not isinstance(trusted,list) or len(trusted)>1024
                        or any(not isinstance(value,str) or len(value)>4096 for value in trusted)):
                    raise AgentUnavailable('headless_workspace_trust_metadata_invalid')
                raw = json.dumps(settings,sort_keys=True,separators=(',',':')).encode()
            row.append(sha(raw))
        rows.append(row)
    for name in ('.gemini/config/plugins', '.gemini/config/sidecars', '.gemini/config/agents',
                 '.gemini/config/rules', '.gemini/config/skills', '.gemini/skills',
                 '.gemini/antigravity-cli/skills'):
        path = home / name
        names = []
        if path.exists():
            safe_path(path)
            if not path.is_dir():
                raise AgentUnavailable('headless_customization_type')
            for index, entry in enumerate(path.iterdir()):
                if index >= 64:
                    raise AgentUnavailable('headless_customization_budget')
                names.append(entry.name)
        rows.append([name, path.exists(), sorted(names)])
    value = rows if version == 1 else dict(schema_version=2,rows=rows)
    return sha(json.dumps(value, sort_keys=True).encode())


def parse_capture(stdout, stderr, returncode, *, expected_session=None, cwd=None, expected_permission_mode='strict'):
    """Fail the one action on any native error/tool/identity ambiguity."""
    base = dict(outcome='uncertain', stdout_sha256=sha(stdout), stderr_sha256=sha(stderr),
                stdout_bytes=len(stdout), stderr_bytes=len(stderr), returncode=returncode)
    if returncode != 0 or stderr or not 0 < len(stdout) <= 262144:
        return dict(base, reason='native_error_or_diagnostic')
    try:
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
        if (expected_permission_mode not in ('strict','request-review')
                or init.get('model') != MODEL or init.get('permission_mode') != expected_permission_mode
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
        return dict(base, outcome='completed', conversation_id=session, model=init['model'],
                    permission_mode=init['permission_mode'], response=response,
                    response_sha256=sha(response.encode('utf8')), native_num_turns=result['num_turns'],
                    native_user_step_index=inputs[0]['step_index'],
                    native_response_step_index=responses[0]['step_index'],
                    usage=result.get('usage', {}), original_gui_attach=False)
    except (ValueError, TypeError, KeyError, AttributeError, RecursionError):
        return dict(base, reason='native_stream_unverified')


class AgyNative:
    def __init__(self, executable, executable_sha256, configuration_sha256, cwd, *, timeout=120,
                 configuration_version=1):
        self.executable = safe_path(executable)
        self.executable_sha256 = executable_sha256
        self.configuration_sha256 = configuration_sha256
        self.cwd = safe_path(cwd)
        if type(configuration_version) is not int or configuration_version not in (1,2):
            raise AgentUnavailable('headless_configuration_snapshot_version_unsupported')
        self.configuration_version = configuration_version
        if not 1 <= timeout <= 300:
            raise ValueError('headless_deadline_invalid')
        self.timeout = timeout
        self.terminate_owned_child = True

    def preflight(self):
        if (executable_hash(self.executable) != self.executable_sha256
                or customization_snapshot(version=self.configuration_version) != self.configuration_sha256
                or not self.cwd.is_dir() or not private_path(self.cwd)):
            raise AgentUnavailable('headless_executable_configuration_or_cwd_changed')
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

    def parse_result(self,stdout,stderr,returncode,session):
        return parse_capture(stdout,stderr,returncode,expected_session=session,cwd=self.cwd)

    def check_session(self, session):
        from .agy_catalog import vendor_session
        return vendor_session(session, self.cwd)

    def run(self, prompt, *, session=None, before_feed, capture_sink=None):
        self.preflight()
        if session is not None:
            from .agy_presence import busy
            if busy(session):
                raise AgentUnavailable('headless_native_conversation_already_open')
            self.check_session(session)
        if not isinstance(prompt, str) or not 0 < len(prompt.encode('utf8')) <= 32768:
            raise ValueError('headless_prompt_budget')
        argv = [str(self.executable), '--model', MODEL, '--input-format', 'stream-json',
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

        def drain(name, pipe, limit):
            try:
                while True:
                    data = pipe.read(4096)
                    if not data:
                        break
                    if len(buffers[name]) + len(data) > limit:
                        failed.set()
                        if self.terminate_owned_child:
                            break
                        continue  # Drain/discard; never deadlock a graceful-only child.
                    buffers[name].extend(data)
            except OSError:
                failed.set()

        threads = [threading.Thread(target=drain, args=(name, getattr(child, name), limit), daemon=True)
                   for name, limit in (('stdout', 262144), ('stderr', 65536))]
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
                if failed.wait(0.02) or time.monotonic() - started >= self.timeout + 5:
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
            if failed.is_set() or feeder.is_alive() or any(thread.is_alive() for thread in threads):
                return dict(outcome='uncertain', reason='native_pipe_or_deadline',
                            conversation_id=session, automatic_retry=False)
            if capture_sink is not None:
                capture_sink(dict(stdout=bytes(buffers['stdout']).decode('utf8', errors='replace'),
                    stderr=bytes(buffers['stderr']).decode('utf8', errors='replace'),
                    returncode=child.returncode, native_process=identity))
            result = self.parse_result(bytes(buffers['stdout']),bytes(buffers['stderr']),child.returncode,session)
            result['native_process'] = identity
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
