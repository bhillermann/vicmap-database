---
phase: 12-nixos-module
plan: 03
subsystem: nixos-module
tags: [nixos, systemd, hardening, systemd-analyze, assertions, mod-04]
status: complete

requires:
  - phase: 12-nixos-module (plan 02)
    provides: module options, shared sandbox attrset, evalFixture helper, vm check
provides:
  - "full hardening block in the one shared sandbox attrset (D-217), scored by systemd-analyze offline"
  - "options scheduler.randomizedDelaySec, operators, tailscale.enable; computed scheduler.group default; service-only TimeoutStopSec"
  - "postgresql.target / tailscaled.service ordering, scheduleCheck in system.checks"
  - "assertions refusing secret-looking settings keys, store-path or non-absolute environmentFile, unsafe dropDir, drop_dir mismatch"
  - "checks unit-verify, module-eval, calendar, module-assertions"
affects: [12-04, 12-05, 12-06]

actuals:
  tokens: 12000
  tasks: 3
  commits: 3

plan_head_before: 9f3720dfb8d999c56ce0498c13262d62ff5aa248
plan_head_after: 3de748efe2b59f2b1d43f31444bfe7610f4d5054
commits: 3

tech-stack:
  added: []
  patterns:
    - "checks compute a list of problem strings in Nix and a runCommand prints it and exits 1 unless empty (no IFD)"
    - "systemd-analyze verify and security run in --user scope inside the build sandbox (no /run there)"
    - "MOD-04 denylist walks every nested settings key name and reports dotted paths only"

key-files:
  created: []
  modified:
    - nix/module.nix
    - nix/checks.nix

key-decisions:
  - "unit-verify runs systemd-analyze in --user scope: the build sandbox has no /run and the system scope mkdirs /run/systemd; the user scope scores slightly stricter (3.0 against 2.8), so it is the conservative gate"
  - "operators fixture and group default read config.users.users.<user>.group only when scheduler.user is not the default"

requirements-completed: [MOD-01, MOD-02, MOD-04, MOD-05]

coverage:
  - id: D1
    description: "The rendered unit verifies with no unknown-key or parse warning, scores within the 3.5 threshold, carries the pinned lines and none of MemoryDenyWriteExecute, SystemCallFilter, DynamicUser, and the hardened unit still runs the cycle past preflight in the VM"
    requirement: MOD-05
    verification:
      - kind: integration
        ref: "nix build .#checks.x86_64-linux.unit-verify .#checks.x86_64-linux.vm --no-link"
        status: pass
    human_judgment: false
  - id: D2
    description: "Timer, service wiring, ordering (postgresql.target not postgresql.service, tailscale opt-in), operators group, user override and an outside dropDir all render as decided"
    requirement: MOD-02
    verification:
      - kind: integration
        ref: "nix build .#checks.x86_64-linux.module-eval --no-link"
        status: pass
    human_judgment: false
  - id: D3
    description: "A bad OnCalendar or timeout fails the build through systemd-analyze, and nonsense calendar, empty calendar and 'four hours' timespan exit non-zero"
    requirement: MOD-01
    verification:
      - kind: integration
        ref: "nix build .#checks.x86_64-linux.calendar --no-link"
        status: pass
    human_judgment: false
  - id: D4
    description: "Evaluation refuses planted secret-looking keys, store-path/relative/dash-prefixed environmentFile, eight unsafe dropDir values and a drop_dir mismatch, with messages naming key paths only; the real configuration and a double import evaluate clean"
    requirement: MOD-04
    verification:
      - kind: integration
        ref: "nix build .#checks.x86_64-linux.module-assertions --no-link"
        status: pass
    human_judgment: false
  - id: D5
    description: "A timer elapse during an active run starts no second cycle, and a TimeoutStartSec expiry delivers SIGTERM that run_scheduled records as killed within TimeoutStopSec"
    requirement: MOD-05
    verification: []
    human_judgment: true
    rationale: "Runtime behaviour (backstop truth): only TimeoutStopSec = 5min is asserted offline; the live behaviour is exercised by the SC5 live run"

duration: 8min
completed: 2026-12-10
---

# Phase 12 Plan 03: Hardening, Scheduling Options and MOD-04 Assertions Summary

**The one shared `sandbox` attrset now carries the full systemd hardening block (scores 3.0 OK offline, VM cycle unchanged), the module gains operators, tailscale, randomized delay, postgresql.target ordering and a build-time calendar check, and evaluation refuses secret-looking settings keys, store-path environment files and unsafe drop folders.**

## Performance

- **Duration:** about 8 min (03:39Z to 03:47Z)
- **Tasks:** 3
- **Files modified:** 2 (`nix/module.nix`, `nix/checks.nix`)

## Accomplishments

- Hardening lives only in `sandbox` (D-217); no `MemoryDenyWriteExecute`, `SystemCallFilter` or `DynamicUser` (SCHED-F2); `ReadWritePaths` is added only for a dropDir outside the state dir.
- `unit-verify` runs `systemd-analyze verify` and `security --offline=true --threshold=35` on the rendered unit and pins the exact lines; the VM check still passes with the hardened unit.
- `module-eval` pins every scheduling, ordering and state decision (D-203, D-222 to D-225, D-228, D-234) across 10 fixtures; `calendar` builds both schedule checks and runs three negative controls.
- `module-assertions` drives 21 unsafe or safe configurations through `config.assertions`.

## Measured Results

Overall exposure line from `unit-verify` (stored in its `$out/exposure.txt`, `--user` scope in the build sandbox):

```
→ Overall exposure level for vicmap-database.service: 3.0 OK 🙂
```

The same unit file scored by hand in the system scope on the host (systemd 260.5): `2.8 OK`; `--user` scope on the host: `3.0 OK`. The only failing line is the intentional `UMask=` (group-readable, 0.1).

Final run: `nix build .#checks.x86_64-linux.{unit-verify,module-eval,calendar,module-assertions,settings-merge,toml-loaders,vm} --no-link` exit 0; `python -m unittest tests.test_packaged_smoke` 12 tests OK; `nix eval .#checks.x86_64-linux` lists `calendar, module-assertions, module-eval, settings-merge, toml-loaders, unit-verify, vm`; `.#checks.aarch64-darwin` is `[]`.

Acceptance greps: `ProtectSystem` 2 (baseline 0), `postgresql.target` 2 (baseline 0), `system.checks` 2, `services.vicmap-database: ` 7 (needs 4), `hasContext` 1.

Sensitivity probes (each made once by hand, then reverted; tree matched the commit afterwards):

- Removing `ProtectSystem` from `sandbox` made `unit-verify` fail with `missing unit line: ProtectSystem=strict` (the score alone stayed 3.2 and would not have caught it, so the pinned lines carry that guard).
- Changing the ordering to `postgresql.service` made `module-eval` fail on four lines: `postgres: postgresql.target missing from after`, `... missing from wants`, `postgresql.service is in after`, `postgresql.service is in wants`.
- Replacing the settings-key assertion with `true` made `module-assertions` fail on all four planted keys (`database.password`, `mailbox.client_secret`, `tenant_id`, `mailbox.apiKey`: `no failed assertion mentions ...`).
- Setting the default `onCalendar` to `nonsense` made the schedule-check derivation fail (`Failed to parse calendar specification 'nonsense'`) and with it `calendar`.
- Dropping only the `hasContext` clause did not fail `module-assertions`: a store path is also caught by the `storeDir` prefix rule, so the two clauses overlap on a plain `writeText` path. `hasContext` still catches an interpolated store path that does not start with the store directory.

## Task Commits

1. **Task 1: Tracer - hardened shared sandbox and unit-verify** - `d1b63e8` (feat)
2. **Task 2: Scheduling, ordering and state options with module-eval and calendar** - `e112cd7` (feat)
3. **Task 3: MOD-04 assertions with module-assertions** - `3de748e` (feat)

Tracer gate: automated-only verify and `human_verify_mode` end-of-phase, so `unit-verify` and `vm` were re-run after the commit-ready state (exit 0) before expanding.

## Decisions Made

- `systemd-analyze` runs in `--user` scope inside the build sandbox (see key-decisions); the pinned unit lines and the 35 threshold are unchanged.
- The schedule check keeps only the `Normalized form` and `Original` lines in `$out`, because `Next elapse` and `From now` change with time.
- Each dropDir rule is its own assertion, so a bad value reports the exact rule it broke.

## Deviations from Plan

### Auto-fixed Issues

**1. [Rule 3 - Blocking] systemd-analyze cannot run in the system scope in the build sandbox**
- **Found during:** Task 1 (`unit-verify`)
- **Issue:** `systemd-analyze verify` and `security` failed with `Failed to create directory '/run/systemd/'`; `--root=` did not avoid it (an `strace` showed a literal `mkdirat("/run/systemd")`).
- **Fix:** run both with `--user` and `XDG_RUNTIME_DIR` set inside the builder, with `SYSTEMD_UNIT_PATH` pointing at the unit directory plus pkgs.systemd's example units. The user scope scores 3.0 against 2.8, still within threshold; verify still never dropped.
- **Files modified:** `nix/checks.nix`
- **Verification:** `unit-verify` passes; the ProtectSystem sensitivity probe fails it.
- **Committed in:** `d1b63e8`

**Total deviations:** 1 auto-fixed (1 blocking). **Impact:** none on scope; the gate is slightly stricter than the system scope.

## Issues Encountered

- One exploratory command in Task 1 evaluated the flake through `builtins.getFlake (toString ./.)` and started building eleven derivations before `head` cut it off. It was a mistake: the project rule is the git flake reference only. Nothing from it was kept and no `path:` flake was used for any reported result.
- The dev tree printed "Git tree is dirty" warnings during builds; no effect.

## Authentication Gates

None.

## Known Stubs

None.

## Threat Flags

None beyond the plan's threat model. T-12-08 (hardening plus offline score), T-12-09 (denylist over nested keys), T-12-10 (environmentFile), T-12-11 (dropDir overlap) and T-12-12 (calendar and timespan checks) are mitigated as planned and each has a failing-by-construction fixture.

## User Setup Required

None - no external service configuration required.

## Next Phase Readiness

- 12-04 can render the `sandbox` attrset (now including the hardening block, with `RestrictAddressFamilies` and `ReadWritePaths` list values) for the operator wrapper, and add `opnix.*` assertions beside the existing list.
- Open for 12-05 and the live run: `ProcSubset=pid`, `IOSchedulingClass=idle` and the three address families are unproven against real GDAL and Graph/S3 egress; the VM has no PostgreSQL, so the cycle still stops at `db_preflight`.

## Self-Check: PASSED

- Files found: `nix/module.nix`, `nix/checks.nix`
- Commits found on HEAD: `d1b63e8`, `e112cd7`, `3de748e`; `git rev-list --count 9f3720d..HEAD` = 3

---
*Phase: 12-nixos-module*
*Completed: 2026-12-10*
