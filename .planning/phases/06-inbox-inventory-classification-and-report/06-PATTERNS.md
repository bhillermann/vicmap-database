# Phase 6: Inbox Inventory, Classification and Report - Pattern Map

**Mapped:** 2026-09-30
**Files analyzed:** 10 (5 new modules, 1 new CLI, 4 modified files)
**Analogs found:** 10 / 10

## File Classification

| New/Modified File | Role | Data Flow | Closest Analog | Match Quality |
|---|---|---|---|---|
| `vicmap_acquire/subjects.py` (subject classifier, `RecognizedMessage`) | utility / model (pure recognition) | transform | `vicmap_acquire/candidates.py` | exact (same module family, sibling not modification) |
| `vicmap_acquire/expiry.py` (offline SigV4 expiry parser) | utility | transform | `vicmap_acquire/candidates.py` (`_archive_order_id`, URL parsing style) | role-match (pure stdlib URL-parsing function) |
| `vicmap_acquire/inventory.py` (scan orchestration, per-order grouping/classification) | service / orchestration | batch + event-driven | `read_mailbox.py` (`run_acquisition`) + `vicmap_acquire/candidates.py` (`select_candidate`) | role-match (orchestration loop), exact (grouping/tie-break reuse) |
| `vicmap_acquire/report.py` (redacted report assembly + atomic write) | service | file-I/O | `vicmap_acquire/publish.py` (`assemble_summary` / `write_summary`) | exact |
| `vicmap_acquire/evidence.py` (additive `ReasonCode`/`Stage` members) | model / config (closed vocabulary) | transform | `vicmap_acquire/evidence.py` itself (existing enum-extension pattern, e.g. 05.1's resume vocabulary) | exact |
| `run_baseline.py` (new CLI, `--inventory-only`) | controller / route (CLI entry point) | request-response (batch invocation) | `read_mailbox.py` (`main`, `load_config`, `AcquisitionFailure` handling) | role-match (new exit-code contract, D-103/D-104, differs from v0.1's blanket-abort) |
| `read_mailbox.py` `load_config` (widen 5→6 section check) | config loader | CRUD (read) | `read_mailbox.py:775-851` (itself, minimal edit) | exact |
| `vicmap.toml` (`[inventory]` section) | config | — | `vicmap.toml` `[download]`/`[discovery]` sections (flat TOML table shape) | exact |
| `.gitignore` (add `reports/`) | config | — | `.gitignore`'s existing `artifacts/`/`runs/` entries | exact |
| `tests/test_inventory.py`, `tests/test_subject_classifier.py`, `tests/test_expiry.py`, `tests/test_report.py`, `tests/test_run_baseline.py` | test | — | `tests/test_candidates.py`, `tests/test_publish.py`, `tests/test_discovery_config.py` | role-match |

## Pattern Assignments

### `vicmap_acquire/subjects.py` (pure recognition, sibling to `candidates.py`)

**Analog:** `vicmap_acquire/candidates.py`

**Imports pattern** (`candidates.py` lines 1-16):
```python
"""Pure recognition and deterministic selection of trusted mail candidates."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timezone
from email import policy
from email.parser import BytesParser
from typing import Callable, Iterable
from urllib.parse import unquote, urlsplit

import html5lib

from vicmap_acquire.graph import MessageMetadata
from vicmap_acquire.origin import OriginPolicy, verify_authenticated_origin
```
The new classifier module should mirror this exact import shape (stdlib first, `html5lib`, then in-repo `vicmap_acquire.graph`/`vicmap_acquire.origin` — never `candidates.py` itself, to keep the frozen v0.1 `Candidate` contract untouched per D-99).

**Closed-failure class pattern** (`candidates.py` lines 55-77):
```python
class CandidateFailure(RuntimeError):
    """Closed candidate-policy failure containing no source-controlled values."""

    code = "candidate_ambiguous"

    def __init__(self):
        super().__init__(self.code)


class CandidateNone(CandidateFailure):
    code = "candidate_none"


class CandidateAmbiguous(CandidateFailure):
    code = "candidate_ambiguous"


class OrderIdMismatch(CandidateFailure):
    code = "order_id_mismatch"
```
Copy this shape for the new per-message anomaly exception(s) (D-97), e.g. `ReadyMessageAnomaly(CandidateFailure)` with a fixed `code`, and for a new `informational`-routing marker if modeled as an exception rather than a return value.

**Sender-then-subject gate to model the classifier's entry point on** (`candidates.py` lines 265-274, cited verbatim in RESEARCH.md's Code Examples):
```python
sender = metadata.sender.strip()
if sender.casefold() not in {
    item.strip().casefold() for item in candidate_policy.allowed_senders
}:
    return None
subject_order_id = _subject_order_id(
    metadata.subject, candidate_policy.allowed_order_ids
)
if subject_order_id is None:
    return None
# -- MIME is only fetched below this point.
```
The new classifier must preserve this exact ordering (sender check, then subject-template check, both on metadata alone — MIME fetched only after both pass) so D-101 holds structurally. Do **not** reuse `_subject_order_id`'s exact-match-against-a-preknown-ID-list shape (`candidates.py` lines 171-176) — it answers "does this match the one known ID," not "extract any ID and discriminate kind." Build a new regex classifier returning `(kind, order_id) | (None, None)`.

**Existing frozen dataclass to NOT force-fit informational/confirmation/issue kinds into** (`candidates.py` lines 88-94):
```python
@dataclass(frozen=True)
class Candidate:
    order_id: str
    received_datetime_utc: datetime
    graph_message_id: str
    sender: str
    artifact_url: str
```
`artifact_url` is mandatory here. Confirmation/order-issue messages have no link — define a new discriminated type (tagged union or single dataclass with `kind: Literal["ready","confirmation","order_issue"]` and `artifact_url: str | None`) instead of inventing a placeholder URL (RESEARCH.md Pitfall 4).

**Selection-key / tie-break pattern to reuse UNCHANGED** (`candidates.py` lines 96-113, 312-335):
```python
@property
def selection_key(self) -> tuple[datetime, str]:
    try:
        received = self.received_datetime_utc
        if (
            not isinstance(received, datetime)
            or received.tzinfo is None
            or received.utcoffset() is None
            or not isinstance(self.graph_message_id, str)
            or not self.graph_message_id
        ):
            raise CandidateAmbiguous()
        return (received.astimezone(timezone.utc), self.graph_message_id)
    except CandidateFailure:
        raise
    except Exception:
        raise CandidateAmbiguous() from None
```
```python
def select_candidate(candidates: Iterable[Candidate] | None) -> Candidate:
    ...
    by_key: dict[tuple[datetime, str], Candidate] = {}
    for candidate in candidates:
        ...
        key = candidate.selection_key
        ...
    return max(by_key.items(), key=lambda item: item[0])[1]
```
D-94/INV-03 requires the **same** `(received_datetime_utc, graph_message_id)` tie-break key, applied *within each order's group* — never call `select_candidate` inbox-wide (RESEARCH.md Anti-Pattern 1 / Pitfall 1). `inventory.py` should group by `order_id` into a `dict[str, list[RecognizedMessage]]` first, then apply this same max-by-key logic per group.

**MIME link-extraction to reuse UNCHANGED** (`candidates.py` lines 229-244):
```python
def _mime_archive_links(mime_content: bytes) -> list[tuple[str, str]]:
    try:
        if not isinstance(mime_content, bytes):
            raise TypeError
        message = BytesParser(policy=policy.default).parsebytes(mime_content)
        plain = message.get_body(preferencelist=("plain",))
        if plain is not None:
            plain_links = _archive_links(extract_text_urls(plain.get_content()))
            if plain_links:
                return plain_links
        html = message.get_body(preferencelist=("html",))
        if html is None:
            return []
        return _archive_links(_extract_html_urls(html.get_content()))
    except Exception:
        raise CandidateAmbiguous() from None
```
Import and call `candidates._mime_archive_links`/`candidates._archive_order_id` directly for `ready`-kind messages (D-97's 0/2+ link and filename-mismatch anomaly detection is exactly this function's `len(links) != 1` case, lines 294-296, and `_archive_order_id`, lines 179-188). Do not reimplement HTML5 link extraction.

---

### `vicmap_acquire/expiry.py` (offline SigV4 expiry, pure function)

**Analog:** `vicmap_acquire/candidates.py`'s `_archive_order_id` (URL-parsing style) — no closer analog exists since no offline-expiry code exists yet; RESEARCH.md's own worked example is authoritative.

**Pattern to follow** (URL parsing discipline from `candidates.py` lines 179-188, adapted per RESEARCH.md's Pattern 3):
```python
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit, parse_qs

def presigned_expiry(url: str) -> datetime | None:
    query = parse_qs(urlsplit(url).query)
    date_values = query.get("X-Amz-Date")
    expires_values = query.get("X-Amz-Expires")
    if not date_values or not expires_values:
        return None
    try:
        signed_at = datetime.strptime(date_values[0], "%Y%m%dT%H%M%SZ")
        seconds = int(expires_values[0])
        if not (1 <= seconds <= 604800):
            return None
    except (ValueError, IndexError):
        return None
    return signed_at.replace(tzinfo=timezone.utc) + timedelta(seconds=seconds)
```
Mirror `_archive_order_id`'s style: wrap `urlsplit`/parsing exceptions and return `None` rather than raising — the caller applies "fail closed, never `downloadable`" (Claude's Discretion, CONTEXT.md). No I/O, no session — same purity contract as `vicmap_acquire/origin.py` (module docstring lines 1-8: "This module has no I/O ... dependency direction stays leaf-ward").

---

### `vicmap_acquire/inventory.py` (scan orchestration)

**Analog:** `read_mailbox.py`'s `run_acquisition` (orchestration shell) for the per-message loop structure, and `origin.py`'s exception-boundary style for per-message disposition.

**Per-message exception handling to diverge from** (`candidates.py` lines 282-296 — `recognize_candidate` currently lets `OriginUnauthenticated` propagate uncaught):
```python
authenticated_sender = verify_authenticated_origin(
    loaded_mime, sender,
    OriginPolicy(
        allowed_senders=candidate_policy.allowed_senders,
        required_authentication_results=candidate_policy.required_authentication_results,
    ),
)
```
`inventory.py`'s per-message loop MUST wrap this call itself:
```python
try:
    authenticated_sender = verify_authenticated_origin(mime, sender, origin_policy)
except OriginUnauthenticated:
    # D-95: caught HERE, routed to informational section, loop continues.
    record_informational(metadata, reason="authentication_failed")
    continue
```
This is the load-bearing divergence RESEARCH.md's Pattern 2 / Pitfall 3 identifies — do not reuse `recognize_candidate`'s control flow unmodified.

**Graph fetch failure propagation to preserve UNCHANGED** (`graph.py` lines 206-209, 250-253 — `GraphScanFailed`/`GraphFailure` already propagate uncaught out of `iter_message_metadata`/`get_message_mime`):
```python
except GraphFailure:
    raise
except Exception:
    raise GraphScanFailed() from None
```
`inventory.py` must **not** catch `GraphFailure` in its per-message loop — let it propagate to abort the whole run (D-102). Only catch `OriginUnauthenticated` and the new `ReadyMessageAnomaly`-shaped exception locally.

**Cutoff-datetime contract to reuse UNCHANGED** (`graph.py` lines 168-174):
```python
if (
    not isinstance(cutoff_utc, datetime)
    or cutoff_utc.tzinfo is None
    or cutoff_utc.utcoffset() is None
    or cutoff_utc.utcoffset() != timezone.utc.utcoffset(cutoff_utc)
):
    raise GraphScanFailed()
```
Call `graph.iter_message_metadata` with a fixed far-past aware-UTC constant (D-101) — never `None`, never naive. See RESEARCH.md's Code Examples section for the exact `datetime(2000, 1, 1, tzinfo=timezone.utc)` illustrative constant.

---

### `vicmap_acquire/report.py` (redacted report assembly + atomic write)

**Analog:** `vicmap_acquire/publish.py`'s `assemble_summary` (redaction discipline) + `write_summary` (atomic file write)

**Report field discipline — route every field through `evidence._require_*`, never raw values** (pattern established throughout `publish.py`'s `assemble_summary`, and explicitly in `evidence.py` lines 453-514):
```python
def _require_order_id(value: str) -> str:
    if not isinstance(value, str) or _ORDER_ID.fullmatch(value) is None:
        raise ValueError("order_id is not a safe scalar")
    return value

def _require_fingerprint(value: str, expected_length: int = 16) -> str:
    ...

def _require_utc_timestamp(value: datetime) -> str:
    ...
```
Every scalar written into the inventory report (order IDs, fingerprints, timestamps, masked senders) must go through `evidence.py`'s existing `_require_order_id`, `_require_fingerprint`, `_require_utc_timestamp`, `fingerprint()`, `mask_sender()` — never read raw `RecognizedMessage`/`MessageMetadata` fields directly into the report dict (RESEARCH.md Pitfall from PITFALLS.md #11, Anti-Patterns section).

**`fingerprint`/`mask_sender` to reuse UNCHANGED** (`evidence.py` lines 417-438):
```python
def fingerprint(value: str, expected_length: int = 16) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError("fingerprint input must be a non-empty string")
    expected_length = _require_fingerprint_length(expected_length)
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:expected_length]


def mask_sender(sender: str) -> str:
    """Mask only the local part of one syntactically bounded sender address."""
    if not isinstance(sender, str) or sender.count("@") != 1:
        raise ValueError("sender must be one email address")
    local, domain = sender.split("@", 1)
    ...
```
Message-fingerprint and masked-sender fields in the inventory report reuse these two functions directly, matching v0.1's D-17/D-18 conventions (RPT-03).

**Atomic write idiom to reuse UNCHANGED** (`publish.py` lines 1558-1608, `write_summary`):
```python
canonical = json.dumps(
    summary, sort_keys=True, separators=(",", ":"), ensure_ascii=False
)
summary_path = Path(run_directory) / "summary.json"
temp_path: Path | None = None
try:
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=run_directory,
        prefix=".summary.", suffix=".json.tmp", delete=False,
    ) as handle:
        temp_path = Path(handle.name)
        handle.write(canonical + "\n")
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temp_path, summary_path)
    temp_path = None
    _fsync_directory(Path(run_directory))
except Exception:
    if temp_path is not None:
        try:
            os.unlink(temp_path)
        except OSError:
            pass
    raise PublicationSummaryFailed() from None
```
Copy this exact sequence (temp file in same dir → flush → fsync → `os.replace` → directory fsync → best-effort temp cleanup on failure) for `reports/<ts>/inventory.json` (D-100/D-104). A failed write must raise a new closed failure (e.g. `InventoryReportWriteFailed`), mirroring `PublicationSummaryFailed`'s role here — the report is the deliverable, exactly as D-75/`summary.json` established.

**`_fsync_directory` private-copy convention** (`publish.py` lines 1530-1556): the docstring explicitly notes this is "a private per-module copy of `manifest.py`'s own helper of the same name and shape" — `report.py` should add its own private copy too, following this established per-module-copy convention rather than importing across modules.

---

### `vicmap_acquire/evidence.py` (additive `ReasonCode`/`Stage` members)

**Analog:** `evidence.py` itself — existing enum-extension pattern (05.1's resume vocabulary, lines 150-154)

**Stage enum — additive pattern** (lines 67-92):
```python
class Stage(str, Enum):
    CONFIGURATION = "configuration"
    ...
    # D-91: summary assembly and write boundary (05.1).
    PUBLICATION_SUMMARY = "publication_summary"
```
Add a new `INVENTORY` (or similar) stage member with a comment citing this phase's decision IDs, mirroring the `# D-91: ...` comment style exactly.

**ReasonCode enum — additive pattern** (lines 95-154):
```python
class ReasonCode(str, Enum):
    CONFIG_INVALID = "config_invalid"
    ...
    # 05.1 (D-87/D-90/D-91): the resume-path vocabulary extension.
    PUB_GENERATION_SUPERSEDED = "pub_generation_superseded"
    PUB_GENERATION_AMBIGUOUS = "pub_generation_ambiguous"
    DB_AUDIT_READ_FAILED = "db_audit_read_failed"
    PUB_SUMMARY_FAILED = "pub_summary_failed"
```
Add new members for: report-write failure (mirrors `PUB_SUMMARY_FAILED`'s role), D-102 whole-run abort reason(s), and any new closed vocabulary needed for D-95 auth-failed / D-97 anomaly reason codes carried in the report (these can reuse `ORIGIN_UNAUTHENTICATED` / `CANDIDATE_AMBIGUOUS` / `ORDER_ID_MISMATCH` where the underlying condition is identical — do not invent duplicate codes for the same condition).

**`_FAILURE_POLICY` mapping — every new `ReasonCode` needs a `(Stage, remediation_hint)` entry** (lines 157-160 onward): each new code added to the enum must also get an entry here (`remediation_hint` looks up this table and raises `KeyError`-equivalent if missing — verify by reading `evidence.py:447-450`).

---

### `run_baseline.py` (new CLI, `--inventory-only`)

**Analog:** `read_mailbox.py`'s `main()` (lines 974-1021) for argument-parsing/event-rendering shape, but with an inverted exit-code contract (D-103/D-104).

**Argument parsing / event rendering shape to model structure on** (`read_mailbox.py` lines 974-1003):
```python
def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Acquire one trusted Vicmap artifact")
    parser.add_argument("--config", type=Path, default=Path("vicmap.toml"))
    parser.add_argument("--provenance-only", action="store_true", help=(...))
    args = parser.parse_args(argv)

    def render_event(event: object) -> None:
        try:
            if isinstance(event, SuccessEvent):
                render_success(event)
            elif isinstance(event, ProgressEvent):
                render_progress(event)
            elif isinstance(event, SafeFailure):
                render_failure(event)
            else:
                render_failure(SafeFailure(ReasonCode.INTERNAL_FAILURE))
        except (KeyboardInterrupt, SystemExit):
            raise
        except Exception:
            pass
```
Reuse this `render_event` shape verbatim (it is already closed-vocabulary safe). Add `--inventory-only` as the flag (D-98); without it, `run_baseline.py` must render a "not yet implemented" `SafeFailure` and return non-zero — it must NOT silently run inventory.

**Exit-code contract to DIVERT from** (`read_mailbox.py` lines 1005-1020 — blanket "any `AcquisitionFailure` → return 1"):
```python
try:
    config = load_config(args.config)
    if args.provenance_only:
        run_provenance(config, os.environ, event_sink=render_event)
    else:
        run_acquisition(config, os.environ, event_sink=render_event)
except AcquisitionFailure as error:
    if not error.reported:
        ...
    return 1
return 0
```
`run_baseline.py`'s own `main()` must implement D-103/D-104's **narrower** failure surface: only Graph/MIME-fetch failures (`GraphFailure`), config-load failures, and report-write failures return non-zero. Every other completed scan (including 34/34 orders needing operator action) returns 0. This is a deliberate structural divergence from the copy-pasted `main()` shell (RESEARCH.md Pitfall 6) — do not reuse `read_mailbox.main`'s try/except shape unmodified.

---

### `read_mailbox.py` `load_config` (widen 5→6 section check)

**Analog:** itself, minimal targeted edit

**Exact line to change** (`read_mailbox.py` line 790):
```python
if set(raw) != {"mailbox", "download", "extraction", "discovery", "database"}:
    raise AcquisitionFailure("config_invalid")
```
→ widen the literal set to `{"mailbox", "download", "extraction", "discovery", "database", "inventory"}`. This is the single-line, four-CLI-blast-radius change RESEARCH.md's Pitfall 2 documents in detail (`load_config` is called transitively by `load_discovery_config` and `load_database_config`, so all four v0.1 CLIs break without this edit once `[inventory]` is added to `vicmap.toml`). Add a regression test proving the four v0.1 CLIs' config loaders still succeed against the six-section file (D-99 "must not change").

---

### `vicmap.toml` (`[inventory]` section)

**Analog:** the existing `[discovery]` section (flat table, few scalar keys, same TOML style)

**Section shape to model on** (`vicmap.toml` lines 28-30):
```toml
[discovery]
supported_formats = ["OpenFileGDB"]
ogrinfo_timeout_seconds = 60
```
Add:
```toml
[inventory]
expiry_margin_seconds = 3600
report_dir = "reports"
```
(exact key names/defaults are Claude's Discretion per CONTEXT.md — `report_dir` should follow the same relative-path-under-config-root validation pattern `load_config` already applies to `download.output_dir` (lines 809-818) and `load_discovery_config` applies to `extraction.run_dir` (lines 876-885): reject absolute paths and `.`/`..` path components, resolve against `config_root`, and require `config_root` to be an ancestor.

---

### `.gitignore` (add `reports/`)

**Analog:** existing `artifacts/`/`runs/` entries (`.gitignore` lines 24-25)

```
artifacts/
runs/
```
Add `reports/` alongside these two, under the same "Private partial downloads and finalized acquisition output" comment block (line 22) or a new comment noting D-100's "report directory must be gitignored, like `artifacts/`/`runs/`."

---

### Test files

**Analog:** `tests/test_candidates.py` (unit structure for pure recognition), `tests/test_discovery_config.py`/`tests/test_publish.py` (config-loader and report/summary assembly test structure)

Follow the existing `unittest`-based structure (`python -m unittest discover -s tests -p 'test_*.py'`, no separate test config file, per `.planning/codebase/TESTING.md`). RESEARCH.md's Wave 0 Gaps table lists the exact five new test files needed (`test_subject_classifier.py`, `test_expiry.py`, `test_inventory.py`, `test_report.py`, `test_run_baseline.py`) plus regression additions to the four existing v0.1 CLI test files (`test_publish_order.py` and siblings) proving the widened `load_config` section-set check doesn't change v0.1 behavior.

Per the project's own differential-oracle memory note, `test_subject_classifier.py` should not rely solely on hand-written cases for INV-02 — mirror the fuzz-against-independent-oracle discipline already used in `tests/test_html_visibility_differential.py` for HTML visibility, applied here to regex-vs-known-real-subject-corpus matching (RESEARCH.md Wave 0 Gaps, first bullet).

## Shared Patterns

### Closed-vocabulary redacted evidence (applies to `inventory.py`, `report.py`, `run_baseline.py`)
**Source:** `vicmap_acquire/evidence.py` lines 417-450 (`fingerprint`, `mask_sender`, `remediation_hint`, `reason_stage_vocabulary`)
**Apply to:** Every module that produces operator-visible output. No raw exception text, URLs, subjects, or bodies ever leave the process — this is the project's cross-cutting security invariant (RPT-03), already enforced everywhere in `publish.py`'s `assemble_summary`.

### Per-message vs whole-run failure disposition (applies to `inventory.py` only, genuinely new)
**Source:** synthesized from `candidates.py`'s `recognize_candidate` (lines 282-309, to diverge from) + `graph.py`'s `GraphFailure` propagation (lines 206-209, 250-253, to preserve)
**Apply to:** The per-message loop in `inventory.py`. Three dispositions, never collapsed: D-95 (informational, continue), D-97 (per-order anomaly + fallback, continue), D-102 (whole-run abort, propagate `GraphFailure`).

### Atomic report/summary write (applies to `report.py`)
**Source:** `vicmap_acquire/publish.py` lines 1530-1608 (`_fsync_directory`, `write_summary`)
**Apply to:** `reports/<ts>/inventory.json`. Same-directory temp file → flush → fsync → `os.replace` → directory fsync → best-effort cleanup on failure; a failed write is a hard, non-zero failure (D-104).

### Config loader chain (applies to `read_mailbox.py` edit, and any new `load_inventory_config`)
**Source:** `read_mailbox.py` lines 775-931 (`load_config` → `load_discovery_config` → `load_database_config` chain)
**Apply to:** If `run_baseline.py` needs its own `[inventory]`-section loader, follow this exact chaining convention — call the existing `load_config` (now six-section-aware) first, then layer additional TOML-shape work for `[inventory]`, then delegate semantic checks to a new `validate_inventory_policy` function (mirroring `validate_discovery_policy`/`validate_database_policy`'s separation of shape-parsing from semantic validation).

## No Analog Found

None — every file in scope has at least a role-match analog in the existing codebase; this phase is additive/sibling work over a mature, consistent pattern set.

## Metadata

**Analog search scope:** `vicmap_acquire/` (all 12 modules), `read_mailbox.py`, `vicmap.toml`, `.gitignore`, `tests/` (test structure only, not full content)
**Files scanned:** `candidates.py`, `graph.py`, `origin.py`, `evidence.py` (full), `publish.py` (targeted: `assemble_summary`/`summary_to_publication_event`/`write_summary`/`_fsync_directory`), `read_mailbox.py` (targeted: `load_config`/`load_discovery_config`/`main`), `vicmap.toml`, `.gitignore`
**Pattern extraction date:** 2026-09-30
