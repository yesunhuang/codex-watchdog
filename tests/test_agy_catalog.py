import hashlib
import json
from pathlib import Path
import sqlite3
import uuid

import pytest

from codex_watchdog import agy_catalog as catalog
from codex_watchdog.agent_dispatch import AgentUnavailable
from codex_watchdog.agy_headless import HeadlessBackend
from codex_watchdog.storage import InstructionStore
from test_agy_headless import backend


@pytest.fixture(autouse=True)
def fixture_acl(monkeypatch):
    # Actual ACL/native-holder acceptance is separate from this catalog fixture.
    monkeypatch.setattr(catalog,'private_path',lambda path:True)


@pytest.fixture
def vendor(tmp_path):
    cwd = tmp_path/'native-workspace';cwd.mkdir()
    path = tmp_path/'vendor.sqlite3'
    session = str(uuid.uuid4())
    with sqlite3.connect(path) as db:
        db.execute('CREATE TABLE conversation_summaries(conversation_id TEXT PRIMARY KEY,'
            'step_count INTEGER,workspace_uris TEXT,status TEXT,not_fully_idle INTEGER,killed INTEGER,'
            'last_user_input_step_index INTEGER,app_data_dir TEXT,title TEXT,preview TEXT)')
        db.execute('INSERT INTO conversation_summaries VALUES (?,?,?,?,?,?,?,?,?,?)',
            (session,4,json.dumps([cwd.as_uri()]),'CASCADE_RUN_STATUS_IDLE',0,0,1,'antigravity-cli',
             'PRIVATE TITLE MUST NOT BE SELECTED','PRIVATE PROMPT MUST NOT BE SELECTED'))
    return path, session, cwd


def test_exact_catalog_lookup_is_read_only_and_never_returns_text(vendor):
    path, session, cwd = vendor
    before = path.read_bytes()
    value = catalog.vendor_session(session,cwd,database=path)
    assert value['conversation_id']==session and value['idle']
    assert value['indexed_exact_lookup'] and value['step_count']==4
    assert 'PRIVATE' not in json.dumps(value)
    assert path.read_bytes()==before


@pytest.mark.parametrize('fault', ['missing','wrong_workspace','foreign_app','killed','malformed_uris','no_index'])
def test_missing_foreign_or_unindexed_vendor_metadata_refuses_without_substitution(vendor,tmp_path,fault):
    path,session,cwd=vendor
    with sqlite3.connect(path) as db:
        if fault=='missing':db.execute('DELETE FROM conversation_summaries')
        elif fault=='wrong_workspace':
            other=tmp_path/'other';other.mkdir()
            db.execute('UPDATE conversation_summaries SET workspace_uris=?',(json.dumps([other.as_uri()]),))
        elif fault=='foreign_app':db.execute("UPDATE conversation_summaries SET app_data_dir='vscode'")
        elif fault=='killed':db.execute('UPDATE conversation_summaries SET killed=1')
        elif fault=='malformed_uris':db.execute("UPDATE conversation_summaries SET workspace_uris='{}'")
        else:
            db.execute('CREATE TABLE copy AS SELECT * FROM conversation_summaries')
            db.execute('DROP TABLE conversation_summaries')
            db.execute('ALTER TABLE copy RENAME TO conversation_summaries')
    before=path.read_bytes()
    with pytest.raises(AgentUnavailable):catalog.vendor_session(session,cwd,database=path)
    assert path.read_bytes()==before


def test_vendor_lookup_keeps_indexed_work_with_large_unrelated_history(vendor):
    path,session,cwd=vendor
    with sqlite3.connect(path) as db:
        db.executemany('INSERT INTO conversation_summaries(conversation_id) VALUES (?)',
            [(str(uuid.uuid4()),) for _ in range(10000)])
    assert catalog.vendor_session(session,cwd,database=path)['indexed_exact_lookup']


@pytest.mark.parametrize('plan_style',['old_sqlite','scan','automatic','other_column','extra_node'])
def test_vendor_plan_compatibility_keeps_exact_indexed_equality(vendor,monkeypatch,plan_style):
    from contextlib import contextmanager
    original=catalog.readonly_database
    @contextmanager
    def database(path):
        with original(path) as db:
            class Connection:
                def execute(self,query,parameters):
                    result=db.execute(query,parameters)
                    if not query.startswith('EXPLAIN'):return result
                    rows=result.fetchall();detail=rows[0][-1]
                    if plan_style=='old_sqlite':detail=detail.replace('SEARCH conversation_summaries','SEARCH TABLE conversation_summaries')
                    elif plan_style=='scan':detail='SCAN conversation_summaries'
                    elif plan_style=='automatic':detail='SEARCH conversation_summaries USING AUTOMATIC INDEX (conversation_id=?)'
                    elif plan_style=='other_column':detail=detail.replace('conversation_id=?','title=?')
                    rows=[(*rows[0][:-1],detail)]
                    if plan_style=='extra_node':rows*=2
                    return type('Result',(),{'fetchall':lambda self:rows})()
            yield Connection()
    monkeypatch.setattr(catalog,'readonly_database',database)
    path,session,cwd=vendor
    if plan_style=='old_sqlite':assert catalog.vendor_session(session,cwd,database=path)['indexed_exact_lookup']
    else:
        with pytest.raises(AgentUnavailable,match='index_unavailable'):catalog.vendor_session(session,cwd,database=path)


def test_unregistered_list_does_not_create_any_state(tmp_path):
    path=tmp_path/'missing.sqlite3'
    assert catalog.list_sessions(path=path)==dict(schema_version=1,sessions=[],next_cursor=None)
    assert not path.exists()


def test_registry_is_explicit_paged_and_other_targets_survive_invalid_binding(backend,tmp_path,monkeypatch):
    path=tmp_path/'registry.sqlite3'
    first=catalog.register(backend,path=path)
    assert catalog.register(backend,path=path)==first
    monkeypatch.setattr(catalog,'local_status',lambda value:dict(conversation_id=value.target.thread_id))
    result=catalog.list_sessions(path=path,limit=1)
    assert result['sessions'][0]['status']=='bound' and result['next_cursor'] is None
    with sqlite3.connect(path) as db:
        db.execute('INSERT INTO targets VALUES (?,?)',('f'*64,'{}'))
    result=catalog.list_sessions(path=path,limit=1)
    assert result['sessions'][0]['status']=='bound' and result['next_cursor']==first['key']
    other=catalog.list_sessions(path=path,after=result['next_cursor'],limit=1)
    assert other['sessions'][0]['status']=='unavailable'
    assert other['next_cursor'] is None


def test_copied_registry_or_replaced_workspace_is_not_accepted(backend,tmp_path):
    path=tmp_path/'registry.sqlite3';catalog.register(backend,path=path)
    workspace=Path(backend.binding['workspace'])
    workspace.rename(workspace.with_name('retained-old-workspace'));workspace.mkdir()
    row=catalog.list_sessions(path=path)['sessions'][0]
    assert row['status']=='unavailable' and row['reason']=='headless_registry_binding_changed'


def test_unknown_registry_schema_is_not_rewritten(backend,tmp_path):
    path=tmp_path/'registry.sqlite3'
    with sqlite3.connect(path) as db:
        db.execute('CREATE TABLE metadata(key TEXT PRIMARY KEY,value TEXT)')
        db.execute("INSERT INTO metadata VALUES ('schema_version','999')")
    before=path.read_bytes()
    with pytest.raises(AgentUnavailable):catalog.register(backend,path=path)
    assert path.read_bytes()==before
