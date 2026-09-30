---
phase: "6"
slug: "inbox-inventory-classification-and-report"
# status lifecycle: draft (seeded by plan-phase) → validated (set by validate-phase §6)
# audit-milestone §5.5 distinguishes NOT-VALIDATED (draft) from PARTIAL (validated + nyquist_compliant: false) (#2117)
status: draft
nyquist_compliant: false
wave_0_complete: false
created: "2026-09-30"
---

# Phase 6 — Validation Strategy

> Per-phase validation contract for feedback sampling during execution.

---

## Test Infrastructure

| Property | Value |
|----------|-------|
| **Framework** | `unittest` (Python standard library) |
| **Config file** | none — discovery via `python -m unittest discover -s tests -p 'test_*.py'` |
| **Quick run command** | `python -m unittest tests.<module_under_change> -v` |
| **Full suite command** | `python -m unittest discover -s tests -p 'test_*.py' -v` |
| **Estimated runtime** | ~60 seconds (unit); live tests additionally need DB/Graph credentials |

---

## Sampling Rate

- **After every task commit:** Run the quick run command for the module under change
- **After every plan wave:** Run the full suite command
- **Before `/gsd-verify-work`:** Full suite must be green
- **Max feedback latency:** 60 seconds

---

## Per-Task Verification Map

| Task ID | Plan | Wave | Requirement | Threat Ref | Secure Behavior | Test Type | Automated Command | File Exists | Status |
|---------|------|------|-------------|------------|-----------------|-----------|-------------------|-------------|--------|
| TBD (filled by planner) | — | — | INV-01 | — | Whole-inbox scan, no lookback | unit | `python -m unittest tests.test_inventory -v` | ❌ W0 | ⬜ pending |
| TBD | — | — | INV-02 | — | Subject classifier fails closed on no match | unit + differential oracle | `python -m unittest tests.test_subject_classifier -v` | ❌ W0 | ⬜ pending |
| TBD | — | — | INV-03 | — | Per-order latest selection, deterministic tie-break | unit | `python -m unittest tests.test_inventory -v` | ❌ W0 | ⬜ pending |
| TBD | — | — | INV-04 | — | Unparseable expiry never classified downloadable | unit | `python -m unittest tests.test_expiry -v` | ❌ W0 | ⬜ pending |
| TBD | — | — | INV-05 | — | Untrusted/auth-failed senders informational only | unit | `python -m unittest tests.test_inventory -v` | ❌ W0 | ⬜ pending |
| TBD | — | — | INV-06 | — | Inventory-only performs no download/DB write | unit | `python -m unittest tests.test_run_baseline -v` | ❌ W0 | ⬜ pending |
| TBD | — | — | RPT-01/02/03 | — | Report contains no presigned URL / raw subject / body | unit | `python -m unittest tests.test_report -v` | ❌ W0 | ⬜ pending |
| TBD | — | — | regression | — | v0.1 CLIs accept the new `[inventory]` section | unit | `python -m unittest tests.test_read_mailbox tests.test_discover_order tests.test_stage_order tests.test_publish_order -v` | ✅ | ⬜ pending |

*Status: ⬜ pending · ✅ green · ❌ red · ⚠️ flaky*

---

## Wave 0 Requirements

- [ ] `tests/test_subject_classifier.py` — INV-02, incl. differential oracle against a real-subject corpus
- [ ] `tests/test_expiry.py` — INV-04
- [ ] `tests/test_inventory.py` — INV-01/03/05
- [ ] `tests/test_report.py` — RPT-01/02/03
- [ ] `tests/test_run_baseline.py` — INV-06 and exit-code contract
- [ ] Regression additions to v0.1 CLI tests for the widened `load_config` section set

---

## Manual-Only Verifications

| Behavior | Requirement | Why Manual | Test Instructions |
|----------|-------------|------------|-------------------|
| Verbatim confirmation / order-issue / DEECA subject text confirmed | INV-02 | Not recorded anywhere in repo; needs operator confirmation against the real inbox | Run read-only subject-only scan; operator confirms templates |
| Live inventory-only run against real `automations@` inbox | INV-01..06, RPT-01..03 | Needs tenant credential and real mailbox | Run inventory-only CLI; inspect redacted report |

---

## Validation Sign-Off

- [ ] All tasks have `<automated>` verify or Wave 0 dependencies
- [ ] Sampling continuity: no 3 consecutive tasks without automated verify
- [ ] Wave 0 covers all MISSING references
- [ ] No watch-mode flags
- [ ] Feedback latency < 60s
- [ ] `nyquist_compliant: true` set in frontmatter

**Approval:** pending
