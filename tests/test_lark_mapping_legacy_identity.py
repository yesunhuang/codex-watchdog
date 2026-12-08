"""Legacy imports retain actual message claims while content digests are inert."""
from datetime import datetime, timezone
import json
import uuid

import pytest

from codex_watchdog.lark_mapping import LarkThreadStore
from codex_watchdog.lark_transport import LarkTransportError
from codex_watchdog.models import sha256_text
from codex_watchdog.relay import RelayTarget


@pytest.fixture
def legacy(tmp_path):
    stamp='2026-12-07T12:00:00Z'
    now=datetime(2026,12,7,12,tzinfo=timezone.utc).timestamp()
    store=LarkThreadStore(tmp_path,'a'*64,clock=lambda:now)
    chat,parent='oc_fixture000001','om_notification01'
    key=store._address(chat,parent);event=sha256_text('original-provider-event')
    message=sha256_text('original-provider-message');fingerprint='b'*64
    target=RelayTarget('workspace',str(uuid.uuid4()),'process_local')
    state=dict(schema_version=1,scope=store.scope,
        threads={key:dict(chat_id=chat,message_id=parent,target=target.to_dict(),
            event_fingerprint=fingerprint,created_at=stamp)},
        notifications={fingerprint:dict(state='sent',chat_id=chat,message_id=parent,created_at=stamp)},
        events={event:dict(message_key=message,thread_key=key,instruction_id=str(uuid.uuid4()),
            state='delivered',delivery_status='enqueued',created_at=stamp)},
        messages={message:dict(event_key=event)})
    return store,state,chat,parent


@pytest.mark.parametrize('content_metadata',[{}, {'payload_sha256':None,'text_sha256':None},
    {'payload_sha256':'obsolete','text_sha256':{'old':'metadata'}}])
def test_legacy_message_claims_import_without_content_digest_requirements(legacy,content_metadata):
    store,state,chat,parent=legacy
    for kind in ('notifications','events','messages'):
        for record in state[kind].values():record.update(content_metadata)
    store.path.parent.mkdir(parents=True);store.path.write_text(json.dumps(state),encoding='utf-8')
    before=store.path.read_bytes()
    assert store._legacy_state()==state and store.path.read_bytes()==before
    store.journal.migrate_recent_state()
    accepted,status=store.claim_reply(event_key='original-provider-event',message_key='original-provider-message',
        payload_sha256=None,instruction_id='different retry instruction',text='Changed retry body',
        chat_id=chat,parent_id=parent)
    assert accepted is False and status in ('enqueued','ticket_closed')
    accepted,status=store.claim_reply(event_key='alternate-event-for-same-message',message_key='original-provider-message',
        payload_sha256=None,instruction_id='different retry instruction',text='Changed retry body',
        chat_id=chat,parent_id=parent)
    assert accepted is False and status in ('enqueued','ticket_closed')
    assert store.lookup_thread(chat,parent).target.thread_id==next(iter(state['threads'].values()))['target']['thread_id']
    journal=store.journal
    with journal.transaction() as db:
        assert db.execute("SELECT active FROM records WHERE namespace=? AND kind='threads' AND key=?",
            (journal.namespace,store._address(chat,parent))).fetchone()[0]==0



@pytest.mark.parametrize('identity',['scope','message_key','target'])
def test_legacy_import_keeps_provider_message_and_target_shape_validation(legacy,identity):
    store,state,chat,parent=legacy
    if identity=='scope':state['scope']='foreign-provider-scope'
    elif identity=='message_key':next(iter(state['events'].values()))['message_key']='not-an-address-key'
    else:next(iter(state['threads'].values()))['target']['thread_id']='not-a-native-session-UUID'
    store.path.parent.mkdir(parents=True);store.path.write_text(json.dumps(state),encoding='utf-8')
    with pytest.raises(ValueError):store._legacy_state()
