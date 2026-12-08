"""Headless exact-target Slack controls; provider/native calls are fixtures only."""
from types import SimpleNamespace
import uuid

import pytest

from test_agy_headless import backend
from codex_watchdog.agent_dispatch import AgentDispatcher,AgentUnavailable
from codex_watchdog.agy_headless import HeadlessBackend
from codex_watchdog.models import sha256_text
from codex_watchdog.notifications import EnvironmentNotifier,NotificationConfig,NotificationEvent
from codex_watchdog.relay import RelayTarget
from codex_watchdog.session_routes import SessionRoutes
from codex_watchdog.slack_bot_acl import BotSessionAccess
from codex_watchdog.slack_bot_identity import BotPrincipal
from codex_watchdog.slack_poll import SlackPollingThreadStore
from codex_watchdog.slack_relay import SlackReplyRelay

DEFAULT='C12345678';DEST='C99999999';ADMIN='U12345678'
BOT=BotPrincipal('T12345678','U12345679','B12345678','A12345678')
def stamp(n):return '1796300000.%06d'%n
def ticket(store,target,n,channel=DEFAULT):
    store.record_thread(channel,stamp(n),target,sha256_text('fixture:'+str(n)))
def event(n,parent,*,channel=DEFAULT,user=ADMIN,text='bind <#'+DEST+'>'):
    return dict(type='message',channel=channel,user=user,thread_ts=stamp(parent),ts=stamp(n),
        client_msg_id=str(uuid.uuid4()),text=text)
def relay(backend,store=None):
    return SlackReplyRelay(backend.runtime,bot_token='xoxb-fixture',app_token=None,reply_mode='poll',
        channel_id=DEFAULT,allowed_user_ids=(ADMIN,),thread_store=store,
        queue_dispatcher=AgentDispatcher(None,backend),remote_ssh_adapter=SimpleNamespace(),
        route_api=lambda method,params:dict(ok=True,channel=dict(id=params['channel'],is_member=True,is_archived=False)))
def destination(backend,store):
    config=NotificationConfig(slack_bot_token='xoxb-fixture',slack_channel_id=DEFAULT,
        slack_reply_mode='poll',slack_allowed_user_ids=(ADMIN,),interactive_transport='slack')
    notifier=EnvironmentNotifier(backend.runtime,config,slack_thread_store=store)
    value=NotificationEvent(backend.target.workspace_id,'fixture','a'*64,'Fixture','Fixture',relay_target=backend.target)
    return notifier._slack_message(value)[0]
def raw_route(store,target):
    routes=SessionRoutes(store,scope=DEFAULT)
    with store.journal.transaction() as db:return store.journal.get(db,'session_routes',routes._route_key(target.thread_id))
def put_route(store,target,value):
    routes=SessionRoutes(store,scope=DEFAULT)
    with store.journal.transaction() as db:store.journal.put(db,'session_routes',routes._route_key(target.thread_id),value)


def test_headless_bind_reply_restart_and_unbind_preserve_target_and_bot_grant(backend):
    receiver=relay(backend);store=receiver.thread_store
    ticket(store,backend.target,10)
    access=BotSessionAccess(store,DEFAULT)
    access.control(event_key='fixture-grant',message_key=DEFAULT+'\0'+stamp(11),
        source_key=store.thread_key(DEFAULT,stamp(10)),user_id=ADMIN,operation='add',principal=BOT,
        expected_target=backend.target,admin_ids=(ADMIN,),payload_sha256='b'*64)
    assert access.principals(backend.target.thread_id)==[BOT]
    ticket(store,backend.target,20);control=event(21,20)
    posts=[]
    client=SimpleNamespace(chat_postMessage=lambda **kwargs:posts.append(kwargs) or dict(ok=True,channel=DEST,ts=stamp(30)))
    with backend.own_worker():
        applied=receiver.handle_message(control);assert applied.status=='route_bound'
        assert backend.queue.summary()=={}
        assert receiver._send_binding_hello(receiver._event_key(control,None),client)
        assert not receiver._send_binding_hello(receiver._event_key(control,None),client)
        assert len(posts)==1 and 'Antigravity CLI conversation' in posts[0]['text']
        assert store.lookup_thread(DEST,stamp(30)).target==backend.target
        assert destination(backend,store)==DEST
        closed=receiver.handle_message(event(22,20,text='old parent must not queue'))
        assert closed.delivery_status=='ticket_closed' and closed.duplicate and backend.queue.summary()=={}
        assert receiver.handle_message(event(31,30,channel=DEST,text='fixture bounded task')).status=='queued'
    restarted=HeadlessBackend(backend.runtime);restarted.native=backend.native
    resumed=relay(restarted,SlackPollingThreadStore(backend.runtime));routes=SessionRoutes(resumed.thread_store,scope=DEFAULT)
    assert routes.destination(restarted.target)==DEST
    assert restarted.queue.summary()=={'queued':1}
    assert BotSessionAccess(resumed.thread_store,DEFAULT).principals(restarted.target.thread_id)==[BOT]
    ticket(resumed.thread_store,restarted.target,40,DEST)
    with restarted.own_worker():
        outcome=resumed.handle_message(event(41,40,channel=DEST,text='unbind'))
        assert outcome.status=='route_unbound'
        assert routes.destination(restarted.target) is None
        with pytest.raises(ValueError,match='headless_authorized_destination_required'):
            destination(restarted,resumed.thread_store)
        assert restarted.queue.summary()=={'queued':1}
    assert BotSessionAccess(resumed.thread_store,DEFAULT).principals(restarted.target.thread_id)==[BOT]
    assert len(resumed.thread_store.poll_mappings())<=4


@pytest.mark.parametrize('field,value',[('owner_generation','00000000-0000-4000-8000-000000000001'),
    ('workspace_id','agy-headless:foreign'),('agent_kind','codex')])
def test_headless_route_lookup_refuses_another_full_target(backend,field,value):
    store=SlackPollingThreadStore(backend.runtime);ticket(store,backend.target,20)
    routes=SessionRoutes(store,scope=DEFAULT)
    routes.apply('bind',DEFAULT,stamp(20),ADMIN,'bind <#'+DEST+'>',DEST,command_ts=stamp(21))
    wire=backend.target.to_dict();wire[field]=value
    if field=='agent_kind':wire.pop('owner_generation');wire.pop('agent_kind')
    other=RelayTarget.from_dict(wire)
    with pytest.raises((ValueError,AgentUnavailable)):routes.destination(other)
    assert routes.destination(backend.target)==DEST


def test_headless_duplicate_changed_route_and_foreign_principal_preserve_state(backend):
    receiver=relay(backend);store=receiver.thread_store;ticket(store,backend.target,20)
    request=event(21,20)
    assert receiver.handle_message(request).status=='route_bound'
    before=raw_route(store,backend.target)
    assert receiver.handle_message(request).duplicate
    changed=dict(request,text='bind <#C88888888>')
    assert receiver.handle_message(changed).duplicate
    assert raw_route(store,backend.target)==before
    ticket(store,backend.target,30,DEST)
    assert receiver.handle_message(event(31,30,channel=DEST,user='U00000002',text='unbind')).status=='ignored_unauthorized'
    assert raw_route(store,backend.target)==before and backend.queue.summary()=={}


def test_changed_generation_cannot_retarget_a_claimed_binding_hello(backend):
    store=SlackPollingThreadStore(backend.runtime);ticket(store,backend.target,20)
    routes=SessionRoutes(store,scope=DEFAULT)
    routes.apply('bind',DEFAULT,stamp(20),ADMIN,'bind <#'+DEST+'>',DEST,command_ts=stamp(21))
    journal=store.journal
    with journal.transaction() as db:
        key=store.thread_key(DEFAULT,stamp(20));source=journal.get(db,'threads',key)
        source['target']['owner_generation']=str(uuid.uuid4());journal.put(db,'threads',key,source)
    assert routes.claim_binding_hello('bind') is None
    assert backend.queue.summary()=={}


def test_compatible_31_route_is_read_without_rewriting_then_explicitly_upgraded(backend):
    store=SlackPollingThreadStore(backend.runtime);ticket(store,backend.target,20)
    routes=SessionRoutes(store,scope=DEFAULT)
    routes.apply('bind',DEFAULT,stamp(20),ADMIN,'bind <#'+DEST+'>',DEST,command_ts=stamp(21))
    legacy=raw_route(store,backend.target);legacy['schema_version']=1;legacy.pop('target');legacy['unknown_choice']='keep'
    put_route(store,backend.target,legacy)
    assert routes.destination(backend.target)==DEST and raw_route(store,backend.target)==legacy
    ticket(store,backend.target,30,DEST)
    routes.apply('unbind',DEST,stamp(30),ADMIN,'unbind',None,command_ts=stamp(31))
    updated=raw_route(store,backend.target)
    assert updated['schema_version']==2 and updated['target']==backend.target.to_dict() and updated['unknown_choice']=='keep'


def test_corrupt_typed_target_is_retained_and_refused(backend):
    store=SlackPollingThreadStore(backend.runtime);ticket(store,backend.target,20)
    routes=SessionRoutes(store,scope=DEFAULT)
    routes.apply('bind',DEFAULT,stamp(20),ADMIN,'bind <#'+DEST+'>',DEST,command_ts=stamp(21))
    damaged=raw_route(store,backend.target);damaged['target']['owner_generation']=str(uuid.uuid4())
    put_route(store,backend.target,damaged)
    with pytest.raises(ValueError):routes.destination(backend.target)
    assert raw_route(store,backend.target)==damaged
