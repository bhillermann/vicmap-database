---
phase: 10-baseline-completion-report
plan: 05
subsystem: baseline-completion-check
tags: [live-proof, rpt-04, prohib-47, prohib-48, d-181]
status: complete
requires:
  - phase: 10-03
    provides: production completion runtime and check_baseline.py
  - phase: 10-04
    provides: differential oracle for the completion verdict
provides:
  - "RPT-04 live proof: the operator's run of check_baseline.py against the local dev copy reports 28 of 28 in-scope orders complete (each table readable by vicmap_reader), 9 informational orders listed but not counted, exit 0"
  - "Pre-run and post-run read-only database snapshots are identical, so the check wrote nothing (D-181)"
affects: []

actuals:
  tokens: 6000
  tasks: 2
  commits: 1

plan_head_before: 8a4f48091b22bcaee7b7e47f8c467a228a3d2ada
plan_head_after: 1bb26f3d7992b98874bf0a85257f6808628acada
commits: 1

tech-stack:
  added: []
  patterns:
    - "Executor takes read-only SELECT snapshots before and after; the operator alone runs the mailbox and database check"

key-files:
  created: []
  modified: []

key-decisions:
  - "The informational count of 9 (plan expected 7) is accepted: two new orders placed after the last batch run have no ready notification yet (D-182)"
  - "The work-server note newer_delivery_not_loaded on 19 orders does not affect completion (D-183); no tolerance or code change"

requirements-completed: [RPT-04]
---

# Phase 10 Plan 05: Live Completion Proof Summary

The operator ran `check_baseline.py` against the local dev copy: all 28 in-scope orders (19 downloadable and 9 expired) are complete and
readable by `vicmap_reader`, 9 informational orders are listed and not counted, and the exit code is 0. No source change was made by
this plan.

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

The O365 credential used for these runs is read-only but tenant-wide. Both runs were started by the operator in their own
terminal; the executor ran neither and ran no mailbox call.

### Dev run: `python check_baseline.py --config vicmap.dev.toml`

| Item | Value |
|------|-------|
| Report folder | `20261127T221043406499Z` (holds `inventory.json` and `completion.json`) |
| `completion_order_checked` lines | 28, every one complete, none with notes |
| `completion_check_finished` | order_count 28, complete_count 28, incomplete_count 0, informational_count 9, untrusted_reference_count 3, result complete |
| Exit code | 0 |
| Verify command on this folder | `completion report 20261127T221043406499Z complete 28 28 0 9` |

No order is incomplete, so there is no reason or action to record. Each of the 28 orders' published tables was read from a real
`vicmap_reader` login in the run (ROADMAP Phase 10 success criteria 1 to 3 hold).

### Work-server run (optional): `python check_baseline.py --config vicmap.local.toml`

| Item | Value |
|------|-------|
| Report folder | `20261127T222629923156Z` (holds `inventory.json` and `completion.json`) |
| Counts | 28 complete, 0 incomplete, informational 9, untrusted reference 3, result complete |
| Exit code | 0 |
| Verify command on this folder | `completion report 20261127T222629923156Z complete 28 28 0 9` |

This is the newest folder under `reports/`, so the plan's verify command run unmodified reports this one; the dev result above was
checked by pointing the same logic at the dev folder explicitly.

**Note `newer_delivery_not_loaded` on the work server.** 19 downloadable orders (every downloadable order; the 9 expired carry none)
carried this note. It is expected: the batch has not been run against the work server, so the tables it holds come from older
deliveries. They still pass the reader proof, and per D-183 the note does not affect completion. No row-estimate mismatch was
reported, so `ROW_ESTIMATE_TOLERANCE_PERCENT` is unchanged (D-186).

### Difference from the plan: informational 9, not 7

The plan expected `informational_count` 7 (and a verify line ending `complete 28 28 0 7`). Both runs report 9. Reason, already investigated:

- The informational orders in the dev report are 1WE8VC, 74GB9W, CQG0IV, EL490I, K6N7VI, KR5EWW, L8I5KJ and SFVT7C, all
  `no_ready_notification`, plus E5H4XZ, `order_issue`.
- The last batch run's inventory (`reports/20261127T063818490074Z/inventory.json`) had 7. The two new ones, 74GB9W and K6N7VI, are
  `no_ready_notification`: orders placed after the last batch run that have no DataShare ready email yet.
- They are informational by design (D-182) and are not counted. In-scope is unchanged: 19 downloadable plus 9 expired is 28.
- Operator decision: accept; no action needed. They load automatically once ready.

Nothing was changed to make the numbers match.

### Post-run snapshot (read-only SELECTs, local dev database, taken after both runs)

| Item | Pre-run | Post-run | Equal |
|------|---------|----------|-------|
| Ordinary tables in schema vicmap | 78 | 78 | yes |
| `vicmap_audit.order_layers` rows | 78 | 78 | yes |
| Distinct owning orders in `order_layers` | 28 | 28 | yes |
| `vicmap_audit.publication` rows | 118 | 118 | yes |
| `vicmap_audit.staging_validation` rows | 118 | 118 | yes |
| Granted batch advisory lock | none | none (0 held; 0 advisory locks of any kind) | yes |

The snapshots are identical, so the check wrote nothing to the database (D-181). The only new artifacts are the two `reports/<ts>/`
folders, which are git-ignored.

## Deviations from Plan

None to the plan's mechanism. The one observed difference from the expected result (informational 9 vs 7) is recorded above with its
reason and the operator's decision; the plan allows this.

## Known Stubs

None.

## Threat Flags

None. No file was created or modified outside this record.

## Self-Check: PASSED

- Operator's finished lines and exit codes recorded for both configs; both report folders hold `completion.json` beside `inventory.json`
  and their totals match the pasted finished lines.
- Post-run snapshot equals the pre-run snapshot on all six items.
- Commit 1bb26f3 exists.
