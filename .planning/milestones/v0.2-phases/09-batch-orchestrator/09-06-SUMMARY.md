---
phase: 09-batch-orchestrator
plan: 06
subsystem: batch
tags: [batch, recognition, d-160, d-180, cleanup, d-167, d-168, disk-space, d-165, d-166, config, mutants]
status: complete

requires:
  - phase: 09-batch-orchestrator
    plan: 01
    provides: batch_plan.LocalZip, LocalZipState.OK, RecognitionProof, StepFailure; ReasonCode.DB_AUDIT_READ_FAILED and BATCH_CLEANUP_FAILED
  - phase: 05.1-publish-resume
    provides: publish.PublicationVerdict, PublicationClassification, PublicationSuperseded, PublicationAmbiguous (D-86)
  - phase: 03-validated-postgis-staging
    provides: manifest.read_manifest (digest-verified) and manifest_digest
  - phase: 02-safe-geospatial-discovery
    provides: extraction.verify_artifact, discover_order.run_discovery, the .tmp-<ts> naming (D-25)
provides:
  - "vicmap_acquire/batch_local.py: recognise_published, KEEP_NAMES, CleanupRefused, clean_run_directory, LeftoverRunDirectory, leftover_run_directories, free_bytes, download_space_ok, unpack_space_ok"
  - "vicmap_acquire/config.py: \"batch\" in _OPTIONAL_SECTIONS, _BATCH_KEYS, BatchConfig, load_batch_config"
  - "vicmap.toml: [batch] free_space_multiple = 5"
affects: [09-08, 09-09, 09-10, 09-11]

actuals:
  tokens: 15582
  tasks: 3
  commits: 3

plan_head_before: 8cd3f01f554c6a80ac79b87b170bdc7579e630e7
plan_head_after: 60c6cf610b77400d8e25814c82959e97b8f16062
commits: 3

tech-stack:
  added: []
  patterns:
    - "Recognition maps only PublicationSuperseded/PublicationAmbiguous to 'not recognised'; every other classify or owners exception becomes StepFailure(db_audit_read_failed) from None"
    - "Run directories are read only when the name fullmatches [0-9]{8}T[0-9]{6}Z and lstat shows a real directory; newest first"
    - "Cleanup validates names before any filesystem call, lstat-refuses symlinked order/run dirs, unlinks links as links and rmtrees only real child directories"
    - "Byte counts are summed lstat sizes, directories included, never following a link (du -sb apparent size)"
    - "Disk checks take an injected disk_usage and measure the nearest existing ancestor (lexists, so a dangling link counts as existing)"

key-files:
  created:
    - vicmap_acquire/batch_local.py
    - tests/test_batch_local.py
  modified:
    - vicmap_acquire/config.py
    - vicmap.toml
    - tests/test_inventory_config.py

key-decisions:
  - "recognise_published re-hashes the zip once, before any run directory is read; a mismatch or a missing zip returns None without calling classify"
  - "A newer run whose classify raises a read error fails the order even when an older run would be RESUME: a read error is never masked by falling through to an older run"
  - "classify returning something that is not a PublicationClassification, or owners returning a non-Mapping, raises StepFailure(internal_failure): a caller bug, distinct from a database read failure"
  - "A symlinked order directory has no runs for recognition and is refused by cleanup; leftovers skip it"
  - "leftover_run_directories lists a .tmp-* directory only when its suffix is a run timestamp, and an order directory only when its name is letters and digits; byte_count is the whole directory's lstat-walked size"
  - "clean_run_directory's return value counts directories' own lstat sizes as well as files and links"
  - "load_batch_config requires the [batch] section (missing is config_invalid); the other loaders merely tolerate it"

patterns-established:
  - "Recognition tests build real run directories once per class with run_discovery on a fixture copy, copy the tree per test, and corrupt copies with dataclasses.replace + write_manifest so the digest stays valid"
  - "Expected digests and targets come from the manifest file's bytes (sha256 minus the trailing newline, json.loads), never from manifest.py"
  - "Cleanup oracle: os.walk(followlinks=False) lstat sum, and a whole-scratch (size, mtime_ns, content or link target) snapshot for every refusal"

requirements-completed: [BATCH-05, BATCH-06, OPS-02]

coverage:
  - id: D1
    description: "Tracer: on a real run directory from run_discovery and a LocalZip matching its provenance, recognise_published with classify RESUME and owners naming the order returns RecognitionProof(run_ts, manifest_digest, targets); classify got (R.name, digest, targets), owners got targets, and the tree is unchanged"
    requirement: OPS-02
    verification:
      - kind: integration
        ref: "tests/test_batch_local.py#RecognitionTracerTest"
        status: pass
    human_judgment: false
  - id: D2
    description: "Every weaker case returns None (digest mismatch, sha/size/fingerprint/order/timestamp mismatch, zip re-hash failure, superseded, ambiguous, non-RESUME verdicts, foreign or missing owner, no run directory, .tmp-*/files/symlinks/non-timestamp names never read), and newest-first fallback to an older RESUME run"
    requirement: OPS-02
    verification:
      - kind: unit
        ref: "tests/test_batch_local.py#RecognitionRefusalTest"
        status: pass
    human_judgment: false
  - id: D3
    description: "Any other classify or owners exception raises StepFailure(db_audit_read_failed, status failed) with no chained cause; KeyboardInterrupt is not converted"
    requirement: OPS-02
    verification:
      - kind: unit
        ref: "tests/test_batch_local.py#RecognitionFailureTest"
        status: pass
    human_judgment: false
  - id: D4
    description: "clean_run_directory leaves exactly the three proof files plus db_load_*.stderr, returns the oracle byte count, and refuses malformed names (before any lstat/scandir), symlinked or missing order/run dirs; inner symlinks are unlinked and outside sentinels survive; siblings, .tmp-* and artifacts are untouched"
    requirement: BATCH-06
    verification:
      - kind: unit
        ref: "tests/test_batch_local.py#CleanupTest"
        status: pass
    human_judgment: false
  - id: D5
    description: "leftover_run_directories lists uncleaned runs and .tmp-<ts> directories with os.walk lstat sizes, skips cleaned runs, .batch.lock, stray files and symlinked order dirs, and writes nothing"
    requirement: BATCH-06
    verification:
      - kind: unit
        ref: "tests/test_batch_local.py#LeftoversTest"
        status: pass
    human_judgment: false
  - id: D6
    description: "download_space_ok and unpack_space_ok are inclusive at the boundary, use free_space_multiple times the real size, measure the nearest existing ancestor and refuse non-positive or bool sizes; [batch] free_space_multiple = 5 ships and every loader is unchanged with and without it"
    requirement: BATCH-05
    verification:
      - kind: unit
        ref: "tests/test_batch_local.py#DiskCheckTest"
        status: pass
      - kind: unit
        ref: "tests/test_inventory_config.py#BatchConfigTest"
        status: pass
      - kind: command
        ref: "nix develop path:. -c python -m unittest discover -s tests -p 'test_*.py' (1651 OK, 0 skipped)"
        status: pass
    human_judgment: false

duration: 13min
completed: 2026-11-20
---

# Phase 9 Plan 06: Local Run-Directory State (Recognition, Cleanup, Leftovers, Disk Checks) Summary

**`batch_local.recognise_published` is the D-160 predicate. It recognises an order as already published only when all of the following hold: a digest-verified manifest matches the zip's sidecar values, the zip's bytes re-hash to them, classify returns `RESUME`, and the order owns every target. Every weaker case means "reload from the zip on disk". Every other read error fails the order with `db_audit_read_failed`. `clean_run_directory` deletes the unpacked delivery and keeps the three proof files and the `db_load_*.stderr` logs. It refuses malformed names and symlinked directories before deleting anything. `leftover_run_directories` is a read-only walk for the report. The two free-space checks and `[batch] free_space_multiple = 5` complete the plan. All 51 measured mutants are caught; two of them only after extra tests were added.**

## Performance

- **Duration:** about 13 min
- **Started:** 2026-11-20T10:19:49Z (plan head 8cd3f01)
- **Completed:** 2026-11-20T10:33:10Z
- **Tasks:** 3, in 3 commits
- **Files:** 5 (2 created)

## Accomplishments

- `vicmap_acquire/batch_local.py` (new, 451 lines):
  - `recognise_published(*, run_root, artifacts_dir, order_id, local, classify, owners)`. The signature is the one Plan 09-08 already names. The function works in this order:
    1. validates the order ID and requires `LocalZipState.OK`;
    2. re-hashes `artifacts_dir/Order_<ID>.zip` with `extraction.verify_artifact`;
    3. scans `run_root/<ID>` newest first, reading only real directories with run-timestamp names;
    4. for each run, `read_manifest` must pass and order, timestamp, sha, size and fingerprint must equal the expected values;
    5. calls `classify(R.name, manifest_digest(R), targets)`, then `owners(targets)`.
    It writes nothing (PROHIB-33).
  - `KEEP_NAMES`, `CleanupRefused` (code `batch_cleanup_failed`, no path in its message) and `clean_run_directory(run_root, order_id, run_timestamp) -> int`. A comment records that keeping `db_load_*.stderr` deliberately extends D-167's keep list.
  - `LeftoverRunDirectory(order_id, run_ts, kind, byte_count)` and `leftover_run_directories(run_root)`, sorted by (order, run_ts, kind).
  - `free_bytes`, `download_space_ok(path, max_bytes)` and `unpack_space_ok(run_root, byte_count, multiple)`, each with an injectable `disk_usage`.
  - batch_local.py contains no database driver name (grep count 0). It imports `vicmap_acquire.publish` only for the verdict and exception types.
- `vicmap_acquire/config.py`:
  - `"batch"` added to `_OPTIONAL_SECTIONS`, and `load_config`'s docstring updated;
  - `_BATCH_KEYS`, `BatchConfig` and `load_batch_config(path)`. It calls `load_config` first, then requires exactly `free_space_multiple` as `_bounded_integer(1, 100)`. Its exception tail matches `load_operator_zip_config`.
- `vicmap.toml`: a D-165/D-166 comment and `[batch]` / `free_space_multiple = 5` at the end. These shipped in the same commit as the `_OPTIONAL_SECTIONS` change and the section-list pin.
- The full suite went from 1592 to 1651 tests: OK, 0 skipped. That is 52 new tests in test_batch_local.py and 7 in BatchConfigTest.
- Real `runs/` and `artifacts/`, compared before and after with `find -printf '%p %y %s %T@'`:
  - All 113 entries below `runs/` and all 6 below `artifacts/` were identical: path, type, size and mtime.
  - Only the two top-level directory mtimes changed, both at 21:32:19 during the suite.
  - The cause is the existing `tests/test_repository_policy.py`. Its `test_root_level_output_root_is_ignored` and `test_root_level_run_root_is_ignored` create and unlink a `probe-<uuid>` file in each directory. This plan's tests use temp directories only.
- Everything ran offline. No database access, and no CLI against the real mailbox, config or database. classify and owners were injected fakes.

## Task Commits

1. **Task 1 (tracer):** the recognition predicate over real discovered run folders. `1f0dea0` (feat)
   - Tracer gate: auto mode is off and `human_verify_mode` is end-of-phase with an automated-only verify. The verify was re-run (31 tests OK) and the 18 recognition mutants were caught, so expansion went ahead.
2. **Task 2:** symlink-safe cleanup and the read-only leftovers walk. `eda2ebd` (feat)
3. **Task 3:** free-space checks, `[batch]` in config.py and vicmap.toml, and the section-list pin. `60c6cf6` (feat)

TDD note: in each task the tests were written alongside the code and passed on their first run, so no RED run was recorded. Mutants stand in for RED to show the tests constrain the code (below). Two mutants survived the first run; the tests that close them are part of the Task 1 commit.

## Measured Mutants

Script: `/tmp/claude-1000/-home-brendon-Development-vicmap-database/073d94bd-2437-4a20-8a30-df3f9506b11d/scratchpad/mutants.py`, with specs `/tmp/claude-1000/-home-brendon-Development-vicmap-database/073d94bd-2437-4a20-8a30-df3f9506b11d/scratchpad/m1.json`, `/tmp/claude-1000/-home-brendon-Development-vicmap-database/073d94bd-2437-4a20-8a30-df3f9506b11d/scratchpad/m2.json`, `/tmp/claude-1000/-home-brendon-Development-vicmap-database/073d94bd-2437-4a20-8a30-df3f9506b11d/scratchpad/m3a.json` and `/tmp/claude-1000/-home-brendon-Development-vicmap-database/073d94bd-2437-4a20-8a30-df3f9506b11d/scratchpad/m3b.json`. For each mutant the script:
- patches the source in place, requiring exactly one match for the pattern;
- runs the test module under `nix develop`;
- restores the source in a `finally`.

`git status` showed no source change afterwards.

| # | Mutant | Result |
|---|--------|--------|
| R1 | Zip not re-hashed | caught (2) |
| R2 | Symlinked run directories followed | caught (1) |
| R3 | Any name read as a run | **survived first**: the manifest's own timestamp check is a second defence. Fixed by asserting `read_manifest` is never called on non-run entries. Now caught |
| R4 | Oldest run first | caught (3) |
| R5-R9 | Order, timestamp, sha, size or fingerprint check dropped | each caught (1-2) |
| R10 | Superseded/ambiguous fail the order | caught (3 errors) |
| R11 | classify read error means "reload" | caught (10) |
| R12 | Any verdict accepted | caught (3) |
| R13 | Owners ignored | caught (3) |
| R14 | owners read error means "reload" | caught (9) |
| R15 | Symlinked order directory followed | caught (1) |
| R16 | Owners: `all` instead of `any` foreign | **survived first**: the fixture has one layer. Fixed by a two-target test with one foreign owner. Now caught |
| R17 | No order-ID validation | caught (4) |
| R18 | StepFailure chained to the database error | caught (10) |
| C1-C4 | Order ID or timestamp validation dropped or loosened (`search`/`match`), the `..` escape | each caught (2-7) |
| C5 | Symlinked order directory accepted | caught (1) |
| C6 | Symlinked run directory accepted (`is_dir`) | caught (1) |
| C7 | Inner links followed by `entry.stat` | caught (1 error) |
| C8, C9 | Keep list drops summary.json or the manifest sidecar | caught (6 each) |
| C10 | `db_load_*.stderr` not kept | caught (4) |
| C11 | Keep list widened | caught (2) |
| C12 | rmtree of the whole run directory | caught (2, 1 error) |
| C13 | Freed bytes exclude directories | caught (3) |
| C14 | Deletion error swallowed | caught (2) |
| L1-L6 | Leftovers: follow symlinked order or run dirs, list cleaned runs, skip temp, follow links in byte counts, accept any order-dir name | each caught (2-3) |
| D1, D2 | Download or unpack check strict `>` | caught (1 each) |
| D3 | Multiple ignored | caught (2) |
| D4, D5 | Ancestor via `exists()` or no ancestor walk | caught (1, 2) |
| D6, D7 | Bool or zero size accepted | caught (2 each) |
| K1 | `batch` not tolerated by load_config | caught (1, 30 errors) |
| K2, K3 | Bounds 0..100 or 1..101 | caught (1 each) |
| K4 | Extra keys allowed | caught (1) |
| K5 | Shared contract skipped | caught (2) |
| K6 | Missing section defaults to 5 | caught (1) |

Total: 51 mutants, all caught. R3 and R16 were caught only after the extra tests.

## Files Created/Modified

- `vicmap_acquire/batch_local.py` (new): recognition, cleanup, leftovers, disk checks.
- `vicmap_acquire/config.py`: `_OPTIONAL_SECTIONS` gains `batch`; `_BATCH_KEYS`, `_FREE_SPACE_MULTIPLE_BOUNDS`, `BatchConfig` and `load_batch_config` at the end of the file.
- `vicmap.toml`: the `[batch]` section with its comment.
- `tests/test_batch_local.py` (new), 52 tests:
  - RecognitionTracerTest (3)
  - RecognitionRefusalTest (24)
  - RecognitionFailureTest (4)
  - CleanupTest (11)
  - LeftoversTest (4)
  - DiskCheckTest (6)
- `tests/test_inventory_config.py`: BatchConfigTest (7), `_without_batch_block`, and the shipped section-list pin now expects `batch`.

## Deviations from Plan

### Auto-fixed Issues

**1. [Rule 2 - Correctness] Caller-bug returns are not treated as read failures**
- **Found during:** Task 1
- **Issue:** The plan defines exception handling for classify and owners. It does not say what happens when they return the wrong type.
- **Fix:**
  - A non-`PublicationClassification` from classify, or a non-Mapping from owners, raises `StepFailure(internal_failure)`. Recognition is never silently granted or refused for these.
  - `KeyboardInterrupt` and `SystemExit` propagate unchanged instead of becoming `db_audit_read_failed`.
- **Files modified:** vicmap_acquire/batch_local.py
- **Commit:** 1f0dea0

**2. [Rule 2 - Path safety] Recognition validates the order ID and does not follow a symlinked order directory**
- **Found during:** Task 1
- **Issue:** `order_id` is joined into both `artifacts_dir` and `run_root` paths.
- **Fix:**
  - A malformed order ID (`../x`, `/`, an empty string or a space) raises ValueError.
  - A symlinked order directory yields no runs, matching cleanup's refusal.
- **Files modified:** vicmap_acquire/batch_local.py, tests/test_batch_local.py
- **Commit:** 1f0dea0

**3. [Rule 2 - Missing test] Two surviving mutants closed**
- **Found during:** the Task 1 mutant run
- **Issue:** R3 and R16 survived (see above).
- **Fix:** two tests:
  - `test_non_run_entries_are_never_read_as_runs` asserts `read_manifest` receives no call;
  - `test_one_foreign_target_among_several_is_not_recognised`.
- **Files modified:** tests/test_batch_local.py
- **Commit:** 1f0dea0

### Interpretations recorded

- "Bytes freed" and the leftover `byte_count` are summed `lstat` sizes, directories included, never following links. This is du -sb apparent size without hard-link deduplication.
- Leftovers count a `.tmp-` directory only when its suffix is a run timestamp, matching extraction.py's `.tmp-{run_timestamp}`. An order directory counts only when its name is letters and digits.

**Total deviations:** 3 auto-fixed (2 Rule 2 correctness/safety, 1 Rule 2 missing test). **Impact:** each change tightens a fail-closed path. The plan's interfaces are unchanged.

## Known Stubs

None. Plan 09-08 wires `recognise_published`, `clean_run_directory`, `download_space_ok`, `unpack_space_ok` and `load_batch_config` into the production runtime. Plan 09-09 uses `leftover_run_directories` for the report.

## Threat Flags

None. The plan adds no endpoint, credential path or schema. The new filesystem surface is inside `runs/`: deletion in `clean_run_directory`, reads in the leftovers walk. It is covered by T-09-26 and T-09-27 and mitigated as specified.

## Next Phase Readiness

- Plan 09-08 can bind:
  - `recognition` to `functools.partial(batch_local.recognise_published, run_root=..., artifacts_dir=..., classify=database.classify, owners=database.owners)`. classify must return a `PublicationClassification`; owners must return a mapping.
  - `cleanup` to `clean_run_directory(run_root, order_id, run_timestamp)`.
  - D-166 check 1 to `download_space_ok(artifacts_dir, max_bytes)`.
  - check 2 to `unpack_space_ok(run_root, byte_count, load_batch_config(path).free_space_multiple)`.
- Next in the phase: 09-04, which ends with the D-179 operator provisioning checkpoint.

## Self-Check: PASSED

- The files `vicmap_acquire/batch_local.py`, `tests/test_batch_local.py`, `vicmap_acquire/config.py`, `vicmap.toml` and `tests/test_inventory_config.py` exist.
- Commits 1f0dea0, eda2ebd and 60c6cf6 are ancestors of HEAD.
- Acceptance greps:
  - `def recognise_published(` 1, `def clean_run_directory(` 1, `def leftover_run_directories(` 1;
  - `^\[batch\]` 1, `free_space_multiple = 5` 1, `def load_batch_config(` 1;
  - driver names in batch_local.py: 0.
