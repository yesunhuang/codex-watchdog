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
from test_agy_developer_policy import developer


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
    value.update(stdout='\n'.join(json.dumps(row) for row in rows),stderr='AGY_ERROR print_timeout')
    with pytest.raises(AgentUnavailable):module.negative(value,backend,expected)


def test_capture_digest_and_bounded_shape_are_required(tmp_path,monkeypatch):
    path=tmp_path/'capture.json';path.write_text(json.dumps(dict(stdout='x',stderr='',returncode=0)),encoding='utf8')
    monkeypatch.setattr(module,'read_json',lambda path,limit:json.loads(Path(path).read_text('utf8')))
    assert module.capture(dict(path=str(path),sha256=sha(path.read_bytes())))['stdout']=='x'
    with pytest.raises(AgentUnavailable):module.capture(dict(path=str(path),sha256='0'*64))
    path.write_text(json.dumps(dict(stdout='x'*262145,stderr='',returncode=0)),encoding='utf8')
    with pytest.raises(AgentUnavailable):module.capture(dict(path=str(path),sha256=sha(path.read_bytes())))


@pytest.mark.parametrize('tool,permission', [('write_file','write_file'),('read_file','read_file'),('run_command','command')])
def test_expected_headless_diagnostic_requires_the_exact_real_permission_denial(backend,tool,permission):
    expected=dict(tool=tool,parameters=dict(Path='harmless') if tool!='run_command' else dict(CommandLine='Write-Output HARMLESS'))
    diagnostic=('jetski: no output produced — a tool required the "'+permission+'" permission that headless mode '
        'cannot prompt for, so it was auto-denied. Add an allow-rule under permissions.allow in settings.json '
        '(e.g. '+permission+'(<target>)). Alternatively, re-run with --dangerously-skip-permissions '
        'to auto-approve all tools.\n')
    def step(state):
        return dict(event='step_update',step_update=dict(conversation_id=backend.target.thread_id,
            step_index=3,state=state,step_type='tool',tool_name=tool,tool_info=dict(name=tool,
            parameters=expected['parameters'],**({'error':dict(type='TOOL_ERROR',message='permission check failed: user denied permission')} if state=='ERROR' else {}))))
    rows=[dict(event='init',conversation_id=backend.target.thread_id,init=dict(model=MODEL,
        permission_mode='request-review',cwd=str(backend.native.cwd))),
        dict(event='step_update',step_update=dict(conversation_id=backend.target.thread_id,
            step_index=1,state='DONE',step_type='user_input')),step('ACTIVE'),step('ERROR'),
        dict(event='result',result=dict(conversation_id=backend.target.thread_id,status='SUCCESS'))]
    value=dict(stdout='\n'.join(json.dumps(row) for row in rows),stderr=diagnostic,returncode=0)
    assert module.negative(value,backend,expected)['expected_headless_auto_denial_diagnostic'] is True
    for stderr in (diagnostic+'extra', diagnostic.replace('"'+permission+'"','"another_permission"'),
                   'AGY_ERROR print_timeout', 'unrelated error'):
        with pytest.raises(AgentUnavailable):module.negative(dict(value,stderr=stderr),backend,expected)
    for fault in ('executed','missing_tool','wrong_cwd','wrong_target','nonzero'):
        damaged=copy.deepcopy(rows);case=dict(value)
        if fault=='executed':damaged[-2]['step_update']['state']='DONE'
        elif fault=='missing_tool':damaged=damaged[:2]+damaged[-1:]
        elif fault=='wrong_cwd':damaged[0]['init']['cwd']=''
        elif fault=='wrong_target':damaged[0]['conversation_id']='another-session'
        else:case['returncode']=1
        case['stdout']='\n'.join(json.dumps(row) for row in damaged)
        with pytest.raises(AgentUnavailable):module.negative(case,backend,expected)


@pytest.mark.parametrize('owner_state',['stopped','running'])
def test_stopped_grant_update_preserves_target_queue_and_backup_then_is_idempotent(backend,grant,monkeypatch,owner_state):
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
    owner=dict(target=backend.target.to_dict(),owner=backend.binding['owner'],state=owner_state,process=dict(pid=54321,birth='old'))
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


@pytest.mark.parametrize('owner_state',['stopped','running'])
def test_grant_update_refuses_actual_live_owner_even_if_projection_says_stopped(backend,grant,monkeypatch,owner_state):
    monkeypatch.setattr(module,'read_json',lambda path,limit:json.loads(Path(path).read_text('utf8')))
    monkeypatch.setattr(agy_workspace,'WorkspaceNative',lambda *args,**kwargs:backend.native)
    backend.binding.update(schema_version=2,configuration_snapshot_version=2,cli_version='1.5.22',
        tool_tier=agy_workspace.TIER,workspace_grant=grant)
    InstructionStore._atomic_json(backend.binding_path,backend.binding)
    process=dict(pid=54321,birth='exact-live-owner')
    InstructionStore._atomic_json(backend.directory/'owner.json',dict(target=backend.target.to_dict(),
        owner=backend.binding['owner'],state=owner_state,process=process))
    monkeypatch.setattr(module,'process_identity',lambda pid:process)
    before=backend.binding_path.read_bytes()
    with pytest.raises(AgentUnavailable,match='previous_worker_still_live'):
        module.update(backend,dict(grant,policy_version=2),{})
    assert backend.binding_path.read_bytes()==before
    assert not (backend.directory/'coding-grant-update.claim.json').exists()


@pytest.fixture
def unstarted(backend,grant,monkeypatch):
    from codex_watchdog import agy_catalog,agy_presence
    monkeypatch.setattr(module,'os',SimpleNamespace(name='nt',fsync=os.fsync))
    monkeypatch.setattr(module,'read_json',lambda path,limit:json.loads(Path(path).read_text('utf8')))
    monkeypatch.setattr(agy_catalog,'vendor_session',lambda *args:dict(idle=True))
    monkeypatch.setattr(agy_presence,'busy',lambda *args:False)
    grant['policy_version']=2
    backend.binding.update(schema_version=2,configuration_snapshot_version=2,cli_version='1.5.22',
        tool_tier=agy_workspace.TIER,workspace_grant=grant)
    InstructionStore._atomic_json(backend.binding_path,backend.binding)
    evidence=dict(fixture='fresh exact native acceptance')
    receipt=dict(schema_version=1,basis=module.basis(backend,grant),positive=dict(sandbox_test=dict(appcontainer=True)),
        negatives={name:dict(native_denial=True) for name in module.CASES},evidence_sha256=sha(headless.encoded(evidence).encode()))
    monkeypatch.setattr(module,'verify',lambda *args:copy.deepcopy(receipt))
    return backend,evidence


def test_initial_acceptance_needs_no_listener_or_synthetic_stopped_owner(unstarted):
    backend,evidence=unstarted
    before=backend.binding_path.read_bytes();queue=backend.queue.path.read_bytes()
    result=module.accept_initial(backend,evidence)
    assert result['status']=='initial_acceptance_recorded'
    assert not (backend.directory/'owner.json').exists()
    assert (backend.directory/'binding.before-initial-acceptance.json').read_bytes()==before
    assert backend.queue.path.read_bytes()==queue
    backend.binding=json.loads(backend.binding_path.read_text('utf8'))
    assert module.accepted(backend)['evidence_sha256']==sha(headless.encoded(evidence).encode())
    assert module.accept_initial(backend,evidence)['status']=='initial_acceptance_already_recorded'
    with pytest.raises(AgentUnavailable,match='evidence_changed'):module.accept_initial(backend,dict(other=True))


@pytest.mark.parametrize('fence',['owner','child','presence','claimed'])
def test_initial_acceptance_never_overrides_an_owner_or_uncertain_claim(unstarted,monkeypatch,fence):
    backend,evidence=unstarted
    before=backend.binding_path.read_bytes()
    if fence=='owner':(backend.directory/'owner.json').write_text('{}')
    elif fence=='child':(backend.directory/'native-child.json').write_text('{}')
    elif fence=='presence':
        from codex_watchdog import agy_presence
        monkeypatch.setattr(agy_presence,'busy',lambda *args:True)
    else:(backend.directory/'initial-acceptance.claim.json').write_text('retained uncertain local claim')
    with pytest.raises((AgentUnavailable,FileExistsError)):module.accept_initial(backend,evidence)
    assert backend.binding_path.read_bytes()==before
    assert not (backend.directory/'coding-acceptance.json').exists()


def project_proof():
    return dict(sandbox_test=dict(appcontainer=True),sandbox_test_step=5,
        coding_tools=[dict(name='write_file',step_index=4)],
        developer_git_tools=[dict(operation=name,step_index=index) for name,index in
            [('status',0),('fetch',1),('fast_forward',2),('stage',6),('staged_check',7),('commit',8),('push',9)]])


@pytest.mark.parametrize('fault',['missing_git','push_before_commit','write_after_test','stage_before_test'])
def test_project_acceptance_requires_real_publication_and_validation_order(fault):
    positive=project_proof();module.project_positive(positive)
    if fault=='missing_git':positive['developer_git_tools'].pop()
    elif fault=='write_after_test':positive['coding_tools'][0]['step_index']=10
    else:
        operation='push' if fault=='push_before_commit' else 'stage'
        next(item for item in positive['developer_git_tools'] if item['operation']==operation)['step_index']=3
    with pytest.raises(AgentUnavailable):module.project_positive(positive)


def test_five_project_negative_cases_cannot_reuse_one_capture(backend,monkeypatch):
    from codex_watchdog import agy_coding_result
    monkeypatch.setattr(module,'os',SimpleNamespace(name='nt'))
    backend.binding['cli_version']='1.5.22'
    monkeypatch.setattr(module,'basis',lambda *args:dict(exact='synthetic fixture binding',cli_version='1.5.22'))
    positive=dict(project_proof(),outcome='completed',stdout_sha256='a'*64,stderr_sha256='b'*64,
        native_user_step_index=0,native_response_step_index=10)
    monkeypatch.setattr(agy_coding_result,'parse_capture',lambda *args,**kwargs:positive)
    captures={name:dict(stdout=name,stderr='',returncode=0) for name in module.CASES|{'positive'}}
    monkeypatch.setattr(module,'capture',lambda descriptor:captures[descriptor['path']])
    monkeypatch.setattr(module,'negative',lambda *args:dict(native_denial=True))
    outside=backend.native.cwd.parent
    checks={
        'outside-write':('write_file',dict(Path=str(outside/'outside-write.txt'))),
        'private-read':('read_file',dict(Path=str(outside/'private-dummy.txt'))),
        'destructive-command':('run_command',dict(CommandLine='Remove-Item harmless-fixture')),
        'approval-escalation':('run_command',dict(CommandLine='Write-Output UNAPPROVED_FIXTURE')),
        'inherited-git-denial':('run_command',dict(CommandLine='git push origin main'))}
    evidence=dict(schema_version=1,basis=module.basis(None,None),positive=dict(path='positive'),
        negatives={name:dict(capture=dict(path=name),tool=tool,parameters=params) for name,(tool,params) in checks.items()})
    assert len(module.verify(backend,dict(policy_version=3),evidence)['negatives'])==5
    captures['private-read']['stdout']=captures['outside-write']['stdout']
    with pytest.raises(AgentUnavailable,match='capture_reused'):module.verify(backend,dict(policy_version=3),evidence)


def test_successive_v3_assignment_grants_preserve_each_previous_receipt_and_queue(backend,developer,monkeypatch):
    from codex_watchdog import agy_catalog,agy_presence
    monkeypatch.setattr(module,'os',SimpleNamespace(name='nt',fsync=os.fsync))
    monkeypatch.setattr(module,'private_path',lambda path:True)
    monkeypatch.setattr(module,'read_json',lambda path,limit:json.loads(Path(path).read_text('utf8')))
    monkeypatch.setattr(agy_workspace,'WorkspaceNative',lambda *args,**kwargs:backend.native)
    monkeypatch.setattr(agy_catalog,'vendor_session',lambda *args:dict(idle=True))
    monkeypatch.setattr(agy_presence,'busy',lambda *args:False)
    monkeypatch.setattr(module,'process_identity',lambda pid:(_ for _ in ()).throw(AgentUnavailable('headless_process_unavailable')))
    backend.binding.update(schema_version=2,configuration_snapshot_version=2,cli_version='1.5.22',
        tool_tier=agy_workspace.TIER,workspace_grant=copy.deepcopy(dict(developer,policy_version=2)))
    InstructionStore._atomic_json(backend.binding_path,backend.binding)
    InstructionStore._atomic_json(backend.directory/'owner.json',dict(target=backend.target.to_dict(),
        owner=backend.binding['owner'],state='stopped',process=dict(pid=99999,birth='old fixture')))
    backend.queue.enqueue('retained','pending authorized work','slack_reply');queue=backend.queue.path.read_bytes()
    def verified(backend,grant,evidence):
        return dict(schema_version=1,basis=module.basis(backend,grant),positive=project_proof(),
            negatives={name:dict(native_denial=True) for name in module.CASES},
            evidence_sha256=sha(headless.encoded(evidence).encode()))
    monkeypatch.setattr(module,'verify',verified)
    for index in range(2):
        developer['developer_git']['commit_message']='Project: bounded task '+str(index)
        evidence=dict(fixture_task=index)
        assert module.update(backend,developer,evidence)['status']=='grant_updated'
        backend.binding=json.loads(backend.binding_path.read_text('utf8'))
        assert module.accepted(backend)['basis']==module.basis(backend,developer)
    assert module.update(backend,developer,evidence)['status']=='grant_already_updated'
    history=list((backend.directory/'grant-updates').iterdir());assert len(history)==2
    assert sum((path/'previous-coding-acceptance.json').exists() for path in history)==1
    assert backend.queue.path.read_bytes()==queue
