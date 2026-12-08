"""Explicit stopped-owner native executable path update; no content attestation."""
from copy import copy
import os
import subprocess
import uuid

from .agent_dispatch import AgentUnavailable
from .agy_native import process_identity
from .antigravity_hook import read_json, safe_path
from .antigravity_windows import private_path
from .storage import FileLock, InstructionStore


def relink(backend, executable, *, version_runner=subprocess.run):
    from .agy_catalog import reserve_session, vendor_session
    from .agy_handoff import state
    from .agy_headless import write_new
    from .agy_presence import busy
    backend._check_paths()
    candidate = safe_path(executable)
    if not private_path(candidate) or not candidate.is_file():
        raise AgentUnavailable('headless_relink_executable_untrusted')
    native = copy(backend.native)
    native.executable = candidate
    native.preflight()
    with FileLock(reserve_session(backend.binding)), FileLock(backend.directory/'worker.lock'), FileLock(backend.directory/'admission.lock'):
        owner = read_json(backend.directory/'owner.json', 8192)
        if (owner.get('state') != 'stopped' or owner.get('target') != backend.target.to_dict()
                or owner.get('owner') != backend.binding['owner']):
            raise AgentUnavailable('headless_relink_worker_must_be_stopped')
        try:
            if process_identity(owner['process']['pid']) == owner['process']:
                raise AgentUnavailable('headless_relink_previous_worker_still_live')
        except AgentUnavailable as error:
            if str(error) != 'headless_process_unavailable':
                raise
        handoff = state(backend)
        if handoff is not None and handoff['phase'] != 'returned':
            raise AgentUnavailable('headless_relink_handoff_not_returned')
        if busy(backend.target.thread_id) or backend._current_child_busy():
            raise AgentUnavailable('headless_native_conversation_already_open')
        before_vendor = vendor_session(backend.target.thread_id, native.cwd)
        if not before_vendor['idle']:
            raise AgentUnavailable('headless_relink_vendor_not_idle')
        if backend.binding.get('executable') == str(candidate):
            return dict(status='native_already_linked', target=backend.target.to_dict(), model_calls=0)
        previous = backend.binding_path.read_bytes()
        directory = safe_path(backend.directory/'native-path-changes')
        directory.mkdir(exist_ok=True, mode=0o700)
        if not private_path(directory):
            raise AgentUnavailable('headless_relink_directory_untrusted')
        request_id = str(uuid.uuid4())
        write_new(directory/(request_id+'.claim.json'), dict(schema_version=2,
            request_id=request_id, target=backend.target.to_dict(), candidate=str(candidate),
            no_model_call=True, native_permissions_changed=False))
        with (directory/(request_id+'.before.json')).open('xb') as stream:
            stream.write(previous)
            stream.flush()
            os.fsync(stream.fileno())
        native.preflight()
        backend._check_paths()
        if (backend.binding_path.read_bytes() != previous or busy(backend.target.thread_id)
                or backend._current_child_busy()
                or vendor_session(backend.target.thread_id, native.cwd) != before_vendor):
            raise AgentUnavailable('headless_relink_state_changed')
        updated = dict(backend.binding, executable=str(candidate),
                       native_relink=dict(schema_version=2, request_id=request_id))
        InstructionStore._atomic_json(backend.binding_path, updated)
        result = dict(status='native_path_relinked', target=backend.target.to_dict(),
            executable=str(candidate), request_id=request_id, model_calls=0,
            same_UUID_generation_policy_grant_and_queue=True)
        write_new(directory/(request_id+'.receipt.json'), dict(schema_version=2, **result))
        return result
