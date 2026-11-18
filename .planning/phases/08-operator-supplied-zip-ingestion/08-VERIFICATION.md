---
phase: 08-operator-supplied-zip-ingestion
verified: 2026-11-18T06:15:55Z
status: passed
score: 16/16 must-haves verified (4/4 roadmap success criteria)
covered_files:
  - .planning/phases/08-operator-supplied-zip-ingestion/08-01-PLAN.md
  - .planning/phases/08-operator-supplied-zip-ingestion/08-01-SUMMARY.md
  - .planning/phases/08-operator-supplied-zip-ingestion/08-02-PLAN.md
  - .planning/phases/08-operator-supplied-zip-ingestion/08-02-SUMMARY.md
  - .planning/phases/08-operator-supplied-zip-ingestion/08-03-PLAN.md
  - .planning/phases/08-operator-supplied-zip-ingestion/08-03-SUMMARY.md
  - .planning/phases/08-operator-supplied-zip-ingestion/08-04-PLAN.md
  - .planning/phases/08-operator-supplied-zip-ingestion/08-04-SUMMARY.md
  - .planning/phases/08-operator-supplied-zip-ingestion/08-05-PLAN.md
  - .planning/phases/08-operator-supplied-zip-ingestion/08-05-SUMMARY.md
  - discover_order.py
  - ingest_zip.py
  - run_baseline.py
  - tests/test_evidence.py
  - tests/test_inventory_config.py
  - tests/test_operator_zip.py
  - tests/test_operator_zip_cli.py
  - tests/test_operator_zip_differential.py
  - tests/test_provenance.py
  - tests/test_repository_policy.py
  - tests/test_run_baseline.py
  - vicmap.toml
  - vicmap_acquire/config.py
  - vicmap_acquire/download.py
  - vicmap_acquire/evidence.py
  - vicmap_acquire/operator_zip.py
covered_digest: "v4:sha256:25ef2ddf0f1e13ac452d9445c149ec2326e7d17efa1c0109c1d0274a0e37a779"
behavior_unverified: 0
overrides_applied: 0
deferred:
  - truth: "A real operator-zip artifact is staged and published end to end (the staging and publication half of ZIP-04, exercised live)"
    addressed_in: "Phase 9"
    evidence: "Phase 9 SC1: 'processes every eligible order through acquire -> discover -> stage -> publish'. D-147 limits the Phase 8 live proof to discovery; CONTEXT defers staging and publishing non-OK0VUZ orders to Phase 9's batch."
human_verification:
  - test: "Resolve the six flagged prohibitions PROHIB-26 to PROHIB-31. The plan register still marks each `unresolved`, with `verification: null`, from the spec-less probe. The verifier's non-authoritative dispositions and their evidence are in the 'Prohibitions' table of this report."
    expected: "The operator accepts each disposition, or rejects one with a reason. Two need a real decision: PROHIB-28 holds for paths, URLs, Graph IDs, subjects and accepted files, but ignored drop-folder entries are echoed by their bare rendered name by design (D-138, review IN-01). PROHIB-30 holds in substance, but the 08-05-SUMMARY self-check line claims a grep count of 0 that is actually 1, because the line quotes the forbidden term as its grep pattern."
    why_human: "These are judgment-tier must-NOT items with no wired enforcement descriptor. An LLM verdict on a prohibition is non-authoritative and must not be absorbed into a silent pass. Phase 7 resolved PROHIB-20..25 the same way."
  - test: "Decide whether the offline evidence is enough for the five review-fix commits made after the D-147 live proof (753ce29, 650c086, a9de5ec, 3a54a65, f5465af), or whether the drop-folder leg should be re-run live by the operator."
    expected: "Verifier recommendation: accept the offline evidence. The --file success path is unchanged in behaviour. The drop-folder success path gained one precondition (an access(2) W_OK|X_OK check on the drop folder) and was refactored to stream results, and both are exercised through ingest_zip.main on a real filesystem by tests that passed in this run. Phase 9's batch calls the same process_drop_folder, so its own live proof will exercise the post-fix code against the real drop folder."
    why_human: "No live run of the post-fix code exists, and the verifier must not run ingest_zip.py against the real mailbox. Only the operator can authorise that read, or accept the residual risk."
---

# Phase 8: Operator-Supplied Zip Ingestion Verification Report

**Phase Goal:** Operator can supply zips for orders whose download link has expired, accepted only when backed by trusted inbox evidence, so expired orders can still reach the baseline.
**Verified:** 2026-11-18T06:15:55Z
**Status:** human_needed. The code, the offline suite and the recorded live proof support every success criterion. There are two open items. The first is the plan-required human resolution of six flagged prohibitions, two of which carry a qualification. The second is a decision on the narrow live-evidence gap left by the post-proof review fixes.
**Re-verification:** No. This is the initial verification.

## Goal Achievement

### Observable Truths

**Roadmap success criteria (the contract):**

| # | Truth | Status | Evidence |
|---|-------|--------|----------|
| 1 | Operator can supply a zip for a specific order via a CLI argument naming the order ID and file path. | ✓ VERIFIED | **Code:** `ingest_zip.py:156-175`. `--order` plus `--file`, mutually exclusive with `--drop-folder`, `--file` requires `--order`. `operator_zip.ingest_zip_file` (operator_zip.py:675-718) runs the name check, then `_preflight`, then exactly one `inventory_source()`, then `decide`, then `_ingest_accepted`. The source is opened `O_RDONLY` and is never linked, moved or deleted.<br>**Tests (passed in this run):** `IngestFileTracerTest.test_expired_order_zip_is_ingested_then_discovered` (also run alone: OK), `IngestFileCliContractTest` (usage exit 2, pre-scan refusals, run failures), and `test_every_link_is_from_a_temp_inside_artifacts_never_the_source`.<br>**Live (08-05-SUMMARY):** real expired order 1MJGW0. The wrong `--order` exited 1 with `zip_order_id_mismatch` and no scan. `--file` exited 0, and its event's sha256 and byte_count equal sha256sum and stat of the source. The preserved source kept its SHA-256. |
| 2 | Operator can place `Order_<ID>.zip` files in a configured drop folder, and a run picks up files matching flagged (expired) orders. | ✓ VERIFIED | **Code:** `[operator_zips] drop_dir` is optional and absolute. It is loaded by `config.load_operator_zip_config` (config.py:591-644) and refused when it overlaps artifacts/, runs/ or reports/. The tracked vicmap.toml ships only a comment. `process_drop_folder` (operator_zip.py:870-969) uses `os.scandir` in name order. An entry that is not a regular file (checked with `follow_symlinks=False`) or not an exact name is ignored. Every candidate is preflighted, then `inventory_source()` is called once, and only if at least one passed. Each file goes through `decide`, so only expired orders are accepted. The dropped file is unlinked last, only when its dev, inode, size and mtime_ns are unchanged.<br>**Tests:** `DropFolderCliTest.test_four_entry_run_ingests_one_and_leaves_the_rest` (also run alone: OK). It checks the exact event sequence, one scan, the downloadable file refused and kept, the junk and symlink entries ignored, and the expired file moved. Also `VerifiedMoveFailureTest`, `DropFolderLibraryTest`, `DropFolderResultDeliveryTest` and `test_a_drop_dir_overlapping_the_pipeline_directories_is_config_invalid`.<br>**Live (08-05-SUMMARY):** `--drop-folder` exited 0 and printed ignored `name_not_exact`, `operator_zip_ingested` (intake drop_folder, archived_existing true, drop_file_removed true) and summary (1,0,1). The dropped file was gone and the junk file remained. |
| 3 | A supplied zip is accepted only when its order is evidenced by a trusted ready notification already in the inbox and its filename's order ID matches. Otherwise it is rejected with a stated reason. | ✓ VERIFIED | **Code:** `decide` (operator_zip.py:123-177) is pure. A name that is not exact gives `zip_filename_invalid`, and an `--order` that differs gives `zip_order_id_mismatch`. It reads only `InventoryResult.orders`. Untrusted references live in `.informational` and are never consulted. An absent order gives `not_in_inbox`, a duplicate row gives `needs_review`, and downloadable, no-ready and order-issue each give their own reason. An expired row is accepted only with a selected message, a link expiry, no anomalies and notes only in `{earlier_order_issue}`. `newer_unauthenticated_message` gives its own reason (D-150). Anything else fails closed. The evidence is `run_baseline.scan_inventory` (run_baseline.py:66-97), a fresh authenticated scan that writes nothing. Neither ingest_zip.py nor operator_zip.py reads a report file (grep).<br>**Tests:** `tests/test_operator_zip_differential.py`. An independent oracle (no `re`, imports only `decide`, enforced by AST) agrees on 3426 enumerated and 5000 seeded fuzz cases (leak 0, strand 0). 13 real-classification families run through `ingest_zip.main`. 08-02-SUMMARY records 13/13 decision mutants caught.<br>**Live:** 1MJGW0 was accepted only after one live read-only scan. The O365 credential used is read-only but tenant-wide. |
| 4 | An accepted zip is recorded with operator-supplied provenance (distinct from email-download provenance) and its SHA-256, then passes through the same extraction, discovery, staging, and publication guards as an email-downloaded artifact. | ✓ VERIFIED | **Provenance:** `write_provenance_sidecar(source="operator_zip", supplied_at=...)` writes the six-key shape. Email downloads still write the unchanged four-key bytes. `read_provenance_sidecar` (download.py:345-433) accepts the four-key legacy shape, the five-key email shape and the six-key operator shape, and nothing else. The sidecar's `message_fingerprint` is the evidencing ready notification. No paths or original names are stored.<br>**Same guards:** discover_order.py:263-284 reads the sidecar through the same strict reader and passes sha256, byte_count and fingerprint unchanged into extraction. `publish.assemble_summary` (publish.py:1511) re-reads it through the same reader. Stage and publish consume the manifest. A grep finds no branch on `source` in extraction, manifest, discovery, staging or publish. `test_discovery_and_publication_share_the_one_strict_reader` asserts the reader identity.<br>**Tests:** the tracer test asserts manifest provenance == ingest event. `test_the_reader_accepts_the_six_key_operator_shape` and `test_an_operator_write_round_trips_through_the_reader` also pass.<br>**Live:** discovery of 1MJGW0 verified the artifact, extracted 46 members and wrote a manifest with 1 layer. Its provenance equals the operator sidecar.<br>**Note:** live staging and publication of an operator zip are deferred to Phase 9 (D-147). See Deferred Items. |

**Plan must-haves (merged, grouped by plan):**

| # | Truth | Status | Evidence |
|---|-------|--------|----------|
| 5 | 08-01: the offline tracer ingests with one scan, then `discover_order.main` discovers it. The sidecar has the exact six keys. Manifest provenance equals the ingest event. | ✓ VERIFIED | `IngestFileTracerTest.test_expired_order_zip_is_ingested_then_discovered` asserts every listed value, including `factory_calls == 1` and no `.part` left. |
| 6 | 08-01: a downloadable order refuses and writes nothing. The legacy writer bytes are unchanged, and the reader accepts exactly three shapes. | ✓ VERIFIED | `test_downloadable_order_is_refused_and_nothing_is_written`. The test_provenance.py writer and reader shape tests passed (`test_an_operator_zip_write_is_the_exact_six_key_bytes`, the refused-combination matrices). |
| 7 | 08-01: `scan_inventory` is extracted, writes nothing, and `run_inventory_only` delegates to it. | ✓ VERIFIED | run_baseline.py:66-125. `test_scan_inventory_matches_the_report_and_writes_nothing` and `test_run_inventory_only_calls_scan_inventory_exactly_once` passed. |
| 8 | 08-01: the closed vocabulary has the Phase 8 stage and reasons, with hints matching `^[a-z0-9_]+$`. | ✓ VERIFIED | Now 23 stages and 82 reasons (`test_totals_are_23_stages_and_82_reasons`). The plan said 80. The two extra reasons, `zip_drop_dir_not_writable` and `zip_drop_file_not_removed`, come from review fixes 753ce29 and f5465af. This intentionally widens the plan; it does not fall short of it. |
| 9 | 08-02: the independent differential oracle covers the exhaustive set, the fuzz and 13 real families, and the measured mutants are caught. | ✓ VERIFIED | The test file and `ImportIndependenceTest` passed. 3288 structured cases plus filename and edge cases give 3426. 08-02-SUMMARY records 13/13 decision mutants and 7/7 CLI mutants, with a per-mutant table. |
| 10 | 08-02: the `--file` CLI contract covers usage exit 2, pre-scan refusals with no graph call, Graph failures as run failures, a redaction canary, and an import policy that loads no DB or extraction module. | ✓ VERIFIED | `IngestFileCliContractTest` (including `test_no_path_url_graph_id_or_file_name_reaches_output_or_the_sidecar`) and `IngestImportPolicyTest.test_isolated_imports_load_no_forbidden_module` passed. |
| 11 | 08-03: D-137 archives an existing pair (or only the zip, or only the sidecar) into one `superseded-<µs UTC>/`. Every injected crash window loses nothing, and a rerun completes. | ✓ VERIFIED | `_archive_existing` and `_restore_archived` (operator_zip.py:381-457). `ArchiveExistingPairTest` and `CommitPointCrashWindowTest` (14 tests, including the post-review `test_e_*` restore tests and the `test_f_*` link-failure restore tests) passed. Live: step 6 left exactly one superseded directory holding step 4's pair. |
| 12 | 08-03: source checks (symlink, directory, FIFO without blocking, missing, unreadable, inside artifacts/), inclusive ceilings, copy stability and re-hash, the copy re-check, links only from temp, the superseded directory git-ignored, and mutants mA-mH. | ✓ VERIFIED | `SourceChecksTest`, `CeilingsPreflightTest`, `CopyStabilityTest`, `test_every_link_is_from_a_temp_inside_artifacts_never_the_source` and `test_superseded_archive_is_ignored` (real `git check-ignore`) passed. 08-03-SUMMARY records 8/8 mutants. |
| 13 | 08-04: all four loaders tolerate `[operator_zips]`. The shipped toml has no table. The drop_dir refusal matrix and the overlap mutant. | ✓ VERIFIED | tests/test_inventory_config.py (`test_the_shipped_file_has_no_section_and_refuses_as_not_configured`, the overlap test) passed. vicmap.toml:74-82 is a comment only. 08-04-SUMMARY records mutant mL caught. |
| 14 | 08-04: the CLI drop-folder run works end to end, with one scan per run, no scan for an empty or all-ignored folder, and the D-146 exit policy. `process_drop_folder` works with a prebuilt scan for Phase 9. | ✓ VERIFIED | `test_four_entry_run_ingests_one_and_leaves_the_rest`, `test_an_empty_folder_makes_no_scan_and_exits_zero`, `test_a_folder_of_ignored_entries_makes_no_scan_and_exits_zero`, `test_artifact_write_failure_processes_every_file_then_exits_one` and `DropFolderLibraryTest` passed. Since review fix f5465af, a kept drop file is also exit 1 (`test_an_ingested_file_that_cannot_be_deleted_is_a_run_failure`, run alone: OK). |
| 15 | 08-04: the verified move runs in order and safely, run-level refusals touch nothing, and ignored names are rendered safely. Mutants mI-mL. | ✓ VERIFIED | `test_the_drop_file_unlink_is_the_last_action`, `test_an_unlink_failure_reports_the_file_kept_after_the_commit` and the replaced, modified and mtime-changed not-deleted tests passed. So did `_check_drop_dir` (artifacts overlap, symlink, missing; 753ce29 adds not-writable) and the `render_drop_file_name` tests. 08-04-SUMMARY records 4/4 mutants. |
| 16 | 08-05: D-147 live proof. The suite passed with no skips before the checkpoint. The mismatch refused, the `--file` and drop-folder legs passed, discovery only, and the repository digest was unchanged. The credential is recorded as read-only but tenant-wide. | ✓ VERIFIED (recorded live evidence) | 08-05-SUMMARY "D-147 Live Proof" section, accepted as the live evidence per the orchestrator. The operator ran both mailbox scans. The pre and post artifacts/ and runs/ digests are equal (`189f7536…929f`, 104 files). Not re-run (forbidden). See the live-evidence gap analysis below. |

**Score:** 16/16 truths verified (0 present but behaviour unverified).

### Live-Evidence Gap After the Review Fixes

The live proof ran at plan head 1e1fed0 (2026-11-16). Five review fixes landed afterwards. The orchestrator's statement that they change failure paths but not the success path is **mostly but not exactly right**:

| Commit | What changed | On the live-proven success path? |
|--------|--------------|----------------------------------|
| 753ce29 | `_check_drop_dir` now refuses with `zip_drop_dir_not_writable` unless `os.access(drop_dir, W_OK\|X_OK)` passes | **Yes, a new precondition** on every `--drop-folder` run. The live proof's final state was a drop folder owned by the operator account (mode 755) from which the unlink succeeded. access(2) grants W\|X to the owner of such a folder, so the live run would have passed it. |
| 650c086 | Restores the archived pair when `os.link` fails | No. This is the link-failure branch only. |
| a9de5ec | Per-file loop refactored into `_ingest_drop_file`; results streamed via `on_result`; `fingerprint()` computed before the clock read; per-file `internal_failure` containment | **Yes, a restructure** of the drop-folder success path, and a statement reorder on both paths. The fingerprint is the same pure function of the same input. The stdout order for the live folder is the same (`"Order_1MJGW0 (1).zip"` sorts before `"Order_1MJGW0.zip"`, and every event still follows the scan). |
| 3a54a65 | Restores inside `_archive_existing` when a rename fails | No. This is the rename-failure branch only. |
| f5465af | Adds a failure line and exit 1 when `drop_file_removed is False` | No. In live step 6 it was `true`, so nothing changes. |

**Conclusion:** the `--file` success path behaves the same as the one proven live. The drop-folder success path has one new precondition and was restructured. Neither changes the observable success output, and both are exercised through `ingest_zip.main` on a real filesystem by tests that passed in this run. So there is a narrow residual gap: the post-fix code has not been run against the real Graph and the operator's real drop folder. The only environment-sensitive new element is the access(2) result on that folder's filesystem, which may be DrvFs under /mnt/c (D-135). This is recorded as human item 2 with a recommendation to accept the offline evidence. Phase 9's live batch run will exercise the same `process_drop_folder`.

### Deferred Items

| # | Item | Addressed In | Evidence |
|---|------|-------------|----------|
| 1 | Live staging and publication of a real operator-zip artifact | Phase 9 | SC1: "processes every eligible order through acquire → discover → stage → publish". D-147 scopes Phase 8's proof to discovery only. At code level the guards are the same (Truth 4). |

### Required Artifacts

| Artifact | Expected | Status | Details |
|----------|----------|--------|---------|
| `ingest_zip.py` | Thin CLI: `--file`, `--drop-folder`, D-146 exits | ✓ VERIFIED | 251 lines. Wired to `scan_inventory`, `load_operator_zip_config`, `ingest_zip_file` and `process_drop_folder`. |
| `vicmap_acquire/operator_zip.py` | `decide`, preflight, verified copy, archive, drop-folder move | ✓ VERIFIED | 1009 lines, substantive. Imported by ingest_zip.py and exercised by 4 test modules. |
| `vicmap_acquire/download.py` | Sidecar `source`/`supplied_at`, three-shape reader | ✓ VERIFIED | Used by operator_zip.py (writer), discover_order.py and publish.py (reader). |
| `vicmap_acquire/config.py` | `[operator_zips]` loader and validator | ✓ VERIFIED | Used by ingest_zip.py:203. |
| `vicmap_acquire/evidence.py` | `zip_intake` stage, the zip reasons, 3 success events, `render_drop_file_name` | ✓ VERIFIED | 82 reasons, pinned by tests. |
| `run_baseline.py` | `scan_inventory` | ✓ VERIFIED | Called lazily by ingest_zip.py:195. |
| `vicmap.toml` | Comment only, no `drop_dir` | ✓ VERIFIED | Lines 74-82. |
| tests (4 new or extended modules) | Tracer, oracle, crash windows, drop folder | ✓ VERIFIED | `verify.artifacts`: plans 01-04 all passed (15/15). Plan 05 declares no artifacts (exit 66, not applicable). |

### Key Link Verification

| From | To | Via | Status | Details |
|------|----|-----|--------|---------|
| ingest_zip.py | run_baseline.scan_inventory | fresh authenticated scan as evidence | ✓ WIRED | ingest_zip.py:192-200 |
| operator_zip.py | download.write_provenance_sidecar | operator sidecar | ✓ WIRED | operator_zip.py:633 |
| discover_order.py | download.read_provenance_sidecar | same strict reader as publish | ✓ WIRED | discover_order.py:263 |
| differential test | operator_zip.decide only | oracle independence | ✓ WIRED | AST-enforced |
| differential test | run_baseline.scan_inventory | real-classification families | ✓ WIRED | |
| operator_zip.py | report.report_directory_name | superseded naming | ✓ WIRED | operator_zip.py:384 |
| operator_zip.py | artifacts/Order_<ID>.zip | `os.link` from temp | ✓ WIRED | operator_zip.py:622 |
| ingest_zip.py | config.load_operator_zip_config | drop_dir validation | ✓ WIRED | ingest_zip.py:203 |
| ingest_zip.py | operator_zip.process_drop_folder | one scan per run | ✓ WIRED | ingest_zip.py:210 |
| operator_zip.py | drop file unlink after sidecar | verified move | ✓ WIRED | operator_zip.py:1001-1008 |
| ingest_zip.py (live) | scratch `Order_<ID>.provenance.json` | live scan proves the order | ✓ WIRED (live record) | `verify.key-links` cannot see a scratch target, and its pattern lives in evidence.py, not ingest_zip.py. The event is wired via operator_zip.py:257 → evidence.py:1152. The live output is in 08-05-SUMMARY. |
| discover_order.py (live) | scratch manifest.json | unchanged discovery | ✓ WIRED | |

### Data-Flow Trace (Level 4)

| Artifact | Data Variable | Source | Produces Real Data | Status |
|----------|---------------|--------|--------------------|--------|
| ingest_zip.py success event | sha256, byte_count | in-flight hash of the source, re-verified by re-reading the temp copy | Yes | ✓ FLOWING |
| sidecar `message_fingerprint` | `accept.ready_message.graph_message_id` | the selected ready notification in the fresh scan's `OrderInventory` | Yes | ✓ FLOWING |
| `decide` evidence | `inventory.orders` | `run_inventory(graph, policy)` over the live mailbox | Yes (live 1MJGW0) | ✓ FLOWING |
| manifest provenance | sidecar values | `read_provenance_sidecar` → `run_discovery` | Yes (live and tracer test) | ✓ FLOWING |

### Behavioral Spot-Checks

| Behavior | Command | Result | Status |
|----------|---------|--------|--------|
| Full offline suite | `nix develop path:. -c python -m unittest discover -s tests -p 'test_*.py'` | `Ran 1380 tests in 39.364s` then `OK`. No `skipped=` in the log (0 skipped), exit 0 | ✓ PASS |
| --file ingest then discover | `python -m unittest tests.test_operator_zip_cli.IngestFileTracerTest.test_expired_order_zip_is_ingested_then_discovered` | OK | ✓ PASS |
| Drop-folder end to end | `... DropFolderCliTest.test_four_entry_run_ingests_one_and_leaves_the_rest` | OK | ✓ PASS |
| Kept drop file gives exit 1 (post-proof) | `... DropFolderCliTest.test_an_ingested_file_that_cannot_be_deleted_is_a_run_failure` | OK (the three named tests: `Ran 3 tests ... OK`) | ✓ PASS |

No CLI was run against the real mailbox, the real config or the database.

### Probe Execution

Not applicable. The phase declares no `scripts/*/tests/probe-*.sh`. The "prohibition probe" named in the plans is the spec-less flagging probe, not a runnable script.

### Requirements Coverage

| Requirement | Source Plan | Description | Status | Evidence |
|-------------|-------------|-------------|--------|----------|
| ZIP-01 | 08-01, 02, 03, 05 | Supply a zip via CLI order ID and path | ✓ SATISFIED | Truth 1 |
| ZIP-02 | 08-04, 05 | Drop folder, picks up flagged orders | ✓ SATISFIED | Truth 2. Phase 9's batch calls the same `process_drop_folder`. |
| ZIP-03 | 08-01, 02, 04, 05 | Accepted only with trusted ready evidence and a matching name, else a stated reason | ✓ SATISFIED | Truth 3 |
| ZIP-04 | 08-01, 03, 04, 05 | Operator provenance plus SHA-256, then the same guards | ✓ SATISFIED (live staging and publishing deferred to Phase 9) | Truth 4 |

No orphaned requirements. REQUIREMENTS.md maps only ZIP-01 to ZIP-04 to Phase 8.

### Prohibitions (non-authoritative verifier dispositions; human resolution required)

| ID | Statement (short) | Disposition | Evidence |
|----|-------------------|-------------|----------|
| PROHIB-26 | No acceptance on the strength of a report or other local file; only a fresh scan in the same run | Holds | `inventory_source` is bound only to `run_baseline.scan_inventory`. A grep of ingest_zip.py and operator_zip.py finds no report or JSON read; `report_root` is used only for the drop_dir overlap check. `scan_inventory` writes nothing (test passed). Each test asserts `factory_calls == 1`. |
| PROHIB-27 | No delete or overwrite in artifacts/, no `--file` source delete, no drop-file delete before commit | Holds | The only unlinks are the module's own temp (operator_zip.py:647) and the drop file after the sidecar commit and an identity check (863). `os.rename` only moves into or out of the module's own fresh `superseded-*` directory and never renames over an occupied name. `rmdir` removes only an empty directory this call created. `os.link` refuses an existing name. Tests: `test_the_drop_file_unlink_is_the_last_action`, `test_every_link_is_from_a_temp_inside_artifacts_never_the_source`, `CommitPointCrashWindowTest` (14). Live: the preserved source kept its SHA-256. |
| PROHIB-28 | No local path, directory, original filename, URL, subject or Graph ID in the sidecar or any operator output | **Holds with a qualification** | Sidecars and every accepted or refused event carry only closed codes, the order ID, hashes and a 16-hex fingerprint (`test_no_path_url_graph_id_or_file_name_reaches_output_or_the_sidecar` passed). **Qualification:** `zip_drop_file_ignored` echoes an ignored entry's bare name through `render_drop_file_name`, as D-138 requires and as the 08-04 must-have specifies. Free-text names such as `Smith family tax 2025 (final).pdf` still pass the `[A-Za-z0-9_.() -]{1,64}` filter (review IN-01). The operator decides whether D-138's listing outranks this prohibition or wants IN-01's narrowing. |
| PROHIB-29 | No database code, driver import or write in Phase 8 | Holds | A grep of ingest_zip.py and operator_zip.py finds no psycopg, audit, staging or publish import. `test_isolated_imports_load_no_forbidden_module` passed in a fresh interpreter. Live: no DB connection was opened. |
| PROHIB-30 | The O365 credential is never described with the forbidden scope wording | **Holds in substance, with a records defect** | 08-05-SUMMARY says "read-only but tenant-wide". The only occurrence of the forbidden term in that SUMMARY is line 192, which quotes it as a grep pattern; it is not a description. But that same line claims the grep count "prints 0". Measured now, it prints **1**, as it did at d35fef5. The plan asked for the term not to appear even negated. The fix is to reword line 192 so it no longer contains the literal term. This report deliberately avoids the term. |
| PROHIB-31 | No `drop_dir` or `operator_zips` table in the tracked toml; no overlapping drop_dir | Holds | vicmap.toml:74-82 is a comment only. `test_the_shipped_file_has_no_section_and_refuses_as_not_configured` and the overlap tests passed. `_check_drop_dir` is a second guard for artifacts/. Review IN-03: a library caller that skips the loader loses the runs/ and reports/ guard. That is Phase 9's concern. |

### Anti-Patterns Found

| File | Line | Pattern | Severity | Impact |
|------|------|---------|----------|--------|
| (all phase files) | - | TBD/FIXME/XXX/TODO/HACK/placeholder | none found | The debt-marker gate is clear |
| 08-05-SUMMARY.md | 192 | Self-check claims "`grep -c` prints 0"; the measured count is 1 | ⚠️ Warning | The SUMMARY misreports its own check. There is no credential misdescription. Reword the line. |
| vicmap_acquire/evidence.py / operator_zip.py | 717-727 / 816-831 | Ignored drop-folder names echoed (review IN-01) | ℹ️ Info | See PROHIB-28 |
| ingest_zip.py | 114-127 | The "kept drop file = run failure" rule lives only in the CLI renderer (review IN-06) | ℹ️ Info | Phase 9's batch must repeat it when it calls `process_drop_folder` |
| vicmap_acquire/operator_zip.py | 780-813 | `_check_drop_dir` guards only artifacts/ (review IN-03) | ℹ️ Info | Phase 9 must load drop_dir through `load_operator_zip_config` |
| vicmap_acquire/operator_zip.py | 386-413, 626-643 | Documented half-written states (live zip, sidecar archived) recover on rerun (review IN-04, IN-05) | ℹ️ Info | Fails closed: exit 1, drop file kept |

### Human Verification Required

#### 1. Resolve flagged prohibitions PROHIB-26 to PROHIB-31

**Test:** Review the Prohibitions table above. For each item, accept the verifier's disposition, or reject it with a reason.
**Expected:** PROHIB-26, 27, 29 and 31 hold on test evidence that passed in this run (0 skipped). PROHIB-28 needs a decision on whether D-138's echo of ignored drop-folder names is acceptable, or IN-01 should be narrowed first. PROHIB-30 needs a decision on whether to fix 08-05-SUMMARY line 192, whose self-check misreports a count of 0 that is really 1.
**Why human:** these are judgment-tier must-NOT items with no wired enforcement descriptor. An LLM verdict on them is non-authoritative.

#### 2. Accept, or close, the post-proof live-evidence gap

**Test:** Read the "Live-Evidence Gap After the Review Fixes" table. Then either accept the offline evidence for 753ce29 and a9de5ec on the drop-folder success path, or re-run the drop-folder leg yourself under the scratch config. Running it reads the mailbox through the O365 credential, which is read-only but tenant-wide.
**Expected:** if re-run, the same three events and exit 0 as live step 6, and the dropped file is removed.
**Why human:** the verifier is forbidden to run ingest_zip.py against the real mailbox. The new access(2) precondition's behaviour on the real drop folder's filesystem cannot be shown offline.

### Gaps Summary

There are no blocking gaps. All four roadmap success criteria and all twelve grouped plan must-haves are backed by the code as written, by the 1380-test offline suite (OK, 0 skipped), and by the recorded D-147 live proof on real order 1MJGW0.

The status is human_needed for two reasons:
- **The six flagged prohibitions need human resolution, as in Phase 7.** Two of them carry real qualifications: the D-138 name echo against PROHIB-28, and a false self-check count in 08-05-SUMMARY for PROHIB-30.
- **A narrow live-evidence gap.** The review fixes added one precondition to the drop-folder success path and restructured it after the live proof. Offline tests cover both, and the verifier recommends accepting them.

Live staging and publication of an operator zip belong to Phase 9 (deferred, not a gap).

---

_Verified: 2026-11-18T06:15:55Z_
_Verifier: Claude (gsd-verifier)_

## Operator Resolution (2026-11-18)

- **PROHIB-26 to PROHIB-31:** the operator accepted all six verifier dispositions ("Accept all six"). For PROHIB-28 this means D-138's listing of ignored drop-folder entries by bare name is accepted as intended (review IN-01 stays Info). For PROHIB-30, 08-05-SUMMARY line 192 is reworded so it no longer quotes the forbidden term, and its grep count is now 0.
- **Live-evidence gap after the review fixes:** the operator accepted the offline evidence for 753ce29, 650c086, a9de5ec, 3a54a65 and f5465af. Phase 9's live batch runs the same `process_drop_folder` against the real drop folder.
- **D-147 cleanup:** the junk file and the drop folder are deleted. The `/tmp` scratch root and the preserved copy were already gone.
- Both human-verification items are resolved, so the phase status is `passed`.
