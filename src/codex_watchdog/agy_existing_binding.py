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
from .agy_native import advisory_customization_snapshot as customization_snapshot, executable_hash, sha
from .agy_presence import busy
from .agy_queue import HeadlessQueue, encoded
from .agy_session_selection import validate_selection
from .antigravity_hook import read_json, safe_path
from .antigravity_windows import private_path
from .relay import RelayTarget
from .storage import FileLock, InstructionStore


def verify_first_binding(control, value):
    """Indexed exact-target authority check; never inspect native history."""
    from .agy_existing_native import _read_pinned_bytes, _read_pinned_json
    error = 'headless_existing_native_first_binding_not_complete'
    try:
        descriptor = value['initial_binding']
        if (set(descriptor) != {'schema_version', 'request_id'}
                or type(descriptor['schema_version']) is not int or descriptor['schema_version'] != 1
                or 'migration' in value):
            raise AgentUnavailable(error)
        req = exact_uuid(descriptor['request_id']); cid = exact_uuid(value['qualified_conversation_id'])
        directory = safe_path(control / 'first-bindings' / req)
        intent = read_json(directory / 'intent.json', 32768)
        _, receipt = _read_pinned_json(directory / 'receipt.json', intent['receipt_sha256'], err=error)
        if (intent.get('state') != 'completed' or receipt.get('status') != 'existing_native_bound_paused'
                or any(type(r.get('schema_version')) is not int or r['schema_version'] != 1
                       or r.get('request_id') != req or r.get('conversation_id') != cid for r in (intent, receipt))):
            raise AgentUnavailable(error)
        runtime = safe_path(control / 'targets' / cid); post = receipt['postimage_sha256']
        if (intent.get('postimage_sha256') != post or intent.get('target') != receipt.get('target')
                or intent.get('registry_path') != receipt.get('registry_path')
                or any(r.get('runtime') != str(runtime) for r in (intent, receipt))):
            raise AgentUnavailable(error)
        for label, path in (('consent', control / 'consent.json'), ('marker', control / 'agent-runtime.json'),
                            ('claim', control / 'first-binding.claim.json')):
            _read_pinned_bytes(path, post[label], err=error)
        _, binding = _read_pinned_json(runtime / KIND / 'binding.json', post['binding'], err=error)
        if (binding.get('target') != receipt['target'] or binding.get('initial_binding') != descriptor
                or binding.get('native_policy') != value['native_policy']
                or receipt.get('qualification_sha256') != value['native_policy']['qualification_sha256']
                or receipt.get('application_sha256') != value['native_policy']['application_sha256']):
            raise AgentUnavailable(error)
        key = sha(json.dumps(receipt['target'], sort_keys=True).encode())
        with readonly_database(Path(receipt['registry_path'])) as db:
            if db.execute("SELECT value FROM metadata WHERE key='schema_version'").fetchone() != ('1',):
                raise AgentUnavailable(error)
            row = db.execute('SELECT CASE WHEN length(value)<=32768 THEN value END FROM targets WHERE key=?', (key,)).fetchone()
        expected = dict(runtime=str(runtime), target=receipt['target'], owner=value['owner'],
                        workspace=value['root'], binding_sha256=post['binding'])
        if row is None or not isinstance(row[0], str) or json.loads(row[0]) != expected:
            raise AgentUnavailable(error)
        with readonly_database(control / 'sessions.sqlite3') as db:
            row = db.execute('SELECT state,payload FROM sessions WHERE cid=?', (cid,)).fetchone()
        if (row is None or row[0] not in ('ready', 'active') or not isinstance(row[1], str)
                or len(row[1].encode()) > 32768 or json.loads(row[1]).get('runtime') != str(runtime)
                or json.loads(row[1]).get('target') != receipt['target']):
            raise AgentUnavailable(error)
        return receipt
    except (OSError, ValueError, KeyError, TypeError, AgentUnavailable):
        raise AgentUnavailable(error) from None


def bind_existing_native(control, workspace, *, conversation, model, effort, executable,
                         qualification_file, qualification_sha256, application_file,
                         application_sha256, channel, authorization_reference, request_id,
                         cli_version='unknown', vendor_database=None, registry=None,
                         provider_api=None, clock=time.time, _fail_after_stage=None):
    """Bind one original, previously unregistered native peer and remain paused.

    Host qualification uses the existing data-only profile2/3 contract. Its
    predecessor is a real native pre-enrollment snapshot, not a fictitious old
    WatchDog binding. Application/source/policy pins are rechecked on every use.
    """
    from . import agy_catalog
    from .agy_automanage import save
    from .agy_developer_policy import advisory_context_snapshot as context_snapshot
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
    identity = dict(conversation_id=cid, workspace=str(workspace), executable=str(executable),
        model=model, effort=effort, qualification_sha256=qualification_sha256,
        application_sha256=application_sha256, channel=channel,
        qualification_path=str(safe_path(qualification_file)), application_path=str(safe_path(application_file)),
        registry_path=str(registry_path), cli_version=cli_version,
        authorization_reference=authorization_reference, request_id=req)
    fingerprint = sha(encoded(identity).encode())
    claim_path = control / 'first-binding.claim.json'
    with FileLock(control / 'control.lock'):
        if claim_path.exists():
            old = read_json(claim_path, 32768)
            if old.get('fingerprint') != fingerprint:
                raise AgentUnavailable('headless_existing_native_first_binding_identity_changed')
            value = consent(control, enabled=False)
            receipt = verify_first_binding(control, value)
            return dict(status='existing_native_already_bound', request_id=req, runtime=receipt['runtime'],
                target=receipt['target'], model=receipt['model'], effort=receipt['effort'],
                initial_receipt=receipt, no_new_native_call=True, automatic_retry=False)
        if any(path.name != 'control.lock' for path in control.iterdir()):
            raise AgentUnavailable('headless_existing_native_first_binding_requires_new_control')
        exe_sha, cfg_sha = executable_hash(executable), customization_snapshot(version=3)
        context_sha = context_snapshot(workspace)
        policy = load_completed_application(qualification_file=qualification_file,
            qualification_sha256=qualification_sha256, application_file=application_file,
            application_sha256=application_sha256, conversation_id=cid, workspace=workspace,
            executable=executable, executable_sha256=exe_sha, configuration_sha256=cfg_sha,
            workspace_context_sha256=context_sha)
        if (policy['model'] != model or policy['effort'] != effort
                or policy['schema_version'] not in (2, 3) or not policy['capabilities']['git_wake']):
            raise AgentUnavailable('headless_first_binding_requires_selected_qualified_git_peer')
        native = ExistingNativeQualified(executable, exe_sha, cfg_sha, workspace,
            expected_workspace_identity=directory_identity(workspace), expected_context_sha256=context_sha,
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
            owner=owner_identity(), root=ws_id, workspace_context_sha256=context_sha,
            instruction_reference=authorization_reference, provider=provider, created_at=now,
            executable=str(executable), executable_sha256=exe_sha, configuration_snapshot_version=3,
            configuration_sha256=cfg_sha, policy_sha256=policy['policy_sha256'], cli_version=cli_version,
            initial_watermark=watermark(vdb), qualified_conversation_id=cid, native_policy=policy,
            initial_binding=descriptor)
        consent_bytes = (encoded(value)+'\n').encode()
        binding = dict(schema_version=4, agent_kind=KIND, generation=generation, owner=value['owner'],
            workspace=str(workspace), workspace_identity=ws_id, native_workspace_identity=ws_id,
            workspace_context_sha256=context_sha, inline_cwd=str(workspace), runtime=str(runtime),
            target=target.to_dict(), conversation_id=cid, created_at=now, executable=str(executable),
            executable_sha256=exe_sha, cli_version=cli_version, model=model, effort=effort,
            text_only_consented=False, tool_tier=None, configuration_snapshot_version=3,
            configuration_sha256=cfg_sha, policy_sha256=policy['policy_sha256'], native_policy=policy,
            workspace_auto_acceptance=dict(control=str(control), consent_sha256=sha(consent_bytes)),
            enrollment='existing-qualified-native', enrollment_request_id=req,
            enrollment_native_process=None, enrollment_vendor_cursor=vendor_session(cid, workspace, database=vdb),
            original_gui_attach=False, initial_binding=descriptor)
        if busy(cid) or not binding['enrollment_vendor_cursor']['idle']:
            raise AgentUnavailable('headless_existing_native_writer_not_idle')
        write_new(claim_path, dict(schema_version=1, fingerprint=fingerprint, request_id=req,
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
            write_new(control / 'enabled.json', dict(schema_version=1, enabled=False, consent_sha256=sha(consent_bytes)))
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
            post = dict(consent=sha((control/'consent.json').read_bytes()), marker=sha((control/'agent-runtime.json').read_bytes()),
                        claim=sha(claim_path.read_bytes()),
                        binding=sha(backend.binding_path.read_bytes()))
            receipt = dict(schema_version=1, status='existing_native_bound_paused', request_id=req,
                conversation_id=cid, runtime=str(runtime), target=target.to_dict(), registry_path=intent['registry_path'],
                model=model, effort=effort, policy_sha256=policy['policy_sha256'], postimage_sha256=post,
                qualification_sha256=qualification_sha256, application_sha256=application_sha256,
                native_call_sent=False, queue_empty=True, route_state='ready_for_canonical_observer',
                notification_sent=False, JOIN_FULL_GIT_WAKE_PASS=False, at=now, automatic_retry=False)
            write_new(directory / 'receipt.json', receipt)
            InstructionStore._atomic_json(directory / 'intent.json', dict(intent, state='completed', postimage_sha256=post,
                receipt_sha256=sha((directory/'receipt.json').read_bytes())))
            verify_first_binding(control, value)
            return receipt
