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
import uuid

from .agent_dispatch import AgentUnavailable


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
        directory = Path('/proc') / str(pid)
        if directory.stat().st_uid != self.uid:
            _refuse('foreign_process')
        raw = _read(directory/'stat', PROCESS_BYTES)
        head, separator, tail = raw.rpartition(b') ')
        fields = tail.split()
        if (not separator or not head.startswith((str(pid) + ' (').encode())
                or len(fields) < 20 or fields[0] in (b'Z', b'X', b'x')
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
                    image=os.readlink(directory/'exe'), native_cwd=os.readlink(directory/'cwd'),
                    mapped_image=_stamp((directory/'exe').stat()))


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
