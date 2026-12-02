"""Native D572 record shape with synthetic non-sensitive contents only."""
import hashlib
import json

import pytest

from codex_watchdog.antigravity_transcript import correlate_span, NativeSpanRefused

SID = '11111111-1111-4111-8111-111111111111'
MODEL = 'gemini-4-neon-high'


@pytest.fixture
def span():
    rows = [dict(step_index=0, source='USER_EXPLICIT', type='USER_INPUT', status='DONE',
        created_at='2026-12-02T02:14:37Z', content='Synthetic approved test task.'),
        dict(step_index=1, source='MODEL', type='PLANNER_RESPONSE', status='DONE',
        created_at='2026-12-02T02:14:37Z', content='TEST_OK\n', model=MODEL,
        input_tokens=10, cache_read_tokens=0, output_tokens=2)]
    stop = dict(hookEventName='Stop', conversationId=SID, modelName=MODEL,
        executionNum=0, fullyIdle=True, continuationActive=False, error='',
        terminationReason='NO_TOOL_CALL')
    return rows, stop


def parse(span, raw=None, **updates):
    rows, stop = span
    kwargs = dict(conversation_id=SID, model=MODEL, first_step_index=0,
        user_content_sha256=hashlib.sha256(rows[0]['content'].encode()).hexdigest())
    kwargs.update(updates)
    raw = b''.join(json.dumps(item).encode() + b'\n' for item in rows) if raw is None else raw
    return correlate_span(raw, stop, **kwargs)


def test_native_record_shape_returns_output_without_inventing_identity(span):
    result = parse(span)
    assert result['response'] == 'TEST_OK\n' and result['usage']['input_tokens'] == 10
    assert result['native_turn_id'] is None and result['native_event_id'] is None
    assert not result['owner_authenticated'] and not result['executable_reply_ticket']
    assert result['correlation_kind'] == 'bounded_native_transcript_span'


@pytest.mark.parametrize('change', [dict(conversationId='other'), dict(modelName='other'),
    dict(fullyIdle=False), dict(continuationActive=True), dict(executionNum=1),
    dict(executionNum=True), dict(error='failed'), dict(terminationReason='MAX_INVOCATIONS'),
    dict(terminationReason='FUTURE_REASON')])
def test_foreign_or_nonterminal_stop_is_not_completion(span, change):
    span[1].update(change)
    with pytest.raises(NativeSpanRefused):
        parse(span)


@pytest.mark.parametrize('which,field,value', [(0,'step_index',True), (1,'step_index',7),
    (0,'source','MODEL'), (1,'type','TOOL_CALL'), (1,'status','ERROR'),
    (1,'model','gemini-other'), (1,'tool_info',{}), (1,'content',''),
    (1,'content','\ud800'), (1,'input_tokens',True), (1,'output_tokens',-1),
    (0,'created_at',None)])
def test_unsupported_or_mixed_steps_are_refused(span, which, field, value):
    span[0][which][field] = value
    with pytest.raises(NativeSpanRefused):
        parse(span)


@pytest.mark.parametrize('raw', [b'x'*65537, b'{}', b'{}\n', b'{"x":1,"x":2}\n{}\n',
    b'{"x":1e999}\n{}\n', b'{"x":NaN}\n{}\n', b'\xff\n{}\n'],
    ids=['oversized','partial','one-record','duplicate','overflow','nonfinite','utf8'])
def test_bounded_malformed_spans_are_refused(span, raw):
    with pytest.raises(NativeSpanRefused):
        parse(span, raw)


def test_extra_turn_and_different_user_digest_are_refused(span):
    with pytest.raises(NativeSpanRefused, match='different_user'):
        parse(span, user_content_sha256='0'*64)
    span[0].append(dict(span[0][0], step_index=2))
    with pytest.raises(NativeSpanRefused, match='two_record_span'):
        parse(span)
