# First binding of an existing native peer

In3.4.4, use `agy-workspace-bind-existing` for an original conversation that has
no WatchDog binding. It keeps its UUID, role and workspace. The CLI's native settings
and approval mechanisms own its tools; WatchDog adds no command grant,
mode/sandbox override, permission overlay or host attestation requirement.

Verify the original exact UUID/root/current OS owner and sole native writer.
When native custody is available, select a new private control directory outside
the writer and the existing authenticated private provider destination. Reuse
current-user credentials and authorized humans; do not create a replacement
conversation or route to an unverified recipient.

```text
codex-watchdog --runtime <new-private-control> agy-workspace-bind-existing --workspace <original-writer> --conversation <original-native-uuid> --model <user-selected-model> --effort <selected-effort> --executable <installed-official-agy> --channel <existing-private-channel> --authorization-reference <project-authority> --request-id <new-binding-operation-uuid>
```

The operation registers the exact target, creates an empty canonical FIFO and
stays paused. It invokes no model and sends no provider message. Inspect its
recorded identity, then explicitly activate the control and use the normal
supervised `agy-workspace-run` worker. Confirm the actual worker PID/birth and
current custody. A Git checkout alone does not update an installed worker.

Already bound peers keep their current control, generation, queues and claims.
Do not re-enroll them for an instruction edit, software update or native approval.
Old3.4.3 hash and host-receipt fields remain historical metadata. See
[compatibility and native ownership](antigravity-existing-native-schema.md).

Acceptance uses a fresh actual project Git event, one canonical input, the same
native UUID, real project work and a genuine mapped bot result/readback. Native
Git writes belong to the peer. Retain prior genuine human reply evidence; only
the human owner supplies a new reply-phase test. Preserve scientific work and
terminal uncertainty; no automatic native or provider replay.
