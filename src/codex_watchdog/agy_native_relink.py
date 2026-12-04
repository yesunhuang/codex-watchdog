"""Explicit stopped-owner relocation of already-approved native bytes; no re-pin."""
from copy import copy
import os
import subprocess

from .agent_dispatch import AgentUnavailable
from .agy_native import child_environment,executable_hash,process_identity,sha
from .antigravity_hook import read_json,safe_path
from .antigravity_windows import private_path
from .storage import FileLock,InstructionStore


def relink(backend,executable,*,version_runner=subprocess.run):
    from .agy_catalog import reserve_session,vendor_session
    from .agy_handoff import state
    from .agy_headless import write_new
    from .agy_presence import busy
    backend._check_paths()
    candidate=safe_path(executable)
    if not private_path(candidate) or executable_hash(candidate)!=backend.binding['executable_sha256']:
        raise AgentUnavailable('headless_relink_requires_identical_approved_bytes')
    native=copy(backend.native);native.executable=candidate
    native.preflight()
    if backend.binding.get('tool_tier') is not None:
        from .agy_coding_grant import accepted
        accepted(backend)
    with FileLock(reserve_session(backend.binding)),FileLock(backend.directory/'worker.lock'),FileLock(backend.directory/'admission.lock'):
        owner=read_json(backend.directory/'owner.json',8192)
        if (owner.get('state')!='stopped' or owner.get('target')!=backend.target.to_dict()
                or owner.get('owner')!=backend.binding['owner']):
            raise AgentUnavailable('headless_relink_worker_must_be_stopped')
        try:
            if process_identity(owner['process']['pid'])==owner['process']:
                raise AgentUnavailable('headless_relink_previous_worker_still_live')
        except AgentUnavailable as error:
            if str(error)!='headless_process_unavailable':raise
        handoff=state(backend)
        if handoff is not None and handoff['phase']!='returned':
            raise AgentUnavailable('headless_relink_handoff_not_returned')
        if busy(backend.target.thread_id) or backend._current_child_busy():
            raise AgentUnavailable('headless_native_conversation_already_open')
        before_vendor=vendor_session(backend.target.thread_id,backend.native.cwd)
        if not before_vendor['idle']:raise AgentUnavailable('headless_relink_vendor_not_idle')
        previous=backend.binding_path.read_bytes();previous_sha=sha(previous)
        directory=safe_path(backend.directory/'native-path-changes')
        directory.mkdir(exist_ok=True,mode=0o700)
        if not private_path(directory):raise AgentUnavailable('headless_relink_directory_untrusted')
        if backend.binding.get('executable')==str(candidate):
            retained=backend.binding.get('native_relink')
            if retained is not None:
                if (not isinstance(retained,dict) or retained.get('schema_version')!=1
                        or set(retained)!={'schema_version','request_key','previous_binding_sha256'}):
                    raise AgentUnavailable('headless_relink_metadata_unrecognized')
                prior=retained['previous_binding_sha256']
                key=sha((prior+'\0'+str(candidate)).encode())
                if key!=retained['request_key']:
                    raise AgentUnavailable('headless_relink_metadata_unrecognized')
                receipt=read_json(directory/(key+'.receipt.json'),8192)
                backup=safe_path(directory/(key+'.before.json'))
                if (not private_path(backup) or backup.stat().st_size>32768
                        or sha(backup.read_bytes())!=prior
                        or receipt.get('binding_sha256')!=previous_sha
                        or receipt.get('target')!=backend.target.to_dict()
                        or receipt.get('status')!='native_path_relinked'):
                    raise AgentUnavailable('headless_relink_receipt_changed')
            return dict(status='native_already_linked',target=backend.target.to_dict(),
                previous_binding_sha256=retained['previous_binding_sha256'] if retained else previous_sha,model_calls=0)
        key=sha((previous_sha+'\0'+str(candidate)).encode())
        write_new(directory/(key+'.claim.json'),dict(schema_version=1,target=backend.target.to_dict(),
            previous_binding_sha256=previous_sha,candidate=str(candidate),executable_sha256=backend.binding['executable_sha256'],
            no_model_call=True,no_new_tool_permission=True))
        with (directory/(key+'.before.json')).open('xb') as stream:
            stream.write(previous);stream.flush();os.fsync(stream.fileno())
        version=version_runner([str(candidate),'--version'],shell=False,cwd=backend.directory,
            stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=10,
            env=child_environment(),**({'creationflags':subprocess.CREATE_NO_WINDOW} if os.name=='nt' else {}))
        if (version.returncode!=0 or version.stderr or len(version.stdout)>1024
                or version.stdout.decode('utf8').strip()!=backend.binding['cli_version']):
            raise AgentUnavailable('headless_relink_cli_version_changed')
        native.preflight()
        backend._check_paths()
        if (backend.binding_path.read_bytes()!=previous or busy(backend.target.thread_id)
                or backend._current_child_busy()
                or vendor_session(backend.target.thread_id,backend.native.cwd)!=before_vendor):
            raise AgentUnavailable('headless_relink_state_changed')
        metadata=dict(schema_version=1,request_key=key,previous_binding_sha256=previous_sha)
        updated=dict(backend.binding,executable=str(candidate),native_relink=metadata)
        InstructionStore._atomic_json(backend.binding_path,updated)
        result=dict(status='native_path_relinked',target=backend.target.to_dict(),previous_binding_sha256=previous_sha,
            executable_sha256=backend.binding['executable_sha256'],cli_version=backend.binding['cli_version'],model_calls=0,
            same_UUID_generation_policy_grant_and_queue=True)
        write_new(directory/(key+'.receipt.json'),dict(schema_version=1,
            binding_sha256=sha(backend.binding_path.read_bytes()),**result))
        return result
