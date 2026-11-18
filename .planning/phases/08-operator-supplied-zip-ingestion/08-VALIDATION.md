---
phase: "8"
slug: "operator-supplied-zip-ingestion"
# status lifecycle: draft (seeded by plan-phase) → validated (set by validate-phase §6)
# audit-milestone §5.5 distinguishes NOT-VALIDATED (draft) from PARTIAL (validated + nyquist_compliant: false) (#2117)
status: validated
nyquist_compliant: true
wave_0_complete: true
created: "2026-11-10"
---

# Phase 8 — Validation Strategy

> Per-phase validation contract for feedback sampling during execution.

---

## Test Infrastructure

| Property | Value |
|----------|-------|
| **Framework** | `unittest` (stdlib), Python 3.14.7 |
| **Config file** | none (discovered through the `tests/` package) |
| **Quick run command** | `nix develop path:. -c python -m unittest tests.test_operator_zip tests.test_operator_zip_differential tests.test_operator_zip_cli tests.test_provenance tests.test_evidence tests.test_inventory_config -v` |
| **Full suite command** | `nix develop path:. -c python -m unittest discover -s tests -p 'test_*.py'` |
| **Estimated runtime** | about 60 s at HEAD (1380 tests, 0 skipped). The live classes run against throwaway `livetest_*` objects and clean up after themselves. |

*Never use `python3 -I -m unittest tests.<module>`: it fails with `ModuleNotFoundError` (measured in Phase 7).*

---

## Sampling Rate

- **After every task commit:** run the quick command for the modules touched.
- **After every plan wave:** run the full suite command.
- **Before `/gsd-verify-work`:** the full suite must be green, and the D-147 live checkpoint must be recorded.
- **Max feedback latency:** 60 seconds

---

## Per-Task Verification Map

*The planner fills in this table, one row per task: Task ID, Plan, Wave, Requirement, Threat Ref, Secure Behavior, Test Type, Automated Command, File Exists, Status.*

| Task ID | Plan | Wave | Requirement | Threat Ref | Secure Behavior | Test Type | Automated Command | File Exists | Status |
|---------|------|------|-------------|------------|-----------------|-----------|-------------------|-------------|--------|
| 08-01-T1 | 08-01 | 1 | ZIP-01, ZIP-03, ZIP-04 | T-08-01, T-08-03, T-08-04 | Acceptance only from a fresh scan_inventory (never reports/); a downloadable order is refused and nothing is written; the operator sidecar flows into the manifest discover_order writes | tracer, e2e CLI + discovery (IngestFileTracerTest), vocabulary (Phase08VocabularyTest, OperatorZipEventTest) | `nix develop path:. -c python -m unittest tests.test_operator_zip_cli tests.test_evidence tests.test_provenance tests.test_run_baseline tests.test_manifest tests.test_discovery_tracer -v` | ❌ W0 (test_operator_zip_cli.py new) | ✅ green |
| 08-01-T2 | 08-01 | 1 | ZIP-04 | T-08-02 | Exactly three readable sidecar shapes; email-download bytes unchanged; discovery and publication share the strict reader; scan_inventory writes no report | unit (OperatorProvenanceSidecarTest, ScanInventoryExtractionTest) | `nix develop path:. -c python -m unittest tests.test_provenance tests.test_run_baseline tests.test_manifest tests.test_download tests.test_operator_zip_cli -v` | ✅ (extends existing files) | ✅ green |
| 08-02-T1 | 08-02 | 2 | ZIP-03 | T-08-07, T-08-08 | decide agrees with an independent oracle: leak 0, strand 0 over 3426 exhaustive and 5000 fuzz cases; all nine families exercised; ast import independence | differential oracle | `nix develop path:. -c python -m unittest tests.test_operator_zip_differential -v` | ❌ W0 (new) | ✅ green |
| 08-02-T2 | 08-02 | 2 | ZIP-03 | T-08-07, T-08-09 | Thirteen real-classification inboxes decide as the oracle says through ingest_zip.main; mutants m1-m13 measured as caught | differential, e2e via fake graph | `nix develop path:. -c python -m unittest tests.test_operator_zip_differential tests.test_operator_zip_cli -v` | ❌ W0 (new) | ✅ green |
| 08-02-T3 | 08-02 | 2 | ZIP-01 | T-08-10, T-08-11 | Exit codes 0/1/2; one line per outcome; no path, filename, URL or Graph ID in output or the sidecar; no database or process module in the import graph | CLI contract, canary, isolated-import tripwire | `nix develop path:. -c python -m unittest tests.test_operator_zip_cli -v` | ✅ (after 08-01) | ✅ green |
| 08-03-T1 | 08-03 | 2 | ZIP-01, ZIP-04 | T-08-16, T-08-17 | An existing pair is archived to superseded-<UTC>, never overwritten; every injected commit-point failure loses nothing; superseded-* is git-ignored | library I/O, crash-window injection, git check-ignore | `nix develop path:. -c python -m unittest tests.test_operator_zip tests.test_repository_policy tests.test_operator_zip_cli -v` | ❌ W0 (test_operator_zip.py new) | ✅ green |
| 08-03-T2 | 08-03 | 2 | ZIP-01, ZIP-04 | T-08-12, T-08-13, T-08-14, T-08-15 | Symlink, FIFO, contained and malformed sources and over-ceiling zips are refused before any scan; only the stable, re-hashed, re-checked copy commits; the source is never hard-linked | library I/O, boundary values, seam patches | `nix develop path:. -c python -m unittest tests.test_operator_zip tests.test_operator_zip_cli tests.test_operator_zip_differential -v` | ✅ (after 08-03-T1) | ✅ green |
| 08-04-T1 | 08-04 | 3 | ZIP-02, ZIP-03, ZIP-04 | T-08-19, T-08-20, T-08-21, T-08-23 | Every loader tolerates [operator_zips]; the shipped file has none; a drop-folder run ingests only expired exact names with one scan, deletes only those, and exits per D-146 | config regression, e2e CLI (DropFolderCliTest) | `nix develop path:. -c python -m unittest tests.test_inventory_config tests.test_operator_zip_cli tests.test_operator_zip tests.test_operator_zip_differential tests.test_discovery_config tests.test_run_baseline -v` | ✅ (extends existing files) | ✅ green |
| 08-04-T2 | 08-04 | 3 | ZIP-02 | T-08-18, T-08-19, T-08-22 | drop_dir can never equal, contain or sit inside artifacts, runs or reports (mutant mL); verified-move failures keep the file; deletion happens last and only for the identical file; Phase 9 reuse with a prebuilt scan | config matrix, library I/O, call-order spy | `nix develop path:. -c python -m unittest tests.test_inventory_config tests.test_operator_zip tests.test_operator_zip_cli tests.test_operator_zip_differential tests.test_origin_config tests.test_discovery_config -v` | ✅ (after 08-04-T1) | ✅ green |
| 08-05-T1 | 08-05 | 4 | ZIP-01, ZIP-02, ZIP-03, ZIP-04 | T-08-24 | Full suite green with no skips before any live step; repository artifacts/ and runs/ fingerprinted | full suite, read-only snapshot | `nix develop path:. -c python -m unittest discover -s tests -p 'test_*.py'` | ✅ | ✅ green |
| 08-05-T2 | 08-05 | 4 | ZIP-01, ZIP-02, ZIP-03, ZIP-04 | T-08-24, T-08-25, T-08-26, T-08-27, T-08-28 | A real expired order's zip goes through --file and the drop folder under a scratch config, then discovery only; repository trees unchanged; no database touched; credential described as read-only but tenant-wide | manual, blocking-human (D-147), plus a scratch-state check | `nix develop path:. -c python -c "...d147 check in 08-05-PLAN.md Task 2..."` (prints `d147 <ORDER> ok`) | n/a (scratch, cleaned up) | ✅ green (D-147 recorded in 08-05-SUMMARY: `d147 1MJGW0 ok`) |

*Status: ⬜ pending · ✅ green · ❌ red · ⚠️ flaky*

---

## Wave 0 Requirements

- [x] `tests/test_operator_zip.py`: library I/O ordering, crash windows (a failure injected after each commit point), symlink and regular-file handling, archiving an existing pair, drop-folder semantics, and an offline OpenFileGDB end-to-end run
- [x] `tests/test_operator_zip_differential.py`: the D-148 oracle, its mutants, and the ast import-independence check
- [x] `tests/test_operator_zip_cli.py`: the CLI contract with a fake graph, exit codes, one event or failure line, and no path, filename or URL in any output
- [x] Updates to existing tests:
  - `tests/test_evidence.py`: vocabulary totals, the expected dict, and stage reachability
  - `tests/test_inventory_config.py`: `[operator_zips]` is tolerated by every loader
  - `tests/test_provenance.py`: the new sidecar shapes, and legacy sidecars read as `email_download`
  - `tests/test_run_baseline.py`: the scan extraction keeps its tripwires

---

## Manual-Only Verifications

| Behavior | Requirement | Why Manual | Test Instructions |
|----------|-------------|------------|-------------------|
| Real expired-order zip ingested with `--file` and through the drop folder, then discovered (D-147) | ZIP-01..ZIP-04 | Needs the operator's real zip of a 2026-08-19 order, plus a fresh inbox scan using the read-only but tenant-wide O365 credential | Write a scratch config naming that order, with its own `artifacts/` and `runs/`. Run `ingest_zip.py --config <scratch> --order <ID> --file <zip>`, then `--drop-folder`. Run `discover_order.py --config <scratch>` and confirm the manifest. No database is touched. |

---

## Validation Sign-Off

- [x] All tasks have an `<automated>` verify or a Wave 0 dependency
- [x] Sampling continuity: no 3 consecutive tasks without automated verify
- [x] Wave 0 covers all MISSING references
- [x] No watch-mode flags
- [x] Feedback latency < 60s
- [x] `nyquist_compliant: true` set in frontmatter

**Approval:** validated 2026-11-18

---

## Validation Audit 2026-11-18

| Metric | Count |
|--------|-------|
| Gaps found | 0 |
| Resolved | 0 |
| Escalated | 0 |

- Every task has an automated command, and every referenced test file exists. The union of the per-task modules (13 modules) ran 503 tests, OK. The full suite ran 1380 tests, OK, 0 skipped.
- The review fixes (753ce29, 650c086, a9de5ec, 3a54a65, f5465af) added 23 tests across test_operator_zip, test_operator_zip_cli and test_evidence. Each has a recorded revert-mutant check in 08-REVIEW-FIX.md.
- The manual-only D-147 item ran live on 2026-11-16 (order 1MJGW0). The operator accepted the offline evidence for the post-proof fixes on 2026-11-18.
