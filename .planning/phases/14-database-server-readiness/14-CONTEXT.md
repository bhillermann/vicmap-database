# Phase 14: Database Server Readiness - Context

**Gathered:** 2026-12-23
**Status:** Ready for planning

<domain>
## Phase Boundary

Two deliverables, and nothing beyond them:

1. **Database disk gate (DISK-01..03).** Before loading an order, the batch checks that the database's disk can take it. It measures locally with `statvfs` on a traversable path, or remotely through `system_stats` or a configured size budget. An order that fails the gate is skipped with a closed disk reason. A check that cannot be measured fails closed with its own reason. The report stops saying `database_free_space: not_checked` whenever a check is configured.
2. **Idempotent provisioning (BOOT-01..03).** On a fresh server the `vicmap` database is created or checked. The loader and reader roles, the PostGIS extension and the audit schema are provisioned by SQL that can be re-run safely. Passwords arrive through psql variables from the credential files. An optional, default-off local unit runs the same SQL as `postgres` before the service.

Not in this phase: operator-resolved orders (Phase 15), any change to the completion verdict, superuser or `COPY FROM PROGRAM` helpers for the disk check.

</domain>

<decisions>
## Implementation Decisions

Numbering continues from Phase 13 (last was D-254).

### Carried forward (not re-asked)
- D-228/D-234: on the work server PostgreSQL is on the same host. The unit orders `After=`/`Wants=postgresql.target` when `services.postgresql.enable` is set.
- D-196: a disk-space skip is a hard failure in scheduled runs, so it sends the failure email (D-194/OPS-05). This holds for the new disk reasons too.
- D-165/D-166/WR-02: the existing `[batch]` free-space gates (`free_space_multiple`, `free_space_check_paths` + `min_free_bytes`) and `OrderRunStatus.SKIPPED_DISK_SPACE` stay as they are. The database gate is a separate check beside them.
- D-169 is superseded by this phase once a mode other than `off` is configured.
- D-114/D-170/D-179: `db/provision_vicmap_audit_v2.sql` only grows by appending. Its text test forbids words that would edit or drop objects.
- D-217/D-218: the `vicmap-database` wrapper runs as the service user, never a superuser, so provisioning is not a wrapper subcommand.
- MOD-04: no secret in `settings`, the store or argv.
- Out of scope (REQUIREMENTS): `COPY FROM PROGRAM`, superuser grants and untrusted-language helpers for disk checks. PITFALLS Pitfall 10: never statvfs a path on the client and call it the remote server's disk, and never infer locality from the host string.

### Required-space rule (DISK-01, DISK-02)
- **D-255:** The gate needs `max(K × the order's unpacked bytes, floor)` free on every measured filesystem. K covers staged tables, indexes, WAL and the live and staged copies existing side by side until swap. The floor keeps headroom for everything else on the disk.
- **D-256:** K applies to the order's **unpacked** size (the extracted run folder's total bytes). The gate therefore runs after unpack and before staging, which is where the order's skip and recorded reason happen. The zip and run folder stay in place, as with the D-166 skips.
- **D-257:** K and the floor come from a **research spike**: measure real growth in database and WAL disk usage during stage and publish for several orders, including a large one, on the dev database. Planning sets K with headroom over the worst measured ratio, the way `free_space_multiple = 5` came from 4.18×. The floor default is about **20 GB**. Both are configurable and bounded by the config loader.
- **D-258:** In local mode the operator configures a **list of paths** (default `["/var/lib/postgresql"]`). Each is measured exactly as given, with no nearest-ancestor fallback. Every one must meet the requirement. Paths on the same filesystem (same `st_dev`) are counted once, and a separate `pg_wal` or tablespace mount can be added. The paths must be traversable under the unit's hardening. Never stat the versioned data subdirectory, and never add the service user to group `postgres` (research SUMMARY item 2).

### Check mode and failure (DISK-01..03)
- **D-259:** A new optional config section (planning names it, for example `[database_disk]`) has an explicit `mode = "off" | "local" | "system_stats" | "budget"`. Only the chosen mode's keys are allowed, and the strict exact-key loaders reject anything else. The tracked dev `vicmap.toml` ships `off`, and its report keeps saying not checked. The NixOS module defaults the mode to `local` when `services.postgresql.enable` is true **and** the configured `[database] host` is loopback, and to `off` otherwise. That choice is made at module evaluation and is never inferred at runtime. — **Reversibility:** costly — a new TOML section and module option names that the module settings and operators depend on.
- **D-260:** A configured check that **cannot be measured** (a missing or unreadable path, `system_stats` absent, permission denied, a failed `pg_database_size`) skips **each order that reaches the gate** as `skipped_disk_space`, with a distinct closed reason (for example `database_free_space_unmeasurable`). That reason is separate from the "insufficient" reason (for example `database_insufficient_space`). It is a hard failure, so the email says the check is broken rather than that the disk is full. There is no up-front batch abort.
- **D-261:** **Budget mode** passes an order when `pg_database_size(current_database()) + K × unpacked bytes ≤ max_database_bytes`. The floor does not apply. The result is always reported as kind `budget`, never `free`.
- **D-262:** `system_stats` mode reads `pg_sys_disk_info()` over the loader's connection and needs the `monitor_system_stats` grant (D-266). Which disk row or mount it compares against is configured, and that row being missing is unmeasurable (D-260). The same `max(K × unpacked, floor)` rule applies, reported as kind `free`.
- **D-263:** **Report shape:** the top-level `database_free_space` becomes an object holding the mode and kind (`free` | `budget` | `not_checked`). Each order row gains its gate outcome (`passed` / `insufficient` / `unmeasurable` / not reached) with required and measured byte counts. It carries byte counts and closed codes only, never paths, mount names or hosts. The batch report `schema_version` is bumped, and anything that pins or reads that schema (scheduled classification, completion, tests) is updated deliberately. — **Reversibility:** costly — a published report schema read by `run_scheduled` and operators.
- The new reasons need the usual pin edits: three assertions each in `tests/test_evidence.py`, a failure-policy row, operator next-step text, and the `run_scheduled` classification allowlist so they count as hard failures. The Phase 13 notify hint table gets a line per new code, or falls back to the generic pointer (D-238).

### Provisioning SQL and passwords (BOOT-01, BOOT-02)
- **D-264:** Add a new `db/bootstrap_vicmap_database.sql`, run against the `postgres` database. It creates `vicmap` through a psql `\gexec` guard (`SELECT 'CREATE DATABASE …' WHERE NOT EXISTS (…) \gexec`, outside any transaction), or fails early with a clear precondition message (for example when the connecting role lacks `CREATEDB`). `db/provision_vicmap_loader.sql` becomes idempotent: guarded role creation, `CREATE … IF NOT EXISTS`, and no `REPLACE_WITH_1PASSWORD_VALUE` placeholders. `provision_vicmap_audit_v2.sql` stays append-only (D-170). The run order is bootstrap → loader → audit_v2. Each runs with `ON_ERROR_STOP=1`, and the text-pinned SQL tests are edited deliberately.
- **D-265:** On **every run**, existing roles get their password re-set with `ALTER ROLE … PASSWORD :'var'`, so the database always matches the credential file. Rotation is: update 1Password, then re-run provisioning. Values reach psql only as psql variables (`\getenv` from the environment or a credential file), never through argv, the store, rendered SQL or the journal (watch `log_statement`; research confirms whether the server logs the statement).
- **D-266:** **Drift fails closed.** If an existing object differs from the expected shape (the loader or reader has `SUPERUSER`/`CREATEDB`/`CREATEROLE`, a schema owned by the wrong role, the reader with `CREATE` on `vicmap`, and so on), a guard raises a message naming the drift **before** anything changes. Provisioning never silently rewrites privileges on a production database.
- **D-267:** The `system_stats` support is **opt-in in provisioning**: only when run with `-v enable_system_stats=1` does it `CREATE EXTENSION IF NOT EXISTS system_stats` and `GRANT monitor_system_stats TO vicmap_loader`. Off by default, so local and budget setups never widen the loader. No separate monitor role or new secret.

### Provisioning unit and remote path (BOOT-03)
- **D-268:** The packaged command `vicmap-provision-db` (D-212 naming) runs the three files in order through `psql`, with `ON_ERROR_STOP` and the password variables read from env or credential files. The operator supplies the superuser connection (standard `PG*` env, a prompted password) and it is never stored. This is the documented path for remote and dev databases, and the local unit calls the same command, so there is one code path. It is not a `vicmap-database` wrapper subcommand (D-217).
- **D-269:** The optional module unit `vicmap-database-provision.service` (option such as `provision.enable`, **default false**) runs as `postgres` over the local socket. When it is enabled, the main service `Requires=`/`After=` it, so the idempotent SQL is re-applied before each service start. New audit tables and password rotation therefore land without a hand step. The timer never starts it directly. If it fails, the main unit fails, which sends the failure email. It takes the loader and reader passwords from the same secret source as the service (the `environmentFile` or the opnix `LoadCredential=` path) and never the Graph secrets. Research picks the exact mechanics (for example `RemainAfterExit` vs re-running on every start) so that the "re-applied before each start" intent holds. — **Reversibility:** reversible.
- **D-270:** The unit and command run **only the repo SQL**. Nothing uses `services.postgresql.ensureDatabases`/`ensureUsers`, so the server path and the hand path run the same tested SQL. The module asserts, when `provision.enable` is set, that PostGIS (and `system_stats` if that mode is chosen) is in `services.postgresql.extensions`.
- **D-271:** **Proof:** extend the NixOS VM test with a fresh `services.postgresql` with PostGIS and `provision.enable = true`. It checks that provisioning runs, that a second run is a no-op (no errors, same catalog snapshot of roles, attributes, schemas, owners and grants), and that a planted drift (the loader given `SUPERUSER`) fails closed. It checks that password values appear in neither the store, `/proc/*/cmdline` nor the journal, and that `preflight_staging_privileges` passes as `vicmap_loader` afterwards. The VM test should also prove the local disk gate's paths are traversable under the hardening.

### Claude's Discretion
- Exact names: the config section and keys (`mode`, `paths`, `multiple`, `min_free_bytes`, `max_database_bytes`, the `system_stats` mount selector), the module options (`databaseDisk.*`, `provision.enable`), the closed reason codes, and the gate-outcome enum.
- Whether the gate's measuring code lives in `batch_local.py` (local) plus a small DB-side probe module (`system_stats`/budget), as long as everything is injectable for offline tests, as the existing `disk_usage` seams are.
- The guard idiom for the role and drift checks (`DO` blocks vs `\gexec`), within D-264..D-266.
- How `vicmap-provision-db` finds the credential files (env names mirror `VICMAP_DB_PASSWORD`/`VICMAP_READER_PASSWORD`, or `$CREDENTIALS_DIRECTORY`).

</decisions>

<canonical_refs>
## Canonical References

**Downstream agents MUST read these before planning or implementing.**

### Phase scope and requirements
- `.planning/ROADMAP.md` §"Phase 14: Database Server Readiness": goal, five success criteria, research flag (spike: order sizes and swap peak, co-location, Postgres layout, `system_stats`)
- `.planning/ROADMAP.md` §"Phase 999.5" and §"Phase 999.2": original backlog evidence (D-174 run 1 filled the host drive; the first provisioning failed with `database vicmap does not exist`)
- `.planning/REQUIREMENTS.md`: DISK-01..03, BOOT-01..03; Out of Scope (`COPY FROM PROGRAM`/superuser helpers)

### Research
- `.planning/research/SUMMARY.md`: items 2 (DB-disk mechanism ladder) and the DB bootstrap summary
- `.planning/research/PITFALLS.md` Pitfall 10 (measuring the wrong disk, WAL on other mounts, distinguishing unprovable from insufficient) and Pitfall 17 (`CREATE DATABASE` outside a transaction, `\gexec`, never in the timer)
- `.planning/research/ARCHITECTURE.md`: anti-pattern 6 (statvfs on an untraversable path)

### Prior phase contracts
- `.planning/phases/11-packaged-scheduled-run/11-CONTEXT.md`: D-194..D-209 (exit contract, D-196 disk skip as hard failure, closed vocabulary)
- `.planning/phases/12-nixos-module/12-CONTEXT.md`: D-217..D-235 (wrapper, hardening, secrets, `postgresql.target`)
- `.planning/phases/13-scoped-credential-and-failure-email/13-CONTEXT.md`: D-238 (per-code hint table, generic fallback)
- `.planning/milestones/v0.2-phases/09-batch-orchestrator/09-VERIFICATION.md`: item 3, the D-169 gap
- `.planning/milestones/v0.1-phases/03-validated-postgis-staging/03-04-SUMMARY.md`: the manual `CREATE DATABASE` precedent
- `.planning/WINDOWS.md` #4: the provisioning precondition issue

</canonical_refs>

<code_context>
## Existing Code Insights

### Reusable Assets
- `vicmap_acquire/batch_local.py`: `free_bytes`, `unpack_space_ok`, `extra_space_ok` (measure as given, `OSError` → fail). This is the model for the local gate and its injected `disk_usage` seam.
- `vicmap_acquire/config.py` (`BatchConfig`, `_free_space_check_paths`, `_bounded_integer`, `_OPTIONAL_SECTIONS`): strict exact-key loaders for the new section.
- `vicmap_acquire/staging.py` `preflight_staging_privileges`: the runtime proof the loader is least-privileged. Provisioning must leave it passing.
- `db/provision_vicmap_loader.sql` (141 lines, with a verification block of expected privileges) and `db/provision_vicmap_audit_v2.sql` (a `DO $guard$` precondition idiom).

### Established Patterns
- Closed `ReasonCode` additions need three assertions each in `tests/test_evidence.py`, a failure-policy row and operator next-step text (`evidence.py` ~line 636).
- Disk skips use `StepFailure(reason, status=OrderRunStatus.SKIPPED_DISK_SPACE)` and keep the zip, sidecar and intake rows (`batch.py` `ensure_unpack_space`, ~line 2168).
- Reports are closed-vocabulary and validated scalar by scalar. A `ValueError` aborts assembly (RPT-03). `REPORT_SCHEMA_VERSION = 1` is in `report.py`.
- Text-pinned SQL tests (`tests/test_audit_provision.py` and the like) assert the file's statements. Edits are deliberate.
- Differential oracles and injected seams keep tests offline. Live tests skip when their env is unset.

### Integration Points
- `vicmap_acquire/batch.py`: a new gate between unpack (`ensure_unpack_space`) and staging. The per-order gate outcome goes into the batch entry.
- `vicmap_acquire/report.py` (`database_free_space`, ~line 869, and order rows) and `vicmap_acquire/evidence.py` (the `not_checked` closed value, ~line 872).
- `vicmap_acquire/scheduled.py`: the classification allowlist for the new reasons (hard failures).
- `nix/module.nix`: the new config section rendering, the mode default from `services.postgresql.enable` plus a loopback host, the traversable read path for the local gate, the `provision.enable` unit with `Requires=`/`After=`, and the extension assertion.
- `nix/vm-test.nix` (already boots `services.postgresql`) and `nix/checks.nix`.
- `flake.nix` package: add `vicmap-provision-db` and put `psql` on its PATH.

</code_context>

<specifics>
## Specific Ideas

- The floor default is about 20 GB. K comes from measured data, never guessed.
- The email for an unmeasurable check must read as "the check is broken", not "the disk is full".
- Password rotation workflow: update 1Password, then re-run provisioning (or let the unit do it before the next start).

</specifics>

<deferred>
## Deferred Ideas

None. The discussion stayed within the phase scope.

</deferred>

---

*Phase: 14-database-server-readiness*
*Context gathered: 2026-12-23*
