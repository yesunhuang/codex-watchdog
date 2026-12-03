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


def test_same_bytes_relocation_preserves_queue_pins_backup_and_registry_cas(backend,relocation,tmp_path):
    path=tmp_path/'registry.sqlite3';agy_catalog.register(backend,path=path)
    backend.queue.enqueue('retained','bounded task','slack_reply')
    before=backend.binding_path.read_bytes();queue=backend.queue.path.read_bytes()
    result=module.relink(backend,relocation.candidate,version_runner=relocation.version)
    updated=json.loads(backend.binding_path.read_text('utf8'))
    assert updated==dict(backend.binding,executable=str(relocation.candidate),native_relink=updated['native_relink'])
    assert result['target']==backend.target.to_dict() and result['model_calls']==0
    assert backend.queue.path.read_bytes()==queue
    assert next((backend.directory/'native-path-changes').glob('*.before.json')).read_bytes()==before
    backend.binding=updated
    agy_catalog.register(backend,path=path,previous_binding_sha256=result['previous_binding_sha256'])
    assert module.relink(backend,relocation.candidate,version_runner=relocation.version)['status']=='native_already_linked'
    assert len(relocation.calls)==1
    assert relocation.calls[0][1]['env']['AGY_CLI_DISABLE_AUTO_UPDATE']=='true'


@pytest.mark.parametrize('fault',['bytes','version','diagnostic','config','live_process','owner','handoff','native','child','cursor'])
def test_relocation_refuses_changed_identity_or_current_custody(backend,relocation,monkeypatch,fault):
    before=backend.binding_path.read_bytes()
    runner=relocation.version
    if fault=='bytes':relocation.candidate.write_bytes(b'another build')
    elif fault in ('version','diagnostic'):
        runner=lambda *a,**k:SimpleNamespace(returncode=0,stdout=b'other' if fault=='version' else b'fixture',stderr=b'warning' if fault=='diagnostic' else b'')
    elif fault=='config':
        def changed():raise AgentUnavailable('headless_executable_configuration_or_cwd_changed')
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
    with pytest.raises(AgentUnavailable):module.relink(backend,relocation.candidate,version_runner=runner)
    assert backend.binding_path.read_bytes()==before


def test_held_worker_and_crash_left_claim_never_repeat_native_attempt(backend,relocation,monkeypatch):
    with backend.own_worker():
        with pytest.raises(StoreBusyError):module.relink(backend,relocation.candidate,version_runner=relocation.version)
    # Restore the deliberately stopped fixture after the context changed owner.
    InstructionStore._atomic_json(backend.directory/'owner.json',relocation.owner)
    def interrupted(*args,**kwargs):raise TimeoutError('unknown version outcome')
    with pytest.raises(TimeoutError):module.relink(backend,relocation.candidate,version_runner=interrupted)
    with pytest.raises(FileExistsError):module.relink(backend,relocation.candidate,version_runner=relocation.version)
    assert relocation.calls==[]


def test_missing_post_update_receipt_is_not_success_or_a_version_replay(backend,relocation):
    module.relink(backend,relocation.candidate,version_runner=relocation.version)
    backend.binding=json.loads(backend.binding_path.read_text('utf8'))
    next((backend.directory/'native-path-changes').glob('*.receipt.json')).unlink()
    with pytest.raises(FileNotFoundError):module.relink(backend,relocation.candidate,version_runner=relocation.version)
    assert len(relocation.calls)==1


def test_managed_environment_disables_only_child_updates_and_scrubs_credentials(monkeypatch):
    monkeypatch.setenv('AGY_CLI_DISABLE_AUTO_UPDATE','false')
    monkeypatch.setenv('GOOGLE_API_KEY','fixture-secret')
    monkeypatch.setenv('CODEX_WATCHDOG_SLACK_BOT_TOKEN','fixture-secret')
    monkeypatch.setenv('PATH','fixture-path')
    result=child_environment()
    assert result['AGY_CLI_DISABLE_AUTO_UPDATE']=='true' and result['PATH']=='fixture-path'
    assert 'GOOGLE_API_KEY' not in result and 'CODEX_WATCHDOG_SLACK_BOT_TOKEN' not in result
    import os
    assert os.environ['AGY_CLI_DISABLE_AUTO_UPDATE']=='false'
