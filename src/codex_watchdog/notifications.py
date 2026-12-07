from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, field
from email.message import EmailMessage
from html import escape
import json
import os
from pathlib import Path
import re
import smtplib
import socket
import ssl
import subprocess
from typing import Any, Callable, Dict, Mapping, Optional, Sequence, Tuple
import urllib.request
import uuid

from .models import sha256_text, utc_now
from .notification_receipts import DualDeliveryReceipts, FallbackDeliveryReceipts
from .slack_mapping import (
    SlackRelayTarget,
    SlackThreadStore,
    valid_slack_channel_id,
    valid_slack_timestamp,
    valid_slack_user_id,
)
from .lark_transport import LarkApi, LarkConfig
from .lark_mapping import LarkThreadStore
from .messaging_profile import TRANSPORTS
from .onebot_transport import OneBotApi, OneBotConfig
from .onebot_relay import OneBotThreadStore
from .storage import FileLock, InstructionStore
from .control_context import current_effect


NOTIFICATION_STATE_SCHEMA_VERSION = 1

SLACK_WEBHOOK_ENV = "CODEX_WATCHDOG_SLACK_WEBHOOK_URL"
SLACK_BOT_TOKEN_ENV = "CODEX_WATCHDOG_SLACK_BOT_TOKEN"
SLACK_APP_TOKEN_ENV = "CODEX_WATCHDOG_SLACK_APP_TOKEN"
SLACK_CHANNEL_ID_ENV = "CODEX_WATCHDOG_SLACK_CHANNEL_ID"
SLACK_ALLOWED_USER_IDS_ENV = "CODEX_WATCHDOG_SLACK_ALLOWED_USER_IDS"
SLACK_REPLY_MODE_ENV = "CODEX_WATCHDOG_SLACK_REPLY_MODE"
SMTP_HOST_ENV = "CODEX_WATCHDOG_SMTP_HOST"
SMTP_PORT_ENV = "CODEX_WATCHDOG_SMTP_PORT"
SMTP_USERNAME_ENV = "CODEX_WATCHDOG_SMTP_USERNAME"
SMTP_PASSWORD_ENV = "CODEX_WATCHDOG_SMTP_PASSWORD"
SMTP_FROM_ENV = "CODEX_WATCHDOG_SMTP_FROM"
SMTP_TO_ENV = "CODEX_WATCHDOG_SMTP_TO"
SMTP_SECURITY_ENV = "CODEX_WATCHDOG_SMTP_SECURITY"
SMTP_AUTH_ENV = "CODEX_WATCHDOG_SMTP_AUTH"
OUTLOOK_CLIENT_ID_ENV = "CODEX_WATCHDOG_OUTLOOK_CLIENT_ID"
WINDOWS_MSG_ENV = "CODEX_WATCHDOG_WINDOWS_MSG"
WINDOWS_MSG_TARGET_ENV = "CODEX_WATCHDOG_WINDOWS_MSG_TARGET"
NOTIFICATION_TIMEOUT_ENV = "CODEX_WATCHDOG_NOTIFICATION_TIMEOUT_SECONDS"

_SMTP_SECURITY_VALUES = frozenset({"plain", "starttls", "ssl"})
_SMTP_AUTH_VALUES = frozenset({"password", "outlook_oauth2"})
_TRUE_VALUES = frozenset({"1", "true", "yes", "on"})
_FALSE_VALUES = frozenset({"", "0", "false", "no", "off"})
_OUTLOOK_SMTP_HOST = "smtp-mail.outlook.com"

HttpPost = Callable[[str, bytes, float], int]
SlackApiPost = Callable[[str, str, Dict[str, Any], float], Dict[str, Any]]
SmtpFactory = Callable[[str, int, float, bool], Any]
MessageRunner = Callable[[Sequence[str], float], int]
AtomicWriter = Callable[[Path, Dict[str, Any]], None]
OutlookAccessToken = Callable[[str, str, float], str]


def _notification_label_component(value: Optional[str]) -> Optional[str]:
    if not isinstance(value, str):
        return None
    candidate = value.strip()
    if not candidate or any(
        ord(character) < 32 or ord(character) == 127 for character in candidate
    ):
        return None
    return candidate


def notification_workspace_label(
    workspace_id: str, repo_root: Optional[Path], *, locality: Optional[str] = None,
) -> str:
    """Return a safe presentation label without changing durable identity."""

    fallback = _notification_label_component(workspace_id)
    if fallback is None:
        raise ValueError("workspace id must provide a safe notification fallback")
    try:
        repo_label = (
            _notification_label_component(Path(repo_root).name)
            if repo_root is not None
            else None
        )
    except (OSError, TypeError, ValueError):
        repo_label = None
    label = repo_label or fallback
    locality_label = _notification_label_component(locality)
    return f"{label} @ {locality_label}" if locality_label is not None else label


def _optional_environment_value(
    environment: Mapping[str, str], name: str
) -> Optional[str]:
    value = environment.get(name)
    if value is None:
        return None
    stripped = value.strip()
    return stripped if stripped else None


def _parse_positive_float(value: Optional[str], *, default: float, name: str) -> float:
    if value is None:
        return default
    try:
        parsed = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be a positive number") from exc
    if parsed <= 0:
        raise ValueError(f"{name} must be a positive number")
    return parsed


def _parse_port(value: Optional[str], *, default: int) -> int:
    if value is None:
        return default
    try:
        parsed = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{SMTP_PORT_ENV} must be an integer from 1 to 65535") from exc
    if not 1 <= parsed <= 65535:
        raise ValueError(f"{SMTP_PORT_ENV} must be an integer from 1 to 65535")
    return parsed


def _parse_opt_in(value: Optional[str], *, name: str) -> bool:
    if value is None:
        return False
    normalized = value.strip().lower()
    if normalized in _TRUE_VALUES:
        return True
    if normalized in _FALSE_VALUES:
        return False
    raise ValueError(f"{name} must be an explicit true or false value")


def _split_recipients(value: Optional[str]) -> Tuple[str, ...]:
    if value is None:
        return ()
    return tuple(part.strip() for part in re.split(r"[,;]", value) if part.strip())


def _split_slack_user_ids(value: Optional[str]) -> Tuple[str, ...]:
    if value is None:
        return ()
    return tuple(
        dict.fromkeys(
            part.strip() for part in re.split(r"[,;\s]", value) if part.strip()
        )
    )


def _is_canonical_uuid(value: Optional[str]) -> bool:
    if value is None:
        return False
    try:
        parsed = uuid.UUID(value)
    except (AttributeError, ValueError):
        return False
    return str(parsed) == value.lower()


@dataclass(frozen=True, repr=False)
class NotificationConfig:
    """Environment-derived transports; repr deliberately excludes all values."""

    slack_webhook_url: Optional[str] = field(default=None, repr=False)
    slack_bot_token: Optional[str] = field(default=None, repr=False)
    slack_app_token: Optional[str] = field(default=None, repr=False)
    slack_channel_id: Optional[str] = field(default=None, repr=False)
    slack_allowed_user_ids: Tuple[str, ...] = field(default=(), repr=False)
    slack_reply_mode: str = field(default="socket", repr=False)
    smtp_host: Optional[str] = field(default=None, repr=False)
    smtp_port: int = field(default=587, repr=False)
    smtp_username: Optional[str] = field(default=None, repr=False)
    smtp_password: Optional[str] = field(default=None, repr=False)
    smtp_sender: Optional[str] = field(default=None, repr=False)
    smtp_recipients: Tuple[str, ...] = field(default=(), repr=False)
    smtp_security: str = field(default="starttls", repr=False)
    smtp_auth: str = field(default="password", repr=False)
    outlook_client_id: Optional[str] = field(default=None, repr=False)
    windows_message_enabled: bool = field(default=False, repr=False)
    windows_message_target: Optional[str] = field(default=None, repr=False)
    timeout_seconds: float = field(default=10.0, repr=False)
    lark: LarkConfig = field(default_factory=LarkConfig, repr=False)
    onebot: OneBotConfig = field(default_factory=OneBotConfig, repr=False)
    interactive_transport: Optional[str] = field(default=None, repr=False)

    def __post_init__(self) -> None:
        if self.slack_reply_mode not in ("socket", "poll"):
            raise ValueError("Slack reply mode must be socket or poll")
        if self.interactive_transport is not None and self.interactive_transport not in TRANSPORTS:
            raise ValueError("interactive transport is invalid")
        if not 1 <= self.smtp_port <= 65535:
            raise ValueError("SMTP port must be from 1 to 65535")
        if self.smtp_security not in _SMTP_SECURITY_VALUES:
            raise ValueError("SMTP security must be plain, starttls, or ssl")
        if self.smtp_auth not in _SMTP_AUTH_VALUES:
            raise ValueError("SMTP auth must be password or outlook_oauth2")
        if self.timeout_seconds <= 0:
            raise ValueError("notification timeout must be positive")

    @classmethod
    def from_environment(
        cls, environment: Optional[Mapping[str, str]] = None
    ) -> "NotificationConfig":
        source = os.environ if environment is None else environment
        security = (
            _optional_environment_value(source, SMTP_SECURITY_ENV) or "starttls"
        ).lower()
        if security not in _SMTP_SECURITY_VALUES:
            raise ValueError(f"{SMTP_SECURITY_ENV} must be plain, starttls, or ssl")
        auth = (
            _optional_environment_value(source, SMTP_AUTH_ENV) or "password"
        ).lower()
        if auth not in _SMTP_AUTH_VALUES:
            raise ValueError(f"{SMTP_AUTH_ENV} must be password or outlook_oauth2")
        default_port = 465 if security == "ssl" else 587
        windows_enabled = _parse_opt_in(
            _optional_environment_value(source, WINDOWS_MSG_ENV), name=WINDOWS_MSG_ENV,
        )
        windows_target = _optional_environment_value(source, WINDOWS_MSG_TARGET_ENV)
        if windows_target is None and windows_enabled:
            windows_target = _optional_environment_value(source, "USERNAME")
        return cls(
            lark=LarkConfig.from_environment(source),
            onebot=OneBotConfig.from_environment(source),
            interactive_transport=_optional_environment_value(source, "CODEX_WATCHDOG_INTERACTIVE_TRANSPORT"),
            slack_webhook_url=_optional_environment_value(source, SLACK_WEBHOOK_ENV),
            slack_bot_token=_optional_environment_value(source, SLACK_BOT_TOKEN_ENV),
            slack_app_token=_optional_environment_value(source, SLACK_APP_TOKEN_ENV),
            slack_channel_id=_optional_environment_value(source, SLACK_CHANNEL_ID_ENV),
            slack_allowed_user_ids=_split_slack_user_ids(
                _optional_environment_value(source, SLACK_ALLOWED_USER_IDS_ENV)
            ),
            slack_reply_mode=_optional_environment_value(source, SLACK_REPLY_MODE_ENV) or "socket",
            smtp_host=_optional_environment_value(source, SMTP_HOST_ENV),
            smtp_port=_parse_port(
                _optional_environment_value(source, SMTP_PORT_ENV),
                default=default_port,
            ),
            smtp_username=_optional_environment_value(source, SMTP_USERNAME_ENV),
            smtp_password=_optional_environment_value(source, SMTP_PASSWORD_ENV),
            smtp_sender=_optional_environment_value(source, SMTP_FROM_ENV),
            smtp_recipients=_split_recipients(
                _optional_environment_value(source, SMTP_TO_ENV)
            ),
            smtp_security=security,
            smtp_auth=auth,
            outlook_client_id=_optional_environment_value(
                source, OUTLOOK_CLIENT_ID_ENV
            ),
            windows_message_enabled=windows_enabled,
            windows_message_target=windows_target,
            timeout_seconds=_parse_positive_float(
                _optional_environment_value(source, NOTIFICATION_TIMEOUT_ENV),
                default=10.0,
                name=NOTIFICATION_TIMEOUT_ENV,
            ),
        )

    @property
    def selected_interactive_transport(self) -> str:
        if self.interactive_transport is not None:
            return self.interactive_transport
        if self.onebot.present:
            if self.slack_configured:
                return "slack+onebot"
            return "lark+onebot" if self.lark.present else "onebot"
        return "lark" if self.lark.present and not self.slack_configured else "slack"

    @property
    def interactive_providers(self):
        return TRANSPORTS[self.selected_interactive_transport]

    @property
    def interactive_relay_configured(self) -> bool:
        configured = {"slack": self.slack_relay_configured, "lark": self.lark.relay_configured,
                      "onebot": self.onebot.relay_configured}
        return all(configured[provider] for provider in self.interactive_providers)

    @property
    def slack_configured(self) -> bool:
        return self.slack_webhook_url is not None or self.slack_post_configured

    @property
    def slack_post_configured(self) -> bool:
        # Bot + channel alone deliberately opts into notifications only. A
        # partially configured reply listener must still fail closed.
        if self.slack_app_token or self.slack_allowed_user_ids or self.slack_reply_mode == "poll":
            return self.slack_relay_configured
        return (
            isinstance(self.slack_bot_token, str)
            and self.slack_bot_token.startswith("xoxb-")
            and valid_slack_channel_id(self.slack_channel_id)
        )

    @property
    def slack_relay_configured(self) -> bool:
        return (
            isinstance(self.slack_bot_token, str)
            and self.slack_bot_token.startswith("xoxb-")
            and (self.slack_reply_mode == "poll" or (
                isinstance(self.slack_app_token, str) and self.slack_app_token.startswith("xapp-")))
            and valid_slack_channel_id(self.slack_channel_id)
            and bool(self.slack_allowed_user_ids)
            and all(valid_slack_user_id(value) for value in self.slack_allowed_user_ids)
        )

    @property
    def smtp_configured(self) -> bool:
        base_configured = (
            self.smtp_host is not None
            and self.smtp_sender is not None
            and bool(self.smtp_recipients)
        )
        if self.smtp_auth == "outlook_oauth2":
            return (
                base_configured
                and self.smtp_host.lower() == _OUTLOOK_SMTP_HOST
                and self.smtp_port == 587
                and self.smtp_security == "starttls"
                and self.smtp_username is not None
                and self.smtp_password is None
                and self.smtp_sender.casefold() == self.smtp_username.casefold()
                and _is_canonical_uuid(self.outlook_client_id)
            )
        credentials_complete = (self.smtp_username is None) == (
            self.smtp_password is None
        )
        return (
            base_configured and credentials_complete and self.outlook_client_id is None
        )

    @property
    def windows_message_configured(self) -> bool:
        return self.windows_message_enabled and self.windows_message_target is not None

    @property
    def configuration_issues(self) -> Tuple[str, ...]:
        issues = []
        if (self.lark.present or "lark" in self.interactive_providers) and not self.lark.configured:
            issues.append("lark_configuration_incomplete")
        if len(self.interactive_providers) > 1 and "slack" in self.interactive_providers and not self.slack_configured:
            issues.append("slack_configuration_incomplete")
        if (self.onebot.present or "onebot" in self.interactive_providers) and not self.onebot.configured:
            issues.append("onebot_configuration_incomplete")
        relay_values_present = any(
            (
                self.slack_bot_token,
                self.slack_app_token,
                self.slack_channel_id,
                self.slack_allowed_user_ids,
                self.slack_reply_mode == "poll",
            )
        )
        if relay_values_present and not self.slack_post_configured:
            issues.append("slack_relay_configuration_incomplete")
        smtp_values_present = self.smtp_auth == "outlook_oauth2" or any(
            (
                self.smtp_host,
                self.smtp_username,
                self.smtp_password,
                self.smtp_sender,
                self.smtp_recipients,
                self.outlook_client_id,
            )
        )
        if smtp_values_present and not self.smtp_configured:
            issues.append("smtp_configuration_incomplete")
        if self.windows_message_enabled and self.windows_message_target is None:
            issues.append("windows_msg_target_missing")
        return tuple(issues)

    def __repr__(self) -> str:
        return (
            "NotificationConfig("
            f"slack_configured={self.slack_configured!r}, "
            f"slack_relay_configured={self.slack_relay_configured!r}, "
            f"interactive_transport={self.selected_interactive_transport!r}, "
            f"lark_configured={self.lark.configured!r}, "
            f"smtp_configured={self.smtp_configured!r}, "
            f"windows_message_configured={self.windows_message_configured!r}, "
            f"timeout_seconds={self.timeout_seconds!r})"
        )


@dataclass(frozen=True)
class NotificationEvent:
    workspace_id: str
    event_type: str
    transition_fingerprint: str
    subject: str
    message: str
    relay_target: Optional[SlackRelayTarget] = None
    provider_filter: Optional[Tuple[str, ...]] = None
    ticket_created_at: Optional[str] = None
    source_born: Optional[float] = None
    source_thread_id: Optional[str] = None
    source_observer: bool = False
    presentation: Optional[Any] = None

    def __post_init__(self) -> None:
        if (self.relay_target is not None and
                self.relay_target.agent_kind == "google_antigravity_vscode"):
            raise ValueError("original Google GUI observer cannot advertise executable tickets")
        if type(self.source_observer) is not bool or self.source_observer and (
                self.relay_target is not None or self.source_thread_id is not None or self.provider_filter is not None):
            raise ValueError("notification observer cannot be a native relay target")
        for name in ("workspace_id", "event_type", "transition_fingerprint", "subject"):
            value = getattr(self, name)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"notification {name} must be a non-empty string")
        if not isinstance(self.message, str):
            raise ValueError("notification message must be a string")
        if self.source_born is not None:
            from .notification_context import source_time
            if source_time(self.source_born) is None:
                raise ValueError("notification original source time is invalid")
        if self.source_thread_id is not None and (
            not _is_canonical_uuid(self.source_thread_id)
            or self.relay_target is not None and self.source_thread_id.lower() != self.relay_target.thread_id.lower()
        ):
            raise ValueError("notification original source thread is invalid")
        if (
            self.relay_target is not None
            and self.relay_target.workspace_id != self.workspace_id
        ):
            raise ValueError("notification relay target workspace does not match")
        if self.provider_filter is not None and (
            self.event_type != "session_hello" or not isinstance(self.provider_filter, tuple)
            or not self.provider_filter or len(set(self.provider_filter)) != len(self.provider_filter)
            or any(value not in ("slack", "lark", "onebot") for value in self.provider_filter)
        ):
            raise ValueError("notification provider filter is reserved for activation Hello")
        if self.presentation is not None:
            from .agy_presentation import GeminiPresentation
            if not isinstance(self.presentation, GeminiPresentation) or self.source_observer:
                raise ValueError("notification presentation descriptor is invalid")
            if self.presentation.agent_kind == "agy-headless":
                if (
                    self.relay_target is None
                    or self.relay_target.agent_kind != "agy-headless"
                    or self.relay_target.thread_id != self.presentation.conversation_id
                ):
                    raise ValueError("notification presentation does not match managed relay target")
            elif self.presentation.agent_kind == "agy-external-output":
                if (
                    self.relay_target is not None
                    or self.source_thread_id != self.presentation.conversation_id
                ):
                    raise ValueError("notification external presentation cannot carry a managed relay target")

    def dedupe_key(self) -> str:
        stable = json.dumps(
            {"event_type": self.event_type, "workspace_id": self.workspace_id,},
            sort_keys=True,
            separators=(",", ":"),
        )
        return sha256_text(stable)

    def event_fingerprint(self) -> str:
        stable = json.dumps(
            {
                "event_type": self.event_type,
                "transition_fingerprint": self.transition_fingerprint,
                "workspace_id": self.workspace_id,
            },
            sort_keys=True,
            separators=(",", ":"),
        )
        return sha256_text(stable)


@dataclass(frozen=True)
class NotificationResult:
    status: str
    channel: Optional[str]
    event_fingerprint: str
    duplicate: bool
    attempted_channels: Tuple[str, ...]
    configuration_issues: Tuple[str, ...]
    state_path: Path
    state_persisted: bool
    error_sha256: Optional[str] = None
    provider_outcomes: Optional[Dict[str, str]] = None

    def to_dict(self) -> Dict[str, Any]:
        result = {
            "status": self.status,
            "channel": self.channel,
            "event_fingerprint": self.event_fingerprint,
            "duplicate": self.duplicate,
            "attempted_channels": list(self.attempted_channels),
            "configuration_issues": list(self.configuration_issues),
            "state_path": str(self.state_path),
            "state_persisted": self.state_persisted,
            "error_sha256": self.error_sha256,
        }
        if self.provider_outcomes is not None:
            result["provider_outcomes"] = dict(self.provider_outcomes)
        return result


@dataclass(frozen=True)
class _DeliveryResult:
    status: str
    channel: str
    attempted_channels: Tuple[str, ...]
    error_sha256: Optional[str]
    provider_outcomes: Optional[Dict[str, str]] = None


def _default_http_post(url: str, payload: bytes, timeout: float) -> int:
    request = urllib.request.Request(
        url,
        data=payload,
        headers={"Content-Type": "application/json; charset=utf-8"},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return int(response.getcode())


def _default_slack_api_post(
    token: str, method: str, payload: Dict[str, Any], timeout: float
) -> Dict[str, Any]:
    request = urllib.request.Request(
        f"https://slack.com/api/{method}",
        data=json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode(
            "utf-8"
        ),
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json; charset=utf-8",
        },
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        status = int(response.getcode())
        body = response.read()
    if not 200 <= status < 300:
        raise RuntimeError("Slack API returned a non-success HTTP status")
    try:
        result = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RuntimeError("Slack API returned malformed JSON") from exc
    if not isinstance(result, dict) or result.get("ok") is not True:
        error = result.get("error") if isinstance(result, dict) else None
        safe_error = (
            error if isinstance(error, str) and len(error) <= 100 else "unknown"
        )
        raise RuntimeError(f"Slack API rejected chat.postMessage: {safe_error}")
    return result


def _default_smtp_factory(host: str, port: int, timeout: float, use_ssl: bool) -> Any:
    smtp_type = smtplib.SMTP_SSL if use_ssl else smtplib.SMTP
    return smtp_type(host=host, port=port, timeout=timeout)


def _default_outlook_access_token(
    client_id: str, username: str, timeout_seconds: float
) -> str:
    from .outlook_oauth import OutlookOAuthTokenProvider

    return OutlookOAuthTokenProvider(
        client_id=client_id, username=username, timeout_seconds=timeout_seconds,
    ).get_access_token()


def _default_message_runner(argv: Sequence[str], timeout: float) -> int:
    completed = subprocess.run(
        list(argv),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        shell=False,
        timeout=timeout,
        check=False,
    )
    return int(completed.returncode)


class EnvironmentNotifier:
    """Deliver transition notifications and atomically suppress exact repeats."""

    def __init__(
        self,
        runtime: Path,
        config: Optional[NotificationConfig] = None,
        *,
        environment: Optional[Mapping[str, str]] = None,
        http_post: Optional[HttpPost] = None,
        slack_api_post: Optional[SlackApiPost] = None,
        smtp_factory: Optional[SmtpFactory] = None,
        outlook_access_token: Optional[OutlookAccessToken] = None,
        message_runner: Optional[MessageRunner] = None,
        atomic_writer: Optional[AtomicWriter] = None,
        slack_thread_store: Optional[SlackThreadStore] = None,
        lark_api: Any = None,
        lark_thread_store: Any = None,
        onebot_api: Any = None,
        onebot_thread_store: Any = None,
        clock: Optional[Callable[[], float]] = None,
    ) -> None:
        if config is not None and environment is not None:
            raise ValueError("provide notification config or environment, not both")
        self.runtime = Path(runtime)
        from datetime import datetime, timezone
        self.clock = clock if clock is not None else lambda: datetime.now(timezone.utc).timestamp()
        self.config = (
            config
            if config is not None
            else NotificationConfig.from_environment(environment)
        )
        self.http_post = http_post if http_post is not None else _default_http_post
        self.slack_api_post = (
            slack_api_post if slack_api_post is not None else _default_slack_api_post
        )
        self.smtp_factory = (
            smtp_factory if smtp_factory is not None else _default_smtp_factory
        )
        self.outlook_access_token = (
            outlook_access_token
            if outlook_access_token is not None
            else _default_outlook_access_token
        )
        self.message_runner = (
            message_runner if message_runner is not None else _default_message_runner
        )
        self.atomic_writer = (
            atomic_writer
            if atomic_writer is not None
            else InstructionStore._atomic_json
        )
        self.state_path = self.runtime / "notifications" / "last-events.json"
        self.lock_path = self.runtime / "locks" / "notifications.lock"
        self.slack_thread_store = (
            slack_thread_store
            if slack_thread_store is not None
            else SlackThreadStore(runtime)
        )
        if slack_thread_store is None and self.config.slack_reply_mode == "poll":
            from .slack_poll import SlackPollingThreadStore
            self.slack_thread_store = SlackPollingThreadStore(runtime)
        self.lark_api = lark_api
        self.lark_thread_store = lark_thread_store or (
            LarkThreadStore(runtime, self.config.lark.scope) if self.config.lark.configured else None)
        self.onebot_api = onebot_api
        self.onebot_thread_store = onebot_thread_store or (
            OneBotThreadStore(runtime, self.config.onebot.scope) if self.config.onebot.configured else None)

    @property
    def relay_thread_store(self):
        from .relay import CombinedThreadStores
        stores = {"slack": self.slack_thread_store, "lark": self.lark_thread_store,
                  "onebot": self.onebot_thread_store}
        selected = [stores[provider] for provider in self.config.interactive_providers]
        return selected[0] if len(selected) == 1 else CombinedThreadStores(*selected)

    def notify(self, event: NotificationEvent) -> NotificationResult:
        from .notification_senders import sender_fence
        authority = getattr(self, "relay_authority", None)
        if authority is not None:
            with authority.guard():
                with current_effect("notification"), sender_fence(authority.runtime):
                    return self._guarded_notify(event)
        runtime = getattr(self, "relay_runtime", self.runtime)
        with current_effect("notification"), sender_fence(runtime):
            return self._guarded_notify(event)

    @contextmanager
    def _notification_locks(self, runtime):
        from contextlib import ExitStack
        from .notification_senders import sender_fence
        with sender_fence(runtime), ExitStack() as locks:
            locks.enter_context(FileLock(self.lock_path))
            selected_lock = Path(runtime) / 'locks/notifications.lock'
            if self.lock_path.absolute() != selected_lock.absolute():
                locks.enter_context(FileLock(selected_lock))
            yield

    def _prepare_fresh_entry(self, event, runtime):
        context = self.receipt_context(event)
        if context is not None or event.source_observer:
            from .notification_fresh_entry import ensure_fresh_notification_entry
            ensure_fresh_notification_entry(runtime, context, clock=self.clock)
        return context

    def prepare_notification_entry(self, event):
        """Provision before a control-attempt lease creates notification state.

        This performs no effect claim or send. The actual attempt/control and
        provider reservations still precede the normal notifier's one attempt.
        """
        from contextlib import nullcontext
        from .notification_senders import sender_fence
        authority = getattr(self, "relay_authority", None)
        with authority.guard() if authority is not None else nullcontext():
            runtime = getattr(self, "relay_runtime", self.runtime)
            with current_effect("notification"), sender_fence(
                    authority.runtime if authority is not None else runtime):
                with self._notification_locks(runtime):
                    self._prepare_fresh_entry(event, runtime)

    def maintenance(self, *, current_scopes):
        from contextlib import nullcontext
        from .notification_state import CurrentNotificationState
        authority = getattr(self, "relay_authority", None)
        from .notification_senders import sender_fence
        with authority.guard() if authority is not None else nullcontext():
            runtime = getattr(self, "relay_runtime", self.runtime)
            current = getattr(self, "_notification_current_state", None)
            if current is None or current.root.parent.parent != Path(runtime).resolve():
                current = self._notification_current_state = CurrentNotificationState(runtime, writer=self.atomic_writer, clock=self.clock)
            with sender_fence(authority.runtime if authority is not None else runtime), FileLock(self.lock_path):
                return current.cleanup(current_scopes=current_scopes)

    def prepare_retention(self, *, scopes, current_keys, contexts, current_pins, old_sender_fence):
        """Explicit cold entry after real old-sender quiescence, never a tick.

        The trusted caller supplies this selected runtime's complete current
        projection and exclusion of ALL old notification senders/subprocesses.
        The callback verifies/retains that exclusion; it must not stop processes
        or hold notifications.lock here. Partial cold failure needs explicit
        forward recovery before activating a sender; this never restarts one.
        """
        from contextlib import nullcontext
        from .notification_root_retention import prepare_notification_root
        from .notification_senders import sender_fence
        authority = getattr(self, "relay_authority", None)
        with authority.guard() if authority is not None else nullcontext():
            runtime = (authority.notification_runtime if authority is not None
                       else getattr(self, "relay_runtime", self.runtime))
            with current_effect("notification"), sender_fence(
                    authority.runtime if authority is not None else runtime):
                return prepare_notification_root(runtime, scopes=scopes, current_keys=current_keys,
                    contexts=contexts, current_pins=current_pins, sender_fence=old_sender_fence,
                    clock=self.clock)

    def maintain_observers(self, workspace_ids):
        """Enroll only current unbound observers in already prepared families."""
        from contextlib import nullcontext
        from .notification_context import observer_scope
        from .notification_receipts import maintain_observer_receipts
        from .notification_senders import sender_fence
        scopes = tuple((subject, scope, provider)
            for workspace in workspace_ids
            for subject, scope in (observer_scope(workspace),)
            for provider in ("slack", "lark", "smtp", "windows_msg"))
        authority = getattr(self, "relay_authority", None)
        with authority.guard() if authority is not None else nullcontext():
            runtime = getattr(self, "relay_runtime", self.runtime)
            with current_effect("notification"), sender_fence(
                    authority.runtime if authority is not None else runtime), FileLock(self.lock_path):
                return maintain_observer_receipts(runtime, scopes=scopes, sender_fence=nullcontext,
                                                  clock=self.clock)

    def _guarded_notify(self, event: NotificationEvent) -> NotificationResult:
        from .notification_state import CurrentNotificationState
        fingerprint = event.event_fingerprint()
        key = event.dedupe_key()
        runtime = getattr(self, "relay_runtime", self.runtime)
        current = getattr(self, "_notification_current_state", None)
        if current is None or current.root.parent.parent != Path(runtime).resolve():
            current = self._notification_current_state = CurrentNotificationState(runtime, writer=self.atomic_writer, clock=self.clock)
        state_path = current.path(key)
        # Portable notification storage can differ from the authority/controller.
        # Retain the outer authority fence and lock the selected namespace too.
        with self._notification_locks(runtime):
            try:
                receipt_context = self._prepare_fresh_entry(event, runtime)
                from .notification_root_retention import source_eligible
                eligible = source_eligible(runtime, event.source_born)
                if (receipt_context is not None and event.provider_filter is not None
                        and eligible is None):
                    # Activation has its own journal rather than finite delivery
                    # adapters. It cannot bypass a pending/offline root upgrade.
                    raise ValueError('notification_activation_explicit_preparation_required')
                imported = eligible is False
                if (eligible is None and receipt_context is None
                        and getattr(self, "relay_runtime", None) is not None):
                    from .relay_notification_migration import previous_notification
                    imported = previous_notification(self.relay_runtime, fingerprint)
                claimed = False if imported else current.claim(key, fingerprint, scope=event.workspace_id)
            except Exception as exc:
                # A failed durable claim loses only this action. There is no
                # unfenced provider attempt and unrelated keys keep progressing.
                return NotificationResult(
                    status="state_error", channel=None, event_fingerprint=fingerprint,
                    duplicate=False, attempted_channels=(),
                    configuration_issues=self.config.configuration_issues,
                    state_path=state_path, state_persisted=False,
                    error_sha256=self._error_digest("state_claim_failed", exc),
                )
            if not claimed:
                return NotificationResult(
                    status="suppressed", channel=None, event_fingerprint=fingerprint,
                    duplicate=True, attempted_channels=(),
                    configuration_issues=self.config.configuration_issues,
                    state_path=state_path, state_persisted=True,
                )
            from dataclasses import replace
            from datetime import datetime, timezone
            event = replace(event, ticket_created_at=datetime.fromtimestamp(
                current.claim_time(key,fingerprint),timezone.utc).isoformat().replace('+00:00','Z'))
            # Eligibility ended durably above, before any provider API call.
            # A crash, failed HTTP response or absent receipt cannot retry it.
            delivery = self._deliver(event)
            errors = [delivery.error_sha256] if delivery.error_sha256 is not None else []
            status = delivery.status
            try:
                current.finish(key, fingerprint, sent=status != "delivery_failed")
            except Exception as exc:
                errors.append(self._error_digest("state_write_failed", exc))
                # The independent ledger already ended automatic eligibility.
                # Preserve actual provider truth when optional cache finish fails.
            return NotificationResult(
                status=status, channel=delivery.channel, event_fingerprint=fingerprint,
                duplicate=False, attempted_channels=delivery.attempted_channels,
                configuration_issues=self.config.configuration_issues,
                state_path=state_path, state_persisted=True,
                error_sha256=self._combine_error_digests(tuple(errors)),
                provider_outcomes=delivery.provider_outcomes,
            )

    def _deliver(self, event: NotificationEvent) -> _DeliveryResult:
        if event.provider_filter is not None:
            return self._deliver_activation(event)
        attempts = []
        failures = []
        outcomes = None

        managed_headless = event.relay_target is not None and event.relay_target.agent_kind == 'agy-headless'
        protected = (managed_headless or len(self.config.interactive_providers) > 1
                     or getattr(self, "relay_runtime", None) is not None
                     or "slack" in self.config.interactive_providers and self.config.slack_configured
                     or "lark" in self.config.interactive_providers and self.config.lark.configured)
        if protected:
            delivery = self._deliver_both(event)
            # Preserve SMTP/desktop fallback when neither messaging provider
            # delivered. A partial send remains visibly failed, not all-sent.
            if delivery.channel != "local_audit" or managed_headless:
                return delivery
            attempts.extend(delivery.attempted_channels)
            outcomes = delivery.provider_outcomes
            if delivery.error_sha256:
                failures.append(delivery.error_sha256)

        if not protected and self.config.selected_interactive_transport == "lark" and self.config.lark.configured:
            attempts.append("lark")
            try:
                self._send_lark(event)
            except Exception as exc:
                failures.append(self._error_digest("lark_failed", exc))
            else:
                return _DeliveryResult("sent", "lark", tuple(attempts), None)

        if not protected and self.config.selected_interactive_transport == "slack" and self.config.slack_configured:
            attempts.append("slack")
            try:
                self._send_slack(event)
            except Exception as exc:
                failures.append(self._error_digest("slack_failed", exc))
            else:
                return _DeliveryResult("sent", "slack", tuple(attempts), None)

        if not protected and self.config.selected_interactive_transport == "onebot" and self.config.onebot.configured:
            attempts.append("onebot")
            try:
                self._send_onebot(event)
            except Exception as exc:
                failures.append(self._error_digest("onebot_failed", exc))
            else:
                return _DeliveryResult("sent", "onebot", tuple(attempts), None)

        if self.config.smtp_configured:
            status, attempted, error = self._attempt_fallback(event, "smtp")
            attempts.extend(attempted)
            if error is not None:
                failures.append(error)
            if status == "sent":
                status = "sent_fallback" if failures else "sent"
                return _DeliveryResult(
                    status,
                    "smtp",
                    tuple(attempts),
                    self._combine_error_digests(tuple(failures)),
                    outcomes,
                )

        if self.config.windows_message_configured:
            status, attempted, error = self._attempt_fallback(event, "windows_msg")
            attempts.extend(attempted)
            if error is not None:
                failures.append(error)
            if status == "sent":
                status = "sent_fallback" if failures else "sent"
                return _DeliveryResult(
                    status,
                    "windows_msg",
                    tuple(attempts),
                    self._combine_error_digests(tuple(failures)),
                    outcomes,
                )

        if not attempts and not failures:
            return _DeliveryResult("audit_only", "local_audit", (), None, outcomes)
        return _DeliveryResult(
            "delivery_failed",
            "local_audit",
            tuple(attempts),
            self._combine_error_digests(tuple(failures)),
            outcomes,
        )

    def _deliver_activation(self, event: NotificationEvent) -> _DeliveryResult:
        """Only scopes whose durable generation claim was admitted by lifecycle.

        No fallback route/provider is invented for a Hello. A failed provider
        cannot retry or stall another independently claimed provider.
        """
        attempts, sent, failures, outcomes = [], [], [], {}
        configured = {"slack": self.config.slack_relay_configured,
                      "lark": self.config.lark.relay_configured,
                      "onebot": self.config.onebot.relay_configured}
        methods = {"slack": self._send_slack, "lark": self._send_lark,
                   "onebot": self._send_onebot}
        for provider in event.provider_filter or ():
            if not configured[provider]:
                outcomes[provider] = "failed"
                continue
            attempts.append(provider)
            try:
                methods[provider](event)
            except Exception as exc:
                outcomes[provider] = "uncertain"
                failures.append(self._error_digest(provider + "_hello_failed", exc))
            else:
                outcomes[provider] = "sent"
                sent.append(provider)
        return _DeliveryResult("sent" if len(sent) == len(event.provider_filter or ()) else "delivery_failed",
                               "+".join(sent) or "local_audit", tuple(attempts),
                               self._combine_error_digests(tuple(failures)), outcomes)

    def _deliver_both(self, event: NotificationEvent) -> _DeliveryResult:
        try:
            context = self.receipt_context(event)
            with DualDeliveryReceipts(getattr(self, "relay_runtime", self.runtime),
                                      atomic_writer=self.atomic_writer,
                                      receipt_context=context, clock=self.clock,
                                      require_finite=event.source_observer or context is not None,
                                      current_key=event.dedupe_key()) as receipts:
                if event.source_observer and receipts.finite is None:
                    raise ValueError("notification_observer_explicit_preparation_required")
                return self._deliver_with_receipts(event, receipts, context=context if receipts.finite is not None else None)
        except Exception:
            # Drop only effects whose durable claim store is unavailable.
            # OneBot has its own journal; independent fallback claims can also
            # proceed. A receipt failure never makes Slack/Feishu retryable.
            return self._deliver_with_receipts(event, None)

    def _fallback_identity(self, event, provider):
        if provider == "smtp":
            target = (self.config.smtp_host, self.config.smtp_port, self.config.smtp_sender,
                      self.config.smtp_recipients)
        else:
            target = (self.config.windows_message_target,)
        target_sha256 = sha256_text(json.dumps(target, sort_keys=True, separators=(",", ":")))
        payload_sha256 = sha256_text(json.dumps((event.subject, event.message),
            ensure_ascii=False, separators=(",", ":")))
        return dict(target_sha256=target_sha256, payload_sha256=payload_sha256)

    def receipt_context(self, event):
        from .notification_context import receipt_context
        # An absent producer context must not trigger even optional route reads.
        if event.source_born is None or (event.relay_target is None and event.source_thread_id is None
                                         and not event.source_observer):
            return None
        identities = {}
        for provider in self.config.interactive_providers:
            try:
                if provider == "slack" and self.config.slack_configured:
                    identities[provider] = self._slack_message(event)[3]
                elif provider == "lark" and self.config.lark.configured:
                    identities[provider] = self._lark_message(event)[4]
            except Exception:
                # Unknown exact routing drops this provider's current action;
                # it must not stop another independently verified provider.
                continue
        for provider, configured in (("smtp", self.config.smtp_configured),
                                     ("windows_msg", self.config.windows_message_configured)):
            if configured:
                identities[provider] = self._fallback_identity(event, provider)
        return receipt_context(event, identities)

    def _attempt_fallback(self, event, provider):
        send = self._send_smtp if provider == "smtp" else self._send_windows_message
        identity = self._fallback_identity(event, provider)
        target_sha256, payload_sha256 = identity["target_sha256"], identity["payload_sha256"]
        attempted = ()
        try:
            context = self.receipt_context(event)
            with FallbackDeliveryReceipts(getattr(self, "relay_runtime", self.runtime),
                                          receipt_context=context, clock=self.clock,
                                          require_finite=event.source_observer or context is not None,
                                          current_key=event.dedupe_key()) as receipts:
                if event.source_observer and receipts.finite is None:
                    raise ValueError("notification_observer_explicit_preparation_required")
                previous = receipts.claim(event.event_fingerprint(), provider, target_sha256, payload_sha256)
                if previous == "sent":
                    return "sent", (), None
                if previous == "uncertain":
                    return "uncertain", (), sha256_text(provider + "_delivery_unconfirmed")
                attempted = (provider,)
                from .notification_context import verify_identity
                current_identity = self._fallback_identity(event, provider)
                verify_identity(identity, current_identity["target_sha256"], current_identity["payload_sha256"])
                send(event)
                receipts.confirm_sent(event.event_fingerprint(), provider)
                return "sent", attempted, None
        except Exception as error:
            return "uncertain", attempted, self._error_digest(provider + "_failed", error)

    def _deliver_with_receipts(self, event, receipts, *, context=None):
        fingerprint = event.event_fingerprint()
        try:
            receipt = receipts.get(fingerprint) if receipts is not None else None
        except Exception:
            receipt = None
        delivered, failures, attempts = [], [], []
        outcomes = {}
        configuration = {"slack": self.config.slack_configured, "lark": self.config.lark.configured,
                         "onebot": self.config.onebot.configured}
        providers = (('slack',) if event.relay_target is not None and event.relay_target.agent_kind == 'agy-headless'
                     else self.config.interactive_providers)
        for provider in providers:
            configured = configuration[provider]
            if provider == "onebot":
                # OneBot's own journal fences its sends separately from the
                # indexed Slack/Feishu receipts and their complete-export rollback.
                attempts.append(provider)
                try:
                    self._send_onebot(event)
                except Exception as error:
                    outcomes[provider] = "uncertain"
                    failures.append(self._error_digest("onebot_failed", error))
                else:
                    outcomes[provider] = "sent"
                    delivered.append(provider)
                continue
            if receipt is None:
                outcomes[provider] = "failed"
                failures.append(sha256_text(provider + "_receipt_unavailable"))
                continue
            if receipt.get(provider) == "sent":
                outcomes[provider] = "sent"
                delivered.append(provider)
                continue
            if receipt.get(provider) == "uncertain":
                outcomes[provider] = "uncertain"
                failures.append(sha256_text(provider + "_delivery_unconfirmed"))
                continue
            if not configured:
                outcomes[provider] = "failed"
                failures.append(sha256_text(provider + "_configuration_incomplete"))
                continue
            # Commit before sending. A timeout/crash/failed confirmation keeps
            # the indexed uncertain claim and never causes automatic replay.
            try:
                claimed = receipts.claim(fingerprint, provider)
            except Exception as error:
                outcomes[provider] = "failed"
                failures.append(self._error_digest(provider + "_claim_failed", error))
                continue
            if not claimed:
                outcomes[provider] = "uncertain"
                failures.append(sha256_text(provider + "_receipt_changed"))
                continue
            attempts.append(provider)
            try:
                send = self._send_slack if provider == "slack" else self._send_lark
                if context is None:
                    send(event)
                else:
                    send(event, expected_identity=context["providers"][provider])
            except Exception as error:
                outcomes[provider] = "uncertain"
                failures.append(self._error_digest(provider + "_failed", error))
                continue
            try:
                receipts.confirm_sent(fingerprint, provider)
            except Exception as error:
                outcomes[provider] = "uncertain"
                failures.append(self._error_digest(provider + "_confirmation_failed", error))
                continue
            outcomes[provider] = "sent"
            delivered.append(provider)
        return _DeliveryResult(
            "sent" if len(delivered) == len(providers) else "delivery_failed",
            "+".join(delivered) or "local_audit", tuple(attempts),
            self._combine_error_digests(tuple(failures)), outcomes)

    def _slack_message(self, event):
        if (event.relay_target is not None and event.relay_target.agent_kind == 'agy-headless'
                and (not self.config.slack_post_configured or not self.config.slack_relay_configured)):
            raise ValueError('headless_authenticated_slack_route_required')
        try:
            machine = _notification_label_component(socket.gethostname()) or "unknown"
        except OSError:
            machine = "unknown"
        context = f"Machine: {escape(machine, quote=False)}"
        if event.relay_target is not None and event.relay_target.execution_locality == "remote_ssh":
            remote = (event.relay_target.remote_authority or "unknown").removeprefix("ssh-remote+")
            context = (f"Thread location (SSH): {escape(remote, quote=False)}\n"
                       f"WatchDog machine: {escape(machine, quote=False)}")
        text = f"{event.subject.strip()}\n{context}\n{event.message}"
        if self.config.slack_post_configured:
            assert self.config.slack_bot_token is not None
            assert self.config.slack_channel_id is not None
            relay_target = event.relay_target if self.config.slack_relay_configured else None
            relay_text = text
            if relay_target is not None:
                agent_label = ('Antigravity headless conversation' if relay_target.agent_kind == 'agy-headless'
                               else 'Codex thread')
                relay_text += (
                    "\n\n_Reply in this Slack thread to send text to this exact "
                    "existing " + agent_label + "._"
                )
            bound_channel: Optional[str] = None
            if relay_target is not None:
                from .session_routes import SessionRoutes
                routes = SessionRoutes(
                    self.slack_thread_store,
                    provider="slack",
                    scope=self.config.slack_channel_id,
                )
                bound_channel = routes.destination(relay_target)
            if (event.relay_target is not None and event.relay_target.agent_kind == 'agy-headless'
                    and (relay_target is None or not bound_channel)):
                raise ValueError('headless_authorized_destination_required')
            target_channel = bound_channel or self.config.slack_channel_id
            if event.relay_target is not None and event.relay_target.agent_kind == 'agy-headless':
                from .agy_presentation import format_gemini_slack_text, identity_header
                pres = event.presentation
                header = identity_header(
                    self.runtime,
                    event.relay_target,
                    mapped=bool(bound_channel and relay_target is not None),
                    model=pres.model if pres is not None else None,
                    effort=pres.effort if pres is not None else None,
                )
                relay_text = format_gemini_slack_text(
                    event.subject,
                    header,
                    event.message,
                    reply_routed=relay_target is not None,
                    show_outbound_notice=False,
                )
            elif (
                event.relay_target is None
                and event.presentation is not None
                and event.presentation.agent_kind == 'agy-external-output'
            ):
                from .agy_presentation import external_identity_header, format_gemini_slack_text
                pres = event.presentation
                header = external_identity_header(
                    self.runtime,
                    event.workspace_id,
                    pres.conversation_id,
                    model=pres.model,
                    effort=pres.effort,
                    expected_channel=target_channel,
                    mapped=True,
                )
                relay_text = format_gemini_slack_text(
                    event.subject,
                    header,
                    event.message,
                    reply_routed=False,
                    show_outbound_notice=True,
                )
            payload = {"channel": target_channel, "text": relay_text,
                       "unfurl_links": False, "unfurl_media": False}
        else:
            relay_target = None
            target_channel = None
            if event.relay_target is not None and event.relay_target.agent_kind == 'agy-headless':
                from .agy_presentation import format_gemini_slack_text, identity_header
                pres = event.presentation
                header = identity_header(
                    self.runtime,
                    event.relay_target,
                    model=pres.model if pres is not None else None,
                    effort=pres.effort if pres is not None else None,
                )
                text = format_gemini_slack_text(
                    event.subject, header, event.message, reply_routed=False, show_outbound_notice=False
                )
            elif (
                event.relay_target is None
                and event.presentation is not None
                and event.presentation.agent_kind == 'agy-external-output'
            ):
                from .agy_presentation import external_identity_header, format_gemini_slack_text
                pres = event.presentation
                header = external_identity_header(
                    self.runtime,
                    event.workspace_id,
                    pres.conversation_id,
                    model=pres.model,
                    effort=pres.effort,
                    expected_channel=None,
                    mapped=False,
                )
                text = format_gemini_slack_text(
                    event.subject, header, event.message, reply_routed=False, show_outbound_notice=True
                )
            payload = {"text": text}
        from .notification_context import identity_hash
        identity = dict(target_sha256=identity_hash(dict(provider="slack", channel=target_channel,
            webhook_sha256=sha256_text(self.config.slack_webhook_url) if target_channel is None else None,
            target=relay_target.to_dict() if relay_target is not None else None)),
            payload_sha256=identity_hash(payload))
        return target_channel, relay_target, payload, identity

    def _send_slack(self, event: NotificationEvent, *, expected_identity=None) -> None:
        if event.source_observer and expected_identity is None:
            raise ValueError("notification_observer_current_identity_required")
        channel, relay_target, payload, identity = self._slack_message(event)
        from .notification_context import verify_identity
        verify_identity(expected_identity, identity["target_sha256"], identity["payload_sha256"])
        if self.config.slack_post_configured:
            # An API exception may follow a successful external send. Keep its
            # uncertain claim; never make a second Slack webhook attempt.
            result = self.slack_api_post(
                self.config.slack_bot_token,
                "chat.postMessage",
                payload,
                self.config.timeout_seconds,
            )
            channel_id = result.get("channel")
            thread_ts = result.get("ts")
            if (
                channel_id != channel
                or not valid_slack_channel_id(channel_id)
                or not valid_slack_timestamp(thread_ts)
            ):
                raise RuntimeError(
                    "Slack chat.postMessage response identity is invalid"
                )
            if relay_target is not None:
                self.slack_thread_store.record_thread(
                    channel_id,
                    thread_ts,
                    relay_target,
                    event.event_fingerprint(),
                    created_at=event.ticket_created_at,
                )
            return
        assert self.config.slack_webhook_url is not None
        self._send_slack_webhook(payload["text"])

    def _lark_message(self, event):
        target = event.relay_target if self.config.lark.relay_configured else None
        try:
            machine = _notification_label_component(socket.gethostname()) or "unknown"
        except OSError:
            machine = "unknown"
        context = f"Machine: {machine}"
        if target is not None and target.execution_locality == "remote_ssh":
            remote = (target.remote_authority or "unknown").removeprefix("ssh-remote+")
            context = f"Thread location (SSH): {remote}\nWatchDog machine: {machine}"
        text = f"{event.subject.strip()}\n{context}\n{event.message}"
        if target is not None:
            text += "\n\nReply in thread on this message to send text to this exact existing Codex thread."
        bound_destination = None
        if event.relay_target is not None:
            from .session_routes import SessionRoutes
            routes = SessionRoutes(self.lark_thread_store, provider="lark", scope=self.config.lark.scope)
            bound_destination = routes.destination(event.relay_target.thread_id)
        resolved_destination = bound_destination or self.config.lark.chat_id
        payload_digest = sha256_text(json.dumps(
            [text, resolved_destination, target.to_dict() if target else None],
            ensure_ascii=False, sort_keys=True, separators=(",", ":")))
        from .notification_context import identity_hash
        identity = dict(target_sha256=identity_hash(dict(provider="lark", scope=self.config.lark.scope,
            destination=resolved_destination, target=target.to_dict() if target is not None else None)),
            payload_sha256=payload_digest)
        return text, resolved_destination, bound_destination, target, identity

    def _send_lark(self, event: NotificationEvent, *, expected_identity=None) -> None:
        if event.source_observer and expected_identity is None:
            raise ValueError("notification_observer_current_identity_required")
        text, resolved_destination, bound_destination, target, identity = self._lark_message(event)
        from .notification_context import verify_identity
        verify_identity(expected_identity, identity["target_sha256"], identity["payload_sha256"])
        fingerprint = event.event_fingerprint()
        payload_digest = identity["payload_sha256"]
        store = self.lark_thread_store
        if not event.source_observer and store.prepare_notification(fingerprint, payload_digest,
                created_at=event.ticket_created_at, thread_id=target.thread_id if target is not None else None) is not None:
            return
        api = self.lark_api or LarkApi(self.config.lark, self.config.timeout_seconds)
        if bound_destination is not None:
            result = api.send(text, fingerprint, destination=bound_destination)
        else:
            result = api.send(text, fingerprint)
        if result.get("chat_id") != resolved_destination:
            raise RuntimeError("lark_response_destination_mismatch")
        if not event.source_observer:
            store.finish_notification(fingerprint, result["chat_id"], result["message_id"], target)

    def _send_onebot(self, event: NotificationEvent) -> None:
        if event.source_observer:
            raise ValueError("notification_observer_provider_not_prepared")
        config = self.config.onebot
        if not config.configured:
            raise RuntimeError("onebot_configuration_incomplete")
        target = event.relay_target if config.relay_configured else None
        try:
            machine = _notification_label_component(socket.gethostname()) or "unknown"
        except OSError:
            machine = "unknown"
        context = f"Machine: {machine}"
        if target is not None and target.execution_locality == "remote_ssh":
            remote = (target.remote_authority or "unknown").removeprefix("ssh-remote+")
            context = f"Thread location (SSH): {remote}\nWatchDog machine: {machine}"
        text = f"{event.subject.strip()}\n{context}\n{event.message}"
        if target is not None:
            text += "\n\nQuote/reply to this message to send text to this exact existing Codex thread."
        fingerprint = event.event_fingerprint()
        bound_destination = None
        if event.relay_target is not None:
            from .session_routes import SessionRoutes
            routes = SessionRoutes(self.onebot_thread_store, provider="onebot", scope=config.scope)
            bound_destination = routes.destination(event.relay_target.thread_id)
        resolved_destination = bound_destination or config.destination
        payload_digest = sha256_text(json.dumps(
            [text, resolved_destination, target.to_dict() if target else None],
            ensure_ascii=False, sort_keys=True, separators=(",", ":")))
        store = self.onebot_thread_store
        if store.prepare_notification(fingerprint, payload_digest,
                created_at=event.ticket_created_at, thread_id=target.thread_id if target is not None else None) is not None:
            return
        api = self.onebot_api or OneBotApi(config, self.config.timeout_seconds)
        if bound_destination is not None:
            result = api.send(text, fingerprint, destination=bound_destination)
        else:
            result = api.send(text, fingerprint)
        if result.get("chat_id") != resolved_destination:
            raise RuntimeError("onebot_response_destination_mismatch")
        store.finish_notification(fingerprint, result["chat_id"], result["message_id"], target)

    def _send_slack_webhook(self, text: str) -> None:
        assert self.config.slack_webhook_url is not None
        payload = json.dumps(
            {"text": text}, ensure_ascii=False, separators=(",", ":"),
        ).encode("utf-8")
        status = self.http_post(
            self.config.slack_webhook_url, payload, self.config.timeout_seconds
        )
        if not 200 <= status < 300:
            raise RuntimeError("Slack webhook returned a non-success status")

    def _send_smtp(self, event: NotificationEvent) -> None:
        assert self.config.smtp_host is not None
        assert self.config.smtp_sender is not None
        message = EmailMessage()
        message["Subject"] = self._email_subject(event.subject)
        message["From"] = self.config.smtp_sender
        message["To"] = ", ".join(self.config.smtp_recipients)
        message.set_content(event.message)

        client = self.smtp_factory(
            self.config.smtp_host,
            self.config.smtp_port,
            self.config.timeout_seconds,
            self.config.smtp_security == "ssl",
        )
        try:
            if self.config.smtp_security == "starttls":
                client.ehlo()
                client.starttls(context=ssl.create_default_context())
                client.ehlo()
            if self.config.smtp_auth == "outlook_oauth2":
                assert self.config.smtp_username is not None
                assert self.config.outlook_client_id is not None
                access_token = self.outlook_access_token(
                    self.config.outlook_client_id,
                    self.config.smtp_username,
                    self.config.timeout_seconds,
                )
                if not isinstance(access_token, str) or not access_token:
                    raise RuntimeError("Outlook OAuth access token is unavailable")
                auth_string = (
                    f"user={self.config.smtp_username}\x01"
                    f"auth=Bearer {access_token}\x01\x01"
                )
                client.auth("XOAUTH2", lambda _challenge=None: auth_string)
            elif self.config.smtp_username is not None:
                assert self.config.smtp_password is not None
                client.login(self.config.smtp_username, self.config.smtp_password)
            refused = client.send_message(message)
            if refused:
                raise RuntimeError("SMTP refused one or more recipients")
        finally:
            try:
                client.quit()
            except Exception:
                pass

    def _send_windows_message(self, event: NotificationEvent) -> None:
        assert self.config.windows_message_target is not None
        argv = (
            r"C:\Windows\System32\msg.exe",
            self.config.windows_message_target,
            "/TIME:60",
            f"{event.subject.strip()}\n{event.message}",
        )
        return_code = self.message_runner(argv, self.config.timeout_seconds)
        if return_code != 0:
            raise RuntimeError("Windows message command returned a non-success status")

    def _read_state(self, dedupe_key: str) -> Dict[str, Any]:
        """Point read of current state; explicit upgrade owns the old JSON scan."""
        from .notification_state import CurrentNotificationState
        runtime = getattr(self, "relay_runtime", self.runtime)
        return CurrentNotificationState(runtime).read(dedupe_key)

    @staticmethod
    def _email_subject(value: str) -> str:
        return " ".join(value.replace("\r", " ").replace("\n", " ").split())

    @staticmethod
    def _error_digest(code: str, error: Exception) -> str:
        error_type = f"{type(error).__module__}.{type(error).__qualname__}"
        try:
            detail = str(error)
        except Exception:
            detail = ""
        return sha256_text(f"{code}\0{error_type}\0{detail}")

    @staticmethod
    def _combine_error_digests(values: Tuple[str, ...]) -> Optional[str]:
        if not values:
            return None
        return sha256_text(json.dumps(values, separators=(",", ":")))
