"""List, and only on request drop, stale staging tables (review WR-03, D-168).

``prune_staging.py --config vicmap.toml --older-than 24h [--yes]``

Every staging attempt stages into a fresh ``<target>_<run_ts>`` table, and
nothing in the batch ever drops one (D-168): a failed or interrupted run
leaves its tables in the staging schema, each a full copy of a layer plus
indexes on the database server. The batch report lists them; this is the
operator's tool for removing them. It is never run automatically.

Without ``--yes`` it only lists: one ``staging_table_reviewed`` line per
table in ``[database] staging_schema`` with what a drop would do, then one
``staging_prune_finished`` line. With ``--yes`` it drops each candidate and
prints its line as soon as it is dropped. A table is a candidate only when
its name is a generated staging name, no publication marker exists for its
``(target, run_ts)`` (a marked table that is still staged needs
investigating, not dropping) and its embedded timestamp is strictly older
than ``--older-than``, because a table staged by hand may still be waiting
for ``publish_order.py`` (``vicmap_acquire.staging_prune``).

Both batch locks are taken first, file lock then database lock, and held to
the end, so no batch run can be mid-stage; a running batch makes this refuse
with ``batch_lock_held``. Each drop runs in its own transaction and re-checks
the table and its marker under the table's own lock before ``DROP TABLE``
with no CASCADE. The first failed drop stops the run (exit 1).

It runs as the loader role named in ``[database] user``, which owns the
staging schema. The one secret, the loader password, comes only from
``VICMAP_DB_PASSWORD``. Output is closed-vocabulary and redacted: no DSN,
password, host or path is printed.
"""

from __future__ import annotations

import argparse
import os
import re
from collections.abc import Callable, Mapping
from datetime import datetime, timedelta, timezone
from pathlib import Path

import read_mailbox
from vicmap_acquire import audit, runlock, staging, staging_prune
from vicmap_acquire.evidence import (
    ReasonCode,
    SafeFailure,
    SuccessEvent,
    render_failure,
    render_success,
)


_OLDER_THAN = re.compile(r"([1-9][0-9]{0,5})([hd])")
_MIN_OLDER_THAN = timedelta(hours=1)
_MAX_OLDER_THAN = timedelta(days=3650)
_APPLICATION_NAME = "vicmap_prune"
_REASON_BY_CODE = {reason.value: reason for reason in ReasonCode}


class _PruneStopped(Exception):
    def __init__(self, failure: SafeFailure) -> None:
        super().__init__(failure.reason.value)
        self.failure = failure


def _render_failure_safely(event: SafeFailure) -> None:
    # A rendering fault (broken pipe, closed stderr) must never escape main.
    try:
        render_failure(event)
    except (KeyboardInterrupt, SystemExit):
        raise
    except Exception:
        pass


def _older_than(value: str) -> timedelta:
    match = _OLDER_THAN.fullmatch(value)
    if match is None:
        raise argparse.ArgumentTypeError("use hours or days, for example 24h or 7d")
    amount = int(match.group(1))
    delta = timedelta(hours=amount) if match.group(2) == "h" else timedelta(days=amount)
    if not _MIN_OLDER_THAN <= delta <= _MAX_OLDER_THAN:
        raise argparse.ArgumentTypeError("must be between 1h and 3650d")
    return delta


def _parse_args(argv):
    parser = argparse.ArgumentParser(
        description="List stale staging tables; drop them only with --yes"
    )
    parser.add_argument("--config", type=Path, default=Path("vicmap.toml"))
    parser.add_argument(
        "--older-than",
        type=_older_than,
        required=True,
        help="Only tables staged longer ago than this (for example 24h or 7d).",
    )
    parser.add_argument(
        "--yes",
        action="store_true",
        help="Drop the candidates. Without it nothing is changed.",
    )
    return parser.parse_args(argv)


def _review_event(verdict: staging_prune.StagingTableVerdict, disposition: str) -> SuccessEvent:
    return SuccessEvent.staging_table_reviewed(
        staging_table=verdict.staging_table,
        byte_count=verdict.byte_count,
        run_ts=verdict.run_ts,
        disposition=disposition,
    )


def _plan(policy, password, staging_schema, *, now, older_than):
    with audit.read_transaction(policy, password) as cursor:
        tables = audit.read_staging_tables(cursor, staging_schema=staging_schema)
        marked = audit.read_publication_markers(
            cursor, pairs=staging_prune.marker_pairs(tables)
        )
    return staging_prune.plan_prune(tables, marked=marked, now=now, older_than=older_than)


def _drop(policy, password, staging_schema, verdict) -> bool:
    try:
        with audit.write_transaction(policy, password) as cursor:
            return audit.drop_stale_staging_table(
                cursor,
                staging_schema=staging_schema,
                staging_table=verdict.staging_table,
                target_table=verdict.target_table,
                run_ts=verdict.run_ts,
            )
    except audit.AuditFailure as error:
        reason = (
            ReasonCode.DB_CONNECTION_FAILED
            if isinstance(error, audit.ConnectionFailed)
            else ReasonCode.DB_STAGING_DDL_FAILED
        )
        raise _PruneStopped(
            SafeFailure(reason, staging_table=verdict.staging_table)
        ) from None


def _prune(args, run_config, password, *, now) -> int:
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
    schema = run_config.staging_schema
    try:
        file_lock = runlock.acquire_run_lock(run_config.run_root)
    except runlock.RunLockHeld:
        raise _PruneStopped(SafeFailure(ReasonCode.BATCH_LOCK_HELD)) from None
    except runlock.RunLockUnavailable:
        raise _PruneStopped(SafeFailure(ReasonCode.BATCH_LOCK_UNAVAILABLE)) from None
    with file_lock:
        try:
            session = audit.acquire_batch_lock(
                policy, password, application_name=_APPLICATION_NAME
            )
        except audit.BatchLockHeld:
            raise _PruneStopped(SafeFailure(ReasonCode.BATCH_LOCK_HELD)) from None
        except audit.ConnectionFailed:
            raise _PruneStopped(SafeFailure(ReasonCode.DB_CONNECTION_FAILED)) from None
        with session:
            try:
                verdicts = _plan(
                    policy, password, schema, now=now, older_than=args.older_than
                )
            except audit.ConnectionFailed:
                raise _PruneStopped(SafeFailure(ReasonCode.DB_CONNECTION_FAILED)) from None
            except audit.AuditFailure:
                raise _PruneStopped(SafeFailure(ReasonCode.DB_AUDIT_READ_FAILED)) from None
            candidates = [verdict for verdict in verdicts if verdict.candidate]
            finished = dict(
                mode="drop" if args.yes else "list",
                older_than_seconds=int(args.older_than.total_seconds()),
                table_count=len(verdicts),
                candidate_count=len(candidates),
                candidate_bytes=sum(verdict.byte_count for verdict in candidates),
            )
            if not args.yes:
                # Every line is built (and validated) before anything prints.
                events = [_review_event(v, v.disposition) for v in verdicts]
                events.append(
                    SuccessEvent.staging_prune_finished(
                        **finished, dropped_count=0, dropped_bytes=0
                    )
                )
                for event in events:
                    render_success(event)
                return 0

            dropped_count = dropped_bytes = 0
            for verdict in verdicts:
                if not verdict.candidate:
                    render_success(_review_event(verdict, verdict.disposition))
                    continue
                # Before each drop: a lost lock stops the prune.
                try:
                    session.check_alive()
                except audit.BatchLockLost:
                    raise _PruneStopped(SafeFailure(ReasonCode.BATCH_LOCK_LOST)) from None
                if _drop(policy, password, schema, verdict):
                    dropped_count += 1
                    dropped_bytes += verdict.byte_count
                    render_success(_review_event(verdict, staging_prune.DROPPED))
                else:
                    render_success(_review_event(verdict, staging_prune.KEPT_CHANGED))
            render_success(
                SuccessEvent.staging_prune_finished(
                    **finished, dropped_count=dropped_count, dropped_bytes=dropped_bytes
                )
            )
            return 0


def main(
    argv: list[str] | None = None,
    *,
    environ: Mapping[str, str] | None = None,
    clock: Callable[[], datetime] | None = None,
) -> int:
    args = _parse_args(argv)
    environ = os.environ if environ is None else environ
    clock = (lambda: datetime.now(timezone.utc)) if clock is None else clock
    try:
        run_config = read_mailbox.load_database_config(args.config)
        password = environ.get(staging.PASSWORD_ENV_VAR)
        if not password:
            raise read_mailbox.AcquisitionFailure("config_invalid")
        return _prune(args, run_config, password, now=clock())
    except read_mailbox.AcquisitionFailure as error:
        _render_failure_safely(error.failure)
        return 1
    except _PruneStopped as stopped:
        _render_failure_safely(stopped.failure)
        return 1
    except (KeyboardInterrupt, SystemExit):
        raise
    except Exception as error:
        code = getattr(error, "code", None)
        reason = _REASON_BY_CODE.get(code, ReasonCode.INTERNAL_FAILURE) if isinstance(
            code, str
        ) else ReasonCode.INTERNAL_FAILURE
        _render_failure_safely(SafeFailure(reason))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
