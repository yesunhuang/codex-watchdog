import json
import uuid
from types import SimpleNamespace

import pytest

from codex_watchdog import agy_handoff as handoff
from codex_watchdog.agent_dispatch import AgentUnavailable
from test_agy_headless import backend


def test_interactive_return_keeps_original_uuid_and_native_preferences(backend,monkeypatch):
    monkeypatch.setattr(backend.native,'session_policy',lambda:pytest.fail('native permission overlay consulted'))
    monkeypatch.setattr(backend.native,'extra_cli_args',lambda:pytest.fail('stored model/effort overrode native peer'))
    assert handoff.interactive_argv(backend)==[
        backend.binding['executable'],'--conversation',backend.target.thread_id]


@pytest.mark.parametrize('probe', ['absent', 'live', 'denied'])
def test_posix_missing_birth_metadata_requires_positive_absence(monkeypatch, probe):
    from codex_watchdog.native_inflight import NativeInflightError
    expected = dict(pid=12345, birth='darwin:123:456')
    def identity(pid):
        assert pid == expected['pid']
        raise NativeInflightError('observed_writer_process_unavailable')
    calls = []
    def existence(pid, signal):
        calls.append((pid, signal))
        if probe == 'absent': raise ProcessLookupError()
        if probe == 'denied': raise PermissionError()
    monkeypatch.setattr(handoff, 'process_identity', identity)
    monkeypatch.setattr(handoff, 'os', SimpleNamespace(name='posix', kill=existence))
    if probe == 'absent':
        assert handoff._same_process(expected) is False
    else:
        with pytest.raises(NativeInflightError): handoff._same_process(expected)
    assert calls == [(12345, 0)]


def test_ready_handoff_returns_after_posix_worker_exit_without_taking_queue(backend, controls, monkeypatch):
    from codex_watchdog.native_inflight import NativeInflightError
    with backend.own_worker():
        start_handoff(backend, controls); handoff.advance(backend)
    backend.queue.enqueue('waiting-after-exit', 'pending', 'slack_reply')
    with backend.own_worker():
        def missing(pid): raise NativeInflightError('observed_writer_process_unavailable')
        def absent(pid, signal):
            assert signal == 0
            raise ProcessLookupError()
        monkeypatch.setattr(handoff, 'process_identity', missing)
        monkeypatch.setattr(handoff, 'os', SimpleNamespace(name='posix', kill=absent))
        assert handoff.give_back(backend, worker_epoch=backend.worker['worker_epoch'],
            request_id=controls.request_id)['phase'] == 'returned'
        assert backend.queue.summary() == {'queued': 1}


@pytest.fixture
def controls(backend,monkeypatch):
    monkeypatch.setattr(handoff,'worker_owner',lambda value:value.worker)
    monkeypatch.setattr(handoff,'busy',lambda session:False)
    monkeypatch.setattr(handoff,'vendor_session',lambda session,cwd:dict(conversation_id=session,
        native_cwd=str(cwd),step_count=4,last_user_step_index=1,idle=True))
    return SimpleNamespace(request_id=str(uuid.uuid4()))


def start_handoff(backend,controls):
    return handoff.request(backend,worker_epoch=backend.worker['worker_epoch'],request_id=controls.request_id)


def test_requested_handoff_preserves_fifo_and_admits_new_slack_without_native_execution(backend,controls):
    backend.queue.enqueue('before','before','slack_reply')
    with backend.own_worker():
        assert start_handoff(backend,controls)['phase']=='requested'
        backend.native.preflight=lambda:pytest.fail('paused ingress must not execute native preflight')
        with backend.admission_guard(backend.target):
            backend.dispatch_target(backend.target,'during','during','slack_reply')
        assert backend.work_once(SimpleNamespace())==dict(status='handoff_paused')
        assert backend.queue.summary()=={'queued':2}
        assert handoff.advance(backend)['phase']=='ready'
        backend.native.preflight=lambda:None
        assert handoff.give_back(backend,worker_epoch=backend.worker['worker_epoch'],
            request_id=controls.request_id)['phase']=='returned'
        assert backend.queue.take()['input_id']=='before'
        assert backend.queue.take()['input_id']=='during'


def test_native_claim_gap_and_live_child_do_not_become_attachable(backend,controls):
    with backend.own_worker():
        start_handoff(backend,controls)
        backend.busy=True
        assert handoff.advance(backend)['phase']=='requested'
        backend.busy=False
        backend._current_child_busy=lambda:True
        assert handoff.advance(backend)['phase']=='requested'
        assert backend.queue.summary()=={}


def test_live_interactive_writer_refuses_return_without_dropping_new_queue(backend,controls,monkeypatch):
    with backend.own_worker():
        start_handoff(backend,controls);handoff.advance(backend)
        backend.queue.enqueue('held','pending','slack_reply')
        monkeypatch.setattr(handoff,'busy',lambda session:True)
        with pytest.raises(AgentUnavailable,match='interactive_session_still_open'):
            handoff.give_back(backend,worker_epoch=backend.worker['worker_epoch'],request_id=controls.request_id)
        assert handoff.state(backend)['phase']=='ready'
        assert backend.queue.summary()=={'queued':1}


def test_return_refuses_vendor_cursor_rollback(backend,controls,monkeypatch):
    with backend.own_worker():
        start_handoff(backend,controls);handoff.advance(backend)
        monkeypatch.setattr(handoff,'vendor_session',lambda *args:dict(idle=True,step_count=2,last_user_step_index=0))
        with pytest.raises(AgentUnavailable,match='untracked_interactive_turns|vendor_cursor_unverified'):
            handoff.give_back(backend,worker_epoch=backend.worker['worker_epoch'],request_id=controls.request_id)
        assert handoff.paused(backend)


def test_restart_cannot_automatically_resume_handed_off_fifo(backend,controls):
    with backend.own_worker():
        first=backend.worker['worker_epoch'];start_handoff(backend,controls)
        handoff.advance(backend)
    backend.queue.enqueue('after-restart','pending','slack_reply')
    with backend.own_worker():
        assert backend.worker['worker_epoch']!=first
        assert backend.work_once(SimpleNamespace())==dict(status='handoff_paused')
        assert backend.queue.summary()=={'queued':1}
        assert handoff.attach_command(backend,dict(worker_state='running',worker_epoch=backend.worker['worker_epoch'],
            native_presence='idle',vendor=dict(idle=True))) is None


def test_stale_epoch_or_another_request_cannot_release_handoff(backend,controls):
    with backend.own_worker():
        with pytest.raises(AgentUnavailable,match='worker_epoch_changed'):
            handoff.request(backend,worker_epoch=str(uuid.uuid4()),request_id=controls.request_id)
        start_handoff(backend,controls)
        with pytest.raises(AgentUnavailable,match='already_pending'):
            handoff.request(backend,worker_epoch=backend.worker['worker_epoch'],request_id=str(uuid.uuid4()))
        assert handoff.paused(backend)


def test_managed_interactive_launch_is_claimed_once_and_exit_is_recorded(backend,controls,monkeypatch):
    monkeypatch.setattr(handoff,'interactive_supported',lambda value:True)
    process=dict(pid=1234,birth='fixture-interactive')
    alive=[True]
    def identity(pid):
        if alive[0]:return process
        raise AgentUnavailable('headless_process_unavailable')
    monkeypatch.setattr(handoff,'process_identity',identity)
    calls=[]
    def launch(argv,**kwargs):
        calls.append(argv)
        assert handoff.state(backend)['phase']=='interactive_starting'
        assert argv[argv.index('--conversation')+1]==backend.target.thread_id
        assert '--continue' not in argv and '-c' not in argv
        assert kwargs['shell'] is False and kwargs['cwd']==backend.binding['inline_cwd']
        def wait():
            assert handoff.state(backend)['phase']=='interactive'
            alive[0]=False
            return 0
        return SimpleNamespace(pid=1234,wait=wait)
    monkeypatch.setattr(handoff.subprocess,'Popen',launch)
    with backend.own_worker():
        start_handoff(backend,controls);handoff.advance(backend)
        assert handoff.attach(backend,worker_epoch=backend.worker['worker_epoch'],
            request_id=controls.request_id)['phase']=='interactive_exited'
        with pytest.raises(AgentUnavailable,match='attach_identity_changed'):
            handoff.attach(backend,worker_epoch=backend.worker['worker_epoch'],request_id=controls.request_id)
        assert len(calls)==1
        assert handoff.give_back(backend,worker_epoch=backend.worker['worker_epoch'],
            request_id=controls.request_id)['phase']=='returned'


def test_crash_left_interactive_launch_stays_paused_without_retry(backend,controls,monkeypatch):
    monkeypatch.setattr(handoff,'interactive_supported',lambda value:True)
    calls=[]
    def launch(*args,**kwargs):
        calls.append(args)
        raise OSError('fixture launch failure')
    monkeypatch.setattr(handoff.subprocess,'Popen',launch)
    with backend.own_worker():
        start_handoff(backend,controls);handoff.advance(backend)
        with pytest.raises(OSError):
            handoff.attach(backend,worker_epoch=backend.worker['worker_epoch'],request_id=controls.request_id)
        assert handoff.state(backend)['phase']=='interactive_starting'
        assert backend.work_once(SimpleNamespace())==dict(status='handoff_paused')
        with pytest.raises(AgentUnavailable):
            handoff.attach(backend,worker_epoch=backend.worker['worker_epoch'],request_id=controls.request_id)
        assert len(calls)==1
