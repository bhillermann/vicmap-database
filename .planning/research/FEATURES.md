# Feature Research

**Domain:** Inbox-driven batch data-delivery baseline pipeline (multi-order geospatial ingestion, extending an existing single-order trusted-mail pipeline)
**Researched:** 2026-09-30
**Confidence:** MEDIUM — project requirements and existing v0.1 architecture (PROJECT.md, v0.1-REQUIREMENTS.md) are HIGH confidence primary sources; general batch/idempotency/provenance patterns below are corroborated by widely-used, uncontroversial industry practice (AWS SQS partial-batch-failure reporting, CDC initial-snapshot/backfill conventions, ETL idempotency guidance) but the supporting web sources themselves are LOW-confidence generic web search results, not curated docs — treat the *pattern names* as reliable, the *citations* as illustrative only.

## Feature Landscape

### Table Stakes (Users Expect These)

For a system whose job is "turn every trusted order in an inbox into a verified PostGIS baseline," these are non-negotiable — the milestone goal statement in PROJECT.md already names all of them.

| Feature | Why Expected | Complexity | Notes |
|---------|--------------|------------|-------|
| Inbox-wide order inventory (no lookback window, no allowlist) | A "baseline of every order" is meaningless if discovery is still scoped to one allowlisted order (`OK0VUZ`) or a 15-day window — v0.1's `lookback_days`/`allowed_order_ids` config must be widened, not just reused | MEDIUM | Extends MAIL-02; must still enforce the DKIM/DMARC/compauth trust boundary per message, just over the whole inbox instead of a filtered slice |
| Latest-ready-notification selection per order | Vicmap sends confirmation-then-ready-then-possibly-another-ready per order; loading a stale link instead of the newest one produces wrong data silently | MEDIUM | Both ready-subject formats ("There was an issue with your DataShare Order <ID>" issue variant and "Your order #<ID> is ready to download" variant) must be recognised as the same semantic event type, not treated as two features |
| Per-order classification (downloadable / expired / no-ready / order-issue) | Operator cannot triage 34 orders by reading raw emails; the pipeline must reduce inbox state to 4 known outcomes before doing anything else | LOW–MEDIUM | Pure derivation from inventory + latest-selection; no new trust surface. Inbox snapshot already shows all four states occur: 19 recurring (downloadable), 13 single-2026-08-19 (likely expired), 2 confirmation-only (no-ready: `E5H4XZ`, `L8I5KJ`), 1 order-issue email |
| Batch run: acquire → discover → stage → publish per order | The existing v0.1 pipeline already proves this sequence for one order; the baseline milestone's job is to run it N times safely, not redesign it | LOW (reuse) | Genuinely low complexity because v0.1 already hardened each stage; the new complexity lives in orchestration, not in acquire/discover/stage/publish themselves |
| Per-order failure isolation in the batch | One order's bad geodatabase, collision, or network hiccup must not block the other ~33 orders from loading | MEDIUM | Standard "continue on error, report per-item outcome" batch pattern (cf. AWS SQS `batchItemFailures` reporting) — each order's failure must be captured, not swallowed or fatal to the run |
| Cross-order target-table collision hard-stop | v0.1 only hard-stopped collisions *within* one order's manifest; at inbox scale, two different orders can normalize to the same `snake_case` table name and must not silently overwrite each other | MEDIUM–HIGH | Requires a run-scoped (or durable) table-name registry checked before any order in the batch publishes; must name **both** colliding orders in the stop, per PROJECT.md |
| Durable Postgres audit records (OPS-01) | Journal logs alone can't answer "what happened to order X on run Y" across 34 orders and repeat runs; this is the explicit OPS-01 requirement | MEDIUM | Natural extension of the existing `vicmap_audit.staging_validation` / `publication` tables to also record message, order, artifact, and per-order outcome rows |
| Idempotent re-runs (OPS-02) | Daily/manual re-runs over the same 34-order inbox must not re-download, re-stage, or re-publish unchanged orders | MEDIUM–HIGH | See Idempotency Key Design below — this is the single highest-leverage design decision in the milestone |
| Single-run lock | Two overlapping batch invocations (operator re-runs while a prior run is still mid-batch) must not interleave writes to the same audit/staging state | LOW–MEDIUM | Simple advisory-lock or marker-row pattern; deferred concurrent-run locking was already flagged as a v0.1 gap (see Key Decisions in PROJECT.md) |
| Legacy-table adoption (`vicmap.vmadd_address` pre-marker backfill) | Without this, `OK0VUZ`'s own recurring updates fail closed as UNPROVEN forever, which defeats the baseline goal for the one order already proven live | MEDIUM | Must insert a synthetic/backfilled `vicmap_audit.publication` marker row referencing the table's real live `pg_class` OID before the batch run touches it — this is a **blocking dependency**, not a nice-to-have |
| One redacted baseline report | The milestone's deliverable is explicitly "one redacted baseline report covering every order, its layers, status, and outstanding operator actions" | LOW–MEDIUM | Aggregation over the audit tables already required by OPS-01; no new data collection, just a rollup view/render, consistent with v0.1's EVID-01 redacted-JSON pattern |
| Operator-supplied artifact ingestion (CLI arg + drop folder), gated on trusted-email evidence | 13 of 34 orders have only an expired link; without an operator path those orders can never reach baseline | MEDIUM–HIGH | The gate is the hard part: a zip must only be accepted for an order that has an existing trusted, DKIM/DMARC-verified email evidencing it — an operator cannot bootstrap an order the mailbox never trust-confirmed. This preserves the sender-allowlist trust boundary that is this project's whole security model |
| Operator-supplied provenance + SHA-256 recording | Auditors must be able to tell "this table came from a live download" apart from "this table came from a file an operator dropped on disk" | LOW | Same audit schema as automated downloads, with a `provenance` discriminator (`automated` vs `operator_supplied`) and the file's SHA-256 recorded either way |

### Differentiators (Competitive Advantage)

Not required to hit the milestone goal, but materially improve trust, operator effort, or long-term reuse of the work — and align with the project's Core Value (correct data reaching PostGIS without exposing partial/duplicate loads).

| Feature | Value Proposition | Complexity | Notes |
|---------|-------------------|------------|-------|
| Composite idempotency key: `(order_id, artifact_sha256)` rather than order-id-only or message-id-only | Order-id-only idempotency would silently skip a legitimate re-delivery with genuinely new data under the same order number; message-id-only would treat every new ready-email as novel even when the underlying artifact is byte-identical. The composite key gets both "skip true duplicates" and "reload true changes" right | MEDIUM | This is the key design decision that separates a correct baseline from a subtly-wrong one — worth calling out explicitly in the roadmap as its own concern, not folded silently into OPS-01/OPS-02 |
| Actionable per-order report rows ("operator action: drop a zip for order X, evidenced by message Y") rather than a bare status enum | Reduces the 13-expired-order backlog from "operator re-reads the report and cross-references emails" to "operator reads one line per order and acts" | LOW | Cheap once the classification + report exist; mostly a rendering/wording choice |
| Drop-folder ingestion in addition to CLI argument | Lowers friction for an operator handling up to 13 expired orders in one sitting — no need to construct 13 separate CLI invocations with correct order IDs | LOW–MEDIUM | Must still validate filename-to-order association carefully (a mis-named drop-folder file must not silently attach to the wrong order); CLI-arg path remains the unambiguous fallback |
| Report reuses the same audit tables that drive idempotency (no side-channel report generator) | Guarantees the report can never drift from the state that actually governs re-run behaviour — a self-consistent source of truth | LOW | Natural consequence of building OPS-01 audit tables well; flag as a design constraint on the report phase rather than a separate feature |
| Precise dual-order naming in the cross-order collision hard-stop | A collision message that names only one order forces the operator to go hunting for the other; naming both closes the loop in one read | LOW | Explicitly requested in PROJECT.md — worth verifying as an acceptance criterion, not just an implementation detail |

### Anti-Features (Commonly Requested, Often Problematic)

Each of these looks like a natural next step for an "inbox-wide baseline" but would violate this project's established trust boundary, scope, or architecture.

| Feature | Why Requested | Why Problematic | Alternative |
|---------|---------------|------------------|-------------|
| Mailbox folders/flags as processing state (e.g. move to "Processed" folder, mark read) | Feels like free, visible progress tracking across 34 orders | PROJECT.md explicitly rules this out — mutable mailbox metadata can't represent artifact/layer-level outcomes and is not durable audit state; a support agent or the vendor could alter it out-of-band | Postgres audit records (OPS-01) remain the sole source of processing truth; mailbox is read-only evidence, never state |
| Accepting an operator-supplied zip for an order with no trusted email evidence at all | Seems convenient — "just let the operator load any zip for any table" for orders the pipeline hasn't seen | Breaks the entire sender-allowlist + DKIM/DMARC trust model this project is built on; an operator (or anyone with filesystem access) could inject arbitrary spatial data into `vicmap` schema tables with no vendor-authenticated provenance | Operator-supplied ingestion stays hard-gated: an order must already appear in the trusted inbox inventory (even if its link is expired) before a zip for it is accepted |
| Automatically re-requesting or "refreshing" an expired download link (e.g. scripted re-triggering of the vendor portal) | Would close the loop on the 13 expired orders without operator involvement | No evidenced, authenticated mechanism exists for this in-scope; attempting it risks acting outside the authorized bounded-hop download path that is this project's security boundary | Flag as expired, route to operator-supplied zip path — a human already has legitimate account access to the vendor portal |
| Incremental upserts / diffing between deliveries (EXT-02) | Tempting to "optimize" once loading 34 orders repeatedly | Stable source keys, deletion semantics, and schema-evolution behaviour are explicitly not yet established (still Future Requirements in v0.1); building this now compounds risk in a milestone that's already widening trust scope | Keep complete-snapshot replace-via-staging (already proven in v0.1) for every order in this milestone; revisit EXT-02 only after baseline is stable |
| Schema/CRS/geometry/extent drift detection between deliveries (OPS-04) | Feels natural to bundle with "loading every order's latest delivery" | It's explicitly a separate Future Requirement, not part of v0.2's goal; adding it now expands the milestone's blast radius (34 orders × drift rules) before the simpler baseline is proven | Defer to a dedicated OPS-04 milestone once recurring reloads are routine and drift patterns are observed |
| Unattended systemd scheduling / daily cron for the batch (OPS-05) | "We're already running the whole inbox, why not automate it" | Explicitly deferred per milestone scope; unattended operation needs failure notification, retry policy, and concurrent-run protection matured first — this milestone only builds the single-run lock, not the full operational hardening | Ship the batch as an operator-triggered CLI first; automate scheduling once OPS-01/OPS-02/single-run-lock have survived a few manual runs |
| A pluggable multi-vendor/format ingestion framework (EXT-01) | "While we're generalizing to many orders, why not generalize to many vendors too" | PROJECT.md explicitly rejects a general-purpose ETL framework before a second real vendor exists — premature abstraction against a sample size of one vendor | Keep the Vicmap-specific email/format assumptions hard-coded; revisit only when a second vendor is actually contracted |
| A UI/dashboard for the baseline report | 34 orders feels like "enough" to warrant a dashboard | PROJECT.md explicitly defers any management UI; a redacted JSON/markdown report matches the existing EVID-01 evidence pattern and audience (one operator, not a team) | One redacted report file, same shape as v0.1's `summary.json`/evidence pattern, extended to cover all orders |

## Feature Dependencies

```
Inbox-wide order inventory (extends MAIL-02, still DKIM/DMARC-gated)
    └──requires──> Latest-ready-notification selection per order
                       └──requires──> Per-order classification (downloadable/expired/no-ready/issue)
                                          ├──requires──> Operator-supplied artifact ingestion (gated on trusted evidence)
                                          └──requires──> Batch run (acquire→discover→stage→publish per order)
                                                             ├──requires──> Per-order failure isolation
                                                             ├──requires──> Cross-order table-collision hard-stop
                                                             ├──requires──> Durable Postgres audit records (OPS-01)
                                                             │                  └──requires──> Idempotent re-runs (OPS-02)
                                                             │                                     └──enhances──> Single-run lock
                                                             └──requires──> Legacy-table adoption (vmadd_address pre-marker)
                                                                                [BLOCKING: must land before OK0VUZ is
                                                                                 re-touched by the batch, else it fails
                                                                                 closed as UNPROVEN]

One redacted baseline report ──requires──> {classification, audit records, batch outcomes} all existing first

Operator-supplied provenance + SHA-256 recording ──enhances──> Operator-supplied artifact ingestion

Composite idempotency key (order_id, artifact_sha256) ──conflicts──> order-id-only or message-id-only keys
    (order-id-only under-reloads genuine re-deliveries; message-id-only over-reloads unchanged artifacts)
```

### Dependency Notes

- **Legacy-table adoption is a blocking dependency, not a parallel track.** Per PROJECT.md's Key Decisions, `vicmap.vmadd_address` predates the publication marker and "fails closed as UNPROVEN" on any re-run. If the batch run processes `OK0VUZ` before the adoption backfill lands, the one order already proven live in v0.1 becomes the first casualty of the baseline milestone. This should be an early phase, ideally before or alongside the first real batch run.
- **Idempotency key design gates OPS-01/OPS-02 correctness, not just their existence.** Building durable audit tables (OPS-01) and calling re-runs "idempotent" (OPS-02) is necessary but not sufficient — the *key* those tables are keyed on determines whether the system is actually correct. A key on order ID alone cannot distinguish "nothing changed" from "this order re-delivered a different geodatabase under the same order number," which Vicmap's own confirmation→ready→ready cycle can produce. Recommend keying durable outcomes on `(order_id, artifact_sha256)`, with the message ID retained only as an audit-trail pointer to which email evidenced that artifact — never as the dedup key itself.
- **Per-order failure isolation enables — and is required by — the batch run at all.** Without it, a single malformed order (e.g., the one order-issue email, or a geodatabase with a naming collision) turns a 34-order baseline attempt into a single all-or-nothing failure, which directly contradicts "per-order failure isolation" already named as a target feature.
- **Cross-order collision hard-stop must exist before any order in the batch publishes, not after the batch completes.** If order A publishes a table that order B would also normalize to, and the check runs only at end-of-batch, A's data is already live and wrong-looking before the operator is told. The registry check belongs in the publish step itself, order by order, not as a post-hoc batch-level audit.
- **The report depends on everything else being real, not simulated.** Because the report is explicitly meant to be the operator's single source of "what needs action," it should be generated by querying the same OPS-01 audit tables that drove the run — never a separately-maintained summary that could drift from actual state.

## Idempotency Key Design (direct answer to the milestone question)

Recommended shape, informed by general ETL idempotency practice (prefer stable business/content keys over transient identifiers) and this project's own architecture:

| Layer | Key | Why |
|-------|-----|-----|
| Mail-evidence dedup ("have I already looked at this notification?") | Graph message ID | Cheap, stable per message, but **must not** be the durable idempotency key for load outcomes — a new message ID arrives on every re-notification even when the artifact is unchanged |
| Order-level classification ("what is this order's current state?") | Order ID (e.g. `OK0VUZ`) | Order ID is the stable business key Vicmap itself uses across an order's lifetime updates; classification (downloadable/expired/no-ready/issue) is naturally scoped to it |
| Load/publish outcome ("has this exact delivery already been loaded?") | **Composite: `(order_id, artifact_sha256)`** | Order ID alone cannot tell a genuine content change apart from noise; artifact checksum alone loses the order association and can't drive per-order reporting or collision naming. The pair gives correct dedup (same order + same checksum = skip, already published) *and* correct reload (same order + new checksum = new publish) |
| Operator-supplied artifact | Same `(order_id, artifact_sha256)` shape, plus a `provenance='operator_supplied'` discriminator | Keeps operator-supplied and automated loads in one audit schema and one idempotency model — an operator re-dropping the same zip a second time is correctly recognized as a no-op |

This directly satisfies the project's own stated Idempotency constraint ("Persist message, order, artifact, checksum, and load outcomes in Postgres — daily retries must not duplicate completed work") — all five identifiers it names map onto this key design rather than being redundant fields.

## Legacy-Table Adoption — Expected Behaviour (direct answer to the milestone question)

Standard practice for bringing a pre-existing table under a new tracking/marker regime (the CDC "initial snapshot" convention) is: record a one-time baseline marker at adoption time that stands in for "this table's current state is already accounted for," so future comparisons run against that marker rather than treating the table as never-seen. Applied here:

1. Confirm `vicmap.vmadd_address`'s current live `pg_class` OID (the same proof mechanism v0.1 already uses for resume).
2. Insert a backfilled `vicmap_audit.publication` marker row for that layer referencing the confirmed OID, dated either to the v0.1 publish event or to the adoption run — whichever the audit design prefers, but it must be an explicit, reviewable backfill action, not silent.
3. From that point, `OK0VUZ`'s future recurring updates are re-runs against a known-provable prior state instead of failing closed as UNPROVEN.

This should be a small, reviewable, one-time script/migration — not a generalized "adopt any legacy table" tool (that generalization is exactly the kind of premature-abstraction anti-feature this project has already declined to build for WFS cleanup, per EXT-03).

## MVP Definition

### Launch With (v0.2)

Everything PROJECT.md already names as the v0.2 target feature set — none of it is separable without missing the milestone goal.

- [ ] Inbox-wide order inventory + latest-ready-notification selection, both subject formats recognised — the discovery surface the rest of the milestone depends on
- [ ] Per-order classification (downloadable / expired / no-ready / order-issue) — the triage step operators and the report depend on
- [ ] Legacy-table adoption for `vicmap.vmadd_address` — blocking prerequisite for `OK0VUZ` to publish again at all
- [ ] Batch run (acquire→discover→stage→publish) with per-order failure isolation — the actual loading work, reusing v0.1's proven per-order pipeline
- [ ] Cross-order table-collision hard-stop naming both orders — prevents silent wrong-table overwrites at inbox scale
- [ ] Durable Postgres audit records (OPS-01) keyed on `(order_id, artifact_sha256)`, idempotent re-runs (OPS-02), single-run lock — correctness and safety of repeated batch execution
- [ ] Operator-supplied zip ingestion (CLI arg + drop folder), gated on trusted-email evidence, recorded with `operator_supplied` provenance + SHA-256 — the only way the 13 expired-link orders reach baseline
- [ ] One redacted baseline report covering every order, its layers, status, and outstanding operator actions — the milestone's actual deliverable

### Add After Validation (v0.2.x)

- [ ] Schema/CRS/geometry/extent drift detection (OPS-04) — trigger: once recurring reloads are routine across the 19 recurring orders and real drift incidents (or near-misses) are observed
- [ ] Failure notification email + systemd scheduling (OPS-05) — trigger: once the batch has been run manually a handful of times without surprises and unattended operation becomes the actual next need

### Future Consideration (v2+)

- [ ] Incremental feature upserts (EXT-02) — defer until complete-snapshot replacement is demonstrably too slow/expensive at real data volumes; stable source keys and deletion semantics aren't established yet
- [ ] Pluggable multi-vendor delivery ingestion (EXT-01) — defer until a second real vendor is contracted; no evidence yet that generalizing beyond Vicmap's email/format conventions is warranted
- [ ] Automated retention/cleanup tooling (EXT-03) — defer until legacy-table buildup recurs; v0.1 found no WFS tables left to clean when it checked

## Feature Prioritization Matrix

| Feature | User Value | Implementation Cost | Priority |
|---------|------------|---------------------|----------|
| Inbox-wide order inventory + latest-delivery selection | HIGH | MEDIUM | P1 |
| Per-order classification (4 states) | HIGH | LOW–MEDIUM | P1 |
| Legacy-table adoption (`vmadd_address` pre-marker) | HIGH (blocking) | MEDIUM | P1 |
| Batch run with per-order failure isolation | HIGH | LOW (reuse) | P1 |
| Cross-order collision hard-stop | HIGH | MEDIUM–HIGH | P1 |
| Durable audit (OPS-01) + idempotent re-runs (OPS-02) with composite key | HIGH | MEDIUM–HIGH | P1 |
| Single-run lock | MEDIUM | LOW–MEDIUM | P1 |
| Operator-supplied zip ingestion, evidence-gated, with provenance+SHA-256 | HIGH | MEDIUM–HIGH | P1 |
| One redacted baseline report | HIGH | LOW–MEDIUM | P1 |
| Actionable per-order report wording | MEDIUM | LOW | P2 |
| Drop-folder ingestion convenience | MEDIUM | LOW–MEDIUM | P2 |
| Drift detection (OPS-04) | MEDIUM | MEDIUM–HIGH | P3 |
| systemd/failure email (OPS-05) | MEDIUM | MEDIUM | P3 |
| Incremental upserts (EXT-02) | LOW (now) | HIGH | P3 |
| Multi-vendor framework (EXT-01) | LOW (now) | HIGH | P3 |

**Priority key:**
- P1: Must have for this milestone — directly named in PROJECT.md's v0.2 target features
- P2: Should have, meaningfully improves the milestone's usability, add if time allows within v0.2
- P3: Explicitly deferred Future Requirements — do not pull into v0.2 scope

## Competitor Feature Analysis

Not applicable in the conventional sense — this is an internal operational pipeline for one organization's own data delivery, not a market product with competitors. The relevant comparison is instead against general industry patterns for the same problem class (batch data-delivery baselining), summarized inline above rather than as a vendor-comparison table:

| Pattern | Industry Convention | Our Approach |
|---------|---------------------|--------------|
| Idempotency key | Stable natural/business key, or deterministic content hash when no natural key exists | Composite `(order_id, artifact_sha256)` — combines both conventions since Vicmap provides a stable order ID but content can change under it |
| Partial-batch failure | Per-item try/catch with explicit per-item outcome reporting (e.g. AWS SQS `batchItemFailures`) | Per-order try/catch through acquire→discover→stage→publish, outcome recorded per order in Postgres audit tables |
| Legacy adoption into new tracking | CDC "initial snapshot" / baseline marker before incremental tracking begins | One-time backfilled `vicmap_audit.publication` marker for `vmadd_address` referencing its live OID |
| Manual/operator-supplied data alongside automated ingestion | Manual inputs stamped with the same provenance metadata (source, timestamp, checksum) as automated ones | `provenance='operator_supplied'` discriminator + SHA-256, same audit schema as automated downloads, still gated on trusted-email evidence |

## Sources

- [PROJECT.md](../PROJECT.md) and [v0.1-REQUIREMENTS.md](../milestones/v0.1-REQUIREMENTS.md) — primary sources for this milestone's actual scope, constraints, and existing architecture (HIGH confidence)
- General ETL idempotency pattern guidance (LOW confidence, generic web search, used only to corroborate uncontroversial industry convention): [How to make your data pipeline idempotent](https://medium.com/@iamanjlikaur/ensuring-idempotency-in-data-ingestion-pipelines-33301cf917fb), [Core Data Engineering: Idempotency](https://www.arecadata.com/core-data-engineering-concepts-idempotency/)
- Partial-batch failure isolation pattern (LOW confidence, generic web search): [SQS Batch Processing With Reporting Batch Item Failures](https://betterprogramming.pub/sqs-batch-processing-with-reporting-batch-item-failures-6c405c852401), [At-Least-Once Batch Consumers: Handling Partial Failures and Retries](https://oneuptime.com/blog/post/2026-07-22-at-least-once-batch-consumers/view)
- Manual/operator-supplied artifact provenance alongside automated pipelines (LOW confidence, generic web search): [Automate web-sourced document ingestion, provenance tracking](https://github.com/MinionTech/vexilon/issues/695)
- Legacy-table/baseline adoption via CDC initial-snapshot convention (LOW confidence, generic web search): [Snapshots & Backfilling - Streamkap Docs](https://docs.streamkap.com/snapshots), [What is Change Data Capture?](https://www.databricks.com/blog/what-is-change-data-capture)

---
*Feature research for: Vicmap Database v0.2 Load All Layers*
*Researched: 2026-09-30*
