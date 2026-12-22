---
phase: "11"
slug: "packaged-scheduled-run"
# status lifecycle: draft (seeded by plan-phase) → validated (set by validate-phase §6)
# audit-milestone §5.5 distinguishes NOT-VALIDATED (draft) from PARTIAL (validated + nyquist_compliant: false) (#2117)
status: validated
nyquist_compliant: true
wave_0_complete: true
created: "2026-12-04"
---

# Phase 11 — Validation Strategy

> Per-phase validation contract for feedback sampling during execution.

---

## Test Infrastructure

| Property | Value |
|----------|-------|
| **Framework** | `unittest` (stdlib), Python 3.14.7 |
| **Config file** | none (discovery by `-s tests -t .`) |
| **Quick run command** | `python -m unittest tests.test_scheduled tests.test_scheduled_state tests.test_run_scheduled tests.test_artifact_retention tests.test_prune_artifacts tests.test_scheduled_config tests.test_evidence` |
| **Full suite command** | `python -m unittest discover -s tests -t .` |
| **Packaged smoke command** | `python -m unittest tests.test_packaged_smoke` (needs `nix build`; new files must be `git add`-ed first) |
| **Estimated runtime** | ~2.5 min full suite (2605 tests, 2026-12-04); quick set 588 tests in 7.0 s measured |

---

## Sampling Rate

- **After every task commit:** Run the quick run command
- **After every plan wave:** Run the full suite command
- **Before `/gsd-verify-work`:** Full suite and packaged smoke test must be green
- **Max feedback latency:** 30 seconds (quick set)

---

## Per-Task Verification Map

Filled in by the planner and executor from the PLAN.md `<automated>` blocks. Requirement-level map (from 11-RESEARCH.md § Validation Architecture):

| Requirement | Behavior | Test Type | Automated Command | File Exists | Status |
|-------------|----------|-----------|-------------------|-------------|--------|
| PKG-01 | every wrapper runs under `env -i` from a non-repo cwd; `ogrinfo` on PATH; `PROJ_DATA` holds `proj.db` + ICSM tif | integration | `python -m unittest tests.test_packaged_smoke` | ✅ | ✅ green |
| PKG-02 | devShell and wrappers share one `pythonEnv` | static + smoke | `python -m unittest tests.test_packaged_smoke.FlakeSharesEnvTest` | ✅ | ✅ green |
| RUN-01 | step order; later steps run after a failure; exact argv | unit, fake runner | `python -m unittest tests.test_scheduled` | ✅ | ✅ green |
| RUN-02 | classifier + exit table; standing vs hard; fail-closed unknowns | unit + differential oracle + mutants | `python -m unittest tests.test_scheduled_classify_differential` | ✅ | ✅ green |
| RUN-02 | injected hard failure in each step exits non-zero | unit | `python -m unittest tests.test_scheduled.HardFailureTest` | ✅ | ✅ green |
| RUN-03 | `last-run.json` schema v1, atomic write, `last_success` rules | unit | `python -m unittest tests.test_scheduled_state` | ✅ | ✅ green |
| RUN-04 | exactly one `run_finished`; no secrets/hosts/paths/URLs | unit + canaries | `python -m unittest tests.test_run_scheduled tests.test_evidence` | ✅ | ✅ green |
| RET-01 | keep-N superseded, exact contents, symlink-safe, dry run, under lock | unit + differential oracle | `python -m unittest tests.test_artifact_retention tests.test_artifact_retention_differential` | ✅ | ✅ green |
| RET-02 | reports older than N days, strict names, boundary | unit + oracle | same as RET-01 | ✅ | ✅ green |
| RET-03 | staging step uses `staging_retention_days` | unit | `python -m unittest tests.test_scheduled` | ✅ | ✅ green |
| RET-04 (proposed, D-214; added to REQUIREMENTS.md by 11-05) | `runs/<ORDER_ID>/<run_ts>/` and `.tmp-<ts>` older than N days, decided proof rule, anomalies never deleted | unit + differential oracle | `python -m unittest tests.test_artifact_retention tests.test_artifact_retention_differential tests.test_prune_artifacts` | ✅ | ✅ green |

### Task-level map (filled at planning, 2026-12-04)

| Task ID | Plan | Wave | Requirement | Threat Ref | Secure Behavior | Test Type | Automated Command | File Exists | Status |
|---------|------|------|-------------|------------|-----------------|-----------|-------------------|-------------|--------|
| 11-01-01 | 01 | 1 | RUN-01, RUN-03, RUN-04, RET-03 | T-11-01, T-11-02, T-11-06 | Child output re-validated, fail closed; only closed values reach state; stub steps and fake environ only | tracer (real subprocess runner, stub scripts) | `python -m unittest tests.test_run_scheduled` | ✅ | ✅ green |
| 11-01-02 | 01 | 1 | RUN-02, RUN-03 | T-11-03, T-11-04, T-11-05 | O_NOFOLLOW lock, presence-only secret check with canaries, atomic state write | unit + holder subprocess | `python -m unittest tests.test_run_scheduled tests.test_scheduled_state tests.test_runlock` | ✅ | ✅ green |
| 11-02-01 | 02 | 2 | RET-01, RET-02, RET-03 (settings) | T-11-07 | Bounded integers, exact key set | unit | `python -m unittest tests.test_scheduled_config tests.test_inventory_config` | ✅ | ✅ green |
| 11-02-02 | 02 | 2 | RUN-03 (location, D-213) | T-11-08 | State files git-ignored, proven by git check-ignore | unit + git | `python -m unittest tests.test_repository_policy tests.test_scheduled_config` | ✅ | ✅ green |
| 11-03-01 | 03 | 2 | RET-01, RET-02 | T-11-09, T-11-10, T-11-11 | lstat-only, O_NOFOLLOW, exact contents, round-trip names | unit + differential oracle | `python -m unittest tests.test_artifact_retention tests.test_artifact_retention_differential` | ✅ | ✅ green |
| 11-03-02 | 03 | 2 | RET-01, RET-02 | T-11-12, T-11-13 | No path in output; .batch.lock held | CLI + vocabulary pins | `python -m unittest tests.test_prune_artifacts tests.test_evidence` | ✅ | ✅ green |
| 11-04-01 | 04 | 2 | RUN-01, RUN-02, RUN-04, RET-03 | T-11-14, T-11-15 | Standing never masks hard; canaries never reach state | unit (fake runner) + real-runner canary | `python -m unittest tests.test_scheduled` | ✅ | ✅ green |
| 11-04-02 | 04 | 2 | RUN-02 | T-11-14 | leak 0; nine mutants caught | differential oracle | `python -m unittest tests.test_scheduled_classify_differential` | ✅ | ✅ green |
| 11-04-03 | 04 | 2 | RUN-02 | T-11-16 | Real CLI output and return codes pinned; existing CLIs unchanged | contract (in-process real mains) | `python -m unittest tests.test_scheduled_contract` | ✅ | ✅ green |
| 11-05-01 | 05 | 3 | RET-04 | T-11-18 | One-way evidence deletion gated by the operator | checkpoint:decision | n/a (operator decision D-216) | n/a | ✅ green (D-216 recorded) |
| 11-05-02 | 05 | 3 | RET-04 | T-11-17, T-11-18 | lstat at both levels, strict names, decided proof rule | unit + differential oracle | `python -m unittest tests.test_artifact_retention tests.test_artifact_retention_differential` | ✅ | ✅ green |
| 11-05-03 | 05 | 3 | RET-04 | T-11-19 | Under .batch.lock; no database | CLI + vocabulary pins | `python -m unittest tests.test_prune_artifacts tests.test_evidence tests.test_artifact_retention` | ✅ | ✅ green |
| 11-06-01 | 06 | 3 | RUN-02 | T-11-20, T-11-21 | Malformed state fails closed; no missed escalation | unit + differential oracle | `python -m unittest tests.test_scheduled_state tests.test_scheduled_standing_differential` | ✅ | ✅ green |
| 11-06-02 | 06 | 3 | RUN-02, RUN-03 | T-11-20 | Reset only on a completed observation | unit + contract (real prune_artifacts) | `python -m unittest tests.test_scheduled tests.test_scheduled_contract` | ✅ | ✅ green |
| 11-06-03 | 06 | 3 | RUN-01, RUN-04 | T-11-22 | SIGTERM forwarded, no orphan, state written | unit + real driver process | `python -m unittest tests.test_run_scheduled` | ✅ | ✅ green |
| 11-07-01 | 07 | 3 | PKG-01, PKG-02 | T-11-23, T-11-24, T-11-25, T-11-26 | *.py-only fileset; no secret in wrappers; ambient Python paths unset | build | `nix build .#default --no-link --print-out-paths` | n/a | ✅ green |
| 11-07-02 | 07 | 3 | PKG-01, PKG-02 | T-11-23, T-11-24 | env -i from a non-repo cwd; shared pythonEnv by nix eval | integration | `python -m unittest tests.test_packaged_smoke` | ✅ | ✅ green |
| 11-08-01 | 08 | 4 | RUN-03 | T-11-27, T-11-28 | A .scheduled.lock stand-down leaves a prior failed last-run.json byte-identical (real holder process) | tracer (real subprocess) | `python -m unittest tests.test_run_scheduled.LockStandDownTest tests.test_scheduled.NoStandingTouchOnStandDownTest` | ✅ | ✅ green |
| 11-08-02 | 08 | 4 | RUN-03 | T-11-27 | Stand-down reads and writes no state file; holder's failed record and advanced last_success survive a stand-down inside the holder's final emit | unit (deterministic interleaving) | `python -m unittest tests.test_scheduled.ScheduledLockStandDownStateTest tests.test_scheduled.MidCycleLockTest tests.test_run_scheduled.LockFaultTest` | ✅ | ✅ green |
| 11-08-03 | 08 | 4 | RUN-03 | T-11-29 (accepted) | D-200, Pitfall 10, RUN-03, SC-4 amended; WR-01 fixed | doc greps | Task 3 `<automated>` grep block in 11-08-PLAN.md | n/a | ✅ green |
| 11-09-01 | 09 | 5 | RUN-02, RET-01..04 | T-11-30, T-11-32 | Closing that does not echo the requested mode/policy is failed + step_output_unrecognised; expectation key set enforced with ValueError | tracer + unit | `python -m unittest tests.test_scheduled.RequestedClosingTest tests.test_scheduled.ExpectedClosingGuardTest` | ✅ | ✅ green |
| 11-09-02 | 09 | 5 | RUN-02, RET-01..04 | T-11-31 | Real prune_artifacts without --yes classifies failed; list-mode stub exits 1; staging age units pinned | contract (real mains) + stub e2e | `python -m unittest tests.test_scheduled_contract.RetentionContractTest tests.test_scheduled_contract.PruneStagingContractTest tests.test_run_scheduled.UnrecognisedOutputTest tests.test_run_scheduled.StepTableTest` | ✅ | ✅ green |
| 11-10-01 | 10 | 6 | RUN-02 | T-11-33 | Oracle marks wrong-request closings hard from its own literals; echo-back mutant caught | differential oracle + mutant | `python -m unittest tests.test_scheduled_classify_differential` | ✅ | ✅ green |
| 11-10-02 | 10 | 6 | RUN-02 | — | Research F2 amended; WR-02 fixed, open 9 | doc greps | Task 2 `<automated>` grep block in 11-10-PLAN.md | n/a | ✅ green |

*Status: ⬜ pending · ✅ green · ❌ red · ⚠️ flaky*

---

## Wave 0 Requirements

- [x] `tests/test_scheduled.py`, `tests/test_scheduled_classify_differential.py`, `tests/test_scheduled_state.py`, `tests/test_run_scheduled.py`, `tests/test_scheduled_contract.py`, `tests/test_scheduled_standing_differential.py` — RUN-01..04
- [x] `tests/test_artifact_retention.py`, `tests/test_artifact_retention_differential.py`, `tests/test_prune_artifacts.py` — RET-01, RET-02 (and runs/ retention)
- [x] `tests/test_scheduled_config.py` — `[scheduled]` section, symlinked config root, loader regression
- [x] `tests/test_packaged_smoke.py` — PKG-01/PKG-02; must fail (not skip) when the package cannot be built
- [x] Pin edits in `tests/test_evidence.py` for every new `ReasonCode`/`Stage`

Framework install: none.

---

## Manual-Only Verifications

All phase behaviors have automated verification.

---

## Validation Sign-Off

- [x] All tasks have `<automated>` verify or Wave 0 dependencies
- [x] Sampling continuity: no 3 consecutive tasks without automated verify
- [x] Wave 0 covers all MISSING references
- [x] No watch-mode flags
- [x] Feedback latency < 30s
- [x] `nyquist_compliant: true` set in frontmatter

**Approval:** approved 2026-12-04 (validate-phase audit: 765 mapped tests green in 63 s, `nix build .#default` OK)

**Re-audit 2026-12-07** (after gap-closure plans 11-08..11-10): 7 new tasks mapped, all COVERED; 777 mapped tests green in 45 s; 18 targeted WR-01/WR-02 tests green. No packaging change, so `tests.test_packaged_smoke` not re-run.

**Re-audit 2026-12-23** (stale-verification resume; Phase 12/13 changed `flake.nix`, `run_scheduled.py` and shared tests): all 24 tasks still mapped, 0 gaps; 797 mapped tests across 14 modules green in 30 s; `tests.test_packaged_smoke` 13 tests green in 16 s at HEAD 322c5a3.

## Validation Audit 2026-12-04

| Metric | Count |
|---|---|
| Gaps found | 0 |
| Resolved | 0 |
| Escalated | 0 |
