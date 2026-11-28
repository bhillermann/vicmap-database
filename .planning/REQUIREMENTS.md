# Requirements: Vicmap Database

**Defined:** 2026-09-30
**Milestone:** v0.2 Load All Layers
**Core Value:** Vicmap updates must reach the correct PostGIS layers automatically without exposing users to partial, invalid, or duplicate data loads.

## v0.2 Requirements

Requirements for this milestone. Each maps to roadmap phases.

### Inventory

- [x] **INV-01**: Operator can scan the entire `automations@` Inbox (no lookback window) and see every order ID from trusted, authenticated DataShare mail, with the order ID extracted from the subject rather than matched against a pre-configured allowlist
- [x] **INV-02**: Both ready-subject formats (`Your DataShare Order <ID> is ready to download`, `Your order #<ID> is ready to download`) are recognised; confirmation, order-issue and unrelated messages are classified and never treated as deliveries
- [x] **INV-03**: Each order's latest trusted ready notification is selected, grouped per order, with deterministic tie-breaking
- [x] **INV-04**: Each order is classified as downloadable, expired, no-ready-notification, or order-issue. Link expiry is estimated offline, without a network request, from the latest usable ready notification's received time plus the configured link-retention period, less the safety margin. Any signed expiry parameters on the link may only shorten that window, never extend it (amended 2026-11-02 per D-107: real DataShare links are unsigned)
- [x] **INV-05**: Order references in messages from untrusted senders (e.g. the DEECA cancellation notice) are reported as informational only and never drive processing
- [x] **INV-06**: Operator can run an inventory-only mode that performs INV-01..05 and writes the report without downloading or loading anything

### Operator-Supplied Zips

- [x] **ZIP-01**: Operator can supply a zip for an order via a CLI argument naming the order ID and path
- [x] **ZIP-02**: Operator can place `Order_<ID>.zip` files in a configured drop folder, and the batch picks up those matching flagged orders
- [x] **ZIP-03**: A supplied zip is accepted only when its order is evidenced by a trusted ready notification in the inbox and the filename's order ID matches; otherwise it is rejected with a stated reason
- [x] **ZIP-04**: An accepted zip is recorded with operator-supplied provenance (distinct from email-download provenance) and its SHA-256, then passes through the same extraction, discovery, staging and publication guards

### Batch Run

- [x] **BATCH-01**: Operator can run one command that processes every eligible order through acquire → discover → stage → publish
- [x] **BATCH-02**: Each order publishes in its own transaction; a failure in one order is recorded and the remaining orders proceed
- [x] **BATCH-03**: Only one batch run executes at a time — a concurrent second run exits non-zero without touching data, and the lock is released if a run crashes
- [x] **BATCH-04**: A layer whose target table is already owned by a different order hard-stops that order before publication, naming both orders
- [x] **BATCH-05**: Before an order starts, free disk space is checked against a configured multiple of its archive size; insufficient space skips the order with a recorded reason
- [x] **BATCH-06**: After an order publishes successfully, its extracted run directory is removed while the checksummed zip and provenance are retained
- [x] **BATCH-07**: The batch exits non-zero when any order failed (continuing the v0.1 EVID-02 exit-code contract)

### Audit and Idempotency

- [x] **OPS-01**: Operator can inspect durable Postgres audit records for messages, orders, artifacts, layers, and load outcomes
- [x] **OPS-02**: Re-running the batch skips any order whose (order ID, artifact SHA-256) is already published, and retries orders that previously failed or were awaiting a zip

### Legacy Adoption

- [x] **ADOPT-01**: The existing `vicmap.vmadd_address`, and any other published table that no order owns, gains an owning order and an adoption audit record only after the operator confirms its live state (table OID, exact row count, geometry type, SRID) interactively and that OID and row count are re-checked inside the write transaction. Adoption writes no publication marker, so provenance is never asserted for a run that cannot be proven (amended 2026-11-05 per D-113/D-120: a fresh OK0VUZ publish never failed as UNPROVEN)
- [x] **ADOPT-02**: Adoption is an explicit, interactive, per-table operator action. Publishing refuses to replace any live table that no order owns, and hard-stops (naming both orders) when a different order owns it; a table that does not yet exist publishes and records its owning order in the same transaction (amended 2026-11-05 per D-122/D-123/D-125)

### Baseline Report

- [x] **RPT-01a**: After each run (including inventory-only), operator receives one redacted report listing every order with its classification and status
- [x] **RPT-01b**: The per-run report also lists each order's layers, target tables, load status, and last-published delivery
- [x] **RPT-02a**: The report lists outstanding operator actions, including orders needing a zip (with the evidencing message)
- [x] **RPT-02b**: The report's operator actions also list target-table collisions to resolve
- [x] **RPT-03**: The report contains no presigned URLs, credentials, or unredacted message content, following the closed-vocabulary evidence conventions
- [x] **RPT-04**: Operator can confirm baseline completion: every downloadable or expired order has its layers published and readable by `vicmap_reader`

## Future Requirements

Deferred. Tracked but not in the current roadmap.

- **OPS-03**: Retry/resume beyond publish (e.g. interrupted download resume)
- **OPS-04**: Source schema/drift detection between deliveries
- **OPS-05**: Daily systemd run with journal logging and failure-only email
- **999.1**: Force ICSM grid for GDA94↔GDA2020 transforms (all current orders are already EPSG:7899)
- **999.2**: Provisioning creates or checks the `vicmap` database
- **EXT-03**: Reusable WFS inventory/approval/drop tooling
- **PAR-01**: Parallel processing of orders within a batch

## Out of Scope

| Feature | Reason |
|---------|--------|
| Automatically refreshing expired download links | DataShare offers no API for it; operator supplies zips instead |
| Acting on messages from untrusted senders | Would break the DKIM/DMARC-bound sender trust boundary |
| Prefixing table names with order IDs | Opaque names; collisions hard-stop for the operator to resolve instead |
| All-or-nothing baseline publication | One bad order would block every other layer; per-order transactions chosen |
| Accepting zips for orders with no trusted inbox evidence | Would bypass the email-verified trust boundary |

## Traceability

Which phases cover which requirements. Updated during roadmap creation.

| Requirement | Phase | Status |
|-------------|-------|--------|
| INV-01 | Phase 6 | Complete |
| INV-02 | Phase 6 | Complete |
| INV-03 | Phase 6 | Complete |
| INV-04 | Phase 6 | Complete |
| INV-05 | Phase 6 | Complete |
| INV-06 | Phase 6 | Complete |
| ZIP-01 | Phase 8 | Complete |
| ZIP-02 | Phase 8 | Complete |
| ZIP-03 | Phase 8 | Complete |
| ZIP-04 | Phase 8 | Complete |
| BATCH-01 | Phase 9 | Complete |
| BATCH-02 | Phase 9 | Complete |
| BATCH-03 | Phase 9 | Complete |
| BATCH-04 | Phase 9 | Complete (shared-path hard-stop delivered early in Phase 7, D-125) |
| BATCH-05 | Phase 9 | Complete |
| BATCH-06 | Phase 9 | Complete |
| BATCH-07 | Phase 9 | Complete |
| OPS-01 | Phase 9 | Complete |
| OPS-02 | Phase 9 | Complete |
| ADOPT-01 | Phase 7 | Complete |
| ADOPT-02 | Phase 7 | Complete |
| RPT-01a | Phase 6 | Complete |
| RPT-01b | Phase 9 | Complete |
| RPT-02a | Phase 6 | Complete |
| RPT-02b | Phase 9 | Complete |
| RPT-03 | Phase 6 | Complete |
| RPT-04 | Phase 10 | Complete |

**Coverage:**
- v0.2 requirements: 27 total (RPT-01 and RPT-02 split into a/b, 2026-11-04)
- Mapped to phases: 27
- Unmapped: 0 ✓

---
*Requirements defined: 2026-09-30*
*Last updated: 2026-11-05 — ADOPT-01/ADOPT-02 reworded to the corrected Phase 7 premise (07-CONTEXT.md D-113); IDs and phase mapping unchanged*
