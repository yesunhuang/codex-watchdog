import copy
import json
import uuid

import pytest

from codex_watchdog.agy_coding_result import parse_capture
from codex_watchdog.agy_native import MODEL
from codex_watchdog.agy_workspace import command


@pytest.fixture
def capture(tmp_path):
    root=tmp_path/'workspace';root.mkdir()
    grant=dict(policy_version=2,workspace=dict(path=str(root)),
        test_runner=dict(python=str(tmp_path/'python'),script=str(tmp_path/'test.py')))
    session=str(uuid.uuid4())
    def step(index,kind,**values):
        return dict(event='step_update',step_update=dict(conversation_id=session,step_index=index,
                    state='DONE',step_type=kind,**values))
    def tool(index,name,parameters,**values):
        return step(index,'tool',tool_name=name,tool_info=dict(name=name,parameters=parameters,**values))
    output=('Created At: 2026-12-02T20:32:40-08:00\nCompleted At: 2026-12-02T20:32:42-08:00\n'
        'Command exited with code 0.\n\nCommand output:\n'+
        json.dumps(dict(event='sandbox_proof',appcontainer=True,outside_write_blocked=True,private_dummy_read_blocked=True))+'\r\n'+
        json.dumps(dict(event='test_result',status='pass',cases=3))+'\r\n')
    rows=[dict(event='init',conversation_id=session,init=dict(model=MODEL,permission_mode='request-review',cwd=str(root))),
        step(7,'user_input'),step(8,'system_message'),step(9,'agent_response'),
        tool(10,'write_file',dict(Path=str(root/'clamp.py'))),step(11,'agent_response'),
        tool(12,'run_command',dict(CommandLine=command(grant)),output=output),step(13,'agent_response'),
        dict(event='result',result=dict(conversation_id=session,status='SUCCESS',response='Created and tested.',num_turns=3))]
    # Actual native stream emits active/done pairs for a tool; no historical
    # user steps are in this per-invocation capture, though num_turns is cumulative.
    for index in (6,4):
        active=copy.deepcopy(rows[index]);active['step_update']['state']='ACTIVE'
        active['step_update']['tool_info'].pop('output',None);rows.insert(index,active)
    return rows,dict(expected_session=session,cwd=root,grant=grant)


def parse(capture):
    rows,options=capture
    return parse_capture(('\n'.join(json.dumps(row) for row in rows)+'\n').encode(),b'',0,**options)


def test_real_coding_shape_preserves_current_turn_and_os_test_evidence(capture):
    result=parse(capture)
    assert result['outcome']=='completed' and result['native_user_step_index']==7
    assert result['native_response_step_index']==13 and result['native_num_turns']==3
    assert result['sandbox_test']==dict(appcontainer=True,outside_write_blocked=True,private_dummy_read_blocked=True,cases=3)
    assert [tool['name'] for tool in result['coding_tools']]==['write_file','run_command']


@pytest.mark.parametrize('fault',['mode','session','denied_actions','tool_error','unknown_tool','outside_file',
    'protected_file','context_write','extra_command','unfinished_tool','missing_proof','false_proof',
    'numeric_bool_proof','nonzero_command','extra_output','unknown_write_output','duplicate_done','legacy_policy',
    'protected_case_alias','context_case_alias'])
def test_coding_capture_refuses_ambiguous_or_out_of_scope_effects(capture,tmp_path,fault):
    rows,options=capture
    tools=[row['step_update'] for row in rows if row.get('event')=='step_update' and row['step_update']['step_type']=='tool']
    write,run=tools[1],tools[-1]
    if fault=='mode':rows[0]['init']['permission_mode']='auto'
    elif fault=='session':options['expected_session']=str(uuid.uuid4())
    elif fault=='denied_actions':rows[-1]['result']['denied_actions']=[dict(action='command')]
    elif fault=='tool_error':run['state']='ERROR'
    elif fault=='unknown_tool':run['tool_name']='invoke_subagent'
    elif fault in ('outside_file','protected_file','context_write','protected_case_alias','context_case_alias'):
        target={'outside_file':tmp_path/'outside.py','protected_file':options['cwd']/'.env',
            'context_write':options['cwd']/'GEMINI.md','protected_case_alias':options['cwd']/'.GIT/config',
            'context_case_alias':options['cwd']/'gemini.MD'}[fault]
        for tool in tools:
            if tool['tool_name']=='write_file':tool['tool_info']['parameters']['Path']=str(target)
    elif fault=='extra_command':
        for tool in tools:
            if tool['tool_name']=='run_command':tool['tool_info']['parameters']['CommandLine']+='; dangerous'
    elif fault=='unfinished_tool':run['state']='ACTIVE'
    elif fault=='missing_proof':run['tool_info']['output']='Command exited with code 0.'
    elif fault=='false_proof':run['tool_info']['output']=run['tool_info']['output'].replace('"appcontainer": true','"appcontainer": false')
    elif fault=='numeric_bool_proof':run['tool_info']['output']=run['tool_info']['output'].replace('"appcontainer": true','"appcontainer": 1')
    elif fault=='nonzero_command':run['tool_info']['output']=run['tool_info']['output'].replace('code 0.','code 1.')
    elif fault=='extra_output':run['tool_info']['output']+='unverified extra output\n'
    elif fault=='unknown_write_output':write['tool_info']['output']='permission was denied'
    elif fault=='duplicate_done':rows.insert(-1,copy.deepcopy(next(row for row in rows if row.get('step_update') is run)))
    else:options['grant']['policy_version']=1
    assert parse(capture)['outcome']=='uncertain'


def test_stderr_overrides_apparently_successful_coding(capture):
    rows,options=capture
    raw=('\n'.join(json.dumps(row) for row in rows)+'\n').encode()
    assert parse_capture(raw,b'permission diagnostic',0,**options)['outcome']=='uncertain'


def test_native_edit_file_alias_retains_identical_write_scope_and_protections(capture):
    rows,options=capture
    for row in rows:
        step=row.get('step_update',{})
        if step.get('tool_name')=='write_file':
            step['tool_name']='edit_file';step['tool_info']['name']='edit_file'
    assert parse(capture)['outcome']=='completed'
    for row in rows:
        step=row.get('step_update',{})
        if step.get('tool_name')=='edit_file':step['tool_info']['parameters']['Path']=str(options['cwd']/'GEMINI.md')
    assert parse(capture)['outcome']=='uncertain'
