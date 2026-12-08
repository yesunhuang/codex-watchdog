from dataclasses import replace
import copy
import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from codex_watchdog.antigravity_windows import WindowsCallbackReader
from codex_watchdog.windows_vscode_discovery import WindowsProcessIdentity


def fixture_reader(tmp_path):
    code=tmp_path/'Code.exe';code.write_bytes(b'synthetic editor, not executed')
    agy=tmp_path/'agy.exe';agy.write_bytes(b'synthetic backend, not executed')
    images={1:code,2:code,3:code,4:agy,5:tmp_path/'python.exe',6:tmp_path/'cmd.exe'}
    births={1:10,2:20,3:30,4:40,5:60,6:50}
    parent={1:0,2:1,3:1,4:3,5:6,6:4}
    identities={p:WindowsProcessIdentity(p,births[p],str(image),
        ('agy --hub --app_data_dir=antigravity --add-dir='+str(tmp_path)) if p==4 else 'code',True,True)
        for p,image in images.items()}
    class Reader:
        def entries(self,limit):return tuple(SimpleNamespace(pid=p,parent_pid=n) for p,n in parent.items())
        def identity(self,pid):return identities.get(pid)
    class Windows:
        def read(self,hwnd):return 1,'Workspace - Visual Studio Code'
    native=WindowsCallbackReader(reader=Reader(),windows=Windows(),parse_argv=lambda c:c.split(),input_peer=lambda:4)
    status='  0 100 2 window [4] (Workspace - Visual Studio Code)\n 0 100 3 extension-host [4]\n'
    binding=native.bind(hwnd=77,renderer_pid=2,host_pid=3,backend_pid=4,workspace=tmp_path,
        status=status,verify_signature=lambda *args:None)
    return native,binding,identities,parent,status


def test_current_real_tree_roles_and_callback_ancestry_are_separate_from_writer_lock(tmp_path):
    native,binding,identities,parent,status=fixture_reader(tmp_path)
    proof=native.current(binding,callback_pid=5)
    assert proof['callback_authenticated'] is True
    assert proof['native_writer_exclusive'] is False and proof['native_control'] is False
    assert proof['callback_input_pipe_authenticated'] is True


@pytest.mark.parametrize('peer',[None,6,True],ids=['unknown-channel','shell-created-pipe','invalid-peer-type'])
def test_descendant_with_unproven_input_pipe_cannot_forge_callback(tmp_path,peer):
    native,binding,identities,parent,status=fixture_reader(tmp_path)
    native.input_peer=lambda:peer
    with pytest.raises(ValueError,match='callback_input_pipe_owner_unproven'):
        native.current(binding,callback_pid=5)


def frozen_fixture(tmp_path,monkeypatch):
    native,binding,identities,parents,status=fixture_reader(tmp_path)
    executable=str(tmp_path/'codex-watchdog.exe')
    identities[5]=replace(identities[5],image=executable)
    identities[7]=replace(identities[5],pid=7,birth=70)
    parents[7]=5
    monkeypatch.setattr(sys,'frozen',True,raising=False)
    monkeypatch.setattr(sys,'executable',executable)
    monkeypatch.setattr(os,'getpid',lambda:7)
    return native,binding,identities,parents


def test_frozen_worker_allows_own_direct_bootloader_with_exact_google_pipe(tmp_path,monkeypatch):
    native,binding,_,_=frozen_fixture(tmp_path,monkeypatch)
    proof=native.current(binding,callback_pid=7)
    assert proof['callback_authenticated'] and proof['callback_frozen_parent_verified']
    assert proof['callback_input_pipe_authenticated'] and not proof['native_control']


@pytest.mark.parametrize('change',['not-frozen','foreign-parent','foreign-child','not-self',
    'second-wrapper','unknown-pipe','foreign-pipe'])
def test_frozen_wrapper_never_relaxes_other_origin_checks(tmp_path,monkeypatch,change):
    native,binding,identities,parents=frozen_fixture(tmp_path,monkeypatch)
    if change=='not-frozen':monkeypatch.setattr(sys,'frozen',False)
    elif change=='foreign-parent':identities[5]=replace(identities[5],image='foreign.exe')
    elif change=='foreign-child':identities[7]=replace(identities[7],image='foreign.exe')
    elif change=='not-self':monkeypatch.setattr(os,'getpid',lambda:8)
    elif change=='second-wrapper':
        identities[8]=replace(identities[5],pid=8,birth=55)
        parents[5]=8;parents[8]=6
    elif change=='unknown-pipe':native.input_peer=lambda:None
    else:native.input_peer=lambda:5
    expected='callback_input_pipe_owner_unproven' if change.endswith('pipe') else 'foreign_callback_ancestor'
    with pytest.raises(ValueError,match=expected):native.current(binding,callback_pid=7)


@pytest.mark.parametrize('change',['birth','foreign-user','dead','reparent','foreign-shell','parent-reuse'],
    ids=['birth','foreign-user','dead','reparent','foreign-shell','parent-reuse'])
def test_forged_or_changed_live_identity_refuses(tmp_path,change):
    native,binding,identities,parent,status=fixture_reader(tmp_path)
    if change=='birth':identities[4]=replace(identities[4],birth=41)
    elif change=='foreign-user':identities[6]=replace(identities[6],same_user=False)
    elif change=='dead':identities[4]=replace(identities[4],alive=False)
    elif change=='reparent':parent[4]=1
    elif change=='foreign-shell':identities[6]=replace(identities[6],image='powershell.exe')
    elif change=='parent-reuse':identities[6]=replace(identities[6],birth=1000)
    with pytest.raises(ValueError):native.current(binding,callback_pid=5)


def test_unrelated_actual_process_and_changed_image_refuse(tmp_path):
    native,binding,identities,parent,status=fixture_reader(tmp_path)
    parent[5]=1
    with pytest.raises(ValueError):native.current(binding,callback_pid=5)


def test_software_content_update_preserves_current_callback_session_address(tmp_path):
    native,binding,identities,parent,status=fixture_reader(tmp_path)
    assert native.current(binding,callback_pid=5)['callback_authenticated'] is True
    (tmp_path/'agy.exe').write_bytes(b'changed generation')
    assert native.current(binding,callback_pid=5)['callback_authenticated'] is True


@pytest.mark.parametrize('change',['missing-role','extra-role','bool-birth'])
def test_malformed_nested_binding_cannot_remove_authentication_checks(tmp_path,change):
    native,binding,identities,parent,status=fixture_reader(tmp_path)
    binding=copy.deepcopy(binding)
    if change=='empty-images':binding['images']={}
    elif change=='missing-image':binding['images'].pop(next(iter(binding['images'])))
    elif change=='missing-role':binding['processes'].pop('host')
    elif change=='extra-role':binding['processes']['unexpected']=binding['processes']['main']
    elif change=='bool-birth':binding['processes']['backend']['birth']=True
    else:next(iter(binding['images'].values()))['unexpected']=True
    with pytest.raises(ValueError):native.current(binding,callback_pid=5)


@pytest.mark.parametrize('extra',[' 0 100 2 window [5] (Workspace - Visual Studio Code)\n',
    ' 0 100 8 extension-host [4]\n'],ids=['ambiguous-window','ambiguous-host'])
def test_ambiguous_current_editor_status_refuses(tmp_path,extra):
    native,binding,identities,parent,status=fixture_reader(tmp_path)
    with pytest.raises(ValueError):native.bind(hwnd=77,renderer_pid=2,host_pid=3,backend_pid=4,
        workspace=tmp_path,status=status+extra,verify_signature=lambda *args:None)


@pytest.mark.skipif(os.name!='nt',reason='Windows kernel pipe creator query')
def test_native_inherited_input_pipe_creator_remains_visible_after_eof():
    program=('import sys,json; sys.stdin.buffer.read(); '
        'from codex_watchdog.antigravity_windows import stdin_server_pid; '
        'print(json.dumps({"server_pid":stdin_server_pid()}))')
    result=subprocess.run([sys.executable,'-I','-B','-c',program],input=b'bounded native pipe probe',
        stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=10)
    assert result.returncode==0 and not result.stderr
    assert json.loads(result.stdout)['server_pid']==os.getpid()


def test_historical_software_pins_are_inert_while_actual_process_birth_remains_required(tmp_path):
    native,binding,identities,parent,status=fixture_reader(tmp_path)
    binding['images']={'old missing image':{'sha256':'stale','stamp':'obsolete'}}
    assert native.current(binding,callback_pid=5)['callback_authenticated'] is True
    identities[4]=replace(identities[4],birth=41)
    with pytest.raises(ValueError,match='process_generation_changed'):
        native.current(binding,callback_pid=5)
