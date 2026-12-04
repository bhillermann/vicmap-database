---
phase: 11-packaged-scheduled-run
plan: 06
subsystem: infra
tags: [scheduled-run, standing-conditions, escalation, sigterm, differential-oracle, atomic-state, fail-closed]
status: complete

requires:
  - phase: 11-01
    provides: run_cycle, last-run.json builder, atomic state writer, run_finished, popen_runner
  - phase: 11-03
    provides: prune_artifacts.py (retention step) with its anomaly and held-lock outputs
  - phase: 11-04
    provides: classify_step standing keys and observed sets, aggregate(escalated, standing_invalid, terminated)
provides:
  - "standing.json (schema 1, mode 0600, atomic) keyed by (condition code, order ID or scan), read_standing/write_standing, StandingStateInvalid"
  - "advance_standing: pure standing clock (reset only on a completed observation, strict full-precision escalation)"
  - "run_cycle wiring: escalation exits 1 with standing_action_escalated and the order ID; malformed standing.json is standing_state_invalid and never rewritten"
  - "CycleControl, terminate_on_sigterm and run_cycle(control=): SIGTERM forwarded to the running step, killed/143, state files still written"
affects: [11-05, 11-07, phase-12-scheduler, phase-13-notifier, phase-15-resolution]

plan_head_before: 9804173961a90a3dadd2a4141cd775b5a29fd2b9
plan_head_after: 8fe9ec894714d04657469a99cb1ceb0a56c5eee1

actuals:
  tokens: 33000
  tasks: 3
  commits: 6

tech-stack:
  added: []
  patterns:
    - "Independent time representation in the oracle: integer microseconds and a literal action table, never datetime/timedelta of the module under test"
    - "Per-step kill classification: the step is killed only when a stop reaches it while it is the active child (CycleControl.signalled), so a finished step keeps its own result"
    - "A mutable _CycleRecord carries everything aggregate needs beyond step results, so a verdict recomputed after a last-run write failure keeps every flag"

key-files:
  created:
    - tests/test_scheduled_standing_differential.py
  modified:
    - vicmap_acquire/scheduled_state.py
    - vicmap_acquire/scheduled.py
    - run_scheduled.py
    - tests/test_scheduled_state.py
    - tests/test_scheduled.py
    - tests/test_scheduled_contract.py
    - tests/test_run_scheduled.py
    - tests/test_scheduled_config.py

key-decisions:
  - "Escalation compares now - first_seen as a full-precision timedelta with a strict greater-than; a future first_seen is age zero; only conditions listed this run can escalate"
  - "A clock is dropped only when a step observing its code finished with its closing event and did not list it; a failed, skipped, killed or not-run observer carries it (Pitfall 4)"
  - "Any existing standing.json that is not exactly valid (including an unreadable path) is standing_state_invalid: steps still run, the file is untouched, first_seen is null (A4)"
  - "A healthy run with no conditions still writes an empty standing.json, so the file always reflects the last run that could read it"
  - "A step is killed only when the stop reached it while active (signalled); a stop between steps leaves finished steps as classified, prevents later ones, and the cycle is still killed/143"
  - "A stop that arrives while the child is being started is forwarded as soon as the process is registered, closing the window between Popen and the handler seeing it"
  - "write_standing refuses any state read_standing would refuse (for example an order literally named scan), so the cycle can never write a file it would then reject; that surfaces as internal_failure"

patterns-established:
  - "Oracle harness counts a crashing mutant as a disagreement rather than a harness fault"
  - "SIGTERM tests install a recording handler as the 'previous' handler so an un-intercepted signal fails an assertion instead of killing the test run"

requirements-completed: [RUN-01, RUN-02, RUN-03, RUN-04]

coverage:
  - id: D1
    description: "standing.json is an atomic 0600 schema-1 file keyed by (code, order ID or scan) with a strict validated reader; any content or read fault is standing_state_invalid; deleting it only restarts clocks"
    requirement: "RUN-02"
    verification:
      - kind: unit
        ref: "tests/test_scheduled_state.py#StandingStateTest"
        status: pass
      - kind: unit
        ref: "tests/test_scheduled.py#InvalidStandingFileTest, DeletedStandingFileTest"
        status: pass
    human_judgment: false
  - id: D2
    description: "A condition seen for more than standing_escalation_days fails the run with standing_action_escalated and the order ID; exactly the window is not escalated, one microsecond more is; no rounding to days; future first_seen is age zero"
    requirement: "RUN-02"
    verification:
      - kind: unit
        ref: "tests/test_scheduled.py#StandingClockTest"
        status: pass
      - kind: integration
        ref: "tests/test_scheduled_standing_differential.py#EnumeratedBoundaryTest, FuzzAgreementTest"
        status: pass
    human_judgment: false
  - id: D3
    description: "Clocks reset only on a completed observation and survive failed, skipped, killed or unrecognised observers; a reappearing condition restarts at day 0; the scan-level key is reset only by the completion check"
    requirement: "RUN-02"
    verification:
      - kind: unit
        ref: "tests/test_scheduled.py#ResetAndReappearTest, MissedObservationTest, ScanKeyTest"
        status: pass
      - kind: integration
        ref: "tests/test_scheduled_standing_differential.py#FuzzAgreementTest (3000 seeded histories, zero disagreements)"
        status: pass
    human_judgment: false
  - id: D4
    description: "last-run.json standing actions carry first_seen and escalated (null and false when standing.json is invalid); lock stand-downs and preflight failures never read or write standing.json"
    requirement: "RUN-03"
    verification:
      - kind: unit
        ref: "tests/test_scheduled.py#StandingClockTest, NoStandingTouchOnStandDownTest"
        status: pass
    human_judgment: false
  - id: D5
    description: "SIGTERM is forwarded to the running step; that step is killed, later steps not_run, standing.json and last-run.json written, exactly one run_finished with outcome killed, exit 143, last_success carried; no orphaned child"
    requirement: "RUN-01"
    verification:
      - kind: integration
        ref: "tests/test_run_scheduled.py#RealDriverSigtermTest, InProcessSigtermTest, FakeRunnerSigtermTest, OffMainThreadTest"
        status: pass
      - kind: unit
        ref: "tests/test_scheduled.py#TerminationCycleTest"
        status: pass
    human_judgment: false
  - id: D6
    description: "Exactly one run_finished is emitted on every path including standing, escalation, invalid standing state, state-write failure, internal failure and killed"
    requirement: "RUN-04"
    verification:
      - kind: unit
        ref: "tests/test_scheduled.py (cycle helpers assert exactly one trailing run_finished)"
        status: pass
    human_judgment: false
  - id: D7
    description: "The real prune_artifacts output classifies as ok for a clean tree, failed with retention_anomaly for an anomaly, and skipped for a held lock"
    requirement: "RUN-02"
    verification:
      - kind: integration
        ref: "tests/test_scheduled_contract.py#RetentionContractTest"
        status: pass
    human_judgment: false
---

# Phase 11 Plan 06: Standing escalation and SIGTERM Summary

**Standing conditions now escalate after `standing_escalation_days` from a validated, atomic `standing.json` clock proven by an independent oracle, and a SIGTERM forwards to the running step and still leaves a truthful `last-run.json`, one `run_finished` and exit 143.**

## Performance

- **Duration:** 19 min (2026-12-04T03:50:44Z to 04:09:58Z)
- **Tasks:** 3 of 3
- **Files:** 1 created, 8 modified
- **Full suite:** 2514 tests OK (2421 before this plan)

## Accomplishments

- `standing.json` (D-198): schema 1, mode 0600, canonical sorted JSON, written atomically through the same idiom as `last-run.json`, keyed by (condition code, validated order ID or the scan-level key `scan`), no new DDL. The reader accepts only that exact shape (duplicate JSON keys, NaN, extra keys, wrong version, unknown code, `scan` under an order code, a non-`scan` key under `unclassified_mail`, naive or non-UTC times, repeated keys, more than 10000 entries and oversized files are all `StandingStateInvalid`); an absent file is `{}`.
- `advance_standing` (D-197 to D-199, Pitfall 4): pure function; new keys start at `now`, listed keys keep their clock, an absent key is dropped only if a step observing its code completed and carried unchanged otherwise; escalation is `now - first_seen > timedelta(days=N)` at full precision, future first-seen is age zero, only keys listed this run can escalate.
- `run_cycle` wiring: `read_standing` after the batch-lock probe, `write_standing` after the steps and before `write_last_run`. An escalated key fails the run (`standing_action_escalated` plus the order ID, `escalated: true` in last-run.json); a malformed file fails the run (`standing_state_invalid`), steps still run, the file is byte-identical afterwards and standing actions are reported with `first_seen: null`. Stand-downs and preflight failures never touch the file. The module docstring's exit-contract table and a new standing paragraph record this.
- SIGTERM (D-203): `CycleControl` plus `terminate_on_sigterm` (installs only on the main thread, restores the previous handler); the handler sets a flag and forwards to the active child. The killed step is `killed`, later steps `not_run`, standing and last-run are written, one `run_finished` with outcome `killed`, exit 143, `last_success` carried.
- Independent oracle for the clock and a contract test classifying the real `prune_artifacts.main` output (clean tree ok, extra file `retention_anomaly`, held lock skipped).

## Task Commits

1. **Task 1: standing.json state and advance_standing** - `685c8e7` (feat), `f7e2567` (test: oracle)
2. **Task 2: standing wiring and retention contract** - `7ac8cbf` (feat), `8d1c4f2` (test: RetentionContractTest)
3. **Task 3: SIGTERM forwarding and killed outcome** - `8fe9ec8` (feat, with tests)
4. **Test follow-up for Task 2** - `4e7423f` (test: symlinked-config cycle now also writes standing.json)

## Oracle results

Seeded fuzz of 3000 histories (2 to 12 runs; windows 1, 14 and 365 days; boundaries at -1, 0 and +1 microsecond against earlier runs; 15 percent start from a seeded previous state including future clocks) plus 51 enumerated histories.

| Measure | Result |
|---------|--------|
| Missed escalation | **0** |
| Spurious escalation | 0 (baseline 0) |
| State mismatch | 0 |
| Clock mismatch | 0 |

## Mutants

Run from an uncommitted scratch script that edits the `advance_standing` source text and feeds the result to `_disagreement_counts`. The oracle test also asserts every one of the six oracle table rows is exercised more than 20 times.

| Mutant | Missed escalation | Spurious escalation | State mismatch | Caught |
|--------|-------------------|---------------------|----------------|--------|
| reset a key whenever it is absent (ignores observers) | 2769 | 4 | 8556 | yes |
| `>=` instead of `>` | 0 | 1226 | 0 | yes |
| restart first_seen on every sighting | 5792 | 0 | 10341 | yes |
| drop the scan-level key | 1684 | 0 | 10106 | yes |
| escalate on first sighting | 0 | 15210 | 0 | yes |
| round the age down to whole days | 1692 | 0 | 0 | yes |

All six caught. A seventh check for Task 3: a `request_stop` that sets the flag but does not forward the signal makes `InProcessSigtermTest` fail on its bound (the 60 second sleeper was waited out, 59.99 s against a bound of 5 s in the scratch run).

## TDD note

The plan is `type: execute` and `workflow.tdd_mode` is not enabled, so the RED/GREEN gate and `check tdd-red-evidence` do not apply. Task 3's tests were written first and run before the implementation existed: they failed on the missing `CycleControl` and `terminate_on_sigterm`, and because the tests install a recording "previous" handler the missing handler failed an assertion instead of killing the test run. Task 1's state tests and oracle were written together with the code, so no separate RED run exists for it; the six mutants above are the independent evidence that its tests bite.

## Decisions Made

See `key-decisions` in the frontmatter. The two reversible choices the plan flagged (A4: an invalid clock file fails the run but does not block the steps; the clock dates a run to its `started_at`) are implemented as written. Neither is operator-confirmed.

## Deviations from Plan

### Auto-fixed Issues

**1. [Rule 1 - Bug] Existing tests asserting the pre-escalation placeholder behaviour**
- **Found during:** Task 2
- **Issue:** Two 11-04 assertions expected `first_seen: null` in standing actions (the documented 11-06 placeholder), and `TracerEndToEndTest.test_only_the_latest_run_is_kept` listed the config-root files without `standing.json`.
- **Fix:** The standing assertions now expect the run's `started_at` as `first_seen`; the file list includes `standing.json` with a comment that it is a clock file, not a history.
- **Files modified:** tests/test_scheduled.py, tests/test_run_scheduled.py
- **Commit:** `7ac8cbf`

**2. [Rule 1 - Bug] A test outside the plan's file list enumerated the config-root files**
- **Found during:** Task 3, full-suite run
- **Issue:** `tests/test_scheduled_config.py::SymlinkedConfigCycleTest` listed exactly four files beside the symlink; the cycle now also writes `standing.json` there (and, as intended, still nothing beside the symlink target).
- **Fix:** Added `standing.json` to the expected listing and asserted it is a file beside the symlink.
- **Files modified:** tests/test_scheduled_config.py
- **Commit:** `4e7423f`

**3. [Rule 2 - Missing critical] Race between starting a child and the handler seeing it**
- **Found during:** Task 3 design
- **Issue:** A SIGTERM landing after `Popen` returned but before the cycle registered the process would set the flag but forward nothing, leaving the child to run to completion.
- **Fix:** `_run_step` checks the flag right after registering the process and forwards then; `TerminationCycleTest.test_a_stop_while_the_child_is_being_started_still_terminates_it` pins it.
- **Files modified:** vicmap_acquire/scheduled.py, tests/test_scheduled.py
- **Commit:** `8fe9ec8`

**4. [Rule 2 - Missing critical] A killed run before the first step has no step result to aggregate**
- **Found during:** Task 3
- **Issue:** `aggregate` rejects an empty result list, so a stop before step one would have raised.
- **Fix:** `_execute` returns `killed`/143 with `step_killed` directly when the stop prevented every step; `_with_state_write_failed` keeps `killed`/143 if the last-run write also fails with no steps run.
- **Files modified:** vicmap_acquire/scheduled.py
- **Commit:** `8fe9ec8`

**Total deviations:** 4 auto-fixed (2 Rule 1, 2 Rule 2). **Impact:** none on scope; the two test edits follow directly from the behaviour the plan asked for.

## Authentication Gates

None.

## Known Stubs

None. No placeholder or empty-data value reaches a report or state file.

## Threat Flags

None. The two new surfaces (the local `standing.json` and the SIGTERM handler) are exactly T-11-20, T-11-21 and T-11-22 in the plan's threat model, each with its mitigation and tests above.

## Issues Encountered

None blocking. The first scratch run of the "drop the scan-level key" mutant crashed the oracle harness (a mutant that omits a key it later indexes); the harness now counts a crashing mutant as a disagreement instead (`_compare`), and the mutant was re-expressed as ignoring scan-level sightings.

## Next Phase Readiness

- 11-05 (artifact retention, `runs/` directory kind) is independent: `RetentionContractTest` builds trees with no `runs/` run directories, so its outcome cannot change.
- 11-07 can rely on `standing.json` being a closed schema-1 file beside `last-run.json` and on `run_finished` being the last stdout line on every path including `killed`.
- Phase 12 should set `TimeoutStartSec` as the only run bound (no per-step timeout, D-203) and may send SIGTERM expecting exit 143 and a written `last-run.json`.

## Self-Check: PASSED

- Created and modified files all exist (`tests/test_scheduled_standing_differential.py` and the eight modified files).
- Commits `685c8e7`, `f7e2567`, `7ac8cbf`, `8d1c4f2`, `4e7423f` and `8fe9ec8` are ancestors of HEAD; `git rev-list --count` from the recorded base is 6.
- `grep -c 'def advance_standing'` is 1; `def read_standing|def write_standing` is 2; no import of `vicmap_acquire.scheduled` in `scheduled_state.py`; `read_standing(` and `write_standing(` each appear in `scheduled.py`; `def terminate_on_sigterm` is 1 and `terminate_on_sigterm(` in `run_scheduled.py` is 1.
- `python -m unittest tests.test_scheduled tests.test_scheduled_state tests.test_scheduled_standing_differential tests.test_run_scheduled tests.test_scheduled_contract`: 273 tests OK. Full suite `python -m unittest discover -s tests -t .`: 2514 tests OK.
- `RetentionContractTest` has 3 test methods and passes; `RealDriverSigtermTest`, `InProcessSigtermTest` and the stub-child tests assert their stub pid is gone within a bounded poll; repeated runs left no stray process.
