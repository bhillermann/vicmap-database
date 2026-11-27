---
phase: 09
review: 09-REVIEW.md
titles: json
findings:
  - id: IN-01
    severity: info
    disposition: open
    title: "The first lock heartbeat still comes after the scan, the drop-folder step and `_gather`"
  - id: IN-02
    severity: info
    disposition: open
    title: "`prune_staging.py` trusts `[database] staging_schema` without excluding the audit schema"
  - id: CR-01
    severity: critical
    disposition: fixed
    title: "The database lock is not checked before stage or publish, and its keepalives make a lapse likely"
  - id: WR-01
    severity: warning
    disposition: fixed
    title: "A lost lock (or any mid-loop RunFailure) discards the whole run report"
  - id: WR-02
    severity: warning
    disposition: fixed
    title: "The free-space gate cannot measure the real disk under WSL, and nothing is configurable"
  - id: WR-03
    severity: warning
    disposition: fixed
    title: "Interrupted or failed runs leave staging tables that nothing ever removes"
  - id: WR-04
    severity: warning
    disposition: fixed
    title: "A failed record_published marks a published order as failed and skips its cleanup, and the recognise path never cleans"
  - id: WR-05
    severity: warning
    disposition: skipped
    title: "The live-database tests run on an ambient DSN with no explicit opt-in, including a superuser DSN"
open: 2
total: 8
recorded: 2026-11-27T05:46:54.223Z
---

# Phase 09: Code Review Disposition

| Finding | Severity | Disposition | Source |
|---------|----------|-------------|--------|
| IN-01 | info | open | - |
| IN-02 | info | open | - |
| CR-01 | critical | fixed | 09-REVIEW-FIX.md (not in the current review) |
| WR-01 | warning | fixed | 09-REVIEW-FIX.md (not in the current review) |
| WR-02 | warning | fixed | 09-REVIEW-FIX.md (not in the current review) |
| WR-03 | warning | fixed | 09-REVIEW-FIX.md (not in the current review) |
| WR-04 | warning | fixed | 09-REVIEW-FIX.md (not in the current review) |
| WR-05 | warning | skipped | 09-REVIEW-FIX.md (not in the current review) |

Dispositions: `open` (recorded, not yet triaged), `fixed`, `skipped`, `deferred`.
Set `deferred` by hand and put the reason in the Source cell; both are preserved. A `|` in the reason is kept as prose and escaped on the next run.
Re-running the gate keeps every row it can. A row the current review no longer reports is kept and its Source cell flagged, so a finding does not leave this record silently. ONE exception: when a finding id is REUSED by a different finding, the earlier decision cannot keep a row — the id is taken — and it is dropped. A RECORDED decision (anything but `open`) is named on the console when that happens; a row still at `open` is replaced silently, because `open` records no decision to lose.
