---
phase: 06-inbox-inventory-classification-and-report
verified: 2026-11-04T03:00:00Z
status: passed
score: 5/5 must-haves verified
covered_files:
  - .gitignore
  - .planning/phases/06-inbox-inventory-classification-and-report/06-01-PLAN.md
  - .planning/phases/06-inbox-inventory-classification-and-report/06-01-SUMMARY.md
  - .planning/phases/06-inbox-inventory-classification-and-report/06-02-PLAN.md
  - .planning/phases/06-inbox-inventory-classification-and-report/06-02-SUMMARY.md
  - .planning/phases/06-inbox-inventory-classification-and-report/06-03-PLAN.md
  - .planning/phases/06-inbox-inventory-classification-and-report/06-03-SUMMARY.md
  - .planning/phases/06-inbox-inventory-classification-and-report/06-04-PLAN.md
  - .planning/phases/06-inbox-inventory-classification-and-report/06-04-SUMMARY.md
  - .planning/phases/06-inbox-inventory-classification-and-report/06-05-PLAN.md
  - .planning/phases/06-inbox-inventory-classification-and-report/06-05-SUMMARY.md
  - .planning/phases/06-inbox-inventory-classification-and-report/06-06-PLAN.md
  - .planning/phases/06-inbox-inventory-classification-and-report/06-06-SUMMARY.md
  - .planning/phases/06-inbox-inventory-classification-and-report/06-07-PLAN.md
  - .planning/phases/06-inbox-inventory-classification-and-report/06-07-SUMMARY.md
  - run_baseline.py
  - vicmap.toml
  - vicmap_acquire/candidates.py
  - vicmap_acquire/config.py
  - vicmap_acquire/evidence.py
  - vicmap_acquire/expiry.py
  - vicmap_acquire/inventory.py
  - vicmap_acquire/origin.py
  - vicmap_acquire/report.py
  - vicmap_acquire/subjects.py
covered_digest: "v4:sha256:c889f5ebde96f0286b32960da8c7b7c0c39569878a5195ce8dd3c36a91c43013"
behavior_unverified: 0
overrides_applied: 0
human_verification: []
human_verification_resolved:
  - item: "PROHIB-15 / INV-06 edge-probe item"
    resolution: "Operator accepted the deterministic evidence (AST import scan, loaded-module probe of run_baseline, runtime tripwires on download_artifact, requests.Session.request, psycopg.connect and subprocess.run) as sign-off, 2026-11-04."
---

# Phase 6: Inbox Inventory, Classification and Report Verification Report

**Phase Goal:** Operator can scan the entire `automations@` inbox, see every trusted order classified into one of four states, and receive one redacted report, including an inventory-only mode that performs no downloads or database writes, so the operator can start gathering zips for expired orders while later phases are built.
**Verified:** 2026-11-04
**Status:** passed (zero gaps; the PROHIB-15 item was accepted by the operator on 2026-11-04)
**Re-verification:** No, initial verification

## Goal Achievement

The goal is achieved. I started from the assumption that it was not, and found no failed truth, no stub, no unwired artifact and no debt marker. The one residual item is the PROHIB-15 flag, which the plan itself required to go to manual review.

### Observable Truths (ROADMAP success criteria)

| # | Truth | Status | Evidence |
|---|-------|--------|----------|
| 1 | Whole-inbox scan with no lookback and no allowlist; order IDs from trusted, authenticated subjects; both ready formats recognised; confirmation, order-issue and unrelated mail never treated as deliveries | VERIFIED | `inventory.py:256` iterates `graph.iter_message_metadata(INVENTORY_CUTOFF_UTC)`, a fixed 2000-01-01 UTC cutoff. `config.py:87` `InventoryRunConfig` has no `lookback_days` or `allowed_order_ids` field. `subjects.py:45-78` holds four anchored `fullmatch` templates (two ready formats, confirmation, order-issue), ASCII-only, ambiguity fails closed. Only `MessageKind.READY` builds a link candidate (`inventory.py:337`). Unrecognised allowlisted subjects are counted and never fetched (`:287-293`, test `test_unrecognized_allowlisted_subjects_are_ignored_and_never_fetched`). |
| 2 | Latest trusted ready notification per order, deterministic tie-break; four classifications; offline age-based expiry (D-107) | VERIFIED | Per-order `_OrderAccumulator`/`_classify_order` (`:463-561`), key `(received UTC, graph message id)` mirrors `Candidate.selection_key`. Statuses are exactly the four-member `OrderStatus` enum. `expiry.py` imports only `re`, `datetime` and `urllib.parse`: no network. `received + retention`, with `min(base, signed)` so a signed parameter can only shorten (`expiry.py:146`). Behaviour tests exist and pass: `test_each_order_selects_its_own_newest_ready_message`, `test_issue_newer_than_ready_wins`, `test_ready_newer_than_issue_wins_and_notes_the_earlier_issue`, `test_equal_time_issue_and_ready_are_ordered_by_message_id`, `test_each_defect_in_the_newest_message_falls_back_visibly`, `test_fallback_to_an_expired_older_message_reports_expired_with_visible_fallback`. |
| 3 | Untrusted-sender order references are informational only and never drive processing | VERIFIED | `inventory.py:267-285`: sender not in the allowlist goes to `informational`, `continue`, with no accumulator touched and no MIME fetch. Tests `test_deeca_notice_gives_one_informational_row_per_order_from_metadata_only`, `test_untrusted_sender_using_an_exact_ready_subject_changes_no_order`, `test_order_with_only_untrusted_or_failed_mail_has_no_row`. Live report: E5H4XZ and L8I5KJ appear as `untrusted_sender` informational rows and have no order row driven by them. |
| 4 | Inventory-only mode: full scan, classification and report, with no download and no DB load | VERIFIED | `run_baseline.py` imports no download, database or publish module. `InventoryOnlyNoSideEffectsTest` runs an AST import scan, a loaded-module probe and a full run with `download_artifact`, `requests.Session.request`, `psycopg.connect` and `subprocess.run` all patched to raise; it exits 0. I ran `python3 run_baseline.py` with no flag: exit 1, one `batch_processing_not_implemented` line, no new `reports/` directory (still 10). |
| 5 | One redacted report listing every order's classification and outstanding operator actions, after every run including inventory-only | VERIFIED | `report.py` `assemble_inventory_report` routes every scalar through `evidence` validators. I read the latest local report `reports/20261104T020319380902Z/inventory.json`: ASCII only; zero matches for `http(s)://`, `X-Amz`, `AAMk`, `Subject`, `Order_`; senders masked (`G**********k@deeca.vic.gov.au`); `reports/` is git-ignored (`.gitignore:27`). Content matches the orchestrator's live numbers exactly: 416 scanned; 35 orders (19 downloadable, 9 expired, 6 no_ready_notification, 1 order_issue); `allowlisted_unrecognised_subject` 0; 21 operator actions (supply_zip 9, follow_up_no_ready_notification 6, review_ready_message_anomaly 5, review_order_issue 1); 3 informational rows. |

**Score:** 5/5 ROADMAP success criteria verified, 0 present-but-behavior-unverified. The operator reviewed the live per-order breakdown against their own knowledge and verified it (E5H4XZ and L8I5KJ cancelled; SFVT7C a phantom of 93UG5K; the August one-offs already held).

### Required Artifacts

| Artifact | Expected | Status | Details |
|----------|----------|--------|---------|
| `run_baseline.py` | Fifth CLI, `--inventory-only`, closed-vocabulary refusal and exit contract | VERIFIED | 184 lines. Refuses before any config read when the flag is absent. Maps `AcquisitionFailure`, `GraphFailure`, `InventoryReportWriteFailed` to exit 1. Success event rendered only after the report is written. |
| `vicmap_acquire/inventory.py` | Scan, per-message disposition, per-order classification | VERIFIED | 561 lines, substantive, wired from `run_baseline`. |
| `vicmap_acquire/report.py` | Redacted assembly and atomic exclusive write | VERIFIED | 372 lines. Exclusive `mkdir`, temp file, fsync, `os.replace`, ASCII refusal, cleanup on failure. |
| `vicmap_acquire/subjects.py` | Template classifier plus informational extraction | VERIFIED | 146 lines, stdlib only. |
| `vicmap_acquire/expiry.py` | Offline age-based expiry | VERIFIED | 178 lines, stdlib only. |
| `vicmap_acquire/origin.py` | RFC 8601 authserv-id fix (D-106), D-112 | VERIFIED | No cutoff symbols remain (review iteration 3 grep; tests pass). |
| `vicmap.toml`, `.gitignore` | `[inventory]` section with 15-day retention, `reports/` ignored | VERIFIED | `trusted_authserv_ids` present; `git check-ignore` confirms `reports/`. |

### Key Link Verification

| From | To | Via | Status |
|------|----|-----|--------|
| `run_baseline.main` | `run_inventory` | `run_inventory_only` builds `InventoryPolicy` from config | WIRED |
| `run_inventory` | `verify_authenticated_origin` | `OriginPolicy` incl. `trusted_authserv_ids`; failure becomes an informational row (D-95) | WIRED |
| `run_baseline` | `assemble_inventory_report`, `write_inventory_report` | report written before `SuccessEvent.inventory_report_written` | WIRED |
| `_classify_ready` | `url_policy.allowed_https_target` | WR-06: link must pass the `[download]` host and prefix policy | WIRED |
| `report._operator_action_rows` | `inventory.required_actions` | single source of actions | WIRED |

### Data-Flow Trace (Level 4)

| Artifact | Data | Source | Real data | Status |
|----------|------|--------|-----------|--------|
| `inventory.json` orders and actions | `InventoryResult` | `GraphMailbox.iter_message_metadata` and `get_message_mime` (live Graph) | Yes, measured live: 416 messages, 35 orders | FLOWING |
| `layers`, `target_tables`, `load_status`, `last_published_delivery`, `collisions` | literal `not_yet_known` | none until Phases 9 and 10 | By design (D-98 discretion, placeholders) | STATIC, intentional, see RPT-01/RPT-02 below |

### Behavioral Spot-Checks

| Behavior | Command | Result | Status |
|----------|---------|--------|--------|
| Full suite | `python3 -m unittest discover -s tests -q` (run once) | `Ran 998 tests ... OK` | PASS |
| No-flag refusal | `python3 run_baseline.py` | exit 1, `batch_processing_not_implemented`, no report directory | PASS |
| Latest live report | read `reports/20261104T020319380902Z/inventory.json` offline | counts and redaction scan match the orchestrator's measurements | PASS |

No live Graph call was made by this verifier. The suite's database-identity lines on stdout come from pre-existing v0.1 tests with fakes.

### Probe Execution

Step 7c: SKIPPED. The phase declares no `probe-*.sh` scripts and none exist under `scripts/`.

### Requirements Coverage

All nine IDs appear in PLAN frontmatter and in REQUIREMENTS.md.

| Requirement | Source Plans | Status | Evidence |
|-------------|--------------|--------|----------|
| INV-01 | 06-01, 06-02, 06-05, 06-07 | SATISFIED | Truth 1. REQUIREMENTS: Complete. |
| INV-02 | 06-02, 06-05 | SATISFIED | Four templates incl. both ready formats; differential oracle test. Complete. |
| INV-03 | 06-01, 06-05 | SATISFIED | Truth 2, per-order selection and tie-break tests. Complete. |
| INV-04 | 06-01, 06-03, 06-05 | SATISFIED | Truth 2, amended wording (D-107, 15 days per D-109). Complete. |
| INV-05 | 06-02, 06-05, 06-07 | SATISFIED | Truth 3. Complete. |
| INV-06 | 06-01, 06-06 | SATISFIED | Truth 4. Complete. |
| RPT-01 | 06-01, 06-04, 06-06 | PARTIAL BY DESIGN, see below | Classification, status and evidence are delivered; layers, target tables, load status, last-published delivery are `not_yet_known`. REQUIREMENTS: Pending. |
| RPT-02 | 06-04 | PARTIAL BY DESIGN, see below | Zip-supply and review actions with the evidencing message are delivered; `collisions` is `not_yet_known`. REQUIREMENTS: Pending. |
| RPT-03 | 06-04, 06-06 | SATISFIED | Truth 5 redaction scan plus canary tests. Complete. |

No orphaned requirement: every Phase 6 ID in REQUIREMENTS.md is claimed by at least one plan.

#### Decision: RPT-01 and RPT-02 are a traceability issue, not a Phase 6 gap

I judge this a traceability defect to re-home, not a failed Phase 6 must-have.

- **Why it is not a Phase 6 gap.** The phase goal and ROADMAP success criterion 5 ask for "every order's classification and outstanding operator actions, such as which orders need a supplied zip". Both are delivered and live-verified. Layers, target tables, load status, last-published delivery and collisions are produced by Phases 9 and 10 (BATCH-04, OPS-01, RPT-04). They cannot exist in an inventory-only run, and 06-CONTEXT correctly specified explicit `not_yet_known` placeholders so the later shape extends this one. Failing Phase 6 for data that does not yet exist would be unreachable by any Phase 6 plan.
- **Why it still needs action.** REQUIREMENTS.md maps RPT-01 and RPT-02 to Phase 6 only. Phase 9 lists BATCH-01..07 and OPS-01..02, and Phase 10 lists RPT-04; neither claims RPT-01 or RPT-02. As written, nothing will ever close them, and the Pending flags will either stay open forever or be ticked wrongly. The executor was right to withhold them.
- **Recommended fix (orchestrator or operator, not this verifier).** Split each requirement into the part Phase 6 delivered and the remainder, then map the remainder forward. For example: RPT-01a (per-order classification and status) and RPT-02a (zip-supply actions with evidencing message) to Phase 6, Complete; RPT-01b (layers, target tables, load status, last-published delivery) to Phase 9 or 10; RPT-02b (collisions to resolve) to Phase 9 alongside BATCH-04. Alternatively keep the IDs and add them to Phase 9 and 10 requirement lists, with Phase 6 recorded as "partial". Do not tick RPT-01 or RPT-02 as Complete in their current wording.

### Anti-Patterns Found

None. A scan of `run_baseline.py` and eight `vicmap_acquire` modules found no `TBD`, `FIXME`, `XXX`, `TODO`, `HACK` or `PLACEHOLDER`. The only static values are the documented `not_yet_known` literals. Code review converged after three iterations (0 critical, 0 warning, 3 info).

### Prohibitions

| Prohibition | Tier | Status |
|-------------|------|--------|
| PROHIB-15 (INV-06): no artifact request and no DB connection during inventory-only | unresolved, verification null | Enforced by deterministic checks (AST import scan, loaded-module probe, four runtime tripwires; all pass). Flagged for manual review per the plan, so it is a human-verification item and not silently absorbed. |

### Human Verification Required

#### 1. PROHIB-15 edge-probe acknowledgement

**Test:** Review the INV-06 / PROHIB-15 flag and the three-part evidence above (`tests/test_run_baseline.py`, `InventoryOnlyNoSideEffectsTest`).
**Expected:** Operator accepts that evidence and closes the flag.
**Why human:** The plan marked this item "not auto-dismissed". The code satisfies the prohibition, but the review is the operator's to record.

### Accepted Risks and Notes (not gaps)

- **D-112 residual risk (operator-accepted).** A legacy-shape `Authentication-Results` header, with no authserv-id, is accepted on any date. A forged one can only count on an inbound path where Exchange adds no header of its own; all 413 observed messages carried exactly one Exchange-stamped header. Every other hardening (all headers must pass, untrusted authserv-id fails closed, one method result per segment, per-result dkim/dmarc alignment, raw parsing with encoded words refused) is intact. The O365 credential used for the scan is read-only but tenant-wide, not scoped to one mailbox, so this trust boundary is the only per-mailbox control, not the credential.
- **D-108 (Claude default, not operator-confirmed).** Safe Links-wrapped links are treated as unusable (`candidate_ambiguous`), never unwrapped. The live run produced 5 `review_ready_message_anomaly` actions that surface these. Operator confirmation is still outstanding but nothing fails open.
- **Retention is an assumption.** 15 days (D-109) is operator-stated, not measured; Phase 9 should measure it.
- **Deferred (not Phase 6):** review IN-01 for Phase 9 (treat `newer_unauthenticated_message` as "needs review", not a permanent refusal); info carry-overs in `deferred-items.md`; the v0.1 `./` path-component gap.

### Gaps Summary

None. The phase goal is achieved and live-verified by the operator. The status is `human_needed` only because the PROHIB-15 flag must not be silently absorbed. Separately, RPT-01 and RPT-02 need a traceability fix in REQUIREMENTS.md and ROADMAP.md before they can be closed honestly.

---

_Verified: 2026-11-04_
_Verifier: Claude (gsd-verifier)_


## Operator Resolution (2026-11-04)

- **PROHIB-15 / INV-06:** the operator accepted the deterministic read-only evidence as sign-off.
- **RPT-01 / RPT-02 traceability:** these were split at the operator's direction. RPT-01a (classification and status) and RPT-02a (zip actions with the evidencing message) are Complete in Phase 6. RPT-01b (layers, target tables, load status, last-published delivery) and RPT-02b (collisions) are re-homed to Phase 9.
- **D-108:** the operator confirmed it; Safe Links-wrapped links stay fail-closed anomalies. Unwrapping is logged as backlog 999.4.
