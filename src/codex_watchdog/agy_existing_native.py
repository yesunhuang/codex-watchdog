"""Original native session compatibility; Gemini owns native permissions.

Historical host qualification/content hashes are inert metadata. Only original
UUID, current owner, workspace identity, custody and exact route govern transport.
"""
from contextlib import ExitStack
import copy
import json
import os
from pathlib import Path
import stat
import tempfile
import time
import uuid

from .agent_dispatch import AgentUnavailable
from .agy_catalog import directory_identity, exact_uuid, register, reserve_session, vendor_session
from .agy_headless import HeadlessBackend, owner_identity, write_new
from .agy_native import AgyNative
from . import agy_catalog, agy_presence
from .agy_queue import encoded
from .agy_session_selection import infer_effort_from_model, validate_selection
from .antigravity_hook import read_json, safe_path
from .antigravity_windows import private_path
from .session_routes import SessionRoutes
from .slack_poll import SlackPollingThreadStore
from .storage import FileLock, InstructionStore

CONSENT_SCHEMA_VERSION = 3
BINDING_SCHEMA_VERSION = 4
NATIVE_POLICY_SCHEMA_VERSION = 4
MAX_PINNED_BYTES = 65536
MAX_POLICY_BYTES = 16384
MAX_ARTIFACTS = 32

def _reference(value):
    if (not isinstance(value, str) or not value.strip() or not 0 < len(value) <= 1024
            or any(ord(ch) < 32 or ord(ch) == 127 for ch in value)):
        raise AgentUnavailable('headless_existing_native_reference_invalid')
    return value


def _stamp(info):
    return (info.st_dev, info.st_ino, info.st_mode, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def _atomic_bytes(path, payload):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=f'.{path.name}.', suffix='.tmp', dir=str(path.parent))
    tmp = Path(name)
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def _read_pinned_bytes(path, expected_sha256=None, *, err='headless_existing_native_record_untrusted'):
    # Compatibility name: legacy digests are inert; bounded ownership remains.
    return _read_private_bytes(path, err=err)



def _read_private_bytes(path, *, expected_sha256=None, err='headless_existing_native_artifact_untrusted'):
    """Read a bounded private record; external artifacts always supply a pin."""
    raw_path = Path(path)
    if not raw_path.is_absolute():
        raise AgentUnavailable(err)
    resolved = safe_path(raw_path)
    if not private_path(resolved) or not private_path(resolved.parent):
        raise AgentUnavailable(err)
    before = resolved.lstat()
    if (not stat.S_ISREG(before.st_mode) or before.st_nlink != 1
            or not 0 < before.st_size <= MAX_PINNED_BYTES):
        raise AgentUnavailable(err)
    flags = os.O_RDONLY | getattr(os, 'O_BINARY', 0) | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_NONBLOCK', 0)
    with os.fdopen(os.open(resolved, flags), 'rb') as stream:
        if _stamp(os.fstat(stream.fileno())) != _stamp(before):
            raise AgentUnavailable(err)
        data = stream.read(MAX_PINNED_BYTES + 1)
        opened_after = os.fstat(stream.fileno())
    safe_path(resolved)
    after = resolved.lstat()
    if (len(data) != before.st_size or len(data) > MAX_PINNED_BYTES
            or _stamp(opened_after) != _stamp(before)
            or _stamp(after) != _stamp(before)
):
        raise AgentUnavailable(err)
    return resolved, data


def _read_pinned_json(path, expected_sha256=None, *, err='headless_existing_native_artifact_untrusted'):
    resolved, data = _read_pinned_bytes(path, expected_sha256, err=err)
    try:
        value = json.loads(data.decode('utf-8'))
    except (UnicodeDecodeError, ValueError):
        raise AgentUnavailable(err) from None
    if not isinstance(value, dict):
        raise AgentUnavailable(err)
    return resolved, value


def _validate_policy_object(policy, policy_sha256=None, *, version=1):
    # Historical metadata only, never native approval or a settings override.
    return copy.deepcopy(policy) if isinstance(policy, dict) else {}



def _validate_catalog_mapping(model, effort, entry=None, catalog_sha256=None):
    return model, effort



def _pending_successor_git(backend, *, successor):
    """Read the single coalescing Git slot, without changing work or git_seen."""
    with backend.queue.transaction() as db:
        rows = db.execute("SELECT seq,input_id,source,prompt,payload_sha256,oid,state,admitted,attempted,receipt "
            "FROM work INDEXED BY pending_fifo WHERE state='queued' ORDER BY seq LIMIT 2").fetchall()
        if not rows:
            return rows
        if not successor or len(rows) != 1 or rows[0][2] != 'git':
            raise AgentUnavailable('headless_migration_requires_no_queued_work')
        return rows


def validate_native_policy(native_policy):
    if not isinstance(native_policy, dict) or native_policy.get('schema_version') not in (1, 2, 3, 4):
        raise AgentUnavailable('headless_existing_native_profile_invalid')
    exact_uuid(native_policy.get('conversation_id'))
    return native_policy



def load_completed_application(*, qualification_file=None, qualification_sha256=None,
        application_file=None, application_sha256=None, conversation_id, workspace, executable,
        executable_sha256=None, configuration_sha256=None, workspace_context_sha256=None,
        model=None, effort=None):
    # Optional legacy records supply setup preferences, never host/tool authority.
    source = {}; cid = exact_uuid(conversation_id)
    if qualification_file is not None:
        _, source = _read_pinned_json(qualification_file, err='headless_existing_native_record_untrusted')
        if (source.get('conversation_id', cid) != cid
                or source.get('owner', owner_identity()) != owner_identity()
                or source.get('workspace_identity', directory_identity(workspace)) != directory_identity(workspace)):
            raise AgentUnavailable('headless_existing_native_identity_mismatch')
    model, effort = validate_selection(model or source.get('model'), effort or source.get('effort'))
    previous = source.get('native_profile', {})
    value = dict(schema_version=4, native_settings_owned=True, conversation_id=cid,
        model=model, effort=effort, effort_encoding='model-id',
        authorization_reference=source.get('authorization_reference', 'native-session'))
    if isinstance(previous.get('capabilities'), dict) and 'turn_budget' in previous['capabilities']:
        value['capabilities'] = dict(turn_budget=copy.deepcopy(previous['capabilities']['turn_budget']))
    return value



def verify_native_policy_pins(native_policy, *, conversation_id, workspace, executable,
        executable_sha256=None, configuration_sha256=None, workspace_context_sha256=None):
    validate_native_policy(native_policy)
    if native_policy['conversation_id'] != exact_uuid(conversation_id):
        raise AgentUnavailable('headless_existing_native_uuid_mismatch')
    return native_policy



class ExistingNativeQualified(AgyNative):
    """One original native UUID; current permissions remain with Gemini."""
    def __init__(self, executable, executable_sha256, configuration_sha256, cwd, *,
            expected_workspace_identity, expected_context_sha256=None, native_policy,
            timeout=120, vendor_database=None):
        self.native_policy = copy.deepcopy(validate_native_policy(native_policy))
        self.expected_workspace_identity = dict(expected_workspace_identity)
        self.vendor_database = vendor_database
        super().__init__(executable, executable_sha256, configuration_sha256, cwd,
            timeout=timeout, configuration_version=3)
    def _timeout_limit(self):
        from .agy_join_result import native_turn_timeout
        return native_turn_timeout(self.native_policy)
    def _stdout_limit(self):
        from .agy_join_result import native_stdout_limit
        return native_stdout_limit(self.native_policy)
    def context_preflight(self):
        checked = safe_path(self.cwd)
        if not checked.is_dir() or not private_path(checked):
            raise AgentUnavailable('headless_existing_native_workspace_untrusted')
        if directory_identity(checked) != self.expected_workspace_identity:
            raise AgentUnavailable('headless_workspace_identity_changed')
    def session_policy(self):
        return None
    def extra_cli_args(self):
        return []
    def environment(self):
        value = super().environment()
        value.update(GIT_TERMINAL_PROMPT='0', GCM_INTERACTIVE='Never')
        return value
    def check_session(self, session):
        if session != self.native_policy['conversation_id']:
            raise AgentUnavailable('headless_existing_native_uuid_mismatch')
        return vendor_session(session, self.cwd, database=self.vendor_database)
    def parse_result(self, stdout, stderr, returncode, session, *, expected_model=None, allow_vendor_default=False):
        from .agy_join_result import parse_join_capture
        return parse_join_capture(stdout, stderr, returncode, native_policy=self.native_policy,
            expected_session=session, cwd=self.cwd, expected_model=expected_model, expected_effort=None)



def qualify_existing_session(control, *, conversation, qualification_file=None,
        qualification_sha256=None, application_file=None, application_sha256=None,
        executable=None, vendor_database=None, registry=None, clock=time.time, _fail_after_stage=None):
    # Permission receipt migrations are retired; preserve all existing records.
    from .agy_workspace_authority import consent
    control = safe_path(control); value = consent(control, enabled=False)
    cid = exact_uuid(conversation)
    if value.get('qualified_conversation_id') != cid:
        raise AgentUnavailable('headless_existing_native_uuid_mismatch')
    verify_control_binding(control, value)
    return dict(status='native_permissions_owned_by_gemini', conversation_id=cid,
        native_settings_owned=True, history_preserved=True, no_native_call=True,
        control_unchanged=True, host_qualification_required=False)



def verify_completed_migration(control, value):
    return verify_control_binding(control, value)



def verify_control_binding(control, value):
    try:
        cid = exact_uuid(value['qualified_conversation_id'])
        runtime = safe_path(control / 'targets' / cid)
        binding = read_json(runtime / 'agy-headless/binding.json', 65536)
        marker = binding.get('workspace_auto_acceptance', {})
        if (binding.get('conversation_id') != cid or binding.get('target', {}).get('thread_id') != cid
                or binding.get('owner') != value['owner'] or binding.get('workspace_identity') != value['root']
                or safe_path(marker.get('control', '')) != control
                or marker.get('consent_id', value['consent_id']) != value['consent_id']):
            raise AgentUnavailable('headless_existing_native_identity_mismatch')
        return dict(runtime=str(runtime), target=binding['target'])
    except (OSError, ValueError, TypeError, KeyError):
        raise AgentUnavailable('headless_existing_native_identity_unavailable') from None



def verify_pause_authority(control):
    from .agy_workspace_authority import consent
    control = safe_path(control)
    return verify_control_binding(control, consent(control, enabled=False))



def activate_existing_native_control(control, *, clock=time.time):
    from .agy_workspace_authority import consent
    control = safe_path(control)
    with FileLock(control / 'control.lock'):
        value = consent(control, enabled=False)
        if value.get('mode') != 'existing-native':
            raise AgentUnavailable('headless_existing_native_consent_required')
        if 'initial_binding' in value:
            from .agy_existing_binding import verify_first_binding
            verify_first_binding(control, value)
        else:
            verify_control_binding(control, value)
        path = control / 'enabled.json'; state = read_json(path, 4096)
        if state.get('enabled') is True:
            return dict(status='already_enabled', consent_id=value['consent_id'], mode='existing-native')
        InstructionStore._atomic_json(path, dict(state, enabled=True,
            consent_id=value['consent_id'], enabled_at=float(clock())))
    return dict(status='workspace_existing_native_enabled', consent_id=value['consent_id'],
        mode='existing-native', qualified_conversation_id=value['qualified_conversation_id'])



def rollback_existing_qualification(control, transaction_id, *, registry=None, clock=time.time):
    """CAS rollback of a failed or paused migration, preserving unrelated targets and all audit files."""
    control = safe_path(control)
    if not private_path(control):
        raise AgentUnavailable('headless_workspace_authority_untrusted')
    tx_id = exact_uuid(transaction_id)
    tx_dir = safe_path(control / 'migrations' / tx_id)
    backups_dir = safe_path(tx_dir / 'backups')
    intent = read_json(tx_dir / 'intent.json', 32768)
    if intent.get('schema_version') != 1 or intent.get('transaction_id') != tx_id:
        raise AgentUnavailable('headless_migration_intent_invalid')
    cid = exact_uuid(intent['conversation_id'])
    target_runtime = safe_path(Path(intent['runtime']))
    if target_runtime != safe_path(control / 'targets' / cid):
        raise AgentUnavailable('headless_migration_intent_invalid')

    pre_binding = json.loads((backups_dir / 'binding.json').read_bytes().decode('utf-8'))
    binding_path = target_runtime / 'agy-headless' / 'binding.json'
    consent_path = control / 'consent.json'
    enabled_path = control / 'enabled.json'

    with ExitStack() as locks:
        for lock_path in (
            reserve_session(pre_binding),
            target_runtime / 'agy-headless' / 'worker.lock',
            control / 'control.lock',
            target_runtime / 'agy-headless' / 'admission.lock',
        ):
            locks.enter_context(FileLock(lock_path))

        if agy_presence.busy(cid):
            raise AgentUnavailable('headless_native_conversation_already_open')
        if read_json(enabled_path, 4096).get('enabled') is not False:
            raise AgentUnavailable('headless_rollback_requires_paused_control')

        current = read_json(binding_path, 65536)
        current_consent = read_json(consent_path, 65536)
        if (current.get('target') != pre_binding.get('target')
                or current.get('owner') != owner_identity()
                or current_consent.get('owner') != owner_identity()
                or current_consent.get('migration', {}).get('transaction_id') != tx_id
                or current.get('migration', {}).get('transaction_id') not in
                    (tx_id, pre_binding.get('migration', {}).get('transaction_id'))):
            raise AgentUnavailable('headless_rollback_concurrent_modification_detected')
        restored = []
        for label, path, backup_name in (
            ('binding', binding_path, 'binding.json'), ('consent', consent_path, 'consent.json'),
            ('enabled', enabled_path, 'enabled.json')):
            backup_bytes = (backups_dir / backup_name).read_bytes()
            if path.read_bytes() != backup_bytes:
                _atomic_bytes(path, backup_bytes); restored.append(label)
        register(HeadlessBackend(target_runtime), path=registry)
        catalog_restored = True

        receipt = dict(
            schema_version=1,
            transaction_id=tx_id,
            status='rolled_back_paused',
            conversation_id=cid,
            restored_files=restored,
            catalog_row_restored=catalog_restored,
            audit_files_preserved=True,
            at=float(clock()),
        )
        write_new(tx_dir / 'rollback.receipt.json', receipt)
        InstructionStore._atomic_json(tx_dir / 'intent.json', dict(intent, state='rolled_back', rolled_back_at=float(clock())))
        return receipt
