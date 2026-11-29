---
phase: "7"
slug: "audit-foundation-and-legacy-adoption"
status: verified
# threats_open = count of OPEN threats at or above workflow.security_block_on severity (the blocking gate)
threats_open: 0
asvs_level: 1
created: "2026-11-09"
---

# Phase 7 — Security

> Per-phase security contract: threat register, accepted risks, and audit trail.

---

## Trust Boundaries

| Boundary | Description | Data Crossing |
|----------|-------------|---------------|
| Superuser → `vicmap_audit` DDL | v2 tables created only by the operator running `db/provision_vicmap_audit_v2.sql` by hand (D-114/D-126); no code path runs DDL | Schema, grants |
| Loader → audit tables | `vicmap_loader` holds SELECT and INSERT only; the tables are append-only (D-115) | Ownership, adoption, audit rows |
| Run manifests / inventory report → owner suggestion | Files on disk are untrusted input. A manifest counts only with a matching digest sidecar, and the inventory only annotates the suggestion | Order IDs, run names, statuses |
| Operator terminal → adoption | Only a typed `accept` in a real TTY adopts a table; `--list` writes nothing | Per-table decision |
| Promote path → live `vicmap` tables | The ownership guard runs before any DDL; refusals roll back | Table replacement |
| Live tests → real database | The test DSN is the real database; tests use only pid-scoped `livetest_*` objects and clean them up | Throwaway tables and rows |
| O365 credential (read-only, tenant-wide) → mailbox | Used only by the existing `read_mailbox.py` at D-129 | Mail metadata, artifact download |

---

## Threat Register

| Threat ID | Category | Component | Severity | Disposition | Mitigation | Status |
|-----------|----------|-----------|----------|-------------|------------|--------|
| T-07-01 | Tampering | `audit.claim_targets` / `order_layers` | high | mitigate | `target_table` PRIMARY KEY; `ON CONFLICT DO NOTHING RETURNING`; lost race re-reads the owner and refuses; model oracle + live race test | closed |
| T-07-02 | Repudiation | v2 audit tables | high | mitigate | Exact SELECT+INSERT grants, reader never named; live UPDATE/DELETE/TRUNCATE denied; no such statement in production code | closed |
| T-07-03 | Tampering | provisioning into the wrong database | medium | mitigate | Leading `DO $guard$` requires `vicmap_audit.publication`; `ON_ERROR_STOP` + single transaction | closed |
| T-07-04 | Information Disclosure | `audit.py` failures | medium | mitigate | Argument-free failures rendering only their code; driver errors dropped `from None`; no-leak test | closed |
| T-07-05 | Tampering | live tests against the real DB | high | mitigate | pid-scoped `livetest_*` names, `_require_livetest_target` rejects `vmadd_address`; cleanup by name; rollbacks | closed |
| T-07-06 | Tampering | SQL composition | low | mitigate | `sql.SQL`/`sql.Identifier` + binds only; validated inputs; DDL CHECK regexes | closed |
| T-07-07 | Spoofing | `adoption.collect_manifest_evidence` | high | mitigate | Digest sidecar verified first; names must match directories; unreadable/hostile manifests skipped and counted | closed |
| T-07-08 | Spoofing | `adoption.suggest_owner` | medium | mitigate | Conflicting tier gives no suggestion and lists competitors; `accept` needs a suggestion | closed |
| T-07-09 | Tampering | `run_root` / `report_root` traversal | low | accept | See AR-P7-01 | closed |
| T-07-10 | Information Disclosure | suggestion output | low | mitigate | Only validated IDs and enums; status re-derived through an allowlist | closed |
| T-07-11 | Tampering | `audit.adopt_table` (TOCTOU) | high | mitigate | `LOCK ... IN SHARE MODE`, re-check OID, exact count, geometry, digest; any change rolls back as changed-since-shown | closed |
| T-07-12 | Denial of Service | SHARE lock vs QGIS readers | medium | mitigate | Prompt finishes before the transaction; short transaction; `lock_timeout`; lock failure is a read failure | closed |
| T-07-13 | Repudiation | adoption asserting provenance | high | mitigate | No publication reference in `audit.py` (AST test); live test proves no marker | closed |
| T-07-14 | Elevation of Privilege | D-126 by-hand provisioning | medium | mitigate | Commented verification block with expected values; operator results (a)–(f) recorded | closed |
| T-07-15 | Information Disclosure | SafeFailure `target_table` / `owner_order_id` | low | mitigate | Both validated; exact key set pinned by tests | closed |
| T-07-16 | Tampering | silent replace of an unowned live table | high | mitigate | `claim_targets` after `SELECT version()`, before the only DROP; both promote callers covered; AST placement + live D-127 tests | closed |
| T-07-17 | Tampering | cross-order overwrite | high | mitigate | `TargetOwnedByOtherOrder` hard stop naming both orders | closed |
| T-07-18 | Denial of Service | opposite-order multi-layer claims | low | mitigate | Targets claimed in sorted order; residual deadlock fails closed | closed |
| T-07-19 | Denial of Service | unprovisioned/ungranted `order_layers` | medium | mitigate | One combined PROMOTE precheck → `db_audit_privilege_denied` with provisioning hint | closed |
| T-07-20 | Tampering | live publish tests on the real DB | high | mitigate | Live-name guard, owner cleanup in every live class, post-suite checks (dev-time 4-row leak cleaned and fixed) | closed |
| T-07-21 | Spoofing | scripted auto-accept | high | mitigate | TTY refusal before any I/O; exact `accept` only; EOF never adopts; typed-ahead input flushed (WR-03) | closed |
| T-07-22 | Spoofing | mistyped override order ID | medium | mitigate | Strict ID shape, command words refused, second `accept` naming the order | closed |
| T-07-23 | Tampering | `--list` | medium | mitigate | Returns before any adopt path; read-only session; tests assert no adopt call | closed |
| T-07-24 | Information Disclosure | listing and events | low | mitigate | Validated scalars only; unprintable names/statuses never echoed; password from env only | closed |
| T-07-25 | Spoofing | D-128 mis-attribution | high | mitigate | Under-lock re-check, TTY + typed accept, advisory suggestion; operator QGIS comparison recorded in 07-06-SUMMARY | closed |
| T-07-26 | Denial of Service | D-129 replacement of the live table | high | mitigate | Full rollback on failure (PUB-03); explicit operator decision with deadline; old artifact kept at `artifacts/regression/OK0VUZ-20260909/` | closed |
| T-07-27 | Information Disclosure | O365 credential (read-only, tenant-wide) | medium | accept | See AR-P7-02 | closed |
| T-07-28 | Repudiation | adoption record | low | mitigate | Append-only row of the facts seen under the lock plus the suggested order | closed |
| T-07-SC | Tampering | supply chain | low | accept | See AR-P7-03 | closed |

*Status: open · closed · open — below high threshold (non-blocking)*
*Severity: critical > high > medium > low — only open threats at or above workflow.security_block_on count toward threats_open*
*Disposition: mitigate (implementation required) · accept (documented risk) · transfer (third-party)*

---

## Accepted Risks Log

| Risk ID | Threat Ref | Rationale | Accepted By | Date |
|---------|------------|-----------|-------------|------|
| AR-P7-01 | T-07-09 | Both roots come from the existing config loaders' containment and name checks. Only pattern-matching directory names are read and symlinks are ignored. The result is advisory input to a suggestion the operator must confirm | operator (07-02 threat model) | 2026-11-05 |
| AR-P7-02 | T-07-27 | The O365 application credential is read-only but tenant-wide, not mailbox-scoped. Phase 7 does not change it: only the existing `read_mailbox.py` uses it, and `graph.py` is untouched. Same residual as Phase 6 AR-01 | operator (07-06 threat model; PROHIB-25 signed off) | 2026-11-09 |
| AR-P7-03 | T-07-SC | No package installs; stdlib, in-repo modules and the pinned psycopg only (empty dependency-manifest diff) | operator (plan threat models) | 2026-11-05 |

*Accepted risks do not resurface in future audit runs.*

---

## Audit Notes (non-blocking)

- **Live evidence:** the auditor ran offline only (518 tests OK; 35 live classes skipped with no DSNs set). The live claims (claim race, grant denial, lock re-check, cleanup) rest on recorded runs: 07-03/07-04/07-06 SUMMARYs, REVIEW-FIX (1221 OK, 0 skipped) and VERIFICATION.
- **Schema-agnostic ownership:** `order_layers.target_table` is the whole key. If a second publish schema were ever used, the key would need to become `(schema, target_table)`.
- **UF-01 (review IN-04):** config forbids only `publish_schema = public`. Pointing it at `vicmap_audit` would show the audit tables as adoptable. Impact is bounded: the loader can't drop them, and adoption needs a typed accept. Hardening candidate: add `AUDIT_SCHEMA` to the forbidden set.
- **UF-02 (review IN-02):** `OwnerSuggestion.inventory_status` is an unvalidated string. It is safe today only because the CLI re-derives the text through an allowlist.
- **UF-03:** Ctrl-C at a prompt prints a Python traceback to the operator's own terminal. It carries no secret.
- **UF-04 (deferred-items):** one non-canonical `staging_validation.run_ts` row makes the whole listing fail closed. Availability only.
- **UF-05 (review IN-01):** the `audit.py` docstring omits that it issues LOCK and SET.
- **Hardening:** the `test_audit.py` / `test_adopt_tables.py` cleanup helpers rely on `livetest_*` call sites rather than a helper-level name guard.

---

## Security Audit Trail

| Audit Date | Threats Total | Closed | Open | Run By |
|------------|---------------|--------|------|--------|
| 2026-11-09 | 29 | 29 | 0 | gsd-security-auditor (ASVS L1, block_on high) |

---

## Sign-Off

- [x] All threats have a disposition (mitigate / accept / transfer)
- [x] Accepted risks documented in Accepted Risks Log
- [x] `threats_open: 0` confirmed
- [x] `status: verified` set in frontmatter

**Approval:** verified 2026-11-09
