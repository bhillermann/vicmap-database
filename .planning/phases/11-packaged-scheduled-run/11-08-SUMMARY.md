---
phase: 11-packaged-scheduled-run
plan: 08
subsystem: scheduled-cycle
tags: [scheduled, locking, last-run, gap-closure, WR-01, G-11-2a]
status: complete

requires:
  - phase: 11-packaged-scheduled-run
    provides: run_cycle, _conclude and the .scheduled.lock (plans 11-01, 11-06)
provides:
  - "write_state gate: a cycle that cannot take .scheduled.lock reads and writes no state file"
  - "Tests pinning the prior-failure, no-read/no-write and holder-emit interleavings"
  - "D-200, Pitfall 10, RUN-03 and success criterion 4 amended; WR-01 recorded fixed"
affects: [11-09, 11-10, phase-12-monitoring, phase-13-notifier]

actuals:
  tokens: 7800
  tasks: 3
  commits: 3
plan_head_before: 99c433571392fcb982e65527e4f4eddfa3086427
plan_head_after: 6531d20c7e075d67b6cb4227b035ee96e981fd5e

tech-stack:
  added: []
  patterns:
    - "Ownership gate: only the lock holder writes the state file it protects"
    - "Deterministic interleaving by patching the emit that runs while the holder still holds the lock"

key-files:
  created:
    - .planning/todos/pending/2026-12-07-batch-lock-standdown-can-mask-a-prior-failure.md
  modified:
    - vicmap_acquire/scheduled.py
    - run_scheduled.py
    - tests/test_run_scheduled.py
    - tests/test_scheduled.py
    - .planning/phases/11-packaged-scheduled-run/11-CONTEXT.md
    - .planning/phases/11-packaged-scheduled-run/11-RESEARCH.md
    - .planning/phases/11-packaged-scheduled-run/11-REVIEW-DISPOSITION.md
    - .planning/REQUIREMENTS.md
    - .planning/ROADMAP.md

key-decisions:
  - "The gate is an explicit write_state flag set False only in the RunLockHeld branch of the .scheduled.lock acquire, not derived from lock being None (RunLockUnavailable and the missing-config-directory verdict also leave lock None and must keep attempting a record)"
  - "_conclude takes write_state with no default and moves read_last_success inside the gated branch, so a stand-down reads no state file and cannot write back a stale last_success"
  - "The .batch.lock start-up stand-down and the A1 mid-cycle skip keep writing last-run.json; the .batch.lock masking is recorded as an out-of-scope todo"

requirements-completed: [RUN-03]

duration: 9 min
completed: 2026-12-07
---

# Phase 11 Plan 08: Scheduled-lock stand-down writes no state Summary

A cycle that stands down because another process holds `.scheduled.lock` now prints its single `run_finished` line and touches neither `last-run.json` nor `standing.json`, so a prior failure stays visible and the holder's record and `last_success` can no longer be replaced or rolled back (G-11-2a, review WR-01).

## Accomplishments

- `run_cycle` sets `write_state = False` only in the `RunLockHeld` branch of the `.scheduled.lock` acquire; `_conclude` skips the previous-success read and the write (with both except handlers) when it is False, and emits `run_finished` either way.
- Docstrings in `vicmap_acquire/scheduled.py` and `run_scheduled.py` describe the new rule; D-200, research Pitfall 10, RUN-03 and ROADMAP success criterion 4 are amended; WR-01 is `fixed` in `11-REVIEW-DISPOSITION.md` (open count 10).
- Tests: `LockStandDownTest` split per lock (batch-lock assertions unchanged); end-to-end prior-failed-record test with a real holder process; `ScheduledLockStandDownStateTest` with a call-level no-read/no-write pin, two deterministic holder-final-emit interleavings (failed holder, healthy holder) and the missing-config-directory write-attempt guard.
- Todo recorded for the `.batch.lock` start-up stand-down, which can still mask a prior failure (out of scope by the UAT decision).

## Task Commits

1. Task 1 (tracer): `1bf01a9` fix(11-08): a scheduled-lock stand-down writes no last-run.json
2. Task 2: `f1b48a4` test(11-08): pin that a stand-down reads and writes no state file
3. Task 3: `6531d20` docs(11-08): only the .scheduled.lock holder writes last-run.json

## Verification

- RED: before the `scheduled.py` change, `LockStandDownTest` failed 3 tests, including `test_a_scheduled_lock_stand_down_keeps_a_prior_failed_record` (the file turned into exit-0 `skipped_lock_held`); after it, all pass.
- Mutation check (never committed): setting `write_state = True` in the `RunLockHeld` branch failed 9 tests/subtests: `ScheduledLockStandDownStateTest.test_a_stand_down_reads_and_writes_no_state_file`, `...test_a_stand_down_inside_the_holders_final_emit_keeps_the_holders_failed_record`, `...test_a_stand_down_inside_a_healthy_holders_emit_keeps_the_advanced_last_success`, `LockStandDownTest.test_a_scheduled_lock_stand_down_keeps_a_prior_failed_record` (plus `test_a_held_scheduled_lock_stands_the_cycle_down` and `...with_no_previous_file_writes_nothing`) and `NoStandingTouchOnStandDownTest.test_a_scheduled_lock_stand_down_leaves_the_file_alone` (3 seeds). Restored via `git checkout`; `git diff --quiet -- vicmap_acquire/scheduled.py` succeeded.
- Plan-level: `python -m unittest tests.test_scheduled tests.test_run_scheduled tests.test_scheduled_classify_differential tests.test_scheduled_contract tests.test_scheduled_state tests.test_scheduled_config tests.test_scheduled_standing_differential tests.test_evidence` ran 506 tests, OK.
- Acceptance greps: `write_state` count 6 (>= 4); `without holding it` and `Every invocation that gets past argument parsing writes` absent; Task 3 verify command passed. No change touches `Step`, `STEPS`, `classify_step` or `_output_is_inconsistent`.
- `MidCycleLockTest` and `LockFaultTest` unchanged and green; the Task 2 commit lists only `tests/test_scheduled.py` and the todo.

## Deviations from Plan

None - plan executed exactly as written.

Minor implementation notes (not deviations): to keep the Task 1 and Task 2 commits scoped as the plan requires, the new `ScheduledLockStandDownStateTest` class (and its `contextlib` import) was withheld from the Task 1 commit and added in Task 2. `read_last_success` now runs inside the gated `try`, so an unexpected exception from it would be reported as `internal_failure` rather than propagating; it is documented to return None on every failure, so this is not reachable in practice.

## Known Stubs

None.

## Threat Flags

None. No new network endpoints, auth paths or trust-boundary file access were added; the change removes a write.

## Self-Check: PASSED

- FOUND: .planning/todos/pending/2026-12-07-batch-lock-standdown-can-mask-a-prior-failure.md
- FOUND commits: 1bf01a9, f1b48a4, 6531d20
