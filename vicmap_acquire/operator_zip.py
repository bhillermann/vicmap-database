"""Accept or refuse an operator-supplied order zip, then ingest it (Phase 8).

This module holds a pure decision (``decide``) and the local-file ingestion
that acts on it (``ingest_zip_file``). The inbox scan is supplied by the
caller as ``inventory_source``, so this module makes no network call of its
own, and it touches no database (D-145).

Nothing in ``artifacts/`` is ever deleted or overwritten in place (D-137):
the accepted bytes are copied into a same-directory temporary name, verified
by re-hashing, and published with ``os.link``, which refuses an existing
name. If that publish fails after an existing pair was archived, the pair is
renamed back and the then-empty superseded directory is removed (WR-02); the
only directory this module ever removes is one it just created and emptied.
Every outcome is a closed-vocabulary ``SuccessEvent`` or
``SafeFailure`` that names no path, directory or file name (D-144).

``process_drop_folder`` is the drop-folder entry point (ZIP-02), shared by
``ingest_zip.py --drop-folder`` and Phase 9's batch. Its one deletion is the
operator's dropped file, and only as the last step of a verified move: after
the artifact is linked and its sidecar written, and only while the name
still holds the very file that was copied (D-136). An ignored drop-folder
entry is reported by a rendered bare name, never by path (D-138).
"""

from __future__ import annotations

import dataclasses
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
from vicmap_acquire.evidence import (
    ReasonCode,
    SafeFailure,
    SuccessEvent,
    fingerprint,
    render_drop_file_name,
)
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


def _archive_dir_path(artifacts_dir: Path, supplied_at: datetime) -> Path:
    """The superseded directory ``_archive_existing`` creates for ``supplied_at``."""

    return artifacts_dir / f"superseded-{report_directory_name(supplied_at)}"


def _restore_archived(artifacts_dir: Path, order_id: str, supplied_at: datetime) -> None:
    """WR-02: best-effort undo of ``_archive_existing`` after a failed publish.

    Renames the archived zip and sidecar back to their own names, then
    removes the superseded directory if that left it empty. A name that is
    occupied again is never renamed over (a rename silently replaces on
    POSIX), so that file stays archived. Never raises: any failure leaves
    the pair in the superseded directory, the same state as before this
    helper existed, and the caller still fails closed.
    """

    archive_dir = _archive_dir_path(artifacts_dir, supplied_at)
    for name in (
        f"Order_{order_id}.zip",
        f"Order_{order_id}{PROVENANCE_SIDECAR_SUFFIX}",
    ):
        archived = archive_dir / name
        target = artifacts_dir / name
        try:
            if os.path.lexists(archived) and not os.path.lexists(target):
                os.rename(archived, target)
        except OSError:
            continue
    try:
        os.rmdir(archive_dir)
    except OSError:
        pass
    _fsync_directory(artifacts_dir)


def _archive_existing(artifacts_dir: Path, order_id: str, supplied_at: datetime) -> bool:
    """D-137: move an existing zip and/or sidecar into a fresh superseded dir.

    Returns False, touching nothing, when neither name exists. Otherwise
    creates ``superseded-<supplied_at, microsecond UTC>`` exclusively
    (RESEARCH Pitfall 7: two ingests in one second never share it) and
    renames whatever exists into it under its own name, zip first. Nothing
    is unlinked, truncated or opened for writing. Any failure raises
    ``ArtifactWriteFailed``; a failed rename first restores whatever this
    call already moved (WR-01). A restore that cannot finish leaves the
    crash state the next ingest archives ("and/or").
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
    archive_dir = _archive_dir_path(artifacts_dir, supplied_at)
    try:
        archive_dir.mkdir(exist_ok=False)
    except OSError:
        raise ArtifactWriteFailed() from None
    for path in existing:
        try:
            os.rename(path, archive_dir / path.name)
        except OSError:
            # WR-01: undo what this call moved so a failed sidecar rename does
            # not strip the live zip. Only here, after our own exclusive
            # mkdir: a mkdir that failed means the directory is someone
            # else's, and restoring from it could pull an older archive back.
            _restore_archived(artifacts_dir, order_id, supplied_at)
            raise ArtifactWriteFailed() from None
    _fsync_directory(archive_dir)
    _fsync_directory(artifacts_dir)
    return True


def archive_existing_pair(artifacts_dir: Path, order_id: str, at: datetime) -> bool:
    """D-137's ``_archive_existing``, public for its second caller, D-161's download."""

    return _archive_existing(artifacts_dir, order_id, at)


def restore_archived_pair(artifacts_dir: Path, order_id: str, at: datetime) -> None:
    """D-137's ``_restore_archived``, public for its second caller, D-161's download."""

    _restore_archived(artifacts_dir, order_id, at)


class _OpenSource:
    """A preflighted source: its open descriptor, stream and recorded stats.

    ``copy_stat`` is the fstat taken just before the copy started; it is set
    by ``_ingest_accepted`` and is what the drop folder's verified move
    compares against before it deletes anything (D-136).
    """

    def __init__(self, path: Path, order_id: str, descriptor: int, open_stat) -> None:
        self.path = path
        self.order_id = order_id
        self.descriptor = descriptor
        self.open_stat = open_stat
        self.stream = open(descriptor, "rb", closefd=False)
        self.copy_stat = None

    def close(self) -> None:
        try:
            self.stream.close()
        finally:
            try:
                os.close(self.descriptor)
            except OSError:
                pass


def _preflight(source: Path, policy: ZipIntakePolicy) -> _OpenSource | ZipRefused:
    """The local checks made before any scan; no I/O beyond ``source``.

    ``source`` must be a regular file by ``lstat``, must not resolve into
    ``artifacts/``, must open with ``O_NOFOLLOW | O_NONBLOCK`` as the same
    regular file, must open as a zip and must be within the ceilings. On
    success the caller owns the returned handle and must ``close()`` it.
    """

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
        open_stat = os.fstat(descriptor)
    except OSError:
        open_stat = None
    if (
        open_stat is None
        or not stat.S_ISREG(open_stat.st_mode)
        or open_stat.st_dev != link_stat.st_dev
        or open_stat.st_ino != link_stat.st_ino
    ):
        try:
            os.close(descriptor)
        except OSError:
            pass
        return ZipRefused(ReasonCode.ZIP_SOURCE_INVALID, order_id)

    opened = _OpenSource(source, order_id, descriptor, open_stat)
    refusal = None
    try:
        with zipfile.ZipFile(opened.stream) as archive:
            infolist = archive.infolist()
    except (zipfile.BadZipFile, zipfile.LargeZipFile, OSError, ValueError, EOFError):
        refusal = ZipRefused(ReasonCode.ZIP_NOT_A_ZIP, order_id)
    else:
        if zip_ceiling_violation(infolist, archive_bytes=open_stat.st_size, policy=policy):
            refusal = ZipRefused(ReasonCode.ZIP_EXCEEDS_CEILINGS, order_id)
    if refusal is not None:
        opened.close()
        return refusal
    return opened


def _ingest_accepted(
    opened: _OpenSource,
    accept: ZipAccept,
    *,
    policy: ZipIntakePolicy,
    clock: Callable[[], datetime],
    intake: str,
) -> ZipIngested | ZipRefused:
    """Copy, verify, archive and commit an accepted, preflighted source.

    Order: the clock, the copy with its in-flight hash, the stability check,
    the re-hash verify, the zip and ceiling re-check of the copy, the D-137
    archive, the ``os.link`` commit and the sidecar. Every refusal before the
    archive leaves ``artifacts/`` untouched. The source is only ever read,
    never linked, moved or deleted here; the drop folder's delete happens in
    ``process_drop_folder`` after this returns (D-136). A drop-folder result
    carries ``drop_file_removed=False`` until that delete succeeds.
    """

    order_id = accept.order_id
    source = opened.path
    descriptor = opened.descriptor
    source_stream = opened.stream
    final_path = policy.artifacts_dir / f"Order_{order_id}.zip"

    # WR-03: computed before anything in artifacts/ is touched, so a value
    # ``fingerprint`` rejects can never leave a published zip with no sidecar.
    message_fingerprint = fingerprint(
        accept.ready_message.graph_message_id,
        policy.fingerprint_hex_chars,
    )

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
                opened.copy_stat = before_copy
                source_sha256, byte_count = _copy_and_hash(source_stream, output)
        except _SourceReadFailed:
            return ZipRefused(ReasonCode.ZIP_SOURCE_INVALID, order_id)
        except (_TempWriteFailed, OSError):
            return ZipRefused(ReasonCode.ARTIFACT_WRITE_FAILED, order_id)

        # Pitfall 6: the bytes hashed are the bytes the file held.
        if not _source_stable(source, descriptor, before_copy, byte_count):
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
            # WR-02: the publish failed after the live pair was moved aside;
            # put it back so a persistent failure (no hard links on this
            # filesystem) does not strip the working artifact every attempt.
            if archived_existing:
                _restore_archived(policy.artifacts_dir, order_id, supplied_at)
            return ZipRefused(ReasonCode.ARTIFACT_WRITE_FAILED, order_id)
        _fsync_directory(policy.artifacts_dir)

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
        # The only artifacts/ name this module ever removes is its own temp.
        try:
            os.unlink(temp_path)
        except OSError:
            pass

    return ZipIngested(
        order_id=order_id,
        sha256=source_sha256,
        byte_count=byte_count,
        message_fingerprint=message_fingerprint,
        supplied_at=supplied_at,
        intake=intake,
        archived_existing=archived_existing,
        drop_file_removed=False if intake == "drop_folder" else None,
        fingerprint_hex_chars=policy.fingerprint_hex_chars,
    )


def _existing_flags(policy: ZipIntakePolicy, order_id: str | None) -> tuple[bool, bool]:
    if order_id is None:
        return False, False
    return (
        os.path.lexists(policy.artifacts_dir / f"Order_{order_id}.zip"),
        os.path.lexists(
            policy.artifacts_dir / f"Order_{order_id}{PROVENANCE_SIDECAR_SUFFIX}"
        ),
    )


def ingest_zip_file(
    source: Path,
    *,
    requested_order_id: str | None,
    inventory_source: Callable[[], InventoryResult],
    policy: ZipIntakePolicy,
    clock: Callable[[], datetime],
) -> ZipIngested | ZipRefused:
    """Ingest one operator zip named on the command line (D-134).

    Order: the name check (no I/O), the local ``_preflight`` (a regular
    file, not inside ``artifacts/``, opens as a zip, within the ceilings),
    exactly one ``inventory_source()`` call, the pure decision, then
    ``_ingest_accepted`` (copy, stability, re-hash, re-check, archive, link,
    sidecar). ``source`` is only ever read, never linked, moved or deleted.
    Exceptions from ``inventory_source`` (including ``GraphFailure``)
    propagate to the caller as run failures.
    """

    name_refusal = zip_name_refusal(source.name, requested_order_id)
    if name_refusal is not None:
        return ZipRefused(name_refusal.reason, name_refusal.order_id)

    opened = _preflight(source, policy)
    if isinstance(opened, ZipRefused):
        return opened
    try:
        # D-139: the one fresh scan, made only after every local check.
        inventory = inventory_source()
        existing_zip, existing_sidecar = _existing_flags(policy, opened.order_id)
        decision = decide(
            inventory.orders,
            filename=source.name,
            requested_order_id=requested_order_id,
            existing_zip=existing_zip,
            existing_sidecar=existing_sidecar,
        )
        if isinstance(decision, ZipRefuse):
            return ZipRefused(decision.reason, decision.order_id)
        return _ingest_accepted(
            opened, decision, policy=policy, clock=clock, intake="file"
        )
    finally:
        opened.close()


class OperatorZipRunFailure(RuntimeError):
    """A drop-folder run failure: nothing was touched (D-146).

    Carries only a closed ``ReasonCode``; ``str()`` is its value.
    """

    def __init__(self, reason: ReasonCode) -> None:
        if not isinstance(reason, ReasonCode):
            raise TypeError("reason must be a ReasonCode")
        self.reason = reason
        super().__init__(reason.value)

    def __str__(self) -> str:
        return self.reason.value

    def failure(self) -> SafeFailure:
        return SafeFailure(self.reason)


@dataclass(frozen=True)
class ZipIgnored:
    """D-138: a drop-folder entry left untouched, with a closed reason.

    ``name`` is always the output of ``render_drop_file_name``.
    """

    reason: str
    name: str

    def event(self) -> SuccessEvent:
        return SuccessEvent.zip_drop_file_ignored(reason=self.reason, name=self.name)


@dataclass(frozen=True)
class DropFolderOutcome:
    """Every entry's result, in entry-name order, plus the closing counts."""

    results: tuple

    @property
    def accepted_count(self) -> int:
        return sum(isinstance(result, ZipIngested) for result in self.results)

    @property
    def refused_count(self) -> int:
        return sum(isinstance(result, ZipRefused) for result in self.results)

    @property
    def ignored_count(self) -> int:
        return sum(isinstance(result, ZipIgnored) for result in self.results)

    def summary_event(self) -> SuccessEvent:
        return SuccessEvent.zip_drop_folder_processed(
            accepted_count=self.accepted_count,
            refused_count=self.refused_count,
            ignored_count=self.ignored_count,
        )


def _check_drop_dir(drop_dir: Path, policy: ZipIntakePolicy) -> None:
    """Defence in depth behind ``validate_operator_zip_policy`` (D-152).

    Raises ``OperatorZipRunFailure`` before anything is read or touched.
    """

    if not isinstance(drop_dir, Path) or not drop_dir.is_absolute():
        raise OperatorZipRunFailure(ReasonCode.CONFIG_INVALID)
    try:
        resolved = drop_dir.resolve()
        artifacts = policy.artifacts_dir.resolve()
    except (OSError, RuntimeError, ValueError):
        raise OperatorZipRunFailure(ReasonCode.CONFIG_INVALID) from None
    if (
        resolved == artifacts
        or artifacts in resolved.parents
        or resolved in artifacts.parents
    ):
        raise OperatorZipRunFailure(ReasonCode.CONFIG_INVALID)
    try:
        dir_stat = os.lstat(drop_dir)
    except OSError:
        raise OperatorZipRunFailure(ReasonCode.ZIP_DROP_DIR_UNREADABLE) from None
    if stat.S_ISLNK(dir_stat.st_mode):
        raise OperatorZipRunFailure(ReasonCode.CONFIG_INVALID)
    if not stat.S_ISDIR(dir_stat.st_mode):
        raise OperatorZipRunFailure(ReasonCode.ZIP_DROP_DIR_UNREADABLE)
    # WR-01: the verified move ends with an unlink inside this folder. When
    # that cannot succeed, every run would re-ingest the same file (a new
    # superseded-* directory and a rewritten sidecar each time), so refuse
    # before anything is read or touched. ``_remove_drop_file`` still reports
    # a failed delete as ``drop_file_removed=False`` as defence in depth.
    if not os.access(drop_dir, os.W_OK | os.X_OK):
        raise OperatorZipRunFailure(ReasonCode.ZIP_DROP_DIR_NOT_WRITABLE)


def _classify(entry) -> ZipIgnored | None:
    """D-135/D-138: None for a candidate, else why the entry is ignored.

    ``follow_symlinks=False``: a symlink is never a regular file here, even
    when it points at one (RESEARCH M4; ``Path.is_file`` would follow it).
    """

    try:
        regular = entry.is_file(follow_symlinks=False)
    except OSError:
        regular = False
    if not regular:
        return ZipIgnored("not_a_regular_file", render_drop_file_name(entry.name))
    if parse_zip_filename(entry.name) is None:
        return ZipIgnored("name_not_exact", render_drop_file_name(entry.name))
    return None


def _same_file(path: Path, recorded) -> bool:
    """D-136: ``path`` is still exactly the file whose bytes were copied."""

    try:
        current = os.lstat(path)
    except OSError:
        return False
    return (
        stat.S_ISREG(current.st_mode)
        and current.st_dev == recorded.st_dev
        and current.st_ino == recorded.st_ino
        and current.st_size == recorded.st_size
        and current.st_mtime_ns == recorded.st_mtime_ns
    )


def _remove_drop_file(path: Path, drop_dir: Path, recorded) -> bool:
    """The verified move's last step: delete the dropped file (D-136).

    Runs only after the artifact is linked and its sidecar written. Deletes
    only when the name still holds the very file that was copied, unchanged;
    a replaced or modified file, or any error, keeps it. A replacement in
    the instant between this check and the unlink cannot be excluded on
    POSIX; it would need the operator to re-save the file at that instant.
    """

    if recorded is None or not _same_file(path, recorded):
        return False
    try:
        os.unlink(path)
    except OSError:
        return False
    _fsync_directory(drop_dir)
    return True


def process_drop_folder(
    drop_dir: Path,
    *,
    inventory_source: Callable[[], InventoryResult],
    policy: ZipIntakePolicy,
    clock: Callable[[], datetime],
    on_result: Callable[[object], None] | None = None,
) -> DropFolderOutcome:
    """Ingest every expired ``Order_<ID>.zip`` in the drop folder (ZIP-02).

    Phase 9's batch calls this with the scan it already holds as
    ``inventory_source``, so the CLI and the batch share one code path.

    1. ``drop_dir`` is refused, untouched, when it is not absolute, is a
       symlink, or overlaps ``artifacts/`` (``config_invalid``), when it is
       missing, unreadable or not a directory (``zip_drop_dir_unreadable``),
       or when the operator account cannot delete from it
       (``zip_drop_dir_not_writable``), since a file that cannot be removed
       would be ingested again on every run.
    2. Entries come only from ``os.scandir``, in name order, under their
       real names (DrvFs lookups are case-insensitive, RESEARCH M4). Anything
       not a regular file, or not named exactly ``Order_<ID>.zip``, is
       ignored and left alone (D-138).
    3. Every candidate is preflighted; ``inventory_source()`` is called
       once, and only if at least one passed.
    4. Each passing candidate is preflighted again, decided and ingested.
       After the artifact and sidecar are committed, the dropped file is
       deleted only if it is still the same unchanged file (D-136). Nothing
       else ever deletes or renames a drop-folder entry.

    Exceptions from ``inventory_source`` propagate as run failures; nothing
    has been committed by then. An unexpected ``Exception`` while one file is
    ingested is that file's ``internal_failure`` refusal and the run goes on
    (WR-03); ``KeyboardInterrupt`` and ``SystemExit`` propagate.

    ``on_result`` (WR-03) is called once per entry, in entry-name order, as
    soon as that entry and every entry before it are final, and never before
    the scan has succeeded (a run failure at the scan produces no calls). A
    caller that renders there keeps the outcomes of files already committed
    and deleted even if a later file, or the process, fails. The returned
    outcome holds every result as well. An exception from ``on_result``
    propagates.
    """

    _check_drop_dir(drop_dir, policy)
    try:
        with os.scandir(drop_dir) as listing:
            entries = sorted(listing, key=lambda entry: entry.name)
    except OSError:
        raise OperatorZipRunFailure(ReasonCode.ZIP_DROP_DIR_UNREADABLE) from None

    results: dict[str, object] = {}
    emitted = 0

    def emit_ready() -> None:
        nonlocal emitted
        while emitted < len(entries) and entries[emitted].name in results:
            result = results[entries[emitted].name]
            emitted += 1
            if on_result is not None:
                on_result(result)

    candidates: list[str] = []
    for entry in entries:
        ignored = _classify(entry)
        if ignored is not None:
            results[entry.name] = ignored
        else:
            candidates.append(entry.name)

    # Phase A: local checks only, so a folder with no viable file costs no scan.
    passing: list[str] = []
    for name in candidates:
        opened = _preflight(drop_dir / name, policy)
        if isinstance(opened, ZipRefused):
            results[name] = opened
            continue
        opened.close()
        passing.append(name)

    if passing:
        # D-139: one fresh scan per run, shared by every file. Nothing is
        # emitted before it: a failed scan leaves the run with no output.
        inventory = inventory_source()
        emit_ready()
        for name in passing:
            try:
                results[name] = _ingest_drop_file(
                    drop_dir / name, drop_dir, inventory, policy=policy, clock=clock
                )
            except Exception:
                results[name] = ZipRefused(
                    ReasonCode.INTERNAL_FAILURE, parse_zip_filename(name)
                )
            emit_ready()

    emit_ready()
    return DropFolderOutcome(
        tuple(results[entry.name] for entry in entries)
    )


def _ingest_drop_file(
    path: Path,
    drop_dir: Path,
    inventory: InventoryResult,
    *,
    policy: ZipIntakePolicy,
    clock: Callable[[], datetime],
) -> ZipIngested | ZipRefused:
    """Preflight, decide, ingest and (on success) delete one dropped file."""

    opened = _preflight(path, policy)
    if isinstance(opened, ZipRefused):
        return opened
    try:
        existing_zip, existing_sidecar = _existing_flags(policy, opened.order_id)
        decision = decide(
            inventory.orders,
            filename=path.name,
            requested_order_id=None,
            existing_zip=existing_zip,
            existing_sidecar=existing_sidecar,
        )
        if isinstance(decision, ZipRefuse):
            return ZipRefused(decision.reason, decision.order_id)
        result = _ingest_accepted(
            opened, decision, policy=policy, clock=clock, intake="drop_folder"
        )
    finally:
        opened.close()
    if isinstance(result, ZipIngested):
        # The artifact is committed: a fault in the delete is a kept file,
        # never a refusal of a file that was in fact ingested.
        try:
            removed = _remove_drop_file(path, drop_dir, opened.copy_stat)
        except Exception:
            removed = False
        result = dataclasses.replace(result, drop_file_removed=removed)
    return result


# ------------------------------------------------------------ dry run (D-157)


@dataclass(frozen=True)
class PlannedDropZip:
    """D-157: a dropped zip a real run would accept, measured but not moved."""

    order_id: str
    sha256: str
    byte_count: int
    message_fingerprint: str


@dataclass(frozen=True)
class DropFolderPlan:
    """``plan_drop_folder``'s results, in entry-name order, plus the counts."""

    results: tuple

    @property
    def accepted_count(self) -> int:
        return sum(isinstance(result, PlannedDropZip) for result in self.results)

    @property
    def refused_count(self) -> int:
        return sum(isinstance(result, ZipRefused) for result in self.results)

    @property
    def ignored_count(self) -> int:
        return sum(isinstance(result, ZipIgnored) for result in self.results)


_PLAN_CHUNK_BYTES = 1024 * 1024


def _plan_drop_file(
    path: Path, inventory: InventoryResult, policy: ZipIntakePolicy
) -> PlannedDropZip | ZipRefused:
    """``_ingest_drop_file``'s preflight and decision, then a hash; no writes."""

    opened = _preflight(path, policy)
    if isinstance(opened, ZipRefused):
        return opened
    try:
        existing_zip, existing_sidecar = _existing_flags(policy, opened.order_id)
        decision = decide(
            inventory.orders,
            filename=path.name,
            requested_order_id=None,
            existing_zip=existing_zip,
            existing_sidecar=existing_sidecar,
        )
        if isinstance(decision, ZipRefuse):
            return ZipRefused(decision.reason, decision.order_id)
        digest = hashlib.sha256()
        byte_count = 0
        try:
            opened.stream.seek(0)
            while True:
                chunk = opened.stream.read(_PLAN_CHUNK_BYTES)
                if not chunk:
                    break
                digest.update(chunk)
                byte_count += len(chunk)
        except OSError:
            return ZipRefused(ReasonCode.ZIP_SOURCE_INVALID, decision.order_id)
        return PlannedDropZip(
            order_id=decision.order_id,
            sha256=digest.hexdigest(),
            byte_count=byte_count,
            message_fingerprint=fingerprint(
                decision.ready_message.graph_message_id, policy.fingerprint_hex_chars
            ),
        )
    finally:
        opened.close()


def plan_drop_folder(
    drop_dir: Path, *, inventory: InventoryResult, policy: ZipIntakePolicy
) -> DropFolderPlan:
    """D-157: what ``process_drop_folder`` would do, without doing any of it.

    The same drop-dir checks, the same entries in name order, the same
    ignore rules, preflight and decision against the scan the caller
    already holds (it never calls a scan). A file that would be accepted
    is hashed through its already-open handle. It copies, moves, deletes
    and creates nothing, in the drop folder or in ``artifacts/``. A file
    ``process_drop_folder`` would accept can still be refused there by a
    later copy, stability or archive check; the plan cannot foresee those.
    """

    _check_drop_dir(drop_dir, policy)
    try:
        with os.scandir(drop_dir) as listing:
            entries = sorted(listing, key=lambda entry: entry.name)
    except OSError:
        raise OperatorZipRunFailure(ReasonCode.ZIP_DROP_DIR_UNREADABLE) from None

    results: list[object] = []
    for entry in entries:
        ignored = _classify(entry)
        if ignored is not None:
            results.append(ignored)
            continue
        try:
            results.append(_plan_drop_file(drop_dir / entry.name, inventory, policy))
        except Exception:
            results.append(
                ZipRefused(ReasonCode.INTERNAL_FAILURE, parse_zip_filename(entry.name))
            )
    return DropFolderPlan(tuple(results))
