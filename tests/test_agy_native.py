import copy
import json
import uuid

import pytest

from codex_watchdog.agy_native import parse_capture, MODEL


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


@pytest.mark.parametrize('fault', ['missing_model','wrong_model','wrong_permission','wrong_session',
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


def test_cross_conversation_result_never_accepted():
    assert parse(stream(str(uuid.uuid4())), expected_session=str(uuid.uuid4()))['outcome'] == 'uncertain'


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
