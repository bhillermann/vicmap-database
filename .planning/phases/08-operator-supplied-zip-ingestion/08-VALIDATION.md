---
phase: "8"
slug: "operator-supplied-zip-ingestion"
# status lifecycle: draft (seeded by plan-phase) → validated (set by validate-phase §6)
# audit-milestone §5.5 distinguishes NOT-VALIDATED (draft) from PARTIAL (validated + nyquist_compliant: false) (#2117)
status: draft
nyquist_compliant: false
wave_0_complete: false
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
| **Estimated runtime** | about 40 s at HEAD (1221 tests). The live classes run against throwaway `livetest_*` objects and clean up after themselves. |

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

*Status: ⬜ pending · ✅ green · ❌ red · ⚠️ flaky*

---

## Wave 0 Requirements

- [ ] `tests/test_operator_zip.py`: library I/O ordering, crash windows (a failure injected after each commit point), symlink and regular-file handling, archiving an existing pair, drop-folder semantics, and an offline OpenFileGDB end-to-end run
- [ ] `tests/test_operator_zip_differential.py`: the D-148 oracle, its mutants, and the ast import-independence check
- [ ] `tests/test_operator_zip_cli.py`: the CLI contract with a fake graph, exit codes, one event or failure line, and no path, filename or URL in any output
- [ ] Updates to existing tests:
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

- [ ] All tasks have an `<automated>` verify or a Wave 0 dependency
- [ ] Sampling continuity: no 3 consecutive tasks without automated verify
- [ ] Wave 0 covers all MISSING references
- [ ] No watch-mode flags
- [ ] Feedback latency < 60s
- [ ] `nyquist_compliant: true` set in frontmatter

**Approval:** pending
