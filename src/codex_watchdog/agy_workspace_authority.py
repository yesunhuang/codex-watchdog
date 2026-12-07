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


def _validate_digest(value, err):
    if (not isinstance(value, str) or len(value) != 64
            or any(ch not in '0123456789abcdef' for ch in value)):
        raise AgentUnavailable(err)
    return value


def _validate_reference(reference):
    if (not isinstance(reference, str) or not reference.strip()
            or not 0 < len(reference) <= 1024
            or any(ord(ch) < 32 or ord(ch) == 127 for ch in reference)):
        raise AgentUnavailable('headless_workspace_reference_required')
    return reference


def consent(control,*,enabled=True):
    control=safe_path(control)
    if not private_path(control):raise AgentUnavailable('headless_workspace_authority_untrusted')
    value=read_json(control/'consent.json',32768)
    schema=value.get('schema_version')
    if schema==1:
        if (value.get('owner')!=owner_identity()
                or value.get('model')!=MODEL or value.get('root')!=directory_identity(Path(value['root']['path']))
                or value.get('grant',{}).get('instruction_reference')!=value.get('instruction_reference')):
            raise AgentUnavailable('headless_workspace_authority_changed')
    elif schema==2:
        from .agy_developer_policy import context_snapshot as workspace_context_snapshot
        from .agy_external_output import POLICY_SHA256
        root=value.get('root')
        provider=value.get('provider')
        if (value.get('mode')!='text-only' or value.get('tool_tier') is not None
                or value.get('owner')!=owner_identity()
                or value.get('policy_sha256')!=POLICY_SHA256
                or value.get('configuration_snapshot_version')!=3
                or not isinstance(root,dict) or not isinstance(root.get('path'),str)
                or root!=directory_identity(Path(root['path']))
                or not isinstance(provider,dict) or not provider.get('human_ids')):
            raise AgentUnavailable('headless_workspace_authority_changed')
        _validate_reference(value.get('instruction_reference'))
        _validate_digest(value.get('executable_sha256'),'headless_workspace_authority_changed')
        _validate_digest(value.get('configuration_sha256'),'headless_workspace_authority_changed')
        expected_context=_validate_digest(value.get('workspace_context_sha256'),'headless_workspace_authority_changed')
        if workspace_context_snapshot(Path(root['path']))!=expected_context:
            raise AgentUnavailable('headless_workspace_authority_changed')
    elif schema==3:
        from .agy_developer_policy import context_snapshot as workspace_context_snapshot
        from .agy_existing_native import verify_native_policy_pins
        from .agy_catalog import exact_uuid
        root=value.get('root')
        provider=value.get('provider')
        native_policy=value.get('native_policy')
        if (value.get('mode')!='existing-native' or value.get('tool_tier') is not None
                or value.get('owner')!=owner_identity()
                or value.get('configuration_snapshot_version')!=3
                or not isinstance(root,dict) or not isinstance(root.get('path'),str)
                or root!=directory_identity(Path(root['path']))
                or not isinstance(provider,dict) or not provider.get('human_ids')
                or not isinstance(value.get('executable'),str) or not value['executable']
                or not isinstance(native_policy,dict)):
            raise AgentUnavailable('headless_workspace_authority_changed')
        cid=exact_uuid(value.get('qualified_conversation_id'))
        _validate_reference(value.get('instruction_reference'))
        exe_sha=_validate_digest(value.get('executable_sha256'),'headless_workspace_authority_changed')
        cfg_sha=_validate_digest(value.get('configuration_sha256'),'headless_workspace_authority_changed')
        expected_context=_validate_digest(value.get('workspace_context_sha256'),'headless_workspace_authority_changed')
        if workspace_context_snapshot(Path(root['path']))!=expected_context:
            raise AgentUnavailable('headless_workspace_authority_changed')
        if value.get('policy_sha256')!=native_policy.get('policy_sha256'):
            raise AgentUnavailable('headless_workspace_authority_changed')
        verify_native_policy_pins(
            native_policy,
            conversation_id=cid,
            workspace=Path(root['path']),
            executable=Path(value['executable']),
            executable_sha256=exe_sha,
            configuration_sha256=cfg_sha,
            workspace_context_sha256=expected_context,
        )
    else:
        raise AgentUnavailable('headless_workspace_authority_changed')
    marker=control/'agent-runtime.json'
    expected_marker=dict(schema_version=1,agent_kind='agy-workspace',consent_id=value['consent_id'])
    if schema in (2,3) and not marker.exists():
        raise AgentUnavailable('headless_workspace_control_runtime_owned_elsewhere')
    if marker.exists() and read_json(marker,4096)!=expected_marker:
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


def enable_text_only(
    control,
    workspace,
    *,
    channel,
    executable,
    expected_sha256,
    configuration_sha256,
    authorization_reference,
    cli_version='unknown',
    vendor_database=None,
    provider_api=None,
    migrate_from_external_runtime=None,
):
    """Explicit per-workspace opt-in for canonical text-only managed Gemini CLI sessions."""
    from .agy_developer_policy import context_snapshot as workspace_context_snapshot
    from .agy_discovery_index import watermark
    from .agy_external_output import POLICY_SHA256
    from .agy_local_route import provider_context
    from .agy_native import customization_snapshot, executable_hash

    control = safe_path(control)
    workspace = safe_path(workspace)
    executable = safe_path(executable)
    _validate_digest(expected_sha256, 'headless_workspace_executable_pin_invalid')
    _validate_digest(configuration_sha256, 'headless_workspace_config_pin_invalid')
    _validate_reference(authorization_reference)
    if not workspace.is_dir() or not private_path(workspace):
        raise AgentUnavailable('headless_explicit_private_workspace_required')
    if control == workspace or workspace in control.parents:
        raise AgentUnavailable('headless_workspace_separate_auto_runtime_required')
    if executable_hash(executable) != expected_sha256:
        raise AgentUnavailable('headless_executable_mismatch')
    if customization_snapshot(version=3) != configuration_sha256:
        raise AgentUnavailable('headless_configuration_changed')
    control.mkdir(mode=0o700, parents=False, exist_ok=True)
    if not private_path(control):
        raise AgentUnavailable('headless_workspace_new_private_auto_runtime_required')
    provider = provider_context(control, channel, api=provider_api, require_private=True)
    if not provider['human_ids']:
        raise AgentUnavailable('headless_workspace_authorized_human_required')
    ws_identity = directory_identity(workspace)
    context_sha256 = workspace_context_snapshot(workspace)

    if (control / 'consent.json').exists():
        previous = consent(control, enabled=False)
        if (
            previous.get('schema_version') != 2
            or previous.get('mode') != 'text-only'
            or previous.get('root') != ws_identity
            or previous.get('workspace_context_sha256') != context_sha256
            or previous.get('provider') != provider
            or previous.get('instruction_reference') != authorization_reference
            or previous.get('executable') != str(executable)
            or previous.get('executable_sha256') != expected_sha256
            or previous.get('configuration_sha256') != configuration_sha256
            or previous.get('policy_sha256') != POLICY_SHA256
        ):
            raise AgentUnavailable('headless_workspace_existing_consent_preserved')
        with FileLock(control / 'control.lock'):
            state = read_json(control / 'enabled.json', 4096)
            if state.get('consent_sha256') != sha((control / 'consent.json').read_bytes()):
                raise AgentUnavailable('headless_workspace_authority_changed')
            if state.get('enabled') is not True:
                InstructionStore._atomic_json(
                    control / 'enabled.json', dict(state, enabled=True, reenabled_at=time.time())
                )
        return dict(
            status='workspace_text_enabled_existing_consent',
            consent_id=previous['consent_id'],
            mode='text-only',
            history_preserved=True,
        )

    if next(control.iterdir(), None) is not None:
        raise AgentUnavailable('headless_workspace_new_private_auto_runtime_required')

    migration_meta = None
    if migrate_from_external_runtime is not None:
        legacy_runtime = safe_path(migrate_from_external_runtime)
        if legacy_runtime == control or not legacy_runtime.is_dir() or not private_path(legacy_runtime):
            raise AgentUnavailable('headless_workspace_migration_source_untrusted')
        legacy_consent_path = legacy_runtime / 'agy-external-output' / 'consent.json'
        legacy = read_json(legacy_consent_path, 32768)
        if (
            legacy.get('schema_version') != 1
            or legacy.get('agent_kind') != 'agy-external-output'
            or legacy.get('owner') != owner_identity()
            or legacy.get('workspace') != ws_identity
            or legacy.get('workspace_context_sha256') != context_sha256
            or legacy.get('executable_sha256') != expected_sha256
            or legacy.get('configuration_sha256') != configuration_sha256
            or legacy.get('policy_sha256') != POLICY_SHA256
            or legacy.get('provider') != provider
        ):
            raise AgentUnavailable('headless_workspace_migration_mismatch')
        legacy_sha = sha(legacy_consent_path.read_bytes())
        backup = dict(
            schema_version=1,
            source_agent_kind='agy-external-output',
            source_runtime=str(legacy_runtime),
            source_consent_sha256=legacy_sha,
            migrated_at=time.time(),
            legacy_consent=legacy,
            legacy_state_preserved=True,
        )
        write_new(control / 'consent.migrated-from-external-output.backup.json', backup)
        migration_meta = dict(
            source_agent_kind='agy-external-output',
            source_runtime=str(legacy_runtime),
            source_consent_sha256=legacy_sha,
            source_generation=legacy.get('generation'),
            legacy_state_preserved=True,
        )

    database = vendor_database or Path.home() / '.gemini/antigravity-cli/conversation_summaries.db'
    value = dict(
        schema_version=2,
        mode='text-only',
        tool_tier=None,
        consent_id=str(uuid.uuid4()),
        owner=owner_identity(),
        root=ws_identity,
        workspace_context_sha256=context_sha256,
        instruction_reference=authorization_reference,
        provider=provider,
        created_at=time.time(),
        executable=str(executable),
        executable_sha256=expected_sha256,
        configuration_snapshot_version=3,
        configuration_sha256=configuration_sha256,
        policy_sha256=POLICY_SHA256,
        cli_version=cli_version,
        initial_watermark=watermark(database),
    )
    if migration_meta is not None:
        value['migration'] = migration_meta
    write_new(control / 'consent.json', value)
    write_new(control / 'agent-runtime.json', dict(schema_version=1, agent_kind='agy-workspace', consent_id=value['consent_id']))
    write_new(control / 'enabled.json', dict(schema_version=1, enabled=True, consent_sha256=sha((control / 'consent.json').read_bytes())))
    return dict(
        status='workspace_text_enabled',
        workspace=ws_identity,
        provider=provider,
        mode='text-only',
        consent_id=value['consent_id'],
        migrated_from_external_output=migration_meta is not None,
        legacy_state_preserved=migration_meta is not None,
    )


def disable(control):
    control=safe_path(control)
    with FileLock(control/'control.lock'):
        try:
            consent(control,enabled=False)
        except AgentUnavailable:
            # Pausing is a reduction of authority. A changed startup context
            # must not trap a sealed existing-native control in enabled state
            # and make its normal qualified successor impossible to apply.
            # Verify original owner/root/catalog/transaction without granting
            # execution under the drifted context.
            from .agy_existing_native import verify_pause_authority
            verify_pause_authority(control)
        path=control/'enabled.json';before=read_json(path,4096)
        if before.get('enabled') is False:return dict(status='already_disabled')
        backup=control/'enabled.before-disable.json'
        if not backup.exists():write_new(backup,before)
        InstructionStore._atomic_json(path,dict(before,enabled=False,disabled_at=time.time()))
    return dict(status='workspace_auto_disabled',history_preserved=True,no_native_process_terminated=True)


def require(backend,*,enabled=True):
    from .agy_coding_grant import basis,accepted
    marker=backend.binding.get('workspace_auto_acceptance')
    if not isinstance(marker,dict):raise AgentUnavailable('headless_workspace_auto_acceptance_missing')
    control=safe_path(marker['control']);value=consent(control,enabled=enabled)
    if value.get('schema_version')==3:
        from .agy_existing_native import BINDING_SCHEMA_VERSION,verify_native_policy_pins,verify_control_binding
        if (value.get('mode')!='existing-native'
                or sha((control/'consent.json').read_bytes())!=marker.get('consent_sha256')
                or backend.binding.get('schema_version')!=BINDING_SCHEMA_VERSION
                or backend.binding.get('text_only_consented') is not False
                or backend.binding.get('tool_tier') is not None
                or backend.target.thread_id!=value.get('qualified_conversation_id')
                or backend.binding.get('native_policy')!=value.get('native_policy')
                or backend.binding.get('workspace_identity')!=value['root']
                or backend.binding.get('native_workspace_identity')!=value['root']
                or backend.binding.get('workspace_context_sha256')!=value['workspace_context_sha256']
                or backend.binding.get('owner')!=value['owner']
                or backend.binding.get('executable')!=value['executable']
                or backend.binding.get('executable_sha256')!=value['executable_sha256']
                or backend.binding.get('configuration_snapshot_version')!=3
                or backend.binding.get('configuration_sha256')!=value['configuration_sha256']
                or backend.binding.get('policy_sha256')!=value['policy_sha256']):
            raise AgentUnavailable('headless_workspace_auto_authority_changed')
        verify_native_policy_pins(
            value['native_policy'],
            conversation_id=value['qualified_conversation_id'],
            workspace=Path(value['root']['path']),
            executable=Path(value['executable']),
            executable_sha256=value['executable_sha256'],
            configuration_sha256=value['configuration_sha256'],
            workspace_context_sha256=value['workspace_context_sha256'],
        )
        if enabled:
            verify_control_binding(control, value)
        return dict(authority='explicit-workspace-existing-native-opt-in',mode='existing-native',
            consent_id=value['consent_id'],qualified_conversation_id=value['qualified_conversation_id'])
    if value.get('schema_version')==2:
        from .agy_external_output import POLICY_SHA256
        if (value.get('mode')!='text-only'
                or sha((control/'consent.json').read_bytes())!=marker.get('consent_sha256')
                or backend.binding.get('schema_version')!=3
                or backend.binding.get('text_only_consented') is not True
                or backend.binding.get('tool_tier') is not None
                or backend.binding.get('workspace_identity')!=value['root']
                or backend.binding.get('native_workspace_identity')!=value['root']
                or backend.binding.get('workspace_context_sha256')!=value['workspace_context_sha256']
                or backend.binding.get('owner')!=value['owner']
                or backend.binding.get('executable')!=value['executable']
                or backend.binding.get('executable_sha256')!=value['executable_sha256']
                or backend.binding.get('configuration_snapshot_version')!=3
                or backend.binding.get('configuration_sha256')!=value['configuration_sha256']
                or backend.binding.get('policy_sha256')!=POLICY_SHA256):
            raise AgentUnavailable('headless_workspace_auto_authority_changed')
        return dict(authority='explicit-workspace-text-only-opt-in',mode='text-only',
            consent_id=value['consent_id'],coding_tools=[])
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
