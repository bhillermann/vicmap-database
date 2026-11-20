"""Filesystem safety of ``ingest_zip_file`` and ``process_drop_folder`` (Phase 8).

Every test is offline. The inbox evidence is a hand-built
``InventoryResult`` returned by ``inventory_source`` (with a call counter
where a test asserts no scan was made), the clock is fixed or advancing,
and every file lives in a temporary directory. Nothing here reads the real
mailbox, writes into the repository's ``artifacts/``, ``runs/`` or
``reports/``, or touches a database.

The invariant every case asserts is D-134/D-137's: whatever existed under
``artifacts/`` before a run still exists afterwards with the same bytes,
either at its own path or inside one ``superseded-*`` directory, and the
operator's ``--file`` source is unchanged. For the drop folder (Plan 08-04,
D-136) a dropped file is deleted only after its artifact and sidecar are
committed, and only while it is still the very file that was copied.
"""

from __future__ import annotations

import collections
import dataclasses
import errno
import fnmatch
import hashlib
import inspect
import os
import stat
import subprocess
import tempfile
import threading
import unittest
import uuid
import zipfile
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

    def _failing_archive_renames(self, *, failing_calls):
        """Fail the listed ``os.rename`` calls (1 = archive zip, 2 = archive sidecar)."""

        real_rename = os.rename
        calls = {"count": 0}

        def rename(source, destination, *args, **kwargs):
            calls["count"] += 1
            if calls["count"] in failing_calls:
                raise OSError("injected archive rename failure")
            return real_rename(source, destination, *args, **kwargs)

        return mock.patch("vicmap_acquire.operator_zip.os.rename", side_effect=rename)

    def test_e_sidecar_rename_fails_after_zip_moved_restores_the_zip_then_rerun_completes(self):
        # WR-01: a partial archive must not strip the live artifact.
        self._write_existing()
        before = _snapshot(self.artifacts)

        with self._failing_archive_renames(failing_calls={2}):
            result = self._ingest(clock=_fixed_clock(CLOCK_START))

        self._assert_refused(result, ReasonCode.ARTIFACT_WRITE_FAILED)
        self.assertEqual(OLD_ZIP_BYTES, (self.artifacts / ZIP_NAME).read_bytes())
        self.assertEqual(OLD_SIDECAR_BYTES, (self.artifacts / SIDECAR_NAME).read_bytes())
        self.assertEqual([], self._superseded_dirs())
        self.assertEqual([], self._temps())
        self.assertEqual(before, _snapshot(self.artifacts))
        self._assert_whole(before)

        rerun = self._ingest(clock=_fixed_clock(CLOCK_START + timedelta(seconds=1)))

        self.assertIsInstance(rerun, ZipIngested)
        self.assertTrue(rerun.archived_existing)
        self.assertEqual([SECOND_ARCHIVE], self._superseded_dirs())
        second = self.artifacts / SECOND_ARCHIVE
        self.assertEqual(OLD_ZIP_BYTES, (second / ZIP_NAME).read_bytes())
        self.assertEqual(OLD_SIDECAR_BYTES, (second / SIDECAR_NAME).read_bytes())
        self._assert_complete_new_pair(rerun)
        self.assertEqual([], self._temps())
        self._assert_whole(before)

    def test_e_zip_rename_fails_leaves_the_pair_and_no_empty_directory(self):
        self._write_existing()
        before = _snapshot(self.artifacts)

        with self._failing_archive_renames(failing_calls={1}):
            result = self._ingest(clock=_fixed_clock(CLOCK_START))

        self._assert_refused(result, ReasonCode.ARTIFACT_WRITE_FAILED)
        self.assertEqual(OLD_ZIP_BYTES, (self.artifacts / ZIP_NAME).read_bytes())
        self.assertEqual(OLD_SIDECAR_BYTES, (self.artifacts / SIDECAR_NAME).read_bytes())
        self.assertEqual([], self._superseded_dirs())
        self.assertEqual(before, _snapshot(self.artifacts))
        self._assert_whole(before)

    def test_e_a_failed_restore_after_a_partial_archive_loses_nothing_and_a_rerun_completes(self):
        # The restore is best effort: when it cannot move the zip back the
        # zip stays archived, the directory is kept, and a rerun still works.
        self._write_existing()
        before = _snapshot(self.artifacts)

        with self._failing_archive_renames(failing_calls={2, 3}):
            result = self._ingest(clock=_fixed_clock(CLOCK_START))

        self._assert_refused(result, ReasonCode.ARTIFACT_WRITE_FAILED)
        archive = self.artifacts / FIRST_ARCHIVE
        self.assertEqual([ZIP_NAME], sorted(p.name for p in archive.iterdir()))
        self.assertEqual(OLD_ZIP_BYTES, (archive / ZIP_NAME).read_bytes())
        self.assertFalse(os.path.lexists(self.artifacts / ZIP_NAME))
        self.assertEqual(OLD_SIDECAR_BYTES, (self.artifacts / SIDECAR_NAME).read_bytes())
        self.assertEqual([], self._temps())
        self._assert_whole(before)

        rerun = self._ingest(clock=_fixed_clock(CLOCK_START + timedelta(seconds=1)))

        self.assertIsInstance(rerun, ZipIngested)
        self.assertTrue(rerun.archived_existing)
        second = self.artifacts / SECOND_ARCHIVE
        self.assertEqual([SIDECAR_NAME], sorted(p.name for p in second.iterdir()))
        self._assert_complete_new_pair(rerun)
        self._assert_whole(before)

    def test_e_the_restore_never_pulls_a_file_out_of_a_directory_it_did_not_create(self):
        # The superseded name is taken by an earlier archive that holds a
        # sidecar. The mkdir fails, nothing is moved, and that older sidecar
        # must stay where it is rather than become the live sidecar.
        self._write_existing(sidecar_bytes=None)
        occupied = self.artifacts / FIRST_ARCHIVE
        occupied.mkdir()
        older_sidecar = b'{"earlier": "archived sidecar"}\n'
        (occupied / SIDECAR_NAME).write_bytes(older_sidecar)
        before = _snapshot(self.artifacts)

        result = self._ingest(clock=_fixed_clock(CLOCK_START))

        self._assert_refused(result, ReasonCode.ARTIFACT_WRITE_FAILED)
        self.assertEqual(OLD_ZIP_BYTES, (self.artifacts / ZIP_NAME).read_bytes())
        self.assertFalse(os.path.lexists(self.artifacts / SIDECAR_NAME))
        self.assertEqual(older_sidecar, (occupied / SIDECAR_NAME).read_bytes())
        self.assertEqual(before, _snapshot(self.artifacts))
        self._assert_whole(before)

    def test_f_link_file_exists_fails_closed_and_restores_the_archived_pair(self):
        # WR-02: a failed publish must not leave the order without its artifact.
        self._write_existing()
        before = _snapshot(self.artifacts)

        with mock.patch(
            "vicmap_acquire.operator_zip.os.link",
            side_effect=FileExistsError("injected link collision"),
        ):
            result = self._ingest()

        self._assert_refused(result, ReasonCode.ARTIFACT_WRITE_FAILED)
        self.assertEqual(OLD_ZIP_BYTES, (self.artifacts / ZIP_NAME).read_bytes())
        self.assertEqual(OLD_SIDECAR_BYTES, (self.artifacts / SIDECAR_NAME).read_bytes())
        self.assertEqual([], self._superseded_dirs())
        self.assertEqual([], self._temps())
        self.assertEqual(before, _snapshot(self.artifacts))
        self._assert_whole(before)

        rerun = self._ingest(clock=_fixed_clock(CLOCK_START + timedelta(seconds=1)))

        self.assertIsInstance(rerun, ZipIngested)
        self.assertTrue(rerun.archived_existing)
        self.assertEqual([SECOND_ARCHIVE], self._superseded_dirs())
        second = self.artifacts / SECOND_ARCHIVE
        self.assertEqual(OLD_ZIP_BYTES, (second / ZIP_NAME).read_bytes())
        self.assertEqual(OLD_SIDECAR_BYTES, (second / SIDECAR_NAME).read_bytes())
        self._assert_complete_new_pair(rerun)
        self._assert_whole(before)

    def test_f_link_failure_with_a_zip_only_pair_restores_just_the_zip(self):
        self._write_existing(sidecar_bytes=None)
        before = _snapshot(self.artifacts)

        with mock.patch(
            "vicmap_acquire.operator_zip.os.link", side_effect=OSError("no hard links")
        ):
            result = self._ingest()

        self._assert_refused(result, ReasonCode.ARTIFACT_WRITE_FAILED)
        self.assertEqual(before, _snapshot(self.artifacts))
        self.assertFalse(os.path.lexists(self.artifacts / SIDECAR_NAME))
        self.assertEqual([], self._superseded_dirs())
        self._assert_whole(before)

    def test_f_link_failure_without_an_existing_pair_creates_no_directory(self):
        with mock.patch(
            "vicmap_acquire.operator_zip.os.link", side_effect=OSError("no hard links")
        ):
            result = self._ingest()

        self._assert_refused(result, ReasonCode.ARTIFACT_WRITE_FAILED)
        self.assertEqual([], self._superseded_dirs())
        self.assertEqual({}, _snapshot(self.artifacts))
        self.assertEqual([], self._temps())

    def _failing_restore(self, *, failing_calls):
        """Archive renames (calls 1 and 2) succeed; the listed later calls fail."""

        real_rename = os.rename
        calls = {"count": 0}

        def rename(source, destination, *args, **kwargs):
            calls["count"] += 1
            if calls["count"] in failing_calls:
                raise OSError("injected restore failure")
            return real_rename(source, destination, *args, **kwargs)

        return mock.patch("vicmap_acquire.operator_zip.os.rename", side_effect=rename)

    def test_f_a_failed_restore_still_fails_closed_and_loses_nothing(self):
        self._write_existing()
        before = _snapshot(self.artifacts)

        with mock.patch(
            "vicmap_acquire.operator_zip.os.link",
            side_effect=FileExistsError("injected link collision"),
        ), self._failing_restore(failing_calls={3, 4}):
            result = self._ingest()

        self._assert_refused(result, ReasonCode.ARTIFACT_WRITE_FAILED)
        self.assertEqual([FIRST_ARCHIVE], self._superseded_dirs())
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

    def test_f_a_partly_failed_restore_keeps_the_directory_that_still_holds_a_file(self):
        self._write_existing()
        before = _snapshot(self.artifacts)

        with mock.patch(
            "vicmap_acquire.operator_zip.os.link",
            side_effect=FileExistsError("injected link collision"),
        ), self._failing_restore(failing_calls={4}):
            result = self._ingest()

        self._assert_refused(result, ReasonCode.ARTIFACT_WRITE_FAILED)
        self.assertEqual(OLD_ZIP_BYTES, (self.artifacts / ZIP_NAME).read_bytes())
        self.assertFalse(os.path.lexists(self.artifacts / SIDECAR_NAME))
        archive = self.artifacts / FIRST_ARCHIVE
        self.assertEqual([SIDECAR_NAME], sorted(p.name for p in archive.iterdir()))
        self.assertEqual(OLD_SIDECAR_BYTES, (archive / SIDECAR_NAME).read_bytes())
        self._assert_whole(before)

    def test_f_the_restore_never_renames_over_a_name_that_is_occupied_again(self):
        self._write_existing()
        before = _snapshot(self.artifacts)
        occupant = b"another writer published this name\n"
        final_path = self.artifacts / ZIP_NAME

        def occupy_then_collide(*_args, **_kwargs):
            final_path.write_bytes(occupant)
            raise FileExistsError("injected link collision")

        with mock.patch(
            "vicmap_acquire.operator_zip.os.link", side_effect=occupy_then_collide
        ):
            result = self._ingest()

        self._assert_refused(result, ReasonCode.ARTIFACT_WRITE_FAILED)
        self.assertEqual(occupant, final_path.read_bytes())
        archive = self.artifacts / FIRST_ARCHIVE
        self.assertEqual(OLD_ZIP_BYTES, (archive / ZIP_NAME).read_bytes())
        self.assertEqual(OLD_SIDECAR_BYTES, (self.artifacts / SIDECAR_NAME).read_bytes())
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


def _write_zip(path: Path, members, *, compression=zipfile.ZIP_DEFLATED) -> Path:
    """Write a zip holding ``members`` [(name, bytes)] and return its path."""

    with zipfile.ZipFile(path, "w", compression=compression) as archive:
        for name, data in members:
            archive.writestr(name, data)
    return path


def _zip_info(name: str, *, file_size: int, compress_size: int) -> zipfile.ZipInfo:
    info = zipfile.ZipInfo(name)
    info.file_size = file_size
    info.compress_size = compress_size
    return info


KIB = 1024
MIB = 1024 * 1024


class _RefusalBeforeScanMixin:
    """Assertions shared by every refusal that must cost no inbox scan."""

    def _assert_refused_before_scan(self, result, reason, before):
        self._assert_refused(result, reason)
        self.assertEqual(0, self.scans, "a local refusal must not scan the inbox")
        self.assertEqual(before, _snapshot(self.artifacts))
        self.assertEqual([], self._temps())
        self.assertEqual([], self._superseded_dirs())


class SourceChecksTest(_RefusalBeforeScanMixin, _IngestHarness):
    """D-142: only a regular file outside artifacts/ is ever opened."""

    def setUp(self):
        super().setUp()
        self._write_existing()
        self.before = _snapshot(self.artifacts)
        self.source.unlink()
        self.elsewhere = self.root / "elsewhere"
        self.elsewhere.mkdir()
        self.target = self.elsewhere / ZIP_NAME
        self.target.write_bytes(FIXTURE_ARCHIVE.read_bytes())

    def _ingest_spying_open(self, source):
        """Ingest ``source``, returning the result and os.open calls on it."""

        real_open = os.open
        opened = []

        def spy(path, flags, *args, **kwargs):
            if os.fspath(path) == os.fspath(source):
                opened.append(flags)
            return real_open(path, flags, *args, **kwargs)

        with mock.patch("vicmap_acquire.operator_zip.os.open", side_effect=spy):
            result = self._ingest(source=source)
        return result, opened

    def test_symlink_is_refused_and_its_target_untouched(self):
        self.source.symlink_to(self.target)
        target_digest = _sha256_bytes(self.target.read_bytes())

        result, opened = self._ingest_spying_open(self.source)

        self._assert_refused_before_scan(result, ReasonCode.ZIP_SOURCE_INVALID, self.before)
        self.assertEqual([], opened, "a symlink must be refused before it is opened")
        self.assertEqual(target_digest, _sha256_bytes(self.target.read_bytes()))
        self.assertTrue(self.source.is_symlink())

    def test_directory_is_refused(self):
        self.source.mkdir()

        result, opened = self._ingest_spying_open(self.source)

        self._assert_refused_before_scan(result, ReasonCode.ZIP_SOURCE_INVALID, self.before)
        self.assertEqual([], opened)

    def test_fifo_is_refused_without_blocking(self):
        os.mkfifo(self.source)
        outcome = {}

        def run():
            outcome["result"], outcome["opened"] = self._ingest_spying_open(self.source)

        worker = threading.Thread(target=run, daemon=True)
        worker.start()
        worker.join(timeout=10)
        if worker.is_alive():
            # Release a reader blocked in open() so the suite cannot hang.
            releaser = os.open(self.source, os.O_WRONLY | os.O_NONBLOCK)
            os.close(releaser)
            worker.join(timeout=10)
            self.fail("ingesting a FIFO blocked")

        self._assert_refused_before_scan(
            outcome["result"], ReasonCode.ZIP_SOURCE_INVALID, self.before
        )
        self.assertEqual([], outcome["opened"], "a FIFO must never be opened")

    def test_missing_path_is_refused(self):
        result, opened = self._ingest_spying_open(self.source)

        self._assert_refused_before_scan(result, ReasonCode.ZIP_SOURCE_INVALID, self.before)
        self.assertEqual([], opened)

    @unittest.skipIf(os.geteuid() == 0, "root reads a mode 0o000 file")
    def test_unreadable_file_is_refused(self):
        self.source.write_bytes(FIXTURE_ARCHIVE.read_bytes())
        self.source.chmod(0o000)
        self.addCleanup(self.source.chmod, 0o600)

        result = self._ingest()

        self._assert_refused_before_scan(result, ReasonCode.ZIP_SOURCE_INVALID, self.before)

    def test_source_is_opened_without_following_or_blocking(self):
        self.source.write_bytes(FIXTURE_ARCHIVE.read_bytes())

        result, opened = self._ingest_spying_open(self.source)

        self.assertIsInstance(result, ZipIngested)
        self.assertEqual(1, len(opened))
        self.assertEqual(os.O_NOFOLLOW, opened[0] & os.O_NOFOLLOW)
        self.assertEqual(os.O_NONBLOCK, opened[0] & os.O_NONBLOCK)
        self.assertEqual(0, opened[0] & (os.O_WRONLY | os.O_RDWR))

    def _make_existing_a_real_zip(self):
        (self.artifacts / ZIP_NAME).write_bytes(FIXTURE_ARCHIVE.read_bytes())
        return _snapshot(self.artifacts)

    def test_existing_artifact_as_source_is_refused(self):
        before = self._make_existing_a_real_zip()

        result = self._ingest(source=self.artifacts / ZIP_NAME)

        self._assert_refused_before_scan(result, ReasonCode.ZIP_SOURCE_INVALID, before)

    def test_source_under_a_superseded_directory_is_refused(self):
        inner = self.artifacts / "superseded-x"
        inner.mkdir()
        (inner / ZIP_NAME).write_bytes(FIXTURE_ARCHIVE.read_bytes())
        before = _snapshot(self.artifacts)

        result = self._ingest(source=inner / ZIP_NAME)

        self._assert_refused(result, ReasonCode.ZIP_SOURCE_INVALID)
        self.assertEqual(0, self.scans)
        self.assertEqual(before, _snapshot(self.artifacts))
        self.assertEqual([], self._temps())
        self.assertEqual(["superseded-x"], self._superseded_dirs())

    def test_symlinked_parent_resolving_into_artifacts_is_refused(self):
        before = self._make_existing_a_real_zip()
        alias = self.root / "alias"
        alias.symlink_to(self.artifacts, target_is_directory=True)

        result = self._ingest(source=alias / ZIP_NAME)

        self._assert_refused_before_scan(result, ReasonCode.ZIP_SOURCE_INVALID, before)


class CeilingsPreflightTest(_RefusalBeforeScanMixin, _IngestHarness):
    """D-151: not-a-zip and over-ceiling sources are refused before a scan."""

    def setUp(self):
        super().setUp()
        self.before = _snapshot(self.artifacts)

    def _refused(self, reason, **policy_overrides):
        policy = _policy(self.root, **policy_overrides)
        self._assert_refused_before_scan(
            self._ingest(policy=policy), reason, self.before
        )

    def _accepted(self, **policy_overrides):
        policy = _policy(self.root, **policy_overrides)
        result = self._ingest(policy=policy)
        self.assertIsInstance(result, ZipIngested)
        self.assertEqual(1, self.scans)
        return result

    def _source_from(self, members, *, compression=zipfile.ZIP_DEFLATED):
        self.source.unlink()
        _write_zip(self.source, members, compression=compression)
        self.source_digest = _sha256_bytes(self.source.read_bytes())

    def test_text_bytes_are_not_a_zip(self):
        self.source.write_bytes(b"this is a plain text file, not an archive\n")
        self._refused(ReasonCode.ZIP_NOT_A_ZIP)

    def test_truncated_zip_is_not_a_zip(self):
        data = FIXTURE_ARCHIVE.read_bytes()
        self.source.write_bytes(data[: len(data) // 2])
        self._refused(ReasonCode.ZIP_NOT_A_ZIP)

    def test_empty_file_is_not_a_zip(self):
        self.source.write_bytes(b"")
        self._refused(ReasonCode.ZIP_NOT_A_ZIP)

    def test_archive_bytes_ceiling_is_inclusive(self):
        size = self.source.stat().st_size
        self._refused(ReasonCode.ZIP_EXCEEDS_CEILINGS, max_archive_bytes=size - 1)
        result = self._accepted(max_archive_bytes=size)
        self.assertEqual(size, result.byte_count)

    def test_member_count_ceiling_is_inclusive(self):
        self._source_from([(f"m{index}.txt", b"member\n") for index in range(3)])
        self._refused(ReasonCode.ZIP_EXCEEDS_CEILINGS, max_member_count=2)
        self._accepted(max_member_count=3)

    def test_oversized_member_is_refused_and_exact_member_accepted(self):
        self._source_from([("zero.bin", bytes(MIB))], compression=zipfile.ZIP_STORED)
        self._refused(ReasonCode.ZIP_EXCEEDS_CEILINGS, max_member_bytes=512 * KIB)
        self._accepted(max_member_bytes=MIB, max_total_bytes=MIB)

    def test_oversized_declared_total_is_refused_and_exact_total_accepted(self):
        self._source_from(
            [("a.bin", bytes(300 * KIB)), ("b.bin", bytes(300 * KIB))],
            compression=zipfile.ZIP_STORED,
        )
        self._refused(
            ReasonCode.ZIP_EXCEEDS_CEILINGS,
            max_total_bytes=512 * KIB,
            max_member_bytes=512 * KIB,
        )
        self._accepted(max_total_bytes=600 * KIB, max_member_bytes=300 * KIB)

    def test_over_ratio_member_is_refused(self):
        self._source_from([("zero.bin", bytes(MIB))])
        self._refused(ReasonCode.ZIP_EXCEEDS_CEILINGS, max_compression_ratio=200)
        self._accepted(max_compression_ratio=100000)

    def test_pure_ceiling_edges(self):
        policy = _policy(
            self.root,
            max_archive_bytes=1000,
            max_total_bytes=600,
            max_member_bytes=300,
            max_member_count=2,
            max_compression_ratio=10,
        )
        violation = operator_zip.zip_ceiling_violation
        self.assertTrue(
            violation(
                [_zip_info("a", file_size=1, compress_size=0)],
                archive_bytes=1,
                policy=policy,
            )
        )
        self.assertFalse(
            violation(
                [_zip_info("a", file_size=0, compress_size=0)],
                archive_bytes=1,
                policy=policy,
            )
        )
        at_ceiling = [
            _zip_info("a", file_size=300, compress_size=30),
            _zip_info("b", file_size=300, compress_size=30),
        ]
        self.assertFalse(violation(at_ceiling, archive_bytes=1000, policy=policy))
        self.assertTrue(violation(at_ceiling, archive_bytes=1001, policy=policy))
        self.assertTrue(
            violation(at_ceiling + [_zip_info("c", file_size=0, compress_size=0)],
                      archive_bytes=1000, policy=policy)
        )
        self.assertTrue(
            violation(
                [_zip_info("a", file_size=301, compress_size=301)],
                archive_bytes=1000,
                policy=policy,
            )
        )
        self.assertTrue(
            violation(
                [_zip_info("a", file_size=300, compress_size=29)],
                archive_bytes=1000,
                policy=policy,
            )
        )


class _FailingReader:
    """Returns one short read, then raises OSError (a mid-copy read fault)."""

    def __init__(self, inner):
        self._inner = inner
        self._reads = 0

    def read(self, size=-1):
        self._reads += 1
        if self._reads == 1:
            return self._inner.read(min(size, 100))
        raise OSError(errno.EIO, "injected source read failure")


class _FullDisk:
    """A temp file object whose write raises ENOSPC."""

    def __init__(self, inner):
        self._inner = inner

    def write(self, data):
        raise OSError(errno.ENOSPC, "injected no space left on device")

    def flush(self):
        self._inner.flush()

    def fileno(self):
        return self._inner.fileno()


class CopyStabilityTest(_IngestHarness):
    """Pitfall 6 and M4: only a stable, verified, re-checked copy commits."""

    def setUp(self):
        super().setUp()
        self._write_existing()
        self.before = _snapshot(self.artifacts)
        self.real_copy = operator_zip._copy_and_hash

    def _assert_nothing_committed(self, result, reason):
        self._assert_refused(result, reason)
        self.assertEqual(1, self.scans)
        self.assertEqual(self.before, _snapshot(self.artifacts))
        self.assertEqual(OLD_ZIP_BYTES, (self.artifacts / ZIP_NAME).read_bytes())
        self.assertEqual(OLD_SIDECAR_BYTES, (self.artifacts / SIDECAR_NAME).read_bytes())
        self.assertEqual([], self._temps())
        self.assertEqual([], self._superseded_dirs())
        _assert_nothing_lost(self.before, _snapshot(self.artifacts))
        self.assertTrue(self.source.is_file(), "the --file source must be kept")

    def _with_copy(self, wrapper):
        return mock.patch(
            "vicmap_acquire.operator_zip._copy_and_hash", side_effect=wrapper
        )

    def test_source_growing_during_copy_is_a_copy_mismatch(self):
        def copy_then_append(source_file, temp_file):
            copied = self.real_copy(source_file, temp_file)
            with open(self.source, "ab") as stream:
                stream.write(b"appended while copying")
            return copied

        with self._with_copy(copy_then_append):
            result = self._ingest()

        self._assert_nothing_committed(result, ReasonCode.ZIP_COPY_MISMATCH)

    def test_source_replaced_during_copy_is_a_copy_mismatch(self):
        replacement = self.source_dir / "replacement.zip"
        replacement.write_bytes(FIXTURE_ARCHIVE.read_bytes())

        def copy_then_replace(source_file, temp_file):
            copied = self.real_copy(source_file, temp_file)
            os.replace(replacement, self.source)
            return copied

        with self._with_copy(copy_then_replace):
            result = self._ingest()

        self._assert_nothing_committed(result, ReasonCode.ZIP_COPY_MISMATCH)

    def test_rehash_disagreeing_with_in_flight_digest_is_a_copy_mismatch(self):
        with mock.patch(
            "vicmap_acquire.operator_zip._sha256_of_path", return_value="0" * 64
        ):
            result = self._ingest()

        self._assert_nothing_committed(result, ReasonCode.ZIP_COPY_MISMATCH)
        self._assert_source_kept()

    def test_copy_failing_the_ceiling_recheck_is_refused(self):
        real_violation = operator_zip.zip_ceiling_violation
        verdicts = iter([False, True])
        seen = []

        def source_passes_copy_fails(infolist, *, archive_bytes, policy):
            real_violation(infolist, archive_bytes=archive_bytes, policy=policy)
            seen.append(archive_bytes)
            return next(verdicts)

        with mock.patch(
            "vicmap_acquire.operator_zip.zip_ceiling_violation",
            side_effect=source_passes_copy_fails,
        ):
            result = self._ingest()

        self._assert_nothing_committed(result, ReasonCode.ZIP_EXCEEDS_CEILINGS)
        self.assertEqual(2, len(seen), "the copy must be re-checked")
        self.assertEqual(self.source.stat().st_size, seen[1])
        self._assert_source_kept()

    def test_every_link_is_from_a_temp_inside_artifacts_never_the_source(self):
        real_link = os.link
        links = []

        def spy(source, destination, *args, **kwargs):
            links.append((Path(source), Path(destination)))
            return real_link(source, destination, *args, **kwargs)

        with mock.patch("vicmap_acquire.operator_zip.os.link", side_effect=spy):
            result = self._ingest()

        self.assertIsInstance(result, ZipIngested)
        self._assert_complete_new_pair(result)
        self.assertGreaterEqual(len(links), 1)
        artifacts = self.artifacts.resolve()
        for linked_from, linked_to in links:
            self.assertEqual(artifacts, linked_from.resolve().parent)
            self.assertTrue(fnmatch.fnmatch(linked_from.name, TEMP_PATTERN))
            self.assertNotEqual(self.source.resolve(), linked_from.resolve())
            self.assertEqual(artifacts, linked_to.parent.resolve())
        self._assert_source_kept()

    def test_source_read_failure_mid_copy_is_source_invalid(self):
        def failing_read(source_file, temp_file):
            return self.real_copy(_FailingReader(source_file), temp_file)

        with self._with_copy(failing_read):
            result = self._ingest()

        self._assert_nothing_committed(result, ReasonCode.ZIP_SOURCE_INVALID)
        self._assert_source_kept()

    def test_temp_write_failure_is_artifact_write_failed(self):
        def full_disk(source_file, temp_file):
            return self.real_copy(source_file, _FullDisk(temp_file))

        with self._with_copy(full_disk):
            result = self._ingest()

        self._assert_nothing_committed(result, ReasonCode.ARTIFACT_WRITE_FAILED)
        self._assert_source_kept()


# --- Plan 08-04: the drop folder ---------------------------------------------


def _merged_result(*order_ids: str) -> InventoryResult:
    """One clean EXPIRED row per order ID, in a single scan result."""

    results = [_clean_expired_result(order_id) for order_id in order_ids]
    orders = tuple(row for result in results for row in result.orders)
    return dataclasses.replace(results[0], orders=orders, messages_scanned=len(orders))


class _DropHarness(unittest.TestCase):
    """A temp root holding ``artifacts/`` and a sibling drop folder."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.policy = _policy(self.root)
        self.artifacts = self.policy.artifacts_dir
        self.artifacts.mkdir()
        self.drop_dir = self.root / "drop"
        self.drop_dir.mkdir()
        self.fixture_digest = _sha256_bytes(FIXTURE_ARCHIVE.read_bytes())
        self.scans = 0
        self.inventory = _clean_expired_result(ORDER_ID)

    def _inventory_source(self):
        self.scans += 1
        return self.inventory

    def _drop(self, name: str, data: bytes | None = None) -> Path:
        path = self.drop_dir / name
        path.write_bytes(FIXTURE_ARCHIVE.read_bytes() if data is None else data)
        return path

    def _process(self, drop_dir=None, *, inventory_source=None, clock=None):
        return operator_zip.process_drop_folder(
            self.drop_dir if drop_dir is None else drop_dir,
            inventory_source=(
                self._inventory_source if inventory_source is None else inventory_source
            ),
            policy=self.policy,
            clock=_fixed_clock() if clock is None else clock,
        )

    def _assert_run_failure(self, drop_dir, reason: ReasonCode):
        with self.assertRaises(operator_zip.OperatorZipRunFailure) as caught:
            self._process(drop_dir)
        self.assertIs(reason, caught.exception.reason)
        self.assertEqual(reason.value, str(caught.exception))
        self.assertEqual(reason.value, caught.exception.failure()["reason"])
        self.assertEqual(0, self.scans)

    def _assert_pair_committed(self, order_id: str = ORDER_ID):
        final = self.artifacts / f"Order_{order_id}.zip"
        self.assertEqual(self.fixture_digest, _sha256_bytes(final.read_bytes()))
        provenance = read_provenance_sidecar(final, order_id=order_id)
        self.assertEqual(self.fixture_digest, provenance.sha256)


class DropFolderLibraryTest(_DropHarness):
    """D-135/D-138 and Phase 9 reuse of ``process_drop_folder``."""

    def test_phase_9_passes_its_own_scan_and_needs_no_graph(self):
        self._drop(ZIP_NAME)

        outcome = operator_zip.process_drop_folder(
            self.drop_dir,
            inventory_source=lambda: _clean_expired_result(ORDER_ID),
            policy=self.policy,
            clock=_fixed_clock(),
        )

        (result,) = outcome.results
        self.assertIsInstance(result, ZipIngested)
        self.assertEqual("drop_folder", result.intake)
        self.assertIs(True, result.drop_file_removed)
        self.assertIs(True, result.event()["drop_file_removed"])
        self.assertEqual("drop_folder", result.event()["intake"])
        self.assertFalse(os.path.lexists(self.drop_dir / ZIP_NAME))
        self._assert_pair_committed()
        self.assertEqual(
            (1, 0, 0),
            (outcome.accepted_count, outcome.refused_count, outcome.ignored_count),
        )

    def test_two_eligible_files_share_one_scan(self):
        self.inventory = _merged_result(ORDER_ID, "TRC004")
        self._drop(ZIP_NAME)
        self._drop("Order_TRC004.zip")

        outcome = self._process(clock=_advancing_clock(CLOCK_START))

        self.assertEqual(1, self.scans)
        self.assertEqual(["TRC001", "TRC004"], [r.order_id for r in outcome.results])
        self.assertTrue(all(isinstance(r, ZipIngested) for r in outcome.results))
        self.assertEqual([], sorted(p.name for p in self.drop_dir.iterdir()))
        self._assert_pair_committed(ORDER_ID)
        self._assert_pair_committed("TRC004")

    def test_a_drop_dir_overlapping_artifacts_refuses_and_touches_nothing(self):
        # Defence in depth: config validation is bypassed here entirely.
        (self.artifacts / ZIP_NAME).write_bytes(FIXTURE_ARCHIVE.read_bytes())
        (self.artifacts / SIDECAR_NAME).write_bytes(OLD_SIDECAR_BYTES)
        inside = self.artifacts / "inside"
        inside.mkdir()
        (inside / ZIP_NAME).write_bytes(FIXTURE_ARCHIVE.read_bytes())
        before = _snapshot(self.artifacts)

        for drop_dir in (self.artifacts, inside, self.root, self.root / "artifacts" / "new"):
            with self.subTest(drop_dir=drop_dir.name):
                self._assert_run_failure(drop_dir, ReasonCode.CONFIG_INVALID)
                self.assertEqual(before, _snapshot(self.artifacts))

    def test_a_symlinked_drop_dir_is_config_invalid_and_untouched(self):
        real = self.root / "real-drop"
        real.mkdir()
        (real / ZIP_NAME).write_bytes(FIXTURE_ARCHIVE.read_bytes())
        link = self.root / "linked-drop"
        link.symlink_to(real, target_is_directory=True)

        self._assert_run_failure(link, ReasonCode.CONFIG_INVALID)

        self.assertEqual(self.fixture_digest, _sha256_bytes((real / ZIP_NAME).read_bytes()))
        self.assertEqual({}, _snapshot(self.artifacts))

    def test_a_missing_or_non_directory_drop_dir_is_unreadable(self):
        regular = self.root / "regular"
        regular.write_bytes(b"a file, not a folder\n")

        self._assert_run_failure(self.root / "absent", ReasonCode.ZIP_DROP_DIR_UNREADABLE)
        self._assert_run_failure(regular, ReasonCode.ZIP_DROP_DIR_UNREADABLE)
        self._assert_run_failure(Path("relative-drop"), ReasonCode.CONFIG_INVALID)

    def test_an_unlistable_drop_dir_is_unreadable(self):
        with mock.patch(
            "vicmap_acquire.operator_zip.os.scandir",
            side_effect=PermissionError("injected"),
        ):
            self._assert_run_failure(self.drop_dir, ReasonCode.ZIP_DROP_DIR_UNREADABLE)

    def _unwritable_drop_dir(self):
        """``os.access`` says the operator cannot write ``self.drop_dir``.

        A mock rather than ``chmod``: as root the real check always passes,
        and a skipped test is not allowed here.
        """

        real_access = os.access
        drop_dir = self.drop_dir

        def access(path, mode, *args, **kwargs):
            if Path(path) == drop_dir and mode & os.W_OK:
                return False
            return real_access(path, mode, *args, **kwargs)

        return mock.patch("vicmap_acquire.operator_zip.os.access", side_effect=access)

    def test_an_unwritable_drop_dir_is_refused_on_every_pass_and_ingests_nothing(self):
        # WR-01: a file that cannot be deleted must not be re-ingested each run.
        dropped = self._drop(ZIP_NAME)
        (self.artifacts / ZIP_NAME).write_bytes(OLD_ZIP_BYTES)
        (self.artifacts / SIDECAR_NAME).write_bytes(OLD_SIDECAR_BYTES)
        before = _snapshot(self.artifacts)

        with self._unwritable_drop_dir():
            for _pass in range(2):
                self._assert_run_failure(
                    self.drop_dir, ReasonCode.ZIP_DROP_DIR_NOT_WRITABLE
                )

        self.assertEqual(before, _snapshot(self.artifacts))
        self.assertEqual([], [p.name for p in self.artifacts.glob("superseded-*")])
        self.assertEqual([], [p.name for p in self.artifacts.glob(TEMP_PATTERN)])
        self.assertEqual(self.fixture_digest, _sha256_bytes(dropped.read_bytes()))
        self.assertEqual(0, self.scans)

    def test_a_writable_drop_dir_is_not_refused_by_the_access_check(self):
        self._drop(ZIP_NAME)

        outcome = self._process()

        (result,) = outcome.results
        self.assertIsInstance(result, ZipIngested)
        self.assertIs(True, result.drop_file_removed)

    def test_a_case_variant_is_ignored_and_left_untouched(self):
        self._drop(ZIP_NAME)
        variant = self._drop("order_trc001.zip")

        outcome = self._process()

        # Uppercase sorts first: "O" < "o".
        ingested, ignored = outcome.results
        self.assertEqual(operator_zip.ZipIgnored("name_not_exact", "order_trc001.zip"), ignored)
        self.assertEqual(
            {
                "event": "zip_drop_file_ignored",
                "reason": "name_not_exact",
                "name": "order_trc001.zip",
            },
            dict(ignored.event()),
        )
        self.assertIsInstance(ingested, ZipIngested)
        self.assertEqual(self.fixture_digest, _sha256_bytes(variant.read_bytes()))
        self.assertEqual(["order_trc001.zip"], sorted(p.name for p in self.drop_dir.iterdir()))

    def test_unsafe_names_render_as_unrenderable_name(self):
        for name in (
            f"Order_{ORDER_ID}\u202e.zip",
            "a\nb.zip",
            "Order_TR\u00c7001.zip",
            "x" * 65,
        ):
            with self.subTest(name=repr(name)):
                path = self._drop(name)
                outcome = self._process()
                (result,) = outcome.results
                self.assertEqual(
                    operator_zip.ZipIgnored("name_not_exact", "unrenderable_name"), result
                )
                self.assertEqual("unrenderable_name", result.event()["name"])
                self.assertTrue(path.is_file())
                path.unlink()
        self.assertEqual(0, self.scans)

    def test_a_directory_with_an_exact_name_is_not_a_regular_file(self):
        (self.drop_dir / "Order_TRC009.zip").mkdir()

        outcome = self._process()

        self.assertEqual(
            (operator_zip.ZipIgnored("not_a_regular_file", "Order_TRC009.zip"),),
            outcome.results,
        )
        self.assertTrue((self.drop_dir / "Order_TRC009.zip").is_dir())
        self.assertEqual(0, self.scans)

    def test_a_symlink_with_an_exact_name_is_never_followed(self):
        target = self.root / "outside.zip"
        target.write_bytes(FIXTURE_ARCHIVE.read_bytes())
        (self.drop_dir / ZIP_NAME).symlink_to(target)

        outcome = self._process()

        self.assertEqual(
            (operator_zip.ZipIgnored("not_a_regular_file", ZIP_NAME),), outcome.results
        )
        self.assertTrue((self.drop_dir / ZIP_NAME).is_symlink())
        self.assertEqual(self.fixture_digest, _sha256_bytes(target.read_bytes()))
        self.assertEqual({}, _snapshot(self.artifacts))
        self.assertEqual(0, self.scans)

    def test_results_follow_entry_name_order_and_the_summary_counts_them(self):
        self.inventory = _merged_result(ORDER_ID)
        self._drop("Order_TRC002.zip")
        self._drop(ZIP_NAME)
        self._drop("Order_TRC005.zip", b"not a zip at all\n")
        self._drop("zzz.txt", b"notes\n")

        outcome = self._process()

        kinds = [type(result).__name__ for result in outcome.results]
        self.assertEqual(["ZipIngested", "ZipRefused", "ZipRefused", "ZipIgnored"], kinds)
        self.assertIs(ReasonCode.ZIP_ORDER_NOT_IN_INBOX, outcome.results[1].reason)
        self.assertIs(ReasonCode.ZIP_NOT_A_ZIP, outcome.results[2].reason)
        self.assertEqual(
            {
                "event": "zip_drop_folder_processed",
                "accepted_count": 1,
                "refused_count": 2,
                "ignored_count": 1,
            },
            dict(outcome.summary_event()),
        )
        self.assertEqual(
            ["Order_TRC002.zip", "Order_TRC005.zip", "zzz.txt"],
            sorted(p.name for p in self.drop_dir.iterdir()),
        )

    def test_only_locally_refused_candidates_make_no_scan(self):
        self._drop(ZIP_NAME, b"not a zip\n")

        outcome = self._process()

        (result,) = outcome.results
        self._assert_refusal_kept(result, ReasonCode.ZIP_NOT_A_ZIP)
        self.assertEqual(0, self.scans)

    def test_a_file_changed_during_the_scan_is_preflighted_again(self):
        path = self._drop(ZIP_NAME)

        def scan_then_overwrite():
            self.scans += 1
            path.write_bytes(b"replaced during the scan\n")
            return self.inventory

        outcome = self._process(inventory_source=scan_then_overwrite)

        (result,) = outcome.results
        self.assertIsInstance(result, ZipRefused)
        self.assertIs(ReasonCode.ZIP_NOT_A_ZIP, result.reason)
        self.assertEqual(b"replaced during the scan\n", path.read_bytes())
        self.assertEqual({}, _snapshot(self.artifacts))

    def _assert_refusal_kept(self, result, reason):
        self.assertIsInstance(result, ZipRefused)
        self.assertIs(reason, result.reason)
        self.assertTrue((self.drop_dir / ZIP_NAME).is_file())


class DropFolderResultDeliveryTest(_DropHarness):
    """WR-03: a fault on file N never discards the outcomes of files before it."""

    def setUp(self):
        super().setUp()
        self.inventory = _merged_result(ORDER_ID, "TRC004", "TRC007")
        self.delivered: list = []

    def _fail_sidecar_for(self, order_id: str, error: BaseException):
        real_writer = operator_zip.write_provenance_sidecar

        def writer(final_path, **kwargs):
            if kwargs["order_id"] == order_id:
                raise error
            return real_writer(final_path, **kwargs)

        return mock.patch(
            "vicmap_acquire.operator_zip.write_provenance_sidecar", side_effect=writer
        )

    def _process_collecting(self):
        return self._process_with(self.delivered.append)

    def _process_with(self, on_result):
        return operator_zip.process_drop_folder(
            self.drop_dir,
            inventory_source=self._inventory_source,
            policy=self.policy,
            clock=_advancing_clock(CLOCK_START),
            on_result=on_result,
        )

    def test_on_result_is_called_once_per_entry_in_entry_name_order(self):
        self._drop(ZIP_NAME)
        self._drop("Order_TRC004.zip", b"not a zip at all\n")
        self._drop("Order_TRC007.zip")
        self._drop("zzz.txt", b"notes\n")

        outcome = self._process_collecting()

        self.assertEqual(list(outcome.results), self.delivered)
        self.assertEqual(
            ["ZipIngested", "ZipRefused", "ZipIngested", "ZipIgnored"],
            [type(result).__name__ for result in self.delivered],
        )

    def test_an_interrupt_on_file_two_still_delivers_the_committed_first_file(self):
        self._drop(ZIP_NAME)
        self._drop("Order_TRC004.zip")
        self._drop("Order_TRC007.zip")

        with self._fail_sidecar_for("TRC004", KeyboardInterrupt()):
            with self.assertRaises(KeyboardInterrupt):
                self._process_collecting()

        (first,) = self.delivered
        self.assertIsInstance(first, ZipIngested)
        self.assertEqual(ORDER_ID, first.order_id)
        self.assertIs(True, first.drop_file_removed)
        self.assertFalse(os.path.lexists(self.drop_dir / ZIP_NAME))
        self._assert_pair_committed(ORDER_ID)
        self.assertTrue((self.drop_dir / "Order_TRC004.zip").is_file())
        self.assertTrue((self.drop_dir / "Order_TRC007.zip").is_file())

    def test_an_unexpected_fault_on_one_file_is_its_internal_failure_and_the_run_goes_on(self):
        for name in (ZIP_NAME, "Order_TRC004.zip", "Order_TRC007.zip"):
            self._drop(name)

        with self._fail_sidecar_for("TRC004", ValueError("a naive clock value")):
            outcome = self._process_collecting()

        first, second, third = outcome.results
        self.assertIsInstance(first, ZipIngested)
        self.assertIs(True, first.drop_file_removed)
        self.assertEqual(
            ZipRefused(ReasonCode.INTERNAL_FAILURE, "TRC004"), second
        )
        self.assertEqual("internal_failure", second.failure()["reason"])
        self.assertIsInstance(third, ZipIngested)
        self.assertIs(True, third.drop_file_removed)
        self.assertEqual(list(outcome.results), self.delivered)
        self.assertTrue((self.drop_dir / "Order_TRC004.zip").is_file())
        self.assertEqual(1, self.scans)

    def test_a_failed_scan_delivers_nothing(self):
        self._drop(ZIP_NAME)
        self._drop("zzz.txt", b"notes\n")

        def failing_scan():
            raise RuntimeError("injected scan failure")

        with self.assertRaises(RuntimeError):
            operator_zip.process_drop_folder(
                self.drop_dir,
                inventory_source=failing_scan,
                policy=self.policy,
                clock=_fixed_clock(),
                on_result=self.delivered.append,
            )

        self.assertEqual([], self.delivered)
        self.assertEqual({}, _snapshot(self.artifacts))

    def test_a_fingerprint_fault_touches_nothing_for_a_single_file(self):
        # WR-03: computed before the archive and the link, so a rejected
        # value can never publish a zip that has no sidecar.
        source_dir = self.root / "operator"
        source_dir.mkdir()
        source = source_dir / ZIP_NAME
        source.write_bytes(FIXTURE_ARCHIVE.read_bytes())
        (self.artifacts / ZIP_NAME).write_bytes(OLD_ZIP_BYTES)
        (self.artifacts / SIDECAR_NAME).write_bytes(OLD_SIDECAR_BYTES)
        before = _snapshot(self.artifacts)

        with mock.patch(
            "vicmap_acquire.operator_zip.fingerprint", side_effect=ValueError("rejected")
        ):
            with self.assertRaises(ValueError):
                ingest_zip_file(
                    source,
                    requested_order_id=ORDER_ID,
                    inventory_source=self._inventory_source,
                    policy=self.policy,
                    clock=_fixed_clock(),
                )

        self.assertEqual(before, _snapshot(self.artifacts))
        self.assertEqual([], [p.name for p in self.artifacts.glob("superseded-*")])
        self.assertEqual([], [p.name for p in self.artifacts.glob(TEMP_PATTERN)])
        self.assertEqual(OLD_ZIP_BYTES, (self.artifacts / ZIP_NAME).read_bytes())

    def test_a_fingerprint_fault_in_the_drop_folder_keeps_the_file_and_the_pair(self):
        dropped = self._drop(ZIP_NAME)
        (self.artifacts / ZIP_NAME).write_bytes(OLD_ZIP_BYTES)
        (self.artifacts / SIDECAR_NAME).write_bytes(OLD_SIDECAR_BYTES)
        before = _snapshot(self.artifacts)

        with mock.patch(
            "vicmap_acquire.operator_zip.fingerprint", side_effect=ValueError("rejected")
        ):
            outcome = self._process_collecting()

        (result,) = outcome.results
        self.assertEqual(ZipRefused(ReasonCode.INTERNAL_FAILURE, ORDER_ID), result)
        self.assertEqual([result], self.delivered)
        self.assertEqual(before, _snapshot(self.artifacts))
        self.assertEqual([], [p.name for p in self.artifacts.glob("superseded-*")])
        self.assertEqual(self.fixture_digest, _sha256_bytes(dropped.read_bytes()))


class VerifiedMoveFailureTest(_DropHarness):
    """D-136: delete only after the commit, and only the file that was copied."""

    def setUp(self):
        super().setUp()
        (self.artifacts / ZIP_NAME).write_bytes(OLD_ZIP_BYTES)
        (self.artifacts / SIDECAR_NAME).write_bytes(OLD_SIDECAR_BYTES)
        self.before = _snapshot(self.artifacts)
        self.drop_path = self._drop(ZIP_NAME)

    def tearDown(self):
        _assert_nothing_lost(self.before, _snapshot(self.artifacts))

    def _single(self):
        outcome = self._process()
        (result,) = outcome.results
        return result

    def _assert_kept(self, result, reason: ReasonCode):
        self.assertIsInstance(result, ZipRefused)
        self.assertIs(reason, result.reason)
        self.assertTrue(self.drop_path.is_file(), "the dropped file must be kept")
        self.assertEqual(self.fixture_digest, _sha256_bytes(self.drop_path.read_bytes()))
        _assert_nothing_lost(self.before, _snapshot(self.artifacts))

    def test_a_source_read_failure_keeps_the_file(self):
        def failing(*_args):
            raise operator_zip._SourceReadFailed()

        with mock.patch("vicmap_acquire.operator_zip._copy_and_hash", side_effect=failing):
            self._assert_kept(self._single(), ReasonCode.ZIP_SOURCE_INVALID)

    def test_a_rehash_mismatch_keeps_the_file(self):
        with mock.patch(
            "vicmap_acquire.operator_zip._sha256_of_path", return_value="0" * 64
        ):
            self._assert_kept(self._single(), ReasonCode.ZIP_COPY_MISMATCH)

    def test_an_archive_failure_keeps_the_file(self):
        with mock.patch(
            "vicmap_acquire.operator_zip._archive_existing",
            side_effect=ArtifactWriteFailed(),
        ):
            self._assert_kept(self._single(), ReasonCode.ARTIFACT_WRITE_FAILED)

    def test_a_link_collision_keeps_the_file(self):
        with mock.patch(
            "vicmap_acquire.operator_zip.os.link",
            side_effect=FileExistsError("injected link collision"),
        ):
            self._assert_kept(self._single(), ReasonCode.ARTIFACT_WRITE_FAILED)

    def test_a_sidecar_failure_keeps_the_file(self):
        with mock.patch(
            "vicmap_acquire.operator_zip.write_provenance_sidecar",
            side_effect=ArtifactWriteFailed(),
        ):
            self._assert_kept(self._single(), ReasonCode.ARTIFACT_WRITE_FAILED)

    def test_an_unlink_failure_reports_the_file_kept_after_the_commit(self):
        real_unlink = os.unlink
        drop_path = self.drop_path

        def refuse_drop_path(path, *args, **kwargs):
            if Path(path) == drop_path:
                raise PermissionError("injected: held open by Windows")
            return real_unlink(path, *args, **kwargs)

        with mock.patch("vicmap_acquire.operator_zip.os.unlink", side_effect=refuse_drop_path):
            result = self._single()

        self.assertIsInstance(result, ZipIngested)
        self.assertIs(False, result.drop_file_removed)
        self.assertIs(False, result.event()["drop_file_removed"])
        self.assertTrue(self.drop_path.is_file())
        self.assertEqual(self.fixture_digest, _sha256_bytes(self.drop_path.read_bytes()))
        self._assert_pair_committed()
        self.assertEqual([], [p.name for p in self.artifacts.glob(TEMP_PATTERN)])

    def _replacing_writer(self, mutate):
        real_writer = operator_zip.write_provenance_sidecar

        def writer(final_path, **kwargs):
            written = real_writer(final_path, **kwargs)
            mutate()
            return written

        return mock.patch(
            "vicmap_acquire.operator_zip.write_provenance_sidecar", side_effect=writer
        )

    def test_a_file_replaced_after_the_copy_is_not_deleted(self):
        replacement = b"the operator re-saved a different file here\n"

        def replace_drop_file():
            staged = self.drop_dir / ".staged-replacement"
            staged.write_bytes(replacement)
            os.replace(staged, self.drop_path)

        with self._replacing_writer(replace_drop_file):
            result = self._single()

        self.assertIsInstance(result, ZipIngested)
        self.assertIs(False, result.drop_file_removed)
        self.assertEqual(replacement, self.drop_path.read_bytes())
        self._assert_pair_committed()

    def test_a_file_modified_in_place_after_the_copy_is_not_deleted(self):
        def append_to_drop_file():
            with open(self.drop_path, "ab") as stream:
                stream.write(b"appended after the copy")

        with self._replacing_writer(append_to_drop_file):
            result = self._single()

        self.assertIsInstance(result, ZipIngested)
        self.assertIs(False, result.drop_file_removed)
        self.assertTrue(self.drop_path.read_bytes().endswith(b"appended after the copy"))
        self._assert_pair_committed()

    def test_a_file_whose_mtime_changed_after_the_copy_is_not_deleted(self):
        def touch_drop_file():
            current = os.stat(self.drop_path)
            os.utime(self.drop_path, ns=(current.st_atime_ns, current.st_mtime_ns + 1_000_000))

        with self._replacing_writer(touch_drop_file):
            result = self._single()

        self.assertIsInstance(result, ZipIngested)
        self.assertIs(False, result.drop_file_removed)
        self.assertEqual(self.fixture_digest, _sha256_bytes(self.drop_path.read_bytes()))

    def test_the_drop_file_unlink_is_the_last_action(self):
        calls: list[tuple[str, str]] = []
        real_link, real_unlink = os.link, os.unlink
        real_writer = operator_zip.write_provenance_sidecar
        drop_path = self.drop_path

        def spy_link(source, destination, *args, **kwargs):
            calls.append(("link", Path(destination).name))
            return real_link(source, destination, *args, **kwargs)

        def spy_writer(final_path, **kwargs):
            calls.append(("sidecar", Path(final_path).name))
            return real_writer(final_path, **kwargs)

        def spy_unlink(path, *args, **kwargs):
            if Path(path) == drop_path:
                # Committed by now: the new pair is on disk.
                self._assert_pair_committed()
                calls.append(("unlink-drop", Path(path).name))
            else:
                calls.append(("unlink-other", Path(path).name))
            return real_unlink(path, *args, **kwargs)

        with (
            mock.patch("vicmap_acquire.operator_zip.os.link", side_effect=spy_link),
            mock.patch("vicmap_acquire.operator_zip.os.unlink", side_effect=spy_unlink),
            mock.patch(
                "vicmap_acquire.operator_zip.write_provenance_sidecar",
                side_effect=spy_writer,
            ),
        ):
            result = self._single()

        self.assertIsInstance(result, ZipIngested)
        self.assertIs(True, result.drop_file_removed)
        kinds = [kind for kind, _name in calls]
        self.assertEqual(1, kinds.count("unlink-drop"), calls)
        self.assertEqual("unlink-drop", kinds[-1], calls)
        self.assertLess(kinds.index("link"), kinds.index("unlink-drop"))
        self.assertLess(kinds.index("sidecar"), kinds.index("unlink-drop"))
        self.assertEqual(("link", ZIP_NAME), calls[kinds.index("link")])
        self.assertFalse(os.path.lexists(self.drop_path))


def _listing(root: Path) -> dict[str, tuple]:
    """{relative path: (kind, size, mtime_ns, sha256 or link target)} via lstat."""

    listing: dict[str, tuple] = {}
    for dirpath, dirnames, filenames in os.walk(root):
        for name in dirnames + filenames:
            path = Path(dirpath, name)
            info = os.lstat(path)
            if stat.S_ISLNK(info.st_mode):
                detail = os.readlink(path)
            elif stat.S_ISREG(info.st_mode):
                detail = _sha256_bytes(path.read_bytes())
            else:
                detail = "dir"
            listing[path.relative_to(root).as_posix()] = (
                stat.S_IFMT(info.st_mode),
                info.st_size,
                info.st_mtime_ns,
                detail,
            )
    return listing


class PlanDropFolderTest(_DropHarness):
    """D-157: the dry run's read-only view equals what the real run would do."""

    def _mixed_inventory(self) -> InventoryResult:
        merged = _merged_result(ORDER_ID, "TRC002")
        expired, downloadable = merged.orders
        downloadable = dataclasses.replace(downloadable, status=OrderStatus.DOWNLOADABLE)
        return dataclasses.replace(merged, orders=(expired, downloadable))

    def _populate(self, drop_dir: Path) -> None:
        fixture = FIXTURE_ARCHIVE.read_bytes()
        (drop_dir / ZIP_NAME).write_bytes(fixture)  # expired: accepted
        (drop_dir / "Order_TRC002.zip").write_bytes(fixture)  # downloadable: refused
        (drop_dir / "Order_TRC001 (1).zip").write_bytes(fixture)  # junk name: ignored
        (drop_dir / "Order_TRC003.zip").write_bytes(b"plain text, not a zip\n")
        _write_zip(drop_dir / "Order_TRC004.zip", [("zeros.bin", bytes(1024 * 1024))])
        (drop_dir / "Order_TRC005.zip").symlink_to(FIXTURE_ARCHIVE)  # ignored
        (drop_dir / "Order_TRC006.zip").mkdir()  # a directory: ignored

    def _comparable(self, result) -> tuple:
        if isinstance(result, operator_zip.ZipIgnored):
            return ("ignored", result.reason, result.name)
        if isinstance(result, ZipRefused):
            return ("refused", result.reason, result.order_id)
        if isinstance(result, ZipIngested):
            return (
                "accepted",
                result.order_id,
                result.sha256,
                result.byte_count,
                result.message_fingerprint,
            )
        self.assertIsInstance(result, operator_zip.PlannedDropZip)
        return (
            "accepted",
            result.order_id,
            result.sha256,
            result.byte_count,
            result.message_fingerprint,
        )

    def test_plan_matches_the_real_run_and_touches_nothing(self):
        inventory = self._mixed_inventory()
        self._populate(self.drop_dir)
        # An older pair for the accepted order: the real run archives it.
        (self.artifacts / ZIP_NAME).write_bytes(OLD_ZIP_BYTES)
        (self.artifacts / SIDECAR_NAME).write_bytes(OLD_SIDECAR_BYTES)
        drop_before = _listing(self.drop_dir)
        artifacts_before = _listing(self.artifacts)

        forbidden = {}
        for name in ("unlink", "rename", "replace", "link", "mkdir", "rmdir", "remove"):
            forbidden[name] = mock.patch.object(
                os, name, side_effect=AssertionError(f"os.{name} called")
            )
        forbidden["mkstemp"] = mock.patch.object(
            tempfile, "mkstemp", side_effect=AssertionError("mkstemp called")
        )
        for patcher in forbidden.values():
            patcher.start()
        try:
            plan = operator_zip.plan_drop_folder(
                self.drop_dir, inventory=inventory, policy=self.policy
            )
        finally:
            for patcher in forbidden.values():
                patcher.stop()

        self.assertEqual(drop_before, _listing(self.drop_dir))
        self.assertEqual(artifacts_before, _listing(self.artifacts))
        self.assertEqual([], [p.name for p in self.artifacts.glob("superseded-*")])

        # The accepted entry's identity, by an independent measurement.
        planned = [r for r in plan.results if isinstance(r, operator_zip.PlannedDropZip)]
        self.assertEqual(1, len(planned))
        accepted_path = self.drop_dir / ZIP_NAME
        self.assertEqual(
            operator_zip.PlannedDropZip(
                order_id=ORDER_ID,
                sha256=_sha256_bytes(accepted_path.read_bytes()),
                byte_count=os.stat(accepted_path).st_size,
                message_fingerprint=hashlib.sha256(b"graph-id-TRC001").hexdigest()[:16],
            ),
            planned[0],
        )

        # The real run on a byte-identical copy of the folder, same scan.
        twin_root = self.root / "twin"
        twin_root.mkdir()
        twin_policy = _policy(twin_root)
        twin_policy.artifacts_dir.mkdir()
        (twin_policy.artifacts_dir / ZIP_NAME).write_bytes(OLD_ZIP_BYTES)
        (twin_policy.artifacts_dir / SIDECAR_NAME).write_bytes(OLD_SIDECAR_BYTES)
        twin_drop = twin_root / "drop"
        twin_drop.mkdir()
        self._populate(twin_drop)
        scans = []
        outcome = operator_zip.process_drop_folder(
            twin_drop,
            inventory_source=lambda: scans.append(1) or inventory,
            policy=twin_policy,
            clock=_fixed_clock(),
        )
        self.assertEqual(1, len(scans))

        self.assertEqual(
            [self._comparable(r) for r in outcome.results],
            [self._comparable(r) for r in plan.results],
        )
        self.assertEqual(
            [
                ("refused", ReasonCode.ZIP_ORDER_DOWNLOADABLE, "TRC002"),
                ("refused", ReasonCode.ZIP_NOT_A_ZIP, "TRC003"),
                ("refused", ReasonCode.ZIP_EXCEEDS_CEILINGS, "TRC004"),
            ],
            [self._comparable(r) for r in plan.results if isinstance(r, ZipRefused)],
        )
        self.assertEqual(
            (1, 3, 3), (plan.accepted_count, plan.refused_count, plan.ignored_count)
        )
        self.assertEqual(
            (outcome.accepted_count, outcome.refused_count, outcome.ignored_count),
            (plan.accepted_count, plan.refused_count, plan.ignored_count),
        )

    def test_planner_takes_a_scan_result_never_a_scan(self):
        self.assertEqual(
            ["drop_dir", "inventory", "policy"],
            list(inspect.signature(operator_zip.plan_drop_folder).parameters),
        )
        self._drop(ZIP_NAME)
        plan = operator_zip.plan_drop_folder(
            self.drop_dir, inventory=self.inventory, policy=self.policy
        )
        self.assertEqual(0, self.scans)
        self.assertEqual(1, plan.accepted_count)
        self.assertTrue((self.drop_dir / ZIP_NAME).is_file())
        self.assertEqual({}, _snapshot(self.artifacts))

    def test_an_empty_drop_folder_plans_nothing(self):
        plan = operator_zip.plan_drop_folder(
            self.drop_dir, inventory=self.inventory, policy=self.policy
        )
        self.assertEqual((), plan.results)
        self.assertEqual((0, 0, 0), (plan.accepted_count, plan.refused_count, plan.ignored_count))

    def _assert_same_run_failure(self, drop_dir: Path) -> None:
        with self.assertRaises(operator_zip.OperatorZipRunFailure) as real:
            self._process(drop_dir)
        with self.assertRaises(operator_zip.OperatorZipRunFailure) as planned:
            operator_zip.plan_drop_folder(
                drop_dir, inventory=self.inventory, policy=self.policy
            )
        self.assertIs(real.exception.reason, planned.exception.reason)
        self.assertEqual(0, self.scans)

    def test_bad_drop_dirs_fail_the_same_way(self):
        regular = self.root / "regular"
        regular.write_bytes(b"x")
        real = self.root / "real-drop"
        real.mkdir()
        link = self.root / "linked-drop"
        link.symlink_to(real, target_is_directory=True)
        cases = {
            "artifacts": self.artifacts,
            "parent_of_artifacts": self.root,
            "relative": Path("relative-drop"),
            "absent": self.root / "absent",
            "regular_file": regular,
            "symlink": link,
        }
        for label, drop_dir in cases.items():
            with self.subTest(case=label):
                self._assert_same_run_failure(drop_dir)

    def test_an_unlistable_drop_dir_fails_the_same_way(self):
        with mock.patch(
            "vicmap_acquire.operator_zip.os.scandir",
            side_effect=PermissionError("injected"),
        ):
            self._assert_same_run_failure(self.drop_dir)

    def test_an_unwritable_drop_dir_fails_the_same_way(self):
        real_access = os.access
        drop_dir = self.drop_dir

        def access(path, mode, *args, **kwargs):
            if Path(path) == drop_dir and mode & os.W_OK:
                return False
            return real_access(path, mode, *args, **kwargs)

        with mock.patch("vicmap_acquire.operator_zip.os.access", side_effect=access):
            self._assert_same_run_failure(self.drop_dir)


if __name__ == "__main__":
    unittest.main()
