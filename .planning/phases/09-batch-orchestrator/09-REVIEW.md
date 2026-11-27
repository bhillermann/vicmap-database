---
phase: 09-batch-orchestrator
reviewed: 2026-11-27T00:00:00Z
depth: standard
files_reviewed: 39
files_reviewed_list:
  - db/provision_vicmap_audit_v2.sql
  - ingest_zip.py
  - publish_order.py
  - run_baseline.py
  - show_audit.py
  - stage_order.py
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
  - tests/test_audit.py
  - tests/test_audit_provision.py
  - tests/test_batch.py
  - tests/test_batch_differential.py
  - tests/test_batch_download.py
  - tests/test_batch_faults.py
  - tests/test_batch_inputs.py
  - tests/test_batch_live.py
  - tests/test_batch_local.py
  - tests/test_batch_plan.py
  - tests/test_batch_report.py
  - tests/test_evidence.py
  - tests/test_inventory_config.py
  - tests/test_operator_zip.py
  - tests/test_operator_zip_cli.py
  - tests/test_publish.py
  - tests/test_publish_order.py
  - tests/test_run_baseline.py
  - tests/test_runlock.py
  - tests/test_show_audit.py
  - tests/test_staging.py
findings:
  critical: 1
  warning: 5
  info: 3
  total: 9
status: issues_found
---

# Phase 9: Code Review Report

**Reviewed:** 2026-11-27
**Depth:** standard
**Files Reviewed:** 39
**Status:** issues_found

## Summary

The batch library is carefully layered. The pure planning module, the closed-vocabulary
output, the per-order failure isolation, the append-only ledger and the ownership
backstop in the promotion transaction all hold up under reading. I found no injection,
path-traversal or secret-handling defect in the reviewed code.

The real problems are at the edges the live proof runs exposed, and all five operator
observations are confirmed against the source:

1. The database advisory lock is checked only at order boundaries, never before the
   mutating steps, and its server-side keepalive tuning makes a lapse on a flaky link
   more likely, not less (CR-01).
2. The free-space gate cannot see the host disk under WSL, because every data directory
   is forced to live under the repo root; the database server's disk is never checked
   (WR-02, partly a known gap, D-169).
3. Orphaned staging tables are reported but nothing can ever remove them (WR-03, by
   D-168, but with no operator tooling).
4. A lost lock mid-run discards the run report (WR-01).
5. Items 4 and 5 of the operator list are Info (IN-01, IN-02).

No locked decision was treated as a bug. Where an observation touches one (D-168, D-169)
the finding says so and limits itself to the missing tooling or the unmet intent.

## Critical Issues

### CR-01: The database lock is not checked before stage or publish, and its keepalives make a lapse likely (operator issue 1, confirmed)

**File:** `vicmap_acquire/audit.py:1174-1178, 1216-1222, 1256-1285`; `vicmap_acquire/batch.py:1074, 535-552`
**Issue:** Three separate weaknesses combine.

- **Where the check runs.** `runtime.check_alive()` is called exactly once per order, at
  the top of the loop (`batch.py:1074`). `process_order` then runs acquire, record
  intake, unpack-space, discover, ownership preflight, stage and publish
  (`batch.py:537-552`) with no further check. An order can take a long time: a download
  of up to 10 GiB over the VPN, an unpack, and stage statements bounded only by
  `statement_timeout_seconds = 3600`. If the lock session is dropped at any point in
  that span, the batch has no idea, and `runtime.publish` still runs and commits. The
  lapse is noticed only at the next order boundary, after the publish. So the answer to
  "could a publish proceed after the lock is gone" is yes, and the window is the whole
  order, not a few seconds. The first check also comes only after the scan, the drop
  folder step and `_gather`, which includes re-hashing every unpublished zip on disk
  (`batch_local.recognise_published`), so the lock's first heartbeat can be many minutes
  after it was taken.
- **Keepalives raise the lapse probability.** `_LOCK_KEEPALIVES` sets
  `tcp_keepalives_idle=30`, `interval=10`, `count=3`. These are server-side settings:
  the server probes the client after 30 s of silence and kills the backend (releasing
  the advisory lock) after three unanswered probes, so about 60 s of unreachability ends
  the lock. The PostgreSQL default is roughly two hours. Over a home VPN, a stall, a
  re-key, or a WSL or laptop sleep of a minute is enough. The comment says these bound a
  vanished client, but they also make a briefly unreachable live client lose its lock.
  `run2.log` ending in `batch_lock_lost` after 6 orders is consistent with this. Nothing
  in the log can prove the cause, so it is an inference, not a measurement.
- **No client-side protection, and `check_alive` can hang.** `acquire_batch_lock` passes
  no `keepalives_*` or `tcp_user_timeout` libpq parameters, and the lock connection sets
  no timeout. `SELECT 1` on a half-open socket (the server side already gone, no RST
  delivered) blocks in the kernel's retransmission timeout, which is typically around
  15 minutes on Linux. The call is then a long stall at an order boundary rather than a
  clean `batch_lock_lost`.

Practical exposure: the host-local `flock` on `runs/.batch.lock` still blocks a second
batch on the same machine, and `claim_targets` plus the promotion transaction limit what
two concurrent publishers of one order can corrupt. So the real hazard is a second batch
on a different host plus duplicated or racing work, not silent data corruption. That is
still the exact scenario the advisory lock exists to prevent (BATCH-03/D-171), and it
fails open at the moment of mutation.

**Fix:**
```python
# audit.py: tolerate ~5 minutes of silence, and add client-side liveness.
_LOCK_KEEPALIVES = (
    ("tcp_keepalives_idle", 60),
    ("tcp_keepalives_interval", 30),
    ("tcp_keepalives_count", 10),
)
connection = psycopg.connect(
    ...,
    autocommit=True,
    application_name=name,
    keepalives=1, keepalives_idle=30, keepalives_interval=10, keepalives_count=6,
    tcp_user_timeout=60_000,   # a dead peer becomes an error in 60 s, not ~15 min
)

# batch.py process_order: re-check at each mutating boundary.
runtime.preflight_ownership(order_id, discovered)
runtime.check_alive()            # before the long stage
runtime.stage(discovered)
runtime.check_alive()            # immediately before the commit point
runtime.publish(order_id, acquired, discovered)
```
Treat a `RunFailure` from the pre-publish check as a run stop, as the loop already
does, and leave the staged table to the D-168 leftover report. Also call `check_alive`
once right after the lock is taken, so the heartbeat starts before the long `_gather`.
Optionally make `check_alive` verify the lock itself
(`SELECT 1 FROM pg_locks WHERE locktype='advisory' AND pid=pg_backend_pid() AND classid=%s AND objid=%s AND granted`),
which costs one catalog read and removes the assumption that a live socket means a held
lock.

## Warnings

### WR-01: A lost lock (or any mid-loop `RunFailure`) discards the whole run report

**File:** `vicmap_acquire/batch.py:1071-1075, 1139-1149, 986-988`; pinned by `tests/test_batch.py:1443-1473`
**Issue:** `_write_reports` is called only after the order loop completes. When
`runtime.check_alive()` raises `RunFailure(BATCH_LOCK_LOST)` at order N, control leaves
`_run_recorded` through the `finally` (which records `run_failed`) and `_run_batch`
renders one failure line and returns 1. No `inventory.json` or `batch.json` is written.
After the 6-order `run2.log` run, 6 published orders had durable ledger rows but no
report, so the operator's primary evidence (which orders ran, what each published, the
leftovers) was missing exactly when it mattered most. The tests assert
`assertFalse((self.root / "reports").exists())`, so this is pinned as intended
behaviour. It is a defect in the operator-visible contract: RPT-01b describes the
report as the record of the run, and the audit write-ahead rows do not replace it.
**Fix:** On a `RunFailure` raised after at least one order has an outcome, still write
the report: build entries for orders with outcomes from `outcomes`, and give the
remaining selected orders `load_status="not_processed"` with reason
`batch_lock_lost`, then re-raise. Update the two tests that assert the directory is
absent. If the report must not be written without the lock, record that decision (a new
D-number) rather than leaving it implicit, and write it to a clearly named partial file.

### WR-02: The free-space gate cannot measure the real disk under WSL, and nothing is configurable (operator issue 2, confirmed)

**File:** `vicmap_acquire/batch_local.py:414-451`; `vicmap_acquire/batch.py:1977-1979, 2008-2016`; `vicmap_acquire/config.py:60, 436-439, 652-687`; `read_mailbox.py:603-604`; `vicmap_acquire/report.py:427-428, 862`
**Issue:** Both checks call `shutil.disk_usage` on the nearest existing ancestor of
`artifacts_dir` or `run_root`. The loaders force both to be inside the directory that
holds `vicmap.toml` (`config_root not in output_dir.parents` in `config.py:438`, the same
rule in `read_mailbox.py:604`), so under WSL both always resolve to the ext4 VHDX. On the
review host `df` reports `/dev/sdd ext4 1007G, 845G avail`. That is the virtual disk
ceiling, not the Windows drive that backs it, so the checks pass while C: fills. When C:
is exhausted the VHDX cannot grow and WSL starts returning I/O errors, which is worse
than a clean skip. Moving the directories is not an option, because the loader rejects
paths outside the config root. There is also no knob: `[batch]` accepts only
`free_space_multiple`, and `_BATCH_KEYS` is an exact set, so a new key is rejected as
`config_invalid` today.

The database server's own disk is never checked (`database_free_space` is the constant
`"not_checked"`, `report.py:428, 862`). That is a known, recorded gap (D-169), and no
code path can close it from the client. The consequence is concrete, though: a staged
order needs roughly the unpacked size plus indexes in `vicmap_staging`, and promotion
momentarily holds both the old and new live tables.

**Fix:** Add optional `[batch]` keys, accepted by `load_batch_config` (relax
`_BATCH_KEYS` into required and optional sets), with no WSL-specific code:
```toml
[batch]
free_space_multiple = 5
# Extra mount points that must each have at least min_free_bytes free before
# an order runs. Absolute paths; each must exist (no nearest-ancestor fallback,
# so a typo cannot silently measure "/").
free_space_check_paths = ["/mnt/c"]
min_free_bytes = 53687091200          # 50 GiB
```
Implementation notes: in `batch_local` add `extra_space_ok(paths, minimum)` that raises
`StepFailure(BATCH_INSUFFICIENT_SPACE_FOR_UNPACK, status=SKIPPED_DISK_SPACE)` when any
configured path is below the threshold, and call it from `ensure_unpack_space` and the
download `space_ok`. Resolve and validate the paths in the loader (absolute, exist,
directories). For the database side, either add an optional check that reads a free-space
figure the DBA publishes (for example a small view or function the operator provisions,
D-114 style), or keep it `not_checked` and say so in the batch summary line so nobody
reads the report as an assurance.

### WR-03: Interrupted or failed runs leave staging tables that nothing ever removes (operator issue 3, confirmed)

**File:** `vicmap_acquire/batch.py:2072-2089, 1735-1741`; `vicmap_acquire/audit.py:975-989`; `vicmap_acquire/staging.py:1269`; `stage_order.py:76-90`
**Issue:** Staging tables are named `<target>_<run_ts>` where `run_ts` is the discovery
run's own timestamp (`stage_order.stage_run_directory`, `staging.staging_table_name`).
Every new attempt discovers afresh with a new timestamp, so a later run never collides
with, reuses or drops an old table. A table is removed only when it is promoted
(`ALTER ... SET SCHEMA`). I found no `DROP` of a staging table anywhere in `batch.py`,
`staging.py` or `stage_order.py`; the only reader is `audit.read_staging_tables`, which
feeds the report's `leftovers.staging_tables`. So `vmprop_parcel_property_20261124t054817z`
and `vmprop_centroid_20261125t063543z` are expected to persist until someone drops them
by hand, and each holds a full copy of the layer plus indexes on the database server, the
disk the batch does not check (WR-02).

This is consistent with D-168 ("failed runs' staging tables are not deleted; the report
lists them"), and I am not flagging D-168 itself. The gap is that the operator is given a
list and no tool, and an unattended automatic drop would be unsafe in one specific way:
`stage_order.py` and `publish_order.py` are separate manual steps, so a table with no
publication marker may be a deliberately staged order that the operator has not yet
published. A drop-at-batch-start would destroy it.

**Fix:** Add an explicit, opt-in operator command rather than an automatic drop, for
example `prune_staging.py --older-than 24h [--yes]`, and list-only by default. It must:
take the same file lock and database advisory lock as the batch, so no run is mid-stage;
act only in `staging_schema`; match names against
`^[a-z][a-z0-9_]*_[0-9]{8}t[0-9]{6}z$` and require `relkind = 'r'`; skip any table whose
`(target, run_ts)` has a row in `vicmap_audit.publication` (that state is
`CONFLICTED`, which should be investigated, not dropped); skip tables whose embedded
timestamp is not strictly older than a configured threshold; build each statement with
`sql.Identifier(staging_schema, name)` and no cascade; and print one closed event per
dropped table. The loader needs `DROP` only on tables it owns in `vicmap_staging`, which
it created. Add a count and total bytes of stale staging tables to the batch's final
stdout line so the growth is visible without opening the report.

### WR-04: A failed `record_published` marks a published order as failed and skips its cleanup, and the recognise path never cleans

**File:** `vicmap_acquire/batch.py:551-558, 560-573, 588-612`
**Issue:** `runtime.publish` commits durably. If `runtime.ledger.record_published` then
raises (a database blip after a long publish), the broad `except Exception` at line 557
turns the order into `failed` and returns before `runtime.cleanup`. The run exits 1 and
reports a failure for data that is live. The next run does the right thing and
recognises the order (D-160/D-180), but the `RECOGNISE_PUBLISHED` branch
(`batch.py:588-612`) never calls cleanup. The unpacked delivery, typically 4 to 5 times
the zip size, therefore stays in `runs/<order>/<ts>/` for good, and is only ever listed as
a leftover. The same applies to any order whose process was killed after the promotion
commit and before cleanup.
**Fix:** After a successful `verify_recognised` and `record_recognised`, run the same
guarded cleanup on the proof's run directory (`runtime.cleanup` takes a `DiscoveredRun`;
either build a minimal one from the proof or add a `cleanup_run(order_id, run_ts)`
callable), mapping a failure to `batch_cleanup_failed` exactly as the loading branch
does. For the first half, record the audit failure as a distinct reason (for example
`db_audit_record_failed` with status `published`) so the report does not say `failed`
for live data.

### WR-05: The live-database tests run on an ambient DSN with no explicit opt-in, including a superuser DSN

**File:** `tests/test_batch_live.py:1-12, 55-75`; `tests/test_audit.py:36-62`; `tests/test_staging.py:2566-2670`
**Issue:** These modules skip only when `VICMAP_TEST_POSTGRES_DSN` and
`VICMAP_TEST_POSTGRES_SUPERUSER_DSN` are unset. `test_batch_live.py` documents that the
DSN "is the REAL database". Both variables are set in the project's normal dev shell, so
the documented command `python -m unittest discover -s tests` connects with a superuser
DSN and runs `pg_terminate_backend`, `CREATE SCHEMA` and `DROP SCHEMA` code paths with no
prompt. The tests themselves are careful (pid-scoped names, rollback cleanup, filtering
on `usename` and `application_name`), but safety that depends on every future test being
careful is weak, and the trigger is simply having the variables exported.

I hit this directly: I ran the full suite once to check the baseline, noticed the
variables were set, and stopped it after about three minutes. The DSN host is
`127.0.0.1:5432`, database `vicmap`. I cannot tell whether that is a local instance or a
forward to a remote server, and my instructions forbade contacting the production
addresses, so please treat that run as an unintended live-test run and check
`pg_stat_activity` and the logs if it matters.
**Fix:** Require an explicit flag in `_require_live` and in `LiveBatchLockTest.setUp`, for
example `VICMAP_RUN_LIVE_TESTS=1`, in addition to the DSNs. Keep the DSNs out of the
default dev shell, or name them `..._LIVE_DSN` so exporting them is a deliberate act.

## Info

### IN-01: The `[mailbox] allowed_order_ids` explanation is 50 lines from the key (operator issue 4, confirmed)

**File:** `vicmap.toml:5, 56-57`
**Issue:** `allowed_order_ids = ["OK0VUZ"]` carries no comment. The note that the batch
ignores it (D-99) sits at lines 56-57, under `[inventory]`. A reader of `[mailbox]` is led
to think only OK0VUZ is approved. `load_config` still requires the key, and the v0.1 CLIs
(`stage_order.py`, `publish_order.py`) still require exactly one entry, so it cannot just
be deleted.
**Fix:**
```toml
[mailbox]
# Read only by the four v0.1 single-order CLIs (read_mailbox, discover_order,
# stage_order, publish_order), which need exactly one entry. run_baseline.py
# (the inventory and the batch) ignores allowed_order_ids and lookback_days
# (D-99): it scans the whole Inbox and processes every trusted order.
allowed_order_ids = ["OK0VUZ"]
```
and trim the D-99 sentence from the `[inventory]` comment to a back-reference.

### IN-02: Superseded zips are never pruned (operator issue 5, confirmed; Phase 10 retention item)

**File:** `vicmap_acquire/operator_zip.py:381-457`; `vicmap_acquire/batch_download.py:239-263`
**Issue:** Each re-download or operator zip moves the old pair into
`artifacts/superseded-<ts>/` and nothing removes them. On the review host there are 20
such folders and `artifacts/` is 11 GB. This is by design (D-137: nothing in `artifacts/`
is unlinked) and not a defect now; it is a retention policy for Phase 10. The free-space
check (WR-02) does not account for this growth.
**Fix:** Record it as a Phase 10 retention item. Any pruner should be an explicit operator
command, keep the newest N per order, and refuse to remove a pair whose sha256 is the
only recorded copy of a published delivery (`vicmap_audit.artifacts` with a
`published` outcome).

### IN-03: `_BATCH_KEYS` is an exact set, so every new `[batch]` key is a breaking config change

**File:** `vicmap_acquire/config.py:60, 658-687`
**Issue:** `load_batch_config` requires `set(section) == {"free_space_multiple"}` and the
whole `[batch]` section to exist. WR-02's configuration needs optional keys, and any
future knob would break every existing `vicmap.toml`.
**Fix:** Split into `_BATCH_REQUIRED_KEYS` and `_BATCH_OPTIONAL_KEYS` and validate
`required <= set(section) <= required | optional`, as `_MAILBOX_OPTIONAL_KEYS` already
does for `[mailbox]`.

---

_Reviewed: 2026-11-27_
_Reviewer: Claude (gsd-code-reviewer)_
_Depth: standard_
