---
phase: 11-packaged-scheduled-run
plan: 05
subsystem: infra
tags: [retention, runs, filesystem, symlink-safety, differential-oracle, closed-vocabulary, operator-decision]

requires:
  - phase: 11-03
    provides: artifact_retention.py planners and guarded deleters, RetentionItem, prune_artifacts.py, the retention vocabulary and the differential oracle harness
  - phase: 11-06
    provides: RetentionContractTest, which classifies real prune_artifacts output
provides:
  - "vicmap_acquire/artifact_retention.py: parse_run_timestamp, plan_runs, delete_run_directory, KIND_RUN, KIND_TEMP, KEPT_LATEST_PROOF, PROOF_NAMES"
  - "prune_artifacts.py covers runs/<ORDER_ID>/<run_ts>/ and runs/<ORDER_ID>/.tmp-<run_ts>/ in the same locked pass, with the same dry-run default and --yes"
  - "evidence: run and temp retention kinds and the kept_latest_proof disposition (reason total stays 95)"
  - "RET-04 in REQUIREMENTS.md and ROADMAP.md; decision D-216 (runs/ retention proof rule)"
affects: [11-07, phase-12-wrapper]

plan_head_before: 353510290e98431e313b43474aa95d7157f7c4ab
plan_head_after: 03c1b9c4994422cebf88af0ccee3eb46c06dc39f

actuals:
  tokens: 22700
  tasks: 3
  commits: 4

tech-stack:
  added: []
  patterns:
    - "Descriptor-relative lstat decisions at two directory levels (runs/ then runs/<ORDER>/), no symlink ever followed"
    - "rmtree on a descriptor re-opened O_NOFOLLOW, so a swap after the re-check cannot redirect the delete"
    - "Oracle works from an abstract tree description with its own digit-slicing parser and its own implementation of the decided proof rule"

key-files:
  created: []
  modified:
    - vicmap_acquire/artifact_retention.py
    - prune_artifacts.py
    - vicmap_acquire/evidence.py
    - tests/test_artifact_retention.py
    - tests/test_artifact_retention_differential.py
    - tests/test_evidence.py
    - tests/test_prune_artifacts.py
    - tests/test_scheduled_contract.py
    - .planning/REQUIREMENTS.md
    - .planning/ROADMAP.md

key-decisions:
  - "D-216 (operator-selected 2026-12-04): option-keep-latest-proof. The newest run directory per order that holds only proof files is KEPT_LATEST_PROOF whatever its age; older proof-only run directories and old leftovers are would_delete"
  - "Proof-only means one or more entries, every one a regular file (lstat) with a proof name; an empty directory, a directory or symlink named like a proof file, or any extra file makes a run a leftover"
  - "Temp directories and anomalies are never the latest proof; a future-dated newest proof-only run is the latest proof"
  - "Anything at the runs/ top level that is not a plain file or an order-ID-named real directory is an anomaly, so a FIFO or socket is reported (stricter than the plan's directory-or-symlink wording)"
  - "delete_run_directory re-opens the order directory O_NOFOLLOW and calls shutil.rmtree(name, dir_fd=order_fd); the order directory is left in place"

patterns-established:
  - "Mutants run from an uncommitted scratch script that edits the module source text; deleter mutants run the hand-written deleter tests against the mutated function"

requirements-completed: [RET-04]

coverage:
  - id: D1
    description: "plan_runs reviews runs/<ORDER_ID>/<run_ts>/ and .tmp-<run_ts>/ at the real two-level layout; a run or temp directory is would_delete only when strictly more than N days old (exactly N kept, one microsecond older deleted, future-dated kept)"
    requirement: "RET-04"
    verification:
      - kind: unit
        ref: "tests/test_artifact_retention.py#PlanRunsAgeTest, PlanRunsLayoutTest"
        status: pass
      - kind: integration
        ref: "tests/test_artifact_retention_differential.py#DifferentialTest#test_the_enumerated_cases_agree, test_the_seeded_fuzz_agrees"
        status: pass
    human_judgment: false
  - id: D2
    description: "The D-216 proof rule: the newest proof-only run of each order is kept_latest_proof whatever its age; older proof-only runs and old leftovers are would_delete; empty, non-regular and extra-file directories are not proof"
    requirement: "RET-04"
    verification:
      - kind: unit
        ref: "tests/test_artifact_retention.py#KeepLatestProofTest"
        status: pass
      - kind: integration
        ref: "tests/test_artifact_retention_differential.py#DifferentialTest (oracle implements the rule independently)"
        status: pass
    human_judgment: false
  - id: D3
    description: "Anomalies (a non-order-ID directory or any link at the top level, any non-strict entry or link inside an order directory) are reported, never deleted, and the run exits 1 with retention_anomaly; plain files at the top level (.batch.lock) are ignored"
    requirement: "RET-04"
    verification:
      - kind: unit
        ref: "tests/test_artifact_retention.py#PlanRunsLayoutTest"
        status: pass
      - kind: integration
        ref: "tests/test_prune_artifacts.py#RunsRetentionTest#test_a_symlinked_order_directory_is_an_anomaly_and_never_followed"
        status: pass
    human_judgment: false
  - id: D4
    description: "delete_run_directory re-checks both names and both directories by lstat, returns False for a swapped order or run directory, removes only the run or temp directory, leaves the order directory, and turns an OSError into the path-free RetentionDeleteFailed"
    requirement: "RET-04"
    verification:
      - kind: unit
        ref: "tests/test_artifact_retention.py#DeleteRunDirectoryTest"
        status: pass
    human_judgment: false
  - id: D5
    description: "prune_artifacts lists runs/ by default and with --yes deletes exactly the would_delete run and temp directories under runs/.batch.lock with no database connection; a held lock refuses before runs/ is planned; the retention step classification stays ok or retention_anomaly"
    requirement: "RET-04"
    verification:
      - kind: integration
        ref: "tests/test_prune_artifacts.py#RunsRetentionTest"
        status: pass
      - kind: integration
        ref: "tests/test_scheduled_contract.py#RetentionContractTest"
        status: pass
    human_judgment: false
  - id: D6
    description: "Prohibition: a run directory younger than run_retention_days, or one while another process holds runs/.batch.lock, is never deleted"
    verification:
      - kind: unit
        ref: "tests/test_artifact_retention.py#PlanRunsAgeTest; tests/test_prune_artifacts.py#RunsRetentionTest#test_a_held_lock_refuses_before_runs_is_planned_or_touched"
        status: pass
    human_judgment: false
  - id: D7
    description: "Closed output: run and temp lines carry a validated name and a required order ID, no path; the new kinds and disposition are pinned in the vocabulary tests and the 95-reason total is unchanged"
    verification:
      - kind: unit
        ref: "tests/test_evidence.py#Phase11VocabularyTest"
        status: pass
    human_judgment: false
  - id: D8
    description: "RET-04 is defined with the decided rule and a Phase 11 traceability row; ROADMAP.md lists it"
    requirement: "RET-04"
    verification:
      - kind: command
        ref: "grep -c RET-04 .planning/REQUIREMENTS.md (3), grep -c RET-04 .planning/ROADMAP.md (1), grep -c 'Phase 11: 10' .planning/REQUIREMENTS.md (1)"
        status: pass
    human_judgment: false
  - id: D9
    description: "The operator's reading of the dry-run preview on the production host, and that keeping one proof-only run per order indefinitely is acceptable there"
    verification: []
    human_judgment: true
    rationale: "The dev-checkout preview deletes nothing today; whether the listing is clear and the retained-proof footprint is acceptable on the real host is the operator's judgment."

duration: 12 min
completed: 2026-12-04
status: complete
---

# Phase 11 Plan 05: Runs/ Retention Summary

**`prune_artifacts.py` now removes run directories and `.tmp-` extraction leftovers older than `run_retention_days` at the real `runs/<ORDER_ID>/<run_ts>/` layout, keeping each order's newest proof-only run forever (D-216), reporting every anomaly without deleting it, under the run lock with no database, with an independent oracle (zero leak, strand and other) and a 21-mutant table.**

## Performance

- **Duration:** 12 min
- **Started:** 2026-12-04T04:14:11Z
- **Completed:** 2026-12-04T04:26:39Z
- **Tasks:** 3 (Task 1 was the operator decision gate, resolved before dispatch; Tasks 2 and 3 executed)
- **Files modified:** 10 (0 created, 10 modified)

## Decisions

- **Task 1 (checkpoint:decision), recorded verbatim: `option-keep-latest-proof`.** Selected by the operator on 2026-12-04 before dispatch; logged in STATE.md as D-216 (operator-selected 2026-12-04). The rule: `KEPT_LATEST_PROOF` for the newest proof-only run directory per order whatever its age; older proof-only run directories and old leftovers are `would_delete`.
- The other two options (`option-whole`, `option-leftovers-only`) were not implemented, so no `kept_proof_only` disposition exists and `runs/` grows by one small directory per order and no more.

## Accomplishments

- `vicmap_acquire/artifact_retention.py`: `parse_run_timestamp` (regex, calendar parse, exact round trip), `plan_runs` (two descriptor-relative lstat levels, strict `<run_ts>` and `.tmp-<run_ts>` names, the D-216 proof rule, bytes from the lstat tree walk) and `delete_run_directory` (re-check both levels, `shutil.rmtree(name, dir_fd=order_fd)` on a re-opened `O_NOFOLLOW` order directory, order directory left in place).
- `prune_artifacts.py`: `plan_runs` joins the superseded and report plans in the one locked pass; `--yes` deletes with `delete_run_directory`; same anomaly and stop-on-delete-failure rules; no database.
- `evidence.py`: `_RETENTION_KINDS` gains `run` and `temp`, `_RETENTION_DISPOSITIONS` gains `kept_latest_proof`; a run or temp name must be strict and needs its order ID; reason total stays 95.
- RET-04 defined in REQUIREMENTS.md (traceability row, 34 total, Phase 11: 10) and listed on the ROADMAP Phase 11 line.
- Real preview, read-only (`python prune_artifacts.py --config vicmap.toml`, no `--yes`): exit 0, 136 entries reviewed, 28 orders, 93 run directories (28 `kept_latest_proof`, 65 `kept_too_recent`), 0 candidates, 0 anomalies. The three large leftovers (251 MB, 420 MB, 978 MB, 1.649 GB together) are all `kept_too_recent` today; they become `would_delete` once 14 days old.
- Full suite: 2593 tests OK (2514 before this plan). `prune_staging.py`, `run_baseline.py` and `check_baseline.py` are byte-identical to 7d78f49.

## Task Commits

1. **Task 1: Decide what runs/ retention may delete** - checkpoint resolved by the operator (`option-keep-latest-proof`); no commit.
2. **Task 2: Plan and delete old run directories per the decision, and record RET-04** (TDD)
   - RED: `5aedca4` (test)
   - GREEN: `cf3570d` (feat)
   - REFACTOR: none needed
   - Requirements: `1a05d13` (docs: RET-04, traceability row, ROADMAP line)
3. **Task 3: Wire runs/ retention into prune_artifacts and its vocabulary** - `03c1b9c` (feat)

**Plan metadata:** recorded by the docs commits that follow this file.

## TDD Gate Compliance

Task 2 carried `tdd="true"` inside an `execute` plan with `workflow.tdd_mode` false, so the format-based `gsd_run check tdd-red-evidence` classifier was not required and was not run (the same position as 11-03).

- **RED:** `5aedca4` added the behaviour tests (`tests/test_artifact_retention.py`) and the runs/ generator, oracle and mutant hook (`tests/test_artifact_retention_differential.py`) against a skeleton whose three functions raise `NotImplementedError`. Result: 142 tests, 96 errors, every one `NotImplementedError` raised from the function under test (no load failures, no import errors, no unrelated assertions).
- **Semantic assessment:** every failing test executed the planned function and failed because it was not implemented. The 46 that passed at RED are the constants and name-shape pins, the oracle anchors, the generator-coverage checks and the earlier superseded and report tests, which describe data and the test's own oracle, not the new code.
- **GREEN:** `cf3570d`. All 142 tests passed on the first run with no change to the tests.
- Task 3 is `type="auto"` without `tdd`; its tests were written with the code.

## Oracle Results

`python -m unittest tests.test_artifact_retention_differential` reports OK with **leak 0, strand 0, other 0** across the superseded, report and runs/ areas: the enumerated cases (every age and content mix for one to three runs per order in both creation orders, the boundary at +/-2 microseconds for 1 and 14 days, future-dated entries, every top-level and child kind with valid and invalid names, 30 malformed child names in three kinds, every proof and leftover member set alone and under a newer proof or leftover run), 3,000 seeded fuzz cases and the parser name sets. The runs/ oracle builds from an abstract tree description, slices digits and builds `datetime(...)` itself, decides order IDs by character membership, implements the D-216 rule with its own proof-name check and its own `max` over stamps, and measures age in integer microseconds. `ImportIndependenceTest` allows exactly `plan_superseded`, `plan_reports`, `plan_runs`, `parse_report_timestamp` and `parse_run_timestamp`, and still forbids `strptime`, `fullmatch`, `re.compile` and `report_directory_name` in the oracle.

## Mutants

Run from the uncommitted scratch script `mut_runs.py`, which edits the module source text and feeds each copy to `_disagreement_counts` (enumerated, runs/ enumerated, 300 fuzz cases and the parser names). Deleter mutants run `DeleteRunDirectoryTest` against the mutated function. The five mutants the plan required are R1, R2, R3, R4 and R5.

| # | Mutant | Result | Disagreements (runs / parse_run; leak / strand / other) |
|---|--------|--------|------|
| R1 | follow a symlinked order directory (stat and open both follow) | CAUGHT | 185 / 0; 43 / 0 / 142 |
| R1a | follow in the stat only (open still `O_NOFOLLOW`) | CAUGHT | 99 / 0; 0 / 0 / 99 |
| R2 | `>=` instead of `>` at the age boundary | CAUGHT | 41 / 0; 41 / 0 / 0 |
| R3 | ignore (instead of report) a non-order-ID top-level directory | CAUGHT | 393 / 0; 0 / 0 / 393 |
| R4 | no round trip on the run timestamp (regex and strptime kept) | SURVIVED, equivalent | 0 / 0; 0 / 0 / 0 |
| R4c | strptime only (no regex, no round trip: the lenient parser) | CAUGHT | 105 / 52; 116 / 0 / 41 |
| R5 | keep the newest run directory whatever its contents | CAUGHT | 614 / 0; 100 / 135 / 379 |
| R6 | an empty directory counts as proof-only | CAUGHT | 57 / 0; 11 / 15 / 31 |
| R7 | a non-regular member counts as proof | CAUGHT | 167 / 0; 21 / 53 / 93 |
| R8 | any member name counts as proof (extra file allowed) | CAUGHT | 487 / 0; 83 / 127 / 277 |
| R9 | keep the oldest proof-only run instead of the newest | CAUGHT | 314 / 0; 40 / 117 / 157 |
| R10 | a proof-only temp directory can be the latest proof | CAUGHT | 95 / 0; 15 / 35 / 45 |
| R11 | an anomaly inside an order directory is ignored | CAUGHT | 1639 / 0; 0 / 0 / 1639 |
| R12 | a plain file at the top level is an anomaly | CAUGHT | 997 / 0; 0 / 0 / 997 |
| R13 | a future-dated run is deleted (`abs(age)`) | CAUGHT | 197 / 0; 197 / 0 / 0 |
| R14 | latest proof only when it is also the newest run overall | CAUGHT | 189 / 0; 120 / 0 / 69 |
| D1 | order directory opened following links, no directory check | CAUGHT | 1 hand test fails |
| D2 | no re-check of the run directory before `rmtree` | CAUGHT | 3 hand tests fail |
| D3 | path-based `rmtree`, no descriptor or lstat check | CAUGHT | 3 hand tests fail |
| D4 | candidate check dropped (forged item reaches a path) | CAUGHT | 1 hand test fails |
| D5 | non-candidates accepted by the deleter | CAUGHT | 1 hand test fails |

The unmutated module scores 0 / 0 / 0 / 0 / 0 in every area, so the oracle's leak count is 0.

Notes:

- **R4 is equivalent, not caught.** The plan listed "no round trip on the run timestamp" as a mutant that must be caught. It cannot be, with the regex in place, for the same reason 11-03 recorded for M6a: the exact-width regex fixes fourteen digits, `T` and `Z`; `%Y` takes four digits and `%m` and `%d` take at most two each, so the eight date digits can only split as 4+2+2, and `%H`, `%M`, `%S` take at most two each, so the six time digits can only split as 2+2+2. strptime therefore has no variable-width slack to read a name non-canonically. Measured with a scratch sweep: 6,572 accepted dates across 19 years (including 0000, 0001, 1582, 9999) over all 10,000 month-day pairs, 86,400 accepted times over all 1,000,000 six-digit strings, and 3,170 accepted of one million random whole names, **0** accepted but not round-tripping in all three. The round trip stays as defence in depth. The dangerous variant, R4c (the lenient parse the research warns about), is caught.
- R1a is caught only through the parent descriptor's own consequences: with the stat following but the open still `O_NOFOLLOW`, a symlinked order reports as an anomaly through `ELOOP`, so the visible change is the missing top-level anomaly entry, which the oracle sees.
- R14 is the structural mutant for the plan's "keep the newest run directory whatever its contents" wording applied to the newest overall run; R5 is the literal one.

## Files Created/Modified

- `vicmap_acquire/artifact_retention.py` - the runs/ constants, `parse_run_timestamp`, `plan_runs`, `delete_run_directory`, module docstring with the layout and the D-216 rule
- `prune_artifacts.py` - plans and deletes runs/ in the one locked pass; docstring covers D-214 and D-216
- `vicmap_acquire/evidence.py` - `run` and `temp` kinds, `kept_latest_proof` disposition, strict run and temp name checks that require an order ID
- `tests/test_artifact_retention.py` - hand tests for the parser, age rule, layout, anomalies, proof rule, deleter and the pins against `batch_local`
- `tests/test_artifact_retention_differential.py` - runs/ generator, oracle, enumerated cases, run-name parser fuzz, coverage checks, two oracle self-tests and the widened import allowlist
- `tests/test_evidence.py` - literal pins and run/temp validation cases
- `tests/test_prune_artifacts.py` - `RunsRetentionTest` (dry run, `--yes`, symlinked order, lock, threshold, no database, closed output)
- `tests/test_scheduled_contract.py` - two `RetentionContractTest` cases (see Deviations)
- `.planning/REQUIREMENTS.md`, `.planning/ROADMAP.md` - RET-04

## Deviations from Plan

### Auto-fixed Issues

**1. [Rule 2 - Missing critical functionality] Classification coverage for the new kinds in the 11-06 contract test**
- **Found during:** Task 3
- **Issue:** `tests/test_scheduled_contract.py::RetentionContractTest` runs the real `prune_artifacts.main` through `classify_step("retention")`, and its docstring said the trees carry no run directories so the run kinds "cannot change any outcome". Task 3 made that statement false, and the plan did not list this file, so nothing asserted that a deleted run directory still classifies `ok` or that a runs/ anomaly classifies as `retention_anomaly`.
- **Fix:** added `test_old_run_and_temp_directories_are_deleted_and_the_step_is_ok` and `test_an_unexpected_entry_under_runs_is_a_retention_anomaly`, and updated the docstring.
- **Files modified:** `tests/test_scheduled_contract.py`
- **Verification:** `python -m unittest tests.test_scheduled_contract` OK
- **Committed in:** `03c1b9c`

**2. [Plan acceptance not met as written] Mutant R4 survived (equivalent)**
- **Found during:** Task 2 (mutant run)
- **Issue:** the plan required "no round trip on the run timestamp" to be caught. It is equivalent here (see Mutants for the argument and the measured sweep).
- **Resolution:** documented, with R4c (strptime only) caught. No code change. The same outcome as 11-03's M6a.

### Judgment calls inside the plan's latitude (not deviations)

- A FIFO, socket or other non-regular entry at the `runs/` top level is an anomaly (reported, never deleted), where the plan's text named directories and symlinks; only a plain file is ignored.
- Proof-only requires at least one entry and every entry to be a regular file with a proof name, so an empty run directory or a directory or symlink named `manifest.json` is a leftover. The alternative (an empty directory as "proof") would have let a proofless directory shield an older real proof from deletion. Pinned by R6 and R7.
- A top-level directory named like a run timestamp (for example `20261123T035401Z`) is letters and digits, so it is a valid order ID by `ORDER_ID` and is descended; its non-run children are anomalies. This cannot occur in the measured layout and fails safe.

**Total deviations:** 1 auto-fixed (Rule 2), 1 acceptance note (equivalent mutant). **Impact:** none on scope; the first keeps an earlier plan's contract test truthful.

## Issues Encountered

- The repository's commit-msg hook (subject at most 72 characters, body at most 3 one-line bullets, trailers allowed) was satisfied on the first attempt for every commit; no `--no-verify`. The RED commit was amended once, before any later commit, to add the session trailer.
- The first deleter-mutant run failed every hand test because the exec'd mutant module defined its own `RetentionItem`; fixed in the scratch script only by injecting the real classes.
- One hand-computed date literal in `tests/test_prune_artifacts.py` (`NOW - 300 days` as `20260208` instead of `20260207`) failed on the first run; corrected in the test.

## Operator Notes

- The first scheduled `--yes` finds nothing to delete on this machine: the oldest run directory is `20261123T035401Z`, 11 days old at execution, and every other run is newer. After 14 days the three failed-run leftovers (1.649 GB here, about 5 GB reported on the production host) become `would_delete`.
- `python prune_artifacts.py --config vicmap.toml` previews at any time and changes nothing. A leftover `.tmp-<run_ts>` directory or a `runs/<ORDER>/scratch` directory is reported (the latter as an anomaly that fails the retention step until the operator tidies it, D-215).
- With `option-keep-latest-proof`, one small proof-only directory per order stays indefinitely, so the latest publish of every order remains recognisable by `batch_local.recognise_published` and adoptable by `adopt_tables`.

## Known Stubs

None.

## Threat Flags

None. The new surface (directory deletion under `runs/`, the lock use, closed output) is covered by T-11-17 to T-11-19 in the plan's threat model: lstat decisions at both levels, regex before any filesystem call, re-check before delete with `rmtree` on a descriptor re-opened without following links (D1 to D3 pin it), the operator decision gate before any deletion code, the decided rule pinned by tests and mutants R5 to R10, and the lock held for the whole pass.

## Next Phase Readiness

Ready for 11-07. `scheduled.STEPS` already runs `prune_artifacts.py --yes` as the retention step, so the scheduled run now covers RET-01, RET-02 and RET-04. The operator check named in the plan's verification (`python prune_artifacts.py --config vicmap.toml` without `--yes`) was run on the dev checkout and listed runs/ entries and deleted nothing.

## Self-Check: PASSED

- Files found: `vicmap_acquire/artifact_retention.py`, `prune_artifacts.py`, `vicmap_acquire/evidence.py`, `tests/test_artifact_retention.py`, `tests/test_artifact_retention_differential.py`, `tests/test_prune_artifacts.py`, `tests/test_evidence.py`, `tests/test_scheduled_contract.py`, `.planning/REQUIREMENTS.md`, `.planning/ROADMAP.md`
- Commits found: `5aedca4`, `cf3570d`, `1a05d13`, `03c1b9c`; `git rev-list --count 3535102..HEAD` is 4 and `gsd_run check evaluation-scope --plan 11-05 --commits-only` resolves
- Acceptance: three `def` lines in `artifact_retention.py` (3); `grep -c RET-04` is 3 in REQUIREMENTS.md and 1 in ROADMAP.md; `Phase 11: 10` x1; `grep -c 'plan_runs(' prune_artifacts.py` is 1 (baseline 0); `sorted(evidence._RETENTION_KINDS)` is `['report', 'run', 'superseded', 'temp']`; `len(evidence.ReasonCode)` is 95; the Mutants table lists the five required runs/ mutants (four caught, R4 equivalent) and the oracle's leak count is 0
- Plan verification: `python -m unittest tests.test_artifact_retention tests.test_artifact_retention_differential tests.test_prune_artifacts tests.test_evidence` OK; `python -m unittest discover -s tests -t .` OK (2593 tests); `git diff --quiet 7d78f49 HEAD -- prune_staging.py run_baseline.py check_baseline.py` exits 0
