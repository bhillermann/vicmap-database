---
phase: 10-baseline-completion-report
plan: 05
subsystem: baseline-completion-check
tags: [live-proof, rpt-04, prohib-47, prohib-48, d-181]
status: in-progress  # Task 1 done; Task 2 (operator live proof) pending
requires:
  - phase: 10-03
    provides: production completion runtime and check_baseline.py
  - phase: 10-04
    provides: differential oracle for the completion verdict
requirements-completed: []  # RPT-04 closes only after the operator's live proof
---

# Phase 10 Plan 05: Live Completion Proof Summary (partial, Task 1 only)

Task 1 (read-only readiness slice) is complete. Task 2, the operator's live run of
`check_baseline.py` against the local dev copy, has not happened yet. No source change is made by this plan.

## Pre-run snapshot

Taken 2026-11-27 at HEAD 8a4f480, before any live step. Every check was read-only; the executor ran no
mailbox call, no `check_baseline.py` run and no `run_baseline.py` run. Database checks were SELECT-only
against the local dev database.

**Suite gate.**
- Command: `python -m unittest discover -s tests -p 'test_*.py'` (free space on the Windows mount checked first: 403G available).
- It exited 0 with `Ran 2059 tests in 92.387s` and an `OK` line. The log contains no `skipped` and no `FAILED`.
- The 2059 includes 4 tests from the unrelated untracked `test_wav_copy.py`.
- Some `database_identity` JSON lines (role, schema-neutral identity only) are printed to stderr after the `OK` line by a test's teardown; the `OK` result line itself is exact.

**CLI surface.**
- `python check_baseline.py --help` exits 0 and lists `--config`.

**Offline config load (no secret, no connection).**
- `vicmap.dev.toml` loaded through `load_inventory_config` and `read_mailbox.load_database_config`: `config ok`.
- `reader_user` is set and differs from the loader user.
- The report folder's name is `reports`.

**Local dev database snapshot (SELECT only).**

| Item | Value |
|------|-------|
| Ordinary tables in schema vicmap | 78 |
| `vicmap_audit.order_layers` rows | 78 |
| Distinct owning orders in `order_layers` | 28 |
| `vicmap_audit.publication` rows | 118 |
| `vicmap_audit.staging_validation` rows | 118 |
| Granted batch advisory lock (classid 1447903568, objid 1, objsubid 2) | none (0 held; 0 advisory locks of any kind) |

These match the Phase 9 dev copy's state (28 orders, 78 tables in vicmap). The post-run snapshot must equal
every value above (D-181).

## Live Completion Check

Pending: Task 2 is the operator's checkpoint.
