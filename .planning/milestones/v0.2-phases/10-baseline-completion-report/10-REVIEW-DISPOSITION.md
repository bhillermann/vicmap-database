---
phase: 10
review: 10-REVIEW.md
titles: json
findings:
  - id: IN-01
    severity: info
    disposition: open
    title: "`read_batch_lock_held` does not filter by database (carried)"
  - id: IN-02
    severity: info
    disposition: open
    title: "`run_completion_check` docstring overstates \"no report directory left behind\" (carried)"
  - id: IN-03
    severity: info
    disposition: open
    title: "A stored message fingerprint of a different length aborts the whole check (carried)"
  - id: IN-04
    severity: info
    disposition: open
    title: "Output validators do not re-check that a \"complete\" order has every table readable (carried)"
  - id: IN-05
    severity: info
    disposition: open
    title: "Dead constant and stale comment (carried)"
  - id: IN-06
    severity: info
    disposition: fixed
    title: "Exit-rule and reader-failure documentation is stale after the fixes"
  - id: IN-07
    severity: info
    disposition: open
    title: "The WR-03 marker match runs over the whole driver message and is English-only"
  - id: IN-08
    severity: info
    disposition: open
    title: "The WR-01 rule is coded three times and the oracle covers only one copy"
  - id: IN-09
    severity: info
    disposition: open
    title: "The WR-01 fail-closed rule has no acknowledgement path and was not re-proven live"
  - id: WR-01
    severity: warning
    disposition: fixed
    title: "A \"complete\" verdict and exit 0 can hide allowlisted mail the scan could not classify"
  - id: WR-02
    severity: warning
    disposition: fixed
    title: "A writable reader is reported as the same generic, low-urgency reason as a login problem"
  - id: WR-03
    severity: warning
    disposition: fixed
    title: "Any reader connect error, including transient server faults, is recorded as \"reader login failed\""
open: 8
total: 12
recorded: 2026-11-28T06:24:35.810Z
---

# Phase 10: Code Review Disposition

| Finding | Severity | Disposition | Source |
|---------|----------|-------------|--------|
| IN-01 | info | open | - |
| IN-02 | info | open | - |
| IN-03 | info | open | - |
| IN-04 | info | open | - |
| IN-05 | info | open | - |
| IN-06 | info | fixed | hand fix after re-review (docstrings + CONTEXT D-189/D-190 addendum) |
| IN-07 | info | open | - |
| IN-08 | info | open | - |
| IN-09 | info | open | - |
| WR-01 | warning | fixed | 10-REVIEW-FIX.md (not in the current review) |
| WR-02 | warning | fixed | 10-REVIEW-FIX.md (not in the current review) |
| WR-03 | warning | fixed | 10-REVIEW-FIX.md (not in the current review) |

Dispositions: `open` (recorded, not yet triaged), `fixed`, `skipped`, `deferred`.
Info items left open are accepted notes: none can produce a false "complete" (see 10-REVIEW.md).
