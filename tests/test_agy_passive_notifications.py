"""No inference/tickets/replay; current activity and indexed one-shot notices."""
import json
import os
import sqlite3
import sys
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from types import SimpleNamespace

import pytest

from test_agy_observation import setup, add
from codex_watchdog import agy_observation as observer_module, agy_passive_notifications as module
from codex_watchdog.agent_dispatch import AgentUnavailable


@pytest.fixture
def rig(setup,monkeypatch):
    runtime,root,vendor,owner=setup
    monkeypatch.setattr(module,'private_path',lambda _:True)
    events=[]
    notifier=SimpleNamespace(notify=lambda event:events.append(event) or SimpleNamespace(status='sent'))
    observer=observer_module.PassiveObserver(runtime,vendor_database=vendor)
    notices=module.ActivityNotices(runtime,notifier,vendor_database=vendor)
    def tick():return notices.tick(observer.tick()['outcomes'])
    def advance(cid,*,count=3,idle=True):
        with sqlite3.connect(vendor) as db:
            db.execute('UPDATE conversation_summaries SET step_count=?,last_user_input_step_index=1,'
                'status=?,not_fully_idle=? WHERE conversation_id=?',
                (count,'CASCADE_RUN_STATUS_IDLE' if idle else 'CASCADE_RUN_STATUS_RUNNING',int(not idle),cid))
    return SimpleNamespace(runtime=runtime,root=root,vendor=vendor,events=events,notices=notices,
        observer=observer,tick=tick,advance=advance,notifier=notifier)


def test_initial_baseline_and_model_only_changes_do_not_notify_or_read_history(rig):
    cid=add(rig.vendor,rig.root,count=100)
    assert rig.tick()['attempted']==0
    with sqlite3.connect(rig.vendor) as db:db.execute('UPDATE conversation_summaries SET model=NULL WHERE conversation_id=?',(cid,))
    assert rig.tick()['attempted']==0 and not rig.events


def test_changed_unknown_model_activity_notifies_once_without_a_native_target(rig):
    cid=add(rig.vendor,rig.root,model=None);rig.tick()
    rig.advance(cid);assert rig.tick()['attempted']==1
    event=rig.events[0]
    assert event.source_observer and event.relay_target is None and event.source_thread_id is None
    assert event.provider_filter is None and event.ticket_created_at is None
    assert cid in event.message and 'PRIVATE' not in event.message and 'completed' not in event.message
    assert not rig.tick()['attempted'] and len(rig.events)==1
    restarted=module.ActivityNotices(rig.runtime,rig.notifier,vendor_database=rig.vendor)
    assert not restarted.tick(rig.observer.tick()['outcomes'])['attempted']


def test_busy_then_idle_is_activity_evidence_without_a_model_completion_claim(rig):
    cid=add(rig.vendor,rig.root);rig.tick()
    rig.advance(cid,count=2,idle=False);assert not rig.tick()['attempted']
    rig.advance(cid,count=2);assert rig.tick()['attempted']==1
    rig.advance(cid,count=2,idle=False);rig.tick();rig.advance(cid,count=2)
    assert rig.tick()['attempted']==0  # Same stable idle effect, even after a later busy sample.


def test_sender_failure_is_terminal_but_a_later_independent_cursor_still_notifies(rig):
    cid=add(rig.vendor,rig.root);rig.tick();rig.advance(cid)
    calls=[]
    def unknown(event):calls.append(event);raise OSError('lost ACK')
    rig.notifier.notify=unknown
    assert rig.tick()['outcome']=='uncertain'
    assert not rig.tick()['attempted'] and len(calls)==1
    rig.advance(cid,count=4)
    assert rig.tick()['attempted']==1 and len(calls)==2


def test_crash_left_claim_is_never_replayed_and_does_not_block_other_sessions(rig):
    bad,good=add(rig.vendor,rig.root),add(rig.vendor,rig.root)
    rig.tick();rig.advance(bad)
    def crash(event):raise SystemExit('crash after durable claim')
    rig.notifier.notify=crash
    with pytest.raises(SystemExit):rig.tick()
    rig.notifier.notify=lambda event:rig.events.append(event) or SimpleNamespace(status='sent')
    rig.advance(good)
    assert rig.tick()['attempted']==1 and good in rig.events[-1].message
    assert not rig.tick()['attempted']
    with module.database(rig.notices.control) as db:
        assert db.execute("SELECT count(*) FROM claims WHERE outcome='claimed'").fetchone()[0]==1


def test_many_sessions_make_fair_one_attempt_progress_and_a_bad_parent_drops_locally(rig):
    ids=[add(rig.vendor,rig.root) for _ in range(6)]
    rig.tick()
    for cid in ids:rig.advance(cid)
    first=rig.tick();assert first['attempted']==1
    pending=[]
    with module.database(rig.notices.control) as db:
        pending=[row[0] for row in db.execute('SELECT cid FROM sessions WHERE pending IS NOT NULL ORDER BY checked,cid')]
    with sqlite3.connect(rig.vendor) as db:db.execute('UPDATE conversation_summaries SET killed=1 WHERE conversation_id=?',(pending[0],))
    outcomes=[rig.tick() for _ in range(7)]
    assert any(value['status']=='passive_notice_dropped' for value in outcomes)
    notified={cid for cid in ids if any(cid in event.message for event in rig.events)}
    assert notified==set(ids)-{pending[0]}
    assert all(value['attempted']<=1 for value in outcomes)


@pytest.mark.parametrize('fault',['payload','identity','oversized','stale','busy'])
def test_pending_notice_is_rechecked_before_claim_or_send(rig,fault):
    ids=[add(rig.vendor,rig.root) for _ in range(2)]
    rig.tick()
    for cid in ids:rig.advance(cid)
    rig.tick();rig.events.clear()
    with module.database(rig.notices.control) as db,db:
        cid,raw=db.execute('SELECT cid,pending FROM sessions WHERE pending IS NOT NULL').fetchone()
        value=json.loads(raw)
        if fault=='payload':value['message']='PRIVATE forged response'
        elif fault=='identity':value['identity']['generation']='00000000-0000-4000-8000-000000000000'
        elif fault=='stale':value['source_born']-=72*3600+1
        if fault=='oversized':raw='x'*16385
        else:raw=json.dumps(value)
        db.execute('UPDATE sessions SET pending=? WHERE cid=?',(raw,cid))
    if fault=='busy':rig.advance(cid,count=4,idle=False)
    result=rig.notices.tick([])
    assert result['attempted']==0 and not rig.events
    with module.database(rig.notices.control) as db:
        assert db.execute('SELECT count(*) FROM claims').fetchone()[0]==1


def test_optout_blocks_notices_and_keeps_claims_and_old_state(rig):
    cid=add(rig.vendor,rig.root);rig.tick();rig.advance(cid);rig.tick()
    observer_module.disable(rig.runtime)
    with pytest.raises(AgentUnavailable):rig.notices.tick([])
    assert len(rig.events)==1
    with module.database(rig.notices.control) as db:assert db.execute('SELECT count(*) FROM claims').fetchone()[0]==1


def test_indexed_work_does_not_grow_with_historical_claims(rig):
    cid=add(rig.vendor,rig.root);rig.tick()
    with module.database(rig.notices.control) as db,db:
        db.executemany('INSERT INTO claims VALUES(?,?,?,?)',[(str(n),'fixture',0,'uncertain') for n in range(10000)])
        claim_plan=db.execute('EXPLAIN QUERY PLAN SELECT outcome FROM claims WHERE fingerprint=?',('old',)).fetchall()
        pending_plan=db.execute('EXPLAIN QUERY PLAN SELECT cid,pending FROM sessions WHERE pending IS NOT NULL ORDER BY checked,cid LIMIT 1').fetchall()
    assert len(claim_plan)==1 and 'SEARCH' in claim_plan[0][-1] and 'INDEX' in claim_plan[0][-1]
    assert len(pending_plan)==1 and 'notice_pending_rotation' in pending_plan[0][-1] and 'TEMP B-TREE' not in pending_plan[0][-1]
    rig.advance(cid)
    assert rig.tick()['attempted']==1


def test_unknown_existing_state_is_preserved_instead_of_implicitly_migrated(rig):
    path=rig.notices.control/'activity-notifications.sqlite3'
    with sqlite3.connect(path) as db:db.execute('CREATE TABLE unknown_owner(value TEXT)')
    before=path.read_bytes()
    with pytest.raises(AgentUnavailable,match='unknown_notice_state_preserved'):rig.tick()
    assert path.read_bytes()==before


def test_real_notification_sender_uses_observer_receipts_with_no_reply_ticket(rig,monkeypatch):
    import socket
    from codex_watchdog.notifications import EnvironmentNotifier,NotificationConfig
    monkeypatch.setattr(socket,'create_connection',lambda *a,**k:pytest.fail('fixture reached real network'))
    posts=[]
    def post(token,method,payload,timeout):
        posts.append(payload)
        return dict(channel=payload['channel'],ts='1796376000.000001')
    real=EnvironmentNotifier(rig.runtime,NotificationConfig(slack_bot_token='xox'+'b-fixture',
        slack_channel_id='C12345678'),slack_api_post=post)
    rig.notices.notifier=real
    cid=add(rig.vendor,rig.root);rig.tick();rig.advance(cid)
    result=rig.tick()
    assert result['attempted']==1 and result['outcome']=='sent' and len(posts)==1
    assert cid in posts[0]['text'] and 'Reply' not in posts[0]['text']
    assert 'thread_ts' not in posts[0]
    assert not rig.tick()['attempted'] and len(posts)==1
    with sqlite3.connect(rig.runtime/'notifications/dual-deliveries.sqlite3') as db:
        # The engine's observer subject is not a native UUID/reply route.
        rows=db.execute('SELECT thread_id FROM retention').fetchall()
        assert len(rows)==1 and rows[0][0].startswith('observer:')


def test_cli_notify_option_is_opt_in_and_preserves_metadata_on_sender_state_failure(rig,monkeypatch,capsys):
    from codex_watchdog.cli import main
    from codex_watchdog.notifications import NotificationConfig
    monkeypatch.setattr(observer_module,'PassiveObserver',lambda _:rig.observer)
    monkeypatch.setattr(NotificationConfig,'from_environment',lambda:NotificationConfig(timeout_seconds=60))
    def unavailable(*args,**kwargs):raise AgentUnavailable('fixture-notice-state-unavailable')
    monkeypatch.setattr(module.ActivityNotices,'tick',unavailable)
    cid=add(rig.vendor,rig.root)
    assert main(['--runtime',str(rig.runtime),'agy-observe-run','--once','--notify'])==0
    value=json.loads(capsys.readouterr().out)
    assert value['status']=='passive_observation' and value['notifications']['status']=='refused'
    assert value['outcomes'][0]['identity']['conversation_id']==cid
    assert main(['--runtime',str(rig.runtime),'agy-observe-run','--once'])==0
    assert 'notifications' not in json.loads(capsys.readouterr().out)


def test_notice_schema_initialization_rolls_back_ddl_on_crash_and_recovers_empty_file(rig,monkeypatch):
    actual=module.sqlite3.connect
    class CrashConnection(sqlite3.Connection):
        def execute(self,statement,*args):
            if statement=='PRAGMA user_version=1':raise OSError('crash before schema version commit')
            return super().execute(statement,*args)
    monkeypatch.setattr(module.sqlite3,'connect',lambda *a,**k:actual(*a,factory=CrashConnection,**k))
    with pytest.raises(OSError):
        with module.database(rig.notices.control):pass
    monkeypatch.setattr(module.sqlite3,'connect',actual)
    with sqlite3.connect(rig.notices.control/'activity-notifications.sqlite3') as db:
        assert db.execute('PRAGMA user_version').fetchone()[0]==0
        assert not db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
    assert rig.tick()['attempted']==0


def test_missing_notice_index_refuses_without_hot_path_history_repair(rig):
    cid=add(rig.vendor,rig.root);rig.tick()
    path=rig.notices.control/'activity-notifications.sqlite3'
    with sqlite3.connect(path) as db:db.execute('DROP INDEX notice_pending_rotation')
    before=path.read_bytes()
    with pytest.raises(AgentUnavailable,match='notice_index_unavailable'):rig.tick()
    assert path.read_bytes()==before


@pytest.mark.parametrize('table',['sessions','claims'])
def test_matching_column_names_without_required_primary_key_are_not_accepted(rig,table):
    path=rig.notices.control/'activity-notifications.sqlite3'
    with module.database(rig.notices.control):pass
    with sqlite3.connect(path) as db:
        db.execute('DROP TABLE '+table)
        if table=='sessions':
            db.execute('CREATE TABLE sessions(cid TEXT,cursor TEXT NOT NULL,idle INTEGER NOT NULL,pending TEXT,checked REAL NOT NULL)')
            db.execute('CREATE INDEX notice_pending_rotation ON sessions(checked,cid) WHERE pending IS NOT NULL')
        else:
            db.execute('CREATE TABLE claims(fingerprint TEXT,payload_sha256 TEXT NOT NULL,claimed REAL NOT NULL,outcome TEXT NOT NULL)')
    before=path.read_bytes()
    with pytest.raises(AgentUnavailable,match='unknown_notice_state_preserved'):rig.tick()
    assert path.read_bytes()==before and not rig.events


def test_new_notice_database_is_exclusively_created_with_private_mode(rig,monkeypatch):
    actual=module.os.open;calls=[]
    def opened(path,flags,mode=0o777):
        if str(path).endswith('activity-notifications.sqlite3'):calls.append((flags,mode))
        return actual(path,flags,mode)
    monkeypatch.setattr(module.os,'open',opened)
    rig.tick();rig.tick()
    assert len(calls)==1 and calls[0][0]&os.O_EXCL and calls[0][1]==0o600


def test_slow_provider_does_not_lock_metadata_include_or_optout(rig):
    cid=add(rig.vendor,rig.root);rig.tick();rig.advance(cid)
    entered,release=Event(),Event()
    def slow(event):
        entered.set()
        assert release.wait(5),'test did not release blocked fake provider'
        return SimpleNamespace(status='sent')
    rig.notifier.notify=slow
    with ThreadPoolExecutor(max_workers=2) as workers:
        pending=workers.submit(rig.tick)
        try:
            assert entered.wait(3)
            # The notifier is still blocked. These operations must complete
            # under the actual observer lock instead of waiting for network.
            assert rig.observer.tick()['status']=='passive_observation'
            assert rig.observer.include(cid)['identity']['conversation_id']==cid
            assert observer_module.disable(rig.runtime)['status']=='passive_observation_disabled'
        finally:
            release.set()
        assert pending.result(timeout=3)['outcome']=='sent'
    with pytest.raises(AgentUnavailable):rig.notices.tick([])


def test_already_claimed_idle_flap_does_not_delay_new_healthy_notice(rig):
    bad,good=add(rig.vendor,rig.root),add(rig.vendor,rig.root)
    rig.tick();rig.advance(bad);rig.tick();rig.events.clear()
    rig.advance(bad,idle=False);rig.tick()
    rig.advance(bad);rig.advance(good)
    result=rig.tick()
    assert result['attempted']==1 and good in rig.events[0].message
    assert len(rig.events)==1


@pytest.mark.skipif(sys.platform=='win32',reason='Native POSIX umask/mode acceptance runs on Mac/Linux')
def test_native_posix_umask_0002_still_creates_owner_only_notice_state(tmp_path):
    import subprocess
    # Change the umask only in our own short-lived child; never the shared host.
    code='''import os,stat,sys
from pathlib import Path
sys.path.insert(0,sys.argv[2])
from codex_watchdog.agy_passive_notifications import database
control=Path(sys.argv[1]);control.mkdir(mode=0o700);os.umask(0o002)
with database(control):pass
with database(control):pass
assert stat.S_IMODE((control/'activity-notifications.sqlite3').stat().st_mode)==0o600
'''
    from pathlib import Path
    result=subprocess.run([sys.executable,'-I','-B','-c',code,str(tmp_path/'control'),str(Path(module.__file__).parents[1])],
        stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=10)
    assert result.returncode==0 and not result.stderr


def test_notice_database_never_creates_under_untrusted_control(rig,monkeypatch):
    monkeypatch.setattr(module,'private_path',lambda path:path!=rig.notices.control)
    with pytest.raises(AgentUnavailable,match='control_untrusted'):rig.tick()
    assert not (rig.notices.control/'activity-notifications.sqlite3').exists()


def test_optout_after_claim_before_notifier_abandons_without_replay(rig,monkeypatch):
    cid=add(rig.vendor,rig.root);rig.tick();rig.advance(cid)
    actual=rig.notices._claim
    def disabled(outcomes):
        result=actual(outcomes)
        observer_module.disable(rig.runtime)
        return result
    monkeypatch.setattr(rig.notices,'_claim',disabled)
    result=rig.tick()
    assert result['outcome']=='abandoned' and result['provider_attempted_channels']==[] and not rig.events
    observer_module.enable(rig.runtime,rig.root,'fixture-authority',database_path=rig.vendor)
    monkeypatch.setattr(rig.notices,'_claim',actual)
    assert rig.tick()['attempted']==0


def test_full_notice_tick_has_bounded_sql_work_with_100k_claims(rig,monkeypatch,record_property):
    cid=add(rig.vendor,rig.root);rig.tick()
    actual=sqlite3.connect;used=[0];measurements=[]
    class CountedConnection(sqlite3.Connection):
        def __init__(self,*args,**kwargs):
            super().__init__(*args,**kwargs)
            def count():used[0]+=1;return 0
            self.set_progress_handler(count,1)
    def connected(path,*args,**kwargs):
        if 'activity-notifications.sqlite3' in str(path):kwargs['factory']=CountedConnection
        return actual(path,*args,**kwargs)
    monkeypatch.setattr(module.sqlite3,'connect',connected)
    for start,count,cursor_count in ((0,10000,3),(10000,90000,4)):
        with actual(rig.notices.control/'activity-notifications.sqlite3') as db:
            db.executemany('INSERT INTO claims VALUES(?,?,?,?)',[(str(n),'fixture',0,'uncertain') for n in range(start,start+count)])
        rig.advance(cid,count=cursor_count);used[0]=0
        assert rig.tick()['attempted']==1
        measurements.append(dict(history_claims=start+count,notice_database_vm_steps=used[0]))
    assert all(item['notice_database_vm_steps']<2000 for item in measurements)
    assert abs(measurements[0]['notice_database_vm_steps']-measurements[1]['notice_database_vm_steps'])<100
    record_property('full_notice_tick_work',json.dumps(measurements))


@pytest.mark.parametrize('measurement_state',['cold','warmed'])
def test_claim_and_pending_lookup_vm_work_stays_constant_as_history_grows(rig,record_property,measurement_state):
    cid=add(rig.vendor,rig.root);rig.tick()
    steps=[];plans=[]
    for start,count in ((0,10000),(10000,90000)):
        with module.database(rig.notices.control) as db:
            with db:db.executemany('INSERT INTO claims VALUES(?,?,?,?)',
                [(str(n),'fixture',0,'uncertain') for n in range(start,start+count)])
        # Each history size gets a fresh connection and the same number of
        # prior uses. SQLite3.53.1 executes an extra first-use branch for the
        # pending query; comparing a cold sample with a warm one is invalid.
        with module.database(rig.notices.control) as db:
            if measurement_state=='warmed':
                db.execute('SELECT outcome FROM claims WHERE fingerprint=?',('missing',)).fetchone()
                db.execute('SELECT cid,pending FROM sessions WHERE pending IS NOT NULL ORDER BY checked,cid LIMIT 1').fetchone()
            used=[0]
            def progress():used[0]+=1;return 0
            db.set_progress_handler(progress,1)
            db.execute('SELECT outcome FROM claims WHERE fingerprint=?',('missing',)).fetchone()
            db.execute('SELECT cid,pending FROM sessions WHERE pending IS NOT NULL ORDER BY checked,cid LIMIT 1').fetchone()
            db.set_progress_handler(None,0)
            steps.append(used[0])
            plans.append(dict(history_claims=start+count,measurement_state=measurement_state,vm_steps=used[0],
                claim=db.execute('EXPLAIN QUERY PLAN SELECT outcome FROM claims WHERE fingerprint=?',('missing',)).fetchall(),
                pending=db.execute('EXPLAIN QUERY PLAN SELECT cid,pending FROM sessions WHERE pending IS NOT NULL ORDER BY checked,cid LIMIT 1').fetchall()))
    # Preserve evidence even when a platform's bound or equality check fails.
    record_property('bounded_notice_lookup_evidence',json.dumps(plans))
    assert steps[0]==steps[1] and all(step<100 for step in steps)
    assert all(len(item['claim'])==1 and 'SEARCH' in item['claim'][0][-1]
        and 'sqlite_autoindex_claims_1' in item['claim'][0][-1] for item in plans)
    assert all(len(item['pending'])==1 and 'notice_pending_rotation' in item['pending'][0][-1]
        and 'TEMP B-TREE' not in item['pending'][0][-1] for item in plans)
