"""Latest-only per-session model+effort state with soft native-default fallback.

Solution A boundary: retain at most one latest correlated (model, effort) pair
per exact native CLI conversation UUID. Missing, partial, stale, corrupt, or
lost selection state falls back to vendor-native default with a deduplicated
warning instead of blocking passive observation, routing, or unrelated sessions.
This module confers no execution, tool, permission, or writer-custody authority.
"""
from collections import OrderedDict
from contextlib import contextmanager
import hashlib
import math
import os
from pathlib import Path
import re
import sqlite3
import stat
import time
import uuid

from .agent_dispatch import AgentUnavailable
from .agy_catalog import exact_uuid
from .agy_model_context import identity_fields, integer, text, timestamp
from .agy_native import sha
from .agy_queue import encoded
from .antigravity_hook import safe_path
from .antigravity_windows import private_path
from .storage import FileLock

EFFORTS = frozenset(('low', 'medium', 'high', 'extra', 'xhigh', 'max'))
ALIAS_TOKENS = frozenset(('auto', 'default', 'latest'))
WARNING_CODE = 'model_effort_fallback_default'
DEFAULT_MAX_AGE = 86400.0
DEFAULT_STALE_RETENTION = 7 * 86400.0
DEFAULT_MAX_ROWS = 4096
DEFAULT_MEMORY_LIMIT = 256
DEFAULT_COMPACT_BATCH = 32
V1_BACKUP_NAME = 'session-selection.v1.before-v2.sqlite3'
LOSS_WARNING_DB_NAME = 'session-selection-warnings.sqlite3'
MAX_V1_BACKUP_BYTES = 32 * 1024 * 1024
MAX_V1_MIGRATION_ROWS = 100000

_SCHEMA_V1 = (
    ('metadata', [('key', 'TEXT', 0, None, 1), ('value', 'TEXT', 1, None, 0)]),
    ('selections', [
        ('cid', 'TEXT', 0, None, 1),
        ('identity_sha256', 'TEXT', 1, None, 0),
        ('model', 'TEXT', 1, None, 0),
        ('effort', 'TEXT', 1, None, 0),
        ('step_count', 'INTEGER', 1, None, 0),
        ('last_user_step_index', 'INTEGER', 1, None, 0),
        ('observed_at', 'REAL', 1, None, 0),
        ('updated_at', 'REAL', 1, None, 0),
        ('provenance', 'TEXT', 1, None, 0),
        ('cli_version', 'TEXT', 0, None, 0),
    ]),
    ('fallback_warnings', [
        ('cid', 'TEXT', 0, None, 1),
        ('identity_sha256', 'TEXT', 1, None, 0),
        ('state_key', 'TEXT', 1, None, 0),
        ('reason', 'TEXT', 1, None, 0),
        ('warned_at', 'REAL', 1, None, 0),
    ]),
)
_SCHEMA_V2 = (
    ('metadata', [('key', 'TEXT', 0, None, 1), ('value', 'TEXT', 1, None, 0)]),
    ('selections', [
        ('cid', 'TEXT', 0, None, 1),
        ('identity_sha256', 'TEXT', 1, None, 0),
        ('state', 'TEXT', 1, None, 0),
        ('model', 'TEXT', 0, None, 0),
        ('effort', 'TEXT', 0, None, 0),
        ('step_count', 'INTEGER', 1, None, 0),
        ('last_user_step_index', 'INTEGER', 1, None, 0),
        ('observed_at', 'REAL', 1, None, 0),
        ('updated_at', 'REAL', 1, None, 0),
        ('provenance', 'TEXT', 1, None, 0),
        ('cli_version', 'TEXT', 0, None, 0),
    ]),
    ('fallback_warnings', [
        ('cid', 'TEXT', 0, None, 1),
        ('identity_sha256', 'TEXT', 1, None, 0),
        ('state_key', 'TEXT', 1, None, 0),
        ('reason', 'TEXT', 1, None, 0),
        ('warned_at', 'REAL', 1, None, 0),
    ]),
)
_INDEXES = {
    'selection_lru': 'CREATE INDEX selection_lru ON selections(updated_at, cid)',
    'fallback_warning_lru': 'CREATE INDEX fallback_warning_lru ON fallback_warnings(warned_at, cid)',
}
_LOSS_WARNING_SCHEMA = (
    ('metadata', [('key', 'TEXT', 0, None, 1), ('value', 'TEXT', 1, None, 0)]),
    ('loss_warnings', [
        ('cid', 'TEXT', 0, None, 1),
        ('identity_sha256', 'TEXT', 1, None, 0),
        ('state_key', 'TEXT', 1, None, 0),
        ('reason', 'TEXT', 1, None, 0),
        ('warned_at', 'REAL', 1, None, 0),
    ]),
)
_LOSS_WARNING_INDEXES = {
    'loss_warning_lru': 'CREATE INDEX loss_warning_lru ON loss_warnings(warned_at, cid)',
}


def validate_selection(model, effort):
    """Require an explicit non-alias model identifier paired with a valid effort."""
    if not isinstance(model, str) or not model.strip() or not 0 < len(model) <= 160:
        raise AgentUnavailable('selection_model_invalid')
    if any(ord(char) < 32 or ord(char) == 127 for char in model):
        raise AgentUnavailable('selection_model_invalid')
    tokens = [part for part in re.split(r'[-_.:/()\s]+', model.casefold()) if part]
    if not tokens or any(part in ALIAS_TOKENS for part in tokens):
        raise AgentUnavailable('selection_model_alias_unsupported')
    if not isinstance(effort, str) or effort not in EFFORTS:
        raise AgentUnavailable('selection_effort_invalid')
    if re.fullmatch(r'[a-z0-9]+(?:-[a-z0-9]+)*', model) is not None:
        suffix = model.rsplit('-', 1)[-1]
        if suffix in EFFORTS and suffix != effort:
            raise AgentUnavailable('selection_effort_mismatch')
    return model, effort


def infer_effort_from_model(model, explicit_effort=None):
    """Best-effort extraction of returned effort evidence for execution receipts."""
    if isinstance(explicit_effort, str) and explicit_effort in EFFORTS:
        return explicit_effort
    if isinstance(model, str):
        folded = model.strip().casefold()
        if re.fullmatch(r'[a-z0-9]+(?:-[a-z0-9]+)*', folded) is not None:
            suffix = folded.rsplit('-', 1)[-1]
            if suffix in EFFORTS:
                return suffix
        match = re.search(r'\((low|medium|high|extra|xhigh|max)\)$', folded)
        if match is not None:
            return match.group(1)
    return 'unknown'


def _validate_cursor(cursor, conversation):
    if not isinstance(cursor, dict) or cursor.get('conversation_id') != conversation:
        raise AgentUnavailable('selection_cursor_invalid')
    count = cursor.get('step_count')
    last = cursor.get('last_user_step_index')
    integer(count, 0, 10**9)
    integer(last, -1, count - 1)
    return count, last


def _counter(db, key):
    row = db.execute('SELECT value FROM metadata WHERE key=?', (key,)).fetchone()
    if row is None:
        return 0
    value = int(row[0])
    if value < 0:
        raise AgentUnavailable('selection_state_corrupt')
    return value


def _set_counter(db, key, value):
    db.execute('INSERT OR REPLACE INTO metadata(key, value) VALUES(?, ?)', (key, str(max(0, value))))


def _lru_put(mapping, key, value, limit):
    mapping[key] = value
    mapping.move_to_end(key)
    while len(mapping) > limit:
        mapping.popitem(last=False)


def _verify_schema(db, schema):
    tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table' LIMIT 5")}
    if tables != {'metadata', 'selections', 'fallback_warnings'}:
        raise AgentUnavailable('selection_state_unknown_preserved')
    for table, columns in schema:
        if [tuple(row[1:]) for row in db.execute('PRAGMA table_info(' + table + ')')] != columns:
            raise AgentUnavailable('selection_state_unknown_preserved')
    for name, expected_sql in _INDEXES.items():
        row = db.execute(
            "SELECT sql FROM sqlite_master WHERE type='index' AND name=?", (name,)
        ).fetchone()
        if row is None or row[0] != expected_sql:
            raise AgentUnavailable('selection_index_unavailable')


def _verify_warning_schema(db):
    tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table' LIMIT 4")}
    if tables != {'metadata', 'loss_warnings'}:
        raise AgentUnavailable('selection_warning_state_unknown_preserved')
    for table, columns in _LOSS_WARNING_SCHEMA:
        if [tuple(row[1:]) for row in db.execute('PRAGMA table_info(' + table + ')')] != columns:
            raise AgentUnavailable('selection_warning_state_unknown_preserved')
    for name, expected_sql in _LOSS_WARNING_INDEXES.items():
        row = db.execute(
            "SELECT sql FROM sqlite_master WHERE type='index' AND name=?", (name,)
        ).fetchone()
        if row is None or row[0] != expected_sql:
            raise AgentUnavailable('selection_warning_index_unavailable')


@contextmanager
def warning_database(control, *, create=True, private_check=private_path):
    """Open or initialize the bounded durable loss-warning dedup SQLite database.

    Separate from session-selection.sqlite3 so corrupt/truncated/untrusted main
    selection bytes stay untouched while restart warning dedup remains durable.
    Preexisting unknown, truncated, or corrupt warning files are never overwritten.
    """
    control = safe_path(control)
    if not control.is_dir() or not private_check(control):
        raise AgentUnavailable('selection_warning_control_untrusted')
    path = safe_path(control / LOSS_WARNING_DB_NAME)
    created_here = False
    if not os.path.lexists(path):
        if not create:
            raise FileNotFoundError(path)
        try:
            descriptor = os.open(
                path,
                os.O_CREAT | os.O_EXCL | os.O_RDWR | getattr(os, 'O_BINARY', 0),
                0o600,
            )
        except FileExistsError:
            pass
        else:
            os.close(descriptor)
            created_here = True
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or not private_check(path):
        raise AgentUnavailable('selection_warning_state_untrusted')
    if not created_here and info.st_size == 0:
        raise AgentUnavailable('selection_warning_state_truncated')
    db = sqlite3.connect(path.as_uri() + '?mode=rw', uri=True, timeout=0.1)
    try:
        version = db.execute('PRAGMA user_version').fetchone()[0]
        if version not in (0, 1):
            raise AgentUnavailable('selection_warning_state_version_unsupported')
        if version == 0:
            if not created_here:
                raise AgentUnavailable('selection_warning_state_uninitialized')
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' LIMIT 1").fetchone():
                raise AgentUnavailable('selection_warning_state_unknown_preserved')
            db.execute('BEGIN IMMEDIATE')
            with db:
                db.execute('CREATE TABLE metadata(key TEXT PRIMARY KEY, value TEXT NOT NULL)')
                db.execute(
                    'CREATE TABLE loss_warnings('
                    'cid TEXT PRIMARY KEY,'
                    'identity_sha256 TEXT NOT NULL,'
                    'state_key TEXT NOT NULL,'
                    'reason TEXT NOT NULL,'
                    'warned_at REAL NOT NULL)'
                )
                db.execute('CREATE INDEX loss_warning_lru ON loss_warnings(warned_at, cid)')
                db.execute("INSERT INTO metadata(key, value) VALUES('warning_count', '0')")
                db.execute('PRAGMA user_version=1')
        else:
            _verify_warning_schema(db)
        yield db
    finally:
        db.close()


def _v1_content_digest(db):
    """Streaming SHA-256 of all v1 tables/rows/warnings/counters with row bound."""
    hasher = hashlib.sha256()
    counts = {}
    for table, query in (
        ('metadata', 'SELECT key, value FROM metadata ORDER BY key'),
        (
            'selections',
            'SELECT cid, identity_sha256, model, effort, step_count, last_user_step_index, '
            'observed_at, updated_at, provenance, cli_version FROM selections ORDER BY cid',
        ),
        (
            'fallback_warnings',
            'SELECT cid, identity_sha256, state_key, reason, warned_at FROM fallback_warnings ORDER BY cid',
        ),
    ):
        hasher.update((table + '\0').encode('utf8'))
        rows = 0
        for row in db.execute(query):
            rows += 1
            if rows > MAX_V1_MIGRATION_ROWS:
                raise AgentUnavailable('selection_migration_budget_exceeded')
            hasher.update((encoded(list(row)) + '\n').encode('utf8'))
        counts[table] = rows
    return hasher.hexdigest(), counts


def _verify_v1_backup(path, expected_digest, *, private_check=private_path):
    """Verify a retained v1 backup is a private, readable, exact v1 snapshot."""
    checked = safe_path(path)
    info = checked.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
            or not private_check(checked) or not 0 < info.st_size <= MAX_V1_BACKUP_BYTES):
        raise AgentUnavailable('selection_migration_backup_untrusted')
    conn = sqlite3.connect(checked.as_uri() + '?mode=ro', uri=True, timeout=0.1)
    try:
        conn.execute('PRAGMA query_only=ON')
        if conn.execute('PRAGMA user_version').fetchone()[0] != 1:
            raise AgentUnavailable('selection_migration_backup_conflict')
        _verify_schema(conn, _SCHEMA_V1)
        if conn.execute('PRAGMA quick_check').fetchone() != ('ok',):
            raise AgentUnavailable('selection_migration_backup_corrupt')
        actual_digest, _ = _v1_content_digest(conn)
        if actual_digest != expected_digest:
            raise AgentUnavailable('selection_migration_backup_conflict')
    finally:
        conn.close()


def _create_v1_backup(control, source_path, db, expected_digest, *, private_check=private_path):
    """Create or idempotently verify an atomic no-clobber v1 pre-migration snapshot."""
    source_info = source_path.lstat()
    if not 0 < source_info.st_size <= MAX_V1_BACKUP_BYTES:
        raise AgentUnavailable('selection_migration_budget_exceeded')
    backup_path = safe_path(control / V1_BACKUP_NAME)
    if os.path.lexists(backup_path):
        # Never overwrite an existing backup; reuse only if it is an exact verified v1 match.
        _verify_v1_backup(backup_path, expected_digest, private_check=private_check)
        return backup_path

    staging = safe_path(control / ('.session-selection.v1.tmp.' + uuid.uuid4().hex[:12]))
    fd = os.open(staging, os.O_CREAT | os.O_EXCL | os.O_RDWR | getattr(os, 'O_BINARY', 0), 0o600)
    os.close(fd)
    try:
        info = staging.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or not private_check(staging):
            raise AgentUnavailable('selection_migration_backup_untrusted')
        dst = sqlite3.connect(staging.as_uri() + '?mode=rw', uri=True, timeout=0.1)
        try:
            db.backup(dst)
        finally:
            dst.close()
        with staging.open('r+b') as stream:
            os.fsync(stream.fileno())
        _verify_v1_backup(staging, expected_digest, private_check=private_check)
        if os.name == 'nt':
            # Win32 MoveFileW refuses to overwrite an existing destination and works
            # inside AppContainer where CreateHardLinkW (os.link) is denied.
            if os.path.lexists(backup_path):
                raise FileExistsError(backup_path)
            os.rename(staging, backup_path)
        else:
            # POSIX link(2) is atomic no-clobber while preserving mode 0600.
            os.link(staging, backup_path)
            staging.unlink()
    except FileExistsError:
        try:
            if os.path.lexists(staging):
                staging.unlink()
        except OSError:
            pass
        _verify_v1_backup(backup_path, expected_digest, private_check=private_check)
        return backup_path
    except Exception:
        try:
            if os.path.lexists(staging):
                staging.unlink()
        except OSError:
            pass
        raise
    _verify_v1_backup(backup_path, expected_digest, private_check=private_check)
    return backup_path


def _migrate_v1_to_v2(control, source_path, db, *, private_check=private_path):
    """Snapshot verified v1 state atomically, then migrate v1 -> v2 transactionally."""
    _verify_schema(db, _SCHEMA_V1)
    if db.execute('PRAGMA quick_check').fetchone() != ('ok',):
        raise AgentUnavailable('selection_state_corrupt')
    expected_digest, counts = _v1_content_digest(db)
    _create_v1_backup(control, source_path, db, expected_digest, private_check=private_check)
    db.execute('BEGIN IMMEDIATE')
    with db:
        current_digest, _ = _v1_content_digest(db)
        if current_digest != expected_digest:
            raise AgentUnavailable('selection_migration_source_changed')
        db.execute(
            'CREATE TABLE selections_v2('
            'cid TEXT PRIMARY KEY,'
            'identity_sha256 TEXT NOT NULL,'
            'state TEXT NOT NULL,'
            'model TEXT,'
            'effort TEXT,'
            'step_count INTEGER NOT NULL,'
            'last_user_step_index INTEGER NOT NULL,'
            'observed_at REAL NOT NULL,'
            'updated_at REAL NOT NULL,'
            'provenance TEXT NOT NULL,'
            'cli_version TEXT)'
        )
        db.execute(
            "INSERT INTO selections_v2("
            "cid, identity_sha256, state, model, effort, step_count, last_user_step_index,"
            "observed_at, updated_at, provenance, cli_version) "
            "SELECT cid, identity_sha256, 'complete', model, effort, step_count, last_user_step_index,"
            "observed_at, updated_at, provenance, cli_version FROM selections"
        )
        db.execute('DROP TABLE selections')
        db.execute('ALTER TABLE selections_v2 RENAME TO selections')
        db.execute('CREATE INDEX selection_lru ON selections(updated_at, cid)')
        if db.execute('SELECT COUNT(*) FROM selections').fetchone()[0] != counts['selections']:
            raise AgentUnavailable('selection_migration_row_count_mismatch')
        if db.execute('SELECT COUNT(*) FROM fallback_warnings').fetchone()[0] != counts['fallback_warnings']:
            raise AgentUnavailable('selection_migration_warning_count_mismatch')
        _verify_schema(db, _SCHEMA_V2)
        db.execute('PRAGMA user_version=2')


@contextmanager
def selection_database(control, *, create=True, private_check=private_path):
    """Open or initialize the additive latest-only selection SQLite database."""
    control = safe_path(control)
    if not control.is_dir() or not private_check(control):
        raise AgentUnavailable('selection_control_untrusted')
    path = safe_path(control / 'session-selection.sqlite3')
    if not path.exists():
        if not create:
            raise FileNotFoundError(path)
        try:
            descriptor = os.open(
                path,
                os.O_CREAT | os.O_EXCL | os.O_RDWR | getattr(os, 'O_BINARY', 0),
                0o600,
            )
        except FileExistsError:
            pass
        else:
            os.close(descriptor)
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or not private_check(path):
        raise AgentUnavailable('selection_state_untrusted')
    if not create and info.st_size == 0:
        raise AgentUnavailable('selection_state_truncated')
    db = sqlite3.connect(path.as_uri() + '?mode=rw', uri=True, timeout=0.1)
    try:
        version = db.execute('PRAGMA user_version').fetchone()[0]
        if version not in (0, 1, 2):
            raise AgentUnavailable('selection_state_version_unsupported')
        if version == 0:
            if not create:
                raise AgentUnavailable('selection_state_uninitialized')
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' LIMIT 1").fetchone():
                raise AgentUnavailable('selection_state_unknown_preserved')
            db.execute('BEGIN IMMEDIATE')
            with db:
                db.execute('CREATE TABLE metadata(key TEXT PRIMARY KEY, value TEXT NOT NULL)')
                db.execute(
                    'CREATE TABLE selections('
                    'cid TEXT PRIMARY KEY,'
                    'identity_sha256 TEXT NOT NULL,'
                    'state TEXT NOT NULL,'
                    'model TEXT,'
                    'effort TEXT,'
                    'step_count INTEGER NOT NULL,'
                    'last_user_step_index INTEGER NOT NULL,'
                    'observed_at REAL NOT NULL,'
                    'updated_at REAL NOT NULL,'
                    'provenance TEXT NOT NULL,'
                    'cli_version TEXT)'
                )
                db.execute('CREATE INDEX selection_lru ON selections(updated_at, cid)')
                db.execute(
                    'CREATE TABLE fallback_warnings('
                    'cid TEXT PRIMARY KEY,'
                    'identity_sha256 TEXT NOT NULL,'
                    'state_key TEXT NOT NULL,'
                    'reason TEXT NOT NULL,'
                    'warned_at REAL NOT NULL)'
                )
                db.execute('CREATE INDEX fallback_warning_lru ON fallback_warnings(warned_at, cid)')
                db.execute("INSERT INTO metadata(key, value) VALUES('selection_count', '0')")
                db.execute("INSERT INTO metadata(key, value) VALUES('warning_count', '0')")
                db.execute('PRAGMA user_version=2')
        elif version == 1:
            _migrate_v1_to_v2(control, path, db, private_check=private_check)
        else:
            _verify_schema(db, _SCHEMA_V2)
        yield db
    finally:
        db.close()


class SessionSelectionStore:
    """Bounded latest-only (model, effort) store and deduplicated fallback tracker."""

    def __init__(
        self,
        control,
        *,
        clock=time.time,
        max_rows=DEFAULT_MAX_ROWS,
        max_memory=DEFAULT_MEMORY_LIMIT,
        stale_retention=DEFAULT_STALE_RETENTION,
        compact_batch=DEFAULT_COMPACT_BATCH,
        private_check=private_path,
    ):
        if type(max_rows) is not int or not 1 <= max_rows <= 100000:
            raise ValueError('selection_max_rows_invalid')
        if type(max_memory) is not int or not 1 <= max_memory <= 4096:
            raise ValueError('selection_max_memory_invalid')
        if type(compact_batch) is not int or not 1 <= compact_batch <= 256:
            raise ValueError('selection_compact_batch_invalid')
        if type(stale_retention) not in (int, float) or not math.isfinite(stale_retention) or stale_retention <= 0:
            raise ValueError('selection_stale_retention_invalid')
        self.control = safe_path(control)
        self.clock = clock
        self.max_rows = max_rows
        self.max_memory = max_memory
        self.stale_retention = float(stale_retention)
        self.compact_batch = compact_batch
        self.private_check = private_check
        self._cache = OrderedDict()
        self._warned = OrderedDict()

    @contextmanager
    def session(self):
        """Hold one lock and SQLite handle across a bounded batch of updates."""
        with FileLock(self.control / 'selection.lock'), selection_database(
            self.control, create=True, private_check=self.private_check
        ) as db:
            yield db

    def _compact_table(self, db, *, table, time_col, count_key, cutoff, max_rows, batch_limit, exclude_cid=None):
        deleted = 0
        rows = db.execute(
            f'SELECT cid FROM {table} WHERE {time_col} < ? ORDER BY {time_col}, cid LIMIT ?',
            (cutoff, batch_limit),
        ).fetchall()
        stale_ids = [row[0] for row in rows if row[0] != exclude_cid]
        if stale_ids:
            db.executemany(f'DELETE FROM {table} WHERE cid=?', [(cid,) for cid in stale_ids])
            deleted += len(stale_ids)
            for cid in stale_ids:
                self._cache.pop(cid, None)
                if table in ('fallback_warnings', 'loss_warnings'):
                    self._warned.pop(cid, None)
        count = max(0, _counter(db, count_key) - deleted)
        remaining_budget = batch_limit - deleted
        if count > max_rows and remaining_budget > 0:
            over = min(count - max_rows, remaining_budget)
            extra = db.execute(
                f'SELECT cid FROM {table} ORDER BY {time_col}, cid LIMIT ?',
                (over + (1 if exclude_cid else 0),),
            ).fetchall()
            victim_ids = [row[0] for row in extra if row[0] != exclude_cid][:over]
            if victim_ids:
                db.executemany(f'DELETE FROM {table} WHERE cid=?', [(cid,) for cid in victim_ids])
                deleted += len(victim_ids)
                count = max(0, count - len(victim_ids))
                for cid in victim_ids:
                    self._cache.pop(cid, None)
                    if table in ('fallback_warnings', 'loss_warnings'):
                        self._warned.pop(cid, None)
        _set_counter(db, count_key, count)
        return deleted

    def record_on(
        self,
        db,
        identity,
        model,
        effort,
        cursor,
        *,
        observed_at=None,
        provenance='vendor-statusline-metadata-only',
        cli_version=None,
        expected_identity=None,
        allow_partial_invalidation=True,
        commit=True,
    ):
        """Atomically replace or invalidate the single latest row on an open DB."""
        identity_fields(identity)
        cid = exact_uuid(identity['conversation_id'])
        if expected_identity is not None and identity != expected_identity:
            return dict(status='rejected', reason='selection_identity_mismatch', updated=False)
        if observed_at is None:
            return dict(status='ignored', reason='selection_origin_timestamp_required', updated=False)
        step_count, last_user = _validate_cursor(cursor, cid)
        now = float(self.clock())
        timestamp(now)
        observed = float(observed_at)
        timestamp(observed)
        if observed > now + 5.0:
            return dict(status='ignored', reason='selection_future_timestamp', updated=False)
        provenance = text(provenance, 64)
        if cli_version is not None:
            cli_version = text(cli_version, 64)
        id_sha = sha(encoded(identity).encode())

        row = db.execute(
            'SELECT identity_sha256, state, model, effort, step_count, last_user_step_index, observed_at '
            'FROM selections WHERE cid=?',
            (cid,),
        ).fetchone()
        if row is not None:
            prev_id, prev_state, prev_model, prev_effort, prev_step, prev_last, prev_obs = row
            if prev_id != id_sha:
                return dict(status='rejected', reason='selection_identity_mismatch', updated=False)
            if (step_count, last_user) < (prev_step, prev_last):
                return dict(status='ignored', reason='selection_cursor_rollback', updated=False)
            if observed < prev_obs:
                return dict(status='ignored', reason='selection_stale_callback', updated=False)
        else:
            prev_state = prev_model = prev_effort = prev_step = prev_last = prev_obs = None

        try:
            next_model, next_effort = validate_selection(model, effort)
            next_state = 'complete'
        except AgentUnavailable:
            if not allow_partial_invalidation:
                raise
            next_state, next_model, next_effort = 'incomplete', None, None

        if row is not None and (step_count, last_user) == (prev_step, prev_last) and observed == prev_obs:
            if (next_state, next_model, next_effort) == (prev_state, prev_model, prev_effort):
                return dict(status='duplicate', reason='selection_unchanged', updated=False)
            return dict(status='ignored', reason='selection_ambiguous_same_timestamp', updated=False)

        def apply():
            db.execute(
                'INSERT INTO selections('
                'cid, identity_sha256, state, model, effort, step_count, last_user_step_index,'
                'observed_at, updated_at, provenance, cli_version'
                ') VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) '
                'ON CONFLICT(cid) DO UPDATE SET '
                'identity_sha256=excluded.identity_sha256,'
                'state=excluded.state,'
                'model=excluded.model,'
                'effort=excluded.effort,'
                'step_count=excluded.step_count,'
                'last_user_step_index=excluded.last_user_step_index,'
                'observed_at=excluded.observed_at,'
                'updated_at=excluded.updated_at,'
                'provenance=excluded.provenance,'
                'cli_version=excluded.cli_version',
                (cid, id_sha, next_state, next_model, next_effort, step_count, last_user, observed, now, provenance, cli_version),
            )
            if row is None:
                count = _counter(db, 'selection_count') + 1
                _set_counter(db, 'selection_count', count)
                if count > self.max_rows:
                    self._compact_table(
                        db,
                        table='selections',
                        time_col='updated_at',
                        count_key='selection_count',
                        cutoff=now - self.stale_retention,
                        max_rows=self.max_rows,
                        batch_limit=self.compact_batch,
                        exclude_cid=cid,
                    )
            cleared_rows = 0
            if next_state == 'complete':
                cleared_rows = db.execute('DELETE FROM fallback_warnings WHERE cid=?', (cid,)).rowcount
                if cleared_rows:
                    _set_counter(db, 'warning_count', _counter(db, 'warning_count') - cleared_rows)
            return cleared_rows

        if commit:
            with db:
                cleared = apply()
        else:
            cleared = apply()
        cleared_loss = False
        if next_state == 'complete':
            self._warned.pop(cid, None)
            cleared_loss = self._clear_loss_warning(cid)
        _lru_put(
            self._cache,
            cid,
            dict(
                identity_sha256=id_sha,
                state=next_state,
                model=next_model,
                effort=next_effort,
                step_count=step_count,
                last_user_step_index=last_user,
                observed_at=observed,
                provenance=provenance,
                cli_version=cli_version,
            ),
            self.max_memory,
        )
        if next_state == 'incomplete':
            return dict(
                status='invalidated',
                reason='selection_incomplete',
                conversation_id=cid,
                state='incomplete',
                model=None,
                effort=None,
                observed_at=observed,
                updated=True,
                prior_invalidated=bool(row is not None and prev_state == 'complete'),
            )
        return dict(
            status='updated' if row is not None else 'recorded',
            conversation_id=cid,
            state='complete',
            model=next_model,
            effort=next_effort,
            observed_at=observed,
            updated=True,
            warning_cleared=bool(cleared or cleared_loss),
        )

    def record(
        self,
        identity,
        model,
        effort,
        cursor,
        *,
        observed_at=None,
        provenance='vendor-statusline-metadata-only',
        cli_version=None,
        expected_identity=None,
        allow_partial_invalidation=True,
    ):
        with self.session() as db:
            return self.record_on(
                db,
                identity,
                model,
                effort,
                cursor,
                observed_at=observed_at,
                provenance=provenance,
                cli_version=cli_version,
                expected_identity=expected_identity,
                allow_partial_invalidation=allow_partial_invalidation,
            )

    def _clear_loss_warning(self, cid):
        """Best-effort removal of a durable corrupt-state warning upon valid recovery."""
        try:
            loss_path = safe_path(self.control / LOSS_WARNING_DB_NAME)
        except Exception:
            return False
        if not os.path.lexists(loss_path):
            return False
        try:
            with FileLock(self.control / 'selection-warnings.lock'), warning_database(
                self.control, create=False, private_check=self.private_check
            ) as wdb, wdb:
                cleared = wdb.execute('DELETE FROM loss_warnings WHERE cid=?', (cid,)).rowcount
                if cleared:
                    _set_counter(wdb, 'warning_count', _counter(wdb, 'warning_count') - cleared)
                return bool(cleared)
        except (FileNotFoundError, AgentUnavailable, OSError, sqlite3.Error, ValueError):
            return False

    def _compact_loss_warnings(self, current, retention, limit_rows, limit_batch):
        """Best-effort bounded indexed compaction of durable corrupt-state warnings."""
        try:
            loss_path = safe_path(self.control / LOSS_WARNING_DB_NAME)
        except Exception:
            return 0
        if not os.path.lexists(loss_path):
            return 0
        try:
            with FileLock(self.control / 'selection-warnings.lock'), warning_database(
                self.control, create=False, private_check=self.private_check
            ) as wdb, wdb:
                return self._compact_table(
                    wdb,
                    table='loss_warnings',
                    time_col='warned_at',
                    count_key='warning_count',
                    cutoff=current - retention,
                    max_rows=limit_rows,
                    batch_limit=limit_batch,
                )
        except (FileNotFoundError, AgentUnavailable, OSError, sqlite3.Error, ValueError):
            return 0

    def compact(self, *, now=None, stale_after=None, max_rows=None, batch_limit=None, soft=False):
        """Bounded indexed retirement of inactive selections and old warnings."""
        current = float(self.clock() if now is None else now)
        timestamp(current)
        retention = self.stale_retention if stale_after is None else float(stale_after)
        limit_rows = self.max_rows if max_rows is None else max_rows
        limit_batch = self.compact_batch if batch_limit is None else batch_limit
        try:
            with FileLock(self.control / 'selection.lock'), selection_database(
                self.control, create=False, private_check=self.private_check
            ) as db, db:
                sel = self._compact_table(
                    db,
                    table='selections',
                    time_col='updated_at',
                    count_key='selection_count',
                    cutoff=current - retention,
                    max_rows=limit_rows,
                    batch_limit=limit_batch,
                )
                warn = self._compact_table(
                    db,
                    table='fallback_warnings',
                    time_col='warned_at',
                    count_key='warning_count',
                    cutoff=current - retention,
                    max_rows=limit_rows,
                    batch_limit=limit_batch,
                )
            loss_warn = self._compact_loss_warnings(current, retention, limit_rows, limit_batch)
            return dict(
                status='compacted',
                selections_retired=sel,
                warnings_retired=warn,
                loss_warnings_retired=loss_warn,
            )
        except FileNotFoundError:
            loss_warn = self._compact_loss_warnings(current, retention, limit_rows, limit_batch)
            return dict(
                status='absent',
                selections_retired=0,
                warnings_retired=0,
                loss_warnings_retired=loss_warn,
            )
        except (AgentUnavailable, OSError, sqlite3.Error, ValueError):
            if soft:
                loss_warn = self._compact_loss_warnings(current, retention, limit_rows, limit_batch)
                return dict(
                    status='preserved_unreadable',
                    selections_retired=0,
                    warnings_retired=0,
                    loss_warnings_retired=loss_warn,
                )
            raise

    def _emit_fallback(self, cid, id_sha, reason, now, *, db=None, durable_loss=False):
        state_key = sha(encoded(dict(cid=cid, identity_sha256=id_sha, reason=reason)).encode())
        already = self._warned.get(cid) == (id_sha, state_key)
        durable = db is not None
        if not already and db is not None:
            row = db.execute(
                'SELECT identity_sha256, state_key FROM fallback_warnings WHERE cid=?', (cid,)
            ).fetchone()
            if row is not None and row[0] == id_sha and row[1] == state_key:
                already = True
            else:
                with db:
                    existed = row is not None
                    db.execute(
                        'INSERT OR REPLACE INTO fallback_warnings(cid, identity_sha256, state_key, reason, warned_at) '
                        'VALUES(?, ?, ?, ?, ?)',
                        (cid, id_sha, state_key, reason, now),
                    )
                    if not existed:
                        count = _counter(db, 'warning_count') + 1
                        _set_counter(db, 'warning_count', count)
                        if count > self.max_rows:
                            self._compact_table(
                                db,
                                table='fallback_warnings',
                                time_col='warned_at',
                                count_key='warning_count',
                                cutoff=now - self.stale_retention,
                                max_rows=self.max_rows,
                                batch_limit=self.compact_batch,
                                exclude_cid=cid,
                            )
        elif not already and db is None and durable_loss:
            try:
                with FileLock(self.control / 'selection-warnings.lock'), warning_database(
                    self.control, create=True, private_check=self.private_check
                ) as wdb:
                    row = wdb.execute(
                        'SELECT identity_sha256, state_key FROM loss_warnings WHERE cid=?', (cid,)
                    ).fetchone()
                    if row is not None and row[0] == id_sha and row[1] == state_key:
                        already = True
                    else:
                        with wdb:
                            existed = row is not None
                            wdb.execute(
                                'INSERT OR REPLACE INTO loss_warnings(cid, identity_sha256, state_key, reason, warned_at) '
                                'VALUES(?, ?, ?, ?, ?)',
                                (cid, id_sha, state_key, reason, now),
                            )
                            if not existed:
                                count = _counter(wdb, 'warning_count') + 1
                                _set_counter(wdb, 'warning_count', count)
                                if count > self.max_rows:
                                    self._compact_table(
                                        wdb,
                                        table='loss_warnings',
                                        time_col='warned_at',
                                        count_key='warning_count',
                                        cutoff=now - self.stale_retention,
                                        max_rows=self.max_rows,
                                        batch_limit=self.compact_batch,
                                        exclude_cid=cid,
                                    )
                    durable = True
            except (AgentUnavailable, OSError, sqlite3.Error, ValueError):
                # Preserve damaged/untrusted warning file bytes untouched; fall back to bounded RAM.
                durable = False
        _lru_put(self._warned, cid, (id_sha, state_key), self.max_memory)
        return dict(
            mode='vendor_default_fallback',
            model=None,
            effort=None,
            omit_model_flags=True,
            warning=None if already else WARNING_CODE,
            warning_deduplicated=already,
            warning_durable=durable,
            fallback_reason=reason,
            may_differ_from_last_human_selection=True,
            execution_authorized=False,
        )

    def resolve(self, identity, *, now=None, max_age=DEFAULT_MAX_AGE, expected_identity=None):
        """Return latest correlated (model, effort) or soft vendor-default fallback.

        Never raises on missing, partial, stale, corrupt, or lost selection state.
        """
        current = float(self.clock() if now is None else now)
        try:
            timestamp(current)
            if type(max_age) not in (int, float) or not math.isfinite(max_age) or max_age <= 0:
                raise AgentUnavailable('selection_max_age_invalid')
            identity_fields(identity)
            cid = exact_uuid(identity['conversation_id'])
            id_sha = sha(encoded(identity).encode())
        except Exception:
            return dict(
                mode='vendor_default_fallback',
                model=None,
                effort=None,
                omit_model_flags=True,
                warning=WARNING_CODE,
                warning_deduplicated=False,
                fallback_reason='selection_identity_invalid',
                may_differ_from_last_human_selection=True,
                execution_authorized=False,
            )
        if expected_identity is not None and identity != expected_identity:
            return self._emit_fallback(cid, id_sha, 'selection_identity_mismatch', current)

        path = safe_path(self.control / 'session-selection.sqlite3')
        if not path.exists():
            # Create the store lazily only if control is trusted; otherwise fail soft in memory.
            try:
                with FileLock(self.control / 'selection.lock'), selection_database(
                    self.control, create=True, private_check=self.private_check
                ) as db:
                    return self._emit_fallback(cid, id_sha, 'selection_missing', current, db=db)
            except Exception:
                return self._emit_fallback(cid, id_sha, 'selection_missing', current, durable_loss=True)

        try:
            with FileLock(self.control / 'selection.lock'), selection_database(
                self.control, create=False, private_check=self.private_check
            ) as db:
                row = db.execute(
                    'SELECT identity_sha256, state, model, effort, step_count, last_user_step_index, '
                    'observed_at, provenance, cli_version FROM selections WHERE cid=?',
                    (cid,),
                ).fetchone()
                if row is None:
                    return self._emit_fallback(cid, id_sha, 'selection_missing', current, db=db)
                row_id, row_state, model, effort, step_count, last_user, observed_at, provenance, cli_version = row
                if row_id != id_sha:
                    return self._emit_fallback(cid, id_sha, 'selection_identity_mismatch', current, db=db)
                try:
                    integer(step_count, 0, 10**9)
                    integer(last_user, -1, step_count - 1)
                    timestamp(observed_at)
                except Exception:
                    return self._emit_fallback(cid, id_sha, 'selection_corrupt', current, db=db)
                if row_state == 'incomplete':
                    return self._emit_fallback(cid, id_sha, 'selection_incomplete', current, db=db)
                if row_state != 'complete':
                    return self._emit_fallback(cid, id_sha, 'selection_corrupt', current, db=db)
                try:
                    validate_selection(model, effort)
                except Exception:
                    return self._emit_fallback(cid, id_sha, 'selection_corrupt', current, db=db)
                if not 0.0 <= current - observed_at <= max_age:
                    return self._emit_fallback(cid, id_sha, 'selection_stale', current, db=db)
                _lru_put(
                    self._cache,
                    cid,
                    dict(
                        identity_sha256=row_id,
                        state=row_state,
                        model=model,
                        effort=effort,
                        step_count=step_count,
                        last_user_step_index=last_user,
                        observed_at=observed_at,
                        provenance=provenance,
                        cli_version=cli_version,
                    ),
                    self.max_memory,
                )
                resolved = dict(
                    mode='observed_latest',
                    model=model,
                    effort=effort,
                    omit_model_flags=False,
                    warning=None,
                    warning_deduplicated=False,
                    fallback_reason=None,
                    may_differ_from_last_human_selection=False,
                    observed_at=observed_at,
                    cursor=dict(
                        conversation_id=cid,
                        step_count=step_count,
                        last_user_step_index=last_user,
                    ),
                    provenance=provenance,
                    cli_version=cli_version,
                    execution_authorized=False,
                )
            self._warned.pop(cid, None)
            self._clear_loss_warning(cid)
            return resolved
        except Exception:
            # Preserve corrupt/truncated/untrusted file bytes intact; never crash WatchDog.
            return self._emit_fallback(cid, id_sha, 'selection_corrupt', current, durable_loss=True)
