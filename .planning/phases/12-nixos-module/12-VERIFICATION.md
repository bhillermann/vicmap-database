---
phase: 12-nixos-module
verified: 2026-12-14T04:00:00Z
status: passed
score: 5/5 must-haves verified
covered_files:
  - ".planning/phases/12-nixos-module/12-01-PLAN.md"
  - ".planning/phases/12-nixos-module/12-01-SUMMARY.md"
  - ".planning/phases/12-nixos-module/12-02-PLAN.md"
  - ".planning/phases/12-nixos-module/12-02-SUMMARY.md"
  - ".planning/phases/12-nixos-module/12-03-PLAN.md"
  - ".planning/phases/12-nixos-module/12-03-SUMMARY.md"
  - ".planning/phases/12-nixos-module/12-04-PLAN.md"
  - ".planning/phases/12-nixos-module/12-04-SUMMARY.md"
  - ".planning/phases/12-nixos-module/12-05-PLAN.md"
  - ".planning/phases/12-nixos-module/12-05-SUMMARY.md"
  - ".planning/phases/12-nixos-module/12-06-PLAN.md"
  - ".planning/phases/12-nixos-module/12-06-SUMMARY.md"
  - "flake.lock"
  - "flake.nix"
  - "nix/checks.nix"
  - "nix/module.nix"
  - "nix/operator-wrapper.nix"
  - "nix/opnix-stub.nix"
  - "nix/secrets.nix"
  - "nix/vm-probe.py"
  - "nix/vm-test.nix"
  - "run_scheduled.py"
  - "tests/test_report_modes.py"
  - "tests/test_run_scheduled.py"
  - "tests/test_scheduled.py"
  - "tests/test_scheduled_state.py"
  - "vicmap.toml"
  - "vicmap_acquire/report.py"
  - "vicmap_acquire/scheduled.py"
  - "vicmap_acquire/scheduled_state.py"
covered_digest: "v4:sha256:f319aedf7ae75959bc461141432f8232a5771f782a9589c1001a1896123224c0"
behavior_unverified: 0
overrides_applied: 0
re_verification:
  previous_status: passed
  previous_score: 5/5
  gaps_closed: []
  gaps_remaining: []
  regressions: []
---

# Phase 12: NixOS Module Verification Report

**Phase Goal:** The operator can add this repo as a flake input, enable `services.vicmap-database`, and get a hardened systemd timer that runs the scheduled run as a dedicated service user, with secrets kept out of the Nix store, proven by offline checks and a VM test.
**Verified:** 2026-12-14
**Status:** passed
**Re-verification:** Yes. The earlier report (2026-12-11, HEAD 35a9ad0) went stale when the nine code-review fixes changed `nix/checks.nix`, `nix/module.nix`, `nix/vm-probe.py`, `run_scheduled.py` and `vicmap_acquire/scheduled_state.py`. This run re-checks every must-have against HEAD af4e722 (working tree clean).

## What changed since the last verification

`git diff 35a9ad0 HEAD` over the covered files touches exactly those five files (125 insertions, 11 deletions). I read the full diff:

| Fix | Change | Effect on must-haves |
| --- | ------ | -------------------- |
| WR-01 | `secretKeyPattern` widened (`pwd`, whole-segment `pw`/`cert`/`sas`, `^key$`, prefixed `*key`, `dsn`, `conninfo`, `connection_string`, `bearer`); new `urlCredentialPattern` assertion on string leaves | Strengthens MOD-04 / SC2. Accepted-fixture list proves `primary_key`, `sslrootcert` and the real `vicmap.toml` keys are not refused. |
| WR-02 | `scheduleCheck` also runs `systemd-analyze timespan` on `randomizedDelaySec`; new `delayFixture`, `DELAY_CHECK` in the `calendar` check | Closes the earlier warning. Consistent with the option description. |
| WR-03 | `hiddenFromService` extended to `/tmp /var/tmp /proc /sys /dev /nix`; new `stateFiles` assertion for `vicmap.toml`, `last-run.json`, `standing.json`, `.scheduled.lock` | Closes the earlier warning. Default `${stateDir}/drop` and `/srv/...` still accepted (fixtures). |
| WR-04 | `dropDir` must match `[A-Za-z0-9._/+@=,-]+` | Refuses whitespace and `%` that systemd would reinterpret in `ReadWritePaths`. |
| WR-05 | URL-credential regex refuses `redis://:pw@h`, ignores `@` after `?` or `#` | Fixtures for both directions. |
| IN-01 | `write_standing` docstring says `STANDING_MODE`, 0640 | Documentation only; code unchanged. |
| IN-02 | `calendar` check pins the exact `Normalized form: Mon..Fri *-*-* 03:30:00` line | Check is stronger, no longer vacuous. |
| IN-03 | `vm-probe.py` writes its output with mode 0600 and adds `connect_timeout=10` | The VM tests read the probe files as root via `machine.succeed("cat ...")`, so no consumer is affected (confirmed by the `vm` run below). |
| IN-04 | Docstring in `run_scheduled.py` documents the unconditional 0640 | Documentation only. |

No fix touched `vm-test.nix`, `operator-wrapper.nix`, `secrets.nix`, `opnix-stub.nix` or `flake.nix`.

## Goal Achievement

### Observable Truths (ROADMAP success criteria)

| #   | Truth | Status | Evidence |
| --- | ----- | ------ | -------- |
| 1 | Raw `scheduler.onCalendar` yields a timer (`Persistent` configurable) and a hardened `Type=oneshot` unit with explicit `TimeoutStartSec`, `restartIfChanged = false`, ordering after network-online, secrets and optionally Tailscale, unthrottled journal; static `vicmap-database` user (or `scheduler.user`), state under `/var/lib/vicmap-database` with an operator-writable drop folder | VERIFIED | `module-eval`, `unit-verify` and `calendar` rebuilt at HEAD, exit 0. `calendar` now also pins the normalized weekday line and validates `randomizedDelaySec`. `vm` rebuilt at HEAD, exit 0, "test script finished in 98.82s": reads back `Type=oneshot`, user/group, `UMask`, `ProtectSystem`, `TimeoutStartUSec`, `LogRateLimitIntervalUSec=0`, After/Wants, timer `Persistent`, `X-RestartIfChanged=false`, state `750`, drop `2770` from the booted PID 1. |
| 2 | Overriding one `settings` key keeps every other default; rendered TOML immutable in the store, reached via the `/var/lib/vicmap-database/vicmap.toml` symlink so relative dirs resolve under the state dir (regression-pinned); eval rejects a secret-looking `settings` key and a store-path `environmentFile` | VERIFIED | `settings-merge`, `toml-loaders` (real loaders under `env -i`, `output_dir` under the symlink dir, not `/nix/store`) and `module-assertions` all rebuilt at HEAD, exit 0. `module-assertions` now carries planted fixtures for `pwd`, `dsn`, `conninfo`, URL credentials (named-user and empty-user) plus accepted fixtures for `primary_key`, `sslrootcert`, `?...@`, `#...@`, so the widened denylist is shown not to refuse the real `vicmap.toml` or legitimate names. The earlier WR-01 caveat (denylist misses `pwd`, `dsn`, `conninfo`, bare key names, URL userinfo) is closed. |
| 3 | Secrets from `environmentFile` by default, or opnix files via `LoadCredential=` when `opnix.enable`, same env var names; unit not in opnix's restart-on-change list; a planted secret never appears in closure, rendered config or argv | VERIFIED | `opnix-contract` and `planted-secret` rebuilt at HEAD, exit 0. `vm` and `vm-opnix` both rebuilt at HEAD, exit 0 (`vm-opnix` test script finished in 98.07s). In the `vm` log the fixed-string scans over `/etc/systemd/system`, `/etc/tmpfiles.d`, state dir, `systemctl show`, boot journal and `/proc/*/cmdline` (with the planted-argv positive control) all return zero. `nix/secrets.nix`, the credential wiring and the opnix assertions are untouched by the review fixes. |
| 4 | `nix flake check` passes offline (module eval, TOML validated by real loaders, `systemd-analyze calendar`, planted-secret grep, `env -i` smoke); a NixOS VM test boots the module, starts the timer and unit, and proves service user, state layout and hardening | VERIFIED | All 12 checks built individually at HEAD, exit 0: `calendar`, `module-assertions`, `module-eval`, `operator-wrapper`, `opnix-contract`, `planted-secret`, `settings-merge`, `smoke-env-i`, `toml-loaders`, `unit-verify`, `vm`, `vm-opnix`. The check set is exactly these 12 (`nix eval .#checks.x86_64-linux` attribute names). This is the same set `nix flake check` aggregates; I did not re-run the aggregate command. The VM test still passes with the 0600 probe output (IN-03 change). |
| 5 | On the real server the wrapper runs any CLI as the service user against the state dir and config, shares the run lock, leaves no root-owned files; hand-started `systemctl start vicmap-database` completes with journal output and `last-run.json`, reading the inbox with the new scoped credential | VERIFIED (operator-attested live evidence) | `12-LIVE-VERIFICATION.md` section 5, 8 of 8 rows PASS (operator paste, 2026-12-11), and the operator re-confirmed the live-server evidence in `12-UAT.md` (35/35 pass, 9 human checkpoints, 0 issues). The review fixes do not touch `operator-wrapper.nix` or the lock/stand-down code (`scheduled.py`); the shared-lock and no-root-owned-files proofs remain in the passing `vm` check. The live run predates the review fixes by design; the changed Nix code is eval-time assertions, a calendar-check addition and a probe-only file mode, none of which alters the runtime unit that was exercised live (the unit text is unchanged apart from the `scheduleCheck` build-time derivation). |

**Score:** 5/5 truths verified (0 present-but-behavior-unverified)

### Plan 12-01 must-haves (Python side, D-230/D-231/D-232)

| Truth | Status | Evidence |
| ----- | ------ | -------- |
| D-230: `.batch.lock` stand-down leaves `last-run.json`/`standing.json` as found | VERIFIED | `python -m unittest tests.test_scheduled_state tests.test_run_scheduled tests.test_report_modes tests.test_scheduled`: Ran 266 tests, OK (this run). Orchestrator regression gate: full suite 2637 tests OK. VM asserts digest equality. |
| D-232: report files and `standing.json` 0640, `last-run.json` 0644 | VERIFIED | VM asserts `644`/`640` (`vm-test.nix` lines 306-307); `scheduled_state.py` change is docstring only. |
| D-231/D-229, D-200 amendment, todos completed | VERIFIED | Unchanged since the earlier verification; no diff in those files. |

### Required Artifacts

| Artifact | Status | Details |
| -------- | ------ | ------- |
| `nix/module.nix` | VERIFIED | Substantive; wired from `flake.nix` `nixosModules.default`; consumed by every check and both VM tests |
| `nix/operator-wrapper.nix` | VERIFIED | Unchanged; `operator-wrapper` check and VM pass |
| `nix/secrets.nix` | VERIFIED | Unchanged; shared by module, dev shell and checks |
| `nix/checks.nix` | VERIFIED | 12 checks wired through `flake.nix`; Linux only; strengthened by the review fixes |
| `nix/vm-test.nix`, `nix/vm-probe.py`, `nix/opnix-stub.nix` | VERIFIED | `vm` and `vm-opnix` built exit 0 at HEAD |
| `12-LIVE-VERIFICATION.md`, `12-UAT.md` | VERIFIED | 8/8 live rows PASS; UAT 35 passed, 0 issues |

### Key Link Verification

| From | To | Via | Status |
| ---- | -- | --- | ------ |
| `flake.nix` | `nix/module.nix` | `nixosModules.default` | WIRED |
| `flake.nix` | `nix/checks.nix` | `checks` (Linux) | WIRED |
| unit `ExecStart` | `vicmap-run-scheduled --config /var/lib/vicmap-database/vicmap.toml` | symlink path, not store target | WIRED |
| tmpfiles `L+` | rendered store TOML | `systemd.tmpfiles.settings."10-vicmap-database"` | WIRED |
| module `secretMap` | `scheduled.py` required env names | `opnix-contract` oracle | WIRED |
| module sandbox | wrapper `-p` args | `toRunArgs cfg.sandbox`; VM identity probe equality | WIRED |
| `scheduler.randomizedDelaySec` | `scheduleCheck` build-time validation | new `systemd-analyze timespan` line (WR-02) | WIRED |

### Data-Flow Trace (Level 4)

| Artifact | Data | Source | Real data | Status |
| -------- | ---- | ------ | --------- | ------ |
| rendered `vicmap.toml` | `settings` | `builtins.fromTOML ../vicmap.toml` plus overrides, read by the real loaders in `toml-loaders` | Yes | FLOWING |
| unit secrets | five env names | `EnvironmentFile` or `LoadCredential` plus `vicmap-with-secrets`; hashes equal across unit and wrapper in VM | Yes | FLOWING |

### Behavioral Spot-Checks

| Behavior | Command | Result | Status |
| -------- | ------- | ------ | ------ |
| 10 offline checks | `nix build --no-link -L .#checks.x86_64-linux.<name>` | all exit 0 | PASS |
| VM tests | `nix build --no-link -L .#checks.x86_64-linux.vm` and `.vm-opnix` | both exit 0 (about 98s test scripts) | PASS |
| Python side of D-230/D-232 | `python -m unittest tests.test_scheduled_state tests.test_run_scheduled tests.test_report_modes tests.test_scheduled` | 266 tests OK | PASS |
| Full suite | `python -m unittest discover -s tests -t .` | 2637 tests OK (orchestrator-measured, not re-run) | PASS (cited) |

No `nix develop path:.` or `path:.` evaluation was used.

### Probe Execution

No `probe-*.sh` scripts are declared or present for this phase. SKIPPED.

### Requirements Coverage

PLAN frontmatter `requirements:` union (12-01..12-06) is exactly PKG-03, RUN-05, MOD-01, MOD-02, MOD-03, MOD-04, MOD-05, MOD-07, CRED-01; each is marked `[x]` and "Phase 12 / Complete" in REQUIREMENTS.md. No orphans: MOD-06 and CRED-02 map to Phase 13 and are not claimed here.

| Requirement | Source Plans | Status | Evidence |
| ----------- | ------------ | ------ | -------- |
| PKG-03 | 12-02, 12-04 | SATISFIED | Truth 4: the 12 checks (`toml-loaders`, `calendar`, `planted-secret`, `smoke-env-i`, module eval) pass at HEAD |
| RUN-05 | 12-01, 12-04, 12-05, 12-06 | SATISFIED | Truth 5: `operator-wrapper` check, VM shared-lock and no-root-owned-files proofs, live 8/8 |
| MOD-01 | 12-01, 12-02, 12-03, 12-06 | SATISFIED | Truth 1 |
| MOD-02 | 12-01, 12-02, 12-03, 12-05, 12-06 | SATISFIED | Truth 1 (WR-03/WR-04 tighten the drop-folder assertions) |
| MOD-03 | 12-02 | SATISFIED | Truth 2 |
| MOD-04 | 12-03, 12-04 | SATISFIED | Truth 2 (WR-01/WR-05 close the earlier name-pattern gap) |
| MOD-05 | 12-03, 12-05, 12-06 | SATISFIED | Truth 1 |
| MOD-07 | 12-02, 12-05 | SATISFIED | Truth 4: `vm` and `vm-opnix` pass at HEAD |
| CRED-01 | 12-02, 12-04, 12-05, 12-06 | SATISFIED | Truth 3 |

### Anti-Patterns Found

grep for `TBD|FIXME|XXX|TODO|HACK` over `nix/`, `flake.nix`, `run_scheduled.py`, `vicmap_acquire/scheduled*.py`, `vicmap_acquire/report.py`: no matches. No stubs; the checks keep their negative controls (planted-secret mutant, calendar nonsense/empty/`abc` rejected, argv positive control).

Code review: 9 findings (WR-01..WR-05, IN-01..IN-04), all `fixed` in `12-REVIEW-DISPOSITION.md` (open: 0). Each fix is present in the diff above.

### Human Verification Required

None outstanding. The live-server evidence (SC5) and all nine human checkpoints are recorded in `12-LIVE-VERIFICATION.md` and `12-UAT.md` (35 passed, 0 issues, 0 pending).

### Evidence limits (stated so nothing is over-claimed)

- **SC5 is attested, not reproduced.** This verifier has no access to the server, opnix token or tenant. The live run predates the review fixes; the argument that they do not alter it is the diff reading above, not a new live run.
- **`nix flake check` aggregate** was not re-run this time; the 12 checks it comprises were each built at HEAD with exit 0.
- **SC5-8 scope.** Proves only that the deployed client ID differs from the old tenant-wide credential. Exchange RBAC scoping (202/403 acceptance) is CRED-02, owned by Phase 13.
- **`restartIfChanged=false`** is verified as the emitted `X-RestartIfChanged=false`/`X-StopIfChanged=false` lines, not by a live `switch-to-configuration` against a running cycle.
- The widened denylist remains a name/value pattern, not an exhaustive secret detector; MOD-04 is met for the classes it names and the fixtures above.

### Gaps Summary

No gaps. All five roadmap success criteria and all nine requirement IDs are satisfied at HEAD af4e722. The code-review fixes did not break any must-have: every check and both VM tests rebuild green, the Python-side tests pass, and the earlier WR-01..WR-03 warnings are now closed.

---

_Verified: 2026-12-14_
_Verifier: Claude (gsd-verifier)_
