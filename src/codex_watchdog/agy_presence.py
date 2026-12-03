"""Point-check the bound CLI's existing presence resource, never its history.

No lock file is created, filled, truncated or removed. A probe that cannot
distinguish idle from an unavailable resource refuses this action.
"""
import errno
import os
from pathlib import Path
import stat
import uuid

from .agent_dispatch import AgentUnavailable
from .antigravity_hook import safe_path
from .antigravity_windows import private_path


def presence_path(session):
    if str(uuid.UUID(session)) != session:
        raise AgentUnavailable('headless_presence_session_invalid')
    return Path.home() / '.gemini/antigravity-cli/presence' / (session + '.lock')


def _windows_busy(path):
    import ctypes
    from ctypes import wintypes as w
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.CreateFileW.argtypes = (w.LPCWSTR, w.DWORD, w.DWORD, ctypes.c_void_p,
                                  w.DWORD, w.DWORD, w.HANDLE)
    kernel.CreateFileW.restype = w.HANDLE
    kernel.CloseHandle.argtypes = (w.HANDLE,)
    class Overlapped(ctypes.Structure):
        _fields_ = [('Internal',ctypes.c_size_t),('InternalHigh',ctypes.c_size_t),
                    ('Offset',w.DWORD),('OffsetHigh',w.DWORD),('hEvent',w.HANDLE)]
    kernel.LockFileEx.argtypes = (w.HANDLE,w.DWORD,w.DWORD,w.DWORD,w.DWORD,ctypes.POINTER(Overlapped))
    kernel.UnlockFileEx.argtypes = (w.HANDLE,w.DWORD,w.DWORD,w.DWORD,ctypes.POINTER(Overlapped))
    # Read-only OPEN_EXISTING. Inspect the native byte lock, not just an opener.
    handle = kernel.CreateFileW(str(path),0x80000000,7,None,3,0x00200000,None)
    if handle == ctypes.c_void_p(-1).value:
        if ctypes.get_last_error() in (32,33):
            return True
        raise AgentUnavailable('headless_presence_inspection_unavailable')
    try:
        overlap = Overlapped()
        if not kernel.LockFileEx(handle,3,0,1,0,ctypes.byref(overlap)):
            if ctypes.get_last_error() in (32,33):
                return True
            raise AgentUnavailable('headless_presence_inspection_unavailable')
        if not kernel.UnlockFileEx(handle,0,1,0,ctypes.byref(overlap)):
            raise AgentUnavailable('headless_presence_inspection_unavailable')
        return False
    finally:
        kernel.CloseHandle(handle)


def busy(session):
    path = safe_path(presence_path(session))
    before = path.lstat()
    if (not stat.S_ISREG(before.st_mode) or before.st_nlink != 1
            or before.st_size != 0 or not private_path(path) or not private_path(path.parent)):
        raise AgentUnavailable('headless_presence_resource_untrusted')
    if os.name == 'nt':
        result = _windows_busy(path)
    else:
        import fcntl
        descriptor = os.open(path, os.O_RDONLY)
        try:
            opened = os.fstat(descriptor)
            if (opened.st_dev, opened.st_ino) != (before.st_dev, before.st_ino):
                raise AgentUnavailable('headless_presence_replaced')
            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
                result = False
                fcntl.flock(descriptor, fcntl.LOCK_UN)
            except OSError as error:
                if error.errno not in (errno.EACCES, errno.EAGAIN):
                    raise AgentUnavailable('headless_presence_inspection_unavailable') from error
                result = True
        finally:
            os.close(descriptor)
    after = path.lstat()
    if ((before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns)
            != (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns)):
        raise AgentUnavailable('headless_presence_changed')
    return result
