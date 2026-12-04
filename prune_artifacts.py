"""List, and only on request delete, superseded zips, old reports and old run directories.

``prune_artifacts.py --config <path> [--yes]`` (RET-01, RET-02, RET-04)

Three kinds of leftovers grow without bound on an unattended machine: the
``artifacts/superseded-<ts>/`` directories ``ingest_zip.py`` and the batch
create each time a newer delivery replaces an order's zip (RET-01), the
``reports/<ts>/`` directory every run writes (RET-02), and the run folders
``runs/<ORDER_ID>/<run_ts>/`` and extraction leftovers
``runs/<ORDER_ID>/.tmp-<run_ts>/`` the batch and the single-order CLIs leave
(RET-04, D-214). This keeps the newest ``[scheduled] keep_superseded``
superseded directories per order, removes report directories more than
``[scheduled] report_retention_days`` old, and removes run and temp
directories more than ``[scheduled] run_retention_days`` old. The scheduled
run (``run_scheduled.py``) runs it with ``--yes`` as its first step.

The runs/ proof rule is D-216 (operator-selected ``option-keep-latest-proof``):
a published run directory keeps only the proof files ``recognise_published``
and ``adopt_tables`` read, so the newest run directory of each order that
holds only proof files is kept (``kept_latest_proof``) whatever its age; older
proof-only run directories and old leftovers are removed. Nothing here needs
a database connection.

Without ``--yes`` it only lists (D-210): one ``artifact_retention_reviewed``
line per reviewed entry, then one ``artifact_retention_finished`` line, and
nothing on disk changes. With ``--yes`` it deletes exactly the entries a
listing would have marked ``would_delete``, printing each line as it goes.

What is never touched (``vicmap_acquire.artifact_retention`` explains why):
a live ``artifacts/Order_<ID>.zip`` or its ``.provenance.json``, the
operator's ``artifacts/regression/`` directory, ``runs/.batch.lock`` and every
other name that is not a ``superseded-`` entry, a report timestamp or an order
and run directory under ``runs/``. A symlink is never followed. An entry under
a ``superseded-`` name that is not a real directory holding exactly the zip
and its sidecar, a report-shaped name that is not a real timestamp or not a
real directory, a ``runs/`` entry that is not a plain file, an order
directory or (inside one) a strict run or temp directory, is an anomaly
(D-215): it is reported, left alone, and makes the run exit 1 with
``retention_anomaly``. The other candidates are still handled.

The whole scan and delete runs under ``runs/.batch.lock``, the lock the batch
and the single-order CLIs take, so no delivery can be mid-write: a held lock
refuses with ``batch_lock_held`` before anything is scanned. The first failed
delete stops the run (``retention_delete_failed``, exit 1).

``--config`` is required, with no default. Output is closed-vocabulary and
redacted: directory names that passed a strict check, order IDs and byte
counts. No path is ever printed, and an anomalous name is shown only through
``render_drop_file_name``.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path

import read_mailbox
from vicmap_acquire import artifact_retention as retention
from vicmap_acquire import runlock
from vicmap_acquire.config import (
    AcquisitionFailure,
    load_config,
    load_inventory_config,
    load_scheduled_config,
)
from vicmap_acquire.evidence import (
    ReasonCode,
    SafeFailure,
    SuccessEvent,
    render_failure,
    render_success,
)

_REASON_BY_CODE = {reason.value: reason for reason in ReasonCode}


class _Stopped(Exception):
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


def _parse_args(argv):
    parser = argparse.ArgumentParser(
        description=(
            "List superseded zips, old reports and old run directories that "
            "retention would delete; delete them only with --yes"
        )
    )
    parser.add_argument(
        "--config",
        type=Path,
        required=True,
        help="Path to vicmap.toml.",
    )
    parser.add_argument(
        "--yes",
        action="store_true",
        help="Delete the candidates. Without it nothing is changed.",
    )
    return parser.parse_args(argv)


def _reviewed(item: retention.RetentionItem, disposition: str) -> SuccessEvent:
    return SuccessEvent.artifact_retention_reviewed(
        kind=item.kind,
        disposition=disposition,
        name=item.name,
        order_id=item.order_id,
        byte_count=item.byte_count,
    )


def _delete(
    artifacts_dir: Path, report_root: Path, run_root: Path, item: retention.RetentionItem
) -> bool:
    try:
        if item.kind == retention.KIND_SUPERSEDED:
            return retention.delete_superseded(artifacts_dir, item)
        if item.kind == retention.KIND_REPORT:
            return retention.delete_report_directory(report_root, item)
        return retention.delete_run_directory(run_root, item)
    except retention.RetentionDeleteFailed:
        raise _Stopped(SafeFailure(ReasonCode.RETENTION_DELETE_FAILED)) from None


def _finished(args, scheduled, items, *, deleted_count=0, deleted_bytes=0) -> SuccessEvent:
    candidates = [item for item in items if item.candidate]
    return SuccessEvent.artifact_retention_finished(
        mode="delete" if args.yes else "list",
        keep_superseded=scheduled.keep_superseded,
        report_retention_days=scheduled.report_retention_days,
        run_retention_days=scheduled.run_retention_days,
        reviewed_count=len(items),
        candidate_count=len(candidates),
        candidate_bytes=sum(item.byte_count for item in candidates),
        deleted_count=deleted_count,
        deleted_bytes=deleted_bytes,
        anomaly_count=sum(1 for item in items if item.disposition == retention.ANOMALY),
    )


def _run(args, clock: Callable[[], datetime]) -> int:
    scheduled = load_scheduled_config(args.config)
    artifacts_dir = load_config(args.config).output_dir
    report_root = load_inventory_config(args.config).report_root
    run_root = read_mailbox.load_discovery_config(args.config).run_root

    try:
        lock = runlock.acquire_run_lock(run_root)
    except runlock.RunLockHeld:
        raise _Stopped(SafeFailure(ReasonCode.BATCH_LOCK_HELD)) from None
    except runlock.RunLockUnavailable:
        raise _Stopped(SafeFailure(ReasonCode.BATCH_LOCK_UNAVAILABLE)) from None
    with lock:
        now = clock()
        items = retention.plan_superseded(
            artifacts_dir, keep=scheduled.keep_superseded
        ) + retention.plan_reports(
            report_root, now=now, older_than_days=scheduled.report_retention_days
        ) + retention.plan_runs(
            run_root, now=now, older_than_days=scheduled.run_retention_days
        )
        if not args.yes:
            # Every line is built (and validated) before anything prints.
            events = [_reviewed(item, item.disposition) for item in items]
            events.append(_finished(args, scheduled, items))
            for event in events:
                render_success(event)
        else:
            deleted_count = deleted_bytes = 0
            for item in items:
                if not item.candidate:
                    render_success(_reviewed(item, item.disposition))
                    continue
                if _delete(artifacts_dir, report_root, run_root, item):
                    deleted_count += 1
                    deleted_bytes += item.byte_count
                    render_success(_reviewed(item, retention.DELETED))
                else:
                    render_success(_reviewed(item, retention.KEPT_CHANGED))
            render_success(
                _finished(
                    args,
                    scheduled,
                    items,
                    deleted_count=deleted_count,
                    deleted_bytes=deleted_bytes,
                )
            )
        if any(item.disposition == retention.ANOMALY for item in items):
            _render_failure_safely(SafeFailure(ReasonCode.RETENTION_ANOMALY))
            return 1
        return 0


def main(
    argv: list[str] | None = None,
    *,
    clock: Callable[[], datetime] | None = None,
) -> int:
    args = _parse_args(argv)
    clock = (lambda: datetime.now(timezone.utc)) if clock is None else clock
    try:
        return _run(args, clock)
    except AcquisitionFailure as error:
        _render_failure_safely(error.failure)
        return 1
    except _Stopped as stopped:
        _render_failure_safely(stopped.failure)
        return 1
    except (KeyboardInterrupt, SystemExit):
        raise
    except Exception as error:
        code = getattr(error, "code", None)
        reason = (
            _REASON_BY_CODE.get(code, ReasonCode.INTERNAL_FAILURE)
            if isinstance(code, str)
            else ReasonCode.INTERNAL_FAILURE
        )
        _render_failure_safely(SafeFailure(reason))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
