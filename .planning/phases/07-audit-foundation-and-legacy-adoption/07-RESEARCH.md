# Phase 7: Audit Foundation and Legacy Adoption - Research

**Researched:** 2026-11-05
**Domain:** PostgreSQL audit schema (append-only), table-ownership registry, interactive adoption CLI, replace guard inside an existing DDL transaction (Python 3.14 / psycopg 3.3.4 / PostGIS)
**Confidence:** HIGH (every load-bearing claim was read in code or measured against the live server this session; the few `[ASSUMED]` items are design choices listed in the Assumptions Log)

<user_constraints>
## User Constraints (from CONTEXT.md)

### Locked Decisions

**Phase aim**
- **D-113:** Phase 7 delivers the audit tables, plus table ownership with operator-confirmed adoption and a replace guard (operator choice over "literal marker for the old run" and "audit tables only").

**Audit schema shape**
- **D-114:** The new DDL lives in a new idempotent `db/provision_vicmap_audit_v2.sql`. The operator runs it once by hand as superuser, following the v0.1 D-59/D-60 pattern. No code path runs DDL.
- **D-115:** The loader gets **SELECT + INSERT only** on every new table. The tables are append-only: a status change is a new row, never an UPDATE. This matches D-70 and the existing grant tests (`tests/test_staging.py:389-441`). It also resolves the research conflict between SUMMARY.md:75 and ARCHITECTURE.md:119 / STACK.md:91 in favour of append-only.
- **D-116:** Keys:
  - `orders` by order ID;
  - `artifacts` by SHA-256;
  - `order_layers` with **UNIQUE(target_table)** naming the single owning order;
  - `messages` by message fingerprint;
  - `outcomes` append-only per (order ID, artifact SHA-256, run), which is OPS-02's completion key.
- **D-117:** Phase 7 creates all five tables plus a psycopg-isolated `vicmap_acquire/audit.py` with read/write functions and tests. Only ownership (`order_layers`) and the adoption record get real rows in Phase 7. Phase 9 fills messages, orders, artifacts and outcomes.

**Adoption action**
- **D-118:** Adoption is an **interactive CLI**, `adopt_tables.py --config vicmap.toml`, run as `vicmap_loader` (no superuser). It finds every published table in `vicmap` that no order owns. For each one it shows: table name; row count; geometry type and SRID; live OID; a suggested owning order. The operator answers accept or reject per table, and can type a different order ID. A **`--list`** dry-run mode prints the unowned tables and writes nothing. Operator rationale: they validate against what they already have loaded in QGIS (approximate row count, table name) rather than extracting packages by hand. New orders never need adopting, because publishing records ownership automatically (D-123).
- **D-119:** The suggested owner comes from the latest inventory report plus the v0.1 run manifests on disk. Table names follow `<gdb_stem>_<layer>` (D-21), so the order can't be inferred from the name alone. The operator can override the suggestion.
- **D-120:** Adoption writes an `order_layers` ownership row plus an adoption audit row (timestamp, verified OID, row count, schema digest of columns, geometry type and SRID) in **one transaction**. It writes **no publication marker**, so v0.1 D-88 stands: no provenance is asserted for a run that can't be proven. Re-running the dead old v0.1 run stays fail-closed (UNPROVEN). A fresh publish works.
- **D-121:** The pre-write re-check runs inside the write transaction. The table's live OID and row count must equal what the operator was shown. If either changed, nothing is written for that table and a clear "changed since shown" outcome is reported.
- **D-122:** Scope is one table per accept, with no wildcards. A table that already has an owner is not offered. A rejected table stays unowned, so publishes into it keep failing closed (ADOPT-02).

**Replace guard**
- **D-123:** Publishing **refuses** (fail closed, with a new closed-vocabulary reason code such as `pub_target_unowned`) when the target table already exists live and no order owns it. If this order already owns it, publish proceeds. A table that doesn't exist yet may be published: the first publish creates it and records this order as owner **in the same promotion transaction**, alongside the D-81 marker.
- **D-124:** The guard lives in the **shared promote path**, so it covers both v0.1's `publish_order.py` and Phase 9's batch. This **amends Phase 6 D-99** ("the four v0.1 CLIs stay unchanged") for `publish_order.py` only, deliberately, so the gap doesn't stay open for single-order runs. The v0.1 AST test enforcing that `_record_publication` is the only INSERT into `publication` stays valid. Ownership is a different table; any test-scope amendment must be explicit.
- **D-125:** A target table owned by a **different** order hard-stops that order before any DDL, naming both orders (BATCH-04's rule, brought forward to Phase 7).

**Rollout and proof**
- **D-126:** The operator runs `provision_vicmap_audit_v2.sql` as superuser at a **blocking checkpoint**, using printed psql verification queries (D-60 pattern).
- **D-127:** Live tests use the existing test-DSN mixins (`_LivePostgresMixin`, `_LivePublishMixin`; skip, never fail, when the DSN is absent). They must show: a fresh publish into an unowned live table fails closed; after adoption, the owning order publishes; a different order is hard-stopped naming both orders; a brand-new table publishes and records its owner.
- **D-128:** The real adoption of `vicmap.vmadd_address` happens at a **blocking checkpoint**. The operator runs `adopt_tables.py --list`, then `adopt_tables.py`, and compares against QGIS.
- **D-129:** Proof that the OK0VUZ publish now works after adoption is a fresh OK0VUZ stage + publish against the real database that succeeds and records OK0VUZ as owner. It runs **only if the operator chooses** at that checkpoint, because it replaces the live 4.2M-row table.

### Claude's Discretion
- Exact table and column names for the five audit tables, and the schema-digest algorithm.
- The exact new reason-code names and stages, within the closed-vocabulary conventions of `vicmap_acquire/evidence.py`.
- How `adopt_tables.py` reads interactive input (stdin prompt shape), as long as `--list` writes nothing, and a non-interactive invocation without a TTY refuses rather than auto-accepting.

### Deferred Ideas (OUT OF SCOPE)
- Populating messages and orders from the Phase 6 inventory: Phase 9.
- Operator-resolved orders (backlog 999.3) and Safe Links unwrapping (backlog 999.4).
- Making `db/provision_vicmap_loader.sql` create or check the `vicmap` database (backlog 999.2).
- RPT-01b/RPT-02b report columns (layers, target tables, load status, last-published delivery, collisions): Phase 9.
</user_constraints>

<phase_requirements>
## Phase Requirements

| ID | Description (current wording in REQUIREMENTS.md:44-45) | Research Support |
|----|-------------|------------------|
| ADOPT-01 | "The existing `vicmap.vmadd_address` gains a publication provenance record only after its live state is independently verified, so `OK0VUZ`'s newer delivery publishes instead of failing closed as UNPROVEN" | Premise is wrong (see Summary). Corrected wording proposed below. Mechanism: interactive `adopt_tables.py` + in-transaction OID/row-count re-check (Q2), owner row + adoption row in one transaction (DDL sketch, Q6). |
| ADOPT-02 | "Adoption is an explicit per-table operator action; any other published table without a marker continues to fail closed" | Replace guard in the shared promote path (Q1) is what actually enforces "continues to fail closed"; rejected/unadopted tables keep refusing as `pub_target_unowned`. |

### Proposed corrected wording (IDs and phase mapping unchanged)

**ADOPT-01 (proposed):** The existing `vicmap.vmadd_address`, and any other published table that no order owns, gains an owning order and an adoption audit record only after the operator confirms its live state (table OID, exact row count, geometry type, SRID) interactively and that OID and row count are re-checked inside the write transaction. Adoption writes no publication marker, so provenance is never asserted for a run that cannot be proven.

**ADOPT-02 (proposed):** Adoption is an explicit, interactive, per-table operator action. Publishing refuses to replace any live table that no order owns, and hard-stops (naming both orders) when a different order owns it; a table that does not yet exist publishes and records its owning order in the same transaction.

**Roadmap Phase 7 Goal (proposed):** "Durable Postgres audit infrastructure (messages, orders, artifacts, order_layers, outcomes, extending `vicmap_audit`) exists, every published table has exactly one owning order, and the legacy `vicmap.vmadd_address` is adopted into it by an operator-confirmed action, so publishing can never silently replace a table no order owns." Same edit for the Phase list line at ROADMAP.md:27 (drop "so `OK0VUZ` can publish again").

**Roadmap Phase 7 Success Criteria (proposed replacement for ROADMAP.md:72-74):**
1. `vicmap.vmadd_address` receives an owning order and an adoption record only after the operator has confirmed its live facts (OID, exact row count, geometry type, SRID) and those were re-checked inside the write transaction; no publication marker is written and no provenance is synthesised.
2. Publishing into a live table that no order owns fails closed with a stated reason; after adoption the owning order publishes; a different order is hard-stopped before any DDL naming both orders; a brand-new table publishes and records its owner in the same transaction as the publication marker.
3. Adoption is an explicit interactive action scoped to one table per confirmation; a non-interactive invocation refuses; `--list` writes nothing; a rejected table stays unowned and keeps failing closed.
4. The audit tables (messages, orders, artifacts, order_layers, outcomes, adoptions) exist via one idempotent by-hand script and the loader holds SELECT+INSERT only on each. (Optional, operator's choice per D-129: a fresh OK0VUZ stage+publish succeeds and records OK0VUZ as owner.)

BATCH-04 stays mapped to Phase 9 (batch-level collision handling); Phase 7 delivers its shared-path hard-stop (D-125). Add that note beside the traceability row.
</phase_requirements>

## Summary

The corrected premise in CONTEXT.md is confirmed in code: `classify_layer` returns `STAGED` whenever the run's staging table exists and no marker exists for that run, and `order_verdict` maps all-STAGED to `PROMOTE`; `UNPROVEN` needs "staging absent and no marker". [VERIFIED: vicmap_acquire/publish.py:556-562, 581-582] The live DB confirms the legacy state: `vicmap_audit.publication` has **0 rows**, `vicmap_audit.staging_validation` has 2, and `vicmap.vmadd_address` (OID 1560522, loader-owned) exists. [VERIFIED: live psql against the configured dev DSN, PG 17.5] That DSN targets the **real** `vicmap` database that holds the real 4,222,035-row table, so every automated live test must stay on throwaway `livetest_*`/`research07_*` schemas and nothing in this phase may touch `vicmap.vmadd_address` outside the two blocking operator checkpoints.

Four research findings change how the plan should be written. (1) **D-119's data source is weaker than assumed:** every `target_tables` value in the newest inventory report is the literal `not_yet_known` (RPT-01b/02b are deferred to Phase 9), so the report cannot map a table to an order. The mapping must come from `runs/<ORDER>/<run_ts>/manifest.json` plus the live table's own owned-sequence name, which encodes the creating run's timestamp (`vmadd_address_20260924t083137z_gid_seq`). The inventory report only validates and annotates the suggested order ID. (2) **No `SELECT ... FOR UPDATE` or table lock is needed for the ownership check:** `INSERT ... ON CONFLICT (target_table) DO NOTHING RETURNING` on a SELECT+INSERT-only role blocks the loser until the winner commits and then returns no row (measured). (3) **The guard breaks existing live tests and fakes** that pre-create an unowned prior table and use manifests without `order_id`; this is the largest ripple and must be budgeted as explicit test work. (4) **Exact `count(*)` is affordable** (4,222,035 rows: 4,996 ms cold, 198-262 ms warm) while `reltuples` is stale by 981 rows, so D-121's equality must use `count(*)`.

**Primary recommendation:** Add one pure decision function plus a cursor-level `claim_targets` in the new `vicmap_acquire/audit.py`, call it once per order (all layers, sorted by `target_table`) immediately after `SELECT version()` and before any DDL in `_promote_in_transaction`, map its refusals to two new `PublishFailure` subclasses, and ship `db/provision_vicmap_audit_v2.sql` (six tables, SELECT+INSERT only) before wiring the guard so the operator checkpoint (D-126) precedes any publish that depends on it.

## Architectural Responsibility Map

| Capability | Primary Tier | Secondary Tier | Rationale |
|------------|-------------|----------------|-----------|
| Audit DDL, grants, idempotency | Database (by-hand superuser script) | — | D-114: no code path runs DDL; loader is deliberately weaker than the hand that provisions |
| Append-only enforcement | Database (GRANT SELECT, INSERT only) | audit.py (never issues UPDATE/DELETE) | The grant is the control; code discipline is secondary (D-115) |
| Table-ownership uniqueness / race arbitration | Database (`PRIMARY KEY`/`UNIQUE` on `target_table`) | audit.py `claim_targets` | The unique index serialises concurrent claimers; no app-level lock exists to forget |
| Ownership decision logic | Pure function in audit.py | — | Table-driven, side-effect free, differential-testable like `classify_layer` |
| Replace guard (pre-DDL check + owner write) | publish.py promotion transaction | audit.py (SQL + decision) | Same transaction as DDL and `_record_publication`; shared by `publish_order.py` and Phase 9 (D-124) |
| Adoption write + in-txn re-check | audit.py (psycopg boundary) | adopt_tables.py (orchestration only) | Only modules in the driver allowlist may touch psycopg (DriverImportPolicyTest) |
| Interactive prompting / TTY refusal | adopt_tables.py (CLI) | — | CLI-layer concern; injectable streams keep it testable |
| Owner suggestion (manifests + report + live facts) | Pure module, no driver (`vicmap_acquire/adoption.py`, NEW) | audit.py supplies live facts | Parsing/correlation logic needs an independent differential oracle |
| Closed vocabulary (reasons, hints, stages) | evidence.py | — | Single source of truth for operator-visible failure text |

## Standard Stack

No new dependencies. Everything required is already in the pinned environment.

### Core
| Library | Version | Purpose | Why Standard |
|---------|---------|---------|--------------|
| Python | 3.14.7 | Runtime | Existing environment [VERIFIED: `python3 --version` via the nix env path this session] |
| psycopg | 3.3.4 | DB driver, isolated to allowlisted modules | Existing pin [VERIFIED: `python3 -I -c "import psycopg; print(psycopg.__version__)"` → 3.3.4] |
| PostgreSQL server | 17.5 (dev DSN) | Target DB | [VERIFIED: `select version()` as vicmap_loader] |
| PostGIS | present (`geometry_columns` view readable by loader) | Geometry type/SRID facts | [VERIFIED: live query returned `POINT|7899|2`] |
| unittest | stdlib | Test framework | Existing: 998 tests pass in ~34 s [VERIFIED: `python3 -I -m unittest discover -s tests -t . -q`] |

### Supporting
| Library | Purpose | When to Use |
|---------|---------|-------------|
| `hashlib` (stdlib) | Schema digest (SHA-256) | Adoption record's column digest |
| `pty`/`os.openpty` (stdlib, Unix) | Real-TTY end-to-end test for `adopt_tables.py` | One skip-if-unavailable test only |
| `argparse`, `io` (stdlib) | CLI + injectable streams | `adopt_tables.py` |

### Alternatives Considered
| Instead of | Could Use | Tradeoff |
|------------|-----------|----------|
| `INSERT ... ON CONFLICT DO NOTHING RETURNING` | `SELECT ... FOR UPDATE` on an owner row | No owner row exists yet for a new table, so there is nothing to lock; the unique index already arbitrates (measured, Q1) |
| `LOCK TABLE ... IN SHARE MODE` in adoption | Plain `count(*)` under ACCESS SHARE | SHARE also freezes writers so the equality claim holds until commit; both block DROP/RENAME; SHARE is explicit, costs nothing measurable |
| Exact `count(*)` for display and recheck | `pg_class.reltuples` | reltuples = 4,221,054 vs exact 4,222,035 on the real table; cannot satisfy D-121's equality |

**Installation:** none (`# no new packages`).

**Version verification:** no external packages are installed by this phase; `psycopg 3.3.4` is the existing pin. The research-plan/store seam was not used because no external library documentation was needed (all findings are repo code plus live measurement).

## Package Legitimacy Audit

No external packages are installed or added by this phase.

| Package | Registry | Age | Downloads | Source Repo | Verdict | Disposition |
|---------|----------|-----|-----------|-------------|---------|-------------|
| (none) | — | — | — | — | — | — |

**Packages removed due to [SLOP] verdict:** none
**Packages flagged as suspicious [SUS]:** none

## Architecture Patterns

### System Architecture Diagram

```
                    OPERATOR (by hand, superuser)
                              |
              psql -v ON_ERROR_STOP=1 --single-transaction -f db/provision_vicmap_audit_v2.sql
                              |   (guard: aborts unless vicmap_audit.publication exists in THIS database)
                              v
   +------------------- vicmap_audit (superuser-owned) --------------------+
   | staging_validation  publication   (v0.1, untouched)                   |
   | orders messages artifacts outcomes order_layers adoptions   (v2, NEW) |
   |   loader: SELECT, INSERT only everywhere; reader: nothing             |
   +-----------------------------------------------------------------------+
        ^ owner reads/claims                ^ adoption rows
        |                                   |
 publish_order.py --> publish.promote_or_resume                 adopt_tables.py (as vicmap_loader)
                        |                                         |  --list: read-only conn, writes nothing
        D-68 gate -> classify_publication_state                   |  no TTY and not --list -> refuse
        (PROMOTE only: privilege+table precheck on             list_unowned_tables (read-only)
         publication + order_layers, one statement)                |   catalog: tables in `vicmap` not in order_layers
                        |                                         |   facts: exact count(*), geometry_columns, OID, digest
                        v                                         v
        _promote_in_transaction (ONE txn)                  suggest_owner (pure): manifests + live sequence name
          SELECT version()                                        + newest inventory.json annotation
          claim_targets(all layers, sorted)  <-- NEW        prompt per table (injected streams)
             state SELECT (live OID + owner, one stmt)               |  operator: accept | reject | other order ID
             decide_ownership (pure)                          adopt_table: ONE write txn
             CLAIM_NEW -> INSERT order_layers ON CONFLICT           LOCK TABLE ... IN SHARE MODE
             refusals -> OwnershipRefused                           OID + exact count == shown ? else CHANGED
          for layer: _promote_layer (DDL)                            INSERT order_layers(source='adoption')
                     _record_publication (marker)                    INSERT adoptions
          COMMIT (claim + DDL + marker together)                COMMIT   (NO publication marker, D-120)
```

### Recommended Project Structure
```
db/
├── provision_vicmap_loader.sql        # v0.1, UNCHANGED (its text tests stay valid)
└── provision_vicmap_audit_v2.sql      # NEW: six tables, grants, verification queries
vicmap_acquire/
├── audit.py                           # NEW, psycopg-isolated: policy, connect, decide_ownership,
│                                      #   claim_targets, list_unowned_tables, adopt_table, read helpers
├── adoption.py                        # NEW, driver-free (no "psycopg" substring, even in comments):
│                                      #   suggest_owner, schema_digest, report/manifest scanning
├── publish.py                         # + call claim_targets; + TargetUnowned/TargetOwnedByOtherOrder
└── evidence.py                        # + reason codes, + SafeFailure optional fields
adopt_tables.py                        # NEW CLI (repo root, verb_noun.py convention)
publish_order.py                       # + pass target_table/owner_order_id into SafeFailure
tests/
├── test_audit.py                      # decision table, fake-cursor claim, live claim races
├── test_audit_provision.py            # text-only checks of the v2 script + rollback-wrapped live proof
├── test_adoption.py                   # suggest_owner + schema_digest, plus *_differential oracle
├── test_adopt_tables.py               # CLI: TTY refusal, --list, prompts, pty
└── (edits) test_publish.py, test_evidence.py, test_staging.py
```

### Pattern 1: Claim before DDL, inside the one promotion transaction (answers Q1)

**What:** After `SELECT version()` and before the per-layer DDL loop, run `claim_targets` over **all** layers sorted by `target_table`. Per layer: one statement reads (live OID, owner) so both facts come from one snapshot; a pure `decide_ownership` returns one of four outcomes; only `CLAIM_NEW` writes, via `INSERT ... ON CONFLICT (target_table) DO NOTHING RETURNING`. A conflict (no row returned) means a concurrent claimer won; re-read the owner (the winner's row is committed, because the loser blocked until then) and re-decide.

**Where exactly:** `_promote_in_transaction` currently runs `cursor.execute("SELECT version()")` then loops layers calling `_promote_layer` then `_record_publication` [VERIFIED: vicmap_acquire/publish.py:963-982]. Insert the claim step between the two (after `(server_version,) = cursor.fetchone()`, before `for layer in manifest.layers:`). That keeps the existing assertion "version() is the first promotion action" true (test_publish.py:263-273) and satisfies D-125's "before any DDL" literally for every layer of a multi-layer order (a per-layer check would already have issued DROP/RENAME for layer 1 before refusing at layer 2, merely rolled back).

**Order identity:** `ImportManifest.order_id` exists [VERIFIED: vicmap_acquire/manifest.py:65 `order_id: str`], so the `promote_order`/`promote_or_resume` signatures need no change. The offline fixture `_one_layer_manifest` is a `SimpleNamespace(layers=...)` with no `order_id` [VERIFIED: tests/test_publish.py:68-76] and must gain one.

**Same transaction as the marker:** the claim INSERT, the DDL and `_record_publication` all run on the one cursor and commit at the one `connection.commit()` [VERIFIED: publish.py:983]; any failure takes the existing `except ... connection.rollback()` path [VERIFIED: publish.py:984-989], which also un-claims.

**What UNIQUE(target_table) plus the transaction give (measured, live PG 17.5, scratch schema, loader role via `SET ROLE vicmap_loader`):**
- Two sessions inserting the same `target_table`: the second **blocked while the first was uncommitted** (2.00 s of waiting observed), then after the first committed `ON CONFLICT DO NOTHING RETURNING` returned **no row** and a follow-up `SELECT` in the same READ COMMITTED transaction saw the winner (`AAA111`). If the first rolled back instead, the second inserted successfully. [VERIFIED: live experiment this session]
- Two sessions renaming different staging tables to the same new target: the second **blocked on `ALTER TABLE ... RENAME TO` until the first committed, then raised `UniqueViolation`** (so even without the ownership table a new-table race cannot double-publish; the claim adds attribution and a precise error). [VERIFIED: live experiment this session]
- Therefore **no `SELECT ... FOR UPDATE` and no `LOCK TABLE` is required for the ownership check.** Owner rows are append-only (no UPDATE/DELETE grant), so an owner read cannot be invalidated by a later change; the only race is claim-vs-claim, which the unique index arbitrates.

**Two details that matter:**
1. **Sort claims by `target_table`.** Two multi-layer orders claiming overlapping tables in opposite order would otherwise deadlock on each other's uncommitted unique-index entries (PG would abort one with `deadlock_detected`, surfacing as a vague `pub_promotion_failed`). Sorted order is a consistent lock order. [ASSUMED: reasoning from the measured blocking behaviour; not separately reproduced]
2. **Read live-existence and owner in one statement** (two scalar subqueries). Separate statements under READ COMMITTED could straddle a concurrent commit and mislabel a just-created owned table as "unowned live".

**Example (PROPOSED skeleton; `NEW` names are design choices, existing identifiers are those quoted in this file):**
```python
# vicmap_acquire/audit.py (NEW)  -- the only INSERT INTO order_layers in the package
class OwnershipDecision(str, Enum):
    CLAIM_NEW = "claim_new"                    # no owner, no live table
    OWNED_BY_THIS_ORDER = "owned_by_this"      # proceed, write nothing
    UNOWNED_LIVE = "unowned_live"              # refuse: pub_target_unowned
    OWNED_BY_OTHER_ORDER = "owned_by_other"    # refuse: pub_target_owned_by_other_order

def decide_ownership(*, live_oid: int | None, owner: str | None, order_id: str) -> OwnershipDecision:
    if owner is not None:
        return (OwnershipDecision.OWNED_BY_THIS_ORDER if owner == order_id
                else OwnershipDecision.OWNED_BY_OTHER_ORDER)
    return OwnershipDecision.UNOWNED_LIVE if live_oid is not None else OwnershipDecision.CLAIM_NEW

_STATE_SQL = ("SELECT (SELECT t.oid FROM pg_class t JOIN pg_namespace n ON n.oid = t.relnamespace "
              "WHERE n.nspname = %s AND t.relname = %s), "
              "(SELECT order_id FROM {table} WHERE target_table = %s)")

def claim_targets(cursor, *, order_id, run_ts, manifest_digest, publish_schema, target_tables):
    for target in sorted(target_tables):
        cursor.execute(sql.SQL(_STATE_SQL).format(table=sql.Identifier(AUDIT_SCHEMA, ORDER_LAYERS_TABLE)),
                       (publish_schema, target, target))
        live_oid, owner = cursor.fetchone()
        decision = decide_ownership(live_oid=live_oid, owner=owner, order_id=order_id)
        if decision is OwnershipDecision.CLAIM_NEW:
            cursor.execute(sql.SQL("INSERT INTO {table} (target_table, order_id, source, run_ts, manifest_digest) "
                                   "VALUES (%s, %s, 'publish', %s, %s) "
                                   "ON CONFLICT (target_table) DO NOTHING RETURNING order_id"
                                   ).format(table=sql.Identifier(AUDIT_SCHEMA, ORDER_LAYERS_TABLE)),
                           (target, order_id, run_ts, manifest_digest))
            if cursor.fetchone() is None:            # lost the race; winner's row is committed
                cursor.execute(<owner SELECT>, (target,))
                owner = cursor.fetchone()[0]
                decision = decide_ownership(live_oid=None, owner=owner, order_id=order_id)
        if decision in (OwnershipDecision.UNOWNED_LIVE, OwnershipDecision.OWNED_BY_OTHER_ORDER):
            raise OwnershipRefused(decision, target_table=target, owner_order_id=owner)
```
```python
# publish.py: in _promote_in_transaction, after SELECT version(), before the layer loop
            audit.claim_targets(cursor, order_id=manifest.order_id, run_ts=run_timestamp,
                                manifest_digest=manifest_digest, publish_schema=policy.publish_schema,
                                target_tables=tuple(layer.target_table for layer in manifest.layers))
# and BEFORE the generic `except Exception -> PromotionFailed` add:
    except audit.OwnershipRefused as refusal:
        connection.rollback()
        raise _publish_refusal(refusal) from None    # TargetUnowned / TargetOwnedByOtherOrder
```
`OwnershipRefused` lives in audit.py (it cannot import publish.py: circular). publish.py maps it to two new `PublishFailure` subclasses so `publish_order.py`'s existing `except (publish.PublishFailure, staging.StagingFailure)` catches them unchanged.

**Classification-time precheck (recommended, optional for correctness):** in `classify_publication_state`'s PROMOTE-only block, extend the single `has_table_privilege(current_user, %s, 'INSERT')` statement [VERIFIED: publish.py:680-688] to also require `to_regclass('vicmap_audit.order_layers') IS NOT NULL` and SELECT+INSERT on `order_layers`, as **one statement** so the existing test that expects exactly one statement containing `has_table_privilege` (tests/test_publish.py:1293-1296, 1325-1328) stays true. Reason: an unprovisioned v2 (operator forgot the D-126 checkpoint) would otherwise surface from inside the transaction as a generic `pub_promotion_failed`; as `AuditPrivilegeDenied` (`db_audit_privilege_denied`, existing hint "run_the_documented_provisioning_script_as_superuser") it is actionable. Note `has_table_privilege` on a non-existent table raises `UndefinedTable`, which that block maps to `AuditReadFailed`, hence the `to_regclass` guard.

**Resume path:** `RESUME` never enters the promotion transaction (publish.py:1090-1091), so it neither claims nor checks ownership; ownership was recorded at the first promotion. A pre-guard marker with no owner row (none exist in the dev DB: publication has 0 rows) would resume without an owner; acceptable and worth one sentence in the plan.

### Pattern 2: Adoption transaction with in-transaction re-check (answers Q2 mechanics)

**What:** The operator's accept happens **before** any transaction opens (never hold a lock across a prompt). On accept, one read-write transaction: `LOCK TABLE {vicmap}.{t} IN SHARE MODE` (blocks writers and DROP/RENAME, lets readers continue), then read the live OID **after** the lock, then exact `count(*)`, then compare both to what was shown (also re-derive schema digest, geometry type, SRID). Mismatch or `UndefinedTable` on the lock -> rollback, nothing written, outcome `CHANGED_SINCE_SHOWN`. Match -> `INSERT order_layers (source='adoption') ON CONFLICT (target_table) DO NOTHING RETURNING`; no row -> rollback, outcome `ALREADY_OWNED`; row -> `INSERT adoptions`; commit. No `publication` insert.

**Measured behaviour (scratch schema, loader role as table owner, 2,000,000-row table):** `LOCK ... IN SHARE MODE` + OID read + `count(*)` took 0.039 s; a concurrent `DROP TABLE` and a concurrent `INSERT` both **blocked until the adopting transaction committed** (DROP completed after 3.0 s; the INSERT then failed because the table was gone); and a *new reader* queued behind the pending DROP (a `SELECT` with `lock_timeout='1s'` raised `LockNotAvailable`). [VERIFIED: live experiment this session] Consequence: keep the write transaction short (count only, no prompting inside it), because a queued DROP stalls QGIS readers for as long as the lock is held. On the real table the count is the cost: 198-262 ms warm, ~5.0 s cold (below).

### Pattern 3: Pure classifier + fake-cursor composition + live race test (project's own idiom)

`classify_layer`/`order_verdict` are pure tables tested exhaustively (test_publish.py `LayerClassificationTableTest`/`OrderVerdictTableTest`), then composed against `_FakeConnection`, then proven live. `decide_ownership` should follow exactly that, including an independent-oracle enumeration (Validation Architecture).

### Anti-Patterns to Avoid
- **Per-layer check-then-DDL loop:** issues layer 1's DROP before layer 2 is refused (rolled back, but violates "before any DDL").
- **Checking ownership on a separate connection/snapshot only:** classification-time checks are advisory; the in-transaction check is authoritative.
- **Writing the owner row from `_record_publication`:** it would still satisfy the AST test, but it fuses two concerns, and the claim must precede the DDL while the marker follows it.
- **Referencing `PUBLICATION_TABLE` and containing `"INSERT INTO"` in any new publish.py function:** breaks the AST test at test_publish.py:1227-1250 (only `_record_publication` may).
- **Raising `PromotionFailed` from any new publish.py function:** the AST test pins the raiser set to `{"_connect", "_promote_in_transaction", "_record_publication"}` [VERIFIED: tests/test_publish.py:1403-1405].
- **A `psycopg` token in any new `vicmap_acquire/*.py` other than audit.py** (including docstrings/comments): `DriverImportPolicyTest` is a substring scan.
- **Auto-accept on EOF, empty line, or missing TTY.**

## Don't Hand-Roll

| Problem | Don't Build | Use Instead | Why |
|---------|-------------|-------------|-----|
| Cross-order claim race | In-process lock, advisory lock, retry loop | `PRIMARY KEY (target_table)` + `ON CONFLICT DO NOTHING RETURNING` | Measured: the index blocks and then arbitrates; works on a SELECT+INSERT-only role |
| Existence of live table | Parsing `information_schema` text | `pg_class`/`pg_namespace` join exactly as `_relation_oid` does [VERIFIED: publish.py:520-535] | Already the repo's identity probe (OID semantics match markers) |
| Table OID / identity | Python-side OID caching | Read server-side inside the write transaction after taking the lock | Same principle as D-81's server-side OID capture |
| Identifier composition | f-string SQL | `psycopg.sql.Identifier` / bind parameters | Existing project rule (T-04-05) |
| Failure rendering | Free-text stderr | `evidence.SafeFailure` with closed reason codes | Closed vocabulary is tested exhaustively |
| Manifest reading/verification | `json.load` on `manifest.json` | `manifest.read_manifest` (verifies digest sidecar first) | A tampered manifest must not drive a suggestion; use raw JSON only in the *oracle* |
| Order-ID / table-name validation | New regexes | `evidence._require_order_id` / `_require_target_table` | Single source of truth: `_ORDER_ID = re.compile(r"[A-Za-z0-9]+")`, `_TARGET_TABLE = re.compile(r"[a-z][a-z0-9_]{0,62}")` [VERIFIED: vicmap_acquire/evidence.py:20, 501] |
| Schema-change detection | ad hoc column comparison | One digest (below) stored in the adoption row | Single comparable value, cheap to re-derive |

**Key insight:** the database already provides the two primitives this phase needs (unique-index arbitration and lock-queue blocking). Every bespoke concurrency mechanism would be weaker and harder to test than the measured native behaviour.

## Runtime State Inventory

This phase adds ownership state and changes a shared code path rather than renaming anything, but it interacts with pre-existing runtime state:

| Category | Items Found | Action Required |
|----------|-------------|------------------|
| Stored data | `vicmap.vmadd_address` (OID 1560522, 4,222,035 rows, loader-owned, owned sequence `vmadd_address_20260924t083137z_gid_seq`); `vicmap_audit.publication` = 0 rows; `vicmap_audit.staging_validation` = 2 rows (runs `20260921T060958Z`, `20260924T083137Z`) [VERIFIED: live psql] | No row is written for it until the D-128 operator checkpoint. Never auto-adopt. |
| Live service config | `vicmap_reader` has USAGE on schema `vicmap` and per-table SELECT granted by promotion (D-73) | None for adoption (no DDL, no grants). A D-129 re-publish re-applies the reader grant inside `_promote_layer`. |
| OS-registered state | None (no scheduler/daemon for these CLIs; OPS-05 deferred) | None |
| Secrets/env vars | `VICMAP_DB_PASSWORD` (loader) read from env only [VERIFIED: staging.py:44 `PASSWORD_ENV_VAR = "VICMAP_DB_PASSWORD"`] | `adopt_tables.py` uses the same variable; no new secret, nothing in argv |
| Build artifacts | `runs/OK0VUZ/20260924T083137Z/` (manifest.json, manifest.json.sha256, summary.json) and `artifacts/Order_OK0VUZ.zip` + provenance sidecar on disk; `reports/<UTC>/inventory.json` x10 (gitignored) | Read-only inputs to owner suggestion; never modified |

**Nothing else found:** no stored data keys on a name being changed; ownership keys on `target_table` alone (schema-agnostic) so a changed `publish_schema` would share the namespace (Pitfall 9).

## Common Pitfalls

### Pitfall 1: The guard breaks existing live tests that pre-create an unowned prior table
**What goes wrong:** `LivePromoteOneLayerTest` creates `{pub_schema}.{target}` (`CREATE TABLE {} (gid bigint, note text)`, `'prior-marker'`) "the promotion must replace (D-71)" [VERIFIED: tests/test_publish.py:2485-2494], and the rollback test builds a similar prior table (:2778-2783). With D-123 these now fail closed as `pub_target_unowned`.
**Why:** The tests encode exactly the unowned-replace behaviour D-113 retires.
**How to avoid:** Plan an explicit task: seed an `order_layers` row (as superuser, owner = the manifest's order ID) in those fixtures, add `GRANT SELECT, INSERT ON vicmap_audit.order_layers` to the throwaway-loader fixture (`_provision_order_fixture` grants only `staging_validation` SELECT and `publication` SELECT, INSERT today [VERIFIED: tests/test_publish.py:3369-3377]), and extend `_ensure_audit_table`/`_register_fixture_cleanup` for the new table (delete by target_table, drop only if the test created it).
**Warning signs:** a wave of `pub_target_unowned` or `db_audit_privilege_denied` in live tests right after wiring the guard.

### Pitfall 2: Offline fakes and manifests silently drift
**What goes wrong:** `_FakeCursor.execute` dispatches on substrings and falls through to `self._rows = []` [VERIFIED: tests/test_publish.py:102-129]; `fetchone()` then returns `None`. A new ownership statement unknown to the fake yields `None`, which a naive `live_oid, owner = cursor.fetchone()` turns into a `TypeError`, surfacing as `PromotionFailed` and failing a large number of unrelated tests. `_one_layer_manifest` has no `order_id`.
**How to avoid:** Update the fakes first (new `order_layer_rows`/`owner` fixture; default = "no live, no owner, claim succeeds" returning `(None, None)` for the state query and `("TESTORDER",)` for the claim), give `_one_layer_manifest` an `order_id`, and make dispatch keys for the new statements distinct from existing substrings (`"order_layers"` appears in none of the current keys; the state query contains `pg_class` but not the exact `"SELECT t.oid FROM pg_class"` prefix the oid dispatch uses, so write it so it does not accidentally match that branch).
**Warning signs:** `TypeError: cannot unpack non-iterable NoneType` in many PromotionComposition tests.

### Pitfall 3: Closed-vocabulary totals and the exhaustive expected map are hard-coded
**What goes wrong:** `test_evidence.py` pins `22` stages and `60` reasons in two places [VERIFIED: tests/test_evidence.py:1826-1827 and 1915-1916: `self.assertEqual(22, len(list(evidence.Stage)))` / `self.assertEqual(60, len(list(evidence.ReasonCode)))`], plus a full reason->stage `expected` dict at ~:250-307 that must equal `reason_stage_vocabulary()`, and `test_every_stage_is_reachable_from_at_least_one_reason`. `ClosedFailureVocabularyTest.test_every_publish_failure_code_is_a_registered_reason_code` [VERIFIED: tests/test_publish.py:529-536] forces each new `PublishFailure` subclass code to be a registered `ReasonCode`.
**How to avoid:** Recommend **no new Stage** (reuse `DB_PUBLISH`, `DB_AUDIT`, `CONFIGURATION`), so only the reason total and the expected dict change. Add a `Phase07VocabularyTest` mirroring `Phase06VocabularyTest` and update both `60` assertions together.
**Warning signs:** `AssertionError: 60 != 64` style failures in test_evidence.

### Pitfall 4: DriverImportPolicyTest is a text scan
**What goes wrong:** the test fails if the substring `psycopg` (or `psycopg2`, `sqlalchemy`, `asyncpg`, `pg8000`) appears in **any** `vicmap_acquire/*.py` outside `_DRIVER_EXEMPT_MODULES = frozenset({"staging.py", "publish.py"})` [VERIFIED: tests/test_staging.py:717, 719-730]. A docstring in the new driver-free `adoption.py` saying "never imports psycopg" fails it.
**How to avoid:** change the set to `{"staging.py", "publish.py", "audit.py"}` in the **same commit** that adds `import psycopg` to audit.py (the class docstring already prescribes this), keep `adoption.py` and `adopt_tables.py` free of the token (the CLI is at repo root and outside the glob, but should still not import the driver; it catches `audit.AuditFailure`).

### Pitfall 5: Holding the adoption lock across a prompt, or too long
**What goes wrong:** measured lock-queue behaviour: one pending DROP makes new readers wait. A lock held while waiting for the operator would stall QGIS.
**How to avoid:** prompt first; open the write transaction only after "accept"; keep it to LOCK + OID + count + two INSERTs; rely on the config's `lock_timeout` (30 s in `vicmap.toml`) to bound waits.

### Pitfall 6: The inventory report cannot map a table to an order (D-119 premise)
**What goes wrong:** the newest report (`reports/20261104T020319380902Z/inventory.json`) lists 35 orders; for every order `target_tables`, `layers`, `last_published_delivery`, `load_status` are the literal string `not_yet_known`; top-level `collisions` is also `not_yet_known`. [VERIFIED: parsed with `python3 -I`; `sorted({str(x['target_tables']) for x in d['orders']})` → `['not_yet_known']`]
**How to avoid:** derive the table->order mapping from `runs/*/*/manifest.json` and corroborate with the live table (Q3); use the report only to confirm the order ID is a known inbox order and to display its current status (`OK0VUZ`: `downloadable`, `link_expires_at 2026-11-12T11:09:22.000000+00:00`). Make the report optional: a missing report directory must degrade the suggestion's annotation, never fail adoption.

### Pitfall 7: `CREATE TABLE IF NOT EXISTS` does not evolve tables, and append-only forbids UPDATE
**What goes wrong:** Phase 9 may need a column Phase 7 omitted; the loader has no ALTER and no UPDATE, so a fix needs another superuser run.
**How to avoid:** design columns generously now (nullable extras), keep status changes as new `outcomes` rows, and document that additive changes go into the same v2 file as `ALTER TABLE ... ADD COLUMN IF NOT EXISTS` so one re-run (idempotent) applies them. Flag it as an Open Question for the operator.

### Pitfall 8: v2 script must be runnable by the test fixtures
**What goes wrong:** existing live fixtures execute DDL through psycopg (`_provisioned_publication_ddl()` extracts the CREATE TABLE text from the v1 script [VERIFIED: tests/test_publish.py:2307-2311 usage]). A v2 file that contains psql meta-commands (`\set ON_ERROR_STOP`, `\echo`) cannot be executed by `cursor.execute`.
**How to avoid:** keep v2 **pure SQL** (put `ON_ERROR_STOP`/`--single-transaction` in the printed usage line, not the file), so a live test can execute the whole file as superuser, wrapped in a transaction that it rolls back (DDL is transactional), proving idempotency without mutating the real `vicmap_audit`.

### Pitfall 9: `UNIQUE(target_table)` is schema-agnostic
Ownership keys on the bare table name, while live tests publish into throwaway schemas. Test targets are `livetest_*_{pid}` so they never collide, but production config changing `publish_schema` would share the namespace. Document it; do not add a schema column in Phase 7 (D-116 fixes the key).

### Pitfall 10: Provisioning-order sequencing
Once the guard is wired, every `publish_order.py` run needs v2 provisioned. Plan order: DDL + text tests -> `audit.py` -> **blocking checkpoint D-126** -> wire guard + fixtures -> `adopt_tables.py` -> **checkpoint D-128** -> optional **D-129**. Merging the guard before the operator provisions would make the next real publish fail with `db_audit_privilege_denied` (a clean failure, but avoidable).

### Pitfall 11: D-129 is time-sensitive
The estimated link expiry for the selected OK0VUZ ready message is `2026-11-12T11:09:22.000000+00:00` (offline estimate, 15-day retention, D-107/D-109) [VERIFIED: reports/20261104T020319380902Z/inventory.json]. A *fresh* delivery download for the D-129 proof needs `read_mailbox.py` -> `discover_order.py` -> `stage_order.py` -> `publish_order.py` before then, otherwise it needs an operator-supplied zip (Phase 8). The on-disk `artifacts/Order_OK0VUZ.zip` is the old 2026-09 delivery.

### Pitfall 12: The dev DSN is the production-like database
Live tests created by this phase must never target schema `vicmap` for publish. They create `livetest_*` pub schemas, and their rows in the *shared* `vicmap_audit.order_layers` must be deleted by superuser cleanup by `target_table`.

## Code Examples

### Q2: Finding unowned tables, with exact facts (PROPOSED; every query below was executed read-only on the live DB except the `order_layers` join, which cannot exist until v2 is provisioned)

```sql
-- candidate published tables in the publish schema, pipeline-shaped, not extension-owned
SELECT c.oid, c.relname
FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE n.nspname = %s                       -- policy.publish_schema ('vicmap')
  AND c.relkind IN ('r', 'p') AND NOT c.relispartition
  AND NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.classid = 'pg_class'::regclass
                  AND d.objid = c.oid AND d.deptype = 'e')
  AND c.relname ~ '^[a-z][a-z0-9_]{0,62}$'  -- same shape as evidence._TARGET_TABLE
  AND NOT EXISTS (SELECT 1 FROM vicmap_audit.order_layers o WHERE o.target_table = c.relname)
ORDER BY c.relname;
-- live result (without the order_layers clause): 1560522 | vmadd_address | reltuples 4221054 | relkind r   (2.967 ms)

SELECT type, srid, coord_dimension FROM geometry_columns
WHERE f_table_schema = %s AND f_table_name = %s;          -- live: POINT | 7899 | 2   (4.040 ms)
-- 0 rows => non-spatial; >1 rows => display all, flag (the pipeline always writes one `geom`)

SELECT count(*) FROM vicmap.vmadd_address;                -- exact: 4222035
```

**How "unowned published tables" is defined and non-pipeline tables excluded:** the `vicmap` schema is loader-owned and, in the live DB, contains exactly one ordinary table (`vmadd_address`), its owned sequence, and three indexes (`vmadd_address_pkey`, `_geom_idx`, `_pfi_idx`) [VERIFIED: live `pg_class` listing]. Filtering on `relkind IN ('r','p')` removes sequences/indexes/views; the name regex guarantees the value can be an `order_layers.target_table` (its CHECK mirrors `_TARGET_TABLE`); the `pg_depend` clause excludes extension-owned tables (none expected; cheap insurance). Anything else that survives is, by definition, a published table without an owner and is offered. `[ASSUMED]` that no hand-made QGIS/user tables live in `vicmap`: if one appears the operator sees it listed and simply rejects it (it stays unowned, which is exactly the fail-closed outcome).

**Can `vicmap_loader` read all of this?** Yes: the live queries above ran as `vicmap_loader` (it owns the table; `geometry_columns` returned the row; `pg_class`/`pg_depend`/`pg_attribute` are world-readable catalogs). Non-owner tables would need SELECT for `count(*)`; `has_table_privilege('vicmap_loader','vicmap.vmadd_address','SELECT')` = `t` [VERIFIED].

**Row count, measured (real 4.2M table, loader, read-only session):**
| Method | Result | Time |
|---|---|---|
| `count(*)` first run (cold) | 4,222,035 | 4,995.586 ms |
| `count(*)` second run (warm) | 4,222,035 | 261.815 ms (a later warm run: 198.352 ms) |
| `pg_class.reltuples` (relpages 140,824) | 4,221,054 | 0.471-4.185 ms |
| autovacuum stats `n_live_tup` | 4,221,054, last autoanalyze 2026-09-24 08:33:48 | 13.974 ms |

`reltuples` differs from truth by 981 rows (0.023%), so it can never satisfy D-121's "must equal what the operator was shown". Use exact `count(*)` for both the display and the in-transaction recheck; statement timeout in config is 3,600 s, so even a cold 5 s scan is two orders of magnitude inside budget. [VERIFIED: live measurement this session; matches v0.1's recorded 4,222,035 and OID 1560522, so the CONTEXT facts are still current today]

**Schema digest (PROPOSED, Claude's discretion):** SHA-256 over canonical lines `attname|format_type(atttypid, atttypmod)|attnotnull` joined by `\n`, ordered by `attnum`, excluding dropped columns and `attnum <= 0`. Computed in Python from fetched rows (so it is unit-testable). The server-side equivalent returned `3b009ac2e58f2daba8b17005f7a919c1c0dd51085b50a2c36563d112a87138d2` on the real table, which is the independent cross-check value for the differential test (`sha256(convert_to(string_agg(format('%s|%s|%s', a.attname, format_type(a.atttypid,a.atttypmod), a.attnotnull), E'\n' ORDER BY a.attnum),'UTF8'))`). [VERIFIED: live query this session] The table has 67 columns including `geom geometry(Point,7899)` [VERIFIED: pg_attribute listing].

### Q3: Deriving the suggested owner (D-119, corrected)

```
suggest_owner(target_table) -> Suggestion(order_id | None, evidence: tuple[str, ...], warnings)
  1. candidates = every runs/<ORDER>/<run_ts>/ for which manifest.read_manifest() succeeds
       (digest-verified) and whose layers include target_table  -> (order_id, run_ts, manifest_digest)
  2. corroborate against the database (facts passed in, adoption.py stays driver-free):
       a. staging_validation row (run_ts, manifest_digest, target_table) with verdict 'pass'
          [VERIFIED live: run_ts stored as directory name e.g. 20260924T083137Z]
       b. the live table's owned-sequence name embeds the casefolded run_ts that created it:
          pg_get_serial_sequence('vicmap.vmadd_address','gid') = vicmap.vmadd_address_20260924t083137z_gid_seq
          [VERIFIED live]  (promotion renames constraints and indexes but not sequences:
          publish.py:857-883 renames only constraints and indexes)
       c. validation row_count == live exact count (4222035 == 4222035)
  3. strength: (b) sequence-run match  >  (a)+(c) latest validated run  >  manifest merely mentions the table  >  none
  4. annotate with the newest reports/<UTC>/inventory.json (regex [0-9]{8}T[0-9]{12}Z, evidence._REPORT_DIRECTORY_NAME):
       order known? current status? link_expires_at?   Missing/unreadable report => annotation omitted, never an error.
       If a future report fills target_tables, consume it as one more (weakest) candidate source.
```
**What maps a target table to an order (real data):** `runs/OK0VUZ/20260924T083137Z/manifest.json` → `provenance.order_id = "OK0VUZ"`, `provenance.run_timestamp = "20260924T083137Z"`, layers[0] `target_table = "vmadd_address"`, `feature_count = 4222035`; `summary.json` `published_tables: ["vmadd_address"]`, `manifest_sha256 = 3c98fabaacab211a8b91f83631585e9642c1816d0c6322dc137a4146e9b3c62a`, which equals the `staging_validation` row's `manifest_digest` for run `20260924T083137Z`. [VERIFIED: read from disk and live DB this session] So all three independent sources agree on `OK0VUZ`; a conflict (two orders' manifests naming the same table, or sequence run not matching any manifest) must show a warning and no pre-selected suggestion.

**Config plumbing:** `read_mailbox.load_database_config` gives `run_root`, DB identity and timeouts [VERIFIED: read_mailbox.py:639-690 (def at :639)]; `config.load_inventory_config` gives `report_root` resolved against the config file's parent with containment checks [VERIFIED: vicmap_acquire/config.py:467-519]. Both read the same `vicmap.toml`. Note `load_database_config` requires `[mailbox]`/`allowed_order_ids` etc. to be present and valid (it reuses `load_discovery_config`) even though adoption does not use them.

### Q4: Testable TTY refusal and prompts

```python
# adopt_tables.py (PROPOSED shape; follows run_baseline.main's injected-dependency idiom)
def main(argv=None, *, environ=None, stdin=None, stdout=None, now=..., audit_module=audit) -> int:
    stdin = sys.stdin if stdin is None else stdin
    stdout = sys.stdout if stdout is None else stdout
    args = parser.parse_args(argv)                       # --config, --list
    interactive = bool(stdin.isatty() and stdout.isatty())
    if not args.list and not interactive:
        render_failure(SafeFailure(ReasonCode.ADOPT_NOT_INTERACTIVE)); return 1   # before ANY connection
    ...
```
- **Refusal test (offline, deterministic):** pass `io.StringIO("accept\n")` (its `isatty()` is `False`): assert exit 1, the closed failure line, and that the injected audit fake recorded **zero connections**. Scripted-stdin auto-accept is the attack the refusal prevents.
- **Prompt tests:** a `class _Tty(io.StringIO): def isatty(self): return True` with scripted answers drives accept / reject / override-ID / EOF / garbage. Required grammar: an explicit typed word (`accept`) to write; Enter, EOF, or anything unrecognised never accepts (EOF = stop; three bad answers = reject that table). A typed override order ID is validated through `evidence._require_order_id` and echoed back for a second explicit confirmation if it differs from the suggestion.
- **`--list` writes nothing:** structurally, open the connection with `default_transaction_read_only = on` exactly as `_connect_for_audit_read` does [VERIFIED: publish.py:511], and test that the fake saw no `INSERT`/`LOCK`/`UPDATE`/`DELETE` statements plus a live test whose loader connection would error on any write.
- **One real-TTY test:** `os.openpty()` + `subprocess` proving the real `isatty()` path (refuses with stdin redirected from a pipe, proceeds when attached to a pty), guarded by `@unittest.skipUnless(hasattr(os, "openpty"), ...)` and skipping, never failing, without the DSN.
- **Output channels:** prompts/listings are human text on stdout; the outcome per table and every failure are `SafeFailure`/`SuccessEvent` JSON lines (stderr for failures) consistent with the repo's one-output-mechanism rule. `[ASSUMED]` that the operator accepts prose for the interactive listing (CONTEXT's "show those facts plainly").

### Q6: DDL sketch for `db/provision_vicmap_audit_v2.sql` (executed twice, as superuser, in a scratch schema; loader grants verified through `SET ROLE vicmap_loader`)

Pure SQL, no psql meta-commands (Pitfall 8). Names are PROPOSED (Claude's discretion). Six tables: the five D-117 tables plus `adoptions` (the "adoption audit row" of D-120).

```sql
-- db/provision_vicmap_audit_v2.sql
-- Run ONCE per database by a PostgreSQL superuser, against the database named in
-- vicmap.toml [database] dbname (the `vicmap` database must already exist and
-- db/provision_vicmap_loader.sql must already have run IN IT; backlog 999.2):
--   psql -v ON_ERROR_STOP=1 --single-transaction -d <dbname> -f db/provision_vicmap_audit_v2.sql
-- Idempotent: every statement is IF NOT EXISTS or an idempotent GRANT. No UPDATE/DELETE
-- is granted anywhere: a status change is a new row (D-115).

DO $guard$
BEGIN
    IF to_regclass('vicmap_audit.publication') IS NULL THEN
        RAISE EXCEPTION 'precondition failed: vicmap_audit.publication not found in database %; run db/provision_vicmap_loader.sql in this database first', current_database();
    END IF;
END
$guard$;

CREATE TABLE IF NOT EXISTS vicmap_audit.orders (
    order_id text PRIMARY KEY CHECK (order_id ~ '^[A-Za-z0-9]+$'),
    first_recorded_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS vicmap_audit.messages (
    message_fingerprint text PRIMARY KEY CHECK (message_fingerprint ~ '^[0-9a-f]{8,64}$'),
    order_id text CHECK (order_id IS NULL OR order_id ~ '^[A-Za-z0-9]+$'),
    classification text NOT NULL,
    received_at timestamptz NOT NULL,
    recorded_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS vicmap_audit.artifacts (
    artifact_sha256 text PRIMARY KEY CHECK (artifact_sha256 ~ '^[0-9a-f]{64}$'),
    order_id text NOT NULL CHECK (order_id ~ '^[A-Za-z0-9]+$'),
    byte_count bigint NOT NULL CHECK (byte_count >= 0),
    origin text NOT NULL CHECK (origin IN ('email_download', 'operator_zip')),
    message_fingerprint text CHECK (message_fingerprint IS NULL OR message_fingerprint ~ '^[0-9a-f]{8,64}$'),
    recorded_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS vicmap_audit.order_layers (
    target_table text PRIMARY KEY CHECK (target_table ~ '^[a-z][a-z0-9_]{0,62}$'),   -- UNIQUE(target_table), D-116
    order_id text NOT NULL CHECK (order_id ~ '^[A-Za-z0-9]+$'),
    source text NOT NULL CHECK (source IN ('publish', 'adoption')),
    run_ts text,
    manifest_digest text,
    claimed_at timestamptz NOT NULL DEFAULT now(),   -- = transaction start = marker published_at for source='publish'
    CHECK (source <> 'publish' OR (run_ts IS NOT NULL AND manifest_digest IS NOT NULL))
);
CREATE INDEX IF NOT EXISTS order_layers_order_id_idx ON vicmap_audit.order_layers (order_id);
CREATE TABLE IF NOT EXISTS vicmap_audit.adoptions (
    target_table text PRIMARY KEY REFERENCES vicmap_audit.order_layers (target_table),
    order_id text NOT NULL,
    table_oid oid NOT NULL,
    row_count bigint NOT NULL CHECK (row_count >= 0),
    schema_digest text NOT NULL CHECK (schema_digest ~ '^[0-9a-f]{64}$'),
    geometry_type text,
    srid integer,
    suggested_order_id text,
    adopted_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS vicmap_audit.outcomes (
    outcome_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    order_id text NOT NULL CHECK (order_id ~ '^[A-Za-z0-9]+$'),
    artifact_sha256 text NOT NULL REFERENCES vicmap_audit.artifacts (artifact_sha256),
    run_ts text NOT NULL,
    status text NOT NULL,                       -- closed vocabulary is Phase 9's; kept unconstrained here
    reason text,
    recorded_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS outcomes_completion_idx ON vicmap_audit.outcomes (order_id, artifact_sha256, status);

GRANT USAGE ON SCHEMA vicmap_audit TO vicmap_loader;
GRANT SELECT, INSERT ON vicmap_audit.orders TO vicmap_loader;       -- one statement per table
GRANT SELECT, INSERT ON vicmap_audit.messages TO vicmap_loader;
GRANT SELECT, INSERT ON vicmap_audit.artifacts TO vicmap_loader;
GRANT SELECT, INSERT ON vicmap_audit.order_layers TO vicmap_loader;
GRANT SELECT, INSERT ON vicmap_audit.adoptions TO vicmap_loader;
GRANT SELECT, INSERT ON vicmap_audit.outcomes TO vicmap_loader;
-- verification queries (print, as v1 does): per table has_table_privilege('vicmap_loader', '<t>', 'INSERT'|'SELECT') = true,
-- 'UPDATE'|'DELETE'|'TRUNCATE' = false; to_regclass() IS NOT NULL for all six; vicmap_reader has no privilege on schema vicmap_audit.
```
**Measured results of the sketch (without the guard block, in a scratch schema, as superuser `gisuser`):** ran cleanly **twice** (idempotent); as `vicmap_loader` via `SET ROLE`: INSERT into all six succeeded; the `GENERATED ALWAYS AS IDENTITY` column on `outcomes` inserted with **no separate sequence grant** (returned `outcome_id = 1`); `UPDATE`, `DELETE`, `TRUNCATE` and `CREATE TABLE` were each denied with `InsufficientPrivilege`; a duplicate `target_table` raised `UniqueViolation`; a `source='publish'` row lacking `run_ts`/`manifest_digest` raised `CheckViolation`. [VERIFIED: live experiment this session] The `DO $guard$` block is `[ASSUMED]` correct (standard plpgsql; not executed here because it needs the real `publication` table).

**Why `adoptions` references `order_layers`:** the FK makes "adoption record without owner" unrepresentable; RI checks run as the table owner so the loader needs no REFERENCES privilege (the FK insert succeeded under `SET ROLE vicmap_loader`). **Why no FK from `order_layers.order_id` to `orders`:** D-117 says Phase 7 writes only ownership and adoption rows; an FK would force bare `orders` rows at claim time. `[ASSUMED]` acceptable; see Open Question 2.

**Verification printed at the D-126 checkpoint (each expected value stated, D-60 style):** all six `to_regclass` non-null; the 12 INSERT/SELECT privilege checks `true`; `UPDATE`/`DELETE` `false` for every table; `SELECT count(*) FROM vicmap_audit.order_layers` = `0`; `SELECT has_schema_privilege('vicmap_reader','vicmap_audit','USAGE')` = `false`. Note the dev DB already has `vicmap_audit` owned by `gisuser` [VERIFIED: pg_namespace listing], so v2's tables will be owned by whichever superuser runs it.

### Q5: Ripple effects (all in one place)

| Existing artifact | Effect | Required change |
|---|---|---|
| `PublicationMarkerProvenanceTest` (tests/test_publish.py:1199-1250): `_record_publication` called only from `_promote_in_transaction`; only `_record_publication` has `"INSERT INTO"` among functions referencing `PUBLICATION_TABLE` | Stays valid **iff** the owner INSERT lives in audit.py (or a publish.py function that does not reference `PUBLICATION_TABLE`) | None, but add a sibling test (CONTEXT: "any test-scope amendment must be explicit"): among all `vicmap_acquire/*.py`, `"INSERT INTO"` text targeting `order_layers` occurs only in audit.py's `claim_targets` and `adopt_table`; and nothing in the package outside audit.py inserts into `adoptions` |
| `PromotionFailedBoundaryTest` raiser set (tests/test_publish.py:1403-1405) | Unchanged if new refusals are *not* `PromotionFailed` | Keep ownership refusals as separate `PublishFailure` subclasses |
| `ClosedFailureVocabularyTest.test_every_publish_failure_code_is_a_registered_reason_code` (:526-536) | Auto-covers new subclasses | Register their codes in `ReasonCode` |
| `DriverImportPolicyTest._DRIVER_EXEMPT_MODULES` (tests/test_staging.py:717) | audit.py must be added | `frozenset({"staging.py", "publish.py", "audit.py"})` in the same commit as `import psycopg`; also update the class docstring |
| v1 grant tests (`ProvisionScriptTest`, tests/test_staging.py:389-441 and the class at ~:320) | Read `provision_vicmap_loader.sql` only; v1 file stays untouched so they stay green | Add `ProvisionAuditV2ScriptTest` for the v2 file: per-table `grant select, insert ... to vicmap_loader`, no update/delete/truncate/all grant, `unique/primary key (target_table)`, six tables, guard present, reader gets nothing. **Strip `--` comment lines before regex checks:** v1's loose `grant[^;]*update[^;]*to\s+vicmap_loader` runs over the whole text including comments [VERIFIED: tests/test_staging.py:341-356], so a v2 comment mentioning "update" near "granted" would trip an analogous regex |
| `evidence.py` closed vocabulary | reasons +N, expected dict, totals | see Pitfall 3 |
| `_FakeCursor`/`_FakeConnection`/`_one_layer_manifest`/promote tests (tests/test_publish.py:50-197, 233-473) | New statements and `manifest.order_id` | Pitfall 2 |
| Live promote/rollback/full-run/resume fixtures (:2441-2880, 3157-3500) | Prior-table fixtures are unowned; throwaway loader lacks order_layers grants | Pitfall 1 |
| `SafeFailure` (evidence.py:1045-1085) | has `order_id`, `message_fingerprint`, `path_fingerprint`, `staging_table`, `diagnostics_file`; no field can name the *owning* order or the target table | Add two optional validated fields (`target_table` via `_require_target_table`, `owner_order_id` via `_require_order_id`), emitted only when given, so the base key set `{"event","hint","reason","stage"}` asserted at test_evidence.py:315 is unaffected. Order IDs are already evidence-safe scalars |
| `publish_order.py` catch block (publish_order.py:222-229) | maps `error.code` only | pass `target_table=getattr(error, "target_table", None)`, `owner_order_id=getattr(error, "owner_order_id", None)` into `SafeFailure` so D-125 "naming both orders" appears in the failure line |

**Reason-code proposals (Claude's discretion; reuse existing stages so the 22-stage total and "every stage reachable" invariant are untouched; 60 -> 64):**
| Code | Stage | Hint |
|---|---|---|
| `pub_target_unowned` | `db_publish` | `adopt_the_live_table_with_adopt_tables_then_republish` |
| `pub_target_owned_by_other_order` | `db_publish` | `resolve_target_table_ownership_before_publishing` |
| `adopt_not_interactive` | `configuration` | `run_adopt_tables_from_an_interactive_terminal` |
| `adopt_target_changed` | `db_audit` | `rerun_adopt_tables_to_review_the_current_state` |
Hints must match `^[a-z0-9_]+$` (asserted at test_evidence.py:318). Everything else in adoption reuses `db_audit_privilege_denied`, `db_audit_read_failed`, `db_audit_record_failed`, `db_connection_failed`. Per-table results (adopted / rejected / changed-since-shown / already-owned) are best as one `SuccessEvent` kind (e.g. `table_adopted`) plus per-table result lines; `[ASSUMED]` event naming.

## State of the Art

| Old Approach | Current Approach | When Changed | Impact |
|--------------|------------------|--------------|--------|
| Marker backfill for the legacy table (research SUMMARY/ARCHITECTURE `db/adopt_promarker_publication.sql`) | Ownership row + adoption row, **no marker** (D-120, v0.1 D-88) | CONTEXT D-113/D-120 | Do not build the SQL backfill script from `.planning/research/ARCHITECTURE.md:316`; superseded |
| Status-update grants on audit tables (STACK.md:91, SUMMARY.md:75) | SELECT+INSERT only, append-only (D-115) | CONTEXT D-115 | `outcomes` history is rows, not mutations |
| "UNPROVEN blocks OK0VUZ's newer delivery" (ROADMAP/REQUIREMENTS) | A fresh publish already works; the gap is silent replace of unowned tables | CONTEXT corrected premise | Reword ADOPT-01/02 and success criteria (above) |

**Deprecated/outdated:** `db/adopt_promarker_publication.sql` (ARCHITECTURE.md:316) and any "unblock OK0VUZ" framing.

## Assumptions Log

| # | Claim | Section | Risk if Wrong |
|---|-------|---------|---------------|
| A1 | Column sets of `orders`, `messages`, `artifacts`, `outcomes` (and `artifacts.origin` vocabulary) are sufficient for Phase 9 | DDL sketch | Phase 9 needs a superuser re-run with `ADD COLUMN IF NOT EXISTS` (Pitfall 7) |
| A2 | `adoptions` as a sixth, separate table (vs columns on `order_layers`) is acceptable | DDL sketch | Rework of DDL/tests if operator prefers five tables |
| A3 | No FK `order_layers.order_id -> orders` in Phase 7 | DDL sketch | Orphan-order ownership rows until Phase 9; harmless but unreferenced |
| A4 | Sorted-order claiming prevents the two-order opposite-order deadlock | Pattern 1 | Rare `deadlock_detected` -> vague `pub_promotion_failed` (still fail-closed) |
| A5 | No user-created tables live in schema `vicmap` | Q2 | Operator sees extra rows in `--list`; they reject them (safe) |
| A6 | New reason-code/hint names and success-event naming | Q5 | Cosmetic; renaming is mechanical but touches tests/docs |
| A7 | Operator accepts prose (not JSON lines) for the interactive listing | Q4 | Output-channel rework in `adopt_tables.py` |
| A8 | `LOCK TABLE ... IN SHARE MODE` is permitted to the loader on tables it owns (verified); non-owner tables would need INSERT/UPDATE/DELETE/TRUNCATE | Pattern 2 | Adoption of a non-loader-owned table errors; plan should map that to a closed failure |
| A9 | `DO $guard$` precondition block executes as written on the real DB | DDL sketch | Operator sees a syntax error at the checkpoint; trivially fixable |
| A10 | `pty` is available on the operator's platform | Q4 | Real-TTY test skips (offline `isatty` fakes still cover the logic) |

## Open Questions (RESOLVED)

1. **D-119 data source.** (RESOLVED: D-130) The inventory report carries no table->order mapping (all `not_yet_known`). Recommended resolution (implemented in Q3): manifests + live sequence name provide the suggestion; the report annotates. Confirm the operator accepts this reading of D-119, since it changes "the suggested owner comes from the latest inventory report" to "is validated against".
2. **Six tables and no FK to `orders`.** (RESOLVED: D-131) Is a sixth `adoptions` table acceptable, and should claims also insert a bare `orders` row so an FK can exist from day one? Recommendation: six tables, no FK in Phase 7.
3. **D-129 timing.** (RESOLVED: D-132) Fresh-delivery proof must run before the estimated link expiry (2026-11-12T11:09:22Z) or wait for an operator zip (Phase 8). Should the checkpoint plan state that deadline explicitly?
4. **Classification-time precheck.** (RESOLVED: adopted in 07-04 Task 1) Recommended (one combined statement, actionable `db_audit_privilege_denied`), but optional. Confirm.
5. **Additive schema for Phase 9.** (RESOLVED: D-133) Accept that Phase 9 may extend v2 with `ADD COLUMN IF NOT EXISTS` and require one more by-hand run?

## Environment Availability

| Dependency | Required By | Available | Version | Fallback |
|------------|------------|-----------|---------|----------|
| PostgreSQL server (dev DSN, `vicmap_loader`) | live tests, adoption | yes | 17.5 | tests skip, never fail |
| Superuser DSN (`gisuser`) | v2 provisioning in fixtures, cleanup | yes (`VICMAP_TEST_POSTGRES_SUPERUSER_DSN` set) | — | live tests skip |
| `psql` client | operator checkpoint D-126 | yes | 18.6 (client) | — |
| Python / psycopg | all | yes | 3.14.7 / 3.3.4 | — |
| PostGIS (`geometry_columns`, loader-readable) | geometry facts | yes | — | `geometry_type`/`srid` NULL (non-spatial) |
| `runs/OK0VUZ/20260924T083137Z/` and `reports/*/inventory.json` | owner suggestion | yes (1 run dir, 10 reports) | — | suggestion degrades to "none", operator types the ID |
| Operator terminal (TTY) | `adopt_tables.py` | n/a (checkpoint) | — | `--list` works without one |

**Missing dependencies with no fallback:** none. **Caution:** the dev DSN is the real data DB (Pitfall 12). The `research07_*` scratch schemas created during this research were dropped; `select nspname ... like 'research07%'` returned no rows afterwards. [VERIFIED]

## Validation Architecture

### Test Framework
| Property | Value |
|----------|-------|
| Framework | `unittest` (stdlib), Python 3.14.7 |
| Config file | none (discovery by `tests/` package; `tests/__init__.py` exists) |
| Quick run command | `python3 -I -m unittest tests.test_audit tests.test_audit_provision tests.test_adoption tests.test_adopt_tables tests.test_evidence -q` |
| Full suite command | `python3 -I -m unittest discover -s tests -t . -q` (998 tests, ~34 s at research time, live tests included because both DSNs are set) |

### Phase Requirements -> Test Map
| Req ID | Behavior | Test Type | Automated Command | File Exists? |
|--------|----------|-----------|-------------------|-------------|
| ADOPT-01 | `decide_ownership` full truth table (live x owner{None,this,other}) vs an independently written oracle table | unit + differential | `python3 -I -m unittest tests.test_audit.OwnershipDecisionTest -q` | Wave 0 |
| ADOPT-01 | Adoption writes `order_layers` + `adoptions` in one txn, no `publication` insert; in-txn OID/count mismatch writes nothing | unit (fake) + live | `python3 -I -m unittest tests.test_audit.AdoptTableTest tests.test_audit.LiveAdoptTableTest -q` | Wave 0 |
| ADOPT-01 | Suggested owner correct and independent oracle agrees (random manifest trees, conflicting orders, missing/tampered manifests, missing report) | differential | `python3 -I -m unittest tests.test_adoption tests.test_adoption_differential -q` | Wave 0 |
| ADOPT-01 | `schema_digest` equals the server-side `sha256(string_agg(...))` on a throwaway table | live differential | `python3 -I -m unittest tests.test_adoption.LiveSchemaDigestTest -q` | Wave 0 |
| ADOPT-01 | v2 script: six tables, per-table SELECT+INSERT only, no update/delete/truncate/all, UNIQUE/PK `target_table`, guard, reader nothing, idempotent when executed twice in a rolled-back txn | text + live | `python3 -I -m unittest tests.test_audit_provision -q` | Wave 0 |
| ADOPT-02 | Non-TTY without `--list` refuses before any connection; `--list` writes nothing (no write statement, read-only session); EOF/garbage never accepts; rejected table stays unowned | unit (fakes) + pty | `python3 -I -m unittest tests.test_adopt_tables -q` | Wave 0 |
| ADOPT-02 | Publish into live unowned table fails closed `pub_target_unowned` with no DDL issued | unit (fake) + live | `python3 -I -m unittest tests.test_publish.OwnershipGuardCompositionTest tests.test_publish.LiveOwnershipGuardTest -q` | Wave 0 (edits to test_publish.py) |
| ADOPT-02 | After adoption the owner publishes; different order hard-stopped naming both orders before any DDL; new table publishes and writes owner + marker in one commit (`claimed_at == published_at`) | live (D-127 four scenarios) | `python3 -I -m unittest tests.test_publish.LiveOwnershipGuardTest -q` | Wave 0 |
| ADOPT-02 | Concurrent claim race: two transactions, one winner, loser gets `OWNED_BY_OTHER_ORDER` with no DDL leaked | live (threads) | `python3 -I -m unittest tests.test_audit.LiveClaimRaceTest -q` | Wave 0 |
| (guard) | Multi-layer: refusal on layer 2 issues no DDL for layer 1; claims are sorted | unit (fake) | `python3 -I -m unittest tests.test_publish.OwnershipGuardCompositionTest -q` | Wave 0 |
| (structure) | Only audit.py inserts into `order_layers`/`adoptions`; `_record_publication` remains sole `publication` insert; `PromotionFailed` raiser set unchanged; audit.py in driver allowlist | AST/text | `python3 -I -m unittest tests.test_publish.PublicationMarkerProvenanceTest tests.test_publish.PromotionFailedBoundaryTest tests.test_staging.DriverImportPolicyTest -q` | exists; extend |
| (vocab) | New reasons registered, hints `^[a-z0-9_]+$`, totals bumped | unit | `python3 -I -m unittest tests.test_evidence -q` | exists; extend |

**Differential-oracle requirement (project memory):** (a) `decide_ownership`: the oracle is a hand-written 2x3 expected table in the test, *plus* a brute-force "model database" oracle (a dict of owners and live set; apply publish and adopt operations in random sequences and assert the invariants: at most one owner per table, a live unowned table is never replaced, ownership never changes). (b) `suggest_owner`: the oracle must not call `manifest.read_manifest`; it walks the generated tree with raw `json.load` and a direct sequence-name regex, so it does not share the implementation's parsing blind spot. (c) `schema_digest`: the oracle is the server-side SQL expression above. Real measured values (4,222,035 rows; OID 1560522; digest `3b009ac2...87138d2`; sequence `vmadd_address_20260924t083137z_gid_seq`) are for the **checkpoint** comparison only, not for automated tests (never trust recorded values; re-read live).

### Sampling Rate
- **Per task commit:** the quick run command for the touched module(s)
- **Per wave merge:** full suite command
- **Phase gate:** full suite green, then blocking checkpoints D-126 (provision), D-128 (adopt, compare to QGIS), and optionally D-129

### Wave 0 Gaps
- [ ] `tests/test_audit.py`, `tests/test_audit_provision.py`, `tests/test_adoption.py`, `tests/test_adoption_differential.py`, `tests/test_adopt_tables.py`
- [ ] `tests/test_publish.py`: `_FakeCursor`/`_FakeConnection` owner fixtures, `order_id` on `_one_layer_manifest`, owner seeding + `order_layers` grants in `_LivePublishMixin`/`_provision_order_fixture`, `_ensure_audit_table` + cleanup for the v2 tables, the four D-127 live scenarios
- [ ] `tests/test_evidence.py`: expected map, `22`/`60` totals (two places), new `Phase07VocabularyTest`
- [ ] `tests/test_staging.py`: `_DRIVER_EXEMPT_MODULES` + docstring
- [ ] Framework install: none

## Security Domain

`security_enforcement` is not set to false in `.planning/config.json`, so this section applies.

### Applicable ASVS Categories

| ASVS Category | Applies | Standard Control |
|---------------|---------|-----------------|
| V2 Authentication | no (DB role + env-only secret already established) | `VICMAP_DB_PASSWORD` from env, never argv/config |
| V3 Session Management | no | — |
| V4 Access Control | **yes** | Loader SELECT+INSERT only on audit tables; reader no access to `vicmap_audit`; adoption runs as non-superuser; grants asserted by text and live tests |
| V5 Input Validation | **yes** | Operator-typed order ID through `_require_order_id`; table names only via `sql.Identifier` and the `_TARGET_TABLE` regex/CHECK; bind parameters for values |
| V6 Cryptography | minimal | stdlib `hashlib` SHA-256 for the schema digest (never hand-roll) |
| V7 Error handling/logging | **yes** | Closed `SafeFailure` vocabulary; no SQL/driver text in failures; owner/order IDs are safe scalars |
| V8 Data protection | no PII; audit rows hold IDs, hashes, counts | — |

### Known Threat Patterns for this stack

| Pattern | STRIDE | Standard Mitigation |
|---------|--------|---------------------|
| Silent replacement of a table no order owns (the phase's core gap) | Tampering / Elevation | In-transaction ownership check before any DDL; fail closed `pub_target_unowned` |
| Cross-order overwrite | Tampering | `UNIQUE(target_table)` + hard-stop naming both orders |
| Operator mis-adoption (wrong order, wrong table) | Spoofing | Facts shown from the live DB, explicit typed accept, in-txn OID + exact count recheck, override ID echoed and confirmed; append-only record (an error needs a superuser to remedy) |
| TOCTOU between display and write | Tampering | `LOCK TABLE ... IN SHARE MODE` then OID + count inside the write transaction (D-121) |
| Scripted auto-accept / piped stdin | Spoofing | Refuse without a TTY unless `--list`; EOF or empty input never accepts |
| Audit history rewrite | Repudiation | No UPDATE/DELETE/TRUNCATE grant; verified under `SET ROLE vicmap_loader` |
| SQL injection via order ID / table name | Tampering | `sql.Identifier` + bind parameters + regex CHECK constraints in the DDL |
| Wrong-database provisioning (backlog 999.2) | Tampering | Guard block aborts unless `vicmap_audit.publication` exists in the connected database; usage prints `current_database()` expectation |
| Lock-queue denial of service to readers | Denial of service | No prompting inside the transaction; short txn; `lock_timeout` from config |

## Sources

### Primary (HIGH confidence)
- Repository code read this session: `vicmap_acquire/publish.py` (1-1609), `vicmap_acquire/staging.py` (1-135, 186-410, 413-555, 1146-1339), `vicmap_acquire/evidence.py` (1-240, 340-600, 1040-1109), `publish_order.py`, `run_baseline.py`, `vicmap_acquire/config.py` (60-112, 467-528), `read_mailbox.py` (100-140, 636-690), `vicmap_acquire/manifest.py` (57-98, 321-412), `db/provision_vicmap_loader.sql`, `tests/test_publish.py` (1-400, 474-540, 1190-1420, 2197-2620, 3157-3404), `tests/test_staging.py` (300-445, 700-765, 937-1017), `tests/test_evidence.py` (285-325, 1796-1935), `tests/test_repository_policy.py`
- Live PG 17.5 queries as `vicmap_loader` (read-only session) and a superuser scratch-schema experiment (schemas `research07_*`, dropped): count/reltuples timing, catalog listings, grants, ON CONFLICT race, rename race, SHARE-lock + DROP/reader queueing, idempotent DDL, `SET ROLE vicmap_loader` privilege proof
- On-disk data: `runs/OK0VUZ/20260924T083137Z/{manifest.json,summary.json}`, `reports/20261104T020319380902Z/inventory.json`
- `.planning/milestones/v0.1-phases/05.1-address-tech-debt-publish-resume-path-16/05.1-CONTEXT.md` (D-88, D-90)

### Secondary (MEDIUM confidence)
- `.planning/research/{SUMMARY,ARCHITECTURE,STACK,PITFALLS}.md` (superseded where CONTEXT conflicts: append-only, no marker backfill)

### Tertiary (LOW confidence)
- None; no web sources were needed

## Metadata

**Confidence breakdown:**
- Standard stack: HIGH, no new packages and versions confirmed live
- Architecture: HIGH, placement read in code, concurrency measured on the real server version
- Pitfalls: HIGH for code/test ripples (each located by line); MEDIUM for the deadlock-ordering rationale (A4) and Phase 9 column sufficiency (A1)

**Research date:** 2026-11-05
**Valid until:** 2026-12-05 for repo-structure claims (the code is stable between phases); the live facts (row count, OID, report contents, link expiry 2026-11-12) are point-in-time and must be re-read at each operator checkpoint
