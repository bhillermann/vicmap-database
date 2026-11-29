---
phase: 08-operator-supplied-zip-ingestion
plan: 05
subsystem: acquisition
tags: [live-proof, d-147, operator-zip, drop-folder, checkpoint]
status: complete

requires:
  - phase: 08-operator-supplied-zip-ingestion
    provides: 08-01..08-04's ingest_zip.py (--file and --drop-folder), the evidence decision, verified copy, D-137 archive, operator sidecar and verified move
provides:
  - "D-147 live proof: real expired order 1MJGW0 ingested with --file and through the drop folder under a scratch config, then discovered by the unchanged discover_order.py"
  - "Repository artifacts/ and runs/ shown unchanged by equal before and after listing digests"
affects: [09-batch-orchestrator]

actuals:
  tokens: 2930
  tasks: 2
  commits: 0

plan_head_before: 1e1fed02c59b4fc18ec6e584235b2e6e1959ebe9
plan_head_after: 1e1fed02c59b4fc18ec6e584235b2e6e1959ebe9
commits: 0

tech-stack:
  added: []
  patterns:
    - "Live proof under a scratch config root with its own artifacts/, runs/ and reports/, fenced by before and after listing digests of the repository trees"

key-files:
  created:
    - .planning/phases/08-operator-supplied-zip-ingestion/08-05-SUMMARY.md
  modified: []

key-decisions:
  - "The operator's original sat inside the drop folder, so a byte-identical preserved copy was made first and used as the --file source. The drop-folder leg then consumed the operator's own file through the verified move."
  - "The operator ran both mailbox-reading commands (steps 4 and 6) after the executor's authorised attempt was refused by the Claude Code permission system."
  - "Finding: a drop_dir the operator account cannot write to (root-owned, mode 755) blocks placing files and the D-136 delete. Phase 9 operator guidance should say the drop folder must be writable by the account running ingest_zip.py."

patterns-established:
  - "Every `nix develop path:. -c` run prints the shellHook banner on stdout, so a CLI's stdout contract is checked with that line filtered out"

requirements-completed: [ZIP-01, ZIP-02, ZIP-03, ZIP-04]

duration: "about 4h 45m wall time on 2026-11-16, most of it waiting on the operator; Task 1 ran on 2026-11-10"
completed: 2026-11-16
---

# Phase 8 Plan 05: D-147 Live Proof Summary

**Real expired order 1MJGW0 (1,552,992 bytes, SHA-256 2469ed31e8edae4b…) went through `--file` and then the drop folder, each after one live read-only Inbox scan. The unchanged `discover_order.py` then discovered one layer (`catchments_cma100`). The repository's artifacts/ and runs/ were left byte-for-byte as they were, and no database was touched.**

## Performance

- **Task 1:** 2026-11-10. The full suite took about 53 s.
- **Task 2:** 2026-11-16, from 04:46Z to 09:30Z. The two scans took 1:54.78 and 2:10.51; most of the rest was waiting on the operator.
- **Tasks:** 2 of 2.
- **Files:** this SUMMARY only. No tracked code, test or config file changed.

## Pre-checkpoint snapshot

Taken 2026-11-10 at HEAD 1e1fed0, before any live step.

- Full suite: `nix develop path:. -c python -m unittest discover -s tests -p 'test_*.py'` exited 0 with `Ran 1357 tests in 37.059s`, and the final line is exactly `OK`. The log has no `skipped` and no `FAILED`.
- Snapshot command: `find artifacts runs -printf '%p %s %T@\n' 2>/dev/null | LC_ALL=C sort | sha256sum`
- Snapshot digest: `189f7536829f35bd093ab24212791c0cf155761a551c631e26898706882b929f`
- Files under artifacts/ and runs/ (`find artifacts runs -type f | wc -l`): 104. The listing has 121 entries, counting directories.
- `git status --porcelain -- vicmap_acquire tests '*.py'` printed nothing.

## D-147 Live Proof

**Order:** 1MJGW0, one of the nine expired orders whose ready mail arrived on 2026-08-19, chosen by the operator.

**Zip:** SHA-256 starts `2469ed31e8edae4b`; 1552992 bytes.

**Who ran what.** The operator chose the order, supplied the zip and approved the drop folder.
- The executor ran steps 1-3 and 5-9 (step 5 adapted, see below). None of them reads the mailbox or touches a database.
- The operator ran the two mailbox-reading commands, step 4 (`--file`) and step 6 (`--drop-folder`), personally.
- The executor's attempt to run step 4 under the authorisation the coordinator passed on was refused by the Claude Code permission system before it started. No mailbox read happened in that attempt.

**Starting state.**
- The operator had already placed the zip in the drop folder. Before step 6 the folder held exactly one entry, `Order_1MJGW0.zip`.
- Before any ingest, the executor made a byte-identical preserved copy (same SHA-256). That copy was the `--file` source for steps 3 and 4.

**Scratch config.**
- It is the repository's vicmap.toml with exactly two changes:
  - `allowed_order_ids = ["1MJGW0"]`;
  - an `[operator_zips]` table naming the approved drop folder.
- The offline load check printed `('1MJGW0',) … scratch config ok`.
- artifacts/, runs/ and reports/ all resolved inside the scratch root.

**Step 3: wrong order ID, no mailbox.** Exit 1, and ingest_zip.py wrote nothing to stdout. Exactly one stderr line:

```
{"event":"failure","hint":"pass_the_order_id_named_in_the_file_name","order_id":"1MJGW0","reason":"zip_order_id_mismatch","stage":"zip_intake"}
```

**Step 4: `--file`, one read-only scan, operator-run.** Exit 0, empty stderr, real 1:54.78:

```
{"archived_existing":false,"byte_count":1552992,"event":"operator_zip_ingested","intake":"file","message_fingerprint":"dc58796063b11650","order_id":"1MJGW0","sha256":"2469ed31e8edae4bb07ffca6ef37fc30460106d2ddb3cf191071cbd7a5d1fdb8","source":"operator_zip","supplied_at":"2026-11-16T05:36:45.461691+00:00"}
```

The sha256 and byte_count equal sha256sum and stat of the source.

**Step 5: drop folder setup.**
- `Order_1MJGW0.zip` was already in the drop folder, with its SHA-256 unchanged, so it was not copied over.
- Only the junk file `Order_1MJGW0 (1).zip` was created: 10 bytes, `not a zip\n`.
- The first attempt failed with permission denied, because the drop folder was root-owned with mode 755. The operator fixed the ownership (it now belongs to the operator account, still mode 755) and created the junk file.

**Step 6: `--drop-folder`, one read-only scan, operator-run.** Exit 0, empty stderr, real 2:10.51:

```
{"event":"zip_drop_file_ignored","name":"Order_1MJGW0 (1).zip","reason":"name_not_exact"}
{"archived_existing":true,"byte_count":1552992,"drop_file_removed":true,"event":"operator_zip_ingested","intake":"drop_folder","message_fingerprint":"dc58796063b11650","order_id":"1MJGW0","sha256":"2469ed31e8edae4bb07ffca6ef37fc30460106d2ddb3cf191071cbd7a5d1fdb8","source":"operator_zip","supplied_at":"2026-11-16T09:28:39.880020+00:00"}
{"accepted_count":1,"event":"zip_drop_folder_processed","ignored_count":1,"refused_count":0}
```

Afterwards the executor checked the following:
- The drop folder holds only `Order_1MJGW0 (1).zip`. The verified move removed the operator's dropped file and left the junk file in place (D-136, D-138).
- The scratch artifacts/ holds the new `Order_1MJGW0.zip` and its `Order_1MJGW0.provenance.json` (supplied_at 09:28:39Z). It also holds exactly one `superseded-20261116T092839880020Z` directory, containing step 4's pair (supplied_at 05:36:45Z) (D-137).
- All three zips have SHA-256 `2469ed31…fdb8`: the live artifact, the superseded one and the preserved copy.
- The preserved copy still has its original SHA-256, so the bytes the operator supplied survive outside the drop folder (D-134).

**Step 7: discovery only, no mailbox, no database.** Exit 0:

```
{"byte_count":1552992,"event":"artifact_verified","order_id":"1MJGW0","sha256":"2469ed31e8edae4bb07ffca6ef37fc30460106d2ddb3cf191071cbd7a5d1fdb8"}
{"event":"archive_extracted","member_count":46,"order_id":"1MJGW0","run_path_fingerprint":"7bd3211fee2d2e9d","total_byte_count":1851263}
{"companion_count":2,"event":"manifest_completed","layer_count":1,"manifest_sha256":"c42af736993149f177eddfa17d0e0ba335fe2e8f9a1982dfad1e581739610945","order_id":"1MJGW0","run_path_fingerprint":"7bd3211fee2d2e9d","target_tables":["catchments_cma100"]}
```

- Target tables: `catchments_cma100`. Layer count: 1.
- The manifest's provenance matches the operator sidecar: message_fingerprint `dc58796063b11650` and artifact_sha256 `2469ed31…fdb8`.

**Step 8: repository unchanged.**
- The snapshot digest before (2026-11-10) and after (2026-11-16) is the same:
  - before: `189f7536829f35bd093ab24212791c0cf155761a551c631e26898706882b929f`
  - after: `189f7536829f35bd093ab24212791c0cf155761a551c631e26898706882b929f`
- There are 104 files, as before.
- `git status --porcelain` listed only this SUMMARY.

**Credential.** The O365 credential used for both scans is read-only but tenant-wide.

**Phase boundary.** Staging and publishing 1MJGW0 wait for Phase 9 (D-147). Only `ingest_zip.py` and `discover_order.py` ran. No database connection was opened, and `stage_order.py` and `publish_order.py` were not run.

**Cleanup (step 10).** Deferred at the coordinator's instruction. The scratch root, the preserved copy and the junk file in the drop folder are all left in place until the operator decides.

## Deviations from Plan

**1. [Rule 3 - Adapted to operator setup] The original zip was already inside the drop folder**
- **Found during:** Task 2, step 1.
- **Issue:** Under the plan, DROP did not exist yet and the operator's original stayed outside it. Here the operator's only copy sat in DROP, so step 6's verified move would delete it.
- **Fix:** This follows the coordinator's instructions, which came from the operator.
  - The "drop absent" check was skipped.
  - A byte-identical preserved copy was made and used as the `--file` source.
  - Step 5 created only the junk file.
  - After step 6 the preserved copy's SHA-256 was re-checked.
- **Files modified:** none tracked.

**2. [Authorisation] The executor's step 4 attempt was refused by the permission system**
- **Found during:** Task 2, step 4.
- **Issue:** The permission system does not accept authorisation passed on by another agent as the user's own consent.
- **Fix:** The executor stopped and returned a checkpoint. The operator then ran steps 4 and 6 personally.

**3. [Finding] A root-owned drop folder blocks the drop-folder flow**
- **Found during:** Task 2, step 5.
- **Issue:** The drop folder was root-owned with mode 755, so the operator account could not create files in it. The same permission is needed for the D-136 delete.
- **Behaviour with such a folder:** by the 08-04 design, step 6 would still ingest the file but report `drop_file_removed` false and keep the file.
- **Fix:** The operator fixed the ownership. No code change: the behaviour already fails safe.
- **Follow-up:** Phase 9 operator guidance should say the drop folder must be writable by the account running ingest_zip.py.

**4. [Observation] The nix develop banner goes to stdout**
- `nix develop path:. -c` prints "Entering development environment for vicmap-database" on stdout. The CLIs' own stdout contract was checked with that line removed.

**5. [Observation] The session scratchpad was cleared between sessions**
- The saved suite log and snapshot listing from 2026-11-10 were lost. Their digest and counts were already in this SUMMARY, and the after-check re-ran the same command.

**Total deviations:** 5 (1 adaptation, 1 authorisation route, 1 finding, 2 observations). **Impact on plan:** none on scope. Every expected event and count was observed.

## Issues Encountered

None beyond the deviations above.

## Next Phase Readiness

- ZIP-01 to ZIP-04 are proven on a real DataShare delivery and a live ready notification.
- Phase 9 can call `process_drop_folder` for expired orders and record `origin='operator_zip'` rows. Staging and publishing 1MJGW0 belong there.

## Self-Check: PASSED

- This SUMMARY exists, with `## Pre-checkpoint snapshot` and `## D-147 Live Proof`, two equal 64-hex digests and the exact credential sentence. No other line describes the credential's scope.
- The plan's Task 2 verify printed `d147 1MJGW0 ok`. It checks:
  - one operator_zip artifact, with a valid sidecar;
  - exactly one superseded pair;
  - manifest provenance equal to the sidecar.
- The plan base 1e1fed0 is an ancestor of HEAD. This plan has no task commits by design (files_modified is empty).
