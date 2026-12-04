---
status: testing
phase: 11-packaged-scheduled-run
source: [11-VERIFICATION.md]
started: 2026-12-04T05:10:00Z
updated: 2026-12-04T05:10:00Z
---

## Current Test

number: 1
name: Run one real scheduled cycle against the live mailbox and database, outside the dev shell, using the packaged vicmap-run-scheduled with the real credentials
expected: |
  Exit 0 (or 0 with standing actions / skips) on a healthy tree; last-run.json beside the config has outcome completed or completed_with_standing_actions and an advanced last_success; exactly one run_finished is the last stdout line; real unclassified mail and awaiting-zip orders are reported as standing, not failed
awaiting: user response

## Tests

### 1. Run one real scheduled cycle against the live mailbox and database, outside the dev shell, using the packaged vicmap-run-scheduled with the real credentials
expected: Exit 0 (or 0 with standing actions / skips) on a healthy tree; last-run.json beside the config has outcome completed or completed_with_standing_actions and an advanced last_success; exactly one run_finished is the last stdout line; real unclassified mail and awaiting-zip orders are reported as standing, not failed
result: [pending]

### 2. Decide the disposition of review warnings WR-01 and WR-02 before Phase 12/13 builds on last-run.json
expected: Either fix (WR-01: a lock stand-down must not rewrite last-run.json; WR-02: classifier cross-checks closing-event mode and policy values against the requested argv) or record as deferred with reason in 11-REVIEW-DISPOSITION.md
result: [pending]

## Summary

total: 2
passed: 0
issues: 0
pending: 2
skipped: 0
blocked: 0

## Gaps
