"""Explicit terminal-result selection for the existing canonical publisher.

No native invocation, queue mutation, history scan or second sender.
"""
import json
from pathlib import Path

from .agent_dispatch import AgentUnavailable
from .agy_native import sha
from .antigravity_windows import private_path


def _read_capture(path):
    from .antigravity_hook import safe_path, decode
    from .antigravity_cursor import TranscriptFile
    path=safe_path(path)
    if not private_path(path) or not private_path(path.parent):
        raise AgentUnavailable('headless_capture_owner_unverified')
    # The shared stable reader caps each read at 300k, not the whole capture.
    # Diagnostic JSON can encode the qualified 1-MiB native stream with escapes.
    with TranscriptFile(path,max_read=300000) as file:
        if not 0<file.size<=8388608:
            raise AgentUnavailable('headless_capture_budget')
        raw=b''.join(file.read(offset,min(300000,file.size-offset))
                     for offset in range(0,file.size,300000))
        file.stable()
    return decode(raw,8388608)


def notify_terminal_failure(backend, seq, notifier):
    from .agy_catalog import worker_owner, reason
    from .agy_local_route import provider_context
    from .antigravity_hook import read_json, safe_path
    from .antigravity_windows import private_path
    from .session_routes import SessionRoutes
    from .slack_poll import SlackPollingThreadStore

    if type(seq) is not int or seq < 1:
        raise ValueError('headless_failure_sequence_invalid')
    # One indexed lookup of the explicitly selected immutable terminal attempt.
    with backend.queue.transaction() as db:
        row = db.execute('SELECT input_id,payload_sha256,oid,state,CASE WHEN length(receipt)<=2097152 THEN receipt END FROM work WHERE seq=?', (seq,)).fetchone()
    if row is None or row[3] != 'uncertain' or row[4] is None:
        raise AgentUnavailable('headless_failure_terminal_attempt_required')
    result = json.loads(row[4])
    if (result.get('outcome') != 'uncertain' or result.get('target') != backend.target.to_dict()
            or result.get('input_id') != row[0] or result.get('payload_sha256') != row[1]):
        raise AgentUnavailable('headless_failure_receipt_identity_changed')
    directory = backend.directory / 'notifications'
    directory.mkdir(mode=0o700, exist_ok=True)
    claim = directory / ('failure-' + sha(row[0].encode()) + '.claim.json')
    if claim.exists() or (directory/(sha(row[0].encode())+'.claim.json')).exists():
        return dict(status='duplicate', automatic_retry=False)
    try:
        backend._check_paths()
        owner = worker_owner(backend)  # Current exact worker, not the old attempt's epoch.
        config = getattr(notifier, 'config', None)
        if config is None or getattr(config, 'interactive_transport', None) != 'slack':
            raise AgentUnavailable('headless_failure_provider_configuration_unverified')
        routes = SessionRoutes(SlackPollingThreadStore(backend.runtime), scope=config.slack_channel_id)
        channel = routes.destination(backend.target)
        if channel is None:
            raise AgentUnavailable('headless_failure_authorized_route_required')
        control = backend.binding.get('workspace_auto_acceptance')
        if control is not None:
            # The recipient consent stays sealed independently of current
            # execution-context/artifact qualification.
            path=safe_path(Path(control['control'])/'consent.json')
            if not private_path(path.parent):
                raise AgentUnavailable('headless_workspace_authority_untrusted')
            with path.open('rb') as stream: raw=stream.read(32769)
            if len(raw)>32768 or sha(raw)!=control['consent_sha256']:
                raise AgentUnavailable('headless_failure_recipient_consent_changed')
            value=json.loads(raw)
            if value.get('owner')!=backend.binding['owner']:
                raise AgentUnavailable('headless_failure_recipient_owner_changed')
            expected=value['provider']
        elif backend.binding.get('tool_tier') is not None:
            expected = None
        else:
            raise AgentUnavailable('headless_failure_qualified_authority_required')
        context = provider_context(backend.runtime, channel, require_private=True)
        # Consent seals the provider/principals, while the canonical route may
        # later move through an authorized human bind. Validate that current
        # destination instead of treating the initial consent channel as fixed.
        if expected is not None and context != dict(expected, channel=channel):
            raise AgentUnavailable('headless_slack_workspace_authorized_provider_changed')
        # A concurrent route/owner change must refuse before the durable send claim.
        if worker_owner(backend) != owner or routes.destination(backend.target) != channel:
            raise AgentUnavailable('headless_failure_current_route_changed')
    except Exception as error:
        return dict(status='withheld', reason=reason(error), automatic_retry=False)
    capture=backend.directory/'diagnostic-captures'/(sha(row[0].encode())+'.json')
    if not result.get('delivery_text') and capture.exists():
        try:
            value=_read_capture(capture)
            stdout=value['stdout'].encode('utf8');stderr=value['stderr'].encode('utf8')
            if (sha(stdout)!=result.get('stdout_sha256') or sha(stderr)!=result.get('stderr_sha256')
                    or value.get('native_process')!=result.get('native_process')
                    or value.get('returncode')!=result.get('returncode')):
                raise ValueError('capture_identity_changed')
            from .agy_native import recoverable_output
            result.update(recoverable_output(stdout,stderr,value['returncode'],
                expected_session=backend.target.thread_id,expected_model=backend.binding['model'],
                expected_effort=backend.binding.get('effort'),stdout_limit=backend.native._stdout_limit()))
        except Exception:
            result['verification_warnings']=['capture_unverified','parse_uncertain']
    work=dict(seq=seq,input_id=row[0],payload_sha256=row[1],oid=row[2])
    return backend._publish_output(work,result,notifier)
