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
  warning: 4
  info: 4
  total: 8
status: issues_found
---

# Phase 7: Code Review Report

**Reviewed:** 2026-11-09
**Depth:** standard (static only; no database connection was made)
**Files Reviewed:** 17
**Status:** issues_found

## Summary

The key security properties hold under static trace:

- The ownership guard (`audit.claim_targets`) runs on the promotion cursor right after `SELECT version()` and before any DDL for any layer. A refusal rolls back and is mapped to `TargetUnowned` / `TargetOwnedByOtherOrder`, never `PromotionFailed`.
- `adopt_table` takes `LOCK TABLE ... IN SHARE MODE`, re-checks OID, exact count, geometry and digest under the lock, and writes only `order_layers` and `adoptions` rows. No publication marker is written.
- `adopt_tables.py` refuses without both stdin and stdout being TTYs before any config, env or DB read. `--list` only calls the read-only `list_unowned_tables`. The only flags are `--config` and `--list`.
- `audit.py` issues only SELECT, INSERT, LOCK and SET. The SQL grants SELECT and INSERT only.
- Printed values are regex-validated, so no terminal escape can reach the screen. Failure output is built from validated scalars and rendered as JSON.

No blocker was found. The defects below are robustness gaps. WR-01 and WR-02 can stop a legacy table from being adopted. WR-03 is the one place where D-122 (each table needs its own typed `accept`) can be bypassed by operator input.

## Warnings

### WR-01: One unconstrained geometry column (SRID 0) aborts the whole listing and every adoption

**File:** `vicmap_acquire/audit.py:656-664` (also `vicmap_acquire/adoption.py:66-71`)
**Issue:** `_read_table_facts` builds `adoption.GeometryColumn(...)` from `geometry_columns`. `GeometryColumn.__post_init__` rejects `srid < 1`. PostGIS reports `srid = 0` for an unconstrained `geometry` column, and a legacy table is exactly where one would be found. The `ValueError` escapes `list_unowned_tables` through `except Exception: raise ReadFailed()`. `adopt_tables.py` then prints a single generic `db_audit_read_failed` and exits. The operator cannot list or adopt any table, including the healthy ones, and gets no hint which table caused it. `adopt_table` re-reads facts through the same function, so the same failure applies there. A schema with no unconstrained columns is unaffected.
**Fix:** Let the model represent an unknown SRID, for example `srid >= 0` with 0 rendered as "unconstrained". Alternatively, catch `ValueError` per table in `list_unowned_tables`, skip that table, and count it in a "could not be summarised" figure the CLI prints, the way `skipped` manifests are already reported.

```python
if isinstance(self.srid, bool) or not isinstance(self.srid, int) or not 0 <= self.srid <= _MAX_SRID:
    raise ValueError("srid must be an integer from 0 to 998999")
```

### WR-02: The replace guard and the adoption listing disagree on what "live" means, which can leave a dead end

**File:** `vicmap_acquire/audit.py:135-140` (`_STATE_SQL`) versus `vicmap_acquire/audit.py:589-599` (`_UNOWNED_SQL`)
**Issue:** `claim_targets` treats any `pg_class` row with the target's name in the publish schema as live. That includes views, materialized views, foreign tables, partitions and extension-owned tables. `_UNOWNED_SQL` lists only `relkind IN ('r','p')`, non-partition, non-extension tables. A non-table relation with a target name therefore gives `pub_target_unowned`, whose hint says "adopt the live table with adopt_tables". `adopt_tables.py` never lists that relation, so the hint cannot be followed. The same applies to a partition whose name has target shape.
**Fix:** Make both queries use the same predicate. Either apply the `relkind`, `relispartition` and extension filters in `_STATE_SQL`, or add a distinct refusal reason such as `pub_target_not_a_table` so the operator is not told to adopt something adoption can never list.

### WR-03: Type-ahead or pasted input can answer a later table's prompt before its facts are seen

**File:** `adopt_tables.py:145-153` (`_ask`) and `adopt_tables.py:318-339` (the loop)
**Issue:** D-122 requires an explicit typed `accept` for each table, with the facts shown first. `_ask` calls `stdin.readline()` on the TTY, which returns whatever is already buffered. Between tables the process does `audit.adopt_table` (a SHARE lock wait of up to `lock_timeout`, plus an exact `count(*)`), so there is a real window where keystrokes arrive late. Pasting `accept\naccept\n` into the terminal, or key-repeat on Enter, is consumed as the answer to table N+1, and that table is adopted without the operator reading its block. `test_two_tables_are_offered_in_sorted_order_each_with_its_own_answer` and `test_a_changed_table_does_not_stop_the_next_one` rely on pre-supplied multi-line input, which shows this path is accepted behaviour. A TTY-ness check does not prevent it.
**Fix:** Discard pending terminal input before printing each table's prompt.

```python
import termios

def _flush_pending_input(stdin):
    try:
        termios.tcflush(stdin.fileno(), termios.TCIFLUSH)
    except (OSError, ValueError, termios.error, AttributeError):
        pass  # not a real terminal (tests)
```

Call it after printing the table block and before the first `_ask`. Also flush before the override confirmation prompt.

### WR-04: `collect_manifest_evidence` can be aborted by a hostile or corrupt manifest

**File:** `vicmap_acquire/adoption.py:289-292`
**Issue:** The per-run `except (manifest.ManifestFailure, OSError, ValueError)` does not cover everything `read_manifest` can raise. `json.loads` on deeply nested JSON raises `RecursionError`. A very large `manifest.json` raises `MemoryError`, because `read_text` has no size cap. Both propagate to `adopt_tables.main`'s catch-all, so the entire review ends as `internal_failure` instead of counting that run as skipped. The docstring promises that "every other run directory" is skipped and counted. The digest sidecar sits in the same directory as the manifest, so the digest check detects corruption but not tampering.
**Fix:** Catch `(RecursionError, MemoryError)` in the same clause and count a skip. Optionally reject `manifest.json` above a fixed size before reading it.

## Info

### IN-01: `audit.py` docstring overstates "SELECT and INSERT only"

**File:** `vicmap_acquire/audit.py:18-21`
**Issue:** The module docstring says it "issues only SELECT and INSERT". `adopt_table` also issues `LOCK TABLE ... IN SHARE MODE`, and `_open_session` issues `SET` statements. Neither writes to an audit table, but the stated invariant is not literally true, and a reader auditing for DDL or other privileges will be misled.
**Fix:** Reword to "writes only INSERT, reads only SELECT; takes a SHARE lock on the adopted table and sets session timeouts".

### IN-02: `OwnerSuggestion.inventory_status` is computed but never read by the CLI

**File:** `vicmap_acquire/adoption.py:413`, `adopt_tables.py:106-116`
**Issue:** `suggest_owner` fills `inventory_status`. `adopt_tables.py` ignores it and recomputes the text through `_inventory_text` from the raw mapping. Two sources of truth for the same fact can drift, and the unused field implies a contract that does not exist.
**Fix:** Have `_table_block` use `suggestion.inventory_status`, or remove the field.

### IN-03: Cross-module use of private helpers

**File:** `adopt_tables.py:162`, `vicmap_acquire/audit.py:127,167,168,169`, `vicmap_acquire/adoption.py` (several)
**Issue:** `evidence._require_order_id`, `evidence._require_target_table`, `staging._identifier` and `staging._FORBIDDEN_SCHEMA_NAMES` are underscore-private to their modules but are called from `audit.py`, `adoption.py` and `adopt_tables.py`. A rename inside `evidence` or `staging` becomes a silent cross-module break.
**Fix:** Expose public validators, for example `evidence.require_order_id`, and import those.

### IN-04: Config allows `publish_schema = "vicmap_audit"`, and Ctrl-C produces a traceback

**File:** `vicmap_acquire/audit.py:503`, `adopt_tables.py:387-388`
**Issue:** `AuditPolicy` and `validate_database_policy` forbid only `public`. If an operator set `publish_schema` to `vicmap_audit`, `list_unowned_tables` would list the audit tables themselves as adoptable, and `claim_targets` would treat them as publish targets. It needs a misconfiguration to trigger, but a one-line guard closes it. Separately, `KeyboardInterrupt` during a prompt is re-raised and prints a Python traceback. It carries no secret, but it is outside the closed-vocabulary output. Catch it in the `__main__` entry point and exit 130 with no output.
**Fix:** Add `AUDIT_SCHEMA` to the forbidden publish-schema set in `AuditPolicy.__post_init__` and `_validate_claim`. Wrap the entry point in `try/except KeyboardInterrupt: raise SystemExit(130)`.

---

_Reviewed: 2026-11-09_
_Reviewer: Claude (gsd-code-reviewer)_
_Depth: standard_
