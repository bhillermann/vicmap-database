---
phase: 09-batch-orchestrator
plan: 04
subsystem: audit
tags: [audit, ddl, d-170, d-176, d-171, d-179, advisory-lock, batch-03, batch-04, ops-01, mutants, checkpoint]
status: complete

requires:
  - phase: 09-batch-orchestrator
    plan: 01
    provides: evidence._BATCH_ORDER_STATUSES, _BATCH_PLAN_REASONS, ReasonCode.BATCH_LOCK_HELD and BATCH_LOCK_LOST, _require_closed, _require_batch_reason
  - phase: 07-audit-foundation-and-legacy-adoption
    provides: the six v2 tables, _STATE_SQL, decide_ownership, OwnershipRefused, AuditPolicy, _open_session, _provisioned_transaction (D-126)
  - phase: 04-transactional-publication-and-access
    provides: vicmap_audit.publication (the D-78 marker, read by read_last_published)
provides:
  - "db/provision_vicmap_audit_v2.sql: vicmap_audit.batch_runs and vicmap_audit.run_orders, run_orders_order_id_idx, two SELECT/INSERT grants, an eight-table verification block"
  - "vicmap_acquire/audit.py: BATCH_RUNS_TABLE, RUN_ORDERS_TABLE, PUBLICATION_TABLE, BATCH_LOCK_KEY, RunOrderRecord, LastPublishedRecord, record_batch_run, record_run_order, read_run_orders, read_published_shas, read_last_published, read_artifact_order, read_owned_tables, preflight_ownership, write_transaction, read_transaction, BatchLockHeld, BatchLockLost, BatchLockSession, acquire_batch_lock"
  - "tests/test_batch_live.py: LiveBatchLockTest (pid-derived key)"
affects: [09-07, 09-08, 09-09, 09-10, 09-11]

actuals:
  tokens: 20100
  tasks: 3
  commits: 2

plan_head_before: 8297610e3dc2b2f3861961930477d8cb16efd4ac
plan_head_after: 065b1c5f399bbe1ac94ab0fd6e010b284a98f190
commits: 2

tech-stack:
  added: []
  patterns:
    - "Batch ledger writers validate every scalar against a closed set or pattern before the first statement, issue one INSERT ... RETURNING, and fail closed (AuditFailure) when no row comes back"
    - "run_id (report directory, microseconds) and run_ts (run folder, seconds) have disjoint patterns, so one can never be recorded as the other"
    - "The batch lock is a session advisory lock on its own autocommit connection; release after close or SIGKILL is polled in tests, never asserted instant"
    - "Transaction helpers map only psycopg.Error to the closed failure (from None); every other exception propagates unchanged after rollback"

key-files:
  created:
    - tests/test_batch_live.py
  modified:
    - db/provision_vicmap_audit_v2.sql
    - vicmap_acquire/audit.py
    - tests/test_audit_provision.py
    - tests/test_audit.py

key-decisions:
  - "D-133's ALTER route is replaced in the DDL header by D-170's append-only route: the script's own text test forbids ALTER, so Phase 9 only appends tables and grants"
  - "audit._BATCH_RESULTS is the plan's four values (completed, completed_with_failures, run_failed, interrupted); evidence._BATCH_RUN_RESULTS (two values) is the report's narrower set and is left unchanged"
  - "download_result is 'downloaded' or any ReasonCode value; reason is a batch plan reason or any ReasonCode value, so an ownership refusal code is a valid run_orders reason"
  - "review_ack must be a tuple; an empty tuple is stored as NULL and read back as ()"
  - "read_last_published picks the newest outcome by outcome_id (identity order) and joins publication markers through order_layers, because publication has no order_id"
  - "The lock SELECT casts both key parts to integer so the two-int pg_try_advisory_lock overload is always chosen"
  - "preflight_ownership shares the target validation with claim_targets through a new _validate_targets; _validate_claim now checks run_ts and digest, then delegates"

patterns-established:
  - "DDL CHECK mutants are measured against the live rolled-back provision class alone, so the text pins cannot mask a live-oracle gap"
  - "Live readers set a non-UTC session TimeZone before reading, so a missing astimezone(utc) is visible on a UTC server"

requirements-completed: []

coverage:
  - id: D1
    description: "batch_runs and run_orders in the v2 script with append-only grants; the script runs twice in a rolled-back transaction, one valid row goes into each of the eight tables, and the loader is denied UPDATE, DELETE and TRUNCATE on all eight"
    requirement: OPS-01
    verification:
      - kind: integration
        ref: "tests/test_audit_provision.py#LiveProvisionAuditV2Test.test_script_runs_twice_and_loader_is_append_only"
        status: pass
      - kind: unit
        ref: "tests/test_audit_provision.py#ProvisionAuditV2ScriptTest"
        status: pass
    human_judgment: false
  - id: D2
    description: "Every CHECK, key and foreign key on the two new tables rejects a bad row as the loader (26 DDL mutants, all caught by the live class alone)"
    requirement: OPS-01
    verification:
      - kind: integration
        ref: "tests/test_audit_provision.py#LiveProvisionAuditV2Test.test_batch_table_constraints_fire_as_the_loader"
        status: pass
    human_judgment: false
  - id: D3
    description: "record_batch_run, record_run_order and read_run_orders validate before any statement, never commit, and round-trip as the loader in a rolled-back transaction"
    requirement: OPS-01
    verification:
      - kind: unit
        ref: "tests/test_audit.py#BatchLedgerWriterTest"
        status: pass
      - kind: integration
        ref: "tests/test_audit.py#LiveBatchLedgerTest"
        status: pass
    human_judgment: false
  - id: D4
    description: "acquire_batch_lock: a second session gets BatchLockHeld; the holder idles outside a transaction; SIGKILL and close release it (polled); check_alive raises BatchLockLost after the server ends the session"
    requirement: BATCH-03
    verification:
      - kind: integration
        ref: "tests/test_batch_live.py#LiveBatchLockTest"
        status: pass
      - kind: unit
        ref: "tests/test_audit.py#BatchLockCompositionTest"
        status: pass
    human_judgment: false
  - id: D5
    description: "preflight_ownership refuses the three refusal decisions in sorted order with the claim's own snapshot statement and never executes an INSERT"
    requirement: BATCH-04
    verification:
      - kind: unit
        ref: "tests/test_audit.py#PreflightOwnershipTest"
        status: pass
    human_judgment: false
  - id: D6
    description: "write_transaction and read_transaction commit/rollback/close and map driver errors to closed failures; the four ledger readers return the skip-rule and report data"
    requirement: OPS-01
    verification:
      - kind: unit
        ref: "tests/test_audit.py#TransactionHelperTest"
        status: pass
      - kind: integration
        ref: "tests/test_audit.py#LiveLedgerReadTest"
        status: pass
      - kind: integration
        ref: "tests/test_audit.py#LiveReadTransactionTest"
        status: pass
    human_judgment: false
  - id: D7
    description: "D-179: the two tables exist in the REAL database with the loader holding SELECT and INSERT only, provisioned by the operator by hand"
    requirement: OPS-01
    verification:
      - kind: manual
        ref: "Task 3: operator ran the script twice as gisuser, both exit 0, every verification value matched"
        status: pass
      - kind: integration
        ref: "Task 3 verify: 'v2 batch tables provisioned ok' (loader, read-only); test_audit, test_audit_provision, test_batch_live 116 OK, 0 skipped"
        status: pass
    human_judgment: true
    rationale: "Only the operator may run superuser DDL against the real database (D-126, D-179); the operator's run is recorded below"

metrics:
  started: 2026-11-20T10:36:00Z
  paused_at_checkpoint: 2026-11-20T10:58:00Z
  completed: 2026-11-23
---

# Phase 9 Plan 04: Batch Ledger, Advisory Lock and Ownership Preflight Summary

**Two append-only audit tables (`batch_runs` keyed (run_id, phase), `run_orders` keyed (run_id, order_id)) with validated writers. Also: a crash-safe advisory lock on its own autocommit session, transaction helpers, four ledger readers, and a write-free ownership preflight. The work is proven in rolled-back live transactions, and the operator provisioned the real tables at the D-179 checkpoint.**

## Status

Complete. Tasks 1 and 2 are committed. Task 3, the D-179 operator provisioning (`checkpoint:human-action`, `gate="blocking-human"`), was done by the operator by hand; the executor never ran the superuser script.

## Performance

- Started: 2026-11-20T10:36Z
- Paused at the checkpoint: 2026-11-20T10:58Z (about 22 min)
- Tasks: 3 of 3 (the third was the operator's)
- Resumed and closed after provisioning: 2026-11-23
- Files: 1 created, 4 modified
- Full suite: **1686 tests OK, 0 skipped** (baseline 1651; +35)

## Accomplishments

- `db/provision_vicmap_audit_v2.sql`: the two RESEARCH Pattern 6 tables, the `run_orders_order_id_idx` index and two `GRANT SELECT, INSERT` statements are appended after the existing grants. The header's D-133 ALTER paragraph is replaced with the D-170 append-only rule. The verification block now covers eight tables, and the stale order_layers/adoptions `expect: 0` lines are replaced with `batch_runs`/`run_orders` counts. Outside comments there are 0 ALTER, UPDATE, DELETE, DROP, TRUNCATE or REVOKE, and the reader role is never named.
- `audit.record_batch_run`, `record_run_order`, `read_run_orders`, `RunOrderRecord`. All take the caller's cursor and never commit.
- `audit.acquire_batch_lock` and `BatchLockSession`. The session is autocommit, has an `application_name`, and sets keepalives 30/10/3. It takes `pg_try_advisory_lock(int, int)`, has `check_alive()` (`SELECT 1` → `BatchLockLost`), and has an idempotent `close()` plus context-manager support. `BATCH_LOCK_KEY = (0x564D4150, 1)`, where the classid is the bytes "VMAP".
- `audit.write_transaction` and `read_transaction`; the read one is read-only and repeatable read.
- `audit.read_published_shas`, `read_last_published` (`LastPublishedRecord`), `read_artifact_order`, `read_owned_tables`.
- `audit.preflight_ownership`, with no INSERT and no claim (PROHIB-39).

## Task Commits

1. **Task 1 (tracer): DDL, append-only writers, rolled-back live round trip.** `81b1922` (feat). The tracer gate re-ran the verify end to end and it was green before expansion.
2. **Task 2: advisory lock, transaction helpers, readers, preflight.** `065b1c5` (feat).
3. **Task 3: D-179 operator provisioning.** No code commit: the operator ran the superuser DDL, recorded below.

## Measured Mutants

Each mutant was applied to the file, the named tests were run, and the file was restored. The harness is in the session scratchpad and is not committed.

| Target | Tests run | Mutants | Caught | Notes |
|--------|-----------|---------|--------|-------|
| DDL CHECKs, keys, FK, grants (`provision_vicmap_audit_v2.sql`) | `LiveProvisionAuditV2Test` only (no text pins) | 26 | 26 | Replacing the batch key with `(run_id, phase, recorded_at)` survived and was found to be **equivalent**: `now()` is fixed for the whole transaction, so the widened key still collides. It was replaced by `UNIQUE (run_id, phase, result)`, which was caught. |
| Writers and `read_run_orders` | `BatchLedgerWriterTest`, `LiveBatchLedgerTest` | 39 | 39 | The first run caught 38. `phase check dropped` survived because the test only tried `begun` with no result. Two cases with an unknown phase and a full finished payload were added, and then it was caught. |
| Lock, transactions, readers, preflight | 7 `test_audit` classes plus `test_batch_live` | 49 | 48 + 1 equivalent | The first run caught 46. Two were test gaps and were fixed: (1) `__exit__` not closing was hidden because the test called `close()` afterwards; (2) a reader skipping `astimezone(utc)` was hidden because the server session is UTC, so the live test now sets `TIME ZONE 'Australia/Melbourne'`. The equivalent one is `key length unchecked`: tuple unpacking raises the same `ValueError` before any connect. |

The killed lock mutants include: autocommit off, application_name dropped, keepalive value, keepalives skipped, blocking `pg_advisory_lock`, a single-int key, swapped key parts, a held result ignored, a connection left open on held or setup failure, driver text leaked, the key range widened, bool keys, `check_alive` swallowing or passing after close, close never closing, and a wrong lost code.

## Lock Release, Measured

These were measured on the real server with the test key `(0x4C495645, pid)`, never the production key, over 10 trials each. Release took 6.0 to 7.4 ms after SIGKILL and after `close()`. That is about the cost of opening the next connection. All 10 post-close trials acquired on the first try. The tests still poll with a 10 s deadline, as the plan requires.

## Live Test Design Before Provisioning

No new test skips because the real tables are missing. Every new live test that touches `batch_runs` or `run_orders` uses `_provisioned_transaction`: it runs the repository's v2 script inside a superuser transaction that is always rolled back, then does `SET ROLE vicmap_loader`. The lock tests touch no table. `LiveReadTransactionTest` opens loader sessions; one write body raises and one fails with a driver error, so both roll back. Before and after the work, a read-only check as the loader found 0 `LT*`/`livetest*` rows in the six real audit tables.

## Files Created/Modified

- `db/provision_vicmap_audit_v2.sql`: two tables, index, grants, header, verification block
- `vicmap_acquire/audit.py`: all exports listed under `provides`
- `tests/test_audit_provision.py`: eight-table pins, `test_batch_tables_follow_d170_d176`, per-table UPDATE probe column, two new seed rows, `test_batch_table_constraints_fire_as_the_loader`
- `tests/test_audit.py`: `BatchLedgerWriterTest`, `LiveBatchLedgerTest`, `PreflightOwnershipTest`, `TransactionHelperTest`, `BatchLockCompositionTest`, `LiveLedgerReadTest`, `LiveReadTransactionTest`
- `tests/test_batch_live.py` (new): `LiveBatchLockTest`

## Deviations from Plan

### Auto-fixed Issues

**1. [Rule 2 - Missing critical test] Live CHECK coverage for the new tables**
- **Found during:** Task 1, while planning the required DDL mutants
- **Issue:** The planned live test inserts one valid row per table and probes UPDATE and DELETE. That leaves every new CHECK unobserved, so a loosened CHECK would pass.
- **Fix:** Added `test_batch_table_constraints_fire_as_the_loader`: 22 rejected rows (each new CHECK, both keys, the FK, all three counts) plus accepted all-NULL and all-filled rows.
- **Commit:** `81b1922`

**2. [Rule 2 - Missing critical test] No-database composition tests for the lock**
- **Found during:** Task 2
- **Issue:** The live lock tests cannot catch the keepalive values, a wrong default key or name, or a connection left open on refusal.
- **Fix:** Added `BatchLockCompositionTest` with a patched `psycopg.connect`. Also added `LiveReadTransactionTest` so the read helper's read-only, repeatable-read session is checked on the real server.
- **Commit:** `065b1c5`

**3. [Rule 1 - Test gaps found by mutants]** The three gaps in the mutant table were fixed before each commit.

### Interpretations recorded

- `read_last_published`: "newest" means the highest `outcome_id`. `published_at` is `None` when no publication marker exists for that run and a table the order owns; the function returns `None` when the order has no published or recognised outcome.
- Both transaction helpers commit on success, including the read-only one, where the commit only ends the snapshot.
- `BatchLockSession.close()` closes the connection and does not call `pg_advisory_unlock`. The session end releases the lock, and the measured release was immediate on the first retry.
- The plan says the lock tests "skip, never fail, without either DSN". Both DSNs are set in this environment, so they run; the suite reports 0 skipped.

## Known Stubs

None.

## Threat Flags

| Flag | File | Description |
|------|------|-------------|
| threat_flag: test-superuser-terminate | tests/test_batch_live.py | `test_check_alive_raises_lost_once_the_server_ends_the_session` uses the superuser DSN to `pg_terminate_backend` one session. It matches by the pid read just before, the test-unique `application_name` and the loader user name, and asserts there is exactly one match first. It cannot end a real batch session (`vicmap_batch`) or any other client. This is a test-only surface under T-09-17. |

## D-179 Provisioning

Date: the operator's run was reported on 2026-11-23, with the resume signal "provisioned".

| Item | Value |
|------|-------|
| Superuser role used | `gisuser` (role name only; no credential recorded) |
| Script | `db/provision_vicmap_audit_v2.sql`, run with `ON_ERROR_STOP=1 --single-transaction` against database `vicmap` |
| Run 1 exit code | 0 |
| Run 2 exit code | 0 (idempotent) |
| (a) eight `to_regclass` values | `true`: all eight tables exist (orders, messages, artifacts, order_layers, adoptions, outcomes, batch_runs, run_orders) |
| (b) vicmap_loader INSERT, SELECT | `t` and `t` on all eight |
| (c) vicmap_loader UPDATE, DELETE, TRUNCATE | `f`, `f` and `f` on all eight |
| (d) `count(*)` batch_runs | 0 |
| (e) `count(*)` run_orders | 0 |
| (f) vicmap_reader USAGE on vicmap_audit | `f` |
| `'vicmap.vmadd_address'::regclass::oid` before (operator, step 1) | 1620821 |
| Same OID after (operator, step 5) | 1620821 (unchanged) |

Before provisioning (executor, read-only as `vicmap_loader`, 2026-11-20): the plan's grant check failed as expected. It listed exactly the 10 `batch_runs`/`run_orders` pairs, and the six Phase 7 tables passed. The server is PostgreSQL 17.5 and the client is `psql` 18.6.

Executor checks after the operator's response (all read-only as `vicmap_loader`; no DSN printed):

- Plan grant check (first Task 3 verify): printed `v2 batch tables provisioned ok`, with 40 table/privilege pairs and none wrong.
- `python -m unittest tests.test_audit tests.test_audit_provision tests.test_batch_live -v`: **Ran 116 tests, OK, 0 skipped**.
- Full suite `python -m unittest discover -s tests -p 'test_*.py'`: **Ran 1686 tests, OK, 0 skipped**.
- After the live tests and again after the full suite: `vicmap_audit.batch_runs` 0 rows, `vicmap_audit.run_orders` 0 rows, `vicmap.vmadd_address` OID 1620821.

## Next Phase Readiness

- Plans 09-07 to 09-11 can import everything listed under `provides`, and the real `batch_runs` and `run_orders` tables now exist with append-only loader grants.
- OPS-01, BATCH-03 and BATCH-04 are not marked complete; they are marked at phase completion.

## Self-Check: PASSED

- FOUND: db/provision_vicmap_audit_v2.sql, vicmap_acquire/audit.py, tests/test_audit_provision.py, tests/test_audit.py, tests/test_batch_live.py
- FOUND commits: 81b1922, 065b1c5 (ancestors of HEAD on main)
- Measured: 2 commits from plan_head_before 8297610 to plan_head_after 065b1c5
- Task 1 verify: 93 tests OK, 0 skipped. Task 2 verify: 116 tests OK, 0 skipped. Full suite: 1686 OK, 0 skipped.
- Task 3: grant check `v2 batch tables provisioned ok`; live audit tests 116 OK, 0 skipped; full suite 1686 OK, 0 skipped (2026-11-23)
- Acceptance greps: batch_runs CREATE 1, run_orders CREATE 1, forbidden words outside comments 0, `def record_run_order(` 1, `def acquire_batch_lock(` 1, `def preflight_ownership(` 1, `pg_try_advisory_lock` 2
