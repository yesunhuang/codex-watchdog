"""Focused synthetic tests for the existing-native qualification profile and CAS migration.

All native CLI streams, host artifacts, and Slack APIs here are synthetic/mocked
source checks only and do NOT substitute for Mac host broker application or live
native/Slack acceptance.
"""
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import time
from types import SimpleNamespace
import uuid

import pytest

from codex_watchdog import (
    agy_automanage as auto,
    agy_catalog as catalog,
    agy_existing_native as existing_native,
    agy_headless,
    agy_native,
    agy_presence,
    agy_presentation as view,
    agy_workspace_authority as authority,
)
from codex_watchdog.agent_dispatch import AgentDispatcher, AgentUnavailable
from codex_watchdog.cli import main
from codex_watchdog.notifications import NotificationConfig
from codex_watchdog.remote_ssh import RemoteSshAdapter
from codex_watchdog.session_routes import SessionRoutes
from codex_watchdog.slack_poll import SlackPollingThreadStore
from codex_watchdog.slack_relay import SlackReplyRelay
from codex_watchdog.storage import FileLock, StoreBusyError
from test_agy_canonical_text_lifecycle import (
    RealSlackSendNotifier,
    _enable_text_fixture,
    canonical_env,
)
from test_agy_external_output import _install_fake_popen, _stream_payload
from test_agy_observation import add


def _stream_request_review(cid, cwd, model, response, *, init_effort=None, include_tool=False):
    init_body = dict(model=model, permission_mode='request-review', cwd=str(cwd))
    if init_effort is not None:
        init_body['effort'] = init_effort
    events = [
        dict(event='init', conversation_id=cid, init=init_body),
        dict(event='step_update', step_update=dict(conversation_id=cid, step_type='user_input', state='DONE', step_index=1)),
    ]
    if include_tool:
        events.append(
            dict(
                event='step_update',
                step_update=dict(
                    conversation_id=cid,
                    step_type='agent_response',
                    state='ACTIVE',
                    step_index=2,
                    tool_info=dict(name='command', status='DONE'),
                ),
            )
        )
    events.extend([
        dict(event='step_update', step_update=dict(conversation_id=cid, step_type='agent_response', state='DONE', step_index=3)),
        dict(event='result', result=dict(conversation_id=cid, status='SUCCESS', num_turns=1, response=response)),
    ])
    return ('\n'.join(json.dumps(row) for row in events) + '\n').encode('utf-8')


def _make_qualification_bundle(
    env,
    cid,
    *,
    exe=None,
    model='gemini-4-carbon-high',
    effort='high',
    applied=True,
    status='HOST_QUALIFIED',
    checks_override=None,
    extra_qual_keys=None,
    policy_override=None,
):
    host_dir = env.root / ('host-' + uuid.uuid4().hex[:8])
    host_dir.mkdir(parents=True, exist_ok=True)
    exe_path = env.exe if exe is None else exe
    exe_sha = agy_native.executable_hash(exe_path)
    ws_id = catalog.directory_identity(env.workspace)
    ctx_sha = existing_native.workspace_context_snapshot(env.workspace)
    owner = agy_headless.owner_identity()

    predecessor = host_dir / 'old-identity.json'
    predecessor.write_text(json.dumps(dict(sid=cid, model=model, cwd=str(env.workspace))), encoding='utf-8')
    pred_sha = agy_native.sha(predecessor.read_bytes())

    reader = host_dir / 'qualification-reader.py'
    reader.write_text('# synthetic pinned host reader\n', encoding='utf-8')
    service = host_dir / 'service.py'
    service.write_text('# synthetic pinned host service\n', encoding='utf-8')
    postimage_artifacts = {
        str(reader.resolve()): agy_native.sha(reader.read_bytes()),
        str(service.resolve()): agy_native.sha(service.read_bytes()),
    }

    policy = dict(
        agentMode='',
        allowNonWorkspaceAccess=False,
        enableTerminalSandbox=True,
        permissions=dict(allow=[], ask=[], deny=['write_file(/example/protected)']),
        toolPermission='request-review',
        useG1Credits=False,
    )
    if policy_override:
        policy.update(policy_override)
    policy_sha = agy_native.sha(existing_native.encoded(policy).encode('utf-8'))

    qual_id = str(uuid.uuid4())
    catalog_entry = f'{model}\tGemini 4 Carbon ({effort.title()})'
    catalog_sha = agy_native.sha(catalog_entry.encode('utf-8'))
    qual = dict(
        schema_version=1,
        qualification_id=qual_id,
        status='QUALIFIED_SPEC',
        owner=owner,
        conversation_id=cid,
        workspace_identity=ws_id,
        workspace_context_sha256=ctx_sha,
        executable=str(exe_path.resolve()),
        executable_sha256=exe_sha,
        configuration_sha256=env.cfg_sha,
        predecessor=dict(path=str(predecessor.resolve()), sha256=pred_sha),
        model=model,
        effort=effort,
        effort_encoding='model-id',
        model_catalog_entry=catalog_entry,
        model_catalog_sha256=catalog_sha,
        native_profile=dict(
            schema_version=1,
            expected_permission_mode='request-review',
            sandbox=True,
            effort_encoding='model-id',
            policy=policy,
            policy_sha256=policy_sha,
        ),
        authorization_reference='owner-existing-native-synthetic',
        prepared_at='2026-12-05T00:00:00Z',
    )
    if extra_qual_keys:
        qual.update(extra_qual_keys)
    qual_path = host_dir / 'qualification-v1.json'
    qual_path.write_text(json.dumps(qual, indent=2, sort_keys=True) + '\n', encoding='utf-8')
    qual_sha = agy_native.sha(qual_path.read_bytes())

    checks = dict(
        exact_native_preflight=True,
        signed_image=True,
        native_FLOCK_free=True,
        routine_policy_unchanged=True,
        broker_guard_source_unchanged=True,
        postimage_readback=True,
        canonical_migration=False,
    )
    if checks_override:
        checks.update(checks_override)

    app = dict(
        schema_version=1,
        qualification_id=qual_id,
        applied=applied,
        status=status,
        owner=owner,
        conversation_id=cid,
        workspace_identity=ws_id,
        workspace_context_sha256=ctx_sha,
        executable=str(exe_path.resolve()),
        executable_sha256=exe_sha,
        configuration_sha256=env.cfg_sha,
        qualification_path=str(qual_path.resolve()),
        qualification_sha256=qual_sha,
        predecessor=dict(path=str(predecessor.resolve()), sha256=pred_sha),
        postimage_artifacts=postimage_artifacts,
        actual_checks=checks,
        model=model,
        effort=effort,
        effort_encoding='model-id',
        model_catalog_entry=catalog_entry,
        model_catalog_sha256=catalog_sha,
        authorization_reference='owner-existing-native-synthetic',
        applied_at='2026-12-05T00:01:00Z',
        native_attempts=0,
    )
    app_path = host_dir / 'application-receipt-v1.json'
    app_path.write_text(json.dumps(app, indent=2, sort_keys=True) + '\n', encoding='utf-8')
    app_sha = agy_native.sha(app_path.read_bytes())

    return SimpleNamespace(
        host_dir=host_dir,
        qual_path=qual_path,
        qual_sha=qual_sha,
        app_path=app_path,
        app_sha=app_sha,
        predecessor=predecessor,
        reader=reader,
        service=service,
        policy=policy,
        policy_sha=policy_sha,
        exe_path=exe_path,
        exe_sha=exe_sha,
    )


def _enroll_strict_existing(env, cid, monkeypatch, *, model='gemini-4-carbon-high', effort='high'):
    add(env.db_path, env.workspace, cid=cid, count=3, time='2026-12-05T00:00:05Z')
    _enable_text_fixture(env)
    _install_fake_popen(
        monkeypatch,
        lambda argv, kw: (_stream_payload(cid, env.workspace, model, 'Initial strict ACK'), b'', 0),
    )
    notifiers = []

    def make_notifier(backend):
        n = RealSlackSendNotifier(backend.runtime, env.slack_api)
        notifiers.append(n)
        return n

    monkeypatch.setattr(auto, '_canonical_notifier', make_notifier)
    rec = auto.launch_managed_session(
        env.control,
        request_id=str(uuid.uuid4()),
        prompt='Initial enroll',
        model=model,
        effort=effort,
        conversation=cid,
        vendor_database=env.db_path,
        provider_api=env.slack_api,
    )
    return rec, notifiers[0]


@pytest.fixture
def qualified_env(canonical_env, monkeypatch):
    monkeypatch.setattr(existing_native, 'private_path', lambda p: True)
    return canonical_env


def test_existing_native_closed_schema_rejects_unapplied_templates_unknown_keys_and_drift(qualified_env):
    env = qualified_env
    cid = str(uuid.uuid4())
    ctx_sha = existing_native.workspace_context_snapshot(env.workspace)

    # 1. Valid HOST_QUALIFIED input with canonical_migration=False succeeds (no circular requirement).
    good = _make_qualification_bundle(env, cid)
    loaded = existing_native.load_completed_application(
        qualification_file=good.qual_path,
        qualification_sha256=good.qual_sha,
        application_file=good.app_path,
        application_sha256=good.app_sha,
        conversation_id=cid,
        workspace=env.workspace,
        executable=env.exe,
        executable_sha256=env.exe_sha,
        configuration_sha256=env.cfg_sha,
        workspace_context_sha256=ctx_sha,
    )
    assert loaded['model'] == 'gemini-4-carbon-high' and loaded['effort_encoding'] == 'model-id'

    # 2. Unapplied template fails closed before claim.
    tpl = _make_qualification_bundle(env, cid, applied=False, status='TEMPLATE_NOT_EXECUTED')
    with pytest.raises(AgentUnavailable, match='application_not_qualified'):
        existing_native.load_completed_application(
            qualification_file=tpl.qual_path,
            qualification_sha256=tpl.qual_sha,
            application_file=tpl.app_path,
            application_sha256=tpl.app_sha,
            conversation_id=cid,
            workspace=env.workspace,
            executable=env.exe,
            executable_sha256=env.exe_sha,
            configuration_sha256=env.cfg_sha,
            workspace_context_sha256=ctx_sha,
        )

    # 3. Incomplete host check fails closed.
    bad_check = _make_qualification_bundle(env, cid, checks_override=dict(signed_image=False))
    with pytest.raises(AgentUnavailable, match='host_checks_incomplete'):
        existing_native.load_completed_application(
            qualification_file=bad_check.qual_path,
            qualification_sha256=bad_check.qual_sha,
            application_file=bad_check.app_path,
            application_sha256=bad_check.app_sha,
            conversation_id=cid,
            workspace=env.workspace,
            executable=env.exe,
            executable_sha256=env.exe_sha,
            configuration_sha256=env.cfg_sha,
            workspace_context_sha256=ctx_sha,
        )

    # 4. Unknown keys and paid-overage policy fail closed.
    unknown_key = _make_qualification_bundle(env, cid, extra_qual_keys=dict(extra_argv=['--unsafe']))
    with pytest.raises(AgentUnavailable, match='schema_unknown_keys'):
        existing_native.load_completed_application(
            qualification_file=unknown_key.qual_path,
            qualification_sha256=unknown_key.qual_sha,
            application_file=unknown_key.app_path,
            application_sha256=unknown_key.app_sha,
            conversation_id=cid,
            workspace=env.workspace,
            executable=env.exe,
            executable_sha256=env.exe_sha,
            configuration_sha256=env.cfg_sha,
            workspace_context_sha256=ctx_sha,
        )

    paid = _make_qualification_bundle(env, cid, policy_override=dict(useG1Credits=True))
    with pytest.raises(AgentUnavailable, match='policy_invalid'):
        existing_native.load_completed_application(
            qualification_file=paid.qual_path,
            qualification_sha256=paid.qual_sha,
            application_file=paid.app_path,
            application_sha256=paid.app_sha,
            conversation_id=cid,
            workspace=env.workspace,
            executable=env.exe,
            executable_sha256=env.exe_sha,
            configuration_sha256=env.cfg_sha,
            workspace_context_sha256=ctx_sha,
        )

    # 5. Wrong UUID and drifted host artifact fail closed.
    with pytest.raises(AgentUnavailable, match='identity_mismatch'):
        existing_native.load_completed_application(
            qualification_file=good.qual_path,
            qualification_sha256=good.qual_sha,
            application_file=good.app_path,
            application_sha256=good.app_sha,
            conversation_id=str(uuid.uuid4()),
            workspace=env.workspace,
            executable=env.exe,
            executable_sha256=env.exe_sha,
            configuration_sha256=env.cfg_sha,
            workspace_context_sha256=ctx_sha,
        )
    good.service.write_text('# mutated postimage\n', encoding='utf-8')
    with pytest.raises(AgentUnavailable, match='artifact_untrusted'):
        existing_native.load_completed_application(
            qualification_file=good.qual_path,
            qualification_sha256=good.qual_sha,
            application_file=good.app_path,
            application_sha256=good.app_sha,
            conversation_id=cid,
            workspace=env.workspace,
            executable=env.exe,
            executable_sha256=env.exe_sha,
            configuration_sha256=env.cfg_sha,
            workspace_context_sha256=ctx_sha,
        )

    # 6. Oversized pinned file (>65536 bytes) fails closed.
    oversized = env.root / 'oversized.json'
    oversized.write_bytes(b' ' * (existing_native.MAX_PINNED_BYTES + 1))
    with pytest.raises(AgentUnavailable, match='artifact_untrusted'):
        existing_native._read_pinned_bytes(oversized, agy_native.sha(oversized.read_bytes()))


def test_existing_native_in_place_migration_preserves_identity_history_and_executes_canonical_roundtrip(
    qualified_env, monkeypatch, capsys
):
    env = qualified_env
    cid = str(uuid.uuid4())
    rec, first_notifier = _enroll_strict_existing(env, cid, monkeypatch)
    target_runtime = Path(rec['runtime'])
    old_backend = agy_headless.HeadlessBackend(target_runtime)
    old_backend.native.vendor_database = env.db_path
    old_generation = old_backend.target.owner_generation

    # Seed a historical terminal 'uncertain' row in FIFO to prove historical uncertainty never blocks migration.
    hist_id = str(uuid.uuid4())
    assert old_backend.queue.enqueue(hist_id, 'Old uncertain turn', 'slack_reply') == 'enqueued'
    taken = old_backend.queue.take()
    old_backend.queue.finish(taken, dict(outcome='uncertain', reason='historical_preserved', automatic_retry=False))
    assert old_backend.queue.summary() == {'completed': 1, 'uncertain': 1}

    # Add an unrelated sibling row in the shared catalog DB to prove migration preserves unrelated rows.
    sibling_key = 'f' * 64
    sibling_val = '{"unrelated":"preserved"}'
    with sqlite3.connect(str(catalog.registry_path())) as db:
        db.execute('INSERT INTO targets VALUES (?,?)', (sibling_key, sibling_val))

    # Prepare a NEW installed executable binary to test owner-authorized binary re-pinning!
    new_exe = env.root / 'agy-v1.5.25.exe'
    new_exe.write_bytes(b'MZ-re-pinned-signed-agy-1.5.25')
    bundle = _make_qualification_bundle(env, cid, exe=new_exe)

    # Migration refuses while control is enabled!
    with pytest.raises(AgentUnavailable, match='requires_paused_control'):
        existing_native.qualify_existing_session(
            env.control,
            conversation=cid,
            qualification_file=bundle.qual_path,
            qualification_sha256=bundle.qual_sha,
            application_file=bundle.app_path,
            application_sha256=bundle.app_sha,
            executable=new_exe,
            vendor_database=env.db_path,
        )

    # Pause control, then verify live-worker and queued-work fences fail closed before mutation.
    authority.disable(env.control)
    with FileLock(old_backend.directory / 'worker.lock'):
        with pytest.raises(StoreBusyError):
            existing_native.qualify_existing_session(
                env.control,
                conversation=cid,
                qualification_file=bundle.qual_path,
                qualification_sha256=bundle.qual_sha,
                application_file=bundle.app_path,
                application_sha256=bundle.app_sha,
                executable=new_exe,
                vendor_database=env.db_path,
            )
    # Simulate active queued work blocking migration, then clear it via execution after re-enabling?
    # Better: enqueue on paused control, assert refusal, then verify we do not mutate consent/binding!
    queued_id = str(uuid.uuid4())
    assert old_backend.queue.enqueue(queued_id, 'Pending queued input', 'slack_reply') == 'enqueued'
    with pytest.raises(AgentUnavailable, match='requires_no_queued_work'):
        existing_native.qualify_existing_session(
            env.control,
            conversation=cid,
            qualification_file=bundle.qual_path,
            qualification_sha256=bundle.qual_sha,
            application_file=bundle.app_path,
            application_sha256=bundle.app_sha,
            executable=new_exe,
            vendor_database=env.db_path,
        )
    # Mark that test item terminal uncertain (leaving no queued work; historical uncertain rows preserved!).
    q_item = old_backend.queue.take()
    old_backend.queue.finish(q_item, dict(outcome='uncertain', reason='historical_before_migration', automatic_retry=False))
    assert old_backend.queue.summary() == {'completed': 1, 'uncertain': 2}

    # Perform in-place migration via normal operator CLI command!
    assert main([
        '--runtime', str(env.control),
        'agy-workspace-qualify-existing',
        '--conversation', cid,
        '--qualification-file', str(bundle.qual_path),
        '--qualification-sha256', bundle.qual_sha,
        '--application-file', str(bundle.app_path),
        '--application-sha256', bundle.app_sha,
        '--executable', str(new_exe),
        '--vendor-db', str(env.db_path),
    ]) == 0
    mig = json.loads(capsys.readouterr().out)
    assert mig['status'] == 'canonical_migration_completed_paused'
    assert mig['canonical_migration'] is True
    assert mig['control_remains_paused'] is True
    assert mig['conversation_id'] == cid
    assert mig['target']['owner_generation'] == old_generation
    assert (env.control / 'migrations' / mig['transaction_id'] / 'canonical-migration.receipt.json').exists()

    # Verify unrelated catalog row and historical FIFO rows are completely preserved!
    with sqlite3.connect(str(catalog.registry_path())) as db:
        assert db.execute('SELECT value FROM targets WHERE key=?', (sibling_key,)).fetchone() == (sibling_val,)
    migrated_backend = agy_headless.HeadlessBackend(target_runtime)
    migrated_backend.native.vendor_database = env.db_path
    assert migrated_backend.binding['schema_version'] == 4
    assert migrated_backend.binding['text_only_consented'] is False
    assert migrated_backend.target.owner_generation == old_generation
    assert migrated_backend.queue.summary() == {'completed': 1, 'uncertain': 2}
    routes = SessionRoutes(SlackPollingThreadStore(migrated_backend.runtime), scope='C0DEFAULT00')
    assert routes.destination(migrated_backend.target) == 'C0PRIVATE01'

    # While paused, status reports schema3 existing-native paused and launch refuses!
    assert main(['--runtime', str(env.control), 'agy-workspace-status']) == 0
    st = json.loads(capsys.readouterr().out)
    assert st['schema_version'] == 3 and st['mode'] == 'existing-native' and st['enabled'] is False
    assert st['qualification_session'] == cid
    with pytest.raises(AgentUnavailable, match='headless_workspace_auto_disabled'):
        auto.launch_managed_session(
            env.control, request_id=str(uuid.uuid4()), prompt='Blocked while paused',
            model='gemini-4-carbon-high', effort='high', conversation=cid,
            vendor_database=env.db_path, provider_api=env.slack_api,
        )

    # Explicitly unpause control via operator CLI!
    assert main(['--runtime', str(env.control), 'agy-workspace-qualify-existing', '--activate-control']) == 0
    act = json.loads(capsys.readouterr().out)
    assert act['status'] == 'workspace_existing_native_enabled'

    # New-session launch (conversation=None) and foreign UUID MUST fail closed!
    with pytest.raises(AgentUnavailable, match='existing_native_uuid_mismatch'):
        auto.launch_managed_session(
            env.control, request_id=str(uuid.uuid4()), prompt='No new sessions',
            model='gemini-4-carbon-high', effort='high', conversation=None,
            vendor_database=env.db_path, provider_api=env.slack_api,
        )
    with pytest.raises(AgentUnavailable, match='existing_native_uuid_mismatch'):
        auto.launch_managed_session(
            env.control, request_id=str(uuid.uuid4()), prompt='Wrong UUID',
            model='gemini-4-carbon-high', effort='high', conversation=str(uuid.uuid4()),
            vendor_database=env.db_path, provider_api=env.slack_api,
        )

    # Execute canonical smoke turn under qualified request-review + sandbox profile WITHOUT --effort!
    seen_argvs = []

    def fake_qualified_cli(argv, kw):
        seen_argvs.append(list(argv))
        assert '--sandbox' in argv
        assert '--effort' not in argv
        assert '--disable-slash-commands' in argv
        assert argv[argv.index('--model') + 1] == 'gemini-4-carbon-high'
        assert argv[argv.index('--conversation') + 1] == cid
        assert json.loads(argv[argv.index('--settings') + 1]) == bundle.policy
        return _stream_request_review(cid, env.workspace, 'gemini-4-carbon-high', 'QUALIFIED_SMOKE_ACK'), b'', 0

    _install_fake_popen(monkeypatch, fake_qualified_cli)
    smoke = auto.launch_managed_session(
        env.control,
        request_id=str(uuid.uuid4()),
        prompt='Reply QUALIFIED_SMOKE_ACK',
        model='gemini-4-carbon-high',
        effort='high',
        conversation=cid,
        vendor_database=env.db_path,
        provider_api=env.slack_api,
    )
    assert smoke['status'] == 'completed'
    assert smoke['mode'] == 'existing-native'
    assert smoke['work_result']['permission_mode'] == 'request-review'
    assert smoke['work_result']['returned_effort'] == 'high'
    assert smoke['work_result']['effort_evidence'] == 'returned-model-catalog-variant'
    assert len(env.slack_api.posted) == 2
    smoke_post = env.slack_api.posted[1]
    assert f'Session: {cid} (agy-headless)' in smoke_post['text']
    assert 'Model: gemini-4-carbon-high (effort: high)' in smoke_post['text']
    assert 'QUALIFIED_SMOKE_ACK' in smoke_post['text']
    assert view.MANAGED_REPLY_NOTICE in smoke_post['text']

    # Execution stays uncertain; recoverable output is delivered with a warning.
    _install_fake_popen(
        monkeypatch,
        lambda argv, kw: (
            _stream_request_review(cid, env.workspace, 'gemini-4-carbon-high', 'Bad effort', init_effort='low'),
            b'',
            0,
        ),
    )
    bad_effort = auto.launch_managed_session(
        env.control, request_id=str(uuid.uuid4()), prompt='Bad effort check',
        model='gemini-4-carbon-high', effort='high', conversation=cid,
        vendor_database=env.db_path, provider_api=env.slack_api,
    )
    assert bad_effort['status'] == 'uncertain' and len(env.slack_api.posted) == 3
    assert 'UNVERIFIED / PARTIAL' in env.slack_api.posted[-1]['text'] and 'Bad effort' in env.slack_api.posted[-1]['text']

    _install_fake_popen(
        monkeypatch,
        lambda argv, kw: (
            _stream_request_review(cid, env.workspace, 'gemini-4-carbon-high', 'Tool used', include_tool=True),
            b'',
            0,
        ),
    )
    bad_tool = auto.launch_managed_session(
        env.control, request_id=str(uuid.uuid4()), prompt='Tool check',
        model='gemini-4-carbon-high', effort='high', conversation=cid,
        vendor_database=env.db_path, provider_api=env.slack_api,
    )
    assert bad_tool['status'] == 'uncertain' and len(env.slack_api.posted) == 4
    assert 'UNVERIFIED / PARTIAL' in env.slack_api.posted[-1]['text']

    # Authorized human Slack reply on the smoke ticket routes back into the SAME qualified UUID!
    _install_fake_popen(
        monkeypatch,
        lambda argv, kw: (
            _stream_request_review(cid, env.workspace, 'gemini-4-carbon-high', 'HUMAN_REPLY_ACK', init_effort='high'),
            b'',
            0,
        ),
    )
    relay_cfg = NotificationConfig(
        slack_bot_token='xoxb-synthetic-test-token',
        slack_channel_id='C0DEFAULT00',
        slack_allowed_user_ids=('UOWNER001',),
        slack_reply_mode='poll',
        interactive_transport='slack',
    )
    reply_notifier = RealSlackSendNotifier(migrated_backend.runtime, env.slack_api)
    relay = SlackReplyRelay.from_notification_config(
        migrated_backend.runtime,
        relay_cfg,
        queue_dispatcher=AgentDispatcher(None, migrated_backend),
        remote_ssh_adapter=RemoteSshAdapter(),
    )
    relay.thread_store = reply_notifier.slack_thread_store
    with migrated_backend.own_worker():
        admitted = relay.handle_message(
            dict(
                type='message',
                channel='C0PRIVATE01',
                thread_ts=smoke_post['ts'],
                ts='%.6f' % (time.time() - 1),
                client_msg_id=str(uuid.uuid4()),
                user='UOWNER001',
                text='Continue qualified session',
            )
        )
        assert admitted.status == 'queued' and admitted.delivery_status == 'enqueued'
        reply_res = migrated_backend.work_once(reply_notifier)
    assert reply_res['outcome'] == 'completed'
    assert reply_res['effort_evidence'] == 'native-init-field'
    assert len(env.slack_api.posted) == 5
    assert 'HUMAN_REPLY_ACK' in env.slack_api.posted[4]['text']


def test_instruction_artifact_keeps_legacy_digest_without_vetoing_execution(qualified_env, monkeypatch):
    env=qualified_env;cid=str(uuid.uuid4())
    rec,_=_enroll_strict_existing(env,cid,monkeypatch)
    authority.disable(env.control);bundle=_make_qualification_bundle(env,cid)
    agents=env.workspace/'AGENTS.md';historical=agy_native.sha(agents.read_bytes())
    app=json.loads(bundle.app_path.read_text())
    app['postimage_artifacts'][str(agents.resolve())]=historical
    bundle.app_path.write_text(json.dumps(app))
    existing_native.qualify_existing_session(env.control,conversation=cid,
        qualification_file=bundle.qual_path,qualification_sha256=bundle.qual_sha,
        application_file=bundle.app_path,application_sha256=agy_native.sha(bundle.app_path.read_bytes()),
        vendor_database=env.db_path)
    existing_native.activate_existing_native_control(env.control)
    backend=agy_headless.HeadlessBackend(Path(rec['runtime']));before=backend.binding_path.read_bytes()
    agents.write_text('Changed owner instructions; no permission change.')
    backend.native.preflight();authority.require(backend)
    assert backend.binding['native_policy']['artifacts'][str(agents.resolve())]==historical
    assert backend.binding_path.read_bytes()==before
    assert existing_native.encoded(backend.native.session_policy())==existing_native.encoded(bundle.policy)


def test_existing_native_artifact_drift_blocks_admission_but_warns_after_io(qualified_env, monkeypatch):
    env = qualified_env
    cid = str(uuid.uuid4())
    rec, notifier = _enroll_strict_existing(env, cid, monkeypatch)
    authority.disable(env.control)
    bundle = _make_qualification_bundle(env, cid)
    existing_native.qualify_existing_session(
        env.control,
        conversation=cid,
        qualification_file=bundle.qual_path,
        qualification_sha256=bundle.qual_sha,
        application_file=bundle.app_path,
        application_sha256=bundle.app_sha,
        vendor_database=env.db_path,
    )
    existing_native.activate_existing_native_control(env.control)

    # 1. Host artifact drift BEFORE admission refuses before native spawn or claim.
    original_service = bundle.service.read_bytes()
    bundle.service.write_text('# tampered before launch\n', encoding='utf-8')
    monkeypatch.setattr(subprocess, 'Popen', lambda *a, **k: pytest.fail('drifted host artifact must not spawn'))
    req_drift = str(uuid.uuid4())
    with pytest.raises(AgentUnavailable, match='artifact_untrusted'):
        auto.launch_managed_session(
            env.control, request_id=req_drift, prompt='Should refuse',
            model='gemini-4-carbon-high', effort='high', conversation=cid,
            vendor_database=env.db_path, provider_api=env.slack_api,
        )
    assert not (env.control / 'requests' / (agy_native.sha(req_drift.encode()) + '.claim.json')).exists()

    # 2. Post-IO execution drift warns while the independent exact route remains valid.
    bundle.service.write_bytes(original_service)
    _install_fake_popen(
        monkeypatch,
        lambda argv, kw: (_stream_request_review(cid, env.workspace, 'gemini-4-carbon-high', 'Completed before drift'), b'', 0),
    )
    backend = agy_headless.HeadlessBackend(Path(rec['runtime']))
    backend.native.vendor_database = env.db_path
    base_run = backend.native.run

    def drift_during_io(*args, **kwargs):
        out = base_run(*args, **kwargs)
        bundle.service.write_text('# mutated during native IO\n', encoding='utf-8')
        return out

    backend.native.run = drift_during_io
    mid_id = str(uuid.uuid4())
    with backend.own_worker():
        assert backend.queue.enqueue(mid_id, 'Mid-turn drift', 'slack_reply') == 'enqueued'
        res = backend.work_once(notifier)
    assert res['outcome'] == 'uncertain'
    assert res['native_completed'] is True
    assert 'post_IO_context_drift' in res['verification_warnings']
    assert res['verification_warning_reason'] == 'headless_existing_native_artifact_untrusted'
    assert len(env.slack_api.posted) == 2
    assert 'UNVERIFIED / PARTIAL' in env.slack_api.posted[-1]['text']
    assert 'Completed before drift' in env.slack_api.posted[-1]['text']
    assert backend.queue.summary() == {'completed': 1, 'uncertain': 1}
    assert backend.queue.enqueue(mid_id, 'Mid-turn drift', 'slack_reply') == 'duplicate'


@pytest.mark.parametrize('fail_stage', ['consent', 'binding', 'catalog'])
def test_existing_native_interrupted_migration_and_cas_rollback_preserve_unrelated_catalog(
    qualified_env, monkeypatch, capsys, fail_stage
):
    env = qualified_env
    cid = str(uuid.uuid4())
    rec, _ = _enroll_strict_existing(env, cid, monkeypatch)
    authority.disable(env.control)
    target_runtime = Path(rec['runtime'])
    pre_consent = (env.control / 'consent.json').read_bytes()
    pre_enabled = (env.control / 'enabled.json').read_bytes()
    pre_binding = (target_runtime / 'agy-headless' / 'binding.json').read_bytes()

    sibling_key = 'e' * 64
    sibling_val = '{"unrelated_sibling":"must_survive_rollback"}'
    with sqlite3.connect(str(catalog.registry_path())) as db:
        db.execute('INSERT INTO targets VALUES (?,?)', (sibling_key, sibling_val))

    bundle = _make_qualification_bundle(env, cid)
    with pytest.raises(AgentUnavailable, match=f'interrupted_after_{fail_stage}'):
        existing_native.qualify_existing_session(
            env.control,
            conversation=cid,
            qualification_file=bundle.qual_path,
            qualification_sha256=bundle.qual_sha,
            application_file=bundle.app_path,
            application_sha256=bundle.app_sha,
            vendor_database=env.db_path,
            _fail_after_stage=fail_stage,
        )

    # Control remains paused and intent records 'in_progress'.
    tx_dirs = list((env.control / 'migrations').iterdir())
    assert len(tx_dirs) == 1
    tx_id = tx_dirs[0].name
    assert json.loads((tx_dirs[0] / 'intent.json').read_text('utf-8'))['state'] == 'in_progress'
    assert json.loads((env.control / 'enabled.json').read_text('utf-8'))['enabled'] is False

    # An operator cannot activate the partially published state before rollback.
    with pytest.raises(AgentUnavailable, match='migration_not_complete'):
        existing_native.activate_existing_native_control(env.control)
    assert json.loads((env.control / 'enabled.json').read_text('utf-8'))['enabled'] is False

    # CAS rollback restores exact preimage bytes and preserves unrelated catalog & audit files!
    assert main([
        '--runtime', str(env.control),
        'agy-workspace-qualify-existing',
        '--rollback-transaction', tx_id,
    ]) == 0
    rb = json.loads(capsys.readouterr().out)
    assert rb['status'] == 'rolled_back_paused'
    assert rb['audit_files_preserved'] is True
    assert (env.control / 'consent.json').read_bytes() == pre_consent
    assert (env.control / 'enabled.json').read_bytes() == pre_enabled
    assert (target_runtime / 'agy-headless' / 'binding.json').read_bytes() == pre_binding
    assert (tx_dirs[0] / 'rollback.receipt.json').exists()
    with sqlite3.connect(str(catalog.registry_path())) as db:
        assert db.execute('SELECT value FROM targets WHERE key=?', (sibling_key,)).fetchone() == (sibling_val,)
    # Restored strict-text schema2/schema3 loads cleanly again!
    assert authority.consent(env.control, enabled=False)['schema_version'] == 2
    assert agy_headless.HeadlessBackend(target_runtime).binding['schema_version'] == 3


def test_existing_native_cas_rollback_refuses_concurrent_external_mutation(qualified_env, monkeypatch):
    env = qualified_env
    cid = str(uuid.uuid4())
    _enroll_strict_existing(env, cid, monkeypatch)
    authority.disable(env.control)
    bundle = _make_qualification_bundle(env, cid)
    mig = existing_native.qualify_existing_session(
        env.control,
        conversation=cid,
        qualification_file=bundle.qual_path,
        qualification_sha256=bundle.qual_sha,
        application_file=bundle.app_path,
        application_sha256=bundle.app_sha,
        vendor_database=env.db_path,
    )
    # Concurrent mutation of consent.json outside the transaction -> CAS rollback fails closed!
    (env.control / 'consent.json').write_text('{"tampered":true}\n', encoding='utf-8')
    with pytest.raises(AgentUnavailable, match='rollback_concurrent_modification_detected'):
        existing_native.rollback_existing_qualification(env.control, mig['transaction_id'])


def test_existing_native_migration_preserves_other_active_targets_by_refusing_before_write(qualified_env, monkeypatch):
    env = qualified_env
    cid, other = str(uuid.uuid4()), str(uuid.uuid4())
    rec, _ = _enroll_strict_existing(env, cid, monkeypatch)
    auto.save(env.control, other, 'active', dict(runtime='another-owned-target'))
    authority.disable(env.control)
    bundle = _make_qualification_bundle(env, cid)
    paths = [env.control / 'consent.json', env.control / 'enabled.json',
             Path(rec['runtime']) / 'agy-headless/binding.json']
    before = [path.read_bytes() for path in paths]
    with pytest.raises(AgentUnavailable, match='control_has_other_active_targets'):
        existing_native.qualify_existing_session(env.control, conversation=cid,
            qualification_file=bundle.qual_path, qualification_sha256=bundle.qual_sha,
            application_file=bundle.app_path, application_sha256=bundle.app_sha,
            vendor_database=env.db_path)
    assert [path.read_bytes() for path in paths] == before
    assert not (env.control / 'migrations').exists()
    with auto.database(env.control) as db:
        assert db.execute('SELECT state FROM sessions WHERE cid=?', (other,)).fetchone() == ('active',)
        plan = db.execute("EXPLAIN QUERY PLAN SELECT 1 FROM sessions INDEXED BY sessions_state "
                          "WHERE state IN ('waiting','ready','active') AND cid != ? LIMIT 1", (cid,)).fetchall()
    assert any('sessions_state' in row[-1] for row in plan)


@pytest.mark.parametrize('change', ['intent', 'receipt', 'catalog'])
def test_existing_native_activation_requires_completed_current_migration(qualified_env, monkeypatch, change):
    env = qualified_env
    cid = str(uuid.uuid4())
    rec, _ = _enroll_strict_existing(env, cid, monkeypatch)
    authority.disable(env.control)
    bundle = _make_qualification_bundle(env, cid)
    migration = existing_native.qualify_existing_session(env.control, conversation=cid,
        qualification_file=bundle.qual_path, qualification_sha256=bundle.qual_sha,
        application_file=bundle.app_path, application_sha256=bundle.app_sha,
        vendor_database=env.db_path)
    tx = env.control / 'migrations' / migration['transaction_id']
    if change == 'catalog':
        key = agy_native.sha(json.dumps(migration['target'], sort_keys=True).encode())
        with sqlite3.connect(str(catalog.registry_path())) as db:
            row = json.loads(db.execute('SELECT value FROM targets WHERE key=?', (key,)).fetchone()[0])
            row['binding_sha256'] = '0' * 64
            db.execute('UPDATE targets SET value=? WHERE key=?', (json.dumps(row), key))
    else:
        path = tx / ('intent.json' if change == 'intent' else 'canonical-migration.receipt.json')
        value = json.loads(path.read_text('utf8'))
        if change == 'intent': value['state'] = 'in_progress'
        else: value['canonical_migration'] = False
        path.write_text(json.dumps(value), encoding='utf8')
    with pytest.raises(AgentUnavailable, match='migration_not_complete'):
        existing_native.activate_existing_native_control(env.control)
    assert json.loads((env.control / 'enabled.json').read_text('utf8'))['enabled'] is False


def test_existing_native_incomplete_migration_blocks_worker_before_new_claim(qualified_env, monkeypatch):
    env = qualified_env
    cid = str(uuid.uuid4())
    rec, _ = _enroll_strict_existing(env, cid, monkeypatch)
    authority.disable(env.control)
    bundle = _make_qualification_bundle(env, cid)
    migration = existing_native.qualify_existing_session(env.control, conversation=cid,
        qualification_file=bundle.qual_path, qualification_sha256=bundle.qual_sha,
        application_file=bundle.app_path, application_sha256=bundle.app_sha,
        vendor_database=env.db_path)
    existing_native.activate_existing_native_control(env.control)
    receipt = env.control / 'migrations' / migration['transaction_id'] / 'canonical-migration.receipt.json'
    receipt.unlink()
    backend = agy_headless.HeadlessBackend(Path(rec['runtime']))
    before = backend.queue.summary()
    with pytest.raises(AgentUnavailable, match='migration_not_complete'):
        with backend.own_worker():
            pytest.fail('Incomplete migration acquired a live worker')
    assert backend.queue.summary() == before


@pytest.mark.parametrize('fault', ['qualification-schema', 'application-schema', 'profile-schema', 'unknown-policy'])
def test_existing_native_rejects_ambiguous_versions_and_unknown_policy_keys(qualified_env, fault):
    env = qualified_env
    cid = str(uuid.uuid4())
    bundle = _make_qualification_bundle(env, cid)
    qual = json.loads(bundle.qual_path.read_text('utf8'))
    app = json.loads(bundle.app_path.read_text('utf8'))
    if fault == 'qualification-schema': qual['schema_version'] = True
    elif fault == 'application-schema': app['schema_version'] = True
    elif fault == 'profile-schema': qual['native_profile']['schema_version'] = True
    else:
        qual['native_profile']['policy']['unreviewedStartupOption'] = True
        qual['native_profile']['policy_sha256'] = agy_native.sha(existing_native.encoded(qual['native_profile']['policy']).encode())
    bundle.qual_path.write_text(json.dumps(qual), encoding='utf8')
    qual_sha = agy_native.sha(bundle.qual_path.read_bytes())
    app['qualification_sha256'] = qual_sha
    bundle.app_path.write_text(json.dumps(app), encoding='utf8')
    with pytest.raises(AgentUnavailable):
        existing_native.load_completed_application(qualification_file=bundle.qual_path,
            qualification_sha256=qual_sha, application_file=bundle.app_path,
            application_sha256=agy_native.sha(bundle.app_path.read_bytes()), conversation_id=cid,
            workspace=env.workspace, executable=env.exe, executable_sha256=env.exe_sha,
            configuration_sha256=env.cfg_sha,
            workspace_context_sha256=existing_native.workspace_context_snapshot(env.workspace))
