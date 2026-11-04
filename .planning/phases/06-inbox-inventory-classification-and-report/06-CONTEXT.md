# Phase 6: Inbox Inventory, Classification and Report - Context

**Gathered:** 2026-09-30
**Status:** Ready for planning

<domain>
## Phase Boundary

A read-only inbox inventory. It scans the whole `automations@` Inbox (no lookback window, no order allowlist) and extracts order IDs from trusted, authenticated DataShare subjects. It selects each order's latest trusted ready notification and classifies every order as **downloadable**, **expired**, **no-ready-notification** or **order-issue**. Expiry is estimated offline from the ready notification's age against a configured retention window (D-107 — real links are unsigned). The phase writes one redacted report per run, including a list of outstanding operator actions.

Inventory-only mode performs **no downloads and no database writes**. Phase 7 builds the audit tables, so this phase's report comes from the in-memory inventory, not from `vicmap_audit`. Out of scope: zip intake (Phase 8), batch processing, locks, idempotency and audit persistence (Phase 9), completion checks (Phase 10).

Requirements: INV-01..06, RPT-01..03.

</domain>

<decisions>
## Implementation Decisions

Decision IDs continue from v0.1 (last was D-93).

### Classification Edge Rules
- **D-94:** **Latest event wins** when an order has both a trusted order-issue email and trusted ready notifications. If the issue email is newer than the latest ready notification, the order is `order-issue`. If a ready notification is newer, the order is classified by that link (`downloadable`/`expired`), and the earlier issue appears on the order's row as an informational note. Ordering uses the same key as v0.1 D-09/D-10: `receivedDateTime`, then stable Graph message-ID ordering.
- **D-95:** A message claiming an allowlisted sender that **fails** the DKIM/DMARC/compauth verdict is treated exactly like an untrusted-sender message. Its order reference goes in the report's informational section with an authentication-failed reason code. It never drives classification, and the scan continues. This extends INV-05 (e.g. the DEECA `gis.helpdesk@deeca.vic.gov.au` cancellation notice) to spoofed or failed-auth mail.
- **D-96:** **Configurable expiry safety margin.** A link is `downloadable` only if its signed expiry (`X-Amz-Date` + `X-Amz-Expires`) is at least `expiry_margin` after the scan's reference time. Otherwise it is `expired`. The margin lives in a new `[inventory]` config section with a default of about 1 hour (planner may tune). This way Phase 9 never starts a download that the link cannot outlast.
- **D-97:** **Malformed trusted ready email = per-message anomaly with fallback.** If the latest trusted ready email for an order has 0 or 2+ `Order_<ID>.zip` links, or a subject/filename order-ID mismatch, that message is marked unusable. The order is classified from its next-newest *valid* trusted ready email, and the anomaly (with a reason code and message fingerprint) is shown on the order's row. If no valid ready email remains, the order's classification must say so explicitly; the planner decides whether that means an `anomaly` status or `no-ready-notification` with an anomaly note. This departs from v0.1 D-12 (no silent fallback) only because inventory downloads nothing. The fallback is always visible in the report. Phase 9 decides whether it acts on a fallback link or requires a zip.

### CLI Shape & Config
- **D-98:** The inventory-only mode is the new **`run_baseline.py --inventory-only`** entry point. Phase 6 creates `run_baseline.py` with only the inventory path wired up, and Phase 9 adds the processing loop to the same command. Without `--inventory-only`, Phase 6 should refuse with a clear "not yet implemented" safe failure rather than silently running inventory.
- **D-99:** `[mailbox] lookback_days` and `allowed_order_ids` remain unchanged and are used **only by the four v0.1 CLIs** (`read_mailbox.py` etc.), whose behaviour must not change. Inventory ignores both keys and always scans the entire Inbox. New settings (expiry margin, report directory) go in a new `[inventory]` section. `allowed_senders`, `required_authentication_results` and `allow_order_id_mismatch` are shared with v0.1.
- **D-100:** The report is a **timestamped file per run**, e.g. `reports/<UTC timestamp>/inventory.json`, and prior runs are kept. After writing it, the run emits one closed-vocabulary success event on stdout pointing to it, like the v0.1 `summary.json` pattern. The report directory must be gitignored, like `artifacts/` and `runs/`.
- **D-101:** **Reuse `graph.iter_message_metadata` unchanged** for the scan, with a far-past cutoff (whole Inbox). Fetch MIME (needed for DKIM/DMARC verification and link extraction) only for messages from an allowlisted sender whose subject matches a known DataShare template. Untrusted-sender messages that carry an order reference are reported from metadata alone, and their MIME is never fetched.

### Scan Failure & Exit Codes
- **D-102:** **Any Graph/MIME fetch failure aborts the whole inventory** with a safe reason code, and no report is written. A partial inventory could mislabel an order's latest delivery. The operator re-runs. This differs from D-97: a *malformed* message is a per-message anomaly, but a *failed fetch* is a run failure.
- **D-103:** **Exit 0 whenever the scan and report succeed**, even when orders need operator action (expired links, anomalies, no-ready, order-issue). Non-zero is reserved for failures of the inventory itself: auth, Graph, config or report write. Outstanding actions are normal and are listed in the report.
- **D-104:** **A failed report write is a hard failure** (non-zero, safe reason code), because the report is the deliverable, as with v0.1 D-75 and `summary.json`.

### Live-Tracer Findings (operator decisions, 2026-11-02, 06-01 Task 3)
- **D-105:** **Subject templates are confirmed verbatim** from the live 385-message survey: confirmation `Your DataShare Order <ID> is confirmed`; ready `Your DataShare Order <ID> is ready to download` and `Your order #<ID> is ready to download`; order-issue `There was an issue with your DataShare Order <ID>`; DEECA cancellation (sender `gis.helpdesk@deeca.vic.gov.au`, not allowlisted, informational only) `OFFICIAL: DataShare Order ID: <ID> and <ID> Cancelled` (two IDs in one subject; both are reported informationally, no MIME fetch); `Your verification code` (from `gis.helpdesk@delwp.vic.gov.au`) stays unrecognised. Order IDs match `[A-Z0-9]{6}`, including all-letter IDs (e.g. `PFYVKJ`).
- **D-106:** **Fix the RFC 8601 authserv-id parse bug in `origin.py` now, and pin the authserv-id.** Since 2026-09-23 Exchange Online prefixes `Authentication-Results` with `mx.microsoft.com 1;`; v0.1's `parse_authentication_results` rejects the bare token and fails closed on every delivery since then (92 of 93 "unauthenticated" ready mails actually carry dkim/dmarc/compauth=pass). The fix treats the leading `;`-segment as the authserv-id (optional version), and a header counts only when its authserv-id equals a trusted id (`mx.microsoft.com`), configured under `[mailbox]` as a closed list. Legacy headers with no authserv-id segment (pre-2026-09-23 shape) remain accepted so earlier passing mail does not regress. This is v0.1 security-boundary code: its own plan, regression tests from the real header shape (IPs redacted), and a differential oracle. `dmarc=bestguesspass` stays a failure.
- **D-107:** **Link expiry is age-based, not signature-based.** Real DataShare links are unsigned S3 object URLs with no query parameters, so INV-04's "computed from the presigned URL's signed parameters" is impossible. An order is `downloadable` when its latest usable ready notification was received within `[inventory] link_retention_days` of the scan reference time (minus the D-96 margin), else `expired`. Still offline, no network request. Any presigned parameters, if ever present, may tighten but never extend that window. The true retention period is unknown and is measured later (Phase 9); the configured default is a recorded assumption. INV-04's wording is amended accordingly.
- **D-108 (operator-confirmed 2026-11-04; unwrapping logged as backlog 999.4):** **Outlook Safe Links–wrapped archive links** (seen in August-era ready mail, `aus01.safelinks.protection.outlook.com`) are not recognised as archive links; such messages remain unusable (`candidate_ambiguous` anomaly) and are surfaced in the report. Unwrapping Safe Links is deferred.
- **D-109 (operator, 2026-11-04, 06-06 live verification):** **DataShare download links are valid for 15 days.** `[inventory] link_retention_days` ships as 15, replacing D-107's 7-day assumption. Operator context from the same review: E5H4XZ failed because the bulk package was too large to process and was re-ordered as a bulk package plus smaller packages (E5H4XZ and L8I5KJ are cancelled, per the DEECA notice); SFVT7C is not a real order — it is a one-off `Your order #SFVT7C` ready mail whose zip belongs to 93UG5K, which has newer correctly structured deliveries, so the `order_id_mismatch` fail-closed handling is correct; the nine 2026-08-19 one-off orders were already downloaded by the operator before expiry (infrequently updated datasets).
- **D-110 (operator, 2026-11-04, code review WR-02):** **Amends D-106:** a legacy-shape `Authentication-Results` header (no authserv-id segment) counts only for mail whose Graph received time is before 2026-09-23T00:00:00Z, the date Exchange began emitting the authserv-id. Mail received on or after that date must carry a header whose authserv-id is in `[mailbox] trusted_authserv_ids`. This closes the forged-legacy-header path the review found.
- **D-111 (operator, 2026-11-04, amends D-110):** the legacy-header cutoff is **2026-10-07T00:00:00Z**, not 2026-09-23. A live re-run after the WR-02 fix stranded 16 genuine DataShare mails: Exchange kept emitting the legacy shape intermittently (all of 2026-09-23 up to 14:40Z, then 2026-09-24 03:21Z and 2026-10-06 22:30Z). The cutoff now sits just after the last legacy header actually observed. All later mail (231 messages) carries the trusted authserv-id shape.
- **D-112 (operator, 2026-11-04, supersedes D-110 and D-111):** **No date cutoff for the legacy Authentication-Results shape.** A live run caught Exchange Online emitting both shapes for genuine DataShare mail four seconds apart on 2026-11-04 (C7K9XG with `mx.microsoft.com 1;`, 4GIQ8P without). Shape is a per-front-end artefact, not a dated migration, so any cutoff strands genuine mail. A legacy-shape header (no authserv-id) is accepted on any date. Every other hardening stays: every header must pass; R1 (an untrusted authserv-id fails closed); one method result per segment (review iteration 2, WR-01); per-result dkim/dmarc alignment (WR-03); raw parsing with encoded-words refused (WR-01). **Accepted residual risk:** a forged legacy header can only count on an inbound path where Exchange adds no Authentication-Results header of its own. All 413 observed messages carry exactly one Exchange-stamped header.

### Claude's Discretion
- **Report format and field layout.** The user skipped this area. Default: redacted closed-vocabulary JSON in the EVID-01 style. It has one row per order (order ID, classification, selected message's received timestamp and fingerprint, link expiry timestamp, anomaly and issue notes, and a message count by kind). It also has an `operator_actions` list: orders needing a zip, each with the evidencing message fingerprint and received date, plus anomalies and order-issues to review. Informational untrusted and auth-failed references go in a separate section. It must satisfy RPT-01..03: no presigned URLs, no full message IDs, no subjects or bodies, and masked senders (v0.1 D-17/D-18 conventions). RPT-01's "layers, target tables, last-published delivery" fields cannot be filled in until later phases. Include them as explicit `not_yet_known` / not-applicable placeholders rather than omitting them, so the Phase 9/10 report extends the same shape.
- **Subject recognition.** Use a regex classifier for the confirmation, both ready formats (`Your DataShare Order <ID> is ready to download`, `Your order #<ID> is ready to download`) and order-issue (`There was an issue with your DataShare Order <ID>`-style). Get the exact templates from the measured scan and research, and keep the v0.1 exact-match `_subject_order_id` path working for the v0.1 CLIs.
- **Missing or unparseable expiry parameters.** Fail closed: never classify as `downloadable`, and report the anomaly.
- **The scan reference time.** One clock reading per run, recorded in the report.
- Flag names, event vocabulary additions and default values.

</decisions>

<canonical_refs>
## Canonical References

**Downstream agents MUST read these before planning or implementing.**

### Milestone scope and requirements
- `.planning/ROADMAP.md` §Phase 6 — goal and success criteria
- `.planning/REQUIREMENTS.md` — INV-01..06, RPT-01..03 (and the RPT-04/Phase 10 split)
- `.planning/PROJECT.md` — inbox snapshot (34 orders: 19 recurring, 13 single 2026-08-19 ready, 2 confirmation-only `E5H4XZ`/`L8I5KJ`, 1 issue email, 1 `Your order #<ID>` variant), constraints, trust boundary

### v0.2 research (already resolved open questions)
- `.planning/research/SUMMARY.md` — pitfalls 1–3 (per-order grouping, never the global `select_candidate` max; offline SigV4 expiry; no download-based expiry guessing), Phase 3 "Inbox Discovery" design, measured subject templates
- `.planning/research/ARCHITECTURE.md` — `inventory.py` / modified `candidates.py` design, `run_baseline.py` composition
- `.planning/research/PITFALLS.md` — full pitfall detail, including the report-leak pitfall (11)
- `.planning/research/FEATURES.md` — per-order classification and report feature expectations
- `.planning/research/STACK.md` — stdlib `urllib.parse`/`datetime` for SigV4 expiry; no new deps; no HEAD probe of GET-presigned URLs

### v0.1 decisions carried forward
- `.planning/milestones/v0.1-phases/01-trusted-graph-acquisition/01-CONTEXT.md` — D-01..D-20 (sender allowlist, single-link rule, D-09/D-10 ordering, D-12 no-fallback-on-download, D-17/D-18 redaction)
- `.planning/milestones/v0.1-phases/04-transactional-publication-and-access/04-CONTEXT.md` — D-75 summary.json-as-deliverable pattern
- `.planning/WINDOWS.md` — open windows (#2, #4, #7) to avoid touching

### Codebase maps
- `.planning/codebase/ARCHITECTURE.md`, `.planning/codebase/CONVENTIONS.md`, `.planning/codebase/TESTING.md`

</canonical_refs>

<code_context>
## Existing Code Insights

### Reusable Assets
- `vicmap_acquire/graph.py` `iter_message_metadata(cutoff_utc)`: pages the whole folder and yields `MessageMetadata(graph_message_id, received_datetime_utc, sender, subject)`. Reused as-is (D-101).
- `vicmap_acquire/origin.py` `verify_authenticated_origin`: DKIM/DMARC/compauth verdict. Its failure maps to the D-95 informational path.
- `vicmap_acquire/candidates.py`: `_mime_archive_links` (plain-first, html5lib visible-only link extraction), `_archive_order_id`, `Candidate.selection_key`, and the `CandidateAmbiguous`/`OrderIdMismatch` closed failures. These are the D-97 anomaly reasons.
- `vicmap_acquire/evidence.py`: `fingerprint`, `mask_sender`, `ReasonCode`/`Stage` enums, `SuccessEvent`/`SafeFailure` closed vocabulary. Report and events extend these.
- `read_mailbox.py` `load_config` / `validate_acquisition_policy`: the config loading pattern for the new `[inventory]` section.

### Established Patterns
- Closed-vocabulary redacted evidence. No raw exception text, URLs, subjects or bodies ever leave the process.
- Differential oracle testing for parsing logic (html5lib, fuzz). Apply an independent oracle to subject classification and SigV4 expiry parsing, not just hand-written cases.
- Each CLI hard-stops on `len(allowed_order_ids) != 1`. The new entry point must not reuse that path.

### Integration Points
- `candidates._subject_order_id` currently exact-matches against the allowlist. The new regex classifier must extract IDs without breaking the v0.1 CLIs (D-99).
- The new `run_baseline.py` (D-98) and `vicmap_acquire/inventory.py` (plus probably a report module) are Phase 9's foundation.
- `vicmap.toml` gets a new `[inventory]` section. `.gitignore` gets `reports/`.

</code_context>

<specifics>
## Specific Ideas

- The operator wants to run inventory-only **now** to start collecting zips for the ~13 expired orders while Phases 7–9 are built. The report's operator-action list is what drives that work, so each expired order should show when its evidencing ready email arrived.
- Known real cases the implementation must handle: the `Your order #<ID> is ready to download` variant (first seen 2026-09-23), confirmation-only orders `E5H4XZ` and `L8I5KJ`, one issue email, and the DEECA untrusted cancellation notice.

</specifics>

<deferred>
## Deferred Ideas

- Whether Phase 9 acts on a D-97 fallback (older) ready link, or requires an operator zip instead. Decide in Phase 9 discussion.
- Persisting inventory results to `vicmap_audit` belongs to Phase 7/9 (OPS-01). Phase 6 stays read-only.

</deferred>

---

*Phase: 06-inbox-inventory-classification-and-report*
*Context gathered: 2026-09-30*
