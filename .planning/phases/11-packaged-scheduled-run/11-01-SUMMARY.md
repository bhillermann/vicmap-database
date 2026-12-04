---
phase: 11-packaged-scheduled-run
plan: 01
subsystem: infra
tags: [scheduled-run, subprocess, flock, last-run-json, closed-vocabulary, fail-closed]

requires:
  - phase: 09-batch
    provides: run_baseline.py batch events (batch_order_recorded, batch_run_finished), runlock .batch.lock, load_batch_config
  - phase: 10-completion
    provides: check_baseline.py completion events and exit contract
provides:
  - "run_scheduled.py --config <path>: one command running retention, batch, completion, staging_prune from one STEPS table"
  - "vicmap_acquire/scheduled.py: STEPS, popen_runner with live echo and allowlisted parse, fail-closed classify_step, aggregate, preflight, run_cycle"
  - "vicmap_acquire/scheduled_state.py: last-run.json schema-version-1 builder, atomic writer, tolerant read_last_success"
  - "[scheduled] config section: ScheduledConfig and load_scheduled_config, tolerated by every loader"
  - "SuccessEvent.run_finished and SuccessEvent.artifact_retention_finished plus the Phase 11 closed sets"
  - "runlock.acquire_run_lock(run_root, *, lock_file_name=...) and the .scheduled.lock cycle lock"
affects: [11-02, 11-03, 11-04, 11-05, 11-06, 11-07, phase-12-wrapper, phase-13-notifier]

plan_head_before: 060877928c738ca9e828e730fa6158b3b8dd5fd2
plan_head_after: 7d1e4a012e91a86d21a3e845e585822defde41c6

actuals:
  tokens: 32000
  tasks: 2
  commits: 3

tech-stack:
  added: []
  patterns:
    - "Orchestrator-as-subprocess-runner: existing CLIs untouched, classified only from re-validated closed-vocabulary events"
    - "Rebuild-and-compare: every retained child event is rebuilt through its own SuccessEvent/SafeFailure constructor and must equal the parsed object"
    - "Injected seams (environ, clock, runner, steps, script_dir) so tests never spawn the real steps with live credentials"

key-files:
  created:
    - run_scheduled.py
    - vicmap_acquire/scheduled.py
    - vicmap_acquire/scheduled_state.py
    - tests/test_run_scheduled.py
    - tests/test_scheduled_state.py
  modified:
    - vicmap_acquire/config.py
    - vicmap_acquire/evidence.py
    - vicmap_acquire/runlock.py

key-decisions:
  - "Classification fails closed: unknown event shape, wrong-step event, duplicate or missing closing event, count or return-code disagreement, overflow or a non-rebuildable line all give step_output_unrecognised (D-195)"
  - "last-run.json is mode 0o644 (research A7) and carries only closed codes, validated order IDs, UTC timestamps and the report directory name (D-208, D-209)"
  - "A stand-down or early failure still writes last-run.json with all four steps not_run and carries the previous last_success forward; a corrupt previous file reads as null (D-200, D-204)"
  - "preflight imports read_mailbox lazily at call time so scheduled.py stays light to import and never names the staging or publish modules"
  - "A config directory that does not exist is a preflight failure before any lock is taken, because acquire_run_lock would otherwise mkdir a mistyped path"

patterns-established:
  - "STEPS table: reorder or add a step in one line; argv is [sys.executable, script_dir/script, --config, path as given, ...]"
  - "Atomic state write: same-directory temp, fchmod, fsync, os.replace, directory fsync, temp unlinked on any failure including KeyboardInterrupt"

requirements-completed: [RUN-01, RUN-02, RUN-03, RUN-04, RET-03]

coverage:
  - id: D1
    description: "run_scheduled.py runs the four steps from one STEPS table in order with exact argv, continues after a failing step and exits 1"
    requirement: "RUN-01"
    verification:
      - kind: integration
        ref: "tests/test_run_scheduled.py#TracerEndToEndTest, FailureStillRunsLaterStepsTest"
        status: pass
    human_judgment: false
  - id: D2
    description: "Fail-closed classification from re-validated events and return codes; lock stand-down exits 0, preflight and lock faults exit 1"
    requirement: "RUN-02"
    verification:
      - kind: integration
        ref: "tests/test_run_scheduled.py#UnrecognisedOutputTest, LockStandDownTest, LockFaultTest, PreflightTest"
        status: pass
    human_judgment: false
  - id: D3
    description: "last-run.json schema version 1 written atomically, latest run only, last_success carry-forward"
    requirement: "RUN-03"
    verification:
      - kind: unit
        ref: "tests/test_scheduled_state.py; tests/test_run_scheduled.py#LastSuccessCarryForwardTest"
        status: pass
    human_judgment: false
  - id: D4
    description: "Exactly one closed-vocabulary run_finished as the last stdout line on every path"
    requirement: "RUN-04"
    verification:
      - kind: unit
        ref: "tests/test_run_scheduled.py#RunFinishedEventTest, TracerEndToEndTest"
        status: pass
    human_judgment: false
  - id: D5
    description: "The scheduled staging_prune step passes --older-than <staging_retention_days>d --yes explicitly while prune_staging.py keeps no default age"
    requirement: "RET-03"
    verification:
      - kind: unit
        ref: "tests/test_run_scheduled.py#StepTableTest"
        status: pass
    human_judgment: false
  - id: D6
    description: "Tests never spawn the real step scripts with the ambient credentials (prohibition: judgment-verified)"
    verification: []
    human_judgment: true
    rationale: "A negative property over every test in the module; the tests inject stub script_dir and a fake environ, but no test can assert that a future test will not omit them."

duration: 12min
completed: 2026-12-04
status: complete
---

# Phase 11 Plan 01: Scheduled Cycle Tracer and Guards Summary

**One `run_scheduled.py --config <path>` runs retention, batch, completion and staging_prune as live-echoed subprocesses from a single STEPS table, classifies each from re-validated closed-vocabulary events (fail closed), holds `.scheduled.lock`, probes `.batch.lock`, preflights config and secrets, writes an atomic schema-version-1 `last-run.json` with `last_success` carry-forward, and emits exactly one `run_finished` line.**

## Performance

- **Duration:** 12 min
- **Started:** 2026-12-04T02:45:16Z
- **Completed:** 2026-12-04T02:57:00Z
- **Tasks:** 2
- **Files modified:** 8 (5 created, 3 modified)

## Accomplishments

- The tracer proves the whole path through real subprocesses with stub step scripts: argv, order, live echo, classification, state file and the closing event. Healthy runs exit 0 with outcome `completed`; a failing step exits 1 while every later step still runs.
- Fail-closed classification: a child's lines are believed only if they rebuild through their own `SuccessEvent`/`SafeFailure` constructor into exactly the parsed object, belong to that step, appear the right number of times and agree with the return code. Child free text never reaches `run_finished` or `last-run.json` (a marker-string test pins this).
- Cycle guards: `.scheduled.lock` (symlink refused, `scheduled_lock_unavailable`), start-up `.batch.lock` probe (stand-down exit 0), preflight over every config section plus five secret env vars (presence only, canary test over stdout, stderr and `last-run.json`), and `last_success` carry-forward with a corrupt previous file reading as null.
- Full suite: 2182 tests OK (2072 at HEAD plus 110 new); the existing CLIs and batch/completion libraries are byte-untouched since 7d78f49.

## Task Commits

1. **Task 1: Tracer, one scheduled cycle end to end** - `cca1eb8` (feat)
2. **Task 2: Cycle guards** (TDD)
   - RED: `64a624f` (test) - 46 target tests failing or erroring
   - GREEN: `7d1e4a0` (feat) - all passing, full suite OK
   - REFACTOR: none needed

**Plan metadata:** recorded by the docs commit that follows this file.

## TDD Gate Compliance

Task 2 carried `tdd="true"` inside an `execute` plan with `workflow.tdd_mode` false, so the format-based `gsd_run check tdd-red-evidence` classifier was not required and was not run.

- **RED:** `64a624f` added 98 tests across `tests/test_run_scheduled.py` and `tests/test_scheduled_state.py` (plus the existing runlock suite). Against the Task 1 code, 14 failed on assertions and 8 errored in `test_run_scheduled` (a held lock still ran the steps, a missing secret still exited 0, a failing run still nulled `last_success`, `lock_file_name` and `REQUIRED_SECRET_ENV_VARS` absent), and 24 `ReadLastSuccessTest` cases errored with `AttributeError` on the not-yet-written `read_last_success`.
- **Semantic assessment:** every failing target test executed and failed on the planned behaviour. A first RED attempt had `tests/test_scheduled_state.py` importing `read_last_success` at module level, which is a load failure (`unittest.loader._FailedTest`), not RED; it was fixed before the RED commit by referencing the symbol at call time. The tests in `BuildLastRunTest`, `WriteLastRunTest`, `KeySetPinTest` and the stub-cycle regressions passed at RED because they characterise Task 1 code, not new behaviour.
- **GREEN:** `7d1e4a0`.

## Files Created/Modified

- `run_scheduled.py` - thin CLI: required `--config`, injected seams, `main() -> exit code`
- `vicmap_acquire/scheduled.py` - STEPS, `popen_runner`, `parse_event_line`, `classify_step`, `aggregate`, `preflight`, `run_cycle`
- `vicmap_acquire/scheduled_state.py` - `build_last_run`, `write_last_run`, `read_last_success`, the three pinned key sets
- `vicmap_acquire/config.py` - `ScheduledConfig`, `load_scheduled_config`, `scheduled` in `_OPTIONAL_SECTIONS`
- `vicmap_acquire/evidence.py` - `run_finished`, `artifact_retention_finished`, Phase 11 closed sets, `_sorted_unique`
- `vicmap_acquire/runlock.py` - keyword-only `lock_file_name`, docstring for the second lock
- `tests/test_run_scheduled.py`, `tests/test_scheduled_state.py` - 110 new tests

## Decisions Made

See `key-decisions` above. All plan decisions (D-191 to D-213, research A7 and A8) were followed as written; the choices listed are the judgment calls the plan left to execution.

## Deviations from Plan

### Auto-fixed Issues

**1. [Rule 2 - Missing critical functionality] Reject a nonexistent config directory before locking**
- **Found during:** Task 2
- **Issue:** `acquire_run_lock` does `mkdir(parents=True)`, so a mistyped `--config` path would have created directories to hold `.scheduled.lock`.
- **Fix:** `run_cycle` treats a config root that is not a directory as `preflight_failed` / `config_invalid` before taking any lock; the state write then fails and is reported as `state_write_failed`.
- **Files modified:** `vicmap_acquire/scheduled.py`
- **Commit:** `7d1e4a0`

**2. [Rule 2 - Missing critical functionality] Extra fail-closed hardening in the allowlisted parse**
- **Found during:** Task 1
- **Issue:** The plan's parse rules left three gaps against T-11-02: a duplicate JSON key could make the echoed line differ from the retained object; the tail of an over-long line could itself parse as an event; an event legitimate for one step could be printed by another.
- **Fix:** `parse_event_line` rejects duplicate keys; `_pump` never parses the continuation chunk of an over-long line; `classify_step` accepts only each step's own closing and per-order events.
- **Files modified:** `vicmap_acquire/scheduled.py`
- **Commit:** `cca1eb8`

**3. [Rule 1 - Bug] Task 1 test expectation updated for the persistent lock file**
- **Found during:** Task 2
- **Issue:** `test_only_the_latest_run_is_kept` listed only `last-run.json` and `vicmap.toml`; Task 2's `.scheduled.lock` (0o600, left on disk by design) is a third file.
- **Fix:** expected list now includes `.scheduled.lock`; the test still proves no history or per-run file is written.
- **Files modified:** `tests/test_run_scheduled.py`
- **Commit:** `7d1e4a0`

**Total deviations:** 3 auto-fixed (2 Rule 2, 1 Rule 1). **Impact:** none on scope; two harden the planned fail-closed and lock behaviour, one is a test expectation.

## Issues Encountered

- The repo's commit-msg hook allows a subject of at most 72 characters and a body of at most 3 one-line bullets; two commit attempts were rejected and re-issued shorter. No `--no-verify` was used.

## Known Stubs

None. `prune_artifacts.py` (the retention step's script) does not exist yet by design: 11-03 emits it. Until then the real `STEPS` retention row would fail to start and be reported as `internal_failure`; every test uses stub scripts. This is the plan's stated dependency, not a stub in this plan's code.

## Threat Flags

None. All new surface (`.scheduled.lock`, `last-run.json` at mode 0o644, child process spawning, environment presence check) is in the plan's threat model, T-11-01 to T-11-06.

## Next Phase Readiness

Ready for 11-02 (ship the `[scheduled]` table in `vicmap.toml`; until then `run_scheduled.py` against the repo config is a `preflight_failed` / `config_invalid`), 11-03 (`prune_artifacts.py` emitting `artifact_retention_finished`), 11-04 (refine the classification rows: standing, skipped, killed) and 11-06 (standing-action state). `classify_step`, `StepResult.standing`/`skip_codes`/`observed`, `aggregate` and the `_SCHEDULED_*` vocabulary are the extension points.

## Self-Check: PASSED

- Files found: `run_scheduled.py`, `vicmap_acquire/scheduled.py`, `vicmap_acquire/scheduled_state.py`, `tests/test_run_scheduled.py`, `tests/test_scheduled_state.py`
- Commits found: `cca1eb8`, `64a624f`, `7d1e4a0`
- Acceptance greps: `lock_file_name` x4 in `runlock.py`; `SCHEDULED_LOCK_FILE_NAME = ".scheduled.lock"` x1; `def read_last_success` x1; `def load_scheduled_config` x1; `def run_finished` x1; `def artifact_retention_finished` x1; `required=True` x1 in `run_scheduled.py`; `93 24` reason/stage totals unchanged
- Plan verification: `python -m unittest tests.test_run_scheduled tests.test_scheduled_state tests.test_runlock tests.test_evidence tests.test_inventory_config` OK; `python -m unittest discover -s tests -t .` OK (2182 tests); `git diff --quiet 7d78f49 HEAD` over the existing CLIs and batch/completion libraries exits 0
