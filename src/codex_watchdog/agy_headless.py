"""One explicitly owned official CLI conversation; separate from every editor.

The initial policy accepts inline text only. The observed Git workspace is an
explicit routing boundary, not a grant for Gemini to read/write files or run Git.
"""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import socket
import stat
import threading
import time
from types import SimpleNamespace
import uuid

from .agent_dispatch import AgentUnavailable
from .agent_runtime import MARKER, require_runtime_kind
from .agy_native import AgyNative, MODEL, POLICY, process_identity, sha, user_message
from .agy_queue import HeadlessQueue, encoded
from .antigravity_hook import read_json, safe_path
from .antigravity_windows import private_path
from .git_adapter import LocalGitAdapter
from .models import utc_now
from .queue_wake import QueueReceipt
from .relay import RelayTarget
from .storage import FileLock, InstructionStore, StoreBusyError

KIND = 'agy-headless'
BIND_PROMPT = ('This is the first controlled turn of an explicitly owned WatchDog headless '
               'text-only session. Do not use tools or read files. Reply exactly: AGY_HEADLESS_BOUND')


def write_new(path, value):
    with Path(path).open('xb') as stream:
        stream.write((encoded(value) + '\n').encode('utf8'))
        stream.flush()
        os.fsync(stream.fileno())


def owner_identity():
    if os.name != 'nt':
        return dict(host=socket.gethostname(), user='uid:' + str(os.getuid()))
    import ctypes
    from ctypes import wintypes as w
    from .windows_vscode_discovery import Win32ProcessReader
    reader = Win32ProcessReader()
    reader._kernel.LocalFree.argtypes = (ctypes.c_void_p,)
    handles = []
    value = reader._sid(reader._kernel.GetCurrentProcess(), handles)
    if value is None:
        raise AgentUnavailable('headless_os_user_unavailable')
    output = w.LPWSTR()
    reader._security.ConvertSidToStringSidW.argtypes = (ctypes.c_void_p, ctypes.POINTER(w.LPWSTR))
    try:
        if not reader._security.ConvertSidToStringSidW(value[1], ctypes.byref(output)):
            raise AgentUnavailable('headless_os_user_unavailable')
        return dict(host=socket.gethostname(), user=output.value)
    finally:
        if output:
            reader._kernel.LocalFree(output)
        for handle in handles:
            reader._kernel.CloseHandle(handle)


def initialize(runtime, workspace, native, *, version):
    """Explicit opt-in only. A crash-left first invocation is never repeated."""
    runtime, workspace = safe_path(runtime), safe_path(workspace)
    if (not workspace.is_dir() or not private_path(workspace) or workspace == native.cwd
            or runtime == workspace or workspace in runtime.parents):
        raise AgentUnavailable('headless_explicit_private_workspace_required')
    # A separate, empty runtime prevents a second listener on production parents.
    runtime.mkdir(mode=0o700, parents=False, exist_ok=True)
    if not private_path(runtime) or next(runtime.iterdir(), None) is not None:
        raise AgentUnavailable('headless_new_private_runtime_required')
    native.preflight()
    directory = runtime / KIND
    directory.mkdir(mode=0o700)
    generation = str(uuid.uuid4())
    claim = dict(schema_version=1, agent_kind=KIND, generation=generation,
                 owner=owner_identity(), workspace=str(workspace), created_at=time.time(),
                 executable=str(native.executable), executable_sha256=native.executable_sha256,
                 cli_version=version, model=MODEL, policy_sha256=sha(encoded(POLICY).encode()),
                 configuration_sha256=native.configuration_sha256, inline_cwd=str(native.cwd),
                 native_stdin_sha256=sha(user_message(BIND_PROMPT)))
    write_new(directory / 'bootstrap.claim.json', claim)
    result = native.run(BIND_PROMPT, before_feed=lambda child:
        InstructionStore._atomic_json(directory / 'native-child.json', child))
    write_new(directory / 'bootstrap.receipt.json', result)
    if result.get('outcome') != 'completed' or result.get('response', '').strip() != 'AGY_HEADLESS_BOUND':
        raise AgentUnavailable('headless_bootstrap_unverified_no_automatic_retry')
    target = RelayTarget(KIND + ':' + sha((str(workspace) + '\0' + generation).encode())[:24],
                         result['conversation_id'], 'process_local', agent_kind=KIND,
                         owner_generation=generation)
    binding = dict(claim, runtime=str(runtime), target=target.to_dict(),
                   conversation_id=target.thread_id, original_gui_attach=False)
    write_new(directory / 'binding.json', binding)
    HeadlessQueue(directory / 'queue.sqlite3', target).initialize()
    write_new(runtime / MARKER, dict(schema_version=1, agent_kind=KIND, target=target.to_dict()))
    return binding


def redacted_output(text, binding):
    # Input is inline; no credentials are loaded into the model. Still redact
    # common token forms and exact local roots before a provider notification.
    for path in (binding['workspace'], binding['inline_cwd'], binding['runtime'], str(Path.home())):
        text = text.replace(path, '[local path]').replace(path.replace('\\', '/'), '[local path]')
    text = re.sub(r'\b(?:xox[baprs]-[A-Za-z0-9-]+|sk-[A-Za-z0-9_-]{16,})\b', '[redacted token]', text)
    text = re.sub(r'(?i)\bBearer\s+[A-Za-z0-9._~+/-]+=*', 'Bearer [redacted]', text)
    return text[:8192]


class HeadlessBackend:
    def __init__(self, runtime):
        self.runtime = safe_path(runtime)
        self.directory = self.runtime / KIND
        self.binding_path = self.directory / 'binding.json'
        self.binding = read_json(self.binding_path, 32768)
        self.target = RelayTarget.from_dict(self.binding['target'])
        marker = require_runtime_kind(self.runtime, KIND)
        if marker.get('target') != self.target.to_dict():
            raise AgentUnavailable('headless_runtime_marker_target_changed')
        if (self.binding.get('schema_version') != 1 or self.target.agent_kind != KIND
                or self.binding.get('agent_kind') != KIND
                or self.binding.get('generation') != self.target.owner_generation
                or self.binding.get('conversation_id') != self.target.thread_id
                or self.binding.get('runtime') != str(self.runtime)
                or self.binding.get('owner') != owner_identity()
                or self.binding.get('model') != MODEL
                or self.binding.get('policy_sha256') != sha(encoded(POLICY).encode())):
            raise AgentUnavailable('headless_binding_identity_invalid')
        self.native = AgyNative(self.binding['executable'], self.binding['executable_sha256'],
                                self.binding['configuration_sha256'], self.binding['inline_cwd'])
        self.queue = HeadlessQueue(self.directory / 'queue.sqlite3', self.target)
        self.local = threading.local()
        self.worker = None
        self._worker_lock = None
        self.stop = threading.Event()
        self.busy = False
        self.diagnostic_capture = False
        self.child_projection_writable = True

    def _check_paths(self):
        if require_runtime_kind(self.runtime, KIND).get('target') != self.target.to_dict():
            raise AgentUnavailable('headless_runtime_marker_target_changed')
        for path in (self.runtime, self.directory, self.binding_path, self.queue.path,
                     Path(self.binding['workspace'])):
            safe_path(path)
            if not private_path(path):
                raise AgentUnavailable('headless_acl_changed')
        if read_json(self.binding_path, 32768) != self.binding or self.binding['owner'] != owner_identity():
            raise AgentUnavailable('headless_binding_changed')

    def _current_child_busy(self):
        path = safe_path(self.directory / 'native-child.json')
        if not path.exists():
            return False
        safe_path(path)
        metadata = path.lstat()
        if not stat.S_ISREG(metadata.st_mode) or metadata.st_nlink != 1 or not private_path(path):
            raise AgentUnavailable('headless_child_projection_path_untrusted')
        try:
            old = read_json(path, 4096)
            expected = {'pid','birth','image'} if os.name == 'nt' else {'pid','birth'}
            if (set(old) != expected or type(old.get('pid')) is not int or not 0 < old['pid'] <= 0xffffffff
                    or not isinstance(old.get('birth'), str) or not 0 < len(old['birth']) <= 128):
                raise ValueError('historical_child_projection_unrecognized')
            return process_identity(old['pid']) == old
        except (AgentUnavailable, OSError, ValueError, KeyError, TypeError):
            # Optional historical projection is not native authority. Keep its
            # bytes intact; the exact live presence fence still gates dispatch.
            self.child_projection_writable = False
            return False

    def _owns_lifetime(self, owner):
        # Native admission is local to this exact worker instance. A matching
        # JSON PID plus somebody else's occupied lock is never a capability.
        lock = self._worker_lock
        handle = getattr(lock, '_handle', None)
        if (self.worker != owner or owner.get('process') != process_identity(os.getpid())
                or handle is None or handle.closed):
            return False
        try:
            current = (self.directory / 'worker.lock').lstat()
            return (stat.S_ISREG(current.st_mode) and current.st_nlink == 1
                    and os.path.samestat(os.fstat(handle.fileno()), current))
        except (OSError, ValueError):
            return False

    def available(self, target, *, for_admission=True):
        self._check_paths()
        if target != self.target:
            raise AgentUnavailable('headless_target_generation_changed')
        owner = read_json(self.directory / 'owner.json', 8192)
        if (owner.get('target') != target.to_dict() or owner.get('owner') != owner_identity()
                or owner.get('state') != 'running'
                or process_identity(owner['process']['pid']) != owner['process']):
            raise AgentUnavailable('headless_worker_not_current')
        # A durable JSON PID alone is not liveness: the worker's lifetime lock
        # must also be occupied. Publication and admission share a separate fence.
        try:
            with FileLock(self.directory / 'worker.lock'):
                raise AgentUnavailable('headless_worker_lock_unheld')
        except StoreBusyError:
            pass
        if for_admission:
            if not self._owns_lifetime(owner):
                raise AgentUnavailable('headless_worker_lifetime_not_owned')
            self.native.preflight()
            if not self._current_child_busy():
                from .agy_presence import busy
                if busy(target.thread_id):
                    raise AgentUnavailable('headless_native_conversation_already_open')
            if not self.queue.capacity():
                raise AgentUnavailable('headless_fifo_full')
        return owner

    @contextmanager
    def admission_guard(self, target):
        with FileLock(self.directory / 'admission.lock'):
            try:
                owner = self.available(target)
            except Exception as error:
                raise AgentUnavailable('headless_owner_unavailable_before_claim') from error
            self.local.owner = owner
            try:
                yield owner
            finally:
                self.local.owner = None

    def dispatch_target(self, target, instruction_id, prompt, source):
        owner = getattr(self.local, 'owner', None)
        if owner is None or self.available(target) != owner:
            raise AgentUnavailable('headless_admission_capability_required')
        status = self.queue.enqueue(instruction_id, prompt, source)
        return QueueReceipt(instruction_id, target.thread_id, status, '', '', 0,
                            queue_message_id=instruction_id, deduplicated=status == 'duplicate')

    @contextmanager
    def own_worker(self):
        self._check_paths()
        with FileLock(self.directory / 'worker.lock') as lifetime:
            with FileLock(self.directory / 'admission.lock'):
                owner = dict(schema_version=1, target=self.target.to_dict(), owner=owner_identity(),
                             process=process_identity(os.getpid()), worker_epoch=str(uuid.uuid4()), state='running')
                InstructionStore._atomic_json(self.directory / 'owner.json', owner)
                self.worker = owner
                self._worker_lock = lifetime
            try:
                yield self
            finally:
                try:
                    with FileLock(self.directory / 'admission.lock'):
                        InstructionStore._atomic_json(self.directory / 'owner.json', dict(owner, state='stopped'))
                finally:
                    self.worker = None
                    self._worker_lock = None

    def work_once(self, notifier):
        if self.worker is None or not self._owns_lifetime(self.worker):
            raise AgentUnavailable('headless_worker_not_owned')
        self._check_paths()
        if not self.queue.has_pending():
            return dict(status='idle')  # No binary hashing/native inspection on idle ticks.
        if self._current_child_busy():
            return dict(status='native_child_still_live')  # No signal or old-input replay.
        from .agy_presence import busy
        if busy(self.target.thread_id):
            return dict(status='native_conversation_still_open')
        self.native.preflight()
        with FileLock(self.directory / 'admission.lock'):
            work = self.queue.take()
        if work is None:
            return dict(status='idle')
        self.busy = True
        stdin_sha256 = None
        try:
            if not 0 <= time.time() - work['admitted'] < 72 * 3600:
                raise AgentUnavailable('headless_source_expired')
            prefix = ('WatchDog headless text-only input. Do not use tools, read local files, '
                      'modify repositories or execute commands. Answer using only this text.\n\n')
            native_prompt = prefix + work['prompt']
            stdin_sha256 = sha(user_message(native_prompt))
            attempts = self.directory / 'native-attempts'
            attempts.mkdir(mode=0o700, exist_ok=True)
            safe_path(attempts)
            if not private_path(attempts):
                raise AgentUnavailable('headless_native_attempt_acl')
            attempt_key = sha(work['input_id'].encode())
            write_new(attempts / (attempt_key + '.claim.json'),
                dict(schema_version=1, input_id=work['input_id'], target=self.target.to_dict(),
                     payload_sha256=work['payload_sha256'], native_stdin_sha256=stdin_sha256,
                     executable_sha256=self.binding['executable_sha256'], model=MODEL,
                     policy_sha256=self.binding['policy_sha256'], owner=self.binding['owner'],
                     worker_epoch=self.worker['worker_epoch'], claimed_at=time.time()))
            def before_feed(child):
                self._check_paths()
                if read_json(self.directory / 'owner.json', 8192) != self.worker:
                    raise AgentUnavailable('headless_owner_changed_before_native_input')
                if self.child_projection_writable:
                    InstructionStore._atomic_json(self.directory / 'native-child.json', child)
                write_new(attempts / (attempt_key + '.process.json'), child)
            def capture_sink(capture):
                directory = self.directory / 'diagnostic-captures'
                directory.mkdir(mode=0o700, exist_ok=True)
                write_new(directory / (sha(work['input_id'].encode()) + '.json'), capture)
            result = self.native.run(native_prompt, session=self.target.thread_id, before_feed=before_feed,
                                     capture_sink=capture_sink if self.diagnostic_capture else None)
        except Exception as error:
            result = dict(outcome='uncertain', reason=type(error).__name__)
        finally:
            self.busy = False
        result.update(input_id=work['input_id'], payload_sha256=work['payload_sha256'],
                      native_stdin_sha256=stdin_sha256,
                      target=self.target.to_dict(), worker_epoch=self.worker['worker_epoch'],
                      completed_at=time.time(), automatic_retry=False)
        self.queue.finish(work, result)
        if result['outcome'] == 'completed':
            # One claim before notify; a crash-left claim is terminal. Existing
            # notifier also durably claims the actual provider payload/address.
            claims = self.directory / 'notifications'
            claims.mkdir(mode=0o700, exist_ok=True)
            path = claims / (sha(work['input_id'].encode()) + '.claim.json')
            write_new(path, dict(input_id=work['input_id'], response_sha256=result['response_sha256']))
            from .notifications import NotificationEvent
            event = NotificationEvent(self.target.workspace_id, 'agy_headless_result',
                sha((work['input_id'] + '\0' + result['response_sha256']).encode()),
                '[WatchDog] Antigravity headless completed',
                redacted_output(result['response'], self.binding), relay_target=self.target,
                source_thread_id=self.target.thread_id, source_born=result['completed_at'])
            notified = notifier.notify(event).to_dict()
            write_new(path.with_name(path.name.replace('.claim.', '.receipt.')), notified)
        return {key: value for key, value in result.items() if key not in ('response', 'usage')}

    def observe_git(self, adapter=None):
        self._check_paths()
        observation = (adapter or LocalGitAdapter()).observe(Path(self.binding['workspace']))
        if observation.blockers or observation.status != 'observed':
            return dict(status='git_blocked', blockers=list(observation.blockers))
        identity = dict(repo_root=observation.repo_root, branch=observation.branch, upstream=observation.upstream)
        path = self.directory / 'git-current.json'
        current = dict(schema_version=1, target=self.target.to_dict(), identity=identity,
                       upstream_oid=observation.upstream_oid)
        with FileLock(self.directory / 'admission.lock'):
            if not path.exists():
                InstructionStore._atomic_json(path, current)
                return dict(status='git_baselined')
            previous = read_json(path, 8192)
            if previous.get('target') != self.target.to_dict() or previous.get('identity') != identity:
                raise AgentUnavailable('headless_git_source_changed')
            if previous['upstream_oid'] == observation.upstream_oid:
                return dict(status='git_unchanged')
            if observation.topology not in ('remote_ahead', 'remote_changed', 'diverged'):
                return dict(status='git_ineligible', topology=observation.topology)
            # Existing LocalGitAdapter has verified stable root/branch/auth and
            # exact upstream advertisement. Unknown/non-FF changes are explained,
            # never automatically pulled or treated as a Git-write authorization.
            oid = observation.upstream_oid
            prompt = ('A newly advertised upstream Git tip was observed in your explicitly '
                      'bound workspace. Explain the update status using only this metadata. '
                      'No repository read, fetch, merge or other tool is authorized.\n' +
                      encoded(dict(branch=observation.branch, upstream=observation.upstream,
                                   head_oid=observation.head_oid, upstream_oid=oid,
                                   topology=observation.topology)))
            status = self.queue.enqueue(self.queue.git_input_id(oid), prompt, 'git', oid=oid)
            InstructionStore._atomic_json(path, current)
            return dict(status=status, upstream_oid=oid, target=self.target.to_dict())
