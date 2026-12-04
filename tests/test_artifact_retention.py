"""Tests for ``vicmap_acquire.artifact_retention`` (RET-01, RET-02, RET-04, D-215).

Every tree is built under ``tempfile.TemporaryDirectory()``; nothing here
touches the repository's own ``artifacts/``, ``reports/`` or ``runs/``. The
hand-written cases pin the contract; ``test_artifact_retention_differential``
re-derives the same decisions with an independent oracle.
"""

from __future__ import annotations

import errno
import hashlib
import os
import shutil
import stat
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from vicmap_acquire import artifact_retention as retention
from vicmap_acquire import batch, batch_local, download, operator_zip
from vicmap_acquire.report import report_directory_name

UTC = timezone.utc
NOW = datetime(2026, 12, 4, 3, 0, 0, 123456, tzinfo=UTC)
ONE_MICROSECOND = timedelta(microseconds=1)

T1 = datetime(2026, 11, 20, 1, 2, 3, 111111, tzinfo=UTC)
T2 = datetime(2026, 11, 21, 1, 2, 3, 222222, tzinfo=UTC)
T3 = datetime(2026, 11, 22, 1, 2, 3, 333333, tzinfo=UTC)
T4 = datetime(2026, 11, 23, 1, 2, 3, 444444, tzinfo=UTC)


def _superseded_name(moment: datetime) -> str:
    return f"superseded-{report_directory_name(moment)}"


def _snapshot(root: Path) -> dict:
    """Every entry under ``root`` with its type, size, content digest and
    link target, without following a link."""

    seen = {}
    for current, directories, files in os.walk(root, followlinks=False):
        for name in directories + files:
            path = Path(current) / name
            info = os.lstat(path)
            relative = str(path.relative_to(root))
            if stat.S_ISLNK(info.st_mode):
                seen[relative] = ("link", os.readlink(path))
            elif stat.S_ISDIR(info.st_mode):
                seen[relative] = ("dir",)
            else:
                seen[relative] = ("file", info.st_size, hashlib.sha256(path.read_bytes()).hexdigest())
    return seen


class _TreeCase(unittest.TestCase):
    def setUp(self):
        holder = tempfile.TemporaryDirectory()
        self.addCleanup(holder.cleanup)
        self.base = Path(holder.name)
        self.artifacts = self.base / "artifacts"
        self.reports = self.base / "reports"
        self.outside = self.base / "outside"
        for directory in (self.artifacts, self.reports, self.outside):
            directory.mkdir()
        (self.outside / "precious.txt").write_bytes(b"do not touch")

    def pair(self, when, order="A1B2C3", *, zip_bytes=b"z" * 10, sidecar=b"{}" * 3):
        """A well-formed superseded directory; ``when`` is a datetime or a name."""

        name = when if isinstance(when, str) else _superseded_name(when)
        directory = self.artifacts / name
        directory.mkdir()
        (directory / f"Order_{order}.zip").write_bytes(zip_bytes)
        (directory / f"Order_{order}{retention.PROVENANCE_SUFFIX}").write_bytes(sidecar)
        return directory

    def report(self, when, *, payload=b"report"):
        name = when if isinstance(when, str) else report_directory_name(when)
        directory = self.reports / name
        directory.mkdir()
        (directory / "report.json").write_bytes(payload)
        (directory / "nested").mkdir()
        (directory / "nested" / "more.txt").write_bytes(payload)
        return directory

    def plan(self, keep=2):
        return retention.plan_superseded(self.artifacts, keep=keep)

    def plan_reports(self, days=90, now=NOW):
        return retention.plan_reports(self.reports, now=now, older_than_days=days)

    @staticmethod
    def dispositions(items):
        return {item.name: item.disposition for item in items}


class ConstantsTest(unittest.TestCase):
    def test_the_sidecar_suffix_is_the_one_the_downloader_writes(self):
        self.assertEqual(download.PROVENANCE_SIDECAR_SUFFIX, retention.PROVENANCE_SUFFIX)

    def test_a_name_from_the_real_writer_is_a_valid_superseded_directory(self):
        with tempfile.TemporaryDirectory() as holder:
            artifacts = Path(holder)
            moment = datetime(2026, 11, 25, 6, 43, 3, 2237, tzinfo=UTC)
            directory = operator_zip._archive_dir_path(artifacts, moment)
            directory.mkdir()
            (directory / "Order_H05IWG.zip").write_bytes(b"zip")
            (directory / f"Order_H05IWG{download.PROVENANCE_SIDECAR_SUFFIX}").write_bytes(b"{}")
            items = retention.plan_superseded(artifacts, keep=0)
            self.assertEqual(
                [("H05IWG", retention.WOULD_DELETE, directory.name)],
                [(i.order_id, i.disposition, i.name) for i in items],
            )
            self.assertEqual(moment, items[0].timestamp)

    def test_rmtree_is_the_symlink_attack_resistant_implementation(self):
        self.assertTrue(shutil.rmtree.avoids_symlink_attacks)

    def test_the_item_is_frozen_and_only_would_delete_is_a_candidate(self):
        item = retention.RetentionItem(
            kind=retention.KIND_REPORT,
            name="20261123T041025612568Z",
            order_id=None,
            timestamp=None,
            byte_count=0,
            disposition=retention.WOULD_DELETE,
        )
        self.assertTrue(item.candidate)
        with self.assertRaises(Exception):
            item.name = "x"  # type: ignore[misc]
        for disposition in (
            retention.DELETED,
            retention.KEPT_WITHIN_KEEP,
            retention.KEPT_TOO_RECENT,
            retention.KEPT_CHANGED,
            retention.KEPT_LATEST_PROOF,
            retention.ANOMALY,
        ):
            other = retention.RetentionItem(
                kind=item.kind,
                name=item.name,
                order_id=None,
                timestamp=None,
                byte_count=0,
                disposition=disposition,
            )
            self.assertFalse(other.candidate, disposition)

    def test_the_delete_failure_carries_a_code_and_no_text(self):
        error = retention.RetentionDeleteFailed()
        self.assertEqual("retention_delete_failed", error.code)
        self.assertEqual("retention_delete_failed", str(error))


class ParseReportTimestampTest(unittest.TestCase):
    def test_a_valid_name_parses_to_a_utc_datetime(self):
        self.assertEqual(
            datetime(2026, 11, 23, 4, 10, 25, 612568, tzinfo=UTC),
            retention.parse_report_timestamp("20261123T041025612568Z"),
        )

    def test_it_inverts_the_writers_name_exactly(self):
        for moment in (T1, NOW, datetime(2026, 1, 1, tzinfo=UTC), datetime(2026, 12, 31, 23, 59, 59, 999999, tzinfo=UTC)):
            name = report_directory_name(moment)
            self.assertEqual(moment, retention.parse_report_timestamp(name))

    def test_lenient_and_malformed_names_are_none(self):
        for name in (
            "2026112T041025612568Z",  # strptime reads this as 2 November
            "20261123T0410256Z",  # short fraction
            "20261340T000000000000Z",  # month 13
            "20260230T000000000000Z",  # 30 February
            "20261123T240000000000Z",  # hour 24
            "20261123T046000000000Z",  # minute 60
            "20261123T041060000000Z",  # second 60
            "00000101T000000000000Z",  # year 0
            "20261123T041025612568z",  # lower case z (strptime ignores case)
            "20261123t041025612568Z",
            "20261123T041025612568Z ",  # trailing space
            " 20261123T041025612568Z",
            "20261123T041025612568Z\n",
            "20261123T041025612568",
            "20261123T041025612568ZZ",
            "２０２６1123T041025612568Z",  # full-width digits
            "20261123Tbogus",
            "notes",
            "",
        ):
            with self.subTest(name=name):
                self.assertIsNone(retention.parse_report_timestamp(name))

    def test_a_non_string_is_none(self):
        for value in (None, 20261123, b"20261123T041025612568Z"):
            with self.subTest(value=value):
                self.assertIsNone(retention.parse_report_timestamp(value))  # type: ignore[arg-type]


class PlanSupersededTest(_TreeCase):
    def test_the_newest_keep_are_kept_and_the_older_are_deleted(self):
        for moment in (T3, T1, T2):  # created out of order on purpose
            self.pair(moment)
        self.assertEqual(
            {
                _superseded_name(T1): retention.WOULD_DELETE,
                _superseded_name(T2): retention.KEPT_WITHIN_KEEP,
                _superseded_name(T3): retention.KEPT_WITHIN_KEEP,
            },
            self.dispositions(self.plan(keep=2)),
        )

    def test_keep_zero_deletes_every_one(self):
        for moment in (T1, T2, T3):
            self.pair(moment)
        self.assertEqual(
            {retention.WOULD_DELETE}, set(self.dispositions(self.plan(keep=0)).values())
        )

    def test_keep_more_than_exist_deletes_none(self):
        for moment in (T1, T2):
            self.pair(moment)
        self.assertEqual(
            {retention.KEPT_WITHIN_KEEP}, set(self.dispositions(self.plan(keep=5)).values())
        )

    def test_each_order_is_ranked_on_its_own(self):
        self.pair(T1, "AAAA")
        self.pair(T2, "BBBB")
        self.pair(T3, "AAAA")
        items = self.plan(keep=1)
        self.assertEqual(
            [
                ("AAAA", _superseded_name(T1), retention.WOULD_DELETE),
                ("AAAA", _superseded_name(T3), retention.KEPT_WITHIN_KEEP),
                ("BBBB", _superseded_name(T2), retention.KEPT_WITHIN_KEEP),
            ],
            [(i.order_id, i.name, i.disposition) for i in items],
        )

    def test_the_timestamp_not_the_creation_order_decides(self):
        # Created newest first so directory entry order cannot help.
        for moment in (T3, T2, T1):
            self.pair(moment)
        self.assertEqual(
            _superseded_name(T1),
            next(i.name for i in self.plan(keep=2) if i.candidate),
        )

    def test_items_carry_order_timestamp_and_the_two_files_bytes(self):
        self.pair(T1, "A1B2C3", zip_bytes=b"z" * 100, sidecar=b"s" * 7)
        (item,) = self.plan(keep=0)
        self.assertEqual(
            (retention.KIND_SUPERSEDED, "A1B2C3", T1, 107),
            (item.kind, item.order_id, item.timestamp, item.byte_count),
        )

    def test_items_are_sorted_by_kind_order_then_name(self):
        for order, moment in (("ZZZ", T1), ("AAA", T3), ("AAA", T2), ("MMM", T4)):
            self.pair(moment, order)
        names = [(i.order_id, i.name) for i in self.plan(keep=9)]
        self.assertEqual(sorted(names), names)

    def test_an_anomalous_newer_directory_never_counts_toward_keep(self):
        self.pair(T1, "BBBB")
        self.pair(T2, "BBBB")
        newer = self.pair(T3, "BBBB")
        (newer / "extra.txt").write_bytes(b"x")  # now an anomaly
        items = self.plan(keep=2)
        self.assertEqual(
            {
                _superseded_name(T1): retention.KEPT_WITHIN_KEEP,
                _superseded_name(T2): retention.KEPT_WITHIN_KEEP,
                _superseded_name(T3): retention.ANOMALY,
            },
            self.dispositions(items),
        )
        self.assertEqual([], [i for i in items if i.candidate])

    def test_with_three_valid_and_a_newer_anomaly_the_oldest_valid_is_still_deleted(self):
        for moment in (T1, T2, T3):
            self.pair(moment, "AAAA")
        (self.pair(T4, "AAAA") / "extra").write_bytes(b"x")
        self.assertEqual(
            {
                _superseded_name(T1): retention.WOULD_DELETE,
                _superseded_name(T2): retention.KEPT_WITHIN_KEEP,
                _superseded_name(T3): retention.KEPT_WITHIN_KEEP,
                _superseded_name(T4): retention.ANOMALY,
            },
            self.dispositions(self.plan(keep=2)),
        )

    def test_an_anomaly_item_has_no_order_no_timestamp_and_no_bytes(self):
        (self.pair(T1) / "extra").write_bytes(b"x")
        (item,) = self.plan(keep=0)
        self.assertEqual(
            (retention.ANOMALY, None, None, 0),
            (item.disposition, item.order_id, item.timestamp, item.byte_count),
        )

    def test_each_kind_of_anomaly_is_reported_and_never_a_candidate(self):
        def extra_file(directory):
            (directory / "notes.txt").write_bytes(b"x")

        def missing_sidecar(directory):
            (directory / f"Order_A1B2C3{retention.PROVENANCE_SUFFIX}").unlink()

        def missing_zip(directory):
            (directory / "Order_A1B2C3.zip").unlink()

        def sidecar_of_another_order(directory):
            (directory / f"Order_A1B2C3{retention.PROVENANCE_SUFFIX}").rename(
                directory / f"Order_OTHER9{retention.PROVENANCE_SUFFIX}"
            )

        def zip_is_a_symlink(directory):
            (directory / "Order_A1B2C3.zip").unlink()
            os.symlink(self.outside / "precious.txt", directory / "Order_A1B2C3.zip")

        def sidecar_is_a_symlink(directory):
            sidecar = directory / f"Order_A1B2C3{retention.PROVENANCE_SUFFIX}"
            sidecar.unlink()
            os.symlink(self.outside / "precious.txt", sidecar)

        def a_directory_instead_of_the_zip(directory):
            (directory / "Order_A1B2C3.zip").unlink()
            (directory / "Order_A1B2C3.zip").mkdir()

        def empty(directory):
            for child in directory.iterdir():
                child.unlink()

        def two_zips(directory):
            (directory / "Order_OTHER9.zip").write_bytes(b"x")

        def bad_order_id(directory):
            (directory / "Order_A1B2C3.zip").rename(directory / "Order_A-B.zip")
            (directory / f"Order_A1B2C3{retention.PROVENANCE_SUFFIX}").rename(
                directory / f"Order_A-B{retention.PROVENANCE_SUFFIX}"
            )

        cases = {
            "extra_file": extra_file,
            "missing_sidecar": missing_sidecar,
            "missing_zip": missing_zip,
            "sidecar_of_another_order": sidecar_of_another_order,
            "zip_is_a_symlink": zip_is_a_symlink,
            "sidecar_is_a_symlink": sidecar_is_a_symlink,
            "directory_instead_of_zip": a_directory_instead_of_the_zip,
            "empty": empty,
            "two_zips": two_zips,
            "bad_order_id": bad_order_id,
        }
        for label, mutate in cases.items():
            with self.subTest(label), tempfile.TemporaryDirectory() as holder:
                artifacts = Path(holder) / "artifacts"
                artifacts.mkdir()
                self.artifacts = artifacts
                directory = self.pair(T1)
                mutate(directory)
                (item,) = self.plan(keep=0)
                self.assertEqual(retention.ANOMALY, item.disposition)
                self.assertFalse(item.candidate)

    def test_a_superseded_named_symlink_to_a_real_directory_is_an_anomaly(self):
        target = self.outside / "real_dir"
        target.mkdir()
        (target / "Order_A1B2C3.zip").write_bytes(b"z")
        (target / f"Order_A1B2C3{retention.PROVENANCE_SUFFIX}").write_bytes(b"{}")
        os.symlink(target, self.artifacts / _superseded_name(T1))
        (item,) = self.plan(keep=0)
        self.assertEqual(retention.ANOMALY, item.disposition)

    def test_a_superseded_named_plain_file_and_file_symlink_are_anomalies(self):
        (self.artifacts / _superseded_name(T1)).write_bytes(b"not a directory")
        os.symlink(self.outside / "precious.txt", self.artifacts / _superseded_name(T2))
        os.symlink(self.base / "does-not-exist", self.artifacts / _superseded_name(T3))
        items = self.plan(keep=0)
        self.assertEqual({retention.ANOMALY}, {i.disposition for i in items})
        self.assertEqual(3, len(items))

    def test_a_malformed_or_lenient_superseded_name_is_an_anomaly(self):
        for suffix in (
            "2026112T041025612568Z",
            "20261123T0410256Z",
            "20261340T000000000000Z",
            "20260230T000000000000Z",
            "20261123T041025612568z",
            "20261123T041025612568Z ",
            "notatimestamp",
            "",
            "00000101T000000000000Z",
        ):
            with self.subTest(suffix=suffix), tempfile.TemporaryDirectory() as holder:
                artifacts = Path(holder) / "artifacts"
                artifacts.mkdir()
                self.artifacts = artifacts
                self.pair(f"superseded-{suffix}")
                (item,) = self.plan(keep=0)
                self.assertEqual(retention.ANOMALY, item.disposition)

    def test_live_files_the_regression_directory_and_other_names_are_never_reviewed(self):
        self.pair(T1)
        (self.artifacts / "Order_A1B2C3.zip").write_bytes(b"live")
        (self.artifacts / f"Order_A1B2C3{retention.PROVENANCE_SUFFIX}").write_bytes(b"{}")
        (self.artifacts / "regression").mkdir()
        (self.artifacts / "regression" / "Order_A1B2C3.zip").write_bytes(b"x")
        (self.artifacts / "superseded").mkdir()  # no dash: not a superseded name
        (self.artifacts / "Superseded-20261120T010203111111Z").mkdir()  # case matters
        (self.artifacts / "notes.txt").write_bytes(b"x")
        self.assertEqual([_superseded_name(T1)], [i.name for i in self.plan(keep=0)])

    def test_a_missing_artifacts_directory_gives_an_empty_plan(self):
        shutil.rmtree(self.artifacts)
        self.assertEqual((), self.plan())

    def test_an_empty_artifacts_directory_gives_an_empty_plan(self):
        self.assertEqual((), self.plan())

    def test_a_bad_keep_is_a_caller_error(self):
        for keep in (-1, True, 1.5, None, "2"):
            with self.subTest(keep=keep):
                with self.assertRaises(ValueError):
                    retention.plan_superseded(self.artifacts, keep=keep)  # type: ignore[arg-type]

    def test_planning_changes_nothing(self):
        for moment in (T1, T2, T3):
            self.pair(moment)
        (self.pair(T4) / "extra").write_bytes(b"x")
        before = _snapshot(self.base)
        self.plan(keep=1)
        self.assertEqual(before, _snapshot(self.base))


class PlanReportsTest(_TreeCase):
    def test_exactly_the_threshold_is_kept(self):
        self.report(NOW - timedelta(days=90))
        (item,) = self.plan_reports(days=90)
        self.assertEqual(retention.KEPT_TOO_RECENT, item.disposition)

    def test_one_microsecond_older_than_the_threshold_is_deleted(self):
        self.report(NOW - timedelta(days=90) - ONE_MICROSECOND)
        (item,) = self.plan_reports(days=90)
        self.assertEqual(retention.WOULD_DELETE, item.disposition)
        self.assertTrue(item.candidate)

    def test_one_microsecond_newer_than_the_threshold_is_kept(self):
        self.report(NOW - timedelta(days=90) + ONE_MICROSECOND)
        (item,) = self.plan_reports(days=90)
        self.assertEqual(retention.KEPT_TOO_RECENT, item.disposition)

    def test_a_future_dated_report_is_kept_and_is_not_an_anomaly(self):
        self.report(NOW + timedelta(days=3))
        (item,) = self.plan_reports(days=90)
        self.assertEqual(retention.KEPT_TOO_RECENT, item.disposition)

    def test_a_one_day_threshold(self):
        self.report(NOW - timedelta(days=1))
        self.report(NOW - timedelta(days=1, microseconds=1))
        self.assertEqual(
            sorted([retention.KEPT_TOO_RECENT, retention.WOULD_DELETE]),
            sorted(i.disposition for i in self.plan_reports(days=1)),
        )

    def test_an_item_carries_the_name_timestamp_and_whole_tree_bytes(self):
        moment = NOW - timedelta(days=200)
        directory = self.report(moment, payload=b"x" * 50)
        (item,) = self.plan_reports()
        self.assertEqual(
            (retention.KIND_REPORT, directory.name, None, moment),
            (item.kind, item.name, item.order_id, item.timestamp),
        )
        # file + nested file, plus the directory entries' own lstat sizes.
        expected = sum(
            os.lstat(p).st_size
            for p in [directory, directory / "report.json", directory / "nested", directory / "nested" / "more.txt"]
        )
        self.assertEqual(expected, item.byte_count)

    def test_anomalies(self):
        os.symlink(self.outside, self.reports / "20261123T041025612568Z")
        (self.reports / "20261124T041025612568Z").write_bytes(b"plain file")
        (self.reports / "20261123Tbogus").mkdir()
        (self.reports / "2026112T041025612568Z").mkdir()  # 7 digits: not the shape
        (self.reports / "20261125T041025612568z").mkdir()
        (self.reports / "20261340T000000000000Z").mkdir()  # month 13
        items = self.plan_reports()
        self.assertEqual(
            {
                "20261123T041025612568Z": retention.ANOMALY,
                "20261124T041025612568Z": retention.ANOMALY,
                "20261123Tbogus": retention.ANOMALY,
                "20261125T041025612568z": retention.ANOMALY,
                "20261340T000000000000Z": retention.ANOMALY,
            },
            self.dispositions(items),
        )
        self.assertEqual([], [i for i in items if i.candidate])
        self.assertEqual({0}, {i.byte_count for i in items})

    def test_other_names_are_ignored(self):
        (self.reports / "notes").mkdir()
        (self.reports / "README.txt").write_bytes(b"x")
        (self.reports / "latest").mkdir()
        (self.reports / "2026-11-23").mkdir()
        self.assertEqual((), self.plan_reports())

    def test_a_missing_reports_directory_gives_an_empty_plan(self):
        shutil.rmtree(self.reports)
        self.assertEqual((), self.plan_reports())

    def test_items_are_sorted_and_planning_changes_nothing(self):
        for moment in (NOW - timedelta(days=300), NOW - timedelta(days=100), NOW - timedelta(days=1)):
            self.report(moment)
        before = _snapshot(self.base)
        items = self.plan_reports()
        self.assertEqual(sorted(i.name for i in items), [i.name for i in items])
        self.assertEqual(before, _snapshot(self.base))

    def test_bad_inputs_are_caller_errors(self):
        with self.assertRaises(ValueError):
            retention.plan_reports(self.reports, now=datetime(2026, 12, 4), older_than_days=90)
        for days in (-1, True, 1.5, None):
            with self.subTest(days=days):
                with self.assertRaises(ValueError):
                    retention.plan_reports(self.reports, now=NOW, older_than_days=days)  # type: ignore[arg-type]


class DeleteSupersededTest(_TreeCase):
    def test_it_removes_exactly_the_two_files_and_the_directory(self):
        directory = self.pair(T1)
        self.pair(T2)
        (item,) = [i for i in self.plan(keep=1) if i.candidate]
        self.assertTrue(retention.delete_superseded(self.artifacts, item))
        self.assertFalse(directory.exists())
        self.assertTrue((self.artifacts / _superseded_name(T2)).is_dir())

    def test_it_never_calls_rmtree(self):
        directory = self.pair(T1)
        (item,) = self.plan(keep=0)
        with mock.patch("shutil.rmtree", side_effect=AssertionError("rmtree called")):
            self.assertTrue(retention.delete_superseded(self.artifacts, item))
        self.assertFalse(directory.exists())

    def test_an_extra_file_added_after_planning_stops_the_delete(self):
        directory = self.pair(T1)
        (item,) = self.plan(keep=0)
        (directory / "late.txt").write_bytes(b"x")
        before = _snapshot(self.base)
        self.assertFalse(retention.delete_superseded(self.artifacts, item))
        self.assertEqual(before, _snapshot(self.base))

    def test_a_file_replaced_by_a_symlink_after_planning_stops_the_delete(self):
        directory = self.pair(T1)
        (item,) = self.plan(keep=0)
        zip_path = directory / "Order_A1B2C3.zip"
        zip_path.unlink()
        os.symlink(self.outside / "precious.txt", zip_path)
        self.assertFalse(retention.delete_superseded(self.artifacts, item))
        self.assertEqual(b"do not touch", (self.outside / "precious.txt").read_bytes())

    def test_a_directory_swapped_for_a_symlink_after_planning_is_not_followed(self):
        directory = self.pair(T1)
        (item,) = self.plan(keep=0)
        target = self.outside / "swapped"
        target.mkdir()
        (target / "Order_A1B2C3.zip").write_bytes(b"keep me")
        (target / f"Order_A1B2C3{retention.PROVENANCE_SUFFIX}").write_bytes(b"{}")
        shutil.rmtree(directory)
        os.symlink(target, directory)
        self.assertFalse(retention.delete_superseded(self.artifacts, item))
        self.assertEqual(b"keep me", (target / "Order_A1B2C3.zip").read_bytes())
        self.assertTrue(os.path.islink(directory))

    def test_an_entry_removed_after_planning_is_reported_changed(self):
        directory = self.pair(T1)
        (item,) = self.plan(keep=0)
        shutil.rmtree(directory)
        self.assertFalse(retention.delete_superseded(self.artifacts, item))

    def test_an_item_that_is_not_a_candidate_is_a_caller_error(self):
        self.pair(T1)
        (item,) = self.plan(keep=5)
        with self.assertRaises(ValueError):
            retention.delete_superseded(self.artifacts, item)

    def test_an_item_with_an_unsafe_name_is_a_caller_error_and_touches_nothing(self):
        self.pair(T1)
        before = _snapshot(self.base)
        for name in ("../outside", "superseded-../x", _superseded_name(T1) + "/..", ""):
            with self.subTest(name=name):
                forged = retention.RetentionItem(
                    kind=retention.KIND_SUPERSEDED,
                    name=name,
                    order_id="A1B2C3",
                    timestamp=T1,
                    byte_count=0,
                    disposition=retention.WOULD_DELETE,
                )
                with self.assertRaises(ValueError):
                    retention.delete_superseded(self.artifacts, forged)
        self.assertEqual(before, _snapshot(self.base))

    def test_an_os_error_becomes_the_closed_failure_with_no_path(self):
        self.pair(T1)
        (item,) = self.plan(keep=0)
        with mock.patch("os.unlink", side_effect=OSError(errno.EIO, "boom", str(self.artifacts))):
            with self.assertRaises(retention.RetentionDeleteFailed) as caught:
                retention.delete_superseded(self.artifacts, item)
        self.assertEqual("retention_delete_failed", str(caught.exception))
        self.assertIsNone(caught.exception.__cause__)
        self.assertNotIn(str(self.base), repr(caught.exception))

    @unittest.skipIf(os.geteuid() == 0, "root ignores directory permissions")
    def test_an_unwritable_artifacts_directory_fails_before_anything_is_unlinked(self):
        directory = self.pair(T1)
        (item,) = self.plan(keep=0)
        self.artifacts.chmod(0o500)
        self.addCleanup(self.artifacts.chmod, 0o700)
        with self.assertRaises(retention.RetentionDeleteFailed):
            retention.delete_superseded(self.artifacts, item)
        self.artifacts.chmod(0o700)
        # No partial state: the pair is still whole, so the next run sees a
        # valid directory rather than an empty anomaly.
        self.assertEqual(
            sorted(["Order_A1B2C3.zip", f"Order_A1B2C3{retention.PROVENANCE_SUFFIX}"]),
            sorted(os.listdir(directory)),
        )


class DeleteReportDirectoryTest(_TreeCase):
    def test_it_removes_the_whole_tree(self):
        directory = self.report(NOW - timedelta(days=200))
        keep = self.report(NOW - timedelta(days=1))
        (item,) = [i for i in self.plan_reports() if i.candidate]
        self.assertTrue(retention.delete_report_directory(self.reports, item))
        self.assertFalse(directory.exists())
        self.assertTrue(keep.is_dir())

    def test_a_directory_swapped_for_a_symlink_after_planning_is_not_followed(self):
        directory = self.report(NOW - timedelta(days=200))
        (item,) = self.plan_reports()
        shutil.rmtree(directory)
        os.symlink(self.outside, directory)
        self.assertFalse(retention.delete_report_directory(self.reports, item))
        self.assertEqual(b"do not touch", (self.outside / "precious.txt").read_bytes())

    def test_a_directory_swapped_for_a_file_after_planning_is_reported_changed(self):
        directory = self.report(NOW - timedelta(days=200))
        (item,) = self.plan_reports()
        shutil.rmtree(directory)
        directory.write_bytes(b"file now")
        self.assertFalse(retention.delete_report_directory(self.reports, item))
        self.assertTrue(directory.is_file())

    def test_an_entry_removed_after_planning_is_reported_changed(self):
        directory = self.report(NOW - timedelta(days=200))
        (item,) = self.plan_reports()
        shutil.rmtree(directory)
        self.assertFalse(retention.delete_report_directory(self.reports, item))

    def test_an_unsafe_name_or_a_non_candidate_is_a_caller_error(self):
        self.report(NOW - timedelta(days=1))
        (recent,) = self.plan_reports()
        with self.assertRaises(ValueError):
            retention.delete_report_directory(self.reports, recent)
        for name in ("../outside", "20261123Tbogus", "20261123T041025612568Z/..", ""):
            with self.subTest(name=name):
                forged = retention.RetentionItem(
                    kind=retention.KIND_REPORT,
                    name=name,
                    order_id=None,
                    timestamp=None,
                    byte_count=0,
                    disposition=retention.WOULD_DELETE,
                )
                with self.assertRaises(ValueError):
                    retention.delete_report_directory(self.reports, forged)
        self.assertEqual(b"do not touch", (self.outside / "precious.txt").read_bytes())

    def test_an_os_error_becomes_the_closed_failure_with_no_path(self):
        self.report(NOW - timedelta(days=200))
        (item,) = self.plan_reports()
        with mock.patch("shutil.rmtree", side_effect=OSError(errno.EIO, "boom", str(self.reports))):
            with self.assertRaises(retention.RetentionDeleteFailed) as caught:
                retention.delete_report_directory(self.reports, item)
        self.assertEqual("retention_delete_failed", str(caught.exception))
        self.assertIsNone(caught.exception.__cause__)


class LiveFilesAreNeverTouchedTest(_TreeCase):
    def test_a_full_delete_run_leaves_the_live_pair_and_regression_byte_identical(self):
        (self.artifacts / "Order_A1B2C3.zip").write_bytes(b"live zip bytes")
        (self.artifacts / f"Order_A1B2C3{retention.PROVENANCE_SUFFIX}").write_bytes(b"live sidecar")
        (self.artifacts / "regression").mkdir()
        (self.artifacts / "regression" / "Order_A1B2C3.zip").write_bytes(b"operator copy")
        for moment in (T1, T2, T3):
            self.pair(moment)
        self.report(NOW - timedelta(days=400))
        live = {
            relative: entry
            for relative, entry in _snapshot(self.base).items()
            if not relative.startswith("artifacts/superseded-") and not relative.startswith("reports")
        }
        for item in self.plan(keep=0):
            self.assertTrue(retention.delete_superseded(self.artifacts, item))
        for item in self.plan_reports():
            self.assertTrue(retention.delete_report_directory(self.reports, item))
        after = {
            relative: entry
            for relative, entry in _snapshot(self.base).items()
            if not relative.startswith("artifacts/superseded-") and not relative.startswith("reports")
        }
        self.assertEqual(live, after)
        self.assertEqual([], [n for n in os.listdir(self.artifacts) if n.startswith("superseded-")])
        self.assertEqual([], os.listdir(self.reports))

    def test_state_files_at_the_config_root_never_appear_in_any_plan(self):
        for name in ("last-run.json", "standing.json", ".scheduled.lock", "vicmap.toml"):
            (self.base / name).write_bytes(b"{}")
        # Planned against the config root itself as well, the worst case.
        for root in (self.base, self.artifacts, self.reports):
            self.assertEqual((), retention.plan_superseded(root, keep=0))
            self.assertEqual((), retention.plan_reports(root, now=NOW, older_than_days=1))


# -- runs/ retention (RET-04, D-214, D-216) -----------------------------------

RUN_FORMAT = "%Y%m%dT%H%M%SZ"
# Whole seconds, so a run name sits exactly on, or a microsecond either side
# of, the age boundary (run names carry no fraction).
RUN_NOW = datetime(2026, 12, 4, 3, 0, 0, tzinfo=UTC)
R1 = datetime(2026, 11, 1, 1, 2, 3, tzinfo=UTC)
R2 = datetime(2026, 11, 2, 1, 2, 3, tzinfo=UTC)
R3 = datetime(2026, 11, 3, 1, 2, 3, tzinfo=UTC)
RECENT = RUN_NOW - timedelta(days=2)
RECENTER = RUN_NOW - timedelta(days=1)
PROOF_FILES = ("manifest.json", "manifest.json.sha256", "summary.json", "db_load_vmadd_address.stderr")


def _run_name(moment: datetime) -> str:
    return moment.strftime(RUN_FORMAT)


class _RunsCase(unittest.TestCase):
    def setUp(self):
        holder = tempfile.TemporaryDirectory()
        self.addCleanup(holder.cleanup)
        self.base = Path(holder.name)
        self.runs = self.base / "runs"
        self.outside = self.base / "outside"
        for directory in (self.runs, self.outside):
            directory.mkdir()
        (self.outside / "precious.txt").write_bytes(b"do not touch")
        (self.runs / ".batch.lock").write_bytes(b"")

    def order(self, order="A1B2C3") -> Path:
        directory = self.runs / order
        directory.mkdir(exist_ok=True)
        return directory

    def proof_run(self, order, when, *, files=PROOF_FILES) -> Path:
        """A run directory as a publish leaves it: the proof files only."""

        name = when if isinstance(when, str) else _run_name(when)
        directory = self.order(order) / name
        directory.mkdir()
        for file_name in files:
            (directory / file_name).write_bytes(b"{}" * 4)
        return directory

    def leftover_run(self, order, when) -> Path:
        """A failed run: proof files plus extraction debris."""

        directory = self.proof_run(order, when, files=("summary.json",))
        (directory / "stage").mkdir()
        (directory / "stage" / "layer.gdb").write_bytes(b"x" * 500)
        return directory

    def temp_run(self, order, when) -> Path:
        name = retention.TEMP_PREFIX + (when if isinstance(when, str) else _run_name(when))
        directory = self.order(order) / name
        directory.mkdir()
        (directory / "extracted.bin").write_bytes(b"x" * 300)
        return directory

    def plan(self, days=14, now=RUN_NOW):
        return retention.plan_runs(self.runs, now=now, older_than_days=days)

    @staticmethod
    def by_name(items):
        return {(item.order_id, item.name): item.disposition for item in items}


class RunConstantsTest(unittest.TestCase):
    def test_the_name_shapes_are_the_batchs(self):
        self.assertEqual(batch_local._RUN_TS.pattern, retention.RUN_TS.pattern)
        self.assertEqual(batch_local._TEMP_PREFIX, retention.TEMP_PREFIX)
        self.assertEqual(batch_local._ORDER_ID.pattern, retention.ORDER_ID.pattern)

    def test_the_proof_names_are_the_batchs_keep_list(self):
        self.assertEqual(batch_local.KEEP_NAMES, retention.PROOF_NAMES)

    def test_the_kinds_and_the_new_disposition(self):
        self.assertEqual(("run", "temp"), (retention.KIND_RUN, retention.KIND_TEMP))
        self.assertEqual("kept_latest_proof", retention.KEPT_LATEST_PROOF)

    def test_a_name_from_the_batchs_writer_parses(self):
        moment = datetime(2026, 11, 23, 3, 54, 1, tzinfo=UTC)
        self.assertEqual(moment, retention.parse_run_timestamp(moment.strftime(batch._RUN_TIMESTAMP_FORMAT)))


class ParseRunTimestampTest(unittest.TestCase):
    def test_a_valid_name_parses_to_a_utc_datetime(self):
        self.assertEqual(
            datetime(2026, 11, 23, 3, 54, 1, tzinfo=UTC),
            retention.parse_run_timestamp("20261123T035401Z"),
        )

    def test_it_inverts_the_writers_name_exactly(self):
        for moment in (R1, RUN_NOW, datetime(2026, 1, 1, tzinfo=UTC), datetime(2026, 12, 31, 23, 59, 59, tzinfo=UTC)):
            self.assertEqual(moment, retention.parse_run_timestamp(_run_name(moment)))

    def test_lenient_and_malformed_names_are_none(self):
        for name in (
            "2026112T035401Z",  # strptime reads this as 2 November
            "20261123T0354Z",  # short time
            "20261340T000000Z",  # month 13
            "20260230T000000Z",  # 30 February
            "20261123T240000Z",  # hour 24
            "20261123T046000Z",  # minute 60
            "20261123T035460Z",  # second 60
            "00000101T000000Z",  # year 0
            "20261123T035401z",  # lower case z (strptime ignores case)
            "20261123t035401Z",
            "20261123T035401Z ",
            " 20261123T035401Z",
            "20261123T035401Z\n",
            "20261123T035401",
            "20261123T035401ZZ",
            "20261123T041025612568Z",  # a report name, not a run name
            "２０２６1123T035401Z",  # full-width digits
            ".tmp-20261123T035401Z",
            "scratch",
            "",
        ):
            with self.subTest(name=name):
                self.assertIsNone(retention.parse_run_timestamp(name))

    def test_a_non_string_is_none(self):
        for value in (None, 20261123, b"20261123T035401Z"):
            with self.subTest(value=value):
                self.assertIsNone(retention.parse_run_timestamp(value))  # type: ignore[arg-type]


class PlanRunsAgeTest(_RunsCase):
    def test_exactly_the_threshold_is_kept(self):
        self.leftover_run("A1B2C3", R1)
        (item,) = self.plan(now=R1 + timedelta(days=14))
        self.assertEqual(retention.KEPT_TOO_RECENT, item.disposition)
        self.assertFalse(item.candidate)

    def test_one_microsecond_older_than_the_threshold_is_deleted(self):
        self.leftover_run("A1B2C3", R1)
        (item,) = self.plan(now=R1 + timedelta(days=14) + ONE_MICROSECOND)
        self.assertEqual(retention.WOULD_DELETE, item.disposition)
        self.assertTrue(item.candidate)

    def test_one_microsecond_newer_than_the_threshold_is_kept(self):
        self.leftover_run("A1B2C3", R1)
        (item,) = self.plan(now=R1 + timedelta(days=14) - ONE_MICROSECOND)
        self.assertEqual(retention.KEPT_TOO_RECENT, item.disposition)

    def test_a_future_dated_run_is_kept_and_is_not_an_anomaly(self):
        self.leftover_run("A1B2C3", RUN_NOW + timedelta(days=3))
        (item,) = self.plan()
        self.assertEqual(retention.KEPT_TOO_RECENT, item.disposition)

    def test_a_one_day_threshold(self):
        self.leftover_run("A1B2C3", R1)
        self.leftover_run("A1B2C3", R2)
        items = self.plan(days=1, now=R2 + timedelta(days=1))
        self.assertEqual(
            {("A1B2C3", _run_name(R1)): retention.WOULD_DELETE, ("A1B2C3", _run_name(R2)): retention.KEPT_TOO_RECENT},
            self.by_name(items),
        )

    def test_a_temp_leftover_follows_the_same_age_rule(self):
        old = self.temp_run("A1B2C3", R1)
        recent = self.temp_run("A1B2C3", RECENT)
        future = self.temp_run("A1B2C3", RUN_NOW + timedelta(days=2))
        items = {item.name: item for item in self.plan()}
        self.assertEqual(
            (retention.KIND_TEMP, retention.WOULD_DELETE, R1),
            (items[old.name].kind, items[old.name].disposition, items[old.name].timestamp),
        )
        self.assertEqual(retention.KEPT_TOO_RECENT, items[recent.name].disposition)
        self.assertEqual(retention.KEPT_TOO_RECENT, items[future.name].disposition)
        for item in items.values():
            self.assertEqual(("A1B2C3", retention.KIND_TEMP), (item.order_id, item.kind))

    def test_a_bad_now_or_threshold_is_a_caller_error(self):
        with self.assertRaises(ValueError):
            retention.plan_runs(self.runs, now=datetime(2026, 12, 4), older_than_days=14)
        for days in (-1, True, 1.5, None):
            with self.subTest(days=days):
                with self.assertRaises(ValueError):
                    retention.plan_runs(self.runs, now=RUN_NOW, older_than_days=days)  # type: ignore[arg-type]


class PlanRunsLayoutTest(_RunsCase):
    def test_an_item_carries_kind_order_name_timestamp_and_whole_tree_bytes(self):
        directory = self.leftover_run("A1B2C3", R1)
        (item,) = self.plan()
        self.assertEqual(
            (retention.KIND_RUN, "A1B2C3", directory.name, R1),
            (item.kind, item.order_id, item.name, item.timestamp),
        )
        expected = sum(
            os.lstat(path).st_size
            for path in [
                directory,
                directory / "summary.json",
                directory / "stage",
                directory / "stage" / "layer.gdb",
            ]
        )
        self.assertEqual(expected, item.byte_count)

    def test_the_run_is_the_second_level_not_the_top_level(self):
        # "20261123T035401Z" is letters and digits, so it is a valid order ID
        # name: it is descended, and what it holds (a directory that is not a
        # run name) is an anomaly. A run name is only ever a second-level name.
        (self.runs / "20261123T035401Z" / "ORDER1").mkdir(parents=True)
        (item,) = self.plan()
        self.assertEqual(
            ("20261123T035401Z", "ORDER1", retention.ANOMALY), (item.order_id, item.name, item.disposition)
        )

    def test_plain_files_at_the_top_level_are_ignored(self):
        (self.runs / "notes.txt").write_bytes(b"x")
        (self.runs / "A1B2C3").write_bytes(b"a plain file named like an order")
        self.assertEqual((), self.plan())

    def test_the_lock_file_is_ignored(self):
        self.assertTrue((self.runs / ".batch.lock").is_file())
        self.assertEqual((), self.plan())

    def test_top_level_anomalies(self):
        (self.runs / "not-an-order!").mkdir()
        (self.runs / ".hidden").mkdir()
        os.symlink(self.outside, self.runs / "LINKED1")
        os.symlink(self.base / "nowhere", self.runs / "DANGLE1")
        os.symlink(self.outside / "precious.txt", self.runs / "FILELINK")
        items = self.plan()
        self.assertEqual(
            {
                (None, "not-an-order!"): retention.ANOMALY,
                (None, ".hidden"): retention.ANOMALY,
                (None, "LINKED1"): retention.ANOMALY,
                (None, "DANGLE1"): retention.ANOMALY,
                (None, "FILELINK"): retention.ANOMALY,
            },
            self.by_name(items),
        )
        self.assertEqual([], [i for i in items if i.candidate])
        self.assertEqual({0}, {i.byte_count for i in items})
        self.assertEqual({retention.KIND_RUN}, {i.kind for i in items})

    def test_a_symlinked_order_directory_is_never_followed(self):
        (self.outside / "orderlink").mkdir()
        (self.outside / "orderlink" / _run_name(R1)).mkdir()
        (self.outside / "orderlink" / _run_name(R1) / "x").write_bytes(b"x")
        os.symlink(self.outside / "orderlink", self.runs / "A1B2C3")
        items = self.plan()
        self.assertEqual({(None, "A1B2C3"): retention.ANOMALY}, self.by_name(items))

    def test_anomalies_inside_an_order_directory(self):
        order = self.order()
        os.symlink(self.outside, order / _run_name(R1))
        (order / "scratch").mkdir()
        (order / "2026112T035401Z").mkdir()  # lenient strptime reads this
        (order / "20261340T000000Z").mkdir()
        (order / _run_name(R2)).write_bytes(b"a file named like a run")
        (order / "notes.txt").write_bytes(b"x")
        os.symlink(self.outside, order / (retention.TEMP_PREFIX + _run_name(R3)))
        (order / ".tmp-scratch").mkdir()
        (order / ".tmp-20261123T035401z").mkdir()
        items = self.plan()
        self.assertEqual({retention.ANOMALY}, {i.disposition for i in items})
        self.assertEqual({"A1B2C3"}, {i.order_id for i in items})
        self.assertEqual(
            {
                _run_name(R1),
                "scratch",
                "2026112T035401Z",
                "20261340T000000Z",
                _run_name(R2),
                "notes.txt",
                retention.TEMP_PREFIX + _run_name(R3),
                ".tmp-scratch",
                ".tmp-20261123T035401z",
            },
            {i.name for i in items},
        )
        self.assertEqual({0}, {i.byte_count for i in items})
        self.assertEqual([], [i for i in items if i.candidate])

    def test_an_anomaly_beside_a_valid_run_leaves_the_run_judged_on_its_own(self):
        self.leftover_run("A1B2C3", R1)
        (self.order() / "scratch").mkdir()
        self.assertEqual(
            {("A1B2C3", _run_name(R1)): retention.WOULD_DELETE, ("A1B2C3", "scratch"): retention.ANOMALY},
            self.by_name(self.plan()),
        )

    def test_a_missing_runs_directory_gives_an_empty_plan(self):
        shutil.rmtree(self.runs)
        self.assertEqual((), self.plan())

    def test_an_empty_runs_or_order_directory_gives_an_empty_plan(self):
        self.assertEqual((), self.plan())
        self.order()
        self.assertEqual((), self.plan())

    def test_items_are_sorted_and_planning_changes_nothing(self):
        self.leftover_run("ZZ9", R2)
        self.leftover_run("A1B2C3", R3)
        self.leftover_run("A1B2C3", R1)
        self.temp_run("A1B2C3", R2)
        before = _snapshot(self.base)
        items = self.plan()
        keys = [(i.kind, i.order_id or "", i.name) for i in items]
        self.assertEqual(sorted(keys), keys)
        self.assertEqual(before, _snapshot(self.base))

    def test_other_orders_are_judged_independently(self):
        self.leftover_run("A1B2C3", R1)
        self.leftover_run("ZZ9", RECENT)
        self.assertEqual(
            {("A1B2C3", _run_name(R1)): retention.WOULD_DELETE, ("ZZ9", _run_name(RECENT)): retention.KEPT_TOO_RECENT},
            self.by_name(self.plan()),
        )


class KeepLatestProofTest(_RunsCase):
    """D-216: operator-selected option-keep-latest-proof."""

    def test_the_newest_proof_only_run_is_kept_whatever_its_age(self):
        newest = self.proof_run("A1B2C3", R2)
        older = self.proof_run("A1B2C3", R1)
        items = self.by_name(self.plan())
        self.assertEqual(retention.KEPT_LATEST_PROOF, items[("A1B2C3", newest.name)])
        self.assertEqual(retention.WOULD_DELETE, items[("A1B2C3", older.name)])

    def test_a_lone_ancient_proof_only_run_is_kept(self):
        self.proof_run("A1B2C3", datetime(2020, 1, 1, tzinfo=UTC))
        (item,) = self.plan()
        self.assertEqual(retention.KEPT_LATEST_PROOF, item.disposition)
        self.assertFalse(item.candidate)

    def test_a_recent_older_proof_only_run_is_kept_too_recent(self):
        self.proof_run("A1B2C3", RECENTER)
        self.proof_run("A1B2C3", RECENT)
        items = self.by_name(self.plan())
        self.assertEqual(
            {
                ("A1B2C3", _run_name(RECENTER)): retention.KEPT_LATEST_PROOF,
                ("A1B2C3", _run_name(RECENT)): retention.KEPT_TOO_RECENT,
            },
            items,
        )

    def test_an_old_leftover_is_deleted_even_when_it_is_the_newest_run(self):
        proof = self.proof_run("A1B2C3", R1)
        leftover = self.leftover_run("A1B2C3", R2)
        items = self.by_name(self.plan())
        self.assertEqual(retention.KEPT_LATEST_PROOF, items[("A1B2C3", proof.name)])
        self.assertEqual(retention.WOULD_DELETE, items[("A1B2C3", leftover.name)])

    def test_a_newer_leftover_does_not_displace_the_latest_proof(self):
        old_proof = self.proof_run("A1B2C3", R1)
        self.proof_run("A1B2C3", R2)
        self.leftover_run("A1B2C3", R3)
        items = self.by_name(self.plan())
        self.assertEqual(retention.WOULD_DELETE, items[("A1B2C3", old_proof.name)])
        self.assertEqual(retention.KEPT_LATEST_PROOF, items[("A1B2C3", _run_name(R2))])
        self.assertEqual(retention.WOULD_DELETE, items[("A1B2C3", _run_name(R3))])

    def test_an_order_with_no_proof_only_run_keeps_nothing_beyond_age(self):
        self.leftover_run("A1B2C3", R1)
        self.leftover_run("A1B2C3", R2)
        self.assertEqual({retention.WOULD_DELETE}, {i.disposition for i in self.plan()})

    def test_each_order_keeps_its_own_latest_proof(self):
        for order in ("A1B2C3", "ZZ9"):
            self.proof_run(order, R1)
            self.proof_run(order, R2)
        items = self.by_name(self.plan())
        for order in ("A1B2C3", "ZZ9"):
            self.assertEqual(retention.KEPT_LATEST_PROOF, items[(order, _run_name(R2))])
            self.assertEqual(retention.WOULD_DELETE, items[(order, _run_name(R1))])

    def test_the_parsed_timestamp_not_the_creation_order_decides_the_newest(self):
        self.proof_run("A1B2C3", R3)
        self.proof_run("A1B2C3", R1)
        self.proof_run("A1B2C3", R2)
        items = self.by_name(self.plan())
        self.assertEqual(
            [retention.WOULD_DELETE, retention.WOULD_DELETE, retention.KEPT_LATEST_PROOF],
            [items[("A1B2C3", _run_name(moment))] for moment in (R1, R2, R3)],
        )

    def test_proof_only_means_only_regular_files_with_proof_names(self):
        cases = {
            "extra_file": dict(files=PROOF_FILES + ("notes.txt",)),
            "bak": dict(files=("manifest.json", "manifest.json.bak")),
            "log_without_suffix": dict(files=("manifest.json", "db_load_x")),
            "other_log": dict(files=("manifest.json", "x.stderr")),
            "case": dict(files=("Manifest.json",)),
            "empty": dict(files=()),
        }
        for label, spec in cases.items():
            with self.subTest(label=label):
                with tempfile.TemporaryDirectory() as holder:
                    runs = Path(holder)
                    directory = runs / "A1B2C3" / _run_name(R1)
                    directory.mkdir(parents=True)
                    for file_name in spec["files"]:
                        (directory / file_name).write_bytes(b"x")
                    (item,) = retention.plan_runs(runs, now=RUN_NOW, older_than_days=14)
                    self.assertEqual(retention.WOULD_DELETE, item.disposition, label)

    def test_a_directory_or_a_link_named_like_a_proof_file_is_not_proof(self):
        directory = self.proof_run("A1B2C3", R1, files=("manifest.json",))
        (directory / "summary.json").mkdir()
        other = self.proof_run("ZZ9", R1, files=("manifest.json",))
        os.symlink(self.outside / "precious.txt", other / "summary.json")
        for item in self.plan():
            self.assertEqual(retention.WOULD_DELETE, item.disposition, item.name)

    def test_the_proof_names_agree_with_the_batchs_kept_predicate(self):
        names = sorted(batch_local.KEEP_NAMES) + [
            "db_load_a.stderr",
            "db_load_.stderr",
            "db_load_x.stderr.bak",
            "db_load_x",
            "x.stderr",
            "db_load.stderr",
            "manifest.json.bak",
            "Manifest.json",
            "summary.json.tmp",
            "summary.json ",
            "notes.txt",
        ]
        for name in names:
            with self.subTest(name=name):
                with tempfile.TemporaryDirectory() as holder:
                    runs = Path(holder)
                    directory = runs / "A1B2C3" / _run_name(R1)
                    directory.mkdir(parents=True)
                    (directory / name).write_bytes(b"x")
                    (item,) = retention.plan_runs(runs, now=RUN_NOW, older_than_days=14)
                    kept = item.disposition == retention.KEPT_LATEST_PROOF
                    self.assertEqual(batch_local._kept(name), kept)

    def test_temp_directories_and_anomalies_are_never_the_latest_proof(self):
        proof = self.proof_run("A1B2C3", R1)
        temp = self.temp_run("A1B2C3", R3)
        (self.order() / "scratch").mkdir()
        items = self.by_name(self.plan())
        self.assertEqual(retention.KEPT_LATEST_PROOF, items[("A1B2C3", proof.name)])
        self.assertEqual(retention.WOULD_DELETE, items[("A1B2C3", temp.name)])
        self.assertEqual(retention.ANOMALY, items[("A1B2C3", "scratch")])

    def test_a_proof_only_temp_directory_is_still_a_temp_leftover(self):
        name = retention.TEMP_PREFIX + _run_name(R1)
        directory = self.order() / name
        directory.mkdir()
        (directory / "manifest.json").write_bytes(b"{}")
        (item,) = self.plan()
        self.assertEqual((retention.KIND_TEMP, retention.WOULD_DELETE), (item.kind, item.disposition))

    def test_a_future_dated_newest_proof_is_the_latest_proof(self):
        self.proof_run("A1B2C3", R1)
        future = self.proof_run("A1B2C3", RUN_NOW + timedelta(days=5))
        items = self.by_name(self.plan())
        self.assertEqual(retention.KEPT_LATEST_PROOF, items[("A1B2C3", future.name)])
        self.assertEqual(retention.WOULD_DELETE, items[("A1B2C3", _run_name(R1))])


class DeleteRunDirectoryTest(_RunsCase):
    def candidate(self, items, name):
        (item,) = [i for i in items if i.name == name and i.candidate]
        return item

    def test_it_removes_the_run_tree_and_leaves_the_order_directory(self):
        directory = self.leftover_run("A1B2C3", R1)
        keep = self.proof_run("A1B2C3", RECENT)
        item = self.candidate(self.plan(), directory.name)
        self.assertTrue(retention.delete_run_directory(self.runs, item))
        self.assertFalse(directory.exists())
        self.assertTrue(keep.is_dir())
        self.assertTrue((self.runs / "A1B2C3").is_dir())

    def test_it_leaves_an_emptied_order_directory_in_place(self):
        directory = self.leftover_run("A1B2C3", R1)
        item = self.candidate(self.plan(), directory.name)
        self.assertTrue(retention.delete_run_directory(self.runs, item))
        self.assertEqual([], os.listdir(self.runs / "A1B2C3"))
        self.assertTrue((self.runs / ".batch.lock").is_file())

    def test_it_removes_a_temp_directory(self):
        directory = self.temp_run("A1B2C3", R1)
        item = self.candidate(self.plan(), directory.name)
        self.assertTrue(retention.delete_run_directory(self.runs, item))
        self.assertFalse(directory.exists())

    def test_a_link_inside_the_run_is_removed_not_followed(self):
        directory = self.leftover_run("A1B2C3", R1)
        os.symlink(self.outside, directory / "link")
        item = self.candidate(self.plan(), directory.name)
        self.assertTrue(retention.delete_run_directory(self.runs, item))
        self.assertFalse(directory.exists())
        self.assertEqual(b"do not touch", (self.outside / "precious.txt").read_bytes())

    def test_a_run_directory_swapped_for_a_symlink_after_planning_is_not_followed(self):
        directory = self.leftover_run("A1B2C3", R1)
        item = self.candidate(self.plan(), directory.name)
        shutil.rmtree(directory)
        os.symlink(self.outside, directory)
        self.assertFalse(retention.delete_run_directory(self.runs, item))
        self.assertEqual(b"do not touch", (self.outside / "precious.txt").read_bytes())
        self.assertTrue(os.path.islink(directory))

    def test_an_order_directory_swapped_for_a_symlink_after_planning_is_not_followed(self):
        directory = self.leftover_run("A1B2C3", R1)
        item = self.candidate(self.plan(), directory.name)
        decoy = self.outside / "decoy"
        (decoy / directory.name).mkdir(parents=True)
        (decoy / directory.name / "keep.txt").write_bytes(b"keep")
        shutil.rmtree(self.runs / "A1B2C3")
        os.symlink(decoy, self.runs / "A1B2C3")
        self.assertFalse(retention.delete_run_directory(self.runs, item))
        self.assertEqual(b"keep", (decoy / directory.name / "keep.txt").read_bytes())
        self.assertEqual(b"do not touch", (self.outside / "precious.txt").read_bytes())

    def test_a_run_directory_swapped_for_a_file_is_reported_changed(self):
        directory = self.leftover_run("A1B2C3", R1)
        item = self.candidate(self.plan(), directory.name)
        shutil.rmtree(directory)
        directory.write_bytes(b"file now")
        self.assertFalse(retention.delete_run_directory(self.runs, item))
        self.assertTrue(directory.is_file())

    def test_an_entry_removed_after_planning_is_reported_changed(self):
        directory = self.leftover_run("A1B2C3", R1)
        item = self.candidate(self.plan(), directory.name)
        shutil.rmtree(directory)
        self.assertFalse(retention.delete_run_directory(self.runs, item))
        shutil.rmtree(self.runs / "A1B2C3")
        self.assertFalse(retention.delete_run_directory(self.runs, item))
        shutil.rmtree(self.runs)
        self.assertFalse(retention.delete_run_directory(self.runs, item))

    def test_a_non_candidate_or_forged_item_is_a_caller_error_touching_nothing(self):
        proof = self.proof_run("A1B2C3", R1)
        (kept,) = self.plan()
        self.assertEqual(retention.KEPT_LATEST_PROOF, kept.disposition)
        with self.assertRaises(ValueError):
            retention.delete_run_directory(self.runs, kept)

        def forged(**overrides):
            fields = dict(
                kind=retention.KIND_RUN,
                name=_run_name(R1),
                order_id="A1B2C3",
                timestamp=R1,
                byte_count=0,
                disposition=retention.WOULD_DELETE,
            )
            fields.update(overrides)
            return retention.RetentionItem(**fields)

        for overrides in (
            {"name": "../outside"},
            {"name": "scratch"},
            {"name": "2026112T035401Z"},
            {"name": _run_name(R1) + "/.."},
            {"name": "", "kind": retention.KIND_TEMP},
            {"name": _run_name(R1), "kind": retention.KIND_TEMP},  # a run name under the temp kind
            {"name": retention.TEMP_PREFIX + _run_name(R1), "kind": retention.KIND_RUN},
            {"order_id": "../outside"},
            {"order_id": "a/b"},
            {"order_id": ""},
            {"order_id": None},
            {"kind": retention.KIND_REPORT},
            {"disposition": retention.KEPT_TOO_RECENT},
        ):
            with self.subTest(overrides=overrides):
                with self.assertRaises(ValueError):
                    retention.delete_run_directory(self.runs, forged(**overrides))
        with self.assertRaises(ValueError):
            retention.delete_run_directory(self.runs, "not an item")  # type: ignore[arg-type]
        self.assertTrue(proof.is_dir())
        self.assertEqual(b"do not touch", (self.outside / "precious.txt").read_bytes())

    def test_an_os_error_becomes_the_closed_failure_with_no_path(self):
        directory = self.leftover_run("A1B2C3", R1)
        item = self.candidate(self.plan(), directory.name)
        with mock.patch("shutil.rmtree", side_effect=OSError(errno.EIO, "boom", str(self.runs))):
            with self.assertRaises(retention.RetentionDeleteFailed) as caught:
                retention.delete_run_directory(self.runs, item)
        self.assertEqual("retention_delete_failed", str(caught.exception))
        self.assertIsNone(caught.exception.__cause__)

    def test_an_unwritable_order_directory_is_the_closed_failure(self):
        directory = self.leftover_run("A1B2C3", R1)
        item = self.candidate(self.plan(), directory.name)
        order = self.runs / "A1B2C3"
        order.chmod(0o500)
        self.addCleanup(order.chmod, 0o700)
        if os.access(order, os.W_OK):
            self.skipTest("running with privileges that ignore directory modes")
        with self.assertRaises(retention.RetentionDeleteFailed):
            retention.delete_run_directory(self.runs, item)

    def test_a_full_delete_run_removes_exactly_the_would_delete_runs(self):
        old_leftover = self.leftover_run("A1B2C3", R1)
        old_proof = self.proof_run("A1B2C3", R2)
        latest = self.proof_run("A1B2C3", R3)
        temp = self.temp_run("ZZ9", R1)
        recent = self.leftover_run("ZZ9", RECENT)
        (self.runs / "notes.txt").write_bytes(b"keep")
        before = _snapshot(self.base)
        for item in self.plan():
            if item.candidate:
                self.assertTrue(retention.delete_run_directory(self.runs, item))
        after = _snapshot(self.base)
        gone = {name for name in before if name not in after}
        expected = set()
        for directory in (old_leftover, old_proof, temp):
            relative = str(directory.relative_to(self.base))
            expected |= {name for name in before if name == relative or name.startswith(relative + "/")}
        self.assertEqual(expected, gone)
        self.assertEqual(set(), set(after) - set(before))
        for directory in (latest, recent, self.runs / "A1B2C3", self.runs / "ZZ9"):
            self.assertTrue(directory.is_dir())
        for name in ("runs/.batch.lock", "runs/notes.txt", "outside/precious.txt"):
            self.assertEqual(before[name], after[name])


if __name__ == "__main__":
    unittest.main()
