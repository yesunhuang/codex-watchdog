"""Synthetic unit tests for opt-in authenticated status-line callback ingestion.

All OS ancestry, catalog, and status-line fixtures in this module are synthetic
and do not claim live Windows/macOS/Linux CLI acceptance.
"""
import io
import json
from pathlib import Path
import sqlite3
import sys
from types import SimpleNamespace
import uuid

import pytest

from codex_watchdog import (
    agy_linux,
    agy_macos,
    agy_native,
    agy_observation as observation,
    agy_session_selection as selection,
    agy_statusline_ingest as ingest,
    agy_windows,
)
from codex_watchdog.agent_dispatch import AgentUnavailable
from codex_watchdog.cli import main
from test_agy_linux import CallbackReader as LinuxCallbackReader
from test_agy_macos import CID as MAC_CID, rig as mac_rig
from test_agy_observation import add, setup
from test_agy_windows import CID as WIN_CID, rig as win_rig


SYNTHETIC_CATALOG = [
    dict(modelId='gemini-4-neon-high', name='Gemini 4 Neon (High)'),
    dict(modelId='gemini-4-carbon-low', name='Gemini 4 Carbon (Low)'),
    dict(modelId='gemini-4-carbon-high', name='Gemini 4 Carbon (High)'),
]


def _auth_packet(
    cid,
    workspace,
    *,
    model=None,
    step=2,
    last=1,
    observed_at=1000.0,
    exe_sha='a' * 64,
    cli_version='1.5.22',
):
    return dict(
        activity='idle',
        callback_origin_authenticated=True,
        cli_version=cli_version,
        effective_policy_authenticated=False,
        executable_sha256=exe_sha,
        execution_authorized=False,
        model=model,
        native_cursor=dict(conversation_id=cid, step_count=step, last_user_step_index=last),
        native_writer=dict(pid=1234, birth='134408496135603996', image='approved-agy.exe'),
        observed_at=observed_at,
        provenance='authenticated-native-statusline-observation-v1',
        workspace=workspace,
    )


def test_synthetic_authenticated_display_label_switches_restart_and_attempt_plan(setup, tmp_path):
    runtime, root, database, _ = setup
    cid = add(database, root, count=5)
    consent = observation.load_consent(runtime)
    exe_sha = 'a' * 64
    catalog_path = tmp_path / 'catalog.json'
    ingest.write_model_catalog(
        catalog_path, executable_sha256=exe_sha, cli_version='1.5.22', models=SYNTHETIC_CATALOG
    )

    now = [1000.0]
    sequence = [
        (1, 0, 1000.0, 'Gemini 4 Neon (High)', 'high', 'gemini-4-neon-high'),
        (2, 1, 1001.0, 'Gemini 4 Carbon (Low)', 'low', 'gemini-4-carbon-low'),
        (3, 2, 1002.0, 'Gemini 4 Carbon (High)', 'high', 'gemini-4-carbon-high'),
    ]
    for step, last, obs, display_label, effort, expected_id in sequence:
        now[0] = obs + 0.2
        packet = _auth_packet(
            cid, consent['workspace'], model=dict(id=display_label, effort=effort),
            step=step, last=last, observed_at=obs, exe_sha=exe_sha,
        )
        receipt = ingest.ingest_authenticated_callback(
            runtime,
            packet,
            catalog_path=catalog_path,
            expected_executable_sha256=exe_sha,
            clock=lambda: now[0],
            private_check=lambda _: True,
        )
        assert receipt['status'] == 'callback_selection_ingested'
        assert receipt['catalog_status'] == 'catalog_loaded'
        assert receipt['mapping_status'] == 'catalog_mapped'
        assert receipt['selection_record']['updated'] is True
        assert receipt['selection_record']['model'] == expected_id
        assert receipt['selection_resolution']['model'] == expected_id
        assert receipt['execution_authorized'] is False
        assert receipt['effective_policy_authenticated'] is False

    # Restart PassiveObserver: latest concrete machine ID survives with 1 row and passes attempt_model_plan.
    restarted = observation.PassiveObserver(runtime, vendor_database=database, clock=lambda: now[0] + 10.0)
    restarted.include(cid)
    outcome = restarted.tick()['outcomes'][0]
    assert outcome['model'] == dict(id='gemini-4-carbon-high', effort='high')
    plan = agy_native.attempt_model_plan(outcome['model_selection'])
    assert plan['mode'] == 'observed_latest' and plan['cli_args'] == ['--model', 'gemini-4-carbon-high']

    with sqlite3.connect(runtime / observation.KIND / 'session-selection.sqlite3') as db:
        assert db.execute('SELECT COUNT(*) FROM selections').fetchone()[0] == 1


@pytest.mark.parametrize('catalog_fault', ['absent', 'ambiguous', 'unknown_label'])
def test_display_label_without_trusted_unique_catalog_never_becomes_machine_id(setup, tmp_path, catalog_fault):
    runtime, root, database, _ = setup
    cid = add(database, root, count=5)
    consent = observation.load_consent(runtime)
    exe_sha = 'b' * 64
    good_cat = tmp_path / 'good-catalog.json'
    ingest.write_model_catalog(
        good_cat, executable_sha256=exe_sha, cli_version='1.5.22', models=SYNTHETIC_CATALOG
    )

    # Seed Neon High validly first.
    seeded = ingest.ingest_authenticated_callback(
        runtime,
        _auth_packet(
            cid, consent['workspace'], model=dict(id='Gemini 4 Neon (High)', effort='high'),
            step=1, last=0, observed_at=2000.0, exe_sha=exe_sha,
        ),
        catalog_path=good_cat,
        expected_executable_sha256=exe_sha,
        clock=lambda: 2000.5,
        private_check=lambda _: True,
    )
    assert seeded['selection_resolution']['model'] == 'gemini-4-neon-high'

    # Prepare faulty/unavailable catalog for a genuinely newer Carbon display-label callback.
    cat_arg, label = None, 'Gemini 4 Carbon (Low)'
    if catalog_fault == 'wrong_sha':
        cat_arg = tmp_path / 'wrong-sha.json'
        ingest.write_model_catalog(cat_arg, executable_sha256='c' * 64, cli_version='1.5.22', models=SYNTHETIC_CATALOG)
    elif catalog_fault == 'wrong_version':
        cat_arg = tmp_path / 'wrong-ver.json'
        ingest.write_model_catalog(cat_arg, executable_sha256=exe_sha, cli_version='1.5.99', models=SYNTHETIC_CATALOG)
    elif catalog_fault == 'ambiguous':
        cat_arg = tmp_path / 'ambig.json'
        ingest.write_model_catalog(
            cat_arg,
            executable_sha256=exe_sha,
            cli_version='1.5.22',
            models=SYNTHETIC_CATALOG + [dict(modelId='gemini-4-carbon-alt-low', name='Gemini 4 Carbon (Low)')],
        )
    elif catalog_fault == 'unknown_label':
        cat_arg = good_cat
        label = 'Gemini 9 Future (Low)'

    receipt = ingest.ingest_authenticated_callback(
        runtime,
        _auth_packet(
            cid, consent['workspace'], model=dict(id=label, effort='low'),
            step=2, last=1, observed_at=2002.0, exe_sha=exe_sha,
        ),
        catalog_path=cat_arg,
        expected_executable_sha256=exe_sha,
        clock=lambda: 2002.5,
        private_check=lambda _: True,
    )
    # Prior Neon High is invalidated; display label is NEVER stored as a machine ID.
    assert receipt['selection_record']['status'] == 'invalidated'
    assert receipt['selection_resolution']['mode'] == 'vendor_default_fallback'
    assert receipt['selection_resolution']['omit_model_flags'] is True
    assert receipt['selection_resolution']['warning'] == selection.WARNING_CODE
    plan = agy_native.attempt_model_plan(receipt['selection_resolution'])
    assert plan['allow_vendor_default'] is True and plan['cli_args'] == []


def test_direct_machine_id_without_catalog_and_partial_invalidation_block_old_revival(setup):
    runtime, root, database, _ = setup
    cid = add(database, root, count=5)
    consent = observation.load_consent(runtime)
    exe_sha = 'd' * 64

    direct = ingest.ingest_authenticated_callback(
        runtime,
        _auth_packet(
            cid, consent['workspace'], model=dict(id='gemini-4-carbon-low', effort='low'),
            step=2, last=1, observed_at=3000.0, exe_sha=exe_sha,
        ),
        clock=lambda: 3000.5,
        private_check=lambda _: True,
    )
    assert direct['mapping_status'] == 'machine_id_direct'
    assert direct['selection_resolution']['model'] == 'gemini-4-carbon-low'

    # Newer partial callback (missing effort) invalidates and blocks delayed old Neon revival.
    partial = ingest.ingest_authenticated_callback(
        runtime,
        _auth_packet(
            cid, consent['workspace'], model=dict(id='gemini-4-neon-high'),
            step=3, last=2, observed_at=3002.0, exe_sha=exe_sha,
        ),
        clock=lambda: 3002.5,
        private_check=lambda _: True,
    )
    assert partial['selection_record']['status'] == 'invalidated'
    assert partial['selection_resolution']['mode'] == 'vendor_default_fallback'

    delayed = ingest.ingest_authenticated_callback(
        runtime,
        _auth_packet(
            cid, consent['workspace'], model=dict(id='gemini-4-carbon-low', effort='low'),
            step=2, last=1, observed_at=3001.0, exe_sha=exe_sha,
        ),
        clock=lambda: 3003.0,
        private_check=lambda _: True,
    )
    assert delayed['selection_record']['updated'] is False
    assert delayed['selection_record']['reason'] == 'selection_cursor_rollback'


@pytest.mark.parametrize(
    'fault',
    ['stale_archived', 'future_ts', 'unauthenticated', 'wrong_provenance',
     'exec_authorized_true', 'wrong_workspace', 'foreign_owner', 'disabled_consent'],
)
def test_stale_archived_and_foreign_authenticated_callbacks_refuse_without_poisoning_valid_state(
    setup, monkeypatch, fault
):
    runtime, root, database, owner = setup
    cid = add(database, root, count=5)
    consent = observation.load_consent(runtime)
    exe_sha = 'e' * 64

    # Seed valid Carbon High at t=4000.
    ingest.ingest_authenticated_callback(
        runtime,
        _auth_packet(
            cid, consent['workspace'], model=dict(id='gemini-4-carbon-high', effort='high'),
            step=4, last=3, observed_at=4000.0, exe_sha=exe_sha,
        ),
        clock=lambda: 4000.5,
        private_check=lambda _: True,
    )

    packet = _auth_packet(
        cid, consent['workspace'], model=dict(id='gemini-4-neon-high', effort='high'),
        step=5, last=4, observed_at=4005.0, exe_sha=exe_sha,
    )
    now = 4006.0
    if fault == 'stale_archived':
        packet['observed_at'] = 3900.0  # e.g., copied old D642 packet
    elif fault == 'future_ts':
        packet['observed_at'] = 4020.0
    elif fault == 'unauthenticated':
        packet['callback_origin_authenticated'] = False
    elif fault == 'wrong_provenance':
        packet['provenance'] = 'unverified-local-file'
    elif fault == 'exec_authorized_true':
        packet['execution_authorized'] = True
    elif fault == 'wrong_workspace':
        packet['workspace'] = dict(consent['workspace'], identity='0' * 64)
    elif fault == 'wrong_exe_sha':
        packet['executable_sha256'] = 'f' * 64
    elif fault == 'foreign_owner':
        monkeypatch.setattr(observation, 'owner_identity', lambda: dict(owner, user='foreign'))
    else:
        observation.disable(runtime)

    with pytest.raises(AgentUnavailable):
        ingest.ingest_authenticated_callback(
            runtime,
            packet,
            expected_executable_sha256=exe_sha,
            clock=lambda: now,
            private_check=lambda _: True,
        )

    # Restore owner/consent to verify valid Carbon High was NEVER overwritten.
    if fault == 'foreign_owner':
        monkeypatch.setattr(observation, 'owner_identity', lambda: owner)
    elif fault == 'disabled_consent':
        observation.enable(runtime, root, 'fixture-authority', database_path=database)
    store = selection.SessionSelectionStore(runtime / observation.KIND, clock=lambda: now, private_check=lambda _: True)
    resolved = store.resolve(observation.session_identity(consent, cid), now=now)
    assert resolved['mode'] == 'observed_latest' and resolved['model'] == 'gemini-4-carbon-high'


def test_unsupported_platform_callback_origin_refuses_while_passive_works(
    setup, monkeypatch, tmp_path
):
    runtime, root, database, _ = setup
    cid = add(database, root, count=1)
    exe = tmp_path / 'agy'; exe.write_bytes(b'synthetic')
    monkeypatch.setattr(ingest.sys, 'platform', 'freebsd14')
    with pytest.raises(AgentUnavailable, match='callback_origin_platform_unsupported'):
        ingest.ingest_statusline_callback(
            runtime, b'{}', cid, exe, expected_sha256='a' * 64, database=database
        )
    # Passive observation and soft default fallback remain completely usable.
    outcome = observation.PassiveObserver(runtime, vendor_database=database).include(cid)
    assert outcome['identity']['conversation_id'] == cid
    assert outcome['model_selection']['mode'] == 'vendor_default_fallback'


def test_synthetic_linux_callback_bridge_a664_shell_and_cli_entrypoint(
    setup, monkeypatch, capsys, tmp_path
):
    fx_root = tmp_path / 'linux-fx'; fx_root.mkdir()
    fx = LinuxCallbackReader(fx_root, shape='shell')
    linux_runtime = tmp_path / 'linux-runtime'; linux_runtime.mkdir()
    linux_db = tmp_path / 'linux-vendor.sqlite3'
    with sqlite3.connect(linux_db) as db:
        db.execute(
            'CREATE TABLE conversation_summaries(conversation_id TEXT PRIMARY KEY,'
            'step_count INTEGER,workspace_uris TEXT,status TEXT,not_fully_idle INTEGER,killed INTEGER,'
            'last_user_input_step_index INTEGER,app_data_dir TEXT,last_modified_time TEXT,'
            'model TEXT,title TEXT,preview TEXT)'
        )
        db.execute(
            'CREATE INDEX idx_conversation_summaries_last_modified_time '
            'ON conversation_summaries(last_modified_time)'
        )
    add(linux_db, fx.cwd, cid=fx.session, count=8)
    monkeypatch.setattr(observation, 'private_path', lambda _: True)
    monkeypatch.setattr(ingest, 'private_path', lambda _: True)
    observation.enable(linux_runtime, fx.cwd, 'linux-authority', database_path=linux_db)
    consent = observation.load_consent(linux_runtime)
    fx.ws_identity = dict(consent['workspace'])

    cat_path = tmp_path / 'linux-catalog.json'
    ingest.write_model_catalog(
        cat_path, executable_sha256=fx.digest_value, cli_version='1.5.24', models=SYNTHETIC_CATALOG
    )

    # Exercise real agy_linux.authenticate_callback through synthetic A664 /bin/sh reader.
    authenticated_packet = agy_linux.authenticate_callback(
        fx.payload,
        fx.session,
        fx.cwd,
        fx.executable,
        expected_sha256=fx.digest_value,
        database=linux_db,
        home=fx.home,
        reader=fx,
        callback_pid=fx.cb_pid,
    )
    assert authenticated_packet['platform'] == 'linux'
    assert authenticated_packet['callback_origin_authenticated'] is True
    assert authenticated_packet['callback_system_shell_verified'] is True
    assert authenticated_packet['callback_frozen_bootloader_verified'] is False
    assert authenticated_packet['execution_authorized'] is False

    monkeypatch.setattr(ingest.sys, 'platform', 'linux')
    monkeypatch.setattr(agy_linux, 'authenticate_callback', lambda *a, **k: authenticated_packet)
    monkeypatch.setattr(sys, 'stdin', SimpleNamespace(buffer=io.BytesIO(fx.payload)))
    code = main([
        '--runtime', str(linux_runtime),
        'agy-observe-statusline',
        '--conversation', fx.session,
        '--executable', str(fx.executable),
        '--catalog', str(cat_path),
        '--vendor-db', str(linux_db),
    ])
    assert code == 0
    out = json.loads(capsys.readouterr().out)
    assert out['status'] == 'callback_selection_ingested'
    assert out['mapping_status'] == 'catalog_mapped'
    assert out['selection_resolution']['model'] == 'gemini-4-carbon-high'
    assert out['selection_resolution']['effort'] == 'high'
    assert out['execution_authorized'] is False
    assert out['effective_policy_authenticated'] is False
    with sqlite3.connect(linux_runtime / observation.KIND / 'session-selection.sqlite3') as db:
        assert db.execute('SELECT COUNT(*) FROM selections').fetchone()[0] == 1


def test_synthetic_macos_callback_bridge_direct_parent_and_cli_entrypoint(
    setup, mac_rig, monkeypatch, capsys, tmp_path
):
    mac_runtime = tmp_path / 'mac-runtime'; mac_runtime.mkdir()
    mac_db = tmp_path / 'mac-vendor.sqlite3'
    with sqlite3.connect(mac_db) as db:
        db.execute(
            'CREATE TABLE conversation_summaries(conversation_id TEXT PRIMARY KEY,'
            'step_count INTEGER,workspace_uris TEXT,status TEXT,not_fully_idle INTEGER,killed INTEGER,'
            'last_user_input_step_index INTEGER,app_data_dir TEXT,last_modified_time TEXT,'
            'model TEXT,title TEXT,preview TEXT)'
        )
        db.execute(
            'CREATE INDEX idx_conversation_summaries_last_modified_time '
            'ON conversation_summaries(last_modified_time)'
        )
    add(mac_db, mac_rig.workspace, cid=MAC_CID, count=8)
    monkeypatch.setattr(observation, 'private_path', lambda _: True)
    monkeypatch.setattr(ingest, 'private_path', lambda _: True)
    observation.enable(mac_runtime, mac_rig.workspace, 'mac-authority', database_path=mac_db)
    exe_sha = agy_native.executable_hash(mac_rig.executable)
    cat_path = tmp_path / 'mac-catalog.json'
    ingest.write_model_catalog(
        cat_path, executable_sha256=exe_sha, cli_version='1.5.24', models=SYNTHETIC_CATALOG
    )

    callback_pid = 87227
    native_pid = mac_rig.process['pid']
    cb_image = str(Path(sys.executable).resolve())
    child_snap = dict(
        pid=callback_pid,
        birth='darwin:123456:223456',
        uid=mac_rig.process['uid'],
        image=cb_image,
        image_identity=[1, 2, mac_rig.process['uid'], 0o100755, 10, 1, 1],
        cwd=str(mac_rig.workspace),
        cwd_identity=list(mac_rig.process['cwd_identity']),
    )
    reader = SimpleNamespace(
        native_owner=lambda cid, ws, exe, expected=None: mac_rig.call(expected=expected),
        process_snapshot=lambda pid: dict(child_snap) if pid == callback_pid else dict(mac_rig.process),
        parent_pid=lambda pid: native_pid if pid == callback_pid else 1,
        vendor_session=lambda cid, ws, database=None, allow_empty=True: dict(
            conversation_id=cid, step_count=8, last_user_step_index=5
        ),
        executable_hash=lambda exe: exe_sha,
    )
    raw_payload = json.dumps(
        dict(
            conversation_id=MAC_CID,
            session_id=MAC_CID,
            cwd=str(mac_rig.workspace),
            workspace=dict(current_dir=str(mac_rig.workspace)),
            model=dict(id='Gemini 4 Neon (High)', display_name='Gemini 4 Neon (High)', effort='high'),
            version='1.5.24',
            agent_state='idle',
        )
    ).encode('utf8')

    # Exercise real agy_macos.authenticate_callback through synthetic C661 direct-parent reader.
    authenticated_packet = agy_macos.authenticate_callback(
        raw_payload,
        MAC_CID,
        mac_rig.workspace,
        mac_rig.executable,
        expected_sha256=exe_sha,
        database=mac_db,
        reader=reader,
        callback_pid=callback_pid,
        stdin_is_pipe=lambda: True,
    )
    assert authenticated_packet['platform'] == 'darwin'
    assert authenticated_packet['callback_origin_authenticated'] is True
    assert authenticated_packet['callback_frozen_bootloader_verified'] is False
    assert authenticated_packet['execution_authorized'] is False

    monkeypatch.setattr(ingest.sys, 'platform', 'darwin')
    monkeypatch.setattr(agy_macos, 'authenticate_callback', lambda *a, **k: authenticated_packet)
    monkeypatch.setattr(sys, 'stdin', SimpleNamespace(buffer=io.BytesIO(raw_payload)))
    code = main([
        '--runtime', str(mac_runtime),
        'agy-observe-statusline',
        '--conversation', MAC_CID,
        '--executable', str(mac_rig.executable),
        '--catalog', str(cat_path),
        '--vendor-db', str(mac_db),
    ])
    assert code == 0
    out = json.loads(capsys.readouterr().out)
    assert out['status'] == 'callback_selection_ingested'
    assert out['mapping_status'] == 'catalog_mapped'
    assert out['selection_resolution']['model'] == 'gemini-4-neon-high'
    assert out['selection_resolution']['effort'] == 'high'
    assert out['execution_authorized'] is False
    assert out['effective_policy_authenticated'] is False


def test_cli_agy_observe_statusline_entrypoint_and_windows_auth_bridge(setup, win_rig, monkeypatch, capsys, tmp_path):
    runtime, root, database, _ = setup
    # Align consent workspace with win_rig workspace for an end-to-end synthetic Windows bridge check.
    win_runtime = tmp_path / 'win-runtime'; win_runtime.mkdir()
    win_db = tmp_path / 'win-vendor.sqlite3'
    with sqlite3.connect(win_db) as db:
        db.execute(
            'CREATE TABLE conversation_summaries(conversation_id TEXT PRIMARY KEY,'
            'step_count INTEGER,workspace_uris TEXT,status TEXT,not_fully_idle INTEGER,killed INTEGER,'
            'last_user_input_step_index INTEGER,app_data_dir TEXT,last_modified_time TEXT,'
            'model TEXT,title TEXT,preview TEXT)'
        )
        db.execute(
            'CREATE INDEX idx_conversation_summaries_last_modified_time '
            'ON conversation_summaries(last_modified_time)'
        )
    add(win_db, win_rig.workspace, cid=WIN_CID, count=1)
    observation.enable(win_runtime, win_rig.workspace, 'win-authority', database_path=win_db)
    exe_sha = agy_windows.executable_hash(win_rig.executable)
    cat_path = tmp_path / 'win-catalog.json'
    ingest.write_model_catalog(
        cat_path, executable_sha256=exe_sha, cli_version='fixture', models=SYNTHETIC_CATALOG
    )

    # Run real agy_windows.authenticate_callback through win_rig's synthetic OS ancestry/pipe peer.
    authenticated_packet = win_rig.callback()
    monkeypatch.setattr(ingest, 'private_path', lambda _: True)
    monkeypatch.setattr(ingest.sys, 'platform', 'win32')
    monkeypatch.setattr(agy_windows, 'authenticate_callback', lambda *a, **k: authenticated_packet)

    raw_payload = json.dumps(
        dict(
            conversation_id=WIN_CID,
            cwd=str(win_rig.workspace),
            workspace=dict(current_dir=str(win_rig.workspace)),
            model=dict(id='Gemini 4 Carbon (Low)', effort='low'),
            version='fixture',
            agent_state='idle',
        )
    ).encode('utf8')
    monkeypatch.setattr(sys, 'stdin', SimpleNamespace(buffer=io.BytesIO(raw_payload)))
    code = main([
        '--runtime', str(win_runtime),
        'agy-observe-statusline',
        '--conversation', WIN_CID,
        '--executable', str(win_rig.executable),
        '--catalog', str(cat_path),
        '--vendor-db', str(win_db),
    ])
    assert code == 0
    out = json.loads(capsys.readouterr().out)
    assert out['status'] == 'callback_selection_ingested'
    assert out['selection_resolution']['model'] == 'gemini-4-carbon-low'
    assert out['selection_resolution']['effort'] == 'low'
    assert out['execution_authorized'] is False

    # Empty or oversized stdin refuses cleanly with exit code 1.
    monkeypatch.setattr(sys, 'stdin', SimpleNamespace(buffer=io.BytesIO(b'')))
    assert main([
        '--runtime', str(win_runtime),
        'agy-observe-statusline',
        '--conversation', WIN_CID,
        '--executable', str(win_rig.executable),
    ]) == 1
    refused = json.loads(capsys.readouterr().out)
    assert refused['status'] == 'refused' and refused['reason'] == 'headless_observer_callback_payload_budget'

    # Unsupported platform via CLI reports explicit platform unsupported code.
    monkeypatch.setattr(ingest.sys, 'platform', 'freebsd14')
    monkeypatch.setattr(sys, 'stdin', SimpleNamespace(buffer=io.BytesIO(raw_payload)))
    assert main([
        '--runtime', str(win_runtime),
        'agy-observe-statusline',
        '--conversation', WIN_CID,
        '--executable', str(win_rig.executable),
    ]) == 1
    unsupported_out = json.loads(capsys.readouterr().out)
    assert unsupported_out['status'] == 'refused'
    assert unsupported_out['reason'] == 'headless_observer_callback_origin_platform_unsupported'


@pytest.mark.parametrize('metadata',[{}, {'executable_sha256':'obsolete','cli_version':'different'},
    {'executable_sha256':None,'cli_version':None}])
def test_legacy_catalog_metadata_does_not_pin_current_authenticated_callback(setup,tmp_path,metadata):
    runtime,root,database,_=setup;cid=add(database,root,count=5)
    consent=observation.load_consent(runtime);catalog_path=tmp_path/'catalog.json'
    legacy=dict(schema_version=1,source='agy-models',models=SYNTHETIC_CATALOG,**metadata)
    catalog_path.write_text(json.dumps(legacy),encoding='utf-8')
    packet=_auth_packet(cid,consent['workspace'],model={'id':'Gemini 4 Carbon (High)','effort':'high'})
    packet.pop('executable_sha256');packet.pop('cli_version')
    result=ingest.ingest_authenticated_callback(runtime,packet,catalog_path=catalog_path,
        expected_executable_sha256='stale expected executable',clock=lambda:1000.5,private_check=lambda _:True)
    assert result['conversation_id']==cid and result['mapping_status']=='catalog_mapped'
    assert result['selection_resolution']['model']=='gemini-4-carbon-high'
    assert result['execution_authorized'] is False


def test_new_catalog_has_no_executable_or_version_content_pins(tmp_path):
    path=tmp_path/'catalog.json';ingest.write_model_catalog(path,models=SYNTHETIC_CATALOG)
    value=json.loads(path.read_text('utf-8'))
    assert value==dict(schema_version=2,source='agy-models',models=SYNTHETIC_CATALOG)
    assert ingest.load_model_catalog(path,private_check=lambda _:True)==SYNTHETIC_CATALOG
