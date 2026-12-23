---
phase: 14-database-server-readiness
plan: 06
subsystem: reporting
tags: [batch-report, schema-version, database-disk-gate, notify-hints, classifier-oracle, tracer, tdd]
status: complete

requires:
  - phase: 14-database-server-readiness
    provides: "14-01 DatabaseSpaceResult, DatabaseDiskConfig, OrderOutcome.database_space; 14-04 budget and system_stats modes"
provides:
  - "batch.json schema_version 2 (BATCH_REPORT_SCHEMA_VERSION); inventory.json stays version 1"
  - "database_free_space object {mode, kind[, multiple, min_free_bytes | max_database_bytes]}"
  - "per-order database_space: not_checked, not_reached, or {outcome, kind, unpacked_bytes, required_bytes, measured_bytes}"
  - "report.DatabaseFreeSpace, report.DatabaseSpaceRow, DATABASE_SPACE_NOT_REACHED, BatchOrderEntry.database_space"
  - "batch.BatchRuntime.database_free_space, _database_free_space, _database_space_row"
  - "notify HINTS for database_free_space_unmeasurable and database_insufficient_space"
affects: [14-07 module options, 14-VERIFY]

actuals:
  tokens: 8000
  tasks: 2
  commits: 4
plan_head_before: 7d492f256ab55c91394c923999d6ff275b810df7
plan_head_after: 581462af2f9e9524a3d2425bded829a465b5347b
commits: 4

tech-stack:
  added: []
  patterns:
    - "The report kind is derived from the mode through one table (_KIND_BY_MODE); a row whose kind disagrees with the configured mode aborts assembly, so budget can never be reported as free"
    - "Report-side value types (DatabaseFreeSpace, DatabaseSpaceRow) carry counts and closed strings only; batch.py converts config and gate results into them, so no path or mount point can reach batch.json"

key-files:
  created: []
  modified:
    - vicmap_acquire/report.py
    - vicmap_acquire/batch.py
    - vicmap_acquire/notify.py
    - tests/test_batch_report.py
    - tests/test_batch_inputs.py
    - tests/test_database_disk.py
    - tests/test_scheduled_classify_differential.py
    - tests/test_notify.py

key-decisions:
  - "database_free_space is always an object; mode off renders {mode: off, kind: not_checked}, and no scalar is kept beside it (D-263, D-169 superseded)"
  - "Only batch.json bumps to schema_version 2, through its own constant; inventory.json shares REPORT_SCHEMA_VERSION and keeps 1"
  - "An order with no gate result renders not_checked when the mode is off and not_reached when a check is configured (every dry-run row included)"
  - "The scheduled classifier needed no change: any ReasonCode on a skipped_disk_space record is already hard, so the oracle states only gained the two new reasons (D-196)"

requirements-completed: [DISK-01, DISK-02, DISK-03]

coverage:
  - id: D1
    description: "A real production run with a local check writes batch.json version 2 whose database_free_space names the mode and kind and whose order rows carry each gate outcome in byte counts, with no path anywhere"
    requirement: DISK-01
    verification:
      - kind: integration
        ref: "tests/test_database_disk.py#ProductionGateTracerTest.test_a_short_database_disk_skips_one_order_and_the_next_publishes"
        status: pass
      - kind: integration
        ref: "tests/test_database_disk.py#ProductionGateTracerTest.test_a_dry_run_reports_every_order_as_not_reached"
        status: pass
    human_judgment: false
  - id: D2
    description: "A budget result is reported as kind budget with max_database_bytes, never as free; every mode round-trips from the loader to its report kind and an unknown mode aborts assembly"
    requirement: DISK-02
    verification:
      - kind: integration
        ref: "tests/test_database_disk.py#ProductionBudgetTest.test_a_database_over_its_budget_skips_one_order_and_the_next_publishes"
        status: pass
      - kind: unit
        ref: "tests/test_database_disk.py#ModeKindInvariantTest"
        status: pass
      - kind: unit
        ref: "tests/test_batch_report.py#BatchDatabaseSpaceTest"
        status: pass
    human_judgment: false
  - id: D3
    description: "An unmeasurable or insufficient database disk is a hard failure in the scheduled classifier (differential oracle), and the failure email words a broken check differently from a full disk"
    requirement: DISK-03
    verification:
      - kind: unit
        ref: "tests/test_scheduled_classify_differential.py (BATCH_STATES skipped_disk_space:database_*)"
        status: pass
      - kind: unit
        ref: "tests/test_notify.py#HintTableTest.test_the_database_disk_hints_tell_a_broken_check_from_a_full_disk"
        status: pass
    human_judgment: false

duration: 25 min
completed: 2026-12-23
---

# Phase 14 Plan 06: Database disk gate in the report and email Summary

**batch.json now reports the database disk check as a mode and kind object (schema version 2) with per-order gate rows in byte counts, and the failure email words a broken check differently from a full disk.**

## Performance

- **Duration:** 25 min (about 2026-12-23T03:58Z to 04:24Z)
- **Tasks:** 2 (tracer, then TDD auto)
- **Commits:** 4 (two RED, two GREEN)
- **Files modified:** 8 (3 source, 5 test)

## Accomplishments

- Tracer: a real production run (`run_baseline.main` over `production_runtime`) writes `reports/<run_id>/batch.json` with `schema_version` 2, `database_free_space == {mode: local, kind: free, multiple: 6, min_free_bytes: 1}`, an `insufficient` row for the skipped order carrying the same `required_bytes` as the outcome, a `passed` row for the next order, and the temp root nowhere in the file text. Budget mode reports `kind: budget` with `max_database_bytes`. A dry run with a local check renders `not_reached` on every row.
- `report.py`: `BATCH_REPORT_SCHEMA_VERSION = 2` (used only by `assemble_batch_report`), `DatabaseFreeSpace`, `DatabaseSpaceRow`, `_KIND_BY_MODE`, `_database_free_space_row`, `_database_space_cell`, `BatchOrderEntry.database_space`. Every scalar goes through `evidence._require_closed` or `_require_count`; a missing count for the mode, an unknown mode or outcome, a negative count, or a kind that disagrees with the mode raises `ValueError` and aborts assembly.
- `batch.py`: `BatchRuntime.database_free_space`, `_database_free_space(config)` (copies mode and numbers only, never `paths` or `mount_point`), `_database_space_row(result)`, wired into `_batch_entries`, `production_runtime` and `_write_reports` (batch, dry-run and stopped reports).
- `notify.py`: two `HINTS` entries. Unmeasurable: "...so the check itself is broken; review its settings." Insufficient: "...does not have enough free space for an order; ...".
- Classifier oracle: `skipped_disk_space:database_insufficient_space` and `skipped_disk_space:database_free_space_unmeasurable` added to `BATCH_STATES`; the oracle and `scheduled.classify` agree on both with no change to either.
- `ModeKindInvariantTest`: every mode (off, local, system_stats, budget) is written into a copy of the shipped `vicmap.toml`, loaded, converted and assembled, and renders `not_checked`, `free`, `free`, `budget`; an unknown mode raises.

## Task Commits

1. **Task 1 RED** `a493eaf` test(14-06): add failing tests for the batch.json database fields
2. **Task 1 GREEN** `3666b37` feat(14-06): report the database disk gate in batch.json
3. **Task 2 RED** `90d152f` test(14-06): add failing tests for the database disk email hints
4. **Task 2 GREEN** `581462a` feat(14-06): give each database disk skip its own email hint

## TDD Notes

- RED (Task 1): 13 errors and 4 failures. The errors are `AttributeError` on `report.DatabaseFreeSpace` and `report.DatabaseSpaceRow`, which do not exist yet (the planned symbols); the failures are assertions on the planned shape (`{mode: off, kind: not_checked}` against the bare scalar, `schema_version` 2 against 1, the `database_space` row in the real batch.json). Semantic assessment: each target test executed and failed on the planned assertion or the missing planned symbol, not on a fixture, import or syntax fault.
- RED (Task 2): `test_the_database_disk_hints_tell_a_broken_check_from_a_full_disk` and `test_the_key_set_is_the_frozen_snapshot` failed on the planned assertions. The two classifier-oracle states and `ModeKindInvariantTest` passed at RED, by design: the classifier was already generic (any `ReasonCode` on a `skipped_disk_space` row is hard) and the mode-to-kind mapping landed in Task 1. They are characterization pins that now guard those behaviors, not RED evidence; no production change was needed for them.
- The `gsd_run check tdd-red-evidence` classifier was not run: neither task's plan carried `type: tdd` at plan level (Task 1 is a tracer, Task 2 is `tdd="true"` inside an `execute` plan).

## Deviations from Plan

None - plan executed exactly as written.

Notes (not deviations): `vicmap.toml` line 190 still says the report says `database_free_space "not_checked"` when the mode is off. That is still true of the kind inside the object, so it was left alone (the file is outside this plan's `files_modified`).

## Verification

- Task 1 verify commands: both exit 0 (197 and 167 tests).
- Task 2 verify command and the plan-level `<verification>` list: 667 tests, OK, oracle disagreement 0.
- Full suite `python -m unittest discover -s tests -t .`: 2976 tests, OK (skipped=4).
- Acceptance greps: `BATCH_REPORT_SCHEMA_VERSION` count 2; the old `"database_free_space": DATABASE_FREE_SPACE_NOT_CHECKED` line gone; `^REPORT_SCHEMA_VERSION = 1$` count 1; `database_free_space=runtime.database_free_space` count 1; `skipped_disk_space:database_` count 2; the two codes in `notify.py` count 2; `ModeKindInvariantTest` count 1.

## Known Stubs

None.

## Threat Flags

None. The new surface is the two database fields of batch.json and two fixed hint strings; both are covered by T-14-23 to T-14-25 (counts and closed codes only, tested absent of the temp root; hints pinned by `HintTableTest`; both skip reasons proven hard by the oracle).

## Issues Encountered

None.

## Next Phase Readiness

Ready for 14-07 (module options). Plans 14-03 (operator checkpoint) and 14-05 are not complete and are untouched by this plan.

## Self-Check: PASSED

- Modified files exist: report.py, batch.py, notify.py and the five test files.
- Commits `a493eaf`, `3666b37`, `90d152f`, `581462a` are ancestors of HEAD.
