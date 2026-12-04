"""Opt-in authenticated native status-line ingestion into latest-only selection state.

Connects live OS-authenticated callback metadata (Windows agy_windows adapter or
future OS-authenticated adapters) and an explicit bounded trusted model catalog
to SessionSelectionStore. Never fabricates ancestry, timestamps, cursors, or
machine model IDs, and never confers execution, tool, or permission authority.
"""
import json
import math
import os
from pathlib import Path
import stat
import sys
import time

from .agent_dispatch import AgentUnavailable
from .agy_catalog import exact_uuid
from .agy_model_context import custody_fields, digest, resolve_selection, text, timestamp
from .agy_native import exact_attempt_model
from .agy_observation import KIND, load_consent, session_identity
from .agy_queue import encoded
from .agy_session_selection import SessionSelectionStore, validate_selection
from .antigravity_hook import decode, safe_path
from .antigravity_windows import private_path

CATALOG_SOURCES = frozenset(('agy-models', 'vendor-acp-available-models'))
MAX_CATALOG_BYTES = 65536
MAX_CALLBACK_AGE = 10.0


def load_model_catalog(
    path,
    *,
    expected_executable_sha256,
    expected_cli_version,
    private_check=None,
):
    """Load an explicit bounded model catalog pinned to executable SHA and CLI version."""
    check = private_path if private_check is None else private_check
    digest(expected_executable_sha256)
    text(expected_cli_version, 64)
    checked = safe_path(path)
    info = checked.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
            or not check(checked) or not 0 < info.st_size <= MAX_CATALOG_BYTES):
        raise AgentUnavailable('headless_selection_catalog_untrusted')
    value = decode(checked.read_bytes(), MAX_CATALOG_BYTES)
    if (not isinstance(value, dict)
            or set(value) != {'schema_version', 'executable_sha256', 'cli_version', 'source', 'models'}
            or type(value['schema_version']) is not int or value['schema_version'] != 1
            or value['executable_sha256'] != expected_executable_sha256
            or value['cli_version'] != expected_cli_version
            or value['source'] not in CATALOG_SOURCES
            or not isinstance(value['models'], list)
            or not 1 <= len(value['models']) <= 128):
        raise AgentUnavailable('selection_catalog_invalid')
    return value['models']


def write_model_catalog(path, *, executable_sha256, cli_version, models, source='agy-models'):
    """Write a bounded schema-1 catalog file atomically (no-clobber, private 0600)."""
    digest(executable_sha256)
    text(cli_version, 64)
    if source not in CATALOG_SOURCES or not isinstance(models, list) or not 1 <= len(models) <= 128:
        raise AgentUnavailable('selection_catalog_invalid')
    # Validate catalog entries via resolve_selection shape rules without selecting a model.
    seen = set()
    cleaned = []
    for entry in models:
        if not isinstance(entry, dict) or set(entry) != {'modelId', 'name'}:
            raise AgentUnavailable('selection_catalog_invalid')
        model_id = text(entry['modelId'])
        name = text(entry['name'])
        exact_attempt_model(model_id)
        if model_id in seen:
            raise AgentUnavailable('selection_catalog_invalid')
        seen.add(model_id)
        cleaned.append(dict(modelId=model_id, name=name))
    payload = (encoded(dict(
        schema_version=1,
        executable_sha256=executable_sha256,
        cli_version=cli_version,
        source=source,
        models=cleaned,
    )) + '\n').encode('utf8')
    if len(payload) > MAX_CATALOG_BYTES:
        raise AgentUnavailable('selection_catalog_budget')
    target = safe_path(path)
    fd = os.open(target, os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, 'O_BINARY', 0), 0o600)
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
    except Exception:
        try:
            if os.path.lexists(target):
                target.unlink()
        except OSError:
            pass
        raise
    return target


def resolve_callback_model(selected, available_models):
    """Map authenticated status-line model+effort to a concrete machine ID, never a display label."""
    if not isinstance(selected, dict) or not selected.get('id') or not selected.get('effort'):
        return None, None, 'selection_incomplete'
    if available_models is not None:
        try:
            resolved = resolve_selection(selected, available_models)
            model_id, effort = validate_selection(resolved['model'], resolved['effort'])
            exact_attempt_model(model_id)
            return model_id, effort, 'catalog_mapped'
        except AgentUnavailable:
            return None, None, 'catalog_unmapped'
    # Without a trusted catalog, accept only an already-concrete machine ID; never store a display label.
    try:
        model_id = exact_attempt_model(selected['id'])
        model_id, effort = validate_selection(model_id, selected['effort'])
        return model_id, effort, 'machine_id_direct'
    except AgentUnavailable:
        return None, None, 'catalog_unavailable'


def ingest_authenticated_callback(
    runtime,
    authenticated,
    *,
    catalog=None,
    catalog_path=None,
    expected_executable_sha256=None,
    max_callback_age=MAX_CALLBACK_AGE,
    clock=time.time,
    private_check=None,
):
    """Verify authenticated callback metadata against active consent and update latest-only store.

    Never promotes archived/stale packets, wrong roots/users/generations, or
    unmapped display labels into valid complete selection state.
    """
    check = private_path if private_check is None else private_check
    if type(max_callback_age) not in (int, float) or not math.isfinite(max_callback_age) or not 0 < max_callback_age <= 60:
        raise AgentUnavailable('headless_observer_callback_age_budget_invalid')
    consent = load_consent(runtime)
    if (not isinstance(authenticated, dict)
            or authenticated.get('callback_origin_authenticated') is not True
            or authenticated.get('execution_authorized') is not False
            or authenticated.get('effective_policy_authenticated') is not False
            or authenticated.get('provenance') != 'authenticated-native-statusline-observation-v1'):
        raise AgentUnavailable('headless_observer_callback_origin_unauthenticated')

    cursor = authenticated.get('native_cursor')
    writer = authenticated.get('native_writer')
    if not isinstance(cursor, dict):
        raise AgentUnavailable('headless_observer_callback_cursor_invalid')
    cid = exact_uuid(cursor.get('conversation_id'))
    custody_fields(writer, cursor, cid)

    if authenticated.get('workspace') != consent['workspace']:
        raise AgentUnavailable('headless_observer_callback_workspace_mismatch')
    exec_sha = authenticated.get('executable_sha256')
    digest(exec_sha)
    if expected_executable_sha256 is not None:
        digest(expected_executable_sha256)
        if exec_sha != expected_executable_sha256:
            raise AgentUnavailable('headless_observer_callback_executable_mismatch')

    observed_at = authenticated.get('observed_at')
    timestamp(observed_at)
    now = float(clock())
    timestamp(now)
    # Reject stale or archived callbacks before mutating or invalidating latest state.
    if not -5.0 <= now - float(observed_at) <= max_callback_age:
        raise AgentUnavailable('headless_observer_callback_stale_or_future')

    cli_version = authenticated.get('cli_version')
    available_models = catalog
    catalog_status = 'catalog_provided' if available_models is not None else 'catalog_absent'
    if available_models is None and catalog_path is not None:
        if isinstance(cli_version, str) and cli_version:
            try:
                available_models = load_model_catalog(
                    catalog_path,
                    expected_executable_sha256=exec_sha,
                    expected_cli_version=cli_version,
                    private_check=check,
                )
                catalog_status = 'catalog_loaded'
            except (AgentUnavailable, OSError, ValueError):
                available_models = None
                catalog_status = 'catalog_unavailable'
        else:
            catalog_status = 'catalog_cli_version_missing'

    model_id, effort, map_status = resolve_callback_model(authenticated.get('model'), available_models)
    identity = session_identity(consent, cid)
    control = safe_path(runtime) / KIND
    store = SessionSelectionStore(control, clock=clock, private_check=check)
    record_result = store.record(
        identity,
        model_id,
        effort,
        cursor,
        observed_at=float(observed_at),
        provenance=authenticated['provenance'],
        cli_version=cli_version,
        expected_identity=identity,
    )
    resolution = store.resolve(identity, now=now, expected_identity=identity)
    return dict(
        status='callback_selection_ingested',
        conversation_id=cid,
        identity=identity,
        catalog_status=catalog_status,
        mapping_status=map_status,
        selection_record=record_result,
        selection_resolution=resolution,
        callback_origin_authenticated=True,
        effective_policy_authenticated=False,
        execution_authorized=False,
    )


def ingest_statusline_callback(
    runtime,
    raw,
    conversation,
    executable,
    *,
    expected_sha256,
    catalog=None,
    catalog_path=None,
    database=None,
    authenticator=None,
    max_callback_age=MAX_CALLBACK_AGE,
    clock=time.time,
    private_check=None,
):
    """Authenticate a live native statusline callback and ingest its latest selection."""
    consent = load_consent(runtime)
    cid = exact_uuid(conversation)
    digest(expected_sha256)
    workspace = Path(consent['workspace']['path'])
    if authenticator is not None:
        authenticated = authenticator(
            raw,
            cid,
            workspace,
            executable,
            expected_sha256=expected_sha256,
            database=database,
        )
    elif sys.platform == 'win32':
        from .agy_windows import authenticate_callback
        authenticated = authenticate_callback(
            raw,
            cid,
            workspace,
            executable,
            expected_sha256=expected_sha256,
            database=database,
        )
    elif sys.platform == 'darwin':
        from .agy_macos import authenticate_callback
        authenticated = authenticate_callback(
            raw,
            cid,
            workspace,
            executable,
            expected_sha256=expected_sha256,
            database=database,
        )
    elif sys.platform == 'linux':
        from .agy_linux import authenticate_callback
        authenticated = authenticate_callback(
            raw,
            cid,
            workspace,
            executable,
            expected_sha256=expected_sha256,
            database=database,
        )
    else:
        raise AgentUnavailable('headless_observer_callback_origin_platform_unsupported')
    return ingest_authenticated_callback(
        runtime,
        authenticated,
        catalog=catalog,
        catalog_path=catalog_path,
        expected_executable_sha256=expected_sha256,
        max_callback_age=max_callback_age,
        clock=clock,
        private_check=private_check,
    )
