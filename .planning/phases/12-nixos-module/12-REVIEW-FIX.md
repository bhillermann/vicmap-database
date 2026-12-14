---
phase: 12-nixos-module
fixed_at: 2026-12-14T00:00:00Z
review_path: .planning/phases/12-nixos-module/12-REVIEW.md
iteration: 1
findings_in_scope: 6
fixed: 6
skipped: 0
status: all_fixed
---

# Phase 12: Code Review Fix Report

**Fixed at:** 2026-12-14
**Source review:** .planning/phases/12-nixos-module/12-REVIEW.md
**Iteration:** 1

**Summary:**
- Findings in scope: 6
- Fixed: 6
- Skipped: 0

**Verification environment:** all checks ran in the isolated review-fix worktree
(`.claude/worktrees/rf-12-*`), not the main checkout. The Nix evaluation used a
`git+file:` ref of that worktree. The worktree is removed after the fast-forward,
so the numbers are reproducible from the main checkout once `main` is advanced.
No check derivation or VM test was built. pytest is not installed in the shared
interpreter, so the Python tests were run with `python -m unittest`.

## Fixed Issues

### WR-04: `dropDir` is not checked for whitespace or `%`, which systemd treats as separators and specifiers

**Files modified:** `nix/module.nix`, `nix/checks.nix`
**Commit:** 4284614
**Applied fix:** `dropIsClean` now also requires `builtins.match "[A-Za-z0-9._/+@=,-]+"`, and the assertion message lists the accepted characters. Planted fixtures `/srv/my drop` and `/srv/100%/drop` were added to `refusedDrop`. The existing accepted fixtures (`/srv/vicmap-drop`, `/srv/nixos-drop`, `/var/lib/vicmap-database/drop`) and the default `${stateDir}/drop` all fall inside the allowlist. `checks.x86_64-linux.module-assertions.PROBLEMS` evaluates to `""`.

### WR-05: The URL-credential assertion misses password-only userinfo and false-positives on a `?` or `#` after the port

**Files modified:** `nix/module.nix`, `nix/checks.nix`
**Commit:** fd31031
**Applied fix:** `urlCredentialPattern` is now `[a-zA-Z][a-zA-Z0-9+.-]*://[^/@?#[:space:]]*:[^/@?#[:space:]]+@.*`. Measured with `nix-instantiate --eval`: refused `redis://:pw@h`, `postgres://u:p@h/db`, `postgres://:pw@h/db`; accepted `https://h:8080?x=a@b`, `https://h/#a@b`, `https://example.invalid/data`. None of the 21 string values in `vicmap.toml` is refused. Added a planted fixture `database.url = "redis://:${marker}@db.invalid"` and two accepted fixtures (`download.contact` with a `?...@`, `download.fragment` with a `#...@`). `module-assertions.PROBLEMS` evaluates to `""`.

### IN-01: `write_standing` docstring still says mode 0600

**Files modified:** `vicmap_acquire/scheduled_state.py`
**Commit:** dfd2d6f
**Applied fix:** The docstring now reads "mode ``STANDING_MODE``, 0640". `python -m unittest tests.test_scheduled_state`: 60 tests OK.

### IN-02: The `calendar` check's weekday assertion is vacuous

**Files modified:** `nix/checks.nix`
**Commit:** 37f5b8a
**Applied fix:** Replaced the `Mon..Fri || Mon` alternation with one anchored grep, `Normalized form: Mon\.\.Fri \*-\*-\* 03:30:00$`. I did not use `grep -qx` with leading spaces because the indent of `systemd-analyze` output varies by version, and the default check already uses an unanchored-prefix match. Verified against real `systemd-analyze calendar` output: it matches `Mon..Fri *-*-* 03:30:00` and does not match `Tue *-*-* 03:30:00`. The check derivation itself was not built.

### IN-03: The VM probe records unsalted SHA-256 of live secrets in a group-readable file

**Files modified:** `nix/vm-probe.py`
**Commit:** 6919606
**Applied fix:** The module docstring states the probe is for the VM tests only and that the output file is mode 0600. The temp file is opened with `os.open(..., 0o600)` plus `fchmod`, and the conninfo gains `connect_timeout=10`. Hashes were not truncated, because the VM test compares them. Ran `--mode identity` under umask 022: output file mode 600, same keys as before. The VM tests read the output as root via `cat`, so the tighter mode does not affect them. The VM test itself was not run.

### IN-04: Report and standing files are now 0640 for every caller, not just the service

**Files modified:** `run_scheduled.py`
**Commit:** b28b847
**Applied fix:** Took the minimal option: added a "File modes (D-232)" paragraph to the `run_scheduled.py` module docstring saying that `last-run.json`, `standing.json` and report files are always 0640 regardless of umask, that this is accepted because the contents are closed-vocabulary, and what to do on a host with a shared primary group. No mode parameter was added. `python -m unittest tests.test_report_modes tests.test_scheduled_state tests.test_run_scheduled`: 153 tests OK.

---

_Fixed: 2026-12-14_
_Fixer: Claude (gsd-code-fixer)_
_Iteration: 1_
