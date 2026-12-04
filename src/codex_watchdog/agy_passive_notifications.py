"""Opt-in activity notices, separate from native execution and reply tickets.

One current pending notice per exact session, one sender attempt per tick, and
indexed durable terminal claims. Historical responses/transcripts are not read.
An idle metadata transition is never described as verified model completion.
"""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import sqlite3
import stat
import time

from .agent_dispatch import AgentUnavailable
from .agy_catalog import exact_uuid, vendor_session
from .agy_model_context import integer, timestamp
from .agy_native import sha
from .agy_observation import KIND, load_consent, session_identity
from .agy_queue import encoded
from .antigravity_hook import safe_path
from .antigravity_windows import private_path
from .storage import FileLock


@contextmanager
def database(control):
    """New additive file/schema; never rewrite observation, provider or B state."""
    control=safe_path(control)
    if not control.is_dir() or not private_path(control):
        raise AgentUnavailable('observer_notice_control_untrusted')
    path=safe_path(control/'activity-notifications.sqlite3')
    if not path.exists():
        try:
            descriptor=os.open(path,os.O_CREAT|os.O_EXCL|os.O_RDWR|getattr(os,'O_BINARY',0),0o600)
        except FileExistsError:
            pass  # Another creator's file still needs the same checks below.
        else:
            os.close(descriptor)
    info=path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink!=1 or not private_path(path):
        raise AgentUnavailable('observer_notice_state_untrusted')
    # Never recreate a path that disappears between validation and SQLite open.
    # In particular, do not fall back to an inherited umask after our O_EXCL.
    db=sqlite3.connect(path.as_uri()+'?mode=rw',uri=True,timeout=.1)
    try:
        version=db.execute('PRAGMA user_version').fetchone()[0]
        if version not in (0,1):
            raise AgentUnavailable('observer_notice_state_version_unsupported')
        if version==0 and db.execute("SELECT 1 FROM sqlite_master WHERE type='table' LIMIT 1").fetchone():
            raise AgentUnavailable('observer_unknown_notice_state_preserved')
        if version==1:
            tables={row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table' LIMIT 3")}
            if tables!={'sessions','claims'}:
                raise AgentUnavailable('observer_unknown_notice_state_preserved')
            for table,columns in (
                ('sessions',[('cid','TEXT',0,None,1),('cursor','TEXT',1,None,0),
                    ('idle','INTEGER',1,None,0),('pending','TEXT',0,None,0),('checked','REAL',1,None,0)]),
                ('claims',[('fingerprint','TEXT',0,None,1),('payload_sha256','TEXT',1,None,0),
                    ('claimed','REAL',1,None,0),('outcome','TEXT',1,None,0)])):
                # Names alone do not prove indexed lookup or durable UUID
                # exclusion. Refuse damaged/foreign types/defaults/PKs intact.
                if [tuple(row[1:]) for row in db.execute('PRAGMA table_info('+table+')')]!=columns:
                    raise AgentUnavailable('observer_unknown_notice_state_preserved')
            index=db.execute("SELECT sql FROM sqlite_master WHERE type='index' AND name='notice_pending_rotation'").fetchone()
            if index is None or index[0]!='CREATE INDEX notice_pending_rotation ON sessions(checked,cid) WHERE pending IS NOT NULL':
                raise AgentUnavailable('observer_notice_index_unavailable')
        else:
            # Explicit transaction includes all DDL and the version marker;
            # interruption cannot leave a half-created unversioned database.
            db.execute('BEGIN IMMEDIATE')
        with db:
            db.execute('CREATE TABLE IF NOT EXISTS sessions(cid TEXT PRIMARY KEY,cursor TEXT NOT NULL,'
                'idle INTEGER NOT NULL,pending TEXT,checked REAL NOT NULL)')
            db.execute('CREATE INDEX IF NOT EXISTS notice_pending_rotation ON sessions(checked,cid) WHERE pending IS NOT NULL')
            db.execute('CREATE TABLE IF NOT EXISTS claims(fingerprint TEXT PRIMARY KEY,payload_sha256 TEXT NOT NULL,'
                'claimed REAL NOT NULL,outcome TEXT NOT NULL)')
            db.execute('PRAGMA user_version=1')
        yield db
    finally:
        db.close()


def cursor(activity, conversation):
    if not isinstance(activity,dict) or activity.get('conversation_id')!=conversation or type(activity.get('idle')) is not bool:
        raise AgentUnavailable('observer_notice_activity_invalid')
    count,last=activity.get('step_count'),activity.get('last_user_step_index')
    integer(count,0,10**9);integer(last,-1,count-1)
    return [count,last]


class ActivityNotices:
    def __init__(self,runtime,notifier,*,vendor_database=None,clock=time.time):
        self.runtime=safe_path(runtime);self.control=self.runtime/KIND
        self.notifier=notifier;self.vendor_database=vendor_database;self.clock=clock

    def _observe(self,db,consent,sample):
        identity=sample['identity'];cid=exact_uuid(identity['conversation_id'])
        if identity!=session_identity(consent,cid) or sample.get('execution_authorized') is not False or sample.get('reply_enabled') is not False:
            raise AgentUnavailable('observer_notice_identity_changed')
        current=cursor(sample['activity'],cid);idle=sample['activity']['idle']
        row=db.execute('SELECT CASE WHEN length(cursor)<=64 THEN cursor END,idle,'
            'CASE WHEN length(pending)<=16384 THEN pending END FROM sessions WHERE cid=?',(cid,)).fetchone()
        if row is None:
            # Explicit include/discovery establishes a baseline, never a
            # historical-completion notification or a new executable ticket.
            db.execute('INSERT INTO sessions VALUES(?,?,?,NULL,?)',(cid,encoded(current),int(idle),self.clock()))
            return
        previous=json.loads(row[0])
        if (not isinstance(previous,list) or len(previous)!=2 or row[1] not in (0,1)):
            raise AgentUnavailable('observer_notice_state_invalid')
        integer(previous[0],0,10**9);integer(previous[1],-1,previous[0]-1)
        if current[0]<previous[0] or current[1]<previous[1]:
            raise AgentUnavailable('observer_notice_cursor_regressed')
        pending=row[2]
        if current!=previous or idle!=bool(row[1]):
            pending=None
            if idle:
                fingerprint=sha(encoded(dict(identity=identity,cursor=current,activity='idle')).encode())
                if db.execute('SELECT 1 FROM claims WHERE fingerprint=?',(fingerprint,)).fetchone() is None:
                    value=dict(schema_version=1,identity=identity,cursor=current,
                        fingerprint=fingerprint,source_born=self.clock(),
                        message='Conversation '+cid+' was observed idle. Open its native terminal for details.')
                    pending=encoded(value)
            # Replace only an unclaimed pending activity sample with the
            # current one. Terminal claims live independently and are retained.
            db.execute('UPDATE sessions SET cursor=?,idle=?,pending=? WHERE cid=?',
                (encoded(current),int(idle),pending,cid))

    def tick(self,outcomes):
        if not isinstance(outcomes,list) or len(outcomes)>128:
            raise AgentUnavailable('observer_notice_sample_budget')
        # Sender serialization remains live across the single external attempt;
        # metadata collection, include and opt-out never wait on provider I/O.
        with FileLock(self.control/'notices.lock'):
            claimed=self._claim(outcomes)
            if isinstance(claimed,dict):
                return claimed
            event,fingerprint,consent=claimed
            try:
                if load_consent(self.runtime)!=consent:
                    raise AgentUnavailable('observer_notice_consent_changed_after_claim')
            except Exception:
                outcome,channels='abandoned',[]
            else:
                try:
                    result=self.notifier.notify(event)
                    outcome=result.status
                    channels=list(getattr(result,'attempted_channels',()))
                except Exception:
                    # The claim remains terminal even if a sender dies after
                    # an external effect but before returning its ACK.
                    outcome,channels='uncertain',None
            persisted=False
            try:
                with database(self.control) as db,db:
                    db.execute('UPDATE claims SET outcome=? WHERE fingerprint=?',(outcome,fingerprint))
                persisted=True
            except (AgentUnavailable,OSError,ValueError,sqlite3.Error):
                pass  # The committed pre-effect claim still prevents replay.
            return dict(status='passive_notice_attempted',attempted=1,outcome=outcome,
                fingerprint=fingerprint,provider_attempted_channels=channels,
                outcome_persisted=persisted,reply_enabled=False)

    def _claim(self,outcomes):
        from .notifications import NotificationEvent
        # Consent and claim are serialized with opt-out. A later opt-out cannot
        # revoke an already-started effect, but prevents all later admissions.
        with FileLock(self.control/'observer.lock'):
            consent=load_consent(self.runtime)
            failures=[]
            with database(self.control) as db:
                for sample in outcomes:
                    if not isinstance(sample,dict) or 'identity' not in sample:
                        continue
                    try:
                        with db:self._observe(db,consent,sample)
                    except (AgentUnavailable,ValueError,TypeError,KeyError,RecursionError):
                        failures.append('sample_refused')
                row=db.execute('SELECT cid,CASE WHEN length(pending)<=16384 THEN pending END '
                    'FROM sessions WHERE pending IS NOT NULL '
                    'ORDER BY checked,cid LIMIT 1').fetchone()
                if row is None:
                    return dict(status='passive_notice_idle',attempted=0,refused=len(failures),reply_enabled=False)
                cid,raw=row
                # Rotate a failed parent before inspecting it. A stale/bad
                # parent cannot monopolize healthy pending activity notices.
                with db:db.execute('UPDATE sessions SET checked=? WHERE cid=?',(self.clock(),cid))
                try:
                    value=json.loads(raw)
                    if not isinstance(value,dict) or set(value)!={'schema_version','identity','cursor','fingerprint','source_born','message'}:
                        raise AgentUnavailable('observer_notice_payload_invalid')
                    if type(value['schema_version']) is not int or value['schema_version']!=1:
                        raise AgentUnavailable('observer_notice_payload_invalid')
                    timestamp(value['source_born'])
                    native=vendor_session(cid,Path(consent['workspace']['path']),database=self.vendor_database,allow_empty=True)
                    if (value['identity']!=session_identity(consent,cid) or cursor(native,cid)!=value['cursor']
                            or not native['idle'] or not 0<=self.clock()-value['source_born']<=72*3600):
                        raise AgentUnavailable('observer_notice_no_longer_current')
                    if (value['fingerprint']!=sha(encoded(dict(identity=value['identity'],cursor=value['cursor'],activity='idle')).encode())
                            or value['message']!='Conversation '+cid+' was observed idle. Open its native terminal for details.'):
                        raise AgentUnavailable('observer_notice_payload_changed')
                except (AgentUnavailable,OSError,ValueError,TypeError,KeyError,sqlite3.Error,RecursionError,OverflowError):
                    with db:db.execute('UPDATE sessions SET pending=NULL WHERE cid=?',(cid,))
                    return dict(status='passive_notice_dropped',attempted=0,reply_enabled=False)
                fingerprint=value['fingerprint']
                event=NotificationEvent(workspace_id=KIND+':'+sha(encoded(value['identity']).encode()),
                    event_type='agy_cli_activity_idle',transition_fingerprint=fingerprint,
                    subject='Antigravity CLI activity changed',message=value['message'],
                    source_born=value['source_born'],source_observer=True)
                digest=sha(encoded(dict(identity=value['identity'],cursor=value['cursor'],message=value['message'])).encode())
                with db:
                    inserted=db.execute('INSERT OR IGNORE INTO claims VALUES(?,?,?,?)',
                        (fingerprint,digest,self.clock(),'claimed')).rowcount
                    db.execute('UPDATE sessions SET pending=NULL WHERE cid=?',(cid,))
                if not inserted:
                    return dict(status='passive_notice_already_claimed',attempted=0,reply_enabled=False)
                return event,fingerprint,consent
