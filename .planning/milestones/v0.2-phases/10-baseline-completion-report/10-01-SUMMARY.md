---
phase: 10-baseline-completion-report
plan: 01
subsystem: baseline-completion-check
tags: [check-baseline, completion-verdict, pure-decision, closed-vocabulary, rpt-04, d-181, d-185, d-188, d-190]
status: complete

requires:
  - phase: 06-inbox-inventory-classification-and-report
    provides: run_baseline.scan_inventory, OrderStatus classification, the inventory report writer
  - phase: 09-batch-orchestrator
    provides: run_orders status and reason vocabulary, the report-writer idioms, show_audit's CLI shape
provides:
  - "check_baseline.py --config <toml>: thin read-only CLI; exit 0 only when at least one order was checked and every downloadable or expired order is complete"
  - "vicmap_acquire/completion.py: pure verdict (estimate_state, decide_order, completion_exit_code, in_scope_orders), the CompletionRuntime contract, run_completion_check"
  - "report.py: assemble_completion_report / write_completion_report and the completion entry types; completion.json lands beside inventory.json in one reports/<ts>/ directory"
  - "evidence.py: nine completion closed sets, completion_order_checked and completion_check_finished events, the reason completion_report_write_failed (24 stages, 93 reasons)"
affects: [10-02, 10-03, 10-04, 10-05]

actuals:
  tokens: 31000
  tasks: 3
  commits: 3

plan_head_before: 519eeaeaaaf03275d0290b1c50419b265392aa92
plan_head_after: c4115f067a6d2b4a79af6de326b38d2c403e14a0
commits: 3

tech-stack:
  added: []
  patterns:
    - "Pure decision over plain frozen records; the database work is injected as callables on a CompletionRuntime"
    - "Build and validate every report and event before writing any file; a validation error leaves no report directory"
    - "completion.json written with the os.link idiom beside inventory.json, so adoption.read_inventory_statuses still finds the newest inventory"

key-files:
  created:
    - check_baseline.py
    - vicmap_acquire/completion.py
    - tests/test_completion.py
  modified:
    - vicmap_acquire/evidence.py
    - vicmap_acquire/report.py
    - tests/test_evidence.py

key-decisions:
  - "An order is complete only on the published path (marker, live OID equal to the newest marker OID, passing reader proof with write denied exactly True, estimate not mismatched); the last run's status is never consulted there"
  - "Notes are computed on the published path only and never change a verdict; a table with no proof counts as estimate unavailable"
  - "Reports and events are built and validated before inventory.json is written, so an unsafe value writes nothing"
  - "The default runtime factory is resolved lazily from vicmap_acquire.completion_runtime, which Plan 10-03 creates"

patterns-established:
  - "Phase 10 vocabulary: closed sets in evidence.py pinned as literals and cross-checked against completion.py's enums"
  - "Source-scan test for the check's read-only property, using a word-boundary match for print calls"

requirements-completed: []  # RPT-04 is delivered across 10-01..10-05; 10-01 delivers its verdict, report and CLI over an injected runtime. Mark it complete when the live-proof plan closes.

coverage:
  - id: D1
    description: "check_baseline.py scans the inbox, decides each downloadable or expired order, writes inventory.json and completion.json, prints one completion_order_checked line per order and one completion_check_finished line, and exits 0 only when every order is complete"
    requirement: RPT-04
    verification:
      - kind: unit
        ref: "tests/test_completion.py#CompletionTracerTest.test_one_published_readable_order_is_complete"
        status: pass
      - kind: unit
        ref: "tests/test_completion.py#CompletionTracerTest.test_a_denied_select_is_published_but_not_readable"
        status: pass
    human_judgment: false
  - id: D2
    description: "Pure verdict: complete only on the published path with a reader proof; every no-published-delivery order gets a reason and action from its newest run_orders row"
    requirement: RPT-04
    verification:
      - kind: unit
        ref: "tests/test_completion.py#PublishedPathTest"
        status: pass
      - kind: unit
        ref: "tests/test_completion.py#NoDeliveryMappingTest"
        status: pass
      - kind: unit
        ref: "tests/test_completion.py#NotesTest"
        status: pass
    human_judgment: false
  - id: D3
    description: "Informational orders and untrusted references are listed and counted but never reach the ledger or reader seams; zero in-scope orders exits 1"
    requirement: RPT-04
    verification:
      - kind: unit
        ref: "tests/test_completion.py#InformationalAndActionsTest"
        status: pass
      - kind: unit
        ref: "tests/test_completion.py#CompletionEdgeTest"
        status: pass
    human_judgment: false
  - id: D4
    description: "Every failure path is one closed failure line and exit 1 with no partial report; no secret, host, path, URL or message ID reaches stdout, stderr or completion.json; the CLI and verdict have no write path or driver name"
    requirement: RPT-04
    verification:
      - kind: unit
        ref: "tests/test_completion.py#CompletionFailurePathTest"
        status: pass
      - kind: unit
        ref: "tests/test_completion.py#CompletionRedactionTest"
        status: pass
      - kind: unit
        ref: "tests/test_completion.py#CompletionSourceScanTest"
        status: pass
    human_judgment: false
  - id: D5
    description: "Vocabulary is total at 24 stages and 93 reasons; the completion closed sets are pinned as literals and agree with the enums"
    requirement: RPT-04
    verification:
      - kind: unit
        ref: "tests/test_evidence.py#Phase10VocabularyTest"
        status: pass
      - kind: unit
        ref: "tests/test_evidence.py#CompletionEventTest"
        status: pass
    human_judgment: false

metrics:
  duration: 50min
  completed: 2026-11-27
---

# Phase 10 Plan 01: Baseline Completion Check Summary

**`check_baseline.py` turns one inbox scan and an injected ledger and reader proof into a per-order complete or incomplete verdict (reason, action, notes), writes `completion.json` beside `inventory.json`, and exits 0 only when every downloadable or expired order is published and readable.**

## Performance

- **Duration:** about 50 min
- **Tasks:** 3 of 3
- **Files:** 3 created, 3 modified
- **Full suite:** 1963 tests OK (1880 at the start of the phase, 83 added)

## Accomplishments

- Tracer: one fake inbox with a fresh ready message for AAA111 goes through the real `scan_inventory`, a fake ledger and a fake reader proof to exit 0, two report files and exactly the two documented stdout lines. A denied select gives exit 1, reason `select_denied`, action `check_reader_access`.
- `decide_order` is a pure function. The published path checks, per table in target-table order: marker, live table, OID equal to the marker OID, reader login, proof failure, write denied exactly `True`, then the 5% integer row-estimate comparison. The last run's status is consulted only for an order with no published delivery.
- Orders with no published delivery map their newest `run_orders` row to one reason and action (never_processed, waiting_for_zip, blocked_by_collision with the target table and owner, failed, held_for_review, skipped_disk_space, ledger_published_tables_missing).
- `no_ready_notification`, `order_issue` and untrusted references are listed under `informational`, counted separately, and never reach the ledger or reader seams.
- Both lock probes (before the scan and after the reader proof) give `batch_lock_held` with no report directory. Report write failures map to the one new reason, `completion_report_write_failed`.

## Task Commits

1. **Task 1: Tracer** - `e5e05a0` (feat)
2. **Task 2: No-delivery reasons, notes, informational and report shape tests** - `0e19adb` (test)
3. **Task 3: New reason with pins, failure paths, edges, redaction, source scan** - `c4115f0` (feat)

## Deviations from Plan

### Auto-fixed Issues

**1. [Rule 3 - Blocking] The source-scan test's `print(` string matches `fingerprint(`**
- **Found during:** Task 3
- **Issue:** The forbidden list copied from `show_audit`'s test includes `print(`, but `completion.py` legitimately calls `evidence.fingerprint(...)`, which ends in the same characters.
- **Fix:** `print` is checked with a word-boundary regex (a direct print call); every other forbidden string stays a plain substring match.
- **Files modified:** tests/test_completion.py
- **Commit:** c4115f0

### Plan-order deviations (no behaviour change)

- The run_orders mapping and the notes logic, which the plan assigns to Task 2, were written in Task 1's `completion.py` because `decide_order` was designed once. Task 2's commit therefore holds its tests only. The report's informational section, per-reason totals and operator actions were likewise written with `assemble_completion_report` in Task 1.
- `run_completion_check` builds the inventory report, completion report and every event before writing any file (the plan lists the event build after the writes). A validation error therefore leaves no report directory, which is stricter than the plan.
- `TableVerdict` carries one extra defaulted field, `reason`, so the report and Plan 10-04's oracle can see each table's first failing check. The field list the plan fixed is otherwise unchanged.
- The mapping of `InventoryReportWriteFailed` to `CompletionFailure("completion_report_write_failed")` is in Task 3's commit, together with the reason, as the plan specifies.

### Interpretation choices (flag for Plan 10-04's oracle)

- `estimate_unavailable` is noted when any table of a published-path order has an unavailable estimate, including a table the reader returned no proof for. Notes are computed for incomplete published-path orders as well as complete ones, and never for an order with no marker.
- `delivery_comparison_unavailable` is also noted when the order has no last published delivery at all.

## Known Stubs

- `check_baseline.py` with `runtime_factory=None` imports `vicmap_acquire.completion_runtime`, which does not exist until Plan 10-03. Until then the real CLI run ends in one `internal_failure` line and exit 1. This is intentional and the tests inject their own runtime. `python check_baseline.py --help` works.

## Threat Flags

None. The check writes only `reports/<ts>/inventory.json` and `completion.json`, covered by T-10-02, T-10-03 and T-10-07.

## Issues Encountered

None beyond the deviation above. No live database, mailbox or network was touched.

## Next Phase Readiness

Plans 10-02 (reader proof and ledger reads) and 10-03 (`completion_runtime.production_completion_runtime`) build against the `CompletionRuntime`, `OrderLedger`, `TableLedger`, `TableReadProof` and `ReaderOutcome` contracts exactly as named here. Plan 10-04 can test `decide_order` against an independent oracle.

## Self-Check: PASSED

- FOUND: check_baseline.py, vicmap_acquire/completion.py, tests/test_completion.py
- FOUND commits: e5e05a0, 0e19adb, c4115f0 (ancestors of HEAD)
- `python -m unittest discover -s tests -p 'test_*.py'`: 1963 tests OK
- Vocabulary: 24 stages, 93 reasons
