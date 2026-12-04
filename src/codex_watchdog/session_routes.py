"""Runtime-local exact Codex session destinations for Slack, Lark and OneBot.

Routes are scoped to (provider, scope) so two relay configurations never share
route state.  All mutations happen in a single FileLock-protected SQLite
transaction reusing the existing ReplyTickets journal; no new daemon, table, or
database schema bump is required. Headless provider routes use version 2 to pin
the complete target. Version 3 records explicit initial local OS-owner consent,
separately from Slack command receipts; Codex records keep version 1.
"""
from __future__ import annotations

import json
import re
import uuid
from decimal import Decimal
from typing import Any, Optional

from .lark_transport import valid_id as _valid_lark_id
from .models import sha256_text, utc_now
from .onebot_transport import identifier as _onebot_identifier
from .relay import RelayTarget
from .slack_mapping import valid_slack_channel_id, valid_slack_timestamp, valid_slack_user_id

_SCHEMA_VERSION = 1
_KIND_ROUTES = "session_routes"
_KIND_COMMANDS = "route_commands"


def _canonical_uuid(value: Any) -> Optional[str]:
    if not isinstance(value, str):
        return None
    try:
        parsed = str(uuid.UUID(value))
    except ValueError:
        return None
    return parsed if parsed == value.lower() else None


def _valid_slack_ts(value: Any) -> bool:
    return valid_slack_timestamp(value)


def _valid_destination_for_provider(provider: str, value: Any) -> bool:
    """A route destination is either None (default) or a canonical provider address."""
    if value is None:
        return True
    if not isinstance(value, str):
        return False
    if provider == "slack":
        return valid_slack_channel_id(value)
    if provider == "lark":
        return _valid_lark_id(value, "oc")
    if provider == "onebot":
        parts = value.split(":")
        return (len(parts) == 2 and parts[0] in ("private", "group")
                and _onebot_identifier(parts[1]) == parts[1])
    return False


def _valid_last_command_ts(provider: str, value: Any) -> bool:
    """Slack uses its fractional-second timestamp; other providers use integer ms."""
    if provider == "slack":
        return _valid_slack_ts(value)
    return isinstance(value, str) and re.fullmatch(r"[0-9]+", value) is not None


class SessionRoutes:
    """Exact Codex-session destination bindings backed by an existing ReplyTickets journal."""

    def __init__(self, thread_store: Any, provider: str = "slack",
                 scope: Optional[str] = None) -> None:
        if not isinstance(provider, str) or re.fullmatch(r"[a-z][a-z0-9_-]*", provider) is None:
            raise ValueError("session_routes_provider_invalid")
        if not isinstance(scope, str) or not scope or "\0" in scope:
            raise ValueError("session_routes_scope_invalid")
        if provider == "slack" and not valid_slack_channel_id(scope):
            raise ValueError("session_routes_scope_invalid")
        if provider in ("lark", "onebot") and re.fullmatch(r"[0-9a-f]{64}", scope) is None:
            raise ValueError("session_routes_scope_invalid")
        self.thread_store = thread_store
        self.provider = provider
        self.scope = scope

    def _route_key(self, canonical_thread_id: str) -> str:
        return sha256_text(f"{self.provider}\0{self.scope}\0{canonical_thread_id}")

    def _command_key(self, event_key: str) -> str:
        if not isinstance(event_key, str) or not event_key:
            raise ValueError("route_apply_event_key_invalid")
        return sha256_text(f"{self.provider}\0{self.scope}\0{event_key}")

    @staticmethod
    def _schema(entry, error):
        if (not isinstance(entry, dict) or type(entry.get("schema_version")) is not int
                or entry["schema_version"] not in (_SCHEMA_VERSION, 2)):
            raise ValueError(error)

    def _check_target(self, target):
        from .agent_runtime import require_runtime_kind
        if target.agent_kind not in ('codex', 'agy-headless'):
            raise ValueError('session_route_agent_kind_unsupported')
        marker = require_runtime_kind(self.thread_store.runtime, target.agent_kind)
        if target.agent_kind == 'agy-headless':
            from .antigravity_hook import read_json
            from .agy_headless import owner_identity
            if self.provider != 'slack' or marker.get('target') != target.to_dict():
                raise ValueError('session_route_target_mismatch')
            binding = read_json(self.thread_store.runtime / 'agy-headless/binding.json', 32768)
            if (binding.get('target') != target.to_dict() or binding.get('owner') != owner_identity()
                    or binding.get('generation') != target.owner_generation):
                raise ValueError('session_route_binding_mismatch')
            return binding
        return None

    def _typed_target(self, entry):
        if entry['schema_version'] not in (2, 3):
            return None
        target = RelayTarget.from_dict(entry.get('target'))
        if target.agent_kind != 'agy-headless' or target.thread_id != entry.get('thread_id'):
            raise ValueError('session_route_target_mismatch')
        self._check_target(target)
        return target

    def _validate_route(self, entry, canonical, expected_target=None):
        if not isinstance(entry,dict) or type(entry.get('schema_version')) is not int or entry['schema_version'] not in (1,2,3):
            raise ValueError('session_route_schema_invalid')
        stored_target = self._typed_target(entry)
        if stored_target is not None and stored_target != expected_target:
            raise ValueError('session_route_target_mismatch')
        if stored_target is None and expected_target is not None and expected_target.agent_kind == 'agy-headless':
            # Released 3.1 had one immutable bootstrap target per isolated runtime.
            # Read its compatible route in place; do not migrate/re-pin on lookup.
            from .antigravity_hook import read_json
            binding = self._check_target(expected_target)
            if binding.get('schema_version') != 1:
                raise ValueError('session_route_legacy_target_unverified')
            claim = read_json(self.thread_store.runtime / 'agy-headless/bootstrap.claim.json', 32768)
            if (claim.get('generation') != expected_target.owner_generation
                    or claim.get('owner') != binding.get('owner')):
                raise ValueError('session_route_legacy_target_unverified')
        if (entry.get("provider") != self.provider or entry.get("scope") != self.scope
                or entry.get("thread_id") != canonical):
            raise ValueError("session_route_identity_mismatch")
        if "destination" not in entry or not _valid_destination_for_provider(self.provider, entry["destination"]):
            raise ValueError("session_route_destination_invalid")
        if entry['schema_version']==3:
            from .agy_headless import owner_identity
            auth=entry.get('local_authorization')
            if (self.provider!='slack' or stored_target is None or not isinstance(auth,dict)
                    or auth.get('origin')!='local-os-owner' or auth.get('owner')!=owner_identity()
                    or not isinstance(auth.get('request_id'),str) or _canonical_uuid(auth['request_id'])!=auth['request_id']
                    or not isinstance(auth.get('instruction_reference'),str) or not auth['instruction_reference'].strip()
                    or not re.fullmatch(r'T[A-Z0-9]{8,}',str(auth.get('team_id','')))
                    or not valid_slack_user_id(auth.get('bot_user_id'))
                    or not _valid_slack_ts(auth.get('authorized_at_ts'))
                    or 'last_command_ts' in entry):
                raise ValueError('session_route_local_authorization_invalid')
        if (not _valid_last_command_ts(self.provider, self._order_ts(entry))
                or not isinstance(entry.get("created_at"), str) or not entry["created_at"]):
            raise ValueError("session_route_state_invalid")

    @staticmethod
    def _order_ts(entry):
        return (entry.get('local_authorization',{}).get('authorized_at_ts') if entry.get('schema_version')==3
                else entry.get('last_command_ts'))

    def bind_local_owner(self,target,destination,*,request_id,instruction_reference,team_id,bot_user_id):
        """Initial route from an explicit local OS-owner command, never a Slack event.

        The caller verifies the existing provider authentication/membership. No
        human command, ticket, bot grant, parent or network-send receipt is made.
        An existing route/tombstone is never replaced by this bootstrap command.
        """
        import time
        from .agy_headless import owner_identity
        self._check_target(target)
        if (target.agent_kind!='agy-headless' or self.provider!='slack'
                or not valid_slack_channel_id(destination) or not isinstance(request_id,str) or _canonical_uuid(request_id)!=request_id
                or not isinstance(instruction_reference,str) or not instruction_reference.strip()
                or len(instruction_reference)>1024):
            raise ValueError('session_route_local_authorization_invalid')
        entry=dict(schema_version=3,provider=self.provider,scope=self.scope,thread_id=target.thread_id,
            target=target.to_dict(),destination=destination,created_at=utc_now(),local_authorization=dict(
                origin='local-os-owner',owner=owner_identity(),request_id=request_id,
                instruction_reference=instruction_reference,team_id=team_id,bot_user_id=bot_user_id,
                authorized_at_ts=format(time.time(),'.6f')))
        self._validate_route(entry,target.thread_id,target)
        key=self._route_key(target.thread_id);journal=self.thread_store.journal
        audit_key=sha256_text(self.provider+'\0'+self.scope+'\0'+request_id)
        with journal.transaction() as db:
            previous=journal.get(db,_KIND_ROUTES,key)
            audit=journal.get(db,'local_route_authorizations',audit_key)
            if previous is not None:
                self._validate_route(previous,target.thread_id,target)
                if (audit is not None and previous==audit and previous['destination']==destination
                        and previous.get('local_authorization',{}).get('instruction_reference')==instruction_reference
                        and previous['local_authorization'].get('team_id')==team_id
                        and previous['local_authorization'].get('bot_user_id')==bot_user_id):
                    return dict(status='already_bound',target=target.to_dict(),destination=destination)
                raise ValueError('session_route_local_existing_route_preserved')
            if db.execute('SELECT 1 FROM records WHERE namespace=? AND kind=? AND key=?',
                    (journal.namespace,'local_route_authorizations',audit_key)).fetchone() is not None:
                raise ValueError('session_route_local_authorization_already_claimed')
            journal.put(db,'local_route_authorizations',audit_key,entry)
            journal.put(db,_KIND_ROUTES,key,entry)
        return dict(status='bound',target=target.to_dict(),destination=destination)

    def _validate_command(self, entry):
        self._schema(entry, "route_command_schema_invalid")
        self._typed_target(entry)
        if (not isinstance(entry.get("text_hash"), str)
                or re.fullmatch(r"[0-9a-f]{64}", entry["text_hash"]) is None
                or not valid_slack_user_id(entry.get("user_id"))
                or not valid_slack_channel_id(entry.get("channel_id"))
                or not _valid_slack_ts(entry.get("parent_ts"))
                or not _valid_slack_ts(entry.get("command_ts"))
                or _canonical_uuid(entry.get("thread_id")) != entry.get("thread_id")
                or entry.get("thread_id") is None
                or "destination" not in entry
                or (entry["destination"] is not None and not valid_slack_channel_id(entry["destination"]))
                or type(entry.get("ack_claimed")) is not bool
                or type(entry.get("stale", False)) is not bool
                or not isinstance(entry.get("created_at"), str) or not entry["created_at"]):
            raise ValueError("route_command_state_invalid")
        if (Decimal(entry["command_ts"]) <= Decimal(entry["parent_ts"])
                or (entry.get("stale", False) and not entry["ack_claimed"])):
            raise ValueError("route_command_state_invalid")

    def _command_record(self, db, key):
        # A malformed persisted receipt is not a fresh event. Preserve it and
        # reject replay instead of overwriting null as if no command existed.
        journal = self.thread_store.journal
        if db.execute("SELECT 1 FROM records WHERE namespace=? AND kind=? AND key=?",
                      (journal.namespace, _KIND_COMMANDS, key)).fetchone() is None:
            return None
        entry = journal.get(db, _KIND_COMMANDS, key)
        self._validate_command(entry)
        return entry

    def destination(self, thread_id: str) -> Optional[str]:
        """Return the bound destination channel ID for a Codex thread, or None."""
        expected_target = thread_id if isinstance(thread_id, RelayTarget) else None
        if expected_target is not None:
            self._check_target(expected_target)
        else:
            from .agent_runtime import require_runtime_kind
            require_runtime_kind(self.thread_store.runtime, 'codex')
        canonical = _canonical_uuid(expected_target.thread_id if expected_target else thread_id)
        if canonical is None:
            raise ValueError("session_routes_thread_id_invalid")
        route_key = self._route_key(canonical)
        journal = self.thread_store.journal
        with journal.transaction() as db:
            entry = journal.get(db, _KIND_ROUTES, route_key)
        if entry is None:
            return None
        self._validate_route(entry, canonical, expected_target)
        return entry["destination"]

    def command_source(self, event_key: str, channel_id: str, parent_ts: str):
        """Check active admission before lookup; retained receipts only deduplicate."""
        key = self.thread_store.thread_key(channel_id, parent_ts)
        journal = self.thread_store.journal
        with journal.transaction() as db:
            receipt = self._command_record(db, self._command_key(event_key))
            if receipt is not None:
                self._validate_command(receipt)
                return receipt  # apply() still verifies every collision field.
            if not db.execute("SELECT 1 FROM records WHERE namespace=? AND kind='threads' "
                              "AND key=? AND active=1", (journal.namespace, key)).fetchone():
                raise ValueError("route_source_closed")
        return None

    def apply(
        self,
        event_key: str,
        channel_id: str,
        parent_ts: str,
        user_id: str,
        text: str,
        destination: Optional[str],
        *,
        command_ts: str,
    ) -> dict:
        """Bind or unbind a route atomically.

        Returns a dict with keys: status ('bound'/'unbound'/'duplicate'/'stale'),
        thread_id, destination, ack_pending (bool).
        Raises ValueError for unknown source, malformed inputs, or metadata collision.
        """
        if not isinstance(event_key, str) or not event_key:
            raise ValueError("route_apply_event_key_invalid")
        if not valid_slack_user_id(user_id):
            raise ValueError("route_apply_user_id_invalid")
        if not isinstance(text, str) or not text.strip():
            raise ValueError("route_apply_text_invalid")
        if not _valid_slack_ts(command_ts):
            raise ValueError("route_apply_command_ts_invalid")
        if destination is not None:
            if (isinstance(destination, bool) or not isinstance(destination, str)
                    or not valid_slack_channel_id(destination)):
                raise ValueError("route_apply_destination_invalid")

        journal = self.thread_store.journal
        source_key = self.thread_store.thread_key(channel_id, parent_ts)
        if Decimal(command_ts) <= Decimal(parent_ts):
            raise ValueError("route_apply_command_ts_invalid")
        command_key = self._command_key(event_key)
        message_key = channel_id + "\0" + command_ts
        message_digest = sha256_text(message_key)

        with journal.transaction() as db:
            entry = journal.get(db, "threads", source_key)
            if entry is None:
                raise ValueError("route_source_unknown")

            if entry.get("channel_id") != channel_id or entry.get("thread_ts") != parent_ts:
                raise ValueError("route_source_identity_mismatch")

            target = RelayTarget.from_dict(entry["target"])
            self._check_target(target)
            target_fields = dict(schema_version=2, target=target.to_dict()) if target.agent_kind == 'agy-headless' else {}
            thread_id = target.thread_id
            canonical_tid = _canonical_uuid(thread_id)
            if canonical_tid is None:
                raise ValueError("route_source_thread_id_invalid")

            route_key = self._route_key(canonical_tid)
            text_hash = sha256_text(text)
            # Bot controls/replies use the common ordinary receipt lane. An
            # identity already used there cannot be reinterpreted as a route.
            from .session_acl import SessionACL
            human_acl = SessionACL(self.thread_store, self.provider, self.scope)
            for kind, key in (("events", sha256_text(event_key)), ("messages", message_digest),
                              ("acl_commands", human_acl._command_key(event_key)),
                              ("acl_messages", human_acl._msg_dedup_key(message_key))):
                if db.execute("SELECT 1 FROM records WHERE namespace=? AND kind=? AND key=?",
                              (journal.namespace, kind, key)).fetchone() is not None:
                    raise ValueError("route_reply_identity_collision")
            # Duplicate / collision detection runs before stale check
            existing_cmd = self._command_record(db, command_key)
            if existing_cmd is not None:
                self._validate_command(existing_cmd)
                if (
                    existing_cmd.get("text_hash") != text_hash
                    or existing_cmd.get("user_id") != user_id
                    or existing_cmd.get("channel_id") != channel_id
                    or existing_cmd.get("parent_ts") != parent_ts
                    or existing_cmd.get("thread_id") != canonical_tid
                    or existing_cmd.get("destination") != destination
                    or existing_cmd.get("command_ts") != command_ts
                ):
                    raise ValueError("route_command_collision")
            message_fingerprint = sha256_text(json.dumps(dict(
                channel=channel_id, parent=parent_ts, timestamp=command_ts, user=user_id,
                text_hash=text_hash, target=target.to_dict(), destination=destination),
                sort_keys=True, separators=(",", ":")))
            physical = db.execute(
                "SELECT 1 FROM records WHERE namespace=? AND kind='route_messages' AND key=?",
                (journal.namespace, message_digest)).fetchone()
            if physical is not None:
                receipt = journal.get(db, "route_messages", message_digest)
                if (not isinstance(receipt, dict) or type(receipt.get("schema_version")) is not int
                        or receipt["schema_version"] != 1
                        or receipt.get("payload_sha256") != message_fingerprint
                        or not isinstance(receipt.get("command_key"), str)):
                    raise ValueError("route_message_collision")
                original = self._command_record(db, receipt["command_key"])
                self._validate_command(original)
                if (original.get("channel_id") != channel_id or original.get("command_ts") != command_ts
                        or original.get("parent_ts") != parent_ts or original.get("text_hash") != text_hash
                        or original.get("user_id") != user_id or original.get("thread_id") != canonical_tid
                        or original.get("destination") != destination):
                    raise ValueError("route_message_collision")
                if receipt["command_key"] != command_key:
                    return {"status": "duplicate", "thread_id": canonical_tid,
                            "destination": original["destination"], "ack_pending": False}
            message_receipt = dict(schema_version=1, command_key=command_key,
                                   payload_sha256=message_fingerprint)

            if existing_cmd is not None:
                ack_claimed = existing_cmd.get("ack_claimed")
                return {
                    "status": "duplicate",
                    "thread_id": canonical_tid,
                    "destination": existing_cmd.get("destination"),
                    "ack_pending": ack_claimed is False,
                }

            if not db.execute("SELECT 1 FROM records WHERE namespace=? AND kind='threads' "
                              "AND key=? AND active=1", (journal.namespace, source_key)).fetchone():
                raise ValueError("route_source_closed")

            # Validate existing route schema before overwriting; stale check
            existing_route = journal.get(db, _KIND_ROUTES, route_key)
            if existing_route is not None:
                self._validate_route(existing_route, canonical_tid, target)
                last_ts = self._order_ts(existing_route)
                if Decimal(command_ts) <= Decimal(last_ts):
                    stale_entry = {
                        "schema_version": _SCHEMA_VERSION,
                        "text_hash": text_hash,
                        "user_id": user_id,
                        "channel_id": channel_id,
                        "parent_ts": parent_ts,
                        "thread_id": canonical_tid,
                        "destination": destination,
                        "command_ts": command_ts,
                        "ack_claimed": True,
                        "stale": True,
                        "created_at": utc_now(),
                    }
                    stale_entry.update(target_fields)
                    journal.put(db, _KIND_COMMANDS, command_key, stale_entry)
                    journal.put(db, "route_messages", message_digest, message_receipt)
                    return {
                        "status": "stale",
                        "thread_id": canonical_tid,
                        "destination": existing_route.get("destination"),
                        "ack_pending": False,
                    }

            # The route and its one-shot active source are changed atomically.
            if not journal.claim(db, source_key):
                raise ValueError("route_source_closed")

            # Upsert route for bind or tombstone for unbind (preserves last_command_ts)
            route_entry = dict(existing_route or {})
            route_entry.pop('local_authorization',None)
            route_entry.update({
                "schema_version": _SCHEMA_VERSION,
                "provider": self.provider,
                "scope": self.scope,
                "thread_id": canonical_tid,
                "destination": destination,
                "last_command_ts": command_ts,
                "created_at": utc_now(),
            })
            route_entry.update(target_fields)
            journal.put(db, _KIND_ROUTES, route_key, route_entry)

            # Persist command receipt (no raw text)
            cmd_entry = {
                "schema_version": _SCHEMA_VERSION,
                "text_hash": text_hash,
                "user_id": user_id,
                "channel_id": channel_id,
                "parent_ts": parent_ts,
                "thread_id": canonical_tid,
                "destination": destination,
                "command_ts": command_ts,
                "ack_claimed": False,
                "created_at": utc_now(),
            }
            cmd_entry.update(target_fields)
            journal.put(db, _KIND_COMMANDS, command_key, cmd_entry)
            journal.put(db, "route_messages", message_digest, message_receipt)

        return {
            "status": "unbound" if destination is None else "bound",
            "thread_id": canonical_tid,
            "destination": destination,
            "ack_pending": True,
        }

    def claim_binding_hello(self, event_key: str):
        """Atomically claim the destination hello for a valid bound command; returns once.

        Returns (RelayTarget, destination, fingerprint) on first successful claim.
        Returns None if absent, already claimed, stale, unbind, or superseded.
        No lock is held across the network call that follows.
        """
        command_key = self._command_key(event_key)
        journal = self.thread_store.journal
        with journal.transaction() as db:
            entry = self._command_record(db, command_key)
            if entry is None:
                return None
            self._validate_command(entry)
            # Must be a bind (not unbind) and not stale
            if entry.get("stale", False) or entry.get("destination") is None:
                return None
            # Fail closed on malformed hello_claimed; absent is treated as False
            hello_claimed = entry.get("hello_claimed", False)
            if not isinstance(hello_claimed, bool):
                return None
            hello_status = entry.get("hello_status")
            if (hello_status is not None and hello_status not in ("claimed", "sent", "uncertain")
                    or hello_status is not None and hello_claimed is not True):
                return None
            if hello_claimed is True:
                return None

            canonical_tid = entry["thread_id"]
            destination = entry["destination"]
            command_ts = entry["command_ts"]

            # Current route must exactly match this command
            route_key = self._route_key(canonical_tid)
            route = journal.get(db, _KIND_ROUTES, route_key)
            if route is None:
                return None
            command_target = self._typed_target(entry)
            self._validate_route(route, canonical_tid, command_target)
            if (route.get("last_command_ts") != command_ts
                    or route.get("destination") != destination
                    or route.get("thread_id") != canonical_tid):
                return None

            # Immutable source mapping must agree on thread identity
            source_key = self.thread_store.thread_key(entry["channel_id"], entry["parent_ts"])
            source_entry = journal.get(db, "threads", source_key)
            if source_entry is None:
                return None
            try:
                target = RelayTarget.from_dict(source_entry["target"])
            except (ValueError, KeyError):
                return None
            if target.thread_id != canonical_tid:
                return None
            if command_target is not None and target != command_target:
                return None
            self._check_target(target)
            self._validate_route(route, canonical_tid, target)

            # Stable fingerprint derived from scope + event key (namespace-safe)
            fingerprint = sha256_text(f"hello\0{self.scope}\0{event_key}")

            # Claim atomically before any network call
            entry["hello_claimed"] = True
            entry["hello_status"] = "claimed"
            journal.put(db, _KIND_COMMANDS, command_key, entry)

        return target, destination, fingerprint

    def finish_binding_hello(self, event_key: str, *, status: str) -> None:
        """Record sent or uncertain for an already-claimed hello. No-ops otherwise."""
        if status not in ("sent", "uncertain"):
            raise ValueError("hello_status_invalid")
        command_key = self._command_key(event_key)
        journal = self.thread_store.journal
        with journal.transaction() as db:
            entry = self._command_record(db, command_key)
            if entry is None:
                return
            self._validate_command(entry)
            if (entry.get("hello_claimed", False) is not True
                    or entry.get("hello_status") != "claimed"):
                return
            entry["hello_status"] = status
            journal.put(db, _KIND_COMMANDS, command_key, entry)

    def claim_ack(self, event_key: str) -> bool:
        """Mark acknowledgment as claimed before the external send; returns True once.

        Crash-safe: after True is returned once, subsequent calls return False so
        the ack is never resent even if the process dies before the send completes.
        """
        command_key = self._command_key(event_key)
        journal = self.thread_store.journal
        with journal.transaction() as db:
            entry = self._command_record(db, command_key)
            if entry is None:
                return False
            self._validate_command(entry)
            if entry.get("ack_claimed") is not False:
                return False
            entry["ack_claimed"] = True
            journal.put(db, _KIND_COMMANDS, command_key, entry)
        return True
