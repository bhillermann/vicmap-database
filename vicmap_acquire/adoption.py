"""Driver-free adoption model: table facts, schema digest, owner suggestion.

Every live fact (the table's OID, exact row count, geometry columns, column
list, owned-sequence names, ``staging_validation`` rows) arrives here as an
argument from ``audit.py``. This module opens no connection and never reads
the database, so each function is a pure, directly testable computation.

The module deliberately does not name the database driver anywhere, comments
and docstrings included: ``DriverImportPolicyTest`` is a plain substring scan
over every file in this package (07-RESEARCH Pitfall 4).
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import Enum
from pathlib import Path

from vicmap_acquire import evidence, manifest

_GEOMETRY_TYPE = re.compile(r"[A-Z]{1,32}")
_SHA256_HEX = re.compile(r"[0-9a-f]{64}")
# D-32: the run directory / manifest run_timestamp shape (%Y%m%dT%H%M%SZ).
_RUN_TIMESTAMP = re.compile(r"[0-9]{8}T[0-9]{6}Z")
_MAX_SRID = 998999


def _require_int(value: object, *, minimum: int, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise ValueError(f"{name} must be an integer of at least {minimum}")
    return value


def _require_sha256(value: object, name: str) -> str:
    if not isinstance(value, str) or _SHA256_HEX.fullmatch(value) is None:
        raise ValueError(f"{name} must be 64 lowercase hex characters")
    return value


def _require_run_timestamp(value: object) -> str:
    if not isinstance(value, str) or _RUN_TIMESTAMP.fullmatch(value) is None:
        raise ValueError("run_ts is not a run timestamp")
    return value


@dataclass(frozen=True)
class GeometryColumn:
    """One geometry column of a live table (``geometry_columns``).

    PostGIS reports ``srid = 0`` for an unconstrained column. A legacy table
    can have one, so it must be representable (so the listing can show it) but
    is never adoptable: see ``TableFacts.has_unconstrained_srid``."""

    column: str
    geometry_type: str
    srid: int

    def __post_init__(self) -> None:
        if not isinstance(self.column, str) or not self.column:
            raise ValueError("geometry column name must be a non-empty string")
        if (
            not isinstance(self.geometry_type, str)
            or _GEOMETRY_TYPE.fullmatch(self.geometry_type) is None
        ):
            raise ValueError("geometry type must be 1-32 upper-case letters")
        if (
            isinstance(self.srid, bool)
            or not isinstance(self.srid, int)
            or not 0 <= self.srid <= _MAX_SRID
        ):
            raise ValueError("srid must be an integer from 0 to 998999")


@dataclass(frozen=True)
class TableFacts:
    """What the operator is shown, and what the in-transaction re-check
    compares (D-118, D-121): all of it re-read live, never recorded values."""

    target_table: str
    table_oid: int
    row_count: int
    geometry: tuple[GeometryColumn, ...]
    schema_digest: str
    sequence_names: tuple[str, ...]

    def __post_init__(self) -> None:
        evidence._require_target_table(self.target_table)
        _require_int(self.table_oid, minimum=1, name="table_oid")
        _require_int(self.row_count, minimum=0, name="row_count")
        if not isinstance(self.geometry, tuple) or not all(
            isinstance(column, GeometryColumn) for column in self.geometry
        ):
            raise ValueError("geometry must be a tuple of GeometryColumn")
        names = [column.column for column in self.geometry]
        if names != sorted(names):
            raise ValueError("geometry columns must be sorted by column name")
        _require_sha256(self.schema_digest, "schema_digest")
        if (
            not isinstance(self.sequence_names, tuple)
            or not all(isinstance(name, str) and name for name in self.sequence_names)
            or list(self.sequence_names) != sorted(self.sequence_names)
        ):
            raise ValueError("sequence_names must be a sorted tuple of non-empty strings")

    @property
    def geometry_type(self) -> str | None:
        """The single geometry column's type, else None (non-spatial, or
        several columns: the operator is shown all of them by the caller)."""

        return self.geometry[0].geometry_type if len(self.geometry) == 1 else None

    @property
    def srid(self) -> int | None:
        return self.geometry[0].srid if len(self.geometry) == 1 else None

    @property
    def has_unconstrained_srid(self) -> bool:
        """True when any geometry column has no SRID constraint (``srid`` 0).
        Such a table is shown but never adopted: there is no SRID to record
        or to re-check."""

        return any(column.srid == 0 for column in self.geometry)


def schema_digest(columns: Sequence[tuple[str, str, bool]]) -> str:
    """SHA-256 hex over canonical column lines (D-120).

    Each ``(attname, format_type, attnotnull)`` becomes
    ``attname|format_type|t-or-f`` and the lines are joined by a single
    newline in the order given, which the caller must fetch as ``attnum``
    order with dropped and system columns excluded. The boolean renders as
    ``t``/``f`` because that is what the server's ``format('%s', bool)``
    produces, and the server expression is the test oracle for this function.
    """

    if isinstance(columns, (str, bytes)) or not isinstance(columns, Sequence):
        raise ValueError("columns must be a sequence of (name, type, not_null)")
    if len(columns) == 0:
        raise ValueError("columns must not be empty")
    lines = []
    for column in columns:
        if not isinstance(column, tuple) or len(column) != 3:
            raise ValueError("each column must be a (name, type, not_null) tuple")
        name, type_text, not_null = column
        if not isinstance(name, str) or not isinstance(type_text, str):
            raise ValueError("column name and type must be strings")
        if not isinstance(not_null, bool):
            raise ValueError("not_null must be a bool")
        lines.append(f"{name}|{type_text}|{'t' if not_null else 'f'}")
    return hashlib.sha256("\n".join(lines).encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class ManifestEvidence:
    """One digest-verified run manifest: which order's run named which tables."""

    order_id: str
    run_ts: str
    manifest_digest: str
    target_tables: tuple[str, ...]

    def __post_init__(self) -> None:
        evidence._require_order_id(self.order_id)
        _require_run_timestamp(self.run_ts)
        _require_sha256(self.manifest_digest, "manifest_digest")
        if not isinstance(self.target_tables, tuple) or not all(
            isinstance(table, str) for table in self.target_tables
        ):
            raise ValueError("target_tables must be a tuple of strings")
        for table in self.target_tables:
            evidence._require_target_table(table)
        if list(self.target_tables) != sorted(set(self.target_tables)):
            raise ValueError("target_tables must be sorted and unique")


@dataclass(frozen=True)
class ValidationEvidence:
    """One ``staging_validation`` row, passed in by ``audit.py``."""

    run_ts: str
    manifest_digest: str
    target_table: str
    verdict: str
    row_count: int

    def __post_init__(self) -> None:
        _require_run_timestamp(self.run_ts)
        _require_sha256(self.manifest_digest, "manifest_digest")
        evidence._require_target_table(self.target_table)
        if not isinstance(self.verdict, str) or not self.verdict:
            raise ValueError("verdict must be a non-empty string")
        _require_int(self.row_count, minimum=0, name="row_count")


class SuggestionStrength(str, Enum):
    SEQUENCE_RUN_MATCH = "sequence_run_match"
    VALIDATED_ROW_COUNT_MATCH = "validated_row_count_match"
    MANIFEST_MENTIONS_TABLE = "manifest_mentions_table"
    CONFLICTING_ORDERS = "conflicting_orders"
    NO_EVIDENCE = "no_evidence"


_NO_ORDER_STRENGTHS = frozenset(
    {SuggestionStrength.CONFLICTING_ORDERS, SuggestionStrength.NO_EVIDENCE}
)


@dataclass(frozen=True)
class OwnerSuggestion:
    """An advisory owner for one unowned table: it never writes anything and
    the operator confirms every adoption. ``order_id`` is None when the
    evidence conflicts or is absent, so nothing is ever pre-selected then."""

    order_id: str | None
    strength: SuggestionStrength
    competing_order_ids: tuple[str, ...]
    inventory_status: str | None

    def __post_init__(self) -> None:
        if not isinstance(self.strength, SuggestionStrength):
            raise ValueError("strength must be a SuggestionStrength")
        if (self.order_id is None) != (self.strength in _NO_ORDER_STRENGTHS):
            raise ValueError("order_id is None exactly for conflicting or absent evidence")
        if self.order_id is not None:
            evidence._require_order_id(self.order_id)
        if not isinstance(self.competing_order_ids, tuple):
            raise ValueError("competing_order_ids must be a tuple")
        for order_id in self.competing_order_ids:
            evidence._require_order_id(order_id)
        if list(self.competing_order_ids) != sorted(set(self.competing_order_ids)):
            raise ValueError("competing_order_ids must be sorted and unique")
        if self.order_id in self.competing_order_ids:
            raise ValueError("the chosen order cannot also be competing")
        if self.inventory_status is not None and not isinstance(self.inventory_status, str):
            raise ValueError("inventory_status must be a string or None")


def _read_verified_run(order_name: str, run_directory: Path) -> ManifestEvidence:
    """Digest-verify one run directory and cross-check its own name.

    ``read_manifest`` recomputes the digest over ``manifest.json`` and compares
    it with the sidecar before a single field is trusted; the order and run
    names found inside must then equal the directory names they sit under, so
    a run copied under another order's directory never contributes.
    """

    loaded = manifest.read_manifest(run_directory)
    digest = manifest.manifest_digest(run_directory)
    if loaded.order_id != order_name or loaded.run_timestamp != run_directory.name:
        raise ValueError("manifest provenance does not match its directory")
    tables = tuple(sorted({layer.target_table for layer in loaded.layers}))
    return ManifestEvidence(
        order_id=loaded.order_id,
        run_ts=loaded.run_timestamp,
        manifest_digest=digest,
        target_tables=tables,
    )


def collect_manifest_evidence(
    run_root: Path | str,
) -> tuple[tuple[ManifestEvidence, ...], int]:
    """Return ``(evidence, skipped)`` for every ``run_root/<ORDER>/<run_ts>/``.

    Order directories and run directories are visited in sorted name order. A
    run contributes only when its manifest passes ``read_manifest`` digest
    verification and the order and run names inside equal the directory names
    (T-07-07). Every other run directory -- tampered bytes, a missing or
    malformed sidecar, mismatched provenance, unparseable JSON, an unsafe
    order directory name, an unreadable directory -- is skipped and counted,
    never contributing. Plain files and symlinks are ignored and not counted.
    A missing or unreadable ``run_root`` gives ``((), 0)``.
    """

    root = Path(run_root)
    found: list[ManifestEvidence] = []
    skipped = 0
    try:
        order_entries = sorted(root.iterdir(), key=lambda path: path.name)
    except OSError:
        return (), 0
    for order_directory in order_entries:
        try:
            if order_directory.is_symlink() or not order_directory.is_dir():
                continue
            run_entries = sorted(order_directory.iterdir(), key=lambda path: path.name)
        except OSError:
            skipped += 1
            continue
        for run_directory in run_entries:
            try:
                if run_directory.is_symlink() or not run_directory.is_dir():
                    continue
            except OSError:
                skipped += 1
                continue
            try:
                found.append(_read_verified_run(order_directory.name, run_directory))
            except (
                manifest.ManifestFailure,
                OSError,
                ValueError,
                # WR-04: a digest-matching but hostile file (deeply nested or
                # enormous JSON) is just another unverifiable manifest.
                RecursionError,
                MemoryError,
            ):
                skipped += 1
    return tuple(found), skipped


def read_inventory_statuses(report_root: Path | str) -> Mapping[str, str] | None:
    """``{order_id: status}`` from the newest ``reports/<ts>/inventory.json``.

    The report has no digest sidecar and is annotation only (D-130, Research
    Pitfall 6), so any problem -- no report root, no matching directory, an
    unreadable or malformed file, any row with an invalid order ID or a
    non-string status, or one order listed twice -- returns None and is never
    an error. Only the greatest directory name matching the report shape is
    read; older reports are never consulted.
    """

    try:
        names = [
            entry.name
            for entry in Path(report_root).iterdir()
            if evidence._REPORT_DIRECTORY_NAME.fullmatch(entry.name) is not None
        ]
        if not names:
            return None
        text = (Path(report_root) / max(names) / "inventory.json").read_text(
            encoding="utf-8"
        )
        payload = json.loads(text)
    except (OSError, ValueError, RecursionError, MemoryError):
        # Deeply nested or oversized JSON is a problem with an annotation
        # file, never a reason to abort the review (D-130).
        return None
    if not isinstance(payload, dict):
        return None
    orders = payload.get("orders")
    if not isinstance(orders, list):
        return None
    statuses: dict[str, str] = {}
    for row in orders:
        if not isinstance(row, dict):
            return None
        order_id = row.get("order_id")
        status = row.get("status")
        try:
            evidence._require_order_id(order_id)
        except ValueError:
            return None
        if not isinstance(status, str) or order_id in statuses:
            return None
        statuses[order_id] = status
    return statuses


def suggest_owner(
    *,
    facts: TableFacts,
    manifests: Sequence[ManifestEvidence],
    validations: Sequence[ValidationEvidence],
    inventory: Mapping[str, str] | None,
) -> OwnerSuggestion:
    """Suggest which order owns ``facts.target_table`` (D-118, D-119 as D-130).

    Tier rules, stated once:

    * candidates are the manifests (already digest-verified) naming the target;
    * ``seq_orders``: candidates whose ``<target>_<run_ts casefolded>_`` prefixes
      any owned sequence name of the live table -- the sequence is created by
      the run that created the table and promotion never renames it;
    * ``val_orders``: candidates with a ``pass`` validation row for the same
      run_ts, manifest digest and target whose row_count equals the live exact
      count;
    * ``all_orders``: every candidate's order.

    The first non-empty set of ``seq_orders``, ``val_orders``, ``all_orders``
    decides, in that order. One distinct order gives that tier's strength; two
    or more give ``CONFLICTING_ORDERS`` with no pre-selected order and the
    conflicting set as competing; no candidate gives ``NO_EVIDENCE``.
    Otherwise ``competing_order_ids`` is ``all_orders`` minus the chosen order.

    A future inventory report that fills ``target_tables`` would become one
    more, weakest candidate source. This plan does not consume it, because the
    report holds only ``not_yet_known`` today. ``inventory`` only annotates the
    chosen order with its current status.
    """

    target = facts.target_table
    candidates = [m for m in manifests if target in m.target_tables]
    all_orders = {m.order_id for m in candidates}
    seq_orders = {
        m.order_id
        for m in candidates
        if any(
            name.startswith(f"{target}_{m.run_ts.casefold()}_")
            for name in facts.sequence_names
        )
    }
    val_orders = {
        m.order_id
        for m in candidates
        if any(
            v.run_ts == m.run_ts
            and v.manifest_digest == m.manifest_digest
            and v.target_table == target
            and v.verdict == "pass"
            and v.row_count == facts.row_count
            for v in validations
        )
    }
    tiers = (
        (SuggestionStrength.SEQUENCE_RUN_MATCH, seq_orders),
        (SuggestionStrength.VALIDATED_ROW_COUNT_MATCH, val_orders),
        (SuggestionStrength.MANIFEST_MENTIONS_TABLE, all_orders),
    )
    for strength, orders in tiers:
        if not orders:
            continue
        if len(orders) > 1:
            return OwnerSuggestion(
                order_id=None,
                strength=SuggestionStrength.CONFLICTING_ORDERS,
                competing_order_ids=tuple(sorted(orders)),
                inventory_status=None,
            )
        (chosen,) = orders
        status = inventory.get(chosen) if inventory is not None else None
        return OwnerSuggestion(
            order_id=chosen,
            strength=strength,
            competing_order_ids=tuple(sorted(all_orders - {chosen})),
            inventory_status=status,
        )
    return OwnerSuggestion(
        order_id=None,
        strength=SuggestionStrength.NO_EVIDENCE,
        competing_order_ids=(),
        inventory_status=None,
    )
