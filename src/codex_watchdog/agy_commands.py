"""Opt-in headless CLI. No GUI discovery or production monitor modification."""
from dataclasses import replace
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

from .agent_dispatch import AgentDispatcher, AgentUnavailable
from .agy_headless import HeadlessBackend, initialize, tool_policy_label
from .agy_native import AgyNative, customization_snapshot, MODEL, child_environment
from .antigravity_windows import signed_by
from .models import utc_now
from .storage import InstructionStore, StoreBusyError


def services(backend):
    if backend.binding.get('tool_tier') is not None:
        from .agy_workspace import require_native_acceptance
        require_native_acceptance(backend)  # No listener, Hello or ticket for an unaccepted tier.
    elif backend.binding.get('workspace_auto_acceptance') is not None:
        from .agy_workspace_authority import require
        require(backend)
    from .messaging_setup import prepare_launch
    from .notifications import EnvironmentNotifier, NotificationConfig
    from .remote_ssh import RemoteSshAdapter
    from .slack_poll import SlackReplyPoller
    from .slack_relay import SlackReplyRelay
    environment = prepare_launch(backend.runtime, allow_auto=False,
                                 output=lambda text: print(text, file=sys.stderr))
    config = NotificationConfig.from_environment(environment)
    if backend.binding.get('workspace_auto_acceptance') is not None:
        from .agy_workspace_authority import consent
        from .agy_local_route import provider_context
        value=consent(Path(backend.binding['workspace_auto_acceptance']['control']))
        if provider_context(backend.runtime,value['provider']['channel'],
                require_private=value.get('schema_version') in (2,3))!=value['provider']:
            raise AgentUnavailable('headless_slack_workspace_authorized_provider_changed')
    if (not config.slack_relay_configured or config.slack_reply_mode != 'poll'
            or 'slack' not in config.interactive_providers):
        raise AgentUnavailable('headless_requires_existing_slack_poll_configuration')
    # This adapter implements Slack only. Reuse a saved multi-provider profile's
    # Slack portion in memory; do not rewrite it or advertise unsupported tickets.
    config = replace(config, interactive_transport='slack')
    notifier = EnvironmentNotifier(backend.runtime, config)
    relay = SlackReplyRelay.from_notification_config(backend.runtime, config,
        queue_dispatcher=AgentDispatcher(None, backend), remote_ssh_adapter=RemoteSshAdapter())
    relay.thread_store = notifier.slack_thread_store
    return notifier, relay, SlackReplyPoller(relay)


def lifecycle(backend, notifier):
    from .agy_workspace_authority import guard,require
    with guard(backend):
        if backend.binding.get('workspace_auto_acceptance') is not None:require(backend)
        return _lifecycle(backend,notifier)


def _lifecycle(backend, notifier):
    if backend.binding.get('enrollment') == 'existing-qualified-native':
        # First binding itself has no native completion. Do not manufacture a
        # Hello/reply invitation before a real canonical native result exists.
        # This notification-only gate never blocks Git/FIFO/native work.
        with backend.queue.transaction() as db:
            row = db.execute("SELECT receipt FROM work INDEXED BY pending_fifo "
                             "WHERE state='completed' ORDER BY seq DESC LIMIT 1").fetchone()
        try:
            result = json.loads(row[0]) if row else {}
        except (ValueError, TypeError):
            result = {}
        from .agy_native import sha
        response = result.get('response')
        if (result.get('outcome') != 'completed' or result.get('target') != backend.target.to_dict()
                or result.get('conversation_id') != backend.target.thread_id
                or result.get('model') != backend.binding['model']
                or not isinstance(response, str) or not response.strip()
                or sha(response.encode()) != result.get('response_sha256')
                or not isinstance(result.get('native_process'), dict)):
            return dict(status='awaiting_first_native_completion', notifications=())
    from .session_lifecycle import SessionLifecycle
    workspace = SimpleNamespace(session_id=backend.target.thread_id, workspace_id=backend.target.workspace_id,
        execution_locality='process_local', repo_root=Path(backend.binding['workspace']),
        relay_target=backend.target)
    activation = backend.directory / 'activation.json'
    enrolled = (json.loads(activation.read_text('utf8'))['requested_at'] if activation.exists()
                else backend.binding['created_at'])
    return SessionLifecycle(backend.runtime, notifier).observe(workspace,
        dict(exact=True, genuine_at=None, turn_active=backend.busy, queue_active=backend.queue.has_pending()),
        verified_owner=True, enrollment_at=enrolled)


def monitor(backend, notifier, relay, poller, *, once=False, poll_seconds=2):
    if not 0.25 <= poll_seconds <= 60:
        raise ValueError('headless_poll_interval')
    with backend.own_worker():
        poller_started = False
        fatal_worker_error = []
        last_observation = {}
        def warning(action, error, *, status='headless_observation_refused'):
            from .agy_catalog import reason
            result = dict(status=status, session=backend.target.thread_id, action=action,
                          reason=reason(error), error_type=type(error).__name__, recovery='next_monitor_cycle')
            if result != last_observation.get(action):
                print(json.dumps(result, sort_keys=True), flush=True)
            last_observation[action] = result

        def provider():
            nonlocal notifier, relay, poller, poller_started
            if poller is None:
                notifier, relay, poller = services(backend)
            if not poller_started:
                if once:
                    poller.lock.__enter__()
                else:
                    poller.start()  # Preserve listener ownership and provider backoff.
                poller_started = True
            return dict(status='headless_provider_ready')

        try:provider()
        except MemoryError:raise
        except Exception as error:warning('provider',error)

        # The native worker does not block Git observation or provider fairness.
        def work():
            last = None
            while not backend.stop.is_set():
                try:
                    # Retain queued inputs while authenticated output services
                    # are unavailable; observation and Git still run below.
                    result = (backend.work_once(notifier) if notifier is not None
                              else dict(status='headless_notification_services_unavailable'))
                    if result.get('status') != 'idle' and result != last:
                        print(json.dumps(result, sort_keys=True), flush=True)
                    last = result
                except MemoryError as error:
                    fatal_worker_error.append(error)
                    return
                except Exception as error:
                    from .agy_catalog import reason
                    result = dict(status='headless_action_refused', session=backend.target.thread_id,
                                  reason=reason(error), error_type=type(error).__name__)
                    if result != last:
                        print(json.dumps(result), flush=True)
                    last = result
                if once:
                    break
                backend.stop.wait(0.25)

        thread = threading.Thread(target=work, name='agy-native-fifo')
        thread_started = False
        try:
            thread.start()
            thread_started = True
            while not backend.stop.is_set():
                if not thread.is_alive() and not once:
                    if fatal_worker_error:raise fatal_worker_error[0]
                    raise AgentUnavailable('headless_native_consumer_unavailable')
                try:
                    marker = backend.binding.get('workspace_auto_acceptance')
                    if marker is not None:
                        from .agy_automanage import explicitly_disabled
                        if explicitly_disabled(Path(marker['control'])):break
                except MemoryError:raise
                except Exception as error:warning('workspace_control',error)
                try:
                    stop_request = backend.directory / 'stop-request.json'
                    if stop_request.exists():
                        from .antigravity_hook import read_json
                        requested = read_json(stop_request, 8192)
                        if (requested.get('target') == backend.target.to_dict()
                                and requested.get('worker_epoch') == backend.worker['worker_epoch']):
                            break
                except MemoryError:raise
                except Exception as error:warning('stop_request',error)
                from .agy_handoff import advance
                actions = [('provider',provider),('git',backend.observe_git),
                           ('handoff',lambda: advance(backend) or dict(status='automatic'))]
                if notifier is not None:
                    actions.append(('lifecycle',lambda: lifecycle(backend, notifier)))
                if once and poller_started:
                    actions.append(('poll',poller.poll_once))
                for name, action in actions:
                    try:
                        result = action()
                        visible = (name != 'lifecycle' or result.get('activated') or result.get('dormant')
                                   or result.get('notifications'))
                        if visible and result != last_observation.get(name):
                            print(json.dumps(result, sort_keys=True, default=str), flush=True)
                        last_observation[name] = result
                    except MemoryError:raise
                    except Exception as error:warning(name,error)
                try:
                    InstructionStore._atomic_json(backend.directory / 'current-session.json',
                        dict(schema_version=1, agent_kind='agy-headless', target=backend.target.to_dict(),
                             owner=backend.worker, observed_at=utc_now(), native_busy=backend.busy,
                             executable_reply=poller_started, original_gui_attach=False,
                             tool_policy=tool_policy_label(backend.binding)))
                except MemoryError:raise
                except Exception as error:warning('session_projection',error)
                if once:
                    break
                backend.stop.wait(poll_seconds)
        finally:
            backend.stop.set()
            try:
                if poller_started:
                    if once:poller.lock.__exit__(None, None, None)
                    else:poller.close()
            finally:
                if thread_started:thread.join(timeout=310)
            if thread.is_alive():
                raise AgentUnavailable('headless_native_worker_not_drained')
            if fatal_worker_error:raise fatal_worker_error[0]


def run(args):
    try:
        if args.command == 'agy-headless-run':
            if not 0.25 <= args.poll_seconds <= 60:raise ValueError('headless_poll_interval')
            last = None
            while True:
                try:
                    backend = HeadlessBackend(args.runtime)
                    backend.diagnostic_capture = args.diagnostic_capture
                    monitor(backend, None, None, None, once=args.once, poll_seconds=args.poll_seconds)
                    result = dict(status='stopped', target=backend.target.to_dict())
                    break
                except MemoryError:raise
                except Exception as error:
                    from .agy_catalog import reason
                    from .agy_automanage import explicitly_disabled
                    try:
                        marker=backend.binding.get('workspace_auto_acceptance')
                        if marker is not None and explicitly_disabled(Path(marker['control'])):
                            result=dict(status='workspace_auto_disabled')
                            break
                    except MemoryError:raise
                    except Exception:pass
                    result = dict(status='headless_observation_refused', action='worker_startup',
                                  reason=reason(error), error_type=type(error).__name__, recovery='next_monitor_cycle')
                    if result != last:print(json.dumps(result, sort_keys=True), flush=True)
                    last = result
                    if args.once:break
                    time.sleep(args.poll_seconds)
        elif args.command in ('agy-headless-init','agy-headless-enroll'):
            enrolling=args.command=='agy-headless-enroll'
            from .antigravity_hook import read_json
            grant=read_json(args.workspace_grant,16384) if enrolling and args.workspace_grant else None
            if grant is not None:
                from .agy_workspace import WorkspaceNative
                native=WorkspaceNative(args.executable,args.sha256,args.configuration_sha256,args.native_cwd,grant)
            else:
                native = AgyNative(args.executable,args.sha256,args.configuration_sha256,
                    args.native_cwd if enrolling else args.inline_cwd,
                    configuration_version=2 if enrolling else args.snapshot_version)
            native.preflight()
            if os.name == 'nt':
                signed_by(native.executable, 'Google LLC')
            version = subprocess.run([str(native.executable), '--version'], shell=False,
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=10, env=child_environment(),
                **({'creationflags': subprocess.CREATE_NO_WINDOW} if os.name == 'nt' else {}))
            if version.returncode != 0 or version.stderr or len(version.stdout) > 1024:
                raise AgentUnavailable('headless_cli_version_unverified')
            if enrolling:
                from .agy_enrollment import enroll_existing
                expected=read_json(args.native_owner,4096) if args.native_owner else None
                binding=enroll_existing(args.runtime,args.workspace,native,args.conversation,
                    version=version.stdout.decode('utf8').strip(),expected_native=expected,grant=grant)
            else:
                binding = initialize(args.runtime, args.workspace, native, version=version.stdout.decode('utf8').strip())
            result = dict(status='bound', target=binding['target'], model=MODEL,
                          original_gui_attach=False, tool_policy=tool_policy_label(binding),
                          enrollment=binding.get('enrollment','new-explicit'))
            from .agy_catalog import register, reason
            try:
                result['registry'] = register(HeadlessBackend(args.runtime), path=args.registry)
            except Exception as error:
                # Binding/native creation has already succeeded. Keep it and
                # expose an independently recoverable discovery-index failure.
                result['registry'] = dict(status='unavailable', reason=reason(error),
                                          recovery='agy-headless-register')
        elif args.command == 'agy-headless-config-status':
            result = dict(status='configuration_pin',sha256=customization_snapshot(version=args.snapshot_version),
                          snapshot_version=args.snapshot_version,model=MODEL,
                          requires_explicit_configuration_review=True)
        elif args.command == 'agy-headless-list':
            from .agy_catalog import list_sessions
            result = list_sessions(path=args.registry, after=args.after, limit=args.limit)
        else:
            backend = HeadlessBackend(args.runtime)
            if args.command in ('agy-headless-status', 'agy-headless-show'):
                from .agy_catalog import local_status
                result = local_status(backend)
            elif args.command == 'agy-headless-register':
                from .agy_catalog import register
                result = register(backend, path=args.registry)
            elif args.command == 'agy-headless-update-grant':
                from .agy_coding_grant import update
                from .antigravity_hook import read_json
                result=update(backend,read_json(args.workspace_grant,16384),read_json(args.acceptance,32768))
                from .agy_catalog import register
                changed=HeadlessBackend(args.runtime)
                try:
                    result['registry']=register(changed,path=args.registry,previous_binding_sha256=result['previous_binding_sha256'])
                except Exception as error:
                    from .agy_catalog import reason
                    result['registry']=dict(status='unavailable',reason=reason(error),recovery='repeat identical agy-headless-update-grant')
            elif args.command == 'agy-headless-accept':
                from .agy_coding_grant import accept_initial
                from .antigravity_hook import read_json
                from .agy_catalog import register,reason
                result=accept_initial(backend,read_json(args.acceptance,32768))
                try:
                    result['registry']=register(HeadlessBackend(args.runtime),path=args.registry,
                        previous_binding_sha256=result['previous_binding_sha256'])
                except Exception as error:
                    result['registry']=dict(status='unavailable',reason=reason(error),recovery='repeat identical agy-headless-accept')
            elif args.command == 'agy-headless-bind-slack':
                from .agy_local_route import bind
                result=bind(backend,args.channel,args.authorization_reference,args.request_id)
            elif args.command == 'agy-headless-relink-native':
                from .agy_native_relink import relink
                from .agy_catalog import register,reason
                result=relink(backend,args.executable)
                try:
                    result['registry']=register(HeadlessBackend(args.runtime),path=args.registry,
                        previous_binding_sha256=result['previous_binding_sha256'])
                except Exception as error:
                    result['registry']=dict(status='unavailable',reason=reason(error),recovery='repeat identical agy-headless-relink-native')
            elif args.command in ('agy-headless-handoff', 'agy-headless-attach', 'agy-headless-return'):
                from .agy_handoff import request, attach, give_back
                action = {'agy-headless-handoff':request,'agy-headless-attach':attach,'agy-headless-return':give_back}[args.command]
                result = action(backend, worker_epoch=args.worker_epoch, request_id=args.request_id)
            elif args.command == 'agy-headless-stop':
                from .antigravity_hook import read_json
                owner = read_json(backend.directory / 'owner.json', 8192)
                backend.available(backend.target, for_admission=False)
                InstructionStore._atomic_json(backend.directory / 'stop-request.json',
                    dict(schema_version=1, target=backend.target.to_dict(), worker_epoch=owner['worker_epoch']))
                result = dict(status='stop_requested', target=backend.target.to_dict())
            elif args.command == 'agy-headless-notify-failure':
                from .agy_automanage import _canonical_notifier
                from .agy_terminal_status import notify_terminal_failure
                result = notify_terminal_failure(backend, args.seq, _canonical_notifier(backend))
            elif args.command == 'agy-headless-activate':
                # Explicit operator activity; restart/polling never refreshes TTL.
                backend._check_paths()
                InstructionStore._atomic_json(backend.directory / 'activation.json',
                                              dict(schema_version=1, requested_at=time.time()))
                result = dict(status='activation_requested', target=backend.target.to_dict())
            else:
                backend.diagnostic_capture = args.diagnostic_capture
                notifier, relay, poller = services(backend)
                monitor(backend, notifier, relay, poller, once=args.once, poll_seconds=args.poll_seconds)
                result = dict(status='stopped', target=backend.target.to_dict())
        print(json.dumps(result, sort_keys=True))
        return 0
    except KeyboardInterrupt:
        return 0
    except MemoryError:raise
    except Exception as error:
        # Exception messages from vendor/provider paths may contain private data.
        from .agy_catalog import reason
        print(json.dumps(dict(status='refused', error_type=type(error).__name__,
                              reason=reason(error), automatic_retry=False)))
        return 1
