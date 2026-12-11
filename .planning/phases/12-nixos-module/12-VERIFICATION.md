---
phase: 12-nixos-module
verified: 2026-12-11T14:30:00Z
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
covered_digest: "v4:sha256:f2de606346814baac694e3fdbbeed8d43b2322a7ae0c6eea1504bb2cefa8bb77"
behavior_unverified: 0
overrides_applied: 0
re_verification: false
---

# Phase 12: NixOS Module Verification Report

**Phase Goal:** The operator can add this repo as a flake input, enable `services.vicmap-database`, and get a hardened systemd timer that runs the scheduled run as a dedicated service user, with secrets kept out of the Nix store, proven by offline checks and a VM test.
**Verified:** 2026-12-11
**Status:** passed
**Re-verification:** No, initial verification
**HEAD:** 35a9ad0 (working tree clean)

## Goal Achievement

### Observable Truths (ROADMAP success criteria)

| #   | Truth | Status | Evidence |
| --- | ----- | ------ | -------- |
| 1 | Enabling the module with a raw `scheduler.onCalendar` yields a timer (`Persistent` configurable) and a hardened `Type=oneshot` unit with explicit `TimeoutStartSec`, `restartIfChanged = false`, ordering after network-online, secrets and optionally Tailscale, unthrottled journal. Runs as static `vicmap-database` (or `scheduler.user`), state under `/var/lib/vicmap-database` incl. an operator-writable drop folder | VERIFIED | `nix/module.nix` lines 578-604: `Type=oneshot`, `TimeoutStartSec = cfg.scheduler.timeout` (4h), `restartIfChanged=false`, `stopIfChanged=false`, `after`/`wants = ordering` (network-online, opnix-secrets, postgresql.target, tailscaled), `LogRateLimitIntervalSec = 0`, timer `OnCalendar`/`Persistent`/`Unit`. Static user via `users.users` (no DynamicUser), tmpfiles `d 0750` state, `d 2770` drop. Checks `module-eval` (persistent=false, custom OnCalendar, timeout, user override, outside drop, ordering fixtures) and `unit-verify` (systemd-analyze verify plus security score 3.0 OK, pinned lines, forbidden MDWE/SystemCallFilter/DynamicUser) built exit 0. VM test reads back from the booted PID 1: `Type=oneshot`, `User/Group`, `UMask=0027`, `ProtectSystem=strict`, `TimeoutStartUSec=4h`, `LogRateLimitIntervalUSec=0`, After/Wants network-online and postgresql.target, timer `Persistent=yes` and `*-*-* 02:00:00`, `X-RestartIfChanged=false`, state `vicmap-database:vicmap-database:750`, drop `2770`. |
| 2 | Overriding one `settings` key keeps every other default. Rendered TOML immutable in the store, reached via the `/var/lib/vicmap-database/vicmap.toml` symlink so relative dirs resolve under the state dir, pinned by regression test. Eval rejects a secret-looking `settings` key and an `environmentFile` that is a store path | VERIFIED | `module.nix` 316-319: `mapAttrsRecursive (_: mkDefault) repositoryDefaults` (leaf-level defaults from the repo's own `vicmap.toml`); `configFile = tomlFormat.generate`; tmpfiles `L+` to store file (559-560). Check `settings-merge` (one-key override, whole-list replace, same-value adjacency) exit 0. Check `toml-loaders` runs the real loaders under `env -i`, asserts `output_dir == <symlink dir>/artifacts` and not under `/nix/store`, for default and override (nix log shows `/build/tmp.../artifacts`). VM: `readlink` target under `/nix/store/`, `systemd-tmpfiles --create` idempotent. `module-assertions` check refuses `database.password`, `mailbox.client_secret`, `tenant_id`, `mailbox.apiKey` (message names key, never the planted value), and store-path, relative and dash-prefixed `environmentFile`. Caveat: see WR-01 below (denylist is a name pattern, not exhaustive). |
| 3 | Secrets from `environmentFile` by default, or opnix files via `LoadCredential=` when `opnix.enable`, under the same env var names. Unit is not in opnix's restart-on-change list; a planted secret value never appears in closure, rendered config or argv | VERIFIED | `module.nix` 78-114 (`vicmap-with-secrets` exports the five names from `$CREDENTIALS_DIRECTORY`), 497-501 (`LoadCredential` keyed by credential ID), 391-403 (assertions: not in `systemdIntegration.services`, not in any `secrets.<n>.services`, list or attrset form, with or without `.service`). Env names from one shared `nix/secrets.nix` (also feeds dev shell). `opnix-contract` check evaluates against the real opnix module (locked in flake.lock), pins `LoadCredential`, ordering, reference override keeping the other four, and an env-name oracle against `scheduled.py`. `planted-secret` output: P1 pass, P2 pass, mutant M fails (negative control proves the scan can fail). VM `vm` and `vm-opnix`: five random values written at runtime, fixed-string scan over unit text, `/etc/systemd/system`, tmpfiles, state, `systemctl show`, boot journal and every `/proc/*/cmdline` while a hand run is alive, with positive controls (a planted argv is seen); opnix edges to our unit asserted absent; empty and missing credential fail closed (`preflight_failed`/`secrets_missing`, or ExecMainStatus 243). |
| 4 | `nix flake check` passes offline (module eval, rendered TOML validated by real loaders, `systemd-analyze calendar`, planted-secret grep, `env -i` smoke of a packaged CLI). A NixOS VM test boots the module, starts the timer and the unit, and proves service user, state layout and hardening | VERIFIED | Re-run by this verifier at HEAD: `nix flake check` exit 0 ("all checks passed!"); each of the 12 `.#checks.x86_64-linux.*` built exit 0 (calendar, module-assertions, module-eval, operator-wrapper, opnix-contract, planted-secret, settings-merge, smoke-env-i, toml-loaders, unit-verify, vm, vm-opnix). `smoke-env-i` output: `ogrinfo GDAL 3.13.2, proj.db and grid present, 5 imports ok`. `calendar` includes negative controls (`nonsense`, empty, `four hours` all rejected by systemd). VM log: gating probe `{ogrinfo, psycopg, pyogrio, pyproj: ok}` under the unmodified sandbox (real GDAL, PROJ with the vendored grid, psycopg against a local PostgreSQL); identity probe through unit and wrapper agree field by field (uid/gid, umask, `NoNewPrivs=1`, `CapBnd/Eff/Prm` zero, `Seccomp=2`, `/etc` read-only, state writable, `/home` unlistable). |
| 5 | On the real server the wrapper runs any CLI as the service user against the state dir and config, shares the run lock, leaves no root-owned files. Hand-started `systemctl start vicmap-database` completes with journal output and `last-run.json`, reading the inbox with the new scoped credential | VERIFIED (operator-attested live evidence; see note) | `12-LIVE-VERIFICATION.md` section 5, 8 of 8 rows PASS, filled from the operator's paste on 2026-12-11: `Result=success`, `ExecMainStatus=0`, one `run_finished` line (`completed_with_standing_actions`, `failure_codes` empty), `last-run.json` owner `vicmap-database` mode 644, read without sudo, `show-audit`/`prune-artifacts` exit 0, `--conf` refusal exit 2, no root-owned files, nine seeded drop zips consumed (`drop/` empty after), 22 orders downloaded, wall time 26m04s. Wrapper code confirmed: `nix/operator-wrapper.nix` (root-only, refuses the whole `--c..--config` prefix family, `systemd-run --wait --pipe/--pty`, sandbox rendered from the same attrset as the unit). Shared-lock proof in VM: a hand run holds `runs/.batch.lock`, the timer unit stands down with `skipped_lock_held` and `last-run.json`/`standing.json` digests unchanged; `find state -user root ! -type l` empty. This verifier cannot reproduce the live server run; it is carried as attested evidence (below). |

**Score:** 5/5 truths verified (0 present-but-behavior-unverified)

### Plan 12-01 must-haves (Python side, D-230/D-231/D-232)

| Truth | Status | Evidence |
| ----- | ------ | -------- |
| D-230: `.batch.lock` start-up stand-down leaves `last-run.json`/`standing.json` as found, one `run_finished` line | VERIFIED | `scheduled.py` `_STOOD_DOWN` singleton, `write_state=False` on that path (1451-1452, 1478-1479, 1551); 266 tests across `test_scheduled_state`, `test_run_scheduled`, `test_report_modes`, `test_scheduled` re-run: OK. VM asserts digest equality end to end. |
| D-232: report files and `standing.json` 0640, `last-run.json` 0644 | VERIFIED | `STANDING_MODE = 0o640`, `REPORT_FILE_MODE = 0o640`, `LAST_RUN_MODE = 0o644`; VM asserts `644`/`640` and no non-0640 report files. |
| D-231/D-229: re-publish evidence recorded, `batch_plan.py` unchanged | VERIFIED | Todo under `.planning/todos/completed/` holds the three FN31CO fingerprints; `git log` shows `batch_plan.py` last touched in Phase 9. |
| D-200 amended, both todos completed with Resolution | VERIFIED | 11-CONTEXT D-200 carries the D-230 amendment; both todos in `completed/` with one `## Resolution` each. |

### Required Artifacts

| Artifact | Expected | Status | Details |
| -------- | -------- | ------ | ------- |
| `nix/module.nix` (620 lines) | the module | VERIFIED | Substantive, wired from `flake.nix` `nixosModules.default` (fixed `key`), consumed by every check and both VM tests |
| `nix/operator-wrapper.nix` | RUN-05 wrapper | VERIFIED | Wired via `environment.systemPackages` and `wrapperArgs`; exercised by `operator-wrapper` check (recording `systemd-run`) and VM |
| `nix/secrets.nix` | one secret map | VERIFIED | Imported by `module.nix`, `flake.nix` dev shell and `checks.nix` |
| `nix/checks.nix` (1120 lines) | 11 offline checks | VERIFIED | Wired through `flake.nix` `checks`, Linux only |
| `nix/vm-test.nix`, `nix/vm-probe.py`, `nix/opnix-stub.nix` | `vm`, `vm-opnix` | VERIFIED | Both VM runs built exit 0 |
| `12-LIVE-VERIFICATION.md` | SC5 evidence | VERIFIED | 8/8 PASS rows, no gaps recorded |

### Key Link Verification

| From | To | Via | Status |
| ---- | -- | --- | ------ |
| `flake.nix` | `nix/module.nix` | `flake.nixosModules.default` imports `(import ./nix/module.nix { inherit self; })` | WIRED |
| `flake.nix` | `nix/checks.nix` | `checks = optionalAttrs isLinux (import ./nix/checks.nix {...})` | WIRED |
| unit `ExecStart` | `vicmap-run-scheduled --config /var/lib/vicmap-database/vicmap.toml` | symlink path, never the store target (D-213) | WIRED |
| tmpfiles `L+` | `cfg.configFile` store file | `systemd.tmpfiles.settings."10-vicmap-database"` | WIRED |
| `module.nix` secretMap | `scheduled.py` required env names | `opnix-contract` oracle | WIRED |
| `module.nix` sandbox | wrapper `-p` args | `toRunArgs cfg.sandbox` into `wrapperArgs`; VM identity probe equality | WIRED |
| module | `services.onepassword-secrets.secrets` | `lib.optionalAttrs hasOpnix` (module never imports opnix) | WIRED |

### Data-Flow Trace (Level 4)

| Artifact | Data | Source | Real data | Status |
| -------- | ---- | ------ | --------- | ------ |
| rendered `vicmap.toml` | `settings` | `builtins.fromTOML ../vicmap.toml` plus overrides, rendered by `pkgs.formats.toml`, read by the real loaders in `toml-loaders` | Yes | FLOWING |
| unit secrets | five env names | `EnvironmentFile` or `LoadCredential` plus `vicmap-with-secrets`, hashes equal across unit and wrapper in VM | Yes | FLOWING |

### Behavioral Spot-Checks

| Behavior | Command | Result | Status |
| -------- | ------- | ------ | ------ |
| `nix flake check` offline | `nix flake check` | exit 0, "all checks passed!" | PASS |
| all 12 checks | `nix build --no-link .#checks.x86_64-linux.<name>` for each | all exit 0 | PASS |
| Python side of D-230/D-232 | `python -m unittest tests.test_scheduled_state tests.test_run_scheduled tests.test_report_modes tests.test_scheduled` | Ran 266 tests, OK | PASS |
| Full suite | `python -m unittest discover -s tests -t .` | 2637 tests OK (orchestrator-measured, not re-run) | PASS (cited) |

The flake was evaluated only through `.#...` and `nix flake check`; no `path:.` was used.

### Probe Execution

No `probe-*.sh` scripts are declared or present for this phase. SKIPPED.

### Requirements Coverage

All nine IDs in the ROADMAP Phase 12 requirement list appear in at least one plan's `requirements:` frontmatter and in REQUIREMENTS.md (marked Complete, traceability table maps each to Phase 12). No orphans: MOD-06 and CRED-02 are mapped to Phase 13 and are not claimed here.

| Requirement | Source Plans | Status | Evidence |
| ----------- | ------------ | ------ | -------- |
| PKG-03 | 12-02, 12-04 | SATISFIED | Truth 4: flake check, `toml-loaders`, `calendar`, `planted-secret`, `smoke-env-i` |
| RUN-05 | 12-01, 12-04, 12-05, 12-06 | SATISFIED | Truth 5: wrapper, shared lock, no root-owned files (VM and live) |
| MOD-01 | 12-01, 12-02, 12-03, 12-06 | SATISFIED | Truth 1: timer with raw OnCalendar, `Persistent` configurable |
| MOD-02 | 12-01, 12-02, 12-03, 12-05, 12-06 | SATISFIED | Truth 1: static user, `scheduler.user`, state and drop folder |
| MOD-03 | 12-02 | SATISFIED | Truth 2: settings merge, `L+` symlink, `toml-loaders` regression |
| MOD-04 | 12-03, 12-04 | SATISFIED (see WR-01) | Truth 2: assertions for secret-looking keys and store-path `environmentFile` |
| MOD-05 | 12-03, 12-05, 12-06 | SATISFIED | Truth 1: hardened oneshot, timeout, `restartIfChanged=false`, ordering, journal |
| MOD-07 | 12-02, 12-05 | SATISFIED | Truth 4: VM boots the module, starts timer and unit, proves user, layout, hardening |
| CRED-01 | 12-02, 12-04, 12-05, 12-06 | SATISFIED | Truth 3: `environmentFile` default, opnix `LoadCredential`, not in opnix restart lists |

### Anti-Patterns Found

No `TBD`, `FIXME`, `XXX`, `TODO` or `HACK` in any phase-modified file (grep over `nix/`, `flake.nix`, `scheduled*.py`, `report.py`, `run_scheduled.py`). No stubs found; the checks carry negative controls (planted-secret mutant M, calendar nonsense, argv positive control).

### Warnings (non-blocking)

Open code-review findings from `12-REVIEW.md` (0 critical, all 7 dispositions still `open` in `12-REVIEW-DISPOSITION.md`). None falsifies a must-have, but the first three are relevant to the claims above and should be triaged:

| # | Finding | Why it matters | Severity |
| - | ------- | -------------- | -------- |
| WR-01 | The secret-key denylist is a name pattern (`pass(word\|wd)?`, `secret`, `token`, `credential`, `api[_-]?key`, `private[_-]?key`, `auth[_-]?id`, `client[_-]?id`, `tenant`). It misses `pwd`, bare `key`, `dsn`, `conninfo`, `connection_string`, `bearer`, `cert`. MOD-04 and SC2 are met for the keys it names, but a value under a missed key would reach the world-readable store. | MOD-04 hardening gap | WARNING |
| WR-02 | `scheduler.randomizedDelaySec` is not validated by `scheduleCheck`, although the option description says the schedule options are. | Silent loss of timer jitter on a bad value | WARNING |
| WR-03 | `dropDir` assertions do not refuse `/tmp`, `/var/tmp`, `/proc`, `/sys`, `/dev`, `/nix`, or names colliding with state files (`vicmap.toml`, `last-run.json`, `standing.json`). | Fails loudly at runtime, not at evaluation | WARNING |
| IN-01..IN-04 | Stale `write_standing` docstring, vacuous `Mon` fallback in `calendar` check, unsalted hash in the VM probe output, 0640 now unconditional for report files. | Documentation and check-strength nits | INFO |

### Evidence limits (stated so nothing is over-claimed)

- **SC5 is attested, not reproduced.** The live run is recorded from the operator's pasted output; this verifier has no access to the server, its opnix token or the tenant. The signed-off record is complete and internally consistent (timestamps, exit statuses, counts), so it is accepted as evidence.
- **SC5-8 scope.** It proves only that the deployed client ID (`vicmapDatabaseO365AuthId`, prefix `765632e16fed`) differs from the old tenant-wide `o365_app_credentials` client ID (prefix `716af9f14044`). `vicmap_database_365_credentials` is the new scoped item and is the module default. SC5-3 shows the inbox was read successfully with the deployed credential. It does NOT prove Exchange RBAC scoping (the 202/403 acceptance); that is CRED-02, owned by Phase 13 and not claimed here.
- **Catch-up at activation (A7)** rests on the operator's confirmation, not a pasted `is-active`/journal count.
- **OBS-2 (opnix rotation during a running cycle)** was observed only after the run ended on real hardware (PARTIAL). It is not an SC5 row. The contract itself (no edge from opnix to the unit, credentials copied at start) is proven in the VM.
- **`restartIfChanged=false`** is verified as the emitted `X-RestartIfChanged=false`/`X-StopIfChanged=false` lines (offline and in the booted VM); no test performs a `switch-to-configuration` against a running cycle. This matches what SC1 claims (the setting), and relies on NixOS's documented semantics for the behaviour.

### Human Verification Required

None outstanding for the phase goal. (The live-server evidence was already produced by the operator.)

### Gaps Summary

No gaps. All five roadmap success criteria and all nine requirement IDs are accounted for, the 12 offline/VM checks and `nix flake check` pass at HEAD, the Python-side D-230/D-232 changes are covered by passing tests, and the live SC5 record shows 8/8 PASS. The open review warnings (WR-01..WR-03) are hardening follow-ups to triage, not blockers.

---

_Verified: 2026-12-11_
_Verifier: Claude (gsd-verifier)_
