# Existing-Native Qualification Data Schema (Portable v1)

This closed, data-only schema defines the operator inputs and canonical migration
receipt for `codex-watchdog --runtime <control> agy-workspace-qualify-existing`.
All examples below use placeholders only. WatchDog validates data files and live
host artifact hashes only; it never imports or executes host/broker Python code.

## Operator CLI

```text
# 1. Migrate paused schema2 control + one enrolled target in place (stays paused):
codex-watchdog --runtime /path/to/control agy-workspace-qualify-existing \
  --conversation 00000000-0000-4000-8000-000000000001 \
  --qualification-file /path/to/qualification-v1.json \
  --qualification-sha256 <64-hex> \
  --application-file /path/to/application-receipt-v1.json \
  --application-sha256 <64-hex> \
  [--executable /path/to/agy] [--vendor-db /path/to/conversation_summaries.db] [--registry /path/to/targets.sqlite3]

# 2. Explicitly unpause after inspecting canonical-migration.receipt.json:
codex-watchdog --runtime /path/to/control agy-workspace-qualify-existing --activate-control

# 3. CAS rollback a paused or interrupted transaction by UUID:
codex-watchdog --runtime /path/to/control agy-workspace-qualify-existing \
  --rollback-transaction 00000000-0000-4000-8000-000000000099 [--registry /path/to/targets.sqlite3]
```

## 1. Immutable Prepared Qualification (`qualification-v1.json`)

Closed top-level keys (`schema_version: 1`, `<= 65536` bytes, owner-private regular
file, `st_nlink == 1`, no symlinks):

```json
{
  "schema_version": 1,
  "qualification_id": "00000000-0000-4000-8000-000000000010",
  "status": "QUALIFIED_SPEC",
  "owner": {
    "host": "example-host",
    "user": "uid:501"
  },
  "conversation_id": "00000000-0000-4000-8000-000000000001",
  "workspace_identity": {
    "device": 1,
    "identity": "<64-hex-directory-identity>",
    "inode": 2,
    "path": "/path/to/workspace"
  },
  "workspace_context_sha256": "<64-hex>",
  "executable": "/path/to/agy",
  "executable_sha256": "<64-hex>",
  "configuration_sha256": "<64-hex-v3-snapshot>",
  "predecessor": {
    "path": "/path/to/receipts/previous-identity.json",
    "sha256": "<64-hex>"
  },
  "model": "gemini-4-carbon-high",
  "effort": "high",
  "effort_encoding": "model-id",
  "model_catalog_entry": "gemini-4-carbon-high\tGemini 4 Carbon (High)",
  "model_catalog_sha256": "<64-hex>",
  "native_profile": {
    "schema_version": 1,
    "expected_permission_mode": "request-review",
    "sandbox": true,
    "effort_encoding": "model-id",
    "policy": {
      "agentMode": "",
      "allowNonWorkspaceAccess": false,
      "enableTerminalSandbox": true,
      "permissions": {
        "allow": [],
        "ask": [],
        "deny": []
      },
      "toolPermission": "request-review",
      "useG1Credits": false
    },
    "policy_sha256": "<64-hex-canonical-encoded-policy>"
  },
  "authorization_reference": "owner-ref-example",
  "prepared_at": "2026-12-05T00:00:00Z",
  "note": "Immutable prepared qualification specification."
}
```

## 2. Completed Host Application Receipt (`application-receipt-v1.json`)

Must have `"applied": true`, `"status": "HOST_QUALIFIED"`, and all six host checks
equal to `true`. `actual_checks.canonical_migration` is `false` prior to migration
(no circular receipt requirement). Unapplied templates (`applied: false` or
`status != "HOST_QUALIFIED"`) fail closed before claim.

```json
{
  "schema_version": 1,
  "qualification_id": "00000000-0000-4000-8000-000000000010",
  "applied": true,
  "status": "HOST_QUALIFIED",
  "owner": {
    "host": "example-host",
    "user": "uid:501"
  },
  "conversation_id": "00000000-0000-4000-8000-000000000001",
  "workspace_identity": {
    "device": 1,
    "identity": "<64-hex-directory-identity>",
    "inode": 2,
    "path": "/path/to/workspace"
  },
  "workspace_context_sha256": "<64-hex>",
  "executable": "/path/to/agy",
  "executable_sha256": "<64-hex>",
  "configuration_sha256": "<64-hex-v3-snapshot>",
  "qualification_path": "/path/to/qualification-v1.json",
  "qualification_sha256": "<64-hex>",
  "predecessor": {
    "path": "/path/to/receipts/previous-identity.json",
    "sha256": "<64-hex>"
  },
  "postimage_artifacts": {
    "/path/to/host/qualification-reader.py": "<64-hex>",
    "/path/to/host/service.py": "<64-hex>",
    "/path/to/host/native_test.py": "<64-hex>"
  },
  "actual_checks": {
    "exact_native_preflight": true,
    "signed_image": true,
    "native_FLOCK_free": true,
    "routine_policy_unchanged": true,
    "broker_guard_source_unchanged": true,
    "postimage_readback": true,
    "canonical_migration": false
  },
  "model": "gemini-4-carbon-high",
  "effort": "high",
  "effort_encoding": "model-id",
  "model_catalog_entry": "gemini-4-carbon-high\tGemini 4 Carbon (High)",
  "model_catalog_sha256": "<64-hex>",
  "authorization_reference": "owner-ref-example",
  "applied_at": "2026-12-05T00:01:00Z",
  "native_attempts": 0,
  "note": "Host qualification applied; canonical WatchDog migration pending."
}
```

## 3. Canonical Migration Output (`<control>/migrations/<tx_id>/canonical-migration.receipt.json`)

Written exclusively by `agy-workspace-qualify-existing` after exclusive backups,
atomic publication of `consent.json` (`schema_version: 3`, `mode: "existing-native"`),
`binding.json` (`schema_version: 4`, `text_only_consented: false`), and target-row
catalog CAS update. Control remains paused (`control_remains_paused: true`) until
explicitly unpaused.

The receipt and completed transaction identify the exact catalog path and current
binding/consent hashes. Activation and native admission verify those current
records. An interrupted transaction stays paused; use its CAS rollback command.
Migration refuses before writes when another waiting, ready or active target
shares the control, preserving that target's existing consent.

The literal policy has exactly `agentMode`, `toolPermission`,
`allowNonWorkspaceAccess`, `useG1Credits`, `enableTerminalSandbox` and
`permissions`. The last object contains `allow`, `ask` and `deny` lists of bounded
strings. Keep the qualified existing rules; empty example lists are placeholders.
Unknown settings and boolean schema-version aliases are refused.

## Compatibility & Fail-Closed Guarantees

- Default strict-text `schema_version: 2` consents and `schema_version: 3` targets
  remain unchanged.
- Older consent readers reject `schema_version: 3` and older target readers reject
  `schema_version: 4`.
- `existing-native` qualifies strictly **one** existing enrolled UUID; new-session
  discovery and other UUIDs fail closed (`headless_workspace_existing_native_uuid_mismatch`).
- Native argv passes `--sandbox`, `--model <exact>`, `--conversation <exact>`,
  `--settings <literal-policy>`, `--disable-slash-commands`, and omits `--effort`
  for `effort_encoding: "model-id"`.
- Stream parsing enforces `expected_permission_mode: "request-review"`, exact UUID,
  exact cwd, exact returned model, zero tool events, and rejects contradictory
  `init.effort` (reporting `effort_evidence: "returned-model-catalog-variant"` when
  no native effort field is emitted).
