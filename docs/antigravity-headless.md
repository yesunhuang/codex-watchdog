# Antigravity headless relay

For current workspace-managed text sessions, start with the
[canonical CLI lifecycle guide](antigravity-canonical.md). It covers no-manual-
conversation-UUID launch, existing idle targets, model isolation, exact native
custody and real Slack reply tickets. The commands below retain the earlier
inline/project tiers and their separately qualified permissions. The original
Windows VS Code observer remains outbound notification only.

The opt-in `agy-headless` backend owns a **separate official Antigravity CLI
conversation**. It accepts authorized Slack replies and newly observed upstream
Git changes, executes one turn at a time, and sends a completed result to Slack.
It does not attach to or wake an original VS Code conversation.

The initial permission tier is **inline text only**: no file reads, repository
edits, shell commands, browser actions, MCP or paid-credit overages. Git wakes
explain verified branch/tip metadata. WatchDog observes Git without modifying it.
A future coding tier requires separate native tool/sandbox acceptance.

## Explicit setup

Use an already authenticated official `agy` installation with access to the exact
`gemini-4-neon-high` model and an existing Slack polling configuration. Setup does
not log in, create provider grants, change billing, or copy credentials. Review the
installed executable/signature/version, effective customizations and tool policy
before pinning them. A configuration hash alone is not that review.
If the saved profile selects Slack together with other providers, the worker uses
its Slack portion without changing the saved selection or other provider state.

Choose a new private runtime, an explicitly authorized workspace, and a separate
empty private directory outside any repository or inherited workspace hooks. The
last directory provides the CLI's inline-only context boundary.

```text
codex-watchdog agy-headless-config-status
codex-watchdog --runtime <new-runtime> agy-headless-init --workspace <workspace> --inline-cwd <empty-directory> --executable <official-agy> --sha256 <reviewed-executable-hash> --configuration-sha256 <reviewed-configuration-hash>
codex-watchdog --runtime <new-runtime> agy-headless-run
```

Initialization makes one controlled native call to establish the exact new
conversation. An unresolved first-call claim is retained and is never retried
automatically. Running starts an independent current-user worker; closing its
terminal requires the operating system's normal detached process/service setup.
There is no accepted reboot, pre-login or original-editor persistence guarantee.

```text
codex-watchdog --runtime <runtime> agy-headless-status
codex-watchdog --runtime <runtime> agy-headless-activate
codex-watchdog --runtime <runtime> agy-headless-stop
```

`activate` records explicit user activity and permits a fresh Hello after
dormancy. Polling and restarting do not renew old reply tickets. `stop` requests
graceful shutdown of the current exact worker epoch.

## Delivery boundaries

### Trusted-workspace automatic discovery (draft 3.3, Windows)

Enable this experimental path once for a canonical private workspace, using an
explicit new workspace grant with the same tool boundary as that workspace's
accepted native qualification. The new grant must name the workspace consent
instruction; another session's authority, bot grants and reply parents are not
imported. Initial qualification remains an advanced, bounded acceptance step.

```text
codex-watchdog --runtime <private-workspace-control> agy-workspace-enable --qualification-runtime <accepted-runtime> --workspace-grant <new-workspace-consent.json> --channel <approved-channel-id> --authorization-reference <owner-instruction>
codex-watchdog --runtime <private-workspace-control> agy-workspace-run
codex-watchdog --runtime <private-workspace-control> agy-workspace-status
codex-watchdog --runtime <private-workspace-control> agy-workspace-disable
```

Then start the qualified official CLI normally in that workspace. No new UUID
argument is required by WatchDog. It reads bounded indexed metadata after the
opt-in watermark, verifies the exact local native resource holder/current user,
and creates a separate durable target/generation for each genuine new session.
The active native writer keeps custody. After its normal exit, one fresh no-tool
identity handshake qualifies that session for the workspace authority. The
receipt explicitly distinguishes this session check from the earlier native
workspace sandbox/tool tests. Only then can a new exact route and ordinary
reply-enabled Hello be created. Existing generations/tickets are never copied.

Restart reuses the saved mapping and Hello claim. Reopening the CLI blocks native
dispatch while its writer is present. Unknown, foreign, duplicate, moved or
changed-executable/configuration targets fail closed. A crash-left enrollment or
native handshake claim is retained without replay; later independent sessions
continue. This is bounded best-effort discovery: a session that exits before a
local writer was observed is not adopted from stale/synchronized metadata.
Metadata polling reads no titles, prompts or transcript bodies and never writes
the vendor database. Equal-timestamp pagination uses the existing time/rowid
index with finite snapshots and a hard VM-work budget.

Disable preserves history and blocks new automatic admission/activation. It
does not kill a native child already executing. Repeating the same explicit
enable preserves the consent and cursor; explicit re-enable can reuse them.
Detached OS startup is separate from this observer and has no accepted reboot,
pre-login or original-GUI persistence guarantee. Exact vendor/native, provider,
package, privacy and upgrade gates still apply before release or production use.

For an accepted new runtime, the draft 3.3 operator command can record the
initial authorized Slack destination before the worker starts:

```text
codex-watchdog --runtime <runtime> agy-headless-bind-slack --channel <approved-channel-id> --authorization-reference <owner-instruction> --request-id <fresh-UUID>
```

It checks the existing bot's authentication and current channel membership,
then records explicit local OS-owner consent for the complete session target.
It does not simulate a human Slack message, send a Hello, create a ticket or
import bot grants. The normal lifecycle sends the first Hello after startup.
Repeating the identical completed command is a read; an existing route or unbind
is preserved. Later changes use the normal authorized human bind/unbind command.
The saved provider profile and global default destination stay unchanged.

In the draft 3.2 update, Slack completions, activation messages and binding
Hellos identify the machine, exact CLI session and current bound workspace.
An existing authorized session bind permits a compact root path and locally
verified Git identity; other destinations receive a stable non-sensitive label.
The CLI working directory is labeled separately when it differs from the
workspace. A discovered parent repository or a proposed future checkout is not
shown as the managed repository. Local-file links in model output become plain
labels because Slack cannot open files on another machine.

Reply only under a current headless notification. Existing human allowlists and
per-session bot grants still apply; no Codex delegate or bot grant is imported
into the separate runtime. The backend keeps the existing last-four active
tickets per provider/session, one-shot closure and absolute 72-hour expiry.
An ACK means durable admission to the FIFO, not model completion.

A native attempt is durably claimed before execution. Failed, timed-out or
crash-left attempts remain terminal. Later independent inputs can progress when
the actual owner is available. The queue is bounded; one unclaimed Git slot
coalesces newer tips while retaining its position. Claimed work is never replaced.
The exact CLI presence resource is checked without creating or modifying it.

The worker validates the exact conversation, executable/configuration pins,
current OS owner/process generation, model and permission evidence. Invalid or
tool-bearing results do not become completion notifications or new tickets.
Completed results are bounded/redacted and notified once. Optional
`--diagnostic-capture` retains bounded native streams in this private runtime for
acceptance; those files must never be included in public artifacts.

Native Windows acceptance covers authenticated Slack input and output, Git
explanations, busy-tip coalescing and competing-writer refusal. The canonical
controlled text path also has native macOS model/isolation and human Slack
round-trip qualification; Linux managed CLI execution remains unverified.
An eligible official CLI, exact model and reviewed configuration are
required on each host. Package availability alone does not prove CLI eligibility.
The initial backend does not import Codex session grants or attach to an editor.
