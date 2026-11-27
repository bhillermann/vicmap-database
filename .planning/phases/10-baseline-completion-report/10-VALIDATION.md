---
phase: "10"
slug: "baseline-completion-report"
# status lifecycle: draft (seeded by plan-phase) → validated (set by validate-phase §6)
# audit-milestone §5.5 distinguishes NOT-VALIDATED (draft) from PARTIAL (validated + nyquist_compliant: false) (#2117)
status: draft
nyquist_compliant: false
wave_0_complete: false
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

- [ ] `tests/test_completion.py`
- [ ] `tests/test_completion_differential.py`
- [ ] `tests/test_completion_live.py`
- [ ] Edit `tests/test_evidence.py` (pins 92 -> 93, plus a new Phase 10 class)
- [ ] Framework install: none

---

## Manual-Only Verifications

| Behavior | Requirement | Why Manual | Test Instructions |
|----------|-------------|------------|-------------------|
| Live completion check against the real inbox and the dev database | RPT-04 | Needs the real O365 scan and the operator's database | `python check_baseline.py --config vicmap.dev.toml; echo "exit code: $?"`. Expect 28 complete, 7 informational, exit 0. Optionally repeat with `vicmap.local.toml` (work server). |

---

## Validation Sign-Off

- [ ] All tasks have an `<automated>` verify or a Wave 0 dependency
- [ ] Sampling continuity: no 3 consecutive tasks without an automated verify
- [ ] Wave 0 covers all MISSING references
- [ ] No watch-mode flags
- [ ] Feedback latency < 60s
- [ ] `nyquist_compliant: true` set in frontmatter

**Approval:** pending
