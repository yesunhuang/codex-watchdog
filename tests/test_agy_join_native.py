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
    assert result['native_settings_owned'] is True
    raw = ('\n'.join(json.dumps(r) for r in rows)+'\n').encode()
    assert result['stdout_bytes'] == len(raw) and 'stdout_sha256' not in result
    assert agy_native.parse_capture(raw, b'', 0, expected_session=cid, cwd=tmp_path,
        expected_model='gemini-4-carbon-high', expected_permission_mode='request-review')['outcome'] == 'uncertain'


@pytest.mark.parametrize('problem', ['foreign', 'denied', 'unfinished', 'duplicate', 'old_tool', 'failed_command', 'invalid_argument'])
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


def queue_snapshot(peer):
    with sqlite3.connect(peer.queue.path.as_uri()+'?mode=ro', uri=True) as db:
        return {table: db.execute('SELECT * FROM '+table+' ORDER BY 1').fetchall()
                for table in ['work', 'git_seen', 'metadata', 'sqlite_sequence']}


@pytest.mark.parametrize('permission_mode',['request-review','always-proceed','native-future-mode'])
def test_native_model_and_tool_choices_are_not_frozen_permission_grants(tmp_path,permission_mode):
    cid=str(uuid.uuid4());rows=stream(cid,tmp_path,tool='new_native_tool',output='Done')
    rows[0]['init'].update(model='gemini-4-neon-high',permission_mode=permission_mode,agent_mode='native-choice')
    result=parse(rows,cid,tmp_path)
    assert result['outcome']=='completed' and result['model']=='gemini-4-neon-high'
    assert result['native_settings_owned'] is True
    assert result['coding_tools'][0]['name']=='new_native_tool'


@pytest.mark.parametrize('problem',['root','result_uuid','user_uuid','missing_final','nonzero','stderr'])
def test_native_turn_keeps_real_scope_completion_and_process_fences(tmp_path,problem):
    cid=str(uuid.uuid4());rows=stream(cid,tmp_path);stderr=b'';code=0
    if problem=='root':rows[0]['init']['cwd']=str(tmp_path.parent)
    elif problem=='result_uuid':rows[-1]['result']['conversation_id']=str(uuid.uuid4())
    elif problem=='user_uuid':rows[1]['step_update']['conversation_id']=str(uuid.uuid4())
    elif problem=='missing_final':rows.pop()
    elif problem=='nonzero':code=1
    else:stderr=b'native tool diagnostic'
    result=parse_join_capture(('\n'.join(json.dumps(r) for r in rows)+'\n').encode(),stderr,code,
        native_policy={'schema_version':4,'native_settings_owned':True},expected_session=cid,
        cwd=tmp_path,expected_model='gemini-4-carbon-high',expected_effort='high')
    assert result['outcome']=='uncertain'
    assert result['verification_warnings']


def test_native_resource_budgets_and_guidance_do_not_impose_permission_policy(tmp_path):
    assert native_turn_timeout({'schema_version':1})==120
    profile={'schema_version':4,'native_settings_owned':True,'capabilities':{'turn_budget':{
        'schema_version':1,'timeout_seconds':3300,'stdout_bytes':1048576}}}
    assert native_turn_timeout(profile)==3300 and native_stdout_limit(profile)==1048576
    for platform in ('nt','posix'):
        assert git_tool_guidance(profile,platform=platform)==''
