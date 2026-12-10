---
phase: 12-nixos-module
plan: 02
subsystem: nixos-module
tags: [nixos, systemd, tmpfiles, pkgs.formats.toml, runNixOSTest, flake-parts]
status: complete

requires:
  - phase: 11-packaged-scheduled-run
    provides: packages.default (13 vicmap-* wrappers), vicmap-run-scheduled, last-run.json, preflight
  - phase: 12-nixos-module (plan 01)
    provides: D-230 stand-down and D-232 file modes the VM run depends on
provides:
  - "flake.nixosModules.default (key vicmap-database#nixosModules.default) importing nix/module.nix"
  - "services.vicmap-database options, static user and group, tmpfiles d/d/L+, oneshot unit, explicit timer"
  - "one shared sandbox attrset (D-217) that the unit renders now and the wrapper renders in 12-04"
  - "linux-only perSystem checks: vm, settings-merge, toml-loaders; evalFixture helper"
affects: [12-03, 12-04, 12-05, 12-06]

actuals:
  tokens: 5700
  tasks: 2
  commits: 2

plan_head_before: 5cc8bb8535e82638953bb424c21958221e2774d2
plan_head_after: 83aa0db6889e504f04108735f0ca70409bf96e65
commits: 2

tech-stack:
  added: []
  patterns:
    - "settings defaults are leaf-level mkDefault over builtins.fromTOML of the repository vicmap.toml, so module and dev config cannot drift"
    - "config reached through a tmpfiles L+ symlink to an immutable store TOML; ExecStart passes the symlink path"
    - "evalFixture: nixosSystem with boot.isContainer and nixpkgs.pkgs = pkgs, reading config values only, never toplevel"
    - "TOML oracle independent of the module: Python tomllib in the builder, shell-computed expected output_dir"

key-files:
  created:
    - nix/module.nix
    - nix/checks.nix
    - nix/vm-test.nix
  modified:
    - flake.nix

key-decisions:
  - "The loader override fixture is separate from the merge override fixture: the real loaders reject allowed_hosts = [example.invalid] because allowed_url_prefixes still names the S3 host"
  - "The unit has wantedBy = [], no startAt, restartIfChanged = false and stopIfChanged = false; only the explicit timer starts it"

requirements-completed: [MOD-01, MOD-02, MOD-03, MOD-07, PKG-03, CRED-01]

coverage:
  - id: D1
    description: "A NixOS VM that enables services.vicmap-database with an environmentFile has the static user and group, a 0750 state dir and 2770 drop dir before the first start, a vicmap.toml symlink into /nix/store, an active timer and the X-RestartIfChanged/X-StopIfChanged markers in the unit"
    requirement: MOD-02
    verification:
      - kind: integration
        ref: "nix build .#checks.x86_64-linux.vm --no-link -L"
        status: pass
    human_judgment: false
  - id: D2
    description: "A hand-started unit run executes vicmap-run-scheduled as the service user past preflight, ends non-zero, writes last-run.json (schema_version 1, outcome failed, exit_code 1, retention ok) owned by vicmap-database, and leaves exactly one run_finished journal line"
    requirement: MOD-07
    verification:
      - kind: integration
        ref: "nix build .#checks.x86_64-linux.vm --no-link -L"
        status: pass
    human_judgment: false
  - id: D3
    description: "Overriding one settings key keeps every other repository default, a list override replaces the list whole, an explicit default value renders to the same store path, and with no overrides the render equals vicmap.toml plus operator_zips.drop_dir"
    requirement: MOD-03
    verification:
      - kind: integration
        ref: "nix build .#checks.x86_64-linux.settings-merge --no-link -L"
        status: pass
    human_judgment: false
  - id: D4
    description: "The rendered TOML, reached through a symlink like the tmpfiles L+ rule, passes scheduled.preflight and load_config, and output_dir resolves to the symlink directory's artifacts, never the store"
    requirement: PKG-03
    verification:
      - kind: integration
        ref: "nix build .#checks.x86_64-linux.toml-loaders --no-link -L"
        status: pass
    human_judgment: false
  - id: D5
    description: "Secrets reach the unit only through EnvironmentFile naming a runtime path; no secret value exists in settings, the TOML, Environment= or the store (full eval-time rejection lands in 12-03)"
    requirement: CRED-01
    verification:
      - kind: integration
        ref: "nix build .#checks.x86_64-linux.vm --no-link -L (planted values generated inside the VM)"
        status: pass
    human_judgment: true
    rationale: "The VM proves the environmentFile path works with runtime-generated values; the opnix LoadCredential path and the store-path rejection are 12-03 and 12-04, so CRED-01 as a whole is not yet proven"
  - id: D6
    description: "A rebuild never stops or restarts a running cycle and nothing starts a full batch at boot (T-12-06)"
    requirement: MOD-01
    verification: []
    human_judgment: true
    rationale: "The unit markers are asserted, but the behaviour (a switch during a live cycle) is a verification: backstop truth and is exercised only by the SC5 live run"

duration: 6min
completed: 2026-12-10
---

# Phase 12 Plan 02: NixOS Module Tracer Summary

**NixOS module that renders `settings` to an immutable store TOML behind a tmpfiles `L+` symlink, creates the static user and 0750/2770 state layout, arms a timer, and runs `vicmap-run-scheduled` once in a VM to a real `last-run.json` as the service user, plus offline merge and real-loader checks.**

## Performance

- **Duration:** about 6 min wall clock (03:31Z to 03:37Z; most of it the first VM build)
- **Started:** 2026-12-10T03:31:30Z
- **Completed:** 2026-12-10T03:37:30Z
- **Tasks:** 2
- **Files modified:** 4 (3 created, 1 modified)

## Accomplishments

- `nixosModules.default` (fixed key) and `services.vicmap-database` with the planned options; `sandbox` and `configFile` are internal read-only options, so the unit and the 12-04 wrapper share one definition (D-217).
- The tracer VM test passed on its first build: layout, symlink, timer and unit markers asserted before the first start; one hand-started cycle then wrote `last-run.json` as `vicmap-database`.
- `settings-merge` and `toml-loaders` pass, and each fails when deliberately broken (sensitivity probes below).
- Darwin systems evaluate to no checks; packaging pins hold (`tests.test_packaged_smoke` 12 OK, `tests.test_scheduled_config` OK, 28 tests together).

## Measured Results

VM run (`nix build .#checks.x86_64-linux.vm --no-link -L`, test script 35.3 s):

```
last-run steps: {'retention': 'ok', 'batch': 'failed', 'completion': 'failed', 'staging_prune': 'failed'}
last-run failure_codes: ['db_connection_failed']
run_finished: {"exit_code":1,"failure_codes":["db_connection_failed"],"outcome":"failed","steps":[{"outcome":"ok","step":"retention"},{"outcome":"failed","step":"batch"},{"outcome":"failed","step":"completion"},{"outcome":"failed","step":"staging_prune"}]}
```

Acceptance criteria, as measured:

| Criterion | Result |
|-----------|--------|
| `nix build .#checks.x86_64-linux.vm --no-link` | exit 0 |
| `grep -c nixosModules.default flake.nix` | 2 (baseline 0) |
| `grep -c withPackages flake.nix` | 1 (unchanged); `^ *pythonEnv = ` also 1 |
| `grep -c "restartIfChanged = false" nix/module.nix` | 1 |
| `nix eval --json .#checks.aarch64-darwin --apply builtins.attrNames` | `[]` |
| `nix eval --json .#checks.x86_64-linux --apply builtins.attrNames` | `["settings-merge","toml-loaders","vm"]` |
| `python -m unittest tests.test_packaged_smoke tests.test_scheduled_config` | 28 tests OK |
| `grep -c evalFixture nix/checks.nix` | 5 |
| `grep -c preflight nix/checks.nix` | 1 |
| `nix build` of vm, settings-merge, toml-loaders together | exit 0 |

Sensitivity probes (each made once by hand, then reverted; the tree matched the committed `nix/checks.nix` afterwards):

- Editing the override expectation to `keep_superseded` 4 made `settings-merge` fail with `override render: scheduled.keep_superseded: expected 4, got 5`.
- Pointing the `toml-loaders` oracle at the symlink target's directory made `toml-loaders` fail with `default: output_dir is /build/tmp.ekZkHBrZUN/artifacts, expected /nix/store/artifacts`.

## Task Commits

1. **Task 1: Tracer - enable the module in a VM and run the unit once** - `ad4e2f0` (feat)
2. **Task 2: Offline MOD-03 checks** - `83aa0db` (test)

**Plan metadata:** committed separately after this summary (docs: complete plan).

Tracer gate: the VM check is automated-only and `human_verify_mode` is `end-of-phase`, so the verify was re-run after the commit (cached build, exit 0) and the tracer was treated as verified end to end before expanding.

## Files Created/Modified

- `flake.nix` - `inputs@{ self, ... }`, `flake.nixosModules.default` under a fixed key, linux-only `checks` in `perSystem`
- `nix/module.nix` - options, settings defaults, sandbox attrset, user and group, tmpfiles, oneshot unit, timer
- `nix/checks.nix` - `evalFixture`, `settings-merge`, `toml-loaders`, plus the VM check
- `nix/vm-test.nix` - the `vm` runNixOSTest

## Decisions Made

- `scheduler.timeout` default `4h`, `onCalendar` default `*-*-* 02:00:00`, `persistent` default true, as the plan set them (D-223, D-224, D-225); no change.
- Added a second override fixture for `toml-loaders` (see deviation 1); `settings-merge` keeps the plan's fixture.

## Deviations from Plan

### Auto-fixed Issues

**1. [Rule 1 - Bug] Plan's override fixture is not a valid policy for the real loaders**
- **Found during:** Task 2 (`toml-loaders`)
- **Issue:** The plan has `toml-loaders` also run the override fixture (`download.allowed_hosts = [ "example.invalid" ]`). `scheduled.preflight` correctly raised `config_invalid`: `_validate_download_targets` requires every `allowed_url_prefixes` host to be in `allowed_hosts`, and the default prefix still names `s3.ap-southeast-2.amazonaws.com`.
- **Fix:** Kept the plan's fixture for `settings-merge` (merge and list-replacement semantics) and added `loaderOverrideFixture` for `toml-loaders`: `keep_superseded = 5` and `allowed_hosts = [ "s3.ap-southeast-2.amazonaws.com" "example.invalid" ]`, a replaced list that is also a valid policy.
- **Files modified:** `nix/checks.nix`
- **Verification:** both checks build; the failed first attempt is itself evidence the loaders reject the invalid shape.
- **Committed in:** `83aa0db`

---

**Total deviations:** 1 auto-fixed (1 bug in the plan's fixture choice)
**Impact on plan:** None on scope; `toml-loaders` still covers a default and an overridden render.

## Issues Encountered

- The plan expected the VM cycle to fail because Graph is unreachable. It actually failed earlier, at `db_preflight` with `db_connection_failed`, because the VM has no PostgreSQL. All the plan's assertions still hold (`retention` ran, so preflight passed and the config and secrets arrived), but the VM does not exercise the Graph path at all, so the `networking.hosts` mapping is currently unused. It is cheap insurance for when a later plan adds a local database.
- The dev tree reported "Git tree is dirty" warnings during builds (flake.nix edits before commit); no effect.

## Authentication Gates

None.

## Known Stubs

None. The `environmentFile` handling is complete for the file path; the opnix `LoadCredential` path and the evaluation-time rejection of store paths and secret-looking keys are scoped to 12-03 and 12-04 by the plan.

## Threat Flags

None beyond the plan's threat model. T-12-04 (secrets in the store), T-12-06 (rebuild or boot starting a batch) and T-12-07 (root-owned 0755 state dir) are mitigated as planned and asserted by the VM (layout before first start, `X-RestartIfChanged=false`, `X-StopIfChanged=false`, no `last-run.json` before the manual start).

## User Setup Required

None - no external service configuration required.

## Next Phase Readiness

- 12-03 can add hardening, assertions and ordering to `nix/module.nix` and reuse `evalFixture`.
- 12-04 renders the existing `sandbox` attrset for the operator wrapper; `packages.default` is untouched.
- Open point for 12-05: the VM has no local PostgreSQL, so the batch step stops at `db_preflight`.

## Self-Check: PASSED

- Files found: `nix/module.nix`, `nix/checks.nix`, `nix/vm-test.nix`, `flake.nix`
- Commits found on HEAD: `ad4e2f0`, `83aa0db`; `git rev-list --count 5cc8bb8..HEAD` = 2

---
*Phase: 12-nixos-module*
*Completed: 2026-12-10*
