---
phase: 11-packaged-scheduled-run
plan: 07
subsystem: infra
tags: [nix, flake, packaging, makeWrapper, env-i, gdal, proj, smoke-test]

requires:
  - phase: 11-01
    provides: run_scheduled.py and vicmap_acquire/scheduled.py (SCRIPT_DIR and the sys.executable child argv the wrappers must satisfy)
  - phase: 11-03
    provides: prune_artifacts.py, the thirteenth CLI wrapped here
  - phase: 11-05
    provides: runs/ retention in prune_artifacts (list mode on a tree with no run directories is unaffected)
provides:
  - "flake.nix: pythonEnv (the single python3.withPackages binding), clis, wrapperFlags and packages.default (pname vicmap-database 0.3.0, passthru.pythonEnv and projDataDir, meta.mainProgram vicmap-run-scheduled)"
  - "Thirteen binaries: vicmap-adopt-tables, -check-baseline, -discover-order, -ingest-zip, -prune-artifacts, -prune-staging, -publish-order, -read-mailbox, -run-baseline, -run-scheduled, -show-audit, -stage-order and vicmap-python"
  - "$out/lib/vicmap-database/ holding the twelve scripts and vicmap_acquire/ (Python sources only)"
  - "tests/test_packaged_smoke.py: 12 env -i tests that build the git flake and fail, never skip"
affects: [phase-12-nixos-module, phase-12-operator-wrapper, PKG-03]

plan_head_before: a54f6f687e95df17456b440f8fcbccf08f30fe6c
plan_head_after: 2ea5b165572963d43e7ba0f0c81b6445bcfdddc6

actuals:
  tokens: 6600
  tasks: 2
  commits: 2

tech-stack:
  added: []
  patterns:
    - "copy-and-wrap: stdenvNoCC derivation copies the fileset source to lib/ and makeWrapper execs the shared pythonEnv interpreter with one script per binary"
    - "wrapperFlags prefix the packaged GDAL onto PATH, set PROJ_DATA to the merged ICSM grid directory, and set PYTHONDONTWRITEBYTECODE and PYTHONNOUSERSITE and unset PYTHONPATH"
    - "smoke tests take their oracle from an independent source (GDAL path from the devShell, script set from git ls-files) rather than from the wrapper text under test"

key-files:
  created:
    - tests/test_packaged_smoke.py
  modified:
    - flake.nix

key-decisions:
  - "lib.fileset.toSource with fileFilter worked at the pinned nixpkgs rev (research A6 settled); no lib.cleanSourceWith fallback was needed"
  - "pythonEnv moved verbatim out of devShells.default with its supply-chain comments; ps.requests was not added, so no package-legitimacy gate was triggered"
  - "FlakeSharesEnvTest reads devShells.default.nativeBuildInputs (mkShell packages land there at this nixpkgs rev; buildInputs is empty)"
  - "Wrapper output is byte-stable across the comment-only flake edit (same store path l1w2d8bn...), so the suite's build is a cache hit after the first run"

patterns-established:
  - "Packaged smoke tests run every command as env -i <absolute binary> from a fresh temp directory outside the repository; the only extra variables passed are the two the tests exist to exercise (a decoy PATH, a planted PYTHONPATH)"

requirements-completed: [PKG-01, PKG-02]

coverage:
  - id: D1
    description: "packages.default builds from the git flake and holds exactly thirteen wrappers, one per repository CLI plus vicmap-python; each wrapper execs the shared interpreter with only its own script, and the wrapped script set equals git ls-files' top-level Python files"
    requirement: "PKG-01"
    verification:
      - kind: unit
        ref: "tests/test_packaged_smoke.py#WrapperSetTest"
        status: pass
      - kind: other
        ref: "nix build .#default --no-link --print-out-paths"
        status: pass
    human_judgment: false
  - id: D2
    description: "Every wrapper prints usage and exits 0 under env -i from a directory outside the repository"
    requirement: "PKG-01"
    verification:
      - kind: unit
        ref: "tests/test_packaged_smoke.py#EnvIStartupTest"
        status: pass
    human_judgment: false
  - id: D3
    description: "Under env -i the packaged GDAL wins on PATH even against a decoy ogrinfo, PROJ_DATA names one directory holding proj.db and the ICSM grid, ogrinfo --version runs, and pyogrio, pyproj, psycopg, O365 and html5lib import"
    requirement: "PKG-01"
    verification:
      - kind: unit
        ref: "tests/test_packaged_smoke.py#RuntimeEnvironmentTest"
        status: pass
    human_judgment: false
  - id: D4
    description: "A sys.executable child started from inside a wrapper inherits PATH and PROJ_DATA and runs a sibling script, which is how run_scheduled starts its steps"
    requirement: "PKG-01"
    verification:
      - kind: unit
        ref: "tests/test_packaged_smoke.py#SiblingSpawnTest"
        status: pass
    human_judgment: false
  - id: D5
    description: "vicmap-run-scheduled from a non-repository directory exits 1 preflight_failed with secrets_missing, writes last-run.json and prints one run_finished line as the last line; vicmap-prune-artifacts exits 0 in list mode with candidate_count 1 and changes nothing"
    requirement: "PKG-01"
    verification:
      - kind: unit
        ref: "tests/test_packaged_smoke.py#PackagedRunScheduledTest, PackagedPruneArtifactsTest"
        status: pass
    human_judgment: false
  - id: D6
    description: "The dev shell and the package use the identical pythonEnv store path (nix eval of both outputs plus the wrapper text), and flake.nix binds pythonEnv once with the only withPackages call"
    requirement: "PKG-02"
    verification:
      - kind: unit
        ref: "tests/test_packaged_smoke.py#FlakeSharesEnvTest"
        status: pass
    human_judgment: false
  - id: D7
    description: "Prohibition: nothing ran nix develop or nix build against a path: flake reference (git flake .#default only, in the plan's commands and in the test)"
    verification:
      - kind: other
        ref: "judgment: every nix invocation in this plan and tests/test_packaged_smoke.py uses .#default or .#<attr>"
        status: pass
    human_judgment: true
    rationale: "The prohibition is a negative about invocations; no test can assert that a human never types path:."

duration: 20 min
completed: 2026-12-04
status: complete
---

# Phase 11 Plan 07: Packaged CLIs and env -i smoke test Summary

**`packages.default` wraps every repository CLI as `vicmap-<name>` (plus `vicmap-python`) on the same `pythonEnv` the dev shell uses, with the packaged GDAL first on PATH and PROJ_DATA holding the vendored ICSM grid, proven by a 12-test `env -i` smoke suite.**

## Performance

- **Duration:** about 20 min (build 8 s, smoke suite 23 s, full suite 148 s)
- **Completed:** 2026-12-04
- **Tasks:** 2 of 2
- **Files modified:** 2 (flake.nix modified, tests/test_packaged_smoke.py created)

## Accomplishments

- Hoisted the dev shell's inline `python3.withPackages` into one `pythonEnv` binding in `flake.nix`, with its three supply-chain comment blocks moved verbatim. `devShells.default.packages` is now `git buildOpnix gdal postgresql pythonEnv` and the shellHook is untouched.
- Added `clis`, `wrapperFlags` and `packages.default`: a `stdenvNoCC` derivation whose source is a `lib.fileset` of only `vicmap_acquire/**/*.py` and the twelve CLI scripts, installed to `$out/lib/vicmap-database/`, with a `makeWrapper` per CLI generated in Nix (underscores to hyphens) and a thirteenth `vicmap-python`. No secret name, host or vicmap.toml path appears in any wrapper.
- `nix build .#default` produced `/nix/store/l1w2d8bn8p6ril3dkh7cz9n5l0vcplxa-vicmap-database-0.3.0`; `env -i .../bin/vicmap-run-scheduled --help` from a temp directory printed usage and exited 0 before the tests were written.
- `tests/test_packaged_smoke.py` runs everything as `env -i <absolute binary>` from fresh temp directories outside the repository. 12 tests across the seven planned classes pass in about 23 s; the full suite is 2605 tests OK (2593 before this plan plus 12).
- Mutation checks confirmed the tests discriminate: switching `--prefix PATH` to `--suffix PATH` failed the decoy-ogrinfo ordering test, and removing `--unset PYTHONPATH` failed the planted-PYTHONPATH test. Both were reverted; flake.nix at HEAD is the unmutated version.

## Task Commits

1. **Task 1: hoist pythonEnv and add packages.default** - `6dc7532` (feat)
2. **Task 2: env -i smoke test of the built package** - `2ea5b16` (test)

## Deviations from Plan

### Auto-fixed Issues

**1. [Rule 2 - Missing critical functionality] PYTHONPATH shadowing test**
- **Found during:** Task 2
- **Issue:** T-11-23 is a `mitigate` threat (ambient PYTHONPATH or user site shadowing packaged modules), but the planned classes only cover PATH ordering. Under a bare `env -i` PYTHONPATH is never set, so removing `--unset PYTHONPATH` from the wrapper would have gone unnoticed (confirmed by mutation: the first mutation run failed only the PATH test).
- **Fix:** Added `RuntimeEnvironmentTest.test_an_ambient_pythonpath_cannot_shadow_a_packaged_module`, which plants a `pyproj.py` on a caller-supplied PYTHONPATH and asserts the real pyproj is imported and PYTHONPATH is unset inside the wrapper. This is the second place a test passes an extra variable to `env -i`; like the decoy PATH it is the stimulus the test exists to apply, not a way to weaken an assertion.
- **Files modified:** tests/test_packaged_smoke.py
- **Commit:** 2ea5b16

**2. [Rule 1 - Bug] Comment reintroduced a second withPackages occurrence**
- **Found during:** Task 1 acceptance check
- **Issue:** My explanatory comment on `pythonEnv` read "Keep this the only withPackages call", so `grep -c withPackages flake.nix` returned 2 against the plan's required 1 (and against FlakeSharesEnvTest's text assertion).
- **Fix:** Reworded to "This is the only place a Python environment is assembled." Comment-only; the derivation hash is unchanged.
- **Files modified:** flake.nix
- **Commit:** 6dc7532 (made before the commit)

**Total deviations:** 2 auto-fixed (1 Rule 2, 1 Rule 1). **Impact:** none on scope; one extra test.

The plan's two conditional fallbacks did not trigger: `lib.fileset` worked at this nixpkgs rev (no `lib.cleanSourceWith`), and `devShells.<system>.default.nativeBuildInputs` is where mkShell places `packages`, so no other attribute was evaluated.

## Verification

- `nix build .#default --no-link --print-out-paths` succeeds; `ls $out/bin` lists exactly 13 names.
- `grep -c pythonEnv flake.nix` is 5 (binding, two wrapper uses, passthru, devShell; at least 3 required); `grep -c withPackages flake.nix` is 1; `grep -c 'packages.default' flake.nix` is 1.
- `python -m unittest tests.test_packaged_smoke`: Ran 12 tests, OK.
- `python -m unittest discover -s tests -t .`: Ran 2605 tests, OK.
- `grep -c 'skipTest\|unittest.skip' tests/test_packaged_smoke.py` is 0; `grep -c '"env", "-i"' tests/test_packaged_smoke.py` is 1 (the shared `_packaged` helper; the two stimulus tests spell `"env",` and `"-i",` on separate lines).

## Issues Encountered

None. Note for the operator: the full suite now builds the package through `tests/test_packaged_smoke.py`, so it needs Nix and a reachable store; after the first build it is a cache hit (the pythonEnv is the dev shell's identical derivation).

## Known Stubs

None.

## Threat Flags

None. The only new surface is the wrapper scripts, covered by T-11-23 to T-11-26 in the plan's threat model; no new network endpoint, auth path or trust-boundary file access.

## Next Phase Readiness

Phase 12 can import the flake and dispatch to the thirteen `vicmap-*` binaries (names are the D-212 contract) and read `passthru.pythonEnv` and `passthru.projDataDir`. PKG-03's `nix flake check` can reuse the smoke assertions. Phase 11 has no remaining plans after this one if 11-04/11-06 are already complete.

## Self-Check: PASSED

- FOUND: flake.nix, tests/test_packaged_smoke.py
- FOUND commits: 6dc7532, 2ea5b16 (both ancestors of HEAD; `git rev-list --count` from the plan ledger is 2)
