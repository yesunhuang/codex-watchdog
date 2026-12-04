"""Exercise the real Windows ACL decision with bounded synthetic API memory."""
import ctypes
from types import SimpleNamespace

import pytest

from codex_watchdog import antigravity_windows as module


@pytest.mark.parametrize('owner,writer,private,tool',[
    ('current','current',True,True),('admin','current',False,True),
    ('system','admin',False,True),('foreign','current',False,False),
    ('admin','foreign',False,False),('current','foreign',False,False)])
def test_public_tool_system_owner_never_relaxes_private_data_or_other_writer_checks(monkeypatch,owner,writer,private,tool):
    names=dict(current='current-user',admin='S-1-5-32-544',system='S-1-5-18',foreign='foreign-user')
    buffers=[]
    def sid(value):
        buffer=ctypes.create_string_buffer(value.encode());buffers.append(buffer)
        return ctypes.addressof(buffer)
    current=sid(names['current']);owner_sid=sid(names[owner])
    ace=ctypes.create_string_buffer(bytes([0,0])+int(8+len(names[writer])+1).to_bytes(2,'little')
        +int(0x1f01ff).to_bytes(4,'little')+names[writer].encode()+b'\0');buffers.append(ace)
    acl=ctypes.create_string_buffer(bytes([2,0,0,0,1,0,0,0]));buffers.append(acl)
    def pointer(destination,value):ctypes.cast(destination,ctypes.POINTER(ctypes.c_void_p))[0]=value
    def get_named(path,kind,info,owner_out,group,acl_out,sacl,descriptor):
        pointer(owner_out,owner_sid);pointer(acl_out,ctypes.addressof(acl));pointer(descriptor,1);return 0
    def convert(value,output):pointer(output,sid(value));return True
    def get_ace(acl,index,output):pointer(output,ctypes.addressof(ace));return True
    security=SimpleNamespace(GetNamedSecurityInfoW=get_named,GetAce=get_ace,
        ConvertStringSidToSidW=convert,EqualSid=lambda a,b:ctypes.string_at(a)==ctypes.string_at(b))
    kernel=SimpleNamespace(LocalFree=lambda pointer:None,CloseHandle=lambda handle:None,GetCurrentProcess=lambda:1)
    reader=SimpleNamespace(_security=security,_kernel=kernel,_sid=lambda process,handles:(None,ctypes.c_void_p(current)))
    monkeypatch.setattr(module,'sys',SimpleNamespace(platform='win32'))
    assert module.private_path('fixture-tool',reader)==private
    assert module.trusted_tool_path('fixture-tool',reader)==tool
