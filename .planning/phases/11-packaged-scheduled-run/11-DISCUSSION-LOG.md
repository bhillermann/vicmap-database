# Phase 11: Packaged Scheduled Run - Discussion Log

> **Audit trail only.** Do not use as input to planning, research, or execution agents.
> Decisions are captured in CONTEXT.md — this log preserves the alternatives considered.

**Date:** 2026-12-03
**Phase:** 11-packaged-scheduled-run
**Areas discussed:** Exit contract, Step failure & lock, last-run.json & last_success, Retention & CLI shape

---

## Exit contract

| Option | Description | Selected |
|--------|-------------|----------|
| Exit 0, flag it | Standing condition is not a failure; listed in last-run.json/run_finished | ✓ |
| Distinct code → success | e.g. exit 3 with SuccessExitStatus=3 | |
| Hard failure | Email every run until resolved | |

| Option | Description | Selected |
|--------|-------------|----------|
| Parse JSONL events | Keep CLI exit codes; classify closed-vocab events; unknown fails closed | ✓ |
| New CLI exit codes | Change check_baseline/run_baseline exit semantics | |
| Read the report files | Classify from completion.json / batch report | |

| Option | Description | Selected |
|--------|-------------|----------|
| Lock held: exit 0, skipped | skipped_lock_held, last_success not advanced | ✓ |
| Lock held: exit non-zero | Email on overlap | |

Standing set (multi-select): Expired awaiting zip ✓, Unclassified allowlisted mail ✓, Order awaiting review ack, Disk-space skip.

| Option | Description | Selected |
|--------|-------------|----------|
| No escalation, report only | Standing stays exit 0 indefinitely | |
| Escalate after N days | Persist first-seen; escalate to hard failure | ✓ |

First-seen storage: State file ✓ / vicmap_audit table. Threshold: 7 days / 14 days ✓ / per condition. Clock reset: when condition disappears ✓ / only on evidence change.

**Notes:** Unclassified mail reclassified only inside run_scheduled; check_baseline verdict unchanged.

---

## Step failure & lock

| Option | Description | Selected |
|--------|-------------|----------|
| Stand down entirely | Lock held at start → no steps, exit 0 | ✓ |
| Run read-only steps | Still run check_baseline | |

Preflight failure: Hard fail, no steps ✓ / Try every step anyway.
Step timeout: Unit timeout only (forward SIGTERM) ✓ / Per-step timeouts.
Cycle lock: Separate .scheduled.lock ✓ / Accept the gaps / Hand lock to children.

---

## last-run.json & last_success

| Option | Description | Selected |
|--------|-------------|----------|
| No hard failures | Advance on exit 0 incl. standing-only | ✓ |
| Fully clean only | Advance only with zero standing conditions | |

Location: Config root top level ✓ / Under runs/ or reports/.
History: Latest only + journal ✓ / Also per-run copy.
Versioning: schema_version integer ✓ / You decide.
run_finished content: Codes + order IDs ✓ / Counts only.

---

## Retention & CLI shape

| Option | Description | Selected |
|--------|-------------|----------|
| New prune_artifacts CLI | Dry-run default, --yes; called by run_scheduled | ✓ |
| Inside run_scheduled only | Library function + run_scheduled --dry-run | |

Config: New [scheduled] TOML section ✓ / CLI flags only.
CLI names: vicmap-* prefixed ✓ / Bare script names / Single dispatcher.
Config path: Required --config ✓ / Env var default.
Anomalies: Leave it, hard failure ✓ / Leave it, warn only.
runs/ retention: Defer to backlog / Include it ✓ (operator-approved scope addition).
runs/ rule: Strict name + age + lock ✓ / Also require terminal audit / Keep last N runs.

---

## Claude's Discretion

- Exact closed code names and last-run.json field layout
- Step-outcome enum
- Package derivation technique (as long as PKG-01/02 and env -i smoke hold)
- Optional `--only` selector on prune_artifacts

## Deferred Ideas

- Add RET-04 (runs/ retention) to REQUIREMENTS.md with traceability
- Per-condition escalation thresholds
- Per-run scheduled.json history
