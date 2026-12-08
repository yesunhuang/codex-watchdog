# Codex WatchDog 3.4.4

Gemini/Antigravity CLI sessions now use their own native settings and approvals
for tools, Git, mode and sandbox. WatchDog no longer injects a frozen permission
overlay or requires host requalification after instruction, settings, model or
software changes. Existing sessions keep their original conversation UUID,
workspace, current-user ownership, sole writer and authenticated relay route.

Runtime content checksums and their permission gates have been removed, including
legacy executable, policy, configuration, project, binding, receipt and output
pins. Historical fields remain readable. Established session/route/custody index
keys retain their bytes; native/provider effects use stable input, event, message,
turn and attempt IDs. Uncertain or terminal historical effects are never replayed.

An individual native denial or metadata/provider failure warns at the affected
operation while healthy sessions continue. Genuine recoverable output still
uses the authenticated original route with the prominent **UNVERIFIED / PARTIAL**
warning when native completion is unconfirmed. Execution verification and
provider delivery remain separate observations.

Upgrade predecessor: public 3.4.3. Existing configuration, current-user secure
stores, routes, queues, native settings and rollback copies are preserved.
Windows x64, macOS ARM64 preview and Linux x64/ARM64 share one source. Distribution
checksums, icon, privacy and package upgrade checks remain offline release gates.
Packages do not establish Linux native Gemini execution, original-editor
attachment or reboot/pre-login persistence.

See the [canonical CLI guide](antigravity-canonical.md) and
[native ownership and compatibility](antigravity-existing-native-schema.md).
