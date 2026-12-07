---
phase: 11-packaged-scheduled-run
plan: 10
subsystem: scheduled-cycle
tags: [scheduled, differential-oracle, retention, gap-closure, WR-02, G-11-2b]
status: complete

requires:
  - phase: 11-packaged-scheduled-run
    provides: classify_step(expected_closing=...) and Step.closing (plan 11-09)
provides:
  - "Wrong-request scenario flags (REQUEST_FLAGS) rendered through the real SuccessEvent constructors"
  - "The oracle's own rule that a closing line must echo the requested mode and policy"
  - "A harness mutant proving the differential notices a classifier that ignores the request"
  - "WR-02 recorded fixed; F2 research row amended"
affects: []

actuals:
  tokens: 6000
  tasks: 2
  commits: 2
plan_head_before: cf7b8e3
plan_head_after: 03226b4

tech-stack:
  added: []
  patterns:
    - "Oracle contradiction rule derived from the decision text and its own literals, not the classifier's tables"
    - "Echo-back mutant as a harness-sensitivity check"

key-files:
  created: []
  modified:
    - tests/test_scheduled_classify_differential.py
    - .planning/phases/11-packaged-scheduled-run/11-RESEARCH.md
    - .planning/phases/11-packaged-scheduled-run/11-REVIEW-DISPOSITION.md

key-decisions:
  - "Wrong-value flags are SHAPE_FLAGS, so the single-flag, pair enumeration and the fuzz pick them up with no other generator change"
  - "The oracle treats any REQUEST_FLAGS flag as a contradiction inside the closing_count == 1 block, so nothing the closing reports is read"

requirements-completed: [RUN-02]

duration: 10 min
completed: 2026-12-07
---

# Phase 11 Plan 10: The oracle models a closing that ignores the request Summary

The independent differential oracle now renders retention and staging closings with the wrong mode and each wrong policy field, expects them hard with `step_output_unrecognised`, and agrees with the real classifier (leak 0, other 0, strands 0); a classifier that echoes the child's values back is caught (G-11-2b, review WR-02, the oracle half).

## Accomplishments

- `REQUEST_FLAGS` (`wrong_mode`, `wrong_keep_superseded`, `wrong_report_days`, `wrong_run_days`, `wrong_age`) appended to `SHAPE_FLAGS`; `_valid` restricts each to its step; `_closing_event` renders the wrong values (list mode with zero deletions, keep_superseded 3, report 91, run 31, age 3600) only through the real constructors.
- `_oracle_step` sets `contradiction` for any request flag, with the rule written in the decision's words.
- `HarnessSensitivityTest.test_a_classifier_that_ignores_the_requested_mode_and_policy_is_caught` and four `test_wr02_*` anchors (list-mode retention closing, staging with another age, each retention policy field, lock stand-down still skipped).
- 11-RESEARCH.md F2 retention/staging paragraph amended; 11-REVIEW-DISPOSITION.md has WR-02 fixed, open count 9, WR-01 still fixed.

## Measurements

- Enumerated cases: 2125 (51 carry a request flag). Fuzz: 5000 cases, 134 carry a request flag; CASE_COUNT unchanged.
- Fuzz families: failed 3069, ok 1663, killed 116, skipped 112, standing 40 (thresholds unchanged: every family >= 20, failed >= 1000). Enumeration families: failed 2034, ok 43, standing 22, killed 13, skipped 13 (every family >= 10).
- Echo-back mutant: classify disagreements 110, aggregate 18 (the test asserts classify > 0). Real code: 0 and 0.

## Task Commits

1. Task 1: `793da9b` test(11-10): oracle models a closing that ignores the request
2. Task 2: `03226b4` docs(11-10): record the closing request rule and WR-02 fixed

## Deviations from Plan

None - plan executed exactly as written. The per-plan commit ledger file was absent, so `plan_head_before` is the HEAD before Task 1 (`cf7b8e3`); `commits` is 2 by `git rev-list --count cf7b8e3..HEAD`.

## Verification

- `python -m unittest tests.test_scheduled tests.test_run_scheduled tests.test_scheduled_classify_differential tests.test_scheduled_contract tests.test_scheduled_state tests.test_scheduled_config tests.test_scheduled_standing_differential tests.test_evidence`: 524 tests OK.
- `ImportIndependenceTest` passes; the file's `vicmap_acquire` imports are unchanged and no threshold was lowered. No commit touches `vicmap_acquire/`.

## Known Stubs

None.

## Threat Flags

None. T-11-33 is mitigated as planned.

## Self-Check: PASSED

- FOUND: tests/test_scheduled_classify_differential.py, 11-RESEARCH.md, 11-REVIEW-DISPOSITION.md
- FOUND commits: 793da9b, 03226b4 (ancestors of HEAD)
