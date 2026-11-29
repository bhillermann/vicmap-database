# Phase 8: Operator-Supplied Zip Ingestion - Pattern Map

**Mapped:** 2026-11-10
**Files analyzed:** 13 (4 new source, 5 modified source, 4 new tests plus updated tests)
**Analogs found:** 13 / 13

All analog paths below were checked as git-tracked source (none is a gitignored mirror).

## File Classification

| New/Modified File | Role | Data Flow | Closest Analog | Match |
|---|---|---|---|---|
| `ingest_zip.py` (new) | CLI | request-response / file-I/O | `run_baseline.py` (`main`) + `discover_order.py` (`main`) | exact |
| `vicmap_acquire/operator_zip.py` (new) | service (pure `decide` + I/O) | file-I/O, batch | `vicmap_acquire/download.py` (`_publish_artifact`, `write_provenance_sidecar`); `expiry.py` for pure decision | role-match |
| `vicmap_acquire/download.py` (mod) | service | file-I/O | itself (sidecar writer/reader, lines 36, 247-365) | exact |
| `vicmap_acquire/config.py` (mod) | config | transform | `load_inventory_config` / `validate_inventory_policy` (lines 306, 467-530) | exact |
| `vicmap_acquire/evidence.py` (mod) | model (closed vocabulary) | event | `_FAILURE_POLICY` (line 175) and `SuccessEvent.inventory_report_written` (line 965) | exact |
| `run_baseline.py` (mod) | CLI/service | request-response | itself, `run_inventory_only` (lines 64-108) | exact |
| `vicmap.toml` (mod, optional section only) | config | n/a | existing `[inventory]` section | exact |
| `tests/test_operator_zip.py` (new) | test | file-I/O | `tests/test_provenance.py`, `tests/test_run_baseline.py` | role-match |
| `tests/test_operator_zip_differential.py` (new) | test | differential oracle | `tests/test_expiry_differential.py` | exact |
| `tests/test_operator_zip_cli.py` (new) | test | CLI, fake graph via `graph_factory` | `tests/test_run_baseline.py` | exact |
| `tests/test_evidence.py`, `test_inventory_config.py`, `test_provenance.py`, `test_run_baseline.py` (mod) | test | pinned contracts | themselves | exact |

## Pattern Assignments

### `ingest_zip.py` (CLI, request-response)

**Analog:** `run_baseline.py` lines 100-185 (argparse, `--config`, injectable `graph_factory`/`clock`/`environ`, one-failure-per-run rendering). Also `discover_order.py` lines 240-325 for the typed-exception to SafeFailure map and `order_id` tracking.

**Main shape to copy** (run_baseline.py 101-125, 160-185):
```python
def _render_failure_safely(event: SafeFailure) -> None:
    # A rendering fault (broken pipe, closed stderr) must never escape main.
    try:
        render_failure(event)
    except (KeyboardInterrupt, SystemExit):
        raise
    except Exception:
        pass

def main(argv=None, *, graph_factory=GraphMailbox, clock=_utc_now, environ=None) -> int:
    parser = argparse.ArgumentParser(description=...)
    parser.add_argument("--config", type=Path, default=Path("vicmap.toml"))
    ...
    try:
        config = load_inventory_config(args.config)
        ...
    except AcquisitionFailure as error:
        _render_failure_safely(error.failure); return 1
    except GraphFailure as error:
        # D-102: graph_auth_failed, mailbox_access_failed or graph_scan_failed.
        _render_failure_safely(AcquisitionFailure(error.code).failure); return 1
    except (KeyboardInterrupt, SystemExit):
        raise
    except Exception:
        _render_failure_safely(SafeFailure(ReasonCode.INTERNAL_FAILURE)); return 1
    return 0
```
**Order-ID tracking** (discover_order.py 253-255): hold `order_id = None` before the try, set only after the ID passes the shape check; `SafeFailure(reason, order_id=order_id)`. A bad `--order` yields a failure with no `order_id`.

**Exit policy (D-146):** `--file` refusal returns 1. `--drop-folder` returns 0 when the run itself succeeded (refused or ignored files still reported). Non-zero only for config, auth, Graph or filesystem run failures.

**Mutual exclusion:** `--file` requires `--order`; `--file` and `--drop-folder` are mutually exclusive (argparse group).

**Imports to use:** `import run_baseline` (for `scan_inventory`), `vicmap_acquire.config` loaders, `vicmap_acquire.evidence` (`ReasonCode`, `SafeFailure`, `SuccessEvent`, `render_failure`, `render_success`). `ingest_zip.py` is NOT in `tests/test_run_baseline.py::_INVENTORY_PATHS`, so importing `download` is allowed.

---

### `vicmap_acquire/operator_zip.py` (service, file-I/O; pure `decide` + I/O function)

**Analogs:**
- Atomic publish: `vicmap_acquire/download.py` `_publish_artifact` (lines 224-244)
- Temp file + sidecar idiom: `write_provenance_sidecar` (lines 258-305)
- Pure decision shape (fuzzable): `vicmap_acquire/expiry.py` (`estimated_link_expiry`, `link_is_downloadable`)

**Commit-point idiom** (download.py 224-244):
```python
os.link(temp_path, final_path)          # FileExistsError propagates -> caller maps to ArtifactWriteFailed
_fsync_directory(final_path.parent)
try:
    temp_path.unlink()
except OSError:
    return False                         # temp_cleanup_deferred; NOT a failure
return True
```

**Temp file creation** (download.py 283-300); reuse the exact prefix so the existing gitignore rule `**/.vicmap-download-*.part` covers it:
```python
descriptor, raw_temp_path = tempfile.mkstemp(
    prefix=".vicmap-download-", suffix=".part", dir=output_dir
)
...
except FileExistsError:
    raise ArtifactWriteFailed() from None
except OSError:
    raise ArtifactWriteFailed() from None
finally:
    try:
        temp_path.unlink()
    except OSError:
        pass
```

**Decision core** (RESEARCH.md "Fail-closed blocking rule", D-149): `decide(row, *, filename_order_id, requested_order_id, existing_artifact)` is pure, no filesystem, no Graph, no clock. Allowlist `{InventoryNote.EARLIER_ORDER_ISSUE}`; refuse on any anomaly, any other note, `selected_message is None`, or any status other than `EXPIRED`. Fail closed for unknown future statuses.

**Order-ID regex** (single source of truth, D-105): `re.fullmatch(rf"Order_({_ORDER_ID_PATTERN})\.zip", name)` with `subjects._ORDER_ID_PATTERN` (`[A-Z0-9]{6}`). Do not use `isalnum`, `match`, `$`, or `\Z`.

**Fingerprint** (use the same call as `read_mailbox.run_acquisition`): `evidence.fingerprint(selected.graph_message_id, config.fingerprint_hex_chars)`.

**Ordering (Pattern 3):** copy+hash to same-dir temp, verify (re-hash copy, source `(st_size, st_mtime_ns)` unchanged, `zipfile` re-check on the copy), archive existing pair into `artifacts/superseded-<UTC>/` (`mkdir(exist_ok=False)`, microsecond name from `report.report_directory_name` format `%Y%m%dT%H%M%S%fZ`, `os.rename` only into it), `os.link` temp to `Order_<ID>.zip`, sidecar, then unlink the dropped file only for a drop-folder source. Drop-file delete failure is not an ingest failure (event field `drop_file_removed: false`, precedent `DownloadResult.temp_cleanup_deferred`).

**Drop-folder enumeration:** `os.scandir` with `entry.is_file(follow_symlinks=False)`. Never `Path.is_file()` or `exists()` on constructed names (DrvFs symlink and case-insensitivity, measured in RESEARCH M4). Source open: `os.open(path, O_RDONLY | O_NOFOLLOW)` then `fstat` and `S_ISREG`.

**Library signature for Phase 9 reuse:** takes an already-computed `InventoryResult` (one scan per run), not a Graph.

**Output safety:** never emit filenames, paths or the drop directory. Ignored-file reasons are closed (`name_not_exact`, `not_a_regular_file`); a name is shown only if it passes a strict safe-scalar regex, else the literal `unrenderable_name` (precedent `report._render_sender` / `UNRENDERABLE_SENDER`).

---

### `vicmap_acquire/download.py` (modify: sidecar `source` / `supplied_at`)

**Analog:** itself. Current contract (lines 36, 247-365): exact 4-key set, `ProvenanceUnavailable` on any other key set.

**Existing key pin to extend** (line 36):
```python
_PROVENANCE_KEYS = frozenset({"order_id", "message_fingerprint", "sha256", "byte_count"})
```

**Writer:** add keyword-only `source` / `supplied_at` parameters. Email-download output stays the unchanged 4 keys, byte-identical (D-153; `tests/test_provenance.py` pins exact bytes). Canonical form stays `json.dumps(payload, sort_keys=True, separators=(",", ":")) + "\n"`.

**Reader:** replace `set(payload) != _PROVENANCE_KEYS` (line 331) with the legacy / operator key-set branches from RESEARCH "Recommended sidecar reader shape"; keep every scalar check (sha256 hex fullmatch, non-bool int `byte_count`, fingerprint 8-64 lowercase hex). `supplied_at` must fullmatch `YYYY-MM-DDTHH:MM:SS.ffffff+00:00` and parse via `datetime.fromisoformat`; `operator_zip` without `supplied_at`, or `email_download` with it, raises `ProvenanceUnavailable`.

**Dataclass:** `ArtifactProvenance` gains DEFAULTED fields only (`source: str = "email_download"`, `supplied_at: str | None = None`). `tests/test_manifest.py:473` constructs it positionally with four args.

---

### `vicmap_acquire/config.py` (modify: `[operator_zips]`)

**Analog:** `load_inventory_config` (lines 467-530) plus `validate_inventory_policy` (line 306): TOML shape work in the loader, semantics delegated to a validate function, same exception tail.

**Section tolerance** (line ~389; this is the Pitfall 1 blocker, currently makes all four v0.1 loaders `config_invalid`):
```python
if set(raw) - {"inventory"} != {"mailbox","download","extraction","discovery","database"}:
    raise AcquisitionFailure("config_invalid")
```
Change to subtract `{"inventory", "operator_zips"}`; update the docstring ("optional sixth section").

**Raw-string path inspection** (lines 489-497; copy for `drop_dir`, but ABSOLUTE and no containment-in-config-root check, D-135):
```python
configured_report_dir = Path(report_dir_value)
# Inspect the raw string: Path.parts silently drops "." components
if configured_report_dir.is_absolute() or any(
    part in {"", ".", ".."} for part in report_dir_value.split("/")
):
    raise AcquisitionFailure("config_invalid")
```
Invert the `is_absolute()` test (require it), reject `is_symlink()`, and in `validate_operator_zip_policy(zip_config, artifacts_dir)` reject `drop_dir` equal to, inside, or containing the artifacts dir, run root, or report dir after `resolve()` (D-152, mutant test required).

**Loader tail** (copy verbatim, lines ~528-530):
```python
except AcquisitionFailure:
    raise
except (OSError, UnicodeError, tomllib.TOMLDecodeError, KeyError, TypeError):
    raise AcquisitionFailure("config_invalid") from None
```
Helpers available: `_strict_string`, `_bounded_integer`, `_string_list`. Make the section optional for `--file`; `--drop-folder` without `drop_dir` refuses with a config reason. The tracked `vicmap.toml` ships no `drop_dir` (D-152).

---

### `vicmap_acquire/evidence.py` (modify: closed vocabulary)

**Analog:** itself. `_FAILURE_POLICY` (line 175) maps `ReasonCode` to `(Stage, hint)`; `SuccessEvent.inventory_report_written` (line 965) is the template for a validated success-event classmethod.

**Reason entry shape** (lines 176-180):
```python
ReasonCode.CONFIG_INVALID: (Stage.CONFIGURATION, "review_non_secret_configuration"),
```
Add `Stage.ZIP_INTAKE = "zip_intake"` and the 11 reasons from RESEARCH (`zip_order_downloadable`, `zip_order_no_ready_notification`, `zip_order_issue`, `zip_order_not_in_inbox`, `zip_order_needs_review`, `zip_filename_invalid`, `zip_order_id_mismatch`, `zip_source_invalid`, `zip_not_a_zip`, `zip_exceeds_ceilings`, `zip_copy_mismatch`). Hints must match `^[a-z0-9_]+$`. For `zip_order_needs_review` the hint must say to review the newer message (D-150).

**Success event shape** (lines 965-990): `@classmethod` returning `cls({...})` with `"event": "operator_zip_ingested"` and validators (`_require_count`, `_require_utc_timestamp`); the `"event"` value must not equal any `Stage` value (comment at evidence.py:95-98). Carry no path, filename, URL or message ID.

**Same-commit pinned tests** (`tests/test_evidence.py`): `22 stages / 66 reasons` at lines ~1832-1833, 1920-1921, 2082-2083; full `expected = {` dict at line 245 compared at 313; `test_every_stage_is_reachable_from_at_least_one_reason`. Update all in the same commit as the vocabulary.

---

### `run_baseline.py` (modify: extract `scan_inventory`)

**Analog:** itself, lines 64-108. Extract the first four steps (validate, clock once, build graph, build `InventoryPolicy`, `run_inventory`) into `scan_inventory(config, environ, *, graph_factory, clock)`; `run_inventory_only` calls it then does `assemble_inventory_report` / `write_inventory_report`. Behaviour must remain identical; `GraphMailbox`, `InventoryPolicy` and `run_inventory` stay bound in `run_baseline`'s namespace so existing monkeypatching works. Add no module from `tests/test_run_baseline.py::_FORBIDDEN_MODULES` (`read_mailbox`, `download`, `staging`, `publish`, `extraction`, `discovery`, `manifest`, `psycopg`, `subprocess`).

---

### `tests/test_operator_zip_differential.py` (test, differential oracle)

**Analog:** `tests/test_expiry_differential.py`.

**Copy:** the module docstring contract (oracle must stay independent of the implementation under test), fixed `SEED`, `CASE_COUNT`, leak/strand accounting (`STRAND_BASELINE = 0`), and the `ImportIndependenceTest` that uses `ast.walk` over `Path(__file__)` and asserts the exact set of names imported from the implementation module (lines 424-445):
```python
tree = ast.parse(source, filename=str(Path(__file__)))
for node in ast.walk(tree):
    if isinstance(node, ast.ImportFrom) and node.module == "vicmap_acquire.expiry":
        for alias in node.names:
            imported_names.add(alias.name)
self.assertEqual(_ALLOWED_EXPIRY_IMPORTS, imported_names, ...)
```
Adapt: allowed import set is `{"decide"}` (plus data classes) from `vicmap_acquire.operator_zip`. The oracle uses no `re` (character-range loops for `Order_[A-Z0-9]{6}.zip`) and its own note allowlist. Leak = implementation accepts when oracle refuses (must be zero). Include mutants (drop the anomaly check, widen the allowlist, case-fold the name, accept `--order` mismatch) that must disagree. Fuzz status x notes x anomalies x filename x existing-artifact; seed the space from the 7^3 x 4 x 4 enumeration measured in RESEARCH M1.

---

### `tests/test_operator_zip_cli.py` (test, CLI)

**Analog:** `tests/test_run_baseline.py` (fake graph through the `graph_factory` argument, `environ` injection, `clock` injection; `main(argv, ...)` called directly, output captured). Live tests skip, never fail, without environment; Phase 8 needs no database.

---

## Shared Patterns

### Atomic same-directory temp then `os.link` commit
**Source:** `vicmap_acquire/download.py` lines 224-244 and 283-305
**Apply to:** the artifact copy and the sidecar write in `operator_zip.py`
`FileExistsError` maps to `ArtifactWriteFailed`; nothing in `artifacts/` is overwritten or deleted (D-137); post-commit cleanup never raises.

### Closed-vocabulary output (redaction boundary)
**Source:** `vicmap_acquire/evidence.py` (`SafeFailure`, `SuccessEvent`, `render_failure`, `render_success`)
**Apply to:** every CLI and library output. Never `print(json.dumps(...))`. No paths, filenames, DSNs, URLs, subjects or message IDs.

### GraphFailure to SafeFailure mapping
**Source:** `run_baseline.py` lines 160-171
**Apply to:** `ingest_zip.py` main.

### Config loader tail and strict scalar helpers
**Source:** `vicmap_acquire/config.py` lines ~528-530; `_strict_string`, `_bounded_integer`
**Apply to:** `load_operator_zip_config`.

### Shipped `[extraction]` ceilings
**Source:** `vicmap_acquire/extraction.py` `ExtractionPolicy`; `discover_order.py` lines 262-268 (builds it from `run_config.max_total_bytes`, `max_member_bytes`, `max_member_count`, `max_compression_ratio`) plus `[download] max_bytes`
**Apply to:** the ingest preflight against the zip central directory (D-151). Contents are re-checked later by the existing extraction guard.

### Downstream consumption
**Source:** `discover_order.py` lines 258-290 reads `read_provenance_sidecar` and passes `expected_sha256`, `expected_byte_count`, `message_fingerprint` unchanged. It hard-codes no order ID; a scratch config with its own `artifacts/` and one `allowed_order_ids` entry is the supported route for the live checkpoint (RESEARCH M5).

## No Analog Found

| File | Role | Data Flow | Reason |
|------|------|-----------|--------|
| (none) | | | Every new file has a role-level analog. Not covered by any existing code: drop-folder `os.scandir` enumeration with symlink rejection, and verified-move (copy, re-hash, delete source). Use RESEARCH.md M4 and Pattern 3 for these. |

## Metadata

**Analog search scope:** repo root CLIs, `vicmap_acquire/`, `tests/`
**Files read:** `download.py` (lines 20-40, 215-370), `run_baseline.py` (55-185), `config.py` (380-530), `evidence.py` (170-200, 960-1000), `discover_order.py` (240-325), `tests/test_expiry_differential.py` (1-60, 424-445)
**Pattern extraction date:** 2026-11-10
**Not read in full:** `08-RESEARCH.md` lines 523-675 (State of the Art onward); the first 522 lines were sufficient for file classification.
