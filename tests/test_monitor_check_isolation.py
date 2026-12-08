"""Recoverable checks keep existing monitor/target lifetimes and safe peers alive.

Real local locks/SQLite/threads; native and provider effects are fixtures only.
"""
from contextlib import nullcontext
import json
from pathlib import Path
import threading
import time
from types import SimpleNamespace

import pytest

from codex_watchdog import agy_automanage as auto, agy_commands as commands
from codex_watchdog.agent_dispatch import AgentUnavailable
from codex_watchdog.agy_native import sha
from codex_watchdog.storage import InstructionStore
from test_agy_headless import backend


def poller(start=lambda: None):
    return SimpleNamespace(start=start, close=lambda: None, lock=nullcontext(), poll_once=lambda: {})


@pytest.mark.parametrize('reason', ['headless_native_preflight_failed', 'headless_tool_permission_invalid'])
def test_native_check_refuses_only_input_then_same_worker_observes_and_relays(backend, monkeypatch, capsys, reason):
    from codex_watchdog import agy_handoff
    monkeypatch.setattr(agy_handoff, 'advance', lambda backend: None)
    monkeypatch.setattr(commands, 'lifecycle', lambda *args: {})
    state = dict(cycles=0, calls=0)
    epochs = []
    delivered = []
    backend.queue.enqueue('new-independent-input', 'fixture prompt', 'slack_reply')

    def preflight():
        state['calls'] += 1
        if state['cycles'] < 2:raise AgentUnavailable(reason)
    backend.native.preflight = preflight
    backend.native.run = lambda *args, **kwargs: dict(outcome='uncertain', reason='fixture_parse_failure',
        response='Retained actual fixture response', response_sha256=sha(b'Retained actual fixture response'))
    notifier = SimpleNamespace(notify=lambda event: delivered.append(event) or SimpleNamespace(to_dict=lambda: dict(status='sent')))

    def observe():
        state['cycles'] += 1
        epochs.append(backend.worker['worker_epoch'])
        if state['cycles'] == 1:
            assert backend.queue.summary() == {'queued': 1}
            assert not list((backend.directory/'native-attempts').glob('*.claim.json'))
        if delivered and state['cycles'] >= 2:backend.stop.set()
        return dict(status='git_observed')
    monkeypatch.setattr(backend, 'observe_git', observe)
    timer = threading.Timer(4, backend.stop.set);timer.daemon = True;timer.start()
    try:commands.monitor(backend, notifier, None, poller(), poll_seconds=.25)
    finally:timer.cancel()
    assert state['cycles'] >= 2 and state['calls'] >= 2
    assert len(set(epochs)) == 1 and len(delivered) == 1
    assert delivered[0].relay_target == backend.target
    assert 'UNVERIFIED / PARTIAL' in delivered[0].message
    assert 'Retained actual fixture response' in delivered[0].message
    assert backend.queue.summary() == {'uncertain': 1}
    assert reason in capsys.readouterr().out


def test_bad_stop_metadata_projection_and_provider_start_do_not_end_monitor(backend, monkeypatch, capsys):
    from codex_watchdog import agy_handoff
    monkeypatch.setattr(agy_handoff, 'advance', lambda backend: None)
    monkeypatch.setattr(commands, 'lifecycle', lambda *args: (_ for _ in ()).throw(AgentUnavailable('headless_invalid_route')))
    (backend.directory/'stop-request.json').write_text('{invalid', encoding='utf8')
    original = InstructionStore._atomic_json
    def projection(path, value):
        if Path(path).name == 'current-session.json':raise ValueError('bad optional projection')
        return original(path, value)
    monkeypatch.setattr(InstructionStore, '_atomic_json', projection)
    state = dict(cycles=0, starts=0)
    def start():
        state['starts'] += 1
        if state['starts'] == 1:raise AgentUnavailable('headless_provider_unavailable')
    def observe():
        state['cycles'] += 1
        if state['cycles'] >= 2:backend.stop.set()
        return dict(status='git_observed')
    monkeypatch.setattr(backend, 'observe_git', observe)
    commands.monitor(backend, SimpleNamespace(), None, poller(start), poll_seconds=.25)
    assert state == dict(cycles=2, starts=2)
    output = capsys.readouterr().out
    assert all(action in output for action in ('stop_request', 'session_projection', 'provider', 'lifecycle'))
    assert (backend.directory/'stop-request.json').read_text() == '{invalid'


def test_missing_provider_setup_keeps_git_and_retries_without_claiming_native_work(backend, monkeypatch, capsys):
    from codex_watchdog import agy_handoff
    monkeypatch.setattr(agy_handoff, 'advance', lambda backend: None)
    calls = []
    monkeypatch.setattr(commands, 'services', lambda backend: (_ for _ in ()).throw(AgentUnavailable('headless_provider_unavailable')))
    monkeypatch.setattr(backend, 'work_once', lambda notifier: pytest.fail('no authenticated notifier yet'))
    def observe():
        calls.append(backend.worker['worker_epoch'])
        if len(calls) == 2:backend.stop.set()
        return dict(status='git_observed')
    monkeypatch.setattr(backend, 'observe_git', observe)
    commands.monitor(backend, None, None, None, poll_seconds=.25)
    assert len(calls) == 2 and len(set(calls)) == 1
    assert 'headless_provider_unavailable' in capsys.readouterr().out


def test_observer_bad_binding_retries_and_does_not_replace_live_healthy_peer(tmp_path, monkeypatch):
    control = tmp_path/'control';control.mkdir()
    monkeypatch.setattr(auto, 'private_path', lambda path: True)
    monkeypatch.setattr(auto, 'consent', lambda *args, **kwargs: dict(schema_version=3))
    now = [time.time()]
    monkeypatch.setattr(auto.time, 'time', lambda: now[0])
    for cid in ('bad', 'healthy'):
        auto.save(control, cid, 'active', dict(runtime=str(control/cid)))
    healthy_running = threading.Event();repaired_running = threading.Event();release = threading.Event()
    fixed = [False]
    def build(runtime):
        if runtime.name == 'bad' and not fixed[0]:raise AgentUnavailable('headless_binding_changed')
        return SimpleNamespace(cid=runtime.name, stop=threading.Event())
    monkeypatch.setattr(auto, 'HeadlessBackend', build)
    def monitor(backend, *args, **kwargs):
        (healthy_running if backend.cid == 'healthy' else repaired_running).set()
        release.wait(3)
    monkeypatch.setattr(commands, 'monitor', monitor)
    observer = auto.WorkspaceObserver(control)
    try:
        observer.tick();assert healthy_running.wait(1)
        observer.workers['bad']['thread'].join(1)
        healthy = observer.workers['healthy']['thread']
        assert healthy.is_alive() and observer.workers['bad']['error'] == 'headless_binding_changed'
        fixed[0] = True;now[0] += 4
        second = observer.tick()
        assert repaired_running.wait(1)
        assert observer.workers['healthy']['thread'] is healthy and healthy.is_alive()
        assert any(item.get('reason') == 'headless_binding_changed' for item in second['outcomes'])
    finally:
        release.set()
        for value in observer.workers.values():value['thread'].join(1)


def test_observer_route_failure_does_not_starve_healthy_target_or_retire_bad_row(tmp_path, monkeypatch):
    from codex_watchdog import agy_local_route
    control = tmp_path/'control';control.mkdir()
    monkeypatch.setattr(auto, 'private_path', lambda path: True)
    monkeypatch.setattr(auto, 'consent', lambda *args: dict(schema_version=3,
        provider=dict(channel='C-exact'), instruction_reference='fixture owner'))
    monkeypatch.setattr(auto, 'HeadlessBackend', lambda runtime: SimpleNamespace(cid=runtime.name))
    for cid in ('bad', 'healthy'):
        auto.save(control, cid, 'ready', dict(runtime=str(control/cid), route_request_id='fresh-'+cid))
    routes = []
    def bind(backend, channel, *args, **kwargs):
        routes.append((backend.cid, channel))
        if backend.cid == 'bad':raise AgentUnavailable('headless_invalid_route')
    monkeypatch.setattr(agy_local_route, 'bind', bind)
    observer = auto.WorkspaceObserver(control)
    monkeypatch.setattr(observer, '_worker', lambda cid, item: observer.workers[cid].update(stopped=True))
    first = observer.tick()
    for worker in observer.workers.values():worker['thread'].join(1)
    second = observer.tick()
    assert first['outcomes'][0]['reason'] == 'headless_invalid_route'
    assert routes == [('bad', 'C-exact'), ('healthy', 'C-exact')]
    assert second['status'] == 'observed'
    with auto.database(control) as db:
        assert dict(db.execute('SELECT cid,state FROM sessions')) == dict(bad='ready', healthy='active')


def test_observer_check_escape_warns_and_runs_second_cycle(tmp_path, monkeypatch, capsys):
    control = tmp_path/'control';control.mkdir()
    observer = auto.WorkspaceObserver(control);cycles = []
    def tick():
        cycles.append(len(cycles))
        if len(cycles) == 1:raise AgentUnavailable('headless_workspace_authority_changed')
        observer.stop.set()
        return dict(status='observed', healthy_peer_git_and_slack=True)
    monkeypatch.setattr(observer, 'tick', tick)
    observer.run(poll_seconds=.5)
    assert len(cycles) == 2
    assert 'headless_workspace_authority_changed' in capsys.readouterr().out


def test_validated_operator_disable_still_drains_observer(tmp_path, monkeypatch):
    control = tmp_path/'control';control.mkdir()
    (control/'consent.json').write_text('{}')
    (control/'enabled.json').write_text(json.dumps(dict(schema_version=1, enabled=False,
        consent_sha256=sha((control/'consent.json').read_bytes()))))
    monkeypatch.setattr(auto, 'consent', lambda *args, **kwargs: {})
    monkeypatch.setattr(auto, 'read_json', lambda path, limit: json.loads(path.read_text()))
    observer = auto.WorkspaceObserver(control)
    monkeypatch.setattr(observer, 'tick', lambda: (_ for _ in ()).throw(AgentUnavailable('headless_workspace_auto_disabled')))
    observer.run(poll_seconds=.5)
    assert not observer.stop.is_set()  # Normal operator exit; no synthesized failure/disabled state.


@pytest.mark.parametrize('disabled', [False, True])
def test_standalone_startup_check_retries_but_valid_operator_disable_exits(tmp_path, monkeypatch, disabled):
    control = tmp_path/'control';control.mkdir();(control/'consent.json').write_text('{}')
    (control/'enabled.json').write_text(json.dumps(dict(schema_version=1, enabled=not disabled,
        consent_sha256=sha((control/'consent.json').read_bytes()))))
    monkeypatch.setattr(auto, 'read_json', lambda path, limit: json.loads(path.read_text()))
    monkeypatch.setattr(auto, 'consent', lambda *args, **kwargs: {})
    target = SimpleNamespace(to_dict=lambda: dict(thread_id='exact-fixture-session'))
    fake = SimpleNamespace(target=target, binding=dict(workspace_auto_acceptance=dict(control=str(control))))
    calls = []
    def build(runtime):
        calls.append('build')
        if not disabled and len(calls) == 1:raise AgentUnavailable('headless_binding_changed')
        return fake
    def monitor(*args, **kwargs):
        if disabled:raise AgentUnavailable('headless_workspace_auto_disabled')
    monkeypatch.setattr(commands, 'HeadlessBackend', build)
    monkeypatch.setattr(commands, 'monitor', monitor)
    sleeps = []
    monkeypatch.setattr(commands.time, 'sleep', lambda seconds: sleeps.append(seconds))
    args = SimpleNamespace(command='agy-headless-run', runtime=tmp_path, diagnostic_capture=False, once=False, poll_seconds=.25)
    assert commands.run(args) == 0
    assert len(calls) == (1 if disabled else 2) and len(sleeps) == (0 if disabled else 1)


@pytest.mark.parametrize('trusted_pause', [False, True])
def test_disable_uses_same_sealed_pause_authority_as_canonical_operator_command(tmp_path, monkeypatch, trusted_pause):
    from codex_watchdog import agy_existing_native
    (tmp_path/'consent.json').write_text('{}')
    (tmp_path/'enabled.json').write_text(json.dumps(dict(schema_version=1, enabled=False,
        consent_sha256=sha((tmp_path/'consent.json').read_bytes()))))
    monkeypatch.setattr(auto, 'read_json', lambda path, limit: json.loads(path.read_text()))
    monkeypatch.setattr(auto, 'consent', lambda *args, **kwargs: (_ for _ in ()).throw(AgentUnavailable('headless_workspace_authority_changed')))
    def verify(control):
        assert control == tmp_path
        if not trusted_pause:raise AgentUnavailable('headless_pause_owner_changed')
    monkeypatch.setattr(agy_existing_native, 'verify_pause_authority', verify)
    if trusted_pause:assert auto.explicitly_disabled(tmp_path) is True
    else:
        with pytest.raises(AgentUnavailable, match='pause_owner_changed'):auto.explicitly_disabled(tmp_path)


def test_global_service_listener_and_emit_failure_preserve_healthy_second_cycle(tmp_path, caplog):
    from test_mvp_service import build_service, workspace, observation, FakeAdapter, FakeMutator, FakeNotifier, FakeQueue
    runtime = tmp_path/'runtime';(tmp_path/'bad').mkdir();(tmp_path/'good').mkdir()
    bad = workspace(tmp_path/'bad', 'bad');good = workspace(tmp_path/'good', 'good')
    adapter = FakeAdapter({str(bad.repo_root): [ValueError('bad target status')],
                           str(good.repo_root): [observation(good.repo_root)]})
    service = build_service(runtime, [bad, good], adapter, FakeMutator(), FakeNotifier(runtime), FakeQueue(), sleep=lambda _: None)
    starts = []
    def start():
        starts.append(True)
        if len(starts) == 1:raise ValueError('provider startup failed')
    service.slack_reply_relay = SimpleNamespace(start=start, close=lambda: None)
    emitted = []
    def emit(value):
        emitted.append(value)
        if len(emitted) == 1:raise ValueError('bad output sink')
    assert service.run(interval_seconds=.01, max_cycles=2, emit=emit) == 0
    assert len(starts) == len(emitted) == 2
    assert adapter.log.count('observe:good') >= 2
    assert all(any(row['workspace_id'] == 'good' and row['status'] != 'error' for row in value['workspaces']) for value in emitted)
    assert 'Slack listener startup' in caplog.text and 'cycle output callback' in caplog.text


@pytest.mark.parametrize('kind', ['local', 'remote', 'missing_remote'])
def test_target_exception_escape_does_not_skip_healthy_peer_in_either_cycle(tmp_path, monkeypatch, kind):
    from test_mvp_service import build_service, FakeAdapter, FakeMutator, FakeNotifier, FakeQueue
    from codex_watchdog.mvp_service import MvpWorkspaceResult
    service = build_service(tmp_path/'runtime', [], FakeAdapter({}), FakeMutator(), FakeNotifier(tmp_path), FakeQueue())
    bad = SimpleNamespace(workspace_id='bad', session_id='bad')
    healthy = SimpleNamespace(workspace_id='healthy', session_id='healthy')
    calls = []
    def action(target, cycle_id, **options):
        calls.append((target.workspace_id, cycle_id))
        if target is bad:raise ValueError('target validation failed before inner try')
        return MvpWorkspaceResult(target.workspace_id, 'completed', 0, None, None, None, None, (), '', '', None)
    if kind == 'local':
        service.registry.workspaces = (bad, healthy)
        monkeypatch.setattr(service, '_run_workspace', action)
    elif kind == 'remote':
        monkeypatch.setattr(service, '_remote_targets', lambda snapshot: (bad, healthy))
        monkeypatch.setattr(service, '_run_remote_workspace', action)
    else:
        monkeypatch.setattr(service, '_missing_remote_targets', lambda *args: (bad, healthy))
        monkeypatch.setattr(service, '_run_missing_remote_workspace', action)
    results = [service.run_once(), service.run_once()]
    assert [name for name, _ in calls] == ['bad', 'healthy', 'bad', 'healthy']
    assert all(result.status == 'partial' for result in results)
    assert all([row.status for row in result.workspaces] == ['error', 'completed'] for result in results)
