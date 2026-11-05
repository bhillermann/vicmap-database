---
phase: 07-audit-foundation-and-legacy-adoption
plan: 03
subsystem: database
tags: [adoption, audit, vocabulary, lock-recheck, provisioning, postgres]

requires:
  - phase: 07-01
    provides: db/provision_vicmap_audit_v2.sql, audit.claim_targets, the live audit mixins
  - phase: 07-02
    provides: adoption.TableFacts, GeometryColumn, schema_digest
provides:
  - four Phase 7 ReasonCodes (pub_target_unowned, pub_target_owned_by_other_order, adopt_not_interactive, adopt_target_changed); totals 22 stages / 64 reasons
  - SafeFailure target_table and owner_order_id; SuccessEvent.table_adopted
  - audit.AuditPolicy, ConnectionFailed, ReadFailed, PrivilegeDenied, RecordFailed
  - audit.list_unowned_tables (read-only, repeatable read, exact count)
  - audit.adopt_table (LOCK SHARE, re-read OID/count/geometry/digest, two inserts, one commit)
  - the six v2 tables in the real vicmap_audit, SELECT+INSERT only for vicmap_loader (D-126)
affects: [07-04, 07-05, 07-06, adopt_tables CLI, publish replace guard]

actuals:
  tokens: 17800
  tasks: 3
  commits: 2

plan_head_before: 47fcf19aba55b4dc19e9e32d8d139093b175af3c
plan_head_after: 3fbee3fe1365da63e253b8185491f9952e1862a0
commits: 2

tech-stack:
  added: []
  patterns:
    - "write transaction re-reads every fact shown to the operator under LOCK SHARE and rolls back on any difference"
    - "ast proof over vicmap_acquire/*.py restricting which functions INSERT into order_layers and adoptions"
    - "pid-scoped throwaway publish schema; superuser cleanup deletes audit rows by target_table before dropping it"

key-files:
  created: []
  modified:
    - vicmap_acquire/evidence.py
    - tests/test_evidence.py
    - vicmap_acquire/audit.py
    - tests/test_audit.py

key-decisions:
  - "D-126 provisioning was done by the operator as gisuser, run twice, both exit 0; vmadd_address OID 1560522 unchanged"

patterns-established:
  - "Live adoption tests write to the real vicmap_audit only for livetest_adpub_<pid> targets and remove those rows in cleanup"

requirements-completed: []

coverage:
  - id: D1
    description: "Four reasons, no new Stage; vocabulary total at 22 stages and 64 reasons"
    requirement: "ADOPT-02"
    verification:
      - kind: unit
        ref: "tests/test_evidence.py#Phase07VocabularyTest"
        status: pass
      - kind: unit
        ref: "tests/test_audit.py#AuditVocabularyTest"
        status: pass
    human_judgment: false
  - id: D2
    description: "list_unowned_tables lists unowned loader tables with exact live facts and never lists owned ones"
    requirement: "ADOPT-01"
    verification:
      - kind: unit
        ref: "tests/test_audit.py#ListUnownedTablesTest"
        status: pass
      - kind: integration
        ref: "tests/test_audit.py#LiveListUnownedTablesTest"
        status: pass
    human_judgment: false
  - id: D3
    description: "adopt_table re-checks under SHARE lock; changed, dropped or recreated tables give CHANGED_SINCE_SHOWN with nothing written"
    requirement: "ADOPT-01"
    verification:
      - kind: unit
        ref: "tests/test_audit.py#AdoptTableCompositionTest"
        status: pass
      - kind: integration
        ref: "tests/test_audit.py#LiveAdoptTableTest"
        status: pass
    human_judgment: false
  - id: D4
    description: "Adoption never writes a publication row; only claim_targets and adopt_table INSERT into order_layers"
    requirement: "ADOPT-01"
    verification:
      - kind: unit
        ref: "tests/test_audit.py#AuditWriterProvenanceTest"
        status: pass
    human_judgment: false
  - id: D5
    description: "Real vicmap_audit provisioned: six tables, loader SELECT+INSERT only, reader no USAGE"
    requirement: "ADOPT-02"
    verification:
      - kind: integration
        ref: "07-03-PLAN.md Task 3 grant check (prints 'v2 provisioned ok')"
        status: pass
      - kind: manual
        ref: "operator D-126 verification queries (a)-(f)"
        status: pass
    human_judgment: true

duration: 13min (executor time; excludes the operator wait at the D-126 checkpoint)
completed: 2026-11-05
status: complete
---

# Phase 7 Plan 03: Adoption Boundary and D-126 Provisioning Summary

**Closed vocabulary for the replace guard and adoption, a read-only unowned-table listing with exact counts, and adopt_table that re-reads OID, row count, geometry and schema digest under a SHARE lock; the real vicmap_audit is now provisioned and every live audit test runs unskipped**

## Performance

- **Tasks:** 3 of 3 (Tasks 1-2 by a prior executor; Task 3 was the blocking operator checkpoint, closed here)
- **Files:** 4 modified
- **Full suite:** 1141 tests, OK, no skips (07-02 left 1092 tests with skipped=2, the D-126-pending race tests)

## Accomplishments

- `evidence.py`: `PUB_TARGET_UNOWNED`, `PUB_TARGET_OWNED_BY_OTHER_ORDER`, `ADOPT_NOT_INTERACTIVE`, `ADOPT_TARGET_CHANGED` with their `_FAILURE_POLICY` stages and hints; `SafeFailure` gains validated optional `target_table` and `owner_order_id`; `SuccessEvent.table_adopted`.
- `audit.py`: `AuditPolicy`; the closed failures `ConnectionFailed`, `ReadFailed`, `PrivilegeDenied`, `RecordFailed`; `UnownedTable` and `list_unowned_tables` (read-only, repeatable read, exact `count(*)`); `AdoptionOutcome`, `AdoptionResult` and `adopt_table` (LOCK SHARE, re-read, one `order_layers` row with source `adoption` and one `adoptions` row, one commit).
- AST proof (`AuditWriterProvenanceTest`): only `claim_targets` and `adopt_table` INSERT into `order_layers`, only `adopt_table` into `adoptions`, and the adoption path never names the publication table.
- The six v2 tables exist in the real `vicmap_audit`, and every live audit class now runs against them.

## Task Commits

1. **Task 1: closed vocabulary for the replace guard and adoption** - `1ab8fb0` (feat)
2. **Task 2: list_unowned_tables and adopt_table with lock re-check** - `3fbee3f` (feat)
3. **Task 3: D-126 operator provisioning** - no code commit (operator ran superuser DDL; recorded below)

## D-126 Provisioning

Date: 2026-11-05. Operator resume signal: "provisioned".

| Item | Value |
|------|-------|
| Superuser role used | `gisuser` (role name only; no credential recorded) |
| Script | `db/provision_vicmap_audit_v2.sql` |
| Run 1 exit code | 0 |
| Run 2 exit code | 0 (only "already exists, skipping" NOTICEs: idempotent) |
| (a) six `to_regclass` values | all non-null (orders, messages, artifacts, order_layers, adoptions, outcomes) |
| (b) vicmap_loader INSERT, SELECT | true on all six |
| (c) vicmap_loader UPDATE, DELETE, TRUNCATE | false on all six |
| (d) `count(*)` order_layers | 0 |
| (e) `count(*)` adoptions | 0 |
| (f) vicmap_reader USAGE on vicmap_audit | none |
| `'vicmap.vmadd_address'::regclass::oid` before (operator, step 1) | 1560522 |
| Same OID after the tests (executor, as vicmap_loader) | 1560522 (unchanged) |

Executor checks after the operator's response (all as `vicmap_loader`, read-only; no DSN printed):

- Plan grant check: printed `v2 provisioned ok` (30 table/privilege pairs, none wrong).
- `python -m unittest tests.test_audit tests.test_audit_provision -v`: **Ran 74 tests, OK, 0 skipped**. Previously skipped classes now pass:
  - `LiveClaimRaceTest`: 2/2 ok (refused after first commits; second wins after first rolls back)
  - `LiveListUnownedTablesTest`: 2/2 ok (loader-owned table listed with exact live facts; owned table not listed)
  - `LiveAdoptTableTest`: 5/5 ok (adopts once and writes no publication row; inserted row, dropped table, and dropped-and-recreated identical table each CHANGED_SINCE_SHOWN; non-owned table PrivilegeDenied)
  - also ok: `LiveOwnershipTracerTest` 1/1, `LiveAuditRecordTest` 1/1, `LiveProvisionAuditV2Test` 2/2
- After the live tests and again after the full suite: `vicmap_audit.order_layers` 0 rows, `vicmap_audit.adoptions` 0 rows (orders, messages, artifacts, outcomes also 0), no `livetest%` schemas left, `vicmap.vmadd_address` OID 1560522.
- Full suite `python -m unittest discover -s tests -p 'test_*.py'`: **Ran 1141 tests, OK**, no skips.

## Deviations from Plan

None in Task 3: the checkpoint ran as written. Tasks 1-2 were executed by a prior executor and handed over without reported deviations; their commit bodies note that the live adoption tests were first verified on a scratch database because the real tables did not yet exist. They now pass against the real database.

## Known Stubs

None.

## Threat Flags

None. T-07-14 is mitigated: the operator's verification queries matched, the automated grant check passes and the live tests run unskipped. T-07-11/T-07-13 are covered by `LiveAdoptTableTest` and `AuditWriterProvenanceTest`. No new surface beyond the plan's threat model.

## Requirements

ADOPT-01 and ADOPT-02 are NOT marked complete. They complete only after 07-06 (the interactive `adopt_tables` flow, the publish replace guard and the D-128 operator checkpoint against QGIS are still outstanding). PROHIB-20 stays `unresolved` in the plan's prohibition register; `AuditWriterProvenanceTest` is the evidence for it.

## Self-Check: PASSED

- FOUND: vicmap_acquire/evidence.py, tests/test_evidence.py, vicmap_acquire/audit.py, tests/test_audit.py
- FOUND commits: 1ab8fb0, 3fbee3f (ancestors of HEAD on main)
- Measured: 2 commits from plan_head_before 47fcf19 to plan_head_after 3fbee3f
- Grant check `v2 provisioned ok`; targeted run 74 OK, 0 skipped; full suite 1141 OK
