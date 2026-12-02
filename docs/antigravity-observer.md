# Antigravity original-extension observer (experimental)

Version 3 adds an **opt-in Windows observer** for one exact conversation
in Google's official VS Code extension. It is disabled by default. Existing Codex monitoring and saved
provider settings are unchanged.

| Capability | Current scope |
| --- | --- |
| Observe authenticated callbacks | Current-user, explicitly bound window/renderer/extension-host/backend generations |
| Correlate completed output | Normal, first-pass, no-tool turns; a complete bounded user/response transcript span |
| Completed output → Slack notification | Existing notification-only provider path, with durable at-most-once claims |
| Slack human/bot reply → original Antigravity execution | Unavailable; outgoing notifications do not create an executable reply ticket |
| Git commit/change → original Antigravity wake or queue | Unavailable; the existing Codex Git adapter does not dispatch into Google conversations |
| Reply ticket, native approval, parked wake, in-loop continuation | Unavailable |
| Separate official headless CLI worker | Independently owned conversation; not a WatchDog-integrated Slack/Git execution path in v3.0.0 |

This original-extension integration does not provide Codex's incoming Slack relay
or Git wake capability. Shared notification/provider plumbing does not establish
a Google native dispatch adapter. A separately operated `agy` CLI can execute or
continue its own conversation without controlling the original VS Code conversation;
that success is not acceptance of Slack/Git wake through WatchDog.

## Explicit binding

An operator first verifies the exact live window and process roles with VS Code's
supported `--status` report. The selected Google backend must belong to that
extension host and workspace. Binding checks current Windows process identities
and births, the window owner, and approved Microsoft/Google image signatures. The callback input pipe must also identify the pinned Google backend as its server; a descendant process alone is insufficient. Missing pipe-owner evidence refuses that callback.
The packaged Windows callback may have one direct same-image PyInstaller parent;
that exception applies only to the current frozen process. It still requires the
exact Google backend's input pipe, live births and remaining supported ancestry.
Ambiguous or changed owners are refused instead of selecting the newest process.

Bind an existing conversation with a known exact UUID. Empty conversation drafts
do not yet have a durable ID. Binding itself does not submit a model task.

Use an existing private runtime outside the workspace, then:

```text
codex-watchdog --runtime PRIVATE_RUNTIME antigravity-observe-bind \
  --workspace EXACT_WORKSPACE --conversation EXACT_CONVERSATION_UUID \
  --window HWND --renderer-pid PID --extension-host-pid PID --backend-pid PID
```

The observer currently pins `gemini-4-neon-high`. It adds only its named entry to
the workspace's `.agents/hooks.json`, preserves other entries, and snapshots an
existing hook file before changing it. Repeating a compatible setup reuses the
binding. Existing incompatible or interrupted bindings remain intact for review.
No App permissions, native conversation data or credentials are changed.

Workspace, hook, runtime and transcript paths must pass current ownership and ACL
checks. A foreign writable directory is a visible exclusion; the command never
changes an ACL or security policy to make setup pass. Reparse paths, changed hook
definitions and foreign callbacks are refused.

## Operation

The installed hook authenticates its live ancestry before advancing a private
cursor. It always returns `{}` to Google, including on observation failure, and
never emits a continuation or approval. Native task execution does not wait for
network notifications.

```text
codex-watchdog antigravity-observer-status --binding BINDING_JSON
codex-watchdog --runtime PRIVATE_RUNTIME antigravity-notify-once --binding BINDING_JSON
codex-watchdog --runtime PRIVATE_RUNTIME antigravity-observer-run --binding BINDING_JSON
```

The notifier reuses compatible current-user messaging settings. Observer events
have no relay target or Codex thread identity, so they cannot create executable
reply tickets. Provider admission and delivery require their normal existing
authorization and acceptance checks. A successful local spool is not delivery.

Each callback reads at most 64 KiB of transcript data, independent of lifetime
history. One compact cursor and at most four current completions are retained per
binding, within a 300,000-byte serialized budget. This is an observer output ring,
not a global session cap or a change to provider ticket policy. Original user-step
time controls the 72-hour source lifetime; polling does not refresh activity.

Google did not expose native turn/event UUIDs in the observed format. Local span
fingerprints and binding generations are explicitly WatchDog identities. Live
callback authentication does **not** establish an exclusive vendor conversation
writer lock. Native control therefore remains unavailable. Unknown, partial,
tool-bearing, canceled, replaced-file or mismatched spans defer only that action.
Historical failures and uncertain claims are never replayed to improve a receipt.
