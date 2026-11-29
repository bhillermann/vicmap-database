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
  warning: 0
  info: 6
  total: 6
status: clean
---

# Phase 8: Code Review Report (iteration 3, final)

**Reviewed:** 2026-11-18
**Depth:** standard
**Files Reviewed:** 15
**Status:** issues_found (Info only)

## Summary

I read the diffs of 3a54a65 and f5465af in full, re-read `_archive_existing`, `_restore_archived`, `_ingest_accepted`, `_remove_drop_file`, `process_drop_folder` and `_DropFolderRenderer`, and re-checked 753ce29, 650c086 and a9de5ec against the current code. I ran the offline suite: `Ran 1380 tests ... OK`. No CLI was run. No mailbox or database was touched.

No Critical and no Warning findings remain. Both iteration-2 fixes are correct, and I found no regression in any of the five fixes.

**3a54a65 (restore inside `_archive_existing`).** The placement reasoning is right.
- `archive_dir.mkdir(exist_ok=False)` is the only way into the rename loop. If it fails, including with `EEXIST`, `ArtifactWriteFailed` is raised before any restore call. So a pre-existing `superseded-<ts>` directory that this call did not create is never read from and never `rmdir`ed.
- A caller-side restore would have broken that guarantee. The `ArtifactWriteFailed` from a failed `mkdir` is indistinguishable from the one raised by a failed rename. The fixer's differential result (the caller-side mutant fails the foreign-directory test and `test_d_pre_existing_superseded_name_refuses_and_touches_nothing`) supports this.
- Failure at the first rename (the zip): `_restore_archived` finds nothing archived, skips both names, and `rmdir`s the now-empty directory. The pair is intact. Failure at the second rename (the sidecar): the zip is renamed back first, because `existing` is ordered zip then sidecar and the restore uses the same order. The sidecar was never moved. `rmdir` then removes the empty directory.
- When the restore itself fails, the occupied-name guard and `rmdir`-only-when-empty keep the zip in the directory. Nothing is lost, and the rerun archives the lone zip. This matches the documented crash state.
- `_restore_archived` cannot raise (all filesystem calls are guarded, and `_fsync_directory` swallows `OSError`). `ArtifactWriteFailed() from None` is therefore always the exception that propagates.

**f5465af (kept drop file is a run failure).**
- The branch is guarded by `isinstance(result, ZipIngested)`. `ZipIgnored` has no `drop_file_removed`, and `ZipRefused` takes the other branch.
- `--file` intake sets `drop_file_removed=None`, so it never matches `is False` and `main` exits 0 for a successful `--file` ingest as before.
- Order of output is: success event first, then one failure line, with `run_failed` set before the render. A render fault in the failure line is contained by `_render_failure_safely`.
- The failure line carries only the closed reason, stage, hint and the already validated `order_id`. No path or file name.
- The reason is registered in `_FAILURE_POLICY` and pinned in the vocabulary tests (82).
- `_remove_drop_file` returns `False` for a replaced or modified file as well as an undeletable one. Both leave the file in the drop folder to be re-ingested, so both are correctly a failure.

**Iteration-1 fixes, re-checked.**
- 753ce29: `os.access(W_OK|X_OK)` runs in `_check_drop_dir` before the scandir. The root and sticky-bit gap that remained is now covered by f5465af.
- 650c086: the restore on `os.link` failure is guarded by `archived_existing`, and is unchanged.
- a9de5ec: `emit_ready` ordering, containment of per-file `internal_failure`, and fingerprint-first ordering are unchanged and still correct.

## Info

### IN-01: The drop-folder ignored event echoes operator-chosen file names (carried forward)

**File:** `vicmap_acquire/evidence.py:55-62`, `:717-727`; `vicmap_acquire/operator_zip.py:810-825`
**Issue:** `render_drop_file_name` guarantees the value is not a path, but the allowed set `[A-Za-z0-9_.() -]{1,64}` still lets free-text names such as `Smith family tax 2025 (final).pdf` through. This stretches the "never emit filenames" guidance in 08-PATTERNS. It also applies to directories and other non-regular entries.
**Fix:** Narrow the echo to near-miss order names and render everything else as `unrenderable_name`, or emit a fingerprint of the name.

### IN-02: Dead plumbing: `existing_zip`, `existing_sidecar` and `ZipAccept.archive_*` are never read downstream of `decide` (carried forward)

**File:** `vicmap_acquire/operator_zip.py:86-90`, `:124-127`, `:174`, `:658-666`, `:980-986`
**Issue:** `_ingest_drop_file` still computes the two flags on every file. They matter only to the differential test. The idempotent-skip option, which would have given them a purpose, was deliberately not taken (REVIEW-FIX, iteration 2).
**Fix:** Remove them, or leave a comment that they exist for the differential oracle.

### IN-03: `_check_drop_dir` enforces overlap with `artifacts/` only (carried forward)

**File:** `vicmap_acquire/operator_zip.py:774-807`
**Issue:** `ZipIntakePolicy` carries no `run_root` or `report_root`, so a library caller (Phase 9) that builds `drop_dir` without `load_operator_zip_config` loses the guard against deleting files inside `runs/` or `reports/`.
**Fix:** Add `protected_dirs` to the policy, or document that the caller must load `drop_dir` through the config loader.

### IN-04: A naive clock value is accepted until after the link (carried forward)

**File:** `vicmap_acquire/operator_zip.py:567`, `:626-635`; `vicmap_acquire/download.py:305-316`
**Issue:** `report_directory_name` accepts a naive `datetime`, so `_archive_existing` and the link succeed. `write_provenance_sidecar` then raises `ValueError`, which is not an `ArtifactWriteFailed`. The published zip is left with no sidecar, and the old pair stays archived. The drop file is correctly kept as a per-file `internal_failure`, and a rerun recovers. Production uses an aware clock, so only an injected clock can trigger it.
**Fix:** Validate `supplied_at.tzinfo is not None and supplied_at.utcoffset() is not None` right after `clock()`, before the temp copy.

### IN-05: Pair split between `artifacts/` and `superseded-*` after a failed publish, or a sidecar failure after the link (carried forward, widened)

**File:** `vicmap_acquire/operator_zip.py:398-413`, `:626-635`
**Issue:** Two documented states leave a live zip with no sidecar until a rerun succeeds. (a) A partial restore: the zip is renamed back, the sidecar rename fails. (b) `write_provenance_sidecar` raising `ArtifactWriteFailed` after the link: the new zip is live, the old pair stays archived, and `_restore_archived` is not called, because the new zip is already the live artifact. In both, the drop file is kept and the run exits 1, and a rerun archives the lone zip and re-ingests. The one consumer that reads `artifacts/` between runs is the operator-run `read_mailbox.run_provenance` backfill. It would write an email-sourced sidecar for such a zip if the operator ran it for that order in that window. That needs a deliberate manual action, so this is Info only.
**Fix:** Optional. Document the half-written state, or have `run_provenance` refuse an artifact whose `superseded-*` sibling holds a newer sidecar.

### IN-06: The "kept drop file is a run failure" rule lives only in the CLI renderer, and its hint fits only one cause

**File:** `ingest_zip.py:114-125`; `vicmap_acquire/evidence.py:574-580`
**Issue:** `process_drop_folder` returns `drop_file_removed=False` as data. Only `_DropFolderRenderer` turns it into exit 1. Phase 9's batch calls the same function and must repeat the rule, or a kept file will again exit 0 there. Separately, the hint `remove_the_file_by_hand_or_make_the_drop_folder_writable` fits an undeletable file. It is misleading when `_same_file` returned false because the operator replaced or re-saved the file during the run: removing that file by hand would discard the new content the operator just supplied.
**Fix:** Add a line to the `process_drop_folder` docstring that a `drop_file_removed is False` result is a run failure the caller must surface. Optionally reword the hint to `check_the_drop_folder_file_then_remove_it_or_make_the_folder_writable`.

---

_Reviewed: 2026-11-18_
_Reviewer: Claude (gsd-code-reviewer)_
_Depth: standard_
