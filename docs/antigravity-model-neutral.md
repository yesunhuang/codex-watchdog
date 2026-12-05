# Model-neutral CLI observation

The CLI observer separates read-only CLI activity metadata from managed
agent execution. Session identity contains the exact UUID, canonical workspace,
OS user/host and observer generation. Model and effort are metadata and do not
change this identity. This path requires no installed model catalog, model turn
or coding grant. It never activates the existing managed-workspace backend.

In a private existing runtime, opt in the exact workspace:

```text
codex-watchdog --runtime /private/runtime agy-observe-enable --workspace /private/project --authorization-reference owner-instruction
codex-watchdog --runtime /private/runtime agy-observe-run --once
```

Discovery uses finite indexed pages of newly modified vendor metadata. To include
an older current conversation without historical catchup or "latest" selection:

```text
codex-watchdog --runtime /private/runtime agy-observe-include --conversation FULL-UUID
codex-watchdog --runtime /private/runtime agy-observe-status
codex-watchdog --runtime /private/runtime agy-observe-disable
```

Add `--notify` to `agy-observe-run` to send activity notices through the runtime's
existing provider settings. The first sample establishes a baseline. Later idle
activity changes can produce a notice containing the conversation UUID; no title,
prompt, transcript or response is read. An idle notice reports observed activity,
not verified model completion. No reply ticket or native execution is enabled.

The notification worker keeps one current pending sample per session and attempts
at most one notice per tick. It rechecks current metadata and consent before a
durable claim, preserves terminal failed/uncertain claims without retry, and uses
the existing provider sender fences and receipts. Notification state lives in a
separate versioned file; existing observer consent and provider profiles remain
unchanged. A provider failure does not stop local metadata observation.

This observation path does not provide original GUI attachment or model-preserving
managed execution. An unknown model or unavailable custody proof remains visible
as unknown; execution and reply tickets are unavailable. Metadata idleness is not
proof that a native writer has exited or that a model turn completed.

The status-line parser accepts only documented identity/activity/model fields
and excludes transcript paths, titles, email and quota data. Its output is not an
execution authorization.

## Solution A — latest-only model+effort and soft native-default fallback

For CLI-first observation (GUI takeover and GUI-specific expansion are out of
scope; existing optional GUI observation stays non-regressed), WatchDog stores
at most one latest correlated `(model, effort)` pair per exact native CLI
conversation UUID in a separate additive versioned SQLite store
(`session-selection.sqlite3`, with an atomic pre-migration backup on `v1 -> v2`)
with a bounded in-memory working set and indexed stale/inactive compaction
(`selection_lru`). Model/effort switches within the same UUID atomically replace
that single row without changing session identity, workspace, owner, generation,
consent, or routes. Duplicates, cursor rollback, stale callbacks, un-origin-stamped
packets, and foreign identity/root/user updates never overwrite valid latest state.

`PassiveObserver.selection_reader` is an optional caller-injected hook. For
live opt-in ingestion from an existing exact CLI session without modifying
global CLI settings or hooks, pass a **session-scoped** `--settings` JSON when
resuming that exact UUID so CLI 1.5.22 invokes `agy-observe-statusline` over
stdin:

```json
{
  "statusLine": {
    "type": "command",
    "command": "codex-watchdog --runtime /private/runtime agy-observe-statusline --conversation EXACT-UUID --executable /approved/agy --sha256 PINNED-SHA256 --catalog /private/catalog.json"
  }
}
```

On Windows, `agy-observe-statusline` authenticates live callback origin through
`agy_windows.authenticate_callback` (verifying exact native process + system
`cmd.exe` ancestry or at most one direct own frozen bootloader parent, stdin
pipe peer, pinned executable SHA-256, exact indexed workspace root, and held
presence custody). On macOS, `agy-observe-statusline` authenticates live
callback origin through `agy_macos.authenticate_callback` (verifying direct
held native CLI parent or at most one direct own frozen bootloader parent,
same UID, microsecond birth order, stdin pipe, pinned executable SHA-256,
canonical root, and stable indexed cursor before and after metadata). On Linux,
`agy-observe-statusline` authenticates live callback origin through
`agy_linux.authenticate_callback` (reusing `agy_linux.current_owner` /
`ProcReader` kernel FLOCK + `/proc` checks, verifying direct held native parent
or at most one OS-resolved root-owned `/bin/sh` intermediary—never `$SHELL`,
`$PATH`, or a user-owned interpreter—plus optional single same-image own frozen
bootloader parent only when `callback_pid == os.getpid()` and `sys.frozen is True`,
same kernel `boot_id`, monotonic `start_ticks`, verified current-user anonymous
stdin pipe, pinned executable SHA-256, canonical root, and stable indexed cursor
before and after metadata). All three platforms map the status-line model display
label plus effort through the explicit pinned catalog file (bound to
`executable_sha256` and `cli_version`, sourced from non-inference vendor catalog
output such as `agy models` or ACP `availableModels`) into
`SessionSelectionStore`. It never guesses slugs, runs a per-tick ACP server,
fabricates arrival timestamps/cursors, or stores display labels as `--model`
machine IDs. Unqualified platforms fail closed with
`headless_observer_callback_origin_platform_unsupported`; passive observation and
soft vendor-default fallback remain usable everywhere. Source unit tests on
Windows use synthetic OS fixtures and do not replace live macOS/Linux host
qualification. Selection metadata
never authorizes tools, managed return, or permission restoration. When
authentic selection state or a trusted catalog is unavailable, missing, partial,
ambiguous, stale, corrupt, truncated, or lost after restart, WatchDog preserves
any corrupt file intact, deduplicates `model_effort_fallback_default` warnings
durably across restarts (using a separate bounded private warning store
`session-selection-warnings.sqlite3` when the main selector store is
unreadable), and keeps passive discovery, Git/Slack polling, unrelated
sessions, and the user's CLI nonblocking.

For an otherwise permitted native CLI attempt (`AgyNative.run(..., selection_resolution=...)`),
WatchDog omits forced `--model`/effort flags so the vendor CLI uses its
documented native default and emits a bounded deduplicated
`model_effort_fallback_default` warning (cleared on fresh valid selection without
replay). If the vendor stream passes full protocol, exact-session, cwd, strict
permission, turn, and no-tool verification but omits or leaves `init.model`
unresolved (observed on stock CLI 1.5.22 default fallback), WatchDog does not
infer a model from global settings, prior state, or response text: it preserves
`outcome='uncertain'`, `automatic_retry=False`, and raw stream hashes with
precise `reason='native_actual_model_unavailable'` (`native_protocol_verified=True`,
`actual_model_verified=False`). Legacy model-pinned coding grants
(`WorkspaceNative`), effective tool permissions, sole-writer custody, and
managed-execution authorization remain separate fail-closed action gates.

The observer uses separate additive state. Existing headless bindings, tool
grants, routes, claims and saved profiles retain their scope. See the
[capability guide](antigravity-parity.md) and [platform guide](PLATFORM_SUPPORT.md)
for supported execution and package topologies.

## Single canonical managed Gemini CLI lifecycle (`agy-workspace-*`)

All WatchDog-managed Gemini CLI sessions share ONE canonical lifecycle
(`agy_workspace_authority` / `agy_enrollment` / `HeadlessBackend` /
`HeadlessQueue` / `agy_catalog` / `agy_local_route` / `SessionRoutes` /
`SlackPollingThreadStore` / `EnvironmentNotifier` / `agy_presentation`).
Standalone public `agy-output-*` CLI commands are retired and fail closed with
`headless_output_standalone_retired_use_agy_workspace` without deleting
historical state or sending shadow outbound-only Slack messages.

- **Once-per-workspace text-only opt-in (schema v2 consent; reuses saved Slack auth in place, optional read-only migration with atomic backup from prior prototype):**
  ```text
  codex-watchdog --runtime /private/control agy-workspace-enable-text --workspace /private/work --channel C_PRIVATE --executable /approved/agy.exe --sha256 EXE_SHA --configuration-sha256 CFG_SHA --authorization-reference owner-ref [--migrate-from-external-runtime /private/old-output-rt]
  ```
- **New ordinary managed session (NO manual `--conversation` UUID, NO manual `include`, NO "latest" selection):**
  Launches with strict 6-class deny (`read_file`, `write_file`, `read_url`,
  `execute_url`, `command`, `mcp`), concrete `--model` and `--effort`,
  `useG1Credits: false`, verifies the authentic native-generated UUID through
  bounded indexed vendor metadata pages, creates a canonical `schema_version=3`
  binding + session reservation + `HeadlessQueue` + `SessionRoutes` private
  channel binding, and emits the initial completed output via
  `NotificationEvent(relay_target=backend.target)` with a real Slack thread
  ticket and unified presentation header. Subsequent authorized human Slack
  replies route through `SlackReplyRelay` -> `AgentDispatcher` ->
  `HeadlessQueue` -> `backend.work_once` back to the SAME native UUID.
  ```text
  codex-watchdog --runtime /private/control agy-workspace-launch --request-id REQUEST_UUID --model gemini-4-neon-high --effort high --message "Your prompt"
  ```
- **Existing consented original session (e.g. Carbon High on an approved original workspace):**
  Enrolls as a `schema_version=3` text-only managed target (zero coding/Git/file
  tools, no model repin to Neon) and routes turns through the same
  `SessionRoutes` + `HeadlessQueue` + `HeadlessBackend` lifecycle. If an
  independent live native writer holds the conversation (`agy_presence.busy`),
  WatchDog fails closed without hijacking custody and records canonical state
  `held_native_writer_unsupported`.
  ```text
  codex-watchdog --runtime /private/control agy-workspace-launch --request-id REQUEST_UUID --model gemini-4-carbon-high --effort high --conversation EXISTING_UUID --message "Your prompt"
  ```
- **Ongoing worker monitoring / disable / status:**
  `agy-workspace-run`, `agy-workspace-status`, and `agy-workspace-disable`
  operate identically across schema v1 coding workspaces and schema v2
  text-only workspaces. Disabling preserves durable claims and stops future
  launches and Slack reply admission immediately.

### Native P0 Release-Gate Contract (CI Alone Cannot Mark PASS)

Source unit tests and mocked provider checks verify local guards only and
**cannot** mark the native release gate `PASS`. Release acceptance requires
independent live verification of every applicable row below:

```json
{
  "schema_version": 2,
  "ci_alone_sufficient": false,
  "required_native_gates": [
    "original_b_managed_worker_two_way_slack_verified",
    "original_carbon_canonical_text_only_two_way_slack_verified",
    "future_new_session_no_uuid_canonical_ticket_and_human_reply_verified",
    "same_workspace_second_session_different_model_isolation_verified",
    "same_request_id_restart_duplicate_suppression_verified",
    "held_native_writer_fail_closed_unsupported_state_verified"
  ],
  "explicit_platform_boundaries": {
    "windows_canonical_managed_cli": "supported_two_way_with_real_tickets",
    "mac_canonical_managed_cli": "mac_platform_port_owned_by_mac_codex_c",
    "held_native_tui_or_original_gui": "unsupported_fail_closed_no_hijack"
  }
}
```
