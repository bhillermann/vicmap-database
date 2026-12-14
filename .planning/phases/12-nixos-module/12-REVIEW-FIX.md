---
phase: 12-nixos-module
fixed_at: 2026-12-14T00:00:00Z
review_path: .planning/phases/12-nixos-module/12-REVIEW.md
iteration: 1
findings_in_scope: 3
fixed: 3
skipped: 0
status: all_fixed
---

# Phase 12: Code Review Fix Report

**Fixed at:** 2026-12-14
**Source review:** .planning/phases/12-nixos-module/12-REVIEW.md
**Iteration:** 1

**Summary:**
- Findings in scope: 3
- Fixed: 3
- Skipped: 0

Fixes were made in an isolated worktree and fast-forwarded onto `main`. Info findings (IN-01 to IN-04) were out of scope.

## Fixed Issues

### WR-01: The secret-key denylist misses common credential key names

**Files modified:** `nix/module.nix`, `nix/checks.nix`
**Commit:** 7570901
**Applied fix:** Changed `secretKeyPattern` so it also refuses `pwd`, `pw`, `dsn`, `conninfo`, `connection_string`, `bearer`, a bare `key` name, credential-prefixed keys (`access|signing|encryption|auth|license|shared|ssh|master|app|account|storage` followed by `key`), `cert` and `sas`. `pw`, `cert` and `sas` only count as whole `_`/`-` separated segments, and a bare `key` only counts as the whole name or after one of those prefixes. This differs from the review's suggested pattern, which would have refused `primary_key` and any key containing `cert`, such as `sslrootcert`. Added a second assertion that refuses any string leaf of `settings` shaped like `scheme://user:password@host`. It reports the dotted path only, never the value. Added planted fixtures for `database.pwd`, `database.dsn`, `database.conninfo` and a URL credential value, plus an accepted fixture for `primary_key`, `sslrootcert` and a credential-free URL.

**False-positive check.** Keys checked against the new pattern, all unrefused:
- All 54 key names in `vicmap.toml`, at every depth, including `allowed_senders`, `allowed_order_ids`, `trusted_authserv_ids`, `index_columns`, `keep_superseded`, `publish_schema` and `staging_schema`.
- Every quoted lowercase identifier in `vicmap_acquire/config.py`, 43 names.
- The keys the `checks.nix` fixtures set (`scheduled.keep_superseded`, `download.allowed_hosts`, `operator_zips.drop_dir`).
- Probes: `primary_key`, `sslrootcert`, `keys`, `monkey`, `pwned`, `pwr` and `mailbox` are accepted.
- Every string value in `vicmap.toml` was checked against the URL-credential pattern, with no hits. The S3 URL prefixes and the sender email do not match.

`passport` is refused because it contains `pass`. That was already true of the old pattern.

**Verification:** `nix-instantiate --parse` on both files. `nix eval git+file://<worktree>#checks.x86_64-linux.module-assertions.PROBLEMS` returned `""`, so every expectation passes. I reverted `module.nix` temporarily and re-evaluated. The four new planted fixtures then failed, so they exercise the fix.

### WR-02: `scheduler.randomizedDelaySec` is not validated, although the module claims the schedule options are

**Files modified:** `nix/module.nix`, `nix/checks.nix`
**Commit:** 2b81c8a
**Applied fix:** `scheduleCheck` now runs `systemd-analyze timespan` on `randomizedDelaySec` and adds its `Original` line to `$out`. The `calendar` check gets a `delayFixture` (`30min`) whose output must contain `30min`, and a negative control that `timespan abc` exits non-zero.

**Verification:** both files parse, and `checks.x86_64-linux.calendar.drvPath` evaluates. I did not build the check derivations, because that would substitute a large closure (systemd). I confirmed the parser behaviour with the local `systemd-analyze` instead. `abc` and the empty string exit 1, `0`, `30min` and `5min` exit 0, and `30min` prints `Original: 30min`. The review's example `"1 hr 30"` is accepted by systemd (a bare `30` is read as seconds), so only values such as `abc` and the empty string are newly rejected. An empty `randomizedDelaySec` now fails the build, where before it was passed through.

### WR-03: The `dropDir` assertions miss paths the sandbox cannot serve and paths that collide with state files

**Files modified:** `nix/module.nix`, `nix/checks.nix`
**Commit:** cbf5a71
**Applied fix:** Extended `hiddenFromService` with `/tmp`, `/var/tmp`, `/proc`, `/sys`, `/dev` and `/nix` and updated its message. Added a `stateFiles` list and a new assertion that refuses a `dropDir` equal to or inside `vicmap.toml`, `last-run.json`, `standing.json` or `.scheduled.lock` under the state directory. The names were confirmed in the source: `LAST_RUN_FILE_NAME` and `STANDING_FILE_NAME` in `vicmap_acquire/scheduled_state.py`, `SCHEDULED_LOCK_FILE_NAME` in `vicmap_acquire/scheduled.py`, and `vicmap.toml` from the module's own `configPath`. `.batch.lock` lives under `runs/`, which `pipelineDirs` already covers. Added the new `refusedDrop` entries to `module-assertions`, plus accepted fixtures for `/srv/nixos-drop` (prefix-lookalike of `/nix`) and `/var/lib/vicmap-database/drop`.

**Verification:** parse checks, and `module-assertions.PROBLEMS` evaluated to `""` after the change.

## Verification environment

All evaluation ran in the isolated worktree at `.claude/worktrees/rf-12-*`, which was removed afterwards. The evaluations used `git+file://` flake references, never `path:.`. No VM tests and no check derivations were built. The `calendar` derivation (WR-02) and the `module-assertions` derivation were evaluated but not built. The `module-assertions` data was verified through its `PROBLEMS` attribute, which is the exact string its build step tests. The `calendar` build-time greps for `30min` and the `abc` negative control have not been run as a build.

## Skipped Issues

None.

---

_Fixed: 2026-12-14_
_Fixer: Claude (gsd-code-fixer)_
_Iteration: 1_
