"""Read-only Windows CLI custody and native status-line callback correlation.

The exact resource, process generation, image and indexed vendor root are
sampled twice. Windows root evidence here comes from vendor metadata, not an
OS cwd API. Neither a live owner nor its callback permits managed execution.
"""
import ctypes
import os
from pathlib import Path
import stat
import sys
import time

from .agent_dispatch import AgentUnavailable
from .agy_catalog import directory_identity, exact_uuid, vendor_session
from .agy_native import executable_hash
from .agy_presence import busy, presence_path
from .antigravity_hook import safe_path
from .antigravity_windows import private_path, trusted_tool_path, windows_os_tool_path, stdin_server_pid
from .windows_vscode_discovery import Win32ProcessReader
from .writer_process import windows_resource_identity


def _refuse(reason):
    raise AgentUnavailable('headless_windows_' + reason)


def _metadata(path, *, directory=False, tool=False):
    path = safe_path(path)
    value = path.lstat()
    valid = stat.S_ISDIR(value.st_mode) if directory else stat.S_ISREG(value.st_mode)
    if (not valid or not (trusted_tool_path(path) if tool else private_path(path))
            or not directory and value.st_nlink != 1):
        _refuse('path_untrusted')
    return (value.st_dev,value.st_ino,value.st_mode,value.st_size,
            value.st_mtime_ns,value.st_ctime_ns)


def _process(reader, pid):
    value = reader.identity(pid)
    if (value is None or type(value.pid) is not int or value.pid != pid
            or not value.alive or not value.same_user or type(value.birth) is not int
            or value.birth <= 0):
        _refuse('process_unavailable_or_foreign')
    return dict(pid=pid,birth=str(value.birth),image=str(safe_path(value.image)))


def _cursor(value):
    return {key:value[key] for key in ('conversation_id','step_count','last_user_step_index')}


def current_owner(session, workspace, executable, *, expected_sha256,
                  expected_process=None, database=None, reader=None):
    """A model-free live-writer proof; missing/ambiguous evidence refuses locally.

    Only Restart Manager query/cleanup and read-only native process APIs are
    used. A free resource is not positive proof of a previous author's exit.
    """
    try:
        if sys.platform != 'win32' and reader is None:
            _refuse('platform_unavailable')
        exact_uuid(session)
        from .agy_model_context import digest
        digest(expected_sha256)
        reader = reader or Win32ProcessReader()
        workspace, executable = safe_path(workspace), safe_path(executable)
        root = directory_identity(workspace)
        image = _metadata(executable, tool=True)
        resource = safe_path(presence_path(session))
        _metadata(resource.parent,directory=True)
        before = _metadata(resource)
        if before[3] != 0 or executable_hash(executable) != expected_sha256:
            _refuse('resource_or_executable_changed')
        started = time.monotonic()
        vendor = vendor_session(session,workspace,database=database,allow_empty=True)
        if not busy(session):
            _refuse('native_resource_not_held')
        holder = windows_resource_identity(resource)
        if (not isinstance(holder,tuple) or len(holder)!=2
                or any(type(v) is not int or v<=0 for v in holder)):
            _refuse('native_holder_unavailable_or_ambiguous')
        process = _process(reader,holder[0])
        if (process['birth']!=str(holder[1])
                or os.path.normcase(process['image'])!=os.path.normcase(str(executable))
                or expected_process is not None and process!=expected_process):
            _refuse('native_generation_mismatch')
        if (windows_resource_identity(resource)!=holder or not busy(session)
                or _metadata(resource)!=before or _metadata(executable,tool=True)!=image
                or directory_identity(workspace)!=root
                or vendor_session(session,workspace,database=database,allow_empty=True)!=vendor
                or _process(reader,process['pid'])!=process
                or time.monotonic()-started>5):
            _refuse('native_sample_changed')
        return dict(platform='win32',conversation_id=session,workspace=root,
            process=process,native_cursor=_cursor(vendor),executable_sha256=expected_sha256,
            presence=dict(path=str(resource),device=before[0],inode=before[1]),
            root_evidence='indexed-vendor-workspace',sole_held_native_owner=True,
            execution_authorized=False,original_gui_attach=False)
    except AgentUnavailable:
        raise
    except (OSError,ValueError,TypeError,KeyError,AttributeError):
        _refuse('owner_inspection_unavailable')


def system_command_interpreter():
    """Use the OS directory, not mutable COMSPEC/PATH or a basename match."""
    from ctypes import wintypes as w
    api=ctypes.WinDLL('kernel32',use_last_error=True)
    api.GetSystemDirectoryW.argtypes=(w.LPWSTR,w.UINT)
    api.GetSystemDirectoryW.restype=w.UINT
    buffer=ctypes.create_unicode_buffer(32768)
    count=api.GetSystemDirectoryW(buffer,len(buffer))
    if not 0<count<len(buffer):
        _refuse('system_directory_unavailable')
    path=safe_path(Path(buffer.value)/'cmd.exe')
    # Windows servicing legitimately hard-links its protected system binaries.
    # Only this OS-resolved path uses the servicing-owner exception; native CLI,
    # callback executable, runtime and private files retain their old checks.
    _command_stamp(path)
    return path


def _command_stamp(path):
    path=safe_path(path)
    value=path.lstat()
    if not stat.S_ISREG(value.st_mode) or not windows_os_tool_path(path):
        _refuse('system_command_interpreter_untrusted')
    return (value.st_dev,value.st_ino,value.st_mode,value.st_size,
            value.st_mtime_ns,value.st_ctime_ns)


def _parents(reader):
    entries=reader.entries(8192)
    if (entries is None or len(entries)>8192
            or len({entry.pid for entry in entries})!=len(entries)):
        _refuse('process_snapshot_unavailable')
    return {entry.pid:entry.parent_pid for entry in entries}


def authenticate_callback(raw, session, workspace, executable, *, expected_sha256,
                          database=None, reader=None, callback_pid=None,
                          input_peer=None, command_interpreter=None):
    """Correlate our own input pipe + exact cmd/native ancestors + live custody.

    Permits direct protected cmd.exe ancestry or, only for the current frozen
    process, at most one direct same-image own bootloader parent below cmd.exe.
    Live packaged callback acceptance, policy, model-selection sealing and final
    handoff remain outside this function. Its output never authorizes execution.
    """
    try:
        injected = reader is not None
        if not injected and (callback_pid not in (None,os.getpid())
                or input_peer is not None or command_interpreter is not None):
            _refuse('callback_live_overrides_forbidden')
        reader=reader or Win32ProcessReader()
        callback_pid=os.getpid() if callback_pid is None else callback_pid
        started=time.monotonic()
        before=current_owner(session,workspace,executable,expected_sha256=expected_sha256,
            database=database,reader=reader)
        parents=_parents(reader)
        child=_process(reader,callback_pid)
        callback_image=safe_path(sys.executable)
        if os.path.normcase(child['image'])!=os.path.normcase(str(callback_image)):
            _refuse('callback_image_mismatch')
        command=system_command_interpreter() if command_interpreter is None else safe_path(command_interpreter)
        command_stamp=_command_stamp(command)
        direct=_process(reader,parents.get(callback_pid))
        wrapper=None
        if os.path.normcase(direct['image'])==os.path.normcase(str(command)):
            shell=direct
        elif (callback_pid==os.getpid() and getattr(sys,'frozen',False) is True
                and os.path.normcase(direct['image'])==os.path.normcase(child['image'])):
            wrapper=direct
            shell=_process(reader,parents.get(wrapper['pid']))
        else:
            shell=direct
        native=before['process']
        peer=(stdin_server_pid if input_peer is None else input_peer)()
        chain=[native,shell]+([wrapper] if wrapper is not None else [])+[child]
        births=[int(item['birth']) for item in chain]
        if (os.path.normcase(shell['image'])!=os.path.normcase(str(command))
                or parents.get(shell['pid'])!=native['pid']
                or len({item['pid'] for item in chain})!=len(chain)
                or any(earlier>later for earlier,later in zip(births,births[1:]))
                or type(peer) is not int or peer!=native['pid']):
            _refuse('callback_native_origin_unproven')
        from .agy_observation import statusline_metadata
        metadata=statusline_metadata(raw,session,workspace)
        after=current_owner(session,workspace,executable,expected_sha256=expected_sha256,
            expected_process=native,database=database,reader=reader)
        latest=_parents(reader)
        direct_parent=wrapper['pid'] if wrapper is not None else shell['pid']
        wrapper_changed=(wrapper is not None and (
            _process(reader,wrapper['pid'])!=wrapper
            or latest.get(wrapper['pid'])!=shell['pid']))
        if (after!=before or _process(reader,callback_pid)!=child
                or wrapper_changed or _process(reader,shell['pid'])!=shell
                or latest.get(child['pid'])!=direct_parent
                or latest.get(shell['pid'])!=native['pid']
                or _command_stamp(command)!=command_stamp
                or (stdin_server_pid if input_peer is None else input_peer)()!=peer
                or time.monotonic()-started>5):
            _refuse('callback_sample_changed')
        return dict(metadata,callback_origin_authenticated=True,
            callback_frozen_bootloader_verified=wrapper is not None,
            native_writer=native,native_cursor=before['native_cursor'],
            workspace=before['workspace'],executable_sha256=expected_sha256,
            observed_at=time.time(),
            provenance='authenticated-native-statusline-observation-v1',
            effective_policy_authenticated=False,execution_authorized=False)
    except AgentUnavailable:
        raise
    except (OSError,ValueError,TypeError,KeyError,AttributeError):
        _refuse('callback_inspection_unavailable')
