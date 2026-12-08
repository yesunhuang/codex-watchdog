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


def test_scoped_policy_has_only_project_files_and_one_exact_test_command(grant):
    value=workspace.policy(grant)
    assert value['toolPermission']=='strict' and value['agentMode']=='accept-edits'
    assert value['useG1Credits'] is False and value['enableTerminalSandbox'] is True
    allowed=value['permissions']['allow']
    assert not any('*' in rule or 'regex:' in rule for rule in allowed)
    assert [rule for rule in allowed if rule.startswith('command(')]==['command('+workspace.command(grant)+')']
    assert all('unsandboxed' not in rule for rule in allowed+value['permissions']['deny'])
    assert workspace.validate_grant(grant,Path(grant['workspace']['path']))==grant


def test_text_attempt_model_parameter_cannot_expand_a_legacy_coding_grant(grant, tmp_path, monkeypatch):
    native = workspace.WorkspaceNative(tmp_path/'unused-native', 'unused', 'unused',
        Path(grant['workspace']['path']), grant)
    monkeypatch.setattr(native, 'preflight', lambda: pytest.fail('mismatched grant reached native preflight'))
    monkeypatch.setattr(subprocess, 'Popen', lambda *a, **k: pytest.fail('mismatched grant launched a child'))
    with pytest.raises(AgentUnavailable, match='coding_attempt_model_not_authorized'):
        native.run('fixture', before_feed=lambda _: None, expected_model='gemini-4-carbon-medium')


@pytest.mark.parametrize('fault',['owner','workspace','context','runner_changed','runner_inside','no_appcontainer'])
def test_grant_cannot_reuse_foreign_or_changed_execution_scope(grant,backend,fault):
    root=Path(grant['workspace']['path'])
    if fault=='owner':grant['owner']={}
    elif fault=='workspace':grant['workspace']['identity']='wrong'
    elif fault=='context':
        (root/'GEMINI.md').write_text('new rules',encoding='utf8')
        assert workspace.validate_grant(grant,root)==grant
        return
    elif fault=='runner_changed':Path(grant['test_runner']['script']).write_text('modified',encoding='utf8')
    elif fault=='runner_inside':grant['test_runner']['script']=str(root/'editable.py')
    else:grant['test_runner']['requires_appcontainer']=False
    with pytest.raises(AgentUnavailable):workspace.validate_grant(grant,root)


def test_unreviewed_agent_tree_refuses_instead_of_silently_loading_it(grant):
    root=Path(grant['workspace']['path']);(root/'.agents').mkdir()
    with pytest.raises(AgentUnavailable,match='customizations_require_review'):
        workspace.context_snapshot(root)


def test_unaccepted_coding_never_claims_a_provider_or_native_input(backend,grant):
    backend.binding.update(tool_tier=workspace.TIER,workspace_grant=grant)
    InstructionStore._atomic_json(backend.binding_path,backend.binding)
    backend.native.run=lambda *a,**k:pytest.fail('unaccepted coding must not execute')
    with backend.own_worker():
        with pytest.raises(AgentUnavailable):
            with backend.admission_guard(backend.target):pytest.fail('provider claim must stay available')
        assert backend.queue.summary()=={}
        backend.queue.enqueue('retained','pending input','slack_reply')
        with pytest.raises(AgentUnavailable,match='native_acceptance_incomplete'):
            backend.work_once(None)
        assert backend.queue.summary()=={'queued':1}


def test_shell_constructs_cannot_enter_the_fixed_command_path():
    for value in ('bad\npath','bad\rpath','bad*path','$(command)','thing(x)'):
        with pytest.raises(AgentUnavailable):workspace.quote(value)


def test_unaccepted_tier_starts_no_provider_listener_or_lifecycle_ticket(backend,monkeypatch):
    from codex_watchdog.agy_commands import services
    from codex_watchdog import messaging_setup
    backend.binding['tool_tier']=workspace.TIER
    monkeypatch.setattr(messaging_setup,'prepare_launch',lambda *a,**k:pytest.fail('provider setup must not start'))
    with pytest.raises(AgentUnavailable,match='native_acceptance_incomplete'):services(backend)


def shared_config(value):
    path=Path.home()/'.gemini/config/config.json'
    path.parent.mkdir(parents=True,exist_ok=True)
    path.write_text(json.dumps(dict(userSettings=dict(globalPermissionGrants=value))),encoding='utf8')
    return path


def test_v2_does_not_inherit_extra_shared_allows_or_mutate_global_settings(grant):
    path=shared_config(dict(allow=['command(git push origin main)','read_file(*)'],
                            ask=['command(review-required)'],deny=['command(sudo)']))
    before=path.read_bytes()
    old=workspace.policy(grant)
    grant['policy_version']=2
    policy=workspace.policy(grant)
    assert policy['toolPermission']=='request-review' and policy['agentMode']=='accept-edits'
    assert policy['permissions']['ask']==['command(review-required)']
    assert all(rule in policy['permissions']['deny'] for rule in
        ('command(git push origin main)','read_file(*)','command(sudo)'))
    assert [rule for rule in policy['permissions']['allow'] if rule.startswith('command(')]==['command('+workspace.command(grant)+')']
    assert path.read_bytes()==before
    assert old['toolPermission']=='strict' and 'command(git push origin main)' not in old['permissions']['deny']
    assert headless.POLICY['toolPermission']=='strict'


@pytest.mark.parametrize('rules',[[],{'unknown':['command(git)']}, {'allow':'*'},
    {'allow':['unknown_action(*)']},{'allow':['command(x)\ncommand(y)']},
    {'allow':['command(x)']*129}])
def test_v2_unknown_or_unbounded_shared_rules_fail_closed(grant,rules):
    shared_config(rules);grant['policy_version']=2
    with pytest.raises(AgentUnavailable):workspace.policy(grant)


def test_v2_shared_rule_change_updates_literal_policy_and_advisory_snapshot(grant):
    from codex_watchdog.agy_native import customization_snapshot
    path=shared_config(dict(allow=['command(one)']))
    before=customization_snapshot(version=2)
    grant['policy_version']=2;old_policy=workspace.policy(grant)
    path.write_text(json.dumps(dict(userSettings=dict(globalPermissionGrants=dict(allow=['command(two)'])))),encoding='utf8')
    assert customization_snapshot(version=2)!=before
    assert workspace.policy(grant)!=old_policy


@pytest.mark.parametrize('version',[0,4,True,'2'])
def test_unknown_policy_version_is_not_silently_adopted(grant,version):
    grant['policy_version']=version
    with pytest.raises(AgentUnavailable):workspace.validate_grant(grant,Path(grant['workspace']['path']))
    with pytest.raises(AgentUnavailable):workspace.policy(grant)
