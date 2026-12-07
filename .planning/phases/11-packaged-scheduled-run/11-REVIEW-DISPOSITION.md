---
phase: 11
review: 11-REVIEW.md
titles: json
findings:
  - id: WR-01
    severity: warning
    disposition: fixed
    title: "A stood-down second invocation overwrites the running holder's `last-run.json` without holding the lock"
  - id: WR-02
    severity: warning
    disposition: fixed
    title: "The classifier trusts a retention/staging closing event whatever its `mode` and policy values"
  - id: WR-03
    severity: warning
    disposition: open
    title: "A filesystem fault while planning retention surfaces as the generic `internal_failure`"
  - id: WR-04
    severity: warning
    disposition: open
    title: "A superseded directory the retention step itself half-empties, or that a legitimate crash leaves with one file, becomes a permanent nightly hard failure"
  - id: IN-01
    severity: info
    disposition: open
    title: "Module docstring overstates fail-closed parsing"
  - id: IN-02
    severity: info
    disposition: open
    title: "`byte_count` includes directory inode sizes"
  - id: IN-03
    severity: info
    disposition: open
    title: "`lock_file_name` is not validated"
  - id: IN-04
    severity: info
    disposition: open
    title: "Cross-module reach into underscore-private names and duplicated constants"
  - id: IN-05
    severity: info
    disposition: open
    title: "SIGTERM landing just after a step exits can label a finished step `killed`"
  - id: IN-06
    severity: info
    disposition: open
    title: "`test_repository_policy` writes probe files into the real repository root"
  - id: IN-07
    severity: info
    disposition: open
    title: "A non-`StateWriteFailed` error while building `last-run.json` leaves the previous file in place"
open: 9
total: 11
recorded: 2026-12-04T04:51:19.851Z
---

# Phase 11: Code Review Disposition

| Finding | Severity | Disposition | Source |
|---------|----------|-------------|--------|
| WR-01 | warning | fixed | 11-08 (G-11-2a) |
| WR-02 | warning | fixed | 11-09, 11-10 (G-11-2b) |
| WR-03 | warning | open | - |
| WR-04 | warning | open | - |
| IN-01 | info | open | - |
| IN-02 | info | open | - |
| IN-03 | info | open | - |
| IN-04 | info | open | - |
| IN-05 | info | open | - |
| IN-06 | info | open | - |
| IN-07 | info | open | - |

Dispositions: `open` (recorded, not yet triaged), `fixed`, `skipped`, `deferred`.
Set `deferred` by hand and put the reason in the Source cell; both are preserved. A `|` in the reason is kept as prose and escaped on the next run.
Re-running the gate keeps every row it can. A row the current review no longer reports is kept and its Source cell flagged, so a finding does not leave this record silently. ONE exception: when a finding id is REUSED by a different finding, the earlier decision cannot keep a row — the id is taken — and it is dropped. A RECORDED decision (anything but `open`) is named on the console when that happens; a row still at `open` is replaced silently, because `open` records no decision to lose.
