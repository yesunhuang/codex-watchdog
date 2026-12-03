import json
import pytest
from codex_watchdog.agy_native import customization_snapshot
from codex_watchdog.agent_dispatch import AgentUnavailable


def test_v1_pin_stays_byte_exact_while_v2_ignores_only_workspace_trust(tmp_path):
    path=tmp_path/'.gemini/antigravity-cli/settings.json';path.parent.mkdir(parents=True)
    original=dict(toolPermission='strict',permissions=dict(deny=['command(*)']),useG1Credits=False)
    path.write_text(json.dumps(original),encoding='utf8')
    old=customization_snapshot(tmp_path,version=1);new=customization_snapshot(tmp_path,version=2)
    path.write_text(json.dumps(dict(original,trustedWorkspaces=[str(tmp_path/'project')]),indent=2),encoding='utf8')
    assert customization_snapshot(tmp_path,version=1)!=old
    assert customization_snapshot(tmp_path,version=2)==new


@pytest.mark.parametrize('key,value',[('toolPermission','auto'),('useG1Credits',True),
    ('model','auto'),('unknown_new_permission',True),('permissions',dict(allow=['command(*)']))])
def test_v2_permission_model_billing_and_unknown_changes_remain_fenced(tmp_path,key,value):
    path=tmp_path/'.gemini/antigravity-cli/settings.json';path.parent.mkdir(parents=True)
    path.write_text('{"toolPermission":"strict"}',encoding='utf8')
    before=customization_snapshot(tmp_path,version=2)
    path.write_text(json.dumps(dict(toolPermission='strict',**{key:value})) if key!='toolPermission'
                    else json.dumps({key:value}),encoding='utf8')
    assert customization_snapshot(tmp_path,version=2)!=before


def test_unknown_snapshot_format_and_malformed_trust_refuse(tmp_path):
    with pytest.raises(AgentUnavailable):customization_snapshot(tmp_path,version=3)
    path=tmp_path/'.gemini/antigravity-cli/settings.json';path.parent.mkdir(parents=True)
    path.write_text('{"trustedWorkspaces":"*"}',encoding='utf8')
    with pytest.raises(AgentUnavailable):customization_snapshot(tmp_path,version=2)
