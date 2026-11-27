---
phase: 10-baseline-completion-report
plan: 03
subsystem: baseline-completion-check
tags: [completion-runtime, check-baseline, live-end-to-end, rpt-04, d-181, d-182, d-184, d-190]
status: complete

requires:
  - phase: 10-01
    provides: CompletionRuntime contract, run_completion_check, check_baseline.py with a lazy default runtime factory
  - phase: 10-02
    provides: audit.read_completion_audit, audit.read_batch_lock_held, publish.verify_reader_tables
provides:
  - "vicmap_acquire/completion_runtime.py: production_completion_runtime, the read-only production CompletionRuntime (no file lock, no advisory lock, no batch runtime)"
  - "check_baseline.py reaches the real database seams by default; a real reader login decides readability"
  - "Live end-to-end proof: complete, select denied, reader login failed, estimate mismatch, lock refusal at both probes, read-only before/after"
affects: [10-04, 10-05]

actuals:
  tokens: 12600
  tasks: 3
  commits: 3

plan_head_before: 080834a6bdecbefb9f323bc3154acd03f9b9e726
plan_head_after: 166dc786f4f72f83aab0ffb3dd9db61975f0a0b8
commits: 3

tech-stack:
  added: []
  patterns:
    - "Production runtime copies the batch runtime's password-first check and policy construction but never calls it or takes its locks"
    - "Live CLI tests patch only audit.read_transaction, yielding a rolled-back superuser transaction set to the read-only loader; the reader proof and the lock holder use real connections"
    - "lock_key is an injectable keyword defaulting to audit.BATCH_LOCK_KEY, so live tests use a pid-derived key"

key-files:
  created:
    - vicmap_acquire/completion_runtime.py
  modified:
    - tests/test_completion_live.py
    - tests/test_completion.py

key-decisions:
  - "A failed reader login is data (ReaderOutcome FAILED), not a failure: the report still names every order"
  - "ReaderVerificationFailed (reader_verification_failed) is also mapped to a closed CompletionFailure so it ends as one named line rather than internal_failure"
  - "check_baseline.py needed no change: Plan 10-01's lazy import already names completion_runtime.production_completion_runtime"

patterns-established:
  - "Each seam opens its own read transaction (two lock probes plus one ledger read give three entries per run)"

requirements-completed: []  # RPT-04 closes with the 10-05 live proof

coverage:
  - id: D1
    description: "Tracer: check_baseline.main with production_completion_runtime, a fake inbox with a fresh ready message for LIV201, the real scan, real audit SQL and a real reader login exits 0 with the order complete, readable_count 1, estimate matched"
    requirement: RPT-04
    verification:
      - kind: integration
        ref: "tests/test_completion_live.py#CheckBaselineLiveTest.test_a_published_readable_table_is_complete_through_the_cli"
        status: pass
    human_judgment: false
  - id: D2
    description: "Negative checks: revoked SELECT gives select_denied and check_reader_access; a wrong reader password gives reader_login_failed; a loaded count of 100 against 4 live rows gives row_estimate_mismatch; each exits 1 with the report written"
    requirement: RPT-04
    verification:
      - kind: integration
        ref: "tests/test_completion_live.py#CheckBaselineLiveTest.test_a_revoked_table_is_published_but_not_readable"
        status: pass
      - kind: integration
        ref: "tests/test_completion_live.py#CheckBaselineLiveTest.test_a_wrong_reader_password_is_reader_login_failed"
        status: pass
      - kind: integration
        ref: "tests/test_completion_live.py#CheckBaselineLiveTest.test_a_loaded_count_far_from_the_estimate_is_a_mismatch"
        status: pass
    human_judgment: false
  - id: D3
    description: "A batch lock held before the run, or taken from inside the scan, gives one batch_lock_held line, exit 1 and no report directory; the fake graph is never built in the first case"
    requirement: RPT-04
    verification:
      - kind: integration
        ref: "tests/test_completion_live.py#CheckBaselineLiveTest.test_a_held_batch_lock_refuses_before_the_scan"
        status: pass
      - kind: integration
        ref: "tests/test_completion_live.py#CheckBaselineLiveTest.test_a_lock_taken_during_the_scan_refuses_before_the_report"
        status: pass
    human_judgment: false
  - id: D4
    description: "Read-only: every vicmap_audit row count and the fixture schema's table list are unchanged around a live run, the read cursor stays read-only, and completion_runtime.py has no write path, lock acquisition, batch runtime call or driver name"
    requirement: RPT-04
    verification:
      - kind: integration
        ref: "tests/test_completion_live.py#CheckBaselineLiveTest.test_the_check_changes_nothing"
        status: pass
      - kind: unit
        ref: "tests/test_completion.py#CompletionRuntimeSourceScanTest"
        status: pass
      - kind: unit
        ref: "tests/test_staging.py#DriverImportPolicyTest"
        status: pass
    human_judgment: false
  - id: D5
    description: "Production runtime unit behaviour: both passwords required before any config read, reader equal to loader is config_invalid, building contacts nothing, field-by-field record mapping, closed failure codes, and the default wiring of check_baseline.main (called once with config path, environ, graph factory and clock); --help opens nothing"
    requirement: RPT-04
    verification:
      - kind: unit
        ref: "tests/test_completion.py#ProductionRuntimeTest"
        status: pass
      - kind: unit
        ref: "tests/test_completion.py#CheckBaselineDefaultWiringTest"
        status: pass
    human_judgment: false

metrics:
  duration: 30min
  completed: 2026-11-27
---

# Phase 10 Plan 03: Production Completion Runtime Summary

**`production_completion_runtime` wires `check_baseline.py` to the real audit snapshot, passive batch-lock probe and real reader login, with live end-to-end proof of the complete, select-denied, reader-login-failed, estimate-mismatch, lock-refusal and read-only cases.**

## Performance

- **Duration:** about 30 min
- **Tasks:** 3 of 3
- **Files:** 1 created, 2 modified
- **Full suite:** 2027 tests OK, none skipped (1998 at the start of the plan, 29 added)

## Accomplishments

- `completion_runtime.production_completion_runtime(config_path, environ, *, graph_factory, clock, lock_key=audit.BATCH_LOCK_KEY)` requires both passwords before reading any config, builds `AuditPolicy` and `PublishPolicy` (ValueError or TypeError, including reader equal to loader, is `config_invalid`), and contacts nothing until a seam runs. Seams: `lock_held` (one read transaction, `read_batch_lock_held`), `scan` (`run_baseline.scan_inventory`), `read_orders` (one read transaction, `read_completion_audit`, mapped to `OrderLedger`), `prove_tables` (`verify_reader_tables`, mapped to `TableReadProof`).
- Failure mapping: `audit.AuditFailure` becomes `CompletionFailure(error.code)` (db_connection_failed, db_audit_read_failed); `ReaderRoleUnavailable` becomes `ReaderOutcome(FAILED, ())`, so the report is written and the exit is 1.
- Live tracer: the real CLI over a fake inbox, the real scan, real audit SQL as the read-only loader (rolled-back superuser transaction) and a real reader login reports LIV201 complete with exit 0, and no password, host or config path in any output.
- Live negatives: revoked SELECT, wrong reader password and a loaded count of 100 against 4 live rows each exit 1 with the right reason; a lock held before the run or taken inside the scan refuses with one `batch_lock_held` line and no report directory; row counts of every `vicmap_audit` table and the fixture schema's table list are unchanged.
- Mutants checked (each failed at least one test): ignoring the injected lock key, swapping `write_denied` for `select_ok`, mapping `owner_order_id` from the wrong field, and not catching `ReaderRoleUnavailable`.

## Task Commits

1. **Task 1: Tracer** - `375fe15` (feat)
2. **Task 2: Live negative checks, lock refusal, read-only proof** - `6d6bf84` (test)
3. **Task 3: Production runtime unit tests, default wiring, source scan** - `166dc78` (test)

## Deviations from Plan

### Auto-fixed Issues

None.

### Plan-order deviations (no behaviour change)

- Task 1's commit holds the whole of `completion_runtime.py`, including the failure mapping the plan assigns to Task 3 (designed once). Tasks 2 and 3 therefore commit tests only; the runtime needed no fix from the live negative checks.
- `check_baseline.py` was not modified: Plan 10-01's lazy import already resolves `completion_runtime.production_completion_runtime`.
- Beyond the plan's mapping, `publish.ReaderVerificationFailed` is also raised as `CompletionFailure("reader_verification_failed")` (a registered reason) instead of surfacing as `internal_failure`.

### Interpretation choices (flag for Plans 10-04 and 10-05)

- A check run opens three read transactions (lock probe, ledger read, lock probe), so the live tests expect three entries from the patched `audit.read_transaction`.
- A live LIV201 with no `outcomes` row has no last published delivery, so a complete order carries the note `delivery_comparison_unavailable` (Plan 10-01's documented behaviour).
- The `reader_login` field in `completion.json` is the enum value `failed`, not `reader_login_failed` (that is the order's reason).

## Known Stubs

None. The Plan 10-01 stub (a missing `completion_runtime` module) is resolved.

## Threat Flags

None. The runtime adds no endpoint or write path; its only database access is the read-only ledger transaction and a real reader login, covered by T-10-16 to T-10-20.

## Issues Encountered

None.

## Next Phase Readiness

`python check_baseline.py --config vicmap.toml` now reaches the real database seams. Plan 10-04 can build its independent oracle against `decide_order`; Plan 10-05 runs the operator live proof (RPT-04 stays open until then). No `livetest_*` schema or role remains after the run.

## Self-Check: PASSED

- FOUND: vicmap_acquire/completion_runtime.py (`def production_completion_runtime(`), tests/test_completion_live.py (`class CheckBaselineLiveTest`, `test_a_lock_taken_during_the_scan_refuses_before_the_report`)
- FOUND commits: 375fe15, 6d6bf84, 166dc78 (ancestors of HEAD)
- `python -m unittest discover -s tests -p 'test_*.py'`: 2027 tests OK, none skipped
- `python check_baseline.py --help` exits 0; `python -m unittest tests.test_staging.DriverImportPolicyTest` OK
- 0 `livetest_%` schemas and 0 `livetest_%` roles remain
