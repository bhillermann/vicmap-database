# Phase 14: Database Server Readiness - Discussion Log

> **Audit trail only.** Do not use as input to planning, research, or execution agents.
> Decisions are captured in CONTEXT.md; this log preserves the alternatives considered.

**Date:** 2026-12-23
**Phase:** 14-database-server-readiness
**Areas discussed:** Required-space rule, Check mode and failure, Provisioning SQL and passwords, Provisioning unit and remote path

---

## Required-space rule

| Option | Description | Selected |
|--------|-------------|----------|
| Multiple + floor | max(K × order size, fixed floor) | ✓ |
| Fixed floor only | one min_free_bytes for the database disk | |
| Multiple only | K × order size, no floor | |

| Option | Description | Selected |
|--------|-------------|----------|
| Unpacked GDB bytes | check after unpack, before stage | ✓ |
| Zip bytes | known before download or unpack, a looser proxy | |
| You decide | research picks | |

| Option | Description | Selected |
|--------|-------------|----------|
| Spike-measured defaults | measure database and WAL growth; floor about 20 GB; configurable | ✓ |
| Pick now, no spike | for example K=3, floor 20 GB | |
| Floor only, tune later | K=1 placeholder | |

| Option | Description | Selected |
|--------|-------------|----------|
| Configured list, all must pass | default /var/lib/postgresql; paths on the same st_dev counted once | ✓ |
| Single path only | /var/lib/postgresql | |
| Auto-discover from SHOW data_directory | needs pg_read_all_settings; may be untraversable | |

---

## Check mode and failure

| Option | Description | Selected |
|--------|-------------|----------|
| Explicit mode, module sets local | off/local/system_stats/budget; dev off; module local if local PG and loopback host | ✓ |
| Explicit mode, always required | no default | |
| Required on in the module | module refuses off | |

| Option | Description | Selected |
|--------|-------------|----------|
| Skip each order, distinct reason | skipped_disk_space plus an unmeasurable reason; hard failure | ✓ |
| Abort the batch up front | preflight probe, one code | |
| Both: preflight + per-order | | |

| Option | Description | Selected |
|--------|-------------|----------|
| db size + K×order ≤ budget | no floor; reported as budget | ✓ |
| db size ≤ budget only | ignores the incoming order | |
| You decide | | |

| Option | Description | Selected |
|--------|-------------|----------|
| Batch mode + per-order result | top-level {mode, kind}; per-order outcome with byte counts; schema bump | ✓ |
| Batch-level only | | |
| You decide | | |

---

## Provisioning SQL and passwords

| Option | Description | Selected |
|--------|-------------|----------|
| New bootstrap file + existing two | bootstrap (\gexec) → loader (idempotent) → audit_v2 (append-only) | ✓ |
| One combined script | \connect partway through | |
| You decide | | |

| Option | Description | Selected |
|--------|-------------|----------|
| Re-set every run | ALTER ROLE … PASSWORD via psql variable | ✓ |
| Set only on create | | |
| Opt-in reset flag | | |

| Option | Description | Selected |
|--------|-------------|----------|
| Fail closed, name the drift | raise before changing anything | ✓ |
| Enforce expected attributes | ALTER ROLE NOSUPERUSER … every run | |
| Warn and continue | | |

| Option | Description | Selected |
|--------|-------------|----------|
| Loader, opt-in provisioning | -v enable_system_stats=1 grants monitor_system_stats to the loader | ✓ |
| Separate monitor role | a fourth secret | |
| Document only | | |

---

## Provisioning unit and remote path

| Option | Description | Selected |
|--------|-------------|----------|
| Before each service start | main unit Requires=/After= the provision unit; never the timer | ✓ |
| On boot/switch only | wantedBy multi-user.target | |
| Manual start only | | |

| Option | Description | Selected |
|--------|-------------|----------|
| Repo SQL only | module asserts PostGIS is in extensions | ✓ |
| ensure* for database/extension, SQL for the rest | | |
| You decide | | |

| Option | Description | Selected |
|--------|-------------|----------|
| Packaged script, documented psql | vicmap-provision-db; the local unit uses the same command | ✓ |
| Docs only | | |
| Wrapper subcommand | conflicts with D-217 | |

| Option | Description | Selected |
|--------|-------------|----------|
| VM test with real PG | fresh, re-run no-op, planted drift, no password leaks, preflight passes | ✓ |
| Live dev DB + text tests | | |
| Both | | |

---

## Claude's Discretion

- Config section, key, option and reason-code names; the gate-outcome enum
- Where the gate code lives (keeping the injectable seams)
- The guard idiom for role and drift checks
- How vicmap-provision-db locates the credential files

## Deferred Ideas

None.
