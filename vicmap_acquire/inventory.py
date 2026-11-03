"""One-scan whole-Inbox order inventory and per-order classification.

Reuses ``graph.iter_message_metadata``/``get_message_mime`` unchanged
(D-101), ``origin.verify_authenticated_origin`` unchanged, and
``candidates._mime_archive_links`` unchanged for ``ready``-kind link
extraction. Never imports ``read_mailbox``, ``download``, ``staging``,
``publish``, ``requests`` or any database driver -- INV-06's whole point is that
inventory never downloads or writes to a database.

Three per-message dispositions, never collapsed into each other:

- D-95 (auth-failed, or an untrusted sender): informational, the scan
  continues. An untrusted sender's order references come from the subject
  alone (D-101); its MIME is never fetched.
- D-97 (malformed ready content -- 0/2+ links, filename/subject order-ID
  mismatch): a per-order anomaly with fallback to the next-newest valid
  ready message, the scan continues.
- D-102 (a Graph/MIME fetch failure, or two different records under one
  message ID): the whole run aborts. ``GraphFailure`` is never caught here --
  it propagates all the way to the caller.

``OrderInventory.link_expires_at`` is the D-107 age-based estimate (received
time plus the configured retention, tightened but never extended by any signed
``X-Amz-*`` parameter), not a value read from the link. ``None`` means the
link's query could not be read and the order is reported ``expired`` with a
``link_expiry_unparseable`` anomaly.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from enum import Enum
from typing import TYPE_CHECKING

from vicmap_acquire.candidates import CandidateFailure, _mime_archive_links
from vicmap_acquire.expiry import estimated_link_expiry, link_is_downloadable
from vicmap_acquire.origin import (
    DEFAULT_TRUSTED_AUTHSERV_IDS,
    OriginPolicy,
    OriginUnauthenticated,
    verify_authenticated_origin,
)
from vicmap_acquire.graph import GraphScanFailed
from vicmap_acquire.subjects import (
    MessageKind,
    classify_subject,
    extract_order_references,
)

if TYPE_CHECKING:
    from vicmap_acquire.graph import GraphMailbox, MessageMetadata


# D-101: a fixed far-past, aware-UTC cutoff -- never None, never naive --
# passed to the unchanged graph.iter_message_metadata contract so the whole
# Inbox is scanned with no lookback window, whatever [mailbox] lookback_days
# says (D-99). Mail history starts 2026-08-19.
INVENTORY_CUTOFF_UTC = datetime(2000, 1, 1, tzinfo=timezone.utc)


class OrderStatus(str, Enum):
    DOWNLOADABLE = "downloadable"
    EXPIRED = "expired"
    NO_READY_NOTIFICATION = "no_ready_notification"
    ORDER_ISSUE = "order_issue"


class InventoryNote(str, Enum):
    UNTRUSTED_SENDER = "untrusted_sender"
    ORIGIN_UNAUTHENTICATED = "origin_unauthenticated"
    CANDIDATE_AMBIGUOUS = "candidate_ambiguous"
    ORDER_ID_MISMATCH = "order_id_mismatch"
    LINK_EXPIRY_UNPARSEABLE = "link_expiry_unparseable"
    EARLIER_ORDER_ISSUE = "earlier_order_issue"


class OperatorAction(str, Enum):
    SUPPLY_ZIP = "supply_zip"
    REVIEW_READY_MESSAGE_ANOMALY = "review_ready_message_anomaly"
    REVIEW_ORDER_ISSUE = "review_order_issue"
    FOLLOW_UP_NO_READY_NOTIFICATION = "follow_up_no_ready_notification"


@dataclass(frozen=True)
class InventoryPolicy:
    allowed_senders: tuple[str, ...]
    required_authentication_results: tuple[str, ...]
    allow_order_id_mismatch: bool
    expiry_margin: timedelta
    link_retention: timedelta
    trusted_authserv_ids: tuple[str, ...] = DEFAULT_TRUSTED_AUTHSERV_IDS


@dataclass(frozen=True)
class MessageRef:
    graph_message_id: str
    received_datetime_utc: datetime
    sender: str


@dataclass(frozen=True)
class MessageNote:
    note: InventoryNote
    message: MessageRef


@dataclass(frozen=True)
class OrderInventory:
    order_id: str
    status: OrderStatus
    selected_message: MessageRef | None
    link_expires_at: datetime | None
    fallback_used: bool
    anomalies: tuple[MessageNote, ...]
    notes: tuple[MessageNote, ...]
    ready_count: int
    confirmation_count: int
    order_issue_count: int
    evidence_message: MessageRef


@dataclass(frozen=True)
class InformationalReference:
    order_id: str
    note: InventoryNote
    message: MessageRef


@dataclass(frozen=True)
class InventoryResult:
    reference_time: datetime
    expiry_margin: timedelta
    link_retention: timedelta
    messages_scanned: int
    orders: tuple[OrderInventory, ...]
    informational: tuple[InformationalReference, ...]


def _selection_key(message: MessageRef) -> tuple[datetime, str]:
    """Mirror ``Candidate.selection_key``'s exact tie-break (D-94/INV-03)."""

    received = message.received_datetime_utc
    if (
        not isinstance(received, datetime)
        or received.tzinfo is None
        or received.utcoffset() is None
        or not isinstance(message.graph_message_id, str)
        or not message.graph_message_id
    ):
        raise ValueError("message is not orderable")
    return (received.astimezone(timezone.utc), message.graph_message_id)


def required_actions(order: OrderInventory) -> tuple[tuple[OperatorAction, MessageRef], ...]:
    """Return the sorted operator actions this order's row implies."""

    actions: list[tuple[OperatorAction, MessageRef]] = []
    if order.status == OrderStatus.EXPIRED:
        actions.append((OperatorAction.SUPPLY_ZIP, order.selected_message))
    elif order.status == OrderStatus.ORDER_ISSUE:
        actions.append((OperatorAction.REVIEW_ORDER_ISSUE, order.selected_message))
    elif order.status == OrderStatus.NO_READY_NOTIFICATION:
        actions.append(
            (OperatorAction.FOLLOW_UP_NO_READY_NOTIFICATION, order.evidence_message)
        )
    if order.anomalies:
        newest = max(order.anomalies, key=lambda note: _selection_key(note.message))
        actions.append((OperatorAction.REVIEW_READY_MESSAGE_ANOMALY, newest.message))
    actions.sort(key=lambda item: item[0].value)
    return tuple(actions)


def run_inventory(
    graph: "GraphMailbox",
    policy: InventoryPolicy,
    *,
    reference_time: datetime,
) -> InventoryResult:
    """Scan the whole Inbox once and classify every trusted order.

    Raises ``ValueError`` unless ``reference_time`` is timezone-aware and
    ``policy.link_retention`` is a positive ``timedelta`` (D-107). Any
    ``GraphFailure`` from ``graph.iter_message_metadata``/
    ``graph.get_message_mime`` is never caught here -- it propagates to
    abort the whole run (D-102). ``OriginUnauthenticated`` and malformed
    ready content are caught per-message and never abort the run.
    """

    if (
        not isinstance(reference_time, datetime)
        or reference_time.tzinfo is None
        or reference_time.utcoffset() is None
    ):
        raise ValueError("reference_time must be timezone-aware")
    if not isinstance(policy.link_retention, timedelta) or policy.link_retention <= timedelta(0):
        raise ValueError("link_retention must be a positive timedelta")

    allowed_senders_cf = {sender.strip().casefold() for sender in policy.allowed_senders}
    origin_policy = OriginPolicy(
        allowed_senders=policy.allowed_senders,
        required_authentication_results=policy.required_authentication_results,
        trusted_authserv_ids=policy.trusted_authserv_ids,
    )

    messages_scanned = 0
    informational: list[InformationalReference] = []
    # order_id -> [(message, usable, unusable_note, expires_at), ...]
    ready_by_order: dict[str, list[tuple[MessageRef, bool, InventoryNote | None, datetime | None]]] = {}
    confirmation_counts: dict[str, int] = {}
    order_issue_counts: dict[str, int] = {}

    seen: dict[str, "MessageMetadata"] = {}

    for metadata in graph.iter_message_metadata(INVENTORY_CUTOFF_UTC):
        previous = seen.get(metadata.graph_message_id)
        if previous is not None:
            if previous != metadata:
                # Two different records under one ID mean the scan is
                # inconsistent; it could mislabel an order's latest delivery.
                raise GraphScanFailed()
            continue
        seen[metadata.graph_message_id] = metadata
        messages_scanned += 1

        sender_cf = metadata.sender.strip().casefold()
        if sender_cf not in allowed_senders_cf:
            # D-95/D-101/INV-05: an untrusted sender is display-only, built
            # from metadata alone. MIME is never fetched on this branch, and
            # nothing here can create or change an order row.
            untrusted_message = MessageRef(
                graph_message_id=metadata.graph_message_id,
                received_datetime_utc=metadata.received_datetime_utc,
                sender=metadata.sender,
            )
            for referenced_order_id in extract_order_references(metadata.subject):
                informational.append(
                    InformationalReference(
                        order_id=referenced_order_id,
                        note=InventoryNote.UNTRUSTED_SENDER,
                        message=untrusted_message,
                    )
                )
            continue

        match = classify_subject(metadata.subject)
        if match is None:
            # Not a recognized template -- not a delivery, not reported.
            # MIME is never fetched for a subject that fails this gate.
            continue

        mime = graph.get_message_mime(metadata.graph_message_id)

        try:
            authenticated_sender = verify_authenticated_origin(
                mime, metadata.sender, origin_policy
            )
        except OriginUnauthenticated:
            informational.append(
                InformationalReference(
                    order_id=match.order_id,
                    note=InventoryNote.ORIGIN_UNAUTHENTICATED,
                    message=MessageRef(
                        graph_message_id=metadata.graph_message_id,
                        received_datetime_utc=metadata.received_datetime_utc,
                        sender=metadata.sender,
                    ),
                )
            )
            continue

        message_ref = MessageRef(
            graph_message_id=metadata.graph_message_id,
            received_datetime_utc=metadata.received_datetime_utc,
            sender=authenticated_sender,
        )

        if match.kind == MessageKind.READY:
            usable = True
            note: InventoryNote | None = None
            expires_at: datetime | None = None
            try:
                links = _mime_archive_links(mime)
            except CandidateFailure:
                usable = False
                note = InventoryNote.CANDIDATE_AMBIGUOUS
            else:
                if len(links) != 1:
                    usable = False
                    note = InventoryNote.CANDIDATE_AMBIGUOUS
                else:
                    url, filename_order_id = links[0]
                    if filename_order_id != match.order_id:
                        # Plan 06-05 adds the allow_order_id_mismatch
                        # tolerance; this plan always treats a mismatch as
                        # unusable.
                        usable = False
                        note = InventoryNote.ORDER_ID_MISMATCH
                    else:
                        # D-107: age-based estimate; the URL is dropped
                        # straight after and never stored or reported.
                        expires_at = estimated_link_expiry(
                            metadata.received_datetime_utc,
                            url,
                            retention=policy.link_retention,
                        )
            ready_by_order.setdefault(match.order_id, []).append(
                (message_ref, usable, note, expires_at)
            )
        elif match.kind == MessageKind.CONFIRMATION:
            confirmation_counts[match.order_id] = (
                confirmation_counts.get(match.order_id, 0) + 1
            )
        elif match.kind == MessageKind.ORDER_ISSUE:
            order_issue_counts[match.order_id] = (
                order_issue_counts.get(match.order_id, 0) + 1
            )

    orders: list[OrderInventory] = []
    for order_id, entries in ready_by_order.items():
        usable_entries = [entry for entry in entries if entry[1]]
        unusable_entries = [entry for entry in entries if not entry[1]]

        anomalies = [
            MessageNote(note=entry[2], message=entry[0]) for entry in unusable_entries
        ]

        evidence_message = max((entry[0] for entry in entries), key=_selection_key)

        if usable_entries:
            selected_entry = max(usable_entries, key=lambda entry: _selection_key(entry[0]))
            selected_message, _, _, expires_at = selected_entry
            fallback_used = any(
                _selection_key(entry[0]) > _selection_key(selected_message)
                for entry in unusable_entries
            )
            if expires_at is None:
                status = OrderStatus.EXPIRED
                anomalies.append(
                    MessageNote(
                        note=InventoryNote.LINK_EXPIRY_UNPARSEABLE,
                        message=selected_message,
                    )
                )
            elif link_is_downloadable(
                expires_at, reference_time=reference_time, margin=policy.expiry_margin
            ):
                status = OrderStatus.DOWNLOADABLE
            else:
                status = OrderStatus.EXPIRED
            link_expires_at = expires_at
        else:
            # D-97: no valid ready email remains -- folds into
            # no_ready_notification with the unusable messages listed as
            # anomalies, never a fifth status.
            selected_message = None
            status = OrderStatus.NO_READY_NOTIFICATION
            fallback_used = False
            link_expires_at = None

        anomalies.sort(key=lambda note: _selection_key(note.message))

        orders.append(
            OrderInventory(
                order_id=order_id,
                status=status,
                selected_message=selected_message,
                link_expires_at=link_expires_at,
                fallback_used=fallback_used,
                anomalies=tuple(anomalies),
                notes=(),
                ready_count=len(entries),
                confirmation_count=confirmation_counts.get(order_id, 0),
                order_issue_count=order_issue_counts.get(order_id, 0),
                evidence_message=evidence_message,
            )
        )

    orders.sort(key=lambda order: order.order_id)
    informational.sort(
        key=lambda reference: (
            _selection_key(reference.message),
            reference.order_id,
            reference.note.value,
        )
    )

    return InventoryResult(
        reference_time=reference_time,
        expiry_margin=policy.expiry_margin,
        link_retention=policy.link_retention,
        messages_scanned=messages_scanned,
        orders=tuple(orders),
        informational=tuple(informational),
    )
