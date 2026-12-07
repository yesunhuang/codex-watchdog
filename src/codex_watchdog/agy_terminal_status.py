"""One bounded failure status through the existing canonical notifier and route.

No native invocation, queue mutation, history scan or partial-response delivery.
"""
import json
import re
from pathlib import Path

from .agent_dispatch import AgentUnavailable
from .agy_native import sha
from .storage import FileLock


def notify_terminal_failure(backend, seq, notifier):
    from .agy_headless import write_new
    from .agy_catalog import worker_owner, reason
    from .agy_local_route import provider_context
    from .agy_presentation import managed_presentation
    from .notifications import NotificationEvent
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
    if claim.exists():
        return dict(status='duplicate', automatic_retry=False)
    try:
        backend._check_paths()
        backend.native.preflight()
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
            from .agy_workspace_authority import require, consent
            require(backend)
            expected = consent(Path(control['control']))['provider']
        elif backend.binding.get('tool_tier') is not None:
            from .agy_workspace import require_native_acceptance
            require_native_acceptance(backend)
            expected = None
        else:
            raise AgentUnavailable('headless_failure_qualified_authority_required')
        context = provider_context(backend.runtime, channel, require_private=True)
        if expected is not None and context != expected:
            raise AgentUnavailable('headless_slack_workspace_authorized_provider_changed')
        # A concurrent route/owner change must refuse before the durable send claim.
        if worker_owner(backend) != owner or routes.destination(backend.target) != channel:
            raise AgentUnavailable('headless_failure_current_route_changed')
    except Exception as error:
        return dict(status='withheld', reason=reason(error), automatic_retry=False)
    # Never expose arbitrary exception strings, diagnostics or model output.
    code = result.get('reason')
    known = {'native_error_or_diagnostic', 'native_join_stream_unverified',
             'native_timeout', 'native_output_limit', 'native_capture_unverified'}
    code = code if code in known else 'native_result_unverified'
    trigger = row[2][:12] if isinstance(row[2], str) and re.fullmatch(r'[0-9a-f]{40}|[0-9a-f]{64}', row[2]) else 'non-Git input'
    body = (f'Gemini CLI attempt failed / terminal uncertain. Session {backend.target.thread_id[:8]}, '
            f'sequence {seq}, trigger {trigger}; reason: {code}. '
            'No verified completed answer was delivered. This attempt will not be replayed.')
    event = NotificationEvent(backend.target.workspace_id, 'agy_headless_failure',
        sha(('failure\0' + row[0] + '\0' + row[1]).encode()),
        '[WatchDog] Gemini CLI attempt failed / terminal uncertain', body,
        relay_target=backend.target,
        source_thread_id=backend.target.thread_id, source_born=result['completed_at'],
        presentation=managed_presentation(backend.target.thread_id))
    with FileLock(backend.directory / 'failure-notification.lock'):
        if claim.exists():
            return dict(status='duplicate', automatic_retry=False)
        write_new(claim, dict(schema_version=1, seq=seq, input_id=row[0], target=backend.target.to_dict(),
                              worker_epoch=owner['worker_epoch'], automatic_retry=False))
    try:
        receipt = notifier.notify(event).to_dict()
    except Exception as error:
        receipt = dict(status='uncertain', error_type=type(error).__name__, automatic_retry=False)
    write_new(claim.with_name(claim.name.replace('.claim.', '.receipt.')), receipt)
    return receipt
