"""Focused synthetic source tests for opt-in Windows headless CLI output delivery.

All native stream captures and provider/Slack clients in this module are mocked
source checks only and do NOT substitute for live Windows native CLI or real
Slack bot-message acceptance.
"""
from dataclasses import dataclass
import io
import json
from pathlib import Path
import sqlite3
import subprocess
from types import SimpleNamespace
import uuid

import pytest

from codex_watchdog import (
    agy_external_output as ext,
    agy_native,
    agy_observation as observation,
    agy_presence,
)
from codex_watchdog.agent_dispatch import AgentUnavailable
from codex_watchdog.cli import build_parser, main
from codex_watchdog.notifications import NotificationEvent, NotificationResult
from test_agy_observation import add


def _vendor_db(path):
    with sqlite3.connect(path) as db:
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
    return path


def _fake_provider_context(channel, *, team_id='T_SYNTH', bot_user_id='U_BOT', scope='C_SCOPE'):
    return dict(
        team_id=team_id,
        bot_user_id=bot_user_id,
        scope=scope,
        channel=channel,
        human_ids=['U_OWNER'],
    )


def _stream_payload(cid, cwd, model, response_text, *, permission_mode='strict', tool_info=None, status='SUCCESS'):
    step_agent = dict(conversation_id=cid, step_index=2, state='DONE', step_type='agent_response')
    if tool_info is not None:
        step_agent['tool_info'] = tool_info
    rows = [
        dict(event='init', conversation_id=cid, init=dict(model=model, permission_mode=permission_mode, cwd=str(cwd))),
        dict(event='step_update', step_update=dict(conversation_id=cid, step_index=1, state='DONE', step_type='user_input')),
        dict(event='step_update', step_update=step_agent),
        dict(event='result', result=dict(conversation_id=cid, status=status, response=response_text, num_turns=1)),
    ]
    return ('\n'.join(json.dumps(row) for row in rows) + '\n').encode('utf8')


class RecordingNotifier:
    """Mocked provider notifier for source checks only (not native Slack acceptance)."""

    def __init__(self, runtime, *, channel='C_PRIVATE', status='sent'):
        self.runtime = runtime
        self.channel = channel
        self.status = status
        self.events = []

    def notify(self, event: NotificationEvent) -> NotificationResult:
        self.events.append((self.channel, event))
        return NotificationResult(
            status=self.status,
            channel='slack',
            event_fingerprint=event.event_fingerprint(),
            duplicate=False,
            attempted_channels=('slack',),
            configuration_issues=(),
            state_path=self.runtime / 'notifications-state.json',
            state_persisted=True,
        )


@pytest.fixture
def env(tmp_path, monkeypatch):
    root = tmp_path.resolve()
    runtime = root / 'output-runtime'
    runtime.mkdir()
    workspace = root / 'science-work'
    workspace.mkdir()
    # Nonempty original scientific workspace (e.g. NuQ) must work once explicitly consented.
    (workspace / 'manuscript.tex').write_text('do not read or modify\n', encoding='utf8')
    exe = root / 'agy.exe'
    exe.write_bytes(b'synthetic-agy-binary')
    exe_sha = agy_native.executable_hash(exe)
    cfg_sha = 'c' * 64
    db_path = _vendor_db(root / 'vendor.sqlite3')
    owner = dict(host='synthetic-host', user='S-1-5-21-1001')

    monkeypatch.setattr(ext, 'private_path', lambda _: True)
    monkeypatch.setattr(ext, 'owner_identity', lambda: dict(owner))
    monkeypatch.setattr(ext, 'customization_snapshot', lambda version=3: cfg_sha)
    monkeypatch.setattr(agy_native, 'private_path', lambda _: True)
    monkeypatch.setattr(agy_native, 'customization_snapshot', lambda version=3: cfg_sha)
    monkeypatch.setattr(agy_native, 'process_identity', lambda pid: dict(pid=pid, birth='1001', image=str(exe)))
    monkeypatch.setattr(observation, 'private_path', lambda _: True)
    monkeypatch.setattr(observation, 'owner_identity', lambda: dict(owner))
    from codex_watchdog import agy_catalog, agy_session_selection, antigravity_hook, antigravity_windows
    monkeypatch.setattr(agy_catalog, 'private_path', lambda _: True)
    monkeypatch.setattr(agy_session_selection, 'private_path', lambda _: True)
    monkeypatch.setattr(antigravity_hook, 'private_path', lambda _: True)
    # This fixture deliberately simulates Windows on other hosts; read_json's
    # Windows branch imports this symbol at call time. Native Mac tests below
    # do not use this fixture or bypass real file/process checks.
    monkeypatch.setattr(antigravity_windows, 'private_path', lambda _: True)
    # read_json retains private_path as a default argument; that function still
    # dispatches through _trusted_path when sys.platform is simulated below.
    monkeypatch.setattr(antigravity_windows, '_trusted_path', lambda *a, **k: True)
    monkeypatch.setattr(agy_presence, 'busy', lambda _: False)

    provider_state = {'C0PRIVATE01': _fake_provider_context('C0PRIVATE01'),
                      'C0PRIVATE02': _fake_provider_context('C0PRIVATE02')}
    monkeypatch.setattr(
        ext,
        'provider_context',
        lambda rt, ch, api=None, require_private=False: dict(provider_state[ch]) if ch in provider_state else (_ for _ in ()).throw(
            AgentUnavailable('headless_slack_existing_membership_unverified')
        ),
    )

    return SimpleNamespace(
        root=root,
        runtime=runtime,
        workspace=workspace,
        exe=exe,
        exe_sha=exe_sha,
        cfg_sha=cfg_sha,
        db_path=db_path,
        owner=owner,
        provider_state=provider_state,
    )


def _install_fake_popen(monkeypatch, handler):
    seen = []
    actual_popen = subprocess.Popen

    class FakeChild:
        pid = 4321

        def __init__(self, stdout, stderr=b'', returncode=0):
            self.stdin = io.BytesIO()
            self.stdout = io.BytesIO(stdout)
            self.stderr = io.BytesIO(stderr)
            self.returncode = returncode

        def poll(self):
            return self.returncode

        def wait(self, timeout=None):
            return self.returncode

        def kill(self):
            self.returncode = -9

    def fake_popen(argv, **kwargs):
        # Native CLI streams are synthetic; Darwin's read-only inspection of
        # the test process's real disposable locks must keep its real pipes.
        if argv[0] == '/usr/sbin/lsof':
            return actual_popen(argv, **kwargs)
        seen.append((list(argv), dict(kwargs)))
        out, err, rc = handler(list(argv), kwargs)
        return FakeChild(out, err, rc)

    monkeypatch.setattr(subprocess, 'Popen', fake_popen)
    return seen


def test_synthetic_policy_and_existing_consented_carbon_and_neon_forward_to_notifier(env, monkeypatch):
    # Policy denies exactly the 6 supported classes with no unsandboxed(*), no allows, no overage.
    assert ext.EXTERNAL_TEXT_ONLY_POLICY['useG1Credits'] is False
    assert ext.EXTERNAL_TEXT_ONLY_POLICY['toolPermission'] == 'strict'
    assert ext.EXTERNAL_TEXT_ONLY_POLICY['permissions']['allow'] == []
    assert ext.EXTERNAL_TEXT_ONLY_POLICY['permissions']['ask'] == []
    assert ext.EXTERNAL_TEXT_ONLY_POLICY['permissions']['deny'] == [
        'read_file(*)', 'write_file(*)', 'read_url(*)', 'execute_url(*)', 'command(*)', 'mcp(*)'
    ]

    nuq_cid = str(uuid.uuid4())
    add(env.db_path, env.workspace, cid=nuq_cid, count=2, time='2026-12-05T00:00:01Z')

    enabled = ext.enable_workspace(
        env.runtime,
        env.workspace,
        channel='C0PRIVATE01',
        executable=env.exe,
        expected_sha256=env.exe_sha,
        configuration_sha256=env.cfg_sha,
        authorization_reference='owner-p0-test',
        allowed_conversations=[nuq_cid],
        vendor_database=env.db_path,
        platform_name='win32',
    )
    assert enabled['status'] == 'external_output_enabled'
    # Consent contains no tokens.
    raw_consent = (env.runtime / ext.KIND / 'consent.json').read_text(encoding='utf8')
    assert 'xoxb-' not in raw_consent and 'xapp-' not in raw_consent

    seen_calls = _install_fake_popen(
        monkeypatch,
        lambda argv, kw: (
            _stream_payload(
                nuq_cid,
                env.workspace,
                argv[argv.index('--model') + 1],
                f'ACK from {argv[argv.index("--model") + 1]} at {env.workspace} xoxb-123456-secret',
            ),
            b'',
            0,
        ),
    )
    notifier = RecordingNotifier(env.runtime, channel='C0PRIVATE01')

    # 1. Original Carbon High on explicitly consented existing UUID.
    req_carbon = str(uuid.uuid4())
    r_carbon = ext.run_and_notify(
        env.runtime,
        request_id=req_carbon,
        prompt='Reply ACK',
        model='gemini-4-carbon-high',
        effort='high',
        conversation=nuq_cid,
        vendor_database=env.db_path,
        notifier=notifier,
        platform_name='win32',
    )
    assert r_carbon['status'] == 'completed_and_notified'
    assert r_carbon['conversation_id'] == nuq_cid
    assert r_carbon['model'] == 'gemini-4-carbon-high' and r_carbon['effort'] == 'high'
    assert r_carbon['auto_discovery']['counted_as_new_session_auto_discovery'] is False
    assert r_carbon['outbound_only'] is True and r_carbon['inbound_reply_tickets'] is False
    assert '--effort' in seen_calls[0][0] and seen_calls[0][0][seen_calls[0][0].index('--effort') + 1] == 'high'
    assert '--model' in seen_calls[0][0] and seen_calls[0][0][seen_calls[0][0].index('--model') + 1] == 'gemini-4-carbon-high'

    # 2. Authentic Neon High on the same generic code path (no global repinning).
    req_neon = str(uuid.uuid4())
    r_neon = ext.run_and_notify(
        env.runtime,
        request_id=req_neon,
        prompt='Reply ACK',
        model='gemini-4-neon-high',
        effort='high',
        conversation=nuq_cid,
        vendor_database=env.db_path,
        notifier=notifier,
        platform_name='win32',
    )
    assert r_neon['status'] == 'completed_and_notified'
    assert r_neon['model'] == 'gemini-4-neon-high'
    assert len(notifier.events) == 2

    # Verify outbound-only NotificationEvent contract and path/token redaction.
    for channel, event in notifier.events:
        assert channel == 'C0PRIVATE01'
        assert event.event_type == 'agy_headless_result'
        assert event.relay_target is None
        assert event.source_thread_id == nuq_cid
        assert str(env.workspace) not in event.message
        assert 'xoxb-123456-secret' not in event.message
        assert '[local path]' in event.message and '[redacted token]' in event.message


def test_synthetic_new_ordinary_sessions_auto_discover_without_include_and_stay_isolated(env, monkeypatch):
    # Enable workspace WITHOUT any --conversation (generic future no-UUID workflow).
    ext.enable_workspace(
        env.runtime,
        env.workspace,
        channel='C0PRIVATE01',
        executable=env.exe,
        expected_sha256=env.exe_sha,
        configuration_sha256=env.cfg_sha,
        authorization_reference='owner-p0-auto',
        vendor_database=env.db_path,
        platform_name='win32',
    )

    # Trap observer.include so auto-discovery MUST use bounded indexed tick(), never manual include.
    monkeypatch.setattr(
        observation.PassiveObserver,
        'include',
        lambda self, cid: pytest.fail('new-session auto-discovery must never call observer.include'),
    )

    new_cid_1 = str(uuid.uuid4())
    new_cid_2 = str(uuid.uuid4())
    created = [
        (new_cid_1, '2026-12-05T00:01:00Z'),
        (new_cid_2, '2026-12-05T00:02:00Z'),
    ]
    idx = [0]

    def fake_new_session(argv, kw):
        assert '--conversation' not in argv
        cid, modified = created[idx[0]]
        idx[0] += 1
        model = argv[argv.index('--model') + 1]
        # Simulate official CLI persisting its new session in the vendor summary DB.
        add(env.db_path, env.workspace, cid=cid, count=2, time=modified)
        return _stream_payload(cid, env.workspace, model, f'Fresh session ACK {cid}'), b'', 0

    _install_fake_popen(monkeypatch, fake_new_session)
    notifier = RecordingNotifier(env.runtime, channel='C0PRIVATE01')

    # Fresh 4th agent (Neon High) under consented workspace with NO --conversation.
    res1 = ext.run_and_notify(
        env.runtime,
        request_id=str(uuid.uuid4()),
        prompt='Say ACK 1',
        model='gemini-4-neon-high',
        effort='high',
        conversation=None,
        vendor_database=env.db_path,
        notifier=notifier,
        platform_name='win32',
    )
    assert res1['status'] == 'completed_and_notified'
    assert res1['conversation_id'] == new_cid_1
    assert res1['auto_discovery']['discovered_automatically'] is True
    assert res1['auto_discovery']['manual_include_used'] is False

    # Second new ordinary session with DIFFERENT model (Carbon Low) under SAME workspace.
    res2 = ext.run_and_notify(
        env.runtime,
        request_id=str(uuid.uuid4()),
        prompt='Say ACK 2',
        model='gemini-4-carbon-low',
        effort='low',
        conversation=None,
        vendor_database=env.db_path,
        notifier=notifier,
        platform_name='win32',
    )
    assert res2['status'] == 'completed_and_notified'
    assert res2['conversation_id'] == new_cid_2
    assert res2['model'] == 'gemini-4-carbon-low' and res2['effort'] == 'low'
    assert res2['auto_discovery']['discovered_automatically'] is True

    # Verify strict per-session isolation (distinct workspace_id, source_thread_id, fingerprint).
    (_, ev1), (_, ev2) = notifier.events
    assert ev1.source_thread_id == new_cid_1 and ev2.source_thread_id == new_cid_2
    assert ev1.workspace_id != ev2.workspace_id
    assert ev1.transition_fingerprint != ev2.transition_fingerprint
    assert 'gemini-4-neon-high' in ev1.subject and 'gemini-4-carbon-low' in ev2.subject


def test_synthetic_unindexed_new_session_fails_closed_bounded_without_notifying(env, monkeypatch):
    ext.enable_workspace(
        env.runtime,
        env.workspace,
        channel='C0PRIVATE01',
        executable=env.exe,
        expected_sha256=env.exe_sha,
        configuration_sha256=env.cfg_sha,
        authorization_reference='owner-p0-unindexed',
        vendor_database=env.db_path,
        platform_name='win32',
    )
    ghost_cid = str(uuid.uuid4())
    # Native returns a UUID that is NOT indexed in vendor DB for this workspace.
    _install_fake_popen(
        monkeypatch,
        lambda argv, kw: (_stream_payload(ghost_cid, env.workspace, 'gemini-4-neon-high', 'ACK'), b'', 0),
    )
    notifier = RecordingNotifier(env.runtime, channel='C0PRIVATE01')
    res = ext.run_and_notify(
        env.runtime,
        request_id=str(uuid.uuid4()),
        prompt='Say ACK',
        model='gemini-4-neon-high',
        effort='high',
        conversation=None,
        vendor_database=env.db_path,
        notifier=notifier,
        platform_name='win32',
    )
    assert res['status'] == 'auto_discovery_unverified_not_notified'
    assert res['notification_attempted'] is False
    assert res['auto_discovery']['discovered_automatically'] is False
    assert res['auto_discovery']['pages_checked'] <= ext.MAX_DISCOVERY_PAGES
    assert notifier.events == []


def test_synthetic_claim_before_native_and_restart_duplicate_suppresses_before_native_and_notifier(env, monkeypatch):
    cid = str(uuid.uuid4())
    add(env.db_path, env.workspace, cid=cid, count=2, time='2026-12-05T00:00:01Z')
    ext.enable_workspace(
        env.runtime,
        env.workspace,
        channel='C0PRIVATE01',
        executable=env.exe,
        expected_sha256=env.exe_sha,
        configuration_sha256=env.cfg_sha,
        authorization_reference='owner-p0-dedup',
        allowed_conversations=[cid],
        vendor_database=env.db_path,
        platform_name='win32',
    )

    req_id = str(uuid.uuid4())
    claim_file = env.runtime / ext.KIND / 'requests' / (agy_native.sha(req_id.encode()) + '.claim.json')
    claim_seen_during_popen = [False]

    def handler(argv, kw):
        claim_seen_during_popen[0] = claim_file.is_file()
        return _stream_payload(cid, env.workspace, 'gemini-4-carbon-high', 'ACK once'), b'', 0

    calls = _install_fake_popen(monkeypatch, handler)
    notifier = RecordingNotifier(env.runtime, channel='C0PRIVATE01')

    first = ext.run_and_notify(
        env.runtime,
        request_id=req_id,
        prompt='Reply ACK',
        model='gemini-4-carbon-high',
        effort='high',
        conversation=cid,
        vendor_database=env.db_path,
        notifier=notifier,
        platform_name='win32',
    )
    assert first['status'] == 'completed_and_notified'
    assert claim_seen_during_popen[0] is True
    assert len(calls) == 1 and len(notifier.events) == 1

    # Repeat the exact same request_id (simulating restart) -> suppressed BEFORE native or notifier.
    monkeypatch.setattr(subprocess, 'Popen', lambda *a, **k: pytest.fail('duplicate request must not invoke Popen'))
    repeat = ext.run_and_notify(
        env.runtime,
        request_id=req_id,
        prompt='Reply ACK',
        model='gemini-4-carbon-high',
        effort='high',
        conversation=cid,
        vendor_database=env.db_path,
        notifier=notifier,
        platform_name='win32',
    )
    assert repeat['status'] == 'duplicate_request_suppressed'
    assert repeat['duplicate'] is True
    assert repeat['native_attempted'] is False
    assert repeat['notification_attempted'] is False
    assert len(notifier.events) == 1


@pytest.mark.parametrize('fault', ['stderr_diagnostic', 'nonzero_exit', 'tool_step', 'wrong_model', 'wrong_uuid'])
def test_synthetic_diagnostic_or_mismatched_native_results_never_post_and_stay_terminal(env, monkeypatch, fault):
    cid = str(uuid.uuid4())
    add(env.db_path, env.workspace, cid=cid, count=2, time='2026-12-05T00:00:01Z')
    ext.enable_workspace(
        env.runtime,
        env.workspace,
        channel='C0PRIVATE01',
        executable=env.exe,
        expected_sha256=env.exe_sha,
        configuration_sha256=env.cfg_sha,
        authorization_reference='owner-p0-faults',
        allowed_conversations=[cid],
        vendor_database=env.db_path,
        platform_name='win32',
    )

    def faulty_handler(argv, kw):
        if fault == 'stderr_diagnostic':
            return _stream_payload(cid, env.workspace, 'gemini-4-carbon-high', 'ACK'), b'warning', 0
        if fault == 'nonzero_exit':
            return _stream_payload(cid, env.workspace, 'gemini-4-carbon-high', 'ACK'), b'', 1
        if fault == 'tool_step':
            return _stream_payload(cid, env.workspace, 'gemini-4-carbon-high', 'ACK', tool_info={'name': 'read_file'}), b'', 0
        if fault == 'wrong_model':
            return _stream_payload(cid, env.workspace, 'gemini-4-neon-high', 'ACK'), b'', 0
        return _stream_payload(str(uuid.uuid4()), env.workspace, 'gemini-4-carbon-high', 'ACK'), b'', 0

    _install_fake_popen(monkeypatch, faulty_handler)
    notifier = RecordingNotifier(env.runtime, channel='C0PRIVATE01')
    req_id = str(uuid.uuid4())
    res = ext.run_and_notify(
        env.runtime,
        request_id=req_id,
        prompt='Reply ACK',
        model='gemini-4-carbon-high',
        effort='high',
        conversation=cid,
        vendor_database=env.db_path,
        notifier=notifier,
        platform_name='win32',
    )
    assert res['status'] == 'native_unverified_not_notified'
    assert res['notification_attempted'] is False
    assert res['automatic_retry'] is False
    assert notifier.events == []

    # Same failed request stays terminal and never retries.
    monkeypatch.setattr(subprocess, 'Popen', lambda *a, **k: pytest.fail('terminal failed claim must never retry'))
    retry = ext.run_and_notify(
        env.runtime,
        request_id=req_id,
        prompt='Reply ACK',
        model='gemini-4-carbon-high',
        effort='high',
        conversation=cid,
        vendor_database=env.db_path,
        notifier=notifier,
        platform_name='win32',
    )
    assert retry['status'] == 'duplicate_request_suppressed'


@pytest.mark.parametrize(
    'guard_fault',
    [
        'non_win32_platform',
        'owner_changed',
        'exe_changed',
        'config_changed',
        'provider_changed',
        'disabled_consent',
        'unconsented_conversation',
        'competing_live_writer',
        'alias_model',
        'effort_mismatch',
    ],
)
def test_synthetic_preflight_and_consent_guards_refuse_before_any_claim_or_effect(env, monkeypatch, guard_fault):
    cid = str(uuid.uuid4())
    add(env.db_path, env.workspace, cid=cid, count=2, time='2026-12-05T00:00:01Z')
    ext.enable_workspace(
        env.runtime,
        env.workspace,
        channel='C0PRIVATE01',
        executable=env.exe,
        expected_sha256=env.exe_sha,
        configuration_sha256=env.cfg_sha,
        authorization_reference='owner-p0-guards',
        allowed_conversations=[cid],
        vendor_database=env.db_path,
        platform_name='win32',
    )
    monkeypatch.setattr(subprocess, 'Popen', lambda *a, **k: pytest.fail('guard failure must stop before Popen'))
    notifier = RecordingNotifier(env.runtime, channel='C0PRIVATE01')

    model, effort, target_cid, plat = 'gemini-4-carbon-high', 'high', cid, 'win32'
    if guard_fault == 'non_win32_platform':
        plat = 'darwin'
    elif guard_fault == 'owner_changed':
        monkeypatch.setattr(ext, 'owner_identity', lambda: dict(env.owner, user='S-1-5-21-FOREIGN'))
    elif guard_fault == 'exe_changed':
        env.exe.write_bytes(b'tampered-binary')
    elif guard_fault == 'config_changed':
        monkeypatch.setattr(agy_native, 'customization_snapshot', lambda version=3: 'f' * 64)
    elif guard_fault == 'provider_changed':
        env.provider_state['C0PRIVATE01'] = _fake_provider_context('C0PRIVATE01', team_id='T_OTHER')
    elif guard_fault == 'disabled_consent':
        ext.disable_workspace(env.runtime)
    elif guard_fault == 'unconsented_conversation':
        target_cid = str(uuid.uuid4())
    elif guard_fault == 'competing_live_writer':
        monkeypatch.setattr(agy_presence, 'busy', lambda _: True)
    elif guard_fault == 'alias_model':
        model = 'gemini-auto-high'
    elif guard_fault == 'effort_mismatch':
        effort = 'low'

    req_id = str(uuid.uuid4())
    with pytest.raises(AgentUnavailable):
        ext.run_and_notify(
            env.runtime,
            request_id=req_id,
            prompt='Reply ACK',
            model=model,
            effort=effort,
            conversation=target_cid,
            vendor_database=env.db_path,
            notifier=notifier,
            platform_name=plat,
        )
    assert notifier.events == []
    assert not (env.runtime / ext.KIND / 'requests' / (agy_native.sha(req_id.encode()) + '.claim.json')).exists()


def test_synthetic_two_workspaces_separate_channels_never_cross_deliver_and_cli_roundtrip(env, monkeypatch, capsys):
    # Workspace 2 with its own dedicated runtime and separate consented private channel.
    rt2 = env.root / 'output-runtime-2'; rt2.mkdir()
    ws2 = env.root / 'other-work'; ws2.mkdir()
    cid2 = str(uuid.uuid4())
    add(env.db_path, ws2, cid=cid2, count=2, time='2026-12-05T00:00:05Z')

    monkeypatch.setattr(ext.sys, 'platform', 'win32')
    parser = build_parser()
    # Public standalone agy-output-* CLI is retired and fails closed to canonical agy-workspace-*.
    assert main([
        '--runtime', str(env.runtime),
        'agy-output-enable',
        '--workspace', str(env.workspace),
        '--channel', 'C0PRIVATE01',
        '--executable', str(env.exe),
        '--sha256', env.exe_sha,
        '--configuration-sha256', env.cfg_sha,
        '--authorization-reference', 'owner-cli-ws1',
        '--vendor-db', str(env.db_path),
    ]) == 1
    retired_out = json.loads(capsys.readouterr().out)
    assert retired_out['status'] == 'refused'
    assert retired_out['reason'] == 'headless_output_standalone_retired_use_agy_workspace'

    assert ext.run_cli(parser.parse_args([
        '--runtime', str(env.runtime),
        'agy-output-enable',
        '--workspace', str(env.workspace),
        '--channel', 'C0PRIVATE01',
        '--executable', str(env.exe),
        '--sha256', env.exe_sha,
        '--configuration-sha256', env.cfg_sha,
        '--authorization-reference', 'owner-cli-ws1',
        '--vendor-db', str(env.db_path),
    ])) == 0
    out1 = json.loads(capsys.readouterr().out)
    assert out1['status'] == 'external_output_enabled' and out1['channel'] == 'C0PRIVATE01'

    assert ext.run_cli(parser.parse_args([
        '--runtime', str(rt2),
        'agy-output-enable',
        '--workspace', str(ws2),
        '--channel', 'C0PRIVATE02',
        '--executable', str(env.exe),
        '--sha256', env.exe_sha,
        '--configuration-sha256', env.cfg_sha,
        '--authorization-reference', 'owner-cli-ws2',
        '--conversation', cid2,
        '--vendor-db', str(env.db_path),
    ])) == 0
    out2 = json.loads(capsys.readouterr().out)
    assert out2['status'] == 'external_output_enabled' and out2['channel'] == 'C0PRIVATE02'

    assert ext.run_cli(parser.parse_args(['--runtime', str(rt2), 'agy-output-status'])) == 0
    st = json.loads(capsys.readouterr().out)
    assert st['supported_scope']['outbound_only'] is True and st['supported_scope']['mac_held_tui_supported'] is False

    delivered = []
    monkeypatch.setattr(
        ext,
        '_build_notifier',
        lambda rt, consent: RecordingNotifier(rt, channel=consent['provider']['channel'])
        if not delivered.append(consent['provider']['channel'])
        else None,
    )
    _install_fake_popen(
        monkeypatch,
        lambda argv, kw: (_stream_payload(cid2, ws2, 'gemini-4-carbon-high', 'ACK WS2'), b'', 0),
    )
    assert ext.run_cli(parser.parse_args([
        '--runtime', str(rt2),
        'agy-output-run',
        '--request-id', str(uuid.uuid4()),
        '--model', 'gemini-4-carbon-high',
        '--effort', 'high',
        '--conversation', cid2,
        '--message', 'Reply ACK',
        '--vendor-db', str(env.db_path),
    ])) == 0
    run_out = json.loads(capsys.readouterr().out)
    assert run_out['status'] == 'completed_and_notified'
    assert run_out['channel'] == 'C0PRIVATE02'
    assert delivered == ['C0PRIVATE02']

    assert ext.run_cli(parser.parse_args(['--runtime', str(rt2), 'agy-output-disable'])) == 0
    dis_out = json.loads(capsys.readouterr().out)
    assert dis_out['status'] == 'external_output_disabled' and dis_out['history_preserved'] is True


def test_synthetic_changed_workspace_instructions_refuse_before_launch(env, monkeypatch):
    ext.enable_workspace(env.runtime, env.workspace, channel='C0PRIVATE01',
        executable=env.exe, expected_sha256=env.exe_sha, configuration_sha256=env.cfg_sha,
        authorization_reference='owner-context-pin', vendor_database=env.db_path, platform_name='win32')
    (env.workspace / 'AGENTS.md').write_text('changed after consent', encoding='utf8')
    monkeypatch.setattr(subprocess, 'Popen', lambda *a, **k: pytest.fail('changed context must stop before launch'))
    with pytest.raises(AgentUnavailable, match='workspace_context_changed'):
        ext.run_and_notify(env.runtime, request_id=str(uuid.uuid4()), prompt='ACK',
            model='gemini-4-carbon-high', effort='high', vendor_database=env.db_path,
            notifier=RecordingNotifier(env.runtime), platform_name='win32')
    assert not (env.runtime / ext.KIND / 'requests').exists()


def test_synthetic_context_change_during_native_turn_never_reaches_sender(env):
    cid = str(uuid.uuid4())
    add(env.db_path, env.workspace, cid=cid, count=2, time='2026-12-05T00:00:01Z')
    ext.enable_workspace(env.runtime, env.workspace, channel='C0PRIVATE01',
        executable=env.exe, expected_sha256=env.exe_sha, configuration_sha256=env.cfg_sha,
        authorization_reference='owner-context-race', allowed_conversations=[cid],
        vendor_database=env.db_path, platform_name='win32')
    notifier = RecordingNotifier(env.runtime)
    def factory(*args, **kwargs):
        def run(*a, **k):
            k['before_feed'](dict(pid=4321, birth='1001', image=str(env.exe)))
            (env.workspace / 'AGENTS.md').write_text('changed while model ran', encoding='utf8')
            return dict(outcome='completed', model='gemini-4-carbon-high', permission_mode='strict',
                response='ACK', response_sha256=agy_native.sha(b'ACK'), conversation_id=cid)
        return SimpleNamespace(preflight=lambda: None, run=run)
    with pytest.raises(AgentUnavailable, match='workspace_context_changed'):
        ext.run_and_notify(env.runtime, request_id=str(uuid.uuid4()), prompt='ACK',
            model='gemini-4-carbon-high', effort='high', conversation=cid,
            vendor_database=env.db_path, notifier=notifier, native_factory=factory, platform_name='win32')
    assert notifier.events == []


@pytest.mark.parametrize('command', ['agy-output-enable', 'agy-output-run'])
def test_unsupported_platform_cli_reports_actionable_reason_before_effects(env, monkeypatch, capsys, command):
    monkeypatch.setattr(ext.sys, 'platform', 'darwin')
    monkeypatch.setattr(subprocess, 'Popen', lambda *a, **k: pytest.fail('unsupported platform must not launch'))
    if command == 'agy-output-enable':
        flags = ['--workspace', str(env.workspace), '--channel', 'C0PRIVATE01',
                 '--executable', str(env.exe), '--sha256', env.exe_sha,
                 '--configuration-sha256', env.cfg_sha, '--authorization-reference', 'owner-platform-check']
    else:
        flags = ['--request-id', str(uuid.uuid4()), '--model', 'gemini-4-carbon-high',
                 '--effort', 'high', '--message', 'Reply ACK']
    assert ext.run_cli(build_parser().parse_args(['--runtime', str(env.runtime), command] + flags)) == 1
    assert json.loads(capsys.readouterr().out) == dict(status='refused',
        reason='external_output_platform_unsupported', automatic_retry=False)
    assert main(['--runtime', str(env.runtime), command] + flags) == 1
    assert json.loads(capsys.readouterr().out)['reason'] == 'headless_output_standalone_retired_use_agy_workspace'
    assert not (env.runtime / ext.KIND).exists()


@pytest.mark.parametrize('error', [
    AgentUnavailable('external_output_private/path'),
    AgentUnavailable('external_output_' + 'x' * 97),
    RuntimeError('external_output_sensitive'),
])
def test_refusal_reason_does_not_expose_arbitrary_errors(error):
    assert ext.reason(error) == 'headless_metadata_unavailable'
