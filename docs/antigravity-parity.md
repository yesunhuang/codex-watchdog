# Codex and Antigravity CLI capability parity

The official `agy` CLI is the primary Google-agent entrypoint. The goal is the
same WatchDog collaboration behavior with a different native backend. Existing
Google VS Code observer installations remain optional legacy outbound observers;
no plugin or historical conversation is removed or merged.

Release 3.3.0 includes opt-in Windows CLI stream enrollment, scoped project
coding and automatic discovery within a trusted workspace. Existing permission
grants require matching native acceptance; an observed model never creates a
tool grant or changes native writer ownership.

The 3.4 CLI observer adds model-neutral activity discovery and latest-only
model/effort metadata on Windows, macOS and Linux. Explicit native statusline
configuration supplies authenticated selection updates through a pinned catalog.
Missing state keeps observation available and marks native-default fallback for
otherwise permitted actions. Generic restoration of unknown native tool policy
and safe automatic return to an original writer remain unsupported. See the
[model-neutral guide](antigravity-model-neutral.md).

The comparison below retains the original 3.1 inline tier as its baseline;
additional Windows execution capabilities preserve their explicit opt-in scope.

| Contract | Existing Codex route | Released `agy-headless` 3.1.0 | Current CLI source increment / remaining gap |
| --- | --- | --- | --- |
| Exact new conversation identity | Implemented + native verified | Implemented + native Windows verified, full UUID and generation | Preserved; never use latest-session fallback |
| Enroll an existing ordinary interactive conversation | Implemented + native verified for supported Codex ownership | Missing | Implemented + native Windows verified for one existing disposable-project CLI UUID: exact cwd, OS user, held native presence, no bootstrap/model call, idempotent same generation and queue |
| Read-only exact session status | Implemented + native verified | Basic binding/status | Implemented + native Windows metadata verified: workspace identities, indexed vendor UUID/cwd/cursor, current held worker, pinned model, Git route and bounded active Slack mappings |
| Multiple project session discovery | Implemented + native verified | Explicit isolated runtimes | Source-only / fixture: explicit registry, indexed cursor pagination, invalid target isolation; no whole-home/history scan |
| Restore exact UUID after worker disappearance | Implemented + native verified | Durable binding and terminal attempted inputs | Existing mapping retained; source adds stable directory identity for new bindings. Native restarted disposable worker retains the same vendor UUID; no old attempt replay |
| Native terminal use and return | Implemented + native verified on supported paths | Missing | Implemented + native Windows verified for both disposable headless-created and existing standalone UUIDs: original history, tracked normal exit0 and safe return. The existing-project test does not establish coding completion |
| Native Stop/output/continuation | Native hooks, exact correlated Stop and continuation | Native stream result + user/response step correlation | CLI result is not a Codex Stop callback. Full shared output/continuation behavior still needs native acceptance |
| Git wake to explain tip metadata | Implemented + native verified | Implemented + native Windows verified | Preserved current-tip coalescing and terminal claims |
| Git wake to read/edit project and run a test | Implemented + native verified | Missing: tools denied; empty native cwd | Implemented + native Windows verified on an existing disposable-project UUID: new upstream event, live README/code reads, scoped edit, guarded test and once-only mapped Slack result. No WatchDog Git writes or automatic upstream checkout |
| Slack human reply | Implemented + native verified | Implemented + native Windows verified | Real allowlisted human read/edit/test completed in the same enrolled Windows session; once-only result independently read back |
| Slack authorized bot instruction | Implemented + native verified for exact grants | Shared checks/source coverage; no blanket imported Codex grant | Real owner-created exact-session grant and one authenticated peer-bot request completed read/edit/test; result independently read back. A new UUID inherits no bot grants |
| Feishu/Lark replies | Implemented + native verified in accepted Codex topologies | Missing in headless worker services | Deferred by owner; outside this round's acceptance |
| OneBot/QQ replies | Existing opt-in transport | Missing in headless worker services | Deferred by owner; outside this round's acceptance |
| SMTP outbound | Existing notification adapter | Existing generic SMTP fallback is retained by the Slack selector | New headless adaptation/acceptance deferred by owner; SMTP is outbound |
| Sender roles, provider ACLs and grants | Shared exact target enforcement | Shared Slack enforcement; agent kind/generation explicit | Preserve existing checks. Codex grants are not blanket Google tool permission |
| Last four / 72-hour tickets, one-shot closure | Implemented + native verified | Shared paths + native Windows Slack receipts | Preserved; closed/expired tickets remain untracked |
| Dormant Hello and explicit activation | Implemented + native verified | Shared lifecycle, explicit activation | Native Windows coding target Hello delivered to its own mapped Slack thread; restart preserves the existing Hello claim |
| Same-session multiperson coordination | Allowlisted/exact granted actors, one native writer | Shared Slack actor checks and native FIFO | Native coding-tier multiperson E2E missing; grants must remain exact |
| Model selection | Provider-specific supported configuration | Exact pinned Neon High, strict text policy | Configurable eligible-model selection beyond this pin is missing; no implicit alias/fallback |
| Background custody and queued input | Supported native owners and queues | Separate current-user worker; bounded FIFO | Native Windows existing-TUI custody and return; source/fixtures cover shared session reservation, held worker resources, queued handoff, crash-left refusal and forward-only cursor. Legacy unregistered workers require upgrade/custody qualification |
| Tool approvals and sandbox | Codex native permissions | Inapplicable to the deliberately tool-denied tier | Native Windows v2: AppContainer and guarded test; outside-file/private-dummy-read/destructive/unlisted-approval/inherited-command denials. Own-bot Slack feedback rejected without native admission. Windows read-visibility limits apply below |
| Windows vendor operation | Native verified | Native verified for text-only Slack/Git | Existing-project enrollment/return and scoped Git/human/bot code actions verified; general onboarding and release gates remain incomplete |
| macOS/Linux vendor operation | Supported Codex evidence varies by topology | Source/package fixtures only | Real `agy` native integration unverified; no vendor parity claim from Python CI |
| Upgrade and current/future work preservation | Required accepted release gates | Actual predecessor-profile/package gates retained | New source is unreleased; full CI/packages/upgrades/native gates must pass before a new version |

## Source session and handoff commands

### Later project-developer increment (unreleased 3.3 source)

The separately staged 3.3 increment adds reviewed policy version3 and an initial
acceptance command. It is not included in the verified 3.2 candidate artifacts.
Existing released monitors and 3.2 source/package acceptance stay independent.

| Session setup capability | Status and proof | Remaining gate |
| --- | --- | --- |
| Persistent exact binding | Existing mapping, generation, queue and terminal claims survive restart; existing Windows native receipts and ownership tests | Restart needs no fresh enrollment; current executable/configuration/owner checks still apply |
| Explicit per-session enrollment | Advanced `agy-headless-enroll` fallback. Version3 has real Windows actual-repository file/test/Git publication, AppContainer proof, five distinct native denials, fresh route and mapped Hello | Exact new assignments/policies still need their own reviewed acceptance; this is not a blanket shell or file grant |
| Workspace opt-in automatic discovery | Implemented in draft3.3. Real Windows official-CLI stream E2E discovered two separately started UUIDs without enrollment commands, waited for normal writer exit, performed fresh identity handshakes, and delivered distinct mapped Hellos. Restart preserved exact generations/parents; opt-out blocked authority and stopped test workers normally | New workspace tool boundaries need one native qualification and explicit consent. Per-session identity is proved anew; qualification tests are not falsely attributed to new sessions. Native interactive TUI reopening, other OS/vendor versions, new bot grants and final release/package gates remain separate |

Version3 pins a bounded reviewed instruction/skill manifest without deleting
`.agents`. Executable hook/MCP JSON configurations remain unsupported. File
writes name the explicit assignment paths. A pinned Git executable gets only
literal, generated status/diff/fetch/fast-forward/stage/commit/non-force-push
commands, scoped to reviewed files, author, message and the approved origin on
`main`. Configuration/hooks and origin/branch changes invalidate the grant.
The daemon performs only bounded local read-only Git inspection; the native CLI
developer owns the permitted Git writes. Global settings and provider grants
are not changed. Ordinary hook/branch-protection failures must be reported.
The reviewed literal Git commands may use the vendor's supported outside-sandbox
approval where metadata or existing authenticated network access requires it.
This is command authorization, not OS filesystem containment of Git and its
existing trusted helpers/hooks. The guarded test's AppContainer proof covers the
test process separately; it must never be run outside to bypass a failed guard.
Only existing Git authentication is used; detached turns disable terminal and
Git Credential Manager interactive login prompts in their own child environment.

Public pinned Git binaries may be administrator/system-owned under the same
writer-ACL checks; this tool-specific allowance never applies to private roots,
runtime or configuration. Native results reject ungranted commands, protected
files, failures and missing tests after edits. Read-only turns need no invented
test run. Initial developer acceptance requires real write/test/Git publication
in order, AppContainer proof and five distinct negative captures for the exact
binding/policy. Graceful-only version3 execution retains live custody until
natural exit, including timeout/output uncertainty; it never kills the writer.

```text
codex-watchdog --runtime <new-private-runtime> agy-headless-enroll --workspace <exact-project> --native-cwd <exact-project> --conversation <existing-full-uuid> --executable <approved-agy> --sha256 <exe-pin> --configuration-sha256 <configuration-v2-pin> --workspace-grant <reviewed-version3-grant>
codex-watchdog --runtime <new-private-runtime> agy-headless-accept --acceptance <fresh-exact-native-evidence>
```

Initial acceptance starts no listener, creates no synthetic stopped owner and
performs no model/provider call. It preserves an immutable claim/backup and
rejects an active native writer, an existing worker/child or an incomplete
claim. After acceptance the normal exact-target worker and fresh authorized
route can be used. This manual command is separate from workspace automatic
discovery and never transfers bot grants or establishes original-editor attachment.

The [trusted-workspace commands](antigravity-headless.md#trusted-workspace-automatic-discovery-draft-33-windows)
use the existing vendor time/rowid index, a finite snapshot, bounded raw metadata
pages and indexed local session state. History-growth tests cover 100,000 tied
rows with constant bounded VM work and no vendor writes or transcript reads.
Unknown/foreign/stale targets are excluded independently. A claimed enrollment
or identity attempt is never replayed; multiple genuine sessions keep separate
targets. Initial local-owner route consent is recorded distinctly from provider
messages and creates no bot grants or old reply parents.

These commands belong to the **unreleased source increment**, not the 3.1.0
download. `status/show` perform no model call, create no session and do not read
vendor titles, prompts or transcripts. Vendor UUID lookup uses its metadata
primary key; an absent/foreign/wrong-workspace row refuses rather than starting
another conversation. Routing Git workspace and actual native cwd are shown
separately for the legacy text-only tier.

```text
codex-watchdog --runtime <runtime> agy-headless-status
codex-watchdog --runtime <runtime> agy-headless-show
codex-watchdog --runtime <runtime> agy-headless-register
codex-watchdog agy-headless-list --limit 20
codex-watchdog agy-headless-list --after <returned-cursor> --limit 20
```

Registration indexes an already bound target; it does not adopt an arbitrary
vendor conversation, create a provider grant or make a native call. New bindings
record both routing and native directory identities. List is read-only and does
not create a missing registry. Each target's metadata refusal is isolated.

`agy-headless-enroll` explicitly binds an **existing full CLI UUID**. It never
calls the model or creates a replacement conversation. Native presence held by
an interactive CLI requires a private `--native-owner` JSON record containing
its exact PID, birth and image; the kernel holder and current OS user must match.
The worker starts paused until that process exits and an explicit return passes.
An identical retry preserves the existing target, generation, grant and queue.
A duplicate session reservation, incomplete enrollment, foreign owner, wrong cwd
or missing vendor UUID refuses. New cooperating workers share custody across
runtimes; this does not make an unupgraded/unregistered 3.1.0 worker participate
in the new protocol. Preserve/register known bindings and qualify upgrades before
using new enrollment alongside older workers.

```text
codex-watchdog --runtime <new-private-runtime> agy-headless-enroll --workspace <routing-workspace> --native-cwd <exact-native-cwd> --conversation <full-existing-uuid> --executable <agy> --sha256 <reviewed-exe-pin> --configuration-sha256 <v2-pin> --native-owner <private-process-json>
codex-watchdog agy-headless-config-status --snapshot-version 2
```

The default text tier still requires an empty nonrepository native cwd. The
experimental project tier additionally requires `--workspace-grant` naming a
private, explicit per-workspace grant: owner/directory/model/context identities,
read-write project scope, authorization reference and an immutable external test
runner plus toolchain pins. It enables no provider/native dispatch while native
acceptance is incomplete. No Codex grant is imported and no global permissions
are changed. The prototype's test runner must establish real AppContainer
containment before importing editable project code; flags alone are insufficient.

### Experimental coding policy v2 and explicit grant update

The initial strict policy prompted or denied tools and is not accepted for
unattended coding. Version2 explicitly selects `request-review` plus
`accept-edits`, scoped file rules, one exact test command and the sandbox flag.
Unlisted commands keep their review/denial fallback. This does not enable auto
mode, all sandbox commands or universal permission skipping. Every inherited
Shared allow is added to this session's deny list, so another application's
grant cannot silently expand project authority. Overlap may block a project;
global rules are never removed to force acceptance.

An operator can explicitly update a stopped experimental binding while keeping
its exact UUID, generation, enrollment claim and queue:

```text
codex-watchdog --runtime <runtime> agy-headless-update-grant --workspace-grant <private-v2-grant-json> --acceptance <private-evidence-descriptor-json>
```

The bounded descriptor names hashed private native captures for this exact
binding/configuration/policy: a positive guarded test and five distinct permission
negatives. The update verifies saved captures without a new model call, backs up
the binding and records a durable claim and acceptance. The worker must be
stopped, its old process absent, handoff returned and vendor conversation idle.
Identical successful retries preserve state. An incomplete crash-left update
refuses and retains its backup/evidence for explicit reconciliation. This is an
advanced unreleased prototype, not general onboarding or predecessor upgrade
acceptance.

Completion parsing verifies session/model/cwd/mode, current user/response steps,
scoped read/write/edit tools, the exact command and guarded test output. Any tool
ERROR, diagnostic, denied action, unknown tool or missing proof stays uncertain.
An explicit deny can report ERROR without stderr or `denied_actions`; SUCCESS
does not override it. A saved capture can gain a separate audit receipt; old
automatic claims and uncertainty are never erased or replayed.

On Windows the vendor sandbox can still read folders outside the user profile.
Native tests establish AppContainer execution, private dummy-file denial and
outside-write denial, not universal outside-project read isolation. Use an
explicitly trusted project/test runner within that documented OS boundary.
Real macOS/Linux vendor coding execution remains unverified.

### Terminal handoff

For the source handoff prototype, select the exact current worker epoch and a
fresh request UUID. Run these commands in the same authenticated local account:

```text
codex-watchdog --runtime <runtime> agy-headless-handoff --worker-epoch <current-epoch> --request-id <fresh-uuid>
codex-watchdog --runtime <runtime> agy-headless-status
codex-watchdog --runtime <runtime> agy-headless-attach --worker-epoch <current-epoch> --request-id <same-request-uuid>
codex-watchdog --runtime <runtime> agy-headless-return --worker-epoch <current-epoch> --request-id <same-request-uuid>
```

Wait for `ready` before the attach. The managed attach opens the exact full UUID
in the validated native cwd, records its native PID/birth, inherits the ordinary
terminal and waits for positive CLI exit. VS Code's integrated terminal is an
ordinary interface for this command. The binding's pinned policy is retained. Status offers
the exact vendor command only after positive readiness; using managed attach is
required for its tracked exit receipt. No automatic dispatch resumes merely
because a CLI appears idle or a worker restarts. Incoming admitted messages stay
queued while dispatch is paused. A stale epoch, unknown launch, live CLI,
untracked native turn or backward cursor refuses that session's return.

The first interactive vendor launch may require the user's Terms/data-use
choice and trust of the exact workspace. WatchDog does not accept those screens
automatically. Version1 configuration pins remain byte-exact. New version2 pins
exclude only the validated `trustedWorkspaces` UI list, while keeping permission,
model, billing, hooks, MCP and unknown settings pinned. Existing bindings are not
silently migrated or re-pinned. Disposable native tests removed only their own
temporary trust entry after positive process exit, restoring exact prior settings
bytes and retaining approved consent/privacy choices.

Do not run source handoff commands against a released worker which does not
implement this protocol. Do not launch a second CLI against an automatically
managed session. `register` is only a discovery index operation; use explicit
`enroll` for existing vendor sessions. Scoped Windows Git, human and authorized-bot
code actions are verified on one enrolled disposable project. General onboarding
and release/upgrade acceptance remain outstanding. This is not a released coding tier.

The worker can run detached. Windows Git checks suppress both direct console
creation and inherited child-window display. Detachment does not establish
reboot, logoff or pre-login persistence; status must verify the current worker.
Restart preserves terminal receipts and does not replay uncertain or completed work.

### Pinned native executable updates

Managed CLI children set `AGY_CLI_DISABLE_AUTO_UPDATE=true` in their own filtered
environment, using the vendor's [documented updater switch](https://antigravity.google/docs/cli/troubleshooting#resolve-self-updater-locks-and-failures).
This does not change the user's shell profile or normal CLI updater. A changed
executable still refuses before an input claim; a saved acceptance receipt alone
does not prove that the current executable still matches its pin.

If the vendor updater retained the exact previously approved bytes, an operator
may copy those bytes into an operator-owned private location, stop the managed
worker normally, and explicitly run:

```text
codex-watchdog --runtime <runtime> agy-headless-relink-native --executable <identical-approved-copy> --registry <existing-registry>
```

This relocates the executable path only. It requires the identical approved hash
and version, unchanged configuration and accepted coding scope, stopped worker,
positive old-process absence, returned handoff and idle native conversation.
It takes shared custody and worker locks, saves the old binding before the one
version query, and updates the registry with the prior binding hash. UUID,
generation, native history, grants, queues and old uncertainty are preserved.
A successful identical repeat makes no additional CLI call. An incomplete claim
or missing completion receipt refuses and remains available for inspection.
Different executable bytes require independent acceptance, not this command.

The vendor documents [full-ID resume](https://antigravity.google/docs/cli/commands/resume/),
[headless soft-denial behavior](https://antigravity.google/docs/cli/headless/),
[permission precedence](https://antigravity.google/docs/permissions/) and
[terminal sandbox boundaries](https://antigravity.google/docs/sandbox).
Its documented `--sandbox` option can have no effect when the host sandbox is
unavailable. Actual coding-tier acceptance must verify containment and denied
operations, rather than relying on flags or a zero exit code.
