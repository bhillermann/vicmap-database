---
phase: 12
review: 12-REVIEW.md
titles: json
findings:
  - id: WR-04
    severity: warning
    disposition: fixed
    title: "`dropDir` is not checked for whitespace or `%`, which systemd treats as separators and specifiers"
  - id: WR-05
    severity: warning
    disposition: fixed
    title: "The URL-credential assertion misses password-only userinfo and false-positives on a `?` or `#` after the port"
  - id: IN-01
    severity: info
    disposition: fixed
    title: "`write_standing` docstring still says mode 0600"
  - id: IN-02
    severity: info
    disposition: fixed
    title: "The `calendar` check's weekday assertion is vacuous"
  - id: IN-03
    severity: info
    disposition: fixed
    title: "The VM probe records unsalted SHA-256 of live secrets in a group-readable file"
  - id: IN-04
    severity: info
    disposition: fixed
    title: "Report and standing files are now 0640 for every caller, not just the service"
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
open: 0
total: 9
recorded: 2026-12-14T01:09:49.158Z
---

# Phase 12: Code Review Disposition

| Finding | Severity | Disposition | Source |
|---------|----------|-------------|--------|
| WR-04 | warning | fixed | 12-REVIEW-FIX.md |
| WR-05 | warning | fixed | 12-REVIEW-FIX.md |
| IN-01 | info | fixed | 12-REVIEW-FIX.md |
| IN-02 | info | fixed | 12-REVIEW-FIX.md |
| IN-03 | info | fixed | 12-REVIEW-FIX.md |
| IN-04 | info | fixed | 12-REVIEW-FIX.md |
| WR-01 | warning | fixed | 12-REVIEW-FIX.md (not in the current review) |
| WR-02 | warning | fixed | 12-REVIEW-FIX.md (not in the current review) |
| WR-03 | warning | fixed | 12-REVIEW-FIX.md (not in the current review) |

Dispositions: `open` (recorded, not yet triaged), `fixed`, `skipped`, `deferred`.
Set `deferred` by hand and put the reason in the Source cell; both are preserved. A `|` in the reason is kept as prose and escaped on the next run.
Re-running the gate keeps every row it can. A row the current review no longer reports is kept and its Source cell flagged, so a finding does not leave this record silently. ONE exception: when a finding id is REUSED by a different finding, the earlier decision cannot keep a row — the id is taken — and it is dropped. A RECORDED decision (anything but `open`) is named on the console when that happens; a row still at `open` is replaced silently, because `open` records no decision to lose.
