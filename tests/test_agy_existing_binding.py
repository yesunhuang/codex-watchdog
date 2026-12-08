"""Synthetic first-binding checks; no host/native/provider acceptance is implied."""
import json
from pathlib import Path
import subprocess
from types import SimpleNamespace
import uuid

import pytest

from codex_watchdog import agy_existing_binding as first, agy_existing_native as existing
from codex_watchdog import agy_automanage as auto, agy_catalog as catalog, agy_commands, agy_headless, agy_native
from codex_watchdog import agy_workspace_authority as authority
from codex_watchdog.agent_dispatch import AgentUnavailable
from codex_watchdog.cli import main
from codex_watchdog.session_routes import SessionRoutes
from codex_watchdog.slack_poll import SlackPollingThreadStore
from test_agy_existing_native import canonical_env, qualified_env
from test_agy_join_native import peer_bundle, override_bundle, stream
from test_agy_canonical_text_lifecycle import RealSlackSendNotifier
from test_agy_external_output import _install_fake_popen
from test_agy_observation import add


@pytest.fixture
def adoption(qualified_env, monkeypatch):
    env = qualified_env
    monkeypatch.setattr(first, 'private_path', lambda p: True)
    monkeypatch.setattr(first, 'busy', lambda cid: False)
    cid = str(uuid.uuid4())
    add(env.db_path, env.workspace, cid=cid, count=3, time='2026-12-06T00:00:05Z')
    bundle = peer_bundle(env, cid)
    args = dict(conversation=cid, model='gemini-4-carbon-high', effort='high', executable=env.exe,
        qualification_file=bundle.qual_path, qualification_sha256=bundle.qual_sha,
        application_file=bundle.app_path, application_sha256=bundle.app_sha, channel='C0PRIVATE01',
        authorization_reference='owner-first-existing-native', request_id=str(uuid.uuid4()),
        vendor_database=env.db_path, provider_api=env.slack_api, cli_version='1.5.24')
    return SimpleNamespace(env=env, cid=cid, bundle=bundle, args=args)


def bind(item):
    return first.bind_existing_native(item.env.control, item.env.workspace, **item.args)


def activate_and_route(item, monkeypatch):
    existing.activate_existing_native_control(item.env.control)
    monkeypatch.setattr(auto.WorkspaceObserver, '_worker', lambda *args: None)
    observer = auto.WorkspaceObserver(item.env.control)
    observer.tick()
    for worker in observer.workers.values():worker['thread'].join(timeout=1)
    backend = agy_headless.HeadlessBackend(item.env.control/'targets'/item.cid)
    backend.native.vendor_database = item.env.db_path
    assert SessionRoutes(SlackPollingThreadStore(backend.runtime), scope='C0DEFAULT00').destination(backend.target)=='C0PRIVATE01'
    return backend


def test_first_binding_keeps_original_peer_policy_without_native_bootstrap(adoption, monkeypatch):
    item=adoption; env=item.env
    monkeypatch.setattr(agy_native.AgyNative, 'run', lambda *a, **kw:pytest.fail('first bind must not call native'))
    vendor_before=env.db_path.read_bytes();science=(env.workspace/'data.txt').read_bytes()
    assert not env.control.exists()
    result=bind(item);backend=agy_headless.HeadlessBackend(Path(result['runtime']))
    assert result['native_call_sent'] is False and result['JOIN_FULL_GIT_WAKE_PASS'] is False
    assert result['status']=='existing_native_bound_paused' and result['model']=='gemini-4-carbon-high'
    assert backend.target.thread_id==item.cid and backend.binding['schema_version']==4
    assert backend.binding['native_policy']['native_settings_owned'] is True and backend.binding['text_only_consented'] is False
    assert backend.native.session_policy() is None and backend.native.extra_cli_args()==[]
    assert backend.queue.summary()=={} and not (backend.directory/'owner.json').exists()
    assert authority.consent(env.control,enabled=False)['mode']=='existing-native'
    assert json.loads((env.control/'enabled.json').read_text())['enabled'] is False
    assert len(catalog.list_sessions()['sessions'])==1
    assert not env.slack_api.posted and env.db_path.read_bytes()==vendor_before
    assert (env.workspace/'data.txt').read_bytes()==science
    assert first.verify_first_binding(env.control,authority.consent(env.control,enabled=False))['request_id']==item.args['request_id']


def test_first_binding_accepts_changed_large_skill_context_without_new_receipt(adoption):
    env=adoption.env
    (env.workspace/'AGENTS.md').write_text('New ordinary project assignment.')
    skills=env.workspace/'.agents/skills';skills.mkdir(parents=True,exist_ok=True)
    for n in range(257):(skills/('note-'+str(n)+'.md')).write_text('ordinary context')
    result=bind(adoption)
    backend=agy_headless.HeadlessBackend(Path(result['runtime']))
    backend.native.preflight()
    assert backend.target.thread_id==adoption.cid
    assert backend.binding['native_policy']['native_settings_owned'] is True
    assert backend.queue.summary()=={} and not env.slack_api.posted


def test_first_binding_activation_routes_without_hello_or_fictitious_result(adoption,monkeypatch):
    bind(adoption);backend=activate_and_route(adoption,monkeypatch)
    authority.require(backend)
    notifier=SimpleNamespace(notify=lambda *a:pytest.fail('no native completion yet'))
    assert agy_commands._lifecycle(backend,notifier)==dict(status='awaiting_first_native_completion',notifications=())
    assert backend.queue.summary()=={} and not adoption.env.slack_api.posted
    observer=auto.WorkspaceObserver(adoption.env.control)
    assert observer.tick()['status']=='observed'


def test_first_binding_malformed_completed_row_does_not_create_reply_invitation(adoption,monkeypatch):
    bind(adoption);backend=activate_and_route(adoption,monkeypatch)
    backend.queue.enqueue(str(uuid.uuid4()),'later work','bootstrap');work=backend.queue.take()
    backend.queue.finish(work,dict(outcome='completed',target=backend.target.to_dict(),model=backend.binding['model'],response_sha256='a'*64))
    notifier=SimpleNamespace(notify=lambda *a:pytest.fail('malformed row is not native completion'))
    assert agy_commands._lifecycle(backend,notifier)['status']=='awaiting_first_native_completion'


def test_first_binding_uses_canonical_git_fifo_native_and_result_route(adoption,monkeypatch):
    result=bind(adoption);backend=activate_and_route(adoption,monkeypatch);env=adoption.env
    seen=[]
    def fake_cli(argv,kw):
        seen.append(argv)
        assert argv[argv.index('--conversation')+1]==adoption.cid
        assert not {'--model','--settings','--sandbox','--mode'}.intersection(argv)
        return ('\n'.join(json.dumps(r) for r in stream(adoption.cid,env.workspace))+'\n').encode(),b'',0
    _install_fake_popen(monkeypatch,fake_cli)
    event=SimpleNamespace(repo_root=str(env.workspace),branch='main',upstream='origin/main',upstream_oid='a'*40,
        head_oid='0'*40,topology='remote_changed',status='observed',blockers=[])
    adapter=SimpleNamespace(observe=lambda root:event)
    assert backend.observe_git(adapter)['status']=='git_baselined'
    event.upstream_oid='b'*40
    assert backend.observe_git(adapter)['status']=='enqueued' and not seen
    notifier=RealSlackSendNotifier(backend.runtime,env.slack_api)
    with backend.own_worker():
        completed=backend.work_once(notifier)
        assert completed['outcome']=='completed', (completed, seen)
    assert len(seen)==1 and backend.queue.summary()=={'completed':1}
    assert len(env.slack_api.posted)==1 and adoption.cid in env.slack_api.posted[0]['text']
    assert 'gemini-4-carbon-high' in env.slack_api.posted[0]['text']
    assert result['target']==backend.target.to_dict()


def test_first_binding_repeat_is_read_only_and_preserves_generation_pending_work(adoption,monkeypatch):
    original=bind(adoption);backend=activate_and_route(adoption,monkeypatch)
    before=backend.binding_path.read_bytes()
    backend.queue.enqueue(str(uuid.uuid4()),'later independent work','bootstrap')
    with backend.own_worker():again=bind(adoption)
    assert again['status']=='existing_native_already_bound' and again['initial_receipt']['target']==original['target']
    assert backend.binding_path.read_bytes()==before and backend.queue.summary()=={'queued':1}
    assert 'queue_empty' not in again and not adoption.env.slack_api.posted
    adoption.args['request_id']=str(uuid.uuid4())
    with pytest.raises(AgentUnavailable,match='identity_changed'):bind(adoption)


@pytest.mark.parametrize('problem',['busy','public','other_control','unknown_uuid'])
def test_first_binding_fails_closed_before_any_native_or_target_publication(adoption,monkeypatch,problem):
    item=adoption;env=item.env
    monkeypatch.setattr(agy_native.AgyNative,'run',lambda *a,**kw:pytest.fail('no model call'))
    if problem=='busy':monkeypatch.setattr(first,'busy',lambda cid:True)
    elif problem=='public':item.args['channel']='C0PUBLIC99'
    elif problem=='wrong_model':item.args['model']='gemini-4-neon-high'
    elif problem=='artifact':item.bundle.reader.write_text('changed')
    elif problem=='other_control':
        env.control.mkdir();(env.control/'unknown.txt').write_text('preserve')
    elif problem=='unknown_uuid':item.args['conversation']=str(uuid.uuid4())
    elif problem=='not_git_peer':
        q=json.loads(item.bundle.qual_path.read_text());q['native_profile']['capabilities']['git_wake']=False
        item.bundle.qual_path.write_text(json.dumps(q));digest=agy_native.sha(item.bundle.qual_path.read_bytes())
        a=json.loads(item.bundle.app_path.read_text());a['qualification_sha256']=digest
        item.bundle.app_path.write_text(json.dumps(a));item.args.update(qualification_sha256=digest,application_sha256=agy_native.sha(item.bundle.app_path.read_bytes()))
    with pytest.raises(AgentUnavailable):bind(item)
    assert not (env.control/'targets').exists() and not env.slack_api.posted
    assert not (env.control/'first-binding.claim.json').exists()
    if problem=='other_control':assert (env.control/'unknown.txt').read_text()=='preserve'


@pytest.mark.parametrize('stage',['consent','binding'])
def test_interrupted_first_binding_stays_paused_and_is_not_retried(adoption,stage):
    with pytest.raises(AgentUnavailable,match='interrupted'):
        first.bind_existing_native(adoption.env.control,adoption.env.workspace,**adoption.args,_fail_after_stage=stage)
    control=adoption.env.control;claim=(control/'first-binding.claim.json').read_bytes()
    with pytest.raises(AgentUnavailable,match='not_complete'):existing.activate_existing_native_control(control)
    with pytest.raises(AgentUnavailable,match='not_complete'):bind(adoption)
    assert (control/'first-binding.claim.json').read_bytes()==claim
    assert json.loads((control/'enabled.json').read_text())['enabled'] is False
    assert not adoption.env.slack_api.posted


def test_first_binding_can_use_normal_policy_successor_and_keep_target(adoption):
    original=bind(adoption);env=adoption.env
    backend=agy_headless.HeadlessBackend(Path(original['runtime']));before=backend.binding_path.read_bytes()
    successor=peer_bundle(env,adoption.cid,predecessor=before)
    result=existing.qualify_existing_session(env.control,conversation=adoption.cid,
        qualification_file=successor.qual_path,qualification_sha256=successor.qual_sha,
        application_file=successor.app_path,application_sha256=successor.app_sha,vendor_database=env.db_path)
    assert result['status']=='native_permissions_owned_by_gemini'
    after=agy_headless.HeadlessBackend(backend.runtime)
    assert after.target==backend.target and after.binding_path.read_bytes()==before
    existing.activate_existing_native_control(env.control);authority.require(after)
    assert (env.control/'first-bindings'/adoption.args['request_id']/'receipt.json').exists()


def test_first_binding_preserves_explicit_reviewed_v3_override(adoption):
    item=adoption;bundle=override_bundle(item.env,item.cid,sandbox=False)
    item.args.update(qualification_file=bundle.qual_path,qualification_sha256=bundle.qual_sha,
        application_file=bundle.app_path,application_sha256=bundle.app_sha)
    result=bind(item);backend=agy_headless.HeadlessBackend(Path(result['runtime']))
    assert backend.binding['native_policy']['schema_version']==4
    assert backend.native.session_policy() is None
    assert '--sandbox' not in backend.native.extra_cli_args()
    assert backend.queue.summary()=={} and not item.env.slack_api.posted


def test_first_binding_cannot_replace_another_control_for_original_uuid(adoption):
    original=bind(adoption);runtime=Path(original['runtime']);before=(runtime/'agy-headless/binding.json').read_bytes()
    with pytest.raises(AgentUnavailable,match='already_bound'):
        first.bind_existing_native(adoption.env.root/'other-control',adoption.env.workspace,**adoption.args)
    assert (runtime/'agy-headless/binding.json').read_bytes()==before
    assert len(catalog.list_sessions()['sessions'])==1 and not adoption.env.slack_api.posted


@pytest.mark.parametrize('artifact',['claim','receipt','binding'])
def test_first_binding_activation_refuses_changed_authority(adoption,artifact):
    result=bind(adoption);control=adoption.env.control
    paths=dict(claim=control/'first-binding.claim.json',receipt=control/'first-bindings'/adoption.args['request_id']/'receipt.json',
        binding=Path(result['runtime'])/'agy-headless/binding.json')
    path=paths[artifact];value=json.loads(path.read_text());value['conversation_id']=str(uuid.uuid4());path.write_text(json.dumps(value))
    with pytest.raises(AgentUnavailable):
        if artifact=='claim':
            # A consumed request claim is never replayed under a different UUID.
            value['identity']['conversation_id']=str(uuid.uuid4());path.write_text(json.dumps(value))
            bind(adoption)
        elif artifact=='receipt':first.verify_first_binding(control,authority.consent(control,enabled=False))
        else:existing.activate_existing_native_control(control)
    assert json.loads((control/'enabled.json').read_text())['enabled'] is False


def test_cli_first_binding_has_explicit_model_and_zero_native_calls(adoption,capsys):
    a=adoption.args
    argv=['--runtime',str(adoption.env.control),'agy-workspace-bind-existing','--workspace',str(adoption.env.workspace)]
    for key in ['conversation','model','effort','executable','qualification_file','qualification_sha256','application_file',
                'application_sha256','channel','authorization_reference','request_id','cli_version']:
        argv += ['--'+key.replace('_','-'),str(a[key])]
    argv += ['--vendor-db',str(adoption.env.db_path)]
    assert main(argv)==0
    result=json.loads(capsys.readouterr().out)
    assert result['status']=='existing_native_bound_paused' and not result['native_call_sent']
