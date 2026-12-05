"""Local consent is distinct from provider-authored commands and session grants."""
import time
import uuid

import pytest

from test_agy_headless import backend
from test_agy_slack_binding import DEFAULT,DEST,ADMIN,raw_route,put_route
from codex_watchdog import agy_local_route as module
from codex_watchdog.agent_dispatch import AgentUnavailable
from codex_watchdog.notifications import NotificationConfig
from codex_watchdog.session_routes import SessionRoutes
from codex_watchdog.slack_poll import SlackPollingThreadStore


def consent(routes,target,request_id=None,**kwargs):
    return routes.bind_local_owner(target,DEST,request_id=request_id or str(uuid.uuid4()),
        instruction_reference='explicit owner workspace authorization',team_id='T12345678',
        bot_user_id='U12345679',**kwargs)


def test_initial_local_route_is_durable_exact_and_creates_no_fake_provider_effect(backend):
    store=SlackPollingThreadStore(backend.runtime);routes=SessionRoutes(store,scope=DEFAULT);nonce=str(uuid.uuid4())
    assert consent(routes,backend.target,nonce)['status']=='bound'
    record=raw_route(store,backend.target)
    assert record['schema_version']==3 and 'last_command_ts' not in record
    assert consent(routes,backend.target,nonce)['status']=='already_bound'
    assert SessionRoutes(SlackPollingThreadStore(backend.runtime),scope=DEFAULT).destination(backend.target)==DEST
    with store.journal.transaction() as db:
        kinds=dict(db.execute('SELECT kind,count(*) FROM records GROUP BY kind').fetchall())
    assert kinds==dict(session_routes=1,local_route_authorizations=1)
    assert backend.queue.summary()=={}
    assert routes.claim_binding_hello('not-a-provider-command') is None


def test_human_unbind_replaces_local_route_without_erasing_local_consent_or_resurrecting_it(backend):
    store=SlackPollingThreadStore(backend.runtime);routes=SessionRoutes(store,scope=DEFAULT);nonce=str(uuid.uuid4())
    consent(routes,backend.target,nonce)
    parent=format(time.time()+1,'.6f');command=format(time.time()+2,'.6f')
    store.record_thread(DEST,parent,backend.target,'a'*64)
    assert routes.apply('real-human-unbind',DEST,parent,ADMIN,'unbind',None,command_ts=command)['status']=='unbound'
    assert routes.destination(backend.target) is None
    record=raw_route(store,backend.target)
    assert record['schema_version']==2 and 'local_authorization' not in record
    with pytest.raises(ValueError,match='existing_route_preserved'):consent(routes,backend.target,nonce)
    with store.journal.transaction() as db:
        assert db.execute("SELECT count(*) FROM records WHERE kind='local_route_authorizations'").fetchone()[0]==1


@pytest.mark.parametrize('field,value',[('owner',dict(host='foreign',user='foreign')),
    ('request_id','bad'),('team_id','bad'),('bot_user_id','bad'),('origin','provider'),
    ('authorized_at_ts','invalid')])
def test_corrupt_local_consent_is_preserved_and_refused(backend,field,value):
    store=SlackPollingThreadStore(backend.runtime);routes=SessionRoutes(store,scope=DEFAULT)
    consent(routes,backend.target)
    record=raw_route(store,backend.target);record['local_authorization'][field]=value
    put_route(store,backend.target,record)
    with pytest.raises(ValueError):routes.destination(backend.target)
    assert raw_route(store,backend.target)==record


def test_duplicate_nonce_or_new_local_consent_cannot_replace_an_existing_route(backend):
    store=SlackPollingThreadStore(backend.runtime);routes=SessionRoutes(store,scope=DEFAULT)
    consent(routes,backend.target);before=raw_route(store,backend.target)
    with pytest.raises(ValueError,match='existing_route_preserved'):consent(routes,backend.target)
    assert raw_route(store,backend.target)==before


@pytest.fixture
def provider(monkeypatch):
    from codex_watchdog import messaging_setup
    config=NotificationConfig(slack_bot_token='xoxb-fixture',slack_channel_id=DEFAULT,
        slack_reply_mode='poll',slack_allowed_user_ids=(ADMIN,),interactive_transport='slack')
    monkeypatch.setattr(messaging_setup,'prepare_launch',lambda *args,**kwargs:{})
    monkeypatch.setattr(NotificationConfig,'from_environment',lambda env:config)
    def api(token,method,payload,timeout):
        assert token=='xoxb-fixture'
        if method=='auth.test':return dict(ok=True,team_id='T12345678',user_id='U12345679')
        assert method=='conversations.info' and payload==dict(channel=DEST)
        return dict(ok=True,channel=dict(id=DEST,is_archived=False,is_member=True))
    return api


def test_supported_local_command_only_reads_provider_metadata(backend,provider):
    result=module.bind(backend,DEST,'owner-authorized destination',str(uuid.uuid4()),api=provider)
    assert result['status']=='bound'
    assert SessionRoutes(SlackPollingThreadStore(backend.runtime),scope=DEFAULT).destination(backend.target)==DEST
    assert not (backend.directory/'owner.json').exists()


def test_default_provider_checks_use_existing_read_only_conversations_get(backend,provider,monkeypatch):
    from codex_watchdog import notifications,slack_route_commands
    def post(token,method,payload,timeout):
        assert method=='auth.test'
        return provider(token,method,payload,timeout)
    def get(token,method,payload):
        assert method=='conversations.info'
        return provider(token,method,payload,10)
    monkeypatch.setattr(notifications,'_default_slack_api_post',post)
    monkeypatch.setattr(slack_route_commands,'slack_conversations_get',get)
    assert module.bind(backend,DEST,'owner',str(uuid.uuid4()))['status']=='bound'


@pytest.mark.parametrize('private',[None,False,True])
def test_private_output_consent_requires_private_provider_destination(backend,provider,private):
    def api(token,method,payload,timeout):
        value=provider(token,method,payload,timeout)
        if method=='conversations.info' and private is not None:
            value['channel']['is_private']=private
        return value
    if private is True:
        assert module.provider_context(backend.runtime,DEST,api=api,require_private=True)['channel']==DEST
    else:
        with pytest.raises(AgentUnavailable,match='private_destination_required'):
            module.provider_context(backend.runtime,DEST,api=api,require_private=True)


def test_unaccepted_coding_tier_cannot_bootstrap_a_route(backend,provider,monkeypatch):
    from codex_watchdog import agy_workspace
    from codex_watchdog.storage import InstructionStore
    backend.binding['tool_tier']='test-unaccepted'
    InstructionStore._atomic_json(backend.binding_path,backend.binding)
    monkeypatch.setattr(agy_workspace,'require_native_acceptance',lambda backend:(_ for _ in ()).throw(AgentUnavailable('unaccepted')))
    with pytest.raises(AgentUnavailable,match='unaccepted'):
        module.bind(backend,DEST,'owner',str(uuid.uuid4()),api=lambda *args:pytest.fail('provider call'))


@pytest.mark.parametrize('fault',['foreign_channel','not_member','archived','wrong_team','wrong_bot','existing_owner'])
def test_provider_or_live_owner_failure_cannot_create_route(backend,provider,fault):
    def bad(*args):
        value=provider(*args)
        if args[1]=='auth.test':
            if fault=='wrong_team':value['team_id']='invalid'
            if fault=='wrong_bot':value['user_id']='invalid'
        else:
            if fault=='foreign_channel':value['channel']['id']='C88888888'
            if fault=='not_member':value['channel']['is_member']=False
            if fault=='archived':value['channel']['is_archived']=True
        return value
    if fault=='existing_owner':(backend.directory/'owner.json').write_text('{}')
    with pytest.raises((ValueError,AgentUnavailable)):module.bind(backend,DEST,'owner',str(uuid.uuid4()),api=bad)
    assert SessionRoutes(SlackPollingThreadStore(backend.runtime),scope=DEFAULT).destination(backend.target) is None
