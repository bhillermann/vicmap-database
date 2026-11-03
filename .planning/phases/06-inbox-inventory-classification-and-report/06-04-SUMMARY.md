---
phase: 06-inbox-inventory-classification-and-report
plan: 04
subsystem: inbox-inventory
tags: [report, redaction, operator-actions, determinism, atomic-write, fail-closed]

requires:
  - phase: 06-01
    provides: "inventory model, required_actions, tracer report subset, write_inventory_report"
  - phase: 06-03
    provides: "InventoryResult.link_retention and the D-107 meaning of link_expires_at"
provides:
  - "Complete RPT-01/RPT-02 report shape: totals, full order rows, operator_actions, informational, collisions, link_retention_days"
  - "report._render_sender: ASCII-only, _HOST-checked sender display with a fixed unrenderable_sender literal"
  - "write_inventory_report that removes only the directory it created, on any failure including KeyboardInterrupt"
  - "tests/test_report.py: 42 tests built from InventoryResult values"
affects: [06-05, 06-06, phase-09-processing-loop, phase-10]

actuals:
  tokens: 10300
  tasks: 2
  commits: 3
plan_head_before: 0841c21fc17179d404fe20fbce9100ad53a89110
plan_head_after: 068fecd8158311b978755848609ad6972e590888
commits: 3

tech-stack:
  added: []
  patterns:
    - "One private helper (_render_message) is the only place a MessageRef crosses the redaction boundary"
    - "Validator ValueErrors are never caught in assembly: an unsafe scalar aborts, so no partial report exists"
    - "Serialize with ensure_ascii=False and refuse non-ASCII bytes, so a leak cannot hide behind escaping"

key-files:
  created:
    - tests/test_report.py
  modified:
    - vicmap_acquire/report.py

key-decisions:
  - "A DOWNLOADABLE order with link_expires_at None raises ValueError rather than rendering not_applicable: it is an inconsistent model, and silently hiding the expiry would present an unmeasured state as fine"
  - "write_inventory_report refuses non-ASCII canonical JSON before touching the filesystem (belt over the per-field validators)"
  - "Anomaly/note rows add the reason as a third sort key after (received_at, message_fingerprint) so equal-time rows still have one fixed order"
  - "Cleanup also runs for BaseException: the empty directory is removed and KeyboardInterrupt propagates unchanged"

requirements-completed: [RPT-03]
# RPT-01 and RPT-02 are deliberately WITHHELD; see "Requirements Status".

duration: about 15min
completed: 2026-11-04
status: complete
---

# Phase 6 Plan 04: Complete Redacted Report Summary

**`assemble_inventory_report` now emits the full RPT-01/RPT-02 shape (totals, order rows with the D-107 estimated expiry, de-duplicated operator actions with their evidencing message, informational rows kept apart, `not_yet_known` placeholders for Phase 9/10) with every scalar routed through the evidence validators, and `write_inventory_report` is exclusive, ASCII-checked and leaves the filesystem as it found it on any failure.**

## Performance

- **Duration:** about 15 min.
- **Tasks:** 2 of 2, both `type="auto"` with `tdd="true"`. No checkpoint, no live Graph call.
- **Files:** 1 created, 1 modified (955 insertions, 53 deletions).
- **Tests:** `tests/test_report.py` runs 42 tests (ReportShapeTest 15, OperatorActionsTest 7, ReportDeterminismTest 4, ReportRedactionTest 8, ReportWriteTest 8). Full suite `python -m unittest discover -s tests -p 'test_*.py'` ran 872 tests, OK (830 before, 42 new).

## Accomplishments

- **Shape (RPT-01/RPT-02).** Top-level keys and order-row keys are exactly the sets in the plan. `link_retention_days` is rendered from `result.link_retention` through `_require_count`; a retention that is not a positive whole number of days raises `ValueError` (36 hours, zero and a non-timedelta are all tested). `layers`, `target_tables`, `load_status`, `last_published_delivery` and the top-level `collisions` are the literal `not_yet_known`.
- **D-107 `link_expires_at`.** A timestamp for any downloadable or expired order with an estimate, `unparseable` for an expired order whose estimate is `None`, `not_applicable` for order_issue and no_ready_notification.
- **D-108 visibility.** Every `OrderInventory` anomaly is rendered, none filtered by reason. The Safe Links fixture order (`no_ready_notification` with one `candidate_ambiguous` anomaly) carries both `follow_up_no_ready_notification` and `review_ready_message_anomaly`, each evidenced by the Safe Links message.
- **Operator actions.** Derived only from `inventory.required_actions`, de-duplicated on (action, order_id), sorted by (action, order_id). A test asserts the report's pair set equals the pair set `required_actions` yields over the fixture, and that every expired order has a `supply_zip` naming the evidencing message's fingerprint and received time.
- **Never merged or dropped.** `len(orders) == len(result.orders)`; an order that also has an informational reference appears once in `orders` and once in `informational` (PROHIB-17).
- **Determinism.** Two identical results, and a result built with reversed order and informational tuples, write byte-identical files.
- **Redaction (RPT-03).** A canary test (`CANARY-ID-<uuid>` message IDs, `canarylocalpart` sender local parts) finds neither in the written bytes, finds no `http`, and `bytes.isascii()` holds. `_render_sender` requires printable ASCII 0x21-0x7E, exactly one `@`, and a lowercased domain that fullmatches `evidence._HOST` without a trailing dot; U+017F in the domain, a Cyrillic а, a trailing U+202E, blank, `no-at-sign`, `a@b@c`, `a b@example.com`, `x@EXAMPLE.COM.`, `x@localhost`, `@example.com`, `None` and `bytes` all render `unrenderable_sender`. `x@Example.COM` renders `x*@example.com`. An unsafe order ID (`AB-12`, `AB 12`) or a naive timestamp aborts assembly.
- **Write safety (D-100/D-104).** A regular file as report root, a failing `os.replace`, a failing temp write, an already-existing timestamp directory (sentinel untouched) and a `KeyboardInterrupt` during the write all leave no `inventory.json`, no `.inventory.*.json.tmp`, and remove only the directory this call created. Earlier report directories are byte-identical after a later success and after a later failure. `KeyboardInterrupt` propagates unconverted.

## Task Commits

1. **Task 1: RPT-01/RPT-02 report shape, rows, totals, operator actions, later-phase fields** - `68cee71` (feat)
2. **Task 2: RPT-03 redaction and write-failure tests** - `31d5aa1` (test)
3. **Follow-up: comment reworded so the plan's single-line `ensure_ascii=False` grep holds** - `068fecd` (chore)

**Plan metadata:** the final `docs(06-04)` commit that adds this file, STATE.md and ROADMAP.md.

## Mutation Check (measured, not asserted)

Against scratch mutants of `report.py` (restored afterwards, not committed):

| Mutant | Result |
|--------|--------|
| printable-ASCII and `str` guards in `_render_sender` removed | suite fails (2 errors) |
| `canonical.isascii()` write-time check removed | suite fails (1 failure) |
| cleanup of the created directory removed | suite fails (3 failures) |

## Decisions Made

- See `key-decisions` above. All four are small hardening choices made inside the plan's contract; none changes the frozen model or `evidence.py` (`git diff --stat 9e47b20 -- vicmap_acquire/evidence.py` prints nothing).

## Deviations from Plan

### Auto-fixed Issues

**1. [Process] Redaction code landed in the Task 1 commit**
- **Found during:** Task 1/2 split
- **Issue:** `_render_sender`, the ASCII write check and the cleanup hardening were written in one pass with the shape code, so `report.py` was committed whole in Task 1. Task 1's commit holds only the Task 1 test classes; Task 2's commit adds `ReportRedactionTest` and `ReportWriteTest`.
- **Impact:** none on behaviour. The per-task test split and acceptance greps still hold.
- **Commits:** `68cee71`, `31d5aa1`

**2. [Rule 2 - Missing critical] Inconsistent downloadable model rendered silently**
- **Found during:** Task 1
- **Issue:** the plan renders `not_applicable` for every case that is not "expired with None" or "has a value". A DOWNLOADABLE order with `link_expires_at None` would have printed `not_applicable`, hiding a state that cannot arise from `run_inventory`.
- **Fix:** it raises `ValueError`, like other unsafe inputs. `test_downloadable_without_an_expiry_is_an_inconsistent_model`.
- **Files modified:** vicmap_acquire/report.py
- **Commit:** `68cee71`

**3. [Rule 2 - Missing critical] Non-ASCII refusal at write time**
- **Found during:** Task 2
- **Issue:** the plan relies on field validators plus a test for ASCII bytes. A caller handing `write_inventory_report` a hand-built dict would bypass them.
- **Fix:** `write_inventory_report` raises `InventoryReportWriteFailed` before any filesystem change when the canonical JSON is not ASCII.
- **Files modified:** vicmap_acquire/report.py
- **Commit:** `68cee71`

## Requirements Status

`requirements mark-complete` was run for RPT-03 only.

| Requirement | Status | Reason |
|-------------|--------|--------|
| RPT-03 | complete | Whitelisted fields only, every scalar validated, ASCII-only bytes, canary tests for IDs, local parts and URLs, sender look-alike handling, fail-closed assembly. |
| RPT-01 | withheld | The report lists every order from whatever `InventoryResult` it is given, but "every order with its classification" depends on Plan 06-05 wiring order-issue, confirmation-only and trusted-only counts into the scan, and on the live run in Plan 06-06. The layers, target tables, status and last-published columns are `not_yet_known` placeholders until Phases 9/10. |
| RPT-02 | withheld | "Orders needing a zip (with the evidencing message)" is done; "collisions to resolve" is the literal `not_yet_known` until Phase 9 (BATCH-04). |

## Deferred Issues

None from this plan.

## Known Stubs

The `not_yet_known` values for `layers`, `target_tables`, `load_status`, `last_published_delivery` and `collisions` are intentional placeholders required by RPT-01/RPT-02, to be filled by Phases 9/10 without changing the shape. They are not stubs that block this plan's goal, so no `.planning/WINDOWS.md` entry was added.

## Threat Flags

None. No new endpoint, auth path or file access beyond the plan's threat model. Dispositions:

| Threat | Disposition | Evidence |
|--------|-------------|----------|
| T-06-10 report disclosure | mitigated | whitelisted keys, validators, canary and ASCII-bytes tests |
| T-06-11 sender spoofing | mitigated | `_render_sender` ASCII and `_HOST` checks; 13 rejected-sender cases |
| T-06-12 write tampering | mitigated | exclusive mkdir, same-dir temp, fsync, replace, created-directory-only cleanup; `ReportWriteTest` |
| T-06-28 estimated expiry repudiation | mitigated | `link_retention_days` beside `expiry_margin_seconds`; anomalies always rendered; D-108 fixture order |
| T-06-SC package installs | accepted | stdlib only |

## Self-Check: PASSED

- Commits `68cee71`, `31d5aa1` and `068fecd` reachable from HEAD; `git rev-list --count 0841c21..HEAD` is 3 and matches the ledger base `.git/gsd-plan-head-before-06-04`.
- `tests/test_report.py` present; `vicmap_acquire/report.py` modified; `evidence.py` and `inventory.py` untouched.
- Acceptance greps: `NOT_YET_KNOWN`, `"link_retention_days"`, `required_actions(`, `def _render_sender` and one `ensure_ascii=False` all present.
- Full suite after Task 2: 872 tests, OK.
