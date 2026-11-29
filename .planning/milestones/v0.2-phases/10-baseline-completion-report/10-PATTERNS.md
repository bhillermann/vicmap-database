# Phase 10: Baseline Completion Report - Pattern Map

**Mapped:** 2026-11-27
**Files analyzed:** 11 (4 new source, 4 modified source, 3 new tests, plus test_evidence edits)
**Analogs found:** 11 / 11
All analog paths verified git-tracked (`git ls-files`); none are gitignored mirrors.

## File Classification

| New/Modified File | Role | Data Flow | Closest Analog | Match |
|---|---|---|---|---|
| `check_baseline.py` (new) | CLI | request-response, read-only | `show_audit.py` (+ `run_baseline.py` main) | exact |
| `vicmap_acquire/completion.py` (new) | service + pure decision fn | transform + read-only DB | `vicmap_acquire/batch_plan.py` (`decide_action`) + `audit.read_order_audit` | role-match |
| `vicmap_acquire/audit.py` (edit) | model/reader | CRUD read | `read_order_audit` / `_table_view` (audit.py:840-970) | exact |
| `vicmap_acquire/publish.py` (edit) | service | read via reader login | `verify_reader_access` (publish.py:1296-1440) | exact |
| `vicmap_acquire/evidence.py` (edit) | vocabulary/validator | event | `audit_order_shown`/`audit_table_shown` (evidence.py:1499-1578), `BATCH_LOCK_HELD` (601) | exact |
| `vicmap_acquire/report.py` (edit) | utility | file-I/O | `write_batch_report` (report.py:866-908), `write_inventory_report` (317-) | exact |
| `tests/test_completion.py` (new) | test | CLI + unit, no DB | `tests/test_show_audit.py` `ShowAuditCliTest` (573-) | exact |
| `tests/test_completion_differential.py` (new) | test | oracle | `tests/test_batch_differential.py` | exact |
| `tests/test_completion_live.py` (new) | test | live DB, rolled back | `tests/test_show_audit.py` `_LiveAuditMixin` (58-155) + `tests/test_batch_live.py` | exact |
| `tests/test_evidence.py` (edit) | test | vocabulary pins | `Phase09VocabularyTest` (test_evidence.py:~2790-2850, 3174+) | exact |

## Pattern Assignments

### `check_baseline.py` (CLI, request-response)

**Analog:** `/home/brendon/Development/vicmap-database/show_audit.py`

**Imports/reason lookup** (show_audit.py:25-50): `argparse, os, Mapping, Path`; `import read_mailbox`; `from vicmap_acquire import audit, evidence, staging`; `ReasonCode, SafeFailure, SuccessEvent, render_failure, render_success`.
```python
_REASON_BY_CODE = {reason.value: reason for reason in ReasonCode}
def _reason_for(code: str) -> ReasonCode:
    return _REASON_BY_CODE.get(code, ReasonCode.INTERNAL_FAILURE)
def _render_failure_safely(event: SafeFailure) -> None:
    try: render_failure(event)
    except (KeyboardInterrupt, SystemExit): raise
    except Exception: pass
```

**Password + policy construction** (show_audit.py:126-142):
```python
run_config = read_mailbox.load_database_config(args.config)
password = environ.get(staging.PASSWORD_ENV_VAR)
if not password:
    raise read_mailbox.AcquisitionFailure("config_invalid")
policy = audit.AuditPolicy(host=run_config.host, port=run_config.port, dbname=run_config.dbname,
    user=run_config.user, publish_schema=run_config.publish_schema,
    connect_timeout_seconds=..., statement_timeout_seconds=..., lock_timeout_seconds=...)
```
Also require the reader password up front as `batch.production_runtime` does (batch.py:2025-2033): `environ.get(publish.READER_PASSWORD_ENV_VAR)` ("VICMAP_READER_PASSWORD"); either missing -> `AcquisitionFailure("config_invalid")`. Build `publish.PublishPolicy(**connection, staging_schema=, publish_schema=, target_srid=, reader_user=, **timeouts)` as batch.py:2063-2070.

**Core: build all events first, render after** (show_audit.py:143-156): `with audit.read_transaction(policy, password) as cursor:` ... build events list ... then `render_success(event)` loop outside the with.

**main signature + exit-code skeleton** (show_audit.py:119-168): `main(argv=None, *, environ=None) -> int`; excepts in order `read_mailbox.AcquisitionFailure` -> `_render_failure_safely(error.failure)` return 1; `audit.AuditFailure` -> `SafeFailure(_reason_for(error.code))` return 1; re-raise `KeyboardInterrupt/SystemExit`; bare `Exception` -> `INTERNAL_FAILURE`, 1. Add test-injection kwargs like run_baseline.main (run_baseline.py:167-173): `graph_factory`, `clock`, plus reader-verify/probe hooks.

**Scan failure handling (D-182/D-102)** (run_baseline.py:248-282): `load_inventory_config(args.config)`; call `run_baseline.scan_inventory(config, environ, graph_factory=, clock=)` (run_baseline.py:78-109); catch `GraphFailure` -> `_render_failure_safely(AcquisitionFailure(error.code).failure)`; `InventoryReportWriteFailed` -> report-write reason (new `completion_report_write_failed`, D-190).

**Entry:** `if __name__ == "__main__": raise SystemExit(main())`.

Exit rule (D-185/D-189): 0 only if >=1 in-scope order and all complete; else 1.

---

### `vicmap_acquire/completion.py` (pure decision + orchestration)

**Analog 1 (pure decision, keyword-only args, first-match-wins, `type(x) is Enum` guards):** `/home/brendon/Development/vicmap-database/vicmap_acquire/batch_plan.py:288-363`
```python
def decide_action(row: OrderInventory, *, fp_selected, local, published, recognisable) -> Decision:
    status = row.status
    if type(status) is OrderStatus and status is OrderStatus.ORDER_ISSUE:
        return Decision(PlannedAction.NOT_PROCESSED, PlanReason.ORDER_ISSUE)
    ...
    if (type(status) is not OrderStatus or status not in (OrderStatus.DOWNLOADABLE, OrderStatus.EXPIRED) ...):
        return Decision(PlannedAction.HOLD_FOR_REVIEW, ...)
```
Frozen dataclass result + `str, Enum` vocab classes (batch_plan.py:37-79: `OrderRunStatus` values `published, recognised, skipped_published, failed, skipped_disk_space, waiting_for_zip, held_for_review, not_processed`). Reuse those run statuses for the "why not complete" mapping; scope test is `OrderStatus.DOWNLOADABLE/EXPIRED` (inventory.py). Strict-type helpers `_is_count` (batch_plan.py:82-83: rejects bool). Use integer arithmetic for the D-186 5% tolerance.

**Analog 2 (loader-side reads, one snapshot):** `audit.read_order_audit` (audit.py:921-970) gives `OrderAuditView(order_id, last_run, last_published, tables)` with `TableAuditView`; `read_owned_tables` (audit.py:816), `read_run_orders` (690), `read_last_published` (774), `read_publication_markers` (1008). Note `_table_view` (audit.py:892-918) does an exact `_COUNT_SQL` count - do NOT reuse for the 16.8M-row tables; add a new reader (below).

**Lock probe:** batch lock key `audit.BATCH_LOCK_KEY = (0x564D4150, 1)` (audit.py:1265). Passive probe = `SELECT 1 FROM pg_locks WHERE locktype='advisory' AND classid=%s AND objid=%s AND granted` inside `audit.read_transaction`; run before scan and after reader proof (D-190). Refuse with `RunFailure(ReasonCode.BATCH_LOCK_HELD)` pattern (batch.py:1952-1962) / `ReasonCode.BATCH_LOCK_HELD`.

**Orchestration shape:** collect all facts (scan result, per-order audit facts, reader proof results) in an impure shell, then call the pure `decide_complete(...)`. Pure function must not import DB code.

---

### `vicmap_acquire/audit.py` (add read helpers)

**Analog:** `read_order_audit` / `_table_view` / `_OWNED_ROWS_SQL` (audit.py:862-970). Copy: SQL constants at module top, `sql.SQL(...).format(table=_table(...))`, `staging._identifier(publish_schema)` validation, `evidence._require_*` validators, tuple-of-frozen-dataclass returns, `cursor` as first positional arg, keyword-only rest, docstring ends "Read only."
```python
_REGCLASS_SQL = "SELECT to_regclass(quote_ident(%s) || '.' || quote_ident(%s))"
_NEWEST_MARKER_SQL = "SELECT max(published_at) FROM {table} WHERE target_table = %s"
```
New helpers expected: newest marker OID per table (`audit.publication.table_oid`) vs live `pg_class.oid` (D-187); loaded row_count from `vicmap_audit.staging_validation.row_count` joined to newest marker (D-186); passive `pg_locks` probe. All execute only inside `read_transaction` (audit.py:1232-1238; read-only, repeatable-read; driver errors -> `ReadFailed`).

---

### `vicmap_acquire/publish.py` (add reader readability proof)

**Analog:** `verify_reader_access` (publish.py:1296-1440) with `_connect_as_reader` (1230-1263) and `_GEOMETRY_TABLES_SQL` (1275-1280) and `_spatial_probe_target`.

Copy: fail-closed on empty password (`ReaderRoleUnavailable`) / empty tables (`ReaderVerificationFailed`); `connection = _connect_as_reader(policy, reader_password)` in `try/finally: connection.rollback(); connection.close()`; any query exception -> `ReaderVerificationFailed() from None` (driver text discarded).
Per-table probe SQL (extend, do not edit the existing function):
```python
sql.SQL("SELECT * FROM {table} LIMIT 10").format(table=sql.Identifier(policy.publish_schema, target))
sql.SQL("SELECT gid FROM {table} WHERE geom && ST_Transform(ST_MakeEnvelope(140.96, -39.2, 150.04, -33.98, 4326), %s) LIMIT 10")  # params (policy.target_srid,)
```
Estimate: `SELECT c.reltuples::bigint, c.oid FROM pg_class c JOIN pg_namespace n ... WHERE n.nspname=%s AND c.relname=%s` (reader can see pg_class). No `count(*)`.
Write-denial re-confirm (publish.py:1409-1430): zero-row `INSERT INTO {table} SELECT * FROM {table} WHERE false`; `pg_errors.InsufficientPrivilege` -> rollback, denied; `IntegrityError` or success -> `ReaderWriteNotDenied()` (never a pass). Per-table failures must map to "published but not readable", not abort the whole check, except `ReaderWriteNotDenied` (security critical).

---

### `vicmap_acquire/evidence.py` (vocabulary)

**Analog:** `audit_order_shown` (evidence.py:1499-1546), `audit_table_shown` (1548-1578), registry entries `ReasonCode.X: (Stage.Y, "hint_text")` (e.g. 601-604 BATCH_LOCK_HELD, 473-476 INVENTORY_REPORT_WRITE_FAILED), enum member line (e.g. 179, 208). Copy:
```python
@classmethod
def audit_table_shown(cls, *, order_id, target_table, ...) -> "SuccessEvent":
    return cls({"event": "audit_table_shown", "order_id": _require_order_id(order_id),
        "target_table": _require_target_table(target_table),
        "source": _require_closed(source, _OWNERSHIP_SOURCES, "source"),
        "row_count": NOT_APPLICABLE if row_count is None else _require_count(row_count), ...})
```
Closed sets are module `frozenset`s (`_BATCH_ORDER_STATUSES` :669, `_ARTIFACT_ORIGINS` :709); validate with `_require_closed(value, SET, name)`; counts with `_require_count` (rejects bool/negative). Render: `render_success` JSON sort_keys (1805-1813). Add: `completion_order_checked`/`completion_table_checked`/`completion_finished` events, `completion_report_write_failed` reason (+Stage and hint), new operator actions `rerun_batch`, `check_reader_access`, `investigate_published_tables`. Reuse existing `batch_lock_held`.

---

### `vicmap_acquire/report.py` (add completion report writer)

**Analog:** `write_batch_report` (report.py:866-908) and `write_inventory_report` (317-). Copy exactly: `json.dumps(report, sort_keys=True, separators=(",", ":"), ensure_ascii=False)`; `if not canonical.isascii(): raise ValueError`; `NamedTemporaryFile(mode="w", encoding="utf-8", dir=report_directory, prefix=".completion.", suffix=".json.tmp", delete=False)`; write + flush + `os.fsync`; `os.link(temp, report_path)` as the single commit (never overwrites); `_fsync_directory` (291-314); `finally` unlink temp; `except Exception: raise InventoryReportWriteFailed() from None`. Add `COMPLETION_REPORT_FILENAME = "completion.json"` next to `REPORT_FILENAME`/`BATCH_REPORT_FILENAME` (report.py:23,27). Directory: create `reports/<ts>/` via `write_inventory_report(config.report_root, assemble_inventory_report(result, fingerprint_hex_chars=...), reference_time=result.reference_time)` so `inventory.json` lands alongside (D-188; run_baseline.py:125-131). Operator actions row shape: `{"action": ..., "order_id": ...}` as `_batch_operator_actions` (report.py:651-695; `COLLISION_ACTION` :422; `inventory.OperatorAction.SUPPLY_ZIP.value`).

---

### `tests/test_completion.py` (unit + CLI, no DB)

**Analog:** `/home/brendon/Development/vicmap-database/tests/test_show_audit.py`
- `_scratch_config` (174-187): copy `vicmap.toml` into tmpdir with canary host (`CANARY_HOST`); `test.addCleanup(shutil.rmtree, ...)`.
- `_run_main` / `_lines` (190-198): redirect stdout/stderr, call `main(argv, environ=environ)`, parse JSON lines.
- `ShowAuditCliTest.setUp` (573-604): patch `audit.read_transaction` with a `@contextlib.contextmanager` fake yielding a sentinel cursor; patch `psycopg.connect` with `side_effect=AssertionError("no connection in CLI tests")`.
- `_main` (606-614): assert no secret (PASSWORD, CANARY_HOST, config path, SHA, "://") appears in stdout/stderr. `_failure` (616-620): exactly one stderr line with keys `{"event","stage","reason","hint"}`.
Add tests for: both passwords required, scan failure -> exit 1 before any DB read, lock held -> `batch_lock_held`, zero in-scope -> exit 1, completion.json ASCII/keys, no write statements issued.

### `tests/test_completion_differential.py`

**Analog:** `/home/brendon/Development/vicmap-database/tests/test_batch_differential.py`
- Module docstring (1-50): state the oracle independence property, leak vs strand accounting (leak = code says complete where oracle says not; must be zero; strand bounded by a `STRAND_BASELINE`).
- Independent `_oracle_*` functions written from CONTEXT text with own literal string tables (line 140 `_oracle_decide`); `_run_*_cases(cases, fn_under_test)` helpers taking the callable as a parameter so mutants can be run (215-258).
- Structured enumeration + seeded fuzz (`_structured_cases` 600, `_fuzz_*` 654-715, `random.Random(seed)`), `_DisagreementAssertions` mixin (860), `DecisionOracleTest` (866-890).
- `ImportIndependenceTest` (1128-1160): `ast.parse(Path(__file__).read_text())`, assert only `_ALLOWED_*_IMPORTS` come from `vicmap_acquire.completion` and forbidden helper names do not.
- Test inputs built with data-type constructors only (`_row`, `_local` at 554-600); judge enums by `type(x) is` + `.value`.

### `tests/test_completion_live.py`

**Analogs:** `tests/test_show_audit.py:58-155` (`_LiveAuditMixin`) and `tests/test_batch_live.py:1-70`.
- Header docstring convention: runs inside one superuser transaction always rolled back; pid-scoped `livetest_*` names; `vicmap.*` never touched; skip, never fail, without psycopg or DSNs.
- `_DSN_ENV_VAR="VICMAP_TEST_POSTGRES_DSN"`, `_SUPERUSER_DSN_ENV_VAR="VICMAP_TEST_POSTGRES_SUPERUSER_DSN"`; `_require_live` -> `skipTest` (67-77); `_open_superuser(autocommit=False)` with `addCleanup(connection.close)` (79-92); `_provisioned_transaction` runs `db/provision_vicmap_audit_v2.sql` then `addCleanup(connection.rollback)` (94-103); helpers `_create_schema_and_table`, `_own` (INSERT into `vicmap_audit.order_layers`), `_mark` (INSERT into `vicmap_audit.publication`, uses `table_oid` -> needed for D-187) (105-147); `_read_only_as_loader` (`SET ROLE vicmap_loader`; `SET transaction_read_only = on`) (149-155).
- Order IDs: `LIV001` pattern, proven absent from real audit tables first. Live lock tests must use pid-derived keys, never `audit.BATCH_LOCK_KEY` (test_batch_live.py:3-9, key asserted unequal).
- Negative check (CONTEXT specifics): revoke/drop one scratch table inside the rolled-back transaction, expect "published but not readable". Reader-role login cannot be rolled back; use a `livetest_*` reader role created in the transaction as in test_publish.py:3080-3124 (`livetest_p1rdr_{pid}`, `_require_livetest_target` guard at 2754-2760).

### `tests/test_evidence.py` (edits)

**Analog:** `Phase09VocabularyTest` (test_evidence.py ~2790-2850): `NEW_REASONS` dict `{reason: (stage, hint)}` of literals from CONTEXT (not read from module), `NEW_EVENTS` tuple, `_rendered` helper, "there are exactly N new reasons" count test, per-event `*_keys` exact-dict tests (3174+), `*_refuses_bad_values` subTest loops (bool, negative, wrong type, bad shape), `batch_lock_held` stage mapping at line 328 table. Add `Phase10VocabularyTest` the same way, and update any global reason/event count pins in the same commit.

## Shared Patterns

### Redacted closed-vocabulary output
**Source:** `evidence.py` `SuccessEvent`/`SafeFailure`, `render_success`/`render_failure` (1805-1821). stdout = success events only; stderr = failure events only; no DSN/password/host/path/URL/message-id ever printed (PROHIB-38). Build-and-validate every event before printing any.

### Read-only DB access
**Source:** `audit.read_transaction` (audit.py:1233-1238; sets `default_transaction_read_only = on`, repeatable read, `ReadFailed` on driver error). Reader login: `publish._connect_as_reader` (never `SET ROLE`).

### Exit codes / failure mapping
**Source:** show_audit.py:157-168 and run_baseline.py:267-282 (ordered except chain; internal_failure fallback; re-raise KeyboardInterrupt/SystemExit).

### Atomic ASCII report write
**Source:** report.py:866-908 (temp file, fsync, `os.link`, `InventoryReportWriteFailed`).

### Test hygiene
Never `nix develop`; live tests only against 127.0.0.1 via `VICMAP_TEST_POSTGRES_DSN`; `livetest_*` pid-scoped names; run `python -m unittest discover -s tests -p 'test_*.py'`.

## No Analog Found

| File/Concern | Reason |
|---|---|
| Passive `pg_locks` advisory-lock probe | Existing code only acquires the lock (`audit.acquire_batch_lock`, `_RunLocks`); no passive read. Use research notes; pg_locks `classid/objid` match `BATCH_LOCK_KEY`. |
| `reltuples` estimate vs loaded count (5% integer tolerance) | No existing estimate-based check; all current counts are exact `_COUNT_SQL`. Follow D-186 and RESEARCH.md. |
| Per-table multi-probe reader proof returning per-table results | `verify_reader_access` returns one aggregate `ReaderVerification` and raises on first failure; new per-table result type needed. |

## Metadata

**Analog search scope:** repo root CLIs, `vicmap_acquire/`, `tests/`
**Files read:** show_audit.py, run_baseline.py, batch_plan.py (partial), audit.py (partial), publish.py (1226-1440), evidence.py (partial), report.py (partial), batch.py (1930-2100), tests (partial)
**Pattern extraction date:** 2026-11-27
