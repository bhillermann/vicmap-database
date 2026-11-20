---
phase: 09-batch-orchestrator
plan: 02
subsystem: batch
tags: [batch, differential-oracle, fuzz, mutants, acknowledgement, in-01, exit-code]
status: complete

requires:
  - phase: 09-batch-orchestrator
    plan: 01
    provides: batch_plan.decide_action, order_plan, select_orders, exit_code, run_result, RunFailure and the batch_review_ack_unmatched reason
  - phase: 06-inventory
    provides: InventoryResult, OrderInventory, MessageNote and the closed OrderStatus/InventoryNote enums
provides:
  - batch_plan.apply_acknowledgements(result, acknowledgements, *, fingerprint_hex_chars), the pure D-156 pre-pass, ready for Plan 09-09 to wire to --accept-review
  - tests/test_batch_differential.py, an independent oracle for decide_action, order_plan, select_orders, exit_code/run_result and apply_acknowledgements, with an ast import-independence test
  - tests/test_batch_plan.py AcknowledgementTest, 14 literal anchors for the pre-pass
affects: [09-08, 09-09, 09-11]

actuals:
  tokens: 14789
  tasks: 2
  commits: 2

plan_head_before: 42d08fac99cfa34be1be113f13a35f45c71a93f7
plan_head_after: 86d0e98f9a85ea6cd64ba0418fabd857c71e6a10
commits: 2

tech-stack:
  added: []
  patterns:
    - "The oracle judges statuses and notes by `type(x) is OrderStatus/InventoryNote/MessageNote` and `.value` against literal string tables, and computes fingerprints with hashlib, not evidence.fingerprint"
    - "Every `_run_*` helper takes the callable under test, so scratch mutants run through the same cases; mutants are patched copies of one function executed in a copy of batch_plan's globals, so they share the real classes"
    - "Acknowledgement results are compared by object identity, not ==, because a plain-str lookalike note compares equal to the real enum member"

key-files:
  created:
    - tests/test_batch_differential.py
  modified:
    - vicmap_acquire/batch_plan.py
    - tests/test_batch_plan.py

key-decisions:
  - "The oracle models 09-01's stricter D-155 fallback hold from the decision text ('an older email's link is never used'): fallback_used True holds as needs_review_fallback, and any value that is not exactly False holds as needs_review_anomaly. Such rows are kept in both the enumeration and the fuzz, and mutant 6 shows the oracle catches a decide_action that lets them download"
  - "apply_acknowledgements raises batch_review_ack_unmatched for a malformed acknowledgement (not a 2-tuple of str), for a fingerprint that is not lowercase hex of exactly fingerprint_hex_chars, and for an order listed more than once in the scan, as well as for the plan's three cases. All of these fail closed"
  - "Notes are dropped by type check (`_note_value(note) is NEWER_UNAUTHENTICATED_MESSAGE`), never by equality or hashing, so a plain-str lookalike note can never be removed or acknowledged"
  - "With no acknowledgements the function returns the input result object itself and an empty mapping"
  - "BATCH-07 and OPS-02 are left unmarked in REQUIREMENTS.md. This plan proves their pure decisions; the CLI exit path, recognition, crash-window recovery and the live skip are wired and closed by later Phase 9 plans"

patterns-established:
  - "Batch differential: structured enumeration (59200) + seeded fuzz (5000) for decide; 5000 seeded cases each for order, filter and acknowledgement; every status subset for exit; branch floors asserted so the generators cannot silently stop reaching a family"

requirements-completed: []

coverage:
  - id: D1
    description: "decide_action agrees with an independent oracle: leak 0, strand 0 over 59200 enumerated and 5000 fuzzed cases, all 11 verdict families reached in each set (fuzz floor 50 per family)"
    requirement: OPS-02
    verification:
      - kind: unit
        ref: "tests/test_batch_differential.py#DecisionOracleTest"
        status: pass
      - kind: unit
        ref: "tests/test_batch_differential.py#DecisionOracleAnchorTest"
        status: pass
    human_judgment: false
  - id: D2
    description: "exit_code and run_result agree with the D-164 oracle over all 256 status subsets, with the drop-folder flag both ways, in order and reversed-and-doubled (1024 cases)"
    requirement: BATCH-07
    verification:
      - kind: unit
        ref: "tests/test_batch_differential.py#ExitCodeOracleTest"
        status: pass
    human_judgment: false
  - id: D3
    description: "order_plan (D-158) and select_orders (D-157) agree with the oracle over 5000 seeded plans each (150 plans with expiry ties, 833 filters naming an unscanned order)"
    requirement: OPS-02
    verification:
      - kind: unit
        ref: "tests/test_batch_differential.py#OrderingOracleTest"
        status: pass
    human_judgment: false
  - id: D4
    description: "apply_acknowledgements clears an IN-01 hold only for exact, full-length fingerprints of every flagged message; agrees with the oracle over 5000 seeded cases (1063 holds cleared, 559 partially acknowledged, 2985 refused)"
    requirement: OPS-02
    verification:
      - kind: unit
        ref: "tests/test_batch_plan.py#AcknowledgementTest"
        status: pass
      - kind: unit
        ref: "tests/test_batch_differential.py#AcknowledgementOracleTest"
        status: pass
    human_judgment: false
  - id: D5
    description: "The oracle is independent: ast proves only the six functions under test and input data types come from batch_plan; no CLEAN_NOTES, LOADING_ACTIONS, no_op_outcome, re or operator_zip"
    requirement: OPS-02
    verification:
      - kind: unit
        ref: "tests/test_batch_differential.py#ImportIndependenceTest"
        status: pass
    human_judgment: false

duration: 15min
completed: 2026-11-20
---

# Phase 9 Plan 02: Batch Decision Oracle and D-156 Acknowledgement Summary

**An exact-match `--accept-review` pre-pass (`apply_acknowledgements`), plus an independent oracle that checks the batch's five decision functions. The oracle agrees with leak 0 and strand 0 on 59200 enumerated and 20000+ seeded cases, and all 14 measured mutants are caught.**

## Performance

- **Duration:** about 15 min
- **Started:** 2026-11-20T09:15:49Z
- **Completed:** 2026-11-20T09:31Z
- **Tasks:** 2
- **Files modified:** 3 (1 created)

## Accomplishments

- `vicmap_acquire/batch_plan.py` has a new function, `apply_acknowledgements`.
  - It removes a row's `newer_unauthenticated_message` notes only when every one of them is acknowledged by its exact message fingerprint, at exactly `fingerprint_hex_chars` characters. Two newer messages need two acknowledgements.
  - It never changes the row's status, selection, link expiry, fallback or anomalies, so an acknowledgement can never select or trust the unauthenticated message (PROHIB-36).
  - It raises `batch_review_ack_unmatched` for a stale, partial, foreign or malformed flag.
- `tests/test_batch_differential.py` is new. It holds an oracle re-derived from D-94/95, D-154 to D-159, D-164 and IN-01 using literal string tables. The code agrees with it everywhere:
  - `decide_action`: 59200 structured cases and 5000 fuzz cases.
  - `order_plan` and `select_orders`: 5000 seeded plans each.
  - `exit_code` and `run_result`: 1024 subset cases.
  - `apply_acknowledgements`: 5000 seeded cases.
- There are literal anchors for each oracle, so the oracle is itself checked against the CONTEXT text.
- An `ast` test enforces the oracle's independence.

## Task Commits

1. **Task 1 (tracer): `apply_acknowledgements`, plus the oracle skeleton agreeing on the structured enumeration.** `b950767` (feat)
   - The tracer gate re-ran the automated verify after the commit and it passed, so expansion went ahead.
2. **Task 2: oracles for ordering, filter, exit code and acknowledgement, the seeded fuzz and the measured mutants.** `86d0e98` (test)

## Measured Mutants

The mutants were run from `/tmp/claude-1000/-home-brendon-Development-vicmap-database/073d94bd-2437-4a20-8a30-df3f9506b11d/scratchpad/mutants_0902.py`. Nothing was committed. Each mutant is either a patched copy of one `batch_plan` function, executed in a copy of the module's globals, or a wrapper around the real function. Every mutant runs through the same `_run_*` helpers and the same cases as the committed tests.

The control run of the unmodified functions scored leak 0 and strand 0 on all six case sets. Counts below are as measured on the final committed generators. In the decide rows, the leak and strand columns read as "enumeration + fuzz".

| # | Mutant | Cases | Leak | Strand |
|---|--------|-------|------|--------|
| 1 | Skip ignores the fingerprint match (D-159) | decide 59200 + 5000 | 16 + 115 | 0 + 0 |
| 2 | Skip ignores `published` (D-159) | decide 59200 + 5000 | 16 + 177 | 0 + 0 |
| 3 | Recognising wins over a hold (rows 6-7 checked before rows 4-5) | decide 59200 + 5000 | 1752 + 713 | 0 + 0 |
| 4 | The IN-01 note is ignored | decide 59200 + 5000 | 80 + 186 | 0 + 0 |
| 5 | Anomalies are ignored for downloadable rows | decide 59200 + 5000 | 80 + 155 | 0 + 0 |
| 6 | `fallback_used` lets the order download (D-155) | decide 59200 + 5000 | 160 + 333 | 0 + 0 |
| 7 | Expired rows download | decide 59200 + 5000 | 24 + 147 | 0 + 0 |
| 8 | Downloadable rows wait | decide 59200 + 5000 | 0 + 0 | 24 + 178 |
| 9 | D-158 order reversed (a) / downloadable and expired groups swapped (b) | order 5000 | 3987 / 664 | 0 / 0 |
| 10 | Exit code ignores `skipped_disk_space` | exit 1024 | 128 | 0 |
| 11 | Exit code counts `waiting_for_zip` or `held_for_review` as a failure | exit 1024 | 0 | 96 |
| 12 | Acknowledgement matches by prefix | ack 5000 | 901 | 0 |
| 13 | Acknowledgement clears every IN-01 note when one is matched | ack 5000 | 533 | 0 |
| 14 | `select_orders` turns a held or waiting row into a loading one | select 5000 | 2355 | 0 |

Every row's total is above zero. Mutants 8 and 11 fail closed, so they show up only as strands, which is the direction the accounting expects. The other twelve show up as leaks.

## Files Created/Modified

- `vicmap_acquire/batch_plan.py`:
  - adds `apply_acknowledgements` and the `_is_flagged_note` helper;
  - adds the imports `dataclasses.replace`, `typing.Mapping` and `InventoryResult`.
- `tests/test_batch_plan.py`:
  - adds AcknowledgementTest (14 tests);
  - adds the three new imports to the module import-set pin.
- `tests/test_batch_differential.py` (new), 26 tests:
  - DecisionOracleTest (2), OrderingOracleTest (2), ExitCodeOracleTest (1) and AcknowledgementOracleTest (1);
  - DecisionOracleAnchorTest (10), OtherOracleAnchorTest (5) and ImportIndependenceTest (5).

## Decisions Made

See `key-decisions` in the frontmatter. The orchestrator's note on 09-01's stricter fallback hold was handled as follows.
- The oracle derives the rule from D-155's text ("an older email's link is never used"). It does not copy `decide_action`.
- Rows with `fallback_used` True or non-bool (`None`, `0`) stay in both generators. They are not excluded.
- `batch_plan.py`'s decision code was not changed to match the oracle.

**Independence caveat:** unlike Phase 8's oracle, this one was written after reading `decide_action`'s body, because the plan's read_first list includes `batch_plan.py`. Two things keep it independent in substance:
- it is built only from the CONTEXT/RESEARCH decision text, with its own tables and structure;
- the import-independence test guarantees it shares no helper with the code.

The 14 mutants show that it detects real deviations.

## Deviations from Plan

### Auto-fixed Issues

**1. [Rule 2 - Security] Flagged notes are removed by type check, not by equality.**
- **Found during:** Task 1
- **Issue:** The first draft dropped notes by membership in a dict keyed by note. `MessageNote` is a frozen dataclass, and a plain-str lookalike note (`"newer_unauthenticated_message"`) compares equal to the real enum member. Removal could therefore depend on hashing details, not on the D-156 type rule.
- **Fix:** Notes are kept or dropped by `_is_flagged_note`, an exact-type check, and fingerprints are collected into a set of strings. This is pinned by `test_a_lookalike_note_is_never_acknowledged`. The oracle compares results by identity, so the check cannot be hidden by `==`.
- **Files modified:** `vicmap_acquire/batch_plan.py`
- **Committed in:** `b950767` (fixed before the commit)

**2. [Rule 2 - Robustness] The fuzz was rebalanced so every verdict family is drawn often.**
- **Found during:** Task 2
- **Issue:** The first seeded fuzz drew 3468 of 5000 cases as anomaly holds. Each acting family got only 10 to 33 cases.
- **Fix:** The fuzz is weighted toward processable statuses, clean notes and `fallback_used=False`, with impostors still present. It now draws 50 to 3120 cases per family, and the test asserts a floor of 50 per family. All mutant counts above were measured after this change.
- **Files modified:** `tests/test_batch_differential.py`
- **Committed in:** `86d0e98`

**3. [Scope note] `run_result` is a sixth imported function.**
- The plan's import rule lists five functions under test. Its ExitCodeOracleTest behaviour also compares `run_result`, so the allowed import set holds six functions plus the input data types. Everything the plan forbids is still forbidden.

---

**Total deviations:** 2 auto-fixed (both Rule 2), plus 1 scope note.
**Impact on plan:** None of these widens scope. The decision code from 09-01 needed no change: the oracle and the code agreed on every case on the first run.

## Issues Encountered

- The `nix develop` shellHook printed a 1Password lookup failure for the loader credential reference during the scratch mutant run. No credential value was printed. It did not affect the results.

## Known Stubs

None.

## Threat Flags

None. The changes add no network endpoint, database path, file access or credential handling. `apply_acknowledgements` is pure, and its mitigations (T-09-06, T-09-07) are the ones the plan registered.

## User Setup Required

None.

## Next Phase Readiness

- Plan 09-09 can wire `--accept-review ORDER:FP`:
  - parse it into `(order_id, fingerprint)` tuples;
  - call `apply_acknowledgements` on the scan result before `decide_action`;
  - write the returned mapping to `run_orders.review_ack`;
  - render the `RunFailure` as a run-level failure before any order runs.
- `fingerprint_hex_chars` must be the configured `[evidence]` fingerprint length, the same one the IN-01 report shows.

## Self-Check: PASSED

- The 3 key files exist.
- Commits `b950767` and `86d0e98` are ancestors of HEAD.
- Both task verify commands end in `OK`.
- The acceptance greps match the plan:
  - `def apply_acknowledgements(` appears once in `batch_plan.py`;
  - `test_batch_differential.py` imports no `re`;
  - `batch_plan.py` contains no `startswith`;
  - `batch_plan.py` contains no driver word;
  - `CASE_COUNT = 5000` appears once.
- Full suite: 1513 tests, OK, none skipped (baseline 1473, +14 AcknowledgementTest, +26 differential).

---
*Phase: 09-batch-orchestrator*
*Completed: 2026-11-20*
