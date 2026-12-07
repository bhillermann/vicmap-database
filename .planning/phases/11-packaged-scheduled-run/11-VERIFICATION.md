---
phase: 11-packaged-scheduled-run
verified: 2026-12-07T06:00:00Z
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
covered_digest: "v4:sha256:de647f8115405f0d8b31ef3c27f2597a61a1b86241e41160a2b7b1c8aa1528c2"
behavior_unverified: 0
overrides_applied: 0
re_verification:
  previous_status: human_needed
  previous_score: 5/5
  gaps_closed:
    - "G-11-2a / review WR-01 (old): a .scheduled.lock stand-down no longer reads or writes last-run.json or standing.json (plan 11-08)"
    - "G-11-2b / review WR-02 (old): a retention or staging_prune closing event whose mode or policy differs from what the cycle requested is failed with step_output_unrecognised (plans 11-09, 11-10)"
  gaps_remaining: []
  regressions: []
advisory:
  - finding: "New review WR-01 (id reused): on RunLockUnavailable the cycle leaves write_state True, so a process that never took .scheduled.lock reads and writes last-run.json (scheduled.py 1451-1454, 1542-1547) with a failed / scheduled_lock_unavailable record"
    category: architectural
    reason: "Outside the phase must-haves: RUN-03 and ROADMAP SC4 bind only a run that holds the lock and a run that stands down because another run holds it; an unusable lock is neither. The behaviour is the documented, plan-approved design (11-08 key decision, module docstring). No failing test or reproduced defect: the interleaving needs a non-EAGAIN flock errno (for example ENOLCK) while another cycle holds the lock. Triage in 11-REVIEW-DISPOSITION.md as fix or deferred"
    evidence_status: "none provided (judgement-tier, no red test)"
---

# Phase 11: Packaged Scheduled Run Verification Report

**Phase Goal:** The operator can run one packaged command that performs a complete unattended cycle (artifact and report retention, batch, completion check, staging prune) from any directory outside the dev shell, and gets a correct exit status and a machine-readable outcome.
**Verified:** 2026-12-07T06:00:00Z
**Status:** passed
**Re-verification:** Yes, after gap closure (plans 11-08, 11-09, 11-10 for UAT gaps G-11-2a and G-11-2b)

## Goal Achievement

The two UAT gaps are closed in code, in tests and in the planning documents, and I reproduced each fix by running the code rather than reading SUMMARY.md. The five roadmap success criteria still hold after the gap-closure changes (no regression). The two human items of the earlier report are discharged: the live credentialed cycle was run by the operator and recorded as `pass` in 11-UAT.md test 1 (exit 0, `run_finished` last, outcome `completed`, `last_success` advanced), and the WR-01/WR-02 disposition was answered "fix both" and both fixes are verified here.

### Gap closure verification

**G-11-2a (old WR-01): a stand-down on `.scheduled.lock` must not touch state files. CLOSED.**

- Code: `run_cycle` (scheduled.py 1443-1451) sets `write_state = False` only in `except runlock.RunLockHeld` for `.scheduled.lock`. `RunLockUnavailable` and the missing-config-directory verdict keep `write_state = True` (not keyed on `lock is None`, as the plan required). `_conclude` (1523-1551) gates both `read_last_success` and `write_last_run` behind `if write_state:` and still emits the single `run_finished`. `.batch.lock` start-up stand-down and the A1 mid-cycle `batch_lock_held` skip are untouched and still write.
- Independent behavioural check (in-process, scratch, `python -I`): with a prior `last-run.json` and a real holder on `.scheduled.lock`, `run_cycle` returned 0, the file was byte-identical, no `.tmp` appeared, exactly one `run_finished` was printed (`skipped_lock_held`, exit 0, four `not_run`). With no prior file, the file stayed absent.
- Behavioural tests (behavior-dependent truth, so a passing test is required and was run): `ScheduledLockStandDownStateTest` (no read/no write call-spies, stand-down fired inside the holder's final emit for both a failed and a healthy holder, missing-config-directory guard), `LockStandDownTest.test_a_scheduled_lock_stand_down_keeps_a_prior_failed_record`, `..._with_no_previous_file_writes_nothing`, plus the batch-lock regression tests. All 24 named gap-closure tests pass.
- Docs amended and consistent: D-200 (CONTEXT), REQUIREMENTS.md RUN-03 ("Each scheduled run that holds the scheduled lock writes ...; a run that stands down ... writes no state file"), ROADMAP SC4, module docstring, `run_scheduled.py`. The `.batch.lock` start-up masking is recorded as an out-of-scope todo (`.planning/todos/pending/2026-12-07-batch-lock-standdown-can-mask-a-prior-failure.md`, present).

**G-11-2b (old WR-02): the classifier must reject a closing event that does not echo the requested mode and policy. CLOSED.**

- Code: `Step` has a fourth field `closing` set on every `STEPS` row (retention: `mode=delete`, the three `[scheduled]` values; staging_prune: `mode=drop`, `older_than_seconds = staging_retention_days * 86400`; batch/completion `{}`). `_run_step` passes `step.closing(cfg)` (1157), `classify_step` raises `ValueError` unless the key set equals `_EXPECTED_CLOSING_FIELDS[step]` (so the cross-check cannot be skipped silently), and `_output_is_inconsistent` compares every field right after `closing = closings[0]`. Order: the A1 lock-skip rule runs before the check, so a lock-held prune is still `skipped`.
- Independent behavioural check (real `evidence` constructors, expectation taken from the production `STEPS` row): correct retention and staging closings classify `ok`; retention `mode=list`, `keep_superseded=99`, `report_retention_days=1`, `run_retention_days=3650`, staging `mode=list` and `older_than_seconds=3600` each classify `failed` with `step_output_unrecognised`; omitting the expectation raises `ValueError`.
- Real-child agreement (guards against a nightly false failure): `tests.test_scheduled_contract` drives real `prune_artifacts.main` and `prune_staging.main` against the production `STEPS` expectation; `prune_staging` N days equals N*86400 at 1, 14, 30 and 3650; a real `prune_artifacts` without `--yes` classifies failed. Pass.
- Oracle side (11-10): `REQUEST_FLAGS` wrong-value shapes rendered through the real constructors, oracle's own contradiction rule, echo-back mutant caught (`HarnessSensitivityTest`), `ImportIndependenceTest` still passes. 524 tests OK in the eight scheduled modules.
- Dispositions: WR-02 `fixed` in 11-REVIEW-DISPOSITION.md, F2 research row amended.

### Observable Truths (ROADMAP success criteria, regression check)

| # | Truth | Status | Evidence |
|---|-------|--------|----------|
| 1 | From a non-repo directory under `env -i`, every packaged CLI starts with GDAL on PATH and `PROJ_DATA` incl. the ICSM grid; dev shell and package share one Python environment | VERIFIED | `tests.test_packaged_smoke` re-run: 12 tests OK (builds `.#default`, `env -i` from an empty dir, `nix eval` identity of dev-shell and package env). `flake.nix` and wrapper files unchanged by 11-08..10 (`git diff 99c4335..HEAD` touches only `scheduled.py` and `run_scheduled.py` in product code) |
| 2 | `run_scheduled` runs retention, batch, completion, staging prune in order; a hard-failed step does not stop later steps and the exit is non-zero | VERIFIED | `STEPS` order unchanged; `_execute` loop unchanged; `HardFailureTest` and `tests.test_run_scheduled` pass in the 524-test run. New: a retention closing in list mode makes the cycle exit 1 while later steps still run (`UnrecognisedOutputTest`) |
| 3 | Awaiting-zip order and `batch_lock_held` overlap follow a documented exit contract; an injected hard failure in any step exits non-zero | VERIFIED | Contract table in the `scheduled.py` docstring now also states that a `.scheduled.lock` stand-down writes no state file; A1 skip still `completed_with_skips`, `last_success` unchanged (regression tests pass); differential oracle plus contract tests pass |
| 4 | Every run that holds the scheduled lock leaves an atomic `last-run.json` (a run standing down on that lock leaves the holder's file untouched); exactly one closed-vocabulary `run_finished` with no secrets, hosts, paths, URLs or mail metadata | VERIFIED | Stand-down behaviour reproduced above (one `run_finished`, file untouched). Holder path unchanged: `scheduled_state` 59 state tests pass, canary tests pass. Preflight and symlink-lock faults still write a failed record (`LockFaultTest`) |
| 5 | Retention keeps last N superseded zips, deletes only strict `superseded-<ts>` dirs, never a live zip or through a symlink, under the run lock, dry run; reports older than N days; staging older than N days (14) | VERIFIED | `tests.test_artifact_retention`, `..._differential`, `test_prune_artifacts`, `test_inventory_config`, `test_repository_policy`: 233 tests OK. `prune_artifacts.py` and `artifact_retention.py` unchanged since the first verification. Staging argv `--older-than 14d --yes` unchanged and now also cross-checked against the child's closing event |

**Score:** 5/5 roadmap success criteria verified, 0 behavior-unverified. Gap truths G-11-2a and G-11-2b are both VERIFIED (above).

### Required Artifacts

| Artifact | Expected | Status | Details |
|----------|----------|--------|---------|
| `vicmap_acquire/scheduled.py` | `write_state` gate; `Step.closing`; `expected_closing` cross-check | VERIFIED | Substantive and wired from `run_cycle` / `_run_step` / `classify_step`; no TBD/FIXME/XXX markers in the phase's reviewed files |
| `run_scheduled.py` | Docstring matches the new rule | VERIFIED | Changed by 11-08 |
| `tests/test_scheduled.py`, `tests/test_run_scheduled.py`, `tests/test_scheduled_contract.py`, `tests/test_scheduled_classify_differential.py` | Pin both fixes | VERIFIED | Gap-closure classes listed above all pass |
| All earlier artifacts (`prune_artifacts.py`, `artifact_retention.py`, `scheduled_state.py`, `runlock.py`, `config.py`, `evidence.py`, `flake.nix`, `vicmap.toml`) | As in the first verification | VERIFIED (unchanged) | Their test modules pass: 233 + 12 + 524 tests |

### Key Link Verification

| From | To | Via | Status |
|------|----|-----|--------|
| `run_cycle` `except RunLockHeld` | `_conclude(write_state=False)` | keyword argument (line 1480) | WIRED |
| `_conclude` | `read_last_success` / `write_last_run` | gated by `if write_state` | WIRED |
| `STEPS[*].closing` | `_run_step` | `step.closing(cfg)` into `classify_step(expected_closing=...)` (1157) | WIRED |
| `classify_step` | `_output_is_inconsistent` | `expected` argument, compared per field | WIRED |
| `prune_artifacts` / `prune_staging` closing events | `STEPS` expectation | real-CLI contract tests | WIRED |

### Data-Flow Trace (Level 4)

| Artifact | Data | Source | Real data | Status |
|----------|------|--------|-----------|--------|
| `_output_is_inconsistent` expectation | `step.closing(cfg)` | `ScheduledConfig` from `vicmap.toml` `[scheduled]` | Yes (same values the child reads and echoes) | FLOWING |
| `last-run.json` on a stand-down | none (not written) | n/a | n/a (intended) | VERIFIED by absence check |

### Behavioral Spot-Checks

| Behavior | Command | Result | Status |
|----------|---------|--------|--------|
| Stand-down leaves prior file byte-identical, single `run_finished` | in-process `run_cycle` with a real `.scheduled.lock` holder | `file unchanged: True`, 1 event, `skipped_lock_held`, exit 0, no tmp | PASS |
| Stand-down with no prior file writes nothing | same, empty dir | directory holds only `vicmap.toml` and `.scheduled.lock` | PASS |
| Wrong mode or policy rejected | `classify_step` with real constructors, 6 mismatch shapes | all `failed`/`step_output_unrecognised`; correct shapes `ok` | PASS |
| Missing expectation refused | `classify_step("retention", run)` | `ValueError` | PASS |
| Scheduled modules (8) | `python -m unittest tests.test_scheduled tests.test_run_scheduled tests.test_scheduled_classify_differential tests.test_scheduled_contract tests.test_scheduled_state tests.test_scheduled_config tests.test_scheduled_standing_differential tests.test_evidence` | 524 tests OK | PASS |
| Retention/config/policy modules (5) | `tests.test_artifact_retention ..._differential test_inventory_config test_prune_artifacts test_repository_policy` | 233 tests OK | PASS |
| Packaged smoke | `tests.test_packaged_smoke` | 12 tests OK | PASS |

I did not re-run the plans' source mutations (`write_state = True`, comparison replaced by `if False`) because that would edit product code; the summaries report 9 and 11 failing tests respectively, and my own in-process checks above independently show the fixed behaviour.

### Probe Execution

SKIPPED: no `scripts/*/tests/probe-*.sh` probes are declared by the phase plans.

### Requirements Coverage

| Requirement | Source Plan(s) | Status | Evidence |
|-------------|----------------|--------|----------|
| PKG-01 | 11-07 | SATISFIED | smoke test, unchanged |
| PKG-02 | 11-07 | SATISFIED | smoke test, unchanged |
| RUN-01 | 11-01, 11-04, 11-06 | SATISFIED | STEPS order and `_execute` loop unchanged |
| RUN-02 | 11-01, 11-04, 11-06, 11-09, 11-10 | SATISFIED | wrong mode/policy is now a hard failure; oracle agrees |
| RUN-03 | 11-01, 11-02, 11-06, 11-08 | SATISFIED | requirement text amended to the holder-only rule and verified |
| RUN-04 | 11-01, 11-04, 11-06 | SATISFIED | one `run_finished` on every path including the stand-down |
| RET-01 | 11-02, 11-03, 11-09 | SATISFIED | unchanged; retention closing now cross-checked |
| RET-02 | 11-02, 11-03, 11-09 | SATISFIED | unchanged |
| RET-03 | 11-01, 11-02, 11-04, 11-09 | SATISFIED | staging age cross-checked (N days == N*86400) |
| RET-04 | 11-05, 11-09 | SATISFIED | unchanged |

All 10 phase requirement IDs appear in at least one PLAN `requirements:` field and are defined in REQUIREMENTS.md with a `Phase 11` row marked Complete. No orphaned Phase 11 IDs (PKG-03 and RUN-05 belong to Phase 12).

### Anti-Patterns Found

| File | Line | Pattern | Severity | Impact |
|------|------|---------|----------|--------|
| `vicmap_acquire/scheduled.py` | 1451-1454, 1542-1547 | New review WR-01: `RunLockUnavailable` leaves `write_state` True, so a never-locked process does a read-modify-write of `last-run.json` | WARNING, advisory (see below) | Not a must-have failure; see judgement |
| `vicmap_acquire/scheduled.py` | 684 | IN-01 `expected` rebound to a `str` in the batch branch | INFO | Harmless today; the parameter is not read afterwards |
| `vicmap_acquire/scheduled.py` | 1550-1551 | IN-02 generic exception in `_conclude` drops a pending SIGTERM verdict (exit 1 not 143) | INFO | Same family as IN-07, narrow |
| `vicmap_acquire/scheduled.py` | 1428-1436 | IN-03 `resolve()` / `is_dir()` outside the one-`run_finished` try block | INFO | Narrow (symlink loop) |
| other | - | WR-03, WR-04, IN-04..IN-07 from earlier reviews, still `open` | WARNING/INFO | None falsifies a truth (as in the first verification) |

### Judgement: new review WR-01 (unusable `.scheduled.lock` still writes state)

**Verdict: a separate advisory finding, not a gap against the phase must-haves.** Reasons:

1. **RUN-03 and ROADMAP SC4 do not cover it.** As amended, they bind exactly two cases: a run that holds `.scheduled.lock` writes `last-run.json`; a run that stands down because another run holds that lock writes no state file. A process whose lock is unusable (symlink at the lock path, unopenable file, non-EAGAIN `flock` errno) neither holds the lock nor lost it to another run, so neither clause is violated. SC4's "every run that holds the scheduled lock" is vacuous for it.
2. **D-200 is unaffected.** D-200 speaks of the lock being *held* by another cycle at start; the unusable case is D-202 territory (an early hard failure that writes a failed record with `last_success` carried forward), which the module docstring states on purpose.
3. **It was a deliberate decision, not an oversight.** The UAT gap's own `missing` list and 11-08's key decision say `RunLockUnavailable` and the missing-config-directory verdict "keep writing their failed records"; `LockFaultTest` pins the symlink case (exit 1, `scheduled_lock_unavailable`, `last-run.json` outcome `failed`). The review's statement that the path is untested is only half right: the failure record is tested, the interleaving with a concurrent holder is not.
4. **The harmful interleaving is narrow and unreproduced.** It needs another cycle legitimately holding the lock while this process gets a non-EAGAIN `flock` errno (ENOLCK) or five consecutive EINTRs. For the realistic unusable-lock causes (symlink, permissions, not a directory) no holder can exist. The review offers no failing test, and I did not find one, so under the evidence gate this is advisory, recorded in the `advisory:` frontmatter.
5. **Goal impact is nil.** Each run's exit code (1) and its single `run_finished` remain correct; only a hypothetical lost-update on `last-run.json` is at stake, and the monitoring signal (a failed exit plus the journal event) is preserved.

Recommendation, not a gate: triage the row in 11-REVIEW-DISPOSITION.md as `fixed` (apply the review's minimal option: do not read or advance `last_success` for a lock never held, plus a test that makes `acquire_run_lock` raise `RunLockUnavailable`) or `deferred` with the narrow-trigger reason, before Phase 13 relies on `last-run.json`.

### Human Verification Required

None outstanding. The earlier items were discharged: the live credentialed cycle is recorded in 11-UAT.md test 1 (`pass`, with run duration, exit 0, outcome `completed`, `last_success` 2026-12-07T02:08:12Z; the standing path was not exercised live because no such mail or orders existed, and it remains covered by the contract tests with fake runtimes), and the WR-01/WR-02 disposition was decided ("fix both") and verified closed above.

### Gaps Summary

No gaps. G-11-2a and G-11-2b are closed in code and tests, no success criterion or requirement regressed, and all 10 requirement IDs are accounted for. The one new review warning (unusable-lock write) is advisory and outside the must-haves.

Note for the orchestrator: `covered_digest` was computed after the last product change with `verification.fingerprint`; if `phase.complete` re-stales this file, refresh the digest last.

---

_Verified: 2026-12-07T06:00:00Z_
_Verifier: Claude (gsd-verifier)_
