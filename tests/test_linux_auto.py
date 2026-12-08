from pathlib import Path
import hashlib
import json
import os
import sqlite3
import subprocess
import sys
import uuid
from types import SimpleNamespace

import pytest

from codex_watchdog import linux_auto, linux_binding, linux_owner
from codex_watchdog.app_server import AppServerError
from codex_watchdog.control_state import ControlStore, control_atomic_json
from codex_watchdog.linux_auto import LinuxAutoWatchdog
from codex_watchdog.linux_owner import LinuxThreadOwner
from codex_watchdog.notifications import EnvironmentNotifier, NotificationConfig


THREAD = "11111111-2222-4333-8444-555555555555"
ROLLOUT = "rollout-fixture-" + THREAD + ".jsonl"


def queue_native_reply(store, queue_id):
    """Synthetic native enqueue; no local courier has claimed it yet."""
    instruction, prompt = "slackbot:fixture-reply", "Resume this exact fixture thread."
    digest = hashlib.sha256(prompt.encode()).hexdigest()
    text = "[CODEX_WATCHDOG_WAKE id=%s sha256=%s]\n%s" % (instruction, digest, prompt)
    payload = json.dumps({"UserInput": {"client_id": queue_id,
        "content": [{"type": "text", "text": text, "text_elements": []}]}})
    with sqlite3.connect(store.codex_home / "queue_1.sqlite") as db:
        db.execute("INSERT INTO queued_items VALUES (?,?,?)", (queue_id, store.thread_id, payload))
    return dict(thread_id=store.thread_id, state="enqueued", queue_message_id=queue_id,
                instruction_id=instruction, prompt_sha256=digest)


def save_native_reply_receipt(store, receipt):
    from codex_watchdog.control_state import control_state_home
    path = control_state_home(store.codex_home) / "remote-wake" / (
        hashlib.sha256(receipt["instruction_id"].encode()).hexdigest() + ".json")
    control_atomic_json(path, receipt)
    return path


@pytest.fixture
def scenario(tmp_path, monkeypatch, request):
    if os.name == "nt":
        # Preserve the real UUID and double-index lock path within MAX_PATH.
        tmp_path = tmp_path.parent / ("la-" + uuid.uuid4().hex[:8])
        tmp_path.mkdir()
    home = tmp_path / "codex"
    repo = tmp_path / "disposable"
    repo.mkdir()
    rollout = home / "sessions" / ROLLOUT
    rollout.parent.mkdir(parents=True)
    rollout.write_text("{}\n")
    with sqlite3.connect(home / "state_5.sqlite") as db:
        db.execute("CREATE TABLE threads(id TEXT PRIMARY KEY,cwd,source,thread_source,archived,rollout_path)")
        db.execute("INSERT INTO threads VALUES (?,?,'vscode','user',0,?)", (THREAD, str(repo), str(rollout)))
    with sqlite3.connect(home / "queue_1.sqlite") as db:
        db.execute("CREATE TABLE queued_items(id TEXT PRIMARY KEY,thread_id TEXT,payload_json TEXT)")
        db.execute("CREATE INDEX queued_items_thread_order_idx ON queued_items(thread_id,id)")
        db.execute("CREATE TABLE queued_thread_revisions(thread_id,revision)")
    monkeypatch.setattr(linux_binding, "locality_identity", lambda: "remote-host")
    monkeypatch.setattr(linux_auto, "locality_identity", lambda: "remote-host")
    writer = [777]
    monkeypatch.setattr(linux_owner, "writer_pid", lambda *args: writer[0])
    monkeypatch.setattr(linux_auto, "writer_pid", lambda *args: writer[0])
    monkeypatch.setattr(linux_owner, "vscode_writer", lambda pid: pid == 777)
    monkeypatch.setattr(linux_auto, "vscode_writer", lambda pid: pid == 777)
    node_local = getattr(request, "param", False)
    if node_local:
        from codex_watchdog import control_state as cs
        monkeypatch.setattr(cs.sys, "platform", "linux")
        monkeypatch.setattr(cs.socket, "gethostname", lambda: "node-a.example")
        cs.control_atomic_json(cs.control_node_directory(home) / "node.json",
                               dict(schema_version=1, node="node-a.example", codex_home=str(home)))
        monkeypatch.setattr(cs, "control_kernel_owner", lambda path: writer[0])
        monkeypatch.setattr(cs, "control_vscode_writer", lambda pid: pid == 777)
    clock = [100.0]
    factory = lambda h, t, r: ControlStore(h, t, r, clock=lambda: clock[0], boot_id="boot")
    store = factory(home, THREAD, repo)
    local = store.attach("desktop", "desktop-host", "vscode", ttl=20)
    with store.guard(local) as value:
        value["runtime_path"] = str(store.directory / "runtime")
        value["remote_target"] = dict(authority="ssh-remote+example.invalid", repo_path=str(repo), storage_key="a" * 32)
        control_atomic_json(store.path, value)
    clients = []

    class Client:
        def __init__(self, executable, codex_home, cwd, event):
            self.process = SimpleNamespace(pid=900 + len(clients), returncode=None)
            self.process.poll = lambda: self.process.returncode
            self.status = "idle"
            self.calls = []
            self.closed = False
            clients.append(self)

        def initialize(self):
            pass

        def request(self, method, parameters):
            self.calls.append((method, parameters))
            assert parameters["threadId"] == THREAD
            assert method in ("thread/read", "thread/resume")
            if method == "thread/resume":
                assert writer[0] is None
                writer[0] = self.process.pid
            return dict(thread=dict(id=THREAD, cwd=str(repo), status=dict(type=self.status)))

        def pump(self, timeout):
            if self.process.returncode is not None:
                raise AppServerError("app_server_exited")

        def close(self):
            self.closed = True
            if writer[0] == self.process.pid:
                writer[0] = None

    def make_agent(exclude=(), **options):
        return LinuxAutoWatchdog(
            (store.directory.parent.parent / "runtime" if node_local else tmp_path / "agent-runtime"),
            home, executable="fixture-codex", exclude=exclude, **options,
            store_factory=factory,
            owner_factory=lambda binding, **kwargs: LinuxThreadOwner(binding, client_factory=Client, **kwargs),
            service_factory=lambda runtime, **kwargs: SimpleNamespace(
                run_once=lambda: pytest.fail("unexpected cycle"),
                notifier=EnvironmentNotifier(runtime, config=NotificationConfig()),
            ),
        )

    agents = []

    def agent(exclude=(), **options):
        value = make_agent(exclude, **options)
        agents.append(value)
        return value

    yield store, local, writer, clock, clients, agent
    for dog in agents:
        for item in dog.controllers.values():
            if item["owner"].client is not None:
                item["owner"].client.close()
            item["locks"].close()


@pytest.mark.parametrize("scenario", [True], indirect=True)
def test_node_idle_release_ignores_foreign_changes_but_accepts_its_own_queued_reply(scenario):
    from codex_watchdog.control_state import control_publish_courier_association
    store, local, writer, clock, clients, make_agent = scenario
    dog = make_agent()
    cycles = []
    dog._cycle = lambda item: (cycles.append(True) or SimpleNamespace(status="completed"))
    assert dog.step()[0]["state"] == "observing"
    writer[0] = None
    assert dog.step()[0]["state"] == "owned"
    dog.controllers[THREAD]["owner"]._idle_since = -1000000
    assert dog.step()[0]["state"] == "parked"
    assert clients[0].closed and store.read()["node_parked"] is True
    count = len(cycles)
    # The home/transcript and Codex queue are shared with a different node.
    (store.codex_home / "sessions" / ROLLOUT).write_text('{"foreign":true}\n')
    queue_id = "99999999-aaaa-4bbb-8ccc-dddddddddddd"
    receipt = queue_native_reply(store, queue_id)
    assert dog.step()[0]["state"] == "parked"
    assert len(clients) == 1 and len(cycles) == count
    # Simulate a clean controller restart on the same boot; do not lose the gate.
    item = dog.controllers.pop(THREAD)
    item["store"].release_remote(item["token"], "absent")
    item["locks"].close()
    assert dog.step()[0]["state"] == "parked"
    assert len(clients) == 1 and len(cycles) == count
    # Publish the exact current-Q association after its durable node receipt.
    path = save_native_reply_receipt(store, receipt)
    original = path.read_bytes()
    assert dog.step()[0]["state"] == "parked"  # Receipt alone is no discovery lane.
    assert control_publish_courier_association(store.codex_home, receipt)["status"] == "published"
    assert dog.step()[0]["state"] == "owned"
    assert len(clients) == 2 and store.read()["node_parked"] is False
    assert path.read_bytes() == original
    with sqlite3.connect(store.codex_home / "queue_1.sqlite") as db:
        assert db.execute("SELECT id FROM queued_items WHERE thread_id=?", (THREAD,)).fetchall() == [(queue_id,)]


def test_host_observes_attached_thread_and_keeps_observation_after_idle_handback(scenario):
    store, local, writer, clock, clients, make_agent = scenario
    agent = make_agent()
    assert agent.step(observe=False)[0]["state"] == "observing"
    assert clients == []
    assert store.read()["owner"]["host_observer"] is True
    assert store.read()["epoch"] == 2
    from codex_watchdog.control_state import ControlError
    with pytest.raises(ControlError, match="stale_epoch"):
        store.detach(local)
    writer[0] = None
    owned = agent.step(observe=False)[0]
    assert owned["state"] == "owned" and owned["epoch"] == 2
    assert len(clients) == 1
    owner = agent.controllers[THREAD]["owner"]
    assert owner.binding.workspace(owner.binding.load()).session_id == THREAD
    assert store.read()["writer_pid"] == clients[0].process.pid
    owner.thread_status = clients[0].status = "active"
    assert store.attach("desktop-returned", "desktop-host", "remote") is None
    busy = agent.step(observe=False)[0]
    assert busy["state"] == "releasing"
    assert not clients[0].closed
    assert store.read()["epoch"] == 2
    owner.thread_status = clients[0].status = "idle"
    released = agent.step(observe=False)[0]
    assert released["state"] == "waiting_for_attach"
    assert clients[0].closed and writer[0] is None
    assert owner.binding.load()["state"] == "armed"
    writer[0] = 777
    assert store.attach("desktop-returned", "desktop-host", "vscode") is None
    assert agent.step(observe=False)[0]["state"] == "observing"
    assert store.read()["epoch"] == 2 and store.read()["state"] == "DETACHED_REMOTE"
    assert len(clients) == 1  # Never resume the VS Code writer.


@pytest.mark.parametrize("scenario", [True], indirect=True)
def test_slack_configured_native_controller_starts_and_restarts(scenario, monkeypatch):
    """Use the real store/service interface, including Slack listener startup."""
    from codex_watchdog.slack_poll import SlackReplyPoller

    store, local, writer, clock, clients, make_agent = scenario
    monkeypatch.setenv("CODEX_WATCHDOG_SLACK_BOT_TOKEN", "xoxb-fixture-not-real")
    monkeypatch.setenv("CODEX_WATCHDOG_SLACK_CHANNEL_ID", "C12345678")
    monkeypatch.setenv("CODEX_WATCHDOG_SLACK_ALLOWED_USER_IDS", "U12345678")
    monkeypatch.setenv("CODEX_WATCHDOG_SLACK_REPLY_MODE", "poll")
    calls = []
    monkeypatch.setattr(SlackReplyPoller, "_api", lambda *args: calls.append(args))
    agent = make_agent()
    agent.service_factory = linux_auto.MvpWatchdogService
    for _ in range(2):
        assert agent.step(observe=False)[0]["state"] == "observing"
        item = agent.controllers[THREAD]
        relay = item["service"].slack_reply_relay
        assert relay is not None and relay._poller.thread.is_alive()
        item["owner"].release_requested = True
        assert agent.step(observe=False)[0]["state"] == "released"
        assert THREAD not in agent.controllers and relay._poller is None
    assert not clients and not calls


@pytest.fixture
def lark_handoff(scenario):
    """CP170: a current ticket and its redundant target-free handoff copy."""
    from codex_watchdog.lark_mapping import LarkThreadStore
    from codex_watchdog.models import sha256_text
    from codex_watchdog.relay import RelayTarget

    store, local, writer, clock, clients, make_agent = scenario
    with store.guard(local) as value:
        # A remote routing path is POSIX even when the unit test runs on Windows.
        value["remote_target"]["repo_path"] = "/fixture/repo"
        control_atomic_json(store.path, value)
    runtime = Path(store.read()["runtime_path"])
    target = RelayTarget("control-" + sha256_text(THREAD + "\0" + str(store.repo_path))[:32],
                         THREAD, "remote_ssh", "ssh-remote+example.invalid", "/fixture/repo", "a" * 32)
    tickets = LarkThreadStore(runtime, "b" * 64)
    chat = "oc_fixture000001"
    envelopes = []
    for n in range(6):
        fingerprint = sha256_text("notice-" + str(n))
        tickets.prepare_notification(fingerprint, fingerprint)
        tickets.finish_notification(fingerprint, chat, "om_notice00000" + str(n), target)
        envelopes.extend(tickets.notification_mappings(fingerprint))
    # Persist copies when sent, including copies whose tickets were later retired.
    store.merge_relay_mappings(store.read(), envelopes)
    starts = []
    agent = make_agent()
    agent.service_factory = lambda runtime, **kwargs: SimpleNamespace(
        notifier=EnvironmentNotifier(runtime, config=NotificationConfig()),
        slack_reply_relay=SimpleNamespace(thread_store=tickets,
                                         start=lambda: starts.append(True), close=lambda: None))
    return agent, store, tickets, target, starts, clients, chat


def ticket_rows(store):
    with store.journal.transaction() as db:
        return db.execute("SELECT * FROM records ORDER BY namespace,kind,key").fetchall()


def test_current_lark_handoff_restart_keeps_exact_target_and_ticket_state(lark_handoff):
    agent, store, tickets, target, starts, clients, chat = lark_handoff
    assert all(v["ticket_schema"] == 1 and "target" not in v for v in store.relay_mappings())
    with tickets.journal.transaction() as db:
        assert len(tickets.journal.active(db)) == 4
    before = ticket_rows(tickets)
    for _ in range(2):
        assert agent.step(observe=False)[0]["state"] == "observing"
        assert ticket_rows(tickets) == before
        assert tickets.lookup_thread(chat, "om_notice000005").target == target
        agent.controllers[THREAD]["owner"].release_requested = True
        assert agent.step(observe=False)[0]["state"] == "released"
    # Admit once, retain an uncertain receipt, then restart once more.
    reply = dict(event_key="event-1", message_key="message-1", payload_sha256="c" * 64,
                 instruction_id="lark-reply-1", text="resume", chat_id=chat, parent_id="om_notice000005")
    assert tickets.claim_reply(**reply) == (True, None)
    tickets.finish_reply("event-1", state_value="uncertain", delivery_status="uncertain")
    before = ticket_rows(tickets)
    assert agent.step(observe=False)[0]["state"] == "observing"
    assert ticket_rows(tickets) == before
    assert tickets.claim_reply(**reply) == (False, "uncertain")
    assert tickets.claim_reply(**dict(reply, event_key="event-2", message_key="message-2")) == (False, "ticket_closed")
    with tickets.journal.transaction() as db:
        assert len(tickets.journal.active(db)) == 3
    assert len(starts) == 3 and not clients  # Never take over the VS Code writer.


@pytest.mark.parametrize("field,value", [
    ("workspace_id", "another-workspace"),
    ("thread_id", "99999999-aaaa-4bbb-8ccc-dddddddddddd"),
    ("remote_authority", "ssh-remote+another.invalid"),
    ("remote_repo_path", "/another/repo"),
    ("remote_storage_key", "c" * 32),
    ("event_fingerprint", "d" * 64),
    ("execution_locality", "process_local"),
])
def test_lark_handoff_restart_rejects_real_identity_mismatch(lark_handoff, field, value):
    from codex_watchdog.relay import RelayTarget
    agent, store, tickets, target, starts, clients, chat = lark_handoff
    journal = tickets.journal
    with journal.transaction() as db:
        key = tickets._address(chat, "om_notice000005")  # Still-valid N4 parent.
        entry = journal.get(db, "threads", key)
        if field == "event_fingerprint":
            entry[field] = value
        elif field == "execution_locality":
            entry["target"] = RelayTarget(target.workspace_id, THREAD, value).to_dict()
        else:
            entry["target"][field] = value
        journal.put(db, "threads", key, entry)
    before = ticket_rows(tickets)
    result = agent.step(observe=False)[0]
    assert result["state"] == "blocked"
    assert ticket_rows(tickets) == before and not agent.controllers and not starts and not clients


def test_evicted_lark_handoff_mismatch_does_not_gate_current_observation(lark_handoff):
    agent, store, tickets, target, starts, clients, chat = lark_handoff
    with tickets.journal.transaction() as db:
        key = tickets._address(chat, "om_notice000000")
        entry = tickets.journal.get(db, "threads", key)
        entry["target"]["workspace_id"] = "obsolete-other-workspace"
        tickets.journal.put(db, "threads", key, entry)
    before = ticket_rows(tickets)
    assert agent.step(observe=False)[0]["state"] == "observing"
    assert ticket_rows(tickets) == before and len(starts) == 1 and not clients
    assert tickets.lookup_thread(chat, "om_notice000005").target == target


def test_desktop_crash_takeover_and_remote_crash_restart_keep_same_thread(scenario):
    store, local, writer, clock, clients, make_agent = scenario
    first = make_agent()
    clock[0] += 21
    assert first.step(observe=False)[0]["state"] == "observing"
    writer[0] = None
    assert first.step(observe=False)[0]["epoch"] == 2
    item = first.controllers.pop(THREAD)
    # Process/stdio death releases kernel locks, but does not rewrite old state.
    item["owner"].client.close()
    item["locks"].close()
    assert item["owner"].binding.load()["state"] == "armed"
    restarted = make_agent()
    assert restarted.step(observe=False)[0]["state"] == "standby"
    clock[0] += 121
    result = restarted.step(observe=False)[0]
    assert result["state"] == "owned" and result["epoch"] == 3
    assert len(clients) == 2


def detached(scenario):
    store, local, writer, clock, clients, make_agent = scenario
    store.detach(local)
    writer[0] = None
    agent = make_agent()
    assert agent.step(observe=False)[0]["state"] == "owned"
    return agent, agent.controllers[THREAD]["owner"]


@pytest.mark.parametrize("transport", ["slack", "smtp", "fallback"])
def test_writer_loss_alert_and_recovery_use_configured_transport_once(scenario, monkeypatch, transport):
    store, local, writer, clock, clients, make_agent = scenario
    agent, owner = detached(scenario)
    messages = []

    def post(url, payload, timeout):
        if transport == "fallback":
            raise OSError("fixture provider unavailable")
        messages.append(json.loads(payload)["text"])
        return 200

    class Smtp:
        def ehlo(self): pass
        def send_message(self, message):
            messages.append(str(message))
            return {}
        def quit(self): pass

    config = NotificationConfig(
        slack_webhook_url="https://hooks.slack.invalid/fixture" if transport != "smtp" else None,
        smtp_host="smtp.invalid", smtp_sender="watchdog@example.invalid",
        smtp_recipients=("operator@example.invalid",), smtp_security="plain",
    )
    owner.health.notifier = EnvironmentNotifier(owner.binding.runtime, config=config,
        http_post=post, smtp_factory=lambda *args: Smtp())
    writer[0] = None
    first = agent.step(observe=False)[0]
    assert first["reason"] == "linux_writer_changed"
    assert first["notification"]["status"] == ("sent_fallback" if transport == "fallback" else "sent")
    assert first["notification"]["channel"] == ("slack" if transport == "slack" else "smtp")
    assert len(messages) == 1 and "can no longer watch or control" in messages[0]
    assert agent.step(observe=False)[0]["state"] == "blocked"
    assert len(messages) == 1 and len(clients) == 1
    assert len(clients[0].calls) == 2  # No retry/resume, fork, queue or turn start.
    writer[0] = clients[0].process.pid
    monkeypatch.setattr(agent, "_cycle", lambda item: SimpleNamespace(status="completed"))
    assert agent.step()[0]["state"] == "owned"
    assert len(messages) == 2 and "again" in messages[1]
    agent.step()
    assert len(messages) == 2
    assert len(list((store.directory / "effects").glob("*.json"))) == 2


def test_missing_thread_metadata_still_reports_under_original_capability(scenario):
    store, local, writer, clock, clients, make_agent = scenario
    agent, owner = detached(scenario)
    messages = []
    owner.health.notifier = EnvironmentNotifier(owner.binding.runtime,
        config=NotificationConfig(slack_webhook_url="https://hooks.slack.invalid/fixture"),
        http_post=lambda *args: messages.append(args) or 200)
    with sqlite3.connect(owner.binding.codex_home / "state_5.sqlite") as db:
        db.execute("DELETE FROM threads WHERE id=?", (THREAD,))
    assert agent.step()[0]["notification"]["status"] == "sent"
    assert agent.step()[0]["reason"] == "linux_exact_thread_unavailable"
    assert len(messages) == 1 and len(clients) == 1
    assert store.read()["epoch"] == 2


def test_stale_or_expired_owner_cannot_send_health_alert_or_change_health_state(scenario, monkeypatch):
    from codex_watchdog import control_state
    store, local, writer, clock, clients, make_agent = scenario
    monkeypatch.setattr(control_state, "control_kernel_owner", lambda path: writer[0])
    agent, owner = detached(scenario)
    clock[0] += 121
    writer[0] = None
    assert agent.step()[0]["notification"]["status"] == "blocked"
    assert not owner.health.path.exists()
    replacement = store.claim_remote("replacement", "remote-host", "absent")
    assert replacement["epoch"] == 3
    before = store.path.read_bytes()
    assert agent.step()[0]["reason"] == "control_stale_epoch"
    assert not owner.health.path.exists() and store.path.read_bytes() == before


def test_normal_handback_does_not_create_loss_alert(scenario):
    store, local, writer, clock, clients, make_agent = scenario
    agent, owner = detached(scenario)
    assert store.attach("desktop-returned", "desktop-host", "remote") is None
    assert agent.step(observe=False)[0]["state"] == "waiting_for_attach"
    assert not owner.health.path.exists()
    assert not list((store.directory / "effects").glob("*.json"))


@pytest.mark.parametrize("scenario", [False, True], indirect=True)
def test_idle_parking_retains_host_epoch_and_completion_observation(scenario, monkeypatch):
    store, _, writer, _, clients, _ = scenario
    agent, owner = detached(scenario)
    epoch = store.read()["epoch"]
    observed = []
    monkeypatch.setattr(agent, "_cycle", lambda item: observed.append(item["token"]) or SimpleNamespace(status="completed"))
    owner._idle_since -= 6
    assert agent.step()[0]["state"] == "parked"
    assert clients[0].closed and writer[0] is None
    assert store.read()["writer_pid"] is None
    assert store.read()["owner"]["host_observer"] is True
    assert store.read()["attached_request"] is None
    assert agent.step()[0]["state"] == "parked"
    assert len(clients) == 1 and len(observed) == 2
    assert store.read()["epoch"] == epoch
    writer[0] = 777
    assert agent.step()[0]["state"] == "observing"
    assert len(clients) == 1 and store.read()["epoch"] == epoch


def test_host_cycle_does_not_implicitly_probe_the_saved_pending_wake(scenario):
    store, _, _, _, _, _ = scenario
    agent, _ = detached(scenario)
    item = agent.controllers[THREAD]
    with store.guard(item["token"]) as value:
        value["remote_state"] = dict(pending_instruction_id="git-attention:fixture", retained=True)
        control_atomic_json(store.path, value)
    calls = []
    before = store.path.read_bytes()

    def probe(target, token, **options):
        calls.append((target, token, options))
        return dict(status="ok", control=dict(state=store.read()["remote_state"]))

    item["service"].remote_control = SimpleNamespace(probe=probe)
    item["service"]._run_remote_owned = lambda target, cycle, **options: options
    result = agent._cycle(item)
    assert calls[0][2] == {}
    assert "wake" not in result["initial_probe"]
    assert result["initial_state"]["pending_instruction_id"] == "git-attention:fixture"
    assert result["initial_state"]["retained"] is True
    assert store.path.read_bytes() == before


@pytest.mark.parametrize("scenario", [True], indirect=True)
def test_history_changed_during_probe_does_not_gate_independent_current_work(scenario):
    store, _, writer, _, _, _ = scenario
    agent, owner = detached(scenario)
    owner._idle_since -= 6
    agent.step(observe=False)
    assert writer[0] is None
    item = agent.controllers[THREAD]
    rollout = store.codex_home / "sessions" / ROLLOUT

    def changed_probe(*args, **kwargs):
        rollout.write_text('{"foreign":true}\n')
        return dict(status="ok", control=dict(state={}))

    item["service"].remote_control = SimpleNamespace(probe=changed_probe)
    calls = []
    item["service"]._run_remote_owned = lambda *a, **k: (calls.append(k) or SimpleNamespace(status="completed"))
    native_queue = (store.codex_home / "queue_1.sqlite").read_bytes()
    old_owner = store.path.read_bytes()
    with item["observation"].guard(rollout_stamp=owner.rollout_stamp) as admitted:
        assert admitted
        assert agent._cycle(item).status == "completed"
    assert len(calls) == 1 and calls[0]["initial_state"]["session_id"] == THREAD
    assert writer[0] is None
    assert store.path.read_bytes() == old_owner
    assert (store.codex_home / "queue_1.sqlite").read_bytes() == native_queue


def test_host_git_courier_rechecks_admission_but_preserves_slack_relay(tmp_path):
    from codex_watchdog.control_state import ControlBusy
    adapter = linux_auto.HostRemoteAdapter(tmp_path)
    dispatched = []
    adapter._dispatch_wake = lambda request, session: dispatched.append(request["instruction_id"])

    def changed(**kwargs):
        assert kwargs == {"active_control": None}
        raise ControlBusy("control_node_observation_history_changed")

    adapter.git_admission_check = changed
    for instruction in ("git:commit", "git-attention:blocker"):
        with pytest.raises(ControlBusy, match="history_changed"):
            adapter.namespace["dispatch_wake"](dict(instruction_id=instruction), THREAD)
    adapter.namespace["dispatch_wake"](dict(instruction_id="slack:reply"), THREAD)
    assert dispatched == ["slack:reply"]


def test_failed_alert_does_not_become_successful_suppression(scenario):
    store, local, writer, clock, clients, make_agent = scenario
    agent, owner = detached(scenario)
    sends = []

    def fail(*args):
        sends.append(1)
        raise OSError("fixture secret must not appear in health status")

    owner.health.notifier = EnvironmentNotifier(owner.binding.runtime,
        config=NotificationConfig(slack_webhook_url="https://hooks.slack.invalid/fixture"), http_post=fail)
    writer[0] = None
    assert agent.step()[0]["notification"]["status"] == "delivery_failed"
    assert agent.step()[0]["notification"]["status"] == "suppressed"
    assert sends == [1]  # Never replay an external send with an uncertain outcome.
    state = json.loads(owner.health.path.read_text())
    assert not state["pending"] and "fixture secret" not in owner.health.path.read_text()


def test_loss_alert_survives_remote_process_restart_without_resending(scenario, monkeypatch):
    store, local, writer, clock, clients, make_agent = scenario
    agent, owner = detached(scenario)
    sends = []
    notifier = EnvironmentNotifier(owner.binding.runtime,
        config=NotificationConfig(slack_webhook_url="https://hooks.slack.invalid/fixture"),
        http_post=lambda *args: sends.append(args) or 200)
    owner.health.notifier = notifier
    writer[0] = None
    assert agent.step()[0]["notification"]["status"] == "sent"
    item = agent.controllers.pop(THREAD)
    item["owner"].client.close()
    item["locks"].close()
    clock[0] += 121
    restarted = make_agent()
    assert restarted.step(observe=False)[0]["state"] == "owned"
    replacement = restarted.controllers[THREAD]["owner"]
    replacement.health.notifier = notifier
    writer[0] = None
    assert restarted.step()[0]["notification"]["status"] == "sent"
    assert len(sends) == 1
    writer[0] = replacement.client.process.pid
    monkeypatch.setattr(restarted, "_cycle", lambda item: SimpleNamespace(status="completed"))
    restarted.step()
    assert len(sends) == 2


@pytest.mark.parametrize("busy", [False, True])
def test_observation_failure_reports_but_brief_contention_does_not(scenario, monkeypatch, busy):
    from codex_watchdog.control_state import ControlBusy, ControlError
    agent, owner = detached(scenario)

    def fail(item):
        raise (ControlBusy("control_operation_in_progress") if busy else ControlError("control_probe_failed"))

    monkeypatch.setattr(agent, "_cycle", fail)
    result = agent.step()[0]
    assert result["state"] == "blocked"
    assert owner.health.path.exists() is not busy
    if not busy:
        assert result["notification"]["status"] == "audit_only"


def test_ended_uncertain_alert_is_terminal_and_is_never_replayed(scenario):
    store, local, writer, clock, clients, make_agent = scenario
    agent, owner = detached(scenario)
    attempts = []

    class UncertainNotifier:
        def notify(self, event):
            attempts.append(event)
            raise RuntimeError("fixture interrupted before recording an external outcome")

    owner.health.notifier = UncertainNotifier()
    writer[0] = None
    assert agent.step()[0]["notification"]["status"] == "uncertain"
    assert store.read()["external_effect"] is None
    assert agent.step()[0]["notification"]["duplicate"]
    assert len(attempts) == 1


def test_handback_racing_observation_does_not_raise_a_loss_alert(scenario, monkeypatch):
    from codex_watchdog.control_state import ControlError
    store, local, writer, clock, clients, make_agent = scenario
    agent, owner = detached(scenario)

    def handback(item):
        assert store.attach("returning-desktop", "desktop-host", "remote") is None
        raise ControlError("control_handback_pending")

    monkeypatch.setattr(agent, "_cycle", handback)
    assert "notification" not in agent.step()[0]
    assert not owner.health.path.exists()
    assert agent.step(observe=False)[0]["state"] == "waiting_for_attach"
    assert all(call[1]["threadId"] == THREAD for client in clients for call in client.calls)
    assert not any(call[0] in ("thread/start", "turn/start") for client in clients for call in client.calls)


def test_excluded_workspace_never_binds_or_opens_a_writer(scenario):
    store, local, writer, clock, clients, make_agent = scenario
    before = store.path.read_bytes()
    agent = make_agent(exclude=(Path(store.repo_path).name,))
    assert agent.step(observe=False) == []
    assert clients == []
    assert store.path.read_bytes() == before


def test_second_remote_process_stays_standby(scenario):
    store, local, writer, clock, clients, make_agent = scenario
    store.detach(local)
    writer[0] = None
    first, second = make_agent(), make_agent()
    assert first.step(observe=False)[0]["state"] == "owned"
    assert second.step(observe=False)[0]["state"] == "standby"
    assert len(clients) == 1 and store.read()["epoch"] == 2


@pytest.mark.skipif(sys.platform == "win32", reason="host helper requires an absolute POSIX repository path")
def test_attached_completion_is_sent_by_host_once_without_resuming_vscode(scenario):
    from codex_watchdog.mvp_service import MvpWatchdogService
    from codex_watchdog.control_state import ControlError
    from datetime import datetime, timedelta, timezone
    now = [datetime.now(timezone.utc)]
    completed_at = [(now[0] - timedelta(minutes=1)).isoformat()]
    completed_turn = ["77777777-1111-4333-8444-555555555555"]
    store, local, writer, clock, clients, make_agent = scenario
    agent = make_agent()
    sent = []

    def service_factory(runtime, **kwargs):
        ns = kwargs["remote_ssh_adapter"].namespace
        ns["ControlStore"] = lambda *args: store
        ns["ControlError"] = ControlError
        ns["control_exact_thread"] = lambda repo, thread: repo == store.repo_path and thread == THREAD
        ns["git_observation"] = lambda repo: dict(status="observed", topology="equal", blockers=[],
                                                  head_oid="a" * 40, upstream_oid="a" * 40)
        ns["rollout_completion"] = lambda thread: dict(
            turn_id=completed_turn[0], completed_at=completed_at[0], final_output="yes",
            final_output_sha256="8a798890fe93817163b10b5f7bd2ca4d25d84c52739a645a889c173eee7d9d3d",
            final_output_chars=3,
        )
        notifier = EnvironmentNotifier(runtime,
            config=NotificationConfig(slack_webhook_url="https://hooks.slack.invalid/host"),
            http_post=lambda url, payload, timeout: sent.append(json.loads(payload)["text"]) or 200,
            clock=lambda: now[0].timestamp())
        return MvpWatchdogService(runtime, notifier=notifier, clock=lambda: now[0], **kwargs)

    agent.service_factory = service_factory
    result = agent.step()[0]
    assert result["state"] == "observing", result
    assert sent == []  # Upgrade baselines preexisting completion without backfill.
    now[0] += timedelta(minutes=2)
    completed_at[0] = (now[0] - timedelta(minutes=1)).isoformat()
    completed_turn[0] = "88888888-1111-4333-8444-555555555555"
    assert agent.step()[0]["state"] == "observing"
    assert len(sent) == 1 and sent[0].rstrip().endswith("yes")
    assert store.read()["owner"]["instance"] == agent.instance
    assert store.read()["remote_state"]["last_completion_turn"] == completed_turn[0]
    assert writer[0] == 777 and clients == []
    assert agent.step()[0]["state"] == "observing"
    assert len(sent) == 1
    with pytest.raises(ControlError, match="stale_epoch"):
        store.prepare_notification(local, "desktop-copy", "desktop-copy")
    assert len(list((store.directory / "effects").glob("*.json"))) == 1


def test_expired_observer_reacquires_after_desktop_fallback_without_resuming(scenario):
    store, local, writer, clock, clients, make_agent = scenario
    agent = make_agent()
    assert agent.step(observe=False)[0]["state"] == "observing"
    clock[0] += 121
    assert store.attach("fallback", "desktop-host", "vscode")["epoch"] == 3
    assert agent.step(observe=False)[0]["reason"] == "control_stale_epoch"
    assert not agent.controllers and not clients
    result = agent.step(observe=False)[0]
    assert result["state"] == "observing" and result["epoch"] == 4
    assert not clients and writer[0] == 777


def test_stopping_observer_releases_authority_without_touching_vscode(scenario):
    store, local, writer, clock, clients, make_agent = scenario
    agent = make_agent()
    assert agent.step(observe=False)[0]["state"] == "observing"
    agent.stopping = True
    assert agent.step(observe=False)[0]["state"] == "released"
    assert writer[0] == 777 and not clients and not agent.controllers
    assert store.attach("desktop", "desktop-host", "vscode")["epoch"] == 3


def _select_foreign_observer(item):
    observation = item["observation"]
    selected = json.loads(observation.path.read_text())
    selected.update(node="node-b.example", boot_id="foreign-boot", writer_live=False)
    selected["relay_owner"].update(node=selected["node"], boot_id=selected["boot_id"])
    control_atomic_json(observation.path, selected)
    return observation.path.read_bytes()


@pytest.mark.parametrize("scenario", [True], indirect=True)
@pytest.mark.parametrize("request_kind", ("stop", "operator_pause", "owner_release"))
@pytest.mark.parametrize("writer_kind", ("absent", "vscode"))
def test_foreign_observer_selection_cannot_starve_release_only_owner_step(
        scenario, monkeypatch, request_kind, writer_kind):
    from concurrent.futures import ThreadPoolExecutor
    from codex_watchdog.control_state import ControlBusy
    from codex_watchdog.node_observation import observation_lock
    store, _, writer, _, clients, make_agent = scenario
    agent = make_agent()
    assert agent.step(observe=False)[0]["state"] == "observing"
    item = agent.controllers[THREAD]
    owner = item["owner"]
    selected = _select_foreign_observer(item)
    writer[0] = None if writer_kind == "absent" else 777
    if request_kind == "stop":
        agent.stopping = True
    elif request_kind == "operator_pause":
        with store.guard(item["token"]) as value:
            value["auto_paused"] = True
            control_atomic_json(store.path, value)
    else:
        owner.release_requested = True
    monkeypatch.setattr(agent, "_cycle", lambda item: pytest.fail("release must not run observation work"))
    step = owner.step
    attempts = []

    def release_step(**options):
        assert owner.release_requested is True and options == {"observe": False}
        def competing_admission():
            with pytest.raises(ControlBusy, match="observation_busy"):
                with observation_lock(item["observation"].lock_path):
                    pytest.fail("release must retain the shared current-operation fence")
        with ThreadPoolExecutor(max_workers=1) as pool:
            pool.submit(competing_admission).result(timeout=2)
        attempts.append(True)
        return step(**options)

    monkeypatch.setattr(owner, "step", release_step)

    result = agent.step()[0]

    assert result["state"] == "released", result
    assert not agent.controllers and not clients
    assert writer[0] == (None if writer_kind == "absent" else 777)
    assert owner.resume_requested is False and owner.binding.load()["state"] == "released"
    assert item["observation"].path.read_bytes() == selected
    assert store.read()["owner"] is None
    assert attempts == [True]


@pytest.mark.parametrize("scenario", [True], indirect=True)
@pytest.mark.parametrize("current_work", ("active", "queued", "idle"))
def test_release_only_foreign_standby_preserves_actual_native_work_until_idle(
        scenario, monkeypatch, current_work):
    store, _, writer, _, clients, _ = scenario
    agent, owner = detached(scenario)
    item = agent.controllers[THREAD]
    selected = _select_foreign_observer(item)
    client = clients[0]
    if current_work == "active":
        owner.thread_status = client.status = "active"
    elif current_work == "queued":
        with sqlite3.connect(store.codex_home / "queue_1.sqlite") as db:
            db.execute("INSERT INTO queued_items VALUES (?,?,'{}')", ("current-work", THREAD))
    agent.stopping = True
    monkeypatch.setattr(agent, "_cycle", lambda item: pytest.fail("release must not admit external work"))

    result = agent.step()[0]

    assert result["state"] == ("released" if current_work == "idle" else "releasing"), result
    assert item["observation"].path.read_bytes() == selected
    assert [method for method, _ in client.calls].count("thread/resume") == 1
    if current_work != "idle":
        assert agent.controllers[THREAD] is item and not client.closed
        assert writer[0] == client.process.pid
        if current_work == "queued":
            with sqlite3.connect(store.codex_home / "queue_1.sqlite") as db:
                assert db.execute("SELECT id FROM queued_items WHERE thread_id=?", (THREAD,)).fetchall() == [("current-work",)]
                db.execute("DELETE FROM queued_items WHERE thread_id=?", (THREAD,))
        owner.thread_status = client.status = "idle"
        assert agent.step()[0]["state"] == "released"
    assert not agent.controllers and client.closed and writer[0] is None
    assert len(clients) == 1 and item["observation"].path.read_bytes() == selected


def test_operator_release_stays_paused_until_explicit_bind(scenario, monkeypatch):
    from codex_watchdog import control_state
    from codex_watchdog.control_state import ControlError
    store, local, writer, clock, clients, make_agent = scenario
    agent = make_agent()
    monkeypatch.setattr(control_state, "ControlStore", lambda *a, **kw: store)
    monkeypatch.setattr(linux_auto, "ControlStore", lambda *a, **kw: store)
    store.detach(local)
    writer[0] = None
    agent.step(observe=False)
    binding = agent.controllers[THREAD]["owner"].binding
    workspace = binding.workspace(binding.load())
    # A stale worker cannot bypass its capability by directly changing binding state.
    with pytest.raises(ControlError, match="capability_required"):
        binding.set_state("released")
    with pytest.raises(ControlError, match="capability_required"):
        binding.bind(workspace, 60)
    binding.request_release()
    assert agent.step(observe=False)[0]["state"] == "released"
    assert agent.step(observe=False)[0]["state"] == "standby"
    assert len(clients) == 1 and store.read()["auto_paused"]
    linux_auto.bind_for_operator(binding, workspace, 60)
    assert not store.read()["auto_paused"]
    assert agent.step(observe=False)[0]["state"] == "owned"
    assert len(clients) == 2


def test_exited_backend_releases_stale_claim_and_recovers_same_thread(scenario):
    store, local, writer, clock, clients, make_agent = scenario
    agent, owner = detached(scenario)
    exited = clients[0]
    exited.process.returncode = -15
    writer[0] = None
    result = agent.step(observe=False)[0]
    assert result["reason"] == "app_server_exited"
    assert json.loads(owner.status_path.read_text())["owner_state"] == "recovering"
    assert not agent.controllers and exited.closed
    assert store.read()["owner"] is None and store.read()["writer_pid"] is None
    desktop = store.attach("returning-desktop", "desktop-host", "absent")
    assert desktop is not None  # A dead controller cannot block its workspace.
    assert agent.step(observe=False)[0]["state"] == "recovering"
    agent.retry_after[THREAD] = 0
    assert agent.step(observe=False)[0]["state"] == "owned"
    assert len(clients) == 2
    assert all(params["threadId"] == THREAD for client in clients for _, params in client.calls)
    assert not any(method == "turn/start" for client in clients for method, _ in client.calls)


def test_exited_backend_preserves_replacement_vscode_writer(scenario):
    store, local, writer, clock, clients, make_agent = scenario
    agent, owner = detached(scenario)
    clients[0].process.returncode = -9
    writer[0] = 777
    assert agent.step(observe=False)[0]["reason"] == "app_server_exited"
    assert not agent.controllers and writer[0] == 777
    assert agent.step(observe=False)[0]["state"] == "observing"
    assert len(clients) == 1 and writer[0] == 777


def test_failed_monitor_does_not_renew_forever_or_close_live_backend(scenario):
    store, local, writer, clock, clients, make_agent = scenario
    agent, owner = detached(scenario)
    writer[0] = None  # Uncertain writer loss; the owned child is still alive.
    assert agent.step(observe=False)[0]["state"] == "blocked"
    expires = store.read()["owner"]["expires"]
    clock[0] += 60
    assert agent.step(observe=False)[0]["state"] == "blocked"
    assert store.read()["owner"]["expires"] == expires
    assert not clients[0].closed and len(clients) == 1
    assert json.loads(owner.status_path.read_text())["reason"] == "linux_writer_changed"


def test_recovering_observer_renews_verified_owner_and_resumes_without_second_writer(scenario, monkeypatch):
    store, local, writer, clock, clients, make_agent = scenario
    agent, owner = detached(scenario)
    client = clients[0]
    original = client.pump
    def interrupted(**kw):raise AppServerError("app_server_read_error")
    client.pump = interrupted
    assert agent.step(observe=False)[0]["state"] == "recovering"
    expires = store.read()["owner"]["expires"]
    clock[0] += 60
    assert agent.step(observe=False)[0]["state"] == "recovering"
    assert store.read()["owner"]["expires"] > expires
    assert json.loads(owner.health.path.read_text())["health"] == "recovering"
    client.pump = original
    monkeypatch.setattr(agent, "_cycle", lambda item: SimpleNamespace(status="completed"))
    assert agent.step()[0]["state"] == "owned"
    assert json.loads(owner.health.path.read_text())["health"] == "healthy"
    assert len(clients) == 1 and not client.closed and writer[0] == client.process.pid


@pytest.mark.parametrize("exited", [False, True])
def test_readonly_initialization_failure_rebuilds_with_backoff(scenario, monkeypatch, exited):
    store, local, writer, clock, clients, make_agent = scenario
    store.detach(local);writer[0] = None;agent = make_agent()
    original = LinuxThreadOwner._resume
    def fail(owner, workspace):
        owner.resume_requested = False
        owner.client = owner.client_factory(owner.executable, owner.binding.codex_home, workspace.repo_root, owner._event)
        owner.client.process.returncode = 1 if exited else None
        original_close = owner.client.close
        def close_once():
            assert not owner.client.closed
            original_close()
        owner.client.close = close_once
        raise AppServerError("app_server_exited")
    monkeypatch.setattr(LinuxThreadOwner, "_resume", fail)
    assert agent.step(observe=False)[0]["state"] == "recovering"
    assert not agent.controllers and THREAD not in agent.failed_resumes
    assert agent.step(observe=False)[0]["reason"] == "app_server_retry_backoff"
    monkeypatch.setattr(LinuxThreadOwner, "_resume", original);agent.retry_after[THREAD] = 0
    assert agent.step(observe=False)[0]["state"] == "owned"
    assert len(clients) == 2 and clients[0].closed
    assert all(params["threadId"] == THREAD for c in clients for _, params in c.calls)


@pytest.mark.parametrize("exited", [False, True])
def test_expired_lease_drain_reaps_only_a_proven_exited_real_child(scenario, exited):
    store, local, writer, clock, clients, make_agent = scenario
    agent, owner = detached(scenario)
    script = "pass" if exited else "import sys; sys.stdin.read()"
    child = subprocess.Popen([sys.executable, "-c", script], stdin=subprocess.PIPE)
    clients[0].process = child
    try:
        if exited:
            # Confirm native exit without poll()/wait() filling Popen.returncode.
            if sys.platform == "win32":
                import ctypes
                assert ctypes.windll.kernel32.WaitForSingleObject(
                    ctypes.c_void_p(int(child._handle)), 5000
                ) == 0
            elif hasattr(os, "waitid") and hasattr(os, "WNOWAIT"):
                os.waitid(os.P_PID, child.pid, os.WEXITED | os.WNOWAIT)
            else:
                pytest.skip("requires a non-reaping native exit check")
        assert child.returncode is None
        writer[0] = None
        agent.controllers[THREAD]["failed"] = True
        clock[0] += 121
        agent.stopping = True
        before = store.path.read_bytes()
        result = agent.step(observe=False)[0]
        assert result["reason"] == "control_lease_expired"
        assert clients[0].closed is exited
        assert (THREAD not in agent.controllers) is exited
        # Retiring in-process resources must not rewrite an expired capability.
        assert store.path.read_bytes() == before
    finally:
        if child.poll() is None:
            child.terminate()
        child.wait(timeout=5)
        child.stdin.close()


@pytest.mark.parametrize("matches", [False, True])
def test_repository_scope_selects_exact_path_and_keeps_native_thread_identity(scenario, matches):
    store, local, writer, clock, clients, make_agent = scenario
    selected = Path(store.repo_path) if matches else Path(store.repo_path).parent / "other" / Path(store.repo_path).name
    agent = make_agent(repos=(str(selected),))
    before = store.path.read_bytes()
    result = agent.step(observe=False)
    if matches:
        assert result[0]["state"] == "observing"
        assert set(agent.controllers) == {THREAD}
    else:
        assert result == [] and store.path.read_bytes() == before
    assert not clients and writer[0] == 777


def test_repository_scope_includes_new_registered_thread_without_merging_siblings(scenario):
    store, local, writer, clock, clients, make_agent = scenario
    second = "22222222-3333-4444-8555-666666666666"
    home = store.directory.parent.parent
    repo = Path(store.repo_path)
    rollout = home / "sessions" / "second.jsonl"
    rollout.write_text("{}\n")
    with sqlite3.connect(home / "state_5.sqlite") as db:
        db.execute("INSERT INTO threads VALUES (?,?,'vscode','user',0,?)", (second, str(repo), str(rollout)))
    other = ControlStore(home, second, repo, clock=lambda: clock[0], boot_id="boot")
    token = other.attach("other-desktop", "desktop-host", "vscode")
    with other.guard(token) as value:
        value["runtime_path"] = str(other.directory / "runtime")
        value["remote_target"] = dict(authority="ssh-remote+example.invalid", repo_path=str(repo), storage_key="a" * 32)
        control_atomic_json(other.path, value)
    agent = make_agent(repos=(str(repo),))
    assert [row["state"] for row in agent.step(observe=False)] == ["observing", "observing"]
    assert set(agent.controllers) == {THREAD, second}
    assert len({item["target"].workspace_id for item in agent.controllers.values()}) == 2
    assert {item["owner"].binding.load()["thread_id"] for item in agent.controllers.values()} == {THREAD, second}
    assert not clients and writer[0] == 777


def test_initial_resume_exit_is_not_retried_until_native_attachment(scenario, monkeypatch):
    store, local, writer, clock, clients, make_agent = scenario
    store.detach(local)
    writer[0] = None
    agent = make_agent()
    original = LinuxThreadOwner._resume

    def fail(owner, workspace):
        owner.resume_requested = True  # The request crossed the side-effect boundary.
        owner.client = owner.client_factory(owner.executable, owner.binding.codex_home, workspace.repo_root, owner._event)
        owner.client.process.returncode = 1
        raise AppServerError("app_server_exited")

    monkeypatch.setattr(LinuxThreadOwner, "_resume", fail)
    assert agent.step(observe=False)[0]["reason"] == "app_server_exited"
    assert not agent.controllers and store.read()["owner"] is None
    monkeypatch.setattr(LinuxThreadOwner, "_resume", original)
    assert agent.step(observe=False)[0]["state"] == "blocked"
    assert len(clients) == 1
    writer[0] = 777
    assert agent.step(observe=False)[0]["state"] == "observing"
    assert len(clients) == 1


def test_exited_backend_can_recover_after_ended_uncertain_notification(scenario, monkeypatch):
    store, local, writer, clock, clients, make_agent = scenario
    agent, owner = detached(scenario)
    class UncertainNotifier:
        def notify(self, event):
            raise RuntimeError("interrupted notification")
    owner.health.notifier = UncertainNotifier()
    clients[0].process.returncode = -15
    writer[0] = None
    result = agent.step(observe=False)[0]
    assert result["notification"]["status"] == "uncertain"
    assert store.read()["external_effect"] is None and not agent.controllers
    agent.retry_after.clear()
    monkeypatch.setattr(agent, "_cycle", lambda item: SimpleNamespace(status="completed"))
    assert agent.step()[0]["state"] == "owned"
    assert store.read()["external_effect"] is None and len(clients) == 2


def test_owner_loop_preserves_unknown_sender_without_gating_existing_writer(scenario, monkeypatch):
    from codex_watchdog.notification_attempts import local_attempt
    from codex_watchdog.notifications import NotificationEvent
    store, local, writer, clock, clients, make_agent = scenario
    agent, owner = detached(scenario)
    token = agent.controllers[THREAD]["token"]
    runtime = owner.binding.runtime
    event = NotificationEvent("fixture", "stopped", "crash-left", "Fixture", "Fixture")
    attempt = local_attempt(runtime, store)
    with attempt.lease():
        intent = attempt.start(token, event.event_fingerprint())
        store.prepare_notification(token, intent["fingerprint"], intent["fingerprint"],
                                   intent["operation_id"], intent["sender"])
    saved_intent = attempt.path.read_bytes()
    saved_effect = store.read()["external_effect"]
    receipt_path = store.effect_path("notification", intent["fingerprint"])
    saved_receipt = receipt_path.read_bytes()
    # Normal observation does not scan, relabel or resend old uncertain work.
    owner.health.notifier = SimpleNamespace(notify=lambda _: pytest.fail("unexpected alert"))
    cycles = []
    monkeypatch.setattr(agent, "_cycle", lambda item: cycles.append(item["token"]) or SimpleNamespace(status="completed"))
    assert agent.step()[0]["state"] == "owned"
    assert store.read()["external_effect"] == saved_effect and cycles == [token]
    assert len(clients) == 1 and not clients[0].closed
    assert attempt.path.read_bytes() == saved_intent
    assert receipt_path.read_bytes() == saved_receipt


def test_auto_cli_passes_repository_scope(scenario, monkeypatch):
    from codex_watchdog import cli
    from codex_watchdog import messaging_setup
    monkeypatch.setattr(messaging_setup, "prepare_launch", lambda *a, **kw: {})
    store, local, writer, clock, clients, make_agent = scenario
    calls = []
    class Agent:
        def __init__(self, *args, **kwargs):
            calls.append(kwargs)
        def run(self, *args, **kwargs):
            return 0
    monkeypatch.setattr(linux_auto, "LinuxAutoWatchdog", Agent)
    assert cli.main(["--runtime", str(store.directory / "runtime"), "--codex-home", str(store.directory.parent.parent),
                     "linux-auto-run", "--repo", store.repo_path]) == 0
    assert calls[0]["repos"] == [Path(store.repo_path)]
    assert calls[0]["threads"] == []


@pytest.mark.skipif(sys.platform == "win32", reason="host helper requires an absolute POSIX repository path")
def test_large_frame_recovers_exact_owner_and_notifies_completion_once(scenario, monkeypatch, tmp_path):
    from codex_watchdog.app_server import StdioAppServer
    from codex_watchdog.mvp_service import MvpWatchdogService
    from codex_watchdog.control_state import ControlError
    from datetime import datetime, timedelta, timezone
    now = [datetime.now(timezone.utc)]
    completed_at = [(now[0] - timedelta(minutes=1)).isoformat()]
    completed_turn = "77777777-1111-4333-8444-555555555555"
    store, local, writer, clock, clients, make_agent = scenario
    events, sent, requests = [], [], []
    script = tmp_path / "server.py"
    script.write_text('''
import json,sys,os
resumed=False
for line in sys.stdin:
    r=json.loads(line)
    if "id" not in r: continue
    method=r["method"]
    if method=="initialize": result={}
    else:
        thread=r["params"]["threadId"]
        if method=="thread/read" and resumed:
            resumed=False
            print(json.dumps({"method":"codex/event/item_completed","params":{"private":"x"*(3*1024*1024)}}),flush=True)
            print(json.dumps({"method":"turn/completed","params":{"threadId":thread,"turn":{"id":"large-frame-turn"}}}),flush=True)
        result={"thread":{"id":thread,"cwd":os.getcwd(),"status":{"type":"idle"}}}
        if method=="thread/resume": resumed=True
    print(json.dumps({"id":r["id"],"result":result}),flush=True)
''')
    original_popen = subprocess.Popen
    def launch(argv, **kwargs):
        if argv[0] == "fixture-codex":
            argv = [sys.executable, "-u", str(script)]
        return original_popen(argv, **kwargs)
    monkeypatch.setattr(subprocess, "Popen", launch)
    class Client(StdioAppServer):
        def __init__(self, executable, home, cwd, event):
            super().__init__(executable, home, cwd, lambda e: (events.append(e), event(e)))
            clients.append(self)
        def request(self, method, params, **kwargs):
            requests.append((method, params))
            result = super().request(method, params, **kwargs)
            if method == "thread/resume": writer[0] = self.process.pid
            return result
        def close(self):
            super().close()
            if writer[0] == self.process.pid: writer[0] = None
    agent = make_agent()
    agent.owner_factory = lambda binding, **kw: LinuxThreadOwner(binding, client_factory=Client, **kw)
    def factory(runtime, **kwargs):
        ns = kwargs["remote_ssh_adapter"].namespace
        ns["ControlStore"] = lambda *a: store
        ns["ControlError"] = ControlError
        ns["control_exact_thread"] = lambda repo, thread: repo == store.repo_path and thread == THREAD
        ns["git_observation"] = lambda repo: dict(status="observed", topology="equal", blockers=[], head_oid="a"*40, upstream_oid="a"*40)
        ns["rollout_completion"] = lambda thread: (dict(turn_id=completed_turn, completed_at=completed_at[0], final_output="yes",
            final_output_sha256="8a798890fe93817163b10b5f7bd2ca4d25d84c52739a645a889c173eee7d9d3d", final_output_chars=3)
            if any(e.get("method") == "turn/completed" for e in events) else None)
        notifier = EnvironmentNotifier(runtime, config=NotificationConfig(slack_webhook_url="https://hooks.slack.invalid/host"),
            http_post=lambda url, payload, timeout: sent.append(json.loads(payload)["text"]) or 200,
            clock=lambda: now[0].timestamp())
        return MvpWatchdogService(runtime, notifier=notifier, clock=lambda: now[0], **kwargs)
    agent.service_factory = factory
    store.detach(local); writer[0] = None
    assert agent.step()[0]["state"] == "owned"  # Baseline before the new terminal event.
    client = clients[0]
    now[0] += timedelta(minutes=2)
    completed_at[0] = (now[0] - timedelta(minutes=1)).isoformat()
    client.request("thread/read", {"threadId": THREAD, "includeTurns": False})
    assert client.recovery_snapshot()[1] == "app_server_frame_discarded"
    assert agent.step()[0]["state"] == "owned"
    assert client.recovery_snapshot()[1] is None
    assert store.read()["remote_state"]["last_completion_turn"] == completed_turn
    assert len([s for s in sent if s.rstrip().endswith("yes")]) == 1
    assert agent.step()[0]["state"] == "owned"
    assert len([s for s in sent if s.rstrip().endswith("yes")]) == 1
    assert len(clients) == 1 and writer[0] == client.process.pid
    assert [m for m, p in requests].count("thread/resume") == 1
    assert all(p.get("threadId") == THREAD for m, p in requests if m != "initialize")
    assert json.loads(agent.controllers[THREAD]["owner"].health.path.read_text())["health"] == "healthy"
