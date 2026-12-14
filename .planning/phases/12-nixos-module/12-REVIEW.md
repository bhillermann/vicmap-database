---
phase: 12-nixos-module
reviewed: 2026-12-14T00:00:00Z
depth: standard
files_reviewed: 5
files_reviewed_list:
  - nix/checks.nix
  - nix/module.nix
  - nix/vm-probe.py
  - vicmap_acquire/report.py
  - vicmap_acquire/scheduled_state.py
findings:
  critical: 0
  warning: 2
  info: 4
  total: 6
status: issues_found
---

# Phase 12: Code Review Report

**Reviewed:** 2026-12-14
**Depth:** standard (incremental re-review; regexes measured with `nix-instantiate --eval`, no check derivation built)
**Files Reviewed:** 5
**Status:** issues_found

## Summary

This is an incremental re-review of `nix/module.nix` and `nix/checks.nix` after fix commits 7570901 (WR-01), 2b81c8a (WR-02) and cbf5a71 (WR-03). I re-read both files in full and measured the new regexes against probe inputs with `nix-instantiate --eval`.

**The three fixes are sound.**

- **WR-01, key denylist.** Probed names behave as the fix report claims. `pwd`, `pw`, `db_pw`, bare `key`, `ssh_keyfile`, `appkey`, `ssl_cert` and `client_cert` are refused. `keys`, `dbpw`, `primary_key` and `sslrootcert` are accepted. The `^` and `$` anchors inside the alternation work under Nix's regex engine. Values never appear in assertion messages; only dotted paths do.
- **WR-02, `randomizedDelaySec`.** The `timespan` call is wired into the `scheduleCheck` derivation and its `Original` line reaches `$out`. In the `calendar` check the `30min` grep can only match the delay line, because the `4h` timeout line cannot contain it, so it is not vacuous. `runCommand` runs under `set -e`, so a failing `systemd-analyze` fails the build.
- **WR-03, `dropDir` assertions.** Prefix matching goes through `within`, which splits on `/`. `/tmpfoo`, `/srv/nixos-drop` and `/var/lib/vicmap-database/vicmap.toml.bak` are correctly not matched. The `hiddenFromService` entries and the state-file names match `scheduled_state.py` and `scheduled.py`. A `dropDir` equal to the state dir is caught earlier, so a duplicate tmpfiles key never reaches evaluation.

**Findings.**
- **Newly found:** WR-04 and WR-05, both gaps in the new guard rails.
- **Carried forward unchanged:** IN-01 (`scheduled_state.py`), IN-02 (`nix/checks.nix`, re-evaluated and still valid, line moved from 1113 to 1138), IN-03 (`nix/vm-probe.py`) and IN-04 (`report.py`, `scheduled_state.py`). I re-read the cited source for each and all still hold.
- **Not re-reported:** WR-01 to WR-03 (fixed).

## Warnings

### WR-04: `dropDir` is not checked for whitespace or `%`, which systemd treats as separators and specifiers

**File:** `nix/module.nix:76-81, 541-543`
**Issue:** `dropIsClean` accepts any absolute path whose components are non-empty and not `.` or `..`. A `dropDir` containing a space, for example `/srv/vicmap drop`, is rendered unquoted as `ReadWritePaths=/srv/vicmap drop` in the unit and as `-p ReadWritePaths=...` in the operator wrapper. systemd splits that value on whitespace into `/srv/vicmap` and `drop`. A missing `ReadWritePaths` entry without a `-` prefix fails namespace setup (exit 226/NAMESPACE) on every cycle, and the real drop folder is never writable. A `%` in the path is read as a unit specifier (for example `%h`, or `%` followed by an unknown character) and either mangles the path or fails the unit load.

The module's stated design is to refuse unusable `dropDir` values at evaluation, as WR-03 did for `/tmp` and the like. This is the same class of gap, and the shipped assertions pass these values.

**Fix:** Refuse any character systemd would reinterpret in a path, and add planted fixtures to `refusedDrop` in `nix/checks.nix`.
```nix
dropIsClean =
  dropIsAbsolute
  && builtins.match "[A-Za-z0-9._/+@=,-]+" cfg.dropDir != null  # no space, %, ", ', \, $
  && builtins.all (part: part != "" && part != "." && part != "..") (builtins.tail dropParts);
```
Update the `dropIsClean` message to say that only those characters are accepted. Add `"/srv/my drop"` and `"/srv/100%/drop"` to the `refusedDrop` list. Alternatively, quote the value in `ReadWritePaths` and escape `%` as `%%`, but that must be done identically in the unit and in `toRunArgs`.

### WR-05: The URL-credential assertion misses password-only userinfo and false-positives on a `?` or `#` after the port

**File:** `nix/module.nix:60`
**Issue:** `urlCredentialPattern` is `[a-zA-Z][a-zA-Z0-9+.-]*://[^/@[:space:]]+:[^/@[:space:]]+@.*`. I measured it with `nix-instantiate --eval`.

- **Missed.** `postgres://:pw@h/db` is not refused. The user part requires `+`, so an empty user fails to match. That is the standard form for Redis-style and token-only URLs (`redis://:password@host`), and the password lands in the world-readable store. `postgres://u:p/x@h` is also missed, but that one is not a valid URL because `/` in a password must be percent-encoded.
- **False positive.** `https://h:8080?x=a@b` is refused. Nothing in the character classes stops at `?` or `#`, so a port followed by a query string containing `@` (a mailto-style value, say) is read as `user:port@`.

The key-name check already covers the common cases, so this is a narrow gap, but the module advertises URL credentials as guarded (WR-01).

**Fix:** Allow an empty user and stop the userinfo at `?` and `#`.
```nix
urlCredentialPattern =
  "[a-zA-Z][a-zA-Z0-9+.-]*://[^/@?#[:space:]]*:[^/@?#[:space:]]+@.*";
```
Add `database.url = "redis://:${marker}@db.invalid"` to the planted fixtures. Add `download.mirror = "https://example.invalid:8080?contact=a@b"` to the accepted fixture in `module-assertions`.

## Info

### IN-01: `write_standing` docstring still says mode 0600

**File:** `vicmap_acquire/scheduled_state.py:471`
**Issue:** `STANDING_MODE` changed to `0o640` (line 344, with a correct comment). The `write_standing` docstring still reads "(mode 0600)". Tests and the comment say 0640, so the docstring now contradicts the constant it documents.
**Fix:** Change the docstring to `(mode STANDING_MODE, 0640)`.

### IN-02: The `calendar` check's weekday assertion is vacuous

**File:** `nix/checks.nix:1138`
**Issue:** `grep -q "Mon..Fri" "$CUSTOM_CHECK" || grep -q "Mon" "$CUSTOM_CHECK" || fail ...`. The second alternative matches whenever the first does, and it also matches "Mon" in any normalized form. The `Mon..Fri` pin therefore adds nothing.
**Fix:** Assert the exact normalized line, for example `grep -qx "  Normalized form: Mon..Fri *-*-* 03:30:00" "$CUSTOM_CHECK"`, and keep a single alternative.

### IN-03: The VM probe records unsalted SHA-256 of live secrets in a group-readable file

**File:** `nix/vm-probe.py:129-136, 165`
**Issue:** `identity` mode writes `sha256(value)` of all five secrets to `--out`. In the VM tests the values are 24 random bytes, so this is safe. The script ships in the repository and runs through the wrapper as the service user under `UMask=0027`. If someone ran it against a production host, the output would be a group-readable file in the state directory holding offline-checkable hashes of low-entropy values (tenant ID, client ID, loader role name). `check_psycopg` (line 81) also connects with no `connect_timeout`, so a firewalled loopback would hang the probe unit until `TimeoutStartSec`.
**Fix:** State in the module docstring that the probe is for the VM test only. Write the output with mode 0600, or truncate the hash to a few bytes. Add `connect_timeout=10` to the conninfo string.

### IN-04: Report and standing files are now 0640 for every caller, not just the service

**File:** `vicmap_acquire/report.py:30, 365, 903, 1287`; `vicmap_acquire/scheduled_state.py:344`
**Issue:** `fchmod(0o640)` is unconditional, so a developer or a hand run under `umask 077` gets group-readable report files where mkstemp's 0600 used to apply. The D-232 comment justifies this for the service group, and the contents are closed-vocabulary, so this is a documented trade-off rather than a bug. It is not stated in the module docs or in `run_scheduled.py`, so someone running outside the module with a primary group shared with other users would see a silent widening.
**Fix:** Either accept it as is, or make the mode a parameter that only the module sets. A one-line note in `run_scheduled.py` would suffice.

---

_Reviewed: 2026-12-14_
_Reviewer: Claude (gsd-code-reviewer)_
_Depth: standard_
