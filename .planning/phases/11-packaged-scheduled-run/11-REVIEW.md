---
phase: 11-packaged-scheduled-run
reviewed: 2026-12-04T00:00:00Z
depth: standard
files_reviewed: 25
files_reviewed_list:
  - .gitignore
  - flake.nix
  - prune_artifacts.py
  - run_scheduled.py
  - tests/test_artifact_retention.py
  - tests/test_artifact_retention_differential.py
  - tests/test_evidence.py
  - tests/test_inventory_config.py
  - tests/test_packaged_smoke.py
  - tests/test_prune_artifacts.py
  - tests/test_repository_policy.py
  - tests/test_run_scheduled.py
  - tests/test_scheduled.py
  - tests/test_scheduled_classify_differential.py
  - tests/test_scheduled_config.py
  - tests/test_scheduled_contract.py
  - tests/test_scheduled_standing_differential.py
  - tests/test_scheduled_state.py
  - vicmap.toml
  - vicmap_acquire/artifact_retention.py
  - vicmap_acquire/config.py
  - vicmap_acquire/evidence.py
  - vicmap_acquire/runlock.py
  - vicmap_acquire/scheduled.py
  - vicmap_acquire/scheduled_state.py
findings:
  critical: 0
  warning: 4
  info: 7
  total: 11
status: issues_found
---

# Phase 11: Code Review Report

**Reviewed:** 2026-12-04
**Depth:** standard
**Files Reviewed:** 25
**Status:** issues_found

## Summary

Reviewed the scheduled cycle (`scheduled.py`, `scheduled_state.py`, `run_scheduled.py`), the retention planners and deleters (`artifact_retention.py`, `prune_artifacts.py`), the config/evidence/runlock changes, the Nix packaging, and the test suites. The 659 non-Nix tests in the touched areas pass.

The deletion paths are carefully built: names are strictly validated before any filesystem call, descriptors are opened with `O_NOFOLLOW | O_DIRECTORY`, and `shutil.rmtree` is used with a `dir_fd` or on a re-checked path. I probed them with symlinked order directories, non-UTF-8 names, newline names and bogus calendar dates. All were reported as anomalies and none were followed or deleted. Classification of child output fails closed on every path I traced. I found no security vulnerability and no data-loss bug. The findings below are behavioural gaps in the state-file protocol, the classifier's trust model and operability.

No Nix command was run (environment rule); the packaging was reviewed from source only.

## Warnings

### WR-01: A stood-down second invocation overwrites the running holder's `last-run.json` without holding the lock

**File:** `vicmap_acquire/scheduled.py:1383-1384` (stand-down) and `vicmap_acquire/scheduled.py:1453-1477` (`_conclude`)
**Issue:** When `.scheduled.lock` is held, `run_cycle` sets `verdict = _STOOD_DOWN` with `lock = None`, then `_conclude` unconditionally reads `last_success` and atomically replaces `last-run.json`. The docstring (Pitfall 10) accepts this because "the holder's later write wins". That covers only one interleaving. Three problems remain:

1. **A prior failure is masked for the whole holder run.** I reproduced it: with a `failed` / exit 1 `last-run.json` on disk and the scheduled lock held, a second `run_cycle` returned 0 and left `outcome = skipped_lock_held`. There is no per-step timeout (D-203), so a hung or very long holder keeps this exit-0-looking record in place for hours. That is exactly when a monitor or the Phase 13 notifier needs to see the earlier failure.
2. **The holder's final record can be lost.** If the stand-down writes after the holder's final write but before the holder releases the lock, the real result (possibly `failed`) is replaced by `skipped_lock_held`. The stand-down also read `last_success` before the holder's write, so it can write a stale value back. The window between the holder's write and `lock.close()` is small but real.
3. **Lost update on `last_success`.** The read-modify-write in `_conclude` runs with no mutual exclusion against the holder's identical read-modify-write.

**Fix:** Do not let a process that failed to take `.scheduled.lock` write `last-run.json` (or `standing.json`). The stand-down already prints one `run_finished` line to the journal, which is where history lives (D-206), so skipping the file write loses nothing the lock holder will not supply. If a record is wanted, put it in a separate file, for example `last-standdown.json`. Concretely, pass a flag into `_conclude` and skip `write(verdict)` when the stand-down was caused by the scheduled lock:

```python
except runlock.RunLockHeld:
    verdict = _STOOD_DOWN
    write_state = False   # the holder owns last-run.json
...
return _conclude(..., write_state=write_state)
```

### WR-02: The classifier trusts a retention/staging closing event whatever its `mode` and policy values

**File:** `vicmap_acquire/scheduled.py:542-564` (`_rebuild_success`) and `vicmap_acquire/scheduled.py:797-805` (`classify_step`)
**Issue:** `STEPS` runs retention with `--yes` and staging prune with `--older-than <N>d --yes`. The row for each step relies on the child actually deleting, but `classify_step` never checks the closing event against what was asked. A retention closing line with `mode: "list"` and no anomalies is classified `ok`, as is a `staging_prune_finished` with `mode: "list"` or any `older_than_seconds`. The same holds for `keep_superseded`, `report_retention_days` and `run_retention_days` echoed in the closing line. If a later edit to the `STEPS` table drops `--yes`, or a child ignores its config, the cycle reports `completed` and advances `last_success` while nothing is pruned. The cycle then fills the disk silently, which is the failure retention exists to prevent. The module's own premise is that the return code must agree with the closing event, and this is the same kind of cross-check. It is missing for the mode and policy fields.
**Fix:** In `_output_is_inconsistent`, for the retention step require `closing["mode"] == "delete"` and that the three policy fields equal the loaded `ScheduledConfig`. For `staging_prune` require `closing["mode"] == "drop"` and `closing["older_than_seconds"] == cfg.staging_retention_days * 86400`. Pass `cfg` into `classify_step`, or return these expected values from a small table keyed by step.

### WR-03: A filesystem fault while planning retention surfaces as the generic `internal_failure`

**File:** `prune_artifacts.py:155-175` and `prune_artifacts.py:226-234`; `vicmap_acquire/artifact_retention.py:159-170`
**Issue:** `_open_root` deliberately lets any `OSError` other than "missing" escape, so an unreadable or symlinked `reports/`, `runs/` or `artifacts/` can never look like a clean run. That intent is right. In `prune_artifacts.main` the `OSError` falls into the final `except Exception`, has no `.code`, and becomes `ReasonCode.INTERNAL_FAILURE`. The operator sees `internal_failure` in the journal and in `last-run.json` with no hint which directory or what kind of fault. The failure table already has a retention-specific hint (`check_the_retention_directories_are_writable_then_rerun`) that this path never reaches. The same applies to the `os.listdir` and `os.stat` calls inside the planners.
**Fix:** Catch `OSError` around the three `plan_*` calls in `_run` and raise `_Stopped(SafeFailure(ReasonCode.RETENTION_DELETE_FAILED))` (or add a dedicated `retention_scan_failed` code). Either gives the operator an actionable hint without leaking a path.

### WR-04: A superseded directory the retention step itself half-empties, or that a legitimate crash leaves with one file, becomes a permanent nightly hard failure

**File:** `vicmap_acquire/artifact_retention.py:433-438` (`delete_superseded`), `vicmap_acquire/artifact_retention.py:230-258` (`_read_pair`)
**Issue:** `delete_superseded` unlinks the zip, then the sidecar, then `rmdir`s. The docstring promises a directory is "never left half emptied by a permission fault", but that holds only for the parent-writability pre-check. An `EIO`, `EBUSY` or an `ENOTEMPTY` from a file that appeared mid-delete, after the first `unlink`, leaves a directory holding only the sidecar. `_read_pair` then finds `len(zips) != 1` and returns `(None, None)`, so the directory is an `anomaly` on every later run and `prune_artifacts` exits 1 with `retention_anomaly` each cycle. `operator_zip._archive_existing` documents ("and/or", WR-01 comments) that a restore that cannot finish leaves a superseded directory with only one of the pair. That directory is also an anomaly forever. D-215 says anomalies are reported, not fixed, but here the retention code itself, or a documented crash state, manufactures the anomaly, and the scheduled cycle then fails every night until someone deletes it by hand.
**Fix:** Unlink the sidecar before the zip (the zip is the part `_read_pair` keys on), so an interrupted delete leaves a directory that fails as "no zip" and is easy to recognise. Better, accept a directory holding exactly one expected file of the pair as a deletable `partial` state, or document the manual clean-up step in the anomaly hint.

## Info

### IN-01: Module docstring overstates fail-closed parsing

**File:** `vicmap_acquire/scheduled.py:19-24`, `vicmap_acquire/scheduled.py:304-329`
**Issue:** The docstring says "Any line, code or shape the rules do not recognise makes the step a hard failure". `parse_event_line` discards every stdout line that is not a retained event and every stderr line that is not `{"event":"failure"}`, and an over-long or duplicate-key `failure` line is dropped too. Those lines only matter through the return code and the closing event. A stderr failure line that is too long or malformed at exit 0 would not make the step hard. That is probably acceptable, but the contract text should say what is enforced.
**Fix:** Reword to "any retained-event line that does not rebuild exactly", or make an unparseable stderr line that starts with `{"event":"failure"` hard.

### IN-02: `byte_count` includes directory inode sizes

**File:** `vicmap_acquire/artifact_retention.py:182-204` (`_tree_bytes`)
**Issue:** The sum of `lstat` sizes counts each directory's own `st_size` (4096 on ext4). I saw an empty report directory reported as 4096 bytes, and a one-file run directory reported as 4099. `candidate_bytes` and `deleted_bytes` in `artifact_retention_finished` therefore overstate freed space. `batch_local` cleanup uses the same convention for its "bytes freed", so this is consistent, but the field is described as a byte count.
**Fix:** Count only `S_ISREG` sizes, or rename the field and document that it is `lstat` size.

### IN-03: `lock_file_name` is not validated

**File:** `vicmap_acquire/runlock.py:76-93`
**Issue:** `run_root / lock_file_name` with an absolute or `..`-bearing name would escape the root. The only caller passes a module constant, so this is not exploitable today. The module's own rule is that names are checked before any filesystem call.
**Fix:** `if Path(lock_file_name).name != lock_file_name or not lock_file_name: raise ValueError(...)`.

### IN-04: Cross-module reach into underscore-private names and duplicated constants

**File:** `vicmap_acquire/scheduled.py:680,698`; `vicmap_acquire/scheduled_state.py:164-176,350-351`
**Issue:** `scheduled.py` and `scheduled_state.py` import and use `evidence._REASON_CODE_VALUES`, `_SCHEDULED_*`, `_require_closed`, `_sorted_unique` and `_require_utc_timestamp`. `"awaiting_operator_zip"` and `"unclassified_mail"` are re-declared in three modules. Renaming a private in `evidence` breaks the scheduler at runtime rather than at import, and the duplicated literals can drift.
**Fix:** Expose the closed sets and validators from `evidence` under public names, and import the two standing codes from one place.

### IN-05: SIGTERM landing just after a step exits can label a finished step `killed`

**File:** `vicmap_acquire/scheduled.py:1086-1096`
**Issue:** `control.signalled` is set whenever `request_stop` runs while `control.active` is non-`None`. After `process.wait()` returns, `active` is still set until the `finally` clears it. A SIGTERM arriving in that gap marks a step that completed normally as `killed`, discards its standing observations and its report directory, and the cycle exits 143. This is a rare window and the safe direction, since `last_success` does not advance, but it can drop a real result.
**Fix:** Clear `control.active` immediately after `wait()` returns (before the `finally`), or have `request_stop` check `process.poll()` and skip `signalled` for an already-exited child.

### IN-06: `test_repository_policy` writes probe files into the real repository root

**File:** `tests/test_repository_policy.py:179-196`
**Issue:** In the dev checkout the config root is the repository root, so the probe creates `standing.json` containing `probe` there. `git check-ignore` does not need the file to exist. If the test is killed by SIGKILL or power loss between create and unlink, the stray invalid `standing.json` makes every later real cycle fail with `standing_state_invalid`. The file is git-ignored, so the cause is hard to spot. A real cycle starting in the same instant would hit the same failure. The `finally` covers normal exit and Ctrl-C only.
**Fix:** Drop the file creation and call `_check_ignore` on the relative path only. The nested test already covers the nested-root case.

### IN-07: A non-`StateWriteFailed` error while building `last-run.json` leaves the previous file in place

**File:** `vicmap_acquire/scheduled.py:1472-1477`
**Issue:** If `build_last_run` raises `ValueError` (a closed-set drift between `scheduled` and `evidence`), the fallback `CycleVerdict("failed", 1, ...)` is only emitted on stdout. `last-run.json` is not rewritten, so it still shows the previous run, possibly a success. The process exits 1 and prints a failed `run_finished`, but a file-based monitor sees stale success.
**Fix:** In that branch, make a second attempt to write a minimal valid payload (all steps `not_run`, `failure_codes=["internal_failure"]`), so the on-disk record agrees with the exit status.

---

_Reviewed: 2026-12-04_
_Reviewer: Claude (gsd-code-reviewer)_
_Depth: standard_
