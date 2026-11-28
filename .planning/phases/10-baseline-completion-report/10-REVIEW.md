---
phase: 10-baseline-completion-report
reviewed: 2026-11-28T00:00:00Z
depth: standard
iteration: 2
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
  warning: 0
  info: 9
  total: 9
status: clean
---

# Phase 10: Code Review Report (iteration 2)

**Reviewed:** 2026-11-28
**Depth:** standard (static reading only; no tests run, no database or mailbox contacted, no CLI run; `python -m py_compile` passed on the six touched source files)
**Files Reviewed:** 13
**Status:** clean (no critical or warning findings; 9 info items)

## Summary

This pass verified the three iteration-1 fixes (commits d32706b, bc5b096, 68fec85) by reading the diffs and
the surrounding code. All three are correct and complete as far as static reading can show, and none
introduced a defect that rises to warning level.

**WR-01 (unclassified allowlisted mail) - verified fixed.** `totals["unclassified_mail"]` is computed once in
`assemble_completion_report` from `result.allowlisted_unrecognised_subject`, validated with `_require_count`,
and threaded to all three consumers: the report `result`, the closing event (`_events_for`) and the exit code
(`completion_exit_code`). The exit rule `not verdicts or unrecognised_subject > 0 -> 1` is fail-closed; the
count is a required keyword with bool/negative rejection (`_is_integer` is used, so `True` is refused). The
event validator rejects `complete` with a non-zero count and rejects a count and action that disagree. The new
scan action lives in `_COMPLETION_SCAN_ACTIONS`, not `_COMPLETION_ACTIONS`, so `completion_order_checked`
cannot emit it on an order line. No output key or value contains the word "subject". The differential oracle
(`_oracle_exit`) restates the rule with no imports from the code under test, the exit enumeration crosses every
verdict tuple with counts 0, 1 and 7, and a "the rule must bite" assertion guards against a vacuous pass. The
oracle is independent for the exit rule. It does not cover the two other places the same rule is coded (see
IN-08).

**WR-02 (writable reader) - verified fixed.** `WRITE_NOT_DENIED` now maps to `REVOKE_READER_WRITE`, the value
is in `evidence._COMPLETION_ACTIONS`, the oracle table and a CLI-level test pin it, and the other three reader
reasons still map to `check_reader_access`. The order-line validator only requires "incomplete order has some
action", so the new action pairs correctly. Nothing else in the source tree enumerates the actions.

**WR-03 (login classification) - verified fixed, fails in the conservative direction.** `_is_authentication_failure`
returns True only for (a) an SQLSTATE starting "28", (b) `InvalidPassword` / `InvalidAuthorizationSpecification`,
or (c) an `OperationalError` whose lower-cased text contains `fatal:` and one of three fixed markers or the
`role "..." does not exist` pattern. Every unmatched input (another server locale, timeouts, network faults,
`too many clients`, `remaining connection slots`, `database ... does not exist`, `starting up`, non-psycopg
exceptions, client-side text without `FATAL:`) falls through to the plain `ReaderRoleUnavailable`, which
`prove_tables` turns into `CompletionFailure("db_connection_failed")`: exit 1, no report, no
`reader_login_failed` claim. The misread therefore can only turn a refused login into a connectivity failure,
never the reverse, which is the safe direction; the exit code is 1 either way, so no path yields a false
"complete". The `except` order in `prove_tables` is correct (subclass first). No driver text reaches output:
the text is inspected in memory in `_is_authentication_failure` and not stored; both raises use `from None`
(`__cause__` is None, asserted by the tests); the CLI maps only the closed `error.code`. The batch's
`verify_reader_access` and every other `except ReaderRoleUnavailable` catch the parent and behave as before.
The empty-password path cannot be mistaken for a connectivity fault, because
`production_completion_runtime` rejects a missing or empty reader password as `config_invalid` before any
seam runs.

No new bugs, security vulnerabilities or data-loss risks were found. The iteration-1 Info items were not
in scope for the fix run and still apply; they are carried forward below, followed by four new Info items.

## Info

### IN-01: `read_batch_lock_held` does not filter by database (carried)

**File:** `vicmap_acquire/audit.py:1408-1414`
**Issue:** `_LOCK_VISIBLE_SQL` selects from `pg_locks` without `database`. Advisory locks are per-database,
but `pg_locks` lists every database in the cluster, so an unrelated database holding the same (classid, objid)
pair would make the check refuse with `batch_lock_held`. It fails safe and the collision is unlikely.
**Fix:** Add `AND database = (SELECT oid FROM pg_database WHERE datname = current_database())`.

### IN-02: `run_completion_check` docstring overstates "no report directory left behind" (carried)

**File:** `vicmap_acquire/completion.py:~605-612, ~690-700`
**Issue:** The docstring says any seam failure leaves no report directory. A failure writing `completion.json`
after `inventory.json` succeeded leaves a `reports/<ts>/` holding only `inventory.json`.
**Fix:** Reword to "a failure before the reports are written leaves nothing; a failure writing
completion.json leaves only inventory.json".

### IN-03: A stored message fingerprint of a different length aborts the whole check (carried)

**File:** `vicmap_acquire/report.py:~1010-1015`; `vicmap_acquire/completion.py:~433-439`
**Issue:** `last_published.message_fingerprint` is validated against the current `fingerprint_hex_chars`. If
that setting changed after a delivery was recorded, the uncaught `ValueError` ends the run as
`internal_failure` for every order with nothing written. Fail-closed but undiagnosable from closed output.
**Fix:** Compare by the shorter prefix, or record `not_applicable` plus a note when the lengths differ.

### IN-04: Output validators do not re-check that a "complete" order has every table readable (carried)

**File:** `vicmap_acquire/evidence.py:1650-1672` (`completion_order_checked`); `vicmap_acquire/report.py:~1033-1040`
**Issue:** The final validators accept `completion="complete"` with `table_count == 0` or
`readable_count < table_count`. `decide_order` cannot produce either today, so this is a missing
defence-in-depth guard (PROHIB-43), not a live bug.
**Fix:** Require `table_count >= 1 and readable_count == table_count` for `complete` in
`completion_order_checked`, and require every table's reader entry to show `select_ok` and
`write_denied is True` in `_completion_order_row`.

### IN-05: Dead constant and stale comment (carried)

**File:** `vicmap_acquire/evidence.py:723-725`; `vicmap_acquire/completion.py:18-19`
**Issue:** `evidence._COMPLETION_INFORMATIONAL_STATUSES` is referenced only by `tests/test_evidence.py:3396`;
`report.py` defines its own set from `OrderStatus`, so the two can drift. The completion.py module docstring
still says "Plan 10-03 wires the production ones", which now live in `completion_runtime.py`.
**Fix:** Validate through the `evidence` set in `report.py`, or delete the constant and its test; update the
docstring.

### IN-06: Exit-rule and reader-failure documentation is stale after the fixes

**File:** `check_baseline.py:7-9`; `vicmap_acquire/publish.py:1646-1649`
**Issue:** The `check_baseline.py` docstring still says the command "exits 0 only when at least one order was
checked and every one is complete", which omits the WR-01 condition (no unclassified allowlisted mail). The
`verify_reader_tables` docstring says `ReaderRoleUnavailable` "is otherwise raised only for a failed login";
it is also raised for network faults, timeouts, slot exhaustion and a failed timeout `SET`, which is exactly
the distinction WR-03 introduced. D-189 in CONTEXT was knowingly left unedited, so the written contract and
the behaviour now differ.
**Fix:** Add "and the scan saw no allowlisted mail it could not classify" to the CLI docstring; reword the
publish docstring to "a failed or refused login or any other connect fault (``ReaderLoginRefused`` marks the
refused case)"; amend D-189.

### IN-07: The WR-03 marker match runs over the whole driver message and is English-only

**File:** `vicmap_acquire/publish.py:1243-1278` (`_AUTH_FAILURE_MARKERS`, `_ROLE_MISSING`, `_is_authentication_failure`)
**Issue:** Three small points, none a defect today. (1) The markers are searched in the entire libpq text, which
also echoes host, port, user and database names, so an identifier containing a marker phrase could in theory
mislabel a connectivity fault as a refusal; this needs a hostile or contrived database name and the result is
still exit 1, but anchoring the search after the last `FATAL:` would remove it. (2) A genuine refused login
from a non-English server is reported as `db_connection_failed`, which is safe but misleading; the operator
learns nothing about the credential. (3) `from None` clears `__cause__`, but `__context__` still holds the
driver exception on both new raises; the CLI never prints tracebacks, so this is theoretical, though the tests
assert only `__cause__`.
**Fix:** Search `message.rsplit("fatal:", 1)[-1]`; document the English-server assumption next to
`db_connection_failed`'s operator hint; optionally assert `__suppress_context__` in the tests.

### IN-08: The WR-01 rule is coded three times and the oracle covers only one copy

**File:** `vicmap_acquire/report.py:1215-1221`; `vicmap_acquire/completion.py:~585-594` (`_events_for`); `vicmap_acquire/completion.py:~474-488`; `vicmap_acquire/evidence.py:1735-1741`; `tests/test_completion_differential.py:274-281`
**Issue:** "Complete only if orders exist, none is incomplete and the unclassified count is zero" is expressed
independently in the report `result`, the finished-event `result` and `completion_exit_code`, and re-checked
in the event validator. The differential oracle exercises only the exit code; the report and event `result`
are pinned by example tests, not by the oracle. The oracle's `_oracle_exit(completions, unrecognised=0)` also
has a default, unlike the code under test, so an oracle call that forgets the count silently reads 0. Separately,
`COMPLETION_REPORT_SCHEMA_VERSION` stays 1 although `completion.json` gained the required keys `scan_action` and
`totals.unclassified_mail`; no reader exists yet, but earlier runs' files (including the live-proof folders)
lack them.
**Fix:** Derive the report and event `result` from one shared helper (or have the oracle also judge them);
make the oracle's count a required argument; bump the schema version or document that v1 gained keys.

### IN-09: The WR-01 fail-closed rule has no acknowledgement path and was not re-proven live

**File:** `vicmap_acquire/completion.py:482-488`; `vicmap_acquire/inventory.py:288-293`
**Issue:** Any allowlisted-sender mail whose subject matches none of the four templates now makes every run
exit 1 for as long as the message sits inside the scan window; the count never decays and the operator has no
way to mark a known-benign message. D-105 records that `Your verification code` from
`gis.helpdesk@delwp.vic.gov.au` deliberately "stays unrecognised", so if that sender is in the operator's
allowlist (not visible in source; the Phase 6 live scan showed `allowlisted_unrecognised_subject` 0 over 416
messages, which suggests it is not) every such message would pin the check at incomplete. The 10-05 live proof
(28 of 28 complete) predates the WR-01 change, and the fix run's live tests did not exercise a real inbox.
This is a policy trade-off, not a defect, and the direction is the safe one.
**Fix:** Re-run the live proof once to confirm `unclassified_mail_count` is 0 on the real mailbox; if benign
allowlisted templates exist, either add them to `SUBJECT_TEMPLATES` as a non-delivery kind or document the
operator procedure for the `review_unclassified_mail` action.

---

_Reviewed: 2026-11-28_
_Reviewer: Claude (gsd-code-reviewer)_
_Depth: standard_
