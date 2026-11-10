"""Filesystem safety of ``ingest_zip_file`` (Phase 8, Plan 08-03).

Every test is offline. The inbox evidence is a hand-built
``InventoryResult`` returned by ``inventory_source`` (with a call counter
where a test asserts no scan was made), the clock is fixed or advancing,
and every file lives in a temporary directory. Nothing here reads the real
mailbox, writes into the repository's ``artifacts/``, ``runs/`` or
``reports/``, or touches a database.

The invariant every case asserts is D-134/D-137's: whatever existed under
``artifacts/`` before a run still exists afterwards with the same bytes,
either at its own path or inside one ``superseded-*`` directory, and the
operator's ``--file`` source is unchanged.
"""

from __future__ import annotations

import collections
import fnmatch
import hashlib
import os
import shutil
import subprocess
import tempfile
import unittest
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from vicmap_acquire import operator_zip
from vicmap_acquire.download import ArtifactWriteFailed, read_provenance_sidecar
from vicmap_acquire.evidence import ReasonCode
from vicmap_acquire.inventory import (
    InventoryResult,
    MessageRef,
    OrderInventory,
    OrderStatus,
)
from vicmap_acquire.operator_zip import (
    ZipIngested,
    ZipIntakePolicy,
    ZipRefused,
    ingest_zip_file,
)


REPO_ROOT = Path(__file__).resolve().parent.parent
FIXTURE_ARCHIVE = Path(__file__).resolve().parent / "fixtures" / "Order_TRACER1.zip"

ORDER_ID = "TRC001"
ZIP_NAME = f"Order_{ORDER_ID}.zip"
SIDECAR_NAME = f"Order_{ORDER_ID}.provenance.json"
SENDER = "noreply@datashare.maps.vic.gov.au"
CLOCK_START = datetime(2026, 11, 10, 0, 0, tzinfo=timezone.utc)
FIRST_ARCHIVE = "superseded-20261110T000000000000Z"
SECOND_ARCHIVE = "superseded-20261110T000001000000Z"
TEMP_PATTERN = ".vicmap-download-*.part"

# The shipped [download] max_bytes and [extraction] ceilings (vicmap.toml).
SHIPPED_CEILINGS = {
    "max_archive_bytes": 10737418240,
    "max_total_bytes": 10737418240,
    "max_member_bytes": 4294967296,
    "max_member_count": 4096,
    "max_compression_ratio": 200,
    "fingerprint_hex_chars": 16,
}

OLD_ZIP_BYTES = b"previously published zip bytes\n"
OLD_SIDECAR_BYTES = b'{"previously": "published sidecar"}\n'


def _clean_expired_result(order_id: str) -> InventoryResult:
    """One EXPIRED order with a trusted ready notification and nothing else."""

    message = MessageRef(
        graph_message_id=f"graph-id-{order_id}",
        received_datetime_utc=datetime(2026, 8, 19, 0, 5, tzinfo=timezone.utc),
        sender=SENDER,
    )
    order = OrderInventory(
        order_id=order_id,
        status=OrderStatus.EXPIRED,
        selected_message=message,
        link_expires_at=datetime(2026, 9, 3, 0, 5, tzinfo=timezone.utc),
        fallback_used=False,
        anomalies=(),
        notes=(),
        ready_count=1,
        confirmation_count=0,
        order_issue_count=0,
        evidence_message=message,
    )
    return InventoryResult(
        reference_time=CLOCK_START,
        expiry_margin=timedelta(hours=1),
        link_retention=timedelta(days=15),
        messages_scanned=1,
        orders=(order,),
        informational=(),
        allowlisted_unrecognised_subject=0,
    )


def _policy(root: Path, **overrides) -> ZipIntakePolicy:
    values = dict(SHIPPED_CEILINGS)
    values.update(overrides)
    return ZipIntakePolicy(artifacts_dir=Path(root) / "artifacts", **values)


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _snapshot(artifacts_dir: Path) -> dict[str, str]:
    """{relative path: sha256} for every file, excluding private temps."""

    snapshot: dict[str, str] = {}
    if not artifacts_dir.exists():
        return snapshot
    for path in sorted(artifacts_dir.rglob("*")):
        if path.is_symlink() or not path.is_file():
            continue
        if fnmatch.fnmatch(path.name, TEMP_PATTERN):
            continue
        snapshot[path.relative_to(artifacts_dir).as_posix()] = _sha256_bytes(
            path.read_bytes()
        )
    return snapshot


def _assert_nothing_lost(before: dict[str, str], after: dict[str, str]) -> None:
    """Every (basename, sha256) in ``before`` is still present in ``after``."""

    def multiset(snapshot):
        return collections.Counter(
            (relative.rsplit("/", 1)[-1], digest) for relative, digest in snapshot.items()
        )

    missing = multiset(before) - multiset(after)
    if missing:
        raise AssertionError(f"files lost from artifacts/: {sorted(missing)}")


def _advancing_clock(start: datetime):
    """A clock returning start, start + 1 s, start + 2 s, and so on."""

    calls = {"count": 0}

    def clock() -> datetime:
        value = start + timedelta(seconds=calls["count"])
        calls["count"] += 1
        return value

    return clock


def _fixed_clock(value: datetime = CLOCK_START):
    return lambda: value


def _check_ignore(relative_path: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", "check-ignore", "-q", "--", relative_path],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=10,
    )


class _IngestHarness(unittest.TestCase):
    """A temp root with ``artifacts/`` and a source directory beside it."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.policy = _policy(self.root)
        self.artifacts = self.policy.artifacts_dir
        self.artifacts.mkdir()
        self.source_dir = self.root / "operator"
        self.source_dir.mkdir()
        self.source = self.source_dir / ZIP_NAME
        self.source.write_bytes(FIXTURE_ARCHIVE.read_bytes())
        self.source_digest = _sha256_bytes(self.source.read_bytes())
        self.scans = 0

    def _inventory_source(self):
        self.scans += 1
        return _clean_expired_result(ORDER_ID)

    def _ingest(self, *, source=None, policy=None, clock=None, requested=ORDER_ID):
        return ingest_zip_file(
            self.source if source is None else source,
            requested_order_id=requested,
            inventory_source=self._inventory_source,
            policy=self.policy if policy is None else policy,
            clock=_fixed_clock() if clock is None else clock,
        )

    def _write_existing(self, *, zip_bytes=OLD_ZIP_BYTES, sidecar_bytes=OLD_SIDECAR_BYTES):
        if zip_bytes is not None:
            (self.artifacts / ZIP_NAME).write_bytes(zip_bytes)
        if sidecar_bytes is not None:
            (self.artifacts / SIDECAR_NAME).write_bytes(sidecar_bytes)

    def _superseded_dirs(self) -> list[str]:
        return sorted(
            entry.name
            for entry in self.artifacts.iterdir()
            if entry.name.startswith("superseded-")
        )

    def _temps(self) -> list[str]:
        return sorted(
            entry.name
            for entry in self.artifacts.iterdir()
            if fnmatch.fnmatch(entry.name, TEMP_PATTERN)
        )

    def _assert_source_kept(self):
        self.assertTrue(self.source.is_file(), "the --file source must still exist")
        self.assertEqual(self.source_digest, _sha256_bytes(self.source.read_bytes()))

    def _assert_refused(self, result, reason: ReasonCode):
        self.assertIsInstance(result, ZipRefused)
        self.assertIs(reason, result.reason)

    def _assert_complete_new_pair(self, result):
        self.assertIsInstance(result, ZipIngested)
        final = self.artifacts / ZIP_NAME
        self.assertEqual(self.source_digest, _sha256_bytes(final.read_bytes()))
        provenance = read_provenance_sidecar(final, order_id=ORDER_ID)
        self.assertEqual(self.source_digest, provenance.sha256)
        self.assertEqual(result.sha256, provenance.sha256)


class ArchiveExistingPairTest(_IngestHarness):
    """D-137: an existing zip and/or sidecar is archived, never overwritten."""

    def test_existing_pair_is_moved_into_one_superseded_directory(self):
        self._write_existing()
        before = _snapshot(self.artifacts)

        result = self._ingest()

        self.assertIsInstance(result, ZipIngested)
        self.assertTrue(result.archived_existing)
        self.assertIs(True, result.event()["archived_existing"])
        self.assertEqual([FIRST_ARCHIVE], self._superseded_dirs())
        archive = self.artifacts / FIRST_ARCHIVE
        self.assertEqual(
            sorted([ZIP_NAME, SIDECAR_NAME]), sorted(p.name for p in archive.iterdir())
        )
        self.assertEqual(OLD_ZIP_BYTES, (archive / ZIP_NAME).read_bytes())
        self.assertEqual(OLD_SIDECAR_BYTES, (archive / SIDECAR_NAME).read_bytes())
        self._assert_complete_new_pair(result)
        self.assertEqual([], self._temps())
        _assert_nothing_lost(before, _snapshot(self.artifacts))
        self._assert_source_kept()

    def test_zip_only_is_archived_and_new_pair_committed(self):
        self._write_existing(sidecar_bytes=None)
        before = _snapshot(self.artifacts)

        result = self._ingest()

        self.assertTrue(result.archived_existing)
        archive = self.artifacts / FIRST_ARCHIVE
        self.assertEqual([ZIP_NAME], sorted(p.name for p in archive.iterdir()))
        self.assertEqual(OLD_ZIP_BYTES, (archive / ZIP_NAME).read_bytes())
        self._assert_complete_new_pair(result)
        _assert_nothing_lost(before, _snapshot(self.artifacts))
        self._assert_source_kept()

    def test_sidecar_only_is_archived_and_new_pair_committed(self):
        self._write_existing(zip_bytes=None)
        before = _snapshot(self.artifacts)

        result = self._ingest()

        self.assertTrue(result.archived_existing)
        archive = self.artifacts / FIRST_ARCHIVE
        self.assertEqual([SIDECAR_NAME], sorted(p.name for p in archive.iterdir()))
        self.assertEqual(OLD_SIDECAR_BYTES, (archive / SIDECAR_NAME).read_bytes())
        self._assert_complete_new_pair(result)
        _assert_nothing_lost(before, _snapshot(self.artifacts))
        self._assert_source_kept()

    def test_no_existing_pair_creates_no_superseded_directory(self):
        result = self._ingest()

        self.assertIsInstance(result, ZipIngested)
        self.assertFalse(result.archived_existing)
        self.assertIs(False, result.event()["archived_existing"])
        self.assertEqual([], self._superseded_dirs())
        self._assert_complete_new_pair(result)
        self.assertEqual([], self._temps())
        self._assert_source_kept()

    def test_two_ingests_one_microsecond_apart_never_share_a_directory(self):
        # RESEARCH Pitfall 7: the microsecond format separates them.
        self._write_existing()
        first = datetime(2026, 11, 10, 0, 0, 0, 1, tzinfo=timezone.utc)
        second = datetime(2026, 11, 10, 0, 0, 0, 2, tzinfo=timezone.utc)
        before = _snapshot(self.artifacts)

        self.assertIsInstance(self._ingest(clock=_fixed_clock(first)), ZipIngested)
        self.assertIsInstance(self._ingest(clock=_fixed_clock(second)), ZipIngested)

        self.assertEqual(
            ["superseded-20261110T000000000001Z", "superseded-20261110T000000000002Z"],
            self._superseded_dirs(),
        )
        _assert_nothing_lost(before, _snapshot(self.artifacts))


class CommitPointCrashWindowTest(_IngestHarness):
    """RESEARCH Pattern 3: every injected failure leaves artifacts/ whole."""

    def _assert_whole(self, before):
        _assert_nothing_lost(before, _snapshot(self.artifacts))
        self._assert_source_kept()

    def test_d_pre_existing_superseded_name_refuses_and_touches_nothing(self):
        self._write_existing()
        (self.artifacts / FIRST_ARCHIVE).mkdir()
        before = _snapshot(self.artifacts)

        result = self._ingest()

        self._assert_refused(result, ReasonCode.ARTIFACT_WRITE_FAILED)
        self.assertEqual(OLD_ZIP_BYTES, (self.artifacts / ZIP_NAME).read_bytes())
        self.assertEqual(OLD_SIDECAR_BYTES, (self.artifacts / SIDECAR_NAME).read_bytes())
        self.assertEqual([], list((self.artifacts / FIRST_ARCHIVE).iterdir()))
        self.assertEqual([], self._temps())
        self.assertEqual(before, _snapshot(self.artifacts))
        self._assert_whole(before)

    def test_d_occupied_superseded_name_is_never_renamed_over(self):
        # os.rename onto an existing name silently replaces it on POSIX.
        self._write_existing()
        occupied = self.artifacts / FIRST_ARCHIVE
        occupied.mkdir()
        (occupied / ZIP_NAME).write_bytes(b"an earlier archived zip\n")
        (occupied / SIDECAR_NAME).write_bytes(b'{"earlier": "archived sidecar"}\n')
        before = _snapshot(self.artifacts)

        result = self._ingest()

        self._assert_refused(result, ReasonCode.ARTIFACT_WRITE_FAILED)
        self.assertEqual(before, _snapshot(self.artifacts))
        self.assertEqual([], self._temps())
        self._assert_whole(before)

    def test_e_sidecar_rename_fails_after_zip_moved_then_rerun_completes(self):
        self._write_existing()
        before = _snapshot(self.artifacts)
        real_rename = os.rename
        calls = {"count": 0}

        def second_rename_fails(source, destination, *args, **kwargs):
            calls["count"] += 1
            if calls["count"] == 2:
                raise OSError("injected sidecar rename failure")
            return real_rename(source, destination, *args, **kwargs)

        clock = _advancing_clock(CLOCK_START)
        with mock.patch(
            "vicmap_acquire.operator_zip.os.rename", side_effect=second_rename_fails
        ):
            result = self._ingest(clock=clock)

        self._assert_refused(result, ReasonCode.ARTIFACT_WRITE_FAILED)
        self.assertEqual(2, calls["count"])
        archive = self.artifacts / FIRST_ARCHIVE
        self.assertEqual([ZIP_NAME], sorted(p.name for p in archive.iterdir()))
        self.assertEqual(OLD_ZIP_BYTES, (archive / ZIP_NAME).read_bytes())
        self.assertFalse(os.path.lexists(self.artifacts / ZIP_NAME))
        self.assertEqual(OLD_SIDECAR_BYTES, (self.artifacts / SIDECAR_NAME).read_bytes())
        self.assertEqual([], self._temps())
        self._assert_whole(before)

        rerun = self._ingest(clock=clock)

        self.assertIsInstance(rerun, ZipIngested)
        self.assertTrue(rerun.archived_existing)
        second = self.artifacts / SECOND_ARCHIVE
        self.assertEqual([SIDECAR_NAME], sorted(p.name for p in second.iterdir()))
        self.assertEqual(OLD_SIDECAR_BYTES, (second / SIDECAR_NAME).read_bytes())
        self._assert_complete_new_pair(rerun)
        self.assertEqual([], self._temps())
        self._assert_whole(before)

    def test_f_link_file_exists_fails_closed_with_pair_archived(self):
        self._write_existing()
        before = _snapshot(self.artifacts)

        with mock.patch(
            "vicmap_acquire.operator_zip.os.link",
            side_effect=FileExistsError("injected link collision"),
        ):
            result = self._ingest()

        self._assert_refused(result, ReasonCode.ARTIFACT_WRITE_FAILED)
        archive = self.artifacts / FIRST_ARCHIVE
        self.assertEqual(
            sorted([ZIP_NAME, SIDECAR_NAME]), sorted(p.name for p in archive.iterdir())
        )
        self.assertFalse(os.path.lexists(self.artifacts / ZIP_NAME))
        self.assertFalse(os.path.lexists(self.artifacts / SIDECAR_NAME))
        self.assertEqual([], self._temps())
        self._assert_whole(before)

        rerun = self._ingest(clock=_fixed_clock(CLOCK_START + timedelta(seconds=1)))

        self.assertIsInstance(rerun, ZipIngested)
        self.assertFalse(rerun.archived_existing)
        self._assert_complete_new_pair(rerun)
        self._assert_whole(before)

    def test_g_sidecar_write_fails_then_rerun_archives_orphan_zip(self):
        self._write_existing()
        before = _snapshot(self.artifacts)
        clock = _advancing_clock(CLOCK_START)

        with mock.patch(
            "vicmap_acquire.operator_zip.write_provenance_sidecar",
            side_effect=ArtifactWriteFailed(),
        ):
            result = self._ingest(clock=clock)

        self._assert_refused(result, ReasonCode.ARTIFACT_WRITE_FAILED)
        self.assertEqual(
            self.source_digest, _sha256_bytes((self.artifacts / ZIP_NAME).read_bytes())
        )
        self.assertFalse(os.path.lexists(self.artifacts / SIDECAR_NAME))
        self.assertEqual([], self._temps())
        self._assert_whole(before)
        orphan = _snapshot(self.artifacts)

        rerun = self._ingest(clock=clock)

        self.assertIsInstance(rerun, ZipIngested)
        self.assertTrue(rerun.archived_existing)
        second = self.artifacts / SECOND_ARCHIVE
        self.assertEqual([ZIP_NAME], sorted(p.name for p in second.iterdir()))
        self.assertEqual(
            self.source_digest, _sha256_bytes((second / ZIP_NAME).read_bytes())
        )
        self._assert_complete_new_pair(rerun)
        _assert_nothing_lost(orphan, _snapshot(self.artifacts))
        self._assert_whole(before)

    def test_h_temp_cleanup_failure_after_link_still_ingests(self):
        self._write_existing()
        before = _snapshot(self.artifacts)
        real_unlink = os.unlink

        def refuse_temp_unlink(path, *args, **kwargs):
            if ".vicmap-download-" in os.fspath(path):
                raise OSError("injected temp cleanup failure")
            return real_unlink(path, *args, **kwargs)

        with mock.patch(
            "vicmap_acquire.operator_zip.os.unlink", side_effect=refuse_temp_unlink
        ):
            result = self._ingest()

        self.assertIsInstance(result, ZipIngested)
        self._assert_complete_new_pair(result)
        leftovers = self._temps()
        self.assertTrue(leftovers, "the injected failure must leave a temp behind")
        for name in leftovers:
            self.assertTrue(fnmatch.fnmatch(name, TEMP_PATTERN))
            probe = f"nested-probe-{uuid.uuid4().hex}/artifacts/{name}"
            self.assertEqual(
                0, _check_ignore(probe).returncode, "a leftover temp must be git-ignored"
            )
        self._assert_whole(before)


if __name__ == "__main__":
    unittest.main()
