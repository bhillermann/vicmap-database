---
phase: 11-packaged-scheduled-run
plan: 04
subsystem: infra
tags: [scheduled-run, exit-contract, classifier, differential-oracle, contract-test, fail-closed, standing-actions]

requires:
  - phase: 11-01
    provides: classify_step/aggregate tracer, StepRun, STEPS, run_cycle, last-run.json builder, run_finished
  - phase: 09-batch
    provides: run_baseline events, exit codes and the .batch.lock failure
  - phase: 10-completion
    provides: check_baseline events, exit codes and the WR-01 unclassified-mail condition
provides:
  - "classify_step: full per-step tables (standing, skipped, killed, hard, unrecognised), standing keys and observed sets filled from a trusted closing event"
  - "aggregate(results, *, standing_invalid, escalated, state_write_failed, terminated, internal_failure): the exit-contract table; CycleVerdict.standing"
  - "run_cycle reports standing conditions in last-run.json standing_actions and in run_finished"
  - "tests/test_scheduled.py cycle tests, tests/test_scheduled_classify_differential.py independent oracle with _disagreement_counts, tests/test_scheduled_contract.py real-CLI contract tests"
affects: [11-05, 11-06, 11-07, phase-13-notifier, phase-15-resolution]

plan_head_before: d6a38093434914ff9f33feb8698d0d2768c1451f
plan_head_after: fb02667d2a481950067e3d2672ebf439c87777e2

actuals:
  tokens: 42000
  tasks: 3
  commits: 4

tech-stack:
  added: []
  patterns:
    - "Trusted-closing-event rule: records are read, and standing/observed filled, only when the closing line is present once and agrees with the return code, the printed records and the per-status counts"
    - "Oracle works from a scenario world (what a child does) and its own literal tables, importing only classify_step, aggregate and StepRun from the module under test"
    - "Contract test feeds the real CLIs' captured output through scheduled.parse_event_line, exactly as the production runner retains events"

key-files:
  created:
    - tests/test_scheduled.py
    - tests/test_scheduled_classify_differential.py
    - tests/test_scheduled_contract.py
  modified:
    - vicmap_acquire/scheduled.py

key-decisions:
  - "A hard step still lists the standing conditions its trusted closing event showed, so a held order beside a waiting order never makes the waiting order's clock disappear (11-06 resets only keys a completed observation did not list)"
  - "When a closing line is untrustworthy (count, record or exit disagreement) no record is read: only stderr failure reasons and step_output_unrecognised cross"
  - "Exit 1 is explained by a trusted completion check's own records (incomplete order, unclassified mail, no orders); for every other step a non-zero exit needs a failure line or a hard record, otherwise it is step_output_unrecognised"
  - "A return code outside {0, 1} with a closing event is a disagreement (step_output_unrecognised), not just a hard exit"
  - "aggregate for terminated returns killed/143 with the failing results' codes, flag codes and step_killed; a killed result without the terminated flag is a plain failure"
  - "The oracle derives aggregate expectations from its own per-step expectations and builds escalated keys from the real classifier's StandingKey type, so a classifier mutant cannot crash the harness"

patterns-established:
  - "Mutants run from an uncommitted scratch script that edits the module source text and feeds the exec'd module to _disagreement_counts"

requirements-completed: [RUN-01, RUN-02, RUN-04, RET-03]

coverage:
  - id: D1
    description: "Standing exits 0 and advances last_success: an expired order awaiting a zip (one entry even when batch and completion both see it) and unclassified mail"
    requirement: "RUN-02"
    verification:
      - kind: unit
        ref: "tests/test_scheduled.py#StandingExitTest, UnclassifiedMailStandingTest"
        status: pass
      - kind: integration
        ref: "tests/test_scheduled_contract.py#BatchContractTest, CompletionContractTest"
        status: pass
    human_judgment: false
  - id: D2
    description: "Held for review, disk-space skip, failed orders, kept drop file, any stderr failure at exit 0, any other incomplete order, unknown or unparseable output and zero in-scope orders are hard failures (exit 1); a standing condition never masks one"
    requirement: "RUN-02"
    verification:
      - kind: unit
        ref: "tests/test_scheduled.py#StaysHardTest, UnrecognisedTest, HardFailureTest, KillWithoutFlagTest"
        status: pass
    human_judgment: false
  - id: D3
    description: "A step that finds only batch_lock_held is skipped: later steps run, exit 0 as completed_with_skips, last_success not advanced"
    requirement: "RUN-02"
    verification:
      - kind: unit
        ref: "tests/test_scheduled.py#MidCycleLockTest"
        status: pass
      - kind: integration
        ref: "tests/test_scheduled_contract.py#PruneStagingContractTest"
        status: pass
    human_judgment: false
  - id: D4
    description: "Independent oracle agrees with classify_step and aggregate with leak 0, strand 0, other 0, and all nine mutants are caught"
    requirement: "RUN-02"
    verification:
      - kind: unit
        ref: "tests/test_scheduled_classify_differential.py"
        status: pass
    human_judgment: false
  - id: D5
    description: "RUN-01 order and continuation and RET-03 staging argv re-proven at cycle level"
    requirement: "RUN-01"
    verification:
      - kind: unit
        ref: "tests/test_scheduled.py#StepOrderTest"
        status: pass
    human_judgment: false
  - id: D6
    description: "RUN-04: child text (host, URL, extra-key failure line) is echoed but never reaches last-run.json or run_finished, through the real runner"
    requirement: "RUN-04"
    verification:
      - kind: unit
        ref: "tests/test_scheduled.py#LeakageCanaryTest"
        status: pass
    human_judgment: false
  - id: D7
    description: "The choices that are operator-confirmable but not yet confirmed (A1 skip semantics, A2 not_processed is ok, A3 cleanup failure is hard, A5 unclassified mail needs an in-scope order)"
    verification: []
    human_judgment: true
    rationale: "The plan carries these as researcher defaults rated costly (D-194); tests pin the behaviour but cannot say the operator wants it."

duration: 19min
completed: 2026-12-04
status: complete
---

# Phase 11 Plan 04: Complete Exit Contract Summary

**The scheduled cycle now exits 0 for an expired order awaiting a zip or for unclassified mail (and advances last_success), skips a step that finds only batch_lock_held (exit 0, no advance), and exits 1 for everything else including anything it cannot recognise, proven by cycle tests, an independent oracle with nine caught mutants, and the real CLIs' own output.**

## Performance

- **Duration:** 19 min
- **Started:** 2026-12-04T03:29:00Z
- **Completed:** 2026-12-04T03:48:00Z
- **Tasks:** 3
- **Files modified:** 4 (3 created, 1 modified)

## Accomplishments

- `classify_step` carries the full research F2 tables. Precedence: `terminated` flag, then a return code that is negative or 143 (a signal this process did not send), then overflow or any line that does not rebuild or belongs to another step, then the lock-skip rule, then the per-step rows. Every stderr failure is hard on every step, and `step_output_unrecognised` joins whatever else is known whenever the output contradicts itself.
- `aggregate` implements the exit-contract table with `escalated`, `standing_invalid`, `state_write_failed`, `terminated` and `internal_failure` inputs; `CycleVerdict.standing` is the union across steps de-duplicated by (code, order ID), so a waiting order seen by both the batch and the completion check is one entry. `run_cycle` writes it into `last-run.json` and `run_finished`.
- The module docstring documents every outcome with its exit code and `last_success` rule, and lists A1, A2, A3 and A5 as documented choices.
- Differential oracle (leak 0, strand 0, other 0): 2074 enumerated plus 5000 seeded fuzz step scenarios, 4704 enumerated plus 3000 seeded fuzz cycles, all rendered with the real `SuccessEvent`/`SafeFailure` constructors.
- Contract tests drive the real `run_baseline.main`, `check_baseline.main` and `prune_staging.main` in-process and classify what they print; the seven existing CLI and library files are byte-identical to `7d78f49`.
- Full suite: 2421 tests OK (about 155 s).

## Task Commits

1. **Task 1: Full classification tables, exit-contract aggregate, cycle tests** (TDD)
   - RED: `a2307a0` (test): 58 tests, 37 failing or erroring on the target behaviour
   - GREEN: `7bceecb` (feat): all 168 tests in the three affected modules pass
   - REFACTOR: none needed
2. **Task 2: Independent differential oracle with mutants** - `9f44668` (test)
3. **Task 3: Contract test, real CLI output classified** - `fb02667` (test)

**Plan metadata:** recorded by the docs commit that follows this file.

## Differential Oracle Result

`_disagreement_counts(classify_step, aggregate)` returns `{'classify': 0, 'aggregate': 0}`: **leak 0, strand 0, other 0**.

| Area | Scenarios | Verdict families drawn |
|------|-----------|------------------------|
| Step, enumerated | 2074 | failed 1983, ok 43, standing 22, skipped 13, killed 13 |
| Step, seeded fuzz (seed 20261204) | 5000 | failed 3143, ok 1612, killed 108, skipped 106, standing 31 |
| Cycle, enumerated plus fuzz | 4704 + 3000 | failed 3923, killed 2438, completed 769, standing 395, skips 179 |

## Mutants

Each mutant edits `scheduled.py` source text in an uncommitted scratch script and runs through the same cases; a mutant is caught when any disagreement count is non-zero.

| # | Mutant | classify | aggregate | Result |
|---|--------|---------:|----------:|--------|
| 1 | drop the `scan_status == "expired"` check | 108 | 10 | CAUGHT |
| 2 | `held_for_review` as standing | 127 | 2046 | CAUGHT |
| 3 | allow `order_count` 0 | 191 | 49 | CAUGHT |
| 4 | ignore a stderr failure at rc 0 | 466 | 110 | CAUGHT |
| 5 | mid-cycle lock skip advances `last_success` | 0 | 179 | CAUGHT |
| 6 | accept an rc/result mismatch (batch and completion) | 62 | 12 | CAUGHT |
| 7 | classify by return code only | 5252 | 6539 | CAUGHT |
| 8 | any `waiting_for_zip` reason counts as standing | 138 | 34 | CAUGHT |
| 9 | lock-skip rule tolerates another failure line beside `batch_lock_held` | 97 | 28 | CAUGHT |

The unmutated code scores 0 and 0. All nine mutants are caught.

## TDD Gate Compliance

`workflow.tdd_mode` is off and this is an `execute` plan, so the format-based `check tdd-red-evidence` classifier was not required and was not run.

- **Task 1:** RED `a2307a0`, GREEN `7bceecb`. RED: 58 tests ran (no load errors); 31 failed on assertions and 6 errored on the not-yet-added `aggregate` keyword arguments (`terminated`, `escalated`, `standing_invalid`, `internal_failure`). The failures were the planned behaviour: standing orders exited 1, a held batch lock failed the cycle, rc -9/143 reported only the tracer's unrecognised code, standing keys were absent. The remaining 21 tests passed at RED because they characterise tracer behaviour that stays true. **Semantic assessment:** every target test executed and failed for the intended reason; no import, collection or fixture fault.
- **Task 2:** the code under test already existed (Task 1), so the oracle passed on first run against the unmutated code by design. Its RED evidence is the mutant table above: each weakened variant fails the oracle, so a pass is not vacuous. `HarnessSensitivityTest` pins that sensitivity in the repository with two wrapper mutants.
- **Task 3** is a plain `auto` task.

## Files Created/Modified

- `vicmap_acquire/scheduled.py` - complete `classify_step`, `aggregate`, `CycleVerdict.standing`, standing reported by `run_cycle`, full exit-contract docstring
- `tests/test_scheduled.py` - 58 cycle tests over a fake runner (eleven classes from the plan plus `AggregateContractTest`)
- `tests/test_scheduled_classify_differential.py` - scenario world, real-constructor renderer, independent oracle, `_disagreement_counts`, `ImportIndependenceTest`
- `tests/test_scheduled_contract.py` - 12 tests in `BatchContractTest`, `CompletionContractTest`, `PruneStagingContractTest`

## Decisions Made

See `key-decisions` above. The plan's rows were followed as written; the judgment calls were these:

- A hard step still reports the standing conditions its trusted closing event listed. Without that, a batch that failed one order would drop the still-waiting order from `standing`, and 11-06 (which resets a key only when a completed observation did not list it) would wrongly reset its clock.
- `observed` is set only for a trusted closing event (present once, agreeing with the exit code, the printed records and the counts). A completion check with zero in-scope orders still counts as observing, as the plan states; that run is the hard `completion_no_orders` every time.
- A return code of 2 or higher, or a duplicated closing line, is a disagreement and adds `step_output_unrecognised`.

## Deviations from Plan

### Auto-fixed Issues

**1. [Rule 1 - Bug] Exit 1 is not hard in itself for a trusted completion check**
- **Found during:** Task 1 (GREEN)
- **Issue:** My first GREEN treated every non-zero return code as hard, so the very conditions the plan makes standing (an expired waiting order and unclassified mail, both exit 1 from `check_baseline`) failed the step.
- **Fix:** a trusted completion check's records explain its own exit 1; every other step still needs a failure line or hard record to explain a non-zero exit, else `step_output_unrecognised`.
- **Files modified:** `vicmap_acquire/scheduled.py`
- **Verification:** the six failing standing tests passed; the oracle independently encodes the same rule from the decision text.
- **Committed in:** `7bceecb`

**2. [Rule 1 - Bug] Test harness fault, not code: oracle key type taken from the mutant**
- **Found during:** Task 2 (mutant run)
- **Issue:** the aggregate oracle derived the standing-key class from the classifier under test, so mutant 7 (which never produces standing keys) crashed the harness instead of being counted.
- **Fix:** the key class now comes from the real classifier.
- **Files modified:** `tests/test_scheduled_classify_differential.py`
- **Committed in:** `9f44668`

---

**Total deviations:** 2 auto-fixed (both Rule 1, one in code during GREEN, one in the test harness). **Impact:** none on scope.

## Issues Encountered

- The first cycle-fuzz draw produced almost only failing cycles (5 standing of 3000), so its floor assertion failed; the generator now mixes benign scenarios 80% of the time so the non-failing rows are exercised as often as the failing ones.
- The repo's commit-msg hook limits the subject to 72 characters and the body to three one-line bullets; all four commits fit it. No `--no-verify`.

## Known Stubs

None. `aggregate` accepts `standing_invalid`, `escalated` and `terminated` before `run_cycle` passes them: 11-06 (standing.json) and 11-05 (SIGTERM) wire them, by the plan's design. Until then `run_cycle` never sets them, so `escalated` is always empty and a cycle is never `killed`.

## Threat Flags

None. No new network endpoint, auth path, file access or schema change; T-11-14 (re-validation, closing-event and count consistency, stderr always hard, oracle leak 0, nine mutants caught), T-11-15 (canary test through the real runner) and T-11-16 (contract test and `git diff` against `7d78f49`) are mitigated as planned.

## Next Phase Readiness

Ready for 11-05 (SIGTERM forwarding: `terminated` flag and `killed`/143 already in `classify_step` and `aggregate`) and 11-06 (standing.json: `standing`, `observed`, `escalated` and `standing_invalid` are the extension points; `first_seen` and `escalated` in `standing_actions` are written as `None`/`False` until then).

The plan's four flagged assumptions (A1, A2, A3, A5) are still researcher defaults, not operator-confirmed; each is one table row in `classify_step` or `aggregate` plus its oracle row.

## Self-Check: PASSED

- Files found: `vicmap_acquire/scheduled.py`, `tests/test_scheduled.py`, `tests/test_scheduled_classify_differential.py`, `tests/test_scheduled_contract.py`
- Commits found: `a2307a0`, `7bceecb`, `9f44668`, `fb02667`
- Acceptance: `HardFailureTest` OK with its 4 subtests; `tests.test_scheduled` 58 test methods; `grep -c 'class ImportIndependenceTest'` 1, `grep -c 'def _disagreement_counts'` 1; contract module 12 test methods, `grep -c 'import tests\|from tests'` 0, `parse_event_line` x3; `git diff --quiet 7d78f49 HEAD` over the existing CLIs and libraries exits 0
- Plan verification: `python -m unittest tests.test_scheduled tests.test_scheduled_classify_differential tests.test_scheduled_contract tests.test_run_scheduled` OK (172 tests); `python -m unittest discover -s tests -t .` OK (2421 tests)
