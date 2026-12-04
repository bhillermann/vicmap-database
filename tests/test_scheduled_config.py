"""D-211/D-213: the shipped ``[scheduled]`` table, its loader contract, and the
config-root rule for a symlinked ``vicmap.toml``.

The loader (``load_scheduled_config``) is 11-01's; this module pins what the
tracked ``vicmap.toml`` ships and proves the table is invisible to every
loader that predates Phase 11.
"""

from __future__ import annotations

import json
import tempfile
import tomllib
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

import read_mailbox
import run_scheduled
from read_mailbox import AcquisitionFailure
from vicmap_acquire import config as shared_config
from vicmap_acquire import scheduled
from vicmap_acquire.config import ScheduledConfig, load_scheduled_config
from vicmap_acquire.evidence import SuccessEvent


REPO_ROOT = Path(__file__).resolve().parent.parent
SHIPPED = (REPO_ROOT / "vicmap.toml").read_text(encoding="utf-8")

_SHIPPED_VALUES = {
    "keep_superseded": 2,
    "report_retention_days": 90,
    "staging_retention_days": 14,
    "run_retention_days": 14,
    "standing_escalation_days": 14,
}

# key -> (minimum, maximum): the typo guards chosen in 11-01 (research A9).
_BOUNDS = {
    "keep_superseded": (0, 100),
    "report_retention_days": (1, 3650),
    "staging_retention_days": (1, 3650),
    "run_retention_days": (1, 3650),
    "standing_escalation_days": (1, 365),
}

# The five loaders that existed before Phase 11 (research Pitfall 1).
_EARLIER_LOADERS = (
    read_mailbox.load_config,
    read_mailbox.load_discovery_config,
    read_mailbox.load_database_config,
    read_mailbox.load_inventory_config,
    shared_config.load_batch_config,
)


def _toml_literal(value: object) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, str):
        return f'"{value}"'
    return repr(value)


def _with_value(text: str, key: str, value: object) -> str:
    """``text`` with the ``[scheduled]`` key set to ``value`` (anchor must be unique)."""

    old = f"\n{key} = {_SHIPPED_VALUES[key]}\n"
    if text.count(old) != 1:
        raise AssertionError(f"anchor must occur exactly once: {old!r}")
    return text.replace(old, f"\n{key} = {_toml_literal(value)}\n")


def _without_key(text: str, key: str) -> str:
    old = f"\n{key} = {_SHIPPED_VALUES[key]}\n"
    if text.count(old) != 1:
        raise AssertionError(f"anchor must occur exactly once: {old!r}")
    return text.replace(old, "\n")


def _without_scheduled_table(text: str) -> str:
    """``text`` minus the ``[scheduled]`` table, sliced by text to its blank line."""

    if text.count("[scheduled]\n") != 1:
        raise AssertionError("[scheduled] must occur exactly once")
    start = text.index("[scheduled]\n")
    end = text.index("\n\n", start) + 2
    stripped = text[:start] + text[end:]
    if "[scheduled]" in stripped:
        raise AssertionError("the table was not removed")
    return stripped


class _ConfigCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve()
        self.path = self.root / "vicmap.toml"

    def write(self, text: str) -> Path:
        self.path.write_text(text, encoding="utf-8")
        return self.path

    def assertScheduledInvalid(self, text: str) -> None:
        path = self.write(text)
        with self.assertRaises(AcquisitionFailure) as caught:
            load_scheduled_config(path)
        self.assertEqual("config_invalid", caught.exception.code)


class ShippedScheduledConfigTest(unittest.TestCase):
    def test_shipped_file_loads_the_five_documented_defaults(self):
        self.assertEqual(
            ScheduledConfig(
                keep_superseded=2,
                report_retention_days=90,
                staging_retention_days=14,
                run_retention_days=14,
                standing_escalation_days=14,
            ),
            load_scheduled_config(REPO_ROOT / "vicmap.toml"),
        )

    def test_the_table_holds_exactly_those_five_keys_and_values(self):
        self.assertEqual(_SHIPPED_VALUES, tomllib.loads(SHIPPED)["scheduled"])

    def test_scheduled_is_before_batch_and_batch_stays_the_last_table(self):
        tables = list(tomllib.loads(SHIPPED))
        self.assertEqual("batch", tables[-1])
        self.assertEqual(tables.index("batch") - 1, tables.index("scheduled"))

    def test_the_table_carries_no_secret_host_path_or_url(self):
        # Prohibition: only the five integers; Phase 12 renders this table.
        for key, value in tomllib.loads(SHIPPED)["scheduled"].items():
            with self.subTest(key=key):
                self.assertIs(int, type(value))


class LoaderRegressionTest(_ConfigCase):
    """Research Pitfall 1: the table is invisible to every earlier loader."""

    def test_every_earlier_loader_is_equal_with_and_without_the_table(self):
        with_path = self.root / "with.toml"
        with_path.write_text(SHIPPED, encoding="utf-8")
        without_path = self.root / "without.toml"
        without_path.write_text(_without_scheduled_table(SHIPPED), encoding="utf-8")
        self.assertNotIn("scheduled", tomllib.loads(without_path.read_text(encoding="utf-8")))

        for loader in _EARLIER_LOADERS:
            with self.subTest(loader=loader.__name__):
                self.assertEqual(loader(with_path), loader(without_path))

    def test_removing_the_table_makes_only_the_scheduled_loader_refuse(self):
        path = self.write(_without_scheduled_table(SHIPPED))
        for loader in _EARLIER_LOADERS:
            with self.subTest(loader=loader.__name__):
                loader(path)
        self.assertScheduledInvalid(_without_scheduled_table(SHIPPED))


class ScheduledBoundsTest(_ConfigCase):
    def test_the_minimum_and_maximum_of_every_key_load(self):
        for key, (minimum, maximum) in _BOUNDS.items():
            for value in (minimum, maximum):
                with self.subTest(key=key, value=value):
                    loaded = load_scheduled_config(
                        self.write(_with_value(SHIPPED, key, value))
                    )
                    self.assertEqual(value, getattr(loaded, key))

    def test_values_outside_the_bounds_or_of_the_wrong_type_are_refused(self):
        for key, (minimum, maximum) in _BOUNDS.items():
            for value in (minimum - 1, maximum + 1, True, False, 1.5, "14", -1):
                with self.subTest(key=key, value=value):
                    self.assertScheduledInvalid(_with_value(SHIPPED, key, value))

    def test_a_bad_scheduled_value_does_not_stop_the_other_loaders(self):
        for key, (minimum, _maximum) in _BOUNDS.items():
            with self.subTest(key=key):
                path = self.write(_with_value(SHIPPED, key, minimum - 1))
                for loader in _EARLIER_LOADERS:
                    loader(path)


class ScheduledShapeTest(_ConfigCase):
    def test_a_missing_section_is_refused(self):
        self.assertScheduledInvalid(_without_scheduled_table(SHIPPED))

    def test_a_missing_key_is_refused_for_each_key(self):
        for key in _SHIPPED_VALUES:
            with self.subTest(key=key):
                text = _without_key(SHIPPED, key)
                self.assertScheduledInvalid(text)
                read_mailbox.load_config(self.path)

    def test_an_extra_key_is_refused_and_the_other_loaders_still_load(self):
        text = SHIPPED.replace(
            "\nstanding_escalation_days = 14\n",
            "\nstanding_escalation_days = 14\nextra_key = 1\n",
        )
        self.assertNotEqual(SHIPPED, text)
        self.assertScheduledInvalid(text)
        for loader in _EARLIER_LOADERS:
            loader(self.path)

    def test_a_non_table_section_is_refused_and_load_config_still_loads(self):
        text = "scheduled = 1\n" + _without_scheduled_table(SHIPPED)
        self.assertScheduledInvalid(text)
        read_mailbox.load_config(self.path)

    def test_a_table_holding_a_list_of_tables_is_refused(self):
        text = _without_scheduled_table(SHIPPED) + "\n[[scheduled]]\nkeep_superseded = 2\n"
        self.assertScheduledInvalid(text)


class SymlinkedConfigRootTest(_ConfigCase):
    """D-213: the config root is the directory of the path as given."""

    def _symlinked(self) -> tuple[Path, Path]:
        real = self.root / "real"
        state = self.root / "state"
        real.mkdir()
        state.mkdir()
        (real / "vicmap.toml").write_text(SHIPPED, encoding="utf-8")
        (state / "vicmap.toml").symlink_to(real / "vicmap.toml")
        return real, state

    def test_loaders_resolve_their_roots_beside_the_symlink_not_its_target(self):
        real, state = self._symlinked()
        path = state / "vicmap.toml"

        self.assertEqual(
            ScheduledConfig(2, 90, 14, 14, 14), load_scheduled_config(path)
        )
        self.assertEqual(state, read_mailbox.load_inventory_config(path).report_root.parent)
        self.assertEqual(state, read_mailbox.load_discovery_config(path).run_root.parent)
        self.assertEqual(state, read_mailbox.load_config(path).output_dir.parent)
        for loaded in (
            read_mailbox.load_inventory_config(path).report_root,
            read_mailbox.load_discovery_config(path).run_root,
            read_mailbox.load_config(path).output_dir,
        ):
            self.assertNotIn(real, loaded.parents)

        self.assertEqual(["vicmap.toml"], sorted(p.name for p in real.iterdir()))


_FAKE_ENVIRON = {name: f"fake-{name.lower()}-0001" for name in scheduled.REQUIRED_SECRET_ENV_VARS}


def _event(event) -> dict:
    """An event as a child's stdout would carry it: through real JSON."""

    return json.loads(json.dumps(dict(event)))


def _healthy_events() -> dict[str, tuple[dict, ...]]:
    """Per step script, the events of a healthy step, built with the
    real evidence constructors (no hand-typed event shapes)."""

    return {
        "prune_artifacts.py": (
            _event(
                SuccessEvent.artifact_retention_finished(
                    mode="delete",
                    keep_superseded=2,
                    report_retention_days=90,
                    run_retention_days=14,
                    reviewed_count=0,
                    candidate_count=0,
                    candidate_bytes=0,
                    deleted_count=0,
                    deleted_bytes=0,
                    anomaly_count=0,
                )
            ),
        ),
        "run_baseline.py": (
            _event(
                SuccessEvent.batch_order_recorded(
                    order_id="TRC001", planned_action="download", status="published"
                )
            ),
            _event(
                SuccessEvent.batch_run_finished(
                    report_directory="20261204T010203000000Z",
                    result="completed",
                    order_count=1,
                    published_count=1,
                    recognised_count=0,
                    skipped_published_count=0,
                    failed_count=0,
                    skipped_disk_space_count=0,
                    waiting_for_zip_count=0,
                    held_for_review_count=0,
                    not_processed_count=0,
                )
            ),
        ),
        "check_baseline.py": (
            _event(
                SuccessEvent.completion_order_checked(
                    order_id="TRC001",
                    scan_status="downloadable",
                    completion="complete",
                    reason="complete",
                    table_count=2,
                    readable_count=2,
                    action=None,
                    notes=(),
                )
            ),
            _event(
                SuccessEvent.completion_check_finished(
                    report_directory="20261204T010204000000Z",
                    result="complete",
                    order_count=1,
                    complete_count=1,
                    incomplete_count=0,
                    informational_count=0,
                    untrusted_reference_count=0,
                    unclassified_mail_count=0,
                    scan_action=None,
                )
            ),
        ),
        "prune_staging.py": (
            _event(
                SuccessEvent.staging_prune_finished(
                    mode="drop",
                    older_than_seconds=14 * 86400,
                    table_count=0,
                    candidate_count=0,
                    candidate_bytes=0,
                    dropped_count=0,
                    dropped_bytes=0,
                )
            ),
        ),
    }


class _FakeProcess:
    def __init__(self, run: scheduled.StepRun):
        self._run = run

    def terminate(self) -> None:
        pass

    def wait(self) -> scheduled.StepRun:
        return self._run


class _RecordingRunner:
    """A runner that never starts a process: it answers each step with a
    canned healthy ``StepRun`` and records the argv it was given."""

    def __init__(self) -> None:
        self.argvs: list[list[str]] = []
        self._events = _healthy_events()

    def __call__(self, argv, env, stdout, stderr) -> _FakeProcess:
        self.argvs.append(list(argv))
        script = Path(argv[1]).name
        return _FakeProcess(
            scheduled.StepRun(
                returncode=0,
                stdout_events=self._events[script],
                stderr_events=(),
                overflow=False,
            )
        )


class SymlinkedConfigCycleTest(_ConfigCase):
    """D-213 end to end: a whole cycle through a symlinked ``vicmap.toml``."""

    def test_state_is_written_beside_the_symlink_never_beside_its_target(self):
        real = self.root / "real"
        state = self.root / "state"
        real.mkdir()
        state.mkdir()
        (real / "vicmap.toml").write_text(SHIPPED, encoding="utf-8")
        given = state / "vicmap.toml"
        given.symlink_to(real / "vicmap.toml")
        runner = _RecordingRunner()
        ticks = iter(
            datetime(2026, 12, 4, 1, 2, 3, tzinfo=timezone.utc) + timedelta(seconds=n)
            for n in range(1000)
        )

        code = run_scheduled.main(
            ["--config", str(given)],
            environ=_FAKE_ENVIRON,
            clock=lambda: next(ticks),
            runner=runner,
        )

        self.assertEqual(0, code)
        self.assertTrue((state / "last-run.json").is_file())
        self.assertTrue((state / ".scheduled.lock").is_file())
        # The standing clock file (D-198) follows the same rule as last-run.json.
        self.assertTrue((state / "standing.json").is_file())
        self.assertEqual(["vicmap.toml"], sorted(p.name for p in real.iterdir()))
        # The start-up .batch.lock probe lives in the run root, resolved under
        # the config root like every other path (D-213).
        self.assertEqual(
            [".scheduled.lock", "last-run.json", "runs", "standing.json", "vicmap.toml"],
            sorted(p.name for p in state.iterdir()),
        )
        self.assertEqual([".batch.lock"], sorted(p.name for p in (state / "runs").iterdir()))
        self.assertEqual(
            ["prune_artifacts.py", "run_baseline.py", "check_baseline.py", "prune_staging.py"],
            [Path(argv[1]).name for argv in runner.argvs],
        )
        for argv in runner.argvs:
            with self.subTest(script=Path(argv[1]).name):
                self.assertEqual(["--config", str(given)], argv[2:4])


if __name__ == "__main__":
    unittest.main()
