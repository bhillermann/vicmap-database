---
phase: 11
review: 11-REVIEW.md
titles: json
findings:
  - id: WR-01
    severity: warning
    disposition: open
    title: "An unusable `.scheduled.lock` still reads and writes `last-run.json` without holding the lock (carried forward)"
  - id: IN-01
    severity: info
    disposition: open
    title: "`expected` is rebound to a different type inside `_output_is_inconsistent` (carried forward)"
  - id: IN-02
    severity: info
    disposition: open
    title: "A generic exception in `_conclude` discards a pending SIGTERM verdict (carried forward)"
  - id: IN-03
    severity: info
    disposition: open
    title: "`config_path.parent.resolve()` and the `is_dir()` check sit where nothing converts an error into the one `run_finished` line (carried forward, updated)"
  - id: IN-08
    severity: info
    disposition: open
    title: "A stand-down is recognised by object identity, far from where it is produced"
  - id: IN-09
    severity: info
    disposition: open
    title: "`run_scheduled.py` docstring has an over-long rewrapped line and an ambiguous phrase"
  - id: IN-10
    severity: info
    disposition: open
    title: "The batch-lock stand-down is tested by four near-identical copies of a 10-line `run_cycle` call"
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
open: 13
total: 14
recorded: 2026-12-22T21:23:05.492Z
---

# Phase 11: Code Review Disposition

| Finding | Severity | Disposition | Source |
|---------|----------|-------------|--------|
| WR-01 | warning | open | - |
| IN-01 | info | open | - |
| IN-02 | info | open | - |
| IN-03 | info | open | - |
| IN-08 | info | open | - |
| IN-09 | info | open | - |
| IN-10 | info | open | - |
| WR-02 | warning | fixed | 11-09, 11-10 (G-11-2b) (not in the current review) |
| WR-03 | warning | open | - (not in the current review) |
| WR-04 | warning | open | - (not in the current review) |
| IN-04 | info | open | - (not in the current review) |
| IN-05 | info | open | - (not in the current review) |
| IN-06 | info | open | - (not in the current review) |
| IN-07 | info | open | - (not in the current review) |

Dispositions: `open` (recorded, not yet triaged), `fixed`, `skipped`, `deferred`.
Set `deferred` by hand and put the reason in the Source cell; both are preserved. A `|` in the reason is kept as prose and escaped on the next run.
Re-running the gate keeps every row it can. A row the current review no longer reports is kept and its Source cell flagged, so a finding does not leave this record silently. ONE exception: when a finding id is REUSED by a different finding, the earlier decision cannot keep a row — the id is taken — and it is dropped. A RECORDED decision (anything but `open`) is named on the console when that happens; a row still at `open` is replaced silently, because `open` records no decision to lose.
