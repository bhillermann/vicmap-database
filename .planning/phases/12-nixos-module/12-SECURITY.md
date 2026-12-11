---
phase: "12"
slug: "nixos-module"
status: verified
# threats_open = count of OPEN threats at or above workflow.security_block_on severity (the blocking gate)
threats_open: 0
asvs_level: 1
created: "2026-12-11"
---

# Phase 12 — Security

> Per-phase security contract: threat register, accepted risks, and audit trail.
> Register authored at plan time (12-01..12-06 `<threat_model>`); verified at ASVS L1 (grep-depth evidence plus the green flake checks, the 2637-test suite and the live SC5 run).

---

## Trust Boundaries

| Boundary | Description | Data Crossing |
|----------|-------------|---------------|
| NixOS evaluation → /nix/store | module options are rendered into world-readable store paths | settings (must be non-secret), unit text |
| opnix → unit | secrets reach the service only as `LoadCredential=` files | O365 / DB credentials (secret) |
| operator (sudo) → transient unit | `sudo vicmap-database <cmd>` runs through `systemd-run` with the unit's sandbox | operator argv, drop-folder zips |
| service → state dir | service writes reports, `last-run.json`, `standing.json` | closed-vocabulary run state |
| work server → operator record | live evidence copied into `12-LIVE-VERIFICATION.md` | counts, codes, sha256 prefixes only |

---

## Threat Register

| Threat ID | Category | Component | Severity | Disposition | Mitigation | Status |
|-----------|----------|-----------|----------|-------------|------------|--------|
| T-12-01 | Repudiation | `.batch.lock` stand-down | medium | mitigate | `write_state = False` on `_STOOD_DOWN` (`vicmap_acquire/scheduled.py`); subprocess + call-level tests; VM lock-sharing step (12-05) | closed |
| T-12-02 | Information disclosure | reports / standing.json at 0640 | low | accept | see Accepted Risks AR-01 | closed |
| T-12-03 | Information disclosure | lock and download temp files | low | mitigate | only `REPORT_FILE_MODE`/`STANDING_MODE` changed; 0600 pins in test_runlock / test_download unchanged and green | closed |
| T-12-04 | Information disclosure | settings / environmentFile in /nix/store | high | mitigate | `environmentFile` rendered only as a path; `module-assertions`, `planted-secret` checks green | closed |
| T-12-05 | Tampering | `vicmap.toml` symlink | low | accept | see AR-02 | closed |
| T-12-06 | Denial of service | boot start / rebuild mid-batch | high | mitigate | `wantedBy = [ ]`, `restartIfChanged = false`, `stopIfChanged = false` in `nix/module.nix`; VM asserts; live: no catch-up at activation | closed |
| T-12-07 | Information disclosure | state dir root 0755 before first start | medium | mitigate | tmpfiles `d` 0750 rule; VM asserts owner/mode | closed |
| T-12-08 | Elevation of privilege | service process tree | high | mitigate | shared hardening block (`NoNewPrivileges`, empty `CapabilityBoundingSet`, `ProtectSystem=strict`, …); `unit-verify` exposure 3.0 ≤ 3.5; live `systemctl cat` shows the block | closed |
| T-12-09 | Information disclosure | settings keys rendered to the store | high | mitigate | nested-key denylist assertion + planted-key fixtures (`module-assertions`). Residual: code review WR-01 — denylist is name-based and misses some names and URL-embedded passwords (tracked in 12-REVIEW-DISPOSITION.md) | closed |
| T-12-10 | Information disclosure | environmentFile into /nix/store | high | mitigate | absolute, no string context (`hasContext`), not under `storeDir`; fixtures for writeText / relative / dash-prefixed | closed |
| T-12-11 | Tampering | dropDir overlapping pipeline output | high | mitigate | eval assertion mirroring D-135/D-152 plus runtime validator (see also WR-03 for non-overlap edge paths) | closed |
| T-12-12 | Denial of service | invalid OnCalendar / timeout | medium | mitigate | `scheduleCheck` in `system.checks`; `calendar` check with negative controls (WR-02: `randomizedDelaySec` not covered) | closed |
| T-12-13 | Tampering | operators writing the drop folder | low | accept | see AR-03 | closed |
| T-12-14 | Tampering | wrapper `--config` override | high | mitigate | `--c..--config` (± `=value`, any position) refused before `systemd-run`; `operator-wrapper` check; live refusal exit 2 | closed |
| T-12-15 | Elevation of privilege | hand runs as root / unsandboxed | high | mitigate | sudo-only, root check, `systemd-run` with the unit's sandbox (parity-checked); VM identity probe equal field by field | closed |
| T-12-16 | Information disclosure | secrets in argv / Environment= / store | high | mitigate | `vicmap-with-secrets` reads `$CREDENTIALS_DIRECTORY`, never echoes; `planted-secret` check; VM runtime scan | closed |
| T-12-17 | Denial of service | opnix restart kills a running batch | high | mitigate | assertion that the unit is in no opnix restart list; `opnix-contract` check; live OBS-2 partial (restart after run did not start the unit) | closed |
| T-12-18 | Spoofing | opnix exits 0 without secrets | medium | mitigate | empty credential → `preflight_failed` / `secrets_missing` (VM vm-opnix) | closed |
| T-12-19 | Tampering | subcommand / shell injection | medium | mitigate | fixed case table, argv straight to `systemd-run`, never `sh -c`; unknown names refused | closed |
| T-12-20 | Elevation of privilege | wrapper sandbox drift | high | mitigate | VM identity probe: CapBnd/CapEff/CapPrm 0, Seccomp 2, equal to the unit; live OBS-1 AF_NETLINK refused | closed |
| T-12-21 | Information disclosure | runtime secrets in state / journal / argv | high | mitigate | VM planted-value scan over unit dirs, state dir, `systemctl show`, journal, `/proc/*/cmdline` with positive controls | closed |
| T-12-22 | Elevation of privilege | enabling MDWE / SystemCallFilter without evidence | medium | mitigate | SCHED-F2 probe non-gating; module sets neither directive | closed |
| T-12-23 | Spoofing | opnix succeeds without a credential | medium | mitigate | VM steps (b)/(c): fail closed (credential setup failure 243, or `secrets_missing`) | closed |
| T-12-24 | Information disclosure | old tenant-wide credential on the server | high | mitigate | module defaults point at the scoped `vicmap_database_365_credentials` item; live SC5-8 prefixes differ (765632e16fed ≠ 716af9f14044) | closed |
| T-12-25 | Information disclosure | live record leaking secrets / IDs | medium | mitigate | closed-vocabulary only; GUID-shape grep on `12-LIVE-VERIFICATION.md` returns 0 | closed |
| T-12-26 | Denial of service | expired orders escalating as standing actions | low | mitigate | D-233 drop before first start; SC5-4 PASS | closed |
| T-12-27 | Denial of service | timer fires before the supervised run | low | mitigate | hand run before 02:00; operator confirmed no catch-up at activation | closed |
| T-12-SC | Tampering | package installs / new inputs | low | accept | see AR-04 | closed |

*Status: open · closed · open — below high threshold (non-blocking)*
*Severity: critical > high > medium > low — only open threats at or above workflow.security_block_on count toward threats_open*
*Disposition: mitigate (implementation required) · accept (documented risk) · transfer (third-party)*

---

## Accepted Risks Log

| Risk ID | Threat Ref | Rationale | Accepted By | Date |
|---------|------------|-----------|-------------|------|
| AR-01 | T-12-02 | report and standing files hold closed-vocabulary values and validated order IDs only (D-208/D-209); no secret in the state dir (D-222); group is the operators set | planned disposition, 12-01-PLAN (operator-approved) | 2026-12-08 |
| AR-02 | T-12-05 | link target is a read-only store file; the service user already controls its own state dir | planned disposition, 12-02-PLAN | 2026-12-08 |
| AR-03 | T-12-13 | operators are a deliberate privilege boundary (D-222); extraction ceilings and drop-dir symlink refusal stay in force | planned disposition, 12-03-PLAN | 2026-12-08 |
| AR-04 | T-12-SC | no package installs, no new flake inputs, no flake.lock change; opnix input is the already-locked rev | planned disposition, 12-01..12-06 PLANs | 2026-12-08 |

*Accepted risks do not resurface in future audit runs.*

---

## Security Audit Trail

| Audit Date | Threats Total | Closed | Open | Run By |
|------------|---------------|--------|------|--------|
| 2026-12-11 | 28 | 28 | 0 | secure-phase (orchestrator, ASVS L1 short-circuit) |

---

## Sign-Off

- [x] All threats have a disposition (mitigate / accept / transfer)
- [x] Accepted risks documented in Accepted Risks Log
- [x] `threats_open: 0` confirmed
- [x] `status: verified` set in frontmatter

**Approval:** verified 2026-12-11
