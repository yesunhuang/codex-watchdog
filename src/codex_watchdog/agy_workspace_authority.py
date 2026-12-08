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
from .agy_native import MODEL
from .agy_queue import encoded
from .antigravity_hook import read_json,safe_path
from .antigravity_windows import private_path
from .storage import FileLock,InstructionStore


def guard(backend):
    marker=backend.binding.get('workspace_auto_acceptance')
    return FileLock(safe_path(marker['control'])/'control.lock') if marker is not None else nullcontext()


def tool_identity(grant):
    # Compatibility field only; WatchDog no longer attests a native tool policy.
    return None



def _validate_digest(value, err):
    return None



def _validate_reference(reference):
    if (not isinstance(reference, str) or not reference.strip()
            or not 0 < len(reference) <= 1024
            or any(ord(ch) < 32 or ord(ch) == 127 for ch in reference)):
        raise AgentUnavailable('headless_workspace_reference_required')
    return reference


def consent(control, *, enabled=True):
    control = safe_path(control)
    if not private_path(control):
        raise AgentUnavailable('headless_workspace_authority_untrusted')
    value = read_json(control / 'consent.json', 32768)
    schema = value.get('schema_version'); root = value.get('root')
    if (schema not in (1, 2, 3) or value.get('owner') != owner_identity()
            or not isinstance(root, dict) or not isinstance(root.get('path'), str)
            or root != directory_identity(Path(root['path']))):
        raise AgentUnavailable('headless_workspace_authority_changed')
    if schema in (2, 3):
        provider = value.get('provider')
        if not isinstance(provider, dict) or not provider.get('human_ids'):
            raise AgentUnavailable('headless_workspace_authority_changed')
        if schema == 3:
            from .agy_catalog import exact_uuid
            from .agy_existing_native import verify_native_policy_pins
            cid = exact_uuid(value.get('qualified_conversation_id'))
            profile = value.get('native_policy')
            if isinstance(profile, dict):
                verify_native_policy_pins(profile, conversation_id=cid,
                    workspace=Path(root['path']), executable=Path(value['executable']))
    marker = control / 'agent-runtime.json'
    expected = dict(schema_version=1, agent_kind='agy-workspace', consent_id=value['consent_id'])
    if schema in (2, 3) and not marker.exists():
        raise AgentUnavailable('headless_workspace_control_runtime_owned_elsewhere')
    if marker.exists() and read_json(marker, 4096) != expected:
        raise AgentUnavailable('headless_workspace_control_runtime_owned_elsewhere')
    if enabled:
        state = read_json(control / 'enabled.json', 4096)
        if (state.get('schema_version') != 1 or state.get('enabled') is not True
                or state.get('consent_id', value['consent_id']) != value['consent_id']):
            raise AgentUnavailable('headless_workspace_auto_disabled')
    return value



def enable(control, qualification, grant, channel, reference):
    from .agy_local_route import provider_context
    from .agy_discovery_index import watermark
    qualification._check_paths()
    root = Path(qualification.binding['workspace'])
    provider = provider_context(qualification.runtime, channel)
    if not provider['human_ids']:
        raise AgentUnavailable('headless_workspace_authorized_human_required')
    control = safe_path(control)
    if control == root or root in control.parents or control == qualification.runtime:
        raise AgentUnavailable('headless_workspace_separate_auto_runtime_required')
    control.mkdir(mode=0o700, parents=False, exist_ok=True)
    if not private_path(control):
        raise AgentUnavailable('headless_workspace_new_private_auto_runtime_required')
    if (control / 'consent.json').exists():
        old = consent(control, enabled=False)
        if old['root'] != directory_identity(root) or old['provider'] != provider:
            raise AgentUnavailable('headless_workspace_existing_consent_preserved')
        with FileLock(control / 'control.lock'):
            state = read_json(control / 'enabled.json', 4096)
            InstructionStore._atomic_json(control / 'enabled.json', dict(state, enabled=True, consent_id=old['consent_id']))
        return dict(status='workspace_auto_enabled_existing_consent', consent_id=old['consent_id'], history_preserved=True)
    if next(control.iterdir(), None) is not None:
        raise AgentUnavailable('headless_workspace_new_private_auto_runtime_required')
    value = dict(schema_version=1, consent_id=str(uuid.uuid4()), owner=owner_identity(),
        root=directory_identity(root), model=qualification.binding['model'],
        instruction_reference=_validate_reference(reference), grant=grant, provider=provider,
        created_at=time.time(), executable=qualification.binding['executable'],
        cli_version=qualification.binding['cli_version'],
        qualification=dict(runtime=str(qualification.runtime),
            qualified_conversation_id=qualification.target.thread_id),
        initial_watermark=watermark(Path.home()/'.gemini/antigravity-cli/conversation_summaries.db'))
    write_new(control/'consent.json', value)
    write_new(control/'agent-runtime.json', dict(schema_version=1, agent_kind='agy-workspace', consent_id=value['consent_id']))
    write_new(control/'enabled.json', dict(schema_version=1, enabled=True, consent_id=value['consent_id']))
    return dict(status='workspace_auto_enabled', workspace=value['root'], provider=provider,
        model=value['model'], consent_id=value['consent_id'], qualification_session=qualification.target.thread_id)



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
    from .agy_discovery_index import watermark
    from .agy_local_route import provider_context

    control = safe_path(control)
    workspace = safe_path(workspace)
    executable = safe_path(executable)
    _validate_reference(authorization_reference)
    if not workspace.is_dir() or not private_path(workspace):
        raise AgentUnavailable('headless_explicit_private_workspace_required')
    if control == workspace or workspace in control.parents:
        raise AgentUnavailable('headless_workspace_separate_auto_runtime_required')
    control.mkdir(mode=0o700, parents=False, exist_ok=True)
    if not private_path(control):
        raise AgentUnavailable('headless_workspace_new_private_auto_runtime_required')
    provider = provider_context(control, channel, api=provider_api, require_private=True)
    if not provider['human_ids']:
        raise AgentUnavailable('headless_workspace_authorized_human_required')
    ws_identity = directory_identity(workspace)

    if (control / 'consent.json').exists():
        previous = consent(control, enabled=False)
        if (
            previous.get('schema_version') != 2
            or previous.get('mode') != 'text-only'
            or previous.get('root') != ws_identity
            or previous.get('provider') != provider
            or previous.get('instruction_reference') != authorization_reference
            or previous.get('executable') != str(executable)
        ):
            raise AgentUnavailable('headless_workspace_existing_consent_preserved')
        with FileLock(control / 'control.lock'):
            state = read_json(control / 'enabled.json', 4096)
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
            or legacy.get('provider') != provider
        ):
            raise AgentUnavailable('headless_workspace_migration_mismatch')
        backup = dict(
            schema_version=1,
            source_agent_kind='agy-external-output',
            source_runtime=str(legacy_runtime),
            migrated_at=time.time(),
            legacy_consent=legacy,
            legacy_state_preserved=True,
        )
        write_new(control / 'consent.migrated-from-external-output.backup.json', backup)
        migration_meta = dict(
            source_agent_kind='agy-external-output',
            source_runtime=str(legacy_runtime),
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
        instruction_reference=authorization_reference,
        provider=provider,
        created_at=time.time(),
        executable=str(executable),
        cli_version=cli_version,
        initial_watermark=watermark(database),
    )
    if migration_meta is not None:
        value['migration'] = migration_meta
    write_new(control / 'consent.json', value)
    write_new(control / 'agent-runtime.json', dict(schema_version=1, agent_kind='agy-workspace', consent_id=value['consent_id']))
    write_new(control / 'enabled.json', dict(schema_version=1, enabled=True, consent_id=value['consent_id']))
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


def require(backend, *, enabled=True):
    marker = backend.binding.get('workspace_auto_acceptance')
    if not isinstance(marker, dict):
        raise AgentUnavailable('headless_workspace_auto_acceptance_missing')
    control = safe_path(marker['control']); value = consent(control, enabled=enabled)
    if (backend.binding.get('workspace_identity') != value['root']
            or backend.binding.get('native_workspace_identity', value['root']) != value['root']
            or backend.binding.get('owner') != value['owner']
            or marker.get('consent_id', value['consent_id']) != value['consent_id']):
        raise AgentUnavailable('headless_workspace_auto_authority_changed')
    if value.get('schema_version') == 3:
        from .agy_existing_native import verify_control_binding
        if backend.target.thread_id != value.get('qualified_conversation_id'):
            raise AgentUnavailable('headless_existing_native_uuid_mismatch')
        verified = verify_control_binding(control, value)
        if verified['target'] != backend.target.to_dict():
            raise AgentUnavailable('headless_workspace_auto_authority_changed')
    return dict(authority='explicit-workspace-opt-in', native_settings_owned=True,
        consent_id=value['consent_id'], mode=value.get('mode', 'coding'),
        qualified_conversation_id=value.get('qualified_conversation_id'))
