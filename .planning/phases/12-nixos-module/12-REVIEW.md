---
phase: 12-nixos-module
reviewed: 2026-12-11T00:00:00Z
depth: standard
files_reviewed: 16
files_reviewed_list:
  - flake.nix
  - nix/checks.nix
  - nix/module.nix
  - nix/operator-wrapper.nix
  - nix/opnix-stub.nix
  - nix/secrets.nix
  - nix/vm-probe.py
  - nix/vm-test.nix
  - run_scheduled.py
  - tests/test_report_modes.py
  - tests/test_run_scheduled.py
  - tests/test_scheduled.py
  - tests/test_scheduled_state.py
  - vicmap_acquire/report.py
  - vicmap_acquire/scheduled.py
  - vicmap_acquire/scheduled_state.py
findings:
  critical: 0
  warning: 3
  info: 4
  total: 7
status: issues_found
---

# Phase 12: Code Review Report

**Reviewed:** 2026-12-11
**Depth:** standard (static reading only; the flake was never evaluated)
**Files Reviewed:** 16
**Status:** issues_found

## Summary

I read the diff since 4502529 for every listed file and traced the security surfaces named in the brief.

- **Wrapper argument handling.** Arguments go to `systemd-run` as an argv array after `--`, never through `sh -c`. The `--c` to `--config` family, with and without `=value`, is refused in every position including after `--`. The `python` arm is covered by the same loop. I found no bypass. Every CLI that takes `--config` uses a plain long option with no short alias and no `fromfile_prefix_chars`.
- **Secret leakage.** The module has no path that reads a secret value at evaluation time. `environmentFile` is refused if it is relative, has string context, or is under the store. The opnix path passes only credential IDs and file paths to `LoadCredential=`. `vicmap-with-secrets` prints nothing. The unit and `systemctl show` carry file paths, not values.
- **Python changes.** The batch-lock stand-down relies on identity with the `_STOOD_DOWN` singleton, and `_execute` only ever returns that constant at that point. `write_state=False` is set only on the success path of `_execute`, so exceptions still take the failed-record route. `fchmod` before the first write means the report files are never visible at the wrong mode.

There are no blockers. The three warnings are robustness gaps in the eval-time guard rails the module claims to provide. The four info items are stale documentation and weak spots in the checks.

## Warnings

### WR-01: The secret-key denylist misses common credential key names

**File:** `nix/module.nix:29-31`
**Issue:** `secretKeyPattern` matches `pass(word|wd)?`, `secret`, `token`, `credential`, `api[_-]?key`, `private[_-]?key`, `auth[_-]?id`, `client[_-]?id` and `tenant`. It does not match `pwd`, `pw`, bare `key`, `dsn`, `conninfo`, `connection_string`, `bearer`, `cert` or `sas`. The check is on key names only, never on values.

`settings` is rendered into a world-readable store file, and MOD-04 exists to stop that. A host that sets `settings.database.pwd = "..."` or `settings.database.dsn = "postgres://u:p@h/db"` passes every assertion and the secret lands in the store. The runtime loaders may later reject the unknown key, but by then the value is already in the store.

**Fix:** Widen the alternation and add a value-side check for URL-embedded credentials.
```nix
secretKeyPattern =
  ".*(pass(word|wd)?|pwd|(^|[_-])pw($|[_-])|secret|token|credential|api[_-]?key|private[_-]?key|(^|[_-])key($|[_-])|auth[_-]?id|client[_-]?id|tenant|dsn|conninfo|connection[_-]?string|bearer|cert).*";
```
Add a second assertion that fails when any string leaf of `settings` matches `^[a-z+]+://[^/@\s]+:[^/@\s]+@`. Report only the dotted path. Add planted fixtures for `pwd` and `dsn` to `module-assertions` in `nix/checks.nix`.

### WR-02: `scheduler.randomizedDelaySec` is not validated, although the module claims the schedule options are

**File:** `nix/module.nix:193-197, 529-541`
**Issue:** `scheduleCheck` runs `systemd-analyze calendar` on `onCalendar` and `systemd-analyze timespan` on `timeout`. `randomizedDelaySec` is a bare `types.str` and is never checked. The `scheduleCheck` description says it validates "the schedule options" so that a bad value "fails the operator's own nixos-rebuild build (D-223)". A value such as `"1 hr 30"` or `"abc"` builds fine. At runtime systemd logs a parse warning and ignores the line, so the timer silently loses its jitter. For a low-traffic maintenance host this is harmless today, but it is an unguarded input that the docs say is guarded.

**Fix:** Add it to the same derivation, and reject `"0"` only if systemd rejects it.
```nix
systemd-analyze timespan ${lib.escapeShellArg cfg.scheduler.randomizedDelaySec} > delay.txt
```
Add a negative fixture to the `calendar` check in `nix/checks.nix` and include the result in `$out`. Alternatively, narrow the option description to "OnCalendar and timeout" and drop the claim.

### WR-03: The `dropDir` assertions miss paths the sandbox cannot serve and paths that collide with state files

**File:** `nix/module.nix:49-58, 364-371, 484-489`
**Issue:** Three cases pass `dropIsClean` and every later assertion and then fail at runtime or misbehave.

1. `dropDir` under `/tmp` or `/var/tmp`. The sandbox sets `PrivateTmp=true`, so the unit sees an empty private tmp. `ReadWritePaths=/tmp/x` then fails namespace setup at start (exit 226/NAMESPACE) on every cycle. The `hiddenFromService` list covers `/home`, `/root` and `/run/user` but not these.
2. `dropDir` inside `/proc`, `/sys`, `/dev` or `/nix`. These are read-only or private under the sandbox.
3. `dropDir` equal to a file the state directory already owns, for example `${stateDir}/vicmap.toml`, `last-run.json`, `standing.json` or `.scheduled.lock`. These paths are not in `pipelineDirs`, so the assertion passes. tmpfiles then has a `d` rule and the `L+` rule on the same path, so one is dropped with a duplicate-line error.

The failure is loud at runtime, but the module's stated design is to refuse unusable `dropDir` values at evaluation.

**Fix:** Extend `hiddenFromService` with `"/tmp" "/var/tmp" "/proc" "/sys" "/dev" "/nix"`, and update the message and the `refusedDrop` list in `nix/checks.nix`. Add `"${stateDir}/vicmap.toml"` and the three state-file names to the refused set, or require `dropDir` inside the state directory to be a direct child other than the known filenames.

## Info

### IN-01: `write_standing` docstring still says mode 0600

**File:** `vicmap_acquire/scheduled_state.py:471`
**Issue:** `STANDING_MODE` changed to `0o640` (line 344, with a correct comment). The `write_standing` docstring still reads "(mode 0600)". Tests and the comment say 0640, so the docstring now contradicts the constant it documents.
**Fix:** Change the docstring to `(mode STANDING_MODE, 0640)`.

### IN-02: The `calendar` check's weekday assertion is vacuous

**File:** `nix/checks.nix:1113`
**Issue:** `grep -q "Mon..Fri" "$CUSTOM_CHECK" || grep -q "Mon" "$CUSTOM_CHECK" || fail ...`. The second alternative matches whenever the first does, and it also matches "Mon" in any normalized form. The `Mon..Fri` pin therefore adds nothing.
**Fix:** Assert the exact normalized line, for example `grep -qx "  Normalized form: Mon..Fri *-*-* 03:30:00" "$CUSTOM_CHECK"`, and keep a single alternative.

### IN-03: The VM probe records unsalted SHA-256 of live secrets in a group-readable file

**File:** `nix/vm-probe.py:129-136, 165`
**Issue:** `identity` mode writes `sha256(value)` of all five secrets to `--out`. In the VM tests the values are 24 random bytes, so this is safe. The script ships in the repository and runs through the wrapper as the service user under `UMask=0027`. If someone ran it against a production host, the output would be a group-readable file in the state directory holding offline-checkable hashes of low-entropy values (tenant ID, client ID, loader role name). `check_psycopg` also connects with no `connect_timeout`, so a firewalled loopback would hang the probe unit until `TimeoutStartSec`.
**Fix:** State in the module docstring that the probe is for the VM test only. Write the output with mode 0600, or truncate the hash to a few bytes. Add `connect_timeout=10` to the conninfo string.

### IN-04: Report and standing files are now 0640 for every caller, not just the service

**File:** `vicmap_acquire/report.py:30, 365, 903, 1287`; `vicmap_acquire/scheduled_state.py:344`
**Issue:** `fchmod(0o640)` is unconditional, so a developer or a hand run under `umask 077` gets group-readable report files where mkstemp's 0600 used to apply. The D-232 comment justifies this for the service group, and the contents are closed-vocabulary, so this is a documented trade-off rather than a bug. It is not stated in the module docs or in `run_scheduled.py`, so someone running outside the module with a primary group shared with other users would see a silent widening.
**Fix:** Either accept it as is, or make the mode a parameter that only the module sets. A one-line note in `run_scheduled.py` would suffice.

---

_Reviewed: 2026-12-11_
_Reviewer: Claude (gsd-code-reviewer)_
_Depth: standard_
