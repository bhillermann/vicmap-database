---
phase: 11-packaged-scheduled-run
plan: 03
subsystem: infra
tags: [retention, filesystem, symlink-safety, differential-oracle, closed-vocabulary, dry-run]

requires:
  - phase: 11-01
    provides: SuccessEvent.artifact_retention_finished, the retention step slot in STEPS, runlock lock_file_name
  - phase: 11-02
    provides: the shipped [scheduled] defaults and load_scheduled_config
provides:
  - "prune_artifacts.py --config <path> [--yes]: dry run by default, keeps the newest N superseded zips per order and removes reports older than N days, under runs/.batch.lock"
  - "vicmap_acquire/artifact_retention.py: parse_report_timestamp, plan_superseded, plan_reports, delete_superseded, delete_report_directory, RetentionItem, RetentionDeleteFailed"
  - "ReasonCode.RETENTION_ANOMALY and RETENTION_DELETE_FAILED (reason total 95) and SuccessEvent.artifact_retention_reviewed"
  - "An independent oracle with enumerated and seeded-fuzz agreement, plus a mutant harness (_disagreement_counts)"
affects: [11-04, 11-05, 11-07, phase-12-wrapper]

plan_head_before: 4450466dcb699c70b059669ca9dbb9037652b2c0
plan_head_after: 686a36ebcbcc5e00fe374bbe6709ba7f52a1666c

actuals:
  tokens: 36000
  tasks: 2
  commits: 3

tech-stack:
  added: []
  patterns:
    - "Descriptor-relative filesystem decisions: lstat through dir_fd plus O_NOFOLLOW|O_DIRECTORY opens, so no symlink is ever followed"
    - "Plan then guarded delete: every deleter re-checks the entry right before touching it and reports kept_changed instead of acting on a stale plan"
    - "Oracle works from an abstract tree description, never from the disk the code reads"

key-files:
  created:
    - vicmap_acquire/artifact_retention.py
    - prune_artifacts.py
    - tests/test_artifact_retention.py
    - tests/test_artifact_retention_differential.py
    - tests/test_prune_artifacts.py
  modified:
    - vicmap_acquire/evidence.py
    - tests/test_evidence.py
    - tests/test_run_scheduled.py

key-decisions:
  - "A superseded directory is emptied with two unlink calls and one rmdir on directory descriptors, never rmtree; a report directory goes to shutil.rmtree only after a fresh lstat (the test asserts rmtree.avoids_symlink_attacks)"
  - "delete_superseded checks the parent is writable before unlinking anything, so a permission fault can never leave a half-emptied directory that would be an anomaly on every later run"
  - "A forged or non-candidate item handed to a deleter is a ValueError raised before any filesystem call; a changed entry is False (kept_changed); an OSError is the path-free RetentionDeleteFailed"
  - "Anomalies make the run exit 1 in list mode as well as delete mode, so the operator sees the problem in the preview and the scheduled step fails on it (D-215)"
  - "Output is the validated directory name, a validated order ID and a byte count; an anomalous name passes only through render_drop_file_name"

patterns-established:
  - "Mutants run from an uncommitted scratch script that edits the module source text and feeds the result to _disagreement_counts"
  - "Planner and deleter split with a shared _read_pair so the delete-time re-check is the same code as the plan-time check"

requirements-completed: [RET-01, RET-02]

coverage:
  - id: D1
    description: "plan_superseded keeps the newest N valid superseded directories per order by parsed timestamp and deletes only older ones; anomalies never count toward N"
    requirement: "RET-01"
    verification:
      - kind: unit
        ref: "tests/test_artifact_retention.py#PlanSupersededTest"
        status: pass
      - kind: integration
        ref: "tests/test_artifact_retention_differential.py#DifferentialTest"
        status: pass
    human_judgment: false
  - id: D2
    description: "A superseded directory is deletable only when a real directory with a strict round-tripping name holding exactly Order_<ID>.zip and Order_<ID>.provenance.json as regular files; everything else under a superseded- name is an anomaly, never deleted"
    requirement: "RET-01"
    verification:
      - kind: unit
        ref: "tests/test_artifact_retention.py#PlanSupersededTest#test_each_kind_of_anomaly_is_reported_and_never_a_candidate"
        status: pass
      - kind: integration
        ref: "tests/test_artifact_retention_differential.py#DifferentialTest#test_the_seeded_fuzz_agrees"
        status: pass
    human_judgment: false
  - id: D3
    description: "plan_reports deletes a report directory only when strictly more than N days old: exactly N kept, one microsecond older deleted, future-dated kept, strict names"
    requirement: "RET-02"
    verification:
      - kind: unit
        ref: "tests/test_artifact_retention.py#PlanReportsTest, ParseReportTimestampTest"
        status: pass
      - kind: integration
        ref: "tests/test_artifact_retention_differential.py#DifferentialTest#test_the_strict_parser_agrees_with_the_oracle"
        status: pass
    human_judgment: false
  - id: D4
    description: "The guarded deleters re-check before acting, never follow a symlink, never call rmtree on a superseded directory, and turn an OSError into the path-free RetentionDeleteFailed"
    requirement: "RET-01"
    verification:
      - kind: unit
        ref: "tests/test_artifact_retention.py#DeleteSupersededTest, DeleteReportDirectoryTest"
        status: pass
    human_judgment: false
  - id: D5
    description: "prune_artifacts.py without --yes changes nothing and prints one reviewed line per entry plus one finished line; with --yes it deletes exactly the would_delete entries under runs/.batch.lock; a held lock refuses before any scan; an anomaly exits 1 while other candidates are still handled; the first delete error stops the run"
    requirement: "RET-01"
    verification:
      - kind: integration
        ref: "tests/test_prune_artifacts.py"
        status: pass
    human_judgment: false
  - id: D6
    description: "Prohibition: a live artifacts/Order_<ID>.zip or its sidecar, artifacts/regression/ and anything outside artifacts/ and reports/ is never deleted, renamed or opened for writing"
    verification:
      - kind: unit
        ref: "tests/test_artifact_retention.py#LiveFilesAreNeverTouchedTest; tests/test_prune_artifacts.py#DeleteModeTest#test_yes_deletes_exactly_the_would_delete_entries"
        status: pass
    human_judgment: false
  - id: D7
    description: "Closed output: only validated names, order IDs and byte counts; no path or slash; the two new reasons and three events are pinned in the evidence vocabulary tests"
    verification:
      - kind: unit
        ref: "tests/test_prune_artifacts.py#OutputIsClosedTest; tests/test_evidence.py#Phase11VocabularyTest"
        status: pass
    human_judgment: false
  - id: D8
    description: "The preview the operator reads before the first scheduled --yes is understandable and lists what they expect to lose"
    verification: []
    human_judgment: true
    rationale: "Whether the listing is clear and the keep/age defaults are acceptable for the real artifacts/ and reports/ is the operator's judgment; no test can assert it."

duration: 19min
completed: 2026-12-04
status: complete
---

# Phase 11 Plan 03: Artifact Retention Summary

**`prune_artifacts.py --config <path> [--yes]` keeps the newest N superseded zips per order and removes report directories older than N days, listing by default, under `runs/.batch.lock`, never following a symlink and never deleting an anomaly, with an independent oracle (zero leak, strand and other across 3,000 fuzz cases) and a mutant table.**

## Performance

- **Duration:** 19 min
- **Started:** 2026-12-04T03:07:58Z
- **Completed:** 2026-12-04T03:28:00Z
- **Tasks:** 2
- **Files modified:** 8 (5 created, 3 modified)

## Accomplishments

- `vicmap_acquire/artifact_retention.py`: a strict timestamp parser (regex, then calendar parse, then an exact round trip through `report_directory_name`), `plan_superseded`, `plan_reports` and two guarded deleters. Entries are judged by `lstat` through a directory descriptor and opened `O_NOFOLLOW | O_DIRECTORY`; a superseded directory is a candidate only when it holds exactly the zip and its sidecar as regular files for one order.
- `prune_artifacts.py`: dry run by default (one `artifact_retention_reviewed` line per entry, one `artifact_retention_finished` line), `--yes` deletes exactly the `would_delete` entries, everything under `runs/.batch.lock`. An anomaly exits 1 with a `retention_anomaly` line on stderr while the other candidates are still handled; the first delete error stops the run with `retention_delete_failed` and no finished line.
- Evidence vocabulary: `retention_anomaly` and `retention_delete_failed` (reason total 93 to 95, six pinned sites renamed), the `artifact_retention_reviewed` event, and `Phase11VocabularyTest` pinning every Phase 11 closed set as a literal.
- Real preview run (read-only, list mode, against this repository's own tree): exit 0, 43 entries reviewed, 0 candidates, 0 anomalies. Nothing is old enough to delete today.
- Full suite: 2326 tests OK (2182 at the end of 11-01 plus the 11-02 additions plus this plan's). `prune_staging.py`, `run_baseline.py` and `check_baseline.py` are byte-identical to 7d78f49.

## Task Commits

1. **Task 1: Retention planners and guarded deleters, with an independent oracle** (TDD)
   - RED: `9b22725` (test)
   - GREEN: `665c1a3` (feat)
   - REFACTOR: none needed
2. **Task 2: prune_artifacts CLI, retention vocabulary and the reason-code pin edits** - `686a36e` (feat)

**Plan metadata:** recorded by the docs commits that follow this file.

## TDD Gate Compliance

Task 1 carried `tdd="true"` inside an `execute` plan with `workflow.tdd_mode` unset, so the format-based `gsd_run check tdd-red-evidence` classifier was not required and was not run.

- **RED:** `9b22725` added 80 tests (`tests/test_artifact_retention.py`, `tests/test_artifact_retention_differential.py`) against a skeleton module whose functions raise `NotImplementedError`. Result: 1 failure and 102 errors, all from the target tests reaching the unimplemented functions (subtests counted individually). A skeleton was used instead of a module-level import of a missing file so that the failure is an executed test, not a `unittest.loader._FailedTest` load fault.
- **Semantic assessment:** every failing test executed and failed on the planned behaviour (the planner, parser or deleter it names was called and was not implemented). The tests that passed at RED are the oracle anchors, the generator-coverage checks and the constants, which characterise data and the test's own oracle, not the code under test.
- **GREEN:** `665c1a3`. All 82 tests (the 80 plus the two later hand tests) pass; the differential file needed no change.

## Files Created/Modified

- `vicmap_acquire/artifact_retention.py` - planners, strict parser, guarded deleters, `RetentionItem`, `RetentionDeleteFailed`
- `prune_artifacts.py` - the retention CLI (`--config` required, `--yes`)
- `vicmap_acquire/evidence.py` - two reasons and policy rows, `_RETENTION_KINDS`, `_RETENTION_DISPOSITIONS`, `_SUPERSEDED_DIRECTORY_NAME`, `SuccessEvent.artifact_retention_reviewed`
- `tests/test_artifact_retention.py` - hand-written planner and deleter tests (symlink, swap-after-plan, OSError, writer round trip, live pair byte-identical)
- `tests/test_artifact_retention_differential.py` - the oracle, enumerated and 3,000-case seeded fuzz, parser fuzz, coverage checks, `ImportIndependenceTest`, `_disagreement_counts`
- `tests/test_prune_artifacts.py` - CLI tests: dry run, delete, anomaly, lock, usage, closed output, permission fault, subprocess smoke
- `tests/test_evidence.py` - six totals pins renamed and set to 95, expected reason map, `Phase11VocabularyTest`
- `tests/test_run_scheduled.py` - one pin updated (see Deviations)

## Oracle Results

`python -m unittest tests.test_artifact_retention_differential` reports OK with **leak 0, strand 0, other 0** over the enumerated cases (about 280), the 3,000 seeded-fuzz cases and about 3,400 parser names. The oracle is built from an abstract tree description (not the disk), slices digits and builds `datetime(...)` itself, compares contents as sets, sorts integer tuples and measures age in integer microseconds from `date.toordinal`; `ImportIndependenceTest` enforces that only `plan_superseded`, `plan_reports` and `parse_report_timestamp` are imported.

## Mutants

Run from an uncommitted scratch script that edits the module source text and feeds each copy to `_disagreement_counts` (enumerated plus 300 fuzz cases plus the parser names).

| # | Mutant | Result | Disagreements (superseded / reports / parse) |
|---|--------|--------|------|
| M1 | sort ascending (keeps the oldest) | CAUGHT | 572 / 0 / 0 |
| M2 | `>=` instead of `>` at the age boundary | CAUGHT | 0 / 34 / 0 |
| M3 | follow symlinks in the directory checks (`os.path.isdir` style) | CAUGHT (by the reports planner) | 0 / 116 / 0 |
| M3b | as M3 and `O_NOFOLLOW` removed | CAUGHT | 66 / 116 / 0 |
| M4 | accept a one-file directory | CAUGHT | 50 / 0 / 0 |
| M5 | count anomalous directories toward keep | CAUGHT | 349 / 0 / 0 |
| M6a | strptime without the round trip (regex kept) | SURVIVED, equivalent | 0 / 0 / 0 |
| M6b | strptime and round trip without the regex | SURVIVED, equivalent | 0 / 0 / 0 |
| M6c | strptime only (no regex, no round trip: the Pitfall 2 parser) | CAUGHT | 0 / 30 / 71 |
| M7 | sort by name instead of timestamp | SURVIVED, equivalent (as the plan predicted: fixed-width names sort like their timestamps) | 0 / 0 / 0 |
| X1 | keep off by one (`position <= keep`) | CAUGHT | 332 / 0 / 0 |
| X2 | a symlinked zip or sidecar counts as a regular file | CAUGHT | 97 / 0 / 0 |
| X3 | report-shaped anomalies dropped (ignored) | CAUGHT | 0 / 206 / 0 |
| X4 | future-dated report deleted (`abs(age)`) | CAUGHT | 0 / 71 / 0 |
| X5 | a report-named plain file treated as a directory | CAUGHT | 0 / 396 / 0 |

Notes on the three that survived:

- **M6a and M6b are equivalent on this interpreter, not caught.** The plan listed "strptime without the round trip" as a mutant that must be caught. It cannot be, with the regex in place: the exact-width regex leaves `strptime` no variable-width slack (20 digits is the maximum the directives can consume), so every regex-passing name that `strptime` accepts is already a canonical one. Measured with a scratch sweep over 2,040,000 regex-passing names covering the full range of year, month x day (three years), hour x minute x second and microseconds: 942,505 rejected by `strptime`, 1,097,495 accepted, **0** accepted-but-not-round-tripping. Python 3.14's `strftime("%Y")` also zero-pads years below 1000, so the round trip adds nothing here. It stays in the code as defence in depth for interpreters whose `%Y` does not pad. The dangerous variant, M6c (the lenient parse the research warns about), is caught.
- **M3 alone is caught only through the reports planner.** For superseded directories the `lstat` check is backed by an `O_NOFOLLOW` open, so removing only the first layer changes nothing there; removing both (M3b) is caught in both planners.

## Decisions Made

See `key-decisions` above. All plan decisions (D-210, D-215, RET-01, RET-02) were followed as written; the choices listed are the judgment calls the plan left to execution.

## Deviations from Plan

### Auto-fixed Issues

**1. [Rule 1 - Bug] Updated a reason-total pin in 11-01's test that the plan did not list**
- **Found during:** Task 2 (first full-suite run)
- **Issue:** `tests/test_run_scheduled.py::RunFinishedEventTest::test_the_new_vocabulary_adds_no_reason_code_or_stage` asserted `(93, 24)`. The plan listed six `93` sites in `tests/test_evidence.py` but not this one; adding two reasons made it fail.
- **Fix:** renamed it `test_the_scheduled_events_add_no_stage_and_only_the_two_retention_reasons` and pinned `(95, 24)` with a comment recording that 93 was the 11-01 total and 11-03 added the two retention reasons.
- **Files modified:** `tests/test_run_scheduled.py`
- **Verification:** `python -m unittest tests.test_run_scheduled` OK; full suite OK.
- **Committed in:** `686a36e`

**2. [Rule 2 - Missing critical functionality] Writable-parent check before unlinking a superseded directory**
- **Found during:** Task 1 (designing the unwritable-`artifacts/` test the plan requires for Task 2)
- **Issue:** with `artifacts/` at mode `0o500` the two `unlink` calls inside the superseded directory succeed but the final `rmdir` fails, leaving an empty directory. An empty `superseded-` directory is an anomaly (not exactly two files), so every later run would fail until the operator tidied it.
- **Fix:** `delete_superseded` calls `os.access(".", W_OK | X_OK, dir_fd=parent_fd)` and raises `RetentionDeleteFailed` before anything is unlinked. Tested at both the library and CLI level (the pair is still whole afterwards).
- **Files modified:** `vicmap_acquire/artifact_retention.py`, `tests/test_artifact_retention.py`, `tests/test_prune_artifacts.py`
- **Committed in:** `665c1a3`, `686a36e`

**3. [Plan acceptance not met as written] Mutant M6a survived (equivalent)**
- **Found during:** Task 1 (mutant run)
- **Issue:** the plan required every listed mutant to be caught, including "strptime without the round trip". It is equivalent on this interpreter (see Mutants).
- **Resolution:** documented with the measured sweep above; the parser mutant that matters (M6c, no regex and no round trip) is caught. No code change.

### Minor naming adjustments

- `Phase11VocabularyTest`'s own totals method is named `test_the_vocabulary_totals_are_24_stages_and_95_reasons` so that `grep -c test_totals_are_24_stages_and_95_reasons tests/test_evidence.py` stays at the plan's expected 6 (the Phase10 class already holds one of the six renamed methods).

**Total deviations:** 2 auto-fixed (1 Rule 1, 1 Rule 2), 1 acceptance note (equivalent mutant). **Impact:** none on scope; the first keeps an earlier plan's test truthful, the second prevents an unrecoverable half-deleted state.

## Issues Encountered

- The repository's commit-msg hook (subject at most 72 characters, body at most 3 one-line bullets) was satisfied on the first attempt for all three task commits; no `--no-verify`.
- The mutant script initially failed because a `@dataclass` in a module built with `exec` needs the module registered in `sys.modules`; fixed in the scratch script only.

## Operator Notes

- A superseded directory left with only one file by a crash is an anomaly and fails the retention step on every run until the operator tidies it (by design, D-215, flagged F6 in the plan). The real `artifacts/` tree has none today.
- The first scheduled `--yes` will find nothing to delete on this machine (all superseded directories are the newest per order or within the two kept; every report is under 90 days). `python prune_artifacts.py --config vicmap.toml` previews it at any time and changes nothing.

## Known Stubs

None. `runs/` retention (`run_retention_days`, D-214) is deliberately not here: the finished line carries `run_retention_days` from config, and plan 11-05 adds the `runs/` pass behind its operator decision.

## Threat Flags

None. The new surface (directory deletion under `artifacts/` and `reports/`, the lock use, closed output) is covered by T-11-09 to T-11-13 in the plan's threat model; each mitigation has a test (lstat and `O_NOFOLLOW` decisions, descriptor-based unlink/rmdir, re-check before delete, live pair byte-identical, strict parser with oracle fuzz, no path in output, lock held for the whole scan).

## Next Phase Readiness

Ready for 11-04 (refine the retention row classification: the `artifact_retention_finished` and `retention_anomaly` shapes it consumes now exist) and 11-05 (extend `_RETENTION_KINDS` and the CLI for `runs/`). `scheduled.STEPS` already points its retention step at this script with `--yes`.

## Self-Check: PASSED

- Files found: `vicmap_acquire/artifact_retention.py`, `prune_artifacts.py`, `tests/test_artifact_retention.py`, `tests/test_artifact_retention_differential.py`, `tests/test_prune_artifacts.py`
- Commits found: `9b22725`, `665c1a3`, `686a36e`
- Acceptance: five `def` lines in `artifact_retention.py` (5); `required=True` x1 in `prune_artifacts.py`; `python prune_artifacts.py --help` exits 0 with `usage:`; reason/stage totals `95 24`; `test_totals_are_24_stages_and_95_reasons` x6 and `..._93_reasons` x0; a test patches `shutil.rmtree` to raise and `delete_superseded` still removes the directory; `tests.test_staging.DriverImportPolicyTest` OK
- Plan verification: `python -m unittest tests.test_artifact_retention tests.test_artifact_retention_differential tests.test_prune_artifacts tests.test_evidence` OK; `python -m unittest discover -s tests -t .` OK (2326 tests); `git diff --quiet 7d78f49 HEAD -- prune_staging.py run_baseline.py check_baseline.py` exits 0
