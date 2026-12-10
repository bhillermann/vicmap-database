---
created: 2026-12-07T05:03:02.000Z
title: A .batch.lock stand-down can still mask a prior failed last-run.json
area: general
resolved: 2026-12-08
severity: minor
files:
  - vicmap_acquire/scheduled.py
---

## Problem

The start-up `.batch.lock` probe stand-down in `_execute` runs as the `.scheduled.lock`
holder, so it cannot race another scheduled cycle. It still replaces `last-run.json`
with `skipped_lock_held` and exit 0 while a hand-started `ingest_zip` or `run_baseline`
holds `.batch.lock`, so a prior failed record is hidden for that time (scenario B in
`.planning/debug/standdown-overwrites-last-run.md`).

Plan 11-08 (G-11-2a, review WR-01) fixed the `.scheduled.lock` stand-down only; the
`.batch.lock` case was left out of scope by the UAT decision.

## Solution

See Resolution.

## Resolution

Resolved 2026-12-08 by D-230 (Phase 12): the `.batch.lock` start-up stand-down leaves
`last-run.json` and `standing.json` as found. It prints its single `run_finished` line
(`skipped_lock_held`, exit 0) and writes no state file, the same rule the `.scheduled.lock`
stand-down already followed (D-200 as amended). Reason: with the RUN-05 wrapper a hand run
(`sudo vicmap-database ingest-zip ...`) can hold `.batch.lock` when the 02:00 timer fires,
and a rewritten record would hide a prior failure behind an exit-0 record.

Implemented in Phase 12 plan 12-01 Task 1 (`run_cycle` sets `write_state` False when
`_execute` returns the stand-down verdict). Tests:
`tests/test_run_scheduled.py::LockStandDownTest::test_a_batch_lock_stand_down_keeps_a_prior_failed_record`,
`test_a_held_batch_lock_at_start_up_stands_the_cycle_down`,
`test_a_batch_lock_stand_down_with_no_previous_file_writes_nothing`;
`tests/test_scheduled.py::NoStandingTouchOnStandDownTest::test_a_batch_lock_stand_down_leaves_the_file_alone`,
`ScheduledLockStandDownStateTest::test_a_batch_lock_stand_down_reads_and_writes_no_state_file` and
`test_a_batch_lock_stand_down_keeps_a_healthy_records_last_success`.
