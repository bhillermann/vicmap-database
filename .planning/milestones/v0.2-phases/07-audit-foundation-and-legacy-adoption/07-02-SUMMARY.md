---
phase: 07-audit-foundation-and-legacy-adoption
plan: 02
subsystem: database
tags: [adoption, schema-digest, manifest-evidence, differential-oracle, postgres]

requires:
  - phase: 03-import-manifest
    provides: digest-verified read_manifest and the manifest writer used for fixtures
  - phase: 06-inbox-inventory
    provides: reports/<ts>/inventory.json directory shape and evidence._REPORT_DIRECTORY_NAME
provides:
  - adoption.schema_digest, the column-identity digest recorded in every adoption row (D-120)
  - adoption.TableFacts and GeometryColumn, the live facts shown to the operator and re-checked (D-121)
  - adoption.collect_manifest_evidence and read_inventory_statuses, tamper-proof evidence readers
  - adoption.suggest_owner, the D-130 tiered owner suggestion with conflict handling
affects: [07-03, 07-05, adopt_tables CLI]

actuals:
  tokens: 16500
  tasks: 2
  commits: 2

plan_head_before: 4df331537dfb1a11d15502e834b92fcb13b61b56
plan_head_after: 54982f324c1689dc39dbe12025c131799118c841
commits: 2

tech-stack:
  added: []
  patterns:
    - "differential oracle parameterised by the callables under test, so a scratch script can run weakened mutants through identical cases"
    - "ast self-check that the differential test never names read_manifest or manifest_digest"
    - "server-side SQL expression as the oracle for a Python digest"

key-files:
  created:
    - vicmap_acquire/adoption.py
    - tests/test_adoption.py
    - tests/test_adoption_differential.py
  modified: []

key-decisions:
  - "A conflict lists only the conflicting tier's orders as competing; non-conflicts list every other candidate order"
  - "Unsafe order directory names, symlinks aside, count as skipped runs; plain files and symlinks are ignored uncounted"
  - "An inventory report that lists one order twice is treated as malformed (None), never as last-wins"

patterns-established:
  - "Module that must stay driver-free describes the boundary without naming the driver (DriverImportPolicyTest is a substring scan)"
  - "Fixture writers fsync every file; a 2000-case oracle stubs os.fsync to stay near 9 seconds instead of 51"

requirements-completed: []

coverage:
  - id: D1
    description: "schema_digest equals the server's sha256(string_agg(format(...))) on an awkward live table"
    requirement: "ADOPT-01"
    verification:
      - kind: integration
        ref: "tests/test_adoption.py#LiveSchemaDigestOracleTest"
        status: pass
    human_judgment: false
  - id: D2
    description: "TableFacts and GeometryColumn validated, frozen, with single-geometry properties"
    requirement: "ADOPT-01"
    verification:
      - kind: unit
        ref: "tests/test_adoption.py#TableFactsTest, GeometryColumnTest, SchemaDigestTest"
        status: pass
    human_judgment: false
  - id: D3
    description: "Manifest and inventory evidence readers: tampered, mis-named, sidecar-less runs never contribute"
    requirement: "ADOPT-01"
    verification:
      - kind: unit
        ref: "tests/test_adoption.py#ManifestEvidenceTest, InventoryStatusTest"
        status: pass
    human_judgment: false
  - id: D4
    description: "suggest_owner tiers, conflicts and annotation agree with an independent raw-file oracle over 2000 cases"
    requirement: "ADOPT-01"
    verification:
      - kind: unit
        ref: "tests/test_adoption.py#SuggestOwnerTableTest"
        status: pass
      - kind: integration
        ref: "tests/test_adoption_differential.py#SuggestOwnerDifferentialTest"
        status: pass
    human_judgment: false

duration: 10min
completed: 2026-11-05
status: complete
---

# Phase 7 Plan 02: Adoption Model Summary

**Driver-free adoption model: a schema digest proven equal to PostgreSQL's own SQL, and an owner suggestion that digest-verifies every run manifest and is checked against an independent raw-file oracle**

## Performance

- **Duration:** about 10 min
- **Tasks:** 2 of 2
- **Files:** 3 created
- **Full suite:** 1092 tests, OK (skipped=2, the D-126-pending race tests from 07-01), against a 1033 baseline

## Accomplishments

- `vicmap_acquire/adoption.py` (no driver token, no connection): `GeometryColumn`, `TableFacts` (with `geometry_type`/`srid` properties), `schema_digest`, `ManifestEvidence`, `ValidationEvidence`, `SuggestionStrength`, `OwnerSuggestion`, `collect_manifest_evidence`, `read_inventory_statuses`, `suggest_owner`.
- `schema_digest` renders booleans as `t`/`f`. `LiveSchemaDigestOracleTest` builds `livetest_dgpub_<pid>` with mixed types and NOT NULL flags, a dropped column in the middle, `"MixedCase"`, `"straße"` and `geom geometry(Point,7899) NOT NULL`, then compares the Python digest with the server expression. They are equal. The schema is dropped in cleanup and a follow-up query showed zero `livetest_*` schemas left.
- `collect_manifest_evidence` goes through `manifest.read_manifest` (digest before any field) and `manifest.manifest_digest`, then requires the order and run names inside the manifest to equal the directory names. Everything else is skipped and counted.
- `suggest_owner` applies SEQUENCE_RUN_MATCH, then VALIDATED_ROW_COUNT_MATCH, then MANIFEST_MENTIONS_TABLE, with CONFLICTING_ORDERS (no pre-selected order) at any tier with two or more orders. The real-shape case (synthetic fixture of the 2026-11-05 measurements) returns OK0VUZ with SEQUENCE_RUN_MATCH.

## Measured results

**Differential oracle** (`SuggestOwnerDifferentialTest`: 2000 cases, seed 20261105, 1-4 orders, 1-3 runs, 1-3 tables from a pool of 4, 25% of runs corrupted in five ways; the oracle uses `os.scandir`, `json.loads`, `hashlib` and its own sequence regex, and also compares the skipped count). The four mutants were run in a scratch script through the same cases (not committed):

| Variant | Disagreements (of 2000) |
|---------|-------------------------|
| Real implementation | 0 |
| No digest check (read_manifest and manifest_digest replaced by unverified versions) | 505 |
| No casefold of run_ts in the sequence prefix | 701 |
| MANIFEST tier preferred over SEQUENCE | 872 |
| Row-count match ignored | 228 |

The test itself also asserts the cases reached every strength (at least 20 each), every corruption kind (at least 100 each) and more than 500 skipped runs, so a zero is not a zero over an unexercised space. An ast self-check proves the test module imports only the allowed names and never names `read_manifest` or `manifest_digest`.

**Runtime:** the writer fsyncs every file, which took 51 s for 2000 cases. The oracle run stubs `os.fsync` while writing throwaway fixtures, giving about 9 s.

## Task Commits

1. **Task 1: table facts and schema digest, live server oracle** - `43fe3f3` (feat)
2. **Task 2: owner suggestion, evidence readers, differential oracle** - `54982f3` (feat)

## Deviations from Plan

### Auto-fixed Issues

**1. [Rule 1 - Bug] Server digest SQL collided with driver placeholders**
- **Found during:** Task 1
- **Issue:** The server expression's `format('%s|%s|%s', ...)` was read by the driver as four placeholders, so the oracle query raised ProgrammingError.
- **Fix:** Escaped as `%%s|%%s|%%s` inside the test's SQL string (a comment says why). The text sent to the server is the plan's expression unchanged.
- **Files modified:** tests/test_adoption.py
- **Commit:** 43fe3f3

**2. [Rule 3 - Blocking] 2000-case oracle took 51 s because the writer fsyncs**
- **Found during:** Task 2
- **Issue:** `write_manifest` fsyncs each file; 2000 cases of up to 12 manifests each made the test too slow for the suite.
- **Fix:** `os.fsync` is stubbed with `unittest.mock` while fixtures are written (documented in `_run_cases`). Nothing under test reads durability. Runtime is about 9 s.
- **Files modified:** tests/test_adoption_differential.py
- **Commit:** 54982f3

### Interpretations of the plan (not failures)

- "Competing for a conflict is the conflicting set" is implemented as the orders at the deciding tier (not every candidate order). Non-conflicts list all other candidate orders.
- Plan text said "skip" for unsafe order directory names without saying whether to count them; their run directories are counted as skipped.

## Known Stubs

None.

## Threat Flags

None. T-07-07 and T-07-08 are mitigated and tested (ManifestEvidenceTest, differential corruption cases, conflict tests). T-07-10 holds: a suggestion carries only validated order IDs, an enum and a status string. No new surface beyond the plan's threat model; the module opens no connection, and no DSN value was echoed.

## Requirements

ADOPT-01 is NOT marked complete. This plan delivers the digest and the owner suggestion only. Still outstanding for ADOPT-01: the interactive `adopt_tables.py`, the live unowned-table query and in-transaction OID and row-count re-check (D-118, D-120, D-121), the D-126 provisioning checkpoint and the D-128 operator checkpoint against QGIS. The recorded live values (63 columns, digest `3b009ac2...`, sequence name, run `20260924T083137Z`) were used only as planning facts; no automated test reads the live `vmadd_address`.

## Self-Check: PASSED

- FOUND: vicmap_acquire/adoption.py, tests/test_adoption.py, tests/test_adoption_differential.py
- FOUND commits: 43fe3f3, 54982f3 (ancestors of HEAD on main)
- Full suite: 1092 tests OK (skipped=2)
- DriverImportPolicyTest passes with its exemption set unchanged; adoption.py has zero driver-token matches
