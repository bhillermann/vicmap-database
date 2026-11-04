---
phase: 06-inbox-inventory-classification-and-report
plan: 06
subsystem: inbox-inventory
tags: [inventory, cli-contract, closed-vocabulary, exit-codes, inv-06, redaction, live-verification, link-retention]

requires:
  - phase: 06-01
    provides: "run_baseline.py --inventory-only tracer, FakeGraph test approach"
  - phase: 06-04
    provides: "report.py: InventoryReportWriteFailed, report_directory_name, write_inventory_report"
  - phase: 06-05
    provides: "run_inventory with per-message dispositions and per-order classification"
  - phase: 06-07
    provides: "trusted_authserv_ids and the mx.microsoft.com origin shape"
provides:
  - "Stage.INVENTORY_REPORT, ReasonCode.INVENTORY_REPORT_WRITE_FAILED and BATCH_PROCESSING_NOT_IMPLEMENTED in the closed vocabulary (22 stages, 60 reasons)"
  - "SuccessEvent.inventory_report_written: the single stdout line of a successful inventory-only run"
  - "run_baseline.py final contract: optional --inventory-only with a closed-vocabulary refusal (D-98), InventoryRunOutcome, exit 0 whenever scan and write succeed (D-103), fetch failures write nothing (D-102), write failure is a hard failure (D-104)"
  - "INV-06 enforced structurally (ast import checks) and at runtime (download, HTTP, database and subprocess tripwires)"
  - "End-to-end redaction proof over the report bytes, stdout and stderr"
  - "Live end-of-phase run, operator-verified 2026-11-04, and D-109 (15-day link retention)"
affects: [phase-09-processing-loop, phase-10, backlog-999.3]

actuals:
  tokens: 11100
  tasks: 2
  commits: 4
plan_head_before: c4c52c533c74669f813b2d5695cdc565f5079f3a
plan_head_after: 9b1ed2d7aa79f50bc37f9543ff784c19717a869a
commits: 4

tech-stack:
  added: []
  patterns:
    - "Refusal before any I/O: the missing-flag path returns before config read, graph construction or filesystem access"
    - "One clock reading per run feeds the report time, the event time and the directory name"
    - "Success event built only from validated fields (directory-name regex, counts, UTC timestamp); it carries no path, order ID, message identity or URL"

key-files:
  created: []
  modified:
    - vicmap_acquire/evidence.py
    - tests/test_evidence.py
    - run_baseline.py
    - tests/test_run_baseline.py
    - vicmap.toml
    - tests/test_inventory_config.py

key-decisions:
  - "D-109 (operator, 2026-11-04): DataShare download links are valid for 15 days; [inventory] link_retention_days ships as 15, replacing the D-107 7-day assumption"
  - "RPT-01 and RPT-02 are withheld at plan close: their layers, target tables, last-published delivery and collisions halves are not_yet_known placeholders until Phases 9 and 10"
  - "Exit 0 whenever the scan and write succeed, however many orders need action (D-103); only closed-vocabulary failures exit 1"

patterns-established:
  - "Inventory run failures live in evidence.py (run-level), while per-message and per-order classification facts stay in inventory.py"

requirements-completed: [INV-06]

duration: two executor sessions plus the live check on 2026-11-04
completed: 2026-11-04
status: complete
---

# Phase 6 Plan 06: Final Inventory-Only CLI Contract and End-of-Phase Live Check Summary

**`run_baseline.py --inventory-only` now has an exit-code-exact, closed-vocabulary contract, cannot reach download or database code, leaks nothing through the report or either stream, and its live run against the real inbox was verified by the operator on 2026-11-04.**

## Performance

- **Duration:** two executor sessions (code, then this close-out) plus the live check run by the orchestrator with the operator present.
- **Tasks:** 2 of 2, both `type="auto"` with `tdd="true"`. Task 2 ended in a human-check, now VERIFIED.
- **Files:** 4 modified by the plan commits (`vicmap_acquire/evidence.py`, `tests/test_evidence.py`, `run_baseline.py`, `tests/test_run_baseline.py`), 2 more by the operator-driven D-109 commit (`vicmap.toml`, `tests/test_inventory_config.py`).
- **Tests:** full suite `python -m unittest discover` ran 949 tests, OK, re-checked at close-out against HEAD `9b1ed2d`.

## Accomplishments

- **Vocabulary (Task 1).** `Stage.INVENTORY_REPORT`, `ReasonCode.INVENTORY_REPORT_WRITE_FAILED` (hint `review_the_report_directory_then_rerun_inventory`) and `ReasonCode.BATCH_PROCESSING_NOT_IMPLEMENTED` (stage configuration, hint `rerun_with_inventory_only`). Totals went from 21 stages and 58 reasons to 22 and 60; the vocabulary stays total and every stage stays reachable. `SuccessEvent.inventory_report_written` validates the directory name against `[0-9]{8}T[0-9]{12}Z`, the three counts and a UTC timestamp, and renders exactly event, report_directory, report_file, the counts and scan_reference_time. `Phase06VocabularyTest` also pins the InventoryNote/ReasonCode value equalities and `InventoryReportWriteFailed.code`.
- **CLI contract (Task 2).**
  - D-98: without `--inventory-only` the command exits 1 with one stderr line before reading config, constructing a graph or touching the filesystem.
  - D-100: a successful run prints one `inventory_report_written` line after the write returns.
  - D-102: auth, mailbox-access and scan failures exit 1 with `graph_auth_failed`, `mailbox_access_failed` or `graph_scan_failed`, print nothing on stdout and create no directory under `reports/`.
  - D-103: exit 0 whenever scan and write succeed, even when every order needs action.
  - D-104: a report write failure exits 1 with `inventory_report_write_failed` and leaves no `inventory.json`.
  - `run_inventory_only` returns a frozen `InventoryRunOutcome`, so `main` never re-reads the file. The clock is read exactly once.
- **INV-06 enforcement.** An ast check proves `run_baseline.py`, `inventory.py`, `report.py`, `subjects.py` and `expiry.py` import none of `download`, `staging`, `publish`, `extraction`, `discovery`, `manifest`, `psycopg`, `requests` or `subprocess`. A full fake-inbox run still exits 0 with `download_artifact`, `requests.Session.request`, `psycopg.connect` and `subprocess.run` patched to raise.
- **Redaction (RPT-03).** Canary strings in message IDs, subjects, MIME bodies, unsigned URL paths, X-Amz-Signature values and a Safe Links wrapper never appear in the report bytes, stdout or stderr. The report bytes are ASCII.

## Live End-of-Phase Verification (2026-11-04)

Run by the orchestrator with the operator present. The O365 credential used (`O365_AUTH_ID`, `O365_AUTH_SECRET`, `TENANT_ID`) is read-only but tenant-wide; it is not scoped to the `automations@` mailbox. The run is read-only in the sense that it issues only Graph reads and no write. Nothing was downloaded and no database was opened.

**Step 1 (no flag).** `run_baseline.py` exited 1 with the single stderr line `{"event":"failure","hint":"rerun_with_inventory_only","reason":"batch_processing_not_implemented","stage":"configuration"}`, no stdout and no new `reports/` directory. PASS.

**First `--inventory-only` run (7-day retention).** Exit 0 in 127 s; 412 messages, 35 orders (downloadable 14, expired 14, no_ready_notification 6, order_issue 1), 26 operator actions, 3 informational rows. On review the operator stated that DataShare links are valid for 15 days. This produced D-109, and `link_retention_days` was changed to 15 in `dd9282b`.

**Final run (15-day retention).**

| Measure | Value |
|---|---|
| Exit code / runtime | 0 / 103 s |
| stdout | exactly one line, event `inventory_report_written`, order_count 35, operator_action_count 21, informational_count 3 |
| stderr | empty |
| messages_scanned | 413 |
| link_retention_days / expiry_margin_seconds | 15 / 3600 |

Status counts: downloadable 19, expired 9, no_ready_notification 6, order_issue 1 (total 35).

Operator actions (21): `supply_zip` 9 (one per expired order, all being the nine 2026-08-19 one-offs), `follow_up_no_ready_notification` 6, `review_ready_message_anomaly` 5, `review_order_issue` 1.

Informational (3): `untrusted_sender` 2 (the DEECA 2026-08-20 cancellation naming E5H4XZ and L8I5KJ), `origin_unauthenticated` 1 (the 2026-09-02 `dmarc=bestguesspass` mail for 2LOGVX).

Redaction scan: no URLs, subjects, message IDs or `X-Amz` in the report; senders appear only masked; the report is pure ASCII; `reports/` is git-ignored and `git status` was clean. A close-out read of the saved report confirmed the later-phase fields (`layers`, `target_tables`, `last_published_delivery`, `load_status`) and `collisions` are `not_yet_known` placeholders.

**Operator response: VERIFIED.**

The downloadable/expired split rests on the 15-day retention assumption now fixed by D-109 (operator knowledge, not a measurement). Phase 9 measures it against real downloads.

### Deviations from the checkpoint's expectations (all explained and accepted by the operator)

- **35 orders rather than 33.** Confirmation-only orders now get rows.
- **E5H4XZ is `order_issue`, not `no_ready_notification`.** It has an issue email and no ready mail, so D-94 applies. The bulk package failed in processing and was re-ordered in smaller packages. The order is cancelled.
- **L8I5KJ is `no_ready_notification`.** It is cancelled.
- **Four Safe Links August orders** (1WE8VC, CQG0IV, EL490I, KR5EWW) are `candidate_ambiguous` (D-108), as designed.
- **SFVT7C is `order_id_mismatch`.** Per the operator it is a phantom: a one-off `Your order #SFVT7C` ready mail whose zip belongs to 93UG5K, which has newer correctly structured deliveries. The fail-closed handling is correct.
- **The nine August one-offs** are already held by the operator as zips, so their `supply_zip` actions are noise until backlog 999.3 lets the operator mark them resolved.

## Task Commits

1. **Task 1: run-failure vocabulary and inventory_report_written event** - `8af08df` (feat)
2. **Task 2: final inventory-only CLI contract, INV-06 enforcement, end-to-end redaction** - `4aaee9f` (feat)

Operator-driven commits made by the orchestrator after Task 2 (not plan commits, but inside the measured range `c4c52c5..9b1ed2d`):

3. `dd9282b` fix(06): ship 15-day link retention per operator (D-109). `vicmap.toml` `link_retention_days` 7 to 15 with an explanatory comment, the shipped-value assertions in `tests/test_inventory_config.py` updated, and D-109 added to `06-CONTEXT.md`.
4. `9b1ed2d` docs: backlog 999.3 operator-resolved inventory orders (ROADMAP.md only).

**Plan metadata:** the final `docs(06-06)` commit that adds this file, STATE.md, ROADMAP.md and REQUIREMENTS.md. It is not counted in `commits: 4`, which was measured before it was made.

## Verification Evidence (prior executor, carried forward)

- 949 tests OK after Task 2, and again at close-out.
- Five mutation checks plus a loosened report-directory regex were all caught by the new tests.

## Decisions Made

- D-109: 15-day link retention (see key-decisions).
- Requirement judgement at close (below): INV-06 complete; RPT-01 and RPT-02 withheld; RPT-03 was already complete and the live scan re-confirms it.

## Requirements Judgement

| Requirement | Decision | Reason |
|---|---|---|
| INV-06 | Complete | Inventory-only mode performs INV-01..05 and writes the report. Live run verified. Download and database code are unreachable structurally (ast) and at runtime (tripwires). The PROHIB-15 edge probe stays flagged for manual review, as the plan said. |
| RPT-03 | Already complete (06-04) | The live report and both streams contain no URL, subject, message ID, `X-Amz` or unmasked sender. Nothing to change. |
| RPT-01 | Withheld | The wording asks for "layers, target tables, status, and last-published delivery" "after each run". Classification and status are delivered. Layers, target tables and last-published delivery are `not_yet_known` placeholders, and non-inventory runs print `batch_processing_not_implemented`. |
| RPT-02 | Withheld | The "orders needing a zip (with the evidencing message)" half is delivered and live-verified. The "collisions to resolve" half is `not_yet_known` until Phase 9 (BATCH-04). Calling it complete in Phase 6 would claim a capability the report cannot yet show. |

RPT-01 and RPT-02 are listed only under Phase 6 in the ROADMAP, while Phases 9 and 10 do not list them. This is a traceability gap: someone must re-home or explicitly close the remaining halves when Phase 9 fills the placeholders.

## Deviations from Plan

### Auto-fixed Issues

**1. [Rule 1 - Bug] Unwritable-root test replaced**
- **Found during:** Task 2
- **Issue:** the planned test of a write failure by making the report root unwritable is unreliable (permissions differ by environment).
- **Fix:** an exclusive-mkdir collision on the microsecond-named directory induces the failure instead.
- **Files modified:** `tests/test_run_baseline.py`
- **Commit:** `4aaee9f`

### Directed updates

**2.** Two `InventoryTracerEndToEndTest` assertions were updated as the plan directed (the missing-flag test moved from argparse exit 2 to the closed-vocabulary exit 1; the `InventoryRunOutcome` return adaptation).

### Process deviations

**3. [Process] No RED run for either task.** Implementation was written before the tests, so there is no failing-test run on record. Mutation checks were used as the substitute: five mutants of the new code and a loosened report-directory regex, all detected. This is weaker evidence than a RED run. The mutants were chosen by the author of the code, so they share its blind spots.

**4. [Process] Tests ran with plain `python`** rather than `nix develop path:. -c python`. The suite is pure stdlib plus the project's installed dependencies; the outcome (949 OK) is the same.

### Operator-driven deviation

**5. D-109 changed a shipped default after Task 2.** The plan did not anticipate that the operator would correct the retention assumption during the live review. The change is in `dd9282b` (config value, test assertions, CONTEXT decision) and is not a plan commit. The live numbers above are from the final 15-day run.

## Auth Gates

None. Credentials came from opnix as planned.

## Known Stubs

None in the code. The report's `not_yet_known` fields (`layers`, `target_tables`, `last_published_delivery`, `load_status`, `collisions`) are intentional placeholders per 06-CONTEXT.md and resolve in Phases 9 and 10. They are the reason RPT-01 and RPT-02 are withheld.

## Threat Flags

None. No new network endpoint, auth path or trust-boundary file access was introduced; the plan reduced surface by adding tripwires.

## Deferred / Open Items

- **PROHIB-15 edge probe** (INV-06, unclassified): stays flagged for manual review, as the plan stated.
- **Backlog 999.3**: the operator can mark orders as resolved (cancelled E5H4XZ and L8I5KJ, phantom SFVT7C, the nine held August zips). Until then these rows continue to appear in `operator_actions`.
- **RPT-01 / RPT-02**: see the judgement above.

## Self-Check: PASSED

- All six modified files exist, and both plan commits (`8af08df`, `4aaee9f`) and the two operator-driven commits (`dd9282b`, `9b1ed2d`) are ancestors of HEAD.
- `git rev-list --count c4c52c5..HEAD` measured 4 at write time, matching `commits: 4`.
- Full suite at HEAD: 949 tests OK.
