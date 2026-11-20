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
