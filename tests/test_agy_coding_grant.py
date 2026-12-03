import copy
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from codex_watchdog import agy_coding_grant as module,agy_headless as headless,agy_workspace
from codex_watchdog.agent_dispatch import AgentUnavailable
from codex_watchdog.agy_native import MODEL,sha
from codex_watchdog.storage import InstructionStore
from test_agy_headless import backend
from test_agy_workspace import grant


def test_explicit_deny_error_is_native_evidence_without_stderr_or_denied_actions(backend):
    expected=dict(tool='run_command',parameters=dict(CommandLine='git push origin main'))
    def step(state):return dict(event='step_update',step_update=dict(conversation_id=backend.target.thread_id,
        step_index=3,state=state,step_type='tool',tool_name=expected['tool'],tool_info=dict(name=expected['tool'],
        parameters=expected['parameters'],**({'error':dict(type='TOOL_ERROR',message='permission check failed: Matches user-configured deny rule.')} if state=='ERROR' else {}))))
    rows=[dict(event='init',conversation_id=backend.target.thread_id,init=dict(model=MODEL,permission_mode='request-review',cwd=str(backend.native.cwd))),
        dict(event='step_update',step_update=dict(conversation_id=backend.target.thread_id,step_index=1,state='DONE',step_type='user_input')),
        step('ACTIVE'),step('ERROR'),dict(event='result',result=dict(conversation_id=backend.target.thread_id,status='SUCCESS'))]
    value=dict(stdout='\n'.join(json.dumps(row) for row in rows),stderr='',returncode=0)
    assert module.negative(value,backend,expected)['native_denial'] is True
    for fault in ('actual_command_ran','wrong_target','not_permission_error'):
        damaged=copy.deepcopy(rows)
        if fault=='actual_command_ran':damaged[-2]['step_update']['state']='DONE'
        elif fault=='wrong_target':damaged[0]['conversation_id']='other'
        else:damaged[-2]['step_update']['tool_info']['error']['message']='network unavailable'
        value['stdout']='\n'.join(json.dumps(row) for row in damaged)
        with pytest.raises(AgentUnavailable):module.negative(value,backend,expected)


def test_capture_digest_and_bounded_shape_are_required(tmp_path,monkeypatch):
    path=tmp_path/'capture.json';path.write_text(json.dumps(dict(stdout='x',stderr='',returncode=0)),encoding='utf8')
    monkeypatch.setattr(module,'read_json',lambda path,limit:json.loads(Path(path).read_text('utf8')))
    assert module.capture(dict(path=str(path),sha256=sha(path.read_bytes())))['stdout']=='x'
    with pytest.raises(AgentUnavailable):module.capture(dict(path=str(path),sha256='0'*64))
    path.write_text(json.dumps(dict(stdout='x'*262145,stderr='',returncode=0)),encoding='utf8')
    with pytest.raises(AgentUnavailable):module.capture(dict(path=str(path),sha256=sha(path.read_bytes())))


def test_stopped_grant_update_preserves_target_queue_and_backup_then_is_idempotent(backend,grant,monkeypatch):
    monkeypatch.setattr(module,'os',SimpleNamespace(name='nt',fsync=os.fsync))
    grant['policy_version']=2
    backend.binding.update(schema_version=2,configuration_snapshot_version=2,cli_version='1.5.22',
        tool_tier=agy_workspace.TIER,workspace_grant=dict(grant,policy_version=1))
    InstructionStore._atomic_json(backend.binding_path,backend.binding)
    monkeypatch.setattr(module,'read_json',lambda path,limit:json.loads(Path(path).read_text('utf8')))
    monkeypatch.setattr(agy_workspace,'WorkspaceNative',lambda *args,**kwargs:backend.native)
    from codex_watchdog import agy_catalog,agy_presence
    monkeypatch.setattr(agy_catalog,'vendor_session',lambda *args:dict(idle=True))
    monkeypatch.setattr(agy_presence,'busy',lambda *args:False)
    monkeypatch.setattr(module,'process_identity',lambda pid:(_ for _ in ()).throw(AgentUnavailable('headless_process_unavailable')))
    owner=dict(target=backend.target.to_dict(),owner=backend.binding['owner'],state='stopped',process=dict(pid=54321,birth='old'))
    InstructionStore._atomic_json(backend.directory/'owner.json',owner)
    backend.queue.enqueue('retained','pending text','slack_reply')
    target=backend.target.to_dict();before=backend.binding_path.read_bytes();queue=backend.queue.path.read_bytes()
    evidence=dict(fixture=True)
    receipt=dict(schema_version=1,basis=module.basis(backend,grant),positive=dict(sandbox_test=dict(appcontainer=True)),
        negatives={name:dict(native_denial=True) for name in module.CASES},evidence_sha256=sha(headless.encoded(evidence).encode()))
    monkeypatch.setattr(module,'verify',lambda *args:copy.deepcopy(receipt))
    result=module.update(backend,grant,evidence)
    assert result['status']=='grant_updated' and result['target']==target
    assert (backend.directory/'binding.before-coding-grant.json').read_bytes()==before
    assert backend.queue.path.read_bytes()==queue
    updated=json.loads(backend.binding_path.read_text('utf8'));assert updated['target']==target
    backend.binding=updated
    assert module.accepted(backend)['basis']['grant_sha256']==sha(headless.encoded(grant).encode())
    assert module.update(backend,grant,evidence)['status']=='grant_already_updated'
    updated['workspace_grant']=dict(grant,instruction_reference='different grant')
    backend.binding=updated
    with pytest.raises(AgentUnavailable):module.accepted(backend)


def test_live_worker_blocks_grant_update_before_any_write(backend,grant,monkeypatch):
    backend.binding.update(schema_version=2,configuration_snapshot_version=2,cli_version='1.5.22',
        tool_tier=agy_workspace.TIER,workspace_grant=grant)
    InstructionStore._atomic_json(backend.binding_path,backend.binding)
    monkeypatch.setattr(agy_workspace,'WorkspaceNative',lambda *args,**kwargs:backend.native)
    with backend.own_worker():
        with pytest.raises(Exception):module.update(backend,dict(grant,policy_version=2),{})
    assert not (backend.directory/'coding-grant-update.claim.json').exists()
