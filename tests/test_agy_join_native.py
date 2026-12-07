"""Synthetic policy/turn/migration checks; never live Join acceptance."""
import copy
import json
from pathlib import Path
import re
import sqlite3
from types import SimpleNamespace
import uuid

import pytest

from codex_watchdog import agy_existing_native as native, agy_headless, agy_native
from codex_watchdog import agy_workspace_authority as authority
from codex_watchdog import agy_handoff as handoff
from codex_watchdog.agent_dispatch import AgentUnavailable
from codex_watchdog.agy_join_result import parse_join_capture, capabilities, git_tool_guidance, native_turn_timeout, native_stdout_limit
from test_agy_existing_native import (
    canonical_env, qualified_env, _enroll_strict_existing, _make_qualification_bundle,
)
from test_agy_external_output import _install_fake_popen


TOOLS = ['view_file', 'write_to_file', 'run_command', 'call_mcp_tool']


def peer_bundle(env, cid, *, predecessor=None):
    bundle = _make_qualification_bundle(env, cid, policy_override=dict(agentMode='auto'))
    q = json.loads(bundle.qual_path.read_text())
    q['native_profile'].update(schema_version=2, capabilities=dict(git_wake=True, native_tools=TOOLS))
    if predecessor is not None:
        path = bundle.host_dir / 'prior-binding.json'; path.write_bytes(predecessor)
        q['predecessor'] = dict(path=str(path.resolve()), sha256=agy_native.sha(predecessor))
    bundle.qual_path.write_text(json.dumps(q), encoding='utf8'); bundle.qual_sha = agy_native.sha(bundle.qual_path.read_bytes())
    app = json.loads(bundle.app_path.read_text()); app['qualification_sha256'] = bundle.qual_sha
    app['predecessor'] = q['predecessor']
    app['actual_checks'].update(native_policy_reviewed=True, startup_guard_reviewed=True)
    bundle.app_path.write_text(json.dumps(app), encoding='utf8'); bundle.app_sha = agy_native.sha(bundle.app_path.read_bytes())
    return bundle


def qualify(env, cid, bundle):
    return native.qualify_existing_session(env.control, conversation=cid,
        qualification_file=bundle.qual_path, qualification_sha256=bundle.qual_sha,
        application_file=bundle.app_path, application_sha256=bundle.app_sha,
        vendor_database=env.db_path)


def override_bundle(env, cid, *, sandbox=True, predecessor=None, problem=None):
    bundle = peer_bundle(env, cid, predecessor=predecessor)
    q = json.loads(bundle.qual_path.read_text())
    profile = q['native_profile']
    profile.update(schema_version=3, expected_permission_mode='always-proceed', sandbox=sandbox)
    profile['policy'].update(agentMode='accept-edits', toolPermission='always-proceed',
        enableTerminalSandbox=sandbox)
    if problem == 'v2': profile['schema_version'] = 2
    elif problem == 'auto': profile['policy']['agentMode'] = 'auto'
    elif problem == 'sandbox_mismatch': profile['sandbox'] = not sandbox
    elif problem == 'sandbox_integer': profile['sandbox'] = 1
    elif problem == 'not_peer': profile['capabilities']['git_wake'] = False
    elif problem == 'expected_review': profile['expected_permission_mode'] = 'request-review'
    elif problem == 'literal_review': profile['policy']['toolPermission'] = 'request-review'
    elif problem == 'credits': profile['policy']['useG1Credits'] = True
    profile['policy_sha256'] = agy_native.sha(native.encoded(profile['policy']).encode())
    bundle.qual_path.write_text(json.dumps(q), encoding='utf8')
    bundle.qual_sha = agy_native.sha(bundle.qual_path.read_bytes())
    app = json.loads(bundle.app_path.read_text())
    app['qualification_sha256'] = bundle.qual_sha
    if problem != 'missing_review': app['actual_checks']['session_override_reviewed'] = True
    bundle.app_path.write_text(json.dumps(app), encoding='utf8')
    bundle.app_sha = agy_native.sha(bundle.app_path.read_bytes())
    return bundle


def stream(cid, cwd, *, tool='run_command', output='Command exited with code 0.\n\nCommand output:\non branch main\n'):
    rows = [dict(event='init', conversation_id=cid, init=dict(model='gemini-4-carbon-high',
        permission_mode='request-review', cwd=str(cwd)))]
    def step(index, kind, **extra):
        return dict(event='step_update', step_update=dict(conversation_id=cid,
            step_index=index, state='DONE', step_type=kind, **extra))
    rows += [step(1, 'user_input'), step(2, 'agent_response'),
        step(3, 'tool', tool_name=tool, tool_info=dict(name=tool,
            parameters=dict(CommandLine='git status'), output=output)), step(4, 'agent_response')]
    rows.append(dict(event='result', result=dict(conversation_id=cid, status='SUCCESS',
        num_turns=1, response='Published scoped checkpoint.')))
    return rows


def parse(rows, cid, cwd):
    policy = dict(capabilities=dict(git_wake=True, native_tools=TOOLS),
        policy=dict(agentMode='auto'), policy_sha256='a'*64, expected_permission_mode='request-review')
    return parse_join_capture(('\n'.join(json.dumps(r) for r in rows)+'\n').encode(), b'', 0,
        native_policy=policy, expected_session=cid, cwd=cwd,
        expected_model='gemini-4-carbon-high', expected_effort='high')


def test_qualified_peer_parser_accepts_current_turn_tools_and_preserves_original_capture(tmp_path):
    cid = str(uuid.uuid4()); rows = stream(cid, tmp_path)
    result = parse(rows, cid, tmp_path)
    assert result['outcome'] == 'completed' and result['model'] == 'gemini-4-carbon-high'
    assert result['coding_tools'][0]['name'] == 'run_command'
    assert result['native_response_step_index'] == 4
    assert result['requested_agent_mode'] == 'auto'
    raw = ('\n'.join(json.dumps(r) for r in rows)+'\n').encode()
    assert result['stdout_sha256'] == agy_native.sha(raw)
    assert agy_native.parse_capture(raw, b'', 0, expected_session=cid, cwd=tmp_path,
        expected_model='gemini-4-carbon-high', expected_permission_mode='request-review')['outcome'] == 'uncertain'


@pytest.mark.parametrize('problem', ['foreign', 'unknown_tool', 'denied', 'unfinished', 'duplicate', 'wrong_model', 'wrong_mode', 'old_tool', 'failed_command', 'invalid_argument'])
def test_peer_tool_stream_refuses_unknown_denied_cross_session_or_noncurrent_evidence(tmp_path, problem):
    cid = str(uuid.uuid4()); rows = stream(cid, tmp_path); tool = rows[3]['step_update']
    if problem == 'foreign': tool['conversation_id'] = str(uuid.uuid4())
    elif problem == 'unknown_tool': tool['tool_name'] = tool['tool_info']['name'] = 'unknown'
    elif problem == 'denied': tool['tool_info']['error'] = dict(type='permission_denied')
    elif problem == 'unfinished': tool['state'] = 'ACTIVE'
    elif problem == 'duplicate': rows.insert(4, copy.deepcopy(rows[3]))
    elif problem == 'wrong_model': rows[0]['init']['model'] = 'gemini-4-neon-high'
    elif problem == 'wrong_mode': rows[0]['init']['agent_mode'] = 'plan'
    elif problem == 'old_tool': tool['step_index'] = 0
    elif problem == 'failed_command': tool['tool_info']['output'] = 'Created At: x\nCompleted At: y\nCommand exited with code 1.\n\nNo output from the command.'
    elif problem == 'invalid_argument':
        tool['state'] = 'ERROR'
        tool['error'] = dict(type='TOOL_ERROR', message="additional properties 'BypassSandbox' not allowed")
    assert parse(rows, cid, tmp_path)['outcome'] == 'uncertain'


@pytest.mark.parametrize('output', ['Command exited with code 0.\n\nCommand output:\nmain',
    'Duration: 0.5s\nCommand exited with code 0.\nNo output from the command.'])
def test_native_windows_and_Mac_exit_code_output_without_timestamp_header(tmp_path,output):
    cid=str(uuid.uuid4()); result=parse(stream(cid,tmp_path,output=output),cid,tmp_path)
    assert result['outcome']=='completed' and result['coding_tools'][0]['command_exit_codes']==[0]


@pytest.mark.parametrize('output', ['Command exited with code 1.\nfailed',
    'Duration: 1s\nCommand exited with code -1.\nfailed', '', 'Job started; no terminal outcome.'])
def test_native_success_envelope_cannot_hide_nonzero_command_exit(tmp_path,output):
    cid=str(uuid.uuid4());assert parse(stream(cid,tmp_path,output=output),cid,tmp_path)['outcome']=='uncertain'


def test_qualified_MCP_completion_and_standard_MCP_error_envelope(tmp_path):
    cid=str(uuid.uuid4());rows=stream(cid,tmp_path,tool='call_mcp_tool',output='{"isError":false,"content":[]}')
    rows[3]['step_update']['tool_info']['parameters']=dict(ServerName='project',ToolName='publish',Arguments={})
    assert parse(rows,cid,tmp_path)['outcome']=='completed'
    rows[3]['step_update']['tool_info']['output']='{"isError":true,"content":[]}'
    assert parse(rows,cid,tmp_path)['outcome']=='uncertain'


@pytest.mark.parametrize('value', [dict(git_wake=True,native_tools=[{}]),dict(git_wake=1,native_tools=TOOLS),dict(git_wake=True,native_tools=['x','x']),dict(git_wake=True,native_tools=[])])
def test_capability_document_is_closed_and_typed(value):
    with pytest.raises(AgentUnavailable): capabilities(value)


@pytest.mark.parametrize('budget', [None, {}, {'schema_version': True, 'timeout_seconds': 3300},
    {'schema_version': 2, 'timeout_seconds': 3300}, {'schema_version': 1, 'timeout_seconds': True},
    {'schema_version': 1, 'timeout_seconds': 3300.0}, {'schema_version': 1, 'timeout_seconds': '3300'},
    {'schema_version': 1, 'timeout_seconds': 299}, {'schema_version': 1, 'timeout_seconds': 7201},
    {'schema_version': 1, 'timeout_seconds': 3300, 'retry': True}])
def test_qualified_turn_budget_refuses_unbounded_or_ambiguous_values(budget):
    with pytest.raises(AgentUnavailable, match='turn_budget'):
        capabilities(dict(git_wake=True, native_tools=TOOLS, turn_budget=budget))


def test_longer_turn_budget_requires_peer_and_never_changes_legacy_deadlines(tmp_path):
    cap=dict(git_wake=True, native_tools=TOOLS)
    assert native_turn_timeout(dict(schema_version=1)) == 120
    assert native_turn_timeout(dict(schema_version=2, capabilities=cap)) == 300
    cap['git_wake']=False
    assert native_turn_timeout(dict(schema_version=2, capabilities=cap)) == 120
    cap['turn_budget']=dict(schema_version=1, timeout_seconds=3300)
    with pytest.raises(AgentUnavailable, match='turn_budget'):
        capabilities(cap)
    with pytest.raises(ValueError, match='deadline_invalid'):
        agy_native.AgyNative(tmp_path/'agy', 'a', 'b', tmp_path, timeout=301)


@pytest.mark.parametrize('seconds', [300, 3300, 3600, 7200])
def test_qualified_budget_is_pinned_migrated_and_used_by_canonical_native_worker(
        qualified_env, monkeypatch, seconds):
    env=qualified_env; cid=str(uuid.uuid4()); rec,notifier=_enroll_strict_existing(env,cid,monkeypatch)
    authority.disable(env.control); bundle=peer_bundle(env,cid)
    q=json.loads(bundle.qual_path.read_text())
    q['native_profile']['capabilities']['turn_budget']=dict(schema_version=1,timeout_seconds=seconds,stdout_bytes=1048576)
    bundle.qual_path.write_text(json.dumps(q),encoding='utf8')
    bundle.qual_sha=agy_native.sha(bundle.qual_path.read_bytes())
    app=json.loads(bundle.app_path.read_text()); app['qualification_sha256']=bundle.qual_sha
    bundle.app_path.write_text(json.dumps(app),encoding='utf8'); bundle.app_sha=agy_native.sha(bundle.app_path.read_bytes())
    qualify(env,cid,bundle); native.activate_existing_native_control(env.control)
    peer=agy_headless.HeadlessBackend(Path(rec['runtime'])); peer.native.vendor_database=env.db_path
    assert peer.native.timeout == seconds and peer.target.thread_id == cid and peer.native._stdout_limit()==1048576
    argv_seen=[]
    payload=('\n'.join(json.dumps(row) for row in stream(cid,env.workspace))+'\n').encode()
    def invoke(argv,options):
        argv_seen.append(argv)
        assert argv[argv.index('--print-timeout')+1] == str(seconds)+'s'
        return payload,b'',0
    _install_fake_popen(monkeypatch,invoke)
    request=str(uuid.uuid4())
    with peer.own_worker():
        peer.queue.enqueue(request,'Synthetic budgeted peer work','git',oid='e'*40)
        assert peer.work_once(notifier)['outcome']=='completed'
    assert len(argv_seen)==1
    assert peer.queue.enqueue(request,'Synthetic budgeted peer work','git',oid='e'*40)=='duplicate'
    q['native_profile']['capabilities']['turn_budget']['timeout_seconds']=3300 if seconds==300 else 300
    bundle.qual_path.write_text(json.dumps(q),encoding='utf8')
    with pytest.raises(AgentUnavailable): peer.native.preflight()
    assert len(argv_seen)==1


@pytest.mark.parametrize('limit',[True,262143,1048577,1048576.0,'1048576',None])
def test_qualified_stream_budget_is_closed_and_bounded(limit):
    with pytest.raises(AgentUnavailable,match='turn_budget'):
        capabilities(dict(git_wake=True,native_tools=TOOLS,
            turn_budget=dict(schema_version=1,timeout_seconds=3300,stdout_bytes=limit)))


def test_large_tool_stream_needs_pinned_budget_and_keeps_per_event_and_failure_gates(tmp_path):
    cid=str(uuid.uuid4()); rows=stream(cid,tmp_path)
    rows[3:4]=[dict(event='step_update',step_update=dict(conversation_id=cid,step_index=i,
        step_type='tool',state='DONE',tool_name='view_file',tool_info=dict(name='view_file',
        parameters=dict(path='approved.py'),output='x'*50000))) for i in range(3,10)]
    rows[-2]['step_update']['step_index']=10
    policy=dict(schema_version=2,capabilities=dict(git_wake=True,native_tools=TOOLS),
        policy=dict(agentMode='auto'),policy_sha256='a'*64,expected_permission_mode='request-review')
    def check():
        raw=('\n'.join(json.dumps(r) for r in rows)+'\n').encode()
        assert len(raw)>262144
        return parse_join_capture(raw,b'',0,native_policy=policy,expected_session=cid,cwd=tmp_path,
            expected_model='gemini-4-carbon-high',expected_effort='high')
    assert native_stdout_limit(policy)==262144 and check()['outcome']=='uncertain'
    policy['capabilities']['turn_budget']=dict(schema_version=1,timeout_seconds=3300,stdout_bytes=1048576)
    assert check()['outcome']=='completed'
    rows[3]['step_update']['tool_info']['output']='x'*65536
    assert check()['outcome']=='uncertain' # Whole event still must fit 64 KiB.
    rows[3]['step_update']['tool_info']['output']='permission_denied'
    assert check()['outcome']=='uncertain'


@pytest.mark.parametrize('platform', ['nt', 'posix'])
def test_git_tool_route_guidance_preserves_actual_platform_and_authority(platform):
    policy = dict(schema_version=2, capabilities=dict(git_wake=True, native_tools=TOOLS),
        policy=dict(permissions=dict(allow=['unsandboxed(git fetch)'], deny=['command(git reset)'])))
    before = copy.deepcopy(policy)
    guidance = git_tool_guidance(policy, platform=platform)
    assert policy == before
    if platform == 'nt':
        assert 'BypassSandbox: true' in guidance and 'current declared schema' in guidance
        assert 'pinned command/unsandboxed' in guidance and 'ask/deny' in guidance
        assert 'before the first command' in guidance
    else:
        assert guidance == ''
    policy['capabilities']['git_wake'] = False
    assert git_tool_guidance(policy, platform=platform) == ''
    policy['capabilities']['git_wake'] = True
    policy['capabilities']['native_tools'] = ['view_file']
    assert git_tool_guidance(policy, platform=platform) == ''
    assert git_tool_guidance(dict(schema_version=1), platform=platform) == ''


def test_strict_to_peer_migration_routes_real_git_input_and_policy_successor_keeps_identity_history(
        qualified_env, monkeypatch):
    env=qualified_env; cid=str(uuid.uuid4()); rec,_=_enroll_strict_existing(env,cid,monkeypatch)
    runtime=Path(rec['runtime']); old=agy_headless.HeadlessBackend(runtime)
    authority.disable(env.control); first=peer_bundle(env,cid)
    qualify(env,cid,first); native.activate_existing_native_control(env.control)
    peer=agy_headless.HeadlessBackend(runtime); peer.native.vendor_database=env.db_path
    assert peer.target==old.target and peer.binding['native_policy']['schema_version']==2
    assert peer.native.timeout == 300
    assert '--mode' in peer.native.extra_cli_args() and 'auto' in peer.native.extra_cli_args()
    assert peer.native.environment()['GIT_TERMINAL_PROMPT']=='0'
    assert peer.native.environment()['GCM_INTERACTIVE']=='Never'
    observed=SimpleNamespace(repo_root=str(env.workspace),branch='main',upstream='origin/main',
        upstream_oid='a'*40,head_oid='0'*40,topology='remote_ahead',status='observed',blockers=[])
    adapter=SimpleNamespace(observe=lambda root:observed)
    assert peer.observe_git(adapter)['status']=='git_baselined'
    observed.upstream_oid='b'*40
    assert peer.observe_git(adapter)['status']=='enqueued'
    item=peer.queue.take(); assert item['source']=='git' and item['oid']=='b'*40
    assert '300-second wall-time limit' in item['prompt'] and 'safe checkpoint before it' in item['prompt']
    assert 'existing user-approved native' in item['prompt'] and 'No repository read' not in item['prompt']
    import os
    assert ('BypassSandbox: true' in item['prompt']) is (os.name == 'nt')
    peer.queue.finish(item,dict(outcome='uncertain',reason='synthetic_terminal'))
    assert peer.observe_git(adapter)['status']=='git_unchanged'
    authority.disable(env.control); before=peer.binding_path.read_bytes()
    successor=peer_bundle(env,cid,predecessor=before)
    second=qualify(env,cid,successor)
    assert second['preimage_sha256']['binding']==agy_native.sha(before)
    final=agy_headless.HeadlessBackend(runtime)
    assert final.target==old.target and final.queue.summary()=={'completed':1,'uncertain':1}
    native.activate_existing_native_control(env.control)
    successor.reader.write_text('# changed policy artifact\n')
    observed.upstream_oid='c'*40
    with pytest.raises(AgentUnavailable): final.observe_git(adapter)
    assert final.queue.summary()=={'completed':1,'uncertain':1}


def test_native_text_qualified_profile_does_not_silently_receive_metadata_join_work(qualified_env, monkeypatch):
    env=qualified_env; cid=str(uuid.uuid4()); rec,_=_enroll_strict_existing(env,cid,monkeypatch)
    authority.disable(env.control); qualify(env,cid,_make_qualification_bundle(env,cid))
    native.activate_existing_native_control(env.control)
    peer=agy_headless.HeadlessBackend(Path(rec['runtime']));peer.native.vendor_database=env.db_path
    event=SimpleNamespace(repo_root=str(env.workspace),branch='main',upstream='origin/main',upstream_oid='a'*40,
        head_oid='0'*40,topology='remote_ahead',status='observed',blockers=[])
    adapter=SimpleNamespace(observe=lambda root:event)
    assert peer.observe_git(adapter)['status']=='git_baselined'
    event.upstream_oid='b'*40
    assert peer.observe_git(adapter)['status']=='git_capability_unqualified'
    assert not peer.queue.has_pending()


@pytest.mark.parametrize('writer_name', ['writer with spaces', 'writer-\u03bb'])
def test_peer_git_wake_keeps_exact_root_through_coalescing_and_refuses_root_drift(
        qualified_env, monkeypatch, writer_name):
    env = qualified_env
    writer = env.workspace.with_name(writer_name)
    env.workspace.rename(writer)
    env.workspace = writer
    cid = str(uuid.uuid4())
    rec, _ = _enroll_strict_existing(env, cid, monkeypatch)
    authority.disable(env.control)
    qualify(env, cid, peer_bundle(env, cid))
    native.activate_existing_native_control(env.control)
    peer = agy_headless.HeadlessBackend(Path(rec['runtime']))
    peer.native.vendor_database = env.db_path
    binding_before = peer.binding_path.read_bytes()
    event = SimpleNamespace(repo_root=str(writer), branch='main', upstream='origin/main',
        upstream_oid='a'*40, head_oid='0'*40, topology='remote_ahead', status='observed', blockers=[])
    adapter = SimpleNamespace(observe=lambda root: event)
    assert peer.observe_git(adapter)['status'] == 'git_baselined'
    event.upstream_oid = 'b'*40
    assert peer.observe_git(adapter)['status'] == 'enqueued'
    event.upstream_oid = 'c'*40
    assert peer.observe_git(adapter)['status'] == 'coalesced'
    item = peer.queue.take()
    assert item['source'] == 'git' and item['oid'] == 'c'*40
    metadata = json.loads(item['prompt'].rsplit('\n', 1)[1])
    assert metadata == dict(repo_root=str(writer), branch='main', upstream='origin/main',
        head_oid='0'*40, upstream_oid='c'*40, topology='remote_ahead')
    assert 'git -C <repo_root>' in item['prompt']
    peer.queue.finish(item, dict(outcome='uncertain', reason='synthetic_terminal'))
    assert peer.observe_git(adapter)['status'] == 'git_unchanged'
    terminal_history = peer.queue.summary()
    event.repo_root = str(writer.with_name('different-project'))
    event.upstream_oid = 'd'*40
    with pytest.raises(AgentUnavailable, match='headless_git_source_changed'):
        peer.observe_git(adapter)
    assert peer.queue.summary() == terminal_history
    assert peer.binding_path.read_bytes() == binding_before


def test_explicit_schema3_text_git_stays_text_and_coalesces_without_replay(qualified_env, monkeypatch):
    env=qualified_env; cid=str(uuid.uuid4()); rec,_=_enroll_strict_existing(env,cid,monkeypatch)
    peer=agy_headless.HeadlessBackend(Path(rec['runtime']))
    event=SimpleNamespace(repo_root=str(env.workspace),branch='main',upstream='origin/main',upstream_oid='a'*40,
        head_oid='0'*40,topology='remote_ahead',status='observed',blockers=[])
    adapter=SimpleNamespace(observe=lambda root:event)
    assert peer.observe_git(adapter)['status']=='git_baselined'
    event.upstream_oid='b'*40; assert peer.observe_git(adapter)['status']=='enqueued'
    event.upstream_oid='c'*40; assert peer.observe_git(adapter)['status']=='coalesced'
    item=peer.queue.take(); assert item['oid']=='c'*40 and 'No repository read' in item['prompt']
    peer.queue.finish(item,dict(outcome='uncertain',reason='synthetic_terminal'))
    assert peer.observe_git(adapter)['status']=='git_unchanged'


def test_policy_successor_refuses_wrong_lineage_and_cas_rollback_preserves_original_peer(qualified_env, monkeypatch):
    env=qualified_env;cid=str(uuid.uuid4());rec,_=_enroll_strict_existing(env,cid,monkeypatch)
    authority.disable(env.control);qualify(env,cid,peer_bundle(env,cid))
    before=(env.control/'consent.json').read_bytes();peer=agy_headless.HeadlessBackend(Path(rec['runtime']))
    binding=peer.binding_path.read_bytes();history=peer.queue.summary()
    wrong=peer_bundle(env,cid,predecessor=b'{}')
    with pytest.raises(AgentUnavailable,match='binding_lineage'):
        qualify(env,cid,wrong)
    assert peer.binding_path.read_bytes()==binding and (env.control/'consent.json').read_bytes()==before
    right=peer_bundle(env,cid,predecessor=binding);txn=qualify(env,cid,right)
    native.rollback_existing_qualification(env.control,txn['transaction_id'])
    restored=agy_headless.HeadlessBackend(peer.runtime)
    assert restored.binding_path.read_bytes()==binding and restored.target==peer.target
    assert restored.queue.summary()==history
    native.activate_existing_native_control(env.control)


def test_qualified_peer_policy_drift_after_native_tools_warns_without_replay(qualified_env, monkeypatch):
    env=qualified_env;cid=str(uuid.uuid4());rec,notifier=_enroll_strict_existing(env,cid,monkeypatch)
    authority.disable(env.control);bundle=peer_bundle(env,cid);qualify(env,cid,bundle)
    native.activate_existing_native_control(env.control)
    peer=agy_headless.HeadlessBackend(Path(rec['runtime']));peer.native.vendor_database=env.db_path
    payload=('\n'.join(json.dumps(row) for row in stream(cid,env.workspace))+'\n').encode()
    _install_fake_popen(monkeypatch,lambda argv,kw:(payload,b'',0))
    run=peer.native.run
    def drift(*args,**kw):
        result=run(*args,**kw);bundle.service.write_text('# changed after native IO\n');return result
    peer.native.run=drift
    request=str(uuid.uuid4());posts=len(env.slack_api.posted)
    with peer.own_worker():
        assert peer.queue.enqueue(request,'Synthetic scoped coding','git',oid='d'*40)=='enqueued'
        result=peer.work_once(notifier)
    assert result['outcome']=='uncertain' and result['native_completed']
    assert 'post_IO_context_drift' in result['verification_warnings']
    assert len(env.slack_api.posted)==posts+1
    assert 'UNVERIFIED / PARTIAL' in env.slack_api.posted[-1]['text']
    assert peer.queue.enqueue(request,'Synthetic scoped coding','git',oid='d'*40)=='duplicate'


def test_changed_project_context_can_be_safely_paused_and_qualified_without_reenabling_execution(
        qualified_env, monkeypatch):
    env=qualified_env; cid=str(uuid.uuid4()); rec,_=_enroll_strict_existing(env,cid,monkeypatch)
    authority.disable(env.control); qualify(env,cid,peer_bundle(env,cid))
    native.activate_existing_native_control(env.control)
    peer=agy_headless.HeadlessBackend(Path(rec['runtime'])); before=peer.binding_path.read_bytes()
    (env.workspace/'AGENTS.md').write_text('Updated owner-approved project assignment.\n')
    with pytest.raises(AgentUnavailable): peer.native.preflight()
    with pytest.raises(AgentUnavailable): authority.require(peer)
    assert authority.disable(env.control)['status']=='workspace_auto_disabled'
    assert peer.binding_path.read_bytes()==before and not peer.queue.has_pending()
    with pytest.raises(AgentUnavailable): authority.require(peer)
    qualify(env,cid,peer_bundle(env,cid,predecessor=before))
    native.activate_existing_native_control(env.control)
    updated=agy_headless.HeadlessBackend(peer.runtime)
    updated.native.preflight(); authority.require(updated)
    assert updated.target==peer.target and updated.queue.summary()==peer.queue.summary()


def test_drift_pause_cannot_accept_tampered_canonical_binding(qualified_env,monkeypatch):
    env=qualified_env; cid=str(uuid.uuid4()); rec,_=_enroll_strict_existing(env,cid,monkeypatch)
    authority.disable(env.control); qualify(env,cid,peer_bundle(env,cid))
    native.activate_existing_native_control(env.control)
    peer=agy_headless.HeadlessBackend(Path(rec['runtime'])); marker=env.control/'enabled.json'
    before=marker.read_bytes(); (env.workspace/'AGENTS.md').write_text('Changed context.\n')
    value=json.loads(peer.binding_path.read_text()); value['model']='gemini-4-neon-high'
    peer.binding_path.write_text(json.dumps(value))
    with pytest.raises(AgentUnavailable): authority.disable(env.control)
    assert marker.read_bytes()==before


@pytest.mark.parametrize('sandbox', [True, False])
def test_explicit_v3_join_override_preserves_uuid_route_history_and_rolls_back(
        qualified_env, monkeypatch, sandbox):
    env = qualified_env
    cid = str(uuid.uuid4())
    rec, notifier = _enroll_strict_existing(env, cid, monkeypatch)
    authority.disable(env.control)
    qualify(env, cid, peer_bundle(env, cid))
    before = agy_headless.HeadlessBackend(Path(rec['runtime']))
    binding = before.binding_path.read_bytes()
    tx = qualify(env, cid, override_bundle(env, cid, sandbox=sandbox, predecessor=binding))
    # Failed/paused qualification rollback retains the strict CAS contract.
    history_before = before.queue.summary()
    native.rollback_existing_qualification(env.control, tx['transaction_id'])
    rolled_back = agy_headless.HeadlessBackend(before.runtime)
    assert rolled_back.binding_path.read_bytes() == binding
    assert rolled_back.queue.summary() == history_before
    qualify(env, cid, override_bundle(env, cid, sandbox=sandbox, predecessor=binding))
    native.activate_existing_native_control(env.control)
    peer = agy_headless.HeadlessBackend(before.runtime)
    peer.native.vendor_database = env.db_path
    assert peer.target == before.target and peer.native.timeout == 300
    assert peer.native.session_policy()['enableTerminalSandbox'] is sandbox
    assert peer.native.session_policy()['toolPermission'] == 'always-proceed'
    assert ('--sandbox' in peer.native.extra_cli_args()) is sandbox
    assert peer.native.extra_cli_args()[-2:] == ['--mode', 'accept-edits']
    assert peer.native.environment()['GIT_TERMINAL_PROMPT'] == '0'
    event = SimpleNamespace(repo_root=str(env.workspace), branch='main', upstream='origin/main',
        upstream_oid='a'*40, head_oid='0'*40, topology='remote_ahead', status='observed', blockers=[])
    adapter = SimpleNamespace(observe=lambda root: event)
    assert peer.observe_git(adapter)['status'] == 'git_baselined'
    event.upstream_oid = 'b'*40
    assert peer.observe_git(adapter)['status'] == 'enqueued'
    rows = stream(cid, env.workspace)
    rows[0]['init']['permission_mode'] = 'always-proceed'
    payload = ('\n'.join(json.dumps(row) for row in rows)+'\n').encode()
    def invoked(argv, options):
        settings = json.loads(argv[argv.index('--settings')+1])
        assert settings == peer.native.session_policy()
        assert ('--sandbox' in argv) is sandbox
        assert '--dangerously-skip-permissions' not in argv
        return payload, b'', 0
    _install_fake_popen(monkeypatch, invoked)
    with peer.own_worker():
        result = peer.work_once(notifier)
    assert result['outcome'] == 'completed'
    assert result['permission_mode'] == 'always-proceed'
    assert result['requested_terminal_sandbox'] is sandbox
    assert result['native_policy_schema_version'] == 3
    history = peer.queue.summary()
    authority.disable(env.control)
    # After real activation changes the enable receipt, restore normal policy
    # through a new qualified successor, rather than weakening rollback CAS.
    qualify(env, cid, peer_bundle(env, cid, predecessor=peer.binding_path.read_bytes()))
    restored = agy_headless.HeadlessBackend(before.runtime)
    assert restored.native.session_policy() == before.native.session_policy()
    assert restored.target == before.target and restored.binding['native_policy']['schema_version'] == 2
    assert restored.queue.summary() == history
    # Rechecking the existing tip cannot create another native effect.
    native.activate_existing_native_control(env.control)
    restored.native.vendor_database = env.db_path
    assert restored.observe_git(adapter)['status'] == 'git_unchanged'


@pytest.mark.parametrize('problem', ['v2', 'auto', 'sandbox_mismatch', 'sandbox_integer',
    'not_peer', 'expected_review', 'literal_review', 'credits', 'missing_review'])
def test_v3_join_override_requires_explicit_matching_reviewed_session_policy(
        qualified_env, monkeypatch, problem):
    env = qualified_env
    cid = str(uuid.uuid4())
    rec, _ = _enroll_strict_existing(env, cid, monkeypatch)
    authority.disable(env.control)
    before = agy_headless.HeadlessBackend(Path(rec['runtime']))
    binding = before.binding_path.read_bytes()
    history = before.queue.summary()
    with pytest.raises(AgentUnavailable):
        qualify(env, cid, override_bundle(env, cid, problem=problem))
    assert before.binding_path.read_bytes() == binding and before.queue.summary() == history


def test_v3_result_requires_literal_always_proceed_without_relaxing_default_parser(tmp_path):
    cid = str(uuid.uuid4())
    rows = stream(cid, tmp_path)
    rows[0]['init']['permission_mode'] = 'always-proceed'
    policy = dict(schema_version=3, sandbox=False, expected_permission_mode='always-proceed',
        capabilities=dict(git_wake=True, native_tools=TOOLS), policy_sha256='a'*64,
        policy=dict(agentMode='accept-edits', toolPermission='always-proceed', enableTerminalSandbox=False))
    def checked():
        raw = ('\n'.join(json.dumps(row) for row in rows)+'\n').encode()
        return parse_join_capture(raw, b'', 0, native_policy=policy, expected_session=cid,
            cwd=tmp_path, expected_model='gemini-4-carbon-high', expected_effort='high')
    assert checked()['outcome'] == 'completed'
    rows[0]['init']['permission_mode'] = 'request-review'
    assert checked()['outcome'] == 'uncertain'
    rows[0]['init']['permission_mode'] = 'always-proceed'
    rows[3]['step_update']['tool_info']['output'] = 'Command exited with code 1.\nfailed'
    assert checked()['outcome'] == 'uncertain'
    clean_text = [rows[0], rows[1], rows[-2], rows[-1]]
    raw = ('\n'.join(json.dumps(row) for row in clean_text)+'\n').encode()
    assert agy_native.parse_capture(raw, b'', 0, expected_session=cid, cwd=tmp_path,
        expected_model='gemini-4-carbon-high', expected_permission_mode='always-proceed')['outcome'] == 'uncertain'


def queue_snapshot(peer):
    with sqlite3.connect(peer.queue.path.as_uri()+'?mode=ro', uri=True) as db:
        return {table: db.execute('SELECT * FROM '+table+' ORDER BY 1').fetchall()
                for table in ['work', 'git_seen', 'metadata', 'sqlite_sequence']}


@pytest.mark.parametrize('historical_count', [0, 10000])
@pytest.mark.parametrize('plan_spelling', ['native', 'old_sqlite'])
def test_paused_successor_preserves_unattempted_git_and_handoff_then_coalesces_current_tip(
        qualified_env, monkeypatch, historical_count, plan_spelling):
    env = qualified_env
    monkeypatch.setattr(handoff, 'busy', lambda cid: False)
    # This synthetic migration/FIFO fixture already replaces native/ACL proof.
    # Keep OS resource sampling synthetic too, as test_agy_handoff.controls does;
    # real holder/SID checks belong to catalog/native ownership tests. Still
    # require this instance's actual held worker/custody lifetime locks.
    def fixture_worker_owner(backend):
        assert backend.worker is not None and backend._owns_lifetime(backend.worker)
        return backend.worker
    monkeypatch.setattr(handoff, 'worker_owner', fixture_worker_owner)
    cid = str(uuid.uuid4())
    rec, notifier = _enroll_strict_existing(env, cid, monkeypatch)
    authority.disable(env.control)
    qualify(env, cid, peer_bundle(env, cid))
    native.activate_existing_native_control(env.control)
    peer = agy_headless.HeadlessBackend(Path(rec['runtime']))
    peer.native.vendor_database = env.db_path
    if historical_count:
        with peer.queue.transaction() as db:
            db.executemany("INSERT INTO work(input_id,source,prompt,payload_sha256,state,admitted,attempted,receipt) "
                "VALUES (?,?,?,?,?,?,?,?)", [(f'history-{n}', 'bootstrap', 'old terminal work',
                    agy_native.sha(native.encoded(dict(target=peer.target.to_dict(), input_id=f'history-{n}',
                        source='bootstrap', prompt='old terminal work', oid=None)).encode()),
                    'completed', 1.0, 1.0, '{"outcome":"completed"}') for n in range(historical_count)])
    event = SimpleNamespace(repo_root=str(env.workspace), branch='main', upstream='origin/main',
        upstream_oid='a'*40, head_oid='0'*40, topology='remote_ahead', status='observed', blockers=[])
    adapter = SimpleNamespace(observe=lambda root: event)
    assert peer.observe_git(adapter)['status'] == 'git_baselined'
    event.upstream_oid = 'b'*40
    assert peer.observe_git(adapter)['status'] == 'enqueued'
    with peer.own_worker():
        handoff.request(peer, worker_epoch=peer.worker['worker_epoch'], request_id=str(uuid.uuid4()))
        assert handoff.advance(peer)['phase'] == 'ready'
    authority.disable(env.control)
    before = queue_snapshot(peer)
    baseline = (peer.directory/'git-current.json').read_bytes()
    held = (peer.directory/'handoff.json').read_bytes()
    binding = peer.binding_path.read_bytes()
    tx = qualify(env, cid, override_bundle(env, cid, sandbox=False, predecessor=binding))
    switched = agy_headless.HeadlessBackend(peer.runtime)
    switched.native.vendor_database = env.db_path
    assert switched.target == peer.target and queue_snapshot(switched) == before
    assert (switched.directory/'git-current.json').read_bytes() == baseline
    assert (switched.directory/'handoff.json').read_bytes() == held
    assert len(tx['preserved_pending_git']) == 1
    pending = tx['preserved_pending_git'][0]
    assert pending['oid'] == 'b'*40 and pending['input_id'] == peer.queue.git_input_id('b'*40)
    native.activate_existing_native_control(env.control)
    with switched.own_worker():
        assert switched.work_once(notifier) == {'status': 'handoff_paused'}
        event.upstream_oid = 'c'*40
        assert switched.observe_git(adapter)['status'] == 'coalesced'
        after = queue_snapshot(switched)
        assert after['work'][:-1] == before['work'][:-1]
        assert after['work'][-1][0] == pending['seq']
        assert after['work'][-1][1] == switched.queue.git_input_id('c'*40)
        assert after['work'][-1][5:7] == ('c'*40, 'queued')
        assert dict(after['git_seen']) == {'b'*40: 'coalesced', 'c'*40: 'queued'}
        assert switched.work_once(notifier) == {'status': 'handoff_paused'}
    with switched.queue.transaction() as db:
        plan = db.execute("EXPLAIN QUERY PLAN SELECT seq FROM work INDEXED BY pending_fifo "
            "WHERE state='queued' ORDER BY seq LIMIT 2").fetchall()
    assert len(plan) == 1
    detail = plan[0][-1]
    if plan_spelling == 'old_sqlite':
        detail = detail.replace('SEARCH work ', 'SEARCH TABLE work ', 1)
    assert re.fullmatch(r'SEARCH (?:TABLE )?work USING (?:COVERING )?INDEX pending_fifo \(state=\?\)', detail)


@pytest.mark.parametrize('problem', ['slack_reply', 'bootstrap', 'attempted_stamp',
    'fingerprint', 'input_id', 'git_seen', 'not_peer', 'active_native', 'initial_text', 'foreign_queue'])
def test_successor_retains_pending_refusal_for_active_unrelated_or_unverified_work(
        qualified_env, monkeypatch, problem):
    env = qualified_env
    cid = str(uuid.uuid4())
    rec, _ = _enroll_strict_existing(env, cid, monkeypatch)
    authority.disable(env.control)
    if problem != 'initial_text': qualify(env, cid, peer_bundle(env, cid))
    peer = agy_headless.HeadlessBackend(Path(rec['runtime']))
    peer.native.vendor_database = env.db_path
    oid = 'b'*40
    source = problem if problem in ('slack_reply', 'bootstrap') else 'git'
    peer.queue.enqueue(peer.queue.git_input_id(oid), 'Existing waiting work', source,
        oid=oid if source == 'git' else None)
    with peer.queue.transaction() as db:
        if problem == 'attempted_stamp': db.execute("UPDATE work SET attempted=1 WHERE state='queued'")
        elif problem == 'fingerprint': db.execute("UPDATE work SET payload_sha256=? WHERE state='queued'", ('0'*64,))
        elif problem == 'input_id': db.execute("UPDATE work SET input_id=? WHERE state='queued'", (str(uuid.uuid4()),))
        elif problem == 'git_seen': db.execute("UPDATE git_seen SET disposition='attempted'")
        elif problem == 'foreign_queue':
            foreign = dict(peer.target.to_dict(), thread_id=str(uuid.uuid4()))
            db.execute("UPDATE metadata SET value=? WHERE key='target'", (native.encoded(foreign),))
    before = queue_snapshot(peer)
    binding = peer.binding_path.read_bytes()
    bundle = override_bundle(env, cid, predecessor=binding)
    if problem == 'not_peer':
        bundle = peer_bundle(env, cid, predecessor=binding)
        q = json.loads(bundle.qual_path.read_text())
        q['native_profile']['capabilities']['git_wake'] = False
        bundle.qual_path.write_text(json.dumps(q), encoding='utf8')
        bundle.qual_sha = agy_native.sha(bundle.qual_path.read_bytes())
        app = json.loads(bundle.app_path.read_text());app['qualification_sha256'] = bundle.qual_sha
        bundle.app_path.write_text(json.dumps(app), encoding='utf8')
        bundle.app_sha = agy_native.sha(bundle.app_path.read_bytes())
    if problem == 'active_native': monkeypatch.setattr(native.agy_presence, 'busy', lambda cid: True)
    with pytest.raises(AgentUnavailable): qualify(env, cid, bundle)
    assert peer.binding_path.read_bytes() == binding and queue_snapshot(peer) == before
