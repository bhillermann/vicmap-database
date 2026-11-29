---
phase: "10"
slug: "baseline-completion-report"
# status lifecycle: draft (seeded by plan-phase) → validated (set by validate-phase §6)
# audit-milestone §5.5 distinguishes NOT-VALIDATED (draft) from PARTIAL (validated + nyquist_compliant: false) (#2117)
status: validated
nyquist_compliant: true
wave_0_complete: true
created: "2026-11-27"
---

# Phase 10 — Validation Strategy

> Per-phase validation contract for feedback sampling during execution.

---

## Test Infrastructure

| Property | Value |
|----------|-------|
| **Framework** | `unittest` (stdlib), Python 3.14.7; psycopg 3.3.4 for the live tier |
| **Config file** | none; discovery is `-s tests -p 'test_*.py'` |
| **Quick run command** | `python -m unittest tests.test_completion tests.test_completion_differential tests.test_evidence` |
| **Full suite command** | `python -m unittest discover -s tests -p 'test_*.py'` (1880 OK at the end of Phase 9) |
| **Estimated runtime** | about 180 s for the full suite, under 5 s for the quick run |

*Never wrap these commands in `nix develop` (least of all `nix develop path:.`, which copies the repo and its artifacts into /nix/store on every call and twice filled the disk). direnv already loads the dev shell.*

### Live tier
The live tier needs `VICMAP_TEST_POSTGRES_DSN` and `VICMAP_TEST_POSTGRES_SUPERUSER_DSN`. Both point at the operator's local dev database at 127.0.0.1, never the work server. Live tests use pid-scoped `livetest_*` schemas, roles and lock keys, and roll back or drop everything they create.

---

## Sampling Rate

- **After every task commit:** run the quick command for the modules the task touched.
- **After every plan wave:** run the full suite.
- **Before `/gsd-verify-work`:** the full suite must be green with no skips, and the operator's live proof must be recorded. That proof is `check_baseline.py --config vicmap.dev.toml`: 28 in-scope orders complete, 7 informational, exit 0.
- **Max feedback latency:** 60 seconds.

---

## Per-Task Verification Map

*The planner fills this table with one row per task, from the test map in 10-RESEARCH.md §Validation Architecture.*

| Task ID | Plan | Wave | Requirement | Threat Ref | Secure Behavior | Test Type | Automated Command | File Exists | Status |
|---------|------|------|-------------|------------|-----------------|-----------|-------------------|-------------|--------|
| 10-01-T1 | 10-01 | 1 | RPT-04 | T-10-01, T-10-06 | Complete only with marker, matching OID and passing reader proof per table; only downloadable/expired rows reach the seams | tracer (CLI + unit, injected runtime) | `python -m unittest tests.test_completion -v` | ✅ | ✅ green |
| 10-01-T2 | 10-01 | 1 | RPT-04 | T-10-08 | Every in-scope order is in completion.json with reason and action; informational orders listed, never counted | unit | `python -m unittest tests.test_completion tests.test_report tests.test_batch_report -v` | ✅ | ✅ green |
| 10-01-T3 | 10-01 | 1 | RPT-04 | T-10-02, T-10-03, T-10-04, T-10-05, T-10-07 | Canary redaction; no write path; batch_lock_held at both probes; zero in-scope exits 1; atomic report; 24 stages / 93 reasons | unit + vocabulary pins | `python -m unittest tests.test_evidence tests.test_completion tests.test_staging.DriverImportPolicyTest tests.test_run_baseline -v` | ✅ | ✅ green |
| 10-02-T1 | 10-02 | 1 | RPT-04 | T-10-10, T-10-14 | Loader snapshot and reader-login proof of one pid-scoped table; audit rows rolled back | tracer (live) | `python -m unittest tests.test_completion_live -v` | ✅ | ✅ green |
| 10-02-T2 | 10-02 | 1 | RPT-04 | T-10-09, T-10-11, T-10-15 | Per-table select/write probes agree with has_table_privilege; a denied table never poisons the next | live oracle + unit | `python -m unittest tests.test_completion_live tests.test_publish -v` | ✅ | ✅ green |
| 10-02-T3 | 10-02 | 1 | RPT-04 | T-10-12, T-10-13 | No count statement; loaded count equals exact count; batch lock seen without being taken (pid-derived key) | live + recording-cursor unit | `python -m unittest tests.test_completion_live tests.test_audit -v` | ✅ | ✅ green |
| 10-03-T1 | 10-03 | 2 | RPT-04 | T-10-16, T-10-18 | Real CLI + real scan classification + real audit SQL + real reader login report one table complete | tracer (live end to end) | `python -m unittest tests.test_completion_live -v` | ✅ | ✅ green |
| 10-03-T2 | 10-03 | 2 | RPT-04 | T-10-17, T-10-18, T-10-19 | Revoked table, wrong reader password and far-off estimate exit 1; lock refusal at both probes; audit counts unchanged | live end to end | `python -m unittest tests.test_completion_live -v` | ✅ | ✅ green |
| 10-03-T3 | 10-03 | 2 | RPT-04 | T-10-16, T-10-20 | Both passwords required before any config read; DB failures map to closed codes; default CLI wiring | unit | `python -m unittest tests.test_completion tests.test_staging.DriverImportPolicyTest -v` | ✅ | ✅ green |
| 10-04-T1 | 10-04 | 2 | RPT-04 | T-10-21, T-10-23 | Oracle agrees on one-table published-path enumeration and estimate boundaries; leak 0, strand 0 | differential | `python -m unittest tests.test_completion_differential -v` | ✅ | ✅ green |
| 10-04-T2 | 10-04 | 2 | RPT-04 | T-10-21, T-10-22 | No-delivery, multi-table, exit rule and 5000-case fuzz agree; import independence; twelve mutants caught | differential + fuzz + mutants | `python -m unittest tests.test_completion_differential tests.test_completion -v` | ✅ | ✅ green |
| 10-05-T1 | 10-05 | 3 | RPT-04 | T-10-24 | Suite green with no skips; read-only pre-run snapshot of the local dev database | full suite + read-only snapshot | `python -m unittest discover -s tests -p 'test_*.py'` | ✅ | ✅ green |
| 10-05-T2 | 10-05 | 3 | RPT-04 | T-10-24, T-10-25, T-10-26 | Operator-run live check: 28 complete, 7 informational, exit 0; post-run snapshot unchanged | manual (operator) + read-only report check | `python -c` newest-completion.json check in 10-05-PLAN.md Task 2 | ✅ | ✅ green (operator, 9 informational: two new orders awaiting ready mail) |

*Status: ⬜ pending · ✅ green · ❌ red · ⚠️ flaky*

### Requirement-to-test map (from 10-RESEARCH)

| Req ID | Behavior | Test Type | Automated Command |
|--------|----------|-----------|-------------------|
| RPT-04 / SC1 | Every in-scope order gets a "published or not" status | unit + differential | `python -m unittest tests.test_completion tests.test_completion_differential` |
| RPT-04 / SC2 | A table counts as readable only through a reader-login proof; a ledger `published` alone is not complete | live + unit | `python -m unittest tests.test_completion_live` |
| RPT-04 / SC2 | The row-estimate boundaries work: matched, mismatch, unavailable (5%, `-1`, `None`) | pure + differential | `python -m unittest tests.test_completion_differential` |
| RPT-04 / SC3 | Each incomplete order is named with a reason and an action | unit + differential | `python -m unittest tests.test_completion` |
| D-182 | Informational orders are listed but never counted; a scan failure aborts before any database read | unit | `python -m unittest tests.test_completion` |
| D-185 | Exit is 0 only when every in-scope order is complete and there is at least one; otherwise 1. Output is closed vocabulary, with canary redaction | unit | `python -m unittest tests.test_completion` |
| D-181 | Read-only: no write path in the source, and audit and table counts are unchanged around a live run | source scan + live | `python -m unittest tests.test_completion tests.test_completion_live` |
| Concurrency | `batch_lock_held` is reported while the advisory lock is visible | live (pid-scoped key) | `python -m unittest tests.test_completion_live` |
| Vocabulary | 24 stages and 93 reasons in all five pin classes | unit | `python -m unittest tests.test_evidence` |

### Differential oracle (project rule)
These need an independent oracle in `tests/test_completion_differential.py`: `decide_order`, `estimate_state`, the reason-to-action mapping and the exit rule.
- The oracle imports nothing from the module under test, enforced by an `ast` check.
- It enumerates cases and also runs a seeded fuzz.
- Leak must be 0 and strand must be 0.
- The mutants to catch are listed in 10-RESEARCH.

A second, live oracle compares the reader-login verdict with the catalogue's `has_table_privilege`, and compares the loaded count with an exact `count(*)` on the small test table.

---

## Wave 0 Requirements

- [x] `tests/test_completion.py` (created by 10-01-T1)
- [x] `tests/test_completion_differential.py` (created by 10-04-T1)
- [x] `tests/test_completion_live.py` (created by 10-02-T1)
- [x] Edit `tests/test_evidence.py` (pins 92 -> 93, plus `Phase10VocabularyTest` and `CompletionEventTest`; 10-01-T3)
- [x] Framework install: none

Each Wave 0 file is created by the tracer task that first needs it, so no task runs against a missing test file.

---

## Manual-Only Verifications

| Behavior | Requirement | Why Manual | Test Instructions |
|----------|-------------|------------|-------------------|
| Live completion check against the real inbox and the dev database | RPT-04 | Needs the real O365 scan and the operator's database | `python check_baseline.py --config vicmap.dev.toml; echo "exit code: $?"`. Expect 28 complete, 7 informational, exit 0. **Done:** 2026-11-27 (dev and work server) and post-fix re-run 2026-11-30 (report 20261129T212119566365Z): 28 complete, 9 informational (74GB9W and K6N7VI are new orders awaiting ready mail), unclassified_mail_count 0, exit 0. Optionally repeat with `vicmap.local.toml` (work server). |

---

## Validation Sign-Off

- [x] All tasks have an `<automated>` verify or a Wave 0 dependency
- [x] Sampling continuity: no 3 consecutive tasks without an automated verify
- [x] Wave 0 covers all MISSING references
- [x] No watch-mode flags
- [x] Feedback latency < 60s
- [x] `nyquist_compliant: true` set in frontmatter

**Approval:** validated 2026-11-30

---

## Validation Audit

| Audit Date | Gaps found | Resolved | Escalated | Notes |
|------------|------------|----------|-----------|-------|
| 2026-11-30 | 0 | 0 | 0 | Every task row covered by committed tests; Phase 10 modules 640 OK and full suite 2076 OK with no skips (live tier on the local dev database). Review fixes WR-01..WR-03 added tests in test_completion, test_completion_live, test_completion_differential, test_evidence and test_publish. 10-05-T2 is the operator-run live proof. |
