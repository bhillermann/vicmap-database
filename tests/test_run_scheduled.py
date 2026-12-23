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
import inspect
import io
import json
import os
import re
import select
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
import tomllib
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

import run_scheduled
import read_mailbox
from vicmap_acquire import evidence, publish, runlock, scheduled, scheduled_state, staging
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

    def run_main(self, config: Path | None = None, environ=None, runner=None):
        """Run ``run_scheduled.main`` and return (exit code, stdout, stderr)."""

        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = run_scheduled.main(
                ["--config", str(config or self.config)],
                environ=FAKE_ENVIRON if environ is None else environ,
                clock=self.clock,
                runner=runner,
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

    def test_each_step_requests_its_closing_values(self):
        by_name = {step.name: step for step in scheduled.STEPS}
        retention = {
            "mode": "delete",
            "keep_superseded": 2,
            "report_retention_days": 90,
            "run_retention_days": 30,
        }
        for days in (14, 30):
            with self.subTest(days=days):
                self.assertEqual(retention, dict(by_name["retention"].closing(self.cfg(days))))
        self.assertEqual(
            {"mode": "drop", "older_than_seconds": 1209600},
            dict(by_name["staging_prune"].closing(self.cfg(14))),
        )
        self.assertEqual(
            {"mode": "drop", "older_than_seconds": 2592000},
            dict(by_name["staging_prune"].closing(self.cfg(30))),
        )
        for name in ("batch", "completion"):
            self.assertEqual({}, dict(by_name[name].closing(self.cfg(14))))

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

    def test_last_run_json_carries_the_systemd_invocation_id(self):
        # D-240: the notifier binds the record to MONITOR_INVOCATION_ID.
        self.healthy_stubs()
        invocation_id = "0123456789abcdef0123456789abcdef"

        self.run_main(environ={**FAKE_ENVIRON, "INVOCATION_ID": invocation_id})

        self.assertEqual(invocation_id, self.last_run()["invocation_id"])

    def test_an_absent_or_malformed_invocation_id_is_written_as_null(self):
        for value in (
            None,
            "",
            "0123456789ABCDEF0123456789ABCDEF",
            "0123456789abcdef0123456789abcde",
            "0123456789abcdef0123456789abcdef\n",
            "not-an-invocation-id",
        ):
            with self.subTest(value=value):
                self.healthy_stubs()
                environ = dict(FAKE_ENVIRON)
                if value is not None:
                    environ["INVOCATION_ID"] = value

                self.run_main(environ=environ)

                self.assertIsNone(self.last_run()["invocation_id"])

    def test_only_the_latest_run_is_kept(self):
        self.healthy_stubs()

        self.run_main()
        self.run_main()

        # standing.json (D-198) is the clock file, not a history: one file,
        # replaced in place, holding no per-run record.
        self.assertEqual(
            [".scheduled.lock", "last-run.json", "standing.json", "vicmap.toml"],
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

    def test_a_retention_stub_in_list_mode_fails_the_cycle(self):
        list_mode = SuccessEvent.artifact_retention_finished(
            mode="list",
            keep_superseded=2,
            report_retention_days=90,
            run_retention_days=30,
            reviewed_count=3,
            candidate_count=1,
            candidate_bytes=10,
            deleted_count=0,
            deleted_bytes=0,
            anomaly_count=0,
        )

        code, finished = self._run_with_retention_output([_line(list_mode)])

        self.assertEqual(1, code)
        self.assertEqual(
            ["prune_artifacts.py", "run_baseline.py", "check_baseline.py", "prune_staging.py"],
            [entry["script"] for entry in self.argv_log()],
        )
        self.assertEqual("failed", finished["outcome"])
        self.assertEqual(["step_output_unrecognised"], finished["failure_codes"])
        self.assertEqual(
            ["failed", "ok", "ok", "ok"], [entry["outcome"] for entry in finished["steps"]]
        )
        self.assertIsNone(self.last_run()["last_success"])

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

    def test_the_scheduled_events_add_no_stage_and_only_the_two_retention_reasons(self):
        # 93 at 11-01 (run_finished and artifact_retention_finished added no
        # reason); 11-03 added retention_anomaly and retention_delete_failed;
        # 14-01 added the two database disk reasons, database_insufficient_space
        # and database_free_space_unmeasurable.
        self.assertEqual((97, 24), (len(list(ReasonCode)), len(list(evidence.Stage))))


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


# ----------------------------------------------------------- Task 2: guards

HOLDER_READY_SECONDS = 30.0

_HOLDER_SCRIPT = (
    "import sys, time\n"
    "sys.path.insert(0, sys.argv[1])\n"
    "from pathlib import Path\n"
    "from vicmap_acquire.runlock import acquire_run_lock\n"
    "kwargs = {'lock_file_name': sys.argv[3]} if len(sys.argv) > 3 else {}\n"
    "lock = acquire_run_lock(Path(sys.argv[2]), **kwargs)\n"
    "print('held', flush=True)\n"
    "time.sleep(600)\n"
)


class _Holder:
    """A child process that takes a lock and sleeps (a local copy of
    test_runlock's pattern: no test module imports another)."""

    def __init__(self, directory: Path, lock_file_name: str | None = None) -> None:
        argv = [sys.executable, "-c", _HOLDER_SCRIPT, str(REPO_ROOT), str(directory)]
        if lock_file_name is not None:
            argv.append(lock_file_name)
        self.process = subprocess.Popen(
            argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True
        )
        ready, _, _ = select.select([self.process.stdout], [], [], HOLDER_READY_SECONDS)
        line = self.process.stdout.readline() if ready else ""
        if line.strip() != "held":
            self.kill()
            raise AssertionError(f"the holder never reported held: {line!r}")

    def kill(self) -> None:
        if self.process.poll() is None:
            self.process.send_signal(signal.SIGKILL)
        self.process.wait(timeout=30)
        for stream in (self.process.stdout, self.process.stderr):
            if stream is not None:
                stream.close()


_PROBE_STUB = """\
import json, os, sys
sys.path.insert(0, {repo!r})
from pathlib import Path
from vicmap_acquire.runlock import RunLockHeld, acquire_run_lock
root = Path(sys.argv[2]).parent
def probe(directory, **kwargs):
    try:
        lock = acquire_run_lock(directory, **kwargs)
    except RunLockHeld:
        return "held"
    lock.close()
    return "acquired"
result = {{
    "scheduled": probe(root, lock_file_name=".scheduled.lock"),
    "batch": probe(root / "runs"),
}}
here = os.path.dirname(os.path.abspath(__file__))
Path(here, "probe.json").write_text(json.dumps(result), encoding="utf-8")
for _text in {stdout!r}:
    print(_text, flush=True)
"""


class RunLockKeywordTest(unittest.TestCase):
    def setUp(self) -> None:
        holder = tempfile.TemporaryDirectory()
        self.addCleanup(holder.cleanup)
        self.root = Path(holder.name)

    def test_the_default_still_locks_the_batch_lock_file(self):
        with runlock.acquire_run_lock(self.root):
            self.assertTrue((self.root / ".batch.lock").is_file())
            self.assertFalse((self.root / ".scheduled.lock").exists())

    def test_a_named_lock_file_is_separate_and_0600(self):
        with runlock.acquire_run_lock(self.root, lock_file_name=".scheduled.lock"):
            path = self.root / ".scheduled.lock"
            self.assertEqual(0o600, stat.S_IMODE(path.stat().st_mode))
            # The batch lock is still free while the scheduled one is held.
            runlock.acquire_run_lock(self.root).close()
            with self.assertRaises(runlock.RunLockHeld):
                runlock.acquire_run_lock(self.root, lock_file_name=".scheduled.lock")

    def test_the_lock_file_name_is_keyword_only(self):
        with self.assertRaises(TypeError):
            runlock.acquire_run_lock(self.root, ".scheduled.lock")  # type: ignore[misc]


class LockStandDownTest(_CycleCase):
    def _seed_success(self) -> str:
        self.healthy_stubs()
        code, _stdout, _stderr = self.run_main()
        self.assertEqual(0, code)
        last_success = self.last_run()["last_success"]
        self.assertIsNotNone(last_success)
        (self.stub_dir / ARGV_LOG).unlink()
        return last_success

    def _assert_stood_down_output(self) -> None:
        """Run the cycle once and check what a stand-down prints and runs."""

        code, stdout, _stderr = self.run_main()

        self.assertEqual(0, code)
        self.assertEqual([], self.argv_log())
        finished = self.run_finished(stdout)
        self.assertEqual("skipped_lock_held", finished["outcome"])
        self.assertEqual(0, finished["exit_code"])
        self.assertEqual(["not_run"] * 4, [e["outcome"] for e in finished["steps"]])
        self.assertEqual([], finished["failure_codes"])
        self.assertEqual([], finished["standing_codes"])
        self.assertEqual("not_applicable", finished["report_directory"])

    def _tmp_names(self) -> list[str]:
        return [path.name for path in self.root.rglob("*") if path.name.endswith(".tmp")]

    def test_a_held_scheduled_lock_stands_the_cycle_down(self):
        self._seed_success()
        before = (self.root / "last-run.json").read_bytes()
        holder = _Holder(self.root, ".scheduled.lock")
        self.addCleanup(holder.kill)

        self._assert_stood_down_output()

        # Only the lock holder writes last-run.json (G-11-2a, review WR-01).
        self.assertEqual(before, (self.root / "last-run.json").read_bytes())
        self.assertEqual([], self._tmp_names())

    def test_a_scheduled_lock_stand_down_keeps_a_prior_failed_record(self):
        _write_stub(self.stub_dir, "prune_artifacts.py", stdout=_retention_lines())
        _write_stub(
            self.stub_dir,
            "run_baseline.py",
            stderr=[_line(SafeFailure(ReasonCode.DB_CONNECTION_FAILED))],
            code=1,
        )
        _write_stub(self.stub_dir, "check_baseline.py", stdout=_completion_lines())
        _write_stub(self.stub_dir, "prune_staging.py", stdout=_staging_prune_lines())
        code, _stdout, _stderr = self.run_main()
        self.assertEqual(1, code)
        failed = (self.root / "last-run.json").read_bytes()
        self.assertEqual("failed", self.last_run()["outcome"])
        self.assertEqual(1, self.last_run()["exit_code"])
        (self.stub_dir / ARGV_LOG).unlink()
        holder = _Holder(self.root, ".scheduled.lock")
        self.addCleanup(holder.kill)

        self._assert_stood_down_output()

        self.assertEqual(failed, (self.root / "last-run.json").read_bytes())
        self.assertEqual([], self._tmp_names())

    def test_a_batch_lock_stand_down_keeps_a_prior_failed_record(self):
        # D-230: a hand run holding .batch.lock when the timer's cycle starts
        # must not replace the holder-of-record's failed record.
        _write_stub(self.stub_dir, "prune_artifacts.py", stdout=_retention_lines())
        _write_stub(
            self.stub_dir,
            "run_baseline.py",
            stderr=[_line(SafeFailure(ReasonCode.DB_CONNECTION_FAILED))],
            code=1,
        )
        _write_stub(self.stub_dir, "check_baseline.py", stdout=_completion_lines())
        _write_stub(self.stub_dir, "prune_staging.py", stdout=_staging_prune_lines())
        code, _stdout, _stderr = self.run_main()
        self.assertEqual(1, code)
        failed = (self.root / "last-run.json").read_bytes()
        standing = (self.root / "standing.json").read_bytes()
        self.assertEqual("failed", self.last_run()["outcome"])
        self.assertEqual(1, self.last_run()["exit_code"])
        (self.stub_dir / ARGV_LOG).unlink()
        holder = _Holder(self.root / "runs")
        self.addCleanup(holder.kill)

        self._assert_stood_down_output()

        self.assertEqual(failed, (self.root / "last-run.json").read_bytes())
        self.assertEqual(standing, (self.root / "standing.json").read_bytes())
        self.assertEqual([], self._tmp_names())

    def test_a_held_batch_lock_at_start_up_stands_the_cycle_down(self):
        self._seed_success()
        before = (self.root / "last-run.json").read_bytes()
        holder = _Holder(self.root / "runs")
        self.addCleanup(holder.kill)

        self._assert_stood_down_output()

        # D-230: the .batch.lock stand-down follows the .scheduled.lock rule.
        self.assertEqual(before, (self.root / "last-run.json").read_bytes())
        self.assertEqual([], self._tmp_names())

    def test_a_scheduled_lock_stand_down_with_no_previous_file_writes_nothing(self):
        self.healthy_stubs()
        holder = _Holder(self.root, ".scheduled.lock")
        self.addCleanup(holder.kill)

        code, stdout, _stderr = self.run_main()

        self.assertEqual(0, code)
        self.assertEqual("skipped_lock_held", self.run_finished(stdout)["outcome"])
        self.assertFalse((self.root / "last-run.json").exists())
        self.assertEqual([], self._tmp_names())

    def test_a_batch_lock_stand_down_with_no_previous_file_writes_nothing(self):
        self.healthy_stubs()
        holder = _Holder(self.root / "runs")
        self.addCleanup(holder.kill)

        code, stdout, _stderr = self.run_main()

        self.assertEqual(0, code)
        self.assertEqual("skipped_lock_held", self.run_finished(stdout)["outcome"])
        self.assertFalse((self.root / "last-run.json").exists())
        self.assertFalse((self.root / "standing.json").exists())
        self.assertEqual([], self._tmp_names())

    def test_the_locks_are_released_after_the_cycle(self):
        self.healthy_stubs()

        self.run_main()

        runlock.acquire_run_lock(self.root, lock_file_name=".scheduled.lock").close()
        runlock.acquire_run_lock(self.root / "runs").close()
        self.assertEqual(
            0o600, stat.S_IMODE((self.root / ".scheduled.lock").stat().st_mode)
        )

    def test_during_the_steps_the_scheduled_lock_is_held_and_the_batch_lock_is_free(self):
        _write_stub(self.stub_dir, "prune_artifacts.py", stdout=_retention_lines())
        _write_stub(self.stub_dir, "run_baseline.py", stdout=_batch_lines())
        (self.stub_dir / "check_baseline.py").write_text(
            _PROBE_STUB.format(repo=str(REPO_ROOT), stdout=_completion_lines()),
            encoding="utf-8",
        )
        _write_stub(self.stub_dir, "prune_staging.py", stdout=_staging_prune_lines())

        code, _stdout, _stderr = self.run_main()

        self.assertEqual(0, code)
        probe = json.loads((self.stub_dir / "probe.json").read_text(encoding="utf-8"))
        self.assertEqual({"scheduled": "held", "batch": "acquired"}, probe)


class LockFaultTest(_CycleCase):
    def test_a_symlink_at_the_scheduled_lock_path_is_refused_and_untouched(self):
        self.healthy_stubs()
        target = self.root.parent / "target.txt"
        target.write_text("keep", encoding="utf-8")
        (self.root / ".scheduled.lock").symlink_to(target)

        code, stdout, _stderr = self.run_main()

        self.assertEqual(1, code)
        self.assertEqual([], self.argv_log())
        finished = self.run_finished(stdout)
        self.assertEqual("failed", finished["outcome"])
        self.assertEqual(["scheduled_lock_unavailable"], finished["failure_codes"])
        self.assertEqual(["not_run"] * 4, [e["outcome"] for e in finished["steps"]])
        self.assertEqual("keep", target.read_text(encoding="utf-8"))
        self.assertEqual("failed", self.last_run()["outcome"])

    def test_a_symlink_at_the_batch_lock_path_is_an_unavailable_probe(self):
        self.healthy_stubs()
        runs = self.root / "runs"
        runs.mkdir()
        target = self.root.parent / "batch-target.txt"
        target.write_text("keep", encoding="utf-8")
        (runs / ".batch.lock").symlink_to(target)

        code, stdout, _stderr = self.run_main()

        self.assertEqual(1, code)
        self.assertEqual([], self.argv_log())
        finished = self.run_finished(stdout)
        self.assertEqual("failed", finished["outcome"])
        self.assertEqual(["batch_lock_unavailable"], finished["failure_codes"])
        self.assertEqual("keep", target.read_text(encoding="utf-8"))


class PreflightTest(_CycleCase):
    def _assert_preflight_failed(self, code: int, stdout: str, expected: str) -> dict:
        self.assertEqual(1, code)
        self.assertEqual([], self.argv_log())
        finished = self.run_finished(stdout)
        self.assertEqual("preflight_failed", finished["outcome"])
        self.assertEqual([expected], finished["failure_codes"])
        self.assertEqual(["not_run"] * 4, [e["outcome"] for e in finished["steps"]])
        document = self.last_run()
        self.assertEqual("preflight_failed", document["outcome"])
        return finished

    def test_each_missing_or_blank_secret_fails_preflight_without_leaking_the_others(self):
        for name in scheduled.REQUIRED_SECRET_ENV_VARS:
            for blank in (None, "", "   "):
                with self.subTest(name=name, blank=blank):
                    self.healthy_stubs()
                    environ = {
                        other: f"canary-{other.lower()}-7f3a9c"
                        for other in scheduled.REQUIRED_SECRET_ENV_VARS
                        if other != name
                    }
                    if blank is not None:
                        environ[name] = blank
                    (self.stub_dir / ARGV_LOG).unlink(missing_ok=True)

                    code, stdout, stderr = self.run_main(environ=environ)

                    self._assert_preflight_failed(code, stdout, "secrets_missing")
                    document_text = (self.root / "last-run.json").read_text(encoding="utf-8")
                    for other, value in environ.items():
                        if other == name:
                            continue  # the blank value is not a secret
                        self.assertNotIn(value, stdout)
                        self.assertNotIn(value, stderr)
                        self.assertNotIn(value, document_text)

    def test_a_non_string_secret_value_fails_preflight(self):
        self.healthy_stubs()
        environ = dict(FAKE_ENVIRON)
        environ["TENANT_ID"] = 12345  # type: ignore[assignment]

        code, stdout, _stderr = self.run_main(environ=environ)

        self._assert_preflight_failed(code, stdout, "secrets_missing")

    def test_a_config_without_an_operator_zips_table_passes_preflight(self):
        self.healthy_stubs()
        self.assertNotIn(
            "operator_zips", tomllib.loads(self.config.read_text(encoding="utf-8"))
        )

        code, stdout, _stderr = self.run_main()

        self.assertEqual(0, code)
        self.assertEqual("completed", self.run_finished(stdout)["outcome"])

    def test_an_invalid_operator_zips_table_fails_preflight(self):
        self.healthy_stubs()
        self.config.write_text(
            self.config.read_text(encoding="utf-8") + "\n[operator_zips]\nbogus = 1\n",
            encoding="utf-8",
        )

        code, stdout, _stderr = self.run_main()

        self._assert_preflight_failed(code, stdout, "config_invalid")

    def test_an_invalid_batch_table_fails_preflight(self):
        self.healthy_stubs()
        text = self.config.read_text(encoding="utf-8")
        broken = text.replace("free_space_multiple = 5", "free_space_multiple = 0")
        self.assertNotEqual(text, broken)
        self.config.write_text(broken, encoding="utf-8")

        code, stdout, _stderr = self.run_main()

        self._assert_preflight_failed(code, stdout, "config_invalid")

    def test_an_invalid_inventory_table_fails_preflight(self):
        self.healthy_stubs()
        text = self.config.read_text(encoding="utf-8")
        broken = text.replace("link_retention_days = 15", "link_retention_days = 0")
        self.assertNotEqual(text, broken)
        self.config.write_text(broken, encoding="utf-8")

        code, stdout, _stderr = self.run_main()

        self._assert_preflight_failed(code, stdout, "config_invalid")

    def test_an_invalid_database_table_fails_preflight(self):
        self.healthy_stubs()
        text = self.config.read_text(encoding="utf-8")
        broken = text.replace('staging_schema = "vicmap_staging"', "staging_schema = 7")
        self.assertNotEqual(text, broken)
        self.config.write_text(broken, encoding="utf-8")

        code, stdout, _stderr = self.run_main()

        self._assert_preflight_failed(code, stdout, "config_invalid")

    def test_preflight_runs_before_the_batch_lock_probe(self):
        self.healthy_stubs()
        holder = _Holder(self.root / "runs")
        self.addCleanup(holder.kill)

        code, stdout, _stderr = self.run_main(
            environ={k: v for k, v in FAKE_ENVIRON.items() if k != "TENANT_ID"}
        )

        self._assert_preflight_failed(code, stdout, "secrets_missing")


class LastSuccessCarryForwardTest(_CycleCase):
    def _failing_stubs(self) -> None:
        _write_stub(self.stub_dir, "prune_artifacts.py", stdout=_retention_lines())
        _write_stub(
            self.stub_dir,
            "run_baseline.py",
            stderr=[_line(SafeFailure(ReasonCode.DB_CONNECTION_FAILED))],
            code=1,
        )
        _write_stub(self.stub_dir, "check_baseline.py", stdout=_completion_lines())
        _write_stub(self.stub_dir, "prune_staging.py", stdout=_staging_prune_lines())

    def test_a_failing_run_keeps_the_previous_runs_last_success(self):
        self.healthy_stubs()
        self.run_main()
        first = self.last_run()
        self.assertEqual(first["finished_at"], first["last_success"])

        self._failing_stubs()
        code, _stdout, _stderr = self.run_main()

        self.assertEqual(1, code)
        second = self.last_run()
        self.assertEqual("failed", second["outcome"])
        self.assertEqual(first["finished_at"], second["last_success"])
        self.assertNotEqual(second["finished_at"], second["last_success"])

    def test_a_healthy_run_after_a_failing_one_advances_last_success(self):
        self._failing_stubs()
        self.run_main()
        self.assertIsNone(self.last_run()["last_success"])

        self.healthy_stubs()
        self.run_main()

        document = self.last_run()
        self.assertEqual(document["finished_at"], document["last_success"])

    def test_a_corrupt_previous_file_followed_by_a_failing_run_gives_null(self):
        (self.root / "last-run.json").write_text("{not json", encoding="utf-8")
        self._failing_stubs()

        code, _stdout, _stderr = self.run_main()

        self.assertEqual(1, code)
        self.assertIsNone(self.last_run()["last_success"])

    def test_a_corrupt_previous_file_followed_by_a_healthy_run_uses_this_finish(self):
        (self.root / "last-run.json").write_text("{not json", encoding="utf-8")
        self.healthy_stubs()

        self.run_main()

        document = self.last_run()
        self.assertEqual(document["finished_at"], document["last_success"])

    def test_a_preflight_failure_carries_the_previous_last_success_forward(self):
        self.healthy_stubs()
        self.run_main()
        first = self.last_run()

        self.run_main(config=_write_config(self.root, keep_superseded=-1))

        second = self.last_run()
        self.assertEqual("preflight_failed", second["outcome"])
        self.assertEqual(first["last_success"], second["last_success"])


class EnvNamesPinTest(unittest.TestCase):
    def test_the_required_names_are_the_five_the_steps_read(self):
        self.assertEqual(
            (
                "O365_AUTH_ID",
                "O365_AUTH_SECRET",
                "TENANT_ID",
                "VICMAP_DB_PASSWORD",
                "VICMAP_READER_PASSWORD",
            ),
            scheduled.REQUIRED_SECRET_ENV_VARS,
        )

    def test_the_database_names_match_the_modules_that_read_them(self):
        self.assertIn(staging.PASSWORD_ENV_VAR, scheduled.REQUIRED_SECRET_ENV_VARS)
        self.assertIn(publish.READER_PASSWORD_ENV_VAR, scheduled.REQUIRED_SECRET_ENV_VARS)

    def test_the_mailbox_names_match_the_credential_check(self):
        source = inspect.getsource(read_mailbox._require_credentials)
        for name in ("O365_AUTH_ID", "O365_AUTH_SECRET", "TENANT_ID"):
            self.assertIn(f'"{name}"', source)
            self.assertIn(name, scheduled.REQUIRED_SECRET_ENV_VARS)

    def test_the_lock_file_name_is_pinned(self):
        self.assertEqual(".scheduled.lock", scheduled.SCHEDULED_LOCK_FILE_NAME)

    def test_the_scheduled_module_imports_neither_staging_nor_publish(self):
        source = (REPO_ROOT / "vicmap_acquire" / "scheduled.py").read_text(encoding="utf-8")
        for module in ("staging", "publish"):
            self.assertNotRegex(source, rf"(?m)^\s*(from|import)\s+vicmap_acquire(\.|\s+import\s+.*\b){module}\b")
        for token in ("psycopg", "sqlalchemy", "asyncpg", "pg8000"):
            self.assertNotIn(token, source)


# ------------------------------------------------------- Task 3: SIGTERM

SIGTERM_BOUND_SECONDS = 30.0
POLL_INTERVAL_SECONDS = 0.02

# A retention stand-in that reports its pid and then sleeps far longer than any
# test waits, so only a forwarded SIGTERM ends it in time.
_SLEEPER_STUB = """\
import json, os, sys, time
_here = os.path.dirname(os.path.abspath(__file__))
with open(os.path.join(_here, {log!r}), "a", encoding="utf-8") as handle:
    handle.write(json.dumps({{"script": os.path.basename(__file__), "argv": sys.argv[1:]}}) + "\\n")
with open(os.path.join(_here, "sleeper.pid.tmp"), "w", encoding="utf-8") as handle:
    handle.write(str(os.getpid()))
os.replace(os.path.join(_here, "sleeper.pid.tmp"), os.path.join(_here, "sleeper.pid"))
time.sleep(60)
sys.exit(0)
"""


def _wait_for(predicate, *, what: str, bound: float = SIGTERM_BOUND_SECONDS):
    """Poll ``predicate`` until it returns something truthy, within a bound."""

    deadline = time.monotonic() + bound
    while time.monotonic() < deadline:
        found = predicate()
        if found:
            return found
        time.sleep(POLL_INTERVAL_SECONDS)
    raise AssertionError(f"timed out waiting for {what}")


def _read_pid(path: Path) -> int | None:
    try:
        text = path.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return int(text) if text.isdigit() else None


def _process_is_gone(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    except PermissionError:
        return False
    return False


def _kill_quietly(pid: int | None) -> None:
    if pid is None:
        return
    try:
        os.kill(pid, signal.SIGKILL)
    except OSError:
        pass


def _canned(lines: list[str], returncode: int = 0) -> scheduled.StepRun:
    events = tuple(
        event
        for event in (scheduled.parse_event_line(line + "\n", stream="stdout") for line in lines)
        if event is not None
    )
    return scheduled.StepRun(returncode, events, (), False)


class _SigtermCase(_CycleCase):
    def setUp(self) -> None:
        super().setUp()
        self.pid_file = self.stub_dir / "sleeper.pid"
        self.addCleanup(lambda: _kill_quietly(_read_pid(self.pid_file)))
        # Stands in for whatever handler was installed before the cycle. A
        # SIGTERM that reaches it was NOT intercepted by the cycle: record it
        # and end the sleeper rather than let the signal kill the test run.
        self.previous_calls: list[int] = []

        def previous(signum, frame):
            self.previous_calls.append(signum)
            _kill_quietly(_read_pid(self.pid_file))

        self.previous_handler = previous
        original = signal.signal(signal.SIGTERM, previous)
        self.addCleanup(signal.signal, signal.SIGTERM, original)

    def write_sleeper(self) -> None:
        (self.stub_dir / "prune_artifacts.py").write_text(
            _SLEEPER_STUB.format(log=ARGV_LOG), encoding="utf-8"
        )

    def seed_success(self) -> str:
        """One healthy run, so a later killed run has a last_success to carry."""

        self.healthy_stubs()
        code, _stdout, _stderr = self.run_main()
        self.assertEqual(0, code)
        value = self.last_run()["last_success"]
        self.assertIsNotNone(value)
        (self.stub_dir / ARGV_LOG).unlink()
        return value

    def assertGone(self, pid: int) -> None:
        _wait_for(lambda: _process_is_gone(pid), what=f"process {pid} to be gone")
        self.assertTrue(_process_is_gone(pid))


class InProcessSigtermTest(_SigtermCase):
    def test_a_sigterm_during_retention_is_forwarded_and_still_leaves_the_record(self):
        last_success = self.seed_success()
        self.write_sleeper()
        main_thread = threading.get_ident()
        sent = threading.Event()

        sent_at: list[float] = []

        def deliver() -> None:
            _wait_for(lambda: _read_pid(self.pid_file), what="the sleeper's pid file")
            sent.set()
            sent_at.append(time.monotonic())
            signal.pthread_kill(main_thread, signal.SIGTERM)

        sender = threading.Thread(target=deliver, daemon=True)
        sender.start()

        code, stdout, _stderr = self.run_main()
        returned_at = time.monotonic()
        sender.join(timeout=SIGTERM_BOUND_SECONDS)

        self.assertTrue(sent.is_set())
        # The sleeper sleeps 60 seconds: returning within the bound proves the
        # signal was forwarded to it rather than waited out.
        self.assertLess(returned_at - sent_at[0], SIGTERM_BOUND_SECONDS)
        self.assertEqual([], self.previous_calls, "the cycle did not intercept SIGTERM")
        self.assertEqual(143, code)
        finished = self.run_finished(stdout)
        self.assertEqual("killed", finished["outcome"])
        self.assertEqual(143, finished["exit_code"])
        self.assertEqual(
            ["killed", "not_run", "not_run", "not_run"],
            [entry["outcome"] for entry in finished["steps"]],
        )
        self.assertIn("step_killed", finished["failure_codes"])
        self.assertEqual(["prune_artifacts.py"], [e["script"] for e in self.argv_log()])
        document = self.last_run()
        self.assertEqual("killed", document["outcome"])
        self.assertEqual(143, document["exit_code"])
        self.assertEqual(last_success, document["last_success"])
        self.assertEqual(
            ["killed", "not_run", "not_run", "not_run"],
            [entry["outcome"] for entry in document["steps"]],
        )
        # standing.json is written too (an empty clock set here).
        self.assertEqual(
            {"schema_version": 1, "conditions": []},
            json.loads((self.root / "standing.json").read_text(encoding="utf-8")),
        )
        self.assertGone(_read_pid(self.pid_file))
        # The previous handler is back in place.
        self.assertIs(self.previous_handler, signal.getsignal(signal.SIGTERM))

    def test_the_previous_handler_is_restored_after_a_normal_run_too(self):
        self.healthy_stubs()

        code, _stdout, _stderr = self.run_main()

        self.assertEqual(0, code)
        self.assertIs(self.previous_handler, signal.getsignal(signal.SIGTERM))

    def test_the_handler_is_the_orchestrators_while_a_step_runs(self):
        self.healthy_stubs()
        seen: list[object] = []

        class _Spy:
            def __init__(self, inner) -> None:
                self.inner = inner

            def __call__(self, argv, env, stdout, stderr):
                seen.append(signal.getsignal(signal.SIGTERM))
                return self.inner(argv, env, stdout, stderr)

        code, _stdout, _stderr = self.run_main(runner=_Spy(scheduled.popen_runner))

        self.assertEqual(0, code)
        self.assertEqual(4, len(seen))
        for handler in seen:
            self.assertTrue(callable(handler))
            self.assertIsNot(self.previous_handler, handler)


class FakeRunnerSigtermTest(_SigtermCase):
    """SIGTERM delivered while the batch's ``wait()`` is in progress."""

    class _Process:
        def __init__(self, run, on_wait=None) -> None:
            self.run = run
            self.on_wait = on_wait
            self.terminated = False

        def terminate(self) -> None:
            self.terminated = True

        def wait(self):
            if self.on_wait is not None:
                self.on_wait()
            return self.run

    def runner(self):
        processes: dict[str, FakeRunnerSigtermTest._Process] = {}
        canned = {
            "prune_artifacts.py": _canned(_retention_lines()),
            "check_baseline.py": _canned(_completion_lines()),
            "prune_staging.py": _canned(_staging_prune_lines()),
        }

        def run(argv, env, stdout, stderr):
            script = Path(argv[1]).name
            if script == "run_baseline.py":
                process = self._Process(
                    scheduled.StepRun(-signal.SIGTERM, (), (), False),
                    on_wait=lambda: signal.raise_signal(signal.SIGTERM),
                )
            else:
                process = self._Process(canned[script])
            processes[script] = process
            return process

        run.processes = processes  # type: ignore[attr-defined]
        return run

    def test_a_sigterm_during_the_batch_wait_kills_the_batch_and_skips_the_rest(self):
        runner = self.runner()

        code, stdout, _stderr = self.run_main(runner=runner)

        self.assertEqual([], self.previous_calls)
        self.assertEqual(143, code)
        finished = self.run_finished(stdout)
        self.assertEqual("killed", finished["outcome"])
        self.assertEqual(
            ["ok", "killed", "not_run", "not_run"],
            [entry["outcome"] for entry in finished["steps"]],
        )
        self.assertEqual(["prune_artifacts.py", "run_baseline.py"], list(runner.processes))
        self.assertTrue(runner.processes["run_baseline.py"].terminated)
        self.assertFalse(runner.processes["prune_artifacts.py"].terminated)
        document = self.last_run()
        self.assertEqual("killed", document["outcome"])
        self.assertEqual(
            ["ok", "killed", "not_run", "not_run"],
            [entry["outcome"] for entry in document["steps"]],
        )
        self.assertIsNone(document["last_success"])
        self.assertIs(self.previous_handler, signal.getsignal(signal.SIGTERM))


_DRIVER = """\
import sys
from pathlib import Path
import run_scheduled
sys.exit(run_scheduled.main(["--config", sys.argv[1]], script_dir=Path(sys.argv[2])))
"""


class RealDriverSigtermTest(_CycleCase):
    """A real ``run_scheduled.main`` process, killed the way systemd would."""

    def setUp(self) -> None:
        super().setUp()
        self.pid_file = self.stub_dir / "sleeper.pid"
        self.addCleanup(lambda: _kill_quietly(_read_pid(self.pid_file)))
        home = Path(self.root.parent) / "home"
        home.mkdir()
        # Built from scratch: never a copy of os.environ, so no live credential
        # can reach the driver or the stubs it starts.
        self.env = {
            "PYTHONPATH": str(REPO_ROOT),
            "HOME": str(home),
            **{name: f"fake-{name.lower()}-7f3a9c" for name in scheduled.REQUIRED_SECRET_ENV_VARS},
        }

    def test_a_sigterm_to_the_driver_stops_its_step_and_records_killed(self):
        self.healthy_stubs()
        (self.stub_dir / "prune_artifacts.py").write_text(
            _SLEEPER_STUB.format(log=ARGV_LOG), encoding="utf-8"
        )
        driver = subprocess.Popen(
            [sys.executable, "-c", _DRIVER, str(self.config), str(self.stub_dir)],
            env=self.env,
            cwd=str(self.root.parent),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        self.addCleanup(lambda: driver.poll() is None and driver.kill())
        try:
            pid = _wait_for(lambda: _read_pid(self.pid_file), what="the stub's pid file")
            started = time.monotonic()
            driver.send_signal(signal.SIGTERM)
            stdout, stderr = driver.communicate(timeout=SIGTERM_BOUND_SECONDS)
        finally:
            if driver.poll() is None:
                driver.kill()
                driver.communicate()

        self.assertLess(time.monotonic() - started, SIGTERM_BOUND_SECONDS)
        self.assertEqual(143, driver.returncode, stderr)
        lines = stdout.splitlines()
        finished = [json.loads(line) for line in lines if '"event":"run_finished"' in line]
        self.assertEqual(1, len(finished), stdout)
        self.assertEqual(finished[0], json.loads(lines[-1]))
        self.assertEqual("killed", finished[0]["outcome"])
        self.assertEqual(143, finished[0]["exit_code"])
        document = self.last_run()
        self.assertEqual("killed", document["outcome"])
        self.assertEqual(143, document["exit_code"])
        self.assertEqual(
            ["killed", "not_run", "not_run", "not_run"],
            [entry["outcome"] for entry in document["steps"]],
        )
        self.assertEqual(["prune_artifacts.py"], [e["script"] for e in self.argv_log()])
        self.assertGone(pid)

    def assertGone(self, pid: int) -> None:
        _wait_for(lambda: _process_is_gone(pid), what=f"process {pid} to be gone")
        self.assertTrue(_process_is_gone(pid))


class OffMainThreadTest(_CycleCase):
    def test_no_handler_is_installed_off_the_main_thread(self):
        before = signal.getsignal(signal.SIGTERM)
        outcome: dict[str, object] = {}

        def work() -> None:
            try:
                control = scheduled.CycleControl()
                with scheduled.terminate_on_sigterm(control):
                    outcome["inside"] = signal.getsignal(signal.SIGTERM)
                outcome["ok"] = True
            except BaseException as error:  # pragma: no cover - the failure being tested
                outcome["error"] = error

        worker = threading.Thread(target=work)
        worker.start()
        worker.join(timeout=SIGTERM_BOUND_SECONDS)

        self.assertNotIn("error", outcome)
        self.assertTrue(outcome.get("ok"))
        self.assertIs(before, outcome["inside"])
        self.assertIs(before, signal.getsignal(signal.SIGTERM))

    def test_a_whole_cycle_runs_off_the_main_thread(self):
        self.healthy_stubs()
        results: dict[str, object] = {}

        def work() -> None:
            stdout = io.StringIO()
            try:
                results["code"] = scheduled.run_cycle(
                    self.config,
                    environ=FAKE_ENVIRON,
                    clock=self.clock,
                    script_dir=self.stub_dir,
                    stdout=stdout,
                    stderr=io.StringIO(),
                    control=scheduled.CycleControl(),
                )
            except BaseException as error:  # pragma: no cover
                results["error"] = error

        worker = threading.Thread(target=work)
        worker.start()
        worker.join(timeout=SIGTERM_BOUND_SECONDS)

        self.assertNotIn("error", results)
        self.assertEqual(0, results["code"])


if __name__ == "__main__":
    unittest.main()
