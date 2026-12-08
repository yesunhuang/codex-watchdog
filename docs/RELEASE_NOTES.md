# Codex WatchDog 3.4.3

Ordinary changes to AGENTS.md, GEMINI.md, skills and other project instructions
no longer suspend a managed Gemini session or require a new qualification.
Historical context/configuration digests remain readable as audit metadata.
Exact native owner, UUID, workspace identity, configured tool permissions,
authenticated recipients, credential masking and durable no-replay claims remain
enforced for each action.

Recoverable validation or provider failures now warn at the affected session or
operation boundary while the monitor continues other Git observations, provider
polling and healthy session work. A refused unsafe action does not disable the
whole control runtime. Explicit operator stop, pause and handoff still work.
Truly process-wide resource exhaustion remains an explicit supervisor diagnostic.

The 3.4.2 output policy is retained: recoverable genuine partial/unverified output
uses the existing authenticated route with an **UNVERIFIED / PARTIAL** warning.
Uncertain historical effects are never replayed, and invalid destinations never
receive a fallback send.

Existing profiles, current-user secure stores, routes, native grants, UUIDs and
FIFO history are preserved. Upgrade predecessor: public 3.4.2. Windows x64,
macOS ARM64 preview and Linux x64/ARM64 share one source. Package acceptance does
not establish Linux native Gemini execution, original-editor attachment or
reboot/pre-login persistence. Current-user startup remains host configured.

See the [canonical CLI guide](antigravity-canonical.md) and
[existing-native schema](antigravity-existing-native-schema.md).
