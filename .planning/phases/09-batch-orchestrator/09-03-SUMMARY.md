---
phase: 09-batch-orchestrator
plan: 03
subsystem: batch
tags: [batch, lock, flock, d-171, d-172, batch-03, cli, mutants]
status: complete

requires:
  - phase: 09-batch-orchestrator
    plan: 01
    provides: ReasonCode.BATCH_LOCK_HELD and BATCH_LOCK_UNAVAILABLE with their batch-stage hints
provides:
  - vicmap_acquire/runlock.py (LOCK_FILE_NAME, RunLock, RunLockHeld, RunLockUnavailable, acquire_run_lock), a stdlib-only exclusive flock on runs/.batch.lock
  - ingest_zip.py, stage_order.py and publish_order.py refuse with one batch_lock_held line while the lock is held (D-172)
  - stage_order.stage_run_directory(run_directory, *, policy, password, event_sink), the one staging call sequence
  - publish_order.publish_run_directory(run_directory, *, order_id, artifact_path, policy, loader_password, reader_password, fingerprint_hex_chars, event_sink) -> dict, the one publication call sequence
affects: [09-04, 09-08, 09-09, 09-11]

actuals:
  tokens: 23290
  tasks: 2
  commits: 2

plan_head_before: 7ca9e0b1e988d664b0ddfa5680f421f9fe38ec85
plan_head_after: 1a08fd361c51f462d4cd7c2da3130222ee955f0d
commits: 2

tech-stack:
  added: []
  patterns:
    - "Cross-process lock tests use a child sys.executable holder that prints `held` on a pipe; the parent waits on select (30 s bound), and release after SIGKILL is polled every 50 ms for at most 5 s"
    - "Every CLI takes the lock with `with acquire_run_lock(run_root):` right after its config loads, and maps RunLockHeld/RunLockUnavailable to a closed SafeFailure in its own except ladder"
    - "Call sequences are extracted inside the CLI module and call every name through the module's own bindings, so existing patch.object targets keep working"

key-files:
  created:
    - vicmap_acquire/runlock.py
    - tests/test_runlock.py
  modified:
    - ingest_zip.py
    - stage_order.py
    - publish_order.py
    - tests/test_operator_zip_cli.py
    - tests/test_staging.py
    - tests/test_publish_order.py

key-decisions:
  - "ingest_zip takes the lock after all three of its configs load (inventory, discovery, acquisition) and before the policy is built. A config error therefore never needs or creates the lock"
  - "stage_order and publish_order render the lock failure with order_id, because the single order is resolved before the lock. ingest_zip's line has no order_id because --drop-folder has none"
  - "Neither runlock exception carries args, a cause or a context (`raise ... from None`), so no path can reach a rendered line"
  - "The lock mutant that drops O_CLOEXEC survives, and it is an equivalent mutant: Python's os.open makes every descriptor non-inheritable anyway (PEP 446). The test pins the outcome (FD_CLOEXEC set, get_inheritable False), not the flag"
  - "tests/test_runlock.py keeps its own copy of _INGEST_FORBIDDEN_MODULES and an ast test asserting it equals the tuple in tests/test_operator_zip_cli.py, so neither copy can be trimmed silently"

patterns-established:
  - "Lock-ordering tests record events from patched seams (acquire_run_lock, os.environ.get, the graph factory) and assert the lock comes first"
  - "'Held until main returns' is tested from inside the last seam: the fake tries an in-process acquire and must see RunLockHeld; after main returns, a fresh acquire must succeed"

requirements-completed: []

coverage:
  - id: D1
    description: "acquire_run_lock: a second process gets RunLockHeld (batch_lock_held) while a child holds the lock, and acquires within a 5 s poll after SIGKILL of the holder. The lock file survives and is 0o600"
    requirement: BATCH-03
    verification:
      - kind: unit
        ref: "tests/test_runlock.py#RunLockTest"
        status: pass
    human_judgment: false
  - id: D2
    description: "Two acquires in one process cannot both succeed. A planted or dangling symlink gives RunLockUnavailable and leaves its target untouched. EINTR is retried 5 times; only EAGAIN/EWOULDBLOCK mean held. Every refused descriptor is closed"
    requirement: BATCH-03
    verification:
      - kind: unit
        ref: "tests/test_runlock.py#RunLockTest"
        status: pass
    human_judgment: false
  - id: D3
    description: "runlock.py imports only __future__, errno, fcntl and os, and names no database driver. Importing runlock or ingest_zip loads none of _INGEST_FORBIDDEN_MODULES, and the tuple copy equals the original"
    requirement: BATCH-03
    verification:
      - kind: unit
        ref: "tests/test_runlock.py#RunLockImportTest"
        status: pass
      - kind: unit
        ref: "tests/test_operator_zip_cli.py#IngestImportPolicyTest"
        status: pass
    human_judgment: false
  - id: D4
    description: "D-172: with a subprocess holding the lock, ingest_zip --file and --drop-folder, stage_order (also --preflight-only and with no password set) and publish_order (with and without passwords) each exit 1 with exactly one batch_lock_held stderr line. The graph factory, run-directory reads and every database seam are never called, and the temp tree is byte-identical before and after"
    requirement: BATCH-03
    verification:
      - kind: unit
        ref: "tests/test_operator_zip_cli.py#IngestLockTest"
        status: pass
      - kind: unit
        ref: "tests/test_staging.py#CliLockTest"
        status: pass
      - kind: unit
        ref: "tests/test_publish_order.py#CliLockTest"
        status: pass
    human_judgment: false
  - id: D5
    description: "stage_run_directory and publish_run_directory call their seams in exactly main's former order with main's former arguments. main calls each once and renders summary_to_publication_event of the returned dict. All pre-existing tests in test_staging.py and test_publish_order.py pass, with only the lock seam added to _run_main_capturing_output"
    requirement: BATCH-03
    verification:
      - kind: unit
        ref: "tests/test_staging.py#StageRunDirectoryTest"
        status: pass
      - kind: unit
        ref: "tests/test_publish_order.py#PublishRunDirectoryTest"
        status: pass
    human_judgment: false

duration: 21min
completed: 2026-11-20
---

# Phase 9 Plan 03: Single-Run File Lock and Shared Stage/Publish Sequences Summary

**This plan adds a stdlib `fcntl.flock` on `runs/.batch.lock`. The kernel releases it when the holder dies, which was measured against a SIGKILLed child process. `ingest_zip.py`, `stage_order.py` and `publish_order.py` now refuse with one `batch_lock_held` line before they touch anything. Staging and publication each have one extracted call sequence for the batch to reuse. Of 30 measured mutants, 29 are caught; the survivor is equivalent.**

## Performance

- **Duration:** about 21 min
- **Started:** 2026-11-20T09:33Z
- **Completed:** 2026-11-20T09:54Z
- **Tasks:** 2
- **Files modified:** 8 (2 created)

## Accomplishments

- `vicmap_acquire/runlock.py` is new. `acquire_run_lock(run_root)`:
  - creates `run_root` if needed;
  - opens `.batch.lock` with `O_RDWR | O_CREAT | O_NOFOLLOW | O_CLOEXEC` and mode `0o600`;
  - tries `LOCK_EX | LOCK_NB` up to five times, retrying only EINTR.
  - EAGAIN/EWOULDBLOCK raises `RunLockHeld`, and any other failure raises `RunLockUnavailable`. Either way the descriptor is closed first.
  - It has no stale-lock cleanup. The docstring says none must ever be added.
- `ingest_zip.main`, in both modes, takes the lock after its configs load and before the policy, any scan or any file action.
- `stage_order.main` and `publish_order.main` take the lock after the single order is resolved and before any password is read. All three hold it until `main` returns.
- `stage_order.stage_run_directory` and `publish_order.publish_run_directory` contain the call sequences `main` used to run inline. All their D-xx comments were kept. Each `main` now calls its function.
- `read_mailbox.py` and `discover_order.py` are byte-identical to HEAD.
- The full suite went from 1513 to 1552 tests: OK, 0 skipped. The real `runs/.batch.lock` did not exist before or after the full run.

## Task Commits

1. **Task 1 (tracer): runlock.py, and ingest_zip.py refusing while a separate process holds the lock.** `6d16177` (feat)
   - RED: against a no-op stub, RunLockTest's behaviour tests and the import probe failed on assertions. Against HEAD's `ingest_zip`, IngestLockTest failed (`internal_failure` instead of `batch_lock_held`).
   - The tracer gate re-ran the Task 1 verify after the commit (54 tests, OK), so expansion went ahead.
2. **Task 2: the lock in stage_order.py and publish_order.py, plus stage_run_directory and publish_run_directory.** `1a08fd3` (feat)
   - RED: the new tests were run against HEAD's `stage_order.py` and `publish_order.py`, giving 9 failures and 41 errors. The errors are the missing `stage_run_directory`, `publish_run_directory` and `acquire_run_lock` names.

## Measured Mutants

Scripts: `/tmp/claude-1000/-home-brendon-Development-vicmap-database/073d94bd-2437-4a20-8a30-df3f9506b11d/scratchpad/mutants1.py` and `/tmp/claude-1000/-home-brendon-Development-vicmap-database/073d94bd-2437-4a20-8a30-df3f9506b11d/scratchpad/mutants2.py`. Each mutant patched the source in place, ran the lock tests through `nix develop`, then restored the source; a `cmp` check confirmed the restore. No mutant was committed, and every lock lived in a temporary directory.

| # | Mutant | Result |
|---|--------|--------|
| M1 | No `O_NOFOLLOW` | caught (4 failures) |
| M2 | `LOCK_SH` instead of `LOCK_EX` | caught (8) |
| M3 | EINTR not retried | caught (2) |
| M4 | `close()` does not close | caught (4) |
| M5 | Mode `0o644` | caught (1) |
| M6 | Every flock error means "held" | caught (2) |
| M7 | Blocking flock (no `LOCK_NB`) | caught (blocked; killed at 90 s) |
| M8 | No `O_CLOEXEC` | **survived: equivalent** (PEP 446 makes `os.open` descriptors non-inheritable anyway) |
| M9 | Held path leaks the descriptor | caught (4) |
| M10 | One flock attempt | caught (2) |
| M11 | `RunLockHeld` raised with its context chained | caught (1) |
| M12 | ingest_zip takes no lock | caught (5) |
| M13 | ingest_zip maps held to unavailable | caught (2) |
| M14 | ingest_zip locks only when the scan starts | caught (1) |
| S1 | stage_order takes no lock | caught (6) |
| S2 | stage_order reads the password before the lock | caught (2) |
| S3 | stage_order maps held to unavailable | caught (3) |
| S4 | `run_timestamp` differs from the run directory name | caught (2) |
| S5 | `manifest_digest` runs before `run_staging` | caught (2) |
| S6 | Wrong `diagnostics_dir` | caught (1) |
| S7 | `--preflight-only` does not return | caught (1) |
| S8 | Oldest run directory chosen | caught (1) |
| P1 | publish_order takes no lock | caught (4) |
| P2 | publish_order reads the passwords before the lock | caught (1) |
| P3 | Reader proof before promotion | caught (2) |
| P4 | Resumed event dropped | caught (2) |
| P5 | Summary not written | caught (3) |
| P6 | main renders a copy of the summary | caught (1) |
| P7 | Hard-coded fingerprint width 16 | caught (1), after a test fix (see Deviations) |
| P8 | Lock released before the summary event | caught (1) |

## Files Created/Modified

- `vicmap_acquire/runlock.py` (new): the lock.
- `ingest_zip.py`: the lock import, the `with acquire_run_lock(...)` block, two except clauses and one docstring paragraph.
- `stage_order.py`: `stage_run_directory`, the lock, and one except clause for both lock errors.
- `publish_order.py`: `publish_run_directory`, the lock, and one except clause for both lock errors.
- `tests/test_runlock.py` (new): RunLockTest (15) and RunLockImportTest (5).
- `tests/test_operator_zip_cli.py`: IngestLockTest (4) and a local holder helper. `_INGEST_FORBIDDEN_MODULES` is untouched.
- `tests/test_staging.py`: StageRunDirectoryTest (4), CliLockTest (4) and a local holder helper.
- `tests/test_publish_order.py`:
  - PublishRunDirectoryTest (4), CliLockTest (3) and a local holder helper;
  - `_run_main_capturing_output` now patches `publish_order.acquire_run_lock` with a no-op context manager, because its run root is the non-existent `/fake/runs`.

## Decisions Made

See `key-decisions` in the frontmatter.

## Deviations from Plan

### Auto-fixed Issues

**1. [Rule 1 - Test gap] PublishRunDirectoryTest could not see a hard-coded fingerprint width.**
- **Found during:** Task 2 (mutant P7 survived)
- **Issue:** The test passed `fingerprint_hex_chars=16`, which is the same value a hard-coded mutant would use.
- **Fix:** The test now passes 12 and asserts 12 reaches `assemble_summary`. P7 was re-run and is caught.
- **Files modified:** `tests/test_publish_order.py`
- **Committed in:** `1a08fd3` (fixed before the commit)

**2. [Process note] Task 2's implementation was written before its tests.**
- RED was then shown by running the finished tests against HEAD's `stage_order.py` and `publish_order.py`, and restoring the new files afterwards. The 16 mutants S1 to S8 and P1 to P8 are the stronger evidence that the tests catch real defects.

**3. [Scope note] Extra tests beyond the behaviour list.**
- RunLockTest also covers a dangling symlink, a run root that is a file, idempotent `close()`, `FD_CLOEXEC`, and exceptions that carry no path text.
- Each CliLockTest also covers `batch_lock_unavailable` and "held until main returns".
- IngestLockTest also covers lock-before-scan ordering.
- The holder subprocess runs without `-I`, per the project rule. The new `_modules_loaded_by` copy in `test_runlock.py` also runs without `-I`, with `cwd` set to the repository.

---

**Total deviations:** 1 auto-fixed (Rule 1), plus 2 notes.
**Impact on plan:** None. No scope was widened, and no database code or live test was added.

## Issues Encountered

- **Orphaned holder:** mutant M7 (blocking flock) hung its test run until the 90 s timeout. That left one orphaned holder child sleeping on a lock in a `/tmp/nix-shell.*` temporary directory. I checked its command line and killed it. It never touched the repository's `runs/`.
- **1Password noise:** the `nix develop` shellHook printed a 1Password lookup failure on every run. No credential value was printed, and it did not affect any result.

## Known Stubs

None.

## User Setup Required

None. `runs/` is already git-ignored, and adoption ignores plain files at the run-root top level.

## Next Phase Readiness

- Plan 09-04 adds the database advisory lock.
- Plan 09-08 can take this file lock first, then the advisory lock, and call `stage_run_directory` and `publish_run_directory` with the run directory its own discovery created. It must not use `_most_recent_run_directory`.
- **Residual (D-172):** `read_mailbox.py` and `discover_order.py` take no lock. A concurrent `discover_order.py` can still write under `runs/`.

## Self-Check: PASSED

- All 6 key files exist, and both task commits (`6d16177`, `1a08fd3`) are ancestors of HEAD.
- Full suite: 1552 tests, OK, 0 skipped.
