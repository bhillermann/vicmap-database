"""The audit boundary: who owns which published table (D-113..D-117, D-123, D-125).

This is the third -- and only other -- module in the package permitted to
import a PostgreSQL driver (D-41 extended), after ``staging.py`` and
``publish.py``. Like them it performs no connection, subprocess, or
filesystem work at import time: every database call happens inside a named
function that takes the caller's cursor. The structural guarantee is tested by
``tests/test_staging.py::DriverImportPolicyTest``, whose exemption set is
exactly ``{"staging.py", "publish.py", "audit.py"}`` and nothing else -- widened
in the same commit that first added this module's driver import (research
Pitfall 4).

Two rules shape everything here:

* It never runs DDL (D-114). The six ``vicmap_audit`` tables are created by
  ``db/provision_vicmap_audit_v2.sql``, which a superuser runs by hand; nothing
  in this module creates, alters or grants anything.
* It issues only ``SELECT`` and ``INSERT`` (D-115). The loader role holds no
  other privilege on these tables, and no function here rewrites or removes a
  row: a status change is a new row.

``audit.py`` never imports ``publish.py``; ``publish.py`` imports it, which is
why ``OwnershipRefused`` lives here and is mapped to a ``PublishFailure`` by
the caller.

Ownership is decided by the database, not by this code (D-123). The
``order_layers`` primary key on ``target_table`` arbitrates a concurrent claim:
``claim_targets`` reads a table's live OID and its owner in one statement, asks
the pure ``decide_ownership`` what that means, and only a ``CLAIM_NEW`` outcome
ever writes.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum

import psycopg  # noqa: F401 -- the driver boundary; driver errors are mapped by callers
from psycopg import errors as pg_errors  # noqa: F401
from psycopg import sql

from vicmap_acquire import evidence, staging


AUDIT_SCHEMA = "vicmap_audit"
ORDERS_TABLE = "orders"
MESSAGES_TABLE = "messages"
ARTIFACTS_TABLE = "artifacts"
ORDER_LAYERS_TABLE = "order_layers"
ADOPTIONS_TABLE = "adoptions"
OUTCOMES_TABLE = "outcomes"

_MANIFEST_DIGEST = re.compile(r"[0-9a-f]{64}")
_SHA256 = re.compile(r"[0-9a-f]{64}")
_MESSAGE_FINGERPRINT = re.compile(r"[0-9a-f]{8,64}")
_CLASSIFICATION = re.compile(r"[a-z_]+")
_STATUS = re.compile(r"[a-z0-9_]+")

# ZIP-04: an operator-supplied zip is a distinct provenance from an email
# download, and the artifacts table records which one an archive came from.
ARTIFACT_ORIGINS = ("email_download", "operator_zip")


class OwnershipDecision(str, Enum):
    """What the live catalog and the ownership table together say about one
    target table, from one order's point of view (D-123, D-125)."""

    CLAIM_NEW = "claim_new"
    OWNED_BY_THIS_ORDER = "owned_by_this_order"
    UNOWNED_LIVE = "unowned_live"
    OWNED_BY_OTHER_ORDER = "owned_by_other_order"


def decide_ownership(
    *, live_oid: int | None, owner: str | None, order_id: str
) -> OwnershipDecision:
    """Pure decision, no I/O (D-123, D-125).

    An owner always wins over live presence: the owning order proceeds, any
    other order is refused. With no owner, a live table is legacy and unowned
    (refused until it is adopted), and no live table means the table is free to
    claim."""

    if owner is not None:
        if owner == order_id:
            return OwnershipDecision.OWNED_BY_THIS_ORDER
        return OwnershipDecision.OWNED_BY_OTHER_ORDER
    if live_oid is not None:
        return OwnershipDecision.UNOWNED_LIVE
    return OwnershipDecision.CLAIM_NEW


class AuditFailure(RuntimeError):
    """A closed audit failure carrying no driver-, subprocess-, or SQL-controlled
    text -- ``str(self)`` is always exactly ``self.code``."""

    code = "db_audit_read_failed"

    def __init__(self) -> None:
        super().__init__(self.code)


_REFUSAL_CODES = {
    OwnershipDecision.UNOWNED_LIVE: "pub_target_unowned",
    OwnershipDecision.OWNED_BY_OTHER_ORDER: "pub_target_owned_by_other_order",
}


class OwnershipRefused(AuditFailure):
    """A publish was refused because a target table is live but unowned, or
    owned by another order. Carries only validated scalars."""

    def __init__(
        self,
        *,
        decision: OwnershipDecision,
        target_table: str,
        owner_order_id: str | None,
    ) -> None:
        if decision not in _REFUSAL_CODES:
            raise ValueError("decision is not a refusal")
        self.decision = decision
        self.target_table = evidence._require_target_table(target_table)
        self.owner_order_id = (
            None if owner_order_id is None else evidence._require_order_id(owner_order_id)
        )
        self.code = _REFUSAL_CODES[decision]
        RuntimeError.__init__(self, self.code)


_STATE_SQL = (
    "SELECT "
    "(SELECT c.oid FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
    "WHERE n.nspname = %s AND c.relname = %s), "
    "(SELECT order_id FROM {table} WHERE target_table = %s)"
)
_OWNER_SQL = "SELECT order_id FROM {table} WHERE target_table = %s"
_CLAIM_SQL = (
    "INSERT INTO {table} (target_table, order_id, source, run_ts, manifest_digest) "
    "VALUES (%s, %s, 'publish', %s, %s) "
    "ON CONFLICT (target_table) DO NOTHING RETURNING order_id"
)


def _order_layers_table() -> sql.Identifier:
    return sql.Identifier(AUDIT_SCHEMA, ORDER_LAYERS_TABLE)


def read_owner(cursor, *, target_table: str) -> str | None:
    """The order that owns ``target_table``, or ``None`` if nobody does."""

    target = evidence._require_target_table(target_table)
    cursor.execute(
        sql.SQL(_OWNER_SQL).format(table=_order_layers_table()), (target,)
    )
    row = cursor.fetchone()
    return row[0] if row else None


def _validate_claim(
    *, order_id, run_ts, manifest_digest, publish_schema, target_tables
) -> tuple[str, ...]:
    evidence._require_order_id(order_id)
    staging._identifier(publish_schema)
    if publish_schema in staging._FORBIDDEN_SCHEMA_NAMES:
        raise ValueError("publish schema is forbidden")
    if not isinstance(run_ts, str) or not run_ts:
        raise ValueError("run_ts must be a non-empty string")
    if (
        not isinstance(manifest_digest, str)
        or _MANIFEST_DIGEST.fullmatch(manifest_digest) is None
    ):
        raise ValueError("manifest_digest must be 64 lowercase hex characters")
    if not isinstance(target_tables, (tuple, list)) or not target_tables:
        raise ValueError("target_tables must be a non-empty sequence")
    targets = tuple(evidence._require_target_table(t) for t in target_tables)
    if len(set(targets)) != len(targets):
        raise ValueError("target_tables must not contain duplicates")
    return targets


def claim_targets(
    cursor,
    *,
    order_id: str,
    run_ts: str,
    manifest_digest: str,
    publish_schema: str,
    target_tables,
) -> tuple[tuple[str, OwnershipDecision], ...]:
    """Claim every target table for ``order_id`` or refuse the whole order.

    Targets are handled in sorted ``target_table`` order: two multi-layer
    orders claiming overlapping tables then take their locks in one consistent
    order and cannot deadlock each other (research A4). For each target one
    statement reads the live OID and the owner together, so both facts come
    from one snapshot. Only ``CLAIM_NEW`` writes, with
    ``ON CONFLICT (target_table) DO NOTHING RETURNING``; when that returns no
    row a concurrent claimer won, the owner is read again and the decision is
    made again. ``UNOWNED_LIVE`` and ``OWNED_BY_OTHER_ORDER`` raise
    ``OwnershipRefused`` at once, with no further statement.

    The transaction must be READ COMMITTED (the promotion connection's
    default): the re-read after a lost race has to see the winner's committed
    row. No driver exception is caught here; the caller's transaction maps
    them. This function never commits."""

    targets = _validate_claim(
        order_id=order_id,
        run_ts=run_ts,
        manifest_digest=manifest_digest,
        publish_schema=publish_schema,
        target_tables=target_tables,
    )
    table = _order_layers_table()
    results: list[tuple[str, OwnershipDecision]] = []
    for target in sorted(targets):
        cursor.execute(
            sql.SQL(_STATE_SQL).format(table=table),
            (publish_schema, target, target),
        )
        live_oid, owner = cursor.fetchone()
        decision = decide_ownership(
            live_oid=live_oid, owner=owner, order_id=order_id
        )
        if decision is OwnershipDecision.CLAIM_NEW:
            cursor.execute(
                sql.SQL(_CLAIM_SQL).format(table=table),
                (target, order_id, run_ts, manifest_digest),
            )
            if cursor.fetchone() is None:
                owner = read_owner(cursor, target_table=target)
                if owner is None:
                    # A conflict with no visible owner cannot happen at READ
                    # COMMITTED; fail closed rather than claim nothing.
                    raise AuditFailure()
                decision = decide_ownership(
                    live_oid=None, owner=owner, order_id=order_id
                )
        if decision in _REFUSAL_CODES:
            raise OwnershipRefused(
                decision=decision, target_table=target, owner_order_id=owner
            )
        results.append((target, decision))
    return tuple(results)


# ---------------------------------------------------------------------------
# Append-only record and read helpers (D-117).
#
# Phase 9 calls these inside its per-order transaction (BATCH-02), which is why
# they take the caller's cursor and never commit. They issue only SELECT and
# INSERT (D-115). A repeat of an already recorded key returns False and never
# updates: whether a repeat with different content matters is Phase 9's
# decision; this phase only guarantees nothing is ever rewritten.
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class OwnershipRecord:
    """One ``order_layers`` row: which order owns a target table."""

    target_table: str
    order_id: str
    source: str
    run_ts: str | None
    manifest_digest: str | None
    claimed_at: datetime


@dataclass(frozen=True)
class OutcomeRecord:
    """One ``outcomes`` row: a processing outcome of an order and archive."""

    outcome_id: int
    order_id: str
    artifact_sha256: str
    run_ts: str
    status: str
    reason: str | None
    recorded_at: datetime


def _table(name: str) -> sql.Identifier:
    return sql.Identifier(AUDIT_SCHEMA, name)


def _require_pattern(value, pattern: re.Pattern, what: str) -> str:
    if not isinstance(value, str) or pattern.fullmatch(value) is None:
        raise ValueError(f"{what} is not a safe scalar")
    return value


def _require_sha256(value) -> str:
    return _require_pattern(value, _SHA256, "artifact_sha256")


def _require_message_fingerprint(value) -> str:
    return _require_pattern(value, _MESSAGE_FINGERPRINT, "message_fingerprint")


def _utc(value: datetime) -> datetime:
    evidence._require_utc_timestamp(value)
    return value.astimezone(timezone.utc)


def _insert_if_new(cursor, template: str, table: str, params: tuple) -> bool:
    cursor.execute(sql.SQL(template).format(table=_table(table)), params)
    return cursor.fetchone() is not None


def record_order(cursor, *, order_id: str) -> bool:
    """Record that an order has been seen. ``True`` on the first insert,
    ``False`` if it was already recorded; never an UPDATE."""

    order = evidence._require_order_id(order_id)
    return _insert_if_new(
        cursor,
        "INSERT INTO {table} (order_id) VALUES (%s) "
        "ON CONFLICT (order_id) DO NOTHING RETURNING order_id",
        ORDERS_TABLE,
        (order,),
    )


def record_message(
    cursor,
    *,
    message_fingerprint: str,
    order_id: str | None,
    classification: str,
    received_at: datetime,
) -> bool:
    """Record a classified mailbox message by fingerprint. ``True`` on first
    insert, ``False`` if the fingerprint was already recorded."""

    fingerprint = _require_message_fingerprint(message_fingerprint)
    order = None if order_id is None else evidence._require_order_id(order_id)
    label = _require_pattern(classification, _CLASSIFICATION, "classification")
    received = _utc(received_at)
    return _insert_if_new(
        cursor,
        "INSERT INTO {table} "
        "(message_fingerprint, order_id, classification, received_at) "
        "VALUES (%s, %s, %s, %s) "
        "ON CONFLICT (message_fingerprint) DO NOTHING RETURNING message_fingerprint",
        MESSAGES_TABLE,
        (fingerprint, order, label, received),
    )


def record_artifact(
    cursor,
    *,
    artifact_sha256: str,
    order_id: str,
    byte_count: int,
    origin: str,
    message_fingerprint: str | None,
) -> bool:
    """Record a delivery archive by content hash. ``True`` on first insert,
    ``False`` if the hash was already recorded."""

    digest = _require_sha256(artifact_sha256)
    order = evidence._require_order_id(order_id)
    size = evidence._require_count(byte_count)
    if origin not in ARTIFACT_ORIGINS:
        raise ValueError("origin is not a known artifact origin")
    fingerprint = (
        None
        if message_fingerprint is None
        else _require_message_fingerprint(message_fingerprint)
    )
    return _insert_if_new(
        cursor,
        "INSERT INTO {table} "
        "(artifact_sha256, order_id, byte_count, origin, message_fingerprint) "
        "VALUES (%s, %s, %s, %s, %s) "
        "ON CONFLICT (artifact_sha256) DO NOTHING RETURNING artifact_sha256",
        ARTIFACTS_TABLE,
        (digest, order, size, origin, fingerprint),
    )


def record_outcome(
    cursor,
    *,
    order_id: str,
    artifact_sha256: str,
    run_ts: str,
    status: str,
    reason: str | None,
) -> int:
    """Append one outcome row and return its ``outcome_id``. Every call adds a
    row: a later outcome for the same order and archive is a new row."""

    order = evidence._require_order_id(order_id)
    digest = _require_sha256(artifact_sha256)
    if not isinstance(run_ts, str) or not run_ts:
        raise ValueError("run_ts must be a non-empty string")
    state = _require_pattern(status, _STATUS, "status")
    why = None if reason is None else _require_pattern(reason, _STATUS, "reason")
    cursor.execute(
        sql.SQL(
            "INSERT INTO {table} (order_id, artifact_sha256, run_ts, status, reason) "
            "VALUES (%s, %s, %s, %s, %s) RETURNING outcome_id"
        ).format(table=_table(OUTCOMES_TABLE)),
        (order, digest, run_ts, state, why),
    )
    row = cursor.fetchone()
    if row is None:
        raise AuditFailure()
    return row[0]


def read_outcomes(
    cursor, *, order_id: str, artifact_sha256: str
) -> tuple[OutcomeRecord, ...]:
    """Every outcome recorded for an order and archive, oldest first."""

    order = evidence._require_order_id(order_id)
    digest = _require_sha256(artifact_sha256)
    cursor.execute(
        sql.SQL(
            "SELECT outcome_id, order_id, artifact_sha256, run_ts, status, reason, "
            "recorded_at FROM {table} "
            "WHERE order_id = %s AND artifact_sha256 = %s ORDER BY outcome_id"
        ).format(table=_table(OUTCOMES_TABLE)),
        (order, digest),
    )
    return tuple(
        OutcomeRecord(
            outcome_id=row[0],
            order_id=row[1],
            artifact_sha256=row[2],
            run_ts=row[3],
            status=row[4],
            reason=row[5],
            recorded_at=row[6].astimezone(timezone.utc),
        )
        for row in cursor.fetchall()
    )


def read_order_layers(cursor) -> tuple[OwnershipRecord, ...]:
    """Every ownership row, ordered by ``target_table``."""

    cursor.execute(
        sql.SQL(
            "SELECT target_table, order_id, source, run_ts, manifest_digest, "
            "claimed_at FROM {table} ORDER BY target_table"
        ).format(table=_order_layers_table())
    )
    return tuple(
        OwnershipRecord(
            target_table=row[0],
            order_id=row[1],
            source=row[2],
            run_ts=row[3],
            manifest_digest=row[4],
            claimed_at=row[5].astimezone(timezone.utc),
        )
        for row in cursor.fetchall()
    )
