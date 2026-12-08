# Codex WatchDog development guidelines

## Native permission ownership

WatchDog locates sessions, monitors Git and relays authorized output. The native
Gemini CLI owns tools, Git approval, mode and sandbox. Do not inject frozen
permission settings or require content-hash qualification after ordinary changes.
Retain exact UUID/root/current-user/writer custody and authenticated route keys.
Use stable native/provider effect IDs; old terminal claims never replay. Legacy
content hashes are inert. Distribution checksums remain offline release evidence.

## Output verification and delivery

Deliver recoverable actual native output even when execution is unverified or
partial, prominently labeled `UNVERIFIED / PARTIAL — native run not confirmed
complete`. If no readable output survives, send a truthful warning/status.
Stderr, timeouts, failed tools, missing model/effort/final-response evidence and
post-IO execution-context drift affect verification; they do not independently
veto notification. Keep exact authenticated sender/recipient/session routing,
credential privacy, native execution/tool permissions, custody and durable
one-shot delivery claims. Never replay native work, fabricate missing text,
forward foreign-session content or fall back to a guessed destination.

These rules are durable project constraints for future implementation work. Treat them as architecture invariants, not optional preferences.

## Core boundaries

- Keep WatchDog lightweight, deterministic, and easy to inspect.
- WatchDog observes, wakes, notifies, and relays; it is not another AI agent.
- WatchDog observes Git; Codex owns Git. WatchDog must not stage, commit, pull, merge, rebase, reset, checkout, or push.
- Preserve ownership of the existing VS Code Codex thread. Do not create a second session merely to simplify integration.
- Prefer the smallest reliable mechanism that solves a real dogfood problem. Avoid speculative orchestration and premature abstraction.
- Preserve fail-closed behavior for ambiguous targeting, delivery, authorization, and remote-state resolution.

## WatchDog-relayed questions and blockers

WatchDog relays final output, not interim questions. Continue already-authorized work autonomously when no user input is needed. When progress requires a user decision, clarification, approval, or missing information:

- **Stop the affected work and end the current assistant turn with the question or blocker in the FINAL output.** State exactly what is blocked, the decision or information required, relevant evidence, and what can resume after the answer.
- Do not ask only in commentary, an interim progress update, or a tool's question UI and then keep the same run alive waiting for a reply. Do not bury the request in a report without making it explicit in the final output.
- Resume the blocked work only after the user replies and any required approval has been obtained. Silence or elapsed time is not approval.
- This changes question delivery only. Preserve existing authorized autonomy, safety and approval requirements, ownership, and execution/release gates; never bypass a required confirmation to avoid stopping.

## Upgrade and configuration compatibility

**Upgrade must preserve user state by default. Reconfiguration is a failure mode, not a normal upgrade step.**

Every release and packaging change must follow these rules:

1. **Read previous-version state automatically.** A new version must discover and reuse an existing current-user runtime/profile whenever the stored state is compatible.
2. **Version persistent schemas.** Durable configuration/runtime formats that may evolve must carry an explicit schema/version marker or an equivalent unambiguous migration discriminator.
3. **Migrate explicitly and idempotently.** Migrations must be deterministic, safe to run more than once, and must not duplicate, reset, or silently discard user state.
4. **Prefer non-destructive migration.** Do not overwrite or delete the previous usable state until the replacement has been validated. Create an atomic backup/snapshot when a migration changes durable state materially.
5. **Preserve user choices.** Reuse existing Slack, Outlook, Duo/remote, runtime, notification, workspace, and other saved settings whenever their semantics are still supported. Preserve unknown/nonconflicting keys where practical instead of normalizing them away.
6. **Keep secrets in their existing security boundary.** Do not export, decrypt, copy into the release bundle, or downgrade DPAPI/OAuth/credential material merely to perform an upgrade. Reuse the existing current-user secure store in place.
7. **Do not fake reauthorization.** If an external provider or a security boundary genuinely requires fresh consent, login, trust, or Duo interaction, explain exactly what must be repeated and why. Preserve all unrelated configuration.
8. **Rollback must remain possible when practical.** A failed migration must leave the prior version's usable state recoverable. Avoid one-way schema destruction unless there is a documented, necessary reason.
9. **Release acceptance must include upgrade testing.** For every versioned Windows release, test at least the immediately previous public release profile/runtime -> candidate release path. The user must not have to re-enter unchanged configuration.
10. **Fresh install and upgrade are different acceptance paths.** A clean install test does not substitute for migration/upgrade testing.

When a proposed feature or packaging change conflicts with these rules, stop and report the compatibility tradeoff before implementing a breaking migration.

## Release discipline

- **Public repository hygiene.** Remove merged public topic branches by default once their useful work is reachable from `main` and no open PR, active release or build still requires the branch. Keep GitHub's automatic head-branch deletion enabled when available; otherwise perform the same audit and deletion manually after merge. Before retiring a superseded branch, prove its work is retained, close its superseded PR, and record the old head and disposition. Preserve active release and other agents' working branches. Never rewrite history to simplify cleanup.
- **README describes the current product.** Keep the three root translations aligned and concise: purpose, architecture, supported topologies, Quick Start, current usage, and detailed-document links. Release history belongs in GitHub Releases, operational detail in `docs/`, and dogfooding chronology in `doc/Progress/`. Prepare housekeeping separately when changing a README would disturb an accepted release revision; publish the documentation-only cleanup after that release.

- **GitHub Actions authorized again (user instruction, 2026-09-17).** The user reversed the September 11 restriction. Public release builds and checks may use GitHub-hosted runners. Preserve all native package, privacy and upgrade gates. Review the verified artifacts before publishing a draft; do not substitute a workflow start for successful acceptance. Keep the private development repository's Actions disabled unless needed and separately authorized.

- `pyproject.toml` is the canonical application version source unless the architecture explicitly changes.
- Do not overwrite an existing release/tag to hide a packaging or migration error; publish a new version.
- Every Windows release executable must embed the approved Codex WatchDog application icon in the executable itself. Shipping the PNG/logo beside the EXE or merely including it in the ZIP does not satisfy this requirement. Release acceptance must verify the built Windows executable contains the intended icon resource.
- Public release artifacts must not contain local runtime state, credentials, private paths, private hostnames, or development-repository history.
- Maintain the private development/control repository separately from the sanitized public product repository.
- Prefer real dogfood evidence and minimal fixes over speculative hardening. Keep "repairing the tire while driving" compatible with the invariants above.
