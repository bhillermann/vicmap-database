---
phase: 14-database-server-readiness
plan: 05
subsystem: infra
tags: [nixos, systemd, provisioning, postgres, postgis, vm-test, drift-guard, tracer]

requires:
  - phase: 14-database-server-readiness
    provides: "packages.provision-db (vicmap-provision-db) and nix/provision-snapshot.sql from 14-02"
provides:
  - "services.vicmap-database.provision.enable (default false) and provision.package"
  - "vicmap-database-provision.service: a oneshot as the PostgreSQL superuser that the main unit requires and orders after"
  - "four evaluation assertions refusing unsupported provisioning setups"
  - "checks.vm-provision: fresh server, no-op rerun, re-apply before each start, drift fail-closed with one failure email, password silence, loader preflight"
affects: [14-07 database disk module options and VM tasks (same three nix files), 14-03 work-server facts]

actuals:
  tokens: 6900
  tasks: 3
  commits: 3
plan_head_before: aec65840d4b44574be419f47fdd9c2eae257cc29
plan_head_after: 6f1a47815f838a3186ba68d7a0a60e1c3e6842e5
commits: 3

tech-stack:
  added: []
  patterns:
    - "A oneshot without RemainAfterExit pulled in by Requires=/After= re-runs before every start and every retry, and a failure still fires the main unit's OnFailure="
    - "UnsetEnvironment= drops the Graph names that a shared EnvironmentFile would hand to a superuser-run process"
    - "LoadCredential= filtered by env name from the one secret map gives a unit only the credentials it needs"

key-files:
  created: []
  modified:
    - nix/module.nix
    - nix/checks.nix
    - nix/vm-test.nix

key-decisions:
  - "Provisioning runs as services.postgresql.superUser over the local socket (AF_UNIX only), never through cfg.sandbox"
  - "The unit is never wantedBy anything and the timer still names only vicmap-database.service; provisioning is pulled in solely by Requires= on the main unit"
  - "The Graph secrets are kept out of the unit by UnsetEnvironment= (environmentFile path) or a two-entry LoadCredential= (opnix path), on top of the command's own unset"

patterns-established:
  - "Mutation-visible unit checks: unit-verify greps the rendered provision unit for required lines and refuses RemainAfterExit and a store-path EnvironmentFile"
  - "VM drift test: plant ALTER ROLE ... SUPERUSER, compare the catalog snapshot, count run_finished and notify_finished lines before and after"

requirements-completed: [BOOT-03, BOOT-01, BOOT-02]

coverage:
  - id: D1
    description: "provision.enable (default off) adds vicmap-database-provision.service as postgres; the main unit requires and orders after it; the timer and default render are unchanged"
    requirement: BOOT-03
    verification:
      - kind: integration
        ref: "nix build .#checks.x86_64-linux.module-eval .#checks.x86_64-linux.unit-verify (provisionProblems and the provision-unit block)"
        status: pass
    human_judgment: false
  - id: D2
    description: "On a fresh NixOS PostGIS server with no ensureDatabases or ensureUsers, the unit creates everything, a rerun is a no-op by catalog snapshot, and each start of the scheduled unit re-applies it first"
    requirement: BOOT-01
    verification:
      - kind: integration
        ref: "nix build .#checks.x86_64-linux.vm-provision (provision_lines 2 then 3, snapshot equal)"
        status: pass
    human_judgment: false
  - id: D3
    description: "A planted drift fails the provision unit with 'drift:', leaves the snapshot unchanged, never starts the scheduled run and starts the failure email unit once"
    requirement: BOOT-03
    verification:
      - kind: integration
        ref: "vm-provision drift scenario on systemd 261.1"
        status: pass
    human_judgment: false
  - id: D4
    description: "No planted password in any log (log_statement = all), argv, unit file, tmpfiles rule or state file; the Graph names are in UnsetEnvironment; the loader's runtime preflight and the reader login pass"
    requirement: BOOT-02
    verification:
      - kind: integration
        ref: "vm-provision planted_scan, UnsetEnvironment property, provision-preflight.py"
        status: pass
    human_judgment: false
  - id: D5
    description: "Evaluation refuses provision.enable without services.postgresql, without postgis, with non-fixed role or schema names, or with ensureDatabases/ensureUsers naming the database or roles"
    requirement: BOOT-03
    verification:
      - kind: unit
        ref: "nix build .#checks.x86_64-linux.module-assertions (provision cases)"
        status: pass
    human_judgment: false

duration: 13min
completed: 2026-12-23
status: complete
---

# Phase 14 Plan 05: Optional Local Provisioning Unit Summary

**An optional, default-off `vicmap-database-provision.service` runs `vicmap-provision-db` as the PostgreSQL superuser before every start of the scheduled unit, proven in a NixOS VM to create a fresh PostGIS server, rerun as a no-op, fail closed on drift with exactly one failure email, and leave no password in any log, argv or file.**

## Performance

- **Duration:** about 13 min
- **Started:** 2026-12-23T04:26:00Z
- **Completed:** 2026-12-23T04:38:00Z
- **Tasks:** 3 of 3
- **Files modified:** 3 (module.nix, checks.nix, vm-test.nix)

## Accomplishments

- `provision.enable` and `provision.package` in `nix/module.nix`. With it on, the main unit gains `Requires=` and `After=` on the provision unit (its `wants` is unchanged); with it off no provision unit exists and the main unit renders as before. The unit is a `Type=oneshot` with no `RemainAfterExit`, `User = services.postgresql.superUser`, empty `wantedBy`, ordered after and requiring `postgresql.target`, `AF_UNIX` only, hardened to a systemd exposure score of 2.9 OK (threshold 3.5).
- The Graph secrets never reach it: `UnsetEnvironment=` of the three names on the `environmentFile` path, and a two-entry `LoadCredential=` (`vicmapDatabaseDbPassword`, `vicmapDatabaseReaderPassword`) on the opnix path.
- Four assertions (postgresql enabled, `postgis` among the installed extensions, the fixed role and schema names, no `ensureDatabases`/`ensureUsers` overlap), each with a refusing case in `module-assertions` and an accepted case.
- `vm-provision` covers the whole chain on systemd 261.1 (see VM evidence).

## VM evidence

- `provision_lines` count: 2 after the two hand starts, 3 after the scheduled-unit start; the catalog snapshot was identical after every run; `run_finished_lines` was 1 after the first scheduled start (the run itself started after provisioning).
- Loader preflight (`preflight_staging_privileges` as `vicmap_loader` over 127.0.0.1, through the `vicmap-database` wrapper under the unit's sandbox) printed `preflight ok`; `vicmap_reader` logged in and returned 1.
- Drift (research A4, A10): journal line `psql:.../provision_vicmap_loader.sql:124: ERROR:  drift: role vicmap_loader has an attribute it must not have (SUPERUSER, CREATEDB, CREATEROLE, REPLICATION or BYPASSRLS); fix it by hand`. The provision unit ended `Result=exit-code`, the snapshot was unchanged, no new `run_finished` line appeared, and systemd logged `vicmap-database.service: Triggering OnFailure= dependencies`. Exactly one new `notify_finished` line followed and none more after a 10 s wait: `{'dedup': 'no_state', 'event': 'notify_finished', 'failure_code': 'notify_send_failed', 'outcome': 'failed', 'record_state': 'fresh', 'systemd_result': 'exit-code'}` (the send itself fails offline, as expected). The main unit then read `Result=exit-code`, `ActiveState=failed`. The stop rule did not trip: OnFailure= fires on a dependency failure on 261.1.
- With `log_statement = all`, the positive control (`CREATE TABLE IF NOT EXISTS vicmap_audit.orders` in the postgresql journal) was found and `planted_scan` found no planted value.

## Task Commits

1. **Task 1: Tracer, provision.enable runs the packaged command as postgres before every start** - `3bfd54a` (feat)
2. **Task 2: Evaluation assertions and offline unit checks** - `b5d3619` (test)
3. **Task 3: VM drift, password silence and loader preflight** - `6f1a478` (test)

**Plan metadata:** recorded in the docs commit that follows this file.

## Files Created/Modified

- `nix/module.nix` - options, the provision unit, `Requires=`/`After=` on the main unit, four assertions
- `nix/checks.nix` - `provisionFixture`, `provisionOpnixFixture`, `provisionUnitOf`; `provisionProblems` in `module-eval`; provision cases in `module-assertions`; a provision block in `unit-verify`
- `nix/vm-test.nix` - check `vm-provision`, the `provisionPreflight` test file

## Decisions Made

- The test and the unit use the single-line `ExecStart` form the locked `lib.escapeShellArg` produces (see deviations).
- `UnsetEnvironment` on the shared environment file is accepted as planned (research A7); no dedicated two-password file option was added.

## Deviations from Plan

### Auto-fixed Issues

**1. [Rule 1 - Bug] ExecStart expectation named a quoted dbname**
- **Found during:** Task 2
- **Issue:** The plan expected `ExecStart` to end in `--dbname 'vicmap'`; the locked `lib.escapeShellArg` leaves a safe string unquoted, so the unit holds `--dbname vicmap` and the first `module-eval` run reported "provision unit ExecStart is not the packaged command".
- **Fix:** The expectation is built with `lib.escapeShellArg "vicmap"` so it follows the module's own quoting rule; an unsafe name is still quoted by the same function.
- **Files modified:** nix/checks.nix
- **Commit:** b5d3619

**2. [Rule 1 - Bug] unit-verify expectations did not match systemd's rendering**
- **Found during:** Task 2
- **Issue:** NixOS renders `UnsetEnvironment` as one line per name (not one space-joined line), and `systemd-analyze verify` failed on the missing `postgresql.target` (an empty stand-in reads as masked).
- **Fix:** The check requires the three `UnsetEnvironment=` lines and verifies against a one-line stand-in `postgresql.target` placed on the unit path.
- **Files modified:** nix/checks.nix
- **Commit:** b5d3619

**Total deviations:** 2 auto-fixed (both check expectations, no change to the unit). **Impact:** none on behaviour; the unit text is as planned.

### Notes

- Orchestrator context: on the work server PostgreSQL runs in a rootless podman container under the operator's account at 127.0.0.1:5432, not as a NixOS `services.postgresql`. This unit is default-off and targets `services.postgresql` hosts, so it was built exactly as planned and the work server will not enable it; it uses the remote `vicmap-provision-db` path. The plan text does not assert that the work server uses `services.postgresql`, so no plan wording needed noting or changing.
- Research A10 predicted a stale last-run record for a provisioning failure; here the notify line read `record_state: fresh` and `systemd_result: exit-code` because the earlier scheduled start had just written a record. Notify wording is unchanged, as planned.

## Issues Encountered

None beyond the two check corrections above.

## Known Stubs

None.

## Threat Flags

None. All new surface (the superuser-run unit, its secret handling, the logging path) is in the plan's threat model (T-14-18 to T-14-22).

## Next Phase Readiness

Plan 14-07 adds the database disk options and VM tasks to the same three files; the provision fixtures and the `vm-provision` node are the pattern to follow. Plan 14-03 remains paused at its operator checkpoint and is not affected by this plan.

## Self-Check: PASSED

- Commits `3bfd54a`, `b5d3619`, `6f1a478` are on `main`.
- `nix build .#checks.x86_64-linux.{vm-provision,vm,module-eval,module-assertions,unit-verify,settings-merge,planted-secret}` exits 0 at HEAD.
- Acceptance greps: `vicmap-database-provision` in module.nix at least 2, `vm-provision` in vm-test.nix at least 1, `UnsetEnvironment` in module.nix 1, `provisionFixture` in checks.nix 4, `ensureUsers` in module.nix 2, `planted_scan` in vm-test.nix 4, `preflight ok` in vm-test.nix 2.
