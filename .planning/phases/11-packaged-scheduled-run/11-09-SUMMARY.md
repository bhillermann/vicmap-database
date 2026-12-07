---
phase: 11-packaged-scheduled-run
plan: 09
subsystem: scheduled-cycle
tags: [scheduled, classifier, retention, gap-closure, WR-02, G-11-2b]
status: complete

requires:
  - phase: 11-packaged-scheduled-run
    provides: classify_step, the STEPS table and _run_step (plan 11-04); the scheduled-lock stand-down (plan 11-08)
provides:
  - "Step.closing: the closing-event values a step's argv requests, beside Step.args in STEPS"
  - "classify_step(expected_closing=...) with a ValueError guard on the key set, and the mode/policy cross-check in _output_is_inconsistent"
  - "Cycle, step-table, stub end-to-end and real-CLI contract tests for every retention and staging closing field"
affects: [11-10]

actuals:
  tokens: 5000
  tasks: 2
  commits: 2
plan_head_before: 302f2fb6ae9b90a4929d56a2fb921ac3e88ef714
plan_head_after: 99a9f1e0f8cca2c2fe4b9860b4ddd93b5fe0aa61

tech-stack:
  added: []
  patterns:
    - "The request and its expectation live in one table row (argv and closing values edited together)"
    - "A caller-supplied expectation whose key set is enforced with ValueError so the cross-check cannot be skipped"
    - "Contract tests take the expectation from the production STEPS row, so the real child must echo what the real cycle asks"

key-files:
  created: []
  modified:
    - vicmap_acquire/scheduled.py
    - tests/test_scheduled.py
    - tests/test_run_scheduled.py
    - tests/test_scheduled_contract.py
    - tests/test_scheduled_classify_differential.py

key-decisions:
  - "The cross-check sits in _output_is_inconsistent directly after closing = closings[0], so a mismatch takes the existing failed + step_output_unrecognised path with no standing or anomaly read; no new reason code"
  - "classify_step validates the expectation key set against _EXPECTED_CLOSING_FIELDS right after the unknown-step guard, before the terminated check, so it holds on every path"
  - "_run_step computes step.closing(cfg) beside argv and outside the try: a broken row is a programming fault, not a failed child"
  - "Differential oracle passes its own literal _requested(step); wrong-value scenario flags are left to plan 11-10"

requirements-completed: [RUN-02, RET-01, RET-02, RET-03, RET-04]

duration: 15 min
completed: 2026-12-07
---

# Phase 11 Plan 09: Prune closing must echo the requested mode and policy Summary

A retention or staging prune closing event that does not carry the mode and policy the cycle requested (a dropped `--yes`, or a child that read other values) is now `failed` with `step_output_unrecognised`; the cycle exits 1, `last_success` does not advance and the later steps still run (G-11-2b, review WR-02, the classifier half).

## Accomplishments

- `Step` has a fourth field, `closing`, set explicitly on every `STEPS` row: retention requests mode `delete` plus the three `[scheduled]` retention values; staging_prune requests mode `drop` and `older_than_seconds = staging_retention_days * 86400`; batch and completion request `{}`.
- `classify_step` takes keyword-only `expected_closing`, raises `ValueError` unless its keys equal `_EXPECTED_CLOSING_FIELDS[step]` (empty for batch and completion), and passes it to `_output_is_inconsistent`, which compares each field against the believed closing event. `_run_step` passes `dict(step.closing(cfg))`.
- Module docstring fail-closed paragraph and the classifier docstrings describe the rule. `vicmap_acquire/evidence.py` and `tests/test_evidence.py` are untouched; no reason code was added.
- Tests: `RequestedClosingTest` (seven field mismatches, anomaly plus list mode carrying both codes, zero-candidate closings stay ok, lock-only prune steps stay skipped), `ExpectedClosingGuardTest` (missing, partial, extra, terminated, batch/completion), `StepTableTest.test_each_step_requests_its_closing_values`, a list-mode retention stub that makes `run_scheduled` exit 1, the real `prune_artifacts.main` without `--yes` classifying failed, and `prune_staging._older_than` N days equal to N * 86400 and to the production row at 1, 14, 30 and 3650.

## RED evidence (tracer, Task 1)

`python -m unittest tests.test_scheduled.RequestedClosingTest` before the `scheduled.py` change: `FAIL: test_a_retention_closing_in_list_mode_fails_the_cycle`, `AssertionError: 1 != 0` at `assertHardFailure` (the cycle completed with exit 0 on a list-mode closing). The target test executed and failed on the planned assertion, for the planned reason. After the change it passes.

## Mutation check (never committed)

With the new comparison in `_output_is_inconsistent` replaced by `if False:`, 11 tests failed: all seven `RequestedClosingTest.test_each_retention_field_is_cross_checked` (mode, keep_superseded, report_retention_days, run_retention_days) and `test_each_staging_field_is_cross_checked` (mode, older_than_seconds_short, older_than_seconds_long) subTests, `test_a_retention_closing_in_list_mode_fails_the_cycle`, `test_a_list_mode_closing_beside_an_anomaly_carries_both_codes`, `RetentionContractTest.test_a_run_without_yes_classifies_failed` and `UnrecognisedOutputTest.test_a_retention_stub_in_list_mode_fails_the_cycle`. The file was restored by `git checkout -- vicmap_acquire/scheduled.py`; `git diff --quiet -- vicmap_acquire/scheduled.py` then succeeded.

## Task Commits

1. Task 1 (tracer): `6f29f19` feat(11-09): a prune closing must echo the mode and policy asked for (scheduled.py, the RED test, and the direct callers in the contract and differential tests, kept green in the same commit)
2. Task 2: `99a9f1e` test(11-09): pin every prune closing field and the real children (three test files only)

## Deviations from Plan

None - plan executed exactly as written. Small shape choices within the plan: the retention mismatch cases are one test with a subTest per field rather than a single test with all seven, and `retention_run`/`staging_run` gained the keyword overrides the plan listed.

## Verification

- `python -m unittest tests.test_scheduled tests.test_run_scheduled tests.test_scheduled_classify_differential tests.test_scheduled_contract tests.test_scheduled_state tests.test_scheduled_config tests.test_scheduled_standing_differential tests.test_evidence`: 519 tests OK.
- `grep -c expected_closing vicmap_acquire/scheduled.py` is 6; `mode and policy` is present; `"_EXPECTED_CLOSING_FIELDS"` is in `_FORBIDDEN_NAMES`; `ImportIndependenceTest` passes with the differential's imports unchanged.
- No commit touches `run_cycle`, `_conclude`, `vicmap_acquire/evidence.py` or `tests/test_evidence.py`.

## Known Stubs

None.

## Threat Flags

None. T-11-30, T-11-31 and T-11-32 are mitigated as planned.

## Self-Check: PASSED

- FOUND: vicmap_acquire/scheduled.py, tests/test_scheduled.py, tests/test_run_scheduled.py, tests/test_scheduled_contract.py, tests/test_scheduled_classify_differential.py
- FOUND commits: 6f29f19, 99a9f1e (ancestors of HEAD)
