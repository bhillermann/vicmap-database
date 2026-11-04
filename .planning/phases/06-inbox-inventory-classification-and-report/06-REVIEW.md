---
phase: 06-inbox-inventory-classification-and-report
reviewed: 2026-11-04T00:44:47Z
depth: standard
files_reviewed: 24
files_reviewed_list:
  - read_mailbox.py
  - run_baseline.py
  - vicmap_acquire/candidates.py
  - vicmap_acquire/evidence.py
  - vicmap_acquire/expiry.py
  - vicmap_acquire/inventory.py
  - vicmap_acquire/origin.py
  - vicmap_acquire/report.py
  - vicmap_acquire/subjects.py
  - vicmap.toml
  - .gitignore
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
  warning: 7
  info: 7
  total: 14
status: issues_found
---

# Phase 6: Code Review Report

**Reviewed:** 2026-11-04T00:44:47Z
**Depth:** standard
**Files Reviewed:** 24
**Status:** issues_found

## Narrative Findings (AI reviewer)

## Summary

The review covered the phase-6 diff against `3e87b28`: the D-106 authserv-id rewrite of `origin.py`, the subject classifier, age-based expiry, the per-order inventory, the redacted report and writer, the `run_baseline.py --inventory-only` CLI, the config loader changes, and their tests. The 234 tests in the phase modules pass (`python -m unittest`).

Several areas held up under adversarial tracing:
- **Redaction (RPT-03).** Every report scalar goes through `evidence` validators. Senders are ASCII-gated and then masked. Order IDs are constrained to `[A-Z0-9]{6}` by the classifier. The writer refuses non-ASCII output, and no URL, subject or raw message ID reaches the report or stdout.
- **D-95 vs D-102 split.** `verify_authenticated_origin` and `_mime_archive_links` are total, so auth failures and malformed bodies are per-message. `GraphFailure` propagates uncaught to an exit-1 path that writes no report.
- **Untrusted-sender DoS.** No untrusted-sender input was found that can make assembly raise and abort the run.

No finding is a proven bypass, so none is classified BLOCKER. However, three findings (WR-01..WR-03) are weaknesses in the v0.1 security boundary that this phase rewrote. The differential oracle cannot catch them because it shares the same blind spots. Two findings (WR-04, WR-05) are inventory dispositions that can quietly produce a misleading exit-0 report. WR-07 shows that the INV-06 import-boundary test passes without proving anything: the inventory process does load `vicmap_acquire.download` and `requests`.

## Warnings

### WR-01: Authentication-Results is RFC 2047-decoded before parsing, so attacker-influenced bytes inside the trusted header can become new result segments

**File:** `vicmap_acquire/origin.py:252`, `vicmap_acquire/origin.py:284-287`
**Issue:** The MIME is parsed with `email.policy.default`, and `str(raw_header)` returns the *decoded* unstructured value. Python decodes encoded-words even in the middle of a token. This was verified:

```
b"mx.microsoft.com 1; dkim=pass header.d==?us-ascii?q?a=3Bb?="
  -> 'mx.microsoft.com 1; dkim=pass header.d=a;b'
b"mx.microsoft.com 1; spf=pass (sender IP is =?us-ascii?q?=29=3B_dkim=3Dpass?=) smtp.mailfrom=x.com"
  -> 'mx.microsoft.com 1; spf=pass (sender IP is ); dkim=pass) smtp.mailfrom=x.com'
```

RFC 8601 Authentication-Results is a structured field, and encoded-words are not valid in it. Exchange Online reflects sender-chosen values into its own trusted header: `header.d` (the DKIM `d=` tag), `header.from`, `smtp.mailfrom`, and `smtp.helo`. Any reflected value shaped like an encoded-word can therefore inject `;` segments, `(` comments or new `name=value` tokens. Because of the last-wins semantics (WR-03), an injected later segment overrides an earlier real verdict. The R3 ASCII check (line 101) runs *after* decoding, so it does not help. A full bypass with the default `dkim,dmarc,compauth` policy was not demonstrated, because Exchange's real `dmarc`/`compauth` segments come after `header.d` and win. With `required_authentication_results = ["dkim","dmarc"]`, which `validate_*_policy` accepts, a `header.from` reflection could inject both `dkim=pass header.d=<D>` and `dmarc=pass header.from=<D>`. `tests/test_origin_differential.py` feeds already-decoded strings straight into `authentication_results_pass`, so the oracle never sees this conversion step.
**Fix:** Read Authentication-Results from the raw header bytes and never decode them. Also reject any value that still contains an encoded-word marker:
```python
raw_message = BytesParser(policy=email_policy.compat32).parsebytes(mime_content)
raw_values = raw_message.get_all("Authentication-Results") or []
header_values = []
for raw in raw_values:
    if not isinstance(raw, str) or "=?" in raw:
        raise ValueError("Authentication-Results must be raw ASCII without encoded-words")
    header_values.append(raw.replace("\r", " ").replace("\n", " "))
```
Add a differential/regression case that goes through `verify_authenticated_origin` with an encoded-word in `header.d` and in a comment.

### WR-02: Legacy-shape headers are never pinned, so the authserv-id pin gives no protection against an injected header

**File:** `vicmap_acquire/origin.py:113-114`, `vicmap_acquire/origin.py:202-206`
**Issue:** A header whose first segment is all `name=value` is accepted with `authserv_id = None`, and no trust check is applied. An attacker who writes their own Authentication-Results can always choose the legacy shape. Verified: `authentication_results_pass((legacy_passing_header,), ...)` returns `True`, and so does a legacy forged header next to a passing trusted one. The only real defence is "every header must pass", which works only if Exchange always prepends its own header. If any delivery path omits Exchange's header (some internal relay or connector route), the forged legacy header is the *only* header, and it passes. The docstring at lines 179-181 suggests the R1 rule prevents "an injected ... legacy header [becoming] the only counted header", which it does not. D-106 says legacy is accepted so that *pre-2026-09-23* mail does not regress. That rationale is time-bounded, but the code applies it forever.
**Fix:** Gate legacy acceptance on the cutover. The cleanest version passes the message's `received_datetime_utc` into `OriginPolicy`/`verify_authenticated_origin`. For mail received on or after `2026-09-23T00:00Z`, require at least one header (ideally the topmost) to carry a trusted authserv-id, and reject legacy-shape headers. At a minimum, require `any(authserv_id in trusted for each header)` whenever any header carries an authserv-id. Correct the docstring either way.

### WR-03: Verdicts and properties are not paired per result, and duplicate method results are last-wins

**File:** `vicmap_acquire/origin.py:128-150`, `vicmap_acquire/origin.py:208-220`
**Issue:** `verdicts` is overwritten by each later segment for the same method. `properties` is a single flat dict across *all* segments, so `header.d` and `header.from` are not tied to the `dkim`/`dmarc` result they belong to. Verified, all returning `True`:
- `mx.microsoft.com 1; dkim=fail header.d=D; dkim=pass header.d=D; dmarc=pass header.from=D; compauth=pass` (a failing result is masked)
- `... dmarc=fail header.from=D; dmarc=pass header.from=D; ...` (a failing result is masked)
- `... dkim=pass header.d=evil.com; dmarc=pass header.from=D header.d=D; compauth=pass` (the dkim pass for `evil.com` is "aligned" using a `header.d` taken from the dmarc segment)

Taken alone, this needs Exchange to emit such shapes. Combined with WR-01, it is the mechanism that turns segment injection into a pass. The oracle in `tests/test_origin_differential.py:168-180` implements the same last-wins, flattened semantics, so the "independent" oracle shares this blind spot and records zero leaks.
**Fix:** Record each result together with its own properties, e.g. `results: dict[str, list[tuple[str, dict[str, str]]]]`. Then require that *every* result for a required method is `pass` and that each dkim/dmarc result's *own* `header.d`/`header.from` aligns. Alternatively, reject a header that carries a required method more than once. Re-derive the oracle from that rule rather than from the implementation.

### WR-04: An empty MIME body from Graph is reported as an authentication failure instead of aborting the run (D-102)

**File:** `vicmap_acquire/inventory.py:248-266` (with `vicmap_acquire/graph.py:247-249`)
**Issue:** `get_message_mime` returns any `bytes` body on HTTP 200, including `b""`. `verify_authenticated_origin` then raises `OriginUnauthenticated` because the content is not non-empty bytes, and inventory records an informational `origin_unauthenticated` and continues. A failed or empty fetch of an order's *newest* ready mail therefore quietly falls back to an older delivery, exiting 0 with a plausible but wrong status. D-102 exists to prevent exactly this outcome ("A partial inventory could mislabel an order's latest delivery").
**Fix:** Treat an empty body as a fetch failure at the boundary:
```python
mime = graph.get_message_mime(metadata.graph_message_id)
if not isinstance(mime, bytes) or not mime:
    raise GraphScanFailed()
```
Preferably also do this in `GraphMailbox.get_message_mime` (`if status_code != 200 or not isinstance(content, bytes) or not content`).

### WR-05: Allowlisted-sender mail with an unrecognised subject is silently dropped, so subject-template drift produces an exit-0 report with stale classifications

**File:** `vicmap_acquire/inventory.py:242-246`
**Issue:** If the allowlisted DataShare sender changes a subject template (a new wording, a `RE:`/`FW:` prefix, a trailing space, a different ID shape), every such message is skipped without any count or note. The run exits 0 and every affected order shows its last *old-format* delivery as `expired`, or is missing entirely. This is the same silent-failure class as the D-106 bug that motivated this phase. The report's `messages_scanned` total cannot reveal it.
**Fix:** Count these messages and report the count, without content. For example, add `"allowlisted_unrecognised_subject": N` to `totals` and to the `InventoryResult`. Optionally also record a fingerprint-only informational row with reason `unrecognised_subject` and order ID `not_applicable`.

### WR-06: `downloadable` is asserted for links that the download policy would refuse

**File:** `vicmap_acquire/inventory.py:348-360` (via `vicmap_acquire/candidates.py:_archive_order_id`)
**Issue:** A ready link counts as usable when its path ends in `Order_<ID>.zip` with any scheme and any host. Nothing compares it with `[download] allowed_hosts`/`allowed_url_prefixes` or requires `https`. An authenticated ready mail whose link is `http://other.example/Order_AAA111.zip` is reported `downloadable`, with no anomaly and no operator action. `download.py` would later refuse it. Phase 9 is meant to act on this report, and operators use the `downloadable` list to decide which zips they do *not* need to fetch by hand, so a false `downloadable` means a missed manual download.
**Fix:** Pass the download policy's allowed URL prefixes into `InventoryPolicy`, using the same `_normalize_url_prefix` rule. Mark a non-conforming link unusable with a new closed note such as `link_not_allowlisted`, so it follows the D-97 anomaly and fallback path.

### WR-07: The INV-06 import-boundary test is non-transitive, and the inventory process does load `download` and `requests`

**File:** `tests/test_run_baseline.py:943-990`, `tests/test_run_baseline.py:263-264`, `tests/test_run_baseline.py:1005-1006`, `run_baseline.py:27-32`
**Issue:** `_imported_modules` scans only the direct imports of each listed file. `run_baseline.py` imports `read_mailbox`, and `read_mailbox` imports `vicmap_acquire.download` and `requests` at module level. Verified: after `import run_baseline`, both `vicmap_acquire.download` and `requests` are in `sys.modules`. The test asserting that inventory code imports no download, network or database modules therefore passes without proving anything for `run_baseline.py`. Separately, the runtime tripwire `mock.patch("vicmap_acquire.download.download_artifact")` does not intercept `read_mailbox.download_artifact`, which is a separate binding. If a regression called `read_mailbox.run_acquisition`, only the `requests.Session.request` patch would catch it.
**Fix:** Move `InventoryRunConfig`, `load_inventory_config` and `validate_inventory_policy`, plus the shared validators they need, into a module that does not import `download`/`requests`. Then make the boundary test transitive: run `python -I -c "import run_baseline, sys; print(sorted(sys.modules))"` in a subprocess and assert that the forbidden modules are absent. Patch `read_mailbox.download_artifact` as well as `vicmap_acquire.download.download_artifact`.

## Info

### IN-01: `report_root.is_symlink()` check is dead for loaded configs

**File:** `read_mailbox.py:640` (with `read_mailbox.py:1145`)
**Issue:** `load_inventory_config` calls `.resolve()` on the report root before validation, so `is_symlink()` is always False on that path. The containment check at 1146-1147 is what actually rejects a symlink pointing out of the tree. A symlink `reports -> some/inner/reports` inside the config root is accepted silently.
**Fix:** Check `is_symlink()` on the unresolved `config_root / configured_report_dir` before resolving, as `output_dir` does.

### IN-02: `load_inventory_config` reads and parses the TOML twice

**File:** `read_mailbox.py:1129-1131`
**Issue:** `load_config(path)` reads the file, then the function reads it again for `[inventory]`. If the file changes between the two reads, the `[mailbox]` and `[inventory]` values come from different file versions. The window is small, but this is avoidable.
**Fix:** Parse once and pass the parsed dict to both steps, e.g. by factoring a `_load_config_from_raw(raw, path)`.

### IN-03: Duplicate mailbox/auth validation blocks

**File:** `read_mailbox.py:412-433` vs `read_mailbox.py:600-621`
**Issue:** The sender, required-method and authserv-id checks are copied between `validate_acquisition_policy` and `validate_inventory_policy`, so one copy can drift from the other.
**Fix:** Extract `_validate_origin_policy(allowed_senders, required, trusted_ids)` and call it from both.

### IN-04: A stdout render fault after a durable write reports `internal_failure`

**File:** `run_baseline.py:151-176`
**Issue:** If `render_success` raises (for example, a closed stdout pipe) after the report was written, the run exits 1 with `internal_failure`, even though the deliverable exists. The behaviour is documented in the comment, but the operator gets a misleading signal and will re-run, leaving duplicate report directories.
**Fix:** Catch render errors separately after a successful write and either exit 0 or use a dedicated reason code.

### IN-05: The new run directory's entry in `report_root` is never fsynced

**File:** `vicmap_acquire/report.py:329-331`, `vicmap_acquire/report.py:348`
**Issue:** Only `run_directory` is fsynced after `os.replace`. The `mkdir` of `run_directory`, and of `report_root` on first use, is not made durable, so after a crash the success event could point to a directory that no longer exists. This weakens D-104's durability claim.
**Fix:** Call `_fsync_directory(report_root)` after creating `run_directory`, and on the parent of `report_root` when it was newly created.

### IN-06: An order row gives no hint that a newer ready mail for it failed authentication

**File:** `vicmap_acquire/inventory.py:254-266`
**Issue:** By design (D-95), an auth-failed ready mail appears only in `informational`. The order's row still shows an older delivery as its state, with no note. In a D-106-style regression where all recent mail fails authentication, every row looks valid but stale, and the operator has to cross-reference the separate section by order ID.
**Fix:** Keep classification unchanged, but add a closed note such as `newer_unauthenticated_message` to the row when an `origin_unauthenticated` reference for the same order is newer than `selected_message`.

### IN-07: An unparseable-query link marks the order `expired` instead of using D-97 fallback

**File:** `vicmap_acquire/inventory.py:404-408`
**Issue:** If the newest usable ready mail's link carries any non-SigV4 query (for example, a tracking parameter), it is classified `expired` plus `link_expiry_unparseable`, and an older in-window valid link is never considered. This is fail-closed, but it does not match how D-97 treats other per-message defects.
**Fix:** Either mark such entries unusable in `_classify_ready`, so the existing fallback applies, or document the decision in 06-CONTEXT.md.

---

_Reviewed: 2026-11-04T00:44:47Z_
_Reviewer: Claude (gsd-code-reviewer)_
_Depth: standard_
