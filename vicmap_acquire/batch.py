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
tested offline with fakes and the production runtime (locks, audit ledger,
downloader, staging, publish, cleanup, recognition) is assembled elsewhere.
Output is closed-vocabulary only: ``SuccessEvent``/``ProgressEvent`` lines
on stdout, ``SafeFailure`` lines on stderr, and the two redacted report
files. No path, URL, subject, message ID or credential is ever printed or
written (RPT-03).
"""

from __future__ import annotations

import os
import stat
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from enum import Enum
from pathlib import Path
from typing import Callable, Mapping, Protocol

import discover_order
from vicmap_acquire import batch_plan, evidence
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
from vicmap_acquire.config import AcquisitionFailure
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
    NOT_RUN,
    NOT_SELECTED,
    BatchOrderEntry,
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
            runtime.stage(discovered)
            runtime.publish(order_id, acquired, discovered)
            runtime.ledger.record_published(order_id, acquired, discovered)
        except RunFailure:
            raise
        except (KeyboardInterrupt, SystemExit):
            raise
        except Exception as error:
            return _failed_outcome(row, decision, progress, error)

        reason: ReasonCode | None = None
        failure: SafeFailure | None = None
        try:
            runtime.cleanup(discovered)
        except RunFailure:
            raise
        except (KeyboardInterrupt, SystemExit):
            raise
        except Exception:
            # The publish is durable (RESEARCH A10): the order stays
            # published; only the unpacked delivery is left behind.
            reason = ReasonCode.BATCH_CLEANUP_FAILED
            failure = SafeFailure(reason, order_id=order_id)
            _render_failure_safely(failure)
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
        return OrderOutcome(
            order_id=order_id,
            planned_action=action,
            status=OrderRunStatus.RECOGNISED,
            reason=PlanReason.PUBLISHED_BY_EARLIER_RUN,
            failure=None,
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
    runtime: BatchRuntime, scan: InventoryResult, *, dry_run: bool
) -> dict[str, _Planned]:
    """Read each order's local and ledger state and decide its action.

    ``published`` and ``recognition`` are read only for a row whose zip on
    disk belongs to the selected delivery, i.e. one ``decide_action`` would
    otherwise load from disk. A ``StepFailure`` from these reads fails that
    one order in a real run; in a dry run it propagates (no report).
    """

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
            local = runtime.local_zip(row.order_id)
            if type(local) is not LocalZip:
                raise StepFailure(ReasonCode.INTERNAL_FAILURE)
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
) -> None:
    """inventory.json then batch.json, in ``reports/<run_id>/`` (D-157).

    Both are assembled before either is written, so an unsafe value never
    leaves a half-written report directory.
    """

    n = runtime.fingerprint_hex_chars
    inventory_report = assemble_inventory_report(scan, fingerprint_hex_chars=n)
    batch_report = assemble_batch_report(
        scan, mode=mode, run_id=run_id, entries=entries, fingerprint_hex_chars=n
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


def run_batch(
    runtime: BatchRuntime, options: BatchOptions, *, clock: Callable[[], datetime]
) -> int:
    """Run one batch (or ``--dry-run``) and return its exit code (D-164).

    Locks are taken before the scan (D-171/D-177). A dry run reads, decides
    and reports only: no ledger call and no step call (D-157). A real run
    processes the plan in D-158 order with per-order isolation, writes
    inventory.json and batch.json, records the finish, and exits 1 when any
    order failed or was skipped for disk space. A failure that stops the
    whole run renders one failure line and returns 1; once ``begin_run``
    has been recorded, the run's finish is recorded (while the locks are
    still held) as ``run_failed`` or ``interrupted`` however it ends.
    """

    started_at = clock()
    run_id = report_directory_name(started_at)
    try:
        with runtime.locks():
            runtime.preflight(options.dry_run)
            if options.dry_run:
                scan = runtime.scan()
                planned = _gather(runtime, scan, dry_run=True)
                selected = batch_plan.select_orders(
                    batch_plan.order_plan(
                        (item.row, item.decision) for item in planned.values()
                    ),
                    frozenset(options.order_filter),
                )
                return _finish_dry_run(
                    runtime, scan, planned, selected, run_id=run_id, started_at=started_at
                )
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
        planned = _gather(runtime, scan, dry_run=False)
        selected = batch_plan.select_orders(
            batch_plan.order_plan((item.row, item.decision) for item in planned.values()),
            frozenset(options.order_filter),
        )
        selected_ids = {row.order_id for row, _ in selected}

        outcomes: dict[str, OrderOutcome] = {}
        forced_failure = False
        for row, decision in selected:
            # A lost database lock (RunFailure) stops the loop: this order
            # and the rest are not processed.
            runtime.check_alive()
            item = planned[row.order_id]
            if item.read_failure is not None:
                outcome = _failed_outcome(row, decision, _Progress(), item.read_failure)
            else:
                outcome = process_order(
                    runtime, row, decision, item.local, item.proof, run_id=run_id
                )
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
            try:
                runtime.ledger.record_order_result(run_id, outcome)
            except RunFailure:
                raise
            except (KeyboardInterrupt, SystemExit):
                raise
            except Exception:
                forced_failure = True
                _render_failure_safely(
                    SafeFailure(ReasonCode.DB_AUDIT_RECORD_FAILED, order_id=row.order_id)
                )

        entries: dict[str, BatchOrderEntry] = {}
        for order_id, item in planned.items():
            if order_id not in selected_ids:
                entries[order_id] = BatchOrderEntry(
                    order_id=order_id,
                    planned_action=item.decision.action.value,
                    load_status=NOT_SELECTED,
                    reason=_reason_value(item.decision.reason),
                )
                continue
            outcome = outcomes[order_id]
            entries[order_id] = BatchOrderEntry(
                order_id=order_id,
                planned_action=outcome.planned_action.value,
                load_status=outcome.status.value,
                reason=_reason_value(outcome.reason),
                target_tables=outcome.target_tables or None,
                link_age_seconds=outcome.link_age_seconds,
                download_result=outcome.download_result,
                review_ack=outcome.review_ack,
            )
        _write_reports(
            runtime, scan, mode="batch", run_id=run_id, started_at=started_at,
            entries=entries,
        )

        statuses = [outcome.status for outcome in outcomes.values()]
        code = batch_plan.exit_code(statuses)
        if forced_failure:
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
) -> int:
    """D-157: report what a real run would do; touch nothing."""

    selected_ids = {row.order_id for row, _ in selected}
    entries = {
        order_id: BatchOrderEntry(
            order_id=order_id,
            planned_action=item.decision.action.value,
            load_status=NOT_RUN if order_id in selected_ids else NOT_SELECTED,
            reason=_reason_value(item.decision.reason),
        )
        for order_id, item in planned.items()
    }
    code = 0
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
        runtime, scan, mode="dry_run", run_id=run_id, started_at=started_at,
        entries=entries,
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
