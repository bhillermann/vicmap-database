---
phase: 14-database-server-readiness
plan: 04
subsystem: batch
tags: [database-disk-gate, budget, system_stats, pg_database_size, pg_sys_disk_info, fail-closed, tracer, tdd]

requires:
  - phase: 14-database-server-readiness
    provides: "14-01 DatabaseSpaceResult, ensure_database_space hook, [database_disk] loader, closed reason codes"
provides:
  - "[database_disk] modes budget {mode, multiple, max_database_bytes} and system_stats {mode, mount_point, multiple, min_free_bytes}"
  - "audit.read_database_size and audit.read_disk_info: cursor-only probes in the driver-exempt module"
  - "batch_local.MeasurementFailed, database_space_budget (kind budget, no floor) and database_space_system_stats (kind free, max(K x unpacked, floor))"
  - "BatchDatabase and ProductionDatabase database_size and disk_free; budget and system_stats closures in production_runtime"
affects: [14-06 report kind budget, 14-07 module options and live system_stats VM proof]

actuals:
  tokens: 13200
  tasks: 2
  commits: 3
plan_head_before: be7477f19ba8c7d1aa0fd2792edd7ca1a0d325ad
plan_head_after: 94395ed4f0c718a4393351e4e004a12635a024dc
commits: 3

tech-stack:
  added: []
  patterns:
    - "A remote probe is an injected callable that raises MeasurementFailed; the gate maps it to unmeasurable and the production closure turns audit.AuditFailure and ValueError into it, so no probe fault can become db_audit_read_failed or a pass"
    - "The mount point stays in config and the probe's bound parameter; a result holds counts and closed strings only"
    - "Probe SQL is a plain SELECT with the zero-size and exact-mount filters in the statement itself"

key-files:
  created: []
  modified:
    - vicmap_acquire/config.py
    - vicmap_acquire/audit.py
    - vicmap_acquire/batch_local.py
    - vicmap_acquire/batch.py
    - vicmap.toml
    - tests/test_database_disk.py
    - tests/test_database_disk_config.py

key-decisions:
  - "A budget result is kind budget, never free; the remainder max_database_bytes - size is clamped to 0 so every count stays non-negative"
  - "system_stats measures the lowest free_space among nonzero-size rows for the exact mount; zero rows is unmeasurable (RESEARCH Pitfall 9)"
  - "The probes wrap psycopg.Error as ReadFailed themselves, so they are closed whether or not the cursor sits inside read_transaction"
  - "mount_point is a str validated by the same shape rules as one path, extracted into _database_disk_path_text and shared with _database_disk_paths"

requirements-completed: [DISK-02, DISK-03]

coverage:
  - id: D1
    description: "budget mode skips an order with kind budget when pg_database_size plus multiple x unpacked would exceed max_database_bytes, over the loader's connection through the real production runtime; the next order publishes"
    requirement: DISK-02
    verification:
      - kind: integration
        ref: "tests/test_database_disk.py#ProductionBudgetTest.test_a_database_over_its_budget_skips_one_order_and_the_next_publishes"
        status: pass
      - kind: unit
        ref: "tests/test_database_disk.py#BudgetGateTest"
        status: pass
    human_judgment: false
  - id: D2
    description: "system_stats mode reads pg_sys_disk_info for the exact mount (total_space > 0, lowest free_space) and applies max(multiple x unpacked, min_free_bytes) with kind free"
    requirement: DISK-02
    verification:
      - kind: unit
        ref: "tests/test_database_disk.py#SystemStatsGateTest and DiskInfoProbeTest"
        status: pass
      - kind: integration
        ref: "tests/test_database_disk.py#ProductionSystemStatsTest"
        status: pass
    human_judgment: false
  - id: D3
    description: "Every probe fault (read, connection, privilege, malformed value), zero rows, a zero-size mount and an unreadable run folder is skipped_disk_space with database_free_space_unmeasurable, never db_audit_read_failed and never a pass"
    requirement: DISK-03
    verification:
      - kind: integration
        ref: "tests/test_database_disk.py#ProductionBudgetTest and ProductionSystemStatsTest (one test per error class)"
        status: pass
    human_judgment: false
  - id: D4
    description: "Each mode loads only its own keys; max_database_bytes bounded 1 to 1024**5; mount_point one absolute clean path by shape only; the shipped vicmap.toml still loads as mode off"
    requirement: DISK-02
    verification:
      - kind: unit
        ref: "tests/test_database_disk_config.py#BudgetLoaderTest and SystemStatsLoaderTest"
        status: pass
      - kind: other
        ref: "nix build .#checks.x86_64-linux.settings-merge .#checks.x86_64-linux.toml-loaders --no-link -L"
        status: pass
    human_judgment: false
  - id: D5
    description: "The mount point appears in no failure line, order result or ledger row; probes are plain SELECTs as the loader with no shell-out, superuser or untrusted language; no new module imports psycopg"
    requirement: DISK-03
    verification:
      - kind: unit
        ref: "tests/test_database_disk.py#ProductionSystemStatsTest.test_the_mount_point_appears_in_no_failure_line_and_no_result, ProbeStatementTest, ProductionProbeWiringTest"
        status: pass
      - kind: unit
        ref: "tests/test_staging.py#DriverImportPolicyTest"
        status: pass
    human_judgment: false
  - id: D6
    description: "A live system_stats probe on a real server with the extension and the monitor_system_stats grant"
    requirement: DISK-02
    verification: []
    human_judgment: true
    rationale: "Owned by plan 14-07's VM task; the dev database has no system_stats extension (RESEARCH Spike 4), so here the live test proves only the closed ReadFailed path"

duration: ~25min
completed: 2026-12-23
status: complete
---

# Phase 14 Plan 04: Remote database disk modes Summary

**`budget` (pg_database_size plus the order against a configured ceiling, reported as kind budget) and `system_stats` (pg_sys_disk_info for an exact mount, the local max(K x unpacked, floor) rule, kind free) join the database disk gate over the loader's own connection, and every probe fault, empty result or zero-size mount skips the order as unmeasurable instead of passing it.**

## Performance

- **Duration:** about 25 min
- **Completed:** 2026-12-23
- **Tasks:** 2 (1 tracer, 1 TDD)
- **Files modified:** 7 (no new files)
- **Commits:** 3 (feat tracer, test RED, feat GREEN)

## Accomplishments

- Tracer: budget mode proven end to end through `run_baseline.main` over `batch.production_runtime`. With one byte of headroom AAA111 is skipped as `skipped_disk_space` with `database_insufficient_space`, result kind `budget`, and keeps its zip, sidecar and run folder; TRC001 publishes with `passed` and kind `budget`. A probe failure skips every order as `database_free_space_unmeasurable` with no `db_audit_read_failed` line.
- `audit.read_database_size` runs exactly `SELECT pg_database_size(current_database())`; `audit.read_disk_info` runs one parameterised statement `SELECT free_space FROM pg_sys_disk_info() WHERE mount_point = %s AND total_space > 0`. A `None`, bool, non-integer or negative value, a wrong row width and any `psycopg.Error` raise `ReadFailed` carrying no driver text and no mount point.
- `batch_local.database_space_budget` has no floor, clamps a negative remainder to 0 and always reports kind `budget`; equality passes. `database_space_system_stats` reuses `required_free_bytes`, measures the lowest of several rows and treats an empty result as unmeasurable.
- Config: `budget` and `system_stats` register in `_DATABASE_DISK_KEYS` with exactly their own keys, `_MAX_DATABASE_BYTES_BOUNDS = (1, 1024**5)`, and `mount_point` shares one shape check with `paths`. The shipped `vicmap.toml` stays `mode = "off"` and documents both modes in its comment block.
- Production wiring: `BatchDatabase` and `ProductionDatabase` gain `database_size` and `disk_free` (both through `audit.read_transaction` with the loader password); the `production_runtime` closures turn `audit.AuditFailure` and `ValueError` into `MeasurementFailed`, and an unknown mode is refused with `ValueError` at construction.

## Task Commits

1. **Task 1: Tracer, budget mode skips an order end to end** - `02b5398` (feat)
2. **Task 2 RED: failing tests for system_stats mode and its probe** - `c9097bf` (test)
3. **Task 2 GREEN: system_stats mode** - `94395ed` (feat)

## TDD Gate Compliance

- RED (`c9097bf`): 38 of 96 tests in `tests.test_database_disk` and `tests.test_database_disk_config` failed, all because the feature did not exist (`audit` has no `read_disk_info`, `batch_local` has no `database_space_system_stats`, `system_stats` was not a loadable mode). `gsd_run check tdd-red-evidence` returned `RED_EVIDENCE_OK` (`target_test_failed`) for target `tests.test_database_disk.SystemStatsGateTest.test_zero_rows_are_unmeasurable`. Semantic assessment: the target executed and failed on the planned behaviour (the function is absent), not on a load, import or fixture fault.
- GREEN (`94395ed`): the full suite passes (2959 tests, 4 skipped).
- REFACTOR: none needed beyond extracting `_database_disk_path_text` inside the GREEN commit.
- Task 1 is a `type="tracer"` task without `tdd="true"`; its tests were written first and shown failing locally, but it ships as one feat commit like the 14-01 tracer. The tracer gate was an automated-only verify, re-run after the commit: passed, expansion proceeded.

## Decisions Made

- The probes catch `psycopg.Error` themselves (audit.py is the driver-exempt module) so `LiveDiskInfoTest`, which hands `read_disk_info` a raw cursor, still sees `ReadFailed` on a server without the extension.
- `_database_disk_path_text` was extracted so one shape rule serves `paths` and `mount_point`; behaviour of `paths` is unchanged (`LoaderFaultTest` still passes).
- `read_disk_info` refuses a non-string `mount_point` with `ValueError` before sending any statement; the production closure maps that to unmeasurable like every other fault.
- Comments and docstrings avoid the literal word PROGRAM so the plan's grep gate prints nothing; `ProbeStatementTest` pins both statements as plain SELECTs free of COPY, PROGRAM, DBLINK and PL language names.

## Deviations from Plan

None - plan executed exactly as written. Additions beyond the listed test classes (`DiskInfoProbeTest`, `ProbeStatementTest`, `ProductionProbeWiringTest`, `BudgetLoaderTest`, `SystemStatsLoaderTest`) sit inside the plan's two test files and back the plan's prohibitions with tests.

## Issues Encountered

None. Plan-level verification: `python -m unittest tests.test_database_disk tests.test_database_disk_config tests.test_staging tests.test_batch tests.test_batch_faults tests.test_audit -q` OK; full suite `python -m unittest discover -s tests -t .` 2959 tests OK (4 skipped); `nix build .#checks.x86_64-linux.settings-merge .#checks.x86_64-linux.toml-loaders --no-link -L` exit 0. Acceptance greps: `def read_database_size` 1, `def database_space_budget` 1, `def read_disk_info` 1, `pg_sys_disk_info` 3 in audit.py, no `psycopg` in batch_local.py or config.py, no `PROGRAM` in audit.py or batch_local.py, shipped `[database_disk]` still `{'mode': 'off'}`.

The live tests ran here (the dev DSN is set): `LiveDatabaseSizeTest` read a positive size; `LiveDiskInfoTest` confirmed the probe is closed on the dev server.

## Known Stubs

None.

## Threat Flags

None. The new surface (two read-only SELECTs over the loader's existing connection) is exactly what T-14-14 to T-14-17 cover; mitigations are asserted by `ProbeStatementTest`, `ProductionProbeWiringTest`, `BudgetGateTest`, both `Production*Test` classes and the mount-point leak test.

## Next Phase Readiness

Plan 14-06 can render `DatabaseSpaceResult.kind == "budget"` in the report. Plan 14-07 must prove `system_stats` live on a VM with the extension and the `monitor_system_stats` grant (D6 above; the 14-02 provisioning command already grants it behind `--enable-system-stats`) and set module defaults. Plan 14-03 (operator checkpoint) is unaffected.

## Self-Check: PASSED
