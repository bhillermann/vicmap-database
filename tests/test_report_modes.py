"""Report files are created 0640 whatever the umask (D-232, makes D-222 achievable).

Operators in the service group read ``reports/`` without sudo, so the three
report writers set the mode explicitly instead of inheriting mkstemp's 0600 or
the process umask. Lock files and download temp files are out of scope and keep
their own 0600 pins in their own test modules.
"""

from __future__ import annotations

import os
import stat
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from vicmap_acquire import report

REFERENCE_TIME = datetime(2026, 12, 10, 1, 2, 3, tzinfo=timezone.utc)
SMALL_REPORT = {"schema_version": 1, "orders": []}


class ReportFileModeTest(unittest.TestCase):
    def setUp(self) -> None:
        holder = tempfile.TemporaryDirectory()
        self.addCleanup(holder.cleanup)
        self.root = Path(holder.name) / "reports"

    def _write_all(self) -> list[Path]:
        inventory = report.write_inventory_report(
            self.root, SMALL_REPORT, reference_time=REFERENCE_TIME
        )
        directory = inventory.parent
        batch = report.write_batch_report(directory, SMALL_REPORT)
        completion = report.write_completion_report(directory, SMALL_REPORT)
        return [inventory, batch, completion]

    def _assert_all_0640(self, umask: int) -> None:
        previous = os.umask(umask)
        try:
            paths = self._write_all()
        finally:
            os.umask(previous)
        self.assertEqual(
            ["inventory.json", "batch.json", "completion.json"],
            [path.name for path in paths],
        )
        for path in paths:
            with self.subTest(file=path.name, umask=oct(umask)):
                self.assertEqual(0o640, stat.S_IMODE(path.stat().st_mode))

    def test_the_constant_is_the_contract(self):
        self.assertEqual(0o640, report.REPORT_FILE_MODE)

    def test_every_report_file_is_0640_under_a_permissive_umask(self):
        self._assert_all_0640(0o000)

    def test_every_report_file_is_0640_under_a_strict_umask(self):
        self._assert_all_0640(0o077)

    def test_no_temp_file_is_left_beside_the_reports(self):
        paths = self._write_all()

        self.assertEqual(
            sorted(path.name for path in paths),
            sorted(path.name for path in paths[0].parent.iterdir()),
        )


if __name__ == "__main__":
    unittest.main()
