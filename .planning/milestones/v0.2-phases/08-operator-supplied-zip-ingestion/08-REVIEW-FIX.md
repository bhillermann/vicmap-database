---
phase: 08-operator-supplied-zip-ingestion
fixed_at: 2026-11-18T00:00:00Z
review_path: .planning/phases/08-operator-supplied-zip-ingestion/08-REVIEW.md
iteration: 2
findings_in_scope: 2
fixed: 2
skipped: 0
status: all_fixed
---

# Phase 8: Code Review Fix Report

**Fixed at:** 2026-11-18
**Source review:** .planning/phases/08-operator-supplied-zip-ingestion/08-REVIEW.md
**Iteration:** 2

**Summary:**
- Findings in scope: 2 (WR-01, WR-02; Info findings IN-01 to IN-05 are out of scope for `critical_warning`)
- Fixed: 2
- Skipped: 0

## Fixed Issues

### WR-01: A partial archive failure strips the active artifact with no restore

**Files modified:** `vicmap_acquire/operator_zip.py`, `tests/test_operator_zip.py`
**Commit:** 3a54a65
**Applied fix:**
- A failed rename in `_archive_existing` now calls `_restore_archived` (best effort, never raises) before `ArtifactWriteFailed` is raised. A failed sidecar rename therefore puts the zip back, and an empty `superseded-*` directory left by a failed first rename is removed.
- **Deviation from the suggested placement.** The call is inside `_archive_existing`'s rename loop, not in the caller's `except ArtifactWriteFailed` branch. REVIEW.md offered both ("roll back inside `_archive_existing`, or restore from the caller"), but the caller-side call is unsafe. `_archive_existing` also raises `ArtifactWriteFailed` when its own `mkdir` fails because the superseded name already exists, i.e. a directory this call did not create. A caller-side restore would then pull files out of that older archive back to the live names, and would `rmdir` an empty directory it does not own. The reviewer's claim that "the directory is created with `mkdir(exist_ok=False)`, so the restore can only touch a directory this call made" holds only on the paths after a successful `mkdir`. Calling restore only after our own successful `mkdir` closes that.
- `test_e_sidecar_rename_fails_after_zip_moved_then_rerun_completes` asserted the old broken state (zip left in `superseded-*`, no zip at its name). It is replaced by `test_e_sidecar_rename_fails_after_zip_moved_restores_the_zip_then_rerun_completes`, which asserts the original pair is back at its names, no `superseded-*`, an unchanged snapshot, and that a rerun then archives and ingests normally.
- New tests: first rename fails (pair intact, no empty directory); restore itself fails after a partial archive (zip stays archived, directory kept, nothing lost, rerun completes); an older archive directory already holding a sidecar is never pulled from.

**Differential check (3 mutants, `CommitPointCrashWindowTest`, 14 tests):**
- Fix reverted (no restore): 2 tests fail (1 FAIL, 1 ERROR): the sidecar-rename test and the first-rename test.
- Restore called from the caller's `except` branch instead (the placement originally suggested): 2 tests fail (1 FAIL, 1 ERROR): the new foreign-archive-directory test and the existing `test_d_pre_existing_superseded_name_refuses_and_touches_nothing`, which shows an empty directory this call did not create being removed.
- With the fix as committed, all 14 pass.

**Status:** fixed: requires human verification (a rollback-semantics change). Read the `_archive_existing` diff.

### WR-02: An undeletable drop file that `os.access` cannot detect is re-ingested on every run, with exit 0

**Files modified:** `ingest_zip.py`, `vicmap_acquire/evidence.py`, `tests/test_evidence.py`, `tests/test_operator_zip_cli.py`
**Commit:** f5465af
**Applied fix:**
- `_DropFolderRenderer` now treats a `ZipIngested` result with `drop_file_removed is False` as a run failure. The success event for that file is still printed first, then one failure line, then the run exits 1 after every other file has been processed (D-146). The check is guarded by `isinstance(result, ZipIngested)`, because ignored-entry results have no `drop_file_removed`.
- New closed reason `zip_drop_file_not_removed` under `zip_intake`, hint `remove_the_file_by_hand_or_make_the_drop_folder_writable`. The line carries only the reason, stage, hint and the already validated `order_id`. No path, file name, URL or Graph ID.
- No idempotent skip logic was added and D-137's archive semantics are unchanged: a rerun against an undeletable file still archives and re-ingests, but now exits 1 each time so the operator must act.
- `tests/test_evidence.py` updated deliberately: the reason added to the stage vocabulary dict and the Phase 8 `NEW_REASONS` table (15 becomes 16), and the four totals tests renamed `..._23_stages_and_82_reasons` asserting 82 (was 81).
- `ingest_zip.py` module and class docstrings updated to say that an ingested-but-kept file is a run failure.
- New CLI tests (`os.unlink` raises `PermissionError` for the drop file only; `os.access` is not mocked): one undeletable file gives exit 1, both lines, the file kept with identical bytes, and no file name or drop-folder path in stderr; an undeletable first file does not stop the second from being ingested and deleted, with exactly one failure line; a normally deleted file adds no failure line and exits 0.

**Differential check (`tests/test_operator_zip_cli.py`, 30 tests):**
- Failure line removed (run still failed): the two new undeletable-file tests fail.
- `run_failed = True` removed (line still printed): the same two tests fail.
- `isinstance(result, ZipIngested)` guard removed: 2 existing tests fail (the ignored-entries and four-entry runs, via a rendering fault on ignored results).
- With the fix, all pass.

**Status:** fixed: requires human verification (exit-code semantics).

## Iteration 1 fixes (kept for history)

All three were committed and are in `main`; iteration 2 builds on them.

- **WR-01 (iteration 1), commit 753ce29:** refuse an unwritable drop folder before ingesting (`zip_drop_dir_not_writable`, an `os.access(W_OK|X_OK)` check before the scandir, exit 1; 80 to 81 reasons). Mutant: with the check removed, both new tests (library and CLI) failed. Limitation, now addressed by iteration 2 WR-02: `os.access` cannot see root, sticky-bit, immutable or DrvFs-denied deletes.
- **WR-02 (iteration 1), commit 650c086:** restore the archived pair when `os.link` fails (`_archive_dir_path`, `_restore_archived`, never raises, never renames over an occupied name, `rmdir` only when empty). Mutants: no restore call (4 tests fail), occupied-name guard removed (1 fails), no `rmdir` (2 fail), restore errors raise (2 fail).
- **WR-03 (iteration 1), commit a9de5ec:** keep per-file results when a later file faults (fingerprint computed first; `process_drop_folder` `on_result` delivery in name order; per-file `internal_failure` containment; `_DropFolderRenderer`). Mutants: fingerprint after the link (2 fail), results delivered only at the end (2 fail), no per-file catch (3 fail), `internal_failure` not a run failure (1 fails), renderer lets a render fault escape (1 fails).

## Verification

- **Where it ran:** the fixes and the targeted tests and mutants ran in an isolated git worktree (`workflow.use_worktrees` is not `false`), which was fast-forwarded onto `main` and removed. The full suite was run in the main checkout after the fast-forward, not in the worktree.
- **Full suite (main checkout):** `nix develop path:. -c python -m unittest discover -s tests -p 'test_*.py'` gives `Ran 1380 tests ... OK`, with 0 skipped. Baseline 1374 plus 6 net new tests: WR-01 replaces one test with four (+3), WR-02 adds three (+3).
- No CLI was run against the real mailbox or database. The tests drive `ingest_zip.main` only with fake graphs, temp directories and mocks. No new output carries a path, file name, URL or Graph ID.
- No `--no-verify`. Each commit subject is at most 72 characters, has a body of 3 one-line bullets, and ends with the `Claude-Session` line only.

## Skipped Issues

None.

## Notes for the orchestrator

- This file is not committed, per instructions. Nothing under `.planning/` was committed by the fixer.
- Remaining Info findings IN-01 to IN-05 are untouched. IN-02 (dead `existing_zip`/`existing_sidecar` plumbing) would only gain a purpose under the idempotent-skip option for WR-02, which was deliberately not taken.
- The recovery sentinel and worktree were cleaned up (fast-forward, worktree remove, branch delete, sentinel removed).

---

_Fixed: 2026-11-18_
_Fixer: Claude (gsd-code-fixer)_
_Iteration: 2_
