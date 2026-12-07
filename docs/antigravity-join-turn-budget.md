# Qualified Join turn budgets

Existing qualified peer profiles v2/v3 default to a 300-second native turn;
text-only profiles retain 120 seconds. A scientific peer may explicitly opt into
a longer turn through its reviewed host qualification:

```json
"capabilities": {
  "git_wake": true,
  "native_tools": ["read_file", "write_file", "run_command"],
  "turn_budget": {"schema_version": 1, "timeout_seconds": 3300, "stdout_bytes": 1048576}
}
```

The optional budget is versioned, closed, integer-only and limited to 300–7200
seconds. It is pinned by the qualification/application hashes and canonical
binding, and requires the normal paused policy-successor migration. Editing a
live receipt or adding an environment variable cannot increase the deadline.
Old controls remain readable with their existing deadlines; an older worker
refuses the new capability rather than silently treating it as accepted.

The optional `stdout_bytes` field bounds the complete current-turn native stream
at 262144–1048576 bytes. Its absence preserves the historical 262144-byte cap.
Both IO collection and result parsing enforce the same qualified limit. Event
count, 64-KiB event/tool limits, final-answer verification and rejection of failed
tools or nonempty stderr remain unchanged. This accommodates a longer series of
valid scientific tool results without unbounded buffering or history scraping.

This changes one turn's deadline, not native permissions, model, role, provider
routes, queue ownership, bounded stream evidence or result acceptance. The
same official native adapter, FIFO, exact original UUID, claim-before-effect,
terminal uncertainty and no-replay rules apply. It neither starts a detached
subtask nor promises survival across logoff/reboot. A completed current native
result and genuine mapped provider message remain required for relay acceptance.

Use a budget consistent with the approved project checkpoint boundary. A
55-minute setting proved too short for a scientific optimization with a
two-hour project boundary. The canonical Git prompt states the actual
bound turn limit and asks the peer to finish a safe checkpoint within it. Longer
settings still require explicit qualification; other controls keep their defaults.

Changing project startup instructions such as AGENTS.md invalidates the pinned
workspace context. Review the actual owner instruction and prepare a qualified
successor at an idle custody boundary. Preserve an active original native writer;
never kill it, rewrite its vendor database, import a private launcher capture as
a completed canonical turn, or replace its UUID to resume monitoring.

The normal disable command may pause an existing-native control whose startup
context has changed. This reduction of authority verifies the original current
owner, root, binding, enabled-state hash, catalog and completed transaction; it
does not authorize execution under changed instructions. Tampered or foreign
authority still refuses, and activation still requires completed qualification.
