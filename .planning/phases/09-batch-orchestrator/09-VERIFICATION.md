---
phase: 09-batch-orchestrator
verified: 2026-11-27T07:10:00Z
status: passed
score: 12/12 must-haves verified
covered_files:
  - .planning/phases/09-batch-orchestrator/09-01-PLAN.md
  - .planning/phases/09-batch-orchestrator/09-01-SUMMARY.md
  - .planning/phases/09-batch-orchestrator/09-02-PLAN.md
  - .planning/phases/09-batch-orchestrator/09-02-SUMMARY.md
  - .planning/phases/09-batch-orchestrator/09-03-PLAN.md
  - .planning/phases/09-batch-orchestrator/09-03-SUMMARY.md
  - .planning/phases/09-batch-orchestrator/09-04-PLAN.md
  - .planning/phases/09-batch-orchestrator/09-04-SUMMARY.md
  - .planning/phases/09-batch-orchestrator/09-05-PLAN.md
  - .planning/phases/09-batch-orchestrator/09-05-SUMMARY.md
  - .planning/phases/09-batch-orchestrator/09-06-PLAN.md
  - .planning/phases/09-batch-orchestrator/09-06-SUMMARY.md
  - .planning/phases/09-batch-orchestrator/09-07-PLAN.md
  - .planning/phases/09-batch-orchestrator/09-07-SUMMARY.md
  - .planning/phases/09-batch-orchestrator/09-08-PLAN.md
  - .planning/phases/09-batch-orchestrator/09-08-SUMMARY.md
  - .planning/phases/09-batch-orchestrator/09-09-PLAN.md
  - .planning/phases/09-batch-orchestrator/09-09-SUMMARY.md
  - .planning/phases/09-batch-orchestrator/09-10-PLAN.md
  - .planning/phases/09-batch-orchestrator/09-10-SUMMARY.md
  - .planning/phases/09-batch-orchestrator/09-11-PLAN.md
  - .planning/phases/09-batch-orchestrator/09-11-SUMMARY.md
  - db/provision_vicmap_audit_v2.sql
  - ingest_zip.py
  - prune_staging.py
  - publish_order.py
  - run_baseline.py
  - show_audit.py
  - stage_order.py
  - tests/test_audit.py
  - tests/test_batch.py
  - tests/test_batch_download.py
  - tests/test_batch_faults.py
  - tests/test_batch_inputs.py
  - tests/test_batch_live.py
  - tests/test_batch_local.py
  - tests/test_batch_report.py
  - tests/test_inventory_config.py
  - tests/test_publish.py
  - tests/test_publish_order.py
  - tests/test_runlock.py
  - tests/test_show_audit.py
  - tests/test_staging_prune.py
  - vicmap.toml
  - vicmap_acquire/audit.py
  - vicmap_acquire/batch.py
  - vicmap_acquire/batch_download.py
  - vicmap_acquire/batch_local.py
  - vicmap_acquire/batch_plan.py
  - vicmap_acquire/config.py
  - vicmap_acquire/evidence.py
  - vicmap_acquire/operator_zip.py
  - vicmap_acquire/publish.py
  - vicmap_acquire/report.py
  - vicmap_acquire/runlock.py
  - vicmap_acquire/staging_prune.py
covered_digest: "v4:sha256:f3f06ebf58730fd79add79f74c6d02ec7b434730f968204ef564e317663cfa9b"
behavior_unverified: 0
overrides_applied: 0
coincidental_reliance_items:
  - truth: "SC4: insufficient free disk space skips an order with a recorded reason"
    reason: undeclared-precondition
    harden: "The shipped vicmap.toml enables only the free_space_multiple check, which measures the filesystem that holds runs/. Under WSL that is the virtual disk (about 1 TB), not the Windows drive behind it (09-11-SUMMARY run 1: C: reached 98% while the D-166 checks passed). The guard is only effective on this host if the operator's untracked config also sets free_space_check_paths and min_free_bytes (the WR-02 keys, commented out in vicmap.toml). Declare that precondition in the operator runbook or ship it enabled."
human_verification:
  - test: "Run the batch once on the work server with the review-fix code (HEAD b94c375 or later), at least a --dry-run and a real run that publishes or skips real orders, and confirm exit code, report and show_audit output."
    expected: "Exit 0 on a clean run. The batch.json report is written. If the lock session is dropped mid-run (for example a VPN drop), the run stops with batch_lock_lost, exits 1, and still writes batch.json with the unprocessed orders marked not_processed (CR-01, WR-01). A published order whose outcome row could not be written is reported as published with db_audit_record_failed and the run exits 1 (WR-04). A recognised order has its unpacked run folder cleaned."
    why_human: "The review fixes CR-01 (lock re-checks before stage and publish, relaxed keepalives, pg_locks check), WR-01 (report on a stopped run) and WR-04 (outcome and exit-code change) landed after the D-174 live proof. Unit tests, fault-matrix tests and live-local tests cover them and pass in this run, but no operator run on the real server has exercised them. The keepalive and tcp_user_timeout values are tuned for a VPN link that only the operator can reproduce."
  - test: "Confirm the operator's untracked local config sets [batch] free_space_check_paths and min_free_bytes for the host drive behind WSL (for example /mnt/c), then do a --dry-run and read the report."
    expected: "A real run on a nearly full host drive skips orders with status skipped_disk_space and exits 1, rather than filling the drive. The report still shows database_free_space as not_checked."
    why_human: "The shipped config does not enable the WR-02 paths. Run 1 filled the host C: drive while the D-166 checks passed, because they measured the WSL virtual disk. Only the operator knows the right mount and threshold."
  - test: "Accept or reject the known gap D-169: the database server's own free disk space is not checked (reported as not_checked)."
    expected: "The operator records acceptance, or asks for a database-side check. The roadmap has no later phase that covers it, so it is not listed as deferred."
    why_human: "A locked scope decision (D-169) that Phase 9's own live run showed has a cost. The decision on whether to accept it belongs to the operator."
  - test: "Live collision proof (optional): arrange or wait for two orders that target one table, then run the batch and read the batch.json collisions list and the resolve_target_table_collision action."
    expected: "The second order fails with pub_target_owned_by_other_order before any DDL, the report names both orders, the run exits 1, and the first order's table is untouched."
    why_human: "No D-174 run hit a real collision (both completed reports list collisions: []). BATCH-04 is proven by live-database tests (LiveOwnershipGuardTest, LiveClaimRaceTest, preflight tests) and the Phase 7 guard, but not by a live batch run."
  - test: "Run prune_staging.py (list only, the default) against the real config once, then decide whether to use --yes."
    expected: "It lists stale staging tables with no drops. With --yes it drops only unmarked, old, generated-name tables."
    why_human: "The tool was added in review fix WR-03, issues DROP TABLE, and has only been exercised against the local dev database inside rolled-back tests. The verifier must not run it against a real config."
  - test: "Resolve the flagged prohibitions PROHIB-32 to PROHIB-42 (judgment-tier, status still unresolved in the plans). The verifier's non-authoritative dispositions are in the Prohibitions table below."
    expected: "The operator accepts each disposition or rejects one with a reason. The two that need a decision are PROHIB-38 (no path, URL or credential in any output: verified by tests and spot reads, but not an exhaustive audit of every render path) and PROHIB-37 (recognition requires the D-81 proof: traced through classify and verify_reader, not re-proven live in this run)."
    why_human: "These are judgment-tier must-NOT items with no wired enforcement descriptor. An LLM verdict on a prohibition is non-authoritative and must never be absorbed into a silent pass. Phases 7 and 8 resolved theirs the same way."
---

# Phase 9: Batch Orchestrator Verification Report

**Phase Goal:** Operator can run one command that processes every eligible order end to end, safely, with per-order failure isolation, cross-order collision protection, disk safety, cleanup, and durable, idempotent audit records.
**Verified:** 2026-11-27T07:10:00Z
**Status:** human_needed. Every roadmap success criterion and plan must-have is supported by code that I read, a test that passed in my own full-suite run, and the operator's recorded live evidence. There are no gaps. The open items are the live confirmation of the review fixes, one config precondition for disk safety, one accepted known gap (D-169), and the plan-required human resolution of the flagged prohibitions.
**Re-verification:** No. This is the initial verification.

## Goal Achievement

### Observable Truths

**Roadmap success criteria (the contract):**

| # | Truth | Status | Evidence |
|---|-------|--------|----------|
| 1 | One command processes every eligible order through acquire, discover, stage, publish. Each order publishes in its own transaction, so one failure is recorded and the rest proceed. The batch exits non-zero if any order failed. | ✓ VERIFIED | **Code:** `run_baseline.py:214-246` runs `batch.run_batch` over `batch.production_runtime` for the no-flag path and never falls back to the inventory. `batch.process_order` (batch.py:515-667) runs `acquire`, `ensure_unpack_space`, `discover`, `preflight_ownership`, `stage`, `publish`, then `record_published` and `cleanup`. Any non-run-level exception becomes that order's `failed` outcome through `_failed_outcome` and the loop continues (batch.py:1117-1158). Only `RunFailure` (a run-level stop) escapes. `ProductionDatabase.publish` calls `publish_order.publish_run_directory`, which commits promotion, ownership claim and marker in one transaction. `batch_plan.exit_code` returns 1 when any order failed, was skipped for disk space, or left a drop file; `_run_recorded` also forces 1 on a missed outcome row. **Tests (passed in this run):** full suite 1880 tests, OK, no skips. Fault matrix in tests/test_batch_faults.py. **Live (09-11-SUMMARY):** local run 1 exited 1 with 23 published and 5 failed, so the failures were isolated (root cause, a latent reader-proof bug, fixed in a9b58b8). Work-server run 2b exited 0 with 22 published and 6 skipped; the five non-spatial orders then published. |
| 2 | Only one batch run executes at a time. A concurrent second run exits non-zero without touching data, and the lock releases automatically if a run crashes. | ✓ VERIFIED | **Code:** two locks. `runlock.acquire_run_lock` takes a non-blocking `flock` on `runs/.batch.lock` (O_NOFOLLOW, O_CLOEXEC, no stale-lock cleanup). `audit.acquire_batch_lock` takes a session `pg_try_advisory_lock` on its own connection. `_RunLocks.hold` takes the file lock first and raises `RunFailure(batch_lock_held)` on either refusal. `stage_order.py:161`, `publish_order.py:213` and `ingest_zip.py:188` take the same file lock. **Behavioral evidence (passed in this run, not skipped):** `tests/test_runlock.py` (two processes, SIGKILL release) and `LiveBatchLockTest.test_a_sigkilled_holder_releases_the_lock` against the local database. **Live (09-11-SUMMARY):** concurrent `--dry-run` during run 3 was refused with `batch_lock_held`, exit 1. |
| 3 | A layer whose target table is already claimed by a different order hard-stops that order before publication, naming both orders. | ✓ VERIFIED | **Code:** `audit.preflight_ownership` (read-only, SELECT only) runs before `stage` and applies the same `decide_ownership` as `claim_targets`, raising `OwnershipRefused` with the target and `owner_order_id`. `claim_targets` stays the authority inside the promotion transaction (publish.py:1072-1121). `batch._collisions` builds one entry per refusal naming the owner, and `report.py` adds a `resolve_target_table_collision` operator action. **Tests (passed in this run):** `LiveOwnershipGuardTest`, `LiveClaimRaceTest`, `test_the_preflight_never_reaches_a_claim_or_insert`, `test_target_owned_by_another_order_is_hard_stopped_before_any_ddl`, `test_an_ownership_refusal_is_one_collision_and_one_action`. **Live:** no D-174 run hit a collision (both completed reports show `collisions: []`), so this is proven by live-database tests and not by a live batch run. See human item 4. |
| 4 | Before an order starts, insufficient free space (against a configured multiple of its archive size) skips the order with a recorded reason. After a successful publish the extracted run directory is removed while the checksummed zip and provenance are retained. | ✓ VERIFIED (coincidental-reliance) | **Code:** `batch_local.download_space_ok` (free space at least `[download] max_bytes` before a download) and `unpack_space_ok` (free space at least `free_space_multiple` times the real zip size before unpack, called by `ensure_unpack_space` at batch.py:548, before `discover`). Failure raises `StepFailure(batch_insufficient_space_for_unpack, status=skipped_disk_space)`, recorded in `run_orders`. Both checks also honour the WR-02 extra paths. `batch_local.clean_run_directory` removes everything in the run folder except `KEEP_NAMES` (manifest, digest sidecar, summary) and `db_load_*.stderr`, refuses symlinked order or run directories, and never touches `artifacts/`. **Tests:** `tests/test_batch_local.py`, `test_a_cleanup_failure_after_publish_keeps_the_order_published`. **Live (09-11-SUMMARY):** on the work server the run folders of the 28 published orders were gone after the run and only 7 older leftovers remained. **Advisory:** the shipped config does not enable `free_space_check_paths`, and run 1 showed the default check measures WSL's virtual disk, not the host drive. See `coincidental_reliance_items` and human item 2. |
| 5 | The operator can inspect durable Postgres audit records for messages, orders, artifacts, layers and load outcomes. Re-running skips any order whose (order ID, artifact SHA-256) is already published and retries failed or awaiting-zip orders. | ✓ VERIFIED | **Code:** the v2 DDL has `orders`, `messages`, `artifacts`, `order_layers`, `outcomes`, `batch_runs` and `run_orders`, with SELECT and INSERT grants only to the loader (no UPDATE, DELETE or TRUNCATE; the check query is at the end of the file). `AuditLedger.record_intake`, `record_published`, `record_recognised`, `record_order_result` and the ledger's `begin_run` and `finish_run` write append-only rows. `show_audit.py` is a read-only, repeatable-read view of order, layer and outcome data. `batch_plan.decide_action` skips when the zip on disk matches the selected delivery and `published` (outcomes row) is true. A failed order has no published outcome, so it is planned again. A `wait_for_zip` order is re-evaluated every run. **Tests (passed in this run):** `test_batch_plan.py` and the differential oracle (09-02), `LiveBatchLedgerTest`, `test_show_audit.py`, the two-run recovery and crash-window tests (09-10). **Live:** work-server run 3 skipped all 28 published orders (exit 0). Local dev rebuild: a rerun published 4 orders with newer deliveries and skipped 24 (exit 0). The server audit rows were read back (28 outcomes, 78 `order_layers`, 3 `batch_runs`). |

**Plan must-haves (merged, beyond the roadmap contract):**

| # | Truth | Status | Evidence |
|---|-------|--------|----------|
| 6 | `--dry-run` previews each order's planned action, downloads and loads nothing, and writes no database row. `--order` filters without bypassing eligibility. | ✓ VERIFIED | `_run_dry` and `_finish_dry_run`; preflight runs only the identity read for a dry run (batch.py:1845). `select_orders` only removes rows and raises `batch_order_not_in_inbox` for an unknown ID. **Live:** the dry run left `batch_runs` at 0 rows; the concurrent dry run on the server was a read-only run. |
| 7 | The drop folder runs inside the batch (IN-03, IN-06). A leftover drop file is a run failure. `drop_dir` loads only through `load_operator_zip_config`. | ✓ VERIFIED | `production_runtime.load_drop_dir` and `drop_folder` (batch.py:2181-2220) call `load_operator_zip_config` and `operator_zip.process_drop_folder` with the run's own scan. `drop.run_failed` feeds `exit_code`. **Live:** local run 1 accepted 9 supplied zips with no file left behind. This also closes the two Phase 8 follow-ups (see Prior-Phase Regression). |
| 8 | The report (`batch.json`) lists each order's layers, target tables, load status and last-published delivery (RPT-01b) and lists collisions as operator actions (RPT-02b). | ✓ VERIFIED | `report.py` fills `target_tables`, `load_status` and `last_published_delivery` from audit reads (`_read_report_data`) and renders `collisions` plus one `resolve_target_table_collision` action per collision. `tests/test_batch_report.py` passed. `database_free_space` is always `not_checked` (D-169). Both completed live runs produced reports. |
| 9 | Review fix CR-01: the batch lock is re-checked before stage and before publish, and a lost lock stops the run. | ✓ VERIFIED | batch.py:553-561 calls `runtime.check_alive()` after the ownership preflight and again before publish. `_CheckedLockSession` maps any failure to `RunFailure(batch_lock_lost)`. `check_alive` reads this session's own `pg_locks` entry. **Tests (passed):** `test_a_lock_lost_before_stage_stops_the_run_before_any_mutation`, `test_a_lock_lost_after_stage_stops_the_run_before_publish`, and the live tests for a session that released its own lock. No live operator run yet; human item 1. |
| 10 | Review fix WR-01 and WR-04: a stopped run still writes its report, and a published order whose outcome row failed stays published with exit 1 and is cleaned. | ✓ VERIFIED | batch.py:1159-1177 (`_write_stopped_report`), 569-611 (`DB_AUDIT_RECORD_FAILED` keeps `published`, forces exit 1, cleanup still runs), 613-654 (recognised path cleans). **Tests (passed):** `test_a_lock_lost_before_the_first_order_processes_nothing`, the fault-matrix rows `outcome_insert_fails` and `outcome_unexpected_error`, `test_a_recognised_order_whose_cleanup_fails_stays_recognised`. No live operator run yet; human item 1. |
| 11 | Recognition (D-160): an order published by an earlier run, with a matching marker and zip, is recorded as `recognised` without touching the live table. | ✓ VERIFIED | `batch_local.recognise_published` classifies through `publish.classify_publication_state` and the owners read; `verify_recognised` only runs the reader proof. The window-B crash test and the recognition wiring tests passed. |
| 12 | `show_audit.py` and the single-order CLIs: `show_audit.py` is read-only; `stage_order.py`, `publish_order.py` and `ingest_zip.py` refuse while a batch holds the lock. | ✓ VERIFIED | `show_audit.py` opens one `audit.read_transaction`; the three CLIs call `acquire_run_lock` (see Truth 2). `tests/test_show_audit.py` and `tests/test_runlock.py` passed. |

**Score:** 12/12 truths verified (0 present but behavior-unverified). Every behavior-dependent truth (lock release after a crash, lock-lost stop before stage and publish, failure isolation, skip on re-run, cleanup after publish) has a test that exercised it and passed in this run, plus operator live evidence where it exists.

### Deferred Items

None. The database-server disk check (D-169) is a locked scope gap, but no later roadmap phase covers it, so it is not listed as deferred. It appears as human item 3.

### Required Artifacts

| Artifact | Expected | Status | Details |
|----------|----------|--------|---------|
| `verify.artifacts` for plans 01-10 | The `must_haves.artifacts` of each plan | ✓ VERIFIED | 5/5, 2/2, 4/4, 3/3, 3/3, 3/3, 4/4, 2/2, 3/3, 1/1; all passed. Plan 11 declares no artifacts (live proof). |
| `vicmap_acquire/batch.py` | Batch library: `process_order`, `run_batch`, `production_runtime` | ✓ VERIFIED | 2300 lines. Imported lazily by `run_baseline.py`; its steps call the shared stage and publish sequences. |
| `vicmap_acquire/batch_plan.py` | Pure decisions, order, filter, exit code, acknowledgements | ✓ VERIFIED | 527 lines; used by `batch.py`; has an independent differential oracle. |
| `vicmap_acquire/batch_local.py` | Recognition, cleanup, free-space checks, leftovers | ✓ VERIFIED | 479 lines; wired into `production_runtime`. |
| `vicmap_acquire/batch_download.py` | Re-fetch, supersede, link age, download | ✓ VERIFIED | 287 lines; wired through `acquire`. |
| `vicmap_acquire/runlock.py` | Kernel-released file lock | ✓ VERIFIED | 103 lines; used by the batch and three CLIs. |
| `vicmap_acquire/audit.py` | Ownership preflight, ledger writers and readers, advisory lock | ✓ VERIFIED | 1688 lines; used by batch, show_audit and publish. |
| `db/provision_vicmap_audit_v2.sql` | `batch_runs` and `run_orders`, SELECT and INSERT only | ✓ VERIFIED | The operator provisioned it (09-04 checkpoint; the work server shows all tables). |
| `show_audit.py`, `prune_staging.py` | Read-only inspection; opt-in prune | ✓ VERIFIED | Wired to `audit` and `staging_prune`; tests passed. |

### Key Link Verification

`verify.key-links` across the 11 plans: all verified except one link in plan 09-11, from `run_baseline.py` to the real `vicmap.*` database. That link names a live action (the operator's run publishing real tables) and has no code-level pattern, so the tool cannot find it. The work-server live run in 09-11-SUMMARY is its evidence (78 tables in `vicmap`, 28 outcomes). Not a gap.

| From | To | Via | Status |
|------|----|-----|--------|
| `run_baseline.main` | `batch.run_batch` / `production_runtime` | lazy import, no inventory fallback | WIRED |
| `process_order` | `check_alive`, `preflight_ownership`, `stage`, `publish`, `cleanup` | `BatchRuntime` callables built in `production_runtime` | WIRED |
| `ProductionDatabase.stage` / `.publish` | `stage_order.stage_run_directory` / `publish_order.publish_run_directory` | shared call sequences (09-03) | WIRED |
| `_RunLocks.hold` | `runlock.acquire_run_lock`, `audit.acquire_batch_lock` | file lock then database lock | WIRED |
| `stage_order.py`, `publish_order.py`, `ingest_zip.py` | `runlock.acquire_run_lock` | same file lock, D-172 | WIRED |
| `batch._read_report_data` | `audit.read_last_published`, `read_owned_tables`, `read_staging_tables` | report fields | WIRED |

### Data-Flow Trace (Level 4)

| Artifact | Data variable | Source | Produces real data | Status |
|----------|---------------|--------|--------------------|--------|
| `batch.json` orders | `target_tables`, `load_status`, `last_published_delivery` | `outcomes`, `order_layers` and `publication` reads in one transaction each (`AuditLedger`, `ProductionDatabase`) | Yes; live reports and server audit rows agree (28 outcomes, 78 tables) | ✓ FLOWING |
| `batch.json` leftovers | `leftovers.staging_tables` and run folders | `read_staging_tables` and `leftover_run_directories` | Yes; the live report listed 7 run folders, 0 staging tables | ✓ FLOWING |
| `show_audit.py` output | `OrderAuditView` | `audit.read_order_audit` | Yes (operator spot-check against QGIS reported no mismatch) | ✓ FLOWING |

### Behavioral Spot-Checks

| Behavior | Command | Result | Status |
|----------|---------|--------|--------|
| Whole suite, including Phase 7 and 8 tests, live tests on the local dev database (127.0.0.1) | `python -m unittest discover -s tests -p 'test_*.py'` (run once) | `Ran 1880 tests in 179.559s`, `OK`, no skips. The count includes 4 tests from the unrelated untracked `tests/test_wav_copy.py`. | ✓ PASS |
| Working tree unchanged by the suite | `git status --short` | only the two untracked wav_copy files | ✓ PASS |

### Probe Execution

SKIPPED: Phase 9 declares no `probe-*.sh` scripts in its plans or summaries.

### Requirements Coverage

All 11 requirement IDs appear in the `requirements:` frontmatter of at least one PLAN. Nothing in REQUIREMENTS.md maps to Phase 9 without a claiming plan.

| Requirement | Source plans | Status | Evidence |
|-------------|--------------|--------|----------|
| BATCH-01 | 01, 05, 08, 09, 11 | ✓ SATISFIED | Truth 1; live runs |
| BATCH-02 | 01, 08, 10, 11 | ✓ SATISFIED | Truth 1; fault matrix; local run 1 (23 published, 5 failed) |
| BATCH-03 | 03, 04, 08, 11 | ✓ SATISFIED | Truth 2; live concurrent refusal; SIGKILL tests |
| BATCH-04 | 04, 08, 11 | ✓ SATISFIED | Truth 3 (live-database tests; no live batch collision, human item 4) |
| BATCH-05 | 05, 06, 08, 11 | ✓ SATISFIED, with the advisory on Truth 4 | Truth 4 |
| BATCH-06 | 06, 08, 11 | ✓ SATISFIED | Truth 4; D-167 softens the wording to "unpacked delivery removed, proof files kept" |
| BATCH-07 | 01, 02, 09, 10, 11 | ✓ SATISFIED | `exit_code`; local run 1 exit 1, server runs exit 0; `DB_AUDIT_RECORD_FAILED` forces 1 |
| OPS-01 | 04, 07, 08, 11 | ✓ SATISFIED | Truth 5; `show_audit.py`; server audit rows |
| OPS-02 | 02, 05, 06, 08, 09, 10, 11 | ✓ SATISFIED | Truth 5; run 3 skipped 28 |
| RPT-01b | 01, 07, 09, 11 | ✓ SATISFIED | Truth 8 |
| RPT-02b | 07, 09, 11 | ✓ SATISFIED | Truth 8 |

**Orphaned requirements:** none.
**Bookkeeping note:** `.planning/REQUIREMENTS.md` still shows these 11 checkboxes unchecked and the traceability rows as `Pending`. The code supports closing them. Updating that file is for the orchestrator's phase-complete step.

### Prohibitions (non-authoritative, judgment-tier)

The plans carry 11 distinct must-NOT items (PROHIB-32 to PROHIB-42), each `status: unresolved`, `verification: null`. These are LLM-judge dispositions that need human resolution. None is a silent pass.

| Prohibition | Disposition | Evidence |
|-------------|-------------|----------|
| Never load from an older ready email's link, and never process a row with an anomaly or note outside the allowed set (PROHIB-32/38 family) | Holds | `decide_action` holds on `fallback_used`, any anomaly, or a note outside `_HOLDABLE_NOTES`; exact-type checks. Oracle with measured mutants (09-02). |
| No path, URL, subject, Graph ID, DSN, password or credential in any output, `batch.json`, `show_audit` or audit row | Holds on the paths I read and by tests | Redaction canary tests exist; closed vocabulary; sources use `SafeFailure` with order IDs only. Not an exhaustive audit of every render path. Needs a human decision. |
| `--dry-run` never downloads, unpacks, stages, publishes, moves files or writes a row | Holds | Preflight skips the staging probe on a dry run; the live dry run left `batch_runs` empty. |
| An acknowledgement never clears a hold automatically, by prefix or for another message, and never selects the unauthenticated message | Holds | `apply_acknowledgements` is a pure pre-pass; oracle tests (09-02). |
| Never break, delete or steal a held lock; CLIs may not touch data while a batch holds it | Holds | `runlock` has no cleanup path by design; the three CLIs take the same lock; no stale-lock code exists. |
| Never relax or bypass the shared ownership guard; the preflight is read-only | Holds | `audit.preflight_ownership` issues SELECT only; `claim_targets` stays the authority in `_promote_in_transaction`. I read both. |
| Never delete the zip, sidecar, proof files, `db_load_*.stderr`, earlier run folders, `.tmp-*`, staging tables or anything in `artifacts/` | Holds | `clean_run_directory` keeps the named files and refuses symlinks; the batch never drops a staging table (only the opt-in `prune_staging.py` does). |
| Never record an order published or recognised, or backfill, without the D-81 proof | Holds, traced not re-proven live | Recognition requires `classify` to say RESUME and every target owned by the order; a WR-04 change keeps a missed outcome row visible rather than hiding it. |
| Never describe the O365 credential as mailbox-scoped | Holds | The code comments and the 09-11 record say read-only but tenant-wide. This report says the same. |

### Anti-Patterns Found

None. A grep for `TBD`, `FIXME` and `XXX` over every phase-modified source, config and SQL file found no match. No `TODO`, `HACK`, `PLACEHOLDER` or "not yet implemented" either. No stub, hollow prop or static data flow was found in the paths I read.

Review state: 09-REVIEW.md (iteration 2) is `status: clean`, with 0 critical and 0 warning findings. Open infos are IN-01 (first lock heartbeat comes after scan, drop-folder step and gather; low risk, nothing touches published tables there) and IN-02 (prune tool does not refuse `staging_schema` equal to the audit schema; defence in depth). WR-05 was skipped by operator decision. None blocks the goal.

### Prior-Phase Regression Check (Phase 8)

- The Phase 8 test modules (`test_operator_zip*.py`, `test_provenance.py`, `test_evidence.py`, `test_inventory_config.py`) are inside the full suite that passed.
- The Phase 8 deferred item (live staging and publication of a real operator-zip artifact) is now closed: nine operator-supplied zips were accepted through the drop folder and published (local run 1), and the server run published the zips on disk, including those nine.
- Phase 8's human item 2 (the post-fix drop-folder leg never ran live) is also closed by local run 1: `accepted 9, refused 0, ignored 0`, no file left behind. Phase 8's prohibition items PROHIB-26 to 31 are not re-opened by this phase.

### Human Verification Required

See the `human_verification` frontmatter list. In short:

1. **Live run of the review-fixed code (CR-01, WR-01, WR-04).** Per the operator's note, this is a human item, not a gap. The fixes are unit-tested, fault-tested and live-local tested, and the suite passes.
2. **Disk-safety precondition.** Confirm `free_space_check_paths` and `min_free_bytes` are set in the operator's local config, because the shipped default does not guard the host drive under WSL.
3. **Known gap D-169.** The database server's disk is not checked; the operator should accept or reject it.
4. **A live collision (optional).** BATCH-04 is proven by live-database tests, not by a batch run.
5. **`prune_staging.py`.** Never run against a real config; list-only by default.
6. **Resolve the flagged prohibitions** PROHIB-32 to PROHIB-42 (table above).

### Gaps Summary

No gaps. All five roadmap success criteria and the seven plan-level truths are verified against the code and my own full-suite run (1880 tests, OK, no skips, local dev database only), and the operator's recorded live runs support the criteria that need real infrastructure. Status is `human_needed` because the review fixes have no live operator run yet, the shipped disk check does not guard the host drive on its own, D-169 remains an accepted-or-not gap, and the plan-required prohibition resolutions are still open.

---

_Verified: 2026-11-27T07:10:00Z_
_Verifier: Claude (gsd-verifier)_


## Human Verification Results (operator, 2026-11-27)

Status changed from `human_needed` to `passed` after these results and decisions.

| # | Item | Result |
|---|------|--------|
| 1 | Review fixes in a live run | **Partly exercised, accepted.** Local dev run `dev-run2.log` (20261127T063818490074Z) with the fixed code: exit 0, 28 skipped_published, 7 not_processed, 0 failed, report written. No order loaded, so the per-order lock re-checks (CR-01) and WR-04 paths ran only in tests. They will be exercised by the next real delivery. Accepted. |
| 2 | Host-drive free-space precondition | **Accepted as operator configuration.** The WR-02 keys stay opt-in. The `vicmap.toml` example was moved inside `[batch]` (97c3622), because uncommenting it in its old place would have put the keys in the wrong table. The operator enables the keys in their local config. |
| 3 | D-169 database-server disk | **Deferred to backlog Phase 999.5** (first recorded as 999.2, a number already taken; renumbered 2026-11-30) (ROADMAP). Phase 10 is the completion report, not unattended operation, so the gap was not moved there. |
| 4 | BATCH-04 collision in a live run | **Accepted as test-backed** (LiveOwnershipGuardTest, LiveClaimRaceTest, preflight tests). |
| 5 | `prune_staging.py` live | **Verified live on the local dev database.** `--older-than 1d --yes` dropped exactly the two orphaned tables from the interrupted 2026-11-24 run: `vmprop_centroid_20261125t063543z` and `vmprop_parcel_property_20261124t054817z` (449,134,592 bytes). Exit 0. `vicmap_staging` now holds 0 tables, and `vicmap` still holds 78. |
| 6 | PROHIB-32..42 dispositions | **Accepted as recorded.** This includes PROHIB-37 (traced, not re-proven live) and PROHIB-38 (test-backed redaction). |
