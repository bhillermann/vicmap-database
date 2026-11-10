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
import errno
import fnmatch
import hashlib
import os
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


if __name__ == "__main__":
    unittest.main()
