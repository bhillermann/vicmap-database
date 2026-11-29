# Phase 6: Inbox Inventory, Classification and Report - Research

**Researched:** 2026-09-30
**Domain:** Read-only inbox-wide classification pipeline over an existing trusted-email acquisition codebase (Vicmap DataShare / Microsoft Graph / S3 presigned URLs)
**Confidence:** HIGH for architecture/integration findings (grounded in this session's direct reading of `vicmap_acquire/candidates.py`, `graph.py`, `origin.py`, `evidence.py`, `download.py`, `read_mailbox.py`, `publish.py`, `vicmap.toml`, `tests/test_candidates.py`); LOW for the exact subject text of three of the five message kinds this phase must classify (see Open Questions — this is the single biggest risk to plan quality)

## Summary

Phase 6 is additive, not a rewrite. Every mechanism it needs — Graph-wide metadata paging, DKIM/DMARC/compauth verification, HTML5-tree-based link extraction, closed-vocabulary redacted evidence, atomic-write JSON deliverables — already exists in `vicmap_acquire/` and is proven in production (v0.1, order `OK0VUZ`). The phase's real work is narrow but has sharp edges: (1) replace `candidates.py`'s allowlist-exact-match subject recognizer with a regex classifier that extracts an order ID from *any* subject and discriminates message kind (ready-format-1, ready-format-2, confirmation, order-issue, unrecognized); (2) group candidates by `order_id` before selecting each order's latest message — never reuse `select_candidate()`'s inbox-wide global max directly; (3) compute S3 presigned-URL expiry offline from `X-Amz-Date`/`X-Amz-Expires` query parameters, never by attempting a download; (4) assemble one redacted report from data that never touches a database, since Phase 7 (audit tables) does not exist yet.

Two integration risks surfaced this session that the prior v0.2 research files (`SUMMARY.md`/`ARCHITECTURE.md`, written before `/gsd-discuss-phase` locked D-94..D-104) do not mention and the planner must account for. First, `read_mailbox.py`'s `load_config` performs an **exact section-set equality check** (`set(raw) != {"mailbox", "download", "extraction", "discovery", "database"}`) — adding a sixth `[inventory]` section to `vicmap.toml` will make every v0.1 CLI (`read_mailbox.py`, `discover_order.py`, `stage_order.py`, `publish_order.py`) fail closed with `config_invalid` unless that check is widened to six names, which is a direct edit to shared, currently-passing code that D-99 requires to keep behaving identically. Second, `recognize_candidate`'s current failure handling lets `OriginUnauthenticated` (a failed DKIM/DMARC/compauth verdict) propagate uncaught to its caller — in v0.1 that caller (`run_acquisition`) is *supposed* to abort the whole run on this, but D-95 requires the opposite for inventory: an auth-failed message must be caught, routed to the report's informational section, and the scan must continue. The existing single-order recognition function's control flow cannot be reused unmodified for this behavior; the inventory scan loop needs its own per-message exception handling that distinguishes D-95 (per-message, continue), D-97 (per-message, fall back to next-newest valid), and D-102 (whole-run abort) — three different dispositions the current code never had to separate because v0.1 aborts on everything.

**Primary recommendation:** Build a new, narrow message classifier (not a widened `_subject_order_id`) that returns a discriminated `RecognizedMessage` (kind: ready | confirmation | order_issue, order_id, plus ready-only fields) instead of forcing every recognized message through the `Candidate` dataclass, which mandates a populated `artifact_url` that confirmation/order-issue messages don't have. Fetch MIME (for DKIM/DMARC verification) for every allowlisted-sender message whose subject matches *any* recognized template, but only require and validate an `Order_<ID>.zip` link for `ready`-classified messages.

## User Constraints

<user_constraints>
## User Constraints (from CONTEXT.md)

### Locked Decisions

- **D-94 (latest event wins):** When an order has both a trusted order-issue email and trusted ready notifications, the newer one by `(receivedDateTime, graph_message_id)` wins. If the issue email is newer, the order is `order-issue`; if a ready notification is newer, the order is classified by that link, with the earlier issue shown as an informational note on the order's row.
- **D-95 (auth-failed = untrusted):** A message claiming an allowlisted sender but **failing** DKIM/DMARC/compauth is treated exactly like an untrusted-sender message — informational-only, tagged with an authentication-failed reason code, scan continues. Extends INV-05 to spoofed/failed-auth mail (e.g. the DEECA `gis.helpdesk@deeca.vic.gov.au` cancellation notice).
- **D-96 (configurable expiry margin):** A link is `downloadable` only if its signed expiry (`X-Amz-Date` + `X-Amz-Expires`) is at least `expiry_margin` after the scan's reference time, otherwise `expired`. Lives in a new `[inventory]` config section, default ~1 hour (planner may tune).
- **D-97 (malformed ready email = per-message anomaly with fallback):** If the latest trusted ready email for an order has 0 or 2+ `Order_<ID>.zip` links, or a subject/filename order-ID mismatch, that message is unusable. Classify from the next-newest *valid* trusted ready email instead, showing the anomaly (reason code + message fingerprint) on the order's row. If no valid ready email remains, the order's classification must say so explicitly — planner decides whether that's a distinct `anomaly` status or `no-ready-notification` with an anomaly note. Departs from v0.1 D-12 (no silent fallback) only because inventory downloads nothing; the fallback is always visible in the report.
- **D-98 (CLI shape):** Inventory-only mode is the new `run_baseline.py --inventory-only` entry point. Phase 6 creates `run_baseline.py` with only the inventory path wired; Phase 9 adds the processing loop. Without `--inventory-only`, refuse with a clear "not yet implemented" safe failure — never silently run inventory.
- **D-99 (config scoping):** `[mailbox] lookback_days` and `allowed_order_ids` remain unchanged and are used **only** by the four v0.1 CLIs, whose behaviour must not change. Inventory ignores both keys and always scans the entire Inbox. New settings (expiry margin, report directory) go in a new `[inventory]` section. `allowed_senders`, `required_authentication_results`, `allow_order_id_mismatch` are shared with v0.1.
- **D-100 (report shape):** Timestamped file per run, e.g. `reports/<UTC timestamp>/inventory.json`; prior runs kept. After writing, emit one closed-vocabulary success event on stdout pointing to it (v0.1 `summary.json` pattern). Report directory must be gitignored, like `artifacts/`/`runs/`.
- **D-101 (reuse graph.py unchanged):** Reuse `graph.iter_message_metadata` unchanged for the scan, with a far-past cutoff (whole Inbox). Fetch MIME (needed for DKIM/DMARC verification and link extraction) only for messages from an allowlisted sender whose subject matches a known DataShare template. Untrusted-sender messages with an order reference are reported from metadata alone; their MIME is never fetched.
- **D-102 (fetch failure aborts, malformed message doesn't):** Any Graph/MIME fetch failure aborts the whole inventory with a safe reason code, and no report is written — a partial inventory could mislabel an order's latest delivery. Operator re-runs. Differs from D-97: a *malformed* message is a per-message anomaly, but a *failed fetch* is a run failure.
- **D-103 (exit codes):** Exit 0 whenever the scan and report succeed, even when orders need operator action (expired links, anomalies, no-ready, order-issue). Non-zero is reserved for failures of the inventory itself (auth, Graph, config, report write). Outstanding actions are normal and listed in the report.
- **D-104 (report write is hard failure):** A failed report write is a hard failure (non-zero, safe reason code) — the report is the deliverable, per v0.1 D-75/`summary.json`.

### Claude's Discretion

- **Report format and field layout.** User skipped this area. Default: redacted closed-vocabulary JSON in the EVID-01 style. One row per order (order ID, classification, selected message's received timestamp and fingerprint, link expiry timestamp, anomaly and issue notes, message count by kind). An `operator_actions` list: orders needing a zip (with evidencing message fingerprint and received date), plus anomalies and order-issues to review. Informational untrusted/auth-failed references in a separate section. Must satisfy RPT-01..03: no presigned URLs, no full message IDs, no subjects or bodies, masked senders (v0.1 D-17/D-18 conventions). RPT-01's "layers, target tables, last-published delivery" fields can't be filled until later phases — include as explicit `not_yet_known`/not-applicable placeholders rather than omitting, so the Phase 9/10 report extends the same shape.
- **Subject recognition.** Use a regex classifier for confirmation, both ready formats (`Your DataShare Order <ID> is ready to download`, `Your order #<ID> is ready to download`), and order-issue (`There was an issue with your DataShare Order <ID>`-style). Get the exact templates from the measured scan and research, and keep the v0.1 exact-match `_subject_order_id` path working for the v0.1 CLIs.
- **Missing or unparseable expiry parameters.** Fail closed: never classify as `downloadable`, report the anomaly.
- **The scan reference time.** One clock reading per run, recorded in the report.
- Flag names, event vocabulary additions and default values.

### Deferred Ideas (OUT OF SCOPE)

- Whether Phase 9 acts on a D-97 fallback (older) ready link, or requires an operator zip instead — deferred to Phase 9 discussion.
- Persisting inventory results to `vicmap_audit` belongs to Phase 7/9 (OPS-01). Phase 6 stays read-only.
</user_constraints>

<phase_requirements>
## Phase Requirements

| ID | Description | Research Support |
|----|-------------|------------------|
| INV-01 | Scan entire inbox (no lookback), see every order ID from trusted authenticated mail, ID extracted from subject not allowlist | `graph.iter_message_metadata` reused with a far-past cutoff (Code Examples); new regex subject classifier (Architecture Pattern 1) |
| INV-02 | Both ready-subject formats recognised; confirmation/order-issue/unrelated never treated as deliveries | Architecture Pattern 1 (`RecognizedMessage` discriminated union); Common Pitfall 4 |
| INV-03 | Latest trusted ready notification selected per order, grouped, deterministic tie-break | Reuse `Candidate.selection_key`/`select_candidate`'s tie-break *within* a per-order group (Common Pitfall 1; Anti-Pattern already documented in `.planning/research/ARCHITECTURE.md`) |
| INV-04 | Four-way classification; link expiry computed offline from presigned URL, no network request | Code Example: offline SigV4 expiry parse; D-96 margin |
| INV-05 | Untrusted-sender order references informational only, never drive processing | Architecture Pattern 2 (three-way per-message disposition); D-95 |
| INV-06 | Inventory-only mode performs the full scan/classification and writes the report without downloading/loading | D-98 CLI shape; Phase 6 never calls `download.download_artifact` |
| RPT-01 | One redacted report per run listing every order, classification, layers/tables/status (later-phase fields as placeholders) | Report shape (Claude's Discretion, above); reuses `evidence.py`'s closed-vocabulary redaction discipline |
| RPT-02 | Report lists outstanding operator actions (zip needed, evidencing message; collisions belong to Phase 9) | `operator_actions` list design (Report shape) |
| RPT-03 | No presigned URLs, credentials, or unredacted message content in the report | `evidence.py`'s `mask_sender`/`fingerprint`/`_require_*` validators reused directly (Don't Hand-Roll) |
</phase_requirements>

## Architectural Responsibility Map

This project has no browser/frontend/CDN tiers — it is a single-process, credential-bearing CLI/batch pipeline. The table below adapts the standard tiers to this project's actual layering (mailbox adapter → pure recognition/policy → orchestration → durable/reported output).

| Capability | Primary Tier | Secondary Tier | Rationale |
|------------|-------------|----------------|-----------|
| Inbox-wide message paging | Mailbox Adapter (`graph.py`) | — | Already inbox-wide and order-agnostic; `iter_message_metadata` needs no change, only a far-past cutoff `[VERIFIED: vicmap_acquire/graph.py:162-209]` |
| Sender trust / DKIM-DMARC-compauth verification | Pure Policy (`origin.py`) | Mailbox Adapter (supplies MIME bytes) | `origin.py` has zero I/O and zero imports from `candidates`/`download`/`read_mailbox` by design `[VERIFIED: vicmap_acquire/origin.py:1-8]`; it is the actual trust boundary, independent of subject text |
| Subject classification / order-ID extraction | Pure Recognition (new classifier, sibling to `candidates.py`) | — | Must run on metadata alone, before any MIME fetch (mirrors the existing sender-then-subject gate in `recognize_candidate`, `[VERIFIED: vicmap_acquire/candidates.py:265-274]`) |
| Per-order latest-message selection | Orchestration (new `inventory.py`) | Pure Recognition (`Candidate.selection_key`) | Grouping is new; the tie-break key itself is proven and must be reused unchanged, not reimplemented |
| Offline link-expiry computation | Pure Policy (new, stdlib-only) | — | No network call, no session, no credential — a pure function over a URL string and a reference time |
| Report assembly / redaction | Orchestration boundary (new `report.py` or module function), consuming `evidence.py`'s validators | — | Must go through the same closed-vocabulary `_require_*` scalars `evidence.py` already defines — never read raw candidate/metadata fields directly into the report (mirrors the exact discipline `publish.assemble_summary` already uses, `[VERIFIED: vicmap_acquire/publish.py:1334-1493]`) |
| CLI / exit-code contract | Entry point (new `run_baseline.py`) | — | New dual-disposition contract (D-103/D-104) distinct from v0.1's blanket-abort `main()` pattern (Common Pitfall 6) |
| Durable audit / idempotency | *Not this phase* | — | Explicitly deferred to Phase 7 (audit schema) and Phase 9 (batch orchestrator); Phase 6's report is assembled from the in-memory scan result only |

## Standard Stack

Zero new runtime dependencies. Every mechanism this phase needs is either already in `vicmap_acquire/` or in the Python standard library.

### Core

| Library | Version | Purpose | Why Standard |
|---------|---------|---------|--------------|
| `vicmap_acquire.graph.GraphMailbox` | in-repo, unchanged | Inbox-wide metadata paging + on-demand MIME fetch | `[VERIFIED: vicmap_acquire/graph.py:162-259]` — `iter_message_metadata` already streams every message since a cutoff with no order filter; `get_message_mime` already issues one connection-level GET per explicit message ID |
| `vicmap_acquire.origin.verify_authenticated_origin` | in-repo, unchanged | DKIM/DMARC/compauth verdict, domain-aligned | `[VERIFIED: vicmap_acquire/origin.py:118-198]` — pure function over already-fetched MIME bytes, no I/O |
| `vicmap_acquire.evidence` (`fingerprint`, `mask_sender`, `_require_*`, `ReasonCode`, `Stage`) | in-repo, additive only | Closed-vocabulary redacted report/event fields | `[VERIFIED: vicmap_acquire/evidence.py:417-1054]` — every redaction primitive RPT-03 needs already exists; the phase only needs to add new `ReasonCode`/`Stage` members (additive, matches the existing enum-extension pattern used for 05.1's resume vocabulary) |
| `urllib.parse` (`urlsplit`, `parse_qs`) (stdlib) | Python 3.x, already imported in `candidates.py`/`download.py` | Parse `X-Amz-Date`/`X-Amz-Expires` out of the presigned URL query string | `[VERIFIED: docs.aws.amazon.com/AmazonS3/latest/API/sigv4-query-string-auth.html, confirmed via WebSearch this session]` — both are plain query parameters; `X-Amz-Date` is `yyyyMMddTHHmmssZ`, `X-Amz-Expires` is an integer 1–604800 |
| `datetime` (stdlib) | Python 3.x | `expires_at = strptime(X-Amz-Date, "%Y%m%dT%H%M%SZ") + timedelta(seconds=int(X-Amz-Expires))`, compared to the scan reference time | Same source as above; no third-party date library needed for this fixed format |
| `python-o365` | **2.1.0** `[VERIFIED: local environment, python3 -c "import O365; print(O365.__version__)" this session]` | Already the mailbox transport `graph.py` wraps | No change — confirms the pinned version matches what `flake.nix`/prior research documented |
| `psycopg` | **3.3.4** `[VERIFIED: local environment, python3 -c "import psycopg; print(psycopg.__version__)" this session]` | Not used by Phase 6 at all (no DB writes, INV-06) | Confirmed present for later phases; irrelevant to this phase's own code paths |

### Supporting

| Library | Version | Purpose | When to Use |
|---------|---------|---------|-------------|
| `tomllib` (stdlib) | already used in `read_mailbox.py` | Load the new `[inventory]` section | Reuse the existing `load_database_config` chain, then add one more section-shaped load step, mirroring `load_discovery_config`'s pattern exactly `[VERIFIED: read_mailbox.py:854-916]` |
| `json` (stdlib) | already used throughout | Canonical `sort_keys=True` JSON report write | Mirror `publish.write_summary`'s exact atomic-temp-file-then-`os.replace` idiom `[VERIFIED: vicmap_acquire/publish.py:1558-1589]` |

### Alternatives Considered

| Instead of | Could Use | Tradeoff |
|------------|-----------|----------|
| Offline `X-Amz-Date`/`X-Amz-Expires` parse | `HEAD`/ranged `GET` probe against the presigned URL | Never for classification: SigV4 signs the HTTP method, so `HEAD` against a `GET`-signed URL returns a false `403 SignatureDoesNotMatch` — indistinguishable from tampering. Confirmed structurally this session (query-string format is public, unsigned metadata; no request needed to read it) |
| New regex-based `RecognizedMessage` classifier | Widen `_subject_order_id`'s allowlist loop to accept any order ID | Rejected: `_subject_order_id` only ever answers "does this subject exactly match the one known ready template for a pre-known ID" — it has no concept of message *kind* (ready vs confirmation vs issue) and returns `str | None`, which cannot represent "recognized as a confirmation, no link expected." A widened loop would still force every hit through `Candidate`, which requires `artifact_url` |

**Installation:**
```bash
# Nothing to install. No changes to flake.nix or pyproject/requirements.
# New code uses: urllib.parse, datetime, json, re, tomllib (all stdlib)
# plus the in-repo vicmap_acquire.graph / .origin / .evidence modules.
```

**Version verification:** Confirmed this session via `python3 -c "import O365; print(O365.__version__)"` → `2.1.0`, and `python3 -c "import psycopg; print(psycopg.__version__)"` → `3.3.4`, matching `.planning/research/STACK.md`'s prior findings and `flake.nix`'s pins. No drift since the last research pass.

## Package Legitimacy Audit

Not applicable — this phase introduces zero new external packages. All new code (`inventory.py`, the subject classifier, the offline expiry parser, `report.py`, `run_baseline.py`) uses only the Python standard library plus already-vendored, already-audited in-repo modules (`vicmap_acquire.graph`, `.origin`, `.evidence`). No `npm view`/`pip index`/`cargo search` step is needed and none was run.

## Architecture Patterns

### System Architecture Diagram

```
                         run_baseline.py --inventory-only
                                   │
                                   ▼
                  load vicmap.toml (widen 5→6 section check,
                  D-99: allowed_order_ids/lookback_days IGNORED)
                                   │
                                   ▼
        graph.iter_message_metadata(far-past cutoff)   [UNCHANGED]
                                   │  every message, every sender, no filter
                                   ▼
         ┌─────────────────────────────────────────────┐
         │ per-message disposition (NEW, per-message)   │
         │                                                │
         │  sender NOT allowlisted?                       │
         │      └─▶ order ref extracted from subject text │
         │           only (no MIME fetch) → informational │
         │                                                │
         │  sender allowlisted, subject matches a known   │
         │  template?                                     │
         │      └─▶ fetch MIME (graph.get_message_mime)   │
         │           │                                    │
         │           ├─ OriginUnauthenticated (D-95)?     │
         │           │    └─▶ informational, auth-failed  │
         │           │         reason code, CONTINUE       │
         │           │                                    │
         │           ├─ ready subject: 0/2+ links or       │
         │           │  filename/subject mismatch (D-97)? │
         │           │    └─▶ per-message anomaly,         │
         │           │         fall back to next-newest    │
         │           │         valid ready message,        │
         │           │         CONTINUE                    │
         │           │                                    │
         │           ├─ Graph/MIME FETCH failure (D-102)? │
         │           │    └─▶ ABORT WHOLE RUN, no report   │
         │           │                                    │
         │           └─ recognized cleanly:                │
         │                RecognizedMessage{kind, order_id,│
         │                received_at, msg_id, [url]}      │
         │                                                │
         │  sender allowlisted, subject NOT recognized?    │
         │      └─▶ ignored (not a delivery, not reported) │
         └─────────────────────────────────────────────┘
                                   │
                                   ▼
        group RecognizedMessage by order_id  (NEVER a single
        inbox-wide select_candidate() call — Common Pitfall 1)
                                   │
                                   ▼
        within each group: latest by (received_at, graph_message_id)
        — reuse Candidate.selection_key's exact tie-break (D-94/INV-03)
                                   │
                                   ▼
        per order: classify downloadable | expired | no-ready-
        notification | order-issue (D-94 latest-event-wins;
        D-96 offline expiry vs. configured margin)
                                   │
                                   ▼
        assemble report through evidence.py's redaction validators
        (never raw candidate/metadata fields) → reports/<ts>/inventory.json
                                   │
                                   ▼
        one closed-vocabulary success event on stdout, exit 0
        (D-103) — UNLESS scan/config/report-write failed (D-102/D-104),
        then exit non-zero, no report written
```

### Recommended Project Structure

```
vicmap_acquire/
├── candidates.py        # UNCHANGED — v0.1's exact-match path stays intact
├── inventory_candidates.py   # NEW (name illustrative) — RecognizedMessage
│                          #   classifier: regex subject templates, order-id
│                          #   extraction, message-kind discrimination;
│                          #   sibling to candidates.py, not a modification
│                          #   of it (keeps v0.1's frozen Candidate contract
│                          #   untouched, per D-99's "must not change")
├── expiry.py              # NEW — offline SigV4 X-Amz-Date/X-Amz-Expires
│                          #   parse, pure function, no I/O
├── inventory.py            # NEW — one-scan orchestration: group by
│                          #   order_id, per-message disposition (D-95/
│                          #   D-97/D-102), per-order classification
├── report.py                # NEW — redacted report assembly, reusing
│                          #   evidence.py validators; report I/O
│                          #   (atomic write, mirrors publish.write_summary)
├── evidence.py              # MODIFIED — additive ReasonCode/Stage entries
│                          #   for the new failure kinds (auth-failed
│                          #   informational, expiry-unparseable anomaly,
│                          #   report-write failure, etc.)
├── graph.py                 # unchanged
├── origin.py                 # unchanged
└── download.py               # unchanged — NEVER imported by Phase 6 code
                             #   (INV-06: no downloads in inventory-only mode)

run_baseline.py              # NEW — the fifth CLI. --inventory-only wired;
                             #   without the flag, safe "not yet implemented"
                             #   failure (D-98)

read_mailbox.py              # MODIFIED (narrowly) — load_config's exact
discover_order.py            #   5-section check must become a 6-section
stage_order.py               #   check once [inventory] exists in
publish_order.py             #   vicmap.toml; these four CLIs' own
                             #   behavior must not otherwise change (D-99)

vicmap.toml                  # MODIFIED — new [inventory] section
                             #   (expiry_margin_seconds, report_dir)

.gitignore                   # MODIFIED — add reports/ (D-100)
```

### Pattern 1: A discriminated `RecognizedMessage`, not a widened `Candidate`

**What:** `candidates.Candidate` is a frozen dataclass with a mandatory `artifact_url: str` — it can only represent "this message is a ready delivery with exactly one archive link." Confirmation and order-issue messages have no archive link at all. Force-fitting them into `Candidate` means inventing a fake `artifact_url`, which then has to be specially excluded everywhere downstream — a recurring source of bugs. Build a new, small dataclass (or a tagged union of three dataclasses) with a `kind: Literal["ready", "confirmation", "order_issue"]` discriminant; only the `ready` variant carries `artifact_url`.

**When to use:** For every message from an allowlisted sender whose subject matches any recognized template.

**Example (adapted from the existing gate in `recognize_candidate`, not literal repo code):**
```python
# Source: pattern adapted from vicmap_acquire/candidates.py:265-309
# (VERIFIED structure; the RecognizedMessage type itself does not exist yet)
sender = metadata.sender.strip()
if sender.casefold() not in allowed_senders_casefold:
    # D-95/INV-05: informational only, from metadata alone, MIME never fetched
    return classify_as_informational(metadata)  # untrusted sender

kind, order_id = classify_subject(metadata.subject)  # NEW regex classifier
if kind is None:
    return None  # not a recognized template; not a delivery, not reported

mime = mime_content() if callable(mime_content) else mime_content
try:
    authenticated_sender = verify_authenticated_origin(mime, sender, origin_policy)
except OriginUnauthenticated:
    # D-95: caught HERE, not allowed to propagate — this is the
    # divergence from v0.1's recognize_candidate, which lets this
    # exception bubble to an aborting caller.
    return classify_as_informational(metadata, reason="authentication_failed")

if kind == "ready":
    links = _mime_archive_links(mime)
    if len(links) != 1:
        raise ReadyMessageAnomaly(...)   # D-97: caught by the per-order loop,
                                          # falls back to next-newest valid
    ...
```

### Pattern 2: Three-way per-message disposition, not two-way pass/fail

**What:** v0.1's `recognize_candidate`/`run_acquisition` only ever have two outcomes for a message: recognized-and-selected, or the whole run aborts. Inventory needs **three** independent dispositions that must not be collapsed into each other:

| Situation | Decision | Locked by |
|---|---|---|
| Untrusted sender, or allowlisted sender + failed DKIM/DMARC | Per-message, informational-only, scan continues | D-95 |
| Allowlisted + authenticated, but malformed ready content (0/2+ links, ID mismatch) | Per-message anomaly on that one order, fall back to next-newest valid ready message for that order | D-97 |
| Graph API failure fetching metadata or MIME | Whole-run abort, no report written | D-102 |

**When to use:** In the per-message loop inside `inventory.py`, immediately after MIME is fetched for a recognized-template message.

**Trade-offs:** This is genuinely new control flow — none of the three existing exception-handling call sites (`run_acquisition`, `run_provenance`, the four CLIs' `main()`) separate these three cases, because v0.1 never needed to: every failure there was fatal by design. The new loop must catch `OriginUnauthenticated` and the new `ReadyMessageAnomaly`-shaped exceptions locally (never letting them propagate past one message), while letting `GraphFailure` (from `graph.py`, e.g. `GraphScanFailed`) propagate all the way up to abort the run.

### Pattern 3: Offline SigV4 expiry as a pure function

**What:** `expires_at(url: str) -> datetime | None` — parse the query string with `urlsplit`/`parse_qs`, pull `X-Amz-Date` and `X-Amz-Expires`, and compute `strptime(date, "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc) + timedelta(seconds=int(expires))`. Returns `None` (never raises) if either parameter is absent or malformed, so the caller can apply the Claude's-Discretion fail-closed rule ("never classify as `downloadable`, report the anomaly").

**When to use:** Once per `ready`-classified order's selected candidate, comparing against `scan_reference_time + expiry_margin` (D-96).

**Example:**
```python
# Source: pattern derived from AWS SigV4 query-parameter docs
# [VERIFIED: docs.aws.amazon.com/AmazonS3/latest/API/sigv4-query-string-auth.html,
#  confirmed via WebSearch this session] — no repo code exists yet.
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit, parse_qs

def presigned_expiry(url: str) -> datetime | None:
    query = parse_qs(urlsplit(url).query)
    date_values = query.get("X-Amz-Date")
    expires_values = query.get("X-Amz-Expires")
    if not date_values or not expires_values:
        return None
    try:
        signed_at = datetime.strptime(date_values[0], "%Y%m%dT%H%M%SZ")
        seconds = int(expires_values[0])
        if not (1 <= seconds <= 604800):  # AWS-documented bounds
            return None
    except (ValueError, IndexError):
        return None
    return signed_at.replace(tzinfo=timezone.utc) + timedelta(seconds=seconds)
```

### Anti-Patterns to Avoid

- **A single inbox-wide `select_candidate()` call:** Returns exactly one `Candidate` — the globally latest message across *all* 34 orders — silently discarding every other order. Already documented in `.planning/research/ARCHITECTURE.md`'s "Anti-Pattern 1"; confirmed again this session by reading `select_candidate`'s `max(by_key.items(), ...)` return `[VERIFIED: vicmap_acquire/candidates.py:312-335]`. Group by `order_id` first.
- **Widening `_subject_order_id`'s allowlist loop:** It answers a yes/no question against a pre-known ID set, not "what order and what kind is this." Build a new classifier instead (Pattern 1).
- **Letting `OriginUnauthenticated` propagate out of the per-message loop:** Turns a legitimate D-95 informational case into a whole-run abort, which is not what D-95 asks for and would make the DEECA-style scenario indistinguishable from a genuine Graph outage.
- **Reading `Candidate`/`RecognizedMessage` fields directly into the report dict:** Bypasses `evidence.py`'s redaction validators; the exact mistake `.planning/research/PITFALLS.md`'s Pitfall 11 describes for the (later) baseline report applies identically here — route every report field through `evidence._require_*`/`fingerprint`/`mask_sender`.
- **Treating `[inventory]`'s addition to `vicmap.toml` as config-only:** It is also a code change to `read_mailbox.load_config`'s exact-set check (see Common Pitfalls).

## Don't Hand-Roll

| Problem | Don't Build | Use Instead | Why |
|---------|-------------|-------------|-----|
| DKIM/DMARC/compauth verification | A custom header parser/verdict evaluator | `vicmap_acquire.origin.verify_authenticated_origin` | Already handles comment-stripping, domain alignment, multi-header cases, and is the proven trust boundary; `[VERIFIED: vicmap_acquire/origin.py:118-198]` |
| HTML email link extraction | A regex over raw HTML | `vicmap_acquire.candidates._mime_archive_links`/`_extract_html_urls` (html5lib tree-based) | Proven against real HTML5 quirks (bare void elements, implicit `</head>` closure, self-closing non-void tags) with a differential fuzz oracle already run (370/2000 leak-direction disagreements found and fixed in v0.1); reuse unchanged for `ready`-kind link extraction |
| Redacted evidence / report scalars | Ad hoc string truncation or manual regex per field | `vicmap_acquire.evidence`'s `fingerprint`, `mask_sender`, `_require_order_id`, `_require_target_table`, `_require_utc_timestamp`, etc. | These are the audited, tested boundary between untrusted mailbox content and operator-visible output; RPT-03 is exactly what they exist to guarantee |
| Presigned-URL signature verification | Attempting to verify or re-derive the SigV4 signature | Nothing — only *parse* the already-signed, already-public `X-Amz-Date`/`X-Amz-Expires` query values | This phase never needs to prove the signature is valid (AWS/S3 does that at download time, which Phase 6 never does); computing expiry is reading metadata, not cryptography |
| Mailbox pagination / throttling | Manual `@odata.nextLink` loop or backoff logic | `python-o365`'s `Query`/`get_messages(limit=None, batch=999)`, already wrapped by `graph.iter_message_metadata` | Already proven at ~231-message inbox scale (this project's actual current volume) per prior research; no code change needed |

**Key insight:** Every hand-roll risk in this phase is a *reuse* risk, not a *build* risk — the danger is copying an existing function's assumptions (single order, abort-on-any-failure, `Candidate`'s shape) into a context where those assumptions no longer hold, not writing insecure code from scratch.

## Common Pitfalls

### Pitfall 1: `select_candidate()` reused across the whole inbox scan

**What goes wrong:** One call to `select_candidate(all_recognized_messages)` returns the single globally-latest message across all orders, discarding the other 33.
**Why it happens:** The function is correct and already proven — it's the *scope* it's applied at that's wrong, and nothing about calling it that way raises an error.
**How to avoid:** Group `RecognizedMessage` objects by `order_id` (a plain dict) before selecting; call the same tie-break key (`(received_datetime_utc, graph_message_id)`) *within* each group.
**Warning signs:** A test inbox with 3+ orders produces a report with only 1 order in it.

### Pitfall 2: `[inventory]`'s addition breaks all four v0.1 CLIs

**What goes wrong:** `read_mailbox.load_config` performs `if set(raw) != {"mailbox", "download", "extraction", "discovery", "database"}: raise AcquisitionFailure("config_invalid")` `[VERIFIED: read_mailbox.py:790]`. The moment `vicmap.toml` gains a sixth `[inventory]` section (required by D-96/D-99/D-100), every one of `read_mailbox.py`, `discover_order.py` (`load_discovery_config` calls `load_config` internally), `stage_order.py`, `publish_order.py` (`load_database_config` calls `load_discovery_config` calls `load_config`) will fail closed on their next run.
**Why it happens:** The check is an exact-set equality, written when the file had exactly five sections; nothing about adding a section elsewhere in the file signals this check needs updating.
**How to avoid:** Widen the literal set to `{"mailbox", "download", "extraction", "discovery", "database", "inventory"}` as part of this phase's work, and add a regression test that runs all four v0.1 CLIs' `load_config`/`load_discovery_config`/`load_database_config` against the *updated* `vicmap.toml` to prove D-99's "must not change" holds. This is a one-line code change with a four-CLI blast radius if missed.
**Warning signs:** Any v0.1 CLI (or its tests) starts raising `config_invalid` after `vicmap.toml` is edited for this phase, with no other config change.

### Pitfall 3: `OriginUnauthenticated` aborts the scan instead of being caught per-message

**What goes wrong:** `recognize_candidate` currently lets `OriginUnauthenticated` propagate uncaught `[VERIFIED: vicmap_acquire/candidates.py:286-293 — no try/except around verify_authenticated_origin]`; `run_acquisition` catches it at the top level and treats it as a fatal `AcquisitionFailure` `[VERIFIED: read_mailbox.py:639-645]`. If the inventory loop reuses this control flow unmodified, a single spoofed-sender message (or a message with a merely malformed `Authentication-Results` header) aborts the *entire* 34-order scan — exactly the DEECA-style scenario D-95 says must be informational-only and non-fatal.
**Why it happens:** v0.1 never needed to distinguish "this one message is untrustworthy" from "the run cannot proceed," because v0.1 processes exactly one order and any untrustworthy candidate *is* a run failure by definition.
**How to avoid:** Catch `OriginUnauthenticated` locally, inside the per-message loop, and route it to the informational section with an authentication-failed reason code; do not let it reach any exception handler that maps to a whole-run abort.
**Warning signs:** A test that includes one auth-failing message alongside 33 good ones raises instead of producing a 34-row report with one informational entry.

### Pitfall 4: Forcing confirmation/order-issue messages through `Candidate`

**What goes wrong:** `Candidate` is `@dataclass(frozen=True)` with `artifact_url: str` as a required field `[VERIFIED: vicmap_acquire/candidates.py:88-94]`. A confirmation or order-issue message has no archive link. Inventing a placeholder value (`""`, a sentinel URL) to satisfy the dataclass constructor creates a value that later code might accidentally treat as real, and `Candidate.selection_key`'s own datetime/ID validation would still run against a "fake" object with no actual link semantics.
**Why it happens:** `Candidate` is the only recognized-message type that exists today, so it's the path of least resistance to reuse.
**How to avoid:** Define a new type (or tagged union) with `kind` as the discriminant, where only `ready` carries a link (Pattern 1).
**Warning signs:** Code that checks `if candidate.artifact_url:` to distinguish message kinds, or a placeholder string like `"n/a"` appearing in a URL field.

### Pitfall 5: Two different order-ID sources can disagree, and D-97's anomaly rule needs both to stay visible

**What goes wrong:** `_archive_order_id` extracts an order ID from the *filename* in the archive URL (`Order_<ID>.zip`), while the subject classifier extracts an order ID from the *subject text*. v0.1's `recognize_candidate` currently treats any mismatch between these two as a hard `OrderIdMismatch` exception (unless `allow_order_id_mismatch` is globally set) `[VERIFIED: vicmap_acquire/candidates.py:296-302]`. D-97 requires this specific case (subject/filename order-ID mismatch on a `ready` message) to become a **per-message anomaly with fallback**, not a candidate-selection-wide toggle.
**Why it happens:** `allow_order_id_mismatch` in v0.1 is a blanket policy flag, evaluated once per acquisition run for one pre-known order; inventory needs a *per-message* anomaly classification that still lets the order be classified from an earlier valid message.
**How to avoid:** Do not reuse `allow_order_id_mismatch` as inventory's mismatch-handling mechanism. Catch the mismatch as a typed condition inside the per-order fallback loop (same disposition tier as 0/2+ links), and never let it silently pass through as if `allow_order_id_mismatch=True` had been set globally.
**Warning signs:** A config change to `allow_order_id_mismatch` silently changes inventory's anomaly reporting behavior for *every* order, not just the one message with a real mismatch.

### Pitfall 6: Reusing v0.1's blanket "any failure aborts, return 1" `main()` pattern

**What goes wrong:** `read_mailbox.main()`'s pattern is: any `AcquisitionFailure` (which by that point already wraps every meaningful error) → render failure, return 1 `[VERIFIED: read_mailbox.py:1005-1020]`. `run_baseline.py --inventory-only` needs the opposite disposition for most conditions: exit 0 with a written report even when every single order needs operator action (D-103), and exit non-zero *only* for scan/config/report-write failures (D-104) — a narrower failure surface than v0.1's CLIs, not the same one.
**Why it happens:** Copy-pasting the proven `main()` shell is the fastest way to stand up a new CLI, but it inverts the intended semantics here.
**How to avoid:** Design `run_baseline.py`'s exit logic from D-103/D-104 directly: only `GraphFailure`-class exceptions, config-load failures, and report-write failures produce a non-zero exit; every other condition (including every order being classified `expired`/`order-issue`/`no-ready-notification`/anomaly) is a normal, successful, exit-0 run.
**Warning signs:** A test where 34/34 orders are `expired` (a legitimate, common outcome per PROJECT.md's inbox snapshot — 13 known-expired orders exist today) causes `run_baseline.py --inventory-only` to exit non-zero.

## Code Examples

### Reusing `graph.iter_message_metadata` with a far-past cutoff (INV-01: no lookback window)

```python
# Source: vicmap_acquire/graph.py:162-174 [VERIFIED]
# iter_message_metadata rejects any cutoff that is not an aware, UTC datetime:
#   if (
#       not isinstance(cutoff_utc, datetime)
#       or cutoff_utc.tzinfo is None
#       or cutoff_utc.utcoffset() is None
#       or cutoff_utc.utcoffset() != timezone.utc.utcoffset(cutoff_utc)
#   ):
#       raise GraphScanFailed()
#
# "No lookback window" therefore means passing a deliberately far-past,
# still-valid UTC datetime -- never None and never a naive datetime.
from datetime import datetime, timezone

INVENTORY_CUTOFF = datetime(2000, 1, 1, tzinfo=timezone.utc)  # illustrative; the
# planner should pick a fixed constant clearly older than any conceivable
# order (mailbox delivery history starts 2026-08-19 per PROJECT.md), not
# derive it from "days ago" the way AcquisitionConfig.lookback_days does.
```

### Reusing the existing atomic-write idiom for the report file (D-100/D-104)

```python
# Source: pattern adapted from vicmap_acquire/publish.py:1558-1589 [VERIFIED]
# write_summary's exact idiom: tempfile.NamedTemporaryFile(delete=False) in the
# same directory, flush + fsync, then os.replace, then fsync the directory.
# report.py should follow the identical sequence for reports/<ts>/inventory.json
# so a failed write can never leave a half-written report on disk, and a
# failed write is what D-104 requires to be surfaced as a hard, non-zero
# failure (never silently swallowed the way _fsync_directory's own
# best-effort cleanup is).
```

### Existing sender/subject gate to model the new classifier's entry point on

```python
# Source: vicmap_acquire/candidates.py:265-274 [VERIFIED]
sender = metadata.sender.strip()
if sender.casefold() not in {
    item.strip().casefold() for item in candidate_policy.allowed_senders
}:
    return None
subject_order_id = _subject_order_id(
    metadata.subject, candidate_policy.allowed_order_ids
)
if subject_order_id is None:
    return None
# -- MIME is only fetched below this point. The new classifier must
#    preserve this exact ordering (sender check, then subject-template
#    check, both on metadata alone) so D-101's "MIME fetched only for
#    allowlisted-sender + template-matching subjects" holds structurally,
#    not just by convention.
```

## State of the Art

| Old Approach (v0.1, this codebase) | New Approach (Phase 6) | When Changed | Impact |
|--------------------------------------|--------------------------|---------------|--------|
| `allowed_order_ids` pre-configures which order to look for | Order IDs extracted from subject text; `allowed_order_ids` unused by inventory (D-99) | This phase | Subject recognition becomes a classifier, not an allowlist match |
| Any recognition/authentication failure aborts the whole run | Three-tier disposition: informational (D-95), per-message anomaly with fallback (D-97), whole-run abort (D-102) | This phase | New control-flow requirement; cannot reuse `run_acquisition`'s except-clause structure as-is |
| `select_candidate()` picks one global winner | Group-by-`order_id` then select within each group | This phase (documented already in `.planning/research/ARCHITECTURE.md`) | Prevents 33/34 orders silently disappearing |
| Link validity discovered by attempting a download (`DownloadExpiredOrMissing` on HTTP 404) | Computed offline from `X-Amz-Date`/`X-Amz-Expires`, no network call at all | This phase (INV-06: inventory never downloads) | Classification no longer depends on network reachability or download policy |

No third-party library versions changed; there is nothing to deprecate in this phase's own dependency surface.

## Assumptions Log

| # | Claim | Section | Risk if Wrong |
|---|-------|---------|---------------|
| A1 | Exact subject text for the **confirmation** email is `"Your DataShare Order <ID> is confirmed"`-shaped or similar — no verbatim string exists in any `.planning/` artifact or repo code this session could find (`grep` across `.planning/` for confirmation-subject text returned nothing beyond the general description in PROJECT.md/CONTEXT.md) | Subject recognition (Claude's Discretion, User Constraints) | HIGH — a regex built on a guessed template will either miss real confirmation emails (INV-02 fails, they get silently ignored) or, worse, false-positive-match an unrelated subject. This is the single highest-risk gap in this research; see Open Questions |
| A2 | Exact subject text for the **order-issue** email is `"There was an issue with your DataShare Order <ID>"`-shaped — CONTEXT.md itself calls this "-style", i.e. not verbatim | Subject recognition | HIGH — same failure mode as A1; order-issue is also the D-94 tie-break case (latest-event-wins against ready notifications), so a missed match silently mis-classifies an order as `downloadable`/`expired` instead of `order-issue` |
| A3 | Exact subject text for the untrusted DEECA `gis.helpdesk@deeca.vic.gov.au` cancellation notice is unknown verbatim | Architecture (informational path) | MEDIUM — this message is from an untrusted sender, so it never drives classification either way (D-95/INV-05); the risk is only that the report's informational-order-ID extraction (a lighter-weight regex over any subject, not the strict template classifier) might not recognize its shape well enough to extract an order reference for display |
| A4 | A cutoff constant like `datetime(2000, 1, 1, tzinfo=timezone.utc)` is an acceptable "no lookback window" value for `python-o365`'s underlying OData `receivedDateTime ge <cutoff>` filter, with no adverse behavior (timeout, malformed filter) at that extreme | Code Examples | LOW — worst case is a Graph API rejection of an unusually old ISO date, which would surface immediately as a `GraphScanFailed` during manual testing, not a silent misclassification |
| A5 | `X-Amz-Date`/`X-Amz-Expires` are present as plain (non-URL-encoded beyond standard percent-encoding) query parameters on every DataShare presigned URL, matching the general S3 SigV4 query-auth format, with no DataShare-specific customization | Standard Stack, Code Examples | MEDIUM — if DataShare's actual delivery links differ from the generic AWS S3 presigned-URL shape (e.g. a CloudFront signed URL instead, which uses different parameter names), the offline expiry parser would need different parameter names entirely. `vicmap.toml`'s `allowed_url_prefixes` (`https://s3.ap-southeast-2.amazonaws.com/cl-isd-prd-datashare-s3-delivery/`) strongly suggests direct S3, not CloudFront, which supports this assumption but a real captured link was not inspected this session |

**If this table is empty:** N/A — see above; A1/A2 are HIGH risk and should be resolved before the planner finalizes the subject-classifier task.

## Open Questions (RESOLVED)

1. **What is the verbatim subject text for confirmation and order-issue emails, and for the DEECA cancellation notice?** — RESOLVED (by plan): 06-01 Task 3 is a blocking human checkpoint where the operator confirms verbatim templates from a live read-only subject scan before 06-02 builds the classifier.
   - What we know: Both *ready* subject formats are verbatim-known and already used in `tests/test_candidates.py` (`"Your DataShare Order {order_id} is ready to download"`) and confirmed in PROJECT.md/CONTEXT.md, including the newer variant `"Your order #<ID> is ready to download"` (first observed 2026-09-23). Two confirmation-only orders (`E5H4XZ`, `L8I5KJ`) and one order-issue email and one DEECA cancellation email are known to *exist* in the real inbox (PROJECT.md's inbox snapshot), but no artifact in this repository or `.planning/` records their subject text verbatim.
   - What's unclear: Whether the operator/orchestrator who ran the prior read-only metadata scan captured the exact subject strings anywhere outside their own memory of that session — this repo has no scan-output file, log, or fixture with that text.
   - Recommendation: Before (or as the first task of) planning the subject classifier, run a **read-only, subject-only** Graph metadata scan (exactly the same call `graph.iter_message_metadata` already makes — no MIME fetch, no credential exposure beyond what v0.1 already performs) and have the operator paste back the verbatim subject lines for the confirmation, order-issue, and DEECA messages at a `checkpoint:human-verify` gate. This is cheap (metadata-only, same mechanism already proven safe) and removes the single largest correctness risk in this phase.

2. **Does the D-97 "no valid ready email remains" case become a distinct `anomaly` status or fold into `no-ready-notification` with a note?** — RESOLVED (planner decision, 06-01 objective): folds into `no_ready_notification` with the unusable messages listed as anomalies; INV-04 and ROADMAP success criterion 2 name exactly four states, so no fifth status.
   - What we know: CONTEXT.md explicitly defers this exact decision to the planner ("the planner decides").
   - What's unclear: Whether downstream phases (Phase 9's operator-zip-for-expired-orders flow, Phase 10's completion report) would need to distinguish "no ready email ever existed" from "a ready email existed but was corrupt/ambiguous" as separate states, or whether folding them is safe because both require the same operator action (supply a zip).
   - Recommendation: Lean toward a distinct `anomaly` status with a `previous_status_if_valid` hint, since RPT-02's operator-action list benefits from telling the operator "a ready email arrived but couldn't be parsed" (investigate the email) apart from "no ready email arrived at all" (nothing to investigate, just wait or escalate to the vendor) — these suggest different next actions even though both currently route to the same Phase 8 zip-intake mechanism.

## Environment Availability

| Dependency | Required By | Available | Version | Fallback |
|------------|------------|-----------|---------|----------|
| Microsoft Graph mailbox access (`automations@vegetationlink.com.au`) | INV-01 (the entire scan) | Not probed this session (requires live credentials/network; this research session did not attempt a live Graph call) | — | None — this is the phase's core dependency; v0.1's proven `GraphMailbox` adapter is the only path |
| `python-o365` 2.1.0 | Graph transport | ✓ | 2.1.0 (confirmed installed, this session) | — |
| `psycopg` 3.3.4 | Not used this phase | ✓ (irrelevant to Phase 6) | 3.3.4 | — |
| Local filesystem write access to a new `reports/` directory | RPT-01/D-100/D-104 | ✓ (same filesystem `artifacts/`/`runs/` already write to) | — | — |

**Missing dependencies with no fallback:** None identified — a live Graph mailbox connection is required and has no fallback, but this is unchanged from every prior phase (v0.1 already depends on it identically).

## Validation Architecture

### Test Framework

| Property | Value |
|----------|-------|
| Framework | `unittest` (Python standard library) `[VERIFIED: .planning/codebase/TESTING.md]` |
| Config file | none — discovery via `python -m unittest discover -s tests -p 'test_*.py'` |
| Quick run command | `python -m unittest tests.test_candidates -v` (or the new `tests.test_inventory`/`tests.test_report` once they exist) |
| Full suite command | `python -m unittest discover -s tests -p 'test_*.py' -v` |

### Phase Requirements → Test Map

| Req ID | Behavior | Test Type | Automated Command | File Exists? |
|--------|----------|-----------|-------------------|-------------|
| INV-01 | Whole-inbox scan, no lookback, order ID from subject | unit | `python -m unittest tests.test_inventory.InventoryScanTest -v` | ❌ Wave 0 |
| INV-02 | Both ready formats + confirmation/order-issue/unrelated correctly discriminated | unit + differential oracle | `python -m unittest tests.test_subject_classifier -v` | ❌ Wave 0 |
| INV-03 | Per-order latest selection, deterministic tie-break | unit | `python -m unittest tests.test_inventory.PerOrderSelectionTest -v` | ❌ Wave 0 |
| INV-04 | Four-way classification, offline expiry | unit | `python -m unittest tests.test_expiry -v` | ❌ Wave 0 |
| INV-05 | Untrusted-sender / auth-failed messages never drive classification | unit | `python -m unittest tests.test_inventory.InformationalPathTest -v` | ❌ Wave 0 |
| INV-06 | `--inventory-only` performs no downloads/DB writes | unit (assert `download.download_artifact`/`psycopg` never imported/called) | `python -m unittest tests.test_run_baseline -v` | ❌ Wave 0 |
| RPT-01/02/03 | Report shape, redaction, operator actions | unit | `python -m unittest tests.test_report -v` | ❌ Wave 0 |
| (regression) | v0.1 CLIs unaffected by the 6th `[inventory]` TOML section | unit | `python -m unittest tests.test_read_mailbox tests.test_discover_order tests.test_stage_order tests.test_publish_order -v` | ✓ existing files, extend with a new-shape-config test |

### Sampling Rate

- **Per task commit:** the relevant module's quick test command above
- **Per wave merge:** `python -m unittest discover -s tests -p 'test_*.py' -v`
- **Phase gate:** full suite green before `/gsd-verify-work`

### Wave 0 Gaps

- [ ] `tests/test_subject_classifier.py` — covers INV-02; must include a differential-oracle-style pass once the real subject templates from Open Question 1 are confirmed (per the project's memory note: hand-written tests share the code's blind spot for parsing/visibility logic — mirror the same fuzz-against-independent-oracle discipline v0.1 used for HTML visibility, here applied to regex-vs-known-real-subject-corpus matching)
- [ ] `tests/test_expiry.py` — covers INV-04, pure function, no fixtures needed beyond synthetic query strings
- [ ] `tests/test_inventory.py` — covers INV-01/03/05, per-order grouping and disposition
- [ ] `tests/test_report.py` — covers RPT-01/02/03, redaction assertions (no raw URL/subject/body substrings in output, mirroring `tests/test_discovery.py`'s `assertNotIn("pyogrio", ...)` pattern already established in this codebase)
- [ ] `tests/test_run_baseline.py` — covers INV-06 and D-103/D-104's exit-code contract
- [ ] Regression additions to the four existing v0.1 CLI test files proving the widened `load_config` section-set check does not change their behavior (Common Pitfall 2)

## Security Domain

### Applicable ASVS Categories

| ASVS Category | Applies | Standard Control |
|---------------|---------|-----------------|
| V2 Authentication | yes | Sender identity is bound to a passing DKIM/DMARC/compauth verdict, not the mailbox-supplied `From` label alone — `vicmap_acquire.origin.verify_authenticated_origin`, unchanged and reused |
| V3 Session Management | no | No user sessions; this is a credentialed batch process |
| V4 Access Control | yes | Sender allowlist (`[mailbox] allowed_senders`) is the authorization boundary for "this message may drive classification"; untrusted senders are structurally limited to the informational report section (D-95/INV-05) |
| V5 Input Validation | yes | New regex subject classifier and the offline SigV4 expiry parser are both untrusted-input parsers (mailbox content, presigned URL query strings); both must fail closed (no match / unparseable → never `downloadable`, never a false order-ID extraction) |
| V6 Cryptography | no (this phase) | Phase 6 never verifies or generates a signature — it only reads already-public, already-signed query parameters. No cryptographic operation is performed by this phase's code |

### Known Threat Patterns for this stack

| Pattern | STRIDE | Standard Mitigation |
|---------|--------|---------------------|
| Spoofed sender claiming an allowlisted address | Spoofing | `verify_authenticated_origin`'s DKIM/DMARC/compauth check, domain-aligned (`_domain_aligned`); a failure routes to informational-only, never classification (D-95) — already proven in v0.1, reused unchanged |
| Malformed/adversarial HTML or plain-text body crafted to smuggle a second archive link or hide the real one | Tampering | `_mime_archive_links`/html5lib tree-based visibility, already fuzz-oracle-tested in v0.1; a 0-or-2+-link outcome is a fail-closed anomaly (D-97), never a silent pick-one |
| A crafted subject line designed to match the regex classifier and extract an attacker-chosen order ID | Tampering / Spoofing | The classifier only runs its output through further processing *after* the sender's authenticity is independently verified (Pattern 1's ordering) — a subject match from an unauthenticated sender never reaches order classification, only the informational section |
| Report leaking a live presigned URL, full message ID, or raw subject/body text | Information Disclosure | Every report field routed through `evidence.py`'s `_require_*`/`fingerprint`/`mask_sender` validators (RPT-03); never read raw `Candidate`/`RecognizedMessage`/metadata fields directly into the report dict (mirrors `publish.assemble_summary`'s exact discipline) |
| A single crafted message causing the whole scan to abort repeatedly (denial of legitimate orders' visibility) | Denial of Service | Per D-97, a malformed *message* is a per-message anomaly, not a run-aborting condition — only genuine Graph/MIME *fetch* failures (D-102) abort the run, and those are not attacker-controlled by mailbox content alone |

## Sources

### Primary (HIGH confidence)
- Direct reading of this repository, this session: `vicmap_acquire/candidates.py`, `graph.py`, `origin.py`, `evidence.py`, `download.py`, `publish.py` (partial, `assemble_summary`/`write_summary`), `read_mailbox.py`, `vicmap.toml`, `tests/test_candidates.py`, `.gitignore`, `.planning/WINDOWS.md`, `.planning/config.json`
- `.planning/phases/06-inbox-inventory-classification-and-report/06-CONTEXT.md` — locked decisions D-94..D-104, Claude's Discretion, canonical references
- `.planning/REQUIREMENTS.md`, `.planning/ROADMAP.md`, `.planning/STATE.md`, `.planning/PROJECT.md` — requirement text, phase goal/success criteria, inbox snapshot facts, milestone decisions
- Local environment checks, this session: `python3 -c "import O365; print(O365.__version__)"` → `2.1.0`; `python3 -c "import psycopg; print(psycopg.__version__)"` → `3.3.4`
- [AWS: Authenticating Requests: Using Query Parameters (SigV4)](https://docs.aws.amazon.com/AmazonS3/latest/API/sigv4-query-string-auth.html) — confirmed via WebSearch this session: `X-Amz-Date` format (`yyyyMMddTHHmmssZ`), `X-Amz-Expires` bounds (1–604800 seconds)

### Secondary (MEDIUM confidence)
- `.planning/research/SUMMARY.md`, `ARCHITECTURE.md`, `PITFALLS.md`, `FEATURES.md`, `STACK.md` — prior v0.2 research session (2026-09-30, before `/gsd-discuss-phase`); reused for architectural framing and cross-checked against this session's own direct code reading. Where this document's own reads confirmed a claim with a line citation, it is marked `[VERIFIED]` above rather than re-citing the prior research file; where a claim rests only on the prior file's own (uncited-this-session) authority, it is treated as `[CITED: .planning/research/<file>.md]`-equivalent, not independently re-verified
- `.planning/milestones/v0.1-phases/01-trusted-graph-acquisition/01-CONTEXT.md` — D-09/D-10 (selection ordering), D-17/D-18 (redaction conventions), read directly this session (grep-targeted, not full read)

### Tertiary (LOW confidence)
- None used for load-bearing claims in this document. The one genuine unresolved gap (exact subject text for three message kinds, Assumptions A1–A3) is explicitly flagged as unverified rather than filled with a guessed source.

## Metadata

**Confidence breakdown:**
- Standard stack: HIGH — zero new dependencies, every mechanism directly read from working, tested code this session
- Architecture: HIGH for integration points (grounded in line-cited code reads); MEDIUM for the exact shape of the new `RecognizedMessage`/disposition types, which are design recommendations, not yet-written code
- Pitfalls: HIGH — five of six pitfalls are grounded in specific line numbers read this session, not general pattern-matching
- Subject-template correctness (INV-02's core input): LOW — this is the one area this research could not close; see Open Questions

**Research date:** 2026-09-30
**Valid until:** Effectively indefinite for the architectural/code findings (stable, already-merged code); the subject-template gap (Open Question 1) should be closed before or during planning, not left to executor discovery, since it is cheap to resolve now and expensive to discover mid-implementation
