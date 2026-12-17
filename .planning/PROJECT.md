# Vicmap Database

## What This Is

Vicmap Database is an automated delivery pipeline for spatial datasets used by Vegetation Link's GIS work. It reads the `automations@vegetationlink.com.au` inbox for Vicmap order updates, downloads ready geodatabase packages (or takes operator-supplied zips for expired links), discovers their spatial layers, and safely refreshes the corresponding PostGIS tables, with a durable audit trail. v0.1 proved this for one order; v0.2 loaded a verified baseline of every order in the inbox through one batch command and proved it complete. v0.3 makes it installable on the server as a NixOS module, runs it unattended on a systemd timer, and emails the operator once when a run fails.

## Core Value

Vicmap updates must reach the correct PostGIS layers automatically without exposing users to partial, invalid, or duplicate data loads.

## Current State

**Shipped:** v0.2 Load All Layers (2026-11-30), and before it v0.1 End-to-End Vicmap Import Proof (2026-09-30). See [MILESTONES.md](MILESTONES.md).

- `run_baseline.py` scans the whole inbox and classifies every order. It loads each trusted downloadable or expired order through acquire, discover, stage and publish, with per-order failure isolation, cross-order collision hard-stops, a single-run lock, free-space gates, and idempotent re-runs recorded in `vicmap_audit`.
- `ingest_zip.py` accepts operator-supplied zips for expired orders, by argument or from a drop folder. It accepts them only with trusted inbox evidence, and records provenance and SHA-256.
- `check_baseline.py` proves completion read-only. On 2026-11-30 the local dev copy reported 28 of 28 in-scope orders published and readable by `vicmap_reader` (78 tables, about 28 GB). The work server reported the same on 2026-11-27.
- The legacy `vicmap.vmadd_address` was adopted under order `OK0VUZ` (Phase 7).
- A local dev copy of vicmap is kept up to date automatically. The work server is reachable over Tailscale.

## Current Milestone: v0.3 Scheduling

**Goal:** The repo can be added as a flake input on the server, where `services.vicmap-database` options produce a hardened systemd timer. The timer runs the batch, completion check and pruning unattended, and failures arrive by email.

**Target features:**
- Flake `packages.default` (the app plus GDAL, PROJ data with the ICSM grid, and psycopg) and `nixosModules.default`
- NixOS module: `enable`, `scheduler.{onCalendar, user}` (raw OnCalendar, Persistent), `settings` rendered to TOML, state under `StateDirectory=/var/lib/vicmap-database`
- Secrets from an `environmentFile` (default) or an optional opnix integration
- Scheduled run: `run_baseline.py` (with the drop folder), then `check_baseline.py`, then pruning; journal logging; a non-zero exit fails the unit
- Failure-only email through Microsoft Graph (OPS-05). The `Mail.Send` scoping is decided in research and needs operator sign-off
- Backlog folded in: 999.6 superseded-zip retention, 999.5 DB-server disk check, 999.3 operator-resolved orders, 999.2 DB bootstrap

**Key context:** Phase 13 replaced the tenant-wide read-only Graph credential with a project-owned registration that Exchange RBAC scopes to `automations@` for read and send; another mailbox is refused with 403. `day`/`frequency` became a single OnCalendar string, so there is no fortnightly skip guard. Phase numbering continues from 11.

## Requirements

### Validated

- ✓ A reproducible Nix development environment supplies Python and the O365 SDK — existing
- ✓ Microsoft application credentials are injected from 1Password through opnix — existing
- ✓ Authenticate with Microsoft Graph and read messages from the automation mailbox (memory-only auth, bounded metadata paging) — v0.1
- ✓ Identify a real Vicmap ready-order email from an authenticated trusted sender, download its order archive through authorized bounded hops, and unpack it safely — v0.1
- ✓ Discover and read the delivered geospatial files into an immutable, collision-free layer manifest — v0.1
- ✓ Connect to the existing local PostGIS instance on port 5432 with a proven-capable least-privilege loader — v0.1
- ✓ Load delivered layers into validated staging and publish them atomically into a dedicated `vicmap` schema — v0.1
- ✓ Make the resulting production tables queryable by database users (reader role; writes denied) — v0.1
- ✓ Inventory abandoned WFS-attempt tables and remove only tables explicitly approved for deletion — v0.1 (satisfied by manual cleanup; no WFS tables remained)
- ✓ Re-running publication after a post-commit failure resumes the committed promotion instead of re-promoting, and any unprovable live state fails closed with no DDL — v0.1 (Phase 05.1, publish slice of OPS-03)
- ✓ Inbox-wide inventory with no lookback window or allowlist, both ready-subject formats, latest trusted ready notification per order, offline expiry, untrusted references informational only, `--inventory-only` (INV-01..06) — v0.2 (Phase 6)
- ✓ One redacted per-run report with every order's classification, status and outstanding operator actions (RPT-01a, RPT-02a, RPT-03) — v0.2 (Phase 6)
- ✓ Durable audit schema, one owning order per published table, and operator-confirmed adoption of `vicmap.vmadd_address` (ADOPT-01, ADOPT-02) — v0.2 (Phase 7)
- ✓ Operator-supplied zips for expired orders by argument or drop folder, gated on trusted inbox evidence, with provenance and SHA-256 (ZIP-01..04) — v0.2 (Phase 8)
- ✓ One batch command loads every eligible order with failure isolation, a single-run lock, cross-order collision hard-stops, durable idempotent audit records, and per-order layers, tables, load status and collisions in the report (BATCH-01..07, OPS-01, OPS-02, RPT-01b, RPT-02b) — v0.2 (Phase 9)
- ✓ Operator can confirm baseline completion: every downloadable or expired order published and readable by `vicmap_reader`, proven by a real reader login (RPT-04) — v0.2 (Phase 10)
- ✓ One packaged command (`packages.default`) runs a complete unattended cycle (artifact and report retention, batch, completion check, staging prune) from any directory, with a documented exit contract, a single `run_finished` journal line and a machine-readable `last-run.json` written only by the `.scheduled.lock` holder (PKG-01/02, RUN-01..04, RET-01..04) — v0.3 (Phase 11)
- ✓ Repo installs as a flake input: `nixosModules.default` with `services.vicmap-database` options gives a hardened oneshot unit plus timer running as a static service user. Settings render to an immutable store TOML, and evaluation refuses secret-bearing settings. Secrets come from an `environmentFile` or from opnix through `LoadCredential=`. `sudo vicmap-database <cmd>` runs hand commands in the unit's own sandbox. Proven by 12 offline flake checks and NixOS VM tests, and live on the work server on 2026-12-11 (SC5 8/8 PASS, 26m04s) (PKG-03, RUN-05, MOD-01..05, MOD-07, CRED-01) — v0.3 (Phase 12)
- ✓ A failed run is retried (default 2 retries, 30 min apart, timeouts never retried), then `OnFailure=` starts a send-only notifier that emails 1 to 10 operator recipients once. The email is closed-vocabulary and redacted, lists failures, escalated and other standing actions, fixed hints and a journal pointer, and repeats are suppressed for `renotifyDays` unless the failure changes or a healthy run intervenes. Proven by a differential oracle (0 leaks over 2500 poisoned scenarios, 13 mutants killed; 0 de-dup disagreements over 5864 cases), the `vm-notify` VM test and evaluation assertions (OPS-05, NOTIF-01..03, MOD-06) — v0.3 (Phase 13)
- ✓ The project-owned Graph registration (`vicmap_database_365_credentials`) is scoped to `automations@` by Exchange RBAC: it reads and sends there, gets 403 on another mailbox, and the old tenant-wide item is referenced nowhere in the repo (guard test). Live acceptance AC-1..AC-8 passed on 2026-12-16 (CRED-02) — v0.3 (Phase 13)

### Active

- [ ] Superseded-zip retention, DB-server disk check, operator-resolved orders, DB bootstrap (999.6, 999.5, 999.3, 999.2) — v0.3

### Out of Scope

- Manual order-to-dataset-to-table mappings — layer targets are discovered and normalized from geodatabase layer names (proven in v0.1 and across 78 tables in v0.2)
- Incremental feature upserts or append-only loading — each delivered layer is a complete snapshot replaced atomically
- Mailbox folders as authoritative workflow state — Postgres audit records govern idempotency and processing history
- Processing messages from unconfigured senders — sender allowlisting bound to DKIM/DMARC/compauth is the selected trust boundary
- A per-order approval list for the batch — genuine DataShare orders load automatically (D-99; trust rests on authentication, the sender allowlist, ownership guards and clean-order rules). `allowed_order_ids` stays only for the four v0.1 single-order CLIs
- Success notification emails — normal operation is visible through structured journal logs; email is reserved for failures
- General-purpose geospatial ETL framework or management UI — prove further Vicmap operations before adding abstractions

## Context

v0.2 shipped with about 81,400 lines of Python and SQL (about 58,100 of them tests); 2076 tests pass, and the live tier runs against the local dev database. Tech stack: Python in a Nix flake, O365/Microsoft Graph, html5lib, GDAL/pyogrio/ogr2ogr with a vendored ICSM grid, psycopg 3, PostgreSQL 17/18 + PostGIS, opnix-injected secrets. Evidence is emitted as closed-vocabulary, redacted JSON Lines events: 24 stages and 93 reasons, pinned by tests.

Vicmap sends two messages for an update to an existing order: an initial confirmation followed later by a ready notification whose download link is then live. DataShare links are unsigned S3 URLs, valid for about 15 days. An order number stays stable across updates and may deliver many spatial files (up to 22 tables in one order).

Publishing drops and swaps each table, so manual indexes are lost. Extra single-column btree indexes are declared through `[database] index_columns` in the toml, and the operator adds columns as needed. The GiST index on geom is always built.

Known issues and debt:
- GDA94↔GDA2020 transforms use Helmert rather than the ICSM grid (~2 mm, backlog 999.1).
- The `vicmap` database must be created manually before provisioning (999.2).
- Operators cannot mark inventory orders as resolved (999.3).
- Outlook Safe Links-wrapped archive links are reported as anomalies, not unwrapped (999.4).
- The database server's own disk is not checked (999.5, D-169).
- Superseded zips have no retention rule (999.6).
- The v0.2 milestone audit's non-blocking tech debt is listed in `milestones/v0.2-MILESTONE-AUDIT.md`.

## Constraints

- **Runtime**: Python in a Nix-managed environment — extend the existing reproducible flake rather than relying on ambient dependencies (direnv loads it; never `nix develop path:.`)
- **Mailbox identity**: Monitor `automations@vegetationlink.com.au` using Microsoft application credentials — this is the dedicated delivery mailbox. The project-owned registration is scoped to this mailbox by Exchange RBAC (read and send); the old tenant-wide credential is not used
- **Trust boundary**: Validate configured Vicmap senders (with a passing DKIM/DMARC/compauth verdict) before following links — mailbox receipt alone is insufficient authorization
- **Target database**: PostgreSQL with PostGIS — audit state and published spatial layers share the operational database platform
- **Layer naming**: Normalize discovered source layer names to lowercase `snake_case` in a configured schema — target selection must be deterministic and safe for PostgreSQL identifiers
- **Availability**: Publish through staging and atomic replacement — readers must never observe partially loaded data
- **Idempotency**: Persist message, order, artifact, checksum, and load outcomes in Postgres — daily retries must not duplicate completed work
- **Operations**: Run daily under systemd with journal logging and failure email — unattended operation must remain diagnosable (OPS-05, built in Phase 13)

## Key Decisions

| Decision | Rationale | Outcome |
|----------|-----------|---------|
| Discover layers automatically from downloaded geodatabases | Each recurring order may contain multiple spatial files and maintaining a manual mapping would be brittle | ✓ Good — v0.1 Phase 2; 78 tables across 28 orders in v0.2 |
| Normalize discovered layer names to lowercase `snake_case` tables | Provides deterministic, PostgreSQL-safe target names | ✓ Good — v0.1 Phase 2; `ADDRESS` → `vicmap.vmadd_address`, collisions hard-stop |
| Replace complete layers through validated staging and atomic swap | Prevents partial data visibility and retains the prior version on failure | ✓ Good — v0.1 Phase 4; single-transaction promotion, shared `xmin` and rollback proven live |
| Prove reader write-denial with a real zero-row INSERT probe, never grant-metadata | A DEFAULT VALUES probe could not reach the not-denied branch on this schema (gid has no default) | ✓ Good — v0.1 Phase 4; reused per table by the v0.2 completion check |
| Store delivery and load audit state in Postgres | Provides durable idempotency and a queryable operational history | ✓ Good — v0.2 Phases 7 and 9: `vicmap_audit` ownership, runs, outcomes, publication markers; `show_audit.py` |
| Trust configured sender addresses or domains | Establishes a practical boundary before accepting emailed download links | ✓ Good — v0.1 Phase 1; strengthened by binding to a passing DKIM/DMARC/compauth verdict |
| Report through journald and failure-only email | Keeps routine operation observable without creating success-notification noise | ✓ Good — Phase 13; the notifier runs only from `OnFailure=`, so no code path sends on success |
| Close legacy cleanup (Phase 5) as satisfied by manual action | Operator removed abandoned WFS tables manually; live 2026-09-28 catalog check found none, so building approval-gated deletion tooling had no targets | ✓ Good — CLN-01–CLN-05 satisfied; deletion tool deferred (EXT-03) |
| Prove publication provenance with a durable per-layer marker row (`vicmap_audit.publication`) plus a matching live pg_class OID, never by table name or staging absence | A crash after COMMIT left published tables that a re-run could neither safely re-promote nor distinguish from foreign ones (WINDOWS #16) | ✓ Good — v0.1 Phase 05.1; the v0.2 batch and completion check both key on marker + OID |
| Accept PROJ's Helmert selection over the vendored ICSM grid for GDA94↔GDA2020 | PROJ rates Helmert more accurate; real-point difference ~2 mm | ⚠️ Revisit — backlog 999.1, pending whether consumers need grid-accurate coordinates |
| Use independent differential oracles for parsing, visibility and decision logic | Hand-written tests shared the implementation's blind spots (24/2000 leaks found only by fuzz) | ✓ Good — v0.1 Phases 1-2; v0.2 Phase 6 (subject, expiry, origin), Phase 9 (batch decisions), Phase 10 (completion verdict, 12 mutants caught) |
| R1: an `Authentication-Results` header with an untrusted authserv-id fails the whole origin verification closed (trusted list: `mx.microsoft.com`) | Since 2026-09-23 Exchange prefixes the header with an authserv-id; pinning the id stops a foreign stamp from counting | ✓ Good — Phase 6 (06-07), operator-confirmed; the live run stranded no genuine mail |
| D-109: DataShare download links are valid for 15 days; expiry is estimated from message age (`link_retention_days = 15`) | Real links are unsigned S3 URLs, so expiry cannot be read from the link (D-107) | ✓ Good — v0.2 batch runs downloaded every in-window order; an under-estimate only costs an operator zip |
| D-112: a legacy-shape `Authentication-Results` header (no authserv-id) is accepted on any date | Exchange emits both shapes for genuine mail seconds apart, so any cutoff strands genuine mail | ⚠️ Accepted risk — Phase 6; a forged legacy header can count only on a path where Exchange adds no header of its own |
| Split RPT-01/RPT-02 into a/b parts | Layers, target tables, last-published delivery and collisions cannot be known until orders are processed | ✓ Good — RPT-01a/RPT-02a in Phase 6; RPT-01b/RPT-02b in Phase 9 |
| D-99: the batch ignores `allowed_order_ids`; genuine DataShare orders load automatically, with no first-seen approval hold | Authentication, the sender allowlist, the ownership guard and clean-order rules already bound trust; an approval step would block unattended runs | ✓ Good — operator-confirmed 2026-11-27; a first-seen hold could return with OPS-05 |
| Adopt the pre-marker `vmadd_address` by an operator-confirmed action, not automatically (D-113, D-128) | Ownership must never be inferred from a table name | ✓ Good — Phase 7, adopted under `OK0VUZ`; later publishes keep the owner |
| Only the `.scheduled.lock` holder writes `last-run.json`; a prune step's closing line must echo the mode and policy the cycle requested (D-200 amended, G-11-2a/2b) | A stood-down run masked a prior failure and could roll back `last_success`; a dropped `--yes` let a no-op prune pass as `completed` | ✓ Good — Phase 11 gap closure (11-08..11-10); differential oracle extended with an echo-back mutant |
| D-226: opnix secrets reach the unit only through `LoadCredential=` and a launcher that reads `$CREDENTIALS_DIRECTORY`; exactly one secret source per host, enforced by assertion | Secret values never enter the store, `Environment=`, argv or the journal; an empty or missing credential fails closed | ✓ Good — Phase 12; VM planted-value scans clean, live run used the scoped item |
| D-218: operator hand runs go through `sudo vicmap-database <cmd>` → `systemd-run` with the unit's own sandbox, and the wrapper always supplies `--config` | One sandbox definition, so a hand run can't escape the hardening or point at another config | ✓ Good — Phase 12; VM identity parity, live `--conf` refusal exit 2 |
| D-230: a `.batch.lock` stand-down leaves `last-run.json` and `standing.json` as it found them | A stand-down overwrote a prior failure record, masking it | ✓ Good — Phase 12 |
| Phase 13: retry a failed run in place (`Restart=on-failure`, `RestartMode=direct`, start-limit burst), and let only start-limit exhaustion trigger `OnFailure=`; `RestartPreventExitStatus = 143 SIGTERM SIGKILL` (MOD-06) | One email per failed night, not one per attempt; a timeout must not be re-run | ✓ Good — `vm-notify` proves three attempts then one email, no retry on timeout; accepted side effect: an OOM kill notifies at once (A8) |
| Phase 13: the notifier fails open — an unreadable record, de-dup state or composition bug still sends; state is written only after Graph confirms the send (D-246..D-249) | A missed failure email is worse than a duplicate | ✓ Good — at most one extra email from clock skew; review fix WR-02 (2026-12-17) made the notifier read only `[mailbox]` and `[notify]`, so a fault in another config section no longer stops the email |
| Phase 13: `last-run.json` gains an additive `invocation_id` (D-240), and a record with any malformed order ID is untrusted as a whole | The notifier must tell a fresh record from a stale one without trusting part of a document | ✓ Good — readers accept the 11-key and 12-key files |
| Phase 13: Graph scoping by Exchange RBAC on a new registration, proven live by read and send on `automations@` and 403 elsewhere; probe sends go only to the operator (CRED-02, D-253) | Mail.Send on the old tenant-wide credential would have let it send as anyone | ✓ Good — AC-1..AC-8 PASS 2026-12-16; record holds status codes and placeholders only |
| Prove completion by a real `vicmap_reader` login per table (select, GiST probe, denied insert, reltuples within 5%), never by the ledger alone (D-184..D-187) | A ledger row can say "published" while grants or tables are broken | ✓ Good — Phase 10; 28/28 live on dev and work server; review fixes made unclassified mail and reader faults fail closed |

## Evolution

This document evolves at phase transitions and milestone boundaries.

**After each phase transition** (via `$gsd-transition`):
1. Requirements invalidated? → Move to Out of Scope with reason
2. Requirements validated? → Move to Validated with phase reference
3. New requirements emerged? → Add to Active
4. Decisions to log? → Add to Key Decisions
5. "What This Is" still accurate? → Update if drifted

**After each milestone** (via `$gsd-complete-milestone`):
1. Full review of all sections
2. Core Value check — still the right priority?
3. Audit Out of Scope — reasons still valid?
4. Update Context with current state

---
*Last updated: 2026-12-17 after Phase 13 review fixes and UAT*
