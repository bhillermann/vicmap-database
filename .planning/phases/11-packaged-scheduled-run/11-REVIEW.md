---
phase: 11-packaged-scheduled-run
reviewed: 2026-12-07T05:30:00Z
depth: standard
files_reviewed: 6
files_reviewed_list:
  - run_scheduled.py
  - tests/test_run_scheduled.py
  - tests/test_scheduled.py
  - tests/test_scheduled_classify_differential.py
  - tests/test_scheduled_contract.py
  - vicmap_acquire/scheduled.py
findings:
  critical: 0
  warning: 1
  info: 3
  total: 4
status: issues_found
---

# Phase 11: Code Review Report

**Reviewed:** 2026-12-07T05:30:00Z
**Depth:** standard
**Files Reviewed:** 6
**Status:** issues_found

## Summary

This is an incremental re-review after gap-closure plans 11-08, 11-09 and 11-10. I read the six files in full and the diff since `3b1f512`. I also ran `tests.test_scheduled`, `tests.test_run_scheduled`, `tests.test_scheduled_classify_differential` and `tests.test_scheduled_contract` (248 tests, all OK).

**WR-01 (`.scheduled.lock` stand-down touching state files): confirmed fixed.** `run_cycle` sets `write_state = False` only on `RunLockHeld`. `_conclude` then skips both `read_last_success` and `write_last_run` and only emits `run_finished`. `standing.json` is only touched inside `_execute`, which a stand-down never reaches. The tests prove it with call-spies on all four `scheduled_state` functions, an on-disk absence check, and a nested stand-down fired inside the holder's final emit that checks the holder's bytes are unchanged.

**WR-02 (retention/staging closing must echo the request): confirmed fixed, and correct against the real children.** `Step.closing` supplies the expectation. `_output_is_inconsistent` compares every field strictly. The bool-vs-int hole is closed because `evidence._require_count` rejects bools. I checked the expected values against what the real scripts emit:
- `prune_artifacts._finished` emits `mode="delete" if args.yes else "list"` and the three `[scheduled]` values from `load_scheduled_config`.
- `prune_staging` emits `mode="drop" if args.yes else "list"` and `int(args.older_than.total_seconds())`, which equals `days * 86400` for the `Nd` form the cycle passes.

The cycle can therefore not fail every night on a mismatch in production, and the contract tests exercise the real children. The `classify_step` guard on the `expected_closing` key set cannot be skipped silently. The lock-skip rule (A1) still runs before the consistency check, so a lock-held prune is still `skipped`.

No Critical issues. One Warning (a partial application of the WR-01 principle) and three Info items remain. None of them re-reports an item in 11-REVIEW-DISPOSITION.md, except where stated.

## Warnings

### WR-01: An unusable `.scheduled.lock` still reads and writes `last-run.json` without holding the lock

**File:** `vicmap_acquire/scheduled.py:1451-1454` (flows into `_conclude`, lines 1542-1547)
**Issue:** The WR-01 fix rests on "only the lock holder may write `last-run.json`". The `except runlock.RunLockUnavailable` branch leaves `write_state = True`, so a process that never acquired `.scheduled.lock` does a read-modify-write of `last-run.json`. It reads `last_success` and replaces the file with a `failed` / `scheduled_lock_unavailable` record.

`RunLockUnavailable` is not only "file cannot be opened". `runlock.acquire_run_lock` also raises it for any non-EAGAIN `flock` errno (for example ENOLCK on a network or odd filesystem) and when `flock` is interrupted five times in a row. In those cases another cycle can legitimately be holding the lock. The unlocked write can then replace the holder's record. The holder's own final write may land before or after it, so the final file is nondeterministic. The carried-forward `last_success` is also read without the lock, so a lock-free reader/writer race can regress it.

The module docstring documents this on purpose ("every early failure ... an unusable lock ... still write `last-run.json`"). The trade-off is surfacing the lock fault to the operator versus the WR-01 invariant. The invariant is now only partly honoured, and no test pins the unusable-lock path in either direction.

**Fix:** Decide the policy explicitly and test it. The minimal option is to keep the write (the operator needs to see the fault) but make it not touch `last_success` for a lock the process never held. Pass `previous_success` through unchanged, or skip the read and write null, only in this branch. Alternatively set `write_state = False` here too, and rely on the `run_finished` line and exit 1 as the signal. In either case add a test that makes `acquire_run_lock` raise `RunLockUnavailable` and asserts the chosen behaviour. For example:

```python
except runlock.RunLockUnavailable:
    verdict = CycleVerdict("failed", 1, False, ("scheduled_lock_unavailable",), ())
    write_state = False   # or: write a record that never reads/advances last_success
```

## Info

### IN-01: `expected` is rebound to a different type inside `_output_is_inconsistent`

**File:** `vicmap_acquire/scheduled.py:684`
**Issue:** The parameter `expected: Mapping[str, object]` (the requested closing values, used at line 679) is reassigned in the `batch` branch to a `str`: `expected = _BATCH_RESULT_FOR_RETURNCODE[returncode]`. It is harmless today because the parameter is not read afterwards. Shadowing the very parameter this gap-closure introduced invites a later edit that reads it after the batch block and compares against a string. A type checker also flags the rebinding.
**Fix:** Rename the local, for example `expected_result = _BATCH_RESULT_FOR_RETURNCODE[returncode]`, and compare `closing["result"] != expected_result`.

### IN-02: A generic exception in `_conclude` discards a pending SIGTERM verdict (exit 1, not 143)

**File:** `vicmap_acquire/scheduled.py:1550-1551`
**Issue:** The `except Exception` after `write(...)` replaces the verdict with `CycleVerdict("failed", 1, False, (_INTERNAL_FAILURE,), ())`. If the cycle was terminated (`record.terminated`) and `build_last_run` or `read_last_success` raises something other than `StateWriteFailed`, the process exits 1 with outcome `failed` instead of 143 / `killed`. The failed steps' codes and standing set are also dropped from `run_finished`. This is the same family as the open IN-07 (a non-`StateWriteFailed` error while building `last-run.json`). It is a different consequence, the lost killed status, and IN-07 does not mention it.
**Fix:** Build the fallback from the existing flags, for example `aggregate(ran, **{**record.flags(), "internal_failure": True})` when `ran` is non-empty. For the empty case keep `killed` / 143 when `verdict.outcome == "killed"`, as `_with_state_write_failed` already does. Better, reuse `_with_state_write_failed`'s structure with an `internal_failure` flag.

### IN-03: `config_path.parent.resolve()` and `is_dir()` run outside the try block that guarantees one `run_finished`

**File:** `vicmap_acquire/scheduled.py:1428-1436`
**Issue:** The module docstring promises that every invocation that gets past argument parsing emits exactly one `run_finished` line. `Path.resolve()` and `Path.is_dir()` sit before the `try`. A symlink loop (`RuntimeError`, or `OSError` on newer Pythons) or an odd filesystem error there would escape `run_cycle` as a traceback with no `run_finished` line and no `last-run.json`. The window is narrow, but it is the one path out of `run_cycle` that breaks the stated contract.
**Fix:** Move the `config_root` derivation and the `is_dir()` check inside the existing `try`. Alternatively wrap them and map any `OSError` or `RuntimeError` to the `preflight_failed` / `config_invalid` verdict already used for a missing directory.

---

_Reviewed: 2026-12-07T05:30:00Z_
_Reviewer: Claude (gsd-code-reviewer)_
_Depth: standard_
