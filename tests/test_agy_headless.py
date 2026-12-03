from contextlib import contextmanager
import json
import os
from pathlib import Path
import time
from types import SimpleNamespace
import uuid

import pytest

from codex_watchdog import agy_headless as module
from codex_watchdog.agy_headless import HeadlessBackend, initialize
from codex_watchdog.agent_dispatch import AgentDispatcher, AgentUnavailable
from codex_watchdog.models import sha256_text
from codex_watchdog.slack_relay import SlackReplyRelay
from codex_watchdog.storage import InstructionStore


@pytest.fixture
def backend(tmp_path, monkeypatch):
    # Real file locks/SQLite, synthetic native/provider execution only.
    monkeypatch.setattr(module, 'owner_identity', lambda: dict(host='fixture', user='fixture'))
    monkeypatch.setattr(module, 'process_identity', lambda pid: dict(pid=pid, birth='fixture-birth'))
    monkeypatch.setattr(module, 'private_path', lambda path: True)
    monkeypatch.setattr(module, 'read_json', lambda path, limit: json.loads(Path(path).read_text('utf8')))
    from codex_watchdog import antigravity_hook
    monkeypatch.setattr(antigravity_hook, 'read_json', lambda path, limit: json.loads(Path(path).read_text('utf8')))
    from codex_watchdog import agy_presence
    monkeypatch.setattr(agy_presence, 'busy', lambda session: False)
    session = str(uuid.uuid4())
    workspace = tmp_path / 'workspace'
    workspace.mkdir()
    inline = tmp_path / 'inline'
    inline.mkdir()
    native = SimpleNamespace(cwd=inline, executable=tmp_path/'agy', executable_sha256='a'*64,
        configuration_sha256='b'*64, preflight=lambda: None,
        run=lambda *args, **kwargs: dict(outcome='completed', conversation_id=session,
            response='AGY_HEADLESS_BOUND', response_sha256='c'*64))
    initialize(tmp_path/'runtime', workspace, native, version='fixture')
    value = HeadlessBackend(tmp_path/'runtime')
    value.native = native
    return value


def test_dead_worker_never_consumes_provider_ticket(backend):
    with pytest.raises(AgentUnavailable):
        with backend.admission_guard(backend.target):
            pytest.fail('no live worker')


def test_idle_tick_does_not_hash_the_cli_or_inspect_native_presence(backend, monkeypatch):
    backend.native.preflight = lambda: pytest.fail('idle ticks must not read the executable')
    from codex_watchdog import agy_presence
    monkeypatch.setattr(agy_presence, 'busy', lambda session: pytest.fail('idle native probe'))
    with backend.own_worker():
        assert backend.work_once(SimpleNamespace()) == dict(status='idle')


def test_forged_live_json_without_lifetime_lock_is_unavailable(backend):
    owner = dict(schema_version=1, target=backend.target.to_dict(), owner=module.owner_identity(),
                 process=module.process_identity(os.getpid()), state='running')
    InstructionStore._atomic_json(backend.directory/'owner.json', owner)
    with pytest.raises(AgentUnavailable):
        with backend.admission_guard(backend.target):
            pytest.fail('an unlocked JSON PID is not ownership')


def test_headless_slack_admission_dedup_and_native_fifo(backend):
    channel, user = 'C12345678', 'U12345678'
    parent = '%.6f' % (time.time()-2)
    relay = SlackReplyRelay(backend.runtime, bot_token='xoxb-fixture', app_token='xapp-fixture',
        channel_id=channel, allowed_user_ids=(user,), queue_dispatcher=AgentDispatcher(None, backend),
        remote_ssh_adapter=SimpleNamespace())
    relay.thread_store.record_thread(channel, parent, backend.target, 'a'*64)
    event = dict(type='message', user=user, channel=channel, thread_ts=parent,
                 ts='%.6f' % (time.time()-1), client_msg_id=str(uuid.uuid4()), text='Explain this input')
    with backend.own_worker():
        result = relay.handle_message(event)
        assert result.status == 'queued'
        assert result.delivery_status == 'enqueued'
        assert relay.handle_message(event).duplicate is True
        work = backend.queue.take()
        assert work['prompt'] == 'Explain this input'
        assert backend.queue.take() is None


def test_wrong_generation_refused_before_claim(backend):
    wire = backend.target.to_dict()
    wire['owner_generation'] = str(uuid.uuid4())
    from codex_watchdog.relay import RelayTarget
    with backend.own_worker():
        with pytest.raises(AgentUnavailable):
            with backend.admission_guard(RelayTarget.from_dict(wire)):
                pytest.fail('wrong target')
        assert backend.queue.summary() == {}


def test_mislabeled_codex_target_cannot_reach_remote_control_or_burn_ticket(backend):
    from codex_watchdog.relay import RelayTarget
    channel,user='C12345678','U12345678'
    parent='%.6f'%(time.time()-2)
    remote=SimpleNamespace(probe=lambda *args,**kwargs:pytest.fail('wrong-agent remote dispatch'))
    relay=SlackReplyRelay(backend.runtime,bot_token='xoxb-fixture',app_token='xapp-fixture',
        channel_id=channel,allowed_user_ids=(user,),queue_dispatcher=AgentDispatcher(None,backend),remote_ssh_adapter=remote)
    wrong=RelayTarget(backend.target.workspace_id,backend.target.thread_id,'remote_ssh',
        'ssh-remote+fixture','/fixture','a'*32)
    relay.thread_store.record_thread(channel,parent,wrong,'a'*64)
    event=dict(type='message',user=user,channel=channel,thread_ts=parent,
               ts='%.6f'%(time.time()-1),client_msg_id=str(uuid.uuid4()),text='new input')
    with backend.own_worker():
        assert relay.handle_message(event).status=='ignored_unsupported_agent'
        assert relay.thread_store.lookup_thread(channel,parent) is not None
        assert backend.queue.summary()=={}


def test_post_claim_failure_is_not_replayed_and_independent_turn_progresses(backend):
    calls = []
    def native(prompt, **kwargs):
        from codex_watchdog.agy_native import user_message, sha
        claims=list((backend.directory/'native-attempts').glob('*.claim.json'))
        assert any(json.loads(path.read_text('utf8'))['native_stdin_sha256']==sha(user_message(prompt))
                   for path in claims)
        calls.append(kwargs['session'])
        return dict(outcome='uncertain', reason='fixture_timeout')
    backend.native.run = native
    notifier = SimpleNamespace(notify=lambda event: pytest.fail('uncertain turn must not advertise a new ticket'))
    with backend.own_worker():
        backend.queue.enqueue('one', 'one', 'slack_reply')
        assert backend.work_once(notifier)['outcome'] == 'uncertain'
        assert backend.work_once(notifier) == dict(status='idle')
        backend.queue.enqueue('two', 'two', 'slack_reply')
        assert backend.work_once(notifier)['outcome'] == 'uncertain'
    assert calls == [backend.target.thread_id, backend.target.thread_id]


def test_expired_native_input_is_retired_without_model_call(backend):
    backend.native.run = lambda *args, **kwargs: pytest.fail('expired source')
    with backend.own_worker():
        backend.queue.enqueue('old', 'old', 'slack_reply', now=time.time()-72*3600)
        result = backend.work_once(SimpleNamespace())
        assert result['outcome'] == 'uncertain'
        assert backend.queue.take() is None


def test_binding_or_acl_change_fails_current_action(backend):
    binding = dict(backend.binding, model='auto')
    InstructionStore._atomic_json(backend.binding_path, binding)
    with pytest.raises(AgentUnavailable):
        backend._check_paths()


@pytest.mark.parametrize('raw', [b'{', b'{"old":"'+b'x'*5000+b'"}', b'{"pid":1e100,"birth":"old"}'])
def test_corrupt_historical_child_projection_does_not_gate_new_input_or_get_erased(backend, raw):
    path=backend.directory/'native-child.json'
    path.write_bytes(raw)
    def native(prompt, **kwargs):
        kwargs['before_feed'](dict(pid=123,birth='fixture-new'))
        return dict(outcome='uncertain',reason='fixture_terminal_result')
    backend.native.run=native
    with backend.own_worker():
        with backend.admission_guard(backend.target):
            backend.dispatch_target(backend.target,'new','independent input','slack_reply')
        assert backend.work_once(SimpleNamespace())['outcome']=='uncertain'
    assert path.read_bytes()==raw


def test_bootstrap_claim_left_by_crash_never_recreates_conversation(backend):
    with pytest.raises(AgentUnavailable, match='new_private_runtime'):
        initialize(backend.runtime, Path(backend.binding['workspace']), backend.native, version='fixture')


def test_reuse_saved_multi_provider_slack_portion_without_reconfiguration(backend, monkeypatch):
    from codex_watchdog import messaging_setup
    from codex_watchdog.agy_commands import services
    from codex_watchdog.notifications import NotificationConfig
    saved = NotificationConfig(slack_bot_token='xoxb-fixture', slack_channel_id='C12345678',
        slack_allowed_user_ids=('U12345678',), slack_reply_mode='poll', interactive_transport='both')
    monkeypatch.setattr(messaging_setup,'prepare_launch',lambda *args,**kwargs:{})
    monkeypatch.setattr(NotificationConfig,'from_environment',lambda: saved)
    notifier, relay, poller = services(backend)
    assert saved.selected_interactive_transport == 'both'
    assert notifier.config.selected_interactive_transport == 'slack'
    assert notifier.config.slack_bot_token == saved.slack_bot_token
    assert notifier.config.slack_allowed_user_ids == saved.slack_allowed_user_ids


@pytest.mark.parametrize('command', ['run', 'submit', 'workspace-add', 'antigravity-hook'])
def test_codex_cli_cannot_enter_headless_authority_runtime(backend, command, capsys):
    from codex_watchdog.cli import main
    extra = dict(run=['--once'], submit=['--id','blocked','--message','blocked','--thread',backend.target.thread_id],
                 **{'workspace-add':['--workspace','blocked','--repo',backend.binding['workspace'],'--thread',backend.target.thread_id],
                    'antigravity-hook':['--binding',str(backend.binding_path)]})
    code = main(['--runtime',str(backend.runtime),command]+extra[command])
    assert code == 1
    assert json.loads(capsys.readouterr().out)['reason'] == 'runtime_agent_kind_mismatch'
