"""Native-owned permissions retain original transport identity without attestations."""
import copy
import json
from pathlib import Path
import uuid
from types import SimpleNamespace

import pytest

from codex_watchdog import agy_existing_binding as first, agy_existing_native as native
from codex_watchdog import agy_headless, agy_workspace_authority as authority
from codex_watchdog.agent_dispatch import AgentUnavailable
from codex_watchdog.agy_join_result import parse_join_capture
from test_agy_existing_native import canonical_env, qualified_env
from test_agy_join_native import stream
from test_agy_observation import add


@pytest.fixture
def adoption(qualified_env, monkeypatch):
    env = qualified_env
    monkeypatch.setattr(first, 'private_path', lambda p: True)
    monkeypatch.setattr(first, 'busy', lambda cid: False)
    cid = str(uuid.uuid4())
    add(env.db_path, env.workspace, cid=cid, count=3, time='2026-12-06T00:00:05Z')
    args = dict(conversation=cid, model='gemini-4-carbon-high', effort='high', executable=env.exe,
        channel='C0PRIVATE01', authorization_reference='owner-existing-native',
        request_id=str(uuid.uuid4()), vendor_database=env.db_path,
        provider_api=env.slack_api, cli_version='1.5.24')
    return SimpleNamespace(env=env, cid=cid, args=args)


def test_existing_peer_binds_without_host_receipts_or_permission_override(adoption):
    args = {key:value for key,value in adoption.args.items()
            if key not in ('qualification_file', 'qualification_sha256', 'application_file', 'application_sha256')}
    result = first.bind_existing_native(adoption.env.control, adoption.env.workspace, **args)
    backend = agy_headless.HeadlessBackend(Path(result['runtime']))
    assert backend.target.thread_id == adoption.cid
    assert backend.binding['native_policy']['schema_version'] == 4
    assert backend.native.session_policy() is None and backend.native.extra_cli_args() == []
    assert not any(key.endswith('_sha256') for key in backend.binding)
    assert backend.queue.summary() == {} and not adoption.env.slack_api.posted
    native.activate_existing_native_control(adoption.env.control)
    assert authority.require(backend)['native_settings_owned'] is True


def test_legacy_profile_hashes_and_missing_host_artifacts_are_inert(adoption):
    result = first.bind_existing_native(adoption.env.control, adoption.env.workspace, **adoption.args)
    backend = agy_headless.HeadlessBackend(Path(result['runtime']))
    original = backend.target.to_dict()
    profile = dict(backend.binding['native_policy'], schema_version=2,
        policy_sha256='obsolete', artifacts={'missing-host.py':'obsolete'},
        qualification_path='missing-qualification.json', application_path='missing-application.json',
        policy=dict(agentMode='old', toolPermission='old', permissions={'deny':['*']}))
    native.verify_native_policy_pins(profile, conversation_id=adoption.cid,
        workspace=adoption.env.workspace, executable=adoption.env.exe)
    (adoption.env.workspace/'AGENTS.md').write_text('Ordinary changed assignment.', encoding='utf-8')
    backend.native.native_policy = profile
    backend.native.context_preflight()
    assert backend.native.session_policy() is None and backend.native.extra_cli_args() == []
    assert backend.target.to_dict() == original
    changed = dict(profile, conversation_id=str(uuid.uuid4()))
    with pytest.raises(AgentUnavailable, match='uuid_mismatch'):
        native.verify_native_policy_pins(changed, conversation_id=adoption.cid,
            workspace=adoption.env.workspace, executable=adoption.env.exe)


def parse(rows, cid, root):
    return parse_join_capture(('\n'.join(json.dumps(row) for row in rows)+'\n').encode(), b'', 0,
        native_policy=dict(schema_version=4, capabilities=dict(git_wake=True, native_tools=['view_file'])),
        expected_session=cid, cwd=root, expected_model='gemini-4-carbon-high', expected_effort='high')


def test_native_tool_and_permission_changes_are_observed_not_watchdog_granted(tmp_path):
    cid = str(uuid.uuid4())
    rows = stream(cid, tmp_path, tool='native_new_tool', output='Done')
    rows[0]['init'].update(model='gemini-4-neon-high', permission_mode='always-proceed', agent_mode='accept-edits')
    result = parse(rows, cid, tmp_path)
    assert result['outcome'] == 'completed'
    assert result['model'] == 'gemini-4-neon-high'
    assert result['coding_tools'][0]['name'] == 'native_new_tool'
    assert result['native_settings_owned'] is True
    assert not any(key.endswith('_sha256') for key in result)
    denied = copy.deepcopy(rows)
    denied[3]['step_update']['tool_info']['denied'] = True
    warning = parse(denied, cid, tmp_path)
    assert warning['outcome'] == 'uncertain' and warning['verification_warnings']
    foreign = copy.deepcopy(rows)
    foreign[3]['step_update']['conversation_id'] = str(uuid.uuid4())
    assert parse(foreign, cid, tmp_path)['outcome'] == 'uncertain'
