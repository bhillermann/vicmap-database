# Pitfalls Research

**Domain:** Inbox-wide multi-order batch loading, extending a proven single-order email-to-PostGIS pipeline
**Researched:** 2026-09-30
**Confidence:** HIGH for findings grounded directly in this codebase (candidates.py, naming.py, publish.py, vicmap.toml, WINDOWS.md); MEDIUM for general batch/idempotency/lock patterns cross-checked against multiple external sources; LOW for anything about the real content of the 34 live orders (not inspected — per task boundary, mailbox/DB/download links were not accessed for this research)

## Critical Pitfalls

### Pitfall 1: Treating the single-order design as "just wrap it in a loop"

**What goes wrong:**
The batch orchestrator is built as a `for order_id in discovered_orders: run_the_v0.1_pipeline(order_id)` loop, but the v0.1 pipeline was never a per-order *function* — it is single-order by hard assertion. `discover_order.py` and `publish_order.py` both contain `if len(run_config.allowed_order_ids) != 1: raise ...`, and `vicmap_acquire/candidates.py`'s `_subject_order_id()` only recognizes an exact-string match of `"Your DataShare Order {order_id} is ready to download"` for order IDs already present in `vicmap.toml`'s `allowed_order_ids` list. The whole recognition path assumes the order ID is supplied by the operator up front, not discovered from the inbox. `vicmap.toml`'s `lookback_days = 15` also only reaches back 15 days from run time — with today 2026-09-30 and orders since 2026-08-19 (42 days), the current config would silently miss most of the inbox on its own.

**Why it happens:**
v0.1 proved the pipeline for exactly one known order (`OK0VUZ`), so "single order, pre-configured" was baked into config shape and into two CLIs' entry assertions, not left as an incidental default. Naively looping the existing CLIs subprocess-style reproduces every one of those assumptions per order and additionally requires either 34 separate `vicmap.toml` files or a wrapper that mutates config per iteration — a race-prone and easy-to-get-wrong pattern.

**How to avoid:**
Treat "discover order IDs from the inbox" and "recognize a ready email whose format wasn't known in advance" as new, separate capabilities from "process one known order," not a config change. Extend `_subject_order_id()` (or add a sibling recognizer) to extract the order ID *from* the subject for both known ready-subject formats (`Your DataShare Order <ID> is ready to download` and `Your order #<ID> is ready to download`) and to classify `confirmation-only` and `issue with your order` subjects separately, rather than only matching a pre-known allowlist. Keep the sender/DKIM/DMARC trust check as the actual boundary (it is orthogonal to the subject format). Refactor `discover_order.py`/`publish_order.py`'s single-order assertions into a per-order call the batch driver invokes in-process, not via CLI subprocess-per-order with mutated config files.

**Warning signs:**
A design that generates or copies `vicmap.toml` per order; a batch script that shells out to `discover_order.py`/`publish_order.py` as black boxes; `allowed_order_ids` still driving *what to search for* rather than being replaced by inbox-wide discovery; `lookback_days` left at 15 with no explicit widening or removal decision recorded.

**Phase to address:**
Inbox discovery & classification phase (first phase of v0.2) — must land before any batch orchestration phase, since orchestration has nothing to iterate over without it.

---

### Pitfall 2: Picking "latest delivery" per order without first grouping by order

**What goes wrong:**
`vicmap_acquire/candidates.py`'s `select_candidate()` already implements the right idea — `max()` by `(received_datetime_utc, graph_message_id)` — and it is oracle-tested for a single order's candidate set. Applied naively across the whole inbox (231 messages, 34 orders), a single `select_candidate()` call over *all* candidates returns only the single globally-latest message, discarding 33 other orders. The reverse mistake — selecting per message rather than per order — processes every duplicate/out-of-order ready email as if it were a new order, re-running the whole pipeline 19+ times for orders with recurring ready notifications.

**Why it happens:**
The existing selection primitive is correct but was proven at a scope (one order) that hides the need for a prior grouping step. It is easy to reuse the function as-is and assume "latest" implicitly means "latest overall."

**How to avoid:**
Group recognized candidates by `order_id` first, then call the existing `select_candidate()` (or its selection key) independently within each group. Keep the existing stable tie-break (`received_datetime_utc`, then `graph_message_id`) — it already resolves same-timestamp duplicate ready emails deterministically. Confirmation-only and issue-with-your-order messages must be excluded from the "latest ready delivery" candidate pool but still recorded (per order) so the baseline report can state "no ready notification" or "order issue" instead of silently omitting the order.

**Warning signs:**
One `select_candidate()` call across the whole inbox scan result; an order with 19 ready notifications processed 19 times; an order with only a confirmation email missing entirely from the final report instead of being classified as such.

**Phase to address:**
Inbox discovery & classification phase.

---

### Pitfall 3: Guessing at S3 presigned-link expiry by attempting the download

**What goes wrong:**
The classification step ("downloadable" vs "expired link — flag for operator zip") is implemented by just trying the existing bounded-hop downloader against every recurring order's latest link and catching a failure, conflating a genuinely expired link with a transient network error, a redirect-hop trust-boundary rejection (`allowed_hosts`/`allowed_url_prefixes` mismatch), or a `max_bytes` overrun. All of these currently raise similar-looking download failures in v0.1's single-order code path.

**Why it happens:**
There is no existing "is this link still valid" check in the codebase — v0.1 only ever downloaded one link that was known-good at build time. Reusing the download path itself as the probe is the path of least resistance, but S3 presigned URLs carry `X-Amz-Date` and `X-Amz-Expires` query parameters that let expiry be computed *before* attempting any network call, and an actually-expired link produces a specific, distinguishable 403 (`AccessDenied` / "Request has expired") rather than a generic failure.

**How to avoid:**
Compute expiry locally from the presigned URL's own query parameters first, and classify a link as expired without making a request when the computed expiry has passed. For links that appear unexpired but still fail, distinguish the specific expired-link error body/status from other download failures (timeout, host-not-allowed, byte-limit) and only fall into "flag for operator zip" on a confirmed expiry signal — anything else should hard-stop and report the real cause, not silently reclassify as "expired."

**Warning signs:**
Every download failure of any kind gets reported to the operator as "link expired, please supply a zip"; the classifier follows or partially fetches a link purely to test whether it is alive, outside the existing bounded/authorized download machinery.

**Phase to address:**
Inbox discovery & classification phase (classification logic), verified against real expired links from the 13 single-2026-08-19-notification orders once available.

---

### Pitfall 4: Operator-supplied zips quietly becoming a second, weaker trust path

**What goes wrong:**
The existing provenance sidecar (`artifacts/Order_OK0VUZ.provenance.json`) has fields — `byte_count`, `message_fingerprint`, `order_id`, `sha256` — that are only meaningful because they were all populated from a single, DKIM/DMARC-verified email's trusted download. If an operator-supplied zip reuses the *same* provenance schema and the same downstream consumers (audit records, the baseline report) can't tell the difference, a zip an operator drops in without an accompanying ready email (or with a filename that merely looks right) gets treated as equivalently trustworthy as an email-verified artifact — silently erasing the DKIM/DMARC/sender trust boundary the milestone explicitly wants preserved.

**Why it happens:**
Reusing an existing, working data shape is the natural move, and "it has a checksum, so it's provenanced" feels sufficient. But a checksum only proves the file's bytes are self-consistent; it says nothing about who the bytes actually came from unless it's checked *against* something (an order ID and expected filename from a trusted-email record already on file for that order).

**How to avoid:**
Require that an operator-supplied zip is only accepted for an order that already has a trusted, DKIM/DMARC-verified email on record classified as "expired link" or "order issue" — never for an order with no trusted email at all. Bind the accepted zip's filename/order-ID to that trusted email record before extraction runs, compute and store its SHA-256, and record a `provenance_source` field (`email_download` vs `operator_supplied`) that is distinct at both the schema and the reporting level, never inferred from field presence. Reject a supplied zip whose contents (layer names, extents, row-count order of magnitude if a prior version exists) are wildly inconsistent with the order's known declared content, treating a content mismatch as fail-closed rather than a warning.

**Warning signs:**
`provenance.json` for an operator-supplied order looks structurally identical to an email-downloaded one with no distinguishing field; the baseline report cannot tell a reader which orders were operator-supplied; a zip is accepted for an order the mailbox has no trusted record of at all; extraction/staging code paths do not care which provenance source produced the archive.

**Phase to address:**
Operator zip ingestion phase — should follow (not precede) inbox discovery, since it depends on already having a trusted-email record to bind the zip against.

---

### Pitfall 5: A single "the batch failed" outcome instead of per-order isolation

**What goes wrong:**
34 orders, each independently downloadable/extractable/loadable, get wrapped in a batch script with one big try/except (or none), so a single order's failure — a staging validation failure, a disk-full extraction, a collision — aborts every order that would have succeeded after it, or worse, leaves some orders half-published with no record of which ones. The "baseline" the milestone wants (every order, every layer, status, outstanding actions) can't be produced from a batch that stops on first failure.

**Why it happens:**
v0.1's four CLIs were each designed to hard-stop the *one* order they were given — that is the correct behavior at that scope. Composing 34 of those calls without an explicit per-order transaction/failure boundary just inherits "hard-stop the run" at the wrong scope.

**How to avoid:**
Give the batch driver an explicit per-order outcome record (success / classified-non-downloadable / failed-with-reason) collected independently for every order, continuing to the next order after a failure, and never letting one order's exception unwind the whole batch. Each order's acquire→discover→stage→publish sequence should remain its own all-or-nothing unit exactly as v0.1 proved (staging validation gate, single-transaction promotion) — the new requirement is that failure of that unit must not affect sibling units. Persist the per-order outcome durably (Postgres, not just in-memory/log) as it happens, so a batch that is itself interrupted mid-run (killed, host restarted) can be resumed from durable per-order state rather than restarted from scratch.

**Warning signs:**
No per-order try/except boundary in the batch driver; the baseline report generator has to reconstruct "what happened" from journald logs after the fact instead of from durable rows; one order's `LoadFailed` exception propagates past the order loop.

**Phase to address:**
Batch orchestration phase — this is the core new capability the milestone adds; treat it as its own phase rather than a detail of inbox discovery or reporting.

---

### Pitfall 6: A batch-wide lock that is either too coarse or leaks on crash

**What goes wrong:**
v0.1 deliberately deferred concurrent-run locking to OPS-05 (WINDOWS #16's resolution notes "concurrent-run locking deferred to OPS-05") — no locking mechanism exists in this codebase today. Building it for the first time at batch scope risks two opposite failures: a lock held for the *entire* multi-hour batch (so a crash mid-run leaves a stale lock that blocks every subsequent daily run until manually cleared), or a lock scoped so narrowly (per-order) that two overlapping batch invocations can still race on the same order's staging schema.

**Why it happens:**
"Single-run lock" sounds like a small addition on top of an already-safe pipeline, but the pipeline's existing safety (per-order transactions, durable publication markers) was proven at single-order scope where a second concurrent run was out of scope by construction (`allowed_order_ids` had exactly one entry). Batch mode is the first time two runs could plausibly overlap (a slow prior day's run still executing when today's systemd timer fires).

**How to avoid:**
Use a Postgres session-level advisory lock held for the duration of the whole batch run, released explicitly in a `finally` block, so a crashed process automatically drops the lock when its connection closes (no manual stale-lock cleanup script needed) rather than a lock row in a table that can be orphaned. Keep the lock scope at "one batch run at a time," not per-order — per-order isolation is already handled by Pitfall 5's outcome boundary and the existing per-order transaction/marker design, so the lock only needs to prevent two whole batches overlapping. Do not hold the advisory lock across a pooled/reused connection that might be handed to unrelated work.

**Warning signs:**
Lock implemented as a row in a table with a manually-cleared "in progress" flag; no test exercises "process killed mid－run, does the next run's lock acquisition succeed"; lock acquired and released around each order individually rather than around the whole run.

**Phase to address:**
Batch orchestration phase, alongside the per-order failure isolation work.

---

### Pitfall 7: Cross-order collision detection scoped like the existing per-manifest check

**What goes wrong:**
`vicmap_acquire/naming.py`'s collision detection is explicitly scoped to "exactly the profiles passed to it" in one call — its own comment states "D-23 never opens a database connection," i.e. it never checks live Postgres state, only the layers within one order's single manifest. If the batch driver runs `naming.py`'s collision check independently per order (reusing it exactly as v0.1 built it), two *different* orders whose geodatabases both contain, say, an `ADDRESS` layer will each pass their own per-order check cleanly and only collide when order B's `publish_order.py` tries to promote into a target table order A already published into — discovered late, mid-transaction, instead of before either order's staging work begins.

**Why it happens:**
The existing collision check is correct and well-tested for its proven scope (one manifest); reusing it unchanged silently narrows "collision detection" back down to that scope even though the requirement is now cross-order.

**How to avoid:**
Before running any order's staging/publish, resolve the target table name for every discovered layer across *all* orders being batched (using the existing per-order normalization logic first), and run a collision check across that combined set — hard-stopping and naming both colliding orders, per the requirement — before any order in the batch begins staging. Separately, also check the aggregate target-name set against tables already published from a *previous day's* batch run (live catalog or `vicmap_audit` state), since a same-day collision check alone won't catch a new order colliding with an old order's already-published table.

**Warning signs:**
Collision detection still invoked once per order with no shared cross-order accumulator; a same-named layer from two different orders both succeed independently and the second `publish_order.py` promotion fails with a raw Postgres "relation already exists" instead of the closed-vocabulary collision error naming both orders.

**Phase to address:**
Batch orchestration phase (or a preceding "batch planning" step within it) — must run before any order's staging work starts, not interleaved with per-order execution.

---

### Pitfall 8: Building a new idempotency key that ignores the durable markers already proven in v0.1

**What goes wrong:**
v0.1 already solved order-scoped idempotency once, painfully — `vicmap_audit.publication` (per-layer durable marker plus a live `pg_class` OID check) and `vicmap_audit.staging_validation` (PASS row per `(run_ts, manifest_digest)`) exist and are proven live (WINDOWS #16's fix). A batch-scoped idempotency design that invents a *new* dedup key — e.g. Graph message ID alone — without reconciling it against the existing order/manifest-scoped markers can produce two different notions of "already done" that disagree: the message-level key says "new," the manifest/publication markers say "already published," and the batch either re-runs a real no-op (wasting hours re-downloading/re-validating a multi-GB archive) or, worse, skips a genuinely new delivery because a duplicate ready email for the same order shares an order ID with an already-processed one.

**Why it happens:**
"Message ID" is the most visible, readily available identifier when scanning the inbox, so it's tempting to key everything off it. But a message ID only proves a specific email was seen once — it does not prove the *content it points to* changed, and it is not what the existing publish/staging markers were built around.

**How to avoid:**
Layer idempotency keys to match what each layer of the system actually needs to answer: message ID (or its fingerprint) for "have I already processed this specific email" at the discovery/candidate-selection layer; order ID + manifest digest for "does this order's content already match what's published" at the staging/publish layer (reusing the existing `vicmap_audit.staging_validation`/`publication` tables rather than parallel new ones); and artifact SHA-256 for "is this the exact same bytes I already downloaded," which is the right check for detecting a duplicate ready email that re-delivers identical content (skip re-download/re-stage entirely, not just re-mark-as-done). Keep the duplicate-detection state (has this been processed) in the same transaction as the state it protects, per existing `vicmap_audit` pattern, not in a separate in-memory or file-based set.

**Warning signs:**
A new "processed messages" table or file introduced that duplicates what `vicmap_audit.publication`/`staging_validation` already track; a re-run re-downloads and re-validates an order whose manifest digest and publication marker already match; "idempotent re-run" tested only at the whole-batch level, never at the single-duplicate-ready-email level.

**Phase to address:**
Batch orchestration phase (OPS-01/OPS-02 requirements) — should be designed explicitly as an extension of the existing `vicmap_audit` schema, not a parallel system.

---

### Pitfall 9: Adopting `vicmap.vmadd_address` by loosening the fail-closed promotion check, not by proving it

**What goes wrong:**
`vicmap.vmadd_address` (the real `OK0VUZ` table from v0.1, 4,222,035 rows) predates `vicmap_audit.publication`'s marker — it was published before that marker mechanism existed, so it has no marker row. `publish_order.py`'s promotion logic (the WINDOWS #16 fix) classifies every layer against durable markers plus a live `pg_class` OID *before any DDL runs*, and fails closed on unprovable state by design. The tempting "fix" for this specific order is to special-case it — skip the marker check for this one table, or backfill a marker row without actually re-verifying the live table matches what the marker would claim — which reintroduces exactly the unprovable-state risk WINDOWS #16 was fixed to prevent, just for one table instead of all of them.

**Why it happens:**
It's a legitimate one-time situation (a real table that genuinely predates the marker mechanism), and the immediate goal — "let `OK0VUZ`'s recurring updates publish" — is easy to satisfy by weakening the check rather than by building an explicit, narrow, one-time adoption path that still proves what it claims.

**How to avoid:**
Build an explicit "adopt legacy table" action that independently verifies the live table's actual state (schema, `pg_class` OID, row count, reader grants) matches what a marker *would* assert, writes a real marker row backed by that verification (not a synthetic/backfilled one), and only then allows the normal promote-or-resume path to treat it identically to any other marked table. This adoption path should be a distinct, auditable, one-time operation — not a permanent branch in the general publish logic that treats "no marker" as "trust it anyway" for any future table. Never let "the table already exists and looks fine" alone stand in for the marker.

**Warning signs:**
A conditional in `publish_order.py`'s classification logic that treats missing-marker as OK for tables matching a hardcoded name; a marker row inserted without independently re-querying the live table's actual state; the adoption path reused later for a different, non-legacy table "because it was convenient."

**Phase to address:**
Legacy table adoption phase (or a task within batch orchestration) — should land early enough that `OK0VUZ`'s recurring updates can flow through the same batch path as every other order once adopted, but must not be allowed to generalize into a weaker default for orders with no legacy history.

---

### Pitfall 10: One `statement_timeout`/`lock_timeout` budget sized for one order, applied to a 34-order run

**What goes wrong:**
`vicmap.toml` sets `statement_timeout_seconds = 3600` and `lock_timeout_seconds = 30` — these were sized (and are enforced per-session, confirmed by `read_mailbox.py`'s `1..86400`/`1..3600` bounds and cross-check that `lock_timeout_seconds` must not exceed `statement_timeout_seconds`) for a single order's staging/publish session. Run sequentially across 30+ orders with multi-GB archives, the *total* batch runtime could span many hours even though each order's own statement budget is respected — creating a batch that runs into the next scheduled daily invocation, or holding the new batch-wide advisory lock (Pitfall 6) far longer than intended, or making a disk-space exhaustion partway through order 20 much more expensive to diagnose than a single-order failure would be.

**Why it happens:**
Per-statement and per-lock timeouts are the right control for "don't let one query run forever," but they say nothing about the aggregate wall-clock budget of a batch, and nothing in the existing config expresses a batch-level ceiling.

**How to avoid:**
Add an explicit batch-level wall-clock budget (or at least a loud, monitored duration) independent of the per-statement timeouts, and size `artifacts/`/`runs/` retention and cleanup around actually running 30+ multi-GB archives concurrently on disk (current `max_bytes` allows up to 10 GiB *per order*; even at realistic sizes this is worth an explicit disk-budget check before the batch starts, not discovered via a failed write mid-run). Keep `statement_timeout`/`lock_timeout` as the correct per-operation control, and treat "the whole batch is taking too long" as a separate, order-scoped-with-a-batch-ceiling concern reported distinctly from a single order's timeout failure.

**Warning signs:**
No check of available disk space before starting a batch of 30+ orders; `statement_timeout` treated as if it also bounds total run duration; a batch that silently runs for 10+ hours with no operator-visible progress signal until it finishes or a systemd timer kills it mid-transaction.

**Phase to address:**
Batch orchestration phase.

---

### Pitfall 11: The new cross-order baseline report becomes the thing that leaks what per-event redaction was built to prevent

**What goes wrong:**
v0.1's evidence model redacts every individual event to a closed vocabulary (`vicmap_acquire/evidence.py`'s `_require_*` validators, fingerprints instead of raw values) — that discipline was proven and audited per-event. A *new* cross-order baseline report, aggregating "every order, its layers, status, and outstanding operator actions" across 34 orders, is a new artifact type built on top of that event stream (or, worse, built by reading provenance/raw fields directly rather than through the existing evidence validators) and could easily include a still-live presigned S3 URL (copied from a `download_target` field for a still-downloadable order), a full order archive filename, or other operator-only context that was safe inside a single redacted event but was never vetted for inclusion in a human-facing summary document.

**Why it happens:**
The report is a new consumer of existing data, assembled late, often by whoever is writing the reporting phase reusing whatever fields are conveniently available (provenance JSON, raw candidate metadata) rather than re-deriving the report strictly through the same closed-vocabulary evidence path already proven safe.

**How to avoid:**
Build the baseline report as a consumer of the same closed-vocabulary evidence events (or an equivalently validated new event type with its own explicit `_require_*` bound), never by reading provenance sidecars or raw candidate/download fields directly. Explicitly decide, and record, why each field included in the report is safe to show an operator (order ID: safe; presigned URL: never; SHA-256: safe; filename: safe once bounded; raw email subject/body: never) — the same discipline CONCERNS.md already calls for on every new evidence field, extended to this new report format.

**Warning signs:**
The report generator imports and reads `artifacts/*.provenance.json` or raw Graph message fields directly instead of going through `evidence.py`'s validated event stream; a manual "redact before showing anyone" step exists as a human process rather than being enforced in code; the report includes a still-valid S3 URL for an order that hasn't been downloaded yet.

**Phase to address:**
Baseline reporting phase (last phase of v0.2) — should be planned to consume already-redacted, already-durable audit/event data, not raw pipeline internals.

---

## Technical Debt Patterns

| Shortcut | Immediate Benefit | Long-term Cost | When Acceptable |
|----------|--------------------|-----------------|------------------|
| Batch driver shells out to `discover_order.py`/`publish_order.py` per order via subprocess, mutating `vicmap.toml` per iteration | Reuses existing, proven CLIs unchanged | Config-mutation races, no in-process per-order failure isolation, 34x process-startup overhead, hard to add a batch-wide lock or cross-order collision check cleanly | Never for the shipped batch path; acceptable only as a disposable spike to sanity-check discovery output before real orchestration is built |
| Treat "download failed" as "link expired" without checking presigned-URL expiry parameters first | Simpler classifier, one code path | Operators asked to hunt for and upload a zip for an order whose real problem was a transient network error or a trust-boundary rejection | Never — the distinction is cheap to compute locally and the operator cost of a wrong classification is high (manual zip sourcing) |
| Reuse the email-download provenance schema unchanged for operator-supplied zips | No new schema/migration work | Silently erases the email-verified vs operator-supplied trust distinction the milestone explicitly requires | Never |
| Backfill a `vicmap_audit.publication` marker row for `vmadd_address` without independently re-verifying live state | Fast, unblocks the recurring-order publish path immediately | Reopens exactly the unprovable-state risk WINDOWS #16 was fixed to close, for a real production table with 4.2M rows | Never — always re-verify before writing the marker |
| Run the whole 34-order batch inside one giant transaction "for simplicity" | Fewer moving parts to reason about | One order's failure rolls back every other order's successful work; directly contradicts the per-order isolation requirement | Never |

## Integration Gotchas

| Integration | Common Mistake | Correct Approach |
|-------------|-----------------|-------------------|
| Microsoft Graph mailbox paging | Assuming the same "bounded metadata paging" tuned for a single-order lookback also comfortably covers inbox-wide scanning of ~231 messages since 2026-08-19 without re-checking page-size/throttling behavior | Re-verify Graph paging behavior and throttling (429 backoff) at the larger inbox-wide message volume before relying on it in production; don't assume v0.1's single-order paging test coverage generalizes |
| S3 presigned URLs | Probing link validity by attempting a real download | Parse `X-Amz-Date`/`X-Amz-Expires` from the URL to compute expiry locally first; only fall back to a bounded, authorized request to disambiguate a borderline case |
| Postgres advisory locks | Using a row-in-a-table lock scheme for the new single-run lock, requiring manual stale-lock cleanup after a crash | Use a session-level `pg_advisory_lock`, held for the batch's connection lifetime, released in a `finally`; Postgres frees it automatically if the connection drops |
| `vicmap_audit` schema | Adding a second, parallel idempotency/audit table for batch-level tracking instead of extending the existing `publication`/`staging_validation` tables | Extend the existing `vicmap_audit` schema with order/message-level tables that reference the same manifest-digest/marker concepts already proven, so there is one source of truth for "is this done" |

## Performance Traps

| Trap | Symptoms | Prevention | When It Breaks |
|------|----------|------------|-----------------|
| Sequential order processing on top of already-sequential per-layer loading (`run_staging()` loads layers one `ogr2ogr` invocation at a time by explicit v0.1 design) | A batch of 30+ multi-GB-archive orders takes many hours wall-clock, compounding an already-documented single-order bottleneck | Accept sequential-per-order for v0.2 (matches existing safety model) but make total duration visible (progress logging per order) and size the batch-wide lock/timeout budget (Pitfall 10) around the realistic total, not the single-order figure | Breaks operator patience/monitoring expectations well before it breaks correctness — a silent multi-hour batch with no progress signal looks the same as a hang |
| Keeping every order's downloaded zip and extracted directory in `artifacts/`/`runs/` indefinitely across 30+ orders | Disk fills silently over repeated daily runs long before any single-order test would have surfaced it (current dev host: 812G free, but multi-GB archives x 34 orders x repeated runs adds up fast) | Decide and implement retention/cleanup for `artifacts/`/`runs/` explicitly as part of batch orchestration, and check available disk space before starting a run, not after a write fails mid-extraction | Breaks once cumulative retained archives across repeated daily runs exceed available disk, likely well before the current 812G headroom is real risk in early operation, but silently invisible until then |
| Cross-order collision check performed per-order (naming.py's proven, but narrowly-scoped, single-manifest check) reused unchanged | Two orders sharing a layer name (e.g. both containing `ADDRESS`) each look clean individually and only collide mid-publish | Aggregate target-table resolution across all orders in the batch (and against already-published tables) before any order's staging begins | Breaks the moment two orders in the same batch (or a new order vs. a previously published one) declare the same normalized target table name |

## Security Mistakes

| Mistake | Risk | Prevention |
|---------|------|------------|
| Accepting an operator-supplied zip for an order with no prior trusted email on record | Reintroduces "receipt alone is authorization," the exact anti-pattern the mailbox trust boundary was built to prevent, just moved to the filesystem | Require a trusted DKIM/DMARC-verified email on record for the order before any operator zip can be accepted for it, and bind filename/order ID to that record |
| Letting the new baseline report read raw provenance/candidate fields instead of the validated evidence event stream | A presigned URL, full filename, or other operator-only value leaks into a human-facing report | Route the report through the same closed-vocabulary evidence validators already proven for per-event output; explicitly justify every field shown |
| Weakening `publish_order.py`'s fail-closed marker check to accommodate the pre-marker `vmadd_address` table | Reopens the unprovable-live-state risk WINDOWS #16 fixed, for a real 4.2M-row production table, and sets a precedent other future tables could exploit | Build a narrow, independently-verifying one-time adoption action instead of a permanent "missing marker is OK" branch |
| Holding a batch-wide Postgres advisory lock across a pooled/reused connection | A lock intended to scope one connection's lifetime could outlive it or be silently released by unrelated pooled work, defeating the single-run guarantee | Use a dedicated, non-pooled connection for the batch-wide lock, held for the run and released explicitly |

## UX Pitfalls

| Pitfall | User Impact | Better Approach |
|---------|--------------|-------------------|
| Reporting every non-downloadable order identically as "failed" | Operator can't tell "needs a zip" from "genuine order issue" from "no ready notification yet" and has to dig through logs for each of 34 orders | Preserve the four-way classification (downloadable / expired-link-needs-zip / no-ready-notification / order-issue) all the way into the report, per order |
| Silent multi-hour batch run with no progress indication | Operator can't tell a slow-but-healthy run from a hang, especially with the new batch-wide lock held throughout | Emit a per-order-completed progress signal (journal log line) as each order finishes, not only a final summary |
| Baseline report that omits orders with only a confirmation email | Operator believes the inbox has fewer orders than it does, or assumes "not mentioned" means "already handled" | Every order discovered in the inbox appears in the report exactly once, including the two confirmation-only orders, with an explicit status |

## "Looks Done But Isn't" Checklist

- [ ] **Inbox-wide discovery:** Often "done" means it handles the recurring-ready-notification format only — verify both ready-subject formats are recognized, plus confirmation-only and issue-with-your-order classification, against real inbox data (not just the one known `OK0VUZ` shape).
- [ ] **Latest-delivery selection:** Often "done" means `select_candidate()` is called once — verify it is called per order-ID group, and that duplicate/out-of-order ready emails for the same order resolve deterministically.
- [ ] **Expired-link detection:** Often "done" means any download failure is treated as expired — verify expiry is computed from the presigned URL's own parameters and other failure types are reported distinctly.
- [ ] **Operator zip acceptance:** Often "done" means "it validates a checksum" — verify it also requires and binds to a pre-existing trusted email record for that order, and tags provenance source distinctly from email-downloaded orders.
- [ ] **Per-order failure isolation:** Often "done" means one try/except around the loop body — verify one order's failure does not prevent durable recording of, or block progress on, every other order, and that a killed batch can resume from durable per-order state.
- [ ] **Single-run lock:** Often "done" means a lock exists — verify it is released automatically on crash (session-level advisory lock, not a manually-cleared row) and scoped to the whole batch, not per-order.
- [ ] **Cross-order collision detection:** Often "done" means the existing per-manifest check runs once per order — verify it runs across the combined target-table set of every order in the batch, and against already-published tables from prior runs.
- [ ] **Legacy table adoption:** Often "done" means a marker row is inserted for `vmadd_address` — verify the marker was written only after independently re-verifying live table state matches what it asserts.
- [ ] **Idempotent re-runs:** Often "done" means re-running the whole batch is safe — verify a duplicate ready email for an already-published order is detected at the artifact-checksum level and skips re-download/re-stage, not just re-marks as done.
- [ ] **Baseline report:** Often "done" means every order appears — verify no field in the report bypasses the closed-vocabulary evidence validators (no raw presigned URLs, no unbounded filenames/paths).

## Recovery Strategies

| Pitfall | Recovery Cost | Recovery Steps |
|---------|-----------------|------------------|
| Single-order design reused as a naive per-order loop | MEDIUM | Refactor the two hard `len(allowed_order_ids) != 1` assertions and `_subject_order_id`'s exact-match recognizer into a per-order function the batch driver calls in-process; no data migration needed, this is a code-shape fix |
| Cross-order table collision discovered mid-publish | MEDIUM | The failing order's transaction rolls back cleanly (existing staging/publish transactional design already guarantees this); add the missing pre-batch aggregate collision check before re-running; no data repair needed beyond re-running the corrected batch |
| Marker row backfilled for `vmadd_address` without independent verification | HIGH | Independently re-verify the live table's actual state against what the marker claims before trusting any subsequent promote-or-resume decision for it; if verification fails, treat the table as unproven and fail closed exactly as WINDOWS #16's fix intended, pending a proper adoption pass |
| Batch-wide advisory lock left held by a killed process (if implemented as a table row instead of a true session-level lock) | LOW–MEDIUM | If a true Postgres session-level advisory lock was used, no action needed — it releases automatically on connection close; if a row-based lock was used instead (the anti-pattern), a manual clear is required, which is itself the argument for using the session-level lock from the start |
| Operator-supplied zip accepted for an order with no prior trusted email record | HIGH | Treat any table loaded from such a zip as unproven provenance; do not include it in the "verified baseline" claim of the milestone's final report until a trusted email record for that order is confirmed to exist, retroactively |

## Pitfall-to-Phase Mapping

| Pitfall | Prevention Phase | Verification |
|---------|--------------------|----------------|
| Single-order design reused as a loop (#1) | Inbox discovery & classification | Live scan of the real inbox recognizes both ready-subject formats and all four classification outcomes without relying on a pre-populated `allowed_order_ids` list |
| Latest-delivery selection scoped wrong (#2) | Inbox discovery & classification | An order with multiple/duplicate ready emails resolves to exactly one selected candidate, oracle-verified against the real message set |
| Expired-link misclassification (#3) | Inbox discovery & classification | At least one real expired link (from the 13 single-notification orders) is classified as expired via local expiry computation, not via a generic download failure |
| Operator-zip trust weakening (#4) | Operator zip ingestion | A zip supplied for an order with no trusted email record is rejected; a correctly-bound zip's provenance is recorded as distinctly `operator_supplied` and shows as such in the report |
| Batch-wide failure instead of per-order isolation (#5) | Batch orchestration | Inducing a failure in one order (mid-batch) leaves every other order's durable outcome intact and recorded, live |
| Lock too coarse or leaks on crash (#6) | Batch orchestration | A killed batch process's advisory lock is provably released (next run acquires it without manual intervention) |
| Cross-order collision scoped too narrowly (#7) | Batch orchestration | Two orders in the same batch declaring the same normalized target table name hard-stop before either begins staging, naming both orders |
| Idempotency key ignoring existing markers (#8) | Batch orchestration (OPS-01/OPS-02) | A duplicate ready email for an already-published order's exact content is detected via artifact checksum and skips re-download/re-stage; re-running the whole batch twice produces no duplicate work |
| Legacy adoption weakening fail-closed check (#9) | Legacy table adoption | `vmadd_address`'s marker row is written only after an independent live-state re-verification step that is itself durably recorded |
| Batch-scale timeout/disk blind spot (#10) | Batch orchestration | A pre-batch disk-space check exists and is exercised; total batch duration is visible via per-order progress signals, distinct from any single order's `statement_timeout` |
| Report leaking secrets (#11) | Baseline reporting | The report generator's inputs are traced and shown to route only through validated evidence events; no presigned URL, raw filename, or email body appears in the redacted report |

## Sources

- This codebase: `/home/brendon/Development/vicmap-database/vicmap_acquire/candidates.py`, `naming.py`, `publish.py`, `evidence.py`, `discover_order.py`, `publish_order.py`, `read_mailbox.py`, `vicmap.toml`, `artifacts/Order_OK0VUZ.provenance.json` — inspected directly for this research (HIGH confidence; primary source)
- `.planning/PROJECT.md`, `.planning/codebase/CONCERNS.md`, `.planning/RETROSPECTIVE.md`, `.planning/WINDOWS.md` — v0.1 lessons, known issues, and the WINDOWS #16 publish-resume precedent (HIGH confidence; primary source)
- Web search (general engineering patterns, not Vicmap/Graph-specific, cross-checked across multiple independent results — MEDIUM confidence):
  - Idempotency key design (business identity + operation intent, vs. transport-level message ID alone): https://algomaster.io/learn/system-design/idempotency , https://dev.to/aws-builders/idempotency-architecture-for-lambda-driven-systems-on-aws-3hp4 , https://docs.aws.amazon.com/powertools/python/latest/utilities/idempotency/
  - S3 presigned URL expiry via `X-Amz-Date`/`X-Amz-Expires` query parameters, and the "Request has expired" 403 signal: https://docs.aws.amazon.com/AmazonS3/latest/userguide/using-presigned-url.html , https://repost.aws/knowledge-center/presigned-url-s3-bucket-expiration , https://fourtheorem.com/the-illustrated-guide-to-s3-pre-signed-urls/
  - Postgres session-level advisory locks releasing automatically on connection close (no stale-lock cleanup needed) vs. transaction-level locks: https://leapcell.io/blog/orchestrating-distributed-tasks-with-postgresql-advisory-locks , https://dev.to/software_mvp-factory/postgresql-advisory-locks-for-distributed-job-scheduling-oih
  - `statement_timeout`/`lock_timeout` set per-session not globally, and their interaction: https://www.crunchydata.com/blog/control-runaway-postgres-queries-with-statement-timeout , https://www.bytebase.com/blog/postgres-timeout/

---
*Pitfalls research for: Inbox-wide multi-order baseline loading (v0.2 Load All Layers)*
*Researched: 2026-09-30*
