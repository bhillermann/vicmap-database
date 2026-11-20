"""Sixth CLI: ingest an operator-supplied zip for an expired order (Phase 8).

``ingest_zip.py --order <ID> --file <path>`` follows the ``verb_noun.py``
convention (D-134). The file named with ``--file`` is copied into
``artifacts/Order_<ID>.zip``, verified by SHA-256 against the source, and
given an ``operator_zip`` provenance sidecar. The source file is only read:
it is never deleted, moved or linked.

Evidence is one fresh, read-only inbox scan made in the same run
(``run_baseline.scan_inventory``, D-139). The O365 credential is read-only
but tenant-wide; it reaches the process only through the environment. A
report file on disk is never evidence. This command never touches a
database (D-145).

``ingest_zip.py --drop-folder`` processes the folder named by the optional
``[operator_zips] drop_dir`` (D-135, D-152). Every regular file named exactly
``Order_<ID>.zip`` is checked locally, one inbox scan is made if any passed,
and each accepted file is moved by verified copy: it is deleted from the
folder only after its artifact and sidecar are committed (D-136). Anything
else is listed as ignored and left in place (D-138).

Stdout carries only success events and stderr only failure events, one line
per outcome, none naming a path (D-144, D-146). With ``--file``, exit 0 means
the zip was ingested and exit 1 that it was refused or the run failed. With
``--drop-folder``, exit 0 means the run itself succeeded, whatever was
refused or ignored; exit 1 means a run failure, including a drop folder the
operator account cannot write (refused before anything is ingested, since the
file could not then be removed), a file that was ingested but could not be
removed from the drop folder, and any file refused as
``artifact_write_failed`` or ``internal_failure``. Each file's event is
printed as soon as that file is done, so a later fault never hides it. Exit 2 is argparse's usage error.

Both modes refuse with one ``batch_lock_held`` failure line and exit 1 while
a batch run holds the run root's file lock, before any scan or file action
(D-172).
"""

from __future__ import annotations

import argparse
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Mapping

import read_mailbox
import run_baseline
from vicmap_acquire.config import (
    AcquisitionFailure,
    load_config,
    load_inventory_config,
    load_operator_zip_config,
)
from vicmap_acquire.evidence import (
    ReasonCode,
    SafeFailure,
    render_failure,
    render_success,
)
from vicmap_acquire.graph import GraphFailure, GraphMailbox
from vicmap_acquire.operator_zip import (
    DropFolderOutcome,
    OperatorZipRunFailure,
    ZipIngested,
    ZipIntakePolicy,
    ZipRefused,
    ingest_zip_file,
    process_drop_folder,
)
from vicmap_acquire.runlock import RunLockHeld, RunLockUnavailable, acquire_run_lock


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _render_failure_safely(event: SafeFailure) -> None:
    # A rendering fault (broken pipe, closed stderr) must never escape main.
    try:
        render_failure(event)
    except (KeyboardInterrupt, SystemExit):
        raise
    except Exception:
        pass


class _DropFolderRenderer:
    """Renders each drop-folder result the moment it is final (D-146, WR-03).

    ``process_drop_folder`` calls this once per entry, in entry-name order, so
    the outcome of a file already committed and deleted is on stdout or stderr
    even if a later file raises or the run is interrupted.

    A refusal is a normal outcome of a successful run, except
    ``artifact_write_failed`` and ``internal_failure``: failing to write into
    ``artifacts/``, or an unexpected fault on one file, is a run failure, so
    it makes the run exit 1 after every other file has still been processed.
    So is a file that was ingested but could not be deleted from the drop
    folder (``zip_drop_file_not_removed``, WR-02): its success event is still
    printed, then one failure line, because the next run would ingest it again.
    """

    _RUN_FAILURES = frozenset(
        {ReasonCode.ARTIFACT_WRITE_FAILED, ReasonCode.INTERNAL_FAILURE}
    )

    def __init__(self) -> None:
        self.run_failed = False
        self.render_failed = False

    def __call__(self, result) -> None:
        try:
            if isinstance(result, ZipRefused):
                _render_failure_safely(result.failure())
                if result.reason in self._RUN_FAILURES:
                    self.run_failed = True
            else:
                render_success(result.event())
                if (
                    isinstance(result, ZipIngested)
                    and result.drop_file_removed is False
                ):
                    # WR-02: ingested but the drop file is still there, so the
                    # next run would ingest it again. The success event above
                    # stands; this is the run failure the operator must act on.
                    self.run_failed = True
                    _render_failure_safely(
                        SafeFailure(
                            ReasonCode.ZIP_DROP_FILE_NOT_REMOVED,
                            order_id=result.order_id,
                        )
                    )
        except (KeyboardInterrupt, SystemExit):
            raise
        except Exception:
            # One result that cannot be rendered must not stop the files after it.
            self.render_failed = True

    def finish(self, outcome: DropFolderOutcome) -> int:
        render_success(outcome.summary_event())
        if self.render_failed:
            _render_failure_safely(SafeFailure(ReasonCode.INTERNAL_FAILURE))
            return 1
        return 1 if self.run_failed else 0


def main(
    argv: list[str] | None = None,
    *,
    graph_factory: Callable[..., object] = GraphMailbox,
    clock: Callable[[], datetime] = _utc_now,
    environ: Mapping[str, str] | None = None,
) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Ingest an operator-supplied zip for an expired Vicmap DataShare order "
            "(read-only inbox evidence; no database)"
        )
    )
    parser.add_argument("--config", type=Path, default=Path("vicmap.toml"))
    parser.add_argument(
        "--order", help="The order ID the file is for (must match its file name)."
    )
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument(
        "--file", type=Path, help="The zip, named exactly Order_<ID>.zip; never deleted."
    )
    mode.add_argument(
        "--drop-folder",
        action="store_true",
        help=(
            "Process the configured [operator_zips] drop_dir; each ingested file "
            "is removed from it after its artifact is committed."
        ),
    )
    args = parser.parse_args(argv)
    if args.file is not None and args.order is None:
        parser.error("--file requires --order")
    if args.drop_folder and args.order is not None:
        parser.error("--order cannot be used with --drop-folder")

    try:
        inventory_config = load_inventory_config(args.config)
        discovery_config = read_mailbox.load_discovery_config(args.config)
        acquisition_config = load_config(args.config)
        # D-172: refuse while a batch run holds the lock, before the policy,
        # any scan or any file action; held until main returns.
        with acquire_run_lock(discovery_config.run_root):
            policy = ZipIntakePolicy(
                artifacts_dir=discovery_config.artifacts_dir,
                max_archive_bytes=acquisition_config.max_bytes,
                max_total_bytes=discovery_config.max_total_bytes,
                max_member_bytes=discovery_config.max_member_bytes,
                max_member_count=discovery_config.max_member_count,
                max_compression_ratio=discovery_config.max_compression_ratio,
                fingerprint_hex_chars=discovery_config.fingerprint_hex_chars,
            )
            scan_environ = os.environ if environ is None else environ

            def inventory_source():
                # Bound lazily: called at most once per run, and only after
                # every local check has passed (D-139).
                return run_baseline.scan_inventory(
                    inventory_config,
                    scan_environ,
                    graph_factory=graph_factory,
                    clock=clock,
                )

            if args.drop_folder:
                zip_config = load_operator_zip_config(
                    args.config,
                    artifacts_dir=discovery_config.artifacts_dir,
                    run_root=discovery_config.run_root,
                    report_root=inventory_config.report_root,
                )
                renderer = _DropFolderRenderer()
                outcome = process_drop_folder(
                    zip_config.drop_dir,
                    inventory_source=inventory_source,
                    policy=policy,
                    clock=clock,
                    on_result=renderer,
                )
                return renderer.finish(outcome)

            result = ingest_zip_file(
                args.file,
                requested_order_id=args.order,
                inventory_source=inventory_source,
                policy=policy,
                clock=clock,
            )
            if isinstance(result, ZipIngested):
                # Rendered only after the artifact and sidecar are committed; a
                # rendering fault falls through to internal_failure below.
                render_success(result.event())
                return 0
            _render_failure_safely(result.failure())
            return 1
    except RunLockHeld:
        _render_failure_safely(SafeFailure(ReasonCode.BATCH_LOCK_HELD))
        return 1
    except RunLockUnavailable:
        _render_failure_safely(SafeFailure(ReasonCode.BATCH_LOCK_UNAVAILABLE))
        return 1
    except AcquisitionFailure as error:
        _render_failure_safely(error.failure)
        return 1
    except OperatorZipRunFailure as error:
        _render_failure_safely(error.failure())
        return 1
    except GraphFailure as error:
        # D-102: graph_auth_failed, mailbox_access_failed or graph_scan_failed.
        _render_failure_safely(AcquisitionFailure(error.code).failure)
        return 1
    except (KeyboardInterrupt, SystemExit):
        raise
    except Exception:
        _render_failure_safely(SafeFailure(ReasonCode.INTERNAL_FAILURE))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
