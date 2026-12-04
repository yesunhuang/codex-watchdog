"""Bounded Windows custody/callback fixtures; no vendor or model subprocesses."""
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
import json
import os
import sys

import pytest

from codex_watchdog import agy_catalog, agy_windows as module
from codex_watchdog.agent_dispatch import AgentUnavailable

CID='11111111-2222-4333-8444-555555555555'


@pytest.fixture
def rig(tmp_path,monkeypatch):
    workspace=tmp_path/'project';workspace.mkdir()
    executable=tmp_path/'agy.exe';executable.write_bytes(b'fixture')
    command=tmp_path/'cmd.exe';command.write_bytes(b'fixture-shell')
    resource=tmp_path/'presence'/('{}.lock'.format(CID));resource.parent.mkdir();resource.touch()
    monkeypatch.setattr(module,'private_path',lambda _:True)
    monkeypatch.setattr(module,'trusted_tool_path',lambda _:True)
    monkeypatch.setattr(module,'windows_os_tool_path',lambda _:True)
    monkeypatch.setattr(agy_catalog,'private_path',lambda _:True)
    monkeypatch.setattr(module,'presence_path',lambda cid:resource.parent/(cid+'.lock'))
    monkeypatch.setattr(module,'busy',lambda _:True)
    monkeypatch.setattr(module,'windows_resource_identity',lambda _:(123,100))
    metadata=dict(conversation_id=CID,step_count=0,last_user_step_index=-1,native_cwd=str(workspace),
        status='CASCADE_RUN_STATUS_IDLE',idle=True,indexed_exact_lookup=True)
    monkeypatch.setattr(module,'vendor_session',lambda *a,**k:deepcopy(metadata))
    processes={123:SimpleNamespace(pid=123,birth=100,image=str(executable),alive=True,same_user=True),
        124:SimpleNamespace(pid=124,birth=200,image=str(command),alive=True,same_user=True),
        125:SimpleNamespace(pid=125,birth=300,image=str(Path(sys.executable).resolve()),alive=True,same_user=True)}
    entries=[SimpleNamespace(pid=123,parent_pid=122),SimpleNamespace(pid=124,parent_pid=123),
        SimpleNamespace(pid=125,parent_pid=124)]
    reader=SimpleNamespace(identity=lambda pid:deepcopy(processes.get(pid)),entries=lambda limit:deepcopy(entries))
    args=dict(expected_sha256=module.executable_hash(executable),reader=reader)
    def owner(**kwargs):return module.current_owner(CID,workspace,executable,**dict(args,**kwargs))
    raw=json.dumps(dict(conversation_id=CID,cwd=str(workspace),workspace=dict(current_dir=str(workspace)),
        model=dict(id='Gemini 4 Carbon (Low)',effort='low'),version='fixture',agent_state='idle',
        email='not-retained',prompt='not-retained')).encode()
    def callback(**kwargs):
        return module.authenticate_callback(raw,CID,workspace,executable,callback_pid=125,
            command_interpreter=command,input_peer=lambda:123,**dict(args,**kwargs))
    return SimpleNamespace(owner=owner,callback=callback,processes=processes,entries=entries,
        resource=resource,executable=executable,workspace=workspace,metadata=metadata,reader=reader)


def test_read_only_custody_is_model_free_and_never_a_handoff(rig):
    before=rig.resource.read_bytes(),rig.resource.stat()
    value=rig.owner()
    assert value['process']['pid']==123 and value['native_cursor']['step_count']==0
    assert value['sole_held_native_owner'] is True and value['execution_authorized'] is False
    assert value['root_evidence']=='indexed-vendor-workspace'
    assert 'model' not in value and 'effort' not in value
    assert (rig.resource.read_bytes(),rig.resource.stat())==before


@pytest.mark.parametrize('fault',['free','ambiguous','wrong_birth','wrong_image','foreign','dead','nonempty_resource'])
def test_idle_metadata_never_overrules_missing_or_foreign_custody(rig,monkeypatch,fault):
    if fault=='free':monkeypatch.setattr(module,'busy',lambda _:False)
    elif fault=='ambiguous':monkeypatch.setattr(module,'windows_resource_identity',lambda _:None)
    elif fault=='wrong_birth':rig.processes[123].birth+=1
    elif fault=='wrong_image':rig.processes[123].image=str(rig.workspace)
    elif fault=='foreign':rig.processes[123].same_user=False
    elif fault=='dead':rig.processes[123].alive=False
    else:rig.resource.write_bytes(b'payload')
    with pytest.raises(AgentUnavailable):rig.owner()


@pytest.mark.parametrize('fault',['holder','cursor','root','image_bytes','resource','process'])
def test_custody_rechecks_every_generation_and_vendor_cursor(rig,monkeypatch,fault):
    count=[0]
    def holder(_):
        count[0]+=1
        if count[0]==2:
            if fault=='holder':return (124,200)
            if fault=='cursor':rig.metadata['step_count']=1
            if fault=='root':
                rig.workspace.rename(rig.workspace.with_name('old-root'));rig.workspace.mkdir()
            if fault=='image_bytes':rig.executable.write_bytes(b'edited!')
            if fault=='resource':
                new=rig.resource.with_suffix('.new');new.touch();new.replace(rig.resource)
            if fault=='process':rig.processes[123].birth+=1
        return (123,100)
    monkeypatch.setattr(module,'windows_resource_identity',holder)
    with pytest.raises(AgentUnavailable):rig.owner()


def test_callback_correlates_pipe_exact_ancestors_and_custody_but_not_policy(rig):
    value=rig.callback()
    assert value['model']==dict(id='Gemini 4 Carbon (Low)',effort='low')
    assert value['callback_origin_authenticated'] is True
    assert value['effective_policy_authenticated'] is False and value['execution_authorized'] is False
    assert 'prompt' not in value and 'email' not in value
    assert value['provenance']!='authenticated-native-statusline-v1'


@pytest.mark.parametrize('fault',['shell_image','shell_parent','callback_image','birth_reuse','foreign_shell',
    'unknown_pipe','wrong_pipe','duplicate_pid','snapshot_budget'])
def test_callback_ancestry_or_pipe_ambiguity_refuses_only_observation(rig,monkeypatch,fault):
    if fault=='shell_image':rig.processes[124].image=str(rig.executable)
    elif fault=='shell_parent':rig.entries[1].parent_pid=122
    elif fault=='callback_image':rig.processes[125].image=str(rig.executable)
    elif fault=='birth_reuse':rig.processes[124].birth=400
    elif fault=='foreign_shell':rig.processes[124].same_user=False
    elif fault in ('unknown_pipe','wrong_pipe'):
        original=module.authenticate_callback
        def changed(*args,**kwargs):
            kwargs['input_peer']=lambda:None if fault=='unknown_pipe' else 124
            return original(*args,**kwargs)
        monkeypatch.setattr(module,'authenticate_callback',changed)
    elif fault=='duplicate_pid':rig.entries.append(deepcopy(rig.entries[-1]))
    else:rig.reader.entries=lambda limit:None
    with pytest.raises(AgentUnavailable):rig.callback()
    assert rig.owner()['execution_authorized'] is False


def test_callback_rechecks_pipe_parent_and_process_after_metadata(rig,monkeypatch):
    from codex_watchdog import agy_observation
    actual=agy_observation.statusline_metadata
    def changed(*args):
        result=actual(*args);rig.entries[-1].parent_pid=123
        return result
    monkeypatch.setattr(agy_observation,'statusline_metadata',changed)
    with pytest.raises(AgentUnavailable,match='callback_sample_changed'):rig.callback()


def test_observation_model_mapping_is_not_required_for_unknown_selection(rig,monkeypatch):
    from codex_watchdog import agy_observation
    original=agy_observation.statusline_metadata
    def unknown(raw,*args):
        value=json.loads(raw);value['model']=None
        return original(json.dumps(value).encode(),*args)
    monkeypatch.setattr(agy_observation,'statusline_metadata',unknown)
    assert rig.callback()['model'] is None


@pytest.mark.skipif(os.name!='nt',reason='Windows system directory and native servicing-owner ACL')
def test_real_os_resolved_command_interpreter_has_approved_servicing_acl():
    from codex_watchdog.antigravity_windows import windows_os_tool_path
    command=module.system_command_interpreter()
    assert command.name.casefold()=='cmd.exe' and command.is_file()
    assert windows_os_tool_path(command)


@pytest.mark.parametrize('override',['input_peer','command_interpreter','callback_pid'])
def test_live_callback_cannot_override_native_input_or_system_shell_before_any_probe(monkeypatch,override):
    monkeypatch.setattr(module,'Win32ProcessReader',lambda:pytest.fail('live override reached native collection'))
    kwargs=dict(input_peer=lambda:123) if override=='input_peer' else (
        dict(command_interpreter='foreign-cmd.exe') if override=='command_interpreter' else dict(callback_pid=-1))
    with pytest.raises(AgentUnavailable,match='live_overrides_forbidden'):
        module.authenticate_callback(b'{}',CID,'unused','unused',expected_sha256='a'*64,**kwargs)


@pytest.mark.parametrize('change',['bytes','acl','replacement'])
def test_callback_resamples_system_shell_generation_and_acl(rig,monkeypatch,change):
    from codex_watchdog import agy_observation
    original=agy_observation.statusline_metadata
    def changed(*args):
        result=original(*args)
        shell=Path(rig.processes[124].image)
        if change=='bytes':shell.write_bytes(b'changed shell')
        elif change=='acl':monkeypatch.setattr(module,'windows_os_tool_path',lambda _:False)
        else:
            other=shell.with_suffix('.new');other.write_bytes(shell.read_bytes());other.replace(shell)
        return result
    monkeypatch.setattr(agy_observation,'statusline_metadata',changed)
    with pytest.raises(AgentUnavailable):rig.callback()
