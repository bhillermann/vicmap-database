---
phase: 06-inbox-inventory-classification-and-report
plan: 05
subsystem: inbox-inventory
tags: [inventory, classification, dispositions, fallback, determinism, safe-links, fail-closed]

requires:
  - phase: 06-01
    provides: "inventory model, run_inventory tracer, FakeGraph test approach"
  - phase: 06-02
    provides: "classify_subject and the display-only extract_order_references (tuple)"
  - phase: 06-03
    provides: "estimated_link_expiry, link_is_downloadable, InventoryPolicy.link_retention"
  - phase: 06-07
    provides: "verify_authenticated_origin accepting the trusted mx.microsoft.com shape, trusted_authserv_ids"
provides:
  - "run_inventory with three separate per-message dispositions: informational (continue), per-order anomaly with fallback (continue), whole-run abort"
  - "Untrusted-sender order references reported from metadata alone, one informational row per referenced order, never a MIME fetch"
  - "Duplicate graph_message_id records merged when identical, GraphScanFailed when they conflict"
  - "Complete per-order classification: D-94 latest event wins, D-97 visible fallback, D-99 mismatch tolerance with a note, D-107 fail-closed expiry, D-108 Safe Links never unwrapped"
  - "tests/test_inventory.py: 41 tests in seven classes"
affects: [06-06, phase-09-processing-loop, phase-10]

actuals:
  tokens: 12700
  tasks: 2
  commits: 2
plan_head_before: e6854ff04a6a8cfebf5c81faae1a0435f1120db3
plan_head_after: 45d69a82071fafbc56be73f637ddd50a31fbfa78
commits: 2

tech-stack:
  added: []
  patterns:
    - "Accumulate authenticated messages per order by kind, classify each order from its own messages only, never a max across orders"
    - "Private NamedTuple/dataclass accumulators carry the scan state; the frozen public model gained no field"
    - "Every sort key is a total order (received UTC, message id, then reason), so the output cannot depend on scan order"

key-files:
  created:
    - tests/test_inventory.py
  modified:
    - vicmap_acquire/inventory.py

key-decisions:
  - "Only usable ready messages compete with order-issue messages for the latest event (D-94 x D-97): a malformed newer ready message cannot win because it cannot be acted on, and stays in anomalies"
  - "With allow_order_id_mismatch true a mismatched ready message is usable under the subject ID and an order_id_mismatch note is recorded on the row; with false it is unusable (D-99 x D-97)"
  - "An authentication-failed message is not a trusted ready message, so it never counts as a fallback: fallback_used is set only by unusable trusted ready messages"
  - "Anomalies, notes and informational rows sort on a total key including the reason, so two rows from one message (the DEECA notice) have a fixed order"
  - "inventory.py now imports GraphScanFailed from graph at run time (the duplicate-conflict abort needs the real class); graph already imports O365 and every other CLI loads it"

patterns-established:
  - "Three tiers kept apart in code: continue-as-informational, continue-as-anomaly-with-fallback, abort"

requirements-completed: [INV-01, INV-02, INV-03, INV-04, INV-05]

duration: about 20min
completed: 2026-11-04
status: complete
---

# Phase 6 Plan 05: Per-Message Disposition and Per-Order Classification Summary

**`run_inventory` now applies every locked rule: untrusted and authentication-failed mail is display-only, malformed ready mail falls back visibly, the later of the newest usable ready message and the newest order-issue message decides an order, and selection is per order and independent of scan order.**

## Performance

- **Duration:** about 20 min.
- **Tasks:** 2 of 2, both `type="auto"` with `tdd="true"`. No checkpoint, no live Graph call (every Graph call in the tests goes to a fake).
- **Files:** 1 created (`tests/test_inventory.py`, 913 lines), 1 modified (`vicmap_acquire/inventory.py`).
- **Tests:** `tests/test_inventory.py` runs 41 tests (ScanDispositionTest 5, InformationalPathTest 4, ScanAbortTest 5, DuplicateMessageTest 5, PerOrderSelectionTest 4, ClassificationRulesTest 13, ReadyAnomalyFallbackTest 5). Full suite `python -m unittest discover -s tests -p 'test_*.py'` ran 913 tests, OK (872 before, 41 new). `tests/test_run_baseline.py` and `tests/test_report.py` pass unchanged.

## Accomplishments

- **Scan dispositions (Task 1).** A non-allowlisted sender yields one `InformationalReference(untrusted_sender)` per ID from `extract_order_references`, built from metadata, with no MIME fetch. The DEECA notice naming `AAA111` and `ZZZ999` gives two rows sharing one `MessageRef`; `ZZZ999` gets no order row; the three trusted order rows are equal with and without the untrusted mail. An untrusted sender using an exact DataShare ready subject changes no order. Allowlisted mail whose subject matches no template (verification code, `RE:`, `FW:`) is counted in `messages_scanned` and never fetched.
- **Abort (D-102).** `GraphScanFailed` from the iterator after two records, after the last record, `MailboxAccessFailed` at the first step, and `GraphScanFailed` from the third MIME fetch each propagate with their own type, and no partial `InventoryResult` is returned. An origin failure on one message does not stop the scan.
- **Duplicates.** Identical records with one ID merge (`messages_scanned` counts distinct IDs). The same ID with a different subject, received time or sender raises `GraphScanFailed`.
- **Per-order selection (INV-03).** Each order picks its own newest usable ready message on `(received UTC, graph_message_id)`; an equal time goes to the greater ID in both input orders. An order whose neighbour has newer mail still selects its own newest. Ten shuffles (seed 20260930) of a 12-message, 4-order inbox that mixes ready, confirmation, issue, auth-failed, untrusted, mismatched and linkless mail give equal `InventoryResult` values.
- **Classification (D-94, D-96, D-107).** Confirmation-only orders are `no_ready_notification` with `follow_up_no_ready_notification` evidenced by the newest confirmation. A newer issue gives `order_issue` with `link_expires_at None`; a newer ready message gives downloadable or expired and records each older issue as `earlier_order_issue`. An equal time breaks on message ID in both directions. The retention boundary is exact: received at `T + margin - retention` is downloadable with `link_expires_at = received + retention`; one second earlier is expired. A signed expiry tightens, and a SigV4 window signed after receipt does not extend. An unreadable signed query (`?X-Amz-Date=` only) is expired with `link_expiry_unparseable` even at margin 0, with actions `supply_zip` and `review_ready_message_anomaly`.
- **Fallback (D-97, D-108).** For each of zero links, two links, an unparseable body (unknown charset), a subject/filename mismatch and a Safe Links wrapper, the order is classified from the older usable message with `fallback_used True` and the newer message in `anomalies` with `candidate_ambiguous` (or `order_id_mismatch`). With nothing usable, the order is `no_ready_notification` with non-empty anomalies and both `follow_up_no_ready_notification` and `review_ready_message_anomaly`. An unusable message *older* than the selection does not set `fallback_used`.
- **Mismatch tolerance (D-99).** With the flag on, the message is selected and an `order_id_mismatch` note is recorded; with it off, it is unusable.
- **Counts.** Counts and `evidence_message` come from authenticated messages only; an auth-failed ready, issue or confirmation adds 0 and appears only in `informational`.

## Task Commits

1. **Task 1: untrusted informational rows, abort and duplicate rules** - `7dc70b9` (feat)
2. **Task 2: per-order classification with D-94 and D-97 rules** - `45d69a8` (feat)

**Plan metadata:** the final `docs(06-05)` commit that adds this file, STATE.md, ROADMAP.md and REQUIREMENTS.md.

## Mutation Check (measured, not asserted)

The classification code was written before the Task 2 tests, so I checked the tests against scratch mutants of `inventory.py` (restored byte-for-byte afterwards, diff clean, not committed). Eleven valid mutants were all detected (a twelfth was malformed, see the last row):

| Mutant | Result |
|--------|--------|
| ready always beats an issue | 3 failures |
| select the oldest usable ready message | 3 failures |
| `fallback_used` never set | 6 failures |
| earlier-issue notes dropped | 1 failure |
| mismatch flag ignored | 1 failure |
| mismatch note dropped | 1 failure |
| duplicate-conflict check removed | 3 failures |
| unparseable-expiry anomaly relabelled | 1 failure |
| untrusted branch fetches MIME | 2 failures |
| `ready_count` counts only usable messages | 11 failures |
| `evidence_message` ignores issues | 1 failure |
| issue always beats ready | broken mutant (28 errors), not counted as evidence |

The last row is not a valid kill: that mutation produced a runtime error, so it proves nothing about the tests. The eleven above it are genuine.

## Decisions Made

See `key-decisions` above. The two planner resolutions in the plan (D-94 x D-97 and D-99 x D-97) are implemented as written.

## Deviations from Plan

### Auto-fixed Issues

**1. [Process] Task 2 implementation was written before its tests**
- **Found during:** Task 2
- **Issue:** The accumulator restructure that Task 2 needs was written first, so its tests could not be seen failing first (Task 1's were: 9 failures before the change). Task 1's RED run is real; Task 2's is replaced by the mutation check above.
- **Impact:** none on behaviour; recorded so the TDD claim is not overstated.

**2. [Rule 3 - Blocking] Task 1 fixture used a confirmation-only order before Task 2 recognises one**
- **Found during:** Task 1
- **Issue:** the shared three-order inbox included a confirmation-only order, which only becomes an order row in Task 2, so Task 1's tests could not pass alone.
- **Fix:** the Task 1 fixture uses a ready message for that order. Confirmation-only behaviour is covered in Task 2's tests.
- **Files modified:** tests/test_inventory.py
- **Commit:** `7dc70b9`

**3. [Rule 1 - Bug in own test] SigV4 "never extends" case**
- **Found during:** Task 2
- **Issue:** the first draft signed a 30-day window, which `presigned_expiry` correctly rejects (fail-closed, `None`), so it asserted the wrong thing.
- **Fix:** the case signs an hour after receipt for the 7-day SigV4 maximum, so the signed expiry really is later than the estimate and the test proves the estimate wins.
- **Commit:** `45d69a8`

No change to `evidence.py`, `report.py`, `subjects.py`, `expiry.py`, `origin.py` or any model dataclass (the frozen-field assertion prints `model frozen ok`).

## Requirements Status

`requirements mark-complete` was run for INV-01, INV-02, INV-03, INV-04 and INV-05. Earlier plans withheld each of these pending exactly this enforcement; I re-judged each against its wording.

| Requirement | Status | Reason |
|-------------|--------|--------|
| INV-01 | complete | Whole Inbox, no lookback (the constant cutoff is passed and asserted), order IDs from subjects only, no allowlist field in `InventoryPolicy` (asserted), orders absent from `[mailbox] allowed_order_ids` appear, confirmation-only and issue-only orders appear, authentic recent mail authenticates (06-07, live-verified there). |
| INV-02 | complete | Both ready formats are deliveries; confirmation, order-issue, verification-code and `RE:`/`FW:` mail is never a delivery and unrecognised mail is never fetched. |
| INV-03 | complete | Per-order newest by `(received UTC, message ID)`, equal-time tie-break in both input orders, no cross-order maximum (AST check: `select_candidate` is not referenced), ten seeded permutations equal, an order with no trusted mail has no row. |
| INV-04 | complete | The four states are all produced; expiry is the offline age-based estimate with the margin boundary exact and signed parameters only tightening (D-107 wording of the amended requirement); an unreadable signed query is never downloadable. |
| INV-05 | complete | Untrusted and authentication-failed mail reaches only `informational`, even with an exact DataShare subject, and no order row, count, selection, fallback flag or action changes (rows compared with and without that mail). |

Not claimed here: INV-06 (Plan 06-06 owns it), RPT-01 and RPT-02 (they still depend on the live run in 06-06 and the Phase 9/10 placeholders). The retention period itself is a configured assumption that Phase 9 measures (D-107); that is how the amended INV-04 is worded, so it does not hold the requirement back. These tests use fakes; the end-to-end run against the real mailbox is the 06-06 checkpoint, which this plan deliberately did not touch.

## Deferred Issues

None from this plan.

## Known Stubs

None.

## Threat Flags

None. No new endpoint, auth path or file access. Dispositions:

| Threat | Disposition | Evidence |
|--------|-------------|----------|
| T-06-13 spoofed sender / failed auth | mitigated | `InformationalPathTest`, `ScanDispositionTest`: rows equal with and without the spoofed mail; untrusted IDs absent from the fetch log |
| T-06-14 malformed content | mitigated | `ReadyAnomalyFallbackTest`: five defects each make one message unusable, none aborts |
| T-06-15 conflicting duplicate records | mitigated | `DuplicateMessageTest`: three differing-field cases raise `GraphScanFailed` |
| T-06-16 throttling | accepted | a throttled fetch aborts cleanly (`ScanAbortTest`) |
| T-06-27 Safe Links wrapper | mitigated | wrapper yields zero recognised links, never unwrapped; falls back or reports `no_ready_notification` with a review action |
| T-06-SC package installs | accepted | stdlib only |

## Self-Check: PASSED

- `tests/test_inventory.py` and `vicmap_acquire/inventory.py` exist.
- Commits `7dc70b9` and `45d69a8` are ancestors of HEAD.
- Full suite: 913 tests, OK. Frozen model assertion, per-order-selection AST assertion and the three acceptance greps pass.
