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
    ctx_sha = "legacy-workspace-content-digest"  # Serialized historical fixture only.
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


def test_existing_native_uses_original_uuid_without_host_attestation(qualified_env):
    env=qualified_env;cid=str(uuid.uuid4())
    profile=existing_native.load_completed_application(conversation_id=cid,workspace=env.workspace,
        executable=env.exe,model='gemini-4-carbon-high',effort='high')
    assert profile['conversation_id']==cid and profile['schema_version']==4
    assert profile['native_settings_owned'] is True
    assert not any(name.endswith('_sha256') for name in profile)


def test_old_host_artifacts_and_permission_pins_are_inert_metadata(qualified_env):
    env=qualified_env;cid=str(uuid.uuid4());bundle=_make_qualification_bundle(env,cid,applied=False)
    bundle.reader.unlink();bundle.service.unlink();bundle.app_path.unlink()
    profile=existing_native.load_completed_application(qualification_file=bundle.qual_path,
        qualification_sha256='stale',application_file=bundle.app_path,application_sha256='stale',
        conversation_id=cid,workspace=env.workspace,executable=env.exe,
        model='gemini-4-carbon-high',effort='high')
    assert profile['conversation_id']==cid and profile['native_settings_owned'] is True
    legacy=dict(profile,schema_version=2,policy={'toolPermission':'old'},policy_sha256='stale')
    assert existing_native.verify_native_policy_pins(legacy,conversation_id=cid,
        workspace=env.workspace,executable=env.exe)==legacy


@pytest.mark.parametrize('fence',['owner','workspace','conversation'])
def test_legacy_record_still_requires_actual_original_scope(qualified_env,fence):
    env=qualified_env;cid=str(uuid.uuid4());bundle=_make_qualification_bundle(env,cid)
    record=json.loads(bundle.qual_path.read_text('utf-8'))
    if fence=='owner':record['owner']={'foreign':'owner'}
    elif fence=='workspace':record['workspace_identity']={'path':'foreign'}
    else:record['conversation_id']=str(uuid.uuid4())
    bundle.qual_path.write_text(json.dumps(record),encoding='utf-8')
    with pytest.raises(AgentUnavailable,match='identity_mismatch'):
        existing_native.load_completed_application(qualification_file=bundle.qual_path,
            conversation_id=cid,workspace=env.workspace,executable=env.exe,
            model='gemini-4-carbon-high',effort='high')


def test_native_profile_cannot_redirect_to_another_uuid(qualified_env):
    env=qualified_env;cid=str(uuid.uuid4())
    profile={'schema_version':4,'conversation_id':str(uuid.uuid4()),'native_settings_owned':True}
    with pytest.raises(AgentUnavailable,match='uuid_mismatch'):
        existing_native.verify_native_policy_pins(profile,conversation_id=cid,
            workspace=env.workspace,executable=env.exe)
