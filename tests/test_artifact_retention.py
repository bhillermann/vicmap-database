"""Tests for ``vicmap_acquire.artifact_retention`` (RET-01, RET-02, D-215).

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
from vicmap_acquire import download, operator_zip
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
        for order, moment in (("ZZZ", T1), ("AAA", T3), ("AAA", T1), ("MMM", T2)):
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


if __name__ == "__main__":
    unittest.main()
