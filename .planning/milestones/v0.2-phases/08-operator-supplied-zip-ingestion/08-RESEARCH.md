# Phase 8: Operator-Supplied Zip Ingestion - Research

**Researched:** 2026-11-10
**Domain:** local-file ingestion gated on a fresh read-only inbox classification; provenance sidecar extension; closed-vocabulary evidence; WSL/DrvFs filesystem behaviour
**Confidence:** HIGH (every in-repo claim was read this session; filesystem behaviour was measured on this machine; the only external-library surface is the Python stdlib)

<user_constraints>
## User Constraints (from CONTEXT.md)

### Locked Decisions

- **D-134:** A new CLI, **`ingest_zip.py`**, follows the `verb_noun.py` convention. `ingest_zip.py --order <ID> --file <path>` ingests one zip. It **copies** the file into `artifacts/Order_<ID>.zip`, verifies the copy's SHA-256 against the source, and writes the provenance sidecar. The operator's original file is kept.
- **D-135 (operator):** The drop folder is configured by an **absolute path anywhere** (for example a Windows folder under `/mnt/c/...`) in a new `vicmap.toml` section, e.g. `[operator_zips] drop_dir = "/abs/path"`. `ingest_zip.py --drop-folder` processes it. Only **regular files** named exactly `Order_<ID>.zip` (`[A-Z0-9]{6}`, D-105) are considered, and symlinks are ignored. Phase 9's batch calls the same library function, so ZIP-02's "the batch picks up those matching flagged orders" is satisfied there.
- **D-136 (operator):** A drop-folder file is a **verified move**:
  1. Copy it into `artifacts/`.
  2. Verify the copy's SHA-256 equals the source file's.
  3. Write the sidecar.
  4. Only then **delete the dropped file**.

  A file is **kept** if anything failed (refused, a copy or verify error, a write error), and its reason is reported. Copying before deleting means an interrupted run can never lose the operator's file. The zips are stored elsewhere too, so the drop folder is not the only copy. A file is never deleted from `--file`.
- **D-137 (operator):** If `artifacts/Order_<ID>.zip` (and/or its sidecar) already exists, the existing pair is **archived automatically** to `artifacts/superseded-<UTC>/`, then the new zip is ingested. Nothing in `artifacts/` is ever deleted or overwritten in place. This amends the D-129 manual move-aside, for ingestion only.
- **D-138 (operator):** Drop-folder files whose names are not exact (e.g. `Order_93UG5K (1).zip`, `order_93ug5k.zip`, other files) are **listed as ignored with a reason** and left untouched.
- **D-139:** Evidence comes from a **fresh read-only inbox scan at ingest time**, using the same inventory classification as `run_baseline.py --inventory-only` (`run_inventory_only` and its building blocks). The O365 credential is read-only but tenant-wide. The report file on disk is never trusted as evidence, because it is an unauthenticated local file.
- **D-140:** Only orders the scan classifies as **`expired`** are eligible. The other statuses are refused, each with its own closed-vocabulary reason: `downloadable` (its email link still works, so use `read_mailbox`); `no_ready_notification`; `order_issue`; an order absent from the inbox.
- **D-141:** An expired order is refused if its selected ready notification carries an **anomaly note**. Examples: `order_id_mismatch` (like SFVT7C, D-109); an ambiguous or unusable link (`candidate_ambiguous` and similar); `newer_unauthenticated_message` (Phase 6 WR-02 "needs review"). The planner fixes the exact blocking set from `InventoryNote`, failing closed for any note not explicitly allowed.
- **D-142:** At ingest: the filename's order ID must match exactly; with `--file`, `--order` must equal the filename's ID; the file must open as a zip; its total size must be within the shipped `[extraction]` ceilings. Contents are checked later by the existing extraction and discovery guards. There is no `.gdb` requirement at ingest.
- **D-143:** The provenance sidecar gains a **`source`** field, `operator_zip` or `email_download`. Legacy four-key sidecars still read as `email_download`, so existing artifacts and the v0.1 CLIs keep working. For an operator zip, `message_fingerprint` is the **trusted ready notification that evidences the order** (D-139).
- **D-144:** The sidecar also records **`supplied_at`** (UTC). It records **no local paths or original filenames** (the project's no-paths-in-output rule).
- **D-145:** **Phase 8 writes no database rows.** Phase 9's batch records artifacts in `vicmap_audit.artifacts`, whose `origin` column already accepts `'operator_zip'` (v2 DDL).
- **D-146:** Output: one closed-vocabulary success event per accepted zip, and one `SafeFailure` line, with its reason code, per refused zip; `--file` exits 1 if refused; `--drop-folder` exits 0 when the run itself succeeded even if some files were refused or ignored, like the inventory (D-103); non-zero is reserved for run failures (config, auth, Graph, filesystem).
- **D-147:** Live proof happens at a **blocking checkpoint**. The operator supplies one real **expired** order's zip, one of the nine 2026-08-19 orders they downloaded before expiry (D-109). The operator picks the order and the zip's location. The executor ingests it with `--file` and through the drop folder, then runs **discovery only** through a scratch config naming that order. That writes `runs/` and touches no database. Staging and publishing non-OK0VUZ orders wait for Phase 9.
- **D-148:** The accept/refuse decision (status x notes x filename x existing artifact) is tested against an **independent differential oracle** (project rule), with mutants that must disagree.

### Claude's Discretion

- The exact module split (e.g. `vicmap_acquire/operator_zip.py` as the library, with `ingest_zip.py` as a thin CLI), the reason-code names and stages within `evidence.py`'s closed-vocabulary conventions, and the `[operator_zips]` key names and validation.
- Whether one inbox scan is shared across all drop-folder files in a run (expected: one scan per run).
- How the copy is made atomic (same-directory temp file plus `os.link`/rename, as `download.py` already does).

### Deferred Ideas (OUT OF SCOPE)

- Database audit rows for operator zips: Phase 9 (D-145).
- Staging and publishing non-OK0VUZ orders end to end: Phase 9's batch.
- Operator-resolved orders (backlog 999.3) and Safe Links unwrapping (backlog 999.4) are unchanged.
</user_constraints>

<phase_requirements>
## Phase Requirements

| ID | Description | Research Support |
|----|-------------|------------------|
| ZIP-01 | Operator can supply a zip for an order via a CLI argument naming the order ID and path | `ingest_zip.py --order --file` (D-134); pure decision function + I/O ingest function split; filename/`--order` precedence in "Decision function" below |
| ZIP-02 | Operator can place `Order_<ID>.zip` in a configured drop folder, and the batch picks up those matching flagged orders | `[operator_zips] drop_dir`; `os.scandir` + `follow_symlinks=False` (measured); library function takes an already-computed `InventoryResult` so Phase 9 reuses one scan; **`load_config` currently rejects an `[operator_zips]` section (measured) and must be widened** |
| ZIP-03 | Accepted only when evidenced by a trusted ready notification in the inbox and filename order ID matches; otherwise rejected with a stated reason | Measured note-attachment table (which notes can co-occur with `expired`); recommended order-level fail-closed blocking rule; new closed reason codes; differential oracle design |
| ZIP-04 | Accepted zip recorded with operator-supplied provenance and SHA-256, then passes the same extraction/discovery/staging/publication guards | Sidecar `source`/`supplied_at` extension (reader currently rejects any non-4-key sidecar, measured); `discover_order.py` is order-agnostic and ran end to end on a scratch config (measured) |
</phase_requirements>

## Project Constraints (from CLAUDE.md)

No `./CLAUDE.md` or `./.claude/CLAUDE.md` exists in the repo, and there is no `.claude/skills/` or `.agents/skills/` directory (checked this session). Constraints that apply instead come from the phase brief, the user's persisted memory, and CONTEXT.md:

- Never run anything that connects to the database or the mailbox (no `read_mailbox.py`, no `run_baseline.py`, no live tests). The test DSN is the **real** database.
- The O365 credential is read-only but **tenant-wide**, not mailbox-scoped. Never write otherwise in a verification record.
- Measure before framing options; quote numbers (memory: measure-before-framing-options).
- Classification logic gets an **independent differential oracle**, with leak/strand accounting and an `ast` import-independence test (memory: differential-oracle-testing; precedent `tests/test_expiry_differential.py`).
- Never print secrets, DSNs, URLs, subjects or message IDs. No local paths or original filenames in output or in the sidecar (D-144).
- Offline unit tests run as `nix develop path:. -c python -m unittest <module>`. Live tests skip, never fail, without their environment.
- Use `fullmatch`-style anchoring and ASCII-only order-ID rules (see Pitfall 4).

## Summary

Phase 8 is a small amount of new I/O code wrapped around four existing seams, and the risk is almost entirely in the seams, not in the new code. The seams, all read and exercised this session: (1) `run_baseline.run_inventory_only` builds an `InventoryPolicy`, scans, then writes a report; the scan half can be extracted so `ingest_zip` gets an `InventoryResult` with no report written. (2) `download.write_provenance_sidecar`/`read_provenance_sidecar` enforce an exact 4-key set, so any `source`/`supplied_at` sidecar is **rejected today** (measured: `provenance_unavailable`) and must be widened with a strict reader. (3) `config.load_config` allows exactly the five v0.1 sections plus `inventory`, so adding `[operator_zips]` makes **all four v0.1 loaders fail with `config_invalid`** (measured) until it is tolerated. (4) `evidence.py` is a closed vocabulary pinned by three hard-coded `22 stages / 66 reasons` assertions and a full expected-dict test, all of which must be updated in the same commit as any new reason.

The central finding for ZIP-03 is a **measured** one. Enumerating 5,488 synthetic orders (7^3 x 4 x 4) through the real `_classify_order` shows that the notes which can accompany an `expired` order are: `candidate_ambiguous`, `link_not_allowlisted`, `order_id_mismatch` (strict form) — all on messages *other than* the selected one; `link_expiry_unparseable` and the tolerated `order_id_mismatch` note — on the selected one; and `earlier_order_issue` and `newer_unauthenticated_message` as order notes. `untrusted_sender` and `origin_unauthenticated` are informational-only and can never appear on an order row. D-141's wording ("the *selected* ready notification carries an anomaly note", with `candidate_ambiguous` as an example) cannot be implemented literally for most of its own examples, because the selected message is by construction a *usable* one. The planner therefore needs an order-level rule. Recommended: block unless every anomaly and note on the order is in an explicit allowlist, and the allowlist holds exactly one value, `earlier_order_issue`.

The live picture is benign: the latest local inventory (2026-11-06) has 35 orders, 9 expired, all 9 received 2026-08-19 with one ready and one confirmation and **zero** anomalies or notes, so the recommended strict rule would accept all nine and the lenient message-scoped rule would give the same answer. Filesystem measurements on this WSL host show `os.link` across ext4 to the DrvFs mount fails with `EXDEV` (so copy, never link, from a `/mnt/c` source), `os.scandir(...).is_file(follow_symlinks=False)` correctly rejects a DrvFs symlink, and DrvFs lookups are case-insensitive (so listing names must come from `scandir`, never from `exists()` on a constructed name).

**Primary recommendation:** Build `vicmap_acquire/operator_zip.py` as a pure decision function `decide(...)` (oracle-tested) plus an I/O function that takes an already-computed `InventoryResult`; extract `scan_inventory()` out of `run_inventory_only` in `run_baseline.py` (names stay bound there); widen `load_config`, the sidecar reader and the evidence vocabulary in one wave with their pinned tests; order the ingest as copy+hash to a same-directory temp, verify, archive existing pair, `os.link` commit, sidecar commit, and only then delete a drop-folder source.

## Architectural Responsibility Map

| Capability | Primary Tier | Secondary Tier | Rationale |
|------------|-------------|----------------|-----------|
| Accept/refuse decision (status x notes x filename x existing artifact) | Pure library function (`operator_zip.decide`) | CLI renders result | No I/O, so it can be fuzzed against an independent oracle (D-148) and reused unchanged by Phase 9 |
| Inbox evidence (status, selected trusted ready message) | Existing `inventory.run_inventory` via extracted `scan_inventory` | `GraphMailbox` (read-only) | D-139: one authenticated scan, never the on-disk report |
| Source-file checks (regular file, zip opens, ceilings) | Library I/O function | stdlib `zipfile`/`os` | Cheap, local, no network; run before the scan so refusals cost no Graph calls |
| Atomic copy, SHA-256 verify, archive, publish | Library I/O function | `download._fsync_directory`/`os.link` idiom | Same commit-point idiom as `download.py`; copy (not link) because the source may be on another filesystem |
| Provenance record | `download.py` sidecar writer/reader (extended) | `evidence.py` event | The sidecar is the only durable record this phase writes (D-145) |
| Drop-folder enumeration | Library function over `os.scandir` | CLI | Reused by Phase 9; takes an `InventoryResult` instead of a Graph, so no second scan |
| Output | `evidence.py` closed vocabulary | CLI `render_*` | One success event per accepted zip, one `SafeFailure` per refusal (D-146) |
| Config (`[operator_zips]`) | `vicmap_acquire/config.py` (pure, no network) | `read_mailbox.load_discovery_config` for ceilings | Matches the `[inventory]` loader pattern |
| Downstream guards (extract, discover, stage, publish) | Unchanged existing CLIs | Scratch config for non-OK0VUZ orders | `discover_order.py` hard-codes no order ID (measured) |

## Standard Stack

### Core

No new external packages. Everything is the Python 3.14.7 stdlib plus the project's own modules. [VERIFIED: `nix develop path:. -c python --version` printed `Python 3.14.7`]

| Library | Version | Purpose | Why Standard |
|---------|---------|---------|--------------|
| `hashlib` | stdlib | streaming SHA-256 of source and copy | already used by `download.py`, `extraction.py`, `read_mailbox.run_provenance` |
| `zipfile` | stdlib | "opens as a zip" + central-directory ceilings preflight | already the extraction reader (`extraction.py:319`) |
| `os` (`scandir`, `link`, `rename`, `open`, `fstat`) | stdlib | drop-folder listing, atomic publish, archive | same idiom as `download._publish_artifact` |
| `tempfile.mkstemp` | stdlib | same-directory private temp (`.vicmap-download-*.part`) | already used and already git-ignored |
| `vicmap_acquire.inventory` / `expiry` / `origin` | in repo | classification and trust | D-139 mandates reuse |
| `vicmap_acquire.evidence` | in repo | closed vocabulary | D-146 |
| `unittest` | stdlib | tests | project framework |

### Supporting

| Library | Version | Purpose | When to Use |
|---------|---------|---------|-------------|
| `GDAL ogrinfo` 3.13.2 | nix devShell | discovery in the D-147 checkpoint | only at the live checkpoint |
| `ogr2ogr -f OpenFileGDB` | nix devShell | build a tiny synthetic `.gdb` zip for offline end-to-end tests | offline fixtures (used in this research, see Measurements) |

### Alternatives Considered

| Instead of | Could Use | Tradeoff |
|------------|-----------|----------|
| copy to same-dir temp then `os.link` | `shutil.copy2`/`shutil.move` | `shutil.move` across filesystems is copy-then-delete with no hash verify and silently overwrites; fails D-136/D-137 |
| `os.link(temp, final)` from the source | hard link the operator's file | `EXDEV` when the source is on `/mnt/c` (measured); also would alias the operator's file |
| order-level block rule | message-scoped rule (block only notes on the selected message) | message-scoped cannot catch most of D-141's own examples (see ZIP-03 measurement); it would accept an order whose *newer* ready mail was ambiguous |

**Installation:** none. **Version verification:** not applicable (no packages).

## Package Legitimacy Audit

No external packages are installed by this phase, so the `package-legitimacy` gate has nothing to check.

| Package | Registry | Age | Downloads | Source Repo | Verdict | Disposition |
|---------|----------|-----|-----------|-------------|---------|-------------|
| (none) | — | — | — | — | — | n/a |

**Packages removed due to [SLOP] verdict:** none
**Packages flagged as suspicious [SUS]:** none

## Architecture Patterns

### System Architecture Diagram

```
 operator ──(--order ID --file PATH)──┐
 operator ──(--drop-folder)───────────┤
                                      v
                          ┌───────────────────────┐
                          │ ingest_zip.py (thin)  │  loads: load_inventory_config,
                          │ argparse, render_*    │  read_mailbox.load_discovery_config,
                          └──────────┬────────────┘  load_operator_zip_config (new)
                                     │
        ┌────────────────────────────┴───────────────────────────────┐
        │ per candidate file (drop folder: os.scandir, exact names;   │
        │ --file: one path)                                           │
        v                                                             │
 [1 local checks, NO network]                                         │
   filename ==fullmatch Order_[A-Z0-9]{6}.zip ; --order == filename ID│
   lstat S_ISREG (no symlink) ; source not under artifacts/           │
   zipfile opens ; central-dir ceilings <= [extraction] policy        │
        │ fail -> SafeFailure(reason) , file KEPT                     │
        v                                                             │
 [2 evidence, ONE scan per run, lazily on first file that passed 1]   │
   scan_inventory(config, environ) ──> InventoryResult (no report)    │
   row = orders[order_id] or None                                     │
        v                                                             │
 [3 decide(row, filename_id, order_arg) pure]                         │
   None -> not_in_inbox | downloadable | no_ready | order_issue       │
   expired & any anomaly/note not in ALLOWLIST -> needs_review        │
   expired & clean -> ACCEPT(message_fingerprint of selected message) │
        │ refuse -> SafeFailure , file KEPT                           │
        v                                                             │
 [4 copy] source -> artifacts/.vicmap-download-XXXX.part  (hash while copying, fsync)
 [5 verify] re-hash temp == source hash ; source (size,mtime_ns) unchanged ; zipfile re-check on the COPY
        │ fail -> remove temp, SafeFailure, file KEPT                 │
        v                                                             │
 [6 archive existing] if Order_ID.zip and/or sidecar exist:           │
   mkdir artifacts/superseded-<UTC>/ (exclusive) ; os.rename zip, sidecar into it
 [7 commit] os.link(temp, artifacts/Order_ID.zip)   <- commit point 1 ; unlink temp
 [8 sidecar] write_provenance_sidecar(source="operator_zip", supplied_at=now) <- commit point 2
 [9 success event] operator_zip_ingested
 [10 drop-folder only] unlink dropped file ; failure here is NOT an ingest failure
                       (event field drop_file_removed=false), like temp_cleanup_deferred
                                     │
                                     v
            artifacts/Order_<ID>.zip + .provenance.json
                                     │
     unchanged: discover_order.py -> stage_order.py -> publish_order.py (one order per config, D-99)
```

### Recommended Project Structure

```
ingest_zip.py                     # thin CLI (argparse, render, exit codes) -- verb_noun.py convention
vicmap_acquire/
├── operator_zip.py               # NEW library: decide(), ingest_zip_file(), process_drop_folder(), ZipPolicy
├── config.py                     # + OperatorZipConfig, load_operator_zip_config, validate_operator_zip_policy; load_config tolerates [operator_zips]
├── download.py                   # + source/supplied_at in write/read sidecar; ArtifactProvenance gains defaulted fields
├── evidence.py                   # + Stage.ZIP_INTAKE, ~11 ReasonCodes, SuccessEvent.operator_zip_ingested (+ ignored/summary events)
run_baseline.py                   # extract scan_inventory(); run_inventory_only calls it (behaviour unchanged)
tests/
├── test_operator_zip.py          # library: I/O ordering, crash windows, symlink/regular-file, archive
├── test_operator_zip_differential.py  # independent oracle + mutants (D-148)
├── test_operator_zip_cli.py      # CLI contract, fake graph via graph_factory
└── (updated) test_evidence.py, test_inventory_config.py, test_provenance.py, test_run_baseline.py
```

### Pattern 1: Extract the scan, keep `run_inventory_only` byte-identical in behaviour

**What:** `run_inventory_only` (run_baseline.py:64-108) does `validate_inventory_policy` → `clock()` once → build `GraphMailbox` → build `InventoryPolicy` from the config → `run_inventory` → `assemble_inventory_report` → `write_inventory_report`. The first four steps are the scan; the last two are the report. Extract steps 1-4 into `scan_inventory(config, environ, *, graph_factory, clock) -> InventoryResult` in `run_baseline.py` and have `run_inventory_only` call it. `GraphMailbox`, `InventoryPolicy`, `run_inventory` stay bound in `run_baseline`'s namespace.

**When to use:** `ingest_zip` needs status and the selected message but must not write a report (D-139) and must not read one from disk.

**Why here and not a new module:** `tests/test_run_baseline.py` asserts `run_baseline` and its listed paths import none of `read_mailbox`, `vicmap_acquire.download`, `staging`, `publish`, `extraction`, `discovery`, `manifest`, `psycopg`, `subprocess` (`_FORBIDDEN_MODULES`, tests/test_run_baseline.py:1023-1034). The extracted function adds no such import. `ingest_zip.py` may import `run_baseline` (precedent: `discover_order.py` imports `read_mailbox`), and itself imports `download` for the sidecar, which is fine because `ingest_zip.py` is not in `_INVENTORY_PATHS`.

**Example:**
```python
# Source: derived from run_baseline.py:64-108 (read this session)
def scan_inventory(config, environ, *, graph_factory=GraphMailbox, clock=_utc_now):
    validate_inventory_policy(config)
    reference_time = clock()
    graph = graph_factory(credentials=environ, mailbox_address=config.mailbox,
                          folder_name=config.folder)
    policy = InventoryPolicy(
        allowed_senders=config.allowed_senders,
        required_authentication_results=config.required_authentication_results,
        allow_order_id_mismatch=config.allow_order_id_mismatch,
        expiry_margin=timedelta(seconds=config.expiry_margin_seconds),
        link_retention=timedelta(days=config.link_retention_days),
        allowed_hosts=config.allowed_hosts,
        allowed_url_prefixes=config.allowed_url_prefixes,
        trusted_authserv_ids=config.trusted_authserv_ids,
    )
    return run_inventory(graph, policy, reference_time=reference_time), reference_time
```

### Pattern 2: Pure decision function, I/O function takes its output

**What:** `decide(row: OrderInventory | None, *, filename_order_id: str, requested_order_id: str | None, existing_artifact: bool) -> Accept(message_fingerprint_source=row.selected_message, archive_existing=bool) | Refuse(ReasonCode)`. No filesystem, no Graph, no clock. The I/O function calls it and acts on the result. Phase 9 calls the same I/O function per flagged order with the `OrderInventory` row it already holds.

**Rationale:** it is exactly the shape that `tests/test_expiry_differential.py` fuzzes (pure function of untrusted structured input against an independent oracle).

### Pattern 3: Commit-point ordering for the ingest (this is the crash-window analysis)

Order: **copy to same-dir temp → verify → archive existing → `os.link` → sidecar → delete source.** Copying first means a failure in the longest, most failure-prone step (disk full, a locked or half-written Windows file) happens before anything in `artifacts/` is disturbed.

| Crash/failure point | On-disk state | Consequence | Recovery |
|---|---|---|---|
| during copy | a `.vicmap-download-*.part` temp in `artifacts/`; existing pair untouched; source untouched | none | next run; temp is git-ignored (`**/.vicmap-download-*.part`); `finally` removes it on normal exceptions |
| after copy, verify fails | temp removed; existing pair untouched | refusal reported, source kept | operator retries |
| after `rename(zip)` into `superseded-*`, before `rename(sidecar)` | zip archived; old sidecar still in `artifacts/` | orphan sidecar; `discover_order` fails closed (`artifact_checksum_mismatch`, a missing file cannot match) | next ingest archives "whatever exists" (D-137 "and/or") |
| after archive, before `os.link` | no `Order_ID.zip`; temp still present (killed) or removed | order has no artifact; operator's source intact | rerun ingest |
| after `os.link`, before sidecar | zip without sidecar | `discover_order` raises `provenance_unavailable`; fail closed | rerun ingest archives the orphan zip and redoes it (duplicate `superseded-*` dir, harmless) |
| after sidecar, before source delete | complete artifact; dropped file still present | next drop-folder run re-ingests identical bytes: archives the good pair and rewrites it | benign churn; optional idempotence shortcut (same SHA-256 already ingested) is **not** recommended, it adds a branch the oracle must cover |
| source delete fails (read-only/locked) | artifact complete | **not an ingest failure** | success event carries `drop_file_removed: false`; precedent `DownloadResult.temp_cleanup_deferred`, download.py:224-244 and 541-555 |

### Anti-Patterns to Avoid

- **`Path.is_file()`/`os.path.isfile()` to vet drop-folder entries:** both follow symlinks (measured: a DrvFs symlink reports `is_file() == True`). Use `DirEntry.is_file(follow_symlinks=False)` or `S_ISREG(os.lstat(...).st_mode)`.
- **`Path.exists()` on a constructed name to test whether an exact-case file is present:** DrvFs lookups are case-insensitive (measured: `order_aaaaaa.zip` "exists" when only `Order_AAAAAA.zip` does). Enumerate with `os.scandir` and compare the real `entry.name`.
- **`os.link(source, artifact)`:** `EXDEV` across filesystems (measured). Always copy.
- **`shutil.copy*`/`shutil.move`:** no hash verification, silent overwrite.
- **Trusting the on-disk `reports/*/inventory.json`:** forbidden by D-139.
- **A new `ArtifactProvenance` positional field:** `tests/test_manifest.py:473` constructs it positionally with four arguments; new fields must be defaulted keyword fields.
- **Recording the dropped file's name or path** anywhere (sidecar, event, log): D-144.

## Don't Hand-Roll

| Problem | Don't Build | Use Instead | Why |
|---------|-------------|-------------|-----|
| Status/expiry classification | a second "is it expired" rule | `inventory.run_inventory` via `scan_inventory` | one definition of `expired` (age vs `link_retention_days`, margin) exists and is differential-tested (`expiry.link_is_downloadable`) |
| Origin authentication | own header parsing | `origin.verify_authenticated_origin` (inside the scan) | Phase 6 hardening (R1, WR-01, WR-03, D-112) |
| Order-ID shape | a new regex | `subjects._ORDER_ID_PATTERN = "[A-Z0-9]{6}"` with `re.fullmatch` | single source of truth (D-105); do not add a digit requirement |
| Message fingerprint | own hash | `evidence.fingerprint(selected.graph_message_id, config.fingerprint_hex_chars)` | identical to `read_mailbox.run_acquisition` and the report |
| Sidecar atomic write | new writer | extend `download.write_provenance_sidecar` | temp + `os.link` + `FileExistsError → ArtifactWriteFailed` already proven |
| Durable directory fsync | new helper | `download._fsync_directory` idiom (copy, or import) | swallows `OSError` by design |
| Zip safety at extraction | extra checks at ingest | existing `extraction._validate_members` and ceilings | D-142: contents are checked later by the existing guards |
| Safe event rendering | `print(json.dumps(...))` | `SuccessEvent.*`/`SafeFailure` + `render_*` | closed-vocabulary validators are the redaction boundary |
| Windows drop-folder file locking | retry loops | refuse and keep; report | a half-copied zip fails `zipfile` and is retried next run |

**Key insight:** every piece of risk in this phase is a *judgement over untrusted structured input* (filename, notes, status) or a *crash window between two filesystem commits*. Both already have in-repo idioms; the new code should be the thinnest glue that preserves them.

## Measurements (project rule: measure before framing)

All of the following were produced this session. No database or mailbox was touched. Private output was summarised to counts only.

### M1. Which `InventoryNote` values attach where

Read from `vicmap_acquire/inventory.py` (lines quoted verbatim):

```
class OrderStatus(str, Enum):
    DOWNLOADABLE = "downloadable"
    EXPIRED = "expired"
    NO_READY_NOTIFICATION = "no_ready_notification"
    ORDER_ISSUE = "order_issue"
```
```
class InventoryNote(str, Enum):
    UNTRUSTED_SENDER = "untrusted_sender"
    ORIGIN_UNAUTHENTICATED = "origin_unauthenticated"
    CANDIDATE_AMBIGUOUS = "candidate_ambiguous"
    ORDER_ID_MISMATCH = "order_id_mismatch"
    LINK_EXPIRY_UNPARSEABLE = "link_expiry_unparseable"
    EARLIER_ORDER_ISSUE = "earlier_order_issue"
    LINK_NOT_ALLOWLISTED = "link_not_allowlisted"
    NEWER_UNAUTHENTICATED_MESSAGE = "newer_unauthenticated_message"
```
[VERIFIED: vicmap_acquire/inventory.py:72-91]

Code reading (attachment sites): `untrusted_sender` and `origin_unauthenticated` go only to `InformationalReference` (inventory.py:272-284, 313-319), never to `OrderInventory.notes`/`anomalies`. `candidate_ambiguous`, `link_not_allowlisted` and (strict mode) `order_id_mismatch` are per-message `_ReadyEntry.note` on an **unusable** ready message and surface as `order.anomalies` (441-451, 488). The tolerated `order_id_mismatch` (shared `allow_order_id_mismatch = true`) is an `order.notes` entry on a **usable** message (453). `link_expiry_unparseable` is an anomaly on the **selected** message and forces `expired` (512-516). `earlier_order_issue` is an order note on each order-issue message, only when a ready message was selected (523-524). `newer_unauthenticated_message` is an order note on an auth-failed ready/order-issue message newer than the selection (535-539).

Exhaustive enumeration through the real `_classify_order` (3 ready slots x 7 kinds, 2 issue slots, 2 unauthenticated slots = 7^3 x 4 x 4 cases; 330 distinct `expired` note signatures), keeping only `expired` results and recording each note's position relative to the selected message:

| Kind | Note | Position vs the selected message | Occurrences |
|---|---|---|---|
| anomaly | `candidate_ambiguous` | newer 252, older 408 | never on selected |
| anomaly | `link_not_allowlisted` | newer 252, older 408 | never on selected |
| anomaly | `order_id_mismatch` (strict) | newer 252, older 408 | never on selected |
| anomaly | `link_expiry_unparseable` | on selected 680 | always on selected |
| note | `earlier_order_issue` | older 924 | always older |
| note | `newer_unauthenticated_message` | newer 1236 | always newer |
| note | `order_id_mismatch` (tolerated) | on selected 680, older 408 | |
| (none) | `untrusted_sender`, `origin_unauthenticated` | not reachable on an order row | 0 |

[VERIFIED: enumeration script run this session against the real `inventory` module, reference time 2026-11-10, retention 15 days, margin 3600 s]

**Consequence:** only `link_expiry_unparseable` and the tolerated `order_id_mismatch` can sit on the selected message. A literal "selected message carries an anomaly" rule would let `candidate_ambiguous`, `link_not_allowlisted`, strict `order_id_mismatch` and `newer_unauthenticated_message` through, i.e. it would fail D-141's own examples. `fallback_used == True` (a newer unusable ready message was skipped) is always accompanied by an anomaly, so an order-level anomaly rule subsumes it.

**Recommended blocking rule (fail closed):** for an `expired` row, ACCEPT only if `row.selected_message is not None` and `row.link_expires_at is not None` and every entry in `row.anomalies` is absent (the allowlist for anomalies is empty) and every entry in `row.notes` has `note in {EARLIER_ORDER_ISSUE}`. Anything else, including any `InventoryNote` value added later, refuses. Rationale for allowing `earlier_order_issue`: D-94 makes a later usable ready message supersede an earlier issue; the note is informational by design. [ASSUMED: that the operator wants `earlier_order_issue` allowed; see Open Question 2]

### M2. How `expired` is decided today

`estimated_link_expiry` returns `received_at + retention` (an empty query is the real DataShare shape; a signed `X-Amz-*` query can only tighten it; an unreadable query returns `None`). `link_is_downloadable` returns `expires_at >= reference_time + margin`; `None` is never downloadable. `_classify_order` marks the order `EXPIRED` when the selected ready message's expiry is `None` or fails that test (inventory.py:512-522). Shipped values: `expiry_margin_seconds = 3600`, `link_retention_days = 15`. [VERIFIED: vicmap_acquire/expiry.py:92-178, vicmap_acquire/inventory.py:502-522, vicmap.toml `[inventory]`]

Caveat carried from STATE.md: the 15-day retention is operator-stated, not measured; Phase 9 owes a measurement. So `expired` is an **estimate**, and D-140's refusal of `downloadable` means an order whose real link has died early cannot take a zip until the estimate also says `expired`. This is decided (D-140); only the operator-facing hint should say so.

### M3. What the live inventory says (counts only)

Latest local report (`reports/20261106T060952501615Z/inventory.json`, scan reference 2026-11-06, schema 1): 423 messages scanned (about 421 recognised, so about 421 MIME fetches in a whole-Inbox scan); 35 orders: 19 `downloadable`, 9 `expired`, 6 `no_ready_notification`, 1 `order_issue`. All 9 `expired` orders: one ready, one confirmation, zero issues, selected message received 2026-08-19, estimated expiry 2026-09-03, **zero notes and zero anomalies**. The `order_id_mismatch` and four `candidate_ambiguous` anomalies in this report sit on `no_ready_notification` orders, which D-140 already refuses. Operator actions: 9 `supply_zip`. [VERIFIED: summary script run against the local git-ignored report; no URLs, subjects or message IDs printed]

Implication: with the live data the strict order-level rule and a lenient rule accept the same nine orders, so the stricter, simpler rule costs nothing today. Scan wall time was **not** measured (it needs the mailbox, which is forbidden); 421 sequential MIME fetches is the baseline cost per `ingest_zip` run, and the drop-folder design pays it once per run.

### M4. Filesystem behaviour on this host (WSL2, `/mnt/c` is 9p/DrvFs)

Mount: `C:\ on /mnt/c type 9p (rw,noatime,aname=drvfs;...;metadata;...;symlinkroot=/mnt/,...)`; repo is on ext4 (`/dev/sdd`). Probe run in a scratch directory under `/mnt/c/Users/Public` (removed afterwards) and a scratchpad directory on ext4:

| Probe | Result |
|---|---|
| `os.link` ext4 <- DrvFs | `EXDEV` (errno 18) |
| `os.link` inside DrvFs, inside ext4 | OK / OK |
| write 64 MiB to DrvFs | 0.35 s |
| copy DrvFS->ext4 with in-flight SHA-256, then re-read hash of the copy | 0.34 s + 0.02 s (page-cached); hashes equal |
| file mode of a DrvFs file | `0o644` (directory `0o755`) |
| `os.symlink` on DrvFs | works; `Path.is_symlink()` True; **`Path.is_file()` True (follows)**; `lstat` is `S_IFLNK`; `DirEntry.is_file(follow_symlinks=False)` **False**; `DirEntry.is_symlink()` True; `os.open(..., O_NOFOLLOW)` raises `ELOOP` |
| case-insensitive lookup | `Path('order_aaaaaa.zip').exists()` is **True** when only `Order_AAAAAA.zip` exists; `scandir` names keep their real case |
| `unlink` of a `0o444` file on DrvFs | OK |
| read while another WSL handle holds the file open for append | OK |
| `st_ino` nonzero, `st_nlink` 1, `st_mtime_ns` populated | yes |
| `O_CREAT\|O_EXCL` second create | `FileExistsError` |
| `os.rename` into a fresh sibling directory (ext4) | OK |

[VERIFIED: probe script run this session on this host]. Not measured, so `[ASSUMED]`: behaviour when a **Windows** process holds the file with a sharing lock (read may fail with `PermissionError`/`EBUSY`); OneDrive "online-only" placeholder files (read triggers a fetch and may be slow); Windows Explorer copying in place (the final name appears before the bytes are complete, so a run can see a truncated zip — `zipfile` then fails and the file is kept, which is the correct outcome).

### M5. Scratch config for a non-OK0VUZ order (D-147), offline, no code change

No source file hard-codes `OK0VUZ` (`grep -nE OK0VUZ *.py vicmap_acquire/*.py` returned nothing). `discover_order.py`, `stage_order.py` and `publish_order.py` each read `allowed_order_ids[0]` and require exactly one (discover_order.py:258-260, stage_order.py:92-94, publish_order.py:122-124). A scratch directory containing `vicmap.toml` with `allowed_order_ids = ["ZZ9ZZ9"]`, plus its own `artifacts/` and `runs/`, ran `discover_order.py --config <scratch>/vicmap.toml` to exit 0 against a synthetic `Order_ZZ9ZZ9.zip` (a real OpenFileGDB made with `ogr2ogr`, 8,917 bytes, 19 members) with a sidecar written by the real `write_provenance_sidecar`. Output was `artifact_verified`, `archive_extracted`, `manifest_completed` with `target_tables: ["data_vmadd_test"]`, and `runs/ZZ9ZZ9/<ts>/manifest.json` was written under the **scratch** directory. [VERIFIED: command run this session]

Notes for the checkpoint: (a) `output_dir` and `run_dir` are resolved against the config file's parent and must stay inside it, and `output_dir.name` must be `artifacts` and not a symlink (config.py:296-303, 421-430), so a scratch config needs its **own** `artifacts/` rather than a symlink to the real one; run `ingest_zip.py --config <scratch>/vicmap.toml` as well so the zip lands there. This means "writes `runs/`" in D-147 lands in the scratch directory, not the repo `runs/`, which is the safer reading. (b) The scratch `vicmap.toml` still needs every section including `[inventory]` and, for `--drop-folder`, `[operator_zips]`.

### M6. Two blockers measured against the current code

On a copy of the shipped `vicmap.toml` with a trailing `[operator_zips]` section: `load_config`, `load_discovery_config`, `load_database_config` and `load_inventory_config` **all returned `config_invalid`**. A sidecar with the keys `order_id, message_fingerprint, sha256, byte_count, source, supplied_at` made `read_provenance_sidecar` raise `provenance_unavailable`. [VERIFIED: probe run this session; source lines config.py:389-396 and download.py:331]

## Common Pitfalls

### Pitfall 1: Adding `[operator_zips]` breaks every v0.1 CLI
**What goes wrong:** `load_config` requires `set(raw) - {"inventory"}` to equal the five v0.1 sections; any new section is `config_invalid` for `read_mailbox`, `discover_order`, `stage_order`, `publish_order`, `adopt_tables` and `run_baseline` (measured, M6).
**How to avoid:** change the tolerated set to `{"inventory", "operator_zips"}` in `load_config` (config.py:389), keep `[operator_zips]` optional for the v0.1 loaders, and extend `tests/test_inventory_config.py`'s `_V01_LOADERS` regression (`test_shipped_vicmap_toml_loads_through_all_four_loaders`, `test_removing_inventory_block_leaves_v01_loaders_unchanged`, `test_unknown_top_level_section_is_rejected_by_all_four_loaders`) to cover the new section. Make `load_operator_zip_config` require the section; `--file` ingestion should not need it.
**Warning signs:** any v0.1 test going red after editing `vicmap.toml`.

### Pitfall 2: The drop folder pointing at (or into) `artifacts/` deletes data
**What goes wrong:** with `drop_dir == artifacts_dir`, `Order_<ID>.zip` is "ingested" onto itself and then the "dropped file" (the live artifact) is deleted after step 4.
**How to avoid:** `validate_operator_zip_policy(zip_config, artifacts_dir)` must reject `drop_dir` equal to, inside, or containing `artifacts_dir` after `resolve()`. In the `--file` path, refuse a source whose resolved path lies under `artifacts_dir`. Test it with a mutant that removes the check (must go red).

### Pitfall 3: A `drop_dir` that is a symlink, relative, or contains `.`/`..`
**How to avoid:** copy the `report_dir` rule from config.py:494-497 (inspect the raw string for `""`, `.`, `..` parts; `Path.parts` silently drops `.`), require `is_absolute()`, reject `is_symlink()`. D-135 allows any absolute location, so **no** containment-in-config-root check (unlike `report_dir`).

### Pitfall 4: ASCII order-ID shape
**What goes wrong:** `str.isalnum()`, `str.isupper()`, `re.match`, `$` or `\Z` mistakes accept `order_93ug5k`, Unicode digits (`９３`), fullwidth letters, trailing newline, or 5/7-character IDs.
**How to avoid:** `re.fullmatch(rf"Order_({_ORDER_ID_PATTERN})\.zip", name)` with the existing `[A-Z0-9]{6}` (already ASCII-only, `fullmatch` rejects a trailing `\n`). The oracle must not use `re` at all (character-range loops), mirroring `tests/test_expiry_differential.py`.

### Pitfall 5: Reporting a filename or path in output
**What goes wrong:** D-138 says ignored files are "listed ... with a reason", but names are untrusted text and D-144 forbids filenames in records.
**How to avoid:** emit a closed `reason` for ignored files (`name_not_exact`, `not_a_regular_file`) and a name only if it passes a strict safe-scalar regex, else the literal `unrenderable_name` (precedent: `report._render_sender` / `UNRENDERABLE_SENDER`, evidence `_DIAGNOSTICS_FILENAME` "a bare file *name*, never a path"). Never emit the directory. `SafeFailure(order_id=...)` is only safe once the ID passed the shape check; a bad `--order` value must produce a failure with no `order_id`, not raise `ValueError` into `internal_failure`.

### Pitfall 6: Hash of the wrong bytes (TOCTOU between check and copy)
**What goes wrong:** zip-opens/ceilings are checked on the source, then the source changes (operator re-saves, Explorer finishes copying) before the copy.
**How to avoid:** open the source once with `os.open(O_RDONLY|O_NOFOLLOW)`, `fstat` it (`S_ISREG`), record `(st_size, st_mtime_ns)`, hash while copying that fd, and after the copy require the same `(st_size, st_mtime_ns)`; then re-run the zip/ceiling check on the **copy** (the bytes that will be stored). A fast source preflight is still worthwhile so refusals cost no scan.

### Pitfall 7: `superseded-<UTC>` collisions and overwrites
**What goes wrong:** two ingests in the same second, or `os.rename` onto an existing name (silent overwrite on POSIX).
**How to avoid:** use the microsecond UTC name format already used for report directories (`report.report_directory_name`: `%Y%m%dT%H%M%S%fZ`), create it with `mkdir(exist_ok=False)`, and treat `FileExistsError` as `artifact_write_failed`. Rename only into that fresh directory. Never `unlink` anything in `artifacts/`.

### Pitfall 8: Vocabulary changes leave pinned tests red
**What goes wrong:** `tests/test_evidence.py` hard-codes `22 stages / 66 reasons` in three places (lines 1832-1833, 1920-1921, 2082-2083), a full expected reason→stage dict (`expected = {` at line 245, compared at line 313), `test_every_stage_is_reachable_from_at_least_one_reason`, and a regex check `^[a-z0-9_]+$` on every hint (lines ~320-325).
**How to avoid:** add the new `Stage`/`ReasonCode`/`_FAILURE_POLICY` entries and update all pinned assertions and the expected dict in the same commit. Every new stage needs at least one reason; every hint must be lowercase snake case.

### Pitfall 9: `newer_unauthenticated_message` is sender-influenceable
**What goes wrong:** STATE.md blocker IN-01 says this note "must mean needs operator review, never a permanent download refusal". Under D-141 it refuses a zip ingest; a spoofed newer message could stall an order's ingest until a newer authenticated delivery arrives (backlog 999.3, operator-resolved orders, is the missing acknowledgement path).
**How to avoid:** follow D-141 (refuse) but make the hint say *review the inventory report*, do not make it a permanent state, and record the interaction in the Open Questions for the operator.

### Pitfall 10: Evidence proves the order existed, not that the zip's bytes are that order's bytes
**What goes wrong:** ZIP-03's evidence is a trusted ready notification plus a filename match. Nothing ties the zip *content* to the notification. The operator is the trust anchor for content.
**How to avoid:** do not overclaim in docs, events or the verification record. `supplied_at`, `source = operator_zip` and the SHA-256 make the substitution auditable, not impossible. Staging validation (row counts, SRID, geometry) remains the content guard.

## Code Examples

### Existing sidecar contract (verbatim values that the extension must preserve)

```python
PROVENANCE_SIDECAR_SUFFIX = ".provenance.json"
_PROVENANCE_KEYS = frozenset({"order_id", "message_fingerprint", "sha256", "byte_count"})
# temp name used by the artifact and sidecar writers:
tempfile.mkstemp(prefix=".vicmap-download-", suffix=".part", dir=output_dir)
```
[VERIFIED: vicmap_acquire/download.py:28,36,283-284]

```python
ARTIFACT_ORIGINS = ("email_download", "operator_zip")
```
[VERIFIED: vicmap_acquire/audit.py:63]

### Recommended sidecar reader shape

```python
# Source: derived from download.py:308-365 (read this session)
_LEGACY_KEYS = frozenset({"order_id", "message_fingerprint", "sha256", "byte_count"})
_SOURCE_KEYS = _LEGACY_KEYS | {"source"}
_OPERATOR_KEYS = _LEGACY_KEYS | {"source", "supplied_at"}
_SUPPLIED_AT = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]{6}\+00:00")

keys = set(payload)
if keys == _LEGACY_KEYS:
    source, supplied_at = "email_download", None
elif keys == _SOURCE_KEYS and payload["source"] == "email_download":
    source, supplied_at = "email_download", None
elif keys == _OPERATOR_KEYS and payload["source"] == "operator_zip":
    supplied_at = payload["supplied_at"]
    if not isinstance(supplied_at, str) or _SUPPLIED_AT.fullmatch(supplied_at) is None:
        raise ProvenanceUnavailable()
    datetime.fromisoformat(supplied_at)   # real calendar instant; ValueError -> ProvenanceUnavailable
    source = "operator_zip"
else:
    raise ProvenanceUnavailable()          # includes operator_zip without supplied_at, email_download with it
```

`ArtifactProvenance` gains `source: str = "email_download"` and `supplied_at: str | None = None` as **defaulted** fields so `tests/test_manifest.py:473`-style positional construction and equality still hold. `supplied_at` is rendered with the same format as `evidence._require_utc_timestamp` (`isoformat(timespec="microseconds")`). Recommendation: leave `write_provenance_sidecar`'s email-download output as the unchanged four keys (byte-identical to v0.1, `tests/test_provenance.py` pins exact bytes), and add `source`/`supplied_at` keyword parameters used only for operator zips.

### Fail-closed blocking rule (the decision core)

```python
# Source: derived from the M1 measurement; names are inventory.py's
_ALLOWED_NOTES = frozenset({InventoryNote.EARLIER_ORDER_ISSUE})

def decide(row, *, filename_order_id, requested_order_id, existing_artifact):
    if requested_order_id is not None and requested_order_id != filename_order_id:
        return Refuse(ReasonCode.ZIP_ORDER_ID_MISMATCH)
    if row is None:
        return Refuse(ReasonCode.ZIP_ORDER_NOT_IN_INBOX)
    if row.status is OrderStatus.DOWNLOADABLE:
        return Refuse(ReasonCode.ZIP_ORDER_DOWNLOADABLE)
    if row.status is OrderStatus.NO_READY_NOTIFICATION:
        return Refuse(ReasonCode.ZIP_ORDER_NO_READY_NOTIFICATION)
    if row.status is OrderStatus.ORDER_ISSUE:
        return Refuse(ReasonCode.ZIP_ORDER_ISSUE)
    if row.status is not OrderStatus.EXPIRED:          # any future status fails closed
        return Refuse(ReasonCode.ZIP_ORDER_NEEDS_REVIEW)
    if (row.selected_message is None or row.anomalies
            or any(n.note not in _ALLOWED_NOTES for n in row.notes)):
        return Refuse(ReasonCode.ZIP_ORDER_NEEDS_REVIEW)
    return Accept(evidence_message=row.selected_message, archive_existing=existing_artifact)
```

### Atomic copy with in-flight hash (sketch of the ingest core)

```python
# Source: derived from download.py:224-305 idiom
fd = os.open(source, os.O_RDONLY | os.O_NOFOLLOW)
with os.fdopen(fd, "rb") as src:
    st = os.fstat(src.fileno()); assert stat.S_ISREG(st.st_mode)
    tmp_fd, tmp_name = tempfile.mkstemp(prefix=".vicmap-download-", suffix=".part", dir=artifacts_dir)
    digest = hashlib.sha256()
    with os.fdopen(tmp_fd, "wb") as out:
        for chunk in iter(lambda: src.read(1 << 20), b""):
            digest.update(chunk); out.write(chunk)
        out.flush(); os.fsync(out.fileno())
# re-hash tmp_name -> must equal digest ; fstat/stat(source) -> (size, mtime_ns) unchanged
# then archive existing pair, os.link(tmp_name, final), write sidecar, unlink tmp (best effort)
```

### Proposed evidence additions (names are Claude's discretion)

New `Stage.ZIP_INTAKE = "zip_intake"` (23 stages) and these reasons (66 + 11 = 77), each with a lowercase-snake hint:

| Reason | Meaning | Source decision |
|---|---|---|
| `zip_order_downloadable` | link still live; use `read_mailbox` | D-140 |
| `zip_order_no_ready_notification` | no trusted ready notification | D-140 |
| `zip_order_issue` | latest event is an order issue | D-140 |
| `zip_order_not_in_inbox` | no trusted message names this order | D-140 |
| `zip_order_needs_review` | anomaly/note not allowlisted, or unknown status | D-141 |
| `zip_filename_invalid` | not exactly `Order_<ID>.zip` | D-142 |
| `zip_order_id_mismatch` | `--order` differs from filename ID | D-142 |
| `zip_source_invalid` | missing, symlink, not a regular file, unreadable, under `artifacts/` | D-135/D-142 |
| `zip_not_a_zip` | does not open as a zip (includes a truncated half-copy) | D-142 |
| `zip_exceeds_ceilings` | member count / member size / total / ratio / archive size over policy | D-142 |
| `zip_copy_mismatch` | copy hash differs, or the source changed during the copy | D-136 |

Reuse `ARTIFACT_WRITE_FAILED` (copy, archive, link, sidecar failures), `CONFIG_INVALID`, the Graph reasons (map `GraphFailure.code` exactly as `run_baseline.main` does, run_baseline.py:167-170) and `INTERNAL_FAILURE`. Do **not** reuse `ORDER_ID_MISMATCH`, `ARCHIVE_UNREADABLE` or `ARTIFACT_CHECKSUM_MISMATCH`: their hints (`review_order_identity_without_bypassing_policy`, `request_a_fresh_delivery`) are wrong advice for an operator zip.

Success events: `operator_zip_ingested` (order_id, byte_count, sha256, message_fingerprint, supplied_at, `source: "operator_zip"`, and for drop-folder `drop_file_removed` bool); `zip_drop_file_ignored` (closed `reason`, safe-or-`unrenderable_name` name); optionally `zip_drop_folder_processed` (accepted/refused/ignored counts). D-146 requires only the first; the others serve D-138 and exit-0 reporting. The event key `"event"` must not equal a `Stage` value (Phase 6 comment, evidence.py:95-98).

## State of the Art

| Old Approach | Current Approach | When Changed | Impact |
|--------------|------------------|--------------|--------|
| Manual operator move-aside of an artifact pair (D-129) | automatic archive to `artifacts/superseded-<UTC>/` at ingest | D-137 | ingest never deletes or overwrites in `artifacts/` |
| 4-key provenance sidecar only | `source` (+ `supplied_at` for operator zips), legacy reads as `email_download` | D-143/D-144 | the `audit.ARTIFACT_ORIGINS` value comes straight from the sidecar in Phase 9 |
| Evidence from the live artifact URL | evidence from a fresh authenticated scan | D-139 | the unauthenticated on-disk report is never evidence |

**Deprecated/outdated:** none relevant.

## Assumptions Log

| # | Claim | Section | Risk if Wrong |
|---|-------|---------|---------------|
| A1 | The operator wants `earlier_order_issue` allowed and every other note blocking at order level | M1 / Code Examples | If the operator wants it blocked, `_ALLOWED_NOTES` becomes empty (one-line change, oracle/mutants must follow) |
| A2 | "its total size must be within the shipped `[extraction]` ceilings" (D-142) means *declared uncompressed* totals/member counts/member sizes/ratio from the zip central directory, plus the archive's byte size against `[download] max_bytes` | Open Question 1 | A different reading (archive byte size vs `max_total_bytes` only) would accept or refuse different files |
| A3 | A Windows process holding a sharing lock makes the read fail with `PermissionError`/`EBUSY` and the run just keeps the file | M4 | A hang instead of an error would block a drop-folder run; add a bounded open |
| A4 | OneDrive online-only placeholder files read slowly but correctly through DrvFs | M4 | Long stalls on a placeholder |
| A5 | `zipfile.ZipFile(path)` memory use on a hostile central directory with millions of entries is acceptable for an operator-supplied file (same exposure `extract_artifact` already has) | Security | A pathological zip could exhaust memory at ingest; mitigated by the file-size ceiling |
| A6 | Skipping the "same SHA-256 already ingested" idempotence shortcut is acceptable (duplicate `superseded-*` after a crash between sidecar and source delete) | Pattern 3 | Operator may prefer no duplicate archive dirs |
| A7 | A whole-Inbox scan of about 421 MIME fetches per `ingest_zip` run is acceptable latency (not measured; needs the mailbox) | M3 | A slow `--file` run; an optional `only_order_ids` filter before the MIME fetch would cut it (needs an equivalence test against the unfiltered scan) |

## Open Questions

1. **What does D-142 "total size within the `[extraction]` ceilings" mean precisely?**
   - What we know: `[extraction]` holds `max_total_bytes`, `max_member_bytes`, `max_member_count`, `max_compression_ratio`; `[download] max_bytes` caps the archive's own size for email downloads (both 10 GiB / 4 GiB / 4096 / 200 as shipped).
   - What's unclear: archive byte size vs declared uncompressed total.
   - Recommendation: apply all of them at ingest from central-directory metadata (declared sizes are untrusted; extraction still enforces on actual bytes) and also cap the file's byte size at `[download] max_bytes`. Confirm with the operator.

2. **Block set for D-141 (order-level vs message-scoped; is `earlier_order_issue` allowed?)**
   - What we know: measured table M1; live `expired` orders have no notes at all.
   - What's unclear: whether an *older* unusable ready message (e.g. an ambiguous Safe-Links mail from before the selected one) should strand the order.
   - Recommendation: order-level, allowlist `{earlier_order_issue}`. An old junk message is operator-visible via `review_ready_message_anomaly` already; with no way to resolve it (999.3), the strict rule can strand an order, so this is the one place the operator should confirm.

3. **What `drop_dir` value ships in the tracked `vicmap.toml`?**
   - The path is operator-specific and absolute (D-135). Recommendation: do not invent one; leave `[operator_zips]` out of the shipped file and have the operator add it locally, with `--drop-folder` returning `config_invalid` when absent (and a documented example in a comment), or let the operator supply the path at planning time.

4. **Should new email downloads also write an explicit `source: "email_download"`?**
   - Recommendation: no (byte-identical v0.1 output; the reader maps absence to `email_download`). Phase 9 reads the origin through `read_provenance_sidecar`.

5. **Is a refusal for `newer_unauthenticated_message` acceptable as a (limited) stall vector?** (Pitfall 9). It follows D-141; flagged because STATE.md IN-01 wants it to be "review", not permanent.

## Environment Availability

| Dependency | Required By | Available | Version | Fallback |
|------------|------------|-----------|---------|----------|
| Python (nix devShell) | everything | yes | 3.14.7 | — |
| GDAL `ogrinfo`/`ogr2ogr` | D-147 discovery checkpoint; building a synthetic `.gdb` fixture | yes | 3.13.2 | — |
| `unittest` offline modules | validation | yes | 137 tests in provenance/inventory/inventory_config/run_baseline ran OK in 1.2 s | — |
| ext4 working tree + `/mnt/c` DrvFs | drop folder | yes | `/mnt/c` is `9p drvfs`, writable under `Users/Public` | any absolute directory |
| O365 credentials (`O365_AUTH_ID`, `O365_AUTH_SECRET`, `TENANT_ID`) | the live checkpoint scan only | not checked (secrets must not be printed) | read-only, tenant-wide | tests use `graph_factory` fakes |
| PostgreSQL | **not used by this phase** | n/a | — | — |

**Missing dependencies with no fallback:** none for the offline work. **Missing with fallback:** none.

## Validation Architecture

### Test Framework

| Property | Value |
|----------|-------|
| Framework | `unittest` (stdlib), Python 3.14.7 |
| Config file | none |
| Quick run command | `nix develop path:. -c python -m unittest tests.test_operator_zip tests.test_operator_zip_differential tests.test_operator_zip_cli` |
| Full suite command | do **not** run the whole suite blindly: live modules may reach the real database when their environment is present. Run the explicit offline modules: `nix develop path:. -c python -m unittest tests.test_operator_zip tests.test_operator_zip_differential tests.test_operator_zip_cli tests.test_provenance tests.test_download tests.test_evidence tests.test_inventory tests.test_inventory_config tests.test_run_baseline tests.test_repository_policy tests.test_manifest` |

### Phase Requirements → Test Map

| Req ID | Behavior | Test Type | Automated Command | File Exists? |
|--------|----------|-----------|-------------------|-------------|
| ZIP-01 | `--order`+`--file` ingests; `--order` != filename ID refused; source never deleted; exit 1 on refusal | CLI contract with `graph_factory` fake (pattern: `tests/test_run_baseline.py` `_FakeGraph`) | `python -m unittest tests.test_operator_zip_cli` | Wave 0 |
| ZIP-02 | drop folder: only exact regular files; symlink/odd names ignored with reason; one scan per run; exit 0 with refusals; verified-move deletes only after sidecar; kept on every failure | library + CLI | `python -m unittest tests.test_operator_zip tests.test_operator_zip_cli` | Wave 0 |
| ZIP-03 | decision matrix status x notes x filename x existing artifact; independent oracle; mutants disagree | differential | `python -m unittest tests.test_operator_zip_differential` | Wave 0 |
| ZIP-04 | sidecar `source`/`supplied_at`, legacy 4-key reads `email_download`, strict rejects; accepted zip then passes `verify_artifact`+`extract_artifact`+`discover_layers` (offline OpenFileGDB fixture) and `discover_order` on a scratch config | unit + offline end-to-end | `python -m unittest tests.test_provenance tests.test_operator_zip` | partly (test_provenance exists) |
| (vocab) | 23 stages / 77 reasons, expected dict, hints | unit | `python -m unittest tests.test_evidence` | yes (update) |
| (config) | `[operator_zips]` tolerated by all v0.1 loaders; drop_dir validation incl. artifacts overlap | unit | `python -m unittest tests.test_inventory_config tests.test_operator_zip` | yes (extend) |

### Differential-oracle design (D-148)

- Oracle in `tests/test_operator_zip_differential.py`, **independent** of `vicmap_acquire.operator_zip`: it imports only the data types (`OrderInventory`, `MessageNote`, `MessageRef`, `OrderStatus`/`InventoryNote` *values* as strings) to build inputs, and encodes the spec as a literal truth table over **string values**. Filename checking by character-range loops (no `re`, no `isalnum`). Enforce with an `ast` `ImportIndependenceTest` exactly as `tests/test_expiry_differential.py:424` does.
- Inputs: every status (4) plus absent row; every subset of the 8 note values placed in `anomalies` and in `notes`, on the selected / newer / older message; `link_expires_at` None and set; `fallback_used`; filenames from an adversarial pool (exact, lowercase, trailing space, trailing `\n`, `(1)` suffix, `.ZIP`, 5/7-character IDs, fullwidth digits, `Order_` prefix variants, empty); `--order` None/equal/different/lowercase; existing artifact none / zip only / sidecar only / both.
- Accounting: **leak** (implementation accepts what the oracle refuses, or a different reason) must be 0; **strand** (implementation refuses what the oracle accepts) held to a recorded baseline of 0.
- Mutants that must make the suite red (prove it can fail; verify the number, do not quote an executor's): drop `link_expiry_unparseable` from the blocking behaviour; add `candidate_ambiguous` to the allowlist; allow `newer_unauthenticated_message`; treat `downloadable` as eligible; accept `expired` with `selected_message is None`; ignore `--order` equality; `re.match` instead of `fullmatch`; `str.isalnum`/`upper()` filename check; case-insensitive filename compare; lowercase `.ZIP`; skip the existing-artifact archive flag; allow an unknown status. Also mutants for the I/O function: delete source before the sidecar; skip the copy verification; follow symlinks; `drop_dir == artifacts_dir` unchecked.
- At least a handful of cases go end to end through the **real** `run_inventory` with a fake graph (so `OrderInventory` rows come from real classification, not hand-built), asserting the same decision.

### Sampling Rate
- **Per task commit:** the quick run command above.
- **Per wave merge:** the explicit offline list above.
- **Phase gate:** the explicit offline list green, plus the D-147 live checkpoint record, before `/gsd-verify-work`.

### Wave 0 Gaps
- [ ] `tests/test_operator_zip.py` — library I/O ordering, crash windows (inject failures after each commit point), symlink/regular-file, archive-existing, drop-folder semantics, offline OpenFileGDB end to end
- [ ] `tests/test_operator_zip_differential.py` — oracle + mutants + import-independence
- [ ] `tests/test_operator_zip_cli.py` — CLI contract, fake graph, exit codes, single event/failure line, no path/filename/URL in any output
- [ ] Update `tests/test_evidence.py` (three totals, expected dict, reachability), `tests/test_inventory_config.py` (new section regression), `tests/test_provenance.py` (new shapes), `tests/test_run_baseline.py` (scan extraction keeps its tripwires)
- [ ] Framework install: none

## Security Domain

`security_enforcement` is absent from `.planning/config.json`, so it is treated as enabled.

### Applicable ASVS Categories

| ASVS Category | Applies | Standard Control |
|---------------|---------|-----------------|
| V2 Authentication | no (no new auth); reuses the existing read-only Graph credential, which is tenant-wide | existing `GraphMailbox`; never claim mailbox scope |
| V3 Session Management | no | — |
| V4 Access Control | yes | `drop_dir` must not overlap `artifacts/`; sources under `artifacts/` refused; nothing deleted from `artifacts/` |
| V5 Input Validation | yes | exact `fullmatch` filename; `--order` shape check before it reaches `SafeFailure`; `lstat`/`O_NOFOLLOW` regular-file check; closed vocabulary only in output |
| V6 Cryptography | yes | `hashlib.sha256` only (never hand-rolled); hash is integrity, not authenticity |
| V8 Data Protection | yes | no paths/filenames in sidecar or events (D-144); `0600` temp via `mkstemp` |
| V12 Files and Resources | yes | symlink rejection, TOCTOU-safe single-open copy, ceilings preflight, extraction guards unchanged |

### Known Threat Patterns for stdlib file ingestion gated on mailbox evidence

| Pattern | STRIDE | Standard Mitigation |
|---------|--------|---------------------|
| Operator supplies a zip whose content is not the order's data | Spoofing/Tampering | evidence proves the order existed and the operator vouches for content; SHA-256 + `source`/`supplied_at` make it auditable; staging validation is the content guard (Pitfall 10) |
| Symlink or junction in the drop folder pointing elsewhere | Tampering/Info disclosure | `DirEntry.is_file(follow_symlinks=False)`, `O_NOFOLLOW` on open (measured `ELOOP`) |
| Filename tricks (case, Unicode digits, trailing newline/space) | Tampering | `fullmatch` + ASCII pattern; oracle with adversarial pool |
| `drop_dir == artifacts_dir` causing self-copy then deletion | Denial of service / data loss | policy validation + mutant test (Pitfall 2) |
| Half-written source (Explorer copy in flight) | Tampering/DoS | `(size, mtime_ns)` stability + zip check on the copy; kept on failure |
| Zip bomb / huge central directory | DoS | ceilings preflight on declared sizes; extraction enforces on actual bytes; file-size cap |
| Forged newer ready/issue mail stalling an order | DoS | `newer_unauthenticated_message` blocks (D-141) but must read as "review" (IN-01) |
| Path or filename leaked into logs/events | Info disclosure | closed vocabulary; safe-or-`unrenderable_name`; no directory ever emitted |
| Concurrent runs racing on `artifacts/Order_<ID>.zip` | Tampering | `os.link` `FileExistsError → artifact_write_failed`; exclusive `mkdir` for `superseded-*`; Phase 9 adds the batch lock |

## Sources

### Primary (HIGH confidence)
- `/home/brendon/Development/vicmap-database/vicmap_acquire/download.py` — sidecar read/write, `_publish_artifact`, `ArtifactWriteFailed`, temp-name idiom (read in full)
- `/home/brendon/Development/vicmap-database/run_baseline.py`, `vicmap_acquire/inventory.py`, `vicmap_acquire/expiry.py`, `vicmap_acquire/report.py` (lines 1-200), `vicmap_acquire/config.py` (read in full) — classification, notes, config contract
- `/home/brendon/Development/vicmap-database/discover_order.py`, `read_mailbox.py` (lines 1-80, 330-560, 574-640), `vicmap_acquire/extraction.py` (read in full), `vicmap_acquire/evidence.py` (lines 1-700, 960-1192), `vicmap_acquire/audit.py:58-66`, `vicmap_acquire/subjects.py`
- Tests read for pinned contracts: `tests/test_evidence.py` (totals and expected dict), `tests/test_inventory_config.py`, `tests/test_provenance.py`, `tests/test_run_baseline.py`, `tests/test_expiry_differential.py`, `tests/test_repository_policy.py`
- `.planning/phases/08-operator-supplied-zip-ingestion/08-CONTEXT.md`, `.planning/STATE.md` (IN-01 blocker), `.planning/ROADMAP.md`, `.planning/REQUIREMENTS.md`
- Local measurements this session: enumeration of `_classify_order`, filesystem probes on ext4 and `/mnt/c` DrvFs, scratch-config `discover_order.py` run, config/sidecar blocker probes, local inventory summary (counts only)

### Secondary (MEDIUM confidence)
- none (the Python docs fetch for `os.scandir`/`os.rename` returned only truncated segments; filesystem behaviour is therefore cited from the probe, not the docs)

### Tertiary (LOW confidence)
- Windows sharing-lock, OneDrive placeholder and truncated-zip-in-flight behaviours (A3, A4): not measured

## Metadata

**Confidence breakdown:**
- Standard stack: HIGH — stdlib only; all reused modules read in full
- Architecture: HIGH — commit-point idiom copied from `download.py`; ordering analysed per crash window
- Pitfalls: HIGH for config/sidecar/vocabulary blockers (measured); MEDIUM for Windows-side locking (unmeasured)
- Block rule (D-141): HIGH on what notes can occur (enumerated); the allowlist choice is a recommendation needing operator confirmation (Open Question 2)

**Research date:** 2026-11-10
**Valid until:** 2026-12-10 (stable in-repo code; revisit if Phase 9 changes the scan API or `inventory.py` gains a new `InventoryNote`)
