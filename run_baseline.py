"""Fifth CLI: the read-only whole-Inbox inventory (D-98, D-103).

``run_baseline.py --inventory-only`` scans the entire Inbox once through the
unchanged ``GraphMailbox``, classifies every trusted order, and writes one
redacted ``reports/<UTC timestamp>/inventory.json``. It never downloads an
artifact and never touches a database (INV-06).

The flag is required for now (D-98): argparse refuses a bare invocation until
the batch-processing path exists and replaces the refusal with a
closed-vocabulary failure. The report is written only after the scan has
returned, so a Graph failure part-way through leaves no report directory
behind (D-102).
"""

from __future__ import annotations

import argparse
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Mapping

from read_mailbox import (
    AcquisitionFailure,
    InventoryRunConfig,
    load_inventory_config,
    validate_inventory_policy,
)
from vicmap_acquire.evidence import ReasonCode, SafeFailure, render_failure
from vicmap_acquire.graph import GraphFailure, GraphMailbox
from vicmap_acquire.inventory import InventoryPolicy, run_inventory
from vicmap_acquire.report import assemble_inventory_report, write_inventory_report


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def run_inventory_only(
    config: InventoryRunConfig,
    environ: Mapping[str, str],
    *,
    graph_factory: Callable[..., object] = GraphMailbox,
    clock: Callable[[], datetime] = _utc_now,
) -> Path:
    """Run the read-only inventory and return the written report path."""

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
        trusted_authserv_ids=config.trusted_authserv_ids,
    )
    result = run_inventory(graph, policy, reference_time=reference_time)
    report = assemble_inventory_report(
        result, fingerprint_hex_chars=config.fingerprint_hex_chars
    )
    return write_inventory_report(
        config.report_root, report, reference_time=reference_time
    )


def _render_failure_safely(event: SafeFailure) -> None:
    # A rendering fault (broken pipe, closed stderr) must never escape main.
    try:
        render_failure(event)
    except (KeyboardInterrupt, SystemExit):
        raise
    except Exception:
        pass


def main(
    argv: list[str] | None = None,
    *,
    graph_factory: Callable[..., object] = GraphMailbox,
    clock: Callable[[], datetime] = _utc_now,
    environ: Mapping[str, str] | None = None,
) -> int:
    parser = argparse.ArgumentParser(
        description="Inventory every Vicmap DataShare order in the mailbox (read-only)"
    )
    parser.add_argument("--config", type=Path, default=Path("vicmap.toml"))
    parser.add_argument(
        "--inventory-only",
        action="store_true",
        required=True,
        help="Scan the whole Inbox and write a report; download nothing.",
    )
    args = parser.parse_args(argv)

    try:
        config = load_inventory_config(args.config)
        run_inventory_only(
            config,
            os.environ if environ is None else environ,
            graph_factory=graph_factory,
            clock=clock,
        )
    except AcquisitionFailure as error:
        _render_failure_safely(error.failure)
        return 1
    except GraphFailure as error:
        _render_failure_safely(AcquisitionFailure(error.code).failure)
        return 1
    except (KeyboardInterrupt, SystemExit):
        raise
    except Exception:
        _render_failure_safely(SafeFailure(ReasonCode.INTERNAL_FAILURE))
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
