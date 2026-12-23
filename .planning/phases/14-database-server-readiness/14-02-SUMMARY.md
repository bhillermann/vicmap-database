---
phase: 14-database-server-readiness
plan: 02
subsystem: database
tags: [provisioning, psql, postgis, idempotent-sql, nix-check, drift-guard, tracer, tdd]

requires:
  - phase: 03-validated-postgis-staging
    provides: db/provision_vicmap_loader.sql (D-59, D-60, D-72) and the staging privilege contract
  - phase: 07-audit-foundation
    provides: db/provision_vicmap_audit_v2.sql (kept byte-for-byte)
provides:
  - "packages.provision-db: the vicmap-provision-db command (bootstrap, loader, audit v2, verify; --dbname, --enable-system-stats)"
  - "db/bootstrap_vicmap_database.sql: guarded CREATE DATABASE through \\gexec with preconditions"
  - "db/provision_vicmap_loader.sql: re-runnable roles, schemas, audit tables and grants; passwords by \\getenv only; drift guards; opt-in system_stats"
  - "db/verify_vicmap_provisioning.sql: read-only post-check raising 'verify failed:'"
  - "nix/provision-snapshot.sql: catalog snapshot shared by the sandbox check and the 14-05 VM tests"
  - "checks.provision-sql: 15 scenarios on throwaway PostGIS clusters"
affects: [14-03 work-server facts, 14-05 provision unit and VM, 14-07 module options]

actuals:
  tokens: 12700
  tasks: 3
  commits: 4
plan_head_before: 694572de367842e605044926ff923b3de9595c8d
plan_head_after: 5c85efc31e250cdafe7adf9540237c67722e1acb
commits: 4

tech-stack:
  added: []
  patterns:
    - "Precondition and drift guards raise from a DO block under ON_ERROR_STOP (exit 3); never \\quit with a status"
    - "Password statements stay at top level behind \\if with :'var'; DO blocks hold no psql variable"
    - "Sandbox check runs the packaged command against a throwaway cluster and diffs a read-only catalog snapshot"

key-files:
  created:
    - db/bootstrap_vicmap_database.sql
    - db/verify_vicmap_provisioning.sql
    - nix/provision.nix
    - nix/provision-snapshot.sql
    - tests/test_provision_sql.py
  modified:
    - db/provision_vicmap_loader.sql
    - flake.nix
    - nix/checks.nix

key-decisions:
  - "vicmap_audit's owner is judged by attributes (a superuser that is neither pipeline role), never by CURRENT_USER (research A6)"
  - "The server-log check matches each password raw, as a logged E'...' literal (quote and backslash doubled) and by its shared tail; a raw-only match would miss a real leak"
  - "A loader in monitor_system_stats without the opt-in is drift; switching a server away from system_stats needs a hand REVOKE"

patterns-established:
  - "Mutation-prove a negative log check: removing SET log_statement from the loader fails scenario log"
  - "refuses <label> <exit|nonzero> <stderr fragment> <command>: one helper for every fail-closed scenario"

requirements-completed: [BOOT-01, BOOT-02]

coverage:
  - id: D1
    description: "vicmap-provision-db provisions a fresh PostGIS cluster and a second run leaves an identical catalog snapshot"
    requirement: BOOT-01
    verification:
      - kind: integration
        ref: "nix build .#checks.x86_64-linux.provision-sql (scenario twice-run, objects, login)"
        status: pass
    human_judgment: false
  - id: D2
    description: "Passwords reach psql only through \\getenv (environment or $CREDENTIALS_DIRECTORY); none on argv, in SQL text or in a log_statement = all server log"
    requirement: BOOT-02
    verification:
      - kind: integration
        ref: "provision-sql scenarios credentials-dir and log; tests/test_provision_sql.py CommandTest and LoaderSqlTest"
        status: pass
    human_judgment: false
  - id: D3
    description: "Unset, empty or malformed inputs and a role, schema or privilege drift fail closed before any change"
    requirement: BOOT-01
    verification:
      - kind: integration
        ref: "provision-sql scenarios unset, empty, sql-empty, bad-dbname, no-createdb, no-postgis, drift-superuser, drift-reader-create"
        status: pass
    human_judgment: false
  - id: D4
    description: "system_stats and the monitor_system_stats grant exist only with the explicit opt-in; a loader holding it without the opt-in is drift"
    requirement: BOOT-02
    verification:
      - kind: integration
        ref: "provision-sql scenarios opt-in and opt-in-drift"
        status: pass
    human_judgment: false

duration: 10min
completed: 2026-12-23
status: complete
---

# Phase 14 Plan 02: Idempotent Provisioning Summary

**`vicmap-provision-db` bootstraps the database, re-runs the loader and audit SQL as a no-op, takes passwords only from the environment or the credentials directory, and fails closed on every precondition and drift case, proven on throwaway PostGIS clusters.**

## Performance

- **Duration:** about 10 min of wall clock between the first and last commit; the plan was run in one session
- **Started:** 2026-12-23T03:50:00Z
- **Completed:** 2026-12-23T04:01:00Z
- **Tasks:** 3 of 3
- **Files modified:** 8 (5 created, 3 modified)

## Accomplishments

- The packaged command runs bootstrap (outside any transaction), loader and unchanged audit v2 (`--single-transaction`) and a read-only verify, each with `psql -X` and `ON_ERROR_STOP=1`. It is the separate output `packages.provision-db`; `packages.default` still has its 13 CLIs.
- `provision-sql` provisions a PostGIS cluster twice and diffs a catalog snapshot (role attributes, memberships, database, schema and audit table owners and ACLs, extensions): identical. Both roles log in with passwords holding a single quote, a double quote, a backslash, a dollar sign, a hash and a space, and again with the same values read from `$CREDENTIALS_DIRECTORY` with a trailing newline.
- Every guard is proven to refuse before changing anything (see Scenario evidence). The server log of a cluster running `log_statement = all` holds no password.

## Task Commits

1. **Task 1: Tracer, the packaged command and a twice-run sandbox check** - `c7e1eae` (feat)
2. **Task 2: Drift and precondition guards, opt-in system_stats, verify SQL, text pins**
   - RED `06dadc5` (test): 24 of 26 new tests fail on assertions
   - GREEN `2daf6c9` (feat): 46 tests pass (`test_provision_sql`, `ProvisionScriptTest`, `test_audit_provision`)
3. **Task 3: Sandbox proof of every guard, the credentials directory and a clean server log** - `5c85efc` (test)

**Plan metadata:** recorded in the docs commit that follows this file.

## Files Created/Modified

- `db/bootstrap_vicmap_database.sql` - dbname shape, can-create, postgis and (opt-in) system_stats preconditions, then `format('CREATE DATABASE %I')` through `\gexec` guarded by NOT EXISTS
- `db/provision_vicmap_loader.sql` - rewritten: superuser check, three session `SET log_*`, `\getenv`, password guards, nine drift guards, `ALTER ROLE` or `CREATE ROLE` per role, opt-in `system_stats` block; schemas, tables (publication DDL byte-identical) and grants kept
- `db/verify_vicmap_provisioning.sql` - read-only; 14 `verify failed:` checks
- `nix/provision.nix` - the `vicmap-provision-db` `writeShellApplication` with a SQL-only `lib.fileset` source
- `nix/provision-snapshot.sql` - ordered read-only catalog snapshot, no password column
- `flake.nix` - `packages.provision-db`
- `nix/checks.nix` - `provision-sql` check and the `pgPostgis` and `provisionDb` bindings
- `tests/test_provision_sql.py` - `BootstrapSqlTest`, `LoaderSqlTest`, `VerifySqlTest`, `CommandTest`

## Scenario evidence

All 15 `scenario ... : ok` lines printed by `nix build .#checks.x86_64-linux.provision-sql -L`: unset, empty, sql-empty, bad-dbname, no-createdb, no-postgis, twice-run, objects, login, credentials-dir, drift-superuser, drift-reader-create, opt-in, opt-in-drift, log.

The drift stderr line for a loader promoted to SUPERUSER (names `vicmap_loader`; snapshot and the loader's password hash unchanged afterwards):

```
psql:.../provision_vicmap_loader.sql:124: ERROR:  drift: role vicmap_loader has an attribute it must not have (SUPERUSER, CREATEDB, CREATEROLE, REPLICATION or BYPASSRLS); fix it by hand
```

Server log: zero hits for any planted value (raw, quote-and-backslash-doubled, or shared tail) over every run, and the positive control `CREATE TABLE IF NOT EXISTS vicmap_audit.orders` is present, so `log_statement = all` was on. A mutant with `SET log_statement = 'none'` removed fails scenario `log` ("a password reached the server log"), so the check can fail.

## Decisions Made

- vicmap_audit ownership is a drift test on attributes (not owned by either pipeline role, owner is a superuser), per research A6.
- `monitor_system_stats` membership without `--enable-system-stats` is drift (D-267); the second opt-in run is checked idempotent too.
- The `provision-sql` check keeps the plan's single `provision-sql` name and adds extra helper scenarios (twice-run, objects, login) beyond the 12 required.

## Deviations from Plan

### Auto-fixed Issues

**1. [Rule 1 - Bug] Planted-value log check could not detect a leak**
- **Found during:** Task 3 (mutation check of scenario `log`)
- **Issue:** The server logs a password as an `E'...'` literal with the quote and backslash doubled (`E'L''q"b\\s$d#h sp'`), so `grep -F -f` on the raw values never matched. With `SET log_statement = 'none'` removed the check still passed.
- **Fix:** `planted` now holds each value raw, each value with quotes and backslashes doubled, and the tails they share; the mutant now fails and the real loader passes.
- **Files modified:** `nix/checks.nix`
- **Verification:** mutant build failed with "scenario log: FAIL a password reached the server log"; restored loader build passes
- **Committed in:** `5c85efc`

---

**Total deviations:** 1 auto-fixed (Rule 1). **Impact on plan:** strengthens the T-14-06 proof; no scope change.

## TDD Gate Compliance

- RED `06dadc5` precedes GREEN `2daf6c9`. RED evidence classified `RED_EVIDENCE_OK` (`target_test_failed`); target `tests.test_provision_sql.LoaderSqlTest.test_every_drift_guard_precedes_the_first_change` failed on `assertGreaterEqual(0, 6)` because no `drift:` guard existed. Semantic assessment: the target executed and failed on the planned assertion for the intended reason (no guards yet), not on an import, syntax or fixture fault. The record is kept at `.planning/phases/14-database-server-readiness/14-02-red-evidence.json`.
- No REFACTOR commit was needed.

## Issues Encountered

- A `''` inside a Nix indented string (`'Bad-Name', ''`) ended the string early; replaced with `length(datname) = 0`.
- A throwaway PostgreSQL probe (to learn how the server spells a logged password) ran on a private socket under `/tmp` and was removed. No provisioning SQL ran against the dev database.

## User Setup Required

None - no external service configuration required.

## Known Stubs

None.

## Threat Flags

None. The new surface (a superuser psql session reading two environment names) is the one the plan's threat model covers (T-14-06 to T-14-11).

## Next Phase Readiness

- 14-03 can check the work server against the vicmap_audit ownership rule (research A6) read-only before anyone provisions there.
- 14-05 reuses `nix/provision-snapshot.sql` and `packages.provision-db` in the VM test and the optional unit; the unit must still unset the Graph credentials or carry a two-credential `LoadCredential=` (the command also unsets them itself).
- Switching a server away from `system_stats` needs a hand `REVOKE monitor_system_stats FROM vicmap_loader`; plan 14-07's option text should say so.

## Self-Check: PASSED

- Files: `db/bootstrap_vicmap_database.sql`, `db/provision_vicmap_loader.sql`, `db/verify_vicmap_provisioning.sql`, `nix/provision.nix`, `nix/provision-snapshot.sql`, `tests/test_provision_sql.py` present; `db/provision_vicmap_audit_v2.sql` unchanged (`git diff --quiet HEAD`).
- Commits `c7e1eae`, `06dadc5`, `2daf6c9`, `5c85efc` are ancestors of HEAD.
