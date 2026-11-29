# Roadmap: Vicmap Database

## Milestones

- ✅ **v0.1 End-to-End Vicmap Import Proof** — Phases 1–5, 05.1 (shipped 2026-09-30) — [archive](milestones/v0.1-ROADMAP.md)
- 🚧 **v0.2 Load All Layers** — Phases 6–10 (in progress)

## Phases

<details>
<summary>✅ v0.1 End-to-End Vicmap Import Proof (Phases 1–5, 05.1) — SHIPPED 2026-09-30</summary>

- [x] Phase 1: Trusted Graph Acquisition (14/14 plans) — completed 2026-09-23
- [x] Phase 2: Safe Geospatial Discovery (9/9 plans) — completed 2026-09-17
- [x] Phase 3: Validated PostGIS Staging (6/6 plans) — completed 2026-09-22
- [x] Phase 4: Transactional Publication and Access (6/6 plans) — completed 2026-09-25
- [x] Phase 5: Approved Legacy Cleanup (0/0 plans, satisfied by manual cleanup) — completed 2026-09-28
- [x] Phase 05.1: Address tech debt: publish resume path (#16) (INSERTED, 5/5 plans) — completed 2026-09-29

</details>

### 🚧 v0.2 Load All Layers (In Progress)

**Milestone Goal:** Establish a verified PostGIS baseline of every Vicmap order in the `automations@` inbox, loading each order's latest delivery and completing expired orders from operator-supplied zips.

- [x] **Phase 6: Inbox Inventory, Classification and Report** - Operator can scan the whole inbox, see every order classified, and receive a redacted report — including an inventory-only mode (completed 2026-11-04)
- [x] **Phase 7: Audit Foundation and Legacy Adoption** - Durable audit schema exists, every published table has one owning order, and the legacy `vmadd_address` table is adopted by an operator-confirmed action (completed 2026-11-09)
- [x] **Phase 8: Operator-Supplied Zip Ingestion** - Operator can supply zips for expired orders via CLI arg or drop folder, gated on trusted inbox evidence (completed 2026-11-18)
- [x] **Phase 9: Batch Orchestrator** - Operator can run one command to process every eligible order with failure isolation, collision protection, and durable idempotent audit records (completed 2026-11-27)
- [x] **Phase 10: Baseline Completion Report** - Operator can confirm every downloadable or expired order is published and reader-readable (completed 2026-11-30)

## Phase Details

### Phase 6: Inbox Inventory, Classification and Report

**Goal**: Operator can scan the entire `automations@` inbox, see every trusted order classified into one of four states, and receive one redacted report — including an inventory-only mode that performs no downloads or database writes, so the operator can start gathering zips for expired orders while later phases are built.
**Depends on**: Nothing (first phase of v0.2)
**Requirements**: INV-01, INV-02, INV-03, INV-04, INV-05, INV-06, RPT-01a, RPT-02a, RPT-03
**Success Criteria** (what must be TRUE):
  1. Operator can scan the whole inbox with no lookback window and no pre-configured allowlist, seeing every order ID extracted from trusted, authenticated sender subjects — both ready-subject formats recognised, with confirmation, order-issue, and unrelated messages classified and never treated as deliveries
  2. Each order's latest trusted ready notification is selected per order (not globally) with deterministic tie-breaking, and each order is classified as downloadable, expired, no-ready-notification, or order-issue. Link expiry is estimated offline (no network request) from the ready notification's received time and the configured link-retention period, which any signed URL parameters may only shorten (D-107)
  3. Order references in messages from untrusted senders are shown as informational only and never drive processing
  4. Operator can run an inventory-only mode that performs the full scan and classification and writes the report, without downloading or loading anything
  5. The operator receives one redacted report (no presigned URLs, credentials, or unredacted message content) listing every order's classification and outstanding operator actions — such as which orders need a supplied zip — after every run, including inventory-only runs

**Plans**: 7/7 plans complete

Plans:
**Wave 1**
- [x] 06-01-PLAN.md — Tracer: `run_baseline.py --inventory-only` end to end, shipped `[inventory]` config with v0.1 loader regression, live read-only run + subject-template confirmation (blocking-human)

**Wave 2** *(blocked on Wave 1 completion)*
- [x] 06-02-PLAN.md — Full subject classifier from the D-105 verbatim templates + two-ID informational reference extraction, proven by an independent differential oracle
- [x] 06-07-PLAN.md — RFC 8601 authserv-id parse fix and pinned `[mailbox] trusted_authserv_ids` (D-106), also fixing v0.1 origin verification for post-2026-09-23 mail, proven by an independent differential oracle and a live re-measure

**Wave 3** *(blocked on Wave 2 completion)*
- [x] 06-03-PLAN.md — Age-based offline link expiry (D-107) with signed-parameter tightening, `[inventory] link_retention_days`, wired to classification, proven by an independent differential oracle

**Wave 4** *(blocked on Wave 3 completion)*
- [x] 06-04-PLAN.md — Complete redacted report: rows, totals, operator actions, `link_retention_days`, `not_yet_known` later-phase fields, D-108 anomaly visibility, ASCII-only redaction, clean write failure
- [x] 06-05-PLAN.md — Per-message dispositions (D-95/D-101/D-102) and per-order classification rules (D-94/D-97/D-107/D-108/INV-03)

**Wave 5** *(blocked on Wave 4 completion)*
- [x] 06-06-PLAN.md — Closed vocabulary + final CLI exit contract (D-98/D-100/D-102–D-104), INV-06 enforcement, end-to-end canaries, live end-of-phase check

### Phase 7: Audit Foundation and Legacy Adoption

**Goal**: Durable Postgres audit infrastructure (messages, orders, artifacts, order_layers, outcomes, extending `vicmap_audit`) exists, every published table has exactly one owning order, and the legacy `vicmap.vmadd_address` is adopted into it by an operator-confirmed action, so publishing can never silently replace a table no order owns.
**Depends on**: Nothing (independent of Phase 6; may be built in parallel)
**Requirements**: ADOPT-01, ADOPT-02
**Success Criteria** (what must be TRUE):
  1. `vicmap.vmadd_address` receives an owning order and an adoption record only after the operator has confirmed its live facts (OID, exact row count, geometry type, SRID) and those were re-checked inside the write transaction; no publication marker is written and no provenance is synthesised
  2. Publishing into a live table that no order owns fails closed with a stated reason; after adoption the owning order publishes; a different order is hard-stopped before any DDL naming both orders; a brand-new table publishes and records its owner in the same transaction as the publication marker
  3. Adoption is an explicit interactive action scoped to one table per confirmation; a non-interactive invocation refuses; `--list` writes nothing; a rejected table stays unowned and keeps failing closed
  4. The audit tables (messages, orders, artifacts, order_layers, outcomes, adoptions) exist via one idempotent by-hand script and the loader holds SELECT+INSERT only on each. (At the operator's choice per D-129: a fresh OK0VUZ stage+publish succeeds and records OK0VUZ as owner.)

*Premise corrected 2026-11-05 (07-CONTEXT.md D-113): a fresh OK0VUZ publish never failed as UNPROVEN; the real gap was that publishing silently replaced any live table no order owns.*

**Plans**: 6/6 plans complete

Plans:
**Wave 1**
- [x] 07-01-PLAN.md — Tracer: v2 audit DDL (six tables, SELECT+INSERT only) and `audit.py` ownership claim proven live in a rolled-back transaction; ownership oracle; append-only record/read helpers for the Phase 9 tables
- [x] 07-02-PLAN.md — Driver-free `adoption.py`: schema digest (server-side oracle) and owner suggestion from run manifests, live sequence name and inventory annotation (independent differential oracle)

**Wave 2** *(blocked on Wave 1 completion)*
- [x] 07-03-PLAN.md — Closed vocabulary for the guard and adoption, `list_unowned_tables` and `adopt_table` (in-transaction OID/count re-check, no marker), then the BLOCKING D-126 operator provisioning checkpoint

**Wave 3** *(blocked on Wave 2 completion)*
- [x] 07-04-PLAN.md — Replace guard in the shared promote path (`pub_target_unowned`, hard-stop naming both orders, new-table claim with the marker), live-fixture fixes and the four D-127 live scenarios
- [x] 07-05-PLAN.md — Interactive `adopt_tables.py` (`--list` read-only, TTY refusal, explicit `accept`, override confirmation) with a real-pty end-to-end test

**Wave 4** *(blocked on Wave 3 completion)*
- [x] 07-06-PLAN.md — BLOCKING D-128 real adoption of `vicmap.vmadd_address` (compared against QGIS), the D-129 decision (deadline 2026-11-12T11:09:22Z) and the optional fresh OK0VUZ publish

### Phase 8: Operator-Supplied Zip Ingestion

**Goal**: Operator can supply zips for orders whose download link has expired, accepted only when backed by trusted inbox evidence, so expired orders can still reach the baseline.
**Depends on**: Phase 6, Phase 7
**Requirements**: ZIP-01, ZIP-02, ZIP-03, ZIP-04
**Success Criteria** (what must be TRUE):
  1. Operator can supply a zip for a specific order via a CLI argument naming the order ID and file path
  2. Operator can place `Order_<ID>.zip` files in a configured drop folder, and a run picks up files matching flagged (expired) orders
  3. A supplied zip is accepted only when its order is evidenced by a trusted ready notification already in the inbox and its filename's order ID matches; otherwise it is rejected with a stated reason
  4. An accepted zip is recorded with operator-supplied provenance (distinct from email-download provenance) and its SHA-256, then passes through the same extraction, discovery, staging, and publication guards as an email-downloaded artifact

**Plans**: 5/5 plans complete

Plans:
**Wave 1**
- [x] 08-01-PLAN.md — Tracer: `ingest_zip.py --order --file` scans (extracted `scan_inventory`), decides (D-149), copies and verifies into artifacts/, writes the `operator_zip` sidecar, then `discover_order.py` discovers it; full Phase 8 vocabulary; sidecar and scan contracts

**Wave 2** *(blocked on Wave 1 completion)*
- [x] 08-02-PLAN.md — ZIP-03 decision proven against an independent differential oracle (exhaustive + fuzz, 13 real-classification families, measured mutants); `--file` CLI exit, redaction and import contract
- [x] 08-03-PLAN.md — `--file` file safety: D-137 archive to `artifacts/superseded-<UTC>/`, source/ceiling/stability checks before any scan, every crash window injected

**Wave 3** *(blocked on Wave 2 completion)*
- [x] 08-04-PLAN.md — Drop folder: optional absolute `[operator_zips] drop_dir` (all loaders tolerate it, overlap refused), `process_drop_folder` verified move with one scan per run, `ingest_zip.py --drop-folder`

**Wave 4** *(blocked on Wave 3 completion)*
- [x] 08-05-PLAN.md — BLOCKING D-147 live proof: a real 2026-08-19 expired order's zip via `--file` and the drop folder under a scratch config, then discovery only

### Phase 9: Batch Orchestrator

**Goal**: Operator can run one command that processes every eligible order end to end, safely, with per-order failure isolation, cross-order collision protection, disk safety, cleanup, and durable, idempotent audit records.
**Depends on**: Phase 6, Phase 7, Phase 8
**Requirements**: BATCH-01, BATCH-02, BATCH-03, BATCH-04, BATCH-05, BATCH-06, BATCH-07, OPS-01, OPS-02, RPT-01b, RPT-02b
**Success Criteria** (what must be TRUE):
  1. Operator runs one command that processes every eligible order through acquire → discover → stage → publish; each order publishes in its own transaction so a failure in one order is recorded while the rest proceed, and the batch exits non-zero overall if any order failed
  2. Only one batch run executes at a time — a concurrent second run exits non-zero without touching data, and the lock is released automatically if a run crashes
  3. A layer whose target table is already claimed by a different order hard-stops that order before publication, naming both orders
  4. Before an order starts, insufficient free disk space (against a configured multiple of its archive size) skips the order with a recorded reason; after an order publishes successfully, its extracted run directory is removed while the checksummed zip and provenance are retained
  5. Operator can inspect durable Postgres audit records for messages, orders, artifacts, layers, and load outcomes after a run, and re-running the batch skips any order whose (order ID, artifact SHA-256) is already published while retrying orders that previously failed or were awaiting a zip

**Plans**: 11/11 plans complete

Plans:
**Wave 1**
- [x] 09-01-PLAN.md — Tracer: `run_baseline.py` (no flag) → batch skeleton over injected steps, pure decision module, real discovery, minimal batch.json, `--dry-run`/`--order`, all Phase 9 vocabulary (production path still refuses until 09-08)

**Wave 2** *(blocked on Wave 1 completion)*
- [x] 09-02-PLAN.md — `apply_acknowledgements` (D-156) and an independent differential oracle with measured mutants for decide/order/filter/exit/acknowledge
- [x] 09-03-PLAN.md — Stdlib file lock `runlock.py`; D-172 lock in `ingest_zip.py`, `stage_order.py`, `publish_order.py`; extracted `stage_run_directory` and `publish_run_directory`
- [x] 09-04-PLAN.md — `batch_runs` and `run_orders` DDL, append-only ledger writers and readers, advisory lock, read-only ownership preflight; BLOCKING D-179 operator provisioning
- [x] 09-05-PLAN.md — Download step: re-fetch and re-verify, disk check 1, D-161 archive then download, link age; read-only `plan_drop_folder`
- [x] 09-06-PLAN.md — Recognition predicate (D-160), symlink-safe cleanup, leftovers walk, disk checks, shipped `[batch] free_space_multiple = 5`

**Wave 3** *(blocked on Wave 2 completion)*
- [x] 09-07-PLAN.md — `show_audit.py` (D-173) and the complete batch.json (collisions, filtered actions, drop folder, leftovers, D-169 note)
- [x] 09-08-PLAN.md — `production_runtime`: both locks, audit ledger, real steps wired; the batch runs for real

**Wave 4** *(blocked on Wave 3 completion)*
- [x] 09-09-PLAN.md — Drop folder in the batch (IN-03, IN-06), `--accept-review`, production dry run, audit-sourced report data, SIGTERM

**Wave 5** *(blocked on Wave 4 completion)*
- [x] 09-10-PLAN.md — Two-run recovery, three crash windows and the per-order fault-injection matrix

**Wave 6** *(blocked on Wave 5 completion)*
- [x] 09-11-PLAN.md — BLOCKING D-174 live proof: reviewed dry run, one full real run checked in QGIS, immediate re-run plus a concurrent invocation

### Phase 10: Baseline Completion Report

**Goal**: Operator can confirm the baseline is complete — every downloadable or expired order has its layers published and readable by `vicmap_reader`.
**Depends on**: Phase 9
**Requirements**: RPT-04
**Success Criteria** (what must be TRUE):
  1. Operator can run a completion check after batch and zip-supply iterations, and it states, per order, whether that order's layers are published
  2. For every downloadable or expired order confirmed complete, the report reflects that its published tables are readable by `vicmap_reader`, not merely marked published in the audit ledger
  3. Any order not yet complete (awaiting a zip, blocked by a collision, or failed) is named explicitly, so the operator knows exactly what remains before baseline is reached

**Plans**: 5/5 plans complete

Plans:
**Wave 1**
- [x] 10-01-PLAN.md — Tracer: `check_baseline.py --config` end to end over an injected runtime: pure verdict, completion.json beside inventory.json, closed-vocabulary lines, exit code; reasons, actions, failure paths, 24 stages / 93 reasons
- [x] 10-02-PLAN.md — Database seams: loader audit snapshot without row counts, passive batch-lock probe, per-table reader proof from a real reader login, with live has_table_privilege and exact-count oracles

**Wave 2** *(blocked on Wave 1 completion)*
- [x] 10-03-PLAN.md — `completion_runtime.production_completion_runtime` wired as the CLI default; live end-to-end complete, revoked, wrong-password, estimate-mismatch, lock-refusal and read-only proofs
- [x] 10-04-PLAN.md — Independent differential oracle for the verdict, estimate boundary, reason-to-action mapping and exit rule (enumeration, seeded fuzz, measured mutants)

**Wave 3** *(blocked on Wave 2 completion)*
- [x] 10-05-PLAN.md — BLOCKING RPT-04 live proof: the operator runs `check_baseline.py --config vicmap.dev.toml` (28 complete, 7 informational, exit 0), optionally `vicmap.local.toml`

## Backlog

### Phase 999.1: Force ICSM grid selection for GDA94↔GDA2020 transforms (BACKLOG)

**Goal:** Staging transforms between GDA2020 and GDA94 Vicgrid use the vendored ICSM conformal+distortion grid (`+proj=hgridshift au_icsm_GDA94_GDA2020_conformal_and_distortion.tif`) rather than the grid-free Helmert 7-parameter transform.
**Source:** WINDOWS.md #2 and #7 (Phase 03, open). The two items are one defect: #2 recorded that the grid is not picked, and #7 confirmed why.
**Evidence:** With `ONLY_BEST=YES ALLOW_BALLPARK=NO`, ogr2ogr picks the Helmert transform because PROJ's accuracy metadata rates it at 0.01 m and the grid at 0.05 m. On a real ADDRESS point the two results differ by about 2 mm. See 03-01-SUMMARY.md Deviations item 3 and 03-06-SUMMARY.md.
**Open question:** Do consumers need grid-accurate coordinates? If they don't, close as accepted.
**Candidate fix:** Pass an explicit `-ct` pipeline, or a stricter operation filter, in `vicmap_acquire/staging.py`, and prove grid selection with a live transform of a known point.
**Plans:** 0 plans

Plans:
- [ ] TBD (promote with /gsd-review-backlog when ready)

### Phase 999.2: Provisioning script creates or checks the vicmap database (BACKLOG)

**Goal:** `db/provision_vicmap_loader.sql` works on a fresh server where the `vicmap` database does not exist yet, or fails early with a clear precondition message.
**Source:** WINDOWS.md #4 (Phase 03, open).
**Evidence:** The script's first statement is `CREATE ROLE`, not `CREATE DATABASE`. The operator's first provisioning run failed with `FATAL: database vicmap does not exist`, and a superuser had to run `CREATE DATABASE` by hand. See 03-04-SUMMARY.md.
**Constraint:** `CREATE DATABASE` cannot run inside a transaction block or against the target database itself. A fix probably needs a separate bootstrap step (a psql `\gexec` guard or a separate script) run against `postgres`.
**Plans:** 0 plans

Plans:
- [ ] TBD (promote with /gsd-review-backlog when ready)

### Phase 999.3: Operator can mark inventory orders as resolved (BACKLOG)

**Goal:** The operator can record that an order needs no further action, so the inventory report stops listing it under operator actions. Examples: cancelled (E5H4XZ, L8I5KJ), a phantom ID whose mail belongs to another order (SFVT7C → 93UG5K), or a zip already held (the nine 2026-08-19 one-offs).
**Source:** Phase 6 live verification, 2026-11-04 (06-CONTEXT.md D-109).
**Constraint:** Resolution must stay visible and auditable. It annotates rows and never hides or rewrites the evidence. It also must not let an untrusted sender drive processing (D-95).
**Plans:** 0 plans

Plans:
- [ ] TBD (promote with /gsd-review-backlog when ready)

### Phase 999.4: Unwrap Outlook Safe Links archive links safely (BACKLOG)

**Goal:** A ready email whose archive link is wrapped by Outlook Safe Links (`aus01.safelinks.protection.outlook.com`) is recognised by decoding the wrapped target, which must then pass the same `[download]` host, prefix and https policy, instead of being reported as a `candidate_ambiguous` anomaly.
**Source:** Phase 6 D-108 (operator-confirmed 2026-11-04 as fail-closed for now). Affects the four August one-off orders 1WE8VC, CQG0IV, EL490I and KR5EWW.
**Constraint:** Unwrapping must never widen trust. The decoded URL is untrusted input; an unwrapped link that is malformed or off-policy stays an anomaly. Covered by a differential oracle, as for the other parsers.
**Plans:** 0 plans

Plans:
- [ ] TBD (promote with /gsd-review-backlog when ready)

### Phase 999.2: Check the database server's free disk space before loading (BACKLOG)

**Goal:** The batch refuses to load an order when the PostgreSQL server's own disk would not hold it, instead of reporting `database_free_space: "not_checked"`.
**Source:** D-169 gap. Phase 9 verification item 3 (09-VERIFICATION.md). D-174 run 1 filled the host drive that holds the local database.
**Open question:** How should it be measured from a non-superuser role? Options include a `pg_ls_dir`/`pg_stat_file` helper granted by the operator, a server-side function, or an operator-configured mount path when the database is local.
**Plans:** 0 plans

Plans:
- [ ] TBD (promote with /gsd-review-backlog when ready)

### Phase 999.3: Retention for superseded artifacts (BACKLOG)

**Goal:** Superseded zips in `artifacts/superseded-<ts>/` are pruned under a "keep the last N per order" rule, so unattended runs do not grow the disk without bound.
**Source:** Phase 9 code review IN-02 (09-REVIEW-DISPOSITION.md). There were 20 folders, about 4.9 GB, after a few days of local runs. Superseding itself is by design (D-137).
**Plans:** 0 plans

Plans:
- [ ] TBD (promote with /gsd-review-backlog when ready)
