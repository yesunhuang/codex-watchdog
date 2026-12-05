"""Synthetic tests for durable bounded corrupt-state restart warning deduplication.

Verifies that when session-selection.sqlite3 is unreadable, truncated, corrupt,
or untrusted, its bytes remain untouched while restart warning deduplication
persists in session-selection-warnings.sqlite3 with bounded indexed compaction
and safe in-memory fallback if the warning store itself is damaged.
"""
import sqlite3
import uuid

import pytest

from codex_watchdog import (
    agy_observation as observation,
    agy_session_selection as selection,
)
from test_agy_observation import add, setup


def _identity(cid, *, root='/repo/demo', user='owner', generation=None):
    return dict(
        agent_kind='agy-cli-observer',
        conversation_id=cid,
        workspace=dict(path=root, device=1, inode=2, identity='a' * 64),
        owner=dict(user=user, host='host-a'),
        generation=generation or str(uuid.uuid4()),
    )


def _cursor(cid, step=2, last=1):
    return dict(conversation_id=cid, step_count=step, last_user_step_index=last)


def test_synthetic_corrupt_selection_deduplicates_across_restarts_and_preserves_bytes(setup):
    runtime, root, database, _ = setup
    cid = add(database, root, count=3)
    now = [1000.0]
    db_path = runtime / observation.KIND / 'session-selection.sqlite3'
    corrupt_bytes = b'corrupt-selection-header-c661'
    db_path.write_bytes(corrupt_bytes)

    # First observer warns once on initial resolution (include) and suppresses subsequent ticks.
    obs_1 = observation.PassiveObserver(runtime, vendor_database=database, clock=lambda: now[0])
    first = obs_1.include(cid)['model_selection']
    second = obs_1.tick()['outcomes'][0]['model_selection']
    assert first['mode'] == 'vendor_default_fallback'
    assert first['fallback_reason'] == 'selection_corrupt'
    assert first['warning'] == selection.WARNING_CODE
    assert first['warning_deduplicated'] is False
    assert first['warning_durable'] is True
    assert second['warning'] is None and second['warning_deduplicated'] is True
    assert db_path.read_bytes() == corrupt_bytes

    # Reconstructed PassiveObserver (process/restart) suppresses repeat warning for same loss state.
    now[0] += 30.0
    obs_2 = observation.PassiveObserver(runtime, vendor_database=database, clock=lambda: now[0])
    restarted = obs_2.tick()['outcomes'][0]['model_selection']
    assert restarted['mode'] == 'vendor_default_fallback'
    assert restarted['fallback_reason'] == 'selection_corrupt'
    assert restarted['warning'] is None
    assert restarted['warning_deduplicated'] is True
    assert restarted['warning_durable'] is True
    assert db_path.read_bytes() == corrupt_bytes

    # Different generation/identity or different session emits a fresh warning once, then deduplicates on restart.
    control = runtime / observation.KIND
    store_a = selection.SessionSelectionStore(control, clock=lambda: now[0], private_check=lambda _: True)
    new_gen_id = _identity(cid, root=str(root), generation=str(uuid.uuid4()))
    other_cid = str(uuid.uuid4())
    other_id = _identity(other_cid, root=str(root))

    gen_1 = store_a.resolve(new_gen_id, now=now[0])
    other_1 = store_a.resolve(other_id, now=now[0])
    assert gen_1['warning'] == selection.WARNING_CODE and gen_1['warning_deduplicated'] is False
    assert other_1['warning'] == selection.WARNING_CODE and other_1['warning_deduplicated'] is False

    store_b = selection.SessionSelectionStore(control, clock=lambda: now[0] + 5.0, private_check=lambda _: True)
    gen_2 = store_b.resolve(new_gen_id, now=now[0] + 5.0)
    other_2 = store_b.resolve(other_id, now=now[0] + 5.0)
    assert gen_2['warning'] is None and gen_2['warning_deduplicated'] is True
    assert other_2['warning'] is None and other_2['warning_deduplicated'] is True
    assert db_path.read_bytes() == corrupt_bytes


def test_synthetic_fresh_valid_selection_clears_durable_loss_warning_without_replay(tmp_path):
    control = tmp_path / 'control'
    control.mkdir()
    now = [2000.0]
    cid = str(uuid.uuid4())
    identity = _identity(cid)
    db_path = control / 'session-selection.sqlite3'
    warn_path = control / selection.LOSS_WARNING_DB_NAME

    # 1. Corrupt DB warns once and suppresses across restart.
    db_path.write_bytes(b'truncated-or-corrupt')
    s1 = selection.SessionSelectionStore(control, clock=lambda: now[0], private_check=lambda _: True)
    w1 = s1.resolve(identity, now=now[0])
    assert w1['warning'] == selection.WARNING_CODE and w1['warning_durable'] is True
    s2 = selection.SessionSelectionStore(control, clock=lambda: now[0] + 1.0, private_check=lambda _: True)
    w2 = s2.resolve(identity, now=now[0] + 1.0)
    assert w2['warning'] is None and w2['warning_deduplicated'] is True

    # 2. Replace corrupt DB cleanly and record a genuine fresh valid selection -> clears durable loss warning.
    db_path.unlink()
    now[0] += 10.0
    s3 = selection.SessionSelectionStore(control, clock=lambda: now[0], private_check=lambda _: True)
    rec = s3.record(identity, 'gemini-4-neon-high', 'high', _cursor(cid, 3, 2), observed_at=now[0])
    assert rec['updated'] is True and rec['warning_cleared'] is True
    with sqlite3.connect(warn_path) as wdb:
        assert wdb.execute('SELECT COUNT(*) FROM loss_warnings WHERE cid=?', (cid,)).fetchone()[0] == 0
        assert wdb.execute("SELECT value FROM metadata WHERE key='warning_count'").fetchone()[0] == '0'

    # 3. Later independent corruption warns once again and suppresses on restart (no replay).
    db_path.write_bytes(b'later-independent-corruption')
    now[0] += 20.0
    s4 = selection.SessionSelectionStore(control, clock=lambda: now[0], private_check=lambda _: True)
    w3 = s4.resolve(identity, now=now[0])
    assert w3['warning'] == selection.WARNING_CODE and w3['warning_deduplicated'] is False
    s5 = selection.SessionSelectionStore(control, clock=lambda: now[0] + 1.0, private_check=lambda _: True)
    w4 = s5.resolve(identity, now=now[0] + 1.0)
    assert w4['warning'] is None and w4['warning_deduplicated'] is True


@pytest.mark.parametrize('damaged_kind', ['empty', 'garbage', 'foreign_sqlite'])
def test_synthetic_unreadable_or_unknown_warning_db_preserved_and_falls_back_to_memory(tmp_path, damaged_kind):
    control = tmp_path / 'control'
    control.mkdir()
    cid = str(uuid.uuid4())
    identity = _identity(cid)
    db_path = control / 'session-selection.sqlite3'
    warn_path = control / selection.LOSS_WARNING_DB_NAME
    db_path.write_bytes(b'corrupt-main-db')

    if damaged_kind == 'empty':
        warn_path.write_bytes(b'')
    elif damaged_kind == 'garbage':
        warn_path.write_bytes(b'not-a-sqlite-warning-file')
    else:
        with sqlite3.connect(warn_path) as foreign:
            foreign.execute('CREATE TABLE unrelated(x TEXT)')
            foreign.execute("INSERT INTO unrelated VALUES('keep-me')")
            foreign.execute('PRAGMA user_version=1')
    expected_warn_bytes = warn_path.read_bytes()

    store = selection.SessionSelectionStore(control, clock=lambda: 3000.0, private_check=lambda _: True)
    r1 = store.resolve(identity, now=3000.0)
    r2 = store.resolve(identity, now=3001.0)
    assert r1['mode'] == 'vendor_default_fallback' and r1['fallback_reason'] == 'selection_corrupt'
    assert r1['warning'] == selection.WARNING_CODE and r1['warning_deduplicated'] is False
    assert r1['warning_durable'] is False
    assert r2['warning'] is None and r2['warning_deduplicated'] is True
    # Neither damaged main DB nor preexisting unknown/corrupt warning DB is modified.
    assert db_path.read_bytes() == b'corrupt-main-db'
    assert warn_path.read_bytes() == expected_warn_bytes


def test_synthetic_loss_warning_store_bounded_cap_and_indexed_compaction(tmp_path):
    control = tmp_path / 'control'
    control.mkdir()
    now = [4000.0]
    (control / 'session-selection.sqlite3').write_bytes(b'corrupt-main')
    store = selection.SessionSelectionStore(
        control,
        clock=lambda: now[0],
        max_rows=16,
        max_memory=8,
        stale_retention=100.0,
        compact_batch=8,
        private_check=lambda _: True,
    )
    for index in range(30):
        now[0] += 1.0
        cid = str(uuid.uuid4())
        res = store.resolve(_identity(cid), now=now[0])
        assert res['warning'] == selection.WARNING_CODE and res['warning_durable'] is True

    warn_path = control / selection.LOSS_WARNING_DB_NAME
    with sqlite3.connect(warn_path) as wdb:
        count = wdb.execute('SELECT COUNT(*) FROM loss_warnings').fetchone()[0]
        assert count <= 16
        plan = ' '.join(
            str(item[-1])
            for item in wdb.execute(
                'EXPLAIN QUERY PLAN SELECT cid FROM loss_warnings WHERE warned_at < ? ORDER BY warned_at, cid LIMIT 8',
                (now[0],),
            ).fetchall()
        )
        assert 'USING COVERING INDEX loss_warning_lru' in plan or 'USING INDEX loss_warning_lru' in plan

    # Soft compaction retires stale loss_warnings in bounded batches while main DB stays untouched.
    now[0] += 500.0
    comp = store.compact(now=now[0], batch_limit=8, soft=True)
    assert comp['status'] == 'preserved_unreadable'
    assert comp['loss_warnings_retired'] == 8
    assert (control / 'session-selection.sqlite3').read_bytes() == b'corrupt-main'
