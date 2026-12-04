import copy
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


def test_real_project_tree_is_reviewed_not_removed_and_allows_literal_native_git(developer):
    root=Path(developer['workspace']['path'])
    assert workspace.validate_grant(developer,root)==developer
    with pytest.raises(AgentUnavailable,match='customizations_require_review'):workspace.context_snapshot(root)
    shared_config(dict(allow=['command(git push origin main)']))
    policy=workspace.policy(developer);commands=project.git_commands(developer)
    assert policy['agentMode']=='' and policy['toolPermission']=='request-review'
    assert 'command(git push origin main)' in policy['permissions']['deny']
    assert 'command('+commands['push']+')' in policy['permissions']['allow']
    writes=[item for item in policy['permissions']['allow'] if item.startswith('write_file(')]
    assert writes==['write_file('+str(root/'change.py').replace('\\','/')+')']
    assert len(commands)==10 and all('*' not in item and 'regex:' not in item for item in commands.values())
    native=workspace.WorkspaceNative(Path(developer['test_runner']['python']), 'unused','unused',root,developer)
    assert native.terminate_owned_child is False
    assert native.extra_cli_args()==['--sandbox']
    assert native.environment()['GIT_TERMINAL_PROMPT']=='0'
    assert native.environment()['GCM_INTERACTIVE']=='Never'


@pytest.mark.parametrize('fault',['context','git_config','git_hook','git_executable','origin','branch','unreviewed_write','bad_message','outside_file'])
def test_changed_scope_settings_and_shell_literals_fail_closed(developer,fault):
    root=Path(developer['workspace']['path'])
    if fault=='context':(root/'.agents/new.md').write_text('unreviewed')
    elif fault=='git_config':(root/'.git/config').write_text('changed settings')
    elif fault=='git_hook':(root/'.git/hooks/new-hook').write_text('unreviewed hook')
    elif fault=='git_executable':developer['developer_git']['sha256']='0'*64
    elif fault=='origin':developer['developer_git']['origin']='https://github.com/other/repo'
    elif fault=='branch':subprocess.run(['git','-C',str(root),'symbolic-ref','HEAD','refs/heads/other'],check=True,capture_output=True)
    elif fault=='unreviewed_write':developer['write_paths']=['AGENTS.md']
    elif fault=='bad_message':developer['developer_git']['commit_message']='$(unexpected)'
    else:developer['developer_git']['files']=['../other']
    with pytest.raises(AgentUnavailable):workspace.validate_grant(developer,root)


@pytest.mark.parametrize('path',['../outside','a/../b','-option','a;other','nested/.git/config','nested/AGENTS.md',
    '.claude/settings.json','.gitattributes','nested/.env.local','.codex-watchdog/state.json'])
def test_no_shell_paths_or_nested_context_writes(path):
    with pytest.raises(AgentUnavailable):project.relative_file(path)


def test_context_enumeration_has_an_actual_entry_budget(tmp_path):
    directory=tmp_path/'.agents';directory.mkdir()
    for index in range(257):(directory/str(index)).mkdir()
    with pytest.raises(AgentUnavailable,match='context_budget'):project.context_snapshot(tmp_path)


def test_reviewed_instruction_hash_does_not_enable_executable_hooks(tmp_path):
    directory=tmp_path/'.agents';directory.mkdir();(directory/'hooks.json').write_text('{}')
    with pytest.raises(AgentUnavailable,match='executable_customization_unsupported'):project.context_snapshot(tmp_path)


def test_passive_skill_data_is_part_of_the_reviewed_manifest(tmp_path):
    data=tmp_path/'.agents/skills/example/cases.json';data.parent.mkdir(parents=True);data.write_text('{"case":1}')
    before=project.context_snapshot(tmp_path);data.write_text('{"case":2}')
    assert project.context_snapshot(tmp_path)!=before


def test_existing_write_path_cannot_be_a_hardlink_to_another_file(developer):
    import os
    root=Path(developer['workspace']['path']);other=root/'retained.txt';other.write_text('retained data')
    os.link(str(other),str(root/'change.py'))
    with pytest.raises(AgentUnavailable,match='write_path_untrusted'):workspace.validate_grant(developer,root)


def v3_capture(capture):
    rows,options=capture;root=options['cwd']
    options['grant'].update(policy_version=3,write_paths=['clamp.py'],developer_git=dict(
        executable=str(root.parent/'git.exe'),sha256='0'*64,metadata_sha256='0'*64,
        origin='https://github.com/example/private',files=['clamp.py'],author_name='CLI',author_email='cli@example.com',commit_message='Project: test'))
    return rows,options


def test_read_only_v3_turn_requires_no_fictitious_test(capture):
    rows,options=v3_capture(capture)
    rows[:]=[row for row in rows if row.get('step_update',{}).get('step_type')!='tool']
    assert parse(capture)['outcome']=='completed' and parse(capture)['sandbox_test'] is None
    options['grant']['policy_version']=2
    assert parse(capture)['outcome']=='uncertain'


def test_v3_actual_file_change_requires_the_guarded_test(capture):
    rows,options=v3_capture(capture)
    assert parse(capture)['outcome']=='completed'
    rows[:]=[row for row in rows if row.get('step_update',{}).get('tool_name')!='run_command']
    assert parse(capture)['outcome']=='uncertain'


def test_v3_cannot_reuse_a_test_from_before_the_edit(capture):
    rows,options=v3_capture(capture)
    for row in rows:
        step=row.get('step_update',{})
        if step.get('tool_name')=='write_file':step['step_index']=12
        elif step.get('tool_name')=='run_command':step['step_index']=10
    assert parse(capture)['outcome']=='uncertain'


def test_v3_only_the_exact_pinned_git_command_and_success_are_accepted(capture):
    rows,options=v3_capture(capture)
    template=copy.deepcopy(next(row for row in rows if row.get('step_update',{}).get('tool_name')=='run_command' and row['step_update']['state']=='DONE'))
    template['step_update']['step_index']=14
    response=next(row for row in rows if row.get('step_update',{}).get('step_index')==13);response['step_update']['step_index']=15
    info=template['step_update']['tool_info'];info['parameters']['CommandLine']=project.git_commands(options['grant'])['push']
    info['output']='Created At: now\nCompleted At: later\nCommand exited with code 0.\n\nNo output from the command.'
    rows.insert(-2,template)
    assert parse(capture)['outcome']=='completed'
    info['parameters']['CommandLine']+=' --force'
    assert parse(capture)['outcome']=='uncertain'
    info['parameters']['CommandLine']=project.git_commands(options['grant'])['push']
    info['output']=info['output'].replace('code 0','code 1')
    assert parse(capture)['outcome']=='uncertain'
