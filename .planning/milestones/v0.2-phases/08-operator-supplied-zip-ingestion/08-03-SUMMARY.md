---
phase: 08-operator-supplied-zip-ingestion
plan: 03
subsystem: acquisition
tags: [operator-zip, filesystem-safety, crash-windows, toctou, archive, mutation-testing]

requires:
  - phase: 08-operator-supplied-zip-ingestion
    provides: 08-01's ingest_zip_file (preflight, one scan, decide, copy, re-hash, os.link, sidecar) and the operator_zip sidecar; 08-02's oracle and CLI contract tests
provides:
  - D-137 archive step: an existing zip and/or sidecar is renamed into a fresh artifacts/superseded-<%Y%m%dT%H%M%S%fZ>/ before the link, never overwritten or deleted
  - artifacts/ containment refusal (a source that resolves into artifacts/, including through a symlinked parent)
  - patchable copy seams _copy_and_hash and _sha256_of_path, with a source-read / temp-write failure split (_SourceReadFailed -> zip_source_invalid, _TempWriteFailed -> artifact_write_failed)
  - copy stability check (fstat and lstat identity, size, mtime, byte count) and a zip/ceiling re-check of the stored bytes
  - tests/test_operator_zip.py, 36 tests covering the archive, every RESEARCH crash window, source checks, ceilings and copy stability
affects: [08-04, 08-05, 09-batch-orchestrator]

actuals:
  tokens: 12129
  tasks: 2
  commits: 2

plan_head_before: 16d07cf92fc6057f91493d162e22db2b9e522ea9
plan_head_after: 0a2f14b9321e96c0a413c2521f22fb275dce94cf
commits: 2

tech-stack:
  added: []
  patterns:
    - "Archive before link: whatever exists is renamed into an exclusively created, microsecond-named directory; a collision fails closed and nothing is unlinked"
    - "Every refusal check (stability, re-hash, re-check) runs before the archive, so a refused copy disturbs nothing in artifacts/"
    - "Filesystem faults are injected through seams patched at the call site (os.rename, os.link, os.unlink, write_provenance_sidecar, _copy_and_hash, _sha256_of_path, zip_ceiling_violation), and every case asserts a nothing-lost multiset invariant"

key-files:
  created:
    - tests/test_operator_zip.py
  modified:
    - vicmap_acquire/operator_zip.py
    - tests/test_repository_policy.py

key-decisions:
  - "The stability baseline is a fresh fstat taken just before the copy, not the preflight stat. A source re-saved during the inbox scan is copied as its new bytes, and those bytes are re-checked as a zip and against the ceilings before anything is stored."
  - "An unresolvable source path (OSError or RuntimeError from resolve) counts as inside artifacts/, so containment fails closed."
  - "The archive step re-checks lexists itself at archive time rather than trusting decide's existing flags, so it archives what is actually there when the link is about to happen."

patterns-established:
  - "Nothing-lost invariant: the multiset of (basename, sha256) under artifacts/ before a run is contained in the multiset afterwards, excluding private .vicmap-download-*.part temps"
  - "A 'refused before opened' contract is asserted with an os.open spy filtered to the source path, because the fstat identity check behind lstat/O_NOFOLLOW would otherwise mask their removal"

requirements-completed: []

coverage:
  - id: D1
    description: "An existing pair (both, zip only, sidecar only) is moved byte-identical into exactly one superseded-<microsecond UTC> directory and the new pair committed; archived_existing is true in the event, false with no superseded dir when nothing existed"
    requirement: ZIP-01
    verification:
      - kind: unit
        ref: "tests/test_operator_zip.py#ArchiveExistingPairTest"
        status: pass
    human_judgment: false
  - id: D2
    description: "Every RESEARCH Pattern 3 crash window (occupied superseded name, sidecar rename failure, link FileExistsError, sidecar write failure, temp cleanup failure) leaves artifacts/ whole and the source unchanged, and a rerun with a later clock completes"
    requirement: ZIP-01
    verification:
      - kind: unit
        ref: "tests/test_operator_zip.py#CommitPointCrashWindowTest"
        status: pass
    human_judgment: false
  - id: D3
    description: "Symlink, directory, FIFO (non-blocking), missing, unreadable and artifacts/-contained sources are refused as zip_source_invalid before any scan and before the source is opened"
    requirement: ZIP-04
    verification:
      - kind: unit
        ref: "tests/test_operator_zip.py#SourceChecksTest"
        status: pass
    human_judgment: false
  - id: D4
    description: "Not-a-zip and over-ceiling sources are refused before any scan; each value exactly at its ceiling is accepted"
    requirement: ZIP-04
    verification:
      - kind: unit
        ref: "tests/test_operator_zip.py#CeilingsPreflightTest"
        status: pass
    human_judgment: false
  - id: D5
    description: "A source changing during the copy, a re-hash mismatch, a copy failing the ceiling re-check, a source read fault and a temp write fault each refuse with nothing committed; every os.link links a temp inside artifacts/, never the source"
    requirement: ZIP-04
    verification:
      - kind: unit
        ref: "tests/test_operator_zip.py#CopyStabilityTest"
        status: pass
    human_judgment: false
  - id: D6
    description: "A file under artifacts/superseded-<name>/ is git-ignored"
    requirement: ZIP-01
    verification:
      - kind: unit
        ref: "tests/test_repository_policy.py#RepositoryIgnoreCoverageTest.test_superseded_archive_is_ignored"
        status: pass
    human_judgment: false

duration: 11min
completed: 2026-11-10
status: complete
---

# Phase 8 Plan 03: Archive, Containment and Copy-Stability Summary

**An existing artifact pair is now renamed into a fresh `artifacts/superseded-<microsecond UTC>/` before the link. Sources that are not regular files, or that resolve into artifacts/, are refused before any scan. Only a stable copy that has been re-hashed and re-checked as a zip within the ceilings is ever committed. All 8 planned mutants (mA to mH) were measured as caught.**

## Performance

- **Duration:** about 11 min (2026-11-10T17:44+11:00 to 17:55+11:00)
- **Tasks:** 2 of 2
- **Files:** 1 created, 2 modified (+1120 / -23 lines)

## Accomplishments

- **D-137 archive.** `_archive_existing(artifacts_dir, order_id, supplied_at)` collects whichever of `Order_<ID>.zip` and its sidecar `lexists`. It creates `superseded-{report_directory_name(supplied_at)}` with `mkdir(exist_ok=False)`, then renames the zip and then the sidecar into it. It fsyncs both directories. Any failure raises `ArtifactWriteFailed`, which becomes `artifact_write_failed`. `ZipIngested.archived_existing` now reflects a real archive.
- **Containment (Pitfall 2).** A source whose resolved path equals artifacts/ or lies under it is refused as `zip_source_invalid`. This covers the live artifact, a file under `superseded-x/`, and a path through a symlinked parent. The check runs before `os.open`.
- **Copy seams and the failure split.** `_copy_and_hash(source_file, temp_file)` returns the hex digest and the byte count. A read error raises `_SourceReadFailed` (refused as `zip_source_invalid`). A write, flush or fsync error raises `_TempWriteFailed` (refused as `artifact_write_failed`). `_sha256_of_path` replaces 08-01's `_hash_file`.
- **Stability, re-hash and re-check (Pitfall 6).** After the copy:
  - The open fd must still match the pre-copy fstat on dev, inode, size and mtime_ns.
  - `lstat(source)` must still be that regular file.
  - The byte count must equal the size.
  - The temp's re-read SHA-256 must equal the in-flight digest.
  - The temp must open as a zip and pass `zip_ceiling_violation` with `archive_bytes` set to the copied count.

  All of these run before the archive, so a refused copy disturbs nothing.
- **Temp cleanup.** It now goes through `os.unlink`, the seam crash case (h) patches. The comment notes that this temp is the only name the module ever removes.

## Task Commits

1. **Task 1: archive an existing pair and the crash-window tests**: `121aaeb` (feat)
2. **Task 2: source, ceiling and copy-stability checks**: `0a2f14b` (feat)

## Files Created/Modified

- `vicmap_acquire/operator_zip.py`: `_archive_existing`, `_SourceReadFailed`, `_TempWriteFailed`, `_copy_and_hash`, `_sha256_of_path`, `_inside_artifacts`, `_source_stable`, `_recheck_copy`, and the reordered tail of `ingest_zip_file`. It now imports `report_directory_name` (from report.py, whose own imports are only evidence and inventory) and `PROVENANCE_SIDECAR_SUFFIX`.
- `tests/test_operator_zip.py` (new, 36 tests):
  - helpers: `_clean_expired_result`, `_policy`, `_snapshot`, `_assert_nothing_lost`, `_advancing_clock`;
  - classes: ArchiveExistingPairTest (5), CommitPointCrashWindowTest (6), SourceChecksTest (10), CeilingsPreflightTest (9), CopyStabilityTest (7).
- `tests/test_repository_policy.py`: `RepositoryIgnoreCoverageTest.test_superseded_archive_is_ignored`, which runs `git check-ignore` on a nested probe that is created and removed at the repository root, never inside the real artifacts/.

## Crash-Window Results (RESEARCH Pattern 3, all measured)

Every case asserts nothing lost under artifacts/ and the `--file` source byte-identical.

| Case | Injection | Measured outcome | Rerun |
|---|---|---|---|
| d | `superseded-20261110T000000000000Z` pre-created (empty) | `artifact_write_failed`; old pair untouched at top level; snapshot identical; no temp | n/a |
| d' | the same name pre-created holding a same-named zip and sidecar | `artifact_write_failed`; snapshot identical (rename never ran over the earlier archive) | n/a |
| e | `os.rename` fails on its 2nd call | `artifact_write_failed`; zip in superseded-...000000Z, old sidecar still top level, no top-level zip, no temp | later clock: ZipIngested, orphan sidecar moved into superseded-...000001Z, complete pair |
| f | `os.link` raises FileExistsError | `artifact_write_failed`; archived pair in superseded dir, no top-level zip or sidecar, no temp | later clock: ZipIngested, complete pair |
| g | `write_provenance_sidecar` raises ArtifactWriteFailed | `artifact_write_failed`; new zip at top level (source digest), no sidecar, no temp | later clock: orphan zip archived to superseded-...000001Z, complete pair |
| h | `os.unlink` raises for `.vicmap-download-` names | ZipIngested with a complete pair; leftovers match `.vicmap-download-*.part` and `git check-ignore` reports them ignored | n/a |

## Mutant Results (measured in a scratch clone, never committed)

Each mutant was applied to a `git clone --local` copy under the session scratchpad. It ran against `tests.test_operator_zip`, `tests.test_operator_zip_cli` and `tests.test_operator_zip_differential` (62 tests). The clone's file was restored afterwards, and `git status --porcelain` in the real tree was clean of mutants. **Caught: 8 of 8 planned (plus 2 of 2 diagnostic splits).**

| Mutant | Change | Result | Red tests (count and names) |
|---|---|---|---|
| mA | skip `_archive_existing` (archived_existing = False) | CAUGHT | 10: ArchiveExistingPair (existing pair, zip only, sidecar only, two ingests), CrashWindow e, f, g, h, CopyStability link spy, SourceChecks open-flags (both trip on link FileExistsError) |
| mB | each rename replaced with `os.unlink(path)` | CAUGHT | 8: ArchiveExistingPair x4, CrashWindow e, f, g, h |
| mC | `mkdir(exist_ok=True)` | CAUGHT | 2: CrashWindow d (pre-existing), d' (occupied, never renamed over) |
| mD | drop O_NOFOLLOW and the lstat S_ISREG check | CAUGHT | 4: SourceChecks directory, FIFO, symlink, open-flags |
| mE | drop the containment check | CAUGHT | 3: SourceChecks existing artifact, superseded-x source, symlinked parent |
| mF | drop the stability check | CAUGHT | 2: CopyStability source growing, source replaced |
| mG | drop the re-hash comparison | CAUGHT | 1: CopyStability re-hash mismatch |
| mH | drop the copy re-check | CAUGHT | 1: CopyStability ceiling re-check |
| mD1 (diagnostic) | drop O_NOFOLLOW only | CAUGHT | 1: SourceChecks open-flags |
| mD2 (diagnostic) | drop the lstat S_ISREG check only | CAUGHT | 3: SourceChecks directory, FIFO, symlink |

Before the extra case d' was added, mC turned only the plain d test red (1). The occupied-directory case is what shows the real harm: `rename` silently replaces an existing name on POSIX.

**mD needs care in how it is read.** With lstat and O_NOFOLLOW removed, the fstat identity check still refuses a symlink, a directory and a FIFO. The mutant changes when the refusal happens, not whether it happens. The tests catch it through an `os.open` spy filtered to the source path, which asserts these sources are refused before they are ever opened, and through a flags assertion on the one open of a regular source.

## Verification

- Task 1 verify (`nix develop path:. -c python -m unittest tests.test_operator_zip tests.test_repository_policy tests.test_operator_zip_cli -v`): 35 tests, OK. The output names ArchiveExistingPairTest, CommitPointCrashWindowTest and test_superseded_archive_is_ignored. That count is at the Task 1 commit, which had 11 tests in test_operator_zip.
- Task 2 verify (`nix develop path:. -c python -m unittest tests.test_operator_zip tests.test_operator_zip_cli tests.test_operator_zip_differential -v`): 62 tests, OK, 0 skipped. The output names SourceChecksTest, CeilingsPreflightTest and CopyStabilityTest.
- Acceptance greps on operator_zip.py: `def _archive_existing(` 1, `def _copy_and_hash(` 1, `def _sha256_of_path(` 1, `class _SourceReadFailed` 1, `class _TempWriteFailed` 1.
- Full suite (`nix develop path:. -c python -m unittest discover -s tests -p 'test_*.py'`): **1313 tests, OK, 0 skipped**. That is 1276 at the plan base plus 37 new: 36 in test_operator_zip and 1 in test_repository_policy.
- TDD RED evidence, from the scratch clone:
  - Task 1's 10 tests against the 16d07cf code: 8 red (5 failures, 3 errors).
  - Task 2's tests against the Task 1 code: 10 red. The 7 CopyStabilityTest errors are AttributeError on the missing `_copy_and_hash` seam; the 3 containment cases failed.
- Real artifacts/ tree: all four file SHA-256s and their mtimes are unchanged before and after. Only the artifacts/ directory's own mtime moved, from 17:41:43 to 17:54:57. The cause is the pre-existing `test_root_level_output_root_is_ignored`, which creates and removes a `probe-*.zip` there during every full-suite run; the old value matches 08-02's suite run. No test in this plan references the repository's artifacts/.

## Decisions Made

See key-decisions in the frontmatter: the pre-copy stability baseline, fail-closed resolution, and the archive step re-checking lexists. In addition:
- **Requirements.** As instructed, ZIP-01 and ZIP-04 are not marked complete; Plan 08-05 closes the phase.

## Deviations from Plan

**1. [Coverage] Added crash case d' (occupied superseded name)**
- **Found during:** Task 1 (mutant mC measurement)
- **Issue:** mC was caught by only one test, and that test's pre-created directory was empty, so it showed no data loss.
- **Fix:** A second d case pre-creates the same name holding a same-named zip and sidecar. With mC, `os.rename` silently replaces them. The case now asserts the snapshot is identical.
- **Files modified:** tests/test_operator_zip.py
- **Commit:** 121aaeb

**2. [Coverage] Added an os.open spy and an open-flags test to SourceChecksTest**
- **Found during:** Task 2 (designing for mD)
- **Issue:** The fstat identity backstop refuses symlinks, directories and FIFOs even when lstat and O_NOFOLLOW are removed, so result-only assertions could not detect mD. That would contradict the plan's statement that "a FIFO is refused without ever being opened".
- **Fix:** Refusal tests assert no `os.open` call on the source path, and a new test asserts O_NOFOLLOW and O_NONBLOCK and no write flag on the one open of a regular source.
- **Files modified:** tests/test_operator_zip.py
- **Commit:** 0a2f14b

**3. [Coverage] Extra edges beyond the behavior block.** These are additions; no planned assertion was relaxed:
- two ingests one microsecond apart (Pitfall 7);
- reruns after crash case f;
- inclusive accepts for the member-size and total ceilings;
- extra pure-ceiling edges: archive bytes + 1, count + 1, member + 1, ratio just over;
- the FIFO test runs in a daemon thread with a releaser, so a regression fails rather than hangs the suite.

**Total deviations:** 3, all test-side coverage. **Impact on plan:** none on scope or production behavior beyond the plan.

## TDD Gate Compliance

The plan is `type: execute` with `tdd="true"` tasks. In this sequential run, production code and tests were committed together per task. RED was shown by running each task's new tests against the previous code in the scratch clone (counts under Verification), and mutation (8 of 8 caught) showed the tests can fail.

## Issues Encountered

- The commit-msg hook rejected the first Task 2 subject at 73 characters. It was shortened to 71 and recommitted without `--no-verify`.
- The full suite's pre-existing live tests print `database_identity` lines (host, port, role; no credentials). This plan adds no database code and never connects.

## Known Stubs

None.

## Threat Flags

None. The plan narrows file access: it adds a containment refusal and a rename-only archive inside artifacts/. It adds no endpoint, credential use or database path. T-08-12 to T-08-17 are mitigated as registered, each with its measured mutant.

## Self-Check: PASSED

- FOUND: tests/test_operator_zip.py, vicmap_acquire/operator_zip.py, tests/test_repository_policy.py
- FOUND: 121aaeb, 0a2f14b (both ancestors of HEAD)
