---
phase: "7"
slug: "audit-foundation-and-legacy-adoption"
# status lifecycle: draft (seeded by plan-phase) → validated (set by validate-phase §6)
# audit-milestone §5.5 distinguishes NOT-VALIDATED (draft) from PARTIAL (validated + nyquist_compliant: false) (#2117)
status: validated
nyquist_compliant: true
wave_0_complete: true
created: "2026-11-05"
---

# Phase 7 — Validation Strategy

> Per-phase validation contract for feedback sampling during execution.

---

## Test Infrastructure

| Property | Value |
|----------|-------|
| **Framework** | `unittest` (stdlib), Python 3.14 |
| **Config file** | none — discovery via `tests/` package |
| **Quick run command** | `nix develop path:. -c python -m unittest tests.test_audit tests.test_audit_provision tests.test_adoption tests.test_adopt_tables tests.test_evidence -v` |
| **Full suite command** | `nix develop path:. -c python -m unittest discover -s tests -p 'test_*.py'` |
| **Estimated runtime** | ~25 s at HEAD be9b7f1 (998 tests, OK, measured 2026-11-05); about 40 s expected after Phase 7, with live tests included when both DSNs are set |

*Measured at planning: `python3 -I -m unittest tests.<module>` fails with `ModuleNotFoundError: No module named 'tests'`, because isolated mode drops the working directory from sys.path. All commands use the Phase 6 form instead.*

---

## Sampling Rate

- **After every task commit:** Run the quick command for the touched module(s)
- **After every plan wave:** Run the full suite command
- **Before `/gsd-verify-work`:** Full suite must be green, then blocking checkpoints D-126 (provision), D-128 (adopt, compare to QGIS), optionally D-129
- **Max feedback latency:** 60 seconds

---

## Per-Task Verification Map

| Task ID | Plan | Wave | Requirement | Threat Ref | Secure Behavior | Test Type | Automated Command | File Exists | Status |
|---------|------|------|-------------|------------|-----------------|-----------|-------------------|-------------|--------|
| 07-01-01 | 07-01 | 1 | ADOPT-01, ADOPT-02 | T-07-02, T-07-03, T-07-05 | Tracer: v2 DDL has six tables with SELECT+INSERT only, a guard and idempotency (rolled back live); claim_targets as vicmap_loader writes one owner and refuses another order and an unowned live table; driver allowlist widened | text + live tracer | `nix develop path:. -c python -m unittest tests.test_audit_provision tests.test_audit tests.test_staging.DriverImportPolicyTest tests.test_staging.ProvisionScriptTest -v` | ✅ | ✅ green |
| 07-01-02 | 07-01 | 1 | ADOPT-02 | T-07-01 | decide_ownership vs a literal table, plus a model-DB invariant oracle (5000 ops, seed 20261105, mutants must disagree); sorted claims; lost race; live two-transaction race (runs after D-126) | unit + differential + live | `nix develop path:. -c python -m unittest tests.test_audit -v` | ✅ | ✅ green |
| 07-01-03 | 07-01 | 1 | ADOPT-01 (D-117) | T-07-02 | Append-only record/read helpers for orders, messages, artifacts and outcomes; duplicates return False; FK enforced (rolled back live) | unit + live | `nix develop path:. -c python -m unittest tests.test_audit tests.test_audit_provision -v` | ✅ | ✅ green |
| 07-02-01 | 07-02 | 1 | ADOPT-01 | T-07-10 | schema_digest equals the server-side sha256(string_agg(format(...))) on an awkward throwaway table (t/f booleans, measured) | unit + live oracle | `nix develop path:. -c python -m unittest tests.test_adoption tests.test_staging.DriverImportPolicyTest -v` | ✅ | ✅ green |
| 07-02-02 | 07-02 | 1 | ADOPT-01 | T-07-07, T-07-08 | Owner suggestion tiers (D-130); tampered manifests skipped; zero disagreements vs a raw-file oracle (2000 trees, seed 20261105); four mutants must disagree | unit + differential | `nix develop path:. -c python -m unittest tests.test_adoption tests.test_adoption_differential -v` | ✅ | ✅ green |
| 07-03-01 | 07-03 | 2 | ADOPT-01, ADOPT-02 | T-07-15 | Four reasons registered (22 stages, 64 reasons); SafeFailure target_table/owner_order_id; SuccessEvent.table_adopted | unit | `nix develop path:. -c python -m unittest tests.test_evidence -v` | ✅ extend | ✅ green |
| 07-03-02 | 07-03 | 2 | ADOPT-01, ADOPT-02 | T-07-11, T-07-12, T-07-13 | list_unowned_tables read-only with exact count; adopt_table LOCK SHARE plus in-transaction re-check (D-121), two inserts in one transaction, never a publication reference (AST); live on a throwaway schema (runs after D-126) | unit + AST + live | `nix develop path:. -c python -m unittest tests.test_audit tests.test_evidence tests.test_staging.DriverImportPolicyTest -v` | ✅ | ✅ green |
| 07-03-03 | 07-03 | 2 | ADOPT-01 | T-07-14 | BLOCKING D-126: operator provisions v2 twice; verification values match; audit live classes run unskipped; vmadd_address OID unchanged | manual (blocking-human) + automated grant check | `nix develop path:. -c python -m unittest tests.test_audit tests.test_audit_provision -v` | ✅ | ✅ green |
| 07-04-01 | 07-04 | 3 | ADOPT-02 | T-07-16, T-07-18, T-07-19, T-07-20 | Guard before any DDL in the shared promote path; TargetUnowned/TargetOwnedByOtherOrder; combined PROMOTE precheck; live fixtures owner-aware; all of test_publish green | unit + AST + live | `nix develop path:. -c python -m unittest tests.test_publish -v` | ✅ extend | ✅ green |
| 07-04-02 | 07-04 | 3 | ADOPT-02 | T-07-17, T-07-20 | Failure line names both orders (D-125); the four D-127 live scenarios; no livetest ownership rows left | unit + live | `nix develop path:. -c python -m unittest tests.test_publish_order tests.test_publish.LiveOwnershipGuardTest -v` | ✅ extend | ✅ green |
| 07-05-01 | 07-05 | 3 | ADOPT-01, ADOPT-02 | T-07-21, T-07-22, T-07-23, T-07-24 | No TTY gives a refusal before any I/O; --list read-only; only a typed `accept` adopts; override plus confirm; EOF and garbage never accept; only the --config and --list flags | unit | `nix develop path:. -c python -m unittest tests.test_adopt_tables -v` | ✅ | ✅ green |
| 07-05-02 | 07-05 | 3 | ADOPT-01, ADOPT-02 | T-07-21, T-07-23 | Real pty accept/reject end to end; piped refusal; --list through a pipe writes nothing (throwaway schema) | live + pty | `nix develop path:. -c python -m unittest tests.test_adopt_tables -v` | ✅ | ✅ green |
| 07-06-01 | 07-06 | 4 | ADOPT-01, ADOPT-02 | T-07-25, T-07-28 | BLOCKING D-128: operator compares against QGIS and types accept; one ownership row plus an adoption row matching the live OID and count; publication still 0; the dead v0.1 run stays pub_generation_ambiguous | manual (blocking-human) + automated DB check | `nix develop path:. -c python -c "<07-06 Task 1 d128 check>"` | ✅ | ✅ green |
| 07-06-02 | 07-06 | 4 | ADOPT-01 | T-07-26 | D-129 decision against the 2026-11-12T11:09:22Z deadline (D-132) | decision (blocking-human) | recorded in 07-06-SUMMARY.md `## D-129 Decision` | n/a | ✅ green |
| 07-06-03 | 07-06 | 4 | ADOPT-01 | T-07-26, T-07-27 | Optional fresh OK0VUZ publish keeps the owner OK0VUZ, with a marker for the new OID; or a recorded deferral | manual (blocking-human) + automated DB check | `nix develop path:. -c python -c "<07-06 Task 3 d129 check>"` | ✅ | ✅ green |

*07-03-01 planned 22 stages/64 reasons; review fixes WR-01/WR-02 raised the vocabulary to 66, asserted by tests. 07-06 checks passed at their checkpoints (d128 adoption ok; d129 published ok).*

*Status: ⬜ pending · ✅ green · ❌ red · ⚠️ flaky*

---

## Wave 0 Requirements

- [x] `tests/test_audit.py` and `tests/test_audit_provision.py` (07-01, extended in 07-03)
- [x] `tests/test_adoption.py` and `tests/test_adoption_differential.py` (07-02)
- [x] `tests/test_adopt_tables.py` (07-05)
- [x] `tests/test_publish.py`: owner fixtures, order_id on manifests, owner seeding and grants in live mixins, the four D-127 scenarios (07-04)
- [x] `tests/test_publish_order.py`: `_FakeManifest.order_id`, OwnershipRefusalRenderingTest (07-04)
- [x] `tests/test_evidence.py`: vocabulary totals 22/64 and the four new reasons (07-03)
- [x] `tests/test_staging.py`: the driver allowlist, in the same commit as audit.py (07-01)
- Live classes that need committed v2 tables (LiveClaimRaceTest, LiveListUnownedTablesTest, LiveAdoptTableTest, the 07-04 and 07-05 live classes) skip, never fail, with a message naming D-126 until the operator provisions. From the D-126 checkpoint on they must run unskipped.

---

## Manual-Only Verifications

| Behavior | Requirement | Why Manual | Test Instructions |
|----------|-------------|------------|-------------------|
| Provision v2 audit schema (07-03-03) | ADOPT-01 | Superuser-only DDL (D-114/D-126) | `psql -v ON_ERROR_STOP=1 --single-transaction -d vicmap -f db/provision_vicmap_audit_v2.sql` twice as superuser; check the printed verification queries; re-run the audit tests unskipped |
| Adopt `vicmap.vmadd_address` (07-06-01) | ADOPT-01/02 | Operator judgement against QGIS; only a typed `accept` in a real terminal | `adopt_tables.py --list`, then `adopt_tables.py`; compare name, rows, geometry and CRS; read-only DB checks |
| Optional fresh OK0VUZ publish (07-06-02/03) | ADOPT-01 | Replaces the live 4.2M-row table; operator choice; link estimated to expire 2026-11-12T11:09:22Z (D-132); the old artifact pair must be moved aside first | Inventory-only re-check, then read, discover, stage and publish; confirm owner OK0VUZ is unchanged and a marker exists for the new OID |

---

## Validation Sign-Off

- [x] All tasks have `<automated>` verify or Wave 0 dependencies
- [x] Sampling continuity: no 3 consecutive tasks without automated verify
- [x] Wave 0 covers all MISSING references
- [x] No watch-mode flags
- [x] Feedback latency < 60s
- [x] `nyquist_compliant: true` set in frontmatter

**Approval:** validated 2026-11-09

## Validation Audit 2026-11-09

| Metric | Count |
|---|---|
| Gaps found | 0 |
| Resolved | 0 |
| Escalated | 0 |
