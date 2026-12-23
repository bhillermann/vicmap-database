"""14-01 and 14-04: the database disk gate (DISK-01, DISK-02, DISK-03).

``LocalGateTest`` and ``LocalGateEdgeTest`` exercise the pure
``batch_local.database_space_local`` with an injected ``disk_usage`` and
``device_of``. ``ProductionGateTracerTest`` and ``ProductionGateFaultTest`` run
the REAL production runtime (``run_baseline.main`` over
``batch.production_runtime``) with a fake Inbox, a fake download session and
the fake database facade of tests/test_batch.py, switching the copied
``vicmap.toml`` to ``[database_disk] mode = "local"``.

14-04 adds the two remote modes. ``BudgetGateTest`` exercises the pure
``batch_local.database_space_budget`` with an injected ``database_size``;
``AuditProbeTest`` drives the cursor-only probes in ``audit.py`` with a fake
cursor; ``ProductionBudgetTest`` runs the production runtime with a
``FakeDatabase`` whose ``database_size`` is configured. The live tests only
read and skip without ``VICMAP_TEST_POSTGRES_DSN``.

Every gate result carries byte counts and closed strings only (T-14-03).
"""

from __future__ import annotations

import contextlib
import dataclasses
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import read_mailbox
from vicmap_acquire import audit, batch, batch_local, evidence, publish, staging

from tests import test_batch, test_batch_report

OFF_TABLE = '[database_disk]\nmode = "off"\n'


def _usage(free):
    """A ``disk_usage`` stand-in that reports ``free`` bytes for every path."""

    return lambda _path: mock.Mock(free=free)


class _RunFolderCase(unittest.TestCase):
    """A temp run folder holding a known number of file bytes."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.run = self.root / "run"
        self.run.mkdir()
        (self.run / "layer.bin").write_bytes(b"x" * 1000)
        self.unpacked = batch_local.unpacked_bytes(self.run)


class LocalGateTest(_RunFolderCase):
    """D-255: the requirement is max(multiple x unpacked, floor); equal passes."""

    def _gate(self, free, *, multiple=6, floor=1, paths=None):
        return batch_local.database_space_local(
            self.run,
            tuple(paths or (self.root,)),
            multiple,
            floor,
            disk_usage=_usage(free),
            device_of=lambda _path: 1,
        )

    def test_the_unpacked_size_counts_the_folder_and_everything_under_it(self):
        self.assertGreaterEqual(self.unpacked, 1000)

    def test_required_is_the_multiple_when_it_exceeds_the_floor(self):
        result = self._gate(10**9, multiple=6, floor=1)
        self.assertEqual(6 * self.unpacked, result.required_bytes)

    def test_required_is_the_floor_when_it_exceeds_the_multiple(self):
        result = self._gate(10**9, multiple=6, floor=10**8)
        self.assertEqual(10**8, result.required_bytes)

    def test_required_free_bytes_is_the_larger_of_the_two(self):
        self.assertEqual(60, batch_local.required_free_bytes(10, 6, 1))
        self.assertEqual(500, batch_local.required_free_bytes(10, 6, 500))

    def test_equal_free_space_passes(self):
        required = 6 * self.unpacked
        result = self._gate(required)
        self.assertEqual("passed", result.outcome)
        self.assertEqual(required, result.measured_bytes)

    def test_one_byte_short_is_insufficient(self):
        required = 6 * self.unpacked
        result = self._gate(required - 1)
        self.assertEqual("insufficient", result.outcome)
        self.assertEqual(required, result.required_bytes)
        self.assertEqual(required - 1, result.measured_bytes)

    def test_the_floor_dominates_a_small_order(self):
        result = self._gate(10**8 - 1, multiple=6, floor=10**8)
        self.assertEqual("insufficient", result.outcome)

    def test_the_result_holds_only_ints_and_closed_strings(self):
        result = self._gate(10**9)
        values = dataclasses.asdict(result)
        self.assertEqual("free", values["kind"])
        self.assertIn(values["outcome"], evidence._DATABASE_SPACE_OUTCOMES)
        for name in ("unpacked_bytes", "required_bytes", "measured_bytes"):
            self.assertIs(int, type(values[name]), name)
        self.assertEqual(
            {"outcome", "kind", "unpacked_bytes", "required_bytes", "measured_bytes"},
            set(values),
        )

    def test_the_result_refuses_values_outside_its_closed_vocabulary(self):
        for kwargs in (
            dict(outcome="full", kind="free"),
            dict(outcome="passed", kind="elsewhere"),
            dict(outcome="passed", kind="free", required_bytes=-1),
            dict(outcome="passed", kind="free", measured_bytes=True),
            dict(outcome="passed", kind="free", unpacked_bytes="1"),
        ):
            with self.subTest(**kwargs):
                fields = dict(unpacked_bytes=None, required_bytes=None, measured_bytes=None)
                fields.update(kwargs)
                with self.assertRaises(ValueError):
                    batch_local.DatabaseSpaceResult(**fields)


class ProductionGateTracerTest(test_batch._ProductionCase):
    """D-255, D-256: a configured local check skips one order end to end,
    after unpack and before staging, and the next order still publishes."""

    def _configure(self, table):
        text = self.config_path.read_text(encoding="utf-8")
        self.assertIn(OFF_TABLE, text)
        self.config_path.write_text(text.replace(OFF_TABLE, table), encoding="utf-8")

    def _local_table(self, path):
        return (
            "[database_disk]\n"
            'mode = "local"\n'
            f'paths = ["{path}"]\n'
            "multiple = 6\n"
            "min_free_bytes = 1\n"
        )

    def test_a_short_database_disk_skips_one_order_and_the_next_publishes(self):
        self._configure(self._local_table(self.root))
        real = batch_local.database_space_local
        seen = []

        def gate(run_directory, paths, multiple, min_free_bytes, **kwargs):
            seen.append(run_directory)
            if len(seen) == 1:
                kwargs = dict(kwargs, disk_usage=_usage(0))
            return real(run_directory, paths, multiple, min_free_bytes, **kwargs)

        graph = test_batch._two_downloadable_orders()
        with mock.patch.object(batch_local, "database_space_local", gate):
            code, stdout, stderr = self._run_production(graph)

        self.assertEqual(1, code)
        (failure,) = self._lines(stderr)
        self.assertEqual(
            ("database_insufficient_space", "AAA111"),
            (failure["reason"], failure["order_id"]),
        )
        outcome = self._results()["AAA111"]
        self.assertEqual(
            ("skipped_disk_space", "database_insufficient_space"),
            (outcome.status.value, outcome.reason.value),
        )
        space = outcome.database_space
        self.assertEqual("insufficient", space.outcome)
        run_folder = self.root / "runs" / "AAA111" / outcome.run_ts
        self.assertEqual(
            max(6 * batch_local.unpacked_bytes(run_folder), 1), space.required_bytes
        )
        self.assertEqual(0, space.measured_bytes)
        # D-256: the zip, sidecar, intake row and run folder all stay.
        self.assertTrue((self.artifacts / "Order_AAA111.zip").is_file())
        self.assertTrue((self.artifacts / "Order_AAA111.provenance.json").is_file())
        self.assertIn(("record_intake", "AAA111"), self.database.calls)
        self.assertTrue(run_folder.is_dir())
        self.assertFalse(test_batch._keep_list_only(run_folder))
        # After unpack and before staging: AAA111 was never staged.
        staged = [call[1] for call in self.database.calls if call[0] == "stage"]
        self.assertNotIn("AAA111", staged)
        # The next order passed the gate and published.
        published = self._results()["TRC001"]
        self.assertEqual("published", published.status.value)
        self.assertEqual("passed", published.database_space.outcome)
        self.assertEqual("completed_with_failures", self._lines(stdout)[-1]["result"])
        self._assert_batch_report_rows(outcome)

    def _assert_batch_report_rows(self, skipped):
        """D-263: batch.json version 2 names the mode and each order's gate
        outcome, in byte counts, with no path anywhere."""

        text = (self._report_dir() / "batch.json").read_text("utf-8")
        self.assertNotIn(str(self.root), text)
        built = json.loads(text)
        self.assertEqual(2, built["schema_version"])
        self.assertEqual(
            {"mode": "local", "kind": "free", "multiple": 6, "min_free_bytes": 1},
            built["database_free_space"],
        )
        rows = {row["order_id"]: row for row in built["orders"]}
        short = rows["AAA111"]["database_space"]
        self.assertEqual(("insufficient", "free"), (short["outcome"], short["kind"]))
        self.assertEqual(skipped.database_space.required_bytes, short["required_bytes"])
        self.assertEqual(0, short["measured_bytes"])
        ok = rows["TRC001"]["database_space"]
        self.assertEqual(("passed", "free"), (ok["outcome"], ok["kind"]))

    def test_a_dry_run_reports_every_order_as_not_reached(self):
        self._configure(self._local_table(self.root))

        code, _stdout, _stderr = self._run_production(
            test_batch._two_downloadable_orders(), "--dry-run"
        )

        self.assertEqual(0, code)
        built = self._batch_report()
        self.assertEqual("dry_run", built["mode"])
        self.assertEqual("local", built["database_free_space"]["mode"])
        self.assertNotEqual([], built["orders"])
        for row in built["orders"]:
            self.assertEqual("not_reached", row["database_space"], row["order_id"])


class LocalGateEdgeTest(_RunFolderCase):
    """D-258, D-260: every cause that cannot be measured is unmeasurable,
    never passed; one filesystem is counted once; the lowest of several wins."""

    def _gate(self, paths, usage, devices, *, run=None):
        calls = {"disk_usage": [], "device_of": []}

        def disk_usage(path):
            calls["disk_usage"].append(path)
            return usage(path)

        def device_of(path):
            calls["device_of"].append(path)
            return devices(path)

        result = batch_local.database_space_local(
            self.run if run is None else run,
            tuple(paths),
            6,
            1,
            disk_usage=disk_usage,
            device_of=device_of,
        )
        return result, calls

    def _assert_unmeasurable(self, result):
        self.assertEqual("unmeasurable", result.outcome)
        self.assertIsNone(result.measured_bytes)

    def test_a_missing_path_is_unmeasurable(self):
        result = batch_local.database_space_local(self.run, (self.root / "missing",), 6, 1)
        self._assert_unmeasurable(result)
        self.assertEqual(self.unpacked, result.unpacked_bytes)

    def test_a_missing_path_is_not_measured_at_its_nearest_ancestor(self):
        # D-258: each path is measured exactly as given.
        result, calls = self._gate(
            [self.root / "missing"],
            usage=lambda _p: mock.Mock(free=10**12),
            devices=lambda path: (_ for _ in ()).throw(FileNotFoundError()),
        )
        self._assert_unmeasurable(result)
        self.assertEqual([], calls["disk_usage"])

    def test_a_permission_error_from_the_device_lookup_is_unmeasurable(self):
        result, _calls = self._gate(
            [self.root],
            usage=lambda _p: mock.Mock(free=10**12),
            devices=lambda _p: (_ for _ in ()).throw(PermissionError()),
        )
        self._assert_unmeasurable(result)

    def test_an_oserror_from_disk_usage_is_unmeasurable(self):
        def usage(_path):
            raise OSError("statvfs failed")

        result, _calls = self._gate([self.root], usage=usage, devices=lambda _p: 1)
        self._assert_unmeasurable(result)

    def test_a_run_folder_that_cannot_be_read_is_unmeasurable(self):
        result, calls = self._gate(
            [self.root],
            usage=lambda _p: mock.Mock(free=10**12),
            devices=lambda _p: 1,
            run=self.root / "no-such-run",
        )
        self._assert_unmeasurable(result)
        self.assertIsNone(result.unpacked_bytes)
        self.assertIsNone(result.required_bytes)
        self.assertEqual([], calls["disk_usage"])

    def test_an_unreadable_entry_under_the_run_folder_is_unmeasurable(self):
        # An undercount could pass an order that does not fit, so a failed
        # read is a failure to measure, not a smaller number.
        real_scandir = batch_local.os.scandir

        def scandir(path):
            raise PermissionError()

        with mock.patch.object(batch_local.os, "scandir", scandir):
            result, _calls = self._gate(
                [self.root], usage=lambda _p: mock.Mock(free=10**12), devices=lambda _p: 1
            )
        self.assertIs(real_scandir, batch_local.os.scandir)
        self._assert_unmeasurable(result)

    def test_an_empty_path_tuple_is_unmeasurable(self):
        result, _calls = self._gate([], usage=_usage(10**12), devices=lambda _p: 1)
        self._assert_unmeasurable(result)
        self.assertEqual(self.unpacked, result.unpacked_bytes)

    def test_two_paths_on_one_device_are_measured_once(self):
        result, calls = self._gate(
            [self.root, self.root / "run"],
            usage=lambda _p: mock.Mock(free=10**12),
            devices=lambda _p: 7,
        )
        self.assertEqual("passed", result.outcome)
        self.assertEqual(1, len(calls["disk_usage"]))
        self.assertEqual(2, len(calls["device_of"]))

    def test_two_devices_measure_the_lower_free_value(self):
        free = {self.root: 10**12, self.root / "run": 10**11}
        result, calls = self._gate(
            list(free), usage=lambda path: mock.Mock(free=free[path]), devices=lambda p: len(str(p))
        )
        self.assertEqual("passed", result.outcome)
        self.assertEqual(10**11, result.measured_bytes)
        self.assertEqual(2, len(calls["disk_usage"]))

    def test_one_passing_and_one_short_path_is_insufficient(self):
        free = {self.root: 10**12, self.root / "run": 1}
        result, _calls = self._gate(
            list(free), usage=lambda path: mock.Mock(free=free[path]), devices=lambda p: len(str(p))
        )
        self.assertEqual("insufficient", result.outcome)
        self.assertEqual(1, result.measured_bytes)

    def test_a_later_unmeasurable_path_is_unmeasurable_even_after_a_short_one(self):
        def usage(path):
            if path == self.root:
                return mock.Mock(free=0)
            raise OSError("gone")

        result, _calls = self._gate(
            [self.root, self.root / "run"], usage=usage, devices=lambda p: len(str(p))
        )
        self._assert_unmeasurable(result)

    def test_every_result_holds_only_ints_none_and_closed_strings(self):
        results = [
            batch_local.database_space_local(self.run, (self.root / "missing",), 6, 1),
            batch_local.database_space_local(self.run, (), 6, 1),
            batch_local.database_space_local(self.root / "gone", (self.root,), 6, 1),
            batch_local.database_space_local(
                self.run, (self.root,), 6, 1, disk_usage=_usage(0), device_of=lambda _p: 1
            ),
            batch_local.database_space_local(
                self.run, (self.root,), 6, 1, disk_usage=_usage(10**12), device_of=lambda _p: 1
            ),
        ]
        for result in results:
            values = dataclasses.asdict(result)
            with self.subTest(outcome=result.outcome):
                self.assertIn(values.pop("outcome"), evidence._DATABASE_SPACE_OUTCOMES)
                self.assertEqual("free", values.pop("kind"))
                for name, value in values.items():
                    self.assertTrue(value is None or type(value) is int, name)
                rendered = repr(values)
                self.assertNotIn(str(self.root), rendered)


class ProductionGateFaultTest(test_batch._ProductionCase):
    """D-256, D-260: an unmeasurable path skips every order that reaches the
    gate and the batch still finishes; mode off never calls the gate."""

    def _configure(self, table):
        text = self.config_path.read_text(encoding="utf-8")
        self.assertIn(OFF_TABLE, text)
        self.config_path.write_text(text.replace(OFF_TABLE, table), encoding="utf-8")

    def _local_table(self, path):
        return (
            "[database_disk]\n"
            'mode = "local"\n'
            f'paths = ["{path}"]\n'
            "multiple = 6\n"
            "min_free_bytes = 1\n"
        )

    def _short_for(self, order_id):
        """A gate that reports no free space for one order only."""

        real = batch_local.database_space_local

        def gate(run_directory, paths, multiple, min_free_bytes, **kwargs):
            if run_directory.parent.name == order_id:
                kwargs = dict(kwargs, disk_usage=_usage(0))
            return real(run_directory, paths, multiple, min_free_bytes, **kwargs)

        return mock.patch.object(batch_local, "database_space_local", gate)

    def test_an_unmeasurable_path_skips_every_order_and_the_batch_finishes(self):
        self._configure(self._local_table(self.root / "missing"))
        graph = test_batch._two_downloadable_orders()

        code, stdout, stderr = self._run_production(graph)

        self.assertEqual(1, code)
        lines = self._lines(stderr)
        self.assertEqual(
            [("database_free_space_unmeasurable", "AAA111"), ("database_free_space_unmeasurable", "TRC001")],
            sorted((line["reason"], line["order_id"]) for line in lines),
        )
        for order_id in ("AAA111", "TRC001"):
            outcome = self._results()[order_id]
            with self.subTest(order_id=order_id):
                self.assertEqual(
                    ("skipped_disk_space", "database_free_space_unmeasurable"),
                    (outcome.status.value, outcome.reason.value),
                )
                self.assertEqual("unmeasurable", outcome.database_space.outcome)
                self.assertIsNone(outcome.database_space.measured_bytes)
        self.assertEqual([], [c for c in self.database.calls if c[0] in ("stage", "publish")])
        self.assertEqual("completed_with_failures", self._lines(stdout)[-1]["result"])

    def test_the_failure_lines_carry_no_path_or_mount_name(self):
        self._configure(self._local_table(self.root / "missing"))

        _code, _stdout, stderr = self._run_production(test_batch._two_downloadable_orders())

        self.assertNotIn(str(self.root), stderr)
        self.assertNotIn("missing", stderr)

    def test_mode_off_never_calls_the_gate(self):
        graph = test_batch._FakeGraph([test_batch._message("TRC001", test_batch.TRC001_RECEIVED)])

        def gate(*_args, **_kwargs):
            raise AssertionError("the gate must not run when mode is off")

        with mock.patch.object(batch_local, "database_space_local", gate):
            code, _stdout, _stderr = self._run_production(graph)

        self.assertEqual(0, code)
        outcome = self._results()["TRC001"]
        self.assertEqual("published", outcome.status.value)
        self.assertIsNone(outcome.database_space)

    def test_a_gate_skipped_run_folder_is_listed_as_a_leftover(self):
        # D-256 kept as written: the run folder stays, and the D-168 leftover
        # listing shows it with its size.
        self._configure(self._local_table(self.root))
        with self._short_for("AAA111"):
            self._run_production(test_batch._two_downloadable_orders())

        outcome = self._results()["AAA111"]
        listed = [
            entry
            for entry in batch_local.leftover_run_directories(self.root / "runs")
            if entry.order_id == "AAA111"
        ]
        self.assertEqual(1, len(listed))
        self.assertEqual("run", listed[0].kind)
        self.assertEqual(outcome.run_ts, listed[0].run_ts)
        self.assertGreater(listed[0].byte_count, 0)

    def test_a_gate_skip_and_a_stage_failure_both_keep_their_run_folders(self):
        failure = staging.LoadFailed(diagnostics_file="db_load_staged_layer.stderr")
        self.database.stage_errors["AAA111"] = failure
        self._configure(self._local_table(self.root))

        with self._short_for("TRC001"):
            code, _stdout, stderr = self._run_production(test_batch._two_downloadable_orders())

        self.assertEqual(1, code)
        self.assertEqual(
            {("db_load_failed", "AAA111"), ("database_insufficient_space", "TRC001")},
            {(line["reason"], line["order_id"]) for line in self._lines(stderr)},
        )
        for order_id in ("AAA111", "TRC001"):
            outcome = self._results()[order_id]
            with self.subTest(order_id=order_id):
                run_folder = self.root / "runs" / order_id / outcome.run_ts
                self.assertTrue(run_folder.is_dir())
                self.assertFalse(test_batch._keep_list_only(run_folder))


class BudgetGateTest(_RunFolderCase):
    """D-261: required = multiple x unpacked with no floor; the remainder is
    max_database_bytes - size, clamped to 0; the kind is always budget."""

    def _gate(self, size, *, ceiling=None, multiple=6):
        ceiling = 10**9 if ceiling is None else ceiling
        return batch_local.database_space_budget(
            self.run, multiple, ceiling, database_size=lambda: size
        )

    def test_required_has_no_floor(self):
        result = self._gate(0, multiple=1)
        self.assertEqual(self.unpacked, result.required_bytes)

    def test_size_plus_required_equal_to_the_ceiling_passes(self):
        required = 6 * self.unpacked
        result = self._gate(1000, ceiling=1000 + required)
        self.assertEqual("passed", result.outcome)
        self.assertEqual(required, result.measured_bytes)
        self.assertEqual(required, result.required_bytes)

    def test_one_byte_over_the_ceiling_is_insufficient(self):
        required = 6 * self.unpacked
        result = self._gate(1001, ceiling=1000 + required)
        self.assertEqual("insufficient", result.outcome)
        self.assertEqual(required - 1, result.measured_bytes)

    def test_a_size_above_the_ceiling_reports_measured_zero(self):
        result = self._gate(5000, ceiling=1000)
        self.assertEqual("insufficient", result.outcome)
        self.assertEqual(0, result.measured_bytes)

    def test_a_failed_probe_is_unmeasurable(self):
        def failing():
            raise batch_local.MeasurementFailed()

        result = batch_local.database_space_budget(
            self.run, 6, 10**9, database_size=failing
        )
        self.assertEqual("unmeasurable", result.outcome)
        self.assertIsNone(result.measured_bytes)
        self.assertEqual(self.unpacked, result.unpacked_bytes)
        self.assertEqual(6 * self.unpacked, result.required_bytes)

    def test_an_unreadable_run_folder_is_unmeasurable_and_never_probes(self):
        def never():
            raise AssertionError("the probe must not run without an unpacked size")

        result = batch_local.database_space_budget(
            self.root / "no-such-run", 6, 10**9, database_size=never
        )
        self.assertEqual("unmeasurable", result.outcome)
        self.assertEqual(
            (None, None, None),
            (result.unpacked_bytes, result.required_bytes, result.measured_bytes),
        )

    def test_the_kind_is_always_budget_never_free(self):
        for result in (
            self._gate(0),
            self._gate(5000, ceiling=1000),
            batch_local.database_space_budget(
                self.run, 6, 10**9, database_size=lambda: (_ for _ in ()).throw(batch_local.MeasurementFailed())
            ),
            batch_local.database_space_budget(
                self.root / "gone", 6, 10**9, database_size=lambda: 0
            ),
        ):
            with self.subTest(outcome=result.outcome):
                self.assertEqual("budget", result.kind)

    def test_the_result_holds_only_ints_and_closed_strings(self):
        values = dataclasses.asdict(self._gate(10))
        for name in ("unpacked_bytes", "required_bytes", "measured_bytes"):
            self.assertIs(int, type(values[name]), name)


class _FakeProbeCursor:
    """Records every execute call and answers fetchone/fetchall."""

    def __init__(self, rows):
        self.rows = rows
        self.executed = []

    def execute(self, statement, params=None):
        self.executed.append((statement, params))

    def fetchone(self):
        return self.rows[0] if self.rows else None

    def fetchall(self):
        return list(self.rows)


class AuditProbeTest(unittest.TestCase):
    """The probes are cursor-only functions in the driver-exempt audit module."""

    def test_read_database_size_sends_exactly_one_statement_and_returns_the_int(self):
        cursor = _FakeProbeCursor([(123456,)])
        self.assertEqual(123456, audit.read_database_size(cursor))
        self.assertEqual(
            [("SELECT pg_database_size(current_database())", None)], cursor.executed
        )

    def test_a_size_of_zero_is_accepted(self):
        self.assertEqual(0, audit.read_database_size(_FakeProbeCursor([(0,)])))

    def test_a_bad_database_size_raises_read_failed(self):
        for name, rows in {
            "none": [(None,)],
            "negative": [(-1,)],
            "bool": [(True,)],
            "string": [("12",)],
            "float": [(1.5,)],
            "no row": [],
            "empty row": [()],
        }.items():
            with self.subTest(name):
                with self.assertRaises(audit.ReadFailed):
                    audit.read_database_size(_FakeProbeCursor(rows))


class SystemStatsGateTest(_RunFolderCase):
    """D-262, D-260: the local rule on the server's mount, measured through an
    injected ``disk_free``. Zero rows, a failed probe and an unreadable run
    folder are unmeasurable; the kind is free."""

    def _gate(self, frees, *, multiple=6, floor=1):
        return batch_local.database_space_system_stats(
            self.run, multiple, floor, disk_free=lambda: tuple(frees)
        )

    def test_one_row_is_measured_and_the_kind_is_free(self):
        result = self._gate([10**9])
        self.assertEqual(("passed", "free", 10**9), (result.outcome, result.kind, result.measured_bytes))

    def test_two_rows_for_one_mount_measure_the_lower_free_space(self):
        result = self._gate([10**12, 5])
        self.assertEqual(5, result.measured_bytes)
        self.assertEqual("insufficient", result.outcome)

    def test_zero_rows_are_unmeasurable(self):
        result = self._gate([])
        self.assertEqual("unmeasurable", result.outcome)
        self.assertEqual("free", result.kind)
        self.assertIsNone(result.measured_bytes)
        self.assertEqual(6 * self.unpacked, result.required_bytes)

    def test_a_failed_probe_is_unmeasurable(self):
        def failing():
            raise batch_local.MeasurementFailed()

        result = batch_local.database_space_system_stats(
            self.run, 6, 1, disk_free=failing
        )
        self.assertEqual("unmeasurable", result.outcome)
        self.assertIsNone(result.measured_bytes)
        self.assertEqual(self.unpacked, result.unpacked_bytes)

    def test_required_is_the_larger_of_the_multiple_and_the_floor(self):
        self.assertEqual(6 * self.unpacked, self._gate([10**9], floor=1).required_bytes)
        self.assertEqual(10**8, self._gate([10**9], floor=10**8).required_bytes)

    def test_equal_free_space_passes_and_one_byte_short_does_not(self):
        required = 6 * self.unpacked
        self.assertEqual("passed", self._gate([required]).outcome)
        short = self._gate([required - 1])
        self.assertEqual("insufficient", short.outcome)
        self.assertEqual(required - 1, short.measured_bytes)

    def test_the_floor_dominates_a_small_order(self):
        self.assertEqual("insufficient", self._gate([10**8 - 1], floor=10**8).outcome)

    def test_an_unreadable_run_folder_is_unmeasurable_and_never_probes(self):
        def never():
            raise AssertionError("the probe must not run without an unpacked size")

        result = batch_local.database_space_system_stats(
            self.root / "no-such-run", 6, 1, disk_free=never
        )
        self.assertEqual("unmeasurable", result.outcome)
        self.assertEqual(
            (None, None, None),
            (result.unpacked_bytes, result.required_bytes, result.measured_bytes),
        )

    def test_the_result_holds_only_ints_none_and_closed_strings(self):
        for result in (self._gate([10**9]), self._gate([]), self._gate([0])):
            values = dataclasses.asdict(result)
            with self.subTest(outcome=result.outcome):
                self.assertEqual("free", values.pop("kind"))
                self.assertIn(values.pop("outcome"), evidence._DATABASE_SPACE_OUTCOMES)
                for name, value in values.items():
                    self.assertTrue(value is None or type(value) is int, name)


class DiskInfoProbeTest(unittest.TestCase):
    """D-262: ``read_disk_info`` sends one parameterised statement."""

    MOUNT = "/var/lib/postgresql"

    def test_one_parameterised_statement_filters_the_mount_and_a_zero_size(self):
        cursor = _FakeProbeCursor([(111,)])
        audit.read_disk_info(cursor, mount_point=self.MOUNT)
        ((statement, params),) = cursor.executed
        normalised = " ".join(statement.split())
        self.assertEqual(
            "SELECT free_space FROM pg_sys_disk_info() "
            "WHERE mount_point = %s AND total_space > 0",
            normalised,
        )
        self.assertEqual((self.MOUNT,), params)
        self.assertNotIn(self.MOUNT, statement)

    def test_rows_become_a_tuple_of_ints(self):
        cursor = _FakeProbeCursor([(10,), (0,), (7,)])
        self.assertEqual((10, 0, 7), audit.read_disk_info(cursor, mount_point=self.MOUNT))

    def test_no_rows_is_an_empty_tuple_not_an_error(self):
        self.assertEqual((), audit.read_disk_info(_FakeProbeCursor([]), mount_point=self.MOUNT))

    def test_a_bad_free_space_raises_read_failed(self):
        for name, rows in {
            "none": [(None,)],
            "negative": [(-1,)],
            "bool": [(True,)],
            "string": [("12",)],
            "float": [(1.5,)],
            "one good and one bad": [(10,), (None,)],
            "wide row": [(1, 2)],
        }.items():
            with self.subTest(name):
                with self.assertRaises(audit.ReadFailed):
                    audit.read_disk_info(_FakeProbeCursor(rows), mount_point=self.MOUNT)

    def test_a_mount_point_that_is_not_a_string_is_refused_before_any_statement(self):
        for bad in (None, 1, b"/a", ["/a"]):
            with self.subTest(bad=bad):
                cursor = _FakeProbeCursor([(1,)])
                with self.assertRaises(ValueError):
                    audit.read_disk_info(cursor, mount_point=bad)
                self.assertEqual([], cursor.executed)

    def test_a_driver_error_becomes_read_failed_without_its_text(self):
        import psycopg

        class Raising(_FakeProbeCursor):
            def execute(self, statement, params=None):
                raise psycopg.errors.UndefinedFunction("function pg_sys_disk_info() leaked-text")

        with self.assertRaises(audit.ReadFailed) as caught:
            audit.read_disk_info(Raising([]), mount_point=self.MOUNT)
        self.assertNotIn("leaked-text", str(caught.exception))
        self.assertNotIn(self.MOUNT, str(caught.exception))


class ProbeStatementTest(unittest.TestCase):
    """T-14-14: the probes are plain SELECTs. Nothing shells out from SQL,
    runs as a superuser or calls an untrusted-language helper."""

    def test_both_statements_are_plain_selects_with_no_shell_out(self):
        for name in ("_DATABASE_SIZE_SQL", "_DISK_INFO_SQL"):
            statement = getattr(audit, name)
            with self.subTest(name):
                self.assertTrue(statement.startswith("SELECT "))
                upper = statement.upper()
                for forbidden in ("PROGRAM", "COPY", "DBLINK", "PLPYTHON", "PLPERL", "LANGUAGE"):
                    self.assertNotIn(forbidden, upper)

    def test_the_new_modules_import_no_driver(self):
        for module in (batch_local, batch):
            source = Path(module.__file__).read_text(encoding="utf-8")
            with self.subTest(module=module.__name__):
                self.assertNotIn("import psycopg", source)
                self.assertNotIn("from psycopg", source)


class ProductionProbeWiringTest(unittest.TestCase):
    """ProductionDatabase runs each probe inside ``audit.read_transaction``
    with the LOADER password (never the reader's), and lets an audit failure
    propagate for the runtime to map."""

    def setUp(self):
        c = read_mailbox.load_database_config(test_batch.SHIPPED_CONFIG)
        connection = dict(
            host=c.host, port=c.port, dbname=c.dbname, user=c.user,
            connect_timeout_seconds=c.connect_timeout_seconds,
            statement_timeout_seconds=c.statement_timeout_seconds,
            lock_timeout_seconds=c.lock_timeout_seconds,
        )
        self.audit_policy = audit.AuditPolicy(publish_schema=c.publish_schema, **connection)
        self.database = batch.ProductionDatabase(
            staging_policy=staging.StagingPolicy(
                staging_schema=c.staging_schema, publish_schema=c.publish_schema,
                target_srid=c.target_srid, index_columns=c.index_columns, gt=c.gt,
                **connection,
            ),
            publish_policy=publish.PublishPolicy(
                staging_schema=c.staging_schema, publish_schema=c.publish_schema,
                target_srid=c.target_srid, reader_user=c.reader_user, **connection,
            ),
            audit_policy=self.audit_policy,
            loader_password=test_batch.DB_PASSWORD,
            reader_password=test_batch.READER_PASSWORD,
            fingerprint_hex_chars=16,
        )
        self.opened = []
        self.cursor = object()

    def _transaction(self):
        @contextlib.contextmanager
        def transaction(policy, password):
            self.opened.append((policy, password))
            yield self.cursor

        return transaction

    def test_database_size_reads_over_the_loader_connection(self):
        seen = []
        with mock.patch.object(audit, "read_transaction", self._transaction()), mock.patch.object(
            audit, "read_database_size", lambda cursor: seen.append(cursor) or 42
        ):
            self.assertEqual(42, self.database.database_size())
        self.assertEqual([(self.audit_policy, test_batch.DB_PASSWORD)], self.opened)
        self.assertEqual([self.cursor], seen)

    def test_disk_free_reads_over_the_loader_connection_for_the_mount(self):
        seen = []
        with mock.patch.object(audit, "read_transaction", self._transaction()), mock.patch.object(
            audit, "read_disk_info", lambda cursor, *, mount_point: seen.append(mount_point) or (7, 9)
        ):
            self.assertEqual((7, 9), self.database.disk_free("/srv/x"))
        self.assertEqual([(self.audit_policy, test_batch.DB_PASSWORD)], self.opened)
        self.assertEqual(["/srv/x"], seen)

    def test_an_audit_failure_propagates_unchanged(self):
        def failing(_cursor, **_kwargs):
            raise audit.PrivilegeDenied()

        with mock.patch.object(audit, "read_transaction", self._transaction()):
            with mock.patch.object(audit, "read_database_size", failing):
                with self.assertRaises(audit.PrivilegeDenied):
                    self.database.database_size()
            with mock.patch.object(audit, "read_disk_info", failing):
                with self.assertRaises(audit.PrivilegeDenied):
                    self.database.disk_free("/srv/x")


class ProbeDatabase(test_batch.FakeDatabase):
    """FakeDatabase plus the two remote probes. ``sizes`` and ``frees`` are
    consumed one entry per call (the last repeats); an exception raises."""

    def __init__(self):
        super().__init__()
        self.sizes = [0]
        self.frees = [()]

    @staticmethod
    def _next(queue):
        value = queue.pop(0) if len(queue) > 1 else queue[0]
        if isinstance(value, BaseException):
            raise value
        return value

    def database_size(self):
        self.calls.append(("database_size",))
        return self._next(self.sizes)

    def disk_free(self, mount_point):
        self.calls.append(("disk_free", mount_point))
        return self._next(self.frees)


BUDGET_CEILING = 10**9


class _RemoteProductionCase(test_batch._ProductionCase):
    def setUp(self):
        super().setUp()
        self.database = ProbeDatabase()

    def _configure(self, table):
        text = self.config_path.read_text(encoding="utf-8")
        self.assertIn(OFF_TABLE, text)
        self.config_path.write_text(text.replace(OFF_TABLE, table), encoding="utf-8")

    def _run_folder(self, order_id):
        return self.root / "runs" / order_id / self._results()[order_id].run_ts


class ProductionBudgetTest(_RemoteProductionCase):
    """D-261, D-260: budget mode through the REAL production runtime."""

    def _budget_table(self, multiple=6, ceiling=BUDGET_CEILING):
        return (
            "[database_disk]\n"
            'mode = "budget"\n'
            f"multiple = {multiple}\n"
            f"max_database_bytes = {ceiling}\n"
        )

    def test_a_database_over_its_budget_skips_one_order_and_the_next_publishes(self):
        self._configure(self._budget_table())
        # AAA111: one byte of headroom left; TRC001: an empty database.
        self.database.sizes = [BUDGET_CEILING - 1, 0]

        code, stdout, stderr = self._run_production(test_batch._two_downloadable_orders())

        self.assertEqual(1, code)
        (failure,) = self._lines(stderr)
        self.assertEqual(
            ("database_insufficient_space", "AAA111"),
            (failure["reason"], failure["order_id"]),
        )
        outcome = self._results()["AAA111"]
        self.assertEqual(
            ("skipped_disk_space", "database_insufficient_space"),
            (outcome.status.value, outcome.reason.value),
        )
        space = outcome.database_space
        self.assertEqual(("insufficient", "budget"), (space.outcome, space.kind))
        run_folder = self._run_folder("AAA111")
        self.assertEqual(6 * batch_local.unpacked_bytes(run_folder), space.required_bytes)
        self.assertEqual(1, space.measured_bytes)
        # D-256: the zip, sidecar and run folder stay.
        self.assertTrue((self.artifacts / "Order_AAA111.zip").is_file())
        self.assertTrue((self.artifacts / "Order_AAA111.provenance.json").is_file())
        self.assertTrue(run_folder.is_dir())
        staged = [call[1] for call in self.database.calls if call[0] == "stage"]
        self.assertNotIn("AAA111", staged)
        published = self._results()["TRC001"]
        self.assertEqual("published", published.status.value)
        self.assertEqual(("passed", "budget"), (published.database_space.outcome, published.database_space.kind))
        self.assertEqual("completed_with_failures", self._lines(stdout)[-1]["result"])
        built = self._batch_report()
        self.assertEqual(
            {"mode": "budget", "kind": "budget", "multiple": 6,
             "max_database_bytes": BUDGET_CEILING},
            built["database_free_space"],
        )
        row = {r["order_id"]: r for r in built["orders"]}["AAA111"]["database_space"]
        self.assertEqual(("insufficient", "budget"), (row["outcome"], row["kind"]))
        self.assertEqual(space.required_bytes, row["required_bytes"])
        self.assertEqual(1, row["measured_bytes"])

    def test_a_probe_failure_skips_every_order_as_unmeasurable(self):
        self._configure(self._budget_table())
        self.database.sizes = [audit.ReadFailed()]

        code, stdout, stderr = self._run_production(test_batch._two_downloadable_orders())

        self.assertEqual(1, code)
        self.assertEqual(
            [
                ("database_free_space_unmeasurable", "AAA111"),
                ("database_free_space_unmeasurable", "TRC001"),
            ],
            sorted((line["reason"], line["order_id"]) for line in self._lines(stderr)),
        )
        self.assertNotIn("db_audit_read_failed", stderr)
        for order_id in ("AAA111", "TRC001"):
            outcome = self._results()[order_id]
            with self.subTest(order_id=order_id):
                self.assertEqual("skipped_disk_space", outcome.status.value)
                self.assertEqual("unmeasurable", outcome.database_space.outcome)
                self.assertEqual("budget", outcome.database_space.kind)
                self.assertIsNone(outcome.database_space.measured_bytes)
        self.assertEqual([], [c for c in self.database.calls if c[0] in ("stage", "publish")])

    def _assert_unmeasurable_for(self, error):
        self._configure(self._budget_table())
        self.database.sizes = [error]
        graph = test_batch._FakeGraph(
            [test_batch._message("TRC001", test_batch.TRC001_RECEIVED)]
        )
        _code, _stdout, stderr = self._run_production(graph)
        for leaked in ("db_audit_read_failed", "db_connection_failed", "db_audit_privilege_denied"):
            self.assertNotIn(leaked, stderr)
        outcome = self._results()["TRC001"]
        self.assertEqual("database_free_space_unmeasurable", outcome.reason.value)
        self.assertEqual("unmeasurable", outcome.database_space.outcome)
        self.assertEqual([], [c for c in self.database.calls if c[0] == "stage"])

    def test_a_connection_failure_is_unmeasurable(self):
        self._assert_unmeasurable_for(audit.ConnectionFailed())

    def test_a_privilege_denial_is_unmeasurable(self):
        self._assert_unmeasurable_for(audit.PrivilegeDenied())

    def test_a_malformed_value_is_unmeasurable(self):
        self._assert_unmeasurable_for(ValueError("malformed"))

    def test_a_generous_budget_publishes_both_orders(self):
        self._configure(self._budget_table(ceiling=BUDGET_CEILING))
        self.database.sizes = [0]

        code, stdout, stderr = self._run_production(test_batch._two_downloadable_orders())

        self.assertEqual(0, code)
        self.assertEqual("", stderr)
        for order_id in ("AAA111", "TRC001"):
            outcome = self._results()[order_id]
            with self.subTest(order_id=order_id):
                self.assertEqual("published", outcome.status.value)
                self.assertEqual(
                    ("passed", "budget"),
                    (outcome.database_space.outcome, outcome.database_space.kind),
                )

    def test_the_budget_mode_never_asks_for_a_mount_row(self):
        self._configure(self._budget_table())
        self._run_production(test_batch._two_downloadable_orders())
        self.assertEqual([], [c for c in self.database.calls if c[0] == "disk_free"])
        self.assertNotEqual([], [c for c in self.database.calls if c[0] == "database_size"])


class LiveDatabaseSizeTest(unittest.TestCase):
    """Read only: skips without a dev DSN (D-261)."""

    def test_the_real_database_size_is_a_positive_int(self):
        dsn = os.environ.get("VICMAP_TEST_POSTGRES_DSN")
        if not dsn:
            self.skipTest("VICMAP_TEST_POSTGRES_DSN unset -- live check skipped, not failed")
        try:
            import psycopg
        except ImportError:
            self.skipTest("no psycopg installed -- live check skipped")
        try:
            connection = psycopg.connect(dsn, connect_timeout=2)
        except Exception as exc:  # noqa: BLE001 -- any connect failure just skips
            self.skipTest(f"no reachable PostgreSQL connection: {exc}")
        try:
            connection.read_only = True
            with connection.cursor() as cursor:
                size = audit.read_database_size(cursor)
            connection.rollback()
        finally:
            connection.close()
        self.assertIs(int, type(size))
        self.assertGreater(size, 0)


class ProductionSystemStatsTest(_RemoteProductionCase):
    """D-262, D-260: system_stats mode through the REAL production runtime."""

    MOUNT = "/srv/uniquemountname"

    def _table(self, multiple=6, floor=1):
        return (
            "[database_disk]\n"
            'mode = "system_stats"\n'
            f'mount_point = "{self.MOUNT}"\n'
            f"multiple = {multiple}\n"
            f"min_free_bytes = {floor}\n"
        )

    def _all_output(self, stdout, stderr):
        results = [
            dataclasses.asdict(outcome.database_space)
            for outcome in self._results().values()
            if outcome.database_space is not None
        ]
        return stdout + stderr + repr(results) + repr([vars(o) for o in self._results().values()])

    def test_the_configured_mount_point_reaches_the_probe(self):
        self._configure(self._table())
        self.database.frees = [(10**12,)]
        self._run_production(test_batch._two_downloadable_orders())
        mounts = {call[1] for call in self.database.calls if call[0] == "disk_free"}
        self.assertEqual({self.MOUNT}, mounts)
        self.assertEqual([], [c for c in self.database.calls if c[0] == "database_size"])

    def test_an_empty_result_skips_both_orders_as_unmeasurable(self):
        self._configure(self._table())
        self.database.frees = [()]

        code, stdout, stderr = self._run_production(test_batch._two_downloadable_orders())

        self.assertEqual(1, code)
        self.assertEqual(
            [
                ("database_free_space_unmeasurable", "AAA111"),
                ("database_free_space_unmeasurable", "TRC001"),
            ],
            sorted((line["reason"], line["order_id"]) for line in self._lines(stderr)),
        )
        for order_id in ("AAA111", "TRC001"):
            outcome = self._results()[order_id]
            with self.subTest(order_id=order_id):
                self.assertEqual("skipped_disk_space", outcome.status.value)
                self.assertEqual(
                    ("unmeasurable", "free"),
                    (outcome.database_space.outcome, outcome.database_space.kind),
                )
        self.assertEqual([], [c for c in self.database.calls if c[0] in ("stage", "publish")])

    def test_a_single_small_value_skips_one_order_as_insufficient_with_kind_free(self):
        self._configure(self._table())
        self.database.frees = [(1,), (10**12,)]

        code, stdout, stderr = self._run_production(test_batch._two_downloadable_orders())

        self.assertEqual(1, code)
        (failure,) = self._lines(stderr)
        self.assertEqual(
            ("database_insufficient_space", "AAA111"),
            (failure["reason"], failure["order_id"]),
        )
        space = self._results()["AAA111"].database_space
        self.assertEqual(("insufficient", "free", 1), (space.outcome, space.kind, space.measured_bytes))
        self.assertEqual(
            max(6 * batch_local.unpacked_bytes(self._run_folder("AAA111")), 1),
            space.required_bytes,
        )
        published = self._results()["TRC001"]
        self.assertEqual("published", published.status.value)
        self.assertEqual(("passed", "free"), (published.database_space.outcome, published.database_space.kind))

    def _assert_unmeasurable_for(self, error):
        self._configure(self._table())
        self.database.frees = [error]
        graph = test_batch._FakeGraph(
            [test_batch._message("TRC001", test_batch.TRC001_RECEIVED)]
        )
        _code, stdout, stderr = self._run_production(graph)
        for leaked in ("db_audit_read_failed", "db_connection_failed", "db_audit_privilege_denied"):
            self.assertNotIn(leaked, stderr)
        outcome = self._results()["TRC001"]
        self.assertEqual("database_free_space_unmeasurable", outcome.reason.value)
        self.assertEqual("unmeasurable", outcome.database_space.outcome)
        self.assertEqual([], [c for c in self.database.calls if c[0] == "stage"])
        self.assertNotIn(self.MOUNT, self._all_output(stdout, stderr))

    def test_a_read_failure_is_unmeasurable(self):
        self._assert_unmeasurable_for(audit.ReadFailed())

    def test_a_connection_failure_is_unmeasurable(self):
        self._assert_unmeasurable_for(audit.ConnectionFailed())

    def test_a_privilege_denial_is_unmeasurable(self):
        self._assert_unmeasurable_for(audit.PrivilegeDenied())

    def test_a_malformed_value_is_unmeasurable(self):
        self._assert_unmeasurable_for(ValueError("malformed"))

    def test_a_generous_value_publishes_both_orders(self):
        self._configure(self._table())
        self.database.frees = [(10**12,)]

        code, stdout, stderr = self._run_production(test_batch._two_downloadable_orders())

        self.assertEqual(0, code)
        self.assertEqual("", stderr)
        for order_id in ("AAA111", "TRC001"):
            outcome = self._results()[order_id]
            with self.subTest(order_id=order_id):
                self.assertEqual("published", outcome.status.value)
                self.assertEqual(
                    ("passed", "free"),
                    (outcome.database_space.outcome, outcome.database_space.kind),
                )

    def test_the_mount_point_appears_in_no_failure_line_and_no_result(self):
        self._configure(self._table())
        self.database.frees = [(1,), ()]

        _code, stdout, stderr = self._run_production(test_batch._two_downloadable_orders())

        self.assertNotEqual("", stderr)
        self.assertNotIn(self.MOUNT, self._all_output(stdout, stderr))
        self.assertNotIn("uniquemountname", self._all_output(stdout, stderr))


class LiveDiskInfoTest(unittest.TestCase):
    """Read only: skips without a dev DSN. The dev database has no
    system_stats (RESEARCH Spike 4), so the probe raises ReadFailed, which is
    the unmeasurable path; where the extension exists it returns ints."""

    def test_the_probe_is_closed_on_a_real_server(self):
        dsn = os.environ.get("VICMAP_TEST_POSTGRES_DSN")
        if not dsn:
            self.skipTest("VICMAP_TEST_POSTGRES_DSN unset -- live check skipped, not failed")
        try:
            import psycopg
        except ImportError:
            self.skipTest("no psycopg installed -- live check skipped")
        try:
            connection = psycopg.connect(dsn, connect_timeout=2)
        except Exception as exc:  # noqa: BLE001 -- any connect failure just skips
            self.skipTest(f"no reachable PostgreSQL connection: {exc}")
        try:
            connection.read_only = True
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT EXISTS (SELECT 1 FROM pg_extension WHERE extname = 'system_stats')"
                )
                installed = cursor.fetchone()[0]
            connection.rollback()
            with connection.cursor() as cursor:
                try:
                    result = audit.read_disk_info(cursor, mount_point="/")
                except audit.ReadFailed:
                    result = None
            connection.rollback()
        finally:
            connection.close()
        if installed:
            # Granted or not, the probe is either closed or returns ints.
            self.assertTrue(result is None or all(type(v) is int for v in result))
        else:
            self.assertIsNone(result)


if __name__ == "__main__":
    unittest.main()


class ModeKindInvariantTest(unittest.TestCase):
    """D-263, assumption-delta: every mode the loader accepts round-trips to
    its report kind, and a mode the report does not know aborts assembly, so a
    later phase cannot reintroduce the single-mode assumption silently."""

    # Each mode's exact keys, written into the shipped config's section.
    TABLES = {
        "off": ('mode = "off"\n', "not_checked"),
        "local": (
            'mode = "local"\npaths = ["/tmp"]\nmultiple = 6\nmin_free_bytes = 1\n',
            "free",
        ),
        "system_stats": (
            'mode = "system_stats"\nmount_point = "/var/lib/postgresql"\n'
            "multiple = 6\nmin_free_bytes = 1\n",
            "free",
        ),
        "budget": (
            'mode = "budget"\nmultiple = 6\nmax_database_bytes = 1000000\n',
            "budget",
        ),
    }

    def _report_for(self, mode):
        body, _kind = self.TABLES[mode]
        holder = tempfile.TemporaryDirectory()
        self.addCleanup(holder.cleanup)
        path = Path(holder.name) / "vicmap.toml"
        text = test_batch.SHIPPED_CONFIG.read_text(encoding="utf-8")
        self.assertIn(OFF_TABLE, text)
        path.write_text(
            text.replace(OFF_TABLE, "[database_disk]\n" + body), encoding="utf-8"
        )
        config = batch.load_database_disk_config(path)
        self.assertEqual(mode, config.mode)
        scan = test_batch_report._Scan()
        return test_batch_report._assemble(
            scan, database_free_space=batch._database_free_space(config)
        )

    def test_every_mode_round_trips_to_its_report_kind(self):
        for mode, (_body, kind) in self.TABLES.items():
            with self.subTest(mode=mode):
                built = self._report_for(mode)
                self.assertEqual(mode, built["database_free_space"]["mode"])
                self.assertEqual(kind, built["database_free_space"]["kind"])

    def test_the_report_holds_neither_a_path_nor_a_mount_point(self):
        for mode in self.TABLES:
            with self.subTest(mode=mode):
                text = json.dumps(self._report_for(mode)["database_free_space"])
                self.assertNotIn("/", text)

    def test_an_unknown_mode_aborts_assembly(self):
        from vicmap_acquire import report

        with self.assertRaises(ValueError):
            test_batch_report._assemble(
                test_batch_report._Scan(),
                database_free_space=report.DatabaseFreeSpace(mode="remote", multiple=6),
            )
