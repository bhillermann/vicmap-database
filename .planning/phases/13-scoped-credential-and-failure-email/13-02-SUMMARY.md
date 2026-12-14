---
phase: 13-scoped-credential-and-failure-email
plan: 02
subsystem: notifications
tags: [failure-email, dedup, notify-state, hints, journal-pointer, standing-actions, fingerprint]
status: complete

requires:
  - phase: 13-01
    provides: notify.compose/assess/fingerprint/render, GraphMailer, notify_failure CLI, evidence _NOTIFY_* closed sets
  - phase: 11-packaged-scheduled-run
    provides: scheduled_state._write_json_atomic, STANDING_MODE precedent, last-run.json standing_actions
provides:
  - "Failure email body with escalated standing actions inside Failures, a separate 'Also outstanding (not failures):' section, a 'What to do:' block of fixed per-code hints and one journalctl pointer (D-237, D-238)"
  - "HINTS, GENERIC_HINT, hint_for: closed-code lookup with ReasonCode remediation fallback and a pinned generic fallback"
  - "notify-state.json (0640, atomic): NotifyState, NotifyStateInvalid, read_notify_state, write_notify_state, decide_send"
  - "notify_failure.main de-dup: suppress repeats within renotify_days, reset on a later healthy run, record state only after a confirmed send, send on any de-dup fault (D-246..D-249, NOTIF-03)"
affects: [13-03, 13-04, 13-05, 13-06]

actuals:
  tokens: 16500
  tasks: 2
  commits: 3

plan_head_before: d2b7192cd33017f64992b9163dd05c7b42e7b818
plan_head_after: b4240e8716945886fe37f0ff670c1672fa5a1df7
commits: 3

tech-stack:
  added: []
  patterns:
    - "fail-open de-dup: a state fault or a bug in decide_send sends rather than silences (D-249, T-13-10)"
    - "pure decision function over injected datetimes, full precision, fixed rule order"
    - "one clock reading serves decision, render and recorded sent_at"
    - "closed-code hint lookup: fixed table, then project remediation hint, then GENERIC_HINT, so later phases' codes degrade gracefully"

key-files:
  created: []
  modified:
    - vicmap_acquire/notify.py
    - notify_failure.py
    - tests/test_notify.py
    - tests/test_repository_policy.py
    - .gitignore

key-decisions:
  - "A sent_at later than the notifier's clock reads as untrustworthy and sends (reason state_unreadable): clock skew can cause at most one extra email (fail-open, recorded in the plan)"
  - "decide_send is wrapped in the CLI so a bug in it still sends with dedup state_unreadable"
  - "A state write failure after a confirmed send exits 1 with outcome sent and failure_code notify_state_write_failed, so the operator sees that de-dup will not hold"
  - "HINTS stays at exactly 24 keys today; ReasonCode values reuse evidence.remediation_hint so the 95 existing codes need no second table"

requirements-completed: [NOTIF-01, NOTIF-03, OPS-05]

coverage:
  - id: D1
    description: "A fresh failure email lists failures first with escalated standing actions inside Failures, and unescalated actions in a separate 'Also outstanding (not failures):' section with code, order ID or scan, and first-seen date"
    requirement: NOTIF-01
    verification:
      - kind: unit
        ref: "tests/test_notify.py#RenderLayoutTest"
        status: pass
    human_judgment: false
  - id: D2
    description: "The body ends with 'What to do:' holding one fixed hint per code and the journal pointer filled with the record's started_at, or the clock minus 24 hours for stale and unknown results"
    requirement: NOTIF-01
    verification:
      - kind: unit
        ref: "tests/test_notify.py#RenderLayoutTest, HintTableTest"
        status: pass
    human_judgment: false
  - id: D3
    description: "A code with no HINTS entry and no ReasonCode hint renders GENERIC_HINT, including a code added to the closed set by a later phase"
    requirement: NOTIF-01
    verification:
      - kind: unit
        ref: "tests/test_notify.py#HintFallbackTest"
        status: pass
    human_judgment: false
  - id: D4
    description: "No hint or pointer carries a path, host, URL, address, report directory name or hand-run command"
    requirement: NOTIF-01
    verification:
      - kind: unit
        ref: "tests/test_notify.py#HintTableTest, RenderLayoutTest.test_a_fresh_failure_renders_both_sections_every_hint_and_the_journal_line"
        status: pass
    human_judgment: false
  - id: D5
    description: "A repeated failure with the same fingerprint is suppressed (no Graph contact, exit 0) until renotify_days after the last confirmed send; the interval and last_success boundaries are exact to the microsecond"
    requirement: NOTIF-03
    verification:
      - kind: unit
        ref: "tests/test_notify.py#DedupDecisionTest, DedupCliTest"
        status: pass
    human_judgment: false
  - id: D6
    description: "A later last_success makes the next failure send at once; no success or recovery email exists"
    requirement: NOTIF-03
    verification:
      - kind: unit
        ref: "tests/test_notify.py#DedupCliTest.test_a_success_after_the_last_send_makes_the_next_failure_send_at_once"
        status: pass
    human_judgment: false
  - id: D7
    description: "Only a confirmed send writes notify-state.json (0640, atomic); a failed send leaves it untouched and exits 1; an unreadable, malformed or future-dated state file still sends"
    requirement: NOTIF-03
    verification:
      - kind: unit
        ref: "tests/test_notify.py#NotifyStateFileTest, DedupCliTest"
        status: pass
    human_judgment: false
  - id: D8
    description: "The fingerprint is invariant under order, duplication, unescalated standing actions and timestamps, and changes with any code, order ID, escalated action or systemd result"
    requirement: NOTIF-03
    verification:
      - kind: unit
        ref: "tests/test_notify.py#FingerprintPropertyTest"
        status: pass
    human_judgment: false
  - id: D9
    description: "The absence of any success or recovery email (D-248, REQUIREMENTS Out of Scope)"
    requirement: NOTIF-03
    verification: []
    human_judgment: true
    rationale: "The notifier is started only by OnFailure=, so the property is structural (no code path sends on success) rather than something a test can assert; 13-06 acceptance confirms a healthy run sends nothing."

duration: 8 min
completed: 2026-12-14
---

# Phase 13 Plan 02: Standing Sections, Hints and De-duplication Summary

**The failure email now carries escalated and not-failure standing actions, one fixed hint per code and a `journalctl` pointer, and a repeated failure with the same fingerprint is suppressed for `renotify_days` through a 0640 `notify-state.json` written only after a confirmed send, resetting on any later healthy run and never silenced by a state fault.**

## Performance

- **Duration:** 8 min
- **Started:** 2026-12-14T06:28Z
- **Completed:** 2026-12-14T06:37Z
- **Tasks:** 2 (1 tracer, 1 TDD auto)
- **Files modified:** 5 (0 created, 5 modified)

## Accomplishments

- `render` gained the D-237 layout: escalated standing actions inside "Failures:" (`- <code> <ORDER_ID or scan> escalated, first seen <date or unknown>`), a separate "Also outstanding (not failures):" section for unescalated ones, each list capped at 50 with an "and n more" line, then "What to do:" with one hint per distinct code and the journal pointer.
- `HINTS` (24 fixed keys), `GENERIC_HINT` and `hint_for`: table first, then the project's own `remediation_hint` for a `ReasonCode` value, then the generic fallback. A code a later phase adds renders the generic hint until it gets an entry.
- `decide_send` applies the D-246..D-249 rules in a fixed order at full microsecond precision; `read_notify_state`/`write_notify_state` mirror the `standing.json` reader and writer (bounded, duplicate-key and NaN refusing, closed key set, atomic, 0640).
- `notify_failure.main` takes one clock reading, decides before any Graph contact, suppresses repeats (exit 0, `outcome: suppressed`, no `GraphMailer` built), records state only after `send` returned `True`, and still sends when the state is unreadable, malformed, future-dated, or `decide_send` itself raises.
- `.gitignore` and `RepositoryScheduledStateIgnoreTest` cover `notify-state.json` and `.notify-state.*.tmp`.

## Rendered fresh body (placeholder values, from `RenderLayoutTest`)

Subject: `[vicmap-database work] Scheduled run failed: held_for_review`

```
The vicmap-database scheduled run failed.

Outcome: failed, exit 1
systemd: exit-code, status 1
Last success: none recorded

Failures:
- held_for_review
- standing_action_escalated
- order OK0VUZ
- awaiting_operator_zip OK0VUZ escalated, first seen 2026-11-20

Also outstanding (not failures):
- awaiting_operator_zip K7XG2P, first seen 2026-12-01
- unclassified_mail scan, first seen unknown

What to do:
- awaiting_operator_zip: Put the order's zip into the drop folder; the next run ingests it.
- held_for_review: An order is held for review; review it before the next run retries.
- standing_action_escalated: A standing action waited too long and is now a failure; see the entries above.
- unclassified_mail: Mail arrived that the run could not classify; review the mailbox.
- Journal: journalctl -u vicmap-database --since "2026-12-04 01:02:03 UTC"
```

## Task Commits

1. **Task 1: Tracer, standing sections, hints and journal pointer** - `f924a71` (feat)
2. **Task 2: De-duplication** - `013b8bb` (test, RED) then `b4240e8` (feat, GREEN)

**Plan metadata:** recorded in the docs commit that follows this file.

## RED evidence (Task 2, tdd="true")

- Command: `python -m unittest tests.test_notify tests.test_repository_policy` against the test commit `013b8bb` before any implementation change: 124 tests, 29 failures and 57 errors (before rows were counted per subTest).
- Target `tests.test_notify.DedupCliTest.test_the_first_failure_sends_with_no_state_and_records_it` failed on its planned assertion (`dedup` was `not_checked`, no state file written). `gsd_run check tdd-red-evidence` returned `RED_EVIDENCE_OK` (`target_test_failed`).
- Semantic assessment: the target ran and failed because de-dup did not exist. The errors come from tests that name symbols which did not exist yet (`decide_send`, `NotifyState`, `read_notify_state`, ...); they are missing-symbol faults and are not counted as RED evidence. The gitignore probes failed on their planned `git check-ignore` assertion.
- Passed at birth, by design: `FingerprintPropertyTest` (the fingerprint was built in 13-01; the rows pin its D-246 edges).

Behaviour bullet to test map (Task 2):

| Behaviour | Test |
|---|---|
| decide_send reasons and rule order | `DedupDecisionTest.test_the_rows_of_the_decision_table` |
| exactly 3 days sends, 1 microsecond less suppresses | `DedupDecisionTest` rows, `DedupCliTest.test_exactly_the_interval_sends_and_one_microsecond_less_suppresses` |
| last_success equal to sent_at holds, +1 microsecond resets | `DedupDecisionTest` rows, `DedupCliTest.test_a_success_equal_to_the_last_send_does_not_reset`, `test_a_success_one_microsecond_after_the_last_send_resets` |
| repeat suppressed, exit 0, no Graph contact | `DedupCliTest.test_a_repeat_within_the_interval_is_suppressed_with_no_graph_contact` |
| failed send leaves state byte-identical (or absent), next failure sends | `DedupCliTest.test_a_failed_send_leaves_no_state_and_the_next_failure_sends`, `test_a_failed_send_leaves_an_existing_state_byte_identical` |
| corrupt, oversize, duplicate-key, future-dated state still sends and is repaired | `DedupCliTest.test_an_unreadable_malformed_or_future_state_still_sends_and_is_repaired`, `NotifyStateFileTest.test_every_malformed_file_raises_notify_state_invalid` |
| StateWriteFailed after a True send | `DedupCliTest.test_a_state_write_failure_after_a_send_exits_1_naming_it`, `test_a_directory_where_the_state_file_belongs_still_sends_then_fails_the_write` |
| 0640, canonical JSON, 64-hex fingerprint, microsecond UTC sent_at | `NotifyStateFileTest.test_a_written_state_round_trips_in_canonical_form_at_0640`, `DedupCliTest.test_the_first_failure_sends_with_no_state_and_records_it` |
| D-246 edges | `FingerprintPropertyTest` |
| two stale timeouts de-dup whatever the stale files held | `DedupCliTest.test_two_stale_timeouts_dedup_whatever_the_stale_files_held` |

## Files Created/Modified

- `vicmap_acquire/notify.py` - hints, standing sections, journal pointer in `render`; `notify-state.json` reader and writer; `decide_send`
- `notify_failure.py` - de-dup decision before the send, state write after a confirmed send, docstring
- `tests/test_notify.py` - `RenderLayoutTest`, `HintFallbackTest`, `HintTableTest`, `DedupDecisionTest`, `NotifyStateFileTest`, `DedupCliTest`, `FingerprintPropertyTest`
- `tests/test_repository_policy.py` - two more probed state files
- `.gitignore` - `notify-state.json`, `.notify-state.*.tmp`

## Decisions Made

See `key-decisions` above. The assumption-delta decision stands: the fallback is a property of the lookup, pinned by `HintFallbackTest` with a code patched into `_SCHEDULED_FAILURE_CODES`.

## Deviations from Plan

### Auto-fixed Issues

**1. [Rule 1 - Bug] 13-01 test fixtures collided with the new journal line**
- **Found during:** Task 1
- **Issue:** `TrustDecisionTest` asserted that the date `2026-12-03` (the fixture's `last_success` day) never appears in the stale and unknown bodies. The new journal pointer for a stale or unknown result is "now minus 24 hours", which is also `2026-12-03`. Another test asserted the "and 10 more orders" line was the last line.
- **Fix:** The needle became the time part of the fixture success (`22:30:05`), which cannot collide with the pointer; the 50-order test now asserts the count line directly follows the last listed order.
- **Files modified:** `tests/test_notify.py`
- **Commit:** `f924a71`

**Total deviations:** 1 auto-fixed (1 test-fixture collision). **Impact:** none on behaviour; the intent of both assertions is preserved.

## Observation for the verifier (not a deviation)

Two existing `ReasonCode` remediation hints name the project: `pub_generation_ambiguous` ("inspect vicmap and vicmap audit ...") and `zip_drop_dir_not_configured` ("... vicmap toml"). The plan decided that `ReasonCode` values reuse `evidence.remediation_hint`, and its charset and forbidden-substring rules (no `/`, `@`, `://`, `sudo`, `systemctl`, `journalctl`, no packaged CLI name) are met, so both render as written. They are the closest thing in the email to a command or file name. If that is unwanted, give those two codes an entry in `HINTS` (the frozen-key test `HintTableTest.test_the_key_set_is_the_frozen_snapshot` would then need the new keys). `HintTableTest` bans the word "vicmap" in the fixed table but allows it in the `ReasonCode` branch for this reason.

## Authentication Gates

None. No live Graph call was made; every send went to a fake account factory.

## Issues Encountered

None.

## Known Stubs

None.

## Threat Flags

None. `notify-state.json` (T-13-11) and the rendered pointers (T-13-08) are in the plan's threat model.

## Verification

- `python -m unittest tests.test_notify tests.test_repository_policy tests.test_scheduled_state tests.test_run_scheduled tests.test_packaged_smoke tests.test_scheduled_config`: 318 tests OK
- Acceptance greps: `Also outstanding (not failures):` 2 (baseline 0), `GENERIC_HINT` 4 (>= 2), `class HintFallbackTest` 1, `def decide_send` 1, `notify-state.json` in `.gitignore` 1, `notify-state` in `tests/test_repository_policy.py` 2, `write_notify_state` in `notify_failure.py` 1
- `git check-ignore -v notify-state.json .notify-state.x.tmp`: both ignored by the new patterns

## Next Phase Readiness

Ready for 13-03: the notifier's behaviour is complete (body, hints, pointer, de-dup, state). The independent-oracle plan can now be written against `render`, `decide_send` and the closed `notify_finished` line. 13-04 must make the config-root directory writable for the service user so `notify-state.json` can be written (a failed write exits 1 with `notify_state_write_failed` and de-dup then does not hold).

## Self-Check: PASSED

- Files modified exist: `vicmap_acquire/notify.py`, `notify_failure.py`, `tests/test_notify.py`, `tests/test_repository_policy.py`, `.gitignore`
- Commits exist on HEAD: `f924a71`, `013b8bb`, `b4240e8`
- TDD gate: `test(13-02)` commit `013b8bb` precedes `feat(13-02)` commit `b4240e8`
