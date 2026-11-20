"""Fifth CLI: the whole-Inbox inventory and the batch (D-98, D-103).

Two modes behind one command:

- ``run_baseline.py --inventory-only`` scans the entire Inbox once through
  the unchanged ``GraphMailbox``, classifies every trusted order, and writes
  one redacted ``reports/<UTC timestamp>/inventory.json``. It never
  downloads an artifact and never touches a database (INV-06).
- Without the flag it is the batch (Phase 9, D-98): ``--dry-run`` reports
  each order's planned action and changes nothing; ``--order <ID>``
  (repeatable) limits a real run to the named orders. The batch library,
  ``vicmap_acquire.batch``, is imported lazily inside ``main`` and only on
  this path, so the inventory-only process still loads no download,
  database or process code. The batch runs only with a runtime from
  ``batch_runtime_factory``; until Plan 09-08 supplies the locked, audited
  production runtime, a batch invocation without one still refuses with
  ``batch_processing_not_implemented`` before reading any config or
  touching the filesystem.

The inventory report is written only after the scan has returned, so a Graph failure
part-way through leaves no report directory behind (D-102). ``ingest_zip.py``
reuses ``scan_inventory`` as its fresh evidence and never reads a report from
disk (D-139). Exit 0 means the
scan and the report write both succeeded, however many orders need operator
action (D-103); a failed write is a hard failure (D-104). Stdout carries only
the one ``inventory_report_written`` event and stderr only failure events.
"""

from __future__ import annotations

import argparse
import os
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Mapping

from vicmap_acquire.config import (
    AcquisitionFailure,
    InventoryRunConfig,
    load_inventory_config,
    validate_inventory_policy,
)
from vicmap_acquire.evidence import (
    ReasonCode,
    SafeFailure,
    SuccessEvent,
    render_failure,
    render_success,
)
from vicmap_acquire.graph import GraphFailure, GraphMailbox
from vicmap_acquire.inventory import InventoryPolicy, InventoryResult, run_inventory
from vicmap_acquire.report import (
    InventoryReportWriteFailed,
    assemble_inventory_report,
    write_inventory_report,
)
from vicmap_acquire.subjects import _ORDER_ID_PATTERN


@dataclass(frozen=True)
class InventoryRunOutcome:
    """What one successful inventory-only run produced (counts, never rows)."""

    report_path: Path
    scan_reference_time: datetime
    order_count: int
    operator_action_count: int
    informational_count: int


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def scan_inventory(
    config: InventoryRunConfig,
    environ: Mapping[str, str],
    *,
    graph_factory: Callable[..., object] = GraphMailbox,
    clock: Callable[[], datetime] = _utc_now,
) -> InventoryResult:
    """Validate, read the clock once, build the graph once, scan; write nothing.

    The returned ``InventoryResult.reference_time`` is that one clock
    reading. ``ingest_zip.py`` calls this as its fresh, authenticated
    evidence, so acceptance never rests on a report file on disk (D-139).
    """

    validate_inventory_policy(config)
    reference_time = clock()
    graph = graph_factory(
        credentials=environ,
        mailbox_address=config.mailbox,
        folder_name=config.folder,
    )
    policy = InventoryPolicy(
        allowed_senders=config.allowed_senders,
        required_authentication_results=config.required_authentication_results,
        allow_order_id_mismatch=config.allow_order_id_mismatch,
        expiry_margin=timedelta(seconds=config.expiry_margin_seconds),
        link_retention=timedelta(days=config.link_retention_days),
        allowed_hosts=config.allowed_hosts,
        allowed_url_prefixes=config.allowed_url_prefixes,
        trusted_authserv_ids=config.trusted_authserv_ids,
    )
    return run_inventory(graph, policy, reference_time=reference_time)


def run_inventory_only(
    config: InventoryRunConfig,
    environ: Mapping[str, str],
    *,
    graph_factory: Callable[..., object] = GraphMailbox,
    clock: Callable[[], datetime] = _utc_now,
) -> InventoryRunOutcome:
    """Run the read-only inventory and report what was written.

    The clock is read exactly once (inside ``scan_inventory``): that instant
    is the scan reference time and the source of the report directory name.
    """

    result = scan_inventory(config, environ, graph_factory=graph_factory, clock=clock)
    report = assemble_inventory_report(
        result, fingerprint_hex_chars=config.fingerprint_hex_chars
    )
    report_path = write_inventory_report(
        config.report_root, report, reference_time=result.reference_time
    )
    totals = report["totals"]
    return InventoryRunOutcome(
        report_path=report_path,
        scan_reference_time=result.reference_time,
        order_count=totals["orders"],
        operator_action_count=totals["operator_actions"],
        informational_count=totals["informational"],
    )


def _render_failure_safely(event: SafeFailure) -> None:
    # A rendering fault (broken pipe, closed stderr) must never escape main.
    try:
        render_failure(event)
    except (KeyboardInterrupt, SystemExit):
        raise
    except Exception:
        pass


_ORDER_ID = re.compile(_ORDER_ID_PATTERN)


def main(
    argv: list[str] | None = None,
    *,
    graph_factory: Callable[..., object] = GraphMailbox,
    clock: Callable[[], datetime] = _utc_now,
    environ: Mapping[str, str] | None = None,
    batch_runtime_factory: Callable[..., object] | None = None,
) -> int:
    parser = argparse.ArgumentParser(
        description="Inventory or process every Vicmap DataShare order in the mailbox"
    )
    parser.add_argument("--config", type=Path, default=Path("vicmap.toml"))
    parser.add_argument(
        "--inventory-only",
        action="store_true",
        help="Scan the whole Inbox and write a report; download nothing.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Batch: report each order's planned action; download and load nothing.",
    )
    parser.add_argument(
        "--order",
        action="append",
        metavar="ORDER_ID",
        help="Batch: process only this order (repeatable); never bypasses eligibility.",
    )
    args = parser.parse_args(argv)
    for order_id in args.order or ():
        if _ORDER_ID.fullmatch(order_id) is None:
            parser.error("--order must be a six-character order ID")
    if args.inventory_only and (args.dry_run or args.order):
        parser.error("--inventory-only cannot be combined with --dry-run or --order")

    if not args.inventory_only:
        if batch_runtime_factory is None:
            # D-98: until the locked, audited production runtime exists
            # (Plan 09-08), refuse before any config read, graph
            # construction or filesystem access. Never silently run inventory.
            _render_failure_safely(
                SafeFailure(ReasonCode.BATCH_PROCESSING_NOT_IMPLEMENTED)
            )
            return 1
        # Lazy: only the batch path loads the batch library (INV-06).
        from vicmap_acquire import batch

        scan_environ = os.environ if environ is None else environ
        try:
            runtime = batch_runtime_factory(
                args.config, scan_environ, graph_factory=graph_factory, clock=clock
            )
        except AcquisitionFailure as error:
            _render_failure_safely(error.failure)
            return 1
        except (KeyboardInterrupt, SystemExit):
            raise
        except Exception:
            _render_failure_safely(SafeFailure(ReasonCode.INTERNAL_FAILURE))
            return 1
        return batch.run_batch(
            runtime,
            batch.BatchOptions(
                dry_run=args.dry_run, order_filter=tuple(args.order or ())
            ),
            clock=clock,
        )

    try:
        config = load_inventory_config(args.config)
        outcome = run_inventory_only(
            config,
            os.environ if environ is None else environ,
            graph_factory=graph_factory,
            clock=clock,
        )
        # Rendered only after the report is durably written (D-100); a
        # rendering fault falls through to internal_failure below.
        render_success(
            SuccessEvent.inventory_report_written(
                report_directory=outcome.report_path.parent.name,
                order_count=outcome.order_count,
                operator_action_count=outcome.operator_action_count,
                informational_count=outcome.informational_count,
                scan_reference_time=outcome.scan_reference_time,
            )
        )
    except AcquisitionFailure as error:
        _render_failure_safely(error.failure)
        return 1
    except GraphFailure as error:
        # D-102: graph_auth_failed, mailbox_access_failed or graph_scan_failed.
        _render_failure_safely(AcquisitionFailure(error.code).failure)
        return 1
    except InventoryReportWriteFailed:
        # D-104: the report is the deliverable.
        _render_failure_safely(SafeFailure(ReasonCode.INVENTORY_REPORT_WRITE_FAILED))
        return 1
    except (KeyboardInterrupt, SystemExit):
        raise
    except Exception:
        _render_failure_safely(SafeFailure(ReasonCode.INTERNAL_FAILURE))
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
