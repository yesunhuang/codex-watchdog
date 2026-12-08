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
    canonical_interpreter=str(Path(sys.executable).resolve(strict=True))
    monkeypatch.setattr(module.sys,'executable',canonical_interpreter)
    processes={123:SimpleNamespace(pid=123,birth=100,image=str(executable),alive=True,same_user=True),
        124:SimpleNamespace(pid=124,birth=200,image=str(command),alive=True,same_user=True),
        125:SimpleNamespace(pid=125,birth=300,image=canonical_interpreter,alive=True,same_user=True)}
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


@pytest.mark.parametrize('fault',['holder','cursor','root','resource','process'])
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


@pytest.mark.parametrize('change',['acl','replacement'])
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


def _attach_frozen_wrapper(rig,monkeypatch):
    # native123 -> protected cmd124 -> own onefile bootloader126 -> worker125.
    rig.entries[-1].parent_pid=126
    rig.entries.append(SimpleNamespace(pid=126,parent_pid=124))
    rig.processes[126]=deepcopy(rig.processes[125])
    rig.processes[126].pid=126;rig.processes[126].birth=250
    monkeypatch.setattr(sys,'frozen',True,raising=False)
    monkeypatch.setattr(module.os,'getpid',lambda:125)


def test_exact_own_frozen_onefile_bootloader_authenticates_without_execution_authority(rig,monkeypatch):
    baseline=rig.callback()
    assert baseline['callback_origin_authenticated'] is True
    assert baseline['callback_frozen_bootloader_verified'] is False
    _attach_frozen_wrapper(rig,monkeypatch)
    value=rig.callback()
    assert value['callback_origin_authenticated'] is True
    assert value['callback_frozen_bootloader_verified'] is True
    assert value['effective_policy_authenticated'] is False
    assert value['execution_authorized'] is False
    assert value['model']==dict(id='Gemini 4 Carbon (Low)',effort='low')


@pytest.mark.parametrize('fault',['nonfrozen_false','nonfrozen_truthy','noncurrent_pid',
    'foreign_wrapper','dead_wrapper','different_wrapper_image','wrapper_birth_after_child',
    'wrapper_birth_before_shell','double_wrapper','missing_wrapper_parent','wrong_pipe_peer'])
def test_frozen_wrapper_rejects_nonfrozen_noncurrent_foreign_double_and_pipe_faults(rig,monkeypatch,fault):
    _attach_frozen_wrapper(rig,monkeypatch)
    kwargs={}
    if fault=='nonfrozen_false':monkeypatch.setattr(sys,'frozen',False,raising=False)
    elif fault=='nonfrozen_truthy':monkeypatch.setattr(sys,'frozen',1,raising=False)
    elif fault=='noncurrent_pid':monkeypatch.setattr(module.os,'getpid',lambda:999)
    elif fault=='foreign_wrapper':rig.processes[126].same_user=False
    elif fault=='dead_wrapper':rig.processes[126].alive=False
    elif fault=='different_wrapper_image':rig.processes[126].image=str(rig.executable)
    elif fault=='wrapper_birth_after_child':rig.processes[126].birth=350
    elif fault=='wrapper_birth_before_shell':rig.processes[126].birth=150
    elif fault=='double_wrapper':
        rig.entries[-1].parent_pid=127
        rig.entries.append(SimpleNamespace(pid=127,parent_pid=124))
        rig.processes[127]=deepcopy(rig.processes[126])
        rig.processes[127].pid=127;rig.processes[127].birth=225
    elif fault=='missing_wrapper_parent':rig.entries[-1].parent_pid=9999
    else:
        original=module.authenticate_callback
        def wrong_peer(*args,**kw):
            kw['input_peer']=lambda:126
            return original(*args,**kw)
        monkeypatch.setattr(module,'authenticate_callback',wrong_peer)
    with pytest.raises(AgentUnavailable):rig.callback()


@pytest.mark.parametrize('change',['wrapper_birth','wrapper_image','wrapper_missing',
    'wrapper_parent','child_parent'])
def test_frozen_wrapper_resamples_wrapper_identity_and_edges_after_metadata(rig,monkeypatch,change):
    from codex_watchdog import agy_observation
    _attach_frozen_wrapper(rig,monkeypatch)
    original=agy_observation.statusline_metadata
    def mutated(*args):
        result=original(*args)
        if change=='wrapper_birth':rig.processes[126].birth=260
        elif change=='wrapper_image':rig.processes[126].image=str(rig.executable)
        elif change=='wrapper_missing':rig.processes.pop(126)
        elif change=='wrapper_parent':rig.entries[-1].parent_pid=123
        else:rig.entries[2].parent_pid=124
        return result
    monkeypatch.setattr(agy_observation,'statusline_metadata',mutated)
    with pytest.raises(AgentUnavailable):rig.callback()


def test_synthetic_windows_fixture_canonical_interpreter_preserves_strict_guard(rig,monkeypatch):
    canonical=Path(module.sys.executable)
    assert canonical.is_absolute() and canonical.resolve(strict=True)==canonical and not canonical.is_symlink()
    assert rig.processes[125].image==str(canonical)
    assert rig.callback()['callback_origin_authenticated'] is True
    # Production safe_path(sys.executable) remains strict against non-canonical aliases.
    non_canonical=str(canonical.parent/'..'/canonical.parent.name/canonical.name)
    monkeypatch.setattr(module.sys,'executable',non_canonical)
    with pytest.raises(AgentUnavailable,match='callback_inspection_unavailable'):
        rig.callback()


def test_synthetic_posix_symlinked_venv_shape_refused_by_strict_guard_until_canonical(rig,monkeypatch,tmp_path):
    canonical=Path(module.sys.executable).resolve(strict=True)
    alias=tmp_path/'venv-python'
    try:
        alias.symlink_to(canonical)
    except (OSError,NotImplementedError):
        pytest.skip('OS/sandbox does not permit symlink creation')
    assert alias.is_symlink()
    # Exact Spark A670 POSIX venv shape: symlinked sys.executable vs resolved process image.
    monkeypatch.setattr(module.sys,'executable',str(alias))
    with pytest.raises(AgentUnavailable,match='callback_inspection_unavailable'):
        rig.callback()
    # Restoring the single canonical interpreter in the fixture passes without weakening production guards.
    monkeypatch.setattr(module.sys,'executable',str(canonical))
    assert rig.callback()['callback_origin_authenticated'] is True


def test_old_executable_hash_and_content_update_do_not_replace_session_identity(rig,monkeypatch):
    first = rig.owner()
    rig.executable.write_bytes(b'new vendor software build')
    value = module.current_owner(CID,rig.workspace,rig.executable,
        expected_sha256='stale historical digest',reader=rig.reader)
    assert value['process'] == first['process']
    assert value['conversation_id'] == CID
    assert 'executable_sha256' not in value
    rig.processes[123].birth += 1
    with pytest.raises(AgentUnavailable,match='native_generation_mismatch'):
        rig.owner()
