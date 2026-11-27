---
phase: "9"
slug: "batch-orchestrator"
# status lifecycle: draft (seeded by plan-phase) → validated (set by validate-phase §6)
# audit-milestone §5.5 distinguishes NOT-VALIDATED (draft) from PARTIAL (validated + nyquist_compliant: false) (#2117)
status: validated
nyquist_compliant: true
wave_0_complete: true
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
| **Quick run command** | `python -m unittest tests.test_batch_plan tests.test_batch_differential tests.test_batch tests.test_runlock -v` (each plan runs only the modules it owns) |
| **Full suite command** | `python -m unittest discover -s tests -p 'test_*.py'` (1380 OK at the start of the phase) |
| **Estimated runtime** | about 60 s |

*Never use `python3 -I -m unittest tests.<module>`; it fails with `ModuleNotFoundError`.*
*Never wrap these commands in `nix develop` (least of all `nix develop path:.`, which copies the whole repo, artifacts included, into /nix/store on every call and twice filled the disk). direnv already loads the dev shell.*

### Live tier

- **When it skips:** without `VICMAP_TEST_POSTGRES_DSN` and `VICMAP_TEST_POSTGRES_SUPERUSER_DSN`, the live tier skips; it never fails.
- **The test DSN points at a real database** (since 2026-11-25, the operator's local dev copy at 127.0.0.1, never the work server). So:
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
| 09-01-01 | 09-01 | 1 | BATCH-07, OPS-02 | T-09-03, T-09-05 | Closed vocabulary pinned at 24/92; only clean rows load; exit code by D-164 | unit (vocabulary pins, literal decision anchors) | `python -m unittest tests.test_evidence tests.test_batch_plan tests.test_operator_zip_cli -v` | no, test_batch_plan.py created by the task | ✅ green |
| 09-01-02 | 09-01 | 1 | BATCH-01, BATCH-02, BATCH-07, RPT-01b | T-09-01, T-09-02, T-09-04 | No graph ID, URL or path in output; production path still refuses until 09-08 | integration (tracer, real discovery) | `python -m unittest tests.test_batch tests.test_run_baseline tests.test_report tests.test_staging -v` | no, test_batch.py created by the task | ✅ green |
| 09-01-03 | 09-01 | 1 | BATCH-01, BATCH-02, OPS-02 | T-09-04, T-09-05 | Dry run calls no ledger or step; --order never bypasses eligibility; interrupts recorded | unit (injected runtime) | `python -m unittest tests.test_batch tests.test_batch_plan tests.test_run_baseline -v` | no, created by 09-01-02 | ✅ green |
| 09-02-01 | 09-02 | 2 | OPS-02 | T-09-06, T-09-07 | Acknowledgement clears only the exact message | differential oracle (enumerated) | `python -m unittest tests.test_batch_differential tests.test_batch_plan -v` | no, created by the task | ✅ green |
| 09-02-02 | 09-02 | 2 | BATCH-07, OPS-02 | T-09-07 | Leak 0, strand 0; 14 measured mutants | differential oracle (fuzz 5000) + mutants | `python -m unittest tests.test_batch_differential -v` | no, created by 09-02-01 | ✅ green |
| 09-03-01 | 09-03 | 2 | BATCH-03 | T-09-09, T-09-10, T-09-11 | Second holder refused; released after SIGKILL; symlink refused | subprocess, offline | `python -m unittest tests.test_runlock tests.test_operator_zip_cli -v` | no, created by the task | ✅ green |
| 09-03-02 | 09-03 | 2 | BATCH-03 | T-09-09, T-09-12 | stage_order/publish_order refuse while held; shared call order pinned | unit + subprocess | `python -m unittest tests.test_staging tests.test_publish_order tests.test_runlock tests.test_operator_zip_cli -v` | yes (extended) | ✅ green |
| 09-04-01 | 09-04 | 2 | OPS-01 | T-09-13, T-09-14, T-09-17 | Append-only grants; rolled-back live round trip | text + live rolled back | `python -m unittest tests.test_audit_provision tests.test_audit -v` | yes (extended) | ✅ green |
| 09-04-02 | 09-04 | 2 | BATCH-03, BATCH-04, OPS-01 | T-09-16, T-09-17, T-09-18 | Advisory lock refused to a second session, released on death; preflight never INSERTs | live (pid key) + unit | `python -m unittest tests.test_audit tests.test_batch_live tests.test_audit_provision -v` | no, created by the task | ✅ green |
| 09-04-03 | 09-04 | 2 | OPS-01 | T-09-19 | Operator-only superuser DDL (D-179) | manual + read-only check | `python -m unittest tests.test_audit tests.test_audit_provision tests.test_batch_live -v` (plus the privilege one-liner in the plan) | yes | ✅ green |
| 09-05-01 | 09-05 | 2 | BATCH-01, OPS-02 | T-09-20, T-09-21, T-09-22 | Re-verified origin and single allowlisted link; older pair archived, never unlinked | integration (fake graph and session) | `python -m unittest tests.test_batch_download tests.test_operator_zip tests.test_operator_zip_differential tests.test_operator_zip_cli -v` | no, created by the task | ✅ green |
| 09-05-02 | 09-05 | 2 | BATCH-05, OPS-02 | T-09-21, T-09-22, T-09-23 | Every failure closed, older pair restored, URL never in an exception | fault injection | `python -m unittest tests.test_batch_download -v` | no, created by 09-05-01 | ✅ green |
| 09-05-03 | 09-05 | 2 | BATCH-01 | T-09-24 | Dry-run planner changes no file | unit + tree digest | `python -m unittest tests.test_operator_zip tests.test_operator_zip_differential tests.test_operator_zip_cli -v` | yes (extended) | ✅ green |
| 09-06-01 | 09-06 | 2 | OPS-02 | T-09-27 | Recognised only with full D-81 proof; read errors fail the order | unit on a real discovered run | `python -m unittest tests.test_batch_local -v` | no, created by the task | ✅ green |
| 09-06-02 | 09-06 | 2 | BATCH-06 | T-09-26 | Cleanup keeps the three proof files plus any db_load_*.stderr logs; symlink and `..` escapes refused | unit on a temp tree | `python -m unittest tests.test_batch_local -v` | no, created by 09-06-01 | ✅ green |
| 09-06-03 | 09-06 | 2 | BATCH-05 | T-09-28, T-09-29 | Disk thresholds inclusive; `[batch]` bounded and tolerated | unit (injected disk_usage) + config | `python -m unittest tests.test_batch_local tests.test_inventory_config tests.test_origin_config tests.test_discovery_config tests.test_staging tests.test_operator_zip_cli -v` | yes (extended) | ✅ green |
| 09-07-01 | 09-07 | 3 | OPS-01 | T-09-30, T-09-31, T-09-33 | Read-only inspection, redacted output | live rolled back + CLI unit | `python -m unittest tests.test_show_audit tests.test_audit -v` | no, created by the task | ✅ green |
| 09-07-02 | 09-07 | 3 | RPT-01b, RPT-02b | T-09-30, T-09-32 | Collisions listed; stale actions filtered; canary clean | unit + canary scan | `python -m unittest tests.test_batch_report tests.test_report tests.test_batch tests.test_run_baseline -v` | no, created by the task | ✅ green |
| 09-08-01 | 09-08 | 3 | BATCH-01, BATCH-06, OPS-01 | T-09-34, T-09-35, T-09-39 | Real lock, download, discovery and cleanup through the production runtime | integration (fake database facade) | `python -m unittest tests.test_batch tests.test_run_baseline -v` | yes (extended) | ✅ green |
| 09-08-02 | 09-08 | 3 | BATCH-03 | T-09-34, T-09-38 | Held or lost lock stops the run; passwords required up front | subprocess + unit | `python -m unittest tests.test_batch -v` | yes (extended) | ✅ green |
| 09-08-03 | 09-08 | 3 | BATCH-02, BATCH-04, BATCH-05, OPS-02 | T-09-36, T-09-37, T-09-40 | Both orders named before staging; recognition without reload; duplicate zip refused | unit + fault injection | `python -m unittest tests.test_batch tests.test_batch_local tests.test_batch_download tests.test_audit -v` | yes (extended) | ✅ green |
| 09-09-01 | 09-09 | 4 | BATCH-01, BATCH-07 | T-09-41, T-09-42 | IN-03 overlap refused; IN-06 kept file fails the run | integration (drop folder) | `python -m unittest tests.test_batch_inputs tests.test_batch tests.test_operator_zip_cli -v` | no, created by the task | ✅ green |
| 09-09-02 | 09-09 | 4 | OPS-02, BATCH-01 | T-09-43, T-09-44 | Exact acknowledgement only; dry run writes nothing | integration + tree digest | `python -m unittest tests.test_batch_inputs tests.test_run_baseline tests.test_batch_plan -v` | yes (extended) | ✅ green |
| 09-09-03 | 09-09 | 4 | RPT-01b, RPT-02b | T-09-45 | Report data only through validators; interrupted run recorded | integration + signal | `python -m unittest tests.test_batch_inputs tests.test_batch tests.test_batch_report -v` | yes (extended) | ✅ green |
| 09-10-01 | 09-10 | 5 | OPS-02 | T-09-47 | Re-run skips published, retries failed, keeps waiting | integration (two runs) | `python -m unittest tests.test_batch_faults -v` | no, created by the task | ✅ green |
| 09-10-02 | 09-10 | 5 | OPS-02 | T-09-47 | Three crash windows recover without a reload | fault injection (two runs) | `python -m unittest tests.test_batch_faults -v` | no, created by 09-10-01 | ✅ green |
| 09-10-03 | 09-10 | 5 | BATCH-02, BATCH-07 | T-09-48, T-09-49, T-09-50 | Every failure point isolated, recorded, exited and redacted | fault injection matrix | `python -m unittest tests.test_batch_faults -v` | no, created by 09-10-01 | ✅ green |
| 09-11-01 | 09-11 | 6 | all | T-09-53 | Read-only readiness; no live write by the executor | full suite + read-only check | `python -m unittest discover -s tests -p 'test_*.py'` | yes | ✅ green |
| 09-11-02 | 09-11 | 6 | BATCH-01, OPS-02 | T-09-53, T-09-55 | Real dry run writes no audit row | manual (operator) + read-only check | dry-run one-liner in 09-11 Task 2 | n/a | ✅ green |
| 09-11-03 | 09-11 | 6 | all | T-09-51, T-09-52, T-09-54, T-09-56 | Real run, QGIS check, skip on re-run, concurrent run refused | manual (operator) + read-only check | live one-liner in 09-11 Task 3 | n/a | ✅ green |
| 09-RF | review fix | 7 | BATCH-03, BATCH-05, BATCH-06, OPS-02, RPT-01b | T-09-18, T-09-34, T-09-39, T-09-56, T-09-58 | CR-01 lock rechecks before stage and publish (`pg_locks`); WR-01 report on a stopped run; WR-02 opt-in host free-space paths; WR-03 list-only staging prune; WR-04 published-but-unrecorded stays published, exit 1 | unit + fault matrix + live rolled back | `python -m unittest tests.test_batch tests.test_batch_faults tests.test_batch_local tests.test_inventory_config tests.test_audit tests.test_staging_prune -v` | yes | ✅ green |

*Status: ⬜ pending · ✅ green · ❌ red · ⚠️ flaky*

### Requirement-to-test map (from 09-RESEARCH)

| Req ID | Behavior | Test Type | Automated Command |
|--------|----------|-----------|-------------------|
| BATCH-01 | One run takes a fake-inbox downloadable order through scan, download, discovery, staging and publication, then writes the report | integration (fake Graph and session, stub DB steps) | `python -m unittest tests.test_batch -k tracer` |
| BATCH-02 | A failure at each per-order step is recorded, and later orders still run | fault injection | `python -m unittest tests.test_batch -k fault` |
| BATCH-03 | A second holder gets `batch_lock_held`; the lock is freed after `SIGKILL`; the advisory lock is refused to a second session and released when the holder dies | subprocess offline + live (test key) | `python -m unittest tests.test_runlock tests.test_batch_live -k advisory` |
| BATCH-04 | An order whose target table another order owns is refused before staging, and both orders are named | unit (fake cursor) + live rolled back | `python -m unittest tests.test_batch -k ownership tests.test_audit` |
| BATCH-05 | Disk checks 1 and 2: skip with a reason and keep the zip | unit (injected `disk_usage`) | `python -m unittest tests.test_batch_plan -k disk` |
| BATCH-06 | Cleanup keeps exactly the three proof files plus any db_load_*.stderr logs; symlink and `..` escapes are refused; `.tmp-*` dirs and older runs are untouched | unit on a temp tree | `python -m unittest tests.test_batch -k cleanup` |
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

- [x] New test modules:
  - [x] `tests/test_batch_plan.py` and `tests/test_batch_differential.py` (BATCH-05, BATCH-07, OPS-02)
  - [x] `tests/test_batch.py` (tracer, fault injection, cleanup, skip and recovery windows)
  - [x] `tests/test_runlock.py` (BATCH-03)
  - [x] `tests/test_batch_report.py` and `tests/test_show_audit.py` (RPT-01b, RPT-02b, OPS-01)
  - [x] `tests/test_batch_live.py`: the live or scratch-cluster tier, which skips when its environment is missing
  - [x] Added at planning: `tests/test_batch_download.py` (09-05), `tests/test_batch_local.py` (09-06), `tests/test_batch_inputs.py` (09-09), `tests/test_batch_faults.py` (09-10); the recovery, crash-window and fault tests live in `tests/test_batch_faults.py` rather than `tests/test_batch.py`
- [x] Edits to existing pinned tests, each in the same commit as its production change:
  - [x] `tests/test_evidence.py` (vocabulary totals)
  - [x] `tests/test_audit_provision.py` (table and grant pins)
  - [x] `tests/test_run_baseline.py` (the refusal without a flag)
  - [x] `tests/test_inventory_config.py` (`[batch]` tolerance)
  - [x] `tests/test_publish_order.py`, `tests/test_staging.py` and `tests/test_operator_zip_cli.py` (the lock)
- [x] Framework install: none

---

## Manual-Only Verifications

| Behavior | Requirement | Why Manual | Test Instructions |
|----------|-------------|------------|-------------------|
| Provision the `batch_runs` and `run_orders` tables (D-170, D-179) | OPS-01 | Superuser DDL that the operator runs by hand (D-126) | Run the amended `db/provision_vicmap_audit_v2.sql` as superuser with `ON_ERROR_STOP`, then check its verification block |
| Full live batch run (D-174) | BATCH-01..07, OPS-01/02, RPT-01b/02b | Needs the real inbox, the real database and new `vicmap.*` tables visible in QGIS | Steps: (1) confirm the tables are provisioned; (2) run `run_baseline.py --dry-run` and have the operator review it; (3) do the full real run, then the operator checks QGIS and `show_audit.py`; (4) re-run immediately to prove the skip, and start a concurrent invocation to prove the lock |

---

## Validation Sign-Off

- [x] All tasks have an `<automated>` verify or a Wave 0 dependency
- [x] Sampling continuity: no 3 consecutive tasks without an automated verify
- [x] Wave 0 covers all MISSING references
- [x] No watch-mode flags
- [x] Feedback latency < 60s
- [x] `nyquist_compliant: true` set in frontmatter

**Approval:** validated 2026-11-27

---

## Validation Audit 2026-11-27

| Metric | Count |
|--------|-------|
| Gaps found | 0 |
| Resolved | 0 |
| Escalated | 0 |

Every task row maps to an existing test module. The full suite ran with `python -m unittest discover -s tests -p 'test_*.py'` and gave 1880 OK with no skips; 4 of those are from an unrelated untracked `tests/test_wav_copy.py`. The live tier ran against the local dev database. Manual rows 09-04-03, 09-11-02 and 09-11-03 are recorded in 09-04-SUMMARY (D-179 provisioning) and 09-11-SUMMARY (the D-174 dry run, real run, re-run skip and concurrent refusal on the work server), with the local follow-up runs in 09-VERIFICATION. The code-review fixes added row 09-RF.
