import copy
import json
import uuid

import pytest

from codex_watchdog.agy_native import parse_capture, MODEL, MAX_NATIVE_EVENTS


def test_explicit_per_attempt_model_is_validated_without_loosening_legacy_default():
    session = str(uuid.uuid4())
    rows = stream(session)
    rows[0]['init']['model'] = 'gemini-4-carbon-medium'
    assert parse(rows, expected_session=session, expected_model='gemini-4-carbon-medium')['outcome'] == 'completed'
    assert parse(rows, expected_session=session)['outcome'] == 'uncertain'
    rows[0]['init']['model'] = MODEL
    assert parse(rows, expected_model='gemini-4-carbon-medium')['outcome'] == 'uncertain'


@pytest.mark.parametrize('model', ['','auto','latest','default','gemini-auto','gemini-latest',
    'gemini-default','gemini-4-carbon-medium\n','gemini-4-carbon-medium --other','claude-opus-5-5'])
def test_invalid_attempt_model_refuses_before_any_native_child(tmp_path, monkeypatch, model):
    import subprocess
    from codex_watchdog.agy_native import AgyNative
    from codex_watchdog.agent_dispatch import AgentUnavailable
    native = AgyNative(tmp_path/'native', 'unused', 'unused', tmp_path)
    monkeypatch.setattr(subprocess, 'Popen', lambda *a, **k: pytest.fail('unexpected native process'))
    with pytest.raises(AgentUnavailable, match='exact_attempt_model_required'):
        native.run('fixture', before_feed=lambda _: None, expected_model=model)


def stream(session):
    return [dict(event='init', conversation_id=session, init=dict(model=MODEL, permission_mode='strict')),
            dict(event='step_update', step_update=dict(conversation_id=session, step_index=0,
                 step_type='user_input', state='DONE')),
            dict(event='step_update', step_update=dict(conversation_id=session, step_index=1,
                 step_type='agent_response', state='DONE', text_delta='answer')),
            dict(event='result', result=dict(conversation_id=session, status='SUCCESS', response='answer',
                                            num_turns=1, usage={}))]


def parse(rows, **kwargs):
    return parse_capture(('\n'.join(json.dumps(row) for row in rows) + '\n').encode(), b'', 0, **kwargs)


def test_exact_native_result_carries_session_and_model():
    session = str(uuid.uuid4())
    result = parse(stream(session), expected_session=session)
    assert result['outcome'] == 'completed'
    assert result['conversation_id'] == session
    assert result['model'] == MODEL
    assert result['original_gui_attach'] is False


@pytest.mark.parametrize('value',[None,'','.'])
def test_inline_native_identity_cannot_infer_missing_cwd_from_daemon(tmp_path,monkeypatch,value):
    monkeypatch.chdir(tmp_path);rows=stream(str(uuid.uuid4()))
    if value is not None:rows[0]['init']['cwd']=value
    assert parse(rows,cwd=tmp_path)['outcome']=='uncertain'


def test_normal_chunked_progress_has_a_larger_still_finite_frame_budget():
    rows=stream(str(uuid.uuid4()));active=copy.deepcopy(rows[2]);active['step_update']['state']='ACTIVE'
    rows[2:2]=[active]*300
    assert parse(rows)['outcome']=='completed'
    rows[2:2]=[active]*MAX_NATIVE_EVENTS
    assert parse(rows)['outcome']=='uncertain'


@pytest.mark.parametrize('fault', ['missing_model','wrong_model','wrong_session',
    'tool','denied_tool','subagent','missing_result','duplicate_init','after_result','empty_response',
    'oversized_response','bad_turn','bad_json','duplicate_json_key'])
def test_bad_native_evidence_is_terminal_for_only_that_action(fault):
    session = str(uuid.uuid4())
    rows = stream(session)
    if fault == 'missing_model':
        del rows[0]['init']['model']
    elif fault == 'wrong_model':
        rows[0]['init']['model'] = 'auto'
    elif fault == 'wrong_permission':
        rows[0]['init']['permission_mode'] = 'always-proceed'
    elif fault == 'wrong_session':
        rows[-1]['result']['conversation_id'] = str(uuid.uuid4())
    elif fault in ('tool', 'denied_tool'):
        rows[2]['step_update'].update(step_type='tool', tool_info=dict(error='permission_denied'))
    elif fault == 'subagent':
        rows[2]['step_update']['subagent_info'] = dict(subagents=['other'])
    elif fault == 'missing_result':
        rows.pop()
    elif fault == 'duplicate_init':
        rows.insert(1, rows[0])
    elif fault == 'after_result':
        rows.append(rows[2])
    elif fault == 'empty_response':
        rows[-1]['result']['response'] = ''
    elif fault == 'oversized_response':
        rows[-1]['result']['response'] = 'a' * 8193
    elif fault == 'bad_turn':
        rows[-1]['result']['num_turns'] = True
    elif fault == 'bad_json':
        assert parse_capture(b'{', b'', 0)['outcome'] == 'uncertain'
        return
    elif fault == 'duplicate_json_key':
        assert parse_capture(b'{"event":"init","event":"result"}\n{}', b'', 0)['outcome'] == 'uncertain'
        return
    assert parse(rows, expected_session=session)['outcome'] == 'uncertain'
    assert parse(stream(session), expected_session=session)['outcome'] == 'completed'


def test_native_print_timeout_diagnostic_overrides_exit_zero_success():
    rows = stream(str(uuid.uuid4()))
    stdout = ('\n'.join(json.dumps(row) for row in rows) + '\n').encode()
    result = parse_capture(stdout, b'AGY_ERROR {"reason":"print_timeout"}', 0)
    assert result['outcome'] == 'uncertain'
    assert 'response' not in result


@pytest.mark.parametrize('mode',['strict','request-review','proceed-in-sandbox','always-proceed'])
def test_native_permission_mode_is_reported_without_watchdog_approval_policy(mode):
    session=str(uuid.uuid4())
    rows=stream(session)
    rows[0]['init']['permission_mode']=mode
    result=parse(rows,expected_session=session)
    assert result['outcome']=='completed' and result['permission_mode']==mode
    assert not any(key.endswith('_sha256') for key in result)


def test_cross_conversation_result_never_accepted():
    assert parse(stream(str(uuid.uuid4())), expected_session=str(uuid.uuid4()))['outcome'] == 'uncertain'


def test_native_owned_resume_omits_model_and_permission_overrides(tmp_path,monkeypatch):
    import io
    from types import SimpleNamespace
    from codex_watchdog import agy_native as module
    session=str(uuid.uuid4())
    rows=stream(session)
    rows[0]['init']['model']='gemini-4-carbon-high'
    rows[0]['init']['cwd']=str(tmp_path.resolve())
    child=SimpleNamespace(stdin=io.BytesIO(),stdout=io.BytesIO(('\n'.join(json.dumps(row) for row in rows)+'\n').encode()),
        stderr=io.BytesIO(),pid=12345,returncode=0,poll=lambda:0,wait=lambda **kw:0)
    commands=[]
    monkeypatch.setattr(module.subprocess,'Popen',lambda command,**kw:commands.extend(command) or child)
    monkeypatch.setattr(module,'process_identity',lambda pid:dict(pid=pid,birth='fixture'))
    native=module.AgyNative(tmp_path/'agy','stale','stale',tmp_path)
    native.preflight=lambda:None
    native.check_session=lambda cid:None
    monkeypatch.setattr('codex_watchdog.agy_presence.busy',lambda cid:False)
    result=native.run('authorized existing work',session=session,before_feed=lambda process:None,expected_model=None)
    assert result['outcome']=='completed' and result['model']=='gemini-4-carbon-high'
    assert '--conversation' in commands and session in commands
    assert not {'--model','--settings','--sandbox','--mode'} & set(commands)


def test_denied_actions_cannot_hide_in_an_otherwise_valid_zero_exit_result():
    rows=stream(str(uuid.uuid4()))
    rows[-1]['result']['denied_actions']=[dict(action='command',display_name='Bash')]
    result=parse(rows)
    assert result['outcome']=='uncertain' and 'response' not in result


def test_native_resume_system_message_and_chunked_response():
    # CLI1.5.22 actual capture: resume emits a non-tool system_message between
    # this input and the new response. Historical claimed turns are not replayed.
    session = str(uuid.uuid4())
    rows = stream(session)
    rows[1]['step_update']['step_index'] = 11
    rows[2]['step_update']['step_index'] = 13
    rows.insert(2, dict(event='step_update', step_update=dict(conversation_id=session,
        step_index=12, step_type='system_message', state='DONE', duration_seconds=0)))
    chunk = copy.deepcopy(rows[3])
    chunk['step_update'].update(state='ACTIVE', text_delta='an')
    rows.insert(3, chunk)
    result = parse(rows, expected_session=session)
    assert result['outcome'] == 'completed'
    assert result['native_user_step_index'] == 11
    assert result['native_response_step_index'] == 13
    rows[2]['step_update']['tool_info'] = dict(name='run_command')
    assert parse(rows, expected_session=session)['outcome'] == 'uncertain'


@pytest.mark.parametrize('fault',['deadline','output_budget','before_feed'])
def test_graceful_only_policy_never_kills_the_owned_native_writer(tmp_path,monkeypatch,fault):
    import io
    from types import SimpleNamespace
    from codex_watchdog import agy_native as module
    class Child:
        def __init__(self):
            self.stdin=io.BytesIO();self.stdout=io.BytesIO(b'x'*300000 if fault=='output_budget' else b'not a vendor stream')
            self.stderr=io.BytesIO();self.pid=12345;self.returncode=0;self.polls=0;self.waited=False
        def poll(self):
            self.polls+=1
            return None if self.polls<4 else 0
        def wait(self,**kwargs):self.waited=True;return 0
        def kill(self):pytest.fail('graceful policy must never kill a native child')
    child=Child()
    argv=[]
    def launch(command,**kwargs):
        argv.extend(command)
        return child
    monkeypatch.setattr(module.subprocess,'Popen',launch)
    monkeypatch.setattr(module,'process_identity',lambda pid:dict(pid=pid,birth='fixture'))
    clock=iter([0,10,10,10,10,10])
    monkeypatch.setattr(module,'time',SimpleNamespace(monotonic=lambda:next(clock,10),sleep=lambda delay:None))
    native=module.AgyNative(tmp_path/'agy','a','b',tmp_path,timeout=1)
    native.terminate_owned_child=False;native.preflight=lambda:None
    def claim(process):
        if fault=='before_feed':raise OSError('durable pre-feed failure')
    if fault=='before_feed':
        with pytest.raises(OSError):native.run('not submitted',before_feed=claim)
    else:
        result=native.run('reviewed finite input',before_feed=claim)
        assert result['outcome']=='uncertain' and result['automatic_retry'] is False
    assert child.waited and child.stdin.closed
    assert '--settings' not in argv and '--sandbox' not in argv and '--mode' not in argv
