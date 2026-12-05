"""Focused synthetic source tests for unified Gemini CLI Slack presentation.

Verifies that managed agy-headless and consented outbound-only agy-external-output
share ONE common ordered presentation header while preserving strict routing
authority separation (no fabricated relay_target, no fake Reply instruction,
no SessionRoutes registration for outbound-only outputs).

All provider/Slack clients and native streams here are mocked source checks
only and do NOT substitute for live native CLI or real Slack acceptance.
"""
from dataclasses import replace
import io
import json
import os
from pathlib import Path
import subprocess
from types import SimpleNamespace
import uuid

import pytest

from codex_watchdog import (
    agy_external_output as ext,
    agy_native,
    agy_observation as observation,
    agy_presentation as view,
)
from codex_watchdog.notifications import (
    EnvironmentNotifier,
    NotificationConfig,
    NotificationEvent,
)
from codex_watchdog.slack_mapping import SlackThreadStore
from test_agy_external_output import (
    RecordingNotifier,
    _install_fake_popen,
    _stream_payload,
    env as ext_env,
)
from test_agy_headless import backend
from test_agy_observation import add
from test_agy_presentation import bind, git, notifier as managed_notifier
from test_agy_slack_binding import DEST, stamp


def _field_order(text):
    prefixes = ('Machine:', 'Workspace:', 'Git repo:', 'Root:', 'Session:', 'Model:')
    positions = []
    for prefix in prefixes:
        idx = text.find(prefix)
        assert idx != -1, f'missing {prefix} in:\n{text}'
        positions.append(idx)
    assert positions == sorted(positions), f'out-of-order fields in:\n{text}'
    assert text.count('Machine:') == 1, f'duplicate Machine header in:\n{text}'


def test_synthetic_managed_and_external_share_exact_ordered_header_and_distinct_reply_contract(
    backend, ext_env, monkeypatch
):
    # 1. Managed original B path (HeadlessBackend.work_once -> EnvironmentNotifier._slack_message).
    receiver, _ = bind(backend)
    managed_events = []
    backend.native.run = lambda *a, **k: dict(
        outcome='completed',
        model='gemini-4-neon-high',
        response='Managed B verified ACK',
        response_sha256='b' * 64,
        conversation_id=backend.target.thread_id,
    )
    with backend.own_worker():
        backend.queue.enqueue('req-managed-1', 'Fixture prompt', 'slack_reply')
        backend.work_once(
            SimpleNamespace(
                notify=lambda e: managed_events.append(e)
                or SimpleNamespace(to_dict=lambda: dict(status='sent'))
            )
        )
    assert len(managed_events) == 1
    m_event = managed_events[0]
    m_legacy = replace(m_event, presentation=None)
    assert m_event.event_fingerprint() == m_legacy.event_fingerprint()
    assert m_event.dedupe_key() == m_legacy.dedupe_key()

    m_channel, m_target, m_payload, _ = managed_notifier(
        backend, receiver.thread_store
    )._slack_message(m_event)
    assert m_channel == DEST and m_target == backend.target
    m_text = m_payload['text']
    _field_order(m_text)
    assert f'Session: {backend.target.thread_id} (agy-headless)' in m_text
    assert 'Model: gemini-4-neon-high (effort: high)' in m_text
    assert 'Managed B verified ACK' in m_text
    assert view.MANAGED_REPLY_NOTICE in m_text
    assert view.OUTBOUND_ONLY_NOTICE not in m_text

    # 2. Consented external Carbon High path (agy_external_output -> EnvironmentNotifier._slack_message).
    nuq_cid = str(uuid.uuid4())
    add(ext_env.db_path, ext_env.workspace, cid=nuq_cid, count=2, time='2026-12-05T00:00:01Z')
    ext.enable_workspace(
        ext_env.runtime,
        ext_env.workspace,
        channel='C0PRIVATE01',
        executable=ext_env.exe,
        expected_sha256=ext_env.exe_sha,
        configuration_sha256=ext_env.cfg_sha,
        authorization_reference='owner-unified-test',
        allowed_conversations=[nuq_cid],
        vendor_database=ext_env.db_path,
        platform_name='win32',
    )
    _install_fake_popen(
        monkeypatch,
        lambda argv, kw: (
            _stream_payload(
                nuq_cid,
                ext_env.workspace,
                'gemini-4-carbon-high',
                f'Carbon High ACK at {ext_env.workspace} xoxb-999999-secret',
            ),
            b'',
            0,
        ),
    )
    rec = RecordingNotifier(ext_env.runtime, channel='C0PRIVATE01')
    result = ext.run_and_notify(
        ext_env.runtime,
        request_id=str(uuid.uuid4()),
        prompt='Reply ACK',
        model='gemini-4-carbon-high',
        effort='high',
        conversation=nuq_cid,
        vendor_database=ext_env.db_path,
        notifier=rec,
        platform_name='win32',
    )
    assert result['status'] == 'completed_and_notified'
    assert len(rec.events) == 1
    _, ext_event = rec.events[0]
    assert ext_event.relay_target is None and ext_event.source_thread_id == nuq_cid

    # Render through REAL EnvironmentNotifier._slack_message + mocked chat.postMessage!
    monkeypatch.setattr(view.Path, 'home', lambda: ext_env.root)
    ext_store = SlackThreadStore(ext_env.runtime / 'slack-threads.json')
    ext_cfg = NotificationConfig(
        slack_bot_token='xoxb-fixture',
        slack_channel_id='C0PRIVATE01',
        slack_allowed_user_ids=('U12345678',),
        slack_reply_mode='poll',
    )
    ext_notifier = EnvironmentNotifier(ext_env.runtime, ext_cfg, slack_thread_store=ext_store)
    e_channel, e_target, e_payload, _ = ext_notifier._slack_message(ext_event)
    assert e_channel == 'C0PRIVATE01'
    assert e_target is None
    e_text = e_payload['text']
    _field_order(e_text)
    assert f'Workspace: {ext_env.workspace.name}' in e_text
    assert 'Git repo: not a verified Git repository' in e_text
    assert f'Root: ~{os.sep}{ext_env.workspace.name}' in e_text
    assert f'Session: {nuq_cid} (agy-external-output)' in e_text
    assert 'Model: gemini-4-carbon-high (effort: high)' in e_text
    assert view.OUTBOUND_ONLY_NOTICE in e_text
    assert view.MANAGED_REPLY_NOTICE not in e_text
    assert 'Reply in this Slack thread' not in e_text
    assert str(ext_env.workspace) not in e_text and 'xoxb-999999-secret' not in e_text
    assert '[local path]' in e_text and '[redacted token]' in e_text

    # Calling _send_slack directly must NOT register any SlackThreadStore / SessionRoutes mapping.
    posts = []
    ext_notifier.slack_api_post = (
        lambda token, method, payload, timeout: posts.append(payload)
        or dict(ok=True, channel='C0PRIVATE01', ts=stamp(50))
    )
    ext_notifier._send_slack(ext_event)
    assert len(posts) == 1 and posts[0]['channel'] == 'C0PRIVATE01'
    assert ext_store.lookup_thread('C0PRIVATE01', stamp(50)) is None


def test_synthetic_external_header_verifies_exact_root_git_repo_and_rejects_parent_repo(ext_env):
    cid = str(uuid.uuid4())
    ext.enable_workspace(
        ext_env.runtime,
        ext_env.workspace,
        channel='C0PRIVATE01',
        executable=ext_env.exe,
        expected_sha256=ext_env.exe_sha,
        configuration_sha256=ext_env.cfg_sha,
        authorization_reference='owner-git-check',
        vendor_database=ext_env.db_path,
        platform_name='win32',
    )
    consent = ext.load_consent(ext_env.runtime)
    ws_id = ext.KIND + ':' + agy_native.sha((consent['workspace']['identity'] + '\0' + cid).encode())[:24]

    # 1. Parent directory has .git, but consented child workspace does NOT -> must NOT adopt parent repo.
    git(ext_env.root, 'init')
    parent_only = view.external_identity_header(
        ext_env.runtime, ws_id, cid, model='gemini-4-carbon-high', effort='high', expected_channel='C0PRIVATE01'
    )
    assert 'Git repo: not a verified Git repository' in parent_only

    # 2. Exact consented root has local .git without remote.
    git(ext_env.workspace, 'init')
    local_repo = view.external_identity_header(
        ext_env.runtime, ws_id, cid, model='gemini-4-carbon-high', effort='high', expected_channel='C0PRIVATE01'
    )
    assert 'Git repo: local test repository / no verified remote' in local_repo

    # 3. Exact consented root with verified GitHub origin remote.
    git(ext_env.workspace, 'remote', 'add', 'origin', 'https://github.com/example/nuq-verified.git')
    verified_repo = view.external_identity_header(
        ext_env.runtime, ws_id, cid, model='gemini-4-carbon-high', effort='high', expected_channel='C0PRIVATE01'
    )
    assert f'Git repo: {ext_env.workspace.name} (github.com/example/nuq-verified)' in verified_repo


def test_synthetic_external_header_withholds_on_consent_drift_wrong_channel_or_webhook_and_rejects_spoofing(
    backend, ext_env
):
    cid = str(uuid.uuid4())
    ext.enable_workspace(
        ext_env.runtime,
        ext_env.workspace,
        channel='C0PRIVATE01',
        executable=ext_env.exe,
        expected_sha256=ext_env.exe_sha,
        configuration_sha256=ext_env.cfg_sha,
        authorization_reference='owner-withhold',
        vendor_database=ext_env.db_path,
        platform_name='win32',
    )
    consent = ext.load_consent(ext_env.runtime)
    ws_id = ext.KIND + ':' + agy_native.sha((consent['workspace']['identity'] + '\0' + cid).encode())[:24]

    # Wrong channel, wrong workspace_id, or webhook (mapped=False) must withhold all private fields.
    wrong_ch = view.external_identity_header(
        ext_env.runtime, ws_id, cid, model='gemini-4-neon-high', effort='high', expected_channel='C0WRONG0009'
    )
    wrong_ws = view.external_identity_header(
        ext_env.runtime, 'agy-external-output:' + '0' * 24, cid, model='gemini-4-neon-high', effort='high', expected_channel='C0PRIVATE01'
    )
    webhook_hdr = view.external_identity_header(
        ext_env.runtime, ws_id, cid, model='gemini-4-neon-high', effort='high', expected_channel=None, mapped=False
    )
    for text in (wrong_ch, wrong_ws, webhook_hdr):
        assert 'Workspace: agy-external-output:' in text
        assert 'Git repo: not a verified Git repository' in text
        assert 'Root: withheld' in text
        assert ext_env.workspace.name not in text

    # Disabled consent withholds private fields.
    ext.disable_workspace(ext_env.runtime)
    disabled_hdr = view.external_identity_header(
        ext_env.runtime, ws_id, cid, model='gemini-4-neon-high', effort='high', expected_channel='C0PRIVATE01'
    )
    assert 'Root: withheld (consent unavailable)' in disabled_hdr

    # Invalid / spoofed GeminiPresentation descriptors fail closed.
    for bad_kwargs in (
        dict(agent_kind='codex', conversation_id=cid),
        dict(agent_kind='agy-external-output', conversation_id='not-a-uuid'),
        dict(agent_kind='agy-external-output', conversation_id=cid, model='gemini-auto-high', effort='high'),
        dict(agent_kind='agy-external-output', conversation_id=cid, model='gemini-4-neon-high', effort='turbo'),
        dict(agent_kind='agy-external-output', conversation_id=cid, model=None, effort='high'),
        dict(agent_kind='agy-external-output', conversation_id=cid, model='<@U12345>'),
    ):
        with pytest.raises((ValueError, Exception)):
            view.GeminiPresentation(**bad_kwargs)

    # External presentation cannot carry a managed relay_target; managed presentation cannot mismatch thread_id.
    with pytest.raises(ValueError, match='external presentation cannot carry a managed relay target'):
        NotificationEvent(
            backend.target.workspace_id,
            'agy_headless_result',
            'a' * 64,
            'subject',
            'body',
            relay_target=backend.target,
            source_thread_id=backend.target.thread_id,
            presentation=view.GeminiPresentation('agy-external-output', backend.target.thread_id),
        )
    with pytest.raises(ValueError, match='does not match managed relay target'):
        NotificationEvent(
            backend.target.workspace_id,
            'agy_headless_result',
            'a' * 64,
            'subject',
            'body',
            relay_target=backend.target,
            source_thread_id=backend.target.thread_id,
            presentation=view.GeminiPresentation('agy-headless', str(uuid.uuid4())),
        )


def test_synthetic_auto_discovered_sessions_and_restart_dedup_use_unified_presentation(ext_env, monkeypatch):
    ext.enable_workspace(
        ext_env.runtime,
        ext_env.workspace,
        channel='C0PRIVATE01',
        executable=ext_env.exe,
        expected_sha256=ext_env.exe_sha,
        configuration_sha256=ext_env.cfg_sha,
        authorization_reference='owner-auto-unified',
        vendor_database=ext_env.db_path,
        platform_name='win32',
    )
    monkeypatch.setattr(
        observation.PassiveObserver,
        'include',
        lambda self, cid: pytest.fail('new-session discovery must never call observer.include'),
    )
    cid1, cid2 = str(uuid.uuid4()), str(uuid.uuid4())
    seq = [(cid1, '2026-12-05T00:10:00Z'), (cid2, '2026-12-05T00:11:00Z')]
    idx = [0]

    def fake_new(argv, kw):
        cid, ts = seq[idx[0]]
        idx[0] += 1
        model = argv[argv.index('--model') + 1]
        add(ext_env.db_path, ext_env.workspace, cid=cid, count=2, time=ts)
        return _stream_payload(cid, ext_env.workspace, model, f'Auto ACK {model}'), b'', 0

    _install_fake_popen(monkeypatch, fake_new)
    rec = RecordingNotifier(ext_env.runtime, channel='C0PRIVATE01')
    req1, req2 = str(uuid.uuid4()), str(uuid.uuid4())

    r1 = ext.run_and_notify(
        ext_env.runtime,
        request_id=req1,
        prompt='Say ACK',
        model='gemini-4-neon-high',
        effort='high',
        conversation=None,
        vendor_database=ext_env.db_path,
        notifier=rec,
        platform_name='win32',
    )
    r2 = ext.run_and_notify(
        ext_env.runtime,
        request_id=req2,
        prompt='Say ACK',
        model='gemini-4-carbon-low',
        effort='low',
        conversation=None,
        vendor_database=ext_env.db_path,
        notifier=rec,
        platform_name='win32',
    )
    assert r1['status'] == 'completed_and_notified' and r2['status'] == 'completed_and_notified'
    assert r1['auto_discovery']['discovered_automatically'] is True
    assert r2['auto_discovery']['discovered_automatically'] is True

    # Render both through real EnvironmentNotifier._slack_message.
    cfg = NotificationConfig(
        slack_bot_token='xoxb-fixture',
        slack_channel_id='C0PRIVATE01',
        slack_allowed_user_ids=('U12345678',),
        slack_reply_mode='poll',
    )
    real_notifier = EnvironmentNotifier(ext_env.runtime, cfg)
    _, t1, p1, _ = real_notifier._slack_message(rec.events[0][1])
    _, t2, p2, _ = real_notifier._slack_message(rec.events[1][1])
    assert t1 is None and t2 is None
    _field_order(p1['text'])
    _field_order(p2['text'])
    assert f'Session: {cid1} (agy-external-output)' in p1['text']
    assert 'Model: gemini-4-neon-high (effort: high)' in p1['text']
    assert f'Session: {cid2} (agy-external-output)' in p2['text']
    assert 'Model: gemini-4-carbon-low (effort: low)' in p2['text']
    assert view.OUTBOUND_ONLY_NOTICE in p1['text'] and view.OUTBOUND_ONLY_NOTICE in p2['text']

    # Repeat req1 after simulated restart -> suppressed before native or notifier.
    monkeypatch.setattr(subprocess, 'Popen', lambda *a, **k: pytest.fail('duplicate must not call Popen'))
    dup = ext.run_and_notify(
        ext_env.runtime,
        request_id=req1,
        prompt='Say ACK',
        model='gemini-4-neon-high',
        effort='high',
        conversation=None,
        vendor_database=ext_env.db_path,
        notifier=rec,
        platform_name='win32',
    )
    assert dup['status'] == 'duplicate_request_suppressed' and len(rec.events) == 2
