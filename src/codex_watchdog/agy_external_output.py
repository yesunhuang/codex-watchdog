"""Opt-in Windows headless CLI launch and verified completion delivery.

Reuses AgyNative.run/parse_capture, redacted_output, NotificationEvent
('agy_headless_result'), EnvironmentNotifier/NotificationConfig/prepare_launch,
provider_context, FileLock/write_new, and PassiveObserver indexed discovery.

Supported scope: owned Windows headless stream-json launches in an explicitly
consented private canonical workspace (outbound-only delivery; no inbound reply
tickets, no arbitrary already-open TUI/GUI capture, no Mac held-TUI support).
"""
from dataclasses import replace
import json
import os
from pathlib import Path
import sys
import time
import uuid

from .agent_dispatch import AgentUnavailable
from .agent_runtime import MARKER
from .agy_catalog import directory_identity, exact_uuid, reason as catalog_reason, vendor_session
from .agy_headless import owner_identity, redacted_output, write_new
from .agy_local_route import provider_context
from .agy_native import (
    AgyNative,
    customization_snapshot,
    exact_attempt_model,
    executable_hash,
    sha,
    user_message,
)
from .agy_observation import PassiveObserver, enable as enable_observer
from .agy_queue import encoded
from .agy_developer_policy import context_snapshot as workspace_context_snapshot
from .agy_session_selection import validate_selection
from .antigravity_hook import read_json, safe_path
from .antigravity_windows import private_path
from .notifications import EnvironmentNotifier, NotificationConfig, NotificationEvent
from .storage import FileLock, InstructionStore

KIND = 'agy-external-output'
SUPPORTED_DENY_CLASSES = (
    'read_file',
    'write_file',
    'read_url',
    'execute_url',
    'command',
    'mcp',
)
EXTERNAL_TEXT_ONLY_POLICY = {
    'agentMode': '',
    'toolPermission': 'strict',
    'allowNonWorkspaceAccess': False,
    'useG1Credits': False,
    'modelProvider': '',
    'disableSlashCommands': True,
    'statusLine': False,
    'title': False,
    'permissions': {
        'deny': [name + '(*)' for name in SUPPORTED_DENY_CLASSES],
        'allow': [],
        'ask': [],
    },
}
POLICY_SHA256 = sha(encoded(EXTERNAL_TEXT_ONLY_POLICY).encode())
SUPPORTED_SCOPE = dict(
    platform='win32',
    mode='owned-windows-headless-stream-json',
    outbound_only=True,
    inbound_reply_tickets=False,
    arbitrary_open_tui_capture=False,
    gui_attach=False,
    mac_held_tui_supported=False,
)
MAX_DISCOVERY_PAGES = 8
DISCOVERY_PAGE_LIMIT = 64


def reason(error):
    """Retain bounded product refusal codes without exposing arbitrary errors."""
    value = str(error)
    if (isinstance(error, AgentUnavailable) and len(value) <= 96
            and value.startswith('external_output_') and value.isascii()
            and all(c.isalnum() or c == '_' for c in value)):
        return value
    return catalog_reason(error)


class ExternalConsentedNative(AgyNative):
    """Reviewed AgyNative subclass for explicitly consented nonempty workspaces.

    Verifies exact canonical private workspace identity without reading
    workspace files or granting any tools. Passes concrete user-selected model
    and effort with strict 6-class session-only deny policy (no credit overage).
    """

    def __init__(
        self,
        executable,
        executable_sha256,
        configuration_sha256,
        cwd,
        *,
        expected_workspace_identity,
        expected_context_sha256,
        effort,
        timeout=120,
        configuration_version=3,
        vendor_database=None,
    ):
        super().__init__(
            executable,
            executable_sha256,
            configuration_sha256,
            cwd,
            timeout=timeout,
            configuration_version=configuration_version,
        )
        self.expected_workspace_identity = dict(expected_workspace_identity)
        self.expected_context_sha256 = expected_context_sha256
        self.effort = effort
        self.vendor_database = vendor_database

    def context_preflight(self):
        checked = safe_path(self.cwd)
        if not checked.is_dir() or not private_path(checked):
            raise AgentUnavailable('external_output_workspace_untrusted')
        if directory_identity(checked) != self.expected_workspace_identity:
            raise AgentUnavailable('external_output_workspace_identity_changed')
        if workspace_context_snapshot(checked) != self.expected_context_sha256:
            raise AgentUnavailable('external_output_workspace_context_changed')

    def session_policy(self):
        return EXTERNAL_TEXT_ONLY_POLICY

    def extra_cli_args(self):
        return ['--effort', self.effort]

    def check_session(self, session):
        return vendor_session(session, self.cwd, database=self.vendor_database)


def _validate_digest(value, err):
    if (
        not isinstance(value, str)
        or len(value) != 64
        or any(ch not in '0123456789abcdef' for ch in value)
    ):
        raise AgentUnavailable(err)
    return value


def _validate_reference(reference):
    if (
        not isinstance(reference, str)
        or not reference.strip()
        or not 0 < len(reference) <= 1024
        or any(ord(ch) < 32 or ord(ch) == 127 for ch in reference)
    ):
        raise AgentUnavailable('external_output_reference_required')
    return reference


def load_consent(runtime, *, enabled=True):
    runtime = safe_path(runtime)
    control = runtime / KIND
    value = read_json(control / 'consent.json', 32768)
    if (
        value.get('schema_version') != 1
        or value.get('agent_kind') != KIND
        or value.get('owner') != owner_identity()
        or value.get('runtime') != str(runtime)
        or value.get('policy_sha256') != POLICY_SHA256
        or value.get('configuration_snapshot_version') not in (1, 2, 3)
    ):
        raise AgentUnavailable('external_output_consent_identity_changed')
    exact_uuid(value.get('generation'))
    ws = value.get('workspace')
    if not isinstance(ws, dict) or not isinstance(ws.get('path'), str):
        raise AgentUnavailable('external_output_consent_identity_changed')
    if ws != directory_identity(Path(ws['path'])):
        raise AgentUnavailable('external_output_workspace_identity_changed')
    expected_context = _validate_digest(value.get('workspace_context_sha256'), 'external_output_workspace_context_pin_invalid')
    if workspace_context_snapshot(Path(ws['path'])) != expected_context:
        raise AgentUnavailable('external_output_workspace_context_changed')
    _validate_digest(value.get('executable_sha256'), 'external_output_executable_pin_invalid')
    _validate_digest(value.get('configuration_sha256'), 'external_output_config_pin_invalid')
    allowed = value.get('allowed_conversations')
    if not isinstance(allowed, list) or len(allowed) > 128 or any(exact_uuid(cid) != cid for cid in allowed):
        raise AgentUnavailable('external_output_consent_conversations_invalid')
    provider = value.get('provider')
    if not isinstance(provider, dict) or not isinstance(provider.get('channel'), str):
        raise AgentUnavailable('external_output_provider_consent_invalid')
    state = read_json(control / 'enabled.json', 4096)
    if (
        state.get('schema_version') != 1
        or type(state.get('enabled')) is not bool
        or (enabled and state['enabled'] is not True)
        or state.get('consent_sha256') != sha((control / 'consent.json').read_bytes())
    ):
        raise AgentUnavailable('external_output_disabled_or_consent_changed')
    return value


def enable_workspace(
    runtime,
    workspace,
    *,
    channel,
    executable,
    expected_sha256,
    configuration_sha256,
    authorization_reference,
    snapshot_version=3,
    allowed_conversations=(),
    vendor_database=None,
    provider_api=None,
    platform_name=None,
):
    """Explicit per-workspace opt-in pinning root, CLI, config, and Slack channel.

    Reuses saved current-user Slack credentials IN PLACE via provider_context
    (no tokens are written into consent.json) and initializes PassiveObserver
    with a finite vendor watermark for future no-UUID auto-discovery.
    """
    active_platform = sys.platform if platform_name is None else platform_name
    if active_platform != 'win32':
        raise AgentUnavailable('external_output_platform_unsupported')
    runtime = safe_path(runtime)
    workspace = safe_path(workspace)
    executable = safe_path(executable)
    _validate_digest(expected_sha256, 'external_output_executable_pin_invalid')
    _validate_digest(configuration_sha256, 'external_output_config_pin_invalid')
    _validate_reference(authorization_reference)
    if type(snapshot_version) is not int or snapshot_version not in (1, 2, 3):
        raise AgentUnavailable('headless_configuration_snapshot_version_unsupported')
    if (
        not runtime.is_dir()
        or not private_path(runtime)
        or not private_path(runtime.parent)
        or not workspace.is_dir()
        or not private_path(workspace)
        or runtime == workspace
        or workspace in runtime.parents
        or (runtime / MARKER).exists()
        or (runtime / 'agy-headless').exists()
    ):
        raise AgentUnavailable('external_output_dedicated_private_runtime_required')
    if executable_hash(executable) != expected_sha256:
        raise AgentUnavailable('external_output_executable_mismatch')
    if customization_snapshot(version=snapshot_version) != configuration_sha256:
        raise AgentUnavailable('external_output_configuration_mismatch')

    ws_identity = directory_identity(workspace)
    context_sha256 = workspace_context_snapshot(workspace)
    consented_cids = sorted({exact_uuid(cid) for cid in (allowed_conversations or ())})
    for cid in consented_cids:
        vendor_session(cid, workspace, database=vendor_database)

    provider = provider_context(runtime, channel, api=provider_api, require_private=True)
    control = runtime / KIND
    if (control / 'consent.json').exists():
        existing = load_consent(runtime, enabled=False)
        if (
            existing['workspace'] != ws_identity
            or existing['workspace_context_sha256'] != context_sha256
            or existing['executable'] != str(executable)
            or existing['executable_sha256'] != expected_sha256
            or existing['configuration_sha256'] != configuration_sha256
            or existing['configuration_snapshot_version'] != snapshot_version
            or existing['provider'] != provider
            or existing['allowed_conversations'] != consented_cids
            or existing['instruction_reference'] != authorization_reference
        ):
            raise AgentUnavailable('external_output_existing_consent_preserved')
        with FileLock(control / 'external.lock'):
            load_consent(runtime, enabled=False)
            InstructionStore._atomic_json(
                control / 'enabled.json',
                dict(
                    schema_version=1,
                    enabled=True,
                    consent_sha256=sha((control / 'consent.json').read_bytes()),
                ),
            )
        enable_observer(runtime, workspace, authorization_reference, database_path=vendor_database)
        return dict(
            status='external_output_consent_reused',
            generation=existing['generation'],
            channel=provider['channel'],
            allowed_conversations=consented_cids,
            supported_scope=SUPPORTED_SCOPE,
        )

    control.mkdir(mode=0o700, exist_ok=True)
    if not private_path(control) or next(control.iterdir(), None) is not None:
        raise AgentUnavailable('external_output_new_private_control_required')
    observer_receipt = enable_observer(
        runtime, workspace, authorization_reference, database_path=vendor_database
    )
    generation = str(uuid.uuid4())
    consent_doc = dict(
        schema_version=1,
        agent_kind=KIND,
        generation=generation,
        owner=owner_identity(),
        runtime=str(runtime),
        workspace=ws_identity,
        workspace_context_sha256=context_sha256,
        executable=str(executable),
        executable_sha256=expected_sha256,
        configuration_sha256=configuration_sha256,
        configuration_snapshot_version=snapshot_version,
        policy_sha256=POLICY_SHA256,
        provider=provider,
        allowed_conversations=consented_cids,
        instruction_reference=authorization_reference,
        observer_generation=observer_receipt['generation'],
        supported_scope=SUPPORTED_SCOPE,
        created_at=time.time(),
    )
    write_new(control / 'consent.json', consent_doc)
    write_new(
        control / 'enabled.json',
        dict(
            schema_version=1,
            enabled=True,
            consent_sha256=sha((control / 'consent.json').read_bytes()),
        ),
    )
    return dict(
        status='external_output_enabled',
        generation=generation,
        channel=provider['channel'],
        allowed_conversations=consented_cids,
        observer_generation=observer_receipt['generation'],
        supported_scope=SUPPORTED_SCOPE,
    )


def disable_workspace(runtime):
    value = load_consent(runtime, enabled=False)
    control = safe_path(runtime) / KIND
    with FileLock(control / 'external.lock'):
        load_consent(runtime, enabled=False)
        InstructionStore._atomic_json(
            control / 'enabled.json',
            dict(
                schema_version=1,
                enabled=False,
                consent_sha256=sha((control / 'consent.json').read_bytes()),
                generation=value['generation'],
            ),
        )
    return dict(status='external_output_disabled', history_preserved=True)


def _discover_new_session(runtime, consent, conversation_id, *, vendor_database=None):
    """Join a newly launched ordinary session via bounded indexed PassiveObserver.tick.

    Never calls observer.include and never selects 'latest'. Scans at most
    MAX_DISCOVERY_PAGES indexed watermark pages.
    """
    observer = PassiveObserver(runtime, vendor_database=vendor_database)
    pages_checked = 0
    for _ in range(MAX_DISCOVERY_PAGES):
        pages_checked += 1
        tick = observer.tick(limit=DISCOVERY_PAGE_LIMIT)
        outcomes = tick.get('outcomes', [])
        for sample in outcomes:
            if not isinstance(sample, dict) or sample.get('status') not in ('observed', 'refreshed'):
                continue
            ident = sample.get('identity')
            if (
                isinstance(ident, dict)
                and ident.get('conversation_id') == conversation_id
                and ident.get('workspace') == consent['workspace']
            ):
                return dict(
                    discovered_automatically=True,
                    counted_as_new_session_auto_discovery=True,
                    manual_include_used=False,
                    session_mode='new_session_auto_discover',
                    conversation_id=conversation_id,
                    workspace_identity=consent['workspace']['identity'],
                    pages_checked=pages_checked,
                )
        observed_count = sum(
            1 for item in outcomes if isinstance(item, dict) and item.get('status') in ('observed', 'metadata_unavailable')
        )
        if observed_count < DISCOVERY_PAGE_LIMIT:
            break
    return dict(
        discovered_automatically=False,
        counted_as_new_session_auto_discovery=False,
        manual_include_used=False,
        session_mode='new_session_auto_discover',
        conversation_id=conversation_id,
        workspace_identity=consent['workspace']['identity'],
        pages_checked=pages_checked,
        reason='external_output_auto_discovery_unverified',
    )


def _build_notifier(runtime, consent):
    from .messaging_setup import prepare_launch

    env = prepare_launch(runtime, allow_auto=False, output=lambda text: None)
    base = NotificationConfig.from_environment(env)
    if not base.slack_post_configured:
        raise AgentUnavailable('external_output_slack_config_unavailable')
    config = replace(
        base,
        slack_channel_id=consent['provider']['channel'],
        interactive_transport='slack',
    )
    return EnvironmentNotifier(runtime, config)


def run_and_notify(
    runtime,
    *,
    request_id,
    prompt,
    model,
    effort,
    conversation=None,
    timeout=120,
    vendor_database=None,
    provider_api=None,
    notifier=None,
    native_factory=None,
    platform_name=None,
    clock=time.time,
):
    """Run one owned official headless CLI turn and forward verified output via Notifier.

    - Exclusive durable request claim is persisted BEFORE native launch.
    - Repeating the same request_id (including after restart) suppresses before
      any native CLI execution or provider call.
    - Failed, uncertain, diagnostic, or mismatched native outputs stay terminal
      and are never retried or posted to Slack.
    - For conversation=None (new ordinary CLI session), automatically joins the
      newly created UUID via bounded indexed PassiveObserver.tick without manual
      include or 'latest' selection.
    """
    active_platform = sys.platform if platform_name is None else platform_name
    if active_platform != 'win32':
        raise AgentUnavailable('external_output_platform_unsupported')
    runtime = safe_path(runtime)
    control = runtime / KIND
    consent = load_consent(runtime, enabled=True)
    req_id = exact_uuid(request_id)
    model, effort = validate_selection(model, effort)
    exact_attempt_model(model)
    if not isinstance(prompt, str) or not 0 < len(prompt.encode('utf8')) <= 32768:
        raise AgentUnavailable('headless_prompt_budget')
    if type(timeout) is not int or not 1 <= timeout <= 300:
        raise AgentUnavailable('headless_deadline_invalid')

    workspace = Path(consent['workspace']['path'])
    target_cid = None
    if conversation is not None:
        target_cid = exact_uuid(conversation)
        if target_cid not in consent['allowed_conversations']:
            raise AgentUnavailable('external_output_conversation_not_consented')

    req_key = sha(req_id.encode())
    claims_dir = control / 'requests'
    claim_path = claims_dir / (req_key + '.claim.json')
    receipt_path = claims_dir / (req_key + '.receipt.json')

    # Fast durable duplicate suppression before any preflight/provider/native call.
    with FileLock(control / 'external.lock'):
        if claim_path.exists():
            existing = read_json(receipt_path, 32768) if receipt_path.exists() else None
            return dict(
                status='duplicate_request_suppressed',
                request_id=req_id,
                duplicate=True,
                native_attempted=False,
                notification_attempted=False,
                automatic_retry=False,
                existing_receipt=existing,
            )

    # Verify live provider identity, competing writer, existing session, and native pins BEFORE claim.
    current_provider = provider_context(runtime, consent['provider']['channel'], api=provider_api, require_private=True)
    if current_provider != consent['provider']:
        raise AgentUnavailable('external_output_provider_context_changed')
    if target_cid is not None:
        from .agy_presence import busy

        if busy(target_cid):
            raise AgentUnavailable('headless_native_conversation_already_open')
        vendor_session(target_cid, workspace, database=vendor_database)

    factory = native_factory or ExternalConsentedNative
    native = factory(
        Path(consent['executable']),
        consent['executable_sha256'],
        consent['configuration_sha256'],
        workspace,
        expected_workspace_identity=consent['workspace'],
        expected_context_sha256=consent['workspace_context_sha256'],
        effort=effort,
        timeout=timeout,
        configuration_version=consent['configuration_snapshot_version'],
        vendor_database=vendor_database,
    )
    native.preflight()

    # Persist exclusive terminal request claim BEFORE any native execution.
    stdin_sha256 = sha(user_message(prompt))
    with FileLock(control / 'external.lock'):
        claims_dir.mkdir(mode=0o700, exist_ok=True)
        safe_path(claims_dir)
        if not private_path(claims_dir):
            raise AgentUnavailable('external_output_claims_dir_untrusted')
        if claim_path.exists():
            existing = read_json(receipt_path, 32768) if receipt_path.exists() else None
            return dict(
                status='duplicate_request_suppressed',
                request_id=req_id,
                duplicate=True,
                native_attempted=False,
                notification_attempted=False,
                automatic_retry=False,
                existing_receipt=existing,
            )
        claim = dict(
            schema_version=1,
            request_id=req_id,
            generation=consent['generation'],
            owner=consent['owner'],
            workspace=consent['workspace'],
            conversation_id=target_cid,
            launch_mode='existing_consented' if target_cid is not None else 'new_session_auto_discover',
            model=model,
            effort=effort,
            executable_sha256=consent['executable_sha256'],
            configuration_sha256=consent['configuration_sha256'],
            policy_sha256=POLICY_SHA256,
            provider_channel=consent['provider']['channel'],
            prompt_sha256=sha(prompt.encode('utf8')),
            native_stdin_sha256=stdin_sha256,
            claimed_at=float(clock()),
        )
        write_new(claim_path, claim)

    def before_feed(child):
        native.preflight()
        write_new(claims_dir / (req_key + '.process.json'), child)

    try:
        native_result = native.run(
            prompt,
            session=target_cid,
            before_feed=before_feed,
            expected_model=model,
        )
    except Exception as error:
        native_result = dict(outcome='uncertain', reason=reason(error), automatic_retry=False)

    completed_at = float(clock())
    verified_cid = None
    verified_ok = False
    if (
        isinstance(native_result, dict)
        and native_result.get('outcome') == 'completed'
        and native_result.get('model') == model
        and native_result.get('permission_mode') == 'strict'
        and isinstance(native_result.get('response'), str)
        and native_result['response'].strip()
        and isinstance(native_result.get('response_sha256'), str)
    ):
        try:
            verified_cid = exact_uuid(native_result.get('conversation_id'))
            if target_cid is None or verified_cid == target_cid:
                verified_ok = True
        except Exception:
            verified_ok = False

    if not verified_ok:
        receipt = dict(
            status='native_unverified_not_notified',
            request_id=req_id,
            conversation_id=target_cid,
            model=model,
            effort=effort,
            outcome=native_result.get('outcome', 'uncertain') if isinstance(native_result, dict) else 'uncertain',
            reason=native_result.get('reason', 'native_result_unverified') if isinstance(native_result, dict) else 'native_result_unverified',
            native_attempted=True,
            notification_attempted=False,
            automatic_retry=False,
            completed_at=completed_at,
            supported_scope=SUPPORTED_SCOPE,
        )
        write_new(receipt_path, receipt)
        return receipt

    if target_cid is None:
        auto_discovery = _discover_new_session(
            runtime, consent, verified_cid, vendor_database=vendor_database
        )
        if not auto_discovery['discovered_automatically']:
            receipt = dict(
                status='auto_discovery_unverified_not_notified',
                request_id=req_id,
                conversation_id=verified_cid,
                model=model,
                effort=effort,
                response_sha256=native_result['response_sha256'],
                auto_discovery=auto_discovery,
                native_attempted=True,
                notification_attempted=False,
                automatic_retry=False,
                completed_at=completed_at,
                supported_scope=SUPPORTED_SCOPE,
            )
            write_new(receipt_path, receipt)
            return receipt
    else:
        auto_discovery = dict(
            discovered_automatically=False,
            counted_as_new_session_auto_discovery=False,
            manual_include_used=False,
            session_mode='existing_consented',
            conversation_id=verified_cid,
        )

    # A long model turn must not silently adopt changed workspace instructions
    # or a different current provider account before the one output attempt.
    load_consent(runtime)
    if provider_context(runtime, consent['provider']['channel'], api=provider_api, require_private=True) != consent['provider']:
        raise AgentUnavailable('external_output_provider_context_changed')
    # Exclusive pre-notify claim, then reuse existing redacted_output + NotificationEvent + EnvironmentNotifier.
    notify_claim_path = claims_dir / (req_key + '.notify.claim.json')
    write_new(
        notify_claim_path,
        dict(
            request_id=req_id,
            conversation_id=verified_cid,
            model=model,
            effort=effort,
            response_sha256=native_result['response_sha256'],
            channel=consent['provider']['channel'],
            claimed_at=completed_at,
        ),
    )

    redact_binding = dict(
        workspace=consent['workspace']['path'],
        inline_cwd=consent['workspace']['path'],
        runtime=str(runtime),
    )
    redacted_body = redacted_output(native_result['response'], redact_binding)
    workspace_id = KIND + ':' + sha((consent['workspace']['identity'] + '\0' + verified_cid).encode())[:24]
    from .agy_presentation import GeminiPresentation
    event = NotificationEvent(
        workspace_id=workspace_id,
        event_type='agy_headless_result',
        transition_fingerprint=sha((req_id + '\0' + verified_cid + '\0' + native_result['response_sha256']).encode()),
        subject=f'[WatchDog] Antigravity CLI ({model}) completed',
        message=redacted_body,
        relay_target=None,
        source_thread_id=verified_cid,
        source_born=completed_at,
        presentation=GeminiPresentation(
            agent_kind=KIND,
            conversation_id=verified_cid,
            model=model,
            effort=effort,
        ),
    )
    active_notifier = notifier if notifier is not None else _build_notifier(runtime, consent)
    try:
        notified = active_notifier.notify(event).to_dict()
    except Exception as error:
        notified = dict(status='uncertain', reason=reason(error), automatic_retry=False)
    write_new(claims_dir / (req_key + '.notify.receipt.json'), notified)

    final_receipt = dict(
        status='completed_and_notified' if notified.get('status') == 'sent' else 'completed_notification_unconfirmed',
        request_id=req_id,
        conversation_id=verified_cid,
        model=model,
        effort=effort,
        channel=consent['provider']['channel'],
        response_sha256=native_result['response_sha256'],
        auto_discovery=auto_discovery,
        notification=notified,
        native_attempted=True,
        notification_attempted=True,
        outbound_only=True,
        inbound_reply_tickets=False,
        automatic_retry=False,
        completed_at=completed_at,
        supported_scope=SUPPORTED_SCOPE,
    )
    write_new(receipt_path, final_receipt)
    return final_receipt


def run_cli(args):
    try:
        if args.command == 'agy-output-enable':
            result = enable_workspace(
                args.runtime,
                args.workspace,
                channel=args.channel,
                executable=args.executable,
                expected_sha256=args.sha256,
                configuration_sha256=args.configuration_sha256,
                authorization_reference=args.authorization_reference,
                snapshot_version=args.snapshot_version,
                allowed_conversations=args.conversation or (),
                vendor_database=args.vendor_db,
            )
        elif args.command == 'agy-output-status':
            result = dict(
                status='external_output_consent',
                consent=load_consent(args.runtime),
                supported_scope=SUPPORTED_SCOPE,
            )
        elif args.command == 'agy-output-disable':
            result = disable_workspace(args.runtime)
        elif args.command == 'agy-output-run':
            prompt = args.message if args.message is not None else Path(args.prompt_file).read_text(encoding='utf-8')
            result = run_and_notify(
                args.runtime,
                request_id=args.request_id,
                prompt=prompt,
                model=args.model,
                effort=args.effort,
                conversation=args.conversation,
                timeout=args.timeout,
                vendor_database=args.vendor_db,
            )
        else:
            raise AgentUnavailable('external_output_unknown_command')
        print(encoded(result))
        return 0 if result.get('status') not in (
            'native_unverified_not_notified',
            'auto_discovery_unverified_not_notified',
            'completed_notification_unconfirmed',
        ) else 1
    except Exception as error:
        print(encoded(dict(status='refused', reason=reason(error), automatic_retry=False)))
        return 1
