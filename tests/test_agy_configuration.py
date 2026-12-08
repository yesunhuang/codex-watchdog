"""Legacy content pins are inert; native settings remain with Gemini."""
import json
import pytest
from codex_watchdog import agy_native
from codex_watchdog.agent_dispatch import AgentUnavailable


@pytest.mark.parametrize('version',[1,2,3,4,None,True])
def test_customization_compatibility_does_not_read_or_hash_native_settings(tmp_path,monkeypatch,version):
    path=tmp_path/'.gemini/antigravity-cli/settings.json';path.parent.mkdir(parents=True)
    path.write_text('{"toolPermission":"request-review"}',encoding='utf-8')
    assert agy_native.customization_snapshot(tmp_path,version=version) is None
    path.write_text('{"toolPermission":"always-proceed","native_new_setting":true}',encoding='utf-8')
    before=path.read_bytes()
    assert agy_native.customization_snapshot(tmp_path,version=version) is None
    assert path.read_bytes()==before


def test_stale_executable_and_config_hashes_do_not_veto_native_preflight(tmp_path,monkeypatch):
    exe=tmp_path/'agy.exe';exe.write_bytes(b'new native executable')
    monkeypatch.setattr(agy_native,'private_path',lambda path:True)
    monkeypatch.setattr(agy_native,'executable_hash',lambda *a,**kw:pytest.fail('content attestation'))
    monkeypatch.setattr(agy_native,'customization_snapshot',lambda *a,**kw:pytest.fail('settings attestation'))
    native=agy_native.AgyNative(exe,'old executable digest','old config digest',tmp_path)
    monkeypatch.setattr(native,'context_preflight',lambda:None)
    native.preflight()
    assert native.session_policy() is None and native.extra_cli_args()==[]


def test_native_resume_uses_current_model_and_permissions_without_settings_overlay(tmp_path,monkeypatch):
    import uuid
    from test_agy_external_output import _install_fake_popen,_stream_payload
    cid=str(uuid.uuid4());native=agy_native.AgyNative(tmp_path/'unused',None,None,tmp_path,configuration_version=3)
    monkeypatch.setattr(native,'preflight',lambda:None)
    monkeypatch.setattr(native,'check_session',lambda sid:None)
    monkeypatch.setattr(agy_native,'process_identity',lambda pid:{'pid':pid,'birth':'current-native'})
    from codex_watchdog import agy_presence
    monkeypatch.setattr(agy_presence,'busy',lambda sid:False)
    calls=[]
    def invoke(argv,options):
        calls.append(argv)
        assert argv[argv.index('--conversation')+1]==cid
        assert not {'--model','--settings','--sandbox','--mode'}.intersection(argv)
        return _stream_payload(cid,tmp_path,'gemini-4-carbon-high','Native original session result',
            permission_mode='always-proceed'),b'',0
    _install_fake_popen(monkeypatch,invoke)
    result=native.run('Current task',session=cid,before_feed=lambda _:None,expected_model=None)
    assert result['outcome']=='completed' and result['conversation_id']==cid
    assert result['model']=='gemini-4-carbon-high' and len(calls)==1
