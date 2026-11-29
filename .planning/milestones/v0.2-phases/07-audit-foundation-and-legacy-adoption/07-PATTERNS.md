# Phase 7: Audit Foundation and Legacy Adoption - Pattern Map

**Mapped:** 2026-11-05
**Files analyzed:** 14 (new/modified)
**Analogs found:** 14 / 14 (all analogs are git-tracked source; no `capabilities/` mirror in this repo)

Primary design skeletons (DDL, `decide_ownership`, `claim_targets`, adoption transaction, TTY refusal) are already in `07-RESEARCH.md` (Pattern 1/2, Q4, Q6). This file maps each to the real analog code so the planner copies structure, not prose.

## File Classification

| New/Modified File | Role | Data Flow | Closest Analog | Match |
|---|---|---|---|---|
| `db/provision_vicmap_audit_v2.sql` | migration (by-hand DDL) | batch | `db/provision_vicmap_loader.sql` :52-94, :110-141 | exact |
| `vicmap_acquire/audit.py` | service (psycopg boundary) | CRUD (append-only) | `vicmap_acquire/publish.py` :277-372, :475-535, :894-941 | role-match |
| `vicmap_acquire/adoption.py` | utility (pure, driver-free) | transform | `vicmap_acquire/publish.py` `classify_layer`/`order_verdict` :538-590 (pure table) + `manifest.read_manifest` | role-match |
| `adopt_tables.py` | CLI (interactive) | request-response | `publish_order.py` (CLI shell) + `run_baseline.py:121-174` (injectable `main`) | role-match |
| `vicmap_acquire/publish.py` (mod) | service | CRUD (txn) | itself, `_promote_in_transaction` :944-991 | exact |
| `vicmap_acquire/evidence.py` (mod) | config (closed vocab) | n/a | itself, `_FAILURE_POLICY` :166+, `SafeFailure` :1045-1085 | exact |
| `publish_order.py` (mod) | CLI | request-response | itself :222-229 | exact |
| `tests/test_audit.py` | test | CRUD / pure table | `tests/test_publish.py` `_FakeCursor` :79-137, `LayerClassificationTableTest` | exact |
| `tests/test_audit_provision.py` | test (text + live rollback) | batch | `tests/test_staging.py` `ProvisionScriptTest` :319-441 | exact |
| `tests/test_adoption.py` (+differential) | test | transform | `tests/test_origin_differential.py`, `tests/test_expiry_differential.py` | role-match |
| `tests/test_adopt_tables.py` | test | request-response | `tests/test_run_baseline.py` | role-match |
| `tests/test_publish.py` (mod) | test | CRUD | itself :68-76, :2197+, :2485-2494, :3257-3377 | exact |
| `tests/test_staging.py` (mod) | test | n/a | itself :717 | exact |
| `tests/test_evidence.py` (mod) | test | n/a | itself :1826, :1915, ~:250-307 | exact |

## Pattern Assignments

### `db/provision_vicmap_audit_v2.sql` (migration, batch)

**Analog:** `db/provision_vicmap_loader.sql`

**Header and usage style** (lines 1-14): comment block stating "run once, by hand, by a superuser; no code path executes this". Copy the tone; add the precondition (database `vicmap` exists and v1 ran in it, backlog 999.2).

**Table + grant pattern** (lines 83-94):
```sql
CREATE TABLE IF NOT EXISTS vicmap_audit.publication (
    run_ts text NOT NULL,
    manifest_digest text NOT NULL,
    target_table text NOT NULL,
    table_oid oid NOT NULL,
    ...
    PRIMARY KEY (run_ts, manifest_digest, target_table)
);
GRANT SELECT, INSERT ON vicmap_audit.publication TO vicmap_loader;
```
One `GRANT SELECT, INSERT ON <table> TO vicmap_loader;` per table (the v1 grant regexes at tests/test_staging.py:341-356 scan the whole text, comments included, so avoid the words update/delete near "grant" in v2 comments, or tests must strip `--` lines).

**Verification block** (lines 110-141): commented `-- SELECT has_table_privilege(...)` / `-- expect: true|false` pairs. Replicate for six tables x {SELECT,INSERT true; UPDATE,DELETE false}, plus `to_regclass` non-null and `has_schema_privilege('vicmap_reader','vicmap_audit','USAGE')` false.

**Deviation from analog:** keep v2 pure SQL (no psql `\` meta-commands) so a live test can `cursor.execute` it in a rolled-back transaction (RESEARCH Pitfall 8). Use the full DDL in RESEARCH Q6 (lines 461-537), including the `DO $guard$` block.

---

### `vicmap_acquire/audit.py` (service, append-only CRUD, psycopg boundary)

**Analog:** `vicmap_acquire/publish.py`

**Imports pattern** (publish.py:70-87):
```python
from __future__ import annotations
import psycopg
from psycopg import sql
from psycopg import errors as pg_errors
from vicmap_acquire import download, evidence, staging
```
audit.py must NOT import publish.py (circular). It owns `OwnershipRefused`; publish.py maps it.

**Closed failure class pattern** (publish.py:277-294):
```python
class PublishFailure(RuntimeError):
    code = "pub_promotion_failed"
    def __init__(self) -> None:
        super().__init__(self.code)
```
Define `AuditFailure(RuntimeError)` the same way (code-only `str()`), with subclasses for connect/read/record failures reusing `db_audit_read_failed`, `db_audit_privilege_denied`, `db_audit_record_failed`, `db_connection_failed`. `OwnershipRefused` carries `decision`, `target_table`, `owner_order_id` attributes (values are validated scalars, no driver text).

**Connection pattern** (publish.py:475-517, `_connect_for_audit_read`): connect, two `SET statement_timeout/lock_timeout` via `sql.Literal(seconds*1000)`, `SET default_transaction_read_only = on`, repeatable read; map any exception to a closed failure with `from None`. Use this for `--list` (read-only; structurally cannot write). Use `_connect` (publish.py:375-) shape (no autocommit, timeouts only) for the adoption write txn.

**Catalog identity probe** (publish.py:520-535, `_relation_oid`): reuse the exact `pg_class JOIN pg_namespace` join for the live-OID read.

**Insert pattern, `sql.Identifier` composition** (publish.py:918-941, `_record_publication`):
```python
statement = sql.SQL("INSERT INTO {table} (...) SELECT ... RETURNING published_at"
    ).format(table=sql.Identifier(AUDIT_SCHEMA, PUBLICATION_TABLE))
cursor.execute(statement, (...))
row = cursor.fetchone()
if row is None:
    raise PromotionFailed()
```
Copy for `claim_targets` (`INSERT ... ON CONFLICT (target_table) DO NOTHING RETURNING order_id`) and `adopt_table`. Never f-string SQL. Skeletons: RESEARCH lines 225-259 and Pattern 2.

**Constants:** import/define `AUDIT_SCHEMA`; define `ORDER_LAYERS_TABLE`, `ADOPTIONS_TABLE` locally (check where `AUDIT_SCHEMA` lives in publish.py/staging.py before duplicating; prefer importing from `staging`).

---

### `vicmap_acquire/adoption.py` (utility, pure transform, no driver)

**Analog:** `publish.classify_layer` / `order_verdict` (publish.py:538-590): keyword-only args, pure, table-driven, exhaustively unit-tested. `suggest_owner(...)` takes live facts as arguments (sequence name, exact count, staging_validation rows) so it stays driver-free.

**Reading manifests:** use `vicmap_acquire.manifest.read_manifest(run_directory)` and `manifest_digest(run_directory)` (as `publish_order.py:144-145` does); never raw `json.load` (digest verification first). Run-dir discovery: iterate `run_root/<ORDER>/<run_ts>/` like `publish_order._most_recent_run_directory` (:69-88: `iterdir()`, `sorted(... key=name)`, OSError -> closed failure).

**Validation:** reuse `evidence._require_order_id` / `_require_target_table` (do not add regexes). Report dir regex: `evidence._REPORT_DIRECTORY_NAME`.

**Hazard:** file must not contain the substring `psycopg` anywhere, even in comments/docstrings (test_staging.py:719-730).

---

### `adopt_tables.py` (CLI, interactive request-response)

**Analog 1 (shell + secrets + error ladder):** `publish_order.py`

**Imports/renderer** (lines 37-60, 98-106):
```python
import argparse, os
from pathlib import Path
import read_mailbox
from vicmap_acquire import publish, staging
from vicmap_acquire.evidence import (ProgressEvent, ReasonCode, SafeFailure, SuccessEvent,
    render_failure, render_progress, render_success)
...
def render_event(event: object) -> None:
    if isinstance(event, SuccessEvent): render_success(event)
    elif isinstance(event, ProgressEvent): render_progress(event)
    elif isinstance(event, SafeFailure): render_failure(event)
    else: render_failure(SafeFailure(ReasonCode.INTERNAL_FAILURE))
```
**Config + secret** (lines 110-141): `read_mailbox.load_database_config(args.config)`, password only from `os.environ.get(staging.PASSWORD_ENV_VAR)`, missing -> `AcquisitionFailure("config_invalid")`; build `publish.PublishPolicy(...)` from run_config fields (reuse for `audit.connect`).

**Error ladder** (lines 206-239): each `except` renders a `SafeFailure` inside a nested `try/except (KeyboardInterrupt, SystemExit): raise / except Exception: pass`, returns 1; final catch-all -> `INTERNAL_FAILURE`; return 0 on success.

**Analog 2 (injectable main for tests):** `run_baseline.py:121-174`: `main(argv=None, *, graph_factory=..., clock=..., environ=None)`, argparse `--config` default `Path("vicmap.toml")`, refuse-before-any-IO guard at :139-143 (`if not args.inventory_only: ... return 1`). Mirror with `main(argv=None, *, environ=None, stdin=None, stdout=None, audit_module=audit)`; the TTY refusal (`not args.list and not (stdin.isatty() and stdout.isatty())` -> `ADOPT_NOT_INTERACTIVE`, return 1 before any connection) follows the same "refuse first" idiom. Skeleton in RESEARCH Q4 (lines 440-449).

Prompt grammar: explicit word `accept` required; EOF/Enter/garbage never accepts. Prompt before opening the write transaction (Pitfall 5).

---

### `vicmap_acquire/publish.py` (modify: guard in shared promote path)

**Insertion point** (publish.py:963-966):
```python
with connection.cursor() as cursor:
    cursor.execute("SELECT version()")
    (server_version,) = cursor.fetchone()
    # <-- NEW: audit.claim_targets(cursor, order_id=manifest.order_id, run_ts=run_timestamp,
    #          manifest_digest=manifest_digest, publish_schema=policy.publish_schema,
    #          target_tables=tuple(l.target_table for l in manifest.layers))
    for layer in manifest.layers:
```
**Except ladder** (lines 984-989): add `except audit.OwnershipRefused as refusal: connection.rollback(); raise _publish_refusal(refusal) from None` BEFORE `except Exception -> PromotionFailed`. `except PublishFailure: rollback; raise` stays.

**New failure subclasses** (copy shape of `PublicationAmbiguous`, :318-325): `TargetUnowned` (`code = "pub_target_unowned"`), `TargetOwnedByOtherOrder` (`code = "pub_target_owned_by_other_order"`), each also holding `target_table`, `owner_order_id`. Do NOT raise `PromotionFailed` from any new function (AST raiser set pinned at tests/test_publish.py:1403-1405). New code must not reference `PUBLICATION_TABLE` with `"INSERT INTO"` (AST test :1227-1250). The owner INSERT lives only in audit.py.

**Precheck:** extend the single `has_table_privilege(current_user, %s, 'INSERT')` statement at publish.py:~680-688 to also require `to_regclass('vicmap_audit.order_layers') IS NOT NULL` and SELECT+INSERT on it, as one statement (tests at test_publish.py:1293-1296, 1325-1328 expect exactly one such statement).

---

### `vicmap_acquire/evidence.py` (modify: closed vocabulary)

**Reason policy entry pattern** (evidence.py:401-404):
```python
ReasonCode.PUB_GENERATION_AMBIGUOUS: (
    Stage.DB_PUBLISH,
    "inspect_vicmap_and_vicmap_audit_then_stage_a_fresh_run",
),
```
Add the enum members (near :149-158) and `_FAILURE_POLICY` entries for `pub_target_unowned`, `pub_target_owned_by_other_order` (DB_PUBLISH), `adopt_not_interactive` (CONFIGURATION), `adopt_target_changed` (DB_AUDIT); hints `^[a-z0-9_]+$`. No new Stage.

**SafeFailure optional fields** (evidence.py:1045-1085): add `target_table` (via `_require_target_table`) and `owner_order_id` (via `_require_order_id`), emitted only when not None, following the `staging_table` block at :1076-1080. Add a `SuccessEvent` kind (e.g. `table_adopted`) modelled on existing `SuccessEvent.*` constructors (e.g. `inventory_report_written` used at run_baseline.py:156).

---

### `publish_order.py` (modify)

**Catch block** (lines 222-229): pass `target_table=getattr(error, "target_table", None), owner_order_id=getattr(error, "owner_order_id", None)` into `SafeFailure(_reason_for(error.code), order_id=order_id, ...)` so D-125 names both orders.

---

### Tests

**`tests/test_audit.py`:** model on `tests/test_publish.py` `_FakeCursor` (:79-137: `execute` dispatches on substrings, falls through to `self._rows = []`) and the pure-table tests (`LayerClassificationTableTest`). Enumerate `decide_ownership` over the full (live_oid in {None,int}) x (owner in {None, same, other}) space with an independent oracle (project memory: differential oracle). Fake must return `(None, None)` for the state query and a row for the claim; keep new statement substrings distinct from the existing oid dispatch (`"SELECT t.oid FROM pg_class"`).

**`tests/test_audit_provision.py`:** model on `ProvisionScriptTest` (tests/test_staging.py:319-441): read the SQL file text, strip `--` lines, regex-assert per-table `grant select, insert ... to vicmap_loader`, no update/delete/truncate/all, `primary key (target_table)`, six tables, guard present. Add rollback-wrapped live execution twice (superuser DSN) for idempotency.

**Live tests (D-127):** use `_LivePublishMixin` (tests/test_publish.py:2197-2256: `_require_live`, `_policy_from_dsn`, `_superuser_params`, `_open_superuser`; skip, never fail). Target `livetest_*` schemas only, never `vicmap`. Cleanup rows in shared `vicmap_audit.order_layers` by `target_table` via superuser.

**`tests/test_adopt_tables.py`:** model on `tests/test_run_baseline.py` (injected `main` args); `io.StringIO` (isatty False) proves refusal with zero connections; `class _Tty(io.StringIO)` with `isatty() -> True` drives prompts; one skip-if-no-`os.openpty` real-TTY test.

**Existing-test edits (ripple):**
- `tests/test_staging.py:717` -> `frozenset({"staging.py", "publish.py", "audit.py"})` in the same commit as `import psycopg` in audit.py; update docstring (:708-715).
- `tests/test_evidence.py:1826-1827`, `:1915-1916` -> 64 reasons (stages stay 22); extend the `expected` dict (~:250-307); add `Phase07VocabularyTest` mirroring `Phase06VocabularyTest`.
- `tests/test_publish.py:68-76` `_one_layer_manifest` (`SimpleNamespace`) must gain `order_id`; fake cursor gains the ownership statements; live fixtures at :2485-2494 and :2778-2783 must seed an `order_layers` row for their pre-created prior table; `_provision_order_fixture` (:3369-3377) must grant SELECT, INSERT on `order_layers`; `_ensure_audit_table`/`_register_fixture_cleanup` (:2279, :2313) must handle the new table.
- `tests/test_publish_order.py` fakes (`_FakeManifest` :83) likely need `order_id`.
- Add an explicit sibling to `PublicationMarkerProvenanceTest` (tests/test_publish.py:1199-1250): `INSERT INTO ... order_layers` appears only in audit.py's `claim_targets`/`adopt_table`; nothing outside audit.py inserts into `adoptions`.

## Shared Patterns

### Closed, driver-text-free failures
**Source:** `vicmap_acquire/publish.py:277-294`, `evidence.py:1045-1085`. **Apply to:** audit.py, adopt_tables.py, publish.py. `str(err) == err.code`; `raise ... from None`; every code registered in `ReasonCode` (enforced by `ClosedFailureVocabularyTest`, tests/test_publish.py:529-536).

### SQL composition
**Source:** `publish.py:918-941`. `sql.SQL(...).format(table=sql.Identifier(schema, table))` plus bind parameters; never f-strings.

### Transaction discipline
**Source:** `publish.py:984-991`: `commit()` once on success; `rollback()` on any exception; `finally: connection.close()`. Ownership claim joins the same transaction as DDL and `_record_publication` so rollback un-claims.

### Secrets
**Source:** `publish_order.py:116-120`: password only from `os.environ[staging.PASSWORD_ENV_VAR]`; absent -> `config_invalid` before any connection.

### CLI result rendering
**Source:** `publish_order.py:98-106, 206-239`. One durable result plus one event; failures never leak text; nested try to protect rendering faults.

### Driver isolation
**Source:** `tests/test_staging.py:708-730`. Only `staging.py`, `publish.py`, `audit.py` may contain the substring `psycopg` (any form). `adoption.py`, `adopt_tables.py`, `evidence.py` must not.

## No Analog Found

| File/Concern | Reason |
|---|---|
| Interactive prompt loop and real-TTY test | No existing CLI reads stdin; use RESEARCH Q4 shape, and `run_baseline.main` only for the injectable-argument idiom |
| `LOCK TABLE ... IN SHARE MODE` + in-txn OID/count re-check | No existing re-check-under-lock code; follow RESEARCH Pattern 2 |
| Schema digest | New; use RESEARCH line 412 spec, cross-check against server-side value `3b009ac2...87138d2` on the real table only at the operator checkpoint |

## Metadata

**Analog search scope:** repo root CLIs, `vicmap_acquire/`, `db/`, `tests/`.
**Files read:** CONTEXT, RESEARCH, provision_vicmap_loader.sql, publish.py (targeted ranges), publish_order.py, run_baseline.py (ranges), evidence.py (ranges), tests (ranges).
**Extraction date:** 2026-11-05
