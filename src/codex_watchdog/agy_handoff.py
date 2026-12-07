"""Explicit local handoff; ingress stays live, native FIFO claims are paused.

Every transition shares the worker's admission lock. Historical uncertainty is
never retried or retired to obtain a handoff. No process is stopped or killed.
"""
import json
import os
from pathlib import Path
import subprocess
import time
import uuid

from .agent_dispatch import AgentUnavailable
from .agy_catalog import exact_uuid, vendor_session, worker_owner
from .agy_native import POLICY, MODEL, process_identity
from .agy_presence import busy
from .antigravity_hook import read_json
from .storage import FileLock, InstructionStore


def state(backend):
    path = backend.directory/'handoff.json'
    if not path.exists():
        return None
    value = read_json(path, 16384)
    if (value.get('schema_version') != 1 or value.get('target') != backend.target.to_dict()
            or value.get('owner') != backend.binding['owner']
            or value.get('phase') not in ('requested', 'ready', 'interactive_starting',
                                          'interactive', 'interactive_exited', 'enrolled_interactive', 'returned')):
        raise AgentUnavailable('headless_handoff_identity_invalid')
    exact_uuid(value.get('request_id'));exact_uuid(value.get('worker_epoch'))
    return value


def paused(backend):
    value = state(backend)
    return value is not None and value['phase'] != 'returned'


def _same_process(expected):
    """Retain ambiguous process metadata; POSIX ESRCH alone proves absence."""
    pid = expected['pid']
    try:
        return process_identity(pid) == expected
    except (AgentUnavailable, OSError, ValueError) as error:
        if isinstance(error, AgentUnavailable) and str(error) == 'headless_process_unavailable':
            return False
        # Darwin's birth reader reports absent and inaccessible metadata through
        # the same exception. Do not equate that exception with an exited owner.
        if os.name != 'nt' and type(pid) is int and 0 < pid < 2**31:
            try:
                os.kill(pid, 0)  # Existence probe only; sends no signal.
            except ProcessLookupError:
                return False
            except OSError:
                pass
        raise


def request(backend, *, worker_epoch, request_id):
    exact_uuid(worker_epoch);exact_uuid(request_id)
    backend._check_paths()
    with FileLock(backend.directory/'admission.lock'):
        owner = worker_owner(backend)
        if owner['worker_epoch'] != worker_epoch:
            raise AgentUnavailable('headless_handoff_worker_epoch_changed')
        previous = state(backend)
        if previous and previous['phase'] != 'returned':
            if previous['request_id'] == request_id and previous['worker_epoch'] == worker_epoch:
                return previous
            raise AgentUnavailable('headless_handoff_already_pending')
        value = dict(schema_version=1, target=backend.target.to_dict(), owner=backend.binding['owner'],
            request_id=request_id, worker_epoch=worker_epoch, worker_process=owner['process'],
            phase='requested', requested_at=time.time())
        InstructionStore._atomic_json(backend.directory/'handoff.json', value)
        return value


def advance(backend):
    """Only the actual running lifetime holder can certify native drain."""
    current = state(backend)
    if current is None or current['phase'] != 'requested':
        return current
    with FileLock(backend.directory/'admission.lock'):
        value = state(backend)
        if value is None or value['phase'] != 'requested':
            return value
        if (not backend._owns_lifetime(backend.worker)
                or value['worker_epoch'] != backend.worker['worker_epoch']):
            raise AgentUnavailable('headless_handoff_drain_owner_changed')
        if backend.busy or backend._current_child_busy() or busy(backend.target.thread_id):
            return value
        vendor = vendor_session(backend.target.thread_id, Path(backend.binding['inline_cwd']))
        if not vendor['idle']:
            return value
        updated = dict(value, phase='ready', ready_at=time.time(), vendor_cursor=vendor)
        InstructionStore._atomic_json(backend.directory/'handoff.json', updated)
        return updated


def give_back(backend, *, worker_epoch, request_id):
    exact_uuid(worker_epoch);exact_uuid(request_id)
    backend._check_paths()
    with FileLock(backend.directory/'admission.lock'):
        owner = worker_owner(backend)
        value = state(backend)
        if (owner['worker_epoch'] != worker_epoch or value is None
                or value['request_id'] != request_id or value['phase'] not in ('ready','interactive_exited','enrolled_interactive')):
            raise AgentUnavailable('headless_handoff_return_identity_changed')
        # A ready handoff survives daemon restart. Explicit return may use the
        # new verified worker only after the old process is positively absent.
        if value['worker_epoch'] != owner['worker_epoch']:
            if _same_process(value['worker_process']):
                raise AgentUnavailable('headless_handoff_previous_worker_still_live')
        if backend._current_child_busy() or busy(backend.target.thread_id):
            raise AgentUnavailable('headless_handoff_interactive_session_still_open')
        vendor = vendor_session(backend.target.thread_id, Path(backend.binding['inline_cwd']))
        previous = value['vendor_cursor']
        if value['phase'] in ('interactive_exited','enrolled_interactive'):
            if value['phase']=='interactive_exited' and type(value.get('interactive_exit_code')) is not int:
                raise AgentUnavailable('headless_handoff_interactive_exit_unverified')
            if _same_process(value['interactive_process']):
                raise AgentUnavailable('headless_handoff_interactive_session_still_open')
        elif (vendor['step_count'],vendor['last_user_step_index']) != (
                previous['step_count'],previous['last_user_step_index']):
            raise AgentUnavailable('headless_handoff_untracked_interactive_turns')
        if (not vendor['idle'] or vendor['step_count'] < previous['step_count']
                or vendor['last_user_step_index'] < previous['last_user_step_index']):
            raise AgentUnavailable('headless_handoff_vendor_cursor_unverified')
        backend.native.preflight()
        updated = dict(value, phase='returned', returned_at=time.time(), return_worker_epoch=worker_epoch,
                       returned_vendor_cursor=vendor)
        InstructionStore._atomic_json(backend.directory/'handoff.json', updated)
        return updated


def interactive_argv(backend):
    return [backend.binding['executable'], '--conversation', backend.target.thread_id,
        '--model', MODEL, '--settings', json.dumps(backend.native.session_policy(),separators=(',', ':')),
        *backend.native.extra_cli_args()]


def attach(backend, *, worker_epoch, request_id):
    """User-invoked terminal wrapper. Record this exact CLI child and await exit.

    No initial prompt is sent. Exceptions leave dispatch paused; this command
    never signals or kills the interactive CLI or retries an unknown launch.
    """
    if not interactive_supported(backend):
        raise AgentUnavailable('headless_handoff_interactive_platform_not_accepted')
    exact_uuid(worker_epoch);exact_uuid(request_id);backend._check_paths()
    with FileLock(backend.directory/'admission.lock'):
        owner=worker_owner(backend);value=state(backend)
        if (value is None or value['phase']!='ready' or value['request_id']!=request_id
                or value['worker_epoch']!=worker_epoch or owner['worker_epoch']!=worker_epoch):
            raise AgentUnavailable('headless_handoff_attach_identity_changed')
        if backend._current_child_busy() or busy(backend.target.thread_id):
            raise AgentUnavailable('headless_handoff_interactive_session_still_open')
        vendor=vendor_session(backend.target.thread_id,Path(backend.binding['inline_cwd']))
        if not vendor['idle']:
            raise AgentUnavailable('headless_handoff_vendor_cursor_unverified')
        backend.native.preflight()
        # This durable phase claims the one launch before Popen. Restart never
        # reissues interactive_starting or assumes an absent projection is idle.
        value=dict(value,phase='interactive_starting',interactive_claimed_at=time.time())
        InstructionStore._atomic_json(backend.directory/'handoff.json',value)
        from .agy_native import child_environment
        child=subprocess.Popen(interactive_argv(backend),shell=False,cwd=backend.binding['inline_cwd'],
            env=child_environment())
        value=dict(value,phase='interactive',interactive_process=process_identity(child.pid))
        InstructionStore._atomic_json(backend.directory/'handoff.json',value)
    code=child.wait()
    with FileLock(backend.directory/'admission.lock'):
        if state(backend)!=value:
            raise AgentUnavailable('headless_handoff_changed_during_interactive_session')
        value=dict(value,phase='interactive_exited',interactive_exit_code=code,interactive_exited_at=time.time())
        InstructionStore._atomic_json(backend.directory/'handoff.json',value)
    return value


def interactive_supported(backend):
    return os.name == 'nt' and backend.binding.get('cli_version') == '1.5.22'


def attach_command(backend, status):
    """Only offer a command after positive ready/owner/vendor/presence checks."""
    value = state(backend)
    if (not interactive_supported(backend) or value is None
            or value['phase'] != 'ready' or status.get('worker_state') != 'running'
            or value['worker_epoch'] != status.get('worker_epoch')
            or status.get('native_presence') != 'idle' or not status.get('vendor', {}).get('idle')):
        return None
    # PowerShell 5.1 supports this spelling inside VS Code's ordinary terminal.
    # Retain the default text-only policy even during an interactive handoff.
    quote = lambda text: "'" + text.replace("'", "''") + "'"
    return ('Set-Location -LiteralPath ' + quote(backend.binding['inline_cwd']) + '; & '
        + ' '.join(quote(part) for part in interactive_argv(backend)))
