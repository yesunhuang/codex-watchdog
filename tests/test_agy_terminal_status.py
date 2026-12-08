import json
from types import SimpleNamespace

import pytest

from codex_watchdog import agy_catalog, agy_local_route, agy_workspace
from codex_watchdog.agent_dispatch import AgentUnavailable
from codex_watchdog.agy_terminal_status import notify_terminal_failure
from codex_watchdog.session_routes import SessionRoutes
from test_agy_headless import backend, synthetic_native_platform_boundary


@pytest.fixture
def failed(backend, monkeypatch):
    from codex_watchdog import agy_terminal_status
    monkeypatch.setattr(agy_terminal_status,'private_path',lambda path:True)
    backend.binding['tool_tier'] = 'fixture-reviewed-coding'
    monkeypatch.setattr(backend, '_check_paths', lambda: None)  # Synthetic grant; real drift is covered separately.
    monkeypatch.setattr(agy_workspace, 'require_native_acceptance', lambda b: None)
    owner = dict(target=backend.target.to_dict(), worker_epoch='current-owner')
    monkeypatch.setattr(agy_catalog, 'worker_owner', lambda b: owner.copy())
    monkeypatch.setattr(SessionRoutes, 'destination', lambda self, target: 'C0PRIVATE01')
    monkeypatch.setattr(agy_local_route, 'provider_context', lambda *a, **k: dict(scope='C0DEFAULT00', channel='C0PRIVATE01'))
    backend.queue.enqueue('failed-input', 'PRIVATE PROMPT SENTINEL', 'git', oid='a'*40)
    work = backend.queue.take()
    result = dict(outcome='uncertain', reason='native_join_stream_unverified',
        target=backend.target.to_dict(), input_id=work['input_id'], payload_sha256=work['payload_sha256'],
        completed_at=1796610000.0, response='Actual retained answer. epsilon=0.1', stderr='PRIVATE DIAGNOSTIC SENTINEL')
    backend.queue.finish(work, result)
    events = []
    notifier = SimpleNamespace(config=SimpleNamespace(slack_channel_id='C0DEFAULT00',interactive_transport='slack'),
        notify=lambda e: (events.append(e) or SimpleNamespace(to_dict=lambda: dict(status='sent'))))
    return SimpleNamespace(b=backend, seq=work['seq'], events=events, notifier=notifier)


def test_failure_status_uses_canonical_target_once_without_replaying_native_or_result(failed):
    f=failed
    f.b.native.run=lambda *a,**k: pytest.fail('status must never invoke native')
    with f.b.queue.transaction() as db: before=db.execute('SELECT * FROM work').fetchall()
    assert notify_terminal_failure(f.b,f.seq,f.notifier)['status']=='sent'
    assert notify_terminal_failure(f.b,f.seq,f.notifier)['status']=='duplicate'
    with f.b.queue.transaction() as db: assert db.execute('SELECT * FROM work').fetchall()==before
    assert len(f.events)==1
    e=f.events[0]
    assert e.relay_target==f.b.target and e.event_type=='agy_headless_result' and e.provider_filter is None
    assert 'UNVERIFIED / PARTIAL' in e.message and 'parse_uncertain' in e.message
    assert 'SENTINEL' not in e.message and 'PRIVATE PROMPT' not in e.message
    assert 'Actual retained answer. epsilon=0.1' in e.message


@pytest.mark.parametrize('stage',['route','authentication','owner_changed'])
def test_unverified_current_route_or_owner_never_sends(failed,monkeypatch,stage):
    f=failed
    if stage=='route':monkeypatch.setattr(SessionRoutes,'destination',lambda *a:None)
    if stage=='authentication':
        def reject(*a,**k):raise AgentUnavailable('headless_slack_existing_membership_unverified')
        monkeypatch.setattr(agy_local_route,'provider_context',reject)
    if stage=='owner_changed':
        owners=iter([dict(worker_epoch='one'),dict(worker_epoch='two')])
        monkeypatch.setattr(agy_catalog,'worker_owner',lambda b:next(owners))
    assert notify_terminal_failure(f.b,f.seq,f.notifier)['status']=='withheld'
    assert not f.events and not list((f.b.directory/'notifications').glob('failure-*.claim.json'))


def test_crash_left_sender_claim_is_terminal_and_no_diagnostic_escapes(failed):
    f=failed
    def fail(event):raise RuntimeError('PRIVATE DIAGNOSTIC SENTINEL')
    f.notifier.notify=fail
    receipt=notify_terminal_failure(f.b,f.seq,f.notifier)
    assert receipt==dict(status='delivery_failed',error_type='RuntimeError',automatic_retry=False)
    assert notify_terminal_failure(f.b,f.seq,f.notifier)['status']=='duplicate'


def test_failure_receipt_must_match_exact_target(failed):
    f=failed
    with f.b.queue.transaction() as db:
        row=db.execute('SELECT receipt FROM work WHERE seq=?',(f.seq,)).fetchone()
        result=json.loads(row[0]);result['target']['owner_generation']='wrong'
        db.execute('UPDATE work SET receipt=? WHERE seq=?',(json.dumps(result),f.seq))
    with pytest.raises(AgentUnavailable,match='receipt_identity_changed'):
        notify_terminal_failure(f.b,f.seq,f.notifier)
    assert not f.events


def test_unknown_reason_is_redacted_and_lookup_is_indexed(failed):
    f=failed
    with f.b.queue.transaction() as db:
        row=db.execute('SELECT receipt FROM work WHERE seq=?',(f.seq,)).fetchone()
        result=json.loads(row[0]);result['reason']='PRIVATE DIAGNOSTIC SENTINEL'
        db.execute('UPDATE work SET receipt=? WHERE seq=?',(json.dumps(result),f.seq))
        plan=db.execute('EXPLAIN QUERY PLAN SELECT receipt FROM work WHERE seq=?',(f.seq,)).fetchall()
    assert len(plan)==1 and 'SEARCH' in plan[0][-1] and 'PRIMARY KEY' in plan[0][-1]
    assert notify_terminal_failure(f.b,f.seq,f.notifier)['status']=='sent'
    assert 'parse_uncertain' in f.events[0].message and 'SENTINEL' not in f.events[0].message


def test_execution_preflight_is_not_an_output_delivery_gate(failed):
    f=failed
    f.b.native.preflight=lambda:pytest.fail('output delivery must not requalify native execution')
    assert notify_terminal_failure(f.b,f.seq,f.notifier)['status']=='sent'


@pytest.fixture
def workspace_failure(failed,monkeypatch):
    from codex_watchdog import antigravity_windows
    from codex_watchdog.agy_native import sha
    f=failed
    # Synthetic sealed consent/provider identities; no real ACL or provider IO.
    monkeypatch.setattr(antigravity_windows,'private_path',lambda path:True)
    control=f.b.runtime.parent/'workspace-control';control.mkdir()
    initial=dict(team_id='T0TEST0001',bot_user_id='U0BOT0001',scope='C0DEFAULT00',
        channel='C0ORIGINAL1',human_ids=['UOWNER001','UOWNER002'])
    raw=json.dumps(dict(owner=f.b.binding['owner'],provider=initial)).encode()
    (control/'consent.json').write_bytes(raw)
    f.b.binding['workspace_auto_acceptance']=dict(control=str(control),consent_sha256=sha(raw))
    current=dict(initial,channel='C0PRIVATE01')
    def authenticated(runtime,channel,*,require_private):
        assert runtime==f.b.runtime and channel=='C0PRIVATE01' and require_private is True
        return current.copy()
    monkeypatch.setattr(agy_local_route,'provider_context',authenticated)
    return SimpleNamespace(f=f,initial=initial,current=current)


def test_human_rebound_workspace_route_keeps_sealed_provider_and_delivers_once(workspace_failure):
    case=workspace_failure;f=case.f
    assert case.initial['channel']!=case.current['channel']
    with f.b.queue.transaction() as db:before=db.execute('SELECT * FROM work').fetchall()
    assert notify_terminal_failure(f.b,f.seq,f.notifier)['status']=='sent'
    assert notify_terminal_failure(f.b,f.seq,f.notifier)['status']=='duplicate'
    assert len(f.events)==1 and f.events[0].relay_target==f.b.target
    with f.b.queue.transaction() as db:assert db.execute('SELECT * FROM work').fetchall()==before


@pytest.mark.parametrize('field',['team_id','bot_user_id','scope','human_ids','channel'])
def test_workspace_route_rebind_does_not_relax_provider_identity(workspace_failure,field):
    case=workspace_failure;f=case.f
    case.current[field]=['UFOREIGN01'] if field=='human_ids' else 'FOREIGN'
    result=notify_terminal_failure(f.b,f.seq,f.notifier)
    assert result['status']=='withheld' and result['reason']=='headless_slack_workspace_authorized_provider_changed'
    assert not f.events and not list((f.b.directory/'notifications').glob('*.claim.json'))


@pytest.mark.parametrize('change',['missing','changed_after_authentication'])
def test_workspace_rebound_route_still_refuses_missing_or_concurrent_destination(workspace_failure,monkeypatch,change):
    f=workspace_failure.f
    if change=='missing':
        monkeypatch.setattr(SessionRoutes,'destination',lambda *a:None)
    else:
        channels=iter(['C0PRIVATE01','C0PRIVATE02'])
        monkeypatch.setattr(SessionRoutes,'destination',lambda *a:next(channels))
    result=notify_terminal_failure(f.b,f.seq,f.notifier)
    assert result['status']=='withheld'
    assert result['reason']==('headless_failure_authorized_route_required' if change=='missing' else 'headless_failure_current_route_changed')
    assert not f.events and not list((f.b.directory/'notifications').glob('*.claim.json'))


@pytest.mark.parametrize('change',['none','content','process','session'])
def test_explicit_retained_capture_is_bound_to_the_original_attempt(failed,change):
    from codex_watchdog.agy_native import sha
    f=failed;sid=f.b.target.thread_id
    stdout=('\n'.join(json.dumps(x) for x in [
        dict(event='init',conversation_id=sid,init=dict(model='gemini-4-neon-high')),
        dict(event='step_update',step_update=dict(conversation_id=sid,step_type='user_input',step_index=1)),
        dict(event='step_update',step_update=dict(conversation_id=sid,step_type='agent_response',step_index=2,text='Actual retained current-turn progress.')),
    ])+'\n').encode()
    stderr=b'print_timeout';process=dict(pid=123,birth='original')
    with f.b.queue.transaction() as db:
        result=json.loads(db.execute('SELECT receipt FROM work WHERE seq=?',(f.seq,)).fetchone()[0])
        result.pop('response');result.update(stdout_sha256=sha(stdout),stderr_sha256=sha(stderr),native_process=process,returncode=0)
        db.execute('UPDATE work SET receipt=? WHERE seq=?',(json.dumps(result),f.seq))
    directory=f.b.directory/'diagnostic-captures';directory.mkdir()
    capture=dict(stdout=stdout.decode()+('unreadable trailing stream frame' if change=='content' else ''),stderr=stderr.decode(),native_process=process,returncode=0)
    if change=='process':capture['native_process']=dict(pid=123,birth='another-process')
    if change=='session':capture['stdout']=capture['stdout'].replace(sid,'00000000-0000-4000-8000-000000000001')
    (directory/(sha(result['input_id'].encode())+'.json')).write_text(json.dumps(capture),encoding='utf8')
    f.b.native._stdout_limit=lambda:262144
    assert notify_terminal_failure(f.b,f.seq,f.notifier)['status']=='sent'
    body=f.events[0].message
    assert 'UNVERIFIED / PARTIAL' in body
    if change in ('process','session'):
        assert 'Actual retained current-turn progress.' not in body
        if change=='process':assert 'capture_unverified' in body
    else:
        # Historical output digests do not silence recoverable, warning-marked text.
        assert 'Actual retained current-turn progress.' in body and 'print_timeout' in body


def test_capture_reader_uses_bounded_chunks_beyond_legacy_state_limit(failed,tmp_path):
    from codex_watchdog.agy_terminal_status import _read_capture
    path=tmp_path/'capture.json'
    path.write_text(json.dumps(dict(stdout='x'*400000)),encoding='utf8')
    assert _read_capture(path)==dict(stdout='x'*400000)


def test_explicit_failure_command_selects_one_sequence_without_native_work(failed,monkeypatch):
    from codex_watchdog import agy_commands, agy_automanage
    from codex_watchdog.cli import build_parser
    f=failed
    monkeypatch.setattr(agy_commands,'HeadlessBackend',lambda runtime:f.b)
    monkeypatch.setattr(agy_automanage,'_canonical_notifier',lambda b:f.notifier)
    f.b.native.run=lambda *a,**k:pytest.fail('status command must never invoke native')
    args=build_parser().parse_args(['--runtime',str(f.b.runtime),'agy-headless-notify-failure','--seq',str(f.seq)])
    assert agy_commands.run(args)==0 and len(f.events)==1
    assert agy_commands.run(args)==0 and len(f.events)==1
