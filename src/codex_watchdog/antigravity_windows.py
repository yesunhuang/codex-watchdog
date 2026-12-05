"""Read-only Windows authentication of an original-extension hook callback.

This proves a live callback's configured process ancestry, not an exclusive
Google conversation lock or permission to send native commands. No Codex owner
record, FIFO, private hub endpoint or native database is used.
"""
from contextlib import contextmanager
from dataclasses import asdict
import ctypes
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

from .windows_vscode_discovery import Win32ProcessReader

KIND = 'google_antigravity_vscode'
MAX_PROCESSES = 8192


class CallbackRefused(ValueError):
    pass


def require(value, reason):
    if not value:
        raise CallbackRefused(reason)


def file_stamp(path):
    value = Path(path).lstat()
    require(not Path(path).is_symlink() and not getattr(value, 'st_file_attributes', 0) & 1024,
            'reparse_file')
    return [value.st_dev, value.st_ino, value.st_size, value.st_mtime_ns, value.st_ctime_ns]


def image_pin(path):
    path = Path(path)
    before = file_stamp(path)
    require(path.is_file() and 0 < before[2] <= 350000000, 'image_budget')
    digest = hashlib.sha256()
    with path.open('rb') as stream:
        for _ in range(5350):
            block = stream.read(65536)
            if not block:
                break
            digest.update(block)
        else:
            raise CallbackRefused('image_budget')
    require(file_stamp(path) == before, 'image_changed')
    return dict(stamp=before, sha256=digest.hexdigest())


def argv(command):
    """Use Windows' argument parser, never a shell or a command substring."""
    from ctypes import wintypes as w
    shell = ctypes.WinDLL('shell32', use_last_error=True)
    shell.CommandLineToArgvW.argtypes = (w.LPCWSTR, ctypes.POINTER(ctypes.c_int))
    shell.CommandLineToArgvW.restype = ctypes.POINTER(w.LPWSTR)
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.LocalFree.argtypes = (ctypes.c_void_p,)
    count = ctypes.c_int()
    result = shell.CommandLineToArgvW(command, ctypes.byref(count))
    require(bool(result) and 0 < count.value <= 256, 'command_arguments')
    try:
        return tuple(result[i] for i in range(count.value))
    finally:
        kernel.LocalFree(result)


def stdin_server_pid():
    """Authenticate the native input pipe's creator, not just a descendant PID.

    CreatePipe uses a uniquely named pipe internally. Unavailable peer metadata
    is unknown, including a console/PTY or a shell-created replacement pipe.
    The inherited handle is queried only; it is never closed or reconfigured.
    """
    from ctypes import wintypes as w
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.GetStdHandle.argtypes = (w.DWORD,)
    kernel.GetStdHandle.restype = w.HANDLE
    kernel.GetFileType.argtypes = (w.HANDLE,)
    kernel.GetFileType.restype = w.DWORD
    kernel.GetNamedPipeServerProcessId.argtypes = (w.HANDLE, ctypes.POINTER(w.ULONG))
    kernel.GetNamedPipeServerProcessId.restype = w.BOOL
    handle = kernel.GetStdHandle(0xfffffff6)  # STD_INPUT_HANDLE
    pid = w.ULONG()
    if (not handle or kernel.GetFileType(handle) != 3 or
            not kernel.GetNamedPipeServerProcessId(handle, ctypes.byref(pid)) or not pid.value):
        return None
    return int(pid.value)


class WindowReader:
    def __init__(self):
        from ctypes import wintypes as w
        self.w = w
        self.api = ctypes.WinDLL('user32', use_last_error=True)
        self.api.GetWindowThreadProcessId.argtypes = (w.HWND, ctypes.POINTER(w.DWORD))
        self.api.GetWindowThreadProcessId.restype = w.DWORD
        self.api.GetWindowTextW.argtypes = (w.HWND, w.LPWSTR, ctypes.c_int)
        self.api.GetWindowTextW.restype = ctypes.c_int
        self.api.IsWindow.argtypes = (w.HWND,)
        self.api.IsWindow.restype = w.BOOL

    def read(self, hwnd):
        pid, text = self.w.DWORD(), ctypes.create_unicode_buffer(4096)
        if (not self.api.IsWindow(hwnd)
                or not self.api.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                or not self.api.GetWindowTextW(hwnd, text, len(text))):
            raise CallbackRefused('window_unavailable')
        return pid.value, text.value


def signed_by(path, publisher):
    """Vendor signature check at explicit bind time; no policy override."""
    executable = Path(os.environ['SystemRoot']) / 'System32/WindowsPowerShell/v1.0/powershell.exe'
    environment = dict(os.environ, WATCHDOG_SIGNATURE_PATH=str(path))
    script = ('$s=Get-AuthenticodeSignature -LiteralPath $env:WATCHDOG_SIGNATURE_PATH; '
              '[pscustomobject]@{valid=($s.Status -eq "Valid");'
              'subject=$s.SignerCertificate.Subject}|ConvertTo-Json -Compress')
    result = subprocess.run([str(executable), '-NoProfile', '-NonInteractive', '-Command', script],
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        timeout=15, shell=False, creationflags=subprocess.CREATE_NO_WINDOW, env=environment)
    require(result.returncode == 0 and len(result.stdout) <= 16384 and not result.stderr,
            'signature_check_unavailable')
    value = json.loads(result.stdout.decode('utf-8-sig'))
    require(value.get('valid') is True and
            re.search(r'(?:^|,\s*)CN=' + re.escape(publisher) + r'(?:,|$)', value.get('subject', '')),
            'unapproved_image_signature')


def private_path(path, reader=None):
    """Owner and DACL check; never repair ACLs or change system policy."""
    return _trusted_path(path,reader,system_owner=False)


def trusted_tool_path(path,reader=None):
    """Public pinned tools may be system/admin-owned; other writers still fail.

    Never use this for private workspace, configuration or runtime data.
    """
    return _trusted_path(path,reader,system_owner=True)


def windows_os_tool_path(path,reader=None):
    """Read-only OS-file ACL check allowing the Windows servicing owner.

    Call only for an independently OS-resolved system binary. Private state and
    ordinary vendor tools keep their existing ownership boundary.
    """
    return _trusted_path(path,reader,system_owner=True,trusted_installer=True)


def _trusted_path(path,reader=None,*,system_owner,trusted_installer=False):
    if sys.platform != 'win32':
        value = Path(path).lstat()
        return (value.st_uid==os.getuid() or system_owner and value.st_uid==0) and not value.st_mode & 0o022
    from ctypes import wintypes as w
    reader = reader or Win32ProcessReader()
    security, kernel = reader._security, reader._kernel
    security.GetNamedSecurityInfoW.argtypes = (w.LPWSTR, ctypes.c_int, w.DWORD,
        ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p),
        ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p))
    security.GetNamedSecurityInfoW.restype = w.DWORD
    security.GetAce.argtypes = (ctypes.c_void_p, w.DWORD, ctypes.POINTER(ctypes.c_void_p))
    security.GetAce.restype = w.BOOL
    security.ConvertStringSidToSidW.argtypes = (w.LPCWSTR, ctypes.POINTER(ctypes.c_void_p))
    security.ConvertStringSidToSidW.restype = w.BOOL
    security.EqualSid.argtypes = (ctypes.c_void_p, ctypes.c_void_p)
    security.EqualSid.restype = w.BOOL
    kernel.LocalFree.argtypes = (ctypes.c_void_p,)
    descriptor, owner, acl = ctypes.c_void_p(), ctypes.c_void_p(), ctypes.c_void_p()
    handles, trusted = [], []
    try:
        current = reader._sid(kernel.GetCurrentProcess(), handles)
        if not current or security.GetNamedSecurityInfoW(str(path), 1, 5, ctypes.byref(owner),
                None, ctypes.byref(acl), None, ctypes.byref(descriptor)) != 0:
            return False
        if not owner or not acl:
            return False
        names=['S-1-5-18', 'S-1-5-32-544']
        if trusted_installer:
            # Canonical local Windows servicing SID. Resolving an account name
            # or matching only a domain string is not the authority boundary.
            names.append('S-1-5-80-956008885-3418522649-1831038044-1853292631-2271478464')
        for name in names:
            sid = ctypes.c_void_p()
            if not security.ConvertStringSidToSidW(name, ctypes.byref(sid)):
                return False
            trusted.append(sid)
        allowed=[current[1]]+trusted
        if (not security.EqualSid(current[1],owner)
                and not (system_owner and any(security.EqualSid(owner,sid) for sid in allowed[1:]))):
            return False
        header = ctypes.string_at(acl, 8)
        count = int.from_bytes(header[4:6], 'little')
        if not 0 < count <= 128:
            return False
        for index in range(count):
            ace = ctypes.c_void_p()
            if not security.GetAce(acl, index, ctypes.byref(ace)):
                return False
            head = ctypes.string_at(ace, 8)
            if head[1] & 0x08:
                # INHERIT_ONLY_ACE is not effective on this object. Each child
                # is checked independently after creation/opening.
                continue
            if head[0] == 1:  # An explicit deny cannot grant write access.
                continue
            if head[0] != 0 or int.from_bytes(head[2:4], 'little') < 12:
                return False
            mask = int.from_bytes(head[4:8], 'little')
            if mask & 0x500D0156:
                sid = ctypes.c_void_p(ace.value + 8)
                if not any(security.EqualSid(sid, candidate) for candidate in allowed):
                    return False
        return True
    finally:
        for handle in handles:
            kernel.CloseHandle(handle)
        for pointer in trusted + [descriptor]:
            if pointer:
                kernel.LocalFree(pointer)


class WindowsCallbackReader:
    """Immutable PID/birth generations and bounded live callback ancestry."""
    def __init__(self, reader=None, windows=None, parse_argv=None, input_peer=None):
        require(sys.platform == 'win32' or reader is not None, 'windows_only_observer')
        self.reader = reader or Win32ProcessReader()
        self.windows = windows or WindowReader()
        self.parse_argv = parse_argv or argv
        self.input_peer = input_peer or stdin_server_pid

    def _entries(self):
        rows = self.reader.entries(MAX_PROCESSES)
        require(rows is not None and len({r.pid for r in rows}) == len(rows), 'process_snapshot_unavailable')
        return {r.pid: r.parent_pid for r in rows}

    def _identity(self, pid):
        value = self.reader.identity(pid)
        require(value is not None and value.alive and value.same_user and value.birth > 0,
                'process_unavailable_or_foreign')
        return value

    def bind(self, *, hwnd, renderer_pid, host_pid, backend_pid, workspace, status, verify_signature=signed_by):
        parents = self._entries()
        main_pid, title = self.windows.read(hwnd)
        require(len(status.encode('utf8')) <= 1048576, 'status_budget')
        windows = re.findall(r'^\s*\S+\s+\S+\s+(\d+)\s+window \[(\d+)\] \((.*)\)\s*$', status, re.M)
        hosts = re.findall(r'^\s*\S+\s+\S+\s+(\d+)\s+extension-host \[(\d+)\]\s*$', status, re.M)
        matches = [(p, n) for p, n, text in windows if text == title]
        require(len(matches) == 1 and matches[0][0] == str(renderer_pid), 'window_ambiguous')
        require([(p, n) for p, n in hosts if n == matches[0][1]] == [(str(host_pid), matches[0][1])],
                'extension_window_ambiguous')
        require(parents.get(renderer_pid) == main_pid and parents.get(host_pid) == main_pid
                and parents.get(backend_pid) == host_pid, 'foreign_process_tree')
        processes = {name: asdict(self._identity(pid)) for name, pid in
            (('main', main_pid), ('renderer', renderer_pid), ('host', host_pid), ('backend', backend_pid))}
        require(len({v['pid'] for v in processes.values()}) == 4, 'repeated_process_role')
        code_image = processes['main']['image']
        require(all(os.path.normcase(processes[k]['image']) == os.path.normcase(code_image)
                    for k in ('renderer', 'host')), 'mixed_editor_images')
        backend = processes['backend']
        args = self.parse_argv(backend['command'])
        require('--hub' in args and '--app_data_dir=antigravity' in args and
            [os.path.normcase(a[len('--add-dir='):]) for a in args if a.startswith('--add-dir=')]
                == [os.path.normcase(str(workspace))], 'backend_workspace_unproven')
        verify_signature(code_image, 'Microsoft Corporation')
        verify_signature(backend['image'], 'Google LLC')
        images = {path: image_pin(path) for path in {code_image, backend['image']}}
        binding = dict(hwnd=hwnd, window_number=matches[0][1], processes=processes, images=images)
        self.current(binding)
        return binding

    def current(self, binding, *, callback_pid=None):
        require(type(binding) is dict and set(binding) == {'hwnd','window_number','processes','images'},
                'native_binding_schema')
        require(type(binding['hwnd']) is int and binding['hwnd'] > 0 and
            isinstance(binding['window_number'], str) and
            re.fullmatch(r'[0-9]{1,6}', binding['window_number']), 'native_window_schema')
        processes = binding['processes']
        require(type(processes) is dict and set(processes) == {'main','renderer','host','backend'},
                'native_process_roles')
        for value in processes.values():
            require(type(value) is dict and set(value) == {'pid','birth','image','command','same_user','alive'} and
                type(value['pid']) is int and 0 < value['pid'] < 2**32 and
                type(value['birth']) is int and value['birth'] > 0 and value['same_user'] is True and
                value['alive'] is True and isinstance(value['image'], str) and os.path.isabs(value['image']) and
                isinstance(value['command'], str) and 0 < len(value['command']) <= 32768,
                'native_process_schema')
        require(len({v['pid'] for v in processes.values()}) == 4 and
            processes['main']['image'] == processes['renderer']['image'] == processes['host']['image'],
            'native_process_role_collision')
        images = binding['images']
        require(type(images) is dict and set(images) == {v['image'] for v in processes.values()},
                'native_image_pin_coverage')
        for pin in images.values():
            require(type(pin) is dict and set(pin) == {'stamp','sha256'} and
                type(pin['stamp']) is list and len(pin['stamp']) == 5 and
                all(type(v) is int and v >= 0 for v in pin['stamp']) and
                isinstance(pin['sha256'], str) and re.fullmatch(r'[0-9a-f]{64}',pin['sha256']),
                'native_image_pin_schema')
        parents = self._entries()
        current = {}
        for name, expected in binding['processes'].items():
            value = self._identity(expected['pid'])
            require(asdict(value) == expected, 'process_generation_changed')
            current[name] = value
        require(parents.get(current['backend'].pid) == current['host'].pid and
            parents.get(current['host'].pid) == current['main'].pid and
            parents.get(current['renderer'].pid) == current['main'].pid, 'process_parent_changed')
        require(self.windows.read(binding['hwnd'])[0] == current['main'].pid, 'window_generation_changed')
        for path, pin in binding['images'].items():
            require(file_stamp(path) == pin['stamp'], 'image_generation_changed')
        if callback_pid is not None:
            child = self._identity(callback_pid)
            seen = set()
            frozen_parent = False
            for _ in range(6):
                require(child.pid not in seen, 'callback_ancestry_cycle')
                seen.add(child.pid)
                parent_pid = parents.get(child.pid)
                require(parent_pid is not None, 'callback_parent_unavailable')
                parent = self._identity(parent_pid)
                require(parent.birth <= child.birth, 'callback_parent_reused')
                if parent.pid == current['backend'].pid:
                    peer = self.input_peer()
                    require(type(peer) is int and peer == parent.pid, 'callback_input_pipe_owner_unproven')
                    return dict(callback_authenticated=True, native_writer_exclusive=False,
                        callback_input_pipe_authenticated=True, native_control=False,
                        callback_frozen_parent_verified=frozen_parent,
                        backend_pid=parent.pid, backend_birth=parent.birth)
                # One-file PyInstaller starts this callback as a worker of its
                # same-image bootloader. Permit only our own direct parent;
                # later ancestors still have to be cmd.exe and the exact Google
                # backend, whose input-pipe ownership remains mandatory.
                own_bootloader = (child.pid == callback_pid == os.getpid() and
                    getattr(sys, 'frozen', False) is True and
                    os.path.normcase(os.path.abspath(child.image)) ==
                        os.path.normcase(os.path.abspath(sys.executable)) and
                    os.path.normcase(parent.image) == os.path.normcase(child.image))
                require(own_bootloader or Path(parent.image).name.casefold() == 'cmd.exe',
                        'foreign_callback_ancestor')
                frozen_parent = frozen_parent or own_bootloader
                child = parent
            raise CallbackRefused('callback_ancestry_budget')
        return dict(current=True, native_writer_exclusive=False, native_control=False)

    @contextmanager
    def guard(self, binding, *, callback_pid=None):
        start = time.monotonic()
        proof = self.current(binding, callback_pid=callback_pid)
        yield proof
        require(time.monotonic() - start <= 5, 'callback_guard_expired')
        self.current(binding, callback_pid=callback_pid)
