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
from datetime import datetime, timezone
from pathlib import Path

from vicmap_acquire import evidence, inventory


REPORT_FILENAME = "inventory.json"
REPORT_SCHEMA_VERSION = 1


class InventoryReportWriteFailed(RuntimeError):
    """Closed report-write failure containing no source-controlled detail."""

    code = "inventory_report_write_failed"

    def __init__(self) -> None:
        super().__init__(self.code)


def report_directory_name(reference_time: datetime) -> str:
    """Return the UTC-formatted directory name for one report run (D-100)."""

    return reference_time.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")


def _selected_message_row(
    selected_message: "inventory.MessageRef | None", *, fingerprint_hex_chars: int
) -> dict[str, object] | str:
    if selected_message is None:
        return evidence.NOT_APPLICABLE
    return {
        "message_fingerprint": evidence.fingerprint(
            selected_message.graph_message_id, fingerprint_hex_chars
        ),
        "received_at": evidence._require_utc_timestamp(
            selected_message.received_datetime_utc
        ),
    }


def _link_expires_at_row(order: "inventory.OrderInventory") -> object:
    if order.selected_message is None:
        return evidence.NOT_APPLICABLE
    if order.link_expires_at is None:
        return "unparseable"
    return evidence._require_utc_timestamp(order.link_expires_at)


def _order_row(
    order: "inventory.OrderInventory", *, fingerprint_hex_chars: int
) -> dict[str, object]:
    return {
        "order_id": evidence._require_order_id(order.order_id),
        "status": order.status.value,
        "selected_message": _selected_message_row(
            order.selected_message, fingerprint_hex_chars=fingerprint_hex_chars
        ),
        "link_expires_at": _link_expires_at_row(order),
    }


def _informational_row(
    reference: "inventory.InformationalReference", *, fingerprint_hex_chars: int
) -> dict[str, object]:
    return {
        "order_id": evidence._require_order_id(reference.order_id),
        "reason": reference.note.value,
        "received_at": evidence._require_utc_timestamp(
            reference.message.received_datetime_utc
        ),
        "message_fingerprint": evidence.fingerprint(
            reference.message.graph_message_id, fingerprint_hex_chars
        ),
    }


def assemble_inventory_report(
    result: "inventory.InventoryResult", *, fingerprint_hex_chars: int
) -> dict[str, object]:
    """Assemble the redacted inventory report dict from one scan result.

    Every field is routed through ``evidence.py``'s safe-scalar validators
    -- no raw ``MessageRef``/``OrderInventory``/``InformationalReference``
    field is ever copied straight into the returned dict (RPT-03).
    """

    orders = [
        _order_row(order, fingerprint_hex_chars=fingerprint_hex_chars)
        for order in result.orders
    ]
    informational = [
        _informational_row(reference, fingerprint_hex_chars=fingerprint_hex_chars)
        for reference in result.informational
    ]

    return {
        "report": "inventory",
        "schema_version": REPORT_SCHEMA_VERSION,
        "mode": "inventory_only",
        "scan_reference_time": evidence._require_utc_timestamp(result.reference_time),
        "expiry_margin_seconds": evidence._require_count(
            int(result.expiry_margin.total_seconds())
        ),
        "messages_scanned": evidence._require_count(result.messages_scanned),
        "orders": orders,
        "informational": informational,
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
    try:
        canonical = json.dumps(
            report, sort_keys=True, separators=(",", ":"), ensure_ascii=False
        )
        report_root.mkdir(parents=True, exist_ok=True)
        run_directory = report_root / report_directory_name(reference_time)
        run_directory.mkdir(exist_ok=False)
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
    except Exception:
        if temp_path is not None:
            try:
                os.unlink(temp_path)
            except OSError:
                pass
        raise InventoryReportWriteFailed() from None
    return report_path
