---
phase: 09-batch-orchestrator
plan: 11
subsystem: batch-orchestrator
tags: [live-proof, d-174, d-175, d-177, d-180, checkpoint]
status: in-progress

requires:
  - phase: 09-batch-orchestrator
    plan: 04
    provides: batch_runs and run_orders, provisioned by the operator at the D-179 checkpoint
  - phase: 09-batch-orchestrator
    plan: 10
    provides: the finished batch (1823 tests, OK)
provides:
  - "Task 1: the read-only readiness slice and the pre-run snapshot"
affects: []

plan_head_before: f3e9722d7478a7864d1279c573d3e474c67ea55a

key-files:
  created:
    - .planning/phases/09-batch-orchestrator/09-11-SUMMARY.md
  modified: []
---

# Phase 9 Plan 11: D-174 Live Proof Summary (in progress)

**Status:** Task 1 is done. Execution is paused at Task 2, the blocking operator dry run.
Tasks 2 and 3 are run by the operator, and this file is completed after each of them.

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

Pending: Task 3 on the retargeted server, run by the operator.
