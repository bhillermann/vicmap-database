"""Accept or refuse an operator-supplied order zip, then ingest it (Phase 8).

This module holds a pure decision (``decide``) and the local-file ingestion
that acts on it (``ingest_zip_file``). The inbox scan is supplied by the
caller as ``inventory_source``, so this module makes no network call of its
own, and it touches no database (D-145).

Nothing in ``artifacts/`` is ever deleted or overwritten in place (D-137):
the accepted bytes are copied into a same-directory temporary name, verified
by re-hashing, and published with ``os.link``, which refuses an existing
name. Every outcome is a closed-vocabulary ``SuccessEvent`` or
``SafeFailure`` that names no path, directory or file name (D-144).
"""

from __future__ import annotations

import hashlib
import os
import re
import stat
import tempfile
import zipfile
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable

from vicmap_acquire.download import (
    PROVENANCE_SIDECAR_SUFFIX,
    PROVENANCE_SOURCE_OPERATOR_ZIP,
    ArtifactWriteFailed,
    _fsync_directory,
    write_provenance_sidecar,
)
from vicmap_acquire.evidence import ReasonCode, SafeFailure, SuccessEvent, fingerprint
from vicmap_acquire.inventory import (
    InventoryNote,
    InventoryResult,
    MessageRef,
    OrderInventory,
    OrderStatus,
)
from vicmap_acquire.report import report_directory_name
from vicmap_acquire.subjects import _ORDER_ID_PATTERN


# D-105/D-142: the single order-ID shape, matched against the whole name.
# fullmatch only: never match, "$", isalnum or case folding (RESEARCH
# Pitfall 4).
_ZIP_FILENAME = re.compile(rf"Order_({_ORDER_ID_PATTERN})\.zip")

# D-149: the only notes an expired order may carry and still be accepted.
ALLOWED_EXPIRED_NOTES = frozenset({InventoryNote.EARLIER_ORDER_ISSUE})

_COPY_CHUNK_BYTES = 1024 * 1024
_MIN_FINGERPRINT_HEX_CHARS = 8
_MAX_FINGERPRINT_HEX_CHARS = 64


def parse_zip_filename(name: object) -> str | None:
    """Return the order ID when ``name`` is exactly ``Order_<ID>.zip``."""

    if not isinstance(name, str):
        return None
    matched = _ZIP_FILENAME.fullmatch(name)
    if matched is None:
        return None
    return matched.group(1)


@dataclass(frozen=True)
class ZipAccept:
    order_id: str
    ready_message: MessageRef
    archive_zip: bool
    archive_sidecar: bool


@dataclass(frozen=True)
class ZipRefuse:
    reason: ReasonCode
    order_id: str | None


def zip_name_refusal(filename: object, requested_order_id: str | None) -> ZipRefuse | None:
    """D-142: refuse a name that is not exact, or an ``--order`` that differs.

    The requested value is compared only; it is never stored or emitted.
    """

    parsed = parse_zip_filename(filename)
    if parsed is None:
        return ZipRefuse(ReasonCode.ZIP_FILENAME_INVALID, None)
    if requested_order_id is not None and requested_order_id != parsed:
        return ZipRefuse(ReasonCode.ZIP_ORDER_ID_MISMATCH, parsed)
    return None


_STATUS_REFUSALS = {
    OrderStatus.DOWNLOADABLE: ReasonCode.ZIP_ORDER_DOWNLOADABLE,
    OrderStatus.NO_READY_NOTIFICATION: ReasonCode.ZIP_ORDER_NO_READY_NOTIFICATION,
    OrderStatus.ORDER_ISSUE: ReasonCode.ZIP_ORDER_ISSUE,
}


def decide(
    orders: tuple[OrderInventory, ...],
    *,
    filename: object,
    requested_order_id: str | None,
    existing_zip: bool,
    existing_sidecar: bool,
) -> ZipAccept | ZipRefuse:
    """Accept only an expired, cleanly evidenced order; refuse everything else.

    Pure: no filesystem, Graph or clock. This is the order-level rule
    measured in RESEARCH M1 (D-149): most anomaly notes attach to messages
    other than the selected ready notification, so the whole row must be
    clean, not just the selected message. Any status, note or anomaly this
    code does not explicitly allow refuses (fail closed).
    """

    name_refusal = zip_name_refusal(filename, requested_order_id)
    if name_refusal is not None:
        return name_refusal
    order_id = parse_zip_filename(filename)

    rows = [row for row in orders if row.order_id == order_id]
    if not rows:
        return ZipRefuse(ReasonCode.ZIP_ORDER_NOT_IN_INBOX, order_id)
    if len(rows) > 1:
        return ZipRefuse(ReasonCode.ZIP_ORDER_NEEDS_REVIEW, order_id)
    row = rows[0]

    if not isinstance(row.status, OrderStatus):
        return ZipRefuse(ReasonCode.ZIP_ORDER_NEEDS_REVIEW, order_id)
    if row.status in _STATUS_REFUSALS:
        return ZipRefuse(_STATUS_REFUSALS[row.status], order_id)
    if row.status is not OrderStatus.EXPIRED:
        return ZipRefuse(ReasonCode.ZIP_ORDER_NEEDS_REVIEW, order_id)

    if (
        row.selected_message is None
        or row.link_expires_at is None
        or row.anomalies
        or any(not isinstance(entry.note, InventoryNote) for entry in row.notes)
        or any(
            entry.note not in ALLOWED_EXPIRED_NOTES
            and entry.note is not InventoryNote.NEWER_UNAUTHENTICATED_MESSAGE
            for entry in row.notes
        )
    ):
        return ZipRefuse(ReasonCode.ZIP_ORDER_NEEDS_REVIEW, order_id)
    if any(
        entry.note is InventoryNote.NEWER_UNAUTHENTICATED_MESSAGE for entry in row.notes
    ):
        # D-150: its own reason, worded as a review prompt.
        return ZipRefuse(ReasonCode.ZIP_ORDER_NEWER_UNAUTHENTICATED, order_id)

    return ZipAccept(order_id, row.selected_message, existing_zip, existing_sidecar)


def _positive_int(value: object, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError(f"{name} must be a positive integer")
    return value


@dataclass(frozen=True)
class ZipIntakePolicy:
    """The shipped ceilings an operator zip is checked against (D-151)."""

    artifacts_dir: Path
    max_archive_bytes: int
    max_total_bytes: int
    max_member_bytes: int
    max_member_count: int
    max_compression_ratio: int
    fingerprint_hex_chars: int

    def __post_init__(self) -> None:
        if not isinstance(self.artifacts_dir, Path) or not self.artifacts_dir.is_absolute():
            raise ValueError("artifacts_dir must be an absolute Path")
        for name in (
            "max_archive_bytes",
            "max_total_bytes",
            "max_member_bytes",
            "max_member_count",
            "max_compression_ratio",
            "fingerprint_hex_chars",
        ):
            _positive_int(getattr(self, name), name)
        if self.max_member_bytes > self.max_total_bytes:
            raise ValueError("max_member_bytes must not exceed max_total_bytes")
        if not (
            _MIN_FINGERPRINT_HEX_CHARS
            <= self.fingerprint_hex_chars
            <= _MAX_FINGERPRINT_HEX_CHARS
        ):
            raise ValueError("fingerprint_hex_chars must be between 8 and 64")


def zip_ceiling_violation(infolist, *, archive_bytes: int, policy: ZipIntakePolicy) -> bool:
    """D-151: True when the declared central directory or the size is over policy.

    Pure. Declared sizes are untrusted; the extraction guard re-checks the
    real bytes during discovery.
    """

    if archive_bytes > policy.max_archive_bytes:
        return True
    if len(infolist) > policy.max_member_count:
        return True
    total = 0
    for member in infolist:
        if member.file_size > policy.max_member_bytes:
            return True
        total += member.file_size
        if member.compress_size > 0:
            if member.file_size / member.compress_size > policy.max_compression_ratio:
                return True
        elif member.file_size > 0:
            return True
    return total > policy.max_total_bytes


@dataclass(frozen=True)
class ZipIngested:
    order_id: str
    sha256: str
    byte_count: int
    message_fingerprint: str
    supplied_at: datetime
    intake: str
    archived_existing: bool
    drop_file_removed: bool | None
    fingerprint_hex_chars: int

    def event(self) -> SuccessEvent:
        return SuccessEvent.operator_zip_ingested(
            order_id=self.order_id,
            byte_count=self.byte_count,
            sha256=self.sha256,
            message_fingerprint=self.message_fingerprint,
            supplied_at=self.supplied_at,
            intake=self.intake,
            archived_existing=self.archived_existing,
            drop_file_removed=self.drop_file_removed,
            fingerprint_hex_chars=self.fingerprint_hex_chars,
        )


@dataclass(frozen=True)
class ZipRefused:
    reason: ReasonCode
    order_id: str | None

    def failure(self) -> SafeFailure:
        return SafeFailure(self.reason, order_id=self.order_id)


class _SourceReadFailed(Exception):
    """The operator's file could not be read mid-copy (RESEARCH A3)."""


class _TempWriteFailed(Exception):
    """The temp copy inside artifacts/ could not be written or synced."""


def _copy_and_hash(source_file, temp_file) -> tuple[str, int]:
    """Copy ``source_file`` into ``temp_file``; return (SHA-256 hex, bytes).

    A read error is the operator's file (``_SourceReadFailed``); a write,
    flush or fsync error is ours (``_TempWriteFailed``). The two map to
    different reasons, so they must not be conflated.
    """

    digest = hashlib.sha256()
    byte_count = 0
    while True:
        try:
            chunk = source_file.read(_COPY_CHUNK_BYTES)
        except OSError:
            raise _SourceReadFailed() from None
        if not chunk:
            break
        digest.update(chunk)
        byte_count += len(chunk)
        try:
            temp_file.write(chunk)
        except OSError:
            raise _TempWriteFailed() from None
    try:
        temp_file.flush()
        os.fsync(temp_file.fileno())
    except OSError:
        raise _TempWriteFailed() from None
    return digest.hexdigest(), byte_count


def _sha256_of_path(path: Path) -> str:
    """Re-read ``path`` from disk and return its SHA-256 hex (D-134)."""

    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        for chunk in iter(lambda: stream.read(_COPY_CHUNK_BYTES), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _inside_artifacts(source: Path, artifacts_dir: Path) -> bool:
    """True when ``source`` resolves to or under ``artifacts_dir`` (Pitfall 2).

    Resolution follows a symlinked parent. A path that cannot be resolved
    counts as inside, so the check fails closed.
    """

    try:
        resolved = source.resolve()
        root = artifacts_dir.resolve()
    except (OSError, RuntimeError):
        return True
    return resolved == root or root in resolved.parents


def _source_stable(source: Path, descriptor: int, before, byte_count: int) -> bool:
    """RESEARCH Pitfall 6: the source did not change while it was copied.

    The open descriptor must still describe the same unchanged file, the
    name must still be that regular file, and every byte must be copied.
    """

    try:
        after = os.fstat(descriptor)
        named = os.lstat(source)
    except OSError:
        return False
    return (
        after.st_dev == before.st_dev
        and after.st_ino == before.st_ino
        and after.st_size == before.st_size
        and after.st_mtime_ns == before.st_mtime_ns
        and stat.S_ISREG(named.st_mode)
        and named.st_dev == before.st_dev
        and named.st_ino == before.st_ino
        and byte_count == before.st_size
    )


def _recheck_copy(temp_path: Path, byte_count: int, policy: ZipIntakePolicy):
    """Re-run the zip and ceiling checks on the bytes that will be stored."""

    try:
        with open(temp_path, "rb") as stored:
            with zipfile.ZipFile(stored) as archive:
                infolist = archive.infolist()
    except (zipfile.BadZipFile, zipfile.LargeZipFile, OSError, ValueError, EOFError):
        return ReasonCode.ZIP_NOT_A_ZIP
    if zip_ceiling_violation(infolist, archive_bytes=byte_count, policy=policy):
        return ReasonCode.ZIP_EXCEEDS_CEILINGS
    return None


def _archive_existing(artifacts_dir: Path, order_id: str, supplied_at: datetime) -> bool:
    """D-137: move an existing zip and/or sidecar into a fresh superseded dir.

    Returns False, touching nothing, when neither name exists. Otherwise
    creates ``superseded-<supplied_at, microsecond UTC>`` exclusively
    (RESEARCH Pitfall 7: two ingests in one second never share it) and
    renames whatever exists into it under its own name, zip first. Nothing
    is unlinked, truncated or opened for writing. Any failure raises
    ``ArtifactWriteFailed``; a partial move is the crash state the next
    ingest archives ("and/or").
    """

    existing = [
        path
        for path in (
            artifacts_dir / f"Order_{order_id}.zip",
            artifacts_dir / f"Order_{order_id}{PROVENANCE_SIDECAR_SUFFIX}",
        )
        if os.path.lexists(path)
    ]
    if not existing:
        return False
    archive_dir = artifacts_dir / f"superseded-{report_directory_name(supplied_at)}"
    try:
        archive_dir.mkdir(exist_ok=False)
    except OSError:
        raise ArtifactWriteFailed() from None
    for path in existing:
        try:
            os.rename(path, archive_dir / path.name)
        except OSError:
            raise ArtifactWriteFailed() from None
    _fsync_directory(archive_dir)
    _fsync_directory(artifacts_dir)
    return True


def ingest_zip_file(
    source: Path,
    *,
    requested_order_id: str | None,
    inventory_source: Callable[[], InventoryResult],
    policy: ZipIntakePolicy,
    clock: Callable[[], datetime],
) -> ZipIngested | ZipRefused:
    """Ingest one operator zip named on the command line (D-134).

    Order: the name check (no I/O), a local preflight (a regular file, not
    inside ``artifacts/``, opens as a zip, within the ceilings), exactly one
    ``inventory_source()`` call, the pure decision, then the copy, the
    stability check, the re-hash verify, the zip and ceiling re-check of
    the copy, the D-137 archive, the ``os.link`` commit and the sidecar.
    Every refusal before the archive leaves ``artifacts/`` untouched.
    ``source`` is only ever read, never linked, moved or deleted. Exceptions from ``inventory_source`` (including
    ``GraphFailure``) propagate to the caller as run failures.
    """

    name_refusal = zip_name_refusal(source.name, requested_order_id)
    if name_refusal is not None:
        return ZipRefused(name_refusal.reason, name_refusal.order_id)
    order_id = parse_zip_filename(source.name)

    try:
        link_stat = os.lstat(source)
    except OSError:
        return ZipRefused(ReasonCode.ZIP_SOURCE_INVALID, order_id)
    if not stat.S_ISREG(link_stat.st_mode):
        return ZipRefused(ReasonCode.ZIP_SOURCE_INVALID, order_id)
    if _inside_artifacts(source, policy.artifacts_dir):
        return ZipRefused(ReasonCode.ZIP_SOURCE_INVALID, order_id)
    try:
        descriptor = os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return ZipRefused(ReasonCode.ZIP_SOURCE_INVALID, order_id)

    try:
        try:
            open_stat = os.fstat(descriptor)
        except OSError:
            return ZipRefused(ReasonCode.ZIP_SOURCE_INVALID, order_id)
        if (
            not stat.S_ISREG(open_stat.st_mode)
            or open_stat.st_dev != link_stat.st_dev
            or open_stat.st_ino != link_stat.st_ino
        ):
            return ZipRefused(ReasonCode.ZIP_SOURCE_INVALID, order_id)

        source_stream = open(descriptor, "rb", closefd=False)
        try:
            try:
                with zipfile.ZipFile(source_stream) as archive:
                    infolist = archive.infolist()
            except (zipfile.BadZipFile, zipfile.LargeZipFile, OSError, ValueError, EOFError):
                return ZipRefused(ReasonCode.ZIP_NOT_A_ZIP, order_id)
            if zip_ceiling_violation(
                infolist, archive_bytes=open_stat.st_size, policy=policy
            ):
                return ZipRefused(ReasonCode.ZIP_EXCEEDS_CEILINGS, order_id)

            # D-139: the one fresh scan, made only after every local check.
            inventory = inventory_source()

            final_path = policy.artifacts_dir / f"Order_{order_id}.zip"
            sidecar_path = policy.artifacts_dir / f"Order_{order_id}.provenance.json"
            decision = decide(
                inventory.orders,
                filename=source.name,
                requested_order_id=requested_order_id,
                existing_zip=os.path.lexists(final_path),
                existing_sidecar=os.path.lexists(sidecar_path),
            )
            if isinstance(decision, ZipRefuse):
                return ZipRefused(decision.reason, decision.order_id)

            supplied_at = clock()
            try:
                policy.artifacts_dir.mkdir(exist_ok=True)
                temp_descriptor, raw_temp_path = tempfile.mkstemp(
                    prefix=".vicmap-download-", suffix=".part", dir=policy.artifacts_dir
                )
            except OSError:
                return ZipRefused(ReasonCode.ARTIFACT_WRITE_FAILED, order_id)
            temp_path = Path(raw_temp_path)
            try:
                try:
                    with os.fdopen(temp_descriptor, "wb") as output:
                        try:
                            before_copy = os.fstat(descriptor)
                            source_stream.seek(0)
                        except OSError:
                            raise _SourceReadFailed() from None
                        source_sha256, byte_count = _copy_and_hash(
                            source_stream, output
                        )
                except _SourceReadFailed:
                    return ZipRefused(ReasonCode.ZIP_SOURCE_INVALID, order_id)
                except (_TempWriteFailed, OSError):
                    return ZipRefused(ReasonCode.ARTIFACT_WRITE_FAILED, order_id)

                # Pitfall 6: the bytes hashed are the bytes the file held.
                if not _source_stable(
                    source, descriptor, before_copy, byte_count
                ):
                    return ZipRefused(ReasonCode.ZIP_COPY_MISMATCH, order_id)

                # D-134: the copy is verified against the source's digest.
                try:
                    copied_sha256 = _sha256_of_path(temp_path)
                except OSError:
                    return ZipRefused(ReasonCode.ARTIFACT_WRITE_FAILED, order_id)
                if copied_sha256 != source_sha256:
                    return ZipRefused(ReasonCode.ZIP_COPY_MISMATCH, order_id)

                # D-151 again, on the stored bytes rather than the source.
                copy_refusal = _recheck_copy(temp_path, byte_count, policy)
                if copy_refusal is not None:
                    return ZipRefused(copy_refusal, order_id)

                # D-137: an existing pair is moved aside, never overwritten.
                try:
                    archived_existing = _archive_existing(
                        policy.artifacts_dir, order_id, supplied_at
                    )
                except ArtifactWriteFailed:
                    return ZipRefused(ReasonCode.ARTIFACT_WRITE_FAILED, order_id)
                try:
                    os.link(temp_path, final_path)
                except OSError:
                    return ZipRefused(ReasonCode.ARTIFACT_WRITE_FAILED, order_id)
                _fsync_directory(policy.artifacts_dir)

                message_fingerprint = fingerprint(
                    decision.ready_message.graph_message_id,
                    policy.fingerprint_hex_chars,
                )
                try:
                    write_provenance_sidecar(
                        final_path,
                        order_id=order_id,
                        message_fingerprint=message_fingerprint,
                        sha256=source_sha256,
                        byte_count=byte_count,
                        source=PROVENANCE_SOURCE_OPERATOR_ZIP,
                        supplied_at=supplied_at,
                    )
                except ArtifactWriteFailed:
                    return ZipRefused(ReasonCode.ARTIFACT_WRITE_FAILED, order_id)
            finally:
                # The only name this module ever removes is its own temp.
                try:
                    os.unlink(temp_path)
                except OSError:
                    pass
        finally:
            source_stream.close()
    finally:
        try:
            os.close(descriptor)
        except OSError:
            pass

    return ZipIngested(
        order_id=order_id,
        sha256=source_sha256,
        byte_count=byte_count,
        message_fingerprint=message_fingerprint,
        supplied_at=supplied_at,
        intake="file",
        archived_existing=archived_existing,
        drop_file_removed=None,
        fingerprint_hex_chars=policy.fingerprint_hex_chars,
    )
