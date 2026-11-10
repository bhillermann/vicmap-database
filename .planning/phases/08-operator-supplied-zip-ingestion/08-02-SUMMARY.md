---
phase: 08-operator-supplied-zip-ingestion
plan: 02
subsystem: acquisition
tags: [operator-zip, differential-oracle, fuzz, mutants, cli-contract, redaction]

requires:
  - phase: 08-operator-supplied-zip-ingestion
    plan: 01
    provides: the pure operator_zip.decide, ingest_zip.main and run_baseline.scan_inventory
  - phase: 06-inventory
    provides: the unchanged inventory classification and its fake-graph harness
provides:
  - tests/test_operator_zip_differential.py, an independent oracle for decide with an exhaustive enumeration, a seeded fuzz, ast import independence and thirteen real-classification families
  - tests/test_operator_zip_cli.py IngestFileCliContractTest and IngestImportPolicyTest, which pin the --file exit codes, one-line output, redaction and import graph
affects: [08-03, 08-04, 08-05, 09-batch-orchestrator]

actuals:
  tokens: 13064
  tasks: 3
  commits: 3

plan_head_before: 31a9f280337f418a2608df555beae88595d88e92
plan_head_after: 3535e878b281a403badcfc904e610a9444e927ca
commits: 3

tech-stack:
  added: []
  patterns:
    - "The oracle judges enums by `type(x) is OrderStatus/InventoryNote` and `.value` against literal string tables, so a plain str that compares equal to a member is never trusted"
    - "_run_cases(cases, decide_fn) takes the callable, so scratch mutants run through identical cases; mutants are loaded from patched copies in the scratchpad and never touch the repository"
    - "Family rows come from the real scan_inventory and are checked for the intended note before they are decided, so a fixture that silently stopped producing its note fails at the fixture"

key-files:
  created:
    - tests/test_operator_zip_differential.py
  modified:
    - tests/test_operator_zip_cli.py

key-decisions:
  - "decide needed no change: the oracle, written from D-140/D-142/D-149/D-150 before decide's body was read, agreed on every case on the first run"
  - "ingest_zip.py needed no change: every Task 3 contract test passed against 08-01's code, and 7 CLI mutants in a scratch copy show the tests can fail"
  - "ZIP-01 and ZIP-03 stay unmarked in REQUIREMENTS.md, as instructed; 08-05 closes them"

patterns-established:
  - "RealClassificationFamiliesTest: thirteen inboxes, each decided three ways (real scan + oracle, ingest_zip.main, literal expectation) that must agree"
  - "Redaction canary over both an accept and a refuse run, plus the sidecar text"

requirements-completed: []

coverage:
  - id: D1
    description: "decide agrees with an independent oracle: leak 0, strand 0 over 3426 enumerated and 5000 fuzzed cases, with all nine verdict families exercised in each set"
    requirement: "ZIP-03"
    verification:
      - kind: unit
        ref: "tests/test_operator_zip_differential.py#DecideOracleExhaustiveTest, tests/test_operator_zip_differential.py#DecideOracleFuzzTest"
        status: pass
    human_judgment: false
  - id: D2
    description: "The oracle imports only decide from operator_zip, never subjects, never re, and only data types from inventory"
    requirement: "ZIP-03"
    verification:
      - kind: unit
        ref: "tests/test_operator_zip_differential.py#ImportIndependenceTest"
        status: pass
    human_judgment: false
  - id: D3
    description: "Thirteen real inboxes, classified by the unchanged inventory code, give the same verdict from the oracle, ingest_zip.main and the literal expectation"
    requirement: "ZIP-03"
    verification:
      - kind: e2e
        ref: "tests/test_operator_zip_differential.py#RealClassificationFamiliesTest"
        status: pass
    human_judgment: false
  - id: D4
    description: "--file contract: usage exits 2; pre-scan refusals and run failures exit 1 with one line and write nothing; renderer faults never escape main; nothing identifying reaches output or the sidecar; the import graph holds no database, staging or process module"
    requirement: "ZIP-01"
    verification:
      - kind: e2e
        ref: "tests/test_operator_zip_cli.py#IngestFileCliContractTest"
        status: pass
      - kind: unit
        ref: "tests/test_operator_zip_cli.py#IngestImportPolicyTest"
        status: pass
    human_judgment: false

duration: 15min
completed: 2026-11-10
status: complete
---

# Phase 8 Plan 02: Differential Oracle and `--file` CLI Contract Summary

**An independent oracle, written from the CONTEXT decisions alone with slicing and a literal 36-character alphabet, agrees with `operator_zip.decide` on 3426 enumerated and 5000 seeded-fuzz cases (leak 0, strand 0). Thirteen real inboxes decide identically through the real classification and `ingest_zip.main`. All 13 listed decision mutants are caught, as measured. The `--file` exit, redaction and import contract is pinned with no production change.**

## Performance

- **Duration:** about 15 min
- **Started:** 2026-11-10T06:28Z
- **Completed:** 2026-11-10T06:43Z
- **Tasks:** 3 of 3
- **Files modified:** 2 (1 created, 1 extended); no production file changed

## Accomplishments

### Task 1: oracle, enumeration and fuzz (D-148, D-149, D-150)

The oracle was written from the decisions before `decide`'s body was read, then compared. It agreed on the first run, so no defect was found and `vicmap_acquire/operator_zip.py` is unchanged.

Measured counts (oracle families, all with leak 0 and strand 0):

| Family | Exhaustive (3426) | Fuzz (5000, SEED 20261110) |
|---|---:|---:|
| accept | 8 | 90 |
| zip_filename_invalid | 123 | 2170 |
| zip_order_id_mismatch | 3 | 1102 |
| zip_order_not_in_inbox | 2 | 484 |
| zip_order_downloadable | 548 | 42 |
| zip_order_no_ready_notification | 548 | 44 |
| zip_order_issue | 548 | 47 |
| zip_order_needs_review | 1644 | 988 |
| zip_order_newer_unauthenticated | 2 | 33 |

The exhaustive set breaks down as follows:
- 3288 structured cases: 6 statuses × selected set/None × expiry set/None × 137 note sets (empty, 16 singles, 120 pairs);
- 125 filename cases: 25 adversarial names × 5 requested values;
- 13 edge cases:
  - no rows, a row for another order, a duplicate row, two rows of which one is for another order;
  - a plain-str `earlier_order_issue` note, and the plain-str statuses `"downloadable"` and `"EXPIRED"`;
  - bytes, None and `Path` passed as the filename;
  - three accepts with each combination of existing-artifact flags.

The adversarial pool covers the plan's 16 names plus `ORDER_`, `.Zip`, Arabic-Indic digits, a KELVIN SIGN (U+212A, which `re.IGNORECASE` folds into `[A-Z]`), an embedded space, `.zi`, a double underscore, an embedded newline, and a missing dot.

### Task 2: thirteen real-classification families

Each inbox goes through `run_baseline.scan_inventory` with a fake graph. The real row set is checked for the intended note, then decided by the oracle, then run through `ingest_zip.main` on a fresh fake graph. The three verdicts must agree.

Fixture shape → the note the real scan produced (as observed in the scan output):

| Family | Fixture | Real row | Verdict |
|---|---|---|---|
| F1 | ready 08-19, unsigned link | expired, no notes | accept |
| F2 | F1 + ready 08-25 with two archive links | anomaly candidate_ambiguous on the 08-25 mail, fallback_used | needs_review |
| F3 | ready 08-18 with two links + F1 | anomaly candidate_ambiguous on the 08-18 mail | needs_review |
| F4 | F1 + ready 08-25 linking to `another-bucket/` | anomaly link_not_allowlisted on the 08-25 mail | needs_review |
| F5 | F1 + ready 08-25 naming Order_ZZZ999.zip | anomaly order_id_mismatch on the 08-25 mail | needs_review |
| F6 | allow_order_id_mismatch = true, only ready names Order_ZZZ999.zip | note order_id_mismatch on the selected mail | needs_review |
| F7 | ready 11-09 with `?unexpected=1` | link_expires_at None, anomaly link_expiry_unparseable on the selected mail | needs_review |
| F8 | issue 08-18 + F1 | note earlier_order_issue on the issue mail | accept |
| F9 | F1 + dkim=fail ready 08-25 | note newer_unauthenticated_message on the 08-25 mail | newer_unauthenticated |
| F10 | ready 11-09 | downloadable | downloadable |
| F11 | F1 + issue 08-20 | order_issue | order_issue |
| F12 | confirmation 08-18 only | no_ready_notification | no_ready_notification |
| F13 | ready 08-19 for ZZZ999 only | no TRC001 row | not_in_inbox |

- **Accepting families:** exit 0, one `operator_zip_ingested` line, and the fingerprint is that of the oracle's selected ready message.
- **Refusing families:** exit 1, one stderr line carrying order_id TRC001, empty stdout, and no `Order_` entry under artifacts/.

### Decision mutants (D-148, measured)

The 13 mutants were run by `run_mutants.py` in the scratchpad. Each is a patched copy of `operator_zip.py` loaded as its own module. Every replacement is asserted to apply exactly once, so a no-op mutant cannot pass silently. Each mutant runs through `_run_cases` and through both test modules, with `decide` patched in `vicmap_acquire.operator_zip` (and so in `ingest_zip.main`) and in the test module. Final measurement against the committed tests: the baseline ran 26 tests with 0 failing.

| Mutant | Change | Exhaustive disagreements | Fuzz disagreements | Failing tests |
|---|---|---:|---:|---|
| m1 | drop the anomalies check | 52/3426 | 64/5000 | 6: Exhaustive, Fuzz, families F2, F3, F4, F5 |
| m2 | CANDIDATE_AMBIGUOUS in the allowlist | 3 | 4 | 2: Exhaustive, Fuzz |
| m3 | accept on NEWER_UNAUTHENTICATED_MESSAGE | 2 | 33 | 3: Exhaustive, Fuzz, family F9 |
| m4 | DOWNLOADABLE eligible | 548 | 42 | 6: Exhaustive, Fuzz, family F10, IngestFileTracerTest downloadable, CliContract failing-failure-renderer, CliContract redaction canary |
| m5 | accept with selected_message None | 4 | 29 | 2: Exhaustive, Fuzz |
| m6 | ignore requested_order_id | 3 | 1102 | 2: Exhaustive, Fuzz |
| m7 | re.match instead of fullmatch | 15 | 128 | 2: Exhaustive, Fuzz |
| m8 | re.IGNORECASE | 30 | 252 | 2: Exhaustive, Fuzz |
| m9 | accept a `.ZIP` suffix | 5 | 30 | 2: Exhaustive, Fuzz |
| m10 | archive flags always False | 4 | 74 | 2: Exhaustive, Fuzz |
| m11 | non-OrderStatus treated as EXPIRED | 10 | 96 | 2: Exhaustive, Fuzz |
| m12 | accept link_expires_at None | 4 | 41 | 2: Exhaustive, Fuzz |
| m13 | newer-unauthenticated before needs-review | 62 | 77 | 2: Exhaustive, Fuzz |

**Caught: 13/13.** The m12 mutant does not flip F7, because F7 also carries the link_expiry_unparseable anomaly, which still blocks; the oracle sets catch it. After Task 2, `git status --porcelain` showed only the committed test file. No mutant file was ever written under vicmap_acquire/ or tests/.

### Task 3: `--file` CLI contract (D-144, D-145, D-146)

IngestFileCliContractTest (11 tests):
- **Usage.** `--file` alone and `--order` alone exit 2 with empty stdout and no canary in stderr. `--help` exits 0 and names both options.
- **Refusals before any scan**, each with `_raising_factory` as the graph factory:
  - a missing config gives config_invalid;
  - `order_trc001.zip` gives zip_filename_invalid, with no order_id key and no `.zip` in the line;
  - `--order TRC002` gives zip_order_id_mismatch with order_id TRC001, and "TRC002" appears nowhere in the output;
  - text bytes give zip_not_a_zip.
- **Run failures.** graph_auth_failed, mailbox_access_failed and graph_scan_failed (the scan fails on its first fetch) each leave no `Order_` or `.vicmap-download-` entry, and the source bytes are unchanged. A RuntimeError("CANARY-SECRET") gives internal_failure without its text.
- **Renderer faults.**
  - `render_failure` raising OSError on a refusal, a pre-scan refusal or a run failure: main returns 1.
  - `render_success` raising: main returns 1, and the artifact and sidecar stay in place.
- **Redaction canary.** The source sits in `CANARY-PATH-<uuid>`, the Graph ID is `CANARY-GRAPH-ID-TRC001`, and the link carries `CANARY-URL-TRC001`. Neither the accept run nor the refuse run (2026-08-20, downloadable) prints CANARY, amazonaws, cl-isd-prd, `.zip` or any temp path. The sidecar contains no CANARY, `/`, `.zip`, amazonaws or cl-isd-prd, and its fingerprint is that of the canary Graph ID.

IngestImportPolicyTest (3 tests):
- An isolated `-I` interpreter importing `ingest_zip` or `vicmap_acquire.operator_zip` loads none of the 9 forbidden modules. A positive probe checks the import really happened (run_baseline / vicmap_acquire.inventory present).
- The AST of operator_zip.py imports neither read_mailbox, run_baseline nor ingest_zip.
- The scanner can catch a CLI import.

The tests also had to be shown able to fail. 7 CLI mutants were run in a scratch copy of the tree (`cli_mutants.sh`; the repository was never edited), and all 7 were caught:

| Mutant | Change | Failing tests |
|---|---|---|
| c1 | render_failure unguarded | 1 (failing-failure-renderer) |
| c2 | GraphFailure mapped to internal_failure | 3 subtests (each graph reason) |
| c3 | ingest_zip imports subprocess | 1 subtest (subprocess) |
| c4 | a render_success fault escapes main | 1 (failing-success-renderer) |
| c5 | missing --order/--file not enforced | 2 subtests |
| c6 | the requested --order value echoed to stderr | 5 (mismatch, name, not-a-zip, tracer, canary) |
| c7 | ingest_zip imports vicmap_acquire.staging | 5 subtests (psycopg, subprocess, staging, discovery, manifest) |

## Task Commits

1. **Task 1: oracle, exhaustive enumeration and seeded fuzz** - `999b8bb` (test)
2. **Task 2: thirteen real-classification families, mutants measured** - `98e03a1` (test)
3. **Task 3: `--file` CLI contract, redaction canary and import graph** - `3535e87` (test)

**Plan metadata:** see the final docs(08-02) commit.

## Test Counts

- Task 1 verify (`tests.test_operator_zip_differential`): 8 tests, OK.
- Task 2 verify (`tests.test_operator_zip_differential tests.test_operator_zip_cli`): 12 tests, OK.
- Task 3 verify (`tests.test_operator_zip_cli`): 16 tests, OK. The output names IngestFileTracerTest (2), IngestFileCliContractTest (11) and IngestImportPolicyTest (3).
- Full suite (`nix develop path:. -c python -m unittest discover -s tests -p 'test_*.py'`): **1276 tests, OK, 0 skipped**. That is 1252 at the plan's base plus 24 new: 10 differential and 14 CLI.

## Decisions Made

- **No production change.** Neither `decide` nor `ingest_zip.py` needed a fix. The oracle and every contract test agreed with 08-01's code. Their power to fail is shown by 13 decision mutants and 7 CLI mutants, all measured as caught.
- **Edge cases beyond the plan's minimum.** These are additions, not relaxations: non-str filenames (bytes, None, Path), the plain-str statuses `"downloadable"` and `"EXPIRED"`, a KELVIN SIGN name (which an IGNORECASE regex would accept), and accepts with each combination of existing flags.
- **Requirements.** Following the orchestrator's instruction, ZIP-01 and ZIP-03 are not marked complete.

## Deviations from Plan

**1. [Rule 2 - Test robustness] `_verdict` reads the carried message with getattr**
- **Found during:** Task 2 (mutant m5)
- **Issue:** A mutant that accepts with `selected_message None` builds a ZipAccept whose `ready_message` is None. `_verdict` would then raise AttributeError instead of recording a leak.
- **Fix:** `getattr(result.ready_message, "graph_message_id", None)`. The mismatch is now counted as a leak, not a crash.
- **Files modified:** tests/test_operator_zip_differential.py
- **Committed in:** 98e03a1

**2. [Coverage] Three existing-flag accept cases added to the exhaustive edge set**
- **Found during:** Task 2 (mutant m10)
- **Issue:** In the first measurement, m10 (archive flags always False) disagreed on only 1 of the enumerated cases. That was correct but thin.
- **Fix:** Added three accepts, one for each existing-flag combination. m10 now disagrees on 4 enumerated cases. The exhaustive total went from 3423 (the figure in Task 1's commit message) to 3426.
- **Files modified:** tests/test_operator_zip_differential.py
- **Committed in:** 98e03a1

**Total deviations:** 2, both test-side. **Impact on plan:** none on scope. The 3288 structured cases are exactly as specified.

## TDD Notes

- `decide` and `ingest_zip.main` already existed from 08-01, so these contract and oracle tests passed on first run. There was no RED commit to make.
- The tests' power to fail was proven by mutation instead. All mutants ran only in scratch copies (`/tmp/claude-1000/-home-brendon-Development-vicmap-database/073d94bd-2437-4a20-8a30-df3f9506b11d/scratchpad/`) and were never committed.

## Issues Encountered

- A patched module loaded with `importlib.util.spec_from_file_location` must be registered in `sys.modules` before `exec_module`; otherwise `@dataclass` fails. This affected the scratch script only.
- The first draft of CLI mutant c6 called `sys.stderr` without importing sys. It failed for the wrong reason (internal_failure), so it was fixed to really echo the value and re-measured: still caught, by 5 tests.
- The full suite's pre-existing live tests print `database_identity` lines, which show host, port and role but no credentials. This plan adds no database code and never connects.

## Known Stubs

None.

## Threat Flags

None. The plan adds tests only. No new endpoint, file access pattern or trust boundary.

## Next Phase Readiness

- Plan 08-03, which inserts the D-137 archive step before the `os.link`, can rely on `existing_zip`/`existing_sidecar` being passed through `decide` unchanged on every accept. m10 is caught by 4 enumerated cases and 74 fuzz cases.
- Plan 08-04 (drop folder) can reuse `_run_cases` and `ADVERSARIAL_FILENAMES` for its file-name screening, and the redaction canary pattern for `zip_drop_file_ignored`.

## Self-Check: PASSED

- FOUND: tests/test_operator_zip_differential.py, tests/test_operator_zip_cli.py
- FOUND: 999b8bb, 98e03a1 and 3535e87 are ancestors of HEAD
