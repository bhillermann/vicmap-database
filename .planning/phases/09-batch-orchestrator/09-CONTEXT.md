# Phase 9: Batch Orchestrator - Context

**Gathered:** 2026-11-18
**Status:** Ready for planning

<domain>
## Phase Boundary

`run_baseline.py`, run without `--inventory-only`, becomes the single command that does the whole baseline (D-98):
- scans the whole Inbox once;
- decides which orders are eligible;
- processes each eligible order in turn. For each order it gets the zip (an email download, the drop folder, or a zip already on disk), checks disk space, then unpacks, discovers, stages and publishes, all inside that order's own transaction;
- records durable audit rows;
- cleans up after a success;
- writes one redacted report. The report also covers layers, target tables, load status and collisions (RPT-01b/02b).

A single-run lock guards the command. A re-run skips work that is already published and retries everything else.

Out of scope:
- operator "mark as resolved" (backlog 999.3);
- download resume and automatic retry (OPS-03);
- scheduled or daily runs (OPS-05);
- Safe Links unwrapping (999.4);
- the reader-readable completion check (Phase 10).

</domain>

<decisions>
## Implementation Decisions

### Locked by earlier phases (not re-asked)
- **The command:** `run_baseline.py` without `--inventory-only` (D-98). It ignores `[mailbox] allowed_order_ids` and `lookback_days`, which remain for the v0.1 CLIs only (D-99).
- **Inbox scan failure:** a failed scan or MIME fetch aborts the run before any order is processed (D-102 pattern).
- **Orders never processed:** orders with no ready notification, order-issue orders, and orders driven by untrusted or unauthenticated mail (D-94, D-95, INV-05).
- **Zip intake:** follows D-136..D-140 and D-149..D-150. Rows in `artifacts` record origin `operator_zip` (D-145).
- **Publishing:**
  - the ownership guard runs in the shared promote path. A table owned by another order hard-stops this order and names both orders; an unowned live table refuses (D-123..D-125);
  - each order is promoted in one transaction (D-66, D-71, D-73);
  - the publication marker is the proof that a publish happened (D-78..D-81, D-83, D-85).
- **Audit:**
  - append-only, with SELECT and INSERT only (D-115);
  - keys follow D-116. OPS-02's completion key is (order, sha256);
  - Phase 9 fills messages, orders, artifacts and outcomes (D-117);
  - the schema is extended additively in `db/provision_vicmap_audit_v2.sql`, which the operator runs by hand as superuser (D-133, D-114, D-126);
  - nothing is backfilled without proof (D-88).
- **Run folders and load order:**
  - run folders are `runs/<order>/<UTC ts>/`;
  - failed and interrupted runs are kept (D-25);
  - layers load one at a time (D-42).
- **STATE obligations:**
  - **IN-01:** `newer_unauthenticated_message` means "needs review", and the hold clears on acknowledgement or on a newer authenticated delivery.
  - **Review IN-06:** a drop file that is still there after the run is a run failure (`zip_drop_file_not_removed`). If the file was re-saved during the run, the hint must not say "remove by hand".
  - **Review IN-03:** load `drop_dir` through `load_operator_zip_config`.
  - **D-109:** link life must be measured.

### Which orders a run processes, and how it is run
- **D-154 — Eligible orders:**
  - **Downloadable** orders are downloaded, then loaded. They must pass the same clean-order test as zip intake (D-149): a selected message, no anomalies, and every note in `{earlier_order_issue}`.
  - **Expired** orders are loaded only from an accepted zip. That zip is either taken from the drop folder in this run, or is already in `artifacts/` with a sidecar whose `message_fingerprint` matches the scan's selected ready notification.
  - **Every other order** appears in the report only.
- **D-155 — No silent fallback:** if the newest ready email is unusable, an older email's link is never used, in line with D-12 and settling the question D-97 left open. The order is held as "needs review", and the report asks for a zip or a fresh delivery.
- **D-156 — Clearing an IN-01 hold:** use a one-run flag, `--accept-review <ORDER>:<short message fingerprint>`.
  - It clears the hold only for that exact flagged message. A different newer message needs its own acknowledgement.
  - The acknowledgement is recorded in the audit rows.
  - A newer authenticated delivery also clears the hold, with no flag needed.
- **D-157 — Preview and filter:**
  - `--dry-run` scans the inbox and writes the report with each order's planned action (download, use the supplied zip, skip as already published, hold, or wait for a zip). It downloads and loads nothing, and it writes no database rows.
  - `--order <ID>`, which can be repeated, limits a real run to the named orders. It never bypasses eligibility.
- **D-158 — Processing order:** downloadable orders run first, the soonest-expiring link first. Expired orders with a supplied zip follow, by order ID.

### Failure, retry and "already done"
- **D-159 — Skip rule:** an order is skipped when the zip on disk came from the same ready notification the scan selected (matching `message_fingerprint`) and that zip's (order, sha256) already has a published outcome. Only a new delivery or a new supplied zip causes reprocessing. Skipping never needs a download.
- **D-160 — OK0VUZ, published by v0.1:** the first batch run recognises OK0VUZ as already published and does not reload it. The test is that the latest run's publication marker matches the live table's identity (D-81) and the zip on disk matches that run. The outcome is recorded as *recognised*, not newly published, which is consistent with D-88 because the proof exists. The live table is not touched.
- **D-161 — A newer delivery when a zip is already on disk:** move the old zip and sidecar to `artifacts/superseded-<UTC>/`, using D-137's archive mechanics, then download. This amends D-129's manual move-aside for the batch. download.py:240-256 currently refuses when a file already exists.
- **D-162 — Retries happen only on the next run:**
  - a failed order is recorded and the run continues (BATCH-02);
  - the next run retries it, because a failure is not published;
  - orders waiting for a zip are checked again on every run;
  - nothing is retried within a run.
- **D-163 — Measuring link life (D-109):**
  - every batch download records the link's age (received to download time) and the result;
  - the 2026-11-18 rescue downloads (see specifics) are the first data points;
  - a dead link is recorded as a failure with its age.
- **D-164 — Exit codes:**
  - **non-zero** if any order failed (download, unpack, discovery, staging, publish), hit a cross-order hard-stop, was skipped for disk space, or left a drop file behind (IN-06);
  - **0** for orders waiting for a zip, held for review, or already published, consistent with D-103 and D-146;
  - **non-zero before any order** for a failure that stops the whole run (lock, config, scan).

### Disk safety and cleanup
- **D-165 — Free-space multiple:** `[batch] free_space_multiple = 5`, applied to the archive size on the filesystem that holds `runs/`. OK0VUZ measured 4.18 times (234 MB zip to 977 MB unpacked).
- **D-166 — Two checks:**
  - before a download, free space must be at least `[download] max_bytes`;
  - after the download and before unpacking, free space must be at least the multiple times the real size.
  - An order skipped at the second check keeps its zip.
- **D-167 — After a successful publish:**
  - delete the unpacked delivery (the .gdb and companion files) from the run folder;
  - keep `manifest.json` with its digest sidecar, and `summary.json`. These are the EVID-01 proof and the input to adoption;
  - always keep the zip, its sidecar and its sha256 (BATCH-06).
  - This deliberately softens BATCH-06's "remove the run directory" wording.
- **D-168 — Older leftovers are left in place:** earlier run folders and failed runs' staging tables are not deleted. The report lists them with their sizes so the operator can prune.
- **D-169 — Database disk:** only local disk is checked. Postgres storage is not on this machine, which is recorded as a known gap. A full database already fails closed per layer (D-43).

### Audit records, lock and inspection
- **D-170 — New audit tables:** two additive tables go into `provision_vicmap_audit_v2.sql`, run by hand as superuser at a blocking checkpoint (D-126):
  - `batch_runs`: one row per run, with start, finish, result and counts;
  - `run_orders`: one row per order per run, with status, reason code, a nullable sha256, and any review acknowledgement.
  - `outcomes` stays the published ledger that OPS-02 reads.
  - Grants follow D-115: the loader gets SELECT and INSERT, and the reader gets nothing.
- **D-171 — Single-run lock:** two locks, both released automatically when the process dies (BATCH-03), so no stale-lock cleanup is needed:
  - a file lock in the repository, taken first. It protects `artifacts/`, `runs/` and the drop folder even when the database is down;
  - a Postgres session advisory lock, held on its own connection for the whole run.
  - A second run exits non-zero before touching anything.
- **D-172 — The single-order CLIs honour the lock:** `stage_order.py`, `publish_order.py` and `ingest_zip.py` take the same lock, and refuse while a batch holds it. This is a deliberate safety amendment to the v0.1 CLIs, as in D-124. `read_mailbox.py` and `discover_order.py` are unchanged.
- **D-173 — Inspecting results:** a new read-only command, `show_audit.py [--order ID] [--run TS]`, runs as the loader. For each order it prints:
  - the last run status and reason;
  - the zip sha256 prefix and its origin;
  - the layer to target-table mapping, with row counts;
  - the owner;
  - the time it was last published.

  Its output is redacted like all other output. The operator uses it to compare against QGIS.

### Live proof
- **D-174 — Live proof is a full run in one step, at blocking checkpoints:**
  1. The operator provisions the new audit tables.
  2. A `--dry-run` against the real inbox, which the operator reviews.
  3. One full real run of all eligible orders. This creates new `vicmap.*` tables in the REAL database, visible in QGIS. The operator checks the tables and row counts in QGIS and with `show_audit.py`, and reviews any collisions.
  4. An immediate re-run to prove the skip rule, plus a second concurrent invocation to prove the lock.

  The saved zips (see specifics) reach the run through the drop folder.

### Research-time resolutions (orchestrator defaults, 2026-11-18)
- **D-175 (amends D-174, specifics):** the drop folder refuses `downloadable` orders (operator_zip.py:116-120). The rescued orders were redelivered between 11 and 18 Nov, so they remain `downloadable` for now. The batch therefore downloads them itself while their links are live, and the copies in `~/vicmap-saved-zips/` are a backup only. A rescued order that has turned `expired` by the live run goes in through the drop folder. The drop folder is otherwise for the nine expired 2026-08-19 orders plus 1MJGW0.
- **D-176 (refines D-170):** `batch_runs` is keyed `(run_id, phase)` and has a `started` row and a `finished` row, because the loader has no UPDATE (D-115). A run with no `finished` row is a crashed run.
- **D-177 (refines D-157/D-171):** `--dry-run` takes both locks and needs a database connection, because it reads `outcomes` and publication markers for the skip and recognition decisions. It still writes no rows.
- **D-178 (IN-06):** reword the hint for `zip_drop_file_not_removed` so that it fits both causes, an undeletable file and a file re-saved during the run. It must not tell the operator to remove the file by hand.
- **D-179 (D-126 timing):** the operator provisions the new audit tables at a blocking checkpoint at the end of the audit-DDL plan, as 07-03 did, so live tests can run. D-174 step 1 becomes a confirmation only.
- **D-180 (D-160 caveat):** OK0VUZ is recognised only while the scan's selected ready notification is the delivery whose zip is on disk. A newer OK0VUZ delivery makes it reload under D-161/D-159. The `--dry-run` at D-174 step 2 shows which case applies before any real run.

### Claude's Discretion
- **Module layout:** the library lives in `vicmap_acquire/batch.py`, with `run_baseline.py` as a thin CLI over it. The batch calls library functions, never the v0.1 CLIs.
- **Before each download:** re-fetch the selected message and re-verify its origin and its single link (D-05, D-106, D-112), because the inventory does not keep the link (inventory.py:130-142). The run shares one scan, which is passed to `process_drop_folder`.
- **Drop folder in the batch:**
  - if no drop folder is configured, the step is skipped with a note in the report, not treated as a failure;
  - the IN-06 rule is applied in the batch.
- **Per-order transaction:** reuse `promote_or_resume` with the existing guard, then reader verification, then the outcome row. Message, order and artifact rows are insert-if-new.
- **Names and config:** the batch timestamp and identity, the reason and event names, the lock key, and the `[batch]` keys. Every config loader must tolerate `[batch]` (as D-152 did).
- **Report shape:** `reports/<ts>/batch.json` extends the inventory report and fills in the `not_yet_known` fields.
- **Tests:**
  - an independent differential oracle for the eligibility and skip decision, with mutants (project rule);
  - fault injection at every per-order failure point;
  - live tests use pid-scoped `livetest_*` objects only.

</decisions>

<code_context>
## Existing Code Insights

### Reusable Assets
- **`run_baseline.scan_inventory` and `run_inventory_only`:** one scan per run, which writes nothing.
- **`vicmap_acquire/operator_zip.process_drop_folder(drop_dir, inventory_source=...)`** (operator_zip.py:870) and `config.load_operator_zip_config` (config.py:591).
- **`vicmap_acquire/audit.py`:** `record_order`, `record_message`, `record_artifact`, `record_outcome`, `read_outcomes` (343-475), `claim_targets`, and the ownership guard.
- **`publish.promote_or_resume`**, the publication marker, and reader verification.
- **The `download.py` artifact publish:** a temp file, then `os.link`, which refuses to replace an existing file (240-256). D-137's archive helpers are in operator_zip.py.
- **`inventory.py`:** the statuses (72-76), notes (79-91), `fallback_used`, and operator actions (94-99, 180-208).

### Established Patterns
- **CLIs:** argparse with `--config`, secrets from the environment, one closed-vocabulary event or failure line per outcome, and redacted output.
- **Single-order CLIs:** `discover_order.py`, `stage_order.py` and `publish_order.py` each require exactly one entry in `allowed_order_ids`, so the batch must call library functions.
- **Gaps:** there is no lock, disk-usage or delete code anywhere yet.
- **Tests:** the test DSN is the REAL database, and live tests use guarded `livetest_*` names.

### Integration Points
- `outcomes.artifact_sha256` is NOT NULL and references `artifacts` (v2.sql:91-100). That is why D-170 adds `run_orders`.
- `staging_validation` and `publication` (provision_vicmap_loader.sql) have no order_id. They link to orders through `outcomes.run_ts` or `order_layers`.
- OK0VUZ has a publication marker, but no outcome or artifact rows (D-160).

</code_context>

<specifics>
## Specific Ideas

- **2026-11-18 rescue downloads:**
  - The 6 Nov inventory showed 19 downloadable orders whose links lapse between 18 and 20 Nov. The operator asked Claude to download them.
  - The 18 orders other than OK0VUZ are being saved with `read_mailbox.py`, one order per scratch config, into a holding folder outside the repository (`~/vicmap-saved-zips/artifacts/`, with email-download sidecars).
  - The first downloads selected ready emails received on 2026-11-17, which means DataShare redelivered these orders after the 6 Nov inventory.
  - The saved zips reach the Phase 9 run through the drop folder, or, if their links still work, the batch downloads the orders itself.
- 1MJGW0's zip has to be supplied again: the Phase 8 scratch copy is gone, but the operator keeps the original.
- The operator checks results in QGIS, by table presence and row counts.

</specifics>

<deferred>
## Deferred Ideas

- Operator marks orders as resolved (999.3).
- Acknowledge-review for `ingest_zip.py`'s D-150 refusal.
- Download resume, automatic retry and backoff (OPS-03), and a daily systemd run (OPS-05).
- Safe Links unwrapping (999.4).
- A database-side free-space check, and pruning of old run folders and `superseded-*` folders.
- Processing orders in parallel.

</deferred>
