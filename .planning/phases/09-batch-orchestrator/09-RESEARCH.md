# Phase 9: Batch Orchestrator - Research

**Researched:** 2026-11-18
**Domain:** sequential per-order orchestration of existing pipeline stages (scan, download or supplied zip, discover, stage, publish), single-run locking on WSL, append-only Postgres audit, disk safety, symlink-safe cleanup, redacted reporting
**Confidence:** HIGH for every in-repo claim (each file below was opened this session and discrete values are quoted); HIGH for lock, disk and cleanup behaviour (measured on this machine and on a throwaway local Postgres, never the real database); MEDIUM for behaviour that depends on live mailbox or live database state that this session was forbidden to probe (called out in the Assumptions Log)

<user_constraints>
## User Constraints (from CONTEXT.md)

### Locked Decisions

#### Locked by earlier phases (not re-asked)
- **The command:** `run_baseline.py` without `--inventory-only` (D-98). It ignores `[mailbox] allowed_order_ids` and `lookback_days`, which remain for the v0.1 CLIs only (D-99).
- **Inbox scan failure:** a failed scan or MIME fetch aborts the run before any order is processed (D-102 pattern).
- **Orders never processed:** orders with no ready notification, order-issue orders, and orders driven by untrusted or unauthenticated mail (D-94, D-95, INV-05).
- **Zip intake:** follows D-136..D-140 and D-149..D-150. Rows in `artifacts` record origin `operator_zip` (D-145).
- **Publishing:**
  - the ownership guard runs in the shared promote path. A table owned by another order hard-stops this order and names both orders; an unowned live table refuses (D-123..D-125);
  - each order is promoted in one transaction (D-66, D-71, D-73);
  - the publication marker is the proof that a publish happened (D-78..D-81, D-83, D-85).
- **Audit:**
  - append-only, with SELECT and INSERT only (D-115);
  - keys follow D-116. OPS-02's completion key is (order, sha256);
  - Phase 9 fills messages, orders, artifacts and outcomes (D-117);
  - the schema is extended additively in `db/provision_vicmap_audit_v2.sql`, which the operator runs by hand as superuser (D-133, D-114, D-126);
  - nothing is backfilled without proof (D-88).
- **Run folders and load order:**
  - run folders are `runs/<order>/<UTC ts>/`;
  - failed and interrupted runs are kept (D-25);
  - layers load one at a time (D-42).
- **STATE obligations:**
  - **IN-01:** `newer_unauthenticated_message` means "needs review", and the hold clears on acknowledgement or on a newer authenticated delivery.
  - **Review IN-06:** a drop file that is still there after the run is a run failure (`zip_drop_file_not_removed`). If the file was re-saved during the run, the hint must not say "remove by hand".
  - **Review IN-03:** load `drop_dir` through `load_operator_zip_config`.
  - **D-109:** link life must be measured.

#### Which orders a run processes, and how it is run
- **D-154 — Eligible orders:**
  - **Downloadable** orders are downloaded, then loaded. They must pass the same clean-order test as zip intake (D-149): a selected message, no anomalies, and every note in `{earlier_order_issue}`.
  - **Expired** orders are loaded only from an accepted zip. That zip is either taken from the drop folder in this run, or is already in `artifacts/` with a sidecar whose `message_fingerprint` matches the scan's selected ready notification.
  - **Every other order** appears in the report only.
- **D-155 — No silent fallback:** if the newest ready email is unusable, an older email's link is never used, in line with D-12 and settling the question D-97 left open. The order is held as "needs review", and the report asks for a zip or a fresh delivery.
- **D-156 — Clearing an IN-01 hold:** use a one-run flag, `--accept-review <ORDER>:<short message fingerprint>`.
  - It clears the hold only for that exact flagged message. A different newer message needs its own acknowledgement.
  - The acknowledgement is recorded in the audit rows.
  - A newer authenticated delivery also clears the hold, with no flag needed.
- **D-157 — Preview and filter:**
  - `--dry-run` scans the inbox and writes the report with each order's planned action (download, use the supplied zip, skip as already published, hold, or wait for a zip). It downloads and loads nothing, and it writes no database rows.
  - `--order <ID>`, which can be repeated, limits a real run to the named orders. It never bypasses eligibility.
- **D-158 — Processing order:** downloadable orders run first, the soonest-expiring link first. Expired orders with a supplied zip follow, by order ID.

#### Failure, retry and "already done"
- **D-159 — Skip rule:** an order is skipped when the zip on disk came from the same ready notification the scan selected (matching `message_fingerprint`) and that zip's (order, sha256) already has a published outcome. Only a new delivery or a new supplied zip causes reprocessing. Skipping never needs a download.
- **D-160 — OK0VUZ, published by v0.1:** the first batch run recognises OK0VUZ as already published and does not reload it. The test is that the latest run's publication marker matches the live table's identity (D-81) and the zip on disk matches that run. The outcome is recorded as *recognised*, not newly published, which is consistent with D-88 because the proof exists. The live table is not touched.
- **D-161 — A newer delivery when a zip is already on disk:** move the old zip and sidecar to `artifacts/superseded-<UTC>/`, using D-137's archive mechanics, then download. This amends D-129's manual move-aside for the batch. download.py:240-256 currently refuses when a file already exists.
- **D-162 — Retries happen only on the next run:**
  - a failed order is recorded and the run continues (BATCH-02);
  - the next run retries it, because a failure is not published;
  - orders waiting for a zip are checked again on every run;
  - nothing is retried within a run.
- **D-163 — Measuring link life (D-109):**
  - every batch download records the link's age (received to download time) and the result;
  - the 2026-11-18 rescue downloads (see specifics) are the first data points;
  - a dead link is recorded as a failure with its age.
- **D-164 — Exit codes:**
  - **non-zero** if any order failed (download, unpack, discovery, staging, publish), hit a cross-order hard-stop, was skipped for disk space, or left a drop file behind (IN-06);
  - **0** for orders waiting for a zip, held for review, or already published, consistent with D-103 and D-146;
  - **non-zero before any order** for a failure that stops the whole run (lock, config, scan).

#### Disk safety and cleanup
- **D-165 — Free-space multiple:** `[batch] free_space_multiple = 5`, applied to the archive size on the filesystem that holds `runs/`. OK0VUZ measured 4.18 times (234 MB zip to 977 MB unpacked).
- **D-166 — Two checks:**
  - before a download, free space must be at least `[download] max_bytes`;
  - after the download and before unpacking, free space must be at least the multiple times the real size.
  - An order skipped at the second check keeps its zip.
- **D-167 — After a successful publish:**
  - delete the unpacked delivery (the .gdb and companion files) from the run folder;
  - keep `manifest.json` with its digest sidecar, and `summary.json`. These are the EVID-01 proof and the input to adoption;
  - always keep the zip, its sidecar and its sha256 (BATCH-06).
  - This deliberately softens BATCH-06's "remove the run directory" wording.
- **D-168 — Older leftovers are left in place:** earlier run folders and failed runs' staging tables are not deleted. The report lists them with their sizes so the operator can prune.
- **D-169 — Database disk:** only local disk is checked. Postgres storage is not on this machine, which is recorded as a known gap. A full database already fails closed per layer (D-43).

#### Audit records, lock and inspection
- **D-170 — New audit tables:** two additive tables go into `provision_vicmap_audit_v2.sql`, run by hand as superuser at a blocking checkpoint (D-126):
  - `batch_runs`: one row per run, with start, finish, result and counts;
  - `run_orders`: one row per order per run, with status, reason code, a nullable sha256, and any review acknowledgement.
  - `outcomes` stays the published ledger that OPS-02 reads.
  - Grants follow D-115: the loader gets SELECT and INSERT, and the reader gets nothing.
- **D-171 — Single-run lock:** two locks, both released automatically when the process dies (BATCH-03), so no stale-lock cleanup is needed:
  - a file lock in the repository, taken first. It protects `artifacts/`, `runs/` and the drop folder even when the database is down;
  - a Postgres session advisory lock, held on its own connection for the whole run.
  - A second run exits non-zero before touching anything.
- **D-172 — The single-order CLIs honour the lock:** `stage_order.py`, `publish_order.py` and `ingest_zip.py` take the same lock, and refuse while a batch holds it. This is a deliberate safety amendment to the v0.1 CLIs, as in D-124. `read_mailbox.py` and `discover_order.py` are unchanged.
- **D-173 — Inspecting results:** a new read-only command, `show_audit.py [--order ID] [--run TS]`, runs as the loader. For each order it prints:
  - the last run status and reason;
  - the zip sha256 prefix and its origin;
  - the layer to target-table mapping, with row counts;
  - the owner;
  - the time it was last published.

  Its output is redacted like all other output. The operator uses it to compare against QGIS.

#### Live proof
- **D-174 — Live proof is a full run in one step, at blocking checkpoints:**
  1. The operator provisions the new audit tables.
  2. A `--dry-run` against the real inbox, which the operator reviews.
  3. One full real run of all eligible orders. This creates new `vicmap.*` tables in the REAL database, visible in QGIS. The operator checks the tables and row counts in QGIS and with `show_audit.py`, and reviews any collisions.
  4. An immediate re-run to prove the skip rule, plus a second concurrent invocation to prove the lock.

  The saved zips (see specifics) reach the run through the drop folder.

### Claude's Discretion
- **Module layout:** the library lives in `vicmap_acquire/batch.py`, with `run_baseline.py` as a thin CLI over it. The batch calls library functions, never the v0.1 CLIs.
- **Before each download:** re-fetch the selected message and re-verify its origin and its single link (D-05, D-106, D-112), because the inventory does not keep the link (inventory.py:130-142). The run shares one scan, which is passed to `process_drop_folder`.
- **Drop folder in the batch:**
  - if no drop folder is configured, the step is skipped with a note in the report, not treated as a failure;
  - the IN-06 rule is applied in the batch.
- **Per-order transaction:** reuse `promote_or_resume` with the existing guard, then reader verification, then the outcome row. Message, order and artifact rows are insert-if-new.
- **Names and config:** the batch timestamp and identity, the reason and event names, the lock key, and the `[batch]` keys. Every config loader must tolerate `[batch]` (as D-152 did).
- **Report shape:** `reports/<ts>/batch.json` extends the inventory report and fills in the `not_yet_known` fields.
- **Tests:**
  - an independent differential oracle for the eligibility and skip decision, with mutants (project rule);
  - fault injection at every per-order failure point;
  - live tests use pid-scoped `livetest_*` objects only.

### Deferred Ideas (OUT OF SCOPE)
- Operator marks orders as resolved (999.3).
- Acknowledge-review for `ingest_zip.py`'s D-150 refusal.
- Download resume, automatic retry and backoff (OPS-03), and a daily systemd run (OPS-05).
- Safe Links unwrapping (999.4).
- A database-side free-space check, and pruning of old run folders and `superseded-*` folders.
- Processing orders in parallel.
</user_constraints>

<phase_requirements>
## Phase Requirements

| ID | Description | Research Support |
|----|-------------|------------------|
| BATCH-01 | One command processes every eligible order through acquire, discover, stage, publish | "Library seam table" (Q1), "Eligibility and skip decision table" (Q3), per-order flow diagram; plan 09-01 tracer and 09-05 |
| BATCH-02 | Each order publishes in its own transaction; a failure is recorded and the rest proceed | "Per-order transaction boundaries" (Q10): promotion commits on its own connection, audit writes are separate cursor-based commits; per-order `except Exception` isolation; fault-injection list |
| BATCH-03 | One batch at a time; concurrent second run exits non-zero; lock released on crash | "Locks" (Q6): `fcntl.flock` on `runs/.batch.lock` plus `pg_try_advisory_lock` on a dedicated autocommit connection; measured release on SIGKILL (300 of 300 and 20 of 20) |
| BATCH-04 | A layer owned by a different order hard-stops that order before publication, naming both | The shared guard already exists (`audit.claim_targets`, publish.py:1082); research adds a read-only early preflight after discovery so a doomed order is stopped before the multi-minute staging load; collision capture columns on `run_orders` |
| BATCH-05 | Free disk checked against a configured multiple of archive size; insufficient space skips with a recorded reason | "Disk checks" (Q8): `shutil.disk_usage`, two hook points, `[batch] free_space_multiple`, measured same-device and 4.18 ratio |
| BATCH-06 | After a successful publish the extracted run directory is removed while zip and provenance are retained | "Cleanup" (Q9): keep-list of four names, symlink-safe delete; measured 977.1 MB deleted in 0.025 s |
| BATCH-07 | Non-zero exit when any order failed | Pure exit-code function over the closed status set, oracle-tested (D-164 table) |
| OPS-01 | Durable Postgres audit records for messages, orders, artifacts, layers, load outcomes | D-170 DDL (validated on a scratch cluster, run twice), cursor-based writers, `show_audit.py` join design |
| OPS-02 | Re-run skips (order, sha256) already published; retries failed and waiting orders | Skip rule (D-159) plus the generalised recognition predicate (D-160), which doubles as crash-window recovery |
| RPT-01b | Report lists each order's layers, target tables, load status and last-published delivery | Exact `not_yet_known` fields (report.py:154-157) and how to fill each |
| RPT-02b | Operator actions also list target-table collisions | `collisions` field (report.py:275), source rows, and the stale `supply_zip` filter pitfall |
</phase_requirements>

## Project Constraints (from CLAUDE.md)

No `./CLAUDE.md` or `./.claude/CLAUDE.md` exists, and there is no `.claude/skills/` or `.agents/skills/` directory with a `SKILL.md` (checked this session: `ls CLAUDE.md` failed; `.claude/` holds only `worktrees`). The binding constraints come from the task brief, the user's persisted memory and CONTEXT.md, and the planner must treat them as locked:

- **The real database.** The dev/test DSN is the REAL database. Never run any CLI against the real mailbox or database; never write to `vicmap` or `vicmap_audit`. Because `vicmap_audit` is append-only (the loader has no DELETE), a live test that commits would leave permanent junk rows. Existing live tests therefore run inside a superuser transaction that is always rolled back (tests/test_audit.py:35-82, tests/test_audit_provision.py:144-158), and the audit writers take the caller's cursor and never commit (audit.py:279-287). Phase 9's new writers must follow the same shape.
- **Measure, don't assert.** Numbers in this document were measured this session unless tagged otherwise.
- **Independent differential oracle with mutants** for the eligibility and skip decision (D-159/D-160) and the exit-code decision. Precedent: tests/test_operator_zip_differential.py (oracle must not import the code under test; an `ast` import-independence test enforces it).
- **Credential wording.** The O365 credential is read-only but tenant-wide, never "mailbox-scoped".
- **Tests.** `nix develop path:. -c python -m unittest discover -s tests -p 'test_*.py'`, currently 1380 OK (brief). Never use `python3 -I` to run the suite.
- **Output redaction.** No path, URL, subject, message ID, credential or DSN in any output or report; closed-vocabulary events only (RPT-03).

## Summary

Phase 9 is mostly composition. Every per-step operation already exists as a library function, and the genuinely new code is: a pure eligibility-and-skip decision, a per-order orchestration loop with failure isolation, two locks, a disk guard, a symlink-safe cleanup, two audit tables with cursor-based writers, a recognition predicate, and a report extension. The findings that most change how to plan it:

1. **The batch needs no change to `read_mailbox.py` or `discover_order.py`.** `discover_order.run_discovery` (discover_order.py:102) is already a library entry point, and `read_mailbox.run_acquisition` can be left alone: the batch calls `download.download_artifact` and `download.write_provenance_sidecar` directly. `stage_order.py` and `publish_order.py` keep their whole pipeline inline in `main`; because D-172 edits both anyway, extract the call sequence into same-module library functions there so the CLI and the batch share one ordering (existing tests patch module-level names, which stay valid when code moves inside the same module).
2. **A selected message can be re-fetched by its complete Graph ID.** `MessageRef.graph_message_id` keeps the full ID (inventory.py:116-120), and `GraphMailbox.get_message_mime` fetches it (graph.py:231). The link is dropped on purpose (inventory.py:455-458). `candidates.recognize_candidate` cannot be reused for the re-verify: its subject check only knows the first ready-subject format (candidates.py:176-181), so a message in the `Your order #<ID> is ready to download` format would be wrongly rejected. Compose `origin.verify_authenticated_origin`, `candidates._mime_archive_links` and `url_policy.allowed_https_target` instead. Build a fresh `GraphMailbox` through the same injected `graph_factory` for each re-fetch: the batch can run for hours after the scan, and a token minted for the scan may have expired [ASSUMED: A8]; this also leaves `scan_inventory` and its pinned factory-call counts untouched.
3. **D-160's recognition rule is the same predicate that makes every order crash-safe.** The promotion commits on its own private connection (publish.py:1071-1118), so the audit `outcomes` row can never share its transaction without rewriting `publish.py`. A crash between the promotion commit and the outcome insert leaves a published order with no outcome. If recognition is implemented as a general "an older run directory of this order already published exactly this zip" predicate, the next run records `recognised` instead of reloading 4 million rows. OK0VUZ is just the first instance.
4. **The drop folder cannot carry the rescued zips for orders that are still `downloadable`.** `operator_zip.decide` refuses a downloadable order (operator_zip.py:116-120, 154-155). See Open Question 1.
5. **D-170 needs a small amendment to be append-only-safe.** One row per run with start and finish needs an UPDATE the loader does not have. Recommended: `batch_runs` keyed `(run_id, phase)` with a `started` and a `finished` row. A draft was validated on a throwaway cluster: runs twice, CHECKs fire, UPDATE and DELETE are denied.
6. **The existing tests pin things this phase must change in the same commit:** the vocabulary counts (23 stages, 82 reasons, four places in tests/test_evidence.py), the six-table and exact-grant pins in tests/test_audit_provision.py, the `batch_processing_not_implemented` refusal tests, and the `DriverImportPolicyTest` text scan (a new module that merely mentions the driver name in a comment fails it).

**Primary recommendation:** Build the injected-step loop in `vicmap_acquire/batch.py` first, with the pure decision table in its own module `batch_plan.py` (tracer: one fake-inbox downloadable order, real discovery on the TRACER1 fixture, stubbed stage and publish), put all new closed vocabulary in that first plan, then add locks, audit, real steps and report in parallel waves, and finish with the D-174 blocking live checkpoint. Use `fcntl.flock` for the file lock, a session advisory lock for the database, and cursor-based audit writers so every live test can roll back.

## Architectural Responsibility Map

This is a local CLI pipeline, so the tiers are process layers rather than web tiers.

| Capability | Primary Tier | Secondary Tier | Rationale |
|------------|-------------|----------------|-----------|
| Eligibility, skip, ordering and exit-code decisions | Pure library (`vicmap_acquire/batch.py`, no I/O) | CLI (`run_baseline.py`) renders | Pure so a differential oracle can prove it; D-159/D-160/D-164 are the highest-risk logic |
| Inbox scan and message re-fetch | Graph adapter (`graph.py`, `inventory.py`) | `batch.py` composes | Read-only, one scan per run (D-102, D-139); re-fetch reuses the same authenticated object |
| Download and sidecar | `download.py` | `batch.py` | SSRF-resistant downloader already exists; batch must not re-implement it |
| Archive of an older pair | `operator_zip.py` (D-137 helpers) | `batch.py` | Keeps D-137's "nothing in `artifacts/` is ever unlinked" guarantee in one module |
| Discover, stage, publish | `discover_order.py`, `staging.py`, `publish.py` | `batch.py` | Unchanged stages; the batch only sequences them |
| Single-run exclusion (file) | New stdlib-only module `vicmap_acquire/runlock.py` | `stage_order.py`, `publish_order.py`, `ingest_zip.py`, `batch.py` | Must load no driver (ingest_zip's import probe forbids psycopg) |
| Single-run exclusion (database) | `audit.py` (driver boundary) | `batch.py` | The only modules allowed to touch the driver are staging, publish and audit (tests/test_staging.py:718) |
| Durable audit writes | `audit.py`, cursor-based | `batch.py` owns connection and commit | Append-only plus real DB means writers must take a cursor so tests can roll back |
| Disk guard | `batch.py` (`shutil.disk_usage`) | none | Local only (D-169); pure function over numbers plus one stat call |
| Cleanup | `batch.py` helper | none | Operates only under the configured run root |
| Reporting | `report.py` (assembly) | `run_baseline.py` writes | Reuses the redaction validators; the inventory-only report stays unchanged |
| Inspection | New `show_audit.py` | `audit.py` read helpers | Read-only, loader credential, closed renderers |

## Standard Stack

### Core
| Library | Version | Purpose | Why Standard |
|---------|---------|---------|--------------|
| Python standard library (`fcntl`, `os`, `shutil`, `stat`, `hashlib`, `dataclasses`, `argparse`) | Python 3.14.7 [VERIFIED: `python3 --version` this session] | File lock, disk usage, symlink-safe deletion, hashing, CLI | No new dependency; every needed primitive measured on this host |
| psycopg | 3.3.4 [VERIFIED: `python3 -c "import psycopg; print(psycopg.__version__)"` this session] | Advisory lock connection, audit reads and writes | Already the project's driver (flake.nix, `ps.psycopg`); confined to staging.py, publish.py, audit.py |
| In-repo modules | unchanged | `run_baseline.scan_inventory`, `operator_zip.process_drop_folder`, `discover_order.run_discovery`, `staging.run_staging`, `publish.promote_or_resume`, `audit.record_*` | The batch "calls library functions, never the v0.1 CLIs" (CONTEXT) |

### Supporting
| Library | Version | Purpose | When to Use |
|---------|---------|---------|-------------|
| `postgresql` 18.6 binaries (`initdb`, `pg_ctl`) | 18.6 [VERIFIED: `which initdb` and `select version()` on a scratch cluster this session] | Optional throwaway local cluster for database-backed tests that must never touch the real database | Advisory-lock and `run_orders` tests (no PostGIS needed); see Validation Architecture |
| GDAL `ogr2ogr`/`ogrinfo` | 3.13.2 [VERIFIED: path under `gdal-3.13.2` from `which ogr2ogr`] | Real discovery on the TRACER1 fixture in the tracer plan | Already required by discovery |

### Alternatives Considered
| Instead of | Could Use | Tradeoff |
|------------|-----------|----------|
| `fcntl.flock` | `O_EXCL` lock file | Rejected: a crash leaves the file behind, which needs stale-lock cleanup and violates BATCH-03's "released automatically" |
| `fcntl.flock` | `fcntl.lockf` (POSIX record locks) | Rejected: released when any descriptor on the file is closed in this process, easy to drop by accident |
| Session advisory lock | Table row lock or `LOCK TABLE` | Rejected: needs a transaction held open for the whole run, which hits `idle_in_transaction_session_timeout` and blocks vacuum |
| Cursor-based audit writers | Writers that open their own connection and commit | Rejected: append-only means a live test could never clean up (the loader has no DELETE) |

**Installation:** none. Phase 9 installs no package (flake.nix and flake.lock stay unchanged, as in Phase 8's AR-P8-07).

**Version verification:** no external package is added, so there is nothing to look up on a registry. `psycopg` 3.3.4 and Python 3.14.7 were read from the live interpreter this session.

## Package Legitimacy Audit

No external package is installed or recommended by this phase. The Package Legitimacy Gate (`gsd_run query package-legitimacy check`) was therefore not run, because it checks only packages to be installed. The new modules use the standard library and in-repo modules only.

| Package | Registry | Age | Downloads | Source Repo | Verdict | Disposition |
|---------|----------|-----|-----------|-------------|---------|-------------|
| (none) | - | - | - | - | - | - |

**Packages removed due to [SLOP] verdict:** none
**Packages flagged as suspicious [SUS]:** none

## Architecture Patterns

### System Architecture Diagram

```
operator ──► run_baseline.py [--dry-run] [--order ID]... [--accept-review ORDER:FP]...
                  │   (no flag at all = real run; --inventory-only keeps today's code path and imports)
                  ▼  lazy import, only on the batch path (keeps INV-06's import tests green)
        batch.run_batch(config, environ, injected seams)
                  │
 1  load config ─┬─ [mailbox][download][extraction][discovery][database][inventory][batch]
                  │  [operator_zips] optional: absent => "drop folder skipped" note, never a failure
                  │  any AcquisitionFailure ───────────────────────────────────────► exit 1, no order touched
 2  FILE LOCK  runs/.batch.lock   flock(LOCK_EX|LOCK_NB) ── held ─────────────────► exit 1 batch_lock_held
 3  DB: loader connection (autocommit, idle)  pg_try_advisory_lock(k1,k2) ── held ─► exit 1 batch_lock_held
     + preflight: both passwords present, identity, staging + audit privileges ───► exit 1 on failure
     + write batch_runs(run_id,'started')                      (skipped for --dry-run)
 4  scan_inventory(config, env, graph_factory=..., clock=...) ─ GraphFailure ───────► exit 1 (D-102)
 5  apply acknowledgements: strip acked newer_unauthenticated notes from the scan rows
 6  drop folder: process_drop_folder(inventory_source=lambda: acked_scan)   [real run only]
     per result: render; IN-06 (drop_file_removed is False) and ARTIFACT_WRITE_FAILED/INTERNAL_FAILURE refusals => run failure
 7  gather local state per order: sidecar (sha, fp, source), outcomes ledger, recognition predicate (DB reads only)
 8  decide_actions (PURE)  ──►  ordered plan (D-158)          --dry-run: write report here, exit 0
 9  for each planned order, in order, each wrapped so one failure never stops the loop:
      DOWNLOAD:   refetch+verify ► disk check 1 ► archive older pair ► download ► sidecar ┐
      zip on disk / supplied: ─────────────────────────────────────────────────────────┤
                                                                                         ▼
      record order+message+artifact (commit) ► disk check 2 ► run_discovery ► ownership preflight (read-only)
      ► run_staging + record_validation ► promote_or_resume ► verify_reader_access ► summary.json
      ► record_outcome(published) (commit) ► cleanup run dir ► record run_orders (commit)
      RECOGNISE:  predicate P true ► record_outcome(recognised) + run_orders (no load, live table untouched)
      any failure ► record run_orders(status, reason, sha?, target_table?, owner?) ; zip and run dir kept (D-25)
10  report.json (batch.json) + batch_runs(run_id,'finished',result,counts) ► exit code (D-164)
     locks released by the kernel/server when the process ends, however it ends
```

### Recommended Project Structure
```
vicmap_acquire/
├── batch.py        # NEW: run_batch orchestration loop over injected step callables, audit interleaving, recognition predicate P
├── batch_plan.py   # NEW, pure (no I/O): decide_action, order_plan, apply_acknowledgements, exit_code, disk_ok  (the oracle target)
├── batch_steps.py  # NEW: resolve_download_target (re-fetch), download with archive/restore, clean_run_directory, run timestamps
├── runlock.py      # NEW, stdlib only: acquire_run_lock(run_root) -> RunLock (flock); loads no driver
├── audit.py        # EXTEND: BATCH_RUNS_TABLE, RUN_ORDERS_TABLE, cursor-based writers/readers, advisory-lock open/close
├── operator_zip.py # EXTEND: public archive/restore wrappers, plan_drop_folder (read-only classification for --dry-run)
├── report.py       # EXTEND: assemble_batch_report, write_batch_report (inventory-only path untouched)
├── config.py       # EXTEND: _OPTIONAL_SECTIONS += "batch", BatchConfig, load_batch_config
├── evidence.py     # EXTEND: Stage.BATCH, new ReasonCodes, batch events (all in the FIRST plan)
└── (unchanged)     # discovery, extraction, manifest, staging, publish, download, inventory, graph, origin, url_policy
run_baseline.py     # batch mode behind the same command (lazy import); scan_inventory unchanged
stage_order.py      # lock + extract stage_run_directory(...)      (D-172)
publish_order.py    # lock + extract publish_run_directory(...)    (D-172)
ingest_zip.py       # lock                                         (D-172)
show_audit.py       # NEW read-only CLI (D-173)
db/provision_vicmap_audit_v2.sql   # two appended CREATE TABLE IF NOT EXISTS + two GRANTs
```
Placing the file lock at `runs/.batch.lock` needs no `.gitignore` change because `runs/` is already ignored (`.gitignore`: `runs/`), and adoption skips plain files at the run-root top level ("Plain files and symlinks are ignored and not counted", adoption.py docstring at 270-273), so the lock file cannot be mistaken for an order directory. Every CLI that must take the lock already holds `run_root`: `discovery_config.run_root` (ingest_zip.py:179), `run_config.run_root` (stage_order.py:91, publish_order.py:121).

### Pattern 1: Library seams, one row per step (answers Q1)

None of the existing library functions needs a behaviour change. Two small additive seams and two same-module extractions are recommended; `read_mailbox.py` and `discover_order.py` stay byte-identical (CONTEXT, D-172).

| Step | Exact function the batch calls | Where | Seam change |
|------|--------------------------------|-------|-------------|
| Scan | `run_baseline.scan_inventory(config, environ, *, graph_factory, clock)` | run_baseline.py:66-97 | None. Existing tests count `graph.factory_calls` (tests/test_run_baseline.py:376), so do not touch it; the re-fetch builds its own graph |
| Acknowledge | new pure `apply_acknowledgements(result, acks)` using `dataclasses.replace` on rows | batch.py | New. Keeps `operator_zip.decide` unchanged and lets drop-folder intake honour the acknowledgement |
| Drop folder | `operator_zip.process_drop_folder(drop_dir, *, inventory_source, policy, clock, on_result)` | operator_zip.py:870-969 | None for the real run. `--dry-run` needs a read-only twin `plan_drop_folder(...)` built from the existing `_classify`, `_preflight` and `decide` (the real function copies and deletes) |
| Re-fetch | `GraphMailbox.get_message_mime(id)`, `origin.verify_authenticated_origin`, `candidates._mime_archive_links`, `url_policy.allowed_https_target` | graph.py:231, candidates.py:234, inventory.py:41-43 imports | New composing function; `inventory.py` already imports the private `_mime_archive_links`, so there is precedent |
| Archive older pair | `operator_zip._archive_existing(artifacts_dir, order_id, supplied_at)` and `_restore_archived(...)` | operator_zip.py:417, 387 | Expose public aliases; keep the private names the tests use |
| Download | `download.download_artifact(url, final_path=..., policy=DownloadPolicy(...), progress_sink=..., session_factory=...)` then `download.write_provenance_sidecar(...)` | download.py:604, 269 | None. Build `DownloadPolicy` from `AcquisitionConfig` exactly as read_mailbox.py:379-388 does, and pin parity with a test |
| Verify, extract, discover, manifest | `discover_order.run_discovery(DiscoveryConfig(...), event_sink=...)` | discover_order.py:102 | None. It already calls `verify_artifact`, `extract_artifact`, `discover_layers`, `assign_target_table_names`, `build_manifest`, `write_manifest` |
| Stage | `staging.run_staging(manifest, policy, password=, run_timestamp=, diagnostics_dir=, event_sink=)` then `staging.record_validation(...)` per layer | staging.py:1227, 1146; sequence at stage_order.py:142-169 | Extract `stage_order.stage_run_directory(...)` from `main`; `main` calls it |
| Publish | `publish.promote_or_resume` ► `verify_reader_access` ► `read_layer_validations` ► `assemble_summary` ► `write_summary` ► `summary_to_publication_event` | publish.py:1171, 1263, 1398, 1461, 1685, 1623; sequence at publish_order.py:165-215 | Extract `publish_order.publish_run_directory(...)` from `main`; `main` calls it |
| Audit | `audit.record_order` (343), `record_message` (357), `record_artifact` (383), `record_outcome` (416), `read_outcomes` (447), `read_order_layers` (476) | audit.py | Add cursor-based writers for the two new tables |

Why extract inside `stage_order.py` and `publish_order.py` rather than duplicate: the batch and the CLI then share one call order by construction, and the existing CLI tests patch module-level names (`patch.object(stage_order, "read_manifest", ...)` at tests/test_staging.py:2899-2903; `publish.*` patches in tests/test_publish_order.py), which keep working when the code moves within the same module. Both CLIs use `_most_recent_run_directory`; the batch must not, because it knows the exact run directory its own discovery created (use `manifest.run_directory` and `run_timestamp`).

### Pattern 2: Re-fetch and re-verify the selected message (answers Q2)

What the scan keeps: `OrderInventory.selected_message: MessageRef | None` where `MessageRef` is `graph_message_id: str` (the complete Graph ID), `received_datetime_utc`, `sender` [VERIFIED: inventory.py:116-120 and 133]. What it deliberately drops: the link. `_classify_ready` returns `_ReadyEntry(message_ref, True, None, expires_at)` and the comment says "the URL is dropped straight after and never stored or reported" [VERIFIED: inventory.py:455-458]. The sidecar fingerprint is `fingerprint(graph_message_id, fingerprint_hex_chars)` [VERIFIED: read_mailbox.py:366-368 and operator_zip.py:568-571], so the fingerprint comparison in D-159 needs only the selected message.

Procedure (one function, `resolve_download_target`), run once per order that will be downloaded, immediately before the disk check:
1. `graph = graph_factory(credentials=environ, mailbox_address=config.mailbox, folder_name=config.folder)` (the same call `scan_inventory` makes, run_baseline.py:82-86), then `mime = graph.get_message_mime(selected.graph_message_id)`. A fresh graph per order avoids relying on a scan-time token that may be hours old. A non-bytes or empty body, or any `GraphFailure`, is a failure of this order, not of the run (the run-level abort of D-102 applies to the scan only).
2. `verify_authenticated_origin(mime, selected.sender, OriginPolicy(allowed_senders, required_authentication_results, trusted_authserv_ids))` built from `InventoryRunConfig`. A raise is a per-order failure `origin_unauthenticated`.
3. `links = _mime_archive_links(mime)` must have exactly one entry; its filename order ID must equal the order (the clean-order rule already excludes `order_id_mismatch` notes, so no tolerance applies here); `allowed_https_target(url, allowed_hosts, allowed_url_prefixes)` must be non-`None`. Else a per-order failure `candidate_ambiguous` or `download_url_rejected`.
4. Return a `Candidate(order_id, received, graph_message_id, sender, artifact_url)`. Do not log or store `artifact_url`.

Do not call `candidates.recognize_candidate`: it requires `MessageMetadata.subject` (the scan keeps no subject) and its `_subject_order_id` only matches `Your DataShare Order {order_id} is ready to download` [VERIFIED: candidates.py:176-181], so a message in the other format (`Your order #<ID> is ready to download`, REQUIREMENTS INV-02) would be refused. The link age for D-163 is `download_started_at - selected.received_datetime_utc`.

### Pattern 3: The eligibility and skip decision table (answers part of Q3; the oracle target)

Everything below is a pure function of values; the filesystem, the database and the drop folder are read first and handed in. Drop-folder intake runs before the decision (step 6 in the diagram), so an ingested zip simply becomes "a zip on disk whose sidecar fingerprint equals the selected message's" and needs no special branch. For `--dry-run` the read-only `plan_drop_folder` result is handed in as a hypothetical local zip.

Inputs per order: the scan row `OrderInventory` after acknowledgement stripping; `fp_selected = fingerprint(selected.graph_message_id, n)`; local state `L` = none, bad (a zip with no sidecar, or a sidecar `read_provenance_sidecar` rejects), or ok(sha, fp, source, byte_count); `published(order, sha)`; `recognisable(order, sha)`.

First match wins:

| # | Condition | Action | Counts toward non-zero exit |
|---|-----------|--------|----------------------------|
| 1 | status `order_issue` | not processed, reason `order_issue` | no |
| 2 | status `no_ready_notification` | not processed, reason `no_ready_notification` | no |
| 3 | `selected_message` is `None` or `link_expires_at` is `None` | hold, `needs_review_anomaly` | no |
| 4 | any anomaly, or any note outside `{earlier_order_issue, newer_unauthenticated_message}` | hold; reason `needs_review_fallback` when `fallback_used` is true, else `needs_review_anomaly` (D-155) | no |
| 5 | a `newer_unauthenticated_message` note still present after acknowledgement stripping | hold, `needs_review_newer_unauthenticated` (IN-01) | no |
| 6 | `L` ok, `L.fp == fp_selected`, `published(order, L.sha)` | skip already published (D-159) | no |
| 7 | `L` ok, `L.fp == fp_selected`, not published, `recognisable` | recognise (D-160) | no |
| 8 | `L` ok, `L.fp == fp_selected`, not published, not recognisable | process the zip on disk (retry, D-162) | only if it then fails |
| 9 | status `downloadable` and (no zip, or `L` bad, or `L.fp != fp_selected`) | download; archive any older pair first (D-161) | only if it then fails |
| 10 | status `expired` and (no zip, `L` bad, or `L.fp != fp_selected`) | wait for a zip | no (D-164) |

Verbatim values this table depends on: statuses `DOWNLOADABLE = "downloadable"`, `EXPIRED = "expired"`, `NO_READY_NOTIFICATION = "no_ready_notification"`, `ORDER_ISSUE = "order_issue"` [VERIFIED: inventory.py:72-76]; the note set `UNTRUSTED_SENDER`, `ORIGIN_UNAUTHENTICATED`, `CANDIDATE_AMBIGUOUS`, `ORDER_ID_MISMATCH`, `LINK_EXPIRY_UNPARSEABLE`, `EARLIER_ORDER_ISSUE`, `LINK_NOT_ALLOWLISTED`, `NEWER_UNAUTHENTICATED_MESSAGE` [VERIFIED: inventory.py:79-91]; the allowlist `ALLOWED_EXPIRED_NOTES = frozenset({InventoryNote.EARLIER_ORDER_ISSUE})` [VERIFIED: operator_zip.py:70]. Rows 3 to 5 are exactly `operator_zip.decide`'s clean-order test (operator_zip.py:159-175) with row 5 split out as the IN-01 hold. Do not import `decide` into the batch's decision: share the inputs, not the logic, or the oracle proves nothing.

Ordering (D-158): `downloadable` rows first by `link_expires_at` ascending then order ID, then `expired` rows by order ID. Rows whose action is skip, recognise, hold, wait or not-processed are no-ops, listed in report order.

`--order` (D-157) filters the plan after the table. It can only remove rows, never turn a hold, wait or not-processed into a process. An `--order` naming an order not in the scan is a run-level configuration failure.

`--accept-review ORDER:FP` (D-156): a pre-pass strips a `newer_unauthenticated_message` note from the named order's row only when `FP == fingerprint(note.message.graph_message_id, len(FP))` for that note. The hold clears only when every such note on the row is covered; each newer message needs its own acknowledgement. An acknowledgement that matches no note is a run-level configuration failure (a stale flag must not silently pass), and the matched fingerprints are written to `run_orders.review_ack`. A newer authenticated delivery needs no code: selection moves to it and the note disappears.

### Pattern 4: The recognition predicate for D-160 (answers Q3)

Write it as one named pure-plus-reads function `recognised(order_id, zip_sha, ...)` and use it for both OK0VUZ and crash-window recovery (finding 3). It is true iff there is a run directory `R` under `runs/<order>/` (newest first; ignore `.tmp-*`, files and symlinks, as adoption does at adoption.py:290-300) for which all of the following hold:

1. `manifest.read_manifest(R)` succeeds, which recomputes SHA-256 over `manifest.json` and compares it to `manifest.json.sha256` before trusting a field [VERIFIED: manifest.py:351-381], and `manifest.order_id == order_id` and `R.name == manifest.run_timestamp`.
2. `manifest.artifact_sha256 == zip_sha`, `manifest.artifact_byte_count == sidecar.byte_count` and `manifest.message_fingerprint == sidecar.message_fingerprint` (the manifest carries all three under `provenance` [VERIFIED: manifest.py:150-157]).
3. `extraction.verify_artifact(zip_path, expected_sha256=zip_sha, expected_byte_count=...)` passes, so the zip on disk really has that hash; the sidecar alone is not trusted. Measured cost: 0.09 s for the 233,740,027-byte OK0VUZ zip with a warm page cache; cold-cache time was not measured.
4. With `digest = manifest_digest(R)` and `targets` the manifest's layer target tables, `publish.classify_publication_state(policy, password, run_timestamp=R.name, manifest_digest=digest, target_tables=targets)` returns verdict `RESUME`. That is, for every layer a marker row exists for `(R.name, digest, table)`, the live `publish_schema.table` has a `pg_class` OID equal to the marker's `table_oid`, and the staging table for `(table, R.name)` is absent [VERIFIED: classify_layer, publish.py:623-647]. `PublicationSuperseded` and `PublicationAmbiguous` mean "not recognised" (fall through to row 8); `AuditReadFailed` or any database error must fail the order, never silently mean "not recognised", or a database blip would trigger a 4-million-row reload.
5. (cheap integrity check) `audit.read_owner(cursor, target_table)` equals `order_id` for every target.

Recognised: `record_order`, `record_artifact` (origin from the sidecar), `record_outcome(status='recognised')`, and a `run_orders` row. The live table is not touched (D-160); no marker is written because one already exists (D-88: proof, not backfill). Offline half measured on the real OK0VUZ files, read-only: the sidecar `sha256` equals the manifest's `artifact_sha256` (`e87d1392...e7f6`), the fingerprints equal (`1b2479b901be77cd`), the byte counts equal (233,740,027), and the manifest layer is `vmadd_address` with 4,232,211 features. The database half (marker present, OID 1620821 still live) was not queried [ASSUMED: A5].

### Pattern 5: Reusing D-137's archive helpers before a download (answers Q4)

`_archive_existing(artifacts_dir, order_id, supplied_at)` creates `artifacts/superseded-<microsecond UTC>` with `mkdir(exist_ok=False)`, renames the zip then the sidecar into it, fsyncs, and returns `False` having touched nothing when neither name exists [VERIFIED: operator_zip.py:417-457]. A rename failure restores what it moved. `_restore_archived` renames back only into free names and removes the directory only when empty, and never raises [VERIFIED: operator_zip.py:387-414]. `download_artifact` refuses an existing final path because `os.link` raises `FileExistsError`, mapped to `ArtifactWriteFailed` [VERIFIED: download.py:240-256 and 713-715].

Recommended order, so a dead link never strands the live pair: refetch and verify, disk check 1, `_archive_existing(...)`, `download_artifact(...)`, `write_provenance_sidecar(...)`; on any failure after the archive call `_restore_archived(...)` (the same pattern as the WR-02 restore at operator_zip.py:621-629). A dead link then leaves the older zip live and records `download_expired_or_missing` with the link age, which is exactly the D-163 data point. Use `report_directory_name(clock())` (microseconds) for the directory name, as `_archive_dir_path` does, so two orders archiving in one second never share a directory (Phase 8 Pitfall 7). Expose public wrappers `archive_existing_pair` and `restore_archived_pair`; do not make the batch import underscore names.

### Pattern 6: D-170 DDL (answers Q5)

Draft appended after the existing grants, validated this session on a throwaway local cluster (PostgreSQL 18.6, port 54329, not the real database): the whole file ran twice with no error; the new CHECKs, primary keys and the foreign key fired; `UPDATE` and `DELETE` were denied to `vicmap_loader`; neither table names the reader role.

```sql
-- D-170: one row per run per phase. The loader is append-only (D-115), so a run cannot be
-- edited when it finishes: it writes a 'started' row at the top and a 'finished' row at the
-- end. A 'started' row with no 'finished' row is an interrupted run.
CREATE TABLE IF NOT EXISTS vicmap_audit.batch_runs (
    run_id text NOT NULL CHECK (run_id ~ '^[0-9]{8}T[0-9]{12}Z$'),
    phase text NOT NULL CHECK (phase IN ('started', 'finished')),
    result text CHECK (result IS NULL OR result ~ '^[a-z0-9_]+$'),
    order_count integer CHECK (order_count IS NULL OR order_count >= 0),
    published_count integer CHECK (published_count IS NULL OR published_count >= 0),
    failed_count integer CHECK (failed_count IS NULL OR failed_count >= 0),
    recorded_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (run_id, phase),
    CHECK ((phase = 'finished') = (result IS NOT NULL))
);

-- D-170: one row per order per run. artifact_sha256 is nullable because an order can fail,
-- wait or be held before any archive exists (outcomes.artifact_sha256 is NOT NULL). run_id
-- is a plain column: batch_runs is keyed (run_id, phase), so there is nothing unique to
-- reference.
CREATE TABLE IF NOT EXISTS vicmap_audit.run_orders (
    run_id text NOT NULL CHECK (run_id ~ '^[0-9]{8}T[0-9]{12}Z$'),
    order_id text NOT NULL CHECK (order_id ~ '^[A-Za-z0-9]+$'),
    status text NOT NULL CHECK (status ~ '^[a-z0-9_]+$'),
    reason text CHECK (reason IS NULL OR reason ~ '^[a-z0-9_]+$'),
    artifact_sha256 text REFERENCES vicmap_audit.artifacts (artifact_sha256),
    message_fingerprint text CHECK (message_fingerprint IS NULL OR message_fingerprint ~ '^[0-9a-f]{8,64}$'),
    run_ts text CHECK (run_ts IS NULL OR run_ts ~ '^[0-9]{8}T[0-9]{6}Z$'),
    review_ack text CHECK (review_ack IS NULL OR review_ack ~ '^[0-9a-f]{8,64}(,[0-9a-f]{8,64})*$'),
    target_table text CHECK (target_table IS NULL OR target_table ~ '^[a-z][a-z0-9_]{0,62}$'),
    owner_order_id text CHECK (owner_order_id IS NULL OR owner_order_id ~ '^[A-Za-z0-9]+$'),
    link_age_seconds bigint CHECK (link_age_seconds IS NULL OR link_age_seconds >= 0),
    download_result text CHECK (download_result IS NULL OR download_result ~ '^[a-z0-9_]+$'),
    recorded_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (run_id, order_id)
);
CREATE INDEX IF NOT EXISTS run_orders_order_id_idx ON vicmap_audit.run_orders (order_id, run_id);

GRANT SELECT, INSERT ON vicmap_audit.batch_runs TO vicmap_loader;
GRANT SELECT, INSERT ON vicmap_audit.run_orders TO vicmap_loader;
```

Design choices and why:
- **Two rows per run, not one (an amendment to D-170's "one row per run").** D-115 gives the loader no UPDATE, and "start, finish, result and counts" cannot live in one row without one. `(run_id, phase)` makes an interrupted run visible as a `started` row with no `finished` row. The alternative (one row inserted only at the end, no start row) loses a run that crashes before finishing. Flagged as Open Question 3 for the planner to ratify.
- `run_id` equals the report directory name `report_directory_name(reference_time)` (`%Y%m%dT%H%M%S%fZ`, report.py:45), which matches `evidence._REPORT_DIRECTORY_NAME = [0-9]{8}T[0-9]{12}Z`. So `show_audit.py --run TS` and the report folder share one identifier. The per-order `run_ts` is a different value: the run folder timestamp `%Y%m%dT%H%M%SZ` (discover_order.py:276), the same string the publication marker and `outcomes.run_ts` use.
- `target_table` and `owner_order_id` exist because the hard-stop failure line names both orders (D-125, publish_order.py:236-241) and RPT-02b needs them to list collisions; `link_age_seconds` and `download_result` are the D-163 measurement.
- `outcomes` stays the published ledger (CONTEXT). Only `published` and `recognised` rows go there; the status vocabulary is closed in code, because the DDL only regex-checks it (`status ~ '^[a-z0-9_]+$'`, v2.sql:96) and adding a CHECK would need an ALTER the test forbids. Failures, waits, holds and skips live in `run_orders`.

How tests/test_audit_provision.py pins the script, and what the DDL change forces (all must change in the same commit as the DDL):
- `TABLES = ("orders", "messages", "artifacts", "order_layers", "adoptions", "outcomes")` (test file line 20) and `test_exactly_six_tables_are_created_idempotently` (43-50, asserts exactly six `CREATE TABLE`) must become eight.
- `test_grants_are_select_insert_on_each_table_and_usage_on_schema` (52-62) compares against `TABLES`; the new two must be in it.
- `test_the_reader_role_is_never_named_and_nothing_is_revoked_or_altered` (64-69) forbids the whole words `REVOKE`, `ALTER`, `DROP`, `TRUNCATE`, `DELETE`, `UPDATE` anywhere in non-comment lines and forbids `vicmap_reader`. So D-133's "ALTER TABLE ... ADD COLUMN" route is closed to this phase, and a foreign key must not use `ON DELETE`. Two new tables avoid both.
- `test_the_guard_comes_first_and_names_the_database` (76-82) needs the guard before the first `CREATE TABLE`; appending preserves that. Appending also preserves D-114 and re-run idempotency, because both new tables use `IF NOT EXISTS` and the grants are repeatable.
- The live test loops `for table in TABLES` and runs `UPDATE vicmap_audit.{table} SET order_id = order_id` (236-247); `batch_runs` has no `order_id` column, so that statement must become per-table. `_insert_one_valid_row_per_table` (179-224) needs a valid row for each new table.
- The verification comment block at the bottom of the SQL file (lines 112-129) lists six tables in two queries; extend both and keep at least six `-- expect:` lines (`>= 6`, test line 119).

### Pattern 7: Locks (answers Q6)

**File lock: `fcntl.flock(fd, LOCK_EX | LOCK_NB)` on `runs/.batch.lock`.** Measured this session on this WSL2 host (Python 3.14.7), on the repo's ext4 filesystem and on the DrvFs/9p mount `/mnt/c` (mount line: `C:\ on /mnt/c type 9p (rw,noatime,aname=drvfs;...)`):
- A second locker while a child process holds it gets `EAGAIN` (5 of 5 trials on each filesystem).
- After `SIGKILL` of the holder the lock is free: 300 of 300 trials acquired on ext4; 5 of 5 on DrvFs. The lock file stays on disk and is harmless.
- A second open file description in the same process is blocked (`EAGAIN`), so two `acquire` calls in one process cannot both succeed.
- An `exec`'d grandchild (like the `ogr2ogr` subprocess that staging spawns) does not inherit the lock: Python's `os.open` descriptors are non-inheritable (`os.get_inheritable(fd)` printed `False`), and after `SIGKILL` of the holder the lock was free while an orphaned `sleep 30` grandchild was alive. A forked child that does not exec does inherit it; the batch never forks.
- One unexplained `EINTR` was seen once in a first, differently written probe on the post-kill attempt and did not recur in 300 further trials. Treat `EINTR` as "retry" and only `EAGAIN` (`EWOULDBLOCK`) as "held".

**Database lock: `pg_try_advisory_lock(classid int, objid int)` on a dedicated autocommit connection held for the run.** Measured on the scratch cluster (never the real database):
- The second session gets `False` while the first holds it; the lock survives a committed and a rolled-back transaction on the holder's session; a second acquire by the holder stacks (needs two unlocks). This matches the PostgreSQL manual: "Once acquired at session level, an advisory lock is held until explicitly released or the session ends", and "a lock acquired during a transaction that is later rolled back will still be held following the rollback" [CITED: postgresql.org/docs/current/explicit-locking.html, section 13.3.5].
- A holder killed with `SIGKILL` released the lock within 1 ms (polled at 10 ms). Release after a clean `close()` is asynchronous: in one probe an immediate `pg_try_advisory_lock` right after `close()` returned `False` (that session had created a temp table), while a 20-trial rerun without the temp table acquired 20 of 20 immediately. Tests must therefore poll with a bounded timeout and never assert instant release. The lock is per database (the same key in a second database acquired), so "one run at a time" holds per target database, which is the intended scope.
- A non-autocommit connection that calls the lock function opens a transaction (`INTRANS`); keep this connection `autocommit=True` so it never idles in a transaction. Use the two-integer form with a project constant for `classid` to avoid colliding with other advisory-lock users. Set `application_name` so an operator can see the holder in `pg_stat_activity`.
- Crash semantics have one real limit: a process crash or `SIGKILL` closes the socket and the server releases at once, but a whole-machine power loss or network partition leaves a server-side session that the server only notices after TCP keepalives. The server default `tcp_keepalives_idle` showed `7200` (two hours); it is user-settable per session (`SET tcp_keepalives_idle = 30` accepted, `pg_settings.context = user`). Set `tcp_keepalives_idle`, `tcp_keepalives_interval` and `tcp_keepalives_count` on the lock connection, and rely on the file lock (released by the kernel on reboot) as the primary mechanism. The "up to two hours after a power loss" figure is an inference from the default, not a simulation [ASSUMED: A1].
- Check the lock connection is still alive (`SELECT 1`) at each order boundary. If it is gone the advisory lock is gone and another run could start; abort the run non-zero.

Order of acquisition (D-171): load config, take the file lock, then connect and take the advisory lock, then scan. Putting both locks before the two-minute Graph scan means a second invocation exits at once. `--dry-run` should take the same locks (Open Question 4).

How to test: offline (no database) with a subprocess holder that prints `held` over a pipe, then `SIGKILL` it and poll for release, plus an in-process second-descriptor test; the file lock needs only a temp directory. Database side: either the scratch cluster (a throwaway `initdb` on loopback, a different port from the real 5432) or the live test DSN using a pid-derived test key, never the production key, because a session advisory lock leaves no row behind. Inject the lock key as a parameter so tests never contend with a real run.

### Pattern 8: How the single-order CLIs take the lock (answers Q7)

Each of `stage_order.py`, `publish_order.py`, `ingest_zip.py` calls `runlock.acquire_run_lock(run_root)` early in `main`, after config load and before any filesystem or database action, and holds it for the whole call; a held lock renders one closed failure `batch_lock_held` and returns 1 (the file lock only; the advisory lock belongs to the batch process and needs a database, which `ingest_zip.py` must never load). `tests/test_operator_zip_cli.py` pins the import set of `ingest_zip` with `_INGEST_FORBIDDEN_MODULES = ("psycopg", "subprocess", "vicmap_acquire.staging", "vicmap_acquire.publish", "vicmap_acquire.audit", "vicmap_acquire.adoption", "vicmap_acquire.extraction", "vicmap_acquire.discovery", "vicmap_acquire.manifest")` [VERIFIED: tests/test_operator_zip_cli.py:990-1002, with the comment "Never trim this tuple; if an import legitimately needs one, escalate."]. So `runlock.py` must import only the standard library, not `audit`, not `subprocess`, and the `runlock` import must not pull in anything from that list.

What breaks and how to keep it green:
- tests/test_publish_order.py builds `run_root=Path("/fake/runs")` (line 38-47 region) and calls `publish_order.main([])` once (line 252). A real `acquire` would try to create `/fake/runs`. Give `main` an injectable seam (a module-level `runlock` name the shared `_run_main_capturing_output` helper patches with a no-op context manager).
- tests/test_staging.py calls `stage_order.main(...)` twice (lines 2913, 2960) with a temp-config run root; tests/test_operator_zip_cli.py calls `ingest_zip.main` five times against temp roots where creating `runs/.batch.lock` is harmless (the only `runs` assertion is a glob of `runs/<order>/*/manifest.json` at line 247).
- The batch process never calls these `main` functions (they are CLIs), so it cannot deadlock on its own lock: it calls the extracted library functions.
- `read_mailbox.py` and `discover_order.py` stay unchanged and take no lock (CONTEXT), so a concurrent `discover_order.py` can still write a `runs/` folder; the documented residual is that D-172 covers the three listed CLIs only.

### Pattern 9: Disk checks (answers Q8)

`shutil.disk_usage(path).free` reports the space available to an unprivileged user. Measured: `runs/`, `artifacts/` and `reports/` are on one device (`st_dev` 2096 for all three), 910.3 GB free of 1081.1 GB; the drop folder under `/mnt/c` is a different device (69) with 286.4 GB free and is never a space check target.

| Check | Hook | Threshold | On failure |
|-------|------|-----------|-----------|
| 1, before a download | after refetch and verify, before `_archive_existing` and `download_artifact` | `free(artifacts_dir) >= [download] max_bytes` (10,737,418,240 in vicmap.toml:17) | order status `skipped_disk_space`, reason `batch_insufficient_space_for_download`; non-zero exit (D-164) |
| 2, after the zip is on disk and before `run_discovery` | for every order that will unpack, downloaded or already on disk | `free(run_root) >= [batch] free_space_multiple * real_zip_bytes`, with the real size from `os.stat` or the sidecar `byte_count` | status `skipped_disk_space`, reason `batch_insufficient_space_for_unpack`; the zip, sidecar and the artifacts row stay (D-166) |

Record the order, message and artifact rows before check 2, so an order skipped for space still has its archive on the ledger. Check 1 uses the filesystem the download lands on (the artifacts directory); check 2 uses `run_root`, as D-165 says. They are the same device on this machine but are independently configurable paths, so test the `st_dev` grouping rather than assuming it. OK0VUZ measured 977,084,105 bytes unpacked from 233,740,027 bytes (4.18 times, `du -sb` this session), so a multiple of 5 passes with 17 percent headroom; the unpack ceilings in `[extraction]` still bound a lying archive. The pure part (`disk_ok(free, required)`) is trivially testable; the injected `disk_usage` callable makes the skip path testable without filling a disk. `[batch] free_space_multiple` is a bounded positive integer (suggest 1..100) validated in config.py.

### Pattern 10: Cleanup of a successful run directory (answers Q9)

What a run folder holds after discovery and staging (measured on the real `runs/OK0VUZ/20261108T225016Z`, `ls -R`, read-only): the unpacked tree `gda2020_vicgrid/` (the `.gdb`), the companion files `Creative Commons Licence.html` and `VICMAP_ADDRESS_<uuid>.pdf`, `manifest.json`, `manifest.json.sha256`, `db_load_vmadd_address_20261108t225016z.stderr` (0 bytes, the ogr2ogr diagnostics), and `summary.json` after publish. A failed extraction leaves `runs/<order>/.tmp-<ts>/` behind by design [VERIFIED: extraction.py:302 `temp_dir = order_root / f".tmp-{run_timestamp}"` and the D-25 comment at 418-427].

Keep list (exact names): `manifest.json`, `manifest.json.sha256` [VERIFIED: manifest.py:245-246], `summary.json` [VERIFIED: publish.py:1711], plus any `db_load_*.stderr` (tiny, diagnostic, not part of the delivery). Adoption needs the manifest pair [VERIFIED: adoption.py:270-273, only digest-verified manifests contribute], so deleting it would break D-167's stated purpose.

Safe algorithm, which never recurses through `rmtree` on the run directory itself:
1. Refuse unless the target equals `run_root / order_id / run_timestamp` built from validated parts: `order_id` matches `[A-Za-z0-9]+`, `run_timestamp` matches `^[0-9]{8}T[0-9]{6}Z$`, and it is the directory this order's own discovery just created in this run.
2. `os.lstat` the run directory; refuse if it is a symlink or not a directory. Resolve `run_root` once and assert the run directory's parent chain is exactly `run_root/order_id` (no `..`, no symlinked parent).
3. For each top-level child (from `os.scandir`, using the entry's own name): skip keep-list names; otherwise `os.lstat`; a symlink or regular file is `os.unlink`ed (the link, never its target); a real directory goes to `shutil.rmtree`, which is symlink-attack resistant on this platform (`shutil.rmtree.avoids_symlink_attacks` printed `True`, Python 3.14.7).
4. Sum the lstat sizes before deleting so the report can state bytes reclaimed.
5. A cleanup failure after a successful publish is recorded and reported (reason `batch_cleanup_failed`) but does not change `published`; the publish is durable.

Measured on a copy of the real OK0VUZ run (50 files, 977.1 MB): the algorithm deleted it in 0.025 s and left exactly `db_load_vmadd_address_20261108t225016z.stderr`, `manifest.json`, `manifest.json.sha256`, `summary.json`. The copy was deleted; the repository was not touched.

Test for escape: a symlink inside the run directory pointing at a sentinel directory outside `runs/` must leave the sentinel intact; a run directory that is itself a symlink must be refused; a `run_timestamp` of `../x` must be refused before any delete; a `.tmp-*` sibling and an older run directory must be left alone (D-168).

### Pattern 11: Per-order transaction boundaries and audit interleaving (answers Q10)

Facts: `promote_or_resume` opens its own connection through `_connect` and commits or rolls back inside `_promote_in_transaction` [VERIFIED: publish.py:1071-1118, `connection.commit()` at 1107]. The ownership claim, the DDL and the publication markers share that one transaction (publish.py:1063-1069 docstring, 1082-1106), and nothing outside can join it. The reader proof is a separate, later, independent login (publish.py:1222-1262) and the summary is a file write. The audit writers take the caller's cursor and never commit [VERIFIED: audit.py:279-287].

So an `outcomes` row can never be atomic with the promotion without rewriting `publish.py` (79 KB, heavily pinned). Recommended: do not. Instead:
1. Start of run: `batch_runs(run_id,'started')` on a short audit connection, committed.
2. Per order, after the zip is on disk and verified: one short transaction, committed, of `record_order`, `record_message` (the selected ready message, classification `ready_notification`) and `record_artifact` (origin from the sidecar; insert-if-new). These survive any later failure.
3. The pipeline (discovery, staging, promotion). A staging or promotion failure writes nothing to `outcomes`.
4. After `verify_reader_access` passes: one transaction of `record_outcome(status='published')`. This is what OPS-02 reads. A reader-verification failure after a committed promotion is a `failed` row in `run_orders` (reason `reader_verification_failed`); the next run reaches predicate P (verdict `RESUME`), re-verifies the reader and records `published`.
5. After cleanup: `run_orders` row with the terminal status. Written for every scanned order, including holds, waits, skips and not-processed orders, so `show_audit.py` can print "last run status and reason" for any order (D-173).
6. End of run: `batch_runs(run_id,'finished',result,counts)`, best effort in a `finally` so `KeyboardInterrupt` still records an interrupted finish. Install a `SIGTERM` handler that raises `SystemExit` so a plain `kill` also reaches it.

On failure the audit trail is: `run_orders` (status, reason, sha if known, `target_table` and `owner_order_id` for an ownership refusal, link age and download result for a download), and the order, message and artifact rows already written in step 2. Nothing is updated; a later run appends its own rows.

Crash windows and what the next run does (each needs a test): a crash after step 2 and before promotion leaves an artifact with no outcome, so the next run takes row 8 and retries from the zip on disk; a crash after the promotion commit and before step 4 leaves a published order with no outcome, so the next run takes row 7 (recognised, no reload); a crash after step 4 and before step 5 leaves an outcome with no `run_orders` row, which is harmless because the next run takes row 6.

One caveat that affects the DDL: `record_artifact` is `ON CONFLICT (artifact_sha256) DO NOTHING` and returns `False` on a repeat [VERIFIED: audit.py:383-413]. The primary key is the hash alone, so identical zip bytes supplied for two different orders silently keep the first order's `order_id` on the artifacts row. Read back the row when `record_artifact` returns `False` and refuse the second order with a closed reason; do not let it proceed unnoticed (Pitfall 7).

### Pattern 12: Report fields RPT-01b and RPT-02b (answers Q11)

Currently `not_yet_known` [VERIFIED: report.py:154-157]: per order `"layers": NOT_YET_KNOWN,` `"target_tables": NOT_YET_KNOWN,` `"load_status": NOT_YET_KNOWN,` `"last_published_delivery": NOT_YET_KNOWN,`; top level [VERIFIED: report.py:275] `"collisions": NOT_YET_KNOWN,`. The literal is `NOT_YET_KNOWN = "not_yet_known"` (report.py:26). `tests/test_report.py:326-330` asserts these literals for the inventory-only report, so `assemble_inventory_report` must keep them; the batch report is a new assembler that reuses `_order_row` and overrides the four fields.

| Field | Fill with | Source |
|-------|-----------|--------|
| `layers` | integer count (validated by `evidence._require_count`) | this run's manifest, or the last published run's manifest; counts only, because there is no validator for a source layer name and RPT-03 forbids unvalidated text |
| `target_tables` | sorted list of validated target-table names (`evidence._require_target_table`) | the manifest layers; for an order not processed this run, the tables it owns in `order_layers` |
| `load_status` | the closed `run_orders.status` of this run | the batch result |
| `last_published_delivery` | `{artifact_sha256 prefix, message_fingerprint, run_ts, published_at, origin}` or the literal `none` | newest `outcomes` row with status `published` or `recognised`, joined to `publication.published_at` by `run_ts` and to the order's tables in `order_layers` |
| `collisions` | list of `{target_table, order_id, owner_order_id, reason}` | this run's `run_orders` failures with reason `pub_target_owned_by_other_order`, `pub_target_unowned` or `pub_target_not_a_table` (`audit._REFUSAL_CODES`: `"pub_target_unowned"`, `"pub_target_owned_by_other_order"`, `"pub_target_not_a_table"`, audit.py:119-123) |

Extend, do not edit, the operator action list: `required_actions` is derived from the scan alone (inventory.py:180-208) and must stay so; the batch assembler appends `resolve_target_table_collision` rows. Two filters are mandatory (Pitfall 8): drop `supply_zip` for an expired order whose zip is accepted and published, since `required_actions` always yields `SUPPLY_ZIP` for `expired` (inventory.py:184-185); and drop `review_newer_unauthenticated_message` for an order acknowledged this run.

`adopt_tables.py` reads only the newest `reports/<ts>/inventory.json` (adoption.py:316-342, `max(names) / "inventory.json"`), returning `None` when it is absent. A batch report directory containing only `batch.json` would silently remove adoption's inventory annotation. Recommended: write both files from the same scan, `inventory.json` via the existing `assemble_inventory_report` and `write_inventory_report`, then `batch.json` beside it; this keeps `adopt_tables.py` and its tests (tests/test_adoption.py:570) untouched.

## Eligible-order dry-run vocabulary and closed statuses

Planned actions for `--dry-run` (D-157 plus the two this research adds): `download`, `use_supplied_zip`, `use_zip_on_disk`, `skip_already_published`, `recognise_published`, `hold_for_review`, `wait_for_zip`, `not_processed`.

`run_orders.status` (closed in code): `published`, `recognised`, `skipped_published`, `failed`, `skipped_disk_space`, `waiting_for_zip`, `held_for_review`, `not_processed`.

Exit code (D-164, a pure function over the statuses and the run-level drop-folder flag, to be oracle-tested): non-zero when any order is `failed` or `skipped_disk_space` (a cross-order hard-stop is `failed` with an ownership reason), or a drop file was left behind, or a drop-folder refusal was `artifact_write_failed` or `internal_failure` (ingest_zip.py's renderer treats those two as run failures, lines 98-100, and the batch must repeat the rule); zero for `published`, `recognised`, `skipped_published`, `waiting_for_zip`, `held_for_review`, `not_processed`.

## Don't Hand-Roll

| Problem | Don't Build | Use Instead | Why |
|---------|-------------|-------------|-----|
| Single-run exclusion | A PID file or `O_EXCL` lock with stale detection | `fcntl.flock` plus a session advisory lock | The kernel and the server release on death; no stale cleanup, which is the whole of BATCH-03 |
| Recursive delete | A hand-written walker | `shutil.rmtree` per top-level child, after `lstat` checks | `rmtree.avoids_symlink_attacks` is `True` here; a hand walker is where symlink escapes come from |
| Download | A second HTTP client | `download.download_artifact` | SSRF, redirect, size and atomic-publish guards are already pinned by tests |
| Archive of an older pair | New move logic | `operator_zip._archive_existing` and `_restore_archived` | Exclusive `mkdir`, restore-on-failure and the "never unlink in artifacts/" guarantee already exist |
| Zip acceptance | A second acceptance rule for drop files | `operator_zip.process_drop_folder` with the batch's scan | One code path for the CLI and the batch (its docstring says so) |
| Ownership check | A second "who owns this table" query | `audit.decide_ownership` and `audit.read_owner` for the early preflight; `audit.claim_targets` stays the authority | The database primary key arbitrates a race; a preflight can only say "probably" |
| Publication state | A new "is it published" probe | `publish.classify_publication_state` | It is the D-86 oracle for markers and live OIDs |
| Report redaction | Raw dict building | The `evidence._require_*` validators and `report._render_message` | RPT-03; an unsafe scalar must abort assembly |
| Message re-verification | A new MIME or origin parser | `origin.verify_authenticated_origin` and `candidates._mime_archive_links` | The Phase 1 and 6 hardening (html5lib visibility, authserv-id) is pinned by differential oracles |

**Key insight:** every hard part of this phase already has a tested owner. The risk is composition order and the failure windows between steps, which is why the decision table, the recognition predicate and the exit code deserve oracles and why each failure point needs fault injection.

## Common Pitfalls

### Pitfall 1: New vocabulary breaks hard-coded pins in four places
**What goes wrong:** tests/test_evidence.py asserts `23` stages and `82` reasons at lines 1848-1849, 1936-1937, 2098-2099 and 2586-2587 and carries two full expected dictionaries (around lines 305 and 2043-2547). Any new `ReasonCode` or `Stage` fails all of them.
**Why it happens:** the vocabulary is deliberately closed and pinned (Phase 8 did the same in one commit).
**How to avoid:** put every new stage, reason and event (batch lock, hold, disk, cleanup, audit write, artifact conflict, batch result and run-finished events) in the FIRST plan, in one commit with its pin updates, so later parallel plans never edit evidence.py or tests/test_evidence.py. Also decide the fate of `batch_processing_not_implemented` (evidence.py:176, hint `rerun_with_inventory_only` pinned at test_evidence.py:2043): the flag-less refusal tests (tests/test_run_baseline.py:363-377 and 795-825) must be rewritten anyway. Keeping the reason costs nothing; deleting it changes the counts again. Recommendation: keep the code, delete only the CLI branch and its tests.
**Warning signs:** `AssertionError: 82 != 90` in the first full run.

### Pitfall 2: The driver-import text scan fails on a comment
**What goes wrong:** `DriverImportPolicyTest` reads each `vicmap_acquire/*.py` as text and fails on the tokens `psycopg`, `psycopg2`, `sqlalchemy`, `asyncpg`, `pg8000` in any file other than `staging.py`, `publish.py`, `audit.py` [VERIFIED: tests/test_staging.py:718-731, `_DRIVER_EXEMPT_MODULES = frozenset({"staging.py", "publish.py", "audit.py"})`].
**How to avoid:** `batch.py`, `runlock.py` and `report.py` must not contain those words, even in docstrings. Put the advisory-lock functions and every SQL statement in `audit.py`. If a new driver-touching module is truly wanted, widen the set in the same commit with a review note, as Phase 7 did.

### Pitfall 3: The inventory-only import isolation tests
**What goes wrong:** tests/test_run_baseline.py:1108-1190 asserts that importing `run_baseline` loads none of `read_mailbox`, `vicmap_acquire.download`, `.staging`, `.publish`, `.extraction`, `.discovery`, `.manifest`, `psycopg`, `subprocess`, and AST-scans `run_baseline.py` and five other files for those imports (`_FORBIDDEN_MODULES`).
**How to avoid:** `run_baseline.py` imports `vicmap_acquire.batch` only inside `main` on the batch path. The AST scan walks the whole file including function bodies, but `vicmap_acquire.batch` is not in the forbidden tuple and a lazy import is not executed by the transitive probe, so both stay green. Do not import `read_mailbox`, `staging` or `publish` from `run_baseline.py`, lazily or not.

### Pitfall 4: Two orders staging the same table in the same second
**What goes wrong:** the staging table name is derived from the target table and the order's run timestamp (`staging.staging_table_name(target, run_timestamp)`, staging.py:315), and the timestamp is `%Y%m%dT%H%M%SZ` with one-second resolution (discover_order.py:276). Orders run strictly in sequence, so a collision needs a fast failure in one order followed by another order with the same target in the same second. It is practically impossible with real ogr2ogr, but a mocked clock in a fault-injection test will hit it.
**How to avoid:** have the batch take a strictly increasing per-order run timestamp (wait to the next second if equal to the previous one) and unit test it.

### Pitfall 5: Failed runs accumulate gigabytes
**What goes wrong:** a failed extraction leaves `runs/<order>/.tmp-<ts>/` on purpose (extraction.py:418-427), and a failure after extraction leaves the full unpacked tree. Retried every run, these pile up. D-168 says leave them and report them.
**How to avoid:** the report lists leftover run directories and `.tmp-*` directories with sizes (a read-only walk). The second disk check (D-166) is what keeps accumulation from filling the disk mid-run. Do not delete them in code.

### Pitfall 6: A reader verification failure after a committed promotion
**What goes wrong:** the CLI deliberately tolerates a missing reader password (publish_order.py:132-137), failing only after the promotion has committed. In a batch that would publish every order and then fail all reader checks.
**How to avoid:** the batch requires `VICMAP_DB_PASSWORD` and `VICMAP_READER_PASSWORD` before any order (a run-level configuration failure). A reader failure after a commit is a `failed` row and the next run recovers through predicate P.

### Pitfall 7: Identical zip bytes for two orders
**What goes wrong:** `artifacts.artifact_sha256` is the primary key (v2.sql:51) and `record_artifact` is `ON CONFLICT DO NOTHING` returning `False` (audit.py:383-413). The second order's artifact row is silently not written, and the first order's `order_id` stays.
**How to avoid:** when `record_artifact` returns `False`, read the existing row; a different `order_id` fails the second order with a closed reason before any load.

### Pitfall 8: Stale operator actions in the report
**What goes wrong:** `required_actions` always yields `supply_zip` for an `expired` order (inventory.py:184-185) even when the zip is accepted and published, so the report would tell the operator to supply a zip that is already loaded. The same holds for an acknowledged `newer_unauthenticated_message`.
**How to avoid:** filter these two when assembling the batch report (Pattern 12).

### Pitfall 9: The drop folder refuses downloadable orders
**What goes wrong:** `decide` returns `ZIP_ORDER_DOWNLOADABLE` for a downloadable order [VERIFIED: operator_zip.py:116-120, `OrderStatus.DOWNLOADABLE: ReasonCode.ZIP_ORDER_DOWNLOADABLE`, and the check at 154-155], and `process_drop_folder` leaves a refused file in place. The 2026-11-18 rescue downloads were of orders whose ready emails were redelivered on 17 Nov, so by the formula in D-107 they should classify `downloadable` until about 2 December (received plus 15 days; an inference from the CONTEXT specifics, not a scan). Their saved zips would be refused by the drop folder.
**How to avoid:** see Open Question 1. Do not "fix" it by relaxing `decide`; that is the Phase 8 trust boundary and has a differential oracle.

### Pitfall 10: The unauthenticated-message hold can be forged
**What goes wrong:** a forged message from an untrusted path can put an order on hold (accepted risk AR-P8-04: "A forged or unauthenticated newer message can stall one order's ingest. This fails closed and affects availability only").
**How to avoid:** hold, report with the flagged fingerprint, and let `--accept-review` clear exactly that message. Never auto-clear.

### Pitfall 11: Advisory lock connection left idle in a transaction or silently dropped
**What goes wrong:** a default psycopg connection is not autocommit, so the lock call opens a transaction that idles for the whole run (measured: `INTRANS`). A dropped connection releases the lock without telling the process.
**How to avoid:** `autocommit=True`, keepalive settings, and a `SELECT 1` liveness check at each order boundary (Pattern 7).

### Pitfall 12: Lock file permissions and symlinks
**What goes wrong:** a pre-planted symlink at `runs/.batch.lock` would make `os.open` follow it.
**How to avoid:** open with `O_NOFOLLOW | O_CREAT | O_RDWR`, mode `0o600` (the same posture as the artifact files, which are `-rw-------`).

## Code Examples

Sketches built from the measured behaviour above and the repo's own idioms; they are not copied from a library.

### File lock (stdlib only)
```python
# vicmap_acquire/runlock.py -- imports only errno, fcntl, os, pathlib
import errno, fcntl, os
from pathlib import Path

class RunLockHeld(RuntimeError): ...
class RunLockUnavailable(RuntimeError): ...

class RunLock:
    def __init__(self, descriptor: int) -> None:
        self._descriptor = descriptor
    def close(self) -> None:
        if self._descriptor is not None:
            os.close(self._descriptor)          # closing releases the flock
            self._descriptor = None

def acquire_run_lock(run_root: Path) -> RunLock:
    try:
        run_root.mkdir(parents=True, exist_ok=True)
        descriptor = os.open(
            run_root / ".batch.lock",
            os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC,
            0o600,
        )
    except OSError:
        raise RunLockUnavailable() from None
    for _ in range(5):
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return RunLock(descriptor)
        except OSError as error:
            if error.errno == errno.EINTR:
                continue                          # one EINTR was seen in probing
            os.close(descriptor)
            if error.errno in (errno.EAGAIN, errno.EWOULDBLOCK):
                raise RunLockHeld() from None
            raise RunLockUnavailable() from None
    os.close(descriptor)
    raise RunLockUnavailable()
```

### Advisory lock on its own connection (belongs in audit.py)
```python
# Measured on a scratch cluster: autocommit, two-int key, released on process death.
connection = psycopg.connect(host=..., port=..., dbname=..., user=..., password=...,
                             autocommit=True, application_name="vicmap_batch",
                             connect_timeout=...)
for setting, value in (("tcp_keepalives_idle", 30), ("tcp_keepalives_interval", 10),
                       ("tcp_keepalives_count", 3)):
    connection.execute(sql.SQL("SET {} = {}").format(sql.SQL(setting), sql.Literal(value)))
(got,) = connection.execute("SELECT pg_try_advisory_lock(%s, %s)", (key_class, key_id)).fetchone()
if not got:
    connection.close()
    raise BatchLockHeld()
# per order: connection.execute("SELECT 1")  -- a failure means the lock is gone: abort the run
```

### Cleanup keep-list (symlink-safe)
```python
_KEEP = frozenset({"manifest.json", "manifest.json.sha256", "summary.json"})

def clean_run_directory(run_root: Path, order_id: str, run_timestamp: str) -> int:
    if not _ORDER.fullmatch(order_id) or not _RUN_TS.fullmatch(run_timestamp):   # [A-Za-z0-9]+, ^[0-9]{8}T[0-9]{6}Z$
        raise CleanupRefused()
    root = run_root.resolve()
    run = root / order_id / run_timestamp
    if not stat.S_ISDIR(os.lstat(run).st_mode):                                  # a symlink is S_ISLNK, not S_ISDIR
        raise CleanupRefused()
    freed = 0
    with os.scandir(run) as entries:
        for entry in list(entries):
            if entry.name in _KEEP or (entry.name.startswith("db_load_") and entry.name.endswith(".stderr")):
                continue
            info = entry.stat(follow_symlinks=False)
            if stat.S_ISDIR(info.st_mode):
                freed += _tree_bytes(entry.path)                                  # lstat walk
                shutil.rmtree(entry.path)                                         # avoids_symlink_attacks is True here
            else:
                freed += info.st_size
                os.unlink(entry.path)                                             # a symlink: the link goes, not its target
    return freed
```

### Eligibility table skeleton (pure; the oracle target)
```python
def decide_action(row, *, fp_selected, local, published, recognisable) -> PlannedAction:
    if row.status is OrderStatus.ORDER_ISSUE:           return NOT_PROCESSED("order_issue")
    if row.status is OrderStatus.NO_READY_NOTIFICATION: return NOT_PROCESSED("no_ready_notification")
    if row.selected_message is None or row.link_expires_at is None:  return HOLD("needs_review_anomaly")
    if row.anomalies or any(n.note not in _CLEAN_NOTES for n in row.notes):
        return HOLD("needs_review_fallback" if row.fallback_used else "needs_review_anomaly")
    if any(n.note is InventoryNote.NEWER_UNAUTHENTICATED_MESSAGE for n in row.notes):
        return HOLD("needs_review_newer_unauthenticated")
    if local.ok and local.fingerprint == fp_selected:
        if published:    return SKIP_PUBLISHED
        if recognisable: return RECOGNISE
        return PROCESS_ON_DISK
    return DOWNLOAD if row.status is OrderStatus.DOWNLOADABLE else WAIT_FOR_ZIP
```

## State of the Art

| Old Approach | Current Approach | When Changed | Impact |
|--------------|------------------|--------------|--------|
| `run_baseline.py` without the flag refuses with `batch_processing_not_implemented` (D-98) | The same command runs the batch | This phase | Delete the CLI branch and rewrite its three tests |
| Manual move-aside of an existing zip (D-129) | Automatic archive to `artifacts/superseded-<UTC>/` before a download (D-161) | This phase | Reuse D-137's helpers, restore on failure |
| One-order CLIs with no mutual exclusion | Shared file lock (D-172) | This phase | Three CLIs amended; `read_mailbox.py` and `discover_order.py` stay unlocked |
| Publish proven only by a marker for an order whose run is known | Recognition predicate P also proves OK0VUZ and crash-window orders | This phase | D-160 generalised |
| `shutil.rmtree` open to symlink races on old Pythons | `shutil.rmtree.avoids_symlink_attacks` is `True` here (3.14.7) | measured | Safe to use per child, with `lstat` guards still in front |

**Deprecated or outdated:** nothing in the stack is deprecated. D-109's 15-day link life is operator-stated and unmeasured; this phase's per-download record (D-163) is how it gets measured.

## Assumptions Log

| # | Claim | Section | Risk if Wrong |
|---|-------|---------|---------------|
| A1 | After a whole-machine power loss or network partition the advisory lock can linger for about two hours (server default `tcp_keepalives_idle` showed 7200); setting keepalives on the lock connection shortens it | Pattern 7 | A stuck advisory lock would block the next batch until it clears. Mitigation: the file lock is primary, keepalives are set, and the operator can end the stale session (`pg_terminate_backend`) as a documented step |
| A2 | The real database is PostgreSQL 17.5 (from the committed D-129 summary) while the scratch cluster was 18.6; the draft DDL uses nothing version-specific | Pattern 6 | A syntax difference would surface only at the operator's provisioning checkpoint. Mitigation: that run is the first thing in the live checkpoint |
| A3 | The scratch-cluster test tier can run inside `nix develop` because `flake.nix` lists `postgresql` (its `initdb`/`pg_ctl` were found on PATH this session, but the suite was not run under `nix develop`) | Validation Architecture | The optional tier would need another source for the binaries |
| A4 | The 18 rescued zips in `~/vicmap-saved-zips/artifacts/` carry email-download sidecars whose `message_fingerprint` equals the fingerprint of the ready message the batch's scan will select (not inspected; the folder is outside the repository) | Open Question 1 | If a newer delivery arrived since, the fingerprint will not match and the zip is treated as an older delivery |
| A5 | OK0VUZ's `vicmap.vmadd_address` is still the table from D-129 (marker OID 1620821, 4,232,211 rows) and has not been replaced (no database access this session) | Pattern 4 | Predicate P would then be false and OK0VUZ would be reloaded, which is safe but slow |
| A6 | OK0VUZ was not redelivered on 2026-11-17. The last inventory (2026-11-06) shows its selected message fingerprint `1b2479b901be77cd`, equal to the zip's sidecar, but the mailbox was not scanned this session | Open Question 2 | A newer delivery makes the fingerprints differ: the batch then downloads and reloads OK0VUZ instead of recognising it |
| A7 | Hashing the 234 MB zip with a cold page cache takes a few seconds (measured 0.09 s warm only) | Pattern 4 | A longer verify per order, no correctness risk |
| A8 | A Graph access token minted for the scan may expire before late orders are re-fetched; a fresh `GraphMailbox` per re-fetch avoids relying on any refresh behaviour of the O365 library (not tested) | Pattern 2 | If the library refreshes transparently the extra authentication is a harmless extra second |
| A9 | The operator accepts `batch_runs` having a `started` and a `finished` row instead of one row (D-170 says "one row per run") | Pattern 6 | If rejected, drop the start row and write one row at the end, losing detection of a run that crashes before finishing |
| A10 | Cleanup failure after a successful publish should not change the exit code (D-164 does not list it) | Pattern 10 | If the operator wants it fatal, add it to the non-zero set; the oracle table makes this a one-line change |

## Open Questions (RESOLVED)

1. **How do the rescued zips reach the run when their orders are `downloadable`?**
   - What we know: the drop folder accepts only `expired` orders (Pitfall 9). The rescued orders were redelivered on 17 Nov, so they classify `downloadable` until about 2 Dec. `ingest_zip.py`'s drop-folder path would also overwrite the saved email-download sidecar with an `operator_zip` one.
   - What's unclear: CONTEXT D-174 says "The saved zips reach the run through the drop folder".
   - Recommendation: for orders still `downloadable`, either let the batch download them (links valid), or have the operator place each saved zip together with its email-download sidecar directly in `artifacts/`; the batch then takes decision-table row 8 (zip on disk, same fingerprint, not published) with no download. Use the drop folder only for the nine `expired` orders. State this at the dry-run checkpoint.
   - RESOLVED: D-175 (the batch downloads still-downloadable rescued orders itself; the drop folder is for expired orders only).

2. **Will OK0VUZ be recognised, or reloaded?**
   - What we know: as of the 6 Nov inventory its selected message fingerprint equals its zip's; it has 12 ready notifications, so it is redelivered often (A6).
   - What's unclear: whether it was redelivered on 17 Nov.
   - Recommendation: the `--dry-run` planned action (`recognise_published` versus `download`) answers it before any real run; no code decision is needed.
   - RESOLVED: D-180 (recognised only while the selected ready mail is the delivery whose zip is on disk; the dry run shows which case applies).

3. **Ratify the `batch_runs` shape** (two rows per run, A9).
   - RESOLVED: D-176 (`batch_runs` keyed `(run_id, phase)` with a started and a finished row).

4. **Does `--dry-run` take the locks?** Recommendation: yes, both, so a dry-run during a real run exits non-zero instead of reading half-finished state; it also needs the database for the skip and recognise reads, so an unreachable database is a run-level failure (a plan that cannot see published state is misleading).
   - RESOLVED: D-177 (`--dry-run` takes both locks and reads the database, and writes no rows).

5. **Is a drop file left behind (IN-06) an order failure or a run failure?** Recommendation: a run-level failure (non-zero exit, `completed_with_failures`), reported in the drop-folder section of the report; the order itself keeps its normal row. Also settle the hint: the current closed hint is `remove_the_file_by_hand_or_make_the_drop_folder_writable` (evidence.py:579), which is wrong when the operator re-saved the file during the run (`_remove_drop_file` returns `False` for both causes, operator_zip.py:850-867). Recommended minimal fix, from 08-REVIEW IN-06: reword it to one hint that fits both causes, e.g. `check_the_drop_folder_file_then_remove_it_or_make_the_folder_writable`, updating tests/test_evidence.py:2547 and tests/test_operator_zip_cli.py:926. A tri-state `drop_file_removed` would widen the Phase 8 API for no extra operator value.
   - RESOLVED: D-178 (one reworded hint for both causes that never says to remove the file by hand; a kept drop file is a run failure, Plan 09-09).

6. **`--accept-review` fingerprint length.** Recommendation: require the full `fingerprint_hex_chars` value shown in the report (16 in the shipped config), matched by equality, so a short prefix can never match two messages.
   - RESOLVED: Plan 09-09's fingerprint-equality rule (`--accept-review ORDER:FP` matched by whole-string equality at the configured `fingerprint_hex_chars` length, through Plan 09-02's `apply_acknowledgements`).

7. **Provision the new tables early?** D-174 lists provisioning first in the live sequence, but live tests for the new tables (and the batch's database checks) need them present. Recommendation: put the blocking operator provisioning checkpoint at the end of the audit plan (as 07-03 did for v2), additive and `IF NOT EXISTS`, and let D-174 step 1 become a confirmation.
   - RESOLVED: D-179 (blocking operator provisioning checkpoint at the end of Plan 09-04).

8. **Where do `.tmp-*` and failed run directories get reported?** Recommendation: a `leftovers` section in `batch.json` (counts and byte sizes, no paths), produced by a read-only walk.
   - RESOLVED: Plan 09-07's `leftovers` section in batch.json (run directories, `.tmp-*` directories and staging tables with byte sizes, no paths), filled by Plan 09-09.

## Environment Availability

| Dependency | Required By | Available | Version | Fallback |
|------------|------------|-----------|---------|----------|
| Python | everything | yes | 3.14.7 | - |
| psycopg | audit, lock, tests | yes | 3.3.4 | - |
| `initdb`, `pg_ctl`, `psql` | optional scratch-cluster tests (advisory lock, `run_orders`) | yes (PATH this session) | 18.6 | Use the live test DSN with a rolled-back superuser transaction, the existing pattern |
| PostGIS in a scratch cluster | promotion tests | no (not probed in a scratch cluster; `provision_vicmap_loader.sql` needs `CREATE EXTENSION postgis`) | - | Keep promotion tests on fakes (existing `publish` tests); scratch tier covers audit tables and locks only |
| GDAL `ogr2ogr`, `ogrinfo` | real discovery in the tracer | yes | 3.13.2 | - |
| git | `tests/test_repository_policy.py` (`git check-ignore`) | yes | - | - |
| Real PostgreSQL (vicmap, 17.5 per D-129) | D-174 live checkpoint only | not probed (rule: never run a CLI or write to the real database) | - | none; blocking operator checkpoint |
| Microsoft Graph credentials | D-174 live checkpoint only | not probed (read-only but tenant-wide; reaches the process only through the environment) | - | none; blocking operator checkpoint |
| `/mnt/c` DrvFs drop folder | drop-folder live use | yes (9p mount, writable, 286.4 GB free) | - | any absolute writable directory |

**Missing dependencies with no fallback:** none for the offline plans; the live credentials and database are the D-174 checkpoint's job.
**Missing dependencies with fallback:** PostGIS in a scratch cluster (see above).

## Validation Architecture

`workflow.nyquist_validation` is `true` in `.planning/config.json` (read this session), so this section is required.

### Test Framework
| Property | Value |
|----------|-------|
| Framework | `unittest` (standard library), Python 3.14.7; psycopg 3.3.4 for live tests |
| Config file | none (discovery by `-s tests -p 'test_*.py'`) |
| Quick run command | `nix develop path:. -c python -m unittest tests.test_batch_plan tests.test_batch_differential tests.test_batch tests.test_runlock -v` (the plan that owns a module runs only its own modules) |
| Full suite command | `nix develop path:. -c python -m unittest discover -s tests -p 'test_*.py'` (1380 OK today; never `python3 -I`) |
| Live tier | skips, never fails, without `VICMAP_TEST_POSTGRES_DSN` and `VICMAP_TEST_POSTGRES_SUPERUSER_DSN`; every live write runs in a superuser transaction that is rolled back; objects are pid-scoped `livetest_*`; the advisory-lock test uses a pid-derived key, never the production key |

### Phase Requirements to Test Map
| Req ID | Behavior | Test Type | Automated Command | File Exists? |
|--------|----------|-----------|-------------------|-------------|
| BATCH-01 | One run takes a fake-inbox downloadable order through scan, download, discovery, stage, publish and writes the report | integration (fake Graph, fake session, TRACER1 fixture, stub DB steps) | `python -m unittest tests.test_batch -k tracer` | no, Wave 0 (09-01) |
| BATCH-02 | A failure at each per-order step is recorded and the loop continues; later orders still run | fault injection | `python -m unittest tests.test_batch -k fault` | no, Wave 0 |
| BATCH-03 | Second holder gets `batch_lock_held`; lock free after `SIGKILL` of the holder; two acquires in one process cannot both succeed | subprocess, offline | `python -m unittest tests.test_runlock` | no, Wave 0 (09-03) |
| BATCH-03 | Advisory lock: second session refused, survives commit and rollback, released when the holder dies (bounded poll) | live (test key) or scratch cluster | `python -m unittest tests.test_batch_live -k advisory` | no, Wave 0 (09-04) |
| BATCH-04 | An order whose target is owned by another order is refused before staging (early preflight) and again by the shared guard; both orders named in the failure | unit with fake cursor plus live rolled-back | `python -m unittest tests.test_batch -k ownership tests.test_audit` | partial (guard tests exist in tests/test_audit.py and tests/test_publish.py) |
| BATCH-05 | Check 1 and check 2 thresholds, skip with reason, zip kept; `[batch]` bounds | unit with injected `disk_usage` | `python -m unittest tests.test_batch_plan -k disk` | no, Wave 0 |
| BATCH-06 | Cleanup keeps exactly four names and removes the rest; symlink and `..` escape attempts refused; `.tmp-*` and older runs untouched | unit on a temp tree | `python -m unittest tests.test_batch -k cleanup` | no, Wave 0 |
| BATCH-07 | Exit code table over every status, plus drop-file-left and the two drop refusals | differential oracle plus unit | `python -m unittest tests.test_batch_differential -k exit` | no, Wave 0 |
| OPS-01 | New DDL runs twice, CHECKs fire, loader append-only; writers record rows; `show_audit` prints them | text test, live rolled-back, unit | `python -m unittest tests.test_audit_provision tests.test_audit tests.test_show_audit` | partial (provision and audit tests exist and must be edited) |
| OPS-02 | Skip rule (D-159), recognition (D-160), crash-window recovery (three windows), retry of failed and waiting orders | differential oracle plus unit plus live | `python -m unittest tests.test_batch_differential tests.test_batch -k skip` | no, Wave 0 |
| RPT-01b | The four per-order fields are filled; inventory-only report still reports `not_yet_known` | unit | `python -m unittest tests.test_batch_report tests.test_report` | partial (tests/test_report.py:326 stays) |
| RPT-02b | Collisions listed; stale `supply_zip` filtered; no path, URL, message ID or credential in `batch.json` | unit plus canary text scan | `python -m unittest tests.test_batch_report` | no, Wave 0 |

### The differential oracle (project rule)
Follow tests/test_operator_zip_differential.py's structure exactly: the oracle is re-derived from the CONTEXT text with its own code (literal string tables, `type(x) is OrderStatus` checks, no import of the plan module, no `re`), an `ast` import-independence test enforces it, and disagreements are counted as leak (the code processes where the oracle holds, skips or waits) and strand (the reverse; baseline 0). Cover three decisions: the eligibility and skip table (rows 1-10), the ordering rule (D-158), and the exit-code function (D-164). Enumerate the cross product of status (4), selected/expiry presence, anomalies (0, 1), note subsets, `fallback_used`, local state (none, bad, ok with equal or different fingerprint), `published`, `recognisable`, then add a seeded fuzz of 5000 cases (Phase 8 ran 3426 enumerated and 5000 fuzz with leak 0 and strand 0).

Mutants that must each be caught (expected disagreement count above zero, recorded in the SUMMARY like Phase 8's 13 decision mutants): skip ignores the fingerprint; skip ignores `published`; recognise overrides a hold; the IN-01 note is ignored; anomalies are ignored for `downloadable`; `fallback_used` lets an older email through (D-155); `expired` downloads; `downloadable` waits; D-158 ordering reversed or groups swapped; exit code ignores `skipped_disk_space`; exit code counts `waiting_for_zip` or `held_for_review` as failures; acknowledgement matches by prefix or clears every note; `--order` bypasses eligibility. For predicate P, inject the classification result and prove: an OID mismatch, a present staging table, a missing marker, a digest mismatch, a different zip hash and an `AuditReadFailed` each give "not recognised" or an order failure, never "recognised".

### Fault-injection matrix (one test per row; each asserts: a `run_orders` row with the right status and reason, the loop continues to the next order, the zip and any run directory are kept, the exit code is non-zero where D-164 says so, nothing sensitive in stdout, stderr or `batch.json`)
Lock held; lock directory unwritable; configuration invalid; reader or loader password missing; scan fails; re-fetch fails (Graph failure, empty MIME, origin unauthenticated, zero or two links, link not allowlisted); disk check 1; archive fails and restore runs; download 404, timeout, too large, short write, `os.link` refused; sidecar write fails; order, message or artifact insert fails; disk check 2; discovery (traversal, ceiling, unreadable, empty, name collision, manifest write); ownership preflight refusal (owned by another order, unowned live table, not a table); staging load and validation failures; promotion failure, ambiguous and superseded verdicts; reader unavailable, verification failed, write not denied; summary write fails; outcome insert fails; cleanup fails; `run_orders` insert fails; drop file left behind; `KeyboardInterrupt` in the middle of an order records an interrupted finish and re-raises.

### Sampling Rate
- **Per task commit:** the quick command for the modules that task touched.
- **Per wave merge:** the full suite command.
- **Phase gate:** full suite green (1380 plus the new tests), the new tests included in every count, then the D-174 live checkpoint before `/gsd-verify-work`.

### Wave 0 Gaps
- [ ] `tests/test_batch_plan.py`, `tests/test_batch_differential.py` (BATCH-05, BATCH-07, OPS-02)
- [ ] `tests/test_batch.py` (tracer, fault injection, cleanup, skip and recovery windows)
- [ ] `tests/test_runlock.py` (BATCH-03)
- [ ] `tests/test_batch_report.py`, `tests/test_show_audit.py` (RPT-01b, RPT-02b, OPS-01)
- [ ] `tests/test_batch_live.py` (live and scratch-cluster tier; skips without the environment)
- [ ] Optional `tests/_scratch_pg.py` helper that runs `initdb`/`pg_ctl` in a temp directory on a non-5432 loopback port for audit-table and advisory-lock tests. It needs no PostGIS and never touches the real database; note that no test module imports another in this repository, so duplicate the small helper where needed
- [ ] Edits to existing pinned tests, in the same commit as their production change: tests/test_evidence.py (23 and 82 at four places plus two dictionaries), tests/test_audit_provision.py (six to eight tables, grants, the `UPDATE ... SET order_id` loop, the insert-per-table helper, the verification block), tests/test_run_baseline.py (the flag-less refusal, lines 363-377 and 795-825), tests/test_inventory_config.py (a `[batch]` tolerance test mirroring the `[operator_zips]` one at 326-334, and the unknown-section test at line 99), tests/test_publish_order.py, tests/test_staging.py and tests/test_operator_zip_cli.py (the lock)
- [ ] Framework install: none

## Security Domain

`security_enforcement` is not set in `.planning/config.json`, so it is treated as enabled; the project's Phase 8 SECURITY.md uses ASVS level 1 with `block_on high`.

### Applicable ASVS Categories
| ASVS Category | Applies | Standard Control |
|---------------|---------|-----------------|
| V2 Authentication | yes (credentials) | Environment only (`O365_AUTH_ID`, `O365_AUTH_SECRET`, `TENANT_ID`, `VICMAP_DB_PASSWORD`, `VICMAP_READER_PASSWORD`); never argv, config or output. The O365 credential is read-only but tenant-wide |
| V3 Session Management | no | No web sessions; the database lock session is covered under availability below |
| V4 Access Control | yes | Append-only grants (`SELECT, INSERT` only) on the new tables; the reader role is never named and gets nothing; the shared ownership guard decides table ownership in the database |
| V5 Input Validation | yes | Closed regexes everywhere: order IDs `[A-Za-z0-9]+`, fingerprints lowercase hex of bounded length, run timestamps, target tables `[a-z][a-z0-9_]{0,62}`; `--order` and `--accept-review` parsed with `fullmatch` and compared, never interpolated into output; DDL CHECKs mirror them |
| V6 Cryptography | yes (integrity only) | SHA-256 via `hashlib` for zip and manifest identity; no new cryptography |
| V7 Error Handling and Logging | yes | Closed-vocabulary events and `SafeFailure`; no path, URL, subject, message ID, DSN or credential in stdout, stderr, `batch.json` or `show_audit.py` output (RPT-03); canary tests |
| V12 Files and Resources | yes | Cleanup containment and symlink handling; lock file `0o600` with `O_NOFOLLOW`; drop-folder guards from Phase 8 reused unchanged |
| V14 Configuration | yes | `[batch]` validated and bounded; unknown sections still rejected (only `batch` added to the optional set) |

### Known Threat Patterns for this stack
| Pattern | STRIDE | Standard Mitigation |
|---------|--------|---------------------|
| Cleanup deletes outside `runs/` through a symlink or a crafted timestamp | Tampering, Elevation | Build the path from validated parts, `lstat` first, `rmtree` only per real child directory, unlink links as links; escape tests (Pattern 10) |
| Two runs corrupt `artifacts/`, `runs/` or the live tables | Tampering | File lock (kernel-released) then database advisory lock; three CLIs also take the file lock (D-172) |
| Stale lock blocks every run | Denial of Service | No lock file to go stale; keepalives on the database session; operator can terminate the session |
| Forged unauthenticated message holds an order | Denial of Service | Fails closed, own reason, `--accept-review` clears only the named message (accepted risk AR-P8-04) |
| Acknowledgement used to bypass the trust boundary | Spoofing | It clears only the hold, never selects or trusts the unauthenticated message; processing still uses the authenticated selected message and the re-fetch re-verifies origin and link |
| Re-fetch resolves a link outside the allowlist (SSRF) | Information Disclosure, Tampering | `allowed_https_target` against `[download]` hosts and prefixes, then `download_artifact`'s per-hop guards; the URL is never stored or printed |
| Disk exhaustion by unpacking or accumulated failed runs | Denial of Service | Two free-space checks; extraction ceilings; leftovers reported with sizes |
| Cross-order duplicate zip confuses the ledger | Repudiation | Read back on `record_artifact` returning `False`; refuse with a closed reason |
| Audit rows rewritten or forged | Tampering, Repudiation | No UPDATE or DELETE grant; CHECK regexes; closed status vocabulary in code |
| Database outage mid-run silently drops audit rows | Repudiation | Preflight before any order; a failed audit write is that order's failure and the next run recovers through predicate P |

## Recommended Plan Split (answers Q12; tracer-first, with file ownership so parallel plans never touch the same file)

| Wave | Plan | Scope | Requirements | Owns (files) |
|------|------|-------|--------------|--------------|
| 1 | 09-01 Tracer | `[batch]` config (`_OPTIONAL_SECTIONS` widened, `BatchConfig`, shipped `[batch] free_space_multiple = 5`); ALL new vocabulary (stage, reasons, batch and `show_audit` events) with the pin updates; `batch.py` per-order loop over injected step callables; `run_baseline.py` batch mode (lazy import, flags `--dry-run`, `--order`, `--accept-review`, refusal branch and tests removed); tracer test: fake inbox, one downloadable order, fake session serving `tests/fixtures/Order_TRACER1.zip`, real `run_discovery`, stubbed stage and publish, minimal `batch.json`, exit 0; one failing order proves isolation and exit 1 | BATCH-01, BATCH-02, BATCH-07 (skeleton) | config.py, vicmap.toml, evidence.py, run_baseline.py, vicmap_acquire/batch.py, tests/test_evidence.py, tests/test_run_baseline.py, tests/test_inventory_config.py, tests/test_batch.py |
| 2 | 09-02 Decision logic | New pure module `vicmap_acquire/batch_plan.py`: decision table, ordering, acknowledgement stripping, exit-code function, `disk_ok`; independent oracle, mutants, `ast` independence | BATCH-05 (logic), BATCH-07, OPS-02 (logic) | batch_plan.py, tests/test_batch_plan.py, tests/test_batch_differential.py |
| 2 | 09-03 Locks and CLI amendments | `runlock.py` (stdlib only); D-172 in `stage_order.py`, `publish_order.py`, `ingest_zip.py`; extract `stage_run_directory` and `publish_run_directory`; lock seams in the three CLI test modules | BATCH-03 (file lock) | runlock.py, stage_order.py, publish_order.py, ingest_zip.py, tests/test_runlock.py, tests/test_publish_order.py, tests/test_staging.py (stage_order part), tests/test_operator_zip_cli.py |
| 2 | 09-04 Audit | The two tables and grants appended to the v2 SQL; `audit.py` batch writers and readers (cursor-based), `read_published`, advisory-lock open and liveness, early ownership preflight; test updates; BLOCKING operator provisioning checkpoint at the end (additive, `IF NOT EXISTS`, as 07-03) | OPS-01, BATCH-03 (database lock), BATCH-04 (preflight) | db/provision_vicmap_audit_v2.sql, audit.py, tests/test_audit.py, tests/test_audit_provision.py, tests/test_batch_live.py |
| 2 | 09-05 Steps | `operator_zip.py` public archive and restore wrappers and `plan_drop_folder`; new `vicmap_acquire/batch_steps.py` with refetch and verify, download with archive and restore, disk guard, cleanup (symlink-safe), strictly increasing per-order timestamp, `DownloadPolicy` parity test | BATCH-05, BATCH-06 | operator_zip.py, batch_steps.py, tests/test_operator_zip.py, tests/test_batch_steps.py |
| 3 | 09-06 Integration | Real per-order pipeline in `batch.py` using plans 02-05: audit interleaving (Pattern 11), recognition predicate P, skip and retry, `--accept-review`, drop-folder step with IN-03 loader and IN-06, link-life record (D-163), signal handling, fault-injection matrix, crash-window tests | BATCH-01, BATCH-02, BATCH-04, OPS-02 | batch.py, tests/test_batch.py |
| 3 | 09-07 Report and inspection | `assemble_batch_report` and writer (`batch.json` beside `inventory.json`), dry-run report, collisions, leftovers with sizes, stale-action filters; `show_audit.py` | RPT-01b, RPT-02b, OPS-01 | report.py, show_audit.py, tests/test_batch_report.py, tests/test_show_audit.py |
| 4 | 09-08 Live proof | BLOCKING operator checkpoints (D-174): confirm provisioning, `--dry-run` reviewed, one full real run, QGIS and `show_audit.py` comparison, immediate re-run (skip rule) plus a concurrent second invocation (lock); record measured link ages | all, live evidence | .planning only |

Why this order: the pure decision logic and the closed vocabulary are the two things every other plan depends on, and the vocabulary is the only shared mutable file, so it goes first and alone. Wave 2 plans own disjoint files. Plan 05 and plan 03 both touch code the CLIs depend on, so the extraction of `stage_run_directory` and `publish_run_directory` lives in plan 03 (the plan that already edits those CLIs). Plan 06 is the only plan that edits `batch.py` after the tracer, which removes the usual merge conflict. Plan 08 is the only plan that touches the real mailbox or database; plans 01-07 run entirely offline, with the optional scratch cluster or the rolled-back live tier for database behaviour.

## Sources

### Primary (HIGH confidence; opened or measured this session)
- `.planning/phases/09-batch-orchestrator/09-CONTEXT.md`, `.planning/REQUIREMENTS.md`, `.planning/STATE.md`, `.planning/ROADMAP.md` (Phase 9), `.planning/config.json`
- `.planning/phases/08-operator-supplied-zip-ingestion/08-RESEARCH.md` (style), `08-SECURITY.md` (audit notes IN-03, IN-06), `08-REVIEW.md` (IN-06)
- Code read: `run_baseline.py`, `read_mailbox.py`, `discover_order.py`, `stage_order.py`, `publish_order.py`, `ingest_zip.py`, `vicmap_acquire/{inventory,operator_zip,download,candidates,graph,config,audit,manifest,extraction,report,evidence}.py`, `vicmap_acquire/publish.py` (lines 100-360, 455-855, 995-1260, 1263-1376, 1461-1735), `vicmap_acquire/staging.py` (1146-1339), `vicmap_acquire/adoption.py` (270-380), `db/provision_vicmap_audit_v2.sql`, `db/provision_vicmap_loader.sql`, `vicmap.toml`, `flake.nix`
- Tests read: `tests/test_audit_provision.py`, `tests/test_operator_zip_differential.py` (structure), `tests/test_run_baseline.py` (1100-1215, 340-380), `tests/test_staging.py` (708-766), `tests/test_operator_zip_cli.py` (980-1030), `tests/test_publish_order.py` (1-120, 235-262), `tests/test_repository_policy.py`, `tests/test_inventory_config.py` (grep), `tests/test_evidence.py` (grep), `tests/test_report.py` (300-345), `tests/test_adoption.py` (560-590)
- Measurements: `flock` on ext4 and on the `/mnt/c` 9p mount (probe scripts in the session scratchpad); advisory-lock behaviour, `tcp_keepalives_*` and the draft DDL on a throwaway PostgreSQL 18.6 cluster on loopback port 54329 (stopped afterwards; the real database was never connected to); `shutil.disk_usage` and `st_dev` on `runs/`, `artifacts/`, `reports/`; `du -sb` and a delete-timing run on a copy of `runs/OK0VUZ/20261108T225016Z` (copy removed); read-only comparison of the OK0VUZ sidecar, manifest and summary; read-only counts from `reports/20261106T060952501615Z/inventory.json`
- [CITED: postgresql.org/docs/current/explicit-locking.html, section 13.3.5] session-level advisory lock semantics (fetched this session)

### Secondary (MEDIUM confidence)
- None used.

### Tertiary (LOW confidence)
- None used; items resting on unprobed live state are in the Assumptions Log.

No Context7 or other documentation provider was needed: the only external surfaces are the Python standard library, psycopg 3 and PostgreSQL, all measured directly.

## Metadata

**Confidence breakdown:**
- Standard stack: HIGH, no new dependency; interpreter and driver versions read from the live environment
- Architecture: HIGH for seams and call order (read at file and line), MEDIUM for the recommended audit interleaving, which is a design choice not yet exercised against the real database
- Pitfalls: HIGH for the test pins and import policies (each read at its line); MEDIUM for live-state predictions (A4 to A6)

**Research date:** 2026-11-18
**Valid until:** 2026-12-18 for the in-repo facts, or sooner if any of `evidence.py`, `operator_zip.py`, `audit.py`, `publish.py` or the pinned test files change before planning; the live-state assumptions (A4 to A6) go stale as soon as the mailbox is rescanned
