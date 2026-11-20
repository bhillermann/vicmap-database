"""The batch's download step for one downloadable order (D-161, D-163, D-166).

The inventory scan deliberately keeps no archive link: inventory.py judges
each ready message's link and drops it straight after. So this step
re-fetches the order's selected ready message by its complete Graph ID,
re-verifies its authenticated origin and its single archive link
(RESEARCH Pattern 2), checks free space for the download (D-166 check 1),
moves any older zip and sidecar aside with Phase 8's archive mechanics
(D-161, D-137), downloads through the existing SSRF-resistant
``download_artifact``, writes the unchanged four-key email sidecar (D-153)
and measures the link's age (D-163). A download failure after the archive
puts the older pair back (RESEARCH Pattern 5); nothing in ``artifacts/`` is
ever unlinked.

The archive URL is never logged, rendered, stored or put into an
exception: ``DownloadTarget`` keeps it out of its repr and every failure
here is a closed reason code raised ``from None``. The O365 credential used
for the re-fetch is read-only but tenant-wide; it comes from the environment
and is never printed.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable, Mapping

from vicmap_acquire.batch_plan import AcquiredZip, OrderRunStatus, StepFailure
from vicmap_acquire.candidates import CandidateFailure, _mime_archive_links
from vicmap_acquire.config import AcquisitionConfig, InventoryRunConfig
from vicmap_acquire.download import (
    PROVENANCE_SOURCE_EMAIL_DOWNLOAD,
    ArtifactWriteFailed,
    DownloadFailure,
    DownloadPolicy,
    download_artifact,
    write_provenance_sidecar,
)
from vicmap_acquire.evidence import ReasonCode, fingerprint
from vicmap_acquire.graph import GraphFailure
from vicmap_acquire.inventory import OrderInventory
from vicmap_acquire.operator_zip import archive_existing_pair, restore_archived_pair
from vicmap_acquire.origin import (
    OriginPolicy,
    OriginUnauthenticated,
    verify_authenticated_origin,
)
from vicmap_acquire.url_policy import (
    allowed_https_target,
    normalize_allowed_host,
    normalize_url_prefix,
)

# GraphFailure.code values; GraphAuthenticationFailed's code is the legacy
# "authentication_failed", which the closed vocabulary names graph_auth_failed.
_GRAPH_REASONS = {
    "authentication_failed": ReasonCode.GRAPH_AUTH_FAILED,
    "mailbox_access_failed": ReasonCode.MAILBOX_ACCESS_FAILED,
    "graph_scan_failed": ReasonCode.GRAPH_SCAN_FAILED,
}
# DownloadFailure.code values this step can see; anything else is a plain
# HTTP failure, never an unclosed value.
_DOWNLOAD_REASONS = {
    reason.value: reason
    for reason in (
        ReasonCode.DOWNLOAD_URL_REJECTED,
        ReasonCode.DOWNLOAD_REDIRECT_REJECTED,
        ReasonCode.DOWNLOAD_EXPIRED_OR_MISSING,
        ReasonCode.DOWNLOAD_TIMEOUT,
        ReasonCode.DOWNLOAD_TOO_LARGE,
        ReasonCode.DOWNLOAD_HTTP_FAILED,
        ReasonCode.ARTIFACT_WRITE_FAILED,
    )
}


def download_policy_from_config(config: AcquisitionConfig) -> DownloadPolicy:
    """The ``[download]`` policy, field for field as read_mailbox.py builds it."""

    return DownloadPolicy(
        allowed_hosts=config.allowed_hosts,
        allowed_url_prefixes=config.allowed_url_prefixes,
        max_bytes=config.max_bytes,
        connect_timeout_seconds=config.connect_timeout_seconds,
        stalled_read_timeout_seconds=config.read_timeout_seconds,
        progress_interval_seconds=config.progress_interval_seconds,
        max_redirects=config.max_redirects,
        fingerprint_hex_length=config.fingerprint_hex_chars,
    )


def origin_policy_from_config(config: InventoryRunConfig) -> OriginPolicy:
    """The ``[mailbox]`` origin policy the inventory scan applied."""

    return OriginPolicy(
        allowed_senders=config.allowed_senders,
        required_authentication_results=config.required_authentication_results,
        trusted_authserv_ids=config.trusted_authserv_ids,
    )


@dataclass(frozen=True)
class DownloadTarget:
    """A re-verified link for one order. The URL never appears in its repr."""

    order_id: str
    message_fingerprint: str
    received_at: datetime
    url: str = field(repr=False)


def _failure(reason: ReasonCode, link_age_seconds: int | None = None) -> StepFailure:
    return StepFailure(
        reason, link_age_seconds=link_age_seconds, download_result=reason.value
    )


def resolve_download_target(
    row: OrderInventory,
    *,
    graph_factory: Callable[..., object],
    environ: Mapping[str, str],
    mailbox: str,
    folder: str,
    origin_policy: OriginPolicy,
    allowed_hosts: tuple[str, ...],
    allowed_url_prefixes: tuple[str, ...],
    fingerprint_hex_chars: int,
) -> DownloadTarget:
    """Re-fetch and re-verify ``row``'s selected ready message (RESEARCH Pattern 2).

    Builds a fresh graph for this call, fetches the message's MIME by its
    complete Graph ID, re-verifies its authenticated origin, and requires
    exactly one archive link whose file name names this order and that the
    ``[download]`` policy accepts. It never uses ``recognize_candidate``, so
    both ready-subject formats work, and it never falls back to another
    message (D-155). Every refusal is a ``StepFailure`` with a closed reason.
    """

    selected = row.selected_message
    if selected is None:
        raise ValueError("a downloadable row must have a selected message")
    hosts = tuple(normalize_allowed_host(host) for host in allowed_hosts)
    prefixes = tuple(normalize_url_prefix(prefix) for prefix in allowed_url_prefixes)
    try:
        graph = graph_factory(
            credentials=environ, mailbox_address=mailbox, folder_name=folder
        )
        mime = graph.get_message_mime(selected.graph_message_id)
    except GraphFailure as error:
        raise _failure(
            _GRAPH_REASONS.get(error.code, ReasonCode.GRAPH_SCAN_FAILED)
        ) from None
    if not isinstance(mime, bytes) or not mime:
        raise _failure(ReasonCode.GRAPH_SCAN_FAILED) from None
    try:
        verify_authenticated_origin(mime, selected.sender, origin_policy)
    except OriginUnauthenticated:
        raise _failure(ReasonCode.ORIGIN_UNAUTHENTICATED) from None
    try:
        links = _mime_archive_links(mime)
    except CandidateFailure:
        raise _failure(ReasonCode.CANDIDATE_AMBIGUOUS) from None
    if len(links) != 1:
        raise _failure(ReasonCode.CANDIDATE_AMBIGUOUS) from None
    url, filename_order_id = links[0]
    if filename_order_id != row.order_id:
        raise _failure(ReasonCode.ORDER_ID_MISMATCH) from None
    if allowed_https_target(url, hosts, prefixes) is None:
        raise _failure(ReasonCode.DOWNLOAD_URL_REJECTED) from None
    return DownloadTarget(
        order_id=row.order_id,
        message_fingerprint=fingerprint(selected.graph_message_id, fingerprint_hex_chars),
        received_at=selected.received_datetime_utc,
        url=url,
    )


def _link_age_seconds(received_at: datetime, started_at: datetime) -> int:
    """D-163: whole seconds from the ready mail's receipt to the download's start."""

    return max(0, (started_at - received_at) // timedelta(seconds=1))


def _is_aware(value: object) -> bool:
    return (
        isinstance(value, datetime)
        and value.tzinfo is not None
        and value.utcoffset() is not None
    )


def acquire_by_download(
    row: OrderInventory,
    *,
    resolve_target: Callable[[OrderInventory], DownloadTarget],
    space_ok: Callable[[], bool],
    artifacts_dir: Path,
    policy: DownloadPolicy,
    session_factory: Callable[[], object],
    clock: Callable[[], datetime],
    progress_sink: Callable[[dict[str, object]], None],
) -> AcquiredZip:
    """Download ``row``'s newest delivery, superseding any older pair (D-161).

    Order: read the clock, re-verify the link, check free space (D-166
    check 1), archive the older pair, download, write the sidecar. A
    download failure after the archive restores the older pair under its
    own names. Every ``StepFailure`` carries the measured link age and a
    ``download_result`` equal to its reason value.
    """

    started_at = clock()
    if not _is_aware(started_at):
        raise ValueError("clock must return a timezone-aware datetime")
    selected = row.selected_message
    if selected is None or not _is_aware(selected.received_datetime_utc):
        raise ValueError("a downloadable row must have a timezone-aware selected message")
    link_age = _link_age_seconds(selected.received_datetime_utc, started_at)

    try:
        target = resolve_target(row)
    except StepFailure as error:
        raise _failure(error.reason, link_age) from None
    if not isinstance(target, DownloadTarget) or target.order_id != row.order_id:
        raise ValueError("resolve_target must return this order's DownloadTarget")

    if not space_ok():
        raise StepFailure(
            ReasonCode.BATCH_INSUFFICIENT_SPACE_FOR_DOWNLOAD,
            status=OrderRunStatus.SKIPPED_DISK_SPACE,
            link_age_seconds=link_age,
            download_result=ReasonCode.BATCH_INSUFFICIENT_SPACE_FOR_DOWNLOAD.value,
        )

    try:
        archived = archive_existing_pair(artifacts_dir, row.order_id, started_at)
    except ArtifactWriteFailed:
        raise _failure(ReasonCode.ARTIFACT_WRITE_FAILED, link_age) from None

    final_path = artifacts_dir / f"Order_{row.order_id}.zip"
    try:
        result = download_artifact(
            target.url,
            final_path=final_path,
            policy=policy,
            progress_sink=progress_sink,
            session_factory=session_factory,
        )
    except BaseException as error:
        # The commit point is download_artifact's link to final_path. Before
        # it, put the older pair back. After it (an interrupt landing late),
        # the older sidecar must not be restored beside the new zip.
        if archived and not os.path.lexists(final_path):
            restore_archived_pair(artifacts_dir, row.order_id, started_at)
        if isinstance(error, DownloadFailure):
            raise _failure(
                _DOWNLOAD_REASONS.get(error.code, ReasonCode.DOWNLOAD_HTTP_FAILED),
                link_age,
            ) from None
        raise

    try:
        write_provenance_sidecar(
            result.path,
            order_id=row.order_id,
            message_fingerprint=target.message_fingerprint,
            sha256=result.sha256,
            byte_count=result.byte_count,
        )
    except ArtifactWriteFailed:
        # IN-05 shape: the new zip stays live without a sidecar (never restore
        # the older sidecar beside it); the next run sees a bad local state,
        # re-archives and re-downloads.
        raise _failure(ReasonCode.ARTIFACT_WRITE_FAILED, link_age) from None

    return AcquiredZip(
        path=result.path,
        sha256=result.sha256,
        byte_count=result.byte_count,
        message_fingerprint=target.message_fingerprint,
        source=PROVENANCE_SOURCE_EMAIL_DOWNLOAD,
        link_age_seconds=link_age,
        download_result="downloaded",
    )
