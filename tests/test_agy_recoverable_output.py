"""Retained native IO is data; certification and provider routing stay separate."""
import io
import json
from types import SimpleNamespace
import uuid

import pytest

from codex_watchdog import agy_native as native
from codex_watchdog.agy_coding_result import parse_capture as parse_coding
from codex_watchdog.agy_join_result import parse_join_capture


def stream(cid,cwd,response='Actual scientific answer',*,status='SUCCESS'):
    return [dict(event='init',conversation_id=cid,init=dict(model=native.MODEL,permission_mode='strict',cwd=str(cwd))),
        dict(event='step_update',step_update=dict(conversation_id=cid,step_index=1,step_type='user_input',state='DONE',text='PRIVATE INPUT')),
        dict(event='step_update',step_update=dict(conversation_id=cid,step_index=2,step_type='agent_response',state='DONE',text_delta='Actual progress')),
        dict(event='result',result=dict(conversation_id=cid,status=status,num_turns=1,response=response))]


def raw(rows):return ('\n'.join(json.dumps(row) for row in rows)+'\n').encode()


def test_stderr_downgrades_certification_but_retains_actual_answer(tmp_path):
    cid=str(uuid.uuid4());result=native.parse_capture(raw(stream(cid,tmp_path)),b'unsupported mode; default selected',0,expected_session=cid,cwd=tmp_path)
    assert result['outcome']=='uncertain' and 'response' not in result
    assert result['delivery_text']=='Actual scientific answer' and result['delivery_kind']=='assistant_text'
    assert 'stderr_present' in result['verification_warnings']


def test_print_timeout_and_missing_final_preserve_only_actual_assistant_progress(tmp_path):
    cid=str(uuid.uuid4());rows=stream(cid,tmp_path)[:-1]
    rows[2]['step_update'].update(state='ACTIVE',text_delta='Partial actual result')
    result=native.parse_capture(raw(rows),b'AGY_ERROR {"reason":"print_timeout"}',0,expected_session=cid,cwd=tmp_path)
    assert result['outcome']=='uncertain' and result['delivery_kind']=='progress'
    assert result['delivery_text']=='Partial actual result' and 'PRIVATE INPUT' not in result['delivery_text']
    assert {'stderr_present','print_timeout','missing_final_response'}<=set(result['verification_warnings'])


@pytest.mark.parametrize('fault',['missing_model','wrong_effort','nonzero','denied_tool','git_without_final'])
def test_abnormal_turns_have_grounded_warning_and_retained_current_text(tmp_path,fault):
    cid=str(uuid.uuid4());rows=stream(cid,tmp_path);code=0
    if fault=='missing_model':rows[0]['init'].pop('model')
    if fault=='wrong_effort':rows[0]['init']['effort']='low'
    if fault=='nonzero':code=7
    if fault in ('denied_tool','git_without_final'):
        rows.insert(2,dict(event='step_update',step_update=dict(conversation_id=cid,step_index=2,
            step_type='tool',state='DONE',tool_name='run_command',tool_info=dict(name='run_command',
                parameters=dict(CommandLine='PRIVATE COMMAND'),output='Command exited with code 0.',
                denied=fault=='denied_tool'))))
        rows[3]['step_update']['step_index']=3
    if fault=='git_without_final':rows.pop()
    result=native.parse_capture(raw(rows),b'',code,expected_session=cid,cwd=tmp_path,expected_effort='high')
    assert result['outcome']=='uncertain' and result['delivery_text']
    assert 'PRIVATE' not in result['delivery_text']
    warning={'missing_model':'model_or_effort_unconfirmed','wrong_effort':'model_or_effort_unconfirmed',
        'nonzero':'nonzero_exit','denied_tool':'tool_error_or_denial','git_without_final':'missing_final_response'}[fault]
    assert warning in result['verification_warnings']


def test_foreign_conversation_content_is_never_recovered(tmp_path):
    cid=str(uuid.uuid4());rows=stream(cid,tmp_path,response='FOREIGN PRIVATE ANSWER')
    rows[-1]['result']['conversation_id']=str(uuid.uuid4())
    result=native.parse_capture(raw(rows),b'',0,expected_session=cid,cwd=tmp_path)
    assert result['outcome']=='uncertain' and result['delivery_text']=='' and result['delivery_kind']=='none'
    assert 'foreign_session_output' in result['verification_warnings']


def test_no_readable_text_and_unstructured_config_are_not_fabricated(tmp_path):
    cid=str(uuid.uuid4())
    for stdout in (b'',b'{"secret_config":"PRIVATE CONFIG"}',b'PRIVATE UNSTRUCTURED CONFIG'):
        result=native.parse_capture(stdout,b'PRIVATE DIAGNOSTIC',1,expected_session=cid,cwd=tmp_path)
        assert result['delivery_text']=='' and result['delivery_kind']=='none'
        assert 'response' not in result


def test_bounded_excerpt_is_labeled_and_thought_tool_dump_not_forwarded(tmp_path):
    cid=str(uuid.uuid4());rows=stream(cid,tmp_path,response='Science '*4000)
    rows.insert(2,dict(event='step_update',step_update=dict(conversation_id=cid,step_index=2,
        step_type='agent_thought',state='DONE',text_delta='PRIVATE REASONING')))
    result=native.parse_capture(raw(rows),b'',0,expected_session=cid,cwd=tmp_path)
    assert len(result['delivery_text'])<=native.MAX_DELIVERY_TEXT and '[Truncated:' in result['delivery_text']
    assert 'output_truncated' in result['verification_warnings'] and 'PRIVATE' not in result['delivery_text']


def test_join_and_legacy_coding_parsers_keep_uncertain_text(tmp_path):
    cid=str(uuid.uuid4());stdout=raw(stream(cid,tmp_path))
    policy=dict(capabilities=dict(git_wake=True,native_tools=['run_command']),policy=dict(agentMode=''),
        policy_sha256='a'*64,expected_permission_mode='request-review')
    joined=parse_join_capture(stdout,b'warning',0,native_policy=policy,expected_session=cid,cwd=tmp_path,
        expected_model=native.MODEL,expected_effort='high')
    coded=parse_coding(stdout,b'warning',0,expected_session=cid,cwd=tmp_path,grant={})
    assert all(r['outcome']=='uncertain' and r['delivery_text']=='Actual scientific answer' for r in (joined,coded))


@pytest.mark.parametrize('fault',['deadline','output_limit'])
def test_owned_run_retains_bounded_capture_on_early_failure_without_kill(tmp_path,monkeypatch,fault):
    cid=str(uuid.uuid4());stdout=raw(stream(cid,tmp_path)[:-1])
    if fault=='output_limit':stdout+=b'x'*300000
    class Child:
        def __init__(self):
            self.stdin=io.BytesIO();self.stdout=io.BytesIO(stdout);self.stderr=io.BytesIO()
            self.pid=12345;self.returncode=0;self.polls=0
        def poll(self):self.polls+=1;return None if self.polls<4 else 0
        def wait(self,**kwargs):return 0
        def kill(self):pytest.fail('graceful-only original native must not be killed')
    child=Child();clock=iter([0,10,10,10,10])
    monkeypatch.setattr(native.subprocess,'Popen',lambda *a,**k:child)
    monkeypatch.setattr(native,'process_identity',lambda pid:dict(pid=pid,birth='fixture'))
    monkeypatch.setattr(native,'time',SimpleNamespace(monotonic=lambda:next(clock,10),sleep=lambda delay:None))
    from codex_watchdog import agy_presence
    monkeypatch.setattr(agy_presence,'busy',lambda session:False)
    worker=native.AgyNative(tmp_path/'agy','a','b',tmp_path,timeout=1)
    worker.terminate_owned_child=False;worker.preflight=lambda:None;worker.check_session=lambda session:None
    captures=[]
    result=worker.run('approved useful current task',session=cid,before_feed=lambda identity:None,capture_sink=captures.append)
    assert result['outcome']=='uncertain' and result['delivery_text']=='Actual progress'
    assert result['native_process']['pid']==12345 and captures
    assert len(captures[0]['stdout'].encode())<=262144
    assert 'deadline_exceeded' in result['verification_warnings']
    if fault=='output_limit':assert 'output_truncated' in result['verification_warnings']


def test_normal_verified_result_is_unchanged_and_has_same_recoverable_answer(tmp_path):
    cid=str(uuid.uuid4());result=native.parse_capture(raw(stream(cid,tmp_path)),b'',0,expected_session=cid,cwd=tmp_path)
    assert result['outcome']=='completed' and result['response']==result['delivery_text']=='Actual scientific answer'
    assert result['verification_warnings']==[]


def test_truncated_result_line_retains_completed_current_assistant_frames(tmp_path):
    cid=str(uuid.uuid4());rows=stream(cid,tmp_path)
    stdout=raw(rows[:-1])+b'{"event":"result","result":{"response":"incomplete'
    result=native.parse_capture(stdout,b'',0,expected_session=cid,cwd=tmp_path)
    assert result['outcome']=='uncertain' and result['delivery_text']=='Actual progress'
    assert {'missing_final_response','parse_uncertain'}<=set(result['verification_warnings'])


def test_known_vendor_status_and_finish_reason_are_retained_without_certifying(tmp_path):
    cid=str(uuid.uuid4());rows=stream(cid,tmp_path,status='PARTIAL')
    rows[-1]['result']['finish_reason']='print_timeout'
    result=native.parse_capture(raw(rows),b'',0,expected_session=cid,cwd=tmp_path)
    assert result['outcome']=='uncertain' and result['native_status']=='PARTIAL'
    assert result['native_finish_reason']=='print_timeout' and 'print_timeout' in result['verification_warnings']
