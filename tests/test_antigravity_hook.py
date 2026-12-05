from contextlib import contextmanager
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from codex_watchdog import antigravity_hook as hook
from codex_watchdog.antigravity_windows import CallbackRefused
from codex_watchdog.notifications import EnvironmentNotifier, NotificationConfig
from test_antigravity_cursor import records, payload, CID


class SyntheticReader:
    """Unit dependency only, never native acceptance evidence."""
    refused = False
    def bind(self, **kwargs):
        return dict(hwnd=kwargs['hwnd'], processes={name:dict(pid=pid) for name,pid in
            (('renderer',kwargs['renderer_pid']),('host',kwargs['host_pid']),('backend',kwargs['backend_pid']))})
    def current(self, *args, **kwargs):
        if self.refused:raise CallbackRefused('synthetic_current_owner_changed')
        return dict(current=True)
    @contextmanager
    def guard(self, *args, **kwargs):
        self.current()
        yield dict(callback_authenticated=True, native_writer_exclusive=False)
        self.current()


@pytest.fixture
def configured(tmp_path, monkeypatch):
    home=tmp_path/'home';home.mkdir()
    monkeypatch.setattr(Path,'home',classmethod(lambda cls:home))
    workspace=tmp_path/'workspace';workspace.mkdir()
    runtime=tmp_path/'runtime';runtime.mkdir()
    reader=SyntheticReader()
    hook.install(runtime,workspace,CID,hwnd=77,renderer_pid=2,host_pid=3,backend_pid=4,
        reader=reader,status='synthetic status',launch_argv=['fixture-watchdog.exe'],private=lambda p:True)
    path=hook.binding_path(runtime,CID)
    binding=hook.load_binding(path,private=lambda p:True)
    transcript=Path(binding['transcript']);transcript.parent.mkdir(parents=True)
    return path,binding,reader,transcript


def native_payload(binding,phase,**changes):
    value=payload(phase,**changes)
    if phase=='Stop':
        value.pop('initialNumSteps');value.pop('invocationNum')
    value.update(cwd=binding['workspace'],workspacePaths=[binding['workspace']],
        artifactDirectoryPath=str(Path(binding['transcript']).parents[2]),transcriptPath=binding['transcript'])
    return json.dumps(value).encode()


def append_turn(path,binding,reader,transcript,index=0):
    user,answer=records(index=index)
    with transcript.open('ab') as f:f.write(user)
    pending=hook.observe(path,native_payload(binding,'PreInvocation',initialNumSteps=index+1),
        reader=reader,private=lambda p:True)
    with transcript.open('ab') as f:f.write(answer)
    done=hook.observe(path,native_payload(binding,'Stop'),reader=reader,private=lambda p:True,
        now=1796180402)
    return pending,done


def require_fresh_journal_capability(runtime):
    # The real no-clobber journal needs hard links. Keep the complete test on
    # capable tokens; do not replace its publication primitive inside AppContainer.
    probe=runtime/'hardlink-capability-source';alias=runtime/'hardlink-capability-target'
    probe.write_bytes(b'fixture capability check')
    try:os.link(probe,alias)
    except PermissionError as error:
        if os.name!='nt' or getattr(error,'winerror',None)!=5:raise
        pytest.skip('Windows token denies hard-link creation required by real fresh notification state')
    finally:
        if alias.exists():alias.unlink()
        probe.unlink()


def test_integrated_current_span_durable_ring_and_no_codex_ticket(configured):
    path,binding,reader,transcript=configured
    pending,done=append_turn(path,binding,reader,transcript)
    assert pending['status']=='span_pending' and done['status']=='completion_staged'
    assert done['reply_enabled'] is False and done['native_writer_exclusive'] is False
    state=hook.read_json(hook.cursor_path(binding),hook.MAX_STATE_BYTES,private=lambda p:True)
    assert len(state['completions'])==1 and state['cursor']['pending'] is False
    assert state['completions'][0]['native_turn_id'] is None
    assert not (Path(binding['runtime'])/'instructions').exists()
    assert hook.observe(path,native_payload(binding,'Stop'),reader=reader,private=lambda p:True)['status']=='duplicate_stop'


def test_retained_ring_is_four_per_binding_and_no_history_scan(configured):
    path,binding,reader,transcript=configured
    for index in range(0,10,2):append_turn(path,binding,reader,transcript,index=index)
    state=hook.read_json(hook.cursor_path(binding),hook.MAX_STATE_BYTES,private=lambda p:True)
    assert len(state['completions'])==4
    assert len({v['effect_fingerprint'] for v in state['completions']})==4


def test_stop_without_pre_and_foreign_callback_never_stage(configured):
    path,binding,reader,transcript=configured
    transcript.write_bytes(b''.join(records()))
    with pytest.raises(ValueError):hook.observe(path,native_payload(binding,'Stop'),reader=reader,private=lambda p:True)
    assert not hook.cursor_path(binding).exists()
    reader.refused=True
    with pytest.raises(ValueError):hook.observe(path,native_payload(binding,'PreInvocation'),reader=reader,private=lambda p:True)
    assert not hook.cursor_path(binding).exists()


@pytest.mark.parametrize('field,value',[('conversationId','22222222-2222-4222-8222-222222222222'),
    ('modelName','gemini-other'),('fullyIdle',False),('unknownVendorEvent',True)],
    ids=['foreign-session','wrong-model','extra-field','unknown-field'])
def test_foreign_or_unrecognized_payload_preserves_current_state(configured,field,value):
    path,binding,reader,transcript=configured
    transcript.write_bytes(records()[0])
    value_dict=json.loads(native_payload(binding,'PreInvocation'));value_dict[field]=value
    with pytest.raises(ValueError):hook.observe(path,json.dumps(value_dict).encode(),reader=reader,private=lambda p:True)
    assert not hook.cursor_path(binding).exists()


def test_private_acl_and_modified_hook_are_refused(configured):
    path,binding,reader,transcript=configured
    with pytest.raises(ValueError):hook.load_binding(path,private=lambda p:False)
    Path(binding['hook_file']).write_text('{}',encoding='utf8')
    with pytest.raises(ValueError):hook.load_binding(path,private=lambda p:True)


def test_notification_source_has_no_reply_target_and_claims_once_after_restart(configured):
    path,binding,reader,transcript=configured
    require_fresh_journal_capability(Path(binding['runtime']))
    append_turn(path,binding,reader,transcript)
    sent=[]
    config=NotificationConfig(windows_message_enabled=True,windows_message_target='unit-test-target')
    runtime=Path(binding['runtime'])
    for _ in range(2):
        notifier=EnvironmentNotifier(runtime,config,message_runner=lambda argv,timeout:sent.append(argv) or 0,
            clock=lambda:1796180402)
        result=hook.notify_once(path,reader=reader,notifier=notifier,private=lambda p:True,now=1796180402)
        assert result['reply_enabled'] is False
    assert len(sent)==1
    assert not list(runtime.rglob('*ticket*'))


def test_uncertain_old_notification_does_not_replay_or_block_later_completion(configured):
    path,binding,reader,transcript=configured
    require_fresh_journal_capability(Path(binding['runtime']))
    append_turn(path,binding,reader,transcript)
    attempts=[]
    config=NotificationConfig(windows_message_enabled=True,windows_message_target='unit-test-target')
    def sender(argv,timeout):
        attempts.append(argv)
        if len(attempts)==1:raise OSError('uncertain after possible external attempt')
        return 0
    def run():
        return hook.notify_once(path,reader=reader,
            notifier=EnvironmentNotifier(Path(binding['runtime']),config,message_runner=sender,clock=lambda:1796180402),
            private=lambda p:True,now=1796180402)
    run();assert len(attempts)==1
    append_turn(path,binding,reader,transcript,index=2)
    run();run()
    assert len(attempts)==2  # Exactly one attempt for each independent completion.


def test_failed_current_stop_does_not_block_next_native_user_span(configured):
    path,binding,reader,transcript=configured
    user,answer=records();transcript.write_bytes(user)
    hook.observe(path,native_payload(binding,'PreInvocation'),reader=reader,private=lambda p:True)
    with transcript.open('ab') as f:f.write(answer)
    with pytest.raises(ValueError):hook.observe(path,native_payload(binding,'Stop',terminationReason='USER_CANCELED'),
        reader=reader,private=lambda p:True,now=1796180402)
    append_turn(path,binding,reader,transcript,index=2)
    state=hook.read_json(hook.cursor_path(binding),hook.MAX_STATE_BYTES,private=lambda p:True)
    assert len(state['completions'])==1 and state['cursor']['last_user_index']==2


def test_current_owner_change_and_expiry_do_not_send(configured):
    path,binding,reader,transcript=configured
    append_turn(path,binding,reader,transcript)
    class Notifier:
        def notify(self,event):raise AssertionError('must not send')
    assert hook.notify_once(path,reader=reader,notifier=Notifier(),private=lambda p:True,
        now=1796180402+72*3600)['results']==[]
    reader.refused=True
    with pytest.raises(ValueError):hook.notify_once(path,reader=reader,notifier=Notifier(),private=lambda p:True,now=1796180402)


@pytest.mark.parametrize('change',['effect','native-control','bool-schema','cursor','nonfinite'],
    ids=['effect','native-control','bool-schema','cursor','nonfinite'])
def test_corrupt_durable_state_is_retained_and_not_notified(configured,change):
    path,binding,reader,transcript=configured
    append_turn(path,binding,reader,transcript)
    cursor=hook.cursor_path(binding);state=json.loads(cursor.read_text('utf8'))
    if change=='effect':state['completions'][0]['effect_fingerprint']='f'*64
    elif change=='native-control':state['completions'][0]['native_control']=True
    elif change=='bool-schema':state['schema_version']=True
    elif change=='cursor':state['cursor']['pending']='yes'
    else:state['cursor']['source_born']=float('inf')
    data=json.dumps(state).encode();cursor.write_bytes(data)
    class Notifier:
        def notify(self,event):raise AssertionError('corrupt state must not send')
    with pytest.raises(ValueError):hook.notify_once(path,reader=reader,notifier=Notifier(),private=lambda p:True,now=1796180402)
    assert cursor.read_bytes()==data


def test_install_preserves_unknown_hooks_and_reuses_compatible_binding(tmp_path,monkeypatch):
    home=tmp_path/'home';home.mkdir();monkeypatch.setattr(Path,'home',classmethod(lambda cls:home))
    workspace=tmp_path/'workspace';(workspace/'.agents').mkdir(parents=True)
    runtime=tmp_path/'runtime';runtime.mkdir()
    existing=b'{"user-owned":{"Stop":[{"type":"command","command":"echo retained"}]}}\n'
    target=workspace/'.agents/hooks.json';target.write_bytes(existing)
    reader=SyntheticReader()
    first=hook.install(runtime,workspace,CID,hwnd=77,renderer_pid=2,host_pid=3,backend_pid=4,
        reader=reader,status='unit',launch_argv=['fixture.exe'],private=lambda p:True)
    current=target.read_bytes();binding_bytes=Path(first['binding']).read_bytes()
    assert json.loads(current)['user-owned']==json.loads(existing)['user-owned']
    assert list((workspace/'.agents').glob('hooks.json.watchdog-backup-*'))[0].read_bytes()==existing
    second=hook.install(runtime,workspace,CID,hwnd=77,renderer_pid=2,host_pid=3,backend_pid=4,
        reader=reader,status='unit',private=lambda p:True)
    assert second['status']=='reused' and target.read_bytes()==current
    assert Path(second['binding']).read_bytes()==binding_bytes
