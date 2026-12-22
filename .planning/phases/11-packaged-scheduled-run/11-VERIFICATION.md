---
phase: 11-packaged-scheduled-run
verified: 2026-12-23T09:00:00Z
status: passed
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
  - ".planning/phases/11-packaged-scheduled-run/11-08-PLAN.md"
  - ".planning/phases/11-packaged-scheduled-run/11-08-SUMMARY.md"
  - ".planning/phases/11-packaged-scheduled-run/11-09-PLAN.md"
  - ".planning/phases/11-packaged-scheduled-run/11-09-SUMMARY.md"
  - ".planning/phases/11-packaged-scheduled-run/11-10-PLAN.md"
  - ".planning/phases/11-packaged-scheduled-run/11-10-SUMMARY.md"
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
covered_digest: "v4:sha256:41e8b84180a9d166f6473e4e22f005da97f356d6e801c2e35b6caf8772c8d90b"
behavior_unverified: 0
overrides_applied: 0
re_verification:
  previous_status: passed
  previous_score: 5/5
  gaps_closed: []
  gaps_remaining: []
  regressions: []
advisory:
  - finding: "Review WR-01 (still open in 11-REVIEW-DISPOSITION.md): on RunLockUnavailable the cycle leaves write_state True, so a process that never took .scheduled.lock reads and writes last-run.json with a failed / scheduled_lock_unavailable record (scheduled.py 1445, 1463-1467, 1564-1572)"
    category: architectural
    reason: "Outside the phase must-haves: RUN-03 and ROADMAP SC4 bind a run that holds the lock and a run that stands down because another run holds it; an unusable lock is neither. The behaviour is the documented, plan-approved design (11-08 key decision) and LockFaultTest pins the failure record. The harmful interleaving needs a non-EAGAIN flock errno while another cycle holds the lock; no failing test or reproduction exists"
    evidence_status: "none provided (judgement-tier, no red test)"
---

# Phase 11: Packaged Scheduled Run Verification Report

**Phase Goal:** The operator can run one packaged command that performs a complete unattended cycle (artifact and report retention, batch, completion check, staging prune) from any directory outside the dev shell, and gets a correct exit status and a machine-readable outcome.
**Verified:** 2026-12-23T09:00:00Z
**Status:** passed
**Re-verification:** Yes. The previous report (2026-12-07) was stale: `.gitignore`, `flake.nix`, `run_scheduled.py`, `vicmap_acquire/scheduled.py`, `vicmap_acquire/config.py`, `vicmap_acquire/evidence.py`, `vicmap.toml`, `tests/test_packaged_smoke.py`, `tests/test_repository_policy.py` and others were changed by Phases 12 and 13. Every truth was re-checked against HEAD (`2b47497`), not carried over.

## Goal Achievement

The phase goal still holds at HEAD. The later-phase changes (NixOS module, `vicmap-notify-failure`, `[notify]` config, `INVOCATION_ID` binding in `last-run.json`) added code around the Phase 11 contract and did not break it. The packaged smoke test now expects 14 wrappers (the 13 from plan 11-07 plus Phase 13's notifier); that is an intended extension, and the test asserts the exact set.

### Observable Truths (ROADMAP success criteria)

| # | Truth | Status | Evidence |
|---|-------|--------|----------|
| 1 | From a non-repo directory under `env -i`, every packaged CLI starts with GDAL on PATH and `PROJ_DATA` incl. the ICSM grid; dev shell and package share one Python environment | VERIFIED | `flake.nix` builds one `pythonEnv` (line 98), `packages.default` wraps each CLI with `makeWrapper ${pythonEnv}/bin/python` plus `--set PROJ_DATA` and prefixed GDAL (lines 142-186), dev shell reuses `pythonEnv` (line 206). I re-ran `python -m unittest tests.test_packaged_smoke`: 13 tests OK (builds git flake `.#default`; covers exact wrapper set, usage from an empty environment, `env -i` GDAL/PROJ/dependencies, PATH-shadowing and PYTHONPATH-shadowing resistance, preflight failure from a non-repo directory, list-mode prune deleting nothing, dev-shell/package env identity) |
| 2 | `run_scheduled` runs retention, batch, completion, staging prune in order; a hard-failed step does not stop later steps and the exit is non-zero | VERIFIED | `STEPS` tuple (scheduled.py 242-266) holds the four rows in that order; `HardFailureTest` and `tests.test_run_scheduled` pass in the 777-test run |
| 3 | Awaiting-zip order and `batch_lock_held` overlap follow a documented exit contract; an injected hard failure in any step exits non-zero | VERIFIED | `StandingExitTest`, `MidCycleLockTest`, `StaysHardTest`, `HardFailureTest`, differential oracle `test_scheduled_classify_differential` and `test_scheduled_contract` (real-CLI) all pass |
| 4 | Every run that holds the scheduled lock leaves an atomic `last-run.json` (a stand-down leaves the holder's file untouched), per-step outcomes, closed-vocabulary codes, `last_success`; exactly one closed-vocabulary `run_finished` with no secrets, hosts, paths, URLs or mail metadata | VERIFIED | Code: `run_cycle` sets `write_state = False` only on `RunLockHeld` (and for a `.batch.lock` start-up stand-down, D-230); `_conclude` gates `read_last_success` and `write_last_run` behind `if write_state` and always emits one `run_finished`. My own `python -I` run (see spot-checks) reproduced both stand-down cases. State/canary tests (`test_scheduled_state`, `test_evidence`) pass |
| 5 | Retention keeps last N superseded zips, deletes only strict `superseded-<ts>` dirs, never a live zip or through a symlink, under the run lock, with a dry run; reports older than N days; staging older than N days (14) | VERIFIED | `prune_artifacts.py` takes `runlock.acquire_run_lock(run_root)` (line 162); `artifact_retention.py` judges every entry by `lstat` with `follow_symlinks=False` and `dir_fd` opens; `STEPS` staging row passes `--older-than <N>d --yes`; `test_artifact_retention`, `..._differential`, `test_prune_artifacts`, `test_inventory_config`, `test_repository_policy` pass; packaged list-mode prune deletes nothing (smoke) |

**Score:** 5/5 truths verified, 0 behavior-unverified. Behavior-dependent truths (state transitions, stand-down gating) are backed by named tests that passed plus my own in-process reproduction, not by symbol presence.

### Closure of UAT gaps G-11-2a and G-11-2b (11-UAT.md still says `diagnosed`)

11-UAT.md test 2 is recorded as `issue` ("fix both") with status `diagnosed`. Gap-closure plans 11-08, 11-09 and 11-10 addressed it. Checked against the code at HEAD:

- **G-11-2a (WR-01, stand-down must not write state): CLOSED in code.** The `RunLockHeld` branch sets `write_state = False`, and `_conclude` does not read or write `last-run.json` when it is False. The `.batch.lock` start-up stand-down follows the same rule (D-230). RUN-03 and SC4 are amended to match. The residual path is the different `RunLockUnavailable` case, tracked below as an advisory.
- **G-11-2b (WR-02, closing mode/policy cross-check): CLOSED in code.** `Step.closing` is set on every `STEPS` row (retention: `mode=delete` plus the three policy values; staging: `mode=drop`, `older_than_seconds = staging_retention_days * 86400`). `_run_step` passes `step.closing(cfg)` to `classify_step`, which raises `ValueError` unless the key set equals `_EXPECTED_CLOSING_FIELDS[step]`, and `_output_is_inconsistent` compares each field. Tests at `test_scheduled.py` 976-1047 cover wrong mode and wrong policy values for both steps; 11-REVIEW-DISPOSITION.md marks WR-02 `fixed`.

The UAT file itself still needs updating by `verify-work` (not edited here).

### Required Artifacts

| Artifact | Expected | Status | Details |
|----------|----------|--------|---------|
| `run_scheduled.py` | Packaged entrypoint (91 lines) | VERIFIED | Wired as a wrapper in `flake.nix` `clis`; `tests.test_run_scheduled` passes |
| `vicmap_acquire/scheduled.py` (1608 lines) | STEPS, classifier, `run_cycle`, `_conclude` | VERIFIED | Substantive and wired; no TBD/FIXME/XXX |
| `prune_artifacts.py`, `vicmap_acquire/artifact_retention.py` | Retention tool | VERIFIED | Lock, lstat-only, dry-run default (`--yes` required) |
| `vicmap_acquire/scheduled_state.py`, `runlock.py`, `evidence.py`, `config.py` | State file, locks, events, `[scheduled]` loader | VERIFIED | Their test modules pass |
| `vicmap.toml` `[scheduled]` | Shipped defaults | VERIFIED | `test_scheduled_config`, `test_inventory_config` pass |
| `flake.nix` `packages.default` | One wrapper per CLI over shared `pythonEnv` | VERIFIED | 13 smoke tests pass |
| `.gitignore` | State files ignored | VERIFIED | `test_repository_policy` passes |

### Key Link Verification

| From | To | Via | Status |
|------|----|-----|--------|
| `run_cycle` `except RunLockHeld` | `_conclude(write_state=False)` | `write_state` keyword | WIRED |
| `_conclude` | `read_last_success` / `write_last_run` | `if write_state:` gate | WIRED |
| `STEPS[*].closing` | `classify_step(expected_closing=...)` | `_run_step` (line 1159) | WIRED |
| `classify_step` | `_output_is_inconsistent` | per-field comparison (line 685) | WIRED |
| `prune_artifacts.main` | run lock | `acquire_run_lock(run_root)` (line 162) | WIRED |
| `flake.nix` wrappers | `pythonEnv` | `makeWrapper` | WIRED |

### Data-Flow Trace (Level 4)

| Artifact | Data | Source | Real data | Status |
|----------|------|--------|-----------|--------|
| closing-event expectation | `step.closing(cfg)` | `ScheduledConfig` loaded from `vicmap.toml` `[scheduled]` | Yes, same values the child reads and echoes (real-CLI contract tests agree) | FLOWING |
| `last-run.json` | `build_last_run(...)` | step results from real child output | Yes; live acceptance run 2026-12-07 produced a real record | FLOWING |

### Behavioral Spot-Checks

| Behavior | Command | Result | Status |
|----------|---------|--------|--------|
| Stand-down leaves prior `last-run.json` byte-identical, emits one `run_finished` | `python -I` scratch script: `run_cycle` with a real holder on `.scheduled.lock` and a prior file | rc 0, one `run_finished` `skipped_lock_held`, file unchanged True, no tmp file | PASS |
| Stand-down with no prior file writes nothing | same, fresh dir | dir holds only `.scheduled.lock` and `vicmap.toml`, rc 0 | PASS |
| Missing closing expectation refused | `classify_step("retention", None)` | `ValueError` | PASS |
| Phase 11 modules (13) | `python -m unittest tests.test_scheduled tests.test_run_scheduled tests.test_scheduled_classify_differential tests.test_scheduled_contract tests.test_scheduled_state tests.test_scheduled_config tests.test_scheduled_standing_differential tests.test_evidence tests.test_artifact_retention tests.test_artifact_retention_differential tests.test_inventory_config tests.test_prune_artifacts tests.test_repository_policy` | 777 tests OK | PASS |
| Packaged smoke | `python -m unittest tests.test_packaged_smoke` | 13 tests OK | PASS |
| Gap-closure classes | `ScheduledLockStandDownStateTest`, `UnrecognisedTest`, `test_scheduled_classify_differential` | 48 tests OK | PASS |
| Full suite (cited from the caller, not re-run by me) | `python -m unittest discover -s tests -t .` | 2827 OK, 4 skipped | CITED |

### Probe Execution

SKIPPED: no `scripts/*/tests/probe-*.sh` probes are declared by the phase plans.

### Requirements Coverage

| Requirement | Source Plan(s) | Status | Evidence |
|-------------|----------------|--------|----------|
| PKG-01 | 11-07 | SATISFIED | `packages.default` wrappers; smoke test (13 OK) incl. `env -i` from a non-repo directory |
| PKG-02 | 11-07 | SATISFIED | one `pythonEnv` shared by package and dev shell; env-identity smoke test |
| RUN-01 | 11-01, 11-04, 11-06, 11-09 | SATISFIED | `STEPS` order; `_execute` loop continues after a failure |
| RUN-02 | 11-01, 11-04, 11-06, 11-09, 11-10 | SATISFIED | exit contract tables, oracle, wrong mode/policy is a hard failure |
| RUN-03 | 11-01, 11-02, 11-06, 11-08 | SATISFIED | atomic `last-run.json` by the lock holder; stand-down writes nothing (reproduced) |
| RUN-04 | 11-01, 11-04, 11-06 | SATISFIED | single `run_finished` on every path, canary tests pass |
| RET-01 | 11-02, 11-03, 11-09 | SATISFIED | keep-N, strict names, lstat-only, lock, dry-run default |
| RET-02 | 11-02, 11-03, 11-09 | SATISFIED | report-age retention tests pass |
| RET-03 | 11-01, 11-02, 11-04, 11-09 | SATISFIED | staging argv `--older-than 14d --yes`, cross-checked N days == N*86400 |
| RET-04 | 11-05, 11-09 | SATISFIED | runs/ retention with keep-latest-proof (D-216); live preview accepted (UAT 7) |

All 10 requirement IDs are claimed by at least one PLAN `requirements:` field and are marked `[x]` and Complete in REQUIREMENTS.md. No orphaned Phase 11 requirements (PKG-03 and RUN-05 belong to Phase 12).

### Anti-Patterns Found

| File | Line | Pattern | Severity | Impact |
|------|------|---------|----------|--------|
| `vicmap_acquire/scheduled.py` | 1463-1467, 1564-1572 | Review WR-01: `RunLockUnavailable` leaves `write_state` True, so a never-locked process read-modify-writes `last-run.json` | WARNING, advisory | Not a must-have failure; see judgement |
| `vicmap_acquire/scheduled.py` | various | IN-01 (rebound `expected`), IN-02, IN-03, IN-08..IN-10, WR-03, WR-04 and older infos, all `open` in 11-REVIEW-DISPOSITION.md | WARNING/INFO | None falsifies a truth |

No `TBD`, `FIXME` or `XXX` markers in the phase's product files (grep over `run_scheduled.py`, `prune_artifacts.py`, `scheduled.py`, `artifact_retention.py`, `scheduled_state.py`, `runlock.py`, `flake.nix`).

### Judgement: review WR-01 (unusable `.scheduled.lock` still writes state)

Advisory, not a gap against the must-haves. RUN-03 and SC4 bind a run that holds the lock and a run that loses it to another holder; a run whose lock is unusable (symlink at the lock path, unopenable file, non-EAGAIN `flock` errno) is neither. The behaviour is the documented 11-08 design, and `LockFaultTest` pins the failure record. The harmful interleaving needs a legitimate holder to exist while this process gets a non-EAGAIN errno such as ENOLCK; the realistic unusable-lock causes have no holder. No red test or reproduction exists, so under the evidence gate it stays advisory. Exit code (1) and the single `run_finished` stay correct. Recommended triage (not a gate): fix by not reading or advancing `last_success` for a lock never held, or mark `deferred` with the narrow-trigger reason, before Phase 13 or later relies on `last-run.json` for staleness decisions.

### Human Verification Required

None outstanding. The live credentialed acceptance run is recorded as `pass` in 11-UAT.md test 1 (2026-12-07: packaged `vicmap-run-scheduled` from `/tmp`, exit 0, `run_finished` last line, outcome `completed`, all four steps ok, `last_success` advanced). The standing-condition path was not exercised live (no such mail or orders existed) and is covered by the contract tests with fake runtimes.

### Gaps Summary

No gaps. All five roadmap success criteria and all ten requirement IDs hold at HEAD after the Phase 12 and 13 changes. G-11-2a and G-11-2b are closed in code and tests. The unusable-lock write (WR-01) is an open advisory outside the must-haves. Housekeeping for the orchestrator: 11-UAT.md still reads `status: diagnosed` and should be reconciled by `verify-work`.

---

_Verified: 2026-12-23T09:00:00Z_
_Verifier: Claude (gsd-verifier)_
