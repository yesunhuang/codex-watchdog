"""Consent/activation/custody transitions use real files and indexed local state.

Native/provider responses are explicit fixtures; native E2E is a separate gate.
"""
import copy
import json
from pathlib import Path
from types import SimpleNamespace
import uuid

import pytest

from test_agy_headless import backend
from test_agy_workspace import grant
from codex_watchdog import agy_workspace_authority as authority,agy_automanage as auto
from codex_watchdog import agy_coding_grant,agy_headless,agy_enrollment,agy_discovery_index,agy_local_route
from codex_watchdog.agent_dispatch import AgentUnavailable
from codex_watchdog.agy_native import sha,MODEL
from codex_watchdog.storage import InstructionStore


@pytest.fixture
def enabled(backend,grant,tmp_path,monkeypatch):
    monkeypatch.setattr(authority,'private_path',lambda path:True)
    monkeypatch.setattr(auto,'private_path',lambda path:True)
    monkeypatch.setattr(agy_enrollment,'private_path',lambda path:True)
    monkeypatch.setattr(agy_enrollment,'owner_identity',agy_headless.owner_identity)
    monkeypatch.setattr(authority,'owner_identity',agy_headless.owner_identity)
    monkeypatch.setattr(authority,'read_json',lambda path,limit:json.loads(Path(path).read_text('utf8')))
    monkeypatch.setattr(auto,'read_json',lambda path,limit:json.loads(Path(path).read_text('utf8')))
    grant['policy_version']=2
    backend.binding.update(schema_version=2,configuration_snapshot_version=2,workspace_grant=grant,
        tool_tier=grant['tier'],cli_version='1.5.22',coding_acceptance_sha256='a'*64)
    from codex_watchdog.agy_workspace import policy
    from codex_watchdog.agy_queue import encoded
    backend.binding['policy_sha256']=sha(encoded(policy(grant)).encode())
    InstructionStore._atomic_json(backend.binding_path,backend.binding)
    monkeypatch.setattr(agy_coding_grant,'accepted',lambda backend:dict(positive=dict(sandbox_test=dict(appcontainer=True))))
    provider=dict(team_id='T12345678',bot_user_id='U12345679',scope='C12345678',channel='C99999999',human_ids=['U12345678'])
    monkeypatch.setattr(agy_local_route,'provider_context',lambda runtime,channel:provider)
    monkeypatch.setattr(agy_discovery_index,'watermark',lambda database:['',0])
    fresh=copy.deepcopy(grant);fresh['instruction_reference']='new explicit workspace consent'
    control=tmp_path/'auto-control'
    result=authority.enable(control,backend,fresh,provider['channel'],fresh['instruction_reference'])
    assert result['future_sessions_require_fresh_identity_handshake'] is True
    return control,authority.consent(control),backend


def test_workspace_consent_is_new_authority_not_session_grants_or_provider_effects(enabled):
    control,value,qualified=enabled
    assert value['grant']['instruction_reference']!=qualified.binding['workspace_grant']['instruction_reference']
    assert value['qualification']['qualified_conversation_id']==qualified.target.thread_id
    assert not (control/'targets').exists()
    assert sorted(path.name for path in control.iterdir())==['agent-runtime.json','consent.json','enabled.json']
    assert qualified.queue.summary()=={}
    from codex_watchdog.agent_runtime import require_runtime_kind
    with pytest.raises(AgentUnavailable,match='runtime_owned_by_another_agent_kind'):require_runtime_kind(control,'codex')


def test_workspace_handshake_text_parser_proves_actual_request_review_without_relaxing_coding(tmp_path):
    from test_agy_native import stream
    from codex_watchdog.agy_native import parse_capture
    cid=str(uuid.uuid4());rows=stream(cid)
    rows[0]['init'].update(cwd=str(tmp_path),permission_mode='request-review')
    data=('\n'.join(json.dumps(row) for row in rows)+'\n').encode()
    assert parse_capture(data,b'',0,expected_session=cid,cwd=tmp_path)['outcome']=='uncertain'
    parser=lambda value,stderr=b'':auto.WorkspaceIdentityNative.parse_result(SimpleNamespace(cwd=tmp_path),value,stderr,0,cid)
    result=parser(data)
    assert result['outcome']=='completed' and result['permission_mode']=='request-review' and result['coding_tools']==[]
    assert parser(data,b'unrelated diagnostic')['outcome']=='uncertain'
    rows[2]['step_update'].update(step_type='tool',tool_info=dict(name='read_file'))
    assert parser(('\n'.join(json.dumps(row) for row in rows)+'\n').encode())['outcome']=='uncertain'


def test_repeated_explicit_enable_reuses_state_and_disable_can_be_explicitly_reenabled(enabled):
    control,value,qualified=enabled;original=(control/'consent.json').read_bytes()
    for disabled in (False,True):
        if disabled:authority.disable(control)
        result=authority.enable(control,qualified,value['grant'],value['provider']['channel'],value['instruction_reference'])
        assert result['status']=='workspace_auto_enabled_existing_consent'
        assert authority.consent(control)==value and (control/'consent.json').read_bytes()==original


def test_opt_out_preserves_consent_and_state_and_blocks_activation(enabled):
    control,value,qualified=enabled;before=(control/'consent.json').read_bytes()
    assert authority.disable(control)['status']=='workspace_auto_disabled'
    assert authority.disable(control)['status']=='already_disabled'
    assert (control/'consent.json').read_bytes()==before
    assert (control/'enabled.before-disable.json').exists()
    with pytest.raises(AgentUnavailable,match='auto_disabled'):authority.consent(control)
    assert authority.consent(control,enabled=False)==value


@pytest.mark.parametrize('fault',['owner','moved_root','different_grant_reference'])
def test_foreign_or_moved_authority_fails_closed(enabled,fault):
    control,value,qualified=enabled
    if fault=='owner':value['owner']={}
    elif fault=='moved_root':value['root']['inode']+=1
    else:value['grant']['instruction_reference']='unauthorized'
    InstructionStore._atomic_json(control/'consent.json',value)
    with pytest.raises(AgentUnavailable):authority.consent(control)


def new_target(enabled,monkeypatch,cid=None):
    control,value,qualified=enabled;cid=cid or str(uuid.uuid4())
    root=Path(value['root']['path']);holder=dict(pid=12345,birth='owned',image=value['executable'])
    child=SimpleNamespace(configuration_version=2,cwd=root,preflight=lambda:None,
        executable=Path(value['executable']),executable_sha256=value['executable_sha256'],
        configuration_sha256=value['configuration_sha256'],session_policy=lambda:__import__('codex_watchdog.agy_workspace',fromlist=['policy']).policy(value['grant']))
    vendor=lambda *args,**kwargs:dict(idle=True,step_count=10,last_user_step_index=4)
    monkeypatch.setattr(agy_enrollment,'vendor_session',vendor)
    monkeypatch.setattr(agy_enrollment,'interactive_owner',lambda *args:holder)
    (control/'targets').mkdir(exist_ok=True)
    runtime=control/'targets'/cid
    binding=agy_enrollment.enroll_existing(runtime,root,child,cid,version='1.5.22',expected_native=holder,grant=value['grant'])
    item=dict(runtime=str(runtime),discovered_native_process=holder,route_request_id=str(uuid.uuid4()))
    return cid,item,child


def test_fresh_activation_is_distinct_and_keeps_qualification_truthful(enabled,monkeypatch):
    control,value,qualified=enabled;cid,item,child=new_target(enabled,monkeypatch)
    from codex_watchdog import agy_presence
    monkeypatch.setattr(agy_presence,'busy',lambda cid:False)
    monkeypatch.setattr(auto,'vendor_session',lambda *args:dict(idle=True,step_count=10))
    monkeypatch.setattr(auto,'process_identity',lambda pid:(_ for _ in ()).throw(AgentUnavailable('headless_process_unavailable')))
    monkeypatch.setattr(auto,'native',lambda value,**kwargs:child)
    def run(prompt,*,session,before_feed,capture_sink):
        assert session==cid
        before_feed(dict(pid=34567,birth='new-child'))
        capture_sink(dict(fixture=True))
        return dict(outcome='completed',response=prompt.split()[-1],coding_tools=[],model=MODEL,
            native_user_step_index=10,native_response_step_index=11,stdout_sha256='b'*64,stderr_sha256='c'*64)
    child.run=run
    assert auto.activate(control,value,cid,item)['status']=='ready'
    managed=agy_headless.HeadlessBackend(Path(item['runtime']))
    result=authority.require(managed)
    assert result['qualification_conversation']==qualified.target.thread_id!=cid
    assert result['per_session_identity_proved'] and result['repeated_per_session_code_tests'] is False
    assert 'coding_acceptance_sha256' not in managed.binding
    with pytest.raises(FileExistsError):auto.activate(control,value,cid,item)
    authority.disable(control)
    with pytest.raises(AgentUnavailable,match='auto_disabled'):authority.require(managed)


def test_active_native_holder_defers_before_any_handshake_claim(enabled,monkeypatch):
    control,value,qualified=enabled;cid,item,child=new_target(enabled,monkeypatch)
    from codex_watchdog import agy_presence
    monkeypatch.setattr(agy_presence,'busy',lambda cid:True)
    monkeypatch.setattr(auto,'native',lambda value,**kwargs:child)
    assert auto.activate(control,value,cid,item)==dict(status='waiting')
    assert not (Path(item['runtime'])/'agy-headless/workspace-activation.claim.json').exists()


def test_failed_or_crash_left_claim_never_runs_native_again(enabled,monkeypatch):
    control,value,qualified=enabled;cid,item,child=new_target(enabled,monkeypatch)
    from codex_watchdog import agy_presence
    monkeypatch.setattr(agy_presence,'busy',lambda cid:False)
    monkeypatch.setattr(auto,'native',lambda value,**kwargs:child)
    monkeypatch.setattr(auto,'vendor_session',lambda *args:dict(idle=True,step_count=10))
    monkeypatch.setattr(auto,'process_identity',lambda pid:(_ for _ in ()).throw(AgentUnavailable('headless_process_unavailable')))
    claim=Path(item['runtime'])/'agy-headless/workspace-activation.claim.json';claim.write_text('uncertain retained claim')
    child.run=lambda *a,**k:pytest.fail('must not replay a claim')
    observer=auto.WorkspaceObserver(control);observer._activate(value,cid,item)
    with auto.database(control) as db:state,payload=db.execute('SELECT state,payload FROM sessions WHERE cid=?',(cid,)).fetchone()
    assert state=='activation_uncertain' and claim.read_text()=='uncertain retained claim'


def test_history_independent_pending_query_and_malformed_parent_do_not_starve_healthy(enabled,monkeypatch):
    control,value,qualified=enabled
    with auto.database(control) as db,db:
        db.executemany('INSERT INTO sessions VALUES(?,?,?,?)',((str(uuid.uuid4()),'activation_uncertain',0,'{}') for _ in range(10000)))
        db.execute('INSERT INTO sessions VALUES(?,?,?,?)',(str(uuid.uuid4()),'ready',0,'malformed JSON'))
        plan=db.execute('EXPLAIN QUERY PLAN SELECT cid,payload FROM sessions WHERE state=? ORDER BY touched,cid LIMIT 4',('waiting',)).fetchall()
    assert 'USING INDEX sessions_state' in plan[0][-1]
    monkeypatch.setattr(auto,'observe',lambda *args:[])
    observer=auto.WorkspaceObserver(control)
    assert observer.tick()['outcomes'][0]['status']=='malformed_state_preserved'
    with auto.database(control) as db:assert db.execute("SELECT count(*) FROM sessions WHERE state='activation_uncertain'").fetchone()[0]==10000


def test_observation_keeps_multiple_exact_targets_and_skips_foreign_idle_and_duplicate_rows(enabled,monkeypatch):
    control,value,qualified=enabled;root=Path(value['root']['path']);(control/'targets').mkdir()
    foreign,unowned,first,second=[str(uuid.uuid4()) for _ in range(4)]
    child=SimpleNamespace(configuration_version=2,cwd=root,preflight=lambda:None,
        executable=Path(value['executable']),executable_sha256=value['executable_sha256'],
        configuration_sha256=value['configuration_sha256'],session_policy=lambda:__import__('codex_watchdog.agy_workspace',fromlist=['policy']).policy(value['grant']))
    holder=dict(pid=12345,birth='fixture-native',image=value['executable'])
    monkeypatch.setattr(auto,'native',lambda value:child)
    monkeypatch.setattr(auto,'current_native_owner',lambda cid,child:None if cid==unowned else holder)
    def vendor(cid,*args,**kwargs):
        if cid==foreign:raise AgentUnavailable('headless_vendor_workspace_mismatch')
        return dict(idle=True,step_count=10,last_user_step_index=4)
    monkeypatch.setattr(auto,'vendor_session',vendor)
    monkeypatch.setattr(agy_enrollment,'vendor_session',vendor)
    monkeypatch.setattr(agy_enrollment,'interactive_owner',lambda *args:holder)
    monkeypatch.setattr(agy_discovery_index,'watermark',lambda database:['time',5])
    monkeypatch.setattr(agy_discovery_index,'page',lambda *args:[dict(cursor=['time',n],conversation_id=cid)
        for n,cid in enumerate([foreign,unowned,first,first,second],1)])
    outcomes=auto.observe(control,value)
    assert len([row for row in outcomes if row['status']=='enrolled_waiting_for_native_exit'])==2
    with auto.database(control) as db:rows=db.execute('SELECT cid,state,payload FROM sessions').fetchall()
    assert {row[0] for row in rows}=={first,second} and all(row[1]=='waiting' for row in rows)
    targets=[json.loads(row[2])['target'] for row in rows]
    assert len({row['owner_generation'] for row in targets})==2
    before=[(Path(json.loads(row[2])['runtime'])/'agy-headless/binding.json').read_bytes() for row in rows]
    auto.observe(control,value)
    assert before==[(Path(json.loads(row[2])['runtime'])/'agy-headless/binding.json').read_bytes() for row in rows]
    assert not list(control.glob('targets/*/agy-headless/workspace-activation.claim.json'))
