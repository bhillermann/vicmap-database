---
phase: "12"
slug: "nixos-module"
# status lifecycle: draft (seeded by plan-phase) → validated (set by validate-phase §6)
# audit-milestone §5.5 distinguishes NOT-VALIDATED (draft) from PARTIAL (validated + nyquist_compliant: false) (#2117)
status: draft
nyquist_compliant: false
wave_0_complete: false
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
| 12-TBD | TBD | TBD | PKG-03 | — | `env -i` smoke runs from non-repo cwd | check | `nix flake check` | ❌ W0 | ⬜ pending |
| 12-TBD | TBD | TBD | RUN-05 | — | wrapper refuses `--config` family incl. abbreviations | check + VM | `nix build .#checks.x86_64-linux.operator-wrapper --no-link` | ❌ W0 | ⬜ pending |
| 12-TBD | TBD | TBD | MOD-01 | — | N/A | eval + check | `nix build .#checks.x86_64-linux.module-eval --no-link` | ❌ W0 | ⬜ pending |
| 12-TBD | TBD | TBD | MOD-02 | — | static user, `0750` state, `2770` drop | VM | `nix build .#checks.x86_64-linux.vm --no-link` | ❌ W0 | ⬜ pending |
| 12-TBD | TBD | TBD | MOD-03 | — | N/A | eval + Python | `nix build .#checks.x86_64-linux.settings-merge --no-link` | ❌ W0 | ⬜ pending |
| 12-TBD | TBD | TBD | MOD-04 | — | secret-looking key / store-path envFile rejected | eval | `nix build .#checks.x86_64-linux.module-assertions --no-link` | ❌ W0 | ⬜ pending |
| 12-TBD | TBD | TBD | MOD-05 | — | hardening block, security threshold | check + VM | `nix build .#checks.x86_64-linux.unit-verify --no-link` | ❌ W0 | ⬜ pending |
| 12-TBD | TBD | TBD | MOD-07 | — | N/A | VM | `nix build .#checks.x86_64-linux.vm --no-link` | ❌ W0 | ⬜ pending |
| 12-TBD | TBD | TBD | CRED-01 | — | secret never in closure/argv/config | eval + VM | `nix build .#checks.x86_64-linux.planted-secret --no-link` | ❌ W0 | ⬜ pending |

*Status: ⬜ pending · ✅ green · ❌ red · ⚠️ flaky*
*Task IDs are filled in once plans exist; see 12-RESEARCH.md § Validation Architecture for the full map.*

---

## Wave 0 Requirements

- [ ] `nix/module.nix`, `nix/operator-wrapper.nix`, `nix/checks.nix`, `nix/vm-test.nix` — new
- [ ] `flake.nix` — `flake.nixosModules.default`, `perSystem.checks` (linux-only)
- [ ] Python — D-230 stand-down state gate and extended 11-08 tests

---

## Manual-Only Verifications

| Behavior | Requirement | Why Manual | Test Instructions |
|----------|-------------|------------|-------------------|
| Hand-started `systemctl start vicmap-database` on the real server completes with journal output and `last-run.json`, using the new scoped credential | RUN-05, CRED-01 (SC5) | Needs the real server, real opnix and the live tenant | Deploy, run `sudo systemctl start vicmap-database`, inspect `journalctl -u vicmap-database` and `/var/lib/vicmap-database/last-run.json` |

---

## Validation Sign-Off

- [ ] All tasks have `<automated>` verify or Wave 0 dependencies
- [ ] Sampling continuity: no 3 consecutive tasks without automated verify
- [ ] Wave 0 covers all MISSING references
- [ ] No watch-mode flags
- [ ] Feedback latency < 30s (non-VM)
- [ ] `nyquist_compliant: true` set in frontmatter

**Approval:** pending
