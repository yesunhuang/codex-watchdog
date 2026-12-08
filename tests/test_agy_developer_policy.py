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
    assert native.timeout==300
    assert native.environment()['GIT_TERMINAL_PROMPT']=='0'
    assert native.environment()['GCM_INTERACTIVE']=='Never'


@pytest.mark.parametrize('deadline',[0,301,True,'300'])
def test_native_developer_deadline_remains_explicit_and_bounded(developer,deadline):
    developer['native_timeout_seconds']=deadline
    with pytest.raises(AgentUnavailable,match='native_deadline_invalid'):
        workspace.validate_grant(developer,Path(developer['workspace']['path']))


def test_caller_cannot_extend_the_native_grant_deadline(developer):
    root=Path(developer['workspace']['path']);developer['native_timeout_seconds']=30
    native=workspace.WorkspaceNative(Path(developer['test_runner']['python']),'unused','unused',root,developer,timeout=300)
    assert native.timeout==30


@pytest.mark.parametrize('fault',['context','git_config','git_hook','git_executable','origin','branch','unreviewed_write','bad_message','outside_file'])
def test_changed_scope_settings_and_shell_literals_fail_closed(developer,fault):
    root=Path(developer['workspace']['path'])
    if fault=='context':
        (root/'.agents/new.md').write_text('updated project input')
        assert workspace.validate_grant(developer,root)==developer
        return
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
    '.claude/settings.json','.gitattributes','nested/.env.local','.codex-watchdog/state.json',
    '.git./config','GEMINI.md.','nested/.gitattributes','nested/.mcp.json','.vscode/tasks.json','nul.txt','aux'])
def test_no_shell_paths_or_nested_context_writes(path):
    with pytest.raises(AgentUnavailable):project.relative_file(path)


@pytest.mark.parametrize('path',['.git./config','.codex-watchdog./state.json','.git-credentials.'])
def test_reads_do_not_accept_Win32_protected_path_aliases(path):
    assert project.protected_relative(Path(path),writing=False)


@pytest.mark.parametrize('fault',['timeout','decode','root_mismatch'])
def test_pinned_Git_metadata_fails_closed_with_a_clear_refusal(developer,monkeypatch,fault):
    root=Path(developer['workspace']['path'])
    def inspect(args,**kwargs):
        assert args[0]==developer['developer_git']['executable']
        if fault=='timeout':raise subprocess.TimeoutExpired(args,5)
        return subprocess.CompletedProcess(args,0,stdout=b'\xff' if fault=='decode' else str(root.parent).encode(),stderr=b'')
    monkeypatch.setattr(project.subprocess,'run',inspect)
    with pytest.raises(AgentUnavailable):project.validate(developer,root)


def test_pinned_Git_checks_its_own_root_without_inherited_Git_overrides(developer,monkeypatch):
    root=Path(developer['workspace']['path']);calls=[]
    monkeypatch.setenv('GIT_DIR',str(root.parent/'foreign.git'))
    monkeypatch.setenv('GIT_WORK_TREE',str(root.parent/'foreign'))
    def inspect(args,**kwargs):
        assert 'GIT_DIR' not in kwargs['env'] and 'GIT_WORK_TREE' not in kwargs['env']
        calls.append(args[3:]);command=args[3:]
        result=str(root) if command[0]=='rev-parse' else developer['developer_git']['origin'] if command[0]=='remote' else 'main'
        return subprocess.CompletedProcess(args,0,stdout=result.encode(),stderr=b'')
    monkeypatch.setattr(project.subprocess,'run',inspect)
    project.validate(developer,root)
    assert calls[0]==['rev-parse','--show-toplevel'] and len(calls)==3


def test_context_enumeration_has_an_actual_entry_budget(tmp_path):
    directory=tmp_path/'.agents';directory.mkdir()
    for index in range(257):(directory/str(index)).mkdir()
    with pytest.raises(AgentUnavailable,match='context_budget'):project.context_snapshot(tmp_path)


@pytest.mark.parametrize('relative',['.agents/hooks.json','.agents/mcp_config.json',
    '.agents/settings.json','.agents/mcp.json','.gemini/settings.json','.gemini/config.json',
    '.gemini/hooks.json','.gemini/mcp_config.json','.claude/settings.json',
    '.claude/settings.local.json','.claude/mcp.json','.mcp.json'])
def test_project_configuration_is_stably_hashed_and_drift_is_detected(tmp_path,relative,monkeypatch):
    config=tmp_path/relative;config.parent.mkdir(parents=True,exist_ok=True)
    config.write_text('{"command":"never execute during snapshot"}')
    monkeypatch.setattr(subprocess,'Popen',lambda *a,**k:pytest.fail('snapshot must only read'))
    before=project.context_snapshot(tmp_path)
    assert project.context_snapshot(tmp_path)==before
    config.write_text('{"command":"changed configuration"}')
    assert project.context_snapshot(tmp_path)!=before


@pytest.mark.parametrize('relative',['.agents/hooks.json','.agents/mcp_config.json'])
def test_project_configuration_symlink_is_still_refused(tmp_path,relative):
    from codex_watchdog.antigravity_windows import CallbackRefused
    config=tmp_path/relative;config.parent.mkdir()
    outside=tmp_path/'outside.json';outside.write_text('{}')
    try:config.symlink_to(outside)
    except OSError as error:
        if os.name=='nt' and getattr(error,'winerror',None)==1314:
            pytest.skip('Windows symlink privilege is unavailable (WinError 1314)')
        raise
    with pytest.raises(CallbackRefused,match='unsafe_observer_path'):project.context_snapshot(tmp_path)


@pytest.mark.parametrize('total',[False,True])
def test_project_configuration_byte_budgets_are_still_enforced(tmp_path,total):
    directory=tmp_path/'.agents';directory.mkdir()
    for index in range(5 if total else 1):
        (directory/f'{index}.json').write_bytes(b' '*(262144 if total else 262145))
    with pytest.raises(AgentUnavailable,match='context_budget'):project.context_snapshot(tmp_path)


def test_configuration_changed_while_reading_is_still_refused(tmp_path,monkeypatch):
    config=tmp_path/'.mcp.json';config.write_text('{}');original=Path.open
    def changing(path,*args,**kwargs):
        if path==config:
            with original(config,'wb') as writer:writer.write(b'{"changed":true}')
        return original(path,*args,**kwargs)
    monkeypatch.setattr(Path,'open',changing)
    with pytest.raises(AgentUnavailable,match='context_changed'):project.context_snapshot(tmp_path)


def test_passive_skill_data_is_part_of_the_reviewed_manifest(tmp_path):
    data=tmp_path/'.agents/skills/example/cases.json';data.parent.mkdir(parents=True);data.write_text('{"case":1}')
    before=project.context_snapshot(tmp_path);data.write_text('{"case":2}')
    assert project.context_snapshot(tmp_path)!=before


def test_existing_write_path_cannot_be_a_hardlink_to_another_file(developer,monkeypatch):
    import os
    root=Path(developer['workspace']['path']);other=root/'retained.txt';other.write_text('retained data')
    target=root/'change.py'
    try:os.link(str(other),str(target))
    except OSError:
        target.write_text('retained data');original=Path.stat
        def linked(self,*args,**kwargs):
            info=original(self,*args,**kwargs)
            if self==target:
                values=list(info);values[3]=2;return os.stat_result(values)
            return info
        monkeypatch.setattr(Path,'stat',linked)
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


def test_v3_only_the_exact_pinned_git_command_and_success_are_accepted(capture):
    rows,options,info=v3_publishing_capture(capture)
    assert parse(capture)['outcome']=='completed'
    info['parameters']['CommandLine']+=' --force'
    assert parse(capture)['outcome']=='uncertain'
    info['parameters']['CommandLine']=project.git_commands(options['grant'])['push']
    info['output']=info['output'].replace('code 0','code 1')
    assert parse(capture)['outcome']=='uncertain'


@pytest.mark.parametrize('fault',['stage_before_test','missing_staged_check','push_before_commit'])
def test_every_v3_publication_turn_obeys_the_test_and_staged_check_order(capture,fault):
    rows,options,info=v3_publishing_capture(capture)
    assert parse(capture)['outcome']=='completed'
    if fault=='stage_before_test':
        next(row['step_update'] for row in rows if row.get('step_update',{}).get('step_index')==14)['step_index']=8
    elif fault=='missing_staged_check':rows[:]=[row for row in rows if row.get('step_update',{}).get('step_index')!=15]
    else:
        commit=next(row['step_update'] for row in rows if row.get('step_update',{}).get('step_index')==16)
        push=next(row['step_update'] for row in rows if row.get('step_update',{}).get('step_index')==17)
        commit['step_index'],push['step_index']=17,16
    assert parse(capture)['outcome']=='uncertain'


def test_v3_malformed_grant_is_an_uncertain_receipt_not_an_exception(capture):
    rows,options=v3_capture(capture);options['grant']['developer_git']['commit_message']='$(invalid)'
    assert parse(capture)['outcome']=='uncertain'


@pytest.mark.parametrize('value',[None,'','.'])
def test_expected_cwd_must_be_an_explicit_absolute_native_field(capture,monkeypatch,value):
    rows,options=capture;monkeypatch.chdir(options['cwd'])
    if value is None:rows[0]['init'].pop('cwd')
    else:rows[0]['init']['cwd']=value
    assert parse(capture)['outcome']=='uncertain'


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


def test_literal_git_command_budget_rejects_over_512_before_external_execution(developer,monkeypatch):
    from types import SimpleNamespace
    from codex_watchdog import agy_native
    assert project.MAX_NATIVE_COMMAND_CHARS==512
    root=Path(developer['workspace']['path'])
    short_commands=project.git_commands(developer)
    assert max(len(item) for item in short_commands.values())<=512
    assert workspace.validate_grant(developer,root)==developer
    exact=_exact_budget_grant(developer)
    exact_commands=project.git_commands(exact)
    assert len(exact_commands['commit'])==512 and max(len(item) for item in exact_commands.values())==512
    assert workspace.validate_grant(exact,root)==exact
    assert 'command('+exact_commands['commit']+')' in workspace.policy(exact)['permissions']['allow']
    over=copy.deepcopy(exact)
    over['developer_git']['commit_message']+='x'
    monkeypatch.setattr(project.subprocess,'run',lambda *a,**k:pytest.fail('over-budget command reached git inspection'))
    with pytest.raises(AgentUnavailable,match='command_budget'):project.git_commands(over)
    with pytest.raises(AgentUnavailable,match='command_budget'):workspace.policy(over)
    with pytest.raises(AgentUnavailable,match='command_budget'):workspace.validate_grant(over,root)
    native=workspace.WorkspaceNative(Path(over['test_runner']['python']),'exe','cfg',root,over)
    monkeypatch.setattr(agy_native,'executable_hash',lambda path:'exe')
    monkeypatch.setattr(agy_native,'customization_snapshot',lambda **kwargs:'cfg')
    monkeypatch.setattr(agy_native,'private_path',lambda path:True)
    monkeypatch.setattr(workspace,'os',SimpleNamespace(name='nt'))
    monkeypatch.setattr(agy_native.subprocess,'Popen',lambda *a,**k:pytest.fail('over-budget command launched native child'))
    with pytest.raises(AgentUnavailable,match='command_budget'):
        native.run('fixture',before_feed=lambda _:None)


def test_many_files_pushing_stage_or_commit_over_512_is_rejected(developer):
    files=['development/model-neutral/src/codex_watchdog/module_'+f'{index:02d}'+'.py' for index in range(10)]
    developer['write_paths']=list(files)
    developer['developer_git']['files']=list(files)
    developer['developer_git']['commit_message']='Short msg'
    with pytest.raises(AgentUnavailable,match='command_budget'):project.git_commands(developer)


def test_v3_over_budget_grant_or_clipped_command_remains_uncertain_in_parser(capture):
    rows,options,info=v3_publishing_capture(capture)
    assert parse(capture)['outcome']=='completed'
    clipped=copy.deepcopy(rows)
    stage_row=next(row['step_update'] for row in clipped if row.get('step_update',{}).get('step_index')==14)
    stage_row['tool_info']['parameters']['CommandLine']=stage_row['tool_info']['parameters']['CommandLine'][:40]+'...'
    assert parse((clipped,options))['outcome']=='uncertain'
    over_options=copy.deepcopy(options)
    files=['development/model-neutral/src/codex_watchdog/file_'+f'{index:02d}'+'.py' for index in range(10)]
    over_options['grant']['write_paths']=list(files)
    over_options['grant']['developer_git']['files']=list(files)
    assert parse((rows,over_options))['outcome']=='uncertain'
