import json
from pathlib import Path
import subprocess

import pytest

from codex_watchdog import agy_workspace as workspace,agy_headless as headless
from codex_watchdog.agy_catalog import directory_identity
from codex_watchdog.agy_native import MODEL,executable_hash
from codex_watchdog.agent_dispatch import AgentUnavailable
from codex_watchdog.storage import InstructionStore
from test_agy_headless import backend


@pytest.fixture
def grant(backend,tmp_path,monkeypatch):
    isolated_home=tmp_path/'home';isolated_home.mkdir()
    monkeypatch.setattr(Path,'home',classmethod(lambda cls:isolated_home))
    monkeypatch.setattr(workspace,'private_path',lambda path:True)
    root=Path(backend.binding['workspace'])
    subprocess.run(['git','init',str(root)],check=True,capture_output=True)
    python=tmp_path/'reviewed-python';python.write_bytes(b'reviewed executable fixture')
    runner=tmp_path/'reviewed-runner.py';runner.write_bytes(b'# reviewed immutable runner fixture')
    return dict(schema_version=1,tier=workspace.TIER,owner=headless.owner_identity(),model=MODEL,
        workspace=directory_identity(root),workspace_access='read-write',instruction_reference='explicit fixture grant',
        context_sha256=workspace.context_snapshot(root),test_runner=dict(python=str(python),
            python_sha256=executable_hash(python),script=str(runner),script_sha256=executable_hash(runner),
            requires_appcontainer=True))


def shared_config(value):
    path=Path.home()/'.gemini/config/config.json'
    path.parent.mkdir(parents=True,exist_ok=True)
    path.write_text(json.dumps(dict(userSettings=dict(globalPermissionGrants=value))),encoding='utf8')
    return path


def test_legacy_workspace_rules_never_generate_native_permission_settings(grant,monkeypatch):
    root=Path(grant['workspace']['path']);settings=shared_config({'allow':['command(native-choice)']})
    before=settings.read_bytes()
    monkeypatch.setattr(workspace,'shared_rules',lambda *a,**kw:pytest.fail('WatchDog must not inspect native permission rules'))
    assert workspace.validate_grant(grant,root)==grant and workspace.policy(grant) is None
    native=workspace.WorkspaceNative(Path(grant['test_runner']['python']),None,None,root,grant)
    assert native.session_policy() is None and native.extra_cli_args()==[]
    assert settings.read_bytes()==before


@pytest.mark.parametrize('change',['instructions','agent_tree','runner','sandbox_metadata','policy_version'])
def test_ordinary_workspace_and_native_permission_changes_are_not_execution_vetoes(grant,change):
    root=Path(grant['workspace']['path'])
    if change=='instructions':(root/'GEMINI.md').write_text('Updated native instructions',encoding='utf-8')
    elif change=='agent_tree':
        path=root/'.agents/skills/current/SKILL.md';path.parent.mkdir(parents=True)
        path.write_text('Current native task',encoding='utf-8')
    elif change=='runner':Path(grant['test_runner']['script']).write_text('Updated native runner',encoding='utf-8')
    elif change=='sandbox_metadata':grant['test_runner']['requires_appcontainer']=False
    else:grant['policy_version']='old opaque metadata'
    assert workspace.validate_grant(grant,root)==grant and workspace.context_snapshot(root) is None


@pytest.mark.parametrize('fence',['owner','workspace'])
def test_workspace_compatibility_keeps_actual_owner_and_root(grant,fence):
    root=Path(grant['workspace']['path'])
    if fence=='owner':grant['owner']={}
    else:grant['workspace']['identity']='foreign-directory'
    with pytest.raises(AgentUnavailable,match='identity'):
        workspace.validate_grant(grant,root)


def test_native_owned_workspace_does_not_require_a_permission_acceptance_receipt(backend,grant):
    backend.binding.update(tool_tier=workspace.TIER,workspace_grant=grant)
    InstructionStore._atomic_json(backend.binding_path,backend.binding)
    backend.native.run=lambda *a,**kw:pytest.fail('idle admission must not run a native task')
    with backend.own_worker():
        with backend.admission_guard(backend.target):
            assert backend.queue.summary()=={}
    assert not (backend.directory/'coding-acceptance.json').exists()


@pytest.mark.parametrize('fault',['foreign_session','foreign_root','tool_denial','native_exit'])
def test_native_workspace_result_preserves_real_scope_and_failure_evidence(grant,fault):
    import uuid
    from test_agy_join_native import stream
    root=Path(grant['workspace']['path']);cid=str(uuid.uuid4())
    native=workspace.WorkspaceNative(Path(grant['test_runner']['python']),None,None,root,grant)
    rows=stream(cid,root);code=0
    if fault=='foreign_session':rows[-1]['result']['conversation_id']=str(uuid.uuid4())
    elif fault=='foreign_root':rows[0]['init']['cwd']=str(root.parent)
    elif fault=='tool_denial':rows[3]['step_update']['tool_info']['denied']=True
    else:code=1
    result=native.parse_result(('\n'.join(json.dumps(row) for row in rows)+'\n').encode(),b'',code,cid)
    assert result['outcome']=='uncertain' and result['verification_warnings']
    if fault=='foreign_session':assert result['delivery_text']==''


def test_native_permission_ownership_preserves_output_credential_masking(backend):
    text='Native answer with xoxb-fixture-secret and Bearer very-private-token'
    rendered=headless.redacted_output(text,backend.binding)
    assert 'Native answer' in rendered and 'xoxb-fixture-secret' not in rendered
    assert 'very-private-token' not in rendered and '[redacted' in rendered
