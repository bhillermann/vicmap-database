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
| 06-01-01 | 06-01 | 1 | INV-01, INV-03, INV-04, INV-06, RPT-01 | T-06-01, T-06-02 | Tracer: whole-Inbox scan (2000-01-01 cutoff), subject-derived IDs, per-order newest, offline expiry, auth-failed informational, fetch failure writes nothing, no download/DB | e2e unit (tracer) | `nix develop path:. -c python -m unittest tests.test_run_baseline -v` | ❌ created by task | ⬜ pending |
| 06-01-02 | 06-01 | 1 | regression (D-99), D-100 | T-06-03, T-06-04 | The four v0.1 loaders accept the shipped six-section and old five-section files unchanged; `[extra]` still rejected; `reports/` git-ignored | unit | `nix develop path:. -c python -m unittest tests.test_inventory_config tests.test_repository_policy tests.test_graph tests.test_discovery_config tests.test_staging.DatabaseConfigTest -v` | ❌ created by task (test_inventory_config.py) | ⬜ pending |
| 06-01-03 | 06-01 | 1 | INV-02 (templates), A1-A5 | T-06-05 | Live read-only tracer run; operator confirms verbatim confirmation, order-issue and DEECA templates | manual (blocking-human checkpoint) | `grep -c '^## Confirmed Subject Templates' .planning/phases/06-inbox-inventory-classification-and-report/06-01-SUMMARY.md` | ❌ created by task | ⬜ pending |
| 06-02-01 | 06-02 | 2 | INV-01, INV-02, INV-05 | T-06-06, T-06-07 | Every confirmed template gives the right kind and ID; near misses (confusables, RE:/FW:, wrong ID) return None; untrusted references are display-only | unit | `nix develop path:. -c python -m unittest tests.test_subject_classifier -v` | ❌ created by task | ⬜ pending |
| 06-02-02 | 06-02 | 2 | INV-02 | T-06-06 | Zero leak-direction disagreements against the independent token oracle (5000 subjects, seed 20260930); classifier purity | differential oracle | `nix develop path:. -c python -m unittest tests.test_subject_classifier_differential tests.test_subject_classifier -v` | ❌ created by task | ⬜ pending |
| 06-03-01 | 06-03 | 2 | INV-04 | T-06-08, T-06-09 | Unparseable, duplicate or out-of-range expiry → None → never downloadable; D-96 margin equality boundary | unit | `nix develop path:. -c python -m unittest tests.test_expiry -v` | ❌ created by task | ⬜ pending |
| 06-03-02 | 06-03 | 2 | INV-04 | T-06-08 | Zero leak-direction disagreements against the independent calendar oracle (5000 URLs, seed 20260930) | differential oracle | `nix develop path:. -c python -m unittest tests.test_expiry_differential tests.test_expiry -v` | ❌ created by task | ⬜ pending |
| 06-04-01 | 06-04 | 2 | RPT-01, RPT-02 | T-06-10 | Full report shape; `not_yet_known` later-phase fields; operator_actions with the evidencing message; deterministic bytes | unit | `nix develop path:. -c python -m unittest tests.test_report -v` | ❌ created by task | ⬜ pending |
| 06-04-02 | 06-04 | 2 | RPT-03 | T-06-10, T-06-11, T-06-12 | No IDs, URLs, subjects or bodies (canaries); ASCII-only bytes; confusable senders → `unrenderable_sender`; clean write failure | unit | `nix develop path:. -c python -m unittest tests.test_report -v` | ❌ created by task | ⬜ pending |
| 06-05-01 | 06-05 | 3 | INV-01, INV-05 | T-06-13, T-06-14, T-06-15 | Untrusted/auth-failed mail informational only, with no MIME fetch for untrusted senders; GraphFailure aborts; conflicting duplicates abort | unit | `nix develop path:. -c python -m unittest tests.test_inventory.ScanDispositionTest tests.test_inventory.InformationalPathTest tests.test_inventory.ScanAbortTest tests.test_inventory.DuplicateMessageTest -v` | ❌ created by task | ⬜ pending |
| 06-05-02 | 06-05 | 3 | INV-02, INV-03, INV-04 | T-06-13 | Per-order selection is order-independent; D-94 latest event wins; D-97 visible fallback; confirmation-only → no_ready_notification | unit | `nix develop path:. -c python -m unittest tests.test_inventory -v` | ❌ created by task | ⬜ pending |
| 06-06-01 | 06-06 | 4 | RPT-03 (vocabulary), D-104 | T-06-18 | inventory_report_write_failed / batch_processing_not_implemented registered; success event validated; vocabulary totals 22/60 | unit | `nix develop path:. -c python -m unittest tests.test_evidence -v` | ✅ extended | ⬜ pending |
| 06-06-02 | 06-06 | 4 | INV-06, RPT-01, RPT-03 | T-06-17, T-06-18, T-06-19 | D-98 refusal; D-102/D-103/D-104 exit codes; no download/DB (ast + runtime tripwires); end-to-end canaries; live human-check | e2e unit + human-check | `nix develop path:. -c python -m unittest tests.test_run_baseline -v` | ✅ extended | ⬜ pending |

*Status: ⬜ pending · ✅ green · ❌ red · ⚠️ flaky*

---

## Wave 0 Requirements

Every test file below is created by the task that first needs it (tdd="true"), so no separate Wave 0 scaffold plan is required.

- [ ] `tests/test_run_baseline.py` — tracer end to end (06-01-01), then the INV-06 and exit-code contract (06-06-02)
- [ ] `tests/test_inventory_config.py` — D-99 regression for the widened `load_config` section rule plus `[inventory]` validation (06-01-02). This replaces the planned test_read_mailbox/test_discover_order/test_stage_order files, which do not exist in the repo. The existing five-section fixtures in test_graph.py, test_discovery_config.py and test_staging.py stay unmodified as a second regression.
- [ ] `tests/test_subject_classifier.py` + `tests/test_subject_classifier_differential.py` — INV-02, with an independent token oracle (06-02)
- [ ] `tests/test_expiry.py` + `tests/test_expiry_differential.py` — INV-04, with an independent calendar oracle (06-03)
- [ ] `tests/test_report.py` — RPT-01/02/03 (06-04)
- [ ] `tests/test_inventory.py` — INV-01/02/03/04/05 (06-05)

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
