# Linux native observation boundary

`agy_linux.current_owner()` is an additive, read-only custody adapter for the
model-neutral passive observer. It is not an execution backend or a model selector.
The current integration is a library callback bound by its caller to one reviewed
executable SHA256, canonical workspace and exact vendor conversation UUID.

The Linux adapter requires an unprivileged current user, a private canonical
zero-byte vendor presence file, one whole-file exclusive FLOCK holder and a live
same-UID process. It correlates the kernel device/inode with PID, boot ID and start
ticks, exact executable bytes and mapped inode, and canonical cwd. It repeats the
process, lock and path checks before returning. It never acquires the vendor lock.
Missing, ambiguous, changed, unsupported or inaccessible metadata refuses custody.
In particular, absence is never proof that managed execution is available.

Each sample has finite metadata and executable-size budgets. It does not read
conversation transcripts, credentials, model catalogs, settings or historical
provider messages, and does not invoke a CLI or a model. Model and effort are not
identity inputs. A refused custody sample can coexist with indexed passive
activity observation; neither result grants native execution.

Native qualification of the official ARM64 CLI distinguishes three interfaces:

- Ordinary CLI: a disposable zero-input terminal session exposed a real presence
  FLOCK, exact native writer and cwd, accepted by the adapter.
- ACP: a new disposable zero-turn session was visible in the indexed metadata,
  but its lifecycle did not supply that ordinary-CLI presence proof. Observation
  remained useful with custody unknown and execution disabled.
- ACP restart: same-server model/effort selection survived close/resume, while
  a fresh server reported a different default. This observed version/fixture is
  a counterexample to assuming that omitted model flags preserve user selection;
  it is not a new inference, an all-version rule or current-model provenance.

Managed turns still require a supported fresh current-model/effort/policy record,
authorized sole-writer handoff, native FIFO and a durable per-attempt claim. The
reader does not establish these gates or qualify Slack/Git dispatch. Ordinary
first-run onboarding must be completed by the account owner before subsequent
native model qualification; no choices or terms are accepted by this adapter.

Systemd user-unit enablement and an existing linger configuration indicate boot
readiness. A real reboot-before-login proof requires a separately authorized safe
maintenance window, home/unlock and credential-boundary evidence. No boot, login,
encryption, service or security settings are changed here. A headless host without
an original vendor GUI has no original-GUI takeover result; a CLI session cannot
substitute for one.
