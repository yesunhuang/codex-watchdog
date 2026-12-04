# Model-neutral CLI observation — development status

The development observer separates read-only CLI activity metadata from managed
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

This development path does not provide original GUI attachment or model-preserving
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

`PassiveObserver.selection_reader` is an optional caller-injected hook, not a
stock CLI 1.5.22 integration. Stock CLI 1.5.22 does not automatically export a
bare user CLI's effort, origin timestamp, or correlated cursor, nor does
selection state restore unknown user permissions or writer custody. When authentic
selection state is unavailable, missing, partial, stale, corrupt, truncated, or
lost after restart, WatchDog does not block passive discovery, Git/Slack polling,
unrelated sessions, or the user's CLI.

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

Existing headless bindings, tool grants, routes, claims and installed releases
are unchanged. This is development code pending OS/native CLI qualification and
the normal package, upgrade, privacy and release gates.
