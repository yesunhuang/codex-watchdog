# Separate official Antigravity CLI sessions

The agy-headless backend owns a separate official Antigravity CLI conversation.
It does not attach to an original editor conversation. A peer can be monitored,
woken by Git and relayed through its existing authenticated private route after
opt-in. Gemini owns its native tools and permissions.

Prefer [canonical existing-peer binding](antigravity-existing-first-binding.md)
when the native UUID already exists. Retain original role, workspace, model
selection, native rights and writer custody. No executable/configuration/policy
hash, host application receipt or frozen `--settings` object is needed.

The older `agy-headless-init` creates its own explicit conversation and remains
an advanced compatibility command. Its bootstrap prompt requests inline text
only; that prose is not a WatchDog tool permission system. Do not create a new
session merely to replace an already existing peer. `agy-headless-enroll` and
normal workspace discovery use exact native UUID/root/current-user ownership.

Use `agy-headless-status`, `agy-headless-list` or `agy-workspace-status` for
bounded state inspection. Start only the existing supervised worker. Normal
handoff/return and explicit operator stop remain available, preserving pending
FIFO inputs and terminal claims. An active native writer must exit normally;
a path or metadata notice is not permission to create a second writer.

Native command denial, stderr, timeout or partial completion remains truthful
execution evidence. Readable retained output is delivered with the warning
`UNVERIFIED / PARTIAL — native run not confirmed complete`. No text gets a status.
Wrong UUID or recipient remains unsafe. Historical uncertain effects stay claimed
and are never automatically repeated; later independent work can proceed.

WatchDog uses stable native/provider event and input IDs. Existing address/index
hashes keep old session, custody and authenticated-route lookup bytes. It does
not hash tools, commands, permissions, source, AGENTS, output or SDK contents as
execution authority. A software update does not require re-enrollment.

See the [canonical lifecycle](antigravity-canonical.md) for platform acceptance,
source/installed version distinctions and the first genuine result requirement.
