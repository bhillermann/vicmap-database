---
phase: "9"
slug: "batch-orchestrator"
status: verified
# threats_open = count of OPEN threats at or above workflow.security_block_on severity (the blocking gate)
threats_open: 0
asvs_level: 1
created: "2026-11-27"
---

# Phase 9 — Security

> Per-phase security contract: threat register, accepted risks, and audit trail.

---

## Trust Boundaries

| Boundary | Description | Data Crossing |
|----------|-------------|---------------|
| Graph scan (O365, read-only but tenant-wide) → decision | Inbox evidence classified by the unchanged inventory; the batch only decides on it | see plan threat models |
| Local sidecar on disk → decision | A local JSON file whose fingerprint decides skip, recognise or load | see plan threat models |
| Batch → operator output and reports | stdout, stderr, inventory.json and batch.json | see plan threat models |
| Operator flag `--accept-review` → decision | An operator-typed fingerprint that can clear a hold | see plan threat models |
| Scan rows → decision | Classified inbox evidence, including sender-influenceable notes (IN-01) | see plan threat models |
| Concurrent processes → artifacts/, runs/, drop folder | Two writers could corrupt shared state | see plan threat models |
| Filesystem under runs/ → lock file | A planted file or symlink at the lock path | see plan threat models |
| Loader role → vicmap_audit | The pipeline's least-privileged writer; append-only | see plan threat models |
| Batch process → database session | One advisory-lock session per run | see plan threat models |
| Test process → REAL database | Live tests share the production server | see plan threat models |
| Graph (O365, read-only but tenant-wide) → re-fetched MIME | Mail content is untrusted until origin and link checks pass | see plan threat models |
| Archive link → network | An attacker-influenced URL that must stay inside the allowlist | see plan threat models |
| Drop folder (operator files) → planner | Untrusted names and bytes, read only | see plan threat models |
| runs/ tree (written by earlier runs, possibly tampered) → recognition and cleanup | Names, symlinks and manifest files on disk | see plan threat models |
| Audit and publication state → recognition | The marker and live OID that prove an earlier publish | see plan threat models |
| vicmap_audit and vicmap (REAL database) → show_audit output | Durable records rendered to the operator's terminal | see plan threat models |
| Batch results → batch.json | Operator-facing report written to disk | see plan threat models |
| Batch process → REAL database (loader and reader logins) | Ledger writes, promotion, reader proof | see plan threat models |
| Batch process → artifacts/, runs/ | Downloads, unpacking, cleanup | see plan threat models |
| Environment → batch | The two database passwords and the O365 credential (read-only but tenant-wide) | see plan threat models |
| Drop folder (operator-owned, possibly DrvFs) → artifacts/ | Untrusted files enter through Phase 8's verified move | see plan threat models |
| Operator flags (`--accept-review`, `--order`, `--dry-run`) → decisions | Typed input that can clear holds or narrow a run | see plan threat models |
| Audit records → batch.json | Data rendered into the operator report | see plan threat models |
| Every step's failure → the run's ledger and exit code | What the operator and the next run rely on | see plan threat models |
| Operator's shell (O365 read-only but tenant-wide; loader and reader passwords) → REAL inbox and database | The only place real reads and writes happen | see plan threat models |
| Batch → vicmap.* in QGIS | New and replaced tables become visible to users | see plan threat models |
| Live output → 09-11-SUMMARY.md | A committed planning record | see plan threat models |

---

## Threat Register

Built from the `<threat_model>` blocks of 09-01..09-11. It was verified against HEAD ce0bff9, after the code-review fixes CR-01 and WR-01..WR-04. The auditor ran the Phase 9 test modules locally; all passed with no skips. It also fed decision mutants through the committed oracle, which caught every one: the leak count was above 0 for each mutant and 0 for the real code.

| Threat ID | Category | Component | Severity | Disposition | Mitigation | Status |
|-----------|----------|-----------|----------|-------------|------------|--------|
| T-09-01 | Information Disclosure | batch.py output, report.py batch.json | high | mitigate | Output only through SuccessEvent/SafeFailure classmethods and `evidence._require_*` validators; the six new events carry no path, URL, subject or message ID; a canary test scans stdout, stderr and batch.json for graph IDs, URLs and paths (PROHIB-38). | closed |
| T-09-02 | Tampering | run_baseline.py production path | high | mitigate | Without an injected runtime the command keeps D-98's refusal before reading config, so it cannot run unlocked or unaudited before Plan 09-08; pinned by the unchanged refusal tests. **Audit:** superseded by 09-08. The production path always runs under locks and the ledger (`production_runtime`). | closed |
| T-09-03 | Spoofing | batch_plan.decide_action | high | mitigate | Only a clean row (selected message, expiry, no anomaly, notes within {earlier_order_issue}) is loaded; D-155 holds instead of falling back; type-checked enums; literal anchors here and the Plan 09-02 oracle (PROHIB-32). | closed |
| T-09-04 | Denial of Service | batch.process_order | medium | mitigate | Each order runs inside its own exception mapping; only KeyboardInterrupt and SystemExit escape; the isolation test proves a failing first order does not stop the second. | closed |
| T-09-05 | Repudiation | run_batch exit code | medium | mitigate | `exit_code` is a pure function of closed statuses (D-164), pinned by anchors here and the Plan 09-02 oracle (PROHIB-42). | closed |
| T-09-06 | Spoofing | batch_plan.apply_acknowledgements | high | mitigate | Exact-length, equality-only fingerprint match per note; every newer note must be acknowledged; an unmatched flag is a run failure; the row's selection and status never change; prefix and clear-all mutants measured as caught (PROHIB-36). | closed |
| T-09-07 | Tampering | batch_plan decision functions | high | mitigate | Independent oracle (no shared helpers, no `re`), enumeration plus 5000 fuzz with leak 0, ast-enforced independence, 14 measured mutants (PROHIB-32, PROHIB-42). | closed |
| T-09-08 | Denial of Service | IN-01 hold forged by an unauthenticated message | low | accept | Accepted risk AR-P8-04 carried forward: a forged newer message can hold one order; it fails closed and the operator clears it with the exact fingerprint. | closed (accepted) |
| T-09-09 | Tampering | ingest_zip.py, stage_order.py, publish_order.py vs a running batch | high | mitigate | Each CLI takes `flock` on runs/.batch.lock before any file, scan or database action and refuses with batch_lock_held; proven with a subprocess holder (PROHIB-35). | closed |
| T-09-10 | Tampering | runlock.acquire_run_lock | medium | mitigate | `O_NOFOLLOW` refuses a planted symlink (tested, target untouched); mode 0o600; `O_CLOEXEC` so an exec'd ogr2ogr never inherits it. | closed |
| T-09-11 | Denial of Service | stale lock after a crash | medium | mitigate | `flock` is released by the kernel on process death (measured 300/300); no lock-file deletion or stale detection exists to get wrong. | closed |
| T-09-12 | Tampering | extracted stage/publish sequences | medium | mitigate | Extraction within the same module keeps every patched name; existing CLI tests pass unchanged and new tests pin the call order. | closed |
| T-09-13 | Tampering | vicmap_audit.batch_runs, run_orders | high | mitigate | `GRANT SELECT, INSERT` only; no UPDATE, DELETE, TRUNCATE (proven live as the loader); the DDL text test forbids ALTER/UPDATE/DELETE/DROP/TRUNCATE/REVOKE; CHECK regexes mirror the closed vocabulary. | closed |
| T-09-14 | Repudiation | batch run history | medium | mitigate | A started and a finished row per run (D-176): a run that crashed shows a started row with no finished row. | closed |
| T-09-15 | Information Disclosure | vicmap_audit to the reader role | medium | mitigate | The reader role is never named and gets nothing (text test plus the has_schema_privilege check at provisioning). | closed |
| T-09-16 | Elevation of Privilege | audit.preflight_ownership | high | mitigate | Read-only: the same snapshot statement as claim_targets, no INSERT (fake-cursor test); claim_targets inside the promotion transaction remains the authority (PROHIB-39). | closed |
| T-09-17 | Tampering | live tests against the REAL database | high | mitigate | Every live write is in a superuser transaction that is rolled back; the advisory key is pid-derived and asserted unequal to BATCH_LOCK_KEY; no vicmap table is touched (PROHIB-41). | closed |
| T-09-18 | Denial of Service | advisory lock after a power loss or partition | low | accept | RESEARCH A1: the server may keep the session until TCP keepalives notice; keepalives are set to 30/10/3 and the file lock (kernel-released) is the primary guard; the operator can end the session with pg_terminate_backend. **Audit:** the numbers changed in CR-01. The server side is now 60/30/10 (about 6 min) and the client side has keepalives plus `tcp_user_timeout=300000`. | closed (accepted) |
| T-09-19 | Elevation of Privilege | provisioning | high | mitigate | Only the operator commits the superuser script, by hand, at Task 3 (D-126/D-179); the executor runs the script text only inside test transactions that are always rolled back, and never commits DDL. | closed |
| T-09-20 | Spoofing | batch_download.resolve_download_target | high | mitigate | Re-verifies the authenticated origin of the exact selected message, requires one link naming this order, and refuses on any doubt; never falls back to another message (PROHIB-32). | closed |
| T-09-21 | Information Disclosure / Tampering | archive link (SSRF) | high | mitigate | `allowed_https_target` against [download] hosts and prefixes, then `download_artifact`'s per-hop guards; the URL is excluded from repr, never stored, rendered or put in an exception (tested). | closed |
| T-09-22 | Tampering | older artifact pair during D-161 | high | mitigate | Archive into an exclusive microsecond directory, restore on any download failure, never unlink in artifacts/ (PROHIB-34); tested for every failure row. | closed |
| T-09-23 | Denial of Service | disk during download | medium | mitigate | Check 1 (`space_ok`) before archive or download; `[download] max_bytes` still bounds the transfer. | closed |
| T-09-24 | Tampering | plan_drop_folder | medium | mitigate | Read-only by construction (no copy, link, rename, unlink, mkdir); before/after tree equality test. | closed |
| T-09-25 | Information Disclosure | O365 credential | medium | accept | Unchanged v0.1 accepted residual (AR-P8-03): read-only but tenant-wide, environment only, never printed (PROHIB-37). | closed (accepted) |
| T-09-26 | Tampering / Elevation of Privilege | batch_local.clean_run_directory | high | mitigate | Path built only from fullmatch-validated parts; lstat refuses a symlinked run or order directory; inner symlinks unlinked as links; rmtree only per real child directory (symlink-attack resistant here); escape tests with outside sentinels (PROHIB-34). | closed |
| T-09-27 | Repudiation / Spoofing | batch_local.recognise_published | high | mitigate | Requires a digest-verified manifest matching the sidecar's sha, size and fingerprint, a re-hash of the zip bytes, a RESUME verdict (marker equals live OID, staging absent) and the order owning every target; every read error fails the order (PROHIB-33). | closed |
| T-09-28 | Denial of Service | disk during unpack | medium | mitigate | `unpack_space_ok` at free_space_multiple (5, bounded 1-100) times the real size; [extraction] ceilings still bound a lying archive. | closed |
| T-09-29 | Tampering | config `[batch]` | low | mitigate | Exact key set, bounded integer, bool/float/string refused; unknown sections still rejected by every loader. | closed |
| T-09-30 | Information Disclosure | show_audit.py, batch.json | high | mitigate | Only closed SuccessEvent/SafeFailure output and validator-checked report scalars; canary tests for Graph IDs, URLs, hosts and paths; no DSN or password ever rendered (PROHIB-38). | closed |
| T-09-31 | Elevation of Privilege / Tampering | show_audit.py | medium | mitigate | One read-only repeatable-read transaction (`read_transaction`) as the loader; SELECT only; identifiers composed with `sql.Identifier`. | closed |
| T-09-32 | Repudiation | stale operator actions | low | mitigate | supply_zip and review actions filtered only on recorded outcomes of this run; collision rows added from recorded refusals (RESEARCH Pitfall 8). | closed |
| T-09-33 | Tampering | live tests against the REAL database | high | mitigate | Seeds live only inside a rolled-back superuser transaction with a pid-scoped schema; nothing is committed. | closed |
| T-09-34 | Tampering | production run without exclusion | high | mitigate | File lock, then advisory lock, both before the scan; liveness checked before every order; tested with a real holder process (PROHIB-35). **Audit:** CR-01 added `check_alive` before stage and publish, checked against the live `pg_locks` row. | closed |
| T-09-35 | Repudiation | audit writes | high | mitigate | Intake, outcome and run_orders writes are separate committed transactions; a failed write fails that order; the crash windows recover through recognition (Plan 09-10 proves them). | closed |
| T-09-36 | Spoofing | identical zip bytes for two orders | medium | mitigate | AuditLedger reads back the artifacts owner when the insert is a repeat and refuses another order's zip (batch_artifact_order_conflict), rolling back. | closed |
| T-09-37 | Elevation of Privilege | ownership | high | mitigate | Read-only preflight before staging plus the unchanged claim_targets guard inside the promotion transaction; both refusals name both orders (PROHIB-39). | closed |
| T-09-38 | Information Disclosure | passwords | medium | mitigate | Both read from the environment only, required up front, never rendered; the reader password reaches only reader verification and publication. | closed |
| T-09-39 | Tampering | cleanup after publish | high | mitigate | Only `batch_local.clean_run_directory` on the run directory this order's discovery created, after a successful publish; refusal keeps the publish (PROHIB-34). **Audit:** WR-04 also runs the same guarded cleanup on a recognised order's earlier run folder and keeps its proof files. | closed |
| T-09-40 | Repudiation | recognition | high | mitigate | Recognised only through predicate P plus a fresh reader proof; no marker or backfill written; the live table is untouched (PROHIB-33). | closed |
| T-09-41 | Tampering | drop_dir overlapping runs/ or reports/ (IN-03) | high | mitigate | drop_dir only through `load_operator_zip_config`, whose overlap rule covers artifacts, runs and reports; tested with a drop_dir inside runs/. | closed |
| T-09-42 | Repudiation | a kept drop file (IN-06) | medium | mitigate | The batch repeats the CLI's rule: failure line with the D-178 hint, drop_folder.run_failed, exit 1 (PROHIB-42). | closed |
| T-09-43 | Spoofing | `--accept-review` | high | mitigate | Strict argparse shape; exact equality on the configured fingerprint length through the proven pre-pass; unmatched flags stop the run before any order; review_ack recorded in run_orders (PROHIB-36). | closed |
| T-09-44 | Tampering | `--dry-run` side effects | high | mitigate | Read-only drop-folder planner; no ledger, stage, publish or reader call; no staging-privilege probe; before/after tree equality in tests (PROHIB-40). | closed |
| T-09-45 | Information Disclosure | batch.json report data | medium | mitigate | Only validated scalars through Plan 09-07's assembler; drop-file names only through `render_drop_file_name` (PROHIB-38). | closed |
| T-09-46 | Denial of Service | a forged unauthenticated message holding an order | low | accept | AR-P8-04 carried forward; cleared by the operator's exact acknowledgement. | closed (accepted) |
| T-09-47 | Repudiation | crash windows between promotion and the ledger | high | mitigate | Three crash-window tests prove the next run recovers through skip, retry or recognition without a reload (PROHIB-33). | closed |
| T-09-48 | Denial of Service | an exception escaping per-order isolation | medium | mitigate | A matrix of at least 40 injection points proves each failure is recorded and the next order still runs. | closed |
| T-09-49 | Repudiation | exit code | medium | mitigate | Every matrix row checks the exit against `batch_plan.exit_code` of the recorded statuses (PROHIB-42). | closed |
| T-09-50 | Information Disclosure | failure output | medium | mitigate | Every row scans stdout, stderr and batch.json for the canary Graph ID, URL, host and paths. | closed |
| T-09-51 | Tampering | vicmap.* tables during the real run | high | mitigate | A reviewed dry run first; the shared ownership guard refuses another order's or an unowned table; one transaction per order; the operator checks QGIS against show_audit.py afterwards (PROHIB-33). | closed |
| T-09-52 | Tampering | artifacts/, runs/, the operator's originals | high | mitigate | The batch never unlinks in artifacts/ and cleans only its own run directories; the originals and the holding folder are never touched; only drop-folder files the batch accepted are removed (PROHIB-34). | closed |
| T-09-53 | Elevation of Privilege | executor actions | high | mitigate | The operator runs every mailbox and database-writing command; the executor's database access is read-only catalogue and audit counts (PROHIB-41). | closed |
| T-09-54 | Tampering | a concurrent invocation | high | mitigate | Proven live: a second invocation during the re-run exits 1 with batch_lock_held (PROHIB-35). | closed |
| T-09-55 | Information Disclosure | 09-11-SUMMARY.md and pasted output | medium | mitigate | Output carries no paths, URLs or IDs by construction; the SUMMARY records no drop-folder path or credential; the credential is described as read-only but tenant-wide (PROHIB-37). | closed |
| T-09-56 | Denial of Service | local disk during the run | medium | mitigate | Both free-space checks skip an order with a recorded reason; the operator checks `df -h` first. The database server's free space is not checked (D-169), a recorded known gap; a full database fails one layer closed (D-43). **Audit:** residual. The host-drive keys (WR-02) are opt-in, and the database disk stays `not_checked` (backlog 999.2). | closed |
| T-09-57 | Information Disclosure | O365 credential | medium | accept | Unchanged v0.1 accepted residual (AR-P8-03/AR-P8-06): read-only but tenant-wide, used only in the operator's shell. | closed (accepted) |
| T-09-58 | Tampering | prune_staging.py, vicmap_acquire/staging_prune.py, audit.drop_stale_staging_table (added by review fix WR-03) | high | mitigate | Lists only unless `--yes` is given; the age bound is 1h to 3650d. It takes the file lock, then the batch advisory lock, and runs `check_alive` before each drop. It acts only on generated `<target>_<ts>` names, relkind 'r', in the configured staging schema. It re-checks the OID and the publication marker under ACCESS EXCLUSIVE, then runs a plain `DROP TABLE` built with `sql.Identifier` and no CASCADE. Output is closed-vocabulary. Covered by tests/test_staging_prune.py (20 tests) and a live run on the dev database (09-VERIFICATION human item 5). Registered after the fact from audit flag UF-1. | closed |
| T-09-SC (x11, one per plan) | Tampering | npm/pip/cargo installs | low | accept | No package installs. | closed (accepted) |

*Status: open · closed · open — below high threshold (non-blocking)*
*Severity: critical > high > medium > low — only open threats at or above workflow.security_block_on count toward threats_open*
*Disposition: mitigate (implementation required) · accept (documented risk) · transfer (third-party)*

---

## Accepted Risks Log

| Risk ID | Threat Ref | Rationale | Accepted By | Date |
|---------|------------|-----------|-------------|------|
| AR-P9-01 | T-09-08, T-09-46 | An order whose newest mail is unauthenticated is held, and only an acknowledgement of its exact fingerprint clears the hold. This fails closed and costs availability only. Carries forward AR-P8-04. | operator (plan time), re-checked by audit | 2026-11-27 |
| AR-P9-02 | T-09-18 | Keepalives cannot detect a vanished client instantly. The values are now 60/30/10 server-side, plus client-side keepalives and `tcp_user_timeout=300000` (CR-01). The file lock remains the primary guard on one host, and `check_alive` runs before stage and publish. | operator (plan time), re-checked by audit | 2026-11-27 |
| AR-P9-03 | T-09-25, T-09-57 | The O365 credential is read-only but tenant-wide. It goes only from the environment to the unchanged GraphMailbox and is never printed. Carries forward AR-P8-03 and AR-P8-06. | operator (plan time), re-checked by audit | 2026-11-27 |
| AR-P9-04 | T-09-SC (x11) | No new packages: stdlib and in-repo modules only. psycopg and requests were already dependencies. flake.nix and flake.lock are unchanged in Phase 9. | operator (plan time), re-checked by audit | 2026-11-27 |
| AR-P9-05 | T-09-56 (residual) | The default disk checks measure the filesystem that holds runs/, which under WSL is the virtual disk. The host-drive keys `free_space_check_paths` and `min_free_bytes` are opt-in, and the operator enables them in their local config (09-VERIFICATION human item 2). The database server's disk is not checked (D-169, backlog 999.2). | operator | 2026-11-27 |

Open info items from the code review (non-blocking): IN-01 (the first lock heartbeat comes after the scan and gather) and IN-02 (`staging_schema` is not refused when it equals `vicmap_audit` or `pg_*`; the prune tool's name pattern and marker check bound it). WR-05 (no extra opt-in for live tests) was skipped by operator decision.

---

## Security Audit Trail

| Audit Date | Threats Total | Closed | Open | Run By |
|------------|---------------|--------|------|--------|
| 2026-11-27 | 69 | 69 | 0 | gsd-security-auditor (sonnet), HEAD ce0bff9 |

---

## Sign-Off

- [x] All threats have a disposition (mitigate / accept / transfer)
- [x] Accepted risks documented in Accepted Risks Log
- [x] `threats_open: 0` confirmed
- [x] `status: verified` set in frontmatter

**Approval:** verified 2026-11-27
