---
phase: 10-baseline-completion-report
fixed_at: 2026-11-28T00:00:00Z
review_path: .planning/phases/10-baseline-completion-report/10-REVIEW.md
iteration: 1
findings_in_scope: 3
fixed: 3
skipped: 0
status: all_fixed
---

# Phase 10: Code Review Fix Report

**Fixed at:** 2026-11-28
**Source review:** .planning/phases/10-baseline-completion-report/10-REVIEW.md
**Iteration:** 1

**Summary:**
- Findings in scope: 3 (WR-01, WR-02, WR-03; the orchestrator limited the run to these three, so IN-01 to IN-05 were not attempted)
- Fixed: 3
- Skipped: 0

**Verification environment:** every gate ran in the isolated review-fix worktree, not the main checkout, so the figures are not reproducible from the main checkout until the temp branch is fast-forwarded in. Full suite `python -m unittest discover -s tests -p 'test_*.py'` after each fix: 2064, 2066 and 2072 tests, all OK (3 skipped). This worktree has no untracked `tests/test_wav_copy.py`, so the baseline there is 2055 rather than 2059. The live tests (`tests/test_completion_live.py`, 28 now) ran against the local dev database at 127.0.0.1 with pid-scoped `livetest_*` objects; none were skipped.

## Fixed Issues

### WR-01: A "complete" verdict and exit 0 can hide allowlisted mail the scan could not classify

**Files modified:** `vicmap_acquire/completion.py`, `vicmap_acquire/evidence.py`, `vicmap_acquire/report.py`, `tests/test_completion.py`, `tests/test_completion_differential.py`, `tests/test_evidence.py`
**Commit:** d32706b
**Status:** fixed: requires human verification (logic change to the exit rule and result)
**Applied fix:** Fail closed. The scan's `allowlisted_unrecognised_subject` count now reaches `completion.json` as `totals.unclassified_mail`, and the `completion_check_finished` event gains `unclassified_mail_count`. When it is above zero, `result` is `incomplete` in both places and the exit code is 1, even if every order is complete. The cause is named by one new scan-wide action, `review_unclassified_mail`, rendered as top-level `scan_action` in `completion.json` and in the closing event (`not_applicable` when the count is zero). `review_unclassified_mail` lives in its own closed set `evidence._COMPLETION_SCAN_ACTIONS`, not in `_COMPLETION_ACTIONS`, so it can never appear on an order line, and the existing per-order action and reason sets are unchanged. `completion_exit_code(verdicts, *, unrecognised_subject)` takes the count as a required keyword with validation (no default, so a caller that forgets it fails loudly). The finished-event validator refuses a `complete` result with a non-zero count and refuses a count without its action (and the reverse). The differential oracle gained its own copy of the rule (`_oracle_exit(completions, unrecognised)`, no imports from the code under test; the AST independence guard still passes), and the exit enumeration now runs every verdict tuple against counts 0, 1 and 7. Naming note: output keys and values say "unclassified mail", not "subject", because the existing events guard test forbids the substring "subject" in rendered events. No `ReasonCode` or stage was added, so the 24 stages and 93 reasons pins are unchanged; the new set and action are pinned in `Phase10VocabularyTest`. D-189 in CONTEXT was not edited; the behaviour is now pinned by tests instead.

### WR-02: A writable reader is reported as the same generic, low-urgency reason as a login problem

**Files modified:** `vicmap_acquire/completion.py`, `vicmap_acquire/evidence.py`, `tests/test_completion.py`, `tests/test_completion_differential.py`, `tests/test_evidence.py`
**Commit:** bc5b096
**Applied fix:** Added `CompletionAction.REVOKE_READER_WRITE = "revoke_reader_write"`, mapped from `CompletionReason.WRITE_NOT_DENIED` in `_PUBLISHED_PATH_ACTIONS`, and registered it in `evidence._COMPLETION_ACTIONS`. `reader_login_failed`, `select_denied` and `reader_query_failed` keep `check_reader_access`. The oracle's reason-to-action table and its D-190 docstring, the `Phase10VocabularyTest` literal pin, the unit expectation and a new CLI-level test (`WritableReaderActionTest`, covering the order line, the `operator_actions` entry and that only `write_not_denied` maps to the new action) were updated in the same commit.

### WR-03: Any reader connect error, including transient server faults, is recorded as "reader login failed"

**Files modified:** `vicmap_acquire/publish.py`, `vicmap_acquire/completion_runtime.py`, `tests/test_publish.py`, `tests/test_completion.py`, `tests/test_completion_live.py`
**Commit:** 68fec85
**Status:** fixed: requires human verification (error-classification logic)
**Applied fix:** `_connect_as_reader` now raises a new `ReaderLoginRefused`, a subclass of `ReaderRoleUnavailable` with the same code `reader_role_unavailable`, only for an authentication or authorisation failure. Every other connect failure (network, timeout, exhausted connection slots, a failed timeout `SET`) stays the plain parent, so the batch's `verify_reader_access` and every existing `except ReaderRoleUnavailable` behave exactly as before. In `completion_runtime.prove_tables`, `ReaderLoginRefused` still becomes `ReaderOutcome(FAILED, ())` (so `reader_login_failed`), while the plain `ReaderRoleUnavailable` now raises `CompletionFailure("db_connection_failed")`: the check fails closed with exit 1, no report and no `reader_login_failed` claim. `db_connection_failed` already exists in `ReasonCode`, so no vocabulary pin moved. No driver text reaches any output (`raise ... from None`, `__cause__` is None, tests assert it).

Deviation from the suggested fix: the review (and the orchestrator guidance) proposed testing for SQLSTATE class 28. That does not work at connect time. I measured it against the local dev database: `psycopg.connect` raises a plain `OperationalError` with `sqlstate=None` for a refused login (wrong password, missing role) and for a refused TCP connection alike, so no 28xxx code is ever exposed on that path. `_is_authentication_failure` therefore checks class 28 where it is available (`sqlstate` starting "28", `InvalidPassword`, `InvalidAuthorizationSpecification`) and otherwise recognises the server's `FATAL:` text for the class-28 conditions in memory only (`authentication failed`, `no pg_hba.conf entry`, `is not permitted to log in`, `role "x" does not exist`). The text is never stored, raised or printed. It is deliberately conservative: anything unmatched (another server locale, any other fault) is treated as a connectivity failure, so a misread can only turn a refused login into a no-report connectivity failure, never the reverse. This is the locale-dependent part, worth a human look. Live tests confirm real libpq behaviour: a wrong password and a missing role are `ReaderLoginRefused`, a refused TCP connection (port 1) is the plain `ReaderRoleUnavailable`, and the existing live `test_a_wrong_reader_password_is_reader_login_failed` still passes end to end. Unit tests cover the classifier with refused cases and not-refused cases (too many clients, reserved slots, database missing, starting up, timeouts, client-side text).

## Skipped Issues

None. IN-01 to IN-05 were out of scope for this run.

---

_Fixed: 2026-11-28_
_Fixer: Claude (gsd-code-fixer)_
_Iteration: 1_
