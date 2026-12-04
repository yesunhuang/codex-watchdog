"""Bounded read-only Linux proof of an exact existing CLI presence holder.

The caller supplies a reviewed executable digest and exact workspace. This
reader neither authenticates a vendor nor grants execution. It reads no agent
history, model catalog, configuration, environment or conversation content.
"""
from contextlib import contextmanager
import hashlib
import os
from pathlib import Path
import socket
import stat
import sys
import time
import uuid

from .agent_dispatch import AgentUnavailable
from .agy_catalog import directory_identity, vendor_session
from .antigravity_hook import safe_path


LOCK_BYTES = 1024 * 1024
PROCESS_BYTES = 16384
IMAGE_BYTES = 350000000


def _refuse(reason):
    raise AgentUnavailable('headless_linux_' + reason)


def _read(path, limit):
    with path.open('rb') as stream:
        data = stream.read(limit + 1)
    if len(data) > limit:
        _refuse('metadata_budget')
    return data


def _stamp(value):
    return (value.st_dev, value.st_ino, value.st_mode, value.st_uid,
            value.st_nlink, value.st_size, value.st_mtime_ns, value.st_ctime_ns)


def _holder(raw, device, inode):
    """Whole-file FLOCK owner only; waiters are not current owners."""
    if len(raw) > LOCK_BYTES:
        _refuse('metadata_budget')
    owners = set()
    for line in raw.splitlines():
        fields = line.split()
        if len(fields) < 6 or b'->' in fields:
            continue
        try:
            major, minor, number = fields[5].split(b':')
            matches = (int(major, 16), int(minor, 16), int(number)) == (*device, inode)
        except ValueError:
            continue  # An unrelated unparseable resource cannot supply proof.
        if not matches:
            continue
        if (len(fields) != 8 or fields[1:4] != [b'FLOCK', b'ADVISORY', b'WRITE']
                or fields[6:] != [b'0', b'EOF'] or not fields[4].isdigit()):
            _refuse('presence_lock_kind_unverified')
        owners.add(int(fields[4]))
    if len(owners) != 1 or not 0 < next(iter(owners)) < 2**31:
        _refuse('presence_owner_unavailable')
    return owners.pop()


class ProcReader:
    def __init__(self):
        if sys.platform != 'linux' or os.getuid() == 0:
            _refuse('unprivileged_linux_required')
        self.uid = os.getuid()
        self.host = socket.gethostname()

    def metadata(self, path, *, directory=False, tool=False):
        path = Path(path)
        if not path.is_absolute() or path.resolve(strict=True) != path:
            _refuse('canonical_path_required')
        value = path.lstat()
        if (not (stat.S_ISDIR(value.st_mode) if directory else stat.S_ISREG(value.st_mode))
                or value.st_uid not in ({self.uid, 0} if tool else {self.uid})
                or value.st_mode & 0o022 or not directory and value.st_nlink != 1):
            _refuse('path_untrusted')
        return _stamp(value)

    def device(self, number):
        return os.major(number), os.minor(number)

    @contextmanager
    def open_presence(self, path):
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        try:
            yield _stamp(os.fstat(descriptor))
        finally:
            os.close(descriptor)  # Our inspection descriptor only.

    def locks(self):
        return _read(Path('/proc/locks'), LOCK_BYTES)

    def digest(self, path):
        before = self.metadata(path, tool=True)
        if not 0 < before[5] <= IMAGE_BYTES:
            _refuse('image_budget')
        digest = hashlib.sha256()
        with Path(path).open('rb') as stream:
            total = 0
            while True:
                block = stream.read(1048576)
                if not block:
                    break
                total += len(block)
                if total > before[5]:
                    _refuse('image_changed')
                digest.update(block)
        if total != before[5] or self.metadata(path, tool=True) != before:
            _refuse('image_changed')
        return digest.hexdigest()

    def process(self, pid):
        if type(pid) is not int or not 0 < pid < 2**31:
            _refuse('process_unavailable')
        directory = Path('/proc') / str(pid)
        if directory.stat().st_uid != self.uid:
            _refuse('foreign_process')
        raw = _read(directory/'stat', PROCESS_BYTES)
        head, separator, tail = raw.rpartition(b') ')
        fields = tail.split()
        if (not separator or not head.startswith((str(pid) + ' (').encode())
                or len(fields) < 20 or fields[0] in (b'Z', b'X', b'x')
                or not fields[1].isdigit() or not 0 <= int(fields[1]) < 2**31
                or not fields[19].isdigit() or int(fields[19]) <= 0):
            _refuse('process_unavailable')
        statuses = [line.split()[1:] for line in _read(directory/'status', PROCESS_BYTES).splitlines()
                    if line.startswith(b'Uid:')]
        if len(statuses) != 1 or statuses[0] != [str(self.uid).encode()] * 4:
            _refuse('foreign_process')
        boot = _read(Path('/proc/sys/kernel/random/boot_id'), 128).decode('ascii').strip()
        if str(uuid.UUID(boot)) != boot:
            _refuse('boot_identity_unavailable')
        return dict(process=dict(pid=pid, birth='linux:{}:{}'.format(boot, int(fields[19]))),
                    ppid=int(fields[1]),
                    image=os.readlink(directory/'exe'), native_cwd=os.readlink(directory/'cwd'),
                    mapped_image=_stamp((directory/'exe').stat()))

    def system_shell(self):
        """Resolve exact root-owned canonical /bin/sh; never $SHELL or $PATH."""
        shell = Path('/bin/sh').resolve(strict=True)
        stamp = self.metadata(shell, tool=True)
        if stamp[3] != 0:
            _refuse('system_shell_untrusted')
        return dict(path=str(shell), stamp=stamp)

    def stdin_pipe(self, pid):
        """Verify fd 0 is a current-user readable anonymous kernel pipe."""
        if type(pid) is not int or not 0 < pid < 2**31 or pid != os.getpid():
            _refuse('callback_stdin_unverified')
        info = os.fstat(0)
        if not stat.S_ISFIFO(info.st_mode) or info.st_uid != self.uid:
            _refuse('callback_stdin_not_pipe')
        proc_dir = Path('/proc') / str(pid)
        link = os.readlink(proc_dir / 'fd' / '0')
        if link != 'pipe:[{}]'.format(info.st_ino):
            _refuse('callback_stdin_not_pipe')
        fdinfo = _read(proc_dir / 'fdinfo' / '0', PROCESS_BYTES)
        flags = [
            line.split()[1]
            for line in fdinfo.splitlines()
            if line.startswith(b'flags:') and len(line.split()) == 2
        ]
        if len(flags) != 1:
            _refuse('callback_stdin_not_pipe')
        mode = int(flags[0], 8)
        if (mode & 3) != os.O_RDONLY:
            _refuse('callback_stdin_not_pipe')
        return (info.st_dev, info.st_ino, info.st_uid, link)


def current_owner(session, *, executable, cwd, expected_sha256, expected_process=None,
                  home=None, reader=None):
    """Proof for a *live* writer; absence/refusal never authorizes a managed turn.

    Fits PassiveObserver's ``custody_reader(exact_uuid)`` via a root/pin-bound
    closure. Model/effort and provider grants are intentionally not inputs.
    """
    try:
        if not isinstance(session, str) or str(uuid.UUID(session)) != session:
            _refuse('exact_session_required')
        if (not isinstance(expected_sha256, str) or len(expected_sha256) != 64
                or any(c not in '0123456789abcdef' for c in expected_sha256)):
            _refuse('reviewed_executable_pin_required')
        reader = reader or ProcReader()
        executable, cwd = Path(executable), Path(cwd)
        root = Path.home() if home is None else Path(home)
        resource = root/'.gemini/antigravity-cli/presence'/(session + '.lock')
        reader.metadata(resource.parent, directory=True)
        resource_before = reader.metadata(resource)
        image_before = reader.metadata(executable, tool=True)
        cwd_before = reader.metadata(cwd, directory=True)
        if resource_before[5] != 0 or reader.digest(executable) != expected_sha256:
            _refuse('resource_or_image_changed')
        with reader.open_presence(resource) as opened:
            if opened != resource_before:
                _refuse('presence_replaced')
            pid = _holder(reader.locks(), reader.device(opened[0]), opened[1])
            native = reader.process(pid)
            if (native['image'] != str(executable) or native['native_cwd'] != str(cwd)
                    or native['mapped_image'] != image_before
                    or expected_process is not None and native['process'] != expected_process):
                _refuse('native_identity_mismatch')
            if (reader.process(pid) != native
                    or _holder(reader.locks(), reader.device(opened[0]), opened[1]) != pid
                    or reader.metadata(resource) != opened
                    or reader.metadata(executable, tool=True) != image_before
                    or reader.metadata(cwd, directory=True) != cwd_before):
                _refuse('native_generation_changed')
        return dict(platform='linux', conversation_id=session, process=native['process'],
                    uid=reader.uid, host=reader.host, image=str(executable),
                    executable_sha256=expected_sha256, native_cwd=str(cwd),
                    presence=dict(path=str(resource), device=opened[0], inode=opened[1]),
                    custody='live-native-writer', execution_authorized=False)
    except AgentUnavailable:
        raise
    except (OSError, ValueError, UnicodeError, TypeError, KeyError):
        _refuse('owner_inspection_unavailable')


def _birth_parts(birth):
    if not isinstance(birth, str):
        _refuse('birth_invalid')
    parts = birth.split(':')
    if len(parts) != 3 or parts[0] != 'linux' or not parts[2].isdigit():
        _refuse('birth_invalid')
    boot, ticks = parts[1], int(parts[2])
    if str(uuid.UUID(boot)) != boot or ticks <= 0:
        _refuse('birth_invalid')
    return boot, ticks


def authenticate_callback(
    raw,
    session,
    workspace,
    executable,
    *,
    expected_sha256,
    database=None,
    home=None,
    reader=None,
    callback_pid=None,
    stdin_pipe=None,
    system_shell=None,
):
    """Correlate a live Linux status-line callback with its held native CLI writer.

    Permits direct held native parent or at most one OS-resolved root-owned
    /bin/sh intermediary (matching A664 Linux CLI capture), plus at most one
    direct same-image own frozen bootloader parent only when callback_pid is the
    actual current process and sys.frozen is True. Resamples FLOCK owner, boot/
    birth ancestry, images, executable SHA, cursor, workspace, and stdin pipe
    after metadata. Never confers tool policy or managed execution authority.
    """
    try:
        injected = reader is not None
        if not injected and (
            callback_pid not in (None, os.getpid())
            or home is not None
            or stdin_pipe is not None
            or system_shell is not None
        ):
            _refuse('callback_live_overrides_forbidden')
        if not injected and sys.platform != 'linux':
            _refuse('platform_unavailable')
        if not isinstance(session, str) or str(uuid.UUID(session)) != session:
            _refuse('exact_session_required')
        if (not isinstance(expected_sha256, str) or len(expected_sha256) != 64
                or any(c not in '0123456789abcdef' for c in expected_sha256)):
            _refuse('reviewed_executable_pin_required')
        workspace, executable = safe_path(workspace), safe_path(executable)
        callback_pid = os.getpid() if callback_pid is None else callback_pid
        if type(callback_pid) is not int or not 0 < callback_pid < 2**31:
            _refuse('callback_pid_invalid')

        reader = reader or ProcReader()
        pipe_fn = stdin_pipe if stdin_pipe is not None else reader.stdin_pipe
        shell_fn = system_shell if system_shell is not None else reader.system_shell
        vendor_fn = reader.vendor_session if injected and hasattr(reader, 'vendor_session') else vendor_session
        workspace_fn = (
            reader.workspace_identity if injected and hasattr(reader, 'workspace_identity') else directory_identity
        )

        started = time.monotonic()
        before_pipe = pipe_fn(callback_pid)
        if not before_pipe:
            _refuse('callback_stdin_not_pipe')
        before_owner = current_owner(
            session,
            executable=executable,
            cwd=workspace,
            expected_sha256=expected_sha256,
            home=home,
            reader=reader,
        )
        before_workspace = workspace_fn(workspace)
        before_vendor = vendor_fn(session, workspace, database=database, allow_empty=True)
        native_pid = before_owner['process']['pid']
        native_proc = reader.process(native_pid)
        if native_proc['process'] != before_owner['process']:
            _refuse('native_identity_mismatch')

        child = reader.process(callback_pid)
        callback_image = safe_path(Path(sys.executable).resolve(strict=True))
        cb_image_stamp = reader.metadata(callback_image, tool=True)
        if child['image'] != str(callback_image) or child['mapped_image'] != cb_image_stamp:
            _refuse('callback_image_mismatch')

        direct_pid = child.get('ppid')
        if type(direct_pid) is not int or not 0 < direct_pid < 2**31:
            _refuse('callback_native_origin_unproven')

        wrapper = None
        shell = None
        shell_info = None
        if direct_pid == native_pid:
            pass
        else:
            parent = reader.process(direct_pid)
            parent_ppid = parent.get('ppid')
            if (
                callback_pid == os.getpid()
                and getattr(sys, 'frozen', False) is True
                and parent['image'] == child['image']
                and parent['mapped_image'] == child['mapped_image']
            ):
                wrapper = parent
                if parent_ppid == native_pid:
                    pass
                else:
                    shell_info = shell_fn()
                    if not isinstance(shell_info, dict) or shell_info['stamp'][3] != 0:
                        _refuse('system_shell_untrusted')
                    shell = reader.process(parent_ppid)
                    if (
                        shell['image'] != shell_info['path']
                        or shell['mapped_image'] != shell_info['stamp']
                        or shell.get('ppid') != native_pid
                    ):
                        _refuse('callback_native_origin_unproven')
            else:
                shell_info = shell_fn()
                if not isinstance(shell_info, dict) or shell_info['stamp'][3] != 0:
                    _refuse('system_shell_untrusted')
                shell = parent
                if (
                    shell['image'] != shell_info['path']
                    or shell['mapped_image'] != shell_info['stamp']
                    or parent_ppid != native_pid
                ):
                    _refuse('callback_native_origin_unproven')

        chain = (
            [native_proc]
            + ([shell] if shell is not None else [])
            + ([wrapper] if wrapper is not None else [])
            + [child]
        )
        if len({item['process']['pid'] for item in chain}) != len(chain):
            _refuse('callback_native_origin_unproven')
        parsed = [_birth_parts(item['process'].get('birth')) for item in chain]
        if len({boot for boot, _ in parsed}) != 1:
            _refuse('callback_native_origin_unproven')
        ticks = [tick for _, tick in parsed]
        if any(earlier > later for earlier, later in zip(ticks, ticks[1:])):
            _refuse('callback_native_origin_unproven')

        from .agy_observation import statusline_metadata
        metadata = statusline_metadata(raw, session, workspace)

        after_owner = current_owner(
            session,
            executable=executable,
            cwd=workspace,
            expected_sha256=expected_sha256,
            expected_process=before_owner['process'],
            home=home,
            reader=reader,
        )
        after_workspace = workspace_fn(workspace)
        after_vendor = vendor_fn(session, workspace, database=database, allow_empty=True)
        after_child = reader.process(callback_pid)
        wrapper_changed = wrapper is not None and reader.process(wrapper['process']['pid']) != wrapper
        shell_changed = shell is not None and (
            reader.process(shell['process']['pid']) != shell
            or shell_fn() != shell_info
        )
        if (
            after_owner != before_owner
            or after_workspace != before_workspace
            or after_vendor != before_vendor
            or after_child != child
            or reader.metadata(callback_image, tool=True) != cb_image_stamp
            or wrapper_changed
            or shell_changed
            or pipe_fn(callback_pid) != before_pipe
            or time.monotonic() - started > 12
        ):
            _refuse('callback_sample_changed')

        native_writer = dict(
            pid=before_owner['process']['pid'],
            birth=before_owner['process']['birth'],
            image=before_owner['image'],
        )
        native_cursor = {
            key: before_vendor[key] for key in ('conversation_id', 'step_count', 'last_user_step_index')
        }
        return dict(
            metadata,
            callback_origin_authenticated=True,
            callback_frozen_bootloader_verified=wrapper is not None,
            callback_system_shell_verified=shell is not None,
            platform='linux',
            native_writer=native_writer,
            native_cursor=native_cursor,
            workspace=before_workspace,
            executable_sha256=expected_sha256,
            observed_at=time.time(),
            provenance='authenticated-native-statusline-observation-v1',
            effective_policy_authenticated=False,
            execution_authorized=False,
        )
    except AgentUnavailable:
        raise
    except (OSError, ValueError, UnicodeError, TypeError, KeyError, AttributeError):
        _refuse('callback_inspection_unavailable')
