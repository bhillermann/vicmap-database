---
phase: "13"
slug: "scoped-credential-and-failure-email"
# status lifecycle: draft (seeded by plan-phase) → validated (set by validate-phase §6)
# audit-milestone §5.5 distinguishes NOT-VALIDATED (draft) from PARTIAL (validated + nyquist_compliant: false) (#2117)
status: validated
nyquist_compliant: true
wave_0_complete: true
created: "2026-12-14"
validated: "2026-12-16"
---

# Phase 13 — Validation Strategy

> Per-phase validation contract for feedback sampling during execution.

---

## Test Infrastructure

| Property | Value |
|----------|-------|
| **Framework** | Python stdlib `unittest` (pytest not installed) + Nix flake checks (incl. NixOS VM tests) |
| **Config file** | none — `tests/` package; Nix checks in `nix/checks.nix`, `nix/vm-test.nix` |
| **Quick run command** | `python -m unittest tests.test_notify tests.test_notify_differential` |
| **Full suite command** | `python -m unittest tests.test_notify tests.test_notify_differential tests.test_scheduled_state tests.test_run_scheduled tests.test_scheduled tests.test_scheduled_config tests.test_graph tests.test_evidence tests.test_packaged_smoke tests.test_inventory_config tests.test_repository_policy tests.test_credential_guard tests.test_acceptance_live` then `nix build .#checks.x86_64-linux.{operator-wrapper,settings-merge,vm-notify,vm,module-eval,unit-verify,module-assertions,vm-opnix,toml-loaders,opnix-contract,calendar} --no-link -L` (git flake, never `path:.`) |
| **Estimated runtime** | ~40 s Python (733 tests); Nix checks minutes when uncached (VM tests) |

---

## Sampling Rate

- **After every task commit:** Run the task's `<automated>` command (Per-Task map below)
- **After every plan wave:** Run the full Python suite plus the Nix checks touched by the wave
- **Before `/gsd-verify-work`:** Full suite must be green
- **Max feedback latency:** ~40 seconds (Python); Nix VM checks are wave-level

---

## Per-Task Verification Map

| Task ID | Plan | Wave | Requirement | Threat Ref | Secure Behavior | Test Type | Automated Command | File Exists | Status |
|---------|------|------|-------------|------------|-----------------|-----------|-------------------|-------------|--------|
| 13-01-01 | 01 | 1 | OPS-05, NOTIF-01, NOTIF-02 | T-13-01..07 | fresh failed record → exactly one plain-text email, saveToSentItems=false | unit/integration | `python -m unittest tests.test_notify tests.test_scheduled_state tests.test_run_scheduled tests.test_scheduled tests.test_scheduled_config tests.test_graph tests.test_evidence` | ✅ | ✅ green |
| 13-01-02 | 01 | 1 | OPS-05 | T-13-01..07 | `vicmap-notify-failure` packaged; optional `[notify]` table | unit + nix | `python -m unittest tests.test_packaged_smoke tests.test_scheduled_config tests.test_inventory_config`; `nix build .#checks.x86_64-linux.operator-wrapper .#checks.x86_64-linux.settings-merge --no-link -L` | ✅ | ✅ green |
| 13-01-03 | 01 | 1 | NOTIF-01, NOTIF-02 | T-13-01..07 | no partial trust; strict order IDs; bounded ASCII output | unit (TDD) | `python -m unittest tests.test_notify tests.test_scheduled_state` | ✅ | ✅ green |
| 13-02-01 | 02 | 2 | NOTIF-01, OPS-05 | T-13-08..12 | escalated/unescalated sections, hints, journal pointer end to end | integration | `python -m unittest tests.test_notify` | ✅ | ✅ green |
| 13-02-02 | 02 | 2 | NOTIF-03 | T-13-08..12 | fingerprint de-dup within renotify_days; only confirmed send records state; de-dup error still sends | unit (TDD) | `python -m unittest tests.test_notify tests.test_repository_policy` | ✅ | ✅ green |
| 13-03-01 | 03 | 3 | NOTIF-01 | T-13-13, T-13-14 | independent oracle agrees on every fact (differential) | differential | `python -m unittest tests.test_notify_differential -v` | ✅ | ✅ green |
| 13-03-02 | 03 | 3 | NOTIF-01 | T-13-13, T-13-14 | poisoned fields redacted; line grammar; stale never leaks; mutants killed | differential/mutation | `python -m unittest tests.test_notify_differential -v` | ✅ | ✅ green |
| 13-03-03 | 03 | 3 | NOTIF-03 | T-13-13, T-13-14 | de-dup oracle + fingerprint sensitivity/invariance properties | differential/property | `python -m unittest tests.test_notify_differential tests.test_notify` | ✅ | ✅ green |
| 13-04-01 | 04 | 2 | MOD-06, OPS-05, NOTIF-02 | T-13-15..19 | retries exhaust, then notify unit runs notifier exactly once | NixOS VM | `nix build .#checks.x86_64-linux.vm-notify .#checks.x86_64-linux.vm .#checks.x86_64-linux.module-eval .#checks.x86_64-linux.unit-verify .#checks.x86_64-linux.module-assertions .#checks.x86_64-linux.settings-merge --no-link -L` | ✅ | ✅ green |
| 13-04-02 | 04 | 2 | OPS-05 | T-13-15..19 | timeout (143/SIGKILL) never retried; success sends nothing | NixOS VM | `nix build .#checks.x86_64-linux.vm-notify .#checks.x86_64-linux.vm-opnix --no-link -L` | ✅ | ✅ green |
| 13-05-01 | 05 | 3 | MOD-06, NOTIF-02 | T-13-20..23 | eval refuses sending mailbox as recipient; notify assertions + retry pins | nix eval | `nix build .#checks.x86_64-linux.module-assertions .#checks.x86_64-linux.module-eval .#checks.x86_64-linux.settings-merge --no-link -L` | ✅ | ✅ green |
| 13-05-02 | 05 | 3 | CRED-02 | T-13-20..23 | rendered `[notify]` passes real loader; notify unit shares opnix secrets + scoped refs | nix check | `nix build .#checks.x86_64-linux.toml-loaders .#checks.x86_64-linux.unit-verify .#checks.x86_64-linux.opnix-contract --no-link -L` | ✅ | ✅ green |
| 13-05-03 | 05 | 3 | MOD-06 | T-13-20..23 | retry window contains chain (µs boundaries); journal pointer time parses | nix check + VM | `nix build .#checks.x86_64-linux.calendar .#checks.x86_64-linux.module-eval .#checks.x86_64-linux.module-assertions .#checks.x86_64-linux.vm-notify --no-link -L` | ✅ | ✅ green |
| 13-06-01 | 06 | 4 | CRED-02, OPS-05 | T-13-24..27 | acceptance probe vs fake Graph writes redacted record; old-credential guard | unit | `python -m unittest tests.test_credential_guard tests.test_acceptance_live -v` | ✅ | ✅ green |
| 13-06-02 | 06 | 4 | CRED-02 | T-13-24..27 | live tenant acceptance (no Entra consent, RBAC propagation) | manual (operator) | see Manual-Only; live test skips without `_RUN_FLAG` | ✅ | ✅ green (recorded) |
| 13-06-03 | 06 | 4 | CRED-02 | T-13-24..27 | AC-1..8 decided; ACCEPTANCE.json schema, int codes, no `@` | artifact check | `grep -cE "^\| AC-[1-8] .*\| (PASS\|FAIL) \|$" 13-LIVE-VERIFICATION.md` (=8); JSON schema one-liner from 13-06-PLAN | ✅ | ✅ green |

*Status: ⬜ pending · ✅ green · ❌ red · ⚠️ flaky*

---

## Wave 0 Requirements

Existing infrastructure covers all phase requirements.

---

## Manual-Only Verifications

| Behavior | Requirement | Why Manual | Test Instructions |
|----------|-------------|------------|-------------------|
| Scoped credential reads/sends only as its own mailbox against the real tenant (202/403 probes, notifier send) | CRED-02 | Requires live Graph tenant + operator-held scoped credential; Exchange RBAC propagation is tenant-side | Operator runs `tests/test_acceptance_live.py` with the run flag set per 13-LIVE-VERIFICATION.md runbook. Done 2026-12-16: AC-1..AC-8 all PASS, recorded in 13-ACCEPTANCE.json |

---

## Validation Sign-Off

- [x] All tasks have `<automated>` verify or Wave 0 dependencies
- [x] Sampling continuity: no 3 consecutive tasks without automated verify
- [x] Wave 0 covers all MISSING references
- [x] No watch-mode flags
- [x] Feedback latency < 40s (Python quick loop)
- [x] `nyquist_compliant: true` set in frontmatter

**Approval:** approved 2026-12-16

## Validation Audit 2026-12-16

| Metric | Count |
|---|---|
| Gaps found | 0 |
| Resolved | 0 |
| Escalated | 0 |
