---
phase: 13-scoped-credential-and-failure-email
plan: 04
subsystem: nixos-module
tags: [systemd, on-failure, restart-mode-direct, start-limit, vm-test, failure-email, retries]
status: complete

requires:
  - phase: 13-01
    provides: packaged vicmap-notify-failure, notify_finished line, [notify] loader, invocation_id in last-run.json
  - phase: 13-02
    provides: notify-state.json de-dup state written beside vicmap.toml only after a confirmed send
  - phase: 12-nixos-module
    provides: shared sandbox attrset, launcher, ordering, vm and vm-opnix checks
provides:
  - "Options scheduler.retries (default 2), retryDelay (30min), retryWindow (16h); notify.enable (false), recipients, label, renotifyDays (3)"
  - "settings.notify rendered at normal priority only when notify.enable"
  - "vicmap-database.service: onFailure, StartLimitBurst/IntervalSec, Restart=on-failure, RestartMode=direct, RestartSec, RestartPreventExitStatus=143 SIGTERM SIGKILL, all absent when retries = 0"
  - "vicmap-database-notify.service: oneshot on cfg.sandbox running vicmap-notify-failure, no OnFailure, no Restart, no timer, no wantedBy"
  - "check vm-notify proving exhaustion then one notification, no retry on timeout (exit 143 and SIGKILL), no email on success"
affects: [13-05, 13-06]

actuals:
  tokens: 4100
  tasks: 2
  commits: 2

plan_head_before: dcd9ee8cc0d0e7a934fa67f9a30057b3e5d65f72
plan_head_after: cd695733bd29b27560612c357b1b1601cbe7e221
commits: 2

tech-stack:
  added: []
  patterns:
    - "retry keys live on the service only, never in sandbox, so a hand run through the wrapper never retries"
    - "notify unit = cfg.sandbox // notify-only keys: one definition of user, hardening and secret source (D-217)"
    - "VM scenarios swap only ExecStart and the timeouts through a runtime /run drop-in; Restart*, StartLimit* and OnFailure stay the module's"

key-files:
  created: []
  modified:
    - nix/module.nix
    - nix/vm-test.nix

key-decisions:
  - "RestartPreventExitStatus = 143 SIGTERM SIGKILL (flagged assumption A8): a timeout is never retried; side effect, a main-process OOM kill or external SIGTERM/SIGKILL notifies at once instead of retrying"
  - "notify.enable defaults to false so existing hosts keep evaluating; 13-05 adds the recipients assertion"
  - "StartLimit* rendered as timespan strings in unitConfig, not through the integer-typed startLimit* options"
  - "retryWindow default 16h exceeds the 13.5 h chain bound; only the lower bound is to be enforced (13-05), the upper bound is documented"

requirements-completed: [MOD-06, OPS-05, NOTIF-02]

coverage:
  - id: D1
    description: "A run failing every attempt is retried twice (three run_finished lines), then the notify unit starts exactly once with a fresh record and systemd_result start-limit-hit"
    requirement: MOD-06
    verification:
      - kind: integration
        ref: "nix build .#checks.x86_64-linux.vm-notify (scenario A)"
        status: pass
    human_judgment: false
  - id: D2
    description: "The notify unit runs the packaged notifier under the shared sandbox; a failed send exits 1, leaves vicmap-database.service failed with Result start-limit-hit, writes no notify-state.json, and the unit has empty OnFailure and Restart no"
    requirement: NOTIF-02
    verification:
      - kind: integration
        ref: "nix build .#checks.x86_64-linux.vm-notify (scenario A)"
        status: pass
    human_judgment: false
  - id: D3
    description: "A run that reaches TimeoutStartSec is never retried, whether it exits 143 or is SIGKILLed: one start, Result timeout, one notification with record_state stale"
    requirement: MOD-06
    verification:
      - kind: integration
        ref: "nix build .#checks.x86_64-linux.vm-notify (scenarios B and C)"
        status: pass
    human_judgment: false
  - id: D4
    description: "A successful run starts no notify unit"
    requirement: OPS-05
    verification:
      - kind: integration
        ref: "nix build .#checks.x86_64-linux.vm-notify (scenario D)"
        status: pass
    human_judgment: false
  - id: D5
    description: "retries = 0 renders no retry or start-limit setting: the vm and vm-opnix checks (retries = 0) and the Phase 12 eval checks still pass"
    requirement: MOD-06
    verification:
      - kind: integration
        ref: "nix build .#checks.x86_64-linux.vm .#checks.x86_64-linux.vm-opnix .#checks.x86_64-linux.module-eval .#checks.x86_64-linux.unit-verify .#checks.x86_64-linux.module-assertions .#checks.x86_64-linux.settings-merge"
        status: pass
    human_judgment: false
  - id: D6
    description: "An email actually reaches an inbox from the notify unit"
    requirement: NOTIF-02
    verification: []
    human_judgment: true
    rationale: "The VM cannot reach Graph; it proves trigger, single run and failed-send path only. Delivery is 13-01's fake-account tests and 13-06's live send."

duration: 22 min
completed: 2026-12-14
---

# Phase 13 Plan 04: Retries and the OnFailure Notify Unit Summary

**`Restart=on-failure` with `RestartMode=direct` makes systemd fire `OnFailure=` exactly once after two retries, and a separate sandboxed `vicmap-database-notify.service` runs the packaged notifier; a NixOS VM on the pinned systemd proves the chain, the no-retry-on-timeout rule and the silent success path.**

## Performance

- **Duration:** 22 min
- **Tasks:** 2 (1 tracer, 1 auto)
- **Files modified:** 2 (`nix/module.nix`, `nix/vm-test.nix`)

## Accomplishments

- `nix/module.nix`: the seven options, the `[notify]` settings rendering, the retry and start-limit keys on the scheduled service (only when `retries > 0`), `onFailure` (only when `notify.enable`) and the `vicmap-database-notify` oneshot built as `cfg.sandbox // { ... }` with the same launcher prefix, so it has the same user, hardening, state-directory write access and secret source.
- `nix/vm-test.nix`: new check `vm-notify` with four scenarios; `scheduler.retries = 0` in `vm` and `vm-opnix` (research Pitfall 8) so their repeated failing starts return at once.
- The state path question from the 13-02 note: `notify_failure.main` uses `Path(args.config).parent.resolve()`, which for `--config /var/lib/vicmap-database/vicmap.toml` is `/var/lib/vicmap-database`, so `notify-state.json` lands in the shared `StateDirectory` the sandbox already makes writable. No mismatch; the VM asserts `test ! -e /var/lib/vicmap-database/notify-state.json`, the path the code uses.

## Task Commits

1. **Task 1: Tracer, retries exhaust then one notification** - `c7442b6` (feat)
2. **Task 2: Timeout never retried, success sends nothing** - `cd69573` (test)

## VM evidence (systemd 261.1 in the VM)

Scenario A (retries = 2, retryDelay 2s, retryWindow 15min, timeout 120s):

- run_finished outcomes: `['failed', 'failed', 'failed']` (three attempts)
- one notify_finished: `{'dedup': 'no_state', 'failure_code': 'notify_send_failed', 'outcome': 'failed', 'record_state': 'fresh', 'systemd_result': 'start-limit-hit'}`, still one after a 10 s wait
- service: `Result=start-limit-hit`, `ActiveState=failed`
- notify unit: `OnFailure=` empty, `Restart=no`, `User=vicmap-database`, `Result=exit-code`
- `last-run.json` invocation_id `92a4b70520374db4acf16daba46d020c` equals the service's `InvocationID`; `NRestarts=3`. D-240's binding holds across auto-restarts, and the notifier saw `record_state fresh`.
- unit text holds `OnFailure=vicmap-database-notify.service`, `Restart=on-failure`, `RestartMode=direct`, `StartLimitBurst=3`.

Scenarios B to D (timeouts 10 s, notify count read from the journal):

| Scenario | hang-starts | Result | ExecMainCode / Status | notify line |
|---|---|---|---|---|
| B, exit 143 on SIGTERM | 1 | timeout | 1 / 143 | `systemd_result timeout`, `record_state stale`, count 2 |
| C, ignores SIGTERM, SIGKILLed (TimeoutStopSec 3s) | 1 | timeout | 2 / 9 (killed, KILL) | `systemd_result timeout`, `record_state stale`, count 3 |
| D, `true` | n/a | success | n/a | count stays 3 |

Stop rule (research A2) did not trigger: exactly one notify start per exhausted chain, none between attempts.

## Deviations from Plan

None - plan executed exactly as written.

**Total deviations:** 0 auto-fixed. **Impact:** none.

Notes that are not deviations:

- 13-02 changed the `dedup` field from `not_checked` to `no_state` when no state file exists; the VM does not assert `dedup`, as the plan's coupling note says.
- The plan's "baseline 0" `RestartMode = "direct"` and `vicmap-database-notify` greps hold (1 and 4).

## Authentication Gates

None.

## Issues Encountered

None. Both VM builds passed on the first run.

## Known Stubs

None.

## Threat Flags

None beyond the plan's threat model (T-13-15 to T-13-19 are mitigated by the scenarios above).

## Verification

- `nix build .#checks.x86_64-linux.vm-notify --no-link -L`: exit 0, no Traceback
- `nix build .#checks.x86_64-linux.vm .#checks.x86_64-linux.module-eval .#checks.x86_64-linux.unit-verify .#checks.x86_64-linux.module-assertions .#checks.x86_64-linux.settings-merge`: exit 0, no "problems found"
- `nix build .#checks.x86_64-linux.vm-notify .#checks.x86_64-linux.vm-opnix`: exit 0
- Acceptance greps: `RestartMode = "direct"` 1, `vicmap-database-notify` in module.nix 4, `retries = 0` 2, `vm-notify` 1, `vicmap-test-hang-term` 2, `vicmap-test-hang-ignore` 2, `50-test.conf` 2

## Next Phase Readiness

Ready for 13-05: the build-time assertions (recipients valid when `notify.enable`, mailbox refused as a recipient, `retryWindow` greater than `(retries + 1) x (timeout + retryDelay)`) and the offline checks can build on these options.

## Self-Check: PASSED

- `nix/module.nix` and `nix/vm-test.nix` exist and are modified; no files were created
- Commits `c7442b6` and `cd69573` exist on HEAD
