import copy
import os
from pathlib import Path
import shutil
import subprocess

import pytest

from codex_watchdog import agy_developer_policy as project,agy_workspace as workspace,antigravity_windows
from codex_watchdog.agent_dispatch import AgentUnavailable
from codex_watchdog.agy_native import executable_hash
from test_agy_workspace import grant,shared_config
from test_agy_headless import backend
from test_agy_coding_result import capture,parse


@pytest.fixture
def developer(grant,monkeypatch):
    root=Path(grant['workspace']['path'])
    git=Path(shutil.which('git')).resolve()
    subprocess.run([str(git),'-C',str(root),'symbolic-ref','HEAD','refs/heads/main'],check=True,capture_output=True)
    subprocess.run([str(git),'-C',str(root),'remote','add','origin','https://github.com/example/private'],check=True,capture_output=True)
    rules=root/'.agents/skills/reviewed/SKILL.md';rules.parent.mkdir(parents=True);rules.write_text('Reviewed local project rules')
    grant.update(policy_version=3,write_paths=['change.py'],context_sha256=project.context_snapshot(root),
        developer_git=dict(executable=str(git),sha256=executable_hash(git),origin='https://github.com/example/private',
            metadata_sha256=project.git_snapshot(root),files=['change.py'],author_name='Reviewed CLI',
            author_email='owner@example.com',commit_message='Project: reviewed bounded change'))
    monkeypatch.setattr(antigravity_windows,'trusted_tool_path',lambda path:True)
    return grant


def v3_capture(capture):
    rows,options=capture;root=options['cwd']
    options['grant'].update(policy_version=3,write_paths=['clamp.py'],developer_git=dict(
        executable=str(root.parent/'git.exe'),sha256='0'*64,metadata_sha256='0'*64,
        origin='https://github.com/example/private',files=['clamp.py'],author_name='CLI',author_email='cli@example.com',commit_message='Project: test'))
    return rows,options


def v3_publishing_capture(capture):
    rows,options=v3_capture(capture)
    template=copy.deepcopy(next(row for row in rows if row.get('step_update',{}).get('tool_name')=='run_command' and row['step_update']['state']=='DONE'))
    response=next(row for row in rows if row.get('step_update',{}).get('step_index')==13);response['step_update']['step_index']=18
    for index,operation in enumerate(('stage','staged_check','commit','push'),14):
        item=copy.deepcopy(template);item['step_update']['step_index']=index
        info=item['step_update']['tool_info'];info['parameters']['CommandLine']=project.git_commands(options['grant'])[operation]
        info['output']='Created At: now\nCompleted At: later\nCommand exited with code 0.\n\nNo output from the command.'
        rows.insert(-2,item)
    info=item['step_update']['tool_info']
    return rows,options,info


def _exact_budget_grant(developer):
    exact=copy.deepcopy(developer)
    exact['developer_git']['commit_message']='m'
    files=list(exact['developer_git']['files'])
    while project.MAX_NATIVE_COMMAND_CHARS-len(project.git_commands(exact)['commit'])>150:
        files.append('sub/item_'+f'{len(files):02d}_'+'a'*30+'.py')
        exact['write_paths']=list(files)
        exact['developer_git']['files']=list(files)
    remaining=project.MAX_NATIVE_COMMAND_CHARS-len(project.git_commands(exact)['commit'])
    exact['developer_git']['commit_message']='m'*(1+remaining)
    return exact


def test_legacy_developer_metadata_never_generates_cli_permissions(developer):
    root=Path(developer['workspace']['path'])
    before=copy.deepcopy(developer)
    assert project.validate(developer,root)==developer
    assert project.context_snapshot(root) is None and project.git_snapshot(root) is None
    assert project.git_commands(developer)=={} and workspace.policy(developer) is None
    (root/'AGENTS.md').write_text('New native project instructions',encoding='utf-8')
    (root/'.agents/skills/reviewed/SKILL.md').write_text('Changed skill',encoding='utf-8')
    native=workspace.WorkspaceNative(Path(developer['test_runner']['python']),None,None,root,developer)
    native.context_preflight()
    assert native.session_policy() is None and native.extra_cli_args()==[]
    assert native.environment()['GIT_TERMINAL_PROMPT']=='0'
    assert native.environment()['GCM_INTERACTIVE']=='Never'
    assert developer==before


@pytest.mark.parametrize('fence',['owner','workspace'])
def test_native_developer_keeps_actual_owner_and_workspace_fences(developer,fence):
    root=Path(developer['workspace']['path'])
    changed=copy.deepcopy(developer)
    if fence=='owner':changed['owner']={'foreign':'owner'}
    else:changed['workspace']={'path':str(root.parent),'identity':'foreign'}
    with pytest.raises(AgentUnavailable,match='identity'):
        workspace.validate_grant(changed,root)


@pytest.mark.parametrize('deadline',[0,301,True,'300'])
def test_native_developer_deadline_is_an_actual_resource_bound(developer,deadline):
    developer['native_timeout_seconds']=deadline
    with pytest.raises(AgentUnavailable,match='deadline_invalid'):
        workspace.WorkspaceNative(Path(developer['test_runner']['python']),None,None,
            Path(developer['workspace']['path']),developer)


def test_caller_cannot_extend_the_native_developer_deadline(developer):
    developer['native_timeout_seconds']=30
    native=workspace.WorkspaceNative(Path(developer['test_runner']['python']),None,None,
        Path(developer['workspace']['path']),developer,timeout=300)
    assert native.timeout==30
