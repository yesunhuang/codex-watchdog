"""Focused refusal fixtures; real vendor acceptance is recorded separately."""
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
import os
import subprocess
import sys

import pytest

from codex_watchdog import agy_macos as mac
from codex_watchdog.agent_dispatch import AgentUnavailable

CID = '11111111-2222-4333-8444-555555555555'


@pytest.fixture
def rig(tmp_path, monkeypatch):
    root = tmp_path.resolve()
    workspace = root/'project'; workspace.mkdir(mode=0o700)
    executable = root/'agy'; executable.write_bytes(b'fixture'); executable.chmod(0o700)
    presence = root/'presence'; presence.mkdir(mode=0o700)
    resource = presence/(CID+'.lock'); resource.touch(mode=0o600)
    monkeypatch.setattr(mac.sys, 'platform', 'darwin')
    # Synthetic Darwin fixtures also run on Windows. Native UID/ACL/libproc
    # acceptance remains in the separately gated real-Darwin child cases.
    monkeypatch.setattr(mac.os, 'getuid', lambda: 1001, raising=False)
    monkeypatch.setattr(mac, 'private_path', lambda path: True)
    monkeypatch.setattr(mac, 'trusted_tool_path', lambda path: True)
    from codex_watchdog import agy_catalog
    monkeypatch.setattr(agy_catalog, 'private_path', lambda path: True)
    monkeypatch.setattr(mac, 'presence_path', lambda cid: presence/(cid+'.lock'))
    monkeypatch.setattr(mac, 'busy', lambda cid: True)
    monkeypatch.setattr(mac, '_darwin_resource_process', lambda p: 123)
    process = dict(pid=123, birth='darwin:123456:123456', uid=mac.os.getuid(),
                   image=str(executable), image_identity=list(mac._identity(executable)),
                   cwd=str(workspace), cwd_identity=list(mac._identity(workspace, directory=True)[:4]))
    monkeypatch.setattr(mac, 'process_snapshot', lambda pid: deepcopy(process))
    # All fixtures must remain offline, including accidental fallback paths.
    monkeypatch.setattr(mac.subprocess, 'run', lambda *a, **k: pytest.fail('native child in fixture'))
    monkeypatch.setattr(mac.ctypes, 'CDLL', lambda *a, **k: pytest.fail('native API in fixture'))
    return SimpleNamespace(workspace=workspace, executable=executable, resource=resource,
        process=process, call=lambda **k: mac.native_owner(CID, workspace, executable, **k))


def test_passive_exact_owner_is_not_a_model_or_execution_grant(rig):
    before = rig.resource.read_bytes(), rig.resource.stat()
    value = rig.call()
    assert value['conversation_id'] == CID and value['process'] == rig.process
    assert value['sole_held_native_owner'] is True
    assert value['execution_authorized'] is False
    assert value['model'] is None and value['effort'] is None
    assert value['original_gui_attach'] is False
    assert (rig.resource.read_bytes(), rig.resource.stat()) == before


@pytest.mark.parametrize('fault', ['pid', 'birth', 'cwd', 'image', 'resource', 'unheld'])
def test_generation_and_scope_races_refuse(rig, monkeypatch, fault):
    calls = [0]
    def holder(path):
        calls[0] += 1
        if calls[0] == 2:
            if fault == 'pid': return 124
            if fault == 'birth': rig.process['birth'] = 'darwin:123456:123457'
            if fault == 'cwd': rig.process['cwd'] = str(rig.workspace.parent)
            if fault == 'image': rig.process['image'] += '-other'
            if fault == 'resource':
                replacement = rig.resource.with_suffix('.replacement')
                replacement.touch(mode=0o600); replacement.replace(rig.resource)
            if fault == 'unheld': monkeypatch.setattr(mac, 'busy', lambda cid: False)
        return 123
    monkeypatch.setattr(mac, '_darwin_resource_process', holder)
    with pytest.raises(AgentUnavailable): rig.call()


@pytest.mark.parametrize('fault', ['ambiguous', 'foreign', 'wrong_cwd', 'wrong_image', 'resource_payload', 'missing'])
def test_unknown_or_foreign_metadata_never_becomes_custody(rig, monkeypatch, fault):
    if fault == 'ambiguous': monkeypatch.setattr(mac, '_darwin_resource_process', lambda p: None)
    if fault == 'foreign':
        def refuse(pid): raise ValueError('foreign real/effective UID')
        monkeypatch.setattr(mac, 'process_snapshot', refuse)
    if fault == 'wrong_cwd': rig.process['cwd'] = str(rig.workspace.parent)
    if fault == 'wrong_image': rig.process['image'] += '-other'
    if fault == 'resource_payload': rig.resource.write_bytes(b'unexpected')
    if fault == 'missing': rig.resource.unlink()
    with pytest.raises(AgentUnavailable): rig.call()


def test_released_resource_does_not_prove_expected_author_exit(rig, monkeypatch):
    monkeypatch.setattr(mac, 'busy', lambda cid: False)
    assert rig.call() is None
    with pytest.raises(AgentUnavailable, match='author_exit_unverified'):
        rig.call(expected=rig.process)


def test_expected_birth_is_checked_without_permanent_model_identity(rig):
    assert rig.call(expected=rig.process)['process'] == rig.process
    prior = dict(rig.process, birth='darwin:123455:123456')
    with pytest.raises(AgentUnavailable, match='expected_generation_changed'):
        rig.call(expected=prior)


def test_same_workspace_distinct_uuids_keep_distinct_resources(rig):
    other = 'aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee'
    (rig.resource.parent/(other+'.lock')).touch(mode=0o600)
    a = rig.call()
    b = mac.native_owner(other, rig.workspace, rig.executable)
    assert a['conversation_id'] != b['conversation_id']
    assert a['presence']['path'] != b['presence']['path']


def test_observation_uses_only_exact_indexed_vendor_scope(rig, monkeypatch):
    calls = []
    def vendor(cid, cwd, *, database):
        calls.append((cid, cwd, database))
        return dict(conversation_id=cid, indexed_exact_lookup=True, step_count=3, idle=True)
    monkeypatch.setattr(mac, 'vendor_session', vendor)
    value = mac.observe_session(CID, rig.workspace, rig.executable, database=Path('/fixture.db'))
    assert calls == [(CID, rig.workspace, Path('/fixture.db'))]
    assert value['status'] == 'interactive'  # Vendor model idleness never overrides held native author.
    assert value['execution_authorized'] is False


def test_unknown_custody_keeps_passive_metadata_and_blocks_execution(rig, monkeypatch):
    monkeypatch.setattr(mac, 'vendor_session', lambda *a, **k: dict(conversation_id=CID, step_count=3))
    rig.resource.unlink()
    result = mac.observe_session(CID, rig.workspace, rig.executable)
    assert result['vendor']['conversation_id'] == CID
    assert result['status'] == 'unverified' and result['native_reason']
    assert result['native_owner'] is None and result['execution_authorized'] is False


@pytest.fixture
def native(tmp_path, monkeypatch):
    if sys.platform != 'darwin':
        pytest.skip('requires real Darwin libproc/lsof/FLOCK; not vendor native acceptance')
    root = tmp_path.resolve()
    presence = root/'presence'; presence.mkdir(mode=0o700)
    resource = presence/(CID+'.lock')
    child = subprocess.Popen([sys.executable, '-u', '-c', '''
import fcntl,os,sys
with open(sys.argv[1],'xb') as f:
 fcntl.flock(f,fcntl.LOCK_EX)
 print(os.getpid(),flush=True)
 for line in sys.stdin:
  if line.strip()=='release':
   fcntl.flock(f,fcntl.LOCK_UN);print('released',flush=True)
  else:break
''', str(resource)], cwd=root, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, text=True)
    try:
        pid = int(child.stdout.readline().strip())
        monkeypatch.setattr(mac, 'presence_path', lambda cid: presence/(cid+'.lock'))
        from codex_watchdog import agy_presence
        monkeypatch.setattr(agy_presence, 'presence_path', lambda cid: presence/(cid+'.lock'))
        yield SimpleNamespace(child=child, pid=pid, root=root, resource=resource,
            executable=Path(sys.executable).resolve())
    finally:
        child.communicate('exit\n', timeout=5)
        assert child.returncode == 0


def test_real_darwin_generation_image_cwd_and_held_lock(native):
    value = mac.native_owner(CID, native.root, native.executable)
    assert value['process']['pid'] == native.pid
    assert value['process']['birth'] == mac._darwin_birth(native.pid)
    assert value['process']['image'] == str(native.executable)
    assert value['process']['cwd'] == str(native.root)
    native.child.stdin.write('release\n');native.child.stdin.flush()
    assert native.child.stdout.readline().strip() == 'released'
    assert mac.native_owner(CID, native.root, native.executable) is None
    assert native.child.poll() is None


def test_real_darwin_second_opener_refuses_without_signalling_owner(native):
    with native.resource.open('rb'):
        with pytest.raises(AgentUnavailable, match='sole_held_owner_unavailable'):
            mac.native_owner(CID, native.root, native.executable)
        assert native.child.poll() is None
