"""Read-only inspection of the durable audit records, one order at a time (D-173, OPS-01).

``show_audit.py --config vicmap.toml [--order ID ...] [--run TS]`` runs as the
loader role named in ``[database] user``, never as a superuser. It opens one
read-only, repeatable-read transaction (``audit.read_transaction``), so every
line it prints comes from one snapshot, and it issues only SELECT statements.
It writes nothing: no audit row, no file, no lock.

For each order it prints one ``audit_order_shown`` line (the last run's status
and reason, the last published zip's sha256 prefix and origin, the time it
was last published and how many tables it owns), then one ``audit_table_shown``
line per owned table (the owner, whether ownership came from a publish or an
adoption, the table's exact live row count, and its newest publication time).
The operator compares these with the tables in QGIS.

With no ``--order`` it shows every order the audit has recorded; with
``--run`` it shows the orders that run recorded, each with that run's row.

The one secret, the loader password, comes only from ``VICMAP_DB_PASSWORD``.
All output is closed-vocabulary and redacted: stdout carries only the two
success events and stderr only ``failure`` events. No DSN, password, host,
path, URL or message ID is ever printed (PROHIB-38).
"""

from __future__ import annotations

import argparse
import os
import re
from collections.abc import Mapping
from pathlib import Path

import read_mailbox
from vicmap_acquire import audit, evidence, staging
from vicmap_acquire.evidence import (
    ReasonCode,
    SafeFailure,
    SuccessEvent,
    render_failure,
    render_success,
)


# D-105: the measured DataShare order-ID shape.
_ORDER_ID_ARGUMENT = re.compile(r"[A-Z0-9]{6}")
_REASON_BY_CODE = {reason.value: reason for reason in ReasonCode}


def _reason_for(code: str) -> ReasonCode:
    return _REASON_BY_CODE.get(code, ReasonCode.INTERNAL_FAILURE)


def _render_failure_safely(event: SafeFailure) -> None:
    # A rendering fault (broken pipe, closed stderr) must never escape main.
    try:
        render_failure(event)
    except (KeyboardInterrupt, SystemExit):
        raise
    except Exception:
        pass


def _parse_args(argv):
    parser = argparse.ArgumentParser(
        description="Show the durable audit records of Vicmap orders (read only)"
    )
    parser.add_argument("--config", type=Path, default=Path("vicmap.toml"))
    parser.add_argument(
        "--order",
        action="append",
        default=None,
        help="Show only this order (six letters or digits). Repeatable.",
    )
    parser.add_argument(
        "--run",
        default=None,
        help="Show the orders one batch run recorded, by its report directory name.",
    )
    args = parser.parse_args(argv)
    for order_id in args.order or ():
        if _ORDER_ID_ARGUMENT.fullmatch(order_id) is None:
            parser.error("--order must be six uppercase letters or digits")
    if args.run is not None and evidence._REPORT_DIRECTORY_NAME.fullmatch(args.run) is None:
        parser.error("--run must be a report directory name")
    return args


def _order_event(view: audit.OrderAuditView, fingerprint_hex_chars: int) -> SuccessEvent:
    run = view.last_run
    published = view.last_published
    return SuccessEvent.audit_order_shown(
        order_id=view.order_id,
        last_run_id=None if run is None else run.run_id,
        last_status=None if run is None else run.status,
        last_reason=None if run is None else run.reason,
        artifact_sha256_prefix=(
            None
            if published is None
            else published.artifact_sha256[:fingerprint_hex_chars]
        ),
        artifact_origin=None if published is None else published.origin,
        last_published_at=None if published is None else published.published_at,
        table_count=len(view.tables),
        fingerprint_hex_chars=fingerprint_hex_chars,
    )


def _table_event(order_id: str, table: audit.TableAuditView) -> SuccessEvent:
    return SuccessEvent.audit_table_shown(
        order_id=order_id,
        target_table=table.target_table,
        owner_order_id=table.owner_order_id,
        source=table.source,
        row_count=table.row_count,
        published_at=table.published_at,
    )


def main(
    argv: list[str] | None = None,
    *,
    environ: Mapping[str, str] | None = None,
) -> int:
    args = _parse_args(argv)
    environ = os.environ if environ is None else environ
    try:
        run_config = read_mailbox.load_database_config(args.config)
        password = environ.get(staging.PASSWORD_ENV_VAR)
        if not password:
            raise read_mailbox.AcquisitionFailure("config_invalid")
        policy = audit.AuditPolicy(
            host=run_config.host,
            port=run_config.port,
            dbname=run_config.dbname,
            user=run_config.user,
            publish_schema=run_config.publish_schema,
            connect_timeout_seconds=run_config.connect_timeout_seconds,
            statement_timeout_seconds=run_config.statement_timeout_seconds,
            lock_timeout_seconds=run_config.lock_timeout_seconds,
        )
        n = run_config.fingerprint_hex_chars
        events: list[SuccessEvent] = []
        with audit.read_transaction(policy, password) as cursor:
            views = audit.read_order_audit(
                cursor,
                order_ids=None if args.order is None else tuple(args.order),
                run_id=args.run,
                publish_schema=policy.publish_schema,
            )
            # Every event is built (and validated) before anything is printed,
            # so a bad value never leaves half a listing on stdout.
            for view in views:
                events.append(_order_event(view, n))
                events.extend(_table_event(view.order_id, table) for table in view.tables)
        for event in events:
            render_success(event)
    except read_mailbox.AcquisitionFailure as error:
        _render_failure_safely(error.failure)
        return 1
    except audit.AuditFailure as error:
        _render_failure_safely(SafeFailure(_reason_for(error.code)))
        return 1
    except (KeyboardInterrupt, SystemExit):
        raise
    except Exception:
        _render_failure_safely(SafeFailure(ReasonCode.INTERNAL_FAILURE))
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
