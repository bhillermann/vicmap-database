---
phase: "12"
slug: "nixos-module"
# status lifecycle: draft (seeded by plan-phase) → validated (set by validate-phase §6)
# audit-milestone §5.5 distinguishes NOT-VALIDATED (draft) from PARTIAL (validated + nyquist_compliant: false) (#2117)
status: validated
nyquist_compliant: true
wave_0_complete: true
created: "2026-12-08"
---

# Phase 12 — Validation Strategy

> Per-phase validation contract for feedback sampling during execution.

---

## Test Infrastructure

| Property | Value |
|----------|-------|
| **Framework** | Nix `checks` (runCommand, eval), `pkgs.testers.runNixOSTest`; Python `unittest` |
| **Config file** | none — Wave 0 adds `nix/checks.nix`, `nix/vm-test.nix` |
| **Quick run command** | `nix build .#checks.x86_64-linux.<name> --no-link` (git flake, never `path:`) or `python -m unittest <module>` |
| **Full suite command** | `nix flake check` (offline) plus `nix build .#checks.x86_64-linux.vm --no-link` |
| **Estimated runtime** | ~30 seconds per non-VM check; VM test several minutes |

---

## Sampling Rate

- **After every task commit:** Run the single relevant `nix build .#checks.x86_64-linux.<name> --no-link` or `python -m unittest <module>`
- **After every plan wave:** Run `nix flake check` plus `python -m unittest tests.test_packaged_smoke tests.test_scheduled tests.test_run_scheduled tests.test_scheduled_state`
- **Before `/gsd-verify-work`:** `nix flake check`, VM check and full Python unittest suite must be green
- **Max feedback latency:** 30 seconds (non-VM)

---

## Per-Task Verification Map

| Task ID | Plan | Wave | Requirement | Threat Ref | Secure Behavior | Test Type | Automated Command | File Exists | Status |
|---------|------|------|-------------|------------|-----------------|-----------|-------------------|-------------|--------|
| 12-04-T3 | 12-04 | 3 | PKG-03 | — | `env -i` smoke runs from non-repo cwd | check | `nix build .#checks.x86_64-linux.smoke-env-i --no-link` | ✅ | ✅ green |
| 12-04-T1 | 12-04 | 3 | RUN-05 | — | wrapper refuses `--config` family incl. abbreviations; shares unit context and locks | check + VM | `nix build .#checks.x86_64-linux.operator-wrapper --no-link`; `nix build .#checks.x86_64-linux.vm --no-link` | ✅ | ✅ green |
| 12-02-T1, 12-03-T2 | 12-02, 12-03 | 1, 2 | MOD-01 | — | N/A | eval + check | `nix build .#checks.x86_64-linux.module-eval --no-link` | ✅ | ✅ green |
| 12-03-T1, 12-05-T1 | 12-03, 12-05 | 2, 4 | MOD-02 | — | static user, `0750` state, `2770` drop | VM | `nix build .#checks.x86_64-linux.vm --no-link` | ✅ | ✅ green |
| 12-02-T2 | 12-02 | 1 | MOD-03 | — | N/A | eval + Python loaders | `nix build .#checks.x86_64-linux.settings-merge --no-link`; `nix build .#checks.x86_64-linux.toml-loaders --no-link` | ✅ | ✅ green |
| 12-03-T3, 12-04-T2 | 12-03, 12-04 | 2, 3 | MOD-04 | — | secret-looking key / store-path envFile / unknown opnix ref rejected | eval | `nix build .#checks.x86_64-linux.module-assertions --no-link` | ✅ | ✅ green |
| 12-03-T1, 12-03-T2 | 12-03 | 2 | MOD-05 | — | hardening block, exposure ≤ 3.5, valid calendar | check + VM | `nix build .#checks.x86_64-linux.unit-verify --no-link`; `nix build .#checks.x86_64-linux.calendar --no-link` | ✅ | ✅ green |
| 12-05-T1..T3 | 12-05 | 4 | MOD-07 | — | real GDAL/PROJ/psycopg under sandbox; both secret sources | VM | `nix build .#checks.x86_64-linux.vm --no-link`; `nix build .#checks.x86_64-linux.vm-opnix --no-link` | ✅ | ✅ green |
| 12-04-T2, 12-04-T3, 12-05-T3 | 12-04, 12-05 | 3, 4 | CRED-01 | — | secret never in closure/argv/config/journal | eval + VM | `nix build .#checks.x86_64-linux.planted-secret --no-link`; `nix build .#checks.x86_64-linux.opnix-contract --no-link`; `nix build .#checks.x86_64-linux.vm-opnix --no-link` | ✅ | ✅ green |
| 12-01-T1, 12-01-T2 | 12-01 | 1 | (D-230, D-232 prerequisites) | — | stand-down leaves state as found; report/standing files 0640 | unittest | `python -m unittest tests.test_run_scheduled tests.test_report_modes tests.test_scheduled_state` | ✅ | ✅ green |

*Status: ⬜ pending · ✅ green · ❌ red · ⚠️ flaky*
*Measured 2026-12-11 at HEAD: all 12 checks built with exit 0 (`nix build` over every `.#checks.x86_64-linux.*`); full suite `python -m unittest discover -s tests -t .` ran 2637 tests OK.*

---

## Wave 0 Requirements

- [x] `nix/module.nix`, `nix/operator-wrapper.nix`, `nix/checks.nix`, `nix/vm-test.nix` — new
- [x] `flake.nix` — `flake.nixosModules.default`, `perSystem.checks` (linux-only)
- [x] Python — D-230 stand-down state gate and extended 11-08 tests

---

## Manual-Only Verifications

| Behavior | Requirement | Why Manual | Test Instructions |
|----------|-------------|------------|-------------------|
| Hand-started `systemctl start vicmap-database` on the real server completes with journal output and `last-run.json`, using the new scoped credential | RUN-05, CRED-01 (SC5) | Needs the real server, real opnix and the live tenant | Done 2026-12-11: SC5-1..SC5-8 all PASS — see `12-LIVE-VERIFICATION.md` |

---

## Validation Sign-Off

- [x] All tasks have `<automated>` verify or Wave 0 dependencies
- [x] Sampling continuity: no 3 consecutive tasks without automated verify
- [x] Wave 0 covers all MISSING references
- [x] No watch-mode flags
- [x] Feedback latency < 30s (non-VM)
- [x] `nyquist_compliant: true` set in frontmatter

**Approval:** validated 2026-12-11 (validate-phase audit: 0 gaps)

## Validation Audit 2026-12-11

| Metric | Count |
|---|---|
| Gaps found | 0 |
| Resolved | 0 |
| Escalated | 0 |
