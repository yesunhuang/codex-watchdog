# Bounded native turns

Turn budgets bound transport IO and runtime, not permissions. Existing peer
profiles can retain their selected budget without a host qualification or
content digest. The optional legacy-shaped resource data is:

```json
{"turn_budget":{"schema_version":1,"timeout_seconds":3300,"stdout_bytes":1048576}}
```

The supported maximum is7200seconds and1048576stdout bytes; ordinary defaults
remain bounded. Event count, per-frame and stderr limits still constrain memory.
A long native writer is never force-killed by a graceful-only companion merely
because its print timeout elapsed. Its actual live writer/custody fence remains
until normal exit. No result or native completion is invented from elapsed time.

The native CLI owns mode, sandbox, tool approval and model selection. Changing
AGENTS, a native permission, software or model preference does not require
HOST_QUALIFIED data or a WatchDog content-policy successor. Old profile fields
remain historical metadata and existing turn budget values remain usable.

A real user pause/handoff remains explicit. A denied tool or check error reports
only that affected action and leaves healthy monitoring/polling active. Retained
partial native output uses warning relay with its original input identity; old
terminal or uncertain inputs are never replayed to obtain a clean result.
