---
phase: 08-operator-supplied-zip-ingestion
plan: 01
subsystem: acquisition
tags: [operator-zip, provenance, inventory, evidence, cli, tracer]

requires:
  - phase: 06-inventory
    provides: run_inventory_only, InventoryResult/OrderStatus/InventoryNote, the fake-graph test harness
  - phase: 02-discovery
    provides: discover_order.main reading the provenance sidecar through download.read_provenance_sidecar
provides:
  - ingest_zip.py --config/--order/--file, a thin CLI that exits 0 when a zip is ingested and 1 when it is refused or the run fails
  - vicmap_acquire/operator_zip.py, the pure decide() and ingest_zip_file() that copies, re-hashes, links and writes the sidecar
  - run_baseline.scan_inventory, the scan with no report written, used as fresh evidence (D-139)
  - an operator_zip provenance sidecar (source, supplied_at) and a reader that accepts exactly three shapes
  - the complete Phase 8 evidence vocabulary (Stage.ZIP_INTAKE, 14 reasons, 3 success events, render_drop_file_name)
affects: [08-02, 08-03, 08-04, 08-05, 09-batch-orchestrator]

actuals:
  tokens: 17064
  tasks: 2
  commits: 2

plan_head_before: d1d9b92bcd390b05aedacec2cae64aff543754fe
plan_head_after: 0f3f4188b991b90e8bbd584ef116fc2833e094e7
commits: 2

tech-stack:
  added: []
  patterns:
    - "Evidence comes from a callable (inventory_source) that is called exactly once, after every local check, so a refused name or file costs no Graph call"
    - "Copy into a temp file in the same directory, hashing as it copies, then re-hash the temp file, then os.link to commit; the source is never linked, moved or deleted"
    - "The sidecar reader accepts a fixed set of key-set shapes; a shape nobody writes stays unreadable"

key-files:
  created:
    - ingest_zip.py
    - vicmap_acquire/operator_zip.py
    - tests/test_operator_zip_cli.py
  modified:
    - vicmap_acquire/evidence.py
    - vicmap_acquire/download.py
    - run_baseline.py
    - tests/test_evidence.py
    - tests/test_provenance.py
    - tests/test_run_baseline.py

key-decisions:
  - "operator_zip_ingested has 9 keys for intake file and 10 for drop_folder; the plan's 'ten/eleven' miscounts its own key list"
  - "ingest_zip_file maps an OSError during the copy or re-hash to artifact_write_failed (the temp file is always removed in finally)"
  - "ZIP-01/03/04 stay unmarked in REQUIREMENTS.md; 08-05 closes them"

patterns-established:
  - "ScanInventoryExtractionTest: scan_inventory proven report-free, one clock read and one factory call, and run_inventory_only delegates to it exactly once"
  - "Operator sidecar bytes pinned as literal byte strings, never computed by the code under test"

requirements-completed: []

coverage:
  - id: D1
    description: "--file tracer: an expired, cleanly evidenced order's zip is ingested with one scan and then discovered by the unchanged discover_order.py, and the manifest carries the operator provenance"
    requirement: "ZIP-01"
    verification:
      - kind: e2e
        ref: "tests/test_operator_zip_cli.py#IngestFileTracerTest.test_expired_order_zip_is_ingested_then_discovered"
        status: pass
    human_judgment: false
  - id: D2
    description: "A downloadable order is refused as zip_order_downloadable, and nothing is written under artifacts/"
    requirement: "ZIP-03"
    verification:
      - kind: e2e
        ref: "tests/test_operator_zip_cli.py#IngestFileTracerTest.test_downloadable_order_is_refused_and_nothing_is_written"
        status: pass
    human_judgment: false
  - id: D3
    description: "Exactly three readable sidecar shapes; email-download bytes unchanged; discovery and publication share the strict reader"
    requirement: "ZIP-04"
    verification:
      - kind: unit
        ref: "tests/test_provenance.py#OperatorProvenanceSidecarTest"
        status: pass
    human_judgment: false
  - id: D4
    description: "scan_inventory writes no report, reads the clock once and builds the graph once; run_inventory_only behaviour unchanged"
    requirement: "ZIP-03"
    verification:
      - kind: unit
        ref: "tests/test_run_baseline.py#ScanInventoryExtractionTest"
        status: pass
    human_judgment: false
  - id: D5
    description: "Phase 8 vocabulary: 23 stages, 80 reasons, three success events with strict validators"
    verification:
      - kind: unit
        ref: "tests/test_evidence.py#Phase08VocabularyTest, tests/test_evidence.py#OperatorZipEventTest"
        status: pass
    human_judgment: false

duration: 10min
completed: 2026-11-10
status: complete
---

# Phase 8 Plan 01: Operator Zip `--file` Tracer Summary

**`ingest_zip.py --order --file` makes one fresh read-only inbox scan and accepts the zip only for an expired, cleanly evidenced order. It copies the zip into `artifacts/`, checks the copy's SHA-256 against the source, and writes an `operator_zip` provenance sidecar. The unchanged `discover_order.py` then discovers the artifact and carries that provenance into its manifest.**

## Performance

- **Duration:** about 10 min
- **Started:** 2026-11-10T06:16:33Z
- **Completed:** 2026-11-10T06:26Z
- **Tasks:** 2 of 2
- **Files modified:** 9 (3 created, 6 modified)

## Accomplishments

- **Tracer passes end to end, offline.** The setup is a fake graph, a temporary config root built from the shipped `vicmap.toml` with `allowed_order_ids = ["TRC001"]`, and the zip held in a separate directory.
  - With the clock at 2026-11-10, `ingest_zip.main` exits 0 and prints one `operator_zip_ingested` line. The artifact is byte-identical to the source, the source is unchanged, and the sidecar has exactly six keys. No `.part` temp file is left, and the graph factory was called once.
  - `discover_order.main` then writes a manifest. Its `message_fingerprint`, `artifact_sha256` and `artifact_byte_count` equal the ingest event's values.
- **Refusal path.** With the clock at 2026-08-20, while the link is still estimated live, the run exits 1 with exactly one `zip_order_downloadable` failure line, and nothing named `Order_TRC001*` exists under `artifacts/`.
- **Sidecar contract (D-143, D-144, D-153).**
  - Email downloads still write the legacy four keys, byte for byte.
  - Operator zips add `source` and a UTC `supplied_at`.
  - The reader accepts exactly three key sets. Every other shape or value raises ProvenanceUnavailable.
- **`run_baseline.scan_inventory` extracted (D-139).** `run_inventory_only` delegates to it, and every pre-existing run_baseline test passes unchanged, including the import tripwires.
- **Measured, not asserted.** 11 mutants were run against the production code and all 11 were caught:
  - 4 against the tracer: accepting a downloadable order, writing an email-source sidecar, scanning twice, fingerprinting the wrong message;
  - 5 against the sidecar: a widened reader key set, no supplied_at regex, no calendar parse, an email download that ignores supplied_at, no UTC conversion;
  - 2 against the scan extraction: reading the clock before validating, scanning twice in the report path.

## Task Commits

1. **Task 1: tracer for `ingest_zip.py --order --file`** - `0f68d9b` (feat)
2. **Task 2: sidecar contract and scan-extraction tripwires** - `0f3f418` (test)

**Plan metadata:** see the final docs(08-01) commit.

## Files Created/Modified

- `ingest_zip.py`: thin CLI. It maps outcomes to closed-vocabulary output and exit codes 0, 1 and 2, and passes `environ` through with no fallback to the real environment.
- `vicmap_acquire/operator_zip.py`:
  - `parse_zip_filename`, `zip_name_refusal`, `decide` and `ALLOWED_EXPIRED_NOTES`;
  - `ZipAccept`, `ZipRefuse`, `ZipIntakePolicy`, `zip_ceiling_violation`, `ZipIngested`, `ZipRefused` and `ingest_zip_file`.
- `vicmap_acquire/download.py`:
  - constants `PROVENANCE_SOURCE_*`, `_EMAIL_SOURCE_PROVENANCE_KEYS`, `_OPERATOR_PROVENANCE_KEYS` and `_SUPPLIED_AT`;
  - defaulted `ArtifactProvenance.source` and `ArtifactProvenance.supplied_at`;
  - writer keywords `source` and `supplied_at`;
  - a reader that accepts exactly three shapes.
- `vicmap_acquire/evidence.py`:
  - `Stage.ZIP_INTAKE` and the 14 zip reasons with their policy entries;
  - `operator_zip_ingested`, `zip_drop_file_ignored` and `zip_drop_folder_processed`;
  - `render_drop_file_name`.
- `run_baseline.py`: `scan_inventory`. `run_inventory_only` now delegates to it.
- `tests/test_operator_zip_cli.py`: IngestFileTracerTest (2 tests).
- `tests/test_evidence.py`:
  - expected dict extended by 14 entries;
  - three totals tests renamed to `test_totals_are_23_stages_and_80_reasons`;
  - Phase08VocabularyTest (7 tests) and OperatorZipEventTest (8 tests) added.
- `tests/test_provenance.py`: OperatorProvenanceSidecarTest (11 tests).
- `tests/test_run_baseline.py`: ScanInventoryExtractionTest (3 tests).

## Test Counts

- Task 1 verify (`test_operator_zip_cli test_evidence test_provenance test_run_baseline test_manifest test_discovery_tracer`): 246 tests, OK.
- Task 2 verify (`test_provenance test_run_baseline test_manifest test_download test_operator_zip_cli`): 184 tests, OK.
- Full suite (`nix develop path:. -c python -m unittest discover -s tests -p 'test_*.py'`): **1252 tests, OK, 0 skipped**. That is 1221 at HEAD plus 31 new.
- `ingest_zip.py --help` exits 0 and lists `--order` and `--file`. The vocabulary probe prints `23 80`.

## Decisions Made

- **Event key count.** `operator_zip_ingested` renders 9 keys for intake `file` and 10 for `drop_folder`: event, order_id, byte_count, sha256, message_fingerprint, supplied_at, source, intake and archived_existing, plus drop_file_removed for the drop folder. The tests pin the exact dicts.
- **Copy failures.** An OSError while copying or re-hashing becomes `artifact_write_failed`. The plan named that reason only for the link and sidecar steps, and it is the closest closed reason for an I/O fault inside `artifacts/`.
- **Requirements.** Following the orchestrator's instruction, ZIP-01, ZIP-03 and ZIP-04 are not marked complete; Plan 08-05 closes the phase.

## Deviations from Plan

**1. [Plan miscount] The operator_zip_ingested key count is 9/10, not 10/11**
- **Found during:** Task 1 (OperatorZipEventTest)
- **Issue:** The behavior bullet says "exactly the ten documented keys for intake file and exactly eleven" with drop_file_removed. The plan's own key list (tracer behavior and Artifacts section) is event plus 8 fields, so 9 keys, or 10 with drop_file_removed.
- **Fix:** The tests assert the exact documented dicts instead of a count. The implementation follows the key list.
- **Files modified:** tests/test_evidence.py
- **Committed in:** 0f68d9b

**2. [Rule 2 - Missing critical] An OSError during the copy maps to a closed failure**
- **Found during:** Task 1 (ingest_zip_file)
- **Issue:** The plan's step f gives no mapping for an I/O error while copying or re-hashing. Without one it would surface as internal_failure.
- **Fix:** It now returns ZipRefused(ARTIFACT_WRITE_FAILED). The temp file is removed in finally, as before.
- **Files modified:** vicmap_acquire/operator_zip.py
- **Committed in:** 0f68d9b

Task 2 needed no change to download.py: no test exposed a gap in Task 1's writer or reader.

**Total deviations:** 2 (1 plan miscount corrected in tests, 1 Rule 2).
**Impact on plan:** None on scope. Both keep the closed-vocabulary contract exact.

## TDD Notes

- **Task 1.** The tracer tests were written first and run red: `ModuleNotFoundError` for `ingest_zip`, 1 error. They went green after implementation. RED and GREEN share one commit, following the plan's one-commit-per-task rule.
- **Task 2.** These are contract tests over Task 1's code, so they passed on first run. Their power to fail was shown by running mutants instead: 7 production mutants (P1-P5, S1-S2), all caught. Every mutant was restored from git, and the working tree was clean before each commit.

## Issues Encountered

- `assertIs` on a bound method failed, because `graph.factory` creates a new bound-method object on every access. Changed to `assertEqual`.
- **Observation, out of scope.** The pre-existing `tests/test_repository_policy.py` writes a probe file into the repository's real `artifacts/`, `runs/` and `reports/` and then deletes it, to check `git check-ignore`. The full suite therefore bumps those directories' mtimes. No file persisted, and the real `Order_OK0VUZ.*` artifacts are unchanged (still dated 2026-11-09). This plan's tests use only temporary directories.

## Known Stubs

None. Two gaps are deliberate, as the plan's objective states:
- Archiving an existing artifact pair (D-137) comes in Plan 08-03. Until then an existing `Order_<ID>.zip` fails closed as `artifact_write_failed`, marked by a one-line comment at the `os.link` step.
- The drop folder comes in Plan 08-04.

## Threat Flags

None. No new network endpoint, database code or trust boundary beyond the plan's threat model:
- ingest_zip.py imports no psycopg, staging or publish module;
- output names no path, filename, URL, subject or Graph ID.

## Next Phase Readiness

- Plan 08-02 can run the differential oracle against `operator_zip.decide`, which is pure and takes `(orders, filename, requested_order_id, existing_zip, existing_sidecar)`.
- Plan 08-03 inserts the archive step before the `os.link` in `ingest_zip_file`, and adds the stability re-check and the zip re-check on the copy.

## Self-Check: PASSED

- FOUND: ingest_zip.py, vicmap_acquire/operator_zip.py, tests/test_operator_zip_cli.py
- FOUND: 0f68d9b and 0f3f418 are ancestors of HEAD
