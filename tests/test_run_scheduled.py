"""End-to-end tests for ``run_scheduled.py`` and ``vicmap_acquire.scheduled``.

Every cycle here runs through the real subprocess runner, but never against the
real step scripts: the dev shell exports live mailbox and database credentials,
so each test points ``script_dir`` at a temporary directory of stub scripts
named like the real ones and passes an explicit fake environment (T-11-06).
Every event line a stub prints is built with the real evidence constructors,
never typed by hand, so the tests share no blind spot with a hand-written
fixture.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import re
import sys
import tempfile
import tomllib
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

import run_scheduled
from vicmap_acquire import evidence, scheduled, scheduled_state
from vicmap_acquire.config import ScheduledConfig
from vicmap_acquire.evidence import ReasonCode, SafeFailure, SuccessEvent

REPO_ROOT = Path(__file__).resolve().parent.parent
REPORT_DIRECTORY = "20261204T010203000000Z"
SECOND_REPORT_DIRECTORY = "20261204T010204000000Z"
ARGV_LOG = "argv.jsonl"

SCHEDULED_DEFAULTS = {
    "keep_superseded": 2,
    "report_retention_days": 90,
    "staging_retention_days": 14,
    "run_retention_days": 30,
    "standing_escalation_days": 7,
}

# Explicit and fake: no test ever hands a child the ambient environment.
FAKE_ENVIRON = {
    "O365_AUTH_ID": "fake-auth-id-0001",
    "O365_AUTH_SECRET": "fake-auth-secret-0002",
    "TENANT_ID": "fake-tenant-0003",
    "VICMAP_DB_PASSWORD": "fake-loader-password-0004",
    "VICMAP_READER_PASSWORD": "fake-reader-password-0005",
}

_SCHEDULED_TABLE = re.compile(r"(?ms)^\[scheduled\]\n.*?(?=^\[|\Z)")


def _line(event) -> str:
    return json.dumps(dict(event), sort_keys=True, separators=(",", ":"))


def _write_config(root: Path, **overrides: int) -> Path:
    """The repo's vicmap.toml with exactly the ``[scheduled]`` table under test."""

    text = (REPO_ROOT / "vicmap.toml").read_text(encoding="utf-8")
    text = _SCHEDULED_TABLE.sub("", text)
    values = {**SCHEDULED_DEFAULTS, **overrides}
    table = "\n[scheduled]\n" + "".join(f"{key} = {value}\n" for key, value in values.items())
    assert "scheduled" not in tomllib.loads(text)
    path = root / "vicmap.toml"
    path.write_text(text.rstrip("\n") + "\n" + table, encoding="utf-8")
    return path


_STUB_TEMPLATE = """\
import json, os, sys
_here = os.path.dirname(os.path.abspath(__file__))
with open(os.path.join(_here, {log!r}), "a", encoding="utf-8") as handle:
    handle.write(json.dumps({{"script": os.path.basename(__file__), "argv": sys.argv[1:]}}) + "\\n")
for _text in {stdout!r}:
    sys.stdout.write(_text + "\\n")
    sys.stdout.flush()
for _text in {stderr!r}:
    sys.stderr.write(_text + "\\n")
    sys.stderr.flush()
sys.exit({code!r})
"""


def _write_stub(
    stub_dir: Path, script: str, *, stdout=(), stderr=(), code: int = 0
) -> None:
    (stub_dir / script).write_text(
        _STUB_TEMPLATE.format(
            log=ARGV_LOG, stdout=list(stdout), stderr=list(stderr), code=code
        ),
        encoding="utf-8",
    )


def _retention_lines(anomaly_count: int = 0) -> list[str]:
    return [
        _line(
            SuccessEvent.artifact_retention_finished(
                mode="delete",
                keep_superseded=2,
                report_retention_days=90,
                run_retention_days=30,
                reviewed_count=3,
                candidate_count=1,
                candidate_bytes=10,
                deleted_count=1,
                deleted_bytes=10,
                anomaly_count=anomaly_count,
            )
        )
    ]


def _batch_lines() -> list[str]:
    return [
        _line(
            SuccessEvent.batch_order_recorded(
                order_id="TRC001", planned_action="download", status="published"
            )
        ),
        _line(
            SuccessEvent.batch_run_finished(
                report_directory=REPORT_DIRECTORY,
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
    ]


def _completion_lines() -> list[str]:
    return [
        _line(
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
        _line(
            SuccessEvent.completion_check_finished(
                report_directory=SECOND_REPORT_DIRECTORY,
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
    ]


def _staging_prune_lines() -> list[str]:
    return [
        _line(
            SuccessEvent.staging_prune_finished(
                mode="drop",
                older_than_seconds=14 * 86400,
                table_count=0,
                candidate_count=0,
                candidate_bytes=0,
                dropped_count=0,
                dropped_bytes=0,
            )
        )
    ]


class _CycleCase(unittest.TestCase):
    """A temporary config root and a temporary directory of stub scripts."""

    def setUp(self) -> None:
        holder = tempfile.TemporaryDirectory()
        self.addCleanup(holder.cleanup)
        self.root = Path(holder.name) / "config"
        self.stub_dir = Path(holder.name) / "stubs"
        self.root.mkdir()
        self.stub_dir.mkdir()
        self.config = _write_config(self.root)
        self.now = datetime(2026, 12, 4, 1, 2, 3, tzinfo=timezone.utc)
        self._ticks = 0

    def clock(self) -> datetime:
        self._ticks += 1
        return self.now + timedelta(seconds=self._ticks)

    def healthy_stubs(self) -> None:
        _write_stub(self.stub_dir, "prune_artifacts.py", stdout=_retention_lines())
        _write_stub(self.stub_dir, "run_baseline.py", stdout=_batch_lines())
        _write_stub(self.stub_dir, "check_baseline.py", stdout=_completion_lines())
        _write_stub(self.stub_dir, "prune_staging.py", stdout=_staging_prune_lines())

    def run_main(self, config: Path | None = None, environ=None):
        """Run ``run_scheduled.main`` and return (exit code, stdout, stderr)."""

        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = run_scheduled.main(
                ["--config", str(config or self.config)],
                environ=FAKE_ENVIRON if environ is None else environ,
                clock=self.clock,
                script_dir=self.stub_dir,
            )
        return code, stdout.getvalue(), stderr.getvalue()

    def argv_log(self) -> list[dict]:
        path = self.stub_dir / ARGV_LOG
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]

    def last_run(self) -> dict:
        return json.loads((self.root / "last-run.json").read_text(encoding="utf-8"))

    @staticmethod
    def run_finished(stdout: str) -> dict:
        lines = stdout.splitlines()
        finished = [json.loads(line) for line in lines if '"event":"run_finished"' in line]
        assert len(finished) == 1, finished
        assert json.loads(lines[-1]) == finished[0], "run_finished is not the last line"
        return finished[0]


class StepTableTest(unittest.TestCase):
    def cfg(self, days: int) -> ScheduledConfig:
        return ScheduledConfig(
            keep_superseded=2,
            report_retention_days=90,
            staging_retention_days=days,
            run_retention_days=30,
            standing_escalation_days=7,
        )

    def test_names_and_scripts_are_in_the_documented_order(self):
        self.assertEqual(
            [
                ("retention", "prune_artifacts.py"),
                ("batch", "run_baseline.py"),
                ("completion", "check_baseline.py"),
                ("staging_prune", "prune_staging.py"),
            ],
            [(step.name, step.script) for step in scheduled.STEPS],
        )

    def test_step_names_are_all_in_the_closed_vocabulary(self):
        self.assertEqual(
            evidence._SCHEDULED_STEPS, frozenset(step.name for step in scheduled.STEPS)
        )

    def test_only_retention_and_the_staging_prune_take_extra_arguments(self):
        extra = {step.name: step.args(self.cfg(14)) for step in scheduled.STEPS}
        self.assertEqual(("--yes",), extra["retention"])
        self.assertEqual((), extra["batch"])
        self.assertEqual((), extra["completion"])

    def test_the_staging_prune_passes_its_age_from_config_explicitly(self):
        by_name = {step.name: step for step in scheduled.STEPS}
        self.assertEqual(
            ("--older-than", "14d", "--yes"), by_name["staging_prune"].args(self.cfg(14))
        )
        self.assertEqual(
            ("--older-than", "30d", "--yes"), by_name["staging_prune"].args(self.cfg(30))
        )

    def test_prune_staging_still_has_no_default_age(self):
        # D-192: the 14 days is a scheduled-run-only reversal of D-168.
        source = (REPO_ROOT / "prune_staging.py").read_text(encoding="utf-8")
        self.assertIn('"--older-than"', source)
        self.assertRegex(source, r"--older-than\",\s+type=_older_than,\s+required=True")


class TracerEndToEndTest(_CycleCase):
    def test_a_healthy_cycle_runs_four_steps_in_order_and_completes(self):
        self.healthy_stubs()

        code, stdout, _stderr = self.run_main()

        self.assertEqual(0, code)
        log = self.argv_log()
        self.assertEqual(
            ["prune_artifacts.py", "run_baseline.py", "check_baseline.py", "prune_staging.py"],
            [entry["script"] for entry in log],
        )
        config = str(self.config)
        self.assertEqual(
            [
                ["--config", config, "--yes"],
                ["--config", config],
                ["--config", config],
                ["--config", config, "--older-than", "14d", "--yes"],
            ],
            [entry["argv"] for entry in log],
        )

        finished = self.run_finished(stdout)
        self.assertEqual("completed", finished["outcome"])
        self.assertEqual(0, finished["exit_code"])
        self.assertEqual(
            [
                {"step": "retention", "outcome": "ok"},
                {"step": "batch", "outcome": "ok"},
                {"step": "completion", "outcome": "ok"},
                {"step": "staging_prune", "outcome": "ok"},
            ],
            finished["steps"],
        )
        self.assertEqual(SECOND_REPORT_DIRECTORY, finished["report_directory"])

    def test_child_lines_are_echoed_verbatim_before_the_final_line(self):
        self.healthy_stubs()

        _code, stdout, _stderr = self.run_main()

        expected = (
            _retention_lines() + _batch_lines() + _completion_lines() + _staging_prune_lines()
        )
        lines = stdout.splitlines()
        self.assertEqual(expected, lines[:-1])
        self.assertEqual("run_finished", json.loads(lines[-1])["event"])

    def test_last_run_json_has_the_schema_version_1_key_set(self):
        self.healthy_stubs()

        self.run_main()

        document = self.last_run()
        self.assertEqual(scheduled_state.LAST_RUN_KEYS, set(document))
        self.assertEqual(1, document["schema_version"])
        self.assertEqual("completed", document["outcome"])
        self.assertEqual(document["finished_at"], document["last_success"])
        self.assertEqual(
            ["retention", "batch", "completion", "staging_prune"],
            [entry["step"] for entry in document["steps"]],
        )
        for entry in document["steps"]:
            self.assertEqual(scheduled_state.STEP_ENTRY_KEYS, set(entry))

    def test_only_the_latest_run_is_kept(self):
        self.healthy_stubs()

        self.run_main()
        self.run_main()

        self.assertEqual(
            ["last-run.json", "vicmap.toml"],
            sorted(path.name for path in self.root.iterdir() if path.is_file()),
        )

    def test_stub_children_inherit_only_the_injected_environment(self):
        _write_stub(self.stub_dir, "prune_artifacts.py", stdout=_retention_lines())
        _write_stub(self.stub_dir, "run_baseline.py", stdout=_batch_lines())
        _write_stub(self.stub_dir, "check_baseline.py", stdout=_completion_lines())
        _write_stub(self.stub_dir, "prune_staging.py", stdout=_staging_prune_lines())
        captured: list[dict] = []

        def runner(argv, env, stdout, stderr):
            captured.append(dict(env))
            return scheduled.popen_runner(argv, env, stdout, stderr)

        with contextlib.redirect_stdout(io.StringIO()):
            code = scheduled.run_cycle(
                self.config,
                environ=FAKE_ENVIRON,
                clock=self.clock,
                runner=runner,
                script_dir=self.stub_dir,
            )

        self.assertEqual(0, code)
        self.assertEqual([FAKE_ENVIRON] * 4, captured)


class FailureStillRunsLaterStepsTest(_CycleCase):
    def test_a_failing_batch_does_not_stop_completion_and_staging_prune(self):
        _write_stub(self.stub_dir, "prune_artifacts.py", stdout=_retention_lines())
        _write_stub(
            self.stub_dir,
            "run_baseline.py",
            stderr=[_line(SafeFailure(ReasonCode.DB_CONNECTION_FAILED))],
            code=1,
        )
        _write_stub(self.stub_dir, "check_baseline.py", stdout=_completion_lines())
        _write_stub(self.stub_dir, "prune_staging.py", stdout=_staging_prune_lines())

        code, stdout, stderr = self.run_main()

        self.assertEqual(1, code)
        self.assertEqual(
            ["prune_artifacts.py", "run_baseline.py", "check_baseline.py", "prune_staging.py"],
            [entry["script"] for entry in self.argv_log()],
        )
        self.assertIn('"reason":"db_connection_failed"', stderr)
        finished = self.run_finished(stdout)
        self.assertEqual("failed", finished["outcome"])
        self.assertEqual(1, finished["exit_code"])
        self.assertIn("db_connection_failed", finished["failure_codes"])
        self.assertEqual(
            ["ok", "failed", "ok", "ok"], [entry["outcome"] for entry in finished["steps"]]
        )
        document = self.last_run()
        self.assertEqual("failed", document["outcome"])
        self.assertIsNone(document["last_success"])

    def test_a_failure_event_order_id_is_listed_as_a_failed_order(self):
        _write_stub(self.stub_dir, "prune_artifacts.py", stdout=_retention_lines())
        _write_stub(
            self.stub_dir,
            "run_baseline.py",
            stderr=[_line(SafeFailure(ReasonCode.DB_CONNECTION_FAILED, order_id="TRC001"))],
            code=1,
        )
        _write_stub(self.stub_dir, "check_baseline.py", stdout=_completion_lines())
        _write_stub(self.stub_dir, "prune_staging.py", stdout=_staging_prune_lines())

        _code, stdout, _stderr = self.run_main()

        self.assertEqual(["TRC001"], self.run_finished(stdout)["failed_order_ids"])
        self.assertEqual(["TRC001"], self.last_run()["failed_order_ids"])


class UnrecognisedOutputTest(_CycleCase):
    def _run_with_retention_output(self, lines, code: int = 0):
        _write_stub(self.stub_dir, "prune_artifacts.py", stdout=lines, code=code)
        _write_stub(self.stub_dir, "run_baseline.py", stdout=_batch_lines())
        _write_stub(self.stub_dir, "check_baseline.py", stdout=_completion_lines())
        _write_stub(self.stub_dir, "prune_staging.py", stdout=_staging_prune_lines())
        exit_code, stdout, _stderr = self.run_main()
        return exit_code, self.run_finished(stdout)

    def test_a_non_json_line_with_exit_zero_fails_closed(self):
        code, finished = self._run_with_retention_output(["this is not an event"])

        self.assertEqual(1, code)
        self.assertEqual("failed", finished["outcome"])
        self.assertIn("step_output_unrecognised", finished["failure_codes"])
        self.assertEqual("failed", finished["steps"][0]["outcome"])
        # The later steps still ran.
        self.assertEqual(4, len(self.argv_log()))

    def test_an_order_status_outside_the_closed_set_fails_closed(self):
        forged = dict(
            SuccessEvent.batch_order_recorded(
                order_id="TRC001", planned_action="download", status="published"
            )
        )
        forged["status"] = "definitely_fine"

        code, finished = self._run_with_retention_output(
            [json.dumps(forged, sort_keys=True, separators=(",", ":"))]
        )

        self.assertEqual(1, code)
        self.assertIn("step_output_unrecognised", finished["failure_codes"])
        self.assertEqual("failed", finished["steps"][0]["outcome"])

    def test_an_extra_key_on_a_real_event_fails_closed(self):
        forged = dict(
            SuccessEvent.artifact_retention_finished(
                mode="delete",
                keep_superseded=2,
                report_retention_days=90,
                run_retention_days=30,
                reviewed_count=0,
                candidate_count=0,
                candidate_bytes=0,
                deleted_count=0,
                deleted_bytes=0,
                anomaly_count=0,
            )
        )
        forged["note"] = "free text from a child"

        _code, finished = self._run_with_retention_output(
            [json.dumps(forged, sort_keys=True, separators=(",", ":"))]
        )

        self.assertIn("step_output_unrecognised", finished["failure_codes"])

    def test_a_closing_event_with_a_disagreeing_exit_code_fails_closed(self):
        _code, finished = self._run_with_retention_output(_retention_lines(), code=0)
        self.assertEqual("completed", finished["outcome"])

        # The batch says completed but exits 1: the two disagree.
        _write_stub(self.stub_dir, "run_baseline.py", stdout=_batch_lines(), code=1)
        exit_code, stdout, _stderr = self.run_main()

        finished = self.run_finished(stdout)
        self.assertEqual(1, exit_code)
        self.assertIn("step_output_unrecognised", finished["failure_codes"])

    def test_a_repeated_closing_event_fails_closed(self):
        _code, finished = self._run_with_retention_output(
            _retention_lines() + _retention_lines()
        )

        self.assertIn("step_output_unrecognised", finished["failure_codes"])

    def test_a_missing_closing_event_with_exit_zero_fails_closed(self):
        _code, finished = self._run_with_retention_output([])

        self.assertIn("step_output_unrecognised", finished["failure_codes"])

    def test_an_event_belonging_to_another_step_fails_closed(self):
        _code, finished = self._run_with_retention_output(_staging_prune_lines())

        self.assertIn("step_output_unrecognised", finished["failure_codes"])

    def test_free_text_from_a_child_never_reaches_state_or_run_finished(self):
        marker = "ZZ-FREE-TEXT-MARKER"
        _code, finished = self._run_with_retention_output([marker, "/etc/passwd", marker])

        self.assertNotIn(marker, json.dumps(finished))
        self.assertNotIn(marker, (self.root / "last-run.json").read_text(encoding="utf-8"))


class ParseEventLineTest(unittest.TestCase):
    def test_a_known_stdout_event_is_retained(self):
        text = _retention_lines()[0] + "\n"
        self.assertEqual(
            "artifact_retention_finished",
            scheduled.parse_event_line(text, stream="stdout")["event"],
        )

    def test_a_known_event_on_the_wrong_stream_is_not_retained(self):
        text = _retention_lines()[0] + "\n"
        self.assertIsNone(scheduled.parse_event_line(text, stream="stderr"))

    def test_a_failure_line_is_retained_on_stderr_only(self):
        text = _line(SafeFailure(ReasonCode.DB_CONNECTION_FAILED)) + "\n"
        self.assertEqual(
            "failure", scheduled.parse_event_line(text, stream="stderr")["event"]
        )
        self.assertIsNone(scheduled.parse_event_line(text, stream="stdout"))

    def test_junk_and_non_objects_are_not_retained(self):
        for text in ("", "\n", "plain text\n", "[1,2]\n", '"x"\n', "{not json}\n", "null\n"):
            with self.subTest(text=text):
                self.assertIsNone(scheduled.parse_event_line(text, stream="stdout"))

    def test_an_unlisted_event_name_is_not_retained(self):
        self.assertIsNone(
            scheduled.parse_event_line('{"event":"download_progress"}\n', stream="stdout")
        )

    def test_a_duplicate_key_is_not_retained(self):
        text = '{"event":"staging_prune_finished","event":"staging_prune_finished"}\n'
        self.assertIsNone(scheduled.parse_event_line(text, stream="stdout"))

    def test_an_over_long_line_is_not_retained(self):
        padding = "x" * (scheduled._MAX_LINE_CHARS + 1)
        text = '{"event":"staging_prune_finished","pad":"' + padding + '"}\n'
        self.assertIsNone(scheduled.parse_event_line(text, stream="stdout"))

    def test_an_unknown_stream_is_refused(self):
        with self.assertRaises(ValueError):
            scheduled.parse_event_line("{}", stream="other")


class MissingConfigArgumentTest(unittest.TestCase):
    def test_main_without_config_exits_2_and_writes_nothing(self):
        with tempfile.TemporaryDirectory() as directory:
            with contextlib.chdir(directory):
                with contextlib.redirect_stderr(io.StringIO()):
                    with self.assertRaises(SystemExit) as caught:
                        run_scheduled.main([], environ=FAKE_ENVIRON)
            self.assertEqual(2, caught.exception.code)
            self.assertEqual([], list(Path(directory).iterdir()))

    def test_the_config_argument_has_no_default(self):
        source = (REPO_ROOT / "run_scheduled.py").read_text(encoding="utf-8")
        self.assertEqual(1, source.count("required=True"))
        self.assertNotIn('default=Path("vicmap.toml")', source)


class ScheduledSectionInvalidTest(_CycleCase):
    def test_an_invalid_scheduled_value_is_a_preflight_failure_and_runs_nothing(self):
        self.healthy_stubs()
        config = _write_config(self.root, keep_superseded=-1)

        code, stdout, _stderr = self.run_main(config)

        self.assertEqual(1, code)
        self.assertEqual([], self.argv_log())
        finished = self.run_finished(stdout)
        self.assertEqual("preflight_failed", finished["outcome"])
        self.assertEqual(1, finished["exit_code"])
        self.assertEqual(["config_invalid"], finished["failure_codes"])
        self.assertEqual(
            ["not_run"] * 4, [entry["outcome"] for entry in finished["steps"]]
        )
        document = self.last_run()
        self.assertEqual("preflight_failed", document["outcome"])
        self.assertIsNone(document["last_success"])

    def test_a_missing_scheduled_table_is_a_preflight_failure(self):
        self.healthy_stubs()
        text = (REPO_ROOT / "vicmap.toml").read_text(encoding="utf-8")
        (self.root / "vicmap.toml").write_text(
            _SCHEDULED_TABLE.sub("", text), encoding="utf-8"
        )

        code, stdout, _stderr = self.run_main()

        self.assertEqual(1, code)
        self.assertEqual([], self.argv_log())
        self.assertEqual("preflight_failed", self.run_finished(stdout)["outcome"])

    def test_an_unknown_scheduled_key_is_a_preflight_failure(self):
        self.healthy_stubs()
        text = self.config.read_text(encoding="utf-8")
        self.config.write_text(text + "surprise = 1\n", encoding="utf-8")

        code, stdout, _stderr = self.run_main()

        self.assertEqual(1, code)
        self.assertEqual("preflight_failed", self.run_finished(stdout)["outcome"])


class StateWriteFailureTest(_CycleCase):
    def test_a_last_run_path_occupied_by_a_directory_is_a_state_write_failure(self):
        self.healthy_stubs()
        (self.root / "last-run.json").mkdir()

        code, stdout, _stderr = self.run_main()

        self.assertEqual(1, code)
        finished = self.run_finished(stdout)
        self.assertEqual("failed", finished["outcome"])
        self.assertIn("state_write_failed", finished["failure_codes"])
        self.assertEqual(
            [], [path.name for path in self.root.iterdir() if path.name.endswith(".tmp")]
        )


class ConfigRootTest(_CycleCase):
    def test_last_run_json_lands_beside_the_given_config_path(self):
        self.healthy_stubs()
        link_dir = Path(self.root.parent) / "link"
        link_dir.mkdir()
        (link_dir / "vicmap.toml").symlink_to(self.config)

        code, _stdout, _stderr = self.run_main(link_dir / "vicmap.toml")

        self.assertEqual(0, code)
        self.assertTrue((link_dir / "last-run.json").is_file())
        self.assertFalse((self.root / "last-run.json").exists())
        # D-213: the path is passed on exactly as given.
        self.assertEqual(str(link_dir / "vicmap.toml"), self.argv_log()[0]["argv"][1])


class AggregateTest(unittest.TestCase):
    def _ok(self, step: str) -> scheduled.StepResult:
        return scheduled.StepResult(step, "ok", (), (), (), (), frozenset(), None)

    def test_all_ok_advances_last_success(self):
        verdict = scheduled.aggregate([self._ok(s.name) for s in scheduled.STEPS])
        self.assertEqual(("completed", 0, True, (), ()), (
            verdict.outcome, verdict.exit_code, verdict.advance_last_success,
            verdict.failure_codes, verdict.failed_order_ids,
        ))

    def test_one_failed_step_fails_the_cycle_without_advancing(self):
        failed = scheduled.StepResult(
            "batch", "failed", ("db_connection_failed",), ("TRC001",), (), (), frozenset(), None
        )
        verdict = scheduled.aggregate([self._ok("retention"), failed])
        self.assertEqual("failed", verdict.outcome)
        self.assertEqual(1, verdict.exit_code)
        self.assertFalse(verdict.advance_last_success)
        self.assertEqual(("db_connection_failed",), verdict.failure_codes)
        self.assertEqual(("TRC001",), verdict.failed_order_ids)

    def test_a_state_write_failure_fails_an_otherwise_healthy_cycle(self):
        verdict = scheduled.aggregate([self._ok("retention")], state_write_failed=True)
        self.assertEqual("failed", verdict.outcome)
        self.assertEqual(("state_write_failed",), verdict.failure_codes)

    def test_an_empty_result_list_is_refused(self):
        with self.assertRaises(ValueError):
            scheduled.aggregate([])


class RunFinishedEventTest(unittest.TestCase):
    def _event(self, **overrides):
        fields = dict(
            outcome="completed",
            exit_code=0,
            steps=(("retention", "ok"), ("batch", "ok")),
            failure_codes=(),
            standing_codes=(),
            failed_order_ids=(),
            standing_order_ids=(),
            standing_action_count=0,
            report_directory=None,
        )
        fields.update(overrides)
        return SuccessEvent.run_finished(**fields)

    def test_the_rendered_key_set_is_pinned(self):
        self.assertEqual(
            {
                "event",
                "outcome",
                "exit_code",
                "steps",
                "failure_codes",
                "standing_codes",
                "failed_order_ids",
                "standing_order_ids",
                "failed_order_count",
                "standing_action_count",
                "report_directory",
            },
            set(self._event()),
        )

    def test_codes_and_ids_are_sorted_and_unique(self):
        event = self._event(
            outcome="failed",
            exit_code=1,
            failure_codes=("db_connection_failed", "config_invalid", "config_invalid"),
            failed_order_ids=("B2", "A1", "A1"),
        )
        self.assertEqual(["config_invalid", "db_connection_failed"], event["failure_codes"])
        self.assertEqual(["A1", "B2"], event["failed_order_ids"])
        self.assertEqual(2, event["failed_order_count"])

    def test_each_invalid_input_is_refused(self):
        cases = {
            "unknown outcome": dict(outcome="fine"),
            "exit code disagrees": dict(exit_code=1),
            "unknown step": dict(steps=(("nope", "ok"),)),
            "unknown step outcome": dict(steps=(("batch", "great"),)),
            "duplicate step": dict(steps=(("batch", "ok"), ("batch", "ok"))),
            "failure on a clean outcome": dict(failure_codes=("config_invalid",)),
            "no failure on a failed outcome": dict(outcome="failed", exit_code=1),
            "unknown failure code": dict(
                outcome="failed", exit_code=1, failure_codes=("free text",)
            ),
            "bad order id": dict(failed_order_ids=("../x",)),
            "completed with standing actions": dict(standing_action_count=1),
            "bad report directory": dict(report_directory="reports/x"),
        }
        for name, overrides in cases.items():
            with self.subTest(name):
                with self.assertRaises(ValueError):
                    self._event(**overrides)

    def test_standing_outcome_needs_a_standing_action(self):
        with self.assertRaises(ValueError):
            self._event(outcome="completed_with_standing_actions")
        event = self._event(
            outcome="completed_with_standing_actions",
            standing_action_count=1,
            standing_codes=("awaiting_operator_zip",),
        )
        self.assertEqual(["awaiting_operator_zip"], event["standing_codes"])

    def test_no_key_or_value_carries_a_forbidden_substring(self):
        rendered = json.dumps(dict(self._event(report_directory="20261204T010203000000Z")))
        for forbidden in ("/", "http", "url", "subject", "path", "host", "message"):
            self.assertNotIn(forbidden, rendered)

    def test_the_outcome_to_exit_code_map_is_pinned(self):
        self.assertEqual(
            {
                "completed": 0,
                "completed_with_standing_actions": 0,
                "completed_with_skips": 0,
                "skipped_lock_held": 0,
                "failed": 1,
                "preflight_failed": 1,
                "killed": 143,
            },
            dict(evidence._SCHEDULED_OUTCOME_EXIT_CODES),
        )

    def test_the_new_vocabulary_adds_no_reason_code_or_stage(self):
        self.assertEqual((93, 24), (len(list(ReasonCode)), len(list(evidence.Stage))))


class ArtifactRetentionFinishedEventTest(unittest.TestCase):
    def _event(self, **overrides):
        fields = dict(
            mode="delete",
            keep_superseded=2,
            report_retention_days=90,
            run_retention_days=30,
            reviewed_count=4,
            candidate_count=2,
            candidate_bytes=100,
            deleted_count=2,
            deleted_bytes=100,
            anomaly_count=0,
        )
        fields.update(overrides)
        return SuccessEvent.artifact_retention_finished(**fields)

    def test_a_valid_event_renders_its_closed_fields(self):
        event = self._event()
        self.assertEqual("artifact_retention_finished", event["event"])
        self.assertEqual("delete", event["mode"])

    def test_each_invalid_input_is_refused(self):
        cases = {
            "unknown mode": dict(mode="purge"),
            "candidates exceed reviewed": dict(candidate_count=5),
            "anomalies exceed reviewed": dict(anomaly_count=5),
            "deleted exceed candidates": dict(deleted_count=3),
            "deleted bytes exceed candidate bytes": dict(deleted_bytes=101),
            "list mode deletes": dict(mode="list"),
            "negative count": dict(reviewed_count=-1),
            "bool count": dict(reviewed_count=True),
        }
        for name, overrides in cases.items():
            with self.subTest(name):
                with self.assertRaises(ValueError):
                    self._event(**overrides)

    def test_list_mode_with_nothing_deleted_is_valid(self):
        event = self._event(mode="list", deleted_count=0, deleted_bytes=0)
        self.assertEqual("list", event["mode"])


if __name__ == "__main__":
    unittest.main()
