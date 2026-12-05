"""Read-only exact CLI presence on macOS; never a model or GUI attach.

The vendor UUID comes from indexed metadata and its existing presence resource.
A sole opener is insufficient: repeat the native held-lock, process-generation,
image and cwd evidence. Unknown evidence blocks custody, not other sessions.
"""
import ctypes
import os
from pathlib import Path
import re
import socket
import stat
import subprocess
import sys
import time

from .agent_dispatch import AgentUnavailable
from .agy_catalog import directory_identity, exact_uuid, vendor_session
from .agy_native import executable_hash
from .agy_presence import busy, presence_path
from .antigravity_hook import safe_path
from .antigravity_windows import private_path, trusted_tool_path
from .observed_writer import _darwin_birth
from .writer_process import _darwin_resource_process


def _refuse(reason):
    raise AgentUnavailable('headless_macos_' + reason)


def _identity(path, *, directory=False, tool=False):
    path = safe_path(path)
    value = path.lstat()
    correct_type = stat.S_ISDIR(value.st_mode) if directory else stat.S_ISREG(value.st_mode)
    if (not correct_type or not (trusted_tool_path(path) if tool else private_path(path))
            or not directory and value.st_nlink != 1):
        _refuse('path_untrusted')
    return (value.st_dev, value.st_ino, value.st_uid, value.st_mode,
            value.st_size, value.st_mtime_ns, value.st_ctime_ns)


def _image(pid):
    api = ctypes.CDLL('/usr/lib/libproc.dylib', use_errno=True)
    function = api.proc_pidpath
    function.argtypes = (ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32)
    function.restype = ctypes.c_int
    buffer = ctypes.create_string_buffer(4096)
    count = function(pid, buffer, len(buffer))
    if not 0 < count < len(buffer) or not buffer.value:
        _refuse('image_unavailable')
    return safe_path(Path(os.fsdecode(buffer.value)))


def _cwd(pid):
    # One PID and one kernel cwd descriptor, never a process/history traversal.
    # Darwin bounds the single native path by MAXPATHLEN. Refuse diagnostics.
    result = subprocess.run(['/usr/sbin/lsof', '-nP', '-a', '-p', str(pid),
        '-d', 'cwd', '-F', 'pufDint'], stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=2,
        env={'PATH': '/usr/bin:/bin', 'LANG': 'C', 'LC_ALL': 'C'}, check=False)
    if result.returncode or result.stderr or not 0 < len(result.stdout) <= 16384:
        _refuse('cwd_unavailable')
    fields = {}
    for line in result.stdout.decode('utf8', errors='strict').splitlines():
        if not line or line[0] in fields:
            _refuse('cwd_ambiguous')
        fields[line[0]] = line[1:]
    if (set(fields) != set('pufDint') or fields['p'] != str(pid)
            or fields['u'] != str(os.getuid()) or fields['f'] != 'cwd'
            or fields['t'] != 'DIR'):
        _refuse('cwd_ambiguous')
    path = safe_path(Path(fields['n']))
    identity = _identity(path, directory=True)
    if int(fields['D'], 16) != identity[0] or int(fields['i']) != identity[1]:
        _refuse('cwd_replaced')
    return str(path), identity


def process_snapshot(pid):
    """Current-user effective/real UID and microsecond birth via libproc."""
    if sys.platform != 'darwin' or type(pid) is not int or not 0 < pid < 2**31:
        _refuse('process_unavailable')
    before = _darwin_birth(pid)
    image = _image(pid)
    image_identity = _identity(image, tool=True)
    cwd, cwd_identity = _cwd(pid)
    if _darwin_birth(pid) != before or _identity(image, tool=True) != image_identity:
        _refuse('process_changed')
    return dict(pid=pid, birth=before, uid=os.getuid(), image=str(image),
                image_identity=list(image_identity), cwd=cwd,
                cwd_identity=list(cwd_identity[:4]))


def qualify_owned_launch(executable, workspace, expected_sha256, *, child=None):
    """Qualify a Google-signed owned headless child, never an existing TUI.

    Called before launch and again before the owning parent feeds stdin.
    This grants no tools and never acquires another conversation's writer lock.
    """
    if sys.platform != 'darwin':
        _refuse('platform_unavailable')
    executable, workspace = safe_path(executable), safe_path(workspace)
    image = _identity(executable, tool=True)
    root = _identity(workspace, directory=True)
    if executable_hash(executable) != expected_sha256:
        _refuse('executable_changed')
    requirement = '=anchor apple generic and certificate leaf[subject.OU] = "EQHXZ8M8AV"'
    checked = subprocess.run(['/usr/bin/codesign', '--verify', '--strict', '-R', requirement,
        str(executable)], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, timeout=10, check=False)
    if checked.returncode:
        _refuse('google_signature_unverified')
    result = dict(uid=os.getuid(), executable_identity=list(image), workspace_identity=list(root[:4]),
                  google_signature_verified=True, owned_child=False)
    if child is not None:
        process = process_snapshot(child['pid'])
        if (process['birth'] != child['birth'] or process['image'] != str(executable)
                or process['image_identity'] != list(image) or process['cwd'] != str(workspace)
                or _darwin_parent_pid(child['pid']) != os.getpid()):
            _refuse('owned_child_identity_changed')
        if process_snapshot(child['pid']) != process:
            _refuse('owned_child_identity_changed')
        result.update(owned_child=True, process=process, parent_pid=os.getpid())
    if (_identity(executable, tool=True) != image
            or _identity(workspace, directory=True) != root):
        _refuse('owned_launch_paths_changed')
    return result


def native_owner(session, workspace, executable, *, expected=None):
    """Return exact held interactive CLI proof, or None for verified idle.

    This does not grant execution. A caller still needs current vendor model/
    effort/policy, consent and its own managed-handoff/admission fences.
    """
    try:
        if sys.platform != 'darwin':
            _refuse('platform_unavailable')
        exact_uuid(session)
        workspace, executable = safe_path(workspace), safe_path(executable)
        root = directory_identity(workspace)
        image_identity = _identity(executable, tool=True)
        resource = safe_path(presence_path(session))
        identity = _identity(resource)
        if resource.stat().st_size != 0 or not private_path(resource.parent):
            _refuse('presence_untrusted')
        started = time.monotonic()
        if not busy(session):
            # A released presence resource alone never proves an expected live
            # author exited. Refuse takeover; the managed layer must requalify.
            if expected is not None:
                _refuse('expected_author_exit_unverified')
            if _identity(resource) != identity:
                _refuse('presence_changed')
            return None
        pid = _darwin_resource_process(resource)
        if pid is None:
            _refuse('sole_held_owner_unavailable')
        first = process_snapshot(pid)
        if (first['image'] != str(executable) or first['image_identity'] != list(image_identity)
                or first['cwd'] != str(workspace)):
            _refuse('native_scope_mismatch')
        if expected is not None and first != expected:
            _refuse('expected_generation_changed')
        if (_darwin_resource_process(resource) != pid or not busy(session)
                or _identity(resource) != identity or process_snapshot(pid) != first
                or directory_identity(workspace) != root
                or _identity(executable, tool=True) != image_identity
                or time.monotonic() - started > 12):
            _refuse('native_generation_changed')
        return dict(schema_version=1, platform='darwin', host=socket.gethostname(),
            conversation_id=session, workspace=root, process=first,
            presence=dict(path=str(resource), identity=list(identity)),
            sole_held_native_owner=True, execution_authorized=False,
            model=None, effort=None, model_evidence='not_observed', original_gui_attach=False)
    except AgentUnavailable:
        raise
    except (OSError, ValueError, TypeError, subprocess.SubprocessError):
        _refuse('native_evidence_unavailable')


def _birth_key(birth):
    if not isinstance(birth, str):
        _refuse('birth_invalid')
    match = re.fullmatch(r'darwin:(\d+):(\d+)', birth)
    if match is None:
        _refuse('birth_invalid')
    return (int(match.group(1)), int(match.group(2)))


def _darwin_parent_pid(pid):
    if sys.platform != 'darwin' or type(pid) is not int or not 0 < pid < 2**31:
        _refuse('parent_unavailable')
    if pid == os.getpid():
        return os.getppid()
    result = subprocess.run(
        ['/bin/ps', '-o', 'ppid=', '-p', str(pid)],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=2,
        env={'PATH': '/bin:/usr/bin', 'LANG': 'C', 'LC_ALL': 'C'},
        check=False,
    )
    if result.returncode or result.stderr or not 0 < len(result.stdout) <= 64:
        _refuse('parent_unavailable')
    text = result.stdout.decode('ascii', errors='strict').strip()
    if not text.isdigit():
        _refuse('parent_unavailable')
    parent = int(text)
    if not 0 < parent < 2**31:
        _refuse('parent_unavailable')
    return parent


def _stdin_is_pipe():
    try:
        return stat.S_ISFIFO(os.fstat(0).st_mode)
    except OSError:
        return False


def authenticate_callback(
    raw,
    session,
    workspace,
    executable,
    *,
    expected_sha256,
    database=None,
    reader=None,
    callback_pid=None,
    parent_pid=None,
    stdin_is_pipe=None,
):
    """Correlate live macOS status-line callback with its direct held native CLI parent.

    Permits direct held native CLI parent (proved by C661) or, only for the
    current frozen process, at most one direct same-image own bootloader parent
    below the held native CLI parent. Resamples held owner, process identities,
    parent edges, executable SHA, cursor, and stdin pipe after metadata. Never
    confers tool policy or managed execution authority.
    """
    try:
        injected = reader is not None
        if not injected and (
            callback_pid not in (None, os.getpid())
            or parent_pid is not None
            or stdin_is_pipe is not None
        ):
            _refuse('callback_live_overrides_forbidden')
        if not injected and sys.platform != 'darwin':
            _refuse('platform_unavailable')
        exact_uuid(session)
        from .agy_model_context import digest
        digest(expected_sha256)
        workspace, executable = safe_path(workspace), safe_path(executable)
        callback_pid = os.getpid() if callback_pid is None else callback_pid
        if type(callback_pid) is not int or not 0 < callback_pid < 2**31:
            _refuse('callback_pid_invalid')

        owner_fn = reader.native_owner if injected else native_owner
        snap_fn = reader.process_snapshot if injected else process_snapshot
        ppid_fn = (
            parent_pid
            if parent_pid is not None
            else (reader.parent_pid if injected else _darwin_parent_pid)
        )
        vendor_fn = reader.vendor_session if injected and hasattr(reader, 'vendor_session') else vendor_session
        hash_fn = reader.executable_hash if injected and hasattr(reader, 'executable_hash') else executable_hash
        pipe_fn = stdin_is_pipe if stdin_is_pipe is not None else _stdin_is_pipe

        started = time.monotonic()
        if not pipe_fn():
            _refuse('callback_stdin_not_pipe')
        if hash_fn(executable) != expected_sha256:
            _refuse('executable_changed')
        before_owner = owner_fn(session, workspace, executable)
        if not isinstance(before_owner, dict) or before_owner.get('sole_held_native_owner') is not True:
            _refuse('native_owner_unavailable')
        before_vendor = vendor_fn(session, workspace, database=database, allow_empty=True)
        native = before_owner['process']
        child = snap_fn(callback_pid)
        callback_image = safe_path(Path(sys.executable).resolve())
        if (
            child.get('uid') != native.get('uid')
            or child.get('image') != str(callback_image)
        ):
            _refuse('callback_image_or_uid_mismatch')

        direct_pid = ppid_fn(callback_pid)
        wrapper = None
        if direct_pid == native['pid']:
            pass
        elif callback_pid == os.getpid() and getattr(sys, 'frozen', False) is True:
            wrapper = snap_fn(direct_pid)
            if (
                wrapper.get('uid') != child['uid']
                or wrapper.get('image') != child['image']
                or ppid_fn(wrapper['pid']) != native['pid']
            ):
                _refuse('callback_native_origin_unproven')
        else:
            _refuse('callback_native_origin_unproven')

        chain = [native] + ([wrapper] if wrapper is not None else []) + [child]
        if len({item['pid'] for item in chain}) != len(chain):
            _refuse('callback_native_origin_unproven')
        births = [_birth_key(item.get('birth')) for item in chain]
        if any(earlier > later for earlier, later in zip(births, births[1:])):
            _refuse('callback_native_origin_unproven')

        from .agy_observation import statusline_metadata
        metadata = statusline_metadata(raw, session, workspace)

        after_owner = owner_fn(session, workspace, executable, expected=native)
        after_vendor = vendor_fn(session, workspace, database=database, allow_empty=True)
        expected_direct = wrapper['pid'] if wrapper is not None else native['pid']
        wrapper_changed = wrapper is not None and (
            snap_fn(wrapper['pid']) != wrapper
            or ppid_fn(wrapper['pid']) != native['pid']
        )
        if (
            after_owner != before_owner
            or after_vendor != before_vendor
            or hash_fn(executable) != expected_sha256
            or snap_fn(callback_pid) != child
            or ppid_fn(callback_pid) != expected_direct
            or wrapper_changed
            or not pipe_fn()
            or time.monotonic() - started > 12
        ):
            _refuse('callback_sample_changed')

        native_writer = dict(pid=native['pid'], birth=native['birth'], image=native['image'])
        native_cursor = {
            key: before_vendor[key] for key in ('conversation_id', 'step_count', 'last_user_step_index')
        }
        return dict(
            metadata,
            callback_origin_authenticated=True,
            callback_frozen_bootloader_verified=wrapper is not None,
            platform='darwin',
            native_writer=native_writer,
            native_cursor=native_cursor,
            workspace=before_owner['workspace'],
            executable_sha256=expected_sha256,
            observed_at=time.time(),
            provenance='authenticated-native-statusline-observation-v1',
            effective_policy_authenticated=False,
            execution_authorized=False,
        )
    except AgentUnavailable:
        raise
    except (OSError, ValueError, TypeError, KeyError, AttributeError, subprocess.SubprocessError):
        _refuse('callback_inspection_unavailable')


def observe_session(session, workspace, executable, *, database=None):
    """One indexed vendor lookup plus exact OS point checks. No writes/calls."""
    vendor = vendor_session(session, workspace, database=database)
    reason = None
    try:
        owner = native_owner(session, workspace, executable)
    except AgentUnavailable as error:
        owner, reason = None, str(error)
    return dict(schema_version=1, conversation_id=session, vendor=vendor,
        native_owner=owner, native_reason=reason,
        status='unverified' if reason else 'interactive' if owner is not None else 'idle',
        execution_authorized=False, original_gui_attach=False)
