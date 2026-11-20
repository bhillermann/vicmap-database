---
phase: 09-batch-orchestrator
plan: 01
subsystem: batch
tags: [batch, orchestrator, evidence, decision-table, report, cli, tracer]

requires:
  - phase: 06-inventory
    provides: scan_inventory, InventoryResult/OrderInventory, report_directory_name, assemble/write_inventory_report
  - phase: 08-operator-supplied-zip-ingestion
    provides: operator_zip sidecar shape, read_provenance_sidecar, the zip_drop_file_not_removed reason
  - phase: 02-discovery
    provides: discover_order.run_discovery and DiscoveryConfig, unchanged
provides:
  - vicmap_acquire/batch_plan.py, the pure decision module (decide_action, order_plan, select_orders, exit_code, run_result and the closed enums)
  - vicmap_acquire/batch.py, the orchestration skeleton (BatchRuntime step seam, BatchLedger protocol, run_batch, process_order, read_local_zip, make_discover_step)
  - report.assemble_batch_report and write_batch_report (batch.json beside inventory.json)
  - run_baseline.py batch branch with --dry-run, --order and the batch_runtime_factory seam; the D-98 refusal kept until 09-08
  - the complete Phase 9 evidence vocabulary (Stage.BATCH, 10 reasons, 6 success events, 6 closed sets, D-178 hint)
affects: [09-02, 09-03, 09-04, 09-05, 09-06, 09-07, 09-08, 09-09, 09-10, 09-11]

actuals:
  tokens: 42415
  tasks: 3
  commits: 3

plan_head_before: f6dbf88b77346fe2e1803d5b18f98ff6c567ab56
plan_head_after: 66ccb77a1ef5a3cc2454d09577d27b74915d079e
commits: 3

tech-stack:
  added: []
  patterns:
    - "Every batch effect is a callable on a frozen BatchRuntime; later plans add fields only with defaults"
    - "The run is recorded between begin_run and a finally finish_run (run_failed or interrupted) that runs while the locks are still held"
    - "published/recognition are read only for a row that would otherwise load from disk (decide once with no reads, re-decide with them)"
    - "make_discover_step drops run_discovery's own failure line so a failed order renders exactly one failure line, with its order ID"

key-files:
  created:
    - vicmap_acquire/batch_plan.py
    - vicmap_acquire/batch.py
    - tests/test_batch_plan.py
    - tests/test_batch.py
  modified:
    - vicmap_acquire/evidence.py
    - vicmap_acquire/report.py
    - run_baseline.py
    - tests/test_evidence.py
    - tests/test_run_baseline.py
    - tests/test_operator_zip_cli.py

key-decisions:
  - "decide_action holds any row whose fallback_used is not False, even with an empty anomaly list (D-155 fail-closed). The plan's row 4 triggers only on anomalies or notes; Plan 09-02's oracle must hold such rows too"
  - "audit_order_shown accepts None for all six optional values (the plan said five) and audit_table_shown accepts row_count None, because Plan 09-07 shows an order with no run and a dropped table as not_applicable"
  - "batch_plan_written refuses actionable_count > order_count; actionable means a selected row whose action loads or recognises"
  - "A --dry-run prints batch_order_planned only for selected rows; with --order, unselected rows appear in batch.json as not_selected"
  - "read_local_zip returns BAD for a sidecar fingerprint of another configured length and for a zip or sidecar that is not a regular file"
  - "A record_order_result failure renders db_audit_record_failed for that order and forces exit 1 with result completed_with_failures"
  - "batch.json renders a missing reason as not_applicable and last_published_delivery as {artifact_sha256_prefix, message_fingerprint, run_ts, published_at, origin}"

patterns-established:
  - "Literal anchors per decision-table row in tests/test_batch_plan.py; the independent oracle arrives in 09-02"
  - "BatchTracerTest/BatchSkeletonTest: a temp root with the shipped vicmap.toml, a RecordingLedger, recording steps and REAL discovery over Order_TRACER1.zip"

requirements-completed: [BATCH-01, BATCH-02, BATCH-07, RPT-01b]

coverage:
  - id: D1
    description: "Phase 9 vocabulary: 24 stages, 92 reasons, six validated batch/audit events, the D-178 drop-file hint"
    requirement: BATCH-07
    verification:
      - kind: unit
        ref: "tests/test_evidence.py#Phase09VocabularyTest"
        status: pass
      - kind: unit
        ref: "tests/test_evidence.py#BatchEventTest"
        status: pass
    human_judgment: false
  - id: D2
    description: "Pure decision table, D-158 order, --order filter and D-164 exit code"
    requirement: BATCH-07
    verification:
      - kind: unit
        ref: "tests/test_batch_plan.py#DecisionTableAnchorTest"
        status: pass
      - kind: unit
        ref: "tests/test_batch_plan.py#OrderingTest"
        status: pass
    human_judgment: false
  - id: D3
    description: "One command, with an injected runtime, scans, decides, isolates a failing order, discovers for real, writes inventory.json and batch.json, exits by D-164"
    requirement: BATCH-01
    verification:
      - kind: integration
        ref: "tests/test_batch.py#BatchTracerTest"
        status: pass
    human_judgment: false
  - id: D4
    description: "Failure isolation: a failing order is recorded, the next still publishes, exit 1"
    requirement: BATCH-02
    verification:
      - kind: integration
        ref: "tests/test_batch.py#BatchTracerTest.test_a_failing_order_is_recorded_and_the_next_order_still_runs"
        status: pass
    human_judgment: false
  - id: D5
    description: "batch.json carries planned action, load status, target tables and layer count per order"
    requirement: RPT-01b
    verification:
      - kind: integration
        ref: "tests/test_batch.py#BatchTracerTest.test_one_downloadable_order_runs_end_to_end"
        status: pass
    human_judgment: false
  - id: D6
    description: "Dry run, --order, recognise, skip, read failures, lock held/lost, interrupt, cleanup failure and edges"
    verification:
      - kind: integration
        ref: "tests/test_batch.py#BatchSkeletonTest"
        status: pass
      - kind: unit
        ref: "tests/test_run_baseline.py#BatchCliFlagTest"
        status: pass
    human_judgment: false

duration: 48h 51m wall clock (overstated, see Performance)
completed: 2026-11-20
status: complete
---

# Phase 9 Plan 01: Batch Orchestrator Skeleton Summary

**`run_baseline.py` without `--inventory-only` now runs a batch through an injected runtime. It scans once, decides each order with a pure `batch_plan` module, isolates failures per order, runs the real `run_discovery`, writes `inventory.json` and `batch.json`, and exits by D-164. With no runtime it still refuses with `batch_processing_not_implemented`.**

## Performance

- **Duration:** 48h 51m of wall clock, from 2026-11-18T08:22:05Z to 2026-11-20T09:13:39Z. This overstates the working time. The host date jumped from 2026-11-18 to 2026-11-20 during the session, and the real working time was not measured.
- **Started:** 2026-11-18T08:22:05Z
- **Completed:** 2026-11-20T09:13:39Z
- **Tasks:** 3
- **Files modified:** 10 (4 created, 6 modified; 4217 insertions, 32 deletions)

## Accomplishments

- All of the phase's closed vocabulary landed in one commit, so no later plan needs to edit `evidence.py` or `tests/test_evidence.py`:
  - `Stage.BATCH` and the 10 batch reasons;
  - six success events, each with validators: `batch_order_planned`, `batch_order_recorded`, `batch_plan_written`, `batch_run_finished`, `audit_order_shown` and `audit_table_shown`;
  - six closed sets that mirror the batch_plan enums;
  - the D-178 hint `check_the_drop_folder_is_writable_and_the_file_unchanged_then_rerun`.

  The pinned totals moved from 23/82 to 24/92 in four places.
- `batch_plan.py` is pure and depends only on the inventory and evidence modules. It holds:
  - the decision table (first match wins; statuses and notes are checked by exact type);
  - the D-158 order;
  - the `--order` filter, which can only remove rows;
  - the D-164 exit code and run result.

  Every table row has a literal anchor test. All 8 hand-made mutants were killed.
- `batch.py` is the orchestration skeleton:
  - `BatchRuntime` is the step seam and `BatchLedger` is the audit protocol;
  - `process_order` maps each failure (`StepFailure`, coded library exceptions, `internal_failure`) to exactly one failure line, and a cleanup failure after a publish keeps the order published;
  - `run_batch` takes the locks before the scan, records the run between `begin_run` and `finish_run`, and records the finish as `interrupted` on KeyboardInterrupt or SystemExit;
  - `make_discover_step` makes run timestamps strictly increasing, even when two orders are discovered in the same clock second or the clock steps back;
  - `read_local_zip` never raises.

  7 of 8 hand-made mutants were killed. The eighth was a no-op `sed` and was redone as a separate mutant, which the new discovery-failure test killed.
- `report.assemble_batch_report` and `write_batch_report` build on the inventory report:
  - each order's four `not_yet_known` fields are overridden where the run knows them, and planned_action, load_status and reason are added;
  - the totals have one count per load status;
  - `batch.json` is committed with `os.link` beside `inventory.json` and never replaces an existing file.
- The full suite ran 1473 tests, OK, 0 skipped (baseline 1380, so 93 are new).

## Task Commits

1. **Task 1: Contracts: Phase 9 vocabulary and pure `batch_plan.py`.** Commit `aad288e` (feat).
2. **Task 2: Tracer from `run_baseline.py` through `batch.run_batch` to `batch.json`.** Commit `6a5d158` (feat).
3. **Task 3: Skeleton behaviour: dry run, `--order`, recognise, read failures, interrupts and edges.** Commit `66ccb77` (test).

Each task's tests were run before it was committed. Task 1 went red first, with an import error before `batch_plan.py` existed. For Task 2, `batch.py` was written before the tracer tests were run, so the tracer had no separate red run. Task 3 needed no change to `batch.py`.

## Files Created/Modified

- `vicmap_acquire/batch_plan.py`: the pure decisions and closed enums. `LocalZip`, `RecognitionProof`, `AcquiredZip` and `StepFailure` validate their values. `RunFailure` stops the whole run.
- `vicmap_acquire/batch.py`: the orchestration loop, the step seam, local-zip reading and the discover step.
- `vicmap_acquire/report.py`: the `batch.json` assembler and writer. The inventory-only path is untouched.
- `vicmap_acquire/evidence.py`: the Phase 9 stage, reasons, events, closed sets, the D-178 hint, and the `_require_closed`, `_require_batch_reason` and `_require_report_directory` helpers.
- `run_baseline.py`:
  - adds `--dry-run` and `--order`, where each value must match `[A-Z0-9]{6}`, otherwise exit 2;
  - `--inventory-only` combined with either flag exits 2;
  - adds the `batch_runtime_factory` seam and a lazy `from vicmap_acquire import batch`;
  - with no factory, it still refuses before reading any config.
- `tests/test_batch_plan.py`: DecisionTableAnchorTest (25) and OrderingTest (16).
- `tests/test_batch.py`: BatchTracerTest (3) and BatchSkeletonTest (18).
- `tests/test_evidence.py`: Phase09VocabularyTest, BatchEventTest, the expected dict, and the four renamed totals tests.
- `tests/test_run_baseline.py`: BatchCliFlagTest (5). The three existing refusal tests are unchanged.
- `tests/test_operator_zip_cli.py`: the D-178 hint pin.

## Decisions Made

See `key-decisions` in the frontmatter. Two of them change what later plans can rely on:
- **The fallback hold is stricter than the plan's row 4.** Any row with `fallback_used is not False` is held as `needs_review_fallback`, even with no anomaly listed. The real inventory can never produce that combination: `fallback_used` is only true when a newer unusable ready message exists, which is always listed as an anomaly. Plan 09-02's oracle should still hold such rows, or exclude them from its generator.
- **The audit events accept more missing values than the plan said.** `audit_order_shown` and `audit_table_shown` accept None for every value Plan 09-07 may lack, and render it as `not_applicable`.

## Deviations from Plan

### Auto-fixed Issues

**1. [Rule 2 - Security] A row that fell back to an older ready email is never loaded, even with an empty anomaly list.**
- **Found during:** Task 1
- **Issue:** The plan's row 4 holds only on anomalies or notes. A row with `fallback_used=True` and no anomaly would reach download and use the older link, which breaks PROHIB-32 and D-155.
- **Fix:** Row 4 also triggers on `row.fallback_used is not False`, so a non-bool value is held too. It is anchored by `test_row_4_fallback_without_a_listed_anomaly_still_holds`.
- **Files modified:** `vicmap_acquire/batch_plan.py`, `tests/test_batch_plan.py`
- **Committed in:** `aad288e`

**2. [Rule 2 - Missing functionality] Each failed order renders exactly one failure line.**
- **Found during:** Task 2
- **Issue:** `run_discovery` emits its own failure line (with no order-specific fields beyond the order ID) and then re-raises. If that line were forwarded, a discovery failure would print two failure lines for one order.
- **Fix:** `make_discover_step` forwards only success and progress events. The batch renders the one failure line from the re-raised typed exception. This is pinned by `test_a_real_discovery_failure_renders_exactly_one_failure_line`, which runs the real extraction over a non-zip file.
- **Files modified:** `vicmap_acquire/batch.py`, `tests/test_batch.py`
- **Committed in:** `6a5d158` and `66ccb77`

**3. [Rule 2 - Correctness] The run's finish is recorded while the locks are still held.**
- **Found during:** Task 2
- **Issue:** The plan says only "a finally calls finish_run". If that finally were outside the `with locks()` block, an interrupted run would record its finish after the locks had been released.
- **Fix:** `_run_recorded` runs inside the locks, and its `finally` calls `finish_run`.
- **Files modified:** `vicmap_acquire/batch.py`
- **Committed in:** `6a5d158`

**4. [Rule 2 - Robustness] A failing read before an order runs is mapped to a closed reason.**
- **Found during:** Task 2
- **Issue:** A `published` or `recognition` read could raise a coded exception that is not a `StepFailure`, such as a library failure carrying `.code`.
- **Fix:** Such an exception becomes `StepFailure(<its reason>)`, or `internal_failure` if it has no known code. It is then handled under the same rule as a `StepFailure`: it fails that order in a real run and stops a dry run.
- **Files modified:** `vicmap_acquire/batch.py`
- **Committed in:** `6a5d158`

---

**Total deviations:** 4 auto-fixed (all Rule 2).
**Impact on plan:** All four close fail-open or noisy paths. There is no scope creep and no architectural change.

## Issues Encountered

- The `nix develop` shellHook sometimes retries the 1Password client (`Initializing 1Password client attempt 1/3 failed`) and prints a wasm stack trace. One acceptance check ran past the 120 s tool timeout because of this and finished in the background. Test results were unaffected.

## Known Stubs

These are intentional contract literals named in the plan, not defects:
- `batch.json`: `last_published_delivery` is `not_yet_known` for every order, and `collisions` is `not_yet_known`. Plans 09-07 and 09-09 fill them in (`vicmap_acquire/batch.py`, the `BatchOrderEntry` defaults; `vicmap_acquire/report.py`, `assemble_batch_report`).
- `run_baseline.py` with no `batch_runtime_factory` still refuses with `batch_processing_not_implemented`. Plan 09-08 replaces the refusal with the production runtime.

They are not appended to `.planning/WINDOWS.md`. This follows the Phase 6 precedent, where the inventory report's `not_yet_known` literals were not logged either.

## Threat Flags

None. No network endpoint, database path or credential handling was added. All output goes through the closed evidence events, and `test_outputs_carry_no_graph_id_url_or_path` checks stdout, stderr and `batch.json` for leaks.

## User Setup Required

None.

## Next Phase Readiness

- Wave 2 can start. Plan 09-02 needs `batch_plan.decide_action`, `order_plan`, `exit_code` and `CLEAN_NOTES` as they are now. Its oracle needs to know about decision 1, the stricter fallback hold.
- Later plans add fields to `BatchRuntime` only with defaults. Plan 09-08 swaps in the production runtime through `batch_runtime_factory`.

## Self-Check: PASSED

- All 10 key files exist.
- Commits `aad288e`, `6a5d158` and `66ccb77` are ancestors of HEAD.
- Task 1, Task 2 and Task 3 verify commands passed.
- Every acceptance check passed:
  - the vocabulary totals print `24 92`;
  - `BATCH = "batch"` occurs once and `remove_the_file_by_hand` does not occur;
  - no driver words appear in `batch.py`, `batch_plan.py` or `report.py`;
  - `run_batch` and `assemble_batch_report` exist;
  - `run_baseline.py --help` lists `--dry-run` and `--order`.
- Full suite: 1473 tests, OK, 0 skipped.

---
*Phase: 09-batch-orchestrator*
*Completed: 2026-11-20*
