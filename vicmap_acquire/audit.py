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

* It never runs DDL (D-114). The eight ``vicmap_audit`` tables are created by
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

import contextlib
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum

import psycopg  # noqa: F401 -- the driver boundary; driver errors are mapped by callers
from psycopg import errors as pg_errors  # noqa: F401
from psycopg import sql

from vicmap_acquire import adoption, evidence, staging


AUDIT_SCHEMA = "vicmap_audit"
ORDERS_TABLE = "orders"
MESSAGES_TABLE = "messages"
ARTIFACTS_TABLE = "artifacts"
ORDER_LAYERS_TABLE = "order_layers"
ADOPTIONS_TABLE = "adoptions"
OUTCOMES_TABLE = "outcomes"
# D-170/D-176: the batch's run history and its per-order result rows.
BATCH_RUNS_TABLE = "batch_runs"
RUN_ORDERS_TABLE = "run_orders"

_MANIFEST_DIGEST = re.compile(r"[0-9a-f]{64}")
_SHA256 = re.compile(r"[0-9a-f]{64}")
_MESSAGE_FINGERPRINT = re.compile(r"[0-9a-f]{8,64}")
_CLASSIFICATION = re.compile(r"[a-z_]+")
_STATUS = re.compile(r"[a-z0-9_]+")
# run_id is the report directory name (evidence._REPORT_DIRECTORY_NAME,
# microseconds); run_ts is the run folder name (seconds). The two never match
# each other, so one cannot be passed for the other.
_RUN_ID = re.compile(r"[0-9]{8}T[0-9]{12}Z")
_RUN_TS = re.compile(r"[0-9]{8}T[0-9]{6}Z")
_BATCH_PHASES = ("started", "finished")
_BATCH_RESULTS = ("completed", "completed_with_failures", "run_failed", "interrupted")
_DOWNLOADED = "downloaded"

# ZIP-04: an operator-supplied zip is a distinct provenance from an email
# download, and the artifacts table records which one an archive came from.
ARTIFACT_ORIGINS = ("email_download", "operator_zip")

STAGING_VALIDATION_TABLE = "staging_validation"
# The D-78 publication marker, created by db/provision_vicmap_loader.sql. Read
# only, by read_last_published; nothing here writes it.
PUBLICATION_TABLE = "publication"


class OwnershipDecision(str, Enum):
    """What the live catalog and the ownership table together say about one
    target table, from one order's point of view (D-123, D-125)."""

    CLAIM_NEW = "claim_new"
    OWNED_BY_THIS_ORDER = "owned_by_this_order"
    UNOWNED_LIVE = "unowned_live"
    OWNED_BY_OTHER_ORDER = "owned_by_other_order"
    # Review WR-02: something occupies the target name that adoption can never
    # list (a view, foreign table, partition or extension-owned table), so
    # "adopt it" would be a dead end.
    LIVE_NOT_A_TABLE = "live_not_a_table"


def decide_ownership(
    *,
    live_oid: int | None,
    owner: str | None,
    order_id: str,
    live_is_adoptable: bool = True,
) -> OwnershipDecision:
    """Pure decision, no I/O (D-123, D-125).

    An owner always wins over live presence: the owning order proceeds, any
    other order is refused. With no owner, a live table is legacy and unowned
    (refused until it is adopted), and no live table means the table is free to
    claim. A live relation that adoption could never list (``live_is_adoptable``
    false) is refused with its own decision, so the operator is never told to
    adopt something ``adopt_tables`` will not show."""

    if owner is not None:
        if owner == order_id:
            return OwnershipDecision.OWNED_BY_THIS_ORDER
        return OwnershipDecision.OWNED_BY_OTHER_ORDER
    if live_oid is not None:
        if not live_is_adoptable:
            return OwnershipDecision.LIVE_NOT_A_TABLE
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
    OwnershipDecision.LIVE_NOT_A_TABLE: "pub_target_not_a_table",
}


class OwnershipRefused(AuditFailure):
    """A publish was refused because a target table is live but unowned, owned
    by another order, or occupied by a relation adoption cannot list. Carries
    only validated scalars."""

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


# One snapshot: the live relation's OID, the owner, and whether the relation is
# something ``list_unowned_tables`` could show (the same relkind, partition and
# extension predicate as ``_UNOWNED_SQL``, so the guard and the listing agree).
_STATE_SQL = (
    "WITH live AS (SELECT c.oid, "
    "(c.relkind IN ('r', 'p') AND NOT c.relispartition "
    "AND NOT EXISTS (SELECT 1 FROM pg_depend d "
    "WHERE d.classid = 'pg_class'::regclass AND d.objid = c.oid "
    "AND d.deptype = 'e')) AS adoptable "
    "FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
    "WHERE n.nspname = %s AND c.relname = %s) "
    "SELECT (SELECT oid FROM live), "
    "(SELECT order_id FROM {table} WHERE target_table = %s), "
    "(SELECT adoptable FROM live)"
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


def _validate_targets(*, order_id, publish_schema, target_tables) -> tuple[str, ...]:
    evidence._require_order_id(order_id)
    staging._identifier(publish_schema)
    if publish_schema in staging._FORBIDDEN_SCHEMA_NAMES:
        raise ValueError("publish schema is forbidden")
    if not isinstance(target_tables, (tuple, list)) or not target_tables:
        raise ValueError("target_tables must be a non-empty sequence")
    targets = tuple(evidence._require_target_table(t) for t in target_tables)
    if len(set(targets)) != len(targets):
        raise ValueError("target_tables must not contain duplicates")
    return targets


def _validate_claim(
    *, order_id, run_ts, manifest_digest, publish_schema, target_tables
) -> tuple[str, ...]:
    if not isinstance(run_ts, str) or not run_ts:
        raise ValueError("run_ts must be a non-empty string")
    if (
        not isinstance(manifest_digest, str)
        or _MANIFEST_DIGEST.fullmatch(manifest_digest) is None
    ):
        raise ValueError("manifest_digest must be 64 lowercase hex characters")
    return _validate_targets(
        order_id=order_id, publish_schema=publish_schema, target_tables=target_tables
    )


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
    made again. ``UNOWNED_LIVE``, ``OWNED_BY_OTHER_ORDER`` and
    ``LIVE_NOT_A_TABLE`` raise ``OwnershipRefused`` at once, with no further
    statement.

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
        live_oid, owner, adoptable = cursor.fetchone()
        decision = decide_ownership(
            live_oid=live_oid,
            owner=owner,
            order_id=order_id,
            live_is_adoptable=bool(adoptable),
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


def preflight_ownership(
    cursor, *, order_id: str, publish_schema: str, target_tables
) -> None:
    """The batch's early, read-only ownership check (BATCH-04).

    For each target in sorted order it runs the same one-snapshot statement
    ``claim_targets`` uses and applies the same ``decide_ownership``, raising
    ``OwnershipRefused`` for an unowned live table, a table another order owns,
    or a live relation adoption cannot list. It never claims and never
    executes an INSERT (PROHIB-39): a free table is left for ``claim_targets``,
    which stays the authority inside the promotion transaction (D-123..D-125).
    A pass here only means the order is not doomed before its staging load."""

    targets = _validate_targets(
        order_id=order_id, publish_schema=publish_schema, target_tables=target_tables
    )
    table = _order_layers_table()
    for target in sorted(targets):
        cursor.execute(
            sql.SQL(_STATE_SQL).format(table=table),
            (publish_schema, target, target),
        )
        row = cursor.fetchone()
        if row is None:
            raise AuditFailure()
        live_oid, owner, adoptable = row
        decision = decide_ownership(
            live_oid=live_oid,
            owner=owner,
            order_id=order_id,
            live_is_adoptable=bool(adoptable),
        )
        if decision in _REFUSAL_CODES:
            raise OwnershipRefused(
                decision=decision, target_table=target, owner_order_id=owner
            )


# ---------------------------------------------------------------------------
# The batch ledger (D-170, D-176, D-163).
#
# ``batch_runs`` holds a 'started' and a 'finished' row per run, because the
# loader cannot UPDATE (D-115). ``run_orders`` holds one row per order per run,
# whatever happened to it. Same rules as above: the caller's cursor, SELECT and
# INSERT only, never a commit, and every scalar validated against a closed
# pattern before any statement is executed.
# ---------------------------------------------------------------------------


def _require_run_id(value) -> str:
    return _require_pattern(value, _RUN_ID, "run_id")


def _require_run_ts(value) -> str:
    return _require_pattern(value, _RUN_TS, "run_ts")


def record_batch_run(
    cursor,
    *,
    run_id: str,
    phase: str,
    result: str | None = None,
    order_count: int | None = None,
    published_count: int | None = None,
    failed_count: int | None = None,
) -> None:
    """Append one ``batch_runs`` row. A 'started' row carries no result and no
    counts; a 'finished' row needs a closed result and three non-negative
    counts (D-176)."""

    run = _require_run_id(run_id)
    if phase not in _BATCH_PHASES:
        raise ValueError("phase is not started or finished")
    counts = (order_count, published_count, failed_count)
    if phase == "started":
        if result is not None or any(count is not None for count in counts):
            raise ValueError("a started row carries no result and no counts")
    else:
        if result not in _BATCH_RESULTS:
            raise ValueError("result is not in its closed set")
        for count in counts:
            if isinstance(count, bool) or not isinstance(count, int) or count < 0:
                raise ValueError("a finished row needs three non-negative counts")
    cursor.execute(
        sql.SQL(
            "INSERT INTO {table} "
            "(run_id, phase, result, order_count, published_count, failed_count) "
            "VALUES (%s, %s, %s, %s, %s, %s) RETURNING run_id"
        ).format(table=_table(BATCH_RUNS_TABLE)),
        (run, phase, result, order_count, published_count, failed_count),
    )
    if cursor.fetchone() is None:
        raise AuditFailure()


@dataclass(frozen=True)
class RunOrderRecord:
    """One ``run_orders`` row: what one batch run did with one order."""

    run_id: str
    order_id: str
    status: str
    reason: str | None
    artifact_sha256: str | None
    message_fingerprint: str | None
    run_ts: str | None
    review_ack: tuple[str, ...]
    target_table: str | None
    owner_order_id: str | None
    link_age_seconds: int | None
    download_result: str | None
    recorded_at: datetime | None = None


def _optional(value, check):
    return None if value is None else check(value)


def _require_download_result(value) -> str:
    if value == _DOWNLOADED:
        return value
    return evidence._require_closed(value, evidence._REASON_CODE_VALUES, "download_result")


def _require_link_age(value) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError("link_age_seconds must be a non-negative integer")
    return value


def _review_ack_text(value) -> str | None:
    if not isinstance(value, tuple):
        raise ValueError("review_ack must be a tuple of fingerprints")
    for element in value:
        _require_message_fingerprint(element)
    return ",".join(value) if value else None


def record_run_order(cursor, record: RunOrderRecord) -> None:
    """Append the ``run_orders`` row for one order in one run (D-170)."""

    if not isinstance(record, RunOrderRecord):
        raise ValueError("record must be a RunOrderRecord")
    params = (
        _require_run_id(record.run_id),
        evidence._require_order_id(record.order_id),
        evidence._require_closed(record.status, evidence._BATCH_ORDER_STATUSES, "status"),
        _optional(record.reason, evidence._require_batch_reason),
        _optional(record.artifact_sha256, _require_sha256),
        _optional(record.message_fingerprint, _require_message_fingerprint),
        _optional(record.run_ts, _require_run_ts),
        _review_ack_text(record.review_ack),
        _optional(record.target_table, evidence._require_target_table),
        _optional(record.owner_order_id, evidence._require_order_id),
        _optional(record.link_age_seconds, _require_link_age),
        _optional(record.download_result, _require_download_result),
    )
    cursor.execute(
        sql.SQL(
            "INSERT INTO {table} (run_id, order_id, status, reason, artifact_sha256, "
            "message_fingerprint, run_ts, review_ack, target_table, owner_order_id, "
            "link_age_seconds, download_result) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING run_id"
        ).format(table=_table(RUN_ORDERS_TABLE)),
        params,
    )
    if cursor.fetchone() is None:
        raise AuditFailure()


def read_run_orders(
    cursor, *, order_id: str | None = None, run_id: str | None = None
) -> tuple[RunOrderRecord, ...]:
    """``run_orders`` rows, optionally for one order and/or one run, ordered by
    (run_id, order_id)."""

    order = _optional(order_id, evidence._require_order_id)
    run = _optional(run_id, _require_run_id)
    cursor.execute(
        sql.SQL(
            "SELECT run_id, order_id, status, reason, artifact_sha256, "
            "message_fingerprint, run_ts, review_ack, target_table, owner_order_id, "
            "link_age_seconds, download_result, recorded_at FROM {table} "
            "WHERE (%s::text IS NULL OR order_id = %s) "
            "AND (%s::text IS NULL OR run_id = %s) "
            "ORDER BY run_id, order_id"
        ).format(table=_table(RUN_ORDERS_TABLE)),
        (order, order, run, run),
    )
    return tuple(
        RunOrderRecord(
            run_id=row[0],
            order_id=row[1],
            status=row[2],
            reason=row[3],
            artifact_sha256=row[4],
            message_fingerprint=row[5],
            run_ts=row[6],
            review_ack=tuple(row[7].split(",")) if row[7] else (),
            target_table=row[8],
            owner_order_id=row[9],
            link_age_seconds=row[10],
            download_result=row[11],
            recorded_at=row[12].astimezone(timezone.utc),
        )
        for row in cursor.fetchall()
    )


# What the batch's skip rule and report read back (D-159, D-173). An outcome of
# either status means the order's archive reached the published tables.
_PUBLISHED_STATUSES = ("published", "recognised")


def read_published_shas(cursor, *, order_id: str) -> frozenset[str]:
    """Every archive hash with a 'published' or 'recognised' outcome for the
    order."""

    order = evidence._require_order_id(order_id)
    cursor.execute(
        sql.SQL(
            "SELECT DISTINCT artifact_sha256 FROM {table} "
            "WHERE order_id = %s AND status = ANY(%s)"
        ).format(table=_table(OUTCOMES_TABLE)),
        (order, list(_PUBLISHED_STATUSES)),
    )
    return frozenset(row[0] for row in cursor.fetchall())


@dataclass(frozen=True)
class LastPublishedRecord:
    """The order's newest 'published' or 'recognised' outcome, its archive's
    provenance, and when that run's markers say its tables went live
    (``None`` when no marker for a table the order owns exists)."""

    artifact_sha256: str
    message_fingerprint: str | None
    origin: str
    run_ts: str
    status: str
    published_at: datetime | None


_LAST_PUBLISHED_SQL = (
    "SELECT o.artifact_sha256, a.message_fingerprint, a.origin, o.run_ts, o.status, "
    "(SELECT max(p.published_at) FROM {publication} p "
    "JOIN {order_layers} l ON l.target_table = p.target_table "
    "WHERE p.run_ts = o.run_ts AND l.order_id = o.order_id) "
    "FROM {outcomes} o JOIN {artifacts} a ON a.artifact_sha256 = o.artifact_sha256 "
    "WHERE o.order_id = %s AND o.status = ANY(%s) "
    "ORDER BY o.outcome_id DESC LIMIT 1"
)


def read_last_published(cursor, *, order_id: str) -> LastPublishedRecord | None:
    """The newest published-or-recognised outcome for the order, or ``None``.
    The publication marker table has no order_id, so its rows are joined
    through ``order_layers``: only tables this order owns count."""

    order = evidence._require_order_id(order_id)
    cursor.execute(
        sql.SQL(_LAST_PUBLISHED_SQL).format(
            publication=_table(PUBLICATION_TABLE),
            order_layers=_order_layers_table(),
            outcomes=_table(OUTCOMES_TABLE),
            artifacts=_table(ARTIFACTS_TABLE),
        ),
        (order, list(_PUBLISHED_STATUSES)),
    )
    row = cursor.fetchone()
    if row is None:
        return None
    return LastPublishedRecord(
        artifact_sha256=row[0],
        message_fingerprint=row[1],
        origin=row[2],
        run_ts=row[3],
        status=row[4],
        published_at=None if row[5] is None else row[5].astimezone(timezone.utc),
    )


def read_artifact_order(cursor, *, artifact_sha256: str) -> str | None:
    """The order an archive hash was first recorded for, or ``None``."""

    digest = _require_sha256(artifact_sha256)
    cursor.execute(
        sql.SQL("SELECT order_id FROM {table} WHERE artifact_sha256 = %s").format(
            table=_table(ARTIFACTS_TABLE)
        ),
        (digest,),
    )
    row = cursor.fetchone()
    return None if row is None else row[0]


def read_owned_tables(cursor, *, order_id: str) -> tuple[str, ...]:
    """Every target table the order owns, sorted."""

    order = evidence._require_order_id(order_id)
    cursor.execute(
        sql.SQL(
            "SELECT target_table FROM {table} WHERE order_id = %s ORDER BY target_table"
        ).format(table=_order_layers_table()),
        (order,),
    )
    return tuple(row[0] for row in cursor.fetchall())


# ---------------------------------------------------------------------------
# Read-only inspection (D-173, D-168).
#
# ``show_audit.py`` renders these, and the batch report lists the staging
# leftovers. SELECT only, on the caller's cursor; identifiers are composed with
# ``sql.Identifier`` and a live table is counted only after ``to_regclass``
# finds it, so a dropped table is ``None``, never an error.
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class TableAuditView:
    """One table an order owns: its live exact row count (``None`` when the
    table is gone) and its newest publication marker time (``None`` when no
    marker names it)."""

    target_table: str
    owner_order_id: str
    source: str
    row_count: int | None
    published_at: datetime | None


@dataclass(frozen=True)
class OrderAuditView:
    """What the audit records say about one order (D-173)."""

    order_id: str
    last_run: RunOrderRecord | None
    last_published: LastPublishedRecord | None
    tables: tuple[TableAuditView, ...]


_OWNED_ROWS_SQL = (
    "SELECT target_table, source FROM {table} WHERE order_id = %s ORDER BY target_table"
)
_REGCLASS_SQL = "SELECT to_regclass(quote_ident(%s) || '.' || quote_ident(%s))"
_NEWEST_MARKER_SQL = "SELECT max(published_at) FROM {table} WHERE target_table = %s"


def _require_order_filter(order_ids) -> tuple[str, ...] | None:
    if order_ids is None:
        return None
    if not isinstance(order_ids, tuple):
        raise ValueError("order_ids must be a tuple or None")
    return tuple(sorted({evidence._require_order_id(order) for order in order_ids}))


def _audited_order_ids(cursor, run: str | None) -> tuple[str, ...]:
    if run is None:
        cursor.execute(
            sql.SQL("SELECT order_id FROM {table}").format(table=_table(ORDERS_TABLE))
        )
    else:
        cursor.execute(
            sql.SQL("SELECT DISTINCT order_id FROM {table} WHERE run_id = %s").format(
                table=_table(RUN_ORDERS_TABLE)
            ),
            (run,),
        )
    return tuple(sorted({row[0] for row in cursor.fetchall()}))


def _table_view(cursor, *, order_id: str, target_table: str, source: str,
                publish_schema: str) -> TableAuditView:
    cursor.execute(_REGCLASS_SQL, (publish_schema, target_table))
    row = cursor.fetchone()
    row_count = None
    if row is not None and row[0] is not None:
        cursor.execute(
            sql.SQL(_COUNT_SQL).format(
                relation=sql.Identifier(publish_schema, target_table)
            )
        )
        row_count = cursor.fetchone()[0]
    cursor.execute(
        sql.SQL(_NEWEST_MARKER_SQL).format(table=_table(PUBLICATION_TABLE)),
        (target_table,),
    )
    marker = cursor.fetchone()
    published_at = (
        None if marker is None or marker[0] is None else marker[0].astimezone(timezone.utc)
    )
    return TableAuditView(
        target_table=target_table,
        owner_order_id=order_id,
        source=source,
        row_count=row_count,
        published_at=published_at,
    )


def read_order_audit(
    cursor,
    *,
    order_ids: tuple[str, ...] | None,
    run_id: str | None,
    publish_schema: str,
) -> tuple[OrderAuditView, ...]:
    """The audit view of each order, sorted by order ID (D-173).

    With no order filter it covers every order in ``orders``, or, with
    ``run_id``, every order that run recorded. With ``run_id`` the last run is
    that run's row for the order (``None`` if it has none); without, it is the
    order's newest ``run_orders`` row. The last published delivery comes from
    ``read_last_published``. Each owned table's row count is an exact count of
    the live table in ``publish_schema``. Read only."""

    orders = _require_order_filter(order_ids)
    run = _optional(run_id, _require_run_id)
    schema = staging._identifier(publish_schema)
    if orders is None:
        orders = _audited_order_ids(cursor, run)

    views = []
    for order in orders:
        runs = read_run_orders(cursor, order_id=order, run_id=run)
        last_run = runs[-1] if runs else None
        last_published = read_last_published(cursor, order_id=order)
        cursor.execute(
            sql.SQL(_OWNED_ROWS_SQL).format(table=_order_layers_table()), (order,)
        )
        owned = sorted(cursor.fetchall())
        tables = tuple(
            _table_view(
                cursor,
                order_id=order,
                target_table=target,
                source=source,
                publish_schema=schema,
            )
            for target, source in owned
        )
        views.append(
            OrderAuditView(
                order_id=order,
                last_run=last_run,
                last_published=last_published,
                tables=tables,
            )
        )
    return tuple(views)


# ---------------------------------------------------------------------------
# The baseline completion check's snapshot (D-183, D-186, D-187).
#
# One row per owned table: its live OID, its newest publication marker and the
# row count the load recorded for that marker. The count comes from
# ``staging_validation`` (the marker table has no row count), joined on the
# marker's own (run_ts, manifest_digest, target_table). Nothing is counted: the
# exact count of the largest table takes seconds, so the check compares the
# recorded count with the reader's catalogue estimate instead.
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class CompletionTableAudit:
    """One table an order owns, as the completion check needs it. ``live_oid``
    is ``None`` when no ordinary table of that name exists in the publish
    schema; the marker fields are ``None`` when no marker names the table;
    ``loaded_row_count`` is ``None`` when the newest marker has no
    ``staging_validation`` row."""

    target_table: str
    source: str
    live_oid: int | None
    marker_oid: int | None
    marker_run_ts: str | None
    loaded_row_count: int | None


@dataclass(frozen=True)
class CompletionOrderAudit:
    """What the audit records say about one order for the completion check."""

    order_id: str
    tables: tuple[CompletionTableAudit, ...]
    last_run: RunOrderRecord | None
    last_published: LastPublishedRecord | None


_COMPLETION_MARKER_SQL = (
    "SELECT p.run_ts, p.table_oid, v.row_count FROM {publication} p "
    "LEFT JOIN {validation} v ON v.run_ts = p.run_ts "
    "AND v.manifest_digest = p.manifest_digest "
    "AND v.target_table = p.target_table "
    "WHERE p.target_table = %s "
    "ORDER BY p.published_at DESC, p.recorded_at DESC, p.run_ts DESC LIMIT 1"
)


def _completion_table(cursor, *, target_table: str, source: str,
                      publish_schema: str) -> CompletionTableAudit:
    cursor.execute(_STAGING_OID_SQL, (publish_schema, target_table))
    live = cursor.fetchone()
    cursor.execute(
        sql.SQL(_COMPLETION_MARKER_SQL).format(
            publication=_table(PUBLICATION_TABLE),
            validation=_table(STAGING_VALIDATION_TABLE),
        ),
        (target_table,),
    )
    marker = cursor.fetchone()
    return CompletionTableAudit(
        target_table=target_table,
        source=source,
        live_oid=None if live is None else int(live[0]),
        marker_oid=None if marker is None else int(marker[1]),
        marker_run_ts=None if marker is None else marker[0],
        loaded_row_count=(
            None if marker is None or marker[2] is None else int(marker[2])
        ),
    )


def read_completion_audit(
    cursor, *, order_ids: tuple[str, ...], publish_schema: str
) -> tuple[CompletionOrderAudit, ...]:
    """The completion snapshot of each order, sorted by order ID (D-183).

    Per order: every owned table (sorted) with its source, the live OID of an
    ordinary table of that name in ``publish_schema``, its newest publication
    marker (by published_at, then recorded_at, then run_ts) and the loaded
    row count recorded for that marker; the newest ``run_orders`` row and the
    last published delivery. Read only; no row is counted."""

    if not isinstance(order_ids, tuple):
        raise ValueError("order_ids must be a tuple")
    orders = _require_order_filter(order_ids)
    schema = staging._identifier(publish_schema)

    snapshots = []
    for order in orders:
        runs = read_run_orders(cursor, order_id=order)
        last_run = runs[-1] if runs else None
        last_published = read_last_published(cursor, order_id=order)
        cursor.execute(
            sql.SQL(_OWNED_ROWS_SQL).format(table=_order_layers_table()), (order,)
        )
        owned = sorted(cursor.fetchall())
        snapshots.append(
            CompletionOrderAudit(
                order_id=order,
                tables=tuple(
                    _completion_table(
                        cursor,
                        target_table=target,
                        source=source,
                        publish_schema=schema,
                    )
                    for target, source in owned
                ),
                last_run=last_run,
                last_published=last_published,
            )
        )
    return tuple(snapshots)


# Ordinary tables with a target-table-shaped name only: any other name could
# not pass the report's validator, so it is never returned.
_STAGING_TABLES_SQL = (
    "SELECT c.relname, pg_total_relation_size(c.oid) "
    "FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
    "WHERE n.nspname = %s AND c.relkind = 'r' "
    "AND c.relname ~ '^[a-z][a-z0-9_]{0,62}$'"
)


def read_staging_tables(cursor, *, staging_schema: str) -> tuple[tuple[str, int], ...]:
    """Every ordinary table left in the staging schema with its total size in
    bytes, sorted by name (D-168). Read only; nothing is dropped."""

    schema = staging._identifier(staging_schema)
    cursor.execute(_STAGING_TABLES_SQL, (schema,))
    return tuple(sorted((row[0], int(row[1])) for row in cursor.fetchall()))


# D-261: the budget mode of the database disk gate. The statement needs only
# CONNECT on the database, so the loader's normal connection can run it. The
# server's disk is never measured through a shell-out from SQL, a superuser
# connection or an untrusted-language helper (REQUIREMENTS Out of Scope).
_DATABASE_SIZE_SQL = "SELECT pg_database_size(current_database())"


def _non_negative_int(value: object) -> int:
    """A closed check for a server-supplied byte count: a real non-negative
    ``int``, never a bool, a float, a string or ``None`` (D-260)."""

    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ReadFailed()
    return value


def read_database_size(cursor) -> int:
    """The current database's size in bytes (D-261). Read only.

    A missing row, ``None``, a bool, a non-integer or a negative value raises
    ``ReadFailed``: the caller treats a malformed size as unmeasurable and
    never guesses one. A driver error also becomes ``ReadFailed`` here, so the
    result is closed whether or not the cursor sits inside ``read_transaction``.
    """

    try:
        cursor.execute(_DATABASE_SIZE_SQL)
        row = cursor.fetchone()
    except psycopg.Error:
        raise ReadFailed() from None
    if row is None or len(row) != 1:
        raise ReadFailed()
    return _non_negative_int(row[0])


# D-262: system_stats mode. pg_sys_disk_info() belongs to the system_stats
# extension; EXECUTE on it is granted only to monitor_system_stats, and the
# loader joins that role only through vicmap-provision-db --enable-system-stats
# (D-267). The mount is matched exactly and a zero-size mount never counts, so
# the filter sits in the statement itself. The mount point is a bound
# parameter, never part of the text.
_DISK_INFO_SQL = (
    "SELECT free_space FROM pg_sys_disk_info() "
    "WHERE mount_point = %s AND total_space > 0"
)


def read_disk_info(cursor, *, mount_point: str) -> tuple[int, ...]:
    """The ``free_space`` of every nonzero-size row for ``mount_point`` (D-262).

    Read only, over the loader's own connection. Zero rows is an empty tuple:
    ``pg_sys_disk_info()`` returns nothing when ``/etc/mtab`` cannot be opened
    and skips many filesystem types, and the caller turns that into
    ``unmeasurable`` (RESEARCH Pitfall 9). A missing function or extension, a
    missing grant and any other driver error raise ``ReadFailed``, and so does
    a ``None``, bool, non-integer or negative value: the caller never guesses.
    No driver text and no mount point ever rides on the exception. Never
    a shell-out from SQL, a superuser connection or an untrusted-language
    helper (REQUIREMENTS Out of Scope).
    """

    if not isinstance(mount_point, str):
        raise ValueError("mount_point must be a string")
    try:
        cursor.execute(_DISK_INFO_SQL, (mount_point,))
        rows = cursor.fetchall()
    except psycopg.Error:
        raise ReadFailed() from None
    values: list[int] = []
    for row in rows:
        if len(row) != 1:
            raise ReadFailed()
        values.append(_non_negative_int(row[0]))
    return tuple(values)


# Review WR-03: the operator's explicit staging prune (prune_staging.py). The
# publication marker table is the one publish.py writes (D-78); its name is
# repeated here because publish.py imports this module.
_PUBLICATION_MARKER_TABLE = "publication"
_RUN_TS = re.compile(r"[0-9]{8}T[0-9]{6}Z")
_MARKER_SQL = "SELECT EXISTS (SELECT 1 FROM {table} WHERE target_table = %s AND run_ts = %s)"
_STAGING_OID_SQL = (
    "SELECT c.oid FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
    "WHERE n.nspname = %s AND c.relname = %s AND c.relkind = 'r'"
)


def _require_staging_run_ts(value) -> str:
    return _require_pattern(value, _RUN_TS, "run_ts")


def read_publication_markers(
    cursor, *, pairs: tuple[tuple[str, str], ...]
) -> frozenset[tuple[str, str]]:
    """The ``(target_table, run_ts)`` pairs that have at least one
    publication marker (D-78). Read only."""

    found: set[tuple[str, str]] = set()
    for target_table, run_ts in pairs:
        target = evidence._require_target_table(target_table)
        ts = _require_staging_run_ts(run_ts)
        cursor.execute(
            sql.SQL(_MARKER_SQL).format(table=_table(_PUBLICATION_MARKER_TABLE)),
            (target, ts),
        )
        row = cursor.fetchone()
        if row is not None and row[0] is True:
            found.add((target, ts))
    return frozenset(found)


def drop_stale_staging_table(
    cursor,
    *,
    staging_schema: str,
    staging_table: str,
    target_table: str,
    run_ts: str,
) -> bool:
    """Drop one stale staging table in the caller's write transaction.

    Re-checks everything under the table's own ACCESS EXCLUSIVE lock, so a
    concurrent ``publish_order.py`` either finished first (the table is gone
    from the staging schema, or its marker now exists) or waits:
    ``False``, nothing dropped, when the table is no longer an ordinary
    table in ``staging_schema``, was replaced, or now has a publication
    marker for ``(target_table, run_ts)``. Otherwise ``DROP TABLE`` with no
    CASCADE, so a dependent object makes it fail rather than spread, and
    ``True``. The name is the generated ``<target_table>_<run_ts>`` form and
    every identifier is composed with ``sql.Identifier``.
    """

    schema = staging._identifier(staging_schema)
    table = evidence._require_target_table(staging_table)
    target = evidence._require_target_table(target_table)
    ts = _require_staging_run_ts(run_ts)
    if table != f"{target}_{ts.casefold()}":
        raise ValueError("staging_table is not the generated name for this target and run")
    relation = sql.Identifier(schema, table)

    cursor.execute(_STAGING_OID_SQL, (schema, table))
    before = cursor.fetchone()
    if before is None:
        return False
    cursor.execute(
        sql.SQL("LOCK TABLE {relation} IN ACCESS EXCLUSIVE MODE").format(relation=relation)
    )
    cursor.execute(_STAGING_OID_SQL, (schema, table))
    after = cursor.fetchone()
    if after is None or after[0] != before[0]:
        return False
    cursor.execute(
        sql.SQL(_MARKER_SQL).format(table=_table(_PUBLICATION_MARKER_TABLE)), (target, ts)
    )
    marker = cursor.fetchone()
    if marker is None or marker[0] is not False:
        return False
    cursor.execute(sql.SQL("DROP TABLE {relation}").format(relation=relation))
    return True


# ---------------------------------------------------------------------------
# Adoption of legacy tables (D-118, D-120, D-121, D-122).
#
# A table that was published before ownership existed is live but unowned. The
# operator adopts it by hand: ``list_unowned_tables`` shows exact live facts,
# and ``adopt_table`` writes the ownership row and the adoption record only if
# those facts still hold under a lock. Adoption records ownership and what was
# observed, never that a run created the table.
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class AuditPolicy:
    """The connection and schema subset the adoption functions need: the same
    field names and checks as ``PublishPolicy`` for the fields it has, with no
    import of ``publish.py`` (``publish.py`` imports this module)."""

    host: str
    port: int
    dbname: str
    user: str
    publish_schema: str
    connect_timeout_seconds: int
    statement_timeout_seconds: int
    lock_timeout_seconds: int

    def __post_init__(self) -> None:
        staging._host(self.host)
        staging._bounded_integer(self.port, 1, 65535)
        staging._identifier(self.dbname)
        staging._identifier(self.user)
        staging._identifier(self.publish_schema)
        if self.publish_schema in staging._FORBIDDEN_SCHEMA_NAMES:
            raise ValueError("audit policy publish schema must not be public")
        staging._positive_integer(self.connect_timeout_seconds)
        staging._positive_integer(self.statement_timeout_seconds)
        staging._positive_integer(self.lock_timeout_seconds)
        if self.lock_timeout_seconds > self.statement_timeout_seconds:
            raise ValueError(
                "lock_timeout_seconds must not exceed statement_timeout_seconds"
            )


class ConnectionFailed(AuditFailure):
    """Could not connect, or could not set the session up."""

    code = "db_connection_failed"


class ReadFailed(AuditFailure):
    """A catalog or audit read failed, or a lock could not be taken in time."""

    code = "db_audit_read_failed"


class PrivilegeDenied(AuditFailure):
    """The loader role lacks a privilege the step needs, for example SHARE
    lock on a table it does not own (research A8). Nothing was written."""

    code = "db_audit_privilege_denied"


class GeometryUnconstrained(AuditFailure):
    """The table has a geometry column with no SRID constraint (``srid`` 0), so
    there is no SRID to record or re-check. Raised before any connection."""

    code = "adopt_geometry_unconstrained"


class RecordFailed(AuditFailure):
    """The ownership or adoption write failed. Nothing was committed."""

    code = "db_audit_record_failed"


def _open_session(policy: AuditPolicy, password: str, *, read_only: bool):
    """Connect and apply the timeouts, plus (for a read) a read-only
    repeatable-read default so every statement sees one snapshot. Any connect
    or setup failure becomes the one closed ``ConnectionFailed``; the driver's
    own text is discarded."""

    try:
        connection = psycopg.connect(
            host=policy.host,
            port=policy.port,
            dbname=policy.dbname,
            user=policy.user,
            password=password,
            connect_timeout=policy.connect_timeout_seconds,
        )
    except Exception:
        raise ConnectionFailed() from None

    try:
        with connection.cursor() as cursor:
            # SET rejects a bind parameter; both values are validated positive
            # integers, so composing them as a literal is as safe as a bind.
            cursor.execute(
                sql.SQL("SET statement_timeout = {}").format(
                    sql.Literal(policy.statement_timeout_seconds * 1000)
                )
            )
            cursor.execute(
                sql.SQL("SET lock_timeout = {}").format(
                    sql.Literal(policy.lock_timeout_seconds * 1000)
                )
            )
            if read_only:
                cursor.execute("SET default_transaction_read_only = on")
                cursor.execute("SET default_transaction_isolation = 'repeatable read'")
        connection.commit()
    except Exception:
        connection.close()
        raise ConnectionFailed() from None
    return connection


def _connect_for_read(policy: AuditPolicy, password: str):
    return _open_session(policy, password, read_only=True)


def _connect_for_write(policy: AuditPolicy, password: str):
    return _open_session(policy, password, read_only=False)


@contextlib.contextmanager
def _transaction(connection, failure: type[AuditFailure]):
    try:
        with connection.cursor() as cursor:
            yield cursor
        connection.commit()
    except BaseException as exc:
        with contextlib.suppress(Exception):
            connection.rollback()
        if isinstance(exc, psycopg.Error):
            # The driver's text never leaves this module.
            raise failure() from None
        raise
    finally:
        connection.close()


@contextlib.contextmanager
def write_transaction(policy: AuditPolicy, password: str):
    """One short audit write transaction for the batch (RESEARCH Pattern 11).
    Yields a cursor; commits when the body returns, rolls back on any
    exception. A driver error becomes ``RecordFailed``; anything else the body
    raises (an ``AuditFailure``, a ``ValueError``) propagates unchanged after
    the rollback. The connection is closed in every case."""

    with _transaction(_connect_for_write(policy, password), RecordFailed) as cursor:
        yield cursor


@contextlib.contextmanager
def read_transaction(policy: AuditPolicy, password: str):
    """A read-only, repeatable-read transaction: every statement in the body
    sees one snapshot. A driver error becomes ``ReadFailed``."""

    with _transaction(_connect_for_read(policy, password), ReadFailed) as cursor:
        yield cursor


# ---------------------------------------------------------------------------
# The batch's single-run database lock (D-171, BATCH-03).
#
# A session-level advisory lock on its own autocommit connection, held for the
# whole run. The server releases it when the session ends, so a killed batch
# leaves no stale lock to clean up. Autocommit keeps the session out of an open
# transaction while it idles. Nothing here ever releases, breaks or takes over
# a lock another session holds (PROHIB-35).
#
# Keepalives on both ends (review CR-01). The server-side settings decide when
# the server gives up on a silent client and releases the lock; they tolerate
# about six minutes of silence (60 s idle, then 10 probes 30 s apart), so a
# VPN stall, a re-key or a short laptop sleep does not drop the lock of a live
# run. The client-side libpq settings mirror that tolerance, and
# tcp_user_timeout turns a dead peer into a connection error after five
# minutes, so ``check_alive`` fails cleanly instead of blocking for the
# kernel's ~15-minute retransmission timeout. A vanished client (a power loss)
# keeps the session for the same six minutes; the file lock is the primary
# guard for that case (RESEARCH A1).
# ---------------------------------------------------------------------------

# classid 0x564D4150 is the ASCII bytes "VMAP", so this project's key is
# recognisable in pg_locks and does not collide with other advisory-lock users;
# objid 1 is the batch run. Tests pass their own key and never use this one.
BATCH_LOCK_KEY = (0x564D4150, 1)
_INT32_MIN = -(2**31)
_INT32_MAX = 2**31 - 1
_APPLICATION_NAME = re.compile(r"[A-Za-z0-9_]{1,63}")
_LOCK_KEEPALIVES = (
    ("tcp_keepalives_idle", 60),
    ("tcp_keepalives_interval", 30),
    ("tcp_keepalives_count", 10),
)
# libpq connection parameters for the lock connection's own socket.
_LOCK_CLIENT_KEEPALIVES = {
    "keepalives": 1,
    "keepalives_idle": 60,
    "keepalives_interval": 30,
    "keepalives_count": 10,
    "tcp_user_timeout": 300_000,
}
# The lock itself, not just a live socket: a two-int advisory lock appears in
# pg_locks with objsubid 2. The int4-to-oid cast keeps a negative key part's
# bit pattern, which is how pg_locks shows it.
_LOCK_HELD_SQL = (
    "SELECT EXISTS (SELECT 1 FROM pg_locks WHERE locktype = 'advisory' "
    "AND pid = pg_backend_pid() AND classid = %s::integer::oid "
    "AND objid = %s::integer::oid AND objsubid = 2 AND granted)"
)


# The check's probe: the same view without the holder's pid filter, so it sees
# a lock held by any session.
_LOCK_VISIBLE_SQL = (
    "SELECT EXISTS (SELECT 1 FROM pg_locks WHERE locktype = 'advisory' "
    "AND classid = %s::integer::oid "
    "AND objid = %s::integer::oid AND objsubid = 2 AND granted)"
)


class BatchLockHeld(AuditFailure):
    """Another session holds the batch lock: another run is in progress."""

    code = "batch_lock_held"


class BatchLockLost(AuditFailure):
    """The lock session has ended, so the lock is gone and another run could
    start. The run must stop."""

    code = "batch_lock_lost"


def _require_lock_key(key) -> tuple[int, int]:
    if not isinstance(key, tuple) or len(key) != 2:
        raise ValueError("lock key must be a (classid, objid) pair")
    for part in key:
        if (
            isinstance(part, bool)
            or not isinstance(part, int)
            or not _INT32_MIN <= part <= _INT32_MAX
        ):
            raise ValueError("lock key parts must be signed 32-bit integers")
    return key


class BatchLockSession:
    """The connection holding the batch lock. ``check_alive`` at each order
    boundary and before each stage and publish; ``close`` (idempotent) ends
    the session, which releases it."""

    def __init__(self, connection, key: tuple[int, int]) -> None:
        self._connection = connection
        self.key = key
        self._closed = False

    def check_alive(self) -> None:
        """``BatchLockLost`` unless this session still holds the lock.

        Reads ``pg_locks`` on the lock connection itself, so a live socket
        whose session no longer holds the lock is not mistaken for a held
        lock. Any driver error is a lost lock."""

        if self._closed:
            raise BatchLockLost()
        try:
            row = self._connection.execute(_LOCK_HELD_SQL, self.key).fetchone()
        except Exception:
            raise BatchLockLost() from None
        if row is None or row[0] is not True:
            raise BatchLockLost()

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        with contextlib.suppress(Exception):
            self._connection.close()

    def __enter__(self) -> "BatchLockSession":
        return self

    def __exit__(self, *exc_info) -> bool:
        self.close()
        return False


def acquire_batch_lock(
    policy: AuditPolicy,
    password: str,
    *,
    key=BATCH_LOCK_KEY,
    application_name: str = "vicmap_batch",
) -> BatchLockSession:
    """Open the lock connection and take ``pg_try_advisory_lock(classid,
    objid)`` without waiting. ``BatchLockHeld`` when another session has it;
    ``ConnectionFailed`` (no driver text) when the connection or its setup
    fails. ``application_name`` names the holder in ``pg_stat_activity``."""

    if not isinstance(policy, AuditPolicy):
        raise ValueError("policy must be an AuditPolicy")
    classid, objid = _require_lock_key(key)
    name = _require_pattern(application_name, _APPLICATION_NAME, "application_name")
    try:
        connection = psycopg.connect(
            host=policy.host,
            port=policy.port,
            dbname=policy.dbname,
            user=policy.user,
            password=password,
            connect_timeout=policy.connect_timeout_seconds,
            autocommit=True,
            application_name=name,
            **_LOCK_CLIENT_KEEPALIVES,
        )
    except Exception:
        raise ConnectionFailed() from None
    try:
        for setting, value in _LOCK_KEEPALIVES:
            # SET rejects a bind parameter; the names and values are constants.
            connection.execute(
                sql.SQL("SET {} = {}").format(sql.SQL(setting), sql.Literal(value))
            )
        row = connection.execute(
            "SELECT pg_try_advisory_lock(%s::integer, %s::integer)", (classid, objid)
        ).fetchone()
    except Exception:
        with contextlib.suppress(Exception):
            connection.close()
        raise ConnectionFailed() from None
    if row is None or row[0] is not True:
        with contextlib.suppress(Exception):
            connection.close()
        raise BatchLockHeld()
    return BatchLockSession(connection, (classid, objid))


def read_batch_lock_held(cursor, *, key=BATCH_LOCK_KEY) -> bool:
    """Whether any session holds the advisory lock ``key`` (D-190).

    A passive read of ``pg_locks``, which is not MVCC, so it may share a
    read-only snapshot; it never takes, releases or waits for a lock. Read
    only."""

    classid, objid = _require_lock_key(key)
    cursor.execute(_LOCK_VISIBLE_SQL, (classid, objid))
    row = cursor.fetchone()
    return row is not None and row[0] is True


_UNOWNED_SQL = (
    "SELECT c.oid, c.relname "
    "FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
    "WHERE n.nspname = %s "
    "AND c.relkind IN ('r', 'p') AND NOT c.relispartition "
    "AND NOT EXISTS (SELECT 1 FROM pg_depend d "
    "WHERE d.classid = 'pg_class'::regclass AND d.objid = c.oid AND d.deptype = 'e') "
    "AND c.relname ~ '^[a-z][a-z0-9_]{{0,62}}$' "
    "AND NOT EXISTS (SELECT 1 FROM {order_layers} o WHERE o.target_table = c.relname) "
    "ORDER BY c.relname"
)
_OID_SQL = (
    "SELECT c.oid FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
    "WHERE n.nspname = %s AND c.relname = %s"
)
_COUNT_SQL = "SELECT count(*) FROM {relation}"
_GEOMETRY_SQL = (
    "SELECT f_geometry_column, type, srid FROM geometry_columns "
    "WHERE f_table_schema = %s AND f_table_name = %s"
)
_COLUMNS_SQL = (
    "SELECT a.attname, format_type(a.atttypid, a.atttypmod), a.attnotnull "
    "FROM pg_attribute a "
    "WHERE a.attrelid = %s::oid AND a.attnum > 0 AND NOT a.attisdropped "
    "ORDER BY a.attnum"
)
_SEQUENCES_SQL = (
    "SELECT s.relname FROM pg_depend d JOIN pg_class s ON s.oid = d.objid "
    "WHERE d.refclassid = 'pg_class'::regclass AND d.classid = 'pg_class'::regclass "
    "AND d.refobjid = %s::oid AND d.deptype IN ('a', 'i') AND s.relkind = 'S'"
)
_VALIDATIONS_SQL = (
    "SELECT run_ts, manifest_digest, target_table, verdict, row_count "
    "FROM {table} WHERE target_table = ANY(%s)"
)
_ADOPT_LAYER_SQL = (
    "INSERT INTO {table} (target_table, order_id, source) "
    "VALUES (%s, %s, 'adoption') "
    "ON CONFLICT (target_table) DO NOTHING RETURNING order_id"
)
_ADOPTION_SQL = (
    "INSERT INTO {table} (target_table, order_id, table_oid, row_count, "
    "schema_digest, geometry_type, srid, suggested_order_id) "
    "VALUES (%s, %s, %s, %s, %s, %s, %s, %s) RETURNING adopted_at"
)


def _read_oid(cursor, *, schema: str, table: str) -> int | None:
    cursor.execute(_OID_SQL, (schema, table))
    row = cursor.fetchone()
    return row[0] if row else None


def _read_table_facts(
    cursor, *, schema: str, table: str, table_oid: int
) -> adoption.TableFacts:
    """The one reader of live table facts, used by both the listing and the
    in-transaction re-check, so the two can never disagree about what a fact
    is. The row count is an exact ``count(*)``: the planner's estimate is off
    by hundreds of rows and could never equal what the operator was shown."""

    cursor.execute(
        sql.SQL(_COUNT_SQL).format(relation=sql.Identifier(schema, table))
    )
    row_count = cursor.fetchone()[0]

    cursor.execute(_GEOMETRY_SQL, (schema, table))
    geometry = tuple(
        sorted(
            (
                adoption.GeometryColumn(column=row[0], geometry_type=row[1], srid=row[2])
                for row in cursor.fetchall()
            ),
            key=lambda column: column.column,
        )
    )

    cursor.execute(_COLUMNS_SQL, (table_oid,))
    columns = [(row[0], row[1], row[2]) for row in cursor.fetchall()]

    cursor.execute(_SEQUENCES_SQL, (table_oid,))
    sequence_names = tuple(sorted(row[0] for row in cursor.fetchall()))

    return adoption.TableFacts(
        target_table=table,
        table_oid=table_oid,
        row_count=row_count,
        geometry=geometry,
        schema_digest=adoption.schema_digest(columns),
        sequence_names=sequence_names,
    )


@dataclass(frozen=True)
class UnownedTable:
    """A live table with no ownership row: its exact facts, and every
    ``staging_validation`` row that names it."""

    facts: adoption.TableFacts
    validations: tuple[adoption.ValidationEvidence, ...]


def list_unowned_tables(policy: AuditPolicy, password: str) -> tuple[UnownedTable, ...]:
    """Every ordinary or partitioned, non-partition, non-extension table in the
    publish schema whose name has the target-table shape and that has no
    ``order_layers`` row (D-118, D-122), sorted by name.

    One read-only, repeatable-read connection: the listing is one consistent
    snapshot and issues no INSERT, LOCK, UPDATE or DELETE."""

    connection = _connect_for_read(policy, password)
    try:
        with connection.cursor() as cursor:
            cursor.execute(
                sql.SQL(_UNOWNED_SQL).format(order_layers=_order_layers_table()),
                (policy.publish_schema,),
            )
            candidates = [(row[0], row[1]) for row in cursor.fetchall()]
            facts = [
                _read_table_facts(
                    cursor,
                    schema=policy.publish_schema,
                    table=name,
                    table_oid=oid,
                )
                for oid, name in candidates
            ]
            validations: dict[str, list[adoption.ValidationEvidence]] = {}
            if candidates:
                cursor.execute(
                    sql.SQL(_VALIDATIONS_SQL).format(
                        table=_table(STAGING_VALIDATION_TABLE)
                    ),
                    ([name for _oid, name in candidates],),
                )
                for row in cursor.fetchall():
                    validations.setdefault(row[2], []).append(
                        adoption.ValidationEvidence(
                            run_ts=row[0],
                            manifest_digest=row[1],
                            target_table=row[2],
                            verdict=row[3],
                            row_count=row[4],
                        )
                    )
        return tuple(
            UnownedTable(
                facts=table_facts,
                validations=tuple(validations.get(table_facts.target_table, ())),
            )
            for table_facts in sorted(facts, key=lambda item: item.target_table)
        )
    except pg_errors.InsufficientPrivilege:
        raise PrivilegeDenied() from None
    except AuditFailure:
        raise
    except Exception:
        raise ReadFailed() from None
    finally:
        connection.close()


class AdoptionOutcome(str, Enum):
    ADOPTED = "adopted"
    CHANGED_SINCE_SHOWN = "changed_since_shown"
    ALREADY_OWNED = "already_owned"


@dataclass(frozen=True)
class AdoptionResult:
    """What ``adopt_table`` did. ``owner_order_id`` is set only for
    ``ALREADY_OWNED``."""

    outcome: AdoptionOutcome
    target_table: str
    owner_order_id: str | None


def adopt_table(
    policy: AuditPolicy,
    password: str,
    *,
    shown: adoption.TableFacts,
    order_id: str,
    suggested_order_id: str | None,
) -> AdoptionResult:
    """Adopt one unowned table for ``order_id`` in one write transaction
    (D-120, D-121).

    The operator's confirmation must happen before this call: no prompt may
    wait while the SHARE lock is held, because a queued ``DROP`` behind that
    lock stalls every new reader, QGIS included (research Pitfall 5). The
    transaction is only: ``LOCK TABLE ... IN SHARE MODE`` (writers and DROP
    wait, readers continue), a re-read of the OID, exact row count, geometry
    and schema digest under the lock, and two inserts.

    Any difference from ``shown`` (or the table being gone) rolls back, writes
    nothing and returns ``CHANGED_SINCE_SHOWN``. If the ownership insert
    conflicts, it rolls back and returns ``ALREADY_OWNED`` with the owner. It
    writes no marker that a run created the table: only ownership, and the
    facts observed under the lock."""

    if not isinstance(shown, adoption.TableFacts):
        raise ValueError("shown must be the TableFacts the operator was shown")
    if shown.has_unconstrained_srid:
        raise GeometryUnconstrained()
    order = evidence._require_order_id(order_id)
    suggested = (
        None
        if suggested_order_id is None
        else evidence._require_order_id(suggested_order_id)
    )
    table = shown.target_table
    schema = policy.publish_schema

    connection = _connect_for_write(policy, password)
    writing = False
    try:
        with connection.cursor() as cursor:
            try:
                cursor.execute(
                    sql.SQL("LOCK TABLE {relation} IN SHARE MODE").format(
                        relation=sql.Identifier(schema, table)
                    )
                )
            except pg_errors.UndefinedTable:
                connection.rollback()
                return AdoptionResult(AdoptionOutcome.CHANGED_SINCE_SHOWN, table, None)

            live_oid = _read_oid(cursor, schema=schema, table=table)
            if live_oid is None or live_oid != shown.table_oid:
                connection.rollback()
                return AdoptionResult(AdoptionOutcome.CHANGED_SINCE_SHOWN, table, None)
            live = _read_table_facts(
                cursor, schema=schema, table=table, table_oid=live_oid
            )
            if (
                live.row_count != shown.row_count
                or live.geometry != shown.geometry
                or live.schema_digest != shown.schema_digest
            ):
                connection.rollback()
                return AdoptionResult(AdoptionOutcome.CHANGED_SINCE_SHOWN, table, None)

            writing = True
            cursor.execute(
                sql.SQL(_ADOPT_LAYER_SQL).format(table=_order_layers_table()),
                (table, order),
            )
            if cursor.fetchone() is None:
                owner = read_owner(cursor, target_table=table)
                if owner is None:
                    raise AuditFailure()
                connection.rollback()
                return AdoptionResult(AdoptionOutcome.ALREADY_OWNED, table, owner)
            cursor.execute(
                sql.SQL(_ADOPTION_SQL).format(table=_table(ADOPTIONS_TABLE)),
                (
                    table,
                    order,
                    live.table_oid,
                    live.row_count,
                    live.schema_digest,
                    live.geometry_type,
                    live.srid,
                    suggested,
                ),
            )
            if cursor.fetchone() is None:
                raise AuditFailure()
        connection.commit()
        return AdoptionResult(AdoptionOutcome.ADOPTED, table, None)
    except pg_errors.InsufficientPrivilege:
        raise PrivilegeDenied() from None
    except Exception:
        # Everything else, the fail-closed branches above included: nothing
        # was committed, and the stage says whether a read or a write failed.
        raise (RecordFailed() if writing else ReadFailed()) from None
    finally:
        connection.close()
