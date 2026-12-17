---
status: partial
phase: 13-scoped-credential-and-failure-email
source: [13-01-SUMMARY.md, 13-02-SUMMARY.md, 13-03-SUMMARY.md, 13-04-SUMMARY.md, 13-05-SUMMARY.md, 13-06-SUMMARY.md]
started: 2026-12-17T01:06:10Z
updated: 2026-12-17T01:34:50.287Z
---

## Current Test

[testing complete]

## Tests

### 1. Live acceptance: scoped credential reads and sends only as automations@
expected: Run section 3 of 13-LIVE-VERIFICATION.md (VICMAP_ACCEPTANCE=1 ... python -m unittest tests.test_acceptance_live -v). It reports OK and 13-ACCEPTANCE.json shows read_as_mailbox 200, send_as_mailbox 202, read_as_other_mailbox 403, send_as_other_mailbox 403, notifier_send sent. Entra still shows no Mail.* application permission. (13-06 D4, CRED-02)
result: pass

### 2. Notifier email reaches an inbox through the scoped credential
expected: From that same run, the notifier's generic "Scheduled run failed: result_unknown" email arrives at your address. This re-confirms delivery after the WR-02 change to how the notifier loads vicmap.toml. (13-01 D7, NOTIF-02)
result: pass

### 3. Delivered emails are plain text, from automations@, not saved to Sent Items
expected: Both the probe email and the notifier email are plain text and come from automations@. Neither appears in automations@ Sent Items. No third email arrived from the refused other-mailbox probe. (13-06 D5, OPS-05)
result: pass

### 4. Deployed notify unit emails on a real scheduled-run failure
expected: On the deployed host with notify enabled, a vicmap-database.service run that fails all its attempts starts the notify unit once, and one failure email arrives in the recipients' inbox. (13-04 D6, NOTIF-02)
result: blocked
blocked_by: other
reason: "The module has not been installed as a systemd service on the work server yet, and no deployment/configuration instructions exist; the phase 12 live run was executed from the dev machine against the server."

### 5. A healthy run sends no email
expected: A scheduled run that succeeds sends no email at all: no success or recovery message. Only OnFailure= starts the notifier. (13-02 D9, NOTIF-03)
result: blocked
blocked_by: other
reason: "Needs a real scheduled run of the installed unit; the module has not been installed on the work server yet (the phase 12 live run was executed from the dev machine against the server, not as an installed systemd service)."

### 6. run_scheduled stamps systemd's INVOCATION_ID into last-run.json (null when absent or malformed); both readers accept the 11-key and 12-key file
expected: run_scheduled stamps systemd's INVOCATION_ID into last-run.json (null when absent or malformed); both readers accept the 11-key and 12-key file
result: pass
source: automated
coverage_id: 13-01 D1

### 7. A fresh failed record becomes exactly one plain-text email through GraphMailer: all recipients in To, body_type Text, save_to_sent_folder False, sent as the [mailbox] address, exact subject, exit 0
expected: A fresh failed record becomes exactly one plain-text email through GraphMailer: all recipients in To, body_type Text, save_to_sent_folder False, sent as the [mailbox] address, exact subject, exit 0
result: pass
source: automated
coverage_id: 13-01 D2

### 8. A send result that is False, None, a RuntimeError instance or a raised exception is notify_send_failed with exit 1
expected: A send result that is False, None, a RuntimeError instance or a raised exception is notify_send_failed with exit 1
result: pass
source: automated
coverage_id: 13-01 D3

### 9. Stale, missing, malformed, unknown-version and result-unknown cases still email generically, leaking nothing from a stale record except a validated last_success
expected: Stale, missing, malformed, unknown-version and result-unknown cases still email generically, leaking nothing from a stale record except a validated last_success
result: pass
source: automated
coverage_id: 13-01 D4

### 10. The [notify] loader refuses the mailbox (any case), display names, CR/LF, >10 or 0 recipients, duplicates, bad label and renotify_days outside 1..365 as config_invalid
expected: The [notify] loader refuses the mailbox (any case), display names, CR/LF, >10 or 0 recipients, duplicates, bad label and renotify_days outside 1..365 as config_invalid
result: pass
source: automated
coverage_id: 13-01 D5

### 11. vicmap-notify-failure is packaged, starts under env -i from a non-repository directory and fails closed without a [notify] table; the wrapper dispatches it
expected: vicmap-notify-failure is packaged, starts under env -i from a non-repository directory and fails closed without a [notify] table; the wrapper dispatches it
result: pass
source: automated
coverage_id: 13-01 D6

### 12. A fresh failure email lists failures first with escalated standing actions inside Failures, and unescalated actions in a separate 'Also outstanding (not failures):' section with code, order ID or scan, and first-seen date
expected: A fresh failure email lists failures first with escalated standing actions inside Failures, and unescalated actions in a separate 'Also outstanding (not failures):' section with code, order ID or scan, and first-seen date
result: pass
source: automated
coverage_id: 13-02 D1

### 13. The body ends with 'What to do:' holding one fixed hint per code and the journal pointer filled with the record's started_at, or the clock minus 24 hours for stale and unknown results
expected: The body ends with 'What to do:' holding one fixed hint per code and the journal pointer filled with the record's started_at, or the clock minus 24 hours for stale and unknown results
result: pass
source: automated
coverage_id: 13-02 D2

### 14. A code with no HINTS entry and no ReasonCode hint renders GENERIC_HINT, including a code added to the closed set by a later phase
expected: A code with no HINTS entry and no ReasonCode hint renders GENERIC_HINT, including a code added to the closed set by a later phase
result: pass
source: automated
coverage_id: 13-02 D3

### 15. No hint or pointer carries a path, host, URL, address, report directory name or hand-run command
expected: No hint or pointer carries a path, host, URL, address, report directory name or hand-run command
result: pass
source: automated
coverage_id: 13-02 D4

### 16. A repeated failure with the same fingerprint is suppressed (no Graph contact, exit 0) until renotify_days after the last confirmed send; the interval and last_success boundaries are exact to the microsecond
expected: A repeated failure with the same fingerprint is suppressed (no Graph contact, exit 0) until renotify_days after the last confirmed send; the interval and last_success boundaries are exact to the microsecond
result: pass
source: automated
coverage_id: 13-02 D5

### 17. A later last_success makes the next failure send at once; no success or recovery email exists
expected: A later last_success makes the next failure send at once; no success or recovery email exists
result: pass
source: automated
coverage_id: 13-02 D6

### 18. Only a confirmed send writes notify-state.json (0640, atomic); a failed send leaves it untouched and exits 1; an unreadable, malformed or future-dated state file still sends
expected: Only a confirmed send writes notify-state.json (0640, atomic); a failed send leaves it untouched and exits 1; an unreadable, malformed or future-dated state file still sends
result: pass
source: automated
coverage_id: 13-02 D7

### 19. The fingerprint is invariant under order, duplication, unescalated standing actions and timestamps, and changes with any code, order ID, escalated action or systemd result
expected: The fingerprint is invariant under order, duplication, unescalated standing actions and timestamps, and changes with any code, order ID, escalated action or systemd result
result: pass
source: automated
coverage_id: 13-02 D8

### 20. An independent oracle agrees with notify.compose on every rendered fact (subject, exact body lines, codes, order IDs, standing entries, last success, systemd result, record state) for 2500 generated scenarios: 0 disagreements
expected: An independent oracle agrees with notify.compose on every rendered fact (subject, exact body lines, codes, order IDs, standing entries, last success, systemd result, record state) for 2500 generated scenarios: 0 disagreements
result: pass
source: automated
coverage_id: 13-03 D1

### 21. No sentinel (secret, host, IP, path, URL, sender, mail subject, Graph message ID, CR/LF header text, journal-like line, non-ASCII/NUL) planted in any last-run.json field, any MONITOR_* variable, extra environment variable or the label reaches a subject or body; every line fits an oracle grammar; output is bounded printable ASCII
expected: No sentinel (secret, host, IP, path, URL, sender, mail subject, Graph message ID, CR/LF header text, journal-like line, non-ASCII/NUL) planted in any last-run.json field, any MONITOR_* variable, extra environment variable or the label reaches a subject or body; every line fits an oracle grammar; output is bounded printable ASCII
result: pass
source: automated
coverage_id: 13-03 D2

### 22. A stale, invalid, other-invocation or result-unknown record contributes only a validated last success; none of its codes, order IDs or report directories appear; unescalated standing actions never reach Failures and never move the fingerprint
expected: A stale, invalid, other-invocation or result-unknown record contributes only a validated last success; none of its codes, order IDs or report directories appear; unescalated standing actions never reach Failures and never move the fingerprint
result: pass
source: automated
coverage_id: 13-03 D3

### 23. Eight compose mutants are each killed by the oracle
expected: Eight compose mutants are each killed by the oracle
result: pass
source: automated
coverage_id: 13-03 D4

### 24. decide_send agrees with an integer-microsecond oracle on an enumerated boundary table and seeded fuzz; a state fault always sends; five de-dup mutants are each killed
expected: decide_send agrees with an integer-microsecond oracle on an enumerated boundary table and seeded fuzz; a state fault always sends; five de-dup mutants are each killed
result: pass
source: automated
coverage_id: 13-03 D5

### 25. A run failing every attempt is retried twice (three run_finished lines), then the notify unit starts exactly once with a fresh record and systemd_result start-limit-hit
expected: A run failing every attempt is retried twice (three run_finished lines), then the notify unit starts exactly once with a fresh record and systemd_result start-limit-hit
result: pass
source: automated
coverage_id: 13-04 D1

### 26. The notify unit runs the packaged notifier under the shared sandbox; a failed send exits 1, leaves vicmap-database.service failed with Result start-limit-hit, writes no notify-state.json, and the unit has empty OnFailure and Restart no
expected: The notify unit runs the packaged notifier under the shared sandbox; a failed send exits 1, leaves vicmap-database.service failed with Result start-limit-hit, writes no notify-state.json, and the unit has empty OnFailure and Restart no
result: pass
source: automated
coverage_id: 13-04 D2

### 27. A run that reaches TimeoutStartSec is never retried, whether it exits 143 or is SIGKILLed: one start, Result timeout, one notification with record_state stale
expected: A run that reaches TimeoutStartSec is never retried, whether it exits 143 or is SIGKILLed: one start, Result timeout, one notification with record_state stale
result: pass
source: automated
coverage_id: 13-04 D3

### 28. A successful run starts no notify unit
expected: A successful run starts no notify unit
result: pass
source: automated
coverage_id: 13-04 D4

### 29. retries = 0 renders no retry or start-limit setting: the vm and vm-opnix checks (retries = 0) and the Phase 12 eval checks still pass
expected: retries = 0 renders no retry or start-limit setting: the vm and vm-opnix checks (retries = 0) and the Phase 12 eval checks still pass
result: pass
source: automated
coverage_id: 13-04 D5

### 30. Evaluation refuses, with value-free messages, notify.enable without 1 to 10 recipients, non-plain addresses (display name, CR/LF, no dot, over 254 characters), case-insensitive duplicates, the sending mailbox in any case, a bad label, a hand-set settings.notify, and a dropDir equal to notify-state.json
expected: Evaluation refuses, with value-free messages, notify.enable without 1 to 10 recipients, non-plain addresses (display name, CR/LF, no dot, over 254 characters), case-insensitive duplicates, the sending mailbox in any case, a bad label, a hand-set settings.notify, and a dropDir equal to notify-state.json
result: pass
source: automated
coverage_id: 13-05 D1

### 31. module-eval pins the default retry unit, the retries = 0 unit (none of the keys), the retries 4 unit and the notify unit (oneshot, packaged notifier, 2min, sandbox plus four keys, no OnFailure or Restart)
expected: module-eval pins the default retry unit, the retries = 0 unit (none of the keys), the retries 4 unit and the notify unit (oneshot, packaged notifier, 2min, sandbox plus four keys, no OnFailure or Restart)
result: pass
source: automated
coverage_id: 13-05 D2

### 32. The rendered [notify] table, read through a symlink, passes the real load_notify_config and returns the options set; the default render has no [notify] and is refused with config_invalid
expected: The rendered [notify] table, read through a symlink, passes the real load_notify_config and returns the options set; the default render has no [notify] and is refused with config_invalid
result: pass
source: automated
coverage_id: 13-05 D3

### 33. systemd-analyze verify accepts both notify-fixture units, the notify unit scores 3.0 OK (threshold 3.5), and the retry, OnFailure and notify unit lines are pinned
expected: systemd-analyze verify accepts both notify-fixture units, the notify unit scores 3.0 OK (threshold 3.5), and the retry, OnFailure and notify unit lines are pinned
result: pass
source: automated
coverage_id: 13-05 D4

### 34. With opnix the notify unit has the service's LoadCredential and launcher and is in no opnix list; every O365 reference in nix/secrets.nix and the opnix secrets names vicmap_database_365_credentials
expected: With opnix the notify unit has the service's LoadCredential and launcher and is in no opnix list; every O365 reference in nix/secrets.nix and the opnix secrets names vicmap_database_365_credentials
result: pass
source: automated
coverage_id: 13-05 D5

### 35. A retry window not exceeding (retries + 1) x (timeout + retryDelay) fails the build naming scheduler.retryWindow: the exact bound fails, one microsecond more passes, retries = 0 skips the check, a 17-digit bound above 2^53 is exact
expected: A retry window not exceeding (retries + 1) x (timeout + retryDelay) fails the build naming scheduler.retryWindow: the exact bound fails, one microsecond more passes, retries = 0 skips the check, a 17-digit bound above 2^53 is exact
result: pass
source: automated
coverage_id: 13-05 D6

### 36. systemd parses the journal pointer's time format (2026-12-14 02:00:00 UTC) and rejects trailing garbage
expected: systemd parses the journal pointer's time format (2026-12-14 02:00:00 UTC) and rejects trailing garbage
result: pass
source: automated
coverage_id: 13-05 D7

### 37. Repository guard: the old tenant-wide item name appears nowhere under nix/, flake.nix, vicmap.toml, top-level scripts, vicmap_acquire/ or tests/; sensitive to a planted file and proven by a positive control
expected: Repository guard: the old tenant-wide item name appears nowhere under nix/, flake.nix, vicmap.toml, top-level scripts, vicmap_acquire/ or tests/; sensitive to a planted file and proven by a positive control
result: pass
source: automated
coverage_id: 13-06 D1

### 38. The three O365 entries of nix/secrets.nix, flake.nix's opnixEnvConfig and nix/module.nix all read the scoped item vicmap_database_365_credentials
expected: The three O365 entries of nix/secrets.nix, flake.nix's opnixEnvConfig and nix/module.nix all read the scoped item vicmap_database_365_credentials
result: pass
source: automated
coverage_id: 13-06 D2

### 39. The acceptance record holds only integer status codes, the placeholders automations, other-mailbox and recipient, notifier_send and a UTC time; no address, ID, token or URL
expected: The acceptance record holds only integer status codes, the placeholders automations, other-mailbox and recipient, notifier_send and a UTC time; no address, ID, token or URL
result: pass
source: automated
coverage_id: 13-06 D3

## Summary

total: 39
passed: 37
issues: 0
pending: 0
skipped: 0
blocked: 2

## Gaps

[none yet]
