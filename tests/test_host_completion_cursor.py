"""Current native identifiers survive monitor restart and unsafe metadata."""
from datetime import datetime,timedelta,timezone
import json
import uuid

import pytest

from codex_watchdog.host_completion import HostCompletions,CURSOR
from codex_watchdog.stop_snapshots import StopSnapshots
from codex_watchdog.storage import InstructionStore


@pytest.fixture
def current(tmp_path,monkeypatch):
    runtime=tmp_path/'runtime';repo=tmp_path/'repo';repo.mkdir()
    session=str(uuid.uuid4());clock=[datetime.now(timezone.utc)]
    monkeypatch.setattr('codex_watchdog.stop_snapshots.utc_now',lambda:clock[0].isoformat())
    snapshots=StopSnapshots(runtime)
    def publish():
        clock[0]+=timedelta(seconds=60)
        turn,invocation=str(uuid.uuid4()),str(uuid.uuid4());at=clock[0].isoformat()
        event=dict(schema_version=1,event_type='Stop',outcome='grace_expired_parked',audit_id=invocation,
            invocation_id=invocation,session_id=session,turn_id=turn,workspace=str(repo.resolve()),
            hook_started_at=at,hook_completed_at=at,recorded_at=at,
            last_assistant_message_available=True,last_output_chars=6)
        assert snapshots.publish(event)
        InstructionStore._atomic_json(runtime/'transient/stop-output'/(invocation+'.json'),dict(
            schema_version=1,invocation_id=invocation,session_id=session,turn_id=turn,
            workspace=str(repo.resolve()),last_assistant_message='output',last_output_chars=6))
        return event
    def observe(state):
        return HostCompletions(runtime).observe(state,session,repo,None,clock[0],60)
    return runtime,repo,session,clock,snapshots,publish,observe


def test_uuid_cursor_survives_restart_and_later_original_turn_progresses(current):
    runtime,repo,session,clock,snapshots,publish,observe=current;state={}
    assert observe(state) is None
    first=publish();assert observe(state)['turn_id']==first['turn_id']
    state['last_completion_turn']=first['turn_id']
    assert state[CURSOR]['seen']==first['invocation_id'] and observe(state) is None
    second=publish();assert observe(state)['turn_id']==second['turn_id']
    assert state[CURSOR]['seen']==second['invocation_id']


@pytest.mark.parametrize('field',['session_id','workspace','turn_id','invocation_id'])
def test_invalid_current_metadata_does_not_poison_later_uuid_cursor(current,field):
    runtime,repo,session,clock,snapshots,publish,observe=current;state={}
    assert observe(state) is None
    bad=publish();path=snapshots.path(session,repo)
    raw=json.loads(path.read_text('utf8'));raw['event'][field]='invalid'
    InstructionStore._atomic_json(path,raw)
    assert observe(state) is None
    good=publish();assert observe(state)['turn_id']==good['turn_id']
    assert state[CURSOR]['seen']==good['invocation_id']
