---
phase: 10-baseline-completion-report
plan: 02
subsystem: baseline-completion-check
tags: [audit-snapshot, reader-proof, batch-lock-probe, rpt-04, d-183, d-184, d-186, d-187, d-190]
status: complete

requires:
  - phase: 09-batch-orchestrator
    provides: audit.read_transaction, acquire_batch_lock, BATCH_LOCK_KEY, run_orders and outcomes readers
  - phase: 04-publication
    provides: publish._connect_as_reader, the Victoria-extent GiST probe, the zero-row insert denial probe
provides:
  - "audit.read_completion_audit: per owned table the live OID, newest publication marker and loaded row count, with no count(*)"
  - "audit.read_batch_lock_held: a passive pg_locks probe that sees a batch lock held by any session"
  - "publish.verify_reader_tables: one real reader login, one ReaderTableProof per table (read, GiST probe, insert denial, reltuples)"
affects: [10-03, 10-04, 10-05]

actuals:
  tokens: 17000
  tasks: 3
  commits: 3

plan_head_before: 8beaef7af59f73701c10787561a55f35d45cb154
plan_head_after: 7624e3d3e26b3836f1d1c80361e1efd5453d17bb
commits: 3

tech-stack:
  added: []
  patterns:
    - "Live audit tests seed ownership, markers and validation rows inside a rolled-back superuser transaction and create even the fixture tables inside it, so nothing is committed for the audit edges"
    - "Committed fixtures only for the reader proof (a real login needs committed grants): pid-scoped livetest_* schema, role and tables, dropped in cleanup"
    - "Per-table rollback in the reader session so a denied or missing table never poisons the next"

key-files:
  created:
    - tests/test_completion_live.py
  modified:
    - vicmap_acquire/audit.py
    - vicmap_acquire/publish.py
    - tests/test_audit.py
    - tests/test_publish.py

key-decisions:
  - "The loaded row count comes from staging_validation joined on the newest marker's (run_ts, manifest_digest, target_table); the newest marker is ordered by published_at, recorded_at, run_ts, all descending"
  - "verify_reader_tables records write_denied False (never raises) when the zero-row insert succeeds or hits an IntegrityError; only InsufficientPrivilege counts as denied"
  - "The reader session is not read-only, so a denial can only come from a privilege error"
  - "A spatial-probe or insert-probe driver error leaves select_ok True with failure query_failed; a read-step driver error gives select_ok False"

patterns-established:
  - "reltuples is cast to bigint in SQL and stays -1 for a never-analysed table; the caller treats a negative value as unavailable"

requirements-completed: []  # RPT-04 closes with the 10-05 live proof

coverage:
  - id: D1
    description: "Tracer: a committed livetest table, owned and marked in a rolled-back transaction, reads back as the loader with matching OIDs and loaded count 4, and a real reader login proves it readable (spatial 3, write denied, reltuples 4)"
    requirement: RPT-04
    verification:
      - kind: integration
        ref: "tests/test_completion_live.py#CompletionSeamsTracerTest.test_one_published_table_is_marked_loaded_and_readable"
        status: pass
    human_judgment: false
  - id: D2
    description: "verify_reader_tables classifies granted, non-spatial, revoked, dropped, INSERT-granted and a revoked middle table, and a wrong password raises ReaderRoleUnavailable with no driver text"
    requirement: RPT-04
    verification:
      - kind: integration
        ref: "tests/test_completion_live.py#ReaderTablesLiveTest"
        status: pass
      - kind: unit
        ref: "tests/test_publish.py#VerifyReaderTablesValidationTest"
        status: pass
    human_judgment: false
  - id: D3
    description: "Every reader proof agrees with the superuser's has_table_privilege answers for SELECT and INSERT, and a dropped table is table_missing"
    requirement: RPT-04
    verification:
      - kind: integration
        ref: "tests/test_completion_live.py#ReaderTablesPrivilegeOracleTest.test_every_proof_matches_the_catalogue"
        status: pass
    human_judgment: false
  - id: D4
    description: "read_completion_audit returns sorted orders and tables, the newest marker's OID, run and count (published_at, then recorded_at, then run_ts), adoption and no-marker tables, dropped and replaced tables, last run and last published delivery; it never counts rows"
    requirement: RPT-04
    verification:
      - kind: integration
        ref: "tests/test_completion_live.py#CompletionAuditLiveTest"
        status: pass
      - kind: integration
        ref: "tests/test_completion_live.py#CompletionAuditCountOracleTest"
        status: pass
      - kind: unit
        ref: "tests/test_audit.py#CompletionAuditStatementTest"
        status: pass
    human_judgment: false
  - id: D5
    description: "read_batch_lock_held sees a lock held by another session through acquire_batch_lock, not a different key, and not after release, and takes nothing"
    requirement: RPT-04
    verification:
      - kind: integration
        ref: "tests/test_completion_live.py#BatchLockProbeLiveTest.test_the_probe_sees_a_held_key_only_while_it_is_held"
        status: pass
    human_judgment: false

metrics:
  duration: 35min
  completed: 2026-11-27
---

# Phase 10 Plan 02: Completion Audit Snapshot and Reader Proof Summary

**`audit.read_completion_audit`, `audit.read_batch_lock_held` and `publish.verify_reader_tables` give the completion check its two database reads: a loader-side per-table snapshot (live OID, newest marker, loaded count, no `count(*)`) and a per-table proof from a real reader login, plus a passive batch-lock probe.**

## Performance

- **Duration:** about 35 min
- **Tasks:** 3 of 3
- **Files:** 1 created, 4 modified
- **Full suite:** 1998 tests OK, none skipped (1963 at the start of the plan, 35 added)

## Accomplishments

- `read_completion_audit(cursor, *, order_ids, publish_schema)`: per order (sorted, unique) every owned table (sorted) with source, the live OID of an ordinary table of that name, the newest marker (OID and run_ts) and the `staging_validation.row_count` joined on that marker, plus the newest `run_orders` row and the last published delivery. One marker statement per table; no counting, no write string.
- `verify_reader_tables(policy, *, reader_password, tables)`: one `_connect_as_reader` session, one geometry lookup, then per table a `SELECT * LIMIT 5`, the Victoria-extent GiST probe for reader-visible `geom` tables, a zero-row insert and the `reltuples` read, with a rollback after every table and every per-table error. Failures are closed (`select_denied`, `table_missing`, `query_failed`); `ReaderRoleUnavailable` only for a failed login; driver text never leaves the module.
- `read_batch_lock_held(cursor, *, key=BATCH_LOCK_KEY)`: the holder's own `pg_locks` check without the pid filter, validated by `_require_lock_key`. Live with a pid-derived key: true while another session holds it, false for another key, false after release.
- Live oracle: for six fixtures (granted spatial, granted non-spatial, revoked, dropped, INSERT-granted, a second granted spatial) each proof equals the superuser's `has_table_privilege` answer; the seeded loaded count equals an exact `count(*)` of the fixture.
- Mutants checked: removing the pid filter from the probe, and reordering the marker `ORDER BY` in two ways, each fail a live test; making `IntegrityError` count as denied fails an offline test. One rollback removal (right after a denied read) survives because the final per-table rollback makes it equivalent.

## Task Commits

1. **Task 1: Tracer** - `7099a21` (feat)
2. **Task 2: Per-table failures and the privilege oracle** - `13f8dd2` (test)
3. **Task 3: Lock probe, audit edges, count oracle** - `7624e3d` (feat)

## Deviations from Plan

### Plan-order deviations (no behaviour change)

- Task 1's commit holds the whole of `verify_reader_tables`, including the failure classification the plan assigns to Task 2 (the function was designed once). Task 2's commit is therefore tests only, and they passed on first run.
- `read_batch_lock_held` and `_LOCK_VISIBLE_SQL` were written with Task 1's audit code and held back until Task 3's commit, so Task 3's commit carries them as the plan lists.
- The audit-edge live tests create their fixture tables and schema inside the rolled-back transaction instead of committing them, so only the reader-proof tests and the count oracle commit anything (all pid-scoped `livetest_*`, dropped in cleanup; verified 0 schemas and 0 roles left after the run).

### Auto-fixed Issues

None.

## Interpretation choices (flag for Plans 10-03 and 10-04)

- A spatial-probe or insert-probe driver error gives `failure="query_failed"` with `select_ok=True`; a read-step error gives `select_ok=False`. Completion should key off `failure`, not `select_ok` alone.
- `reltuples` is the bigint cast; a never-analysed table gives `-1` (not `None`). `None` means the reader sees no ordinary table of that name.
- A table the reader cannot select is not listed by `information_schema.columns`, so its proof has `spatial=False` even if the table has a `geom` column.
- `read_completion_audit` requires a tuple of order IDs (a list or `None` raises `ValueError`); an order ID may be any `[A-Za-z0-9]+` string.

## Known Stubs

None.

## Threat Flags

None. No new endpoint, auth path or schema; the new SQL is SELECT-only on the loader side and a zero-row insert (always rolled back) on the reader side, covered by T-10-09 to T-10-15.

## Issues Encountered

None.

## Next Phase Readiness

Plan 10-03 can map `CompletionOrderAudit`, `CompletionTableAudit`, `ReaderTableProof` and `read_batch_lock_held` into `completion.py`'s `OrderLedger`, `TableLedger`, `TableReadProof` and the lock probes, exactly as named in the plan's contract block.

## Self-Check: PASSED

- FOUND: tests/test_completion_live.py, vicmap_acquire/audit.py (`def read_completion_audit(`, `def read_batch_lock_held(`), vicmap_acquire/publish.py (`def verify_reader_tables(`)
- FOUND commits: 7099a21, 13f8dd2, 7624e3d (ancestors of HEAD)
- `python -m unittest discover -s tests -p 'test_*.py'`: 1998 tests OK
- No `livetest_cpub_%` schema or `livetest_crdr_%` role left after the run
