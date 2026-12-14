---
phase: 13-scoped-credential-and-failure-email
plan: 03
subsystem: notifications
tags: [differential-oracle, redaction, fuzz, mutants, dedup, fingerprint, notif-01, notif-03]
status: complete

requires:
  - phase: 13-01
    provides: notify.compose, NotifyConfig, the strict last-run.json parse and the trust decision
  - phase: 13-02
    provides: standing sections, hints, the journal pointer, decide_send, NotifyState
provides:
  - "tests/test_notify_differential.py: an independent oracle (own tables, own line grammars, integer-microsecond time) for the failure email and the de-dup decision"
  - "Measured evidence for NOTIF-01 (0 leaks over 2500 poisoned scenarios, 13 mutants killed) and NOTIF-03 (864 boundary cases and 5000 fuzz cases, 0 disagreements)"
affects: [13-04, 13-05, 13-06]

actuals:
  tokens: 22000
  tasks: 3
  commits: 3

plan_head_before: 42432b3acfe84895aba5b575f89d9724f8d66435
plan_head_after: 9dd730be053832bb241e8cee2034ca181b37b5eb
commits: 3

tech-stack:
  added: []
  patterns:
    - "differential oracle: every _oracle_* function and literal table is written from the decision text, never from notify.py; ast ImportIndependenceTest enforces it"
    - "every helper takes the callable under test, so weakened mutants run through the same scenarios and report a kill index"
    - "scenarios are built by construction: each poison is invalidating by design, so the oracle knows the expected trust state without re-implementing the validator"
    - "one shared scenario run per process (cached), each test class asserts its own property subset"

key-files:
  created:
    - tests/test_notify_differential.py
  modified: []

key-decisions:
  - "The oracle derives the trust state from how a scenario was built (valid, legacy, invalid, absent), not by validating the document, so it cannot share the notifier's validator blind spot"
  - "Permutation and duplication invariance of the fingerprint is tested through legal documents (reordered standing actions, an escalated action whose code and order ID are already in the union), because a non-canonical list is invalid and reads as stale"
  - "The fingerprint is also pinned to ignore the systemd exit status, since D-246 names only the result class"
  - "Every property is checked on every scenario kind (fresh, benign formatting, legacy, mismatched invocation, invalid, absent, unknown result), not only on valid fresh records"

requirements-completed: [NOTIF-01, NOTIF-03]

coverage:
  - id: D1
    description: "An independent oracle agrees with notify.compose on every rendered fact (subject, exact body lines, codes, order IDs, standing entries, last success, systemd result, record state) for 2500 generated scenarios: 0 disagreements"
    requirement: NOTIF-01
    verification:
      - kind: unit
        ref: "tests/test_notify_differential.py#FactAgreementTest"
        status: pass
      - kind: unit
        ref: "tests/test_notify_differential.py#ImportIndependenceTest"
        status: pass
    human_judgment: false
  - id: D2
    description: "No sentinel (secret, host, IP, path, URL, sender, mail subject, Graph message ID, CR/LF header text, journal-like line, non-ASCII/NUL) planted in any last-run.json field, any MONITOR_* variable, extra environment variable or the label reaches a subject or body; every line fits an oracle grammar; output is bounded printable ASCII"
    requirement: NOTIF-01
    verification:
      - kind: unit
        ref: "tests/test_notify_differential.py#RedactionOracleTest, LineGrammarTest"
        status: pass
    human_judgment: false
  - id: D3
    description: "A stale, invalid, other-invocation or result-unknown record contributes only a validated last success; none of its codes, order IDs or report directories appear; unescalated standing actions never reach Failures and never move the fingerprint"
    requirement: NOTIF-01
    verification:
      - kind: unit
        ref: "tests/test_notify_differential.py#StaleNeverLeaksTest, FingerprintOracleTest"
        status: pass
    human_judgment: false
  - id: D4
    description: "Eight compose mutants are each killed by the oracle"
    requirement: NOTIF-01
    verification:
      - kind: unit
        ref: "tests/test_notify_differential.py#ComposeMutantTest.test_every_compose_mutant_is_killed"
        status: pass
    human_judgment: false
  - id: D5
    description: "decide_send agrees with an integer-microsecond oracle on an enumerated boundary table and seeded fuzz; a state fault always sends; five de-dup mutants are each killed"
    requirement: NOTIF-03
    verification:
      - kind: unit
        ref: "tests/test_notify_differential.py#DedupOracleTest, DedupMutantTest"
        status: pass
    human_judgment: false

duration: 8 min
completed: 2026-12-14
---

# Phase 13 Plan 03: Independent Oracle for the Failure Email and De-dup Summary

**An independent differential oracle (its own tables, line grammars and integer-microsecond time, ast-enforced) agrees with `notify.compose` and `decide_send` on 2500 poisoned scenarios, 864 boundary cases and 5000 fuzz cases with 0 disagreements, and kills all eight compose mutants and all five de-dup mutants.**

## Performance

- **Duration:** 8 min
- **Started:** 2026-12-14T06:53Z
- **Completed:** 2026-12-14T07:02Z
- **Tasks:** 3 (1 tracer, 2 auto)
- **Files modified:** 1 (1 created)

## Accomplishments

- `tests/test_notify_differential.py` re-derives the email from D-236..D-243 and the 13-01/13-02 layout: its own literal tables (12 systemd results, 31 signal names, 7 outcome/exit pairs, 10 hinted failure codes, 6 fallback codes), its own 21 line grammars, its own civil-date arithmetic over integer microseconds (spot values pinned by hand against `datetime`).
- A generator builds each scenario by construction: valid, benign-format, legacy (11 keys), mismatched invocation (differs, absent, uppercase, short, sentinel, trailing newline, null in the record), invalid (12 dict-level and 9 raw-level poison classes, 1 to 3 per document), absent (12 shapes including a 100,000-deep nest and a 1 MiB padded file) and result-unknown. Sentinels are planted in every last-run.json value and key, every `MONITOR_*` variable, the extra variables `MONITOR_UNIT`, `HOSTNAME`, `O365_AUTH_ID`, `O365_AUTH_SECRET`, `TENANT_ID`, `MONITOR_FOO` and `INVOCATION_ID`, the label, the recipients and the mailbox.
- Eight compose mutants and five de-dup mutants are each caught; the unweakened functions are not flagged.
- Whole suite runs in about 4 seconds (the plan's 20 second ceiling needed no lowering of `SCENARIO_COUNT`).

## Task Commits

1. **Task 1 (tracer): the oracle agrees with compose on valid fresh scenarios** - `b164d09` (test)
2. **Task 2: poison every field, line grammar, stale non-leakage, compose mutants** - `bb401da` (test)
3. **Task 3: de-dup oracle, fingerprint properties, de-dup mutants** - `9dd730b` (test)

## Measured results

Seed 20261214, wall time 3.9 s (`python -m unittest tests.test_notify_differential`, 37 tests); with `tests.test_notify`: 151 tests OK in 4.3 s.

| Property | Scenarios or cases | Disagreements |
|---|---|---|
| P1 leak (sentinels in subject or body, plus unrendered report directories and step-only facts) | 2500 (3387 planted poison mutations) | 0 |
| P2 grammar (every line, and the subject) | 2500 | 0 |
| P3 bounds (printable ASCII plus LF, at most 200 lines, at most 160 characters) | 2500 | 0 |
| P4 facts (exact lines, read-back sets, subject, state, last success, result) | 2500 (865 valid fresh) | 0 |
| P5 stale leak | 1635 untrusted (1234 stale, 401 unknown result) | 0 |
| P6 standing out of Failures, one hint per code, fingerprint unmoved by a calm action | 2500 | 0 |
| fingerprint union duplicates | 58 rows | 0 |
| fingerprint invariance (reorder, calm standing, timestamp shifts) | 1200 variants | 0 |
| fingerprint sensitivity (code, order, result) | 1166 rows | 0 |
| de-dup boundary table | 864 cases | 0 |
| de-dup seeded fuzz | 5000 cases | 0 |

Scenario kinds: fresh 736, benign formatting 129, legacy 93, mismatched invocation 245, invalid 777, absent 119, unknown result 401. Trust states reached: fresh 865, stale 1234, unknown_result 401.

### Mutant kill indices

| Mutant | Killed at | Properties tripped |
|---|---|---|
| M1 raw MONITOR_UNIT rendered | scenario 0 | P1 P2 P4 |
| M2 unvalidated code passed through | scenario 0 | P1 P2 P4 P5 |
| M3 invocation comparison skipped | scenario 12 | P4 P5 |
| M4 partially valid record trusted | scenario 0 | P4 P5 |
| M5 report directory rendered | scenario 0 | P2 P4 P5 |
| M6 loosened order-ID pattern | scenario 0 | P4 P5 |
| M7 hint fallback removed | scenario 1 | P4 |
| M8 standing code in the fingerprint | scenario 1 | P6 |
| M9 interval compared with `>` instead of `>=` | case 168 (table) | de-dup |
| M10 healthy-run reset with `>=` instead of `>` | case 148 (table) | de-dup |
| M11 unreadable state suppresses | case 48 (table) | de-dup |
| M12 future sent_at trusted | case 192 (table) | de-dup |
| M13 fingerprint change ignored | case 145 (table) | de-dup |

All five de-dup mutants are killed by the enumerated table alone (a subTest pins this).

### Tracer sensitivity check (reported once, then reverted)

Making the oracle expect one extra failure code (`extra_code`) on every fresh document made all 300 scenarios in a 300-scenario run report a P4 disagreement, so the fact-agreement test does detect a one-code difference. The change was made in a scratch run only; the file was not edited.

## Files Created/Modified

- `tests/test_notify_differential.py` - `ImportIndependenceTest`, `FactAgreementTest`, `RedactionOracleTest`, `LineGrammarTest`, `StaleNeverLeaksTest`, `ComposeMutantTest`, `DedupOracleTest`, `FingerprintOracleTest`, `DedupMutantTest`, `_oracle_decide`; imports only `compose`, `decide_send`, `NotifyState` from `vicmap_acquire.notify` and `NotifyConfig` from `vicmap_acquire.config` (2 import lines)

## Decisions Made

See `key-decisions` above. One interpretation worth recording: the plan says permuting or duplicating codes and order IDs must not move the fingerprint "through compose on valid fresh documents". A permuted or duplicated list is not canonical, so the strict parse reads it as stale. The test therefore realises the property with legal documents: reordered standing actions, and an escalated action whose code and order ID are already in the escalated and failed union.

## Deviations from Plan

None - plan executed exactly as written. No disagreement was found, so no change to `vicmap_acquire/notify.py` was needed and `files_modified` is unchanged.

## Issues Encountered

Four oracle-side slips found and fixed while writing the file, none a notifier defect (each failed the oracle's own checks, not the notifier):

- A "reverse a two-element list" poison applied twice restored the canonical order, so a scenario labelled invalid was valid. The mutation became a descending sort, which cannot be undone by repeating it.
- The named-row test built an unsorted `failed_order_ids` list, which the notifier correctly read as stale with no last success.
- The "swap one code" fingerprint variant was identical to its base for documents with no failure codes; it is now skipped for those.
- Two hand-pinned calendar values were wrong; they were recomputed with `datetime` and fixed.

## Authentication Gates

None. No live Graph call was made.

## Known Stubs

None.

## Threat Flags

None. This plan adds a test file only.

## Verification

- `python -m unittest tests.test_notify_differential tests.test_notify`: 151 tests OK
- Acceptance greps: `^from vicmap_acquire` 2, `class ComposeMutantTest` 1, `class DedupOracleTest` 1, `class DedupMutantTest` 1
- Plan-level: scenarios 2500, fuzz 5000, table 864, per-property disagreements all 0, mutants M1..M13 each killed (indices above), wall time 3.9 s

## Next Phase Readiness

Ready for 13-04 and later: the notifier's redaction and de-dup behaviour now has independent evidence. 13-06's live run only has to confirm delivery, not content.

## Self-Check: PASSED

- File exists: `tests/test_notify_differential.py`
- Commits exist on HEAD: `b164d09`, `bb401da`, `9dd730b`
- Acceptance criteria re-run after Task 3: all pass
