"""First canonical binding of a host-qualified existing peer; no native call.

    Produces the existing schema3 control / schema4 HeadlessBackend directly.
    The control stays paused, with an empty FIFO and a normal ready-state route
    request. There is no strict-text surrogate, bootstrap turn or provider send.
"""
import json
from pathlib import Path
import time
import uuid

from .agent_dispatch import AgentUnavailable
from .agy_catalog import directory_identity, exact_uuid, readonly_database, register, reserve_session, vendor_session
from .agy_headless import HeadlessBackend, KIND, owner_identity, write_new
from .agy_native import sha
from .agy_presence import busy
from .agy_queue import HeadlessQueue, encoded
from .agy_session_selection import validate_selection
from .antigravity_hook import read_json, safe_path
from .antigravity_windows import private_path
from .relay import RelayTarget
from .storage import FileLock, InstructionStore


def verify_first_binding(control, value):
    """Verify original target/transaction identifiers; legacy content pins are inert."""
    error = 'headless_existing_native_first_binding_not_complete'
    try:
        req = exact_uuid(value['initial_binding']['request_id'])
        cid = exact_uuid(value['qualified_conversation_id'])
        directory = safe_path(control/'first-bindings'/req)
        intent = read_json(directory/'intent.json', 32768)
        receipt = read_json(directory/'receipt.json', 32768)
        runtime = safe_path(control/'targets'/cid)
        if (intent.get('state') != 'completed' or receipt.get('status') != 'existing_native_bound_paused'
                or any(r.get('request_id') != req or r.get('conversation_id') != cid
                    or r.get('runtime') != str(runtime) for r in (intent, receipt))
                or intent.get('target') != receipt.get('target')):
            raise AgentUnavailable(error)
        from .agy_existing_native import verify_control_binding
        verified = verify_control_binding(control, value)
        if verified['target'] != receipt['target']:
            raise AgentUnavailable(error)
        # Retained hash is the existing catalog target-address lookup key only.
        key = sha(json.dumps(receipt['target'], sort_keys=True).encode())
        with readonly_database(Path(receipt['registry_path'])) as db:
            row = db.execute('SELECT CASE WHEN length(value)<=32768 THEN value END FROM targets WHERE key=?', (key,)).fetchone()
        if row is None or not isinstance(row[0], str):
            raise AgentUnavailable(error)
        entry = json.loads(row[0])
        if any(entry.get(k) != v for k,v in dict(runtime=str(runtime), target=receipt['target'],
                owner=value['owner'], workspace=value['root']).items()):
            raise AgentUnavailable(error)
        return receipt
    except (OSError, ValueError, KeyError, TypeError, AgentUnavailable):
        raise AgentUnavailable(error) from None



def bind_existing_native(control, workspace, *, conversation, model, effort, executable,
                         qualification_file=None, qualification_sha256=None, application_file=None,
                         application_sha256=None, channel, authorization_reference, request_id,
                         cli_version='unknown', vendor_database=None, registry=None,
                         provider_api=None, clock=time.time, _fail_after_stage=None):
    """Bind one original, previously unregistered native peer and remain paused.

    Original native settings and approvals remain in Gemini. Historical optional
    qualification arguments are compatibility metadata, never an enrollment gate.
    """
    from . import agy_catalog
    from .agy_automanage import save
    from .agy_discovery_index import watermark
    from .agy_existing_native import ExistingNativeQualified, _reference, load_completed_application
    from .agy_local_route import provider_context
    from .agy_workspace_authority import consent, require

    control, workspace, executable = safe_path(control), safe_path(workspace), safe_path(executable)
    cid, req = exact_uuid(conversation), exact_uuid(request_id)
    model, effort = validate_selection(model, effort)
    _reference(authorization_reference)
    if (not isinstance(cli_version, str) or not 0 < len(cli_version) <= 128
            or any(ord(c) < 32 or ord(c) == 127 for c in cli_version)):
        raise AgentUnavailable('headless_existing_native_version_invalid')
    if (not workspace.is_dir() or not private_path(workspace) or control == workspace
            or workspace in control.parents):
        raise AgentUnavailable('headless_explicit_private_workspace_required')
    control.mkdir(mode=0o700, parents=False, exist_ok=True)
    if not private_path(control):
        raise AgentUnavailable('headless_workspace_authority_untrusted')
    registry_path = safe_path(registry or agy_catalog.registry_path())
    identity = dict(conversation_id=cid, workspace=str(workspace), channel=channel,
        owner=owner_identity(), registry_path=str(registry_path), request_id=req)
    claim_path = control / 'first-binding.claim.json'
    with FileLock(control / 'control.lock'):
        if claim_path.exists():
            old = read_json(claim_path, 32768)
            if old.get('identity', {}).get('conversation_id') != cid or old.get('request_id') != req:
                raise AgentUnavailable('headless_existing_native_first_binding_identity_changed')
            value = consent(control, enabled=False)
            if value["root"] != directory_identity(workspace) or value["provider"]["channel"] != channel:
                raise AgentUnavailable("headless_existing_native_first_binding_identity_changed")
            receipt = verify_first_binding(control, value)
            return dict(status='existing_native_already_bound', request_id=req, runtime=receipt['runtime'],
                target=receipt['target'], model=receipt['model'], effort=receipt['effort'],
                initial_receipt=receipt, no_new_native_call=True, automatic_retry=False)
        if any(path.name != 'control.lock' for path in control.iterdir()):
            raise AgentUnavailable('headless_existing_native_first_binding_requires_new_control')
        policy = load_completed_application(qualification_file=qualification_file,
            conversation_id=cid, workspace=workspace, executable=executable, model=model, effort=effort)
        native = ExistingNativeQualified(executable, None, None, workspace,
            expected_workspace_identity=directory_identity(workspace),
            native_policy=policy, timeout=300, vendor_database=vendor_database)
        native.preflight()
        vdb = vendor_database or Path.home() / '.gemini/antigravity-cli/conversation_summaries.db'
        if busy(cid) or not vendor_session(cid, workspace, database=vdb)['idle']:
            raise AgentUnavailable('headless_existing_native_writer_not_idle')
        provider = provider_context(control, channel, api=provider_api, require_private=True)
        if not provider['human_ids']:
            raise AgentUnavailable('headless_workspace_authorized_human_required')
        generation = str(uuid.uuid4()); ws_id = directory_identity(workspace)
        target = RelayTarget.from_dict(dict(workspace_id=KIND+':'+sha((str(workspace)+'\0'+generation).encode())[:24],
            thread_id=cid, execution_locality='process_local', agent_kind=KIND, owner_generation=generation,
            remote_authority=None, remote_repo_path=None, remote_storage_key=None))
        descriptor = dict(schema_version=1, request_id=req); now = float(clock())
        runtime = control / 'targets' / cid
        value = dict(schema_version=3, mode='existing-native', tool_tier=None, consent_id=str(uuid.uuid4()),
            owner=owner_identity(), root=ws_id,
            instruction_reference=authorization_reference, provider=provider, created_at=now,
            executable=str(executable),
            cli_version=cli_version,
            initial_watermark=watermark(vdb), qualified_conversation_id=cid, native_policy=policy,
            initial_binding=descriptor)
        binding = dict(schema_version=4, agent_kind=KIND, generation=generation, owner=value['owner'],
            workspace=str(workspace), workspace_identity=ws_id, native_workspace_identity=ws_id,
            inline_cwd=str(workspace), runtime=str(runtime),
            target=target.to_dict(), conversation_id=cid, created_at=now, executable=str(executable),
            cli_version=cli_version, model=model, effort=effort,
            text_only_consented=False, tool_tier=None, configuration_snapshot_version=3,
            native_policy=policy,
            workspace_auto_acceptance=dict(control=str(control), consent_id=value['consent_id']),
            enrollment='existing-qualified-native', enrollment_request_id=req,
            enrollment_native_process=None, enrollment_vendor_cursor=vendor_session(cid, workspace, database=vdb),
            original_gui_attach=False, initial_binding=descriptor)
        if busy(cid) or not binding['enrollment_vendor_cursor']['idle']:
            raise AgentUnavailable('headless_existing_native_writer_not_idle')
        write_new(claim_path, dict(schema_version=1, request_id=req,
            identity=identity, target=target.to_dict(), at=now, automatic_retry=False))
        with reserve_session(binding):
            directory = control / 'first-bindings' / req
            directory.mkdir(mode=0o700, parents=True, exist_ok=False)
            if not private_path(directory):
                raise AgentUnavailable('headless_existing_native_first_binding_path_untrusted')
            intent = dict(schema_version=1, state='in_progress', request_id=req, conversation_id=cid,
                runtime=str(runtime), target=target.to_dict(), registry_path=str(registry_path))
            write_new(directory / 'intent.json', intent)
            write_new(control / 'consent.json', value)
            write_new(control / 'agent-runtime.json', dict(schema_version=1, agent_kind='agy-workspace', consent_id=value['consent_id']))
            write_new(control / 'enabled.json', dict(schema_version=1, enabled=False, consent_id=value['consent_id']))
            if _fail_after_stage == 'consent':
                raise AgentUnavailable('headless_first_binding_interrupted_after_consent')
            native_directory = runtime / KIND; native_directory.mkdir(mode=0o700, parents=True, exist_ok=False)
            write_new(native_directory / 'enrollment.claim.json', binding)
            write_new(native_directory / 'binding.json', binding)
            HeadlessQueue(native_directory / 'queue.sqlite3', target).initialize()
            write_new(runtime / 'agent-runtime.json', dict(schema_version=1, agent_kind=KIND, target=target.to_dict()))
            backend = HeadlessBackend(runtime); backend.native.vendor_database = vdb
            backend._check_paths(); backend.native.preflight(); require(backend, enabled=False)
            if _fail_after_stage == 'binding':
                raise AgentUnavailable('headless_first_binding_interrupted_after_binding')
            register(backend, path=registry)
            save(control, cid, 'ready', dict(runtime=str(runtime), target=target.to_dict(), model=model,
                effort=effort, mode='existing-native', route_request_id=str(uuid.uuid4()), updated_at=now))
            receipt = dict(schema_version=1, status='existing_native_bound_paused', request_id=req,
                conversation_id=cid, runtime=str(runtime), target=target.to_dict(), registry_path=intent['registry_path'],
                model=model, effort=effort, native_settings_owned=True,
                native_call_sent=False, queue_empty=True, route_state='ready_for_canonical_observer',
                notification_sent=False, JOIN_FULL_GIT_WAKE_PASS=False, at=now, automatic_retry=False)
            write_new(directory / 'receipt.json', receipt)
            InstructionStore._atomic_json(directory / 'intent.json', dict(intent, state='completed'))
            verify_first_binding(control, value)
            return receipt
