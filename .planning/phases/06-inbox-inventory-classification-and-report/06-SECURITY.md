---
phase: "6"
slug: "inbox-inventory-classification-and-report"
status: verified
# threats_open = count of OPEN threats at or above workflow.security_block_on severity (the blocking gate)
threats_open: 0
asvs_level: 1
created: "2026-11-04"
---

# Phase 6 — Security

> Per-phase security contract: threat register, accepted risks, and audit trail.

---

## Trust Boundaries

| Boundary | Description | Data Crossing |
|----------|-------------|---------------|
| Mailbox → inventory | Graph metadata and MIME for every Inbox message; sender, subject, headers and body are untrusted input | Mail content (untrusted); read through the read-only but tenant-wide O365 credential |
| Exchange `Authentication-Results` → origin check | The only per-message trust signal for "this came from DataShare"; parsed raw and pinned to the trusted authserv-id (R1) | Auth verdicts (untrusted text, trusted only when Exchange-stamped) |
| Subject / link → classification | Order IDs and archive links extracted from authenticated mail drive classification only; untrusted senders are informational only | Order IDs, unsigned S3 URLs (never written to the report) |
| Inventory → report / stdout / stderr | One redacted JSON report plus closed-vocabulary events | Fingerprints, masked senders, timestamps; no URLs, subjects, message IDs |
| `vicmap.toml` → policy | Operator config sets sender allowlist, trusted authserv-ids, retention, report dir | Non-secret policy |

---

## Threat Register

| Threat ID | Category | Component | Severity | Disposition | Mitigation | Status |
|-----------|----------|-----------|----------|-------------|------------|--------|
| T-06-01 | Spoofing | inventory origin gate | high | mitigate | Allowlist + total `verify_authenticated_origin` before any accumulator; failure → informational row | closed |
| T-06-02 | Information Disclosure | inventory model / report | high | mitigate | `MessageRef` holds no URL/subject/body; single redaction boundary; ASCII refusal; canary tests | closed |
| T-06-03 | Tampering | `report_dir` config | medium | mitigate | Raw-string component check, containment after resolve, fixed `reports` name, git-ignored | closed |
| T-06-04 | Denial of Service | v0.1 config loaders | medium | mitigate | `[inventory]` optional for v0.1; shared-config regression tests | closed |
| T-06-05 | Information Disclosure | Graph adapter scope | medium | accept | See accepted risks AR-01 | closed |
| T-06-06 | Tampering | subject classifier | medium | mitigate | `re.ASCII`, scoped case-insensitivity, `fullmatch`, 5000-case differential oracle with look-alikes | closed |
| T-06-07 | Spoofing | untrusted order references | high | mitigate | Extractor used only in the untrusted branch; DEECA fixed two-ID template; no MIME fetch | closed |
| T-06-08 | Tampering | expiry / SigV4 parser | medium | mitigate | Printable-ASCII, exact single params, AWS bounds, fail-closed None; 5000-case oracle | closed |
| T-06-09 | Information Disclosure | `expiry.py` purity | medium | mitigate | Stdlib-only imports; AST denylist scan (allowlist check was one-off — see notes) | closed |
| T-06-10 | Information Disclosure | report key set | high | mitigate | Fixed key set, validated IDs, fingerprints, masked senders, ASCII-only write | closed |
| T-06-11 | Spoofing | sender rendering | medium | mitigate | Printable-ASCII, single `@`, `_HOST` fullmatch before masking; 13 rejection cases | closed |
| T-06-12 | Tampering | report write | low | mitigate | Exclusive mkdir, same-dir temp, fsync, atomic replace, scoped cleanup | closed |
| T-06-13 | Spoofing | per-message disposition | high | mitigate | Untrusted senders metadata-only; auth failures per-message; classification unchanged (WR-02 note/action is fail-safe, see notes) | closed |
| T-06-14 | Denial of Service | malformed message content | medium | mitigate | Defective content → one unusable message; only fetch/scan failures abort | closed |
| T-06-15 | Tampering | duplicate message records | medium | mitigate | Conflicting duplicate → `GraphScanFailed`; identical skipped | closed |
| T-06-16 | Denial of Service | Graph throttling | low | accept | See accepted risks AR-02 | closed |
| T-06-17 | Elevation of Privilege | INV-06 read-only boundary | high | mitigate | No download/DB imports; config split; AST + transitive probe + runtime tripwires; operator PROHIB-15 sign-off | closed |
| T-06-18 | Information Disclosure | CLI streams | high | mitigate | Only closed-vocabulary success/failure events; canaries on all streams | closed |
| T-06-19 | Repudiation | no-flag invocation | low | mitigate | Refusal before any config read | closed |
| T-06-20 | Spoofing | authserv-id pin (R1) | high | mitigate | Exact trusted-set membership, version "1", AND across headers; oracle | closed |
| T-06-21 | Spoofing | legacy-shape headers | medium | mitigate | Same required-method/pass/alignment checks under D-112 (no date cutoff) | closed |
| T-06-22 | Tampering | header parsing | medium | mitigate | ASCII-only, strict first segment, raw `compat32` read, `=?` refused, one method per segment | closed |
| T-06-23 | Tampering | `trusted_authserv_ids` config | medium | mitigate | Optional key with closed default, validated in both policies, unknown keys rejected | closed |
| T-06-24 | Denial of Service | genuine-mail stranding | low | accept | See accepted risks AR-03 | closed |
| T-06-25 | Elevation of Privilege | expiry tightening | medium | mitigate | `min(base, signed)`; unreadable query → expired; oracle counts looser as leak | closed |
| T-06-26 | Tampering | `link_retention_days` | medium | mitigate | Required, integer 1..90, bool rejected, must exceed margin; ships 15 (D-109) | closed |
| T-06-27 | Tampering | link recognition / Safe Links | low | mitigate | Only `Order_<ID>.zip` counts; 0/2+ links ambiguous; off-policy host unusable; no unwrapping (D-108) | closed |
| T-06-28 | Repudiation | report provenance | low | mitigate | Retention and margin written in report; anomalies carry fingerprint + time | closed |
| T-06-SC | Tampering | supply chain | low | accept | See accepted risks AR-04 | closed |
| T-06-INFO-01 | Tampering | `url_policy.py` extraction (review WR-06) | low | mitigate | Pure delegation from `download.validate_https_target` to `allowed_https_target`; tests/test_download.py 48 OK. Informational entry registered at audit | closed |

*Status: open · closed · open — below high threshold (non-blocking)*
*Severity: critical > high > medium > low — only open threats at or above workflow.security_block_on count toward threats_open*
*Disposition: mitigate (implementation required) · accept (documented risk) · transfer (third-party)*

---

## Accepted Risks Log

| Risk ID | Threat Ref | Rationale | Accepted By | Date |
|---------|------------|-----------|-------------|------|
| AR-01 | T-06-05 | The O365 application credential is read-only but tenant-wide, not mailbox-scoped. This phase only reads more history from the same Inbox; Graph permissions, endpoints and `graph.py` are unchanged | operator (06-01 threat model) | 2026-09-30 |
| AR-02 | T-06-16 | Graph throttling during per-message MIME fetches aborts the run with no report (D-102); the operator re-runs | operator (06-05 threat model) | 2026-09-30 |
| AR-03 | T-06-24 | Stricter origin rules (R1, one-method-per-segment, per-result alignment, version) fail closed; genuine mail can only appear as informational `origin_unauthenticated`. Live check: 0 strands | operator (R1 confirmed) | 2026-11-02 |
| AR-04 | T-06-SC | No package installs; stdlib and in-repo modules only | operator (plan threat models) | 2026-09-30 |
| AR-05 | T-06-21 / D-112 | Legacy-shape Authentication-Results headers are accepted on any date because Exchange emits both shapes for genuine mail. A forged legacy header can only decide the verdict on an inbound path where Exchange adds no header of its own, for example intra-organisation mail or items written into the mailbox by a principal with write access. All 413 observed messages carried exactly one Exchange-stamped header | operator (D-112) | 2026-11-04 |

*Accepted risks do not resurface in future audit runs.*

---

## Audit Notes (non-blocking)

- **T-06-13:** since review WR-02, an auth-failed newer message adds a `newer_unauthenticated_message` note and a review action to the real order row. Classification, selection and counts are unchanged. Phase 9 should treat the note as "needs review", not a permanent refusal (deferred-items.md).
- **T-06-09:** the committed regression test is a denylist and would not catch, for example, `import socket` being added to `expiry.py`. The code is clean today, and an allowlist test is a candidate hardening.
- **T-06-03:** the `is_symlink()` check on the TOML path runs after `.resolve()`. The containment check is what defeats symlink escape (review IN carry-over).

---

## Security Audit Trail

| Audit Date | Threats Total | Closed | Open | Run By |
|------------|---------------|--------|------|--------|
| 2026-11-04 | 30 | 30 | 0 | gsd-security-auditor (ASVS L1, block_on high) |

---

## Sign-Off

- [x] All threats have a disposition (mitigate / accept / transfer)
- [x] Accepted risks documented in Accepted Risks Log
- [x] `threats_open: 0` confirmed
- [x] `status: verified` set in frontmatter

**Approval:** verified 2026-11-04
