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

Pending: Task 2, run by the operator.

## D-174 Live Run

Pending: Task 3, run by the operator.
