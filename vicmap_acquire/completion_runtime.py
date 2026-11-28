"""The production wiring of the baseline completion check (RPT-04, D-181).

``production_completion_runtime`` builds the ``completion.CompletionRuntime``
that ``check_baseline.py`` runs by default. It is read-only and takes no lock
of any kind: neither the batch's file lock nor its advisory lock. A batch lock
held by any session is seen by a passive probe and refuses the check with
``batch_lock_held`` rather than waiting (D-190). It never calls the batch's
own runtime builder.

- Both database passwords (the loader's and the reader's) come only from the
  environment and are required before any configuration is read, so a check
  can never read every ledger and then fail every reader login.
- The ledger reads run as the loader in one read-only transaction each
  (``audit.read_completion_audit``, ``audit.read_batch_lock_held``). The
  readability proof is a separate real login as the reader
  (``publish.verify_reader_tables``); the ledger alone never proves it.
- The O365 credential in ``environ`` is read-only but tenant-wide, not scoped
  to one mailbox. It is handed only to the graph factory, inside the scan.
- Building the runtime contacts nothing; every connection opens inside a seam.
- A closed audit failure becomes a ``CompletionFailure`` carrying the same
  code. A reader role that cannot log in is data, not a failure: it becomes a
  ``ReaderOutcome`` so the report still names every order.

All SQL stays in ``audit.py`` and ``publish.py``; this module names no driver.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Callable, Mapping

import read_mailbox
from vicmap_acquire import audit, completion, publish, staging
from vicmap_acquire.config import AcquisitionFailure, load_inventory_config


def _ledger(record: audit.CompletionOrderAudit) -> completion.OrderLedger:
    last_run = record.last_run
    last_published = record.last_published
    return completion.OrderLedger(
        order_id=record.order_id,
        tables=tuple(
            completion.TableLedger(
                target_table=table.target_table,
                source=table.source,
                live_oid=table.live_oid,
                marker_oid=table.marker_oid,
                marker_run_ts=table.marker_run_ts,
                loaded_row_count=table.loaded_row_count,
            )
            for table in record.tables
        ),
        last_run=(
            None
            if last_run is None
            else completion.RunSummary(
                run_id=last_run.run_id,
                status=last_run.status,
                reason=last_run.reason,
                target_table=last_run.target_table,
                owner_order_id=last_run.owner_order_id,
            )
        ),
        last_published=(
            None
            if last_published is None
            else completion.LastDelivery(
                run_ts=last_published.run_ts,
                origin=last_published.origin,
                message_fingerprint=last_published.message_fingerprint,
            )
        ),
    )


def _proof(proof: publish.ReaderTableProof) -> completion.TableReadProof:
    return completion.TableReadProof(
        target_table=proof.target_table,
        select_ok=proof.select_ok,
        failure=proof.failure,
        spatial=proof.spatial,
        spatial_row_count=proof.spatial_row_count,
        write_denied=proof.write_denied,
        reltuples=proof.reltuples,
    )


def production_completion_runtime(
    config_path: Path,
    environ: Mapping[str, str],
    *,
    graph_factory: Callable[..., object],
    clock: Callable[[], datetime],
    lock_key: tuple[int, int] = audit.BATCH_LOCK_KEY,
) -> completion.CompletionRuntime:
    """The read-only production runtime (D-181, D-182, D-184, D-190).

    Raises ``config_invalid`` when either password is missing or empty (before
    any configuration is read) or when the database policy is invalid,
    including a reader role equal to the loader. Contacts nothing, takes no
    lock and writes nothing until a seam is called. ``lock_key`` exists for
    tests, which pass a pid-derived key and never the production one."""

    # run_baseline imports lazily elsewhere; importing it at call time keeps
    # this module free of an import cycle and of any work at import time.
    import run_baseline

    loader_password = environ.get(staging.PASSWORD_ENV_VAR)
    reader_password = environ.get(publish.READER_PASSWORD_ENV_VAR)
    if (
        not isinstance(loader_password, str)
        or not loader_password
        or not isinstance(reader_password, str)
        or not reader_password
    ):
        raise AcquisitionFailure("config_invalid")

    config_path = Path(config_path)
    inventory_config = load_inventory_config(config_path)
    database_config = read_mailbox.load_database_config(config_path)

    try:
        timeouts = {
            "connect_timeout_seconds": database_config.connect_timeout_seconds,
            "statement_timeout_seconds": database_config.statement_timeout_seconds,
            "lock_timeout_seconds": database_config.lock_timeout_seconds,
        }
        connection = {
            "host": database_config.host,
            "port": database_config.port,
            "dbname": database_config.dbname,
            "user": database_config.user,
        }
        publish_policy = publish.PublishPolicy(
            **connection,
            staging_schema=database_config.staging_schema,
            publish_schema=database_config.publish_schema,
            target_srid=database_config.target_srid,
            reader_user=database_config.reader_user,
            **timeouts,
        )
        audit_policy = audit.AuditPolicy(
            **connection, publish_schema=database_config.publish_schema, **timeouts
        )
    except (ValueError, TypeError):
        raise AcquisitionFailure("config_invalid") from None

    def lock_held() -> bool:
        try:
            with audit.read_transaction(audit_policy, loader_password) as cursor:
                return audit.read_batch_lock_held(cursor, key=lock_key)
        except audit.AuditFailure as error:
            raise completion.CompletionFailure(error.code) from None

    def scan():
        return run_baseline.scan_inventory(
            inventory_config, environ, graph_factory=graph_factory, clock=clock
        )

    def read_orders(order_ids: tuple[str, ...]) -> tuple[completion.OrderLedger, ...]:
        try:
            with audit.read_transaction(audit_policy, loader_password) as cursor:
                records = audit.read_completion_audit(
                    cursor,
                    order_ids=tuple(order_ids),
                    publish_schema=audit_policy.publish_schema,
                )
        except audit.AuditFailure as error:
            raise completion.CompletionFailure(error.code) from None
        return tuple(_ledger(record) for record in records)

    def prove_tables(tables: tuple[str, ...]) -> completion.ReaderOutcome:
        try:
            proofs = publish.verify_reader_tables(
                publish_policy, reader_password=reader_password, tables=tuple(tables)
            )
        except publish.ReaderLoginRefused:
            # Review WR-03: only a login the server refused is the fact "the
            # reader cannot log in", and only that is recorded as data.
            return completion.ReaderOutcome(completion.ReaderLogin.FAILED, ())
        except publish.ReaderRoleUnavailable:
            # A network fault, connect timeout or exhausted connection slots
            # says nothing about the reader's access: fail closed with no
            # report rather than write a reason that was never established.
            raise completion.CompletionFailure("db_connection_failed") from None
        except publish.ReaderVerificationFailed as error:
            raise completion.CompletionFailure(error.code) from None
        return completion.ReaderOutcome(
            completion.ReaderLogin.OK, tuple(_proof(proof) for proof in proofs)
        )

    return completion.CompletionRuntime(
        report_root=inventory_config.report_root,
        fingerprint_hex_chars=inventory_config.fingerprint_hex_chars,
        lock_held=lock_held,
        scan=scan,
        read_orders=read_orders,
        prove_tables=prove_tables,
    )
