---
phase: 09-batch-orchestrator
fixed_at: 2026-11-27T00:00:00Z
review_path: .planning/phases/09-batch-orchestrator/09-REVIEW.md
iteration: 1
findings_in_scope: 7
fixed: 6
skipped: 1
status: partial
---

# Phase 9: Code Review Fix Report

**Fixed at:** 2026-11-27
**Source review:** .planning/phases/09-batch-orchestrator/09-REVIEW.md
**Iteration:** 1

**Summary:**
- Findings in scope: 7. That is CR-01 and WR-01 to WR-05, plus IN-01, which the operator asked for. IN-02 and IN-03 were left out by orchestrator decision, though IN-03's split was needed for WR-02 and was done there.
- Fixed: 6
- Skipped: 1 (WR-05, operator decision)

## Verification

- **Where the checks ran:** in the isolated worktree `.claude/worktrees/rf-09-104518-*` on branch `gsd-reviewfix/09-104518`, using the direnv Python. The branch was then fast-forwarded into `main`. The tests touched only the local dev database at 127.0.0.1. Live tests run inside rolled-back transactions and use pid-scoped `livetest_*` names and lock keys. No production host was contacted, and the new prune tool was never run against a real config or database.
- **Full suite:** `python -m unittest discover -s tests -p 'test_*.py'` gave **1876 tests OK (skipped=3)**. The baseline before these fixes was 1836 OK (skipped=3), so 40 tests were added. The untracked `tests/test_wav_copy.py` is not in the worktree, so it is not part of this count.
- After each fix, the affected modules were run before committing.

## Fixed Issues

### CR-01: The database lock is not checked before stage or publish, and its keepalives make a lapse likely

**Files modified:** `vicmap_acquire/audit.py`, `vicmap_acquire/batch.py`, `tests/test_audit.py`, `tests/test_batch.py`, `tests/test_batch_live.py`
**Commit:** 4dfe28d
**Applied fix:**
- **Check before each mutating step.** `process_order` now calls `runtime.check_alive()` after the ownership preflight and before `stage`, and again before `publish`. A lost lock raises `RunFailure(batch_lock_lost)`, so the run stops before staging or before the commit point. A table that is already staged stays and appears in the D-168 leftover report.
- **Server-side keepalives relaxed.** The settings are now `idle=60`, `interval=30`, `count=10`, so the server tolerates about 6 minutes of silence before dropping the session. The old settings dropped it after about 60 seconds.
- **Client-side libpq settings added to the lock connection.** These are `keepalives=1`, `keepalives_idle=60`, `keepalives_interval=30`, `keepalives_count=10` and `tcp_user_timeout=300000`. A dead peer now becomes an error within 5 minutes instead of a stall of about 15 minutes. The client value deliberately matches the server's tolerance, so a slow VPN does not drop the lock from the client side either.
- **`check_alive` checks the lock itself.** It now reads `pg_locks` for this session's own two-int advisory lock (`pid = pg_backend_pid()`, `objsubid = 2`, `granted`, with an int4-to-oid cast). A live socket whose session no longer holds the lock now counts as a lost lock.
- **Tested against the local database.** New live tests cover a session that released its own lock, and a negative key part.
- **Not done:** the extra `check_alive` right after the lock is taken. The lock has only just been granted at that point, and the TCP keepalives on both ends now keep the session alive through the long `_gather`.

### WR-01: A lost lock (or any mid-loop RunFailure) discards the whole run report

**Files modified:** `vicmap_acquire/batch.py`, `tests/test_batch.py`
**Commit:** 0364565
**Applied fix:**
- **The report is still written.** When a `RunFailure` stops the order loop, `inventory.json` and `batch.json` are written before the run ends, through the new `_write_stopped_report` and `_batch_entries`. This happens inside the locks and before `finish_run(run_failed)`.
- **Orders that did not run.** Each selected order without an outcome gets `load_status: not_processed` and the stopping reason (for example `batch_lock_lost`).
- **Report failures are best effort.** A report that cannot be read or written renders its own failure line. The original stopping failure is still raised, and the run still exits 1.
- **Tests.** The two tests that asserted no report directory now check the report contents. New tests cover a lock lost before the first order and a report write failure during a stopped run.

### WR-02: The free-space gate cannot measure the real disk under WSL, and nothing is configurable

**Files modified:** `vicmap_acquire/config.py`, `vicmap_acquire/batch_local.py`, `vicmap_acquire/batch.py`, `vicmap.toml`, `tests/test_inventory_config.py`, `tests/test_batch_local.py`, `tests/test_batch.py`
**Commit:** c154e3b
**Applied fix:**
- **Required and optional keys.** `[batch]` now has a required set and an optional set, which is IN-03's split, so existing configs stay valid. Unknown keys are still rejected.
- **Two new optional keys, set together or not at all.** `free_space_check_paths` takes distinct absolute paths of existing directories. They may sit outside the config root because they are only measured, never written. `min_free_bytes` takes 1 byte to 1 PiB.
- **New check.** `batch_local.extra_space_ok` measures each path exactly as given, with no nearest-ancestor fallback. A path that cannot be measured fails closed.
- **Where it runs.** The check is wired into the download check (`batch_insufficient_space_for_download`) and the unpack check (`batch_insufficient_space_for_unpack`). Both give status `skipped_disk_space`.
- **`vicmap.toml`.** It documents the keys with a commented `/mnt/c` example. The shipped behaviour does not change until the operator uncomments it.
- **Database disk.** It stays `not_checked`, as recorded in D-169 and stated in the report. The summary stdout line was not changed.

### WR-03: Interrupted or failed runs leave staging tables that nothing ever removes

**Files modified:** `prune_staging.py` (new), `vicmap_acquire/staging_prune.py` (new), `vicmap_acquire/audit.py`, `vicmap_acquire/evidence.py`, `vicmap_acquire/batch.py`, `tests/test_staging_prune.py` (new)
**Commit:** 9e19092
**Applied fix:**
- **New operator command.** `prune_staging.py --older-than <N>h|<N>d [--yes]` is opt-in and lists by default. It only drops anything with `--yes`.
- **Locks.** It takes the batch file lock and then the database advisory lock, under the same key as the batch, and holds both to the end. It runs `check_alive` before each drop.
- **What it may drop.** It acts only in `[database] staging_schema`, on ordinary tables (`relkind 'r'`). The name must match `<target>_<yyyymmdd>t<hhmmss>z` with a real timestamp. Any table that has a `vicmap_audit.publication` marker for its `(target, run_ts)` is kept as `kept_published`. The embedded timestamp must be strictly older than the threshold, which is between 1h and 3650d.
- **How each drop runs.** Each drop runs in its own transaction. It re-checks under the table's own `ACCESS EXCLUSIVE` lock that the table still exists with the same OID and has no marker. It then runs `DROP TABLE` with `sql.Identifier` and no CASCADE. If anything changed, the table is reported as `kept_changed`. The first failed drop stops the run with `db_staging_ddl_failed`.
- **Output.** There are two new closed-vocabulary success events, `staging_table_reviewed` (one per table) and `staging_prune_finished`. No new reason codes were added.
- **Tests.** The pure planner, the events and the CLI are tested offline. A live, rolled-back test runs the real marker read and drop as `vicmap_loader`. It confirms that a marked table is kept and that a dependent view makes the drop fail rather than cascade.
- **Not done:** the stale-staging count and bytes on the batch's final stdout line. Deciding what counts as stale needs a threshold the batch does not have. The report's `leftovers.staging_tables` already lists every table with its size.

### WR-04: A failed record_published marks a published order as failed and skips its cleanup, and the recognise path never cleans

**Files modified:** `vicmap_acquire/batch.py`, `tests/test_batch.py`, `tests/test_batch_faults.py`
**Commit:** 1adc569
**Status:** fixed: requires human verification (this changes outcome and exit-code logic)
**Applied fix:**
- **`record_published` runs separately.** It now runs after the publish, outside the step `try`. If it fails, the order is `published` with reason `db_audit_record_failed` and a failure line, and the run is forced to exit 1. The order is still cleaned. If the cleanup also fails, both lines are rendered and the outcome keeps the audit reason.
- **Recognised orders are cleaned.** The new optional `BatchRuntime.cleanup_run(order_id, run_ts)` is wired to `batch_local.clean_run_directory`. A recognised order's earlier run folder now gets the same guarded cleanup. The proof files that later recognition reads are kept. A cleanup failure gives `recognised` with `batch_cleanup_failed`.
- **Tests.** The fault-matrix rows `outcome_insert_fails` and `outcome_unexpected_error` now expect `published/db_audit_record_failed`, a cleaned folder and exit 1. The window-B crash test and the recognition wiring test now expect the cleanup.

### IN-01: The [mailbox] allowed_order_ids explanation is 50 lines from the key

**Files modified:** `vicmap.toml`
**Commit:** ecc30e2
**Applied fix:** The D-99 note now sits in `[mailbox]`, directly above `allowed_order_ids` and `lookback_days`. The `[inventory]` comment keeps a back-reference to it. This is a comment-only change with no behaviour change.

## Skipped Issues

### WR-05: The live-database tests run on an ambient DSN with no explicit opt-in, including a superuser DSN

**File:** `tests/test_batch_live.py:1-12, 55-75`
**Reason:** skipped by operator decision. The `VICMAP_TEST_*` DSNs are an explicit, deliberately named opt-in that the operator sets, and they point at the local dev database. No extra flag is wanted.
**Original issue:** The live modules skip only when the two test DSNs are unset. Exporting them is enough to run superuser code paths with no further opt-in.

---

_Fixed: 2026-11-27_
_Fixer: Claude (gsd-code-fixer)_
_Iteration: 1_
