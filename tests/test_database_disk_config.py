"""14-01: the ``[database_disk]`` loader and its scheduled preflight (D-259, D-260).

The table is optional. Absent or ``mode = "off"`` runs no gate; ``mode =
"local"`` takes exactly ``paths``, ``multiple`` and ``min_free_bytes``. Paths
are validated by shape only: a path that does not exist still loads, because
a missing path must become a per-order ``database_free_space_unmeasurable``
skip, not a refusal to load (D-260). Every fault is ``config_invalid``.
Temp files only; the tracked ``vicmap.toml`` is read, never written.
"""

from __future__ import annotations

import shutil
import tempfile
import tomllib
import unittest
from pathlib import Path

from vicmap_acquire import scheduled
from vicmap_acquire.config import (
    AcquisitionFailure,
    DatabaseDiskConfig,
    load_batch_config,
    load_config,
    load_database_disk_config,
    load_inventory_config,
)

PROJECT = Path(__file__).resolve().parent.parent
SHIPPED_CONFIG = PROJECT / "vicmap.toml"
SHIPPED = SHIPPED_CONFIG.read_text(encoding="utf-8")
OFF_TABLE = '[database_disk]\nmode = "off"\n'

LOCAL = (
    "[database_disk]\n"
    'mode = "local"\n'
    'paths = ["/var/lib/postgresql"]\n'
    "multiple = 6\n"
    "min_free_bytes = 21474836480\n"
)


BUDGET = (
    "[database_disk]\n"
    'mode = "budget"\n'
    "multiple = 6\n"
    "max_database_bytes = 214748364800\n"
)


def _budget(**overrides) -> str:
    """The budget table with one line replaced by ``key = raw toml``."""

    lines = {"mode": '"budget"', "multiple": "6", "max_database_bytes": "214748364800"}
    lines.update(overrides)
    return "[database_disk]\n" + "".join(
        f"{key} = {value}\n" for key, value in lines.items() if value is not None
    )


SYSTEM_STATS = (
    "[database_disk]\n"
    'mode = "system_stats"\n'
    'mount_point = "/var/lib/postgresql"\n'
    "multiple = 6\n"
    "min_free_bytes = 21474836480\n"
)


def _system_stats(**overrides) -> str:
    """The system_stats table with one line replaced by ``key = raw toml``."""

    lines = {
        "mode": '"system_stats"',
        "mount_point": '"/var/lib/postgresql"',
        "multiple": "6",
        "min_free_bytes": "21474836480",
    }
    lines.update(overrides)
    return "[database_disk]\n" + "".join(
        f"{key} = {value}\n" for key, value in lines.items() if value is not None
    )


def _local(**overrides) -> str:
    """The local table with one line replaced by ``key = raw toml``."""

    lines = {
        "mode": '"local"',
        "paths": '["/var/lib/postgresql"]',
        "multiple": "6",
        "min_free_bytes": "21474836480",
    }
    lines.update(overrides)
    return "[database_disk]\n" + "".join(
        f"{key} = {value}\n" for key, value in lines.items() if value is not None
    )


class _ConfigCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)

    def write(self, table: str | None) -> Path:
        """The shipped config with its [database_disk] table replaced by
        ``table``; ``None`` removes the table."""

        self.assertIn(OFF_TABLE, SHIPPED)
        text = SHIPPED.replace(OFF_TABLE, "" if table is None else table + "\n")
        path = self.root / "vicmap.toml"
        path.write_text(text, encoding="utf-8")
        return path


class LoaderShapeTest(_ConfigCase):
    def test_the_shipped_file_loads_as_mode_off(self):
        self.assertEqual(DatabaseDiskConfig(mode="off"), load_database_disk_config(SHIPPED_CONFIG))

    def test_an_absent_table_loads_as_mode_off(self):
        path = self.write(None)
        self.assertNotIn("database_disk", tomllib.loads(path.read_text(encoding="utf-8")))
        self.assertEqual(DatabaseDiskConfig(mode="off"), load_database_disk_config(path))

    def test_a_local_table_returns_typed_values(self):
        config = load_database_disk_config(self.write(LOCAL))
        self.assertEqual("local", config.mode)
        self.assertEqual((Path("/var/lib/postgresql"),), config.paths)
        self.assertIs(int, type(config.multiple))
        self.assertEqual(6, config.multiple)
        self.assertIs(int, type(config.min_free_bytes))
        self.assertEqual(21474836480, config.min_free_bytes)

    def test_several_paths_keep_their_order(self):
        config = load_database_disk_config(self.write(_local(paths='["/b", "/a"]')))
        self.assertEqual((Path("/b"), Path("/a")), config.paths)

    def test_the_root_path_alone_is_allowed(self):
        config = load_database_disk_config(self.write(_local(paths='["/"]')))
        self.assertEqual((Path("/"),), config.paths)

    def test_a_path_that_does_not_exist_still_loads(self):
        # D-260: no existence check; the gate reports it per order.
        missing = self.root / "no" / "such" / "directory"
        self.assertFalse(missing.exists())
        config = load_database_disk_config(self.write(_local(paths=f'["{missing}"]')))
        self.assertEqual((missing,), config.paths)

    def test_the_bounds_are_inclusive(self):
        for multiple, floor in ((1, 1), (100, 1024**5)):
            with self.subTest(multiple=multiple, floor=floor):
                config = load_database_disk_config(
                    self.write(_local(multiple=str(multiple), min_free_bytes=str(floor)))
                )
                self.assertEqual((multiple, floor), (config.multiple, config.min_free_bytes))


class BudgetLoaderTest(_ConfigCase):
    """D-261: budget takes exactly mode, multiple and max_database_bytes."""

    def test_a_budget_table_returns_typed_values(self):
        config = load_database_disk_config(self.write(BUDGET))
        self.assertEqual("budget", config.mode)
        self.assertEqual(6, config.multiple)
        self.assertIs(int, type(config.max_database_bytes))
        self.assertEqual(214748364800, config.max_database_bytes)
        self.assertEqual((), config.paths)
        self.assertIsNone(config.min_free_bytes)

    def test_the_budget_bounds_are_inclusive(self):
        for ceiling in (1, 1024**5):
            with self.subTest(ceiling=ceiling):
                config = load_database_disk_config(
                    self.write(_budget(max_database_bytes=str(ceiling)))
                )
                self.assertEqual(ceiling, config.max_database_bytes)

    def test_every_budget_fault_is_config_invalid(self):
        for name, table in {
            "budget plus min_free_bytes": _budget(min_free_bytes="1"),
            "budget plus paths": _budget(paths='["/a"]'),
            "budget missing max_database_bytes": _budget(max_database_bytes=None),
            "budget missing multiple": _budget(multiple=None),
            "ceiling 0": _budget(max_database_bytes="0"),
            "ceiling over a pebibyte": _budget(max_database_bytes=str(1024**5 + 1)),
            "ceiling string": _budget(max_database_bytes='"1"'),
            "ceiling true": _budget(max_database_bytes="true"),
            "ceiling float": _budget(max_database_bytes="1.0"),
            "multiple 0": _budget(multiple="0"),
            "multiple 101": _budget(multiple="101"),
            "local plus max_database_bytes": _local(max_database_bytes="1"),
            "off plus max_database_bytes": '[database_disk]\nmode = "off"\nmax_database_bytes = 1\n',
        }.items():
            with self.subTest(name):
                with self.assertRaises(AcquisitionFailure) as caught:
                    load_database_disk_config(self.write(table))
                self.assertEqual("config_invalid", caught.exception.code)


class SystemStatsLoaderTest(_ConfigCase):
    """D-262: system_stats takes mode, mount_point, multiple, min_free_bytes."""

    def test_a_system_stats_table_returns_typed_values(self):
        config = load_database_disk_config(self.write(SYSTEM_STATS))
        self.assertEqual("system_stats", config.mode)
        self.assertEqual("/var/lib/postgresql", config.mount_point)
        self.assertIs(str, type(config.mount_point))
        self.assertEqual((6, 21474836480), (config.multiple, config.min_free_bytes))
        self.assertEqual((), config.paths)
        self.assertIsNone(config.max_database_bytes)

    def test_the_root_mount_point_is_allowed(self):
        config = load_database_disk_config(self.write(_system_stats(mount_point='"/"')))
        self.assertEqual("/", config.mount_point)

    def test_a_mount_point_that_does_not_exist_here_still_loads(self):
        # It names a mount on the remote server; nothing here checks it.
        path = "/no/such/mount/on/this/host"
        self.assertFalse(Path(path).exists())
        config = load_database_disk_config(self.write(_system_stats(mount_point=f'"{path}"')))
        self.assertEqual(path, config.mount_point)

    def test_the_bounds_are_inclusive(self):
        for multiple, floor in ((1, 1), (100, 1024**5)):
            with self.subTest(multiple=multiple, floor=floor):
                config = load_database_disk_config(
                    self.write(_system_stats(multiple=str(multiple), min_free_bytes=str(floor)))
                )
                self.assertEqual((multiple, floor), (config.multiple, config.min_free_bytes))

    def test_every_system_stats_fault_is_config_invalid(self):
        for name, table in {
            "missing mount_point": _system_stats(mount_point=None),
            "missing multiple": _system_stats(multiple=None),
            "missing min_free_bytes": _system_stats(min_free_bytes=None),
            "list mount_point": _system_stats(mount_point='["/a"]'),
            "integer mount_point": _system_stats(mount_point="1"),
            "relative mount_point": _system_stats(mount_point='"relative"'),
            "trailing slash": _system_stats(mount_point='"/a/"'),
            "dot dot component": _system_stats(mount_point='"/a/../b"'),
            "dot component": _system_stats(mount_point='"/a/./b"'),
            "doubled slash": _system_stats(mount_point='"//a"'),
            "blank mount_point": _system_stats(mount_point='""'),
            "mount_point with an edge space": _system_stats(mount_point='" /a"'),
            "system_stats plus paths": _system_stats(paths='["/a"]'),
            "system_stats plus max_database_bytes": _system_stats(max_database_bytes="1"),
            "budget plus mount_point": _budget(mount_point='"/a"'),
            "local plus mount_point": _local(mount_point='"/a"'),
            "multiple 0": _system_stats(multiple="0"),
            "min_free_bytes 0": _system_stats(min_free_bytes="0"),
        }.items():
            with self.subTest(name):
                with self.assertRaises(AcquisitionFailure) as caught:
                    load_database_disk_config(self.write(table))
                self.assertEqual("config_invalid", caught.exception.code)

    def test_the_failure_carries_no_mount_point(self):
        path = self.write(_system_stats(mount_point='"/secret/mount/a/"'))
        with self.assertRaises(AcquisitionFailure) as caught:
            load_database_disk_config(path)
        self.assertNotIn("secret", str(caught.exception))


class LoaderFaultTest(_ConfigCase):
    FAULTS = {
        "unknown mode": '[database_disk]\nmode = "remote"\n',
        "mode true": "[database_disk]\nmode = true\n",
        "mode 1": "[database_disk]\nmode = 1\n",
        "mode missing": "[database_disk]\n",
        "off plus paths": '[database_disk]\nmode = "off"\npaths = ["/a"]\n',
        "local missing min_free_bytes": _local(min_free_bytes=None),
        "local missing paths": _local(paths=None),
        "local missing multiple": _local(multiple=None),
        "local plus an extra key": _local(extra="1"),
        "multiple 0": _local(multiple="0"),
        "multiple 101": _local(multiple="101"),
        "multiple 5.0": _local(multiple="5.0"),
        "multiple string": _local(multiple='"5"'),
        "multiple true": _local(multiple="true"),
        "min_free_bytes 0": _local(min_free_bytes="0"),
        "min_free_bytes over a pebibyte": _local(min_free_bytes=str(1024**5 + 1)),
        "min_free_bytes string": _local(min_free_bytes='"1"'),
        "paths empty": _local(paths="[]"),
        "paths not a list": _local(paths='"/a"'),
        "relative path": _local(paths='["relative/path"]'),
        "dot component": _local(paths='["/a/./b"]'),
        "dot dot component": _local(paths='["/a/../b"]'),
        "doubled slash": _local(paths='["//a"]'),
        "trailing slash": _local(paths='["/a/"]'),
        "blank path": _local(paths='[""]'),
        "path with edge space": _local(paths='[" /a"]'),
        "non-string path": _local(paths="[1]"),
        "duplicate path": _local(paths='["/a", "/a"]'),
        "array of tables": '[[database_disk]]\nmode = "off"\n',
    }

    def test_every_malformed_section_is_config_invalid(self):
        for name, table in self.FAULTS.items():
            with self.subTest(name):
                path = self.write(table)
                with self.assertRaises(AcquisitionFailure) as caught:
                    load_database_disk_config(path)
                self.assertEqual("config_invalid", caught.exception.code)

    def test_a_missing_file_is_config_invalid(self):
        with self.assertRaises(AcquisitionFailure) as caught:
            load_database_disk_config(self.root / "absent.toml")
        self.assertEqual("config_invalid", caught.exception.code)

    def test_the_failure_carries_no_path(self):
        path = self.write(_local(paths='["/secret/mount/name", "/secret/mount/name"]'))
        with self.assertRaises(AcquisitionFailure) as caught:
            load_database_disk_config(path)
        self.assertNotIn("secret", str(caught.exception))


class OtherLoadersTest(_ConfigCase):
    def test_every_other_loader_still_loads_a_file_holding_a_local_section(self):
        path = self.write(LOCAL)
        for loader in (load_config, load_inventory_config, load_batch_config):
            with self.subTest(loader=loader.__name__):
                loader(path)

    def test_every_other_loader_is_equal_with_and_without_the_table(self):
        with_table = self.write(LOCAL)
        without = self.root / "without.toml"
        shutil.copyfile(self.write(None), without)
        for loader in (load_config, load_inventory_config, load_batch_config):
            with self.subTest(loader=loader.__name__):
                self.assertEqual(loader(with_table), loader(without))


class PreflightTest(_ConfigCase):
    """D-259: a bad section is config_invalid before any lock or secret read."""

    ENVIRON = {name: f"fake-{name.lower()}" for name in scheduled.REQUIRED_SECRET_ENV_VARS}

    def test_a_valid_local_section_passes_preflight(self):
        scheduled.preflight(self.write(LOCAL), self.ENVIRON)

    def test_the_shipped_off_table_passes_preflight(self):
        scheduled.preflight(self.write(OFF_TABLE), self.ENVIRON)

    def test_a_bad_section_fails_preflight_as_config_invalid(self):
        for name in ("unknown mode", "off plus paths", "multiple 0", "relative path"):
            with self.subTest(name):
                path = self.write(LoaderFaultTest.FAULTS[name])
                with self.assertRaises(scheduled.PreflightFailed) as caught:
                    scheduled.preflight(path, self.ENVIRON)
                self.assertEqual("config_invalid", caught.exception.code)

    def test_a_bad_section_is_refused_before_any_secret_is_read(self):
        path = self.write(LoaderFaultTest.FAULTS["unknown mode"])
        with self.assertRaises(scheduled.PreflightFailed) as caught:
            scheduled.preflight(path, {})
        self.assertEqual("config_invalid", caught.exception.code)


if __name__ == "__main__":
    unittest.main()
