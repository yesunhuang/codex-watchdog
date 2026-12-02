import os
from pathlib import Path
import uuid

import pytest

from codex_watchdog import agy_presence
from codex_watchdog.agent_dispatch import AgentUnavailable
from codex_watchdog.agy_native import AgyNative


@pytest.fixture
def presence(tmp_path, monkeypatch):
    path = tmp_path / (str(uuid.uuid4()) + '.lock')
    path.write_bytes(b'')
    monkeypatch.setattr(agy_presence, 'presence_path', lambda session: path)
    monkeypatch.setattr(agy_presence, 'private_path', lambda path: True)
    return path


def test_idle_presence_probe_never_fills_or_modifies_file(presence):
    before = presence.stat()
    assert agy_presence.busy('fixture') is False
    after = presence.stat()
    assert presence.read_bytes() == b''
    assert (before.st_ino, before.st_size, before.st_mtime_ns) == (after.st_ino, after.st_size, after.st_mtime_ns)


def test_held_native_resource_is_busy_without_modifying_it(presence):
    before = presence.stat()
    if os.name == 'nt':
        import ctypes
        from ctypes import wintypes as w
        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel.CreateFileW.argtypes = (w.LPCWSTR,w.DWORD,w.DWORD,ctypes.c_void_p,w.DWORD,w.DWORD,w.HANDLE)
        kernel.CreateFileW.restype = w.HANDLE
        kernel.CloseHandle.argtypes = (w.HANDLE,)
        handle = kernel.CreateFileW(str(presence),0x80000000,7,None,3,0,None)
        assert handle != ctypes.c_void_p(-1).value
        try:
            assert agy_presence.busy('fixture') is True
        finally:
            kernel.CloseHandle(handle)
    else:
        import fcntl
        with presence.open('rb') as stream:
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
            assert agy_presence.busy('fixture') is True
    assert presence.read_bytes() == b''
    assert presence.stat().st_mtime_ns == before.st_mtime_ns


def test_untrusted_or_changed_resource_fails_closed(presence, monkeypatch):
    monkeypatch.setattr(agy_presence, 'private_path', lambda path: False)
    with pytest.raises(AgentUnavailable):
        agy_presence.busy('fixture')
    monkeypatch.setattr(agy_presence, 'private_path', lambda path: True)
    presence.write_bytes(b'unknown vendor format')
    with pytest.raises(AgentUnavailable):
        agy_presence.busy('fixture')


def test_busy_presence_refuses_before_launching_a_native_process(tmp_path, monkeypatch):
    native = AgyNative(tmp_path/'agy', 'a'*64, 'b'*64, tmp_path)
    monkeypatch.setattr(native, 'preflight', lambda: None)
    monkeypatch.setattr(agy_presence, 'busy', lambda session: True)
    monkeypatch.setattr('subprocess.Popen', lambda *args, **kwargs: pytest.fail('must not launch competing writer'))
    with pytest.raises(AgentUnavailable, match='already_open'):
        native.run('not submitted', session=str(uuid.uuid4()), before_feed=lambda child: None)
