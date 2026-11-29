---
phase: 10-baseline-completion-report
verified: 2026-11-28T06:28:00Z
status: passed
score: 10/10 must-haves verified
covered_files:
  - .planning/phases/10-baseline-completion-report/10-01-PLAN.md
  - .planning/phases/10-baseline-completion-report/10-01-SUMMARY.md
  - .planning/phases/10-baseline-completion-report/10-02-PLAN.md
  - .planning/phases/10-baseline-completion-report/10-02-SUMMARY.md
  - .planning/phases/10-baseline-completion-report/10-03-PLAN.md
  - .planning/phases/10-baseline-completion-report/10-03-SUMMARY.md
  - .planning/phases/10-baseline-completion-report/10-04-PLAN.md
  - .planning/phases/10-baseline-completion-report/10-04-SUMMARY.md
  - .planning/phases/10-baseline-completion-report/10-05-PLAN.md
  - .planning/phases/10-baseline-completion-report/10-05-SUMMARY.md
  - check_baseline.py
  - tests/test_audit.py
  - tests/test_completion.py
  - tests/test_completion_differential.py
  - tests/test_completion_live.py
  - tests/test_evidence.py
  - tests/test_publish.py
  - vicmap_acquire/audit.py
  - vicmap_acquire/completion.py
  - vicmap_acquire/completion_runtime.py
  - vicmap_acquire/evidence.py
  - vicmap_acquire/publish.py
  - vicmap_acquire/report.py
covered_digest: "v4:sha256:e0496604f180956b5a0a74c1866de8476827e886681b07e8764be671957c180b"
behavior_unverified: 0
overrides_applied: 0
human_verification:
  - test: "Post-fix operator re-run: `python check_baseline.py --config vicmap.dev.toml` (the operator, in their own terminal; the verifier never runs it)."
    expected: "Closing line shows unclassified_mail_count 0 and scan_action not_applicable; 28 orders complete, 0 incomplete; exit code 0. completion.json has result complete, scan_action not_applicable and totals.unclassified_mail 0."
    why_human: "The only live runs (10-05-SUMMARY, report folders 20261127T221043406499Z and 20261127T222629923156Z) pre-date review fixes WR-01 (unclassified allowlisted mail now fails closed), WR-02 (revoke_reader_write action) and WR-03 (reader_login_failed only for a refused login; any other reader connect fault is db_connection_failed with no report). Both live inventory.json files show allowlisted_unrecognised_subject 0, so the WR-01 rule would not have changed those results, but the fixed code has not run against the real mailbox and a real reader login. The verifier must not run operator CLIs against real config. The orchestrator is collecting this result from the operator and will add it below."
  - test: "Optional, low priority: confirm what a refused reader login looks like on the work server's Postgres (its lc_messages setting), for example by asking the operator whether the server's FATAL text is English."
    expected: "A refused reader login on that server is recorded as reader_login_failed. If the server is not English, the check reports db_connection_failed with no report instead, which still exits 1 and never yields a false complete."
    why_human: "The WR-03 classifier recognises a refused login by SQLSTATE class 28 where available, otherwise by English FATAL text (publish.py _is_authentication_failure; review IN-07). Live tests against local Postgres classify the cases correctly (wrong password and missing role are refused logins, a refused TCP connection is not), but libpq connect errors carry no SQLSTATE, so the text match is the working path. Only the operator knows the work server's locale. Safe direction either way."
  - test: "Resolve the flagged prohibitions PROHIB-43 to PROHIB-48 (judgment-tier, status still unresolved in the plans). The verifier's non-authoritative dispositions are in the Prohibitions table below."
    expected: "The operator accepts each disposition or rejects one with a reason. The two that deserve a look are PROHIB-45 (no write or lock while checking: the reader proof runs a zero-row INSERT that is denied or rolled back, which is a write attempt by design) and PROHIB-46 (no path, URL, host, DSN or credential in any output: proven by canary tests and a source scan, not an exhaustive audit of every render path)."
    why_human: "These are judgment-tier must-NOT items with no wired enforcement descriptor. An LLM verdict on a prohibition is non-authoritative and must never be absorbed into a silent pass. Phases 7, 8 and 9 resolved theirs the same way."
---

# Phase 10: Baseline Completion Report Verification Report

**Phase Goal:** Operator can confirm the baseline is complete: every downloadable or expired order has its layers published and readable by `vicmap_reader`.
**Verified:** 2026-11-28T06:28:00Z
**Status:** human_needed. All three roadmap success criteria and the plan must-haves are supported by code I read, tests that passed in my own full-suite run (2076 OK, no skips), my own mutation checks, and the operator's recorded live runs, whose report files I re-read. There are no gaps. Three items remain for the operator: one post-fix live re-run (the live evidence pre-dates the three review fixes), one optional locale confirmation for the WR-03 classifier, and the plan-required resolution of the flagged prohibitions.
**Re-verification:** No. This is the initial verification.

## Goal Achievement

### Observable Truths

**Roadmap success criteria (the contract):**

| # | Truth | Status | Evidence |
|---|-------|--------|----------|
| 1 | The operator can run a completion check after batch and zip-supply iterations, and it states, per order, whether that order's layers are published. | ✓ VERIFIED | **Code:** `check_baseline.py` (117 lines) is a thin CLI. `main` builds the production runtime lazily (`completion_runtime.production_completion_runtime`), calls `completion.run_completion_check`, and renders one `completion_order_checked` line per order plus `completion_check_finished`, only after both report files are written. `run_completion_check` (completion.py:613-707) scans, reads the ledger, proves tables, then decides each in-scope order with the pure `decide_order`. The in-scope set is exactly the scan's `downloadable` and `expired` rows (`in_scope_orders`), and `assemble_completion_report` raises if the entries differ from the scan's in-scope IDs, so no order can be omitted or invented. **Tests (passed in this run):** `tests/test_completion.py` (tracer, ordering, vocabulary, failure paths), `tests/test_completion_live.py` (28 live tests against the local dev database, none skipped). **Live (10-05-SUMMARY; I re-read the files):** `reports/20261127T221043406499Z/completion.json` has `result: complete`, 28 orders, 28 complete, 0 incomplete, 9 informational; every order's `reader_login` is `ok`. The work-server folder `20261127T222629923156Z` reports the same counts. |
| 2 | For every downloadable or expired order confirmed complete, the report reflects that its published tables are readable by `vicmap_reader`, not merely marked published in the audit ledger. | ✓ VERIFIED | **Code:** an order is complete only on the published path (`_table_reason`, completion.py:259-294): a publication marker, a live ordinary table whose OID equals the newest marker's OID (D-187), and a `TableReadProof` from `publish.verify_reader_tables` made through a separate real login as the reader (`_connect_as_reader`, never `SET ROLE`). The proof does a `SELECT ... LIMIT 5`, a Victoria-extent GiST probe on `geom` tables, a zero-row `INSERT` that must raise `InsufficientPrivilege` (PUB-05), and reads `pg_class.reltuples` for a 5% integer comparison against the loaded count (D-186). A proof without a successful login in the same run is never complete (`ReaderLogin.OK` required, commit 9ea0379). The last run's status is never consulted on the published path. **Behavioral evidence (passed in this run):** `test_a_revoked_table_is_published_but_not_readable`, `test_a_wrong_reader_password_is_reader_login_failed`, `test_a_loaded_count_far_from_the_estimate_is_a_mismatch`, `test_a_published_readable_table_is_complete_through_the_cli`, and a live privilege oracle (`has_table_privilege` equals the proof, including granted, revoked, dropped, INSERT-granted). **Live:** I walked both `completion.json` files: all 78 tables across the 28 orders have `marker`, `live_table`, `oid_matches` true, reader `select_ok` true, `write_denied` true, and estimate state `matched`. The ledger claim is therefore backed by a reader login, not only by `outcomes`. |
| 3 | Any order not yet complete (awaiting a zip, blocked by a collision, or failed) is named explicitly, so the operator knows exactly what remains before baseline is reached. | ✓ VERIFIED | **Code:** `_no_delivery_outcome` (completion.py:309-342) maps the newest `run_orders` row to one of `never_processed`, `waiting_for_zip` (supply_zip), `blocked_by_collision` (resolve_target_table_collision, carrying the table and owner order), `failed`, `held_for_review`, `skipped_disk_space`, or `ledger_published_tables_missing`. Published-path failures map to `no_publication_marker`, `table_missing`, `table_replaced_since_publication`, `reader_login_failed`, `select_denied`, `reader_query_failed`, `write_not_denied`, `row_estimate_mismatch`. Every incomplete order carries a closed-vocabulary action; the event and report validators refuse an incomplete order without one. `operator_actions` lists each. **Tests (passed):** the `test_d183_*`, `test_d184_*`, `test_d187_*` unit tests and the 61-test differential suite (every run status and reason, collision table and owner carried). Zero in-scope orders exits 1 (D-189, no vacuous success). **Live:** the live runs had no incomplete order, so the not-complete naming is test-proven (live negative checks on revoke, wrong password, estimate mismatch, lock refusal) and not exercised on the real data. That is the expected live outcome (28 of 28), not a gap. |

**Plan must-haves (merged, beyond the roadmap contract):**

| # | Truth | Status | Evidence |
|---|-------|--------|----------|
| 4 | The check is read-only. It never downloads, stages, publishes, writes an audit or table row, or takes the batch file lock or advisory lock (D-181, PROHIB-45). | ✓ VERIFIED | **Code:** `grep` for `INSERT/UPDATE/DELETE/CREATE/DROP/ALTER/pg_advisory_lock/pg_try_advisory` over `check_baseline.py`, `completion.py` and `completion_runtime.py` found nothing. Ledger reads run through `audit.read_transaction` (read-only, repeatable read); `read_completion_audit` and `read_batch_lock_held` issue SELECT only and never count rows. The only write attempt is the reader's zero-row `INSERT ... WHERE false`, which the reader role is denied and which is rolled back. `tests/test_completion.py::test_there_is_no_write_path_or_lock_acquisition` and `test_the_cli_and_the_verdict_have_no_write_path` are source scans. **Live (passed):** `test_the_check_changes_nothing`. **Operator evidence:** pre-run and post-run snapshots on the local dev database are identical on six items (78 tables, 78 `order_layers`, 28 orders, 118 `publication`, 118 `staging_validation`, no advisory lock). |
| 5 | A held batch advisory lock refuses the check with `batch_lock_held` before the scan, and again after the reader proof, so a mid-publish state is never reported as final (D-190). | ✓ VERIFIED | `run_completion_check` probes `runtime.lock_held()` before `scan()` and after `prove_tables`. The probe reads `pg_locks` passively (`_LOCK_VISIBLE_SQL`) and takes no lock. **Tests (passed, not skipped):** `test_the_probe_sees_a_held_key_only_while_it_is_held`, `test_a_held_batch_lock_refuses_before_the_scan` (the fake graph factory is never called, no report directory appears), `test_a_lock_taken_during_the_scan_refuses_before_the_report`. The tests use a pid-derived key, never the production key. Open info IN-01 (the probe does not filter `pg_locks` by database) fails safe. |
| 6 | Scope and informational orders (D-182, PROHIB-44): only `downloadable` and `expired` orders are decided; `no_ready_notification`, `order_issue` and untrusted references are listed and never counted against completion. Zero in-scope orders is incomplete (D-189). | ✓ VERIFIED | `in_scope_orders` filters on the exact `OrderStatus` type; `decide_order` raises for any other status; `assemble_completion_report` builds `informational.orders` and `untrusted_references` separately and cross-checks entries against the scan. `test_d182_only_downloadable_and_expired_orders_are_decided`, `test_d189_an_empty_verdict_tuple_exits_1`. **Live:** 28 in scope, 9 informational (8 `no_ready_notification`, 1 `order_issue`), 3 untrusted references in `inventory.json`. The plan expected 7 informational; the two extra (74GB9W, K6N7VI) are new orders with no ready email yet, accepted by the operator and informational by design. |
| 7 | Output is closed-vocabulary and redacted: no path, URL, host, DSN, password, sender, subject or Graph ID in stdout, stderr or `completion.json` (RPT-03, PROHIB-46). | ✓ VERIFIED | Every scalar passes an `evidence` validator or a closed set (`_COMPLETION_*`), and the writer refuses non-ASCII. `CompletionFailure` carries only a registered `ReasonCode` value. Vocabulary pins agree with the enums (`Phase10VocabularyTest`; one new reason, `completion_report_write_failed`; 24 stages and 93 reasons). **Tests (passed):** `test_a_complete_run_leaks_nothing`, `test_an_incomplete_run_leaks_nothing`, `test_every_failure_leaks_nothing`, `test_a_wrong_password_is_reader_role_unavailable_without_driver_text`. Not an exhaustive audit of every render path (see Prohibitions). |
| 8 | The verdict logic is proven by an independent differential oracle (project rule for decision logic, D-148 pattern). | ✓ VERIFIED | `tests/test_completion_differential.py` re-derives the rules with its own literal tables; an AST guard (`ImportIndependenceTest`) proves it imports only the functions under test and input record types from `completion`. 61 tests across the live and differential modules passed in my run. **My own mutation check** (scratchpad script, patching `completion` in memory, over the differential and unit modules, 136 tests): baseline 0 failures; ignoring `write_not_denied` gave 9 failures; reader login forced OK gave 1; zeroing the unclassified-mail count in the exit rule gave 9; exiting 0 on an empty verdict tuple gave 9. The oracle bites. The 10-04 SUMMARY records twelve more scratch mutants all caught; I did not re-run those. |
| 9 | Review fix WR-01 (D-189 amended): allowlisted mail the scan could not classify makes the result `incomplete`, exits 1 and adds the scan-wide action `review_unclassified_mail`, even if every order is complete. | ✓ VERIFIED | `completion_exit_code(verdicts, *, unrecognised_subject)` (completion.py:478-492) has no default and fails closed. The report `result` and `scan_action` (report.py), the closing event (`_events_for`) and the event validator (`completion_check_finished` refuses `complete` with a non-zero count, and refuses a count and action that disagree) all carry the rule. The action lives in its own set `_COMPLETION_SCAN_ACTIONS`, so it can never appear on an order line. **Tests (passed):** `test_wr01_unrecognised_subject_mail_exits_one_even_when_all_complete`, `test_wr01_unrecognised_subject_downgrades_an_all_complete_report`, and the differential oracle's own `_oracle_exit`, enumerated against counts 0, 1 and 7. My `ignore_unclassified` mutant is caught by 9 tests. Not yet re-run live (human item 1). |
| 10 | Review fixes WR-02 and WR-03: a writable reader has its own urgent action `revoke_reader_write`; `reader_login_failed` is recorded only for a refused login, and any other reader connect fault aborts with `db_connection_failed`, exit 1, no report. | ✓ VERIFIED | `_PUBLISHED_PATH_ACTIONS[WRITE_NOT_DENIED] = REVOKE_READER_WRITE`, registered in `evidence._COMPLETION_ACTIONS`. `_connect_as_reader` raises the subclass `ReaderLoginRefused` only when `_is_authentication_failure` is true; `completion_runtime.prove_tables` catches the subclass first (data: `ReaderOutcome(FAILED, ())`) and the plain `ReaderRoleUnavailable` raises `CompletionFailure("db_connection_failed")`. The batch's `verify_reader_access` catches the parent and is unchanged. **Tests (passed):** `WritableReaderActionTest`, `test_wr03_only_a_refused_login_is_reader_login_refused` (unit, with refused and not-refused cases), live `test_wr03_a_missing_role_is_a_refused_login`, `test_wr03_an_unreachable_server_is_not_a_refused_login`, `test_a_wrong_reader_password_is_reader_login_failed`, `test_wr03_a_reader_connect_fault_writes_no_report_and_no_login_reason`. The classifier's text fallback is English-only and conservative (an unmatched message becomes a connectivity failure, never the reverse); see human item 2 and review IN-07. |

**Score:** 10/10 truths verified (0 present but behavior-unverified). Every behavior-dependent truth (lock refusal before the scan and after the proof, revoked table reported not readable, wrong password reported as a failed login, read-only operation, fail-closed exit on unclassified mail, connect-fault classification) has a test that exercised it and passed in this run; the live-database ones ran against local Postgres at 127.0.0.1 with none skipped.

### Deferred Items

None. Backlog items 999.5 (database-server disk check) and 999.6 (superseded zip retention) are explicitly out of Phase 10's scope per CONTEXT and are backlog entries, not later milestone phases; nothing Phase 10 owes is deferred to them.

### Required Artifacts

| Artifact | Expected | Status | Details |
|----------|----------|--------|---------|
| `verify.artifacts` for plans 01-04 | The `must_haves.artifacts` of each plan | ✓ VERIFIED | 5/5, 3/3, 2/2, 1/1; all passed. Plan 05 declares no artifacts (live proof). |
| `check_baseline.py` | Thin read-only CLI over the library | ✓ VERIFIED | 117 lines. Lazy runtime import, closed-vocabulary failures to stderr, exit codes from `outcome.exit_code`. |
| `vicmap_acquire/completion.py` | Pure verdict, exit rule, orchestration | ✓ VERIFIED | 707 lines; used by the CLI and the report; no driver import. |
| `vicmap_acquire/completion_runtime.py` | Production seams | ✓ VERIFIED | 200 lines; the CLI's default factory; no SQL, no write path, no call to `batch.production_runtime`. |
| `audit.read_completion_audit`, `audit.read_batch_lock_held` | Read-only snapshot and passive probe | ✓ VERIFIED | SELECT only; wired through `completion_runtime`. |
| `publish.verify_reader_tables`, `ReaderLoginRefused` | Per-table reader proof; refused-login class | ✓ VERIFIED | Wired through `completion_runtime.prove_tables`. |
| `report.assemble_completion_report`, `write_completion_report` | `completion.json` beside `inventory.json` | ✓ VERIFIED | Same atomic link-then-fsync writer as the batch report; refuses to replace an existing file. |
| `evidence.py` Phase 10 vocabulary | Closed sets, two success events, one new reason | ✓ VERIFIED | Pins agree with the enums (tests). |

### Key Link Verification

`verify.key-links` across plans 01-05: all verified except one link in plan 10-05, from `check_baseline.py` to the local dev database. That link names a live action (the operator's run) and has no code-level pattern, so the tool cannot find it; the operator's recorded live runs are its evidence. Not a gap.

| From | To | Via | Status |
|------|----|-----|--------|
| `check_baseline.main` | `completion.run_completion_check` | default runtime factory, lazy import | WIRED |
| `production_completion_runtime` | `audit.read_batch_lock_held`, `audit.read_completion_audit` | loader-side `audit.read_transaction` | WIRED |
| `production_completion_runtime.prove_tables` | `publish.verify_reader_tables` | separate real reader login | WIRED |
| `production_completion_runtime.scan` | `run_baseline.scan_inventory` | unchanged `GraphMailbox` | WIRED |
| `run_completion_check` | `report.write_inventory_report`, `report.write_completion_report` | same `reports/<ts>/` directory (D-188) | WIRED |
| `completion_exit_code` | `totals["unclassified_mail"]` | scan's `allowlisted_unrecognised_subject` | WIRED |

### Data-Flow Trace (Level 4)

| Artifact | Data variable | Source | Produces real data | Status |
|----------|---------------|--------|--------------------|--------|
| `completion.json` orders and tables | `OrderLedger`, `TableLedger` | `order_layers`, `publication`, `staging_validation`, `run_orders` reads in one read-only transaction | Yes; live files list 78 tables, 28 orders, OIDs matching markers | ✓ FLOWING |
| `completion.json` reader entries and estimates | `TableReadProof` | A real `vicmap_reader` login: row read, GiST probe, denied insert, `pg_class.reltuples` | Yes; every live table has `select_ok` and `write_denied` true and estimate `matched` | ✓ FLOWING |
| Order set | `InventoryResult.orders` | `run_baseline.scan_inventory` over the unchanged `GraphMailbox` | Yes; 28 in scope, 9 informational, from the real inbox | ✓ FLOWING |

### Behavioral Spot-Checks

| Behavior | Command | Result | Status |
|----------|---------|--------|--------|
| Whole suite, including live tests on the local dev database (127.0.0.1) | `python -m unittest discover -s tests -p 'test_*.py'` (run once) | `Ran 2076 tests in 84.490s`, `OK`, no skips. The count includes 4 tests from the unrelated untracked `tests/test_wav_copy.py`. | ✓ PASS |
| Live and differential modules, listed | `python -m unittest -v tests.test_completion_live tests.test_completion_differential` | 61 tests, all `ok`, none skipped | ✓ PASS |
| Oracle bite (my own mutants, in memory) | scratchpad `mut.py` over `test_completion_differential` and `test_completion` (136 tests) | baseline 0 failures; four mutants gave 9, 1, 9 and 9 failures | ✓ PASS |
| Live report files agree with the claims | Read `reports/20261127T221043406499Z/completion.json` and `reports/20261127T222629923156Z/completion.json` | Both: result complete, 28/28/0, 9 informational, 78 tables all fully proven, estimates matched, `reader_login` ok | ✓ PASS |
| Working tree unchanged by the suite | `git status --short` | only the two untracked wav_copy files | ✓ PASS |

I did not run `check_baseline.py`, `run_baseline.py` or any other operator CLI, and did not touch the work server or any real data.

### Probe Execution

SKIPPED: Phase 10 declares no `probe-*.sh` scripts in its plans or summaries.

### Requirements Coverage

All plans (10-01 to 10-05) declare `requirements: [RPT-04]`. Nothing in REQUIREMENTS.md maps to Phase 10 without a claiming plan.

| Requirement | Source plans | Description | Status | Evidence |
|-------------|--------------|-------------|--------|----------|
| RPT-04 | 01, 02, 03, 04, 05 | Operator can confirm baseline completion: every downloadable or expired order has its layers published and readable by `vicmap_reader` | ✓ SATISFIED | Truths 1 to 3; live runs 28 of 28 on the dev copy and the work server |
| RPT-03 (cross-cutting, Phase 6) | 01 | No presigned URLs, credentials or unredacted content in the report | ✓ SATISFIED for this phase's outputs | Truth 7 |
| PUB-04 / PUB-05 (reader contract, Phase 4) | 02, 03 | Reader has SELECT and no write privilege; discovery, row access and a spatial query proven as the reader | ✓ SATISFIED as re-confirmed per table | Truth 2: `verify_reader_tables` re-proves select, GiST probe and a denied insert for every published table |

**Orphaned requirements:** none.
**Bookkeeping note:** REQUIREMENTS.md already shows RPT-04 checked and `Complete` in the traceability table. The ROADMAP's Phase 10 entry shows 5/5 plans executed; its top-level checkbox at line 30 is still unchecked. Updating that is for the orchestrator's phase-complete step.

### Prohibitions (non-authoritative, judgment-tier)

The plans carry six distinct must-NOT items (PROHIB-43 to PROHIB-48), each `status: unresolved`, `verification: null`. These are LLM-judge dispositions that need human resolution. None is a silent pass.

| Prohibition | Disposition | Evidence |
|-------------|-------------|----------|
| PROHIB-43: never report complete, or exit 0, from audit-ledger evidence alone | Holds | `_table_reason` requires a marker, matching live OID and a reader proof from a successful login in this run; the differential oracle and my `ignore_login` and `ignore_write` mutants cover it. Review IN-04 (the output validators do not re-check that a complete order has every table readable) is defence in depth, not a live path: `decide_order` cannot produce that state. |
| PROHIB-44: never omit, merge or hide an in-scope order | Holds | `assemble_completion_report` raises if the entries differ from the scan's in-scope IDs; one event line per order. |
| PROHIB-45: no write, grant, revoke, analyse, vacuum or lock of any object or audit row; no batch lock; no download, stage or publish | Holds, with one note | No write path in the check modules (source scans and grep); live `test_the_check_changes_nothing`; operator snapshots identical. Note for the operator: the reader proof runs a zero-row `INSERT` as the reader, which takes a brief row-exclusive table lock and is denied or rolled back. That is the PUB-05 write-denial proof by design, not a data write. |
| PROHIB-46: no path, URL, subject, Graph ID, host, DSN, password or credential in stdout, stderr or `completion.json` | Holds on the paths I read and by tests | Canary tests, closed vocabulary, `from None` on driver errors, ASCII-only writer. Not an exhaustive audit of every render path. |
| PROHIB-47: never run operator CLIs against real config, touch the work server, or touch non-pid-scoped objects | Holds for this verification | The executor's 10-05 record states the executor ran no mailbox call and no CLI; only the operator ran the checks. My own run touched only the local dev database through the test suite. |
| PROHIB-48: never describe the O365 credential as mailbox-scoped | Holds | A grep of the Phase 10 artifacts and code found only the prohibition and CONTEXT statements themselves. The credential is read-only but tenant-wide. |

### Anti-Patterns Found

None blocking. A grep for `TBD`, `FIXME` and `XXX` over every Phase 10 source and test file found no match; no `TODO`, `HACK`, `PLACEHOLDER` or "not yet implemented" in the Phase 10 diff either. No stub, hollow prop or static data flow was found in the paths I read.

Review state: 10-REVIEW.md (iteration 2) is `status: clean` with 0 critical and 0 warning findings; WR-01 to WR-03 fixed (d32706b, bc5b096, 68fec85); IN-06 fixed by hand. Open infos, accepted as notes by the disposition record:

| File | Item | Severity | Impact |
|------|------|----------|--------|
| `vicmap_acquire/audit.py:1408` | IN-01: `pg_locks` probe not filtered by database | Info | Fails safe (spurious `batch_lock_held` at worst) |
| `vicmap_acquire/report.py` | IN-08: `COMPLETION_REPORT_SCHEMA_VERSION` is still 1 although `completion.json` gained required keys `scan_action` and `totals.unclassified_mail`; the live-proof files lack them | Info | No reader of `completion.json` exists yet; flag for the first consumer (OPS-05) |
| `vicmap_acquire/completion.py:482` | IN-09: the WR-01 fail-closed rule has no acknowledgement path; a benign allowlisted message with an unrecognised subject would pin the check at exit 1 for as long as it stays in the scan window | Info (policy trade-off, safe direction) | Both live inventories show `allowlisted_unrecognised_subject` 0 (539 and 537 messages scanned), so none today. Confirmed by human item 1. |
| `vicmap_acquire/publish.py:1243` | IN-07: the refused-login text match is English-only and runs over the whole driver message | Info | Safe direction; human item 2 |
| IN-02 to IN-05 | Docstring overstatement, fingerprint-length abort, validator defence in depth, dead constant | Info | None can produce a false complete |

### Human Verification Required

See the `human_verification` frontmatter list. In short:

1. **Post-fix operator re-run of `python check_baseline.py --config vicmap.dev.toml`.** Expected: `unclassified_mail_count` 0, `scan_action` `not_applicable`, 28 complete, exit 0. The live evidence pre-dates WR-01, WR-02 and WR-03. The orchestrator is collecting the result and will add it below.
2. **Optional: the work server's Postgres message locale,** for the WR-03 classifier. Safe either way.
3. **Resolve the flagged prohibitions** PROHIB-43 to PROHIB-48 (table above).

### Gaps Summary

No gaps. All three roadmap success criteria and the seven plan-level truths are verified against code I read, my own full-suite run (2076 tests, OK, no skips, local dev database only), my own mutation check, and the operator's two recorded live runs, whose `completion.json` files I re-read (28 of 28 complete, 78 tables each proven by a real reader login, estimates matched, read-only proven by identical before and after snapshots). Status is `human_needed` because the three review fixes landed after the live runs and have only unit, fault and local-database live evidence, and because the plan-required prohibition resolutions are still open. The O365 credential used for the live runs is read-only but tenant-wide.

---

_Verified: 2026-11-28T06:28:00Z_
_Verifier: Claude (gsd-verifier)_

## Human Verification Results (operator, 2026-11-30)

Status changed from `human_needed` to `passed` after these results.

| # | Item | Result |
|---|------|--------|
| 1 | Post-fix operator re-run on the local dev copy | **Passed.** `python check_baseline.py --config vicmap.dev.toml` at HEAD 69be9a8: report folder 20261129T212119566365Z, 28 `completion_order_checked` lines all complete with no notes, closing line `order_count` 28, `complete_count` 28, `incomplete_count` 0, `informational_count` 9, `unclassified_mail_count` 0, `scan_action` not_applicable, `untrusted_reference_count` 3, `result` complete, then `exit code: 0`. All five credential variables were set. The O365 credential used for these runs is read-only but tenant-wide. |
| 2 | Work-server Postgres message locale (WR-03 classifier, IN-07) | **Accepted as safe-direction.** A non-English server can only turn a refused reader login into `db_connection_failed` (exit 1, no report), never into a false complete. The 2026-11-27 work-server run logged in as the reader successfully, so the classifier was not exercised there. |
| 3 | PROHIB-43..48 dispositions | **Accepted as recorded** in the Prohibitions table, including PROHIB-45 (the reader's zero-row INSERT is the PUB-05 denial proof and always denied or rolled back) and PROHIB-46 (redaction is test-backed and scan-backed, not an exhaustive audit). The operator was told and raised no objection. |
