import json
from pathlib import Path

import pytest

from codex_watchdog.antigravity_cursor import (last_complete_record, TranscriptFile,
    begin_span, finish_span, source_time)

CID = '11111111-1111-4111-8111-111111111111'
MODEL = 'gemini-4-neon-high'


def records(index=0, prompt='approved input', response='approved answer'):
    user = dict(step_index=index, source='USER_EXPLICIT', type='USER_INPUT', status='DONE',
        created_at='2026-12-02T03:00:00Z', content='<USER_REQUEST>\n' + prompt +
            '\n</USER_REQUEST>\n<ADDITIONAL_METADATA>\ncontext\n</ADDITIONAL_METADATA>')
    answer = dict(step_index=index+1, source='MODEL', type='PLANNER_RESPONSE', status='DONE',
        created_at='2026-12-02T03:00:01Z', content=response, model=MODEL)
    encode = lambda v: (json.dumps(v) + '\n').encode()
    return encode(user), encode(answer)


def payload(phase='PreInvocation', **changes):
    value = dict(conversationId=CID, modelName=MODEL, lastUserInput='approved input',
        hookEventName=phase, invocationNum=0, initialNumSteps=1)
    if phase == 'Stop':
        value.update(terminationReason='NO_TOOL_CALL', executionNum=0, fullyIdle=True,
            continuationActive=False, error='')
    value.update(changes)
    return value


@pytest.mark.parametrize('data,start,line', [(b'one\n',0,b'one'),(b'old\nnew\n',4,b'new')], ids=['first','later'])
def test_exact_last_line(data,start,line):
    calls=[]
    assert last_complete_record(lambda o,n: calls.append((o,n)) or data[o:o+n], len(data)) == (start,line)
    assert calls == [(0,len(data))]


def test_history_growth_cost_is_one_fixed_64k_read():
    size=10**12; tail=b'x'*(65536-5)+b'\nnew\n';calls=[]
    def read(offset,count):
        calls.append((offset,count));return tail
    assert last_complete_record(read,size)==(size-4,b'new')
    assert calls==[(size-65536,65536)]


@pytest.mark.parametrize('data', [b'',b'partial',b'\n',b'one\n\n',b'one\r\n'],
                         ids=['empty','partial','blank','blank-tail','crlf'])
def test_invalid_tail_refused(data):
    with pytest.raises(ValueError): last_complete_record(lambda o,n:data[o:o+n],len(data))


@pytest.mark.parametrize('size,limit',[(True,20),(1,True),(-1,20),(1,65537)],ids=['bool-size','bool-limit','negative','over-budget'])
def test_invalid_tail_budgets(size,limit):
    with pytest.raises(ValueError): last_complete_record(lambda o,n:b'\n',size,limit)


def test_short_foreign_or_oversized_read_refuses():
    for read,size in ((lambda o,n:b'x\n',3),(lambda o,n:'x\n',2),(lambda o,n:b'x'*65535+b'\n',100000)):
        with pytest.raises(ValueError): last_complete_record(read,size)


def pending_file(tmp_path):
    p=tmp_path/'native.jsonl';user,answer=records();p.write_bytes(user)
    with TranscriptFile(p) as f: pending=begin_span(f,payload(),{})
    return p,pending,user,answer


def test_real_file_append_correlates_current_span_and_keeps_native_ids_absent(tmp_path):
    p,pending,user,answer=pending_file(tmp_path)
    with p.open('ab') as f: f.write(answer)
    with TranscriptFile(p) as f: cursor,completed=finish_span(f,payload('Stop'),pending,now=pending['source_born']+2)
    assert cursor['pending'] is False and cursor['offset']==len(user+answer)
    assert completed['response']=='approved answer'
    assert completed['native_turn_id'] is None and completed['native_event_id'] is None
    assert completed['native_writer_exclusive'] is False and completed['executable_reply_ticket'] is False


def test_stop_without_pre_or_changed_prompt_refuses(tmp_path):
    p,pending,user,answer=pending_file(tmp_path)
    with p.open('ab') as f:f.write(answer)
    for state,stop in (({},payload('Stop')),(pending,payload('Stop',lastUserInput='different'))):
        with TranscriptFile(p) as f, pytest.raises(ValueError):finish_span(f,stop,state,now=pending['source_born']+2)


@pytest.mark.parametrize('changes',[{'terminationReason':'USER_CANCELED'},{'fullyIdle':False},
    {'continuationActive':True},{'executionNum':1},{'error':'failed'}],
    ids=['cancel','background','continuation','extra-pass','error'])
def test_unsupported_stop_does_not_complete(tmp_path,changes):
    p,pending,user,answer=pending_file(tmp_path)
    with p.open('ab') as f:f.write(answer)
    with TranscriptFile(p) as f,pytest.raises(ValueError):
        finish_span(f,payload('Stop',**changes),pending,now=pending['source_born']+2)


def test_file_replacement_growth_and_stale_source_refused(tmp_path):
    p,pending,user,answer=pending_file(tmp_path)
    replacement=tmp_path/'replacement';replacement.write_bytes(user+answer);replacement.replace(p)
    with TranscriptFile(p) as f,pytest.raises(ValueError):finish_span(f,payload('Stop'),pending,now=pending['source_born']+2)
    with TranscriptFile(p) as f:
        p.write_bytes(user)
        with pytest.raises(ValueError):f.stable()
    p.write_bytes(user)
    with TranscriptFile(p) as f:pending=begin_span(f,payload(),{})
    with p.open('ab') as f:f.write(answer)
    with TranscriptFile(p) as f,pytest.raises(ValueError):finish_span(f,payload('Stop'),pending,now=pending['source_born']+72*3600+1)


def test_foreign_user_and_ordinal_do_not_arm(tmp_path):
    p=tmp_path/'native';p.write_bytes(records()[0])
    for changes in ({'lastUserInput':'foreign'},{'initialNumSteps':2},{'invocationNum':True}):
        with TranscriptFile(p) as f,pytest.raises(ValueError):begin_span(f,payload(**changes),{})
