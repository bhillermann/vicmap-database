---
phase: "9"
slug: "batch-orchestrator"
# status lifecycle: draft (seeded by plan-phase) → validated (set by validate-phase §6)
# audit-milestone §5.5 distinguishes NOT-VALIDATED (draft) from PARTIAL (validated + nyquist_compliant: false) (#2117)
status: draft
nyquist_compliant: false
wave_0_complete: false
created: "2026-11-18"
---

# Phase 9 — Validation Strategy

> Per-phase validation contract for feedback sampling during execution.

---

## Test Infrastructure

| Property | Value |
|----------|-------|
| **Framework** | `unittest` (stdlib), Python 3.14.7; psycopg 3.3.4 for the live tier |
| **Config file** | none (discovered through `-s tests -p 'test_*.py'`) |
| **Quick run command** | `nix develop path:. -c python -m unittest tests.test_batch_plan tests.test_batch_differential tests.test_batch tests.test_runlock -v` (each plan runs only the modules it owns) |
| **Full suite command** | `nix develop path:. -c python -m unittest discover -s tests -p 'test_*.py'` (1380 OK at the start of the phase) |
| **Estimated runtime** | about 60 s |

*Never use `python3 -I -m unittest tests.<module>`; it fails with `ModuleNotFoundError`.*

### Live tier

- **When it skips:** without `VICMAP_TEST_POSTGRES_DSN` and `VICMAP_TEST_POSTGRES_SUPERUSER_DSN`, the live tier skips; it never fails.
- **The test DSN is the REAL database.** So:
  - every live write runs inside a superuser transaction that is rolled back;
  - objects are named with pid-scoped `livetest_*` names;
  - the advisory-lock test uses a pid-derived key, never the production key.

---

## Sampling Rate

- **After every task commit:** run the quick command for the modules that task touched.
- **After every plan wave:** run the full suite command.
- **Before `/gsd-verify-work`:** the full suite must be green with 0 skipped, and the D-174 live checkpoint must be recorded.
- **Max feedback latency:** 60 seconds.

---

## Per-Task Verification Map

*The planner fills this table with one row per task, using the requirement-to-test map below.*

| Task ID | Plan | Wave | Requirement | Threat Ref | Secure Behavior | Test Type | Automated Command | File Exists | Status |
|---------|------|------|-------------|------------|-----------------|-----------|-------------------|-------------|--------|

*Status: ⬜ pending · ✅ green · ❌ red · ⚠️ flaky*

### Requirement-to-test map (from 09-RESEARCH)

| Req ID | Behavior | Test Type | Automated Command |
|--------|----------|-----------|-------------------|
| BATCH-01 | One run takes a fake-inbox downloadable order through scan, download, discovery, staging and publication, then writes the report | integration (fake Graph and session, stub DB steps) | `python -m unittest tests.test_batch -k tracer` |
| BATCH-02 | A failure at each per-order step is recorded, and later orders still run | fault injection | `python -m unittest tests.test_batch -k fault` |
| BATCH-03 | A second holder gets `batch_lock_held`; the lock is freed after `SIGKILL`; the advisory lock is refused to a second session and released when the holder dies | subprocess offline + live (test key) | `python -m unittest tests.test_runlock tests.test_batch_live -k advisory` |
| BATCH-04 | An order whose target table another order owns is refused before staging, and both orders are named | unit (fake cursor) + live rolled back | `python -m unittest tests.test_batch -k ownership tests.test_audit` |
| BATCH-05 | Disk checks 1 and 2: skip with a reason and keep the zip | unit (injected `disk_usage`) | `python -m unittest tests.test_batch_plan -k disk` |
| BATCH-06 | Cleanup keeps exactly the four proof names; symlink and `..` escapes are refused; `.tmp-*` dirs and older runs are untouched | unit on a temp tree | `python -m unittest tests.test_batch -k cleanup` |
| BATCH-07 | Exit-code table across every status | differential oracle + unit | `python -m unittest tests.test_batch_differential -k exit` |
| OPS-01 | The new DDL runs twice; its CHECKs fire; the loader is append-only; writers record rows; `show_audit` prints them | text test, live rolled back, unit | `python -m unittest tests.test_audit_provision tests.test_audit tests.test_show_audit` |
| OPS-02 | Skip rule (D-159), recognition (D-160/D-180), the three crash windows, and retry of failed and waiting orders | differential oracle + unit + live | `python -m unittest tests.test_batch_differential tests.test_batch -k skip` |
| RPT-01b | The four per-order fields are filled in; the inventory-only report is unchanged | unit | `python -m unittest tests.test_batch_report tests.test_report` |
| RPT-02b | Collisions are listed; stale actions are filtered out; no path, URL, message ID or credential appears in `batch.json` | unit + canary scan | `python -m unittest tests.test_batch_report` |

### Differential oracle (project rule, D-148 pattern)

- **Independence:** the oracle is derived independently from the CONTEXT text and imports no module under test. An `ast` test enforces that.
- **What it covers:**
  - the eligibility and skip table;
  - the D-158 ordering;
  - the D-164 exit-code function.
- **Cases:** enumerated cases plus a seeded fuzz of 5000. The run must show leak 0 and strand 0.
- **Mutants, each of which must be caught:**
  - the skip ignores the fingerprint, or ignores `published`;
  - recognising an order overrides a hold;
  - the IN-01 note is ignored;
  - anomalies are ignored;
  - an older email is used as a fallback;
  - an `expired` order is downloaded, or a `downloadable` order waits;
  - the ordering is reversed;
  - the exit code ignores a disk skip, or counts waiting or held orders as failures;
  - an acknowledgement matches on a prefix;
  - `--order` bypasses eligibility.
- **Predicate P (D-160):** an OID mismatch, a staging table that is still present, a missing marker, a digest mismatch, a different zip hash, or an audit read failure must never count as "recognised".

---

## Wave 0 Requirements

- [ ] New test modules:
  - [ ] `tests/test_batch_plan.py` and `tests/test_batch_differential.py` (BATCH-05, BATCH-07, OPS-02)
  - [ ] `tests/test_batch.py` (tracer, fault injection, cleanup, skip and recovery windows)
  - [ ] `tests/test_runlock.py` (BATCH-03)
  - [ ] `tests/test_batch_report.py` and `tests/test_show_audit.py` (RPT-01b, RPT-02b, OPS-01)
  - [ ] `tests/test_batch_live.py`: the live or scratch-cluster tier, which skips when its environment is missing
- [ ] Edits to existing pinned tests, each in the same commit as its production change:
  - [ ] `tests/test_evidence.py` (vocabulary totals)
  - [ ] `tests/test_audit_provision.py` (table and grant pins)
  - [ ] `tests/test_run_baseline.py` (the refusal without a flag)
  - [ ] `tests/test_inventory_config.py` (`[batch]` tolerance)
  - [ ] `tests/test_publish_order.py`, `tests/test_staging.py` and `tests/test_operator_zip_cli.py` (the lock)
- [ ] Framework install: none

---

## Manual-Only Verifications

| Behavior | Requirement | Why Manual | Test Instructions |
|----------|-------------|------------|-------------------|
| Provision the `batch_runs` and `run_orders` tables (D-170, D-179) | OPS-01 | Superuser DDL that the operator runs by hand (D-126) | Run the amended `db/provision_vicmap_audit_v2.sql` as superuser with `ON_ERROR_STOP`, then check its verification block |
| Full live batch run (D-174) | BATCH-01..07, OPS-01/02, RPT-01b/02b | Needs the real inbox, the real database and new `vicmap.*` tables visible in QGIS | Steps: (1) confirm the tables are provisioned; (2) run `run_baseline.py --dry-run` and have the operator review it; (3) do the full real run, then the operator checks QGIS and `show_audit.py`; (4) re-run immediately to prove the skip, and start a concurrent invocation to prove the lock |

---

## Validation Sign-Off

- [ ] All tasks have an `<automated>` verify or a Wave 0 dependency
- [ ] Sampling continuity: no 3 consecutive tasks without an automated verify
- [ ] Wave 0 covers all MISSING references
- [ ] No watch-mode flags
- [ ] Feedback latency < 60s
- [ ] `nyquist_compliant: true` set in frontmatter

**Approval:** pending
