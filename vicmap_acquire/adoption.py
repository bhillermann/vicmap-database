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
import re
from collections.abc import Sequence
from dataclasses import dataclass

from vicmap_acquire import evidence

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
    """One geometry column of a live table (``geometry_columns``)."""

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
            or not 1 <= self.srid <= _MAX_SRID
        ):
            raise ValueError("srid must be an integer from 1 to 998999")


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
