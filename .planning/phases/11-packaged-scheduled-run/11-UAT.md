---
status: complete
phase: 11-packaged-scheduled-run
source: [11-VERIFICATION.md, 11-01-SUMMARY.md, 11-02-SUMMARY.md, 11-03-SUMMARY.md, 11-04-SUMMARY.md, 11-05-SUMMARY.md, 11-06-SUMMARY.md, 11-07-SUMMARY.md]
started: 2026-12-04T05:10:00Z
updated: 2026-12-07T04:27:06.796Z
---

## Current Test

[testing complete]

## Tests

### 1. Run one real scheduled cycle against the live mailbox and database, outside the dev shell, using the packaged vicmap-run-scheduled with the real credentials
expected: Exit 0 (or 0 with standing actions / skips) on a healthy tree; last-run.json beside the config has outcome completed or completed_with_standing_actions and an advanced last_success; exactly one run_finished is the last stdout line; real unclassified mail and awaiting-zip orders are reported as standing, not failed
result: pass
evidence: 2026-12-07 packaged /tmp/vicmap-pkg/bin/vicmap-run-scheduled from /tmp, outside the dev shell, secrets exported by hand, O365 app re-granted Application Mail.Read. Ran 55m41s, exit 0, run_finished last line, outcome completed, all 4 steps ok, 30/30 orders complete, retention reviewed 137 and deleted 0, staging prune dropped 0. last-run.json outcome completed, last_success 2026-12-07T02:08:12Z; standing.json has no conditions. The standing path (unclassified mail, awaiting zip) was not exercised live: no such mail or orders existed.

### 2. Decide the disposition of review warnings WR-01 and WR-02 before Phase 12/13 builds on last-run.json
expected: Either fix (WR-01: a lock stand-down must not rewrite last-run.json; WR-02: classifier cross-checks closing-event mode and policy values against the requested argv) or record as deferred with reason in 11-REVIEW-DISPOSITION.md
result: issue
reported: "fix both"
severity: major

### 3. Tests never spawn the real step scripts with the ambient credentials
expected: The scheduled-run test modules drive stub step scripts and a fake environ (or in-process main() with fake runtimes); running the suite never touches the live mailbox or database, and you are satisfied with that evidence
result: pass
coverage_id: 11-01 (human_judgment)

### 4. The retention preview is understandable before the first scheduled --yes
expected: `python prune_artifacts.py --config vicmap.toml` (no --yes) prints a preview you can read, listing for each candidate what would be deleted and what is kept, so you know what you would lose; it changes nothing on disk
result: pass
evidence: packaged vicmap-prune-artifacts preview, mode list, reviewed 179, one would_delete (OK0VUZ superseded-20261123T041025612568Z, 233740189 bytes, third superseded beyond keep 2), candidate_bytes 233740189, deleted 0
coverage_id: 11-03 (human_judgment)

### 5. Confirm the four exit-contract defaults A1, A2, A3 and A5
expected: You accept as intended: A1 a step whose only output is batch_lock_held is skipped, later steps still run, the cycle is completed_with_skips and last_success does not advance; A2 a batch order recorded not_processed is neither standing nor hard; A3 a published or recognised order carrying batch_cleanup_failed is a hard batch failure even though run_baseline exits 0; A5 unclassified mail is standing only when the completion check saw at least one in-scope order, and zero in-scope orders is the hard completion_no_orders
result: pass
coverage_id: 11-04 (human_judgment)

### 6. RET-04 is recorded with the decided rule
expected: REQUIREMENTS.md defines RET-04 with the option-keep-latest-proof rule (D-216) and a Phase 11 traceability row; ROADMAP.md Phase 11 requirements list includes RET-04
result: pass
coverage_id: 11-05

### 7. runs/ retention on the production host is acceptable
expected: The dry-run preview of runs/ on the production host reads correctly to you, and keeping one proof-only run directory per order indefinitely (a few KB each) is acceptable there
result: pass
evidence: preview against vicmap.local.toml (after the operator added the required [scheduled] section) matched the vicmap.toml preview, reviewed 179, one would_delete, 0 anomalies; user confirmed one kept_latest_proof per order (not per run) is acceptable, ~32 dirs, ~0.4 MB
coverage_id: 11-05 (human_judgment)

### 8. No nix develop or nix build against a path: flake reference
expected: The plan's commands and tests/test_packaged_smoke.py use only the git flake `.#default`; nothing documents or runs a `path:` reference
result: pass
coverage_id: 11-07 (prohibition, human_judgment)

## Summary

total: 8
passed: 7
issues: 1
pending: 0
skipped: 0
blocked: 0

## Gaps

- gap_id: G-11-2a
  truth: "A cycle that stands down on the held .scheduled.lock never writes last-run.json or standing.json; only the lock holder records state (WR-01)"
  status: failed
  reason: "User reported: fix both. Review warning WR-01: a stood-down second invocation overwrites the holder's last-run.json without the lock, masking a prior failure (reproduced) and racing the holder's final write"
  severity: major
  test: 2
  artifacts: [vicmap_acquire/scheduled.py]
  missing: ["skip the state-file write in _conclude when the scheduled lock was held", "test: prior failed last-run.json survives a lock stand-down"]
- gap_id: G-11-2b
  truth: "The classifier rejects a retention or staging_prune closing event whose mode or policy values disagree with what the cycle requested (WR-02)"
  status: failed
  reason: "User reported: fix both. Review warning WR-02: retention closing line with mode list or wrong keep/day values, or staging_prune_finished with mode list or wrong older_than_seconds, is classified ok and advances last_success"
  severity: major
  test: 2
  artifacts: [vicmap_acquire/scheduled.py]
  missing: ["retention requires mode delete and keep_superseded/report_retention_days/run_retention_days equal to [scheduled]", "staging_prune requires mode drop and older_than_seconds == staging_retention_days*86400", "tests for each mismatch classifying as hard failure"]
