---
phase: 10-baseline-completion-report
plan: 04
subsystem: baseline-completion-check
tags: [differential-oracle, completion-verdict, mutants, rpt-04, prohib-43, d-183, d-184, d-186, d-187, d-189]
status: complete

requires:
  - phase: 10-01
    provides: decide_order, estimate_state, completion_exit_code and the input record types
provides:
  - "tests/test_completion_differential.py: an oracle re-derived from D-182..D-190 with its own literal tables, a structured enumeration (about 31,000 orders), a 5000-case seeded fuzz, anchors, and an ast import-independence check"
  - "completion.py hardened: a reader proof handed over without a successful login is never complete"
affects: [10-05]

actuals:
  tokens: 13800
  tasks: 2
  commits: 3

plan_head_before: 78994542030449ffe6991313949886c99af89e85
plan_head_after: b741bc84fa7e3b7aac4fb9e3cf94f8478d5ac179
commits: 3

tech-stack:
  added: []
  patterns:
    - "Oracle judged by .value strings and exact types, with exact Fraction arithmetic for the 5 percent tolerance (the code uses integer arithmetic)"
    - "Every _run_* helper takes the callable under test; _disagreement_counts(decide_fn, estimate_fn, exit_fn) lets a scratch script run mutants through identical cases"

key-files:
  created:
    - tests/test_completion_differential.py
  modified:
    - vicmap_acquire/completion.py

key-decisions:
  - "A reader proof is evidence only when the reader login in this run was ok; any other login with a proof present is reader_login_failed (never complete)"
  - "Notes on an incomplete published-path order, and a table with no proof counting as estimate unavailable, are 10-01 interpretations the CONTEXT text is silent on; the oracle encodes them and this summary flags them"

requirements-completed: []  # RPT-04 closes with the 10-05 live proof

coverage:
  - id: D1
    description: "decide_order, estimate_state and completion_exit_code agree with an independent oracle with leak 0, strand 0 and no other disagreement over the full enumeration and the seeded fuzz"
    requirement: RPT-04
    verification:
      - kind: unit
        ref: "tests/test_completion_differential.py#DecisionOracleTest.test_one_table_published_path_enumeration_agrees"
        status: pass
      - kind: unit
        ref: "tests/test_completion_differential.py#NoDeliveryOracleTest"
        status: pass
      - kind: unit
        ref: "tests/test_completion_differential.py#MultiTableOracleTest"
        status: pass
      - kind: unit
        ref: "tests/test_completion_differential.py#FuzzOracleTest.test_seeded_fuzz_agrees"
        status: pass
    human_judgment: false
  - id: D2
    description: "The 5 percent boundary, the empty cases, the ordering and the exit rule are pinned by literal anchors for both the code and the oracle"
    requirement: RPT-04
    verification:
      - kind: unit
        ref: "tests/test_completion_differential.py#DecisionOracleAnchorTest"
        status: pass
      - kind: unit
        ref: "tests/test_completion_differential.py#ExitCodeOracleTest"
        status: pass
      - kind: unit
        ref: "tests/test_completion_differential.py#EstimateOracleTest.test_boundaries_agree"
        status: pass
    human_judgment: false
  - id: D3
    description: "The oracle cannot share the code's blind spot: the file imports only the functions under test and the input record types from completion"
    requirement: RPT-04
    verification:
      - kind: unit
        ref: "tests/test_completion_differential.py#ImportIndependenceTest"
        status: pass
    human_judgment: false
  - id: D4
    description: "A reader proof without a successful login is never complete"
    requirement: RPT-04
    verification:
      - kind: unit
        ref: "tests/test_completion_differential.py#ReaderNotRunTest"
        status: pass
    human_judgment: false

metrics:
  duration: 35min
  completed: 2026-11-27
---

# Phase 10 Plan 04: Completion Verdict Differential Oracle Summary

**An oracle written from the CONTEXT text (D-182..D-190) with its own literal tables agrees with `decide_order`, `estimate_state` and `completion_exit_code` on about 31,000 enumerated orders and a 5000-case seeded fuzz with leak 0, strand 0 and no other disagreement; all twelve scratch mutants are caught; the oracle found one hardening defect, now fixed.**

## Performance

- **Duration:** about 35 min
- **Tasks:** 2 of 2 (a tracer, then the full enumeration)
- **Files:** 1 created, 1 modified (4 lines)
- **Full suite:** 2059 tests OK (2027 after 10-03, 32 added)

## Accomplishments

- Tracer: `_oracle_decide`, `_oracle_estimate` and `_oracle_exit` (plus `_oracle_table_reason`, `_oracle_no_delivery`) agreed with the code on the first run of the one-table enumeration, with no disagreement of any kind.
- The oracle compares eight fields per order: completion, reason, action, notes, each table's name and first failing reason (in target-table order), readable count, the collision table and owner, the scan status and the reader login.
- Case sets (all deterministic):

| Set | Cases | Result |
|-----|-------|--------|
| One-table published path (live same/other/none, five proof kinds, write True/False/None, eight estimate states, four fingerprint cases, two last-run variants; login failed; no marker) | 2940 | leak 0, strand 0, other 0 |
| No published delivery (26 run rows, five table sets, with and without a last delivery, both statuses, two reader values) | 1040 | leak 0, strand 0, other 0 |
| Two- and three-table orders (ten per-table states; every name permutation; sorted, reversed and shuffled ledger listing) | 26400 | leak 0, strand 0, other 0 |
| `estimate_state` boundaries (loaded None, 0, 1, 7, 100, 4234793 around the exact 5 percent edge) | 55 | leak 0, strand 0, other 0 |
| `completion_exit_code` (every tuple of zero to four verdicts from a pool of six) | 1555 | leak 0, strand 0, other 0 |
| Seeded fuzz (`SEED = 20261127`, one to four tables, random markers, half markers, OIDs, proofs, estimates, run rows, fingerprints) | 5000 | leak 0, strand 0 (`STRAND_BASELINE = 0`), other 0 |

- Fuzz verdict mix (so the run is not vacuous): complete 2640; row_estimate_mismatch 375; blocked_by_collision 247; reader_query_failed 250; no_publication_marker 230; table_replaced_since_publication 191; table_missing 188; reader_login_failed 175; write_not_denied 168; held_for_review 154; ledger_published_tables_missing 105; waiting_for_zip 61; skipped_disk_space 59; failed 57; select_denied 50; never_processed 50. Every reason is drawn at least 20 times (asserted).
- Anchors pin, for both the code and the oracle: loaded 100 with reltuples 105 and 95 matched, 106 and 94 mismatch, equal matched (D-186); an order owning no table is never complete under any run row; reltuples -1, None or a None loaded count is unavailable and a complete order stays complete with the `estimate_unavailable` note; the empty verdict tuple exits 1 (D-189); a ledger listing tables out of order gives the sorted verdict and table order; notes come back sorted; and one test per CONTEXT sentence (D-182, D-183, D-184, D-187).
- `ImportIndependenceTest` proves the file imports exactly the ten allowed names from `vicmap_acquire.completion` (never the enums, the tolerance constant, `in_scope_orders`, `run_completion_check`, `CompletionRuntime` or an underscore helper), never imports `completion` as a module, never touches `batch_plan`, `evidence` or `report`, and takes only `OrderStatus` from `inventory`.

## Mutants

The mutant script is `/tmp/claude-1000/-home-brendon-Development-vicmap-database/073d94bd-2437-4a20-8a30-df3f9506b11d/scratchpad/mutants_10_04.py` (not committed). It patches a weakened copy of the function under test into `completion` and runs `_disagreement_counts` over the same cases. The unmutated code scores 0/0/0.

| # | Mutant | decide | estimate | exit | Caught |
|---|--------|-------:|---------:|-----:|--------|
| 1 | ignore a missing marker | 7292 | 0 | 0 | yes |
| 2 | ignore a reader failure (proof failure and select_ok) | 6791 | 0 | 90 | yes |
| 3 | accept write_denied False or None | 11080 | 0 | 0 | yes |
| 4 | `<` instead of `<=` at the 5 percent boundary | 1285 | 3 | 0 | yes |
| 5 | treat reltuples -1 as a mismatch | 7087 | 9 | 26 | yes |
| 6 | treat reltuples -1 as a number (by magnitude) | 7065 | 9 | 26 | yes |
| 7 | let a newer delivery make an order incomplete | 665 | 0 | 26 | yes |
| 8 | let a failed last run override a readable published order | 1213 | 0 | 0 | yes |
| 9 | accept zero verdicts as exit 0 | 0 | 0 | 1 | yes |
| 10 | skip the OID comparison | 8222 | 0 | 0 | yes |
| 11 | ignore reader_login_failed | 4221 | 0 | 0 | yes |
| 12 | map waiting_for_zip to rerun_batch | 141 | 0 | 0 | yes |

All twelve are caught (counts are total disagreements, leak plus strand plus other, over all the case sets).

## Task Commits

1. **Task 1: Tracer, the oracle and the one-table enumeration** - `a461850` (test)
2. **Task 2 fix: a reader proof without a successful login is not complete** - `9ea0379` (fix)
3. **Task 2: no-delivery, multi-table, exit, fuzz, anchors, import independence** - `b741bc8` (test)

## Deviations from Plan

### Auto-fixed Issues

**1. [Rule 1 - Bug] `decide_order` treated a proof handed over with reader login `not_run` as a passing proof**
- **Found during:** Task 2 (`ReaderNotRunTest`, written from the CONTEXT text: complete needs a reader proof from a real login in this run, PROHIB-43)
- **Issue:** `_table_reason` rejected only `ReaderLogin.FAILED`. With login `not_run` and an otherwise perfect `TableReadProof`, the order came back `complete`. The production runtime never produces that pair (`not_run` appears only when no table has a marker, so the published path is unreachable), so this was a hardening gap rather than a live false "complete", but it is the one direction PROHIB-43 forbids.
- **Fix:** after the `proof is None` check, any login other than `ok` returns `reader_login_failed`. Every existing input (login ok, login failed, no reader) behaves as before; 92 tests in `tests/test_completion.py` and the full enumeration still pass.
- **Files modified:** `vicmap_acquire/completion.py` (4 lines)
- **Commit:** `9ea0379`

### Disagreements between 10-01's interpretation choices and the CONTEXT text

- **No disagreement proved a defect other than the one above.** The two interpretation choices 10-01 flagged are areas where the CONTEXT text is silent, so the oracle encodes them as stated rather than treating them as defects:
  - `estimate_unavailable` is noted for any published-path table with an unavailable estimate, including a table the reader returned no proof for, and notes are also computed for incomplete published-path orders (never for an order with no marker). D-183 and D-184 only speak of notes on a complete order. The notes never change a verdict.
  - `delivery_comparison_unavailable` is also noted when the order has no last published delivery at all. D-183 says nothing about this case.
- Where the text gives no reason name, the oracle pins what 10-01 chose: a missing proof is `reader_query_failed`; a failure code other than the three the reader reports, and `select_ok` false with no failure code, are `reader_query_failed`; a half marker (run timestamp without an OID, or the reverse) is no marker. All fail closed. Pattern 7 of 10-RESEARCH.md contradicts itself on mixed orders ("every owned table has a marker" yet "some table has no marker"); the oracle follows D-183 and the plan (a mixed order is on the published path and the first failing table in target-table order names the reason).
- The reason and action for a login that was `not_run` with no proof (reader `None`) are left to `reader_query_failed` / `check_reader_access`; `ReaderNotRunTest` pins only that the order is incomplete with action `check_reader_access`.

### Plan-order deviations (no behaviour change)

- The plan's task 2 puts the `completion.py` change last; the fix was committed before the test file so no commit has a failing test.
- A formatter reflowed the new test file; the commit holds the reflowed text.

## Known Stubs

None.

## Threat Flags

None. The change adds a test file and four lines of fail-closed logic; no new surface.

## Issues Encountered

None. No database, mailbox or network was touched.

## Next Phase Readiness

10-05 (the live proof) can rely on the verdict: it is proven against an independent oracle with zero leak and zero strand, and every listed mutant is caught.

## Self-Check: PASSED

- FOUND: tests/test_completion_differential.py, vicmap_acquire/completion.py
- FOUND commits: a461850, 9ea0379, b741bc8 (ancestors of HEAD)
- `python -m unittest discover -s tests -p 'test_*.py'`: 2059 tests OK
- `grep -c "^STRAND_BASELINE = 0"` prints 1; `grep -c "def _oracle_decide("` prints 1
