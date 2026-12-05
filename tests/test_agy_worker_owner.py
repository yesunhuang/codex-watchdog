"""Actual lifetime-holder association, with native/provider effects stubbed."""
import os
from pathlib import Path
import subprocess
import sys
import uuid

import pytest

from test_agy_headless import backend
from codex_watchdog import agy_headless as module
from codex_watchdog.agy_native import process_identity
from codex_watchdog.agent_dispatch import AgentUnavailable
from codex_watchdog.storage import InstructionStore


def test_unrelated_lifetime_holder_cannot_authorize_an_advertised_live_pid(backend, monkeypatch):
    # C594's real Darwin counterexample, also exercised with Windows byte locks.
    monkeypatch.setattr(module, 'process_identity', process_identity)
    # The guarded driver loads source through sys.path rather than an install.
    # Give the actual child that same source root explicitly; it still takes
    # the real OS lock and inherits the parent's native containment.
    source_root = str(Path(module.__file__).resolve().parents[1])
    code = ('import sys; sys.path.insert(0,' + repr(source_root) + '); from pathlib import Path; '
            'from codex_watchdog.storage import FileLock; '
            'lock=FileLock(Path(sys.argv[1])); lock.__enter__(); '
            'print("held",flush=True); sys.stdin.buffer.read(1); '
            'lock.__exit__(None,None,None)')
    child = subprocess.Popen([sys.executable, '-c', code, str(backend.directory/'worker.lock')],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        **({'creationflags': subprocess.CREATE_NO_WINDOW} if os.name == 'nt' else {}))
    try:
        assert child.stdout.readline().rstrip(b'\r\n') == b'held'
        advertised = process_identity(os.getpid())
        assert advertised != process_identity(child.pid)
        InstructionStore._atomic_json(backend.directory/'owner.json',
            dict(schema_version=1, target=backend.target.to_dict(), owner=module.owner_identity(),
                 process=advertised, worker_epoch=str(uuid.uuid4()), state='running'))
        with pytest.raises(AgentUnavailable):
            with backend.admission_guard(backend.target):
                backend.dispatch_target(backend.target, 'review-only', 'finite input', 'slack_reply')
        assert backend.queue.summary() == {}
    finally:
        child.stdin.close()
        child.wait(timeout=5)
        child.stdout.close()
        child.stderr.close()


def test_matching_native_process_and_owned_lifetime_accept_input(backend, monkeypatch):
    monkeypatch.setattr(module, 'process_identity', process_identity)
    with backend.own_worker():
        with backend.admission_guard(backend.target) as owner:
            assert owner['process'] == process_identity(os.getpid())
            receipt = backend.dispatch_target(backend.target, 'matching', 'finite input', 'slack_reply')
            assert receipt.status == 'enqueued'
        assert backend.queue.summary() == {'queued': 1}


def test_another_instance_cannot_borrow_live_same_process_owner(backend, monkeypatch):
    monkeypatch.setattr(module, 'process_identity', process_identity)
    with backend.own_worker():
        other = module.HeadlessBackend(backend.runtime)
        other.native = backend.native
        with pytest.raises(AgentUnavailable):
            with other.admission_guard(other.target):
                pytest.fail('owner JSON and occupied lifetime lock are not the capability')
        assert backend.queue.summary() == {}
