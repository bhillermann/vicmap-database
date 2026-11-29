# Phase 8: Operator-Supplied Zip Ingestion - Context

**Gathered:** 2026-11-10
**Status:** Ready for planning

<domain>
## Phase Boundary

Some orders' download links have expired. This phase lets the operator hand over a zip for such an order. The zip is accepted only when the inbox holds trusted evidence for that order: a trusted, authenticated ready notification, and a filename whose order ID matches. An accepted zip becomes an ordinary artifact in `artifacts/Order_<ID>.zip` with operator-supplied provenance and its SHA-256. From there it passes through the same extraction, discovery, staging and publication guards as an email-downloaded artifact.

There are two ways in:
- a CLI argument naming one order and one file (ZIP-01);
- a configured drop folder (ZIP-02), whose processing Phase 9's batch reuses.

Out of scope for this phase:
- **Database audit rows:** Phase 9 writes them.
- **Staging and publishing non-OK0VUZ orders:** these happen in Phase 9's batch. The v0.1 CLIs act on exactly one configured order (D-99).

</domain>

<decisions>
## Implementation Decisions

### Supplying a zip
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

### When a zip is accepted (ZIP-03)
- **D-139:** Evidence comes from a **fresh read-only inbox scan at ingest time**, using the same inventory classification as `run_baseline.py --inventory-only` (`run_inventory_only` and its building blocks). The O365 credential is read-only but tenant-wide. The report file on disk is never trusted as evidence, because it is an unauthenticated local file.
- **D-140:** Only orders the scan classifies as **`expired`** are eligible. The other statuses are refused, each with its own closed-vocabulary reason:
  - `downloadable` (its email link still works, so use `read_mailbox`);
  - `no_ready_notification`;
  - `order_issue`;
  - an order absent from the inbox.
- **D-141:** An expired order is refused if its selected ready notification carries an **anomaly note**. Examples:
  - `order_id_mismatch` (like SFVT7C, D-109);
  - an ambiguous or unusable link (`candidate_ambiguous` and similar);
  - `newer_unauthenticated_message` (Phase 6 WR-02 "needs review").

  The planner fixes the exact blocking set from `InventoryNote`, failing closed for any note not explicitly allowed.
- **D-142:** At ingest:
  - the filename's order ID must match exactly; with `--file`, `--order` must equal the filename's ID;
  - the file must open as a zip;
  - its total size must be within the shipped `[extraction]` ceilings.

  Contents are checked later by the existing extraction and discovery guards. There is no `.gdb` requirement at ingest.

### Provenance and records (ZIP-04)
- **D-143:** The provenance sidecar gains a **`source`** field, `operator_zip` or `email_download`. Legacy four-key sidecars still read as `email_download`, so existing artifacts and the v0.1 CLIs keep working. For an operator zip, `message_fingerprint` is the **trusted ready notification that evidences the order** (D-139).
- **D-144:** The sidecar also records **`supplied_at`** (UTC). It records **no local paths or original filenames** (the project's no-paths-in-output rule).
- **D-145:** **Phase 8 writes no database rows.** Phase 9's batch records artifacts in `vicmap_audit.artifacts`, whose `origin` column already accepts `'operator_zip'` (v2 DDL).
- **D-146:** Output:
  - one closed-vocabulary success event per accepted zip, and one `SafeFailure` line, with its reason code, per refused zip;
  - `--file` exits 1 if refused;
  - `--drop-folder` exits 0 when the run itself succeeded even if some files were refused or ignored, like the inventory (D-103);
  - non-zero is reserved for run failures (config, auth, Graph, filesystem).

### Proof
- **D-147:** Live proof happens at a **blocking checkpoint**. The operator supplies one real **expired** order's zip, one of the nine 2026-08-19 orders they downloaded before expiry (D-109). The operator picks the order and the zip's location. The executor ingests it with `--file` and through the drop folder, then runs **discovery only** through a scratch config naming that order. That writes `runs/` and touches no database. Staging and publishing non-OK0VUZ orders wait for Phase 9.
- **D-148:** The accept/refuse decision (status × notes × filename × existing artifact) is tested against an **independent differential oracle** (project rule), with mutants that must disagree.

### Research-time resolutions (orchestrator defaults, 2026-11-10)
- **D-149 (refines D-141, measured):** The research ran 5,488 synthetic orders through the real `_classify_order`. Most anomaly notes attach to *other* messages, not the selected ready notification, so a selected-message-only rule would let them through. The block is therefore **order-level**: accept only when the order has a `selected_message`, has **no anomalies**, and every note is in the allowlist `{earlier_order_issue}`. Any other note, anomaly or future status refuses. Live inventory: 9 expired orders (all 2026-08-19), all with zero notes and anomalies, so all 9 remain eligible. This keeps the operator's intent in D-141.
- **D-150 (keeps D-141):** `newer_unauthenticated_message` refuses, with its own reason and a "review the newer message" hint. STATE IN-01 (treat it as "needs review", not a permanent refusal) is honoured by the hint wording. The operator can act on it.
- **D-151 (D-142 meaning):** "Within the `[extraction]` ceilings" means the zip's declared central-directory totals (member count, per-member and total uncompressed bytes, compression ratio) against the shipped `[extraction]` ceilings, plus the archive's own byte size against `[download] max_bytes`. Contents are still checked again by the extraction guard during discovery.
- **D-152:** The tracked `vicmap.toml` ships **no** invented `drop_dir`. `[operator_zips]` is optional. `--drop-folder` without a configured `drop_dir` refuses with a config reason. `drop_dir` must be absolute and must not equal, contain or sit inside the artifact directory, the run root or the repository's report directory; a mutant test proves the refusal. All four existing config loaders must tolerate the new section.
- **D-153:** New email downloads keep writing the unchanged 4-key sidecar. Only operator zips write `source` and `supplied_at`. The reader treats a missing `source` as `email_download`. `ArtifactProvenance` gains defaulted fields only, because existing callers construct it positionally.

### Claude's Discretion
- The exact module split (e.g. `vicmap_acquire/operator_zip.py` as the library, with `ingest_zip.py` as a thin CLI), the reason-code names and stages within `evidence.py`'s closed-vocabulary conventions, and the `[operator_zips]` key names and validation.
- Whether one inbox scan is shared across all drop-folder files in a run (expected: one scan per run).
- How the copy is made atomic (same-directory temp file plus `os.link`/rename, as `download.py` already does).

</decisions>

<code_context>
## Existing Code Insights

### Reusable Assets
- `vicmap_acquire/download.py`:
  - `write_provenance_sidecar`, `read_provenance_sidecar`, `_PROVENANCE_KEYS` (to be extended per D-143);
  - `PROVENANCE_SIDECAR_SUFFIX`;
  - the atomic temp-file and `os.link` artifact publish with `FileExistsError` → `artifact_write_failed` (lines ~224-305).
- `run_baseline.py` `run_inventory_only`, plus `vicmap_acquire/inventory.py`: `OrderStatus` (downloadable / expired / no_ready_notification / order_issue) and `InventoryNote`. These are the evidence source (D-139).
- `vicmap_acquire/config.py`: the shared config contract. It has the containment and validation patterns used for `report_dir` (the drop folder is an absolute path instead, D-135).
- `vicmap_acquire/extraction.py` `ExtractionPolicy` and the `[extraction]` ceilings in `vicmap.toml`.
- `vicmap_acquire/evidence.py`: the closed `Stage`/`ReasonCode` vocabulary, `SuccessEvent`/`SafeFailure` (currently 66 reasons).
- `vicmap_acquire/audit.py` `record_artifact(origin=...)` is ready for Phase 9 (D-145).

### Established Patterns
- CLIs follow these conventions:
  - argparse with `--config vicmap.toml`;
  - secrets from the environment only;
  - typed failure → `SafeFailure` → exit 1;
  - one success event per outcome.
- `discover_order.py`, `stage_order.py` and `publish_order.py` require `allowed_order_ids` to name exactly one order. A scratch config is the supported way to point them at another order without code changes (D-99, D-147).
- Live tests skip, never fail, without their environment. The test DSN is the real database. Phase 8 needs no database.
- Differential-oracle discipline for classification logic (D-148).

### Integration Points
- Phase 9's batch calls the drop-folder function for flagged (expired) orders, and records `vicmap_audit.artifacts` rows with `origin='operator_zip'`.
- `discover_order.run_discovery` consumes `artifacts/Order_<ID>.zip` plus its sidecar (it passes `expected_sha256`, `byte_count` and `message_fingerprint` through unchanged).

</code_context>

<specifics>
## Specific Ideas

- The operator keeps the zips elsewhere. The drop folder is a hand-off point, not storage, so successful files are removed (D-136).
- The drop folder is likely a Windows folder reached through `/mnt/c/...` (WSL).
- Candidate test orders: the nine 2026-08-19 one-off orders (infrequently updated datasets), downloaded before expiry.

</specifics>

<deferred>
## Deferred Ideas

- Database audit rows for operator zips: Phase 9 (D-145).
- Staging and publishing non-OK0VUZ orders end to end: Phase 9's batch.
- Operator-resolved orders (backlog 999.3) and Safe Links unwrapping (backlog 999.4) are unchanged.

</deferred>
