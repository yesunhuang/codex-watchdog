import copy
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from codex_watchdog import agy_coding_grant as module,agy_headless as headless,agy_workspace
from codex_watchdog.agent_dispatch import AgentUnavailable
from codex_watchdog.agy_native import MODEL,sha
from codex_watchdog.storage import InstructionStore
from test_agy_headless import backend
from test_agy_workspace import grant
from test_agy_developer_policy import developer


@pytest.fixture
def unstarted(backend,grant,monkeypatch):
    backend.binding.update(tool_tier=agy_workspace.TIER,workspace_grant=grant)
    InstructionStore._atomic_json(backend.binding_path,backend.binding)
    return backend,dict(fixture='historical native evidence')


def project_proof():
    return dict(sandbox_test=dict(appcontainer=True),sandbox_test_step=5,
        coding_tools=[dict(name='write_file',step_index=4)],
        developer_git_tools=[dict(operation=name,step_index=index) for name,index in
            [('status',0),('fetch',1),('fast_forward',2),('stage',6),('staged_check',7),('commit',8),('push',9)]])


def test_legacy_grant_receipt_is_metadata_and_does_not_authorize_tools(unstarted):
    backend,evidence=unstarted
    backend.queue.enqueue('retained-request','original queued work','slack_reply')
    before=backend.binding_path.read_bytes();queue=backend.queue.path.read_bytes()
    target=backend.target.to_dict()
    result=module.accept_initial(backend,evidence)
    assert result['status']=='native_permissions_owned_by_cli'
    assert result['target']==target and result['permission_owner']=='native'
    update=module.update(backend,{'permissions':{'allow':['*']}},evidence)
    assert update['status']=='native_permission_update_required'
    assert update['native_permissions_changed'] is False
    assert backend.binding_path.read_bytes()==before and backend.queue.path.read_bytes()==queue
    assert not (backend.directory/'coding-acceptance.json').exists()
    assert not (backend.directory/'coding-grant-update.claim.json').exists()


def test_legacy_capture_hash_is_ignored_but_read_is_bounded(tmp_path,monkeypatch):
    path=tmp_path/'capture.json'
    monkeypatch.setattr(module,'read_json',lambda path,limit:json.loads(Path(path).read_bytes())
        if Path(path).stat().st_size<=limit else (_ for _ in ()).throw(AgentUnavailable('capture_budget')))
    path.write_text(json.dumps(dict(stdout='native evidence',stderr='',returncode=0)),encoding='utf-8')
    assert module.capture(dict(path=str(path),sha256='obsolete'))['stdout']=='native evidence'
    path.write_text(json.dumps(dict(stdout='x'*300001)),encoding='utf-8')
    with pytest.raises(AgentUnavailable,match='budget'):module.capture(dict(path=str(path)))


def test_historical_positive_or_negative_evidence_cannot_create_permission_grant(backend):
    value={'native_denial':True,'old_permission_policy':'review'}
    assert module.project_positive(value)==value
    assert module.negative({},backend,{})['permission_owner']=='native'
    assert module.verify(backend,{'allow':['*']},{})['permission_owner']=='native'
