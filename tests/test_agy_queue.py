import json
import sqlite3
import uuid
from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from codex_watchdog.agy_queue import HeadlessQueue, MAX_PENDING
from codex_watchdog.agent_dispatch import AgentUnavailable
from codex_watchdog.relay import RelayTarget, native_reply_guarded
from codex_watchdog.notifications import NotificationEvent
from codex_watchdog.slack_mapping import SlackThreadStore


def target(kind='agy-headless'):
    return RelayTarget('headless-test', str(uuid.uuid4()), 'process_local',
                       agent_kind=kind, owner_generation=str(uuid.uuid4()))


@pytest.fixture
def queue(tmp_path):
    value = HeadlessQueue(tmp_path / 'headless.sqlite', target())
    value.initialize()
    return value


def test_legacy_wire_identity_unchanged():
    value = RelayTarget('old', str(uuid.uuid4()), 'process_local')
    assert set(value.to_dict()) == {'workspace_id', 'thread_id', 'execution_locality',
                                  'remote_authority', 'remote_repo_path', 'remote_storage_key'}
    assert RelayTarget.from_dict(value.to_dict()) == value
    assert RelayTarget.from_dict(target().to_dict()).agent_kind == 'agy-headless'


@pytest.mark.parametrize('change', [dict(agent_kind='unknown'), dict(owner_generation=None),
                                   dict(execution_locality='remote_ssh')])
def test_adapter_identity_requires_exact_generation_and_locality(change):
    wire = target().to_dict()
    wire.update(change)
    with pytest.raises(ValueError):
        RelayTarget.from_dict(wire)


def test_original_gui_never_advertises_execution():
    with pytest.raises(ValueError, match='cannot advertise'):
        NotificationEvent('headless-test', 'stop', 'fp', 'Subject', 'Body',
                          relay_target=target('google_antigravity_vscode'))


def test_original_gui_cannot_create_provider_ticket(tmp_path):
    store = SlackThreadStore(tmp_path)
    with pytest.raises(ValueError, match='no_reply_ticket'):
        store.record_thread('C12345678', '1796250000.000001',
                            target('google_antigravity_vscode'), 'f'*64)


def test_projection_cache_refuses_same_uuid_cross_kind_and_generation(tmp_path):
    value = target()
    codex = RelayTarget(value.workspace_id, value.thread_id, 'process_local')
    entry = dict(channel_id='C12345678', thread_ts='1796250000.000001',
                 event_fingerprint='f'*64, target=value.to_dict())
    store = SlackThreadStore(tmp_path)
    with pytest.raises(ValueError, match='target_mismatch'):
        store.cache_mappings([entry], codex)
    with pytest.raises(ValueError, match='cannot_import'):
        store.cache_mappings([entry], value)


def test_native_attempt_is_terminal_after_restart_and_later_work_progresses(queue):
    queue.enqueue('one', 'one', 'slack_reply')
    claimed = queue.take()
    restarted = HeadlessQueue(queue.path, queue.target)
    restarted.initialize()
    assert restarted.take() is None
    assert restarted.enqueue('one', 'one', 'slack_reply') == 'duplicate'
    restarted.enqueue('two', 'two', 'slack_reply')
    assert restarted.take()['input_id'] == 'two'
    assert claimed['input_id'] == 'one'


def test_git_latest_tip_keeps_fifo_slot_and_never_overwrites_attempt(queue):
    first, middle, latest, after = (c * 40 for c in 'abcd')
    queue.enqueue('slack1', 'one', 'slack_reply')
    queue.enqueue(queue.git_input_id(first), 'first', 'git', oid=first)
    queue.enqueue('slack2', 'two', 'slack_reply')
    for oid in (middle, latest):
        assert queue.enqueue(queue.git_input_id(oid), oid, 'git', oid=oid) == 'coalesced'
    assert queue.take()['input_id'] == 'slack1'
    attempted = queue.take()
    assert attempted['oid'] == latest
    assert queue.enqueue(queue.git_input_id(after), 'after', 'git', oid=after) == 'enqueued'
    assert queue.take()['input_id'] == 'slack2'
    assert queue.take()['oid'] == after
    assert queue.enqueue(queue.git_input_id(first), 'first', 'git', oid=first) == 'duplicate'


def test_full_fifo_defers_without_claim_but_can_coalesce_existing_git(queue):
    oid = 'a' * 40
    queue.enqueue(queue.git_input_id(oid), 'a', 'git', oid=oid)
    for i in range(MAX_PENDING - 1):
        queue.enqueue(str(i), str(i), 'slack_reply')
    assert not queue.capacity()
    with pytest.raises(AgentUnavailable):
        queue.enqueue('overflow', 'overflow', 'slack_reply')
    assert queue.enqueue(queue.git_input_id('b' * 40), 'b', 'git', oid='b' * 40) == 'coalesced'


def test_claim_collision_does_not_retarget(queue):
    queue.enqueue('one', 'one', 'slack_reply')
    with pytest.raises(ValueError, match='collision'):
        queue.enqueue('one', 'changed', 'slack_reply')
    other = target()
    with pytest.raises(AgentUnavailable, match='target_changed'):
        HeadlessQueue(queue.path, other).take()


def test_missing_queue_status_never_creates_a_database(tmp_path):
    path=tmp_path/'missing.sqlite'
    value=HeadlessQueue(path,target())
    with pytest.raises(sqlite3.OperationalError):
        value.summary()
    assert not path.exists()


def test_ticket_round_trip_preserves_adapter_kind_generation(tmp_path):
    store = SlackThreadStore(tmp_path)
    value = target()
    store.record_thread('C12345678', '1796250000.000001', value, 'f' * 64)
    assert store.lookup_thread('C12345678', '1796250000.000001').target == value


def test_busy_adapter_is_checked_before_provider_claim():
    value = target()
    calls = []

    class Dispatcher:
        @contextmanager
        def admission_guard(self, observed):
            assert observed == value
            raise AgentUnavailable('busy')
            yield

    class Relay:
        queue_dispatcher = Dispatcher()

        @native_reply_guarded
        def admit(self, mapping):
            calls.append('provider_claim')

    result = Relay().admit(SimpleNamespace(target=value))
    assert result.status == 'deferred'
    assert not calls


def test_100k_terminal_history_uses_indexed_current_fifo(queue):
    with queue.transaction() as db:
        db.executemany('INSERT INTO work(input_id,source,prompt,payload_sha256,state,admitted) VALUES (?,?,?,?,?,?)',
            ((str(i), 'slack_reply', 'old', '0' * 64, 'uncertain', 1) for i in range(100000)))
        plan = db.execute("EXPLAIN QUERY PLAN SELECT seq FROM work WHERE state='queued' ORDER BY seq LIMIT 1").fetchall()
        assert any('pending_fifo' in row[-1] for row in plan)
    queue.enqueue('current', 'current', 'slack_reply')
    assert queue.take()['input_id'] == 'current'


def test_legacy_payload_digest_is_inert_and_claim_uses_existing_input_id(queue):
    queue.enqueue('original', 'original prompt', 'slack_reply')
    with queue.transaction() as db:
        db.execute("UPDATE work SET payload_sha256='historical-metadata' WHERE input_id='original'")
    assert queue.enqueue('original', 'original prompt', 'slack_reply') == 'duplicate'
    work = queue.take()
    # A historical metadata column is not an execution or terminal-write veto.
    with queue.transaction() as db:
        db.execute("UPDATE work SET payload_sha256='new-legacy-bytes' WHERE input_id='original'")
    queue.finish(work, {'outcome': 'completed'})
    restarted = HeadlessQueue(queue.path, queue.target)
    assert restarted.take() is None
    assert restarted.enqueue('original', 'original prompt', 'slack_reply') == 'duplicate'
    restarted.enqueue('later', 'later prompt', 'slack_reply')
    with restarted.transaction() as db:
        assert db.execute("SELECT payload_sha256 FROM work WHERE input_id='later'").fetchone() == ('later',)
    assert restarted.take()['input_id'] == 'later'
