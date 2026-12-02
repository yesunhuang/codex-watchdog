import json
import subprocess
import sys

import pytest

from codex_watchdog.cli import main, build_parser


def test_capabilities_are_visible_and_do_not_advertise_native_control(capsys):
    assert main(['antigravity-observer-status'])==0
    value=json.loads(capsys.readouterr().out)
    caps=value['capabilities']
    assert caps['agent_kind']=='google_antigravity_vscode'
    assert caps['parked_wake'] is False and caps['executable_reply_ticket'] is False
    assert caps['native_writer_exclusive'] is False


def test_installer_requires_exact_scope_and_native_process_roles():
    with pytest.raises(SystemExit):build_parser().parse_args(['antigravity-observe-bind'])


def test_status_with_missing_binding_refuses_without_creation(tmp_path,capsys):
    binding=tmp_path/'missing.json'
    assert main(['antigravity-observer-status','--binding',str(binding)])==1
    assert json.loads(capsys.readouterr().out)['status']=='refused'
    assert not binding.exists()


def test_actual_hook_entrypoint_never_changes_native_execution_on_invalid_input(tmp_path):
    result=subprocess.run([sys.executable,'-I','-B','-m','codex_watchdog','--runtime',str(tmp_path),
        'antigravity-hook','--binding',str(tmp_path/'missing.json')],input=b'{}\n',
        stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=10)
    assert result.returncode==0 and result.stdout.strip()==b'{}'
    assert json.loads(result.stderr)['status']=='refused'
    assert not list(tmp_path.iterdir())
