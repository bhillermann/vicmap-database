---
phase: "13"
slug: "scoped-credential-and-failure-email"
status: verified
# threats_open = count of OPEN threats at or above workflow.security_block_on severity (the blocking gate)
threats_open: 0
asvs_level: 1
created: "2026-12-17"
---

# Phase 13 — Security

> Per-phase security contract: threat register, accepted risks, and audit trail.

---

## Trust Boundaries

| Boundary | Description | Data Crossing |
|----------|-------------|---------------|
| last-run.json -> notifier | a file written by the run (or left stale by a killed run) is re-read by another process | run outcome record; re-validated, untrusted |
| systemd MONITOR_* env -> notifier | values set by PID 1, re-validated before use | invocation ID, service result, exit status |
| notifier -> Microsoft Graph | the email leaves the host | failure summary (codes, order IDs, timestamps); no secrets |
| O365 SDK logging -> journal | the SDK logs request URLs on errors | mailbox address (suppressed) |
| notify-state.json -> notifier | the notifier's own earlier write, re-read and re-validated | de-dup fingerprint and send time |
| systemd PID 1 -> notify unit | PID 1 decides when the notifier runs | OnFailure= trigger |
| main service -> notify unit | one unit's failure triggers the other; never the reverse | unit state only |
| host NixOS config -> module | operator notify and retry options enter evaluation | recipients, label, retry timings |
| rendered TOML (store) -> loader | world-readable store file read by the notifier | recipient addresses (not secrets) |
| operator dev shell -> Microsoft Graph | live probes use the scoped registration | probe mail to the operator's own recipient |
| operator paste -> repository | evidence crosses into tracked files | status codes and placeholders only |
| Exchange RBAC / Entra -> registration | credential reach is decided outside the repository | tenant permissions |

---

## Threat Register

| Threat ID | Category | Component | Severity | Disposition | Mitigation | Status |
|-----------|----------|-----------|----------|-------------|------------|--------|
| T-13-01 | Information disclosure | notify.compose / render | high | mitigate | only values re-validated by `parse_last_run`/`read_monitor` are rendered (`vicmap_acquire/notify.py`, `scheduled_state.py`); independent oracle in `tests/test_notify_differential.py` | closed |
| T-13-02 | Tampering | stale or forged last-run.json | medium | mitigate | `invocation_id` bound to `MONITOR_INVOCATION_ID` (`notify.py`); any fault reads as stale | closed |
| T-13-03 | Information disclosure | O365 SDK error logging | medium | mitigate | `_suppress_provider_logging()` called before account construction (`notify.py`, `graph.py`) | closed |
| T-13-04 | Repudiation | Message.send() result misread | high | mitigate | `return result is True` (`notify.py:777`); anything else is `notify_send_failed`, exit 1 | closed |
| T-13-05 | Denial of service | mail loop to the sending mailbox | medium | mitigate | `load_notify_config` refuses a recipient casefold-equal to the mailbox (`config.py`); module assertion (`nix/module.nix`) | closed |
| T-13-06 | Tampering | recipient header injection | low | mitigate | strict plain-address pattern, 1..10 distinct (`config.py`, WR-04 hardened; `tests/test_notify_recipient_pattern.py`) | closed |
| T-13-07 | Denial of service | duplicate email from SDK retries | low | mitigate | `request_retries=0` (`notify.py`) | closed |
| T-13-08 | Information disclosure | HINTS / journal pointer | medium | mitigate | fixed hint table under a charset rule, `HintTableTest` (`tests/test_notify.py`); WR-03 generic-hint fallback | closed |
| T-13-09 | Denial of service | repeated failure emails | medium | mitigate | fingerprint de-dup with `renotify_days` interval (`notify.py`) | closed |
| T-13-10 | Repudiation | de-dup suppressing a new failure | high | mitigate | full fingerprint; unreadable/future state sends; healthy run resets (`notify.py:695-705`) | closed |
| T-13-11 | Tampering | notify-state.json edited to suppress mail | low | accept | see Accepted Risks AR-13-01 | closed |
| T-13-12 | Denial of service | unbounded lists in the body | low | mitigate | `MAX_LISTED_ORDER_IDS` cap (`notify.py`) | closed |
| T-13-13 | Information disclosure | redaction regression unnoticed | high | mitigate | independent oracle with planted sentinels and compose mutants (`tests/test_notify_differential.py`) | closed |
| T-13-14 | Repudiation | de-dup boundary regression | medium | mitigate | microsecond boundary oracle plus de-dup mutants (`tests/test_notify_differential.py`) | closed |
| T-13-15 | Denial of service | OnFailure= on every attempt | high | mitigate | `RestartMode=direct` (`nix/module.nix`); vm-notify counts one start per chain | closed |
| T-13-16 | Denial of service | timed-out run retried into next night | high | mitigate | `RestartPreventExitStatus` (`nix/module.nix`); VM scenarios B and C | closed |
| T-13-17 | Repudiation | notify unit looping or masking failure | high | mitigate | notify unit has no OnFailure/Restart/timer; VM asserts `start-limit-hit` (`nix/vm-test.nix`, `nix/checks.nix`) | closed |
| T-13-18 | Information disclosure | notify unit receives all five secrets | low | accept | see Accepted Risks AR-13-02 | closed |
| T-13-19 | Denial of service | retries never exhaust, no email | medium | mitigate | `retryWindow` sizing and build-time check (`nix/module.nix`, WR-01 hardened) | closed |
| T-13-20 | Tampering | malformed / injected / self recipients | medium | mitigate | evaluation assertions mirror the loader and refuse `settings.mailbox.address` (`nix/module.nix`); refusal rows in `nix/checks.nix` | closed |
| T-13-21 | Denial of service | retry window smaller than chain | high | mitigate | `retryWindowCheck` in `system.checks` (`nix/module.nix`, `nix/checks.nix`) | closed |
| T-13-22 | Information disclosure | recipients in world-readable store TOML | low | accept | see Accepted Risks AR-13-03 | closed |
| T-13-23 | Elevation of privilege | notify unit drifting to broader credential | medium | mitigate | opnix-contract pins `vicmap_database_365_credentials` (`nix/secrets.nix`, `nix/checks.nix`) | closed |
| T-13-24 | Information disclosure | acceptance evidence leaking addresses/IDs/tokens | high | mitigate | record built from int codes and placeholders; sentinel and "@" gates (`tests/test_acceptance_live.py`) | closed |
| T-13-25 | Elevation of privilege | registration broader than one mailbox | high | mitigate | live 403 probes on another mailbox (`tests/test_acceptance_live.py`); 13-ACCEPTANCE.json records 403/403; UAT test 1 | closed |
| T-13-26 | Information disclosure | old tenant-wide credential still referenced | high | mitigate | `OldCredentialGuardTest`, `ScopedReferenceTest` (`tests/test_credential_guard.py`) | closed |
| T-13-27 | Spoofing | probe mail reaching a third party | low | mitigate | every probe goes to the operator's run-time recipient (`tests/test_acceptance_live.py`) | closed |
| T-13-SC | Tampering | npm/pip/cargo installs | low | accept | see Accepted Risks AR-13-04 | closed |

*Status: open · closed · open — below high threshold (non-blocking)*
*Severity: critical > high > medium > low — only open threats at or above workflow.security_block_on count toward threats_open*
*Disposition: mitigate (implementation required) · accept (documented risk) · transfer (third-party)*

---

## Accepted Risks Log

| Risk ID | Threat Ref | Rationale | Accepted By | Date |
|---------|------------|-----------|-------------|------|
| AR-13-01 | T-13-11 | notify-state.json lives in the 0750 service-user state directory; anyone able to write it already controls the service; a malformed file sends | plan 13-02 | 2026-12-14 |
| AR-13-02 | T-13-18 | same service user and trust boundary as the batch (D-217); the notifier reads only the three O365 names; splitting the secret source would break the one-definition rule | plan 13-04 | 2026-12-14 |
| AR-13-03 | T-13-22 | recipient addresses are not secrets (the mailbox address is already in vicmap.toml); MOD-04 secret-key and URL-credential assertions still apply | plan 13-05 | 2026-12-14 |
| AR-13-04 | T-13-SC | no package installs; O365 2.1.0 already vendored by hash; no flake input or lock change | plans 13-01..06 | 2026-12-14 |

*Accepted risks do not resurface in future audit runs.*

---

## Security Audit Trail

| Audit Date | Threats Total | Closed | Open | Run By |
|------------|---------------|--------|------|--------|
| 2026-12-17 | 28 | 28 | 0 | /gsd-secure-phase (ASVS L1, register authored at plan time; grep-depth evidence) |

---

## Sign-Off

- [x] All threats have a disposition (mitigate / accept / transfer)
- [x] Accepted risks documented in Accepted Risks Log
- [x] `threats_open: 0` confirmed
- [x] `status: verified` set in frontmatter

**Approval:** verified 2026-12-17
