"""Explicit existing official-CLI enrollment; never creates a model turn."""
import os
from pathlib import Path
import time
import uuid

from .agent_dispatch import AgentUnavailable
from .agent_runtime import MARKER
from .agy_catalog import directory_identity,exact_uuid,reserve_session,vendor_session
from .agy_headless import KIND,owner_identity,write_new
from .agy_native import MODEL,process_identity,sha
from .agy_presence import busy,presence_path
from .agy_queue import HeadlessQueue,encoded
from .antigravity_hook import safe_path
from .antigravity_windows import private_path


def interactive_owner(session,native,expected):
    """Exact native resource holder, not a process-name/UUID substring guess."""
    if not busy(session):
        if expected is not None:
            try:
                if process_identity(expected['pid'])==expected:
                    raise AgentUnavailable('headless_existing_cli_exit_not_verified')
            except AgentUnavailable as error:
                if str(error)!='headless_process_unavailable':raise
        return None
    if os.name!='nt' or not isinstance(expected,dict):
        raise AgentUnavailable('headless_existing_interactive_owner_required')
    from .writer_process import windows_resource_identity
    from .observed_writer import _windows_same_user
    process=process_identity(expected['pid'])
    resource=windows_resource_identity(presence_path(session))
    if (process!=expected or os.path.normcase(process['image'])!=os.path.normcase(str(native.executable))
            or resource!=(process['pid'],int(process['birth']))
            or not _windows_same_user(presence_path(session),*resource)):
        raise AgentUnavailable('headless_existing_interactive_owner_mismatch')
    return process


def enroll_existing(runtime,workspace,native,session,*,version,expected_native=None,grant=None):
    exact_uuid(session)
    runtime,workspace=safe_path(runtime),safe_path(workspace)
    if (not workspace.is_dir() or not private_path(workspace) or runtime==workspace
            or workspace in runtime.parents):
        raise AgentUnavailable('headless_explicit_private_workspace_required')
    if native.configuration_version!=2:
        raise AgentUnavailable('headless_existing_enrollment_requires_v2_configuration')
    native.preflight()
    # An identical explicit retry is a local read. Never bootstrap, change the
    # generation/grant, or overwrite incomplete/foreign enrollment state.
    if (runtime/KIND/'binding.json').exists():
        from .agy_headless import HeadlessBackend
        backend=HeadlessBackend(runtime);backend._check_paths();binding=backend.binding
        if (binding.get('enrollment')!='existing-exact-cli' or binding['conversation_id']!=session
                or binding['workspace']!=str(workspace) or binding['inline_cwd']!=str(native.cwd)
                or binding['executable']!=str(native.executable)
                or binding['executable_sha256']!=native.executable_sha256
                or binding['configuration_sha256']!=native.configuration_sha256
                or binding['policy_sha256']!=sha(encoded(native.session_policy()).encode())
                or binding.get('workspace_grant')!=grant):
            raise AgentUnavailable('headless_existing_enrollment_binding_changed')
        vendor_session(session,native.cwd)
        reserve_session(binding)
        return binding
    vendor=vendor_session(session,native.cwd)
    process=interactive_owner(session,native,expected_native)
    if process is None and not vendor['idle']:
        raise AgentUnavailable('headless_existing_vendor_not_idle')
    runtime.mkdir(mode=0o700,parents=False,exist_ok=True)
    if not private_path(runtime) or next(runtime.iterdir(),None) is not None:
        raise AgentUnavailable('headless_new_private_runtime_required')
    generation=str(uuid.uuid4())
    target=dict(workspace_id=KIND+':'+sha((str(workspace)+'\0'+generation).encode())[:24],
        thread_id=session,execution_locality='process_local',agent_kind=KIND,owner_generation=generation,
        remote_authority=None,remote_repo_path=None,remote_storage_key=None)
    from .relay import RelayTarget
    target=RelayTarget.from_dict(target)
    binding=dict(schema_version=2,agent_kind=KIND,generation=generation,owner=owner_identity(),
        workspace=str(workspace),workspace_identity=directory_identity(workspace),
        native_workspace_identity=directory_identity(native.cwd),inline_cwd=str(native.cwd),
        runtime=str(runtime),target=target.to_dict(),conversation_id=session,created_at=time.time(),
        executable=str(native.executable),executable_sha256=native.executable_sha256,
        cli_version=version,model=MODEL,configuration_snapshot_version=2,
        configuration_sha256=native.configuration_sha256,
        policy_sha256=sha(encoded(native.session_policy()).encode()),
        enrollment='existing-exact-cli',enrollment_request_id=str(uuid.uuid4()),
        enrollment_native_process=process,enrollment_vendor_cursor=vendor,
        original_gui_attach=False)
    if grant is not None:
        from .agy_workspace import TIER,validate_grant
        validate_grant(grant,workspace)
        if native.cwd!=workspace:
            raise AgentUnavailable('headless_coding_workspace_cwd_mismatch')
        binding.update(tool_tier=TIER,workspace_grant=grant)
    # Reservation precedes any worker/listener; no vendor invocation exists in
    # this operation, including the initial and crash-left failure paths.
    reserve_session(binding)
    directory=runtime/KIND;directory.mkdir(mode=0o700)
    write_new(directory/'enrollment.claim.json',binding)
    write_new(directory/'binding.json',binding)
    HeadlessQueue(directory/'queue.sqlite3',target).initialize()
    write_new(runtime/MARKER,dict(schema_version=1,agent_kind=KIND,target=target.to_dict()))
    return binding
