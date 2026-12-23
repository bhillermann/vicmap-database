# Phase 14: Database Server Readiness - Pattern Map

**Mapped:** 2026-12-23
**Files analyzed:** 19 (new or modified)
**Analogs found:** 18 / 19 (all analog paths verified git-tracked via `git ls-files`)

Line numbers below were read this session. The RESEARCH.md integration map gives further `batch.py` and `evidence.py` anchors. `batch.py`, `evidence.py` and `report.py` were not in the tracked-file grep output above, which was filtered. Confirm those three with `git ls-files vicmap_acquire/batch.py vicmap_acquire/evidence.py` before the plan cites them.

## File Classification

| New/Modified File | Role | Data Flow | Closest Analog | Match |
|---|---|---|---|---|
| `vicmap_acquire/batch_local.py` (add `unpacked_bytes`, gate fn) | utility | request-response (stat) | same file `extra_space_ok` (455-479) and `free_bytes` (424) | exact |
| `vicmap_acquire/audit.py` (add `read_database_size`, `read_disk_info`) | service (DB read) | CRUD read | same file `read_staging_tables` (1099-1105) | exact |
| `vicmap_acquire/config.py` (new `DatabaseDiskConfig` + loader, `_OPTIONAL_SECTIONS`) | config | transform | same file `BatchConfig` / `load_batch_config` (705-790) | exact |
| `vicmap_acquire/evidence.py` (2 `ReasonCode`s, `_FAILURE_POLICY` rows, gate closed sets) | model | transform | Phase 11 additions (commit 686a36e) and `BATCH_INSUFFICIENT_SPACE_FOR_UNPACK` | exact |
| `vicmap_acquire/report.py` (`database_free_space` object, `BATCH_REPORT_SCHEMA_VERSION`, order-row field) | model | transform | same file ~869 and `_batch_order_row` | exact |
| `vicmap_acquire/batch.py` (new `BatchRuntime` field, hook, `OrderOutcome`) | service | request-response | `ensure_unpack_space` (2171-2179) and the hook at ~548-559 | exact |
| `vicmap_acquire/scheduled.py` (preflight loader call; classifier unchanged) | service | request-response | `load_batch_config` call (~1260) and `_batch_findings` (741-745) | exact |
| `vicmap_acquire/notify.py` (2 `HINTS` entries, optional) | utility | transform | existing `HINTS` table (D-238) | role-match |
| `db/bootstrap_vicmap_database.sql` (new) | migration | batch | RESEARCH "Bootstrap" block; `provision_vicmap_audit_v2.sql` guard (27-33) | role-match |
| `db/provision_vicmap_loader.sql` (rewrite idempotent) | migration | batch | itself (lines 1-141) and RESEARCH Pattern 3 | exact |
| `db/provision_vicmap_audit_v2.sql` | migration | batch | unchanged (append-only, D-170) | n/a |
| `nix/provision.nix` or inline: `vicmap-provision-db` | config / script | batch | `withSecrets` `writeShellApplication` (`nix/module.nix:176-188`) and `retryWindowCheck` (764-) | exact |
| `flake.nix` (separate `packages.provision-db` output) | config | build | `packages.default` (160-189) | role-match |
| `nix/module.nix` (`databaseDisk.*`, `provision.*`, unit, assertions) | config | event-driven | the `notify` block and `assertions` (491), `withSecrets` | role-match |
| `nix/checks.nix` (sandbox SQL check, assertions) | test | batch | existing checks (imports `vm-test.nix` at 1503) | role-match |
| `nix/vm-test.nix` (`vm-provision`) | test | event-driven | `vm-notify` (624) and `vm` (111) | role-match |
| `tests/test_database_disk.py` (new) | test | request-response | `tests/test_batch_local.py` (`extra_space_ok` tests), `tests/test_batch_faults.py` rows | role-match |
| `tests/test_provision_sql.py` (new) and edits to `tests/test_audit_provision.py` | test | transform | `tests/test_audit_provision.py` (text pins) | exact |
| Pin edits: `tests/test_evidence.py`, `test_notify.py`, `test_run_scheduled.py`, `test_batch_report.py`, `test_batch_inputs.py`, `test_scheduled_classify_differential.py` | test | transform | the RESEARCH Pin Inventory (rows 3-9) | exact |
| `vicmap.toml` (tracked dev config; ships `mode = "off"`) | config | n/a | existing `[batch]` section | role-match |

## Pattern Assignments

### `vicmap_acquire/batch_local.py` (utility, stat)

**Analog:** same file, `extra_space_ok` (lines 455-479) and `free_bytes` (424-431). `_tree_bytes` is at line 238 (lstat sizes, no symlink follow). Wrap it in a public `unpacked_bytes()`.

**Measure-as-given, OSError fails closed** (lines 470-479):
```python
    paths = tuple(paths)
    if not paths:
        return True
    required = _positive_integer(minimum, "minimum")
    for path in paths:
        try:
            free = disk_usage(Path(path)).free
        except OSError:
            return False
        if free < required:
            return False
    return True
```
The new gate differs in three ways. It returns a frozen `GateResult(outcome, kind, required_bytes, measured_bytes)` and does not return a bool, because unmeasurable and insufficient need distinct reasons (D-260). It de-duplicates by `os.stat(path).st_dev`, injected as `device_of`. Its required value is `max(K * unpacked, floor)`. Follow RESEARCH Pattern 1 for the body. Keep `disk_usage=shutil.disk_usage` as a keyword seam, as in `free_bytes`. Equal passes. In budget mode, clamp `max(0, max_database_bytes - db_size)` before reporting.

---

### `vicmap_acquire/audit.py` (service, DB read)

**Analog:** `read_staging_tables(cursor, *, staging_schema)` (lines 1099-1105). It is cursor-only, read-only, and returns plain tuples.
```python
def read_staging_tables(cursor, *, staging_schema: str) -> tuple[tuple[str, int], ...]:
    schema = staging._identifier(staging_schema)
    cursor.execute(_STAGING_TABLES_SQL, (schema,))
    return tuple(sorted((row[0], int(row[1])) for row in cursor.fetchall()))
```
Add `read_database_size(cursor)` and `read_disk_info(cursor, *, mount_point)` in this style. Use RESEARCH "Production wiring" for the SQL. Do NOT create a new psycopg-importing module: `tests/test_staging.py:724` `_DRIVER_EXEMPT_MODULES` allows only `staging.py`, `publish.py` and `audit.py`. Map any `audit.ReadFailed` to `unmeasurable`, never to `db_audit_read_failed`. Expose through `ProductionDatabase` and reuse `audit.read_transaction`.

---

### `vicmap_acquire/config.py` (config, strict exact-key loader)

**Analog:** `BatchConfig` and `load_batch_config` (705-790), with `_OPTIONAL_SECTIONS` at 57-59.

**Register the section, or `load_config` rejects the TOML in every CLI** (lines 57-59):
```python
_OPTIONAL_SECTIONS = frozenset(
    {"inventory", "operator_zips", "batch", "scheduled", "notify"}
)
```
Add `"database_disk"`, or whatever name planning picks.

**Loader skeleton to copy** (lines 738-790): call `load_config(path)` first, parse with `tomllib`, check `isinstance(section, dict)`, compare the key sets, bound each integer with `_bounded_integer(value, *BOUNDS)`, and fold every shape fault into `AcquisitionFailure("config_invalid")`:
```python
    except AcquisitionFailure:
        raise
    except (OSError, UnicodeError, tomllib.TOMLDecodeError, KeyError, TypeError, ValueError):
        raise AcquisitionFailure("config_invalid") from None
```
Reuse `_FREE_SPACE_MULTIPLE_BOUNDS = (1, 100)` and `_MIN_FREE_BYTES_BOUNDS = (1, 1024**5)` (config.py:67, 85). Only the chosen mode's keys are allowed per mode, so make the per-mode key sets explicit frozensets as `_BATCH_*_KEYS` are.

**Deviation from `_free_space_check_paths` (719-735):** copy the absolute-path and no-`.`/`..`/empty-part checks and the distinctness check. Do NOT copy the `path.is_dir()` check. RESEARCH and D-260 require shape-only validation, because the offline `toml-loaders` sandbox has no `/var/lib/postgresql`, and a missing path must become a per-order skip rather than `config_invalid`.

---

### `vicmap_acquire/evidence.py` and its pin tests (model, closed vocabulary)

**Analog:** the Phase 11 reason additions (commit 686a36e, 93 to 95) and `ReasonCode.BATCH_INSUFFICIENT_SPACE_FOR_UNPACK`. Add `DATABASE_INSUFFICIENT_SPACE` and `DATABASE_FREE_SPACE_UNMEASURABLE` on `Stage.BATCH`, with `_FAILURE_POLICY` rows whose hints match `^[a-z0-9_]+$`. Follow RESEARCH "Pin Inventory" rows 1-9 exactly. The count 95 becomes 97 in `tests/test_evidence.py` (7 places), `tests/test_notify.py:549` and `tests/test_run_scheduled.py:890` (`(95, 24)` becomes `(97, 24)`). Add a `Phase14VocabularyTest.NEW_REASONS` pin copied from `Phase11VocabularyTest`. The stage count stays 24.

---

### `vicmap_acquire/batch.py` (service, per-order skip)

**Analog:** `ensure_unpack_space` (lines 2171-2179):
```python
    def ensure_unpack_space(acquired: AcquiredZip) -> None:
        # D-166 check 2; the zip, sidecar and intake rows stay.
        if not batch_local.unpack_space_ok(
            run_root, acquired.byte_count, batch_config.free_space_multiple
        ) or not extra_space_ok():
            raise StepFailure(
                ReasonCode.BATCH_INSUFFICIENT_SPACE_FOR_UNPACK,
                status=OrderRunStatus.SKIPPED_DISK_SPACE,
            )
```
The new `ensure_database_space(discovered)` closure uses the same `StepFailure(reason, status=OrderRunStatus.SKIPPED_DISK_SPACE)` shape. It returns the recorded `GateResult` on a pass.

**Hook point** (`process_order`, about 548-559): `ensure_unpack_space`, then `discover`, then `preflight_ownership`, then `check_alive`, then `stage`. Insert the gate after `preflight_ownership` and before `check_alive`/`stage`, as a new defaulted `BatchRuntime` field (the class docstring says new fields need defaults). The failure path must carry the result into the report row: either an optional `StepFailure.database_space` attribute or a write into `_Progress` before raising. `_failed_outcome` builds the `OrderOutcome`, so check it.

---

### `vicmap_acquire/report.py` (model, closed-vocabulary report)

Existing code near line 869: `"database_free_space": DATABASE_FREE_SPACE_NOT_CHECKED,`. Replace the scalar with an object `{mode, kind, ...}`, per RESEARCH Pattern 4. Add a defaulted `database_space` field to the frozen `BatchOrderEntry`, built in `batch.py` `_batch_entries`. Add a new `BATCH_REPORT_SCHEMA_VERSION = 2` and use it only at the batch assembly site (~855). Do NOT bump the shared `REPORT_SCHEMA_VERSION` (line 24), because it also versions `inventory.json` (used at ~261). Validate every scalar with `evidence._require_closed` / `_require_count`. Emit byte counts and closed codes only.

---

### `vicmap_acquire/scheduled.py` (classifier and preflight)

**Classifier, no logic change** (lines 741-745). Any `ReasonCode` on a `skipped_disk_space` row already hard-fails:
```python
        else:  # failed, skipped_disk_space
            findings.hard = True
            findings.order_ids.add(order_id)
            if reason in evidence._REASON_CODE_VALUES:
                findings.codes.add(reason)
```
So the work is the oracle test `tests/test_scheduled_classify_differential.py` (~101, `BATCH_STATES`). Add the new loader call next to `load_batch_config(config_path)` (~1260) so a bad section is a preflight `config_invalid`.

---

### `db/bootstrap_vicmap_database.sql` (migration, new, run against `postgres`)

**Analog:** the guard idiom in `db/provision_vicmap_audit_v2.sql` (27-33), plus the verified RESEARCH "Bootstrap" block.
```sql
DO $guard$
BEGIN
    IF to_regclass('vicmap_audit.publication') IS NULL THEN
        RAISE EXCEPTION 'precondition failed: ... database %; run db/provision_vicmap_loader.sql in this database first', current_database();
    END IF;
END
$guard$;
```
Use the same `precondition failed:` message style. The create step is a `SELECT format('CREATE DATABASE %I', :'dbname') WHERE NOT EXISTS (...) \gexec`, run without `--single-transaction`. Raise failures from `DO` under `ON_ERROR_STOP`, never `\quit 3` (exit status stays 0). Passing `-v dbname=...` on argv is fine, because it is not secret.

### `db/provision_vicmap_loader.sql` (migration, rewrite)

**Analog:** the file itself. Current non-idempotent points to change:
- `CREATE ROLE vicmap_loader LOGIN PASSWORD 'REPLACE_WITH_1PASSWORD_VALUE';` (line 17)
- `CREATE ROLE vicmap_reader LOGIN PASSWORD 'REPLACE_WITH_1PASSWORD_VALUE';` (about line 107)

Keep the already-idempotent lines: `CREATE EXTENSION IF NOT EXISTS postgis;`, `CREATE SCHEMA IF NOT EXISTS vicmap_staging AUTHORIZATION vicmap_loader;`, and the same for `vicmap`. Keep the verification comments about `has_schema_privilege('vicmap_reader', 'vicmap', 'CREATE')`. Copy RESEARCH Pattern 3 for the rest:
- the three `SET log_*` lines first, to stop password logging;
- `\getenv` plus `:{?var}` existence and `length() > 0` guards;
- the drift `DO` guard before any change;
- `\gset`/`\if` branching between `CREATE ROLE` and `ALTER ROLE ... PASSWORD :'var'`.

Do not use `:'var'` inside `DO $$` (psql does not interpolate there). Add the `pg_available_extensions` PostGIS precondition. Add the opt-in `enable_system_stats` branch (D-267). Edit the text-pinned tests deliberately.

### `db/provision_vicmap_audit_v2.sql` (unchanged)

`tests/test_audit_provision.py` pins these rules. The file must not name `vicmap_reader` (line 125). It must not contain `REVOKE|ALTER|DROP|TRUNCATE|DELETE|UPDATE` (126-129). No line may start with a psql meta-command (131-134). The first statement must be `DO $guard$` (136-141). Put any extra privilege guard or read-only post-check in a separate file, for example `db/verify_vicmap_provisioning.sql`.

---

### `nix/provision.nix` or inline `vicmap-provision-db` (script)

**Analog:** `withSecrets` in `nix/module.nix:176-188`:
```nix
  withSecrets = pkgs.writeShellApplication {
    name = "vicmap-with-secrets";
    text = ''
      credentials=''${CREDENTIALS_DIRECTORY:-}
      ${lib.concatMapStringsSep "\n" (secret: ''
        if [ -n "$credentials" ] && [ -s "$credentials/${secret.credential}" ]; then
          ${secret.env}=$(< "$credentials/${secret.credential}")
          export ${secret.env}
        fi
      '') secretMap}
      exec "$@"
    '';
  };
```
Also use `retryWindowCheck` (module.nix 764-) for `runtimeInputs = [ pkgs.postgresql ]`. The command reads the two password env names from env or `$CREDENTIALS_DIRECTORY`, exports them without echoing, and runs `psql -v ON_ERROR_STOP=1` over bootstrap (`-d postgres`), then loader, then audit_v2 (`-d vicmap`). It never puts a password in argv.

### `flake.nix` (separate output)

**Analog:** `packages.default` (160-189). Add `packages.provision-db`. Do not edit `packages.default`: it pins the CLI list `clis` and `EXPECTED_BINARIES`, and tests forbid secret env names in its wrappers (`FORBIDDEN_IN_WRAPPERS`). Its source fileset is Python-only, and `db/` must be added to the new output's fileset.

### `nix/module.nix` (config, event-driven)

The unit and option shape follows RESEARCH Pattern 5: `vicmap-database-provision.service`, `Type=oneshot`, no `RemainAfterExit`, `User = config.services.postgresql.superUser`, `UnsetEnvironment` of the three Graph names on the environmentFile path, `LoadCredential` of the two DB credentials only on the opnix path, and `wantedBy = [ ]`. The main service gets `requires`/`after` when `provision.enable` is set. Pitfalls:
- Render the derived `database_disk` TOML at normal priority and add an equality assertion, as the `notify` block does (13-RESEARCH Pitfall 7). A second `mkDefault` on the same leaf is a merge conflict.
- Use the `assertions` list (line 491) for: PostGIS (and `system_stats`) in `services.postgresql.extensions` when `provision.enable` is set, and no `databaseDisk` path equal to or inside `services.postgresql.dataDir`.
- The mode default is `local` only when `services.postgresql.enable` is true and `[database] host` is loopback. Decide this at evaluation time, never at runtime.

### `nix/vm-test.nix` and `nix/checks.nix`

**Analog:** `vm-notify` (`runNixOSTest`, line 624) and `vm` (111). `checks.nix:1503` merges `vm-test.nix`. Add `vm-provision`:
- a fresh `services.postgresql` with PostGIS and `log_statement = "all"`;
- a second run that is a no-op, shown by an identical catalog snapshot;
- a planted `SUPERUSER` drift that fails closed;
- password absence from the store, `/proc/*/cmdline` and the journal;
- `preflight_staging_privileges` passing as `vicmap_loader`;
- traversability of the `/var/lib/postgresql` statvfs path under the unit's hardening.

Add a fast sandbox check using `pkgs.postgresql.withPackages (ps: [ ps.postgis ])` for idempotency, drift and precondition messages.

### Tests

- `tests/test_database_disk.py`: copy the injected-`disk_usage` style from `tests/test_batch_local.py`. For fault rows, copy the `_Row("unpack_space_insufficient", "skipped_disk_space", "batch_insufficient_space_for_unpack", ...)` form in `tests/test_batch_faults.py:1156-1184` (and `test_batch.py` ~2290-2400).
- `tests/test_provision_sql.py`: copy the text-pin style of `tests/test_audit_provision.py` (`self.code` with comments stripped, `re.search(rf"\b{word}\b", ...)`). Assert the loader file has no `REPLACE_WITH_1PASSWORD_VALUE` and no literal password. Assert `ON_ERROR_STOP`, the `\gexec` guard and the three `SET log_*` lines.
- Edit `tests/test_batch_report.py` (67-81, 217, 440) and `tests/test_batch_inputs.py:1236`: `database_free_space` is now an object, and the batch `schema_version` is 2.

## Shared Patterns

### Fail closed with a distinct, closed reason
**Source:** `batch_local.extra_space_ok` (470-479) and the `StepFailure(..., status=SKIPPED_DISK_SPACE)` construction in `batch.py:2176-2179`. **Apply to:** all gate modes. An `OSError`, `audit.ReadFailed` or missing disk row maps to `DATABASE_FREE_SPACE_UNMEASURABLE`. A measured shortfall maps to `DATABASE_INSUFFICIENT_SPACE`. There is no up-front batch abort.

### Injectable seams for offline tests
**Source:** `disk_usage=shutil.disk_usage` keyword in `batch_local.py` (424, 442, 455). **Apply to:** `device_of`, the DB probes, and the unpacked-size function. Live tests skip when their env is unset.

### Strict exact-key config loader
**Source:** `config.py` `load_batch_config` (738-790). **Apply to:** the new section loader and its `scheduled.py` preflight call.

### No secrets in argv, store, rendered SQL or journal
**Source:** `withSecrets` (module.nix:176-188) plus RESEARCH Pattern 3. **Apply to:** the provision command, the unit and the SQL.

### Closed vocabulary only in reports and email
**Source:** `evidence._require_closed` / `_require_count`. **Apply to:** the report object, order rows and the notify hints (<=120 chars, matching `[A-Za-z0-9 ,.;'()-]+`, none of `/ @ :// -- http`, and no `rerun` or `vicmap`, which fall back to `GENERIC_HINT`).

## No Analog Found

| File | Role | Data Flow | Reason |
|---|---|---|---|
| `nix/` provision `oneshot` unit with `Requires=`/`After=` on the main service | config | event-driven | No existing systemd unit in the module pulls in another service as a hard dependency. Use RESEARCH Pattern 5 and verify on the pinned systemd 261.1 in the VM test. |
| psql `\getenv` / `\gset` / `\if` password provisioning | migration | batch | Existing SQL is plain DDL with no psql meta-commands (`audit_v2` forbids them). Use the RESEARCH Pattern 3 and Bootstrap blocks, verified on psql 18.6. |
| `pg_sys_disk_info()` probing | service | CRUD read | There is no existing remote-disk probe. Use RESEARCH Pitfall 9: zero rows, or `total_space = 0`, means unmeasurable. |

## Metadata

**Analog search scope:** `vicmap_acquire/`, `db/`, `nix/`, `flake.nix`, `tests/` (a tracked-file listing was grepped, then targeted reads).
**Files read directly:** `batch_local.py`, `config.py`, `audit.py`, `report.py`, `scheduled.py`, `batch.py` (excerpts), both `db/` provisioning files, `flake.nix`, `nix/module.nix` (excerpts), `tests/test_audit_provision.py`, `tests/test_batch_faults.py`.
**Pattern extraction date:** 2026-12-23
**Gaps:** RESEARCH.md lines 469-669 (Validation Architecture, Open Questions, Assumptions) were not read. The planner should read them, especially Open Question 1 (unpacked folders left on disk after a gate skip) and the K and floor values (`multiple = 6`, 20 GiB).
