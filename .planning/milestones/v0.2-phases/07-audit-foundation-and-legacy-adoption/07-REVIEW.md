---
phase: 07-audit-foundation-and-legacy-adoption
reviewed: 2026-11-09T00:00:00Z
depth: standard
files_reviewed: 17
files_reviewed_list:
  - adopt_tables.py
  - db/provision_vicmap_audit_v2.sql
  - publish_order.py
  - vicmap_acquire/adoption.py
  - vicmap_acquire/audit.py
  - vicmap_acquire/evidence.py
  - vicmap_acquire/publish.py
  - tests/test_adopt_tables.py
  - tests/test_adoption.py
  - tests/test_adoption_differential.py
  - tests/test_audit.py
  - tests/test_audit_provision.py
  - tests/test_evidence.py
  - tests/test_manifest.py
  - tests/test_publish.py
  - tests/test_publish_order.py
  - tests/test_staging.py
findings:
  critical: 0
  warning: 0
  info: 5
  total: 5
status: clean
---

# Phase 7: Code Review Report (iteration 3, final)

**Reviewed:** 2026-11-09
**Depth:** standard (static only; no database connection, no tests run)
**Files Reviewed:** 17
**Status:** clean (no Critical or Warning findings; 5 Info items remain)

## Summary

This review re-checked the phase after two fix commits: d668ce3, which fixed the iteration-2 warning, and 89da839, which updated the IN-05 docstrings. Both are correct, and no regression turned up.

**d668ce3 (`read_inventory_statuses`, `vicmap_acquire/adoption.py:339-342`) is verified.** The `except` clause now covers `OSError, ValueError, RecursionError, MemoryError`. That catches every way `iterdir`, `read_text` and `json.loads` can fail on a hostile file, so the function returns `None` as its docstring promises. The caller (`adopt_tables.py:312-316`) then reports that no inventory report could be read, and the review continues instead of ending as `internal_failure`. The two new tests, a file nested 200000 deep and a patched `MemoryError`, exercise exactly these paths. The manifest reader `collect_manifest_evidence` already handled these errors, so the two readers are now consistent.

**89da839 (docstrings, IN-05) mostly addresses the finding.**
- The `publish.py` module docstring now says "three" reason codes and names `pub_target_not_a_table`.
- The `claim_targets` docstring now lists `LIVE_NOT_A_TABLE`.
- The `publish_order.py` docstring now lists `pub_target_not_a_table`.

Two lines are still overlong (IN-05 below).

**A fresh pass over the core paths found no new defects.** It covered:
- `_STATE_SQL`, `claim_targets` and `decide_ownership` (the WR-02 changes).
- `adopt_table`: it takes the SHARE lock, re-checks the OID and the table facts, then runs the two inserts, and rolls back on every exit that does not commit.
- `list_unowned_tables`.
- `adopt_tables.main`: it refuses without a TTY before reading config, environment or database. A table with an unconstrained SRID is shown and counted without stopping the loop, and the exit code is 1 when any table failed.
- `_ask`, which discards typed-ahead input first.
- `_choose_order`, which follows the D-122 re-prompt rules.

The earlier fixes (36d70d4, 02efd58, 577c35d, 6acab0f) still hold.

## Info

### IN-01: The `audit.py` docstring overstates "SELECT and INSERT only" (carried forward)

**File:** `vicmap_acquire/audit.py:17-20`
**Issue:** The module docstring says the module "issues only `SELECT` and `INSERT`". `adopt_table` also issues `LOCK TABLE ... IN SHARE MODE`, and `_open_session` issues `SET`. Neither writes to an audit table, but someone checking which privileges the module needs would be misled.
**Fix:** Reword it to "writes only INSERT and reads only SELECT; it takes a SHARE lock on the adopted table and sets session timeouts".

### IN-02: `OwnerSuggestion.inventory_status` is computed but the CLI never reads it (carried forward)

**File:** `vicmap_acquire/adoption.py:435-440`, `adopt_tables.py:112-122,142`
**Issue:** The CLI works out the inventory text again with `_inventory_text` from the raw mapping, so the same fact has two sources that could drift apart.
**Fix:** Have `_table_block` use `suggestion.inventory_status`, or remove the field.

### IN-03: Other modules use underscore-private helpers (carried forward)

**File:** `adopt_tables.py:189`, `vicmap_acquire/audit.py:141,143,179,190-192,203`, `vicmap_acquire/adoption.py:233,331,355`
**Issue:** Several helpers that are private by name are used from other modules: `evidence._require_order_id`, `evidence._require_target_table`, `evidence._REPORT_DIRECTORY_NAME`, `staging._identifier` and `staging._FORBIDDEN_SCHEMA_NAMES`. Renaming one of them would break those modules without warning.
**Fix:** Expose public validators and import those instead.

### IN-04: Config allows `publish_schema = "vicmap_audit"`, and Ctrl-C prints a traceback (carried forward)

**File:** `vicmap_acquire/audit.py:530,192`, `adopt_tables.py:427-428`
**Issue:**
- `staging._FORBIDDEN_SCHEMA_NAMES` holds only `{"public"}`. If `publish_schema` were set to `vicmap_audit`, the audit tables would be listed as adoptable and treated as publish targets.
- A `KeyboardInterrupt` during a prompt is re-raised, which prints a Python traceback outside the closed-vocabulary output.

**Fix:** Add `AUDIT_SCHEMA` to the forbidden set in both places. Wrap the entry point so that a `KeyboardInterrupt` raises `SystemExit(130)`.

### IN-05: Commit 89da839 left two docstring lines overlong

**File:** `vicmap_acquire/publish.py:79-80`, `publish_order.py:42`
**Issue:** Line 80 of `publish.py` is still 119 characters, and line 42 of `publish_order.py` goes past the file's wrap width. This is cosmetic only.
**Fix:** Re-wrap both paragraphs. Optionally, also note in the `pub_target_unowned` hint documentation that a table with unconstrained geometry must be constrained before it can be adopted.

---

_Reviewed: 2026-11-09_
_Reviewer: Claude (gsd-code-reviewer)_
_Depth: standard_
