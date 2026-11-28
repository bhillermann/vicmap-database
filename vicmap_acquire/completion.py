"""Is the baseline complete? The pure verdict and the check's orchestration (RPT-04).

``check_baseline.py`` asks, for every order the inbox scan classifies as
downloadable or expired, whether the order's layers are published and readable
by the reader role, and names what is missing when they are not. This module
holds the answer's logic and none of the database work:

- The check is read-only. It never downloads, stages, publishes, locks or
  writes an audit row; the only files it writes are the two report files in a
  new ``reports/<ts>/`` directory (D-181).
- The audit ledger never proves readability on its own. An order is complete
  only on the published path: every table it owns has a publication marker, a
  live table whose OID is the marker's OID, and a passing proof from a real
  reader login made in this run (select, write denied, row estimate not
  mismatched) (D-183, D-184, D-187). The last run's status is never consulted
  there, so an older delivery that is published and readable stays complete
  while a newer one is still waiting (Pitfall 4).
- The database work arrives through ``CompletionRuntime``: a passive lock
  probe, the scan, the ledger reads and the reader proof are injected
  callables. Plan 10-03 wires the production ones; tests inject fakes.
- ``decide_order`` is a pure function of plain frozen records, so it can be
  tested against an independent oracle.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Callable

from vicmap_acquire import evidence, inventory, report
from vicmap_acquire.batch_plan import OrderRunStatus, PlanReason
from vicmap_acquire.inventory import InventoryResult, OrderInventory, OrderStatus

# D-186: the row-estimate tolerance, relative and integer-only, no config key.
ROW_ESTIMATE_TOLERANCE_PERCENT = 5

# The refusal reasons the batch records when a target table is not its to
# replace (audit.py's refusal codes; completion.py keeps a literal copy).
_COLLISION_REASONS = frozenset(
    {"pub_target_owned_by_other_order", "pub_target_unowned", "pub_target_not_a_table"}
)
_NEWER_UNAUTHENTICATED_HOLD = PlanReason.NEEDS_REVIEW_NEWER_UNAUTHENTICATED.value

# Review WR-01: the one scan-wide operator action. Allowlisted mail whose
# subject the scan could not classify means the check cannot vouch that it saw
# every order, so the run is never complete while the count is above zero.
SCAN_ACTION_REVIEW_UNCLASSIFIED_MAIL = "review_unclassified_mail"


class Completion(str, Enum):
    COMPLETE = "complete"
    INCOMPLETE = "incomplete"


class CompletionReason(str, Enum):
    COMPLETE = "complete"
    NEVER_PROCESSED = "never_processed"
    WAITING_FOR_ZIP = "waiting_for_zip"
    BLOCKED_BY_COLLISION = "blocked_by_collision"
    FAILED = "failed"
    HELD_FOR_REVIEW = "held_for_review"
    SKIPPED_DISK_SPACE = "skipped_disk_space"
    LEDGER_PUBLISHED_TABLES_MISSING = "ledger_published_tables_missing"
    NO_PUBLICATION_MARKER = "no_publication_marker"
    TABLE_MISSING = "table_missing"
    TABLE_REPLACED_SINCE_PUBLICATION = "table_replaced_since_publication"
    READER_LOGIN_FAILED = "reader_login_failed"
    SELECT_DENIED = "select_denied"
    READER_QUERY_FAILED = "reader_query_failed"
    WRITE_NOT_DENIED = "write_not_denied"
    ROW_ESTIMATE_MISMATCH = "row_estimate_mismatch"


class CompletionNote(str, Enum):
    NEWER_DELIVERY_NOT_LOADED = "newer_delivery_not_loaded"
    DELIVERY_COMPARISON_UNAVAILABLE = "delivery_comparison_unavailable"
    ESTIMATE_UNAVAILABLE = "estimate_unavailable"


class CompletionAction(str, Enum):
    SUPPLY_ZIP = "supply_zip"
    RESOLVE_TARGET_TABLE_COLLISION = "resolve_target_table_collision"
    REVIEW_READY_MESSAGE_ANOMALY = "review_ready_message_anomaly"
    REVIEW_NEWER_UNAUTHENTICATED_MESSAGE = "review_newer_unauthenticated_message"
    RERUN_BATCH = "rerun_batch"
    CHECK_READER_ACCESS = "check_reader_access"
    # Review WR-02: a reader that can write is a broken grant model, the most
    # urgent reader finding (publish.ReaderWriteNotDenied, T-04-02), so it has
    # its own action rather than the routine check_reader_access.
    REVOKE_READER_WRITE = "revoke_reader_write"
    INVESTIGATE_PUBLISHED_TABLES = "investigate_published_tables"


class EstimateState(str, Enum):
    MATCHED = "matched"
    MISMATCH = "mismatch"
    UNAVAILABLE = "unavailable"


class ReaderLogin(str, Enum):
    OK = "ok"
    FAILED = "failed"
    NOT_RUN = "not_run"


class CompletionFailure(RuntimeError):
    """A closed check failure. ``code`` is a registered ``ReasonCode`` value and
    ``str(self)`` is always exactly ``code``: no driver, path or SQL text."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


@dataclass(frozen=True)
class TableLedger:
    """What the loader-side ledger says about one owned table."""

    target_table: str
    source: str
    live_oid: int | None
    marker_oid: int | None
    marker_run_ts: str | None
    loaded_row_count: int | None


@dataclass(frozen=True)
class RunSummary:
    """The newest ``run_orders`` row of one order."""

    run_id: str
    status: str
    reason: str | None
    target_table: str | None
    owner_order_id: str | None


@dataclass(frozen=True)
class LastDelivery:
    """The newest published delivery of one order."""

    run_ts: str
    origin: str
    message_fingerprint: str | None


@dataclass(frozen=True)
class OrderLedger:
    order_id: str
    tables: tuple[TableLedger, ...]
    last_run: RunSummary | None
    last_published: LastDelivery | None


@dataclass(frozen=True)
class TableReadProof:
    """What a real reader login observed on one table (D-184)."""

    target_table: str
    select_ok: bool
    failure: str | None
    spatial: bool
    spatial_row_count: int | None
    write_denied: bool | None
    reltuples: int | None


@dataclass(frozen=True)
class ReaderOutcome:
    login: ReaderLogin
    proofs: tuple[TableReadProof, ...]


@dataclass(frozen=True)
class TableVerdict:
    target_table: str
    source: str
    marker: bool
    live_table: bool
    oid_matches: bool | None
    loaded_row_count: int | None
    proof: TableReadProof | None
    estimate: EstimateState
    readable: bool
    # The first failing check of this table, or None when it is readable.
    reason: CompletionReason | None = None


@dataclass(frozen=True)
class OrderVerdict:
    order_id: str
    scan_status: str
    completion: Completion
    reason: CompletionReason
    action: CompletionAction | None
    notes: tuple[CompletionNote, ...]
    tables: tuple[TableVerdict, ...]
    reader_login: ReaderLogin
    last_run: RunSummary | None
    last_published: LastDelivery | None
    collision_target_table: str | None
    collision_owner_order_id: str | None

    @property
    def readable_count(self) -> int:
        return sum(1 for table in self.tables if table.readable)


@dataclass(frozen=True)
class CompletionRuntime:
    """Everything the check needs from outside, injected (Plan 10-03 builds the
    production one). ``lock_held`` is a passive probe that takes no lock."""

    report_root: Path
    fingerprint_hex_chars: int
    lock_held: Callable[[], bool]
    scan: Callable[[], InventoryResult]
    read_orders: Callable[[tuple[str, ...]], tuple[OrderLedger, ...]]
    prove_tables: Callable[[tuple[str, ...]], ReaderOutcome]


@dataclass(frozen=True)
class CompletionOutcome:
    exit_code: int
    report_path: Path
    events: tuple[evidence.SuccessEvent, ...]
    verdicts: tuple[OrderVerdict, ...]


def _is_integer(value: object) -> bool:
    return type(value) is int


def estimate_state(reltuples: int | None, loaded: int | None) -> EstimateState:
    """D-186: matched, mismatch or unavailable, in integer arithmetic only.

    A missing, never-analysed (negative) estimate or an unknown loaded count is
    unavailable, never a failure. A bool, float or negative loaded count is a
    caller bug and raises.
    """

    if reltuples is not None and not _is_integer(reltuples):
        raise ValueError("reltuples must be an integer or None")
    if loaded is not None and (not _is_integer(loaded) or loaded < 0):
        raise ValueError("loaded must be a non-negative integer or None")
    if reltuples is None or reltuples < 0 or loaded is None:
        return EstimateState.UNAVAILABLE
    if abs(reltuples - loaded) * 100 <= ROW_ESTIMATE_TOLERANCE_PERCENT * loaded:
        return EstimateState.MATCHED
    return EstimateState.MISMATCH


def _has_marker(table: TableLedger) -> bool:
    return table.marker_run_ts is not None and table.marker_oid is not None


def _table_reason(
    table: TableLedger,
    proof: TableReadProof | None,
    *,
    login: ReaderLogin,
    estimate: EstimateState,
) -> CompletionReason | None:
    """The first failing check of one table, in the D-183/D-187 order."""

    if not _has_marker(table):
        return CompletionReason.NO_PUBLICATION_MARKER
    if table.live_oid is None:
        return CompletionReason.TABLE_MISSING
    if table.live_oid != table.marker_oid:
        return CompletionReason.TABLE_REPLACED_SINCE_PUBLICATION
    if login is ReaderLogin.FAILED:
        return CompletionReason.READER_LOGIN_FAILED
    if proof is None:
        return CompletionReason.READER_QUERY_FAILED
    if login is not ReaderLogin.OK:
        # A proof handed over without a successful reader login in this run is
        # not a proof (D-183, D-184): never complete.
        return CompletionReason.READER_LOGIN_FAILED
    if proof.failure is not None:
        if proof.failure == "select_denied":
            return CompletionReason.SELECT_DENIED
        if proof.failure == "table_missing":
            return CompletionReason.TABLE_MISSING
        return CompletionReason.READER_QUERY_FAILED
    if proof.select_ok is not True:
        return CompletionReason.READER_QUERY_FAILED
    if proof.write_denied is not True:
        return CompletionReason.WRITE_NOT_DENIED
    if estimate is EstimateState.MISMATCH:
        return CompletionReason.ROW_ESTIMATE_MISMATCH
    return None


_PUBLISHED_PATH_ACTIONS = {
    CompletionReason.READER_LOGIN_FAILED: CompletionAction.CHECK_READER_ACCESS,
    CompletionReason.SELECT_DENIED: CompletionAction.CHECK_READER_ACCESS,
    CompletionReason.READER_QUERY_FAILED: CompletionAction.CHECK_READER_ACCESS,
    CompletionReason.WRITE_NOT_DENIED: CompletionAction.REVOKE_READER_WRITE,
    CompletionReason.NO_PUBLICATION_MARKER: CompletionAction.INVESTIGATE_PUBLISHED_TABLES,
    CompletionReason.TABLE_MISSING: CompletionAction.INVESTIGATE_PUBLISHED_TABLES,
    CompletionReason.TABLE_REPLACED_SINCE_PUBLICATION: CompletionAction.INVESTIGATE_PUBLISHED_TABLES,
    CompletionReason.ROW_ESTIMATE_MISMATCH: CompletionAction.INVESTIGATE_PUBLISHED_TABLES,
}


def _no_delivery_outcome(
    last_run: RunSummary | None,
) -> tuple[CompletionReason, CompletionAction]:
    """D-183, D-190: why an order with no published delivery is not complete,
    from its newest ``run_orders`` row."""

    if last_run is None:
        return CompletionReason.NEVER_PROCESSED, CompletionAction.RERUN_BATCH
    status = OrderRunStatus(last_run.status)
    if status is OrderRunStatus.NOT_PROCESSED:
        return CompletionReason.NEVER_PROCESSED, CompletionAction.RERUN_BATCH
    if status is OrderRunStatus.WAITING_FOR_ZIP:
        return CompletionReason.WAITING_FOR_ZIP, CompletionAction.SUPPLY_ZIP
    if status is OrderRunStatus.FAILED:
        if last_run.reason in _COLLISION_REASONS:
            return (
                CompletionReason.BLOCKED_BY_COLLISION,
                CompletionAction.RESOLVE_TARGET_TABLE_COLLISION,
            )
        return CompletionReason.FAILED, CompletionAction.RERUN_BATCH
    if status is OrderRunStatus.HELD_FOR_REVIEW:
        if last_run.reason == _NEWER_UNAUTHENTICATED_HOLD:
            action = CompletionAction.REVIEW_NEWER_UNAUTHENTICATED_MESSAGE
        else:
            action = CompletionAction.REVIEW_READY_MESSAGE_ANOMALY
        return CompletionReason.HELD_FOR_REVIEW, action
    if status is OrderRunStatus.SKIPPED_DISK_SPACE:
        return CompletionReason.SKIPPED_DISK_SPACE, CompletionAction.RERUN_BATCH
    # published, recognised or skipped_published: the ledger says it is loaded
    # but no table carries a marker, so a rerun would skip it (D-159).
    return (
        CompletionReason.LEDGER_PUBLISHED_TABLES_MISSING,
        CompletionAction.INVESTIGATE_PUBLISHED_TABLES,
    )


def decide_order(
    ledger: OrderLedger,
    *,
    scan_status: OrderStatus,
    selected_fingerprint: str | None,
    reader: ReaderOutcome | None,
) -> OrderVerdict:
    """The pure completion verdict for one in-scope order (D-183, D-184, D-187).

    ``reader`` is the reader login's outcome (``None`` when no proof was run).
    It decides readability; the ledger's last run decides only the reason for an
    order with no published delivery.
    """

    if type(scan_status) is not OrderStatus or scan_status not in (
        OrderStatus.DOWNLOADABLE,
        OrderStatus.EXPIRED,
    ):
        raise ValueError("only downloadable and expired orders are decided")
    if not isinstance(ledger, OrderLedger):
        raise ValueError("ledger is not an OrderLedger")
    names = [table.target_table for table in ledger.tables]
    if len(set(names)) != len(names):
        raise ValueError("an order's table names must be unique")
    tables = sorted(ledger.tables, key=lambda table: table.target_table)

    if not any(_has_marker(table) for table in tables):
        reason, action = _no_delivery_outcome(ledger.last_run)
        collision_table = collision_owner = None
        if reason is CompletionReason.BLOCKED_BY_COLLISION:
            collision_table = ledger.last_run.target_table
            collision_owner = ledger.last_run.owner_order_id
        return OrderVerdict(
            order_id=ledger.order_id,
            scan_status=scan_status.value,
            completion=Completion.INCOMPLETE,
            reason=reason,
            action=action,
            notes=(),
            tables=tuple(
                TableVerdict(
                    target_table=table.target_table,
                    source=table.source,
                    marker=False,
                    live_table=table.live_oid is not None,
                    oid_matches=None,
                    loaded_row_count=table.loaded_row_count,
                    proof=None,
                    estimate=EstimateState.UNAVAILABLE,
                    readable=False,
                    reason=CompletionReason.NO_PUBLICATION_MARKER,
                )
                for table in tables
            ),
            reader_login=ReaderLogin.NOT_RUN,
            last_run=ledger.last_run,
            last_published=ledger.last_published,
            collision_target_table=collision_table,
            collision_owner_order_id=collision_owner,
        )

    login = ReaderLogin.NOT_RUN if reader is None else ReaderLogin(reader.login)
    proofs: dict[str, TableReadProof] = {}
    for proof in () if reader is None else reader.proofs:
        if proof.target_table in proofs:
            raise ValueError("the reader returned two proofs for one table")
        proofs[proof.target_table] = proof

    verdicts: list[TableVerdict] = []
    for table in tables:
        proof = proofs.get(table.target_table)
        marker = _has_marker(table)
        live = table.live_oid is not None
        oid_matches = table.live_oid == table.marker_oid if marker and live else None
        estimate = (
            EstimateState.UNAVAILABLE
            if proof is None
            else estimate_state(proof.reltuples, table.loaded_row_count)
        )
        reason = _table_reason(table, proof, login=login, estimate=estimate)
        verdicts.append(
            TableVerdict(
                target_table=table.target_table,
                source=table.source,
                marker=marker,
                live_table=live,
                oid_matches=oid_matches,
                loaded_row_count=table.loaded_row_count,
                proof=proof,
                estimate=estimate,
                readable=reason is None,
                reason=reason,
            )
        )

    first_failure = next((v.reason for v in verdicts if v.reason is not None), None)
    notes: set[CompletionNote] = set()
    if selected_fingerprint is None or (
        ledger.last_published is None
        or ledger.last_published.message_fingerprint is None
    ):
        notes.add(CompletionNote.DELIVERY_COMPARISON_UNAVAILABLE)
    elif selected_fingerprint != ledger.last_published.message_fingerprint:
        notes.add(CompletionNote.NEWER_DELIVERY_NOT_LOADED)
    if any(v.estimate is EstimateState.UNAVAILABLE for v in verdicts):
        notes.add(CompletionNote.ESTIMATE_UNAVAILABLE)
    ordered_notes = tuple(sorted(notes, key=lambda note: note.value))

    if first_failure is None:
        completion, reason, action = (
            Completion.COMPLETE,
            CompletionReason.COMPLETE,
            None,
        )
    else:
        completion, reason = Completion.INCOMPLETE, first_failure
        action = _PUBLISHED_PATH_ACTIONS[first_failure]
    return OrderVerdict(
        order_id=ledger.order_id,
        scan_status=scan_status.value,
        completion=completion,
        reason=reason,
        action=action,
        notes=ordered_notes,
        tables=tuple(verdicts),
        reader_login=login,
        last_run=ledger.last_run,
        last_published=ledger.last_published,
        collision_target_table=None,
        collision_owner_order_id=None,
    )


def completion_exit_code(
    verdicts: tuple[OrderVerdict, ...], *, unrecognised_subject: int
) -> int:
    """D-185, D-189: 0 only for at least one order, every one complete and no
    allowlisted mail the scan could not classify (review WR-01).

    ``unrecognised_subject`` is the scan's count and has no default: a caller
    that forgot it must fail rather than read a blind scan as complete.
    """

    if not _is_integer(unrecognised_subject) or unrecognised_subject < 0:
        raise ValueError("unrecognised_subject must be a non-negative integer")
    if not verdicts or unrecognised_subject > 0:
        return 1
    return 0 if all(v.completion is Completion.COMPLETE for v in verdicts) else 1


def in_scope_orders(result: InventoryResult) -> tuple[OrderInventory, ...]:
    """D-182: the downloadable and expired rows, sorted by order ID."""

    return tuple(
        sorted(
            (
                row
                for row in result.orders
                if type(row.status) is OrderStatus
                and row.status in (OrderStatus.DOWNLOADABLE, OrderStatus.EXPIRED)
            ),
            key=lambda row: row.order_id,
        )
    )


def _reader_entry(proof: TableReadProof | None) -> report.CompletionReaderEntry | None:
    if proof is None:
        return None
    return report.CompletionReaderEntry(
        select_ok=proof.select_ok,
        failure=proof.failure,
        spatial=proof.spatial,
        spatial_row_count=proof.spatial_row_count,
        write_denied=proof.write_denied,
    )


def _entry_for(verdict: OrderVerdict) -> report.CompletionOrderEntry:
    last_run, last_published = verdict.last_run, verdict.last_published
    return report.CompletionOrderEntry(
        order_id=verdict.order_id,
        scan_status=verdict.scan_status,
        completion=verdict.completion.value,
        reason=verdict.reason.value,
        action=None if verdict.action is None else verdict.action.value,
        notes=tuple(note.value for note in verdict.notes),
        reader_login=verdict.reader_login.value,
        last_run_id=None if last_run is None else last_run.run_id,
        last_run_status=None if last_run is None else OrderRunStatus(last_run.status).value,
        last_run_reason=None if last_run is None else last_run.reason,
        last_published_run_ts=None if last_published is None else last_published.run_ts,
        last_published_origin=None if last_published is None else last_published.origin,
        last_published_fingerprint=(
            None if last_published is None else last_published.message_fingerprint
        ),
        collision_target_table=verdict.collision_target_table,
        collision_owner_order_id=verdict.collision_owner_order_id,
        tables=tuple(
            report.CompletionTableEntry(
                target_table=table.target_table,
                source=table.source,
                marker=table.marker,
                live_table=table.live_table,
                oid_matches=table.oid_matches,
                loaded_row_count=table.loaded_row_count,
                reader=_reader_entry(table.proof),
                estimate=table.estimate.value,
                reltuples=(
                    None
                    if table.proof is None
                    or table.proof.reltuples is None
                    or table.proof.reltuples < 0
                    else table.proof.reltuples
                ),
            )
            for table in verdict.tables
        ),
    )


def _events_for(
    verdicts: tuple[OrderVerdict, ...],
    *,
    report_directory: str,
    informational_count: int,
    untrusted_reference_count: int,
    unclassified_mail_count: int,
) -> tuple[evidence.SuccessEvent, ...]:
    events = [
        evidence.SuccessEvent.completion_order_checked(
            order_id=verdict.order_id,
            scan_status=verdict.scan_status,
            completion=verdict.completion.value,
            reason=verdict.reason.value,
            table_count=len(verdict.tables),
            readable_count=verdict.readable_count,
            action=None if verdict.action is None else verdict.action.value,
            notes=tuple(note.value for note in verdict.notes),
        )
        for verdict in verdicts
    ]
    complete = sum(1 for v in verdicts if v.completion is Completion.COMPLETE)
    incomplete = len(verdicts) - complete
    events.append(
        evidence.SuccessEvent.completion_check_finished(
            report_directory=report_directory,
            result=(
                "complete"
                if verdicts and incomplete == 0 and unclassified_mail_count == 0
                else "incomplete"
            ),
            order_count=len(verdicts),
            complete_count=complete,
            incomplete_count=incomplete,
            informational_count=informational_count,
            untrusted_reference_count=untrusted_reference_count,
            unclassified_mail_count=unclassified_mail_count,
            scan_action=(
                SCAN_ACTION_REVIEW_UNCLASSIFIED_MAIL
                if unclassified_mail_count > 0
                else None
            ),
        )
    )
    return tuple(events)


def run_completion_check(runtime: CompletionRuntime) -> CompletionOutcome:
    """Scan, read the ledger, prove readability, decide, write both reports.

    Nothing is written unless every verdict, report and event has been built
    and validated first. A held batch lock at either probe, or any seam
    failure, raises ``CompletionFailure`` (or the seam's own closed failure)
    and leaves no report directory behind.
    """

    if runtime.lock_held():
        raise CompletionFailure("batch_lock_held")
    result = runtime.scan()
    rows = in_scope_orders(result)
    order_ids = tuple(row.order_id for row in rows)

    ledgers: tuple[OrderLedger, ...] = ()
    if order_ids:
        ledgers = tuple(runtime.read_orders(order_ids))
    by_order = {ledger.order_id: ledger for ledger in ledgers}
    if len(by_order) != len(ledgers) or sorted(by_order) != list(order_ids):
        raise ValueError("the ledger read did not return exactly the in-scope orders")

    marker_tables = tuple(
        sorted(
            {
                table.target_table
                for ledger in ledgers
                for table in ledger.tables
                if _has_marker(table)
            }
        )
    )
    reader = (
        runtime.prove_tables(marker_tables)
        if marker_tables
        else ReaderOutcome(ReaderLogin.NOT_RUN, ())
    )

    if runtime.lock_held():
        raise CompletionFailure("batch_lock_held")

    verdicts = tuple(
        decide_order(
            by_order[row.order_id],
            scan_status=row.status,
            selected_fingerprint=(
                None
                if row.selected_message is None
                else evidence.fingerprint(
                    row.selected_message.graph_message_id, runtime.fingerprint_hex_chars
                )
            ),
            reader=reader,
        )
        for row in rows
    )

    run_id = report.report_directory_name(result.reference_time)
    inventory_report = report.assemble_inventory_report(
        result, fingerprint_hex_chars=runtime.fingerprint_hex_chars
    )
    completion_report = report.assemble_completion_report(
        result,
        run_id=run_id,
        entries=tuple(_entry_for(verdict) for verdict in verdicts),
        tolerance_percent=ROW_ESTIMATE_TOLERANCE_PERCENT,
        fingerprint_hex_chars=runtime.fingerprint_hex_chars,
    )
    totals = completion_report["totals"]
    events = _events_for(
        verdicts,
        report_directory=run_id,
        informational_count=totals["informational"],
        untrusted_reference_count=totals["untrusted_references"],
        unclassified_mail_count=totals["unclassified_mail"],
    )

    try:
        inventory_path = report.write_inventory_report(
            runtime.report_root, inventory_report, reference_time=result.reference_time
        )
        completion_path = report.write_completion_report(
            inventory_path.parent, completion_report
        )
    except report.InventoryReportWriteFailed:
        # D-185, D-190: the completion report is the deliverable.
        raise CompletionFailure("completion_report_write_failed") from None
    return CompletionOutcome(
        exit_code=completion_exit_code(
            verdicts, unrecognised_subject=totals["unclassified_mail"]
        ),
        report_path=completion_path,
        events=events,
        verdicts=verdicts,
    )
