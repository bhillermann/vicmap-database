"""Redacted inventory report assembly and atomic timestamped write (D-100).

Mirrors ``vicmap_acquire.publish``'s ``assemble_summary``/``write_summary``
discipline exactly: every scalar written into the report is routed through
``evidence.py``'s closed-vocabulary validators, never a raw
``MessageRef``/``OrderInventory`` field copied directly into the dict
(RPT-03).
"""

from __future__ import annotations

import json
import os
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from vicmap_acquire import evidence, inventory


REPORT_FILENAME = "inventory.json"
REPORT_SCHEMA_VERSION = 1
# D-263: the batch report's own version since Phase 14 (database_free_space
# became an object and each order row gained database_space). It is a separate
# constant because inventory.json shares REPORT_SCHEMA_VERSION and did not change.
BATCH_REPORT_SCHEMA_VERSION = 2
# D-232 (makes D-222 achievable): every report file is created 0640 whatever the
# umask, so operators in the service group read reports/ without sudo. The
# content is closed-vocabulary with validated order IDs only (D-208, D-209); no
# secret ever lives in reports/. fchmod is immune to the umask and to mkstemp's
# 0600; the directories keep the process umask (the unit's UMask=0027: 0750).
REPORT_FILE_MODE = 0o640
# RPT-01b (Phase 9): the batch report, written beside inventory.json in the
# same report directory so adopt_tables.py still finds its inventory input.
BATCH_REPORT_FILENAME = "batch.json"
# load_status values for an order the run did not act on: filtered out by
# --order (D-157), or a --dry-run row (nothing runs).
NOT_SELECTED = "not_selected"
NOT_RUN = "not_run"
# last_published_delivery for an order the audit proves was never published.
NONE = "none"
_BATCH_MODES = frozenset({"batch", "dry_run"})

# RPT-01: fields later phases fill in (Phases 9/10) are an explicit literal
# now, so the report shape never changes when they arrive.
NOT_YET_KNOWN = "not_yet_known"
# D-107: the selected link's signed query could not be read.
UNPARSEABLE = "unparseable"
# RPT-03: a sender that cannot be displayed safely.
UNRENDERABLE_SENDER = "unrenderable_sender"


class InventoryReportWriteFailed(RuntimeError):
    """Closed report-write failure containing no source-controlled detail."""

    code = "inventory_report_write_failed"

    def __init__(self) -> None:
        super().__init__(self.code)


def report_directory_name(reference_time: datetime) -> str:
    """Return the UTC-formatted directory name for one report run (D-100)."""

    return reference_time.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")


def _render_sender(raw: object) -> str:
    """Render one sender for the report, or the literal ``unrenderable_sender``.

    RPT-03 / T-06-11: a sender is masked only when, after stripping, it is
    printable ASCII with exactly one ``@`` and a lowercased domain that
    fullmatches ``evidence._HOST`` (and does not end in a dot). Anything
    else -- non-ASCII, bidi controls, look-alike letters, blank or
    malformed values -- cannot be displayed as a look-alike of the trusted
    DataShare address and renders as a fixed literal instead.
    """

    if not isinstance(raw, str):
        return UNRENDERABLE_SENDER
    stripped = raw.strip()
    if not stripped or not all(0x21 <= ord(character) <= 0x7E for character in stripped):
        return UNRENDERABLE_SENDER
    if stripped.count("@") != 1:
        return UNRENDERABLE_SENDER
    domain = stripped.split("@", 1)[1]
    if domain.endswith(".") or evidence._HOST.fullmatch(domain.lower()) is None:
        return UNRENDERABLE_SENDER
    try:
        return evidence.mask_sender(stripped)
    except ValueError:
        return UNRENDERABLE_SENDER


def _render_message(
    message: "inventory.MessageRef",
    fingerprint_hex_chars: int,
    *,
    with_sender: bool,
) -> dict[str, object]:
    """The single place a ``MessageRef`` crosses the redaction boundary."""

    if not isinstance(message, inventory.MessageRef):
        raise ValueError("report message is not a MessageRef")
    row: dict[str, object] = {
        "message_fingerprint": evidence.fingerprint(
            message.graph_message_id, fingerprint_hex_chars
        ),
        "received_at": evidence._require_utc_timestamp(message.received_datetime_utc),
    }
    if with_sender:
        row["sender"] = _render_sender(message.sender)
    return row


def _note_row(
    note: "inventory.MessageNote", key: str, fingerprint_hex_chars: int
) -> dict[str, object]:
    row = _render_message(note.message, fingerprint_hex_chars, with_sender=False)
    return {
        key: note.note.value,
        "message_fingerprint": row["message_fingerprint"],
        "received_at": row["received_at"],
    }


def _sorted_notes(
    notes: "tuple[inventory.MessageNote, ...]", key: str, fingerprint_hex_chars: int
) -> list[dict[str, object]]:
    rows = [_note_row(note, key, fingerprint_hex_chars) for note in notes]
    rows.sort(key=lambda row: (row["received_at"], row["message_fingerprint"], row[key]))
    return rows


def _link_expires_at_row(order: "inventory.OrderInventory") -> object:
    """D-107: the estimated expiry, ``unparseable``, or ``not_applicable``."""

    if order.status == inventory.OrderStatus.DOWNLOADABLE:
        if order.link_expires_at is None:
            raise ValueError("a downloadable order must carry an estimated expiry")
        return evidence._require_utc_timestamp(order.link_expires_at)
    if order.status == inventory.OrderStatus.EXPIRED:
        if order.link_expires_at is None:
            return UNPARSEABLE
        return evidence._require_utc_timestamp(order.link_expires_at)
    return evidence.NOT_APPLICABLE


def _order_row(
    order: "inventory.OrderInventory", *, fingerprint_hex_chars: int
) -> dict[str, object]:
    if order.selected_message is None:
        selected: object = evidence.NOT_APPLICABLE
    else:
        selected = _render_message(
            order.selected_message, fingerprint_hex_chars, with_sender=True
        )
    return {
        "order_id": evidence._require_order_id(order.order_id),
        "status": order.status.value,
        "selected_message": selected,
        "link_expires_at": _link_expires_at_row(order),
        "fallback_used": order.fallback_used is True,
        "anomalies": _sorted_notes(order.anomalies, "reason", fingerprint_hex_chars),
        "notes": _sorted_notes(order.notes, "note", fingerprint_hex_chars),
        "message_counts": {
            "ready": evidence._require_count(order.ready_count),
            "confirmation": evidence._require_count(order.confirmation_count),
            "order_issue": evidence._require_count(order.order_issue_count),
        },
        "evidence_message": _render_message(
            order.evidence_message, fingerprint_hex_chars, with_sender=False
        ),
        "layers": NOT_YET_KNOWN,
        "target_tables": NOT_YET_KNOWN,
        "load_status": NOT_YET_KNOWN,
        "last_published_delivery": NOT_YET_KNOWN,
    }


def _operator_action_rows(
    orders: "tuple[inventory.OrderInventory, ...]", *, fingerprint_hex_chars: int
) -> list[dict[str, object]]:
    """RPT-02: one entry per (action, order_id), derived only from ``required_actions``."""

    seen: dict[tuple[str, str], dict[str, object]] = {}
    for order in orders:
        order_id = evidence._require_order_id(order.order_id)
        for action, message in inventory.required_actions(order):
            pair = (action.value, order_id)
            if pair in seen:
                continue
            rendered = _render_message(message, fingerprint_hex_chars, with_sender=False)
            seen[pair] = {
                "action": action.value,
                "order_id": order_id,
                "evidence_message_fingerprint": rendered["message_fingerprint"],
                "evidence_received_at": rendered["received_at"],
            }
    return [seen[pair] for pair in sorted(seen)]


def _informational_row(
    reference: "inventory.InformationalReference", *, fingerprint_hex_chars: int
) -> dict[str, object]:
    message = _render_message(reference.message, fingerprint_hex_chars, with_sender=True)
    return {
        "order_id": evidence._require_order_id(reference.order_id),
        "reason": reference.note.value,
        "sender": message["sender"],
        "received_at": message["received_at"],
        "message_fingerprint": message["message_fingerprint"],
    }


def _retention_days(retention: object) -> int:
    if (
        not isinstance(retention, timedelta)
        or retention <= timedelta(0)
        or retention % timedelta(days=1) != timedelta(0)
    ):
        raise ValueError("link_retention must be a positive whole number of days")
    return evidence._require_count(retention // timedelta(days=1))


def assemble_inventory_report(
    result: "inventory.InventoryResult", *, fingerprint_hex_chars: int
) -> dict[str, object]:
    """Assemble the redacted inventory report dict from one scan result.

    Every field is routed through ``evidence.py``'s safe-scalar validators
    -- no raw ``MessageRef``/``OrderInventory``/``InformationalReference``
    field is ever copied straight into the returned dict (RPT-03). A
    validator ``ValueError`` is deliberately not caught: an unsafe scalar
    aborts assembly so no partial or unsafe report is ever written.
    """

    orders = [
        _order_row(order, fingerprint_hex_chars=fingerprint_hex_chars)
        for order in sorted(result.orders, key=lambda order: order.order_id)
    ]
    informational = [
        _informational_row(reference, fingerprint_hex_chars=fingerprint_hex_chars)
        for reference in result.informational
    ]
    informational.sort(
        key=lambda row: (
            row["received_at"],
            row["message_fingerprint"],
            row["reason"],
            row["order_id"],
        )
    )
    operator_actions = _operator_action_rows(
        result.orders, fingerprint_hex_chars=fingerprint_hex_chars
    )
    status_counts = {status: 0 for status in inventory.OrderStatus}
    for order in result.orders:
        status_counts[order.status] += 1

    return {
        "report": "inventory",
        "schema_version": REPORT_SCHEMA_VERSION,
        "mode": "inventory_only",
        "scan_reference_time": evidence._require_utc_timestamp(result.reference_time),
        "expiry_margin_seconds": evidence._require_count(
            int(result.expiry_margin.total_seconds())
        ),
        "link_retention_days": _retention_days(result.link_retention),
        "messages_scanned": evidence._require_count(result.messages_scanned),
        "totals": {
            "orders": evidence._require_count(len(orders)),
            "downloadable": evidence._require_count(
                status_counts[inventory.OrderStatus.DOWNLOADABLE]
            ),
            "expired": evidence._require_count(
                status_counts[inventory.OrderStatus.EXPIRED]
            ),
            "no_ready_notification": evidence._require_count(
                status_counts[inventory.OrderStatus.NO_READY_NOTIFICATION]
            ),
            "order_issue": evidence._require_count(
                status_counts[inventory.OrderStatus.ORDER_ISSUE]
            ),
            "operator_actions": evidence._require_count(len(operator_actions)),
            "informational": evidence._require_count(len(informational)),
            # Review WR-05: a count only, never subjects or fingerprints.
            "allowlisted_unrecognised_subject": evidence._require_count(
                result.allowlisted_unrecognised_subject
            ),
        },
        "orders": orders,
        "operator_actions": operator_actions,
        "informational": informational,
        "collisions": NOT_YET_KNOWN,
    }


def _fsync_directory(directory: Path) -> None:
    """Fsync a directory entry after an atomic replace (D-104's durability leg).

    A private per-module copy of ``publish.py``'s own helper of the same
    name and shape, following the established per-module-copy convention
    rather than importing across modules for no contract reason. Any
    ``OSError`` is swallowed: the report write itself has already been
    durably replaced by the time this runs, and this call only strengthens
    durability, never correctness.
    """

    try:
        descriptor = os.open(directory, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(descriptor)
    except OSError:
        pass
    finally:
        try:
            os.close(descriptor)
        except OSError:
            pass


def write_inventory_report(
    report_root: Path, report: dict, *, reference_time: datetime
) -> Path:
    """Durably write ``report`` to ``report_root/<ts>/inventory.json`` (D-100/D-104).

    ``report_root`` is created with ``mkdir(parents=True, exist_ok=True)``;
    the timestamped run directory is created with ``mkdir(exist_ok=False)``
    so a run never shares or overwrites another run's directory. The file
    itself is written through the same same-directory temp-file -> flush ->
    fsync -> ``os.replace`` -> directory-fsync idiom ``publish.write_summary``
    uses. Any exception raises ``InventoryReportWriteFailed`` from ``None``;
    the temp file is best-effort unlinked first, so an interruption leaves
    no temp file behind.
    """

    report_root = Path(report_root)
    temp_path: Path | None = None
    run_directory: Path | None = None
    created_directory = False
    try:
        try:
            canonical = json.dumps(
                report, sort_keys=True, separators=(",", ":"), ensure_ascii=False
            )
            # Serializing unescaped means a non-ASCII leak would be visible in
            # the bytes rather than hidden behind escaping; refuse to write it.
            if not canonical.isascii():
                raise ValueError("report is not pure ASCII")
            report_root.mkdir(parents=True, exist_ok=True)
            run_directory = report_root / report_directory_name(reference_time)
            run_directory.mkdir(exist_ok=False)
            created_directory = True
            report_path = run_directory / REPORT_FILENAME
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=run_directory,
                prefix=".inventory.",
                suffix=".json.tmp",
                delete=False,
            ) as handle:
                temp_path = Path(handle.name)
                os.fchmod(handle.fileno(), REPORT_FILE_MODE)
                handle.write(canonical + "\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp_path, report_path)
            temp_path = None
            _fsync_directory(run_directory)
        finally:
            # Also runs for BaseException (KeyboardInterrupt): no temp file
            # is ever left behind.
            if temp_path is not None:
                try:
                    os.unlink(temp_path)
                except OSError:
                    pass
    except BaseException as error:
        # Remove only the directory this call created, and only if empty.
        # Sibling report directories are never listed, modified or deleted.
        if created_directory and run_directory is not None:
            try:
                run_directory.rmdir()
            except OSError:
                pass
        if isinstance(error, Exception):
            raise InventoryReportWriteFailed() from None
        raise
    return report_path


@dataclass(frozen=True)
class LastPublishedEntry:
    """RPT-01b: the newest published delivery of one order (Plan 09-09)."""

    artifact_sha256: str
    message_fingerprint: str
    run_ts: str
    published_at: datetime
    origin: str


@dataclass(frozen=True)
class BatchOrderEntry:
    """What one batch run knows about one scanned order.

    ``target_tables`` of ``None`` means not yet known. ``last_published`` is
    a ``LastPublishedEntry``, ``NONE`` or ``NOT_YET_KNOWN``. The download
    fields render as the order's ``download`` (``not_applicable`` when both
    are ``None``) and ``review_ack`` as the fingerprints acknowledged this run.
    """

    order_id: str
    planned_action: str
    load_status: str
    reason: str | None = None
    target_tables: tuple[str, ...] | None = None
    last_published: object = NOT_YET_KNOWN
    link_age_seconds: int | None = None
    download_result: str | None = None
    review_ack: tuple[str, ...] = ()
    database_space: "DatabaseSpaceRow | None" = None


@dataclass(frozen=True)
class DatabaseSpaceRow:
    """D-263: one order's database disk gate result, as the report shows it.

    Byte counts and closed strings only; a count the gate did not measure is
    ``None`` and renders ``not_applicable``. ``outcome`` is ``passed``,
    ``insufficient`` or ``unmeasurable``; ``kind`` is ``free`` or ``budget``.
    """

    outcome: str
    kind: str
    unpacked_bytes: int | None
    required_bytes: int | None
    measured_bytes: int | None


@dataclass(frozen=True)
class DatabaseFreeSpace:
    """D-263: the configured database disk check, as batch.json states it.

    The mode and its numeric settings only: never a path, a mount point, a
    host or a database name. ``None`` for a count the mode does not use.
    """

    mode: str = "off"
    multiple: int | None = None
    min_free_bytes: int | None = None
    max_database_bytes: int | None = None


# RPT-02b: one operator action per refused order, naming the table and both
# orders. The reasons are audit._REFUSAL_CODES' values (report.py may not
# import audit).
COLLISION_ACTION = "resolve_target_table_collision"
_OWNED_BY_OTHER_ORDER = "pub_target_owned_by_other_order"
_COLLISION_REASONS = frozenset(
    {"pub_target_unowned", _OWNED_BY_OTHER_ORDER, "pub_target_not_a_table"}
)
# D-263 (supersedes D-169's bare scalar): "not_checked" is now the kind of
# database_free_space mode off, and the database_space of an order when no
# check is configured.
DATABASE_FREE_SPACE_NOT_CHECKED = "not_checked"
# D-263: a check is configured but the order never reached the gate (a dry run,
# an order skipped or failed earlier, or a run stopped before it).
DATABASE_SPACE_NOT_REACHED = "not_reached"
# The report kind each mode produces; budget is never reported as free.
_KIND_BY_MODE = {
    "off": DATABASE_FREE_SPACE_NOT_CHECKED,
    "local": "free",
    "system_stats": "free",
    "budget": "budget",
}
_DATABASE_ROW_KINDS = frozenset({"free", "budget"})
# D-168: a leftover is a run folder, an unpacking temp folder, or a staging table.
_LEFTOVER_DIRECTORY_KINDS = frozenset({"run", "temp"})
_LEFTOVER_STAGING_TABLE = "staging_table"
_LEFTOVER_KINDS = _LEFTOVER_DIRECTORY_KINDS | {_LEFTOVER_STAGING_TABLE}
# Pitfall 8: an order with one of these statuses has its data loaded, so
# "supply a zip" is stale advice.
_ZIP_NO_LONGER_NEEDED = frozenset({"published", "recognised", "skipped_published"})
_DOWNLOADED = "downloaded"
_DOWNLOAD_RESULTS = evidence._REASON_CODE_VALUES | {_DOWNLOADED}


@dataclass(frozen=True)
class CollisionEntry:
    """RPT-02b: one order refused because a target table is not its to replace.

    ``owner_order_id`` is the owning order for ``pub_target_owned_by_other_order``
    and ``None`` for the other two reasons.
    """

    target_table: str
    order_id: str
    owner_order_id: str | None
    reason: str


@dataclass(frozen=True)
class DropFolderSummary:
    """What the run did with the operator drop folder (D-157, D-164)."""

    configured: bool
    accepted_count: int = 0
    refused_count: int = 0
    ignored_count: int = 0
    not_removed_order_ids: tuple[str, ...] = ()
    run_failed: bool = False


@dataclass(frozen=True)
class LeftoverEntry:
    """D-168: one leftover the operator may prune. A ``run`` or ``temp``
    directory carries ``order_id`` and ``run_ts``; a ``staging_table`` carries
    only ``staging_table``."""

    kind: str
    byte_count: int
    order_id: str | None = None
    run_ts: str | None = None
    staging_table: str | None = None


_RUN_TIMESTAMP_DIGITS = frozenset("0123456789")


def _require_run_timestamp(value: object) -> str:
    """``%Y%m%dT%H%M%SZ``: a run folder's own name."""

    if (
        not isinstance(value, str)
        or len(value) != 16
        or value[8] != "T"
        or value[15] != "Z"
        or not all(c in _RUN_TIMESTAMP_DIGITS for c in value[:8] + value[9:15])
    ):
        raise ValueError("run_ts is not a run timestamp")
    return value


def _last_published_row(value: object, fingerprint_hex_chars: int) -> object:
    if isinstance(value, str) and value in (NONE, NOT_YET_KNOWN):
        return value
    if not isinstance(value, LastPublishedEntry):
        raise ValueError("last_published is not a LastPublishedEntry, none or not_yet_known")
    sha = value.artifact_sha256
    if not isinstance(sha, str) or evidence._HEX_64.fullmatch(sha) is None:
        raise ValueError("artifact_sha256 must be 64 lowercase hex characters")
    return {
        "artifact_sha256_prefix": sha[:fingerprint_hex_chars],
        "message_fingerprint": evidence._require_fingerprint(
            value.message_fingerprint, fingerprint_hex_chars
        ),
        "run_ts": _require_run_timestamp(value.run_ts),
        "published_at": evidence._require_utc_timestamp(value.published_at),
        "origin": evidence._require_closed(
            value.origin, evidence._ARTIFACT_ORIGINS, "origin"
        ),
    }


_LOAD_STATUSES = evidence._BATCH_ORDER_STATUSES | {NOT_SELECTED, NOT_RUN}


def _database_free_space_row(value: DatabaseFreeSpace | None) -> dict[str, object]:
    """D-263: the ``database_free_space`` object. The mode picks the kind and
    the counts; a count the mode needs but lacks aborts assembly."""

    if value is None:
        value = DatabaseFreeSpace()
    if not isinstance(value, DatabaseFreeSpace):
        raise ValueError("database_free_space must be a DatabaseFreeSpace")
    mode = evidence._require_closed(
        value.mode, evidence._DATABASE_DISK_MODES, "database_disk mode"
    )
    row: dict[str, object] = {"mode": mode, "kind": _KIND_BY_MODE[mode]}
    if mode == "off":
        return row
    row["multiple"] = _require_database_count(value.multiple, "multiple")
    if mode == "budget":
        row["max_database_bytes"] = _require_database_count(
            value.max_database_bytes, "max_database_bytes"
        )
    else:
        row["min_free_bytes"] = _require_database_count(
            value.min_free_bytes, "min_free_bytes"
        )
    return row


def _require_database_count(value: object, name: str) -> int:
    if value is None:
        raise ValueError(f"{name} is required for this database disk mode")
    return evidence._require_count(value)


def _database_space_cell(
    space: DatabaseSpaceRow | None, database_mode: str
) -> str | dict[str, object]:
    """D-263: one order's ``database_space``."""

    if space is None:
        return (
            DATABASE_FREE_SPACE_NOT_CHECKED
            if database_mode == "off"
            else DATABASE_SPACE_NOT_REACHED
        )
    if not isinstance(space, DatabaseSpaceRow):
        raise ValueError("database_space must be a DatabaseSpaceRow")
    outcome = evidence._require_closed(
        space.outcome, evidence._DATABASE_SPACE_OUTCOMES, "database space outcome"
    )
    kind = evidence._require_closed(space.kind, _DATABASE_ROW_KINDS, "database space kind")
    if kind != _KIND_BY_MODE[database_mode]:
        raise ValueError("database space kind does not match the configured mode")
    cell: dict[str, object] = {"outcome": outcome, "kind": kind}
    for name in ("unpacked_bytes", "required_bytes", "measured_bytes"):
        count = getattr(space, name)
        cell[name] = (
            evidence.NOT_APPLICABLE if count is None else evidence._require_count(count)
        )
    return cell


def _batch_order_row(
    order: "inventory.OrderInventory",
    entry: BatchOrderEntry,
    *,
    fingerprint_hex_chars: int,
    database_mode: str = "off",
) -> dict[str, object]:
    if not isinstance(entry, BatchOrderEntry) or entry.order_id != order.order_id:
        raise ValueError("batch entry does not belong to this order")
    row = _order_row(order, fingerprint_hex_chars=fingerprint_hex_chars)
    if entry.target_tables is None:
        target_tables: object = NOT_YET_KNOWN
        layers: object = NOT_YET_KNOWN
    else:
        if not isinstance(entry.target_tables, tuple):
            raise ValueError("target_tables must be a tuple or None")
        target_tables = sorted(
            evidence._require_target_table(table) for table in entry.target_tables
        )
        layers = evidence._require_count(len(target_tables))
    row["planned_action"] = evidence._require_closed(
        entry.planned_action, evidence._BATCH_PLANNED_ACTIONS, "planned_action"
    )
    row["load_status"] = evidence._require_closed(
        entry.load_status, _LOAD_STATUSES, "load_status"
    )
    row["reason"] = (
        evidence.NOT_APPLICABLE
        if entry.reason is None
        else evidence._require_batch_reason(entry.reason)
    )
    row["target_tables"] = target_tables
    row["layers"] = layers
    row["last_published_delivery"] = _last_published_row(
        entry.last_published, fingerprint_hex_chars
    )
    row["download"] = _download_row(entry)
    row["review_ack"] = _review_ack_list(entry.review_ack, fingerprint_hex_chars)
    row["database_space"] = _database_space_cell(entry.database_space, database_mode)
    return row


def _require_bool(value: object, name: str) -> bool:
    if type(value) is not bool:
        raise ValueError(f"{name} must be a bool")
    return value


def _require_sequence(value: object, name: str) -> tuple:
    if not isinstance(value, (tuple, list)):
        raise ValueError(f"{name} must be a tuple or list")
    return tuple(value)


def _download_row(entry: BatchOrderEntry) -> object:
    """The order's download this run, or ``not_applicable`` if none was tried."""

    if entry.link_age_seconds is None and entry.download_result is None:
        return evidence.NOT_APPLICABLE
    return {
        "link_age_seconds": (
            evidence.NOT_APPLICABLE
            if entry.link_age_seconds is None
            else evidence._require_count(entry.link_age_seconds)
        ),
        "result": (
            evidence.NOT_APPLICABLE
            if entry.download_result is None
            else evidence._require_closed(
                entry.download_result, _DOWNLOAD_RESULTS, "download_result"
            )
        ),
    }


def _review_ack_list(value: object, fingerprint_hex_chars: int) -> list[str]:
    if not isinstance(value, tuple):
        raise ValueError("review_ack must be a tuple of fingerprints")
    return sorted(
        {evidence._require_fingerprint(item, fingerprint_hex_chars) for item in value}
    )


def _flagged_fingerprints(
    order: "inventory.OrderInventory", fingerprint_hex_chars: int
) -> set[str]:
    return {
        evidence.fingerprint(note.message.graph_message_id, fingerprint_hex_chars)
        for note in order.notes
        if note.note == inventory.InventoryNote.NEWER_UNAUTHENTICATED_MESSAGE
    }


def _collision_rows(
    collisions: object, scanned: set[str]
) -> list[dict[str, object]]:
    """RPT-02b: one row per (target table, refused order), sorted by table
    then order. Two orders refused on one table are two rows."""

    rows: dict[tuple[str, str], dict[str, object]] = {}
    for collision in _require_sequence(collisions, "collisions"):
        if not isinstance(collision, CollisionEntry):
            raise ValueError("collision is not a CollisionEntry")
        table = evidence._require_target_table(collision.target_table)
        order_id = evidence._require_order_id(collision.order_id)
        if order_id not in scanned:
            raise ValueError("a collision names an order the scan did not find")
        reason = evidence._require_closed(
            collision.reason, _COLLISION_REASONS, "collision reason"
        )
        if reason == _OWNED_BY_OTHER_ORDER:
            if collision.owner_order_id is None:
                raise ValueError("an owned-by-other-order collision needs its owner")
            owner: str = evidence._require_order_id(collision.owner_order_id)
            if owner == order_id:
                raise ValueError("an order cannot collide with itself")
        else:
            if collision.owner_order_id is not None:
                raise ValueError("only an owned-by-other-order collision has an owner")
            owner = evidence.NOT_APPLICABLE
        row = {
            "target_table": table,
            "order_id": order_id,
            "owner_order_id": owner,
            "reason": reason,
        }
        key = (table, order_id)
        if key in rows and rows[key] != row:
            raise ValueError("two different collisions for one table and order")
        rows[key] = row
    return [rows[key] for key in sorted(rows)]


def _batch_operator_actions(
    result: "inventory.InventoryResult",
    entries: Mapping[str, BatchOrderEntry],
    *,
    mode: str,
    collisions: list[dict[str, object]],
    fingerprint_hex_chars: int,
) -> list[dict[str, object]]:
    """The scan's operator actions without the stale ones (batch mode only,
    Pitfall 8), then one ``resolve_target_table_collision`` per collision.

    ``supply_zip`` is dropped for an order whose data is loaded; the
    newer-unauthenticated review is dropped when every flagged message of the
    order was acknowledged this run, which is exactly when the hold clears.
    """

    rows = _operator_action_rows(
        result.orders, fingerprint_hex_chars=fingerprint_hex_chars
    )
    if mode == "batch":
        orders = {order.order_id: order for order in result.orders}
        kept = []
        for row in rows:
            entry = entries[row["order_id"]]
            if (
                row["action"] == inventory.OperatorAction.SUPPLY_ZIP.value
                and entry.load_status in _ZIP_NO_LONGER_NEEDED
            ):
                continue
            if row["action"] == (
                inventory.OperatorAction.REVIEW_NEWER_UNAUTHENTICATED_MESSAGE.value
            ):
                flagged = _flagged_fingerprints(
                    orders[row["order_id"]], fingerprint_hex_chars
                )
                acknowledged = set(
                    _review_ack_list(entry.review_ack, fingerprint_hex_chars)
                )
                if flagged and flagged <= acknowledged:
                    continue
            kept.append(row)
        rows = kept
    for collision in collisions:
        rows.append({"action": COLLISION_ACTION, **collision})
    return rows


def _drop_folder_row(summary: object) -> object:
    if summary is None:
        return NOT_YET_KNOWN
    if not isinstance(summary, DropFolderSummary):
        raise ValueError("drop_folder is not a DropFolderSummary")
    configured = _require_bool(summary.configured, "configured")
    run_failed = _require_bool(summary.run_failed, "run_failed")
    counts = {
        "accepted_count": evidence._require_count(summary.accepted_count),
        "refused_count": evidence._require_count(summary.refused_count),
        "ignored_count": evidence._require_count(summary.ignored_count),
    }
    not_removed = sorted(
        {
            evidence._require_order_id(order_id)
            for order_id in _require_sequence(
                summary.not_removed_order_ids, "not_removed_order_ids"
            )
        }
    )
    if not configured and (any(counts.values()) or not_removed or run_failed):
        raise ValueError("an unconfigured drop folder has nothing to report")
    return {
        "configured": configured,
        **counts,
        "not_removed_order_ids": not_removed,
        "run_failed": run_failed,
    }


def _leftovers_row(leftovers: object) -> object:
    """D-168: leftover run folders and staging tables, with sizes and totals."""

    if leftovers is None:
        return NOT_YET_KNOWN
    directories: list[dict[str, object]] = []
    tables: list[dict[str, object]] = []
    for leftover in _require_sequence(leftovers, "leftovers"):
        if not isinstance(leftover, LeftoverEntry):
            raise ValueError("leftover is not a LeftoverEntry")
        kind = evidence._require_closed(leftover.kind, _LEFTOVER_KINDS, "leftover kind")
        size = evidence._require_count(leftover.byte_count)
        if kind == _LEFTOVER_STAGING_TABLE:
            if leftover.order_id is not None or leftover.run_ts is not None:
                raise ValueError("a staging-table leftover has no order or run")
            tables.append(
                {
                    "name": evidence._require_target_table(leftover.staging_table),
                    "byte_count": size,
                }
            )
        else:
            if leftover.staging_table is not None:
                raise ValueError("a directory leftover has no staging table")
            directories.append(
                {
                    "order_id": evidence._require_order_id(leftover.order_id),
                    "run_ts": _require_run_timestamp(leftover.run_ts),
                    "kind": kind,
                    "byte_count": size,
                }
            )
    directories.sort(key=lambda row: (row["order_id"], row["run_ts"], row["kind"]))
    tables.sort(key=lambda row: row["name"])
    return {
        "run_directories": directories,
        "staging_tables": tables,
        "totals": {
            "run_directories": evidence._require_count(len(directories)),
            "run_directory_bytes": evidence._require_count(
                sum(row["byte_count"] for row in directories)
            ),
            "staging_tables": evidence._require_count(len(tables)),
            "staging_table_bytes": evidence._require_count(
                sum(row["byte_count"] for row in tables)
            ),
        },
    }


def assemble_batch_report(
    result: "inventory.InventoryResult",
    *,
    mode: str,
    run_id: str,
    entries: Mapping[str, BatchOrderEntry],
    fingerprint_hex_chars: int,
    collisions: "tuple[CollisionEntry, ...] | list[CollisionEntry] | None" = None,
    drop_folder: DropFolderSummary | None = None,
    leftovers: "tuple[LeftoverEntry, ...] | list[LeftoverEntry] | None" = None,
    database_free_space: DatabaseFreeSpace | None = None,
) -> dict[str, object]:
    """Assemble the redacted batch report (RPT-01b, RPT-02b) from one scan
    and the run's per-order entries.

    It is the inventory report's scan fields and order rows, with each
    order's four ``not_yet_known`` fields filled from its entry where the
    run knows them, plus its planned action, load status, reason, download
    and review acknowledgements. Every scanned order needs exactly one entry.

    ``collisions``, ``drop_folder`` and ``leftovers`` left as ``None`` render
    ``not_yet_known``; nothing is guessed. A batch-mode report drops stale
    operator actions (Pitfall 8), and every mode appends one
    ``resolve_target_table_collision`` action per collision.
    ``database_free_space`` is an object naming the configured check's mode
    and kind (``None`` renders mode ``off``), and each order row carries its
    gate result in ``database_space`` (D-263).

    Every scalar passes an ``evidence`` validator or a closed-set check; a
    ``ValueError`` aborts assembly, so no partial or unsafe report is ever
    written (RPT-03).
    """

    if mode not in _BATCH_MODES or not isinstance(mode, str):
        raise ValueError("mode must be batch or dry_run")
    run_id = evidence._require_report_directory(run_id)
    scanned = {order.order_id for order in result.orders}
    if set(entries) != scanned or len(scanned) != len(result.orders):
        raise ValueError("every scanned order needs exactly one batch entry")

    inventory_report = assemble_inventory_report(
        result, fingerprint_hex_chars=fingerprint_hex_chars
    )
    free_space_row = _database_free_space_row(database_free_space)
    orders = [
        _batch_order_row(
            order,
            entries[order.order_id],
            fingerprint_hex_chars=fingerprint_hex_chars,
            database_mode=str(free_space_row["mode"]),
        )
        for order in sorted(result.orders, key=lambda order: order.order_id)
    ]
    collision_rows = (
        [] if collisions is None else _collision_rows(collisions, scanned)
    )
    operator_actions = _batch_operator_actions(
        result,
        entries,
        mode=mode,
        collisions=collision_rows,
        fingerprint_hex_chars=fingerprint_hex_chars,
    )
    totals: dict[str, object] = {"orders": evidence._require_count(len(orders))}
    for status in sorted(_LOAD_STATUSES):
        totals[status] = evidence._require_count(
            sum(1 for row in orders if row["load_status"] == status)
        )
    totals["operator_actions"] = evidence._require_count(len(operator_actions))
    totals["collisions"] = (
        NOT_YET_KNOWN
        if collisions is None
        else evidence._require_count(len(collision_rows))
    )

    return {
        "report": "batch",
        "schema_version": BATCH_REPORT_SCHEMA_VERSION,
        "mode": mode,
        "run_id": run_id,
        "scan_reference_time": inventory_report["scan_reference_time"],
        "expiry_margin_seconds": inventory_report["expiry_margin_seconds"],
        "link_retention_days": inventory_report["link_retention_days"],
        "messages_scanned": inventory_report["messages_scanned"],
        "totals": totals,
        "orders": orders,
        "operator_actions": operator_actions,
        "informational": inventory_report["informational"],
        "collisions": NOT_YET_KNOWN if collisions is None else collision_rows,
        "drop_folder": _drop_folder_row(drop_folder),
        "leftovers": _leftovers_row(leftovers),
        "database_free_space": free_space_row,
    }


def write_batch_report(report_directory: Path, report: dict) -> Path:
    """Durably write ``report`` as ``batch.json`` in an existing report
    directory (the one ``write_inventory_report`` just created).

    The same canonical JSON and ASCII refusal as the inventory report, a
    same-directory temp file, flush and fsync, then ``os.link`` as the one
    commit point, so an existing ``batch.json`` is never replaced. Any fault
    raises ``InventoryReportWriteFailed`` after removing this call's own
    temp file; the directory and its inventory.json are left as they are.
    """

    report_directory = Path(report_directory)
    report_path = report_directory / BATCH_REPORT_FILENAME
    temp_path: Path | None = None
    try:
        try:
            canonical = json.dumps(
                report, sort_keys=True, separators=(",", ":"), ensure_ascii=False
            )
            if not canonical.isascii():
                raise ValueError("report is not pure ASCII")
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=report_directory,
                prefix=".batch.",
                suffix=".json.tmp",
                delete=False,
            ) as handle:
                temp_path = Path(handle.name)
                os.fchmod(handle.fileno(), REPORT_FILE_MODE)
                handle.write(canonical + "\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.link(temp_path, report_path)
            _fsync_directory(report_directory)
        finally:
            if temp_path is not None:
                try:
                    os.unlink(temp_path)
                except OSError:
                    pass
    except Exception:
        raise InventoryReportWriteFailed() from None
    return report_path


# RPT-04 (Phase 10): the completion report, written beside inventory.json in
# the same report directory so adopt_tables.py still finds its inventory input
# (D-188). report.py may not import completion, so the entries are plain
# frozen dataclasses defined here and filled by completion.py.
COMPLETION_REPORT_FILENAME = "completion.json"
COMPLETION_REPORT_SCHEMA_VERSION = 1
_NOT_RUN = "not_run"


@dataclass(frozen=True)
class CompletionReaderEntry:
    """What the reader login proved about one table (D-184)."""

    select_ok: bool
    failure: str | None
    spatial: bool
    spatial_row_count: int | None
    write_denied: bool | None


@dataclass(frozen=True)
class CompletionTableEntry:
    """One owned table: its ledger facts, reader proof and row estimate."""

    target_table: str
    source: str
    marker: bool
    live_table: bool
    oid_matches: bool | None
    loaded_row_count: int | None
    reader: CompletionReaderEntry | None
    estimate: str
    reltuples: int | None


@dataclass(frozen=True)
class CompletionOrderEntry:
    """The verdict for one in-scope order, as completion.json records it."""

    order_id: str
    scan_status: str
    completion: str
    reason: str
    action: str | None
    notes: tuple[str, ...]
    reader_login: str
    last_run_id: str | None
    last_run_status: str | None
    last_run_reason: str | None
    last_published_run_ts: str | None
    last_published_origin: str | None
    last_published_fingerprint: str | None
    collision_target_table: str | None
    collision_owner_order_id: str | None
    tables: tuple[CompletionTableEntry, ...]


_COMPLETION_IN_SCOPE_STATUSES = frozenset(
    {inventory.OrderStatus.DOWNLOADABLE, inventory.OrderStatus.EXPIRED}
)
_COMPLETION_INFORMATIONAL_ORDER_STATUSES = frozenset(
    {inventory.OrderStatus.NO_READY_NOTIFICATION, inventory.OrderStatus.ORDER_ISSUE}
)


def _require_bool(value: object, name: str) -> bool:
    if type(value) is not bool:
        raise ValueError(f"{name} must be a bool")
    return value


def _optional_scalar(value: object, validate):
    return evidence.NOT_APPLICABLE if value is None else validate(value)


def _completion_reader_row(entry: object) -> object:
    if entry is None:
        return _NOT_RUN
    if not isinstance(entry, CompletionReaderEntry):
        raise ValueError("reader is not a CompletionReaderEntry")
    return {
        "select_ok": _require_bool(entry.select_ok, "select_ok"),
        "failure": _optional_scalar(
            entry.failure,
            lambda value: evidence._require_closed(
                value, evidence._COMPLETION_READER_FAILURES, "failure"
            ),
        ),
        "spatial": _require_bool(entry.spatial, "spatial"),
        "spatial_row_count": _optional_scalar(
            entry.spatial_row_count, evidence._require_count
        ),
        "write_denied": _optional_scalar(
            entry.write_denied, lambda value: _require_bool(value, "write_denied")
        ),
    }


def _completion_table_row(entry: object) -> dict[str, object]:
    if not isinstance(entry, CompletionTableEntry):
        raise ValueError("table is not a CompletionTableEntry")
    return {
        "target_table": evidence._require_target_table(entry.target_table),
        "source": evidence._require_closed(
            entry.source, evidence._OWNERSHIP_SOURCES, "source"
        ),
        "marker": _require_bool(entry.marker, "marker"),
        "live_table": _require_bool(entry.live_table, "live_table"),
        "oid_matches": _optional_scalar(
            entry.oid_matches, lambda value: _require_bool(value, "oid_matches")
        ),
        "loaded_row_count": _optional_scalar(
            entry.loaded_row_count, evidence._require_count
        ),
        "reader": _completion_reader_row(entry.reader),
        "estimate": {
            "state": evidence._require_closed(
                entry.estimate, evidence._COMPLETION_ESTIMATE_STATES, "estimate"
            ),
            "reltuples": _optional_scalar(entry.reltuples, evidence._require_count),
        },
    }


def _completion_order_row(
    entry: object, *, fingerprint_hex_chars: int
) -> dict[str, object]:
    if not isinstance(entry, CompletionOrderEntry):
        raise ValueError("order is not a CompletionOrderEntry")
    completion = evidence._require_closed(
        entry.completion, evidence._COMPLETION_RESULTS, "completion"
    )
    reason = evidence._require_closed(
        entry.reason, evidence._COMPLETION_REASONS, "reason"
    )
    action = _optional_scalar(
        entry.action,
        lambda value: evidence._require_closed(
            value, evidence._COMPLETION_ACTIONS, "action"
        ),
    )
    if (completion == "complete") != (reason == "complete") or (
        (completion == "complete") != (action == evidence.NOT_APPLICABLE)
    ):
        raise ValueError("completion, reason and action disagree")
    if not isinstance(entry.notes, tuple):
        raise ValueError("notes must be a tuple")
    notes = [
        evidence._require_closed(note, evidence._COMPLETION_NOTES, "note")
        for note in entry.notes
    ]
    if len(set(notes)) != len(notes):
        raise ValueError("notes must be unique")

    if entry.last_run_status is None:
        if entry.last_run_id is not None or entry.last_run_reason is not None:
            raise ValueError("last_run fields need a last_run_status")
        last_run: object = NONE
    else:
        last_run = {
            "run_id": evidence._require_report_directory(entry.last_run_id),
            "status": evidence._require_closed(
                entry.last_run_status, evidence._BATCH_ORDER_STATUSES, "last_run_status"
            ),
            "reason": _optional_scalar(
                entry.last_run_reason, evidence._require_batch_reason
            ),
        }
    if entry.last_published_run_ts is None:
        if (
            entry.last_published_origin is not None
            or entry.last_published_fingerprint is not None
        ):
            raise ValueError("last_published fields need a last_published_run_ts")
        last_published: object = NONE
    else:
        last_published = {
            "run_ts": _require_run_timestamp(entry.last_published_run_ts),
            "origin": evidence._require_closed(
                entry.last_published_origin, evidence._ARTIFACT_ORIGINS, "origin"
            ),
            "message_fingerprint": _optional_scalar(
                entry.last_published_fingerprint,
                lambda value: evidence._require_fingerprint(
                    value, fingerprint_hex_chars
                ),
            ),
        }
    if entry.collision_target_table is None:
        if entry.collision_owner_order_id is not None:
            raise ValueError("a collision owner needs a collision target table")
        collision: object = evidence.NOT_APPLICABLE
    else:
        collision = {
            "target_table": evidence._require_target_table(
                entry.collision_target_table
            ),
            "owner_order_id": _optional_scalar(
                entry.collision_owner_order_id, evidence._require_order_id
            ),
        }
    if not isinstance(entry.tables, tuple):
        raise ValueError("tables must be a tuple")
    tables = sorted(
        (_completion_table_row(table) for table in entry.tables),
        key=lambda row: row["target_table"],
    )
    return {
        "order_id": evidence._require_order_id(entry.order_id),
        "scan_status": evidence._require_closed(
            entry.scan_status, evidence._COMPLETION_SCAN_STATUSES, "scan_status"
        ),
        "completion": completion,
        "reason": reason,
        "action": action,
        "notes": sorted(notes),
        "reader_login": evidence._require_closed(
            entry.reader_login, evidence._COMPLETION_READER_LOGINS, "reader_login"
        ),
        "last_run": last_run,
        "last_published": last_published,
        "collision": collision,
        "tables": tables,
    }


def assemble_completion_report(
    result: "inventory.InventoryResult",
    *,
    run_id: str,
    entries: "tuple[CompletionOrderEntry, ...]",
    tolerance_percent: int,
    fingerprint_hex_chars: int,
) -> dict[str, object]:
    """Assemble the redacted completion report dict (RPT-04, D-185).

    Every scalar is routed through an ``evidence`` validator or a closed set
    (RPT-03); a ``ValueError`` is deliberately not caught, so an unsafe value
    writes nothing. It raises when the entries' order IDs differ from the scan's
    downloadable and expired order IDs, so no in-scope order can be omitted,
    merged or invented (PROHIB-44).
    """

    in_scope = {}
    for order in result.orders:
        if type(order.status) is not inventory.OrderStatus:
            raise ValueError("scan order status is not an OrderStatus")
        if order.status in _COMPLETION_IN_SCOPE_STATUSES:
            in_scope[order.order_id] = order.status.value
    entry_ids = sorted(entry.order_id for entry in entries)
    if entry_ids != sorted(in_scope):
        raise ValueError("completion entries do not match the in-scope orders")
    rows = [
        _completion_order_row(entry, fingerprint_hex_chars=fingerprint_hex_chars)
        for entry in sorted(entries, key=lambda entry: entry.order_id)
    ]
    for row in rows:
        if row["scan_status"] != in_scope[row["order_id"]]:
            raise ValueError("completion entry scan_status disagrees with the scan")

    informational_orders = sorted(
        (
            {"order_id": evidence._require_order_id(order.order_id), "scan_status": order.status.value}
            for order in result.orders
            if order.status in _COMPLETION_INFORMATIONAL_ORDER_STATUSES
        ),
        key=lambda row: row["order_id"],
    )
    references = []
    for reference in result.informational:
        if not isinstance(reference.note, inventory.InventoryNote):
            raise ValueError("informational note is not an InventoryNote")
        references.append(
            {
                "order_id": evidence._require_order_id(reference.order_id),
                "reason": reference.note.value,
            }
        )
    references.sort(key=lambda row: (row["order_id"], row["reason"]))

    complete = sum(1 for row in rows if row["completion"] == "complete")
    incomplete = len(rows) - complete
    # Review WR-01: allowlisted mail the scan could not classify means it may
    # have missed an order, so the report is never "complete" while it is above
    # zero, and the cause is named by one scan-wide action.
    unrecognised_subject = evidence._require_count(
        result.allowlisted_unrecognised_subject
    )
    by_reason = {reason: 0 for reason in sorted(evidence._COMPLETION_REASONS)}
    for row in rows:
        by_reason[row["reason"]] += 1
    operator_actions = sorted(
        (
            {"action": row["action"], "order_id": row["order_id"]}
            for row in rows
            if row["completion"] == "incomplete"
        ),
        key=lambda row: (row["action"], row["order_id"]),
    )
    return {
        "report": "completion",
        "schema_version": COMPLETION_REPORT_SCHEMA_VERSION,
        "run_id": evidence._require_report_directory(run_id),
        "scan_reference_time": evidence._require_utc_timestamp(result.reference_time),
        "result": (
            "complete"
            if rows and incomplete == 0 and unrecognised_subject == 0
            else "incomplete"
        ),
        "scan_action": (
            evidence.NOT_APPLICABLE
            if unrecognised_subject == 0
            else evidence._require_closed(
                "review_unclassified_mail",
                evidence._COMPLETION_SCAN_ACTIONS,
                "scan_action",
            )
        ),
        "row_estimate_tolerance_percent": evidence._require_count(tolerance_percent),
        "totals": {
            "orders": len(rows),
            "complete": complete,
            "incomplete": incomplete,
            "informational": len(informational_orders),
            "untrusted_references": len(references),
            "unclassified_mail": unrecognised_subject,
            "by_reason": by_reason,
        },
        "orders": rows,
        "informational": {
            "orders": informational_orders,
            "untrusted_references": references,
        },
        "operator_actions": operator_actions,
    }


def write_completion_report(report_directory: Path, report: dict) -> Path:
    """Durably write ``report`` as ``completion.json`` in an existing report
    directory (the one ``write_inventory_report`` just created).

    The same canonical JSON and ASCII refusal as the batch report, a
    same-directory temp file, flush and fsync, then ``os.link`` as the one
    commit point, so an existing ``completion.json`` is never replaced. Any
    fault raises ``InventoryReportWriteFailed`` after removing this call's own
    temp file; the directory and its inventory.json are left as they are.
    """

    report_directory = Path(report_directory)
    report_path = report_directory / COMPLETION_REPORT_FILENAME
    temp_path: Path | None = None
    try:
        try:
            canonical = json.dumps(
                report, sort_keys=True, separators=(",", ":"), ensure_ascii=False
            )
            if not canonical.isascii():
                raise ValueError("report is not pure ASCII")
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=report_directory,
                prefix=".completion.",
                suffix=".json.tmp",
                delete=False,
            ) as handle:
                temp_path = Path(handle.name)
                os.fchmod(handle.fileno(), REPORT_FILE_MODE)
                handle.write(canonical + "\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.link(temp_path, report_path)
            _fsync_directory(report_directory)
        finally:
            if temp_path is not None:
                try:
                    os.unlink(temp_path)
                except OSError:
                    pass
    except Exception:
        raise InventoryReportWriteFailed() from None
    return report_path
