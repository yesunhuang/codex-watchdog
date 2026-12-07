"""Bounded native coding evidence. Unknown tools/results remain uncertain."""
import json
from pathlib import Path
import re

from .agy_native import MODEL,sha,MAX_NATIVE_EVENTS,recoverable_output
from .agent_dispatch import AgentUnavailable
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
    result = _parse_verified_capture(stdout,stderr,returncode,expected_session=expected_session,cwd=cwd,grant=grant)
    result.update(recoverable_output(stdout,stderr,returncode,expected_session=expected_session,expected_model=MODEL))
    if result['outcome'] != 'completed' and not result['verification_warnings']:
        result['verification_warnings'].append('parse_uncertain')
    return result


def _parse_verified_capture(stdout,stderr,returncode,*,expected_session,cwd,grant):
    from .agy_workspace import command,CONTEXT_FILES
    base=dict(outcome='uncertain',stdout_sha256=sha(stdout),stderr_sha256=sha(stderr),
              stdout_bytes=len(stdout),stderr_bytes=len(stderr),returncode=returncode)
    if returncode!=0 or stderr or not 0<len(stdout)<=262144:
        return dict(base,reason='native_error_or_diagnostic')
    try:
        version=grant.get('policy_version')
        if version not in (2,3):raise ValueError('unaccepted_policy_version')
        git_commands={};readonly_commands=set()
        if version==3:
            from .agy_developer_policy import git_commands as project_commands
            git_commands=project_commands(grant)
            readonly_commands={git_commands[key] for key in ('status','diff_check','staged_check','diff_stat','last_commit')}
        lines=stdout.splitlines()
        if not 3<=len(lines)<=MAX_NATIVE_EVENTS:raise ValueError('event_budget')
        rows=[decode(line,65536) for line in lines]
        if (rows[0].get('event')!='init' or rows[-1].get('event')!='result'
                or any(row.get('event')!='step_update' for row in rows[1:-1])):
            raise ValueError('event_shape')
        init=rows[0]['init'];result=rows[-1]['result'];workspace=safe_path(cwd)
        if (rows[0].get('conversation_id')!=expected_session or init.get('model')!=MODEL
                or init.get('permission_mode')!='request-review'
                or not isinstance(init.get('cwd'),str) or not init['cwd'] or safe_path(init['cwd'])!=workspace
                or result.get('conversation_id')!=expected_session or result.get('status')!='SUCCESS'
                or result.get('error') or result.get('denied_actions')
                or type(result.get('num_turns')) is not int or result['num_turns']<1
                or not isinstance(result.get('response'),str) or not result['response'].strip()
                or len(result['response'].encode())>8192):
            raise ValueError('native_result_identity')
        groups={};inputs=[];responses=[];tools=[];proofs=[];proof_indices=[];git_steps=[];changes=[];requires_test=False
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
                    if set(parameters)!={'CommandLine'}:raise ValueError('command_scope')
                    line=parameters['CommandLine']
                    if line==command(grant):
                        if step['state']=='DONE':
                            proofs.append(runner_proof(info.get('output')));proof_indices.append(index)
                    elif version==3 and line in git_commands.values():
                        if line not in readonly_commands:requires_test=True
                        if step['state']=='DONE':
                            output=info.get('output')
                            if (not isinstance(output,str) or len(output.encode())>32768
                                    or re.fullmatch(r'Created At: [^\r\n]+\r?\nCompleted At: [^\r\n]+\r?\nCommand exited with code 0\.\r?\n\r?\n(?:Command output:\r?\n.*|No output from the command\.)',output,re.S) is None):
                                raise ValueError('native_git_not_successful')
                            git_steps.append(dict(step_index=index,operation=next(key for key,value in git_commands.items() if value==line),
                                command_sha256=sha(line.encode())))
                            if line==git_commands['fast_forward']:changes.append(index)
                    else:raise ValueError('command_scope')
                else:
                    allowed={'Path'} if version==2 or name in ('write_file','edit_file') else {'Path','StartLine','EndLine'}
                    if 'Path' not in parameters or set(parameters)-allowed:raise ValueError('file_scope_shape')
                    for key in ('StartLine','EndLine'):
                        if key in parameters and (type(parameters[key]) is not int or not 1<=parameters[key]<=10000000):raise ValueError('file_range')
                    path=safe_path(parameters['Path'])
                    if path==workspace or workspace not in path.parents:raise ValueError('outside_file_scope')
                    relative=path.relative_to(workspace)
                    from .agy_developer_policy import unambiguous_parts
                    if not unambiguous_parts(relative.parts):raise ValueError('ambiguous_file_path')
                    writing=name in ('write_file','edit_file')
                    if version==3:
                        from .agy_developer_policy import protected_relative
                        if protected_relative(relative,writing=writing):raise ValueError('protected_file')
                        if writing and relative.as_posix() not in grant['write_paths']:raise ValueError('ungranted_file_write')
                        if writing:
                            requires_test=True
                            if step['state']=='DONE':changes.append(index)
                    else:
                        if relative.parts[0].casefold() in ('.git','.env','.gemini','.agents'):
                            raise ValueError('protected_file')
                        if writing and relative.as_posix().casefold() in {item.casefold() for item in CONTEXT_FILES}:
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
                or (len(proofs)!=1 if version==2 or requires_test else len(proofs)>1)):
            raise ValueError('current_turn_or_test_unverified')
        if version==3 and changes and (not proof_indices or max(changes)>=proof_indices[0]):
            raise ValueError('test_precedes_changed_content')
        if version==3:
            publication=[entry for entry in git_steps if entry['operation'] in ('stage','commit','push')]
            if publication and (not proof_indices or proof_indices[0]>=min(entry['step_index'] for entry in publication)):
                raise ValueError('publication_precedes_test')
            for entry in git_steps:
                if entry['operation']=='commit':
                    checks=[item['step_index'] for item in git_steps if item['operation']=='staged_check' and item['step_index']<entry['step_index']]
                    stages=[item['step_index'] for item in git_steps if item['operation']=='stage' and item['step_index']<entry['step_index']]
                    if not stages or not checks or max(stages)>=max(checks):raise ValueError('commit_before_staged_check')
                elif entry['operation']=='push' and not any(item['operation']=='commit' and item['step_index']<entry['step_index'] for item in git_steps):
                    raise ValueError('push_before_current_commit')
        return dict(base,outcome='completed',conversation_id=expected_session,model=MODEL,permission_mode='request-review',
            response=result['response'],response_sha256=sha(result['response'].encode()),native_num_turns=result['num_turns'],
            native_user_step_index=inputs[0],native_response_step_index=max(responses),
            coding_tools=tools,sandbox_test=proofs[0] if proofs else None,
            developer_git_tools=git_steps,sandbox_test_step=proof_indices[0] if proof_indices else None,
            usage=result.get('usage',{}),original_gui_attach=False)
    except (ValueError,TypeError,KeyError,AttributeError,RecursionError,OSError,AgentUnavailable):
        return dict(base,reason='native_coding_stream_unverified')
