# macOS native adapter boundaries

The experimental `agy_macos` reader is passive. It does not register a workspace,
invoke a model, grant tools, take over a GUI, or alter a running installation.

`native_owner(uuid, workspace, executable)` accepts an existing zero-length
vendor presence resource only when repeated kernel checks prove one held opener,
the same current-user process generation, exact executable file generation and
canonical cwd. Unknown or ambiguous evidence refuses custody. A released resource
does not prove that a previously expected author exited. This proof is a point
sample; managed execution still needs its own admission and handoff fences.

`observe_session` combines a bounded indexed metadata lookup with that point
sample. Unknown native custody retains readable passive metadata while execution
stays disabled. It never infers a model from a global default. Model, effort and
effective policy must come from fresh supported vendor evidence for each managed
action; they are not permanent session identity. The shared managed pipeline must
integrate this adapter separately before it can claim Mac execution support.

## CLI and GUI are different custody scopes

[Google's ACP documentation](https://antigravity.google/docs/cli/acp) describes
an editor launching the CLI as its own stdio subprocess. The official
[1.5.20 release](https://github.com/google-antigravity/antigravity-cli/releases/tag/1.5.20)
explicitly excludes conversations belonging to other apps from CLI session listing
and rejects cross-app load/resume with error `-32002`. CLI ACP success therefore
does not establish original Antigravity extension/desktop conversation attachment.

ACP session model/effort selectors can change without changing its UUID. Those
metadata acknowledgements alone prove neither inference under the selected model
nor the native presence fence used by an ordinary interactive CLI. In a native
1.5.24 metadata-only lifecycle, no presence resource was exposed for the ACP UUID;
the reader correctly refused custody. Do not synthesize one or use a CLI session
as replacement proof for an original GUI conversation.

Original-GUI execution needs a documented same-app API, genuine original
conversation identity and a supported single-writer handoff. Until those exist,
leave execution unavailable. No private hub RPC, vendor database rewrite or UI
injection is a substitute.

## Before login is different from an enabled LaunchAgent

Apple's [launchd lifecycle](https://developer.apple.com/library/archive/documentation/MacOSX/Conceptual/BPSystemStartup/Chapters/CreatingLaunchdJobs.html)
starts user agents when the user logs in. The current per-user WatchDog service
does not establish boot-before-login behavior.

Three phases must be distinguished:

| Phase | Secure boundary |
| --- | --- |
| FileVault pre-unlock | Encrypted user data remains unavailable without authorized unlock; no WatchDog bypass. |
| macOS booted, login window | A separately approved system daemon could run a credential-free, unprivileged health subset. It must not load user provider tokens, workspace state or GUI conversations. |
| User authenticated | The existing per-user LaunchAgent can use its compatible runtime and current-user secure store, subject to actual TCC/Keychain access. |

[Apple Keychain contexts](https://developer.apple.com/documentation/technotes/tn3137-on-mac-keychains)
limit the data-protection Keychain to a user login context.
[SMAppService registration](https://developer.apple.com/documentation/servicemanagement/smappservice/register())
requires administrator approval for a LaunchDaemon. A `UserName` in a daemon plist
does not manufacture a logged-in user's Keychain, TCC grants or GUI session.

A possible system health subset would have a separately signed, administrator-
approved helper, a dedicated unprivileged identity, no user-home/runtime/provider
access, no model/agent dispatch, no credentials and no remote listener. It could
report only boot/service readiness to a machine-owned bounded status file. That
is a proposed separate capability, not an installed or boot-tested feature.

The safe existing fallback is deferred authenticated per-user startup. Do not
disable FileVault, move credentials to a system keychain, change privacy policy,
or reboot a live research machine to manufacture pre-login acceptance. A real
reboot test requires an independently approved safe maintenance/disposable host
gate. Full requested parity remains unaccepted while these OS/vendor boundaries
are unresolved; any reduced release scope requires an explicit owner decision.
