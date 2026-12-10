---
phase: 12-nixos-module
plan: 01
subsystem: scheduled-run
tags: [scheduled, locks, file-modes, run_cycle, report, standing]
status: complete

requires:
  - phase: 11-packaged-scheduled-run
    provides: run_cycle, .scheduled.lock stand-down (G-11-2a), scheduled_state writers, report writers
provides:
  - "D-230: a .batch.lock start-up stand-down leaves last-run.json and standing.json as found"
  - "D-232: report files (inventory.json, batch.json, completion.json) and standing.json are created 0640 under any umask"
  - "D-231: re-publish todo closed as evidence only, batch_plan.py unchanged"
affects: [12-02, 12-04, 12-05, 12-06]

actuals:
  tokens: 5500
  tasks: 3
  commits: 3

plan_head_before: 4502529dda2c0d3964777107dbc42766b6f48755
plan_head_after: 3c6e85769f45b97e8ada55c5fb885c6b3be0c374
commits: 3

tech-stack:
  added: []
  patterns:
    - "write gate by verdict identity: run_cycle clears write_state when _execute returns the _STOOD_DOWN constant"
    - "os.fchmod on the temp file before os.replace / os.link, immune to umask and to mkstemp's 0600"

key-files:
  created:
    - tests/test_report_modes.py
    - .planning/todos/completed/2026-12-07-batch-lock-standdown-can-mask-a-prior-failure.md
    - .planning/todos/completed/2026-12-07-investigate-nightly-batch-re-publishing-unchanged-orders.md
  modified:
    - vicmap_acquire/scheduled.py
    - vicmap_acquire/report.py
    - vicmap_acquire/scheduled_state.py
    - run_scheduled.py
    - tests/test_run_scheduled.py
    - tests/test_scheduled.py
    - tests/test_scheduled_state.py
    - .planning/phases/11-packaged-scheduled-run/11-CONTEXT.md

key-decisions:
  - "D-230: both locks follow one stand-down rule; a cycle that finds either lock held at start prints one run_finished line and writes no state file"
  - "D-231: D-229 closed as evidence only; no second skip path, no audit-keyed skip, batch_plan.py untouched"
  - "D-232: only REPORT_FILE_MODE and STANDING_MODE change (0640); last-run.json stays 0644, lock files and download temp files stay 0600"

requirements-completed: [RUN-05, MOD-02, MOD-01]

duration: 6 min
completed: 2026-12-10

coverage:
  - id: D1
    description: "A .batch.lock start-up stand-down prints one run_finished line (skipped_lock_held, exit 0, four not_run steps) and leaves last-run.json and standing.json byte for byte as found; an absent file stays absent with no temp file"
    requirement: RUN-05
    verification:
      - kind: integration
        ref: "tests/test_run_scheduled.py#LockStandDownTest.test_a_batch_lock_stand_down_keeps_a_prior_failed_record"
        status: pass
      - kind: integration
        ref: "tests/test_run_scheduled.py#LockStandDownTest.test_a_batch_lock_stand_down_with_no_previous_file_writes_nothing"
        status: pass
      - kind: unit
        ref: "tests/test_scheduled.py#ScheduledLockStandDownStateTest.test_a_batch_lock_stand_down_reads_and_writes_no_state_file"
        status: pass
      - kind: unit
        ref: "tests/test_scheduled.py#ScheduledLockStandDownStateTest.test_a_batch_lock_stand_down_keeps_a_healthy_records_last_success"
        status: pass
    human_judgment: false
  - id: D2
    description: "Report files and standing.json are created 0640 under umask 000 and 077; last-run.json, lock files and download temp files keep their modes"
    requirement: MOD-02
    verification:
      - kind: unit
        ref: "tests/test_report_modes.py#ReportFileModeTest"
        status: pass
      - kind: unit
        ref: "tests/test_scheduled_state.py#test_the_file_is_canonical_sorted_json_with_mode_0640_whatever_the_umask"
        status: pass
    human_judgment: false
  - id: D3
    description: "D-200 amended so both locks follow one rule; both folded todos moved to completed/ with a Resolution; re-publish evidence recorded"
    requirement: MOD-01
    verification: []
    human_judgment: true
    rationale: "Documentation: the todo and D-200 text are checked by grep in the plan verify, not by a behavioural test"
---

# Phase 12 Plan 01: Stand-down and file-mode prerequisites Summary

**A .batch.lock start-up stand-down now writes nothing (last-run.json and standing.json stay byte for byte), report files and standing.json are created 0640 under any umask, and both folded todos are closed.**

## What was done

**Task 1 (tracer, D-230), commit 3818c1c.** In `run_cycle`, `write_state` is cleared when `_execute` returns the `_STOOD_DOWN` constant, which only the `.batch.lock` `RunLockHeld` branch returns. The `RunLockUnavailable` branch, preflight failures, the mid-cycle A1 `batch_lock_held` skip and SIGTERM handling are untouched. Docstrings in `scheduled.py` and `run_scheduled.py` now say both stand-downs write neither state file.

**Task 2 (D-232), commit 2a565a4.** `report.REPORT_FILE_MODE = 0o640` is applied with `os.fchmod(handle.fileno(), REPORT_FILE_MODE)` in `write_inventory_report`, `write_batch_report` and `write_completion_report`. `scheduled_state.STANDING_MODE` is now `0o640`. New `tests/test_report_modes.py` covers all three files under umask 000 and 077.

**Task 3 (D-229/D-231, D-230), commit 3c6e857.** D-200 in `11-CONTEXT.md` is amended so both locks follow one rule. Both todos were `git mv`'d to `.planning/todos/completed/` with `resolved: 2026-12-08` and a Resolution section. The re-publish todo carries the 2026-12-07 evidence (19 of 19 re-downloaded orders had a new message fingerprint and sha256; FN31CO `dd5902565ee0e949`, `3170051c055b6dda`, `f748dbd6f1c53702`) and the D-231 decision. `batch_plan.py` is unchanged.

## TDD evidence (measured)

- Task 1 RED, before the `scheduled.py` change: `python -m unittest tests.test_run_scheduled.LockStandDownTest` ran 8 tests, 3 failures. `test_a_batch_lock_stand_down_keeps_a_prior_failed_record` failed (last-run.json had turned from `exit_code` 1 into `exit_code` 0), as did the two rewritten stand-down tests. Task 1 GREEN: the same tests pass; `tests.test_run_scheduled tests.test_scheduled tests.test_scheduled_state tests.test_runlock` ran 281 tests OK and the contract, classify, standing and config group ran 82 tests OK.
- Task 2 RED, before the `report.py` change: `tests.test_report_modes` ran 4 tests, 6 failures and 1 error (files were mode 0600 where 0640 was expected, and `REPORT_FILE_MODE` did not exist). Task 2 GREEN: the plan's verify command ran 417 tests OK.
- Full suite after all tasks: `python -m unittest discover -s tests -t .` ran 2637 tests in 179s, OK. This includes `tests.test_packaged_smoke`.

## Acceptance criteria (measured)

- `grep -c "write_state = False" vicmap_acquire/scheduled.py` = 2 (baseline 1)
- `grep -c "D-230" vicmap_acquire/scheduled.py` = 4 (baseline 0)
- the two new test names are present once each in their files
- `grep -c "os.fchmod(handle.fileno(), REPORT_FILE_MODE)" vicmap_acquire/report.py` = 3; `STANDING_MODE = 0o640` = 1; `LAST_RUN_MODE = 0o644` = 1; `grep -c "0o640" tests/test_scheduled_state.py` = 3
- both todos exist only under `.planning/todos/completed/`; `git diff` of `vicmap_acquire/batch_plan.py` is empty

## Deviations from Plan

**1. [Minor, no rule] The standing-mode strict-umask check is its own test.** The plan said to add a second write under `os.umask(0o077)` inside the renamed canonical-JSON test. It is a separate test, `test_the_file_is_0640_under_a_strict_umask_too`, which keeps the canonical-JSON test single-purpose. The coverage is the same.

**2. [Minor, no rule] The batch_plan.py line citation.** The plan cites `batch_plan.py:331-345` for the skip branch. At HEAD the fingerprint-match branch is lines 340-352, so the todo cites those.

**Total deviations:** 0 auto-fixed, 2 minor. **Impact:** none on behaviour or scope.

## Known Stubs

None.

## Threat Flags

None. No new endpoint, auth path or trust boundary. T-12-01 is mitigated (write gate plus subprocess and call-level tests); T-12-03 holds (the 0600 pins in `test_runlock`, `test_run_scheduled` and `test_download` pass unchanged).

## For the STATE update

STATE.md carries two lines that now point at completed todos: the Pending Todos entry for the re-publish todo (the file moved to `completed/`) and the Phase 11 `.batch.lock` blocker line (resolved by D-230). Both are cleared in the state update that follows this summary.

## Next

Ready for 12-02.

## Self-Check: PASSED

- Created and modified files exist (`tests/test_report_modes.py`, both completed todos, `11-CONTEXT.md`).
- Commits 3818c1c, 2a565a4 and 3c6e857 are ancestors of HEAD; `git rev-list --count 4502529..HEAD` was 3 before this summary commit.
- All task acceptance criteria and the plan-level full-suite verification pass.
