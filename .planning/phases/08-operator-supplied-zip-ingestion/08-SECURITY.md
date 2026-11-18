---
phase: "8"
slug: "operator-supplied-zip-ingestion"
status: verified
# threats_open = count of OPEN threats at or above workflow.security_block_on severity (the blocking gate)
threats_open: 0
asvs_level: 1
created: "2026-11-18"
---

# Phase 8 — Security

> Per-phase security contract: threat register, accepted risks, and audit trail.

---

## Trust Boundaries

| Boundary | Description | Data Crossing |
|----------|-------------|---------------|
| Operator file → `artifacts/` | An operator-supplied zip, from `--file` or the drop folder, is copied in only through a temp file, a re-hash and an `os.link`. The source is opened `O_NOFOLLOW` and checked for identity and stability | Zip bytes, SHA-256 |
| Inbox → acceptance decision | Acceptance evidence comes only from a fresh read-only `scan_inventory` in the same run. Report files on disk are never trusted (D-139) | Order status, notes, ready-notification fingerprint |
| O365 credential (read-only, tenant-wide) → Graph | Read from the environment only and passed to the unchanged GraphMailbox | Mail metadata |
| Drop folder ↔ repository trees | `drop_dir` must be absolute and must not overlap artifacts/, runs/ or reports/. A dropped file is deleted only after the artifact and sidecar commit, and only if it is still the identical file | File names (rendered), file deletion |
| Sidecar → discovery and publication | One strict reader accepts exactly three key sets; legacy four-key sidecars read as `email_download` | Provenance fields |

---

## Threat Register

| Threat ID | Category | Component | Severity | Disposition | Mitigation | Status |
|-----------|----------|-----------|----------|-------------|------------|--------|
| T-08-01 | Spoofing | `operator_zip.decide` / ingest | high | mitigate | Evidence only from `run_baseline.scan_inventory`. Only an EXPIRED order with no anomalies and allowlisted notes is accepted. No report is read; refusal test writes nothing | closed |
| T-08-02 | Tampering | `download.read_provenance_sidecar` | high | mitigate | Exactly three key sets accepted, `supplied_at` checked by regex and parse, literal-byte pins and a refusal matrix | closed |
| T-08-03 | Information Disclosure | ingest_zip output, sidecar | medium | mitigate | Output only through the closed renderers. The sidecar has no path; `order_id` comes from the validated filename | closed |
| T-08-04 | Tampering | zip content | medium | accept | See AR-P8-01 | closed |
| T-08-05 | Denial of Service | `scan_inventory` per run | low | accept | See AR-P8-02 | closed |
| T-08-06 | Information Disclosure | O365 credential | medium | accept | See AR-P8-03 | closed |
| T-08-07 | Spoofing | `operator_zip.decide` | high | mitigate | Independent differential oracle: 3426 exhaustive and 5000 fuzz cases with 0 leaks and 0 strands, 13 real families, AST import independence. Mutants re-measured | closed |
| T-08-08 | Tampering | filename parsing | high | mitigate | `fullmatch` on `[A-Z0-9]{6}`, no IGNORECASE. An adversarial Unicode and suffix pool is tested. Mutants m7, m8 and m9 caught | closed |
| T-08-09 | Denial of Service | `newer_unauthenticated_message` | medium | accept | See AR-P8-04 | closed |
| T-08-10 | Information Disclosure | output, argparse errors | medium | mitigate | Fixed `parser.error` strings and a fixed `internal_failure`. The `--order` value is only compared. Canary tests | closed |
| T-08-11 | Elevation of Privilege | import graph | medium | mitigate | Isolated-interpreter import test: none of 9 forbidden modules (no psycopg) is loaded | closed |
| T-08-12 | Tampering | source open | high | mitigate | `lstat` + `S_ISREG`, `O_RDONLY\|O_NOFOLLOW\|O_NONBLOCK`, `fstat` identity check | closed |
| T-08-13 | Tampering | source inside artifacts/ | high | mitigate | `_inside_artifacts` fails closed on an unresolvable path and runs before the open (mutant mE) | closed |
| T-08-14 | Tampering | half-written source | medium | mitigate | Stability check on dev, ino, size and mtime_ns, a re-hash, and a copy re-check (mutant mF) | closed |
| T-08-15 | Denial of Service | zip bomb / huge central directory | medium | mitigate | `[extraction]` central-directory ceilings and `[download] max_bytes` are checked before the scan and on the copy; extraction re-checks the real bytes | closed |
| T-08-16 | Tampering | existing artifact pair | high | mitigate | Exclusive `mkdir` of `superseded-<UTC>`, renames only into it, and `os.link` that refuses an existing name. Review fixes restore the pair on a failed publish or half-done archive, never over an occupied name; only an empty directory this call created is removed | closed |
| T-08-17 | Repudiation | crash between commit points | low | mitigate | Crash windows d, d', e, f, g and h tested with reruns. A missing sidecar fails closed as `provenance_unavailable`. The temp file is git-ignored | closed |
| T-08-18 | Denial of Service | drop_dir overlapping artifacts/runs/reports | high | mitigate | Config overlap and raw-string shape checks plus the library `_check_drop_dir` guard (mutant mL) | closed |
| T-08-19 | Tampering | drop-file delete | high | mitigate | Delete only after link and sidecar, and only after a `_same_file` identity re-check (mutant mJ). An unwritable folder is refused up front (753ce29), and a kept file is a run failure (f5465af) | closed |
| T-08-20 | Tampering | symlink/junction in drop folder | high | mitigate | `is_file(follow_symlinks=False)`, preflight `lstat`/O_NOFOLLOW, and a symlinked drop_dir is refused (mutant mK) | closed |
| T-08-21 | Information Disclosure | ignored-file names in output | medium | mitigate | `render_drop_file_name` filter; an unrendered name is refused; the drop directory never appears in output. Bare-name echo accepted by the operator (PROHIB-28) | closed |
| T-08-22 | Spoofing | case-insensitive DrvFs lookups | medium | mitigate | Names only from `os.scandir` + fullmatch; paths built only from scandir names | closed |
| T-08-23 | Denial of Service | Graph scan per drop-folder run | low | accept | See AR-P8-05 | closed |
| T-08-24 | Tampering | repository artifacts/ and runs/ | high | mitigate | Scratch config roots. The 08-05 before/after digests are equal; the auditor re-checked that no operator_zip sidecar or superseded-* exists in the repository | closed |
| T-08-25 | Tampering | operator's original zip | high | mitigate | `--file` only reads its source (no-link test). Live: a byte-identical preserved copy was used and re-hashed after the run | closed |
| T-08-26 | Information Disclosure | 08-05-SUMMARY, terminal output | medium | mitigate | Event validators. The SUMMARY has no path, URL, Graph ID or credential name, and describes the credential as read-only but tenant-wide | closed |
| T-08-27 | Elevation of Privilege | live database | high | mitigate | Only ingest_zip.py and discover_order.py ran live; neither loads psycopg (import probe + test) | closed |
| T-08-28 | Information Disclosure | O365 credential (live proof) | medium | accept | See AR-P8-06 | closed |
| T-08-SC | Tampering | supply chain | low | accept | See AR-P8-07 | closed |

*Status: open · closed · open — below high threshold (non-blocking)*
*Severity: critical > high > medium > low — only open threats at or above workflow.security_block_on count toward threats_open*
*Disposition: mitigate (implementation required) · accept (documented risk) · transfer (third-party)*

---

## Accepted Risks Log

| Risk ID | Threat Ref | Rationale | Accepted By | Date |
|---------|------------|-----------|-------------|------|
| AR-P8-01 | T-08-04 | The inbox evidence proves the order exists and has expired, not that the supplied bytes are that order's data. The operator is the trust anchor for content. The sidecar's SHA-256, `source: operator_zip` and `supplied_at` make a substitution auditable, and the unchanged extraction, discovery and staging validation remain the content guard | operator (08-01 threat model) | 2026-11-10 |
| AR-P8-02 | T-08-05 | One read-only Inbox scan per run (about 421 messages, about 2 minutes live), made only after the name check and local preflight pass | operator (08-01 threat model) | 2026-11-10 |
| AR-P8-03 | T-08-06 | Unchanged v0.1 residual (Phase 6 AR-01, AR-P7-02). The O365 application credential is read-only but tenant-wide. Phase 8 reads it only from the environment and passes it to the unchanged GraphMailbox; it is never printed or stored | operator (08-01 threat model) | 2026-11-10 |
| AR-P8-04 | T-08-09 | A forged or unauthenticated newer message can stall one order's ingest. This fails closed and affects availability only. The refusal has its own reason, `zip_order_newer_unauthenticated`, with a review hint. Operator resolution is backlog 999.3 | operator (08-02 threat model) | 2026-11-10 |
| AR-P8-05 | T-08-23 | One scan per drop-folder run, made only when a candidate passed the local checks; an empty or ignore-only folder makes no Graph call | operator (08-04 threat model) | 2026-11-10 |
| AR-P8-06 | T-08-28 | The two D-147 live scans used the read-only but tenant-wide credential; the operator ran both mailbox-reading commands personally. No credential value appears in any record | operator (08-05 threat model; live proof) | 2026-11-16 |
| AR-P8-07 | T-08-SC | No package installs. flake.nix and flake.lock are unchanged across the phase; the new modules use only the standard library and in-repo modules | operator (plan threat models) | 2026-11-10 |

*Accepted risks do not resurface in future audit runs.*

---

## Audit Notes (non-blocking)

- **IN-06 (T-08-19), for Phase 9:** the "kept drop file is a run failure" rule lives only in the CLI renderer. The batch must repeat it. The current hint is also misleading when a file was re-saved during the run.
- **IN-03 (T-08-18), for Phase 9:** the library's `_check_drop_dir` guards only artifacts/. The batch must load drop_dir through `load_operator_zip_config` to keep the runs/ and reports/ overlap guard.
- **IN-01 (T-08-21):** free-text names of ignored files are echoed. The operator accepted this under PROHIB-28 on 2026-11-18.
- **IN-04 (T-08-17):** an injected naive clock passes archive and link, then fails at the sidecar write, leaving a zip with no sidecar. This fails closed downstream. Hardening: check tzinfo right after `clock()`.
- **IN-05 (T-08-16/17):** in documented half-written states a live zip has no sidecar until a rerun succeeds. A manual `read_mailbox.run_provenance` backfill in that window could write an email-source sidecar for it.
- **Residual race (T-08-19):** POSIX cannot exclude a swap between the identity `lstat` and the `unlink` (documented in operator_zip.py).
- **T-08-22:** the case-variant tests run only on case-sensitive filesystems. DrvFs behaviour, including the 753ce29 `os.access` check, has not been run live. The operator accepted the offline evidence on 2026-11-18.
- **Mutants:** the auditor re-measured m2, m7, m8, m9, mE, mF, mJ, mK and mL, and all matched the recorded counts. The rest rest on the SUMMARY tables.
- **T-08-24 digest:** the listing digest includes directory mtimes, and every full-suite run bumps the artifacts/ mtime (`test_root_level_output_root_is_ignored`). It was re-checked by file count and content instead.
- **1MJGW0 for Phase 9:** the scratch artifacts and preserved copy were cleaned up, so Phase 9 staging of 1MJGW0 needs the zip supplied again.

---

## Security Audit Trail

| Audit Date | Threats Total | Closed | Open | Run By |
|------------|---------------|--------|------|--------|
| 2026-11-18 | 29 | 29 | 0 | gsd-security-auditor (ASVS L1, block_on high) |

---

## Sign-Off

- [x] All threats have a disposition (mitigate / accept / transfer)
- [x] Accepted risks documented in Accepted Risks Log
- [x] `threats_open: 0` confirmed
- [x] `status: verified` set in frontmatter

**Approval:** verified 2026-11-18
