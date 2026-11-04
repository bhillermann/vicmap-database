"""One-scan whole-Inbox order inventory and per-order classification.

Reuses ``graph.iter_message_metadata``/``get_message_mime`` unchanged
(D-101), ``origin.verify_authenticated_origin`` (given each message's Graph
received time, D-110), and
``candidates._mime_archive_links`` unchanged for ``ready``-kind link
extraction. Never imports ``read_mailbox``, ``download``, ``staging``,
``publish`` or any database driver, and never calls ``requests`` itself --
INV-06's whole point is that inventory never downloads or writes to a
database. ``requests`` is still loaded, through ``vicmap_acquire.graph`` and
the O365 SDK, because that is how mail is read.

Three per-message dispositions, never collapsed into each other:

- D-95 (auth-failed, or an untrusted sender): informational, the scan
  continues. An untrusted sender's order references come from the subject
  alone (D-101); its MIME is never fetched. An auth-failed ready or
  order-issue message newer than an existing row's selection never changes
  the classification, but is noted on that row and raises an operator
  action (review iteration 2 WR-02), so falling back past it is never silent.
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

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from enum import Enum
from typing import TYPE_CHECKING, NamedTuple

from vicmap_acquire.candidates import CandidateFailure, _mime_archive_links
from vicmap_acquire.expiry import estimated_link_expiry, link_is_downloadable
from vicmap_acquire.origin import (
    DEFAULT_TRUSTED_AUTHSERV_IDS,
    OriginPolicy,
    OriginUnauthenticated,
    verify_authenticated_origin,
)
from vicmap_acquire.graph import GraphScanFailed
from vicmap_acquire.url_policy import (
    allowed_https_target,
    normalize_allowed_host,
    normalize_url_prefix,
)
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
    # Review WR-06: the link fails the [download] host/prefix/https policy.
    LINK_NOT_ALLOWLISTED = "link_not_allowlisted"
    # Review iteration 2 WR-02: a ready or order-issue message for this order,
    # newer than the selected one, failed authentication (D-95). The row's
    # classification is unchanged, but it may not reflect the latest delivery.
    NEWER_UNAUTHENTICATED_MESSAGE = "newer_unauthenticated_message"


class OperatorAction(str, Enum):
    SUPPLY_ZIP = "supply_zip"
    REVIEW_READY_MESSAGE_ANOMALY = "review_ready_message_anomaly"
    REVIEW_ORDER_ISSUE = "review_order_issue"
    FOLLOW_UP_NO_READY_NOTIFICATION = "follow_up_no_ready_notification"
    REVIEW_NEWER_UNAUTHENTICATED_MESSAGE = "review_newer_unauthenticated_message"


@dataclass(frozen=True)
class InventoryPolicy:
    allowed_senders: tuple[str, ...]
    required_authentication_results: tuple[str, ...]
    allow_order_id_mismatch: bool
    expiry_margin: timedelta
    link_retention: timedelta
    # Review WR-06: the same [download] policy download.py enforces. A ready
    # link outside it is unusable (a D-97 anomaly), never downloadable.
    allowed_hosts: tuple[str, ...]
    allowed_url_prefixes: tuple[str, ...]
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
    # Review WR-05: allowlisted-sender mail whose subject matched no known
    # template. Counted only -- never fetched, never reported by content --
    # so subject-template drift cannot pass as an ordinary quiet scan.
    allowlisted_unrecognised_subject: int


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
    newer_unauthenticated = [
        note
        for note in order.notes
        if note.note == InventoryNote.NEWER_UNAUTHENTICATED_MESSAGE
    ]
    if newer_unauthenticated:
        # Review iteration 2 WR-02: never silent (D-97). The selected delivery
        # may be stale, so a consumer can refuse to act on it until reviewed.
        newest = max(newer_unauthenticated, key=lambda note: _selection_key(note.message))
        actions.append(
            (OperatorAction.REVIEW_NEWER_UNAUTHENTICATED_MESSAGE, newest.message)
        )
    actions.sort(key=lambda item: item[0].value)
    return tuple(actions)


def run_inventory(
    graph: "GraphMailbox",
    policy: InventoryPolicy,
    *,
    reference_time: datetime,
) -> InventoryResult:
    """Scan the whole Inbox once and classify every trusted order.

    Raises ``ValueError`` unless ``reference_time`` is timezone-aware,
    ``policy.link_retention`` is a positive ``timedelta`` (D-107), and the
    download host/prefix policy is non-empty and valid (WR-06). Any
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
    url_policy = _normalized_url_policy(policy)

    allowed_senders_cf = {sender.strip().casefold() for sender in policy.allowed_senders}
    origin_policy = OriginPolicy(
        allowed_senders=policy.allowed_senders,
        required_authentication_results=policy.required_authentication_results,
        trusted_authserv_ids=policy.trusted_authserv_ids,
    )

    messages_scanned = 0
    allowlisted_unrecognised_subject = 0
    informational: list[InformationalReference] = []
    accumulators: dict[str, _OrderAccumulator] = {}
    # Review iteration 2 WR-02: auth-failed ready/order-issue messages by
    # order. Kept apart from ``accumulators`` so they never create a row,
    # change a count or win a selection (D-95); used only to flag a row
    # whose selection they are newer than.
    unauthenticated: dict[str, list[MessageRef]] = {}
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
            # Not a recognized template -- not a delivery, and nothing about
            # it is reported but the count. MIME is never fetched for a
            # subject that fails this gate.
            allowlisted_unrecognised_subject += 1
            continue

        mime = graph.get_message_mime(metadata.graph_message_id)
        if not isinstance(mime, bytes) or not mime:
            # D-102 (review WR-04): an empty or non-bytes body is a failed
            # fetch, not an unauthenticated message. Recording it as
            # origin_unauthenticated would quietly fall back to an older
            # delivery and exit 0 with a plausible but wrong status.
            raise GraphScanFailed()

        try:
            authenticated_sender = verify_authenticated_origin(
                mime,
                metadata.sender,
                origin_policy,
                received_datetime_utc=metadata.received_datetime_utc,
            )
        except OriginUnauthenticated:
            unauthenticated_message = MessageRef(
                graph_message_id=metadata.graph_message_id,
                received_datetime_utc=metadata.received_datetime_utc,
                sender=metadata.sender,
            )
            informational.append(
                InformationalReference(
                    order_id=match.order_id,
                    note=InventoryNote.ORIGIN_UNAUTHENTICATED,
                    message=unauthenticated_message,
                )
            )
            if match.kind in (MessageKind.READY, MessageKind.ORDER_ISSUE):
                unauthenticated.setdefault(match.order_id, []).append(
                    unauthenticated_message
                )
            continue

        message_ref = MessageRef(
            graph_message_id=metadata.graph_message_id,
            received_datetime_utc=metadata.received_datetime_utc,
            sender=authenticated_sender,
        )
        accumulator = accumulators.setdefault(match.order_id, _OrderAccumulator())

        if match.kind == MessageKind.CONFIRMATION:
            accumulator.confirmations.append(message_ref)
        elif match.kind == MessageKind.ORDER_ISSUE:
            accumulator.issues.append(message_ref)
        elif match.kind == MessageKind.READY:
            accumulator.ready.append(
                _classify_ready(
                    mime,
                    message_ref,
                    match.order_id,
                    policy,
                    url_policy,
                    accumulator.notes,
                )
            )

    orders = [
        _classify_order(
            order_id,
            accumulator,
            policy,
            reference_time,
            unauthenticated=tuple(unauthenticated.get(order_id, ())),
        )
        for order_id, accumulator in accumulators.items()
    ]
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
        allowlisted_unrecognised_subject=allowlisted_unrecognised_subject,
    )


def _normalized_url_policy(
    policy: InventoryPolicy,
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Normalize the download URL policy with ``DownloadPolicy``'s helpers.

    Unlike ``DownloadPolicy`` this does not refuse duplicates, or check that
    each prefix's host is an allowed host. On the CLI path
    ``config._validate_download_targets`` has already done both, but the
    programmatic ``run_inventory`` seam skips them. Neither omission can let
    a link pass that ``DownloadPolicy`` would refuse: a duplicate changes
    nothing, and a prefix on a host that is not allowed can never match.
    """

    hosts = policy.allowed_hosts
    prefixes = policy.allowed_url_prefixes
    if not isinstance(hosts, tuple) or not hosts:
        raise ValueError("allowed_hosts must be a non-empty tuple")
    if not isinstance(prefixes, tuple) or not prefixes:
        raise ValueError("allowed_url_prefixes must be a non-empty tuple")
    normalized_hosts = tuple(normalize_allowed_host(host) for host in hosts)
    normalized_prefixes = tuple(normalize_url_prefix(prefix) for prefix in prefixes)
    return normalized_hosts, normalized_prefixes


class _ReadyEntry(NamedTuple):
    message: MessageRef
    usable: bool
    note: InventoryNote | None
    expires_at: datetime | None


@dataclass
class _OrderAccumulator:
    """Authenticated messages of one order, by kind. Internal, never reported."""

    ready: list[_ReadyEntry] = field(default_factory=list)
    confirmations: list[MessageRef] = field(default_factory=list)
    issues: list[MessageRef] = field(default_factory=list)
    notes: list[MessageNote] = field(default_factory=list)


def _classify_ready(
    mime: bytes,
    message_ref: MessageRef,
    order_id: str,
    policy: InventoryPolicy,
    url_policy: tuple[tuple[str, ...], tuple[str, ...]],
    order_notes: list[MessageNote],
) -> _ReadyEntry:
    """Judge one authenticated ready message (D-97, D-99, D-107, D-108).

    A message is unusable, never fatal, when it has no link, several links, an
    unreadable body, a link the ``[download]`` policy would refuse (https,
    allowed host, allowed prefix -- review WR-06), or (with the shared
    mismatch flag off) a filename that names another order. A Safe Links
    wrapper has no ``Order_<ID>.zip`` path, so it falls into the zero-link
    case and is never unwrapped (D-108).
    """

    try:
        links = _mime_archive_links(mime)
    except CandidateFailure:
        return _ReadyEntry(message_ref, False, InventoryNote.CANDIDATE_AMBIGUOUS, None)
    if len(links) != 1:
        return _ReadyEntry(message_ref, False, InventoryNote.CANDIDATE_AMBIGUOUS, None)

    url, filename_order_id = links[0]
    allowed_hosts, allowed_url_prefixes = url_policy
    if allowed_https_target(url, allowed_hosts, allowed_url_prefixes) is None:
        return _ReadyEntry(message_ref, False, InventoryNote.LINK_NOT_ALLOWLISTED, None)
    if filename_order_id != order_id:
        if not policy.allow_order_id_mismatch:
            return _ReadyEntry(message_ref, False, InventoryNote.ORDER_ID_MISMATCH, None)
        # D-99: tolerated, but never silent (Research Pitfall 5).
        order_notes.append(MessageNote(InventoryNote.ORDER_ID_MISMATCH, message_ref))

    # D-107: age-based estimate; the URL is dropped straight after and never
    # stored or reported.
    expires_at = estimated_link_expiry(
        message_ref.received_datetime_utc, url, retention=policy.link_retention
    )
    return _ReadyEntry(message_ref, True, None, expires_at)


def _classify_order(
    order_id: str,
    accumulator: _OrderAccumulator,
    policy: InventoryPolicy,
    reference_time: datetime,
    *,
    unauthenticated: tuple[MessageRef, ...] = (),
) -> OrderInventory:
    """Classify one order from its own authenticated messages only.

    Selection is per order and never a maximum across orders (INV-03). D-94:
    the newest usable ready message competes with the newest order-issue
    message, and the later event wins. An unusable ready message never wins,
    because it cannot be acted on; it stays listed in ``anomalies``.

    ``unauthenticated`` (this order's auth-failed ready/order-issue
    messages) never affects the classification. Each one newer than the
    selected message (or any one, when nothing is selected) is noted on the
    row as ``newer_unauthenticated_message`` (review iteration 2 WR-02), so
    a fallback to an older delivery is never silent.
    """

    usable = [entry for entry in accumulator.ready if entry.usable]
    unusable = [entry for entry in accumulator.ready if not entry.usable]

    anomalies = [MessageNote(entry.note, entry.message) for entry in unusable]
    notes = list(accumulator.notes)

    newest_ready = (
        max(usable, key=lambda entry: _selection_key(entry.message)) if usable else None
    )
    newest_issue = (
        max(accumulator.issues, key=_selection_key) if accumulator.issues else None
    )

    selected_message: MessageRef | None
    link_expires_at: datetime | None = None
    fallback_used = False

    if newest_ready is not None and (
        newest_issue is None
        or _selection_key(newest_ready.message) > _selection_key(newest_issue)
    ):
        selected_message = newest_ready.message
        link_expires_at = newest_ready.expires_at
        fallback_used = any(
            _selection_key(entry.message) > _selection_key(selected_message)
            for entry in unusable
        )
        if link_expires_at is None:
            status = OrderStatus.EXPIRED
            anomalies.append(
                MessageNote(InventoryNote.LINK_EXPIRY_UNPARSEABLE, selected_message)
            )
        elif link_is_downloadable(
            link_expires_at, reference_time=reference_time, margin=policy.expiry_margin
        ):
            status = OrderStatus.DOWNLOADABLE
        else:
            status = OrderStatus.EXPIRED
        for issue in accumulator.issues:
            notes.append(MessageNote(InventoryNote.EARLIER_ORDER_ISSUE, issue))
    elif newest_issue is not None:
        status = OrderStatus.ORDER_ISSUE
        selected_message = newest_issue
    else:
        # D-97: no usable ready email remains -- folds into
        # no_ready_notification with the unusable messages listed as
        # anomalies, never a fifth status.
        status = OrderStatus.NO_READY_NOTIFICATION
        selected_message = None

    for message in unauthenticated:
        if selected_message is None or _selection_key(message) > _selection_key(
            selected_message
        ):
            notes.append(MessageNote(InventoryNote.NEWER_UNAUTHENTICATED_MESSAGE, message))

    every_message = (
        [entry.message for entry in accumulator.ready]
        + accumulator.confirmations
        + accumulator.issues
    )
    anomalies.sort(key=lambda note: (_selection_key(note.message), note.note.value))
    notes.sort(key=lambda note: (_selection_key(note.message), note.note.value))

    return OrderInventory(
        order_id=order_id,
        status=status,
        selected_message=selected_message,
        link_expires_at=link_expires_at,
        fallback_used=fallback_used,
        anomalies=tuple(anomalies),
        notes=tuple(notes),
        ready_count=len(accumulator.ready),
        confirmation_count=len(accumulator.confirmations),
        order_issue_count=len(accumulator.issues),
        evidence_message=max(every_message, key=_selection_key),
    )
