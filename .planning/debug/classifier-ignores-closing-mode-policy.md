---
status: diagnosed
trigger: "UAT Test 2 / gap G-11-2b (review warning WR-02): The classifier rejects a retention or staging_prune closing event whose mode or policy values disagree with what the cycle requested"
created: 2026-12-07T00:00:00Z
updated: 2026-12-07T00:00:00Z
goal: find_root_cause_only
bug_class: Bohrbug (deterministic; same closing event always classifies the same way)
---

## Current Focus

hypothesis: CONFIRMED. classify_step / _output_is_inconsistent check a closing event's shape (constructor round trip) and its internal consistency (return code, record count, per-status counts) but are never told what the cycle asked for, so a retention or staging_prune closing event with the wrong mode or policy values is a valid, clean, exit-0 event and classifies ok.
test: real prune_artifacts.main in a temp tree with and without --yes; fake-runner cycle with mismatching closing events; prototype of the fix monkeypatched in-process (no source edit) run against the real events and the existing suites
expecting: n/a (done)
next_action: return ROOT CAUSE FOUND to caller (diagnosis only; no source or test edits)

reasoning_checkpoint:
  hypothesis: "A retention or staging_prune step that did not do what was requested is classified ok because (1) the classifier's only per-step rows for these two steps are 'closing event present, rc 0, no failure line' (research F2 row, 11-RESEARCH.md:317) plus 'staging_prune rc != 0 is inconsistent', (2) classify_step(step, run, *, terminated) has no parameter carrying the requested mode/policy, and (3) the evidence constructors accept mode list as well as delete/drop and any positive older_than_seconds, so list-mode output is a valid, exit-0 closing event of the same child."
  confirming_evidence:
    - "Real prune_artifacts.main in a temp tree: WITHOUT --yes it exits 0 with closing mode=list and classify_step('retention') returns ok; WITH --yes mode=delete, also ok"
    - "classify_step today returns ok for retention mode=list, keep_superseded=99, report_retention_days=1, run_retention_days=3650 and staging mode=list, older_than_seconds=3600 and 30d"
    - "Whole fake-runner cycle with retention mode=list and staging mode=list: exit 0, outcome completed, all four steps ok, last_success advanced"
    - "Prototype comparing closing[field] != expected on the believed closing event flips all eight mismatches to failed/step_output_unrecognised, whole cycle exit 1 / failed / last_success null, and leaves the live closing examples, the anomaly case and both lock stand-downs unchanged"
  falsification_test: "If the prototype also flipped a legitimate event (live zero-candidate retention/staging lines, anomaly, lock skip) or the existing cycle-level suites failed, the cross-check would not be safe to add. It did not: 257 existing cycle-level tests pass with the prototype patched in."
  fix_rationale: "The mode/policy fields are the only thing separating a no-op preview from a real prune in the child's output; the cross-check must compare them with the values the cycle requested, and only the cycle (the Step row / ScheduledConfig it already holds in _run_step) knows those values."
  blind_spots: "Real prune_staging was not run (needs a database; forbidden). Its closing fields are taken from prune_staging.py source (mode drop/list from args.yes, older_than_seconds=int(timedelta.total_seconds())) and the SuccessEvent constructor. TOCTOU between the parent's preflight load of [scheduled] and the retention child's own load is a millisecond window (retention is step 1) and fails closed."
  candidate_causes:
    - "code: missing cross-check in classify_step/_output_is_inconsistent (CONFIRMED)"
    - "spec/design: 11-RESEARCH.md F2 defined the retention/staging rows as presence-only; the differential oracle was derived from that same text and shares the blind spot (CONFIRMED as contributing, not independent)"
    - "config/environment: a STEPS edit dropping --yes, or a child ignoring [scheduled] (e.g. reading another config), is the trigger, not a defect today"
  and_gate: "no. The missing comparison alone is sufficient; the argv or child drift is only the trigger."

## Symptoms

expected: classify_step treats a retention closing event (artifact_retention_finished) whose mode is not "delete", or whose keep_superseded / report_retention_days / run_retention_days differ from the loaded [scheduled] config, as a hard failure (inconsistent output); likewise a staging_prune_finished whose mode is not "drop" or whose older_than_seconds != staging_retention_days * 86400. The cycle must then not report completed nor advance last_success.
actual: A retention closing line with mode list or wrong keep/day values, or staging_prune_finished with mode list or wrong older_than_seconds, is classified ok and advances last_success, so a dropped --yes or a child ignoring config would silently stop pruning.
errors: None reported
reproduction: UAT Test 2 (code-review finding WR-02)
started: Discovered during code review of phase 11; user chose to fix during UAT

## Eliminated

- hypothesis: "A legitimate retention or staging_prune run (stand-down, zero candidates, anomaly) would be misclassified by a mode/policy cross-check"
  evidence: "Stand-down (batch_lock_held or batch_lock_unavailable) raises _Stopped/_PruneStopped before any stdout, so there is no closing event: stdout empty, one stderr failure line, rc 1; the A1 skip rule (scheduled.py:770-778) returns 'skipped' before _output_is_inconsistent is reached. Zero candidates still prints the closing line with mode delete/drop and the configured policy (mode comes from args.yes, not from the candidates). Anomaly prints the closing line with mode delete and policy plus a retention_anomaly stderr line. Prototype leaves all three unchanged."
  timestamp: 2026-12-07
- hypothesis: "The evidence constructors already reject the wrong mode/policy"
  evidence: "artifact_retention_finished only requires mode in {list, delete} and _require_count on the policy fields (evidence.py:2037-2042); staging_prune_finished only requires mode in {list, drop} and a positive int older_than_seconds (1898, 1906-1911). The constructors cannot know the requested value; list-mode events are valid by design."
  timestamp: 2026-12-07
- hypothesis: "A new failure reason code is required to report this"
  evidence: "classify_step already maps every 'closing event contradicts the run' case to step_output_unrecognised (scheduled.py:827-828); it is in evidence._SCHEDULED_FAILURE_CODES (evidence.py:821-833) and is already accepted by run_finished and last-run.json validation. See Resolution.reason_code."
  timestamp: 2026-12-07

## Evidence

- timestamp: 2026-12-07
  checked: scheduled.py STEPS (211-233), classify_step (729-837), _output_is_inconsistent (619-660), _believed (568-578), _rebuild_success (493-565)
  found: "STEPS rows are Step(name, script, args(cfg)): retention -> ('--yes',), staging_prune -> ('--older-than', f'{cfg.staging_retention_days}d', '--yes'). _rebuild_success passes mode and the policy fields straight into the constructors; _believed only proves the rebuilt event equals what was parsed. _output_is_inconsistent has per-step rows for batch and completion and exactly one for staging_prune (rc != 0); retention has none; neither looks at mode or policy fields. classify_step(step, run, *, terminated=False) has no cfg or expectation parameter."
  implication: "Root cause location. Nothing in the classifier can say 'the child did not do what I asked'."

- timestamp: 2026-12-07
  checked: Where cfg is available
  found: "The single production caller of classify_step is _run_step (scheduled.py:1096). _run_step already receives cfg (ScheduledConfig, parameter at 1058) and uses it to build argv via step.args(cfg) (1067-1073). cfg originates in _execute: preflight() -> load_scheduled_config(config_path) (1207) -> checked.scheduled (1291, 1315). classify_step itself does not receive it."
  implication: "Threading the expectation is a one-line change at 1096 plus a parameter on classify_step; no new loading and no new file read."

- timestamp: 2026-12-07
  checked: prune_artifacts.py:139-152 and prune_staging.py:182-188
  found: "Retention closing fields: mode = 'delete' if args.yes else 'list'; keep_superseded / report_retention_days / run_retention_days echo load_scheduled_config(args.config). Staging closing: mode = 'drop' if args.yes else 'list'; older_than_seconds = int(args.older_than.total_seconds()); with '<N>d' that is exactly N*86400, and ScheduledConfig bounds staging_retention_days to 1..3650 (config.py:80) which equals prune_staging's own 1h..3650d bound, so every valid configured value is accepted by the child and echoes exactly N*86400."
  implication: "The expected values are exactly mode delete/drop and the three [scheduled] ints / staging_retention_days*86400. No tolerance or rounding is needed."

- timestamp: 2026-12-07
  checked: Real prune_artifacts.main in-process, temp tree with a copy of vicmap.toml (scratchpad wr02_real_child.py; no real tree touched)
  found: |
    [scheduled] loaded = keep_superseded 2, report 90, staging 14, run 14, escalation 14
    --yes  : rc 0, closing mode "delete", 2/90/14 -> classify_step today: ok
    (none) : rc 0, closing mode "list",   2/90/14 -> classify_step today: ok
  implication: "A dropped --yes is a real, reproducible scenario: the actual child exits 0 with a clean list-mode closing line and the classifier calls it healthy."

- timestamp: 2026-12-07
  checked: classify_step on mismatching events and whole cycle (scratchpad wr02_repro.py, fake runner, temp config)
  found: |
    Part 1 (today): retention mode=list, keep_superseded=99, report_retention_days=1, run_retention_days=3650 -> ok; staging mode=list, older_than_seconds=3600, 30d -> ok.
    Part 2: retention mode=list + staging mode=list through run_cycle -> exit 0, outcome completed, steps all ok, last_success advanced.
  implication: "Reproduced both families, at step level and cycle level."

- timestamp: 2026-12-07
  checked: PROTOTYPE of the fix, monkeypatched in the scratch process only (compare closing[field] != expected inside _output_is_inconsistent; cfg threaded via _run_step)
  found: |
    All eight mismatching events -> failed, failure_codes ('step_output_unrecognised',).
    Unchanged: retention OK, retention live zero-candidate (delete, 2/90/14, reviewed 137), staging OK, staging live (drop, 1209600), retention anomaly -> failed ('retention_anomaly',), retention and staging lock stand-down -> skipped ('batch_lock_held',).
    Cycle with the two mismatching steps: exit 1, outcome failed, last_success None, failure_codes ['step_output_unrecognised'], steps [retention failed, batch ok, completion ok, staging_prune failed] (later steps still run, RUN-01 intact).
  implication: "The cross-check is safe for every legitimate shape and produces the required hard failure."

- timestamp: 2026-12-07
  checked: Blast radius, prototype patched into the existing cycle-level suites (scratchpad wr02_blast_radius.py)
  found: "tests.test_scheduled + test_run_scheduled + test_scheduled_config + test_scheduled_state: 257 tests, all OK with the prototype. Baseline of test_scheduled + classify_differential + contract: 140 tests OK before any change. Canned retention (2/90/30) and staging (14d) fixtures already match the test configs' [scheduled] defaults (_SCHEDULED_DEFAULTS run 30, staging 14; shipped vicmap.toml run 14, used by test_scheduled_config and the contract test). One latent mismatch: test_scheduled.StepOrderTest.test_the_staging_age_follows_the_configured_retention_days runs a staging_retention_days=30 subTest with the canned 14d closing; it asserts only argv so it still passes, but its fixture would then disagree with its own config."
  implication: "Existing suites tolerate the check; only direct classify_step callers need the new argument."

- timestamp: 2026-12-07
  checked: Design provenance
  found: "11-RESEARCH.md:317 defined 'retention / staging_prune: rc 0 + closing event and no failure event -> ok'. 11-04-PLAN.md:118 lists the consistency pre-checks (rebuild, overflow, exactly one closing, record counts, rc/result pairing) and none concern mode or policy. 11-03-PLAN.md:27 states the contract that without --yes the closing line carries mode list, i.e. list mode is a documented valid output."
  implication: "Spec gap carried into code, not an implementation slip. The differential oracle (tests/test_scheduled_classify_differential.py) was written from the same text, hard-codes mode delete/drop and 2/90/30 and 14*86400 in its renderer, and models only 'staging_prune rc != 0' as a contradiction, so it shares the blind spot (see Resolution.tests_to_change)."

- timestamp: 2026-12-07
  checked: Sibling WR-01 diagnosis (.planning/debug/standdown-overwrites-last-run.md) vs this fix
  found: "WR-01 touches run_cycle (1383-1406) and _conclude (1434-1496) and the Pitfall 10 docstring (128-130). WR-02 touches Step/STEPS (211-233), _output_is_inconsistent (619-660), classify_step (729-837), the _run_step call (1056-1096) and the fail-closed wording of the module docstring (19-26). No shared function or hunk."
  implication: "Independent edits in the same file; either order works. Test overlap only in tests/test_scheduled.py (different classes) and tests/test_run_scheduled.py."

## Resolution

root_cause: |
  The classifier validates a retention or staging_prune closing event only for shape (vicmap_acquire/scheduled.py:568-578, rebuild through its own constructor, equal to the parsed object) and for internal consistency with the return code and records (619-660). It is never told what the cycle requested: classify_step(step, run, *, terminated=False) (729) takes no config or expectation, _output_is_inconsistent has no row for retention and only 'rc != 0' for staging_prune, and the evidence constructors accept mode list as well as delete/drop and any positive older_than_seconds (evidence.py:2037-2042, 1898-1911) because list-mode output is a documented valid result of the same children (without --yes they exit 0 with a clean closing line, verified against the real prune_artifacts.main). So a closing line whose mode is list, or whose keep_superseded / report_retention_days / run_retention_days / older_than_seconds differ from the loaded [scheduled] values, satisfies every existing check, classifies ok, and the cycle reports completed and advances last_success while nothing was pruned. The requested values exist only in the cycle (STEPS argv built from ScheduledConfig in _run_step, 1067-1073) and never reach the classifier. This is a design gap: 11-RESEARCH.md:317 specified the retention/staging rows as 'closing event present, rc 0, no failure line', and the differential oracle was written from the same text.
fix: (not applied - diagnosis only)
verification: (n/a)
files_changed: []
reason_code: |
  Today an inconsistency maps to the closed code step_output_unrecognised (a scheduled failure code, not a ReasonCode): classify_step adds it whenever `inconsistent` is true (scheduled.py:827-828), the step outcome is failed, aggregate gives outcome failed / exit 1 / advance_last_success False, and the code is already in evidence._SCHEDULED_FAILURE_CODES (evidence.py:821-833), so run_finished and last-run.json accept it with no vocabulary change. No new reason is required, and reusing it keeps this a pure classifier change. A dedicated code (for example step_policy_mismatch) would give a sharper last-run.json, but costs: adding it to evidence._SCHEDULED_FAILURE_CODES, the literal set pinned in tests/test_evidence.py:3808-3811, scheduled_state (derived automatically), the differential oracle's expected codes, and the docstring table. Recommend reuse; flag the new code as optional.
suggested_fix_direction: |
  1. Put the expectation next to the argv it explains. Extend Step (scheduled.py:211-218) with a second callable, for example `closing: Callable[[ScheduledConfig], Mapping[str, object]]`, defaulting to "nothing to check" for batch and completion. Retention row: {"mode": "delete", "keep_superseded": cfg.keep_superseded, "report_retention_days": cfg.report_retention_days, "run_retention_days": cfg.run_retention_days}. staging_prune row: {"mode": "drop", "older_than_seconds": cfg.staging_retention_days * 86400}. One table edit then changes argv and expectation together. (Alternative from the review: pass cfg itself to classify_step and keep a step-keyed table inside it; that duplicates the argv knowledge.)
  2. Give classify_step a keyword-only parameter carrying that mapping and make _run_step (call at 1096) pass `step.closing(cfg)`. Do not let omission silently skip the check for retention and staging_prune: raise ValueError (like the existing unknown-step guard at 750) if those steps are classified without an expectation, or make the parameter required.
  3. In _output_is_inconsistent, after `closing = closings[0]` (line 636), return True when any expected field differs (`closing[field] != want`). Comparison by != is safe: the constructors already reject bool and non-int. Place it in _output_is_inconsistent, not as a new branch after `trusted`, so the existing path yields failed + step_output_unrecognised, no standing, no anomaly read.
  4. Do not add other cross-checks: deleted_count < candidate_count is legitimate (kept_changed), and a stand-down never reaches this code (A1 skip rule runs first at 770-778).
  5. Amend the module docstring wording at lines 19-26 ("the return code must agree with the closing event") to include "and the mode and policy the cycle requested".
tests_to_change: |
  tests/test_scheduled_classify_differential.py (independent oracle; it imports only classify_step, aggregate, StepRun from scheduled and SuccessEvent, SafeFailure, ReasonCode from evidence, enforced by ImportIndependenceTest, and must not import config):
    - The oracle shares the blind spot: _closing_event (404-462) hard-codes mode delete/drop, 2/90/30 and 14*86400 and _oracle_step (554-652) only treats 'staging_prune rc != 0' as a contradiction. Add two shape flags to SHAPE_FLAGS (for example wrong_mode and wrong_policy), valid only for retention and staging_prune (extend _valid, 283-315), rendered through the real constructors into a mismatching closing (retention list mode needs deleted_count 0 and deleted_bytes 0 because the constructor forbids otherwise; wrong policy changes one field at a time), and make _oracle_step set contradiction = True for them (hard, step_output_unrecognised, no standing, no observed). ALL_FLAGS picks them up so test_every_flag_and_state_is_exercised and the enumeration and fuzz tests exercise them.
    - Every call to the classifier gains the expectation argument, supplied from the oracle's OWN literals (its own 'delete'/'drop' strings, its own 86400 multiplier, its own 2/90/30/14 policy dict), never from scheduled: lines 722, 902 (_key_type), 913, 1134 (AnchorTest.both) and the `weakened` wrapper at 1216 (must forward the new parameter). If the interface is cfg-shaped, pass a stdlib types.SimpleNamespace with the five ScheduledConfig attributes; importing vicmap_acquire.config is forbidden by test_no_other_vicmap_acquire_module_is_imported. If a new type is exported from scheduled instead, _ALLOWED_SCHEDULED_IMPORTS (1237) must widen by exactly that name, and any new private helper or table (the Step expectation table, the comparison helper) should be added to _FORBIDDEN_NAMES (1239-1259).
    - Add a HarnessSensitivityTest mutant: a classifier that ignores mode and policy must produce a nonzero 'classify' disagreement count, so a zero on the real code means agreement, not a blind harness.
    - Add AnchorTest cases in the decision text's words: a retention list-mode closing is hard; a staging closing with the wrong older_than_seconds is hard; a lock stand-down (lock_only) is still skipped.
  tests/test_scheduled.py: add to UnrecognisedTest (857) cycle-level cases via assertUnrecognised for each of retention mode list, keep_superseded, report_retention_days, run_retention_days and staging mode list, older_than_seconds, plus asserts last_success None and later steps still run; make staging_run (252) take a `days` argument and tighten StepOrderTest.test_the_staging_age_follows_the_configured_retention_days (390) to also assert the cycle is completed for days 14 and 30 (today its 30-day subTest feeds a 14d closing and would silently disagree). Add guards that a zero-candidate retention/staging closing and a retention anomaly keep their current classification.
  tests/test_scheduled_contract.py: RetentionContractTest passes the expectation derived from load_scheduled_config(self.config) at each classify_step call (815, 831, 852, 866, 881); add a real-CLI case running prune_artifacts.main WITHOUT --yes (rc 0, closing mode list) that must classify failed, which is the dropped --yes scenario proven against the real child. PruneStagingContractTest cannot run a real closing (needs a database); add a pure contract assertion that int(prune_staging._older_than(f"{n}d").total_seconds()) == n * 86400 for n in the ScheduledConfig bounds so the classifier's formula cannot drift from the child's units.
  tests/test_run_scheduled.py: stubs _retention_lines (110) and _staging_prune_lines (184) already match SCHEDULED_DEFAULTS; add one stub-script end-to-end case whose retention stub prints mode list and expects exit 1 / step_output_unrecognised. The two keep_superseded=-1 tests (609, 1241) fail at preflight and run no step, so they are unaffected.
  tests/test_scheduled_config.py (_healthy_events at 262): retention run_retention_days=14 and staging 14d match the shipped config it uses; unaffected. tests/test_scheduled_standing_differential.py: forbids classify_step by name; unaffected.
