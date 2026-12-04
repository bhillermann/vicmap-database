---
phase: 11-packaged-scheduled-run
verified: 2026-12-04T05:05:00Z
status: human_needed
score: 5/5 must-haves verified
covered_files:
  - ".gitignore"
  - ".planning/phases/11-packaged-scheduled-run/11-01-PLAN.md"
  - ".planning/phases/11-packaged-scheduled-run/11-01-SUMMARY.md"
  - ".planning/phases/11-packaged-scheduled-run/11-02-PLAN.md"
  - ".planning/phases/11-packaged-scheduled-run/11-02-SUMMARY.md"
  - ".planning/phases/11-packaged-scheduled-run/11-03-PLAN.md"
  - ".planning/phases/11-packaged-scheduled-run/11-03-SUMMARY.md"
  - ".planning/phases/11-packaged-scheduled-run/11-04-PLAN.md"
  - ".planning/phases/11-packaged-scheduled-run/11-04-SUMMARY.md"
  - ".planning/phases/11-packaged-scheduled-run/11-05-PLAN.md"
  - ".planning/phases/11-packaged-scheduled-run/11-05-SUMMARY.md"
  - ".planning/phases/11-packaged-scheduled-run/11-06-PLAN.md"
  - ".planning/phases/11-packaged-scheduled-run/11-06-SUMMARY.md"
  - ".planning/phases/11-packaged-scheduled-run/11-07-PLAN.md"
  - ".planning/phases/11-packaged-scheduled-run/11-07-SUMMARY.md"
  - "flake.nix"
  - "prune_artifacts.py"
  - "run_scheduled.py"
  - "tests/test_artifact_retention.py"
  - "tests/test_artifact_retention_differential.py"
  - "tests/test_evidence.py"
  - "tests/test_inventory_config.py"
  - "tests/test_packaged_smoke.py"
  - "tests/test_prune_artifacts.py"
  - "tests/test_repository_policy.py"
  - "tests/test_run_scheduled.py"
  - "tests/test_scheduled.py"
  - "tests/test_scheduled_classify_differential.py"
  - "tests/test_scheduled_config.py"
  - "tests/test_scheduled_contract.py"
  - "tests/test_scheduled_standing_differential.py"
  - "tests/test_scheduled_state.py"
  - "vicmap.toml"
  - "vicmap_acquire/artifact_retention.py"
  - "vicmap_acquire/config.py"
  - "vicmap_acquire/evidence.py"
  - "vicmap_acquire/runlock.py"
  - "vicmap_acquire/scheduled.py"
  - "vicmap_acquire/scheduled_state.py"
covered_digest: "v4:sha256:cbd7e6e89e82cc469d37dfba6ac59017203cec76d9d73c843d7406d428718e18"
behavior_unverified: 0
overrides_applied: 0
human_verification:
  - test: "Run one real scheduled cycle against the live mailbox and database, outside the dev shell, using the packaged vicmap-run-scheduled with the real credentials"
    expected: "Exit 0 (or 0 with standing actions / skips) on a healthy tree; last-run.json beside the config has outcome completed or completed_with_standing_actions and an advanced last_success; exactly one run_finished is the last stdout line; real unclassified mail and awaiting-zip orders are reported as standing, not failed"
    why_human: "Needs live O365 and PostgreSQL credentials and a real mailbox; the contract tests classify real CLI main() output in-process with fake runtimes, so classification against live data is unproven. Not run here per the environment rule against running run_scheduled with live credentials"
  - test: "Decide the disposition of review warnings WR-01 and WR-02 before Phase 12/13 builds on last-run.json"
    expected: "Either fix (WR-01: a lock stand-down must not rewrite last-run.json; WR-02: classifier cross-checks closing-event mode and policy values against the requested argv) or record as deferred with reason"
    why_human: "Both are advisory and neither falsifies a must-have truth, but WR-01 lets an exit-0 skipped_lock_held record replace a prior failed record, which Phase 13 monitoring may read; accepting that is a product decision"
---

# Phase 11: Packaged Scheduled Run Verification Report

**Phase Goal:** The operator can run one packaged command that performs a complete unattended cycle (artifact and report retention, batch, completion check, staging prune) from any directory outside the dev shell, and gets a correct exit status and a machine-readable outcome.
**Verified:** 2026-12-04T05:05:00Z
**Status:** human_needed
**Re-verification:** No, initial verification

## Goal Achievement

Every roadmap success criterion is met in the codebase and was re-checked here by running the code, not by reading SUMMARY.md. The only reason the status is not `passed` is that a real credentialed run cannot be executed in this environment, plus an open decision on two advisory review warnings.

### Observable Truths (ROADMAP success criteria)

| # | Truth | Status | Evidence |
|---|-------|--------|----------|
| 1 | From a non-repo directory under `env -i`, every packaged CLI starts with GDAL on PATH and `PROJ_DATA` including the vendored ICSM grid; dev shell and package share one Python environment | VERIFIED | `nix build .#default` (git flake) gave `/nix/store/l1w2d8bn...-vicmap-database-0.3.0` with 12 `vicmap-*` wrappers plus `vicmap-python`. From `$scratch/emp` under `env -i`, all 12 `--help` exit 0. `vicmap-python` imports pyogrio, pyproj, psycopg, O365, html5lib; `PROJ_DATA` is `...-proj-data-with-icsm-grid`; `ogrinfo --version` printed GDAL 3.13.2. `flake.nix` binds `pythonEnv` once and `devShells.default` and every wrapper reference it. `tests.test_packaged_smoke`: 12 tests OK (includes `nix eval` identity of dev shell and package env, grid and proj.db in one dir, PATH precedence, PYTHONPATH not shadowing) |
| 2 | `run_scheduled` runs retention, batch (incl. drop folder), completion, staging prune in order; a hard-failed step does not stop later steps and the exit is non-zero | VERIFIED | `scheduled.STEPS` is the single ordered table (retention `prune_artifacts.py --yes`, batch `run_baseline.py`, completion `check_baseline.py`, staging_prune `prune_staging.py --older-than <N>d --yes`). `_execute` loops all steps unless `control.terminated`; `_run_step` converts a start fault into a failed result, never a break. `tests.test_scheduled.HardFailureTest` and `tests.test_run_scheduled` (real subprocess runner, stub step scripts) pass. Run on `vicmap.toml` with an empty environment: exit 1, `preflight_failed`, four steps `not_run` |
| 3 | An awaiting-operator-zip order and a `batch_lock_held` overlap follow a documented exit contract (not hard failures); an injected hard failure in any step exits non-zero | VERIFIED | Contract table in `scheduled.py` docstring and `aggregate()` (standing -> exit 0 `completed_with_standing_actions`, `last_success` advances; lock-held step -> `completed_with_skips`, exit 0, `last_success` unchanged; anything unrecognised or alongside a hard condition -> exit 1). `classify_step` fails closed (every event rebuilt through its own constructor and compared). 25 + 98 + 84 tests incl. an independent differential classifier oracle (`ImportIndependenceTest`) and `test_scheduled_contract` driving real `run_baseline/check_baseline/prune_staging main()` output; all pass |
| 4 | Every run leaves an atomic `last-run.json` (closed codes, validated order IDs, `last_success` for staleness) and exactly one closed-vocabulary `run_finished` event with no secrets, hosts, paths, URLs or mail metadata | VERIFIED | Observed live in this run: `$scratch/cfg/last-run.json` is canonical JSON (sorted keys, schema_version 1, steps in STEPS order, `last_success: null`) and stdout ended with exactly one `run_finished` line. Atomic write via same-dir temp, fsync, rename, dir fsync in `scheduled_state` (59 tests). Canary tests assert child host/URL/extra-key text never reaches either output. `.gitignore` carries `last-run.json`, `standing.json`, `.scheduled.lock` and temp names, pinned by `git check-ignore` in `test_repository_policy` |
| 5 | Retention keeps last N superseded zips (default 2), deletes only strictly named `superseded-<ts>` dirs holding exactly zip+sidecar, never live `Order_*.zip`, never through a symlink, under the run lock, with dry run; deletes report dirs older than N days (90); staging pruned older than N days (14) | VERIFIED | Independent scratch run of `prune_artifacts.py` on a fresh tree (4 superseded dirs for one order, a 200-day and a 10-day report, a bad `superseded-notatimestamp`, a live zip+sidecar): dry run listed `would_delete` for the 2 oldest superseded and the 200-day report and changed nothing; `--yes` deleted exactly those 3, kept the 2 newest, the 10-day report and the live `Order_*.zip`/sidecar, reported the bad name as an anomaly and exited 1 with `retention_anomaly`. Lock taken via `runlock.acquire_run_lock(run_root)` for scan and delete; `O_NOFOLLOW` descriptor deletes; 110 + 32 retention tests incl. independent oracle with zero leak. `vicmap.toml [scheduled]` ships `keep_superseded=2`, `report_retention_days=90`, `staging_retention_days=14`, `run_retention_days=14`, `standing_escalation_days=14`; staging step argv passes `--older-than 14d --yes` while `prune_staging.py` still requires `--older-than` (no hand-run default) |

**Score:** 5/5 roadmap success criteria verified. Plan-level truths were checked as well: standing clocks and escalation (`advance_standing`, malformed `standing.json` is `standing_state_invalid` and left byte-identical), SIGTERM forwarding with `killed`/143 (in-process SIGTERM test passes), runs/ retention with the D-216 keep-latest-proof rule, preflight, and carry-forward of `last_success`.

### Required Artifacts

| Artifact | Expected | Status | Details |
|----------|----------|--------|---------|
| `run_scheduled.py` | Thin CLI, required `--config` | VERIFIED | Exits 2 with no `--config`; calls `run_cycle` inside `terminate_on_sigterm` |
| `vicmap_acquire/scheduled.py` | STEPS, runner, classify_step, aggregate, standing clock, run_cycle | VERIFIED | 1512 lines, substantive, wired from `run_scheduled.py` |
| `vicmap_acquire/scheduled_state.py` | last-run.json and standing.json builders, atomic writers, readers | VERIFIED | Used by `run_cycle`/`_conclude` |
| `vicmap_acquire/artifact_retention.py` | Parser, planners, guarded deleters for superseded, reports, runs | VERIFIED | Wired from `prune_artifacts.py`; behaviour observed |
| `prune_artifacts.py` | Retention CLI, dry run default, `--yes`, under `.batch.lock` | VERIFIED | Behaviour observed on scratch tree |
| `vicmap_acquire/runlock.py` | `lock_file_name` parameter | VERIFIED | Used for `.scheduled.lock` |
| `vicmap_acquire/config.py` / `vicmap.toml` | `load_scheduled_config`, `[scheduled]` defaults | VERIFIED | Defaults match D-211; 16 config tests plus loader-regression pins |
| `vicmap_acquire/evidence.py` | `run_finished`, retention events, closed sets | VERIFIED | Rebuilt/compared by classifier |
| `flake.nix` | One `pythonEnv`, `packages.default`, one wrapper per CLI | VERIFIED | Built and exercised under `env -i` |
| Test files (11) | Unit, differential-oracle, contract, smoke | VERIFIED | 733 tests across the 13 phase modules run here: OK (40 s). Orchestrator's full suite: 2605 OK |

### Key Link Verification

| From | To | Via | Status |
|------|----|-----|--------|
| `run_scheduled.py` | `scheduled.run_cycle` | `main()` call | WIRED |
| `scheduled.run_cycle` | `scheduled_state.write_last_run` / `write_standing` | `_conclude`, `_advance_standing_files` | WIRED |
| `scheduled` | `evidence.SuccessEvent.run_finished` | `_emit_run_finished` | WIRED |
| `scheduled` | `runlock.acquire_run_lock(lock_file_name=...)` | `.scheduled.lock` and `.batch.lock` probe | WIRED |
| `scheduled.STEPS` | `prune_artifacts.py` | step table row | WIRED (script exists, runs from the package) |
| `prune_artifacts.py` | `plan_superseded/plan_reports/plan_runs` + `delete_*` | `_run` / `_delete` | WIRED |
| `flake.nix` packages.default | devShell | shared `pythonEnv` binding | WIRED |
| wrapper | children | `sys.executable <sibling>.py` from `lib/vicmap-database` | WIRED (smoke test) |

### Data-Flow Trace (Level 4)

| Artifact | Data | Source | Real data | Status |
|----------|------|--------|-----------|--------|
| `last-run.json` steps/codes | `StepResult` per step | `classify_step` over rebuilt child events and return code | Yes | FLOWING |
| `run_finished` | `CycleVerdict` | `aggregate` over step results | Yes | FLOWING |
| `last_success` | previous file plus `finished_at` when healthy | `scheduled_state.read_last_success` | Yes | FLOWING |
| retention candidates | filesystem listing under artifacts/, reports/, runs/ | real `os.scandir`/`lstat` | Yes (observed) | FLOWING |

### Behavioral Spot-Checks

| Behavior | Command | Result | Status |
|----------|---------|--------|--------|
| `--config` required | `env -i python run_scheduled.py` | exit 2, usage | PASS |
| Preflight failure path writes state and one event | `env -i python run_scheduled.py --config <tmp>/vicmap.toml` | exit 1, `secrets_missing`, `last-run.json` written, one `run_finished` | PASS |
| Packaged CLIs outside dev shell | `env -i vicmap-<each> --help` from an empty dir | 12/12 exit 0 | PASS |
| Packaged GDAL / PROJ | `env -i vicmap-python ...ogrinfo --version` | GDAL 3.13.2, PROJ_DATA = merged dir | PASS |
| Packaged scheduled run | `env -i vicmap-run-scheduled --config <tmp>/vicmap.toml` | exit 1 `preflight_failed` | PASS |
| Retention dry run vs `--yes` | scratch tree as above | exactly the 3 expected deletions; live zip and anomaly untouched | PASS |
| Strict timestamp parser equivalence (M6a/R4) | 1.5 M random regex-matching names, strptime then round trip | 1,101,462 accepted, 0 non-canonical | PASS |
| Phase unit suites | `python -m unittest` on 13 phase modules | 733 tests OK | PASS |

### Probe Execution

SKIPPED: no `scripts/*/tests/probe-*.sh` probes are declared by the phase plans.

### Requirements Coverage

| Requirement | Source Plan(s) | Description | Status | Evidence |
|-------------|----------------|-------------|--------|----------|
| PKG-01 | 11-07 | Packaged CLIs outside dev shell, any cwd, GDAL and PROJ_DATA | SATISFIED | Built and run under `env -i` |
| PKG-02 | 11-07 | Dev shell and package share one Python env | SATISFIED | single `pythonEnv`, smoke-test `nix eval` identity |
| RUN-01 | 11-01, 11-04, 11-06 | Ordered steps, later steps run after failure | SATISFIED | STEPS table, `_execute` loop |
| RUN-02 | 11-01, 11-04, 11-06 | Non-zero on hard failure, documented exit contract | SATISFIED | `aggregate`, `classify_step`, oracle |
| RUN-03 | 11-01, 11-02, 11-06 | Atomic `last-run.json`, closed codes, `last_success` | SATISFIED | observed file, 59 state tests |
| RUN-04 | 11-01, 11-04, 11-06 | One closed-vocabulary `run_finished` | SATISFIED | observed single line, canary tests |
| RET-01 | 11-02, 11-03 | Keep last N superseded zips, strict deletion rules | SATISFIED | observed, oracle |
| RET-02 | 11-02, 11-03 | Report dirs older than N days | SATISFIED | observed (200-day deleted, 10-day kept) |
| RET-03 | 11-01, 11-02, 11-04 | Staging pruned older than N days (14), scheduled only | SATISFIED | `STEPS` argv, `[scheduled]` default, `prune_staging` unchanged |
| RET-04 | 11-05 | runs/ retention (D-214, D-216) | SATISFIED | `plan_runs`/`delete_run_directory`, defined in REQUIREMENTS.md with traceability row, ROADMAP line lists RET-04 |

All 10 IDs are claimed by at least one plan and defined in REQUIREMENTS.md with `Phase 11` traceability marked Complete. REQUIREMENTS.md maps no further Phase 11 IDs (PKG-03 and RUN-05 belong to Phase 12), so there are no orphans.

### Anti-Patterns Found

| File | Line | Pattern | Severity | Impact |
|------|------|---------|----------|--------|
| `vicmap_acquire/scheduled.py` | 1383-1384, 1453-1477 | WR-01: a stand-down by `.scheduled.lock` or `.batch.lock` rewrites `last-run.json` as `skipped_lock_held` (exit 0). Reproduced here: a prior `failed` record is replaced. `last_success` is carried forward, so staleness monitoring still works and the journal keeps the earlier `run_finished` | WARNING | Masks the last real outcome in the file until the holder finishes; narrow lost-update window on `last_success`. Documented design (D-200, Pitfall 10), does not falsify a truth |
| `vicmap_acquire/scheduled.py` | 619-660, 797-805 | WR-02: closing-event `mode` and policy fields (`mode`, `keep_superseded`, `older_than_seconds`, ...) are not cross-checked against the argv the cycle sent | WARNING | Defence in depth only; the argv is pinned in the STEPS table and by tests, so today a list-mode closing line cannot occur from a correct step |
| `prune_artifacts.py` | 226-234 | WR-03: an `OSError` while planning becomes generic `internal_failure` | WARNING | Still a hard failure with exit 1; only diagnosability is lost |
| `vicmap_acquire/artifact_retention.py` | 433-438 | WR-04: interrupted `delete_superseded` can leave a half-emptied dir that is then a permanent anomaly | WARNING | Fails loudly (D-215 by design); needs manual tidy |
| `prune_staging.py` | 9 | Docstring still says "It is never run automatically" although the scheduled run now runs it | INFO | Stale text only |
| other | - | IN-01..IN-07 from 11-REVIEW.md, all open | INFO | None blocks a truth |

No `TBD`/`FIXME`/`XXX` debt markers were introduced in the phase's changed files (review reports 0 critical).

Mutant judgement: M6a (11-03) and R4 (11-05) survived as equivalent. Accepted. The exact-width regex leaves `strptime` no slack, so every regex-passing name that parses is already canonical. I re-measured this independently (1.5 M random regex-matching names, 1,101,462 parsed, 0 non-canonical), and the dangerous variants M6c and R4c (lenient parser) are caught. The round trip remains as defence in depth.

### Human Verification Required

#### 1. Live credentialed scheduled cycle

**Test:** From a non-repo directory, run the packaged `vicmap-run-scheduled --config <real vicmap.toml>` with the real O365 and database credentials (outside the dev shell).
**Expected:** Exit 0 on a healthy tree; `last-run.json` shows `completed` or `completed_with_standing_actions` with an advanced `last_success`; exactly one `run_finished` last on stdout; real awaiting-zip orders and unclassified mail appear as standing, not failures.
**Why human:** Needs live credentials, a real mailbox and the database; classification against live output is covered only by in-process contract tests with fake runtimes.

#### 2. Disposition of review warnings WR-01 / WR-02

**Test:** Triage 11-REVIEW-DISPOSITION.md rows WR-01 and WR-02 (currently `open`).
**Expected:** Fix, or mark `deferred` with a reason, before Phase 13 reads `last-run.json`.
**Why human:** A product decision on whether a stand-down may overwrite a prior failed record and whether closing-event mode is worth cross-checking.

### Gaps Summary

No gaps. All five roadmap success criteria and all ten requirement IDs are met in the code and were exercised here (733 phase tests, a built and run package under `env -i`, and an independent retention run on a scratch tree). The two judgment-tier prohibitions (no test spawns real step scripts with ambient credentials; no `path:` flake reference) hold: tests inject stub scripts and a fake environ, and the smoke test builds `.#default`. Review warnings WR-01 and WR-02 were weighed against "correct exit status and machine-readable outcome": each run's own exit code and `run_finished` remain correct, so neither undermines a must-have, but both are flagged for human triage. Status is `human_needed` because the live credentialed run cannot be performed here.

---

_Verified: 2026-12-04T05:05:00Z_
_Verifier: Claude (gsd-verifier)_
