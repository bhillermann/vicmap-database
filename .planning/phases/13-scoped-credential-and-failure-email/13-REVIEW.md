---
phase: 13-scoped-credential-and-failure-email
reviewed: 2026-12-16T00:00:00Z
depth: standard
files_reviewed: 21
files_reviewed_list:
  - .gitignore
  - flake.nix
  - nix/checks.nix
  - nix/module.nix
  - nix/operator-wrapper.nix
  - nix/vm-test.nix
  - notify_failure.py
  - tests/test_acceptance_live.py
  - tests/test_credential_guard.py
  - tests/test_notify.py
  - tests/test_notify_differential.py
  - tests/test_packaged_smoke.py
  - tests/test_repository_policy.py
  - tests/test_run_scheduled.py
  - tests/test_scheduled_state.py
  - vicmap.toml
  - vicmap_acquire/config.py
  - vicmap_acquire/evidence.py
  - vicmap_acquire/notify.py
  - vicmap_acquire/scheduled.py
  - vicmap_acquire/scheduled_state.py
findings:
  critical: 0
  warning: 4
  info: 5
  total: 9
status: issues_found
---

# Phase 13: Code Review Report

**Reviewed:** 2026-12-16
**Depth:** standard
**Files Reviewed:** 21
**Status:** issues_found

## Summary

The notifier, the strict `last-run.json` reader, the de-dup state, the `[notify]` loader, the module's retry and OnFailure wiring and the live-acceptance harness were read in full, and the Phase 13 diff was traced against them. I also ran `tests.test_notify`, `test_scheduled_state`, `test_credential_guard`, `test_repository_policy`, `test_run_scheduled`, `test_packaged_smoke`, `test_notify_differential` and `test_acceptance_live`. All pass (the live test skips by design).

I found no vulnerability and no data-loss defect. Content redaction holds: only closed-set values reach the subject or body. The fail-open paths are sound, and I could not make the strict `parse_last_run` accept a non-canonical document. The four warnings are operational gaps where the code or its tests do not deliver what their comments or docstrings promise.

Facts the execution notes asked me to weigh:

- (a) The two ReasonCode hints that name "vicmap" are harmless in themselves. The same hint-rendering path has a larger problem, WR-03.
- (b) RestartPreventExitStatus including SIGKILL is a defensible, documented trade-off (see the module comment, assumption A8). It is not a defect.
- (c) Only the lower bound of `retryWindow` is enforced. This is a real gap, WR-01, and the repository's own check fixture exhibits it.

## Warnings

### WR-01: `retryWindow` upper bound is not enforced, and a shipped check fixture uses a window that can refuse the next night's start

**File:** `nix/module.nix:287-300` (option text) and `nix/module.nix:751-787` (`retryWindowCheck`); `nix/checks.nix` (`retriesFixture`, `retries = 4; retryDelay = "10min"; retryWindow = "1d"`)

**Issue:** `StartLimitBurst` counts every start inside `StartLimitIntervalSec`. The window starts at the first start of a chain. If a chain uses its whole burst (all attempts failed) and the next timer start falls inside the same window, systemd refuses it with `start-limit-hit`. The scheduled run is then silently skipped and the operator gets a misleading "did not finish" email.

The option description only says the window "should stay below the timer's shortest gap". Nothing enforces it. The check script (`vicmap-retry-window-check`) rejects only `window <= bound`.

`checks.nix` builds and accepts `retryWindow = "1d"` against the default daily `OnCalendar`. With `randomizedDelaySec` above 0, or any jitter, night 2's first start can land less than 24 h after night 1's first start. That start would be refused.

The same script treats `timeout = "0"` (TimeoutStartSec disabled, so the chain is unbounded) as a zero-length timeout. It passes a bound of `(retries+1) x retryDelay`, which is wrong. `infinity` is refused, but with the misleading "too large to compare" message.

**Fix:** Make the module reject a window that cannot fit before the next elapse. For example, take `systemd-analyze calendar --iterations=3 "$onCalendar"` in `scheduleCheck`, compute the smallest gap between elapses, and require `window + randomizedDelaySec < gap`. As a cheaper minimum, refuse `retryWindow >= 1d` for the default calendar. Also have the check refuse `timeout` values of `0` and `infinity` with an accurate message when `retries > 0`. Change the `retriesFixture` to a window under 24 h (for example `retries = 3; retryWindow = "20h"`), or add a negative fixture for the too-wide case.

### WR-02: The notifier depends on the whole `vicmap.toml` loading cleanly, so a config fault produces no email

**File:** `vicmap_acquire/config.py:868` (`mailbox = load_config(path).mailbox`) and `notify_failure.py:98-109`

**Issue:** `load_notify_config` calls `load_config`, which enforces the entire five-section contract plus `validate_acquisition_policy`. Any fault in an unrelated section (download hosts, authentication-result lists, output dir) makes the notifier print `notify_config_invalid` and exit 1 without sending anything.

That is also the most likely cause of a scheduled-run failure just after a settings change. The one failure the operator most needs to hear about, a bad config, is the one the notifier cannot report, because it shares the same validator. The notifier needs only the sending address and three `[notify]` keys.

**Fix:** Read the sending address and `[notify]` directly in `load_notify_config`, with the same `_strict_email` and policy checks on the address alone. Do not run the full `load_config`. If the shared contract is wanted, call it in a `try` and keep going on `AcquisitionFailure`, falling back to the narrow read. Add a test where `[download]` is broken and the notifier still loads and sends.

### WR-03: The hint-content test cannot detect hand-run CLI names, and several rendered hints name them

**File:** `tests/test_notify.py:1320-1323` (the `_CLI_NAMES` assertions) and `vicmap_acquire/notify.py:337-349` (`hint_for`)

**Issue:** `hint_for` returns `evidence.remediation_hint(reason).replace("_", " ")`. The test's `_CLI_NAMES` checks look for `adopt_tables` and `adopt-tables` in the lowered hint. The rendered text has spaces, so the check can never match. It is vacuous for every ReasonCode hint.

The rendered email can therefore contain text such as "run adopt tables from an interactive terminal", "rerun adopt tables to review the current state" and "review the run directory then rerun publish to resume". That contradicts the `render` docstring, "No path, host, URL, address, report directory or hand-run command is ever rendered".

`failure_codes` accepts any ReasonCode value (`build_last_run` allows `_REASON_CODE_VALUES | _SCHEDULED_FAILURE_CODES`), so the path is reachable. The adopt hints are unlikely from the scheduled steps. The "rerun ..." advice is also wrong for an unattended scheduled job.

**Fix:** Add the spaced forms to the check (`name.replace("_", " ")`) and decide the policy. Either give every ReasonCode that can occur in a scheduled step an explicit entry in `HINTS`, or have `hint_for` return `GENERIC_HINT` for any ReasonCode whose hint matches a CLI name. Add a mutation test that proves the check fails on "run adopt tables".

### WR-04: Recipient pattern accepts addresses Graph rejects, so a typo gives a permanent silent send failure

**File:** `vicmap_acquire/config.py:96-98` (`_NOTIFY_RECIPIENT`) and the mirrored pattern at `nix/module.nix:104` (`notifyRecipientPattern`)

**Issue:** The pattern accepts `a..b@x.com`, `.a@x.com`, `a.@x.com`, `a@-x.com`, `a@x-.com` and `a@1.2`. Graph answers 400 to these. Both the Nix assertion and the loader pass them, so the first sign is a journal line `notify_send_failed` on the first real failure, when it is too late.

Because the send is all-or-nothing in one `sendMail` call, one bad recipient also blocks delivery to the other valid recipients.

**Fix:** Tighten both patterns together, with a differential test that keeps Nix and Python in step. Reject a leading or trailing `.` in the local part and consecutive dots (`(?!\.)(?!.*\.\.)`). Require domain labels to start and end with `[A-Za-z0-9]`. Require an alphabetic TLD of at least 2 characters.

## Info

### IN-01: A hand `systemctl start` now consumes the start-limit burst, and nothing tells the operator

**File:** `nix/module.nix:266-300`

**Issue:** The option text says a hand `systemctl start` "waits for the whole chain". It does not say that every start counts against `StartLimitBurst`. After a failed chain the unit stays `failed (start-limit-hit)`. For up to `retryWindow` (16 h by default) a further `systemctl start` is refused until `systemctl reset-failed vicmap-database.service` is run. The research record notes this. Only the VM test uses `reset-failed`.

**Fix:** Add one sentence to the `retries` or `retryWindow` description. Say that hand runs should go through the operator wrapper, which uses `systemd-run` and is not limited, or that `reset-failed` clears the limiter.

### IN-02: Credential guard silently skips unreadable files

**File:** `tests/test_credential_guard.py:56-59`

**Issue:** `except OSError: continue` means a file the guard cannot read is treated as clean. `test_the_scan_covers_the_expected_files` checks path discovery, not readability, so a permission fault would turn the CRED-02 guard into a vacuous pass. The scan also does not cover other tracked text such as docs or `.envrc`, though today nothing there contains the item name.

**Fix:** Collect unreadable paths and fail the test if any exist, or let the `OSError` propagate.

### IN-03: The second compose attempt in `_compose` is unguarded

**File:** `notify_failure.py:72-82`

**Issue:** `compose` already degrades to the no-record composition when the rendering is out of bounds. The `except Exception` here then calls `notify.compose(None, {}, config, now)`, the same code path, with no protection. If a defect in `render` or `fingerprint` raised for the no-record case as well, the exception would escape `main` and no email would be sent, which is the opposite of D-243.

**Fix:** Wrap the fallback in its own `try` and fall back to a hard-coded generic subject and body (`Composition` built by hand). Add a test that makes `render` always raise and expects a send.

### IN-04: Cross-module reliance on private names

**File:** `vicmap_acquire/notify.py:42-52,137,537,601-614`

**Issue:** `notify.py` imports and uses `_NOTIFY_LABEL`, `_is_nonblank`, `_suppress_provider_logging`, `evidence._NOTIFY_SYSTEMD_RESULTS`, `scheduled_state._MAX_READ_BYTES`, `_no_duplicate_json_keys`, `_reject_constant`, `_parse_utc` and `_write_json_atomic`. Renaming any of them breaks the notifier at import or at run time. The failure surfaces in an email path that is rarely exercised.

**Fix:** Expose the few that are really shared (`MAX_READ_BYTES`, `parse_utc`, `write_json_atomic`) as public names and keep the closed sets behind accessor functions.

### IN-05: `_conclude` defaults `invocation_id` to `None`

**File:** `vicmap_acquire/scheduled.py:1530`

**Issue:** The new keyword has a default. A future caller that forgets to pass it writes `invocation_id: null`. Every failure then reads as `stale` and the email loses its failure detail, with no test failing (only one call site exists today).

**Fix:** Make it a required keyword (`invocation_id: str | None`) and drop the default.

---

_Reviewed: 2026-12-16_
_Reviewer: Claude (gsd-code-reviewer)_
_Depth: standard_
