"""Real disposable Git/SQLite; no model, provider or account operations."""
from dataclasses import replace
import os
from pathlib import Path
import subprocess
from types import SimpleNamespace
import uuid

import pytest

from test_agy_headless import backend
from test_agy_slack_binding import relay, ticket, event as control_event, DEFAULT, DEST, stamp
from codex_watchdog import agy_presentation as view
from codex_watchdog.agy_headless import HeadlessBackend, redacted_output
from codex_watchdog.notifications import EnvironmentNotifier, NotificationConfig, NotificationEvent
from codex_watchdog.session_routes import SessionRoutes


def git(root, *args):
    return subprocess.run(['git', '-C', str(root), *args], check=True, capture_output=True,
                          text=True, **({'creationflags':subprocess.CREATE_NO_WINDOW} if os.name=='nt' else {}))


def bind(backend):
    receiver = relay(backend)
    ticket(receiver.thread_store, backend.target, 20)
    request = control_event(21, 20)
    assert receiver.handle_message(request).status == 'route_bound'
    return receiver, request


def notifier(backend, store=None, **kwargs):
    config = NotificationConfig(slack_bot_token='xoxb-fixture', slack_channel_id=DEFAULT,
        slack_allowed_user_ids=('U12345678',), slack_reply_mode='poll')
    return EnvironmentNotifier(backend.runtime, config, slack_thread_store=store, **kwargs)


def notification(backend, event_type='agy_headless_result'):
    return NotificationEvent(backend.target.workspace_id, event_type, 'a'*64,
        '[WatchDog] Antigravity CLI completed', 'Fixture response', relay_target=backend.target)


def test_non_git_bound_workspace_and_distinct_native_cwd(backend):
    text = view.identity_header(backend.runtime, backend.target, mapped=True)
    assert 'Workspace: workspace\nGit repo: not a verified Git repository' in text
    assert 'Native cwd (separate):' in text and 'inline' in text
    assert 'Session: '+backend.target.thread_id+' (agy-headless)' in text
    assert str(backend.runtime) not in text


def test_local_test_repo_is_not_future_canonical_repo(backend):
    root = Path(backend.binding['workspace'])
    git(root, 'init')
    text = view.identity_header(backend.runtime, backend.target, mapped=True)
    assert 'Git repo: local test repository / no verified remote' in text
    assert 'FutureCanonicalRepo' not in text
    git(root, 'remote', 'add', 'origin', 'https://github.com/example/verified-repo.git')
    text = view.identity_header(backend.runtime, backend.target, mapped=True)
    assert 'Git repo: workspace (github.com/example/verified-repo)' in text
    assert 'Branch:' not in text  # No cached or guessed branch is displayed.


def test_parent_repo_is_not_adopted(tmp_path):
    git(tmp_path, 'init')
    child = tmp_path/'child';child.mkdir()
    assert view.git_label(child) == 'not a verified Git repository'


@pytest.mark.parametrize('remote', ['https://token@github.com/example/repo.git',
    'https://private-host.invalid/user/repo.git', 'https://github.com/example/repo.git\n<@U12345678>',
    'file:///private/secret/repo', 'git@github.com:example/repo.git\nprivate'])
def test_secret_or_untrusted_remote_is_withheld(tmp_path, remote):
    git(tmp_path, 'init');git(tmp_path, 'remote', 'add', 'origin', remote)
    text = view.git_label(tmp_path)
    assert text == 'local Git repository / remote withheld'
    assert remote not in text


@pytest.mark.parametrize('value', ['bad\nRoot: fake', 'bad\rname', 'bad\x00name', 'bad\u202ename',
    '<@U12345678>', '*bold*', '[link](target)', 'token-xoxb-secret', 'x'*201, 'bad`code`', 'a|b'])
def test_untrusted_display_input_cannot_inject_header_or_slack_markup(value):
    assert view.display_text(value, 'withheld') == 'withheld'


def test_root_home_and_protected_runtime_are_not_disclosed(tmp_path, monkeypatch):
    home=tmp_path/'private-account';home.mkdir()
    local=home/'AppData/Local';local.mkdir(parents=True)
    root=local/'CodexWatchDog-Antigravity-fixture/workspace';root.mkdir(parents=True)
    runtime=local/'CodexWatchDog-Antigravity-fixture/runtime';runtime.mkdir()
    monkeypatch.setattr(view.Path, 'home', lambda:home)
    monkeypatch.setenv('LOCALAPPDATA', str(local))
    text=view.compact_root(root,runtime)
    assert 'private-account' not in text and 'CodexWatchDog-Antigravity-fixture' in text
    if os.name=='nt':assert text.startswith('%LOCALAPPDATA%')
    else:assert text.startswith('~'+os.sep)
    assert view.compact_root(runtime,runtime)=='private directory (withheld)'
    assert view.compact_root(home/'.ssh/key',runtime)=='private directory (withheld)'


@pytest.mark.parametrize('mapped', [False, True])
def test_foreign_generation_or_kind_never_borrows_binding(backend, mapped):
    target=replace(backend.target, owner_generation=str(uuid.uuid4()))
    text=view.identity_header(backend.runtime,target,mapped=mapped)
    assert 'Workspace: agy-headless:' in text and 'Root: withheld' in text
    assert str(backend.native.cwd) not in text and 'Native cwd' not in text
    codex=replace(backend.target,agent_kind='codex',owner_generation=None)
    assert view.identity_header(backend.runtime,codex,mapped=mapped)==''


def test_unsafe_git_environment_is_not_used_for_display(tmp_path, monkeypatch):
    git(tmp_path,'init');monkeypatch.setenv('GIT_DIR',str(tmp_path/'.git'))
    assert view.git_label(tmp_path)=='not a verified Git repository'


@pytest.mark.parametrize('event_type', ['agy_headless_result','session_hello'])
def test_result_and_activation_use_bound_header_after_restart(backend,event_type):
    receiver,_=bind(backend)
    event=notification(backend,event_type)
    original_target=event.relay_target.to_dict()
    fingerprint=event.event_fingerprint();dedupe=event.dedupe_key()
    before=backend.binding_path.read_bytes()
    first=notifier(backend,receiver.thread_store)._slack_message(event)
    restarted=HeadlessBackend(backend.runtime)
    second=notifier(restarted,receiver.thread_store)._slack_message(event)
    assert first==second and first[0]==DEST and first[1]==backend.target
    assert 'Workspace: workspace' in first[2]['text']
    assert 'Session: '+backend.target.thread_id in first[2]['text']
    assert 'Native cwd (separate):' in first[2]['text']
    assert event.event_fingerprint()==fingerprint and event.dedupe_key()==dedupe
    assert event.relay_target.to_dict()==original_target and backend.binding_path.read_bytes()==before


def test_no_private_header_on_webhook_unbound_or_notification_only(backend):
    event=notification(backend)
    regular=notifier(backend)._slack_message(event)[2]['text']
    webhook=EnvironmentNotifier(backend.runtime,NotificationConfig(slack_webhook_url='https://example.invalid/secret'))
    webhook_text=webhook._slack_message(event)[2]['text']
    receiver,_=bind(backend)
    config=NotificationConfig(slack_bot_token='xoxb-fixture',slack_channel_id=DEFAULT)
    notify_only=EnvironmentNotifier(backend.runtime,config,slack_thread_store=receiver.thread_store)
    for text in (regular,webhook_text,notify_only._slack_message(event)[2]['text']):
        assert 'Workspace: agy-headless:' in text and 'Root: withheld' in text
        assert 'Native cwd (separate):' not in text
        assert str(backend.native.cwd) not in text


def test_two_same_host_sessions_do_not_reuse_metadata(backend):
    receiver,_=bind(backend)
    other=replace(backend.target,thread_id=str(uuid.uuid4()))
    text=view.identity_header(backend.runtime,other,mapped=True)
    assert other.thread_id in text and backend.target.thread_id not in text
    assert 'Workspace: agy-headless:' in text
    assert SessionRoutes(receiver.thread_store,scope=DEFAULT).destination(backend.target)==DEST


def test_binding_hello_same_header_and_one_shot_claim(backend):
    receiver,request=bind(backend);posts=[]
    client=SimpleNamespace(chat_postMessage=lambda **p:posts.append(p) or dict(ok=True,channel=DEST,ts=stamp(30)))
    key=receiver._event_key(request,None)
    assert receiver._send_binding_hello(key,client)
    assert not receiver._send_binding_hello(key,client)
    assert len(posts)==1 and posts[0]['channel']==DEST
    text=posts[0]['text']
    assert view.identity_header(backend.runtime,backend.target,mapped=True) in text
    assert receiver.thread_store.lookup_thread(DEST,stamp(30)).target==backend.target
    assert backend.queue.summary()=={}


@pytest.mark.parametrize('link', ['[clamp.py](file:///C:/private/workspace/clamp.py)',
    '[clamp.py](file:///[local path]/clamp.py)', '[clamp.py](file:///C:/private%20space/clamp.py)',
    '<file:///C:/private/workspace/clamp.py|clamp.py>', '[clamp.py](<file:///tmp/private/clamp.py>)',
    '[clamp.py](file:///C:/private(parent)/clamp.py)'])
def test_local_file_links_become_plain_labels_not_clickable_broken_urls(backend,link):
    text=redacted_output(link,backend.binding)
    assert text=='clamp.py' and 'file:' not in text and '[local path]' not in text


def test_tokens_and_roots_stay_redacted_after_link_normalization(backend):
    text=redacted_output(str(backend.native.cwd)+' xoxb-token-secret Bearer sensitive '
        '[<@U12345678>](file:///secret) file:///secret/file',backend.binding)
    assert str(backend.native.cwd) not in text and 'xoxb-' not in text
    assert 'sensitive' not in text and '<@' not in text and 'file://' not in text


def test_completion_event_uses_new_subject_without_changing_effect_identity(backend):
    events=[]
    backend.native.run=lambda *a,**k:dict(outcome='completed',response='[clamp.py](file:///secret/clamp.py)',
        response_sha256='b'*64,conversation_id=backend.target.thread_id)
    with backend.own_worker():
        backend.queue.enqueue('new-fixture','Fixture request','slack_reply')
        backend.work_once(SimpleNamespace(notify=lambda e:events.append(e) or SimpleNamespace(to_dict=lambda:dict(status='sent'))))
        assert backend.work_once(SimpleNamespace())==dict(status='idle')
    assert len(events)==1 and events[0].message=='clamp.py'
    assert events[0].subject=='[WatchDog] Antigravity CLI completed'
    assert events[0].relay_target==backend.target
    legacy=replace(events[0],subject='old subject',message='old body')
    assert events[0].event_fingerprint()==legacy.event_fingerprint()


def test_result_notification_is_not_resent_when_display_data_changes(backend):
    receiver,_=bind(backend);posts=[]
    send=notifier(backend,receiver.thread_store,
        slack_api_post=lambda token,method,payload,timeout: posts.append(payload) or dict(ok=True,channel=DEST,ts=stamp(90)))
    event=notification(backend)
    first=send.notify(event)
    assert first.status=='sent' and len(posts)==1
    root=Path(backend.binding['workspace']);git(root,'init')
    send.notify(event)
    assert len(posts)==1
    assert receiver.thread_store.lookup_thread(DEST,stamp(90)).target==backend.target


def test_activation_producer_does_not_label_a_proposed_future_checkout(backend, monkeypatch):
    from codex_watchdog.session_lifecycle import SessionLifecycle
    # The native developer AppContainer cannot CreateHardLink, which the real
    # fresh notification journal requires. Keep the full path mandatory on a
    # capable filesystem/token; do not replace its no-clobber publication.
    probe=backend.runtime/'hardlink-capability-source'
    alias=backend.runtime/'hardlink-capability-target'
    probe.write_bytes(b'fixture capability check')
    try:
        os.link(probe,alias)
    except PermissionError as error:
        if os.name != 'nt' or error.winerror != 5:
            raise
        pytest.skip('Windows token denies hard-link creation required by real fresh notification state')
    finally:
        if alias.exists():alias.unlink()
        probe.unlink()
    receiver,_=bind(backend);posts=[]
    now=__import__('time').time()
    send=notifier(backend,receiver.thread_store,
        slack_api_post=lambda token,method,payload,timeout: posts.append(payload) or dict(ok=True,channel=DEST,ts=stamp(91)),
        clock=lambda:now)
    # Surface a refused fixture send's exact cause without weakening the real
    # claim/provider path or reducing the assertion to a mocked render call.
    monkeypatch.setattr(send, '_error_digest', lambda code,error:
        pytest.fail(f'{code}: {type(error).__name__}: {error}'))
    # A producer's proposed repo root is not verified managed-repository identity.
    workspace=SimpleNamespace(workspace_id=backend.target.workspace_id,
        session_id=backend.target.thread_id,repo_root=Path('/proposed/FutureCanonicalRepo'),
        relay_target=backend.target,execution_locality='process_local')
    # This presentation test does not compare Windows' different wall-clock
    # resolutions. Use the lifecycle's supported injected clock consistently.
    lifecycle=SessionLifecycle(backend.runtime,send,clock=lambda:now)
    result=lifecycle.observe(workspace,dict(exact=True,genuine_at=now,turn_active=False,queue_active=False),verified_owner=True)
    assert not result.get('hello_error'), result
    assert len(result['notifications']) == 1, result
    assert result['notifications'][0]['status'] == 'sent', result
    assert len(posts)==1 and posts[0]['channel']==DEST
    assert 'Workspace: workspace' in posts[0]['text'] and 'FutureCanonicalRepo' not in posts[0]['text']
    assert 'Antigravity CLI monitoring active' in posts[0]['text']
    SessionLifecycle(backend.runtime,send,clock=lambda:now).observe(workspace,
        dict(exact=True,genuine_at=now,turn_active=False,queue_active=False),verified_owner=True)
    assert len(posts)==1


def test_bare_local_uri_normalization_preserves_following_prose():
    assert view.plain_file_links('See file:///private/file.py then continue')=='See [local file] then continue'


def test_underscore_in_legitimate_path_is_literal_slack_code():
    assert view.display_text('my_project','withheld')=='`my_project`'


@pytest.mark.skipif(os.name!='nt',reason='Windows path case equivalence')
def test_private_root_redaction_respects_windows_path_case(backend):
    text=redacted_output(str(backend.native.cwd).swapcase(),backend.binding)
    assert text=='[local path]'


def test_readonly_git_inspection_failure_does_not_break_delivery(tmp_path,monkeypatch):
    git(tmp_path,'init')
    from codex_watchdog.git_adapter import LocalGitAdapter
    monkeypatch.setattr(LocalGitAdapter,'_run',lambda *args: (_ for _ in ()).throw(subprocess.TimeoutExpired('git',1)))
    assert view.git_label(tmp_path)=='not a verified Git repository'
