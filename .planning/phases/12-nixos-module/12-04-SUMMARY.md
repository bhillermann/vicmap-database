---
phase: 12-nixos-module
plan: 04
subsystem: nixos-module
tags: [nixos, systemd-run, opnix, loadcredential, secrets, flake-checks, operator-wrapper]
status: complete

requires:
  - phase: 12-nixos-module (plan 02)
    provides: module options, the shared sandbox attrset, evalFixture, the vm check
  - phase: 12-nixos-module (plan 03)
    provides: hardened sandbox, assertions list, unit-verify and module-assertions checks
provides:
  - "nix/operator-wrapper.nix: sudo vicmap-database <subcommand> dispatching 12 CLIs plus python through systemd-run with the unit's own sandbox"
  - "nix/secrets.nix: the one five-entry secret map (env name, opnix credential ID, op:// reference) behind both the dev shell and the module"
  - "services.vicmap-database.opnix.{enable,references}, LoadCredential and the vicmap-with-secrets export script, opnix and secret-source assertions"
  - "checks operator-wrapper, opnix-contract, planted-secret, smoke-env-i; nix flake check passes with 11 checks"
affects: [12-05, 12-06]

actuals:
  tokens: 11500
  tasks: 3
  commits: 3

plan_head_before: 65d3a629111174ff4a1bae340487837245e13dae
plan_head_after: c943e9761adcf8550e3ee5982f3297cc940af188
commits: 3

tech-stack:
  added: []
  patterns:
    - "one attrset, two renderers: toRunArgs renders services.vicmap-database.sandbox with NixOS's own toOption value rules, so each -p equals its unit line"
    - "name-keyed secret map: credential ID to env name, never positional; the oracle for the name set is REQUIRED_SECRET_ENV_VARS parsed with ast"
    - "opnix option surface detected with options.services ? onepassword-secrets; definitions for it sit in a conditional mkMerge element, never under mkIf"
    - "recording stub standing in for systemd-run, argv NUL-separated, so a check drives the real wrapper script"
    - "structural planted-marker scan with a mutant negative control"

key-files:
  created:
    - nix/operator-wrapper.nix
    - nix/secrets.nix
  modified:
    - flake.nix
    - nix/module.nix
    - nix/checks.nix

key-decisions:
  - "opnix.references has no option default; each default is a leaf-level mkDefault in config, so overriding one credential keeps the other four (an attrsOf default would be dropped whole)"
  - "Definitions for services.onepassword-secrets live in a lib.optionalAttrs hasOpnix element of a top-level mkMerge: an undeclared option is an error even under mkIf false"
  - "Parity ignores NixOS's own quoted Environment=\"PATH=...\" lines (PATH, LOCALE_ARCHIVE, TZDIR); the sandbox writes its entries unquoted"
  - "opnix.references is also asserted to name only the five credentials, so a typo cannot silently be ignored"

requirements-completed: [RUN-05, CRED-01, MOD-04, PKG-03]

coverage:
  - id: D1
    description: "vicmap-database dispatches each of the 12 packaged CLIs by hyphenated name and python through systemd-run (--pipe without a terminal), injects --config /var/lib/vicmap-database/vicmap.toml for CLIs only, passes the exit status through, and refuses non-root, unknown subcommands, no subcommand and every --c to --config form (alone, with a value, with =value; at the start, middle and after --) before systemd-run is called"
    requirement: RUN-05
    verification:
      - kind: integration
        ref: "nix build .#checks.x86_64-linux.operator-wrapper --no-link -L"
        status: pass
    human_judgment: false
  - id: D2
    description: "Every -p property the wrapper passes equals, key for key and value for value, the rendered unit line for every key of sandbox, in the environmentFile and the opnix fixture; TimeoutStartSec, TimeoutStopSec, Type, ExecStart and SyslogIdentifier are never passed"
    requirement: RUN-05
    verification:
      - kind: integration
        ref: "nix build .#checks.x86_64-linux.operator-wrapper --no-link -L"
        status: pass
    human_judgment: false
  - id: D3
    description: "With opnix.enable the unit has exactly the five LoadCredential strings from the real opnix module's secretPaths, no EnvironmentFile, orders after and wants opnix-secrets.service, runs vicmap-with-secrets, and vicmap-database is in none of opnix's restart-on-change lists; the references override reaches the opnix secret"
    requirement: CRED-01
    verification:
      - kind: integration
        ref: "nix build .#checks.x86_64-linux.opnix-contract --no-link -L"
        status: pass
    human_judgment: false
  - id: D4
    description: "vicmap-with-secrets exports a variable only from a non-empty credential file (trailing newlines stripped), leaves a missing or empty one unset, exports nothing without CREDENTIALS_DIRECTORY and prints nothing; its export set and pairing equal REQUIRED_SECRET_ENV_VARS parsed with ast"
    requirement: CRED-01
    verification:
      - kind: integration
        ref: "nix build .#checks.x86_64-linux.opnix-contract --no-link -L"
        status: pass
    human_judgment: false
  - id: D5
    description: "Setting both secret sources or neither, opnix.enable without opnix's module or with services.onepassword-secrets disabled, the unit in systemdIntegration.services or in a secret's services (list, attrset, .service form) and an unknown opnix.references key all fail evaluation with a services.vicmap-database: message"
    requirement: MOD-04
    verification:
      - kind: integration
        ref: "nix build .#checks.x86_64-linux.module-assertions --no-link -L"
        status: pass
    human_judgment: false
  - id: D6
    description: "A planted environmentFile marker appears only as EnvironmentFile=, a planted op:// reference marker appears in no unit, timer, TOML, wrapper, export script or package closure, no secret env name is assigned a literal, and a mutant that puts a value in the unit's environment makes the same scan fail"
    requirement: PKG-03
    verification:
      - kind: integration
        ref: "nix build .#checks.x86_64-linux.planted-secret --no-link -L"
        status: pass
    human_judgment: false
  - id: D7
    description: "vicmap-run-scheduled --help and a vicmap-python GDAL/PROJ/import probe run under env -i from a fresh non-repo directory in the build sandbox, and nix flake check passes with all 11 checks"
    requirement: PKG-03
    verification:
      - kind: integration
        ref: "nix build .#checks.x86_64-linux.smoke-env-i --no-link -L; nix flake check -L"
        status: pass
    human_judgment: false
  - id: D8
    description: "A real transient unit started by the wrapper behaves like the service unit: -p CapabilityBoundingSet= (empty) drops all capabilities, repeated -p RestrictAddressFamilies and LoadCredential accumulate rather than replace, and a real opnix rotation never stops a running cycle"
    requirement: RUN-05
    verification: []
    human_judgment: true
    rationale: "Only the arguments and unit text are proven offline (systemd-run is a recording stub). Runtime semantics of -p against a system manager are the 12-05 VM drift test and the SC5 live run (12-RESEARCH Pitfall 5)"

duration: 13min
completed: 2026-12-10
---

# Phase 12 Plan 04: Operator Wrapper and opnix Secrets Summary

**`sudo vicmap-database <cli>` runs any packaged CLI (and python) through `systemd-run` with exactly the service unit's rendered sandbox against the symlinked config, `opnix.enable` swaps the secret source to `LoadCredential=` with a name-keyed export script, and four new offline checks (plus `nix flake check`, 11 checks) prove dispatch, refusals, parity, the real opnix contract and store-side secret hygiene.**

## Performance

- **Duration:** about 13 min (03:47Z to 04:00Z; approximate, the start time was not captured at spawn)
- **Tasks:** 3
- **Files modified:** 5 (2 created: `nix/operator-wrapper.nix`, `nix/secrets.nix`; 3 modified)

## Accomplishments

- `nix/operator-wrapper.nix`: a case table generated from `packages.default.passthru.clis` plus `python`, root check, refusal of the whole `--c` to `--config` family in every position, `--pty` only when all three streams are terminals, argv passed straight to `systemd-run` (never `sh -c`).
- `toRunArgs` renders the one `sandbox` attrset with NixOS's own `toOption` value rules; the unit and the wrapper therefore share one definition (D-217).
- `nix/secrets.nix` is the single secret map; the dev shell's opnix JSON is built from it and its drvPath did not change.
- `opnix.enable` defines the five opnix secrets, loads them through `LoadCredential=`, drops `EnvironmentFile=`, orders after `opnix-secrets.service` and runs `vicmap-with-secrets`, which the checks execute against a fake credentials directory.
- Four new checks, all non-vacuous (sensitivity probes below).

## Measured Results

`nix flake check -L` (exit 0, `all checks passed!`) checked these derivations on x86_64-linux: `vm, settings-merge, toml-loaders, operator-wrapper, planted-secret, smoke-env-i, opnix-contract, unit-verify, module-eval, module-assertions, calendar` (11). All 11 were then built explicitly with `nix build` and exit 0. The other three systems are omitted by `nix flake check` (incompatible); `.#checks.aarch64-darwin` evaluates to `[]`.

`operator-wrapper` output: `shipped wrapper refused uid 1000 with exit 2 and a sudo message` and `operator-wrapper: 2 fixtures ok` (the environmentFile and the opnix fixture).

`planted-secret` output:

```
M violations, as the negative control requires:
  M: secret name O365_AUTH_SECRET in the unit
  M: planted value in the unit
P1 pass
P2 pass
M fail
```

`smoke-env-i` output: `smoke-env-i: ogrinfo GDAL 3.13.2 "Iowa City", released 2026/07/20, proj.db and grid present, 5 imports ok`.

`opnix-contract` output: `opnix-contract: 5 env names, pairing and export behaviour ok`.

Dev shell drvPath, before and after moving the op:// references into `nix/secrets.nix`:

```
before: /nix/store/3acj86n1j5320k7piicg2j3mk3dls4bw-nix-shell.drv
after:  /nix/store/3acj86n1j5320k7piicg2j3mk3dls4bw-nix-shell.drv
```

Acceptance criteria as measured:

| Criterion | Result |
|-----------|--------|
| `nix build .#checks.x86_64-linux.operator-wrapper --no-link` | exit 0 |
| `grep -c "inherit pythonEnv projDataDir clis" flake.nix` | 1 (baseline 0) |
| `python -m unittest tests.test_packaged_smoke` | 12 tests OK (still 13 binaries, wrapper not in the package) |
| `nix build` of opnix-contract, module-assertions, operator-wrapper, module-eval | exit 0 |
| `grep -c vicmapDatabaseReaderPassword nix/secrets.nix` | 1 |
| `grep -c LoadCredential nix/module.nix` | 3 (baseline 0) |
| `grep -c withPackages flake.nix` | 1 (unchanged) |
| `grep -c PLANTED-VALUE-MARKER nix/checks.nix` | 3 |
| `nix build` of planted-secret and smoke-env-i | exit 0, outcomes P1 pass, P2 pass, M fail |
| `nix flake check -L` | exit 0, `error:` count 0 |

Sensitivity probes (each made once by hand, then reverted; the tree matched the commit afterwards):

- Dropping `--conf` and `--conf=*` from the refused forms made `operator-wrapper` fail: `run-baseline start ['--conf']: exit 0, stub called`, and the same for the `--conf /x`, `--conf=/x` forms and for python, in all three positions.
- Replacing the secret-services assertion with `true` made `module-assertions` fail on three fixtures (`unit in a secret's services (list)`, `(attrset)`, `unit.service in a secret's services`: `no failed assertion mentions secrets.<name>.services`).
- Swapping two env names in `nix/secrets.nix` made `opnix-contract` fail on the pairing and on the behaviour (`O365_AUTH_ID: exported 'planted-secret value', expected 'planted-id-value'`).
- Reversing the `LoadCredential` list made `opnix-contract` fail with `LoadCredential is not exactly the five credential:path strings`.
- Putting `${cfg.environmentFile}` and an op:// reference in the unit description made `planted-secret` fail P1 (`environment file marker on a unit line other than EnvironmentFile=`, `op:// reference in the unit`) and P2.

## Task Commits

1. **Task 1: Tracer - the operator wrapper end to end** - `c3ae7b1` (feat)
2. **Task 2: opnix secrets through LoadCredential, shared secret map, opnix-contract** - `ec846e4` (feat)
3. **Task 3: planted-secret scan, env -i smoke run, nix flake check** - `c943e97` (feat)

**Plan metadata:** committed separately after this summary (docs: complete plan).

Tracer gate: `type="tracer"` with an automated-only verify and `human_verify_mode` end-of-phase, so the verify was re-run end to end after the commit-ready state (`operator-wrapper` exit 0, `tests.test_packaged_smoke` OK) and the tracer was treated as verified before expanding.

## Decisions Made

- `opnix.references` carries leaf-level `mkDefault` values instead of an option default, so a one-key override keeps the other four (`opnixOverrideFixture` pins this).
- The opnix option surface is detected with `options.services ? "onepassword-secrets"`; the module never imports opnix's module and a host without it still evaluates (the `opnix.enable without the opnix module` fixture pins the message).
- The credential-to-env pairing is also written out literally in the Python oracle, not only the env-name set, because the real risk is a misaligned pair.

## Deviations from Plan

### Auto-fixed Issues

**1. [Rule 1 - Bug] An undeclared `services.onepassword-secrets` definition fails evaluation even when empty**
- **Found during:** Task 2 (`module-assertions`)
- **Issue:** Putting `services.onepassword-secrets = lib.optionalAttrs hasOpnix { ... }` inside the module's `config = lib.mkIf cfg.enable { ... }` made every host without opnix fail with `The option services.onepassword-secrets does not exist`, because the module system pushes the `mkIf` down onto the undeclared path.
- **Fix:** `config` became `lib.mkMerge [ (lib.mkIf cfg.enable { ... }) (lib.optionalAttrs hasOpnix { services.onepassword-secrets.secrets = lib.mkIf ...; }) ]`, so without opnix the second element is `{}` and defines nothing.
- **Files modified:** `nix/module.nix`
- **Verification:** all four Task 2 checks build; the `opnix.enable without the opnix module` fixture reports its assertion instead of an evaluation error.
- **Committed in:** `ec846e4`

**2. [Rule 2 - Missing critical functionality] Unknown `opnix.references` keys were silently ignored**
- **Found during:** Task 2
- **Issue:** Only the five known credential IDs are read, so a typo in an override (`opnix.references.vicmapDatabaseTenantID = ...`) would leave the default reference in place with no message.
- **Fix:** an assertion naming the unknown keys and the five valid IDs, with a `module-assertions` fixture.
- **Files modified:** `nix/module.nix`, `nix/checks.nix`
- **Committed in:** `ec846e4`

**3. [Rule 3 - Blocking] The unit carries NixOS's own `Environment=` lines, so a naive parity comparison cannot pass**
- **Found during:** Task 1 (inspecting the rendered unit)
- **Issue:** NixOS adds quoted `Environment="PATH=..."`, `LOCALE_ARCHIVE` and `TZDIR` lines from the `environment` option, which are not part of `sandbox`.
- **Fix:** the parity oracle skips `Environment="..."` lines (quoted); the sandbox's own unquoted `Environment=PYTHONUNBUFFERED=1` is compared. The `planted-secret` mutant covers anything leaking through the quoted route.
- **Files modified:** `nix/checks.nix`
- **Committed in:** `c3ae7b1`

---

**Total deviations:** 3 auto-fixed (1 bug, 1 missing critical, 1 blocking). **Impact:** none on scope; one extra assertion beyond the plan.

## Issues Encountered

- To read the rendered unit text I evaluated the flake with `builtins.getFlake "git+file://$PWD"` from a scratchpad expression. That is a git flake reference, not a `path:` one, so the project rule held; no `path:` reference was used anywhere.
- The dev tree printed "Git tree is dirty" warnings during builds; no effect.
- The wrapper's non-root refusal is only exercised when the build user is not root (it is uid 1000 here); the check prints a skip line if a builder ever runs as root.

## Authentication Gates

None.

## Known Stubs

None.

## Threat Flags

None beyond the plan's threat model. T-12-14 (config override), T-12-15 (hand run outside the sandbox), T-12-16 (secret in store or argv), T-12-17 (opnix restart kills a batch), T-12-18 (opnix exits 0 without secrets) and T-12-19 (injection) are mitigated as planned and each has a failing-by-construction fixture or probe.

## User Setup Required

None - no external service configuration required. For the live host (12-06) the operator sets `services.vicmap-database.opnix.enable = true`, imports opnix's module and leaves `environmentFile` unset; the 1Password items named in `nix/secrets.nix` must exist.

## Next Phase Readiness

- 12-05 can drive the real wrapper in a VM against the real unit: the open runtime questions are whether `-p CapabilityBoundingSet=` (empty), repeated `-p RestrictAddressFamilies=` and repeated `-p LoadCredential=` behave like the unit-file lines (compare `CapBnd`, `NoNewPrivs`, `Seccomp`, credential directory), and what `LoadCredential=` of a missing opnix file does (`vicmap-with-secrets` leaves the name unset, so preflight is the backstop).
- `wrapperArgs.launcher` and `nix/vm-test.nix` stay free for 12-05's opnix stub module (`nix/opnix-stub.nix`).
- The VM still has no PostgreSQL, so the cycle stops at `db_preflight`.

## Self-Check: PASSED

- Files found: `nix/operator-wrapper.nix`, `nix/secrets.nix`, `nix/module.nix`, `nix/checks.nix`, `flake.nix`
- Commits found on HEAD: `c3ae7b1`, `ec846e4`, `c943e97`; `git rev-list --count 65d3a62..HEAD` = 3
- Acceptance criteria re-run after the last commit: `nix build` of all 11 checks exit 0, `tests.test_packaged_smoke` 12 OK

---
*Phase: 12-nixos-module*
*Completed: 2026-12-10*
