---
phase: 12
review: 12-REVIEW.md
titles: json
findings:
  - id: WR-01
    severity: warning
    disposition: fixed
    title: "The secret-key denylist misses common credential key names"
  - id: WR-02
    severity: warning
    disposition: fixed
    title: "`scheduler.randomizedDelaySec` is not validated, although the module claims the schedule options are"
  - id: WR-03
    severity: warning
    disposition: fixed
    title: "The `dropDir` assertions miss paths the sandbox cannot serve and paths that collide with state files"
  - id: IN-01
    severity: info
    disposition: open
    title: "`write_standing` docstring still says mode 0600"
  - id: IN-02
    severity: info
    disposition: open
    title: "The `calendar` check's weekday assertion is vacuous"
  - id: IN-03
    severity: info
    disposition: open
    title: "The VM probe records unsalted SHA-256 of live secrets in a group-readable file"
  - id: IN-04
    severity: info
    disposition: open
    title: "Report and standing files are now 0640 for every caller, not just the service"
open: 4
total: 7
recorded: 2026-12-14T00:56:44.924Z
---

# Phase 12: Code Review Disposition

| Finding | Severity | Disposition | Source |
|---------|----------|-------------|--------|
| WR-01 | warning | fixed | 12-REVIEW-FIX.md |
| WR-02 | warning | fixed | 12-REVIEW-FIX.md |
| WR-03 | warning | fixed | 12-REVIEW-FIX.md |
| IN-01 | info | open | - |
| IN-02 | info | open | - |
| IN-03 | info | open | - |
| IN-04 | info | open | - |

Dispositions: `open` (recorded, not yet triaged), `fixed`, `skipped`, `deferred`.
Set `deferred` by hand and put the reason in the Source cell; both are preserved. A `|` in the reason is kept as prose and escaped on the next run.
Re-running the gate keeps every row it can. A row the current review no longer reports is kept and its Source cell flagged, so a finding does not leave this record silently. ONE exception: when a finding id is REUSED by a different finding, the earlier decision cannot keep a row — the id is taken — and it is dropped. A RECORDED decision (anything but `open`) is named on the console when that happens; a row still at `open` is replaced silently, because `open` records no decision to lose.
