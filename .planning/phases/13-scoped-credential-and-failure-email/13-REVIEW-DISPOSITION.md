---
phase: 13
review: 13-REVIEW.md
titles: json
findings:
  - id: WR-01
    severity: warning
    disposition: fixed
    title: "`retryWindow` upper bound is not enforced, and a shipped check fixture uses a window that can refuse the next night's start"
  - id: WR-02
    severity: warning
    disposition: fixed
    title: "The notifier depends on the whole `vicmap.toml` loading cleanly, so a config fault produces no email"
  - id: WR-03
    severity: warning
    disposition: fixed
    title: "The hint-content test cannot detect hand-run CLI names, and several rendered hints name them"
  - id: WR-04
    severity: warning
    disposition: fixed
    title: "Recipient pattern accepts addresses Graph rejects, so a typo gives a permanent silent send failure"
  - id: IN-01
    severity: info
    disposition: open
    title: "A hand `systemctl start` now consumes the start-limit burst, and nothing tells the operator"
  - id: IN-02
    severity: info
    disposition: open
    title: "Credential guard silently skips unreadable files"
  - id: IN-03
    severity: info
    disposition: open
    title: "The second compose attempt in `_compose` is unguarded"
  - id: IN-04
    severity: info
    disposition: open
    title: "Cross-module reliance on private names"
  - id: IN-05
    severity: info
    disposition: open
    title: "`_conclude` defaults `invocation_id` to `None`"
open: 5
total: 9
recorded: 2026-12-16T11:15:40.371Z
---

# Phase 13: Code Review Disposition

| Finding | Severity | Disposition | Source |
|---------|----------|-------------|--------|
| WR-01 | warning | fixed | 13-REVIEW-FIX.md |
| WR-02 | warning | fixed | 13-REVIEW-FIX.md |
| WR-03 | warning | fixed | 13-REVIEW-FIX.md |
| WR-04 | warning | fixed | 13-REVIEW-FIX.md |
| IN-01 | info | open | - |
| IN-02 | info | open | - |
| IN-03 | info | open | - |
| IN-04 | info | open | - |
| IN-05 | info | open | - |

Dispositions: `open` (recorded, not yet triaged), `fixed`, `skipped`, `deferred`.
Set `deferred` by hand and put the reason in the Source cell; both are preserved. A `|` in the reason is kept as prose and escaped on the next run.
Re-running the gate keeps every row it can. A row the current review no longer reports is kept and its Source cell flagged, so a finding does not leave this record silently. ONE exception: when a finding id is REUSED by a different finding, the earlier decision cannot keep a row — the id is taken — and it is dropped. A RECORDED decision (anything but `open`) is named on the console when that happens; a row still at `open` is replaced silently, because `open` records no decision to lose.
