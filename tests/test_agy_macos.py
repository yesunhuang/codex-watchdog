"""Focused refusal fixtures; real vendor acceptance is recorded separately."""
from copy import deepcopy
import json
from pathlib import Path
from types import SimpleNamespace
import os
import stat
import subprocess
import sys
import sysconfig

import pytest

from codex_watchdog import agy_macos as mac
from codex_watchdog.agent_dispatch import AgentUnavailable

CID = '11111111-2222-4333-8444-555555555555'


@pytest.fixture
def rig(tmp_path, monkeypatch):
    root = tmp_path.resolve()
    workspace = root/'project'; workspace.mkdir(mode=0o700)
    executable = root/'agy'; executable.write_bytes(b'fixture'); executable.chmod(0o700)
    presence = root/'presence'; presence.mkdir(mode=0o700)
    resource = presence/(CID+'.lock'); resource.touch(mode=0o600)
    monkeypatch.setattr(mac.sys, 'platform', 'darwin')
    # Synthetic Darwin fixtures also run on Windows. Native UID/ACL/libproc
    # acceptance remains in the separately gated real-Darwin child cases.
    monkeypatch.setattr(mac.os, 'getuid', lambda: 1001, raising=False)
    monkeypatch.setattr(mac, 'private_path', lambda path: True)
    monkeypatch.setattr(mac, 'trusted_tool_path', lambda path: True)
    from codex_watchdog import agy_catalog
    monkeypatch.setattr(agy_catalog, 'private_path', lambda path: True)
    monkeypatch.setattr(mac, 'presence_path', lambda cid: presence/(cid+'.lock'))
    monkeypatch.setattr(mac, 'busy', lambda cid: True)
    monkeypatch.setattr(mac, '_darwin_resource_process', lambda p: 123)
    process = dict(pid=123, birth='darwin:123456:123456', uid=mac.os.getuid(),
                   image=str(executable), image_identity=list(mac._identity(executable)),
                   cwd=str(workspace), cwd_identity=list(mac._identity(workspace, directory=True)[:4]))
    monkeypatch.setattr(mac, 'process_snapshot', lambda pid: deepcopy(process))
    # All fixtures must remain offline, including accidental fallback paths.
    monkeypatch.setattr(mac.subprocess, 'run', lambda *a, **k: pytest.fail('native child in fixture'))
    monkeypatch.setattr(mac.ctypes, 'CDLL', lambda *a, **k: pytest.fail('native API in fixture'))
    return SimpleNamespace(workspace=workspace, executable=executable, resource=resource,
        process=process, call=lambda **k: mac.native_owner(CID, workspace, executable, **k))


def test_passive_exact_owner_is_not_a_model_or_execution_grant(rig):
    before = rig.resource.read_bytes(), rig.resource.stat()
    value = rig.call()
    assert value['conversation_id'] == CID and value['process'] == rig.process
    assert value['sole_held_native_owner'] is True
    assert value['execution_authorized'] is False
    assert value['model'] is None and value['effort'] is None
    assert value['original_gui_attach'] is False
    assert (rig.resource.read_bytes(), rig.resource.stat()) == before


@pytest.mark.parametrize('fault', ['pid', 'birth', 'cwd', 'image', 'resource', 'unheld'])
def test_generation_and_scope_races_refuse(rig, monkeypatch, fault):
    calls = [0]
    def holder(path):
        calls[0] += 1
        if calls[0] == 2:
            if fault == 'pid': return 124
            if fault == 'birth': rig.process['birth'] = 'darwin:123456:123457'
            if fault == 'cwd': rig.process['cwd'] = str(rig.workspace.parent)
            if fault == 'image': rig.process['image'] += '-other'
            if fault == 'resource':
                replacement = rig.resource.with_suffix('.replacement')
                replacement.touch(mode=0o600); replacement.replace(rig.resource)
            if fault == 'unheld': monkeypatch.setattr(mac, 'busy', lambda cid: False)
        return 123
    monkeypatch.setattr(mac, '_darwin_resource_process', holder)
    with pytest.raises(AgentUnavailable): rig.call()


@pytest.mark.parametrize('fault', ['ambiguous', 'foreign', 'wrong_cwd', 'wrong_image', 'resource_payload', 'missing'])
def test_unknown_or_foreign_metadata_never_becomes_custody(rig, monkeypatch, fault):
    if fault == 'ambiguous': monkeypatch.setattr(mac, '_darwin_resource_process', lambda p: None)
    if fault == 'foreign':
        def refuse(pid): raise ValueError('foreign real/effective UID')
        monkeypatch.setattr(mac, 'process_snapshot', refuse)
    if fault == 'wrong_cwd': rig.process['cwd'] = str(rig.workspace.parent)
    if fault == 'wrong_image': rig.process['image'] += '-other'
    if fault == 'resource_payload': rig.resource.write_bytes(b'unexpected')
    if fault == 'missing': rig.resource.unlink()
    with pytest.raises(AgentUnavailable): rig.call()


def test_released_resource_does_not_prove_expected_author_exit(rig, monkeypatch):
    monkeypatch.setattr(mac, 'busy', lambda cid: False)
    assert rig.call() is None
    with pytest.raises(AgentUnavailable, match='author_exit_unverified'):
        rig.call(expected=rig.process)


def test_expected_birth_is_checked_without_permanent_model_identity(rig):
    assert rig.call(expected=rig.process)['process'] == rig.process
    prior = dict(rig.process, birth='darwin:123455:123456')
    with pytest.raises(AgentUnavailable, match='expected_generation_changed'):
        rig.call(expected=prior)


def test_same_workspace_distinct_uuids_keep_distinct_resources(rig):
    other = 'aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee'
    (rig.resource.parent/(other+'.lock')).touch(mode=0o600)
    a = rig.call()
    b = mac.native_owner(other, rig.workspace, rig.executable)
    assert a['conversation_id'] != b['conversation_id']
    assert a['presence']['path'] != b['presence']['path']


def test_observation_uses_only_exact_indexed_vendor_scope(rig, monkeypatch):
    calls = []
    def vendor(cid, cwd, *, database):
        calls.append((cid, cwd, database))
        return dict(conversation_id=cid, indexed_exact_lookup=True, step_count=3, idle=True)
    monkeypatch.setattr(mac, 'vendor_session', vendor)
    value = mac.observe_session(CID, rig.workspace, rig.executable, database=Path('/fixture.db'))
    assert calls == [(CID, rig.workspace, Path('/fixture.db'))]
    assert value['status'] == 'interactive'  # Vendor model idleness never overrides held native author.
    assert value['execution_authorized'] is False


def test_unknown_custody_keeps_passive_metadata_and_blocks_execution(rig, monkeypatch):
    monkeypatch.setattr(mac, 'vendor_session', lambda *a, **k: dict(conversation_id=CID, step_count=3))
    rig.resource.unlink()
    result = mac.observe_session(CID, rig.workspace, rig.executable)
    assert result['vendor']['conversation_id'] == CID
    assert result['status'] == 'unverified' and result['native_reason']
    assert result['native_owner'] is None and result['execution_authorized'] is False


def _fixture_diagnostics(executable, *, fixture_mode, copy_probe_reason=None):
    """Bounded, credential-free metadata describing the Darwin fixture executable."""
    info = executable.lstat()
    euid = os.geteuid() if hasattr(os, 'geteuid') else None
    return dict(
        fixture_mode=fixture_mode,
        executable=str(executable),
        uid=info.st_uid,
        euid=euid,
        mode_octal=oct(stat.S_IMODE(info.st_mode)),
        nlink=info.st_nlink,
        is_reg=stat.S_ISREG(info.st_mode),
        trusted_tool_path=mac.trusted_tool_path(executable),
        copy_probe_reason=copy_probe_reason,
    )


def _make_pinned_ci_interpreter_identity(pinned_exe, real_identity):
    """Synthetic file-trust seam pinned strictly to one exact CI interpreter.

    Used only when a shared CI framework interpreter cannot be copied safely
    into an owned private 0o700 executable and fails file-trust metadata.
    Preserves safe_path, S_ISREG, exact inode/uid/mode/size/mtime/ctime pin,
    and delegates all other paths (workspace, presence, cwd, other tools) to
    real unmodified agy_macos._identity.
    """
    checked_pin = mac.safe_path(pinned_exe)
    pin_stat = checked_pin.lstat()
    if not stat.S_ISREG(pin_stat.st_mode):
        mac._refuse('path_untrusted')
    pinned_identity = (
        pin_stat.st_dev, pin_stat.st_ino, pin_stat.st_uid, pin_stat.st_mode,
        pin_stat.st_size, pin_stat.st_mtime_ns, pin_stat.st_ctime_ns,
    )

    def _pinned_identity(path, *, directory=False, tool=False):
        checked = mac.safe_path(path)
        if tool and not directory and checked == checked_pin:
            current = checked.lstat()
            current_identity = (
                current.st_dev, current.st_ino, current.st_uid, current.st_mode,
                current.st_size, current.st_mtime_ns, current.st_ctime_ns,
            )
            if not stat.S_ISREG(current.st_mode) or current_identity != pinned_identity:
                mac._refuse('path_untrusted')
            return current_identity
        return real_identity(path, directory=directory, tool=tool)

    return _pinned_identity


def _prepare_owned_python_fixture(root, workspace):
    """Try to prepare a real current-user 0o700 single-link Python executable.

    Never modifies or chmods the shared CI/system interpreter. Returns
    (executable, child_env, None) if the owned copy executes and passes real
    agy_macos._identity(..., tool=True), else (None, None, reason).
    """
    try:
        source = mac._image(os.getpid())
    except Exception:
        source = Path(sys.executable).resolve(strict=True)
    bin_dir = root / 'owned-bin'
    bin_dir.mkdir(mode=0o700, exist_ok=True)
    os.chmod(bin_dir, 0o700)
    owned = bin_dir / 'fixture-python'
    try:
        src_stat = source.lstat()
        if not stat.S_ISREG(src_stat.st_mode) or not 0 < src_stat.st_size <= 64 * 1024 * 1024:
            return None, None, 'source_size_or_type_unsupported'
        fd = os.open(owned, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o700)
        try:
            with source.open('rb') as src, os.fdopen(fd, 'wb') as dst:
                while True:
                    chunk = src.read(1048576)
                    if not chunk:
                        break
                    dst.write(chunk)
        except Exception:
            if owned.exists():
                owned.unlink()
            raise
        os.chmod(owned, 0o700)
        mac._identity(owned, tool=True)
    except Exception as exc:
        if owned.exists():
            owned.unlink()
        return None, None, 'copy_failed:' + type(exc).__name__

    child_env = dict(os.environ)
    child_env['PYTHONHOME'] = sys.base_prefix
    libdir = sysconfig.get_config_var('LIBDIR')
    if isinstance(libdir, str) and libdir:
        existing = child_env.get('DYLD_LIBRARY_PATH', '')
        child_env['DYLD_LIBRARY_PATH'] = libdir if not existing else libdir + ':' + existing
    fw_prefix = sysconfig.get_config_var('PYTHONFRAMEWORKPREFIX')
    if isinstance(fw_prefix, str) and fw_prefix:
        existing_fw = child_env.get('DYLD_FRAMEWORK_PATH', '')
        child_env['DYLD_FRAMEWORK_PATH'] = fw_prefix if not existing_fw else fw_prefix + ':' + existing_fw
    try:
        probe = subprocess.run(
            [str(owned), '-c', 'import fcntl, os; print(os.getpid())'],
            cwd=workspace,
            env=child_env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        owned.unlink()
        return None, None, 'probe_error:' + type(exc).__name__
    if probe.returncode != 0 or not probe.stdout.strip().isdigit():
        owned.unlink()
        return None, None, f'probe_exit:{probe.returncode}'
    return owned, child_env, None


@pytest.fixture
def native(tmp_path, monkeypatch):
    if sys.platform != 'darwin':
        pytest.skip('requires real Darwin libproc/lsof/FLOCK; not vendor native acceptance')
    root = tmp_path.resolve()
    workspace = root / 'workspace'; workspace.mkdir(mode=0o700); os.chmod(workspace, 0o700)
    presence = root / 'presence'; presence.mkdir(mode=0o700); os.chmod(presence, 0o700)
    resource = presence / (CID + '.lock')
    owned_exe, child_env, copy_reason = _prepare_owned_python_fixture(root, workspace)
    launch_exe = str(owned_exe) if owned_exe is not None else sys.executable
    child = subprocess.Popen([launch_exe, '-u', '-c', '''
import fcntl,os,sys
fd=os.open(sys.argv[1],os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600)
os.chmod(sys.argv[1],0o600)
with os.fdopen(fd,'wb') as f:
 fcntl.flock(f,fcntl.LOCK_EX)
 print(os.getpid(),flush=True)
 for line in sys.stdin:
  if line.strip()=='release':
   fcntl.flock(f,fcntl.LOCK_UN);print('released',flush=True)
  else:break
''', str(resource)], cwd=workspace, env=child_env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, text=True)
    try:
        pid = int(child.stdout.readline().strip())
        actual_exe = mac._image(pid)
        if owned_exe is not None:
            assert actual_exe == owned_exe
            fixture_mode = 'owned_private_copy'
        else:
            try:
                mac._identity(actual_exe, tool=True)
                fixture_mode = 'host_trusted_interpreter'
            except AgentUnavailable:
                # Synthetic file-trust prerequisite pinned strictly to this exact CI interpreter.
                monkeypatch.setattr(
                    mac, '_identity', _make_pinned_ci_interpreter_identity(actual_exe, mac._identity)
                )
                fixture_mode = 'synthetic_pinned_ci_interpreter_file_trust'
        diagnostics = _fixture_diagnostics(
            actual_exe, fixture_mode=fixture_mode, copy_probe_reason=copy_reason
        )
        monkeypatch.setattr(mac, 'presence_path', lambda cid: presence / (cid + '.lock'))
        from codex_watchdog import agy_presence
        monkeypatch.setattr(agy_presence, 'presence_path', lambda cid: presence / (cid + '.lock'))
        yield SimpleNamespace(
            child=child,
            pid=pid,
            root=workspace,
            resource=resource,
            executable=actual_exe,
            diagnostics=diagnostics,
        )
    finally:
        child.communicate('exit\n', timeout=5)
        assert child.returncode == 0


def test_real_darwin_generation_image_cwd_and_held_lock(native):
    try:
        value = mac.native_owner(CID, native.root, native.executable)
    except AgentUnavailable as error:
        pytest.fail(f'native_owner failed unexpectedly: {error}; fixture={native.diagnostics}')
    assert value['process']['pid'] == native.pid
    assert value['process']['birth'] == mac._darwin_birth(native.pid)
    assert value['process']['image'] == str(native.executable)
    assert value['process']['cwd'] == str(native.root)
    native.child.stdin.write('release\n'); native.child.stdin.flush()
    assert native.child.stdout.readline().strip() == 'released'
    assert mac.native_owner(CID, native.root, native.executable) is None
    assert native.child.poll() is None


def test_real_darwin_second_opener_refuses_without_signalling_owner(native):
    with native.resource.open('rb'):
        with pytest.raises(AgentUnavailable) as exc_info:
            mac.native_owner(CID, native.root, native.executable)
        assert 'sole_held_owner_unavailable' in str(exc_info.value), (
            f'unexpected refusal: {exc_info.value}; fixture={native.diagnostics}'
        )
        assert native.child.poll() is None


def _mac_callback_fixture(rig, *, frozen=False):
    cb_pid = os.getpid() if frozen else 87227
    wrapper_pid = 87220
    native_pid = rig.process['pid']
    cb_image = str(Path(sys.executable).resolve())
    exe_sha = mac.executable_hash(rig.executable)
    child = dict(
        pid=cb_pid,
        birth='darwin:123456:223456',
        uid=rig.process['uid'],
        image=cb_image,
        image_identity=[1, 2, rig.process['uid'], 0o100755, 10, 1, 1],
        cwd=str(rig.workspace),
        cwd_identity=list(rig.process['cwd_identity']),
    )
    wrapper = dict(child, pid=wrapper_pid, birth='darwin:123456:173456')
    snaps = {native_pid: dict(rig.process), cb_pid: child}
    parents = {cb_pid: native_pid, native_pid: 1}
    if frozen:
        snaps[wrapper_pid] = wrapper
        parents[cb_pid] = wrapper_pid
        parents[wrapper_pid] = native_pid
    cursor = dict(conversation_id=CID, step_count=8, last_user_step_index=5)
    pipe_ok = [True]
    raw = json.dumps(
        dict(
            conversation_id=CID,
            session_id=CID,
            cwd=str(rig.workspace),
            workspace=dict(current_dir=str(rig.workspace)),
            model=dict(id='Gemini 4 Neon (High)', effort='high'),
            version='1.5.24',
            agent_state='idle',
        )
    ).encode('utf8')
    return SimpleNamespace(
        raw=raw,
        exe_sha=exe_sha,
        cb_pid=cb_pid,
        wrapper_pid=wrapper_pid,
        snaps=snaps,
        parents=parents,
        cursor=cursor,
        pipe_ok=pipe_ok,
        reader=SimpleNamespace(
            native_owner=lambda cid, ws, exe, expected=None: rig.call(expected=expected),
            process_snapshot=lambda pid: deepcopy(snaps[pid]),
            parent_pid=lambda pid: parents[pid],
            vendor_session=lambda cid, ws, database=None, allow_empty=True: deepcopy(cursor),
            executable_hash=lambda exe: exe_sha,
        ),
    )


def test_synthetic_macos_authenticate_callback_direct_and_own_frozen_parent(rig, monkeypatch):
    # Direct held native CLI parent (C661 shape).
    direct = _mac_callback_fixture(rig, frozen=False)
    res = mac.authenticate_callback(
        direct.raw,
        CID,
        rig.workspace,
        rig.executable,
        expected_sha256=direct.exe_sha,
        reader=direct.reader,
        callback_pid=direct.cb_pid,
        stdin_is_pipe=lambda: direct.pipe_ok[0],
    )
    assert res['callback_origin_authenticated'] is True
    assert res['callback_frozen_bootloader_verified'] is False
    assert res['platform'] == 'darwin'
    assert res['native_writer']['pid'] == rig.process['pid']
    assert res['native_cursor'] == direct.cursor
    assert res['execution_authorized'] is False
    assert res['effective_policy_authenticated'] is False

    # Own frozen bootloader parent (only when sys.frozen is True and callback_pid == os.getpid()).
    frozen = _mac_callback_fixture(rig, frozen=True)
    monkeypatch.setattr(mac.sys, 'frozen', True, raising=False)
    fres = mac.authenticate_callback(
        frozen.raw,
        CID,
        rig.workspace,
        rig.executable,
        expected_sha256=frozen.exe_sha,
        reader=frozen.reader,
        callback_pid=frozen.cb_pid,
        stdin_is_pipe=lambda: frozen.pipe_ok[0],
    )
    assert fres['callback_origin_authenticated'] is True
    assert fres['callback_frozen_bootloader_verified'] is True
    assert fres['execution_authorized'] is False


@pytest.mark.parametrize(
    'fault',
    [
        'live_override_pid',
        'live_override_parent',
        'live_override_pipe',
        'non_pipe_stdin',
        'idle_owner',
        'foreign_uid',
        'wrong_cb_image',
        'wrong_parent',
        'nonfrozen_wrapper',
        'double_wrapper',
        'wrapper_wrong_image',
        'birth_order',
        'post_cursor_changed',
        'post_pipe_closed',
        'post_parent_changed',
    ],
)
def test_synthetic_macos_authenticate_callback_refuses_faults(rig, monkeypatch, fault):
    if fault == 'live_override_pid':
        with pytest.raises(AgentUnavailable, match='callback_live_overrides_forbidden'):
            mac.authenticate_callback(b'{}', CID, rig.workspace, rig.executable, expected_sha256='a' * 64, callback_pid=999999)
        return
    if fault == 'live_override_parent':
        with pytest.raises(AgentUnavailable, match='callback_live_overrides_forbidden'):
            mac.authenticate_callback(b'{}', CID, rig.workspace, rig.executable, expected_sha256='a' * 64, parent_pid=lambda _: 1)
        return
    if fault == 'live_override_pipe':
        with pytest.raises(AgentUnavailable, match='callback_live_overrides_forbidden'):
            mac.authenticate_callback(b'{}', CID, rig.workspace, rig.executable, expected_sha256='a' * 64, stdin_is_pipe=lambda: True)
        return

    use_frozen = fault in ('double_wrapper', 'wrapper_wrong_image')
    fx = _mac_callback_fixture(rig, frozen=use_frozen or fault == 'nonfrozen_wrapper')
    if use_frozen:
        monkeypatch.setattr(mac.sys, 'frozen', True, raising=False)
    else:
        monkeypatch.setattr(mac.sys, 'frozen', False, raising=False)

    expected_sha = fx.exe_sha
    if fault == 'non_pipe_stdin':
        fx.pipe_ok[0] = False
    elif fault == 'idle_owner':
        monkeypatch.setattr(mac, 'busy', lambda cid: False)
    elif fault == 'foreign_uid':
        fx.snaps[fx.cb_pid]['uid'] += 1
    elif fault == 'wrong_cb_image':
        fx.snaps[fx.cb_pid]['image'] += '.spoof'
    elif fault == 'wrong_parent':
        fx.parents[fx.cb_pid] = 99999
    elif fault == 'double_wrapper':
        extra = dict(fx.snaps[fx.wrapper_pid], pid=87219, birth='darwin:123456:150000')
        fx.snaps[87219] = extra
        fx.parents[fx.wrapper_pid] = 87219
        fx.parents[87219] = rig.process['pid']
    elif fault == 'wrapper_wrong_image':
        fx.snaps[fx.wrapper_pid]['image'] += '.other'
    elif fault == 'birth_order':
        fx.snaps[fx.cb_pid]['birth'] = 'darwin:123455:000000'
    elif fault == 'post_cursor_changed':
        calls = [0]
        def moving_cursor(cid, ws, database=None, allow_empty=True):
            calls[0] += 1
            return dict(fx.cursor, step_count=fx.cursor['step_count'] + calls[0])
        fx.reader.vendor_session = moving_cursor
    elif fault == 'post_pipe_closed':
        calls = [0]
        def closing_pipe():
            calls[0] += 1
            return calls[0] == 1
        with pytest.raises(AgentUnavailable, match='callback_sample_changed'):
            mac.authenticate_callback(
                fx.raw, CID, rig.workspace, rig.executable,
                expected_sha256=expected_sha, reader=fx.reader,
                callback_pid=fx.cb_pid, stdin_is_pipe=closing_pipe,
            )
        return
    elif fault == 'post_parent_changed':
        calls = [0]
        def moving_parent(pid):
            calls[0] += 1
            return 99999 if calls[0] > 1 else fx.parents[pid]
        fx.reader.parent_pid = moving_parent

    with pytest.raises(AgentUnavailable):
        mac.authenticate_callback(
            fx.raw,
            CID,
            rig.workspace,
            rig.executable,
            expected_sha256=expected_sha,
            reader=fx.reader,
            callback_pid=fx.cb_pid,
            stdin_is_pipe=lambda: fx.pipe_ok[0],
        )


def test_synthetic_macos_callback_legacy_executable_digest_is_inert(rig):
    fx = _mac_callback_fixture(rig)
    fx.reader.executable_hash = lambda exe: pytest.fail('callback must not hash native executable content')
    result = mac.authenticate_callback(
        fx.raw, CID, rig.workspace, rig.executable,
        expected_sha256='f' * 64, reader=fx.reader,
        callback_pid=fx.cb_pid, stdin_is_pipe=lambda: fx.pipe_ok[0],
    )
    assert result['callback_origin_authenticated'] is True
    assert result['native_writer']['pid'] == rig.process['pid']
    assert result['native_writer']['birth'] == rig.process['birth']
    assert result['native_cursor'] == fx.cursor
    assert result['execution_authorized'] is False


@pytest.mark.parametrize(
    'case,directory,tool,st_mode,st_uid,st_nlink,expect_ok',
    [
        ('root_tool_0755_single', False, True, stat.S_IFREG | 0o755, 0, 1, True),
        ('user_tool_0700_single', False, True, stat.S_IFREG | 0o700, 501, 1, True),
        ('user_private_file_0600', False, False, stat.S_IFREG | 0o600, 501, 1, True),
        ('user_private_dir_0700', True, False, stat.S_IFDIR | 0o700, 501, 2, True),
        ('group_writable_tool_0775', False, True, stat.S_IFREG | 0o775, 0, 1, False),
        ('world_writable_tool_0757', False, True, stat.S_IFREG | 0o757, 0, 1, False),
        ('foreign_uid_tool', False, True, stat.S_IFREG | 0o755, 999, 1, False),
        ('root_private_file_refused', False, False, stat.S_IFREG | 0o600, 0, 1, False),
        ('group_writable_private_dir', True, False, stat.S_IFDIR | 0o775, 501, 2, False),
        ('hardlinked_tool_refused', False, True, stat.S_IFREG | 0o755, 0, 2, False),
        ('hardlinked_private_refused', False, False, stat.S_IFREG | 0o600, 501, 2, False),
        ('dir_passed_as_tool_file', False, True, stat.S_IFDIR | 0o755, 0, 2, False),
        ('file_passed_as_dir', True, False, stat.S_IFREG | 0o700, 501, 1, False),
    ],
)
def test_synthetic_macos_identity_strict_mode_uid_and_hardlink_guards(
    tmp_path, monkeypatch, case, directory, tool, st_mode, st_uid, st_nlink, expect_ok
):
    from codex_watchdog import antigravity_windows as aw

    target = tmp_path.resolve() / ('dir-' + case if directory else 'bin-' + case)
    if directory:
        target.mkdir()
    else:
        target.write_bytes(b'synthetic')
    fake_stat = SimpleNamespace(
        st_dev=1,
        st_ino=42,
        st_uid=st_uid,
        st_mode=st_mode,
        st_nlink=st_nlink,
        st_size=9,
        st_mtime_ns=100,
        st_ctime_ns=100,
        st_file_attributes=0,
    )
    monkeypatch.setattr(aw.sys, 'platform', 'darwin')
    monkeypatch.setattr(aw.os, 'getuid', lambda: 501, raising=False)
    real_lstat = Path.lstat
    monkeypatch.setattr(Path, 'lstat', lambda self: fake_stat if self == target else real_lstat(self))

    if expect_ok:
        ident = mac._identity(target, directory=directory, tool=tool)
        assert ident == (1, 42, st_uid, st_mode)
    else:
        with pytest.raises(AgentUnavailable, match='headless_macos_path_untrusted'):
            mac._identity(target, directory=directory, tool=tool)


def test_synthetic_pinned_ci_interpreter_seam_restricts_to_exact_pinned_tool(tmp_path):
    root = tmp_path.resolve()
    pinned = root / 'ci-python'
    pinned.write_bytes(b'ci-interpreter-v1')
    other = root / 'other-tool'
    other.write_bytes(b'other')

    seen = []
    def strict_real_identity(path, *, directory=False, tool=False):
        seen.append((path, directory, tool))
        mac._refuse('path_untrusted')

    seam = _make_pinned_ci_interpreter_identity(pinned, strict_real_identity)

    # Exact pinned regular tool passes while unchanged.
    ident = seam(pinned, tool=True)
    assert len(ident) == 7 and seen == []

    # Private check (tool=False), directory check, and any other executable delegate to strict real check.
    with pytest.raises(AgentUnavailable, match='path_untrusted'):
        seam(pinned, tool=False)
    with pytest.raises(AgentUnavailable, match='path_untrusted'):
        seam(pinned, directory=True, tool=True)
    with pytest.raises(AgentUnavailable, match='path_untrusted'):
        seam(other, tool=True)
    assert len(seen) == 3

    # Replacing or mutating the pinned executable immediately fails closed.
    pinned.write_bytes(b'ci-interpreter-v2-mutated')
    with pytest.raises(AgentUnavailable, match='path_untrusted'):
        seam(pinned, tool=True)


def test_synthetic_fixture_diagnostics_bounded_and_credential_free(tmp_path, monkeypatch):
    exe = tmp_path.resolve() / 'python-fixture'
    exe.write_bytes(b'fixture')
    monkeypatch.setattr(mac, 'trusted_tool_path', lambda _: False)
    diag = _fixture_diagnostics(
        exe,
        fixture_mode='synthetic_pinned_ci_interpreter_file_trust',
        copy_probe_reason='probe_exit:1',
    )
    assert set(diag) == {
        'fixture_mode',
        'executable',
        'uid',
        'euid',
        'mode_octal',
        'nlink',
        'is_reg',
        'trusted_tool_path',
        'copy_probe_reason',
    }
    assert diag['is_reg'] is True and diag['trusted_tool_path'] is False
    assert diag['copy_probe_reason'] == 'probe_exit:1'
