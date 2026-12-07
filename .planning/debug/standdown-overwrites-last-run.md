---
status: diagnosed
trigger: "UAT Test 2 / gap G-11-2a (review warning WR-01): A cycle that stands down on the held .scheduled.lock never writes last-run.json or standing.json; only the lock holder records state"
created: 2026-12-07T00:00:00Z
updated: 2026-12-07T00:00:00Z
goal: find_root_cause_only
bug_class: Bohrbug (deterministic; the interleaving variants are deterministic given the order of the two processes' writes)
---

## Current Focus

hypothesis: CONFIRMED. run_cycle routes the RunLockHeld(.scheduled.lock) verdict through the same _conclude as every other verdict, and _conclude calls scheduled_state.read_last_success + write_last_run unconditionally. Nothing in _conclude knows whether the caller owns .scheduled.lock.
test: temp-dir reproduction with fake runner (four scenarios, see Evidence)
expecting: n/a (done)
next_action: return ROOT CAUSE FOUND to caller (diagnosis only; no source or test edits)

reasoning_checkpoint:
  hypothesis: "A process that failed to take .scheduled.lock still rewrites last-run.json because run_cycle sets verdict=_STOOD_DOWN (scheduled.py:1383-1384) and falls through to _conclude (1406), whose read_last_success (1453) and write(verdict) (1473) have no ownership gate; the design comment (module docstring lines 128-130, research Pitfall 10, D-200) deliberately accepted this on the false premise that 'the holder's later write wins'."
  confirming_evidence:
    - "Reproduced: failed/exit-1 last-run.json + held .scheduled.lock -> second run_cycle exit 0, file now outcome skipped_lock_held, failure_codes []"
    - "Reproduced: stand-down injected between holder's last-run.json write and lock release -> holder exit 1 but file on disk is skipped_lock_held/exit 0"
    - "Reproduced: stand-down read_last_success, holder advanced last_success, stand-down wrote -> last_success regressed to the stale value"
  falsification_test: "If the fix gates the write on RunLockHeld only and Scenario A still flips the file, the hypothesis (write is the sole mutation path) is wrong"
  fix_rationale: "Only the holder of .scheduled.lock may mutate last-run.json; a stand-down by definition is not the holder. Skipping the write (and the read) removes all three failure modes at once; the single run_finished line already carries the stand-down in the journal (D-206)."
  blind_spots: "Did not exercise the real packaged binary or systemd timer overlap (forbidden here); .batch.lock start-up stand-down intentionally left as is (see Evidence 6) pending caller decision."
  candidate_causes:
    - "code: unconditional state write in _conclude for the lock-not-held verdict (CONFIRMED)"
    - "config/environment: scheduler overlap (timer fires while a long run holds the lock; D-203 has no per-step timeout) is the trigger condition, not a defect"
  and_gate: "no. The unconditional write alone is sufficient for all three symptoms; the overlap is just the trigger."

## Symptoms

expected: When run_cycle cannot take .scheduled.lock it prints its single run_finished line (outcome skipped_lock_held, exit 0) but does NOT replace last-run.json or standing.json; the holder alone owns those files.
actual: A stood-down second invocation overwrites the holder's last-run.json without the lock, masking a prior failure (reviewer reproduced: failed/exit-1 last-run.json on disk + scheduled lock held -> second run_cycle returned 0 and left outcome=skipped_lock_held) and racing the holder's final write / lost update on last_success.
errors: None reported
reproduction: UAT Test 2 (code-review finding WR-01, reproduced by the reviewer)
started: Discovered during code review of phase 11; user chose to fix during UAT

## Eliminated

- hypothesis: "standing.json is also overwritten on a .scheduled.lock stand-down"
  evidence: "_execute (the only caller of read_standing / advance_standing / write_standing) is never entered when RunLockHeld is caught at scheduled.py:1383. The .batch.lock stand-down returns _STOOD_DOWN at scheduled.py:1297, before read_standing (1305) and _advance_standing_files (1326). Reproduction scenarios A and B: standing.json byte-identical. Existing tests NoStandingTouchOnStandDownTest pin this for both locks."
  timestamp: 2026-12-07

## Evidence

- timestamp: 2026-12-07
  checked: vicmap_acquire/scheduled.py run_cycle (1342-1417)
  found: "RunLockHeld at 1383 sets verdict = _STOOD_DOWN with lock = None; control then skips _execute (verdict is not None) and reaches `return _conclude(...)` at 1406 unconditionally. RunLockUnavailable (1385) and the config-root-not-a-dir preflight_failed (1377) take the same route with lock None."
  implication: "The stand-down and the lock-owning verdicts are indistinguishable by the time _conclude runs; there is no ownership signal."

- timestamp: 2026-12-07
  checked: scheduled.py _conclude (1434-1496)
  found: "Line 1453 `previous_success = scheduled_state.read_last_success(config_root)` and 1473 `write(verdict)` -> scheduled_state.write_last_run run for every verdict. Only the StateWriteFailed/Exception handlers are conditional. The run_finished emit (1479) is independent of the write."
  implication: "Root cause location. The write can be skipped without touching the run_finished emission."

- timestamp: 2026-12-07
  checked: Reproduction script (scratchpad, temp dirs, fake runner that raises if invoked; no real step script, no real repo tree)
  found: |
    A) prior failed (exit 1, db_connection_failed) + .scheduled.lock held -> stand-down exit 0, last-run.json becomes skipped_lock_held/exit_code 0/failure_codes [] : prior failure masked. standing.json byte-identical.
    B) prior failed + .batch.lock held at start-up -> last-run.json becomes skipped_lock_held (this process DOES hold .scheduled.lock). standing.json byte-identical.
    C) stand-down injected after holder's last-run.json write but before holder's lock release -> holder exit 1, file on disk afterwards skipped_lock_held/exit 0 : holder's real result lost.
    D) stand-down read_last_success (L0), holder wrote advanced L1, stand-down wrote -> last_success regressed from L1 (2026-12-05) to L0 (2026-12-04), outcome skipped_lock_held : lost update.
  implication: "All three review sub-claims (masking, lost final record, lost last_success update) are real and share one cause."

- timestamp: 2026-12-07
  checked: Baseline test run `python -m unittest tests.test_scheduled tests.test_run_scheduled tests.test_scheduled_state`
  found: "241 tests OK (pytest is not installed in the dev shell; use unittest)."
  implication: "Current suite is green because it pins the buggy behaviour; see Resolution.tests_to_change."

- timestamp: 2026-12-07
  checked: Design provenance - 11-CONTEXT D-200, 11-RESEARCH Pitfall 10, scheduled.py module docstring 125-130, 11-VERIFICATION line 156
  found: "D-200: 'If .scheduled.lock or .batch.lock is held when the cycle starts ... last-run.json records the outcome skipped_lock_held'. Pitfall 10 reasoned only about the interleaving where the loser writes first and the holder's later write wins, and dismissed the reverse because 'the loser's write happens right after its failed lock attempt' - which ignores that the holder may have already finished writing and not yet released, and ignores the masking of a prior record during a long (no per-step timeout, D-203) holder run."
  implication: "This is a design-level defect in a documented decision, not an implementation slip; D-200 (scheduled-lock half) and Pitfall 10 need to be amended with the fix."

- timestamp: 2026-12-07
  checked: A1 mid-cycle batch_lock_held skip path (classify_step scheduled.py:770-778; aggregate 924)
  found: "A step whose only output is batch_lock_held at exit 1 returns a 'skipped' StepResult -> aggregate -> completed_with_skips/0, advance False. It runs inside _execute, i.e. after this process took .scheduled.lock, and is persisted by _conclude (and standing via _advance_standing_files) by the holder. It never sets verdict=_STOOD_DOWN and is on a different lock (.batch.lock) from a step child's perspective."
  implication: "A fix gated solely on the RunLockHeld branch for .scheduled.lock leaves A1 byte-for-byte unchanged: completed_with_skips, last_success not advanced, state still written by the .scheduled.lock holder."

- timestamp: 2026-12-07
  checked: Start-up .batch.lock probe stand-down (scheduled.py:1295-1297) vs the user's truth
  found: "Gap G-11-2a truth is scoped to .scheduled.lock. The .batch.lock probe stand-down is performed by the .scheduled.lock holder, so it cannot race another scheduled cycle; it still rewrites last-run.json as skipped_lock_held (scenario B), which can mask a prior failure while a hand-started ingest/baseline holds .batch.lock. 11-VERIFICATION line 156 lumps both. Existing test test_a_held_batch_lock_at_start_up_stands_the_cycle_down pins the write."
  implication: "Out of scope for the stated gap; recommend leaving as is, and flag as a separate decision (masking only, no race)."

- timestamp: 2026-12-07
  checked: Other behaviour that must not change
  found: "RunLockUnavailable (scheduled.py:1385) writes a `failed` / scheduled_lock_unavailable record (test_a_symlink_at_the_scheduled_lock_path_is_refused_and_untouched asserts last_run()['outcome'] == 'failed'); config-root-not-a-dir -> preflight_failed with a write that fails by design and yields state_write_failed (scheduled.py:1373-1377). These are not 'held' and must keep writing."
  implication: "The gate must key on RunLockHeld for the scheduled lock only, not on `lock is None`."

## Resolution

root_cause: |
  run_cycle (vicmap_acquire/scheduled.py:1383-1384) turns RunLockHeld on .scheduled.lock into verdict = _STOOD_DOWN with lock = None, then calls the shared _conclude (1406), which unconditionally reads last_success (1453) and atomically replaces last-run.json (1473, via scheduled_state.write_last_run). _conclude has no notion of lock ownership, so a process that does not own .scheduled.lock performs an unguarded read-modify-write of the file the holder owns. Consequences (all reproduced): (1) a prior failed/exit-1 record is replaced by an exit-0 skipped_lock_held record for the entire duration of a long holder run (D-203: no per-step timeout); (2) a stand-down landing between the holder's final write and its lock release replaces the holder's real result; (3) its stale last_success read can regress the holder's advanced last_success (lost update). The module docstring (lines 128-130), D-200 and research Pitfall 10 documented this as accepted ("the holder's later write wins"), which only holds for one of the interleavings. standing.json is NOT affected: _execute is never entered on a scheduled-lock stand-down.
fix: (not applied - diagnosis only; see Suggested Fix Direction in the return block)
verification: (n/a)
files_changed: []
tests_to_change: |
  tests/test_run_scheduled.py LockStandDownTest: _assert_stood_down (shared by the .scheduled.lock and .batch.lock tests) asserts last-run.json == skipped_lock_held, must be split: .scheduled.lock case asserts last-run.json byte-identical to the seeded success; .batch.lock case keeps current assertions. test_a_stand_down_with_no_previous_file_has_a_null_last_success is a .scheduled.lock case that reads last_run(); must assert the file does not exist (and keep a .batch.lock variant for null last_success).
  tests/test_scheduled.py NoStandingTouchOnStandDownTest.test_a_scheduled_lock_stand_down_leaves_the_file_alone: goes through cycle_at -> cycle_with -> self.last_run(), which raises FileNotFoundError once no file is written; call scheduled.run_cycle directly (as test_a_preflight_failure_leaves_the_file_alone does) or seed a last-run.json; the `document["standing_actions"] == []` assertion must go.
  New regression tests: prior failed last-run.json survives byte-identically and exit stays 0 with one run_finished last line; absent last-run.json stays absent with no .tmp left; no call to write_last_run/read_last_success on stand-down; deterministic interleaving (stand-down fired from inside the holder's _emit_run_finished) leaves the holder's failed record; guards that .batch.lock start-up stand-down, A1 completed_with_skips (last_success not advanced, state written) and RunLockUnavailable -> failed record are unchanged.
