---
phase: 14-database-server-readiness
plan: 01
subsystem: batch
tags: [database-disk-gate, free-space, config, closed-vocabulary, tracer, tdd]

requires:
  - phase: 09-batch-orchestrator
    provides: BatchRuntime seam, process_order, D-166 free-space skips, D-168 leftover listing
  - phase: 11-artifact-retention
    provides: RET-04 pruning of leftover run folders after 14 days
provides:
  - "[database_disk] optional table (modes off and local) with a strict per-mode loader"
  - "batch_local.database_space_local: the pure local gate, max(multiple x unpacked, floor) on every configured filesystem"
  - "BatchRuntime.ensure_database_space hook after unpack and before staging in process_order"
  - "ReasonCode.DATABASE_INSUFFICIENT_SPACE and DATABASE_FREE_SPACE_UNMEASURABLE on Stage.BATCH (97 codes, 24 stages)"
  - "scheduled preflight refuses a bad [database_disk] as config_invalid"
affects: [14-04 remote modes, 14-06 report object, 14-07 module defaults]

actuals:
  tokens: 11400
  tasks: 2
  commits: 3
plan_head_before: 8d6b88d99919881a090a78af60c0b951c8aef947
plan_head_after: f5366434d5782d72040b61841d73be43e0b99367
commits: 3

tech-stack:
  added: []
  patterns:
    - "A gate result is a frozen dataclass of ints and closed strings validated in __post_init__ (no path ever rides along)"
    - "Optional config section registered in _OPTIONAL_SECTIONS with its own strict loader and an exact per-mode key set"
    - "Gate called through a batch_local module attribute so tests patch it like unpack_space_ok"

key-files:
  created:
    - tests/test_database_disk.py
    - tests/test_database_disk_config.py
  modified:
    - vicmap_acquire/evidence.py
    - vicmap_acquire/config.py
    - vicmap_acquire/batch_local.py
    - vicmap_acquire/batch.py
    - vicmap_acquire/scheduled.py
    - vicmap.toml
    - tests/test_evidence.py
    - tests/test_notify.py
    - tests/test_run_scheduled.py
    - tests/test_inventory_config.py

key-decisions:
  - "D-256 kept as written: a gate skip leaves the zip, sidecar, intake row and run folder; the D-168 leftover listing shows the folder and its size (Open Question 1 decision applied)"
  - "A path is validated by shape only; a missing path is a per-order database_free_space_unmeasurable skip, never a load refusal (D-260)"
  - "Local mode exists only when configured; no runtime inference and no nearest-ancestor fallback (T-14-02)"
  - "unpacked_bytes lets an OSError propagate instead of skipping the entry, so an undercount can never pass an order"

requirements-completed: [DISK-01, DISK-03]

coverage:
  - id: D1
    description: "A configured local database-disk check skips an order as skipped_disk_space with database_insufficient_space after unpack and before staging; the next order still publishes; zip, sidecar, intake row and run folder stay"
    requirement: DISK-01
    verification:
      - kind: integration
        ref: "tests/test_database_disk.py#ProductionGateTracerTest.test_a_short_database_disk_skips_one_order_and_the_next_publishes"
        status: pass
    human_judgment: false
  - id: D2
    description: "required = max(multiple x unpacked, min_free_bytes); equal passes; the lowest free value across distinct filesystems is measured and one device counts once"
    requirement: DISK-01
    verification:
      - kind: unit
        ref: "tests/test_database_disk.py#LocalGateTest and LocalGateEdgeTest"
        status: pass
    human_judgment: false
  - id: D3
    description: "A check that cannot be measured (missing or unreadable path, unreadable run folder, empty path list) skips each order with database_free_space_unmeasurable, never passes, and does not abort the batch"
    requirement: DISK-03
    verification:
      - kind: integration
        ref: "tests/test_database_disk.py#ProductionGateFaultTest.test_an_unmeasurable_path_skips_every_order_and_the_batch_finishes"
        status: pass
      - kind: unit
        ref: "tests/test_database_disk.py#LocalGateEdgeTest"
        status: pass
    human_judgment: false
  - id: D4
    description: "[database_disk] is optional, strict per mode, shape-only for paths; the shipped vicmap.toml ships mode off; a bad section is a scheduled preflight config_invalid"
    requirement: DISK-01
    verification:
      - kind: unit
        ref: "tests/test_database_disk_config.py"
        status: pass
      - kind: other
        ref: "nix build .#checks.x86_64-linux.settings-merge .#checks.x86_64-linux.toml-loaders --no-link -L"
        status: pass
    human_judgment: false
  - id: D5
    description: "Two new ReasonCodes on Stage.BATCH bring the vocabulary to 97 codes and 24 stages; results carry no path, mount name or host"
    verification:
      - kind: unit
        ref: "tests/test_evidence.py#Phase14VocabularyTest"
        status: pass
    human_judgment: false

duration: ~40min
completed: 2026-12-23
status: complete
---

# Phase 14 Plan 01: Local database disk gate Summary

**A configured `[database_disk] mode = "local"` check measures `max(multiple x unpacked bytes, min_free_bytes)` against every configured filesystem after unpack and before staging, skips a short or unmeasurable order with one of two new closed reasons, and lets the next order run.**

## Performance

- **Duration:** about 40 min
- **Completed:** 2026-12-23
- **Tasks:** 2 (1 tracer, 1 TDD)
- **Files modified:** 12 (2 new test modules)
- **Commits:** 3 (feat, test RED, feat GREEN)

## Accomplishments

- Tracer: shipped TOML, loader, real production runtime, gate and skip proven end to end through `run_baseline.main` over `batch.production_runtime`. The skipped order (AAA111) keeps its zip, sidecar, intake row and run folder; TRC001 publishes with `database_space.outcome == "passed"`.
- `batch_local.database_space_local` is pure and never raises for a measurement fault. Each path is measured as given (no ancestor fallback), `st_dev` de-duplicates paths on one filesystem, the lowest free value wins, equal passes, and every unmeasurable cause (missing path, `PermissionError` from the device lookup, `OSError` from `disk_usage`, unreadable run folder, empty path tuple) returns `unmeasurable`.
- `load_database_disk_config` is strict per mode (`off` holds only `mode`; `local` holds exactly `paths`, `multiple`, `min_free_bytes`), shape-only for paths, bounded integers reuse the `[batch]` bounds, and every fault is `config_invalid`. `scheduled.preflight` loads it beside `load_batch_config`.
- Vocabulary: `database_insufficient_space` and `database_free_space_unmeasurable` on `Stage.BATCH`, 97 codes and 24 stages, with seven count pins, the stage vocabulary dict, `Phase14VocabularyTest` and the three closed sets (`_DATABASE_DISK_MODES`, `_DATABASE_SPACE_KINDS`, `_DATABASE_SPACE_OUTCOMES`) pinned as literals.
- `vicmap.toml` ships `[database_disk] mode = "off"` between `[inventory]` and `[scheduled]` (so `[scheduled]` is still immediately before `[batch]`, and `[batch]` last), documents the local keys and the D-255, D-257, D-258 and D-260 rationale, and rewrites the D-169 sentence.

## Task Commits

1. **Task 1: Tracer, local gate skips one order end to end** - `a7565dd` (feat)
2. **Task 2 RED: failing preflight test plus edge and fault tests** - `e473735` (test)
3. **Task 2 GREEN: scheduled preflight loads `[database_disk]`** - `f536643` (feat)

## TDD Gate Compliance

- RED (`e473735`): `tests.test_database_disk_config.PreflightTest.test_a_bad_section_fails_preflight_as_config_invalid` failed with `AssertionError: PreflightFailed not raised` (also `test_a_bad_section_is_refused_before_any_secret_is_read`: `secrets_missing` instead of `config_invalid`). `gsd_run check tdd-red-evidence` returned `RED_EVIDENCE_OK` (`target_test_failed`). Semantic assessment: the target executed and failed on the planned assertion for the intended reason (preflight did not yet load the section); no load, import or fixture fault.
- GREEN (`f536643`): the 5 failing tests pass after `scheduled.preflight` calls `load_database_disk_config`.
- REFACTOR: none needed.
- Note: the other Task 2 tests (loader shape, fault table, edge cases, production fault tests) passed at RED time because Task 1's tracer already implemented the gate and loader; only the preflight behaviour was new in Task 2.

## Decisions Made

- D-256 kept as written (Open Question 1 decision applied): a gate skip leaves the run folder in place, and `batch_local.leftover_run_directories` lists it with kind `run` and a byte count above 0 (`test_a_gate_skipped_run_folder_is_listed_as_a_leftover`); a gate skip and a stage failure both keep their run folders (`test_a_gate_skip_and_a_stage_failure_both_keep_their_run_folders`).
- The root path `"/"` alone is accepted by `_database_disk_paths`; any other trailing slash, `.`, `..` or empty component is refused.
- Renamed the six `test_totals_are_24_stages_and_95_reasons` test methods in `tests/test_evidence.py` to `..._97_reasons` so names match the pinned count.

## Deviations from Plan

None - plan executed exactly as written.

## Issues Encountered

None. The full suite (`python -m unittest discover -s tests -t .`, 2842 tests, 4 skipped) passed after Task 1; the plan-level verification set (812 tests) and the two nix checks passed after Task 2.

## Verification

- `python -m unittest tests.test_database_disk tests.test_database_disk_config tests.test_evidence tests.test_notify tests.test_run_scheduled tests.test_scheduled tests.test_scheduled_config tests.test_inventory_config tests.test_batch tests.test_batch_faults tests.test_batch_local tests.test_batch_report tests.test_batch_inputs -q`: OK (812 tests)
- `nix build .#checks.x86_64-linux.settings-merge .#checks.x86_64-linux.toml-loaders --no-link -L`: exit 0
- Acceptance greps: reason-code mentions 4 (>= 4), `ensure_database_space` in batch.py 6 (>= 3), `[database_disk]` in vicmap.toml 1 and loads as `{'mode': 'off'}`, no `assertEqual(95` or `(95, 24)` left in tests/, `def database_space_local` 1, `load_database_disk_config` in scheduled.py 2.

## Known Stubs

None.

## Threat Flags

None. The new surface (`statvfs`/`stat` of operator-configured paths) is the one the plan's threat model already covers (T-14-01 to T-14-03), and no path, mount name or host reaches a failure line, audit row or result object (asserted in `LocalGateEdgeTest` and `ProductionGateFaultTest`).

## Next Phase Readiness

Plan 14-04 can add `system_stats` and `budget` to `_DATABASE_DISK_KEYS` and reuse `DatabaseSpaceResult` (kind `budget` is already accepted). Plan 14-06 can read `OrderOutcome.database_space` for the report object. Plan 14-07 sets the module default for a local PostgreSQL on a loopback host.

## Self-Check: PASSED
