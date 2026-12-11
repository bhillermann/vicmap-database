---
phase: 12
review: 12-REVIEW.md
titles: json
findings:
  - id: WR-01
    severity: warning
    disposition: open
    title: "The secret-key denylist misses common credential key names"
  - id: WR-02
    severity: warning
    disposition: open
    title: "`scheduler.randomizedDelaySec` is not validated, although the module claims the schedule options are"
  - id: WR-03
    severity: warning
    disposition: open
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
open: 7
total: 7
recorded: 2026-12-11T02:36:49.596148+00:00
---

# Phase 12: Code Review Disposition

| Finding | Severity | Disposition | Source |
|---------|----------|-------------|--------|
| WR-01 | warning | open | - |
| WR-02 | warning | open | - |
| WR-03 | warning | open | - |
| IN-01 | info | open | - |
| IN-02 | info | open | - |
| IN-03 | info | open | - |
| IN-04 | info | open | - |

Dispositions: `open` (recorded, not yet triaged), `fixed`, `skipped`, `deferred`.
Set `deferred` by hand and put the reason in the Source cell; both are preserved.
