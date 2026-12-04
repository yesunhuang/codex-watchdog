"""Once-per-workspace consent, distinct from another session's execution grants.

The native tool capability is qualified once on this exact workspace/policy.
Each new session requires its own no-tool identity handshake and generation;
its receipt never claims to have repeated the qualifying session's code tests.
"""
import json
from pathlib import Path
import time
import uuid
from contextlib import nullcontext

from .agent_dispatch import AgentUnavailable
from .agy_catalog import directory_identity
from .agy_headless import HeadlessBackend,owner_identity,write_new
from .agy_native import sha,MODEL
from .agy_queue import encoded
from .antigravity_hook import read_json,safe_path
from .antigravity_windows import private_path
from .storage import FileLock,InstructionStore


def guard(backend):
    marker=backend.binding.get('workspace_auto_acceptance')
    return FileLock(safe_path(marker['control'])/'control.lock') if marker is not None else nullcontext()


def tool_identity(grant):
    # A fresh workspace authorization has a new instruction reference. It may
    # not silently expand any tool, path, native Git command or test-runner pin.
    return sha(encoded({key:value for key,value in grant.items() if key!='instruction_reference'}).encode())


def consent(control,*,enabled=True):
    control=safe_path(control)
    if not private_path(control):raise AgentUnavailable('headless_workspace_authority_untrusted')
    value=read_json(control/'consent.json',32768)
    if (value.get('schema_version')!=1 or value.get('owner')!=owner_identity()
            or value.get('model')!=MODEL or value.get('root')!=directory_identity(Path(value['root']['path']))
            or value.get('grant',{}).get('instruction_reference')!=value.get('instruction_reference')):
        raise AgentUnavailable('headless_workspace_authority_changed')
    marker=control/'agent-runtime.json'
    if marker.exists() and read_json(marker,4096)!=dict(schema_version=1,agent_kind='agy-workspace',consent_id=value['consent_id']):
        raise AgentUnavailable('headless_workspace_control_runtime_owned_elsewhere')
    if enabled:
        state=read_json(control/'enabled.json',4096)
        if (state.get('schema_version')!=1 or state.get('consent_sha256')!=sha((control/'consent.json').read_bytes())
                or state.get('enabled') is not True):
            raise AgentUnavailable('headless_workspace_auto_disabled')
    return value


def enable(control,qualification,grant,channel,reference):
    from .agy_coding_grant import accepted
    from .agy_workspace import validate_grant,policy
    from .agy_local_route import provider_context
    from .agy_discovery_index import watermark
    qualification._check_paths();qualification.native.preflight()
    proof=accepted(qualification)  # A manual native qualification, never recursive auto qualification.
    root=Path(qualification.binding['workspace'])
    validate_grant(grant,root)
    if (grant.get('policy_version') not in (2,3) or grant.get('instruction_reference')!=reference
            or reference==qualification.binding['workspace_grant'].get('instruction_reference')
            or tool_identity(grant)!=tool_identity(qualification.binding['workspace_grant'])
            or policy(grant)!=policy(qualification.binding['workspace_grant'])):
        raise AgentUnavailable('headless_workspace_new_consent_requires_same_qualified_tool_boundary')
    provider=provider_context(qualification.runtime,channel)
    if not provider['human_ids']:raise AgentUnavailable('headless_workspace_authorized_human_required')
    control=safe_path(control)
    if control==root or root in control.parents or control==qualification.runtime:
        raise AgentUnavailable('headless_workspace_separate_auto_runtime_required')
    control.mkdir(mode=0o700,parents=False,exist_ok=True)
    if not private_path(control):
        raise AgentUnavailable('headless_workspace_new_private_auto_runtime_required')
    if (control/'consent.json').exists():
        previous=consent(control,enabled=False)
        if (previous['root']!=directory_identity(root) or previous['grant']!=grant
                or previous['provider']!=provider or previous['instruction_reference']!=reference
                or previous['qualification']['binding_sha256']!=sha(qualification.binding_path.read_bytes())):
            raise AgentUnavailable('headless_workspace_existing_consent_preserved')
        with FileLock(control/'control.lock'):
            marker=control/'agent-runtime.json'
            # Compatible first-preview controls had no kind marker. An explicit
            # repeated enable adds only this missing discriminator, idempotently.
            if not marker.exists():write_new(marker,dict(schema_version=1,agent_kind='agy-workspace',consent_id=previous['consent_id']))
            state=read_json(control/'enabled.json',4096)
            if state.get('consent_sha256')!=sha((control/'consent.json').read_bytes()):
                raise AgentUnavailable('headless_workspace_authority_changed')
            if state.get('enabled') is not True:
                InstructionStore._atomic_json(control/'enabled.json',dict(state,enabled=True,reenabled_at=time.time()))
        return dict(status='workspace_auto_enabled_existing_consent',consent_id=previous['consent_id'],history_preserved=True)
    if next(control.iterdir(),None) is not None:
        raise AgentUnavailable('headless_workspace_new_private_auto_runtime_required')
    database=Path.home()/'.gemini/antigravity-cli/conversation_summaries.db'
    value=dict(schema_version=1,consent_id=str(uuid.uuid4()),owner=owner_identity(),root=directory_identity(root),
        model=MODEL,instruction_reference=reference,grant=grant,provider=provider,created_at=time.time(),
        executable=qualification.binding['executable'],executable_sha256=qualification.binding['executable_sha256'],
        configuration_sha256=qualification.binding['configuration_sha256'],cli_version=qualification.binding['cli_version'],
        qualification=dict(runtime=str(qualification.runtime),binding_sha256=sha(qualification.binding_path.read_bytes()),
            acceptance_sha256=qualification.binding['coding_acceptance_sha256'],
            qualified_conversation_id=qualification.target.thread_id,tool_identity=tool_identity(grant)),
        initial_watermark=watermark(database))
    write_new(control/'consent.json',value)
    write_new(control/'agent-runtime.json',dict(schema_version=1,agent_kind='agy-workspace',consent_id=value['consent_id']))
    write_new(control/'enabled.json',dict(schema_version=1,enabled=True,consent_sha256=sha((control/'consent.json').read_bytes())))
    return dict(status='workspace_auto_enabled',workspace=value['root'],provider=provider,model=MODEL,
        consent_id=value['consent_id'],qualification_session=qualification.target.thread_id,
        future_sessions_require_fresh_identity_handshake=True)


def disable(control):
    control=safe_path(control);consent(control,enabled=False)
    with FileLock(control/'control.lock'):
        path=control/'enabled.json';before=read_json(path,4096)
        if before.get('enabled') is False:return dict(status='already_disabled')
        backup=control/'enabled.before-disable.json'
        if not backup.exists():write_new(backup,before)
        InstructionStore._atomic_json(path,dict(before,enabled=False,disabled_at=time.time()))
    return dict(status='workspace_auto_disabled',history_preserved=True,no_native_process_terminated=True)


def require(backend):
    from .agy_coding_grant import basis,accepted
    marker=backend.binding.get('workspace_auto_acceptance')
    if not isinstance(marker,dict):raise AgentUnavailable('headless_workspace_auto_acceptance_missing')
    control=safe_path(marker['control']);value=consent(control)
    if (sha((control/'consent.json').read_bytes())!=marker.get('consent_sha256')
            or backend.binding['workspace_grant']!=value['grant'] or backend.binding['workspace_identity']!=value['root']
            or backend.binding['owner']!=value['owner'] or backend.binding['executable']!=value['executable']
            or backend.binding['executable_sha256']!=value['executable_sha256']
            or backend.binding['configuration_sha256']!=value['configuration_sha256']):
        raise AgentUnavailable('headless_workspace_auto_authority_changed')
    qualified=HeadlessBackend(Path(value['qualification']['runtime']));qualified._check_paths()
    if (sha(qualified.binding_path.read_bytes())!=value['qualification']['binding_sha256']
            or qualified.binding.get('coding_acceptance_sha256')!=value['qualification']['acceptance_sha256']
            or tool_identity(qualified.binding['workspace_grant'])!=value['qualification']['tool_identity']):
        raise AgentUnavailable('headless_workspace_native_qualification_changed')
    accepted(qualified)
    activation=read_json(backend.directory/'workspace-activation.json',32768)
    if (sha((backend.directory/'workspace-activation.json').read_bytes())!=marker.get('activation_sha256')
            or activation.get('schema_version')!=1 or activation.get('basis')!=basis(backend,value['grant'])
            or activation.get('consent_sha256')!=marker['consent_sha256']
            or activation.get('qualification')!=value['qualification']
            or activation.get('model')!=MODEL
            or activation.get('fresh_native_identity') is not True or activation.get('coding_tools')!=[]
            or activation.get('repeated_per_session_code_tests') is not False):
        raise AgentUnavailable('headless_workspace_auto_activation_changed')
    return dict(authority='explicit-workspace-opt-in',basis=activation['basis'],
        qualification_conversation=value['qualification']['qualified_conversation_id'],
        per_session_identity_proved=True,repeated_per_session_code_tests=False)
