"""Real indexed polling SQL under growing historical and equal-time groups."""
import sqlite3
import uuid

import pytest

from codex_watchdog import agy_discovery_index as module,agy_catalog
from codex_watchdog.agent_dispatch import AgentUnavailable


@pytest.fixture
def indexed(tmp_path,monkeypatch):
    monkeypatch.setattr(agy_catalog,'private_path',lambda path:True)
    path=tmp_path/'vendor.sqlite3'
    with sqlite3.connect(path) as db:
        db.execute('CREATE TABLE conversation_summaries(conversation_id TEXT PRIMARY KEY,last_modified_time TEXT,title TEXT,raw_summary BLOB)')
        db.execute('CREATE INDEX '+module.INDEX+' ON conversation_summaries(last_modified_time)')
    return path


@pytest.mark.parametrize('history',[100,10000,100000])
def test_tied_history_uses_rowid_seek_and_constant_work(indexed,history):
    with sqlite3.connect(indexed) as db:
        db.executemany('INSERT INTO conversation_summaries VALUES(?,?,?,?)',
            ((str(uuid.uuid4()),'time-a','FORBIDDEN TITLE',b'FORBIDDEN HISTORY') for _ in range(history)))
        db.execute('INSERT INTO conversation_summaries VALUES(?,?,?,?)',(str(uuid.uuid4()),'time-b','FORBIDDEN',b'FORBIDDEN'))
    before=indexed.read_bytes();metrics=[]
    upper=module.watermark(indexed)
    rows=module.page(indexed,['time-a',history-10],upper,8,metrics=metrics)
    assert len(rows)==8 and rows[0]['cursor']==['time-a',history-9]
    rows2=module.page(indexed,rows[-1]['cursor'],upper,8,metrics=metrics)
    assert len(rows2)==3 and rows2[-1]['cursor']==upper
    assert max(entry['vm_steps_upper_bound'] for entry in metrics)<1000
    assert all('SEARCH' in entry['plan'][0][-1] for entry in metrics)
    assert all(not any(name in entry['query'] for name in ('title','raw_summary','preview')) for entry in metrics)
    assert indexed.read_bytes()==before


def test_snapshot_excludes_later_rows_and_later_tick_can_see_them(indexed):
    with sqlite3.connect(indexed) as db:
        for n in range(10):db.execute('INSERT INTO conversation_summaries VALUES(?,?,?,?)',(str(uuid.uuid4()),'same-time','private',b'private'))
    upper=module.watermark(indexed)
    with sqlite3.connect(indexed) as db:db.execute('INSERT INTO conversation_summaries VALUES(?,?,?,?)',(str(uuid.uuid4()),'same-time','private',b'private'))
    result=module.page(indexed,['same-time',0],upper,64)
    assert len(result)==10 and result[-1]['cursor']==upper
    later=module.page(indexed,upper,module.watermark(indexed),64)
    assert len(later)==1 and later[0]['cursor']>upper


def test_missing_expected_index_refuses_instead_of_history_scan(indexed):
    with sqlite3.connect(indexed) as db:db.execute('DROP INDEX '+module.INDEX)
    with pytest.raises(sqlite3.OperationalError):module.watermark(indexed)


def test_scan_budget_is_not_an_unbounded_filter_or_custom_index(indexed):
    with pytest.raises(ValueError):module.page(indexed,['',0],['z',1],100000)
    with pytest.raises(AgentUnavailable):module.page(indexed,['x',-1],['z',1])
