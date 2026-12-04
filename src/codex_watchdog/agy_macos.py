"""Read-only exact CLI presence on macOS; never a model or GUI attach.

The vendor UUID comes from indexed metadata and its existing presence resource.
A sole opener is insufficient: repeat the native held-lock, process-generation,
image and cwd evidence. Unknown evidence blocks custody, not other sessions.
"""
import ctypes
import os
from pathlib import Path
import socket
import stat
import subprocess
import sys
import time

from .agent_dispatch import AgentUnavailable
from .agy_catalog import directory_identity, exact_uuid, vendor_session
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
