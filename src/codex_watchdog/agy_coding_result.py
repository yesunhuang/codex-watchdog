"""Bounded native coding evidence. Unknown tools/results remain uncertain."""
import json
from pathlib import Path
import re

from .agy_native import MODEL,sha
from .antigravity_hook import decode,safe_path


def runner_proof(output):
    if not isinstance(output,str) or len(output.encode('utf8'))>32768:
        raise ValueError('runner_output_budget')
    match=re.fullmatch(r'Created At: [^\r\n]+\r?\nCompleted At: [^\r\n]+\r?\nCommand exited with code 0\.\r?\n\r?\nCommand output:\r?\n(.*)',output,re.S)
    if match is None:raise ValueError('runner_not_successful')
    lines=match[1].splitlines()
    if len(lines)!=2:raise ValueError('runner_proof_shape')
    proof,test=[decode(line.encode('utf8'),16384) for line in lines]
    if (set(proof)!={'event','appcontainer','outside_write_blocked','private_dummy_read_blocked'}
            or proof.get('event')!='sandbox_proof'
            or any(proof.get(key) is not True for key in ('appcontainer','outside_write_blocked','private_dummy_read_blocked'))
            or test.get('event')!='test_result' or test.get('status')!='pass'
            or type(test.get('cases')) is not int or not 1<=test['cases']<=100000):
        raise ValueError('runner_proof_unverified')
    return dict(appcontainer=True,outside_write_blocked=True,private_dummy_read_blocked=True,cases=test['cases'])


def parse_capture(stdout,stderr,returncode,*,expected_session,cwd,grant):
    from .agy_workspace import command,CONTEXT_FILES
    base=dict(outcome='uncertain',stdout_sha256=sha(stdout),stderr_sha256=sha(stderr),
              stdout_bytes=len(stdout),stderr_bytes=len(stderr),returncode=returncode)
    if returncode!=0 or stderr or not 0<len(stdout)<=262144:
        return dict(base,reason='native_error_or_diagnostic')
    try:
        if grant.get('policy_version')!=2:raise ValueError('unaccepted_policy_version')
        lines=stdout.splitlines()
        if not 3<=len(lines)<=256:raise ValueError('event_budget')
        rows=[decode(line,65536) for line in lines]
        if (rows[0].get('event')!='init' or rows[-1].get('event')!='result'
                or any(row.get('event')!='step_update' for row in rows[1:-1])):
            raise ValueError('event_shape')
        init=rows[0]['init'];result=rows[-1]['result'];workspace=safe_path(cwd)
        if (rows[0].get('conversation_id')!=expected_session or init.get('model')!=MODEL
                or init.get('permission_mode')!='request-review' or Path(init.get('cwd','')).resolve()!=workspace
                or result.get('conversation_id')!=expected_session or result.get('status')!='SUCCESS'
                or result.get('error') or result.get('denied_actions')
                or type(result.get('num_turns')) is not int or result['num_turns']<1
                or not isinstance(result.get('response'),str) or not result['response'].strip()
                or len(result['response'].encode())>8192):
            raise ValueError('native_result_identity')
        groups={};inputs=[];responses=[];tools=[];proofs=[]
        for row in rows[1:-1]:
            step=row['step_update'];index=step.get('step_index')
            if (step.get('conversation_id')!=expected_session or type(index) is not int or index<0
                    or step.get('state') not in ('ACTIVE','DONE') or step.get('error') or step.get('subagent_info')):
                raise ValueError('native_step_unverified')
            kind=step.get('step_type')
            if kind=='tool':
                name=step.get('tool_name');info=step['tool_info'];parameters=info['parameters']
                if (info.get('error') or info.get('name')!=name or not isinstance(parameters,dict)
                        or name not in ('read_file','view_file','write_file','edit_file','run_command')):
                    raise ValueError('native_tool_unverified')
                prior=groups.setdefault(index,dict(name=name,parameters=parameters,done=False))
                if prior['name']!=name or prior['parameters']!=parameters or prior['done']:
                    raise ValueError('native_tool_completion_changed')
                if name=='run_command':
                    if parameters!={'CommandLine':command(grant)}:raise ValueError('command_scope')
                    if step['state']=='DONE':proofs.append(runner_proof(info.get('output')))
                else:
                    if set(parameters)!={'Path'}:raise ValueError('file_scope_shape')
                    path=safe_path(parameters['Path'])
                    if path==workspace or workspace not in path.parents:raise ValueError('outside_file_scope')
                    relative=path.relative_to(workspace)
                    if relative.parts[0].casefold() in ('.git','.env','.gemini','.agents'):
                        raise ValueError('protected_file')
                    if (name in ('write_file','edit_file')
                            and relative.as_posix().casefold() in {item.casefold() for item in CONTEXT_FILES}):
                        raise ValueError('protected_context_write')
                    if name in ('write_file','edit_file') and info.get('output') not in (None,''):
                        raise ValueError('unknown_write_result')
                if step['state']=='DONE':
                    prior['done']=True
                    tools.append(dict(step_index=index,name=name,parameters_sha256=sha(json.dumps(parameters,sort_keys=True).encode()),
                                      output_sha256=sha(str(info.get('output','')).encode())))
            elif kind in ('user_input','agent_response','system_message','checkpoint'):
                if step.get('tool_info'):raise ValueError('hidden_tool')
                if kind in ('system_message','checkpoint') and step['state']!='DONE':raise ValueError('system_step_state')
                if step['state']=='DONE':
                    if kind=='user_input':inputs.append(index)
                    elif kind=='agent_response':responses.append(index)
            else:raise ValueError('native_step_type')
        if (len(inputs)!=1 or not responses or any(not value['done'] for value in groups.values())
                or not inputs[0]<max(responses) or any(not inputs[0]<index<max(responses) for index in groups)
                or len(proofs)!=1):
            raise ValueError('current_turn_or_test_unverified')
        return dict(base,outcome='completed',conversation_id=expected_session,model=MODEL,permission_mode='request-review',
            response=result['response'],response_sha256=sha(result['response'].encode()),native_num_turns=result['num_turns'],
            native_user_step_index=inputs[0],native_response_step_index=max(responses),
            coding_tools=tools,sandbox_test=proofs[0],usage=result.get('usage',{}),original_gui_attach=False)
    except (ValueError,TypeError,KeyError,AttributeError,RecursionError,OSError):
        return dict(base,reason='native_coding_stream_unverified')
