---
phase: 09-batch-orchestrator
plan: 10
subsystem: batch-orchestrator
tags: [fault-injection, crash-windows, recovery, batch-02, batch-07, ops-02, d-159, d-160, d-162, d-164, prohib-33, prohib-42, tracer, mutants]
status: complete

requires:
  - phase: 09-batch-orchestrator
    plan: 08
    provides: batch.production_runtime(database=, session_factory=), BatchDatabase, the real file lock, downloader, discovery, recognition and cleanup wiring
  - phase: 09-batch-orchestrator
    plan: 09
    provides: the drop folder inside the batch, --accept-review, the report reads, SIGTERM as interrupted
provides:
  - "tests/test_batch_faults.py: StatefulFakeDatabase (a BatchDatabase whose ledger keeps artifacts, outcomes, run_orders and batch_runs across runs), RecoveryTracerTest, CrashWindowTest, FaultMatrixTest (52 injection points), RunLevelFaultTest (8 run-level faults)"
affects: [09-11]

actuals:
  tokens: 21000
  tasks: 3
  commits: 4

plan_head_before: f9335351dd21d7d681cba8347474dc9a30ee5852
plan_head_after: ee856e3c28cfa2f52a6de703ad98f59ed3f38f1d
commits: 4

tech-stack:
  added: []
  patterns:
    - "A stateful facade fake: each ledger call is one committed transaction, a fault raised before the change leaves nothing behind, and published()/classify() answer from what earlier runs committed, so multi-run recovery is tested through the real runtime"
    - "One-shot faults keyed by (facade call, order ID): the crash run is interrupted, and the recovery run is a plain re-run over the same root and ledger"
    - "Per-order zips made distinct by a zip comment, so the artifacts hash key behaves as in production while real discovery still finds the fixture's layer"
    - "A table-driven fault matrix in which each row is arranged only through the facade fake, the fake graph or session, or a module attribute the batch calls through"

key-files:
  created:
    - tests/test_batch_faults.py
  modified: []

key-decisions:
  - "No batch.py change: all 52 matrix rows, 8 run-level faults, the tracer and the three crash windows passed against the 09-09 code, and the 35-mutant pass shows the tests can fail"
  - "Window (b) recovery runs through the real batch_local.recognise_published over run 1's real run directory. Only classify (RESUME once the fake committed that run), owners and reader verification are faked"
  - "The fake does not enforce ownership on its own (the one fixture discovers to the same target table for every order). Ownership refusals are injected per row"
  - "The exit-code check is two-sided. It must equal batch_plan.exit_code of the recorded run_orders statuses, and also the literal D-164 rule (0 only for a published outcome)"

requirements-completed: []

coverage:
  - id: D1
    description: "Two-run recovery tracer through run_baseline.main and production_runtime. Run 1 publishes A, fails B at stage (db_load_failed) and leaves expired C waiting_for_zip, exit 1. Run 2 skips A (no re-fetch, download or step), retries B from the zip on disk to published and leaves C waiting, exit 0. Run 3 publishes C from the drop folder (use_supplied_zip), exit 0. No order reaches any step twice in a run"
    requirement: OPS-02
    verification:
      - kind: integration
        ref: "tests/test_batch_faults.py#RecoveryTracerTest.test_rerun_skips_published_and_retries_failed"
        status: pass
    human_judgment: false
  - id: D2
    description: "Crash windows (a), (b) and (c). The crash run records finish_run interrupted and re-raises, with intake rows committed and zip, sidecar and run directory kept. The recovery takes use_zip_on_disk in (a), recognise_published in (b) with verify_reader and no download, discovery, stage, publish or cleanup, and skip_already_published in (c)"
    requirement: OPS-02
    verification:
      - kind: integration
        ref: "tests/test_batch_faults.py#CrashWindowTest"
        status: pass
    human_judgment: false
  - id: D3
    description: "52 per-order injection points. Each row gets exactly one failure line and the right run_orders status and reason (with target_table, owner and staging_table where known). The second order still publishes, and the exit code is batch_plan.exit_code of the recorded statuses. The faulted order's zip, sidecar and run directory stay, a refusal before the download never reaches the transport, and stdout, stderr and batch.json carry no canary"
    requirement: BATCH-02
    verification:
      - kind: integration
        ref: "tests/test_batch_faults.py#FaultMatrixTest.test_every_injection_point"
        status: pass
    human_judgment: false
  - id: D4
    description: "Exit code per D-164 for every matrix row (failed and skipped_disk_space exit 1, cleanup failure after publish exits 0, a lost run_orders row is forced to 1), and 8 run-level faults exit 1 with one failure line before any order, recording run_failed once begin_run has run"
    requirement: BATCH-07
    verification:
      - kind: integration
        ref: "tests/test_batch_faults.py#FaultMatrixTest"
        status: pass
      - kind: integration
        ref: "tests/test_batch_faults.py#RunLevelFaultTest.test_every_run_level_fault"
        status: pass
    human_judgment: false

metrics:
  started: 2026-11-23T00:52:00Z
  completed: 2026-11-23T01:50:00Z
  duration: 58min
---

# Phase 9 Plan 10: Crash Windows and the Fault Matrix Summary

**The real batch was run through `run_baseline.main` and `production_runtime`, with faults injected at 52 per-order points and 8 run-level points.**

- Every fault ended as exactly one closed outcome. The next order still published.
- The exit code followed D-164, and the failing order's files were kept.
- No output carried a Graph ID, URL, host, temp path or credential.

**A stateful in-memory database keeps its ledger across runs. With it, the tests show:**

- a re-run skips what is published, retries what failed from the zip on disk, and keeps waiting for a missing zip;
- each of the three crash windows between the promotion and the ledger recovers on the next run, and a committed promotion is never reloaded.

**batch.py needed no fix.**

## Status

Complete. All three tasks are committed, and the plan has no checkpoint. Everything ran offline in temp directories.

- The real code that ran: the file lock, re-verification, downloader, drop folder, discovery, `recognise_published` and cleanup.
- The fakes: the Inbox (a fake graph), the download transport (a fake session) and the database (`StatefulFakeDatabase`).
- No CLI was run against the real mailbox, config or database. No real `runs/`, `artifacts/` or `reports/` content was touched.

## Performance

- Duration: about 58 min
- Tasks: 3 of 3
- Files: 1 created (`tests/test_batch_faults.py`, 1487 lines)
- Full suite: **1823 tests OK, 0 skipped**. The baseline was 1816.
  - The new module adds 7 test methods, which run 60 subTests: 52 matrix rows and 8 run-level faults.
  - The module runs in about 20 s.

## Accomplishments

### `StatefulFakeDatabase`

- Its ledger keeps the artifacts (hash to order), outcomes, run_orders and batch_runs rows across runs.
- Each call is one committed transaction. A fault raised before the change leaves nothing behind.
- Identical bytes under another order are refused with `batch_artifact_order_conflict`, as the real `AuditLedger` refuses them.
- `published()` answers from earlier runs' `published` and `recognised` outcomes.
- `publish` commits the promotion first: that run becomes RESUME to `classify`, and its tables become the order's. Only after that can a summary or reader fault fire.
- Faults are one-shot and keyed by `(facade call, order ID)`.

### RecoveryTracerTest (OPS-02, D-159, D-162, D-164)

| Run | AAA111 (A) | BBB222 (B) | CCC333 (C, expired) | Exit | Graph calls | Requests |
|-----|-----------|-----------|--------------------|------|-------------|----------|
| 1 | download → published | download → failed `db_load_failed` | wait_for_zip → waiting_for_zip `awaiting_operator_zip` | 1 | 3 | 2 |
| 2 | skip_already_published → skipped_published | use_zip_on_disk → published | waiting_for_zip | 0 | 1 | 0 |
| 3 | skipped_published | skip_already_published → skipped_published | use_supplied_zip (drop folder) → published | 0 | 1 | 0 |

- In run 2 B was classified against its run-1 directory. That directory never committed, so B was not recognised and was loaded once from the unchanged zip on disk.
- In every run, no order reaches `record_intake`, `preflight_ownership`, `stage`, `publish` or `record_published` twice.

### CrashWindowTest (OPS-02, D-160, RESEARCH Pattern 11, PROHIB-33)

Each window is two runs over the same root, inbox and ledger. In every crash run:
- a KeyboardInterrupt is raised inside one facade call;
- `finish_run` records `interrupted` and the interrupt is re-raised;
- no run_orders row and no report are written;
- the intake artifacts row is committed;
- the zip, sidecar and run directory stay.

| Window | Interrupted in | Left behind | Recovery run |
|--------|----------------|-------------|--------------|
| (a) | `stage` | intake only, no promotion | use_zip_on_disk → published. No download; classify was consulted for the run-1 directory; run 1's directory is still whole |
| (b) | `record_published` | committed promotion, no outcome, run directory not cleaned | recognise_published → recognised `published_by_earlier_run`, at run 1's run_ts and targets. classify, owners and verify_reader were called and the delivery and outcome were recorded. No download, discovery, stage, publish or cleanup ran, and `runs/` was unchanged by mtime |
| (c) | `record_order_result` | published outcome, cleaned run directory | skip_already_published → skipped_published. No classify, reader or step call |

### FaultMatrixTest (BATCH-02, BATCH-07, D-164)

Every row runs two orders. The faulted order AAA111 runs first, because its link expires earlier. Each row asserts:
- exactly one stderr line, which is the faulted order's;
- the run_orders status and reason, and target_table, owner and staging_table where known;
- the order names its `artifact_sha256` only once its intake committed;
- `stdout` `batch_order_recorded` and the batch.json entry agree with run_orders;
- the exit code equals `batch_plan.exit_code` of the recorded statuses, and also the literal D-164 rule;
- the `finish_run` result;
- which download sessions were opened;
- the zip, sidecar and run directory state, and whether the promotion committed;
- the healthy order TRC001 is published and cleaned to the keep list;
- no canary appears on stdout, on stderr or in batch.json. The canaries are the Graph ID prefix, `https://`, the S3 host, the root path, the drop path, the temp dir and both passwords.

All 52 rows passed, each with the expected status and reason:

| # | Row | Injection | Observed status / reason | Zip | Run dir |
|---|-----|-----------|--------------------------|-----|---------|
| 1 | refetch_graph_auth_failed | graph factory call 2 raises GraphAuthenticationFailed | failed / graph_auth_failed | none | none |
| 2 | refetch_mailbox_access_failed | MailboxAccessFailed | failed / mailbox_access_failed | none | none |
| 3 | refetch_graph_scan_failed | re-fetched MIME raises GraphScanFailed | failed / graph_scan_failed | none | none |
| 4 | refetch_empty_mime | re-fetched MIME is `b""` | failed / graph_scan_failed | none | none |
| 5 | refetch_origin_unauthenticated | re-fetched MIME has dkim=fail | failed / origin_unauthenticated | none | none |
| 6 | refetch_zero_links | MIME with no link | failed / candidate_ambiguous | none | none |
| 7 | refetch_two_links | MIME with two links | failed / candidate_ambiguous | none | none |
| 8 | refetch_link_names_another_order | link names ZZZ999 | failed / order_id_mismatch | none | none |
| 9 | refetch_link_off_allowlist | link on evil.example.com | failed / download_url_rejected | none | none |
| 10 | refetch_unexpected_error | factory call 2 raises a canary-laden RuntimeError | failed / internal_failure | none | none |
| 11 | download_space_insufficient | first `batch_local.download_space_ok` returns False | skipped_disk_space / batch_insufficient_space_for_download | none | none |
| 12 | older_pair_archive_fails | older pair on disk; `batch_download.archive_existing_pair` raises ArtifactWriteFailed | failed / artifact_write_failed | older pair kept byte for byte | none |
| 13 | download_404 | response 404 | failed / download_expired_or_missing | none | none |
| 14 | download_timeout | `requests.Timeout` | failed / download_timeout | none | none |
| 15 | download_too_large | Content-Length max_bytes+1 | failed / download_too_large | none | none |
| 16 | download_short_write | Content-Length 10 more than the body | failed / download_http_failed | none | none |
| 17 | download_link_refused | `os.link` to `Order_AAA111.zip` raises PermissionError | failed / artifact_write_failed | none | none |
| 18 | download_transport_unexpected_error | `session.get` raises a RuntimeError | failed / internal_failure | none | none |
| 19 | sidecar_write_fails | `os.link` to the sidecar raises PermissionError | failed / artifact_write_failed | zip kept, no sidecar | none |
| 20 | intake_insert_fails | `record_intake` raises RecordFailed | failed / db_audit_record_failed | kept | none |
| 21 | intake_unexpected_error | `record_intake` raises a RuntimeError | failed / internal_failure | kept | none |
| 22 | zip_owned_by_another_order | artifacts row for the zip's hash owned by OTH001 | failed / batch_artifact_order_conflict | kept | none |
| 23 | unpack_space_insufficient | first `batch_local.unpack_space_ok` returns False | skipped_disk_space / batch_insufficient_space_for_unpack | kept | none |
| 24 | unpack_check_unexpected_error | first `unpack_space_ok` raises a RuntimeError | failed / internal_failure | kept | none |
| 25 | discovery_traversal | real zip with `../evil.txt` | failed / archive_traversal_rejected | kept | discovery decides |
| 26 | discovery_ceiling | real zip with 4097 members | failed / archive_ceiling_exceeded | kept | discovery decides |
| 27 | discovery_unreadable | bytes that are not a zip | failed / archive_unreadable | kept | discovery decides |
| 28 | discovery_delivery_empty | real zip holding only readme.txt | failed / delivery_empty | kept | discovery decides |
| 29 | discovery_table_name_collision | `discover_order.run_discovery` raises TableNameCollision | failed / table_name_collision | kept | discovery decides |
| 30 | discovery_manifest_write | run_discovery raises ManifestWriteFailed | failed / manifest_write_failed | kept | discovery decides |
| 31 | discovery_unexpected_error | run_discovery raises a RuntimeError | failed / internal_failure | kept | discovery decides |
| 32 | ownership_owned_by_other_order | preflight OwnershipRefused(OWNED_BY_OTHER_ORDER) | failed / pub_target_owned_by_other_order, target and OTH001 | kept | whole |
| 33 | ownership_unowned_live | OwnershipRefused(UNOWNED_LIVE) | failed / pub_target_unowned, target | kept | whole |
| 34 | ownership_not_a_table | OwnershipRefused(LIVE_NOT_A_TABLE) | failed / pub_target_not_a_table, target | kept | whole |
| 35 | ownership_unexpected_error | preflight raises a RuntimeError | failed / internal_failure | kept | whole |
| 36 | stage_load_failed | LoadFailed with staging_table | failed / db_load_failed, staging_table | kept | whole |
| 37 | stage_row_count_mismatch | RowCountMismatch with staging_table | failed / db_row_count_mismatch, staging_table | kept | whole |
| 38 | stage_unexpected_error | stage raises a RuntimeError | failed / internal_failure | kept | whole |
| 39 | publish_promotion_failed | PromotionFailed before the commit | failed / pub_promotion_failed | kept | whole |
| 40 | publish_ambiguous | PublicationAmbiguous | failed / pub_generation_ambiguous | kept | whole |
| 41 | publish_superseded | PublicationSuperseded | failed / pub_generation_superseded | kept | whole |
| 42 | publish_guard_owned_by_other_order | TargetOwnedByOtherOrder at the promote guard | failed / pub_target_owned_by_other_order, target and OTH001 | kept | whole |
| 43 | publish_unexpected_error | publish raises a RuntimeError | failed / internal_failure | kept | whole |
| 44 | publish_summary_failed | PublicationSummaryFailed after the commit | failed / pub_summary_failed (committed) | kept | whole |
| 45 | reader_role_unavailable | ReaderRoleUnavailable after the commit | failed / reader_role_unavailable (committed) | kept | whole |
| 46 | reader_verification_failed | ReaderVerificationFailed after the commit | failed / reader_verification_failed (committed) | kept | whole |
| 47 | reader_write_not_denied | ReaderWriteNotDenied after the commit | failed / reader_write_not_denied (committed) | kept | whole |
| 48 | outcome_insert_fails | `record_published` raises RecordFailed | failed / db_audit_record_failed (committed) | kept | whole |
| 49 | outcome_unexpected_error | `record_published` raises a RuntimeError | failed / internal_failure (committed) | kept | whole |
| 50 | cleanup_refused | `batch_local.clean_run_directory` raises CleanupRefused | published / batch_cleanup_failed, exit 0 | kept | whole |
| 51 | cleanup_unexpected_error | clean_run_directory raises a RuntimeError | published / batch_cleanup_failed, exit 0 | kept | whole |
| 52 | run_orders_insert_fails | `record_order_result` raises RecordFailed | no row. Failure line db_audit_record_failed; batch.json published; exit 1 forced, where `exit_code` of the recorded rows is 0 | kept | keep list |

Rows 1 to 12 also prove that no download session was opened for the faulted order.

### RunLevelFaultTest (BATCH-07)

Every fault exits 1 with one failure line (no order_id) before any order. Across all of them:
- no run_orders row, step, re-fetch, download, `artifacts/` or report is written;
- the lock is free afterwards, except where the test itself holds it.

| Fault | Reason | begin_run | finish |
|-------|--------|-----------|--------|
| file lock held (in-process holder) | batch_lock_held | no | none |
| database lock held | batch_lock_held | no | none |
| `runs/` not writable (0o500) | batch_lock_unavailable | no | none |
| config not TOML | config_invalid | no | none |
| reader password missing | config_invalid | no | none |
| begin_run write fails | db_audit_record_failed | not recorded | none |
| scan raises GraphScanFailed | graph_scan_failed | yes | run_failed |
| `--accept-review ZZZ999:0123456789abcdef` | batch_review_ack_unmatched | yes | run_failed |

## Task Commits

1. **Task 1 (tracer): two-run recovery.** `4f609f9` (test).
   - The first run failed on one guessed literal only: the waiting reason is `awaiting_operator_zip`. With that corrected, it passed.
   - Tracer gate: `tests.test_batch_faults` was re-run end to end and printed `test_rerun_skips_published_and_retries_failed ... ok`.
   - No batch.py defect was exposed.
2. **Task 2: the three crash windows.** `605bbc7` (test). The verify command printed 4 tests OK, including the three CrashWindowTest lines.
3. **Task 3: the matrix and the run-level faults.** `e44b8f6` (test). The verify command printed 7 tests OK.
4. **Mutant gap fix.** `ee856e3` (test). This adds the transport assertion described under Deviations.

## TDD Note

This plan only adds tests over behaviour that 09-01 to 09-09 already built. A RED phase against missing code was therefore not possible. The evidence that the tests can fail is the mutation pass below. Every mutant that matters for a row breaks at least one assertion.

## Measured Mutants

Each mutant was applied to the file, `tests.test_batch_faults` was run, and the file was restored byte for byte. The harness asserted the restore, and `git status` was clean afterwards. The harness is in the session scratchpad and is not committed.

| ID | File | Mutant | Result |
|----|------|--------|--------|
| M01 | batch.py | StepFailure status ignored (always failed) | killed (2) |
| M02 | batch.py | Coded failure loses its target_table | killed (4 errors) |
| M03 | batch.py | Coded failure loses its owner_order_id | killed (2) |
| M04 | batch.py | Coded failure loses its staging_table | killed (2) |
| M05 | batch.py | Outcome names the archive before its intake commits | killed (3) |
| M06 | batch.py | An uncoded error escapes the order and stops the run | killed (9 errors) |
| M07 | batch.py | KeyboardInterrupt in a step becomes an order failure | killed (2) |
| M08 | batch.py | A cleanup failure marks the order failed | killed (2) |
| M09 | batch.py | A failed order's run folder is cleaned | killed (19) |
| M10 | batch.py | A lost run_orders row does not force exit 1 | killed (1) |
| M11 | batch.py | A lost run_orders row renders no failure line | killed (1 error) |
| M12 | batch.py | The loop stops at the first failed order | killed (1 failure, 47 errors) |
| M13 | batch.py | Exit code ignores skipped_disk_space | killed (2) |
| M14 | batch.py | An interrupt is recorded as run_failed | killed (3) |
| M15 | batch.py | No finish recorded when the run does not complete | killed (5) |
| M16 | batch.py | published() never consulted (skip rule off) | killed (2) |
| M17 | batch.py | Recognition never consulted | killed (3) |
| M18 | batch.py | Drop-folder zips never marked supplied_this_run | killed (1) |
| M19 | batch.py | Unpack-space shortfall recorded as failed | killed (1) |
| M20 | batch.py | A recognised order skips reader verification | killed (1) |
| M21 | batch.py | begin_run inside the finish guard | killed (1) |
| M22 | batch.py | Scan before begin_run | killed (6 failures, 10 errors) |
| M23 | batch.py | An unusable lock directory reported as lock held | killed (1) |
| M24 | batch.py | Reader password not required | killed (1) |
| M25 | batch.py | A cleanup failure escapes the order | killed (2 errors) |
| M26 | batch.py | A failed outcome insert is ignored (order published) | killed (2 errors) |
| M27 | batch_download.py | Re-fetch graph failures all become graph_scan_failed | killed (2) |
| M28 | batch_download.py | An empty re-fetched MIME is accepted | killed (1) |
| M29 | batch_download.py | The re-fetched origin is not re-verified | killed (1 error) |
| M30 | batch_download.py | Two archive links accepted | killed (1 error) |
| M31 | batch_download.py | A link naming another order accepted | killed (1 error) |
| M32 | batch_download.py | Re-fetch allowlist check removed | survived the first run, so it was a test gap. Fixed in `ee856e3`. Re-run: killed (1) |
| M33 | batch_download.py | Download-space check skipped | killed (1 error) |
| M34 | batch_download.py | A sidecar write failure is ignored | killed (1 error) |
| M35 | batch_download.py | An archive failure is ignored | survived the first run, so it was a test gap. Fixed in `ee856e3`. Re-run: killed (1) |

Total: 35 mutants, all killed. M32 and M35 were killed only after their test gap was fixed. None are equivalent.

## Differential Oracle

The plan carries no differential-oracle requirement. It adds no parsing or visibility judgement, and the pure decisions stay in `batch_plan`, which 09-02's oracle covers.

So that the matrix does not share the code's blind spot on the exit code, each row checks it against two independent sources:
- `batch_plan.exit_code` of the statuses read back from the ledger;
- the literal D-164 rule written into the row: 0 only for a published outcome, 1 for failed or skipped_disk_space, and 1 forced for a lost run_orders row.

The row's expected reason is a literal string written from the plan, never derived from the code.

## Deviations from Plan

### Auto-fixed Issues

**1. [Rule 1 - Test gap found by mutants] A refusal before the download was not proven to stay off the transport**
- **Found during:** the mutation pass after Task 3
- **Issue:** M32 (re-fetch allowlist removed) and M35 (archive failure ignored) survived. In both cases a deeper layer refuses again with the same closed reason: `download_artifact`'s own URL check, or `os.link` refusing an existing final path. The matrix only checked the reason.
- **Fix:** Every row now asserts which orders opened a download session. Rows 1 to 12 must open none for the faulted order.
- **Files modified:** tests/test_batch_faults.py
- **Commit:** `ee856e3`

### Interpretations recorded

- **No batch.py change.** No row, window or run-level fault exposed a defect, so batch.py is unchanged. The constraint "change batch.py only to fix a real defect a test exposes" was therefore never triggered.
- **Reason literals the plan left as "their codes".**
  - An empty re-fetched MIME is `graph_scan_failed`.
  - Zero links and two links are both `candidate_ambiguous`.
  - A short write is `download_http_failed`.
  - Both `os.link` refusals are `artifact_write_failed`.
  - The waiting order's reason is `awaiting_operator_zip`.
  - A batch.json entry with no reason renders `not_applicable`.
- **Real archives where one could be built.** Traversal, ceiling, unreadable and delivery_empty use real crafted payloads through real discovery. Collision and manifest write are injected at `discover_order.run_discovery`.
- **Run directories after a discovery failure.** Discovery's own cleanup decides whether one remains, so those rows assert only that the batch did not clean it. Every other row pins none, whole or keep list.
- **"Unexpected RuntimeError in any step"** became nine rows: re-fetch, transport, intake, unpack check, discovery, ownership preflight, stage, publish and the outcome row, plus cleanup (row 51, published / batch_cleanup_failed). Each error's text carries every canary, and none of it reached any output.
- **Run-level additions.** The table adds the file lock (in-process holder) and a begin_run write failure to the plan's list.

## Known Stubs

None.

## Threat Flags

None. The plan adds tests only, so no production surface changed. T-09-47 to T-09-50 are mitigated as specified:
- the crash windows (PROHIB-33);
- the 52-row isolation matrix;
- the exit code checked on every row (PROHIB-42);
- the canary scan on every output.

## Safety

- No real `run_baseline.py`, `read_mailbox.py`, `stage_order.py`, `publish_order.py`, `ingest_zip.py` or `show_audit.py` invocation was made.
- No new test opens a database connection. `StatefulFakeDatabase` replaces the whole facade.
- The full suite's existing live tiers ran as in the 1816 baseline, inside rolled-back transactions.
- Every crash window and fault ran in a fresh temp root.

## Next Phase Readiness

- Plan 09-11 is the live proof at the operator's checkpoints: the `--dry-run` review, then one real run. The O365 credential it uses is read-only but tenant-wide.
- BATCH-02, BATCH-07 and OPS-02 are not ticked in REQUIREMENTS.md. They are marked at phase completion.

## Self-Check: PASSED

- FOUND: tests/test_batch_faults.py
- FOUND commits: 4f609f9, 605bbc7, e44b8f6, ee856e3 (ancestors of HEAD on main)
- Measured: 4 commits from plan_head_before f933535 to plan_head_after ee856e3
- Verify runs:
  - Task 1: 1 OK.
  - Task 2: 4 OK.
  - Task 3: 7 OK.
  - Full suite: 1823 OK, 0 skipped.
- Acceptance greps:
  - `class RecoveryTracerTest` 1;
  - `class FaultMatrixTest` 1;
  - FAULT_MATRIX has 52 rows (at least 40 required);
  - driver words in batch.py 0;
  - batch.py diff against plan head: none.
