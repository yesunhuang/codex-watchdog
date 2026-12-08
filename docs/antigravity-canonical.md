# Canonical Gemini/Antigravity lifecycle

WatchDog supports one opted-in lifecycle: discover the native conversation UUID,
register its exact workspace/current-user/generation, observe Git, admit one FIFO
input, run the original native session when its writer is available, and relay
its actual response through the authenticated private route. A human reply uses
that same UUID and FIFO. WatchDog never performs repository Git writes.

The Gemini CLI owns native permissions, mode, sandbox, model preferences and
approvals. WatchDog sends no frozen permission settings or command allowlist.
Instruction edits and software/native permission updates require no content
requalification. Old3.4.3 profiles and hash fields remain readable as history.
Existing session/catalog/custody/route keys and terminal claims remain unchanged.

For an unregistered existing peer, use
[zero-turn first binding](antigravity-existing-first-binding.md). It stays paused
until explicit activation, without a model call or a reply invitation. For an
already enrolled peer, retain its existing control and UUID. Automatic workspace
discovery uses indexed native identity and custody; it does not spend a diagnostic
model turn proving permissions. A genuine first queued result precedes a reply
invitation. The normal controller is `agy-workspace-run`.

`agy-workspace-enable-text` and `agy-workspace-launch` remain explicit managed
launch entry points; text prompts do not create an independent tool-permission
engine. `agy-workspace-qualify-existing` is a historical compatibility entry
point, not a host permission approval procedure. Native settings are never
copied into global configuration or turned into automatic approvals.

Current-user owner/root/UUID/generation, sole native writer and recipient authority
remain checked. No latest-thread guess, replacement UUID, transcript import,
shadow queue, duplicate sender, native replay or impersonated human is allowed.
A held TUI keeps its custody until normal release. A check error refuses only the
unsafe action and reports a warning while other monitoring and polling continues.

Retained actual partial output uses the prominent warning
`UNVERIFIED / PARTIAL — native run not confirmed complete`. Missing text receives
a truthful status. Provider delivery and native completion are separate gates.
Use the original input/event/attempt identifiers for durable at-most-once claims;
closed tickets stay retired and only the last four valid session tickets remain.

Windows and Mac have recorded original-session Git/native/private-result and
human-reply evidence. A new version's native/package acceptance is recorded
separately. Linux packages and source tests do not establish Linux native Gemini
E2E. Original-editor observation, GUI attachment and headless CLI ownership are
separate capabilities; no CLI result proves original-GUI attachment or Stop.

For details see [native ownership and compatibility](antigravity-existing-native-schema.md)
and [bounded native turns](antigravity-join-turn-budget.md). Release checksums are
offline distribution evidence; runtime keys hash only established session,
custody, route, provider message/request and claim indices.
