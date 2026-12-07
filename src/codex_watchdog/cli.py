from __future__ import annotations

import argparse
import json
import os
import re
from pathlib import Path
import sys
import uuid
from typing import Optional, Sequence

from . import __version__
from .doctor import WatchdogDoctor, write_doctor_export
from .hook_config import (
    build_packaged_hooks_document,
    install_hooks,
    installation_result,
    render_hooks_document,
)
from .models import sha256_text, validate_instruction_id
from .mvp_service import MvpWatchdogService
from .notifications import EnvironmentNotifier, NotificationConfig, NotificationEvent
from .queue_wake import QueueWakeDispatcher
from .service import RunOnceService
from .slack_mapping import SlackRelayTarget
from .stop_hook import (
    DEFAULT_GRACE_SECONDS,
    DEFAULT_POLL_SECONDS,
    HookSettings,
    run_hook,
)
from .storage import FileLock, InstructionStore, StoreBusyError
from .workspace_discovery import EffectiveWorkspaceCatalog
from .workspace_registry import (
    REGISTRY_SCHEMA_VERSION,
    WorkspaceCollisionError,
    WorkspaceRegistry,
)


def _path(value: str) -> Path:
    return Path(value).expanduser().resolve()


def _positive_seconds(value: str) -> float:
    try:
        seconds = float(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("must be a number") from exc
    if seconds <= 0:
        raise argparse.ArgumentTypeError("must be greater than zero")
    return seconds


def _safe_id(value: str) -> str:
    try:
        return validate_instruction_id(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc


def _thread_id(value: str) -> str:
    try:
        return str(uuid.UUID(value))
    except ValueError as exc:
        raise argparse.ArgumentTypeError("must be an existing thread UUID") from exc


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="codex-watchdog")
    parser.add_argument(
        "--version", action="version", version=f"%(prog)s {__version__}"
    )
    parser.add_argument("--runtime", type=_path, default=_path(".codex-watchdog"))
    parser.add_argument(
        "--codex-home", type=_path, help="exact Codex home shared with queue state"
    )
    commands = parser.add_subparsers(dest="command", required=True)

    passive = commands.add_parser('agy-observe-enable', help='opt in a workspace to passive CLI metadata observation; no model/tool grant')
    passive.add_argument('--workspace', type=_path, required=True)
    passive.add_argument('--authorization-reference', required=True)
    include = commands.add_parser('agy-observe-include', help='include one exact existing CLI UUID in passive observation')
    include.add_argument('--conversation', type=_thread_id, required=True)
    statusline = commands.add_parser('agy-observe-statusline', help='authenticate and ingest one live native status-line callback into latest-only selection state; no execution authority')
    statusline.add_argument('--conversation', type=_thread_id, required=True)
    statusline.add_argument('--executable', type=_path, required=True)
    statusline.add_argument('--sha256', required=True)
    statusline.add_argument('--catalog', type=_path)
    statusline.add_argument('--vendor-db', type=_path)
    for name in ('agy-observe-status', 'agy-observe-disable', 'agy-observe-run'):
        passive = commands.add_parser(name, help='model-neutral passive CLI observation; execution unavailable')
        if name == 'agy-observe-run':
            passive.add_argument('--once', action='store_true')
            passive.add_argument('--poll-seconds', type=float, default=3)
            passive.add_argument('--notify',action='store_true',help='send passive activity notices through saved providers; no replies or execution')

    ext_enable = commands.add_parser('agy-output-enable', help='retired; use agy-workspace-enable-text for canonical managed CLI lifecycle')
    ext_enable.add_argument('--workspace', type=_path, required=True)
    ext_enable.add_argument('--channel', required=True)
    ext_enable.add_argument('--executable', type=_path, required=True)
    ext_enable.add_argument('--sha256', required=True)
    ext_enable.add_argument('--configuration-sha256', required=True)
    ext_enable.add_argument('--snapshot-version', type=int, choices=(1, 2, 3), default=3)
    ext_enable.add_argument('--authorization-reference', required=True)
    ext_enable.add_argument('--conversation', action='append', type=_thread_id, default=[])
    ext_enable.add_argument('--vendor-db', type=_path)
    commands.add_parser('agy-output-status', help='retired; use agy-workspace-status')
    commands.add_parser('agy-output-disable', help='retired; use agy-workspace-disable')
    ext_run = commands.add_parser('agy-output-run', help='retired; use agy-workspace-launch for canonical managed CLI lifecycle')
    ext_run.add_argument('--request-id', type=_thread_id, required=True)
    ext_run.add_argument('--model', required=True)
    ext_run.add_argument('--effort', required=True)
    ext_run.add_argument('--conversation', type=_thread_id)
    ext_prompt = ext_run.add_mutually_exclusive_group(required=True)
    ext_prompt.add_argument('--message')
    ext_prompt.add_argument('--prompt-file', type=_path)
    ext_run.add_argument('--timeout', type=int, default=120)
    ext_run.add_argument('--vendor-db', type=_path)

    agy_init = commands.add_parser('agy-headless-init', help='opt in to a NEW separately owned text-only CLI conversation')
    agy_init.add_argument('--workspace', type=_path, required=True)
    agy_init.add_argument('--inline-cwd', type=_path, required=True)
    agy_init.add_argument('--executable', type=_path, required=True)
    agy_init.add_argument('--sha256', required=True)
    agy_init.add_argument('--configuration-sha256', required=True)
    agy_init.add_argument('--snapshot-version',type=int,choices=(1,2),default=2)
    agy_init.add_argument('--registry', type=_path)
    agy_enroll=commands.add_parser('agy-headless-enroll',help='bind an EXISTING exact CLI UUID; never creates a conversation')
    agy_enroll.add_argument('--workspace',type=_path,required=True)
    agy_enroll.add_argument('--native-cwd',type=_path,required=True)
    agy_enroll.add_argument('--conversation',required=True)
    agy_enroll.add_argument('--executable',type=_path,required=True)
    agy_enroll.add_argument('--sha256',required=True)
    agy_enroll.add_argument('--configuration-sha256',required=True)
    agy_enroll.add_argument('--native-owner',type=_path,help='private exact native PID/birth/image JSON, required while interactive')
    agy_enroll.add_argument('--workspace-grant',type=_path,help='explicit experimental scoped coding grant JSON')
    agy_enroll.add_argument('--registry',type=_path)
    agy_grant=commands.add_parser('agy-headless-update-grant',help='explicit stopped-owner coding grant update; no native call')
    agy_grant.add_argument('--workspace-grant',type=_path,required=True)
    agy_grant.add_argument('--acceptance',type=_path,required=True,help='private bounded native evidence descriptor')
    agy_accept=commands.add_parser('agy-headless-accept',help='verify initial native coding evidence before any listener/worker starts')
    agy_accept.add_argument('--acceptance',type=_path,required=True)
    agy_accept.add_argument('--registry',type=_path)
    agy_grant.add_argument('--registry',type=_path)
    agy_bind=commands.add_parser('agy-headless-bind-slack',help='initial exact route authorized by the current OS owner; reuses saved authentication')
    agy_bind.add_argument('--channel',required=True)
    agy_bind.add_argument('--authorization-reference',required=True)
    agy_bind.add_argument('--request-id',type=_thread_id,required=True)
    auto_enable=commands.add_parser('agy-workspace-enable',help='once-per-workspace automatic exact CLI discovery opt-in')
    auto_enable.add_argument('--qualification-runtime',type=_path,required=True)
    auto_enable.add_argument('--workspace-grant',type=_path,required=True)
    auto_enable.add_argument('--channel',required=True)
    auto_enable.add_argument('--authorization-reference',required=True)
    auto_text=commands.add_parser('agy-workspace-enable-text',help='once-per-workspace canonical text-only managed CLI opt-in')
    auto_text.add_argument('--workspace',type=_path,required=True)
    auto_text.add_argument('--channel',required=True)
    auto_text.add_argument('--executable',type=_path,required=True)
    auto_text.add_argument('--sha256',required=True)
    auto_text.add_argument('--configuration-sha256',required=True)
    auto_text.add_argument('--authorization-reference',required=True)
    auto_text.add_argument('--vendor-db',type=_path)
    auto_text.add_argument('--migrate-from-external-runtime',type=_path)
    auto_launch=commands.add_parser('agy-workspace-launch',help='launch or continue one canonical text-only managed CLI session with real Slack route/ticket')
    auto_launch.add_argument('--request-id',type=_thread_id,required=True)
    auto_launch.add_argument('--model',required=True)
    auto_launch.add_argument('--effort',required=True)
    auto_launch.add_argument('--conversation',type=_thread_id)
    auto_prompt=auto_launch.add_mutually_exclusive_group(required=True)
    auto_prompt.add_argument('--message')
    auto_prompt.add_argument('--prompt-file',type=_path)
    auto_launch.add_argument('--timeout',type=int,default=120)
    auto_launch.add_argument('--vendor-db',type=_path)
    auto_bind=commands.add_parser('agy-workspace-bind-existing',
        help='first bind one unregistered host-qualified native peer, paused and without a model turn')
    auto_bind.add_argument('--workspace',type=_path,required=True)
    auto_bind.add_argument('--conversation',type=_thread_id,required=True)
    auto_bind.add_argument('--model',required=True)
    auto_bind.add_argument('--effort',required=True)
    auto_bind.add_argument('--executable',type=_path,required=True)
    auto_bind.add_argument('--qualification-file',type=_path,required=True)
    auto_bind.add_argument('--qualification-sha256',required=True)
    auto_bind.add_argument('--application-file',type=_path,required=True)
    auto_bind.add_argument('--application-sha256',required=True)
    auto_bind.add_argument('--channel',required=True)
    auto_bind.add_argument('--authorization-reference',required=True)
    auto_bind.add_argument('--request-id',type=_thread_id,required=True)
    auto_bind.add_argument('--cli-version',default='unknown')
    auto_bind.add_argument('--vendor-db',type=_path)
    auto_bind.add_argument('--registry',type=_path)
    auto_qualify=commands.add_parser('agy-workspace-qualify-existing',
        help='in-place migrate one paused enrolled UUID to a pinned existing-native policy profile')
    auto_qualify.add_argument('--conversation',type=_thread_id)
    auto_qualify.add_argument('--qualification-file',type=_path)
    auto_qualify.add_argument('--qualification-sha256')
    auto_qualify.add_argument('--application-file',type=_path)
    auto_qualify.add_argument('--application-sha256')
    auto_qualify.add_argument('--executable',type=_path)
    auto_qualify.add_argument('--vendor-db',type=_path)
    auto_qualify.add_argument('--registry',type=_path)
    auto_qualify.add_argument('--activate-control',action='store_true',
        help='explicitly unpause a fully recorded existing-native control')
    auto_qualify.add_argument('--rollback-transaction',type=_thread_id,
        help='CAS roll back a paused/interrupted qualification transaction by UUID')
    for name in ('agy-workspace-disable','agy-workspace-status','agy-workspace-run'):
        auto=commands.add_parser(name,help='opt-in workspace discovery; never selects the latest conversation')
        if name=='agy-workspace-run':
            auto.add_argument('--once',action='store_true')
            auto.add_argument('--diagnostic-capture',action='store_true',help='retain bounded owner-private native streams for acceptance')
            auto.add_argument('--poll-seconds',type=float,default=3)
    agy_relink=commands.add_parser('agy-headless-relink-native',help='relocate identical approved CLI bytes under a stopped owner; never re-pin')
    agy_relink.add_argument('--executable',type=_path,required=True)
    agy_relink.add_argument('--registry',type=_path)
    for name in ('agy-headless-status', 'agy-headless-show', 'agy-headless-list', 'agy-headless-register',
                 'agy-headless-handoff', 'agy-headless-attach', 'agy-headless-return', 'agy-headless-config-status',
                 'agy-headless-activate', 'agy-headless-stop', 'agy-headless-run', 'agy-headless-notify-failure'):
        agy = commands.add_parser(name, help='separate opt-in headless backend; never attaches to a GUI')
        if name in ('agy-headless-register', 'agy-headless-list'):
            agy.add_argument('--registry', type=_path)
        if name=='agy-headless-config-status':
            agy.add_argument('--snapshot-version',type=int,choices=(1,2,3),default=2)
        if name == 'agy-headless-notify-failure':
            agy.add_argument('--seq', type=int, required=True,
                help='one exact terminal uncertain FIFO sequence; status only, never rerun native input')
        if name == 'agy-headless-list':
            agy.add_argument('--after', default='')
            agy.add_argument('--limit', type=int, default=20)
        if name in ('agy-headless-handoff', 'agy-headless-attach', 'agy-headless-return'):
            agy.add_argument('--worker-epoch', required=True)
            agy.add_argument('--request-id', required=True)
        if name == 'agy-headless-run':
            agy.add_argument('--diagnostic-capture', action='store_true', help='retain bounded private native streams for acceptance')
            agy.add_argument('--once', action='store_true')
            agy.add_argument('--poll-seconds', type=float, default=2.0)

    ag_bind = commands.add_parser('antigravity-observe-bind',
        help='opt in one exact original Windows Antigravity conversation to observation only')
    ag_bind.add_argument('--workspace', type=_path, required=True)
    ag_bind.add_argument('--conversation', required=True)
    ag_bind.add_argument('--window', type=int, required=True)
    ag_bind.add_argument('--renderer-pid', type=int, required=True)
    ag_bind.add_argument('--extension-host-pid', type=int, required=True)
    ag_bind.add_argument('--backend-pid', type=int, required=True)
    ag_hook = commands.add_parser('antigravity-hook', help='authenticate one original-extension callback; no native control')
    ag_hook.add_argument('--binding', type=_path, required=True)
    for name in ('antigravity-notify-once', 'antigravity-observer-run', 'antigravity-observer-status'):
        ag = commands.add_parser(name, help='original-extension observation/notification only; replies unavailable')
        ag.add_argument('--binding', type=_path, required=name != 'antigravity-observer-status')
        if name == 'antigravity-observer-run':
            ag.add_argument('--poll-seconds', type=float, default=2.0)

    messaging = commands.add_parser("setup-messaging", help="pair messaging in a terminal; preserve existing settings")
    messaging.add_argument("--check", action="store_true", help="report configuration evidence without prompting or changing state")
    messaging.add_argument("--auto", action="store_true", help=argparse.SUPPRESS)
    messaging.add_argument("--onebot", action="store_true", help="add OneBot 11/QQ while retaining existing Slack/Feishu settings")

    linux_bind = commands.add_parser(
        "linux-bind", help="reserve one exact existing Linux VS Code thread for this runtime"
    )
    linux_bind.add_argument("--workspace", required=True, type=_safe_id)
    linux_bind.add_argument("--repo", required=True, type=_path)
    linux_bind.add_argument("--thread", required=True)
    linux_bind.add_argument("--lease-seconds", type=float, default=21600)
    linux_run = commands.add_parser(
        "linux-run", help="wait for detach, then serve the bound thread through first-party stdio"
    )
    linux_run.add_argument("--interval", type=float, default=5)
    linux_run.add_argument("--renew-lease", action="store_true",
                           help="keep the live binding renewed until this service is stopped or released")
    linux_run.add_argument("--continue-interrupted", action="store_true",
                           help="continue an interrupted turn once after acquiring its writer, then notify")
    linux_run.add_argument("--codex-executable", type=_path)
    linux_auto = commands.add_parser(
        "linux-auto-run", help="monitor exact threads on their host and resume them only when detached"
    )
    linux_auto.add_argument("--interval", type=float, default=5)
    linux_auto.add_argument("--thread", action="append", type=_thread_id, default=[],
                            help="restrict automatic handoff to this exact thread; may be repeated")
    linux_auto.add_argument("--repo", action="append", type=_path, default=[],
                            help="monitor registered threads in this exact repository; may be repeated")
    linux_auto.add_argument("--renew-lease", action="store_true",
                            help="keep verified live bindings renewed until stopped or released")
    linux_auto.add_argument("--continue-interrupted", action="store_true",
                            help="continue interrupted turns after detached ownership and notify on confirmed starts")
    linux_auto.add_argument("--codex-executable", type=_path)
    linux_auto.add_argument("--exclude", action="append", default=[], help="exclude an exact repository path or name")
    commands.add_parser("linux-release", help="request idle writer release before VS Code reattachment")
    commands.add_parser("linux-status", help="show privacy-safe Linux binding and owner status")
    migration = commands.add_parser("linux-relay-authority-migrate",
        help="plan or apply the one-time offline shared-session relay migration")
    migration.add_argument("--apply", action="store_true")
    migration.add_argument("--rollback", action="store_true",
                           help="offline rollback before canonical relay state has been used")
    migration.add_argument("--quiescence", type=_path,
                           help="fresh private native receipts proving every old cluster listener stopped")

    retention = commands.add_parser("notification-retention-prepare",
        help="explicit offline finite notification upgrade; never stops or starts a sender")
    retention.add_argument("--projection", type=_path, required=True,
                           help="exact current notification projection and physical sender roots")
    retention.add_argument("--quiescence", type=_path, required=True,
                           help="fresh operator native receipt; all old senders/subprocesses remain excluded")

    hook = commands.add_parser(
        "hook", help="handle one native Codex hook event from stdin"
    )
    hook.add_argument("--grace-seconds", type=float, default=DEFAULT_GRACE_SECONDS)
    hook.add_argument("--poll-seconds", type=float, default=DEFAULT_POLL_SECONDS)
    hook.add_argument("--test-mode", action="store_true", help=argparse.SUPPRESS)

    submit = commands.add_parser("submit", help="publish one short-stop instruction")
    submit.add_argument("--id", required=True)
    submit.add_argument(
        "--thread", required=True, help="target Codex session/thread id"
    )
    submit.add_argument("--source", default="manual")
    prompt = submit.add_mutually_exclusive_group(required=True)
    prompt.add_argument("--message")
    prompt.add_argument("--prompt-file", type=_path)

    queue = commands.add_parser(
        "queue", help="wake an existing thread with codex queue"
    )
    queue.add_argument("--thread", required=True)
    queue.add_argument("--id", required=True)
    queue.add_argument("--source", default="manual")
    queue.add_argument("--queue-db", type=_path)
    queue_prompt = queue.add_mutually_exclusive_group(required=True)
    queue_prompt.add_argument("--message")
    queue_prompt.add_argument("--prompt-file", type=_path)

    queue_observe = commands.add_parser(
        "queue-observe", help="observe whether an enqueued message started"
    )
    queue_observe.add_argument("--id", required=True)
    queue_observe.add_argument("--queue-db", type=_path)

    remote = commands.add_parser("queue-remote-update")
    remote.add_argument("--thread", required=True)
    remote.add_argument("--oid", required=True)
    remote.add_argument(
        "--workspace", help="stable workspace identity for deduplication"
    )
    remote.add_argument("--queue-db", type=_path)

    resume = commands.add_parser("queue-resume-prompt")
    resume.add_argument("--thread", required=True)
    resume.add_argument("--queue-db", type=_path)

    workspace_add = commands.add_parser(
        "workspace-add", help="register one process-local workspace"
    )
    workspace_add.add_argument("--workspace", required=True)
    workspace_add.add_argument("--repo", required=True)
    workspace_add.add_argument("--thread", required=True)

    workspace_remove = commands.add_parser(
        "workspace-remove", help="remove one durable manual workspace override"
    )
    workspace_remove.add_argument("--workspace", required=True, type=_safe_id)

    commands.add_parser("workspace-list", help="list registered workspaces")
    enable=commands.add_parser("session-enable",help="explicitly re-enable monitoring of one existing registered local session; never wakes Codex")
    enable.add_argument('--thread',required=True,type=_thread_id)
    commands.add_parser(
        "workspace-discover",
        help="read all open VS Code windows and resolve safe effective workspaces",
    ).add_argument(
        "--exclude",
        action="append",
        default=[],
        metavar="REPO",
        help="exclude an exact repository name, path, or VS Code workspace URI",
    )
    service_once = commands.add_parser(
        "service-once", help="persist one deterministic Git sensor pass"
    )
    service_once.add_argument(
        "--manual-only",
        action="store_true",
        help="disable live VS Code discovery and use only explicit registrations",
    )
    service_once.add_argument(
        "--exclude",
        action="append",
        default=[],
        metavar="REPO",
        help="exclude an exact auto-discovered repository name, path, or URI",
    )
    run = commands.add_parser(
        "run", help="run the foreground Stop, Git, notification, and wake loop"
    )
    run.add_argument("--interval", type=_positive_seconds, default=300.0)
    run.add_argument(
        "--once", action="store_true", help="run one immediate cycle and exit"
    )
    run.add_argument(
        "--replay-latest-stop",
        action="store_true",
        help=(
            "on first use of a runtime, process only the latest matching completed "
            "Stop audit"
        ),
    )
    run.add_argument(
        "--manual-only",
        action="store_true",
        help="disable live VS Code discovery and use only explicit registrations",
    )
    run.add_argument(
        "--exclude",
        action="append",
        default=[],
        metavar="REPO",
        help="exclude an exact auto-discovered repository name, path, or URI",
    )
    notify_test = commands.add_parser(
        "notify-test", help="send one direct, nonsecret watchdog test notification"
    )
    notify_test.add_argument(
        "--id",
        required=True,
        type=_safe_id,
        help="unique test id; a new id deliberately bypasses notification debounce",
    )
    notify_test.add_argument("--workspace", type=_safe_id, default="notification-test")
    commands.add_parser(
        "notification-receipts-export",
        help="export all dual-send receipts for rollback while the runtime is stopped",
    )
    relay_test = commands.add_parser(
        "slack-relay-test",
        aliases=["lark-relay-test", "onebot-relay-test"],
        help="post one reply-enabled test for an auto-discovered local workspace",
    )
    relay_test.add_argument("--id", required=True, type=_safe_id)
    relay_test.add_argument(
        "--workspace",
        help="exact workspace id, repository name, or canonical local path",
    )
    commands.add_parser("lark-check", help="audit Feishu/Lark configuration and SDK without sending messages")
    onebot_check = commands.add_parser("onebot-check", help="audit OneBot configuration and client without sending messages")
    onebot_check.add_argument("--connect", action="store_true", help="also authenticate the configured backend and verify its bot identity")
    commands.add_parser(
        "outlook-login",
        help="authorize personal Outlook SMTP using a one-time Microsoft device code",
    )
    doctor = commands.add_parser(
        "doctor", help="run a read-only privacy-safe platform capability audit"
    )
    doctor.add_argument(
        "--linux-bound", action="store_true",
        help="audit the explicit Linux binding and live kernel owners instead of desktop discovery",
    )
    doctor.add_argument(
        "--vscode-user-data",
        type=_path,
        help="explicit VS Code User directory for preview platform diagnosis",
    )
    doctor.add_argument(
        "--export",
        nargs="?",
        const="-",
        metavar="PATH",
        help="emit compact safe JSON, or atomically write it to PATH",
    )
    user_hooks = commands.add_parser(
        "install-user-hooks",
        help="render or conservatively install hooks that invoke the packaged executable",
    )
    user_hooks.add_argument(
        "--grace-seconds", type=float, default=DEFAULT_GRACE_SECONDS
    )
    user_hooks.add_argument(
        "--poll-seconds", type=float, default=DEFAULT_POLL_SECONDS
    )
    user_hooks.add_argument("--test-mode", action="store_true", help=argparse.SUPPRESS)
    user_hooks.add_argument("--executable", type=_path, help=argparse.SUPPRESS)
    user_hooks.add_argument(
        "--install",
        action="store_true",
        help="write hooks.json only when it is missing or already equivalent",
    )
    return parser


def _prompt(message: Optional[str], prompt_file: Optional[Path]) -> str:
    if message is not None:
        return message
    assert prompt_file is not None
    return prompt_file.read_text(encoding="utf-8")


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command.startswith('agy-observe-'):
        from .agy_observer_cli import run
        return run(args)
    if args.command.startswith('agy-output-'):
        print(json.dumps(dict(
            status='refused',
            reason='headless_output_standalone_retired_use_agy_workspace',
            migration='use agy-workspace-enable-text and agy-workspace-launch',
            automatic_retry=False,
        ), sort_keys=True))
        return 1
    if args.command.startswith('agy-workspace-'):
        from .agy_workspace_cli import run
        return run(args)
    if args.command.startswith('agy-headless-'):
        from .agy_commands import run
        return run(args)
    from .agent_runtime import require_runtime_kind
    try:
        require_runtime_kind(args.runtime, 'codex')
    except (OSError, ValueError) as error:
        print(json.dumps(dict(status='refused', reason='runtime_agent_kind_mismatch')))
        return 1
    if args.command.startswith('antigravity-'):
        from .antigravity_commands import run
        return run(args)
    if args.command == "notification-retention-prepare":
        from .notification_cutover import prepare_notification_cutover
        import sqlite3
        try:
            result = prepare_notification_cutover(args.runtime, args.projection, args.quiescence)
        except (OSError, ValueError, sqlite3.Error, StoreBusyError) as error:
            result = dict(status="refused", error_type=type(error).__name__,
                          reason_sha256=sha256_text(str(error)), old_sender_restart_allowed=False)
        print(json.dumps(result, sort_keys=True))
        return 1 if result["status"] == "refused" else 0
    if args.command == "notification-receipts-export":
        from .notification_receipts import NotificationReceiptError, export_legacy
        import sqlite3
        try:
            result = export_legacy(args.runtime)
        except NotificationReceiptError as error:
            result = {"status": "export_failed", "reason": str(error)}
        except (OSError, sqlite3.Error, ValueError):
            result = {"status": "export_failed", "reason": "notification_receipts_unavailable"}
        print(json.dumps(result, sort_keys=True))
        return 1 if result["status"] == "export_failed" else 0
    if args.command == "setup-messaging":
        if args.onebot:
            from .onebot_setup import setup_onebot
            if args.auto:
                print("Adding OneBot requires explicit interactive setup.", file=sys.stderr)
                return 1
            return setup_onebot(runtime=args.runtime, check=args.check)
        from .messaging_setup import setup
        return setup(runtime=args.runtime, auto=args.auto, check=args.check)
    if args.command in ("run", "linux-run", "linux-auto-run", "notify-test", "lark-check", "onebot-check",
                        "slack-relay-test", "lark-relay-test", "onebot-relay-test"):
        from .messaging_setup import prepare_launch
        from .messaging_profile import MessagingError, error_code
        try:
            environment = prepare_launch(args.runtime,
                allow_auto=args.command in ("run", "linux-run", "linux-auto-run") and not getattr(args, "once", False),
                output=lambda text: print(text, file=sys.stderr))
            os.environ.update(environment)
        except (MessagingError, OSError, ValueError) as exc:
            if args.command not in ("lark-check", "onebot-check"):
                print("Messaging startup stopped: " + error_code(exc) +
                      ". Existing settings were preserved. Run codex-watchdog setup-messaging --check for details.", file=sys.stderr)
                return 1
            # A diagnostic still audits the caller's unmodified partial
            # environment and SDK; it never mixes in another saved app.
    if args.command.startswith("linux-"):
        from .linux_binding import LinuxBinding, LinuxBindingError, locality_identity, read_json
        from .control_state import control_root
        from .linux_owner import LinuxThreadOwner
        from .platform_adapters import detect_platform_adapter
        from .workspace_registry import TrackedWorkspace

        try:
            locality_identity()
            if args.command == "linux-relay-authority-migrate":
                from .linux_relay_migration import plan_authority, apply_authority
                home = args.codex_home or detect_platform_adapter().default_codex_home()
                if args.apply and args.rollback:
                    print(json.dumps(dict(status="blocked", reason="relay_migration_action_ambiguous")))
                    return 1
                if (args.apply or args.rollback) and args.quiescence is None:
                    print(json.dumps(dict(status="blocked", reason="relay_migration_quiescence_required")))
                    return 1
                if args.rollback:
                    from .relay_authority_rollback import rollback_authority
                    result = rollback_authority(home, args.quiescence)
                else:
                    result = (apply_authority(home, args.quiescence) if args.apply else
                              dict(status="preview", **plan_authority(home)["summary"]))
                print(json.dumps(result, sort_keys=True))
                return 0
            if args.command == "linux-auto-run":
                from .linux_auto import LinuxAutoWatchdog
                return LinuxAutoWatchdog(
                    args.runtime, args.codex_home or detect_platform_adapter().default_codex_home(),
                    executable=str(args.codex_executable) if args.codex_executable else None,
                    exclude=args.exclude,
                    threads=args.thread, repos=args.repo, renew_lease=args.renew_lease,
                    continue_interrupted=args.continue_interrupted,
                ).run(args.interval, emit=lambda value: print(json.dumps(value, sort_keys=True), flush=True))
            binding = LinuxBinding(
                args.runtime, args.codex_home or detect_platform_adapter().default_codex_home()
            )
            if args.command == "linux-bind":
                from .linux_auto import bind_for_operator
                bind_for_operator(binding, TrackedWorkspace.create(args.workspace, args.repo, args.thread),
                                  args.lease_seconds)
            elif args.command == "linux-release":
                binding.request_release()
            elif args.command == "linux-run":
                value = binding.load()
                if (control_root(binding.codex_home) / value["thread_id"] / "owner.json").exists():
                    from .linux_auto import LinuxAutoWatchdog
                    return LinuxAutoWatchdog(
                        args.runtime, binding.codex_home, threads=(value["thread_id"],), stop_on_release=True,
                        renew_lease=args.renew_lease,
                        continue_interrupted=args.continue_interrupted,
                        executable=str(args.codex_executable) if args.codex_executable else None,
                    ).run(args.interval, emit=lambda value: print(json.dumps(value, sort_keys=True), flush=True))
                return LinuxThreadOwner(
                    binding, executable=str(args.codex_executable) if args.codex_executable else None,
                    renew_lease=args.renew_lease,
                    continue_interrupted=args.continue_interrupted,
                ).run(args.interval, emit=lambda value: print(json.dumps(value, sort_keys=True), flush=True))
            result = binding.status()
            status_path = args.runtime / "linux" / "status.json"
            if args.command == "linux-status" and status_path.exists():
                result["last_observation"] = read_json(status_path)
            print(json.dumps(result, sort_keys=True))
            return 0
        except (LinuxBindingError, StoreBusyError, OSError, ValueError) as exc:
            reason = (str(exc) if isinstance(exc, LinuxBindingError) else
                      "linux_owner_already_running" if isinstance(exc, StoreBusyError) else
                      "linux_setup_failed")
            if (args.command == "linux-relay-authority-migrate"
                    and re.fullmatch(r"relay_[a-z0-9_]{1,100}", str(exc))):
                reason = str(exc)
            print(json.dumps({"status": "blocked", "reason": reason}, sort_keys=True))
            return 1
    if args.command == "doctor":
        report = WatchdogDoctor(
            args.runtime,
            codex_home=args.codex_home,
            user_data_root=args.vscode_user_data,
            linux_bound=args.linux_bound,
        ).run()
        if args.export not in (None, "-"):
            write_doctor_export(Path(args.export), report)
        print(
            json.dumps(
                report.to_dict(),
                ensure_ascii=False,
                sort_keys=True,
                indent=None if args.export is not None else 2,
            )
        )
        return 0 if report.status in ("PASS", "PARTIAL") else 1
    if args.command == "install-user-hooks":
        executable = args.executable
        if executable is None:
            if not getattr(sys, "frozen", False):
                print(
                    json.dumps(
                        {
                            "status": "packaged_executable_required",
                            "reason": (
                                "use tools/install_user_hooks.py for a source checkout"
                            ),
                        },
                        sort_keys=True,
                    )
                )
                return 1
            executable = Path(sys.executable).resolve()
        document = build_packaged_hooks_document(
            executable,
            args.runtime,
            args.grace_seconds,
            args.poll_seconds,
            args.test_mode,
        )
        rendered = render_hooks_document(document)
        if not args.install:
            sys.stdout.write(rendered)
            return 0
        codex_home = args.codex_home or _path("~/.codex")
        status, path = install_hooks(codex_home, document)
        print(
            json.dumps(
                installation_result(status, path, rendered),
                ensure_ascii=False,
                sort_keys=True,
            )
        )
        return 0
    if args.command == "hook":
        return run_hook(
            HookSettings(
                runtime=args.runtime,
                grace_seconds=args.grace_seconds,
                poll_seconds=args.poll_seconds,
                test_mode=args.test_mode,
                codex_home=args.codex_home,
            )
        )
    if args.command == "submit":
        result = InstructionStore(args.runtime).submit(
            args.id,
            args.source,
            _prompt(args.message, args.prompt_file),
            target_session_id=args.thread,
        )
        print(
            json.dumps(
                {
                    "instruction_id": result.instruction.instruction_id,
                    "status": result.status,
                    "path": str(result.path),
                }
            )
        )
        return 0
    if args.command == "session-enable":
        from datetime import datetime, timezone
        from .native_rollout import find_native_rollout
        from .activation_request import request_activation
        home=args.codex_home or Path(os.environ.get('CODEX_HOME',Path.home()/'.codex'))
        try:
            workspaces=EffectiveWorkspaceCatalog(args.runtime,codex_home=home).list_workspaces()
            matches=[w for w in workspaces if w.session_id==args.thread and w.execution_locality=='process_local']
            if len(matches)!=1 or find_native_rollout(home,args.thread,matches[0].repo_root) is None:
                raise ValueError('session_enable_exact_local_session_unverified')
            result=request_activation(args.runtime,args.thread,requested_at=datetime.now(timezone.utc).timestamp())
        except (ValueError,OSError,StoreBusyError):
            print(json.dumps(dict(status='refused',reason='session_enable_exact_local_session_unverified')))
            return 1
        print(json.dumps(result,sort_keys=True))
        return 0
    if args.command == "workspace-add":
        try:
            result = WorkspaceRegistry(args.runtime).add(
                args.workspace, args.repo, args.thread
            )
        except WorkspaceCollisionError:
            print(
                json.dumps(
                    {
                        "status": "error",
                        "reason": "workspace_registration_collision",
                    },
                    sort_keys=True,
                )
            )
            return 1
        except ValueError:
            print(
                json.dumps(
                    {
                        "status": "error",
                        "reason": "invalid_workspace_registration",
                    },
                    sort_keys=True,
                )
            )
            return 1
        print(
            json.dumps(
                {"status": result.status, "workspace": result.workspace.to_dict()},
                ensure_ascii=False,
                sort_keys=True,
            )
        )
        return 0
    if args.command == "workspace-list":
        workspaces = WorkspaceRegistry(args.runtime).list_workspaces()
        print(
            json.dumps(
                {
                    "schema_version": REGISTRY_SCHEMA_VERSION,
                    "workspaces": [workspace.to_dict() for workspace in workspaces],
                },
                ensure_ascii=False,
                sort_keys=True,
            )
        )
        return 0
    if args.command == "workspace-remove":
        result = WorkspaceRegistry(args.runtime).remove(args.workspace)
        print(
            json.dumps(
                {
                    "status": result.status,
                    "workspace": (
                        result.workspace.to_dict()
                        if result.workspace is not None
                        else None
                    ),
                },
                ensure_ascii=False,
                sort_keys=True,
            )
        )
        return 0
    if args.command == "workspace-discover":
        snapshot = EffectiveWorkspaceCatalog(
            args.runtime, codex_home=args.codex_home, exclude=args.exclude
        ).snapshot(persist=False)
        print(json.dumps(snapshot.to_dict(), ensure_ascii=False, sort_keys=True))
        return 0 if snapshot.status in ("ok", "partial") else 1
    if args.command == "service-once":
        registry = (
            WorkspaceRegistry(args.runtime)
            if args.manual_only
            else EffectiveWorkspaceCatalog(
                args.runtime,
                codex_home=args.codex_home,
                exclude=args.exclude,
            )
        )
        result = RunOnceService(args.runtime, registry=registry).run_once()
        print(json.dumps(result.to_dict(), ensure_ascii=False, sort_keys=True))
        return 0 if result.ok else 1
    if args.command == "notify-test":
        result = EnvironmentNotifier(args.runtime).notify(
            NotificationEvent(
                workspace_id=args.workspace,
                event_type="notification_test",
                transition_fingerprint=sha256_text(f"notification_test\0{args.id}"),
                subject="[Codex Watchdog TEST] Notification delivery check",
                message=(
                    "This is a direct Codex Watchdog test notification. "
                    "No action is required."
                ),
            )
        )
        print(json.dumps(result.to_dict(), ensure_ascii=False, sort_keys=True))
        return 0 if result.status in ("sent", "sent_fallback") else 1
    if args.command == "lark-check":
        from .lark_transport import LarkConfig, LarkTransportError, SDK_VERSION, load_sdk
        config = LarkConfig.from_environment()
        sdk_error = None
        try:
            load_sdk()
        except LarkTransportError as exc:
            sdk_error = str(exc)
        output = {"schema_version": 1, "domain": config.domain, "sdk_version": SDK_VERSION,
                  "sdk_available": sdk_error is None, "notification_configured": config.configured,
                  "relay_configured": config.relay_configured, "sdk_error": sdk_error}
        print(json.dumps(output, sort_keys=True))
        return 0 if config.configured and sdk_error is None else 1
    if args.command == "onebot-check":
        from .onebot_transport import OneBotConfig, check_configuration
        output = check_configuration(OneBotConfig.from_environment(), connect=args.connect)
        print(json.dumps(output, sort_keys=True))
        return 0 if output["notification_configured"] and output["error"] is None else 1
    if args.command in ("slack-relay-test", "lark-relay-test", "onebot-relay-test"):
        from .messaging_profile import TRANSPORTS
        notifier = EnvironmentNotifier(args.runtime)
        provider = args.command.split("-", 1)[0]
        configured = (notifier.config.slack_relay_configured if provider == "slack"
                      else getattr(notifier.config, provider).relay_configured)
        if (not configured
                or provider not in TRANSPORTS.get(getattr(notifier.config, "selected_interactive_transport", "slack"), ())):
            print(
                json.dumps(
                    {
                        "status": "configuration_error",
                        "configuration_issues": list(
                            notifier.config.configuration_issues
                        )
                        or [provider + "_relay_not_configured"],
                    },
                    sort_keys=True,
                )
            )
            return 1
        # An explicit provider test sends only to its named provider, even
        # when normal monitoring sends each event to multiple providers.
        if getattr(notifier.config, "selected_interactive_transport", "slack") != provider:
            from dataclasses import replace
            notifier = EnvironmentNotifier(args.runtime, replace(notifier.config, interactive_transport=provider))
        catalog = EffectiveWorkspaceCatalog(args.runtime, codex_home=args.codex_home)
        workspaces = catalog.list_workspaces()
        selector = args.workspace.casefold() if args.workspace else None
        matches = [
            workspace
            for workspace in workspaces
            if selector is None
            or selector
            in {
                workspace.workspace_id.casefold(),
                workspace.repo_root.name.casefold(),
                str(workspace.repo_root).casefold(),
            }
        ]
        if len(matches) != 1:
            print(
                json.dumps(
                    {"status": "workspace_ambiguous", "match_count": len(matches),},
                    sort_keys=True,
                )
            )
            return 1
        workspace = matches[0]
        relay_event = NotificationEvent(
            workspace_id=workspace.workspace_id,
            event_type=provider + "_relay_test",
            transition_fingerprint=sha256_text(f"{provider}_relay_test\0{args.id}"),
            subject=f"[Codex Watchdog RELAY TEST] {args.id}",
            message=(
                {"slack": "Reply in this Slack thread. WatchDog will relay your text ",
                 "lark": "Reply in thread on this Feishu/Lark message. WatchDog will relay your text ",
                 "onebot": "Quote/reply to this QQ message. WatchDog will relay your text "}[provider] +
                "without interpreting it to the exact existing VS Code Codex "
                "thread shown by this workspace."
            ),
            relay_target=SlackRelayTarget(
                workspace_id=workspace.workspace_id,
                thread_id=workspace.session_id,
                execution_locality="process_local",
            ),
        )
        result = notifier.notify(relay_event)
        thread_store = getattr(notifier, provider + "_thread_store")
        mapping_created = thread_store.has_notification_mapping(
            relay_event.event_fingerprint()
        )
        output = result.to_dict()
        output["relay_mapping"] = "created" if mapping_created else "missing"
        print(json.dumps(output, ensure_ascii=False, sort_keys=True))
        return (
            0
            if result.status == "sent" and result.channel == provider and mapping_created
            else 1
        )
    if args.command == "outlook-login":
        from .outlook_oauth import OutlookOAuthError, OutlookOAuthTokenProvider

        try:
            config = NotificationConfig.from_environment()
        except ValueError:
            print(
                json.dumps(
                    {
                        "status": "configuration_error",
                        "configuration_issues": ["invalid_notification_environment"],
                    },
                    sort_keys=True,
                )
            )
            return 1
        if config.smtp_auth != "outlook_oauth2" or not config.smtp_configured:
            print(
                json.dumps(
                    {
                        "status": "configuration_error",
                        "configuration_issues": list(config.configuration_issues)
                        or ["outlook_oauth_configuration_incomplete"],
                    },
                    sort_keys=True,
                )
            )
            return 1
        assert config.outlook_client_id is not None
        assert config.smtp_username is not None

        def display_device_code(prompt) -> None:
            print(
                json.dumps(
                    {
                        "status": "authorization_required",
                        "verification_uri": prompt.verification_uri,
                        "user_code": prompt.user_code,
                        "expires_in_seconds": prompt.expires_in_seconds,
                    },
                    ensure_ascii=False,
                    sort_keys=True,
                ),
                flush=True,
            )

        try:
            provider = OutlookOAuthTokenProvider(
                client_id=config.outlook_client_id,
                username=config.smtp_username,
                timeout_seconds=config.timeout_seconds,
            )
            login_result = provider.login_device_code(display_device_code)
        except KeyboardInterrupt:
            print(json.dumps({"status": "cancelled"}, sort_keys=True))
            return 130
        except OutlookOAuthError as exc:
            print(
                json.dumps(
                    {"status": "authorization_failed", "reason": exc.code},
                    sort_keys=True,
                )
            )
            return 1
        print(json.dumps(login_result.to_dict(), sort_keys=True))
        return 0
    if args.command == "run":
        service_options = {
            "codex_home": args.codex_home,
            "replay_latest_stop": args.replay_latest_stop,
        }
        if args.manual_only:
            service_options["auto_discovery"] = False
        elif args.exclude:
            service_options["discovery_exclude"] = tuple(args.exclude)
        service = MvpWatchdogService(args.runtime, **service_options)
        if args.once:
            result = service.run_once()
            print(
                json.dumps(result.to_dict(), ensure_ascii=False, sort_keys=True),
                flush=True,
            )
            return 0 if result.ok else 1
        try:
            with FileLock(args.runtime / "locks" / "foreground-run.lock"):
                return service.run(
                    interval_seconds=args.interval,
                    emit=lambda value: print(
                        json.dumps(value, ensure_ascii=False, sort_keys=True),
                        flush=True,
                    ),
                )
        except StoreBusyError:
            print(
                json.dumps(
                    {
                        "status": "already_running",
                        "runtime": str(args.runtime),
                        "reason": "foreground_run_lock_held",
                    },
                    ensure_ascii=False,
                    sort_keys=True,
                ),
                flush=True,
            )
            return 1

    dispatcher = QueueWakeDispatcher(
        args.runtime,
        codex_home=args.codex_home,
        queue_database=getattr(args, "queue_db", None),
    )
    if args.command == "queue-observe":
        receipt = dispatcher.observe_delivery(args.id, queue_database=args.queue_db)
    elif args.command == "queue":
        receipt = dispatcher.dispatch(
            args.thread,
            args.id,
            _prompt(args.message, args.prompt_file),
            args.source,
        )
    elif args.command == "queue-remote-update":
        receipt = dispatcher.dispatch_remote_update(
            args.thread, args.oid, workspace_id=args.workspace
        )
    else:
        receipt = dispatcher.claim_and_dispatch_resume_prompt(args.thread)
        if receipt is None:
            print(json.dumps({"status": "no_resume_prompt"}))
            return 0
    print(json.dumps(receipt.__dict__, ensure_ascii=False))
    return 0 if receipt.status in ("enqueued", "consumed_or_started", "started") else 1


if __name__ == "__main__":
    sys.exit(main())
