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
  (D-165, D-166).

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

from vicmap_acquire import extraction, manifest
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
