"""Finite indexed vendor metadata pages; never read conversation bodies or write DBs."""
import re

from .agent_dispatch import AgentUnavailable
from .agy_catalog import readonly_database

INDEX='idx_conversation_summaries_last_modified_time'
TABLE='conversation_summaries INDEXED BY '+INDEX
COLUMNS='last_modified_time,rowid,conversation_id'


def execute(db,query,args,metrics=None):
    plan=db.execute('EXPLAIN QUERY PLAN '+query,args).fetchall()
    if (len(plan)!=1 or not re.search(r'(?:SEARCH|SCAN) (?:TABLE )?conversation_summaries USING (?:COVERING )?INDEX '+INDEX,plan[0][-1])):
        raise AgentUnavailable('headless_discovery_vendor_index_unavailable')
    # A corrupt schema or hostile tie distribution cannot create unbounded VM
    # work. The tie page explicitly seeks the indexed implicit rowid suffix.
    budget=[0]
    def progress():
        budget[0]+=100
        return budget[0]>20000
    db.set_progress_handler(progress,100)
    try:return db.execute(query,args).fetchall()
    finally:
        db.set_progress_handler(None,0)
        if metrics is not None:metrics.append(dict(query=query,plan=plan,vm_steps_upper_bound=budget[0]+99))


def watermark(database):
    with readonly_database(database) as db:
        rows=execute(db,'SELECT last_modified_time,rowid FROM '+TABLE+
            ' ORDER BY last_modified_time DESC,rowid DESC LIMIT 1',())
    if not rows:return ['',0]
    key=list(rows[0]);validate_key(key);return key


def validate_key(key):
    if (not isinstance(key,list) or len(key)!=2 or not isinstance(key[0],str)
            or len(key[0])>64 or type(key[1]) is not int or key[1]<0):
        raise AgentUnavailable('headless_discovery_cursor_invalid')


def page(database,after,upper,limit=32,*,metrics=None):
    validate_key(after);validate_key(upper)
    if type(limit) is not int or not 1<=limit<=64:raise ValueError('headless_discovery_page_budget')
    if after>=upper:return []
    with readonly_database(database) as db:
        # Both queries seek, including huge equal-timestamp groups. Splitting
        # the tuple predicate avoids SQLite walking a whole tie before LIMIT.
        rows=execute(db,'SELECT '+COLUMNS+' FROM '+TABLE+
            ' WHERE last_modified_time=? AND rowid>? ORDER BY last_modified_time,rowid LIMIT ?',
            (after[0],after[1],limit),metrics)
        if len(rows)<limit:
            rows+=execute(db,'SELECT '+COLUMNS+' FROM '+TABLE+
                ' WHERE last_modified_time>? AND last_modified_time<=? ORDER BY last_modified_time,rowid LIMIT ?',
                (after[0],upper[0],limit-len(rows)),metrics)
    result=[]
    for modified,rowid,cid in rows:
        key=[modified,rowid];validate_key(key)
        if key>upper:break
        result.append(dict(cursor=key,conversation_id=cid))
    return result
