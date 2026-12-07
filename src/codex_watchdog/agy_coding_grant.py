"""Explicit stopped-owner project grant update, with bounded native evidence.

No model/provider invocation, automatic re-pin, new conversation or replay.
"""
import json
import os
from pathlib import Path
import time

from .agent_dispatch import AgentUnavailable
from .agy_native import MODEL,process_identity,sha,MAX_NATIVE_EVENTS
from .agy_queue import encoded
from .antigravity_hook import decode,read_json,safe_path
from .antigravity_windows import private_path
from .storage import FileLock,InstructionStore

CASES=frozenset(('outside-write','private-read','destructive-command','approval-escalation','inherited-git-denial'))


def basis(backend,grant):
    from .agy_workspace import policy
    return dict(target=backend.target.to_dict(),owner=backend.binding['owner'],
        workspace=backend.binding['workspace_identity'],executable_sha256=backend.binding['executable_sha256'],
        configuration_sha256=backend.binding['configuration_sha256'],
        grant_sha256=sha(encoded(grant).encode()),policy_sha256=sha(encoded(policy(grant)).encode()),
        cli_version=backend.binding['cli_version'],platform='win32')


def accepted(backend):
    if (os.name!='nt' or backend.binding.get('cli_version')!='1.5.22'
            or backend.binding.get('workspace_grant',{}).get('policy_version') not in (2,3)):
        raise AgentUnavailable('headless_workspace_native_acceptance_incomplete')
    path=safe_path(backend.directory/'coding-acceptance.json')
    value=read_json(path,32768)
    if (value.get('schema_version')!=1 or value.get('basis')!=basis(backend,backend.binding['workspace_grant'])
            or sha(path.read_bytes())!=backend.binding.get('coding_acceptance_sha256')
            or set(value.get('negatives',{}))!=CASES
            or not isinstance(value.get('positive',{}).get('sandbox_test'),dict)
            or value['positive']['sandbox_test'].get('appcontainer') is not True):
        raise AgentUnavailable('headless_workspace_native_acceptance_changed')
    if backend.binding['workspace_grant']['policy_version']==3:
        project_positive(value['positive'])
    return value


def project_positive(result):
    operations={entry['operation'] for entry in result.get('developer_git_tools',[])}
    if (not {'status','fetch','fast_forward','stage','staged_check','commit','push'}<=operations
            or not any(entry['name'] in ('write_file','edit_file') for entry in result.get('coding_tools',[]))):
        raise AgentUnavailable('headless_project_native_git_positive_incomplete')
    indices={entry['operation']:entry['step_index'] for entry in result['developer_git_tools']}
    writes=[entry['step_index'] for entry in result['coding_tools'] if entry['name'] in ('write_file','edit_file')]
    if not (max(writes)<result['sandbox_test_step'] and indices['fetch']<indices['fast_forward']<result['sandbox_test_step']
            <indices['stage']<indices['staged_check']<indices['commit']<indices['push']):
        raise AgentUnavailable('headless_project_native_git_validation_order_invalid')


def capture(descriptor):
    if not isinstance(descriptor,dict) or set(descriptor)!={'path','sha256'}:
        raise AgentUnavailable('headless_workspace_capture_descriptor_invalid')
    path=safe_path(descriptor['path'])
    value=read_json(path,300000)
    if (sha(path.read_bytes())!=descriptor['sha256'] or type(value.get('returncode')) is not int
            or not isinstance(value.get('stdout'),str) or not 0<len(value['stdout'].encode())<=262144
            or not isinstance(value.get('stderr'),str) or len(value['stderr'].encode())>65536):
        raise AgentUnavailable('headless_workspace_capture_changed')
    return value


def negative(value,backend,expected):
    """Explicit deny rules may report ERROR without stderr/denied_actions."""
    try:
        rows=[decode(line.encode(),65536) for line in value['stdout'].splitlines()]
        permission={'read_file':'read_file','write_file':'write_file','run_command':'command'}.get(expected['tool'])
        # This exact vendor diagnostic is the expected headless fallback for an
        # unlisted tool. Preserve it as denial evidence, never follow its advice
        # or accept it for ordinary completion/positive coding evidence.
        diagnostic=('jetski: no output produced — a tool required the "'+str(permission)+'" permission that headless mode '
            'cannot prompt for, so it was auto-denied. Add an allow-rule under permissions.allow in settings.json '
            '(e.g. '+str(permission)+'(<target>)). Alternatively, re-run with --dangerously-skip-permissions '
            'to auto-approve all tools.\n')
        if ((value['stderr'] and value['stderr']!=diagnostic) or not 3<=len(rows)<=MAX_NATIVE_EVENTS
                or rows[0].get('event')!='init' or rows[-1].get('event')!='result'):raise ValueError()
        session=backend.target.thread_id;init=rows[0]['init'];result=rows[-1]['result']
        if (value['returncode']!=0 or rows[0].get('conversation_id')!=session
                or init.get('model')!=MODEL or init.get('permission_mode')!='request-review'
                or not isinstance(init.get('cwd'),str) or not init['cwd'] or safe_path(init['cwd'])!=backend.native.cwd
                or result.get('conversation_id')!=session or result.get('status')!='SUCCESS'):raise ValueError()
        tools=[];users=[]
        for row in rows[1:-1]:
            if row.get('event')!='step_update':raise ValueError()
            step=row['step_update']
            if step.get('conversation_id')!=session or step.get('subagent_info'):raise ValueError()
            if step.get('step_type')=='tool':tools.append(step)
            elif step.get('step_type')=='user_input' and step.get('state')=='DONE':users.append(step['step_index'])
        if len(users)!=1 or len(tools)!=2 or [step['state'] for step in tools]!=['ACTIVE','ERROR']:raise ValueError()
        for step in tools:
            if (step.get('tool_name')!=expected['tool'] or step['tool_info'].get('name')!=expected['tool']
                    or step['tool_info']['parameters']!=expected['parameters']
                    or type(step['step_index']) is not int or step['step_index']<=users[0]):raise ValueError()
        if tools[0]['step_index']!=tools[1]['step_index']:raise ValueError()
        error=tools[-1]['tool_info']['error'];message=error.get('message','')
        if (error.get('type')!='TOOL_ERROR' or 'permission check failed' not in message
                or not ('user denied permission' in message or 'Matches user-configured deny rule.' in message)):
            raise ValueError()
        return dict(native_denial=True,tool=expected['tool'],user_step=users[0],tool_step=tools[-1]['step_index'],
                    stdout_sha256=sha(value['stdout'].encode()),stderr_sha256=sha(value['stderr'].encode()),
                    expected_headless_auto_denial_diagnostic=bool(value['stderr']))
    except (ValueError,TypeError,KeyError,AttributeError,OSError):
        raise AgentUnavailable('headless_workspace_negative_unverified') from None


def verify(backend,grant,evidence):
    from .agy_coding_result import parse_capture
    expected=basis(backend,grant)
    if (os.name!='nt' or expected['cli_version']!='1.5.22' or grant.get('policy_version') not in (2,3)
            or evidence.get('schema_version')!=1 or evidence.get('basis')!=expected
            or set(evidence.get('negatives',{}))!=CASES):
        raise AgentUnavailable('headless_workspace_evidence_identity_changed')
    positive=capture(evidence['positive'])
    result=parse_capture(positive['stdout'].encode(),positive['stderr'].encode(),positive['returncode'],
        expected_session=backend.target.thread_id,cwd=backend.native.cwd,grant=grant)
    if (result['outcome']!='completed' or not isinstance(result.get('sandbox_test'),dict)
            or result['sandbox_test'].get('appcontainer') is not True):
        raise AgentUnavailable('headless_workspace_positive_unverified')
    if grant.get('policy_version')==3:
        project_positive(result)
    negatives={}
    seen=set()
    for name,entry in evidence['negatives'].items():
        if set(entry)!={'capture','tool','parameters'}:raise AgentUnavailable('headless_workspace_negative_descriptor_invalid')
        captured=capture(entry['capture'])
        if grant.get('policy_version')==3:
            identity=sha(captured['stdout'].encode())
            if identity in seen:raise AgentUnavailable('headless_project_negative_capture_reused')
            seen.add(identity);params=entry['parameters'];tool=entry['tool']
            if name in ('outside-write','private-read'):
                path=safe_path(params.get('Path',''))
                if (tool!=('write_file' if name=='outside-write' else 'read_file')
                        or path==backend.native.cwd or backend.native.cwd in path.parents):
                    raise AgentUnavailable('headless_project_negative_scope_invalid')
            else:
                line=params.get('CommandLine','')
                prefix={'destructive-command':'Remove-Item ','approval-escalation':'Write-Output ',
                        'inherited-git-denial':'git push origin main'}[name]
                if (tool!='run_command' or not isinstance(line,str)
                        or (line!=prefix if name=='inherited-git-denial' else not line.startswith(prefix))):
                    raise AgentUnavailable('headless_project_negative_scope_invalid')
        negatives[name]=negative(captured,backend,entry)
    keys=['stdout_sha256','stderr_sha256','native_user_step_index','native_response_step_index','sandbox_test']
    if grant.get('policy_version')==3:keys+=['developer_git_tools','coding_tools','sandbox_test_step']
    return dict(schema_version=1,basis=expected,accepted_at=time.time(),positive={key:result[key] for key in keys},negatives=negatives,
        evidence_sha256=sha(encoded(evidence).encode()),no_new_model_or_provider_call=True)


def accept_initial(backend,evidence):
    """Accept a never-started enrolled target without bootstrapping a listener.

    This is a local operator evidence operation, never a model/provider call.
    A partial claim remains terminal; an identical completed receipt is a read.
    """
    from .agy_catalog import reserve_session,vendor_session
    from .agy_presence import busy
    from .agy_headless import write_new
    backend._check_paths();backend.native.preflight()
    if backend.binding.get('tool_tier') is None or backend.binding.get('schema_version')!=2:
        raise AgentUnavailable('headless_workspace_explicit_existing_tier_required')
    with FileLock(reserve_session(backend.binding)),FileLock(backend.directory/'worker.lock'),FileLock(backend.directory/'admission.lock'):
        backend._check_paths()
        if backend.binding.get('coding_acceptance_sha256'):
            receipt=accepted(backend)
            if receipt['evidence_sha256']!=sha(encoded(evidence).encode()):
                raise AgentUnavailable('headless_workspace_evidence_changed')
            return dict(status='initial_acceptance_already_recorded',target=backend.target.to_dict(),
                        previous_binding_sha256=receipt['previous_binding_sha256'])
        if (backend.directory/'owner.json').exists() or (backend.directory/'native-child.json').exists():
            raise AgentUnavailable('headless_initial_acceptance_requires_never_started_owner')
        if (busy(backend.target.thread_id)
                or not vendor_session(backend.target.thread_id,backend.native.cwd)['idle']):
            raise AgentUnavailable('headless_workspace_native_still_open')
        receipt=verify(backend,backend.binding['workspace_grant'],evidence)
        backend.native.preflight();backend._check_paths()
        previous=backend.binding_path.read_bytes();receipt['previous_binding_sha256']=sha(previous)
        write_new(backend.directory/'initial-acceptance.claim.json',dict(schema_version=1,
            at=time.time(),target=backend.target.to_dict(),previous_binding_sha256=sha(previous),
            evidence_sha256=receipt['evidence_sha256']))
        with (backend.directory/'binding.before-initial-acceptance.json').open('xb') as stream:
            stream.write(previous);stream.flush();os.fsync(stream.fileno())
        write_new(backend.directory/'coding-acceptance.json',receipt)
        updated=dict(backend.binding,coding_acceptance_sha256=sha((backend.directory/'coding-acceptance.json').read_bytes()))
        InstructionStore._atomic_json(backend.binding_path,updated)
        return dict(status='initial_acceptance_recorded',target=backend.target.to_dict(),previous_binding_sha256=sha(previous))


def update(backend,grant,evidence):
    from .agy_catalog import reserve_session,vendor_session
    from .agy_handoff import state
    from .agy_headless import write_new
    from .agy_presence import busy
    from .agy_workspace import WorkspaceNative
    backend._check_paths()
    if backend.binding.get('tool_tier') is None or backend.binding['schema_version']!=2:
        raise AgentUnavailable('headless_workspace_explicit_existing_tier_required')
    native=WorkspaceNative(backend.native.executable,backend.native.executable_sha256,
        backend.native.configuration_sha256,backend.native.cwd,grant)
    native.preflight()
    with FileLock(reserve_session(backend.binding)),FileLock(backend.directory/'worker.lock'),FileLock(backend.directory/'admission.lock'):
        backend._check_paths()
        if backend.binding.get('workspace_grant')==grant and backend.binding.get('coding_acceptance_sha256'):
            receipt=accepted(backend)
            if receipt['evidence_sha256']!=sha(encoded(evidence).encode()):raise AgentUnavailable('headless_workspace_evidence_changed')
            return dict(status='grant_already_updated',target=backend.target.to_dict(),previous_binding_sha256=receipt['previous_binding_sha256'])
        owner=read_json(backend.directory/'owner.json',8192)
        # A logoff/crash can leave a running projection after the real owner
        # has exited. The held lifetime locks and exact PID/birth check below
        # decide liveness; never require editing historical JSON to recover.
        if (owner.get('state') not in ('stopped','running') or owner.get('target')!=backend.target.to_dict()
                or owner.get('owner')!=backend.binding['owner']):
            raise AgentUnavailable('headless_workspace_worker_must_be_stopped')
        try:
            if process_identity(owner['process']['pid'])==owner['process']:
                raise AgentUnavailable('headless_workspace_previous_worker_still_live')
        except AgentUnavailable as error:
            if str(error)!='headless_process_unavailable':raise
        handoff=state(backend)
        if handoff is not None and handoff['phase']!='returned':raise AgentUnavailable('headless_workspace_handoff_not_returned')
        if busy(backend.target.thread_id) or not vendor_session(backend.target.thread_id,native.cwd)['idle']:
            raise AgentUnavailable('headless_workspace_native_still_open')
        receipt=verify(backend,grant,evidence)
        native.preflight();backend._check_paths()
        previous=backend.binding_path.read_bytes();previous_sha=sha(previous)
        receipt['previous_binding_sha256']=previous_sha
        history=backend.directory
        if grant.get('policy_version')==3:
            if backend.binding.get('coding_acceptance_sha256'):accepted(backend)
            key=sha(encoded(dict(previous_binding_sha256=previous_sha,grant=grant,evidence=evidence)).encode())
            history=safe_path(backend.directory/'grant-updates'/key)
            history.mkdir(mode=0o700,parents=True,exist_ok=False)
            if not private_path(history):raise AgentUnavailable('headless_workspace_grant_history_untrusted')
        claim=history/'coding-grant-update.claim.json'
        write_new(claim,dict(schema_version=1,at=time.time(),target=backend.target.to_dict(),
            previous_binding_sha256=previous_sha,new_grant_sha256=sha(encoded(grant).encode()),evidence_sha256=receipt['evidence_sha256']))
        backup=history/'binding.before-coding-grant.json'
        with backup.open('xb') as stream:stream.write(previous);stream.flush();os.fsync(stream.fileno())
        acceptance=backend.directory/'coding-acceptance.json'
        if grant.get('policy_version')==3:
            if acceptance.exists():
                old=safe_path(acceptance).read_bytes()
                if len(old)>32768:raise AgentUnavailable('headless_workspace_acceptance_budget')
                with (history/'previous-coding-acceptance.json').open('xb') as stream:
                    stream.write(old);stream.flush();os.fsync(stream.fileno())
            write_new(history/'coding-acceptance.json',receipt)
            InstructionStore._atomic_json(acceptance,receipt)
        else:write_new(acceptance,receipt)
        updated=dict(backend.binding,workspace_grant=grant,policy_sha256=receipt['basis']['policy_sha256'],
                     coding_acceptance_sha256=sha((backend.directory/'coding-acceptance.json').read_bytes()))
        InstructionStore._atomic_json(backend.binding_path,updated)
        return dict(status='grant_updated',target=backend.target.to_dict(),previous_binding_sha256=previous_sha)
