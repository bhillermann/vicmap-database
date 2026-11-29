# Phase 7: Audit Foundation and Legacy Adoption - Context

**Gathered:** 2026-11-04
**Status:** Ready for planning

<domain>
## Phase Boundary

This phase builds the durable Postgres audit tables that later phases record into: messages, orders, artifacts, order_layers and outcomes. They extend the superuser-owned `vicmap_audit` schema. The phase also establishes **table ownership**: each published table in `vicmap` has exactly one owning order. Three things build on that:

- an interactive, operator-confirmed **adoption** step for tables that pre-date ownership tracking (today only `vicmap.vmadd_address`);
- a **replace guard**, so publishing never replaces a live table that no order owns;
- a hard stop when the table is owned by a different order.

**The premise was corrected during discussion.** The roadmap and ADOPT-01 say OK0VUZ's newer delivery "fails closed as UNPROVEN" until adoption. The code says otherwise. A *fresh* staging run classifies as STAGED → PROMOTE (`vicmap_acquire/publish.py:556-589`; marker lookup is scoped to `(run_ts, manifest_digest)` at `:637-642`), so it already replaces the live table and writes the first marker (v0.1 D-88). UNPROVEN only arises when the old v0.1 run is re-run after its staging table is gone.

The real gap is the opposite one. A fresh publish today silently replaces *any* live table with no provenance, without checking that it belongs to that order. Adoption plus the replace guard close that gap, and give Phase 9 (BATCH-04) the ownership data it needs. The planner should reword ADOPT-01, ADOPT-02 and the Phase 7 success criteria to match. The IDs and their mapping stay the same.

</domain>

<decisions>
## Implementation Decisions

### Phase aim
- **D-113:** Phase 7 delivers the audit tables, plus table ownership with operator-confirmed adoption and a replace guard (operator choice over "literal marker for the old run" and "audit tables only").

### Audit schema shape
- **D-114:** The new DDL lives in a new idempotent `db/provision_vicmap_audit_v2.sql`. The operator runs it once by hand as superuser, following the v0.1 D-59/D-60 pattern. No code path runs DDL.
- **D-115:** The loader gets **SELECT + INSERT only** on every new table. The tables are append-only: a status change is a new row, never an UPDATE. This matches D-70 and the existing grant tests (`tests/test_staging.py:389-441`). It also resolves the research conflict between SUMMARY.md:75 and ARCHITECTURE.md:119 / STACK.md:91 in favour of append-only.
- **D-116:** Keys:
  - `orders` by order ID;
  - `artifacts` by SHA-256;
  - `order_layers` with **UNIQUE(target_table)** naming the single owning order;
  - `messages` by message fingerprint;
  - `outcomes` append-only per (order ID, artifact SHA-256, run), which is OPS-02's completion key.
- **D-117:** Phase 7 creates all five tables plus a psycopg-isolated `vicmap_acquire/audit.py` with read/write functions and tests. Only ownership (`order_layers`) and the adoption record get real rows in Phase 7. Phase 9 fills messages, orders, artifacts and outcomes.

### Adoption action
- **D-118:** Adoption is an **interactive CLI**, `adopt_tables.py --config vicmap.toml`, run as `vicmap_loader` (no superuser). It finds every published table in `vicmap` that no order owns. For each one it shows:
  - table name;
  - row count;
  - geometry type and SRID;
  - live OID;
  - a suggested owning order.

  The operator answers accept or reject per table, and can type a different order ID. A **`--list`** dry-run mode prints the unowned tables and writes nothing. Operator rationale: they validate against what they already have loaded in QGIS (approximate row count, table name) rather than extracting packages by hand. New orders never need adopting, because publishing records ownership automatically (D-123).
- **D-119:** The suggested owner comes from the latest inventory report plus the v0.1 run manifests on disk. Table names follow `<gdb_stem>_<layer>` (D-21), so the order can't be inferred from the name alone. The operator can override the suggestion.
- **D-120:** Adoption writes an `order_layers` ownership row plus an adoption audit row (timestamp, verified OID, row count, schema digest of columns, geometry type and SRID) in **one transaction**. It writes **no publication marker**, so v0.1 D-88 stands: no provenance is asserted for a run that can't be proven. Re-running the dead old v0.1 run stays fail-closed (UNPROVEN). A fresh publish works.
- **D-121:** The pre-write re-check runs inside the write transaction. The table's live OID and row count must equal what the operator was shown. If either changed, nothing is written for that table and a clear "changed since shown" outcome is reported.
- **D-122:** Scope is one table per accept, with no wildcards. A table that already has an owner is not offered. A rejected table stays unowned, so publishes into it keep failing closed (ADOPT-02).

### Replace guard
- **D-123:** Publishing **refuses** (fail closed, with a new closed-vocabulary reason code such as `pub_target_unowned`) when the target table already exists live and no order owns it. If this order already owns it, publish proceeds. A table that doesn't exist yet may be published: the first publish creates it and records this order as owner **in the same promotion transaction**, alongside the D-81 marker.
- **D-124:** The guard lives in the **shared promote path**, so it covers both v0.1's `publish_order.py` and Phase 9's batch. This **amends Phase 6 D-99** ("the four v0.1 CLIs stay unchanged") for `publish_order.py` only, deliberately, so the gap doesn't stay open for single-order runs. The v0.1 AST test enforcing that `_record_publication` is the only INSERT into `publication` stays valid. Ownership is a different table; any test-scope amendment must be explicit.
- **D-125:** A target table owned by a **different** order hard-stops that order before any DDL, naming both orders (BATCH-04's rule, brought forward to Phase 7).

### Rollout and proof
- **D-126:** The operator runs `provision_vicmap_audit_v2.sql` as superuser at a **blocking checkpoint**, using printed psql verification queries (D-60 pattern).
- **D-127:** Live tests use the existing test-DSN mixins (`_LivePostgresMixin`, `_LivePublishMixin`; skip, never fail, when the DSN is absent). They must show:
  - a fresh publish into an unowned live table fails closed;
  - after adoption, the owning order publishes;
  - a different order is hard-stopped naming both orders;
  - a brand-new table publishes and records its owner.
- **D-128:** The real adoption of `vicmap.vmadd_address` happens at a **blocking checkpoint**. The operator runs `adopt_tables.py --list`, then `adopt_tables.py`, and compares against QGIS.
- **D-129:** Proof that the OK0VUZ publish now works after adoption is a fresh OK0VUZ stage + publish against the real database that succeeds and records OK0VUZ as owner. It runs **only if the operator chooses** at that checkpoint, because it replaces the live 4.2M-row table.

### Research-time resolutions (orchestrator defaults, 2026-11-05)
- **D-130 (amends D-119):** The owner suggestion comes from the v0.1 run manifests on disk (`runs/*/*/manifest.json` via `read_manifest`). It is corroborated by `staging_validation` rows and by the live table's owned-sequence name, which encodes the creating run. The inventory report's `target_tables` field is still `not_yet_known`, so it can only annotate. The operator can always override the suggestion.
- **D-131:** A sixth table, `adoptions`, holds adoption records (FK to `order_layers`). Phase 7 adds no FK from `order_layers` to `orders` (`orders` is empty until Phase 9).
- **D-132:** The D-129 checkpoint states the deadline explicitly. OK0VUZ's current link is estimated to expire on 2026-11-12T11:09:22Z (15-day rule). After that, a fresh delivery or an operator zip (Phase 8) is needed.
- **D-133:** Phase 9 may extend the v2 audit DDL additively (`ADD COLUMN IF NOT EXISTS`), which needs one more by-hand superuser run.

### Claude's Discretion
- Exact table and column names for the five audit tables, and the schema-digest algorithm.
- The exact new reason-code names and stages, within the closed-vocabulary conventions of `vicmap_acquire/evidence.py`.
- How `adopt_tables.py` reads interactive input (stdin prompt shape), as long as `--list` writes nothing, and a non-interactive invocation without a TTY refuses rather than auto-accepting.

</decisions>

<code_context>
## Existing Code Insights

### Reusable Assets
- `vicmap_acquire/publish.py`: `classify_layer` (:556-562), `order_verdict` (:581-589), `classify_publication_state` (:625+), `_record_publication` (:918-926; server-side OID capture, D-81), `promotion_result_from_records` (:710).
- `db/provision_vicmap_loader.sql`: the `vicmap_audit` schema (superuser-owned, :52), `staging_validation` (:58-71), `publication` (:83-92), loader SELECT+INSERT grants (:74, :94), and the psql verification-query style (:111-141).
- `vicmap_acquire/evidence.py`: closed `Stage`/`ReasonCode` enums, `_FAILURE_POLICY`, and `SuccessEvent`/`SafeFailure`.
- `vicmap_acquire/config.py` (Phase 6): the shared config contract that `read_mailbox.py` re-exports.
- Phase 6 inventory reports in `reports/<UTC>/inventory.json` (D-119 owner suggestion).

### Established Patterns
- psycopg is isolated in `staging.py`/`publish.py`. Only those modules reference a DB driver (`tests/test_staging.py` DriverImportPolicyTest). The new `audit.py` must be added to that allowlist deliberately.
- CLIs are `verb_noun.py` at the repo root: argparse, `--config vicmap.toml`, secrets from env only (`VICMAP_DB_PASSWORD`), typed failure → `SafeFailure` → exit 1, success → exit 0.
- Operator-facing results are a durable redacted file plus one success event (D-75/D-85/D-100). A failed write is a hard failure (D-104).
- Live DB tests skip, never fail, when `VICMAP_TEST_POSTGRES_DSN` / `VICMAP_TEST_POSTGRES_SUPERUSER_DSN` are absent.
- Differential-oracle discipline applies to any new parsing or classification logic (project memory).

### Integration Points
- The ownership check slots into the promote path before any DDL. The ownership row is written in the same transaction as `_record_publication`.
- Phase 9's batch (`run_baseline.py`, D-98) consumes `audit.py` for messages, orders, artifacts and outcomes, plus the OPS-02 completion key.
- `db/provision_vicmap_loader.sql` still assumes the `vicmap` database exists (backlog 999.2). The new v2 script should state the same precondition clearly.

</code_context>

<specifics>
## Specific Ideas

- The operator wants to validate adoption against what is already loaded in QGIS: approximate row count and table name. They do not want to extract packages or run `ogrinfo` by hand. The interactive listing must show those facts plainly.
- The O365 credential is read-only but tenant-wide, never mailbox-scoped. That does not change in this phase.
- The live `vicmap.vmadd_address` facts at v0.1 close: 4,222,035 Point rows, SRID 7899, OID 1560522 as of the 05.1-05 probe. Re-read them live; never trust these recorded values.

</specifics>

<deferred>
## Deferred Ideas

- Populating messages and orders from the Phase 6 inventory: Phase 9.
- Operator-resolved orders (backlog 999.3) and Safe Links unwrapping (backlog 999.4).
- Making `db/provision_vicmap_loader.sql` create or check the `vicmap` database (backlog 999.2).
- RPT-01b/RPT-02b report columns (layers, target tables, load status, last-published delivery, collisions): Phase 9.

</deferred>
