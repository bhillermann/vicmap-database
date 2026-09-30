# Architecture Research

**Domain:** Batch-orchestrated, fail-closed geospatial ETL pipeline (Vicmap → PostGIS)
**Researched:** 2026-09-30
**Confidence:** HIGH — every claim below is grounded in direct reading of this repository's current code (`vicmap_acquire/*.py`, the four CLIs, `vicmap.toml`, `db/provision_vicmap_loader.sql`), not external documentation. Line/function references are cited so they can be re-verified. The one open question (exact subject text for confirmation/issue emails) is flagged explicitly rather than guessed.

## Standard Architecture

### System Overview

v0.1 built four sequential, single-order CLIs. v0.2 does **not** replace them — it wraps them with a fifth, additive entry point (a batch orchestrator) that drives the same per-order library functions in a loop, adds an inbox-wide inventory step in front, and adds a durable Postgres audit ledger alongside.

```
┌──────────────────────────────────────────────────────────────────────────┐
│  NEW: Batch Orchestrator (run_baseline.py)                               │
│  single-run advisory lock → inventory → per-order loop → baseline report │
└───────────────────────────┬────────────────────────────────────────────┬─┘
                            │                                            │
                            ▼                                            │
┌───────────────────────────────────────────┐                            │
│  NEW: Inventory (vicmap_acquire/inventory.py)                           │
│  One mailbox scan → group candidates by order_id → classify each order: │
│  downloadable | expired_link | confirmation_only | no_notification |    │
│  order_issue                                                            │
│  (depends on MODIFIED candidates.py + unchanged graph.py)               │
└───────────────────────────┬───────────────────────────────────────────┘│
                            │ per order, sequential, isolated try/except   │
                            ▼                                             │
      ┌─────────────────────────────────────────────────────┐            │
      │  Per-order pipeline — LIBRARY CALLS, not subprocess  │            │
      │                                                       │            │
      │  acquire   → download.download_artifact()  (UNCHANGED)│            │
      │              OR operator_zip.ingest()       (NEW)     │            │
      │  discover  → discover_order.run_discovery() (UNCHANGED)│           │
      │  stage     → staging.run_staging()          (UNCHANGED)│           │
      │  publish   → publish.promote_or_resume()    (UNCHANGED)│           │
      │                                                       │            │
      │  guarded by: NEW cross-order collision check          │            │
      │              NEW audit idempotency short-circuit      │            │
      └─────────────────────────┬─────────────────────────────┘          │
                                │ writes                                  │
                                ▼                                         │
┌───────────────────────────────────────────────────────────┐            │
│  NEW: Audit ledger (vicmap_acquire/audit.py)               │            │
│  vicmap_audit.messages / orders / artifacts / order_layers │            │
│  / outcomes  — psycopg-isolated, mirrors staging.py's       │            │
│  connection pattern. Extends the EXISTING vicmap_audit      │            │
│  schema (staging_validation, publication tables unchanged). │            │
└───────────────────────────┬───────────────────────────────┘            │
                            │ read back at end of run                    │
                            └────────────────────────────────────────────┘
                                            ▼
                              NEW: one redacted baseline report
                              (vicmap_acquire/report.py)
```

**What does NOT change:** `read_mailbox.py`, `discover_order.py`, `stage_order.py`, `publish_order.py` remain as manual, single-order operator CLIs (still useful for ad-hoc reprocessing, debugging, and the operator-zip re-publish path). `vicmap_acquire/discovery.py`, `naming.py`, `manifest.py`, `extraction.py`, `origin.py` are untouched — none of their contracts are order-count-shaped.

### Component Responsibilities

| Component | Status | Responsibility |
|-----------|--------|-----------------|
| `vicmap_acquire/candidates.py` | **MODIFIED** | Subject recognition must stop being an allowlist match (`_subject_order_id` today formats `f"Your DataShare Order {order_id} is ready to download"` once per entry of a pre-known `allowed_order_ids` tuple — candidates.py:171-176) and become a regex-based classifier that extracts `order_id` from *any* subject matching either recognized ready-subject shape, plus confirmation and order-issue shapes. `allowed_order_ids` moves from mandatory allowlist to optional narrowing filter (empty/absent = accept any order from a trusted sender). Sender allowlist and DKIM/DMARC/compauth checks (origin.py) are untouched — they are the real trust boundary and are order-identity-independent already. |
| `vicmap_acquire/graph.py` | **UNCHANGED** | `iter_message_metadata(cutoff_utc)` already streams *all* messages since a cutoff with no order filtering — it was already inbox-wide. Only the cutoff needs to move far enough back (or become configurable/absent) to cover the full inbox; no code change. |
| `read_mailbox.py: select_candidate` | **NOT REUSED for inventory** | Picks a single global max across *all* candidates by `(received_datetime, message_id)` (candidates.py:312-335) with no grouping by order — this is fine for today's one-order config but **silently collapses multiple orders into one** if reused as-is. The new inventory step must group by `order_id` first, then apply the same total-order tie-break (`Candidate.selection_key`) *within each group*. This is the most important single-order assumption in the codebase to not carry forward unmodified. |
| `read_mailbox.py: run_acquisition` | **NOT REUSED for batch acquire** | Re-scans the whole mailbox and single-selects on every call (read_mailbox.py:525-652). Calling it once per order in a loop would re-scan the inbox 34×. The batch orchestrator instead calls the inventory step once, then calls `download.download_artifact` + `write_provenance_sidecar` directly per order (the tail of `run_acquisition`, already independently importable) using the candidate the inventory already found. `run_acquisition`/`run_provenance` remain as the single-order CLI's own orchestration — untouched. |
| `vicmap_acquire/download.py` | **UNCHANGED** | `download_artifact` already writes to `output_dir / f"Order_{order_id}.zip"` — naturally namespaced per order. `DownloadExpiredOrMissing` (download.py:50-51) already exists as a typed failure and is the exact signal expired-link classification needs; it is currently fatal in `run_acquisition` but the batch orchestrator just needs to catch it per-order instead of letting it abort the whole run. |
| `discover_order.py: run_discovery` / `DiscoveryConfig` | **UNCHANGED, already order-parametric** | `DiscoveryConfig` carries a single `order_id: str` field (discover_order.py:62-74), not a tuple — it was already built to run for one order at a time. Only `main()` (discover_order.py:257-260) hard-codes `len(run_config.allowed_order_ids) != 1` to pick that one order from `vicmap.toml`. The batch orchestrator calls `run_discovery(config, event_sink=...)` directly with a `DiscoveryConfig` it constructs per order — no changes needed to the function itself. |
| `vicmap_acquire/naming.py` | **UNCHANGED, but insufficient alone** | Collision detection (`assign_target_table_names`) is deliberately scoped to "two distinct source layers in the same delivery" (naming.py:169-182) and explicitly never persists across calls or opens a connection. It correctly stays that way — cross-*order* collision is a different, new concern layered on top (see below), not a naming.py change. |
| `vicmap_acquire/staging.py: run_staging` / `StagingPolicy` | **UNCHANGED, already order-agnostic** | `StagingPolicy` (staging.py:138-156) has no order field at all — connection/schema/index config only. Order identity flows entirely through the `manifest` argument passed at call time. Multi-order-safe as-is. |
| `vicmap_acquire/publish.py: promote_or_resume` / `PublishPolicy` | **UNCHANGED, already order-agnostic** | Same shape as `StagingPolicy` — `PublishPolicy` (publish.py:108-127) carries no order field. `promote_or_resume` runs the D-68 gate and a per-manifest (i.e., per-order) transaction already — this already satisfies "per-order publish transactions." No change needed. |
| `publish_order.py: main()` / `stage_order.py: main()` | **UNCHANGED** (not reused by the batch path) | Both hard-stop on `len(run_config.allowed_order_ids) != 1` (publish_order.py:112-113, stage_order.py:92-93) and both re-implement an identical `_most_recent_run_directory` helper. These CLI shells stay as manual single-order tools; the batch orchestrator does not invoke their `main()` — it imports and calls `staging.run_staging`/`publish.promote_or_resume` itself. |
| `vicmap_acquire/inventory.py` | **NEW** | One inbox scan (`graph.iter_message_metadata`), recognizes every trusted-sender message via the modified `candidates.py`, groups by `order_id`, and classifies each order: `downloadable` (has a live-looking ready link), `expired_link` (ready email present but link presumed/verified expired), `confirmation_only` (only a confirmation email, no ready notification yet), `no_notification` (order known only from prior audit history, nothing in current scan window), `order_issue` (an "issue with your order" email present). Returns one record per order with its selected latest candidate. |
| `vicmap_acquire/audit.py` | **NEW** | The v0.2 durable audit boundary — a new psycopg-isolated module (same isolation discipline as `staging.py`/`publish.py`) owning `vicmap_audit.messages`, `.orders`, `.artifacts`, `.order_layers`, `.outcomes`. Does **not** touch the existing `vicmap_audit.staging_validation`/`.publication` tables — those stay exactly as Phase 3/4 built them. |
| `vicmap_acquire/operator_zip.py` | **NEW** | Accepts an operator-supplied zip via CLI argument or a drop-folder scan, requires the target order to already have a trusted-email-evidenced row in `vicmap_audit.orders`/`.messages` (confirmation or a now-expired ready email — never a zip with no matching mailbox history), computes SHA-256, writes a provenance sidecar with `source=operator` (extending `download.ArtifactProvenance`'s shape or adding a sibling field), and lands the file at the exact same path `download_artifact` would have used (`artifacts/Order_{id}.zip`) so `discover_order.run_discovery` is completely unaware of provenance. |
| `run_baseline.py` (or similar) | **NEW** | The batch orchestrator: takes a single-run lock, runs inventory once, iterates orders in a deterministic order, checks audit idempotency (skip if already fully published for the current artifact digest), enforces the cross-order collision hard-stop, calls acquire → discover → stage → publish as library calls with per-order try/except isolation, records an outcome row per order per stage, and finally builds the baseline report. |
| `vicmap_acquire/report.py` | **NEW** | Reads back `vicmap_audit.orders`/`.artifacts`/`.outcomes` (not the `runs/` filesystem tree — Postgres audit is the authoritative history per the project's own constraint) and assembles the one redacted baseline report: every order, its layers, status, and outstanding operator actions. Decoupled from any single run — can be regenerated at any time from durable state alone. |

## Recommended Project Structure

```
vicmap_acquire/
├── candidates.py        # MODIFIED — subject classifier, not allowlist matcher
├── graph.py              # unchanged
├── origin.py             # unchanged
├── download.py           # unchanged
├── extraction.py         # unchanged
├── discovery.py          # unchanged
├── naming.py              # unchanged
├── manifest.py            # unchanged
├── staging.py             # unchanged
├── publish.py             # unchanged
├── evidence.py            # MODIFIED — new ReasonCode/Stage entries only (additive)
├── inventory.py           # NEW — inbox-wide scan + per-order classification
├── operator_zip.py        # NEW — CLI-arg / drop-folder intake, trust-bound
├── audit.py               # NEW — vicmap_audit ledger boundary (psycopg-isolated)
└── report.py              # NEW — baseline report assembly from audit state

read_mailbox.py             # unchanged (single-order CLI kept for manual use)
discover_order.py           # unchanged
stage_order.py              # unchanged
publish_order.py            # unchanged
run_baseline.py             # NEW — batch orchestrator CLI (the fifth entry point)

db/
├── provision_vicmap_loader.sql       # unchanged
├── provision_vicmap_audit_v2.sql     # NEW — messages/orders/artifacts/order_layers/outcomes DDL + grants
└── adopt_promarker_publication.sql   # NEW, one-time — backfills a vicmap_audit.publication row for
                                       # vicmap.vmadd_address so OK0VUZ resumes instead of UNPROVEN

drop/                        # NEW, gitignored — operator-zip drop folder (name TBD in planning)
```

### Structure Rationale

- **New files stay inside `vicmap_acquire/` alongside their siblings**, matching this repo's existing convention of one boundary module per architectural concern (evidence.py, staging.py, publish.py) rather than introducing a new top-level package.
- **`run_baseline.py` sits at the repo root next to the other four CLIs**, following the established `verb_noun.py` naming and "frozen policy loaded from `vicmap.toml`, one ordered orchestration seam" shape — but it is explicitly a fifth, additive entry point, never a replacement for the other four.
- **`audit.py` is a new psycopg-importing boundary module.** The codebase-map's stated constraint "Only `vicmap_acquire/staging.py` imports psycopg (D-41)" is already stale — `publish.py` independently opens its own connections (`publish.py:_connect`, `_connect_for_audit_read`, `_connect_as_reader`). The real, still-live pattern is: *each* boundary module isolates its own driver import and defines its own typed exception hierarchy; nothing shares a connection pool or a base exception across modules. `audit.py` should follow that same discipline (its own `AuditStoreFailure` hierarchy, its own `_connect`), not try to route through `staging.py` or `publish.py`.
- **DDL lives in `db/` as a second reviewable, by-hand-run script**, matching `provision_vicmap_loader.sql`'s own pattern (D-60: no Phase 3/4 code path ever executes it; an operator runs it once as superuser). The v0.2 audit tables should follow the same append-only-grant discipline already proven for `staging_validation`/`publication` (SELECT+INSERT only, no UPDATE/DELETE, to `vicmap_loader`).

## Architectural Patterns

### Pattern 1: Batch orchestrator calls library seams directly, not CLI subprocesses

**What:** The three later stages (`discover_order.run_discovery`, `staging.run_staging`, `publish.promote_or_resume`) are already fully order-parametric functions that take an explicit config/manifest object and an injectable `event_sink`. None of the three has an order-count assumption baked into its own body — the `len(allowed_order_ids) != 1` guard lives only in each CLI's `main()`.

**When to use:** For every stage after inventory/acquire, in the batch orchestrator's per-order loop.

**Trade-offs:** In-process library calls avoid 4×N process-startup costs (Nix/Python/O365-SDK/psycopg init), keep the single-run lock and audit connection alive across the whole batch, and let per-order exception handling use the exact typed exception hierarchies these functions already raise (`ArchiveFailure`, `DiscoveryFailure`, `NamingFailure`, `ManifestFailure`, `StagingFailure`, `PublishFailure`) — no new failure taxonomy needed. The cost is that a single Python process failure (OOM, unhandled signal) can now take down an in-flight batch rather than just one CLI invocation; the single-run lock and per-order outcome recording (write *before* attempting the next stage, not just at the end) mitigate this by making a crash mid-batch resumable rather than silently incomplete.

**Example (conceptual, not literal code from the repo):**
```python
for order in inventory_result.orders:
    if audit.already_published(order.order_id, order.artifact_sha256):
        continue
    try:
        artifact = acquire_for_order(order)          # download.download_artifact or operator_zip.ingest
        manifest = discover_order.run_discovery(DiscoveryConfig(order_id=order.order_id, ...), event_sink=sink)
        collision.claim_or_hard_stop(manifest.layers, order.order_id)   # NEW cross-order check
        staging.run_staging(manifest, staging_policy, password=pw, run_timestamp=ts, ..., event_sink=sink)
        publish.promote_or_resume(manifest, publish_policy, pw, ts, digest)
        audit.record_outcome(order.order_id, "published")
    except (DownloadFailure, ArchiveFailure, DiscoveryFailure, NamingFailure,
            ManifestFailure, StagingFailure, PublishFailure) as error:
        audit.record_outcome(order.order_id, "failed", reason=error.code)
        continue   # per-order isolation — one order's failure never aborts the batch
```

### Pattern 2: Order identity travels in data objects, never in shared policy

**What:** `DiscoveryConfig.order_id`, `ImportManifest.order_id`, and the manifest's own layers are the only places order identity lives once a run begins; `StagingPolicy`/`PublishPolicy` never carry it. The batch orchestrator must preserve this — do **not** add an `order_id` field to any shared, batch-lifetime policy object, and do not reuse one `DiscoveryConfig`/manifest instance across two orders.

**When to use:** Whenever constructing the per-order objects fed into the unchanged library functions.

**Trade-offs:** Keeps the existing functions untouched (zero regression risk to v0.1's proven behavior) at the cost of the orchestrator doing slightly more per-order object construction than a "just pass order_id everywhere" design would.

### Pattern 3: Durable audit ledger as the idempotency source of truth, keyed on content not on message

**What:** The completion key for "has this order already been fully processed" should be `(order_id, artifact_sha256)`, recorded in `vicmap_audit.artifacts`/`.outcomes` — not the Graph `message_id` and not the run timestamp. Vicmap resends the same ready link across multiple recurring notification emails before it expires; two different messages can point at byte-identical content. Keying on content means a redelivered notification for an already-published artifact is recognized as already-done without needing to compare message IDs.

**When to use:** The batch orchestrator's pre-flight check per order, before acquiring anything.

**Trade-offs:** Requires computing/knowing the artifact's SHA-256 *before* deciding whether to skip the download — for the email path this means a HEAD-less check isn't enough; the cheapest option is to key the skip check on `(order_id, message_fingerprint)` from `vicmap_audit.messages` as a fast pre-download skip (identical message already fully processed), and *additionally* verify by `(order_id, sha256)` after download completes, before staging, in case two different messages under the same order happened to carry the same content. This two-stage check is worth the small extra complexity: it avoids redundant downloads for the common case (identical redelivered message) while still catching the rarer case (same content, different message) before doing any DDL.

### Pattern 4: Cross-order target-table collision as a durable claim registry, not a batch-local check alone

**What:** A new `vicmap_audit.order_layers` table with `UNIQUE(target_table)`, written once per order the first time that order successfully reaches discovery (i.e., once its manifest's target tables are known), independent of whether staging/publish for that order has completed. Before staging an order, look up each of its manifest's `target_table` values; if any is already claimed by a *different* `order_id`, hard-stop with a typed failure naming both order IDs (order_id is already an evidence-safe field per `evidence.py:_require_order_id` — this failure needs no new redaction work).

**When to use:** Immediately after `run_discovery` returns a manifest and before `staging.run_staging` is called for that order.

**Trade-offs:** A durable table (rather than only an in-memory dict scoped to one batch run) is required because the batch is meant to be resumable and because a future manual `stage_order.py`/`publish_order.py` run against a single order must also be protected — an in-memory-only check would miss a collision between today's batch and a manual operator run next week. `naming.py` itself correctly stays out of this: its collision scope is deliberately "one delivery," and widening it to open a database connection would break its proven leaf-module, no-I/O contract (naming.py:1-8).

### Pattern 5: Single-run lock via Postgres advisory lock, not a filesystem lock file

**What:** `pg_try_advisory_lock` taken by the loader connection at orchestrator startup, released automatically on connection close (including a crash) — no stale lock file to detect and clean up manually.

**When to use:** Orchestrator startup, before inventory begins.

**Trade-offs:** Ties the lock's lifetime to a live DB connection the orchestrator already needs to hold anyway (for audit writes) rather than adding a second failure mode (stale/orphaned lock file after a hard crash) that the project's existing fail-closed, no-manual-cleanup discipline (proven in the Phase 05.1 resumable-publish work) would otherwise have to re-solve from scratch.

## Data Flow

### Inventory Flow (once per batch run)

```
graph.iter_message_metadata(cutoff)   [UNCHANGED — already inbox-wide]
        ↓ every message from the trusted sender, no order filter
candidates.recognize_candidate()      [MODIFIED — subject → order_id extraction,
                                        both ready-subject formats, confirmation,
                                        and order-issue variants]
        ↓ Candidate | classification marker, per message
inventory.py: group by order_id
        ↓
inventory.py: per-order latest-by-selection_key (NOT select_candidate's global max)
        ↓
one InventoryResult: {order_id: {status, candidate?, evidence}}
```

### Per-Order Batch Flow

```
InventoryResult entry (downloadable | expired_link)
        ↓
 downloadable ──→ download.download_artifact()         [UNCHANGED]
 expired_link ──→ operator_zip.ingest() if a zip was      [NEW]
                  supplied for this order_id, else
                  recorded as an outstanding operator
                  action and skipped this run
        ↓ artifact + provenance sidecar (same path/shape either way)
discover_order.run_discovery(DiscoveryConfig(order_id=...))   [UNCHANGED]
        ↓ ImportManifest
NEW: cross-order collision claim/check against vicmap_audit.order_layers
        ↓ (hard-stop here if collision; both order IDs named)
staging.run_staging(manifest, StagingPolicy, ...)              [UNCHANGED]
        ↓ LayerValidation rows + durable staging_validation rows [UNCHANGED table]
publish.promote_or_resume(manifest, PublishPolicy, ...)        [UNCHANGED]
        ↓ PromotionResult + durable publication marker rows      [UNCHANGED table]
audit.record_outcome(order_id, run_ts, "published", ...)       [NEW table]
```

### Report Flow (end of batch, or on demand)

```
report.py reads: vicmap_audit.orders, .artifacts, .outcomes, .order_layers
        (NOT the runs/ filesystem tree — Postgres audit is authoritative)
        ↓
one redacted baseline report: every order × its layers × status ×
outstanding operator actions (expired links needing a zip, collisions
needing resolution, order-issue emails needing manual follow-up)
```

### Idempotency Key — where it lives

There is no single idempotency key today; v0.1 has two narrow, already-correct ones that must stay exactly as they are, plus one new, broader key this milestone must add:

| Scope | Key | Table | Status |
|-------|-----|-------|--------|
| One layer's staging validation | `(run_ts, manifest_digest, target_table)` | `vicmap_audit.staging_validation` | Existing — unchanged |
| One layer's publication marker | `(run_ts, manifest_digest, target_table)` | `vicmap_audit.publication` | Existing — unchanged |
| **One order's completion, across the whole batch** | **`(order_id, artifact_sha256)`** | **`vicmap_audit.artifacts` + `.outcomes` (NEW)** | **New — this is OPS-02's key** |
| Fast pre-download skip | `(order_id, message_fingerprint)` | `vicmap_audit.messages` (NEW) | New — optimization layered on top of the sha256 key, not a replacement for it |
| Target-table ownership | `target_table` (UNIQUE) → owning `order_id` | `vicmap_audit.order_layers` (NEW) | New — this is the cross-order collision registry, a different concern from re-run idempotency |

The new `(order_id, artifact_sha256)` key is deliberately **not** `(order_id, run_ts)` — a run timestamp changes every invocation and would make every re-run look like new work. It is also deliberately not `graph_message_id` alone — a redelivered identical notification, or an operator zip supplied after an email expired, must resolve to the *same* completion record as the original email-driven attempt would have, and only the artifact's own hash is invariant across all three provenance paths (email download, CLI-arg zip, drop-folder zip).

## Anti-Patterns

### Anti-Pattern 1: Reusing `select_candidate` for inventory

**What people would do:** Call the existing `candidates.select_candidate(all_candidates)` once over every message found across the whole inbox scan, assuming "select the best one" generalizes.

**Why it's wrong:** It returns exactly one `Candidate` — the single most-recently-received message across *all* orders — silently discarding every other order's candidates with no error. This would make the inbox-wide inventory look like it worked (no exception raised) while actually processing only one order per run.

**Do this instead:** Group candidates by `order_id` first (a plain dict), then apply `Candidate.selection_key`'s existing tie-break logic *within* each group. `select_candidate` stays as-is for the single-order CLI (`read_mailbox.py`), where "one order per config" makes the global max correct.

### Anti-Pattern 2: Driving the batch through subprocess calls to the four CLIs

**What people would do:** Shell out to `python read_mailbox.py --config vicmap.toml`, `discover_order.py`, `stage_order.py`, `publish_order.py` in a loop, rewriting `vicmap.toml` (or passing `--config` per order) between iterations.

**Why it's wrong:** All four CLIs' `main()` functions hard-require `len(allowed_order_ids) == 1`, so this would need 34 on-disk config variants or repeated config mutation — fragile and racy. It also pays full process/Graph-auth/psycopg-connect startup cost 4× per order and makes a single Postgres advisory lock (needed for the single-run guarantee) impossible to hold across the whole batch from one connection.

**Do this instead:** Import and call `discover_order.run_discovery`, `staging.run_staging`, `publish.promote_or_resume` directly (Pattern 1) — they already accept explicit config/manifest arguments built per order, exactly for this purpose even though nothing has exercised it yet.

### Anti-Pattern 3: Letting naming.py grow a cross-order concern

**What people would do:** Add a database connection or a module-level "seen tables" registry to `vicmap_acquire/naming.py` so it can detect collisions across orders too.

**Why it's wrong:** `naming.py` is a proven leaf module — no I/O, no imports, ast-verified as import-free (naming.py:1-8) — and every other module in this codebase depends on that guarantee staying true. Breaking it would ripple into every test that currently treats `naming.py` as a pure function library.

**Do this instead:** Keep the cross-order check as a new, separate concern (Pattern 4) that runs *after* `naming.py`'s own single-delivery collision check has already passed, using the manifest's already-computed `target_table` values as its input.

### Anti-Pattern 4: A filesystem lock file for the single-run guarantee

**What people would do:** `Path("run.lock").touch()` at startup, check-and-delete around the batch.

**Why it's wrong:** A hard crash (OOM-killed process, systemd unit killed mid-run) leaves the lock file behind, requiring manual operator cleanup before the next scheduled run — exactly the kind of unattended-operation failure mode this milestone and the daily-systemd goal are trying to eliminate.

**Do this instead:** `pg_try_advisory_lock` on the same connection the orchestrator already holds for audit writes (Pattern 5) — released automatically the moment the process exits or crashes, no cleanup step, no new failure mode.

## Integration Points

### Existing Modules That Change

| Module | Change | Why |
|--------|--------|-----|
| `vicmap_acquire/candidates.py` | `_subject_order_id` becomes a regex-based extractor supporting both ready-subject formats plus confirmation/order-issue subject recognition; `CandidatePolicy.allowed_order_ids` becomes an optional filter instead of a mandatory allowlist | Inbox-wide discovery cannot pre-enumerate order IDs the way a single-order config could |
| `vicmap_acquire/evidence.py` | Additive only — new `ReasonCode`/`Stage` entries for cross-order collision, operator-zip rejection, and any new closed failures the audit/inventory modules raise | Every existing pattern in this codebase routes failures through this closed vocabulary; new failure kinds need new closed entries, never raw text |
| `vicmap.toml` | `[mailbox] allowed_order_ids` semantics change from "the one order this config is for" to "optional include-filter, empty = all trusted-sender orders"; likely a new `[batch]` or `[operator_zip]` section for drop-folder path and lock/report settings | The single shared config file now serves both the single-order manual CLIs and the batch orchestrator — this is a config-shape decision that should be made explicit in planning, not left implicit |

### New Components

| Component | Integration point |
|-----------|--------------------|
| `vicmap_acquire/inventory.py` | Sits directly on `graph.py` + modified `candidates.py`; produces the input the orchestrator's per-order loop consumes |
| `vicmap_acquire/audit.py` | New psycopg connection boundary, parallel to (not layered on top of) `staging.py`/`publish.py`; read from by `report.py` |
| `vicmap_acquire/operator_zip.py` | Reads `vicmap_audit.orders`/`.messages` (via `audit.py`) to enforce the trust-binding rule; writes to the same `artifacts/` path `download.py` uses, so `discover_order.run_discovery` needs no awareness of it |
| `run_baseline.py` | Composes `inventory.py`, `operator_zip.py`, `audit.py`, and the three unchanged library functions; the only new caller of `discover_order.run_discovery`/`staging.run_staging`/`publish.promote_or_resume` outside their own CLIs |
| `vicmap_acquire/report.py` | Reads only from `audit.py`'s tables — has no dependency on `runs/` or `artifacts/` filesystem state, so it can be re-run independently of any batch |

### Internal Boundaries

| Boundary | Communication | Notes |
|----------|----------------|-------|
| orchestrator ↔ inventory | direct function call, one scan per batch | Not per-order — the whole point is to avoid 34 mailbox scans |
| orchestrator ↔ discover/stage/publish | direct function call, per order, in-process | Not subprocess (Anti-Pattern 2); not via the four CLIs' `main()` |
| orchestrator ↔ audit | direct function call, same DB, likely same connection reused across the batch for the advisory lock's lifetime | Audit writes should happen synchronously per stage transition, not batched at the end, so a mid-batch crash leaves an accurate partial record |
| discover/stage/publish ↔ order identity | via `DiscoveryConfig.order_id` / `ImportManifest.order_id` / manifest layers only | Never via a shared policy object (Pattern 2) |
| operator_zip ↔ audit | read-only lookup (does this order have trusted-email evidence?) before accepting a file | The one place external, non-email-sourced input is bound to the mailbox trust boundary |

## Open Question to Resolve Before Implementation

The exact subject text for the **confirmation-only** email and the **"issue with your order"** email is not present anywhere in the currently-read code or config (only the two *ready*-subject formats are known: `"Your DataShare Order {id} is ready to download"` and `"Your order #{id} is ready to download"`, per PROJECT.md's inbox snapshot). `candidates.py`'s subject classifier cannot be implemented correctly without the verbatim strings (or a verified regex) for these two additional message kinds — this should be confirmed against real inbox metadata (read-only, subject-line only, no content/links needed) during phase planning rather than guessed here.

## Dependency-Ordered Build Order

1. **Postgres audit schema extension** (`db/provision_vicmap_audit_v2.sql`): `vicmap_audit.messages`, `.orders`, `.artifacts`, `.order_layers`, `.outcomes`, append-only grants to `vicmap_loader`, matching the existing `staging_validation`/`publication` provisioning discipline. Include the one-time `db/adopt_promarker_publication.sql` backfill for `vicmap.vmadd_address` here too, since it writes into the same `vicmap_audit.publication` table/marker mechanism and should be reviewed alongside the schema that depends on it existing correctly. **Nothing else can be built or tested against real state before this exists.**
2. **`vicmap_acquire/audit.py`**: typed CRUD boundary over the new tables (its own connection, its own `AuditStoreFailure` hierarchy, mirroring `staging.py`'s `_connect`/preflight pattern). Needed before anything can durably record state.
3. **`candidates.py` subject-classifier rework** (resolving the Open Question above first): regex-based order_id + message-kind extraction, `allowed_order_ids` loosened to an optional filter. This blocks inventory.
4. **`vicmap_acquire/inventory.py`**: one-scan, per-order-grouped classification, built on (3). Independently testable against fixture mailbox metadata without touching the database.
5. **Cross-order collision check** (a small new module or a function added to `audit.py`, wrapping `order_layers`): depends on (1)/(2); independently testable against a manifest fixture plus a fake audit store.
6. **`vicmap_acquire/operator_zip.py`**: depends on (1)/(2) for the trust-binding lookup and on (4) for knowing which orders are legitimately expired/no-link. Can be built and tested in parallel with (5).
7. **`run_baseline.py`** (the batch orchestrator): composes (4), (5), (6), the single-run advisory lock, and the three unchanged library functions (`run_discovery`/`run_staging`/`promote_or_resume`) called directly. This is the integration point — it depends on everything above being in place.
8. **`vicmap_acquire/report.py`**: depends on (1)/(2) and benefits from (7) having produced real audit rows to validate against, but its query logic can be developed and unit-tested against synthetic audit fixtures independently of a real batch run.
9. **Idempotent re-run verification pass**: not new code so much as a dedicated test/verification slice confirming (7)'s pre-flight `(order_id, artifact_sha256)` check actually skips already-published orders and that a crash mid-batch (simulated) leaves state the next run can resume from cleanly — this is OPS-02's explicit acceptance criterion and deserves its own verification step at the end of the build, after (7) exists to exercise.

## Sources

- Direct reading of this repository at commit `ec62ae4` (2026-09-30): `vicmap_acquire/candidates.py`, `graph.py`, `naming.py`, `staging.py`, `publish.py` (defs enumerated), `evidence.py` (Stage/ReasonCode enums), `download.py` (failure classes); `read_mailbox.py`, `discover_order.py`, `stage_order.py`, `publish_order.py`; `vicmap.toml`; `db/provision_vicmap_loader.sql`.
- `.planning/PROJECT.md` (v0.2 milestone target features, inbox snapshot, key decisions/context notes on the pre-marker `vicmap.vmadd_address` table and OPS-01/OPS-02 scope).
- `.planning/codebase/ARCHITECTURE.md` and `STRUCTURE.md` (2026-09-22 baseline) — used as a starting map and explicitly corrected above where stale (the stated "only staging.py imports psycopg" constraint; publish.py already has its own connections).

---
*Architecture research for: Vicmap → PostGIS batch ETL pipeline, v0.2 Load All Layers milestone*
*Researched: 2026-09-30*
