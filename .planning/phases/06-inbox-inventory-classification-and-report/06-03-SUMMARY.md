---
phase: 06-inbox-inventory-classification-and-report
plan: 03
subsystem: inbox-inventory
tags: [expiry, link-retention, age-based, differential-oracle, fail-closed, config]

requires:
  - phase: 06-01
    provides: "inventory tracer, presigned_expiry/link_is_downloadable helpers, and the live finding that real links are unsigned (A5 refuted)"
  - phase: 06-07
    provides: "InventoryPolicy/InventoryRunConfig with the defaulted trusted_authserv_ids field that the new required fields sit before"
provides:
  - "expiry.estimated_link_expiry: offline D-107 estimate, received + retention, tightened but never extended by a well-formed SigV4 query; None for anything unreadable"
  - "expiry.presigned_expiry hardened to be total (printable-ASCII precheck, explicit calendar construction, overflow caught)"
  - "[inventory] link_retention_days: required int 1..90, shipped as 7 with the recorded assumption, must exceed the expiry margin"
  - "InventoryPolicy.link_retention and InventoryResult.link_retention; run_inventory sets link_expires_at from the age-based rule"
  - "tests/test_expiry_differential.py: 5000-case independent oracle for the age-based rule"
affects: [06-04, 06-05, 06-06]

actuals:
  tokens: 12600
  tasks: 3
  commits: 3
plan_head_before: 857f00f5e2c60250482a13fb33351594b8a20483
plan_head_after: 878b02f871c038005c3ef1e51b32bad97eff05a5
commits: 3

tech-stack:
  added: []
  patterns:
    - "A signed constraint can only tighten an assumed window; an unreadable one fails closed to None rather than being ignored"
    - "Caller-contract violations (naive datetime, non-positive retention) raise ValueError; mail content never raises"
    - "Independent oracle in integer microseconds with calendar.timegm, sharing only unquote_plus with the implementation"

key-files:
  created:
    - tests/test_expiry.py
    - tests/test_expiry_differential.py
  modified:
    - vicmap_acquire/expiry.py
    - vicmap_acquire/inventory.py
    - read_mailbox.py
    - run_baseline.py
    - vicmap.toml
    - tests/test_inventory_config.py
    - tests/test_run_baseline.py
    - tests/test_origin.py

key-decisions:
  - "A link carries a signed constraint exactly when its query (between the first ? and the first #) is non-empty; such a query must be a well-formed SigV4 query or the estimate is None (planner resolution, held)"
  - "presigned_expiry builds the date from int fields through datetime(...) instead of strptime, so hour 24, second 60/61, year 0 and non-leap Feb 29 are rejected by one constructor rather than by strptime's looser per-field regex"
  - "The retention-exceeds-margin cross-check lives in validate_inventory_policy, so direct construction cannot bypass it"

patterns-established:
  - "Config-level cross-field check: a retention window that cannot outlast the margin is a configuration error, not a quiet 'everything is expired' state"

requirements-completed: []
# INV-04 is deliberately WITHHELD; see "Requirements Status".

duration: about 15min
completed: 2026-11-04
status: complete
---

# Phase 6 Plan 03: Age-Based Link Expiry (D-107) Summary

**`estimated_link_expiry` replaces the refuted signature-based premise: an order's link is estimated to live for `[inventory] link_retention_days` (shipped 7) after its ready mail was received, less the D-96 margin. Signed `X-Amz-*` parameters can only shorten that window, any unreadable query fails closed, and a 5000-case independent oracle finds 0 leaks and 0 strands. Config to classification is wired end to end.**

## Performance

- **Duration:** about 15 min (task commits 10:20 to 10:24 on 2026-11-04).
- **Tasks:** 3 of 3, all `type="auto"` with `tdd="true"`. No checkpoint, no live Graph call.
- **Files:** 2 created, 8 modified. 1130 insertions, 31 deletions.
- **Tests:** full suite `python -m unittest discover -s tests -p 'test_*.py'` ran 830 tests, OK (786 before this plan, so 44 new).

## Accomplishments

- **The rule (D-107).** `estimated_link_expiry(received_at, url, *, retention)` returns `received_at` as UTC plus `retention` for the real DataShare shape (an unsigned S3 URL with an empty query, a bare `?` or a `#fragment`). For a non-empty query it requires a well-formed SigV4 query and returns `min(received + retention, signed expiry)`. It returns `None` for a non-str url, any character outside 0x21-0x7E, an unreadable query, or a sum beyond datetime range. A naive `received_at` or a retention that is not a positive `timedelta` raises `ValueError`. `expiry.py` still imports only `__future__`, `datetime`, `re` and `urllib` (ast-checked), so no probe is possible (T-06-09).
- **Hardened tightening input.** `presigned_expiry` is total: it rejects non-printable-ASCII before `urlsplit` (which silently deletes tab, CR and LF), keeps exact-case single-occurrence names, enforces 1..604800 ASCII digits, and rejects impossible dates and overflow.
- **Boundary.** `link_is_downloadable` is now also strict about a naive `reference_time` (it previously only checked `expires_at`). With the shipped 7 days and 3600 s margin, a message received exactly `T + 1 h - 7 d` is downloadable and one microsecond earlier is not (`LinkDownloadableBoundaryTest` and the end-to-end boundary test).
- **Config.** `[inventory] link_retention_days = 7` is required, bounded 1..90 (bool rejected, the upper bound is a typo guard), and `link_retention_days * 86400` must exceed `expiry_margin_seconds`. It is validated in both `load_inventory_config` and `validate_inventory_policy`. The recorded D-107 assumption sits beside it in `vicmap.toml`. The four v0.1 loaders are unaffected (D-99).
- **Classification.** `run_baseline` passes `timedelta(days=link_retention_days)` into `InventoryPolicy.link_retention`; `run_inventory` computes each usable ready link's `link_expires_at` with `estimated_link_expiry`, drops the URL straight after, and records the retention on `InventoryResult.link_retention` for Plan 06-04. End to end: an unsigned link received 6 days before the scan is downloadable, 8 days before is expired, and `link_retention_days = 10` makes the 8-day link downloadable.

## Task Commits

1. **Task 1: Age-based estimated link expiry, boundary tests and independent oracle** - `30fc5ec` (feat)
2. **Task 2: Ship `[inventory] link_retention_days` with the 7-day assumption** - `b3dfdec` (feat)
3. **Task 3: Classify every order by the age-based rule end to end** - `878b02f` (feat)

**Plan metadata:** the final `docs(06-03)` commit that adds this file, STATE.md and ROADMAP.md.

## Differential Results

Seed 20260930, 5000 cases of (received time with microseconds and optional non-UTC offset, URL, retention 1..90 days). The oracle uses manual `#`/`?`/`&`/`=` splitting, local ASCII digit checks, `calendar.monthrange`/`calendar.timegm` and integer microseconds, and shares only `unquote_plus` with the implementation. It uses no `re`, `datetime`, `parse_qs` or `urlsplit`.

| Measure | Result |
|---------|--------|
| Leak-direction disagreements | 0 |
| Strand-direction disagreements (baseline 0) | 0 |

Outcome families (oracle classification, both sides agreed on every one): unsigned 2354, rejected 1694, signed-tighter 718, signed-looser 222, signed-equal 12. The test requires at least 25 of each of the first four.

No leak was found, so `expiry.py` needed no fix from the oracle.

### Oracle sensitivity (measured, not asserted)

Against deliberately weakened copies of `expiry.py` (scratch copies, restored afterwards, not committed), the suite fails each time:

| Mutant | Result |
|--------|--------|
| `min(base, signed)` replaced by `max(base, signed)` (window extended) | leak reported |
| printable-ASCII check in `estimated_link_expiry` disabled | leak reported |
| unreadable signed query falls back to `base` instead of `None` | leak reported |

### Corpus tuning

The first corpus drew the signed-looser family only 20 times in 5000 (a long-lived signed link needs a short retention to outlast the estimate). The generator was biased toward retention 1..7 days and signed times near the received time, which lifted it to 222. This changed the corpus only; the oracle was not touched.

## Decisions Made

- The three planner resolutions in the frontmatter held without change.
- `presigned_expiry` constructs `datetime(...)` from validated integer fields rather than calling `strptime`. This was not mandated by the plan but is equivalent for every listed case and keeps all calendar rejection in one constructor.

## Deviations from Plan

### Auto-fixed Issues

**1. [Rule 1 - Bug] A new cross-field rule broke an existing config test**
- **Found during:** Task 2
- **Issue:** `InventoryConfigValidationTest.test_expiry_margin_accepts_the_bounds` loads the shipped config with a 604800 s (7 day) margin. With the shipped 7 day retention, retention equals the margin, which the new "retention must exceed the margin" rule correctly rejects.
- **Fix:** that test now also sets `link_retention_days = 8`, so it still exercises the margin bound without tripping the new rule.
- **Files modified:** tests/test_inventory_config.py
- **Commit:** `b3dfdec`

**2. [Rule 3 - Blocking] A test outside the plan's file list constructs `InventoryPolicy`**
- **Found during:** Task 3
- **Issue:** `tests/test_origin.py::TrustedAuthservPolicyTest` (Plan 06-07) builds an `InventoryPolicy` directly, and `link_retention` is now a required field.
- **Fix:** added `link_retention=timedelta(days=7)` to that one construction. No assertion changed.
- **Files modified:** tests/test_origin.py
- **Commit:** `878b02f`

**3. [Rule 2 - Missing critical] `link_is_downloadable` accepted a naive `reference_time` silently**
- **Found during:** Task 1
- **Issue:** the plan's behaviour list requires a naive `reference_time` to raise `ValueError`; the 06-01 implementation only checked `expires_at`.
- **Fix:** added the symmetric check.
- **Files modified:** vicmap_acquire/expiry.py
- **Commit:** `30fc5ec`

**4. [Test design, not a code defect] A case-variant duplicate does not make `presigned_expiry` return `None`**
- **Found during:** Task 1
- **Issue:** a test I wrote expected `X-Amz-Date=...&x-amz-date=...&X-Amz-Expires=...` to fail. A lowercase name is a different name, so exact-case single occurrence is still satisfied. The behaviour is correct and matches the spec (case-variant names alone are rejected; extra unrelated names are ignored by `presigned_expiry`, and fail closed only at `estimated_link_expiry` where the whole query must be well formed). The test case was removed.

## Requirements Status

`requirements mark-complete` was NOT run. INV-04 is withheld.

| Requirement | Reason withheld |
|-------------|-----------------|
| INV-04 | The expiry half is now true and tested: offline age-based estimate, margin boundary, tightening only, retention carried to the report. But INV-04 also says "each order is classified as downloadable, expired, no-ready-notification, **or order-issue**", and the order-issue state (and confirmation-only recognition and trusted-only message counts) is wired by Plan 06-05, which lists INV-04 too. The requirement closes there. |

## Deferred Issues

None from this plan.

## Known Stubs

None.

## Threat Flags

None. No new endpoint, auth path or file access beyond the plan's threat model. Dispositions:

| Threat | Disposition | Evidence |
|--------|-------------|----------|
| T-06-08 query parsing tampering | mitigated | printable-ASCII precheck, fail-closed on any non-SigV4 query; 5000-case oracle, 0 leaks |
| T-06-09 S3 URL probing | mitigated | `expiry.py` imports checked by ast: only `__future__`, `datetime`, `re`, `urllib` |
| T-06-25 signed constraint extending the window | mitigated | result is `min(base, signed)`; the `max` mutant is caught by the oracle |
| T-06-26 `link_retention_days` tampering | mitigated | required int 1..90 and retention > margin, enforced in `validate_inventory_policy`; `LinkRetentionConfigTest` |
| T-06-SC package installs | accepted | stdlib only |

## Self-Check: PASSED

- Commits `30fc5ec`, `b3dfdec`, `878b02f` reachable from HEAD; `git rev-list --count 857f00f..HEAD` is 3 and matches the ledger base `.git/gsd-plan-head-before-06-03`.
- Created files present: `tests/test_expiry.py`, `tests/test_expiry_differential.py`; all modified files present.
- `git show --stat` of the Task 2 commit touches none of `tests/test_graph.py`, `tests/test_discovery_config.py`, `tests/test_staging.py`, `tests/test_evidence.py`.
- Model check: `OrderInventory` fields unchanged; `InventoryResult` fields are `reference_time, expiry_margin, link_retention, messages_scanned, orders, informational`.
- Full suite re-run after Task 3: 830 tests, OK. Working tree clean apart from this file before it was written.
