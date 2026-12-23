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

from vicmap_acquire import batch_local, evidence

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


if __name__ == "__main__":
    unittest.main()
