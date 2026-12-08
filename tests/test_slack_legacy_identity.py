"""Legacy Slack receipts keep stable claims while content digests are inert."""
import json

import pytest

from codex_watchdog.models import sha256_text
from codex_watchdog.relay import RelayTarget
from codex_watchdog.slack_mapping import SlackThreadStore


CHANNEL = 'C12345678'
PARENT = '1760000000.000100'
THREAD = '11111111-2222-4333-8444-555555555555'
BORN = '1970-01-01T00:16:00Z'


def legacy(store):
    key = store.thread_key(CHANNEL, PARENT)
    target = RelayTarget('fixture', THREAD, 'process_local')
    mapping = dict(channel_id=CHANNEL, thread_ts=PARENT, target=target.to_dict(),
                   event_fingerprint='a' * 64, created_at=BORN, future_route={'keep': True})
    receipt = dict(thread_key=key, instruction_id='slack:original', text_chars=4,
                   state='uncertain', delivery_status='exception', created_at=BORN,
                   updated_at=None, future_receipt={'keep': True})
    return dict(schema_version=1, threads={key: mapping},
                events={sha256_text('original'): receipt}, future_header={'keep': True})


@pytest.mark.parametrize('digest', ['legacy', 'absent', 'malformed'])
def test_legacy_content_metadata_cannot_replay_claim_or_remove_independent_progress(tmp_path, digest):
    store = SlackThreadStore(tmp_path, clock=lambda: 1000.0)
    value = legacy(store)
    receipt = value['events'][sha256_text('original')]
    if digest != 'absent':
        receipt['text_sha256'] = 'b' * 64 if digest == 'legacy' else {'inert': True}
    store.path.parent.mkdir(parents=True)
    store.path.write_text(json.dumps(value), encoding='utf8')
    assert store._legacy_state() == value
    store.journal.migrate_recent_state()
    assert store.lookup_reply('original') == receipt
    assert store.claim_reply(event_key='original', channel_id=CHANNEL, thread_ts=PARENT,
        instruction_id='slack:changed', text='changed native input') == (False, 'exception')
    assert store.lookup_reply('original') == receipt
    journal = store.journal
    with journal.transaction() as db:
        assert db.execute("SELECT count(*) FROM records WHERE namespace=? AND kind='threads' AND active=1",
                          (journal.namespace,)).fetchone() == (0,)
    fresh_parent = '1760000001.000100'
    store.record_thread(CHANNEL, fresh_parent, RelayTarget('fixture', THREAD, 'process_local'),
        'f' * 64, created_at='1970-01-01T00:16:40Z')
    assert store.claim_reply(event_key='fresh', channel_id=CHANNEL, thread_ts=fresh_parent,
        instruction_id='slack:fresh', text='independent native input') == (True, None)
    recovery = json.loads(store.path.with_name(store.path.name + '.legacy-current-v1.json').read_bytes())
    assert recovery['legacy_header']['future_header'] == {'keep': True}


@pytest.mark.parametrize('fault', ['thread_address', 'target_uuid', 'instruction_type', 'state'])
def test_legacy_reader_still_refuses_invalid_route_or_claim_identity(tmp_path, fault):
    store = SlackThreadStore(tmp_path)
    value = legacy(store)
    mapping = next(iter(value['threads'].values()))
    receipt = next(iter(value['events'].values()))
    if fault == 'thread_address':
        mapping['thread_ts'] = '1760000001.000100'
    elif fault == 'target_uuid':
        mapping['target']['thread_id'] = 'foreign'
    elif fault == 'instruction_type':
        receipt['instruction_id'] = 7
    else:
        receipt['state'] = 'new'
    store.path.parent.mkdir(parents=True)
    original = json.dumps(value).encode('utf8')
    store.path.write_bytes(original)
    with pytest.raises(ValueError):
        store._legacy_state()
    assert store.path.read_bytes() == original
