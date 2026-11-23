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

## D-174 Live Run

Pending: Task 3, run by the operator.
