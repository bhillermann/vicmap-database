# Project Research Summary

**Project:** Vicmap Database
**Domain:** Batch-orchestrated, fail-closed geospatial ETL pipeline (inbox-driven Vicmap to PostGIS baseline)
**Researched:** 2026-09-30
**Confidence:** HIGH

## Executive Summary

v0.2 "Load All Layers" turns v0.1's proven single-order pipeline (four sequential CLIs: acquire, discover, stage, publish, hard-asserted to exactly one allowed_order_ids entry) into an inbox-wide batch baseline covering all 34 real orders currently in automations@vegetationlink.com.au. The correct approach, confirmed by direct code reading, is additive, not a rewrite: run_discovery, run_staging, and promote_or_resume are already order-parametric functions with no order-count assumption baked into their bodies; only each CLI's main() hard-stops at one order. A new fifth entry point (run_baseline.py) calls these three functions directly, in-process, per order, fed by a new one-scan inbox inventory step (inventory.py) and guarded by a new Postgres audit ledger (audit.py) extending the existing vicmap_audit schema. No new runtime dependencies are needed anywhere in this milestone - stdlib (urllib.parse, datetime, hashlib, pathlib) plus the already-pinned psycopg 3.3.4 and python-o365 2.1 cover every new capability.

The measured full-inbox scan (2026-09-30, read-only metadata only) resolves what was previously an open research question: exact subject text for all message kinds now exists (confirmation, ready x2 formats, order-issue, one untrusted-sender "cancelled" email to report-only, one irrelevant verification-code email), and the real order mix is known - 19 recurring/downloadable, 13 likely-expired-single-notification, 2 confirmation-only, 34 total. Combined with the orchestrator's captured user decisions (operator zips via CLI arg AND drop folder; per-order publish transactions with failure isolation; cross-order collisions hard-stop naming both orders; confirmation-only/issue orders reported, not processed; all current orders already EPSG:7899; OPS-04/OPS-05/download-resume/ICSM-grid/DB-bootstrap explicitly deferred), scope is now unusually well-bounded for a v0.2 kickoff.

The dominant risk, surfaced consistently across all four research files, is scope-collapse from reusing single-order primitives unchanged: candidates.select_candidate() returns one global max across the whole inbox if not first grouped by order_id (would silently process only 1 of 34 orders); naming.py's collision check is correctly scoped to one manifest and must not be stretched to cover cross-order collisions itself (a new durable order_layers registry is needed instead); and the presigned-S3-URL expiry check must be computed offline from X-Amz-Date/X-Amz-Expires query parameters, never inferred from a generic download failure. A second, structurally important risk is trust-boundary erosion: operator-supplied zips must never be accepted for an order without a pre-existing trusted, DKIM/DMARC-verified email on record. Mitigation for both risk classes is already designed at the pattern level in ARCHITECTURE.md and PITFALLS.md; the roadmap's job is to sequence phases so these patterns are built before they're needed.

## Key Findings

### Recommended Stack

Zero new dependencies - no flake.nix changes. Every v0.2 capability reuses stdlib plus the two libraries this project already pins.

Core technologies:
- urllib.parse + datetime (stdlib) - offline SigV4 presigned-URL expiry classification (X-Amz-Date/X-Amz-Expires parsed without any network round trip); avoids the false-403 trap of HEAD-probing a GET-signed URL
- psycopg 3.3.4 (pinned, existing) - pg_try_advisory_lock/pg_advisory_unlock session-level single-run lock (releases automatically on crash/connection-close, no stale-lock cleanup) plus plain parameterized SQL for the new OPS-01 audit tables
- Idempotent hand-written SQL files run once via psql - same convention as db/provision_vicmap_loader.sql; no migration framework, no ORM
- python-o365 2.1 (pinned, existing) Query/get_messages(limit=None, batch=999) - already follows Graph's @odata.nextLink pagination and self-throttles; proven sufficient for the ~233-message full-inbox scan the orchestrator already measured successfully
- hashlib/pathlib (stdlib) - SHA-256 provenance and drop-folder enumeration for operator-supplied zips, reusing download.py/evidence.py's existing provenance sidecar shape

What NOT to use: boto3, APScheduler/Celery (single-process daily batch, not distributed workers, and explicitly deferred), Alembic/any ORM, watchdog/inotify (drop-folder checked once per run), requests.head() against a GET-presigned URL (returns a false 403).

### Expected Features

Must have (table stakes, all P1, all directly named in PROJECT.md):
- Inbox-wide order inventory, no lookback window, no allowlist - both ready-subject formats recognised
- Latest-ready-notification selection per order (not globally)
- Per-order classification: downloadable / expired-link / no-ready-notification / order-issue
- Legacy-table adoption for vicmap.vmadd_address (blocking prerequisite - OK0VUZ fails closed as UNPROVEN otherwise)
- Batch run (acquire to discover to stage to publish) with per-order failure isolation
- Cross-order target-table collision hard-stop naming both orders
- Durable Postgres audit records (OPS-01) plus idempotent re-runs (OPS-02) keyed on (order_id, artifact_sha256), plus single-run lock
- Operator-supplied zip ingestion (CLI arg + drop folder per user decision), hard-gated on pre-existing trusted-email evidence, tagged provenance=operator_supplied with SHA-256
- One redacted baseline report covering every order, layers, status, outstanding operator actions

Should have (P2, cheap once P1 exists): actionable per-order report wording ("drop a zip for order X"); drop-folder convenience alongside CLI arg (already a settled user decision).

Defer (explicitly out of v0.2, confirmed by user decisions): drift detection (OPS-04), systemd scheduling + failure email (OPS-05), download resume, ICSM grid (999.1), DB bootstrap (999.2), incremental upserts (EXT-02), multi-vendor framework (EXT-01), any UI/dashboard.

### Architecture Approach

Additive, not a rewrite: a fifth CLI (run_baseline.py) composes new modules (inventory.py, audit.py, operator_zip.py, report.py) around the three existing order-parametric library functions, calling them directly in-process (never via subprocess/CLI, never by mutating vicmap.toml per order). The four existing single-order CLIs remain unchanged for manual/ad-hoc use.

Major components:
1. inventory.py (NEW) - one mailbox scan via unchanged graph.iter_message_metadata, groups recognized candidates by order_id (never reuses select_candidate()'s global-max directly), classifies each order into one of the four states
2. candidates.py (MODIFIED) - subject recognition becomes a regex-based classifier for both ready formats plus confirmation/order-issue, extracting order_id from the subject rather than matching a pre-known allowlist; allowed_order_ids becomes an optional narrowing filter
3. audit.py (NEW) - psycopg-isolated boundary over new vicmap_audit.messages/orders/artifacts/order_layers/outcomes tables, mirroring staging.py/publish.py's own-connection, own-exception-hierarchy discipline; sole idempotency/collision source of truth
4. operator_zip.py (NEW) - CLI-arg plus drop-folder intake, reads audit.py to enforce the trust-binding rule before accepting a file, lands artifacts at the same path download_artifact would use so discover_order.run_discovery needs no provenance awareness
5. run_baseline.py (NEW) - the orchestrator: single-run advisory lock, inventory, per-order loop (idempotency check, acquire, cross-order collision claim, stage, publish, record outcome, isolated try/except), report
6. report.py (NEW) - reads only from audit.py's durable tables (never runs/ or provenance files directly) to assemble the one redacted baseline report

### Critical Pitfalls

1. Treating the single-order design as "just wrap it in a loop" - select_candidate(), discover_order.py/publish_order.py's len(allowed_order_ids)!=1 asserts, and _subject_order_id's exact-match recognizer all assume one pre-known order. Fix: group-by-order-id before selection; call run_discovery/run_staging/promote_or_resume directly with per-order objects, never via CLI subprocess with mutated config.
2. Guessing link expiry by attempting the download - conflates a genuinely expired presigned URL with a transient network error or trust-boundary rejection. Fix: parse X-Amz-Date/X-Amz-Expires offline first; only a confirmed expiry signal (or the specific AccessDenied/"Request has expired" 403 body) triggers the operator-zip path.
3. Cross-order collision detection scoped like the existing per-manifest check - naming.py is correctly scoped to one delivery and must stay a pure, no-I/O leaf module; a separate durable order_layers registry (unique on target_table) must run before any order's staging begins, checked against the whole batch's combined target-table set plus prior published tables.
4. A single "the batch failed" outcome instead of per-order isolation - one order's staging/publish failure must not abort the other 33; outcomes must be recorded durably (Postgres, not just logs) as each order completes, so a killed batch is resumable.
5. Operator-supplied zips quietly becoming a second, weaker trust path - must be hard-gated on a pre-existing trusted DKIM/DMARC-verified email record for that order, with provenance_source distinct at both schema and report level; never accepted for an order with no trusted mailbox history at all.
6. Adopting vicmap.vmadd_address by loosening the fail-closed check rather than proving it - the marker row must be backed by independent re-verification of live table state (OID, schema, row count), not a synthetic backfill that reopens the WINDOWS #16 unprovable-state risk for a real 4.2M-row production table.

## Implications for Roadmap

Based on research (architecture's dependency-ordered build order, pitfalls' phase mapping, and features' dependency graph all converge on the same sequence), suggested phase structure:

### Phase 1: Audit Schema and Legacy Adoption
Rationale: Nothing else can be built or tested against real durable state before this exists; legacy-table adoption is a blocking dependency - if the batch touches OK0VUZ before this lands, v0.1's one proven-live order becomes the first casualty of v0.2.
Delivers: db/provision_vicmap_audit_v2.sql (messages/orders/artifacts/order_layers/outcomes, append-only-plus-status-update grants matching staging_validation/publication discipline) and db/adopt_promarker_publication.sql (one-time, independently-verified marker backfill for vicmap.vmadd_address).
Addresses: OPS-01 (durable audit), legacy-table adoption feature.
Avoids: Pitfall 9 (adoption weakening the fail-closed check) and Pitfall 8 (a new idempotency key that ignores existing markers) by designing the schema as an extension of, not a parallel to, existing vicmap_audit tables.

### Phase 2: Audit Boundary Module
Rationale: Needed before anything can durably record state; keeps the "each boundary module isolates its own driver import" convention (staging.py, publish.py) intact.
Delivers: vicmap_acquire/audit.py - typed CRUD boundary, own connection, own AuditStoreFailure hierarchy.
Uses: psycopg 3.3.4 advisory-lock functions, parameterized SQL.
Implements: Architecture Pattern 3 (content-keyed idempotency source of truth) and Pattern 5 (session-level advisory lock).

### Phase 3: Inbox Discovery and Classification
Rationale: Orchestration has nothing to iterate over without it; the measured full-inbox scan already validates that graph.iter_message_metadata handles ~233 messages without paging problems, de-risking this phase significantly.
Delivers: Modified candidates.py (regex subject classifier, both ready formats plus confirmation plus order-issue plus the one-off "Your order #<ID>" variant plus untrusted-sender report-only case), new inventory.py (group-by-order-id, four-way classification, offline S3 expiry parsing).
Addresses: Inbox-wide order inventory, latest-ready selection, per-order classification (all P1 features).
Avoids: Pitfalls 1, 2, 3 (single-order reuse, wrong-scope selection, download-based expiry guessing).

### Phase 4: Operator-Supplied Zip Ingestion
Rationale: Depends on Phase 3 existing (needs to know which orders are legitimately expired/no-link) and Phase 2 (trust-binding lookup); can proceed in parallel with Phase 5's collision work once its own dependencies are met.
Delivers: operator_zip.py - CLI-arg AND drop-folder intake (per user decision), hard-gated on trusted-email evidence in audit.py, SHA-256 plus provenance=operator_supplied recording.
Addresses: The only path for the 13 expired-link orders (measured fact) to reach baseline.
Avoids: Pitfall 4 (operator zips becoming a weaker trust path).

### Phase 5: Cross-Order Collision Registry
Rationale: Must exist before any order's staging work starts in the batch orchestrator; independently testable against a manifest fixture plus a fake audit store, so it can be built alongside Phase 4.
Delivers: order_layers claim/check logic (function or small module wrapping audit.py), hard-stop naming both colliding order IDs.
Addresses: Cross-order target-table collision hard-stop (P1 feature, explicit PROJECT.md requirement).
Avoids: Pitfall 7 (collision check scoped like the single-manifest naming.py check).

### Phase 6: Batch Orchestrator
Rationale: The integration point - depends on Phases 1 through 5 all being in place; this is where the milestone's actual new capability (running 34 orders safely, once) is proven.
Delivers: run_baseline.py - single-run advisory lock, one inventory scan, per-order loop with try/except isolation calling run_discovery/run_staging/promote_or_resume directly, per-order durable outcome recording, per-order publish transactions per user decision.
Addresses: Batch run with failure isolation, OPS-02 idempotent re-runs, single-run lock (all P1).
Avoids: Pitfalls 5, 6, 8, 10 (batch-wide failure instead of isolation; lock too coarse/leaky; idempotency key ignoring existing markers; timeout/disk budget sized for one order applied to 34).

### Phase 7: Baseline Report
Rationale: Depends on everything else being real - the report's entire value is that it can never drift from the state that governs re-run behavior, so it must be last and must read only from durable audit tables.
Delivers: report.py - one redacted baseline report, every order times layers times status times outstanding operator action, decoupled from any single run (regenerable from durable state alone).
Addresses: The milestone's explicit final deliverable.
Avoids: Pitfall 11 (report leaking unredacted fields like live presigned URLs by bypassing the closed-vocabulary evidence path) and Pitfall 5's UX corollary (report must show all four classification states distinctly, including the 2 confirmation-only orders, never a blanket "failed").

### Phase Ordering Rationale

- Audit schema/adoption must land first because it's a hard blocking dependency for the one order (OK0VUZ) already proven live in v0.1 - every other phase either writes to or reads from this schema.
- Discovery/classification comes before operator-zip and collision work because both of those need to know which orders exist and in what state; this also matches the measured facts already resolving the "what are the real subject formats" unknown, removing what would otherwise be this phase's biggest research risk.
- Operator-zip ingestion and the collision registry are independently testable and roughly parallel-buildable once their shared dependencies (audit boundary, inventory) exist.
- The orchestrator is deliberately last among the "building" phases because it is purely an integration/composition layer over everything else.
- The report is last because its own correctness depends on the audit tables actually being populated by a real orchestrator run.

### Research Flags

Phases likely needing deeper research during planning:
- Phase 3 (Inbox Discovery and Classification): Confirm the additional real subject templates just measured (confirmation, order-issue, the one-off "Your order #<ID>" variant, and the untrusted-sender "cancelled" email) map cleanly onto regex patterns without further edge cases once actual message bodies (not just subjects) are considered during planning.
- Phase 6 (Batch Orchestrator): The two-stage idempotency check design (fast message-fingerprint pre-download skip, then artifact-sha256 confirmation before staging) has a real subtlety - verify during planning that it doesn't introduce a window where a redelivered-but-different-content order is incorrectly skipped.

Phases with standard patterns (skip research-phase):
- Phase 1 (Audit Schema): Directly extends an already-proven, already-reviewed pattern (db/provision_vicmap_loader.sql); no new mechanism.
- Phase 2 (Audit Boundary Module): Mirrors staging.py/publish.py's already-established isolation discipline exactly.
- Phase 4 (Operator Zip) and Phase 5 (Collision Registry): Both have fully-specified designs in ARCHITECTURE.md/PITFALLS.md with no open questions; measured facts already confirm the operator's chosen intake mechanism (CLI arg AND drop folder).
- Phase 7 (Baseline Report): Reuses the existing EVID-01 redacted-JSON pattern; no new format decisions needed.

## Confidence Assessment

| Area | Confidence | Notes |
|------|------------|-------|
| Stack | HIGH | Grounded in official AWS/PostgreSQL/Microsoft Graph/python-o365 docs, cross-checked against this repo's pinned versions and existing code; no speculative library choices |
| Features | MEDIUM-HIGH | PROJECT.md/v0.1-REQUIREMENTS.md (primary sources) are HIGH confidence; general batch/idempotency pattern citations are LOW-confidence generic web results used only to corroborate uncontroversial convention. Measured facts (order counts, subject templates) upgrade this milestone's biggest prior unknown to HIGH |
| Architecture | HIGH | Every architectural claim is grounded in direct reading of this repository's current code with line-number citations; the one open question flagged (exact subject text) has since been resolved by the orchestrator's measured scan |
| Pitfalls | HIGH (codebase-grounded) / MEDIUM (general batch-pattern) | Codebase-specific pitfalls are HIGH confidence, directly inspected; general distributed-systems/idempotency pitfalls are MEDIUM, cross-checked across multiple independent sources but not project-specific |

Overall confidence: HIGH

### Gaps to Address

- Body/link-shape variance within the "likely expired" 13 orders: subject templates are now confirmed, but individual message bodies/download-link shapes for these orders were not opened (read-only metadata scan only) - expect during Phase 3 planning/implementation to confirm the offline SigV4 expiry parse handles all 13 uniformly, and to handle the one already-observed off-template subject ("Your order #<ID> is ready to download", first seen 2026-09-23) without a special case leaking into the main classifier.
- vicmap.toml config-shape decision: allowed_order_ids semantics must change (mandatory allowlist to optional filter) and a new [batch]/[operator_zip] section is likely needed (drop-folder path, lock/report settings) - this should be made an explicit early decision in Phase 1 or 3 planning, not left implicit.
- Untrusted-sender "cancelled" email: measured facts flag one message from gis.helpdesk@deeca.vic.gov.au as untrusted-sender, report-only - confirm during Phase 3 planning exactly how "report only" surfaces in the final baseline report without it being mistaken for a trusted classification outcome.
- Disk-budget/wall-clock ceiling for a 30+ order batch: statement_timeout/lock_timeout are per-operation, not per-batch; should be an explicit, small design decision within Phase 6 rather than discovered mid-run.

## Sources

### Primary (HIGH confidence)
- Direct reading of this repository at commit ec62ae4 (2026-09-30): vicmap_acquire/candidates.py, graph.py, naming.py, staging.py, publish.py, evidence.py, download.py; read_mailbox.py, discover_order.py, stage_order.py, publish_order.py; vicmap.toml; db/provision_vicmap_loader.sql
- .planning/PROJECT.md, .planning/codebase/CONCERNS.md, .planning/RETROSPECTIVE.md, .planning/WINDOWS.md
- Orchestrator's read-only Graph metadata scan of the full inbox (2026-09-30) - measured order/message counts and subject templates
- AWS: Authenticating Requests Using Query Parameters (SigV4) - https://docs.aws.amazon.com/AmazonS3/latest/API/sigv4-query-string-auth.html
- PostgreSQL / pgpedia: pg_try_advisory_lock, pg_advisory_unlock - https://pgpedia.info/p/pg_try_advisory_lock.html
- Microsoft Graph best practices and throttling guidance - https://learn.microsoft.com/en-us/graph/best-practices-concept , https://learn.microsoft.com/en-us/graph/throttling
- python-o365 Connection API docs - https://o365.github.io/python-o365/latest/api/connection.html

### Secondary (MEDIUM confidence)
- General ETL idempotency and partial-batch-failure isolation patterns (AWS SQS batchItemFailures, CDC initial-snapshot convention) - used only to corroborate uncontroversial industry convention
- Postgres advisory-lock and statement_timeout/lock_timeout behavior - cross-checked across multiple independent blog sources

### Tertiary (LOW confidence)
- Generic web-search results on idempotency/provenance/backfill patterns cited in FEATURES.md and PITFALLS.md - treated as illustrative corroboration only

---
Research completed: 2026-09-30
Ready for roadmap: yes
