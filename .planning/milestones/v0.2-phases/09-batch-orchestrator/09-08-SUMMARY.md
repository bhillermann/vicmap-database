---
phase: 09-batch-orchestrator
plan: 08
subsystem: batch-orchestrator
tags: [production-runtime, batch-01, batch-02, batch-03, batch-04, batch-05, batch-06, ops-01, ops-02, d-98, d-171, d-177, tracer, mutants, oracle]
status: complete

requires:
  - phase: 09-batch-orchestrator
    plan: 01
    provides: BatchRuntime, BatchLedger, read_local_zip, make_discover_step, process_order, run_batch, render_event
  - phase: 09-batch-orchestrator
    plan: 03
    provides: runlock.acquire_run_lock, stage_order.stage_run_directory, publish_order.publish_run_directory
  - phase: 09-batch-orchestrator
    plan: 04
    provides: audit.acquire_batch_lock, BATCH_LOCK_KEY, write_transaction, read_transaction, record_batch_run, RunOrderRecord, record_run_order, read_published_shas, read_artifact_order, preflight_ownership
  - phase: 09-batch-orchestrator
    plan: 05
    provides: batch_download.resolve_download_target, acquire_by_download, download_policy_from_config, origin_policy_from_config
  - phase: 09-batch-orchestrator
    plan: 06
    provides: batch_local.recognise_published, clean_run_directory, download_space_ok, unpack_space_ok; config.load_batch_config
provides:
  - "vicmap_acquire/batch.py: BatchDatabase (Protocol), AuditLedger(policy, password), ProductionDatabase(*, staging_policy, publish_policy, audit_policy, loader_password, reader_password, fingerprint_hex_chars), production_runtime(config_path, environ, *, graph_factory, clock, session_factory=None, database=None) -> BatchRuntime"
  - "run_baseline.py: with no --inventory-only and no injected factory, main builds batch.production_runtime (the D-98 refusal is gone from the CLI; the reason code stays in evidence.py)"
affects: [09-09, 09-10, 09-11]

actuals:
  tokens: 27300
  tasks: 3
  commits: 3

plan_head_before: 9c80f3a22f900c8988a5b03ecc175774c431a987
plan_head_after: c26c4e2c03314b89a8273d63c3074ea30371669b
commits: 3

tech-stack:
  added: []
  patterns:
    - "One database facade (BatchDatabase) behind the whole runtime: every database call is one method, so the real filesystem steps run offline against a recording fake"
    - "Runtime locks as a small holder object: its hold() context manager takes the file lock then the database lock, and check_alive delegates to whichever session is held at that moment"
    - "A stateful fake audit store behind a patched audit.write_transaction runs the REAL audit writers, keeps artifacts rows by hash across commits, and drops a rolled-back transaction's rows"

key-files:
  created: []
  modified:
    - vicmap_acquire/batch.py
    - run_baseline.py
    - tests/test_batch.py
    - tests/test_run_baseline.py

key-decisions:
  - "production_runtime checks both passwords first, before it loads any config, so a missing password is config_invalid before any lock, graph call or report (RESEARCH Pitfall 6)"
  - "The runtime's lock wrapper maps audit-level lock failures (BatchLockHeld, any coded AuditFailure, a dead session) to RunFailure as well as ProductionDatabase, so a facade that raises audit exceptions still stops the run with the right closed reason"
  - "A repeat artifacts insert is accepted only when read_artifact_order names this order; a missing row on a repeat (None) is refused too, failing closed"
  - "Download progress lines are rendered through a guarded sink: a progress line that cannot be built or written never fails a download"
  - "batch.py imports stage_order, publish_order and read_mailbox at module level; run_baseline still imports batch only lazily inside main, so the inventory-only import probes are unchanged"

requirements-completed: []

coverage:
  - id: D1
    description: "Offline tracer: run_baseline.main through production_runtime with FakeDatabase and a fake session takes and releases the real file lock, re-fetches the mail (second graph-factory call), downloads with the real downloader, runs real discovery, sees the ten facade calls in order, and leaves only the keep list in the run folder"
    requirement: BATCH-01
    verification:
      - kind: integration
        ref: "tests/test_batch.py#ProductionRuntimeTracerTest.test_downloadable_order_through_production_runtime"
        status: pass
    human_judgment: false
  - id: D2
    description: "No factory builds batch.production_runtime; a missing config or either missing password is config_invalid before any graph call, lock file or report; the same config with both passwords builds a runtime without contact"
    requirement: BATCH-01
    verification:
      - kind: unit
        ref: "tests/test_run_baseline.py#ProductionCliTest"
        status: pass
    human_judgment: false
  - id: D3
    description: "A real holder process on runs/.batch.lock stops the run before any graph or database call; a held database lock or connection failure exits 1 and frees the file lock; a lost lock session stops the run between orders with run_failed recorded"
    requirement: BATCH-03
    verification:
      - kind: integration
        ref: "tests/test_batch.py#ProductionLockTest"
        status: pass
    human_judgment: false
  - id: D4
    description: "Dry runs preflight with dry_run=True and write nothing; real runs preflight before begin_run; a preflight failure exits 1 before the scan"
    requirement: BATCH-03
    verification:
      - kind: integration
        ref: "tests/test_batch.py#ProductionPreflightTest"
        status: pass
    human_judgment: false
  - id: D5
    description: "Each ProductionDatabase method calls its library function with the right policy, password and arguments; the reader password reaches only publish_run_directory and verify_reader_access; the lock uses audit.BATCH_LOCK_KEY"
    requirement: OPS-01
    verification:
      - kind: unit
        ref: "tests/test_batch.py#ProductionDatabaseTest"
        status: pass
    human_judgment: false
  - id: D6
    description: "Checksum mismatch, both disk checks, stage failure, reader failure after publish, cleanup refusal and a duplicate zip under another order are each one closed outcome; the next order still runs; the zip, sidecar and run folder stay"
    requirement: BATCH-02
    verification:
      - kind: integration
        ref: "tests/test_batch.py#ProductionAdapterTest"
        status: pass
    human_judgment: false
  - id: D7
    description: "An ownership refusal at the read-only preflight or at promotion names both orders and the table; the preflight path never stages or publishes"
    requirement: BATCH-04
    verification:
      - kind: integration
        ref: "tests/test_batch.py#OwnershipHardStopTest"
        status: pass
    human_judgment: false
  - id: D8
    description: "The real recognise_published over a run folder real discovery made: a RESUME classification owned by the order is recognised with reader verification and no load; an unproven one loads from the zip on disk; a published hash is skipped with no step"
    requirement: OPS-02
    verification:
      - kind: integration
        ref: "tests/test_batch.py#RecognitionWiringTest"
        status: pass
    human_judgment: false
  - id: D9
    description: "AuditLedger runs the real audit writers: one committed transaction per call, the duplicate-zip refusal and rollback (checked against an enumerated oracle), the exact run_orders row, and batch_runs failures as run failures"
    requirement: OPS-01
    verification:
      - kind: unit
        ref: "tests/test_batch.py#AuditLedgerTest"
        status: pass
    human_judgment: false

metrics:
  started: 2026-11-22T23:15:00Z
  completed: 2026-11-22T23:50:00Z
  duration: 35min
---

# Phase 9 Plan 08: The Production Batch Runtime Summary

**`batch.production_runtime` connects every step of the 09-01 skeleton to the real functions built in Plans 09-03 to 09-06. The steps are:**
- **the file lock, then the advisory lock;**
- **the `AuditLedger`;**
- **the re-verified download;**
- **both free-space checks;**
- **discovery;**
- **the read-only ownership preflight;**
- **staging and publication through `stage_run_directory` and `publish_run_directory`;**
- **recognition and cleanup.**

**Every database call goes through one `BatchDatabase` facade, and every library function is reached as a module attribute. `run_baseline.py` without `--inventory-only` now runs this production runtime. The D-98 refusal is gone from the CLI.**

## Status

Complete. All three tasks are committed, and the plan has no checkpoint. Everything was proven offline:
- The file lock, downloader, discovery and cleanup ran for real in temp directories.
- `FakeDatabase` stood in for every database call.
- `run_baseline.py` was never run against the real config, mailbox or database.

The live proof is the operator's Plan 09-11 run.

## Performance

- Duration: about 35 min
- Tasks: 3 of 3
- Files: 4 modified
- Full suite: **1778 tests OK, 0 skipped**. The baseline was 1727.
  - tests/test_batch.py gained 48 tests.
  - tests/test_run_baseline.py gained 3 net: 5 in `ProductionCliTest`, with 2 old refusal tests removed.

## Accomplishments

- `AuditLedger(policy, password)` opens one committed `audit.write_transaction` per call.
  - `begin_run` and `finish_run` write the `batch_runs` rows. An `AuditFailure` in either becomes `RunFailure(db_audit_record_failed)`.
  - `record_intake` writes order, message (`ready_notification`, the selected message's received time) and artifact (origin from the acquired zip). When the insert is a repeat and `read_artifact_order` does not name this order, it raises `StepFailure(batch_artifact_order_conflict)` inside the transaction, so the transaction rolls back.
  - `record_published` writes a `published` outcome at the discovery run timestamp.
  - `record_recognised` writes the delivery plus a `recognised` / `published_by_earlier_run` outcome at the proof's run timestamp. It writes no marker and no backfill.
  - `record_order_result` writes `RunOrderRecord` straight from the `OrderOutcome`.
- `ProductionDatabase` has one method per facade call:
  - `lock` uses `audit.BATCH_LOCK_KEY`. `BatchLockHeld` becomes `batch_lock_held` and `ConnectionFailed` becomes `db_connection_failed`. A dead session is `batch_lock_lost`. The session is closed on every exit.
  - `preflight` reads and renders the identity. It runs the rolled-back privilege probe only on a real run.
  - `published`, `owners` and `preflight_ownership` run inside a `read_transaction`.
  - `classify` calls `publish.classify_publication_state`.
  - `stage` and `publish` call the CLIs' shared functions. After publishing, the summary event is rendered.
  - `verify_reader` calls `publish.verify_reader_access`.
  - The reader password reaches only publication and reader verification.
- `production_runtime` works in this order:
  - It checks both passwords first.
  - It loads the inventory, acquisition, discovery, database and batch configs.
  - It builds the staging, publish, audit, download and origin policies. A bad policy value is `config_invalid`.
  - It wires every `BatchRuntime` field and contacts nothing until `run_batch` runs it.
- `run_baseline.py`: `factory = batch.production_runtime if batch_runtime_factory is None else batch_runtime_factory`. Two things are unchanged:
  - `--inventory-only` behaves as before.
  - `ReasonCode.BATCH_PROCESSING_NOT_IMPLEMENTED` stays in evidence.py, so the vocabulary totals do not move.

## Task Commits

1. **Task 1 (tracer): production_runtime, the facade and the CLI switch.** `10e2180` (feat).
   - RED first: the new tests ran before any implementation, with 10 failures and 3 errors.
   - Tracer gate: the verify command (`tests.test_batch tests.test_run_baseline`) was re-run end to end. It reported 77 tests OK, including `test_downloadable_order_through_production_runtime ... ok`.
   - Full suite at this commit: 1731 OK, 0 skipped.
2. **Task 2: lock, password and preflight wiring.** `9694add` (test). The verify command passed with 46 tests OK. No gap was found in Task 1's wiring, so batch.py was not changed. The mutation pass below shows these tests can fail.
3. **Task 3: adapters, ownership, recognition and the ledger.** `c26c4e2` (test). The verify command (`tests.test_batch tests.test_batch_local tests.test_batch_download tests.test_audit`) reported 255 tests OK, none skipped. batch.py was not changed.

## Measured Mutants

Each mutant was applied to the file, then `tests.test_batch tests.test_run_baseline` was run and the file was restored. The harness is in the session scratchpad and is not committed. `git status` was clean apart from the test file being worked on.

| ID | Mutant | Result |
|----|--------|--------|
| M01 | Database lock taken before the file lock | killed (7 failures) |
| M02 | Reader password not required | killed (3 failures, 1 error) |
| M03 | Loader password handed to ProductionDatabase as the reader password | killed (1) |
| M04 | Dry run also runs the privilege probe | killed (1) |
| M05 | Duplicate-zip conflict check removed | killed (6) |
| M06 | An unreadable owner on a repeat counts as this order | killed (2, by the oracle) |
| M07 | A lost lock session is ignored | killed (2) |
| M08 | A non-production lock key | killed (1) |
| M09 | Zip on disk used without re-hashing | killed (1) |
| M10 | Unpack-space check skipped | killed (1) |
| M11 | Download-space check skipped | killed (1) |
| M12 | Cleanup never runs | killed (5 failures, 1 error) |
| M13 | Recognition trusts any classification | killed (2) |
| M14 | Recognition ignores the owners | killed (2) |
| M15 | Recognised orders skip reader verification | killed (1) |
| M16 | Ownership preflight skipped | killed (3 failures, 1 error) |
| M17 | Ownership preflight in a write transaction | killed (1) |
| M18 | `published()` true for any recorded hash | killed (1) |
| M19 | run_orders drops review_ack | killed (1) |
| M20 | Recognised outcome recorded as published | killed (1) |
| M21 | Publication summary event not rendered | killed (1) |
| M22 | begin_run audit failure not mapped to a run failure | killed (2 errors) |
| M23 | Runtime lock wrapper loses its explicit `BatchLockHeld` branch | **equivalent**: the next branch maps any coded `AuditFailure` through `_coded_reason`, which gives the same `batch_lock_held` |
| M24 | A held file lock mapped to `batch_lock_unavailable` | killed (1) |
| M25 | Intake always records origin `email_download` | survived the first run, so it was a test gap. Fixed by adding `test_intake_records_the_origin_the_acquired_zip_carries` (operator_zip). Re-run: killed (1) |
| M26 | Recognised delivery always records origin `email_download` | killed (1) |
| M27 | Stage given the reader password | killed (2) |
| M28 | Re-fetch from a wrong folder | killed (1). This needed the graph-factory kwargs assertion added to the tracer. |
| M29 | run_baseline refuses again without a factory | killed (11) |
| M30 | Lock session not closed | killed (1) |

Total: 30 mutants. 29 are caught (M25 after its test gap was fixed) and 1 is equivalent (M23).

## Differential Oracle

The plan carries no differential-oracle requirement. It adds no parsing or visibility judgement, and the batch's pure decisions stay in `batch_plan`, which 09-02's oracle covers.

The one judgement this plan adds is whether a repeat artifacts insert is accepted. It is checked by `AuditLedgerTest.test_the_conflict_rule_against_an_enumerated_oracle`:
- The oracle table is written from the RESEARCH Pitfall 7 and Pattern 11 text alone.
- It covers insert (new, repeat) × existing owner (None, this order, another order), for both `record_intake` and `record_recognised`: 12 cases.
- For each case it checks the result, the commit and the rollback.
- It catches M05 and M06.

## Safety

- No real `run_baseline.py`, `read_mailbox.py`, `stage_order.py`, `publish_order.py`, `ingest_zip.py` or `show_audit.py` invocation was made. The batch was never run for real to prove the refusal is gone.
- No test in this plan opens a database connection:
  - `FakeDatabase` replaces the facade.
  - `ProductionDatabaseTest` patches every library function.
  - `AuditLedgerTest` patches `audit.write_transaction`.
- The full suite's existing live tiers (09-04, 09-07) ran as in the 1727 baseline, inside rolled-back transactions.
- Secrets in the tests are canary strings. The tracer asserts that neither password, nor any URL, graph ID or temp path, appears on stdout, on stderr or in batch.json.

## Files Created/Modified

- `vicmap_acquire/batch.py`: `BatchDatabase`, `AuditLedger`, `_CheckedLockSession`, `ProductionDatabase`, `_RunLocks`, `_render_download_progress`, `production_runtime`. The module docstring now describes the production runtime.
- `run_baseline.py`: the production runtime is the default factory. The refusal branch and its docstring paragraph are removed.
- `tests/test_batch.py`:
  - Fakes and helpers: `FakeDatabase`, `_FakeSession`, `_FakeResponse`, `_ProductionCase`, `_Holder`, `_FakeAuditStore`, `_FakeAuditCursor`.
  - New classes: `ProductionRuntimeTracerTest`, `ProductionLockTest`, `ProductionPreflightTest`, `ProductionDatabaseTest`, `ProductionAdapterTest`, `OwnershipHardStopTest`, `RecognitionWiringTest`, `AuditLedgerTest`.
  - `_FakeGraph` now records its factory kwargs.
- `tests/test_run_baseline.py`:
  - `ProductionCliTest` was added.
  - The three refusal tests were replaced: one renamed and asserting `config_invalid`, and two removed in favour of `ProductionCliTest`.
  - `BatchCliFlagTest`'s no-runtime test now asserts `config_invalid` before any graph call, lock or report.

## Deviations from Plan

### Auto-fixed Issues

**1. [Rule 2 - Missing critical test] Download free-space wiring**
- **Found during:** Task 3
- **Issue:** The plan's behavior list pins the unpack check (D-166 check 2) through the runtime but not the download check (check 1). Nothing pinned `download_space_ok(artifacts_dir, max_bytes)`.
- **Fix:** Added `ProductionAdapterTest.test_not_enough_space_to_download_skips_the_order_before_any_contact`. It catches M11.
- **Commit:** `c26c4e2`

**2. [Rule 2 - Missing critical test] Re-fetch graph arguments**
- **Found during:** Task 3
- **Issue:** `_FakeGraph.factory` ignored its kwargs, so a re-fetch from the wrong mailbox or folder would pass.
- **Fix:** `_FakeGraph` now records factory kwargs. The tracer asserts that both calls receive the configured mailbox, the folder and the environment's credential. It catches M28.
- **Commit:** `c26c4e2`

**3. [Rule 1 - Test gap found by a mutant] Intake origin**
- **Issue:** M25 survived.
- **Fix:** Added an operator_zip intake test.
- **Commit:** `c26c4e2`

### Interpretations recorded

- **Password check order.** The plan lists "load the configs, require both passwords", and also says "before anything else". The passwords are checked first. Both steps come before any side effect, and both failures are `config_invalid`.
- **Lock key.** `ProductionDatabase.lock` passes `key=audit.BATCH_LOCK_KEY` explicitly, although it equals the default, so the call itself pins the key (M08).
- **Run-level ledger writes.** The plan maps `begin_run`/`finish_run` failures to `db_audit_record_failed`. The other ledger writers let their `AuditFailure` propagate, and `process_order` fails that one order with the failure's own code (`db_audit_record_failed` or `db_connection_failed`).
- **Test helpers.** `ProductionCliTest` appends a `[batch]` section to `_config_text()` in its own `setUp`. The shared helper is unchanged, so the inventory tests keep their exact config.

## Known Stubs

None:
- `production_runtime` passes no drop-folder input and no collisions.
- batch.json still renders `not_yet_known` for the audit-sourced fields, as 09-07 specified.

Plan 09-09 adds the drop folder, `--accept-review`, the production dry-run checks and those report fields.

## Threat Flags

None. The new surface is listed in the plan's threat model (T-09-34 to T-09-40) and is mitigated as specified:
- file lock, then advisory lock;
- separate committed audit transactions;
- the duplicate-zip refusal;
- the read-only ownership preflight;
- passwords only from the environment, with the reader password limited to publication and reader verification;
- cleanup only after a publish;
- recognition through predicate P plus a reader proof.

## Next Phase Readiness

- Plan 09-09 can add the drop folder and `--accept-review` on top of `production_runtime`. It can extend `BatchRuntime` with defaulted fields and feed the report's audit-sourced fields.
- Plan 09-10 can build its fault and crash-window matrix on `FakeDatabase`, `_FakeAuditStore` and `_ProductionCase`.
- Plan 09-11 is the first real run of the command, at the operator's checkpoints. The O365 credential it uses is read-only but tenant-wide.
- BATCH-01 to BATCH-06, OPS-01 and OPS-02 are not marked complete. They are marked at phase completion.

## Self-Check: PASSED

- FOUND: vicmap_acquire/batch.py, run_baseline.py, tests/test_batch.py, tests/test_run_baseline.py
- FOUND commits: 10e2180, 9694add, c26c4e2 (ancestors of HEAD on main)
- Measured: 3 commits from plan_head_before 9c80f3a to plan_head_after c26c4e2
- Verify runs:
  - Task 1: 77 OK.
  - Task 2: 46 OK.
  - Task 3: 255 OK, 0 skipped.
  - Full suite: 1778 OK, 0 skipped.
- Acceptance greps:
  - `def production_runtime(` 1;
  - `BATCH_PROCESSING_NOT_IMPLEMENTED` in run_baseline.py 0 and in evidence.py 2;
  - driver words in batch.py 0;
  - `acquire_run_lock(` 1;
  - `acquire_batch_lock(` 1.
