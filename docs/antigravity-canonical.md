# Canonical Antigravity CLI lifecycle

Release 3.4.1 integrates opted-in CLI text sessions with the existing
HeadlessBackend, canonical catalog, native FIFO, SessionRoutes and notifier.
The native result, Slack ticket and authorized human reply belong to the same
exact conversation, generation, workspace and current owner. Windows and macOS
have real controlled native and human-reply qualification. Linux package/source
coverage does not establish the same native CLI execution acceptance.

Check the installed `--version` and command `--help` first. Candidate source,
packaged release and an accepted running host are separate states. The release
notes and host acceptance determine what is actually deployed.

The unreleased candidate also supports a
[zero-turn first binding for an already-existing qualified coding peer](antigravity-existing-first-binding.md).
It preserves original native identity/policy and uses this same catalog, FIFO,
worker and routing lifecycle. It does not perform native or human acceptance.

## Configure one trusted workspace

Use the existing authenticated official CLI, current-user private runtime and
saved Slack polling profile. Review the actual executable/version/signature,
native model entitlement, workspace configuration and existing permissions.
Setup does not create credentials, purchase credits or change global settings.
The selected channel must already be private, accessible to the existing bot
and authorized for the configured human principals.

For a newly controlled **text-only** workspace:

```text
codex-watchdog agy-headless-config-status --snapshot-version 3
codex-watchdog --runtime <private-workspace-control> agy-workspace-enable-text --workspace <canonical-workspace> --channel <approved-private-channel> --executable <reviewed-official-agy> --sha256 <executable-sha256> --configuration-sha256 <reviewed-configuration-v3-sha256> --authorization-reference <owner-instruction>
codex-watchdog --runtime <private-workspace-control> agy-workspace-launch --request-id <fresh-request-uuid> --model gemini-4-neon-high --effort high --message "Reply exactly ACK WATCHDOG. No tools or file edits."
codex-watchdog --runtime <private-workspace-control> agy-workspace-run
```

The request ID identifies one logical input for durable deduplication. It is
not a native conversation ID. Omit `--conversation` for a new product-owned
launch: the official native response supplies its UUID and bounded vendor-index
verification establishes the exact root. Multiple supported concrete models,
such as Carbon High, receive separate targets and generations in the same
consented workspace. Verify availability on the actual CLI/account; never guess
an alias or silently select another model.

The text-only policy explicitly denies native file, command, URL and MCP tool
calls. Snapshotting stable project Hook/MCP configuration records its bounded
content hashes; file presence alone is not refusal or permission to execute it.
The vendor can start existing project integrations independently of model tool
calls. Review their existing authority before launching; report unknown startup
effects or a policy conflict without deleting or silently disabling project files.

An existing session's approved tool policy must be preserved through a qualified
compatible adapter. Do not replace its established Git authority with the
text-only profile above or copy another session's grants. Existing Windows
project tiers retain their explicit native qualification; arbitrary prior native
permissions are not automatically imported. The explicit
[`agy-workspace-qualify-existing` migration](antigravity-existing-native-schema.md)
uses pinned completed host qualification and preserves one existing UUID's literal
request-review/sandbox policy. Initial result acceptance is zero-tool text;
retaining native Git authority does not itself qualify a Git-tool result stream.
See the [capability guide](antigravity-parity.md).

## Existing conversation and native custody

An idle, explicitly consented existing UUID can be selected with
`agy-workspace-launch --conversation <exact-existing-uuid>` and the same reviewed
model/effort. The vendor-index workspace must match the native root exactly.
Do not equate two Git worktrees, change the vendor database, clone a session or
substitute a disposable UUID to bypass a mismatch.

An already-open TUI may hold the native UUID's FLOCK. WatchDog cannot dispatch
through that competing writer. Before ending a non-owned TUI, obtain the current
owner's explicit authorization, preserve unfinished work and recheck exact
PID/birth/UID, UUID/FLOCK, workspace and executable identity. Prefer normal exit
and prove process absence and lock release. An old PID is not stop authority.
Unknown effects and actual identity/permission failures remain visible blockers.

Changed native executable bytes require a new reviewed qualification preserving
the historical identity receipt and existing scope. The identical-byte
`agy-headless-relink-native` relocation command is not a version upgrade or a
way around a failed pin. Never modify an acceptance hash to manufacture success.

Starting ordinary `agy` in an arbitrary terminal does not establish transparent
completed-answer capture. Passive metadata notices do not contain answer text
or authorize a reply. Original VS Code observer output remains its separately
documented observation scope, without original-GUI native dispatch.

## Verify delivery and a real human reply

Keep the canonical worker running. `agy-workspace-run` is a foreground command;
use the host's normal current-user process/service supervision for detachment,
with hidden helpers on Windows. Setup alone does not prove survival of logoff,
reboot or pre-login operation. Verify the actual current worker and held custody,
not only an old `owner.json` record.

The genuine bot result should identify Machine, Workspace, Git repo, Root,
Session and Model. A reply invitation requires an actual route/ticket and
accepted current native authority. Record the real message ID/permalink. Only
the permitted human supplies a reply under that current ticket; an application
must not impersonate the human acceptance test.

Verify admission, exact FIFO input and completed native result separately.
An admission ACK is not completion. The returned result retains the same UUID,
generation and model and receives a new mapped reply ticket. Consumed parents
close once; only the last four valid tickets per provider/session are tracked,
with absolute 72-hour expiry. Closed parents are not reopened for feedback.

Native attempts and provider sends are durably claimed before effects. Failed,
uncertain and crash-left claims remain terminal for automatic eligibility;
later independent inputs can progress when current ownership permits them.
Changing the payload under the same request ID refuses instead of replaying it.

## Compatibility and migration

Qualified canonical workers deliver actual recoverable uncertain/partial output
through the same authenticated private Slack route, prominently labeled
`UNVERIFIED / PARTIAL — native run not confirmed complete`. Verification and
delivery are separate. Stderr, timeout, incomplete final responses, tool failures,
missing model/effort evidence and post-IO execution drift downgrade confidence
instead of silencing the current result. Actual assistant text is preferred;
safe progress metadata is labeled as progress. No readable retained output
produces a truthful warning notice. Bounded excerpts carry an explicit
truncation label and common credential masking. A send is durably claimed once
and is never automatically retried. An operator may
request the status of one exact historical terminal sequence with
`agy-headless-notify-failure --seq <number>` using that target's runtime. This
does not invoke the model, change the FIFO result, reopen old tickets or scan
history. Missing, changed or unauthenticated routes withhold the status and
return a local refusal; they never fall back to a default channel.

Saved profiles, secure stores, existing bindings, grants, routes and claims keep
their scope across upgrades. A legacy output-only prototype consent can be
reviewed with `agy-workspace-enable-text --migrate-from-external-runtime <legacy-runtime>`
to create a separate versioned canonical consent with a retained backup. This
does not replay old output, import another target's tools or discard old state.
The retired `agy-output-*` commands do not provide a second user-facing relay.

| Observation | Action |
| --- | --- |
| Native UUID FLOCK held by another current writer | Preserve it; arrange an explicitly authorized graceful handoff |
| Current root differs from the indexed root | Use an explicitly approved registered root or a verified supported rebind |
| Existing native tool policy differs | Qualify a compatible adapter; preserve prior authority and report the mismatch |
| Project instructions or skills changed | Continue with the existing identity and native permissions; historical content digests are advisory |
| Actual executable/native permission policy changed | Refuse only that unsafe action and warn; review the supported successor without overwriting history |
| Native result exists, but route/authority was lost | Retain evidence and terminal status; no completion send or replay |
| Metadata-only observation | Report observation scope; do not claim answer text or executable Slack replies |

See [platform support](PLATFORM_SUPPORT.md), [headless and project commands](antigravity-headless.md)
and [model-neutral observation](antigravity-model-neutral.md) for the remaining scopes.
