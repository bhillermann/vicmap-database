---
phase: 07-audit-foundation-and-legacy-adoption
plan: 04
subsystem: database
tags: [replace-guard, ownership, publish, adoption, postgres, live-tests]

requires:
  - phase: 07-01
    provides: audit.claim_targets, OwnershipRefused, decide_ownership
  - phase: 07-03
    provides: four Phase 7 ReasonCodes, SafeFailure target_table/owner_order_id, list_unowned_tables, adopt_table, D-126 provisioning
provides:
  - publish.TargetUnowned (pub_target_unowned) and publish.TargetOwnedByOtherOrder (pub_target_owned_by_other_order)
  - the D-123/D-125 replace guard inside _promote_in_transaction, shared by promote_order, promote_or_resume, publish_order.py and Phase 9
  - one combined PROMOTE precheck that also requires order_layers (to_regclass, SELECT, INSERT)
  - publish_order.py failure line naming target_table, order_id and owner_order_id (D-124 amendment of D-99)
  - owner-aware live fixtures (_seed_owner, owned_targets cleanup, D-126 skip, order_layers grant)
affects: [07-05, 07-06, adopt_tables CLI, Phase 9 batch (BATCH-04)]

actuals:
  tokens: 15656
  tasks: 2
  commits: 2

plan_head_before: e30df7957ecb7f552fca32ac906f128f6f8d748d
plan_head_after: b03008f9390c4100c4c2ef3448ccc2a11fb1341a
commits: 2

tech-stack:
  added: []
  patterns:
    - "ownership claim after SELECT version() and before any DDL, in the one promotion transaction"
    - "AST placement proof: claim position and except-handler order in _promote_in_transaction"
    - "live fixtures seed an owner for every prior table and delete ownership rows by target_table"

key-files:
  created:
    - .planning/phases/07-audit-foundation-and-legacy-adoption/deferred-items.md
  modified:
    - vicmap_acquire/publish.py
    - publish_order.py
    - tests/test_publish.py
    - tests/test_publish_order.py

key-decisions:
  - "Ownership refusals are PublishFailure subclasses, never PromotionFailed; the D-92 raiser set is unchanged"
  - "The PROMOTE precheck stays one has_table_privilege statement; order_layers is guarded by coalesce(... to_regclass ...)"

patterns-established:
  - "Live publish tests must name every target they publish in owned_targets so cleanup removes its order_layers row"

requirements-completed: []

coverage:
  - id: D1
    description: "Unowned live target refused before any DDL, rolled back, no marker"
    requirement: "ADOPT-02"
    verification:
      - kind: unit
        ref: "tests/test_publish.py#OwnershipGuardCompositionTest"
        status: pass
      - kind: integration
        ref: "tests/test_publish.py#LiveOwnershipGuardTest.test_a_fresh_publish_into_an_unowned_live_table_fails_closed"
        status: pass
    human_judgment: false
  - id: D2
    description: "Different owner hard-stopped naming both orders (promote_order and publish_order.main)"
    requirement: "ADOPT-02"
    verification:
      - kind: unit
        ref: "tests/test_publish_order.py#OwnershipRefusalRenderingTest"
        status: pass
      - kind: integration
        ref: "tests/test_publish.py#LiveOwnershipGuardTest.test_c_*"
        status: pass
    human_judgment: false
  - id: D3
    description: "After adoption the owner publishes; a new table records its owner with claimed_at = published_at"
    requirement: "ADOPT-02"
    verification:
      - kind: integration
        ref: "tests/test_publish.py#LiveOwnershipGuardTest.test_b_*, test_d_*"
        status: pass
    human_judgment: false
  - id: D4
    description: "Claim placement and handler order pinned by AST; combined precheck fails closed for an absent order_layers"
    requirement: "ADOPT-02"
    verification:
      - kind: unit
        ref: "tests/test_publish.py#OwnershipClaimPlacementTest"
        status: pass
      - kind: unit
        ref: "tests/test_publish.py#PublicationInsertPrivilegeTest.test_promote_precheck_also_requires_order_layers_in_the_same_statement"
        status: pass
    human_judgment: false

duration: about 45min executor time (start not timestamped; commits 09:17 and 09:21 +1100 on 2026-11-06)
completed: 2026-11-06
status: complete
---

# Phase 7 Plan 04: Replace Guard Summary

**Publishing now refuses to replace a live table that no order owns, or one that a different order owns. The check runs inside the one shared promotion transaction, before any DDL. A brand-new table records its owner atomically with its D-81 marker. All four D-127 scenarios are proven live against throwaway schemas.**

## Performance

- **Tasks:** 2 of 2
- **Files:** 4 modified, 1 created (deferred-items.md)
- **Targeted:**
  - `tests.test_publish`: 130 tests, OK, 0 skipped (116 before the new classes).
  - `tests.test_publish_order` plus `LiveOwnershipGuardTest`: 33 tests, OK, 0 skipped.
- **Full suite:** 1163 tests, OK, no skips. That is 1141 at e30df79, plus 14 in Task 1, plus 3 + 5 in Task 2.

## Accomplishments

- `publish.py`:
  - `TargetUnowned` and `TargetOwnedByOtherOrder`, each with validated `target_table`/`owner_order_id`; `str()` is the code.
  - `_ownership_failure` maps `audit.OwnershipRefused` onto those classes and never raises `PromotionFailed`.
  - `audit.claim_targets(...)` runs once, between `SELECT version()` and the layer loop. `except audit.OwnershipRefused` rolls back and raises the mapped failure, and it sits before `except Exception`.
  - The PROMOTE precheck is still one statement: `has_table_privilege(... publication, 'INSERT') AND coalesce(has_table_privilege(current_user, to_regclass(order_layers), 'SELECT') AND ... 'INSERT', false)`.
  - The module and function docstrings now cover the claim, the RESUME note and the two new failure-boundary entries.
- `publish_order.py`: the `PublishFailure` branch passes `target_table` and `owner_order_id` into `SafeFailure`, and the docstring records the D-124 amendment of D-99. Other failures render exactly as before, because no other failure class has those attributes (checked by grep).
- New tests:
  - `OwnershipGuardCompositionTest` (10)
  - `OwnershipClaimPlacementTest` (3)
  - a new `PublicationInsertPrivilegeTest` case
  - `OwnershipRefusalRenderingTest` (3)
  - `LiveOwnershipGuardTest` (5)

## Measured, Not Asserted

- **Combined precheck, run live and read-only as `vicmap_loader`:**
  - present and granted `order_layers`: `True`;
  - absent `vicmap_audit.no_such_livetest_table`: `False`, with no error;
  - `pg_catalog.pg_class` (SELECT only, no INSERT): `False`.
- **Mutants against the new offline tests (publish.py restored after each):**

  | Mutant | Result |
  |--------|--------|
  | handler removed | 1 failure, 5 errors |
  | claim removed | 9 failures |
  | claim moved after the layer loop | 7 failures |
  | old single-relation precheck | 1 failure |

  Reverting `publish_order.py` to HEAD makes `OwnershipRefusalRenderingTest` fail twice. Every mutant was caught.
- **Live (d):** the `order_layers.claimed_at` and `publication.published_at` values compared equal, and the marker OID equals the live OID.

## Live Fixtures Changed

| Fixture / class | Change |
|-----------------|--------|
| `_LivePublishMixin._ensure_audit_table` | skips (never fails) and names D-126 when `order_layers` or `adoptions` is absent |
| `_LivePublishMixin._register_fixture_cleanup` | new `owned_targets=()`; deletes `adoptions` rows, then `order_layers` rows, by target_table; runs immediately and at cleanup |
| module helpers | `_seed_owner` (superuser insert, source 'publish'); `_delete_ownership_rows`; `_require_livetest_target` (PROHIB-22 guard: `livetest_*` only, never `vmadd_address`) |
| `LivePromoteOneLayerTest` | seeds owner `TESTORDER` for its prior table; asserts afterwards that the seeded row is the only owner row (no new row written) |
| `LiveMultiLayerPromotionTest` | `owned_targets=targets` |
| `LivePromotionRollbackTest` | own cleanup deletes ownership rows for both targets; seeds owner for target_a; asserts after the induced failure that the only ownership row is target_a's seed, so target_b's in-transaction claim rolled back |
| `LiveReaderVerificationTest` | `owned_targets=(target, hidden)` |
| `LiveReaderWriteDenialTest` | `owned_targets=(target,)` |
| `_LivePublishOrderMixin._provision_order_fixture` | grants SELECT, INSERT on `vicmap_audit.order_layers` to the throwaway loader; `owned_targets=(target,)` (covers the full-run, resume, superseded and unmarked tests) |
| `LiveReaderWriteNotDeniedTest` | unchanged: it never promotes and has its own cleanup |

## DB Cleanliness (as `vicmap_loader`, read-only, no DSN printed)

After the full suite:
- the plan's acceptance command printed `livetest owner rows 0`;
- `order_layers` 0 rows and `adoptions` 0 rows;
- `orders`, `messages`, `artifacts`, `outcomes` and `publication` 0 rows each;
- `staging_validation` 2 rows (the real runs);
- 0 `livetest%` schemas and 0 `livetest%` roles;
- `vicmap.vmadd_address` OID 1560522, unchanged.

## Task Commits

1. **Task 1: replace guard in the shared promote path:** `850f74f` (feat)
2. **Task 2: name both orders on refusal; prove D-127 live:** `b03008f` (feat)

## Deviations from Plan

### Auto-fixed Issues

**1. [Rule 3 - Blocking] Leftover ownership rows from the first ripple run**
- **Found during:** Task 1, the first run of `tests.test_publish` after wiring the guard and before the fixture ripple.
- **Issue:** two live classes that passed (multi-layer and write-denial) claimed new `livetest_*` targets. The cleanup did not yet know about `order_layers`, so 4 rows were left (`livetest_ml{0,1,2}_595741`, `livetest_wd_595741`).
- **Fix:** deleted exactly those 4 rows as superuser, by name. This is the same DELETE-by-target_table the cleanup now does. Confirmed 0 rows remained, then added `owned_targets` to every live class.
- **Commit:** none (database state only).

**2. [Rule 1 - Bug] `test_publication_marker_insert_failure_rolls_back` silently changed meaning**
- **Found during:** Task 1.
- **Issue:** `fail_on="INSERT INTO"` now tripped on the ownership claim INSERT, which comes first, instead of the marker INSERT.
- **Fix:** `fail_on='INSERT INTO "vicmap_audit"."publication"'`. A check showed the claim runs first and the failing statement is the marker.
- **Commit:** `850f74f`.

**3. [Plan text] `commit_count` is 1, not 0, after a refusal**
- **Why:** `_connect` commits once after its timeout setup. Existing rollback tests already count that commit as the baseline.
- **What the tests assert:** `commit_count == 1`, meaning the promotion commit never ran, and `rollback_count == 1`.

**4. [Plan text] OwnershipRefusalRenderingTest order_id is `ORD123`, not `OK0VUZ`**
- **Why:** `tests/test_publish_order.py`'s config fixture uses `_ORDER_ID = "ORD123"`. The test asserts the config's order, which is what the plan intends.

**5. [Rule 1 - Bug in my test] Scenario run timestamps**
- **Issue:** the first draft of `LiveOwnershipGuardTest` used lowercase run timestamps, copied from older live tests. `audit.list_unowned_tables` then failed closed with `ReadFailed`, because `adoption.ValidationEvidence` requires the D-32 form `YYYYMMDDTHHMMSSZ`.
- **Fix:** the scenarios now use canonical uppercase timestamps.
- **Logged:** the underlying behaviour (one malformed `staging_validation` row fails the whole listing) is in `deferred-items.md` for 07-05/07-06. Production rows are canonical.

### Additions beyond the plan's behaviour list (no scope change)

- `OwnershipGuardCompositionTest` also proves that `promote_or_resume` reaches the same guard, and that the failure fields are validated.
- `LiveOwnershipGuardTest` (c) also asserts that, after the `publish_order.main` refusal:
  - the staged table is still staged and nothing is published;
  - no marker and no `summary.json` exist;
  - nothing is leaked.

## Known Stubs

None.

## Threat Flags

None. T-07-16 to T-07-20 are mitigated as planned. No new surface: the only new statements are the claim (in audit.py, already modelled) and the extended read-only precheck.

## Requirements

ADOPT-02 is NOT marked complete. As instructed, ADOPT-01 and ADOPT-02 complete only after 07-06, which still has the interactive adoption CLI and the D-128 operator checkpoint. PROHIB-22 stays `unresolved` in the plan register. Its evidence:
- every live target goes through `_require_livetest_target`;
- the post-suite checks above.

## Self-Check: PASSED

- FOUND: vicmap_acquire/publish.py, publish_order.py, tests/test_publish.py, tests/test_publish_order.py, deferred-items.md
- FOUND commits: 850f74f, b03008f (ancestors of HEAD on main)
- Measured: 2 commits from plan_head_before e30df79 to plan_head_after b03008f
- `grep -c 'audit.claim_targets(' vicmap_acquire/publish.py` = 1
- `grep -c 'owner_order_id=getattr(error, "owner_order_id", None)' publish_order.py` = 1
- The guard-failure one-liner printed `guard failure ok`.
