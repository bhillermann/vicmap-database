# Phase 10: Baseline Completion Report - Research

**Researched:** 2026-11-27
**Domain:** Read-only completion check over an existing Python 3.14 / psycopg 3 / PostgreSQL 17 + PostGIS pipeline (no new packages)
**Confidence:** HIGH for the code seams and the measured numbers (read this session); MEDIUM for the row-estimate tolerance (measured on the local dev copy only, never on the work server)

<user_constraints>
## User Constraints (from CONTEXT.md)

### Locked Decisions

The operator accepted every proposal ("go with your proposals"). Decisions continue from Phase 9's D-180.

**How the check is run**
- **D-181 — A new, separate read-only command:** `check_baseline.py --config <toml>`, a thin CLI over a library module. It is not a flag on `run_baseline.py` and not part of `show_audit.py`.
  - The check never downloads, stages, publishes, or writes audit rows.
  - Database access goes through read-only transactions: `audit.read_transaction` for the loader-side audit reads, and a separate reader-role login for the readability proof.
  - It works against any config. The operator runs it against `vicmap.dev.toml` (local dev copy) and `vicmap.local.toml` (work server over Tailscale).

**Which orders are checked**
- **D-182 — Order set from a fresh read-only inbox scan:** use the same scan and classification the batch uses (`run_baseline.scan_inventory`, D-101/D-139). That way an order that arrived after the last batch run shows as "not yet loaded" instead of being invisible.
  - **In scope for completion:** every order the scan classifies as `downloadable` or `expired`.
  - **Listed for information only, never counted against completion:** orders with `no_ready_notification`, `order_issue`, or untrusted/unauthenticated evidence (INV-05). They appear in the report.
  - If the scan fails, the check aborts before checking any order (the D-102 pattern) and exits non-zero.
  - The O365 credential is read-only but tenant-wide (never describe it as mailbox-scoped). It goes through the unchanged `GraphMailbox`.
- **D-183 — What "complete" means for one order:** every target table the order owns (`order_layers`) exists in `vicmap`, has a publication marker for this order, and passes the reader proof (D-184).
  - Sometimes the inbox has a newer ready delivery whose zip has not been published yet. The order still counts as complete if its published tables pass. The report adds the note "newer delivery not yet loaded", and the order stays complete. — **Reversibility:** reversible — this is one predicate in a pure decision function.
  - An order with no published delivery at all is reported as not complete. The reason comes from the latest `run_orders` status for that order (`waiting_for_zip`, collision refusal, `failed`, `held_for_review`, `skipped_disk_space`), or is "never processed" when no run has touched it.

**How "readable" is proven**
- **D-184 — Reader proof, logged in as `vicmap_reader`:** for each owned table:
  1. read a few rows (`SELECT … LIMIT n`);
  2. run a spatial query on tables that have a `geom` column (the GiST probe pattern from `publish.verify_reader_access`, as fixed in 09-11);
  3. compare the database's quick row estimate (`pg_class.reltuples`, which the reader can see) against the row count recorded at load time.

  There is no full `count(*)`; exact counts on the 16.8M-row tables are too slow for a routine check.
  - An estimate that is unavailable (for example `reltuples = -1`, never analysed) is reported as "estimate unavailable". It is not a failure.
  - An estimate that differs from the loaded count beyond a tolerance is a failure. The planner or researcher sets the exact tolerance, based on how `reltuples` behaves after `ANALYZE` on these tables.
  - A reader login failure, a missing table, or a denied SELECT makes the order "published but not readable", which is not complete.
  - The reader proof also re-confirms that a write is denied (PUB-05), as `verify_reader_access` does, so a broken grant model is never reported as complete.

**What the check outputs**
- **D-185 — Output and exit code:**
  - The check prints redacted closed-vocabulary lines on stdout, through the `evidence.py` event and validator conventions (RPT-03, PROHIB-38 style).
  - It writes a report file at `reports/<UTC ts>/completion.json` with the per-order status and reason, the tables, and the reader-proof results. Any human-readable summary comes from that file.
  - **Exit 0 only when every in-scope order is complete. Exit 1 when anything remains**, or when the check itself could not run (scan, config, or database failure). The exit code is meant to be usable later from systemd (OPS-05).
  - The report names exactly what remains, per order, with an operator action. The action vocabulary reuses the batch report's: supply zip, resolve collision, review hold, rerun batch.

### Claude's Discretion
- Module name and layout, for example `vicmap_acquire/completion.py` plus `check_baseline.py`. Event and reason names must follow the closed-vocabulary rules, with the vocabulary pins updated in the same commit.
- **Concurrency with a running batch:** the check does not need the batch lock to stay safe, because it is read-only. It must not report a mid-publish state as final. Either refuse with `batch_lock_held` while the batch advisory lock is held, or mark the result provisional. Pick one and test it. Refusing is preferred for simplicity.
- Whether the "complete" decision lives in a pure function with an independent differential oracle (the project rule for decision logic, D-148 pattern). Expected yes.
- The tolerance for the row-estimate comparison (D-184).

### Deferred Ideas (OUT OF SCOPE)
- First-seen order approval hold: the operator chose automatic loading of genuine DataShare orders. Could return with OPS-05.
- Database server disk check: backlog 999.5.
- Superseded zip retention: backlog 999.6.
- Systemd timer and failure-only email: OPS-05, a future milestone.
</user_constraints>

<phase_requirements>
## Phase Requirements

| ID | Description | Research Support |
|----|-------------|------------------|
| RPT-04 | Operator can confirm baseline completion: every downloadable or expired order has its layers published and readable by `vicmap_reader` (REQUIREMENTS.md:54) | Per-order loader-side facts (owned tables, newest marker, loaded row count) come from a new read-only `audit` reader; the readability proof comes from a new per-table reader-login function in `publish.py`; the verdict is a pure function with a differential oracle; output is `completion.json` + closed-vocabulary events + exit code (sections below). |
</phase_requirements>

## Summary

Everything the check needs already exists in the repository except three small seams. The scan (`run_baseline.scan_inventory`), the loader read transaction (`audit.read_transaction`), the reader login (`publish._connect_as_reader`), the lock key (`audit.BATCH_LOCK_KEY`), the report-writer idiom (`report.write_inventory_report`) and the event/validator conventions (`evidence.py`) are reusable unchanged. What is missing: (1) a loader-side audit read that returns, per owned table, the newest publication marker and the **loaded row count** without an exact `count(*)`; (2) a **per-table** reader proof, because `publish.verify_reader_access` probes only one table per call (the first spatial table for the GiST query, `published_tables[0]` for the write probe), which is not "each owned table" as D-184 requires; (3) a passive probe of the batch advisory lock.

Three findings change how the plan should be written. First, the loaded row count is **not** in the publication marker (the marker table has no `row_count`); it lives in `vicmap_audit.staging_validation.row_count`, joined to the newest marker by `(run_ts, manifest_digest, target_table)`. On the dev copy that join resolves for all 78 tables. Second, `audit.read_order_audit` (what `show_audit.py` uses) does an **exact `count(*)`** per table; the check must not reuse it. Third, `DriverImportPolicyTest` greps every `vicmap_acquire/*.py` except `staging.py`, `publish.py` and `audit.py` for the substrings `psycopg`, `psycopg2`, `sqlalchemy`, `asyncpg`, `pg8000`, so a new `completion.py` must contain none of them (even in comments); all new SQL goes into `audit.py` (loader side) and `publish.py` (reader side).

Measured on the local dev copy (78 published tables, PostgreSQL 17.5): `reltuples` is exact right after staging (the staging step's `ADD PRIMARY KEY` and `CREATE INDEX` set it), and after autoanalyze it drifts by at most **0.68%** (worst table `vmelev_el_contour`, 7,762 rows at most in absolute terms); none of the 78 is `-1`. A tolerance of **5% relative** (integer arithmetic, no absolute floor) is recommended.

**Primary recommendation:** Build `check_baseline.py` as a thin CLI over a new `vicmap_acquire/completion.py` (pure decision function + orchestration with injected seams), add `audit.read_completion_audit` + `audit.read_batch_lock_held`, add `publish.verify_reader_tables`, add `report.assemble_completion_report`/`write_completion_report`, and refuse with the existing `batch_lock_held` reason when the advisory lock is visible in `pg_locks` before the reads and again after the reader proof.

## Project Constraints (from CLAUDE.md)

No `CLAUDE.md` exists in the repository. The directives that apply come from the phase brief and project memory and are treated as locked:

- Follow `vicmap_acquire/` conventions: closed-vocabulary evidence events, validated report writers, thin CLIs over library modules, differential oracles for decision logic, live tests in rolled-back transactions with pid-scoped `livetest_*` names.
- **Never use `nix develop` in any form** (direnv already provides python and psql; `path:.` copied 11 GB per call and crashed WSL twice). Older plan files contain such commands; do not copy them. Tests: `python -m unittest discover -s tests -p 'test_*.py'` or `python -m unittest tests.<module>`.
- Never connect to 192.168.128.99 or 100.82.156.116; never run `run_baseline.py`, `read_mailbox.py` or any mailbox call from research/tests; never echo credentials. The O365 credential is read-only but tenant-wide, never "mailbox-scoped".
- A differential oracle for decision logic must be independent of the code under test (project memory: hand-written tests share the code's blind spot).

## Architectural Responsibility Map

| Capability | Primary Tier | Secondary Tier | Rationale |
|------------|-------------|----------------|-----------|
| Order set and classification (downloadable / expired / informational) | External mailbox via unchanged `GraphMailbox` + `run_baseline.scan_inventory` | CLI | D-182: same scan as the batch; read-only. |
| Owned tables, newest marker, loaded row count, latest `run_orders`, last published delivery | Database, loader role (`audit.read_transaction`) | — | Only the loader can read `vicmap_audit` (reader has no audit access, D-115; verified: reader gets `InsufficientPrivilege` on `vicmap_audit.order_layers`). |
| Readability proof (SELECT, GiST probe, write denied, `reltuples`) | Database, reader role (fresh login, never `SET ROLE`) | — | RPT-04 criterion 2: proof must come from the reader's own session, not the ledger. |
| Batch-running detection | Database (`pg_locks`, passive read) | — | The DB advisory lock is the batch's lock (D-171); the file lock is not touched. |
| Completion verdict per order | Pure library function (`completion.py`) | — | Decision logic -> pure + differential oracle (D-148 pattern). |
| Report + stdout events + exit code | Library (`report.py`, `evidence.py`) | CLI (`check_baseline.py`) | Validated scalars, ASCII-only atomic write, closed vocabulary (RPT-03). |

## Standard Stack

No new packages. Everything is already in the project.

### Core
| Library | Version | Purpose | Why Standard |
|---------|---------|---------|--------------|
| Python | 3.14.7 [VERIFIED: `python --version` this session] | Runtime | Project interpreter via direnv |
| psycopg | 3.3.4 [VERIFIED: `python -c "import psycopg; print(psycopg.__version__)"`] | The only driver, confined to `staging.py`/`publish.py`/`audit.py` | Existing DB-boundary rule |
| PostgreSQL | 17.5 (local dev) [VERIFIED: `select version()` on the dev DB] | `pg_class.reltuples`, `pg_locks`, `information_schema` | Existing |
| unittest (stdlib) | — | Test framework | Project convention (1880 OK at end of Phase 9, per CONTEXT) |

### Alternatives Considered
| Instead of | Could Use | Tradeoff |
|------------|-----------|----------|
| `pg_class.reltuples` estimate | exact `count(*)` | Rejected by D-184: measured **2.99 s** for the single largest table `vmprop_parcel_cad_area_bdy` (28,404,247 rows) on the local dev DB; ~78 tables adds up. |
| Passive `pg_locks` read | `pg_try_advisory_lock` then unlock | Taking the lock (even briefly) can make a concurrently starting batch refuse spuriously. Passive read does not. |
| `acquire_run_lock` probe of the file lock | — | The brief says do not take the file lock. Not needed. |

**Installation:** none. **Package legitimacy audit:** not applicable, no external packages are installed by this phase.

## Architecture Patterns

### System Architecture Diagram

```
check_baseline.py --config <toml>
   |
   |-- load configs (inventory, database) ; require VICMAP_DB_PASSWORD and VICMAP_READER_PASSWORD
   |        missing/invalid -> failure config_invalid, exit 1 (before any lock, scan or connection)
   |
   |-- lock probe #1 (loader, read-only, pg_locks) --held--> failure batch_lock_held, exit 1
   |
   |-- scan_inventory (unchanged GraphMailbox, read-only) --fails--> failure graph_* / config_invalid, exit 1, no report dir
   |        -> in-scope rows (downloadable|expired)   +   informational rows (no_ready_notification|order_issue, untrusted refs)
   |
   |-- loader read_transaction (one snapshot): per in-scope order
   |        owned tables + source, live oid, newest marker (run_ts, manifest_digest, oid, published_at),
   |        loaded row count (staging_validation), latest run_orders, last published delivery fingerprint
   |
   |-- reader login (one session): per owned table that exists
   |        SELECT * LIMIT n  ->  GiST probe (if geom)  ->  zero-row INSERT must be denied  ->  pg_class.reltuples
   |        login failure -> every published table gets reader_login_failed (order not complete)
   |
   |-- lock probe #2 --held--> failure batch_lock_held, exit 1 (discard everything)
   |
   |-- decide_order() per order  (PURE; differential-tested)
   |
   |-- write reports/<ts>/inventory.json + completion.json (atomic, ASCII only)   --fails--> completion_report_write_failed
   |
   `-- stdout: completion_order_checked x N, then completion_check_finished ; exit 0 iff N>=1 and all complete
```

### Recommended Project Structure
```
check_baseline.py                  # thin CLI (argparse, env, render, exit code); no SQL, no print(
vicmap_acquire/
  completion.py                    # pure verdict logic + run_completion_check(runtime); NO driver-name substrings
  audit.py                         # + read_completion_audit(), read_batch_lock_held()   (loader-side SQL)
  publish.py                       # + ReaderTableProof, verify_reader_tables()          (reader-side SQL)
  report.py                        # + CompletionOrderEntry, assemble_completion_report(), write_completion_report()
  evidence.py                      # + 2 success events, closed sets, 1 reason (see Vocabulary)
tests/
  test_completion.py               # pure + orchestration + CLI with fakes
  test_completion_differential.py  # independent oracle + mutants hook (D-148)
  test_completion_live.py          # livetest_* schema + reader role (reuse _LivePublishMixin in tests/test_publish.py)
```

### Pattern 1: Reuse what exists unchanged (answers Q1)

**Scan and passwords.** `run_baseline.scan_inventory(config, environ, *, graph_factory=GraphMailbox, clock=_utc_now) -> InventoryResult` (run_baseline.py:78-109): validates policy, reads the clock once, builds the graph once, scans, writes nothing. `batch.production_runtime` (batch.py:1997-2300) wraps it as `def scan(): return run_baseline.scan_inventory(inventory_config, environ, graph_factory=graph_factory, clock=clock)` (batch.py:2109-2112).

Password intake, verbatim (batch.py:2025-2033):
```python
loader_password = environ.get(staging.PASSWORD_ENV_VAR)
reader_password = environ.get(publish.READER_PASSWORD_ENV_VAR)
if (not isinstance(loader_password, str) or not loader_password
    or not isinstance(reader_password, str) or not reader_password):
    raise AcquisitionFailure("config_invalid")
```
Env var names [VERIFIED: staging.py:44 `PASSWORD_ENV_VAR = "VICMAP_DB_PASSWORD"`; publish.py:127 `READER_PASSWORD_ENV_VAR = "VICMAP_READER_PASSWORD"`].

Configs and policies (batch.py:2035-2088): `load_inventory_config(path)` (scan + `report_root` + `fingerprint_hex_chars`), `read_mailbox.load_database_config(path)` (host, port, dbname, user, schemas, `target_srid`, timeouts, `reader_user`). Build `audit.AuditPolicy(**connection, publish_schema=..., **timeouts)` and `publish.PublishPolicy(**connection, staging_schema, publish_schema, target_srid, reader_user, **timeouts)`. `PublishPolicy.__post_init__` refuses `reader_user == user` (publish.py:169-170).

Scan-failure mapping (copy from `run_baseline.main`, run_baseline.py:267-277 and `ingest_zip.py` 262-274): `AcquisitionFailure` -> `error.failure`; `GraphFailure` -> `AcquisitionFailure(error.code).failure`; anything else -> `SafeFailure(ReasonCode.INTERNAL_FAILURE)`; `KeyboardInterrupt/SystemExit` re-raised; render through a `_render_failure_safely` wrapper.

What `check_baseline` can reuse **unchanged**: `scan_inventory`, `GraphMailbox`, `load_inventory_config`, `read_mailbox.load_database_config`, `audit.AuditPolicy`, `audit.read_transaction`, `publish.PublishPolicy`, `publish._connect_as_reader`, `evidence.SuccessEvent/SafeFailure/render_*`, `report._fsync_directory` idiom, `report.assemble_inventory_report`/`write_inventory_report`. What it must **not** call from `batch.py`: `production_runtime` itself (it builds download/zip/drop-folder machinery and `_RunLocks`, which takes the file lock and the DB lock, i.e. it would block a running batch); build the small policy trio locally in `completion.py` (about 25 lines).

### Pattern 2: Loaded row count and the audit facts (answers Q2)

Which `audit.py` readers exist and what they give:

| Need | Existing reader | Reusable? |
|------|----------------|-----------|
| Owned tables | `read_owned_tables(cursor, *, order_id)` (audit.py:816-826) -> sorted `tuple[str,...]` | Yes, but no `source`; use the new batched reader below |
| Owned tables + source | `_OWNED_ROWS_SQL = "SELECT target_table, source FROM {table} WHERE order_id = %s ORDER BY target_table"` (audit.py:862-864) | Pattern only (private) |
| Newest marker time | `_NEWEST_MARKER_SQL = "SELECT max(published_at) FROM {table} WHERE target_table = %s"` (audit.py:866) | Time only; no `run_ts`/`manifest_digest`/oid |
| Marker presence | `read_publication_markers(cursor, *, pairs)` (audit.py:1008-1025) | `(target_table, run_ts)` exact pair only |
| Latest run status/reason | `read_run_orders(cursor, order_id=...)` (audit.py:690-726), ordered `ORDER BY run_id, order_id`; last element is newest (`read_order_audit` does `runs[-1]`, audit.py:945-946) | Yes |
| Last published delivery | `read_last_published(cursor, order_id=...)` (audit.py:774-799) -> `LastPublishedRecord(artifact_sha256, message_fingerprint, origin, run_ts, status, published_at)` | Yes |
| Outcomes | `read_outcomes(cursor, order_id=, artifact_sha256=)` (audit.py:468-494) | Not needed |
| Per-table live **exact** count | `read_order_audit` -> `_table_view` -> `_COUNT_SQL = "SELECT count(*) FROM {relation}"` (audit.py:1424, 898-903) | **NO** (exact `count(*)`; 2.99 s for the largest table) |

**The loaded row count is recorded in `vicmap_audit.staging_validation.row_count`, not in the publication marker, `outcomes` or `order_layers`.** DDL [VERIFIED: db/provision_vicmap_loader.sql:58-71]:

```sql
CREATE TABLE IF NOT EXISTS vicmap_audit.staging_validation (
    run_ts text NOT NULL,
    manifest_digest text NOT NULL,
    target_table text NOT NULL,
    staging_table text NOT NULL,
    verdict text NOT NULL,
    spatial boolean NOT NULL,
    row_count bigint NOT NULL,
    ...
    PRIMARY KEY (run_ts, manifest_digest, target_table)
);
```
and the marker [VERIFIED: db/provision_vicmap_loader.sql:83-92]:
```sql
CREATE TABLE IF NOT EXISTS vicmap_audit.publication (
    run_ts text NOT NULL,
    manifest_digest text NOT NULL,
    target_table text NOT NULL,
    table_oid oid NOT NULL,
    server_version text NOT NULL,
    published_at timestamptz NOT NULL,
    recorded_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (run_ts, manifest_digest, target_table)
);
```
`order_layers` [VERIFIED: db/provision_vicmap_audit_v2.sql:64-73] has `target_table PRIMARY KEY`, `order_id`, `source IN ('publish','adoption')`, `run_ts` (nullable), `manifest_digest`, `claimed_at`; its `run_ts` is the run that **claimed** the table, not the newest publication. A table republished by a newer delivery gets a new marker row but `order_layers` is append-only and not updated. So:

- **Newest marker per owned table:** `publication` rows for `target_table`, `ORDER BY published_at DESC, recorded_at DESC, run_ts DESC LIMIT 1`. The marker table has **no `order_id`**; link through `order_layers.target_table` (as `_LAST_PUBLISHED_SQL` does, audit.py:763-771).
- **Loaded count:** join that marker's `(run_ts, manifest_digest, target_table)` to `staging_validation.row_count`. Loader holds `SELECT, INSERT` on both (provision_vicmap_loader.sql:74, 94). `verdict` is always `'pass'` [VERIFIED: dev DB, `select verdict, count(*)` gave `pass|118`], so no verdict filter is needed.
- Measured on the dev copy: 118 marker rows, 78 distinct tables (40 tables republished), 0 markers without a matching `staging_validation` row, loaded count equals the exact `count(*)` for four spot-checked tables (`vmelev_el_contour` 565896, `florafauna1_nv1750_evcbcs` 372928, `vmadd_address` 4234793, `vmprop_parcel_view` 3724007).
- Live table identity: `pg_class.oid` of `vicmap.<table>` vs the newest marker's `table_oid` (all 78 match on the dev copy). The existing `_OID_SQL` / `_read_oid` (audit.py:1420, 1456-1459) read it.

Recommended new loader-side reader (one snapshot, no `count(*)`), returning frozen dataclasses defined in `audit.py`:

```python
@dataclass(frozen=True)
class CompletionTableAudit:
    target_table: str
    source: str                    # 'publish' | 'adoption'
    live_oid: int | None           # None: no ordinary table of that name in the publish schema
    marker_oid: int | None         # newest marker's table_oid; None: no marker
    marker_run_ts: str | None
    loaded_row_count: int | None   # staging_validation.row_count for that marker; None if no marker/row

@dataclass(frozen=True)
class CompletionOrderAudit:
    order_id: str
    tables: tuple[CompletionTableAudit, ...]
    last_run: RunOrderRecord | None
    last_published: LastPublishedRecord | None

def read_completion_audit(cursor, *, order_ids: tuple[str, ...], publish_schema: str) -> tuple[CompletionOrderAudit, ...]: ...
```
Validate `order_ids` with `_require_order_filter` (audit.py:869-874) and the schema with `staging._identifier` as `read_order_audit` does (audit.py:937-939).

### Pattern 3: Per-table reader proof (answers Q3)

`publish.verify_reader_access(policy, *, reader_password, published_tables)` (publish.py:1296-1440) after 09-11:
1. `_connect_as_reader` (fresh login with `user=policy.reader_user`; all failures collapse to `ReaderRoleUnavailable`), timeouts set, **session is read-write** (publish.py:1233-1268).
2. Discovery: `SELECT table_name FROM information_schema.tables WHERE table_schema = %s ORDER BY table_name` (privilege-filtered).
3. Geometry-bearing subset: `_GEOMETRY_TABLES_SQL` [publish.py:1275-1279] `"SELECT table_name FROM information_schema.columns WHERE table_schema = %s AND column_name = 'geom' AND udt_name = 'geometry' AND table_name = ANY(%s)"`. `_spatial_probe_target` picks **the first** in published order (publish.py:1282-1293).
4. GiST probe on that one table: `SELECT gid FROM {table} WHERE geom && ST_Transform(ST_MakeEnvelope(140.96, -39.2, 150.04, -33.98, 4326), %s) LIMIT 10` (publish.py:1376-1385). With no spatial table: `SELECT * FROM {table} LIMIT 10` on `published_tables[0]` (publish.py:1391-1396).
5. Write denial on `published_tables[0]` only: `INSERT INTO {table} SELECT * FROM {table} WHERE false`; `InsufficientPrivilege` = denied; `IntegrityError` or success -> `ReaderWriteNotDenied` (publish.py:1409-1430). Failure classes: `ReaderRoleUnavailable` (code `reader_role_unavailable`), `ReaderVerificationFailed` (`reader_verification_failed`), `ReaderWriteNotDenied` (`reader_write_not_denied`) [VERIFIED: publish.py:440-465].

**It cannot be reused per order as-is for D-184:** it reads rows from at most one table (spatial case) and writes against one table; for a 22-table order (FN31CO) 21 tables would never be read. It also **raises** on the first problem and returns only a summary count, so it cannot name which table failed. A per-table variant is needed.

Recommended `publish.py` addition (SQL stays in `publish.py`, which is driver-exempt):

```python
@dataclass(frozen=True)
class ReaderTableProof:
    target_table: str
    select_ok: bool
    failure: str | None          # closed: 'select_denied' | 'table_missing' | 'query_failed' | None
    spatial: bool                # has a reader-visible geom geometry column
    spatial_row_count: int | None  # GiST probe rows (<=10); None when not spatial / select failed
    write_denied: bool | None    # None when select failed first; False = broken grant model
    reltuples: float | None      # pg_class.reltuples; None when the relation row is invisible

def verify_reader_tables(policy: PublishPolicy, *, reader_password: str,
                         tables: tuple[str, ...]) -> tuple[ReaderTableProof, ...]: ...
```
Rules: one `_connect_as_reader` session for all tables; raise `ReaderRoleUnavailable` only for a login failure (caller maps it to "every published table not readable"); after any per-table SQL error call `connection.rollback()` and continue; classify by SQLSTATE class (`pg_errors.InsufficientPrivilege` -> `select_denied`, `pg_errors.UndefinedTable` -> `table_missing`, other `psycopg.Error` -> `query_failed`); **do not** raise `ReaderWriteNotDenied` per table, record `write_denied=False` so the report can name the table (still non-complete, still exit 1); always `rollback()` + `close()` in `finally`; identifiers only via `sql.Identifier(policy.publish_schema, table)` and table names pre-validated by `evidence._require_target_table`. Do **not** make the reader session read-only: the denial proof must come from a privilege error, not a read-only-transaction error [ASSUMED: ordering of the privilege vs read-only checks varies by PostgreSQL version].

Reading `reltuples` as the reader [VERIFIED live: reader login on the dev DB sees all 78 `vicmap` relations in `pg_class`, e.g. `reltuples parcel (4312674,)`; catalogs are world-readable]:
```sql
SELECT c.reltuples FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE n.nspname = %s AND c.relname = %s AND c.relkind = 'r'
```
(float4; `-1` means never vacuumed/analysed [CITED: postgresql.org/docs/17/catalog-pg-class.html: "If the table has never yet been vacuumed or analyzed, `reltuples` contains `-1` indicating that the row count is unknown."]).

Measured cost: read (`LIMIT 5`) + GiST probe on all 78 dev tables as the reader took **0.66 s total**, every one of the 70 spatial tables returned rows, all 78 tables have a `gid`; 8 tables are non-spatial [VERIFIED: probe run this session]. So a full per-table proof is cheap; over Tailscale expect latency x (78 x ~4 statements).

### Pattern 4: `reltuples` behaviour and the tolerance (answers Q3, tolerance)

Is `ANALYZE` run during staging? **No.** [VERIFIED: `grep -in "vacuum\|analy" vicmap_acquire/staging.py vicmap_acquire/publish.py` returns nothing]. But `reltuples` is still set at load time by DDL: `ogr2ogr` loads with `SPATIAL_INDEX=NONE` and `PG_USE_COPY YES` (staging.py:539, 547), then staging runs `ALTER TABLE {table} ADD PRIMARY KEY (gid)` (staging.py:1026), a blocking `CREATE INDEX ... USING GIST (geom)` (staging.py:1110) and `CREATE INDEX ... ({column})` (staging.py:1126). Index builds update `pg_class.reltuples`/`relpages` of the heap [CITED: postgresql.org/docs/17/catalog-pg-class.html: "It is updated by VACUUM, ANALYZE, and a few DDL commands such as CREATE INDEX."]. `ALTER TABLE ... SET SCHEMA`/`RENAME` keep the stats (dev: all 78 promoted tables have a non-negative `reltuples`). Autovacuum later re-analyses (sampled estimate). Dev settings [VERIFIED: `show` on dev DB]: `autovacuum = on`, `autovacuum_naptime = 1min`, `default_statistics_target = 100` (sample = 300 x 100 = 30,000 rows, so tables up to ~30k rows are analysed completely [ASSUMED: standard PostgreSQL ANALYZE sampling rule]).

Measured distribution on the dev copy, newest marker's loaded count vs `reltuples` [VERIFIED: query this session, 78 rows]:

| Statistic | Value |
|-----------|-------|
| tables compared | 78 |
| `reltuples` missing / `-1` / loaded row count 0 | 0 / 0 / 0 |
| live oid != newest marker oid | 0 |
| not exactly equal | 14 |
| max relative deviation | 0.682% (`vmelev_el_contour`: loaded 565,896, `reltuples` 569,756) |
| max absolute deviation | 7,762 rows |
| over 1% | 0 |
| other large ones | `vmprop_parcel_view` +0.208% (3,724,007 vs 3,731,769), `florafauna1_nv1750_evcbcs` -0.269%, `vmprop_property_view` +0.129% |

All 14 inexact tables have a `last_autoanalyze` timestamp; the exact ones were either never re-analysed or analysed with a full sample.

**Recommended tolerance: 5% relative to the loaded count, integer arithmetic, no absolute floor:** `abs(round(reltuples) - loaded) * 100 <= 5 * loaded` is "matched". 7x headroom over the worst measured 0.68%; small tables (full-sample analyse, or index-build exact) stay exact, so an 8-row table whose estimate collapses to 0 still fails (an absolute floor would hide that). States: `reltuples is None or reltuples < 0 or loaded is None` -> **unavailable** (not a failure); within tolerance -> **matched**; else -> **mismatch** (failure -> order not complete). Put it in one module constant (`ROW_ESTIMATE_TOLERANCE_PERCENT = 5`) so it can be tuned after the first work-server run. Do not add a config key (every config loader must tolerate new keys; D-152/Phase 9 precedent). Caveat: **the work server's autovacuum settings and statistics were not measured** (never connected); the first operator run there is the confirmation [ASSUMED].

### Pattern 5: Detecting the running batch without taking a lock (answers Q4)

Batch lock facts [VERIFIED: audit.py:1265, 1285-1289]:
```python
BATCH_LOCK_KEY = (0x564D4150, 1)
_LOCK_HELD_SQL = (
    "SELECT EXISTS (SELECT 1 FROM pg_locks WHERE locktype = 'advisory' "
    "AND pid = pg_backend_pid() AND classid = %s::integer::oid "
    "AND objid = %s::integer::oid AND objsubid = 2 AND granted)"
)
```
That existing SQL is the lock holder's own self-check (`AND pid = pg_backend_pid()`); the only acquisition path is `acquire_batch_lock` -> `pg_try_advisory_lock(%s::integer, %s::integer)` (audit.py:1359-1406), which **takes** the lock. `ProductionDatabase.lock()` maps `audit.BatchLockHeld` to `RunFailure(ReasonCode.BATCH_LOCK_HELD)` (batch.py:1810-1825). A two-int advisory lock shows in `pg_locks` with `classid` = first key, `objid` = second, `objsubid = 2` [CITED: postgresql.org/docs/17/view-pg-locks.html: "Integer keys are displayed with the first key in the classid column, the second key in the objid column, and objsubid equal to 2."].

Recommended passive probe (new `audit.read_batch_lock_held(cursor, *, key=BATCH_LOCK_KEY) -> bool`): the same SQL **without the `pid` filter**. Verified live on the dev DB with a test key (never the production key): a loader session took `pg_try_advisory_lock(0x564D4150, 987654)`; a separate reader-role session running the pid-less query saw `(True,)` for that key, `(False,)` for another key, and `(False,)` after the holder closed. `pg_locks` is a shared-memory view, not MVCC, so it can run inside the same read-only transaction as the audit reads without affecting the snapshot.

Decision (the discretion item): **refuse, do not mark provisional.** Probe once before the scan (fail fast, no mailbox call) and once more after the reader proof (a batch that started mid-check invalidates it); if either shows the lock, render `SafeFailure(ReasonCode.BATCH_LOCK_HELD)` (hint `wait_for_the_running_batch_to_finish_then_rerun`, already in `_FAILURE_POLICY`, evidence.py:601-604), write no report, exit 1. Make the key an injectable parameter (default `audit.BATCH_LOCK_KEY`) so live tests use a pid-scoped key as `tests/test_batch_live.py` does (its key `(0x4C495645, pid)` is asserted unequal to the production key). Limits to record in the plan: the single-order CLIs (`publish_order.py`, `stage_order.py`, `ingest_zip.py`) take **only** the file lock (grep: `acquire_run_lock`, no `acquire_batch_lock`), so a hand-run `publish_order.py` is not detected; that is acceptable because one promotion is one transaction (PUB-03) and the repeatable-read snapshot sees it entirely or not at all.

### Pattern 6: Evidence and report conventions (answers Q5)

**Events.** Success events are `SuccessEvent` classmethods that build a closed dict through validators, e.g. `batch_order_recorded` (evidence.py:1409-1430) and `batch_run_finished` (1456-1497; it raises if the per-status counts do not sum to `order_count`). Rendering: `_render` writes `json.dumps(dict(event), sort_keys=True, separators=(",", ":"))` plus newline; success -> stdout, failure -> stderr (evidence.py:1805-1821). A success event's `"event"` value must never equal a `Stage` value (`test_success_event_values_are_never_stage_values`, tests/test_evidence.py ~2880). Validators to reuse: `_require_order_id`, `_require_target_table`, `_require_count`, `_require_closed(value, frozenset, name)`, `_require_report_directory`, `_require_batch_reason` (= closed plan reasons | any `ReasonCode`, evidence.py:901-906), `_require_utc_timestamp`.

**Recommended new vocabulary (closed sets pinned like `_BATCH_PLANNED_ACTIONS`, evidence.py:657-693):**

| Set | Values |
|-----|--------|
| `_COMPLETION_RESULTS` | `complete`, `incomplete` |
| `_COMPLETION_REASONS` (order-level) | `complete`; `never_processed`, `waiting_for_zip`, `blocked_by_collision`, `failed`, `held_for_review`, `skipped_disk_space`, `ledger_published_tables_missing`, `no_publication_marker`, `table_missing`, `table_replaced_since_publication`, `select_denied`, `reader_login_failed`, `reader_query_failed`, `write_not_denied`, `row_estimate_mismatch` |
| `_COMPLETION_NOTES` | `newer_delivery_not_loaded`, `estimate_unavailable`, `delivery_comparison_unavailable` |
| `_COMPLETION_ACTIONS` | `supply_zip`, `resolve_target_table_collision`, `review_ready_message_anomaly`, `review_newer_unauthenticated_message`, `rerun_batch`, `check_reader_access`, `investigate_published_tables` |

The first four actions are already in use by the batch report (`inventory.OperatorAction` values `supply_zip`, `review_ready_message_anomaly`, `review_newer_unauthenticated_message` at inventory.py:94-99, and `report.COLLISION_ACTION = "resolve_target_table_collision"` at report.py:422); CONTEXT's "review hold" maps onto the two review actions. `rerun_batch`, `check_reader_access`, `investigate_published_tables` are new names [ASSUMED: planner may rename; they must be pinned in tests]. Mapping (no published delivery): last run absent / `not_processed` -> `never_processed` + `rerun_batch`; `waiting_for_zip` -> `supply_zip`; `failed` with reason in {`pub_target_owned_by_other_order`, `pub_target_unowned`, `pub_target_not_a_table`} -> `blocked_by_collision` + `resolve_target_table_collision` (carry `target_table`/`owner_order_id` from the `run_orders` row, as `CollisionEntry` does); other `failed` -> `failed` + `rerun_batch` (D-162: retries happen on the next run); `held_for_review` -> `review_ready_message_anomaly` or `review_newer_unauthenticated_message` by reason (`needs_review_anomaly`/`needs_review_fallback` vs `needs_review_newer_unauthenticated`); `skipped_disk_space` -> `rerun_batch`. A last run of `published`/`recognised`/`skipped_published` with **no** markers/tables -> `ledger_published_tables_missing` + `investigate_published_tables` (a rerun would skip it: D-159 skip rule keys off a published outcome).

**Event shapes (recommended):**
- `completion_order_checked`: `order_id`, `scan_status` (`downloadable`/`expired`), `completion` (`complete`/`incomplete`), `reason`, `table_count`, `readable_count`, optional `action`, optional `notes` list. Closed values only; no path, URL, message id, sender, host.
- `completion_check_finished`: `report_directory`, `report_file: "completion.json"`, `result`, `order_count`, `complete_count`, `incomplete_count`, `informational_count`; raise unless `complete_count + incomplete_count == order_count`.
- Optional: reuse `SuccessEvent.database_identity` (evidence.py:1071-1093) via `staging.read_database_identity` (read-only, staging.py:379-410) so the operator sees which database (dev vs work server) was checked; needs a `StagingPolicy` built as in batch.py:2054-2062.

**Reasons (failures).** `ReasonCode`/`_FAILURE_POLICY` are total and pinned. Reuse: `config_invalid`, `graph_auth_failed`/`mailbox_access_failed`/`graph_scan_failed` (via the GraphFailure mapping), `db_connection_failed`, `db_audit_read_failed`, `batch_lock_held`, `internal_failure`. The one thing with no existing reason is the completion report write. Recommended: add exactly one reason, `COMPLETION_REPORT_WRITE_FAILED = "completion_report_write_failed"` in the existing `Stage.BATCH` with hint `check_the_reports_directory_is_writable_then_rerun` (precedent: `batch_report_write_failed`, evidence.py:626-629). Adding a `Stage` is not needed.

**Vocabulary pins to update in the same commit** [VERIFIED: tests/test_evidence.py]: `test_totals_are_24_stages_and_92_reasons` exists in **five** classes (lines 1857, 1945, 2107, 2595, 2876), each with `self.assertEqual(24, len(list(evidence.Stage)))` and `self.assertEqual(92, len(list(evidence.ReasonCode)))`; one added reason makes them 24/93 in all five. Also add a new test class for Phase 10 modelled on the Phase 9 one (`NEW_REASONS`/`NEW_EVENTS` tuples at ~2836; `test_closed_sets_are_the_documented_literals` at ~2911 pins the closed sets as literals; `test_every_stage_is_reachable_and_the_vocabulary_is_total` requires every reason in `_FAILURE_POLICY` and every `Stage` used). `audit.AuditFailure.code` values must be registered `ReasonCode`s (`AuditVocabularyTest`, tests/test_audit.py:2057+), so add no new `AuditFailure` subclass codes; reuse `ReadFailed` (`db_audit_read_failed`).

**Report writer pattern** [VERIFIED: report.py:317-384, 866-909]. `write_inventory_report(report_root, report, *, reference_time)`: canonical `json.dumps(..., sort_keys=True, separators=(",", ":"), ensure_ascii=False)`, refuses non-ASCII (`canonical.isascii()`), `mkdir(parents=True, exist_ok=True)` on the root, `mkdir(exist_ok=False)` on `report_root / report_directory_name(reference_time)` (`%Y%m%dT%H%M%S%fZ`, 22 chars, matches `evidence._REPORT_DIRECTORY_NAME` `[0-9]{8}T[0-9]{12}Z`), same-dir temp file -> flush -> fsync -> `os.replace` -> directory fsync, cleans only the directory it created, any `Exception` -> `InventoryReportWriteFailed` (code `inventory_report_write_failed`). `write_batch_report(report_directory, report)` adds `batch.json` into an existing directory with `os.link` as the commit point. `report.py` imports only `evidence` and `inventory` and **may not import `audit`/`publish`**, so entries are plain frozen dataclasses defined in `report.py` (like `BatchOrderEntry`, report.py:398-419) filled by `completion.py`.

Recommended: `write_completion_report(report_directory, report)` in `report.py` copying `write_batch_report` for `completion.json`, called after `write_inventory_report` created the directory. See Pitfall 6 for why `inventory.json` should also be written.

`completion.json` shape (recommended): `{"report": "completion", "schema_version": 1, "run_id": <dir name>, "scan_reference_time", "result", "totals": {orders, complete, incomplete, informational, plus per-reason counts}, "orders": [{order_id, scan_status, completion, reason, action|null, notes:[...], delivery: {state: current|newer_not_loaded|unknown, last_published: {run_ts, message_fingerprint-prefix, origin}|"none"}, last_run: {status, reason}|"none", collision: {target_table, owner_order_id}|null, tables: [{target_table, source, marker: bool, oid_matches: bool|null, loaded_row_count|"not_applicable", reader: {select_ok, failure, spatial, spatial_row_count, write_denied}, estimate: {state, reltuples|"not_applicable"}}]}], "informational": [...], "operator_actions": [...]}`. Every scalar through an `evidence` validator or a closed-set check; any `ValueError` aborts assembly (RPT-03).

### Pattern 7: The pure decision function (D-148 pattern)

Inputs are plain frozen dataclasses (scan summary: `order_id`, `status`, `selected_fingerprint`, flags; audit: tables with `marker`, `oid_matches`, `loaded`; reader: `ReaderTableProof` per table or a login failure; `last_run`; `last_published_fingerprint`). Output: `(completion, reason, action, notes)`. Rule order (first match wins), all derived from D-183/D-184:

1. Scan status not `downloadable`/`expired` -> not an in-scope order (informational; never reaches this function).
2. **No published delivery** = the order owns no tables, or none of its tables has a marker: reason/action from the latest `run_orders` row (mapping in Pattern 6); a ledger `published`-type last run with no tables is `ledger_published_tables_missing`.
3. **Published** (every owned table has a marker): in table order, the first failing check names the reason, but all tables are reported: some table has no marker -> `no_publication_marker`; table absent in `vicmap` -> `table_missing`; `live_oid != marker_oid` -> `table_replaced_since_publication`; reader login failed -> `reader_login_failed`; `failure = select_denied/table_missing/query_failed` -> `select_denied`/`table_missing`/`reader_query_failed`; `write_denied is False` -> `write_not_denied`; estimate state `mismatch` -> `row_estimate_mismatch`. Otherwise `complete`.
4. Notes on a complete order: `newer_delivery_not_loaded` when `selected_fingerprint` (= `evidence.fingerprint(row.selected_message.graph_message_id, n)`, the same expression the batch uses at batch.py:710) differs from `last_published.message_fingerprint`; `delivery_comparison_unavailable` when either is `None`; `estimate_unavailable` per table. Notes never change a `complete` verdict (D-183, reversible predicate).
5. Exit code: 0 iff there is at least one in-scope order and every in-scope order is `complete`; else 1. Zero in-scope orders is **not** complete (an empty or mis-pointed inbox must not read as success) [ASSUMED: planner may choose otherwise].

### Anti-Patterns to Avoid
- **Reusing `audit.read_order_audit`/`show_audit` plumbing for counts:** exact `count(*)`; the module's own comment says the planner's estimate "is off by hundreds of rows" (audit.py:1462-1469 area), which is exactly why the tolerance exists.
- **Trusting the ledger for readability:** `outcomes`/`run_orders` saying `published` is never sufficient (RPT-04 criterion 2); the verdict must use the reader proof.
- **Importing a driver name into `completion.py`/`check_baseline.py`:** fails `DriverImportPolicyTest` for `completion.py` (substring grep over `vicmap_acquire/*.py`).
- **Calling `production_runtime`/`_RunLocks`:** takes the file lock and the DB lock; a check run would block (or be blocked by) the batch.
- **`print(` in the CLI:** all output goes through `render_success`/`render_failure` (`show_audit` has a source-scan test forbidding `print(`, `open(`, `INSERT`, `write_transaction`, `record_`, `acquire_batch_lock`, `acquire_run_lock`; mirror it for `check_baseline.py`).

## Don't Hand-Roll

| Problem | Don't Build | Use Instead | Why |
|---------|-------------|-------------|-----|
| Inbox scan + classification | A second scan/classifier | `run_baseline.scan_inventory` | D-182; one source of truth for `downloadable`/`expired` |
| Read-only audit snapshot | Raw connections | `audit.read_transaction` | Sets read-only + repeatable read; driver text never leaks (`ReadFailed`) |
| Reader login | A new connect routine | `publish._connect_as_reader` | Real login, timeouts, closed `ReaderRoleUnavailable` |
| Spatial probe SQL | A new envelope | Same SQL as publish.py:1376-1385 | Victoria WGS84 extent transformed to `target_srid`; the projection's own bounds are wrong (Pitfall 3 in publish.py) |
| Report write | Plain `open().write` | `report.py` temp-file + fsync + `os.link`/`os.replace` idiom | Atomic, ASCII-only, no partial files |
| Output | `print` / ad-hoc JSON | `SuccessEvent`/`SafeFailure` + `render_*` | Closed vocabulary, redaction (RPT-03, PROHIB-38) |
| Fingerprints | Own hashing | `evidence.fingerprint(value, n)` | Same value the ledger stores (16 hex chars on the dev DB) |
| Row-count | `count(*)` | `pg_class.reltuples` vs `staging_validation.row_count` | D-184 |

**Key insight:** this phase adds no mechanism; it composes existing read paths. Every place it is tempted to write new SQL outside `audit.py`/`publish.py`, or to trust a ledger value, is a defect.

## Runtime State Inventory

Not a rename/refactor/migration phase. Omitted. (The phase writes no audit rows, no table, no config key; the only new on-disk artefacts are `reports/<ts>/inventory.json` and `completion.json`, which are git-ignored by `.gitignore` `reports/`.)

## Common Pitfalls

### Pitfall 1: `verify_reader_access` per order looks sufficient and is not
**What goes wrong:** Calling it with an order's tables proves one table's readability and one table's write denial; the other tables of a multi-table order (FN31CO 22, S57L1Q 12, AOO7CK 11, 2LOGVX 9 on the dev copy) are never read, so an ungranted table passes as "complete".
**Why:** It was built to prove "this promotion's grant worked" (one probe), not per-table readability.
**Avoid:** Add `verify_reader_tables` (Pattern 3). **Warning sign:** a test where one of two tables lacks the reader grant still yields `complete`.

### Pitfall 2: Exact counts via the existing audit view
**What goes wrong:** `read_order_audit` runs `count(*)` per owned table (2.99 s on the largest dev table; the work server is remote). Routine check becomes minutes and hits `statement_timeout` risk.
**Avoid:** New `read_completion_audit` with no counting.

### Pitfall 3: Driver-name substring in a new module
**What goes wrong:** `DriverImportPolicyTest` (tests/test_staging.py:726-737) fails on any `vicmap_acquire/*.py` other than `{"staging.py", "publish.py", "audit.py"}` [VERIFIED: tests/test_staging.py:724 `_DRIVER_EXEMPT_MODULES = frozenset({"staging.py", "publish.py", "audit.py"})`] containing `psycopg`, `psycopg2`, `sqlalchemy`, `asyncpg` or `pg8000`, comments and docstrings included.
**Avoid:** keep `completion.py`/`report.py` free of those words; type the injected seams with `object`/Protocols and say "the database driver" in prose.

### Pitfall 4: A previous-run state reported as the cause for a published order
**What goes wrong:** The latest `run_orders` row can be `failed`, `waiting_for_zip` or `held_for_review` for a **newer** delivery while the older delivery's tables are live and fine. Using the last-run status first would call a perfectly published order incomplete.
**Avoid:** D-183 precedence: published-and-readable wins; show `last_run` and the `newer_delivery_not_loaded` note only as information (Pattern 7). Dev copy: the latest `run_orders` row for all 28 orders is `skipped_published:already_published`.

### Pitfall 5: Adopted tables and orders with no marker
**What goes wrong:** An adopted table (`order_layers.source = 'adoption'`) has **no marker** by design (D-88 no backfill, D-128). `vmadd_address`/OK0VUZ was adopted and then republished fresh under the adopted owner (D-129), so it has a marker on the work server; the dev copy has 0 adoption rows. An adoption-only table (no marker) must read as `no_publication_marker`, not complete, per D-183's literal "has a publication marker for this order" [ASSUMED: this interpretation; flag to operator if the work server still has such a table].
**Avoid:** never fall back to `adoptions.row_count` for a loaded count; no marker means not complete.

### Pitfall 6: A completion-only report directory hides the latest inventory
**What goes wrong:** `adoption.read_inventory_statuses` takes the **greatest** report directory name and reads its `inventory.json` (adoption.py:316-353); a newer `reports/<ts>/` that holds only `completion.json` makes `adopt_tables.py` silently lose its inventory annotation (annotation-only, returns `None`). The batch avoids this by writing `batch.json` beside `inventory.json` (report.py:25-27 comment).
**Avoid:** have `check_baseline` write `inventory.json` (via `write_inventory_report`, which already creates the directory) and then `completion.json` beside it. [ASSUMED: D-185 names only `completion.json`; the extra file is a safe superset. Planner to confirm.]

### Pitfall 7: Mid-check batch start (TOCTOU)
**What goes wrong:** Lock free at the first probe, batch starts, check reports half-published state as final.
**Avoid:** second probe after the reader proof (Pattern 5); refuse, discard, no report.

### Pitfall 8: Vacuous success
**What goes wrong:** A scan that returns zero downloadable/expired orders (wrong folder, filter drift) would be "all complete", exit 0.
**Avoid:** require at least one in-scope order for `complete` (Pattern 7 item 5); also test `order_count == complete + incomplete`.

### Pitfall 9: Reader session read-only breaks the write-denial proof
**What goes wrong:** Setting `default_transaction_read_only` on the reader connection can turn the expected `InsufficientPrivilege` into a read-only-transaction error, so a writable reader could look "denied".
**Avoid:** reuse `_connect_as_reader` (read-write session), run the zero-row INSERT, always roll back.

### Pitfall 10: Per-table SQL error aborts the transaction
**What goes wrong:** After the first denied/missing table, the reader's open transaction is aborted and every later table reports `query_failed`.
**Avoid:** `connection.rollback()` after each caught `psycopg.Error`; test a three-table fixture with the middle one ungranted.

### Pitfall 11: Informational orders and unscanned audit orders
Orders with `no_ready_notification`/`order_issue` and untrusted-sender references are listed, never counted (D-182); they are never probed even if they own tables. Orders present in the audit but absent from the scan are neither in scope nor listed (not mentioned by D-182); note the count in the report if cheap.

### Pitfall 12: Non-spatial-only and multi-layer orders
Eight of the 78 dev tables have no `geom` column (non-spatial). They get `SELECT * LIMIT n` only; `spatial = False`, `spatial_row_count = None`. A `geom` table whose GiST probe returns 0 rows is **recorded, not failed**, matching `verify_reader_access` (which records the count and does not fail on 0); on the dev copy all 70 spatial tables returned rows.

## Code Examples

### Passive batch-lock probe (verified live with a test key)
```python
# audit.py -- loader read-only transaction; pg_locks is not MVCC
_LOCK_VISIBLE_SQL = (
    "SELECT EXISTS (SELECT 1 FROM pg_locks WHERE locktype = 'advisory' "
    "AND classid = %s::integer::oid AND objid = %s::integer::oid "
    "AND objsubid = 2 AND granted)"
)

def read_batch_lock_held(cursor, *, key=BATCH_LOCK_KEY) -> bool:
    classid, objid = _require_lock_key(key)
    cursor.execute(_LOCK_VISIBLE_SQL, (classid, objid))
    row = cursor.fetchone()
    return row is not None and row[0] is True
```

### Newest marker + loaded count, one statement per table (shape; no count(*))
```sql
SELECT p.run_ts, p.table_oid, v.row_count
FROM vicmap_audit.publication p
LEFT JOIN vicmap_audit.staging_validation v
  ON v.run_ts = p.run_ts AND v.manifest_digest = p.manifest_digest
 AND v.target_table = p.target_table
WHERE p.target_table = %s
ORDER BY p.published_at DESC, p.recorded_at DESC, p.run_ts DESC
LIMIT 1
```

### Estimate state (pure, integer arithmetic)
```python
ROW_ESTIMATE_TOLERANCE_PERCENT = 5

def estimate_state(reltuples, loaded) -> str:   # 'matched' | 'mismatch' | 'unavailable'
    if reltuples is None or reltuples < 0 or loaded is None:
        return "unavailable"
    return "matched" if abs(round(reltuples) - loaded) * 100 <= ROW_ESTIMATE_TOLERANCE_PERCENT * loaded else "mismatch"
```

## State of the Art

| Old Approach | Current Approach | When Changed | Impact |
|--------------|------------------|--------------|--------|
| Reader proof of one table per order (`verify_reader_access`, 09-11 fix) | Per-table proof with named failures | This phase | Needed for D-184 "each owned table" |
| Exact counts in `show_audit.py` for operator-vs-QGIS comparison | `reltuples` estimate for the routine completion check | This phase | Seconds vs minutes; tolerance bridges sampling noise |
| `reltuples = 0` for never-analysed tables | `reltuples = -1` meaning unknown | PostgreSQL 14 | "Unavailable" state is real; treat as not-a-failure per D-184 [CITED: postgresql.org/docs/17/catalog-pg-class.html] |

## Assumptions Log

| # | Claim | Section | Risk if Wrong |
|---|-------|---------|---------------|
| A1 | 5% relative tolerance with no absolute floor is right | Pattern 4 | Too tight: false "not complete" on the work server (tunable constant); too loose: hides a half-load (unlikely at 5%) |
| A2 | Work-server `reltuples` behaviour matches the dev copy (never measured) | Pattern 4 | First live run reports `row_estimate_mismatch` spuriously; adjust constant |
| A3 | Per-table write-denied probe (not once per check) is wanted | Pattern 3 | None functionally; slightly more statements |
| A4 | `live_oid != marker_oid` should make an order not complete (`table_replaced_since_publication`) | Pattern 7 | Extra strictness beyond D-183's text; planner may demote to a note |
| A5 | Adoption-only table without a marker is not complete | Pitfall 5 | If the work server has one, the operator sees an incomplete order that is arguably published |
| A6 | Also writing `inventory.json` beside `completion.json` is acceptable | Pitfall 6 | Minor deviation from D-185's single-file wording |
| A7 | Zero in-scope orders is not "complete" | Pattern 7 | Exit code differs from a literal reading of D-185 in an empty-inbox case |
| A8 | New action names `rerun_batch`, `check_reader_access`, `investigate_published_tables` | Pattern 6 | Naming only; must be pinned in tests |
| A9 | Privilege-vs-read-only error ordering varies by PostgreSQL version | Pattern 3 / Pitfall 9 | Only matters if someone makes the reader session read-only |
| A10 | ANALYZE reads a 30,000-row sample at `default_statistics_target = 100` | Pattern 4 | Explanation only; the measured numbers stand regardless |

## Open Questions

1. **Work-server statistics.**
   - Known: dev copy max 0.68% deviation, none `-1`.
   - Unclear: the work server's autovacuum configuration and analyse timing.
   - Recommendation: ship 5% as a constant; the first operator run against `vicmap.local.toml` is the confirmation (live proof item).
2. **Order-level reason granularity for multi-table failures.** One reason is shown per order (first failing check in table order); per-table detail is in `completion.json`. Recommend keeping it, to hold the closed vocabulary small.
3. **Identity event.** Emitting `database_identity` makes dev-vs-work-server runs self-describing but needs a `StagingPolicy`. Recommend including it (cheap, read-only, already validated).
4. **Lock probe through `check_alive`-style API.** Not needed; a boolean read suffices.

## Environment Availability

| Dependency | Required By | Available | Version | Fallback |
|------------|------------|-----------|---------|----------|
| Python | all | yes | 3.14.7 | none needed |
| psycopg | tests (live) / runtime | yes | 3.3.4 | live tests skip without it |
| PostgreSQL dev DB (127.0.0.1 via `VICMAP_TEST_POSTGRES_DSN`, loader role) | live tests, smoke run | yes | 17.5 | live tests skip when DSN unset |
| Superuser DSN (`VICMAP_TEST_POSTGRES_SUPERUSER_DSN`) | live fixtures (create schema/role) | yes (env set) | -- | skip |
| `VICMAP_DB_PASSWORD`, `VICMAP_READER_PASSWORD` | runtime / smoke | yes (env set; values never printed) | -- | `config_invalid` |
| Microsoft Graph credential | real scan only (operator) | operator-supplied, read-only but tenant-wide | -- | tests inject a fake `graph_factory`; research never calls it |

**Missing dependencies with no fallback:** none for planning/testing. A real end-to-end run needs the operator's Graph credential.

## Validation Architecture

### Test Framework
| Property | Value |
|----------|-------|
| Framework | `unittest` (stdlib), Python 3.14.7 |
| Config file | none (`tests/__init__.py` only); discovery `-s tests -p 'test_*.py'` |
| Quick run command | `python -m unittest tests.test_completion tests.test_completion_differential tests.test_evidence tests.test_show_audit` |
| Full suite command | `python -m unittest discover -s tests -p 'test_*.py'` (1880 OK at end of Phase 9; ~110 s) |
| Never | `nix develop` in any form |

### Phase Requirements -> Test Map
| Req ID | Behavior | Test Type | Automated Command | File Exists? |
|--------|----------|-----------|-------------------|-------------|
| RPT-04 / SC1 | Per-order status states "published or not" for every in-scope order | unit + differential | `python -m unittest tests.test_completion tests.test_completion_differential` | Wave 0 |
| RPT-04 / SC2 | A table is "readable" only from a reader-login proof; ledger `published` alone is not complete | live (`livetest_*` schema + reader role) + unit with fake proof | `python -m unittest tests.test_completion_live` | Wave 0 |
| RPT-04 / SC2 | Per-table: select ok / denied / missing, spatial probe, write denied, `write_not_denied` surfaced | live | same | Wave 0 |
| RPT-04 / SC2 | Estimate matched / mismatch / unavailable boundaries (5%, `-1`, `None`, 0 loaded) | pure + differential | `tests.test_completion_differential` | Wave 0 |
| RPT-04 / SC3 | Not-complete orders named with reason and action (waiting zip, collision w/ table+owner, failed, held, disk, never processed, ledger-published-missing) | unit + differential | `tests.test_completion` | Wave 0 |
| D-182 | Informational orders listed, never counted; scan failure aborts before any DB read | unit (fake scan) | `tests.test_completion` | Wave 0 |
| D-183 | Newer delivery -> still complete with note; no delivery -> not complete | unit + differential | same | Wave 0 |
| D-185 | Exit 0 iff all in-scope complete (and >=1); 1 otherwise; check-could-not-run -> 1 | unit (CLI with fakes) | `tests.test_completion` | Wave 0 |
| D-185 / RPT-03 | stdout/stderr closed vocabulary only; no password, host, path, URL, message id; `completion.json` ASCII, validated | unit (canary strings, as `ShowAuditCliTest._main`) | `tests.test_completion` | Wave 0 |
| D-181 | Read-only: no write path in source; audit table row counts and `vicmap` table list unchanged around a live run | source scan + live | `tests.test_completion`, `tests.test_completion_live` | Wave 0 |
| Concurrency | `batch_lock_held` when the advisory lock is visible (before scan and after proof); pid-scoped key != `BATCH_LOCK_KEY` | live | `tests.test_completion_live` | Wave 0 |
| Vocabulary | 24 stages / 93 reasons in all five pin classes; new closed sets literal-pinned; event values never equal stage values | unit | `python -m unittest tests.test_evidence` | exists; edit |
| Driver policy | no driver-name substring in new `vicmap_acquire` modules | unit | `python -m unittest tests.test_staging.DriverImportPolicyTest` | exists |

### Differential oracle (mandatory for the decision logic)
The verdict function (`decide_order`), `estimate_state`, the reason->action mapping and the exit-code rule need an oracle in `tests/test_completion_differential.py` following `tests/test_batch_differential.py` exactly: a header stating the independence property; oracle functions (`_oracle_*`) re-derived from D-183/D-184/D-185 text with their **own** literal string tables, never importing the module's enums/sets/helpers (enforce with an `ast`-based `ImportIndependenceTest` listing the only allowed imports: the functions under test and data types); structured enumeration of the full input product (scan status x per-table {marker present/absent, oid match/mismatch, exists, select ok/denied/missing/query_failed, spatial y/n, write denied/not, estimate matched/mismatch/-1/None, loaded None} x last_run statuses/reasons x delivery fingerprints equal/different/None x reader login ok/failed) plus a seeded fuzz (`SEED`, `CASE_COUNT`); every `_run_*` helper takes the callable under test as a parameter so a scratch script can run weakened mutants (D-148). Disagreement accounting: **leak** (code says complete / exit 0 where the oracle says not) must be 0; **strand** (code says incomplete where the oracle says complete) bounded by `STRAND_BASELINE = 0`. Mutants to run in a scratch script: ignore marker; ignore reader failure; ignore `write_denied is False`; `<` instead of `<=` at the 5% boundary; treat `-1` as mismatch or as matched; count informational orders; let a newer delivery make an order incomplete; let `last_run = failed` override a readable published order; accept zero in-scope orders as complete; skip the oid comparison; ignore `reader_login_failed`.

A second, **independent live oracle** for "readable": on a `livetest_*` schema with a reader role (reuse `_LivePublishMixin`, `_open_superuser`, `_superuser_loader_policy`, `_create_point_table`, `_register_fixture_cleanup` from `tests/test_publish.py`; fixtures like `LiveReaderVerificationTest._mixed_fixture`, test_publish.py:3558-3700), compare the login-based `verify_reader_tables` verdict per table against the catalogue: superuser `has_table_privilege(reader, table, 'SELECT')` and `has_table_privilege(reader, table, 'INSERT')`, and for loaded count a superuser exact `count(*)` on the small test table vs `read_completion_audit.loaded_row_count`. Cases: granted spatial, granted non-spatial, ungranted (the "published but not readable" negative from CONTEXT, in a scratch schema, never real data), dropped, reader with INSERT granted (must report `write_not_denied`), middle-table-ungranted (aborted-transaction pitfall), and a reader whose login fails (wrong password).

### Sampling Rate
- **Per task commit:** the quick run command above (sub-second; live tests skip without DSNs).
- **Per wave merge:** full suite.
- **Phase gate:** full suite green (expect 1880 + new tests, no `skipped`/`FAILED` when the live DSNs are set) before `/gsd-verify-work`; operator live proof: `check_baseline.py --config vicmap.dev.toml` should report all 28 in-scope orders complete, 7 informational, exit 0 (CONTEXT specifics); optionally against `vicmap.local.toml`.

### Wave 0 Gaps
- [ ] `tests/test_completion.py` -- pure verdicts, orchestration with fake seams, CLI (exit codes, canary redaction, source has no write path, no `print(`)
- [ ] `tests/test_completion_differential.py` -- independent oracle + `ImportIndependenceTest` + mutant hooks
- [ ] `tests/test_completion_live.py` -- live fixtures and lock test (pid-scoped keys/schemas/roles, rolled back or dropped in cleanup)
- [ ] Edit `tests/test_evidence.py`: five pin classes 92 -> 93, new Phase 10 class (reason, events, closed-set literals)
- [ ] Framework install: none

## Security Domain

`security_enforcement` is not set to `false` in `.planning/config.json`, so it applies.

### Applicable ASVS Categories

| ASVS Category | Applies | Standard Control |
|---------------|---------|-----------------|
| V2 Authentication | yes | Two secrets only from env (`VICMAP_DB_PASSWORD`, `VICMAP_READER_PASSWORD`), never argv/config; missing -> `config_invalid` before any connection |
| V3 Session Management | no | No sessions beyond short-lived DB connections, always closed |
| V4 Access Control | yes | The check's purpose is to prove least privilege: reader has SELECT only and cannot write; loader audit grants are SELECT/INSERT only; the check itself uses `read_transaction` and never writes |
| V5 Input Validation | yes | Order IDs, table names validated by `evidence._require_*`; identifiers composed only with `sql.Identifier`; closed sets for status/reason/action |
| V6 Cryptography | no | No new crypto; fingerprints reuse `evidence.fingerprint` |
| V7 Logging / error handling | yes | Redacted closed-vocabulary output only (RPT-03/PROHIB-38); driver text discarded; no secret, host (except the existing identity event), path, URL or message id |
| V12 Files | yes | Report written atomically under the git-ignored `reports/` with fixed names; ASCII-only refusal |

### Known Threat Patterns

| Pattern | STRIDE | Standard Mitigation |
|---------|--------|---------------------|
| False "complete" (ledger trusted, reader proof skipped or swallowed) | Spoofing / Repudiation | Reader-login proof per table; differential oracle with leak = 0; mutants |
| Writable reader reported as complete | Elevation of privilege | Per-table zero-row INSERT; `write_denied is False` -> `write_not_denied`, exit 1 |
| Credential/URL leak in output | Information disclosure | Closed events only; canary-string tests on stdout, stderr and `completion.json` |
| SQL injection via table/order names from the audit | Tampering | `sql.Identifier` + validators; names come from a CHECK-constrained column |
| Check blocks or is confused by a running batch | Denial of service | Passive `pg_locks` probe, no lock taken; refuse with `batch_lock_held` |
| Check mutates data | Tampering | `read_transaction` (read-only), source-scan test, live before/after row-count equality |
| Long statements on the remote DB | Denial of service | Existing statement/lock timeouts in the policy; no `count(*)` |

## Sources

### Primary (HIGH confidence)
- Repository code read this session: run_baseline.py:78-109, 267-277; vicmap_acquire/batch.py:1564-1620, 1758-1985, 1997-2300; audit.py:311-335, 468-526, 690-1025, 1086-1260, 1262-1406; publish.py:112-127, 181-201, 440-465, 1233-1440; evidence.py:60-220, 560-720, 884-1010, 1384-1500, 1749-1821; report.py:1-60, 285-420, 640-909; inventory.py:72-210; batch_plan.py:37-80, 288-364; staging.py:44, 379-410, 507-560, 1026-1126; adoption.py:316-353; db/provision_vicmap_loader.sql:58-94; db/provision_vicmap_audit_v2.sql:36-170; show_audit.py (whole); tests/test_evidence.py (pins), test_staging.py:714-737, test_audit.py:1994-2063, test_batch_live.py, test_batch_differential.py:1-120, test_publish.py:3548-3740, test_show_audit.py:573-650, 816-841.
- Local dev DB (127.0.0.1, PostgreSQL 17.5), read-only queries and a reader-login probe this session (marker/validation joins, reltuples distribution, per-table reader probe timing, `pg_locks` visibility with a test key, exact `count(*)` timing).
- [PostgreSQL 17 docs: pg_class](https://www.postgresql.org/docs/17/catalog-pg-class.html) -- `reltuples` semantics and `-1`.
- [PostgreSQL 17 docs: pg_locks](https://www.postgresql.org/docs/17/view-pg-locks.html) -- two-int advisory lock representation (`classid`, `objid`, `objsubid = 2`).

### Secondary (MEDIUM confidence)
- 09-CONTEXT.md D-158..D-180 and 09-11-SUMMARY.md (read this session) for batch semantics and the reader-proof fix.

### Tertiary (LOW confidence)
- None used as authority. ANALYZE sampling rule and read-only/privilege error ordering are tagged `[ASSUMED]` above.

## Metadata

**Confidence breakdown:**
- Standard stack: HIGH -- no new dependencies; versions read from the live environment.
- Architecture: HIGH -- every seam was opened and read; the two new SQL shapes were run against the dev copy.
- Tolerance: MEDIUM -- measured on 78 real tables locally; work server unmeasured.
- Pitfalls: HIGH -- each is tied to a read file/line or a measured value.

**Research date:** 2026-11-27
**Valid until:** 2026-12-27 (stable code; revisit only if Phase 9 files change before planning)
