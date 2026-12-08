"""Offline, one-time import of opted-in cluster messaging state.

Plans and command output contain hashes/counts, not journal payloads. Backups,
staging, and the canonical authority stay on the existing same-user shared home.
An operator supplies fresh native receipts proving every old listener stopped;
a filesystem lock cannot fence an older GPFS flock-only binary by itself.
"""
from contextlib import closing
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import tempfile
import uuid

from .control_state import ControlError, control_atomic_json, control_read_json
from .models import utc_now
from .node_observation import observation_lock
from .relay_authority_migration import (read_snapshot, read_authority_snapshot, write_authority_snapshot,
                                      merge_poll_cursors, merge_records_with_quarantine)
from .storage import InstructionStore

_REFUSAL_NAMES = frozenset(("relay-state.json", "poll-relay-state.json", "poll-cursors.json",
                            "poll-active-parents.json"))


def _digest(value):
    # Compatibility helper: a fresh migration operation ID, not content attestation.
    return uuid.uuid4().hex


def _safe_json(path):
    _safe_path(path)
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeError):
        raise ControlError("relay_migration_source_unavailable") from None
    if not isinstance(value, dict):
        raise ControlError("relay_migration_source_invalid")
    if value.get("schema_version") == 3 and value.get("storage") == "cluster_provider_journals_v1":
        path = path.with_name(path.name + ".relay-authority-v1-backup")
        _safe_path(path)
        value = json.loads(path.read_text(encoding="utf-8"))
    return value


def _safe_path(path):
    if path.is_symlink() or path.resolve() != path:
        raise ControlError("relay_migration_source_path_invalid")


def _original_json_bytes(path):
    _safe_path(path)
    original = path.read_bytes()
    value = json.loads(original)
    if value.get("schema_version") == 3 and value.get("storage") == "cluster_provider_journals_v1":
        backup = path.with_name(path.name + ".relay-authority-v1-backup")
        _safe_path(backup)
        original = backup.read_bytes()
    return original


def _native_proofs(home, nodes, merged):
    """Import only identical immutable dispatch boundaries, never queue work."""
    from .relay_native_completion import completion_progress
    fields = ("thread_id", "instruction_id", "rollout_path",
              "rollout_baseline_offset", "queue_message_id")
    for rows in merged.values():
        proofs = []
        for row in rows:
            if row["kind"] != "events" or not row["active"]:
                continue
            event = json.loads(row["value"])
            instruction = event.get("instruction_id")
            if not isinstance(instruction, str):
                continue
            key = hashlib.sha256(instruction.encode()).hexdigest()
            found = []
            for node in nodes:
                path = node / "remote-wake" / (key + ".json")
                if not path.exists():
                    continue
                value = _safe_json(path)
                if (value.get("thread_id") != row["thread_id"]
                        or value.get("instruction_id") != instruction):
                    continue
                receipt = {field: value.get(field) for field in fields}
                found.append(receipt)
            if not found or any(value != found[0] for value in found[1:]):
                continue  # No invented completion or node-selected boundary.
            progress, _ = completion_progress(found[0], budget=32)
            if progress.get("invalid"):
                continue
            value = dict(thread_id=row["thread_id"], receipt=found[0], progress=progress)
            proofs.append(dict(namespace=row["namespace"], kind="relay_native_receipts", key=row["key"],
                value=json.dumps(value, sort_keys=True), fingerprint=None,
                thread_id=row["thread_id"], active=0, created_at=None))
        rows.extend(proofs)


def _nodes(home):
    result = []
    for node in sorted((home / "watchdog-nodes").glob("*")):
        marker = node / "node.json"
        if not marker.exists():
            continue
        value = control_read_json(marker)
        if (node.is_symlink() or node.resolve() != node or value.get("node") != node.name
                or value.get("codex_home") != str(home)):
            raise ControlError("relay_migration_node_mismatch")
        result.append(node)
    if not result:
        raise ControlError("relay_migration_no_configured_nodes")
    return result


def plan_authority(codex_home):
    home = Path(codex_home).expanduser().resolve()
    root = home / 'watchdog-relay-authority'
    intent_path = root / 'migration-intent.json'
    intent = _safe_json(intent_path) if intent_path.exists() else {}
    plan_id = intent.get('plan_sha256') or uuid.uuid4().hex
    if not isinstance(plan_id, str) or re.fullmatch(r'(?:[0-9a-f]{32}|[0-9a-f]{64})', plan_id) is None:
        raise ControlError('relay_migration_recovery_plan_changed')
    notification_ids = intent.get('notification_plan_ids', {})
    if not isinstance(notification_ids, dict):
        raise ControlError('relay_migration_recovery_plan_changed')
    nodes = _nodes(home)
    sources, providers, cursors, sessions, json_sources, notification_sources = [], {}, {}, {}, {}, {}
    node_notification_sources = []
    for node in nodes:
        runtimes = [node / "runtime"] + sorted(node.glob("watchdog-control/*/runtime"))
        for runtime in runtimes:
            for name in ("last-events.json", "dual-deliveries.json"):
                path = runtime / "notifications" / name
                if path.exists():
                    json_sources[str(path)] = None
            if (runtime == node / "runtime" and any((runtime / "notifications" / name).exists()
                    for name in ("last-events.json", "dual-deliveries.json", "dual-deliveries.sqlite3"))):
                node_notification_sources.append(str(runtime))
            for provider in ("slack", "lark", "onebot"):
                database = runtime / provider / "reply-tickets.sqlite3"
                provider_json = [path for path in (runtime / provider).rglob("*.json")
                                 if path.name in _REFUSAL_NAMES]
                if not database.exists():
                    if provider_json:
                        raise ControlError("relay_migration_legacy_or_missing_journal")
                    continue
                _safe_path(database)
                if read_authority_snapshot(database)["source_schema"] != 2:
                    raise ControlError("relay_migration_schema3_requires_exact_session_upgrade")
                rows, digest = read_snapshot(database)
                sources.append(dict(path=str(database), node=node.name, runtime=str(runtime),
                                    provider=provider, records=len(rows)))
                providers.setdefault(provider, []).append((str(database), rows))
                for path in provider_json:
                    json_sources[str(path)] = None
                for row in rows:
                    body = json.loads(row["value"])
                    target = body.get("target")
                    if row["kind"] == "threads" and isinstance(target, dict):
                        sessions.setdefault(target["thread_id"], None)
            # Polling cursors are exact controller/session state. A node-wide
            # old cursor must not be guessed into a particular session.
            if runtime.parent.parent.name != "watchdog-control":
                continue
            thread = runtime.parent.name
            sessions.setdefault(thread, None)
            _safe_path(runtime)
            notification_sources.setdefault(thread, []).append(str(runtime))
            for name in ("last-events.json", "dual-deliveries.json"):
                path = runtime / "notifications" / name
                if path.exists():
                    json_sources[str(path)] = None
            path = runtime / "slack" / "poll-cursors.json"
            if path.exists():
                cursors.setdefault((thread, "slack", "slack-active"), []).append(_safe_json(path))
            for path in sorted((runtime / "lark").glob("*/poll-active-parents.json")):
                cursors.setdefault((thread, "lark", "lark-active:" + path.parent.name), []).append(_safe_json(path))
    merged, quarantines = {}, {}
    for provider, records in providers.items():
        merged[provider], quarantines[provider] = merge_records_with_quarantine(records)
    _native_proofs(home, nodes, merged)
    database = home / "state_5.sqlite"
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True, timeout=1)) as db:
        db.execute("PRAGMA query_only=ON")
        for thread in list(sessions):
            roots = db.execute("SELECT cwd FROM threads WHERE id=? AND archived=0 "
                "AND source='vscode' AND thread_source='user'", (thread,)).fetchall()
            if len(roots) == 1 and isinstance(roots[0][0], str) and Path(roots[0][0]).is_absolute():
                sessions[thread] = str(Path(roots[0][0]).resolve())
            else:
                # Historical records remain dedup evidence without enrolling
                # an archived, ambiguous or replacement native conversation.
                sessions.pop(thread)
    portable_cursors = []
    for (thread, provider, key), copies in sorted(cursors.items()):
        active = {row["key"] for row in merged.get(provider, ())
                  if row["kind"] == "threads" and row["active"] and row["thread_id"] == thread}
        state = merge_poll_cursors(provider, copies, active)
        portable_cursors.append(dict(thread_id=thread, provider=provider, key=key, value=state))
    from .relay_notification_migration import plan_notification_migration, validate_notification_migration
    for thread in sessions:
        notification_sources.setdefault(thread, [])
    for paths in notification_sources.values():
        # These indexed fingerprints include the exact session/workspace.
        # Import suppression only; no global notification row grants a ticket.
        paths.extend(node_notification_sources)
    notifications = {}
    for thread, paths in sorted(notification_sources.items()):
        notification_id = notification_ids.get(thread)
        if notification_id is None and intent:
            # Released prepared intents predate nested operation IDs. Reuse a
            # completed staged/current migration's actual ID on recovery.
            for candidate in (root / ('stage-' + plan_id), root / 'runtime'):
                destination = candidate / 'session-notifications' / thread
                if (destination / 'notifications/relay-migration.json').exists():
                    notification_id = validate_notification_migration(destination)['plan_sha256']
                    break
        notifications[thread] = plan_notification_migration(paths, plan_id=notification_id)
    summary = dict(schema_version=1, nodes=[node.name for node in nodes], sources=sources,
                   sessions=sessions, records={p: len(rows) for p, rows in merged.items()},
                   quarantines={p: len(rows) for p, rows in quarantines.items()},
                   cursor_count=len(portable_cursors),
                   json_sources=[dict(path=path) for path in sorted(json_sources)])
    summary["notifications"] = {thread: value["summary"] for thread, value in notifications.items()}
    summary['plan_sha256'] = plan_id
    return dict(home=home, nodes=nodes, summary=summary, merged=merged,
                quarantines=quarantines, cursors=portable_cursors, notifications=notifications,
                notification_sources=notification_sources)


def _quiescence(plan, path, now):
    path = Path(path)
    info = path.stat()
    if (path.is_symlink() or info.st_uid != os.getuid() or info.st_mode & 0o077):
        raise ControlError("relay_migration_quiescence_receipt_not_private")
    value = _safe_json(path)
    if (value.get("schema_version") != 1 or value.get("purpose") != "offline-relay-migration"
            or value.get("codex_home") != str(plan["home"]) or not isinstance(value.get("nodes"), list)):
        raise ControlError("relay_migration_quiescence_receipt_invalid")
    checked = set()
    for item in value["nodes"]:
        try:
            stamp = datetime.fromisoformat(item["verified_at"].replace("Z", "+00:00"))
            age = now - stamp.timestamp()
        except (KeyError, ValueError, TypeError, AttributeError):
            raise ControlError("relay_migration_quiescence_receipt_invalid") from None
        if (stamp.tzinfo is None or not 0 <= age <= 300 or item.get("MainPID") != 0
                or type(item.get("MainPID")) is not int or item.get("ActiveState") != "inactive"
                or item.get("no_watchdog_processes") is not True
                or not isinstance(item.get("boot_id"), str) or not item["boot_id"]
                or item.get("node") in checked):
            raise ControlError("relay_migration_old_listener_not_quiescent")
        checked.add(item["node"])
    if checked != set(plan["summary"]["nodes"]):
        raise ControlError("relay_migration_quiescence_incomplete")
    for node in plan["nodes"]:
        for path in node.glob("watchdog-control/*/owner.json"):
            owner = control_read_json(path)
            state = owner.get("remote_state") or {}
            if owner.get("external_effect") is not None or state.get("pending_instruction_id") is not None:
                raise ControlError("relay_migration_native_effect_pending")
    return None


def _backup_database(path, expected):
    _safe_path(path)
    backup = path.with_name(path.name + ".relay-authority-v1-backup")
    _safe_path(backup)
    if backup.exists():
        if read_authority_snapshot(backup) != read_authority_snapshot(path):
            raise ControlError("relay_migration_backup_conflict")
        return
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=1)) as source:
        fd, name = tempfile.mkstemp(prefix=".relay-backup-", dir=path.parent)
        os.close(fd)
        temporary = Path(name)
        try:
            with closing(sqlite3.connect(str(temporary))) as destination:
                source.backup(destination)
            if read_authority_snapshot(temporary) != read_authority_snapshot(path):
                raise ControlError("relay_migration_source_changed")
            with temporary.open("rb") as handle:
                os.fsync(handle.fileno())
            os.link(temporary, backup)
        finally:
            temporary.unlink(missing_ok=True)


def _fence(path, plan_digest):
    _safe_path(path)
    if not path.exists():
        return
    value = json.loads(path.read_text(encoding="utf-8"))
    if value.get("schema_version") == 3:
        if value.get("plan_sha256") != plan_digest:
            raise ControlError("relay_migration_fence_conflict")
        return
    from .messaging_profile import write_new
    original = path.read_bytes()
    backup = path.with_name(path.name + ".relay-authority-v1-backup")
    _safe_path(backup)
    if backup.exists():
        if backup.read_bytes() != original:
            raise ControlError("relay_migration_backup_conflict")
    else:
        write_new(backup, original)
    InstructionStore._atomic_json(path, dict(schema_version=3, storage="cluster_provider_journals_v1",
                                            plan_sha256=plan_digest))


def _pristine_session_selectors(root, digest, sessions, *, allow_incomplete=False):
    """Cold rollback may restore old senders only while every selector is old.

    Exact-session upgrades leave the original shared databases pristine. Check
    selector points, including later enrollments, rather than reading isolated
    receipt histories. Caller holds the shared cold migration lock.
    """
    if not isinstance(sessions, dict):
        raise ControlError("relay_migration_installed_runtime_invalid")
    if allow_incomplete:
        # Initial whole-cluster recovery can precede its first selector. It is
        # distinct from rollback of an already published ready authority.
        intent=_safe_json(root/"migration-intent.json")
        expected = dict(schema_version=1, plan_sha256=digest, state="prepared", codex_home=str(root.parent))
        if ((root/"cluster.json").exists() or type(intent.get("schema_version")) is not int
                or any(intent.get(key) != value for key, value in expected.items())):
            raise ControlError("relay_migration_recovery_session_changed")
    directory=root/"sessions"
    _safe_path(directory)
    seen=set()
    if directory.exists():
        for path in directory.iterdir():
            _safe_path(path)
            try:
                thread=str(uuid.UUID(path.stem))
            except (ValueError,AttributeError):
                raise ControlError("relay_migration_recovery_session_changed") from None
            if path.name!=thread+".json" or not path.is_file():
                raise ControlError("relay_migration_recovery_session_changed")
            value=_safe_json(path)
            repo=value.get("repo_path")
            if (type(value.get("schema_version")) is not int or value["schema_version"]!=1
                    or value.get("thread_id")!=thread or value.get("state")!="ready"
                    or value.get("storage")!="cluster_provider_journals_v1"
                    or value.get("plan_sha256")!=digest
                    or not isinstance(repo,str) or not Path(repo).is_absolute()
                    or thread in sessions and sessions[thread]!=repo):
                raise ControlError("relay_migration_recovery_session_changed")
            seen.add(thread)
    if not allow_incomplete and not set(sessions).issubset(seen):
        raise ControlError("relay_migration_recovery_session_changed")


def _validate_runtime(root, digest, *, pristine=False, allow_incomplete_selectors=False):
    runtime = root / "runtime"
    _safe_path(runtime)
    manifest = _safe_json(runtime / "migration-import.json")
    if manifest.get("plan_sha256") != digest or manifest.get("schema_version") != 1:
        raise ControlError("relay_migration_installed_runtime_invalid")
    if pristine:
        _pristine_session_selectors(root,digest,manifest.get("sessions"),
                                    allow_incomplete=allow_incomplete_selectors)
    for provider, expected in manifest["provider_sha256"].items():
        path = runtime / provider / "reply-tickets.sqlite3"
        _safe_path(path)
        if not path.is_file():
            raise ControlError("relay_migration_installed_database_missing")
    from .relay_notification_migration import validate_notification_migration
    for thread, expected in manifest.get("notifications", {}).items():
        path = runtime / "session-notifications" / thread
        validate_notification_migration(path, expected["plan_sha256"])
    if pristine:
        original = plan_authority(root.parent)
        from .relay_notification_migration import validate_notification_pristine, RelayNotificationMigrationError
        for thread, notification_plan in original['notifications'].items():
            try:
                validate_notification_pristine(runtime/'session-notifications'/thread, notification_plan)
            except RelayNotificationMigrationError:
                raise ControlError('relay_migration_recovery_runtime_changed') from None
        for provider in manifest.get('provider_sha256', {}):
            actual = read_snapshot(runtime/provider/'reply-tickets.sqlite3')[0]
            expected_rows = _expected_import_rows(original, provider)
            if sorted(actual,key=lambda r:(r['namespace'],r['kind'],r['key'])) != sorted(expected_rows,key=lambda r:(r['namespace'],r['kind'],r['key'])):
                raise ControlError('relay_migration_recovery_runtime_changed')
    return manifest


def _expected_import_rows(plan, provider):
    expected = {(row['namespace'],row['kind'],row['key']):dict(row) for row in plan['merged'].get(provider,())}
    for cursor in plan['cursors']:
        if cursor['provider'] == provider:
            namespace=provider+'/authority-cursors.json'; key=cursor['thread_id']+':'+cursor['key']
            expected[(namespace,'relay_cursors',key)] = dict(namespace=namespace,kind='relay_cursors',key=key,
                value=json.dumps(dict(thread_id=cursor['thread_id'],value=cursor['value']),sort_keys=True),
                fingerprint=None,thread_id=cursor['thread_id'],active=0,created_at=None)
    for row in expected.values():
        row['value']=json.dumps(json.loads(row['value']),sort_keys=True,separators=(',',':'),ensure_ascii=False,allow_nan=False)
    return list(expected.values())


def _notification_digest(path):
    # Compatibility metadata only; migration identity is not a file checksum.
    return None


def _validate_ready(root, home, value):
    if (value.get("state") != "ready" or value.get("codex_home") != str(home)
            or value.get("storage") != "cluster_provider_journals_v1"):
        raise ControlError("relay_migration_existing_authority_invalid")
    manifest = _validate_runtime(root, value["plan_sha256"])
    for thread, repo in manifest["sessions"].items():
        session = _safe_json(root / "sessions" / (thread + ".json"))
        if (session.get("state") != "ready" or session.get("thread_id") != thread
                or session.get("repo_path") != repo
                or session.get("storage") != "cluster_provider_journals_v1"):
            raise ControlError("relay_migration_installed_session_invalid")


def initialize_empty_authority(codex_home):
    """Fresh node installs need no migration of nonexistent messaging state."""
    home = Path(codex_home).resolve()
    root = home / "watchdog-relay-authority"
    _safe_path(root)
    with observation_lock(root / "migration.lock"):
        if (root / "cluster.json").exists():
            return
        if (root / "migration-intent.json").exists():
            raise ControlError("relay_authority_migration_required")
        nodes = _nodes(home)
        # This probe may run again while an upgrade awaits offline migration.
        # Reject by existence before opening any journal/history, so failed
        # activation never becomes a repeated full-history migration scan.
        for node in nodes:
            for runtime in [node / "runtime"] + sorted(node.glob("watchdog-control/*/runtime")):
                _safe_path(runtime)
                if any((runtime / "notifications" / name).exists() for name in
                       ("last-events.json", "dual-deliveries.json", "dual-deliveries.sqlite3")):
                    raise ControlError("relay_authority_migration_required")
                for provider in ("slack", "lark", "onebot"):
                    if (runtime / provider / "reply-tickets.sqlite3").exists():
                        raise ControlError("relay_authority_migration_required")
                    if any(path.name in _REFUSAL_NAMES for path in (runtime / provider).rglob("*.json")):
                        raise ControlError("relay_migration_legacy_or_missing_journal")
        digest = _digest(dict(schema_version=1, fresh_install=True, nodes=[node.name for node in nodes]))
        control_atomic_json(root / "runtime" / "migration-import.json",
                            dict(schema_version=1, plan_sha256=digest, provider_sha256={}, sessions={}))
        control_atomic_json(root / "cluster.json", dict(schema_version=1, codex_home=str(home),
            state="ready", storage="cluster_provider_journals_v1", plan_sha256=digest,
            nodes=[node.name for node in nodes], activated_at=utc_now(), fresh_install=True))


def apply_authority(codex_home, quiescence, *, clock=None):
    import time
    now = clock or time.time
    home = Path(codex_home).expanduser().resolve()
    root = home / "watchdog-relay-authority"
    _safe_path(root)
    with observation_lock(root / "migration.lock"):
        cluster = root / "cluster.json"
        if cluster.exists():
            value = control_read_json(cluster)
            _validate_ready(root, home, value)
            return dict(status="already_migrated", plan_sha256=value["plan_sha256"])
        plan = plan_authority(home)
        evidence = _quiescence(plan, quiescence, now())
        digest = plan["summary"]["plan_sha256"]
        intent = root / "migration-intent.json"
        value = dict(schema_version=1, plan_sha256=digest, state="prepared", codex_home=str(home))
        if intent.exists():
            previous = control_read_json(intent)
            if any(previous.get(key) != expected for key, expected in value.items()):
                raise ControlError("relay_migration_recovery_plan_changed")
            value = dict(previous)
        value['notification_plan_ids'] = {thread: notification['plan_sha256']
                                         for thread, notification in plan['notifications'].items()}
        if not intent.exists() or control_read_json(intent) != value:
            control_atomic_json(intent, value)
        control_atomic_json(root / "migration-manifest.json",
            dict(plan["summary"], quarantines=plan["quarantines"]))
        for source in plan["summary"]["sources"]:
            _backup_database(Path(source["path"]), None)
        stage = root / ("stage-" + digest)
        _safe_path(stage)
        stage.mkdir(parents=True, exist_ok=True, mode=0o700)
        runtime = root / "runtime"
        for provider, rows in (plan["merged"].items() if not runtime.exists() else ()):
            expected = {(row['namespace'], row['kind'], row['key']): row
                        for row in _expected_import_rows(plan, provider)}
            staged = stage / provider / "reply-tickets.sqlite3"
            if staged.exists():
                previous = read_snapshot(staged)[0]
                if any(expected.get((row["namespace"], row["kind"], row["key"])) != row for row in previous):
                    raise ControlError("relay_migration_unplanned_staged_state")
            # This legacy all-cluster protocol is deliberately version2 only.
            # Finite schema3 state uses explicit exact-session isolation; never
            # flatten its recent metadata into the original eight columns.
            snapshot = dict(schema_version=1, source_schema=2,
                            namespaces=sorted({row["namespace"] for row in expected.values()}),
                            records=list(expected.values()), recent_records=[], current_boundaries=[])
            if staged.exists():
                staged.unlink()  # Only the verified matching private recovery DB above.
            write_authority_snapshot(staged, snapshot)
        if not runtime.exists():
            from .relay_notification_migration import apply_notification_migration
            for thread, value in plan["notifications"].items():
                apply_notification_migration(stage / "session-notifications" / thread,
                    plan["notification_sources"][thread], expected_plan_sha256=value["plan_sha256"])
            hashes = {provider: read_snapshot(stage / provider / "reply-tickets.sqlite3")[1]
                      for provider in plan["merged"]}
            control_atomic_json(stage / "migration-import.json", dict(schema_version=1,
                plan_sha256=digest, provider_sha256=hashes, sessions=plan["summary"]["sessions"],
                notifications={thread: value["summary"] for thread, value in plan["notifications"].items()},
                notification_plan_ids={thread:value["plan_sha256"] for thread,value in plan["notifications"].items()}))
        else:
            _validate_runtime(root, digest, pristine=True, allow_incomplete_selectors=True)
        # Confirm source consistency and native quiescence once more before
        # installing any refusal marker or publishing portable readiness.
        recheck = plan_authority(home)
        if any(recheck[key] != plan[key] for key in ("merged", "cursors", "notification_sources")) or recheck["summary"]["sessions"] != plan["summary"]["sessions"]:
            raise ControlError("relay_migration_source_changed")
        _quiescence(plan, quiescence, now())
        for source in plan["summary"]["json_sources"]:
            _fence(Path(source["path"]), digest)
        if not runtime.exists():
            os.replace(stage, runtime)
        else:
            stage.rmdir()  # Our empty recovery stage, never unknown content.
        for thread, repo in plan["summary"]["sessions"].items():
            control_atomic_json(root / "sessions" / (thread + ".json"), dict(schema_version=1,
                thread_id=thread, repo_path=repo, state="ready", storage="cluster_provider_journals_v1",
                plan_sha256=digest,
                notification_plan_sha256=plan["notifications"][thread]["plan_sha256"]))
        control_atomic_json(cluster, dict(schema_version=1, codex_home=str(home), state="ready",
            storage="cluster_provider_journals_v1", plan_sha256=digest,
            providers=sorted(plan["merged"]),
            initial_sessions=plan["summary"]["sessions"],
            nodes=plan["summary"]["nodes"], activated_at=utc_now()))
        return dict(status="migrated", **plan["summary"])
