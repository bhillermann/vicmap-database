---
phase: 11-packaged-scheduled-run
plan: 02
subsystem: infra
tags: [config, toml, retention, gitignore, symlink, scheduled-run]

requires:
  - phase: 11-packaged-scheduled-run
    provides: ScheduledConfig and load_scheduled_config (11-01), run_scheduled.main with injected runner seam
provides:
  - "vicmap.toml ships a documented [scheduled] table (keep_superseded 2, report_retention_days 90, staging_retention_days 14, run_retention_days 14, standing_escalation_days 14), kept before [batch] so [batch] stays the last table"
  - "tests/test_scheduled_config.py: shipped values, loader regression, bounds matrix, shape, symlinked config root and a full symlinked cycle"
  - ".gitignore entries for last-run.json, standing.json, .scheduled.lock and their atomic-write temp names, proven by git check-ignore"
affects: [11-03, 11-04, 11-05, 11-06, 11-07, phase-12-settings]

plan_head_before: b573e58790bd8e767a4f6bd78339fe7d405f0897
plan_head_after: 8f0e5ca73009fe2877e7b1758a8798c5859972a0

actuals:
  tokens: 4900
  tasks: 2
  commits: 2

tech-stack:
  added: []
  patterns:
    - "Shipped-default pin: tests parse the tracked vicmap.toml and assert the exact table, so a default cannot drift silently"
    - "Table removal by text slicing so loader-regression tests compare the same file with and without a section"
    - "Recording fake runner: run_scheduled.main driven end to end with canned StepRun results built from the real evidence constructors, never starting a process"

key-files:
  created:
    - tests/test_scheduled_config.py
  modified:
    - vicmap.toml
    - tests/test_inventory_config.py
    - tests/test_repository_policy.py
    - .gitignore

key-decisions:
  - "[scheduled] sits immediately before the D-165 comment block so [batch] stays the last table and its 'uncomment the two lines at the end of this file' note stays true"
  - "The comment block in vicmap.toml names no bracketed section other than the header itself, so the existing text-replacement helpers (_without_batch_block) keep working"
  - "State-file ignore patterns are unanchored so a nested config root is covered as well as the repository root"

patterns-established:
  - "Config-root rule pinned at two levels: loaders (report_root, run_root, output_dir under the symlink's directory) and the whole cycle (state files beside the symlink, real/ untouched)"

requirements-completed: [RUN-03, RET-01, RET-02, RET-03]

coverage:
  - id: D1
    description: "vicmap.toml ships the five documented [scheduled] defaults and load_scheduled_config returns them"
    requirement: "RET-01"
    verification:
      - kind: unit
        ref: "tests/test_scheduled_config.py#ShippedScheduledConfigTest"
        status: pass
    human_judgment: false
  - id: D2
    description: "Every pre-existing loader returns an equal result with and without the [scheduled] table; a bad scheduled value stops only load_scheduled_config"
    requirement: "RET-02"
    verification:
      - kind: unit
        ref: "tests/test_scheduled_config.py#LoaderRegressionTest, ScheduledBoundsTest"
        status: pass
    human_judgment: false
  - id: D3
    description: "load_scheduled_config refuses a missing section, missing or extra key, non-table section and every out-of-bounds, bool, float or string value"
    requirement: "RET-03"
    verification:
      - kind: unit
        ref: "tests/test_scheduled_config.py#ScheduledBoundsTest, ScheduledShapeTest"
        status: pass
    human_judgment: false
  - id: D4
    description: "D-213: a symlinked vicmap.toml makes state/ the config root for the loaders and for a whole run_scheduled cycle"
    requirement: "RUN-03"
    verification:
      - kind: integration
        ref: "tests/test_scheduled_config.py#SymlinkedConfigRootTest, SymlinkedConfigCycleTest"
        status: pass
    human_judgment: false
  - id: D5
    description: "last-run.json, standing.json, .scheduled.lock and the atomic-write temp names are git-ignored"
    requirement: "RUN-03"
    verification:
      - kind: unit
        ref: "tests/test_repository_policy.py#RepositoryScheduledStateIgnoreTest"
        status: pass
    human_judgment: false

duration: 14min
completed: 2026-12-04
status: complete
---

# Phase 11 Plan 02: Shipped [scheduled] Defaults and Config-Root Pins Summary

**vicmap.toml now ships the documented `[scheduled]` table (2 / 90 / 14 / 14 / 14), every older loader is proven unchanged by it, a symlinked config is pinned end to end so `last-run.json` and `.scheduled.lock` land beside the link, and the scheduled state files are git-ignored and proven so by `git check-ignore`.**

## Performance

- **Duration:** 14 min
- **Started:** 2026-12-04T02:53:00Z
- **Completed:** 2026-12-04T03:07:00Z
- **Tasks:** 2
- **Files modified:** 5 (1 created, 4 modified)

## Accomplishments

- Until this plan, `run_scheduled.py` against the repo config was a `preflight_failed` / `config_invalid`; the shipped file now loads through `load_scheduled_config` and all five earlier loaders (equality with and without the table).
- Bounds matrix: for each of the five keys the minimum and maximum load; minimum-1, maximum+1, `true`, `false`, `1.5`, `"14"` and `-1` are `config_invalid` for `load_scheduled_config` while every other loader still loads the same file.
- D-213 pinned twice: the loaders resolve `report_root`, `run_root` and `output_dir` under the symlink's directory, and a full `run_scheduled.main` cycle through a recording fake runner writes `last-run.json`, `.scheduled.lock` and the `.batch.lock` probe under `state/` while `real/` keeps only `vicmap.toml`; every recorded argv carries `--config <path exactly as given>`.
- Full suite: 2200 tests OK (2182 after 11-01, plus 18 new).

## Task Commits

1. **Task 1: Ship the [scheduled] defaults and pin the loader contract** - `1b9422c` (feat). RED was shown by running the new tests against `git show HEAD:vicmap.toml` (61 failures, 5 errors), GREEN with the table in place.
2. **Task 2: Keep scheduled state files out of git and pin the config root end to end** - `8f0e5ca` (feat). RED: the new ignore tests failed 10/10 before `.gitignore` changed; GREEN after.

**Plan metadata:** recorded by the docs commit that follows this file.

## Files Created/Modified

- `vicmap.toml` - documented `[scheduled]` table before the `[batch]` comment block
- `tests/test_scheduled_config.py` - ShippedScheduledConfigTest, LoaderRegressionTest, ScheduledBoundsTest, ScheduledShapeTest, SymlinkedConfigRootTest, SymlinkedConfigCycleTest
- `tests/test_inventory_config.py` - "scheduled" added to the pinned shipped section list
- `tests/test_repository_policy.py` - RepositoryScheduledStateIgnoreTest (repo root and a uuid-named nested root)
- `.gitignore` - five unanchored patterns under a Phase 11 comment block

## Decisions Made

See `key-decisions` above. The plan's bounds (research A9: keep_superseded 0..100, days 1..3650, escalation 1..365) were pinned as given; they remain planner-chosen typo guards, not operator-confirmed.

## Deviations from Plan

**1. [Rule 1 - Bug in own test expectation] SymlinkedConfigCycleTest state-directory listing**
- **Found during:** Task 2
- **Issue:** the first draft expected `state/` to hold only `.scheduled.lock`, `last-run.json` and `vicmap.toml`. The start-up `.batch.lock` probe (11-01) also creates `state/runs/.batch.lock`, because the run root resolves under the config root.
- **Fix:** the test now expects `runs/` containing only `.batch.lock`, which strengthens the D-213 pin (the run root is beside the symlink too). No production code changed.
- **Files modified:** `tests/test_scheduled_config.py`
- **Commit:** `8f0e5ca`

**2. [Rule 1 - Bug in own test fixture] Healthy fake events**
- **Found during:** Task 2
- **Issue:** a zero-order `completion_check_finished` with `result="complete"` is rejected by the evidence constructor ("result disagrees with the order counts"), and fail-closed classification needs the per-order events to match the counts.
- **Fix:** the fake runner's healthy events mirror `tests/test_run_scheduled.py` (one `TRC001` order for batch and completion), still built with the real constructors.
- **Commit:** `8f0e5ca`

**Total deviations:** 2 auto-fixed (both test-fixture corrections inside this plan's own new tests). **Impact:** none on scope.

## Issues Encountered

None beyond the two fixture corrections above.

## Known Stubs

None.

## Threat Flags

None. T-11-07 (bounds matrix) and T-11-08 (`git check-ignore` proof) are mitigated as planned; no package was installed (T-11-SC).

## Next Phase Readiness

Ready for 11-03 (`prune_artifacts.py` reads `keep_superseded`, `report_retention_days`, `run_retention_days` from the shipped table). 11-03 and 11-04 tests that copy the shipped `vicmap.toml` and append `[scheduled]` only when absent will find it already present, as the plan's coupling note anticipated. Until 11-03 lands, the real `STEPS` retention row still points at a script that does not exist.

## Self-Check: PASSED

- Files found: `vicmap.toml`, `tests/test_scheduled_config.py`, `tests/test_repository_policy.py`, `tests/test_inventory_config.py`, `.gitignore`
- Commits found: `1b9422c`, `8f0e5ca`
- Acceptance: `grep -c '^\[scheduled\]' vicmap.toml` is 1; `load_scheduled_config` prints `ScheduledConfig(keep_superseded=2, report_retention_days=90, staging_retention_days=14, run_retention_days=14, standing_escalation_days=14)`; `[batch]` is the last table; each of the five state names exits 0 from `git check-ignore -q` when checked one at a time; `git status --porcelain` is clean of state files after the run
- Plan verification: `python -m unittest tests.test_scheduled_config tests.test_inventory_config tests.test_repository_policy` OK; `python -m unittest discover -s tests -t .` OK (2200 tests)
