---
phase: 09-batch-orchestrator
plan: 09
subsystem: batch-orchestrator
tags: [drop-folder, accept-review, dry-run, rpt-01b, rpt-02b, d-154, d-156, d-157, d-163, d-164, d-168, d-169, d-177, d-178, in-03, in-06, sigterm, tracer, mutants, oracle]
status: complete

requires:
  - phase: 09-batch-orchestrator
    plan: 02
    provides: batch_plan.apply_acknowledgements, exit_code(drop_folder_failed=)
  - phase: 09-batch-orchestrator
    plan: 05
    provides: operator_zip.plan_drop_folder, DropFolderPlan, PlannedDropZip
  - phase: 09-batch-orchestrator
    plan: 07
    provides: report.CollisionEntry, DropFolderSummary, LeftoverEntry, LastPublishedEntry, assemble_batch_report(collisions=, drop_folder=, leftovers=); audit.read_staging_tables
  - phase: 09-batch-orchestrator
    plan: 08
    provides: batch.production_runtime, BatchDatabase, ProductionDatabase, AuditLedger
provides:
  - "vicmap_acquire/batch.py: BatchOptions.acknowledgements; DropFolderStep(summary, supplied_order_ids, run_failed); DropFolderPreview(summary, local_zips); BatchRuntime defaulted fields drop_folder, plan_drop_folder, last_published, owned_tables, leftovers; BatchDatabase/ProductionDatabase last_published(order_id), owned_tables(order_id), staging_tables(); run_batch installs a SIGTERM handler for its duration"
  - "run_baseline.py: --accept-review ORDER:FP (repeatable; fullmatch [A-Z0-9]{6}:[0-9a-f]{8,64}; refused with --inventory-only)"
affects: [09-10, 09-11]

actuals:
  tokens: 24600
  tasks: 3
  commits: 3

plan_head_before: 6b201d4795e75abb5ae6f97b9b40de6b32d2c1e7
plan_head_after: 16e90e02ade0da23805f5d1671704c3db820cffd
commits: 3

tech-stack:
  added: []
  patterns:
    - "A drop-folder renderer that records accepted, refused, ignored and kept files as each result becomes final, so the batch knows which orders were supplied even if a later file fails"
    - "Report data read all-or-nothing after the loop: every value is validated where it is read, so a malformed audit record is a failed read (db_audit_read_failed, exit 1), never a report that cannot be assembled"
    - "A SIGTERM test that installs its own guard handler first, so a missing batch handler fails the test instead of killing the test process"

key-files:
  created:
    - tests/test_batch_inputs.py
  modified:
    - vicmap_acquire/batch.py
    - run_baseline.py
    - tests/test_batch.py
    - tests/test_run_baseline.py

key-decisions:
  - "The [operator_zips] table is read when the run reaches its drop-folder step, not when the runtime is built, as the plan specifies. A drop_dir overlapping runs/, reports/ or artifacts/ is RunFailure(config_invalid) before any order or drop-folder file is touched, and the run's finish is recorded as run_failed"
  - "A ZipIngested whose drop_file_removed is anything but True counts as a kept file. This is stricter than ingest_zip's `is False`. The two differ only for None, which the drop-folder intake never produces, and the oracle test records the divergence"
  - "The same run-failure rule applies to the dry-run plan: an internal_failure or artifact_write_failed refusal, or a drop folder the planner refuses (not writable, unreadable), makes --dry-run exit 1"
  - "Collisions stay not_yet_known in a dry run, because no ownership check runs there. A real run always reports its collision list, which may be empty"
  - "target_tables for an order that did not reach discovery are the tables it owns. Owning none renders not_yet_known, because that says nothing about the order's tables"
  - "A last-published record with no publication time (no marker for an owned table) or no message fingerprint renders not_yet_known. Nothing is guessed"
  - "Any failure of the three report reads, including a value that fails validation, renders one db_audit_read_failed line. All three fields stay not_yet_known and the run exits 1 (completed_with_failures)"

requirements-completed: []

coverage:
  - id: D1
    description: "Offline tracer: an expired order's dropped zip is ingested by the batch's one scan (graph factory called once), lands in artifacts/ with an operator_zip sidecar, leaves the drop folder, is planned use_supplied_zip and published; stdout carries operator_zip_ingested, zip_drop_folder_processed and batch_order_recorded in that order; batch.json drop_folder says configured true, accepted 1"
    requirement: BATCH-01
    verification:
      - kind: integration
        ref: "tests/test_batch_inputs.py#DropFolderBatchTracerTest.test_expired_order_from_the_drop_folder_is_published"
        status: pass
    human_judgment: false
  - id: D2
    description: "IN-06: a kept drop file prints zip_drop_file_not_removed with the D-178 hint, lists the order under not_removed_order_ids with run_failed true, still publishes the order and exits 1; artifact_write_failed and internal_failure refusals and an unwritable drop folder exit 1 too; an ordinary refusal never changes the exit code"
    requirement: BATCH-07
    verification:
      - kind: integration
        ref: "tests/test_batch_inputs.py#DropFolderBatchTracerTest"
        status: pass
      - kind: unit
        ref: "tests/test_batch_inputs.py#DropFolderRuleOracleTest"
        status: pass
    human_judgment: false
  - id: D3
    description: "IN-03: a drop_dir inside runs/, reports/ or artifacts/ is config_invalid before any order or drop-file action, in real and dry runs; no [operator_zips] table means configured false and no exit change; a downloadable order's dropped zip is refused, left in place and downloaded by the batch (D-175)"
    requirement: BATCH-01
    verification:
      - kind: integration
        ref: "tests/test_batch_inputs.py#DropFolderBatchTracerTest"
        status: pass
    human_judgment: false
  - id: D4
    description: "--accept-review clears an IN-01 hold only through apply_acknowledgements: held in run 1, published in run 2 with review_ack on the run_orders row and in batch.json, the review action dropped, the trusted message still selected and its link the only one fetched; an unmatched, prefix, other-order or trusted-message fingerprint exits 1 before the drop folder, any order or any report"
    requirement: OPS-02
    verification:
      - kind: integration
        ref: "tests/test_batch_inputs.py#AcceptReviewTest"
        status: pass
      - kind: unit
        ref: "tests/test_run_baseline.py#AcceptReviewFlagTest"
        status: pass
    human_judgment: false
  - id: D5
    description: "Production --dry-run: preflight(dry_run=True) only, no ledger, stage, publish, reader or ownership call, one graph call, no download; the drop folder is planned read-only (use_supplied_zip, a refusal line, an ignored line); an already-published zip is skip_already_published; the drop folder, artifacts/ and runs/ match before and after by listing, size, mtime and hash"
    requirement: BATCH-01
    verification:
      - kind: integration
        ref: "tests/test_batch_inputs.py#ProductionDryRunTest"
        status: pass
    human_judgment: false
  - id: D6
    description: "batch.json carries audit-sourced data: last_published_delivery (or none), owned target_tables for orders not loaded, one collision row and one resolve_target_table_collision action naming both orders, leftovers with an earlier failed run directory and a staging table with byte counts, link age and result, database_free_space not_checked; a failed or malformed read is db_audit_read_failed, not_yet_known and exit 1"
    requirement: RPT-01b
    verification:
      - kind: integration
        ref: "tests/test_batch_inputs.py#BatchReportDataTest"
        status: pass
      - kind: unit
        ref: "tests/test_batch_inputs.py#LastPublishedEntryTest"
        status: pass
      - kind: unit
        ref: "tests/test_batch_inputs.py#ProductionReportReadsTest"
        status: pass
    human_judgment: false
  - id: D7
    description: "SIGTERM during an order raises SystemExit(143) through run_batch's handler, finish_run records interrupted, the zip and the full run directory stay, the lock frees, and the previous handler is restored (also after normal, dry and failed runs, and off the main thread nothing is installed)"
    requirement: BATCH-07
    verification:
      - kind: integration
        ref: "tests/test_batch_inputs.py#SignalTest"
        status: pass
    human_judgment: false

metrics:
  started: 2026-11-22T23:47:28Z
  completed: 2026-11-23T00:55:00Z
  duration: 68min
---

# Phase 9 Plan 09: Operator Inputs and Report Data Summary

**The real batch now takes three operator inputs:**
- **the drop folder.** Expired orders' zips are ingested by the run's one scan, then published. drop_dir is loaded only through `load_operator_zip_config` (IN-03). A kept drop file is a run failure (IN-06).
- **`--accept-review ORDER:FP`.** It clears exactly one flagged message's hold, and the acknowledgement is recorded in run_orders and batch.json.
- **a production `--dry-run`.** It plans the drop folder read-only and changes nothing.

**batch.json now fills its audit-sourced fields from real records:**
- last published delivery;
- owned tables;
- collisions;
- leftovers with sizes.

**A plain `kill` records the run as interrupted.**

## Status

Complete. All three tasks are committed, and the plan has no checkpoint. Everything was proven offline:
- `FakeDatabase` stood in for every database call.
- The Inbox was a fake graph and the download session a fake session.
- The file lock, the downloader, the drop folder's verified move, discovery and cleanup ran for real in temp folders.

No CLI was run against the real config, mailbox or database. The live dry run and the real run belong to Plan 09-11, at the operator's checkpoints.

## Performance

- Duration: about 68 min
- Tasks: 3 of 3
- Files: 1 created, 4 modified
- Full suite: **1816 tests OK, 0 skipped**. The baseline was 1778.
  - tests/test_batch_inputs.py is new, with 35 tests.
  - tests/test_run_baseline.py gained 3 (`AcceptReviewFlagTest`).

## Accomplishments

- **Drop folder (D-154, D-164, D-175, IN-03, IN-06).**
  - The real run calls `runtime.drop_folder(acknowledged_scan)` once. The call comes after the scan and the acknowledgement pre-pass, and before local state is read or any order runs.
  - In production it loads `load_operator_zip_config(config_path, artifacts_dir=, run_root=, report_root=)`:
    - `zip_drop_dir_not_configured` gives `configured: false`;
    - any other failure is `RunFailure(config_invalid)`.
  - It builds `ZipIntakePolicy` exactly as ingest_zip.py does, and calls `operator_zip.process_drop_folder(drop_dir, inventory_source=lambda: scan, ...)`.
  - `_DropFolderRenderer` repeats ingest_zip's rule:
    - it renders each result as it becomes final;
    - an `artifact_write_failed` or `internal_failure` refusal is a run failure;
    - an ingested file still in the drop folder prints `zip_drop_file_not_removed`, is recorded in `not_removed_order_ids`, and fails the run.
  - An `OperatorZipRunFailure` (for example, a drop folder that is not writable) prints its line and fails the run. The orders still run.
  - Accepted orders become `supplied_order_ids`. `_gather` marks the order's `LocalZip` `supplied_this_run=True`, and only when its sidecar says `operator_zip`. The order is then planned `use_supplied_zip`.
  - `batch_plan.exit_code(..., drop_folder_failed=drop.run_failed)` sets the exit code.
- **`--accept-review` (D-156).**
  - run_baseline adds a repeatable `type=` parser. It fullmatches `[A-Z0-9]{6}:[0-9a-f]{8,64}`, raises `ArgumentTypeError` without echoing the value, and is refused with `--inventory-only`.
  - `run_batch` applies `batch_plan.apply_acknowledgements` right after the scan, in both modes.
    - Decisions, the drop folder and the drop-folder planner use the acknowledged scan.
    - inventory.json and batch.json use the original scan, so the note stays visible.
    - Each outcome, run_orders row and batch entry carries `review_ack`.
- **Production dry run (D-157, D-177).**
  - The production `plan_drop_folder` calls `operator_zip.plan_drop_folder` and renders ignored and refused entries.
  - It turns each acceptable zip into a hypothetical `LocalZip(OK, ..., source="operator_zip", supplied_this_run=True)`. `_gather` uses it in place of the disk read, and still checks `published`.
- **Report data (RPT-01b, RPT-02b, D-163, D-168, D-169).**
  - `ProductionDatabase` gains `last_published`, `owned_tables` and `staging_tables`. Each is one `audit.read_transaction` around its reader.
  - `production_runtime` maps a last-published record to a `LastPublishedEntry`, `none` or `not_yet_known`.
  - It builds leftovers from `batch_local.leftover_run_directories(run_root)` plus the staging tables.
  - `_read_report_data` reads and validates everything after the loop. `_collisions` builds the RPT-02b entries from this run's ownership refusals.
- **SIGTERM (D-25).** `run_batch` wraps the run in `_sigterm_as_exit()`:
  - the handler raises `SystemExit(143)`;
  - the previous handler is restored in a `finally`;
  - off the main thread nothing is installed.

## Task Commits

1. **Task 1 (tracer): the drop folder inside the batch.** `94be9df` (feat).
   - It carries all batch.py changes, the `FakeDatabase` read methods in tests/test_batch.py, and the Task 1 tests (`DropFolderBatchTracerTest`, `DropFolderRuleOracleTest`).
   - RED evidence: before committing, the whole new test module was run against the HEAD versions of batch.py and run_baseline.py. Result: 19 failures and 27 errors in 30 tests. The SIGTERM test's guard handler kept the process alive.
   - Tracer gate: `tests.test_batch_inputs tests.test_batch tests.test_operator_zip_cli` was re-run end to end. It reported 138 OK, including `test_expired_order_from_the_drop_folder_is_published ... ok`.
2. **Task 2: `--accept-review` and the production dry run.** `6ced6ba` (feat). It contains run_baseline.py, `AcceptReviewFlagTest`, `AcceptReviewTest` and `ProductionDryRunTest`. The verify command reported 148 OK, with 8 AcceptReview/DryRun test lines.
3. **Task 3: report data and SIGTERM.** `16e90e0` (test). It contains `BatchReportDataTest`, `LastPublishedEntryTest`, `ProductionReportReadsTest` and `SignalTest`. The verify command reported 126 OK, with 9 report/signal test lines.

## Measured Mutants

Each mutant was applied to the file, then `tests.test_batch_inputs tests.test_run_baseline tests.test_batch` was run, and the file was restored. A `cmp` against a saved copy confirmed the restore after each batch. The harness is in the session scratchpad and is not committed.

| ID | Mutant | Result |
|----|--------|--------|
| M01 | Real run never processes the drop folder | killed (7 failures, 3 errors) |
| M02 | Supplied orders not marked supplied_this_run | killed (1) |
| M03 | A kept drop file is ignored (IN-06) | killed (1; also by the oracle alone) |
| M04 | artifact_write_failed/internal_failure refusals not a run failure | killed (2; also by the oracle alone) |
| M05 | Any drop config error treated as not configured (IN-03 bypass) | killed (4) |
| M06 | A missing [operator_zips] table stops the run | killed (21 failures, 11 errors) |
| M07 | Drop-folder failure never reaches the exit code | killed (4) |
| M08 | OperatorZipRunFailure not marked a run failure | killed (1) |
| M09 | The drop folder makes its own second scan | killed (1) |
| M10 | Acknowledgements never applied | killed (3 failures, 9 errors) |
| M11 | review_ack not attached to the outcome | killed |
| M12 | Reports written from the acknowledged scan | killed (1) |
| M13 | Real-run decisions use the original scan | killed (1) |
| M14 | Dry run never plans the drop folder | killed (2 failures, 1 error) |
| M15 | Dry-run previews ignored by `_gather` | killed (1) |
| M16 | Preview zip not marked supplied_this_run | killed |
| M17 | Dry run preflights as a real run (privilege probe) | killed (3) |
| M18 | Real-run report read failure does not force exit 1 | killed (5) |
| M19 | A failed read keeps the fields read before it | killed (3 failures, 1 error) |
| M20 | Owned tables override this run's manifest tables | killed (6) |
| M21 | Owning no table rendered as an empty list | killed (1) |
| M22 | Collisions never passed to the report | killed (1 failure, 1 error) |
| M23 | Collision owner dropped | killed (1) |
| M24 | Leftovers omit staging tables | killed (4) |
| M25 | Leftovers omit run directories | killed |
| M26 | A record with no publication time is rendered anyway | killed (2) |
| M27 | No SIGTERM handler installed | killed (1) |
| M28 | Previous SIGTERM handler not restored | killed (4) |
| M29 | SIGTERM handler raises an ordinary exception | killed (1) |
| M30 | `--accept-review` accepts uppercase hex | killed |
| M31 | `--accept-review` allowed with `--inventory-only` | killed (1) |
| M32 | `--accept-review` values never reach BatchOptions | killed (4 failures, 9 errors) |
| M33 | Supplied-zip source check removed | survived the first run, so it was a test gap. Fixed by adding `test_only_an_operator_zip_sidecar_is_marked_supplied_this_run`. Re-run: killed (1) |
| M34 | An ingested order is not recorded as supplied | killed (1) |
| M35 | Kept-file order IDs not recorded | killed (1) |
| M36 | Drop-folder summary event not rendered | killed (1 error) |
| M37 | Dry-run report read failure does not exit 1 | survived the first run, so it was a test gap. Fixed by adding `test_a_dry_run_report_read_failure_exits_1`. Re-run: killed (1) |
| M38 | Dry-run drop-folder run failure does not exit 1 | killed (1) |
| M39 | Dry-run plan ignores the run-failure refusals | survived the first run, so it was a test gap. Fixed by adding `test_an_internal_failure_while_planning_a_dropped_zip_exits_1`. Re-run: killed (1) |
| M40 | Drop folder runs before the acknowledgement pre-pass | killed (12 errors) |
| M41 | Dry run skips the report reads | killed (1 failure, 1 error) |
| M42 | Drop config loaded with a wrong report_root (IN-03) | killed (2) |
| M43 | Malformed owned table accepted | killed (1) |
| M44 | Malformed last-published record accepted | killed |
| M45 | Ignored entries' events not rendered in the dry run | killed |
| M46 | Owned tables read for every order | killed |

Total: 46 mutants, all killed. M33, M37 and M39 were killed only after their test gaps were fixed. None are equivalent.

## Differential Oracle

The plan carries no explicit oracle requirement. It does add one judgement, though: which drop-folder results fail the run (IN-06). ingest_zip.py already has an independent implementation of that rule, `_DropFolderRenderer`, and it is used as the oracle.

`DropFolderRuleOracleTest.test_the_batch_rule_matches_the_cli_rule_for_every_result` feeds both renderers every closed `ReasonCode` as a refusal, a refusal with no order, an ingested file that was removed, an ingested file that was kept, and both ignored reasons. For each case it compares the run-failure verdict and the exact stdout and stderr lines. Run alone, the oracle kills M03 and M04. M34 and M35 are batch-only bookkeeping that the CLI renderer does not have, so the integration tests catch them.

The one intended divergence is recorded in its own test: `drop_file_removed=None` fails closed in the batch. The intake never produces that value.

## Safety

- No CLI invocation was made against the real environment: `run_baseline.py`, `read_mailbox.py`, `stage_order.py`, `publish_order.py`, `ingest_zip.py` or `show_audit.py`. `run_baseline.py --help` was the only real invocation, and it contacts nothing.
- No new test opens a database connection:
  - `FakeDatabase` replaces the facade;
  - `ProductionReportReadsTest` patches `audit.read_transaction` and each reader.
- The suite's existing live tiers ran as in the baseline, inside rolled-back transactions.
- Secrets in the tests are canary strings. Every CLI run in test_batch_inputs asserts that neither password, nor any URL, graph ID, temp-root path or drop-folder path, appears on stdout or stderr. Every batch.json read checks the same.
- The SIGTERM test sends the signal only to its own process, behind a guard handler.
- The O365 credential the live run will use is read-only but tenant-wide. Nothing here touches it.

## Files Created/Modified

- `vicmap_acquire/batch.py`:
  - shapes and steps: `BatchOptions.acknowledgements`, `DropFolderStep`, `DropFolderPreview`, the new `BatchRuntime` fields, `_ReportData`, `_read_report_data`, `_collisions`;
  - signal handling: `_sigterm_as_exit`, `_raise_terminated`;
  - the run: `_run_batch`, `_acknowledge`, `_run_dry`, the reworked `_run_recorded` and `_finish_dry_run`;
  - drop folder and report helpers: `_DropFolderRenderer`, `_preview_drop_folder`, `_last_published_entry`;
  - database: the three `BatchDatabase`/`ProductionDatabase` reads, and the `production_runtime` wiring (zip policy, `load_drop_dir`, `drop_folder`, `plan_drop_folder`, `leftovers`).
- `run_baseline.py`: `--accept-review`, `_accept_review`, `BatchOptions(acknowledgements=)`.
- `tests/test_batch_inputs.py` (new): `DropFolderBatchTracerTest`, `DropFolderRuleOracleTest`, `AcceptReviewTest`, `ProductionDryRunTest`, `BatchReportDataTest`, `LastPublishedEntryTest`, `ProductionReportReadsTest`, `SignalTest`.
- `tests/test_run_baseline.py`: `AcceptReviewFlagTest`.
- `tests/test_batch.py`:
  - `FakeDatabase` gains `last_published`, `owned_tables` and `staging_tables` (empty ledger);
  - the 09-08 dry-run test now expects those three read-only calls after the preflight.

## Deviations from Plan

### Auto-fixed Issues

**1. [Rule 3 - Blocking] The 09-08 FakeDatabase lacked the new facade reads**
- **Found during:** Task 1
- **Issue:** `production_runtime` now reads the report data through the facade. tests/test_batch.py's `FakeDatabase` had no such methods, so every 09-08 production test would have failed with `db_audit_read_failed`.
- **Fix:** Added the three methods, returning an empty ledger. `ProductionPreflightTest`'s exact dry-run call list now includes the three D-177 reads. They are reads only; no ledger call or probe was added.
- **Files modified:** tests/test_batch.py (outside the plan's files_modified)
- **Commit:** `94be9df`

**2. [Rule 1 - Test gaps found by mutants] M33, M37, M39**
- **Fix:** Added three tests. All three mutants are now killed.
- **Commit:** `94be9df` (M33), `6ced6ba` (M37, M39)

**3. [Rule 2 - Missing critical test] The IN-06 rule had no independent check**
- **Fix:** Added `DropFolderRuleOracleTest` against ingest_zip's renderer.
- **Commit:** `94be9df`

### Interpretations recorded

- **Commit split.** The three tasks change the same run loop in batch.py, and their code was written together. batch.py therefore lands whole in the Task 1 commit. Each task's tests (and run_baseline.py for Task 2) land in their own commit. The test module was committed as cumulative slices, and each slice's verify command passed at its commit.
- **"Excluding the run directories this run just cleaned".** A cleaned run directory holds only its proof files, and `leftover_run_directories` already skips such directories. No separate exclusion list is kept. This run's failed run directories are listed, as D-25/D-168 intend.
- **Dry-run report reads.** The dry run reads last-published records, owned tables and staging tables. These are reads that D-177 allows. It still makes no ledger, step, reader or privilege-probe call.
- **The `[operator_zips]` table** is loaded at the drop-folder step, after `begin_run`, as the plan specifies. A config failure is recorded as `run_failed`. It is not raised when the runtime is built.

## Known Stubs

None. Every batch.json field that 09-07 left as `not_yet_known` is now filled from records in a real run. The exceptions are deliberate:
- a failed read leaves the audit fields `not_yet_known`;
- collisions stay `not_yet_known` in a dry run;
- an order that owns nothing has `target_tables` `not_yet_known`.

## Threat Flags

None. The new surface is the drop folder in the batch, `--accept-review`, the dry-run planner and the report reads. All of it is in the plan's threat model (T-09-41 to T-09-46), and each item is mitigated as specified:
- IN-03 through `load_operator_zip_config`, tested with drop_dir inside runs/, reports/ and artifacts/;
- the IN-06 rule, with an oracle;
- the strict `--accept-review` shape and the exact-match pre-pass;
- the read-only planner, with a before/after tree comparison;
- only validated scalars reach batch.json.

## Next Phase Readiness

- Plan 09-10 can build its fault and crash-window matrix on these test_batch_inputs helpers: `FakeDatabase` with report reads, the drop-folder root, and `_TerminatingDatabase`. The three-run recovery tracer (run 3 supplies C through the drop folder) is now possible.
- Plan 09-11 is the live proof at the operator's checkpoints: the `--dry-run` review, then one real run. The O365 credential it uses is read-only but tenant-wide.
- BATCH-01, BATCH-07, OPS-02, RPT-01b and RPT-02b are not ticked in REQUIREMENTS.md. They are marked at phase completion.

## Self-Check: PASSED

- FOUND: vicmap_acquire/batch.py, run_baseline.py, tests/test_batch_inputs.py, tests/test_run_baseline.py, tests/test_batch.py
- FOUND commits: 94be9df, 6ced6ba, 16e90e0 (ancestors of HEAD on main)
- Measured: 3 commits from plan_head_before 6b201d4 to plan_head_after 16e90e0
- Verify runs:
  - Task 1: 138 OK.
  - Task 2: 148 OK.
  - Task 3: 126 OK.
  - Full suite: 1816 OK, 0 skipped.
- Acceptance greps:
  - `load_operator_zip_config(` 1;
  - `process_drop_folder(` 1;
  - `apply_acknowledgements(` 1;
  - `SIGTERM` 4;
  - `inventory_source=lambda` 1;
  - `accept-review` in run_baseline.py 4;
  - driver words in batch.py 0.
- `run_baseline.py --help` lists `--accept-review`, `--dry-run` and `--order`.
