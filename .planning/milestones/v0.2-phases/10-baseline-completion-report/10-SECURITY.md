---
phase: "10"
slug: "baseline-completion-report"
status: verified
# threats_open = count of OPEN threats at or above workflow.security_block_on severity (the blocking gate)
threats_open: 0
asvs_level: 1
created: "2026-11-30"
---

# Phase 10 — Security

> Per-phase security contract: threat register, accepted risks, and audit trail.

---

## Trust Boundaries

| Boundary | Description | Data Crossing |
|----------|-------------|---------------|
| Graph scan (O365, read-only but tenant-wide) → order set | The unchanged inventory scan decides which orders are in scope; only exact downloadable/expired rows reach the seams | see plan threat models |
| vicmap_audit (loader, read-only transaction) → verdict | Ownership, publication markers, loaded counts and run history read SELECT-only | see plan threat models |
| Reader login (vicmap_reader) → verdict | The readability proof: row read, GiST probe, denied zero-row insert, reltuples estimate; rolled back per step and per table | see plan threat models |
| Concurrent batch → check | A mid-publish state must never be reported as final; passive pg_locks probe before the scan and after the proof | see plan threat models |
| Check → operator output and reports | stdout/stderr closed-vocabulary lines, reports/<ts>/inventory.json and completion.json | see plan threat models |
| Environment → check | The two database passwords and the O365 credential (read-only but tenant-wide), environment only | see plan threat models |
| Test process → local dev database | Live tests at 127.0.0.1 with pid-scoped livetest_* objects only; never the work server | see plan threat models |
| Live output → 10-05-SUMMARY.md, 10-VERIFICATION.md | Committed planning records: counts, closed reasons and folder names only | see plan threat models |

---

## Threat Register

Built from the `<threat_model>` blocks of 10-01..10-05 and verified against HEAD d032bd7, after the code-review fixes WR-01..WR-03. The audit was static (gsd-security-auditor); per-threat file:line and test evidence is in the audit return summarised below. The review-time amendments (10-CONTEXT D-189/D-190) supersede the literal plan wording of T-10-19: a refused reader login is `reader_login_failed` (exit 1, report names every order), and any other reader connect fault is `db_connection_failed` (exit 1, no report). Neither path can produce a false complete.

| Threat ID | Category | Component | Severity | Disposition | Mitigation | Status |
|-----------|----------|-----------|----------|-------------|------------|--------|
| T-10-01 | Spoofing | completion.decide_order | high | mitigate | Complete only on the published path with a marker, matching OID and a passing reader proof per table; the last run is never consulted there; tests include a ledger that says published with a failing proof | closed |
| T-10-02 | Information disclosure | check_baseline.py output, completion.json | high | mitigate | Only SuccessEvent/SafeFailure lines; every report scalar through evidence validators and closed sets; ASCII refusal; canary test over stdout, stderr and completion.json | closed |
| T-10-03 | Tampering | check_baseline.py, completion.py | medium | mitigate | Source-scan test mirrors show_audit's forbidden list; seams are read-only callables; files are written only under reports/<ts>/ | closed |
| T-10-04 | Tampering | run_completion_check lock probes | high | mitigate | Lock probed before the scan and after the reader proof; held gives batch_lock_held, no report, exit 1 (D-190) | closed |
| T-10-05 | Repudiation | completion_exit_code | medium | mitigate | Zero in-scope orders exits 1 and reads incomplete (D-189); the finished-event validator refuses result complete with order_count 0 | closed |
| T-10-06 | Spoofing | informational orders and untrusted references | medium | mitigate | Only exact-type downloadable/expired rows reach the seams; a test proves an untrusted reference is never read or proved (INV-05) | closed |
| T-10-07 | Tampering | write_completion_report | low | mitigate | Same-directory temp file, fsync, os.link commit that never overwrites; the directory is created exist_ok=False by the inventory writer | closed |
| T-10-08 | Repudiation | assemble_completion_report | medium | mitigate | Raises when entries omit or add an order relative to the scan's in-scope set (PROHIB-44) | closed |
| T-10-09 | Elevation of privilege | publish.verify_reader_tables insert probe | high | mitigate | Per-table zero-row insert; only InsufficientPrivilege counts as denied; success or IntegrityError records write_denied False; live INSERT-granted case and has_table_privilege oracle | closed |
| T-10-10 | Tampering | read_completion_audit, verify_reader_tables | medium | mitigate | Names validated by evidence._require_order_id, _require_target_table and staging._identifier before any SQL; identifiers only via sql.Identifier; values bound | closed |
| T-10-11 | Spoofing | verify_reader_tables transaction handling | high | mitigate | Rollback after every table and every per-table error; live middle-revoked case proves the third table still reads correctly | closed |
| T-10-12 | Denial of service | read_completion_audit | medium | mitigate | No count statement (recording-cursor test); the policy's statement and lock timeouts bound every statement | closed |
| T-10-13 | Denial of service | read_batch_lock_held | medium | mitigate | A pid-less pg_locks SELECT only; never pg_try_advisory_lock; live test proves visibility without taking the key | closed |
| T-10-14 | Tampering | tests/test_completion_live.py | high | mitigate | Only pid-scoped livetest_* objects are committed and dropped; audit rows stay in a rolled-back transaction; _require_livetest_target guard; pid-derived lock key asserted unequal to BATCH_LOCK_KEY; never vicmap.* or the work server | closed |
| T-10-15 | Information disclosure | reader and audit failures | low | mitigate | Driver text discarded (ReaderRoleUnavailable and ReaderVerificationFailed raised from None); per-table failures are closed literals | closed |
| T-10-16 | Spoofing | production_completion_runtime password intake | high | mitigate | VICMAP_DB_PASSWORD and VICMAP_READER_PASSWORD read only from environ, both required before any config read or connection; never argv or config; config_invalid otherwise | closed |
| T-10-17 | Denial of service | production_completion_runtime | medium | mitigate | No file lock, no advisory lock, no call to batch.production_runtime or _RunLocks (source-scan test); a visible batch lock refuses instead of blocking (live test) | closed |
| T-10-18 | Tampering | tests/test_completion_live.py end-to-end tests | high | mitigate | Audit rows only in a rolled-back transaction read in read-only mode; only pid-scoped livetest_* objects committed and dropped; before/after counts of every vicmap_audit table equal | closed |
| T-10-19 | Repudiation | reader login failure | medium | mitigate | ReaderRoleUnavailable makes every published-path order reader_login_failed with check_reader_access and exit 1; the report still names each order | closed |
| T-10-20 | Information disclosure | seam failure mapping | low | mitigate | AuditFailure codes become CompletionFailure with the same closed code; no driver text; canary checks in the end-to-end test | closed |
| T-10-21 | Spoofing | completion.decide_order | high | mitigate | Independent oracle over enumeration and fuzz with leak 0 and strand 0; twelve mutants each caught | closed |
| T-10-22 | Tampering | tests/test_completion_differential.py | medium | mitigate | ImportIndependenceTest (ast) forbids importing completion's enums, constants or helpers, so the oracle cannot share the code's blind spot | closed |
| T-10-23 | Repudiation | completion.estimate_state | medium | mitigate | Literal anchors at exactly 5 percent, one row over, -1 and None for both the code and the oracle (D-186) | closed |
| T-10-24 | Tampering | live proof execution | high | mitigate | Only the operator runs check_baseline.py; the executor runs read-only SELECTs on the local dev database only (PROHIB-47) | closed |
| T-10-25 | Information disclosure | 10-05-SUMMARY.md | medium | mitigate | Counts, closed reasons and folder names only; no path, URL, Graph message ID, DSN, host or password; the O365 credential described as read-only but tenant-wide (PROHIB-48) | closed |
| T-10-26 | Repudiation | live result | medium | mitigate | The pre-run and post-run read-only snapshots must match, proving the check wrote nothing (D-181) | closed |
| T-10-SC | Tampering | package installs | low | accept | This plan installs no package; nothing to verify | closed |

*Status: open · closed · open — below high threshold (non-blocking)*
*Severity: critical > high > medium > low — only open threats at or above workflow.security_block_on count toward threats_open*
*Disposition: mitigate (implementation required) · accept (documented risk) · transfer (third-party)*

### Evidence notes

- **T-10-21 (mutants):** the twelve-mutant script from 10-04 is not committed. The verifier independently re-ran four mutants (all caught), and committed anchor tests cover each mutant class.
- **T-10-26 (read-only proof):** the 10-05 pre/post snapshots were identical (78 tables in vicmap; order_layers 78 rows / 28 orders; publication 118; staging_validation 118; no advisory lock). After the post-fix operator re-run of 2026-11-30 (report 20261129T212119566365Z), the orchestrator took a further read-only snapshot of the local dev database inside a `BEGIN READ ONLY` transaction. It gave the same six values.
- **T-10-02/15/20 after WR-03:** the driver message is lowercased into a local that computes a bool only. Both new raises use `from None`, and the CLI prints only closed `ReasonCode` values.

---

## Accepted Risks Log

| Risk ID | Threat Ref | Rationale | Accepted By | Date |
|---------|------------|-----------|-------------|------|
| AR-P10-01 | T-10-SC (x5) | No new packages: stdlib (`re` added to publish.py) and in-repo modules only. No requirements, pyproject, flake or lock file changed in Phase 10. | operator (plan time), re-checked by audit | 2026-11-30 |
| AR-P10-02 | T-10-19 (residual, review IN-07) | Refused-login detection falls back to English `FATAL:` text, because libpq connect errors carry no SQLSTATE. On a non-English server a refused login reads as `db_connection_failed`. That is still exit 1 and never a false complete. | operator (10-VERIFICATION human item 2) | 2026-11-30 |
| AR-P10-03 | T-10-05 (residual, review IN-09) | Unclassified allowlisted mail fails the check closed, with no acknowledgement path. This trades availability for safety; the live count is 0. | operator (plan default, review fix WR-01) | 2026-11-30 |
| AR-P10-04 | T-10-16 | The O365 credential is read-only but tenant-wide. It goes only from the environment to the unchanged GraphMailbox and is never printed. Carries forward AR-P9-03. | operator (plan time), re-checked by audit | 2026-11-30 |

Open info items from the code review (non-blocking, accepted in 10-REVIEW-DISPOSITION.md): IN-01 (the lock probe has no database filter; it fails safe), IN-02, IN-03, IN-04 (no defence-in-depth re-check of a complete order's tables in the validators), IN-05, IN-07, IN-08 (`COMPLETION_REPORT_SCHEMA_VERSION` is still 1; matters to the first consumer, OPS-05) and IN-09.

---

## Security Audit Trail

| Audit Date | Threats Total | Closed | Open | Run By |
|------------|---------------|--------|------|--------|
| 2026-11-30 | 27 | 27 | 0 | gsd-security-auditor (sonnet), HEAD d032bd7 |

---

## Sign-Off

- [x] All threats have a disposition (mitigate / accept / transfer)
- [x] Accepted risks documented in Accepted Risks Log
- [x] threats_open: 0 confirmed
- [x] `status: verified` set in frontmatter

**Approval:** verified 2026-11-30
