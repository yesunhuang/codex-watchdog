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
TEXT_INPUT_PREFIX = ('WatchDog headless text-only input. Do not use tools, read local files, '
                     'modify repositories or execute commands. Answer using only this text.\n\n')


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


def qualify_owned_native(native, *, child=None):
    """OS proof boundary shared by canonical bootstrap and admitted FIFO work."""
    import sys
    if sys.platform == 'darwin':
        from .agy_macos import qualify_owned_launch
        return qualify_owned_launch(native.executable, native.cwd,
                                    native.executable_sha256, child=child)
    return None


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
    qualify_owned_native(native)
    directory = runtime / KIND
    directory.mkdir(mode=0o700)
    generation = str(uuid.uuid4())
    configuration_version=getattr(native,'configuration_version',1)
    claim = dict(schema_version=configuration_version, agent_kind=KIND, generation=generation,
                 owner=owner_identity(), workspace=str(workspace), created_at=time.time(),
                 executable=str(native.executable), executable_sha256=native.executable_sha256,
                 cli_version=version, model=MODEL, policy_sha256=sha(encoded(POLICY).encode()),
                 configuration_sha256=native.configuration_sha256,
                 configuration_snapshot_version=configuration_version,inline_cwd=str(native.cwd),
                 native_stdin_sha256=sha(user_message(BIND_PROMPT)))
    write_new(directory / 'bootstrap.claim.json', claim)
    def before_feed(child):
        proof = qualify_owned_native(native, child=child)
        if proof is not None:
            write_new(directory / 'bootstrap-darwin.json', proof)
        InstructionStore._atomic_json(directory / 'native-child.json', child)
    result = native.run(BIND_PROMPT, before_feed=before_feed)
    write_new(directory / 'bootstrap.receipt.json', result)
    if result.get('outcome') != 'completed' or result.get('response', '').strip() != 'AGY_HEADLESS_BOUND':
        raise AgentUnavailable('headless_bootstrap_unverified_no_automatic_retry')
    native.check_session(result['conversation_id'])
    from .agy_catalog import directory_identity
    target = RelayTarget(KIND + ':' + sha((str(workspace) + '\0' + generation).encode())[:24],
                         result['conversation_id'], 'process_local', agent_kind=KIND,
                         owner_generation=generation)
    binding = dict(claim, runtime=str(runtime), target=target.to_dict(),
                   workspace_identity=directory_identity(workspace),
                   native_workspace_identity=directory_identity(native.cwd),
                   conversation_id=target.thread_id, original_gui_attach=False)
    from .agy_catalog import reserve_session
    reserve_session(binding)
    write_new(directory / 'binding.json', binding)
    HeadlessQueue(directory / 'queue.sqlite3', target).initialize()
    write_new(runtime / MARKER, dict(schema_version=1, agent_kind=KIND, target=target.to_dict()))
    return binding


def redacted_output(text, binding):
    # Input is inline; no credentials are loaded into the model. Still redact
    # common token forms and exact local roots before a provider notification.
    from .agy_presentation import plain_file_links
    text = plain_file_links(text)
    for path in sorted((binding['workspace'], binding['inline_cwd'], binding['runtime'], str(Path.home())), key=len, reverse=True):
        for spelling in {path, path.replace('\\', '/')}:
            text = re.sub(re.escape(spelling), '[local path]', text, flags=re.I if os.name == 'nt' else 0)
    text = re.sub(r'\b(?:xox[baprs]-[A-Za-z0-9-]+|xapp-[A-Za-z0-9-]+|sk-[A-Za-z0-9_-]{16,})\b', '[redacted token]', text)
    text = re.sub(r'(?i)\bBearer\s+[A-Za-z0-9._~+/-]+=*', 'Bearer [redacted]', text)
    text = re.sub(r'(?i)([a-z][a-z0-9+.-]{0,31}://)[^\s/@]+@', r'\1[redacted credentials]@', text)
    text = re.sub(r'\b(?:gh[pousr]_|github_pat_)[A-Za-z0-9_]{20,}\b|\bAKIA[A-Z0-9]{16}\b', '[redacted token]', text)
    text = re.sub(r'(?i)\bBasic\s+[A-Za-z0-9+/]+=*', 'Basic [redacted]', text)
    text = re.sub(r'''(?imx)(\b(?:[a-z][a-z0-9_]{0,127}_)?(?:api[_-]?(?:key|secret)|(?:access|refresh|session)[_-]?token|client[_-]?secret|secret[_-]?access[_-]?key|password|passwd)\b["']?\s*[:=]\s*)(?:"[^"\r\n]*(?:"|$)|'[^'\r\n]*(?:'|$)|[^\s,;\r\n"']+)''',
                  r'\1[redacted credential]', text)
    limit = 8192
    suffix = '\n[Excerpt truncated to the bounded Slack message limit.]'
    return text if len(text) <= limit else text[:limit-len(suffix)] + suffix


def tool_policy_label(binding):
    """Presentation only; dispatch still validates the actual pinned capability."""
    if binding.get('tool_tier') is not None:
        return binding['tool_tier']
    if binding.get('schema_version') == 4:
        return 'qualified-native-peer' if binding.get('native_policy', {}).get('schema_version') in (2, 3) else 'qualified-native-text-result'
    return 'inline-text-only'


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
        schema=self.binding.get('schema_version')
        configuration_version=self.binding.get('configuration_snapshot_version',1)
        valid_config_version=(configuration_version==schema if schema in (1,2,3) else configuration_version==3)
        if (type(schema) is not int or schema not in (1,2,3,4) or not valid_config_version
                or self.target.agent_kind != KIND
                or self.binding.get('agent_kind') != KIND
                or self.binding.get('generation') != self.target.owner_generation
                or self.binding.get('conversation_id') != self.target.thread_id
                or self.binding.get('runtime') != str(self.runtime)
                or self.binding.get('owner') != owner_identity()):
            raise AgentUnavailable('headless_binding_identity_invalid')
        if schema in (1,2):
            if self.binding.get('model') != MODEL:
                raise AgentUnavailable('headless_binding_identity_invalid')
            if self.binding.get('tool_tier') is not None:
                from .agy_workspace import WorkspaceNative,TIER
                if schema!=2 or self.binding['tool_tier']!=TIER:
                    raise AgentUnavailable('headless_workspace_tier_unsupported')
                self.native=WorkspaceNative(self.binding['executable'],self.binding['executable_sha256'],
                    self.binding['configuration_sha256'],self.binding['inline_cwd'],self.binding['workspace_grant'])
            else:
                self.native = AgyNative(self.binding['executable'], self.binding['executable_sha256'],
                                        self.binding['configuration_sha256'], self.binding['inline_cwd'],
                                        configuration_version=configuration_version)
        elif schema == 3:
            # Schema v3: explicitly consented text-only managed session supporting
            # concrete user-selected model+effort (Neon or Carbon) with strict 6-class deny.
            if (self.binding.get('tool_tier') is not None
                    or self.binding.get('text_only_consented') is not True
                    or not isinstance(self.binding.get('workspace_auto_acceptance'), dict)
                    or not isinstance(self.binding.get('native_workspace_identity'), dict)
                    or not isinstance(self.binding.get('workspace_context_sha256'), str)
                    or len(self.binding['workspace_context_sha256']) != 64):
                raise AgentUnavailable('headless_binding_identity_invalid')
            from .agy_external_output import ExternalConsentedNative
            from .agy_native import exact_attempt_model
            from .agy_session_selection import validate_selection
            bound_model, bound_effort = validate_selection(
                self.binding.get('model'), self.binding.get('effort')
            )
            exact_attempt_model(bound_model)
            self.native = ExternalConsentedNative(
                self.binding['executable'],
                self.binding['executable_sha256'],
                self.binding['configuration_sha256'],
                self.binding['inline_cwd'],
                expected_workspace_identity=self.binding['native_workspace_identity'],
                expected_context_sha256=self.binding['workspace_context_sha256'],
                effort=bound_effort,
                configuration_version=3,
            )
        else:
            # Schema v4: one explicitly qualified existing-native session preserving
            # its literal reviewed native policy through the canonical lifecycle.
            if (self.binding.get('tool_tier') is not None
                    or self.binding.get('text_only_consented') is not False
                    or not isinstance(self.binding.get('workspace_auto_acceptance'), dict)
                    or not isinstance(self.binding.get('native_workspace_identity'), dict)
                    or not isinstance(self.binding.get('workspace_context_sha256'), str)
                    or len(self.binding['workspace_context_sha256']) != 64
                    or not isinstance(self.binding.get('native_policy'), dict)):
                raise AgentUnavailable('headless_binding_identity_invalid')
            from .agy_existing_native import ExistingNativeQualified, validate_native_policy
            from .agy_join_result import native_turn_timeout
            native_policy = validate_native_policy(self.binding['native_policy'])
            if (native_policy['conversation_id'] != self.target.thread_id
                    or native_policy['model'] != self.binding.get('model')
                    or native_policy['effort'] != self.binding.get('effort')):
                raise AgentUnavailable('headless_binding_identity_invalid')
            self.native = ExistingNativeQualified(
                self.binding['executable'],
                self.binding['executable_sha256'],
                self.binding['configuration_sha256'],
                self.binding['inline_cwd'],
                expected_workspace_identity=self.binding['native_workspace_identity'],
                expected_context_sha256=self.binding['workspace_context_sha256'],
                native_policy=native_policy,
                # Historical deadlines remain the default. Longer scientific
                # turns require an explicit versioned host-qualified budget.
                timeout=native_turn_timeout(native_policy),
            )
        if self.binding.get('workspace_auto_acceptance') is not None:self.native.terminate_owned_child=False
        if self.binding.get('policy_sha256')!=sha(encoded(self.native.session_policy()).encode()):
            raise AgentUnavailable('headless_binding_policy_changed')
        self.queue = HeadlessQueue(self.directory / 'queue.sqlite3', self.target)
        self.local = threading.local()
        self.worker = None
        self._worker_lock = None
        self._custody_lock = None
        self.stop = threading.Event()
        self.busy = False
        self.diagnostic_capture = False
        self.child_projection_writable = True
        self._live_child = None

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
        from .agy_catalog import directory_identity
        for field, path in (('workspace_identity', self.binding['workspace']),
                            ('native_workspace_identity', self.binding['inline_cwd'])):
            if field in self.binding and directory_identity(Path(path)) != self.binding[field]:
                raise AgentUnavailable('headless_workspace_identity_changed')

    def _current_child_busy(self):
        # An old optional projection may be corrupt or deliberately retained.
        # Current custody comes from this worker's durably recorded live child,
        # never from an unrelated occupied lock or historical JSON alone.
        if self._live_child is not None:
            try:
                if process_identity(self._live_child['pid'])==self._live_child:
                    return True
            except (AgentUnavailable,OSError,ValueError,KeyError,TypeError):
                pass
            self._live_child=None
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
            if not (stat.S_ISREG(current.st_mode) and current.st_nlink == 1
                    and os.path.samestat(os.fstat(handle.fileno()), current)):
                return False
            custody=getattr(self._custody_lock,'_handle',None)
            if custody is None or custody.closed:return False
            from .agy_catalog import custody_path
            current=custody_path(self.binding).lstat()
            return stat.S_ISREG(current.st_mode) and current.st_nlink==1 and os.path.samestat(os.fstat(custody.fileno()),current)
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
            if self.binding.get('tool_tier') is not None:
                from .agy_workspace import require_native_acceptance
                require_native_acceptance(self)
            elif self.binding.get('workspace_auto_acceptance') is not None:
                from .agy_workspace_authority import require
                require(self)
            from .agy_handoff import paused
            handed_off = paused(self)
            if not handed_off:
                self.native.preflight()
                self.native.check_session(target.thread_id)
            if not handed_off and not self._current_child_busy():
                from .agy_presence import busy
                if busy(target.thread_id):
                    raise AgentUnavailable('headless_native_conversation_already_open')
            if not self.queue.capacity():
                raise AgentUnavailable('headless_fifo_full')
        return owner

    @contextmanager
    def admission_guard(self, target):
        from .agy_workspace_authority import guard
        with guard(self),FileLock(self.directory / 'admission.lock'):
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
        if self.binding.get('workspace_auto_acceptance') is not None:
            from .agy_workspace_authority import require
            require(self)
        from .agy_catalog import reserve_session
        custody=reserve_session(self.binding)
        with FileLock(custody) as shared,FileLock(self.directory / 'worker.lock') as lifetime:
            with FileLock(self.directory / 'admission.lock'):
                owner = dict(schema_version=1, target=self.target.to_dict(), owner=owner_identity(),
                             process=process_identity(os.getpid()), worker_epoch=str(uuid.uuid4()), state='running',
                             custody_resource=str(custody))
                InstructionStore._atomic_json(self.directory / 'owner.json', owner)
                self.worker = owner
                self._worker_lock = lifetime
                self._custody_lock = shared
                if (self.binding.get('enrollment_native_process') is not None
                        and self.binding.get('workspace_auto_acceptance') is None and not (self.directory/'handoff.json').exists()):
                    InstructionStore._atomic_json(self.directory/'handoff.json',dict(schema_version=1,
                        target=self.target.to_dict(),owner=self.binding['owner'],
                        request_id=self.binding['enrollment_request_id'],worker_epoch=owner['worker_epoch'],
                        worker_process=owner['process'],phase='enrolled_interactive',
                        requested_at=time.time(),interactive_process=self.binding['enrollment_native_process'],
                        vendor_cursor=self.binding['enrollment_vendor_cursor']))
            try:
                yield self
            finally:
                try:
                    with FileLock(self.directory / 'admission.lock'):
                        InstructionStore._atomic_json(self.directory / 'owner.json', dict(owner, state='stopped'))
                finally:
                    self.worker = None
                    self._worker_lock = None
                    self._custody_lock = None

    def work_once(self, notifier):
        if self.worker is None or not self._owns_lifetime(self.worker):
            raise AgentUnavailable('headless_worker_not_owned')
        self._check_paths()
        from .agy_handoff import paused
        with FileLock(self.directory / 'admission.lock'):
            if paused(self):
                return dict(status='handoff_paused')
        if not self.queue.has_pending():
            return dict(status='idle')  # No binary hashing/native inspection on idle ticks.
        if self.binding.get('tool_tier') is not None:
            from .agy_workspace import require_native_acceptance
            require_native_acceptance(self)
        if self._current_child_busy():
            return dict(status='native_child_still_live')  # No signal or old-input replay.
        from .agy_presence import busy
        if busy(self.target.thread_id):
            return dict(status='native_conversation_still_open')
        self.native.preflight()
        self.native.check_session(self.target.thread_id)
        qualify_owned_native(self.native)
        from .agy_workspace_authority import guard
        with guard(self),FileLock(self.directory / 'admission.lock'):
            if self.binding.get('workspace_auto_acceptance') is not None:
                from .agy_workspace_authority import require
                require(self)
            if paused(self):
                return dict(status='handoff_paused')
            work = self.queue.take()
            if work is not None:
                # The drain observer cannot mark ready in the claim->Popen gap.
                self.busy = True
        if work is None:
            return dict(status='idle')
        stdin_sha256 = None
        try:
            if not 0 <= time.time() - work['admitted'] < 72 * 3600:
                raise AgentUnavailable('headless_source_expired')
            prefix = (
                'WatchDog input for this qualified existing native session. '
                'Preserve existing native policy and report any refusal honestly.\n\n'
                if self.binding.get('schema_version') == 4
                else TEXT_INPUT_PREFIX
            )
            if self.binding.get('tool_tier') is not None:
                from .agy_workspace import command
                prefix=('WatchDog input for this explicitly authorized workspace coding tier. '
                    'Read/edit only this project under its pinned scope. Do not change Git, '
                    'permissions, settings, hooks, credentials, or run unapproved commands. '
                    'Do not retry a denied command outside the sandbox. Report denials as '
                    'incomplete. The only permitted test command is exactly:\n'
                    +command(self.binding['workspace_grant'])+'\n\n')
                if self.binding['workspace_grant'].get('policy_version')==3:
                    prefix=('WatchDog input for this approved project. Use only the reviewed assignment file paths, '
                        'pinned guarded test runner and literal native Git command grants. Preserve the project workflow, '
                        'concurrent work and exact branch/origin; do not expand permissions, run unapproved commands, '
                        'change credentials/settings or retry a denied/uncertain action. Run the guarded test after edits '
                        'before staging/committing/pushing. Report any unavailable scope honestly.\n\n')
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
                     executable_sha256=self.binding['executable_sha256'], model=self.binding['model'],
                     policy_sha256=self.binding['policy_sha256'], owner=self.binding['owner'],
                     worker_epoch=self.worker['worker_epoch'], claimed_at=time.time()))
            def before_feed(child):
                self._check_paths()
                proof = qualify_owned_native(self.native, child=child)
                if proof is not None:
                    write_new(attempts / (attempt_key + '.darwin.json'), proof)
                if self.binding.get('workspace_auto_acceptance') is not None:
                    from .agy_workspace_authority import require
                    require(self)
                if read_json(self.directory / 'owner.json', 8192) != self.worker:
                    raise AgentUnavailable('headless_owner_changed_before_native_input')
                if self.child_projection_writable:
                    InstructionStore._atomic_json(self.directory / 'native-child.json', child)
                write_new(attempts / (attempt_key + '.process.json'), child)
                self._live_child=dict(child)
            def capture_sink(capture):
                directory = self.directory / 'diagnostic-captures'
                directory.mkdir(mode=0o700, exist_ok=True)
                write_new(directory / (sha(work['input_id'].encode()) + '.json'), capture)
            run_kwargs = dict(session=self.target.thread_id, before_feed=before_feed,
                              capture_sink=capture_sink if self.diagnostic_capture else None)
            if self.binding.get('schema_version') in (3, 4):
                run_kwargs['expected_model'] = self.binding['model']
            result = self.native.run(native_prompt, **run_kwargs)
            if result.get('outcome')=='completed' and self.binding.get('tool_tier') is not None:
                self._check_paths()
                from .agy_workspace import require_native_acceptance
                require_native_acceptance(self)
        except Exception as error:
            prior = result if 'result' in locals() and isinstance(result, dict) else {}
            result = dict(prior, outcome='uncertain', reason=type(error).__name__)
            if prior:
                result['verification_warnings'] = list(dict.fromkeys(
                    list(prior.get('verification_warnings', ())) + ['post_IO_context_drift']))
        finally:
            self.busy = False
        return self._finish_work(work, result, notifier, stdin_sha256=stdin_sha256)

    def _finish_work(self, work, result, notifier, *, stdin_sha256):
        """Single canonical queue-result/notification path for accepted native IO."""
        if self.worker is None or not self._owns_lifetime(self.worker):
            raise AgentUnavailable('headless_completed_result_requires_owned_worker')
        if result.get('outcome') == 'completed' and self.binding.get('schema_version') in (3, 4):
            from .agy_external_output import reason as safe_reason
            from .agy_workspace_authority import require
            try:
                self._check_paths()
                require(self)
            except Exception as error:
                # Execution qualification drift changes confidence, not the
                # independently authenticated recipient route in the notifier.
                result = dict(
                    result,
                    outcome='uncertain',
                    native_outcome='completed',
                    native_completed=True,
                    verification_warning_reason=safe_reason(error),
                    verification_warnings=list(dict.fromkeys(
                        list(result.get('verification_warnings', ())) + ['post_IO_context_drift'])),
                )
        result.update(input_id=work['input_id'], payload_sha256=work['payload_sha256'],
                      native_stdin_sha256=stdin_sha256,
                      target=self.target.to_dict(), worker_epoch=self.worker['worker_epoch'],
                      completed_at=time.time(), automatic_retry=False)
        self.queue.finish(work, result)
        result['notification'] = self._publish_output(work, result, notifier)
        return {key: value for key, value in result.items() if key not in ('response', 'usage', 'delivery_text')}

    def _publish_output(self, work, result, notifier):
        """The one canonical result publisher, separate from native execution."""
        self._check_paths()
        if (result.get('target') != self.target.to_dict()
                or result.get('input_id') != work['input_id']
                or result.get('payload_sha256') != work['payload_sha256']):
            raise AgentUnavailable('headless_output_receipt_identity_changed')
        key = sha(work['input_id'].encode())
        # Retained status-only claims are historical one-shot effects too.
        if any((self.directory/'notifications'/name).exists() for name in
               (key+'.claim.json', 'failure-'+key+'.claim.json')):
            return dict(status='duplicate', automatic_retry=False)
        # One claim before notify; a crash-left claim is terminal. Existing
        # notifier also durably claims the actual provider payload/address.
        claims = self.directory / 'notifications'
        claims.mkdir(mode=0o700, exist_ok=True)
        path = claims / (sha(work['input_id'].encode()) + '.claim.json')
        text = result.get('response') if result['outcome'] == 'completed' else result.get('delivery_text') or result.get('response')
        if not isinstance(text, str) or not text.strip():
            text = ('Retained native output could not be verified for this delivery.'
                    if 'capture_unverified' in result.get('verification_warnings', ())
                    else 'No readable native output retained.')
        if result['outcome'] != 'completed':
            warnings = list(result.get('verification_warnings', ()))
            if result.get('stderr_bytes', 0): warnings.append('stderr_present')
            if not warnings: warnings.append('parse_uncertain')
            warnings = [w for w in dict.fromkeys(warnings) if isinstance(w, str) and re.fullmatch(r'[A-Za-z_]{1,64}', w)]
            kind = 'Assistant text (unverified)' if result.get('delivery_kind') == 'assistant_text' or result.get('response') else 'Stream/progress excerpt'
            text = ('\u26a0\ufe0f UNVERIFIED / PARTIAL \u2014 native run not confirmed complete\n'
                    + 'Warnings: ' + ', '.join(warnings) + '\n'
                    + f'Process exit: {result.get("returncode", "unknown")}; sequence {work["seq"]}.\n'
                    + kind + ':\n' + text)
        rendered = redacted_output(text, self.binding)
        output_hash = result['response_sha256'] if result['outcome']=='completed' else sha(rendered.encode())
        try:
            write_new(path, dict(input_id=work['input_id'], response_sha256=output_hash,
                                 native_outcome=result['outcome'], automatic_retry=False))
        except FileExistsError:
            return dict(status='duplicate', automatic_retry=False)
        from .agy_presentation import managed_presentation
        from .notifications import NotificationEvent
        event = NotificationEvent(self.target.workspace_id, 'agy_headless_result',
            sha((work['input_id'] + '\0' + output_hash).encode()),
            '[WatchDog] Antigravity CLI completed' if result['outcome']=='completed' else '\u26a0\ufe0f UNVERIFIED / PARTIAL \u2014 native run not confirmed complete',
            rendered, relay_target=self.target,
            source_thread_id=self.target.thread_id, source_born=result['completed_at'],
            presentation=managed_presentation(self.target.thread_id, model=result.get('model'),
                                              effort=self.binding.get('effort')))
        try:
            notified = notifier.notify(event).to_dict()
        except Exception as error:
            notified = dict(status='delivery_failed', error_type=type(error).__name__, automatic_retry=False)
        write_new(path.with_name(path.name.replace('.claim.', '.receipt.')), notified)
        return notified

    def complete_owned_bootstrap(self, input_id, prompt, result, notifier):
        """Adopt this process's preclaimed new-UUID bootstrap through canonical FIFO.

        The workspace intent and child identity were durable BEFORE native input,
        when the vendor had not yet supplied its UUID. This operation records
        that authenticated IO in the target FIFO; it never invokes a model.
        """
        from .agy_workspace_authority import guard, require
        from .agy_presence import busy
        from .agy_catalog import exact_uuid
        exact_uuid(input_id)
        if (self.binding.get('schema_version') != 3 or self.worker is None
                or not self._owns_lifetime(self.worker)):
            raise AgentUnavailable('headless_owned_bootstrap_requires_current_text_worker')
        with guard(self), FileLock(self.directory / 'admission.lock'):
            require(self)
            self._check_paths()
            self.native.preflight()
            self.native.check_session(self.target.thread_id)
            control = safe_path(self.binding['workspace_auto_acceptance']['control'])
            key = sha(input_id.encode())
            claim_path = safe_path(control / 'requests' / (key + '.claim.json'))
            process_path = safe_path(control / 'requests' / (key + '.process.json'))
            for path in (claim_path, process_path):
                if not private_path(path) or path.stat().st_nlink != 1:
                    raise AgentUnavailable('headless_owned_bootstrap_source_untrusted')
            claim = read_json(claim_path, 8192)
            child = read_json(process_path, 4096)
            if (claim.get('request_id') != input_id or claim.get('mode') != 'new-text-only'
                    or claim.get('generation') != self.target.owner_generation
                    or claim.get('controller') != self.worker['process']
                    or claim.get('model') != self.binding['model']
                    or claim.get('effort') != self.binding['effort']
                    or claim.get('prompt_sha256') != sha(prompt.encode())
                    or result.get('conversation_id') != self.target.thread_id
                    or result.get('model') != self.binding['model']
                    or result.get('permission_mode') != 'strict'
                    or result.get('outcome') != 'completed'
                    or result.get('native_process') != child
                    or busy(self.target.thread_id) or self._current_child_busy()):
                raise AgentUnavailable('headless_owned_bootstrap_source_mismatch')
            if not 0 <= time.time() - claim['at'] < 72 * 3600:
                raise AgentUnavailable('headless_owned_bootstrap_source_expired')
            # The source claim is the original external-attempt authority. FIFO
            # timestamps here describe adoption, without backdating a new claim.
            if self.queue.has_pending():
                raise AgentUnavailable('headless_owned_bootstrap_fifo_not_empty')
            if self.queue.enqueue(input_id, prompt, 'bootstrap') != 'enqueued':
                raise AgentUnavailable('headless_owned_bootstrap_already_recorded')
            work = self.queue.take()
            if work is None or work['input_id'] != input_id:
                raise AgentUnavailable('headless_owned_bootstrap_fifo_changed')
            result = dict(result, owned_source=dict(claim_sha256=sha(claim_path.read_bytes()),
                claimed_at=claim['at'], process_sha256=sha(process_path.read_bytes())))
            return self._finish_work(work, result, notifier,
                stdin_sha256=sha(user_message(TEXT_INPUT_PREFIX + prompt)))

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
            if self.binding.get('tool_tier') is not None:
                from .agy_workspace import require_native_acceptance
                require_native_acceptance(self)
            elif self.binding.get('workspace_auto_acceptance') is not None:
                from .agy_workspace_authority import require
                require(self)
            peer_git = False
            if self.binding.get('schema_version') == 4:
                from .agy_existing_native import validate_native_policy
                policy = validate_native_policy(self.binding['native_policy'])
                self.native.preflight()
                peer_git = policy.get('schema_version') in (2, 3) and policy['capabilities']['git_wake']
                if not peer_git:
                    return dict(status='git_capability_unqualified', upstream_oid=oid,
                                target=self.target.to_dict())
            prompt = ('A newly advertised upstream Git tip was observed in your explicitly '
                      'bound workspace. Explain the update status using only this metadata. '
                      'No repository read, fetch, merge or other tool is authorized.\n' +
                      encoded(dict(branch=observation.branch, upstream=observation.upstream,
                                   head_oid=observation.head_oid, upstream_oid=oid,
                                   topology=observation.topology)))
            if self.binding.get('tool_tier') is not None:
                prompt=('A NEW independent upstream Git event was observed for this project. '
                    'Do not retry any previously denied action. Read the current README.md '
                    'and the live project to identify a new actionable code task. If present, '
                    'perform that bounded code task and run the one permitted test; otherwise '
                    'report the review findings. Do not fetch, '
                    'pull, merge, stage, commit or push; Git changes remain Codex-owned. '
                    'If the task requires unavailable upstream content, report that limit.\n'
                    +encoded(dict(branch=observation.branch,upstream=observation.upstream,
                        head_oid=observation.head_oid,upstream_oid=oid,topology=observation.topology)))
                if self.binding['workspace_grant'].get('policy_version')==3:
                    prompt=('A NEW independent upstream Git tip was observed in this exact approved project. '
                        'Inspect the approved project workflow and use only your explicit project file/test/Git grants. '
                        'Synchronize non-destructively with fetch and fast-forward if safe; never force, reset, '
                        'overwrite concurrent work or replay a previously claimed/uncertain action. Read the newest '
                        'relevant progress report comment, perform only an actionable authorized task, test any '
                        'changes with your approved guarded runner, and check staged scope before a scoped commit '
                        'and non-force push. If scope, grant or concurrent state is unclear, preserve it and report '
                        'the exact blocker. No task means no invented code work. These Git operations belong to '
                        'the native developer, never the WatchDog daemon.\n'
                        +encoded(dict(branch=observation.branch,upstream=observation.upstream,
                            head_oid=observation.head_oid,upstream_oid=oid,topology=observation.topology)))
            if peer_git:
                from .agy_join_result import git_tool_guidance
                prompt = ('A NEW independent upstream Git tip was observed in your exact joined project. '
                    'Use your existing user-approved native file/shell/Git/MCP/build rights and live AGENTS role; '
                    'this event adds no new permissions. Anchor AGENTS/progress reads and repository file '
                    'operations to repo_root below, and run Git as git -C <repo_root> so native working-directory '
                    'history cannot select a different checkout. The qualified session already selects sandbox '
                    'and permission settings. Follow each runtime tool\'s declared argument schema; '
                    'use only supported fields within your existing authority and do not invent '
                    'per-call permission fields. '
                    + f'This native turn has a {self.native.timeout}-second wall-time limit. '
                    'Finish at a safe checkpoint before it; a larger project time limit does not extend '
                    'this turn. Do not start another long step that would prevent a final checkpoint '
                    'within this limit. '
                    + git_tool_guidance(policy, platform=os.name) +
                    'Read the relevant current project progress comment. '
                    'Safely fetch and fast-forward or coordinate under the project workflow; preserve concurrent '
                    'work, science and unrelated files. Perform only the actionable authorized task, validate '
                    'the scoped staged diff and relevant tests, then make your own scoped commit and normal '
                    'non-force push if the task requires publication. Never force/reset, overwrite others, '
                    'invent work or replay a previously claimed/uncertain effect. If a native permission, '
                    'approval, branch or task boundary blocks progress, preserve evidence and report it. '
                    'These Git writes belong to you, the native project Agent, never the WatchDog daemon.\n'
                    + encoded(dict(repo_root=observation.repo_root, branch=observation.branch, upstream=observation.upstream,
                        head_oid=observation.head_oid, upstream_oid=oid, topology=observation.topology)))
            status = self.queue.enqueue(self.queue.git_input_id(oid), prompt, 'git', oid=oid)
            InstructionStore._atomic_json(path, current)
            return dict(status=status, upstream_oid=oid, target=self.target.to_dict())
