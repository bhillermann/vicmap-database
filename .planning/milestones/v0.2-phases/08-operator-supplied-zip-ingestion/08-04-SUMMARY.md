---
phase: 08-operator-supplied-zip-ingestion
plan: 04
subsystem: acquisition
tags: [operator-zip, drop-folder, verified-move, config, filesystem-safety, mutation-testing]

requires:
  - phase: 08-operator-supplied-zip-ingestion
    provides: 08-01..08-03's ingest_zip_file (preflight, one scan, decide, stable re-checked copy, D-137 archive, os.link, sidecar), the drop-folder evidence vocabulary, and the oracle and CLI contract tests
provides:
  - optional [operator_zips] drop_dir tolerated by load_config and therefore by every loader; OperatorZipConfig, validate_operator_zip_policy and load_operator_zip_config (D-135, D-152)
  - process_drop_folder(drop_dir, *, inventory_source, policy, clock) -> DropFolderOutcome, the shared ZIP-02 entry point for the CLI and Phase 9's batch
  - verified move (D-136): the dropped file is unlinked last, after os.link and the sidecar, and only if lstat still shows the same st_dev/st_ino/st_size/st_mtime_ns recorded when the copy started
  - ZipIgnored, DropFolderOutcome, OperatorZipRunFailure; internal _preflight and _ingest_accepted shared by both entry points
  - ingest_zip.py --drop-folder in a required mutually exclusive group with --file, and the D-146 exit policy
  - vicmap.toml comment documenting the optional table (no table, no value)
affects: [08-05, 09-batch-orchestrator]

actuals:
  tokens: 20643
  tasks: 2
  commits: 2

plan_head_before: c9208834285e7244f043495bba8316ab0f6cfab8
plan_head_after: ffda601dc769cc3b6431c5bfc17eb4f5c78c0301
commits: 2

tech-stack:
  added: []
  patterns:
    - "Two-phase drop-folder run: local preflight of every candidate, one inventory_source() call only if any passed, then a second preflight per file before decide/ingest"
    - "Delete-last verified move: identity compared against the fstat taken just before the copy; any mismatch or OSError keeps the file and reports drop_file_removed false"
    - "Names come only from os.scandir entries, classified with DirEntry.is_file(follow_symlinks=False); never exists() on a constructed name (DrvFs is case-insensitive)"
    - "Config overlap rule on resolved paths: equal, inside or containing any of artifacts, runs or reports is config_invalid; the loader takes the three directories from the caller so config.py imports nothing new"

key-files:
  created: []
  modified:
    - vicmap_acquire/config.py
    - vicmap_acquire/operator_zip.py
    - ingest_zip.py
    - vicmap.toml
    - tests/test_inventory_config.py
    - tests/test_operator_zip_cli.py
    - tests/test_operator_zip.py

key-decisions:
  - "The identity baseline for the delete is the fstat taken just before the copy (the same baseline 08-03's stability check uses), carried out of _ingest_accepted on the _OpenSource handle as copy_stat."
  - "_ingest_accepted returns a drop-folder ZipIngested with drop_file_removed=False; process_drop_folder replaces it with the real outcome only after the delete attempt, so no path can report a removal that did not happen."
  - "process_drop_folder checks overlap with artifacts/ before lstat, so a drop dir inside artifacts/ is config_invalid even when it does not exist; a missing or non-directory drop dir outside it is zip_drop_dir_unreadable."
  - "Any refusal other than artifact_write_failed leaves the drop-folder exit at 0 (D-146); artifact_write_failed is a filesystem run failure and exits 1 only after every other file was processed."

patterns-established:
  - "A Phase 9 caller passes its existing scan as inventory_source=lambda: result; the library has no Graph dependency"

requirements-completed: []

coverage:
  - id: D1
    description: "[operator_zips] with an absolute drop_dir leaves load_config, load_discovery_config, load_database_config and load_inventory_config results unchanged; load_operator_zip_config returns it; the shipped file has no section and refuses as zip_drop_dir_not_configured (stage configuration)"
    requirement: ZIP-02
    verification:
      - kind: unit
        ref: "tests/test_inventory_config.py#OperatorZipsConfigTest"
        status: pass
    human_judgment: false
  - id: D2
    description: "Relative, dotted, empty-segment, trailing-slash, '/', non-string, extra-key, non-table, symlink, regular-file and every artifacts/runs/reports overlap drop_dir is config_invalid; a sibling and a not-yet-existing directory are accepted; mutant mL measured"
    requirement: ZIP-02
    verification:
      - kind: unit
        ref: "tests/test_inventory_config.py#OperatorZipsConfigTest"
        status: pass
    human_judgment: false
  - id: D3
    description: "CLI four-entry run: exact stdout sequence, one zip_order_downloadable stderr line, only Order_TRC001.zip removed, symlink target unchanged, TRC001 pair with source operator_zip, factory called once; empty and ignore-only folders make no scan; artifact_write_failed exits 1 after processing the rest; argparse modes exit 2"
    requirement: ZIP-02
    verification:
      - kind: unit
        ref: "tests/test_operator_zip_cli.py#DropFolderCliTest"
        status: pass
    human_judgment: false
  - id: D4
    description: "Phase 9 reuse with a prebuilt InventoryResult and no graph; one scan for two files; overlap/symlink/missing/non-directory drop dirs refused untouched; case variants, unsafe names, directories and symlinks ignored and left alone"
    requirement: ZIP-02
    verification:
      - kind: unit
        ref: "tests/test_operator_zip.py#DropFolderLibraryTest"
        status: pass
    human_judgment: false
  - id: D5
    description: "Copy, re-hash, archive, link and sidecar failures keep the dropped file; an unlink failure gives drop_file_removed false with the pair committed; a replaced, appended or re-timestamped file is not deleted; a call-order spy shows the drop-path unlink last"
    requirement: ZIP-04
    verification:
      - kind: unit
        ref: "tests/test_operator_zip.py#VerifiedMoveFailureTest"
        status: pass
    human_judgment: false

duration: 14min
completed: 2026-11-10
status: complete
---

# Phase 8 Plan 04: Drop-Folder Ingestion Summary

**`ingest_zip.py --drop-folder` now processes an optional, absolute `[operator_zips] drop_dir` that can never overlap artifacts/, runs/ or reports/. It makes one inbox scan per run, and only when a candidate passed the local checks. Each accepted file is moved by verified copy: it is unlinked last, after the link and the sidecar, and only while it is still the same file. Everything else is listed with a closed reason and left alone. Phase 9 calls the same `process_drop_folder` with its own scan. All 4 planned mutants (mI to mL) were measured as caught.**

## Performance

- **Duration:** about 14 min (2026-11-10, about 17:58 to 18:12 +11:00)
- **Tasks:** 2 of 2
- **Files:** 7 modified (+1619 / -155 lines)

## Accomplishments

- **Config (D-135, D-152).** `load_config` now tolerates `_OPTIONAL_SECTIONS = {"inventory", "operator_zips"}`, so every loader accepts the new section and returns an unchanged config.
  - `load_operator_zip_config(path, *, artifacts_dir, run_root, report_root)` calls `load_config` first. A missing section gives `zip_drop_dir_not_configured`. The section must be a table with exactly `drop_dir`. The value is a strict string that starts with `/` and has no empty, `.` or `..` segment.
  - `validate_operator_zip_policy` requires an absolute `Path` that is not a symlink and is a directory if it exists. After `resolve()` it must not equal, sit inside or contain any of the three directories.
  - config.py gained no import, so `_INVENTORY_PATHS` in test_run_baseline still holds.
- **Library (D-136, D-138).**
  - `ingest_zip_file` is split into `_preflight` (which returns an `_OpenSource` holding the fd, stream and fstat, or a `ZipRefused`) and `_ingest_accepted`. Its observable behaviour is unchanged: all 62 tests from 08-01 to 08-03 stayed green.
  - `process_drop_folder` runs in this order: defence-in-depth checks on the drop dir, sorted `os.scandir`, classification, Phase A preflight, at most one `inventory_source()`, then per file a second preflight, decide, ingest and the verified delete.
  - Results come back in entry-name order inside `DropFolderOutcome`, which also gives the counts and the summary event.
- **CLI (D-146).** `--file` and `--drop-folder` are a required mutually exclusive group. `--file` without `--order`, and `--order` with `--drop-folder`, are usage errors. Results are rendered in order (successes on stdout, refusals on stderr), followed by the summary. The run exits 1 only when a file was refused as `artifact_write_failed`, or on an `OperatorZipRunFailure` or another run failure.
- **vicmap.toml.** A comment block after the last `[inventory]` key documents the optional table. It has no table header, no assignment and no bracketed table name, and the single-occurrence anchors still hold.

## Task Commits

1. **Task 1: drop-folder slice (config, process_drop_folder, --drop-folder, tests)**: `16aa37e` (feat)
2. **Task 2: drop_dir matrix, verified-move failures, Phase 9 reuse, toml comment**: `ffda601` (test)

## Mutant Results (measured in a scratch clone, never committed)

Each mutant was applied to a `git clone --local` copy under the session scratchpad, holding the final test files. It ran against `tests.test_operator_zip`, `tests.test_operator_zip_cli`, `tests.test_operator_zip_differential` and `tests.test_inventory_config` through `nix develop`. The unmutated baseline was OK. After each run the clone's source was restored with `git checkout`, and the real tree's `git status --porcelain` showed only the intended Task 2 edits, with no mutant. **Caught: 4 of 4.**

| Mutant | Change | Result | Red tests |
|---|---|---|---|
| mI | `os.unlink(source)` before the sidecar write (drop folder) | CAUGHT (4 failures, 3 errors) | 7: VerifiedMove unlink-last spy, unlink failure, mtime changed, sidecar failure keeps file; DropFolderLibrary Phase 9 reuse; DropFolderCli four-entry run, artifact_write_failed run |
| mJ | skip the identity re-check before the unlink | CAUGHT (3 failures) | 3: VerifiedMove replaced after copy, modified in place, mtime changed |
| mK | `entry.is_file(follow_symlinks=True)` | CAUGHT (2 failures) | 2: DropFolderLibrary symlink never followed; DropFolderCli four-entry run |
| mL | remove the overlap check from `validate_operator_zip_policy` | CAUGHT (18 subtest failures in 3 tests) | OperatorZipsConfigTest: overlap matrix (all 14 subtests: 7 paths x absent/created), parent-link into artifacts, direct-construction bypass (artifacts, inside runs, containing all three) |

## Verification

- Task 1 verify (`nix develop path:. -c python -m unittest tests.test_inventory_config tests.test_operator_zip_cli tests.test_operator_zip tests.test_operator_zip_differential tests.test_discovery_config tests.test_run_baseline -v`): 169 tests, OK. DropFolderCliTest and OperatorZipsConfigTest are named in the output. That count is at the Task 1 commit.
- Task 2 verify (`nix develop path:. -c python -m unittest tests.test_inventory_config tests.test_operator_zip tests.test_operator_zip_cli tests.test_operator_zip_differential tests.test_origin_config tests.test_discovery_config -v`): 166 tests, OK, 0 skipped. DropFolderLibraryTest, VerifiedMoveFailureTest, OperatorZipsConfigTest and DropFolderCliTest are all named.
- Acceptance checks:
  - `grep -c 'def process_drop_folder('` is 1, and `grep -c 'def load_operator_zip_config('` is 1.
  - `nix develop path:. -c python ingest_zip.py --help` exits 0 and lists `--drop-folder`.
  - The tomllib sections are `['database', 'discovery', 'download', 'extraction', 'inventory', 'mailbox']`.
  - `grep -c operator_zips vicmap.toml` is 1, and the same grep filtered with `grep -vc '^#'` is 0.
- Full suite (`nix develop path:. -c python -m unittest discover -s tests -p 'test_*.py'`): **1357 tests, OK, 0 skipped**. That is 1313 at the plan base plus 44 new: 14 in OperatorZipsConfigTest, 7 in DropFolderCliTest, 13 in DropFolderLibraryTest and 10 in VerifiedMoveFailureTest.
- TDD RED evidence: Task 1's new tests were run against c920883 in a scratch clone. test_inventory_config failed to import (`OperatorZipConfig` missing, 1 module error), and 6 of the 7 DropFolderCliTest tests errored. The seventh, the argparse mode test, already passes on the old parser, because it rejected the unknown `--drop-folder` with exit 2 too. Task 2's tests verify behaviour that Task 1 already built. Their ability to fail is shown by the mutants above.
- Real artifacts/: all four file SHA-256s, sizes and mtimes are identical before and after:
  - artifacts/Order_OK0VUZ.provenance.json, 39cf3718...;
  - artifacts/Order_OK0VUZ.zip, e87d1392...;
  - artifacts/regression/OK0VUZ-20260909/Order_OK0VUZ.provenance.json, 01947538...;
  - artifacts/regression/OK0VUZ-20260909/Order_OK0VUZ.zip, 6a786809....

  Only the artifacts/ directory's own mtime moved, from 17:54:57 to 18:09:39, along with the repository root's. The cause is the pre-existing `test_root_level_output_root_is_ignored` probe during the full-suite run, the same effect 08-03 recorded. No test in this plan references the repository's artifacts/, runs/ or reports/, and every drop folder is a temporary directory.

## Decisions Made

See key-decisions in the frontmatter. In addition:
- **Requirements.** As instructed, ZIP-02, ZIP-03 and ZIP-04 are not marked complete in REQUIREMENTS.md. Plan 08-05 closes the phase.
- **Residual window (documented in code).** POSIX has no "unlink only if inode N" call. A replacement landing in the instant between the identity lstat and the unlink cannot be excluded. It would require the operator to re-save the file at that instant, and every replacement before the check is caught (mJ).

## Deviations from Plan

**1. [Rule 2 - Fail closed] ValueError mapped to config_invalid in the operator_zips loader**
- **Found during:** Task 1
- **Issue:** A drop_dir string with an embedded NUL makes `Path.resolve()`/`is_symlink()` raise `ValueError`, which the shared loader exception tail does not catch. It would surface as internal_failure rather than config_invalid.
- **Fix:** `validate_operator_zip_policy` maps OSError, RuntimeError, ValueError and TypeError from the path probes to config_invalid, and `load_operator_zip_config`'s tail also catches ValueError. The other loaders are unchanged.
- **Files modified:** vicmap_acquire/config.py
- **Commit:** 16aa37e

**2. [Coverage] Extra cases beyond the behavior blocks.** These are additions; no planned assertion was relaxed.
- Config:
  - `""`, a leading space, `<real dir>/` and `<real dir>/.`;
  - a list value, a missing key and an empty table;
  - every overlap both with the three directories absent and created, plus `reports/x`;
  - a drop dir resolving into artifacts/ through a symlinked parent;
  - direct construction with a relative Path and with a str;
  - a check that the tracked file holds no `[operator_zips]` and no `drop_dir =`.
- Library:
  - a root that contains artifacts/, and a not-yet-existing dir inside it;
  - a relative drop dir, and an unlistable one (scandir PermissionError);
  - a non-ASCII name and a 65-character name;
  - name-order results that mix not-in-inbox and not-a-zip refusals;
  - a locally refused-only folder makes no scan;
  - a file overwritten during the scan is re-preflighted and kept.
- Verified move: a file appended in place and a file with only its mtime changed are not deleted.
- CLI: `--order` alone is a usage error.

**Total deviations:** 2 (1 fail-closed hardening, 1 coverage). **Impact on plan:** none on scope.

## TDD Gate Compliance

The plan is `type: execute` with `tdd="true"` tasks, run sequentially. Production code and tests were committed together per task. RED for Task 1 was shown against the plan base in a scratch clone (counts above). Task 2's tests are verification-after-build, and their failing power was measured by mutants mI to mL (4 of 4 caught).

## Issues Encountered

- Two of the new library tests had test-side bugs on their first run, and both were fixed before the commit. One expected the wrong sort order (`O` sorts before `o`). The other used a malformed empty-snapshot assertion.
- The full suite's pre-existing live tests print `database_identity` lines (host, port, role; no credentials). This plan adds no database code and never connects.

## Known Stubs

None.

## Threat Flags

None beyond the registered model. The plan's one new destructive action, deleting a dropped file, is T-08-19. It is mitigated by delete-last ordering and the identity re-check, with mI and mJ measured. Overlap (T-08-18, mL), symlinks (T-08-20, mK), name rendering (T-08-21) and case-insensitive lookups (T-08-22) are mitigated as registered. No endpoint, credential use or database path was added.

## Self-Check: PASSED

- FOUND: vicmap_acquire/config.py, vicmap_acquire/operator_zip.py, ingest_zip.py, vicmap.toml, tests/test_inventory_config.py, tests/test_operator_zip_cli.py, tests/test_operator_zip.py
- FOUND: 16aa37e, ffda601 (both ancestors of HEAD)
