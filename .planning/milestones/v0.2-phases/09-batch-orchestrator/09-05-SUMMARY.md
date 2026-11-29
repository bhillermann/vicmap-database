---
phase: 09-batch-orchestrator
plan: 05
subsystem: batch
tags: [batch, download, d-161, d-163, d-166, d-157, ssrf, supersede, dry-run, mutants]
status: complete

requires:
  - phase: 09-batch-orchestrator
    plan: 01
    provides: batch_plan.AcquiredZip, StepFailure, OrderRunStatus.SKIPPED_DISK_SPACE and ReasonCode.BATCH_INSUFFICIENT_SPACE_FOR_DOWNLOAD
  - phase: 08-operator-supplied-zip-ingestion
    provides: operator_zip._archive_existing/_restore_archived (D-137), _check_drop_dir, _classify, _preflight, decide, process_drop_folder
  - phase: 06-inventory
    provides: OrderInventory.selected_message (MessageRef with the complete Graph ID), candidates._mime_archive_links, url_policy.allowed_https_target
provides:
  - "vicmap_acquire/batch_download.py: DownloadTarget, download_policy_from_config, origin_policy_from_config, resolve_download_target, acquire_by_download"
  - "operator_zip.archive_existing_pair and restore_archived_pair (public wrappers, D-161 is the second caller)"
  - "operator_zip.PlannedDropZip, DropFolderPlan and plan_drop_folder (read-only drop-folder view for --dry-run, D-157)"
affects: [09-08, 09-09, 09-11]

actuals:
  tokens: 15065
  tasks: 3
  commits: 4

plan_head_before: c82c1e77f669177ab4fd1c97261b92c95a8c3a8b
plan_head_after: a03009117dedd8c6fd37cacf9ca2e2f2c42c0ad8
commits: 4

tech-stack:
  added: []
  patterns:
    - "Every failure the download step raises is a StepFailure built `from None`, carrying link_age_seconds and download_result equal to its reason value"
    - "Restore after a failed download only while the final zip name is still free, so an older sidecar is never put back beside a new zip"
    - "A dry-run twin of an effectful folder walk reuses the same check/classify/preflight/decide helpers and is compared entry by entry against the real function on a byte-identical copy"

key-files:
  created:
    - vicmap_acquire/batch_download.py
    - tests/test_batch_download.py
  modified:
    - vicmap_acquire/operator_zip.py
    - tests/test_operator_zip.py

key-decisions:
  - "acquire_by_download restores the archived older pair on ANY exception from download_artifact (BaseException, so KeyboardInterrupt too), but only while artifacts/Order_<ID>.zip does not exist. Past download_artifact's link commit point a restore would put the older sidecar beside the new zip"
  - "A sidecar write failure after a successful download does not restore: the new zip stays live without a sidecar and the older pair stays archived (IN-05 shape; the next run sees BAD local state and re-downloads)"
  - "resolve_download_target normalises [download] hosts and prefixes with url_policy.normalize_allowed_host/normalize_url_prefix, as inventory.py does, before allowed_https_target"
  - "An unknown GraphFailure code maps to graph_scan_failed and an unknown DownloadFailure code to download_http_failed, so no unclosed value can reach a StepFailure"
  - "acquire_by_download raises ValueError (a caller bug, before any graph call) for a naive clock, a row with no selected message or a naive received time"
  - "plan_drop_folder maps an OSError while hashing an accepted file to zip_source_invalid and any other per-file Exception to internal_failure, mirroring process_drop_folder's per-file isolation"

patterns-established:
  - "Download-step tests use a fake graph whose factory records kwargs, the cut-down fake session from tests/test_download.py and an lstat/sha256 tree snapshot of artifacts/"
  - "Read-only proof: patch os.unlink/rename/replace/link/mkdir/rmdir/remove and tempfile.mkstemp to raise for the planner call, plus a before/after (mode, size, mtime_ns, sha256 or link target) listing"

requirements-completed: []

coverage:
  - id: D1
    description: "Tracer: a downloadable TRC001 with an older pair in artifacts/ is re-fetched and re-verified, the older pair moves into exactly one superseded-20261118T000000000000Z directory unchanged, the new zip downloads with the unchanged four-key email sidecar, and AcquiredZip carries the hashlib sha256, byte count, fingerprint sha256(graph-id-TRC001)[:16], email_download, link age 86100 and downloaded"
    requirement: BATCH-01
    verification:
      - kind: integration
        ref: "tests/test_batch_download.py#BatchDownloadTracerTest"
        status: pass
    human_judgment: false
  - id: D2
    description: "Both ready-subject formats download identically; each resolve builds a fresh graph with the config's mailbox and folder; DownloadPolicy equals the shipped config field for field"
    requirement: BATCH-01
    verification:
      - kind: unit
        ref: "tests/test_batch_download.py#BatchDownloadTracerTest.test_second_ready_subject_format_is_accepted"
        status: pass
      - kind: unit
        ref: "tests/test_batch_download.py#DownloadPolicyParityTest"
        status: pass
    human_judgment: false
  - id: D3
    description: "D-166 check 1: space_ok false raises batch_insufficient_space_for_download with status skipped_disk_space before any archive or download; the older pair stays live"
    requirement: BATCH-05
    verification:
      - kind: unit
        ref: "tests/test_batch_download.py#DownloadFailureMappingTest.test_insufficient_space_skips_before_anything_is_written"
        status: pass
    human_judgment: false
  - id: D4
    description: "Every re-fetch, origin, link, archive, HTTP, sidecar and clock failure maps to its closed reason with the link age, a download_result equal to the reason, no URL in str/repr and no chained exception; download failures restore the older pair and leave no .part"
    requirement: OPS-02
    verification:
      - kind: unit
        ref: "tests/test_batch_download.py#DownloadFailureMappingTest"
        status: pass
      - kind: unit
        ref: "tests/test_batch_download.py#ResolveTargetRefusalTest"
        status: pass
    human_judgment: false
  - id: D5
    description: "plan_drop_folder equals process_drop_folder entry by entry on a byte-identical twin folder (accepted entry's sha256, byte count and fingerprint included), never scans, creates/moves/deletes nothing, and fails bad drop dirs with the same reason"
    requirement: BATCH-01
    verification:
      - kind: unit
        ref: "tests/test_operator_zip.py#PlanDropFolderTest"
        status: pass
    human_judgment: false

duration: 22min
completed: 2026-11-20
---

# Phase 9 Plan 05: Batch Download Step and Read-Only Drop-Folder Planner Summary

**`batch_download.acquire_by_download` gives the batch its download step. It re-fetches the order's selected ready mail through a fresh graph and re-verifies its origin and single allowlisted link. It then checks free space (D-166 check 1), archives any older zip and sidecar with Phase 8's D-137 mechanics (D-161), and downloads through the existing guarded `download_artifact`. It writes the unchanged email sidecar and measures the link's age (D-163). A failed download puts the older pair back. `operator_zip.plan_drop_folder` gives `--dry-run` a read-only view of the drop folder that matches `process_drop_folder` entry by entry. All 29 measured mutants are caught. One of them was caught only after an extra test was added.**

## Performance

- **Duration:** about 22 min
- **Started:** 2026-11-20T09:55Z (plan head c82c1e7, 20:55 local)
- **Completed:** 2026-11-20T10:17Z
- **Tasks:** 3, in 4 commits
- **Files:** 4 (2 created)

## Accomplishments

- `vicmap_acquire/batch_download.py` (new):
  - `download_policy_from_config` builds the policy the same way read_mailbox.py does. A test pins this with an explicit field table.
  - `origin_policy_from_config` builds the `[mailbox]` origin policy.
  - `DownloadTarget` excludes `url` from its repr.
  - `resolve_download_target` does five things in order:
    1. builds a fresh graph through the factory;
    2. fetches the MIME by the complete Graph ID;
    3. calls `verify_authenticated_origin`;
    4. requires exactly one `_mime_archive_links` entry naming this order;
    5. requires `allowed_https_target` to accept it.
    It never calls `recognize_candidate`.
  - `acquire_by_download` runs: clock, link age, resolve, `space_ok`, `archive_existing_pair`, `download_artifact`, `write_provenance_sidecar`, then returns `AcquiredZip`.
- `operator_zip.archive_existing_pair` and `restore_archived_pair` are one-line public wrappers. The private names are unchanged and Phase 8's tests still use them.
- `operator_zip.plan_drop_folder(drop_dir, *, inventory, policy)` returns a `DropFolderPlan` of `ZipIgnored`, `ZipRefused` and `PlannedDropZip` results in name order. It reuses `_check_drop_dir`, `os.scandir`, `_classify`, `_preflight`, `_existing_flags` and `decide`, and hashes an accepted file through the handle that is already open.
- `process_drop_folder`, `decide` and `ingest_zip_file` are unchanged. The Phase 8 oracle and CLI suites pass without edits (125 tests in the Task 3 verify).
- batch_download.py contains no database driver name (grep count 0).
- The full suite went from 1552 to 1592 tests: OK, 0 skipped. The listing of the repo's real `artifacts/` and `runs/` was the same before and after the run.
- Everything was tested offline only: fake graph, fake HTTP session, temp directories. No CLI was run against the real mailbox, config or database. The O365 credential the re-fetch uses is read-only but tenant-wide; this plan never reads or prints it.

## Task Commits

1. **Task 1 (tracer):** re-fetch, re-verify, archive, download, sidecar, link age. `94c02c1` (feat)
   - The tracer gate re-ran the Task 1 verify after the tracer passed: batch_download plus the three operator_zip suites, 127 tests, OK. Expansion then went ahead.
2. **Task 2:** the failure-mapping matrix. `ea77064` (test)
   - DownloadFailureMappingTest has 25 tests and the file has 33. No row exposed a gap in Task 1's mapping, so `batch_download.py` was not changed in Task 2.
3. **Task 3:** the read-only drop-folder planner. `623e53c` (feat)
4. **Extra:** `ResolveTargetRefusalTest` closes a surviving mutant. `a030091` (test)

TDD note: in each task the tests were written after the code and passed on their first run, so no RED run was recorded. Mutants were used in place of RED to show that the tests constrain the decision and safety code (below).

## Measured Mutants

Scripts:
- `/tmp/claude-1000/-home-brendon-Development-vicmap-database/073d94bd-2437-4a20-8a30-df3f9506b11d/scratchpad/mutants_bd.py` (20 batch_download mutants against tests.test_batch_download);
- `/tmp/claude-1000/-home-brendon-Development-vicmap-database/073d94bd-2437-4a20-8a30-df3f9506b11d/scratchpad/mutants_plan.py` (8 planner mutants against tests.test_operator_zip, and `url_as_cause`).

Each script patched the source in place, ran the tests through `nix develop`, and restored the source in a `finally`. `git diff` was empty afterwards.

| # | Mutant | Result |
|---|--------|--------|
| B1 | Origin verification skipped | caught (1) |
| B2 | Two links accepted (`< 1`) | caught (1) |
| B3 | Link order-ID check skipped | caught (1) |
| B4 | Allowlist check skipped | caught (2) |
| B5 | Empty MIME accepted | caught (1) |
| B6 | All graph codes collapsed to graph_scan_failed | caught (2) |
| B7 | Disk check skipped | caught (2) |
| B8 | Disk failure status `failed` | caught (1) |
| B9 | Never restore the older pair | caught (6) |
| B10 | Restore even after the commit point | caught (1) |
| B11 | All download codes collapsed to download_http_failed | caught (5) |
| B12 | `download_result` constant `failed` | caught (19) |
| B13 | Link age dropped from refetch failures | caught (11) |
| B14 | Link age not clamped (`abs`) | caught (1) |
| B15 | Link age rounded instead of floored | caught (1) |
| B16 | Naive clock accepted | caught (1 error) |
| B17 | Fingerprint length 8 | caught (3) |
| B18 | Restore on a sidecar failure | caught (1) |
| B19 | Archive before the disk check | caught (7, 1 error) |
| B20 | Off-allowlist raises `ValueError(url)` | caught (2 errors) |
| B21 | `url_as_cause`: URL refusal raised `from ValueError(url)` | **survived first**, because `acquire_by_download` re-raises `from None` and hides the chain. `resolve_download_target` is public, so `ResolveTargetRefusalTest` was added (`a030091`). Now caught (2) |
| P1 | Planner skips `decide` | caught (1) |
| P2 | Planner skips `_preflight` | caught (1) |
| P3 | Planner archives the older pair | caught (1) |
| P4 | Hash without `seek(0)` | caught (1) |
| P5 | Fingerprint length 8 | caught (1) |
| P6 | `_check_drop_dir` skipped | caught (5) |
| P7 | Entries in reverse name order | caught (1) |
| P8 | Symlinks not ignored | caught (1) |

Total: 29 mutants, all caught. One (B21) was caught only after the extra test.

## Files Created/Modified

- `vicmap_acquire/batch_download.py` (new): the download step.
- `vicmap_acquire/operator_zip.py`: `archive_existing_pair` and `restore_archived_pair` after `_archive_existing`; `PlannedDropZip`, `DropFolderPlan`, `_plan_drop_file` and `plan_drop_folder` at the end of the file.
- `tests/test_batch_download.py` (new), 34 tests:
  - BatchDownloadTracerTest (5)
  - DownloadPolicyParityTest (1)
  - ArchiveWrapperTest (2)
  - DownloadFailureMappingTest (25)
  - ResolveTargetRefusalTest (1, 7 subtests)
- `tests/test_operator_zip.py`: PlanDropFolderTest (6), a `_listing` helper, and `inspect`/`stat` imports.

## Deviations from Plan

### Auto-fixed Issues

**1. [Rule 2 - Data safety] The restore is guarded by the commit point and covers interrupts**
- **Found during:** Task 1
- **Issue:** The plan says to restore on `DownloadFailure`. An interrupt that lands after `download_artifact` has linked the new zip would hit the restore. `_restore_archived` renames into any free name, so it would put the older sidecar back beside the new zip and create a mismatched live pair.
- **Fix:**
  - The restore runs for any exception from `download_artifact`, but only while `Order_<ID>.zip` does not exist.
  - Non-download exceptions are re-raised unchanged.
  - Two tests pin both sides of the commit point.
- **Files modified:** vicmap_acquire/batch_download.py, tests/test_batch_download.py
- **Commits:** 94c02c1, ea77064

**2. [Rule 2 - Missing test] The mutant on a public function's exception chain**
- **Found during:** mutant run after Task 3
- **Issue:** B21 survived. `resolve_download_target` is public, and its own refusals were only tested through `acquire_by_download`'s `from None` re-raise.
- **Fix:** ResolveTargetRefusalTest calls it directly for 7 refusals.
- **Files modified:** tests/test_batch_download.py
- **Commit:** a030091

**3. [Test-side only] Context assertion**
- **Issue:** The first DownloadFailureMappingTest draft required `__suppress_context__` to be True on every failure. The disk-space failure has no context to suppress, so that assertion was wrong.
- **Fix:** The test now asserts "`__context__` is None, or it is suppressed". No production change.

### Additions beyond the behaviour list

- **Extra DownloadFailureMappingTest rows:** an HTTP 500 maps to download_http_failed; a failed download with no older pair leaves artifacts/ empty; link age is clamped at 0 and floored to whole seconds.
- **Extra PlanDropFolderTest checks:**
  - The twin folder's real run holds an older pair for the accepted order, so the comparison runs with the existing-pair flags true.
  - The accepted entry is compared on sha256, byte_count and message_fingerprint, not only on its type.
  - The planner's signature is pinned to `(drop_dir, inventory, policy)`.
  - An empty folder plans nothing.

## Known Stubs

None. Plan 09-08 wires `acquire_by_download`, `resolve_download_target` and `plan_drop_folder` into the production runtime.

## Threat Flags

None. The re-fetch reuses the existing Graph, origin, URL-policy and downloader boundaries listed in the plan's threat model (T-09-20 to T-09-24). No new endpoint, credential path or schema was added.

## Next Phase Readiness

- Plan 09-08 can build `BatchRuntime.acquire` for downloadable rows as a partial of `acquire_by_download`. It needs these inputs:
  - `resolve_target`: a partial of `resolve_download_target` over the inventory config and `GraphMailbox`;
  - `space_ok`: from D-166 check 1;
  - `artifacts_dir` and `policy`: from `download_policy_from_config(load_config(...))`;
  - `session_factory`: `requests.Session`;
  - `clock`;
  - `progress_sink`: rendering `ProgressEvent.from_download_event`.
- `--dry-run` can call `plan_drop_folder(drop_dir, inventory=<the scan>, policy=<ZipIntakePolicy>)` and treat each `PlannedDropZip` as a hypothetical local zip.

## Self-Check: PASSED

All four created/modified source and test files and the SUMMARY exist; commits 94c02c1, ea77064, 623e53c and a030091 are ancestors of HEAD.
