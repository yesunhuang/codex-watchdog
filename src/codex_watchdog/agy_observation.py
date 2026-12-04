"""Model-neutral CLI metadata observation. No execution or tool authority.

The index supplies activity, not proof of model completion or writer custody.
Native custody and optional status-line metadata are separate observations.
"""
from contextlib import contextmanager
import json
from pathlib import Path
import sqlite3
import time
import uuid

from .agent_dispatch import AgentUnavailable
from .agy_catalog import directory_identity, exact_uuid, vendor_session
from .agy_discovery_index import page, watermark
from .agy_headless import owner_identity, write_new
from .agy_native import sha
from .agy_queue import encoded
from .agy_session_selection import DEFAULT_MAX_AGE, SessionSelectionStore
from .antigravity_hook import decode, read_json, safe_path
from .antigravity_windows import private_path
from .storage import FileLock, InstructionStore

KIND = 'agy-cli-observer'


def session_identity(consent, conversation):
    """Model/effort/activity never participate in a permanent route identity."""
    exact_uuid(conversation)
    return dict(agent_kind=KIND, conversation_id=conversation,
        workspace=consent['workspace'], owner=consent['owner'],
        generation=consent['generation'])


def statusline_metadata(raw, conversation, workspace):
    """Whitelist the documented status-line fields; retain unknown model safely.

    This is metadata, not authority to execute. No transcript path, title, email,
    quota, prompt, response or catalog is read or persisted.
    """
    value = decode(raw, 65536)
    if (value.get('conversation_id') != exact_uuid(conversation)
            or value.get('session_id', conversation) != conversation
            or value.get('cwd') != str(workspace)
            or value.get('workspace', {}).get('current_dir') != str(workspace)):
        raise AgentUnavailable('observer_statusline_identity_mismatch')
    model = value.get('model')
    selected = None
    if isinstance(model, dict):
        model_id, effort = model.get('id'), model.get('effort')
        if (isinstance(model_id, str) and 0 < len(model_id) <= 160
                and all(ord(c) >= 32 and ord(c) != 127 for c in model_id)
                and (effort is None or effort in ('low','medium','high','extra','xhigh','max'))):
            selected = dict(id=model_id, effort=effort)
    version = value.get('version')
    if not isinstance(version, str) or not 0 < len(version) <= 64:
        version = None
    state = value.get('agent_state')
    if state not in ('idle','working','tool_use','reviewing','authenticating','initializing','error'):
        state = 'unknown'
    return dict(model=selected, cli_version=version, activity=state,
        provenance='vendor-statusline-metadata-only', execution_authorized=False)


def load_consent(runtime, *, enabled=True):
    runtime = safe_path(runtime)
    control = runtime/KIND
    value = read_json(control/'consent.json', 16384)
    if (value.get('schema_version') != 1 or value.get('agent_kind') != KIND
            or value.get('owner') != owner_identity()
            or value.get('runtime') != str(runtime)
            or value.get('workspace') != directory_identity(Path(value['workspace']['path']))):
        raise AgentUnavailable('observer_consent_identity_changed')
    exact_uuid(value.get('generation'))
    state = read_json(control/'enabled.json', 4096)
    if (state.get('schema_version') != 1 or type(state.get('enabled')) is not bool
            or enabled and state['enabled'] is not True
            or state.get('consent_sha256') != sha((control/'consent.json').read_bytes())):
        raise AgentUnavailable('observer_disabled_or_consent_changed')
    return value


def enable(runtime, workspace, reference, *, database_path=None):
    """Explicit passive-only consent; no model, catalog, CLI or grant needed."""
    runtime, workspace = safe_path(runtime), safe_path(workspace)
    if (not runtime.is_dir() or not private_path(runtime) or not private_path(runtime.parent)
            or runtime == workspace or workspace in runtime.parents
            or not isinstance(reference, str) or not 0 < len(reference) <= 1024):
        raise AgentUnavailable('observer_private_runtime_and_reference_required')
    identity = directory_identity(workspace)
    control = runtime/KIND
    if (control/'consent.json').exists():
        value = load_consent(runtime, enabled=False)
        if value['workspace'] != identity or value['instruction_reference'] != reference:
            raise AgentUnavailable('observer_existing_consent_preserved')
        with FileLock(control/'observer.lock'):
            load_consent(runtime, enabled=False)
            InstructionStore._atomic_json(control/'enabled.json', dict(schema_version=1,
                enabled=True, consent_sha256=sha((control/'consent.json').read_bytes())))
        return dict(status='passive_consent_reused', generation=value['generation'])
    # Creating this dedicated directory cannot retarget an existing runtime.
    control.mkdir(mode=0o700, exist_ok=True)
    if not private_path(control) or next(control.iterdir(), None) is not None:
        raise AgentUnavailable('observer_new_private_control_required')
    vendor = database_path or Path.home()/'.gemini/antigravity-cli/conversation_summaries.db'
    value = dict(schema_version=1, agent_kind=KIND, generation=str(uuid.uuid4()),
        owner=owner_identity(), runtime=str(runtime), workspace=identity,
        instruction_reference=reference, initial_watermark=watermark(vendor), created_at=time.time())
    write_new(control/'consent.json', value)
    write_new(control/'enabled.json', dict(schema_version=1, enabled=True,
        consent_sha256=sha((control/'consent.json').read_bytes())))
    return dict(status='passive_observation_enabled', generation=value['generation'],
        execution_authorized=False)


@contextmanager
def state_database(control):
    path = safe_path(control/'observations.sqlite3')
    if path.exists() and (not private_path(path) or path.stat().st_nlink != 1):
        raise AgentUnavailable('observer_state_untrusted')
    db = sqlite3.connect(path, timeout=.1)
    try:
        version = db.execute('PRAGMA user_version').fetchone()[0]
        if version not in (0, 1):
            raise AgentUnavailable('observer_state_version_unsupported')
        with db:
            db.execute('CREATE TABLE IF NOT EXISTS metadata(key TEXT PRIMARY KEY,value TEXT NOT NULL)')
            db.execute('CREATE TABLE IF NOT EXISTS sessions(cid TEXT PRIMARY KEY,checked REAL NOT NULL,payload TEXT NOT NULL)')
            db.execute('CREATE INDEX IF NOT EXISTS observation_rotation ON sessions(checked,cid)')
            db.execute('PRAGMA user_version=1')
        yield db
    finally:
        db.close()


class PassiveObserver:
    def __init__(self, runtime, *, vendor_database=None, custody_reader=None,
                 selection_reader=None, selection_max_age=DEFAULT_MAX_AGE, clock=time.time):
        self.runtime = safe_path(runtime)
        self.control = self.runtime/KIND
        self.vendor_database = vendor_database or Path.home()/'.gemini/antigravity-cli/conversation_summaries.db'
        # OS implementations may attach exact current-user held-resource proof.
        # No absence/unknown result is ever promoted to execution availability.
        self.custody_reader = custody_reader
        self.selection_reader = selection_reader
        self.selection_max_age = selection_max_age
        self.clock = clock
        self.selections = SessionSelectionStore(
            self.control, clock=clock, private_check=lambda path: private_path(path))

    def _record_raw_selection(self, value, conversation, vendor, raw, *, observed_at=None, cursor=None):
        # Never manufacture arrival time or substitute the current live vendor
        # cursor for an un-timestamped raw statusline packet.
        if observed_at is None or not isinstance(cursor, dict):
            return dict(status='ignored', reason='selection_origin_unverified', updated=False)
        step_count = cursor.get('step_count')
        if type(step_count) is not int or step_count > vendor['step_count']:
            return dict(status='ignored', reason='selection_cursor_uncorrelated', updated=False)
        workspace = Path(value['workspace']['path'])
        meta = statusline_metadata(raw, conversation, workspace)
        selected = meta.get('model')
        model_id = selected.get('id') if isinstance(selected, dict) else None
        effort = selected.get('effort') if isinstance(selected, dict) else None
        identity = session_identity(value, conversation)
        try:
            return self.selections.record(
                identity, model_id, effort, cursor,
                observed_at=observed_at, provenance=meta['provenance'],
                cli_version=meta['cli_version'], expected_identity=identity)
        except AgentUnavailable as error:
            return dict(status='ignored', reason=str(error), updated=False)

    def record_selection(self, conversation, raw_statusline, *, observed_at=None, cursor=None):
        """Record one latest correlated (model, effort) pair for an exact CLI UUID."""
        value = load_consent(self.runtime)
        cid = exact_uuid(conversation)
        vendor = vendor_session(cid, Path(value['workspace']['path']),
            database=self.vendor_database, allow_empty=True)
        return self._record_raw_selection(
            value, cid, vendor, raw_statusline, observed_at=observed_at, cursor=cursor)

    def sample(self, value, conversation):
        vendor = vendor_session(conversation, Path(value['workspace']['path']),
            database=self.vendor_database, allow_empty=True)
        custody, custody_error = None, None
        if self.custody_reader is not None:
            try:
                custody = self.custody_reader(conversation)
            except Exception as error:
                from .agy_catalog import reason
                custody_error = reason(error)
        identity = session_identity(value, conversation)
        if self.selection_reader is not None:
            try:
                observed = self.selection_reader(conversation)
                if isinstance(observed, dict):
                    self._record_raw_selection(
                        value, conversation, vendor, observed.get('raw'),
                        observed_at=observed.get('observed_at'), cursor=observed.get('cursor'))
            except Exception:
                # Missing, partial, stale, or corrupt selection never blocks observation.
                pass
        resolved = self.selections.resolve(identity, max_age=self.selection_max_age, expected_identity=identity)
        model = (dict(id=resolved['model'], effort=resolved['effort'])
                 if resolved['mode'] == 'observed_latest' else None)
        return dict(identity=identity, activity=vendor,
            custody=custody, custody_error=custody_error, model=model,
            model_selection=resolved, execution_authorized=False, reply_enabled=False)

    def include(self, conversation):
        """Explicit PK bootstrap of a current session, never 'latest' selection."""
        value = load_consent(self.runtime)
        with FileLock(self.control/'observer.lock'):
            sample = self.sample(value, exact_uuid(conversation))
            with state_database(self.control) as db, db:
                db.execute('INSERT OR REPLACE INTO sessions VALUES(?,?,?)',
                    (conversation, time.time(), encoded(sample)))
            return sample

    def tick(self, *, limit=8):
        if type(limit) is not int or not 1 <= limit <= 64:
            raise ValueError('observer_page_budget')
        value = load_consent(self.runtime)
        outcomes = []
        with FileLock(self.control/'observer.lock'), state_database(self.control) as db:
            cursor_row = db.execute("SELECT value FROM metadata WHERE key='cursor'").fetchone()
            upper_row = db.execute("SELECT value FROM metadata WHERE key='upper'").fetchone()
            cursor = json.loads(cursor_row[0]) if cursor_row else value['initial_watermark']
            upper = json.loads(upper_row[0]) if upper_row else watermark(self.vendor_database)
            rows = page(self.vendor_database, cursor, upper, limit)
            for row in rows:
                conversation = row['conversation_id']
                cursor = row['cursor']
                try:
                    sample = self.sample(value, conversation)
                    with db:
                        db.execute('INSERT OR REPLACE INTO sessions VALUES(?,?,?)',
                            (conversation, time.time(), encoded(sample)))
                    outcomes.append(dict(status='observed', **sample))
                except Exception as error:
                    from .agy_catalog import reason
                    outcomes.append(dict(conversation_id=conversation, status='metadata_unavailable', reason=reason(error)))
            with db:
                db.execute('INSERT OR REPLACE INTO metadata VALUES(?,?)', ('cursor', encoded(cursor if rows else upper)))
                if len(rows) < limit:
                    db.execute("DELETE FROM metadata WHERE key='upper'")
                else:
                    db.execute('INSERT OR REPLACE INTO metadata VALUES(?,?)', ('upper', encoded(upper)))
            # Separate bounded indexed rotation keeps busy/failed sessions from
            # starving healthy ones. No historical payload scan or session cap.
            known = db.execute('SELECT cid FROM sessions ORDER BY checked,cid LIMIT ?', (limit,)).fetchall()
            for (conversation,) in known:
                with db:
                    db.execute('UPDATE sessions SET checked=? WHERE cid=?', (time.time(), conversation))
                try:
                    sample = self.sample(value, conversation)
                    with db:
                        db.execute('UPDATE sessions SET payload=? WHERE cid=?', (encoded(sample), conversation))
                    outcomes.append(dict(status='refreshed', **sample))
                except Exception as error:
                    from .agy_catalog import reason
                    outcomes.append(dict(conversation_id=conversation, status='metadata_unavailable', reason=reason(error)))
        self.selections.compact(soft=True)
        return dict(status='passive_observation', outcomes=outcomes,
            execution_authorized=False, reply_enabled=False)


def disable(runtime):
    value = load_consent(runtime, enabled=False)
    control = safe_path(runtime)/KIND
    with FileLock(control/'observer.lock'):
        load_consent(runtime, enabled=False)
        InstructionStore._atomic_json(control/'enabled.json', dict(schema_version=1,
            enabled=False, consent_sha256=sha((control/'consent.json').read_bytes()),
            generation=value['generation']))
    return dict(status='passive_observation_disabled', history_preserved=True)
