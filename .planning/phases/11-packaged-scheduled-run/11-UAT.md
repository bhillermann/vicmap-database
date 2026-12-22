---
status: complete
phase: 11-packaged-scheduled-run
source: [11-VERIFICATION.md, 11-01-SUMMARY.md, 11-02-SUMMARY.md, 11-03-SUMMARY.md, 11-04-SUMMARY.md, 11-05-SUMMARY.md, 11-06-SUMMARY.md, 11-07-SUMMARY.md]
started: 2026-12-04T05:10:00Z
updated: 2026-12-22T22:01:57.097Z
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
  status: resolved
  resolved_by: 11-08-PLAN.md
  resolved_at: 2026-12-23
  reason: "User reported: fix both. Review warning WR-01: a stood-down second invocation overwrites the holder's last-run.json without the lock, masking a prior failure (reproduced) and racing the holder's final write"
  severity: major
  test: 2
  root_cause: "run_cycle (scheduled.py:1383-1384) turns RunLockHeld on .scheduled.lock into verdict _STOOD_DOWN with lock None and calls the shared _conclude (1406), which unconditionally reads last_success (1453) and atomically replaces last-run.json (1473) without knowing whether the caller owns the lock. Accepted by design (D-200, Pitfall 10: 'the holder's later write wins'), which holds for only one interleaving. Reproduced: prior failure masked; holder's final failed record lost when the stand-down lands between the holder's write and lock release; last_success regressed by a stale read-modify-write. standing.json is already never written on a stand-down (NoStandingTouchOnStandDownTest pins it)."
  artifacts:
    - path: "vicmap_acquire/scheduled.py"
      issue: "run_cycle 1383-1406 and _conclude 1453/1473 write last-run.json from a process that does not hold .scheduled.lock; docstring 38-40 and 125-130 describe the old behaviour"
    - path: "run_scheduled.py"
      issue: "line 16 says every invocation past argument parsing writes last-run.json"
    - path: "tests/test_run_scheduled.py"
      issue: "LockStandDownTest._assert_stood_down (shared by both locks) and test_a_stand_down_with_no_previous_file_has_a_null_last_success pin the buggy write"
    - path: "tests/test_scheduled.py"
      issue: "NoStandingTouchOnStandDownTest.test_a_scheduled_lock_stand_down_leaves_the_file_alone reads last_run() and will raise once nothing is written"
    - path: ".planning/phases/11-packaged-scheduled-run/11-CONTEXT.md / 11-RESEARCH.md / REQUIREMENTS.md RUN-03 / ROADMAP.md SC4 / 11-REVIEW-DISPOSITION.md"
      issue: "D-200 and Pitfall 10 document the race as accepted; RUN-03 and SC4 say every run writes last-run.json; WR-01 still open"
  missing:
    - "write_state flag in run_cycle, False only in except runlock.RunLockHeld for .scheduled.lock (not keyed on lock is None); RunLockUnavailable and config-root-not-a-directory keep writing their failed records"
    - "_conclude skips read_last_success and write when write_state is False, still emitting the single run_finished (four not_run steps, skipped_lock_held, exit 0)"
    - ".batch.lock start-up stand-down and the A1 batch_lock_held skip path unchanged"
    - "tests: prior failed last-run.json survives byte-identical; absent file stays absent with no .tmp; write_last_run/read_last_success never called; deterministic interleaving (stand-down inside holder's _emit_run_finished) keeps holder's failed record; regression guards for .batch.lock stand-down write, A1 completed_with_skips, RunLockUnavailable failed record"
    - "amend docstring, run_scheduled.py line 16, D-200/Pitfall 10 notes, RUN-03/SC4 wording; mark WR-01 fixed in 11-REVIEW-DISPOSITION.md"
  debug_session: .planning/debug/standdown-overwrites-last-run.md
- gap_id: G-11-2b
  truth: "The classifier rejects a retention or staging_prune closing event whose mode or policy values disagree with what the cycle requested (WR-02)"
  status: resolved
  resolved_by: 11-10-PLAN.md
  resolved_at: 2026-12-23
  reason: "User reported: fix both. Review warning WR-02: retention closing line with mode list or wrong keep/day values, or staging_prune_finished with mode list or wrong older_than_seconds, is classified ok and advances last_success"
  severity: major
  test: 2
  root_cause: "classify_step(step, run, *, terminated=False) (scheduled.py:729) is never told what the cycle requested: _believed (568-578) only proves the event rebuilds through its constructor, _output_is_inconsistent (619-660) has no retention row and only rc != 0 for staging_prune, and the evidence constructors legitimately accept list mode and any positive older_than_seconds. Spec gap carried into code (11-RESEARCH.md:317) and into the differential oracle written from the same text. Reproduced: retention mode list / keep 99 / days 1 or 3650 and staging mode list / 3600s classify ok; a cycle with both in list mode exits 0 completed and advances last_success."
  artifacts:
    - path: "vicmap_acquire/scheduled.py"
      issue: "Step/STEPS 211-233 carry argv but no expected closing values; _output_is_inconsistent 619-660 lacks mode/policy cross-check; classify_step 729-837 takes no expectation; _run_step call at 1096 has cfg but does not pass it; docstring 19-26"
    - path: "tests/test_scheduled_classify_differential.py"
      issue: "independent oracle hard-codes delete/drop and fixed policy in _closing_event (404-462) and models only staging rc != 0, so it shares the blind spot"
    - path: "tests/test_scheduled.py / tests/test_scheduled_contract.py / tests/test_run_scheduled.py"
      issue: "no wrong-mode or wrong-policy cases; staging_run fixture uses a canned 14d closing under a 30d config"
  missing:
    - "Step gains a closing-expectation callable beside args (retention: mode delete + keep_superseded/report_retention_days/run_retention_days from cfg; staging_prune: mode drop + older_than_seconds = staging_retention_days*86400; batch/completion: nothing)"
    - "classify_step takes the expectation keyword-only, required (or ValueError) for retention and staging_prune; _run_step passes step.closing(cfg)"
    - "_output_is_inconsistent returns True when any expected field differs, mapping to the existing step_output_unrecognised (no new reason code)"
    - "differential oracle: wrong_mode / wrong_policy flags rendered through real constructors, oracle marks them hard step_output_unrecognised, expectation built from oracle literals, HarnessSensitivity mutant and Anchor cases; respect ImportIndependenceTest"
    - "cycle-level UnrecognisedTest cases for each mismatch (last_success None, later steps still run); real prune_artifacts without --yes classifies failed in the contract test; prune_staging N d == N*86400 across bounds; one stub end-to-end case exit 1; zero-candidate and anomaly guards unchanged"
  debug_session: .planning/debug/classifier-ignores-closing-mode-policy.md
