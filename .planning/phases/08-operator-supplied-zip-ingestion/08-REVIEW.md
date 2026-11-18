---
phase: 08-operator-supplied-zip-ingestion
reviewed: 2026-11-18T00:00:00Z
depth: standard
files_reviewed: 15
files_reviewed_list:
  - ingest_zip.py
  - run_baseline.py
  - vicmap.toml
  - vicmap_acquire/config.py
  - vicmap_acquire/download.py
  - vicmap_acquire/evidence.py
  - vicmap_acquire/operator_zip.py
  - tests/test_evidence.py
  - tests/test_inventory_config.py
  - tests/test_operator_zip.py
  - tests/test_operator_zip_cli.py
  - tests/test_operator_zip_differential.py
  - tests/test_provenance.py
  - tests/test_repository_policy.py
  - tests/test_run_baseline.py
findings:
  critical: 0
  warning: 3
  info: 3
  total: 6
status: issues_found
---

# Phase 8: Code Review Report

**Reviewed:** 2026-11-18
**Depth:** standard
**Files Reviewed:** 15
**Status:** issues_found

## Summary

I read all of `vicmap_acquire/operator_zip.py`, `ingest_zip.py`, and the diffs of `config.py`, `download.py`, `evidence.py`, `run_baseline.py` and `vicmap.toml` against 5bb6dcf. I also traced `inventory._classify_order` to check the order-level gate. I ran the eight touched offline test modules: 331 tests, OK. I did not run any CLI. No mailbox or database was touched.

What holds up:

- **Verified move (D-136).** The unlink is the last action. It runs after the link and the sidecar write. `_same_file` re-checks the lstat identity (dev, ino, size, mtime_ns, regular). Every failure path returns `ZipRefused` before `_remove_drop_file`, so the file is kept.
- **Source opening.** Preflight uses `lstat`, then `O_NOFOLLOW|O_NONBLOCK`, then an fstat identity check. A symlink or FIFO is refused, or ignored in the drop folder, without being opened or followed. Containment resolves symlinked parents and fails closed.
- **Archive-before-ingest (D-137).** Nothing in `artifacts/` is unlinked or truncated except the module's own temp. Archive moves use `rename` into an exclusively created directory. The publish uses `os.link`, which refuses an existing name.
- **Order-level gate (D-149/D-150).** `decide` is fail-closed. A non-enum status, an extra note, any anomaly, a missing selected message or a missing expiry refuses. A newer-unauthenticated note gets its own reason. The oracle in the differential test does not import production helpers.
- **Config validation (D-152).** The raw-string shape check, the symlink check and the overlap check against artifacts, runs and reports are sound.

No Critical issues. The three Warnings concern the drop-folder failure and reporting behaviour, including the root-owned-folder case the operator hit live.

## Warnings

### WR-01: A drop file that cannot be deleted is silently re-ingested on every run

**File:** `vicmap_acquire/operator_zip.py:790-807` and `:868-894`. Also `ingest_zip.py:78-96`.
**Issue:** When the drop folder is not writable (the root-owned 755 folder from the 08-05 proof), the whole accept pipeline still runs. The artifact is archived and replaced, and the sidecar is written. Only the last step fails, so the file is reported as `drop_file_removed:false` inside a normal `operator_zip_ingested` success event, with exit 0.

Nothing records that this file was already ingested. `decide` accepts it again next time, because the order is still `expired`. `ZipAccept.archive_zip` and `archive_sidecar` are computed but never read. Every subsequent `--drop-folder` run therefore does the following for the same bytes:
- creates a new `superseded-<ts>` directory, so these accumulate without bound;
- rewrites the sidecar with a new `supplied_at`;
- makes another full copy and verify pass.

Phase 9's batch will hit this on every batch. D-136 says a kept file's reason is reported, but the only signal is a boolean in a success event that exits 0. The 08-05 summary calls this "fails safe", but the churn is not safe for the active artifact: its provenance timestamp and its inode change on each run. Tests cover a single unlink failure (`test_an_unlink_failure_reports_the_file_kept_after_the_commit`). No test runs a second pass.

**Fix:** Fail before touching `artifacts/`. Either check that the drop folder allows the delete, or make the ingest idempotent. The first option needs a new closed reason, for example `zip_drop_dir_not_writable`:
```python
# in _check_drop_dir, after the lstat/ISDIR checks
if not os.access(drop_dir, os.W_OK | os.X_OK):
    raise OperatorZipRunFailure(ReasonCode.ZIP_DROP_DIR_NOT_WRITABLE)
```
`os.access` is unreliable on DrvFs and when running as root, so a stronger check creates and unlinks a probe file in `drop_dir`.

Whichever you choose:
- Add a test that runs `process_drop_folder` twice with an undeletable file. It must assert a single `superseded-*` directory and a single scan-driven ingest.
- Consider exiting 1 (run failure) when any `drop_file_removed` is False. This also satisfies "reported" in D-136.

### WR-02: Archive runs before the publish; a failed `os.link` leaves no active artifact and no rollback

**File:** `vicmap_acquire/operator_zip.py:562-573`
**Issue:** `_archive_existing` renames the live pair into `superseded-*` first. If `os.link(temp_path, final_path)` then fails, the previously valid `Order_<ID>.zip` and its sidecar are no longer at their names. The run returns `artifact_write_failed`, and the failure line does not mention where the old pair went.

`test_f_link_file_exists_fails_closed_with_pair_archived` asserts this as intended. It is not data loss, since nothing is deleted. But the failure is not transient on a filesystem without hard-link support, such as an artifacts directory on a DrvFs or 9p mount. Every ingest attempt there would first strip the working artifact and then fail. The next `discover_order.py` would then see no artifact for an order that had one a moment earlier.

**Fix:** Restore the pair when the publish fails:
```python
try:
    os.link(temp_path, final_path)
except OSError:
    if archived_existing:
        _restore_archived(policy.artifacts_dir, order_id, supplied_at)  # rename back, zip then sidecar
    return ZipRefused(ReasonCode.ARTIFACT_WRITE_FAILED, order_id)
```
`_restore_archived` is a hypothetical new helper that renames each archived name back and leaves the empty `superseded-*` directory in place. Alternatively, probe link support once with the temp file before archiving, for example by linking it to a second temp name and unlinking that.

### WR-03: An unexpected exception mid-run discards the results of files already committed and deleted

**File:** `vicmap_acquire/operator_zip.py:846-898` and `ingest_zip.py:166-172`, `:200-202`
**Issue:** `process_drop_folder` collects results in a dict and returns them only at the end. The CLI renders them only after the function returns. Files 1 to N-1 may already have been published and had their drop files unlinked, which is the one irreversible step in this phase. If file N then raises something not mapped to a `ZipRefused`, or the run takes a `KeyboardInterrupt` during the multi-minute loop, no event is printed for any of them. The operator sees a single `internal_failure` line, or nothing.

Examples of what escapes today:
- `ValueError` from `fingerprint()` at `:575`. This is computed after the link, so it also leaves a published zip with no sidecar.
- `ValueError` from `write_provenance_sidecar` for a naive clock value.
- A rendering `ValueError` from `ZipIngested.event()` at `ingest_zip.py:94`. It raises after every file has already been committed and deleted.

**Fix:**
- Compute `message_fingerprint` before `_archive_existing`, so a bad value refuses before anything is touched.
- Wrap each file's ingest in the loop with `except Exception: results[name] = ZipRefused(ReasonCode.INTERNAL_FAILURE, order_id)`. Re-raise `KeyboardInterrupt` and `SystemExit`.
- Alternatively, accept an `on_result` callback and render each outcome as it completes.

## Info

### IN-01: The drop-folder ignored event echoes operator-chosen file names; this is consistent with D-138 but stretches D-144 and the no-filenames guidance

**File:** `vicmap_acquire/evidence.py:55-62` and `:717-727`, `vicmap_acquire/operator_zip.py:756-771`
**Issue:** `render_drop_file_name` blocks every path separator, control character and non-ASCII character, so the value is never a path. It does not leak a directory, and the output is JSON-escaped. That meets the literal "no paths" rule and D-138's "listed as ignored". It does not meet the planning text that says "never emit filenames" (08-PATTERNS line 117).

The allowed set `[A-Za-z0-9_.() -]{1,64}` passes free-text names such as `Smith family tax 2025 (final).pdf`. It also applies to directory and other non-regular entries, whose names have no relation to the `Order_<ID>.zip` convention. Phase 9's batch may log this stdout.

**Fix:** Decide the policy explicitly. Two options:
- Narrow the echo to near-miss order names, for example `Order_[A-Za-z0-9]{6}[ ()0-9_-]*\.zip` case-insensitively, since D-138's examples are all of that shape. Render everything else as `unrenderable_name`.
- Or emit a correlation fingerprint of the name instead of the name.

### IN-02: Dead plumbing: `existing_zip`/`existing_sidecar` and `ZipAccept.archive_*` are computed and never used

**File:** `vicmap_acquire/operator_zip.py:86-90`, `:124-127`, `:174`, `:611-619`, `:651`, `:875`
**Issue:** `decide` takes `existing_zip` and `existing_sidecar` and copies them into `ZipAccept`. No production code reads them. `_archive_existing` re-checks the filesystem itself, which is the correct place. `_existing_flags` costs two `lexists` calls per file for no effect. The flags matter only to the differential test, which keeps a dead parameter alive.

This is also the natural hook for the idempotence fix in WR-01.

**Fix:** Either use the flags, for example to detect that the existing artifact's sidecar sha equals the incoming one, or remove them from `decide`, `ZipAccept`, the two call sites and the tests.

### IN-03: `_check_drop_dir` enforces overlap with `artifacts/` only; the runs and reports overlap rules live only in the config loader

**File:** `vicmap_acquire/operator_zip.py:727-753`
**Issue:** The docstring calls this "defence in depth behind `validate_operator_zip_policy`". But `process_drop_folder` takes `drop_dir` and a `ZipIntakePolicy`, and the policy carries no `run_root` or `report_root`. Phase 9 reuses `process_drop_folder` as a library call. If its caller builds the `drop_dir` another way, the guard against deleting files inside `runs/` or `reports/` is absent, even though this function is the one that unlinks.

**Fix:** Add `protected_dirs: tuple[Path, ...]` to `ZipIntakePolicy`, or pass them to `process_drop_folder`, and apply the same overlap test to all of them. Alternatively, state in the docstring that the caller must have loaded `drop_dir` through `load_operator_zip_config`.

---

_Reviewed: 2026-11-18_
_Reviewer: Claude (gsd-code-reviewer)_
_Depth: standard_
