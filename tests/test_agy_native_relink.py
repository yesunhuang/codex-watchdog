import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from codex_watchdog import agy_native_relink as module,agy_catalog,agy_presence
from codex_watchdog.agent_dispatch import AgentUnavailable
from codex_watchdog.agy_native import sha,child_environment
from codex_watchdog.storage import InstructionStore,StoreBusyError
from test_agy_headless import backend


@pytest.fixture
def relocation(backend,tmp_path,monkeypatch):
    candidate=tmp_path/'approved-copy';candidate.write_bytes(b'fixture approved bytes')
    backend.binding['executable_sha256']=sha(candidate.read_bytes())
    InstructionStore._atomic_json(backend.binding_path,backend.binding)
    monkeypatch.setattr(module,'private_path',lambda path:True)
    monkeypatch.setattr(module,'read_json',lambda path,limit:json.loads(Path(path).read_text('utf8')))
    def absent(pid):raise AgentUnavailable('headless_process_unavailable')
    monkeypatch.setattr(module,'process_identity',absent)
    monkeypatch.setattr(agy_catalog,'vendor_session',lambda *args:dict(idle=True,step_count=7))
    owner=dict(target=backend.target.to_dict(),owner=backend.binding['owner'],state='stopped',
        process=dict(pid=54321,birth='old'))
    InstructionStore._atomic_json(backend.directory/'owner.json',owner)
    calls=[]
    def version(argv,**kwargs):
        calls.append((argv,kwargs))
        return SimpleNamespace(returncode=0,stdout=b'fixture\n',stderr=b'')
    return SimpleNamespace(candidate=candidate,owner=owner,calls=calls,version=version)


def test_managed_environment_scrubs_credentials_without_forcing_native_update_settings(monkeypatch):
    monkeypatch.setenv('AGY_CLI_DISABLE_AUTO_UPDATE','false')
    monkeypatch.setenv('GOOGLE_API_KEY','fixture-secret')
    monkeypatch.setenv('CODEX_WATCHDOG_SLACK_BOT_TOKEN','fixture-secret')
    monkeypatch.setenv('PATH','fixture-path')
    result=child_environment()
    assert 'AGY_CLI_DISABLE_AUTO_UPDATE' not in result and result['PATH']=='fixture-path'
    assert 'GOOGLE_API_KEY' not in result and 'CODEX_WATCHDOG_SLACK_BOT_TOKEN' not in result
    import os
    assert os.environ['AGY_CLI_DISABLE_AUTO_UPDATE']=='false'


@pytest.mark.parametrize('new_bytes',[b'fixture approved bytes',b'updated native version'])
def test_explicit_path_change_preserves_original_owner_queue_and_backup_without_attestation(backend,relocation,tmp_path,new_bytes):
    relocation.candidate.write_bytes(new_bytes)
    path=tmp_path/'registry.sqlite3';agy_catalog.register(backend,path=path)
    backend.queue.enqueue('retained','bounded task','slack_reply')
    before=backend.binding_path.read_bytes();queue=backend.queue.path.read_bytes();target=backend.target.to_dict()
    def no_version(*a,**kw):pytest.fail('path update must not run version or model commands')
    result=module.relink(backend,relocation.candidate,version_runner=no_version)
    updated=json.loads(backend.binding_path.read_text('utf-8'))
    assert updated==dict(backend.binding,executable=str(relocation.candidate),native_relink=updated['native_relink'])
    assert result['target']==target and result['model_calls']==0
    assert backend.queue.path.read_bytes()==queue
    assert next((backend.directory/'native-path-changes').glob('*.before.json')).read_bytes()==before
    backend.binding=updated
    agy_catalog.register(backend,path=path)
    assert module.relink(backend,relocation.candidate,version_runner=no_version)['status']=='native_already_linked'
    assert len(list((backend.directory/'native-path-changes').glob('*.claim.json')))==1


@pytest.mark.parametrize('fault',['config','live_process','owner','handoff','native','child','cursor'])
def test_path_change_preserves_current_owner_and_live_writer_fences(backend,relocation,monkeypatch,fault):
    before=backend.binding_path.read_bytes()
    if fault=='config':
        def changed():raise AgentUnavailable('headless_current_path_unavailable')
        backend.native.preflight=changed
    elif fault=='live_process':monkeypatch.setattr(module,'process_identity',lambda pid:relocation.owner['process'])
    elif fault=='owner':
        InstructionStore._atomic_json(backend.directory/'owner.json',dict(relocation.owner,owner=dict(host='foreign')))
    elif fault=='handoff':
        from codex_watchdog import agy_handoff
        monkeypatch.setattr(agy_handoff,'state',lambda backend:dict(phase='interactive_starting'))
    elif fault=='native':monkeypatch.setattr(agy_presence,'busy',lambda session:True)
    elif fault=='child':backend._current_child_busy=lambda:True
    else:
        snapshots=iter([dict(idle=True,step_count=7),dict(idle=True,step_count=8)])
        monkeypatch.setattr(agy_catalog,'vendor_session',lambda *args:next(snapshots))
    with pytest.raises(AgentUnavailable):module.relink(backend,relocation.candidate,version_runner=relocation.version)
    assert backend.binding_path.read_bytes()==before and relocation.calls==[]


def test_path_change_refuses_held_worker_without_native_attempt(backend,relocation):
    with backend.own_worker():
        with pytest.raises(StoreBusyError):module.relink(backend,relocation.candidate,version_runner=relocation.version)
    assert relocation.calls==[]


def test_path_change_does_not_overwrite_a_concurrent_binding_update(backend,relocation,monkeypatch):
    calls=[]
    def preflight():
        calls.append(1)
        if len(calls)==2:
            InstructionStore._atomic_json(backend.binding_path,dict(backend.binding,current_owner_note='retain current update'))
    monkeypatch.setattr(backend.native,'preflight',preflight)
    with pytest.raises(AgentUnavailable,match='state_changed'):
        module.relink(backend,relocation.candidate,version_runner=relocation.version)
    assert json.loads(backend.binding_path.read_text('utf-8'))['current_owner_note']=='retain current update'
    assert not list((backend.directory/'native-path-changes').glob('*.receipt.json'))
    assert relocation.calls==[]
