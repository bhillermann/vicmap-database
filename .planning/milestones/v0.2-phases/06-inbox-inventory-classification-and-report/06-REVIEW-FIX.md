---
phase: 06-inbox-inventory-classification-and-report
fixed_at: 2026-11-04T01:39:06Z
review_path: .planning/phases/06-inbox-inventory-classification-and-report/06-REVIEW.md
iteration: 2
findings_in_scope: 5
fixed: 5
skipped: 0
status: all_fixed
---

# Phase 6: Code Review Fix Report (iteration 2)

**Fixed at:** 2026-11-04T01:39:06Z
**Source review:** .planning/phases/06-inbox-inventory-classification-and-report/06-REVIEW.md
**Iteration:** 2

**Summary:**
- Findings in scope: 5. That is WR-01 and WR-02, plus IN-01, IN-02 and IN-03, which are wording only. IN-04, IN-05 and IN-06 were not attempted.
- Fixed: 5. WR-01 and WR-02 are flagged for human verification.
- Skipped: 0

**Verification:**
- **Isolated worktree.** The full suite (`python -m unittest discover -s tests -p 'test_*.py'`) ran after each fix. The final result there was `Ran 994 tests ... OK (skipped=3)`.
- **Main checkout.** After the fast-forward to `239f35c`, the suite ran again in the main checkout: `Ran 994 tests ... OK`. This result is reproducible from the current tree. The baseline was 977; the 17 new tests are 6 for WR-01 and 11 for WR-02.
- **Pre-fix code.** Each warning's new tests were also run against the code before its fix:
  - **WR-01.** With the pre-fix `origin.py`, the new oracle finds 2 leaks in the header-set corpus and 1 leak in the raw-MIME corpus. 11 origin tests fail. With the fix, both corpora give 0 leaks and 0 strands.
  - **WR-01, reverse check.** The new generator was first run with the *old* oracle and the fixed code. It gave 2 strands and 1 strand. This shows the old oracle shared the old code's first-method-wins rule.
  - **WR-02.** A mutant that keeps the new vocabulary but never adds the note fails 7 inventory tests.

## Fixed Issues

### WR-01: A second method result inside one `;` segment is silently discarded

**Files modified:** `vicmap_acquire/origin.py`, `tests/test_origin.py`, `tests/test_origin_differential.py`
**Commit:** 2603836
**Status:** fixed: requires human verification
**Applied fix:**
- **Parser.** In `parse_authentication_results_entries`, any segment with a second known-method token now raises `ValueError("one result segment names two methods")`. This happens whatever the order of the tokens and even when both pass. `authentication_results_pass` turns the error into `False`, so the whole header set fails, as with every other malformed header. The docstring now states this rule.
- **Oracle.** `_oracle_pass` was re-derived from the RFC 8601 resinfo grammar: one methodspec, then an optional reasonspec and propspecs. It collects every methodspec in the segment and returns `False` when there is more than one. It no longer takes the first method and `break`s.
- **Generator.** `_mutate_results` has a new fourth mutation. It adds ` dkim|dmarc|compauth|spf=fail|pass|none` inside an existing result segment, with no `;`. The token goes after the result's own tokens (70% of cases) or before them. The new stat `same_segment_method_rejected` is required to be non-zero. Adding the mutation changes the RNG stream; both corpora still give 0 leaks and 0 strands.
- **Regression tests.**
  - The new `OneMethodPerSegmentTest` in `tests/test_origin.py` covers the reviewer's three probe strings. They are written out in full, with the From domain `datashare.maps.vic.gov.au`, and checked both before and after the cutoff, under the `dkim,dmarc` policy, and through `verify_authenticated_origin`.
  - A control proves that each probe passes once its extra token is removed.
  - Further cases: two methods in either order, two passing dkim results in one segment, `spf` before `dkim`, and an `arc=` after `dkim`. There are also direct parser tests, and a check that the real Exchange shapes still pass.
  - The differential file has its own re-typed copy of the three probes, which must fail in both the oracle and the implementation.
- **Human check:**
  - This tightens the shared origin check, so it also applies to the v0.1 `recognize_candidate` path, like the iteration-1 origin fixes.
  - Real Exchange Online headers have exactly one method per segment, and both real-shape fixtures still pass. So v0.1 behaviour on live mail should be unchanged (D-99).
  - Mail whose Authentication-Results puts two methods in one segment now shows up as `origin_unauthenticated` instead of passing.

### WR-02: Genuine newest ready mail rejected by the cutoff silently falls back to an older delivery

**Files modified:** `vicmap_acquire/inventory.py`, `tests/test_inventory.py`, `tests/test_report.py`
**Commit:** f8e7d09
**Status:** fixed: requires human verification
**Applied fix:**
- **New closed vocabulary.**
  - Note: `InventoryNote.NEWER_UNAUTHENTICATED_MESSAGE` (`newer_unauthenticated_message`).
  - Action: `OperatorAction.REVIEW_NEWER_UNAUTHENTICATED_MESSAGE` (`review_newer_unauthenticated_message`).
  - The report writes these enum values verbatim. `report.py` needed no code change: notes already render as `{note, message_fingerprint, received_at}` with no sender, and actions already render as fingerprint plus received time.
- **Collecting the messages.** `run_inventory` collects the auth-failed messages per order in a separate `unauthenticated` dict. It keeps only `ready` and `order_issue` kinds. These messages still go to `informational`, exactly as before. They never enter `accumulators`, so:
  - they create no row;
  - they change no count, selection, `evidence_message` or `fallback_used`;
  - D-95 ("never drives classification") still holds.
- **Classification.** `_classify_order` adds a `newer_unauthenticated_message` note for each such message that is newer than the selected message by the D-94 selection key. When nothing is selected (`no_ready_notification`), every such message gets a note.
- **Required action.** `required_actions` adds `review_newer_unauthenticated_message` when the note is present. Its evidence is the newest rejected message (fingerprint and received time only). A Phase 9 consumer can therefore refuse such a row from either the row's notes or the action list.
- **Kinds not flagged.** An auth-failed *confirmation* is not flagged, because it cannot change a classification (D-94 compares only ready and order-issue messages). An *older* auth-failed message adds nothing.
- **`fallback_used` unchanged.** It keeps its D-97 meaning: a trusted but unusable newer ready message was skipped. The existing test that states this contract still holds, and it now also asserts the new note.
- **Tests.**
  - The new `NewerUnauthenticatedMessageTest` uses the reviewer's scenario. The order's newest ready mail carries a legacy header at 2026-10-07T03:00Z (after the cutoff). An older ready mail with a valid legacy header (2026-10-06T22:30Z) is still in the window. The row stays `downloadable` on the older mail and carries the note and the action. Other cases: the newest of several rejected messages, a rejected order-issue (flagged) next to a rejected confirmation (not flagged), a no-ready row, an older rejected message (no note), and an order with only rejected mail (still no row).
  - `tests/test_report.py` adds rendering and action-row tests. A redaction test plants a canary message ID and a canary sender local part in the rejected message, and checks that neither reaches the written bytes. `ClosedVocabularyTest` pins the exact note and action value sets.
  - Two existing tests were updated to the new contract: `test_origin_failures_are_informational_and_change_no_classification` (renamed) and `test_counts_reflect_trusted_messages_only`.
- **Human check:** confirm the scope.
  - Only ready and order-issue kinds are flagged.
  - "Newer" means newer than the row's selected message. A no-ready row is flagged by any such message.
  - `fallback_used` is deliberately left false. If Phase 9 should key on `fallback_used` alone, that flag would need widening instead.

### IN-01: `vicmap.toml` still says legacy headers "stay accepted"

**Files modified:** `vicmap.toml`
**Commit:** f92987a
**Applied fix:** The comment now reads "...legacy headers with no id count only for mail received before 2026-10-07T00:00Z (D-110/D-111)." This is a comment change only, and the file still parses as TOML.

### IN-02: A test fixture comment contradicts the D-111 cutoff

**Files modified:** `tests/test_run_baseline.py`
**Commit:** 293239c
**Applied fix:**
- **New wording.** The comment now cites D-110/D-111 and 2026-10-07T00:00Z. It says the fixtures carry the trusted shape, which counts on both sides of the cutoff. It also says the fixtures themselves fall on both sides of it (2026-08-19 to 2026-11-02), so a legacy-shape header would count for the earlier ones and fail closed for the later ones.
- **No end-to-end test added.** The optional end-to-end fixture was not added, because this item's scope was wording only. The inventory-level case is covered by WR-02's new test and by `test_a_legacy_header_on_mail_received_after_the_cutoff_is_unauthenticated`.

### IN-03: Docstrings that overstate behaviour after the extractions

**Files modified:** `vicmap_acquire/url_policy.py`, `vicmap_acquire/inventory.py`, `vicmap_acquire/config.py`
**Commit:** 239f35c
**Applied fix:** This is wording only; no behaviour changed.
- **`allowed_https_target`.** It still never raises for any `url`. The docstring now states that a non-`str` policy entry raises `AttributeError`/`TypeError`, as the old `download.validate_https_target` did, and that callers pass normalized tuples.
- **`_normalized_url_policy`.** It no longer claims "exactly as `DownloadPolicy` does". It now names the two checks it skips: the duplicate check and the prefix-host check. It says the CLI path covers them through `_validate_download_targets` and the programmatic seam does not. It also explains why neither gap can make the inventory more permissive.
- **`inventory.py` module docstring.** It no longer says the module never imports `requests`. It now says the module never calls `requests` itself, and that `requests` is loaded through `vicmap_acquire.graph` and O365 in order to read mail.
- **`load_inventory_config`.** The stale "lines 809-818" reference is replaced by "in `load_config`".

## Notes

- **No change to INV-06 or redaction.** The only new report output is one closed note value and one closed action value. Both carry a message fingerprint and received time only: no message ID, URL, subject or sender. A canary test confirms this.
- **Out of bounds, not touched:** the D-111 cutoff constant, the v0.1 CLI entry points, `candidates.py`, `read_mailbox.py` and the decision docs.
- **Out of scope:** IN-04 (stdout count), IN-05 (run-time INV-06 probe) and IN-06 (iteration-1 Info carry-overs) remain open.

---

_Fixed: 2026-11-04T01:39:06Z_
_Fixer: Claude (gsd-code-fixer)_
_Iteration: 2_

## Iteration 3 (D-112)

**Applied at:** 2026-11-04T02:01:10Z
**Source:** operator decision D-112 in `06-CONTEXT.md`. This is not a review finding. It supersedes D-110 and D-111.
**Trigger:** On 2026-11-04 around 01:36Z, a live run saw Exchange Online stamp genuine DataShare mail in both shapes four seconds apart. The legacy-shape message was rejected by the D-111 cutoff.
**Status:** fixed: requires human verification. This change widens the v0.1 security boundary on purpose.

**Commits:**
- `ddae42f` fix(06): D-112 accept legacy auth headers on any date
- `ef32f81` docs(06): D-112 drop the cutoff from the vicmap.toml comment

**Verification:**
- **Isolated worktree.** The full suite gave `Ran 998 tests ... OK (skipped=3)`.
- **Main checkout.** After the fast-forward to `ef32f81`, the suite gave `Ran 998 tests ... OK`. This result is reproducible from the current tree.
- **Test count.** The baseline was 994. The net +4 comes from:
  - `test_origin`: +1 (6 cutoff tests replaced by 7 D-112 tests);
  - `test_origin_differential`: +1;
  - `test_inventory`: +1;
  - `test_run_baseline`: +1.
- **Oracle not vacuous.** A scratch harness ran the new oracle over the same 5000-case seeded corpus:

  | Code under test | Leaks | Strands |
  |---|---|---|
  | New code | 0 | 0 |
  | Old D-111 code, receive time fixed at 2026-11-04T01:36Z | 0 | 252 |
  | Mutant: legacy shape rejected outright | 0 | 252 |
  | Mutant: R1 dropped (an untrusted id is skipped) | 999 | 0 |

  The raw-MIME corpus gives 0 leaks and 0 strands.
- **Pre-fix code.** The new caller-level tests were run against the old `origin.py`, `candidates.py` and `inventory.py`:
  - The candidates subtests for 2026-10-07 and 2026-11-04 fail.
  - Both new inventory tests fail.
  - The new CLI end-to-end test fails.

### `vicmap_acquire/origin.py`

- **Removed.** `LEGACY_AUTHENTICATION_RESULTS_CUTOFF_UTC`, `_legacy_shape_allowed` and the `datetime` import are gone.
- **Legacy shape.** A legacy-shape header (no authserv-id) is now accepted on any date.
- **Unchanged.** Every other check works exactly as before:
  - every header must pass;
  - R1: an untrusted authserv-id fails the whole set;
  - the version must be `1` when one is given;
  - one method per segment;
  - per-result dkim/dmarc alignment;
  - raw `compat32` parsing, with encoded-words refused;
  - ASCII only.
- **`received_datetime_utc` removed.** The parameter is gone from both `authentication_results_pass` and `verify_authenticated_origin`. Removing it was cheaper than keeping it: one line in `candidates.py`, plus one call and one docstring line in `inventory.py`.
- **`candidates.py` restored.** It is now byte-identical to its pre-D-110 blob (`18cb7e2`).
- **Docstrings.** They now state the D-112 rule and its accepted residual risk. A forged legacy header cannot be rejected by R1, because it names no id. Because every header must pass, it can only decide the verdict on an inbound path where Exchange adds no Authentication-Results header of its own.
- **`DEFAULT_TRUSTED_AUTHSERV_IDS` comment.** It no longer claims Exchange stamps the id on "every" header.

### Tests

- **`test_origin.py`.**
  - The time argument is gone from the helpers and every call site.
  - `LegacyHeaderCutoffTest` is replaced by `LegacyShapeAcceptedTest`. Its tests are:
    - the live 2026-11-04 legacy shape (verbatim, IP `192.0.2.1`) passes, both through `EmailMessage` MIME and through hand-built raw MIME;
    - its trusted-shape companion passes;
    - mixed trusted and legacy sets pass in either order;
    - every header must still pass beside a legacy one: a failing Exchange header, an untrusted id or a bestguesspass legacy header each fail the set;
    - R1 still holds on the live body;
    - a legacy header must still pass and align on its own terms;
    - the verdict signatures have no `received_datetime_utc`, and the old constant and helper no longer exist.
- **`test_origin_differential.py`.**
  - The oracle takes no time. It drops its cutoff arithmetic, the naive-UTC constant and `_RECEIVED_TIMES`.
  - The legacy branch re-derives D-112 in its own words. The rule is stated in the module docstring.
  - The generator no longer draws a received time, so the RNG stream changed. Both corpora still give 0 leaks and 0 strands.
  - Stats: `legacy_after_cutoff_rejected`, `bad_time_rejected` and `trusted_after_cutoff_accepted` are gone. `legacy_beside_trusted_accepted` is new.
  - The live pair is re-typed. Its fixed verdicts are checked in both the oracle and the implementation, and through MIME.
  - `OriginPurityTest` no longer allows `datetime` as an import root of `origin.py`.
- **`test_candidates.py`.**
  - The cutoff test is now `test_legacy_header_counts_whatever_the_received_time`.
  - It checks the fixture legacy header and the live legacy shape on 2026-09-07, 2026-10-07 and 2026-11-04T01:36Z. All of them are accepted.
  - The live body under `evil.example 1;` still raises `OriginUnauthenticated`.
  - `_mime` gained an `auth` keyword, because `EmailMessage` folds long headers and byte replacement missed them.
- **`test_inventory.py`.**
  - New `test_a_legacy_header_counts_whatever_the_received_time`. The live pair (trusted, then legacy 4 s later) and legacy mail at the old cutoff instant all join their orders, with no informational rows.
  - New `test_a_newer_live_legacy_header_is_selected_not_flagged`. The WR-02 note no longer fires for genuine legacy mail.
- **WR-02 machinery kept.** `NewerUnauthenticatedMessageTest` now uses genuinely unauthenticated newer mail: `dmarc=bestguesspass` and an untrusted authserv-id. It used to rely on post-cutoff legacy headers. Its assertions are unchanged.
- **`test_run_baseline.py`.**
  - The fixture comment is rewritten.
  - New CLI end-to-end test `test_a_live_legacy_shape_header_authenticates_end_to_end`. It runs the live pair at 2026-11-04. It exits 0, both orders are `downloadable`, and there are no informational rows.

### `vicmap.toml`

- The comment now says that legacy headers with no id count on any date (D-112), and that an untrusted id fails closed. The file still parses as TOML.

### v0.1 behaviour (D-99)

- **The only intended change.** Legacy-shape mail received on or after 2026-10-07 is accepted again by `recognize_candidate` and the inventory.
- **No other observable change.**
  - `recognize_candidate` still raises `CandidateAmbiguous` on a naive or missing received time. That check predates D-110 and has not changed.
  - In the inventory, a naive received time no longer fails at the origin step. It still cannot reach a report: Graph metadata is always aware UTC, and report assembly aborts on a naive timestamp (`_require_utc_timestamp`).

### Human check

- **Residual risk.** Confirm the accepted residual risk as written in the `authentication_results_pass` docstring.
- **No-header path.** Confirm that no inbound path reaches the mailbox without an Exchange-stamped Authentication-Results header. D-112 records that all 413 observed messages carried exactly one.

**Not touched:** `06-CONTEXT.md` and the other decision docs, `read_mailbox.py`, `graph.py`, `report.py`, and the iteration-2 frontmatter of this file.

_Iteration 3 applied: 2026-11-04T02:01:10Z_
_Fixer: Claude (gsd-code-fixer)_
