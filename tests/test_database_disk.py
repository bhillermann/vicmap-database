"""14-01: the database disk gate, local mode (DISK-01, DISK-03).

``LocalGateTest`` and ``LocalGateEdgeTest`` exercise the pure
``batch_local.database_space_local`` with an injected ``disk_usage`` and
``device_of``. ``ProductionGateTracerTest`` and ``ProductionGateFaultTest`` run
the REAL production runtime (``run_baseline.main`` over
``batch.production_runtime``) with a fake Inbox, a fake download session and
the fake database facade of tests/test_batch.py, switching the copied
``vicmap.toml`` to ``[database_disk] mode = "local"``.

Every gate result carries byte counts and closed strings only (T-14-03).
"""

from __future__ import annotations

import dataclasses
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from vicmap_acquire import batch_local, evidence, staging

from tests import test_batch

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


if __name__ == "__main__":
    unittest.main()
