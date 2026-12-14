---
phase: 13-scoped-credential-and-failure-email
plan: 05
subsystem: nixos-module
tags: [nix, assertions, systemd, retry-window, opnix, offline-checks, notify]
status: complete

requires:
  - phase: 13-01
    provides: load_notify_config and the [notify] loader rules the Nix assertions mirror
  - phase: 13-04
    provides: notify and scheduler.retry* options, the notify unit, the retry directives
provides:
  - "Evaluation assertions for notify.recipients (1 to 10, plain addresses, case-insensitive unique, never settings.mailbox.address), notify.label (^[a-z0-9-]{1,32}$) and a hand-set settings.notify"
  - "notify-state.json in the dropDir collision list"
  - "Internal read-only option retryWindowCheck (bin/vicmap-retry-window-check), run by scheduleCheck when retries > 0, so system.checks fails the operator's build"
  - "Offline pins of the default retry unit, the retries = 0 unit and the notify unit's shape"
  - "toml-loaders reads the rendered [notify] table through the L+ symlink with the real load_notify_config"
  - "unit-verify parses and scores both notify-fixture units; opnix-contract pins the notify unit to the service's credential source and the scoped O365 references (D-254b)"
affects: [13-06]

actuals:
  tokens: 7100
  tasks: 3
  commits: 3

plan_head_before: 6c752cb4938f7c1a62dd553fdb862d89b1684163
plan_head_after: 38e39175b07f224cc7ca20559ac42332f09f457c
commits: 3

tech-stack:
  added: []
  patterns:
    - "Assertion messages name option paths and indices only; module-assertions greps the planted address out of every refusal"
    - "Timespans compared as integer microseconds from systemd-analyze timespan with 64-bit shell arithmetic; no Nix-side or float parsing"
    - "A fixture per option set (notify, retries 0, retries 4); notify is never on in baseFixture so settings-merge keeps comparing the repository vicmap.toml"

key-files:
  created: []
  modified:
    - nix/module.nix
    - nix/checks.nix

key-decisions:
  - "Recipient, label and settings.notify rules apply whether or not notify.enable is set (only the 1 to 10 count is gated on enable): invalid data is refused early rather than waiting for the switch"
  - "retryWindowCheck refuses any timespan of 18 or more digits of microseconds (about 3170 years, includes infinity) rather than letting bash arithmetic wrap; an infinite timeout with retries on is therefore a build failure"
  - "Only the lower bound of retryWindow is enforced (research A7); the upper bound stays documented in the option description"

patterns-established:
  - "Sensitivity checked by hand: mutate the guard, watch the named check fail, revert"

requirements-completed: [MOD-06, NOTIF-02, CRED-02]

coverage:
  - id: D1
    description: "Evaluation refuses, with value-free messages, notify.enable without 1 to 10 recipients, non-plain addresses (display name, CR/LF, no dot, over 254 characters), case-insensitive duplicates, the sending mailbox in any case, a bad label, a hand-set settings.notify, and a dropDir equal to notify-state.json"
    requirement: NOTIF-02
    verification:
      - kind: integration
        ref: "nix build .#checks.x86_64-linux.module-assertions"
        status: pass
    human_judgment: false
  - id: D2
    description: "module-eval pins the default retry unit, the retries = 0 unit (none of the keys), the retries 4 unit and the notify unit (oneshot, packaged notifier, 2min, sandbox plus four keys, no OnFailure or Restart)"
    requirement: MOD-06
    verification:
      - kind: integration
        ref: "nix build .#checks.x86_64-linux.module-eval"
        status: pass
    human_judgment: false
  - id: D3
    description: "The rendered [notify] table, read through a symlink, passes the real load_notify_config and returns the options set; the default render has no [notify] and is refused with config_invalid"
    requirement: NOTIF-02
    verification:
      - kind: integration
        ref: "nix build .#checks.x86_64-linux.toml-loaders"
        status: pass
    human_judgment: false
  - id: D4
    description: "systemd-analyze verify accepts both notify-fixture units, the notify unit scores 3.0 OK (threshold 3.5), and the retry, OnFailure and notify unit lines are pinned"
    requirement: MOD-06
    verification:
      - kind: integration
        ref: "nix build .#checks.x86_64-linux.unit-verify"
        status: pass
    human_judgment: false
  - id: D5
    description: "With opnix the notify unit has the service's LoadCredential and launcher and is in no opnix list; every O365 reference in nix/secrets.nix and the opnix secrets names vicmap_database_365_credentials"
    requirement: CRED-02
    verification:
      - kind: integration
        ref: "nix build .#checks.x86_64-linux.opnix-contract"
        status: pass
    human_judgment: false
  - id: D6
    description: "A retry window not exceeding (retries + 1) x (timeout + retryDelay) fails the build naming scheduler.retryWindow: the exact bound fails, one microsecond more passes, retries = 0 skips the check, a 17-digit bound above 2^53 is exact"
    requirement: MOD-06
    verification:
      - kind: integration
        ref: "nix build .#checks.x86_64-linux.calendar"
        status: pass
    human_judgment: false
  - id: D7
    description: "systemd parses the journal pointer's time format (2026-12-14 02:00:00 UTC) and rejects trailing garbage"
    requirement: NOTIF-02
    verification:
      - kind: integration
        ref: "nix build .#checks.x86_64-linux.calendar"
        status: pass
    human_judgment: false

duration: 45 min
completed: 2026-12-14
---

# Phase 13 Plan 05: Notify and Retry Guarantees at Build Time Summary

**Evaluation refuses unsafe notify configuration (the sending mailbox as a recipient, non-plain addresses, bad labels, a hand-set settings.notify), the offline checks pin the retry and notify units and read the rendered [notify] table with the real loader, and a retry window that cannot hold the chain fails `nixos-rebuild build` at the exact microsecond.**

## Performance

- **Duration:** about 45 min
- **Tasks:** 3 (1 tracer, 2 auto)
- **Files modified:** 2 (`nix/module.nix`, `nix/checks.nix`)

## Accomplishments

- `nix/module.nix`: six assertions (count, plain-address regex mirroring `_NOTIFY_RECIPIENT` with a 254-character bound, case-insensitive uniqueness, the `settings.mailbox.address` rule, the label pattern, `settings.notify` equal to what the module renders). Messages name `notify.recipients[<i>]` or an option, never a value. `notify-state.json` joins `stateFiles` and the dropDir message.
- `retryWindowCheck`: a `writeShellApplication` taking retries, timeout, retryDelay and retryWindow; each timespan is turned into integer microseconds by `systemd-analyze timespan`, the bound is shell arithmetic, and `window <= bound` prints the message naming `scheduler.retryWindow` and exits 1. `scheduleCheck` runs it only when `retries > 0`, and also timespan-checks retryDelay and retryWindow so a bad value fails there.
- `nix/checks.nix`: `notifyFixture`, `retriesZeroFixture`, `retriesFixture`, `opnixNotifyFixture`, `withNotify`, `notifyUnitOf`, `notifyLoaderScript`; extensions of `module-eval`, `module-assertions`, `toml-loaders`, `unit-verify`, `opnix-contract` and `calendar`.

## Task Commits

1. **Task 1: Tracer, evaluation refuses the sending mailbox; every notify assertion and the eval pins** - `0d5d56f` (feat)
2. **Task 2: Loader through the symlink, unit-verify, opnix contract** - `627beb0` (test)
3. **Task 3: Retry window check with exact microsecond boundaries; timestamp format** - `38e3917` (feat)

## Evidence

- Tracer sensitivity (hand check, reverted): replacing assertion 4 with `assertion = true` made `module-assertions` fail with "recipients the sending mailbox: no failed assertion mentions settings.mailbox.address" for all three mailbox fixtures (exact, mixed case, among others).
- Task 2 sensitivity (hand check, reverted): changing the expected label to "other" made `toml-loaders` fail with `notify: loader returned {"label":"work",...}, expected {"label":"other",...}`.
- Loader output through the symlink: `{"label":"work","recipients":["operator@example.invalid"],"renotify_days":3}`.
- Offline score: both `vicmap-database.service` and `vicmap-database-notify.service` 3.0 OK (threshold 3.5, systemd 260.5 in the build).
- Window boundaries (calendar): (2, 4h, 30min, 16h) passes; `13h 30min` fails; `13h 30min 1us` passes; 5s fails; (5, 4h, 30min, 16h) fails; (2, 120s, 2s, 15min) passes (the VM configuration); (2, 1000y, 0, 94672800000000000us) fails and `...001us` passes, a bound above 2^53 where a float could not tell the two apart.
- Final run, exit 0: `module-assertions module-eval settings-merge toml-loaders unit-verify opnix-contract calendar vm-notify`, then `vm vm-opnix operator-wrapper planted-secret`.

## Deviations from Plan

### Auto-fixed Issues

**1. [Rule 1 - Bug] The existing delay check in `calendar` would have stopped discriminating**
- **Found during:** Task 3
- **Issue:** `scheduleCheck` now also prints the default retryDelay `Original: 30min`, and `calendar` grepped `30min` in the output of `delayFixture` (randomizedDelaySec = 30min), so the test passed even if randomizedDelaySec were never parsed.
- **Fix:** `delayFixture` uses `45min` and the grep looks for `45min`, a value that appears nowhere else. Added greps that the default check output holds the retry window (`Original: 16h`) and delay, that `retries = 0` output has no retry window, and that the retries 4 output has its `1d`.
- **Files modified:** `nix/checks.nix`
- **Commit:** `38e3917`

**2. [Rule 2 - Missing critical functionality] 64-bit overflow guard in `retryWindowCheck`**
- **Found during:** Task 3
- **Issue:** `systemd-analyze timespan infinity` prints 18446744073709551615 us, which wraps negative in bash arithmetic, so an infinite timeout would compare as a tiny bound and pass.
- **Fix:** a value of 18 or more digits (about 3170 years or more) is refused with a message and exit 1 instead of being compared. `calendar` asserts the infinite-timeout case fails.
- **Files modified:** `nix/module.nix`, `nix/checks.nix`
- **Commit:** `38e3917`

**Total deviations:** 2 auto-fixed (1 bug, 1 missing critical). **Impact:** none on the plan's contract; both tighten the checks.

Notes that are not deviations:

- Recipient, label and `settings.notify` assertions run regardless of `notify.enable` (the plan only gates the 1 to 10 count); with notify off the defaults satisfy them, so no existing configuration changes.
- Task 1's acceptance count `grep -c notifyFixture nix/checks.nix >= 4` is met by using `notifyFixture` directly in the final `module-eval` expectation.

## Authentication Gates

None.

## Issues Encountered

None. Every build passed on the first run after each edit.

## Known Stubs

None.

## Threat Flags

None beyond the plan's threat model. T-13-20 (recipient and mailbox assertions, value-free messages), T-13-21 (retryWindowCheck in system.checks) and T-13-23 (opnix-contract equality with the service's credential source and scoped references) are mitigated and tested; T-13-22 and T-13-SC are accepted as planned.

## Flagged assumption

Only the lower bound of `retryWindow` is enforced (research Open Question 2 / A7). Staying below the timer's shortest gap is documented in the option description (13-04), not computed from `systemd-analyze calendar --iterations`. An end-to-end "bad window fails `nixos-rebuild build`" is not exercised: `calendar` drives the script directly at every boundary, and `scheduleCheck` is wired to it by construction, but no check builds a deliberately failing fixture.

## Next Phase Readiness

Ready for 13-06 (live send and operator documentation): the module refuses the mailbox as a recipient and a bad window at build time, and the notify unit is provably on the service's scoped credential source.

## Self-Check: PASSED

- `nix/module.nix` and `nix/checks.nix` modified; no files created beyond this SUMMARY
- Commits `0d5d56f`, `627beb0`, `38e3917` exist on HEAD (`git rev-list --count` from the recorded base is 3)
- Acceptance greps: `notify-state.json` in module.nix 2, `notifyFixture` 4, `settings.mailbox.address` 2, `load_notify_config` 3, `vicmap-database-notify.service` 6, `vicmap_database_365_credentials` 5, `retryWindowCheck` 3, `13h 30min 1us` 1, `systemd-analyze timestamp` 2
