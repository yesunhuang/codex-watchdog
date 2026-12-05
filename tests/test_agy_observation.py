"""Passive observations never request inference or grant execution authority."""
import json
from pathlib import Path
import sqlite3
import subprocess
import uuid

import pytest

from codex_watchdog import agy_observation as module, agy_catalog
from codex_watchdog.agent_dispatch import AgentUnavailable


@pytest.fixture
def setup(tmp_path, monkeypatch):
    root = tmp_path/'workspace'; root.mkdir()
    runtime = tmp_path/'runtime'; runtime.mkdir()
    database = tmp_path/'vendor.sqlite3'
    monkeypatch.setattr(module, 'private_path', lambda _: True)
    monkeypatch.setattr(agy_catalog, 'private_path', lambda _: True)
    owner = dict(host='fixture-host', user='fixture-user')
    monkeypatch.setattr(module, 'owner_identity', lambda: owner.copy())
    # Native execution/preflight/catalog is not a passive dependency.
    from codex_watchdog.agy_native import AgyNative
    def no_execution(*args, **kwargs):
        raise AssertionError('passive observation invoked native execution')
    monkeypatch.setattr(AgyNative, 'run', no_execution)
    monkeypatch.setattr(AgyNative, 'preflight', no_execution)
    monkeypatch.setattr(subprocess, 'Popen', no_execution)
    monkeypatch.setattr(subprocess, 'run', no_execution)
    monkeypatch.setattr(module, 'read_json', lambda path, limit: json.loads(Path(path).read_text('utf8')))
    with sqlite3.connect(database) as db:
        db.execute('CREATE TABLE conversation_summaries(conversation_id TEXT PRIMARY KEY,'
            'step_count INTEGER,workspace_uris TEXT,status TEXT,not_fully_idle INTEGER,killed INTEGER,'
            'last_user_input_step_index INTEGER,app_data_dir TEXT,last_modified_time TEXT,'
            'model TEXT,title TEXT,preview TEXT)')
        db.execute('CREATE INDEX idx_conversation_summaries_last_modified_time '
            'ON conversation_summaries(last_modified_time)')
    module.enable(runtime, root, 'fixture-authority', database_path=database)
    return runtime, root, database, owner


def add(database, root, *, cid=None, model='fixture-carbon', time='1', count=1):
    cid = cid or str(uuid.uuid4())
    with sqlite3.connect(database) as db:
        db.execute('INSERT INTO conversation_summaries VALUES(?,?,?,?,?,?,?,?,?,?,?,?)',
            (cid, count, json.dumps([root.as_uri()]), 'CASCADE_RUN_STATUS_IDLE', 0, 0,
             count-1, 'antigravity-cli', time, model, 'PRIVATE TITLE', 'PRIVATE RESPONSE'))
    return cid


def test_discovery_needs_no_model_catalog_executable_or_coding_grant(setup):
    runtime, root, database, _ = setup
    cid = add(database, root)
    before = database.read_bytes()
    result = module.PassiveObserver(runtime, vendor_database=database).tick()
    assert result['outcomes'][0]['identity']['conversation_id'] == cid
    assert result['outcomes'][0]['model'] is None
    assert not result['execution_authorized'] and not result['reply_enabled']
    assert 'PRIVATE' not in json.dumps(result)
    assert database.read_bytes() == before


def test_same_session_model_and_effort_changes_never_change_identity_or_consent(setup):
    runtime, root, database, _ = setup
    cid = add(database, root)
    observer = module.PassiveObserver(runtime, vendor_database=database)
    original = observer.include(cid)['identity']
    consent = (runtime/module.KIND/'consent.json').read_bytes()
    for n, model in enumerate(('fixture-neon', 'fixture-carbon', None), 2):
        with sqlite3.connect(database) as db:
            db.execute('UPDATE conversation_summaries SET model=?,last_modified_time=? WHERE conversation_id=?',
                (model, str(n), cid))
        result = observer.tick()
        assert all(item['identity'] == original for item in result['outcomes'])
    assert (runtime/module.KIND/'consent.json').read_bytes() == consent
    restarted = module.PassiveObserver(runtime, vendor_database=database)
    assert restarted.tick()['outcomes'][0]['identity'] == original


def test_distinct_sessions_in_one_workspace_remain_distinct(setup):
    runtime, root, database, _ = setup
    ids = {add(database, root) for _ in range(2)}
    result = module.PassiveObserver(runtime, vendor_database=database).tick()
    assert {item['identity']['conversation_id'] for item in result['outcomes']} == ids
    assert len({json.dumps(item['identity'], sort_keys=True) for item in result['outcomes']}) == 2


def test_wrong_owner_or_replaced_workspace_blocks_observation(setup, monkeypatch):
    runtime, root, database, owner = setup
    cid = add(database, root)
    observer = module.PassiveObserver(runtime, vendor_database=database)
    monkeypatch.setattr(module, 'owner_identity', lambda: dict(owner, user='foreign'))
    with pytest.raises(AgentUnavailable, match='consent_identity_changed'):
        observer.include(cid)
    monkeypatch.setattr(module, 'owner_identity', lambda: owner)
    old = root.with_name('retained-original'); root.rename(old); root.mkdir()
    with pytest.raises(AgentUnavailable, match='consent_identity_changed'):
        observer.tick()


def test_explicit_optout_blocks_only_this_observer_and_reenable_retains_identity(setup):
    runtime, root, database, _ = setup
    cid = add(database, root)
    observer = module.PassiveObserver(runtime, vendor_database=database)
    before = observer.include(cid)
    module.disable(runtime); module.disable(runtime)
    with pytest.raises(AgentUnavailable, match='disabled'):
        observer.tick()
    module.enable(runtime, root, 'fixture-authority', database_path=database)
    assert observer.include(cid)['identity'] == before['identity']
    with pytest.raises(AgentUnavailable, match='existing_consent_preserved'):
        module.enable(runtime, root, 'different-authority', database_path=database)


def test_empty_new_session_is_observable_but_existing_execution_lookup_stays_strict(setup):
    runtime, root, database, _ = setup
    cid = add(database, root, count=0)
    assert module.PassiveObserver(runtime, vendor_database=database).include(cid)['activity']['step_count'] == 0
    with pytest.raises(AgentUnavailable, match='metadata_invalid'):
        agy_catalog.vendor_session(cid, root, database=database)


def test_bad_parent_and_unknown_custody_do_not_starve_healthy_observation(setup):
    runtime, root, database, _ = setup
    bad, good = add(database, root), add(database, root)
    observer = module.PassiveObserver(runtime, vendor_database=database,
        custody_reader=lambda _: (_ for _ in ()).throw(AgentUnavailable('fixture-custody-unavailable')))
    observer.include(bad); observer.include(good)
    with sqlite3.connect(database) as db:
        db.execute('UPDATE conversation_summaries SET killed=1 WHERE conversation_id=?', (bad,))
    result = observer.tick(limit=2)
    healthy = [item for item in result['outcomes'] if item.get('identity', {}).get('conversation_id') == good]
    assert healthy and healthy[0]['custody_error'] == 'headless_metadata_unavailable'
    assert healthy[0]['execution_authorized'] is False


def test_bounded_rotation_survives_large_history_without_reading_bodies(setup):
    runtime, root, database, _ = setup
    ids = [add(database, root) for _ in range(9)]
    observer = module.PassiveObserver(runtime, vendor_database=database)
    for cid in ids: observer.include(cid)
    seen = set()
    for _ in range(5):
        result = observer.tick(limit=2)
        assert len(result['outcomes']) <= 4
        seen.update(item['identity']['conversation_id'] for item in result['outcomes'] if item['status'] == 'refreshed')
    assert seen == set(ids)
    with pytest.raises(ValueError): observer.tick(limit=10000)


@pytest.mark.parametrize('model', [None, {}, {'id':'fixture-carbon','effort':'medium'},
    {'id':'fixture-neon','effort':'high'}, {'id':'bad\nmodel'}, {'id':'future','effort':'unknown'}])
def test_statusline_whitelist_is_metadata_only_even_with_missing_model(setup, model):
    _, root, _, _ = setup
    cid = str(uuid.uuid4())
    raw = json.dumps(dict(conversation_id=cid, session_id=cid, cwd=str(root),
        workspace=dict(current_dir=str(root)), model=model, version='fixture-version',
        agent_state='idle', email='PRIVATE EMAIL', transcript_path='PRIVATE TRANSCRIPT',
        conversation_title='PRIVATE TITLE')).encode()
    value = module.statusline_metadata(raw, cid, root)
    assert not value['execution_authorized']
    assert 'PRIVATE' not in json.dumps(value)
    assert value['model'] is None or value['model'] == model


@pytest.mark.parametrize('field', ['conversation_id','session_id','cwd','workspace'])
def test_foreign_statusline_identity_refuses_without_mutating_session(setup, field):
    _, root, _, _ = setup
    cid = str(uuid.uuid4())
    value = dict(conversation_id=cid, session_id=cid, cwd=str(root), workspace=dict(current_dir=str(root)))
    value[field] = 'foreign' if field != 'workspace' else dict(current_dir='foreign')
    with pytest.raises(AgentUnavailable, match='identity_mismatch'):
        module.statusline_metadata(json.dumps(value).encode(), cid, root)


def test_cli_passive_dispatch_does_not_require_a_native_backend(setup, monkeypatch, capsys):
    from codex_watchdog.cli import main
    runtime, root, database, _ = setup
    cid = add(database, root)
    observer = module.PassiveObserver(runtime, vendor_database=database)
    monkeypatch.setattr(module, 'PassiveObserver', lambda _: observer)
    assert main(['--runtime', str(runtime), 'agy-observe-include', '--conversation', cid]) == 0
    value = json.loads(capsys.readouterr().out)
    assert value['identity']['conversation_id'] == cid
    assert value['execution_authorized'] is False
    assert main(['--runtime', str(runtime), 'agy-observe-run', '--once']) == 0
    assert json.loads(capsys.readouterr().out)['reply_enabled'] is False
