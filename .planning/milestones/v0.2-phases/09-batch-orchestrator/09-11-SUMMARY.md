---
phase: 09-batch-orchestrator
plan: 11
subsystem: batch-orchestrator
tags: [live-proof, d-174, d-175, d-177, d-180, d-163, d-169, checkpoint, rule-1]
status: complete

requires:
  - phase: 09-batch-orchestrator
    plan: 04
    provides: batch_runs and run_orders, provisioned by the operator at the D-179 checkpoint
  - phase: 09-batch-orchestrator
    plan: 10
    provides: the finished batch (1823 tests, OK)
provides:
  - "Task 1: the read-only readiness slice and the pre-run snapshot"
  - "Task 2: the operator's dry runs (local database, then the work server)"
  - "Task 3: D-174 proven on the work server -- 28 orders published, re-run skips all 28, a concurrent invocation refused with batch_lock_held"
  - "Rule 1 fix: verify_reader_access probes the first spatial published table; a non-spatial-only order passes on a plain read proof"
affects: [phase-09-verification]

actuals:
  tokens: 13400
  tasks: 3
  commits: 5

plan_head_before: f3e9722d7478a7864d1279c573d3e474c67ea55a
plan_head_after: d3e6083f0acdd55a0fbabc1d0a7e3d308151ff6f
commits: 5

key-files:
  created:
    - .planning/phases/09-batch-orchestrator/09-11-SUMMARY.md
  modified:
    - vicmap_acquire/publish.py
    - tests/test_publish.py
    - tests/test_publish_order.py

key-decisions:
  - "Rule 1 (D-174 run 1): the reader GiST probe runs on the first published table with a geom geometry column; with none, a plain LIMIT 10 read is the proof and spatial_query_row_count is 0"
  - "The live proof was retargeted from the dropped local database to the work server; vicmap.local.toml stays untracked"
  - "Finding, follow-up only: the batch-lock keepalive window (about 60 s, server-side) is too tight for VPN use, and lock loss is detected only at order boundaries"

metrics:
  completed: 2026-11-24
  started: 2026-11-23
---

# Phase 9 Plan 11: D-174 Live Proof Summary

**D-174 proven on the work database server.** After a Rule 1 fix to the reader proof, 28 orders (78 tables) were published. The immediate re-run skipped all 28, and a concurrent invocation was refused with `batch_lock_held`.

**Status:** complete. All three tasks are done; Tasks 2 and 3 were run by the operator.
- Task 1, the read-only readiness slice: `## Pre-run snapshot`.
- Task 2, the dry runs: `## D-174 Dry Run`, plus the dry run on the work server in `## D-174 Live Run`.
- Task 3, the live proof:
  - `## D-174 Run 1`: run 1 on the old local database, and the reader-proof fix;
  - `## D-174 Live Run`: the work server.

## Pre-run snapshot

Taken 2026-11-23 (about 01:50Z) at HEAD f3e9722, before any live step. Every check was read-only.
Database checks connected as `vicmap_loader`.

**Suite gate.**
- Command: `nix develop path:. -c python -m unittest discover -s tests -p 'test_*.py'`.
- It exited 0 with `Ran 1823 tests in 108.413s`. The final line is exactly `OK`.
- The log contains no `skipped` and no `FAILED`.

**Provisioned audit tables (D-179, confirmed).**
- The plan's readiness check printed `ready: 8 tables, batch_runs 0`.
- All eight vicmap_audit tables exist: orders, messages, artifacts, order_layers, adoptions, outcomes, batch_runs and run_orders.
- On each of them the loader has SELECT and INSERT, and has neither UPDATE nor DELETE.
- batch_runs holds 0 rows, because no batch has run yet.
- D-174 step 1 is therefore a confirmation only, as D-179 set out. The 09-04 checkpoint recorded the operator's provisioning, with the vmadd_address OID unchanged across it.

**CLI surface.**
- `run_baseline.py --help` lists `--dry-run`, `--order` and `--accept-review`.
- `show_audit.py --help` lists `--order` and `--run`.
- Neither help call reads a config.

**Local disk.**

| Item | Value |
|------|-------|
| Files under artifacts/ and runs/ | 104 |
| artifacts/ size | 466,829,448 bytes |
| runs/ size | 1,951,695,246 bytes |
| Free space on the filesystem holding both | 574,639,951,872 bytes (about 536 GiB) |
| Listing digest (`find artifacts runs -printf '%p %s %T@\n' \| LC_ALL=C sort \| sha256sum`) | `9fdc6f3d30752b265bb54a7f8604f224915b4d32ca555e5abcecaa9d5d4e98a4` |

- The only live artifact is OK0VUZ's zip (233,740,027 bytes) and its sidecar. The sidecar's message fingerprint is `1b2479b901be77cd`, the 2026-11-04 delivery.
- runs/ holds only OK0VUZ's two earlier run folders.
- reports/ holds 11 inventory reports and no batch.json.

**Database catalogue (names and OIDs only; no table rows read).**

| Schema | Table | OID |
|--------|-------|-----|
| vicmap | vmadd_address | 1620821 |

That is the only ordinary table in schema vicmap.

**Audit row counts.**

| Table | Rows |
|-------|------|
| batch_runs | 0 |
| run_orders | 0 |
| outcomes | 0 |
| artifacts | 0 |
| order_layers | 1 |
| orders | 0 |
| messages | 0 |
| adoptions | 1 |
| publication (D-78 marker) | 1 |

These match D-160's starting point: OK0VUZ has its adoption, its order_layers row and a publication marker, but no outcome or artifact rows.

**Working tree.** `git status --porcelain` lists nothing under vicmap_acquire/, tests/, db/ or any top-level `*.py`.

**Untracked local config.**
- `vicmap.local.toml` is the shipped vicmap.toml plus an `[operator_zips]` table naming the operator's drop folder.
- It was listed in the clone-local `.git/info/exclude` before it was created, and `git check-ignore -q vicmap.local.toml` exits 0.
- The offline load check printed `BatchConfig(free_space_multiple=5) local config ok`. That check touches neither the mailbox nor the database.
- It holds no secret.

## D-174 Dry Run

**Date:** 2026-11-23, scan reference time 02:45:03Z, report `20261123T024503176131Z`.

**Who ran what.**
- The operator ran steps A-D personally:
  - the credential presence check (five `set`);
  - recreating the drop folder, now owned by the operator account, mode 755;
  - placing the zips;
  - the dry run itself.
- The executor ran only the read-only verify below and read the local report.

**Exit code:** 0.

**Verify (read-only):** `dry run ok [('download', 19), ('not_processed', 7), ('use_supplied_zip', 9)]`.
- The newest report is `mode: dry_run`, with inventory.json beside it.
- `vicmap_audit.batch_runs` still holds 0 rows, so the dry run wrote nothing to the database (D-157, D-177).

**Scan.**
- 499 messages scanned; 35 orders, 28 of them actionable.
- `database_identity` showed role `vicmap_loader`.
- The report's `database_free_space` is `not_checked` (D-169).

**Planned actions.**

| Planned action | Count | Orders |
|----------------|-------|--------|
| download | 19 | FN31CO, J4DHTP, H05IWG, AB34GQ, D0DKRL, 2LOGVX, 29HCC2, PFYVKJ, 4GIQ8P, C7K9XG, FGR5VO, L58GWV, D0TXIT, S57L1Q, 3PVF04, OE8FWD, 93UG5K, OK0VUZ, A90ZDU (the D-158 order: soonest-expiring link first) |
| use_supplied_zip | 9 | 1MJGW0, 9MR244, AOO7CK, JDOV8L, L6FDRA, NV0EFW, RJQ9XM, RWF5Z3, ZALMZM |
| not_processed | 7 | 1WE8VC, CQG0IV, EL490I, KR5EWW, L8I5KJ, SFVT7C (no_ready_notification); E5H4XZ (order_issue) |
| skip_already_published, recognise_published, use_zip_on_disk, hold_for_review, wait_for_zip | 0 | none |

**Per-order detail.**
- **The 18 rescued orders plus OK0VUZ** are all `downloadable`.
  - Their selected ready mail was received between 2026-11-17 19:48Z and 2026-11-19 03:37Z, so DataShare redelivered every one of them again after the 2026-11-17 copies were saved.
  - Their links are estimated live until between 2026-12-02 19:48Z (FN31CO, the soonest) and 2026-12-04 03:37Z (A90ZDU).
- **The nine expired orders** each have one ready mail, from 2026-08-19, with an estimated expiry of 2026-09-03. Each is planned from the zip the operator supplied in the drop folder.
- **No order has an anomaly that holds it.** No `--accept-review` acknowledgement was used.

**OK0VUZ (D-180): download, so it will be reloaded, not recognised.**
- The scan selected a ready mail received 2026-11-18 14:21Z, fingerprint `bd7dede6ff38083a`. OK0VUZ now has 14 ready mails.
- The zip on disk is from the 2026-11-04 delivery (`1b2479b901be77cd`), so D-160 recognition does not apply.
- What the real run will do under D-161 and D-159:
  - move the old zip and its sidecar to an `artifacts/superseded-<UTC>/` folder;
  - download the new delivery;
  - replace `vicmap.vmadd_address` in one transaction.
- **What changes in QGIS:** the table keeps its name, because both earlier OK0VUZ manifests map layer ADDRESS to `vmadd_address`. It gets a new OID, so 1620821 will no longer exist.

**Drop folder (preview only; nothing moved or deleted).**
- Planned: `accepted_count` 9, `refused_count` 7, `ignored_count` 2, `run_failed` false.
- **Refused, reason `zip_order_downloadable`, stage zip_intake** (D-175): 2LOGVX, 93UG5K, FN31CO, H05IWG, J4DHTP, OK0VUZ, S57L1Q. These orders' links are live, so the batch downloads them itself.
- **Ignored, reason `name_not_exact`:** `Order_1MJGW0 (1).zip` and `Order_93UG5K (1).zip`.
- **Afterwards** the folder held the same 18 files the operator placed there: a read-only listing by the executor.
- **Leftovers listed (D-168):** OK0VUZ's two earlier run folders, 974,635,717 and 977,108,681 bytes. No staging tables.

**Observations.**
1. **D-175 wording.** D-175 and the plan say "the nine expired 2026-08-19 orders plus 1MJGW0". Both the 2026-11-06 inventory and this scan list exactly nine expired orders, and 1MJGW0 is one of them. So the drop folder needed nine zips, not ten.
2. **The operator placed more than the plan asked for.** The extras were six rescued-order zips, an OK0VUZ zip and two `(1)` copies. All were refused or ignored without effect. The operator moves them out before the real run.
3. **A transient opnix error in the dev shell.** One `nix develop` start (the executor's verify) printed a transient 1Password "invalid client id" failure from the shellHook. The shell kept the variables it had already inherited, and the verify ran normally. The operator's step A check covers this before the real run.

## D-174 Run 1

**What happened, in short.** The operator ran the first real batch on 2026-11-23 against the old local database.
- It exited 1: 23 orders published, 5 failed and 7 were not processed.
- The 5 failures all came from one latent v0.1 bug in the reader proof. That bug is now fixed (Rule 1, below).
- During and after the run, the disk filled twice.
- The local vicmap database has since been dropped, and the live proof is retargeted to a new database server.
- Run 1's database effects therefore no longer exist anywhere. This section is the record of what the run showed.

**Who ran what.**
- The operator ran the real batch, approving it after the dry run.
- After the run the operator moved the 9 extra drop-folder files aside, as recommended.
- The executor ran nothing against the mailbox or any database. It read only the local report.
- The run's terminal log was lost when the session scratchpad was cleared. This record comes from the report, `20261123T035207954639Z/batch.json`.

**Run 1 result.**
- Scan reference time 2026-11-23 03:52:08Z. Exit 1, consistent with D-164.
- Totals: published 23, failed 5, not_processed 7. Recognised, skipped_published, skipped_disk_space, waiting_for_zip, held_for_review and collisions were all 0.
- **Drop folder:** accepted 9, refused 0, ignored 0, no file left behind. The run consumed the operator's nine zips through the verified move.
- **Leftovers (D-168):**
  - the five failed orders' run folders, unpacked deliveries kept: 29HCC2 251,963,185 bytes; AB34GQ 542,402,809; C7K9XG 1,154,605,615; FGR5VO 1,161,160,891; PFYVKJ 269,656,058;
  - OK0VUZ's two earlier run folders;
  - 0 staging tables.
- **OK0VUZ:** downloaded, as the dry run predicted (D-180). Its link age was 4.6 days. It was published, so `vmadd_address` was replaced on the local database.

| Order | Action | Status | Reason | Link age at download (D-163) | Tables |
|-------|--------|--------|--------|-----------------|--------|
| 1MJGW0 | use_supplied_zip | published | | n/a | catchments_cma100 |
| 29HCC2 | download | failed | reader_verification_failed | 5.1 d | vmprop_parcel_property |
| 2LOGVX | download | published | | 5.1 d | 9 (vmhydro_*) |
| 3PVF04 | download | published | | 4.9 d | vmprop_annotation_text |
| 4GIQ8P | download | published | | 5.0 d | vmprop_centroid |
| 93UG5K | download | published | | 4.8 d | florafauna1_vba_fauna25 |
| 9MR244 | use_supplied_zip | published | | n/a | water_water_corp |
| A90ZDU | download | published | | 4.0 d | vmprop_cad_area_bdy |
| AB34GQ | download | failed | reader_verification_failed | 5.2 d | vmprop_parcel |
| AOO7CK | use_supplied_zip | published | | n/a | 11 (minerals_*) |
| C7K9XG | download | failed | reader_verification_failed | 5.0 d | vmprop_property_cad_area_bdy |
| D0DKRL | download | published | | 5.1 d | vmprop_easement |
| D0TXIT | download | published | | 4.9 d | vmprop_parcel_view |
| FGR5VO | download | failed | reader_verification_failed | 5.0 d | vmprop_parcel_cad_area_bdy |
| FN31CO | download | published | | 5.3 d | 22 (vmadmin_* and others) |
| H05IWG | download | published | | 5.3 d | vmplan_plan_overlay |
| J4DHTP | download | published | | 5.3 d | crownland_parkres |
| JDOV8L | use_supplied_zip | published | | n/a | florafauna1_msa_bcs_extent |
| L58GWV | download | published | | 5.0 d | vmprop_road_casement_polygon |
| L6FDRA | use_supplied_zip | published | | n/a | vmelev_el_contour |
| NV0EFW | use_supplied_zip | published | | n/a | vmfeat_power_line |
| OE8FWD | download | published | | 4.8 d | vmprop_property_view |
| OK0VUZ | download | published | | 4.6 d | vmadd_address |
| PFYVKJ | download | failed | reader_verification_failed | 5.1 d | vmprop_property |
| RJQ9XM | use_supplied_zip | published | | n/a | florafauna1_nv1750_evcbcs |
| RWF5Z3 | use_supplied_zip | published | | n/a | florafauna1_vbioreg100 |
| S57L1Q | download | published | | 4.9 d | 12 (vmtrans_*) |
| ZALMZM | use_supplied_zip | published | | n/a | florafauna1_ramsar25 |

The seven not-processed orders are the same as in the dry run: six with no_ready_notification, and E5H4XZ with order_issue.

**D-109 link life, first measured data (D-163).**
- All 19 downloads succeeded, at link ages of 4.0 to 5.3 days.
- None failed for a dead link, so this run sets a lower bound only: links work for at least 5.3 days. It does not measure the 15-day limit.

**The 5 failures: root cause.**
- The five failed orders each publish one table, and each of those tables is non-spatial: vmprop_parcel, vmprop_parcel_property, vmprop_property, vmprop_property_cad_area_bdy and vmprop_parcel_cad_area_bdy. Their staging validation says `spatial: false`.
- `publish.verify_reader_access` always ran its GiST query, `SELECT gid … WHERE geom && …`, against `published_tables[0]`. A table with no `geom` column raises on that query, and the error is reported as `reader_verification_failed` at `db_reader_verify`.
- S57L1Q mixes spatial and non-spatial tables and passed only because its first table is spatial.
- This is a latent v0.1 bug. It is independent of the disk-space events.

**Database state the failure left (answered from the code).** This describes the old local database; the same applies to any server where this happens.
- **The promotion was already committed.** `publish_order.publish_run_directory`, which the batch's `publish` step calls, runs `promote_or_resume` first. `_promote_in_transaction` commits these things together in one transaction:
  - `claim_targets`, the `order_layers` ownership row for each target;
  - the swap: drop the prior table, `SET SCHEMA`, `RENAME`, rename constraints and indexes, and `GRANT SELECT` to the reader;
  - the D-78 publication marker for each layer.

  Reader verification runs after that commit, as a separate login.
- **So the five tables were live in `vicmap.*`, readable by the reader, owned by their orders, and had publication markers.** The staging tables no longer existed: `SET SCHEMA` moved them into place, which is why the report lists 0 staging tables. The roughly 90M staged rows were the live tables themselves.
- **No outcome row was written.** `ledger.record_published`, the `outcomes` row, comes after `publish` returns in `batch.process_order`. Only these were committed:
  - the intake rows (orders, messages, artifacts);
  - the `run_orders` row: status failed, reason reader_verification_failed;
  - the batch_runs rows.
- **No files from the publish step were written or cleaned up:**
  - `summary.json` was not written, because `assemble_summary` and `write_summary` come after the reader proof;
  - D-167 cleanup did not run, so the unpacked deliveries stayed in the run folders.
- **In short:** the tables were live but recorded as failed. That is crash window (b) from 09-10.

**Retry semantics (D-162).**
- **On the same database, after the fix:**
  - The next run would plan `recognise_published` for these five orders, with no download, staging or swap. The conditions are all met:
    - the zip on disk matches the selected message;
    - there is no published outcome;
    - the newest run folder's manifest matches the zip;
    - `classify` returns RESUME, because the marker matches the live OID;
    - every target is owned by the order.
  - It would then run the fixed reader proof and record a `recognised` outcome. This is the path 09-10's window (b) test covers.
  - The unpacked run folders would stay as leftovers.
- **On the fresh server (the retarget):**
  - The server has no markers, owners or outcomes. Recognition finds a PROMOTE verdict and returns None, and `published` is false.
  - So every eligible order whose zip on disk still matches its selected ready mail is planned `use_zip_on_disk`. That covers all 28 that downloaded or were supplied in run 1, including the nine supplied zips, which are now in artifacts/ with operator_zip sidecars. Each is unpacked into a new run folder, staged and published as a brand-new table, which the guard allows.
  - No download is needed unless DataShare sends a newer delivery, in which case D-161 applies.
  - The five old run folders stay as leftovers of about 3.4 GB until the operator prunes them.

**The fix (Rule 1).** Commits da465d5 (RED) and a9b58b8 (GREEN).
- Using the reader login, `verify_reader_access` now finds which published tables have a `geom` column of type `geometry`. It queries `information_schema.columns`, limited to the publish schema and the published tables.
- **Some table is spatial:** the GiST query runs against the first such table, in published order (`_spatial_probe_target`).
- **No table is spatial:** a plain `SELECT * … LIMIT 10` read of `published_tables[0]` is the read proof. `spatial_query_row_count` is recorded as 0.
  - **Why 0:** the count stays an int, so the shape of summary.json and the publication_summary event does not change.
  - **How to tell the cases apart:** a new field, `ReaderVerification.spatial_query_table`, names the probed table, or is `None` when no spatial query ran. It is not persisted.
- **Unchanged:**
  - discovery;
  - the write-denial probe, which still targets `published_tables[0]`;
  - the closed failures.
- **Coverage of all three callers:** `publish_order.py`, the batch's `verify_reader` and recognition's `verify_recognised` all call this one function, so the fix covers each of them.

**Tests added.**
- `SpatialProbeTargetTest`: 4 tests of the pure selection function.
- `ReaderVerificationSpatialSelectionTest`: 6 tests with the recording fake:
  - non-spatial only;
  - non-spatial first, mixed;
  - all spatial, where the catalogue's row order is reversed;
  - the lookup's schema, parameters and filters;
  - a failing plain read;
  - a writable reader on a non-spatial order.
- Two live `LiveReaderVerificationTest` cases: non-spatial only, and mixed with a non-spatial first table.
- `NonSpatialReaderVerificationTest` in test_publish_order: `publish_order.main` composing the real `verify_reader_access`. Before the fix it failed with exactly run 1's `reader_verification_failed`.

**Mutants.**
- 15 mutants of the selection and branch logic were run against the five relevant test classes, including the live class while the local database still existed. All 15 were killed.
- The mutants covered:
  - negated membership;
  - the last spatial table winning;
  - falling back to `published_tables[0]`;
  - ignoring geometry;
  - the catalogue's order deciding;
  - always None;
  - the GiST query on `published_tables[0]`;
  - an inverted branch;
  - a dropped read proof;
  - a non-zero non-spatial count;
  - a dropped udt filter;
  - a dropped geom filter;
  - looking up only the first table;
  - the wrong table reported as probed;
  - the wrong schema.

**Test results.**
- **Before the crash,** with the local database present: test_publish and test_publish_order ran 185 tests, OK, live tests included.
- **After the database was dropped,** run with direnv's python and no `nix develop`:
  - The relevant offline modules (test_publish, test_publish_order, test_batch, test_batch_faults, test_batch_inputs, test_run_baseline) ran 354 tests: OK, skipped=17.
    - All 17 skips are live publish fixtures that report `database "vicmap" does not exist`.
  - The full suite ran 1836 tests: FAILED (failures=1, errors=3, skipped=83).
    - All 83 skips carry a "no reachable PostgreSQL" connection reason. That is the existing live-test behaviour; no skip was added.
    - The 3 errors raise `audit.ConnectionFailed: db_connection_failed`: test_audit.LiveReadTransactionTest and two LiveBatchLockTest tests.
    - The 1 failure is `LiveBatchLockTest.test_a_sigkilled_holder_releases_the_lock`. Its child process exits 1 before printing `held`. Running the child script on its own shows the cause, `audit.ConnectionFailed: db_connection_failed`.
  - So every non-pass comes from the missing local database.

**Disk-full events.**
1. **During run 1, the database host's drive filled.** C: reached 98%, with 27 GB free.
   - This is D-169's known gap in practice: the batch never checks the database server's free space.
   - The batch's own D-166 checks also passed throughout, because they read the free space of WSL's virtual disk. That disk reports about 1 TB, not the real free space on the host's C: drive where the virtual disk lives.
2. **Afterwards, executor `nix develop path:.` calls filled the WSL disk.** Each call copied the whole working tree into the Nix store, including the git-ignored runs/ and artifacts/ (about 11 GB). The WSL disk sits on the nearly full C:, and WSL crashed twice.
   - The project now runs commands through direnv's shell, never `nix develop path:.`.
   - C: showed 441 GB free before this session's test runs.
3. **The operator dropped the local vicmap database.**

**Causes to carry forward.**
- **The D-169 gap:** the database server's disk space is not checked.
- **The D-166 check reads WSL's virtual disk** (about 1 TB), not the real free space on the host's C: drive.
- **The `path:.` flake reference copies untracked, git-ignored data into the Nix store** on every call.

**Retarget.**
- `vicmap.local.toml`, untracked and excluded, now points at the work database server, database `vicmap`. The operator made the change.
- The operator reports that server is provisioned:
  - the loader and reader roles, both with checked logins;
  - the vicmap, vicmap_staging and vicmap_audit schemas;
  - all 10 audit tables.
- The executor has not connected to it and did not verify this.
- D-174 steps 2-4 are to be repeated there. The operator's commands for that come from the coordinator.

## D-174 Live Run

**What happened, in short.** D-174 is proven on the work database server.
- **Dry run:** exit 0.
- **Run 2 (over VPN):** published 6 orders, then lost the batch lock at an order boundary and stopped, exit 1.
- **Run 2b:** completed the rest, exit 0.
- **Run 3:** the immediate re-run skipped all 28 published orders, exit 0.
- **A second invocation during run 3** was refused with `batch_lock_held`, exit 1.
- **Run 1's reader-proof fix is proven live:** the five non-spatial orders that failed in run 1 all published on the server.
- **QGIS:** the operator reports it looks good.

**Who ran what.**
- The operator ran every command against the mailbox and the server: the dry run, both real runs, the re-run, the concurrent invocation and the QGIS check.
- The executor read the operator's logs and the three newest reports, and ran read-only queries as the loader role in a forced read-only session. It wrote nothing to the server.

**The runs and their exit codes.**

| Run | Report | Mode | Exit | Result |
|-----|--------|------|------|--------|
| Dry run 2 | 20261123T081723673356Z | dry_run | 0 | 28 use_zip_on_disk, 7 not_processed |
| Run 2 (from home, over VPN) | none written | batch | 1 | `batch_lock_lost` after 6 published |
| Run 2b (in the office) | 20261124T002734219671Z | batch | 0 | completed: published 22, skipped_published 6, not_processed 7, failed 0 |
| Run 3 (immediate re-run) | 20261124T013245960749Z | batch | 0 | completed: skipped_published 28, published 0, not_processed 7, failed 0 |
| Concurrent `--dry-run` during run 3 | none | dry_run | 1 | refused: `batch_lock_held` |

- Run 2's failure line: `{"event":"failure","hint":"check_the_database_connection_then_rerun","reason":"batch_lock_lost","stage":"batch"}`.
- **The lock refusal line,** from the second terminal during run 3: `{"event":"failure","hint":"wait_for_the_running_batch_to_finish_then_rerun","reason":"batch_lock_held","stage":"batch"}`, then `exit 1`.
  - This line comes from the operator's pasted terminal output. It is not in the saved log files.
  - The optional `ingest_zip.py --drop-folder` refusal was not reported.
- **In both completed runs (2b and 3):**
  - recognised, held_for_review, skipped_disk_space and waiting_for_zip were all 0;
  - drop folder: configured, accepted 0, refused 0, ignored 0, no file left behind;
  - collisions: 0. Both reports list `collisions: []`, so no `resolve_target_table_collision` action arose.

**Audit rows on the server (read-only, as the loader).**
- **batch_runs:** three runs, each with a `started` row and a `finished` row.

| Run id | Started (UTC) | Finished (UTC) | Result | Orders | Published | Failed |
|--------|---------------|----------------|--------|--------|-----------|--------|
| 20261123T091302026417Z (run 2) | 09:13:06 | 11:02:04 | run_failed | 6 | 6 | 0 |
| 20261124T002734219671Z (run 2b) | 00:27:34 | 00:40:51 | completed | 35 | 22 | 0 |
| 20261124T013245960749Z (run 3) | 01:32:46 | 01:34:31 | completed | 35 | 0 | 0 |

- **run_orders:**
  - run 2: published 6;
  - run 2b: published 22, skipped_published 6, not_processed 7;
  - run 3: skipped_published 28, not_processed 7.
- **outcomes:** 28 rows, every one `published`.
- **order_layers:** 78 rows, which is 78 distinct tables owned by 28 orders.
- **adoptions:** 0.
- **Tables:** 78 in the `vicmap` schema, 0 in `vicmap_staging`. 78 is exactly the sum of the 28 orders' target tables.

**Per-order statuses on the server.**
- Run 2 wrote no report. Its column comes from run_orders.
- In every run the planned action was `use_zip_on_disk`. Run 2b planned `skip_already_published` for the six orders run 2 had published.

| Order | Run 2 | Run 2b | Run 3 | Tables |
|-------|-------|--------|-------|--------|
| 1MJGW0 | not reached | published | skipped_published | 1 |
| 29HCC2 | not reached | published | skipped_published | 1 (non-spatial) |
| 2LOGVX | published | skipped_published | skipped_published | 9 |
| 3PVF04 | not reached | published | skipped_published | 1 |
| 4GIQ8P | not reached | published | skipped_published | 1 |
| 93UG5K | not reached | published | skipped_published | 1 |
| 9MR244 | not reached | published | skipped_published | 1 |
| A90ZDU | not reached | published | skipped_published | 1 |
| AB34GQ | published | skipped_published | skipped_published | 1 (non-spatial) |
| AOO7CK | not reached | published | skipped_published | 11 |
| C7K9XG | not reached | published | skipped_published | 1 (non-spatial) |
| D0DKRL | published | skipped_published | skipped_published | 1 |
| D0TXIT | not reached | published | skipped_published | 1 |
| FGR5VO | not reached | published | skipped_published | 1 (non-spatial) |
| FN31CO | published | skipped_published | skipped_published | 22 |
| H05IWG | published | skipped_published | skipped_published | 1 |
| J4DHTP | published | skipped_published | skipped_published | 1 |
| JDOV8L | not reached | published | skipped_published | 1 |
| L58GWV | not reached | published | skipped_published | 1 |
| L6FDRA | not reached | published | skipped_published | 1 |
| NV0EFW | not reached | published | skipped_published | 1 |
| OE8FWD | not reached | published | skipped_published | 1 |
| OK0VUZ | not reached | published | skipped_published | 1 (vmadd_address) |
| PFYVKJ | not reached | published | skipped_published | 1 (non-spatial) |
| RJQ9XM | not reached | published | skipped_published | 1 |
| RWF5Z3 | not reached | published | skipped_published | 1 |
| S57L1Q | not reached | published | skipped_published | 12 |
| ZALMZM | not reached | published | skipped_published | 1 |

- **The 7 not-processed orders** are the same in every run: 1WE8VC, CQG0IV, EL490I, KR5EWW, L8I5KJ and SFVT7C with `no_ready_notification`, and E5H4XZ with `order_issue`.
- **The five non-spatial orders** (29HCC2, AB34GQ, C7K9XG, FGR5VO, PFYVKJ) each have a `published` outcome. The fixed reader proof (a9b58b8) passed on the server, so run 1's root cause is closed.

**OK0VUZ on the server (D-180).**
- Run 2b used the zip on disk, the one run 1 downloaded for the selected ready mail. It published it as a brand-new `vmadd_address`, outcome recorded 00:36:47 UTC.
- It was not reloaded because of a newer delivery. It loaded because the fresh server had no outcome, owner or marker for it.
- Run 3 skipped it as `skipped_published`.

**Link life (D-109, D-163).**
- No run on the server downloaded anything. All 28 orders used the zip on disk, and `link_age_seconds` is null in all 76 run_orders rows.
- So the server runs add no link-age data. Run 1's 19 downloads, at link ages of 4.0 to 5.3 days and all successful, remain the only measured data: a lower bound only.

**QGIS.**
- The operator reports it looks good from the QGIS side. The tables are present, and feature counts were spot-checked against show_audit with no mismatch reported.
- The operator did not list which tables were spot-checked or their row counts, so this record cannot name them.

**Leftovers (D-168).**
- **0 staging tables.**
- **7 run folders,** 5,331,532,956 bytes (about 5.0 GB), all left in runs/ and none deleted:
  - run 1's five failed orders: 29HCC2 251,963,185 bytes; AB34GQ 542,402,809; C7K9XG 1,154,605,615; FGR5VO 1,161,160,891; PFYVKJ 269,656,058;
  - OK0VUZ's two earlier folders from before run 1: 974,635,717 and 977,108,681 bytes.
- The run folders for orders published on the server were cleaned up after publishing (D-167), so none of them remain.
- The seven leftovers are the operator's to prune.

**Finding: the batch lock was lost over VPN (run 2).**
- **What happened, from the audit rows:**
  - Run 2 started at 09:13:06 UTC.
  - It recorded six orders between 09:28:46 and 10:45:38; 2LOGVX was the last.
  - It wrote its `finished` row, result `run_failed`, at 11:02:04.

  That is 16m26s after the last order, and about 1h49m after the start. The coordinator's estimate was about 55 minutes; the audit timestamps are the measured times.
- **It failed safe.**
  - The lock is checked at order boundaries, so no order was cut mid-way.
  - The six published orders each have an outcome.
  - Run 2b skipped them as `skipped_published` and finished the rest.
  - No report was written for run 2, as designed.
- **Probable cause** (inferred, not measured): a VPN drop longer than the lock session's keepalive window.
  - `_LOCK_KEEPALIVES` sets `tcp_keepalives_idle` 30, `tcp_keepalives_interval` 10 and `tcp_keepalives_count` 3. These are server-side settings applied with `SET`, so the server ends the idle lock session after roughly 60 s with no reply. That releases the advisory lock.
- **Two things follow from this (also inferred):**
  - **Detection can be slow.** The client's lock connection has no client-side keepalive or user timeout. On a dead link, the boundary check's `SELECT 1` can wait until the kernel stops retransmitting, typically about 15 minutes on Linux. That fits the 16m26s gap.
  - **The lock may be gone before the run notices.** Between the server dropping the session and the next boundary check, the lock no longer kept a second batch out. No second batch was started during that window.
- **Recommended follow-up (not done here; no code changed):**
  - Widen the lock keepalive window, or make it configurable, so that a short VPN drop does not end the run.
  - Bound client-side detection on the lock connection (client keepalives or `tcp_user_timeout`).
  - Consider re-checking the lock just before each promotion, not only at order boundaries.
- **Until then:** run long batches from the office network, not over VPN.

**Known gap: the database server's free space is not checked (D-169).**
- Every report records `database_free_space: not_checked`.
- The batch checked local free space only. Run 1 showed what this gap costs.

**Credential.** The O365 credential used for these runs is read-only but tenant-wide.

**Task 3 verify (adapted).**
- **How it was adapted:**
  - It runs with direnv's python instead of `nix develop path:.`.
  - It connects to the server named in the untracked local config's `[database]` section, as its configured loader role, with the password from `VICMAP_DB_PASSWORD`, instead of `VICMAP_TEST_POSTGRES_DSN`. That variable names the dropped local database.
  - The session is forced read-only.
  - The assertions are the plan's, unchanged.
- **An added stronger check:** the plan's check compares the two newest real-run reports (run 2b, then run 3), so it covers the 22 orders run 2b published. The added check also requires every order published or skipped_published in run 2b (all 28) to be `skipped_published` in run 3.
- **Output:**

```text
d174 live ok 22 orders skipped on re-run
reports 20261124T002734219671Z 20261124T013245960749Z | finished batch_runs 3 | live after run 2b 28 all skipped on re-run
exit 0
```

**Local config.** `vicmap.local.toml` stays untracked and excluded. It points at the work server, which the operator keeps using.

## Deviations from Plan

### Auto-fixed Issues

**1. [Rule 1 - Bug] The reader proof's spatial query failed on non-spatial published tables**
- **Found during:** Task 3, D-174 run 1. Five non-spatial orders failed with `reader_verification_failed`.
- **Issue:** `verify_reader_access` always ran its GiST query against `published_tables[0]`, so a table with no `geom` column raised.
- **Fix:** the query now runs on the first published table that has a `geom` geometry column. With no such table, a plain read is the proof and the spatial count is 0.
- **Files modified:** vicmap_acquire/publish.py, tests/test_publish.py, tests/test_publish_order.py
- **Commits:** da465d5 (RED) and a9b58b8 (GREEN). The fix is proven live: all five orders published on the work server.

### Other deviations
- **The live proof moved to the work server.** The local database was dropped after the disk-full events, so D-174 steps 2-4 were repeated on the work server (see `## D-174 Run 1`).
- **Run 2 lost the batch lock over VPN,** and run 2b finished the work. So the plan's "first real run" is run 2 plus run 2b, and the plan's "re-run" is run 3.
- **The verify commands ran without `nix develop path:.`,** because it copies the git-ignored data into the Nix store. The Task 3 verify connected through the local config instead of `VICMAP_TEST_POSTGRES_DSN`; the adaptation is described in `## D-174 Live Run`.
- **The QGIS confirmation is general:** "looks good", with counts spot-checked and no mismatch reported. It does not list the tables and row counts as the acceptance criterion asks.

## Deferred Issues (follow-ups, not done here)
- **The batch lock over VPN:** the keepalive window is about 60 s, server-side, and lock loss is detected only at order boundaries and possibly slowly. See the finding in `## D-174 Live Run`.
- **D-169:** the database server's free space is not checked.
- **D-166:** the free-space check reads WSL's virtual disk, not the host's C: drive.
- **Leftovers:** seven run folders, about 5.0 GB, await the operator's pruning.

## Known Stubs

None.

## Self-Check: PASSED
- Files exist: 09-11-SUMMARY.md, vicmap_acquire/publish.py, tests/test_publish.py and tests/test_publish_order.py.
- Commits are on main: cceb2fd, ad54dad, da465d5, a9b58b8 and d3e6083.
- The Task 3 verify (adapted) printed `d174 live ok 22 orders skipped on re-run` and exited 0.
- The term the plan forbids for the credential appears 0 times in this file (checked with `grep -c`).
