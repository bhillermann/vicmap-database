# Stack Research

**Domain:** Batch/audit additions to an existing Vicmap→PostGIS pipeline (v0.2 "Load All Layers")
**Researched:** 2026-09-30
**Confidence:** HIGH (official AWS/PostgreSQL/Microsoft Graph/python-o365 docs, cross-checked against this repo's pinned dependency versions and existing code in `vicmap_acquire/download.py`, `vicmap_acquire/graph.py`, `db/provision_vicmap_loader.sql`)

## Recommended Stack

**Bottom line: zero new runtime dependencies.** Every v0.2 need (presigned-URL expiry detection, a single-run lock, durable audit tables, full-inbox paging, operator-zip intake) is covered by the Python standard library plus the three libraries this project already depends on (`psycopg` 3.3.4, `python-o365` 2.1, `requests`). Nothing needs adding to `flake.nix`.

### Core Technologies

| Technology | Version | Purpose | Why Recommended |
|------------|---------|---------|-----------------|
| `urllib.parse` (stdlib) | Python 3.x, already imported in `download.py`/`graph.py` | Parse the SigV4 query string (`X-Amz-Date`, `X-Amz-Expires`) out of a DataShare presigned URL | AWS SigV4 presigned URLs carry their own expiry as two plain query parameters — no request round trip is needed to know whether a link is expired; the project already uses `urlsplit`/`parse_qs`-shaped code in `download.py` |
| `datetime` (stdlib) | Python 3.x | Compute `expires_at = X-Amz-Date + X-Amz-Expires seconds` and compare to `datetime.now(timezone.utc)` | `X-Amz-Date` is ISO-8601 basic (`yyyyMMdd'T'HHmmss'Z'`); `X-Amz-Expires` is a plain integer count of seconds (max 604800 = 7 days). Both parse with `datetime.strptime(v, "%Y%m%dT%H%M%SZ")` — no dateutil, no timezone library needed for this specific format |
| `psycopg` 3.3.4 (pinned, existing) | already in flake | Session-level advisory lock (`pg_try_advisory_lock` / `pg_advisory_unlock`) for the single-run lock; plain parameterized INSERT/SELECT for the new OPS-01 audit tables | Advisory locks are plain PostgreSQL SQL functions reachable through the same `psycopg` connection this project already restricts to one module; no lock library, no distributed-lock service |
| Idempotent hand-written SQL (`CREATE TABLE IF NOT EXISTS` / `CREATE SCHEMA IF NOT EXISTS`), applied by an operator via `psql` | n/a | Add the OPS-01 audit schema (messages/orders/artifacts/layers/outcomes) the same way `vicmap_audit.staging_validation` and `vicmap_audit.publication` were added | This project already has an established, working migration approach — `db/provision_vicmap_loader.sql` run once by hand by a superuser — and deliberately keeps `psycopg` out of DDL and out of privileged roles (D-59/D-69). Introducing a migration framework here would be the project's first ORM-adjacent tool for a pattern it already solves with two idempotent files |
| `python-o365` 2.1 (pinned, existing) `Query` + `folder.get_messages(limit=None, batch=999, query=...)` | already in flake | Full-inbox scan (34 orders / ~231 messages) | This is the exact call `vicmap_acquire/graph.py` already makes for v0.1's cutoff-based scan; it already follows Microsoft Graph's `@odata.nextLink` pagination internally and self-throttles (`requests_delay` default ~200 ms between requests, `request_retries` default 3 for 5xx). At 231 messages this is at most a couple of Graph pages — nowhere near Graph's throttling thresholds |

### Supporting Libraries

| Library | Version | Purpose | When to Use |
|---------|---------|---------|-------------|
| `pathlib` (stdlib) | already used throughout | Enumerate an operator drop-folder for supplied zips | List/glob the configured drop directory once per batch run; no filesystem-event watcher needed at this volume (a handful of zips per run at most) |
| `hashlib` (stdlib) | already used in `download.py`/`vicmap_acquire/evidence.py` | SHA-256 of operator-supplied zips, matching the existing artifact provenance shape | Reuse `write_provenance_sidecar`/`read_provenance_sidecar`'s existing hashing path for operator-supplied artifacts, tagging provenance as operator-supplied rather than downloaded |
| `xml.etree.ElementTree` (stdlib) | n/a — not currently imported | Optional defense-in-depth: parse the `<Error><Code>AccessDenied</Code><Message>Request has expired</Message>...` body S3 returns for a truly-expired SigV4 URL | Only as a secondary confirmation inside the existing `download.py` failure path (see "Integration notes" below) — **not** the primary expiry classifier, which must run offline before any order is attempted |

### Development Tools

| Tool | Purpose | Notes |
|------|---------|-------|
| `psql` (already in `flake.nix` devShell) | Apply the new OPS-01 audit-schema SQL file by hand, same as `db/provision_vicmap_loader.sql` | No new dev tool; keep the new DDL in a second file under `db/` (e.g. `db/provision_audit_schema.sql`) so it stays reviewable and re-runnable without a migration-state table |
| `unittest` (stdlib, existing convention) | Test the offline expiry parser and the lock/audit modules | Continue the project's no-pytest convention; the expiry parser is pure and needs no live PostgreSQL/S3 fixture, only fixed sample presigned-URL query strings |

## Installation

```bash
# Nothing to install. No changes to flake.nix.
# All new code uses: urllib.parse, datetime, hashlib, pathlib, xml.etree.ElementTree (stdlib)
# plus the already-declared psycopg and python-o365 packages.
```

## Alternatives Considered

| Recommended | Alternative | When to Use Alternative |
|-------------|-------------|--------------------------|
| Offline parse of `X-Amz-Date` + `X-Amz-Expires` to classify expiry, with no network call | `HEAD` request against the presigned URL | Never for a GET-presigned URL: SigV4 signs the HTTP method as part of the canonical request, so sending `HEAD` to a URL signed for `GET` returns `403 SignatureDoesNotMatch` — a false "broken" signal that looks identical to tampering, not a clean expiry check |
| Offline parse | Ranged `GET` (`Range: bytes=0-0`) live probe | If operators ever report the offline classification disagreeing with reality (e.g. permissions revoked before expiry, or S3 clock skew) — a ranged `GET` matches the signed method and would be a legitimate one-byte confirmatory check reusing the existing `requests` session in `download.py`. Not needed for v0.2: it adds one network round trip per order at classification time for information SigV4 already exposes cryptographically in the URL itself |
| `pg_try_advisory_lock` (session-level, one Postgres function call) | A `locks` table row with a unique constraint / `SELECT ... FOR UPDATE` | If the batch process needs to run in an environment without a long-lived single connection (e.g. serverless, connection-pooled through PgBouncer in transaction mode, which breaks session-level advisory locks). This project runs as a single systemd-scheduled process holding one connection for the run's duration, so that constraint doesn't apply |
| Session-level lock (`pg_try_advisory_lock` / explicit `pg_advisory_unlock`) | Transaction-level lock (`pg_advisory_xact_lock`) | If the "run" were a single transaction. It isn't — OPS-02's per-order isolation means each order gets its own stage/publish transactions inside one batch run, so the lock must outlive any single transaction; `pg_advisory_xact_lock` would release after the *first* order's transaction commits |
| Hand-written idempotent SQL files run once via `psql` | Alembic / any Python migration framework | If this project later needs versioned, rollback-aware schema evolution across many contributors and environments. At two-to-six append-mostly audit tables, operator-run-once, with DDL deliberately kept out of the runtime path (D-59/D-69), a migration framework would be new machinery solving a problem this project doesn't have yet |
| Existing `python-o365` `Query`/`get_messages(limit=None, batch=999)` generator, filter loosened or dropped for "no lookback window" | Hand-rolled Microsoft Graph REST calls following `@odata.nextLink` manually | If the project ever needed `$search` (full-text) queries, which require the `ConsistencyLevel: eventual` header that `python-o365`'s query builder doesn't set. v0.2 only needs `$filter`-shaped queries (sender, receivedDateTime, or none at all), which the existing call already supports |

## What NOT to Use

| Avoid | Why | Use Instead |
|-------|-----|--------------|
| `boto3` / any AWS SDK | Pulls in a large, credential-oriented SDK purely to read two query-string values you can already get with `urllib.parse.parse_qs`; `boto3` is built for *generating* signed requests, not for *validating* someone else's presigned URL | `urllib.parse` + `datetime` (stdlib) |
| `APScheduler` / `Celery` / any task queue | This is one daily, single-process, single-connection batch run with per-order isolation inside one process — not concurrent distributed workers | Plain Python loop over discovered orders, one process, one advisory lock |
| Alembic / Django migrations / any ORM | Project has zero ORMs by design and restricts `psycopg` to one module (existing test policy); DDL is operator-run, never part of the runtime path | Idempotent `CREATE TABLE/SCHEMA IF NOT EXISTS` SQL files under `db/`, same as `db/provision_vicmap_loader.sql` |
| `watchdog` / `inotify` filesystem-event libraries | Drop-folder intake is checked once per daily batch run, not continuously; at most a handful of operator-supplied zips exist at any time | `pathlib.Path(drop_dir).iterdir()` / `glob("*.zip")` polled once per run |
| `requests.head()` against a presigned S3 `GET` URL | Returns a false `403 SignatureDoesNotMatch` for a GET-signed URL (see Alternatives) — a nonsense expiry signal, not a real one | Offline query-string parse; ranged `GET` only if a future live confirmation is ever needed |

## Stack Patterns by Variant

**If a link's query string is missing `X-Amz-Date`/`X-Amz-Expires` (not a DataShare SigV4 URL):**
- Classify expiry as "unknown" rather than crashing the batch scan, and let the existing bounded-download path in `vicmap_acquire/download.py` surface the real outcome on the attempt (see Integration notes).
- Because a single odd order's link shape must not stop the whole 34-order inventory scan.

**If the batch process is killed mid-run (crash, host reboot, systemd timeout):**
- Rely on the session-level advisory lock's automatic release when the holding connection drops (PostgreSQL: "the lock, once obtained, is dropped if the current session ends") plus the existing per-order `vicmap_audit` idempotency records, rather than a separate stale-lock-cleanup step.
- Because a row-in-a-table or lockfile-based lock would leave an orphaned lock an operator has to clear by hand after an unclean shutdown; a session-level advisory lock cannot leak past the process that held it.

**If the offline expiry classification and the live download outcome ever disagree (e.g. S3 permission revoked, clock skew):**
- Trust the live outcome from the actual download attempt over the offline pre-check — the pre-check is a cheap early filter, not the final authority.
- Because AWS documents that a presigned URL can also fail with `AccessDenied` for reasons other than the `X-Amz-Expires` window (credential/permission changes since signing), which offline parsing cannot see.

## Version Compatibility

| Package A | Compatible With | Notes |
|-----------|------------------|-------|
| `psycopg` 3.3.4 (pinned in `flake.nix`, nixpkgs-curated) | PostgreSQL 17 / 18 (this project's target) | `pg_try_advisory_lock`/`pg_advisory_unlock`/`pg_advisory_xact_lock` are plain SQL functions present since PostgreSQL 8.2 with unchanged signatures — no driver or server version constraint. Newer psycopg point releases exist upstream (3.3.5, 3.3.6 as of Sep 2026) but the pinned 3.3.4 already carries an operator-cleared supply-chain waiver (`flake.nix` comment, 03-01-PLAN.md) — no version bump needed for this milestone's features |
| `python-o365` 2.1 (pinned in `flake.nix`) | Microsoft Graph v1.0 mail endpoints | `Query`/`get_messages` already transparently follows `@odata.nextLink`; default client-side pacing (`requests_delay` ≈200ms) and 5xx retry (`request_retries` = 3) are sized well under Graph's documented throttling limits for a ~231-message single-mailbox scan — no batching/throttling code needed beyond what's already wired into `vicmap_acquire/graph.py` |
| SigV4 presigned URL parsing | Any bucket/region/path-style variant (including the path-style `s3.ap-southeast-2.amazonaws.com/cl-isd-prd-datashare-s3-delivery/...` DataShare URLs) | `X-Amz-Date`/`X-Amz-Expires` are query parameters independent of virtual-hosted vs. path-style bucket addressing, so the same parser works regardless of the exact host/path shape Vicmap's DataShare delivery uses |

## Integration Notes (not new stack, but where the new logic attaches)

- `vicmap_acquire/download.py` currently maps only HTTP `404` to `DownloadExpiredOrMissing`. A genuinely expired SigV4 URL returns HTTP `403` with an XML body (`<Error><Code>AccessDenied</Code><Message>Request has expired</Message>...`), which today falls into the generic `DownloadHttpFailed` branch (`status_code != 200`). The offline pre-download classifier (query-string parse) is the primary mechanism for the new "flag for operator zip" decision; if `download.py` is also touched in this milestone, distinguishing the `403` expired-signature body from other `403`s (e.g. revoked permission) is a good defense-in-depth addition but is not required to satisfy the classification feature, since classification happens before any download is attempted.
- The advisory-lock key should be a stable, deliberately-chosen integer (e.g. `hashtext('vicmap_batch_run')` or a fixed constant documented once), acquired with `pg_try_advisory_lock` (non-blocking) on the same long-lived connection used for the batch's audit writes, and released with `pg_advisory_unlock` in a `finally` block — the session-scoped semantics above make an explicit unlock a courtesy, not a correctness requirement.
- New OPS-01 audit tables (messages/orders/artifacts/layers/outcomes) should follow the exact ownership/grant pattern already in `db/provision_vicmap_loader.sql` (`vicmap_audit` schema owned by the provisioning superuser, `vicmap_loader` granted only what it needs — likely `SELECT, INSERT` and, unlike the append-only `publication` table, probably `UPDATE` on status/outcome columns for idempotent re-runs — decide per-table, not a blanket grant).

## Sources

- [AWS: Authenticating Requests: Using Query Parameters (SigV4)](https://docs.aws.amazon.com/AmazonS3/latest/API/sigv4-query-string-auth.html) — `X-Amz-Date`/`X-Amz-Expires`/`X-Amz-Signature` format and max 7-day expiry window (HIGH — official AWS docs)
- [AWS re:Post: Resolve "Request has expired" error when you access an Amazon S3 presigned URL](https://repost.aws/knowledge-center/request-has-expired-s3-object) — confirms expired presigned URLs surface as `AccessDenied`, and that `AccessDenied` can also mean revoked permissions rather than expiry (HIGH — official AWS knowledge center)
- [PostgreSQL / pgpedia: pg_try_advisory_lock, pg_advisory_unlock](https://pgpedia.info/p/pg_try_advisory_lock.html) — session-level lock semantics, non-blocking `try` variant, release on session end (HIGH — matches official PostgreSQL `functions-admin` documentation behavior, cross-checked against training knowledge of unchanged PostgreSQL locking primitives)
- [Microsoft Graph: Best practices for working with Microsoft Graph](https://learn.microsoft.com/en-us/graph/best-practices-concept) — `@odata.nextLink` paging requirement (HIGH — official Microsoft docs)
- [Microsoft Graph: throttling guidance](https://learn.microsoft.com/en-us/graph/throttling) — 429 + `Retry-After` behavior (HIGH — official Microsoft docs)
- [python-o365: Connection API docs](https://o365.github.io/python-o365/latest/api/connection.html) — `request_retries` (default 3, 5xx) and `requests_delay` (default ~200ms) client-side throttling defaults (HIGH — official project docs, matches the 2.1 version already vendored in `flake.nix`)
- Existing repo code, read directly: `vicmap_acquire/graph.py` (Graph query/pagination pattern already in use), `vicmap_acquire/download.py` (current 404-only expiry mapping, existing `urllib.parse`/`requests` usage), `db/provision_vicmap_loader.sql` (established idempotent-SQL, operator-run migration convention)

---
*Stack research for: v0.2 "Load All Layers" — inbox-wide batch orchestration, expiry detection, run locking, and audit persistence*
*Researched: 2026-09-30*
