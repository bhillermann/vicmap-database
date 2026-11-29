---
phase: 06-inbox-inventory-classification-and-report
reviewed: 2026-11-04T02:10:36Z
depth: standard
iteration: 3
files_reviewed: 28
files_reviewed_list:
  - read_mailbox.py
  - run_baseline.py
  - vicmap_acquire/candidates.py
  - vicmap_acquire/config.py
  - vicmap_acquire/download.py
  - vicmap_acquire/evidence.py
  - vicmap_acquire/expiry.py
  - vicmap_acquire/inventory.py
  - vicmap_acquire/origin.py
  - vicmap_acquire/report.py
  - vicmap_acquire/subjects.py
  - vicmap_acquire/url_policy.py
  - vicmap.toml
  - .gitignore
  - tests/test_candidates.py
  - tests/test_evidence.py
  - tests/test_expiry.py
  - tests/test_expiry_differential.py
  - tests/test_inventory.py
  - tests/test_inventory_config.py
  - tests/test_origin.py
  - tests/test_origin_config.py
  - tests/test_origin_differential.py
  - tests/test_report.py
  - tests/test_repository_policy.py
  - tests/test_run_baseline.py
  - tests/test_subject_classifier.py
  - tests/test_subject_classifier_differential.py
findings:
  critical: 0
  warning: 0
  info: 3
  total: 3
status: issues_found
---

# Phase 6: Code Review Report (iteration 3, final)

**Reviewed:** 2026-11-04T02:10:36Z
**Depth:** standard
**Files Reviewed:** 28
**Status:** issues_found (Info only)

## Narrative Findings (AI reviewer)

## Summary

This re-review covers the iteration-2 fixes (2603836 WR-01, f8e7d09 WR-02, plus IN-01..IN-03 at f92987a, 293239c and 239f35c) and the D-112 change (ddae42f, ef32f81). The full suite was run in the main checkout: `Ran 998 tests ... OK`. There are no new Critical or Warning findings. Three Info items remain.

### Iteration-2 fixes

| Finding | Verdict | Evidence |
|---|---|---|
| WR-01 one method per segment | **Closed** | `origin.py:154-162` raises on a second known-method token, whatever the order of the tokens and even when both pass. I re-ran the reviewer's three probe strings against the current tree, and all three return `False`. The base header still returns `True`, as does `DKIM=pass` in upper case. A quoted reason containing a space (`reason="a b"`) fails closed, as it did before. The oracle (`test_origin_differential.py:232-245`) now counts methodspecs instead of `break`ing, so it no longer shares the implementation's rule. The generator also emits same-segment method tokens. |
| WR-02 newer unauthenticated message | **Closed** | `inventory.py:320-323` collects only `READY`/`ORDER_ISSUE` auth failures, in a dict separate from `accumulators`. Rows, counts, selection, `evidence_message` and `fallback_used` are unchanged (D-95). `_classify_order` (535-539) notes each rejected message whose D-94 selection key is newer than the selection, or every one when nothing is selected. `required_actions` (195-206) adds `review_newer_unauthenticated_message`, evidenced by the newest of them. `report.py` renders the note and the action as fingerprint and time only. The canary test confirms that neither the message ID nor the sender reaches the bytes. |

### D-112

- **The cutoff is gone, with nothing left dangling.** `LEGACY_AUTHENTICATION_RESULTS_CUTOFF_UTC`, `_legacy_shape_allowed` and the `datetime` import are removed from `origin.py`. `received_datetime_utc` is gone from both verdict signatures and from both callers (`candidates.py`, `inventory.py:304-306`).
- **`candidates.py`** is byte-identical to blob `18cb7e2`, the pre-D-110 version.
- **No stale references.** A repo-wide grep (excluding `.planning`) for `cutoff|D-110|D-111|LEGACY_AUTH|_legacy_shape|2026-10-07` finds only:
  - the unrelated v0.1 lookback `cutoff_utc` and `INVENTORY_CUTOFF_UTC`;
  - historical "the old D-111 cutoff rejected this" comments in the tests;
  - the negative assertion `test_the_verdict_takes_no_received_time`.

  No test still asserts a cutoff. `vicmap.toml:9-12` now states D-112 correctly.
- **Other hardenings intact.** Every hardening other than the cutoff was checked and is still present:
  - every header must pass;
  - R1 (an untrusted authserv-id fails the whole set);
  - the version must be `1`;
  - per-result pairing;
  - raw `compat32` reading, with `=?` refused;
  - ASCII only.
- **Naive received time.** It no longer fails at the origin step in the inventory. It still cannot produce a report: `graph.py:194-202` only yields aware UTC, and `_selection_key` raises `ValueError` otherwise, which `run_baseline.main` maps to `internal_failure`, exit 1.

### D-112 accepted residual risk

I found no path that bypasses the remaining protections. The attacker cannot place headers above Exchange's prepended trace headers. If the attacker inserts a malformed line, the `compat32` header block ends there, which only hides the attacker's own `From` (and so fails). Every Exchange-stamped header must pass on its own terms.

One point for the operator's "no-header path" check: the 413 observations are all Internet-inbound mail. Two kinds of item would also carry no Exchange-stamped header:
- intra-organisation mail;
- items placed in the mailbox by a principal with mailbox *write* access (EWS/Graph MIME upload, delegate import).

Both fall inside the accepted risk as worded and do not bypass anything else. They are noted here only so the human check covers more than SMTP inbound. The project's own Graph credential is read-only.

### v0.1 CLIs (D-99)

- `discover_order.py`, `stage_order.py` and `publish_order.py` are untouched since `3e87b287`.
- `read_mailbox.py` changes only in these ways:
  - the WR-07 move of its config contract to `vicmap_acquire/config.py`, re-exported unchanged (verified at iteration 2);
  - two `trusted_authserv_ids=` pass-throughs (06-07).
- `read_mailbox.py`, `config.py` and `download.py` are unchanged since the iteration-2 review.
- The only intended v0.1 behaviour deltas reach `recognize_candidate` through `origin.py`: the authserv-id handling, WR-01/WR-03, ASCII, and now the D-112 re-acceptance of legacy-shape mail received on or after 2026-10-07.

## Info

### IN-01: Any unauthenticated forger can attach `newer_unauthenticated_message` and its operator action to a real order row

**File:** `vicmap_acquire/inventory.py:320-323`, `vicmap_acquire/inventory.py:535-539`, `vicmap_acquire/inventory.py:195-206`
**Issue:** The WR-02 machinery is fed by *every* `OriginUnauthenticated` message from an allowlisted sender address with a ready or order-issue subject. The sender address is claimed, not authenticated. So an outsider who knows (or guesses) a six-character order ID can do the following:
1. Spoof `From: noreply@datashare.maps.vic.gov.au` with a newer `Your DataShare Order <ID> is ready to download` subject.
2. The message is MIME-fetched and fails authentication.
3. The real row then gains the note and the `review_newer_unauthenticated_message` action.

The classification never changes, so D-95's "never drives classification" still holds. But `operator_actions` is no longer derived only from trusted mail. The fix report proposes that a Phase 9 consumer "can refuse to download a row that carries it". That would turn the note into an attacker-triggered hold on automated delivery. The same applies to genuine mail that Exchange marks `dmarc=bestguesspass` (as on 2026-09-02): if it were the newest of its order, the row would be held until a newer genuine delivery arrived.

This is fail-safe and was a deliberate trade-off. It is recorded so that the Phase 9 contract is written knowingly.
**Fix:** No code change is needed for Phase 6. State it next to `InventoryNote.NEWER_UNAUTHENTICATED_MESSAGE` (inventory.py:88-91), and carry it into the Phase 9 plan: the note is sender-influenceable. It should prompt operator review, not act as a permanent refusal, and any automated hold should clear on operator acknowledgement or on a newer authenticated delivery.

### IN-02: The `inventory.py` module docstring says `verify_authenticated_origin` is reused "unchanged"

**File:** `vicmap_acquire/inventory.py:3-4`
**Issue:** After D-112 the text reads "``origin.verify_authenticated_origin`` unchanged". The signature does match v0.1 again. The behaviour, however, was materially tightened in this phase (authserv-id/R1, WR-01, WR-03, raw parsing, ASCII), and D-112 then loosened it again. A reader auditing D-101/D-99 could take "unchanged" to mean the v0.1 verdict.
**Fix:** Say "the shared ``origin.verify_authenticated_origin`` (the same verdict the v0.1 path uses)" instead of "unchanged".

### IN-03: Iteration-2 Info items not in fix scope remain open

**File:** see each item
**Issue:** These were re-confirmed in the current tree:
- iteration-2 IN-04: `InventoryRunOutcome` and the stdout success event still omit `allowlisted_unrecognised_subject` (`run_baseline.py:49-57`, `run_baseline.py:155-163`).
- iteration-2 IN-05: `_modules_loaded_by` still probes import time only (`tests/test_run_baseline.py:1050`).
- iteration-2 IN-06 carry-overs:
  - `is_symlink()` after `.resolve()` (`vicmap_acquire/config.py:366`);
  - the double TOML parse (`config.py:483-485`);
  - the duplicated sender/method/authserv checks;
  - `internal_failure` after a durable write;
  - no fsync of the parent of the run directory;
  - an unparseable query reported `expired` with no D-97 fallback.
**Fix:** As described in `06-REVIEW.iter2.md` and `06-REVIEW.iter1.md`. These can be deferred; none affects correctness or the trust boundary.

---

_Reviewed: 2026-11-04T02:10:36Z_
_Reviewer: Claude (gsd-code-reviewer)_
_Depth: standard_
