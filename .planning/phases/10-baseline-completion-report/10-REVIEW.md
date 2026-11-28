---
phase: 10-baseline-completion-report
reviewed: 2026-11-28T00:00:00Z
depth: standard
files_reviewed: 13
files_reviewed_list:
  - check_baseline.py
  - vicmap_acquire/completion.py
  - vicmap_acquire/completion_runtime.py
  - vicmap_acquire/audit.py
  - vicmap_acquire/publish.py
  - vicmap_acquire/report.py
  - vicmap_acquire/evidence.py
  - tests/test_completion.py
  - tests/test_completion_live.py
  - tests/test_completion_differential.py
  - tests/test_audit.py
  - tests/test_evidence.py
  - tests/test_publish.py
findings:
  critical: 0
  warning: 3
  info: 5
  total: 8
status: issues_found
---

# Phase 10: Code Review Report

**Reviewed:** 2026-11-28
**Depth:** standard (static reading only; no tests run, no database contacted, no CLI run)
**Files Reviewed:** 13
**Status:** issues_found

## Summary

The check is read-only in the places it can be verified statically: SQL in `audit.py` is SELECT-only with
identifier-safe composition, the reader proof rolls back after every step and table, every output scalar
passes a closed set or an `evidence` validator, and exceptions reaching the CLI are mapped to closed
reasons with no driver text. `decide_order` is pure and fails closed (a proof without a successful login,
a missing proof, an OID mismatch, or a non-True `write_denied` can never yield complete). The differential
oracle is genuinely independent of the code under test (AST-enforced import guard).

No data-loss, injection or secret-leak defect was found. The findings below are about a verdict that can
read "complete" while the scan was blind to some mail, a security-relevant reason that is flattened into
a generic one, and a handful of precision and consistency issues.

## Warnings

### WR-01: A "complete" verdict and exit 0 can hide allowlisted mail the scan could not classify

**File:** `vicmap_acquire/completion.py:652-658`, `vicmap_acquire/report.py:280` (and `assemble_completion_report`, `report.py:1117-1180`)
**Issue:** `InventoryResult.allowlisted_unrecognised_subject` (review WR-05: "so subject-template drift
cannot pass as an ordinary quiet scan") is written only into `inventory.json`. The completion report, the
`completion_check_finished` event and the exit code ignore it. If the Victorian Government changes a
ready-notification subject, the new order's mail is "unrecognised", never becomes an in-scope order, and
the check prints `result=complete`, exits 0 and tells the operator the baseline is complete. This is the
same class of vacuous success D-189 guards against for the zero-order case, in a quieter form. The
operator only sees the count if they open the sibling file.
**Fix:** Carry the count into `completion.json` (for example `totals.unrecognised_subject`) and into the
`completion_check_finished` event, and decide explicitly whether a non-zero count must downgrade
`result` to `incomplete` / exit 1 (preferred, fail closed) or be an always-printed informational figure.
If it is deliberately informational, say so in D-189 and pin it in a test, because today nothing pins it.

### WR-02: A writable reader (broken grant model) is reported as the same generic, low-urgency reason as a login problem

**File:** `vicmap_acquire/completion.py:281-282, 289-292`; `vicmap_acquire/publish.py:1404-1430`
**Issue:** `publish.verify_reader_access` treats a reader that can write as the phase's most urgent
failure (`ReaderWriteNotDenied`, T-04-02: "must never be downgraded ... remediation is immediate
revocation"). The new check turns the same condition into `write_not_denied` with the action
`check_reader_access`, shared with `reader_login_failed`, `select_denied` and `reader_query_failed`.
The reason string is distinct, but the operator action is not, and the closing line carries no
severity distinction, so a security-critical finding reads like a routine access hiccup. Exit code is
1 either way.
**Fix:** Add a dedicated action (for example `REVOKE_READER_WRITE_ACCESS`) mapped from
`WRITE_NOT_DENIED` in `_PUBLISHED_PATH_ACTIONS`, register it in `evidence._COMPLETION_ACTIONS`, and
let the remediation hint say "revoke immediately", mirroring the existing `reader_write_not_denied`
policy entry.

### WR-03: Any reader connect error, including transient server faults, is recorded as "reader login failed"

**File:** `vicmap_acquire/completion_runtime.py:178-179`; `vicmap_acquire/publish.py:1249-1267`
**Issue:** `_connect_as_reader` maps every exception from `psycopg.connect` (wrong password, missing role,
connection-slot exhaustion, network error, connect timeout) and a failed `SET statement_timeout` to
`ReaderRoleUnavailable`. `prove_tables` converts that into `ReaderOutcome(FAILED, ())`, so every marked
order becomes `reader_login_failed` with action `check_reader_access`, and the written report states a
fact ("the reader cannot log in") that was never established. The loader reads just before it succeeded,
so a transient fault on the second connection is the likely cause. The report is durable and
indistinguishable from a real access fault.
**Fix:** Distinguish authentication/authorisation failures (`psycopg.errors.InvalidPassword`,
`InvalidAuthorizationSpecification`, SQLSTATE 28xxx) from other connect failures in
`_connect_as_reader` (or in a check-specific connect), and let non-auth faults raise
`ReaderVerificationFailed` so the check fails closed with no report rather than recording a wrong reason.

## Info

### IN-01: `read_batch_lock_held` does not filter by database

**File:** `vicmap_acquire/audit.py:1408-1414`
**Issue:** `_LOCK_VISIBLE_SQL` selects from `pg_locks` without `database`. Advisory locks are
per-database, but `pg_locks` lists every database in the cluster, so another database holding the same
(classid, objid) pair would make the check refuse with `batch_lock_held`. It fails safe, and the
`VMAP` classid makes a collision unlikely, but the batch's own `_LOCK_HELD_SQL` is scoped by pid and so
did not have this exposure.
**Fix:** Add `AND database = (SELECT oid FROM pg_database WHERE datname = current_database())`.

### IN-02: `run_completion_check` docstring overstates "no report directory left behind"

**File:** `vicmap_acquire/completion.py:584-591, 660-669`
**Issue:** The docstring says any seam failure leaves no report directory. A failure writing
`completion.json` after `inventory.json` succeeded leaves a `reports/<ts>/` with only `inventory.json`
(which `adopt_tables.read_inventory_statuses` will treat as the newest valid inventory). That is
acceptable behaviour, but the documented guarantee does not cover it.
**Fix:** Reword to "a failure before the reports are written leaves nothing; a failure writing
completion.json leaves only inventory.json".

### IN-03: A stored message fingerprint of a different length aborts the whole check

**File:** `vicmap_acquire/report.py:1010-1015` (the `_require_fingerprint(value, fingerprint_hex_chars)` lambda); `vicmap_acquire/completion.py:433-439`
**Issue:** `last_published.message_fingerprint` comes from the audit ledger and is validated against the
current `fingerprint_hex_chars`. If that config value was ever changed after a delivery was recorded, the
ValueError is not caught and the check dies as `internal_failure` for every order, with nothing written.
`decide_order` would also report `newer_delivery_not_loaded` for every such order, since the lengths
differ. Fail-closed, but undiagnosable from the closed output.
**Fix:** Compare fingerprints by prefix of the shorter length, or record `message_fingerprint` as
`not_applicable` plus a `delivery_comparison_unavailable` note when the stored length differs.

### IN-04: Output validators do not re-check that a "complete" order has every table readable

**File:** `vicmap_acquire/evidence.py:1650-1672` (`completion_order_checked`); `vicmap_acquire/report.py:1033-1040`
**Issue:** The last validators before output accept `completion="complete"` with `table_count == 0` or
`readable_count < table_count`. Today `decide_order` cannot produce either, so this is a missing
defence-in-depth guard rather than a live bug, but these are the layers that exist to stop a false
"complete" reaching the operator (PROHIB-43).
**Fix:** In `completion_order_checked` require `table_count >= 1 and readable_count == table_count` when
`completion == "complete"`; in `_completion_order_row` require every table's reader entry to show
`select_ok` and `write_denied is True` for a complete order.

### IN-05: Dead constant and stale comment

**File:** `vicmap_acquire/evidence.py:723-725`; `vicmap_acquire/completion.py:18-19`
**Issue:** `evidence._COMPLETION_INFORMATIONAL_STATUSES` is referenced only by a test; `report.py` defines
its own `_COMPLETION_INFORMATIONAL_ORDER_STATUSES` from `OrderStatus` instead, so the two can drift
and the mirrored set protects nothing. The module docstring still says "Plan 10-03 wires the production
ones", which is now in `completion_runtime.py`.
**Fix:** Either have `report.py` validate informational statuses through the `evidence` set, or delete
it and its test; update the docstring.

---

_Reviewed: 2026-11-28_
_Reviewer: Claude (gsd-code-reviewer)_
_Depth: standard_
