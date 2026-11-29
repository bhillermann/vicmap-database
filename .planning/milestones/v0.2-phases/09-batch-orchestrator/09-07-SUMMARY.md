---
phase: 09-batch-orchestrator
plan: 07
subsystem: reporting
tags: [show-audit, ops-01, d-173, rpt-01b, rpt-02b, d-168, d-169, batch-report, canary, oracle, mutants]
status: complete

requires:
  - phase: 09-batch-orchestrator
    plan: 01
    provides: report.BatchOrderEntry, LastPublishedEntry, assemble_batch_report, write_batch_report; evidence.SuccessEvent.audit_order_shown and audit_table_shown
  - phase: 09-batch-orchestrator
    plan: 04
    provides: audit.read_transaction, RunOrderRecord, read_run_orders, LastPublishedRecord, read_last_published, AuditPolicy, ConnectionFailed, ReadFailed
provides:
  - "show_audit.py: main(argv=None, *, environ=None) -> int; flags --config, --order (repeatable), --run"
  - "vicmap_acquire/audit.py: TableAuditView, OrderAuditView, read_order_audit, read_staging_tables"
  - "vicmap_acquire/report.py: CollisionEntry, DropFolderSummary, LeftoverEntry, COLLISION_ACTION, DATABASE_FREE_SPACE_NOT_CHECKED; assemble_batch_report keywords collisions, drop_folder, leftovers; batch.json fields collisions, drop_folder, leftovers, database_free_space, per-order download and review_ack"
affects: [09-09, 09-11]

actuals:
  tokens: 24600
  tasks: 2
  commits: 2

plan_head_before: cbaf401709e82b3de543011bd6e02f5b3f25f416
plan_head_after: 15e231dbb7b6cf1050bb81433b962a60e6b471d2
commits: 2

tech-stack:
  added: []
  patterns:
    - "A read-only CLI builds and validates every event inside the transaction and prints only after it closes, so an unsafe value never leaves half a listing"
    - "A live CLI tracer patches only the connection helper: the real config load, policy, reader and renderer run against a rolled-back superuser transaction switched to the loader role and to read-only"
    - "Report sections the caller does not supply render not_yet_known; per-order download renders not_applicable only when both download fields are absent"

key-files:
  created:
    - show_audit.py
    - tests/test_show_audit.py
    - tests/test_batch_report.py
  modified:
    - vicmap_acquire/audit.py
    - vicmap_acquire/report.py

key-decisions:
  - "show_audit's artifact sha prefix and origin come from the last published delivery (read_last_published), because the run_orders row carries no origin; an order with no published delivery shows not_applicable for both"
  - "read_order_audit with an order filter shows every named order, even one the audit has never recorded (all not_applicable, table_count 0); with --run the last run is that run's row or none"
  - "read_staging_tables returns only ordinary tables (relkind 'r') whose names have the target-table shape, so every returned name passes the report's validator"
  - "The newer-unauthenticated review action is dropped only when every flagged message of that order is in its review_ack, which is exactly when batch_plan.apply_acknowledgements clears the hold"
  - "Collision rows are appended in both modes; the two stale-action filters apply in batch mode only. Exact duplicate collisions collapse to one row; two different collisions for one (table, order) raise ValueError"
  - "A collision for pub_target_owned_by_other_order needs an owner different from the refused order; the other two reasons must carry no owner, matching audit.decide_ownership"
  - "An unconfigured drop folder must carry zero counts, no order IDs and run_failed false, or assembly raises ValueError"

patterns-established:
  - "Visibility logic in the report is checked against an enumerated independent oracle written from the RESEARCH text, with an AST guard that the oracle names neither report nor evidence"

requirements-completed: []

coverage:
  - id: D1
    description: "Tracer: show_audit.main --order LIV001 against seeded real tables in a rolled-back transaction prints one audit_order_shown and one audit_table_shown line equal to the seeds, and commits nothing"
    requirement: OPS-01
    verification:
      - kind: integration
        ref: "tests/test_show_audit.py#ShowAuditLiveTest.test_one_order_is_shown"
        status: pass
    human_judgment: false
  - id: D2
    description: "read_order_audit: unfiltered and run-filtered order lists, newest or run-specific last run, live row counts (None when dropped), newest publication marker; read_staging_tables sizes and filtering"
    requirement: OPS-01
    verification:
      - kind: integration
        ref: "tests/test_show_audit.py#ReadOrderAuditLiveTest"
        status: pass
      - kind: integration
        ref: "tests/test_show_audit.py#StagingTablesLiveTest"
        status: pass
    human_judgment: false
  - id: D3
    description: "show_audit output is closed-vocabulary and redacted; malformed --order/--run exit 2; missing password is config_invalid with no connection; connection/read failures map to their closed reasons"
    requirement: OPS-01
    verification:
      - kind: unit
        ref: "tests/test_show_audit.py#ShowAuditCliTest"
        status: pass
    human_judgment: false
  - id: D4
    description: "batch.json collisions, filtered and extended operator actions, drop_folder, leftovers, download, review_ack and database_free_space, compared with literal JSON"
    requirement: RPT-02b
    verification:
      - kind: unit
        ref: "tests/test_batch_report.py#BatchReportFieldTest"
        status: pass
      - kind: unit
        ref: "tests/test_batch_report.py#BatchReportActionOracleTest"
        status: pass
    human_judgment: false
  - id: D5
    description: "Edges (none delivery, empty collisions, two orders on one table, order sorting, unfiltered dry run) and the canary: no Graph ID, URL, host, path or temp name in the written batch.json; 34 unsafe-scalar cases raise before any write"
    requirement: RPT-01b
    verification:
      - kind: unit
        ref: "tests/test_batch_report.py#BatchReportEdgeTest"
        status: pass
      - kind: unit
        ref: "tests/test_batch_report.py#BatchReportCanaryTest"
        status: pass
    human_judgment: false

metrics:
  started: 2026-11-22T22:30:00Z
  completed: 2026-11-22T23:15:00Z
  duration: 45min
---

# Phase 9 Plan 07: show_audit.py and the Complete batch.json Summary

**`show_audit.py` is a read-only loader CLI. In one repeatable-read, read-only transaction it prints, per order, the last run status and reason, the last published zip's sha256 prefix and origin, and the last publish time. It then prints one line per owned table with the owner, the ownership source, the exact live row count and the newest publication marker, all as closed `SuccessEvent`s. batch.json now also lists target-table collisions as `resolve_target_table_collision` operator actions naming both orders. It drops stale `supply_zip` and acknowledged-review advice in batch mode, and records the drop folder, leftovers with sizes, per-order download age and review acknowledgements, plus `database_free_space: "not_checked"`.**

## Status

Complete. Both tasks are committed. The plan has no checkpoint. The operator's real `show_audit.py` run is still scheduled for Plan 09-11; it was not run against the real config or database here.

## Performance

- Duration: about 45 min
- Tasks: 2 of 2
- Files: 3 created, 2 modified
- Full suite: **1727 tests OK, 0 skipped** (baseline 1686; +19 in test_show_audit, +22 in test_batch_report)

## Accomplishments

- `audit.read_order_audit(cursor, *, order_ids, run_id, publish_schema)`:
  - It issues SELECT only. Identifiers are composed with `sql.Identifier`.
  - A table is counted only after `to_regclass(quote_ident(schema) || '.' || quote_ident(table))` finds it.
  - It returns `OrderAuditView`s sorted by order ID, each with `TableAuditView`s sorted by table.
- `audit.read_staging_tables(cursor, *, staging_schema)` returns sorted `(name, pg_total_relation_size)` pairs. Only ordinary, target-shaped tables are included.
- `show_audit.py` follows the adopt_tables/publish_order skeleton:
  - `--order` must fullmatch `[A-Z0-9]{6}` and `--run` must fullmatch the report-directory pattern. Otherwise argparse exits 2.
  - `VICMAP_DB_PASSWORD` is read from the injected environ. If it is missing, the CLI fails with `config_invalid` before any connection.
  - Every event is built inside the transaction and printed after it closes.
  - Exception tail: `AcquisitionFailure` maps to its failure, and `AuditFailure` to its closed code. Any other `Exception` maps to `internal_failure`. `KeyboardInterrupt` and `SystemExit` propagate.
- `report.assemble_batch_report(..., collisions=None, drop_folder=None, leftovers=None)` adds the following. `_order_row`, `_operator_action_rows`, `assemble_inventory_report` and `write_inventory_report` are unchanged, and `tests/test_report.py` passes untouched.
  - `collisions`, sorted by table then order.
  - The filtered operator actions, with collision rows appended, plus `totals.operator_actions` and `totals.collisions`.
  - The `drop_folder` and `leftovers` sections, with totals.
  - Per-order `download` and `review_ack`.
  - `database_free_space`.

## Task Commits

1. **Task 1 (tracer): show_audit.py and the audit read helpers.** `6df955c` (feat). Tracer gate: the verify command (`tests.test_show_audit tests.test_audit`) was re-run end to end before expansion. It reported 119 tests OK, 0 skipped, with `test_one_order_is_shown ... ok`.
2. **Task 2: the complete batch.json.** `15e231d` (feat).

## Measured Mutants

Each mutant was applied to the file, the named tests were run, and the file was restored. The harness is in the session scratchpad and is not committed.

| Target | Tests run | Mutants | Caught | Notes |
|--------|-----------|---------|--------|-------|
| `audit.read_order_audit`, `read_staging_tables` (A1-A18) | `tests.test_show_audit` | 18 | 18 | The first run caught 16. Two were test gaps. A15 (staging list not sorted) survived because the test tables were created in name order. A16 (`pg_relation_size` instead of `pg_total_relation_size`) survived because no test table had an index. `StagingTablesLiveTest` now creates four tables out of name order and indexes one, and both mutants are caught. |
| `show_audit.py` (S1-S19) | `tests.test_show_audit` | 19 | 19 | Lowercase or prefix-matched `--order`, unchecked or substring `--run`, empty password accepted, audit failures shown as internal, rendering inside the loop (partial output), a fixed 16-character prefix, a hardcoded schema, dropped filters, ignoring the injected environ, a swallowed KeyboardInterrupt, and a password read from `PGPASSWORD`. |
| `report.py` batch additions (R1-R49) | `tests.test_batch_report` | 49 | 47 + 2 equivalent | The first run caught 42. Five were test gaps and were fixed: R19 (collision total counted duplicates), R24 (review_ack left unsorted), R28 (drop-folder IDs left unsorted; now 8 IDs), R44 (non-flagged notes counted as flagged; REV001 now carries an `earlier_order_issue` note) and R45 (a bare string accepted as the ID sequence). The two equivalent mutants are R5 (drop `flagged and`; a review action exists only when flagged notes exist) and R13 (drop the explicit missing-owner check; `_require_order_id(None)` raises the same `ValueError`). |

Total: 86 mutants. 84 are caught and 2 are equivalent.

## Differential Oracle

`BatchReportActionOracleTest` enumerates 200 combinations: mode (batch, dry_run) × EXP001's load status (10) × REV001's acknowledgement (5 sets: none, either one, both, unrelated) × a collision or none. Each combination's operator actions are compared with `_oracle_actions`. That function is written from the Pitfall 8 and RPT-02b text, and an AST check proves it names neither `report` nor `evidence`. The oracle catches R1-R7, R44 and R48.

## Safety

- Every live test runs the v2 script inside a superuser transaction that is always rolled back. The pid-scoped `livetest_showpub_<pid>` and `livetest_showstg_<pid>` schemas are created inside it. Reads run after `SET ROLE vicmap_loader` and `SET transaction_read_only = on`. The tracer also asserts the connection is still `INTRANS` and read-only after the CLI returns.
- Before seeding `LIV001`, the tracer asserts the real `orders`, `run_orders`, `outcomes`, `order_layers` and `artifacts` tables hold no `LIV001` row.
- Afterwards a read-only check as the loader (no DSN printed) found:
  - 0 `LIV001`/`LS*` orders;
  - 0 `run_orders` rows;
  - 0 `livetest*` ownership or publication rows;
  - 0 `livetest_show*` schemas.
- `show_audit.py --help` was the only real invocation. It exited 0, read no config and opened no connection.
- No vicmap.* table was written. No superuser provisioning was run.

## Files Created/Modified

- `show_audit.py` (new): the read-only inspection CLI
- `vicmap_acquire/audit.py`: `TableAuditView`, `OrderAuditView`, `read_order_audit`, `read_staging_tables`
- `vicmap_acquire/report.py`: the input types, constants, section renderers and filter; the extended `assemble_batch_report`
- `tests/test_show_audit.py` (new): `ShowAuditLiveTest`, `ReadOrderAuditLiveTest`, `StagingTablesLiveTest`, `ShowAuditCliTest`
- `tests/test_batch_report.py` (new): `BatchReportFieldTest`, `BatchReportEdgeTest`, `BatchReportActionOracleTest`, `BatchReportCanaryTest`

## Deviations from Plan

### Auto-fixed Issues

**1. [Rule 2 - Missing critical test] An independent oracle for the operator-action filter**
- **Found during:** Task 2
- **Issue:** The filter decides what the operator is told to do. Hand-written cases alone share the code's blind spot.
- **Fix:** Added `BatchReportActionOracleTest` with 200 enumerated combinations and an AST independence guard.
- **Commit:** `15e231d`

**2. [Rule 2 - Missing critical test] A separate staging-table live class**
- **Found during:** Task 1 mutants (A15, A16)
- **Fix:** Added `StagingTablesLiveTest`. It covers out-of-order creation, an indexed table, a view, a sequence, a partitioned parent and an uppercase name.
- **Commit:** `6df955c`

**3. [Rule 1 - Test gaps found by mutants]** The five Task 2 gaps listed in the mutant table were fixed before the commit.

### Interpretations recorded

- AuditFailure codes are mapped through a lookup with an `internal_failure` fallback. The plan's literal `ReasonCode(error.code)` would raise on an unknown code. Every current AuditFailure code is a ReasonCode, so the output is the same.
- Per-order `download` is `not_applicable` only when both `link_age_seconds` and `download_result` are `None`. If only one is known, the other renders `not_applicable` inside the object. `batch.py` sets the two fields independently, so requiring both would have broken the existing batch tests.
- The drop-folder keys are `accepted_count`, `refused_count` and `ignored_count`, matching `DropFolderSummary`.
- The leftovers section is `{run_directories, staging_tables, totals}`. Directory rows are sorted by (order_id, run_ts, kind), and staging tables by name.

## Known Stubs

None. Plan 09-09 passes the real collisions, drop-folder summary and leftovers into the new keywords. Until then `batch.py` leaves them `None`, and batch.json renders `not_yet_known` as specified.

## Threat Flags

None. The new read path (show_audit.py) and the report fields are covered by T-09-30 to T-09-33 and mitigated as specified.

## Next Phase Readiness

- Plan 09-09 can pass `collisions`, `drop_folder` and `leftovers` (from `batch_local.leftover_run_directories` and `audit.read_staging_tables`) into `assemble_batch_report`.
- Plan 09-11's operator step can run `show_audit.py` against the real database after the full run.
- OPS-01, RPT-01b and RPT-02b are not marked complete; they are marked at phase completion.

## Self-Check: PASSED

- FOUND: show_audit.py, vicmap_acquire/audit.py, vicmap_acquire/report.py, tests/test_show_audit.py, tests/test_batch_report.py
- FOUND commits: 6df955c, 15e231d (ancestors of HEAD on main)
- Measured: 2 commits from plan_head_before cbaf401 to plan_head_after 15e231d
- Task 1 verify: 119 tests OK, 0 skipped. Task 2 verify: 142 tests OK, 0 skipped. Full suite: 1727 OK, 0 skipped.
- Acceptance greps: `def read_order_audit(` 1; `resolve_target_table_collision` in report.py 3; driver words in report.py 0; report.py imports only `evidence` and `inventory` from the package
- `show_audit.py --help`: exit 0, lists `--order` and `--run`
