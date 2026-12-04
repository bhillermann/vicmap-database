---
phase: "11"
slug: "packaged-scheduled-run"
# status lifecycle: draft (seeded by plan-phase) → validated (set by validate-phase §6)
# audit-milestone §5.5 distinguishes NOT-VALIDATED (draft) from PARTIAL (validated + nyquist_compliant: false) (#2117)
status: draft
nyquist_compliant: false
wave_0_complete: false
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
| **Estimated runtime** | ~95 seconds full suite (2072 tests measured); quick set target < 30 s |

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
| PKG-01 | every wrapper runs under `env -i` from a non-repo cwd; `ogrinfo` on PATH; `PROJ_DATA` holds `proj.db` + ICSM tif | integration | `python -m unittest tests.test_packaged_smoke` | ❌ W0 | ⬜ pending |
| PKG-02 | devShell and wrappers share one `pythonEnv` | static + smoke | `python -m unittest tests.test_packaged_smoke.FlakeSharesEnvTest` | ❌ W0 | ⬜ pending |
| RUN-01 | step order; later steps run after a failure; exact argv | unit, fake runner | `python -m unittest tests.test_scheduled` | ❌ W0 | ⬜ pending |
| RUN-02 | classifier + exit table; standing vs hard; fail-closed unknowns | unit + differential oracle + mutants | `python -m unittest tests.test_scheduled_classify_differential` | ❌ W0 | ⬜ pending |
| RUN-02 | injected hard failure in each step exits non-zero | unit | `python -m unittest tests.test_scheduled.HardFailureTest` | ❌ W0 | ⬜ pending |
| RUN-03 | `last-run.json` schema v1, atomic write, `last_success` rules | unit | `python -m unittest tests.test_scheduled_state` | ❌ W0 | ⬜ pending |
| RUN-04 | exactly one `run_finished`; no secrets/hosts/paths/URLs | unit + canaries | `python -m unittest tests.test_run_scheduled tests.test_evidence` | ❌ W0 / extend | ⬜ pending |
| RET-01 | keep-N superseded, exact contents, symlink-safe, dry run, under lock | unit + differential oracle | `python -m unittest tests.test_artifact_retention tests.test_artifact_retention_differential` | ❌ W0 | ⬜ pending |
| RET-02 | reports older than N days, strict names, boundary | unit + oracle | same as RET-01 | ❌ W0 | ⬜ pending |
| RET-03 | staging step uses `staging_retention_days` | unit | `python -m unittest tests.test_scheduled` | ❌ W0 | ⬜ pending |

*Status: ⬜ pending · ✅ green · ❌ red · ⚠️ flaky*

---

## Wave 0 Requirements

- [ ] `tests/test_scheduled.py`, `tests/test_scheduled_classify_differential.py`, `tests/test_scheduled_state.py`, `tests/test_run_scheduled.py` — RUN-01..04
- [ ] `tests/test_artifact_retention.py`, `tests/test_artifact_retention_differential.py`, `tests/test_prune_artifacts.py` — RET-01, RET-02 (and runs/ retention)
- [ ] `tests/test_scheduled_config.py` — `[scheduled]` section, symlinked config root, loader regression
- [ ] `tests/test_packaged_smoke.py` — PKG-01/PKG-02; must fail (not skip) when the package cannot be built
- [ ] Pin edits in `tests/test_evidence.py` for every new `ReasonCode`/`Stage`

Framework install: none.

---

## Manual-Only Verifications

All phase behaviors have automated verification.

---

## Validation Sign-Off

- [ ] All tasks have `<automated>` verify or Wave 0 dependencies
- [ ] Sampling continuity: no 3 consecutive tasks without automated verify
- [ ] Wave 0 covers all MISSING references
- [ ] No watch-mode flags
- [ ] Feedback latency < 30s
- [ ] `nyquist_compliant: true` set in frontmatter

**Approval:** pending
