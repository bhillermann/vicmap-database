"""The batch orchestrator library (Phase 9, BATCH-01/02/07, RPT-01b).

``run_baseline.py`` without ``--inventory-only`` is a thin CLI over
``run_batch`` here; the batch calls library functions and never a v0.1
CLI's ``main``. One run scans the Inbox once, decides every order with the
pure ``batch_plan`` module, orders the work by D-158, and runs each order
through acquire, record intake, unpack-space check, discover, ownership
preflight, stage, publish, record outcome and cleanup. Each order runs
inside its own failure mapping, so one failing order is recorded and the
next still runs (BATCH-02); nothing is retried within a run (D-162).

Every step is an injected callable on ``BatchRuntime``, so the loop is
tested offline with fakes. ``production_runtime`` assembles the real one
(Plan 09-08): the file lock then the database lock, the audit ledger, the
re-verified download, both free-space checks, discovery, the read-only
ownership preflight, staging and publication through the single-order CLIs'
shared functions, recognition and cleanup. Every database call it makes goes
through one ``BatchDatabase`` facade, and every library function is reached
as a module attribute, so the whole runtime runs offline with a fake facade.

Plan 09-09 adds the operator's inputs. The ``--accept-review`` pre-pass
(D-156) runs on the scan in both modes. A real run processes the drop folder
once, after the scan and before any order, with that scan as its inventory
(D-154, D-139); ``drop_dir`` is loaded only through
``load_operator_zip_config`` (IN-03), and a kept drop file, like an
``artifact_write_failed`` or ``internal_failure`` refusal, makes the run exit
1 while its orders still run (IN-06, D-164). A dry run plans the drop folder
read-only (D-157). After the orders, the report's audit-sourced fields are
read (last published delivery, owned tables, leftovers; RPT-01b, D-168) and
this run's ownership refusals become its collisions (RPT-02b). SIGTERM
raises ``SystemExit`` for the run's duration, so a plain ``kill`` records an
interrupted run (D-25).
Output is closed-vocabulary only: ``SuccessEvent``/``ProgressEvent`` lines
on stdout, ``SafeFailure`` lines on stderr, and the two redacted report
files. No path, URL, subject, message ID or credential is ever printed or
written (RPT-03).
"""

from __future__ import annotations

import contextlib
import os
import signal
import stat
from contextlib import AbstractContextManager
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from enum import Enum
from pathlib import Path
from typing import Callable, Mapping, Protocol

import discover_order
import publish_order
import read_mailbox
import stage_order
from vicmap_acquire import (
    audit,
    batch_download,
    batch_local,
    batch_plan,
    evidence,
    extraction,
    operator_zip,
    publish,
    report,
    runlock,
    staging,
)
from vicmap_acquire.batch_plan import (
    LOADING_ACTIONS,
    AcquiredZip,
    Decision,
    LocalZip,
    LocalZipState,
    OrderRunStatus,
    PlannedAction,
    PlanReason,
    RecognitionProof,
    RunFailure,
    StepFailure,
)
from vicmap_acquire.config import (
    AcquisitionFailure,
    DatabaseDiskConfig,
    load_batch_config,
    load_config,
    load_database_disk_config,
    load_inventory_config,
    load_operator_zip_config,
)
from vicmap_acquire.discovery import DiscoveryPolicy
from vicmap_acquire.download import (
    PROVENANCE_SIDECAR_SUFFIX,
    ProvenanceUnavailable,
    read_provenance_sidecar,
)
from vicmap_acquire.evidence import (
    ProgressEvent,
    ReasonCode,
    SafeFailure,
    SuccessEvent,
    render_failure,
    render_progress,
    render_success,
)
from vicmap_acquire.extraction import ExtractionPolicy
from vicmap_acquire.graph import GraphFailure
from vicmap_acquire.inventory import InventoryResult, MessageRef, OrderInventory
from vicmap_acquire.manifest import ImportManifest, manifest_digest
from vicmap_acquire.report import (
    NONE,
    NOT_RUN,
    NOT_SELECTED,
    NOT_YET_KNOWN,
    BatchOrderEntry,
    CollisionEntry,
    DatabaseFreeSpace,
    DatabaseSpaceRow,
    DropFolderSummary,
    LastPublishedEntry,
    LeftoverEntry,
    InventoryReportWriteFailed,
    assemble_batch_report,
    assemble_inventory_report,
    report_directory_name,
    write_batch_report,
    write_inventory_report,
)


_REASON_BY_VALUE = {reason.value: reason for reason in ReasonCode}
_RUN_TIMESTAMP_FORMAT = "%Y%m%dT%H%M%SZ"


# ---------------------------------------------------------------- rendering


def render_event(event: object) -> None:
    """Render one closed event: success and progress to stdout, failures to
    stderr, anything else as one ``internal_failure`` line.

    Deliberately unguarded: ``run_discovery`` wraps this sink in its own
    emit-once guard, which must see a rendering fault.
    """

    if isinstance(event, SuccessEvent):
        render_success(event)
    elif isinstance(event, ProgressEvent):
        render_progress(event)
    elif isinstance(event, SafeFailure):
        render_failure(event)
    else:
        render_failure(SafeFailure(ReasonCode.INTERNAL_FAILURE))


def _render_failure_safely(event: SafeFailure) -> None:
    # A rendering fault (broken pipe, closed stderr) must never escape.
    try:
        render_failure(event)
    except (KeyboardInterrupt, SystemExit):
        raise
    except Exception:
        pass


def _emit_success(event_factory: Callable[[], SuccessEvent]) -> bool:
    """Build and render one success line; False when either step failed."""

    try:
        render_success(event_factory())
    except (KeyboardInterrupt, SystemExit):
        raise
    except Exception:
        return False
    return True


# ------------------------------------------------------------ data shapes


@dataclass(frozen=True)
class BatchOptions:
    dry_run: bool = False
    order_filter: tuple[str, ...] = ()
    # D-156: ``--accept-review ORDER:FP`` pairs, applied by the pre-pass.
    acknowledgements: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class DropFolderStep:
    """What a real run's drop-folder step did (D-154, D-164, IN-06).

    ``supplied_order_ids`` are the orders whose zip the drop folder accepted
    in this run; ``run_failed`` makes the run exit 1 while its orders still
    run.
    """

    summary: DropFolderSummary
    supplied_order_ids: frozenset[str] = frozenset()
    run_failed: bool = False


@dataclass(frozen=True)
class DropFolderPreview:
    """The dry run's read-only view of the drop folder (D-157): the summary
    and, per acceptable dropped zip, the ``LocalZip`` a real run would see."""

    summary: DropFolderSummary
    local_zips: Mapping[str, LocalZip] = field(default_factory=dict)


def _no_drop_folder(scan: InventoryResult) -> DropFolderStep:
    return DropFolderStep(DropFolderSummary(configured=False))


def _no_drop_folder_plan(scan: InventoryResult) -> DropFolderPreview:
    return DropFolderPreview(DropFolderSummary(configured=False))


@dataclass(frozen=True)
class DiscoveredRun:
    run_directory: Path
    run_timestamp: str
    manifest: ImportManifest
    manifest_digest: str
    target_tables: tuple[str, ...]


@dataclass(frozen=True)
class OrderOutcome:
    """One order's terminal result in this run (the run_orders row)."""

    order_id: str
    planned_action: PlannedAction
    status: OrderRunStatus
    reason: PlanReason | ReasonCode | None
    failure: SafeFailure | None
    artifact_sha256: str | None = None
    message_fingerprint: str | None = None
    run_ts: str | None = None
    target_tables: tuple[str, ...] = ()
    link_age_seconds: int | None = None
    download_result: str | None = None
    target_table: str | None = None
    owner_order_id: str | None = None
    review_ack: tuple[str, ...] = ()
    # Phase 14 (D-255): the database disk measurement, when the gate ran.
    database_space: batch_local.DatabaseSpaceResult | None = None


class BatchLedger(Protocol):
    """The durable audit seam (OPS-01). Plan 09-08 supplies the real one."""

    def begin_run(self, run_id: str) -> None: ...

    def record_intake(self, row: OrderInventory, acquired: AcquiredZip) -> None: ...

    def record_published(
        self, order_id: str, acquired: AcquiredZip, discovered: DiscoveredRun
    ) -> None: ...

    def record_recognised(
        self, row: OrderInventory, local: LocalZip, proof: RecognitionProof
    ) -> None: ...

    def record_order_result(self, run_id: str, outcome: OrderOutcome) -> None: ...

    def finish_run(self, run_id: str, result: str, counts: Mapping[str, int]) -> None: ...


@dataclass(frozen=True)
class BatchRuntime:
    """Every effect the batch has, as an injected callable.

    Later plans may add fields only with defaults, so existing runtimes and
    tests keep constructing.
    """

    scan: Callable[[], InventoryResult]
    fingerprint_hex_chars: int
    report_root: Path
    locks: Callable[[], AbstractContextManager]
    preflight: Callable[[bool], None]
    check_alive: Callable[[], None]
    ledger: BatchLedger
    local_zip: Callable[[str], LocalZip]
    published: Callable[[str, str], bool]
    recognition: Callable[[str, LocalZip], RecognitionProof | None]
    acquire: Callable[[OrderInventory, LocalZip, Decision], AcquiredZip]
    ensure_unpack_space: Callable[[AcquiredZip], None]
    discover: Callable[[str, AcquiredZip], DiscoveredRun]
    preflight_ownership: Callable[[str, DiscoveredRun], None]
    stage: Callable[[DiscoveredRun], None]
    publish: Callable[[str, AcquiredZip, DiscoveredRun], None]
    verify_recognised: Callable[[RecognitionProof], None]
    cleanup: Callable[[DiscoveredRun], int]
    # Plan 09-09. The drop folder (real run) and its read-only plan (dry
    # run) take the acknowledged scan; the defaults report it unconfigured.
    drop_folder: Callable[[InventoryResult], DropFolderStep] = _no_drop_folder
    plan_drop_folder: Callable[[InventoryResult], DropFolderPreview] = _no_drop_folder_plan
    # The report's audit-sourced fields; None leaves them not_yet_known.
    # ``last_published`` returns a LastPublishedEntry, ``none`` or
    # ``not_yet_known``; ``owned_tables`` the order's tables; ``leftovers``
    # every leftover run directory and staging table (D-168).
    last_published: Callable[[str], object] | None = None
    owned_tables: Callable[[str], tuple[str, ...]] | None = None
    leftovers: Callable[[], tuple[LeftoverEntry, ...]] | None = None
    # Review WR-04: the guarded cleanup of a recognised order's run folder,
    # by order ID and run timestamp; None skips it.
    cleanup_run: Callable[[str, str], int] | None = None
    # Phase 14 (D-256): the database disk gate, run after unpack and before
    # staging; None runs no gate (mode off, and every existing runtime).
    ensure_database_space: (
        Callable[[DiscoveredRun], batch_local.DatabaseSpaceResult] | None
    ) = None
    # Phase 14 (D-263): the configured check as batch.json states it; None
    # renders mode off.
    database_free_space: DatabaseFreeSpace | None = None


# ------------------------------------------------------------ local state


def read_local_zip(
    artifacts_dir: Path, order_id: str, *, fingerprint_hex_chars: int
) -> LocalZip:
    """What ``artifacts/`` holds for ``order_id``. Never raises, never hashes.

    NONE when neither ``Order_<id>.zip`` nor its sidecar exists; BAD when
    only one does, either is not a regular file, the sidecar does not
    validate, or its fingerprint is not ``fingerprint_hex_chars`` long (it
    could never match the scan's); OK with the sidecar's values otherwise.
    The zip's bytes are verified later, by discovery, before any use.
    """

    try:
        zip_path = Path(artifacts_dir) / f"Order_{order_id}.zip"
        sidecar_path = Path(artifacts_dir) / f"Order_{order_id}{PROVENANCE_SIDECAR_SUFFIX}"
        zip_exists = os.path.lexists(zip_path)
        sidecar_exists = os.path.lexists(sidecar_path)
        if not zip_exists and not sidecar_exists:
            return LocalZip(LocalZipState.NONE)
        if not zip_exists or not sidecar_exists:
            return LocalZip(LocalZipState.BAD)
        if not stat.S_ISREG(os.lstat(zip_path).st_mode) or not stat.S_ISREG(
            os.lstat(sidecar_path).st_mode
        ):
            return LocalZip(LocalZipState.BAD)
        provenance = read_provenance_sidecar(zip_path, order_id=order_id)
        if len(provenance.message_fingerprint) != fingerprint_hex_chars:
            return LocalZip(LocalZipState.BAD)
        return LocalZip(
            LocalZipState.OK,
            sha256=provenance.sha256,
            message_fingerprint=provenance.message_fingerprint,
            byte_count=provenance.byte_count,
            source=provenance.source,
        )
    except (KeyboardInterrupt, SystemExit):
        raise
    except (ProvenanceUnavailable, OSError, ValueError, TypeError):
        return LocalZip(LocalZipState.BAD)
    except Exception:
        return LocalZip(LocalZipState.BAD)


# ---------------------------------------------------------------- discovery


def make_discover_step(
    run_config: object,
    *,
    clock: Callable[[], datetime],
    event_sink: Callable[[object], None],
) -> Callable[[str, AcquiredZip], DiscoveredRun]:
    """Return the discover step: the unchanged ``run_discovery`` entry point
    with policies built exactly as ``discover_order.main`` builds them.

    Run timestamps are strictly increasing across the run: a timestamp not
    greater than the previous order's is bumped one second past it, so two
    orders in the same clock second never share a run directory name or a
    staging-table suffix (RESEARCH Pitfall 4).

    ``run_discovery``'s own failure line is not forwarded: the batch renders
    exactly one failure line per failed order, with its order ID, from the
    typed exception ``run_discovery`` re-raises.
    """

    extraction_policy = ExtractionPolicy(
        run_root=run_config.run_root,
        max_total_bytes=run_config.max_total_bytes,
        max_member_bytes=run_config.max_member_bytes,
        max_member_count=run_config.max_member_count,
        max_compression_ratio=run_config.max_compression_ratio,
    )
    discovery_policy = DiscoveryPolicy(
        supported_formats=run_config.supported_formats,
        ogrinfo_timeout_seconds=run_config.ogrinfo_timeout_seconds,
    )
    previous: list[datetime] = []

    def success_only(event: object) -> None:
        if isinstance(event, SafeFailure):
            return
        event_sink(event)

    def next_run_timestamp() -> str:
        now = clock().astimezone(timezone.utc).replace(microsecond=0)
        if previous and now <= previous[-1]:
            now = previous[-1] + timedelta(seconds=1)
        previous[:] = [now]
        return now.strftime(_RUN_TIMESTAMP_FORMAT)

    def discover(order_id: str, acquired: AcquiredZip) -> DiscoveredRun:
        run_timestamp = next_run_timestamp()
        config = discover_order.DiscoveryConfig(
            artifact_path=acquired.path,
            order_id=order_id,
            run_timestamp=run_timestamp,
            expected_sha256=acquired.sha256,
            expected_byte_count=acquired.byte_count,
            message_fingerprint=acquired.message_fingerprint,
            extraction_policy=extraction_policy,
            discovery_policy=discovery_policy,
            fingerprint_hex_chars=run_config.fingerprint_hex_chars,
        )
        manifest = discover_order.run_discovery(config, event_sink=success_only)
        run_directory = run_config.run_root / order_id / run_timestamp
        if Path(manifest.run_directory) != run_directory:
            raise StepFailure(ReasonCode.INTERNAL_FAILURE)
        return DiscoveredRun(
            run_directory=run_directory,
            run_timestamp=run_timestamp,
            manifest=manifest,
            manifest_digest=manifest_digest(run_directory),
            target_tables=tuple(layer.target_table for layer in manifest.layers),
        )

    return discover


# ---------------------------------------------------------- one order


def _coded_reason(error: BaseException) -> ReasonCode | None:
    code = getattr(error, "code", None)
    if isinstance(code, Enum):
        code = code.value
    if isinstance(code, str):
        return _REASON_BY_VALUE.get(code)
    return None


def _safe_scalar(value: object, validate: Callable[[str], str]) -> str | None:
    if value is None:
        return None
    try:
        return validate(value)
    except (ValueError, TypeError):
        return None


@dataclass
class _Progress:
    """What one order has proved so far; becomes its OrderOutcome."""

    artifact_sha256: str | None = None
    message_fingerprint: str | None = None
    run_ts: str | None = None
    target_tables: tuple[str, ...] = ()
    link_age_seconds: int | None = None
    download_result: str | None = None
    database_space: batch_local.DatabaseSpaceResult | None = None


# Phase 14 (D-255, D-260): a gate result that is not a pass, as its reason.
_DATABASE_SPACE_REASONS = {
    "insufficient": ReasonCode.DATABASE_INSUFFICIENT_SPACE,
    "unmeasurable": ReasonCode.DATABASE_FREE_SPACE_UNMEASURABLE,
}


def _failed_outcome(
    row: OrderInventory,
    decision: Decision,
    progress: _Progress,
    error: BaseException,
) -> OrderOutcome:
    order_id = row.order_id
    if isinstance(error, StepFailure):
        status = error.status
        reason: ReasonCode = error.reason
        target_table = error.target_table
        owner_order_id = error.owner_order_id
        staging_table = error.staging_table
        if error.link_age_seconds is not None:
            progress.link_age_seconds = error.link_age_seconds
        if error.download_result is not None:
            progress.download_result = error.download_result
    else:
        status = OrderRunStatus.FAILED
        reason = _coded_reason(error) or ReasonCode.INTERNAL_FAILURE
        target_table = _safe_scalar(
            getattr(error, "target_table", None), evidence._require_target_table
        )
        owner_order_id = _safe_scalar(
            getattr(error, "owner_order_id", None), evidence._require_order_id
        )
        staging_table = _safe_scalar(
            getattr(error, "staging_table", None), evidence._require_target_table
        )
    failure = SafeFailure(
        reason,
        order_id=order_id,
        target_table=target_table,
        owner_order_id=owner_order_id,
        staging_table=staging_table,
    )
    _render_failure_safely(failure)
    return OrderOutcome(
        order_id=order_id,
        planned_action=decision.action,
        status=status,
        reason=reason,
        failure=failure,
        artifact_sha256=progress.artifact_sha256,
        message_fingerprint=progress.message_fingerprint,
        run_ts=progress.run_ts,
        target_tables=progress.target_tables,
        link_age_seconds=progress.link_age_seconds,
        download_result=progress.download_result,
        target_table=target_table,
        owner_order_id=owner_order_id,
        database_space=progress.database_space,
    )


def process_order(
    runtime: BatchRuntime,
    row: OrderInventory,
    decision: Decision,
    local: LocalZip,
    proof: RecognitionProof | None,
    *,
    run_id: str,
) -> OrderOutcome:
    """Run one order's steps and return its outcome; never raises for a
    step failure.

    A ``RunFailure`` is never caught here: it stops the whole run.
    ``KeyboardInterrupt`` and ``SystemExit`` propagate. Every other
    exception becomes this order's ``failed`` outcome (or ``StepFailure``'s
    own status) with exactly one rendered failure line. The outcome carries
    ``artifact_sha256`` only once that archive is on the ledger.
    """

    order_id = row.order_id
    action = decision.action
    progress = _Progress()

    if action in LOADING_ACTIONS:
        try:
            acquired = runtime.acquire(row, local, decision)
            if not isinstance(acquired, AcquiredZip):
                raise StepFailure(ReasonCode.INTERNAL_FAILURE)
            progress.message_fingerprint = acquired.message_fingerprint
            progress.link_age_seconds = acquired.link_age_seconds
            progress.download_result = acquired.download_result
            runtime.ledger.record_intake(row, acquired)
            progress.artifact_sha256 = acquired.sha256
            runtime.ensure_unpack_space(acquired)
            discovered = runtime.discover(order_id, acquired)
            progress.run_ts = discovered.run_timestamp
            progress.target_tables = discovered.target_tables
            runtime.preflight_ownership(order_id, discovered)
            if runtime.ensure_database_space is not None:
                # D-256: after unpack, before staging. A skip keeps the zip,
                # sidecar, intake rows and run folder, as the D-166 skips keep
                # the zip and every other post-unpack failure keeps its run
                # folder (D-168).
                space = runtime.ensure_database_space(discovered)
                progress.database_space = space
                if space.outcome != "passed":
                    raise StepFailure(
                        _DATABASE_SPACE_REASONS[space.outcome],
                        status=OrderRunStatus.SKIPPED_DISK_SPACE,
                    )
            # Review CR-01: the lock is re-checked before each mutating step,
            # not only at the order boundary, because an order can run for a
            # long time (download, unpack, stage). A lost lock is a
            # RunFailure, so the run stops before the stage or the publish;
            # a table already staged stays for the D-168 leftover report.
            runtime.check_alive()
            runtime.stage(discovered)
            runtime.check_alive()
            runtime.publish(order_id, acquired, discovered)
        except RunFailure:
            raise
        except (KeyboardInterrupt, SystemExit):
            raise
        except Exception as error:
            return _failed_outcome(row, decision, progress, error)

        reason: ReasonCode | None = None
        failure: SafeFailure | None = None
        try:
            runtime.ledger.record_published(order_id, acquired, discovered)
        except RunFailure:
            raise
        except (KeyboardInterrupt, SystemExit):
            raise
        except Exception:
            # Review WR-04: the publish has committed, so the data is live
            # and the order is published, not failed. Its outcome row is
            # missing, so the run exits 1; the next run recognises the
            # order (D-160) and records it then.
            reason = ReasonCode.DB_AUDIT_RECORD_FAILED
            failure = SafeFailure(reason, order_id=order_id)
            _render_failure_safely(failure)
        try:
            runtime.cleanup(discovered)
        except RunFailure:
            raise
        except (KeyboardInterrupt, SystemExit):
            raise
        except Exception:
            # The publish is durable (RESEARCH A10): the order stays
            # published; only the unpacked delivery is left behind. An audit
            # failure above keeps the outcome's reason; both lines render.
            cleanup_failure = SafeFailure(ReasonCode.BATCH_CLEANUP_FAILED, order_id=order_id)
            _render_failure_safely(cleanup_failure)
            if reason is None:
                reason, failure = ReasonCode.BATCH_CLEANUP_FAILED, cleanup_failure
        return OrderOutcome(
            order_id=order_id,
            planned_action=action,
            status=OrderRunStatus.PUBLISHED,
            reason=reason,
            failure=failure,
            artifact_sha256=progress.artifact_sha256,
            message_fingerprint=progress.message_fingerprint,
            run_ts=progress.run_ts,
            target_tables=progress.target_tables,
            link_age_seconds=progress.link_age_seconds,
            download_result=progress.download_result,
            database_space=progress.database_space,
        )

    if action is PlannedAction.RECOGNISE_PUBLISHED:
        progress.message_fingerprint = local.message_fingerprint
        try:
            if not isinstance(proof, RecognitionProof):
                raise StepFailure(ReasonCode.INTERNAL_FAILURE)
            runtime.verify_recognised(proof)
            runtime.ledger.record_recognised(row, local, proof)
            progress.artifact_sha256 = local.sha256
        except RunFailure:
            raise
        except (KeyboardInterrupt, SystemExit):
            raise
        except Exception as error:
            return _failed_outcome(row, decision, progress, error)
        recognised_reason: PlanReason | ReasonCode = PlanReason.PUBLISHED_BY_EARLIER_RUN
        recognised_failure: SafeFailure | None = None
        if runtime.cleanup_run is not None:
            # Review WR-04: the earlier run published but never cleaned (a
            # failed audit write or a kill after the promotion commit), so
            # its unpacked delivery is removed now, with the same guarded
            # cleanup and the same failure mapping as a loading order.
            try:
                runtime.cleanup_run(order_id, proof.run_ts)
            except RunFailure:
                raise
            except (KeyboardInterrupt, SystemExit):
                raise
            except Exception:
                recognised_reason = ReasonCode.BATCH_CLEANUP_FAILED
                recognised_failure = SafeFailure(recognised_reason, order_id=order_id)
                _render_failure_safely(recognised_failure)
        return OrderOutcome(
            order_id=order_id,
            planned_action=action,
            status=OrderRunStatus.RECOGNISED,
            reason=recognised_reason,
            failure=recognised_failure,
            artifact_sha256=progress.artifact_sha256,
            message_fingerprint=progress.message_fingerprint,
            run_ts=proof.run_ts,
            target_tables=proof.target_tables,
        )

    status, plan_reason = batch_plan.no_op_outcome(decision)
    skipped = action is PlannedAction.SKIP_ALREADY_PUBLISHED
    return OrderOutcome(
        order_id=order_id,
        planned_action=action,
        status=status,
        reason=plan_reason,
        failure=None,
        # D-159: the published outcome row proves the artifacts row exists.
        artifact_sha256=local.sha256 if skipped else None,
        message_fingerprint=local.message_fingerprint if skipped else None,
    )


# ---------------------------------------------------------------- the run


@dataclass(frozen=True)
class _Planned:
    row: OrderInventory
    decision: Decision
    local: LocalZip
    proof: RecognitionProof | None
    read_failure: StepFailure | None


def _gather(
    runtime: BatchRuntime,
    scan: InventoryResult,
    *,
    dry_run: bool,
    supplied: frozenset[str] = frozenset(),
    previews: Mapping[str, LocalZip] | None = None,
) -> dict[str, _Planned]:
    """Read each order's local and ledger state and decide its action.

    ``published`` and ``recognition`` are read only for a row whose zip on
    disk belongs to the selected delivery, i.e. one ``decide_action`` would
    otherwise load from disk. A ``StepFailure`` from these reads fails that
    one order in a real run; in a dry run it propagates (no report).

    ``supplied`` names the orders the drop folder accepted in this run: their
    zip on disk, whose sidecar now says ``operator_zip``, is marked
    ``supplied_this_run`` (D-154). ``previews`` (dry run only) replaces an
    order's local zip with the one a real run's drop folder would accept;
    ``published`` is still read for it, so a loaded zip is still skipped.
    """

    previews = {} if previews is None else previews

    n = runtime.fingerprint_hex_chars
    planned: dict[str, _Planned] = {}
    for row in scan.orders:
        fp_selected = (
            evidence.fingerprint(row.selected_message.graph_message_id, n)
            if isinstance(row.selected_message, MessageRef)
            else None
        )
        local = LocalZip(LocalZipState.NONE)
        proof: RecognitionProof | None = None
        read_failure: StepFailure | None = None
        decision = batch_plan.decide_action(
            row, fp_selected=fp_selected, local=local, published=False, recognisable=False
        )
        try:
            if row.order_id in previews:
                local = previews[row.order_id]
            else:
                local = runtime.local_zip(row.order_id)
            if type(local) is not LocalZip:
                raise StepFailure(ReasonCode.INTERNAL_FAILURE)
            if (
                row.order_id in supplied
                and local.state is LocalZipState.OK
                and local.source == "operator_zip"
            ):
                local = replace(local, supplied_this_run=True)
            decision = batch_plan.decide_action(
                row, fp_selected=fp_selected, local=local, published=False, recognisable=False
            )
            if decision.action in (
                PlannedAction.USE_ZIP_ON_DISK,
                PlannedAction.USE_SUPPLIED_ZIP,
            ):
                published = runtime.published(row.order_id, local.sha256)
                if not isinstance(published, bool):
                    raise StepFailure(ReasonCode.INTERNAL_FAILURE)
                if not published:
                    proof = runtime.recognition(row.order_id, local)
                    if proof is not None and not isinstance(proof, RecognitionProof):
                        raise StepFailure(ReasonCode.INTERNAL_FAILURE)
                decision = batch_plan.decide_action(
                    row,
                    fp_selected=fp_selected,
                    local=local,
                    published=published,
                    recognisable=proof is not None,
                )
        except RunFailure:
            raise
        except (KeyboardInterrupt, SystemExit):
            raise
        except Exception as error:
            failure = (
                error
                if isinstance(error, StepFailure)
                else StepFailure(_coded_reason(error) or ReasonCode.INTERNAL_FAILURE)
            )
            if dry_run:
                raise _DryRunReadFailed(row.order_id, failure) from None
            read_failure = failure
            proof = None
        planned[row.order_id] = _Planned(row, decision, local, proof, read_failure)
    return planned


class _DryRunReadFailed(RuntimeError):
    def __init__(self, order_id: str, failure: StepFailure) -> None:
        super().__init__(failure.reason.value)
        self.order_id = order_id
        self.failure = failure


_COUNT_KEYS = (
    (OrderRunStatus.PUBLISHED, "published_count"),
    (OrderRunStatus.RECOGNISED, "recognised_count"),
    (OrderRunStatus.SKIPPED_PUBLISHED, "skipped_published_count"),
    (OrderRunStatus.FAILED, "failed_count"),
    (OrderRunStatus.SKIPPED_DISK_SPACE, "skipped_disk_space_count"),
    (OrderRunStatus.WAITING_FOR_ZIP, "waiting_for_zip_count"),
    (OrderRunStatus.HELD_FOR_REVIEW, "held_for_review_count"),
    (OrderRunStatus.NOT_PROCESSED, "not_processed_count"),
)


def _write_reports(
    runtime: BatchRuntime,
    scan: InventoryResult,
    *,
    mode: str,
    run_id: str,
    started_at: datetime,
    entries: Mapping[str, BatchOrderEntry],
    collisions: tuple[CollisionEntry, ...] | None = None,
    drop_folder: DropFolderSummary | None = None,
    leftovers: tuple[LeftoverEntry, ...] | None = None,
) -> None:
    """inventory.json then batch.json, in ``reports/<run_id>/`` (D-157).

    Both are assembled before either is written, so an unsafe value never
    leaves a half-written report directory. ``scan`` is the scan as read,
    before any acknowledgement, so an acknowledged note stays visible.
    """

    n = runtime.fingerprint_hex_chars
    inventory_report = assemble_inventory_report(scan, fingerprint_hex_chars=n)
    batch_report = assemble_batch_report(
        scan,
        mode=mode,
        run_id=run_id,
        entries=entries,
        fingerprint_hex_chars=n,
        collisions=collisions,
        drop_folder=drop_folder,
        leftovers=leftovers,
        database_free_space=runtime.database_free_space,
    )
    try:
        inventory_path = write_inventory_report(
            runtime.report_root, inventory_report, reference_time=started_at
        )
        if inventory_path.parent.name != run_id:
            raise InventoryReportWriteFailed()
        write_batch_report(inventory_path.parent, batch_report)
    except InventoryReportWriteFailed:
        raise RunFailure(ReasonCode.BATCH_REPORT_WRITE_FAILED) from None


def _reason_value(reason: object) -> str | None:
    if reason is None:
        return None
    return reason.value if isinstance(reason, Enum) else str(reason)


# ------------------------------------------------------------ report data


@dataclass(frozen=True)
class _ReportData:
    """The report's audit-sourced fields (RPT-01b, D-168); ``None`` renders
    ``not_yet_known``."""

    last_published: Mapping[str, object] | None = None
    owned: Mapping[str, tuple[str, ...]] | None = None
    leftovers: tuple[LeftoverEntry, ...] | None = None
    failed: bool = False

    def last_published_for(self, order_id: str) -> object:
        if self.last_published is None:
            return NOT_YET_KNOWN
        return self.last_published[order_id]

    def target_tables_for(
        self, order_id: str, loaded: tuple[str, ...]
    ) -> tuple[str, ...] | None:
        """This run's tables when it reached discovery, else the tables the
        order owns; owning none says nothing about its tables."""

        if loaded:
            return loaded
        if self.owned is None:
            return None
        return self.owned.get(order_id) or None


def _read_report_data(
    runtime: BatchRuntime,
    order_ids: tuple[str, ...],
    *,
    loaded: Mapping[str, tuple[str, ...]],
) -> _ReportData:
    """Read every audit-sourced report field, all or nothing.

    Owned tables are read only for an order that did not reach discovery in
    this run. Every value is validated here, so a malformed record is a
    failed read, never a report that cannot be assembled. Any failure
    renders one ``db_audit_read_failed`` line and leaves every one of these
    fields ``not_yet_known``; the caller makes the run exit 1.
    """

    n = runtime.fingerprint_hex_chars
    last_published: dict[str, object] | None = None
    owned: dict[str, tuple[str, ...]] | None = None
    leftovers: tuple[LeftoverEntry, ...] | None = None
    try:
        if runtime.last_published is not None:
            last_published = {}
            for order_id in order_ids:
                value = runtime.last_published(order_id)
                report._last_published_row(value, n)
                last_published[order_id] = value
        if runtime.owned_tables is not None:
            owned = {}
            for order_id in order_ids:
                if loaded.get(order_id):
                    continue
                tables = runtime.owned_tables(order_id)
                if not isinstance(tables, tuple):
                    raise ValueError("owned tables must be a tuple")
                for table in tables:
                    evidence._require_target_table(table)
                owned[order_id] = tables
        if runtime.leftovers is not None:
            found = runtime.leftovers()
            if not isinstance(found, tuple):
                raise ValueError("leftovers must be a tuple")
            report._leftovers_row(found)
            leftovers = found
    except RunFailure:
        raise
    except (KeyboardInterrupt, SystemExit):
        raise
    except Exception:
        _render_failure_safely(SafeFailure(ReasonCode.DB_AUDIT_READ_FAILED))
        return _ReportData(failed=True)
    return _ReportData(last_published, owned, leftovers)


_COLLISION_REASONS = frozenset(
    {
        ReasonCode.PUB_TARGET_OWNED_BY_OTHER_ORDER,
        ReasonCode.PUB_TARGET_UNOWNED,
        ReasonCode.PUB_TARGET_NOT_A_TABLE,
    }
)


def _collisions(outcomes) -> tuple[CollisionEntry, ...]:
    """RPT-02b: one entry per order refused because a target table is not
    its to replace, naming the owner for an owned-by-other-order refusal."""

    found: list[CollisionEntry] = []
    for outcome in outcomes:
        if (
            outcome.status is not OrderRunStatus.FAILED
            or outcome.reason not in _COLLISION_REASONS
            or outcome.target_table is None
        ):
            continue
        if outcome.reason is ReasonCode.PUB_TARGET_OWNED_BY_OTHER_ORDER:
            owner = outcome.owner_order_id
            if owner is None or owner == outcome.order_id:
                continue
        else:
            owner = None
        found.append(
            CollisionEntry(
                target_table=outcome.target_table,
                order_id=outcome.order_id,
                owner_order_id=owner,
                reason=outcome.reason.value,
            )
        )
    return tuple(found)


# ------------------------------------------------------------ entry point


def _raise_terminated(signum, frame) -> None:
    raise SystemExit(143)


@contextlib.contextmanager
def _sigterm_as_exit():
    """D-25: a plain ``kill`` raises ``SystemExit`` in the run, so the run's
    finish is recorded as ``interrupted`` and its zip and run folder stay.
    The previous handler is restored on the way out. Off the main thread no
    handler can be installed, and none is."""

    try:
        previous = signal.signal(signal.SIGTERM, _raise_terminated)
    except ValueError:
        installed = False
    else:
        installed = True
    try:
        yield
    finally:
        if installed:
            signal.signal(
                signal.SIGTERM, signal.SIG_DFL if previous is None else previous
            )


def run_batch(
    runtime: BatchRuntime, options: BatchOptions, *, clock: Callable[[], datetime]
) -> int:
    """Run one batch (or ``--dry-run``) and return its exit code (D-164).

    Locks are taken before the scan (D-171/D-177). The ``--accept-review``
    pre-pass (D-156) runs right after the scan in both modes; an unmatched
    acknowledgement stops the run before the drop folder, any order or any
    report. A dry run reads, plans the drop folder read-only and reports: no
    ledger call and no step call (D-157). A real run processes the drop
    folder once, with the run's own scan, then the plan in D-158 order with
    per-order isolation, writes inventory.json and batch.json, records the
    finish, and exits 1 when any order failed or was skipped for disk space,
    the drop folder failed (IN-06), or the report data could not be read.
    A failure that stops the whole run renders one failure line and returns
    1. One that stops it mid-loop (a lost lock) first writes the report,
    with every selected order that did not run ``not_processed`` under the
    stopping reason (review WR-01). Once ``begin_run`` has been recorded, the
    run's finish is recorded
    (while the locks are still held) as ``run_failed`` or ``interrupted``
    however it ends. SIGTERM raises ``SystemExit`` for the run's duration.
    """

    with _sigterm_as_exit():
        return _run_batch(runtime, options, clock=clock)


def _run_batch(
    runtime: BatchRuntime, options: BatchOptions, *, clock: Callable[[], datetime]
) -> int:
    started_at = clock()
    run_id = report_directory_name(started_at)
    try:
        with runtime.locks():
            runtime.preflight(options.dry_run)
            if options.dry_run:
                return _run_dry(runtime, options, run_id=run_id, started_at=started_at)
            return _run_recorded(runtime, options, run_id=run_id, started_at=started_at)
    except _DryRunReadFailed as error:
        _render_failure_safely(error.failure.failure(error.order_id))
        return 1
    except RunFailure as error:
        _render_failure_safely(error.failure())
        return 1
    except GraphFailure as error:
        # D-102: a failed scan stops the run before any order.
        _render_failure_safely(AcquisitionFailure(error.code).failure)
        return 1
    except AcquisitionFailure as error:
        _render_failure_safely(error.failure)
        return 1
    except (KeyboardInterrupt, SystemExit):
        raise
    except Exception as error:
        reason = _coded_reason(error) or ReasonCode.INTERNAL_FAILURE
        _render_failure_safely(SafeFailure(reason))
        return 1


def _acknowledge(
    runtime: BatchRuntime, scan: InventoryResult, options: BatchOptions
) -> tuple[InventoryResult, dict[str, tuple[str, ...]]]:
    """D-156: the acknowledged scan and each order's matched fingerprints.
    Raises ``RunFailure(batch_review_ack_unmatched)``."""

    acknowledged, matched = batch_plan.apply_acknowledgements(
        scan,
        options.acknowledgements,
        fingerprint_hex_chars=runtime.fingerprint_hex_chars,
    )
    return acknowledged, dict(matched)


def _run_dry(
    runtime: BatchRuntime, options: BatchOptions, *, run_id: str, started_at: datetime
) -> int:
    scan = runtime.scan()
    acknowledged, review_acks = _acknowledge(runtime, scan, options)
    preview = runtime.plan_drop_folder(acknowledged)
    if type(preview) is not DropFolderPreview:
        raise RunFailure(ReasonCode.INTERNAL_FAILURE)
    planned = _gather(runtime, acknowledged, dry_run=True, previews=preview.local_zips)
    selected = batch_plan.select_orders(
        batch_plan.order_plan((item.row, item.decision) for item in planned.values()),
        frozenset(options.order_filter),
    )
    return _finish_dry_run(
        runtime,
        scan,
        planned,
        selected,
        run_id=run_id,
        started_at=started_at,
        drop_folder=preview.summary,
        review_acks=review_acks,
    )


def _run_recorded(
    runtime: BatchRuntime, options: BatchOptions, *, run_id: str, started_at: datetime
) -> int:
    """The real run, inside the locks, between begin_run and finish_run."""

    runtime.ledger.begin_run(run_id)
    finished = False
    finish_result = "run_failed"
    counts: dict[str, int] = {"order_count": 0, "published_count": 0, "failed_count": 0}
    try:
        scan = runtime.scan()
        acknowledged, review_acks = _acknowledge(runtime, scan, options)
        # D-154: the drop folder once, after the scan and before any order,
        # with this run's acknowledged scan as its inventory (D-139).
        drop = runtime.drop_folder(acknowledged)
        if type(drop) is not DropFolderStep or type(drop.run_failed) is not bool:
            raise RunFailure(ReasonCode.INTERNAL_FAILURE)
        planned = _gather(
            runtime, acknowledged, dry_run=False, supplied=drop.supplied_order_ids
        )
        selected = batch_plan.select_orders(
            batch_plan.order_plan((item.row, item.decision) for item in planned.values()),
            frozenset(options.order_filter),
        )
        selected_ids = {row.order_id for row, _ in selected}

        outcomes: dict[str, OrderOutcome] = {}
        forced_failure = False
        try:
            for row, decision in selected:
                # A lost database lock (RunFailure) stops the loop: this
                # order and the rest are not processed.
                runtime.check_alive()
                item = planned[row.order_id]
                if item.read_failure is not None:
                    outcome = _failed_outcome(
                        row, decision, _Progress(), item.read_failure
                    )
                else:
                    outcome = process_order(
                        runtime, row, decision, item.local, item.proof, run_id=run_id
                    )
                outcome = replace(outcome, review_ack=review_acks.get(row.order_id, ()))
                outcomes[row.order_id] = outcome
                counts = _ledger_counts(outcomes.values())
                if not _emit_success(
                    lambda: SuccessEvent.batch_order_recorded(
                        order_id=outcome.order_id,
                        planned_action=outcome.planned_action,
                        status=outcome.status,
                        reason=_reason_value(outcome.reason),
                    )
                ):
                    forced_failure = True
                # Review WR-04: a published order whose outcome row could not
                # be written is live data missing from the ledger.
                if outcome.reason is ReasonCode.DB_AUDIT_RECORD_FAILED:
                    forced_failure = True
                try:
                    runtime.ledger.record_order_result(run_id, outcome)
                except RunFailure:
                    raise
                except (KeyboardInterrupt, SystemExit):
                    raise
                except Exception:
                    forced_failure = True
                    _render_failure_safely(
                        SafeFailure(
                            ReasonCode.DB_AUDIT_RECORD_FAILED, order_id=row.order_id
                        )
                    )
        except RunFailure as stopped:
            # Review WR-01: a run stopped mid-loop (a lost lock) still writes
            # its report, so the orders that ran, what each published and the
            # leftovers are on record. Every selected order that did not run
            # is not_processed with the stopping reason; the run still exits
            # 1 with the stopping failure line.
            _write_stopped_report(
                runtime,
                scan,
                planned,
                selected_ids,
                outcomes,
                review_acks,
                stopped=stopped,
                run_id=run_id,
                started_at=started_at,
                drop=drop,
            )
            raise

        data = _read_report_data(
            runtime,
            tuple(planned),
            loaded={
                order_id: outcome.target_tables
                for order_id, outcome in outcomes.items()
            },
        )
        _write_reports(
            runtime,
            scan,
            mode="batch",
            run_id=run_id,
            started_at=started_at,
            entries=_batch_entries(planned, selected_ids, outcomes, review_acks, data),
            collisions=_collisions(outcomes.values()),
            drop_folder=drop.summary,
            leftovers=data.leftovers,
        )

        statuses = [outcome.status for outcome in outcomes.values()]
        code = batch_plan.exit_code(statuses, drop_folder_failed=drop.run_failed)
        if forced_failure or data.failed:
            code = 1
        result = "completed_with_failures" if code else "completed"
        status_counts = {
            key: sum(1 for status in statuses if status is run_status)
            for run_status, key in _COUNT_KEYS
        }
        runtime.ledger.finish_run(run_id, result, counts)
        finished = True
        if not _emit_success(
            lambda: SuccessEvent.batch_run_finished(
                report_directory=run_id,
                result=result,
                order_count=len(statuses),
                **status_counts,
            )
        ):
            code = 1
        return code
    except (KeyboardInterrupt, SystemExit):
        finish_result = "interrupted"
        raise
    finally:
        if not finished:
            try:
                runtime.ledger.finish_run(run_id, finish_result, counts)
            except BaseException:
                pass


def _batch_entries(
    planned: Mapping[str, _Planned],
    selected_ids: set[str],
    outcomes: Mapping[str, OrderOutcome],
    review_acks: Mapping[str, tuple[str, ...]],
    data: _ReportData,
    *,
    stopped: RunFailure | None = None,
) -> dict[str, BatchOrderEntry]:
    """One report entry per scanned order. A selected order with no outcome
    exists only when the run was ``stopped`` mid-loop: it is
    ``not_processed`` with the stopping reason (review WR-01)."""

    entries: dict[str, BatchOrderEntry] = {}
    for order_id, item in planned.items():
        if order_id not in selected_ids:
            entries[order_id] = BatchOrderEntry(
                order_id=order_id,
                planned_action=item.decision.action.value,
                load_status=NOT_SELECTED,
                reason=_reason_value(item.decision.reason),
                target_tables=data.target_tables_for(order_id, ()),
                last_published=data.last_published_for(order_id),
                review_ack=review_acks.get(order_id, ()),
            )
            continue
        outcome = outcomes.get(order_id)
        if outcome is None:
            if stopped is None:
                raise KeyError(order_id)
            entries[order_id] = BatchOrderEntry(
                order_id=order_id,
                planned_action=item.decision.action.value,
                load_status=OrderRunStatus.NOT_PROCESSED.value,
                reason=stopped.reason.value,
                target_tables=data.target_tables_for(order_id, ()),
                last_published=data.last_published_for(order_id),
                review_ack=review_acks.get(order_id, ()),
            )
            continue
        entries[order_id] = BatchOrderEntry(
            order_id=order_id,
            planned_action=outcome.planned_action.value,
            load_status=outcome.status.value,
            reason=_reason_value(outcome.reason),
            target_tables=data.target_tables_for(order_id, outcome.target_tables),
            last_published=data.last_published_for(order_id),
            link_age_seconds=outcome.link_age_seconds,
            download_result=outcome.download_result,
            review_ack=outcome.review_ack,
            database_space=_database_space_row(outcome.database_space),
        )
    return entries


def _database_free_space(config: DatabaseDiskConfig) -> DatabaseFreeSpace:
    """D-263: the report's view of the configured check. The mode and its
    numbers only; ``paths`` and ``mount_point`` never reach batch.json."""

    return DatabaseFreeSpace(
        mode=config.mode,
        multiple=config.multiple,
        min_free_bytes=config.min_free_bytes,
        max_database_bytes=config.max_database_bytes,
    )


def _database_space_row(
    result: batch_local.DatabaseSpaceResult | None,
) -> DatabaseSpaceRow | None:
    """D-263: one gate result as the report's row; ``None`` stays ``None``."""

    if result is None:
        return None
    return DatabaseSpaceRow(
        outcome=result.outcome,
        kind=result.kind,
        unpacked_bytes=result.unpacked_bytes,
        required_bytes=result.required_bytes,
        measured_bytes=result.measured_bytes,
    )


def _write_stopped_report(
    runtime: BatchRuntime,
    scan: InventoryResult,
    planned: Mapping[str, _Planned],
    selected_ids: set[str],
    outcomes: Mapping[str, OrderOutcome],
    review_acks: Mapping[str, tuple[str, ...]],
    *,
    stopped: RunFailure,
    run_id: str,
    started_at: datetime,
    drop: DropFolderStep,
) -> None:
    """Review WR-01: the report of a run a ``RunFailure`` stopped mid-loop.

    Best effort and never masks ``stopped``: the caller re-raises it. A
    report that cannot be read or written renders its own failure line
    (``db_audit_read_failed``, ``batch_report_write_failed`` or
    ``internal_failure``) and nothing more. The audit reads are read-only
    and need no lock; the file lock is still held while the report is
    written.
    """

    try:
        data = _read_report_data(
            runtime,
            tuple(planned),
            loaded={
                order_id: outcome.target_tables
                for order_id, outcome in outcomes.items()
            },
        )
        _write_reports(
            runtime,
            scan,
            mode="batch",
            run_id=run_id,
            started_at=started_at,
            entries=_batch_entries(
                planned, selected_ids, outcomes, review_acks, data, stopped=stopped
            ),
            collisions=_collisions(outcomes.values()),
            drop_folder=drop.summary,
            leftovers=data.leftovers,
        )
    except RunFailure as error:
        _render_failure_safely(error.failure())
    except (KeyboardInterrupt, SystemExit):
        raise
    except Exception:
        _render_failure_safely(SafeFailure(ReasonCode.INTERNAL_FAILURE))


def _ledger_counts(outcomes) -> dict[str, int]:
    outcomes = list(outcomes)
    return {
        "order_count": len(outcomes),
        "published_count": sum(
            1 for outcome in outcomes if outcome.status is OrderRunStatus.PUBLISHED
        ),
        "failed_count": sum(
            1 for outcome in outcomes if outcome.status is OrderRunStatus.FAILED
        ),
    }


def _finish_dry_run(
    runtime: BatchRuntime,
    scan: InventoryResult,
    planned: Mapping[str, _Planned],
    selected: tuple[tuple[OrderInventory, Decision], ...],
    *,
    run_id: str,
    started_at: datetime,
    drop_folder: DropFolderSummary | None = None,
    review_acks: Mapping[str, tuple[str, ...]] | None = None,
) -> int:
    """D-157: report what a real run would do; touch nothing.

    Collisions stay ``not_yet_known``: no ownership check runs in a dry run.
    Exits 1 when the drop-folder plan hit a run failure or the report data
    could not be read.
    """

    review_acks = {} if review_acks is None else review_acks
    selected_ids = {row.order_id for row, _ in selected}
    data = _read_report_data(runtime, tuple(planned), loaded={})
    entries = {
        order_id: BatchOrderEntry(
            order_id=order_id,
            planned_action=item.decision.action.value,
            load_status=NOT_RUN if order_id in selected_ids else NOT_SELECTED,
            reason=_reason_value(item.decision.reason),
            target_tables=data.target_tables_for(order_id, ()),
            last_published=data.last_published_for(order_id),
            review_ack=review_acks.get(order_id, ()),
        )
        for order_id, item in planned.items()
    }
    code = 0
    if data.failed or (drop_folder is not None and drop_folder.run_failed is not False):
        code = 1
    for row, decision in selected:
        if not _emit_success(
            lambda: SuccessEvent.batch_order_planned(
                order_id=row.order_id,
                planned_action=decision.action,
                reason=_reason_value(decision.reason),
            )
        ):
            code = 1
    _write_reports(
        runtime,
        scan,
        mode="dry_run",
        run_id=run_id,
        started_at=started_at,
        entries=entries,
        drop_folder=drop_folder,
        leftovers=data.leftovers,
    )
    actionable = sum(
        1
        for _, decision in selected
        if decision.action in LOADING_ACTIONS
        or decision.action is PlannedAction.RECOGNISE_PUBLISHED
    )
    if not _emit_success(
        lambda: SuccessEvent.batch_plan_written(
            report_directory=run_id,
            order_count=len(scan.orders),
            actionable_count=actionable,
        )
    ):
        code = 1
    return code


# ------------------------------------------------------- drop folder (D-154)


_DROP_RUN_FAILURES = frozenset(
    {ReasonCode.ARTIFACT_WRITE_FAILED, ReasonCode.INTERNAL_FAILURE}
)


class _DropFolderRenderer:
    """The batch's copy of ``ingest_zip``'s drop-folder renderer (IN-06).

    ``process_drop_folder`` calls it once per entry as soon as that entry is
    final, so a file already committed and deleted is on stdout even if a
    later one fails. An ``artifact_write_failed`` or ``internal_failure``
    refusal is a run failure. So is a file that was ingested but is still in
    the drop folder (``zip_drop_file_not_removed``, D-178): its success line
    stands, its order is still processed, and the run exits 1, because the
    next run would ingest the file again. A line that cannot be rendered is a
    run failure too.
    """

    def __init__(self) -> None:
        self.accepted: list[str] = []
        self.not_removed: list[str] = []
        self.refused_count = 0
        self.ignored_count = 0
        self.run_failed = False

    def __call__(self, result: object) -> None:
        try:
            if isinstance(result, operator_zip.ZipRefused):
                self.refused_count += 1
                if result.reason in _DROP_RUN_FAILURES:
                    self.run_failed = True
                _render_failure_safely(result.failure())
            elif isinstance(result, operator_zip.ZipIngested):
                self.accepted.append(result.order_id)
                if not _emit_success(result.event):
                    self.run_failed = True
                if result.drop_file_removed is not True:
                    self.run_failed = True
                    self.not_removed.append(result.order_id)
                    _render_failure_safely(
                        SafeFailure(
                            ReasonCode.ZIP_DROP_FILE_NOT_REMOVED,
                            order_id=result.order_id,
                        )
                    )
            elif isinstance(result, operator_zip.ZipIgnored):
                self.ignored_count += 1
                if not _emit_success(result.event):
                    self.run_failed = True
            else:
                self.run_failed = True
                _render_failure_safely(SafeFailure(ReasonCode.INTERNAL_FAILURE))
        except (KeyboardInterrupt, SystemExit):
            raise
        except Exception:
            # One result that cannot be handled must not stop the files after it.
            self.run_failed = True

    def step(self) -> DropFolderStep:
        return DropFolderStep(
            summary=DropFolderSummary(
                configured=True,
                accepted_count=len(self.accepted),
                refused_count=self.refused_count,
                ignored_count=self.ignored_count,
                not_removed_order_ids=tuple(self.not_removed),
                run_failed=self.run_failed,
            ),
            supplied_order_ids=frozenset(self.accepted),
            run_failed=self.run_failed,
        )


def _preview_drop_folder(plan: operator_zip.DropFolderPlan) -> DropFolderPreview:
    """D-157: render the plan's ignored and refused entries and turn each
    acceptable zip into the ``LocalZip`` a real run would read after the
    move. The same run-failure rule as the real step applies."""

    run_failed = False
    local_zips: dict[str, LocalZip] = {}
    for result in plan.results:
        if isinstance(result, operator_zip.ZipIgnored):
            if not _emit_success(result.event):
                run_failed = True
        elif isinstance(result, operator_zip.ZipRefused):
            if result.reason in _DROP_RUN_FAILURES:
                run_failed = True
            _render_failure_safely(result.failure())
        elif isinstance(result, operator_zip.PlannedDropZip):
            local_zips[result.order_id] = LocalZip(
                LocalZipState.OK,
                sha256=result.sha256,
                message_fingerprint=result.message_fingerprint,
                byte_count=result.byte_count,
                source="operator_zip",
                supplied_this_run=True,
            )
        else:
            run_failed = True
            _render_failure_safely(SafeFailure(ReasonCode.INTERNAL_FAILURE))
    return DropFolderPreview(
        summary=DropFolderSummary(
            configured=True,
            accepted_count=plan.accepted_count,
            refused_count=plan.refused_count,
            ignored_count=plan.ignored_count,
            run_failed=run_failed,
        ),
        local_zips=local_zips,
    )


def _last_published_entry(record: object) -> object:
    """RPT-01b: the report's view of ``audit.read_last_published``.

    No record is ``none``. A record with no publication time (no marker for
    a table the order owns) or no message fingerprint cannot be stated
    honestly, so it is ``not_yet_known``; nothing is guessed.
    """

    if record is None:
        return NONE
    if not isinstance(record, audit.LastPublishedRecord):
        raise ValueError("not a LastPublishedRecord")
    if record.published_at is None or record.message_fingerprint is None:
        return NOT_YET_KNOWN
    return LastPublishedEntry(
        artifact_sha256=record.artifact_sha256,
        message_fingerprint=record.message_fingerprint,
        run_ts=record.run_ts,
        published_at=record.published_at,
        origin=record.origin,
    )


# ------------------------------------------------------- production runtime


class BatchDatabase(Protocol):
    """Every database call the production runtime makes (Plan 09-08).

    ``ProductionDatabase`` is the real one; tests pass a fake. ``lock()``
    returns a context manager yielding an object with ``check_alive()``.
    Exceptions keep their closed ``code`` (and ``target_table``,
    ``owner_order_id`` or ``staging_table``), which the batch maps to the
    order's one failure line.
    """

    ledger: BatchLedger

    def lock(self) -> AbstractContextManager: ...

    def preflight(self, dry_run: bool) -> None: ...

    def published(self, order_id: str, sha256: str) -> bool: ...

    def classify(
        self, run_ts: str, manifest_digest: str, target_tables: tuple[str, ...]
    ) -> publish.PublicationClassification: ...

    def owners(self, target_tables: tuple[str, ...]) -> Mapping[str, str | None]: ...

    def preflight_ownership(self, order_id: str, target_tables: tuple[str, ...]) -> None: ...

    def stage(self, discovered: DiscoveredRun) -> None: ...

    def publish(
        self, order_id: str, acquired: AcquiredZip, discovered: DiscoveredRun
    ) -> None: ...

    def verify_reader(self, target_tables: tuple[str, ...]) -> None: ...

    def last_published(self, order_id: str) -> audit.LastPublishedRecord | None: ...

    def owned_tables(self, order_id: str) -> tuple[str, ...]: ...

    def staging_tables(self) -> tuple[tuple[str, int], ...]: ...

    def database_size(self) -> int:
        """D-261: ``pg_database_size(current_database())`` over the loader's
        connection. An ``audit.AuditFailure`` propagates; the production
        runtime maps it to ``MeasurementFailed`` (D-260)."""
        ...

    def disk_free(self, mount_point: str) -> tuple[int, ...]:
        """D-262: the ``free_space`` of every nonzero-size
        ``pg_sys_disk_info()`` row for ``mount_point``, over the loader's
        connection. Zero rows is an empty tuple; an ``audit.AuditFailure``
        propagates and the production runtime maps it (D-260)."""
        ...


_READY_NOTIFICATION = "ready_notification"


class AuditLedger:
    """The real ``BatchLedger``: one committed ``audit.write_transaction`` per
    call (RESEARCH Pattern 11), so intake, outcome and run_orders rows each
    survive whatever happens to the order afterwards.

    ``begin_run`` and ``finish_run`` turn an audit failure into the run-level
    ``db_audit_record_failed``. The other writers let theirs propagate: the
    batch fails that one order with the failure's own code.
    """

    def __init__(self, policy: audit.AuditPolicy, password: str) -> None:
        if not isinstance(policy, audit.AuditPolicy):
            raise ValueError("policy must be an AuditPolicy")
        if not isinstance(password, str) or not password:
            raise ValueError("password must be a non-empty string")
        self._policy = policy
        self._password = password

    def _write(self):
        return audit.write_transaction(self._policy, self._password)

    def _record_batch_run(self, **fields) -> None:
        try:
            with self._write() as cursor:
                audit.record_batch_run(cursor, **fields)
        except audit.AuditFailure:
            raise RunFailure(ReasonCode.DB_AUDIT_RECORD_FAILED) from None

    def begin_run(self, run_id: str) -> None:
        self._record_batch_run(run_id=run_id, phase="started")

    def finish_run(self, run_id: str, result: str, counts: Mapping[str, int]) -> None:
        self._record_batch_run(
            run_id=run_id,
            phase="finished",
            result=result,
            order_count=counts["order_count"],
            published_count=counts["published_count"],
            failed_count=counts["failed_count"],
        )

    @staticmethod
    def _record_delivery(
        cursor,
        row: OrderInventory,
        *,
        sha256: str,
        byte_count: int,
        origin: str,
        message_fingerprint: str,
    ) -> None:
        """order, the selected ready message and the artifact, in the
        caller's transaction. Identical zip bytes already recorded under
        another order are refused, which rolls the transaction back and
        leaves the artifacts row with its first order (RESEARCH Pitfall 7)."""

        order_id = row.order_id
        selected = row.selected_message
        if not isinstance(selected, MessageRef):
            raise StepFailure(ReasonCode.INTERNAL_FAILURE)
        audit.record_order(cursor, order_id=order_id)
        audit.record_message(
            cursor,
            message_fingerprint=message_fingerprint,
            order_id=order_id,
            classification=_READY_NOTIFICATION,
            received_at=selected.received_datetime_utc,
        )
        inserted = audit.record_artifact(
            cursor,
            artifact_sha256=sha256,
            order_id=order_id,
            byte_count=byte_count,
            origin=origin,
            message_fingerprint=message_fingerprint,
        )
        if inserted is not True:
            owner = audit.read_artifact_order(cursor, artifact_sha256=sha256)
            if owner != order_id:
                raise StepFailure(ReasonCode.BATCH_ARTIFACT_ORDER_CONFLICT)

    def record_intake(self, row: OrderInventory, acquired: AcquiredZip) -> None:
        with self._write() as cursor:
            self._record_delivery(
                cursor,
                row,
                sha256=acquired.sha256,
                byte_count=acquired.byte_count,
                origin=acquired.source,
                message_fingerprint=acquired.message_fingerprint,
            )

    def record_published(
        self, order_id: str, acquired: AcquiredZip, discovered: DiscoveredRun
    ) -> None:
        with self._write() as cursor:
            audit.record_outcome(
                cursor,
                order_id=order_id,
                artifact_sha256=acquired.sha256,
                run_ts=discovered.run_timestamp,
                status=OrderRunStatus.PUBLISHED.value,
                reason=None,
            )

    def record_recognised(
        self, row: OrderInventory, local: LocalZip, proof: RecognitionProof
    ) -> None:
        """D-160: the delivery and a ``recognised`` outcome; no marker and no
        backfill (D-88), and nothing touches the live table."""

        with self._write() as cursor:
            self._record_delivery(
                cursor,
                row,
                sha256=local.sha256,
                byte_count=local.byte_count,
                origin=local.source,
                message_fingerprint=local.message_fingerprint,
            )
            audit.record_outcome(
                cursor,
                order_id=row.order_id,
                artifact_sha256=local.sha256,
                run_ts=proof.run_ts,
                status=OrderRunStatus.RECOGNISED.value,
                reason=PlanReason.PUBLISHED_BY_EARLIER_RUN.value,
            )

    def record_order_result(self, run_id: str, outcome: OrderOutcome) -> None:
        with self._write() as cursor:
            audit.record_run_order(
                cursor,
                audit.RunOrderRecord(
                    run_id=run_id,
                    order_id=outcome.order_id,
                    status=outcome.status.value,
                    reason=_reason_value(outcome.reason),
                    artifact_sha256=outcome.artifact_sha256,
                    message_fingerprint=outcome.message_fingerprint,
                    run_ts=outcome.run_ts,
                    review_ack=tuple(outcome.review_ack),
                    target_table=outcome.target_table,
                    owner_order_id=outcome.owner_order_id,
                    link_age_seconds=outcome.link_age_seconds,
                    download_result=outcome.download_result,
                ),
            )


class _CheckedLockSession:
    """The held advisory-lock session; a dead one stops the run."""

    def __init__(self, session) -> None:
        self._session = session

    def check_alive(self) -> None:
        try:
            self._session.check_alive()
        except (KeyboardInterrupt, SystemExit):
            raise
        except Exception:
            raise RunFailure(ReasonCode.BATCH_LOCK_LOST) from None


def _require_secret(value: object) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError("a password must be a non-empty string")
    return value


class ProductionDatabase:
    """The real ``BatchDatabase``. The loader password reaches every loader
    connection; the reader password reaches only publication (whose reader
    proof needs it) and reader verification."""

    def __init__(
        self,
        *,
        staging_policy: staging.StagingPolicy,
        publish_policy: publish.PublishPolicy,
        audit_policy: audit.AuditPolicy,
        loader_password: str,
        reader_password: str,
        fingerprint_hex_chars: int,
    ) -> None:
        if not isinstance(staging_policy, staging.StagingPolicy):
            raise ValueError("staging_policy must be a StagingPolicy")
        if not isinstance(publish_policy, publish.PublishPolicy):
            raise ValueError("publish_policy must be a PublishPolicy")
        if not isinstance(audit_policy, audit.AuditPolicy):
            raise ValueError("audit_policy must be an AuditPolicy")
        self._staging_policy = staging_policy
        self._publish_policy = publish_policy
        self._audit_policy = audit_policy
        self._loader_password = _require_secret(loader_password)
        self._reader_password = _require_secret(reader_password)
        self._fingerprint_hex_chars = evidence._require_fingerprint_length(
            fingerprint_hex_chars
        )
        self.ledger = AuditLedger(audit_policy, self._loader_password)

    @contextlib.contextmanager
    def lock(self):
        """D-171: the session advisory lock under the production key."""

        try:
            session = audit.acquire_batch_lock(
                self._audit_policy, self._loader_password, key=audit.BATCH_LOCK_KEY
            )
        except audit.BatchLockHeld:
            raise RunFailure(ReasonCode.BATCH_LOCK_HELD) from None
        except audit.ConnectionFailed:
            raise RunFailure(ReasonCode.DB_CONNECTION_FAILED) from None
        try:
            yield _CheckedLockSession(session)
        finally:
            session.close()

    def preflight(self, dry_run: bool) -> None:
        """The identity line, then (real runs only) the rolled-back staging
        privilege probe: a dry run makes no database change at all (D-157)."""

        try:
            identity = staging.read_database_identity(
                self._staging_policy, password=self._loader_password
            )
            render_event(
                SuccessEvent.database_identity(
                    host=identity.host,
                    port=identity.port,
                    dbname=identity.dbname,
                    role=identity.role,
                    server_version=identity.server_version,
                    postgis_version=identity.postgis_version,
                )
            )
            if dry_run is not True:
                staging.preflight_staging_privileges(
                    self._staging_policy, password=self._loader_password
                )
        except staging.StagingFailure as error:
            raise RunFailure(_coded_reason(error) or ReasonCode.INTERNAL_FAILURE) from None

    def database_size(self) -> int:
        # D-261: the loader's own connection (it holds CONNECT); the caller
        # maps an audit.AuditFailure to MeasurementFailed (D-260).
        with audit.read_transaction(self._audit_policy, self._loader_password) as cursor:
            return audit.read_database_size(cursor)

    def disk_free(self, mount_point: str) -> tuple[int, ...]:
        # D-262: needs EXECUTE on pg_sys_disk_info(), granted only by the
        # opt-in vicmap-provision-db --enable-system-stats (D-267).
        with audit.read_transaction(self._audit_policy, self._loader_password) as cursor:
            return audit.read_disk_info(cursor, mount_point=mount_point)

    def published(self, order_id: str, sha256: str) -> bool:
        try:
            with audit.read_transaction(self._audit_policy, self._loader_password) as cursor:
                shas = audit.read_published_shas(cursor, order_id=order_id)
        except audit.AuditFailure:
            raise StepFailure(ReasonCode.DB_AUDIT_READ_FAILED) from None
        return sha256 in shas

    def classify(
        self, run_ts: str, manifest_digest: str, target_tables: tuple[str, ...]
    ) -> publish.PublicationClassification:
        return publish.classify_publication_state(
            self._publish_policy,
            self._loader_password,
            run_timestamp=run_ts,
            manifest_digest=manifest_digest,
            target_tables=target_tables,
        )

    def owners(self, target_tables: tuple[str, ...]) -> Mapping[str, str | None]:
        with audit.read_transaction(self._audit_policy, self._loader_password) as cursor:
            return {
                table: audit.read_owner(cursor, target_table=table)
                for table in target_tables
            }

    def preflight_ownership(self, order_id: str, target_tables: tuple[str, ...]) -> None:
        """BATCH-04: read-only; ``claim_targets`` inside the promotion
        transaction stays the authority (PROHIB-39)."""

        with audit.read_transaction(self._audit_policy, self._loader_password) as cursor:
            audit.preflight_ownership(
                cursor,
                order_id=order_id,
                publish_schema=self._publish_policy.publish_schema,
                target_tables=target_tables,
            )

    def stage(self, discovered: DiscoveredRun) -> None:
        stage_order.stage_run_directory(
            discovered.run_directory,
            policy=self._staging_policy,
            password=self._loader_password,
            event_sink=render_event,
        )

    def publish(
        self, order_id: str, acquired: AcquiredZip, discovered: DiscoveredRun
    ) -> None:
        summary = publish_order.publish_run_directory(
            discovered.run_directory,
            order_id=order_id,
            artifact_path=acquired.path,
            policy=self._publish_policy,
            loader_password=self._loader_password,
            reader_password=self._reader_password,
            fingerprint_hex_chars=self._fingerprint_hex_chars,
            event_sink=render_event,
        )
        render_event(publish.summary_to_publication_event(summary))

    def verify_reader(self, target_tables: tuple[str, ...]) -> None:
        publish.verify_reader_access(
            self._publish_policy,
            reader_password=self._reader_password,
            published_tables=tuple(target_tables),
        )

    # RPT-01b, D-168: the report's audit-sourced fields, each one read-only
    # transaction.

    def last_published(self, order_id: str) -> audit.LastPublishedRecord | None:
        with audit.read_transaction(self._audit_policy, self._loader_password) as cursor:
            return audit.read_last_published(cursor, order_id=order_id)

    def owned_tables(self, order_id: str) -> tuple[str, ...]:
        with audit.read_transaction(self._audit_policy, self._loader_password) as cursor:
            return audit.read_owned_tables(cursor, order_id=order_id)

    def staging_tables(self) -> tuple[tuple[str, int], ...]:
        with audit.read_transaction(self._audit_policy, self._loader_password) as cursor:
            return audit.read_staging_tables(
                cursor, staging_schema=self._staging_policy.staging_schema
            )


class _RunLocks:
    """D-171/D-177: the file lock on ``runs/.batch.lock`` first, then the
    database lock, both before the scan. Neither is ever broken or taken
    over (PROHIB-35); both are released when the run ends, file lock last."""

    def __init__(self, run_root: Path, database: BatchDatabase) -> None:
        self._run_root = Path(run_root)
        self._database = database
        self._session = None

    @contextlib.contextmanager
    def hold(self):
        try:
            file_lock = runlock.acquire_run_lock(self._run_root)
        except runlock.RunLockHeld:
            raise RunFailure(ReasonCode.BATCH_LOCK_HELD) from None
        except runlock.RunLockUnavailable:
            raise RunFailure(ReasonCode.BATCH_LOCK_UNAVAILABLE) from None
        with file_lock, contextlib.ExitStack() as stack:
            try:
                session = stack.enter_context(self._database.lock())
            except RunFailure:
                raise
            except audit.BatchLockHeld:
                raise RunFailure(ReasonCode.BATCH_LOCK_HELD) from None
            except audit.AuditFailure as error:
                raise RunFailure(
                    _coded_reason(error) or ReasonCode.DB_CONNECTION_FAILED
                ) from None
            self._session = session
            try:
                yield
            finally:
                self._session = None

    def check_alive(self) -> None:
        session = self._session
        if session is None:
            raise RunFailure(ReasonCode.BATCH_LOCK_LOST)
        try:
            session.check_alive()
        except RunFailure:
            raise
        except (KeyboardInterrupt, SystemExit):
            raise
        except Exception:
            raise RunFailure(ReasonCode.BATCH_LOCK_LOST) from None


def _render_download_progress(progress: dict[str, object]) -> None:
    # A progress line that cannot be built or written never fails a download.
    try:
        render_progress(ProgressEvent.from_download_event(progress))
    except (KeyboardInterrupt, SystemExit):
        raise
    except Exception:
        pass


def production_runtime(
    config_path: Path,
    environ: Mapping[str, str],
    *,
    graph_factory: Callable[..., object],
    clock: Callable[[], datetime],
    session_factory: Callable[[], object] | None = None,
    database: BatchDatabase | None = None,
) -> BatchRuntime:
    """The locked, audited production runtime (D-98, Plan 09-08).

    Builds every step from ``vicmap.toml`` and the environment; contacts
    nothing, takes no lock and writes nothing until ``run_batch`` runs it.
    Both database passwords must be set, or this raises ``config_invalid``
    before any other work, so a run can never publish every order and then
    fail every reader check (RESEARCH Pitfall 6). The O365 credential in
    ``environ`` (read-only but tenant-wide) is only handed to the graph
    factory; no secret is ever rendered.

    The drop folder's intake policy is built exactly as ``ingest_zip.py``
    builds it; the optional ``[operator_zips]`` table is read when the run
    reaches its drop-folder step (Plan 09-09).
    """

    # run_baseline imports this module lazily; importing it back here, at
    # call time, keeps that one-way at import time.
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
    acquisition_config = load_config(config_path)
    discovery_config = read_mailbox.load_discovery_config(config_path)
    database_config = read_mailbox.load_database_config(config_path)
    batch_config = load_batch_config(config_path)
    disk_config = load_database_disk_config(config_path)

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
        staging_policy = staging.StagingPolicy(
            **connection,
            staging_schema=database_config.staging_schema,
            publish_schema=database_config.publish_schema,
            target_srid=database_config.target_srid,
            index_columns=database_config.index_columns,
            gt=database_config.gt,
            **timeouts,
        )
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
        download_policy = batch_download.download_policy_from_config(acquisition_config)
        origin_policy = batch_download.origin_policy_from_config(inventory_config)
        # Exactly as ingest_zip.py builds it, so the batch and the CLI share
        # one intake policy (D-151).
        zip_policy = operator_zip.ZipIntakePolicy(
            artifacts_dir=discovery_config.artifacts_dir,
            max_archive_bytes=acquisition_config.max_bytes,
            max_total_bytes=discovery_config.max_total_bytes,
            max_member_bytes=discovery_config.max_member_bytes,
            max_member_count=discovery_config.max_member_count,
            max_compression_ratio=discovery_config.max_compression_ratio,
            fingerprint_hex_chars=discovery_config.fingerprint_hex_chars,
        )
    except (ValueError, TypeError):
        raise AcquisitionFailure("config_invalid") from None

    n = inventory_config.fingerprint_hex_chars
    run_root = discovery_config.run_root
    artifacts_dir = discovery_config.artifacts_dir
    if database is None:
        database = ProductionDatabase(
            staging_policy=staging_policy,
            publish_policy=publish_policy,
            audit_policy=audit_policy,
            loader_password=loader_password,
            reader_password=reader_password,
            fingerprint_hex_chars=n,
        )
    if session_factory is None:
        import requests

        session_factory = requests.Session

    locks = _RunLocks(run_root, database)

    def scan() -> InventoryResult:
        return run_baseline.scan_inventory(
            inventory_config, environ, graph_factory=graph_factory, clock=clock
        )

    def resolve_target(row: OrderInventory):
        return batch_download.resolve_download_target(
            row,
            graph_factory=graph_factory,
            environ=environ,
            mailbox=inventory_config.mailbox,
            folder=inventory_config.folder,
            origin_policy=origin_policy,
            allowed_hosts=acquisition_config.allowed_hosts,
            allowed_url_prefixes=acquisition_config.allowed_url_prefixes,
            fingerprint_hex_chars=n,
        )

    def extra_space_ok() -> bool:
        # Review WR-02: the operator's extra mount points (for example the
        # Windows drive behind WSL's virtual disk); none configured passes.
        return batch_local.extra_space_ok(
            batch_config.free_space_check_paths, batch_config.min_free_bytes
        )

    def acquire(row: OrderInventory, local: LocalZip, decision: Decision) -> AcquiredZip:
        if decision.action is PlannedAction.DOWNLOAD:
            return batch_download.acquire_by_download(
                row,
                resolve_target=resolve_target,
                space_ok=lambda: (
                    batch_local.download_space_ok(artifacts_dir, acquisition_config.max_bytes)
                    and extra_space_ok()
                ),
                artifacts_dir=artifacts_dir,
                policy=download_policy,
                session_factory=session_factory,
                clock=clock,
                progress_sink=_render_download_progress,
            )
        if decision.action in (PlannedAction.USE_ZIP_ON_DISK, PlannedAction.USE_SUPPLIED_ZIP):
            if type(local) is not LocalZip or local.state is not LocalZipState.OK:
                raise StepFailure(ReasonCode.INTERNAL_FAILURE)
            path = Path(artifacts_dir) / f"Order_{row.order_id}.zip"
            # The sidecar alone is never trusted: re-hash before any ledger write.
            try:
                extraction.verify_artifact(
                    path, expected_sha256=local.sha256, expected_byte_count=local.byte_count
                )
            except extraction.ArchiveFailure as error:
                raise StepFailure(
                    _coded_reason(error) or ReasonCode.ARTIFACT_CHECKSUM_MISMATCH
                ) from None
            return AcquiredZip(
                path=path,
                sha256=local.sha256,
                byte_count=local.byte_count,
                message_fingerprint=local.message_fingerprint,
                source=local.source,
            )
        raise StepFailure(ReasonCode.INTERNAL_FAILURE)

    def ensure_unpack_space(acquired: AcquiredZip) -> None:
        # D-166 check 2; the zip, sidecar and intake rows stay.
        if not batch_local.unpack_space_ok(
            run_root, acquired.byte_count, batch_config.free_space_multiple
        ) or not extra_space_ok():
            raise StepFailure(
                ReasonCode.BATCH_INSUFFICIENT_SPACE_FOR_UNPACK,
                status=OrderRunStatus.SKIPPED_DISK_SPACE,
            )

    ensure_database_space = None
    if disk_config.mode == "local":
        # D-255, D-256: local mode exists only when configured, never
        # inferred. Called through the module attribute so tests can patch it.
        def ensure_database_space(
            discovered: DiscoveredRun,
        ) -> batch_local.DatabaseSpaceResult:
            return batch_local.database_space_local(
                discovered.run_directory,
                disk_config.paths,
                disk_config.multiple,
                disk_config.min_free_bytes,
            )

    elif disk_config.mode == "system_stats":
        # D-262: the server's own mount through the loader's connection, the
        # local rule, kind free. Any audit fault or malformed value is
        # unmeasurable (D-260); the mount point stays in the probe argument.
        def free() -> tuple[int, ...]:
            try:
                return database.disk_free(disk_config.mount_point)
            except (audit.AuditFailure, ValueError):
                raise batch_local.MeasurementFailed() from None

        def ensure_database_space(
            discovered: DiscoveredRun,
        ) -> batch_local.DatabaseSpaceResult:
            return batch_local.database_space_system_stats(
                discovered.run_directory,
                disk_config.multiple,
                disk_config.min_free_bytes,
                disk_free=free,
            )

    elif disk_config.mode == "budget":
        # D-261: the loader's own connection, no floor, kind budget. Any
        # audit fault or malformed value is unmeasurable, never
        # db_audit_read_failed and never a pass (D-260).
        def size() -> int:
            try:
                return database.database_size()
            except (audit.AuditFailure, ValueError):
                raise batch_local.MeasurementFailed() from None

        def ensure_database_space(
            discovered: DiscoveredRun,
        ) -> batch_local.DatabaseSpaceResult:
            return batch_local.database_space_budget(
                discovered.run_directory,
                disk_config.multiple,
                disk_config.max_database_bytes,
                database_size=size,
            )

    elif disk_config.mode != "off":
        # load_database_disk_config is closed over its modes; an unknown one
        # here is a programming error, refused before any order runs.
        raise ValueError("unknown database_disk mode")

    def load_drop_dir() -> Path | None:
        """IN-03: ``drop_dir`` only through ``load_operator_zip_config``, whose
        overlap rule covers artifacts/, runs/ and reports/. No table is an
        unconfigured drop folder; anything else stops the run."""

        try:
            zip_config = load_operator_zip_config(
                config_path,
                artifacts_dir=artifacts_dir,
                run_root=run_root,
                report_root=inventory_config.report_root,
            )
        except AcquisitionFailure as error:
            if error.failure.reason is ReasonCode.ZIP_DROP_DIR_NOT_CONFIGURED:
                return None
            raise RunFailure(ReasonCode.CONFIG_INVALID) from None
        return zip_config.drop_dir

    def drop_folder(scan: InventoryResult) -> DropFolderStep:
        """D-154: ZIP-02 through the batch, with the run's own scan (D-139)."""

        drop_dir = load_drop_dir()
        if drop_dir is None:
            return DropFolderStep(DropFolderSummary(configured=False))
        renderer = _DropFolderRenderer()
        try:
            outcome = operator_zip.process_drop_folder(
                drop_dir,
                inventory_source=lambda: scan,
                policy=zip_policy,
                clock=clock,
                on_result=renderer,
            )
        except operator_zip.OperatorZipRunFailure as error:
            renderer.run_failed = True
            _render_failure_safely(error.failure())
        else:
            if not _emit_success(outcome.summary_event):
                renderer.run_failed = True
        return renderer.step()

    def plan_drop_folder(scan: InventoryResult) -> DropFolderPreview:
        """D-157: the read-only plan; nothing is copied, moved or deleted."""

        drop_dir = load_drop_dir()
        if drop_dir is None:
            return DropFolderPreview(DropFolderSummary(configured=False))
        try:
            plan = operator_zip.plan_drop_folder(drop_dir, inventory=scan, policy=zip_policy)
        except operator_zip.OperatorZipRunFailure as error:
            _render_failure_safely(error.failure())
            return DropFolderPreview(DropFolderSummary(configured=True, run_failed=True))
        return _preview_drop_folder(plan)

    def leftovers() -> tuple[LeftoverEntry, ...]:
        """D-168: run folders a cleanup did not empty (a cleaned one holds
        only its proof files and is not listed) and staging tables. The
        batch never drops a staging table; the operator's explicit
        ``prune_staging.py`` does (review WR-03)."""

        found = [
            LeftoverEntry(
                kind=directory.kind,
                byte_count=directory.byte_count,
                order_id=directory.order_id,
                run_ts=directory.run_ts,
            )
            for directory in batch_local.leftover_run_directories(run_root)
        ]
        found.extend(
            LeftoverEntry(kind="staging_table", byte_count=size, staging_table=name)
            for name, size in database.staging_tables()
        )
        return tuple(found)

    return BatchRuntime(
        scan=scan,
        fingerprint_hex_chars=n,
        report_root=inventory_config.report_root,
        locks=locks.hold,
        preflight=lambda dry_run: database.preflight(dry_run),
        check_alive=locks.check_alive,
        ledger=database.ledger,
        local_zip=lambda order_id: read_local_zip(
            artifacts_dir, order_id, fingerprint_hex_chars=n
        ),
        published=lambda order_id, sha256: database.published(order_id, sha256),
        recognition=lambda order_id, local: batch_local.recognise_published(
            run_root=run_root,
            artifacts_dir=artifacts_dir,
            order_id=order_id,
            local=local,
            classify=database.classify,
            owners=database.owners,
        ),
        acquire=acquire,
        ensure_unpack_space=ensure_unpack_space,
        discover=make_discover_step(discovery_config, clock=clock, event_sink=render_event),
        preflight_ownership=lambda order_id, discovered: database.preflight_ownership(
            order_id, discovered.target_tables
        ),
        stage=lambda discovered: database.stage(discovered),
        publish=lambda order_id, acquired, discovered: database.publish(
            order_id, acquired, discovered
        ),
        verify_recognised=lambda proof: database.verify_reader(proof.target_tables),
        cleanup=lambda discovered: batch_local.clean_run_directory(
            run_root, discovered.manifest.order_id, discovered.run_timestamp
        ),
        cleanup_run=lambda order_id, run_ts: batch_local.clean_run_directory(
            run_root, order_id, run_ts
        ),
        drop_folder=drop_folder,
        plan_drop_folder=plan_drop_folder,
        last_published=lambda order_id: _last_published_entry(
            database.last_published(order_id)
        ),
        owned_tables=lambda order_id: tuple(database.owned_tables(order_id)),
        leftovers=leftovers,
        ensure_database_space=ensure_database_space,
        database_free_space=_database_free_space(disk_config),
    )
