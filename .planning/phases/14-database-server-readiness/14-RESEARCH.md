# Phase 14: Database Server Readiness - Research

**Researched:** 2026-12-23
**Domain:** Pre-load database-disk gate (statvfs / `system_stats` / size budget) in a Python batch, plus idempotent PostgreSQL provisioning (psql idioms, NixOS oneshot unit, VM proof)
**Confidence:** HIGH on codebase integration points, psql/systemd behaviour (each run locally this session) and `system_stats`; MEDIUM on K and the floor (6-order sample from the dev database); the real work server's filesystem layout is unconfirmed (operator step, A2)

<user_constraints>
## User Constraints (from CONTEXT.md)

### Locked Decisions

Numbering continues from Phase 13 (last was D-254).

#### Carried forward (not re-asked)
- D-228/D-234: on the work server PostgreSQL is on the same host. The unit orders `After=`/`Wants=postgresql.target` when `services.postgresql.enable` is set.
- D-196: a disk-space skip is a hard failure in scheduled runs, so it sends the failure email (D-194/OPS-05). This holds for the new disk reasons too.
- D-165/D-166/WR-02: the existing `[batch]` free-space gates (`free_space_multiple`, `free_space_check_paths` + `min_free_bytes`) and `OrderRunStatus.SKIPPED_DISK_SPACE` stay as they are. The database gate is a separate check beside them.
- D-169 is superseded by this phase once a mode other than `off` is configured.
- D-114/D-170/D-179: `db/provision_vicmap_audit_v2.sql` only grows by appending. Its text test forbids words that would edit or drop objects.
- D-217/D-218: the `vicmap-database` wrapper runs as the service user, never a superuser, so provisioning is not a wrapper subcommand.
- MOD-04: no secret in `settings`, the store or argv.
- Out of scope (REQUIREMENTS): `COPY FROM PROGRAM`, superuser grants and untrusted-language helpers for disk checks. PITFALLS Pitfall 10: never statvfs a path on the client and call it the remote server's disk, and never infer locality from the host string.

#### Required-space rule (DISK-01, DISK-02)
- **D-255:** The gate needs `max(K × the order's unpacked bytes, floor)` free on every measured filesystem. K covers staged tables, indexes, WAL and the live and staged copies existing side by side until swap. The floor keeps headroom for everything else on the disk.
- **D-256:** K applies to the order's **unpacked** size (the extracted run folder's total bytes). The gate therefore runs after unpack and before staging, which is where the order's skip and recorded reason happen. The zip and run folder stay in place, as with the D-166 skips.
- **D-257:** K and the floor come from a **research spike**: measure real growth in database and WAL disk usage during stage and publish for several orders, including a large one, on the dev database. Planning sets K with headroom over the worst measured ratio, the way `free_space_multiple = 5` came from 4.18×. The floor default is about **20 GB**. Both are configurable and bounded by the config loader.
- **D-258:** In local mode the operator configures a **list of paths** (default `["/var/lib/postgresql"]`). Each is measured exactly as given, with no nearest-ancestor fallback. Every one must meet the requirement. Paths on the same filesystem (same `st_dev`) are counted once, and a separate `pg_wal` or tablespace mount can be added. The paths must be traversable under the unit's hardening. Never stat the versioned data subdirectory, and never add the service user to group `postgres` (research SUMMARY item 2).

#### Check mode and failure (DISK-01..03)
- **D-259:** A new optional config section (planning names it, for example `[database_disk]`) has an explicit `mode = "off" | "local" | "system_stats" | "budget"`. Only the chosen mode's keys are allowed, and the strict exact-key loaders reject anything else. The tracked dev `vicmap.toml` ships `off`, and its report keeps saying not checked. The NixOS module defaults the mode to `local` when `services.postgresql.enable` is true **and** the configured `[database] host` is loopback, and to `off` otherwise. That choice is made at module evaluation and is never inferred at runtime. — **Reversibility:** costly — a new TOML section and module option names that the module settings and operators depend on.
- **D-260:** A configured check that **cannot be measured** (a missing or unreadable path, `system_stats` absent, permission denied, a failed `pg_database_size`) skips **each order that reaches the gate** as `skipped_disk_space`, with a distinct closed reason (for example `database_free_space_unmeasurable`). That reason is separate from the "insufficient" reason (for example `database_insufficient_space`). It is a hard failure, so the email says the check is broken rather than that the disk is full. There is no up-front batch abort.
- **D-261:** **Budget mode** passes an order when `pg_database_size(current_database()) + K × unpacked bytes ≤ max_database_bytes`. The floor does not apply. The result is always reported as kind `budget`, never `free`.
- **D-262:** `system_stats` mode reads `pg_sys_disk_info()` over the loader's connection and needs the `monitor_system_stats` grant (D-266). Which disk row or mount it compares against is configured, and that row being missing is unmeasurable (D-260). The same `max(K × unpacked, floor)` rule applies, reported as kind `free`.
- **D-263:** **Report shape:** the top-level `database_free_space` becomes an object holding the mode and kind (`free` | `budget` | `not_checked`). Each order row gains its gate outcome (`passed` / `insufficient` / `unmeasurable` / not reached) with required and measured byte counts. It carries byte counts and closed codes only, never paths, mount names or hosts. The batch report `schema_version` is bumped, and anything that pins or reads that schema (scheduled classification, completion, tests) is updated deliberately. — **Reversibility:** costly — a published report schema read by `run_scheduled` and operators.
- The new reasons need the usual pin edits: three assertions each in `tests/test_evidence.py`, a failure-policy row, operator next-step text, and the `run_scheduled` classification allowlist so they count as hard failures. The Phase 13 notify hint table gets a line per new code, or falls back to the generic pointer (D-238).

#### Provisioning SQL and passwords (BOOT-01, BOOT-02)
- **D-264:** Add a new `db/bootstrap_vicmap_database.sql`, run against the `postgres` database. It creates `vicmap` through a psql `\gexec` guard (`SELECT 'CREATE DATABASE …' WHERE NOT EXISTS (…) \gexec`, outside any transaction), or fails early with a clear precondition message (for example when the connecting role lacks `CREATEDB`). `db/provision_vicmap_loader.sql` becomes idempotent: guarded role creation, `CREATE … IF NOT EXISTS`, and no `REPLACE_WITH_1PASSWORD_VALUE` placeholders. `provision_vicmap_audit_v2.sql` stays append-only (D-170). The run order is bootstrap → loader → audit_v2. Each runs with `ON_ERROR_STOP=1`, and the text-pinned SQL tests are edited deliberately.
- **D-265:** On **every run**, existing roles get their password re-set with `ALTER ROLE … PASSWORD :'var'`, so the database always matches the credential file. Rotation is: update 1Password, then re-run provisioning. Values reach psql only as psql variables (`\getenv` from the environment or a credential file), never through argv, the store, rendered SQL or the journal (watch `log_statement`; research confirms whether the server logs the statement).
- **D-266:** **Drift fails closed.** If an existing object differs from the expected shape (the loader or reader has `SUPERUSER`/`CREATEDB`/`CREATEROLE`, a schema owned by the wrong role, the reader with `CREATE` on `vicmap`, and so on), a guard raises a message naming the drift **before** anything changes. Provisioning never silently rewrites privileges on a production database.
- **D-267:** The `system_stats` support is **opt-in in provisioning**: only when run with `-v enable_system_stats=1` does it `CREATE EXTENSION IF NOT EXISTS system_stats` and `GRANT monitor_system_stats TO vicmap_loader`. Off by default, so local and budget setups never widen the loader. No separate monitor role or new secret.

#### Provisioning unit and remote path (BOOT-03)
- **D-268:** The packaged command `vicmap-provision-db` (D-212 naming) runs the three files in order through `psql`, with `ON_ERROR_STOP` and the password variables read from env or credential files. The operator supplies the superuser connection (standard `PG*` env, a prompted password) and it is never stored. This is the documented path for remote and dev databases, and the local unit calls the same command, so there is one code path. It is not a `vicmap-database` wrapper subcommand (D-217).
- **D-269:** The optional module unit `vicmap-database-provision.service` (option such as `provision.enable`, **default false**) runs as `postgres` over the local socket. When it is enabled, the main service `Requires=`/`After=` it, so the idempotent SQL is re-applied before each service start. New audit tables and password rotation therefore land without a hand step. The timer never starts it directly. If it fails, the main unit fails, which sends the failure email. It takes the loader and reader passwords from the same secret source as the service (the `environmentFile` or the opnix `LoadCredential=` path) and never the Graph secrets. Research picks the exact mechanics (for example `RemainAfterExit` vs re-running on every start) so that the "re-applied before each start" intent holds. — **Reversibility:** reversible.
- **D-270:** The unit and command run **only the repo SQL**. Nothing uses `services.postgresql.ensureDatabases`/`ensureUsers`, so the server path and the hand path run the same tested SQL. The module asserts, when `provision.enable` is set, that PostGIS (and `system_stats` if that mode is chosen) is in `services.postgresql.extensions`.
- **D-271:** **Proof:** extend the NixOS VM test with a fresh `services.postgresql` with PostGIS and `provision.enable = true`. It checks that provisioning runs, that a second run is a no-op (no errors, same catalog snapshot of roles, attributes, schemas, owners and grants), and that a planted drift (the loader given `SUPERUSER`) fails closed. It checks that password values appear in neither the store, `/proc/*/cmdline` nor the journal, and that `preflight_staging_privileges` passes as `vicmap_loader` afterwards. The VM test should also prove the local disk gate's paths are traversable under the hardening.

### Claude's Discretion
- Exact names: the config section and keys (`mode`, `paths`, `multiple`, `min_free_bytes`, `max_database_bytes`, the `system_stats` mount selector), the module options (`databaseDisk.*`, `provision.enable`), the closed reason codes, and the gate-outcome enum.
- Whether the gate's measuring code lives in `batch_local.py` (local) plus a small DB-side probe module (`system_stats`/budget), as long as everything is injectable for offline tests, as the existing `disk_usage` seams are.
- The guard idiom for the role and drift checks (`DO` blocks vs `\gexec`), within D-264..D-266.
- How `vicmap-provision-db` finds the credential files (env names mirror `VICMAP_DB_PASSWORD`/`VICMAP_READER_PASSWORD`, or `$CREDENTIALS_DIRECTORY`).

### Deferred Ideas (OUT OF SCOPE)
None. The discussion stayed within the phase scope.
</user_constraints>

<phase_requirements>
## Phase Requirements

| ID | Description | Research Support |
|----|-------------|------------------|
| DISK-01 | Same-host DB: skip an order with a disk-space reason when the DB filesystem lacks configured free space (statvfs on a traversable path) instead of `not_checked` | Measured K and floor (Spike 1); statvfs on a mode-0000 directory succeeds while its child fails (Spike 3); hook point between `preflight_ownership` and `stage` (Integration Map); report object and per-order gate row (Pattern 4) |
| DISK-02 | Remote DB: `system_stats` (`pg_sys_disk_info`) or a configured size budget, a budget reported as `budget` never `free` | `pg_sys_disk_info()` columns and Linux quirks read from upstream source (Spike 4); `system_stats` 4.1 exists in the locked nixpkgs for PG 18; `pg_database_size` needs only CONNECT; probe functions go in `audit.py` because of `DriverImportPolicyTest` |
| DISK-03 | A configured check that cannot be measured fails closed with a distinct reason | Two new `ReasonCode`s on `Stage.BATCH`, exact pin-edit inventory (Pin Inventory), per-order skip semantics and the config loader must NOT require paths to exist at load |
| BOOT-01 | Fresh server: create or check `vicmap` outside a transaction, re-run is a no-op, or fail early with a clear precondition | `\gexec` guard run twice on a throwaway PG 18.6 (Spike 5); `\quit 3` does not set an exit status, so use `RAISE` under `ON_ERROR_STOP` (exit 3) |
| BOOT-02 | Idempotent loader and reader SQL; passwords via psql variables from credential files, never store, argv or rendered SQL | `\getenv` + `\gset`/`\if` role idiom, empty and unset password traps, `log_statement` leak and its `SET` mitigation, drift guard prototype (Spike 5, Pitfalls 5-7) |
| BOOT-03 | Optional default-off local unit as `postgres` that creates DB, PostGIS, roles and audit schema before the service; never part of the timer | `Requires=`+oneshot without `RemainAfterExit` re-runs on every start and on every retry; `OnFailure=` fires when the dependency fails (Spike 6, systemd 260.5 locally); `UnsetEnvironment=` keeps the Graph secrets out (Spike 6); VM test design |
</phase_requirements>

## Summary

The gate is a small, closed addition on top of existing seams. `process_order` calls `runtime.ensure_unpack_space(acquired)` then `runtime.discover(...)` then `runtime.preflight_ownership(...)` then `runtime.stage(...)`; the new gate belongs after `preflight_ownership` and before the `check_alive`/`stage` pair, as a new defaulted `BatchRuntime` field. It measures the unpacked run folder with the existing `_tree_bytes`, applies `max(K × unpacked, floor)` against `shutil.disk_usage` for each distinct `st_dev` in a configured path list (local), `pg_sys_disk_info()` (system_stats), or `pg_database_size()` (budget), and returns a result that is both written to the order's report row and, on failure, raised as `StepFailure(reason, status=SKIPPED_DISK_SPACE)`. Two new `ReasonCode`s on the existing `Stage.BATCH` (no new stage, so the stage count stays 24) are enough; the scheduled classifier already treats any `ReasonCode` on a `skipped_disk_space` row as a hard failure, so the work there is the oracle test and the notify hint table, not classifier logic.

K and the floor were measured. On the dev database (31.2 GB, PG 17.5) the live table bytes (heap+TOAST+indexes) per unpacked delivery byte are 1.60 to 2.32 across the six orders whose unpacked size is on record. A staged copy and the live copy coexist until the swap, so the worst measured peak is 2 × 2.32 = 4.64 × unpacked; `K = 5` leaves only 8% headroom, `K = 6` leaves 29% (the 4.18 → 5 precedent left 17%). WAL is not proportional: on a throwaway PG 18.6 cluster a 2.8 GB table plus index load generated 5.66 GB of WAL, yet `pg_wal` peaked at 1.17 GB because checkpoints recycle it (default `max_wal_size` 1 GB). So WAL belongs in the floor, not in K. Recommended defaults: `multiple = 6`, `min_free_bytes = 21474836480` (20 GiB), bounds reusing `(1, 100)` and `(1, 1024**5)`.

Provisioning is idiom-level work but has five verified traps: `\quit 3` exits 0; an empty password env var silently clears the role's password; `\getenv` leaves an unset variable unchanged; statement logging records the literal password unless the script first runs `SET log_statement = 'none'` (and two sibling settings); and `\if` plus `\gset` is the only way to branch on role existence while still interpolating `:'var'` (psql does not interpolate inside `DO $$`). The unit pattern works: a `Type=oneshot` provision unit without `RemainAfterExit`, pulled in by `Requires=`+`After=` from the main service, re-runs on every start and every retry, and a failing dependency still triggers the main unit's `OnFailure=` (verified on systemd 260.5; the VM test must reconfirm on the pinned 261.1).

**Primary recommendation:** Build the gate as a pure, injectable function in `batch_local.py` plus cursor-only probe functions in `audit.py` (a new psycopg-importing module would fail `DriverImportPolicyTest`), wire it as a defaulted `BatchRuntime` field after `preflight_ownership`, set `multiple = 6` and a 20 GiB floor, and ship provisioning as three guarded psql files run by a `vicmap-provision-db` shell command packaged as a separate flake output (so `packages.default` keeps its pinned 14 binaries and no-secret-name rule), proven by a fast Nix sandbox check on a throwaway PostGIS cluster and by the VM test.

## Architectural Responsibility Map

| Capability | Primary Tier | Secondary Tier | Rationale |
|------------|-------------|----------------|-----------|
| Local free-space measure (`statvfs`) | App host process (batch, service user) | Module (path default, hardening) | Only valid when the DB is on the same host; module decides the mode at evaluation (D-259), never at runtime |
| Remote free-space measure (`pg_sys_disk_info`) | Database server (extension) | App host (loader connection, read-only query) | The server's own mounts are the only truthful source; the loader needs `monitor_system_stats` |
| Budget measure (`pg_database_size`) | Database server | App host (comparison) | Needs only CONNECT; reported as `budget`, never `free` |
| Gate decision and reason | App host (`batch.py`, `batch_local.py`) | Evidence vocabulary (`evidence.py`) | Per-order skip with closed reason, report row, hard-failure classification |
| Report object and schema bump | App host (`report.py`) | Scheduled classifier (`scheduled.py`) | Closed-vocabulary, byte counts only |
| Database/role/extension/audit provisioning | Database server (SQL run as superuser) | `vicmap-provision-db` command, optional unit as `postgres` | `CREATE DATABASE`, `CREATE EXTENSION postgis`, `CREATE ROLE` need superuser; never the timer or the service user |
| Password delivery to psql | Credential source (EnvironmentFile or `LoadCredential`) | Provision command (`\getenv`) | Passwords must not reach store, argv, rendered SQL or journal |
| Re-apply before each start | systemd (`Requires=`/`After=` oneshot) | Module | Keeps new audit tables and rotation hands-free without joining the timer |
| Drift detection | SQL guard (`DO` block) before any change | VM test (planted drift) | Fails closed on production, never rewrites privileges |

## Project Constraints (from CLAUDE.md)

No `CLAUDE.md` or `.claude/` directory exists in the repository root (checked). Binding conventions come from CONTEXT and the code:
- No secret in `settings`, the Nix store, argv, rendered SQL or the journal (MOD-04, D-265). The store is world-readable.
- Closed vocabulary only in reports, events and email: byte counts and closed codes, never paths, mount names or hosts (D-263, NOTIF-01).
- `db/provision_vicmap_audit_v2.sql` is append-only; its text test forbids `REVOKE|ALTER|DROP|TRUNCATE|DELETE|UPDATE` and any psql meta-command line, and never names `vicmap_reader` (VERIFIED: `tests/test_audit_provision.py` `test_the_reader_role_is_never_named_and_nothing_is_revoked_or_altered`, `test_no_psql_meta_command_line`).
- A new module may not import a database driver unless reviewed into `DriverImportPolicyTest` (VERIFIED: `tests/test_staging.py:724` `_DRIVER_EXEMPT_MODULES = frozenset({"staging.py", "publish.py", "audit.py"})`).
- Tests are Python `unittest`; Nix checks are built from the git flake, never `path:.` (13-VALIDATION).
- Use the `Write` tool for files; user-facing prose avoids emojis.

## Standard Stack

### Core
| Library / tool | Version | Purpose | Why standard |
|----------------|---------|---------|--------------|
| Python stdlib `shutil.disk_usage`, `os.stat`, `os.lstat` | Python 3.14.7 (locked) | statvfs measure and `st_dev` de-duplication | Already the repo seam (`free_bytes(path, *, disk_usage=shutil.disk_usage)`); injectable for offline tests |
| psycopg | 3.3.4 (locked) | Probe queries (`pg_database_size`, `pg_sys_disk_info`) | Only inside `audit.py`; reuses `audit.read_transaction` |
| `psql` (PostgreSQL client) | 18.6 from `pkgs.postgresql` | Run the three SQL files | `\getenv` needs psql 15 or newer; dev shell already ships 18.6 |
| `system_stats` extension | 4.1 in nixpkgs PG 18 packages | Remote disk measure (`pg_sys_disk_info`) | Upstream EnterpriseDB extension; the only non-superuser-helper route (PITFALLS Pitfall 10) |
| PostGIS | 3.6.4 in nixpkgs PG 18 packages | `CREATE EXTENSION postgis` target | Already required by the pipeline |
| systemd | 261.1 pinned (VM), 260.5 local | `Requires=`/`After=` oneshot, `UnsetEnvironment=`, `LoadCredential=` | Module already built on it |

### Supporting
| Tool | Purpose | When to use |
|------|---------|-------------|
| `pkgs.writeShellApplication` | The `vicmap-provision-db` command with `runtimeInputs = [ pkgs.postgresql ]` | Same pattern as `vicmap-with-secrets` in `nix/module.nix` (shellcheck at build) |
| `pkgs.postgresql.withPackages (ps: [ ps.postgis ])` | Throwaway cluster in a Nix sandbox check | Fast offline proof of idempotency, drift and precondition messages |
| NixOS `testers.runNixOSTest` | VM proof (D-271) | Existing pattern in `nix/vm-test.nix`; `/dev/kvm` is present here |

### Alternatives Considered
| Instead of | Could use | Tradeoff |
|------------|-----------|----------|
| New probe module | Cursor functions in `audit.py` | A new module importing psycopg breaks `DriverImportPolicyTest` until reviewed in; `audit.py` is already exempt and already has `read_transaction` and `read_staging_tables(cursor, ...)` as the model |
| `vicmap-provision-db` inside `packages.default` | Separate output `packages.provision-db` (recommended) | `packages.default` pins exactly the CLI list in `flake.nix` and `EXPECTED_BINARIES`, and tests forbid secret env names in its wrappers (`FORBIDDEN_IN_WRAPPERS`); the command and its SQL name `VICMAP_DB_PASSWORD`. Putting it in `default` means editing those pins deliberately |
| `EnvironmentFile=` for the provision unit | `EnvironmentFile=` plus `UnsetEnvironment=` of the three Graph names (recommended for the environmentFile path); opnix path: `LoadCredential=` of only the two DB credentials | Verified: `UnsetEnvironment=` removes a name loaded by `EnvironmentFile=` before the process starts |

**Installation:** no new Python dependency. Nix side: add `db/` to a new flake output's fileset; `ps.system_stats` only in the VM test node and for operators of a remote server.

**Version verification:** `nix eval` against the locked nixpkgs (`/nix/store/wswvrdgsdx3zq9gy1mqnbqnvdh087bbn-source`) returned `postgresql 18.6 postgis=3.6.4 system_stats=4.1`; `meta.broken = false` for `system_stats` [VERIFIED: nix eval, this session]. Upstream tags `v4.1`, `v4.0`, `v3.2.1`, `v3.2` [VERIFIED: gh api repos/EnterpriseDB/system_stats/tags].

## Package Legitimacy Audit

This phase installs no PyPI, npm or crates package. The only new artefacts are nixpkgs derivations from the project's locked, authoritative package set: `postgresql` (already in the dev shell), `postgresql.pkgs.postgis` (already needed) and `postgresql.pkgs.system_stats` (used only by the VM test and by operators who choose `system_stats` mode). `gsd-tools package-legitimacy` covers npm, PyPI and crates, so it was not run.

| Package | Registry | Age | Downloads | Source Repo | Verdict | Disposition |
|---------|----------|-----|-----------|-------------|---------|-------------|
| postgresql 18.6 | nixpkgs (locked rev) | n/a | n/a | postgresql.org | n/a | Approved, already in use |
| postgis 3.6.4 | nixpkgs `postgresql.pkgs` | n/a | n/a | postgis.net | n/a | Approved, already in use |
| system_stats 4.1 | nixpkgs `postgresql.pkgs` | upstream tag v4.1 | n/a | github.com/EnterpriseDB/system_stats | n/a | Approved: it is a nixpkgs package, `meta.broken = false`, source URL `https://github.com/EnterpriseDB/system_stats/archive/refs/tags/v4.1.tar.gz` |

**Packages removed due to [SLOP] verdict:** none
**Packages flagged as suspicious [SUS]:** none

## Architecture Patterns

### System Architecture Diagram

```
 timer ──starts──> vicmap-database.service ──Requires/After (only if provision.enable)──> vicmap-database-provision.service (User=postgres, oneshot, no RemainAfterExit)
                      │                                                                        │ psql over /run/postgresql socket
                      │                                                                        v
                      │                                              bootstrap (-d postgres) -> loader (-d vicmap) -> audit_v2 (-d vicmap)
                      │                                              guards first, then roles/schemas/grants; passwords via \getenv
                      v
              run_scheduled -> run_baseline (batch)
                                   │ per order
                                   v
   acquire zip -> ensure_unpack_space (D-165, zip bytes) -> discover (unpack + manifest) -> preflight_ownership
                                   │
                                   v
                    ensure_database_space(discovered)   <-- NEW gate (defaulted BatchRuntime field)
                       unpacked = tree bytes of run_directory
                       required = max(K * unpacked, floor)         (budget: K * unpacked vs max_database_bytes - pg_database_size)
                       mode off ........ result "not_reached"/not checked, continue
                       mode local ...... for each distinct st_dev of configured paths: disk_usage(path).free >= required
                       mode system_stats  loader connection: pg_sys_disk_info() row where mount_point == configured
                       mode budget ..... loader connection: pg_database_size(current_database())
                         ├─ passed ........ record result, continue to check_alive -> stage -> publish
                         ├─ insufficient .. StepFailure(DATABASE_INSUFFICIENT_SPACE,  status=SKIPPED_DISK_SPACE)
                         └─ unmeasurable .. StepFailure(DATABASE_FREE_SPACE_UNMEASURABLE, status=SKIPPED_DISK_SPACE)
                                   v
              OrderOutcome.database_space -> BatchOrderEntry -> report row; run-level database_free_space object
                                   v
              scheduled.py _batch_findings: status skipped_disk_space + ReasonCode => hard failure => OnFailure= email (hint from HINTS table)
```

### Integration Map (verified locations)

| Concern | Where | Verbatim anchor |
|---------|-------|-----------------|
| Hook point | `vicmap_acquire/batch.py:548-559` in `process_order` | `runtime.ensure_unpack_space(acquired)` / `discovered = runtime.discover(order_id, acquired)` / `runtime.preflight_ownership(order_id, discovered)` / `runtime.stage(discovered)` |
| Existing skip construction | `batch.py:2171-2180` | `raise StepFailure(ReasonCode.BATCH_INSUFFICIENT_SPACE_FOR_UNPACK, status=OrderRunStatus.SKIPPED_DISK_SPACE)` |
| `BatchRuntime` rule | `batch.py` docstring | "Later plans may add fields only with defaults, so existing runtimes and tests keep constructing." |
| Run directory and size | `DiscoveredRun.run_directory`; `batch_local._tree_bytes(path)` | lstat sizes, never follows symlinks; wrap it in a public function |
| Report constant (shared!) | `report.py:24` `REPORT_SCHEMA_VERSION = 1`, used at `report.py:261` (inventory) and `report.py:855` (batch) | Bumping the shared constant also changes `inventory.json`. Add `BATCH_REPORT_SCHEMA_VERSION = 2` and use it only at line 855 |
| Report free-space value | `report.py:435` `DATABASE_FREE_SPACE_NOT_CHECKED = "not_checked"`; `report.py:869` `"database_free_space": DATABASE_FREE_SPACE_NOT_CHECKED,` | Replace the scalar with an object; assemble function gets a new parameter |
| Order row builder | `report.py` `_batch_order_row`, `BatchOrderEntry` (frozen dataclass with defaulted fields) | Add a defaulted `database_space` field; `_batch_entries` in `batch.py` builds entries from `OrderOutcome` |
| Config loader model | `config.py:57` `_OPTIONAL_SECTIONS = frozenset(`; `config.py:67` `_FREE_SPACE_MULTIPLE_BOUNDS = (1, 100)`; `config.py:85` `_MIN_FREE_BYTES_BOUNDS = (1, 1024**5)` | New section name must be added to `_OPTIONAL_SECTIONS`, otherwise `load_config` rejects the TOML in every CLI |
| Preflight | `scheduled.py:1260` `load_batch_config(config_path)` | Add the new loader call so a bad section is a preflight `config_invalid`, not a per-order surprise |
| Classifier | `scheduled.py` `_batch_findings` | `else:  # failed, skipped_disk_space` then `findings.hard = True` and codes added when `reason in evidence._REASON_CODE_VALUES`; new reasons are hard automatically |
| DB read model | `audit.py` `read_transaction(policy, password)` and `read_staging_tables(cursor, *, staging_schema)` | Add `read_database_size(cursor)` and `read_disk_info(cursor)` in the same style; `ProductionDatabase` exposes them |

### Recommended Project Structure
```
vicmap_acquire/
├── batch_local.py        # + unpacked_bytes(), database_space_check() (pure, injectable disk_usage / device_of)
├── audit.py              # + read_database_size(cursor), read_disk_info(cursor) (no new driver import)
├── config.py             # + DatabaseDiskConfig, load_database_disk_config (no is_dir(): D-260)
├── evidence.py           # + 2 ReasonCodes (Stage.BATCH), policy rows, gate closed sets
├── report.py             # + BATCH_REPORT_SCHEMA_VERSION, database_free_space object, order-row field
├── batch.py              # + BatchRuntime.ensure_database_space, OrderOutcome.database_space, wiring
├── notify.py             # + 2 HINTS entries (optional, D-238)
db/
├── bootstrap_vicmap_database.sql     # NEW, run against `postgres`
├── provision_vicmap_loader.sql       # rewritten idempotent
├── provision_vicmap_audit_v2.sql     # unchanged (append-only)
└── verify_vicmap_provisioning.sql    # OPTIONAL read-only post-check (discretion)
nix/
├── module.nix            # + databaseDisk.*, provision.*, assertions, unit
├── provision.nix         # NEW (or inline): vicmap-provision-db writeShellApplication + SQL dir
├── checks.nix            # + provision-sql sandbox check, module assertions, toml-loaders row
└── vm-test.nix           # + vm-provision
tests/
├── test_database_disk.py        # NEW: gate core
├── test_database_disk_config.py # NEW (or inside test_inventory_config.py)
└── test_provision_sql.py        # NEW: text pins for bootstrap and loader
```

### Pattern 1: The pure gate (offline, injectable)
**What:** one function that takes the order's unpacked bytes, the config, and injected measurers, and returns a frozen result; the caller maps it to `StepFailure` or a recorded pass.
**When to use:** all four modes; `off` never calls it.
```python
# Source: modelled on vicmap_acquire/batch_local.py extra_space_ok (measure as given, OSError -> fail)
@dataclass(frozen=True)
class GateResult:
    outcome: str            # "passed" | "insufficient" | "unmeasurable"
    kind: str               # "free" | "budget"
    required_bytes: int
    measured_bytes: int | None   # None when unmeasurable

def check_local(paths, required, *, disk_usage=shutil.disk_usage, device_of=lambda p: os.stat(p).st_dev):
    seen, lowest = set(), None
    for path in paths:                      # measured exactly as given: no nearest-ancestor fallback
        try:
            device = device_of(path)
            if device in seen:
                continue
            free = disk_usage(path).free    # f_bavail * f_frsize
        except OSError:
            return GateResult("unmeasurable", "free", required, None)
        seen.add(device)
        lowest = free if lowest is None else min(lowest, free)
    if lowest is None:
        return GateResult("unmeasurable", "free", required, None)
    return GateResult("passed" if lowest >= required else "insufficient", "free", required, lowest)
```
Equal passes (same as `extra_space_ok`). A negative budget remainder is clamped to 0 before it reaches `evidence._require_count`.

### Pattern 2: Budget as the same comparison
Report `required_bytes = K × unpacked` and `measured_bytes = max(0, max_database_bytes − pg_database_size)`, so the comparison `measured >= required` is identical in every mode and `kind` (`free` or `budget`) carries the meaning (D-261: no floor in budget mode).

### Pattern 3: psql role idiom (verified on psql 18.6)
```sql
-- Source: run on a throwaway PG 18.6 cluster this session; not from docs
\set ON_ERROR_STOP on
SET log_statement = 'none';
SET log_min_duration_statement = -1;
SET log_min_error_statement = 'panic';
\getenv loader_pw VICMAP_DB_PASSWORD
\getenv reader_pw VICMAP_READER_PASSWORD
SELECT (:{?loader_pw} AND :{?reader_pw}) AS have_vars \gset
\if :have_vars
\else
DO $$ BEGIN RAISE EXCEPTION 'precondition failed: VICMAP_DB_PASSWORD and VICMAP_READER_PASSWORD must both be set'; END $$;
\endif
SELECT (length(:'loader_pw') > 0 AND length(:'reader_pw') > 0) AS pw_ok \gset
\if :pw_ok
\else
DO $$ BEGIN RAISE EXCEPTION 'precondition failed: a password value is empty'; END $$;
\endif
-- drift guard first: nothing has changed yet when it raises
DO $guard$
DECLARE r record;
BEGIN
  FOR r IN SELECT rolname FROM pg_roles
           WHERE rolname IN ('vicmap_loader','vicmap_reader')
             AND (rolsuper OR rolcreatedb OR rolcreaterole OR rolreplication OR rolbypassrls)
  LOOP
    RAISE EXCEPTION 'drift: role % has a privileged attribute; fix it by hand', r.rolname;
  END LOOP;
END
$guard$;
SELECT EXISTS (SELECT FROM pg_roles WHERE rolname = 'vicmap_loader') AS loader_exists \gset
\if :loader_exists
ALTER ROLE vicmap_loader LOGIN PASSWORD :'loader_pw';
\else
CREATE ROLE vicmap_loader LOGIN PASSWORD :'loader_pw';
\endif
```
Measured outcomes of this exact shape: first run `CREATE ROLE`, second run `ALTER ROLE`, both exit 0 under `--single-transaction`; unset variable exits 3 with the message; empty variable exits 3 with the message; a loader given `CREATEDB` exits 3 naming the drift and changes nothing.

### Pattern 4: Report shape (recommended names, Claude's discretion)
```json
"database_free_space": {"mode": "local", "kind": "free", "multiple": 6, "floor_bytes": 21474836480}
// order row (closed vocabulary, counts only):
"database_space": {"outcome": "insufficient", "required_bytes": 25769803776, "measured_bytes": 9663676416}
// or "not_applicable" / outcome "not_reached" when the order never reached the gate or mode is off
```
`mode off` renders `{"mode": "off", "kind": "not_checked"}`. Dry-run reports use `not_reached` for every row. Validate every scalar with `evidence._require_closed` / `_require_count`, as the rest of the report does.

### Pattern 5: Provision unit and main unit
```nix
# Source: pattern verified with transient user units on systemd 260.5; NixOS wiring is a proposal
systemd.services.vicmap-database-provision = lib.mkIf (cfg.enable && cfg.provision.enable) {
  description = "vicmap-database database provisioning (idempotent)";
  wantedBy = [ ];                      # never wanted by anything, never by the timer
  restartIfChanged = false;
  after = [ "postgresql.target" ];     # NixOS docs: order after postgresql.target, not postgresql.service
  requires = [ "postgresql.target" ];
  serviceConfig = {
    Type = "oneshot";                  # RemainAfterExit stays unset (no): re-runs on every start
    User = config.services.postgresql.superUser;   # "postgres" by default
    UnsetEnvironment = [ "O365_AUTH_ID" "O365_AUTH_SECRET" "TENANT_ID" ];   # environmentFile path
    # opnix path: LoadCredential of only the two DB credentials
    ExecStart = "${cfg.provision.package}/bin/vicmap-provision-db";
  };
};
systemd.services.vicmap-database = lib.mkIf cfg.provision.enable {
  requires = [ "vicmap-database-provision.service" ];
  after = [ "vicmap-database-provision.service" ];
};
```

### Anti-Patterns to Avoid
- **`os.stat` on the versioned data directory.** `/var/lib/postgresql/18` sits under a 0750 `postgres:postgres` parent (NixOS `StateDirectoryMode` is `"0750"` for default `dataDir`); the service user gets EACCES. Measure the parent `/var/lib/postgresql`, and assert that no configured path equals or lies inside `services.postgresql.dataDir`.
- **Checking `is_dir()` at config load.** `_free_space_check_paths` does `path.is_dir()`; copying it makes the offline `toml-loaders` check fail (the sandbox has no `/var/lib/postgresql`) and turns D-260 per-order skips into a whole-run `config_invalid`. Validate shape only (absolute, no `.`/`..`/empty part, no trailing slash, distinct).
- **A new psycopg-importing module** for the probes: breaks `DriverImportPolicyTest`.
- **Bumping `REPORT_SCHEMA_VERSION`**: it is also the inventory report's version.
- **Two `mkDefault`s on one TOML leaf.** `repositoryDefaults` already supplies `database_disk.mode` as `lib.mkDefault`; a second `mkDefault` with another value is a merge conflict. Render the derived section at normal priority and add an equality assertion, exactly as the `notify` block does (13-RESEARCH Pitfall 7).
- **Putting psql meta-commands or `UPDATE`/`ALTER`/`REVOKE` words in `provision_vicmap_audit_v2.sql`**: its tests forbid them and its live tests execute the file through psycopg, which cannot run `\if`.
- **Adding a post-audit privilege guard inside audit_v2.** Put it in a separate read-only file.

## Don't Hand-Roll

| Problem | Don't build | Use instead | Why |
|---------|-------------|-------------|-----|
| Free space of the remote server | `pg_ls_dir`, `COPY FROM PROGRAM`, plpython helper | `system_stats` `pg_sys_disk_info()` or the budget | Locked out of scope; `pg_ls_*` cannot give free space |
| Branching on role/database existence with password interpolation | A shell wrapper that builds SQL strings | psql `\gset` + `\if` + `:'var'` | psql quotes the literal; a shell would put the secret in argv or a file |
| `CREATE DATABASE` idempotence | `DO` block, function, `--single-transaction` | `SELECT format('CREATE DATABASE %I', :'dbname') WHERE NOT EXISTS (...) \gexec` | `CREATE DATABASE` cannot run in a transaction block |
| Same-filesystem de-duplication | Path-prefix logic | `os.stat(path).st_dev` | The kernel's own answer |
| Free bytes | Parsing `df` | `shutil.disk_usage(path).free` (f_bavail based) | Existing seam; `system_stats` also reports `f_bavail * f_bsize` |
| Password hashing | Client-side SCRAM | Server-side hashing (`password_encryption` default) with statement logging switched off for the session | Never hand-roll crypto |
| Dropping Graph secrets from the provision unit | A custom env filter | `UnsetEnvironment=` | Verified to remove names loaded by `EnvironmentFile=` |

**Key insight:** every piece of this phase already has a seam or a platform feature; the work is wiring, closed vocabulary, and deliberate pin edits, not new mechanisms.

## Runtime State Inventory

Not a rename or migration phase; omitted. One adjacent runtime-state fact: provisioning re-sets `vicmap_loader` and `vicmap_reader` passwords on every run (D-265), so a re-run on a server whose credential files differ from the live password changes the live password. That is the intended rotation behaviour, not drift.

## Common Pitfalls

### Pitfall 1: Peak is two copies, and WAL is a constant
**What goes wrong:** sizing K as 1× or as K-includes-WAL. **Why:** `publish.py` drops the prior live table only inside the promotion transaction, after every layer is staged, so live and staged copies coexist (measured 2.0×: live 2.82 GB + staged 2.82 GB = 5.65 GB database). WAL generation was 5.66 GB but `pg_wal` never exceeded 1.17 GB at default `max_wal_size`. **How to avoid:** K covers 2 × (table ratio); the floor covers `max_wal_size` plus headroom. **Warning signs:** a replication slot or failing `archive_command` makes `pg_wal` unbounded; the gate cannot see that.

### Pitfall 2: Unpacked bytes on a skip stay on disk
**What goes wrong:** the gate runs after unpack (D-256), so a skipped order leaves a full unpacked run folder, and the next night's run re-unpacks the same zip into a new folder. With RET-04 keeping run folders 14 days, repeated skips can hold up to 14 unpacked copies on the same filesystem the gate protects (a 4 GB delivery would hold 56 GB). **How to avoid:** D-256 locks "the run folder stays in place"; plan an explicit UAT or open question on whether a gate skip should clean the unpacked delivery (the existing `clean_run_directory` keeps the proof files). At minimum the leftover report (D-168) already lists it. See Open Question 1.

### Pitfall 3: `\quit 3` does not set an exit status
**What goes wrong:** a precondition script prints a message and `\quit 3`, and psql exits 0 with the warning `\quit: extra argument "3" ignored` (verified, psql 18.6). **How to avoid:** raise from a `DO` block under `ON_ERROR_STOP` (exit 3, verified).

### Pitfall 4: Empty or unset password variables
**What goes wrong:** an empty environment variable makes `ALTER ROLE ... PASSWORD ''`, which clears the password to NULL with only a NOTICE (verified: exit 0, `rolpassword is null` true). `\getenv` leaves the psql variable unchanged when the env var is unset, so `:{?var}` is the existence test. **How to avoid:** both guards in Pattern 3, before any change.

### Pitfall 5: The server logs the literal password
**What goes wrong:** with `log_statement = 'all'` (or `ddl`) and `log_min_duration_statement = 0`, the server log held `ALTER ROLE ... PASSWORD 'LOGPROBE-456'` four times (verified). Docs: the password "might also be logged in the client's command history or the server log" (CREATE ROLE notes). **How to avoid:** the three session `SET`s at the top (superuser-only settings, which the provisioning role is); verified result: zero mentions, even when a later statement errored. Also `pg_stat_statements` is not loaded by default; the VM test should set `log_statement = "all"` on the server to make the proof meaningful. **Residual:** `pg_stat_activity.query` shows the text transiently to other superusers.

### Pitfall 6: psql does not interpolate inside `DO $$ ... $$`
**What goes wrong:** `:'var'` inside a dollar-quoted block is sent literally. **How to avoid:** do password statements at top level behind `\if`; keep `DO` blocks for guards that contain no psql variables. (`\gexec` output also "cannot contain psql variable references": the docs say so.)

### Pitfall 7: `ON_ERROR_STOP` and `--single-transaction` do not combine with `CREATE DATABASE`
Run bootstrap without `--single-transaction`; loader and audit_v2 may use it (audit_v2's own header already says so).

### Pitfall 8: statvfs needs search permission on the path prefix only
Verified: `os.statvfs` on a mode-0000 directory succeeds, `os.statvfs` of its child raises `PermissionError`. So `/var/lib/postgresql` (0750) is measurable, `/var/lib/postgresql/18` is not. A mount point path measures the mounted filesystem; a bind mount or subvolume can have its own `st_dev`.

### Pitfall 9: `pg_sys_disk_info()` hides many mounts and silently returns zero rows
Upstream Linux source (`system_stats.h`): it reads `/etc/mtab`, skips filesystem types matching `^(autofs|binfmt_misc|bpf|cgroup2?|configfs|debugfs|devpts|devtmpfs|fusectl|hugetlbfs|iso9660|mqueue|nsfs|overlay|proc|procfs|pstore|rpc_pipefs|securityfs|selinuxfs|squashfs|sysfs|tracefs)$` and mount points matching `^/(dev|proc|sys|run|snap|var/lib/docker/.+)($|/)`, omits any mount with zero total space, and returns no rows (DEBUG1 only) if `/etc/mtab` cannot be opened. A containerised remote server on an overlay root therefore shows no usable row. **How to avoid:** missing row, zero rows, or `total_space = 0` all map to `unmeasurable`; match `mount_point` by exact string; take the minimum `free_space` if a mount appears twice.

### Pitfall 10: `Requires=` failure and notification
Verified locally (systemd 260.5): when the provision unit fails, `systemctl start` of the main unit fails with "A dependency job failed", the main unit's own state ends `inactive`/`Result=success`, and `OnFailure=` still fires ("Job ... failed with result 'dependency'" then "Triggering OnFailure= dependencies"). The notifier then sees a stale `last-run.json` (the run never started) and a `MONITOR_SERVICE_RESULT` of `success`; check the email wording in the VM test.

### Pitfall 11: The count assertion is pinned in ten places
`tests/test_evidence.py` holds `assertEqual(95, len(list(evidence.ReasonCode)))` at lines 1862, 1950, 2112, 2600, 2881, 3341, 3747; `tests/test_notify.py:549`; `tests/test_run_scheduled.py:890` is `(95, 24)`. Phase 11-03 changed exactly these when it went 93 to 95 (commit 686a36e).

## Pin Inventory (what the two new reasons touch)

| # | File | Edit |
|---|------|------|
| 1 | `vicmap_acquire/evidence.py` (after line 215 area) | Two `ReasonCode` members, proposed `DATABASE_INSUFFICIENT_SPACE = "database_insufficient_space"` and `DATABASE_FREE_SPACE_UNMEASURABLE = "database_free_space_unmeasurable"` |
| 2 | `evidence.py` `_FAILURE_POLICY` | Two rows with `Stage.BATCH`, hints matching `^[a-z0-9_]+$`, e.g. `free_disk_space_on_the_database_server_then_rerun` and `check_the_database_disk_check_settings_then_rerun` |
| 3 | `tests/test_evidence.py` ~line 334-340 | Add both to the expected stage vocabulary dict (`"batch"`) |
| 4 | `tests/test_evidence.py` | New `Phase14VocabularyTest.NEW_REASONS` literal pin (stage + hint), copying `Phase11VocabularyTest` |
| 5 | `tests/test_evidence.py` x7, `tests/test_notify.py:549`, `tests/test_run_scheduled.py:890` | 95 becomes 97 (stages stay 24) |
| 6 | `vicmap_acquire/notify.py` `HINTS` + `tests/test_notify.py` `_FROZEN_HINT_KEYS` | Optional per-code lines. A hint containing `rerun` or `vicmap` falls back to `GENERIC_HINT`, and table hints must match `[A-Za-z0-9 ,.;'()-]+`, be at most 120 characters, and avoid `/ @ :// -- http`. Proposed: "The database disk check could not measure free space; the check is broken, not full. Review its settings." (105 characters) and "The database disk does not have enough free space for an order; free space on the database server." (98) |
| 7 | `tests/test_scheduled_classify_differential.py:~101` | Add `skipped_disk_space:database_insufficient_space` and `skipped_disk_space:database_free_space_unmeasurable` to `BATCH_STATES` and make the oracle agree |
| 8 | `tests/test_batch_report.py` (lines 67-81, 217, 440), `tests/test_batch_inputs.py:1236` | `database_free_space` is now an object; `schema_version` for the batch report is 2 |
| 9 | `tests/test_batch_faults.py:1156-1184`, `tests/test_batch.py` ~2290-2400 | Models for the new skip tests (patched `disk_usage`) |

## Code Examples

### Hook in `process_order` (anchor lines verified)
```python
# batch.py ~552-559 today:
#   runtime.preflight_ownership(order_id, discovered)
#   runtime.check_alive()
#   runtime.stage(discovered)
# Proposed insertion between them (new defaulted BatchRuntime field):
if runtime.ensure_database_space is not None:
    progress.database_space = runtime.ensure_database_space(discovered)   # raises StepFailure on skip
```
On the failure path the result must reach the report row. `StepFailure` has fixed scalar fields; either add an optional `database_space` attribute to it (validated like the others) or have the gate record into the `_Progress` before raising. `_failed_outcome` builds the `OrderOutcome`.

### Production wiring (new method on `ProductionDatabase`)
```python
# Source: shape of audit.read_staging_tables (cursor-only, schema-free)
def read_database_size(cursor) -> int:
    cursor.execute("SELECT pg_database_size(current_database())")
    return int(cursor.fetchone()[0])

def read_disk_info(cursor, *, mount_point: str) -> tuple[int, ...]:
    cursor.execute(
        "SELECT free_space FROM pg_sys_disk_info() WHERE mount_point = %s AND total_space > 0",
        (mount_point,),
    )
    return tuple(int(row[0]) for row in cursor.fetchall())
```
Any `audit.ReadFailed` (undefined function, permission denied, connection error) maps to `unmeasurable`, never to `db_audit_read_failed`.

### Bootstrap (verified twice-run on PG 18.6)
```sql
\set ON_ERROR_STOP on
\if :{?dbname}
\else
\set dbname vicmap
\endif
SELECT (rolsuper OR rolcreatedb) AS can_create FROM pg_roles WHERE rolname = current_user \gset
\if :can_create
\else
DO $$ BEGIN RAISE EXCEPTION 'precondition failed: role % needs SUPERUSER or CREATEDB to create the database', current_user; END $$;
\endif
SELECT format('CREATE DATABASE %I', :'dbname')
WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname = :'dbname') \gexec
```
Run 1 prints `CREATE DATABASE`; run 2 prints nothing, exit 0. `dbname` is non-secret and may be passed with `-v` (argv is fine for it).

### PostGIS precondition (recommended, not yet run against a PostGIS-less server)
```sql
SELECT EXISTS (SELECT FROM pg_available_extensions WHERE name = 'postgis') AS has_postgis \gset
\if :has_postgis
\else
DO $$ BEGIN RAISE EXCEPTION 'precondition failed: the postgis extension is not installed on this server (NixOS: add it to services.postgresql.extensions)'; END $$;
\endif
```

### Measurement SQL for the operator (read-only; loader privileges suffice)
```sql
-- vicmap_audit.artifacts and order_layers are SELECT-granted to the loader; pg_class sizes are public
SELECT o.order_id, max(a.byte_count) AS zip_bytes, count(*) AS tables,
       sum(pg_total_relation_size(c.oid)) AS live_bytes
FROM vicmap_audit.order_layers o
JOIN vicmap_audit.artifacts a ON a.order_id = o.order_id
JOIN pg_class c ON c.relname = o.target_table AND c.relnamespace = 'vicmap'::regnamespace
GROUP BY o.order_id ORDER BY live_bytes DESC;
```
(Run on the dev database by the researcher as a read-only superuser session; the same query on the work server is Plan Task 0.)

## Spike Results (D-257)

### Spike 1: K from measured ratios (dev database, PG 17.5, read-only queries)
Unpacked bytes come from the Phase 9 run-1 report (`09-11-SUMMARY.md`, "the five failed orders' run folders" plus OK0VUZ in `09-CONTEXT.md` D-165); live bytes are `pg_total_relation_size` summed over the order's tables today.

| Order | Zip bytes | Unpacked bytes | Live bytes | Unpacked/zip | Live/unpacked |
|-------|-----------|----------------|------------|--------------|---------------|
| OK0VUZ | 234,108,269 | 977,084,105 | 1,562,869,760 | 4.17 | 1.60 |
| 29HCC2 | 64,415,367 | 251,963,185 | 553,517,056 | 3.91 | 2.20 |
| AB34GQ | 148,393,255 | 542,402,809 | 935,919,616 | 3.66 | 1.73 |
| C7K9XG | 223,679,070 | 1,154,605,615 | 2,560,860,160 | 5.16 | 2.22 |
| FGR5VO | 225,185,205 | 1,161,160,891 | 2,579,693,568 | 5.16 | 2.22 |
| PFYVKJ | 78,117,463 | 269,656,058 | 624,959,488 | 3.45 | 2.32 |

Worst live/unpacked is 2.32; live plus staged is 4.64 × unpacked; `K = 5` leaves 7.9% headroom, `K = 6` leaves 29.4%. The largest order on record, A90ZDU (zip 1,012,086,685; live 5,291,581,440), has no recorded unpacked size; at the OK0VUZ ratio of 4.18 it would be about 4.23 GB (ratio about 1.25). All 31 orders: live/zip ranges 2.90 to 11.46. Hard ceilings: `[extraction] max_total_bytes = 10737418240` bounds unpacked at 10 GiB, so the largest possible requirement is 6 × 10 GiB = 60 GiB.
Caveats: the unpacked sizes date from 2026-11-23 and the live sizes from 2026-12-23, so a later republish of an order could differ; the dev server is PG 17.5 (Debian image), the work server PG 18.6; ratios should hold for the same row format but this is a recommendation to re-run the measurement SQL on the work server (A1).

### Spike 2: swap peak and WAL (throwaway PG 18.6 cluster, default settings, wal_level replica)
| Measure | Result |
|---------|--------|
| Table of 18,000,000 rows, 3 md5 strings per row | heap 2,417,491,968; index 404,332,544; total 2,821,832,704 |
| WAL generated while creating it | 5,659,780,112 bytes (2.0 × the final size) |
| Database size with live and staged copies both present | 5,651,535,551 (2.00 × one copy) |
| Peak `pg_wal` directory over 151 samples (0.5 s) | 1,174,405,120 (default `max_wal_size` is 1 GB) |
| Peak data directory | 7,015,941,594 (two copies + WAL + base) |
The throwaway cluster, its log and the sampling files were deleted afterwards (the scratch cluster never touched the user's database). Dev server settings read earlier: `max_wal_size 1GB`, `wal_level replica`, `archive_mode off`, no replication slots, `pg_wal` 63 files (1.06 GB).
Conclusion: add the WAL ceiling to the floor, not to K. A floor of 20 GiB covers a 1 GB `max_wal_size` with an order of magnitude to spare; document that an operator who raises `max_wal_size` or runs archiving or slots must raise the floor.

### Spike 3: statvfs and the hardening
`ProtectSystem=strict` leaves `/var/lib` readable; the existing unit has no `InaccessiblePaths`. Local proof that path-prefix search permission is all `statvfs` needs: `os.statvfs` on a mode-0000 directory returned normally; on its child it raised `PermissionError`. The VM test must repeat this inside the real sandbox via the wrapper and add the negative control on the versioned directory (D-271).

### Spike 4: `system_stats`
- Role and grant: the extension script creates `monitor_system_stats` (NOLOGIN, NOSUPERUSER, NOCREATEDB, NOCREATEROLE, NOREPLICATION), then `REVOKE ALL ON FUNCTION pg_sys_disk_info() FROM PUBLIC; GRANT EXECUTE ON FUNCTION pg_sys_disk_info() TO monitor_system_stats;` [VERIFIED: `system_stats--4.0.sql`, EnterpriseDB/system_stats].
- Columns: `mount_point text, file_system text, drive_letter text, drive_type int, file_system_type text, total_space int8, used_space int8, free_space int8, total_inodes int8, used_inodes int8, free_inodes int8` [VERIFIED: same file]. `free_space` is `buf.f_bavail * buf.f_bsize` [VERIFIED: `linux/disk_info.c`].
- No `shared_preload_libraries` requirement appears in the upstream README or control file (`default_version = '4.0'`, relocatable) [CITED: github.com/EnterpriseDB/system_stats]; superuser is required to `CREATE EXTENSION` (not marked trusted), which provisioning is.
- The extension role persists after `DROP EXTENSION`, and it is cluster-global, so `GRANT monitor_system_stats TO vicmap_loader` must run after the extension exists (D-267 order).
- The dev database has no `system_stats` (`pg_available_extensions` returned no row), so the live system_stats path can only be proven in the VM test, where `ps.system_stats` can be added to `services.postgresql.extensions`.

### Spike 5: psql provisioning idioms (all run on the throwaway cluster)
See Pattern 3, Pitfalls 3-7 and the bootstrap example. Additional verified fact: `ALTER ROLE ... PASSWORD :'loader_pw'` with a value containing quotes is escaped by psql's `:'var'` (not exercised with hostile content; the VM fixture should include `$`, `#`, `\` and `'`, per Pitfall 19 of the milestone research).

### Spike 6: systemd mechanics (transient user units, systemd 260.5; nothing left behind)
| Check | Result |
|-------|--------|
| Oneshot dependency without `RemainAfterExit`, main started twice | dependency ran twice |
| Dependency fails | main start fails ("A dependency job ... failed"), `OnFailure=` unit ran once |
| Main fails with `Restart=on-failure`, `RestartMode=direct`, `StartLimitBurst=3` | dependency re-ran on each attempt (4 runs recorded across the start and its restarts); one `OnFailure=` after the limit |
| `EnvironmentFile=` with two names plus `UnsetEnvironment=` of one | the process saw only the kept name |
The VM runs systemd 261.1; the VM test (Pitfall 10) reconfirms the first three on it.

## State of the Art

| Old approach | Current approach | When changed | Impact |
|--------------|------------------|--------------|--------|
| `ensureDatabases`/`ensureUsers` for local NixOS PG | Repo SQL run by one command for both server and hand paths | D-270 | One tested code path; `ensureUsers` cannot set passwords anyway |
| `database_free_space: "not_checked"` scalar | Object with `mode` and `kind` | This phase | Operators can tell "off" from "checked" |
| Reasoning from `df` on the client | statvfs only when the module decided the DB is local; otherwise `system_stats` or budget | PITFALLS Pitfall 10 | No false assurance |

**Deprecated/outdated:** D-169 ("never check the database's disk") is superseded whenever the mode is not `off`. The old placeholder-password `CREATE ROLE ... 'REPLACE_WITH_1PASSWORD_VALUE'` lines disappear.

## Assumptions Log

| # | Claim | Section | Risk if Wrong |
|---|-------|---------|---------------|
| A1 | `K = 6` and a 20 GiB floor are adequate on the work server (PG 18.6), extrapolated from six dev-database orders | Summary, Spike 1 | Too low: a disk fills; too high: needless skips. Re-run the measurement SQL on the work server before fixing defaults |
| A2 | The work server's PostgreSQL is on the same host with the NixOS default layout (`/var/lib/postgresql/18`, `pg_wal` inside it, no tablespaces) and may share a filesystem with `/var/lib/vicmap-database` | Summary, Pitfall 8 | `/var/lib/postgresql` would not measure the right disk; operator must confirm with `df`, `SHOW data_directory`, `pg_tablespace_location`, and whether `pg_wal` is a symlink |
| A3 | `pkgs.postgresql` (18.6) is a sufficient psql for the packaged command (needs 15 or newer for `\getenv`) | Standard Stack | A downgraded psql breaks `\getenv`; the VM and sandbox checks would catch it |
| A4 | `Requires=` re-run and `OnFailure=` on dependency failure also hold on systemd 261.1 (verified on 260.5) | Spike 6, Pitfall 10 | The failure email would not fire on a provisioning failure; VM test must assert it |
| A5 | The SQL keeps the fixed names `vicmap_loader`, `vicmap_reader`, `vicmap`, `vicmap_staging`, `vicmap_audit`; the module asserts the configured `[database]` names equal them when `provision.enable` is set (only `dbname` and port vary) | Pattern 5 | Operators renaming roles would get a failed assertion rather than silent mismatch; templating the SQL is the alternative |
| A6 | `vicmap_audit` ownership is judged as "owned by a superuser role that is neither the loader nor the reader", not "owned by `CURRENT_USER`", because the unit runs as `postgres` and an operator may later run as another superuser | Drift guard | Pinning to `CURRENT_USER` would report false drift when a different superuser re-runs |
| A7 | Using `UnsetEnvironment=` (environmentFile path) and a two-credential `LoadCredential=` (opnix path) satisfies "never the Graph secrets"; the Graph secrets still sit in the root-owned env file and are read by PID 1 | Pattern 5 | If the intent is that no `postgres`-unit process may even have the file read by PID 1, a dedicated `provision.environmentFile` option is needed |
| A8 | PG 15+ default (no CREATE on `public` for PUBLIC) holds on the NixOS server so the loader's `preflight_staging_privileges` passes after PostGIS installs into `public` | VM test | Preflight would raise `PrivilegeDenied`; the VM test asserts it explicitly |
| A9 | `vicmap-provision-db` is delivered as a separate flake output (`packages.provision-db`) with a SQL-only fileset (`db/`), not in `packages.default` | Alternatives | If `default` is preferred, `EXPECTED_BINARIES`, the "13 packaged CLIs" check (`nix/checks.nix:624`), `FORBIDDEN_IN_WRAPPERS` and the T-11-24 comment must be edited deliberately |
| A10 | The email for a provisioning failure reads acceptably (stale record, `systemd_result` success) | Pitfall 10 | The operator might see "did not finish" with a generic hint; adjust notify wording if the VM run shows it is misleading |

## Open Questions

1. **Should a gate skip clean the unpacked delivery?**
   - What we know: D-256 locks "the zip and run folder stay in place"; each night's repeat re-unpacks into a new folder; RET-04 prunes run folders only after 14 days; the skip fires because the disk is already short.
   - What's unclear: whether the operator accepts up to 14 leftover copies or wants the delivery removed on skip (keeping the proof files, using the existing `clean_run_directory`).
   - Recommendation: keep D-256 as written for the plan, add a Wave-end checkpoint asking the operator, and make the leftover size visible in the report (already listed by D-168).
2. **Real work-server layout and co-location (A2).** Operator runs: `df /var/lib/postgresql /var/lib/vicmap-database`, `psql -c 'SHOW data_directory'`, `ls -l <data_directory>/pg_wal`, `SELECT spcname, pg_tablespace_location(oid) FROM pg_tablespace`. Plan this as a blocking human-verify task before the module default is trusted.
3. **Re-measure K on the work server** with the Spike 1 SQL (read-only, loader privileges) before fixing `multiple` and the floor in the module.
4. **Audit schema owner rule (A6).** Confirm the "superuser, not loader/reader" rule or specify an expected owner.
5. **Graph-secret exposure to the provision unit (A7).** Confirm `UnsetEnvironment=` is acceptable or ask for a dedicated two-password env file option.
6. **Optional `db/verify_vicmap_provisioning.sql`.** A read-only last step that asserts the verification-block expectations (loader can INSERT/SELECT but not UPDATE/DELETE/TRUNCATE on every audit table, reader has no CREATE on `vicmap`, loader has no CREATE on `public`). It cannot live in audit_v2 because that file's text test forbids the words. Recommend adding it.

## Environment Availability

| Dependency | Required By | Available | Version | Fallback |
|------------|------------|-----------|---------|----------|
| psql / initdb / pg_ctl | SQL spikes, sandbox check, text and live tests | yes | 18.6 | none needed |
| nix | flake checks, package build | yes | 2.35.6 | none |
| `/dev/kvm` | NixOS VM tests | yes (crw-rw-rw-) | n/a | skip VM checks (CI-less) |
| Dev PostgreSQL 127.0.0.1:5432 | read-only measurement; live tests (`VICMAP_TEST_POSTGRES_*` env set) | yes (accepting connections) | PG 17.5 Debian, PostGIS 3.5.2, no `system_stats` | none; do not run provisioning SQL against it (cluster-global roles) |
| systemd user manager | local mechanics spike | yes | 260.5 | VM test (261.1) |
| Python 3.14.7, psycopg 3.3.4 | tests | yes | locked | none |
| docker | n/a | yes | n/a | not needed |
| Work server | layout confirmation, K re-measure | no (operator only) | n/a | operator-run steps (Open Questions 2, 3) |

**Missing dependencies with no fallback:** none for planning. The live `system_stats` path can only be exercised in the VM test.

## Validation Architecture

### Test Framework
| Property | Value |
|----------|-------|
| Framework | Python stdlib `unittest` (no pytest) plus Nix flake checks (Python 3.14.7, psycopg 3.3.4) |
| Config file | none; tests live in `tests/`, Nix checks in `nix/checks.nix`, VM in `nix/vm-test.nix` |
| Quick run command | `python -m unittest tests.test_database_disk tests.test_batch_local tests.test_batch_report tests.test_evidence tests.test_notify -q` |
| Full suite command | `python -m unittest discover -s tests -q`, then `nix build .#checks.x86_64-linux.{module-eval,module-assertions,toml-loaders,settings-merge,unit-verify,provision-sql,vm,vm-provision} --no-link -L` (git flake, never `path:.`) |
Baseline measured: `python -m unittest tests.test_batch_local tests.test_batch_report tests.test_notify` ran 198 tests in 1.97 s, OK. The environment exports live test DSNs; offline tests are safe, but run the whole suite deliberately (live tests execute rolled-back transactions against the dev database).

### Phase Requirements to Test Map
| Req ID | Behavior | Test Type | Automated Command | File Exists? |
|--------|----------|-----------|-------------------|-------------|
| DISK-01 | Local gate: required = max(K×unpacked, floor); every distinct `st_dev` checked once; equal passes; missing path unmeasurable | unit (injected `disk_usage`, `device_of`) | `python -m unittest tests.test_database_disk -q` | Wave 0 |
| DISK-01 | Order skipped as `skipped_disk_space` with `database_insufficient_space`; zip and run folder kept; report row and top-level object | integration (fake runtime) | `python -m unittest tests.test_batch tests.test_batch_report tests.test_batch_inputs -q` | edits to existing |
| DISK-01 | Unit-sandbox traversability: `statvfs("/var/lib/postgresql")` ok, versioned dir denied | VM | `nix build .#checks.x86_64-linux.vm-provision --no-link -L` | Wave 0 |
| DISK-02 | system_stats row selection (exact mount, zero total, no rows, duplicates); budget arithmetic incl. clamp to 0 and kind `budget` | unit | `python -m unittest tests.test_database_disk -q` | Wave 0 |
| DISK-02 | Probe functions read `pg_database_size` / `pg_sys_disk_info` and map errors to unmeasurable | unit with fake cursor; live only where `VICMAP_TEST_POSTGRES_DSN` set | `python -m unittest tests.test_audit -q` | edits |
| DISK-02 | Real `system_stats` + `monitor_system_stats` grant end to end | VM (`ps.system_stats`) | `nix build .#checks.x86_64-linux.vm-provision --no-link -L` | Wave 0 |
| DISK-03 | Unmeasurable never passes; distinct reason; scheduled classifier counts both reasons hard; notify hint | differential + unit | `python -m unittest tests.test_scheduled_classify_differential tests.test_scheduled tests.test_notify -q` | edits |
| DISK-01..03 | New reasons pinned (stage, hint, count 97, stages 24) | pin tests | `python -m unittest tests.test_evidence tests.test_run_scheduled -q` | edits |
| DISK-01..03 | Config section: exact keys per mode, bounds, no `is_dir`, unknown mode/key rejected, tracked toml loads as `off`, preflight loads it | unit | `python -m unittest tests.test_database_disk_config tests.test_scheduled_config tests.test_inventory_config -q` | Wave 0 / edits |
| BOOT-01 | Bootstrap text pins (`\gexec`, no `BEGIN`, precondition `RAISE`), twice-run no-op | text + sandbox check | `python -m unittest tests.test_provision_sql -q`; `nix build .#checks.x86_64-linux.provision-sql --no-link -L` | Wave 0 |
| BOOT-02 | Loader SQL: no `REPLACE_WITH_1PASSWORD_VALUE`, `:'var'` only, no literal secrets, guards precede changes, `SET log_statement`, text pins in `test_staging.ProvisionScriptTest` and `test_publish` regex still hold | text | `python -m unittest tests.test_provision_sql tests.test_staging tests.test_audit_provision -q` | Wave 0 / edits |
| BOOT-02 | Idempotence (catalog snapshot equal after run 2), drift raises before change, empty/unset password refused, password absent from server log with `log_statement=all` | Nix sandbox check on a PostGIS cluster | `nix build .#checks.x86_64-linux.provision-sql --no-link -L` | Wave 0 |
| BOOT-03 | Module: option defaults off, assertions (PostGIS in extensions, names equal, paths not inside `dataDir`), unit shape, `Requires=`/`After=` only when enabled, timer unchanged | nix eval | `nix build .#checks.x86_64-linux.module-assertions .#checks.x86_64-linux.module-eval .#checks.x86_64-linux.unit-verify .#checks.x86_64-linux.toml-loaders --no-link -L` | edits |
| BOOT-03 | Fresh server provisioned, re-run no-op, planted drift fails closed and the failure email path fires, no password in store/`/proc/*/cmdline`/journal, `preflight_staging_privileges` passes as loader | VM | `nix build .#checks.x86_64-linux.vm-provision --no-link -L` | Wave 0 |

### Sampling Rate
- **Per task commit:** the task's own `python -m unittest ...` module list (seconds)
- **Per wave merge:** the full Python suite plus the Nix checks the wave touched
- **Phase gate:** full Python suite green, `provision-sql`, `module-*`, `toml-loaders`, `vm` and `vm-provision` built, then `/gsd-verify-work`

### Wave 0 Gaps
- [ ] `tests/test_database_disk.py` — gate core, probe row selection, budget arithmetic (DISK-01..03)
- [ ] `tests/test_database_disk_config.py` (or a class in `tests/test_inventory_config.py`) — loader shape, bounds, per-mode keys
- [ ] `tests/test_provision_sql.py` — text pins for `db/bootstrap_vicmap_database.sql` and the rewritten loader file
- [ ] `nix/checks.nix` `provision-sql` — runs the three files twice on a throwaway PostGIS cluster, asserts catalog snapshot equality, drift, precondition messages, empty/unset passwords and log cleanliness
- [ ] `nix/vm-test.nix` `vm-provision` — a node with fresh `services.postgresql` (PostGIS, `system_stats`, `log_statement = "all"`), `provision.enable = true`; no `ensureDatabases`
- [ ] Reuse the existing `commonHelpers` planted-secret scan (`/run/planted-values`, `cmdline_hits`, journal grep) for D-271

## Security Domain

### Applicable ASVS Categories
| ASVS Category | Applies | Standard Control |
|---------------|---------|------------------|
| V2 Authentication | yes (service-account passwords) | Server-side SCRAM hashing; passwords re-set from credential files each run; never hand-rolled |
| V3 Session Management | no | n/a |
| V4 Access Control | yes | Least privilege: loader and reader never SUPERUSER/CREATEDB/CREATEROLE/REPLICATION/BYPASSRLS; `monitor_system_stats` only on opt-in; drift guard fails closed; append-only audit grants |
| V5 Input Validation | yes | psql `:'var'` quoting and `format(%I/%L)`; config loaders with exact keys and bounds; closed vocabulary for every report scalar |
| V6 Cryptography | yes | No custom crypto; rely on `password_encryption` |
| V7 Error Handling and Logging | yes | `SET log_statement/log_min_duration_statement/log_min_error_statement` before any password statement; no paths or hosts in reports and email |
| V14 Configuration | yes | No secret in settings or store; `UnsetEnvironment=` for Graph names; hardened provision unit |

### Known Threat Patterns
| Pattern | STRIDE | Standard Mitigation |
|---------|--------|---------------------|
| Password in the server log (`log_statement`) | Information disclosure | Session `SET`s (verified zero mentions); VM test runs the server at `log_statement = "all"` |
| Password in argv or `/proc/*/cmdline` | Information disclosure | `\getenv` from environment, never `-v name=value` for secrets; `/proc` scan in the VM test (verified env is not in cmdline) |
| Graph secrets read by the `postgres`-user unit | Elevation of privilege | `UnsetEnvironment=`; opnix path loads only the two DB credentials |
| Empty or unset password silently clears a role's password | Tampering | Existence and length guards before changes (verified) |
| Loader widened by provisioning (`monitor_system_stats`, CREATE on public) | Elevation of privilege | Opt-in `-v enable_system_stats=1`; drift guard; `preflight_staging_privileges` rejects a superuser or a loader with CREATE on `public` |
| Wrong-disk measurement (client statvfs of a remote server) | Spoofing/repudiation | Mode chosen at module evaluation; remote uses `system_stats` or budget; kind in report |
| Check disabled by a failure (silent pass) | Tampering | Unmeasurable never passes; distinct hard-failure reason |
| Time-of-check/time-of-use on free space | Tampering | Accepted; the K×2 margin and floor absorb concurrent growth; the batch lock serialises the batch itself |
| Path disclosure in report/email | Information disclosure | Byte counts and closed codes only |
| `COPY FROM PROGRAM` or untrusted-language helper | Elevation of privilege | Out of scope by REQUIREMENTS |

## Sources

### Primary (HIGH confidence)
- Codebase files read this session (paths and lines cited inline): `vicmap_acquire/batch.py`, `batch_local.py`, `batch_plan.py`, `config.py`, `report.py`, `evidence.py`, `scheduled.py`, `notify.py`, `audit.py`, `staging.py`, `publish.py`; `nix/module.nix`, `nix/vm-test.nix`, `nix/checks.nix`, `nix/operator-wrapper.nix`, `nix/secrets.nix`; `flake.nix`; `db/*.sql`; `tests/test_audit_provision.py`, `test_staging.py`, `test_evidence.py`, `test_notify.py`, `test_run_scheduled.py`, `test_scheduled_classify_differential.py`, `test_packaged_smoke.py`
- Locked nixpkgs `nixos/modules/services/databases/postgresql.nix` (data directory, `StateDirectoryMode`, `postgresql.target`, `postgresql-setup`) and `postgresql.md` ("run after `postgresql.target`, not `postgresql.service`")
- Local experiments, this session: psql 18.6 on a throwaway cluster (`\gexec`, `\getenv`, `\if`/`\gset`, `\quit`, role idempotence, drift guard, log leak and mitigation, `SET` effects), 18M-row load for WAL and swap peak, systemd 260.5 transient units (`Requires=`, `OnFailure=`, `Restart=`, `UnsetEnvironment=`), `os.statvfs` permission behaviour, read-only dev database queries
- `https://www.postgresql.org/docs/current/app-psql.html` (`\getenv`, `\gexec`, `\gset`, `\if`), `https://www.postgresql.org/docs/current/sql-createrole.html` (password logging, empty string, CREATEDB)
- EnterpriseDB/system_stats: `system_stats--4.0.sql`, `linux/disk_info.c`, `system_stats.h`, `system_stats.control` (via `gh api`), README (WebFetch)

### Secondary (MEDIUM confidence)
- `.planning/research/PITFALLS.md` Pitfalls 10, 17, 18; `SUMMARY.md` items 2 and bootstrap; `09-11-SUMMARY.md` (unpacked sizes); `09-CONTEXT.md` D-165 (4.18 ratio)

### Tertiary (LOW confidence)
- None used for a recommendation. The work server's actual layout and size ratios are unverified (A1, A2).

## Metadata

**Confidence breakdown:**
- Standard stack: HIGH, no new packages; versions read from the locked nixpkgs
- Architecture: HIGH, hook point, report constant sharing, driver-import policy and classifier behaviour read from source
- Pitfalls: HIGH for the psql and systemd items (each reproduced), MEDIUM for K and floor (six-order sample, different server version)

**Research date:** 2026-12-23
**Valid until:** 2027-01-22 (30 days; revisit sooner if the locked nixpkgs or systemd pin moves)
