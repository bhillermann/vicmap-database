---
phase: 07-audit-foundation-and-legacy-adoption
plan: 01
subsystem: database
tags: [postgres, psycopg, audit, ownership, append-only, ddl]

requires:
  - phase: 05.1-publication-marker
    provides: vicmap_audit.publication guard relation and the loader role grants style
provides:
  - db/provision_vicmap_audit_v2.sql, the by-hand idempotent DDL for six append-only audit tables
  - audit.decide_ownership and audit.claim_targets, the ownership decision the replace guard calls
  - audit.record_* and audit.read_* helpers for the tables Phase 9 fills
affects: [07-02, 07-03, 07-04, 09-batch-orchestrator]

actuals:
  tokens: 18700
  tasks: 3
  commits: 3

plan_head_before: 4315abfbd7f1a1971cc63c29a6cb2cc8cacd141f
plan_head_after: b0696b57a425c40c2612cb693e5e785ad7025f38
commits: 3

tech-stack:
  added: []
  patterns:
    - "database unique key arbitrates concurrent claims (INSERT ... ON CONFLICT DO NOTHING RETURNING, then re-read)"
    - "live tests execute the repository DDL text inside a superuser transaction that is always rolled back"
    - "independent-oracle model database with invariant checks, proven able to fail with scratch mutants"

key-files:
  created:
    - db/provision_vicmap_audit_v2.sql
    - vicmap_acquire/audit.py
    - tests/test_audit.py
    - tests/test_audit_provision.py
  modified:
    - tests/test_staging.py

key-decisions:
  - "audit.py is the third driver-boundary module; the allowlist was widened in the same commit as its driver import"
  - "claim_targets fails closed with AuditFailure if a conflicting insert leaves no visible owner on re-read"
  - "The model oracle resets its state every 20 operations, because operations only add state and a long run saturates"

patterns-established:
  - "Rolled-back provisioned transaction helper (_LiveAuditMixin._provisioned_transaction)"
  - "Race tests clean up by target_table through a superuser autocommit connection, before and after"

requirements-completed: []

coverage:
  - id: D1
    description: "v2 DDL: six tables, SELECT+INSERT grants only, precondition guard, idempotent"
    requirement: "ADOPT-01"
    verification:
      - kind: unit
        ref: "tests/test_audit_provision.py#ProvisionAuditV2ScriptTest"
        status: pass
      - kind: integration
        ref: "tests/test_audit_provision.py#LiveProvisionAuditV2Test"
        status: pass
    human_judgment: false
  - id: D2
    description: "Ownership decision and claim_targets: one owner per table, refusals name the owner"
    requirement: "ADOPT-02"
    verification:
      - kind: unit
        ref: "tests/test_audit.py#OwnershipDecisionTest, OwnershipModelOracleTest, ClaimTargetsCompositionTest"
        status: pass
      - kind: integration
        ref: "tests/test_audit.py#LiveOwnershipTracerTest"
        status: pass
    human_judgment: false
  - id: D3
    description: "Live claim race against provisioned tables (needs the D-126 operator checkpoint)"
    requirement: "ADOPT-02"
    verification:
      - kind: integration
        ref: "tests/test_audit.py#LiveClaimRaceTest (skipped on the real DB until D-126; passed on a scratch database)"
        status: unknown
    human_judgment: false
  - id: D4
    description: "Append-only record and read helpers (D-117)"
    verification:
      - kind: integration
        ref: "tests/test_audit.py#AuditRecordCompositionTest, LiveAuditRecordTest"
        status: pass
    human_judgment: false

duration: 11min
completed: 2026-11-05
status: complete
---

# Phase 7 Plan 01: Audit Foundation Tracer Summary

**By-hand v2 DDL creating six append-only vicmap_audit tables, and a psycopg-isolated audit.py where the order_layers primary key decides table ownership as the weaker vicmap_loader role**

## Performance

- **Duration:** about 11 min
- **Tasks:** 3 of 3
- **Files:** 4 created, 1 modified
- **Full suite:** 1033 tests, OK (skipped=2), against a 998 baseline

## Accomplishments

- `db/provision_vicmap_audit_v2.sql`: pure SQL, a `DO $guard$` precondition naming `current_database()`, six `CREATE TABLE IF NOT EXISTS` statements, two indexes, `GRANT USAGE` plus one `GRANT SELECT, INSERT` per table, nothing for `vicmap_reader`, and a commented verification block with `-- expect:` lines. It is not provisioned in the real database; that is the D-126 operator checkpoint (Plan 07-03).
- Rolled-back live proof under `SET ROLE vicmap_loader`: two script runs in one transaction both succeed, one INSERT per table succeeds, UPDATE/DELETE/TRUNCATE on all six tables raise InsufficientPrivilege, a duplicate target_table raises UniqueViolation, a publish row without run_ts raises CheckViolation, an adoption naming a non-owner raises ForeignKeyViolation. Afterwards `vicmap_audit.order_layers` is still absent and no `livetest_*` schema or database remains.
- `vicmap_acquire/audit.py`: `decide_ownership`, `OwnershipRefused` (codes `pub_target_unowned` and `pub_target_owned_by_other_order`, `str == code`), `claim_targets` (sorted order, one state statement per target, `ON CONFLICT (target_table) DO NOTHING RETURNING`, re-read after a lost race), `read_owner`, `record_order/message/artifact/outcome`, `read_outcomes`, `read_order_layers`, `ARTIFACT_ORIGINS`.
- Live tracer: a new `livetest_*` target claimed once, a re-claim writes nothing, a different order is refused naming the owner, and a live unowned table is refused as UNOWNED_LIVE.

## Measured results

**Oracle mutants** (`OwnershipModelOracleTest` model, 5000 operations, seed 20261105, run in a scratch interpreter against patched copies of `decide_ownership`; mutants not committed):

| Variant | Disagreements and invariant violations |
|---------|----------------------------------------|
| Real implementation | 0 |
| UNOWNED_LIVE mapped to CLAIM_NEW | 374 |
| Owner comparison ignoring order_id | 1891 |

**Live claim race** (`LiveClaimRaceTest`): skipped on the real database, with a message naming D-126, because `vicmap_audit.order_layers` does not exist there yet. To prove the test itself, it was run against a scratch database `livetest_racedb_<pid>` (created and dropped by the scratch script, v2 script applied, loader connections pointed at it). Both variants passed. Measured blocking time of the second claimer: 1.004 s when the first commits (refused as OWNED_BY_OTHER_ORDER) and 1.002 s when the first rolls back (second claims). This test must run green against the real database at the D-126 checkpoint.

## Task Commits

1. **Task 1: tracer, v2 DDL, claim_targets, allowlist** - `7beeee1` (feat)
2. **Task 2: decision oracle, claim composition, live race** - `26db91a` (test)
3. **Task 3: append-only record and read helpers** - `b0696b5` (feat)

## Deviations from Plan

### Auto-fixed Issues

**1. [Rule 1 - Bug] Model oracle saturated and stopped reaching refusal paths**
- **Found during:** Task 2
- **Issue:** Operations only add state, so over 5000 operations all six tables became owned within a few steps. A coverage guard showed only 3 UNOWNED_LIVE refusals, which made a zero-disagreement result weak evidence.
- **Fix:** The model resets (a fresh database) every 20 operations (`EPOCH_LENGTH`). The mutant counts above were measured after this fix.
- **Files modified:** tests/test_audit.py
- **Commit:** 26db91a

**2. [Rule 2 - Missing critical] Fail closed when a lost race leaves no visible owner**
- **Found during:** Task 1
- **Issue:** If the claim INSERT returned no row and the re-read found no owner, `decide_ownership(live_oid=None, owner=None)` would return CLAIM_NEW and claim_targets would report success having written nothing.
- **Fix:** That branch raises `AuditFailure`. It cannot occur at READ COMMITTED, so it is unreachable in normal operation.
- **Files modified:** vicmap_acquire/audit.py
- **Commit:** 7beeee1

The plan also asked for a mutant check on the provisioning grants only implicitly; a one-off scratch mutant (UPDATE added to the orders grant) confirmed the denial assertion would fail. Not committed.

## Known Stubs

None.

## Threat Flags

None. The new surface (six tables, claim INSERT) is exactly the plan's threat model (T-07-01 to T-07-06). The DSN credentials in the environment are in URL form and were not echoed to any output or file.

## Requirements

ADOPT-01 and ADOPT-02 are NOT marked complete. This plan delivers only the audit foundation and the audit-boundary half of ownership. Still outstanding for ADOPT-01: the interactive adoption CLI and its in-transaction OID and row-count re-check (later Phase 7 plans). Still outstanding for ADOPT-02: wiring `claim_targets` into `publish.py` so publishing actually refuses to replace unowned or foreign-owned tables (Plan 07-04), and the D-126 provisioning of the tables in the real database (Plan 07-03).

## Notes for later plans

- Nothing here is wired into `publish.py` yet, deliberately: the tables do not exist until D-126, so wiring now would break the next real publish.
- Ownership is schema-agnostic (accepted debt, Research Pitfall 9).
- `tests/test_audit.py` and `tests/test_audit_provision.py` each carry their own live mixin, as the plan specified.

## Self-Check: PASSED

- FOUND: db/provision_vicmap_audit_v2.sql, vicmap_acquire/audit.py, tests/test_audit.py, tests/test_audit_provision.py
- FOUND commits: 7beeee1, 26db91a, b0696b5 (on main)
- Full suite: 1033 tests OK (skipped=2: the two LiveClaimRaceTest tests, pending D-126)
