"""Bounded current FIFO and indexed, terminal native-attempt receipts.

This is a new opt-in adapter namespace. It never migrates or rewrites a Codex
journal. Queued work is not a native attempt; only take() claims an external turn.
"""
from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
import sqlite3
import time
import uuid

from .agent_dispatch import AgentUnavailable

MAX_PENDING = 32
MAX_PROMPT_BYTES = 32768


def digest(value):
    return hashlib.sha256(value.encode('utf8')).hexdigest()


def encoded(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False)


class HeadlessQueue:
    def __init__(self, path, target):
        self.path = Path(path)
        self.target = target
        if target.agent_kind != 'agy-headless':
            raise ValueError('headless_target_required')

    @contextmanager
    def transaction(self):
        db = sqlite3.connect(self.path.as_uri() + '?mode=rw', uri=True, timeout=0.1)
        try:
            db.execute('PRAGMA synchronous=FULL')
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT value FROM metadata WHERE key=?', ('target',)).fetchone()
            schema = db.execute('SELECT value FROM metadata WHERE key=?', ('schema_version',)).fetchone()
            if schema != ('1',) or row is None or row[0] != encoded(self.target.to_dict()):
                raise AgentUnavailable('headless_queue_target_changed')
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    def initialize(self):
        # An explicit first bind creates this namespace; unknown schemas fail closed.
        if self.path.exists():
            with self.transaction():
                return
        db = sqlite3.connect(str(self.path), timeout=0.1)
        try:
            db.executescript('''
                PRAGMA synchronous=FULL;
                BEGIN IMMEDIATE;
                CREATE TABLE metadata(key TEXT PRIMARY KEY, value TEXT NOT NULL);
                CREATE TABLE work(
                    seq INTEGER PRIMARY KEY AUTOINCREMENT,
                    input_id TEXT NOT NULL UNIQUE,
                    source TEXT NOT NULL,
                    prompt TEXT NOT NULL,
                    payload_sha256 TEXT NOT NULL,
                    oid TEXT,
                    state TEXT NOT NULL,
                    admitted REAL NOT NULL,
                    attempted REAL,
                    receipt TEXT);
                CREATE INDEX pending_fifo ON work(state,seq);
                CREATE UNIQUE INDEX pending_git ON work(source) WHERE state='queued' AND source='git';
                CREATE TABLE git_seen(oid TEXT PRIMARY KEY, disposition TEXT NOT NULL);
            ''')
            db.execute('INSERT INTO metadata VALUES (?,?)', ('schema_version', '1'))
            db.execute('INSERT INTO metadata VALUES (?,?)', ('target', encoded(self.target.to_dict())))
            db.commit()
        finally:
            db.close()

    def capacity(self):
        with self.transaction() as db:
            return db.execute("SELECT COUNT(*) FROM work WHERE state='queued'").fetchone()[0] < MAX_PENDING

    def has_pending(self):
        with self.transaction() as db:
            return db.execute("SELECT 1 FROM work WHERE state='queued' LIMIT 1").fetchone() is not None

    def enqueue(self, input_id, prompt, source, *, oid=None, now=None):
        if (not isinstance(input_id, str) or not 1 <= len(input_id) <= 256
                or not isinstance(prompt, str) or not 1 <= len(prompt.encode('utf8')) <= MAX_PROMPT_BYTES
                or source not in ('slack_reply', 'git', 'bootstrap')):
            raise ValueError('headless_input_invalid')
        if source == 'git' and (not isinstance(oid, str) or len(oid) not in (40, 64)
                                or any(c not in '0123456789abcdef' for c in oid)):
            raise ValueError('headless_git_oid_invalid')
        fingerprint = digest(encoded(dict(target=self.target.to_dict(), input_id=input_id,
                                         source=source, prompt=prompt, oid=oid)))
        now = time.time() if now is None else now
        with self.transaction() as db:
            old = db.execute('SELECT payload_sha256,state FROM work WHERE input_id=?', (input_id,)).fetchone()
            if old is not None:
                if old[0] != fingerprint:
                    raise ValueError('headless_input_collision')
                return 'duplicate'
            if source == 'git':
                if db.execute('SELECT 1 FROM git_seen WHERE oid=?', (oid,)).fetchone():
                    return 'duplicate'
                previous = db.execute("SELECT seq,oid FROM work WHERE state='queued' AND source='git'").fetchone()
                if previous:
                    # The pending slot keeps its FIFO position. No launched/uncertain
                    # work is ever changed, and superseded tips cannot return later.
                    db.execute('UPDATE git_seen SET disposition=? WHERE oid=?', ('coalesced', previous[1]))
                    db.execute('INSERT INTO git_seen VALUES (?,?)', (oid, 'queued'))
                    db.execute('UPDATE work SET input_id=?,prompt=?,payload_sha256=?,oid=?,admitted=? WHERE seq=?',
                               (input_id, prompt, fingerprint, oid, now, previous[0]))
                    return 'coalesced'
            if db.execute("SELECT COUNT(*) FROM work WHERE state='queued'").fetchone()[0] >= MAX_PENDING:
                raise AgentUnavailable('headless_fifo_full')
            db.execute('INSERT INTO work(input_id,source,prompt,payload_sha256,oid,state,admitted) VALUES (?,?,?,?,?,?,?)',
                       (input_id, source, prompt, fingerprint, oid, 'queued', now))
            if source == 'git':
                db.execute('INSERT INTO git_seen VALUES (?,?)', (oid, 'queued'))
            return 'enqueued'

    def take(self, *, now=None):
        with self.transaction() as db:
            row = db.execute("SELECT seq,input_id,source,prompt,payload_sha256,oid,admitted FROM work WHERE state='queued' ORDER BY seq LIMIT 1").fetchone()
            if row is None:
                return None
            # FULL synchronous commit completes before the caller may Popen.
            db.execute("UPDATE work SET state='attempted',attempted=? WHERE seq=?", (time.time() if now is None else now, row[0]))
            if row[5]:
                db.execute('UPDATE git_seen SET disposition=? WHERE oid=?', ('attempted', row[5]))
            result = dict(zip(('seq','input_id','source','prompt','payload_sha256','oid','admitted'), row))
        return result

    def finish(self, work, receipt):
        state = 'completed' if receipt.get('outcome') == 'completed' else 'uncertain'
        with self.transaction() as db:
            changed = db.execute("UPDATE work SET state=?,receipt=? WHERE seq=? AND input_id=? AND payload_sha256=? AND state='attempted'",
                (state, encoded(receipt), work['seq'], work['input_id'], work['payload_sha256'])).rowcount
            if changed != 1:
                raise ValueError('headless_attempt_already_terminal')

    def summary(self):
        with self.transaction() as db:
            return dict(db.execute('SELECT state,COUNT(*) FROM work GROUP BY state').fetchall())

    def git_input_id(self, oid):
        return str(uuid.uuid5(uuid.UUID(self.target.owner_generation), 'git:' + oid))
