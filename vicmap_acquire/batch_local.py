"""Local run-directory state for the batch (D-160, D-165 to D-168).

Four jobs, all about what is on this machine's disk:

- ``recognise_published``: the D-160 predicate. It proves that an earlier
  run already published exactly the zip on disk, so the order is recorded as
  recognised instead of being reloaded (OK0VUZ and every crash after a
  promotion commit, D-180).
- ``clean_run_directory``: removes the unpacked delivery from the run folder
  of an order that has just been published, keeping the proof files (D-167).
- ``leftover_run_directories``: a read-only walk the report uses to list
  earlier and failed run folders with their sizes (D-168).
- ``download_space_ok`` and ``unpack_space_ok``: the two free-space checks
  (D-165, D-166), and ``extra_space_ok``, the operator's optional extra
  mount points (review WR-02).
- ``database_space_local``: the Phase 14 database disk gate for a local
  PostgreSQL (D-255, D-258, D-260), measured after unpack and before staging.
- ``database_space_system_stats``: the remote gate that reads the server's own
  mount (D-262) and applies the local rule, kind ``free``. Its probe is
  injected.
- ``database_space_budget``: the remote size-budget gate (D-261), which
  compares the database's size plus the order against a configured ceiling and
  reports kind ``budget``, never ``free``. Its probe is injected.

This module never writes to ``artifacts/``: it only re-hashes the zip there.
It has no database access of its own. The publication classification and
the table owners reach it as injected callables, and ``vicmap_acquire.publish``
is imported only for its verdict and exception types.
"""

from __future__ import annotations

import os
import re
import shutil
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Mapping

from vicmap_acquire import evidence, extraction, manifest
from vicmap_acquire.batch_plan import (
    LocalZip,
    LocalZipState,
    RecognitionProof,
    StepFailure,
)
from vicmap_acquire.evidence import ReasonCode
from vicmap_acquire.publish import (
    PublicationAmbiguous,
    PublicationClassification,
    PublicationSuperseded,
    PublicationVerdict,
)


_ORDER_ID = re.compile(r"[A-Za-z0-9]+")
_RUN_TS = re.compile(r"[0-9]{8}T[0-9]{6}Z")

Classify = Callable[[str, str, tuple[str, ...]], PublicationClassification]
Owners = Callable[[tuple[str, ...]], Mapping[str, "str | None"]]


def _require_order_id(order_id: object) -> str:
    if not isinstance(order_id, str) or _ORDER_ID.fullmatch(order_id) is None:
        raise ValueError("order_id must be letters and digits only")
    return order_id


def _real_directory(path: Path) -> bool:
    """True only for a directory that is not a symlink (lstat, never followed)."""

    try:
        return stat.S_ISDIR(os.lstat(path).st_mode)
    except OSError:
        return False


def _run_directories_newest_first(order_root: Path) -> list[Path]:
    """Every ``<ts>`` run directory under ``order_root``, newest first.

    Only names that are run timestamps and real directories count, so a
    ``.tmp-*`` extraction directory, a plain file, a symlink or any other
    name is never read as a run (adoption.py skips the same entries). A
    missing, symlinked or unreadable order directory has no runs.
    """

    if not _real_directory(order_root):
        return []
    try:
        with os.scandir(order_root) as entries:
            names = [
                entry.name
                for entry in entries
                if _RUN_TS.fullmatch(entry.name) is not None
                and _real_directory(order_root / entry.name)
            ]
    except OSError:
        return []
    return [order_root / name for name in sorted(names, reverse=True)]


def _verified_run(
    run_directory: Path, order_id: str, local: LocalZip
) -> tuple[str, tuple[str, ...]] | None:
    """``(digest, targets)`` when ``run_directory``'s digest-verified manifest
    describes exactly this order and this zip, else None."""

    try:
        found = manifest.read_manifest(run_directory)
        if (
            found.order_id != order_id
            or found.run_timestamp != run_directory.name
            or found.artifact_sha256 != local.sha256
            or found.artifact_byte_count != local.byte_count
            or found.message_fingerprint != local.message_fingerprint
        ):
            return None
        digest = manifest.manifest_digest(run_directory)
        targets = tuple(layer.target_table for layer in found.layers)
    except (manifest.ManifestFailure, OSError, ValueError, RecursionError, MemoryError):
        return None
    if not targets:
        return None
    return digest, targets


def recognise_published(
    *,
    run_root: Path,
    artifacts_dir: Path,
    order_id: str,
    local: LocalZip,
    classify: Classify,
    owners: Owners,
) -> RecognitionProof | None:
    """D-160 predicate P: the earlier run that already published this zip.

    Returns the proof for the newest run directory ``R`` under
    ``run_root/order_id`` for which all of these hold (RESEARCH Pattern 4):

    1. ``manifest.read_manifest(R)`` passes its digest check, and the
       manifest names this order and ``R``'s own timestamp;
    2. the manifest's artifact SHA-256, byte count and message fingerprint
       equal the local zip's sidecar values;
    3. the zip's bytes in ``artifacts_dir`` still hash to that SHA-256 (the
       sidecar alone is never trusted; checked once, before any run);
    4. ``classify(R.name, digest, targets)`` returns verdict ``RESUME``: every
       layer has its marker and the live table's OID still equals it (D-81);
    5. ``owners(targets)`` names this order for every target.

    None means "not recognised": the order is processed from the zip on disk.
    A superseded or ambiguous publication, a ``PROMOTE`` verdict, or a target
    owned by another order or nobody is not recognised. Any other exception
    from ``classify`` or ``owners`` fails the order with
    ``db_audit_read_failed``, because a database blip must never trigger a
    reload of millions of rows.

    Writes nothing: no marker, no outcome, no file (D-88, PROHIB-33).
    """

    order_id = _require_order_id(order_id)
    if not isinstance(local, LocalZip) or local.state is not LocalZipState.OK:
        raise ValueError("recognition needs a local zip in state OK")

    try:
        extraction.verify_artifact(
            Path(artifacts_dir) / f"Order_{order_id}.zip",
            expected_sha256=local.sha256,
            expected_byte_count=local.byte_count,
        )
    except extraction.ArchiveFailure:
        return None

    for run_directory in _run_directories_newest_first(Path(run_root) / order_id):
        verified = _verified_run(run_directory, order_id, local)
        if verified is None:
            continue
        digest, targets = verified

        try:
            classification = classify(run_directory.name, digest, targets)
        except (PublicationSuperseded, PublicationAmbiguous):
            continue
        except (KeyboardInterrupt, SystemExit):
            raise
        except Exception:
            raise StepFailure(ReasonCode.DB_AUDIT_READ_FAILED) from None
        if not isinstance(classification, PublicationClassification):
            raise StepFailure(ReasonCode.INTERNAL_FAILURE)
        if classification.verdict is not PublicationVerdict.RESUME:
            continue

        try:
            owned_by = owners(targets)
        except (KeyboardInterrupt, SystemExit):
            raise
        except Exception:
            raise StepFailure(ReasonCode.DB_AUDIT_READ_FAILED) from None
        if not isinstance(owned_by, Mapping):
            raise StepFailure(ReasonCode.INTERNAL_FAILURE)
        if any(owned_by.get(target) != order_id for target in targets):
            continue

        try:
            return RecognitionProof(
                run_ts=run_directory.name, manifest_digest=digest, target_tables=targets
            )
        except ValueError:
            continue
    return None


# -- D-167: cleanup after a successful publish -------------------------------

# The three D-167 proof files: the EVID-01 evidence and adoption's input.
KEEP_NAMES = frozenset({"manifest.json", "manifest.json.sha256", "summary.json"})

# A deliberate extension of D-167's keep list, which names only the three
# proof files: the ogr2ogr diagnostics ``db_load_*.stderr`` are a few bytes
# each and are kept too, so a suspect load can still be diagnosed after
# cleanup (RESEARCH Pattern 10).
_KEPT_LOG_PREFIX = "db_load_"
_KEPT_LOG_SUFFIX = ".stderr"


def _kept(name: str) -> bool:
    return name in KEEP_NAMES or (
        name.startswith(_KEPT_LOG_PREFIX) and name.endswith(_KEPT_LOG_SUFFIX)
    )


class CleanupRefused(RuntimeError):
    """The run directory was not cleaned, or not completely (D-167).

    Carries no path: ``str(self)`` is always exactly ``self.code``. The
    caller records ``batch_cleanup_failed``; the publish itself stands.
    """

    code = "batch_cleanup_failed"

    def __init__(self) -> None:
        super().__init__(self.code)


def _tree_bytes(path: Path) -> int:
    """Summed ``lstat`` sizes of ``path`` and everything under it.

    Never follows a symlink: a link counts as the link itself. An entry that
    cannot be read is left out of the total.
    """

    total = 0
    pending = [os.fspath(path)]
    while pending:
        current = pending.pop()
        try:
            info = os.lstat(current)
        except OSError:
            continue
        total += info.st_size
        if stat.S_ISDIR(info.st_mode):
            try:
                with os.scandir(current) as entries:
                    pending.extend(entry.path for entry in entries)
            except OSError:
                continue
    return total


def clean_run_directory(run_root: Path, order_id: str, run_timestamp: str) -> int:
    """Delete the unpacked delivery from one published run directory (D-167).

    Removes every top-level entry of ``run_root/order_id/run_timestamp``
    except ``KEEP_NAMES`` and ``db_load_*.stderr``, and returns the bytes
    freed (summed ``lstat`` sizes of everything removed, directories
    included).

    Refuses with ``CleanupRefused`` before deleting anything when the order
    ID or timestamp is malformed (checked before any filesystem call), or
    when the order directory or the run directory is a symlink or not a
    directory. Inside the run directory a symlink is unlinked as a link, so
    its target is never touched, and each real child directory goes to
    ``shutil.rmtree``, which is symlink-attack resistant on this platform.
    Sibling run directories, ``.tmp-*`` directories and ``artifacts/`` are
    never touched (BATCH-06, D-168, PROHIB-34).

    A deletion error raises ``CleanupRefused`` after whatever was already
    removed; the caller keeps the order published.
    """

    if not isinstance(order_id, str) or _ORDER_ID.fullmatch(order_id) is None:
        raise CleanupRefused()
    if not isinstance(run_timestamp, str) or _RUN_TS.fullmatch(run_timestamp) is None:
        raise CleanupRefused()

    try:
        root = Path(run_root).resolve()
    except (OSError, RuntimeError):
        raise CleanupRefused() from None
    order_directory = root / order_id
    run_directory = order_directory / run_timestamp
    if not _real_directory(order_directory) or not _real_directory(run_directory):
        raise CleanupRefused()

    freed = 0
    try:
        with os.scandir(run_directory) as scanned:
            entries = list(scanned)
        for entry in entries:
            if _kept(entry.name):
                continue
            info = entry.stat(follow_symlinks=False)
            if stat.S_ISDIR(info.st_mode):
                size = _tree_bytes(Path(entry.path))
                shutil.rmtree(entry.path)
            else:
                size = info.st_size
                os.unlink(entry.path)
            freed += size
    except OSError:
        raise CleanupRefused() from None
    return freed


# -- D-168: the read-only leftovers walk --------------------------------------

_TEMP_PREFIX = ".tmp-"
LEFTOVER_KINDS = ("run", "temp")


@dataclass(frozen=True)
class LeftoverRunDirectory:
    """A run directory still holding more than the proof files, or a
    ``.tmp-<ts>`` directory a failed extraction left behind (D-168)."""

    order_id: str
    run_ts: str
    kind: str
    byte_count: int

    def __post_init__(self) -> None:
        _require_order_id(self.order_id)
        if not isinstance(self.run_ts, str) or _RUN_TS.fullmatch(self.run_ts) is None:
            raise ValueError("run_ts must be a run-folder timestamp")
        if self.kind not in LEFTOVER_KINDS:
            raise ValueError("kind must be run or temp")
        if (
            isinstance(self.byte_count, bool)
            or not isinstance(self.byte_count, int)
            or self.byte_count < 0
        ):
            raise ValueError("byte_count must be a non-negative integer")


def _holds_more_than_proof(run_directory: Path) -> bool:
    try:
        with os.scandir(run_directory) as entries:
            return any(not _kept(entry.name) for entry in entries)
    except OSError:
        return False


def _scan_names(directory: Path) -> list[str]:
    try:
        with os.scandir(directory) as entries:
            return [entry.name for entry in entries]
    except OSError:
        return []


def leftover_run_directories(run_root: Path) -> tuple[LeftoverRunDirectory, ...]:
    """Every leftover under ``run_root``, sorted, for the report (D-168).

    One entry per run directory that still holds anything outside the keep
    list (kind ``run``) and per ``.tmp-<ts>`` directory (kind ``temp``),
    with the directory's ``lstat``-walked size. Cleaned run directories, the
    ``.batch.lock`` file and anything that is not an order directory are
    skipped. Read-only, and never follows a symlink: a symlinked order or run
    directory is skipped, and a link inside a run counts as the link.
    """

    root = Path(run_root)
    found: list[LeftoverRunDirectory] = []
    for order_id in _scan_names(root):
        order_directory = root / order_id
        if _ORDER_ID.fullmatch(order_id) is None or not _real_directory(order_directory):
            continue
        for name in _scan_names(order_directory):
            directory = order_directory / name
            if _RUN_TS.fullmatch(name) is not None:
                kind, run_ts = "run", name
            elif name.startswith(_TEMP_PREFIX) and _RUN_TS.fullmatch(
                name[len(_TEMP_PREFIX):]
            ) is not None:
                kind, run_ts = "temp", name[len(_TEMP_PREFIX):]
            else:
                continue
            if not _real_directory(directory):
                continue
            if kind == "run" and not _holds_more_than_proof(directory):
                continue
            found.append(
                LeftoverRunDirectory(
                    order_id=order_id,
                    run_ts=run_ts,
                    kind=kind,
                    byte_count=_tree_bytes(directory),
                )
            )
    return tuple(sorted(found, key=lambda item: (item.order_id, item.run_ts, item.kind)))


# -- D-165, D-166: free-space checks -------------------------------------------


def _positive_integer(value: object, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError(f"{name} must be a positive integer")
    return value


def _nearest_existing(path: Path) -> Path:
    """``path`` itself or its nearest ancestor that exists (lstat)."""

    current = Path(os.path.abspath(path))
    while not os.path.lexists(current) and current.parent != current:
        current = current.parent
    return current


def free_bytes(path: Path, *, disk_usage=shutil.disk_usage) -> int:
    """Free bytes on the filesystem that holds ``path``, or would hold it.

    A path that does not exist yet (``artifacts/`` or ``runs/`` before the
    first run) is measured at its nearest existing ancestor.
    """

    return disk_usage(_nearest_existing(Path(path))).free


def download_space_ok(path: Path, max_bytes: int, *, disk_usage=shutil.disk_usage) -> bool:
    """D-166 check 1: before a download, free space where the zip lands must
    be at least ``[download] max_bytes``. Equal passes."""

    required = _positive_integer(max_bytes, "max_bytes")
    return free_bytes(path, disk_usage=disk_usage) >= required


def unpack_space_ok(
    run_root: Path, byte_count: int, multiple: int, *, disk_usage=shutil.disk_usage
) -> bool:
    """D-165/D-166 check 2: before unpacking, free space on the filesystem
    holding ``runs/`` must be at least ``multiple`` times the zip's real size
    (OK0VUZ unpacked to 4.18 times its zip). Equal passes."""

    required = _positive_integer(byte_count, "byte_count") * _positive_integer(
        multiple, "multiple"
    )
    return free_bytes(run_root, disk_usage=disk_usage) >= required


def extra_space_ok(
    paths: tuple[Path, ...], minimum: int | None, *, disk_usage=shutil.disk_usage
) -> bool:
    """Review WR-02: every configured extra path's filesystem has at least
    ``minimum`` bytes free. Equal passes; no paths always passes.

    Each path is measured exactly as configured, with no nearest-ancestor
    fallback, so under WSL ``/mnt/c`` measures the Windows drive that backs
    the virtual disk ``artifacts/`` and ``runs/`` live on. A path that
    cannot be measured (gone, unmounted, unreadable) fails the check: the
    order is skipped for disk space rather than run blind.
    """

    paths = tuple(paths)
    if not paths:
        return True
    required = _positive_integer(minimum, "minimum")
    for path in paths:
        try:
            free = disk_usage(Path(path)).free
        except OSError:
            return False
        if free < required:
            return False
    return True


# -- D-255, D-258, D-260: the database disk gate (local mode) ------------------


@dataclass(frozen=True)
class DatabaseSpaceResult:
    """One database disk measurement: byte counts and closed strings only.

    No path, mount name or host is ever carried (D-263, T-14-03).
    ``outcome`` is ``passed``, ``insufficient`` or ``unmeasurable``; ``kind``
    is ``free`` for this plan (``budget`` is plan 14-04). A count that was not
    measured is ``None``.
    """

    outcome: str
    kind: str
    unpacked_bytes: int | None
    required_bytes: int | None
    measured_bytes: int | None

    def __post_init__(self) -> None:
        if self.outcome not in evidence._DATABASE_SPACE_OUTCOMES:
            raise ValueError("outcome must be passed, insufficient or unmeasurable")
        if self.kind not in {"free", "budget"}:
            raise ValueError("kind must be free or budget")
        for name in ("unpacked_bytes", "required_bytes", "measured_bytes"):
            value = getattr(self, name)
            if value is not None and (
                isinstance(value, bool) or not isinstance(value, int) or value < 0
            ):
                raise ValueError(f"{name} must be None or a non-negative integer")


def unpacked_bytes(run_directory: Path) -> int:
    """Summed ``lstat`` sizes of ``run_directory`` and everything under it.

    Like ``_tree_bytes`` it never follows a symlink, but an ``OSError``
    propagates instead of being skipped: an undercount could pass an order
    that does not fit (D-260).
    """

    total = 0
    pending = [os.fspath(run_directory)]
    while pending:
        current = pending.pop()
        info = os.lstat(current)
        total += info.st_size
        if stat.S_ISDIR(info.st_mode):
            with os.scandir(current) as entries:
                pending.extend(entry.path for entry in entries)
    return total


def required_free_bytes(unpacked: int, multiple: int, floor: int) -> int:
    """D-255: ``max(multiple x unpacked bytes, floor)``."""

    return max(multiple * unpacked, floor)


def _device_of(path: Path) -> int:
    return os.stat(path).st_dev


def database_space_local(
    run_directory: Path,
    paths: tuple[Path, ...],
    multiple: int,
    min_free_bytes: int,
    *,
    disk_usage=shutil.disk_usage,
    device_of=_device_of,
) -> DatabaseSpaceResult:
    """D-255, D-258, D-260: does every configured filesystem hold this order?

    The requirement is ``max(multiple x the run folder's unpacked bytes,
    min_free_bytes)``, measured against the lowest free space among the
    configured paths. Each path is measured exactly as given, with no
    nearest-ancestor fallback (``statvfs`` needs only search permission on the
    path's prefix, RESEARCH Pitfall 8), and paths on one device (``st_dev``)
    are measured once (D-258). Equal passes. A run folder that cannot be read,
    a path that cannot be measured and an empty path tuple are all
    ``unmeasurable``, never ``passed`` (D-260). This function never raises
    for a measurement fault.
    """

    try:
        unpacked = unpacked_bytes(run_directory)
    except OSError:
        return DatabaseSpaceResult("unmeasurable", "free", None, None, None)
    required = required_free_bytes(unpacked, multiple, min_free_bytes)
    if not paths:
        return DatabaseSpaceResult("unmeasurable", "free", unpacked, required, None)
    seen: set[int] = set()
    lowest: int | None = None
    for path in paths:
        try:
            device = device_of(path)
            if device in seen:
                continue
            free = disk_usage(path).free
        except OSError:
            return DatabaseSpaceResult("unmeasurable", "free", unpacked, required, None)
        seen.add(device)
        lowest = free if lowest is None else min(lowest, free)
    outcome = "passed" if lowest is not None and lowest >= required else "insufficient"
    return DatabaseSpaceResult(outcome, "free", unpacked, required, lowest)


# -- D-260, D-261: the database disk gate (budget mode) ------------------------


class MeasurementFailed(Exception):
    """A remote probe could not measure. The gate maps it to ``unmeasurable``
    (D-260); it carries no message, so nothing the server or a driver said can
    reach an order's result."""


def database_space_budget(
    run_directory: Path,
    multiple: int,
    max_database_bytes: int,
    *,
    database_size,
) -> DatabaseSpaceResult:
    """D-261: does the database stay within its configured ceiling?

    ``required`` is ``multiple x the run folder's unpacked bytes`` with no
    floor. ``measured`` is ``max_database_bytes - database_size()``, clamped
    to 0 so every count stays non-negative. The comparison ``measured >=
    required`` is the same in every mode, so size plus required equal to the
    ceiling passes. The result's kind is always ``budget``: a size budget is
    not free space and is never reported as free (T-14-15). A run folder that
    cannot be read, and a probe that raises ``MeasurementFailed``, are
    ``unmeasurable``, never ``passed`` (D-260). ``database_size`` is injected;
    this function never touches a database.
    """

    try:
        unpacked = unpacked_bytes(run_directory)
    except OSError:
        return DatabaseSpaceResult("unmeasurable", "budget", None, None, None)
    required = multiple * unpacked
    try:
        size = database_size()
    except MeasurementFailed:
        return DatabaseSpaceResult("unmeasurable", "budget", unpacked, required, None)
    measured = max(0, max_database_bytes - size)
    outcome = "passed" if measured >= required else "insufficient"
    return DatabaseSpaceResult(outcome, "budget", unpacked, required, measured)


# -- D-260, D-262: the database disk gate (system_stats mode) ------------------


def database_space_system_stats(
    run_directory: Path,
    multiple: int,
    min_free_bytes: int,
    *,
    disk_free,
) -> DatabaseSpaceResult:
    """D-262: does the server's own mount hold this order?

    The same rule as local mode: ``max(multiple x the run folder's unpacked
    bytes, min_free_bytes)`` against the free space ``disk_free()`` reports,
    kind ``free``, equal passes. ``disk_free`` is injected and returns every
    nonzero-size row for the configured mount; with more than one the lowest
    is measured. Zero rows, a probe that raises ``MeasurementFailed`` and a
    run folder that cannot be read are ``unmeasurable``, never ``passed``
    (D-260, RESEARCH Pitfall 9). This function never touches a database.
    """

    try:
        unpacked = unpacked_bytes(run_directory)
    except OSError:
        return DatabaseSpaceResult("unmeasurable", "free", None, None, None)
    required = required_free_bytes(unpacked, multiple, min_free_bytes)
    try:
        values = tuple(disk_free())
    except MeasurementFailed:
        return DatabaseSpaceResult("unmeasurable", "free", unpacked, required, None)
    if not values:
        return DatabaseSpaceResult("unmeasurable", "free", unpacked, required, None)
    lowest = min(values)
    outcome = "passed" if lowest >= required else "insufficient"
    return DatabaseSpaceResult(outcome, "free", unpacked, required, lowest)
