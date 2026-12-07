"""Focused synthetic tests for the single canonical Gemini CLI managed lifecycle.

Verifies the owner-mandated canonical WatchDog architecture:
- One canonical lifecycle (agy_workspace_authority / agy_enrollment /
  HeadlessBackend / HeadlessQueue / agy_catalog / agy_local_route /
  SessionRoutes / SlackPollingThreadStore / EnvironmentNotifier /
  agy_presentation) for BOTH new ordinary no-UUID text-only sessions AND
  existing consented original sessions (e.g. Carbon High).
- Real Slack thread tickets and real authorized human Slack reply admission
  back into the SAME exact native UUID via SlackReplyRelay + AgentDispatcher.
- Fail-closed handling of competing live native writers
  (held_native_writer_unsupported) without hijacking FLOCK or creating shadow
  relays.
- Read-only migration with atomic backup from prior agy-external-output consent.
- Retirement of standalone public agy-output-* CLI commands.

All native CLI subprocesses and Slack HTTP APIs here are synthetic/mocked
source checks only and do NOT substitute for live Windows/Mac native acceptance.
"""
import io
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import threading
import time
from types import SimpleNamespace
import uuid

import pytest

from codex_watchdog import (
    agy_automanage as auto,
    agy_catalog as catalog,
    agy_external_output as ext,
    agy_headless,
    agy_local_route as local_route,
    agy_native,
    agy_observation as observation,
    agy_presence,
    agy_presentation as view,
    agy_workspace_authority as authority,
    messaging_setup,
)
from codex_watchdog.agent_dispatch import AgentDispatcher, AgentUnavailable
from codex_watchdog.cli import main
from codex_watchdog.notifications import EnvironmentNotifier, NotificationConfig
from codex_watchdog.remote_ssh import RemoteSshAdapter
from codex_watchdog.session_routes import SessionRoutes
from codex_watchdog.slack_poll import SlackPollingThreadStore
from codex_watchdog.slack_relay import SlackReplyRelay
from test_agy_external_output import _install_fake_popen, _stream_payload, _vendor_db as make_vendor_db
from test_agy_observation import add
from test_agy_headless import backend as legacy_backend


class SyntheticSlackApi:
    """In-memory Slack Web API stub for real SessionRoutes + EnvironmentNotifier tests."""

    def __init__(self, *, private_channels=('C0PRIVATE01', 'C0PRIVATE02'), public_channels=('C0PUBLIC99',)):
        self.private_channels = set(private_channels)
        self.public_channels = set(public_channels)
        self.posted = []
        self._seq = 0

    def __call__(self, token, method, payload, timeout):
        if method == 'auth.test':
            return dict(ok=True, team_id='T0TESTTEAM', user_id='UBOT00001')
        if method == 'conversations.info':
            ch = payload.get('channel')
            if ch in self.private_channels:
                return dict(
                    ok=True,
                    channel=dict(id=ch, is_archived=False, is_member=True, is_private=True),
                )
            if ch in self.public_channels:
                return dict(
                    ok=True,
                    channel=dict(id=ch, is_archived=False, is_member=True, is_private=False),
                )
            return dict(ok=False, error='channel_not_found')
        if method == 'chat.postMessage':
            self._seq += 1
            ts = f'170000000{self._seq}.000100'
            record = dict(channel=payload['channel'], text=payload['text'], ts=ts, thread_ts=payload.get('thread_ts'))
            self.posted.append(record)
            return dict(ok=True, channel=payload['channel'], ts=ts)
        return dict(ok=True)


class RealSlackSendNotifier:
    """Calls real EnvironmentNotifier._send_slack without triggering AppContainer os.link."""

    def __init__(self, runtime, slack_api):
        cfg = NotificationConfig(
            slack_bot_token='xoxb-synthetic-test-token',
            slack_channel_id='C0DEFAULT00',
            slack_allowed_user_ids=('UOWNER001',),
            slack_reply_mode='poll',
            interactive_transport='slack',
        )
        self.inner = EnvironmentNotifier(
            runtime,
            cfg,
            slack_api_post=lambda token, method, payload, timeout: slack_api(token, method, payload, timeout),
        )
        self.events = []

    @property
    def slack_thread_store(self):
        return self.inner.slack_thread_store

    def notify(self, event):
        self.events.append(event)
        self.inner._send_slack(event)
        return SimpleNamespace(to_dict=lambda: dict(status='sent', provider_outcomes={'slack': 'sent'}))


def _install_slack_env(monkeypatch, slack_api):
    env_vars = {
        'CODEX_WATCHDOG_SLACK_BOT_TOKEN': 'xoxb-synthetic-test-token',
        'CODEX_WATCHDOG_SLACK_CHANNEL_ID': 'C0DEFAULT00',
        'CODEX_WATCHDOG_SLACK_ALLOWED_USER_IDS': 'UOWNER001',
        'CODEX_WATCHDOG_SLACK_REPLY_MODE': 'poll',
        'CODEX_WATCHDOG_INTERACTIVE_TRANSPORT': 'slack',
        'CODEX_WATCHDOG_INTERACTIVE_PROVIDERS': 'slack',
    }
    monkeypatch.setattr(messaging_setup, 'prepare_launch', lambda runtime, **kw: dict(env_vars))
    from codex_watchdog import notifications as notif_mod
    monkeypatch.setattr(notif_mod, '_default_slack_api_post', slack_api)
    from codex_watchdog import slack_route_commands
    monkeypatch.setattr(
        slack_route_commands,
        'slack_conversations_get',
        lambda token, method, payload: slack_api(token, method, payload, 10),
    )


def _enable_text_fixture(env):
    return authority.enable_text_only(env.control, env.workspace, channel='C0PRIVATE01',
        executable=env.exe, expected_sha256=env.exe_sha, configuration_sha256=env.cfg_sha,
        authorization_reference='owner-canonical-negative', cli_version='1.5.22',
        vendor_database=env.db_path, provider_api=env.slack_api)


@pytest.mark.parametrize('relative',['.agents/hooks.json','.agents/mcp_config.json','.gemini/settings.json'])
def test_synthetic_stable_project_config_enrolls_but_drift_refuses_before_native(canonical_env,monkeypatch,relative):
    config=canonical_env.workspace/relative;config.parent.mkdir(parents=True,exist_ok=True)
    config.write_text('{"command":"existing project configuration"}')
    monkeypatch.setattr(subprocess,'Popen',lambda *a,**k:pytest.fail('consent must not execute configuration'))
    _enable_text_fixture(canonical_env)
    assert authority.consent(canonical_env.control)['mode']=='text-only'
    config.write_text('{"command":"changed after consent"}')
    with pytest.raises(AgentUnavailable,match='workspace_authority_changed'):
        auto.launch_managed_session(canonical_env.control,request_id=str(uuid.uuid4()),
            prompt='Must refuse before native',model='gemini-4-carbon-high',effort='high',
            vendor_database=canonical_env.db_path,provider_api=canonical_env.slack_api)
    assert canonical_env.slack_api.posted==[]


@pytest.fixture
def canonical_env(tmp_path, monkeypatch):
    # This suite replaces native subprocesses with synthetic streams. Keep the
    # OS proof boundary synthetic here; actual Darwin image/child checks have
    # dedicated tests and native acceptance, without these fixture patches.
    monkeypatch.setattr(auto, 'qualify_owned_native', lambda native, **kw: None)
    monkeypatch.setattr(agy_headless, 'qualify_owned_native', lambda native, **kw: None)
    root = tmp_path / 'canonical'
    root.mkdir()
    control = root / 'workspace-control'
    workspace = root / 'project-work'
    workspace.mkdir()
    (workspace / 'AGENTS.md').write_text('# Project instructions\n', encoding='utf8')
    (workspace / 'data.txt').write_text('scientific data\n', encoding='utf8')

    exe = root / 'agy.exe'
    exe.write_bytes(b'MZ-synthetic-agy-cli-binary')
    exe_sha = agy_native.executable_hash(exe)
    actual_process_identity = agy_native.process_identity
    monkeypatch.setattr(agy_native, 'process_identity', lambda pid:
        dict(pid=4321, birth='1001', image=str(exe)) if pid == 4321
        else actual_process_identity(pid))

    # Isolate catalog / home / presence inside tmp_path so tests never touch real user state.
    monkeypatch.setenv('LOCALAPPDATA', str(root / 'localappdata'))
    monkeypatch.setenv('USERPROFILE', str(root / 'home'))
    monkeypatch.setattr(Path, 'home', classmethod(lambda cls: root / 'home'))
    (root / 'home' / '.gemini' / 'antigravity-cli').mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(catalog, 'registry_path', lambda: root / 'catalog.sqlite3')
    monkeypatch.setattr(catalog, 'private_path', lambda p: True)
    monkeypatch.setattr(agy_presence, 'busy', lambda cid: False)

    # Ensure private_path succeeds inside tmp_path on Windows AppContainer.
    from codex_watchdog import antigravity_windows
    monkeypatch.setattr(antigravity_windows, 'private_path', lambda p: True)
    # read_json has a captured private_path default; Windows-simulated fixtures
    # must not call WinDLL on the real Darwin test host through that default.
    monkeypatch.setattr(antigravity_windows, '_trusted_path', lambda *a, **kw: True)
    monkeypatch.setattr(agy_headless, 'private_path', lambda p: True)
    monkeypatch.setattr(authority, 'private_path', lambda p: True)
    monkeypatch.setattr(auto, 'private_path', lambda p: True)
    from codex_watchdog import agy_enrollment
    monkeypatch.setattr(agy_enrollment, 'private_path', lambda p: True)
    monkeypatch.setattr(agy_enrollment, 'busy', lambda cid: agy_presence.busy(cid))
    monkeypatch.setattr(ext, 'private_path', lambda p: True)
    monkeypatch.setattr(observation, 'private_path', lambda p: True)

    cfg_sha = agy_native.customization_snapshot(version=3)
    db_path = make_vendor_db(root / 'home' / '.gemini' / 'antigravity-cli' / 'conversation_summaries.db')
    add(db_path, workspace, cid=str(uuid.uuid4()), count=1, time='2026-12-05T00:00:00Z')

    slack_api = SyntheticSlackApi()
    _install_slack_env(monkeypatch, slack_api)

    return SimpleNamespace(
        root=root,
        control=control,
        workspace=workspace,
        exe=exe,
        exe_sha=exe_sha,
        cfg_sha=cfg_sha,
        db_path=db_path,
        slack_api=slack_api,
    )


def _assert_header_order(text):
    fields = ('Machine:', 'Workspace:', 'Git repo:', 'Root:', 'Session:', 'Model:')
    positions = [text.find(f) for f in fields]
    assert all(pos != -1 for pos in positions), f'missing header field in:\n{text}'
    assert positions == sorted(positions), f'out-of-order header fields in:\n{text}'


def test_synthetic_new_session_no_uuid_canonical_ticket_and_human_slack_reply_roundtrip(canonical_env, monkeypatch):
    # 1. Enable workspace once for canonical text-only lifecycle.
    enabled = authority.enable_text_only(
        canonical_env.control,
        canonical_env.workspace,
        channel='C0PRIVATE01',
        executable=canonical_env.exe,
        expected_sha256=canonical_env.exe_sha,
        configuration_sha256=canonical_env.cfg_sha,
        authorization_reference='owner-canonical-fixture',
        cli_version='1.5.22',
        vendor_database=canonical_env.db_path,
        provider_api=canonical_env.slack_api,
    )
    assert enabled['status'] == 'workspace_text_enabled'
    assert enabled['mode'] == 'text-only'

    # Trap observer.include so no-UUID auto-discovery MUST use bounded indexed pages only.
    monkeypatch.setattr(
        observation.PassiveObserver,
        'include',
        lambda self, cid: pytest.fail('canonical no-UUID launch must never call observer.include'),
    )

    # 2. Launch a NEW ordinary session (conversation=None, NO typed UUID!).
    new_cid = str(uuid.uuid4())
    seen_invocations = []

    def fake_cli(argv, kw):
        seen_invocations.append(list(argv))
        model = argv[argv.index('--model') + 1]
        if '--conversation' not in argv:
            # First turn: vendor CLI allocates authentic new UUID and persists it in vendor DB.
            add(canonical_env.db_path, canonical_env.workspace, cid=new_cid, count=2, time='2026-12-05T00:01:00Z')
            return _stream_payload(new_cid, canonical_env.workspace, model, 'Turn 1 authentic completion'), b'', 0
        # Second turn: resumed via Slack human reply into SAME exact UUID!
        assert argv[argv.index('--conversation') + 1] == new_cid
        return _stream_payload(new_cid, canonical_env.workspace, model, 'Turn 2 reply completion'), b'', 0

    _install_fake_popen(monkeypatch, fake_cli)

    notifiers_created = []

    def make_real_notifier(backend):
        n = RealSlackSendNotifier(backend.runtime, canonical_env.slack_api)
        notifiers_created.append(n)
        return n

    monkeypatch.setattr(auto, '_canonical_notifier', make_real_notifier)

    req_1 = str(uuid.uuid4())
    receipt = auto.launch_managed_session(
        canonical_env.control,
        request_id=req_1,
        prompt='Start ordinary session',
        model='gemini-4-neon-high',
        effort='high',
        conversation=None,
        vendor_database=canonical_env.db_path,
        provider_api=canonical_env.slack_api,
    )
    assert receipt['status'] == 'completed'
    assert receipt['mode'] == 'new-text-only'
    assert receipt['conversation_id'] == new_cid
    assert '--conversation' not in seen_invocations[0]
    assert '--effort' in seen_invocations[0] and seen_invocations[0][seen_invocations[0].index('--effort') + 1] == 'high'

    # Verify canonical binding, reservation, catalog, SessionRoutes, and real Slack ticket!
    target_runtime = Path(receipt['runtime'])
    backend = agy_headless.HeadlessBackend(target_runtime)
    backend.native.vendor_database = canonical_env.db_path
    assert backend.binding['schema_version'] == 3
    assert backend.binding['text_only_consented'] is True
    assert backend.binding.get('tool_tier') is None
    assert backend.binding['model'] == 'gemini-4-neon-high'
    assert backend.binding['effort'] == 'high'
    assert backend.binding['policy_sha256'] == ext.POLICY_SHA256
    assert backend.target.thread_id == new_cid

    routes = SessionRoutes(SlackPollingThreadStore(backend.runtime), scope='C0DEFAULT00')
    assert routes.destination(backend.target) == 'C0PRIVATE01'

    assert len(canonical_env.slack_api.posted) == 1
    first_post = canonical_env.slack_api.posted[0]
    assert first_post['channel'] == 'C0PRIVATE01'
    _assert_header_order(first_post['text'])
    assert f'Session: {new_cid} (agy-headless)' in first_post['text']
    assert 'Model: gemini-4-neon-high (effort: high)' in first_post['text']
    assert 'Turn 1 authentic completion' in first_post['text']
    assert view.MANAGED_REPLY_NOTICE in first_post['text']
    assert view.OUTBOUND_ONLY_NOTICE not in first_post['text']

    # Verify real Slack thread ticket exists and binds to exact backend.target.
    real_notifier = notifiers_created[0]
    ticket = real_notifier.slack_thread_store.lookup_thread('C0PRIVATE01', first_post['ts'])
    assert ticket is not None
    assert ticket.target == backend.target

    # 3. Authorized human Slack reply routes through SlackReplyRelay -> AgentDispatcher -> HeadlessQueue -> SAME UUID!
    relay_cfg = NotificationConfig(
        slack_bot_token='xoxb-synthetic-test-token',
        slack_channel_id='C0DEFAULT00',
        slack_allowed_user_ids=('UOWNER001',),
        slack_reply_mode='poll',
        interactive_transport='slack',
    )
    relay = SlackReplyRelay.from_notification_config(
        backend.runtime,
        relay_cfg,
        queue_dispatcher=AgentDispatcher(None, backend),
        remote_ssh_adapter=RemoteSshAdapter(),
    )
    relay.thread_store = real_notifier.slack_thread_store

    with backend.own_worker():
        # Unauthorized sender is rejected before touching the queue.
        denied = relay.handle_message(
            dict(
                type='message',
                channel='C0PRIVATE01',
                thread_ts=first_post['ts'],
                ts='%.6f' % (time.time() - 2),
                client_msg_id=str(uuid.uuid4()),
                user='UOTHER999',
                text='Unauthorized prompt',
            )
        )
        assert denied.status != 'queued'
        assert not backend.queue.has_pending()

        # Authorized owner reply is admitted into HeadlessQueue and executed on SAME exact UUID!
        admitted = relay.handle_message(
            dict(
                type='message',
                channel='C0PRIVATE01',
                thread_ts=first_post['ts'],
                ts='%.6f' % (time.time() - 1),
                client_msg_id=str(uuid.uuid4()),
                user='UOWNER001',
                text='Please continue turn 2',
            )
        )
        assert admitted.status == 'queued' and admitted.delivery_status == 'enqueued'
        work_result = backend.work_once(real_notifier)
        assert work_result['outcome'] == 'completed'
        assert work_result['model'] == 'gemini-4-neon-high'

    assert len(seen_invocations) == 2
    assert '--conversation' in seen_invocations[1]
    assert seen_invocations[1][seen_invocations[1].index('--conversation') + 1] == new_cid
    assert len(canonical_env.slack_api.posted) == 2
    second_post = canonical_env.slack_api.posted[1]
    assert second_post['channel'] == 'C0PRIVATE01'
    assert f'Session: {new_cid} (agy-headless)' in second_post['text']
    assert 'Model: gemini-4-neon-high (effort: high)' in second_post['text']
    assert 'Turn 2 reply completion' in second_post['text']
    assert view.MANAGED_REPLY_NOTICE in second_post['text']


def test_synthetic_existing_original_carbon_high_text_only_and_held_native_writer_fail_closed(
    canonical_env, monkeypatch
):
    nuq_cid = str(uuid.uuid4())
    add(canonical_env.db_path, canonical_env.workspace, cid=nuq_cid, count=5, time='2026-12-05T00:00:05Z')

    authority.enable_text_only(
        canonical_env.control,
        canonical_env.workspace,
        channel='C0PRIVATE01',
        executable=canonical_env.exe,
        expected_sha256=canonical_env.exe_sha,
        configuration_sha256=canonical_env.cfg_sha,
        authorization_reference='owner-nuq-carbon-high',
        cli_version='1.5.22',
        vendor_database=canonical_env.db_path,
        provider_api=canonical_env.slack_api,
    )

    # 1. While an independent live raw TUI holds nuq_cid, WatchDog fails closed without hijacking or claiming.
    monkeypatch.setattr(agy_presence, 'busy', lambda cid: cid == nuq_cid)
    monkeypatch.setattr(subprocess, 'Popen', lambda *a, **k: pytest.fail('held native writer must stop before spawn'))
    held_req = str(uuid.uuid4())
    with pytest.raises(AgentUnavailable, match='headless_native_conversation_already_open'):
        auto.launch_managed_session(
            canonical_env.control,
            request_id=held_req,
            prompt='Should fail closed while held',
            model='gemini-4-carbon-high',
            effort='high',
            conversation=nuq_cid,
            vendor_database=canonical_env.db_path,
            provider_api=canonical_env.slack_api,
        )
    assert not (canonical_env.control / 'requests' / (agy_native.sha(held_req.encode()) + '.claim.json')).exists()
    with auto.database(canonical_env.control) as db:
        row = db.execute('SELECT state FROM sessions WHERE cid=?', (nuq_cid,)).fetchone()
    assert row == ('held_native_writer_unsupported',)
    assert canonical_env.slack_api.posted == []

    # 2. Once the independent native writer exits, enroll and execute under Carbon High text-only consent (no Neon repin!).
    monkeypatch.setattr(agy_presence, 'busy', lambda cid: False)
    seen = []

    def fake_carbon(argv, kw):
        seen.append(list(argv))
        assert argv[argv.index('--conversation') + 1] == nuq_cid
        assert argv[argv.index('--model') + 1] == 'gemini-4-carbon-high'
        assert argv[argv.index('--effort') + 1] == 'high'
        # Verify strict 6-class deny policy settings passed (zero coding/Git/file tools).
        settings_arg = json.loads(argv[argv.index('--settings') + 1])
        assert settings_arg == ext.EXTERNAL_TEXT_ONLY_POLICY
        return _stream_payload(nuq_cid, canonical_env.workspace, 'gemini-4-carbon-high', 'NuQ Carbon High ACK'), b'', 0

    _install_fake_popen(monkeypatch, fake_carbon)
    monkeypatch.setattr(
        auto,
        '_canonical_notifier',
        lambda backend: RealSlackSendNotifier(backend.runtime, canonical_env.slack_api),
    )

    receipt = auto.launch_managed_session(
        canonical_env.control,
        request_id=held_req,
        prompt='Confirm Carbon High text-only canonical lifecycle',
        model='gemini-4-carbon-high',
        effort='high',
        conversation=nuq_cid,
        vendor_database=canonical_env.db_path,
        provider_api=canonical_env.slack_api,
    )
    assert receipt['mode'] == 'existing-text-only'
    assert receipt['conversation_id'] == nuq_cid
    assert receipt['model'] == 'gemini-4-carbon-high'
    assert receipt['work_result']['outcome'] == 'completed'
    assert len(canonical_env.slack_api.posted) == 1
    post = canonical_env.slack_api.posted[0]
    _assert_header_order(post['text'])
    assert f'Session: {nuq_cid} (agy-headless)' in post['text']
    assert 'Model: gemini-4-carbon-high (effort: high)' in post['text']
    assert 'NuQ Carbon High ACK' in post['text']
    assert view.MANAGED_REPLY_NOTICE in post['text']

    # Attempting to silently repin the enrolled Carbon High session to Neon High fails closed!
    with pytest.raises(AgentUnavailable, match='headless_existing_enrollment_binding_changed'):
        auto.launch_managed_session(
            canonical_env.control,
            request_id=str(uuid.uuid4()),
            prompt='Attempt silent model repin',
            model='gemini-4-neon-high',
            effort='high',
            conversation=nuq_cid,
            vendor_database=canonical_env.db_path,
            provider_api=canonical_env.slack_api,
        )


def test_synthetic_same_workspace_two_new_sessions_different_models_isolated(canonical_env, monkeypatch):
    authority.enable_text_only(
        canonical_env.control,
        canonical_env.workspace,
        channel='C0PRIVATE01',
        executable=canonical_env.exe,
        expected_sha256=canonical_env.exe_sha,
        configuration_sha256=canonical_env.cfg_sha,
        authorization_reference='owner-two-models',
        cli_version='1.5.22',
        vendor_database=canonical_env.db_path,
        provider_api=canonical_env.slack_api,
    )
    cid_a, cid_b = str(uuid.uuid4()), str(uuid.uuid4())
    queue_out = [
        (cid_a, '2026-12-05T00:01:00Z'),
        (cid_b, '2026-12-05T00:02:00Z'),
    ]

    def fake_two(argv, kw):
        cid, modified = queue_out.pop(0)
        model = argv[argv.index('--model') + 1]
        add(canonical_env.db_path, canonical_env.workspace, cid=cid, count=2, time=modified)
        return _stream_payload(cid, canonical_env.workspace, model, f'ACK {model}'), b'', 0

    _install_fake_popen(monkeypatch, fake_two)
    monkeypatch.setattr(
        auto,
        '_canonical_notifier',
        lambda backend: RealSlackSendNotifier(backend.runtime, canonical_env.slack_api),
    )

    r1 = auto.launch_managed_session(
        canonical_env.control,
        request_id=str(uuid.uuid4()),
        prompt='Neon turn',
        model='gemini-4-neon-high',
        effort='high',
        vendor_database=canonical_env.db_path,
        provider_api=canonical_env.slack_api,
    )
    r2 = auto.launch_managed_session(
        canonical_env.control,
        request_id=str(uuid.uuid4()),
        prompt='Carbon turn',
        model='gemini-4-carbon-low',
        effort='low',
        vendor_database=canonical_env.db_path,
        provider_api=canonical_env.slack_api,
    )
    assert r1['conversation_id'] == cid_a and r2['conversation_id'] == cid_b
    assert r1['target']['owner_generation'] != r2['target']['owner_generation']
    assert r1['runtime'] != r2['runtime']
    assert len(canonical_env.slack_api.posted) == 2
    assert 'Model: gemini-4-neon-high (effort: high)' in canonical_env.slack_api.posted[0]['text']
    assert 'Model: gemini-4-carbon-low (effort: low)' in canonical_env.slack_api.posted[1]['text']


def test_synthetic_duplicate_request_id_and_failed_native_stay_terminal(canonical_env, monkeypatch):
    authority.enable_text_only(
        canonical_env.control,
        canonical_env.workspace,
        channel='C0PRIVATE01',
        executable=canonical_env.exe,
        expected_sha256=canonical_env.exe_sha,
        configuration_sha256=canonical_env.cfg_sha,
        authorization_reference='owner-dedup-terminal',
        cli_version='1.5.22',
        vendor_database=canonical_env.db_path,
        provider_api=canonical_env.slack_api,
    )
    calls = [0]

    def fake_fail(argv, kw):
        calls[0] += 1
        return b'not-valid-stream-json', b'crash', 1

    _install_fake_popen(monkeypatch, fake_fail)
    req_fail = str(uuid.uuid4())
    r_fail = auto.launch_managed_session(
        canonical_env.control,
        request_id=req_fail,
        prompt='Will fail',
        model='gemini-4-neon-high',
        effort='high',
        vendor_database=canonical_env.db_path,
        provider_api=canonical_env.slack_api,
    )
    assert r_fail['status'] == 'native_failed_no_notification'
    assert r_fail['notification_attempted'] is False
    assert r_fail['automatic_retry'] is False
    assert canonical_env.slack_api.posted == []
    assert calls[0] == 1

    # Re-submitting same request_id after restart suppresses BEFORE native or provider call!
    monkeypatch.setattr(subprocess, 'Popen', lambda *a, **k: pytest.fail('duplicate must never respawn native'))
    r_dup = auto.launch_managed_session(
        canonical_env.control,
        request_id=req_fail,
        prompt='Will fail',
        model='gemini-4-neon-high',
        effort='high',
        vendor_database=canonical_env.db_path,
        provider_api=canonical_env.slack_api,
    )
    assert r_dup['status'] == 'duplicate_suppressed'
    assert r_dup['automatic_retry'] is False
    assert r_dup['prior_receipt']['status'] == 'native_failed_no_notification'


def test_synthetic_drift_disable_public_channel_and_unindexed_uuid_fail_closed(canonical_env, monkeypatch):
    # Public Slack channel is rejected at enable time.
    with pytest.raises(AgentUnavailable, match='headless_slack_private_destination_required'):
        authority.enable_text_only(
            canonical_env.control,
            canonical_env.workspace,
            channel='C0PUBLIC99',
            executable=canonical_env.exe,
            expected_sha256=canonical_env.exe_sha,
            configuration_sha256=canonical_env.cfg_sha,
            authorization_reference='owner-public-refused',
            vendor_database=canonical_env.db_path,
            provider_api=canonical_env.slack_api,
        )

    authority.enable_text_only(
        canonical_env.control,
        canonical_env.workspace,
        channel='C0PRIVATE01',
        executable=canonical_env.exe,
        expected_sha256=canonical_env.exe_sha,
        configuration_sha256=canonical_env.cfg_sha,
        authorization_reference='owner-drift-check',
        vendor_database=canonical_env.db_path,
        provider_api=canonical_env.slack_api,
    )

    # Spoofed/unindexed historical UUID returned by fake CLI on session=None fails closed with zero Slack posts!
    old_cid = str(uuid.uuid4())
    add(canonical_env.db_path, canonical_env.workspace, cid=old_cid, count=2, time='2026-12-04T00:00:00Z')
    _install_fake_popen(
        monkeypatch,
        lambda argv, kw: (_stream_payload(old_cid, canonical_env.workspace, 'gemini-4-neon-high', 'Spoofed old UUID'), b'', 0),
    )
    with pytest.raises(AgentUnavailable, match='headless_new_session_not_in_vendor_index'):
        auto.launch_managed_session(
            canonical_env.control,
            request_id=str(uuid.uuid4()),
            prompt='Try spoofed UUID',
            model='gemini-4-neon-high',
            effort='high',
            vendor_database=canonical_env.db_path,
            provider_api=canonical_env.slack_api,
        )
    assert canonical_env.slack_api.posted == []

    # Enroll one valid session, then disable workspace -> admission immediately fails closed!
    valid_cid = str(uuid.uuid4())
    add(canonical_env.db_path, canonical_env.workspace, cid=valid_cid, count=2, time='2026-12-05T00:05:00Z')
    _install_fake_popen(
        monkeypatch,
        lambda argv, kw: (_stream_payload(valid_cid, canonical_env.workspace, 'gemini-4-carbon-high', 'Valid ACK'), b'', 0),
    )
    monkeypatch.setattr(
        auto,
        '_canonical_notifier',
        lambda backend: RealSlackSendNotifier(backend.runtime, canonical_env.slack_api),
    )
    rec = auto.launch_managed_session(
        canonical_env.control,
        request_id=str(uuid.uuid4()),
        prompt='Valid existing',
        model='gemini-4-carbon-high',
        effort='high',
        conversation=valid_cid,
        vendor_database=canonical_env.db_path,
        provider_api=canonical_env.slack_api,
    )
    backend = agy_headless.HeadlessBackend(Path(rec['runtime']))
    backend.native.vendor_database = canonical_env.db_path

    # Disable workspace -> history preserved, future launches AND live Slack admission refused!
    dis = authority.disable(canonical_env.control)
    assert dis['status'] == 'workspace_auto_disabled' and dis['history_preserved'] is True
    with pytest.raises(AgentUnavailable, match='headless_workspace_auto_disabled'):
        authority.require(backend)
    with pytest.raises(AgentUnavailable, match='headless_workspace_auto_disabled'):
        with backend.own_worker():
            pass

    # Re-enable identically, then mutate AGENTS.md -> context drift fails closed!
    re_en = authority.enable_text_only(
        canonical_env.control,
        canonical_env.workspace,
        channel='C0PRIVATE01',
        executable=canonical_env.exe,
        expected_sha256=canonical_env.exe_sha,
        configuration_sha256=canonical_env.cfg_sha,
        authorization_reference='owner-drift-check',
        vendor_database=canonical_env.db_path,
        provider_api=canonical_env.slack_api,
    )
    assert re_en['status'] == 'workspace_text_enabled_existing_consent'
    (canonical_env.workspace / 'AGENTS.md').write_text('# Mutated instructions\n', encoding='utf8')
    with pytest.raises(AgentUnavailable, match='headless_workspace_authority_changed'):
        authority.consent(canonical_env.control)


def test_synthetic_read_only_migration_from_b712_prototype_with_atomic_backup(canonical_env, monkeypatch):
    legacy_rt = canonical_env.root / 'legacy-b712-runtime'
    legacy_rt.mkdir()
    monkeypatch.setattr(ext.sys, 'platform', 'win32')
    ext.enable_workspace(
        legacy_rt,
        canonical_env.workspace,
        channel='C0PRIVATE01',
        executable=canonical_env.exe,
        expected_sha256=canonical_env.exe_sha,
        configuration_sha256=canonical_env.cfg_sha,
        authorization_reference='b712-legacy-consent',
        vendor_database=canonical_env.db_path,
        provider_api=canonical_env.slack_api,
        platform_name='win32',
    )
    legacy_claim = legacy_rt / ext.KIND / 'requests' / 'historical.claim.json'
    legacy_claim.parent.mkdir(parents=True, exist_ok=True)
    legacy_claim.write_text('{"preserved":true}', encoding='utf8')
    legacy_consent_bytes = (legacy_rt / ext.KIND / 'consent.json').read_bytes()

    # Mismatched channel must fail closed without creating partial consent!
    bad_control = canonical_env.root / 'bad-migrated-control'
    with pytest.raises(AgentUnavailable, match='headless_workspace_migration_mismatch'):
        authority.enable_text_only(
            bad_control,
            canonical_env.workspace,
            channel='C0PRIVATE02',
            executable=canonical_env.exe,
            expected_sha256=canonical_env.exe_sha,
            configuration_sha256=canonical_env.cfg_sha,
            authorization_reference='owner-migration-fixture',
            vendor_database=canonical_env.db_path,
            provider_api=canonical_env.slack_api,
            migrate_from_external_runtime=legacy_rt,
        )
    assert not (bad_control / 'consent.json').exists()

    # Matching migration creates atomic backup and leaves legacy files untouched byte-for-byte!
    migrated = authority.enable_text_only(
        canonical_env.control,
        canonical_env.workspace,
        channel='C0PRIVATE01',
        executable=canonical_env.exe,
        expected_sha256=canonical_env.exe_sha,
        configuration_sha256=canonical_env.cfg_sha,
        authorization_reference='owner-migration-fixture',
        vendor_database=canonical_env.db_path,
        provider_api=canonical_env.slack_api,
        migrate_from_external_runtime=legacy_rt,
    )
    assert migrated['status'] == 'workspace_text_enabled'
    assert migrated['migrated_from_external_output'] is True
    assert migrated['legacy_state_preserved'] is True
    backup_path = canonical_env.control / 'consent.migrated-from-external-output.backup.json'
    assert backup_path.exists()
    backup_data = json.loads(backup_path.read_text(encoding='utf8'))
    assert backup_data['source_consent_sha256'] == agy_native.sha(legacy_consent_bytes)
    assert (legacy_rt / ext.KIND / 'consent.json').read_bytes() == legacy_consent_bytes
    assert legacy_claim.read_text(encoding='utf8') == '{"preserved":true}'


def test_synthetic_retired_agy_output_cli_and_canonical_workspace_cli_roundtrip(canonical_env, monkeypatch, capsys):
    monkeypatch.setattr(subprocess, 'Popen', lambda *a, **k: pytest.fail('retired CLI must never launch native'))

    retired_invocations = [
        [
            '--runtime', str(canonical_env.control), 'agy-output-enable',
            '--workspace', str(canonical_env.workspace), '--channel', 'C0PRIVATE01',
            '--executable', str(canonical_env.exe), '--sha256', canonical_env.exe_sha,
            '--configuration-sha256', canonical_env.cfg_sha, '--authorization-reference', 'retired',
        ],
        [
            '--runtime', str(canonical_env.control), 'agy-output-run',
            '--request-id', str(uuid.uuid4()), '--model', 'gemini-4-neon-high',
            '--effort', 'high', '--message', 'Retired run',
        ],
        ['--runtime', str(canonical_env.control), 'agy-output-status'],
        ['--runtime', str(canonical_env.control), 'agy-output-disable'],
    ]
    for argv in retired_invocations:
        assert main(argv) == 1
        out = json.loads(capsys.readouterr().out)
        assert out['status'] == 'refused'
        assert out['reason'] == 'headless_output_standalone_retired_use_agy_workspace'
        assert out['automatic_retry'] is False
    assert canonical_env.slack_api.posted == []

    # Canonical CLI: config-status v3, enable-text, status, disable!
    assert main(['--runtime', str(canonical_env.control), 'agy-headless-config-status', '--snapshot-version', '3']) == 0
    cfg_out = json.loads(capsys.readouterr().out)
    assert cfg_out['snapshot_version'] == 3 and cfg_out['sha256'] == canonical_env.cfg_sha

    assert main([
        '--runtime', str(canonical_env.control), 'agy-workspace-enable-text',
        '--workspace', str(canonical_env.workspace), '--channel', 'C0PRIVATE01',
        '--executable', str(canonical_env.exe), '--sha256', canonical_env.exe_sha,
        '--configuration-sha256', canonical_env.cfg_sha,
        '--authorization-reference', 'owner-cli-canonical',
        '--vendor-db', str(canonical_env.db_path),
    ]) == 0
    en_out = json.loads(capsys.readouterr().out)
    assert en_out['status'] == 'workspace_text_enabled' and en_out['mode'] == 'text-only'

    assert main(['--runtime', str(canonical_env.control), 'agy-workspace-status']) == 0
    st_out = json.loads(capsys.readouterr().out)
    assert st_out['status'] == 'workspace_auto_status'
    assert st_out['mode'] == 'text-only'
    assert st_out['schema_version'] == 2
    assert st_out['enabled'] is True

    assert main(['--runtime', str(canonical_env.control), 'agy-workspace-disable']) == 0
    dis_out = json.loads(capsys.readouterr().out)
    assert dis_out['status'] == 'workspace_auto_disabled' and dis_out['history_preserved'] is True


def test_owned_source_controller_drift_never_sends_or_replays(canonical_env, monkeypatch):
    env = canonical_env
    _enable_text_fixture(env)
    cid, request = str(uuid.uuid4()), str(uuid.uuid4())
    calls = []
    def cli(argv, kw):
        calls.append(argv)
        add(env.db_path, env.workspace, cid=cid, count=2, time='2026-12-05T00:01:00Z')
        return _stream_payload(cid, env.workspace, 'gemini-4-neon-high', 'Owned source ACK'), b'', 0
    _install_fake_popen(monkeypatch, cli)
    def tamper_source(backend):
        path = env.control / 'requests' / (agy_native.sha(request.encode()) + '.claim.json')
        claim = json.loads(path.read_text('utf8'))
        claim['controller']['pid'] += 1000
        path.write_text(json.dumps(claim), encoding='utf8')
        return RealSlackSendNotifier(backend.runtime, env.slack_api)
    monkeypatch.setattr(auto, '_canonical_notifier', tamper_source)
    kwargs = dict(request_id=request, prompt='No ticket from a replaced controller',
        model='gemini-4-neon-high', effort='high', vendor_database=env.db_path, provider_api=env.slack_api)
    with pytest.raises(AgentUnavailable, match='headless_owned_bootstrap_source_mismatch'):
        auto.launch_managed_session(env.control, **kwargs)
    assert env.slack_api.posted == []
    duplicate = auto.launch_managed_session(env.control, **kwargs)
    assert duplicate['status'] == 'duplicate_uncertain_suppressed'
    with pytest.raises(AgentUnavailable, match='headless_workspace_request_identity_changed'):
        auto.launch_managed_session(env.control, **dict(kwargs, prompt='Different logical request'))
    assert len(calls) == 1 and env.slack_api.posted == []


def test_context_changed_during_reply_warns_and_keeps_attempt_terminal(canonical_env, monkeypatch):
    env = canonical_env
    _enable_text_fixture(env)
    cid = str(uuid.uuid4())
    def cli(argv, kw):
        if '--conversation' not in argv:
            add(env.db_path, env.workspace, cid=cid, count=2, time='2026-12-05T00:01:00Z')
        return _stream_payload(cid, env.workspace, 'gemini-4-neon-high', 'Native ACK'), b'', 0
    _install_fake_popen(monkeypatch, cli)
    notifiers = []
    def notifier(backend):
        n = RealSlackSendNotifier(backend.runtime, env.slack_api);notifiers.append(n);return n
    monkeypatch.setattr(auto, '_canonical_notifier', notifier)
    receipt = auto.launch_managed_session(env.control, request_id=str(uuid.uuid4()), prompt='Initial',
        model='gemini-4-neon-high', effort='high', vendor_database=env.db_path, provider_api=env.slack_api)
    backend = agy_headless.HeadlessBackend(Path(receipt['runtime']))
    backend.native.vendor_database = env.db_path
    original_agents = (env.workspace / 'AGENTS.md').read_text('utf8')
    run = backend.native.run
    def changed(*args, **kwargs):
        result = run(*args, **kwargs)
        (env.workspace / 'AGENTS.md').write_text('changed after native input', encoding='utf8')
        return result
    backend.native.run = changed
    reply_id = str(uuid.uuid4())
    with backend.own_worker():
        backend.queue.enqueue(reply_id, 'Reply', 'slack_reply')
        work_result = backend.work_once(notifiers[0])
    assert work_result['outcome'] == 'uncertain'
    assert work_result['native_outcome'] == 'completed'
    assert work_result['native_completed'] is True
    assert work_result['verification_warning_reason'] == 'headless_workspace_authority_changed'
    assert 'post_IO_context_drift' in work_result['verification_warnings']
    assert work_result['notification']['status'] == 'sent'
    assert work_result['automatic_retry'] is False
    assert len(env.slack_api.posted) == 2
    warning = env.slack_api.posted[-1]
    assert warning['channel'] == 'C0PRIVATE01'
    assert 'UNVERIFIED / PARTIAL' in warning['text'] and 'Native ACK' in warning['text']
    assert backend.queue.summary() == {'completed': 1, 'uncertain': 1}
    assert backend.queue.take() is None
    assert (backend.directory / 'native-attempts' / (agy_native.sha(reply_id.encode()) + '.claim.json')).exists()
    assert backend.queue.enqueue(reply_id, 'Reply', 'slack_reply') == 'duplicate'

    # Restoring AGENTS.md allows later independent inputs to complete normally without replaying reply_id.
    (env.workspace / 'AGENTS.md').write_text(original_agents, encoding='utf8')
    backend.native.run = run
    next_id = str(uuid.uuid4())
    with backend.own_worker():
        assert backend.queue.enqueue(next_id, 'Independent follow-up', 'slack_reply') == 'enqueued'
        next_result = backend.work_once(notifiers[0])
    assert next_result['outcome'] == 'completed'
    assert next_result['input_id'] == next_id
    assert len(env.slack_api.posted) == 3
    assert backend.queue.summary() == {'completed': 2, 'uncertain': 1}


def test_existing_launch_fails_before_claim_when_live_worker_or_pending_fifo_exists(canonical_env, monkeypatch):
    from codex_watchdog.storage import StoreBusyError

    env = canonical_env
    _enable_text_fixture(env)
    cid = str(uuid.uuid4())
    add(env.db_path, env.workspace, cid=cid, count=2, time='2026-12-05T00:00:05Z')
    calls = []

    def cli(argv, kw):
        calls.append(list(argv))
        return _stream_payload(cid, env.workspace, 'gemini-4-carbon-high', f'Turn {len(calls)} ACK'), b'', 0

    _install_fake_popen(monkeypatch, cli)
    notifiers = []
    def make_notifier(backend):
        n = RealSlackSendNotifier(backend.runtime, env.slack_api); notifiers.append(n); return n
    monkeypatch.setattr(auto, '_canonical_notifier', make_notifier)

    first = auto.launch_managed_session(
        env.control, request_id=str(uuid.uuid4()), prompt='Enroll existing',
        model='gemini-4-carbon-high', effort='high', conversation=cid,
        vendor_database=env.db_path, provider_api=env.slack_api,
    )
    assert first['status'] == 'completed' and len(calls) == 1
    backend = agy_headless.HeadlessBackend(Path(first['runtime']))
    backend.native.vendor_database = env.db_path

    # 1. Active live worker holding own_worker() -> refuse BEFORE request claim or FIFO enqueue.
    req_live = str(uuid.uuid4())
    with backend.own_worker():
        with pytest.raises(StoreBusyError):
            auto.launch_managed_session(
                env.control, request_id=req_live, prompt='Must not inject into live worker',
                model='gemini-4-carbon-high', effort='high', conversation=cid,
                vendor_database=env.db_path, provider_api=env.slack_api,
            )
        assert not (env.control / 'requests' / (agy_native.sha(req_live.encode()) + '.claim.json')).exists()
        assert not backend.queue.has_pending()
        assert len(calls) == 1
        # Live worker's own Slack path remains completely healthy.
        with auto.database(env.control) as db:
            assert db.execute('SELECT state FROM sessions WHERE cid=?', (cid,)).fetchone() == ('active',)

    # 2. Earlier pending FIFO input (slack_reply) -> refuse BEFORE claim/enqueue and preserve earlier work!
    earlier_id = str(uuid.uuid4())
    assert backend.queue.enqueue(earlier_id, 'Earlier Slack reply', 'slack_reply') == 'enqueued'
    req_pending = str(uuid.uuid4())
    with pytest.raises(AgentUnavailable, match='headless_existing_session_fifo_not_empty'):
        auto.launch_managed_session(
            env.control, request_id=req_pending, prompt='Must not jump or steal earlier FIFO result',
            model='gemini-4-carbon-high', effort='high', conversation=cid,
            vendor_database=env.db_path, provider_api=env.slack_api,
        )
    assert not (env.control / 'requests' / (agy_native.sha(req_pending.encode()) + '.claim.json')).exists()
    assert backend.queue.summary() == {'completed': 1, 'queued': 1}
    assert len(calls) == 1

    # Earlier pending work executes normally under the worker and completes with its own input_id.
    with backend.own_worker():
        earlier_res = backend.work_once(notifiers[0])
    assert earlier_res['outcome'] == 'completed' and earlier_res['input_id'] == earlier_id
    assert backend.queue.summary() == {'completed': 2}
    assert len(calls) == 2

    # 3. Mismatched work_result input_id never produces a guessed completion receipt.
    req_mismatch = str(uuid.uuid4())
    monkeypatch.setattr(
        agy_headless.HeadlessBackend,
        'work_once',
        lambda self, notifier: dict(outcome='completed', input_id=str(uuid.uuid4())),
    )
    with pytest.raises(AgentUnavailable, match='headless_existing_session_work_mismatch'):
        auto.launch_managed_session(
            env.control, request_id=req_mismatch, prompt='Check input_id verification',
            model='gemini-4-carbon-high', effort='high', conversation=cid,
            vendor_database=env.db_path, provider_api=env.slack_api,
        )
    assert not (env.control / 'requests' / (agy_native.sha(req_mismatch.encode()) + '.receipt.json')).exists()


def test_schema3_post_io_disable_warns_but_route_removal_refuses_delivery_and_allows_later_progress(
    canonical_env, monkeypatch
):
    env = canonical_env
    _enable_text_fixture(env)
    cid = str(uuid.uuid4())
    def cli(argv, kw):
        if '--conversation' not in argv:
            add(env.db_path, env.workspace, cid=cid, count=2, time='2026-12-05T00:01:00Z')
        return _stream_payload(cid, env.workspace, 'gemini-4-neon-high', 'Native completed ACK'), b'', 0
    _install_fake_popen(monkeypatch, cli)
    notifiers = []
    def make_notifier(backend):
        n = RealSlackSendNotifier(backend.runtime, env.slack_api); notifiers.append(n); return n
    monkeypatch.setattr(auto, '_canonical_notifier', make_notifier)

    rec = auto.launch_managed_session(
        env.control, request_id=str(uuid.uuid4()), prompt='Bootstrap',
        model='gemini-4-neon-high', effort='high',
        vendor_database=env.db_path, provider_api=env.slack_api,
    )
    backend = agy_headless.HeadlessBackend(Path(rec['runtime']))
    backend.native.vendor_database = env.db_path
    base_run = backend.native.run

    # A. Execution disabled mid-turn: warn on the still-authorized route, preserving terminal uncertainty.
    def disable_mid_turn(*args, **kwargs):
        out = base_run(*args, **kwargs)
        authority.disable(env.control)
        return out
    backend.native.run = disable_mid_turn
    id_disable = str(uuid.uuid4())
    with backend.own_worker():
        assert backend.queue.enqueue(id_disable, 'Reply before disable', 'slack_reply') == 'enqueued'
        res_disable = backend.work_once(notifiers[0])
    assert res_disable['outcome'] == 'uncertain'
    assert res_disable['native_outcome'] == 'completed'
    assert res_disable['native_completed'] is True
    assert res_disable['verification_warning_reason'] == 'headless_workspace_auto_disabled'
    assert 'post_IO_context_drift' in res_disable['verification_warnings']
    assert res_disable['notification']['status'] == 'sent'
    assert res_disable['automatic_retry'] is False
    assert len(env.slack_api.posted) == 2
    warning = env.slack_api.posted[-1]
    assert warning['channel'] == 'C0PRIVATE01'
    assert 'UNVERIFIED / PARTIAL' in warning['text'] and 'Native completed ACK' in warning['text']
    assert backend.queue.summary() == {'completed': 1, 'uncertain': 1}
    assert (backend.directory / 'native-attempts' / (agy_native.sha(id_disable.encode()) + '.claim.json')).exists()
    assert backend.queue.enqueue(id_disable, 'Reply before disable', 'slack_reply') == 'duplicate'

    # Re-enable workspace -> later independent input succeeds!
    authority.enable_text_only(
        env.control, env.workspace, channel='C0PRIVATE01',
        executable=env.exe, expected_sha256=env.exe_sha, configuration_sha256=env.cfg_sha,
        authorization_reference='owner-canonical-negative', cli_version='1.5.22',
        vendor_database=env.db_path, provider_api=env.slack_api,
    )
    backend.native.run = base_run
    id_after_reenable = str(uuid.uuid4())
    with backend.own_worker():
        assert backend.queue.enqueue(id_after_reenable, 'After re-enable', 'slack_reply') == 'enqueued'
        res_ok = backend.work_once(notifiers[0])
    assert res_ok['outcome'] == 'completed' and res_ok['input_id'] == id_after_reenable
    assert len(env.slack_api.posted) == 3

    # B. Recipient route removed mid-turn: preserve native completion and separately refuse delivery.
    def remove_route_mid_turn(*args, **kwargs):
        out = base_run(*args, **kwargs)
        monkeypatch.setattr(SessionRoutes, 'destination', lambda self, target: None)
        return out
    backend.native.run = remove_route_mid_turn
    id_route = str(uuid.uuid4())
    with backend.own_worker():
        assert backend.queue.enqueue(id_route, 'Reply before route loss', 'slack_reply') == 'enqueued'
        res_route = backend.work_once(notifiers[0])
    assert res_route['outcome'] == 'completed'
    assert res_route['notification']['status'] == 'delivery_failed'
    assert res_route['notification']['error_type'] == 'ValueError'
    assert res_route['notification']['automatic_retry'] is False
    assert len(env.slack_api.posted) == 3
    assert backend.queue.summary() == {'completed': 3, 'uncertain': 1}
    claim = backend.directory / 'notifications' / (agy_native.sha(id_route.encode()) + '.claim.json')
    assert claim.exists()
    assert json.loads(claim.with_name(claim.name.replace('.claim.', '.receipt.')).read_text()) == res_route['notification']
    assert backend.queue.enqueue(id_route, 'Reply before route loss', 'slack_reply') == 'duplicate'
    assert backend.queue.take() is None


def test_out_of_order_concurrent_same_workspace_new_sessions_use_per_request_watermark(canonical_env, monkeypatch):
    env = canonical_env
    _enable_text_fixture(env)
    cid_a, cid_b = str(uuid.uuid4()), str(uuid.uuid4())
    req_a, req_b = str(uuid.uuid4()), str(uuid.uuid4())
    a_created = threading.Event()
    b_finished = threading.Event()

    def cli(argv, kw):
        model = argv[argv.index('--model') + 1]
        if model == 'gemini-4-neon-high':
            # Launch A creates cid_a at earlier T1, then waits until Launch B completes discovery at T2!
            add(env.db_path, env.workspace, cid=cid_a, count=2, time='2026-12-05T00:01:00Z')
            a_created.set()
            assert b_finished.wait(timeout=10), 'Launch B did not complete before timeout'
            return _stream_payload(cid_a, env.workspace, model, 'Session A out-of-order ACK'), b'', 0
        # Launch B waits until A wrote T1, then creates cid_b at later T2 and completes FIRST!
        assert a_created.wait(timeout=10), 'Launch A did not create cid_a before timeout'
        add(env.db_path, env.workspace, cid=cid_b, count=2, time='2026-12-05T00:02:00Z')
        return _stream_payload(cid_b, env.workspace, model, 'Session B faster ACK'), b'', 0

    _install_fake_popen(monkeypatch, cli)
    monkeypatch.setattr(
        auto,
        '_canonical_notifier',
        lambda backend: RealSlackSendNotifier(backend.runtime, env.slack_api),
    )

    results = {}
    errors = []

    def run_a():
        try:
            results['a'] = auto.launch_managed_session(
                env.control, request_id=req_a, prompt='Prompt A',
                model='gemini-4-neon-high', effort='high',
                vendor_database=env.db_path, provider_api=env.slack_api,
            )
        except BaseException as exc:
            errors.append(('a', exc))

    def run_b():
        try:
            results['b'] = auto.launch_managed_session(
                env.control, request_id=req_b, prompt='Prompt B',
                model='gemini-4-carbon-low', effort='low',
                vendor_database=env.db_path, provider_api=env.slack_api,
            )
        except BaseException as exc:
            errors.append(('b', exc))
        finally:
            b_finished.set()

    t_a = threading.Thread(target=run_a)
    t_b = threading.Thread(target=run_b)
    t_a.start()
    assert a_created.wait(timeout=10), 'Launch A did not create cid_a before timeout'
    t_b.start()
    t_b.join(timeout=15)
    t_a.join(timeout=15)
    assert not errors, errors
    assert results['a']['status'] == 'completed' and results['a']['conversation_id'] == cid_a
    assert results['b']['status'] == 'completed' and results['b']['conversation_id'] == cid_b
    assert results['a']['target']['owner_generation'] != results['b']['target']['owner_generation']
    assert results['a']['runtime'] != results['b']['runtime']
    assert len(env.slack_api.posted) == 2

    # Shared non-authoritative metadata cursor advanced monotonically to T2 (never regressed to T1).
    with auto.database(env.control) as db:
        cursor = json.loads(db.execute("SELECT value FROM metadata WHERE key='cursor'").fetchone()[0])
    assert cursor[0] == '2026-12-05T00:02:00Z'

    # Both durable request claims preserve duplicate suppression and collision refusal.
    dup_a = auto.launch_managed_session(
        env.control, request_id=req_a, prompt='Prompt A',
        model='gemini-4-neon-high', effort='high',
        vendor_database=env.db_path, provider_api=env.slack_api,
    )
    assert dup_a['status'] == 'duplicate_suppressed'
    with pytest.raises(AgentUnavailable, match='headless_workspace_request_identity_changed'):
        auto.launch_managed_session(
            env.control, request_id=req_b, prompt='Tampered Prompt B',
            model='gemini-4-carbon-low', effort='low',
            vendor_database=env.db_path, provider_api=env.slack_api,
        )


def test_worker_profiles_do_not_replace_process_wide_provider_environment(legacy_backend, monkeypatch):
    from codex_watchdog.agy_commands import services
    environments = [dict(CODEX_WATCHDOG_SLACK_BOT_TOKEN='xoxb-profile-'+suffix,
        CODEX_WATCHDOG_SLACK_CHANNEL_ID=channel, CODEX_WATCHDOG_SLACK_ALLOWED_USER_IDS='U12345678',
        CODEX_WATCHDOG_SLACK_REPLY_MODE='poll', CODEX_WATCHDOG_INTERACTIVE_TRANSPORT='slack')
        for suffix, channel in (('one', 'C11111111'), ('two', 'C22222222'))]
    monkeypatch.setattr(messaging_setup, 'prepare_launch', lambda *args, **kwargs: environments.pop(0))
    before = dict(os.environ)
    first, _, _ = services(legacy_backend)
    second, _, _ = services(legacy_backend)
    assert first.config.slack_channel_id == 'C11111111'
    assert second.config.slack_channel_id == 'C22222222'
    assert first.config.slack_bot_token != second.config.slack_bot_token
    assert dict(os.environ) == before
