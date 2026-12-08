"""Fixture helper tests; mock CLI success is not packaged/native acceptance."""
from contextlib import closing
import importlib.util
import json
import os
from pathlib import Path
import shlex
import shutil
import sqlite3
import subprocess
import sys
import sysconfig
import time
from types import SimpleNamespace

import pytest

SOURCE = Path(__file__).resolve().parents[1] / "scripts/package_notification_cutover.py"
spec = importlib.util.spec_from_file_location("package_notification_cutover", SOURCE)
helper = importlib.util.module_from_spec(spec)
spec.loader.exec_module(helper)
linux = pytest.mark.skipif(sys.platform != "linux", reason="actual Linux /proc fixture proof")
SID = "11111111-2222-4333-8444-555555555555"


@pytest.mark.parametrize("state", ["Z", "X"])
def test_census_exit_transition_requires_positive_terminal_observation(monkeypatch, state):
    row = dict(pid=12345, state=state, nonexecuting=True)
    observations = iter([FileNotFoundError(), FileNotFoundError(), row])
    sleeps = []
    def observe(pid):
        assert pid == 12345
        value = next(observations)
        if isinstance(value, Exception):
            raise value
        return value
    monkeypatch.setattr(helper, "proc_record", observe)
    monkeypatch.setattr(helper.time, "sleep", sleeps.append)
    result, vanished = helper._census_record(SimpleNamespace(name="12345", exists=lambda: True))
    assert result == row and vanished is False
    assert sum(sleeps) <= .02


def test_census_missing_exe_never_retires_a_still_live_unknown_process(monkeypatch):
    calls, sleeps = [], []
    def unavailable(pid):
        calls.append(pid)
        raise FileNotFoundError("image unavailable while PID remains")
    monkeypatch.setattr(helper, "proc_record", unavailable)
    monkeypatch.setattr(helper.time, "sleep", sleeps.append)
    with pytest.raises(AssertionError, match="live fixture census image unavailable"):
        helper._census_record(SimpleNamespace(name="12345", exists=lambda: True))
    assert 1 < len(calls) <= 3 and sum(sleeps) <= .02


def test_census_missing_image_requires_actual_pid_absence(monkeypatch):
    def absent(pid):
        raise FileNotFoundError()
    monkeypatch.setattr(helper, "proc_record", absent)
    assert helper._census_record(SimpleNamespace(name="12345", exists=lambda: False)) == (None, True)


def test_census_recovered_live_image_remains_live(monkeypatch):
    row = dict(pid=12345, state="R", nonexecuting=False, image=[1, 2])
    observations = iter([FileNotFoundError(), row])
    def observe(pid):
        value = next(observations)
        if isinstance(value, Exception):
            raise value
        return value
    monkeypatch.setattr(helper, "proc_record", observe)
    monkeypatch.setattr(helper.time, "sleep", lambda seconds: None)
    assert helper._census_record(SimpleNamespace(name="12345", exists=lambda: True)) == (row, False)


@pytest.fixture
def native_census_available():
    tracker = helper.FixtureSenders.__new__(helper.FixtureSenders)
    tracker.groups, tracker.images, tracker.processes = set(), {}, []
    try:
        tracker.census()
    except PermissionError as error:
        # A shared development host can hide another same-UID process image.
        # Never interpret that gap as exclusion. CI and the actual package
        # fixture must supply complete native evidence and may not skip it.
        if os.environ.get("CI"):
            raise
        pytest.skip("native census capability unavailable: %s; actual packaged proof remains required" % error)


def test_fixture_canonical_json_preserves_portable_utf8_and_key_order():
    value={'z':[1,'nonsecret-\u2603'],'a':True}
    encoded=helper.canonical(value)
    assert json.loads(encoded)==value and encoded.startswith(b'{"a":true,"z":')
    assert 'nonsecret-\u2603'.encode('utf-8') in encoded


def test_unreadable_census_model_refuses(monkeypatch):
    tracker = helper.FixtureSenders.__new__(helper.FixtureSenders)
    tracker.groups, tracker.images, tracker.processes = set(), {}, []
    entry = SimpleNamespace(name="12345")
    original = Path.iterdir
    monkeypatch.setattr(Path, "iterdir", lambda path: iter([entry]) if str(path) == str(Path("/proc")) else original(path))
    def unavailable(pid):
        raise PermissionError("modeled unreadable live same-UID process")
    monkeypatch.setattr(helper, "proc_record", unavailable)
    monkeypatch.setattr(os, "getuid", lambda: 1000, raising=False)
    with pytest.raises(PermissionError, match="modeled unreadable"):
        tracker.census()


def python_image(tmp_path):
    # Copy the actual ELF, independent of a distribution command's wrapper or
    # multicall implementation. This fixture imports no application modules.
    image = tmp_path / "unique-fixture-python"
    shutil.copyfile("/proc/self/exe", image)
    image.chmod(0o700)
    with image.open("rb") as stream:
        assert stream.read(4) == b"\x7fELF"
    return image


@linux
def test_native_census_requires_backend_and_detached_image_closure(tmp_path, native_census_available):
    image = python_image(tmp_path)
    probe_environment = {"PYTHONHOME": sys.base_prefix,
        "LD_LIBRARY_PATH": sysconfig.get_config_var("LIBDIR") or str(Path(sys.base_prefix) / "lib")}
    tracker = helper.FixtureSenders(tmp_path, [image])
    ready, release = tmp_path / "ready", tmp_path / "release"
    # Owned controller exits on release; its finite-lived backend stays in the
    # original group. No test process is killed or signaled by this test.
    code = ("import pathlib,subprocess,sys,time; "
            "subprocess.Popen([sys.argv[1],'-S','-c','import time; time.sleep(3)']); pathlib.Path(sys.argv[2]).write_text('ready'); "
            "deadline=time.monotonic()+5\n"
            "while not pathlib.Path(sys.argv[3]).exists() and time.monotonic()<deadline: time.sleep(.01)\n")
    parent = tracker.spawn([sys.executable, "-S", "-c", code, str(image), str(ready), str(release)],
                           env=probe_environment)
    try:
        deadline = time.monotonic() + 3
        while not ready.exists() and time.monotonic() < deadline:
            time.sleep(.01)
        assert ready.exists() and tracker.census()["live"]
        release.touch()
        parent.wait(timeout=3)
        remaining = tracker.census()["live"]
        assert any(r["group"] == parent.pid for r in remaining), "parent exit is not backend closure"
        deadline = time.monotonic() + 5
        while tracker.census()["live"] and time.monotonic() < deadline:
            time.sleep(.03)
        assert not tracker.census()["live"]
        detached = subprocess.Popen([str(image), "-S", "-c", "import time; time.sleep(2)"],
                                    env=probe_environment, start_new_session=True)
        try:
            deadline = time.monotonic() + 1
            while helper.proc_record(detached.pid).get("image") != helper.resource(image):
                assert detached.poll() is None and time.monotonic() < deadline, "fixture ELF not running"
                time.sleep(.01)
            live = tracker.census()["live"]
            assert any(r["pid"] == detached.pid and r["group"] not in tracker.groups for r in live)
        finally:
            detached.wait(timeout=3)
        assert not tracker.census()["live"]
    finally:
        release.touch(exist_ok=True)
        parent.wait(timeout=7)


def setup_mock(tmp_path):
    runtime, home, repo = [tmp_path / name for name in ("runtime", "codex", "repo")]
    for path in (runtime, home, repo):
        path.mkdir()
    script = tmp_path / "mock-cold-cli.py"
    script.write_text("import json,sys\n"
        "assert 'notification-retention-prepare' in sys.argv\n"
        "print(json.dumps({'status':'ready','proof_scope':'caller_native_receipt_not_independent_census'}))\n")
    image = tmp_path / "mock-cold-cli"
    image.write_text("#!/bin/sh\nexec " + shlex.join([sys.executable, str(script)]) + ' "$@"\n')
    image.chmod(0o700)
    return runtime, home, repo, image


@linux
def test_mock_cli_projection_matches_real_adapter_and_preserves_claims(tmp_path, native_census_available):
    from codex_watchdog.notifications import EnvironmentNotifier, NotificationConfig
    from codex_watchdog.notification_cutover import notifier_cutover_projection
    runtime, home, repo, image = setup_mock(tmp_path)
    directory = runtime / "notifications"
    directory.mkdir()
    keys = [helper.digest(helper.canonical(dict(workspace_id="package-fixture", event_type=kind)))
            for kind in ("linux_owner_attention", "linux_owner_recovered")]
    with closing(sqlite3.connect(directory / "recent-notification-claims.sqlite3")) as db:
        db.execute("CREATE TABLE claims(scope,fingerprint,born,expires)")
        db.execute("INSERT INTO claims VALUES(?,?,?,?)", (keys[0], "a" * 64, 10, 259210))
        db.commit()
    protected = home / "opaque-fixture.bin"
    protected.write_bytes(b"synthetic test bytes")
    tracker = helper.FixtureSenders(tmp_path, [image])
    evidence = tmp_path / "evidence"
    result = tracker.prepare(image, runtime, home, "package-fixture", SID,
        dict(os.environ), tmp_path, evidence, [protected])
    request = json.loads((evidence / "projection.json").read_bytes())
    expected = notifier_cutover_projection(EnvironmentNotifier(runtime, NotificationConfig()),
        workspaces=[SimpleNamespace(workspace_id="package-fixture", session_id=SID)],
        observer_workspace_ids=[],event_types=("linux_owner_attention", "linux_owner_recovered"),
        current_contexts=[],current_http_pins=[])
    assert request == expected
    proof = json.loads((evidence / "quiescence.json").read_bytes())
    native = json.loads((evidence / "native-before.json").read_bytes())
    assert proof["projection_sha256"] == helper.digest(helper.canonical(request))
    assert proof["native_evidence_sha256"] == helper.digest(helper.canonical(native))
    assert native["live"] == [] and result["claims_preserved"] and result["protected_bytes_unchanged"]
    assert helper.claims(runtime) == [[keys[0], "a" * 64, 10, 259210]]
    with pytest.raises(AssertionError, match="one explicit"):
        tracker.prepare(image, runtime, home, "package-fixture", SID, {}, tmp_path, tmp_path / "again")


@linux
def test_unprojected_claim_refuses_without_launch_and_seals_gate(tmp_path, native_census_available):
    runtime, home, repo, image = setup_mock(tmp_path)
    (runtime / "notifications").mkdir()
    with closing(sqlite3.connect(runtime / "notifications/recent-notification-claims.sqlite3")) as db:
        db.execute("CREATE TABLE claims(scope,fingerprint,born,expires)")
        db.execute("INSERT INTO claims VALUES('unknown','old',1,2)")
        db.commit()
    tracker = helper.FixtureSenders(tmp_path, [image])
    with pytest.raises(AssertionError, match="unprojected"):
        tracker.prepare(image, runtime, home, "package-fixture", SID, {}, tmp_path, tmp_path / "evidence")
    assert tracker.phase == "failed" and helper.claims(runtime) == [["unknown", "old", 1, 2]]
    with pytest.raises(AssertionError, match="launch gate"):
        tracker.spawn([str(image)])
