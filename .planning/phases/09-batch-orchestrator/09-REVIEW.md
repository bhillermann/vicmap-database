---
phase: 09-batch-orchestrator
reviewed: 2026-11-27T00:00:00Z
depth: standard
files_reviewed: 28
files_reviewed_list:
  - db/provision_vicmap_audit_v2.sql
  - ingest_zip.py
  - publish_order.py
  - run_baseline.py
  - show_audit.py
  - stage_order.py
  - prune_staging.py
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
  - tests/test_audit.py
  - tests/test_batch.py
  - tests/test_batch_faults.py
  - tests/test_batch_local.py
  - tests/test_batch_download.py
  - tests/test_batch_report.py
  - tests/test_inventory_config.py
  - tests/test_staging_prune.py
findings:
  critical: 0
  warning: 0
  info: 2
  total: 2
status: clean
---

# Phase 9: Code Review Report (iteration 2)

**Reviewed:** 2026-11-27
**Depth:** standard
**Files Reviewed:** 28
**Status:** clean (no Critical or Warning remain)

## Summary

This re-review covers the diff `986f4cf..HEAD`, read only. No test was run and no
database was contacted. I confirmed each earlier finding against the source and then
attacked the new code, especially the prune tool, which issues `DROP TABLE`.

**CR-01 is fixed.**
- `process_order` calls `runtime.check_alive()` after the ownership preflight and again
  before `publish` (`batch.py:553-561`). `_CheckedLockSession` maps any failure to
  `RunFailure(batch_lock_lost)`, so a lost lock stops the run before the commit point.
- Keepalives now tolerate about six minutes of silence on the server side
  (`audit.py:1269-1273`). The client socket has matching libpq keepalives and
  `tcp_user_timeout=300000` (`audit.py:1274-1280`, applied at `1385`).
- `check_alive` reads `pg_locks` for this session's own lock (`audit.py:1281-1288`,
  `1337-1342`). I checked the SQL: two-int advisory keys appear with `objsubid = 2`, the
  key parts go into `classid` and `objid`, `pid = pg_backend_pid()` scopes it to this
  session, and the `::integer::oid` cast keeps a negative part's bit pattern.
- Not done, and acceptable: a heartbeat right after the lock is taken. The first
  `check_alive` still comes at the top of the order loop. See IN-01.

**WR-01 is fixed.**
- `_run_recorded` wraps the order loop and calls `_write_stopped_report` on a
  `RunFailure`, then re-raises (`batch.py:1114-1177`). The report is best effort: a read
  or write failure renders its own failure line and never masks the stopping failure.
- `_batch_entries` gives every selected order without an outcome `not_processed` with
  the stopping reason. The `KeyError` for a missing outcome is raised only when no
  stopping failure was passed, so it is unreachable in the stopped path.
- `finish_run(run_failed)` is still recorded by the `finally`.

**WR-02 is fixed.**
- `[batch]` has required and optional key sets, and the two free-space keys must be
  set together (`config.py:60-67`, `695-716`). Paths must be absolute with no empty, `.`
  or `..` components, distinct, and existing directories. They may lie outside the
  config root, which is safe because they are only measured.
- `extra_space_ok` fails closed on `OSError` and measures each path as given. It runs
  inside both the download and unpack gates (`batch.py:2127-2141`, `2172-2176`).
- The database disk stays `not_checked` by D-169.

**WR-03 is fixed, and the prune tool holds up.** The points I traced:
- **Scope.** `read_staging_tables` filters on `nspname = staging_schema`, `relkind = 'r'`
  and a safe name. `drop_stale_staging_table` re-validates the schema as an identifier,
  and the table and target through `_require_target_table`. It also requires
  `table == f"{target}_{run_ts.casefold()}"` and builds the relation with
  `sql.Identifier(schema, table)`. The statement is plain `DROP TABLE`, with no CASCADE
  and no string interpolation. Nothing outside the staging schema can be named.
- **Schema separation.** `validate_database_policy` rejects `staging_schema ==
  publish_schema` and the schema `public`. A published table therefore cannot sit in the
  staging schema under a matching name. A generated-name table in the audit schema does
  not exist, and a misconfiguration is covered by IN-02.
- **Publication marker.** `read_publication_markers` and the in-transaction re-check
  both use `EXISTS` on `vicmap_audit.publication` for the exact `(target_table, run_ts)`
  pair, in the form `publish.py` writes (D-78; `run_ts` in run-folder form, which
  matches the table's `^[0-9]{8}T[0-9]{6}Z$` check). The re-check runs after
  `ACCESS EXCLUSIVE` on the table, compares the pg_class OID before and after, and
  treats anything other than a definite `False` as "keep" (`kept_changed`).
- **Age gate.** Strictly older than the cutoff; equal is kept. The timestamp must be a
  real date and the threshold is bounded to 1h-3650d.
- **Exclusion.** `prune_staging.py` takes the file lock, which `stage_order.py` and
  `publish_order.py` also take, then the database advisory lock under the batch's key.
  A hand-staged table cannot be published mid-prune on this host. It calls `check_alive`
  before each drop. Each drop is its own transaction, and the first failed drop stops
  the run.
- **Default is list only.** All events are built and validated before any is printed.
  The finished-event validator refuses counts that do not add up.
- **Output.** Closed vocabulary; no DSN, host, path or password. The password comes
  from `VICMAP_DB_PASSWORD` only.

**WR-04 is fixed.**
- `record_published` now runs after the publish, outside the step `try`. A failure
  gives `published` with `db_audit_record_failed` and a rendered failure line. The loop
  forces exit 1 on that reason (`batch.py:1144`). Cleanup still runs, and a cleanup
  failure is rendered without overwriting the audit reason.
- The recognised path now calls `cleanup_run(order_id, proof.run_ts)`. I traced
  `clean_run_directory`: the order ID and run timestamp are regex-validated before any
  filesystem call, and symlinked order or run directories are refused. The proof files
  and `db_load_*.stderr` are kept, so later recognition still works. A cleanup failure
  gives `recognised` with `batch_cleanup_failed`. That outcome exits 0 with a failure
  line, which matches the existing behaviour of a failed cleanup on a published order.

**IN-01 is fixed.** The note now sits directly above `allowed_order_ids` in `[mailbox]`,
with a back-reference left under `[inventory]`.

I found no bug introduced by the fixes. Two minor, non-blocking observations follow.
WR-05 was skipped and IN-02 and IN-03 were deferred by operator decision, so they are
not raised again.

## Info

### IN-01: The first lock heartbeat still comes after the scan, the drop-folder step and `_gather`

**File:** `vicmap_acquire/batch.py:1113-1118` (loop-top `check_alive`); drop-folder step earlier in `_run_recorded`
**Issue:** The new `check_alive` calls guard stage and publish, so the commit point is
now safe. The operator-zip drop-folder step (which moves files into `artifacts/` and
writes intake rows) and the re-hash in `_gather` still run before the first
`check_alive`. With the relaxed keepalives a lapse in that window is unlikely, and
nothing there touches the published tables. The fix report records this as a deliberate
omission.
**Fix:** Optional. Call `runtime.check_alive()` once after the locks are taken and again
before the drop-folder step.

### IN-02: `prune_staging.py` trusts `[database] staging_schema` without excluding the audit schema

**File:** `prune_staging.py:156`; `read_mailbox.py:94` (`_FORBIDDEN_SCHEMA_NAMES = {"public"}`)
**Issue:** Config validation rejects `public` and `staging_schema == publish_schema`, but
does not reject `vicmap_audit` or `pg_*` names. The prune is bounded anyway: it drops
only an ordinary table whose name is `<target>_<yyyymmdd>t<hhmmss>z` and has no
publication marker. The audit schema contains no such names, so there is no practical
exposure. It is a defence-in-depth gap for a misconfigured config, and it also applies
to the existing staging code.
**Fix:** Optional. In `_prune`, refuse with `config_invalid` when `staging_schema` equals
`audit.AUDIT_SCHEMA` or starts with `pg_`.

---

_Reviewed: 2026-11-27_
_Reviewer: Claude (gsd-code-reviewer)_
_Depth: standard_
