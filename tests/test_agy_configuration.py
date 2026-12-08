import json
import pytest
from codex_watchdog.agy_native import customization_snapshot
from codex_watchdog.agent_dispatch import AgentUnavailable


def test_legacy_customization_digest_is_advisory_at_native_preflight(tmp_path,monkeypatch):
    from codex_watchdog import agy_native
    vendor=tmp_path/'vendor';vendor.mkdir();exe=vendor/'agy.exe';exe.write_bytes(b'fixture')
    cwd=tmp_path/'work';cwd.mkdir()
    monkeypatch.setattr(agy_native,'executable_hash',lambda path:'a'*64)
    monkeypatch.setattr(agy_native,'private_path',lambda path:True)
    monkeypatch.setattr(agy_native,'customization_snapshot',
        lambda **kw:pytest.fail('ordinary customization content must not be an execution check'))
    native=agy_native.AgyNative(exe,'a'*64,'b'*64,cwd)
    # This test isolates the legacy digest check. CI may place tmp_path under
    # its checkout; the independent inline cwd fence is outside this assertion.
    monkeypatch.setattr(native,'context_preflight',lambda:None)
    native.preflight()


def test_v1_pin_stays_byte_exact_while_v2_ignores_only_workspace_trust(tmp_path):
    path=tmp_path/'.gemini/antigravity-cli/settings.json';path.parent.mkdir(parents=True)
    original=dict(toolPermission='strict',permissions=dict(deny=['command(*)']),useG1Credits=False)
    path.write_text(json.dumps(original),encoding='utf8')
    old=customization_snapshot(tmp_path,version=1);new=customization_snapshot(tmp_path,version=2)
    path.write_text(json.dumps(dict(original,trustedWorkspaces=[str(tmp_path/'project')]),indent=2),encoding='utf8')
    assert customization_snapshot(tmp_path,version=1)!=old
    assert customization_snapshot(tmp_path,version=2)==new


@pytest.mark.parametrize('key,value',[('toolPermission','auto'),('useG1Credits',True),
    ('model','auto'),('unknown_new_permission',True),('permissions',dict(allow=['command(*)']))])
def test_v2_permission_model_billing_and_unknown_changes_remain_fenced(tmp_path,key,value):
    path=tmp_path/'.gemini/antigravity-cli/settings.json';path.parent.mkdir(parents=True)
    path.write_text('{"toolPermission":"strict"}',encoding='utf8')
    before=customization_snapshot(tmp_path,version=2)
    path.write_text(json.dumps(dict(toolPermission='strict',**{key:value})) if key!='toolPermission'
                    else json.dumps({key:value}),encoding='utf8')
    assert customization_snapshot(tmp_path,version=2)!=before


def test_unknown_snapshot_format_and_malformed_trust_refuse(tmp_path):
    with pytest.raises(AgentUnavailable):customization_snapshot(tmp_path,version=4)
    path=tmp_path/'.gemini/antigravity-cli/settings.json';path.parent.mkdir(parents=True)
    path.write_text('{"trustedWorkspaces":"*"}',encoding='utf8')
    with pytest.raises(AgentUnavailable):customization_snapshot(tmp_path,version=2)


def test_v3_separates_only_native_model_preference_from_security_state(tmp_path):
    path=tmp_path/'.gemini/antigravity-cli/settings.json';path.parent.mkdir(parents=True)
    original=dict(model='Gemini 4 Neon (High)',toolPermission='strict',useG1Credits=False,
        modelProvider='',unknown_choice='retained')
    path.write_text(json.dumps(original),encoding='utf8')
    v2=customization_snapshot(tmp_path,version=2);v3=customization_snapshot(tmp_path,version=3)
    assert v2!=v3
    path.write_text(json.dumps(dict(original,model='Gemini 4 Carbon (Low)')),encoding='utf8')
    before=path.read_bytes()
    assert customization_snapshot(tmp_path,version=2)!=v2
    assert customization_snapshot(tmp_path,version=3)==v3
    assert path.read_bytes()==before  # No migration or reconfiguration side effect.


@pytest.mark.parametrize('key,value',[('toolPermission','auto'),('useG1Credits',True),
    ('modelProvider','other-provider'),('agentMode','auto'),('enableTerminalSandbox',False),
    ('allowNonWorkspaceAccess',True),('disableSlashCommands',False),
    ('unknown_new_permission',True),('permissions',dict(allow=['command(*)']))])
def test_v3_keeps_security_provider_billing_and_unknown_fields_pinned(tmp_path,key,value):
    path=tmp_path/'.gemini/antigravity-cli/settings.json';path.parent.mkdir(parents=True)
    original=dict(model='Gemini 4 Neon (High)',toolPermission='strict',useG1Credits=False)
    path.write_text(json.dumps(original),encoding='utf8')
    before=customization_snapshot(tmp_path,version=3)
    changed=dict(original);changed[key]=value
    path.write_text(json.dumps(changed),encoding='utf8')
    assert customization_snapshot(tmp_path,version=3)!=before


@pytest.mark.parametrize('value',[None,{},[],17,'bad\nmodel','x'*161])
def test_v3_does_not_hide_malformed_model_preferences(tmp_path,value):
    path=tmp_path/'.gemini/antigravity-cli/settings.json';path.parent.mkdir(parents=True)
    path.write_text(json.dumps(dict(model=value)),encoding='utf8')
    with pytest.raises(AgentUnavailable,match='model_preference_invalid'):
        customization_snapshot(tmp_path,version=3)


def test_v3_native_calls_require_explicit_attempt_model_before_any_preflight(tmp_path,monkeypatch):
    from codex_watchdog.agy_native import AgyNative
    native=AgyNative(tmp_path/'unused','unused','unused',tmp_path,configuration_version=3)
    monkeypatch.setattr(native,'preflight',lambda:pytest.fail('v3 default reached native preflight'))
    with pytest.raises(AgentUnavailable,match='exact_attempt_model_required'):
        native.run('fixture',before_feed=lambda _:None)


@pytest.mark.parametrize('version',[3,4,None,True])
def test_missing_attempt_model_cannot_fall_back_after_unknown_version_mutation(tmp_path,monkeypatch,version):
    from codex_watchdog.agy_native import AgyNative
    native=AgyNative(tmp_path/'unused','unused','unused',tmp_path)
    native.configuration_version=version
    monkeypatch.setattr(native,'preflight',lambda:pytest.fail('invalid version reached preflight'))
    with pytest.raises(AgentUnavailable,match='exact_attempt_model_required'):
        native.run('fixture',before_feed=lambda _:None)


def test_same_name_customization_edits_change_v3_but_retain_legacy_v1_v2_pins(tmp_path):
    root=tmp_path/'.gemini/config/skills';root.mkdir(parents=True)
    nested=root/'existing-skill';nested.mkdir();file=nested/'SKILL.md';file.write_bytes(b'original')
    before={version:customization_snapshot(tmp_path,version=version) for version in (1,2,3)}
    file.write_bytes(b'changed!')
    assert customization_snapshot(tmp_path,version=1)==before[1]
    assert customization_snapshot(tmp_path,version=2)==before[2]
    assert customization_snapshot(tmp_path,version=3)!=before[3]


@pytest.mark.parametrize('name',['.gemini/GEMINI.md','.gemini/config/plugins'])
def test_dangling_customization_links_are_never_treated_as_absent(tmp_path,name):
    from codex_watchdog.antigravity_windows import CallbackRefused
    path=tmp_path/name;path.parent.mkdir(parents=True)
    try:path.symlink_to(tmp_path/'absent')
    except OSError:pytest.skip('OS does not permit creating a test symlink')
    for version in (1,2,3):
        with pytest.raises(CallbackRefused):customization_snapshot(tmp_path,version=version)


@pytest.mark.parametrize('fault',['depth','entries','total_nodes','file_bytes','total_bytes'])
def test_security_tree_work_is_bounded(tmp_path,fault):
    root=tmp_path/'.gemini/config/plugins';root.mkdir(parents=True)
    if fault=='depth':
        for _ in range(9):root=root/'nested';root.mkdir()
    elif fault=='entries':
        for i in range(65):(root/str(i)).write_bytes(b'')
    elif fault=='total_nodes':
        for i in range(9):
            directory=root/str(i);directory.mkdir()
            for j in range(60):(directory/str(j)).write_bytes(b'')
    elif fault=='file_bytes':(root/'large').write_bytes(b'x'*262145)
    else:
        for i in range(33):(root/str(i)).write_bytes(b'x'*262144)
    with pytest.raises(AgentUnavailable,match='customization_'):customization_snapshot(tmp_path,version=3)


def test_fixed_file_read_refuses_growth_between_stat_and_open(tmp_path,monkeypatch):
    from codex_watchdog import agy_native as module
    path=tmp_path/'.gemini/GEMINI.md';path.parent.mkdir();path.write_bytes(b'old')
    actual=module.os.open
    def changed(file,flags):
        path.write_bytes(b'changed after stat')
        return actual(file,flags)
    monkeypatch.setattr(module.os,'open',changed)
    with pytest.raises(AgentUnavailable,match='customization_changed'):
        customization_snapshot(tmp_path,version=3)


def test_fixed_file_read_is_capped_and_checks_open_file_after_read(tmp_path,monkeypatch):
    from codex_watchdog import agy_native as module
    path=tmp_path/'.gemini/GEMINI.md';path.parent.mkdir();path.write_bytes(b'old')
    original=module.os.fdopen;reads=[]
    class ChangedStream:
        def __init__(self,stream):self.stream=stream
        def __enter__(self):return self
        def __exit__(self,*args):self.stream.close()
        def fileno(self):return self.stream.fileno()
        def read(self,limit):
            reads.append(limit);raw=self.stream.read(limit)
            with path.open('ab') as writer:writer.write(b'grew')
            return raw
    monkeypatch.setattr(module.os,'fdopen',lambda fd,mode:ChangedStream(original(fd,mode)))
    with pytest.raises(AgentUnavailable,match='customization_changed'):
        customization_snapshot(tmp_path,version=3)
    assert reads==[262145]
