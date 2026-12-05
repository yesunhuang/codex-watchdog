"""Synthetic unit and stress tests for Solution A latest-only model+effort state.

All fixtures and native stream captures in this module are synthetic and do not
claim real OS/vendor CLI E2E acceptance.
"""
import io
import json
from pathlib import Path
import sqlite3
import subprocess
from types import SimpleNamespace
import uuid

import pytest

from codex_watchdog import (
    agy_automanage,
    agy_catalog,
    agy_native,
    agy_observation as observation,
    agy_passive_notifications as passive_notices,
    agy_presence,
    agy_session_selection as selection,
    agy_workspace as workspace,
)
from codex_watchdog.agent_dispatch import AgentUnavailable
from test_agy_observation import add, setup
from test_agy_workspace import grant
from test_agy_headless import backend


def _statusline(cid, root, *, model=None, version='synthetic-cli-1.5.22', state='idle'):
    return json.dumps(
        dict(
            conversation_id=cid,
            session_id=cid,
            cwd=str(root),
            workspace=dict(current_dir=str(root)),
            model=model,
            version=version,
            agent_state=state,
            email='PRIVATE EMAIL',
            transcript_path='PRIVATE TRANSCRIPT',
            conversation_title='PRIVATE TITLE',
        )
    ).encode('utf8')


def _identity(cid=None, *, root='synthetic-root', user='synthetic-user', generation=None):
    cid = cid or str(uuid.uuid4())
    generation = generation or str(uuid.uuid4())
    return dict(
        agent_kind=observation.KIND,
        conversation_id=cid,
        generation=generation,
        workspace=dict(path=root, device=1, inode=2, identity='d' * 64),
        owner=dict(host='synthetic-host', user=user),
    )


def _cursor(cid, step=1, last=0):
    return dict(conversation_id=cid, step_count=step, last_user_step_index=last)


def test_synthetic_same_uuid_switch_neon_high_to_carbon_low_to_carbon_high_and_restart(setup):
    runtime, root, database, _ = setup
    cid = add(database, root, count=1)
    now = [1000.0]
    observer = observation.PassiveObserver(runtime, vendor_database=database, clock=lambda: now[0])
    original = observer.include(cid)['identity']
    consent_before = (runtime / observation.KIND / 'consent.json').read_bytes()

    # Synthetic sequence: Neon High -> Carbon Low (mid-session) -> Carbon High (next turn).
    steps = [
        (1, 1001.0, 'gemini-4-neon-high', 'high'),
        (1, 1002.0, 'gemini-4-carbon-low', 'low'),
        (3, 1005.0, 'gemini-4-carbon-high', 'high'),
    ]
    for step_count, observed_at, model_id, effort in steps:
        now[0] = observed_at + 0.5
        with sqlite3.connect(database) as db:
            db.execute(
                'UPDATE conversation_summaries SET step_count=?, last_user_input_step_index=? WHERE conversation_id=?',
                (step_count, step_count - 1, cid),
            )
        raw = _statusline(cid, root, model=dict(id=model_id, effort=effort))
        receipt = observer.record_selection(
            cid, raw, observed_at=observed_at, cursor=_cursor(cid, step_count, step_count - 1)
        )
        assert receipt['updated'] is True and receipt['model'] == model_id and receipt['effort'] == effort

    assert (runtime / observation.KIND / 'consent.json').read_bytes() == consent_before
    # Restart WatchDog observer and verify latest pair survives with identical session identity.
    restarted = observation.PassiveObserver(runtime, vendor_database=database, clock=lambda: now[0] + 10.0)
    outcome = restarted.tick()['outcomes'][0]
    assert outcome['identity'] == original
    assert outcome['model'] == dict(id='gemini-4-carbon-high', effort='high')
    assert outcome['model_selection']['mode'] == 'observed_latest'
    assert outcome['model_selection']['omit_model_flags'] is False
    assert outcome['model_selection']['warning'] is None
    assert outcome['execution_authorized'] is False
    assert 'PRIVATE' not in json.dumps(outcome)

    db_path = runtime / observation.KIND / 'session-selection.sqlite3'
    with sqlite3.connect(db_path) as db:
        rows = db.execute('SELECT cid, model, effort FROM selections').fetchall()
    assert rows == [(cid, 'gemini-4-carbon-high', 'high')]


def test_missing_partial_stale_corrupt_and_lost_cache_fallback_dedup_and_recovery(setup, monkeypatch):
    runtime, root, database, _ = setup
    monkeypatch.setattr(passive_notices, 'private_path', lambda _: True)
    cid = add(database, root, count=1)
    now = [2000.0]
    observer = observation.PassiveObserver(
        runtime, vendor_database=database, selection_max_age=60.0, clock=lambda: now[0]
    )

    # 1. Missing selection emits one deduplicated warning and keeps observation + notices healthy.
    first = observer.include(cid)['model_selection']
    assert first['mode'] == 'vendor_default_fallback'
    assert first['omit_model_flags'] is True
    assert first['warning'] == selection.WARNING_CODE
    assert first['warning_deduplicated'] is False
    assert first['fallback_reason'] == 'selection_missing'
    assert first['may_differ_from_last_human_selection'] is True
    assert first['execution_authorized'] is False

    second = observer.tick()['outcomes'][0]['model_selection']
    assert second['mode'] == 'vendor_default_fallback'
    assert second['warning'] is None and second['warning_deduplicated'] is True

    # Deduplication persists across ordinary observer restart.
    restarted = observation.PassiveObserver(
        runtime, vendor_database=database, selection_max_age=60.0, clock=lambda: now[0] + 1.0
    )
    after_restart = restarted.tick()['outcomes'][0]['model_selection']
    assert after_restart['warning'] is None and after_restart['warning_deduplicated'] is True

    # 2. Partial/missing-effort/alias statusline invalidates cleanly without crashing or poisoning complete state.
    for offset, bad_model in enumerate(
        (None, {}, {'id': 'gemini-4-carbon-low'}, {'effort': 'low'}, {'id': 'gemini-auto-high', 'effort': 'high'}),
        start=1,
    ):
        now[0] = 2000.0 + offset
        result = restarted.record_selection(
            cid, _statusline(cid, root, model=bad_model), observed_at=now[0], cursor=_cursor(cid, 1, 0)
        )
        assert result['status'] == 'invalidated' and result['reason'] == 'selection_incomplete'

    # 3. Fresh valid selection recovers cleanly and clears the warning state.
    now[0] += 1.0
    rec = restarted.record_selection(
        cid,
        _statusline(cid, root, model=dict(id='gemini-4-carbon-low', effort='low')),
        observed_at=now[0],
        cursor=_cursor(cid, 1, 0),
    )
    assert rec['updated'] is True and rec['warning_cleared'] is True
    healthy = restarted.tick()['outcomes'][0]
    assert healthy['model'] == dict(id='gemini-4-carbon-low', effort='low')
    assert healthy['model_selection']['mode'] == 'observed_latest'

    # 4. Stale selection falls back with a single deduplicated warning.
    now[0] += 120.0
    stale_1 = restarted.tick()['outcomes'][0]['model_selection']
    stale_2 = restarted.tick()['outcomes'][0]['model_selection']
    assert stale_1['mode'] == 'vendor_default_fallback' and stale_1['fallback_reason'] == 'selection_stale'
    assert stale_1['warning'] == selection.WARNING_CODE and stale_1['warning_deduplicated'] is False
    assert stale_2['warning'] is None and stale_2['warning_deduplicated'] is True

    # 5. Lost cache after restart falls back cleanly, deduplicates, and recovers on fresh signal.
    db_path = runtime / observation.KIND / 'session-selection.sqlite3'
    db_path.unlink()
    after_loss = observation.PassiveObserver(
        runtime, vendor_database=database, selection_max_age=60.0, clock=lambda: now[0]
    )
    lost_1 = after_loss.tick()['outcomes'][0]['model_selection']
    lost_2 = after_loss.tick()['outcomes'][0]['model_selection']
    assert lost_1['warning'] == selection.WARNING_CODE and lost_1['fallback_reason'] == 'selection_missing'
    assert lost_2['warning'] is None and lost_2['warning_deduplicated'] is True

    # 6. Truncated and corrupt selection DB bytes are preserved untouched, deduplicated durably across restarts,
    # while observation/notices stay live.
    events = []
    notifier = SimpleNamespace(notify=lambda event: events.append(event) or SimpleNamespace(status='sent'))
    notices = passive_notices.ActivityNotices(runtime, notifier, vendor_database=database)
    notices.tick(after_loss.tick()['outcomes'])
    for index, damaged in enumerate((b'', b'not-a-valid-sqlite-database')):
        db_path.write_bytes(damaged)
        corrupt_observer = observation.PassiveObserver(
            runtime, vendor_database=database, selection_max_age=60.0, clock=lambda: now[0]
        )
        c1 = corrupt_observer.tick()['outcomes'][0]['model_selection']
        c2 = corrupt_observer.tick()['outcomes'][0]['model_selection']
        assert c1['mode'] == 'vendor_default_fallback' and c1['fallback_reason'] == 'selection_corrupt'
        if index == 0:
            assert c1['warning'] == selection.WARNING_CODE and c1['warning_deduplicated'] is False
        else:
            # Reconstructed observer across restart suppresses repeated warning for the same loss state.
            assert c1['warning'] is None and c1['warning_deduplicated'] is True
        assert c1['warning_durable'] is True
        assert c2['warning'] is None and c2['warning_deduplicated'] is True
        assert db_path.read_bytes() == damaged  # Never erase/rewrite corrupt bytes.
    with sqlite3.connect(database) as db:
        db.execute(
            'UPDATE conversation_summaries SET step_count=4, last_user_input_step_index=2 WHERE conversation_id=?',
            (cid,),
        )
    assert notices.tick(corrupt_observer.tick()['outcomes'])['attempted'] == 1
    assert len(events) == 1


def test_concurrent_sessions_foreign_identities_rollback_duplicates_and_stale_callbacks(tmp_path):
    control = tmp_path / 'control'; control.mkdir()
    now = [500.0]
    store = selection.SessionSelectionStore(control, clock=lambda: now[0], private_check=lambda _: True)
    cid_a, cid_b = str(uuid.uuid4()), str(uuid.uuid4())
    id_a, id_b = _identity(cid_a), _identity(cid_b)

    assert store.record(id_a, 'gemini-4-neon-high', 'high', _cursor(cid_a, 2, 1), observed_at=500.0)['updated'] is True
    assert store.record(id_b, 'gemini-4-carbon-low', 'low', _cursor(cid_b, 2, 1), observed_at=500.0)['updated'] is True

    # Exact duplicate is a no-op.
    dup = store.record(id_a, 'gemini-4-neon-high', 'high', _cursor(cid_a, 2, 1), observed_at=500.0)
    assert dup['status'] == 'duplicate' and dup['updated'] is False

    # Same cursor + same timestamp with conflicting model is rejected as ambiguous.
    tie = store.record(id_a, 'gemini-4-carbon-low', 'low', _cursor(cid_a, 2, 1), observed_at=500.0)
    assert tie['reason'] == 'selection_ambiguous_same_timestamp' and tie['updated'] is False

    # Cursor rollback cannot overwrite latest state even with a newer timestamp.
    now[0] = 510.0
    rollback = store.record(id_a, 'gemini-4-carbon-low', 'low', _cursor(cid_a, 1, 0), observed_at=510.0)
    assert rollback['reason'] == 'selection_cursor_rollback' and rollback['updated'] is False

    # Stale callback with older timestamp cannot overwrite latest state.
    stale = store.record(id_a, 'gemini-4-carbon-low', 'low', _cursor(cid_a, 3, 2), observed_at=499.0)
    assert stale['reason'] == 'selection_stale_callback' and stale['updated'] is False

    # Foreign user, wrong root, and wrong generation cannot overwrite cid_a.
    for foreign in (
        _identity(cid_a, user='foreign-user', generation=id_a['generation']),
        _identity(cid_a, root='other-repo', generation=id_a['generation']),
        _identity(cid_a),  # different generation
    ):
        rejected = store.record(foreign, 'gemini-4-carbon-high', 'high', _cursor(cid_a, 5, 4), observed_at=510.0)
        assert rejected['status'] == 'rejected' and rejected['reason'] == 'selection_identity_mismatch'

    # Both concurrent sessions retain their own exact selections.
    res_a = store.resolve(id_a, now=510.0)
    res_b = store.resolve(id_b, now=510.0)
    assert (res_a['model'], res_a['effort']) == ('gemini-4-neon-high', 'high')
    assert (res_b['model'], res_b['effort']) == ('gemini-4-carbon-low', 'low')


def test_stress_over_100k_latest_only_updates_bounded_retired_sessions_and_indexed_plans(tmp_path):
    control = tmp_path / 'control'; control.mkdir()
    now = [1000000.0]
    store = selection.SessionSelectionStore(
        control,
        clock=lambda: now[0],
        max_rows=64,
        max_memory=32,
        stale_retention=3600.0,
        compact_batch=32,
        private_check=lambda _: True,
    )
    cid = str(uuid.uuid4())
    identity = _identity(cid)
    cycle = (
        ('gemini-4-neon-high', 'high'),
        ('gemini-4-carbon-low', 'low'),
        ('gemini-4-carbon-high', 'high'),
    )
    total_updates = 100_050
    with store.session() as db:
        with db:
            for index in range(total_updates):
                model_id, effort = cycle[index % 3]
                ts = 1000000.0 + index * 0.001
                now[0] = ts
                receipt = store.record_on(
                    db,
                    identity,
                    model_id,
                    effort,
                    _cursor(cid, index + 1, index),
                    observed_at=ts,
                    expected_identity=identity,
                    commit=False,
                )
                assert receipt['updated'] is True
        count = db.execute('SELECT COUNT(*) FROM selections').fetchone()[0]
        assert count == 1
        row = db.execute('SELECT cid, model, effort, step_count FROM selections WHERE cid=?', (cid,)).fetchone()
        expected_model, expected_effort = cycle[(total_updates - 1) % 3]
        assert row == (cid, expected_model, expected_effort, total_updates)
    assert len(store._cache) == 1

    # Insert 250 distinct sessions (>4; no global N=4 session cap) and verify bounded DB & memory.
    with store.session() as db:
        with db:
            for index in range(250):
                now[0] += 1.0
                other_cid = str(uuid.uuid4())
                other_id = _identity(other_cid)
                store.record_on(
                    db,
                    other_id,
                    'gemini-4-carbon-low',
                    'low',
                    _cursor(other_cid, 1, 0),
                    observed_at=now[0],
                    commit=False,
                )
        rows_after_cap = db.execute('SELECT COUNT(*) FROM selections').fetchone()[0]
        assert 4 < rows_after_cap <= 64
        assert len(store._cache) <= 32

        # Verify SQLite uses PK index for lookups and selection_lru index for retirement (no table scan).
        pk_plan = ' '.join(
            str(item[-1])
            for item in db.execute('EXPLAIN QUERY PLAN SELECT model, effort FROM selections WHERE cid=?', (cid,)).fetchall()
        )
        lru_plan = ' '.join(
            str(item[-1])
            for item in db.execute(
                'EXPLAIN QUERY PLAN SELECT cid FROM selections WHERE updated_at < ? ORDER BY updated_at, cid LIMIT 32',
                (now[0],),
            ).fetchall()
        )
        assert 'USING INDEX' in pk_plan or 'USING PRIMARY KEY' in pk_plan
        assert 'USING COVERING INDEX selection_lru' in lru_plan or 'USING INDEX selection_lru' in lru_plan

    # Advance past stale retention and retire inactive rows in bounded batches.
    now[0] += 10000.0
    compacted = store.compact(now=now[0], batch_limit=32)
    assert compacted['selections_retired'] == 32
    compacted_2 = store.compact(now=now[0], batch_limit=32)
    assert compacted_2['selections_retired'] == rows_after_cap - 32


def test_synthetic_native_run_omits_model_flags_on_fallback_and_preserves_fail_closed_gates(
    tmp_path, monkeypatch, grant
):
    session = str(uuid.uuid4())
    cwd = tmp_path / 'inline-native'; cwd.mkdir()
    exe = tmp_path / 'agy'; exe.write_bytes(b'synthetic-cli')
    control = tmp_path / 'control'; control.mkdir()
    store = selection.SessionSelectionStore(control, clock=lambda: 100.0, private_check=lambda _: True)
    identity = _identity(session, root=str(cwd))

    # Missing selection resolves to soft native-default fallback.
    fallback = store.resolve(identity, now=100.0)
    assert fallback['mode'] == 'vendor_default_fallback' and fallback['omit_model_flags'] is True
    assert fallback['warning'] == selection.WARNING_CODE

    native = agy_native.AgyNative(exe, agy_native.executable_hash(exe), 'cfg', cwd, configuration_version=3)
    monkeypatch.setattr(agy_native, 'customization_snapshot', lambda **kwargs: 'cfg')
    monkeypatch.setattr(agy_native, 'private_path', lambda _: True)
    monkeypatch.setattr(agy_native, 'process_identity', lambda pid: dict(pid=pid, birth='synthetic-birth'))
    monkeypatch.setattr(native, 'context_preflight', lambda: None)
    monkeypatch.setattr(native, 'check_session', lambda sid: dict(conversation_id=sid, idle=True))

    # Gate 1: Missing selection NEVER waives live sole-writer custody (busy=True fails closed).
    monkeypatch.setattr(agy_presence, 'busy', lambda sid: True)
    monkeypatch.setattr(
        subprocess, 'Popen', lambda *a, **k: pytest.fail('held native writer must block before Popen')
    )
    with pytest.raises(AgentUnavailable, match='native_conversation_already_open'):
        native.run('hello', session=session, before_feed=lambda _: None, selection_resolution=fallback)

    # Gate 2: Legacy model-pinned coding grant (WorkspaceNative) STILL refuses vendor-default fallback.
    coding_native = workspace.WorkspaceNative(exe, agy_native.executable_hash(exe), 'cfg', Path(grant['workspace']['path']), grant)
    with pytest.raises(AgentUnavailable, match='coding_attempt_model_not_authorized'):
        coding_native.run('hello', session=session, before_feed=lambda _: None, selection_resolution=fallback)

    # Gate 3: For an otherwise permitted text-only attempt, fallback omits --model and records actual returned model/effort.
    monkeypatch.setattr(agy_presence, 'busy', lambda sid: False)
    seen_argv = []
    stream_lines = [
        dict(event='init', conversation_id=session, init=dict(model='gemini-4-neon-high', permission_mode='strict', cwd=str(cwd))),
        dict(event='step_update', step_update=dict(conversation_id=session, step_index=1, state='DONE', step_type='user_input')),
        dict(event='step_update', step_update=dict(conversation_id=session, step_index=2, state='DONE', step_type='agent_response')),
        dict(event='result', result=dict(conversation_id=session, status='SUCCESS', response='Synthetic vendor default reply.', num_turns=1)),
    ]
    raw_stdout = ('\n'.join(json.dumps(row) for row in stream_lines) + '\n').encode('utf8')

    class FakeChild:
        pid = 4321
        returncode = 0
        def __init__(self, payload):
            self.stdin = io.BytesIO()
            self.stdout = io.BytesIO(payload)
            self.stderr = io.BytesIO(b'')
        def poll(self): return 0
        def wait(self, timeout=None): return 0

    def fake_popen(argv, **kwargs):
        seen_argv.append(list(argv))
        return FakeChild(raw_stdout)

    monkeypatch.setattr(subprocess, 'Popen', fake_popen)
    result = native.run('hello', session=session, before_feed=lambda _: None, selection_resolution=fallback)
    assert result['outcome'] == 'completed'
    assert '--model' not in seen_argv[0]
    assert result['model'] == 'gemini-4-neon-high'
    assert result['returned_effort'] == 'high'
    assert result['used_vendor_default'] is True
    assert result['model_selection_mode'] == 'vendor_default_fallback'
    assert result['model_effort_warning'] == selection.WARNING_CODE
    assert result['fallback_reason'] == 'selection_missing'
    assert result['may_differ_from_last_human_selection'] is True

    # Gate 4: When a fresh latest selection IS recorded, --model is passed and exact return is enforced.
    store.record(identity, 'gemini-4-carbon-high', 'high', _cursor(session, 2, 1), observed_at=100.0)
    latest = store.resolve(identity, now=100.0)
    assert latest['mode'] == 'observed_latest' and latest['omit_model_flags'] is False
    carbon_lines = list(stream_lines)
    carbon_lines[0] = dict(
        event='init', conversation_id=session,
        init=dict(model='gemini-4-carbon-high', permission_mode='strict', cwd=str(cwd)),
    )
    carbon_stdout = ('\n'.join(json.dumps(row) for row in carbon_lines) + '\n').encode('utf8')
    monkeypatch.setattr(subprocess, 'Popen', lambda argv, **k: (seen_argv.append(list(argv)), FakeChild(carbon_stdout))[1])
    observed_res = native.run('hello', session=session, before_feed=lambda _: None, selection_resolution=latest)
    assert observed_res['outcome'] == 'completed'
    assert '--model' in seen_argv[1] and seen_argv[1][seen_argv[1].index('--model') + 1] == 'gemini-4-carbon-high'
    assert observed_res['model'] == 'gemini-4-carbon-high'
    assert observed_res['returned_effort'] == 'high'
    assert observed_res['model_selection_mode'] == 'observed_latest'
    assert observed_res['may_differ_from_last_human_selection'] is False


def test_newer_partial_selection_invalidates_prior_complete_pair_and_blocks_old_revival(setup):
    runtime, root, database, _ = setup
    cid = add(database, root, count=3)
    now = [100.0]
    observer = observation.PassiveObserver(runtime, vendor_database=database, clock=lambda: now[0])
    observer.include(cid)

    # Seed Neon High at step=1, t=100.0.
    seeded = observer.record_selection(
        cid,
        _statusline(cid, root, model=dict(id='gemini-4-neon-high', effort='high')),
        observed_at=100.0,
        cursor=_cursor(cid, 1, 0),
    )
    assert seeded['updated'] is True and seeded['state'] == 'complete'

    # Newer authentic Carbon selection with missing effort invalidates old Neon High.
    now[0] = 102.0
    partial = observer.record_selection(
        cid,
        _statusline(cid, root, model=dict(id='gemini-4-carbon-high')),
        observed_at=101.0,
        cursor=_cursor(cid, 2, 1),
    )
    assert partial['status'] == 'invalidated' and partial['reason'] == 'selection_incomplete'
    assert partial['updated'] is True and partial['prior_invalidated'] is True

    # Resolve must now emit vendor-default warning, NOT old Neon High.
    out_1 = observer.tick()['outcomes'][0]
    assert out_1['model'] is None
    assert out_1['model_selection']['mode'] == 'vendor_default_fallback'
    assert out_1['model_selection']['omit_model_flags'] is True
    assert out_1['model_selection']['fallback_reason'] == 'selection_incomplete'
    assert out_1['model_selection']['warning'] == selection.WARNING_CODE
    out_2 = observer.tick()['outcomes'][0]
    assert out_2['model_selection']['warning'] is None and out_2['model_selection']['warning_deduplicated'] is True

    # Delayed old Neon High callback cannot revive the invalidated pair.
    delayed = observer.record_selection(
        cid,
        _statusline(cid, root, model=dict(id='gemini-4-neon-high', effort='high')),
        observed_at=100.0,
        cursor=_cursor(cid, 1, 0),
    )
    assert delayed['updated'] is False and delayed['reason'] == 'selection_cursor_rollback'
    delayed_ts = observer.record_selection(
        cid,
        _statusline(cid, root, model=dict(id='gemini-4-neon-high', effort='high')),
        observed_at=100.5,
        cursor=_cursor(cid, 2, 1),
    )
    assert delayed_ts['updated'] is False and delayed_ts['reason'] == 'selection_stale_callback'

    # Newer complete Carbon High recovers cleanly; an older stale partial event cannot poison it.
    now[0] = 105.0
    recovered = observer.record_selection(
        cid,
        _statusline(cid, root, model=dict(id='gemini-4-carbon-high', effort='high')),
        observed_at=105.0,
        cursor=_cursor(cid, 3, 2),
    )
    assert recovered['updated'] is True and recovered['warning_cleared'] is True
    stale_partial = observer.record_selection(
        cid,
        _statusline(cid, root, model=dict(id='gemini-4-carbon-low')),
        observed_at=104.0,
        cursor=_cursor(cid, 3, 2),
    )
    assert stale_partial['updated'] is False and stale_partial['reason'] == 'selection_stale_callback'
    final_outcome = observer.tick()['outcomes'][0]
    assert final_outcome['model'] == dict(id='gemini-4-carbon-high', effort='high')

    with sqlite3.connect(runtime / observation.KIND / 'session-selection.sqlite3') as db:
        assert db.execute('SELECT COUNT(*) FROM selections').fetchone()[0] == 1


def test_unverified_origin_without_timestamp_or_cursor_never_overwrites_latest(setup):
    runtime, root, database, _ = setup
    cid = add(database, root, count=3)
    now = [103.0]
    observer = observation.PassiveObserver(runtime, vendor_database=database, clock=lambda: now[0])
    observer.include(cid)

    # Seed valid Carbon High at step=3, t=102.0.
    ok = observer.record_selection(
        cid,
        _statusline(cid, root, model=dict(id='gemini-4-carbon-high', effort='high')),
        observed_at=102.0,
        cursor=_cursor(cid, 3, 2),
    )
    assert ok['updated'] is True

    # Old Neon payload without observed_at or without cursor must NEVER become latest.
    old_neon = _statusline(cid, root, model=dict(id='gemini-4-neon-high', effort='high'))
    no_ts = observer.record_selection(cid, old_neon, cursor=_cursor(cid, 3, 2))
    assert no_ts['updated'] is False and no_ts['reason'] == 'selection_origin_unverified'
    no_cursor = observer.record_selection(cid, old_neon, observed_at=103.0)
    assert no_cursor['updated'] is False and no_cursor['reason'] == 'selection_origin_unverified'
    future_cursor = observer.record_selection(cid, old_neon, observed_at=103.0, cursor=_cursor(cid, 99, 98))
    assert future_cursor['updated'] is False and future_cursor['reason'] == 'selection_cursor_uncorrelated'

    # Direct store.record without observed_at also refuses instead of stamping arrival time.
    direct = observer.selections.record(
        observer.include(cid)['identity'], 'gemini-4-neon-high', 'high', _cursor(cid, 3, 2)
    )
    assert direct['updated'] is False and direct['reason'] == 'selection_origin_timestamp_required'

    # Unverified selection_reader payload during passive tick never overwrites valid Carbon High.
    bad_reader_observer = observation.PassiveObserver(
        runtime,
        vendor_database=database,
        clock=lambda: 104.0,
        selection_reader=lambda _: old_neon,
    )
    outcome = bad_reader_observer.tick()['outcomes'][0]
    assert outcome['model'] == dict(id='gemini-4-carbon-high', effort='high')


def test_workspace_identity_native_remains_compatible_with_base_run_and_refuses_fallback(
    tmp_path, monkeypatch, grant
):
    session = str(uuid.uuid4())
    exe = tmp_path / 'agy-id'; exe.write_bytes(b'synthetic-cli')
    grant['policy_version'] = 2
    child = agy_automanage.WorkspaceIdentityNative(
        exe, agy_native.executable_hash(exe), 'cfg', Path(grant['workspace']['path']), grant
    )
    monkeypatch.setattr(agy_native, 'customization_snapshot', lambda **kwargs: 'cfg')
    monkeypatch.setattr(agy_native, 'private_path', lambda _: True)
    monkeypatch.setattr(agy_native, 'process_identity', lambda pid: dict(pid=pid, birth='synthetic-birth'))
    monkeypatch.setattr(child, 'context_preflight', lambda: None)
    monkeypatch.setattr(child, 'check_session', lambda sid: dict(conversation_id=sid, idle=True))
    monkeypatch.setattr(agy_presence, 'busy', lambda sid: False)

    rows = [
        dict(event='init', conversation_id=session, init=dict(model=agy_native.MODEL, permission_mode='request-review', cwd=str(child.cwd))),
        dict(event='step_update', step_update=dict(conversation_id=session, step_index=1, state='DONE', step_type='user_input')),
        dict(event='step_update', step_update=dict(conversation_id=session, step_index=2, state='DONE', step_type='agent_response')),
        dict(event='result', result=dict(conversation_id=session, status='SUCCESS', response='WATCHDOG_IDENTITY_OK', num_turns=1)),
    ]
    raw_stdout = ('\n'.join(json.dumps(row) for row in rows) + '\n').encode('utf8')

    class FakeChild:
        pid = 5678
        returncode = 0
        def __init__(self, payload):
            self.stdin = io.BytesIO()
            self.stdout = io.BytesIO(payload)
            self.stderr = io.BytesIO(b'')
        def poll(self): return 0
        def wait(self, timeout=None): return 0

    monkeypatch.setattr(subprocess, 'Popen', lambda argv, **k: FakeChild(raw_stdout))
    result = child.run('identity handshake', session=session, before_feed=lambda _: None)
    assert result['outcome'] == 'completed' and result['coding_tools'] == []
    assert child.parse_result(raw_stdout, b'', 0, session, allow_vendor_default=False)['outcome'] == 'completed'
    with pytest.raises(AgentUnavailable, match='coding_attempt_model_not_authorized'):
        child.parse_result(raw_stdout, b'', 0, session, allow_vendor_default=True)

    # Unqualified fallback on model-pinned WorkspaceIdentityNative still refuses before Popen.
    fallback = dict(
        mode='vendor_default_fallback',
        omit_model_flags=True,
        warning=selection.WARNING_CODE,
        fallback_reason='selection_missing',
        execution_authorized=False,
    )
    monkeypatch.setattr(subprocess, 'Popen', lambda *a, **k: pytest.fail('fallback must not launch coding child'))
    with pytest.raises(AgentUnavailable, match='coding_attempt_model_not_authorized'):
        child.run('identity handshake', session=session, before_feed=lambda _: None, selection_resolution=fallback)


@pytest.mark.parametrize(
    'returned_model',
    ['auto', 'default', 'latest', 'unknown', 'gemini-auto', 'gemini-default-high',
     'gemini-latest', '', ' ', 'Gemini 4 Neon (High)', 'gemini-4-neon-high\n'],
)
def test_fallback_parse_capture_rejects_unresolved_aliases_with_precise_reason(tmp_path, returned_model):
    session = str(uuid.uuid4())
    rows = [
        dict(event='init', conversation_id=session, init=dict(model=returned_model, permission_mode='strict', cwd=str(tmp_path))),
        dict(event='step_update', step_update=dict(conversation_id=session, step_index=1, state='DONE', step_type='user_input')),
        dict(event='step_update', step_update=dict(conversation_id=session, step_index=2, state='DONE', step_type='agent_response')),
        dict(event='result', result=dict(conversation_id=session, status='SUCCESS', response='answer', num_turns=1)),
    ]
    raw = ('\n'.join(json.dumps(row) for row in rows) + '\n').encode('utf8')
    parsed = agy_native.parse_capture(raw, b'', 0, expected_session=session, cwd=tmp_path, expected_model=None, allow_vendor_default=True)
    assert parsed['outcome'] == 'uncertain'
    assert parsed['reason'] == 'native_actual_model_unavailable'
    assert parsed['automatic_retry'] is False
    assert parsed['native_protocol_verified'] is True
    assert parsed['actual_model_verified'] is False
    assert parsed['actual_model_status'] == 'unresolved'
    assert parsed['model'] is None and parsed['returned_effort'] == 'unknown'
    assert 'response' not in parsed and parsed['response_sha256'] == agy_native.sha(b'answer')
    assert parsed['stdout_sha256'] == agy_native.sha(raw)


@pytest.mark.parametrize('omit_key', [True, False])
def test_fallback_parse_capture_marks_absent_model_uncertain_with_verified_protocol(tmp_path, omit_key):
    session = str(uuid.uuid4())
    init_body = dict(permission_mode='strict', cwd=str(tmp_path))
    if not omit_key:
        init_body['model'] = None
    rows = [
        dict(event='init', conversation_id=session, init=init_body),
        dict(event='step_update', step_update=dict(conversation_id=session, step_index=23, state='DONE', step_type='user_input')),
        dict(event='step_update', step_update=dict(conversation_id=session, step_index=24, state='DONE', step_type='system_message')),
        dict(event='step_update', step_update=dict(conversation_id=session, step_index=25, state='ACTIVE', step_type='agent_response', text_delta='SYN')),
        dict(event='step_update', step_update=dict(conversation_id=session, step_index=25, state='DONE', step_type='agent_response', text_delta='TH\n')),
        dict(event='result', result=dict(conversation_id=session, status='SUCCESS', response='SYNTH\n', num_turns=9)),
    ]
    raw = ('\n'.join(json.dumps(row) for row in rows) + '\n').encode('utf8')
    parsed = agy_native.parse_capture(raw, b'', 0, expected_session=session, cwd=tmp_path, expected_model=None, allow_vendor_default=True)
    assert parsed['outcome'] == 'uncertain'
    assert parsed['reason'] == 'native_actual_model_unavailable'
    assert parsed['automatic_retry'] is False
    assert parsed['native_protocol_verified'] is True
    assert parsed['actual_model_verified'] is False
    assert parsed['actual_model_status'] == 'absent'
    assert parsed['model'] is None and parsed['returned_effort'] == 'unknown'
    assert parsed['used_vendor_default'] is True
    assert parsed['native_num_turns'] == 9
    assert parsed['native_user_step_index'] == 23 and parsed['native_response_step_index'] == 25
    assert parsed['response_sha256'] == agy_native.sha(b'SYNTH\n')
    assert 'response' not in parsed
    # Legacy explicit-model mode keeps exact native_stream_unverified without protocol-verified flag.
    legacy = agy_native.parse_capture(raw, b'', 0, expected_session=session, cwd=tmp_path, expected_model=agy_native.MODEL)
    assert legacy['outcome'] == 'uncertain' and legacy['reason'] == 'native_stream_unverified'
    assert 'native_protocol_verified' not in legacy


@pytest.mark.parametrize(
    'fault',
    ['corrupt_json', 'tool_step', 'wrong_cwd', 'wrong_session', 'wrong_permission',
     'denied_actions', 'missing_user_step', 'stderr', 'nonzero_exit'],
)
def test_fallback_absent_model_never_masks_protocol_tool_permission_or_target_failures(tmp_path, fault):
    session = str(uuid.uuid4())
    rows = [
        dict(event='init', conversation_id=session, init=dict(permission_mode='strict', cwd=str(tmp_path))),
        dict(event='step_update', step_update=dict(conversation_id=session, step_index=1, state='DONE', step_type='user_input')),
        dict(event='step_update', step_update=dict(conversation_id=session, step_index=2, state='DONE', step_type='agent_response')),
        dict(event='result', result=dict(conversation_id=session, status='SUCCESS', response='answer', num_turns=1)),
    ]
    stderr, rc, expected_session = b'', 0, session
    if fault == 'tool_step':
        rows.insert(2, dict(event='step_update', step_update=dict(conversation_id=session, step_index=3, state='DONE', step_type='tool', tool_info=dict(name='run_command'))))
    elif fault == 'wrong_cwd':
        rows[0]['init']['cwd'] = str(tmp_path / 'other')
    elif fault == 'wrong_session':
        expected_session = str(uuid.uuid4())
    elif fault == 'wrong_permission':
        rows[0]['init']['permission_mode'] = 'auto'
    elif fault == 'denied_actions':
        rows[-1]['result']['denied_actions'] = [dict(action='command')]
    elif fault == 'missing_user_step':
        rows.pop(1)
    elif fault == 'stderr':
        stderr = b'AGY_ERROR print_timeout'
    elif fault == 'nonzero_exit':
        rc = 1
    raw = b'{bad-json\n' if fault == 'corrupt_json' else ('\n'.join(json.dumps(row) for row in rows) + '\n').encode('utf8')
    parsed = agy_native.parse_capture(raw, stderr, rc, expected_session=expected_session, cwd=tmp_path, expected_model=None, allow_vendor_default=True)
    assert parsed['outcome'] == 'uncertain'
    assert parsed['reason'] != 'native_actual_model_unavailable'
    assert 'native_protocol_verified' not in parsed


@pytest.mark.parametrize(
    'returned_model,expected_effort',
    [('gemini-4-neon-high', 'high'), ('gemini-4-carbon-low', 'low'), ('gemini-2.5-pro', 'unknown')],
)
def test_fallback_parse_capture_accepts_concrete_vendor_models_with_strict_checks(
    tmp_path, returned_model, expected_effort
):
    session = str(uuid.uuid4())
    rows = [
        dict(event='init', conversation_id=session, init=dict(model=returned_model, permission_mode='strict', cwd=str(tmp_path))),
        dict(event='step_update', step_update=dict(conversation_id=session, step_index=1, state='DONE', step_type='user_input')),
        dict(event='step_update', step_update=dict(conversation_id=session, step_index=2, state='DONE', step_type='agent_response')),
        dict(event='result', result=dict(conversation_id=session, status='SUCCESS', response='answer', num_turns=1)),
    ]
    raw = ('\n'.join(json.dumps(row) for row in rows) + '\n').encode('utf8')
    parsed = agy_native.parse_capture(raw, b'', 0, expected_session=session, cwd=tmp_path, expected_model=None, allow_vendor_default=True)
    assert parsed['outcome'] == 'completed' and parsed['model'] == returned_model
    assert parsed['returned_effort'] == expected_effort and parsed['used_vendor_default'] is True
    # Exact-session and error/diagnostic checks remain strict even under vendor default fallback.
    wrong_session = agy_native.parse_capture(raw, b'', 0, expected_session=str(uuid.uuid4()), cwd=tmp_path, expected_model=None, allow_vendor_default=True)
    assert wrong_session['outcome'] == 'uncertain'
    with_stderr = agy_native.parse_capture(raw, b'AGY_ERROR print_timeout', 0, expected_session=session, cwd=tmp_path, expected_model=None, allow_vendor_default=True)
    assert with_stderr['outcome'] == 'uncertain'


def _seed_v1_database(db_path, rows, warnings=()):
    with sqlite3.connect(db_path) as db:
        db.execute('CREATE TABLE metadata(key TEXT PRIMARY KEY, value TEXT NOT NULL)')
        db.execute(
            'CREATE TABLE selections(cid TEXT PRIMARY KEY, identity_sha256 TEXT NOT NULL, '
            'model TEXT NOT NULL, effort TEXT NOT NULL, step_count INTEGER NOT NULL, '
            'last_user_step_index INTEGER NOT NULL, observed_at REAL NOT NULL, '
            'updated_at REAL NOT NULL, provenance TEXT NOT NULL, cli_version TEXT)'
        )
        db.execute('CREATE INDEX selection_lru ON selections(updated_at, cid)')
        db.execute(
            'CREATE TABLE fallback_warnings(cid TEXT PRIMARY KEY, identity_sha256 TEXT NOT NULL, '
            'state_key TEXT NOT NULL, reason TEXT NOT NULL, warned_at REAL NOT NULL)'
        )
        db.execute('CREATE INDEX fallback_warning_lru ON fallback_warnings(warned_at, cid)')
        db.execute("INSERT INTO metadata VALUES('selection_count', ?)", (str(len(rows)),))
        db.execute("INSERT INTO metadata VALUES('warning_count', ?)", (str(len(warnings)),))
        db.executemany('INSERT INTO selections VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?)', rows)
        db.executemany('INSERT INTO fallback_warnings VALUES(?, ?, ?, ?, ?)', warnings)
        db.execute('PRAGMA user_version=1')


def test_v1_selection_database_migrates_with_verified_backup_preserving_rows_warnings_and_rollback(tmp_path):
    control = tmp_path / 'control'; control.mkdir()
    db_path = control / 'session-selection.sqlite3'
    backup_path = control / selection.V1_BACKUP_NAME
    cid_1, cid_2, cid_w = str(uuid.uuid4()), str(uuid.uuid4()), str(uuid.uuid4())
    id_1, id_2, id_w = _identity(cid_1), _identity(cid_2), _identity(cid_w)
    sha_1 = agy_native.sha(json.dumps(id_1, sort_keys=True, separators=(',', ':')).encode('utf8'))
    sha_2 = agy_native.sha(json.dumps(id_2, sort_keys=True, separators=(',', ':')).encode('utf8'))
    sha_w = agy_native.sha(json.dumps(id_w, sort_keys=True, separators=(',', ':')).encode('utf8'))
    warn_key = agy_native.sha(
        json.dumps(dict(cid=cid_w, identity_sha256=sha_w, reason='selection_missing'), sort_keys=True, separators=(',', ':')).encode('utf8')
    )
    _seed_v1_database(
        db_path,
        rows=[
            (cid_1, sha_1, 'gemini-4-neon-high', 'high', 2, 1, 100.0, 100.0, 'vendor-statusline-metadata-only', '1.5.22'),
            (cid_2, sha_2, 'gemini-4-carbon-low', 'low', 4, 3, 101.0, 101.0, 'vendor-statusline-metadata-only', '1.5.22'),
        ],
        warnings=[(cid_w, sha_w, warn_key, 'selection_missing', 99.0)],
    )

    store = selection.SessionSelectionStore(control, clock=lambda: 105.0, private_check=lambda _: True)
    resolved_1 = store.resolve(id_1, now=105.0)
    resolved_2 = store.resolve(id_2, now=106.0)
    warned = store.resolve(id_w, now=106.0)
    assert resolved_1['mode'] == 'observed_latest' and resolved_1['model'] == 'gemini-4-neon-high'
    assert resolved_2['mode'] == 'observed_latest' and resolved_2['model'] == 'gemini-4-carbon-low'
    assert warned['warning'] is None and warned['warning_deduplicated'] is True

    # Live DB migrated to v2 preserving rows, warnings, and metadata counters.
    with sqlite3.connect(db_path) as db:
        assert db.execute('PRAGMA user_version').fetchone()[0] == 2
        assert db.execute('SELECT state, model, effort FROM selections WHERE cid=?', (cid_1,)).fetchone() == (
            'complete', 'gemini-4-neon-high', 'high'
        )
        assert dict(db.execute('SELECT key, value FROM metadata').fetchall()) == {
            'selection_count': '2', 'warning_count': '1'
        }
        assert db.execute('SELECT COUNT(*) FROM fallback_warnings').fetchone()[0] == 1

    # Retained backup is a readable standalone schema-1 DB with exact original state.
    assert backup_path.is_file()
    backup_bytes = backup_path.read_bytes()
    with sqlite3.connect(backup_path) as bdb:
        assert bdb.execute('PRAGMA user_version').fetchone()[0] == 1
        assert bdb.execute('PRAGMA quick_check').fetchone() == ('ok',)
        assert bdb.execute('SELECT COUNT(*) FROM selections').fetchone()[0] == 2
        assert bdb.execute('SELECT COUNT(*) FROM fallback_warnings').fetchone()[0] == 1
        assert dict(bdb.execute('SELECT key, value FROM metadata').fetchall()) == {
            'selection_count': '2', 'warning_count': '1'
        }

    # Repeated opens and updates create no duplicate backups or leftover temp files.
    restarted = selection.SessionSelectionStore(control, clock=lambda: 107.0, private_check=lambda _: True)
    assert restarted.resolve(id_1, now=107.0)['model'] == 'gemini-4-neon-high'
    assert restarted.record(id_1, 'gemini-4-carbon-high', 'high', _cursor(cid_1, 3, 2), observed_at=107.0)['updated'] is True
    backup_files = sorted(p.name for p in control.iterdir() if 'before-v2' in p.name or '.tmp.' in p.name)
    assert backup_files == [selection.V1_BACKUP_NAME]
    assert backup_path.read_bytes() == backup_bytes

    # Practical rollback: restoring backup recovers the original usable v1 state cleanly.
    rollback_dir = tmp_path / 'rollback'; rollback_dir.mkdir()
    (rollback_dir / 'session-selection.sqlite3').write_bytes(backup_bytes)
    with sqlite3.connect(rollback_dir / 'session-selection.sqlite3') as rdb:
        assert rdb.execute('PRAGMA user_version').fetchone()[0] == 1
        assert rdb.execute('SELECT model, effort FROM selections WHERE cid=?', (cid_1,)).fetchone() == (
            'gemini-4-neon-high', 'high'
        )

    # Fresh v2 database creates no unnecessary migration backup.
    fresh_dir = tmp_path / 'fresh'; fresh_dir.mkdir()
    fresh = selection.SessionSelectionStore(fresh_dir, clock=lambda: 200.0, private_check=lambda _: True)
    assert fresh.record(id_1, 'gemini-4-carbon-high', 'high', _cursor(cid_1, 1, 0), observed_at=200.0)['updated'] is True
    assert not (fresh_dir / selection.V1_BACKUP_NAME).exists()


def test_synthetic_v1_migration_backup_conflict_and_crash_faults_preserve_usable_v1(tmp_path, monkeypatch):
    # Case 1: Unknown/conflicting existing backup fails closed without overwriting backup or mutating v1 DB.
    conflict_dir = tmp_path / 'conflict'; conflict_dir.mkdir()
    db_path = conflict_dir / 'session-selection.sqlite3'
    backup_path = conflict_dir / selection.V1_BACKUP_NAME
    cid = str(uuid.uuid4())
    identity = _identity(cid)
    id_sha = agy_native.sha(json.dumps(identity, sort_keys=True, separators=(',', ':')).encode('utf8'))
    _seed_v1_database(
        db_path,
        rows=[(cid, id_sha, 'gemini-4-neon-high', 'high', 2, 1, 100.0, 100.0, 'vendor-statusline-metadata-only', '1.5.22')],
    )
    backup_path.write_bytes(b'unknown-preexisting-backup')
    with pytest.raises((AgentUnavailable, sqlite3.DatabaseError)):
        with selection.selection_database(conflict_dir, create=False, private_check=lambda _: True):
            pass
    assert backup_path.read_bytes() == b'unknown-preexisting-backup'
    with sqlite3.connect(db_path) as db:
        assert db.execute('PRAGMA user_version').fetchone()[0] == 1
        assert db.execute('SELECT model FROM selections WHERE cid=?', (cid,)).fetchone() == ('gemini-4-neon-high',)
    # Soft fallback on resolve remains nonblocking while preserving both files untouched.
    conflict_store = selection.SessionSelectionStore(conflict_dir, clock=lambda: 105.0, private_check=lambda _: True)
    fb = conflict_store.resolve(identity, now=105.0)
    assert fb['mode'] == 'vendor_default_fallback' and fb['warning'] == selection.WARNING_CODE
    assert backup_path.read_bytes() == b'unknown-preexisting-backup'

    # Case 2: Synthetic crash after backup creation (before v2 commit) leaves v1 usable and retries idempotently.
    crash_dir = tmp_path / 'crash'; crash_dir.mkdir()
    crash_db = crash_dir / 'session-selection.sqlite3'
    _seed_v1_database(
        crash_db,
        rows=[(cid, id_sha, 'gemini-4-neon-high', 'high', 2, 1, 100.0, 100.0, 'vendor-statusline-metadata-only', '1.5.22')],
    )
    original_verify = selection._verify_schema
    injected = [False]

    def fail_on_v2_verify(conn, schema):
        if schema is selection._SCHEMA_V2 and not injected[0]:
            injected[0] = True
            raise RuntimeError('synthetic_crash_before_v2_commit')
        return original_verify(conn, schema)

    monkeypatch.setattr(selection, '_verify_schema', fail_on_v2_verify)
    with pytest.raises(RuntimeError, match='synthetic_crash_before_v2_commit'):
        with selection.selection_database(crash_dir, create=False, private_check=lambda _: True):
            pass
    # Original DB rolled back cleanly to v1, and the verified v1 backup is already in place.
    with sqlite3.connect(crash_db) as db:
        assert db.execute('PRAGMA user_version').fetchone()[0] == 1
    assert (crash_dir / selection.V1_BACKUP_NAME).is_file()
    # Idempotent retry reuses the verified backup and completes v2 migration with no duplicates.
    monkeypatch.setattr(selection, '_verify_schema', original_verify)
    retry_store = selection.SessionSelectionStore(crash_dir, clock=lambda: 105.0, private_check=lambda _: True)
    assert retry_store.resolve(identity, now=105.0)['model'] == 'gemini-4-neon-high'
    with sqlite3.connect(crash_db) as db:
        assert db.execute('PRAGMA user_version').fetchone()[0] == 2
    assert sorted(p.name for p in crash_dir.iterdir() if 'before-v2' in p.name or '.tmp.' in p.name) == [
        selection.V1_BACKUP_NAME
    ]

    # Case 3: Synthetic backup fault (e.g. disk/budget error) leaves v1 intact and cleans up temp staging.
    fault_dir = tmp_path / 'fault'; fault_dir.mkdir()
    fault_db = fault_dir / 'session-selection.sqlite3'
    _seed_v1_database(
        fault_db,
        rows=[(cid, id_sha, 'gemini-4-neon-high', 'high', 2, 1, 100.0, 100.0, 'vendor-statusline-metadata-only', '1.5.22')],
    )
    monkeypatch.setattr(selection, 'MAX_V1_BACKUP_BYTES', 1)
    with pytest.raises(AgentUnavailable, match='migration_budget_exceeded'):
        with selection.selection_database(fault_dir, create=False, private_check=lambda _: True):
            pass
    with sqlite3.connect(fault_db) as db:
        assert db.execute('PRAGMA user_version').fetchone()[0] == 1
    assert not (fault_dir / selection.V1_BACKUP_NAME).exists()
    assert not list(fault_dir.glob('*.tmp.*'))
