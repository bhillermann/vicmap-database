---
phase: 13-scoped-credential-and-failure-email
fixed_at: 2026-12-16T00:00:00Z
review_path: .planning/phases/13-scoped-credential-and-failure-email/13-REVIEW.md
iteration: 1
findings_in_scope: 4
fixed: 4
skipped: 0
status: all_fixed
---

# Phase 13: Code Review Fix Report

**Fixed at:** 2026-12-16
**Source review:** .planning/phases/13-scoped-credential-and-failure-email/13-REVIEW.md
**Iteration:** 1

**Summary:**
- Findings in scope: 4 (Critical and Warning; Info findings IN-01 to IN-05 were out of scope)
- Fixed: 4
- Skipped: 0

All fixes were made in an isolated worktree, committed one per finding, then fast-forwarded onto `main`. The worktree, its temp branch and the recovery sentinel are removed. Each fix was committed with plain `git commit` in the `fix(13): <id> ...` format, with the Claude-Session trailer. The repository's commit-msg hook limits the body to 3 one-line bullets.

## Fixed Issues

### WR-04: Recipient pattern accepts addresses Graph rejects, so a typo gives a permanent silent send failure

**Files modified:** `vicmap_acquire/config.py`, `nix/module.nix`, `nix/checks.nix`, `tests/test_notify_recipient_pattern.py` (new)
**Commit:** 78431d4
**Status:** fixed: requires human verification (pattern logic; see the test evidence below)
**Applied fix:**
- The pattern is now `local-atoms-joined-by-single-dots @ labels. final-label`.
  - Local atoms use `[A-Za-z0-9_%+-]+`.
  - Domain labels start and end with a letter or digit.
  - The final label starts with a letter and has at least 2 characters.
- The pattern is plain POSIX ERE with no lookaround. Nix's `builtins.match` has no lookahead, so the reviewer's `(?!...)` suggestion could not be used as written.
- The 64-character local-part cap cannot be expressed across the dots in an ERE, so it is checked separately in `_notify_recipients` (Python) and `badRecipientIndices` (Nix).
- The final label may contain hyphens, so punycode TLDs such as `xn--p1ai` are still accepted. This is slightly looser than the reviewer's "alphabetic TLD" wording. `a@1.2` and `a@x.c` are refused.
- `nix/checks.nix` gained seven refusal rows in `module-assertions`: doubled, leading and trailing dot, hyphen-edged domain labels, a numeric TLD, and a 65-character local part.

**Differential evidence (new `tests/test_notify_recipient_pattern.py`):**
- An oracle that uses no regex (split-based, written separately from the pattern) is compared with three things over 22,275 strings. The strings are an exhaustive product over `a1-.@` up to length 6, the reviewed cases, and 3,000 seeded random strings. The three things compared are:
  - the Python loader (`_notify_recipients`),
  - the Nix pattern evaluated by `nix-instantiate --eval` using the literal text lifted from `nix/module.nix`,
  - the oracle itself.
- A separate test requires the Nix pattern text and `config._NOTIFY_RECIPIENT_PATTERN` to be identical. The Nix test skips if `nix-instantiate` is not on the PATH.
- Mutation check: changing the Nix domain-label part back to the loose form made two tests fail (text parity and Nix versus oracle). The file was restored.

### WR-03: The hint-content test cannot detect hand-run CLI names, and several rendered hints name them

**Files modified:** `vicmap_acquire/notify.py`, `tests/test_notify.py`
**Commit:** 8d6fcc0
**Status:** fixed: requires human verification (a policy decision, see below)
**Applied fix:**
- `hint_for` now returns `GENERIC_HINT` when a `ReasonCode` remediation hint (after `_` to space) contains a hand-run marker. The markers are the 13 entry-point names in spaced form, `rerun`, and `vicmap`.
- 19 ReasonCodes now render the generic hint instead of advice such as "run adopt tables from an interactive terminal" or "rerun publish to resume". They include `adopt_*`, `pub_summary_failed`, `pub_generation_ambiguous`, `zip_order_downloadable` and `inventory_report_write_failed`, and the `batch_*`, `completion_*` and `retention_*` "rerun" hints.
- The reviewer offered two policies, an explicit `HINTS` entry per scheduled code or a generic fallback. I took the fallback. The `_FROZEN_HINT_KEYS` snapshot is unchanged. A maintainer may still want explicit `HINTS` entries for any code that can really occur in a scheduled step.
- `assert_clean` now checks the spaced and hyphenated spellings of every CLI name plus `rerun`. It no longer allows the project name in ReasonCode hints.
- `test_every_reason_code_hint_follows_the_same_rule` derives its expectation from the test file's own `_CLI_NAMES`, not from the notifier's marker tuple. Each hint must be either the generic hint (marker present) or the verbatim rendered text (marker absent). It asserts that at least 5 are replaced.
- New mutation test `test_the_hint_check_rejects_a_hand_run_command` feeds the old offending hints to `assert_clean` and requires it to fail.
- With the `notify.py` change stashed, the reason-code test failed for 10+ codes. It passes with the fix.

### WR-02: The notifier depends on the whole `vicmap.toml` loading cleanly, so a config fault produces no email

**Files modified:** `vicmap_acquire/config.py`, `tests/test_notify.py`
**Commit:** 441a571
**Applied fix:**
- `load_notify_config` no longer calls `load_config`. It reads `raw["mailbox"]["address"]` (validated with the same `_strict_email`) and the `[notify]` table directly. Every fault is still `config_invalid`.
- The docstring is updated.
- `test_a_broken_shared_contract_is_still_config_invalid` encoded the old behaviour, so it was replaced.
  - New tests prove that breaking `[download]`, `[extraction]` or `[database]` still loads the notify config, while `load_config` itself still fails on the same file.
  - They also cover a bad sending address (no `@`, two `@`, padded, non-string) and a missing or mistyped `[mailbox]` table, both still `config_invalid`.
  - An end-to-end test in `NotifyTracerTest` breaks `[download]` and requires `notify_failure.main` to send one email with `outcome: sent`.
- With the `config.py` change stashed, the end-to-end test failed. It passes with the fix.

### WR-01: `retryWindow` upper bound is not enforced, and a shipped check fixture uses a window that can refuse the next night's start

**Files modified:** `nix/module.nix`, `nix/checks.nix`
**Commit:** 105487b
**Status:** fixed: requires human verification (scheduling logic)
**Applied fix:**
- `vicmap-retry-window-check` takes two optional trailing arguments, `onCalendar` and `randomizedDelaySec`, and `scheduleCheck` now passes both.
  - It runs `TZ=UTC systemd-analyze calendar --iterations=64`, converts the elapses with `date -u -d`, and takes the smallest adjacent gap.
  - It exits 1 when `window + randomizedDelaySec >= shortest gap`, with a message naming `scheduler.retryWindow` and `start-limit-hit`.
  - A calendar with a single elapse has no following start, so it passes. An unparseable calendar is an error.
- The check also refuses a timeout of `0` or `infinity` with an accurate message. Before, `infinity` was reported as "too large to compare" and `0` was treated as a zero-length timeout.
- The option descriptions for `retryWindow` and `retryWindowCheck` are updated. They state the DST caveat: the gap is read in UTC, so a local-time host with daylight saving should leave an hour of room.
- `retriesFixture` now uses `retryWindow = "22h"` instead of `1d`. 22h clears the 20h50min chain and stays under the 24h gap. Its assertions and the `calendar` grep were updated.
- The `calendar` check derivation gained about 25 script-level assertions: window at, over and under the daily gap; with a randomized delay; the Mon..Fri 24h/72h gaps; weekly; a one-off calendar; a bad calendar; message wording; and `0` / `infinity` timeouts. Negative fixtures cannot be asserted as build failures from inside an evaluation, so they are exercised against the script directly.
- Mutation check: changing `-ge` to `-gt` made the `calendar` check fail with "a 1d window as wide as the 24h gap was accepted". The file was restored.

## Verification

All verification ran in the isolated worktree, on the tracked files only, before the fast-forward onto `main`. It is reproducible from `main` now that the commits are there.

- `python -m unittest tests.test_notify tests.test_notify_differential tests.test_notify_recipient_pattern tests.test_scheduled_state tests.test_run_scheduled tests.test_acceptance_live`: `OK`, with 1 skip (the live acceptance test, which skips by design).
- After the WR-03 and WR-02 edits, `tests.test_notify` and `tests.test_notify_differential` gave 153 tests OK (WR-03) and 166 tests OK, 1 skipped (WR-02).
- Full suite after the last fix: `python -m unittest discover -s tests -p "test_*.py"` ran 2827 tests, `OK (skipped=4)`.
- Nix checks built successfully (exit 0) with `nix build .#checks.x86_64-linux.{calendar,module-eval,module-assertions,settings-merge,unit-verify,toml-loaders,planted-secret,operator-wrapper} --no-link`. No `nix develop` was used.
- Not built: `vm`, `vm-notify`, `vm-opnix` (NixOS VM tests), `smoke-env-i` and `opnix-contract`.
  - The VM notify configuration (`retries = 2`, `retryDelay = "2s"`, `retryWindow = "15min"`, default daily calendar) fits the new bound.
  - I did not build or run it. Run `nix build .#checks.x86_64-linux.vm-notify` before relying on it.

## Skipped Issues

None. Info findings IN-01 to IN-05 were out of scope (`fix_scope: critical_warning`).

---

_Fixed: 2026-12-16_
_Fixer: Claude (gsd-code-fixer)_
_Iteration: 1_
