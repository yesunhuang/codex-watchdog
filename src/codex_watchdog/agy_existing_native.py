"""Closed data-only qualification and in-place migration for one existing native CLI profile.

Preserves an existing qualified session's literal policy, including an explicitly
reviewed per-session Join override,
through the single canonical WatchDog lifecycle (HeadlessBackend / HeadlessQueue /
SessionRoutes / EnvironmentNotifier) without importing host/broker code, injecting
native factories, or weakening default strict text-only consents.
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
from .agy_developer_policy import context_snapshot as workspace_context_snapshot
from .agy_headless import HeadlessBackend, owner_identity, write_new
from .agy_native import AgyNative, customization_snapshot, exact_attempt_model, executable_hash, parse_capture, sha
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
NATIVE_POLICY_SCHEMA_VERSION = 1
MAX_PINNED_BYTES = 65536
MAX_POLICY_BYTES = 16384
MAX_ARTIFACTS = 32

NATIVE_POLICY_KEYS = frozenset((
    'schema_version',
    'qualification_id',
    'qualification_path',
    'qualification_sha256',
    'application_path',
    'application_sha256',
    'predecessor_path',
    'predecessor_sha256',
    'artifacts',
    'model',
    'effort',
    'effort_encoding',
    'model_catalog_entry',
    'model_catalog_sha256',
    'expected_permission_mode',
    'sandbox',
    'policy',
    'policy_sha256',
    'conversation_id',
    'authorization_reference',
))

REQUIRED_HOST_CHECKS = (
    'exact_native_preflight',
    'signed_image',
    'native_FLOCK_free',
    'routine_policy_unchanged',
    'broker_guard_source_unchanged',
    'postimage_readback',
)

APPLICATION_ALLOWED_KEYS = frozenset((
    'schema_version',
    'qualification_id',
    'applied',
    'status',
    'owner',
    'conversation_id',
    'workspace_identity',
    'workspace_context_sha256',
    'executable',
    'executable_sha256',
    'configuration_sha256',
    'qualification_path',
    'qualification_sha256',
    'predecessor',
    'postimage_artifacts',
    'actual_checks',
    'model',
    'effort',
    'effort_encoding',
    'model_catalog_entry',
    'model_catalog_sha256',
    'authorization_reference',
    'applied_at',
    'native_attempts',
    'note',
))

QUALIFICATION_ALLOWED_KEYS = frozenset((
    'schema_version',
    'qualification_id',
    'status',
    'owner',
    'conversation_id',
    'workspace_identity',
    'workspace_context_sha256',
    'executable',
    'executable_sha256',
    'configuration_sha256',
    'predecessor',
    'model',
    'effort',
    'effort_encoding',
    'model_catalog_entry',
    'model_catalog_sha256',
    'native_profile',
    'authorization_reference',
    'prepared_at',
    'note',
))

NATIVE_PROFILE_ALLOWED_KEYS = frozenset((
    'schema_version',
    'expected_permission_mode',
    'sandbox',
    'effort_encoding',
    'policy',
    'policy_sha256',
    'capabilities',
))


def _digest(value, err='headless_existing_native_digest_invalid'):
    if (not isinstance(value, str) or len(value) != 64
            or any(ch not in '0123456789abcdef' for ch in value)):
        raise AgentUnavailable(err)
    return value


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


def _read_pinned_bytes(path, expected_sha256, *, err='headless_existing_native_artifact_untrusted'):
    """Bounded, owner-private, symlink/hardlink-safe stable file read with exact digest pin."""
    _digest(expected_sha256, err)
    return _read_private_bytes(path, expected_sha256=expected_sha256, err=err)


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
            or expected_sha256 is not None and sha(data) != expected_sha256):
        raise AgentUnavailable(err)
    return resolved, data


def _read_pinned_json(path, expected_sha256, *, err='headless_existing_native_artifact_untrusted'):
    resolved, data = _read_pinned_bytes(path, expected_sha256, err=err)
    try:
        value = json.loads(data.decode('utf-8'))
    except (UnicodeDecodeError, ValueError):
        raise AgentUnavailable(err) from None
    if not isinstance(value, dict):
        raise AgentUnavailable(err)
    return resolved, value


def _validate_policy_object(policy, policy_sha256, *, version=1):
    if (not isinstance(policy, dict) or set(policy) != {
            'agentMode', 'toolPermission', 'allowNonWorkspaceAccess',
            'useG1Credits', 'enableTerminalSandbox', 'permissions'}):
        raise AgentUnavailable('headless_existing_native_policy_invalid')
    try:
        raw = encoded(policy).encode('utf-8')
    except (TypeError, ValueError):
        raise AgentUnavailable('headless_existing_native_policy_invalid') from None
    if len(raw) > MAX_POLICY_BYTES or sha(raw) != _digest(policy_sha256, 'headless_existing_native_policy_invalid'):
        raise AgentUnavailable('headless_existing_native_policy_invalid')
    if (version not in (1, 2, 3) or policy.get('useG1Credits') is not False
            or (policy.get('enableTerminalSandbox') is not True if version != 3
                else type(policy.get('enableTerminalSandbox')) is not bool)
            or type(policy.get('allowNonWorkspaceAccess')) is not bool
            or (version == 1 and (policy.get('agentMode') != ''
                or policy.get('toolPermission') != 'request-review'
                or policy.get('allowNonWorkspaceAccess') is not False))
            or (version == 2 and (policy.get('agentMode') not in ('', 'auto', 'accept-edits')
                or policy.get('toolPermission') not in ('request-review', 'proceed-in-sandbox')))
            or (version == 3 and (policy.get('agentMode') not in ('', 'accept-edits')
                or policy.get('toolPermission') != 'always-proceed'))):
        raise AgentUnavailable('headless_existing_native_policy_invalid')
    permissions = policy.get('permissions')
    if not isinstance(permissions, dict) or set(permissions) != {'allow', 'ask', 'deny'}:
        raise AgentUnavailable('headless_existing_native_policy_invalid')
    for rules in permissions.values():
        if (not isinstance(rules, list) or len(rules) > 256
                or any(not isinstance(rule, str) or not 0 < len(rule) <= 4096
                    or any(ord(ch) < 32 or ord(ch) == 127 for ch in rule) for rule in rules)):
            raise AgentUnavailable('headless_existing_native_policy_invalid')
    return copy.deepcopy(policy)


def _validate_catalog_mapping(model, effort, entry, catalog_sha256):
    _digest(catalog_sha256, 'headless_existing_native_catalog_invalid')
    if (not isinstance(entry, str) or not 0 < len(entry) <= 256
            or any(ord(ch) < 32 and ch != '\t' or ord(ch) == 127 for ch in entry)):
        raise AgentUnavailable('headless_existing_native_catalog_invalid')
    if entry != model and not entry.startswith(model + '\t'):
        raise AgentUnavailable('headless_existing_native_catalog_invalid')
    if infer_effort_from_model(model) != effort:
        raise AgentUnavailable('headless_existing_native_effort_mapping_invalid')


def _pending_successor_git(backend, *, successor):
    """Read the single coalescing Git slot, without changing work or git_seen."""
    with backend.queue.transaction() as db:
        rows = db.execute("SELECT seq,input_id,source,prompt,payload_sha256,oid,state,admitted,attempted,receipt "
            "FROM work INDEXED BY pending_fifo WHERE state='queued' ORDER BY seq LIMIT 2").fetchall()
        if not rows:
            return rows
        prior = backend.binding.get('native_policy', {})
        if (not successor or prior.get('schema_version') not in (2, 3)
                or prior.get('capabilities', {}).get('git_wake') is not True):
            raise AgentUnavailable('headless_migration_requires_no_queued_work')
        if len(rows) != 1 or rows[0][2] != 'git':
            raise AgentUnavailable('headless_migration_requires_no_queued_work')
        seq, input_id, source, prompt, fingerprint, oid, state, admitted, attempted, receipt = rows[0]
        if (not isinstance(oid, str) or len(oid) not in (40, 64)
                or any(ch not in '0123456789abcdef' for ch in oid)
                or input_id != backend.queue.git_input_id(oid)
                or not isinstance(prompt, str) or not 0 < len(prompt.encode('utf8')) <= 32768
                or fingerprint != sha(encoded(dict(target=backend.target.to_dict(),
                    input_id=input_id, source=source, prompt=prompt, oid=oid)).encode())
                or attempted is not None or receipt is not None
                or db.execute('SELECT disposition FROM git_seen WHERE oid=?', (oid,)).fetchone() != ('queued',)):
            raise AgentUnavailable('headless_migration_pending_git_unverified')
        return rows


def validate_native_policy(native_policy):
    """Validate the closed data-only native_policy subdocument (no disk IO)."""
    if not isinstance(native_policy, dict):
        raise AgentUnavailable('headless_existing_native_policy_schema_invalid')
    version = native_policy.get('schema_version')
    expected_keys = NATIVE_POLICY_KEYS | ({'capabilities'} if version in (2, 3) else set())
    if set(native_policy) != expected_keys:
        raise AgentUnavailable('headless_existing_native_policy_schema_invalid')
    if (type(native_policy.get('schema_version')) is not int
            or version not in (1, 2, 3)):
        raise AgentUnavailable('headless_existing_native_policy_schema_invalid')
    exact_uuid(native_policy.get('qualification_id'))
    exact_uuid(native_policy.get('conversation_id'))
    model, effort = validate_selection(native_policy.get('model'), native_policy.get('effort'))
    exact_attempt_model(model)
    if (native_policy.get('effort_encoding') != 'model-id'
            or native_policy.get('expected_permission_mode') not in (
                ('request-review',) if version == 1 else ('always-proceed',) if version == 3
                else ('request-review', 'proceed-in-sandbox'))
            or (native_policy.get('sandbox') is not True if version != 3
                else type(native_policy.get('sandbox')) is not bool)):
        raise AgentUnavailable('headless_existing_native_policy_schema_invalid')
    _validate_catalog_mapping(
        model, effort, native_policy.get('model_catalog_entry'), native_policy.get('model_catalog_sha256')
    )
    _reference(native_policy.get('authorization_reference'))
    for path_key, sha_key in (
        ('qualification_path', 'qualification_sha256'),
        ('application_path', 'application_sha256'),
        ('predecessor_path', 'predecessor_sha256'),
    ):
        value = native_policy.get(path_key)
        if not isinstance(value, str) or not value or not Path(value).is_absolute():
            raise AgentUnavailable('headless_existing_native_policy_schema_invalid')
        _digest(native_policy.get(sha_key), 'headless_existing_native_policy_schema_invalid')
    artifacts = native_policy.get('artifacts')
    if not isinstance(artifacts, dict) or not 1 <= len(artifacts) <= MAX_ARTIFACTS:
        raise AgentUnavailable('headless_existing_native_policy_schema_invalid')
    for path_str, digest in artifacts.items():
        if not isinstance(path_str, str) or not path_str or not Path(path_str).is_absolute():
            raise AgentUnavailable('headless_existing_native_policy_schema_invalid')
        _digest(digest, 'headless_existing_native_policy_schema_invalid')
    _validate_policy_object(native_policy.get('policy'), native_policy.get('policy_sha256'), version=version)
    if version in (2, 3):
        from .agy_join_result import capabilities
        capabilities(native_policy.get('capabilities'))
        if native_policy['expected_permission_mode'] != native_policy['policy']['toolPermission']:
            raise AgentUnavailable('headless_existing_native_permission_mode_mismatch')
        if version == 3 and (native_policy['sandbox'] != native_policy['policy']['enableTerminalSandbox']
                or native_policy['capabilities']['git_wake'] is not True):
            raise AgentUnavailable('headless_existing_native_override_invalid')
    return native_policy


def load_completed_application(
    *,
    qualification_file,
    qualification_sha256,
    application_file,
    application_sha256,
    conversation_id,
    workspace,
    executable,
    executable_sha256,
    configuration_sha256,
    workspace_context_sha256,
):
    """Validate completed host qualification/application receipts and live-verify all pinned artifacts."""
    cid = exact_uuid(conversation_id)
    ws = safe_path(workspace)
    exe = safe_path(executable)
    ws_id = directory_identity(ws)
    current_owner = owner_identity()
    _digest(executable_sha256, 'headless_existing_native_digest_invalid')
    _digest(configuration_sha256, 'headless_existing_native_digest_invalid')
    _digest(workspace_context_sha256, 'headless_existing_native_digest_invalid')

    qual_path, qual = _read_pinned_json(
        qualification_file, qualification_sha256, err='headless_existing_native_qualification_untrusted'
    )
    app_path, app = _read_pinned_json(
        application_file, application_sha256, err='headless_existing_native_application_untrusted'
    )
    if not set(qual).issubset(QUALIFICATION_ALLOWED_KEYS) or not set(app).issubset(APPLICATION_ALLOWED_KEYS):
        raise AgentUnavailable('headless_existing_native_schema_unknown_keys')
    if (type(qual.get('schema_version')) is not int or qual['schema_version'] != 1
            or type(app.get('schema_version')) is not int or app['schema_version'] != 1
            or app.get('applied') is not True
            or app.get('status') != 'HOST_QUALIFIED'):
        raise AgentUnavailable('headless_existing_native_application_not_qualified')

    qual_id = exact_uuid(qual.get('qualification_id'))
    if app.get('qualification_id') != qual_id:
        raise AgentUnavailable('headless_existing_native_qualification_mismatch')
    app_qual_path = app.get('qualification_path')
    if (app.get('qualification_sha256') != qualification_sha256
            or not isinstance(app_qual_path, str) or not app_qual_path
            or not Path(app_qual_path).is_absolute()
            or safe_path(Path(app_qual_path)) != qual_path):
        raise AgentUnavailable('headless_existing_native_qualification_mismatch')

    profile_version = qual.get('native_profile', {}).get('schema_version') if isinstance(qual.get('native_profile'), dict) else None
    required_checks = REQUIRED_HOST_CHECKS
    if type(profile_version) is int and profile_version in (2, 3):
        required_checks = ('exact_native_preflight', 'signed_image', 'native_FLOCK_free',
                           'postimage_readback', 'native_policy_reviewed', 'startup_guard_reviewed')
        if profile_version == 3:
            required_checks += ('session_override_reviewed',)
    checks = app.get('actual_checks')
    if not isinstance(checks, dict) or any(checks.get(name) is not True for name in required_checks):
        raise AgentUnavailable('headless_existing_native_host_checks_incomplete')
    if 'canonical_migration' in checks and type(checks['canonical_migration']) is not bool:
        raise AgentUnavailable('headless_existing_native_host_checks_incomplete')

    if (qual.get('owner') != current_owner or app.get('owner') != current_owner
            or qual.get('conversation_id') != cid or app.get('conversation_id') != cid
            or qual.get('workspace_identity') != ws_id or app.get('workspace_identity') != ws_id
            or qual.get('workspace_context_sha256') != workspace_context_sha256
            or app.get('workspace_context_sha256') != workspace_context_sha256
            or qual.get('executable') != str(exe) or app.get('executable') != str(exe)
            or qual.get('executable_sha256') != executable_sha256
            or app.get('executable_sha256') != executable_sha256
            or qual.get('configuration_sha256') != configuration_sha256
            or app.get('configuration_sha256') != configuration_sha256):
        raise AgentUnavailable('headless_existing_native_identity_mismatch')

    predecessor_q = qual.get('predecessor')
    predecessor_a = app.get('predecessor')
    if (not isinstance(predecessor_q, dict) or predecessor_q != predecessor_a
            or set(predecessor_q) != {'path', 'sha256'}):
        raise AgentUnavailable('headless_existing_native_predecessor_mismatch')
    pred_path, _ = _read_pinned_bytes(
        predecessor_q['path'], predecessor_q['sha256'], err='headless_existing_native_predecessor_untrusted'
    )

    artifacts = app.get('postimage_artifacts')
    if not isinstance(artifacts, dict) or not 1 <= len(artifacts) <= MAX_ARTIFACTS:
        raise AgentUnavailable('headless_existing_native_artifacts_invalid')
    verified_artifacts = {}
    for artifact_path, artifact_sha in artifacts.items():
        if not isinstance(artifact_path, str) or not artifact_path:
            raise AgentUnavailable('headless_existing_native_artifacts_invalid')
        checked_path, _ = _read_pinned_bytes(
            artifact_path, artifact_sha, err='headless_existing_native_artifact_untrusted'
        )
        verified_artifacts[str(checked_path)] = artifact_sha

    model, effort = validate_selection(qual.get('model'), qual.get('effort'))
    exact_attempt_model(model)
    if (app.get('model') != model or app.get('effort') != effort
            or qual.get('effort_encoding') != 'model-id' or app.get('effort_encoding') != 'model-id'
            or qual.get('model_catalog_entry') != app.get('model_catalog_entry')
            or qual.get('model_catalog_sha256') != app.get('model_catalog_sha256')):
        raise AgentUnavailable('headless_existing_native_model_mismatch')
    _validate_catalog_mapping(model, effort, qual.get('model_catalog_entry'), qual.get('model_catalog_sha256'))

    auth_ref = _reference(qual.get('authorization_reference'))
    if app.get('authorization_reference') != auth_ref:
        raise AgentUnavailable('headless_existing_native_reference_invalid')

    profile = qual.get('native_profile')
    if (not isinstance(profile, dict) or not set(profile).issubset(NATIVE_PROFILE_ALLOWED_KEYS)
            or type(profile.get('schema_version')) is not int or profile['schema_version'] not in (1, 2, 3)
            or profile.get('expected_permission_mode') not in (
                ('request-review',) if profile.get('schema_version') == 1 else ('always-proceed',)
                if profile.get('schema_version') == 3 else ('request-review', 'proceed-in-sandbox'))
            or (profile.get('sandbox') is not True if profile.get('schema_version') != 3
                else type(profile.get('sandbox')) is not bool)
            or profile.get('effort_encoding') != 'model-id'):
        raise AgentUnavailable('headless_existing_native_profile_invalid')
    version = profile['schema_version']
    policy_obj = _validate_policy_object(profile.get('policy'), profile.get('policy_sha256'), version=version)
    if version == 1 and 'capabilities' in profile:
        raise AgentUnavailable('headless_existing_native_profile_invalid')

    native_policy = dict(
        schema_version=version,
        qualification_id=qual_id,
        qualification_path=str(qual_path),
        qualification_sha256=qualification_sha256,
        application_path=str(app_path),
        application_sha256=application_sha256,
        predecessor_path=str(pred_path),
        predecessor_sha256=predecessor_q['sha256'],
        artifacts=verified_artifacts,
        model=model,
        effort=effort,
        effort_encoding='model-id',
        model_catalog_entry=qual['model_catalog_entry'],
        model_catalog_sha256=qual['model_catalog_sha256'],
        expected_permission_mode=profile['expected_permission_mode'],
        sandbox=profile['sandbox'],
        policy=policy_obj,
        policy_sha256=profile['policy_sha256'],
        conversation_id=cid,
        authorization_reference=auth_ref,
    )
    if version in (2, 3):
        from .agy_join_result import capabilities
        native_policy['capabilities'] = capabilities(profile.get('capabilities'))
    return validate_native_policy(native_policy)


def verify_native_policy_pins(
    native_policy,
    *,
    conversation_id,
    workspace,
    executable,
    executable_sha256,
    configuration_sha256,
    workspace_context_sha256,
):
    """Live re-verification of qualification, application receipt, predecessor, and all host artifacts."""
    validate_native_policy(native_policy)
    reloaded = load_completed_application(
        qualification_file=native_policy['qualification_path'],
        qualification_sha256=native_policy['qualification_sha256'],
        application_file=native_policy['application_path'],
        application_sha256=native_policy['application_sha256'],
        conversation_id=conversation_id,
        workspace=workspace,
        executable=executable,
        executable_sha256=executable_sha256,
        configuration_sha256=configuration_sha256,
        workspace_context_sha256=workspace_context_sha256,
    )
    if reloaded != native_policy:
        raise AgentUnavailable('headless_existing_native_pin_changed')
    return reloaded


class ExistingNativeQualified(AgyNative):
    """Canonical AgyNative adapter for one explicitly qualified existing native profile."""

    def __init__(
        self,
        executable,
        executable_sha256,
        configuration_sha256,
        cwd,
        *,
        expected_workspace_identity,
        expected_context_sha256,
        native_policy,
        timeout=120,
        vendor_database=None,
    ):
        self.native_policy = copy.deepcopy(validate_native_policy(native_policy))
        super().__init__(
            executable,
            executable_sha256,
            configuration_sha256,
            cwd,
            timeout=timeout,
            configuration_version=3,
        )
        self.expected_workspace_identity = dict(expected_workspace_identity)
        self.expected_context_sha256 = expected_context_sha256
        self.vendor_database = vendor_database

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
        if workspace_context_snapshot(checked) != self.expected_context_sha256:
            raise AgentUnavailable('headless_workspace_context_changed')
        verify_native_policy_pins(
            self.native_policy,
            conversation_id=self.native_policy['conversation_id'],
            workspace=checked,
            executable=self.executable,
            executable_sha256=self.executable_sha256,
            configuration_sha256=self.configuration_sha256,
            workspace_context_sha256=self.expected_context_sha256,
        )

    def session_policy(self):
        return copy.deepcopy(self.native_policy['policy'])

    def extra_cli_args(self):
        # Session-only --settings carries the literal sandbox/mode policy. Never
        # force --sandbox on for an explicitly qualified sandbox-disabled v3.
        args = ['--sandbox'] if self.native_policy.get('sandbox') is True else []
        mode = self.native_policy['policy']['agentMode']
        if mode:
            args += ['--mode', mode]
        return args

    def environment(self):
        value = super().environment()
        if self.native_policy.get('schema_version') in (2, 3) and self.native_policy['capabilities']['git_wake']:
            # Existing authentication stays in place. A detached peer must report
            # missing access instead of opening a login/credential terminal.
            value.update(GIT_TERMINAL_PROMPT='0', GCM_INTERACTIVE='Never')
        return value

    def check_session(self, session):
        if session != self.native_policy['conversation_id']:
            raise AgentUnavailable('headless_existing_native_uuid_mismatch')
        return vendor_session(session, self.cwd, database=self.vendor_database)

    def parse_result(self, stdout, stderr, returncode, session, *, expected_model=None, allow_vendor_default=False):
        if allow_vendor_default or expected_model != self.native_policy['model']:
            raise AgentUnavailable('headless_existing_native_model_not_authorized')
        if self.native_policy.get('schema_version') in (2, 3):
            from .agy_join_result import parse_join_capture
            return parse_join_capture(stdout, stderr, returncode, native_policy=self.native_policy,
                expected_session=session, cwd=self.cwd, expected_model=expected_model,
                expected_effort=self.native_policy['effort'])
        return parse_capture(
            stdout,
            stderr,
            returncode,
            expected_session=session,
            cwd=self.cwd,
            expected_permission_mode=self.native_policy['expected_permission_mode'],
            expected_model=expected_model,
            allow_vendor_default=False,
            expected_effort=self.native_policy['effort'],
        )


def qualify_existing_session(
    control,
    *,
    conversation,
    qualification_file,
    qualification_sha256,
    application_file,
    application_sha256,
    executable=None,
    vendor_database=None,
    registry=None,
    clock=time.time,
    _fail_after_stage=None,
):
    """Migrate a paused schema2 control + one enrolled target in place to schema3/schema4 existing-native."""
    from .agy_workspace_authority import consent, require

    control = safe_path(control)
    if not private_path(control):
        raise AgentUnavailable('headless_workspace_authority_untrusted')
    cid = exact_uuid(conversation)
    # A host-qualified policy successor can intentionally change pinned startup
    # artifacts. Verify its old canonical transaction and exact binding lineage,
    # then validate the new completed host receipt; do not require obsolete host
    # postimages to masquerade as still current.
    raw_consent = read_json(control / 'consent.json', 32768)
    successor = raw_consent.get('schema_version') == 3 and raw_consent.get('mode') == 'existing-native'
    old_consent = raw_consent if successor else consent(control, enabled=False)
    if not successor and (old_consent.get('schema_version') != 2 or old_consent.get('mode') != 'text-only'):
        raise AgentUnavailable('headless_migration_requires_text_only_control')

    enabled_path = control / 'enabled.json'
    old_enabled = read_json(enabled_path, 4096)
    if old_enabled.get('enabled') is not False:
        raise AgentUnavailable('headless_migration_requires_paused_control')

    target_runtime = safe_path(control / 'targets' / cid)
    backend = HeadlessBackend(target_runtime)
    if (backend.binding.get('schema_version') != (4 if successor else 3)
            or backend.binding.get('text_only_consented') is not (False if successor else True)):
        raise AgentUnavailable('headless_migration_requires_strict_text_target')
    if backend.target.thread_id != cid:
        raise AgentUnavailable('headless_existing_native_uuid_mismatch')

    ws = safe_path(Path(old_consent['root']['path']))
    exe = safe_path(executable) if executable is not None else safe_path(Path(old_consent['executable']))
    vdb = vendor_database or Path.home() / '.gemini/antigravity-cli/conversation_summaries.db'

    if agy_presence.busy(cid):
        raise AgentUnavailable('headless_native_conversation_already_open')
    if not vendor_session(cid, ws, database=vdb)['idle']:
        raise AgentUnavailable('headless_existing_vendor_not_idle')

    with ExitStack() as locks:
        for lock_path in (
            reserve_session(backend.binding),
            backend.directory / 'worker.lock',
            control / 'control.lock',
            backend.directory / 'admission.lock',
        ):
            locks.enter_context(FileLock(lock_path))

        # Re-verify paused control, target integrity, idle writer, and no queued work under locks.
        if read_json(enabled_path, 4096).get('enabled') is not False:
            raise AgentUnavailable('headless_migration_requires_paused_control')
        backend._check_paths()
        if successor:
            if (read_json(control / 'consent.json', 32768) != old_consent
                    or old_consent.get('owner') != owner_identity()
                    or old_consent.get('root') != directory_identity(Path(backend.binding['workspace']))
                    or old_consent.get('qualified_conversation_id') != cid
                    or read_json(enabled_path, 4096).get('consent_sha256') != sha((control / 'consent.json').read_bytes())
                    or backend.binding['workspace_auto_acceptance'] != dict(
                        control=str(control), consent_sha256=sha((control / 'consent.json').read_bytes()))):
                raise AgentUnavailable('headless_policy_successor_source_changed')
            verify_control_binding(control, old_consent)
        if backend._current_child_busy() or agy_presence.busy(cid):
            raise AgentUnavailable('headless_native_conversation_already_open')
        # Historical attempted/uncertain/completed rows remain terminal and never gate migration;
        # only active queued work blocks in-place transition.
        pending_git = _pending_successor_git(backend, successor=successor)
        from .agy_catalog import readonly_database
        with readonly_database(control / 'sessions.sqlite3') as db:
            other = db.execute(
                "SELECT 1 FROM sessions INDEXED BY sessions_state "
                "WHERE state IN ('waiting','ready','active') AND cid != ? LIMIT 1", (cid,)
            ).fetchone()
        if other is not None:
            raise AgentUnavailable('headless_migration_control_has_other_active_targets')

        exe_sha = executable_hash(exe)
        cfg_sha = customization_snapshot(version=3)
        ctx_sha = workspace_context_snapshot(ws)
        native_policy = load_completed_application(
            qualification_file=qualification_file,
            qualification_sha256=qualification_sha256,
            application_file=application_file,
            application_sha256=application_sha256,
            conversation_id=cid,
            workspace=ws,
            executable=exe,
            executable_sha256=exe_sha,
            configuration_sha256=cfg_sha,
            workspace_context_sha256=ctx_sha,
        )
        if successor and (native_policy['schema_version'] not in (2, 3)
                or native_policy['predecessor_sha256'] != sha(backend.binding_path.read_bytes())):
            raise AgentUnavailable('headless_policy_successor_binding_lineage_required')
        if pending_git and native_policy.get('capabilities', {}).get('git_wake') is not True:
            raise AgentUnavailable('headless_migration_pending_git_requires_peer')

        # Verify route continuity (never mutates routes or unrelated stores).
        routes = SessionRoutes(SlackPollingThreadStore(backend.runtime), scope=old_consent['provider']['scope'])
        existing_route = routes.destination(backend.target)

        consent_path = control / 'consent.json'
        marker_path = control / 'agent-runtime.json'
        old_consent_bytes = consent_path.read_bytes()
        old_enabled_bytes = enabled_path.read_bytes()
        old_marker_bytes = marker_path.read_bytes()
        old_binding_bytes = backend.binding_path.read_bytes()
        preimage_sha = dict(
            consent=sha(old_consent_bytes),
            enabled=sha(old_enabled_bytes),
            marker=sha(old_marker_bytes),
            binding=sha(old_binding_bytes),
        )

        tx_id = str(uuid.uuid4())
        tx_root = control / 'migrations'
        tx_root.mkdir(mode=0o700, exist_ok=True)
        tx_dir = tx_root / tx_id
        tx_dir.mkdir(mode=0o700, exist_ok=False)
        backups_dir = tx_dir / 'backups'
        backups_dir.mkdir(mode=0o700, exist_ok=False)
        if not private_path(tx_root) or not private_path(tx_dir) or not private_path(backups_dir):
            raise AgentUnavailable('headless_migration_backup_untrusted')

        for name, raw in (
            ('consent.json', old_consent_bytes),
            ('enabled.json', old_enabled_bytes),
            ('agent-runtime.json', old_marker_bytes),
            ('binding.json', old_binding_bytes),
        ):
            with (backups_dir / name).open('xb') as stream:
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())

        now = float(clock())
        new_consent = dict(
            schema_version=CONSENT_SCHEMA_VERSION,
            mode='existing-native',
            tool_tier=None,
            consent_id=old_consent['consent_id'],
            owner=old_consent['owner'],
            root=old_consent['root'],
            workspace_context_sha256=ctx_sha,
            instruction_reference=native_policy['authorization_reference'],
            provider=old_consent['provider'],
            created_at=old_consent['created_at'],
            executable=str(exe),
            executable_sha256=exe_sha,
            configuration_snapshot_version=3,
            configuration_sha256=cfg_sha,
            policy_sha256=native_policy['policy_sha256'],
            cli_version=old_consent['cli_version'],
            initial_watermark=old_consent['initial_watermark'],
            qualified_conversation_id=cid,
            native_policy=native_policy,
            migration=dict(
                transaction_id=tx_id,
                from_schema_version=old_consent['schema_version'],
                preimage_consent_sha256=preimage_sha['consent'],
                migrated_at=now,
            ),
        )
        new_consent_bytes = (json.dumps(new_consent, indent=2, sort_keys=True, ensure_ascii=False) + '\n').encode('utf-8')
        new_consent_sha = sha(new_consent_bytes)
        new_enabled = dict(
            schema_version=1,
            enabled=False,
            consent_sha256=new_consent_sha,
            paused_for_migration=True,
            migrated_at=now,
        )
        new_enabled_bytes = (json.dumps(new_enabled, indent=2, sort_keys=True, ensure_ascii=False) + '\n').encode('utf-8')
        new_binding = dict(
            backend.binding,
            schema_version=BINDING_SCHEMA_VERSION,
            text_only_consented=False,
            executable=str(exe),
            executable_sha256=exe_sha,
            configuration_snapshot_version=3,
            configuration_sha256=cfg_sha,
            workspace_context_sha256=ctx_sha,
            policy_sha256=native_policy['policy_sha256'],
            model=native_policy['model'],
            effort=native_policy['effort'],
            native_policy=native_policy,
            workspace_auto_acceptance=dict(control=str(control), consent_sha256=new_consent_sha),
            migration=dict(
                transaction_id=tx_id,
                from_schema_version=backend.binding['schema_version'],
                preimage_binding_sha256=preimage_sha['binding'],
                migrated_at=now,
            ),
        )
        new_binding.pop('initial_binding', None)
        new_binding_bytes = (json.dumps(new_binding, indent=2, sort_keys=True, ensure_ascii=False) + '\n').encode('utf-8')
        postimage_sha = dict(
            consent=new_consent_sha,
            enabled=sha(new_enabled_bytes),
            marker=preimage_sha['marker'],
            binding=sha(new_binding_bytes),
        )

        intent = dict(
            schema_version=1,
            transaction_id=tx_id,
            state='in_progress',
            conversation_id=cid,
            target=backend.target.to_dict(),
            runtime=str(target_runtime),
            registry_path=str(safe_path(registry or agy_catalog.registry_path())),
            route_channel=existing_route,
            qualification_sha256=qualification_sha256,
            application_sha256=application_sha256,
            preimage_sha256=preimage_sha,
            postimage_sha256=postimage_sha,
            at=now,
        )
        write_new(tx_dir / 'intent.json', intent)

        # Publish atomically in order while control stays paused (enabled=False).
        _atomic_bytes(consent_path, new_consent_bytes)
        _atomic_bytes(enabled_path, new_enabled_bytes)
        if _fail_after_stage == 'consent':
            raise AgentUnavailable('headless_migration_interrupted_after_consent')
        _atomic_bytes(backend.binding_path, new_binding_bytes)
        if _fail_after_stage == 'binding':
            raise AgentUnavailable('headless_migration_interrupted_after_binding')

        reloaded = HeadlessBackend(target_runtime)
        if vendor_database is not None:
            reloaded.native.vendor_database = vdb
        register(reloaded, path=registry, previous_binding_sha256=preimage_sha['binding'])
        if _fail_after_stage == 'catalog':
            raise AgentUnavailable('headless_migration_interrupted_after_catalog')

        reloaded._check_paths()
        require(reloaded, enabled=False)
        reloaded.native.preflight()
        reloaded.native.check_session(cid)
        reserve_session(reloaded.binding)
        if _pending_successor_git(reloaded, successor=True) != pending_git:
            raise AgentUnavailable('headless_migration_pending_git_changed')

        receipt = dict(
            schema_version=1,
            transaction_id=tx_id,
            status='canonical_migration_completed_paused',
            canonical_migration=True,
            control_remains_paused=True,
            preserved_pending_git=[dict(seq=row[0], input_id=row[1], payload_sha256=row[4], oid=row[5])
                                   for row in pending_git],
            conversation_id=cid,
            target=reloaded.target.to_dict(),
            runtime=str(target_runtime),
            registry_path=intent['registry_path'],
            route_channel=existing_route,
            model=native_policy['model'],
            effort=native_policy['effort'],
            effort_encoding=native_policy['effort_encoding'],
            qualification_id=native_policy['qualification_id'],
            qualification_sha256=qualification_sha256,
            application_sha256=application_sha256,
            preimage_sha256=preimage_sha,
            postimage_sha256=postimage_sha,
            at=float(clock()),
        )
        write_new(tx_dir / 'canonical-migration.receipt.json', receipt)
        InstructionStore._atomic_json(tx_dir / 'intent.json', dict(intent, state='completed', completed_at=float(clock())))
        return receipt


def verify_completed_migration(control, value):
    """One exact transaction/catalog lookup; interrupted migrations stay paused."""
    from .agy_catalog import readonly_database
    error = 'headless_existing_native_migration_not_complete'
    try:
        tx_id = exact_uuid(value['migration']['transaction_id'])
        cid = exact_uuid(value['qualified_conversation_id'])
        tx_dir = safe_path(control / 'migrations' / tx_id)
        records = []
        for name in ('intent.json', 'canonical-migration.receipt.json'):
            _, raw = _read_private_bytes(tx_dir / name, err=error)
            record = json.loads(raw.decode('utf8'))
            if not isinstance(record, dict):
                raise AgentUnavailable(error)
            records.append(record)
        intent, receipt = records
        if (type(intent.get('schema_version')) is not int or intent['schema_version'] != 1
                or type(receipt.get('schema_version')) is not int or receipt['schema_version'] != 1
                or intent.get('state') != 'completed'
                or receipt.get('status') != 'canonical_migration_completed_paused'
                or receipt.get('canonical_migration') is not True
                or any(record.get('transaction_id') != tx_id or record.get('conversation_id') != cid
                       for record in records)):
            raise AgentUnavailable(error)
        runtime = safe_path(control / 'targets' / cid)
        post = receipt['postimage_sha256']
        if (intent.get('postimage_sha256') != post
                or any(record.get('runtime') != str(runtime) for record in records)
                or intent.get('target') != receipt.get('target')
                or intent.get('registry_path') != receipt.get('registry_path')):
            raise AgentUnavailable(error)
        for label, path in (('consent', control / 'consent.json'),
                            ('marker', control / 'agent-runtime.json'),
                            ('binding', runtime / 'agy-headless/binding.json')):
            _read_pinned_bytes(path, post[label], err=error)
        _, binding = _read_pinned_json(runtime / 'agy-headless/binding.json', post['binding'], err=error)
        if (binding.get('target') != receipt['target']
                or binding.get('migration', {}).get('transaction_id') != tx_id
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
        if row is None or not isinstance(row[0], str) or len(row[0].encode()) > 32768 or json.loads(row[0]) != expected:
            raise AgentUnavailable(error)
        return receipt
    except (OSError, ValueError, KeyError, TypeError, AgentUnavailable):
        raise AgentUnavailable(error) from None


def verify_control_binding(control, value):
    """Keep first enrollment distinct from a migration of existing authority."""
    if 'initial_binding' in value:
        from .agy_existing_binding import verify_first_binding
        return verify_first_binding(control, value)
    return verify_completed_migration(control, value)


def verify_pause_authority(control):
    """Verify sealed existing authority for a safe pause, never execution."""
    control = safe_path(control)
    if not private_path(control):
        raise AgentUnavailable('headless_workspace_authority_untrusted')
    value = read_json(control / 'consent.json', 32768)
    if (value.get('schema_version') != CONSENT_SCHEMA_VERSION or value.get('mode') != 'existing-native'
            or value.get('owner') != owner_identity()):
        raise AgentUnavailable('headless_existing_native_pause_authority_invalid')
    cid = exact_uuid(value.get('qualified_conversation_id'))
    backend = HeadlessBackend(control / 'targets' / cid)
    backend._check_paths()
    if (backend.target.thread_id != cid
            or value.get('root') != directory_identity(Path(backend.binding['workspace']))
            or backend.binding.get('workspace_auto_acceptance') != dict(
                control=str(control), consent_sha256=sha((control / 'consent.json').read_bytes()))
            or read_json(control / 'enabled.json',4096).get('consent_sha256') != sha((control / 'consent.json').read_bytes())):
        raise AgentUnavailable('headless_existing_native_pause_authority_invalid')
    verify_control_binding(control, value)


def activate_existing_native_control(control, *, clock=time.time):
    """Unpause a fully recorded first-bound or migrated existing-native control."""
    from .agy_workspace_authority import consent

    control = safe_path(control)
    value = consent(control, enabled=False)
    if value.get('schema_version') != CONSENT_SCHEMA_VERSION or value.get('mode') != 'existing-native':
        raise AgentUnavailable('headless_existing_native_consent_required')
    with FileLock(control / 'control.lock'):
        value = consent(control, enabled=False)
        verify_control_binding(control, value)
        path = control / 'enabled.json'
        state = read_json(path, 4096)
        expected_sha = sha((control / 'consent.json').read_bytes())
        if state.get('consent_sha256') != expected_sha:
            raise AgentUnavailable('headless_workspace_authority_changed')
        if state.get('enabled') is True:
            return dict(status='already_enabled', consent_id=value['consent_id'], mode='existing-native')
        InstructionStore._atomic_json(
            path,
            dict(schema_version=1, enabled=True, consent_sha256=expected_sha, enabled_at=float(clock())),
        )
    return dict(
        status='workspace_existing_native_enabled',
        consent_id=value['consent_id'],
        mode='existing-native',
        qualified_conversation_id=value['qualified_conversation_id'],
    )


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

        pre_sha = intent['preimage_sha256']
        post_sha = intent['postimage_sha256']
        # CAS verify every affected file matches either transaction postimage or preimage (no concurrent edits).
        for label, path in (('consent', consent_path), ('enabled', enabled_path), ('binding', binding_path)):
            current = sha(path.read_bytes())
            if current not in (pre_sha[label], post_sha[label]):
                raise AgentUnavailable('headless_rollback_concurrent_modification_detected')

        # Restore binding, consent, and enabled preimages atomically (control stays paused).
        restored = []
        for label, path, backup_name in (
            ('binding', binding_path, 'binding.json'),
            ('consent', consent_path, 'consent.json'),
            ('enabled', enabled_path, 'enabled.json'),
        ):
            backup_bytes = (backups_dir / backup_name).read_bytes()
            if sha(backup_bytes) != pre_sha[label]:
                raise AgentUnavailable('headless_rollback_backup_corrupted')
            if sha(path.read_bytes()) != pre_sha[label]:
                _atomic_bytes(path, backup_bytes)
                restored.append(label)

        # Target-row CAS rollback in catalog ONLY if catalog holds this transaction's postimage.
        restored_backend = HeadlessBackend(target_runtime)
        catalog_restored = False
        try:
            register(restored_backend, path=registry, previous_binding_sha256=post_sha['binding'])
            catalog_restored = True
        except AgentUnavailable as error:
            if str(error) != 'headless_registry_binding_changed':
                raise
            # Verify catalog already holds the original preimage; otherwise refuse!
            register(restored_backend, path=registry)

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
