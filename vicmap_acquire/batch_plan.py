"""The batch's pure decisions (D-154, D-155, D-158, D-159, D-164).

Every function here is a pure function of values: which action each scanned
order gets, the order the actions run in, the ``--order`` filter and the
exit code. The filesystem, the database and the drop folder are read by the
caller and handed in as values (``LocalZip``, ``published``,
``recognisable``), so the whole table can be tested without I/O.

Plan 09-02 proves this module against an independent differential oracle.
It must therefore never import the drop-folder intake's own decision
function: the two share inputs (the scan row), never logic, or the oracle
would prove nothing.

Statuses and notes are judged by exact type (``type(x) is OrderStatus``),
so a lookalike string can never pass as a clean, downloadable order; any
row that is not provably clean is held for review (fail closed).
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime
from enum import Enum
from pathlib import Path
from typing import Iterable, Mapping

from vicmap_acquire import evidence
from vicmap_acquire.inventory import (
    InventoryNote,
    InventoryResult,
    MessageNote,
    OrderInventory,
    OrderStatus,
)


class PlannedAction(str, Enum):
    DOWNLOAD = "download"
    USE_SUPPLIED_ZIP = "use_supplied_zip"
    USE_ZIP_ON_DISK = "use_zip_on_disk"
    SKIP_ALREADY_PUBLISHED = "skip_already_published"
    RECOGNISE_PUBLISHED = "recognise_published"
    HOLD_FOR_REVIEW = "hold_for_review"
    WAIT_FOR_ZIP = "wait_for_zip"
    NOT_PROCESSED = "not_processed"


class OrderRunStatus(str, Enum):
    PUBLISHED = "published"
    RECOGNISED = "recognised"
    SKIPPED_PUBLISHED = "skipped_published"
    FAILED = "failed"
    SKIPPED_DISK_SPACE = "skipped_disk_space"
    WAITING_FOR_ZIP = "waiting_for_zip"
    HELD_FOR_REVIEW = "held_for_review"
    NOT_PROCESSED = "not_processed"


class PlanReason(str, Enum):
    ORDER_ISSUE = "order_issue"
    NO_READY_NOTIFICATION = "no_ready_notification"
    NEEDS_REVIEW_ANOMALY = "needs_review_anomaly"
    NEEDS_REVIEW_FALLBACK = "needs_review_fallback"
    NEEDS_REVIEW_NEWER_UNAUTHENTICATED = "needs_review_newer_unauthenticated"
    AWAITING_OPERATOR_ZIP = "awaiting_operator_zip"
    ALREADY_PUBLISHED = "already_published"
    PUBLISHED_BY_EARLIER_RUN = "published_by_earlier_run"


class LocalZipState(str, Enum):
    NONE = "none"
    BAD = "bad"
    OK = "ok"


_ARTIFACT_ORIGINS = frozenset({"email_download", "operator_zip"})
_FAILURE_STATUSES = frozenset({OrderRunStatus.FAILED, OrderRunStatus.SKIPPED_DISK_SPACE})
_DIGITS = frozenset("0123456789")
_HEX = frozenset("0123456789abcdef")


def _is_count(value: object) -> bool:
    return not isinstance(value, bool) and isinstance(value, int) and value >= 0


def _is_hex(value: object, low: int, high: int) -> bool:
    return (
        isinstance(value, str)
        and low <= len(value) <= high
        and all(character in _HEX for character in value)
    )


def _is_run_timestamp(value: object) -> bool:
    """``%Y%m%dT%H%M%SZ``: discover_order's run-folder name shape."""

    return (
        isinstance(value, str)
        and len(value) == 16
        and value[8] == "T"
        and value[15] == "Z"
        and all(character in _DIGITS for character in value[:8] + value[9:15])
    )


@dataclass(frozen=True)
class LocalZip:
    """What ``artifacts/`` holds for one order, read by the caller.

    ``NONE``: neither the zip nor its sidecar. ``BAD``: only one of them, or
    a sidecar that does not validate. ``OK``: both, with the sidecar's
    validated values. ``supplied_this_run`` marks a zip the drop folder
    accepted in this run (D-154).
    """

    state: LocalZipState
    sha256: str | None = None
    message_fingerprint: str | None = None
    byte_count: int | None = None
    source: str | None = None
    supplied_this_run: bool = False

    def __post_init__(self) -> None:
        if type(self.state) is not LocalZipState:
            raise ValueError("state must be a LocalZipState")
        if not isinstance(self.supplied_this_run, bool):
            raise ValueError("supplied_this_run must be a bool")
        if self.state is LocalZipState.OK:
            if not _is_hex(self.sha256, 64, 64):
                raise ValueError("sha256 must be 64 lowercase hex characters")
            if not _is_hex(self.message_fingerprint, 8, 64):
                raise ValueError("message_fingerprint must be 8-64 lowercase hex characters")
            if not _is_count(self.byte_count):
                raise ValueError("byte_count must be a non-negative integer")
            if self.source not in _ARTIFACT_ORIGINS or not isinstance(self.source, str):
                raise ValueError("source must be email_download or operator_zip")
            return
        if (
            self.sha256 is not None
            or self.message_fingerprint is not None
            or self.byte_count is not None
            or self.source is not None
            or self.supplied_this_run
        ):
            raise ValueError("a missing or bad local zip carries no values")


@dataclass(frozen=True)
class Decision:
    action: PlannedAction
    reason: PlanReason | None


@dataclass(frozen=True)
class RecognitionProof:
    """D-160: the earlier run whose publication the live tables still match."""

    run_ts: str
    manifest_digest: str
    target_tables: tuple[str, ...]

    def __post_init__(self) -> None:
        if not _is_run_timestamp(self.run_ts):
            raise ValueError("run_ts must be a run-folder timestamp")
        if not _is_hex(self.manifest_digest, 64, 64):
            raise ValueError("manifest_digest must be 64 lowercase hex characters")
        if not isinstance(self.target_tables, tuple) or not self.target_tables:
            raise ValueError("target_tables must be a non-empty tuple")
        for table in self.target_tables:
            evidence._require_target_table(table)


@dataclass(frozen=True)
class AcquiredZip:
    """A zip on disk, with its sidecar's values, ready for discovery."""

    path: Path
    sha256: str
    byte_count: int
    message_fingerprint: str
    source: str
    link_age_seconds: int | None = None
    download_result: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.path, Path):
            raise TypeError("path must be a Path")
        if not _is_hex(self.sha256, 64, 64):
            raise ValueError("sha256 must be 64 lowercase hex characters")
        if not _is_count(self.byte_count):
            raise ValueError("byte_count must be a non-negative integer")
        if not _is_hex(self.message_fingerprint, 8, 64):
            raise ValueError("message_fingerprint must be 8-64 lowercase hex characters")
        if self.source not in _ARTIFACT_ORIGINS or not isinstance(self.source, str):
            raise ValueError("source must be email_download or operator_zip")
        if self.link_age_seconds is not None and not _is_count(self.link_age_seconds):
            raise ValueError("link_age_seconds must be a non-negative integer")
        if self.download_result is not None and (
            not isinstance(self.download_result, str)
            or not self.download_result
            or not all(c in "abcdefghijklmnopqrstuvwxyz0123456789_" for c in self.download_result)
        ):
            raise ValueError("download_result must be a closed snake_case value")


class StepFailure(RuntimeError):
    """One order's step failed with a closed reason; the run continues.

    ``status`` is ``FAILED`` or ``SKIPPED_DISK_SPACE`` (D-164: both make the
    run exit non-zero). The optional scalars are passed to the order's one
    ``SafeFailure`` line and its audit row.
    """

    def __init__(
        self,
        reason: evidence.ReasonCode,
        *,
        status: OrderRunStatus = OrderRunStatus.FAILED,
        target_table: str | None = None,
        owner_order_id: str | None = None,
        staging_table: str | None = None,
        link_age_seconds: int | None = None,
        download_result: str | None = None,
    ) -> None:
        if not isinstance(reason, evidence.ReasonCode):
            raise TypeError("reason must be a ReasonCode")
        if type(status) is not OrderRunStatus or status not in _FAILURE_STATUSES:
            raise ValueError("status must be failed or skipped_disk_space")
        if target_table is not None:
            evidence._require_target_table(target_table)
        if staging_table is not None:
            evidence._require_target_table(staging_table)
        if owner_order_id is not None:
            evidence._require_order_id(owner_order_id)
        if link_age_seconds is not None and not _is_count(link_age_seconds):
            raise ValueError("link_age_seconds must be a non-negative integer")
        super().__init__(reason.value)
        self.reason = reason
        self.status = status
        self.target_table = target_table
        self.owner_order_id = owner_order_id
        self.staging_table = staging_table
        self.link_age_seconds = link_age_seconds
        self.download_result = download_result

    def failure(self, order_id: str) -> evidence.SafeFailure:
        return evidence.SafeFailure(
            self.reason,
            order_id=order_id,
            target_table=self.target_table,
            owner_order_id=self.owner_order_id,
            staging_table=self.staging_table,
        )


class RunFailure(RuntimeError):
    """A failure that stops the whole run (lock, config, scan, --order)."""

    def __init__(self, reason: evidence.ReasonCode) -> None:
        if not isinstance(reason, evidence.ReasonCode):
            raise TypeError("reason must be a ReasonCode")
        super().__init__(reason.value)
        self.reason = reason

    def failure(self) -> evidence.SafeFailure:
        return evidence.SafeFailure(self.reason)


CLEAN_NOTES = frozenset({InventoryNote.EARLIER_ORDER_ISSUE})
LOADING_ACTIONS = frozenset(
    {
        PlannedAction.DOWNLOAD,
        PlannedAction.USE_SUPPLIED_ZIP,
        PlannedAction.USE_ZIP_ON_DISK,
    }
)
_HOLDABLE_NOTES = CLEAN_NOTES | {InventoryNote.NEWER_UNAUTHENTICATED_MESSAGE}


def _note_value(note: object) -> InventoryNote | None:
    """The note's InventoryNote, or None for anything that is not exactly one."""

    if type(note) is not MessageNote or type(note.note) is not InventoryNote:
        return None
    return note.note


def decide_action(
    row: OrderInventory,
    *,
    fp_selected: str | None,
    local: LocalZip,
    published: bool,
    recognisable: bool,
) -> Decision:
    """Return the one planned action for a scanned order; first match wins.

    1-2: order-issue and no-ready orders are never processed (D-94/D-95).
    3-5: a row that is not provably clean is held (D-154, D-155, IN-01); a
    row that fell back to an older ready email is never loaded from it.
    6-8: a zip on disk from the selected delivery is skipped when published
    (D-159), recognised when an earlier run's publication still holds
    (D-160), and loaded otherwise (D-162 retry).
    9-10: otherwise a live link is downloaded and an expired one waits.
    """

    status = row.status
    if type(status) is OrderStatus and status is OrderStatus.ORDER_ISSUE:
        return Decision(PlannedAction.NOT_PROCESSED, PlanReason.ORDER_ISSUE)
    if type(status) is OrderStatus and status is OrderStatus.NO_READY_NOTIFICATION:
        return Decision(PlannedAction.NOT_PROCESSED, PlanReason.NO_READY_NOTIFICATION)
    if (
        type(status) is not OrderStatus
        or status not in (OrderStatus.DOWNLOADABLE, OrderStatus.EXPIRED)
        or row.selected_message is None
        or row.link_expires_at is None
    ):
        return Decision(PlannedAction.HOLD_FOR_REVIEW, PlanReason.NEEDS_REVIEW_ANOMALY)

    notes = row.notes if isinstance(row.notes, tuple) else None
    note_values = None if notes is None else [_note_value(note) for note in notes]
    if (
        row.fallback_used is not False
        or not isinstance(row.anomalies, tuple)
        or row.anomalies
        or note_values is None
        or any(value is None or value not in _HOLDABLE_NOTES for value in note_values)
    ):
        reason = (
            PlanReason.NEEDS_REVIEW_FALLBACK
            if row.fallback_used is True
            else PlanReason.NEEDS_REVIEW_ANOMALY
        )
        return Decision(PlannedAction.HOLD_FOR_REVIEW, reason)
    if InventoryNote.NEWER_UNAUTHENTICATED_MESSAGE in note_values:
        return Decision(
            PlannedAction.HOLD_FOR_REVIEW, PlanReason.NEEDS_REVIEW_NEWER_UNAUTHENTICATED
        )

    if (
        type(local) is LocalZip
        and local.state is LocalZipState.OK
        and isinstance(fp_selected, str)
        and local.message_fingerprint == fp_selected
    ):
        if published is True:
            return Decision(
                PlannedAction.SKIP_ALREADY_PUBLISHED, PlanReason.ALREADY_PUBLISHED
            )
        if recognisable is True:
            return Decision(
                PlannedAction.RECOGNISE_PUBLISHED, PlanReason.PUBLISHED_BY_EARLIER_RUN
            )
        return Decision(
            PlannedAction.USE_SUPPLIED_ZIP
            if local.supplied_this_run
            else PlannedAction.USE_ZIP_ON_DISK,
            None,
        )

    if status is OrderStatus.DOWNLOADABLE:
        return Decision(PlannedAction.DOWNLOAD, None)
    return Decision(PlannedAction.WAIT_FOR_ZIP, PlanReason.AWAITING_OPERATOR_ZIP)


_NO_OP_STATUS = {
    PlannedAction.SKIP_ALREADY_PUBLISHED: OrderRunStatus.SKIPPED_PUBLISHED,
    PlannedAction.HOLD_FOR_REVIEW: OrderRunStatus.HELD_FOR_REVIEW,
    PlannedAction.WAIT_FOR_ZIP: OrderRunStatus.WAITING_FOR_ZIP,
    PlannedAction.NOT_PROCESSED: OrderRunStatus.NOT_PROCESSED,
}


def no_op_outcome(decision: Decision) -> tuple[OrderRunStatus, PlanReason | None]:
    """The final status of an order whose action runs no step."""

    status = _NO_OP_STATUS.get(decision.action)
    if status is None:
        raise ValueError("this action runs steps; it has no no-op outcome")
    return status, decision.reason


def order_plan(
    planned: Iterable[tuple[OrderInventory, Decision]],
) -> tuple[tuple[OrderInventory, Decision], ...]:
    """D-158: loading actions on downloadable rows first, soonest link expiry
    first (ties by order ID); then loading actions on expired rows by order
    ID; then every other row by order ID."""

    planned = tuple(planned)

    def key(item: tuple[OrderInventory, Decision]):
        row, decision = item
        loading = decision.action in LOADING_ACTIONS
        if (
            loading
            and type(row.status) is OrderStatus
            and row.status is OrderStatus.DOWNLOADABLE
            and isinstance(row.link_expires_at, datetime)
        ):
            return (0, row.link_expires_at.timestamp(), row.order_id)
        if loading:
            return (1, 0.0, row.order_id)
        return (2, 0.0, row.order_id)

    return tuple(sorted(planned, key=key))


def select_orders(
    planned: tuple[tuple[OrderInventory, Decision], ...],
    order_filter: frozenset[str],
) -> tuple[tuple[OrderInventory, Decision], ...]:
    """D-157: ``--order`` only removes rows; it never changes a decision.

    Naming an order the scan did not find stops the run before any step.
    """

    planned = tuple(planned)
    order_filter = frozenset(order_filter)
    if not order_filter:
        return planned
    scanned = {row.order_id for row, _ in planned}
    if not order_filter <= scanned:
        raise RunFailure(evidence.ReasonCode.BATCH_ORDER_NOT_IN_INBOX)
    return tuple(item for item in planned if item[0].order_id in order_filter)


def exit_code(
    statuses: Iterable[OrderRunStatus], *, drop_folder_failed: bool = False
) -> int:
    """D-164: 1 when any order failed or was skipped for disk space, or a
    drop file was left behind; 0 for every other outcome."""

    if not isinstance(drop_folder_failed, bool):
        raise ValueError("drop_folder_failed must be a bool")
    failed = drop_folder_failed
    for status in statuses:
        if type(status) is not OrderRunStatus:
            raise ValueError("every status must be an OrderRunStatus")
        if status in _FAILURE_STATUSES:
            failed = True
    return 1 if failed else 0


def run_result(
    statuses: Iterable[OrderRunStatus], *, drop_folder_failed: bool = False
) -> str:
    """``completed_with_failures`` exactly when ``exit_code`` is 1."""

    if exit_code(statuses, drop_folder_failed=drop_folder_failed):
        return "completed_with_failures"
    return "completed"


def _is_flagged_note(note: object) -> bool:
    """True only for a real MessageNote carrying the IN-01 InventoryNote."""

    return _note_value(note) is InventoryNote.NEWER_UNAUTHENTICATED_MESSAGE


def apply_acknowledgements(
    result: InventoryResult,
    acknowledgements: Iterable[tuple[str, str]],
    *,
    fingerprint_hex_chars: int,
) -> tuple[InventoryResult, Mapping[str, tuple[str, ...]]]:
    """D-156 / IN-01: the ``--accept-review ORDER:FP`` pre-pass.

    A row's ``newer_unauthenticated_message`` notes are removed only when
    every one of them is acknowledged by its exact message fingerprint, so a
    different newer message needs its own acknowledgement. Matching is whole
    string equality at exactly ``fingerprint_hex_chars`` characters; a prefix
    never matches. An acknowledgement that matches nothing (an order not in
    the scan, or no flagged message with that fingerprint) stops the run:
    a stale flag must not silently pass.

    Only notes are removed. Status, selection, link expiry, fallback and
    anomalies are untouched: the acknowledgement clears a hold, it never
    selects or trusts the unauthenticated message (PROHIB-36).

    Returns the new result and, per acknowledged order, its matched
    fingerprints sorted.
    """

    fingerprint_hex_chars = evidence._require_fingerprint_length(fingerprint_hex_chars)
    unmatched = RunFailure(evidence.ReasonCode.BATCH_REVIEW_ACK_UNMATCHED)

    wanted: dict[str, set[str]] = {}
    for acknowledgement in acknowledgements:
        if type(acknowledgement) is not tuple or len(acknowledgement) != 2:
            raise unmatched
        order_id, flagged = acknowledgement
        if type(order_id) is not str or not _is_hex(
            flagged, fingerprint_hex_chars, fingerprint_hex_chars
        ):
            raise unmatched
        wanted.setdefault(order_id, set()).add(flagged)
    if not wanted:
        return result, {}

    positions: dict[str, list[int]] = {}
    for index, row in enumerate(result.orders):
        positions.setdefault(row.order_id, []).append(index)

    orders = list(result.orders)
    matched: dict[str, tuple[str, ...]] = {}
    for order_id, fingerprints in wanted.items():
        found = positions.get(order_id, [])
        if len(found) != 1:
            raise unmatched
        (index,) = found
        row = orders[index]
        notes = row.notes if isinstance(row.notes, tuple) else ()
        present = {
            evidence.fingerprint(note.message.graph_message_id, fingerprint_hex_chars)
            for note in notes
            if _is_flagged_note(note)
        }
        if not fingerprints <= present:
            raise unmatched
        matched[order_id] = tuple(sorted(fingerprints))
        if present <= fingerprints:
            # Every flagged message is acknowledged: drop exactly those notes.
            orders[index] = replace(
                row, notes=tuple(note for note in notes if not _is_flagged_note(note))
            )
    return replace(result, orders=tuple(orders)), matched
