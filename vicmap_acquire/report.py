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
from datetime import datetime, timedelta, timezone
from pathlib import Path

from vicmap_acquire import evidence, inventory


REPORT_FILENAME = "inventory.json"
REPORT_SCHEMA_VERSION = 1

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
