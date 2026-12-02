# Codex WatchDog 3.0.0 candidate

Add an opt-in Windows observer for one explicitly bound conversation in Google's
official Antigravity VS Code extension. It authenticates the current window,
signed process images, process births, callback ancestry and input-pipe server;
correlates a bounded normal first-pass no-tool transcript span; and reuses the
existing notification-only path with durable at-most-once claims. It never emits
an executable reply ticket, approval or continuation. Original-extension idle
external wake remains unsupported. Native callback and real notification
acceptance are required before publication; the candidate is not yet released.

The original-extension observer is Windows-only. A separate headless Antigravity
CLI worker and its background registration are not integrated product features
in this release. No hook is automatically installed in a real user workspace.

The major version is a naming decision, not a state reset. Existing Codex native
sessions, compatible profiles, credentials, grants, tickets, consumed UUIDs and
uncertain notification claims remain preserved. Every shared-source platform is
rebuilt from the same revision. Package gates use actual public 2.3.14 executables
before candidate upgrades: Windows x64, macOS ARM64 preview, Linux x64 and ARM64.
Fresh-install, owner-lock, privacy/security and Windows embedded-icon checks
remain separate required gates.

# Retained 2.3.14 behavior

Fix a relay race in which a valid reply consumed its one-shot ticket before
finding that the local native-owner fence was busy. Slack human and authorized
bot replies, Feishu/Lark and OneBot now acquire that fence before admission and
hold it through dispatch. A busy unclaimed reply can defer without losing its
poll position; healthy active parents continue making bounded progress.

Fix Git wake eligibility after a genuine conversation reactivation. Activation
no longer records the outstanding upstream tip as attempted without dispatch.
The normal current-tip scheduler and durable exact claims still decide whether
a wake can occur. Previously attempted or uncertain effects remain terminal;
there is no history replay, backlog scan, session replacement or state reset.

Saved profiles, provider credentials, routes, grants, queues and original native
writers remain preserved. All affected Windows x64, Linux x64/ARM64 and macOS
ARM64 preview packages use the same canonical source. Windows upgrade acceptance
uses immediately previous public 2.3.13, with package/privacy, embedded-icon and
native preservation checks retained.
