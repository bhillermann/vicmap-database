---
phase: "7"
slug: "audit-foundation-and-legacy-adoption"
# status lifecycle: draft (seeded by plan-phase) → validated (set by validate-phase §6)
# audit-milestone §5.5 distinguishes NOT-VALIDATED (draft) from PARTIAL (validated + nyquist_compliant: false) (#2117)
status: draft
nyquist_compliant: false
wave_0_complete: false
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
| **Quick run command** | `python3 -I -m unittest tests.test_audit tests.test_audit_provision tests.test_adoption tests.test_adopt_tables tests.test_evidence -q` |
| **Full suite command** | `python3 -I -m unittest discover -s tests -t . -q` |
| **Estimated runtime** | ~40 seconds (live tests included when both DSNs are set) |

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
| TBD (planner fills) | — | — | ADOPT-01 | — | Ownership decision truth table vs independent oracle | unit + differential | `python3 -I -m unittest tests.test_audit.OwnershipDecisionTest -q` | ❌ W0 | ⬜ pending |
| TBD | — | — | ADOPT-01 | — | Adoption writes order_layers + adoptions in one txn, no publication insert; mismatch writes nothing | unit + live | `python3 -I -m unittest tests.test_audit -q` | ❌ W0 | ⬜ pending |
| TBD | — | — | ADOPT-01 | — | Owner suggestion agrees with independent oracle | differential | `python3 -I -m unittest tests.test_adoption tests.test_adoption_differential -q` | ❌ W0 | ⬜ pending |
| TBD | — | — | ADOPT-01 | — | v2 DDL: SELECT+INSERT only, keys, guard, idempotent | text + live | `python3 -I -m unittest tests.test_audit_provision -q` | ❌ W0 | ⬜ pending |
| TBD | — | — | ADOPT-02 | — | Non-TTY refuses; --list writes nothing; EOF never accepts | unit + pty | `python3 -I -m unittest tests.test_adopt_tables -q` | ❌ W0 | ⬜ pending |
| TBD | — | — | ADOPT-02 | — | Unowned live target fails closed with no DDL; other-owner hard-stop names both; new table claims owner | unit + live | `python3 -I -m unittest tests.test_publish -q` | ✅ extend | ⬜ pending |
| TBD | — | — | (structure) | — | Only audit.py inserts ownership; marker insert unchanged; driver allowlist | AST | `python3 -I -m unittest tests.test_publish tests.test_staging.DriverImportPolicyTest -q` | ✅ extend | ⬜ pending |

*Status: ⬜ pending · ✅ green · ❌ red · ⚠️ flaky*

---

## Wave 0 Requirements

- [ ] `tests/test_audit.py`, `tests/test_audit_provision.py`, `tests/test_adoption.py`, `tests/test_adoption_differential.py`, `tests/test_adopt_tables.py`
- [ ] `tests/test_publish.py` owner fixtures, order_id on manifests, owner seeding + grants in live mixins, the four D-127 scenarios
- [ ] `tests/test_evidence.py` vocabulary totals and new reasons
- [ ] `tests/test_staging.py` driver allowlist

---

## Manual-Only Verifications

| Behavior | Requirement | Why Manual | Test Instructions |
|----------|-------------|------------|-------------------|
| Provision v2 audit schema | ADOPT-01 | Superuser-only DDL (D-59/D-60) | Run `psql` as superuser; check printed verification queries |
| Adopt `vicmap.vmadd_address` | ADOPT-01/02 | Operator judgement vs QGIS | `adopt_tables.py --list`, then `adopt_tables.py`; compare name/rows/geometry |
| Optional fresh OK0VUZ publish | ADOPT-01 | Replaces live 4.2M-row table; operator choice; link expires ~2026-11-12 | Stage + publish OK0VUZ; confirm owner recorded |

---

## Validation Sign-Off

- [ ] All tasks have `<automated>` verify or Wave 0 dependencies
- [ ] Sampling continuity: no 3 consecutive tasks without automated verify
- [ ] Wave 0 covers all MISSING references
- [ ] No watch-mode flags
- [ ] Feedback latency < 60s
- [ ] `nyquist_compliant: true` set in frontmatter

**Approval:** pending
