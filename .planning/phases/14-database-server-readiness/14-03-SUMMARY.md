---
phase: 14-database-server-readiness
plan: 03
subsystem: infra
tags: [work-server, k-measurement, wal, audit-owner-rule, operator-evidence, containerised-postgres]

requires:
  - phase: 14-database-server-readiness
    provides: "14-01 gate decisions (D-256 Open Question 1) and 14-RESEARCH assumptions A1, A2, A6"
provides:
  - "14-WORK-SERVER.md: work-server layout, 31-order K re-measure, WAL settings, A6 verdict and the Decided values table"
  - "Decided multiple 29 (not the dev 6) and floor 21474836480"
  - "Evidence that the work server's PostgreSQL is a rootless container, not a NixOS services.postgresql"
affects: [14-07 module defaults, vicmap.toml recommended values, work server host configuration]

actuals:
  tokens: 7500
  tasks: 3
  commits: 1
plan_head_before: e6f869c14e5cfb89c04c8b88c739004d7da52cc1
plan_head_after: de8892108f43599540579e0422c519f99ee91bd0
commits: 1

tech-stack:
  added: []
  patterns:
    - "Operator checkpoints gather read-only evidence; one auto task records it and decides defaults by a fixed rule"

key-files:
  created:
    - .planning/phases/14-database-server-readiness/14-WORK-SERVER.md
  modified: []

key-decisions:
  - "multiple = 29 from worst live/unpacked ratio 12.21 (H05IWG): max(6, ceil(2 x 12.21 x 1.15)); dev value 6 would have been about 5x too low (A1 refuted)"
  - "min_free_bytes = 21474836480: max_wal_size is the 1 GiB default, archive_mode off, no replication slots, so the 20 GiB constant dominates and there is no open WAL risk"
  - "paths for the work server host configuration = [\"/var/lib/vicmap-database\"], not the literal rule output [\"/var/lib/postgresql\"], because the latter exists only inside the container; the module default stays [\"/var/lib/postgresql\"]"
  - "audit_owner_rule = pass (A6): vicmap_audit owned by a superuser that is neither role; both roles carry no elevated attribute; no stray CREATE; loader can read every vicmap table"

patterns-established:
  - "Record a departure from a mechanical rule next to the rule's literal output, with the reason, so the orchestrator can overrule it"

requirements-completed: [DISK-02, BOOT-02]

duration: 15min
completed: 2026-12-24
status: complete
---

# Phase 14 Plan 03: Work Server Record Summary

**Work-server measurements decide multiple 29 (worst ratio 12.21 across 31 orders), a 20 GiB floor, an audit-owner pass, and show the work server's PostgreSQL is a rootless container, so the path list needs the state directory.**

## Performance

- **Duration:** about 15 minutes for the auto task (two operator checkpoints before it)
- **Completed:** 2026-12-24
- **Tasks:** 3 (Tasks 1 and 2 are operator checkpoints answered by the operator; Task 3 is the only one that produced a file)
- **Files modified:** 1 created

## Accomplishments

- Recorded the layout (A2), roles and owners (A6), a 31-order K re-measure (A1), WAL settings (Pitfall 1), co-location (D-256) and the `## Decided values` table in `14-WORK-SERVER.md`, with only numbers, booleans, versions, counts and decided values.
- Decided values: multiple **29**, min_free_bytes **21474836480**, paths **["/var/lib/vicmap-database"]** (work-server host configuration), audit_owner_rule **pass**.
- A6 verdict **pass**: schemas `vicmap` and `vicmap_staging` owned by the loader, `vicmap_audit` by a superuser that is neither role; no elevated attributes on either role; both can log in; reader has no CREATE on `vicmap` or the database; loader has no CREATE on `public`; zero tables the loader cannot read. A provisioning run there would not fail closed on drift.
- Co-location: applies (item 1 yes). The literal recommendation (add `/var/lib/postgresql` to `[batch] free_space_check_paths`) names a path absent from the host, so the record gives the equivalent using the state directory with `min_free_bytes` at the floor.

## Task Commits

1. **Task 1: Operator layout, roles and owners** - no commit (checkpoint, answered by the operator)
2. **Task 2: Operator K re-measure** - no commit (checkpoint, answered by the operator)
3. **Task 3: Record the facts and decide multiple, floor and paths** - `de88921` (docs)

## Files Created/Modified

- `.planning/phases/14-database-server-readiness/14-WORK-SERVER.md` - the work-server record and Decided values table that plan 14-07 reads

## Decisions Made

See key-decisions. The substantive ones:

- **multiple 29, not 6.** Worst live/unpacked on the work server is 12.21 against 2.32 on dev; two coexisting copies give 24.42, times the 1.15 headroom factor gives 28.08, rounded up to 29. For the largest order on disk (2852656002 unpacked bytes) the gate then requires about 82.7 GB against 685187375104 bytes free.
- **Path list departs from the literal rule output** (see Deviations).

## Deviations from Plan

### Environment discovery (Rule 4 flavour, handled by recording, not by changing code)

**1. [Environment] PostgreSQL on the work server is a rootless container**
- **Found during:** operator checkpoint, before Task 3
- **Issue:** Research A2 and the plan assume a NixOS `services.postgresql` with a `postgres` OS user and `/var/lib/postgresql` on the host. On the work server PostgreSQL (17.5, not 18.6) runs in a rootless container; the data directory is a bind mount; there is no `postgres` OS user, no host `/var/lib/postgresql` and no PostgreSQL unit.
- **Fix:** Recorded as an environment correction at the top of the file and in "Plan 14-07 assumptions this invalidates"; no code changed.
- **Files modified:** `14-WORK-SERVER.md`

**2. [Fixed-rule departure, flagged] paths row**
- **Issue:** The plan's rule yields `["/var/lib/postgresql"]` when the data directory is under it, `pg_wal` is internal and there are no tablespaces; all three hold as reported, but the path is inside the container. On the host it does not exist, so the gate would report the database space unmeasurable on every run (D-260).
- **Decision:** The Decided values `paths` row holds `["/var/lib/vicmap-database"]` (same filesystem as the data bind mount, operator-verified with `df`; measured as given per D-258). The literal rule output and the reason are written beside the table. The module default is unchanged. The orchestrator can overrule this by editing one table row.
- **Files modified:** `14-WORK-SERVER.md`

**3. [Co-location wording] D-256 recommendation**
- The plan's wording names `/var/lib/postgresql` for `[batch] free_space_check_paths`; the record gives the same configuration with the state directory, for the same reason as above.

### Auto-fixed Issues

None.

## Issues Encountered

- The first reading of available bytes (675329396) was taken against a wrong path and is discarded in the record; 685187375104 is the figure used.
- **Unexplained 4x gap:** order PFYVKJ measures 9.26 live/unpacked on the work server against 2.32 on dev, on the same PostgreSQL major version. Likely causes are bloat after republishes, extra indexes, or shared target tables counted once per order by the measurement join. The fixed rule was applied to the measured worst ratio regardless; the multiple can be lowered if the cause is found and removed. Recorded in the file and flagged for the operator.

## Plan 14-07 Impact (for the orchestrator)

1. `multiple` default becomes **29** (14-07 assumed 6). The `vicmap.toml` recommended-values comment block, the `toml-loaders` expected JSON and the module-eval default assertions must use 29; 14-07's "only if the Decided values differ" clause fires.
2. `databaseDisk.mode` defaults to `off` on the work server because `services.postgresql.enable` is false there; its host configuration must set `mode = "local"` and `paths = [ "/var/lib/vicmap-database" ]` explicitly. 14-07 already makes an explicit local mode without a local loopback `services.postgresql` a warning rather than an error, so this evaluates.
3. The 14-05 provisioning unit (`provision.enable`) does not apply there; the remote `vicmap-provision-db` path is used. `postgresql.target` ordering and a `postgres` OS user do not exist on the work server.
4. `system_stats` is not available in the container image (0 rows in `pg_available_extensions`): `system_stats` mode is unusable on the work server, and 14-07's live `system_stats` proof stays VM-only. `local` or `budget` are the usable modes.
5. The 14-07 VM tracer's `statvfs("/var/lib/postgresql")` proof stays valid for NixOS hosts with `services.postgresql` but is not evidence about the work server.

## Known Stubs

None. This plan produces a planning record only.

## Threat Flags

None. The record holds no host name, address, device name, user name or password (verified by the plan's regex plus a manual search for the operator and container superuser names).

## Verification

- Verify 1 (four Decided values rows present, multiple >= 6, min_free_bytes >= 21474836480): exit 0
- Verify 2 (no IPv4 address, `/dev/` path or `@` in the record): exit 0

## Next Phase Readiness

Plan 14-07 can run with the Decided values table, with the five adjustments above. Remaining operator follow-up (non-blocking): find the cause of the 4x ratio gap on PFYVKJ; the multiple can be re-derived afterwards.

## Self-Check: PASSED

- FOUND: `.planning/phases/14-database-server-readiness/14-WORK-SERVER.md`
- FOUND: commit `de88921` (ancestor of HEAD)
