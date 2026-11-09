---
phase: 07-audit-foundation-and-legacy-adoption
fixed_at: 2026-11-09T00:00:00Z
review_path: .planning/phases/07-audit-foundation-and-legacy-adoption/07-REVIEW.md
iteration: 2
findings_in_scope: 1
fixed: 1
skipped: 0
status: all_fixed
---

# Phase 7: Code Review Fix Report

**Fixed at:** 2026-11-09
**Source review:** .planning/phases/07-audit-foundation-and-legacy-adoption/07-REVIEW.md
**Iteration:** 2

**Summary:**
- Findings in scope: 1 (WR-01)
- Fixed: 1
- Skipped: 0
- Also done on request: IN-05 docstring fixes (docs only, separate commit)

## Fixed Issues

### WR-01: `read_inventory_statuses` crashes the review on a hostile or oversized `inventory.json`

**Files modified:** `vicmap_acquire/adoption.py`, `tests/test_adoption.py`
**Commit:** d668ce3
**Applied fix:** `read_inventory_statuses` now catches `RecursionError` and `MemoryError` alongside `OSError` and `ValueError` and returns `None` ("no inventory", per its docstring and D-130). No file-size cap was added. Two tests were added in `InventoryStatusTest`: a 200000-deep nested `inventory.json`, and a `Path.read_text` that raises `MemoryError`.
**Measured:** with `adoption.py` reverted to the previous commit's version, both new tests error (`FAILED (errors=2)`, `RecursionError` and `MemoryError` propagate). With the fix, `InventoryStatusTest` passes (9 tests).

## Additional docs-only commit (IN-05, no behaviour change)

**Files modified:** `vicmap_acquire/publish.py`, `vicmap_acquire/audit.py`, `publish_order.py`
**Commit:** 89da839
- `publish.py` module docstring: "adds two" is now "adds three" and names `pub_target_not_a_table`. The overlong WR-02 sentence is re-wrapped.
- `audit.claim_targets` docstring: now lists `LIVE_NOT_A_TABLE` among the immediate refusals.
- `publish_order.py` module docstring: now names `pub_target_not_a_table`.
- Not done: the optional hint-documentation note about unconstrained geometry. The other Info items (IN-01 to IN-04) are out of scope and untouched.

## Verification

Ran in the main checkout (no worktree), via `nix develop path:. -c python -m unittest discover -s tests`: 1221 tests, OK, 0 skipped (1219 before, plus the 2 new tests).

Database read-only check after the run: `order_layers` has 1 row (vmadd_address, OK0VUZ, adoption); `adoptions` has 1; `publication` has 1; no `livetest%` schemas or roles. `vicmap.vmadd_address` was not touched.

---

_Fixed: 2026-11-09_
_Fixer: Claude (gsd-code-fixer)_
_Iteration: 2_
