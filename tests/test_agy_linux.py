"""Exact writer races and unknown custody; all vendor/model behavior stays out."""
from contextlib import contextmanager
from copy import deepcopy
from pathlib import Path
import hashlib
import json
import os
import sys
from types import SimpleNamespace
import uuid

import pytest

from codex_watchdog import agy_linux as linux
from codex_watchdog.agent_dispatch import AgentUnavailable


class Reader:
    uid = 1003
    host = 'fixture-host'
    def __init__(self, tmp_path):
        self.home = tmp_path
        self.executable = tmp_path/'agy'
        self.cwd = tmp_path/'workspace'
        self.session = str(uuid.uuid4())
        self.resource = self.home/'.gemini/antigravity-cli/presence'/(self.session+'.lock')
        self.values = {self.executable: (1,2,0o100755,1003,1,7,10,10),
            self.cwd: (1,3,0o40700,1003,1,0,10,10),
            self.resource: (1,4,0o100600,1003,1,0,10,10),
            self.resource.parent: (1,5,0o40700,1003,1,0,10,10)}
        self.digest_value = hashlib.sha256(b'fixture').hexdigest()
        self.owner = dict(process=dict(pid=77,birth='linux:fixture:100'),image=str(self.executable),
                          native_cwd=str(self.cwd),mapped_image=self.values[self.executable])
        self.raw = b'1: FLOCK  ADVISORY  WRITE 77 08:02:4 0 EOF\n'
        self.reads = 0
        self.on_second_process = None
    def metadata(self,path,**kwargs):return self.values[Path(path)]
    def device(self,value):return 8,2
    def digest(self,path):return self.digest_value
    @contextmanager
    def open_presence(self,path):yield self.values[Path(path)]
    def locks(self):return self.raw
    def process(self,pid):
        self.reads += 1
        if self.reads==2 and self.on_second_process:self.on_second_process()
        return dict(self.owner,process=dict(self.owner['process']))


def inspect(reader,**kwargs):
    return linux.current_owner(reader.session,executable=reader.executable,cwd=reader.cwd,
        expected_sha256=hashlib.sha256(b'fixture').hexdigest(),home=reader.home,reader=reader,**kwargs)


def test_exact_presence_and_current_image_cwd_proof_authorizes_no_execution(tmp_path):
    reader=Reader(tmp_path)
    value=inspect(reader,expected_process=reader.owner['process'])
    assert value['conversation_id']==reader.session and value['process']==reader.owner['process']
    assert value['custody']=='live-native-writer' and value['execution_authorized'] is False
    assert 'model' not in value and 'effort' not in value and reader.reads==2


@pytest.mark.parametrize('fault',['cwd','image','mapped_inode','expected_birth','nonempty','missing_lock'])
def test_unverified_live_target_refuses_instead_of_guessing(tmp_path,fault):
    reader=Reader(tmp_path);expected=None
    if fault=='cwd':reader.owner['native_cwd']=str(tmp_path/'other')
    if fault=='image':reader.owner['image']=str(tmp_path/'other')
    if fault=='mapped_inode':reader.owner['mapped_image']=(9,9,9,9,9,9,9,9)
    if fault=='expected_birth':expected=dict(pid=77,birth='old')
    if fault=='pin':reader.digest_value='0'*64
    if fault=='nonempty':reader.values[reader.resource]=(1,4,0o100600,1003,1,1,10,10)
    if fault=='missing_lock':reader.raw=b''
    with pytest.raises(AgentUnavailable):inspect(reader,expected_process=expected)


@pytest.mark.parametrize('race',['birth','cwd','resource','holder'])
def test_generation_and_resource_races_are_not_success(tmp_path,race):
    reader=Reader(tmp_path)
    def change():
        if race=='birth':reader.owner['process']['birth']='new'
        if race=='cwd':reader.owner['native_cwd']='changed'
        if race=='resource':reader.values[reader.resource]=(1,8,0o100600,1003,1,0,10,10)
        if race=='holder':reader.raw=reader.raw.replace(b' 77 ',b' 88 ')
    reader.on_second_process=change
    with pytest.raises(AgentUnavailable,match='generation_changed'):inspect(reader)


@pytest.mark.parametrize('raw',[b'1: POSIX ADVISORY WRITE 77 08:02:4 0 EOF\n',
    b'1: FLOCK ADVISORY READ 77 08:02:4 0 EOF\n',
    b'1: FLOCK ADVISORY WRITE 77 08:02:4 0 0\n',
    b'1: FLOCK ADVISORY WRITE 77 08:02:4 0 EOF\n2: FLOCK ADVISORY WRITE 88 08:02:4 0 EOF\n'])
def test_unsupported_or_ambiguous_kernel_ownership_is_unknown(raw):
    with pytest.raises(AgentUnavailable):linux._holder(raw,(8,2),4)


def test_unrelated_resources_and_waiters_do_not_replace_the_current_holder():
    raw=(b'1: FLOCK ADVISORY WRITE 77 08:02:4 0 EOF\n'
         b'1: -> FLOCK ADVISORY WRITE 88 08:02:4 0 EOF\n'
         b'2: FLOCK ADVISORY WRITE 99 08:02:5 0 EOF\n')
    assert linux._holder(raw,(8,2),4)==77
    with pytest.raises(AgentUnavailable,match='budget'):linux._holder(b'x'*(linux.LOCK_BYTES+1),(8,2),4)


def test_invalid_exact_session_and_pin_refuse_before_native_reads(tmp_path):
    reader=Reader(tmp_path);reader.session='latest'
    with pytest.raises(AgentUnavailable):inspect(reader)
    assert reader.reads==0


BOOT_UUID = 'ceb8b61d-72cc-483e-84d6-9717c7640d89'


class CallbackReader:
    """Synthetic Linux /proc + FLOCK reader; does not prove live Linux acceptance."""

    uid = 1003
    host = 'spark-synthetic'

    def __init__(self, tmp_path, *, shape='shell'):
        root = tmp_path.resolve()
        self.home = root / 'home'
        self.home.mkdir()
        self.executable = root / 'agy'
        self.executable.write_bytes(b'fixture-agy')
        self.cwd = root / 'workspace'
        self.cwd.mkdir()
        self.session = '1c5c6a5a-a59a-40a2-8b18-78662b6bfdf4'
        self.resource = self.home / '.gemini/antigravity-cli/presence' / (self.session + '.lock')
        self.resource.parent.mkdir(parents=True)
        self.resource.write_bytes(b'')
        self.cb_image = Path(sys.executable).resolve(strict=True)
        self.shell_path = '/usr/bin/dash'
        self.shell_stamp = (1, 90, 0o100755, 0, 1, 125000, 10, 10)
        self.cb_stamp = (1, 91, 0o100755, 0, 1, 500000, 10, 10)
        self.values = {
            self.executable: (1, 2, 0o100755, 1003, 1, 11, 10, 10),
            self.cwd: (1, 3, 0o40700, 1003, 1, 0, 10, 10),
            self.resource: (1, 4, 0o100600, 1003, 1, 0, 10, 10),
            self.resource.parent: (1, 5, 0o40700, 1003, 1, 0, 10, 10),
            self.cb_image: self.cb_stamp,
        }
        self.digest_value = hashlib.sha256(b'fixture-agy').hexdigest()
        self.native_pid = 2453308
        self.shell_pid = 2453334
        self.wrapper_pid = 2453340
        self.cb_pid = os.getpid() if 'frozen' in shape else 2453345
        if self.cb_pid in (self.native_pid, self.shell_pid, self.wrapper_pid):
            self.native_pid += 1000
            self.shell_pid += 1000
            self.wrapper_pid += 1000

        self.procs = {
            self.native_pid: dict(
                process=dict(pid=self.native_pid, birth=f'linux:{BOOT_UUID}:440819914'),
                ppid=1,
                image=str(self.executable),
                native_cwd=str(self.cwd),
                mapped_image=self.values[self.executable],
            ),
            self.shell_pid: dict(
                process=dict(pid=self.shell_pid, birth=f'linux:{BOOT_UUID}:440820039'),
                ppid=self.native_pid,
                image=self.shell_path,
                native_cwd=str(self.cwd),
                mapped_image=self.shell_stamp,
            ),
            self.wrapper_pid: dict(
                process=dict(pid=self.wrapper_pid, birth=f'linux:{BOOT_UUID}:440820050'),
                ppid=self.shell_pid if shape == 'shell_frozen' else self.native_pid,
                image=str(self.cb_image),
                native_cwd=str(self.cwd),
                mapped_image=self.cb_stamp,
            ),
        }
        if shape == 'direct':
            cb_ppid = self.native_pid
        elif shape == 'shell':
            cb_ppid = self.shell_pid
        elif shape in ('direct_frozen', 'shell_frozen'):
            cb_ppid = self.wrapper_pid
        else:
            raise ValueError(shape)
        self.procs[self.cb_pid] = dict(
            process=dict(pid=self.cb_pid, birth=f'linux:{BOOT_UUID}:440820060'),
            ppid=cb_ppid,
            image=str(self.cb_image),
            native_cwd=str(self.cwd),
            mapped_image=self.cb_stamp,
        )
        self.raw_locks = f'1: FLOCK  ADVISORY  WRITE {self.native_pid} 08:02:4 0 EOF\n'.encode('ascii')
        self.pipe_value = (13, 777777, 1003, 'pipe:[777777]')
        self.cursor = dict(conversation_id=self.session, step_count=8, last_user_step_index=5)
        self.ws_identity = dict(path=str(self.cwd), device=66306, inode=12355373, identity='d' * 64)
        self.payload = json.dumps(
            dict(
                conversation_id=self.session,
                session_id=self.session,
                cwd=str(self.cwd),
                workspace=dict(current_dir=str(self.cwd)),
                model=dict(id='Gemini 4 Carbon (High)', effort='high'),
                version='1.5.24',
                agent_state='idle',
            )
        ).encode('utf8')
        self.vendor_calls = 0
        self.on_first_vendor = None
        self.on_second_vendor = None

    def metadata(self, path, **kwargs):
        return self.values[Path(path)]

    def device(self, value):
        return 8, 2

    def digest(self, path):
        return self.digest_value

    @contextmanager
    def open_presence(self, path):
        yield self.values[Path(path)]

    def locks(self):
        return self.raw_locks

    def process(self, pid):
        if pid not in self.procs:
            linux._refuse('process_unavailable')
        return deepcopy(self.procs[pid])

    def system_shell(self):
        return dict(path=self.shell_path, stamp=self.shell_stamp)

    def stdin_pipe(self, pid):
        return self.pipe_value

    def workspace_identity(self, path):
        return deepcopy(self.ws_identity)

    def vendor_session(self, session, workspace, *, database=None, allow_empty=True):
        self.vendor_calls += 1
        result = deepcopy(self.cursor)
        if self.vendor_calls == 1 and self.on_first_vendor is not None:
            self.on_first_vendor()
        if self.vendor_calls == 2 and self.on_second_vendor is not None:
            self.on_second_vendor()
            result = deepcopy(self.cursor)
        return result


@pytest.mark.parametrize(
    'shape,expect_shell,expect_frozen',
    [
        ('direct', False, False),
        ('shell', True, False),
        ('direct_frozen', False, True),
        ('shell_frozen', True, True),
    ],
)
def test_synthetic_linux_authenticate_callback_positive_shapes(tmp_path, monkeypatch, shape, expect_shell, expect_frozen):
    fx = CallbackReader(tmp_path, shape=shape)
    monkeypatch.setattr(linux.sys, 'frozen', expect_frozen, raising=False)
    result = linux.authenticate_callback(
        fx.payload,
        fx.session,
        fx.cwd,
        fx.executable,
        expected_sha256=fx.digest_value,
        home=fx.home,
        reader=fx,
        callback_pid=fx.cb_pid,
    )
    assert result['callback_origin_authenticated'] is True
    assert result['callback_system_shell_verified'] is expect_shell
    assert result['callback_frozen_bootloader_verified'] is expect_frozen
    assert result['platform'] == 'linux'
    assert result['native_writer'] == dict(
        pid=fx.native_pid, birth=f'linux:{BOOT_UUID}:440819914', image=str(fx.executable)
    )
    assert result['native_cursor'] == fx.cursor
    assert result['workspace'] == fx.ws_identity
    assert result['provenance'] == 'authenticated-native-statusline-observation-v1'
    assert result['effective_policy_authenticated'] is False
    assert result['execution_authorized'] is False


@pytest.mark.parametrize('override', ['callback_pid', 'home', 'stdin_pipe', 'system_shell'])
def test_synthetic_linux_live_overrides_refused_before_proc_reads(tmp_path, monkeypatch, override):
    monkeypatch.setattr(linux, 'ProcReader', lambda: pytest.fail('ProcReader must not run on live override'))
    kwargs = dict(expected_sha256='a' * 64)
    if override == 'callback_pid':
        kwargs['callback_pid'] = os.getpid() + 999
    elif override == 'home':
        kwargs['home'] = tmp_path
    elif override == 'stdin_pipe':
        kwargs['stdin_pipe'] = lambda _: (1, 2, 1003, 'pipe:[2]')
    else:
        kwargs['system_shell'] = lambda: dict(path='/usr/bin/dash', stamp=(1, 2, 0o100755, 0, 1, 1, 1, 1))
    with pytest.raises(AgentUnavailable, match='callback_live_overrides_forbidden'):
        linux.authenticate_callback(b'{}', str(uuid.uuid4()), tmp_path, tmp_path / 'agy', **kwargs)


@pytest.mark.parametrize(
    'fault',
    [
        'non_pipe_stdin',
        'user_owned_shell',
        'wrong_shell_image',
        'wrong_shell_inode',
        'extra_shell',
        'arbitrary_parent',
        'nonfrozen_wrapper',
        'truthy_frozen_wrapper',
        'noncurrent_frozen_pid',
        'double_wrapper',
        'wrong_cb_image',
        'wrong_cb_inode',
        'cross_boot_id',
        'malformed_birth',
        'inverted_birth_ticks',
        'missing_flock',
        'wrong_payload_cwd',
        'post_cursor_changed',
        'post_shell_changed',
        'post_wrapper_changed',
        'post_child_reparented',
        'post_pipe_changed',
        'post_flock_changed',
        'post_workspace_changed',
    ],
)
def test_synthetic_linux_authenticate_callback_refuses_faults_and_races(tmp_path, monkeypatch, fault):
    shape = 'shell_frozen' if fault in ('nonfrozen_wrapper', 'truthy_frozen_wrapper', 'noncurrent_frozen_pid', 'double_wrapper', 'post_wrapper_changed') else 'shell'
    fx = CallbackReader(tmp_path, shape=shape)
    if fault == 'nonfrozen_wrapper':
        monkeypatch.setattr(linux.sys, 'frozen', False, raising=False)
    elif fault == 'truthy_frozen_wrapper':
        monkeypatch.setattr(linux.sys, 'frozen', 'yes', raising=False)
    elif fault in ('noncurrent_frozen_pid', 'double_wrapper', 'post_wrapper_changed'):
        monkeypatch.setattr(linux.sys, 'frozen', True, raising=False)
    else:
        monkeypatch.setattr(linux.sys, 'frozen', False, raising=False)

    expected_sha = fx.digest_value
    cb_pid = fx.cb_pid
    if fault == 'non_pipe_stdin':
        fx.pipe_value = None
    elif fault == 'user_owned_shell':
        fx.shell_stamp = (1, 90, 0o100755, 1003, 1, 125000, 10, 10)
        fx.procs[fx.shell_pid]['mapped_image'] = fx.shell_stamp
    elif fault == 'wrong_shell_image':
        fx.procs[fx.shell_pid]['image'] = '/home/user/bin/my-sh'
    elif fault == 'wrong_shell_inode':
        fx.procs[fx.shell_pid]['mapped_image'] = (1, 999, 0o100755, 0, 1, 125000, 10, 10)
    elif fault == 'extra_shell':
        second_shell = fx.shell_pid + 1
        fx.procs[second_shell] = deepcopy(fx.procs[fx.shell_pid])
        fx.procs[second_shell]['process'] = dict(pid=second_shell, birth=f'linux:{BOOT_UUID}:440820045')
        fx.procs[second_shell]['ppid'] = fx.shell_pid
        fx.procs[fx.cb_pid]['ppid'] = second_shell
    elif fault == 'arbitrary_parent':
        fx.procs[fx.shell_pid]['image'] = '/usr/bin/env'
    elif fault == 'noncurrent_frozen_pid':
        cb_pid = fx.cb_pid + 50
        fx.procs[cb_pid] = deepcopy(fx.procs[fx.cb_pid])
        fx.procs[cb_pid]['process']['pid'] = cb_pid
    elif fault == 'double_wrapper':
        w2 = fx.wrapper_pid + 1
        fx.procs[w2] = deepcopy(fx.procs[fx.wrapper_pid])
        fx.procs[w2]['process'] = dict(pid=w2, birth=f'linux:{BOOT_UUID}:440820055')
        fx.procs[w2]['ppid'] = fx.wrapper_pid
        fx.procs[fx.cb_pid]['ppid'] = w2
    elif fault == 'wrong_cb_image':
        fx.procs[fx.cb_pid]['image'] = '/tmp/spoof-python'
    elif fault == 'wrong_cb_inode':
        fx.procs[fx.cb_pid]['mapped_image'] = (9, 9, 0o100755, 0, 1, 1, 1, 1)
    elif fault == 'cross_boot_id':
        fx.procs[fx.cb_pid]['process']['birth'] = f'linux:{uuid.uuid4()}:440820060'
    elif fault == 'malformed_birth':
        fx.procs[fx.cb_pid]['process']['birth'] = 'linux:not-a-uuid:440820060'
    elif fault == 'inverted_birth_ticks':
        fx.procs[fx.cb_pid]['process']['birth'] = f'linux:{BOOT_UUID}:440819900'
    elif fault == 'missing_flock':
        fx.raw_locks = b''
    elif fault == 'wrong_exe_sha':
        expected_sha = '0' * 64
    elif fault == 'wrong_payload_cwd':
        fx.payload = json.dumps(
            dict(
                conversation_id=fx.session,
                session_id=fx.session,
                cwd=str(tmp_path / 'other'),
                workspace=dict(current_dir=str(tmp_path / 'other')),
                model=dict(id='Gemini 4 Carbon (High)', effort='high'),
                version='1.5.24',
                agent_state='idle',
            )
        ).encode('utf8')
    elif fault == 'post_cursor_changed':
        fx.on_second_vendor = lambda: fx.cursor.__setitem__('step_count', 9)
    elif fault == 'post_shell_changed':
        fx.on_second_vendor = lambda: fx.procs[fx.shell_pid]['process'].__setitem__(
            'birth', f'linux:{BOOT_UUID}:440820999'
        )
    elif fault == 'post_wrapper_changed':
        fx.on_second_vendor = lambda: fx.procs[fx.wrapper_pid]['process'].__setitem__(
            'birth', f'linux:{BOOT_UUID}:440820999'
        )
    elif fault == 'post_child_reparented':
        fx.on_second_vendor = lambda: fx.procs[fx.cb_pid].__setitem__('ppid', 1)
    elif fault == 'post_pipe_changed':
        fx.on_second_vendor = lambda: setattr(fx, 'pipe_value', (13, 888888, 1003, 'pipe:[888888]'))
    elif fault == 'post_flock_changed':
        fx.on_first_vendor = lambda: setattr(fx, 'raw_locks', b'')
    elif fault == 'post_workspace_changed':
        fx.on_first_vendor = lambda: fx.ws_identity.__setitem__('inode', 99999999)

    with pytest.raises(AgentUnavailable):
        linux.authenticate_callback(
            fx.payload,
            fx.session,
            fx.cwd,
            fx.executable,
            expected_sha256=expected_sha,
            home=fx.home,
            reader=fx,
            callback_pid=cb_pid,
        )


def test_historical_linux_executable_digest_is_not_an_identity_gate(tmp_path):
    reader=Reader(tmp_path)
    reader.digest_value='obsolete digest'
    value=linux.current_owner(reader.session,executable=reader.executable,cwd=reader.cwd,
        expected_sha256='not a content pin',home=reader.home,reader=reader)
    assert value['conversation_id']==reader.session
    assert value['process']==reader.owner['process']
    assert 'executable_sha256' not in value
