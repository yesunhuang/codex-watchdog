"""Exact writer races and unknown custody; all vendor/model behavior stays out."""
from contextlib import contextmanager
from pathlib import Path
import hashlib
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


@pytest.mark.parametrize('fault',['cwd','image','mapped_inode','expected_birth','pin','nonempty','missing_lock'])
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
