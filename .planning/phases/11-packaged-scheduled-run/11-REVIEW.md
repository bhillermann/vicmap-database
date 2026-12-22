---
phase: 11-packaged-scheduled-run
reviewed: 2026-12-23T00:00:00Z
depth: standard
files_reviewed: 2
files_reviewed_list:
  - run_scheduled.py
  - tests/test_scheduled.py
findings:
  critical: 0
  warning: 1
  info: 6
  total: 7
status: issues_found
---

# Phase 11: Code Review Report

**Reviewed:** 2026-12-23T00:00:00Z
**Depth:** standard
**Files Reviewed:** 2
**Status:** issues_found

## Summary

This is an incremental re-review of the two Phase 11 files that Phases 12 and 13 changed after the previous review (commit a097688). `run_scheduled.py` is a thin wrapper, so I read the code it drives (`vicmap_acquire/scheduled.py` `run_cycle`, `_execute` and `_conclude`) to judge whether the changed hunks keep Phase 11's contracts. I ran `python -m unittest tests.test_scheduled`: 113 tests, all OK.

The changed hunks are small:
- `run_scheduled.py`: a docstring-only change.
- `tests/test_scheduled.py`: a 0600 to 0640 expectation, one rewritten stand-down test, and two new tests.

**Contracts preserved:**
- **Single `run_finished` line.** `_conclude` is the only emitter. The new `.batch.lock` stand-down (D-230) still goes through it exactly once, and the tests check that it is the last stdout line.
- **`last-run.json` rules.** `run_cycle` clears `write_state` on the `.scheduled.lock` stand-down and, since commit 3818c1c, on a `.batch.lock` stand-down, which is detected via `verdict is _STOOD_DOWN` after `_execute`. `_conclude` then neither reads nor writes `last-run.json`. `standing.json` is not reached because `_execute` returns before `read_standing`. The new tests prove this with spies on all four `scheduled_state` functions, an on-disk absence check, and a byte-for-byte check that a healthy record's `last_success` is neither rewritten nor rolled back.
- **Closing-event mode/policy cross-check.** The `Step.closing` and `_output_is_inconsistent` code is unchanged since the last review, and the cross-check is still enforced strictly.
- **Mode 0640 (D-232).** The test change matches the code. `scheduled_state` and `report.py` use `fchmod`, so the mode is umask-independent. `test_scheduled_state` and `test_report_modes` cover the umask side.

**Earlier findings, checked against current code:**
- The earlier WR-01 (stand-down touching state files) is still fixed, and now also holds for `.batch.lock`.
- The earlier WR-02 (closing must echo the request) is still fixed.
- Of the findings open in the previous report, the unusable-lock warning (WR-01) and IN-01, IN-02 and IN-03 are all still present in the code. They are carried forward below with updated line numbers and keep their IDs.

The open items in `11-REVIEW-DISPOSITION.md` that this review does not report (WR-03, WR-04, IN-04 to IN-07) are not re-examined here. They sit in other files. The new findings use IN-08 to IN-10 so that no existing ID is reused.

No Critical issues.

## Warnings

### WR-01: An unusable `.scheduled.lock` still reads and writes `last-run.json` without holding the lock (carried forward)

**File:** `vicmap_acquire/scheduled.py:1463-1466` (flows into `_conclude`, lines 1564-1569)
**Issue:** The stand-down rule is "only the lock holder, or a cycle that ran, writes `last-run.json`". The `except runlock.RunLockUnavailable` branch leaves `write_state = True`. A process that never acquired `.scheduled.lock` therefore calls `read_last_success` and then replaces `last-run.json` with a `failed` / `scheduled_lock_unavailable` record.

`RunLockUnavailable` is not only "the file cannot be opened". `runlock.acquire_run_lock` also raises it for a non-EAGAIN `flock` errno (for example ENOLCK on a network or odd filesystem) and when `flock` is interrupted repeatedly. In those cases another cycle can be the real holder. The unlocked write can then clobber the holder's record, and the holder's own final write may land before or after it, so the final file is nondeterministic. The `last_success` carried forward is also read with no lock held, so it can regress.

This is partly deliberate. The module docstring says an unusable lock still writes `last-run.json`, and `tests/test_run_scheduled.py:1180-1200` pins the symlink-at-lock-path case, where the record is written as `failed`. That test covers the "cannot open" cause. Nothing covers the flock-errno cause, where a live holder may exist, and nothing checks that `last_success` is not read or advanced in this branch.

**Fix:** Keep the write, since the operator needs to see the fault, but make it not touch `last_success` for a lock the process never held. For example, carry a flag on the verdict or on `write_state` so `_conclude` writes `last_success=None`, or leaves `last_success` unchanged without reading it. Alternatively, treat it like the `RunLockHeld` case:

```python
except runlock.RunLockUnavailable:
    verdict = CycleVerdict("failed", 1, False, ("scheduled_lock_unavailable",), ())
    write_state = False   # the run_finished line and exit 1 are the signal
```

If the alternative is chosen, update the symlink test in `tests/test_run_scheduled.py` accordingly. In either case add a test with `acquire_run_lock` patched to raise `RunLockUnavailable` that asserts the chosen behaviour.

## Info

### IN-01: `expected` is rebound to a different type inside `_output_is_inconsistent` (carried forward)

**File:** `vicmap_acquire/scheduled.py:686`
**Issue:** The parameter `expected: Mapping[str, object]` (line 665, used for the retention and staging cross-check) is reassigned in the `batch` branch to a `str`: `expected = _BATCH_RESULT_FOR_RETURNCODE[returncode]`. It is harmless today because the parameter is not read afterwards, but a later edit that reads it after the batch block would compare against a string, and a type checker flags the rebinding.
**Fix:** Rename the local, for example `expected_result`, and compare `closing["result"] != expected_result`.

### IN-02: A generic exception in `_conclude` discards a pending SIGTERM verdict (carried forward)

**File:** `vicmap_acquire/scheduled.py:1572-1573`
**Issue:** The `except Exception` after `write(...)` replaces the verdict with `CycleVerdict("failed", 1, False, (_INTERNAL_FAILURE,), ())`. If the cycle was terminated and `build_last_run` or `read_last_success` raises something other than `StateWriteFailed`, the process exits 1 with outcome `failed` instead of 143 / `killed`. The failed steps' codes and the standing set are also dropped from `run_finished`.
**Fix:** Rebuild the fallback from the existing flags, for example `aggregate(ran, **{**record.flags(), "internal_failure": True})` when `ran` is non-empty. In the empty case keep `killed` / 143 when `verdict.outcome == "killed"`, as `_with_state_write_failed` does.

### IN-03: `config_path.parent.resolve()` and the `is_dir()` check sit where nothing converts an error into the one `run_finished` line (carried forward, updated)

**File:** `vicmap_acquire/scheduled.py:1430, 1446-1448`
**Issue:** The module docstring promises exactly one `run_finished` line for every invocation that gets past argument parsing. `Path.resolve()` at line 1430 is still outside any handler. A symlink loop (`RuntimeError`, or `OSError` on newer Pythons) escapes `run_cycle` as a traceback with no `run_finished` line and no `last-run.json`. `is_dir()` is now inside a `try`, but that `try` has only a `finally`, so it handles nothing for this purpose. The `clock()` call at line 1428 and the `INVOCATION_ID` parsing sit outside the `try` too, though they are not realistic failure points.
**Fix:** Derive `config_root` inside the cycle and map `OSError` or `RuntimeError` to the existing `preflight_failed` / `config_invalid` verdict. For example, wrap `config_path.parent.resolve()` and `is_dir()` together and fall back to `False`.

### IN-08: A stand-down is recognised by object identity, far from where it is produced

**File:** `vicmap_acquire/scheduled.py:1361, 1488-1489`
**Issue:** `_execute` signals a `.batch.lock` stand-down by returning the module singleton `_STOOD_DOWN`. `run_cycle` then sets `write_state = False` with `if verdict is _STOOD_DOWN`. The correctness of D-230 depends on that identity surviving unchanged. If someone later routes the verdict through `dataclasses.replace`, a copy, or a helper such as `_with_state_write_failed`, or compares by value, the check silently becomes false. The cycle would then rewrite `last-run.json` as `skipped_lock_held` and roll back `last_success`, which is exactly the masking D-230 forbids. The new tests would catch it, but the coupling is implicit.
**Fix:** Make the intent explicit, for example a `stood_down: bool` field on `CycleVerdict`, or let `_execute` return `(verdict, write_state)`. At minimum, comment at line 1361 that identity is load-bearing.

### IN-09: `run_scheduled.py` docstring has an over-long rewrapped line and an ambiguous phrase

**File:** `run_scheduled.py:16-21`
**Issue:** The edit left line 21 at about 95 characters (`standing.json, so the holder's record is never replaced. Output is closed-vocabulary only:`), while the rest of the docstring wraps at about 80. Also, "so the holder's record is never replaced" now covers the `.batch.lock` case, where a hand batch run holds that lock. A hand batch run never writes `last-run.json`, so "the holder's record" is not what is protected there. The real guarantee is that the previous cycle's record is neither replaced nor has its `last_success` rolled back.
**Fix:** Rewrap, and reword to "so the previous record, and its `last_success`, is never replaced".

### IN-10: The batch-lock stand-down is tested by four near-identical copies of a 10-line `run_cycle` call

**File:** `tests/test_scheduled.py:1843-1869, 1981-2051`
**Issue:** `test_a_batch_lock_stand_down_leaves_the_file_alone`, `test_a_batch_lock_stand_down_reads_and_writes_no_state_file` and `test_a_batch_lock_stand_down_keeps_a_healthy_records_last_success` each hand-roll the same hold-the-lock, `run_cycle`, release sequence. Their assertions overlap: the first and second both assert `skipped_lock_held`, no step ran, and no `last-run.json`. They differ only in the seeded state and the spies. Copy-pasted setup drifts. For example, only the second asserts that the `run_finished` line is the last line and appears once, and only the third checks the holder's bytes. The first test (`standing.json` seeds) never asserts the single-line contract. The tests are correct as written.
**Fix:** Extract a helper such as `stand_down_on_batch_lock(self, **kwargs)` that returns `(code, lines, runner)`. Fold the single-line and last-line assertion into it so every stand-down test checks the `run_finished` contract.

---

_Reviewed: 2026-12-23T00:00:00Z_
_Reviewer: Claude (gsd-code-reviewer)_
_Depth: standard_
