---
phase: 13-scoped-credential-and-failure-email
plan: 01
subsystem: notifications
tags: [failure-email, graph, last-run, invocation-id, systemd-monitor, closed-vocabulary]
status: complete

requires:
  - phase: 11-packaged-scheduled-run
    provides: last-run.json schema v1, build_last_run/write_last_run, run_finished line, closed evidence sets
  - phase: 12-nixos-module
    provides: packaged CLI naming (D-212), wrapper CLI count pins, vicmap.toml as the one non-secret policy file
provides:
  - "last-run.json carries invocation_id (D-240), additive with no schema bump; readers accept the 11-key and 12-key files"
  - "scheduled_state.parse_last_run: strict one-pass reader (no partial trust) returning LastRunRecord or raising LastRunInvalid"
  - "vicmap_acquire/notify.py: read_monitor, assess, fingerprint, render, compose, read_record_bytes and the send-only GraphMailer"
  - "notify_failure.py CLI, packaged as bin/vicmap-notify-failure, one notify_finished journal line, exit 0 sent / 1 failed"
  - "[notify] loader (load_notify_config / NotifyConfig) refusing the sending mailbox, display names, CR/LF, duplicates, bad label and days"
  - "evidence _NOTIFY_* closed sets and SuccessEvent.notify_finished, disjoint from ReasonCode (count still 95)"
affects: [13-02, 13-03, 13-04, 13-05, 13-06]

actuals:
  tokens: 26500
  tasks: 3
  commits: 4

plan_head_before: c379e1a998b08ca6c06d1d753de8bf0eedfd66d6
plan_head_after: 4fd667eee2699d3b1e9368462446ca5ea3e68b6e
commits: 4

tech-stack:
  added: []
  patterns:
    - "trust decision as a total function: fresh / stale / unknown_result, any parse fault reads as no record"
    - "re-validate by rebuild: parse_last_run rebuilds the payload through build_last_run and requires equality with the document"
    - "fail-open composition: an out-of-bounds render falls back to the no-record, no-MONITOR result_unknown email"
    - "send result checked with `is True`: the O365 SDK returns False/RuntimeError instances instead of raising"

key-files:
  created:
    - vicmap_acquire/notify.py
    - notify_failure.py
    - tests/test_notify.py
  modified:
    - vicmap_acquire/scheduled_state.py
    - vicmap_acquire/scheduled.py
    - vicmap_acquire/evidence.py
    - vicmap_acquire/config.py
    - flake.nix
    - nix/checks.nix
    - nix/operator-wrapper.nix
    - vicmap.toml
    - tests/test_scheduled_state.py
    - tests/test_run_scheduled.py
    - tests/test_packaged_smoke.py

key-decisions:
  - "D-240 implemented as an additive twelfth key; LAST_RUN_LEGACY_KEYS keeps the first failure after upgrade able to read last_success"
  - "A record with any order ID (failed, standing or step) that is not [A-Z0-9]{6} is untrusted as a whole: stale with no last_success (A6, Pitfall 10)"
  - "Step order IDs are included in the strict-ID check, not only failed and standing ones, so 'whole record re-validates' holds"
  - "compose catches only bound violations (falls back); notify_failure.main wraps compose in a second fail-open fallback, so a bug in composition still sends"
  - "request_retries=0 and timeout=30 are passed to the O365 Account so the SDK never re-sends after a 5xx (A5); verified offline that Account keeps both"

requirements-completed: [OPS-05, NOTIF-01, NOTIF-02]

coverage:
  - id: D1
    description: "run_scheduled stamps systemd's INVOCATION_ID into last-run.json (null when absent or malformed); both readers accept the 11-key and 12-key file"
    requirement: OPS-05
    verification:
      - kind: unit
        ref: "tests/test_run_scheduled.py#test_last_run_json_carries_the_systemd_invocation_id"
        status: pass
      - kind: unit
        ref: "tests/test_scheduled_state.py#KeySetPinTest, BuildLastRunTest, ReadLastSuccessTest, ParseLastRunTest"
        status: pass
    human_judgment: false
  - id: D2
    description: "A fresh failed record becomes exactly one plain-text email through GraphMailer: all recipients in To, body_type Text, save_to_sent_folder False, sent as the [mailbox] address, exact subject, exit 0"
    requirement: NOTIF-02
    verification:
      - kind: unit
        ref: "tests/test_notify.py#NotifyTracerTest, SenderIsMailboxTest"
        status: pass
    human_judgment: false
  - id: D3
    description: "A send result that is False, None, a RuntimeError instance or a raised exception is notify_send_failed with exit 1"
    requirement: OPS-05
    verification:
      - kind: unit
        ref: "tests/test_notify.py#GraphMailerTest.test_anything_but_true_is_a_failed_send"
        status: pass
    human_judgment: false
  - id: D4
    description: "Stale, missing, malformed, unknown-version and result-unknown cases still email generically, leaking nothing from a stale record except a validated last_success"
    requirement: NOTIF-01
    verification:
      - kind: unit
        ref: "tests/test_notify.py#TrustDecisionTest"
        status: pass
    human_judgment: false
  - id: D5
    description: "The [notify] loader refuses the mailbox (any case), display names, CR/LF, >10 or 0 recipients, duplicates, bad label and renotify_days outside 1..365 as config_invalid"
    requirement: NOTIF-02
    verification:
      - kind: unit
        ref: "tests/test_notify.py#NotifyConfigTest"
        status: pass
    human_judgment: false
  - id: D6
    description: "vicmap-notify-failure is packaged, starts under env -i from a non-repository directory and fails closed without a [notify] table; the wrapper dispatches it"
    requirement: OPS-05
    verification:
      - kind: integration
        ref: "tests/test_packaged_smoke.py#PackagedNotifyFailureTest"
        status: pass
      - kind: integration
        ref: "nix build .#checks.x86_64-linux.operator-wrapper .#checks.x86_64-linux.settings-merge --no-link"
        status: pass
    human_judgment: false
  - id: D7
    description: "The email actually reaches an inbox through the scoped credential"
    requirement: NOTIF-02
    verification: []
    human_judgment: true
    rationale: "Real Graph delivery needs the live scoped registration; 13-06 owns the live acceptance run. This plan proves the request shape against a fake account only."

duration: 11 min
completed: 2026-12-14
---

# Phase 13 Plan 01: Scoped Credential and Failure Email, Python side Summary

**A failed scheduled run's own `last-run.json`, bound to systemd's `INVOCATION_ID`, becomes exactly one closed-vocabulary plain-text email sent send-only through `GraphMailer` (`saveToSentItems=false`), with the packaged `vicmap-notify-failure` CLI, a strict `[notify]` loader and a no-partial-trust decision table.**

## Performance

- **Duration:** 11 min
- **Started:** 2026-12-14T06:15:46Z
- **Completed:** 2026-12-14T06:27Z
- **Tasks:** 3 (1 tracer, 1 auto, 1 TDD auto)
- **Files modified:** 14 (3 created, 11 modified)

## Accomplishments

- `run_scheduled` stamps `INVOCATION_ID` (32 lowercase hex, else `null`) into `last-run.json` as an additive twelfth key. `read_last_success` and the new strict `parse_last_run` accept both the Phase 11/12 eleven-key file and the new file, so the first failure after an upgrade keeps `last_success`.
- `vicmap_acquire/notify.py` holds the whole decision: `read_monitor` (closed sets for `MONITOR_*`), `assess` (fresh / stale / unknown_result), `fingerprint` (D-246), `render` and `compose` (subject and body from re-validated values only), `read_record_bytes`, and a `GraphMailer` that has no base class and checks `send(...) is True`.
- `notify_failure.py` prints exactly one `notify_finished` line (no recipient, mailbox, label or URL), exits 0 on a confirmed send and 1 on `notify_send_failed` or `notify_config_invalid`; a bug in composition falls back to the generic email.
- Trust decision hardened: strict six-character order IDs, a 50-order listing cap with an "and N more orders" line, label re-validation, and a printable-ASCII, 200-line, 160-character bound with a `result_unknown` fallback.
- Packaged as `bin/vicmap-notify-failure` (14 binaries, 13 wrapper CLIs) and documented as a commented `[notify]` block in `vicmap.toml`.

## Task Commits

1. **Task 1: Tracer, a fresh failed record becomes one email** - `e148dbf` (feat)
2. **Task 2: Package vicmap-notify-failure, document [notify]** - `1adbe13` (feat)
3. **Task 3: Strict inputs and the trust decision table** - `683ceae` (test, RED) then `4fd667e` (feat, GREEN)

**Plan metadata:** recorded in the docs commit that follows this file.

## RED evidence (Task 3, tdd="true")

- Command: `python -m unittest tests.test_notify` against the test commit `683ceae` before any `notify.py` change: 53 tests, 39 failures, 1 error.
- Target `tests.test_notify.TrustDecisionTest.test_more_than_fifty_failed_orders_list_fifty_then_a_count` failed on its planned assertion (the 50-line list differed from a 60-line list). `gsd_run check tdd-red-evidence` returned `RED_EVIDENCE_OK` (`target_test_failed`).
- Semantic assessment: the target executed and failed because the cap did not exist, not from an import, fixture or syntax fault.
- Failing at RED for the intended reason: strict order IDs (20 rows), output bounds and fallback (9 rows plus the 300-order bounded case), the 50-order cap, label re-validation (8 rows). One error: `test_the_output_bounds_and_the_order_cap_are_pinned` raised `AttributeError` because the constants did not exist yet (a missing symbol, not counted as RED evidence).
- Rows that passed at birth, by design: the unknown-result, no-partial-trust, legacy, other-invocation, exit-status and subject-primary rows (the Task 1 tracer already implemented them; they pin the decision table), and every `NotifyConfigTest` row (the loader landed in Task 1, so no Task 3 code change could turn those from red to green).

Behaviour bullet to test map (Task 3):

| Behaviour | Test |
|---|---|
| absent/invalid MONITOR_SERVICE_RESULT gives unknown_result | `TrustDecisionTest.test_an_absent_or_invalid_systemd_result_is_result_unknown` |
| missing/empty/oversize/duplicate/NaN/schema/extra key/non-ASCII/bad step code gives stale, no last_success | `TrustDecisionTest.test_an_untrustworthy_record_is_stale_with_no_last_success` |
| legacy 11-key and different invocation keep only last_success | `test_a_legacy_record_is_stale_but_keeps_its_last_success`, `test_another_invocations_record_is_stale_but_keeps_its_last_success` |
| ABC1234, abc123, 0K0VUZX untrusted | `test_an_order_id_that_is_not_six_characters_makes_the_record_untrusted` |
| more than 50 orders | `test_more_than_fifty_failed_orders_list_fifty_then_a_count` |
| exit status rendering | `test_the_exit_status_is_rendered_only_when_it_matches_its_kind` |
| bounded printable ASCII | `test_every_case_stays_bounded_printable_ascii`, `test_an_output_that_breaks_the_bounds_falls_back_to_result_unknown` |
| NotifyConfigTest rows | `NotifyConfigTest.test_a_bad_recipient_list_is_config_invalid` and the other `NotifyConfigTest` methods |

## Files Created/Modified

- `vicmap_acquire/notify.py` - the decision, composition and send-only Graph adapter
- `notify_failure.py` - the `vicmap-notify-failure` CLI
- `tests/test_notify.py` - `NotifyTracerTest`, `GraphMailerTest`, `SenderIsMailboxTest`, `NotifyVocabularyTest`, `TrustDecisionTest`, `NotifyConfigTest`
- `vicmap_acquire/scheduled_state.py` - `invocation_id`, `LAST_RUN_LEGACY_KEYS`, `INVOCATION_ID_PATTERN`, `LastRunRecord`, `LastRunInvalid`, `parse_last_run`
- `vicmap_acquire/scheduled.py` - `run_cycle` derives and passes `invocation_id` to `_conclude`
- `vicmap_acquire/evidence.py` - the five `_NOTIFY_*` sets and `SuccessEvent.notify_finished`
- `vicmap_acquire/config.py` - `NotifyConfig`, `load_notify_config`, `notify` in `_OPTIONAL_SECTIONS`
- `flake.nix`, `nix/checks.nix`, `nix/operator-wrapper.nix`, `tests/test_packaged_smoke.py`, `vicmap.toml` - packaging pins and the commented `[notify]` documentation
- `tests/test_scheduled_state.py`, `tests/test_run_scheduled.py` - key-set pins, legacy-reader and invocation-ID tests

## Decisions Made

See `key-decisions` above. The assumption-delta decision stands: one sending mailbox (the `[mailbox]` address), no separate sender key; `SenderIsMailboxTest` pins it.

## Deviations from Plan

None - plan executed exactly as written, with three notes that are not deviations:

- The strict order-ID check also covers step `order_ids`, not only failed and standing ones, so the "whole record re-validates" rule has no gap. This is stricter than the plan's wording and cannot reject a record the run itself wrote with a real six-character ID.
- `notify_failure.main` and `compose` both fail open (compose on a bound violation, main on any exception from composition), as the plan describes for the two layers.
- One test row I first wrote used the order ID `"a"`, which is a substring of the fixed body text; it was a test bug fixed in the GREEN commit, not an implementation fault.

**Total deviations:** 0 auto-fixed. **Impact:** none.

## Authentication Gates

None. No live Graph call was made; every send went to a fake account factory.

## Issues Encountered

None.

## Known Stubs

None.

## Threat Flags

None. The new network surface (Graph `sendMail`) and the `last-run.json` read are both in the plan's threat model (T-13-01 to T-13-07).

## Verification

- `python -m unittest tests.test_notify tests.test_scheduled_state tests.test_run_scheduled tests.test_scheduled tests.test_scheduled_config tests.test_graph tests.test_evidence tests.test_packaged_smoke tests.test_inventory_config`: 613 tests OK
- A wider sweep of the config, batch, retention and completion test modules: 831 tests OK
- `nix build .#checks.x86_64-linux.operator-wrapper .#checks.x86_64-linux.settings-merge --no-link`: exit 0
- All acceptance greps hold: `LAST_RUN_LEGACY_KEYS` 7 (>= 3), `INVOCATION_ID` in scheduled.py 4, `def notify_finished` 1, `def load_notify_config` 1, `save_to_sent_folder=False` 1, `request_retries=0` 1, `"notify_failure"` 1 in `flake.nix` and 1 in `tests/test_packaged_smoke.py`, `expected 13 packaged CLIs` 1 and `expected 12` 0, `^# [notify]` 1, `_STRICT_ORDER_ID` 2, `MAX_LISTED_ORDER_IDS` 2, and the AST check that `GraphMailer` has no base class.

## Next Phase Readiness

Ready for 13-02: `notify.compose`, `GraphMailer`, `fingerprint`, `render`'s unused `now` parameter and the `notify_finished` line are in place for the standing section, operator pointers, de-dup state and `decide_send`. `dedup` is always `not_checked` and `renotify_days` is loaded but not yet used.

## Self-Check: PASSED

- Files created exist: `vicmap_acquire/notify.py`, `notify_failure.py`, `tests/test_notify.py`
- Commits exist on HEAD: `e148dbf`, `1adbe13`, `683ceae`, `4fd667e`
- TDD gate: `test(13-01)` commit `683ceae` precedes `feat(13-01)` commit `4fd667e`
