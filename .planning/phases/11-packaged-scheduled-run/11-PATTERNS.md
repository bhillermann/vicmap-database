# Phase 11: Packaged Scheduled Run - Pattern Map

**Mapped:** 2026-12-04
**Files analyzed:** 20 new or modified
**Analogs found:** 19 / 20 (all analog paths are git-tracked source; no mirror paths)

Line numbers are as read on 2026-12-04. Line ranges for files not re-read this session are taken from 11-RESEARCH.md `[VERIFIED]` citations.

## File Classification

| New/Modified File | Role | Data Flow | Closest Analog | Match |
|---|---|---|---|---|
| `run_scheduled.py` | CLI (thin) | request-response + subprocess orchestration | `prune_staging.py` | role-match |
| `prune_artifacts.py` | CLI (thin) | batch / file-I/O, dry-run default, `--yes` | `prune_staging.py` | exact |
| `vicmap_acquire/scheduled.py` | service (pure classifier plus run_cycle) | event-driven (parses child JSONL) | `vicmap_acquire/completion.py` (pure verdicts plus exit code) | role-match |
| `vicmap_acquire/scheduled_state.py` | utility (state files) | file-I/O atomic write | `vicmap_acquire/report.py:317-372` | exact (idiom) |
| `vicmap_acquire/artifact_retention.py` | service (planners and guarded deleters) | file-I/O | `vicmap_acquire/batch_local.py` (`clean_run_directory`, `_real_directory`) plus `staging_prune.py` | role-match |
| `vicmap_acquire/runlock.py` (modify) | utility | file-I/O flock | itself (add `lock_file_name` kwarg) | exact |
| `vicmap_acquire/config.py` (modify) | config | request-response | `load_batch_config` (config.py:691-740) | exact |
| `vicmap_acquire/evidence.py` (modify) | model (closed vocabulary) | transform | `SuccessEvent.completion_check_finished` (evidence.py:1700) | exact |
| `tests/test_evidence.py` (modify) | test | pins | itself (93 / 24 pins at 6 sites, `expected` dict ends ~339) | exact |
| `vicmap.toml` (modify) | config | n/a | existing `[batch]` table | exact |
| `flake.nix` (modify) | config | build | itself (hoist `projDataDir`, `python-o365`, the `withPackages` list) | exact |
| `tests/test_scheduled.py` | test | fake-runner cycle | `tests/test_run_baseline.py` | role-match |
| `tests/test_scheduled_classify_differential.py` | test (oracle plus mutants) | transform | `tests/test_completion_differential.py` | exact |
| `tests/test_artifact_retention_differential.py` | test (oracle) | transform | `tests/test_completion_differential.py` | exact |
| `tests/test_scheduled_state.py` | test | file-I/O | `tests/test_report.py` | role-match |
| `tests/test_run_scheduled.py` | test | CLI | `tests/test_run_baseline.py` | exact |
| `tests/test_artifact_retention.py` | test | file-I/O on tmp tree | `tests/test_batch_local.py` | exact |
| `tests/test_prune_artifacts.py` | test | CLI dry-run / `--yes` | `tests/test_staging_prune.py` | role-match |
| `tests/test_scheduled_config.py` | test | config | `tests/test_inventory_config.py` | exact |
| `tests/test_packaged_smoke.py` (`env -i`) | test | subprocess | `tests/test_runlock.py` (subprocess helpers) | partial |

## Pattern Assignments

### `prune_artifacts.py` (CLI, file-I/O) and `run_scheduled.py` (CLI)

**Analog:** `/home/brendon/Development/vicmap-database/prune_staging.py`

**Imports and helpers** (lines 40-75):
```python
from pathlib import Path

import read_mailbox
from vicmap_acquire import audit, runlock, staging, staging_prune
from vicmap_acquire.evidence import (
    ReasonCode, SafeFailure, SuccessEvent, render_failure, render_success,
)

class _PruneStopped(Exception):
    def __init__(self, failure: SafeFailure) -> None:
        super().__init__(failure.reason.value)
        self.failure = failure

def _render_failure_safely(event: SafeFailure) -> None:
    # A rendering fault (broken pipe, closed stderr) must never escape main.
    try:
        render_failure(event)
    except (KeyboardInterrupt, SystemExit):
        raise
    except Exception:
        pass
```

**Arg parsing** (lines 80-101). Copy the shape, but for the two new CLIs use `required=True` on `--config` (Pitfall 5). `prune_artifacts` has no `--older-than` (the ages come from `[scheduled]`).
```python
parser.add_argument("--config", type=Path, default=Path("vicmap.toml"))   # new CLIs: required=True
parser.add_argument("--yes", action="store_true",
    help="Drop the candidates. Without it nothing is changed.")
```

**Lock**: `prune_staging` takes `runlock.acquire_run_lock(run_root)` (`.batch.lock`), and `prune_artifacts` does the same (D-210). Failures render `batch_lock_held` / `batch_lock_unavailable` to stderr and exit 1. Read prune_staging.py lines 135-258 for the main() ordering (lock, then plan, then per-item events, then a finished event).

**Closed ReasonCode lookup:** `_REASON_BY_CODE = {reason.value: reason for reason in ReasonCode}` (line 58). Reuse it in `scheduled.py` to validate a child's `failure.reason`.

---

### `vicmap_acquire/runlock.py` (modify: `lock_file_name` kwarg)

Current signature (lines 76-90, 32):
```python
LOCK_FILE_NAME = ".batch.lock"
def acquire_run_lock(run_root: Path) -> RunLock:
    ...
        descriptor = os.open(
            run_root / LOCK_FILE_NAME,
            os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC,
            0o600,
        )
```
Change to `acquire_run_lock(run_root, *, lock_file_name=LOCK_FILE_NAME)`. The default must keep behaviour byte-identical. `.scheduled.lock` is taken at the config root, while `.batch.lock` stays at `runs/`. "Probe `.batch.lock`" means acquire then `close()`. `RunLockHeld.code = "batch_lock_held"` is a fixed class attribute, so the orchestrator maps held on either lock to `skipped_lock_held` itself. The module docstring promises stdlib-only imports and no stale cleanup; keep both. `tests/test_runlock.py` has an `ast` check on the source, so extend rather than break it.

---

### `vicmap_acquire/scheduled_state.py` (last-run.json and standing.json, atomic write)

**Analog:** `/home/brendon/Development/vicmap-database/vicmap_acquire/report.py` lines 340-372 (`write_inventory_report`)
```python
if not canonical.isascii():
    raise ValueError("report is not pure ASCII")
...
with tempfile.NamedTemporaryFile(
    mode="w", encoding="utf-8", dir=run_directory,
    prefix=".inventory.", suffix=".json.tmp", delete=False,
) as handle:
    temp_path = Path(handle.name)
    handle.write(canonical + "\n")
    handle.flush()
    os.fsync(handle.fileno())
os.replace(temp_path, report_path)
temp_path = None
_fsync_directory(run_directory)
finally:
    if temp_path is not None:
        try: os.unlink(temp_path)
        except OSError: pass
```
Adaptation: serialise with `sort_keys=True, separators=(",", ":")`; dir is the config root; prefix `.last-run.` / `.standing.`. Add a private `_fsync_directory` copy (convention in `download.py:216`, `manifest.py:182`, `report.py:291`, `publish.py:1968`), not a cross-import. Validate on read with exact key sets and closed codes; a malformed `standing.json` is a hard failure (D-198). A schema pin test goes in `tests/test_scheduled_state.py`.

**Closed-code failure class** to copy: `report.py:45-52`
```python
class InventoryReportWriteFailed(RuntimeError):
    code = "inventory_report_write_failed"
    def __init__(self) -> None:
        super().__init__(self.code)
```

---

### `vicmap_acquire/artifact_retention.py` (service, file-I/O)

**Analog:** `/home/brendon/Development/vicmap-database/vicmap_acquire/batch_local.py` (imports lines 20-30; `clean_run_directory` lines ~263-300)

**Imports**: `os, re, shutil, stat`, `dataclass`, `Path`.

**Symlink-safe, strict-name deletion pattern**:
```python
if not isinstance(order_id, str) or _ORDER_ID.fullmatch(order_id) is None:
    raise CleanupRefused()
if not isinstance(run_timestamp, str) or _RUN_TS.fullmatch(run_timestamp) is None:
    raise CleanupRefused()
root = Path(run_root).resolve()
order_directory = root / order_id
run_directory = order_directory / run_timestamp
if not _real_directory(order_directory) or not _real_directory(run_directory):
    raise CleanupRefused()
```
Names are checked with a regex before any filesystem call. `_real_directory` uses `lstat` plus `S_ISDIR`, never `isdir`. Run directories go to `shutil.rmtree`. Reuse `_ORDER_ID = [A-Za-z0-9]+` and `_RUN_TS = [0-9]{8}T[0-9]{6}Z` (batch_local.py:~50), exposing public aliases rather than redefining.

**Layout (corrects D-214):** the timestamps are the second level, `runs/<ORDER_ID>/<run_ts>/`. Iterate `runs/<ORDER_ID>/<name>` (RESEARCH Pitfall 3). Ignore plain files such as `.batch.lock`.

**Strict timestamp parser** (RESEARCH Code Examples): regex, then `strptime`, then round trip against `report.report_directory_name` (report.py:54-57: `strftime("%Y%m%dT%H%M%S%fZ")`). `strptime` alone is lenient (Pitfall 2). Superseded naming is `superseded-` + `report_directory_name(supplied_at)` (`operator_zip.py:382-384`), holding exactly `Order_<ID>.zip` and `Order_<ID>.provenance.json` (`operator_zip.py:400-401`; `PROVENANCE_SIDECAR_SUFFIX` at `download.py:29`). Delete by unlinking the two named files then `rmdir`, never `rmtree` (RESEARCH anti-pattern). Ignore non-`superseded-` directories such as `artifacts/regression/`.

---

### `vicmap_acquire/config.py` (modify: `[scheduled]` loader)

**Analog:** `load_batch_config`, lines 691-740 (`BatchConfig` at 658). Prerequisite: add `"scheduled"` to `_OPTIONAL_SECTIONS` (line 57: `frozenset({"inventory", "operator_zips", "batch"})`), otherwise `load_config` (line 404) rejects the section for every CLI (Pitfall 1).

Pattern to copy:
```python
load_config(path)                      # shared contract first
try:
    raw = tomllib.loads(path.read_text(encoding="utf-8"))
    section = raw["batch"]
    if not isinstance(section, dict): raise AcquisitionFailure("config_invalid")
    keys = set(section)
    if not REQUIRED <= keys <= REQUIRED | OPTIONAL: raise AcquisitionFailure("config_invalid")
    multiple = _bounded_integer(section["free_space_multiple"], *_FREE_SPACE_MULTIPLE_BOUNDS)
except AcquisitionFailure: raise
except (OSError, UnicodeError, tomllib.TOMLDecodeError, KeyError, TypeError, ValueError):
    raise AcquisitionFailure("config_invalid") from None
```
Use `_bounded_integer` for each of the five keys. `staging_retention_days` is bounded 1..3650 because `prune_staging`'s `--older-than` grammar caps it. Use a frozen `@dataclass ScheduledConfig`. The `[scheduled]` section is required for `run_scheduled`, and the other loaders must still accept a file that contains it. Document the defaults in `vicmap.toml`.

---

### `vicmap_acquire/evidence.py` (modify: `run_finished` and retention events)

**Analog:** `SuccessEvent.completion_check_finished` (evidence.py:1700-1756). Constructor shape:
```python
order_count = _require_count(order_count)
result = _require_closed(result, _COMPLETION_RESULTS, "result")
if complete_count + incomplete_count != order_count:
    raise ValueError("...")
```
New closed `frozenset`s sit next to `_BATCH_ORDER_STATUSES` (line 676) for orchestrator-only vocabulary (outcomes, step names, `skipped_lock_held`, `standing_action_escalated`). Add only 2-3 `ReasonCode` values (retention anomaly, delete failure) to limit pin churn (Pitfall 8). Render with `render_success` (line 1990), which emits `json.dumps(sort_keys=True, separators=(",", ":"))`. Pin edits in `tests/test_evidence.py`: literal `93` reasons and `24` stages at lines 1859/1860, 1947/1948, 2109/2110, 2597/2598, 2878/2879, 3338/3339, plus the `expected` dict ending ~339. Edit all in one task.

---

### `vicmap_acquire/scheduled.py` (pure classifier, injected runner)

**Analog:** `vicmap_acquire/completion.py` (pure verdict functions plus `completion_exit_code` at ~478-492) and its seam style, with `batch_plan.exit_code` (batch_plan.py:428-442, `_FAILURE_STATUSES` at :77).
```python
# completion.py:490-492
if not verdicts or unrecognised_subject > 0: return 1
return 0 if all(v.completion is Completion.COMPLETE for v in verdicts) else 1
```
Use the three pure functions from RESEARCH Pattern 3 (`classify_step`, `advance_standing`, `aggregate`) and the F2 tables as the specification. Seams are `runner`, `clock`, `environ`, matching `runtime_factory` / `graph_factory` injection in the existing CLIs. Production runner is `Popen` plus two reader threads echoing lines verbatim and parsing allowlisted events only (Pattern 2). Child argv is `[sys.executable, <sibling script>, "--config", C, ...]` (Pattern 1 table). SIGTERM handler analog is `batch.py:964-965` (`_raise_terminated` raising `SystemExit(143)`); the orchestrator instead sets a flag and calls `proc.terminate()`.

---

### `flake.nix` (modify)

**Analog:** itself. Lines to hoist out of `devShells.default` into the `let` block:
- `projDataDir` (the `pkgs.runCommand "proj-data-with-icsm-grid"` block with the symlinked ICSM grid)
- `python-o365` (the vendored `buildPythonPackage`)
- the inline `(python3.withPackages (ps: [ python-o365 ps.html5lib ps.pyogrio ps.pyproj ps.psycopg ]))`, replaced by a shared `pythonEnv`. Keep the supply-chain comments with the packages.

The dev shell keeps `git buildOpnix gdal postgresql` and `export PROJ_DATA="${projDataDir}"` in the `shellHook`. `packages.default` is a `stdenvNoCC.mkDerivation` using `pkgs.makeWrapper`, with one wrapper per CLI:
```
makeWrapper ${pythonEnv}/bin/python $out/bin/vicmap-<name> \
  --add-flags $out/lib/vicmap-database/<name>.py \
  --prefix PATH : ${pkgs.lib.makeBinPath [ pkgs.gdal ]} \
  --set PROJ_DATA ${projDataDir}
```
Wrapper names are `vicmap-` plus the script name with `_` replaced by `-` (D-212). Copy `vicmap_acquire/` too, and use `lib.fileset` to select only `*.py` (excludes `tests/`, `artifacts/`). New files must be `git add`-ed before a git-flake build sees them. Do not run `nix develop path:.`.

---

### Differential and oracle tests

**Analog:** `/home/brendon/Development/vicmap-database/tests/test_completion_differential.py` (docstring lines 1-60). The conventions to copy:
- The oracle (`_oracle_*`) must NOT import the module under test, apart from the functions under test and input record types. Enforce with an `ImportIndependenceTest` using `ast`.
- Literal string tables are re-derived from CONTEXT, and outputs are compared by `.value` strings.
- Disagreement accounting is leak (dangerous), strand (fail-closed, bounded baseline), and other (must be zero).
- Every `_run_*` helper takes the callable under test as a parameter so mutants run through the same cases.

Apply it to (1) `classify_step` plus `advance_standing`, (2) retention eligibility plus the strict timestamp parser. Generate malformed names such as `2026112T041025612568Z`, and require explicit mutants (off-by-one on `>` versus `>=` at 14 days, reset-on-failed-observation).

### Other tests

- `tests/test_runlock.py` (lines 1-40): copy the subprocess-holder helper style (a separate `sys.executable` holder, polled release, local helper copies because no test module imports another) for `.scheduled.lock` and the `env -i` smoke test.
- `tests/test_run_baseline.py`: pattern for CLI tests with injected seams and no-leak assertions.
- `tests/test_batch_local.py`: tmp-tree tests with symlinks, mirrored for `artifact_retention`.
- `tests/test_inventory_config.py`: loader tests, mirrored for `[scheduled]`.

## Shared Patterns

### Closed-vocabulary output
**Source:** `vicmap_acquire/evidence.py` (`SafeFailure`, `SuccessEvent`, `render_success`/`render_failure`)
**Apply to:** `run_scheduled.py`, `prune_artifacts.py`, `scheduled.py`. Success events go to stdout and `failure` events to stderr. Never emit secrets, hosts, paths, URLs, senders, subjects or message IDs. Child `database_identity` events carry host and port: echo them as today but never parse them into state.

### Render safety wrapper
**Source:** `prune_staging.py:62-71` (`_render_failure_safely`). Copy into each new CLI.

### Fail-closed typed errors
**Source:** `runlock.py` exceptions carry a `code` and no path text. `report.py:45-52` is the same for write failures.

### Config validation
**Source:** `config.py` `load_batch_config`. Any shape fault yields `config_invalid`.

### Injected seams
`runner`, `clock`, `environ` (plus the existing `runtime_factory` and `graph_factory` idiom in the batch and completion CLIs).

## No Analog Found

| File | Role | Data Flow | Reason |
|---|---|---|---|
| Subprocess runner with live pass-through and SIGTERM forwarding (inside `scheduled.py`) | service | streaming | No module in the repo spawns and supervises child processes; the nearest is `tests/test_runlock.py` (test-only `subprocess`) and `batch.py:964` (receives SIGTERM, does not forward). Use RESEARCH Pattern 2 and Pitfall 6. |
| `packages.default` copy-and-wrap | config | build | `flake.nix` has no `packages` output yet. Use the spiked recipe in RESEARCH F5, not an in-repo analog. |
| `tests/test_packaged_smoke.py` (`env -i` build and run) | test | subprocess | No existing test builds a Nix package. Assert `PROJ_DATA` contains `proj.db` and the ICSM `.tif` and that `ogrinfo --version` runs inside the wrapper; do not use a pyproj transform as the assertion (RESEARCH F5 caveat). |

## Design Hazards the Planner Must Carry

1. `run_baseline` exits 0 for `held_for_review` and for a published order with `batch_cleanup_failed`; `check_baseline` exits 1 for a standing order. Classify from events (RESEARCH F1, F2).
2. D-214's top-level `runs/` timestamp rule is wrong for the real layout; use `runs/<ORDER_ID>/<run_ts>/` (Pitfall 3). Adoption evidence (`runs/<ORDER_ID>/<run_ts>/manifest.json`, read by `adoption.py`) is removed for old runs (RESEARCH Open Question 2).
3. D-213's premise is off: all ten existing CLIs default `--config` to `Path("vicmap.toml")`. Make it `required=True` only on the two new CLIs.
4. Add `"scheduled"` to `_OPTIONAL_SECTIONS` in the same commit that adds the `[scheduled]` section.
5. Only reset a standing clock when an observing step finished and did not list the condition (Pitfall 4).

## Metadata

**Analog search scope:** repo root `*.py`, `vicmap_acquire/`, `tests/`, `flake.nix`. `artifacts/` was not scanned.
**Files read this session:** CONTEXT.md, RESEARCH.md lines 1-445, runlock.py, prune_staging.py (lines 40-135), report.py (excerpts), config.py (655-760), evidence.py (excerpts), flake.nix, test_completion_differential.py (head), test_runlock.py (head), batch_local.py (excerpts). RESEARCH.md lines 446-706 were not read.
**Pattern extraction date:** 2026-12-04
