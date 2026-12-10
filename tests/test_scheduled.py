"""Cycle-level tests for the exit contract of ``vicmap_acquire.scheduled`` (RUN-02).

Most cycles here run through a fake runner that returns canned ``StepRun``
objects, so no process is started and the live credentials the dev shell
exports are never reachable. Every event a canned run carries is built with the
real ``SuccessEvent``/``SafeFailure`` constructors and converted with
``json.loads(json.dumps(dict(event)))`` -- the same shape ``parse_event_line``
retains from a child's stdout -- never typed by hand.

The one exception is ``LeakageCanaryTest``: it needs the production reader
threads and the live echo, so it uses the real ``popen_runner``, but against
stub scripts in a temporary ``script_dir`` and with an explicit fake
environment; no test starts a real step script.

The classification rules these tests pin are the exit contract documented in
the ``vicmap_acquire.scheduled`` module docstring (D-194 to D-204; research F2,
F3 and assumptions A1, A2, A3 and A5).
"""

from __future__ import annotations

import contextlib
import io
import json
import re
import stat
import tempfile
import tomllib
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from vicmap_acquire import runlock, scheduled, scheduled_state
from vicmap_acquire.evidence import ReasonCode, SafeFailure, SuccessEvent

REPO_ROOT = Path(__file__).resolve().parent.parent
REPORT_DIRECTORY = "20261204T010203000000Z"
SECOND_REPORT_DIRECTORY = "20261204T010204000000Z"

FAKE_ENVIRON = {
    "O365_AUTH_ID": "fake-auth-id-0001",
    "O365_AUTH_SECRET": "fake-auth-secret-0002",
    "TENANT_ID": "fake-tenant-0003",
    "VICMAP_DB_PASSWORD": "fake-loader-password-0004",
    "VICMAP_READER_PASSWORD": "fake-reader-password-0005",
}

SCRIPTS = {
    "retention": "prune_artifacts.py",
    "batch": "run_baseline.py",
    "completion": "check_baseline.py",
    "staging_prune": "prune_staging.py",
}

_SCHEDULED_TABLE = re.compile(r"(?ms)^\[scheduled\]\n.*?(?=^\[|\Z)")
_SCHEDULED_DEFAULTS = {
    "keep_superseded": 2,
    "report_retention_days": 90,
    "staging_retention_days": 14,
    "run_retention_days": 30,
    "standing_escalation_days": 7,
}

_PLANNED_ACTION = {
    "published": "download",
    "recognised": "recognise_published",
    "skipped_published": "skip_already_published",
    "failed": "download",
    "skipped_disk_space": "download",
    "waiting_for_zip": "wait_for_zip",
    "held_for_review": "hold_for_review",
    "not_processed": "not_processed",
}
_BATCH_COUNT_FIELD = {
    "published": "published_count",
    "recognised": "recognised_count",
    "skipped_published": "skipped_published_count",
    "failed": "failed_count",
    "skipped_disk_space": "skipped_disk_space_count",
    "waiting_for_zip": "waiting_for_zip_count",
    "held_for_review": "held_for_review_count",
    "not_processed": "not_processed_count",
}


# ------------------------------------------------------------------ builders


def _wire(event) -> dict:
    """An event as ``parse_event_line`` would retain it from the child."""

    return json.loads(json.dumps(dict(event)))


def _write_config(root: Path, **overrides: int) -> Path:
    text = (REPO_ROOT / "vicmap.toml").read_text(encoding="utf-8")
    text = _SCHEDULED_TABLE.sub("", text)
    values = {**_SCHEDULED_DEFAULTS, **overrides}
    table = "\n[scheduled]\n" + "".join(f"{key} = {value}\n" for key, value in values.items())
    assert "scheduled" not in tomllib.loads(text)
    path = root / "vicmap.toml"
    path.write_text(text.rstrip("\n") + "\n" + table, encoding="utf-8")
    return path


def _run(returncode: int = 0, stdout=(), stderr=(), overflow: bool = False):
    return scheduled.StepRun(
        returncode=returncode,
        stdout_events=tuple(stdout),
        stderr_events=tuple(stderr),
        overflow=overflow,
    )


def failure(reason: ReasonCode, order_id: str | None = None) -> dict:
    return _wire(SafeFailure(reason, order_id=order_id))


def retention_run(
    *,
    anomaly_count: int = 0,
    returncode: int = 0,
    stderr=(),
    mode: str = "delete",
    keep_superseded: int = 2,
    report_retention_days: int = 90,
    run_retention_days: int = 30,
    candidate_count: int = 1,
    candidate_bytes: int = 10,
    deleted_count: int = 1,
    deleted_bytes: int = 10,
):
    event = SuccessEvent.artifact_retention_finished(
        mode=mode,
        keep_superseded=keep_superseded,
        report_retention_days=report_retention_days,
        run_retention_days=run_retention_days,
        reviewed_count=3,
        candidate_count=candidate_count,
        candidate_bytes=candidate_bytes,
        deleted_count=deleted_count,
        deleted_bytes=deleted_bytes,
        anomaly_count=anomaly_count,
    )
    return _run(returncode, [_wire(event)], stderr)


def record(order_id: str, status: str, reason: str | None = None) -> dict:
    return _wire(
        SuccessEvent.batch_order_recorded(
            order_id=order_id,
            planned_action=_PLANNED_ACTION[status],
            status=status,
            reason=reason,
        )
    )


def batch_run(
    *records: dict,
    returncode: int | None = None,
    result: str | None = None,
    stderr=(),
    report_directory: str = REPORT_DIRECTORY,
):
    """A batch step: the records, then a closing line whose per-status counts
    are derived from them. ``returncode``/``result`` default the way the real
    CLI chooses them (exit 1 only for failed or skipped_disk_space)."""

    counts = {field: 0 for field in _BATCH_COUNT_FIELD.values()}
    for item in records:
        counts[_BATCH_COUNT_FIELD[item["status"]]] += 1
    failing = counts["failed_count"] or counts["skipped_disk_space_count"]
    if returncode is None:
        returncode = 1 if failing else 0
    if result is None:
        result = "completed_with_failures" if failing else "completed"
    closing = SuccessEvent.batch_run_finished(
        report_directory=report_directory,
        result=result,
        order_count=len(records),
        **counts,
    )
    return _run(returncode, [*records, _wire(closing)], stderr)


def complete_order(order_id: str) -> dict:
    return _wire(
        SuccessEvent.completion_order_checked(
            order_id=order_id,
            scan_status="downloadable",
            completion="complete",
            reason="complete",
            table_count=2,
            readable_count=2,
            action=None,
            notes=(),
        )
    )


def waiting_order(order_id: str, scan_status: str = "expired") -> dict:
    return _wire(
        SuccessEvent.completion_order_checked(
            order_id=order_id,
            scan_status=scan_status,
            completion="incomplete",
            reason="waiting_for_zip",
            table_count=0,
            readable_count=0,
            action="supply_zip",
            notes=(),
        )
    )


def incomplete_order(
    order_id: str,
    reason: str = "never_processed",
    action: str = "rerun_batch",
    scan_status: str = "downloadable",
) -> dict:
    return _wire(
        SuccessEvent.completion_order_checked(
            order_id=order_id,
            scan_status=scan_status,
            completion="incomplete",
            reason=reason,
            table_count=0,
            readable_count=0,
            action=action,
            notes=(),
        )
    )


def completion_run(
    *orders: dict,
    unclassified: int = 0,
    returncode: int | None = None,
    stderr=(),
    report_directory: str = SECOND_REPORT_DIRECTORY,
):
    complete = sum(1 for item in orders if item["completion"] == "complete")
    incomplete = len(orders) - complete
    result = (
        "complete" if orders and not incomplete and not unclassified else "incomplete"
    )
    closing = SuccessEvent.completion_check_finished(
        report_directory=report_directory,
        result=result,
        order_count=len(orders),
        complete_count=complete,
        incomplete_count=incomplete,
        informational_count=0,
        untrusted_reference_count=0,
        unclassified_mail_count=unclassified,
        scan_action="review_unclassified_mail" if unclassified else None,
    )
    if returncode is None:
        returncode = 0 if result == "complete" else 1
    return _run(returncode, [*orders, _wire(closing)], stderr)


def staging_run(
    *,
    returncode: int = 0,
    stderr=(),
    days: int = 14,
    mode: str = "drop",
    older_than_seconds: int | None = None,
):
    event = SuccessEvent.staging_prune_finished(
        mode=mode,
        older_than_seconds=days * 86400 if older_than_seconds is None else older_than_seconds,
        table_count=0,
        candidate_count=0,
        candidate_bytes=0,
        dropped_count=0,
        dropped_bytes=0,
    )
    return _run(returncode, [_wire(event)], stderr)


def healthy_runs() -> dict[str, scheduled.StepRun]:
    return {
        "retention": retention_run(),
        "batch": batch_run(record("TRC001", "published")),
        "completion": completion_run(complete_order("TRC001")),
        "staging_prune": staging_run(),
    }


class _FakeProcess:
    def __init__(self, run: scheduled.StepRun) -> None:
        self._run = run

    def terminate(self) -> None:
        pass

    def wait(self) -> scheduled.StepRun:
        return self._run


class _FakeRunner:
    """Records every argv and answers each script with a canned ``StepRun``."""

    def __init__(self, runs: dict[str, scheduled.StepRun]) -> None:
        self.runs = {SCRIPTS[name]: run for name, run in runs.items()}
        self.argv: list[list[str]] = []

    def __call__(self, argv, env, stdout, stderr):
        self.argv.append(list(argv))
        return _FakeProcess(self.runs[Path(argv[1]).name])

    @property
    def scripts(self) -> list[str]:
        return [Path(argv[1]).name for argv in self.argv]


# ----------------------------------------------------------------- the base


class _CycleCase(unittest.TestCase):
    def setUp(self) -> None:
        holder = tempfile.TemporaryDirectory()
        self.addCleanup(holder.cleanup)
        self.root = Path(holder.name) / "config"
        self.root.mkdir()
        self.config = _write_config(self.root)
        self.now = datetime(2026, 12, 4, 1, 2, 3, tzinfo=timezone.utc)
        self._ticks = 0

    def clock(self) -> datetime:
        self._ticks += 1
        return self.now + timedelta(seconds=self._ticks)

    def cycle(self, **overrides: scheduled.StepRun):
        """Run one cycle over healthy canned steps with ``overrides`` swapped
        in. Returns (exit code, run_finished event, last-run.json, runner)."""

        return self.cycle_with(self.runner(**overrides))

    def runner(self, **overrides: scheduled.StepRun) -> _FakeRunner:
        return _FakeRunner({**healthy_runs(), **overrides})

    def cycle_with(self, runner: _FakeRunner, *, steps=scheduled.STEPS, config=None):
        stdout = io.StringIO()
        code = scheduled.run_cycle(
            config or self.config,
            environ=FAKE_ENVIRON,
            clock=self.clock,
            runner=runner,
            steps=steps,
            script_dir=Path("/scripts-never-run"),
            stdout=stdout,
            stderr=io.StringIO(),
        )
        lines = stdout.getvalue().splitlines()
        finished = [json.loads(line) for line in lines if '"event":"run_finished"' in line]
        self.assertEqual(1, len(finished), finished)
        self.assertEqual(finished[0], json.loads(lines[-1]))
        return code, finished[0], self.last_run(), runner

    def last_run(self) -> dict:
        return json.loads((self.root / "last-run.json").read_text(encoding="utf-8"))

    def assertHardFailure(self, code, finished, document, *, codes=(), order_ids=()):
        self.assertEqual(1, code)
        self.assertEqual("failed", finished["outcome"])
        self.assertEqual(1, finished["exit_code"])
        self.assertEqual("failed", document["outcome"])
        for item in codes:
            self.assertIn(item, finished["failure_codes"])
            self.assertIn(item, document["failure_codes"])
        for item in order_ids:
            self.assertIn(item, finished["failed_order_ids"])
            self.assertIn(item, document["failed_order_ids"])
        self.assertIsNone(document["last_success"])


# ------------------------------------------------------------------- tests


class StepOrderTest(_CycleCase):
    def test_the_four_steps_run_in_order_with_exact_argv(self):
        code, finished, document, runner = self.cycle()

        self.assertEqual(0, code)
        self.assertEqual(
            ["prune_artifacts.py", "run_baseline.py", "check_baseline.py", "prune_staging.py"],
            runner.scripts,
        )
        config = str(self.config)
        self.assertEqual(
            [
                ["--config", config, "--yes"],
                ["--config", config],
                ["--config", config],
                ["--config", config, "--older-than", "14d", "--yes"],
            ],
            [argv[2:] for argv in runner.argv],
        )
        self.assertEqual("completed", finished["outcome"])
        self.assertEqual(
            ["retention", "batch", "completion", "staging_prune"],
            [entry["step"] for entry in document["steps"]],
        )

    def test_the_staging_age_follows_the_configured_retention_days(self):
        for days in (14, 30):
            with self.subTest(days=days):
                _write_config(self.root, staging_retention_days=days)
                code, finished, _document, runner = self.cycle(
                    staging_prune=staging_run(days=days)
                )
                self.assertEqual(
                    ["--config", str(self.config), "--older-than", f"{days}d", "--yes"],
                    runner.argv[3][2:],
                )
                self.assertEqual(0, code)
                self.assertEqual("completed", finished["outcome"])

    def test_a_reversed_step_table_runs_reversed(self):
        runner = self.runner()

        code, finished, document, _ = self.cycle_with(
            runner, steps=tuple(reversed(scheduled.STEPS))
        )

        self.assertEqual(0, code)
        self.assertEqual(
            ["prune_staging.py", "check_baseline.py", "run_baseline.py", "prune_artifacts.py"],
            runner.scripts,
        )
        self.assertEqual(
            ["staging_prune", "completion", "batch", "retention"],
            [entry["step"] for entry in document["steps"]],
        )

    def test_each_step_failing_in_turn_leaves_every_later_step_run(self):
        failing = {
            "retention": retention_run(
                anomaly_count=1,
                returncode=1,
                stderr=[failure(ReasonCode.RETENTION_ANOMALY)],
            ),
            "batch": _run(1, stderr=[failure(ReasonCode.DB_CONNECTION_FAILED)]),
            "completion": _run(1, stderr=[failure(ReasonCode.DB_CONNECTION_FAILED)]),
            "staging_prune": _run(1, stderr=[failure(ReasonCode.DB_CONNECTION_FAILED)]),
        }
        for name, run in failing.items():
            with self.subTest(step=name):
                code, finished, document, runner = self.cycle(**{name: run})
                self.assertEqual(1, code)
                self.assertEqual(4, len(runner.argv))
                self.assertEqual(
                    ["failed" if step == name else "ok" for step in SCRIPTS],
                    [entry["outcome"] for entry in finished["steps"]],
                )


class HardFailureTest(_CycleCase):
    def test_an_injected_failure_in_any_one_step_exits_one(self):
        for name in SCRIPTS:
            with self.subTest(step=name):
                run = _run(1, stderr=[failure(ReasonCode.DB_CONNECTION_FAILED)])
                code, finished, document, runner = self.cycle(**{name: run})

                self.assertHardFailure(
                    code, finished, document, codes=["db_connection_failed"]
                )
                self.assertEqual(4, len(runner.argv))
                self.assertEqual(
                    "failed",
                    {entry["step"]: entry["outcome"] for entry in document["steps"]}[name],
                )


class StandingExitTest(_CycleCase):
    def test_a_waiting_order_seen_by_batch_and_completion_is_one_standing_entry(self):
        code, finished, document, _ = self.cycle(
            batch=batch_run(
                record("TRC001", "published"),
                record("EXP001", "waiting_for_zip", "awaiting_operator_zip"),
            ),
            completion=completion_run(complete_order("TRC001"), waiting_order("EXP001")),
        )

        self.assertEqual(0, code)
        self.assertEqual("completed_with_standing_actions", finished["outcome"])
        self.assertEqual(0, finished["exit_code"])
        self.assertEqual([], finished["failure_codes"])
        self.assertEqual(["awaiting_operator_zip"], finished["standing_codes"])
        self.assertEqual(["EXP001"], finished["standing_order_ids"])
        self.assertEqual(1, finished["standing_action_count"])
        self.assertEqual(
            ["ok", "standing", "standing", "ok"],
            [entry["outcome"] for entry in finished["steps"]],
        )
        self.assertEqual(
            [
                {
                    "code": "awaiting_operator_zip",
                    "order_id": "EXP001",
                    "first_seen": "2026-12-04T01:02:04.000000+00:00",
                    "escalated": False,
                }
            ],
            document["standing_actions"],
        )
        self.assertEqual("completed_with_standing_actions", document["outcome"])
        self.assertEqual(document["finished_at"], document["last_success"])

    def test_a_standing_cycle_after_a_failure_advances_last_success(self):
        self.cycle(batch=_run(1, stderr=[failure(ReasonCode.DB_CONNECTION_FAILED)]))
        self.assertIsNone(self.last_run()["last_success"])

        _code, _finished, document, _ = self.cycle(
            completion=completion_run(waiting_order("EXP001")),
            batch=batch_run(record("EXP001", "waiting_for_zip", "awaiting_operator_zip")),
        )

        self.assertEqual(document["finished_at"], document["last_success"])

    def test_the_batch_step_alone_can_be_standing(self):
        code, finished, document, _ = self.cycle(
            batch=batch_run(record("EXP001", "waiting_for_zip", "awaiting_operator_zip"))
        )

        self.assertEqual(0, code)
        self.assertEqual("completed_with_standing_actions", finished["outcome"])
        self.assertEqual("standing", finished["steps"][1]["outcome"])
        self.assertEqual(["awaiting_operator_zip"], document["steps"][1]["codes"])
        self.assertEqual(["EXP001"], document["steps"][1]["order_ids"])

    def test_the_standing_step_carries_its_report_directory(self):
        _code, _finished, document, _ = self.cycle(
            batch=batch_run(record("EXP001", "waiting_for_zip", "awaiting_operator_zip"))
        )

        self.assertEqual(REPORT_DIRECTORY, document["steps"][1]["report_directory"])


class UnclassifiedMailStandingTest(_CycleCase):
    def test_unclassified_mail_alone_is_a_scan_level_standing_action(self):
        code, finished, document, _ = self.cycle(
            completion=completion_run(complete_order("TRC001"), unclassified=2)
        )

        self.assertEqual(0, code)
        self.assertEqual("completed_with_standing_actions", finished["outcome"])
        self.assertEqual(["unclassified_mail"], finished["standing_codes"])
        self.assertEqual([], finished["standing_order_ids"])
        self.assertEqual(1, finished["standing_action_count"])
        self.assertEqual(
            [
                {
                    "code": "unclassified_mail",
                    "order_id": None,
                    "first_seen": "2026-12-04T01:02:04.000000+00:00",
                    "escalated": False,
                }
            ],
            document["standing_actions"],
        )
        self.assertEqual(document["finished_at"], document["last_success"])

    def test_unclassified_mail_beside_an_expired_waiting_order_is_two_entries(self):
        code, finished, document, _ = self.cycle(
            batch=batch_run(record("EXP001", "waiting_for_zip", "awaiting_operator_zip")),
            completion=completion_run(waiting_order("EXP001"), unclassified=1),
        )

        self.assertEqual(0, code)
        self.assertEqual(
            ["awaiting_operator_zip", "unclassified_mail"], finished["standing_codes"]
        )
        self.assertEqual(2, finished["standing_action_count"])
        self.assertEqual(2, len(document["standing_actions"]))

    def test_unclassified_mail_with_zero_in_scope_orders_is_hard(self):
        code, finished, document, _ = self.cycle(
            completion=completion_run(unclassified=3)
        )

        self.assertHardFailure(code, finished, document, codes=["completion_no_orders"])
        self.assertEqual([], finished["standing_codes"])

    def test_unclassified_mail_does_not_mask_a_hard_failure(self):
        code, finished, document, _ = self.cycle(
            batch=batch_run(record("HLD001", "held_for_review")),
            completion=completion_run(complete_order("TRC001"), unclassified=1),
        )

        self.assertHardFailure(
            code, finished, document, codes=["held_for_review"], order_ids=["HLD001"]
        )


class StaysHardTest(_CycleCase):
    def test_held_for_review_is_hard(self):
        code, finished, document, _ = self.cycle(
            batch=batch_run(record("HLD001", "held_for_review", "needs_review_anomaly"))
        )

        self.assertHardFailure(
            code, finished, document, codes=["held_for_review"], order_ids=["HLD001"]
        )

    def test_skipped_disk_space_is_hard_with_its_reason(self):
        code, finished, document, _ = self.cycle(
            batch=batch_run(
                record(
                    "DSK001",
                    "skipped_disk_space",
                    ReasonCode.BATCH_INSUFFICIENT_SPACE_FOR_DOWNLOAD.value,
                )
            )
        )

        self.assertHardFailure(
            code,
            finished,
            document,
            codes=["batch_insufficient_space_for_download"],
            order_ids=["DSK001"],
        )

    def test_a_failed_order_is_hard_with_its_reason(self):
        code, finished, document, _ = self.cycle(
            batch=batch_run(
                record("BAD001", "failed", ReasonCode.DB_CONNECTION_FAILED.value),
                stderr=[failure(ReasonCode.DB_CONNECTION_FAILED, "BAD001")],
            )
        )

        self.assertHardFailure(
            code, finished, document, codes=["db_connection_failed"], order_ids=["BAD001"]
        )

    def test_a_kept_drop_file_is_hard(self):
        code, finished, document, _ = self.cycle(
            batch=batch_run(
                record("TRC001", "published"),
                returncode=1,
                result="completed_with_failures",
                stderr=[failure(ReasonCode.ZIP_DROP_FILE_NOT_REMOVED)],
            )
        )

        self.assertHardFailure(
            code, finished, document, codes=["zip_drop_file_not_removed"]
        )

    def test_a_cleanup_failure_at_exit_zero_is_hard(self):
        code, finished, document, _ = self.cycle(
            batch=batch_run(
                record("TRC001", "published", ReasonCode.BATCH_CLEANUP_FAILED.value),
                stderr=[failure(ReasonCode.BATCH_CLEANUP_FAILED, "TRC001")],
            )
        )

        self.assertHardFailure(
            code, finished, document, codes=["batch_cleanup_failed"], order_ids=["TRC001"]
        )

    def test_a_record_with_a_failure_reason_is_hard_even_without_a_stderr_line(self):
        code, finished, document, _ = self.cycle(
            batch=batch_run(
                record("TRC001", "published", ReasonCode.BATCH_CLEANUP_FAILED.value)
            )
        )

        self.assertHardFailure(
            code, finished, document, codes=["batch_cleanup_failed"], order_ids=["TRC001"]
        )

    def test_a_stderr_failure_at_exit_zero_is_hard_on_every_step(self):
        runs = {
            "retention": retention_run(stderr=[failure(ReasonCode.BATCH_CLEANUP_FAILED)]),
            "completion": completion_run(
                complete_order("TRC001"),
                stderr=[failure(ReasonCode.BATCH_CLEANUP_FAILED)],
            ),
            "staging_prune": staging_run(stderr=[failure(ReasonCode.BATCH_CLEANUP_FAILED)]),
        }
        for name, run in runs.items():
            with self.subTest(step=name):
                code, finished, document, _ = self.cycle(**{name: run})
                self.assertHardFailure(
                    code, finished, document, codes=["batch_cleanup_failed"]
                )

    def test_a_downloadable_incomplete_order_is_hard(self):
        code, finished, document, _ = self.cycle(
            completion=completion_run(incomplete_order("NEW001"))
        )

        self.assertHardFailure(
            code, finished, document, codes=["completion_incomplete"], order_ids=["NEW001"]
        )

    def test_a_waiting_order_that_is_still_downloadable_is_hard(self):
        code, finished, document, _ = self.cycle(
            completion=completion_run(waiting_order("NEW001", scan_status="downloadable"))
        )

        self.assertHardFailure(
            code, finished, document, codes=["completion_incomplete"], order_ids=["NEW001"]
        )

    def test_an_expired_order_incomplete_for_another_reason_is_hard(self):
        code, finished, document, _ = self.cycle(
            completion=completion_run(
                incomplete_order("OLD001", scan_status="expired", reason="table_missing",
                                 action="investigate_published_tables")
            )
        )

        self.assertHardFailure(
            code, finished, document, codes=["completion_incomplete"], order_ids=["OLD001"]
        )

    def test_zero_in_scope_orders_is_hard(self):
        code, finished, document, _ = self.cycle(completion=completion_run())

        self.assertHardFailure(code, finished, document, codes=["completion_no_orders"])

    def test_a_standing_condition_never_masks_a_hard_failure(self):
        code, finished, document, _ = self.cycle(
            batch=batch_run(
                record("EXP001", "waiting_for_zip", "awaiting_operator_zip"),
                record("HLD001", "held_for_review"),
            ),
            completion=completion_run(waiting_order("EXP001")),
        )

        self.assertHardFailure(
            code, finished, document, codes=["held_for_review"], order_ids=["HLD001"]
        )
        # The still-standing order stays listed, so its clock is not lost.
        self.assertEqual(["EXP001"], finished["standing_order_ids"])
        self.assertEqual(1, finished["standing_action_count"])

    def test_a_retention_anomaly_is_hard(self):
        code, finished, document, _ = self.cycle(
            retention=retention_run(
                anomaly_count=1,
                returncode=1,
                stderr=[failure(ReasonCode.RETENTION_ANOMALY)],
            )
        )

        self.assertHardFailure(code, finished, document, codes=["retention_anomaly"])
        self.assertNotIn("step_output_unrecognised", finished["failure_codes"])
        self.assertNotIn("step_output_unrecognised", document["failure_codes"])


class NotProcessedIsOkTest(_CycleCase):
    """Research A2: an order with an order issue or no ready notification is
    recorded as not_processed; it is neither standing nor a failure."""

    def test_not_processed_records_leave_the_cycle_completed(self):
        code, finished, document, _ = self.cycle(
            batch=batch_run(
                record("NOP001", "not_processed", "order_issue"),
                record("NOP002", "not_processed", "no_ready_notification"),
                record("TRC001", "skipped_published", "already_published"),
            )
        )

        self.assertEqual(0, code)
        self.assertEqual("completed", finished["outcome"])
        self.assertEqual("ok", finished["steps"][1]["outcome"])
        self.assertEqual(document["finished_at"], document["last_success"])


class MidCycleLockTest(_CycleCase):
    def _lock_held(self) -> scheduled.StepRun:
        return _run(1, stderr=[failure(ReasonCode.BATCH_LOCK_HELD)])

    def test_a_batch_that_finds_the_lock_held_is_skipped_and_the_rest_still_run(self):
        self.cycle()
        seeded = self.last_run()["last_success"]
        self.assertIsNotNone(seeded)

        code, finished, document, runner = self.cycle(batch=self._lock_held())

        self.assertEqual(0, code)
        self.assertEqual(4, len(runner.argv))
        self.assertEqual("completed_with_skips", finished["outcome"])
        self.assertEqual(0, finished["exit_code"])
        self.assertEqual(
            ["ok", "skipped", "ok", "ok"], [entry["outcome"] for entry in finished["steps"]]
        )
        self.assertEqual([], finished["failure_codes"])
        self.assertEqual(["batch_lock_held"], document["steps"][1]["codes"])
        self.assertEqual("completed_with_skips", document["outcome"])
        self.assertEqual(seeded, document["last_success"])
        self.assertNotEqual(document["finished_at"], document["last_success"])

    def test_a_skip_with_no_previous_success_leaves_last_success_null(self):
        _code, _finished, document, _ = self.cycle(completion=self._lock_held())

        self.assertIsNone(document["last_success"])
        self.assertEqual("skipped", document["steps"][2]["outcome"])

    def test_every_step_can_be_skipped_by_the_lock(self):
        for name in SCRIPTS:
            with self.subTest(step=name):
                code, finished, _document, _ = self.cycle(**{name: self._lock_held()})
                self.assertEqual(0, code)
                self.assertEqual("completed_with_skips", finished["outcome"])

    def test_a_lock_failure_beside_another_failure_is_hard(self):
        code, finished, document, _ = self.cycle(
            batch=_run(
                1,
                stderr=[
                    failure(ReasonCode.BATCH_LOCK_HELD),
                    failure(ReasonCode.DB_CONNECTION_FAILED),
                ],
            )
        )

        self.assertHardFailure(
            code, finished, document, codes=["batch_lock_held", "db_connection_failed"]
        )

    def test_a_lock_failure_with_order_lines_is_hard(self):
        run = batch_run(
            record("TRC001", "published"),
            returncode=1,
            result="completed_with_failures",
            stderr=[failure(ReasonCode.BATCH_LOCK_HELD)],
        )
        code, finished, document, _ = self.cycle(batch=run)

        self.assertEqual(1, code)
        self.assertEqual("failed", finished["outcome"])

    def test_a_skip_beside_a_hard_failure_is_still_a_failed_cycle(self):
        code, finished, document, _ = self.cycle(
            batch=self._lock_held(),
            completion=_run(1, stderr=[failure(ReasonCode.DB_CONNECTION_FAILED)]),
        )

        self.assertHardFailure(code, finished, document, codes=["db_connection_failed"])
        self.assertEqual("skipped", finished["steps"][1]["outcome"])

    def test_a_skip_beside_a_standing_condition_does_not_advance_last_success(self):
        code, finished, document, _ = self.cycle(
            batch=self._lock_held(),
            completion=completion_run(waiting_order("EXP001")),
        )

        self.assertEqual(0, code)
        self.assertEqual("completed_with_skips", finished["outcome"])
        self.assertEqual(["EXP001"], finished["standing_order_ids"])
        self.assertIsNone(document["last_success"])


class KillWithoutFlagTest(_CycleCase):
    def test_a_step_killed_by_an_outside_signal_is_a_hard_failure(self):
        for returncode in (-9, -15, 143):
            with self.subTest(returncode=returncode):
                code, finished, document, runner = self.cycle(
                    completion=_run(returncode)
                )

                self.assertHardFailure(code, finished, document, codes=["step_killed"])
                self.assertEqual(4, len(runner.argv))
                self.assertEqual("failed", finished["steps"][2]["outcome"])

    def test_the_terminated_flag_classifies_a_step_as_killed(self):
        result = scheduled.classify_step("batch", _run(143), terminated=True)

        self.assertEqual("killed", result.outcome)
        self.assertEqual(("step_killed",), result.failure_codes)


class UnrecognisedTest(_CycleCase):
    def assertUnrecognised(self, step: str, run: scheduled.StepRun):
        code, finished, document, _ = self.cycle(**{step: run})
        self.assertHardFailure(code, finished, document, codes=["step_output_unrecognised"])
        return finished

    def test_exit_zero_with_no_closing_event_is_unrecognised_on_every_step(self):
        for name in SCRIPTS:
            with self.subTest(step=name):
                self.assertUnrecognised(name, _run(0))

    def test_an_unknown_failure_reason_is_unrecognised(self):
        forged = failure(ReasonCode.DB_CONNECTION_FAILED)
        forged["reason"] = "definitely_not_a_reason"

        self.assertUnrecognised("batch", _run(1, stderr=[forged]))

    def test_a_record_failing_revalidation_is_unrecognised(self):
        good = batch_run(record("TRC001", "published"))
        forged = dict(good.stdout_events[0])
        forged["status"] = "definitely_fine"

        self.assertUnrecognised(
            "batch", _run(0, [forged, good.stdout_events[1]])
        )

    def test_rc_one_with_a_completed_result_is_unrecognised(self):
        self.assertUnrecognised(
            "batch", batch_run(record("TRC001", "published"), returncode=1)
        )

    def test_rc_zero_with_an_incomplete_completion_result_is_unrecognised(self):
        self.assertUnrecognised(
            "completion",
            completion_run(waiting_order("EXP001"), returncode=0),
        )

    def test_a_record_count_unequal_to_order_count_is_unrecognised(self):
        good = batch_run(record("TRC001", "published"), record("TRC002", "published"))
        self.assertUnrecognised(
            "batch", _run(0, [good.stdout_events[0], good.stdout_events[2]])
        )

    def test_a_completion_record_count_unequal_to_order_count_is_unrecognised(self):
        good = completion_run(complete_order("TRC001"), complete_order("TRC002"))
        self.assertUnrecognised(
            "completion", _run(0, [good.stdout_events[0], good.stdout_events[2]])
        )

    def test_a_waiting_record_with_another_reason_is_unrecognised(self):
        self.assertUnrecognised(
            "batch", batch_run(record("EXP001", "waiting_for_zip", "order_issue"))
        )

    def test_a_repeated_closing_event_is_unrecognised(self):
        good = retention_run()
        self.assertUnrecognised(
            "retention", _run(0, [good.stdout_events[0], good.stdout_events[0]])
        )

    def test_overflow_is_unrecognised(self):
        self.assertUnrecognised("staging_prune", _run(0, overflow=True))

    def test_an_event_belonging_to_another_step_is_unrecognised(self):
        self.assertUnrecognised("retention", staging_run())

    def test_a_standing_looking_pair_with_an_unrecognised_extra_is_hard(self):
        good = batch_run(record("EXP001", "waiting_for_zip", "awaiting_operator_zip"))
        forged = dict(good.stdout_events[0])
        forged["note"] = "extra key"
        self.assertUnrecognised("batch", _run(0, [forged, good.stdout_events[1]]))


class RequestedClosingTest(_CycleCase):
    """G-11-2b: a prune closing line must echo the mode and policy the cycle
    requested, or the step is step_output_unrecognised (D-195)."""

    def assertMismatch(self, step: str, run: scheduled.StepRun, *, extra_codes=()):
        code, finished, document, runner = self.cycle(**{step: run})

        self.assertHardFailure(
            code, finished, document, codes=["step_output_unrecognised", *extra_codes]
        )
        self.assertEqual(4, len(runner.argv))
        self.assertEqual(
            ["failed" if name == step else "ok" for name in SCRIPTS],
            [entry["outcome"] for entry in finished["steps"]],
        )
        return finished

    def test_a_retention_closing_in_list_mode_fails_the_cycle(self):
        self.assertMismatch(
            "retention", retention_run(mode="list", deleted_count=0, deleted_bytes=0)
        )

    def test_each_retention_field_is_cross_checked(self):
        cases = {
            "mode": retention_run(mode="list", deleted_count=0, deleted_bytes=0),
            "keep_superseded": retention_run(keep_superseded=99),
            "report_retention_days": retention_run(report_retention_days=1),
            "run_retention_days": retention_run(run_retention_days=3650),
        }
        for field, run in cases.items():
            with self.subTest(field=field):
                self.assertMismatch("retention", run)

    def test_each_staging_field_is_cross_checked(self):
        cases = {
            "mode": staging_run(mode="list"),
            "older_than_seconds_short": staging_run(older_than_seconds=3600),
            "older_than_seconds_long": staging_run(days=30),
        }
        for field, run in cases.items():
            with self.subTest(field=field):
                self.assertMismatch("staging_prune", run)

    def test_a_list_mode_closing_beside_an_anomaly_carries_both_codes(self):
        self.assertMismatch(
            "retention",
            retention_run(
                mode="list",
                deleted_count=0,
                deleted_bytes=0,
                anomaly_count=1,
                returncode=1,
                stderr=[failure(ReasonCode.RETENTION_ANOMALY)],
            ),
            extra_codes=["retention_anomaly"],
        )

    def test_a_zero_candidate_closing_with_the_requested_values_stays_ok(self):
        code, finished, _document, _runner = self.cycle(
            retention=retention_run(
                candidate_count=0, candidate_bytes=0, deleted_count=0, deleted_bytes=0
            ),
            staging_prune=staging_run(),
        )

        self.assertEqual(0, code)
        self.assertEqual("completed", finished["outcome"])

    def test_a_lock_only_prune_step_is_still_skipped(self):
        lock_held = _run(1, stderr=[failure(ReasonCode.BATCH_LOCK_HELD)])
        for name in ("retention", "staging_prune"):
            with self.subTest(step=name):
                code, finished, _document, _runner = self.cycle(**{name: lock_held})
                self.assertEqual(0, code)
                self.assertEqual("completed_with_skips", finished["outcome"])
                self.assertEqual(
                    ["skipped" if step == name else "ok" for step in SCRIPTS],
                    [entry["outcome"] for entry in finished["steps"]],
                )


class ExpectedClosingGuardTest(unittest.TestCase):
    """classify_step cannot be called for a prune without the full expectation."""

    RETENTION = {
        "mode": "delete",
        "keep_superseded": 2,
        "report_retention_days": 90,
        "run_retention_days": 30,
    }
    STAGING = {"mode": "drop", "older_than_seconds": 14 * 86400}

    def test_a_prune_step_refuses_a_missing_partial_or_extra_expectation(self):
        runs = {"retention": retention_run(), "staging_prune": staging_run()}
        full = {"retention": self.RETENTION, "staging_prune": self.STAGING}
        for name, run in runs.items():
            partial = dict(full[name])
            partial.pop("mode")
            extra = {**full[name], "extra": 1}
            for label, expected in (("omitted", None), ("empty", {}), ("partial", partial), ("extra", extra)):
                with self.subTest(step=name, expectation=label):
                    kwargs = {} if expected is None else {"expected_closing": expected}
                    with self.assertRaises(ValueError):
                        scheduled.classify_step(name, run, **kwargs)
            with self.subTest(step=name, expectation="full"):
                result = scheduled.classify_step(name, run, expected_closing=full[name])
                self.assertEqual("ok", result.outcome)

    def test_the_guard_holds_on_a_terminated_step_too(self):
        with self.assertRaises(ValueError):
            scheduled.classify_step("retention", _run(143), terminated=True)

    def test_batch_and_completion_take_no_expectation(self):
        runs = {
            "batch": batch_run(record("TRC001", "published")),
            "completion": completion_run(complete_order("TRC001")),
        }
        for name, run in runs.items():
            for label, kwargs in (("omitted", {}), ("none", {"expected_closing": None}), ("empty", {"expected_closing": {}})):
                with self.subTest(step=name, expectation=label):
                    self.assertEqual("ok", scheduled.classify_step(name, run, **kwargs).outcome)
            with self.subTest(step=name, expectation="non-empty"):
                with self.assertRaises(ValueError):
                    scheduled.classify_step(name, run, expected_closing={"mode": "delete"})


class OrderingTest(_CycleCase):
    def test_codes_and_ids_are_sorted_and_deduplicated_in_both_outputs(self):
        code, finished, document, _ = self.cycle(
            batch=_run(
                1,
                stderr=[
                    failure(ReasonCode.DB_CONNECTION_FAILED, "ZED009"),
                    failure(ReasonCode.BATCH_CLEANUP_FAILED, "ABC001"),
                    failure(ReasonCode.DB_CONNECTION_FAILED, "ZED009"),
                ],
            ),
            completion=completion_run(
                incomplete_order("MMM005"), incomplete_order("ABC001")
            ),
        )

        self.assertEqual(1, code)
        for source in (finished, document):
            self.assertEqual(
                ["batch_cleanup_failed", "completion_incomplete", "db_connection_failed"],
                source["failure_codes"],
            )
            self.assertEqual(["ABC001", "MMM005", "ZED009"], source["failed_order_ids"])

    def test_standing_codes_and_ids_are_sorted_and_deduplicated(self):
        code, finished, document, _ = self.cycle(
            batch=batch_run(
                record("ZZZ001", "waiting_for_zip", "awaiting_operator_zip"),
                record("AAA001", "waiting_for_zip", "awaiting_operator_zip"),
            ),
            completion=completion_run(
                waiting_order("ZZZ001"), waiting_order("AAA001"), unclassified=1
            ),
        )

        self.assertEqual(0, code)
        self.assertEqual(
            ["awaiting_operator_zip", "unclassified_mail"], finished["standing_codes"]
        )
        self.assertEqual(["AAA001", "ZZZ001"], finished["standing_order_ids"])
        self.assertEqual(3, finished["standing_action_count"])
        self.assertEqual(
            [("awaiting_operator_zip", "AAA001"), ("awaiting_operator_zip", "ZZZ001"),
             ("unclassified_mail", None)],
            [(entry["code"], entry["order_id"]) for entry in document["standing_actions"]],
        )

    def test_steps_are_listed_in_steps_order_in_both_outputs(self):
        _code, finished, document, _ = self.cycle()

        names = ["retention", "batch", "completion", "staging_prune"]
        self.assertEqual(names, [entry["step"] for entry in finished["steps"]])
        self.assertEqual(names, [entry["step"] for entry in document["steps"]])

    def test_a_step_entry_lists_its_codes_and_ids_sorted(self):
        _code, _finished, document, _ = self.cycle(
            completion=completion_run(
                incomplete_order("ZED009"), incomplete_order("ABC001")
            )
        )

        entry = document["steps"][2]
        self.assertEqual(["completion_incomplete"], entry["codes"])
        self.assertEqual(["ABC001", "ZED009"], entry["order_ids"])


class AggregateContractTest(unittest.TestCase):
    """The exit-contract table, one row at a time."""

    @staticmethod
    def result(outcome, *, failure=(), standing=(), skip=()):
        return scheduled.StepResult(
            "batch", outcome, tuple(failure), (), tuple(standing), tuple(skip),
            frozenset(), None,
        )

    def test_the_precedence_table(self):
        key = scheduled.StandingKey("awaiting_operator_zip", "EXP001")
        cases = [
            ([self.result("ok")], "completed", 0, True),
            ([self.result("ok"), self.result("standing", standing=[key])],
             "completed_with_standing_actions", 0, True),
            ([self.result("skipped", skip=["batch_lock_held"]), self.result("ok")],
             "completed_with_skips", 0, False),
            ([self.result("skipped", skip=["batch_lock_held"]),
              self.result("standing", standing=[key])],
             "completed_with_skips", 0, False),
            ([self.result("failed", failure=["db_connection_failed"]),
              self.result("standing", standing=[key])],
             "failed", 1, False),
            ([self.result("failed", failure=["db_connection_failed"]),
              self.result("skipped", skip=["batch_lock_held"])],
             "failed", 1, False),
        ]
        for results, outcome, exit_code, advance in cases:
            with self.subTest(outcome=outcome, advance=advance, n=len(results)):
                verdict = scheduled.aggregate(results)
                self.assertEqual(
                    (outcome, exit_code, advance),
                    (verdict.outcome, verdict.exit_code, verdict.advance_last_success),
                )

    def test_terminated_is_killed_143(self):
        verdict = scheduled.aggregate([self.result("ok")], terminated=True)

        self.assertEqual(("killed", 143, False), (
            verdict.outcome, verdict.exit_code, verdict.advance_last_success))

    def test_the_flags_each_fail_an_otherwise_healthy_cycle(self):
        escalated = scheduled.StandingKey("awaiting_operator_zip", "EXP001")
        cases = {
            "standing_state_invalid": {"standing_invalid": True},
            "state_write_failed": {"state_write_failed": True},
            "internal_failure": {"internal_failure": True},
            "standing_action_escalated": {"escalated": [escalated]},
        }
        for code, kwargs in cases.items():
            with self.subTest(code=code):
                verdict = scheduled.aggregate([self.result("ok")], **kwargs)
                self.assertEqual(("failed", 1, False), (
                    verdict.outcome, verdict.exit_code, verdict.advance_last_success))
                self.assertEqual((code,), verdict.failure_codes)

    def test_an_escalated_key_contributes_its_order_id(self):
        key = scheduled.StandingKey("awaiting_operator_zip", "EXP001")

        verdict = scheduled.aggregate(
            [self.result("standing", standing=[key])], escalated=[key]
        )

        self.assertEqual(("EXP001",), verdict.failed_order_ids)
        self.assertEqual((key,), verdict.standing)

    def test_standing_keys_are_deduplicated_across_steps_and_sorted(self):
        zed = scheduled.StandingKey("awaiting_operator_zip", "ZED001")
        abc = scheduled.StandingKey("awaiting_operator_zip", "ABC001")
        mail = scheduled.StandingKey("unclassified_mail", None)

        verdict = scheduled.aggregate(
            [
                self.result("standing", standing=[zed, abc]),
                self.result("standing", standing=[mail, abc]),
            ]
        )

        self.assertEqual((abc, zed, mail), verdict.standing)


# ------------------------------------------------------- the standing clock


def _canonical(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).isoformat(timespec="microseconds")


def sighting(order_id: str = "EXP001") -> dict[str, scheduled.StepRun]:
    """A cycle in which an expired order awaits a zip: the batch and the
    completion check both see it and both finish with their closing event."""

    return {
        "batch": batch_run(record(order_id, "waiting_for_zip", "awaiting_operator_zip")),
        "completion": completion_run(waiting_order(order_id)),
    }


def unobserved() -> dict[str, scheduled.StepRun]:
    """A cycle whose batch and completion check both failed without a closing
    event: neither could see a standing condition (research Pitfall 4)."""

    return {
        "batch": _run(1, stderr=[failure(ReasonCode.DB_CONNECTION_FAILED)]),
        "completion": _run(1, stderr=[failure(ReasonCode.GRAPH_AUTH_FAILED)]),
    }


class _StandingCase(_CycleCase):
    T0 = datetime(2026, 12, 4, 1, 2, 3, 456789, tzinfo=timezone.utc)

    def cycle_at(self, start: datetime, **overrides: scheduled.StepRun):
        """One cycle whose ``started_at`` is exactly ``start``."""

        self.now = start - timedelta(seconds=1)
        self._ticks = 0
        return self.cycle(**overrides)

    @property
    def standing_path(self) -> Path:
        return self.root / "standing.json"

    def standing_file(self) -> dict:
        return json.loads(self.standing_path.read_text(encoding="utf-8"))

    def clocks(self) -> dict[tuple[str, str], str]:
        return {
            (item["code"], item["key"]): item["first_seen"]
            for item in self.standing_file()["conditions"]
        }


class StandingClockTest(_StandingCase):
    def test_the_first_sighting_writes_its_first_seen_time_with_mode_0640(self):
        code, finished, document, _ = self.cycle_at(self.T0, **sighting())

        self.assertEqual(0, code)
        self.assertEqual("completed_with_standing_actions", finished["outcome"])
        self.assertEqual(
            {
                "schema_version": 1,
                "conditions": [
                    {
                        "code": "awaiting_operator_zip",
                        "key": "EXP001",
                        "first_seen": _canonical(self.T0),
                    }
                ],
            },
            self.standing_file(),
        )
        self.assertEqual(0o640, stat.S_IMODE(self.standing_path.stat().st_mode))
        self.assertEqual(
            [
                {
                    "code": "awaiting_operator_zip",
                    "order_id": "EXP001",
                    "first_seen": _canonical(self.T0),
                    "escalated": False,
                }
            ],
            document["standing_actions"],
        )

    def test_exactly_the_escalation_window_later_is_not_escalated(self):
        self.cycle_at(self.T0, **sighting())

        code, finished, document, _ = self.cycle_at(
            self.T0 + timedelta(days=7), **sighting()
        )

        self.assertEqual(0, code)
        self.assertEqual("completed_with_standing_actions", finished["outcome"])
        self.assertEqual([], finished["failure_codes"])
        self.assertFalse(document["standing_actions"][0]["escalated"])
        self.assertEqual(_canonical(self.T0), document["standing_actions"][0]["first_seen"])
        self.assertEqual(
            {("awaiting_operator_zip", "EXP001"): _canonical(self.T0)}, self.clocks()
        )

    def test_one_microsecond_past_the_window_escalates_with_the_order_id(self):
        self.cycle_at(self.T0, **sighting())
        previous_success = self.last_run()["last_success"]

        late = self.T0 + timedelta(days=7, microseconds=1)
        code, finished, document, _ = self.cycle_at(late, **sighting())

        self.assertEqual(1, code)
        self.assertEqual("failed", finished["outcome"])
        self.assertEqual(1, finished["exit_code"])
        self.assertIn("standing_action_escalated", finished["failure_codes"])
        self.assertEqual(["EXP001"], finished["failed_order_ids"])
        self.assertEqual(["awaiting_operator_zip"], finished["standing_codes"])
        self.assertEqual(["EXP001"], finished["standing_order_ids"])
        self.assertEqual("failed", document["outcome"])
        self.assertIn("standing_action_escalated", document["failure_codes"])
        self.assertEqual(["EXP001"], document["failed_order_ids"])
        self.assertEqual(
            [
                {
                    "code": "awaiting_operator_zip",
                    "order_id": "EXP001",
                    "first_seen": _canonical(self.T0),
                    "escalated": True,
                }
            ],
            document["standing_actions"],
        )
        # A failed run never advances last_success (D-204).
        self.assertEqual(previous_success, document["last_success"])
        self.assertEqual({("awaiting_operator_zip", "EXP001"): _canonical(self.T0)}, self.clocks())

    def test_an_escalated_condition_keeps_failing_until_it_is_resolved(self):
        self.cycle_at(self.T0, **sighting())
        for days in (8, 9, 40):
            with self.subTest(days=days):
                code, finished, document, _ = self.cycle_at(
                    self.T0 + timedelta(days=days), **sighting()
                )
                self.assertEqual(1, code)
                self.assertIn("standing_action_escalated", finished["failure_codes"])
                self.assertEqual(_canonical(self.T0), document["standing_actions"][0]["first_seen"])

        code, finished, _document, _ = self.cycle_at(self.T0 + timedelta(days=41))
        self.assertEqual(0, code)
        self.assertEqual("completed", finished["outcome"])

    def test_the_configured_window_is_the_one_used(self):
        self.config = _write_config(self.root, standing_escalation_days=1)
        self.cycle_at(self.T0, **sighting())

        code, *_ = self.cycle_at(self.T0 + timedelta(days=1), **sighting())
        self.assertEqual(0, code)
        code, finished, *_ = self.cycle_at(
            self.T0 + timedelta(days=1, microseconds=1), **sighting()
        )
        self.assertEqual(1, code)
        self.assertIn("standing_action_escalated", finished["failure_codes"])

    def test_the_age_is_not_rounded_to_whole_days(self):
        self.config = _write_config(self.root, standing_escalation_days=1)
        self.cycle_at(self.T0, **sighting())

        # Thirty hours is one day and a quarter: more than one day.
        code, finished, *_ = self.cycle_at(self.T0 + timedelta(hours=30), **sighting())

        self.assertEqual(1, code)
        self.assertIn("standing_action_escalated", finished["failure_codes"])

    def test_a_first_seen_time_in_the_future_is_an_age_of_zero(self):
        future = self.T0 + timedelta(days=100)
        scheduled_state.write_standing(
            self.root, {("awaiting_operator_zip", "EXP001"): future}
        )

        code, finished, document, _ = self.cycle_at(self.T0, **sighting())

        self.assertEqual(0, code)
        self.assertEqual("completed_with_standing_actions", finished["outcome"])
        self.assertEqual(_canonical(future), document["standing_actions"][0]["first_seen"])
        self.assertFalse(document["standing_actions"][0]["escalated"])

    def test_only_the_aged_order_is_named_and_flagged(self):
        scheduled_state.write_standing(
            self.root,
            {("awaiting_operator_zip", "OLD001"): self.T0 - timedelta(days=30)},
        )
        runs = {
            "batch": batch_run(
                record("OLD001", "waiting_for_zip", "awaiting_operator_zip"),
                record("NEW002", "waiting_for_zip", "awaiting_operator_zip"),
            ),
            "completion": completion_run(waiting_order("OLD001"), waiting_order("NEW002")),
        }

        code, finished, document, _ = self.cycle_at(self.T0, **runs)

        self.assertEqual(1, code)
        self.assertEqual(["OLD001"], finished["failed_order_ids"])
        self.assertEqual(["NEW002", "OLD001"], finished["standing_order_ids"])
        flags = {a["order_id"]: a["escalated"] for a in document["standing_actions"]}
        self.assertEqual({"OLD001": True, "NEW002": False}, flags)
        self.assertEqual(2, finished["standing_action_count"])

    def test_the_clock_is_written_before_last_run_json(self):
        order = []
        real_standing = scheduled_state.write_standing
        real_last_run = scheduled_state.write_last_run

        def standing(*args, **kwargs):
            order.append("standing")
            return real_standing(*args, **kwargs)

        def last_run(*args, **kwargs):
            order.append("last_run")
            return real_last_run(*args, **kwargs)

        with mock.patch.object(scheduled_state, "write_standing", standing), mock.patch.object(
            scheduled_state, "write_last_run", last_run
        ):
            self.cycle_at(self.T0, **sighting())

        self.assertEqual(["standing", "last_run"], order)

    def test_a_failure_to_write_the_clock_file_is_state_write_failed(self):
        with mock.patch.object(
            scheduled_state, "write_standing", side_effect=scheduled_state.StateWriteFailed()
        ):
            code, finished, document, _ = self.cycle_at(self.T0, **sighting())

        self.assertEqual(1, code)
        self.assertIn("state_write_failed", finished["failure_codes"])
        self.assertEqual("failed", document["outcome"])
        # The clocks were computed in memory, so the report still carries them.
        self.assertEqual(_canonical(self.T0), document["standing_actions"][0]["first_seen"])

    def test_an_unexpected_fault_in_the_clock_is_an_internal_failure(self):
        with mock.patch.object(scheduled, "advance_standing", side_effect=RuntimeError("x")):
            code, finished, document, runner = self.cycle_at(self.T0, **sighting())

        self.assertEqual(1, code)
        self.assertIn("internal_failure", finished["failure_codes"])
        self.assertEqual(4, len(runner.argv))
        self.assertIsNone(document["standing_actions"][0]["first_seen"])


class ResetAndReappearTest(_StandingCase):
    def test_a_completed_batch_and_completion_without_the_order_drop_its_clock(self):
        self.cycle_at(self.T0, **sighting())

        code, finished, document, _ = self.cycle_at(self.T0 + timedelta(days=3))

        self.assertEqual(0, code)
        self.assertEqual("completed", finished["outcome"])
        self.assertEqual([], document["standing_actions"])
        self.assertEqual({}, self.clocks())
        self.assertTrue(self.standing_path.is_file())

    def test_either_observer_alone_completing_is_enough_to_drop_it(self):
        failing_batch = {"batch": _run(1, stderr=[failure(ReasonCode.DB_CONNECTION_FAILED)])}
        failing_completion = {
            "completion": _run(1, stderr=[failure(ReasonCode.GRAPH_AUTH_FAILED)])
        }
        for name, overrides in (
            ("completion completed", failing_batch),
            ("batch completed", failing_completion),
        ):
            with self.subTest(name):
                self.standing_path.unlink(missing_ok=True)
                self.cycle_at(self.T0, **sighting())
                self.assertEqual(1, len(self.clocks()))

                self.cycle_at(self.T0 + timedelta(days=3), **overrides)

                self.assertEqual({}, self.clocks())

    def test_a_reappearing_condition_restarts_at_the_time_of_that_run(self):
        self.cycle_at(self.T0, **sighting())
        self.cycle_at(self.T0 + timedelta(days=3))
        restart = self.T0 + timedelta(days=5)

        self.cycle_at(restart, **sighting())
        self.assertEqual({("awaiting_operator_zip", "EXP001"): _canonical(restart)}, self.clocks())

        # Eleven days after the first sighting but only six after the restart.
        code, *_ = self.cycle_at(self.T0 + timedelta(days=11), **sighting())
        self.assertEqual(0, code)
        # Exactly seven days after the restart is still not escalated; one
        # microsecond more is.
        code, *_ = self.cycle_at(restart + timedelta(days=7), **sighting())
        self.assertEqual(0, code)
        code, finished, *_ = self.cycle_at(
            restart + timedelta(days=7, microseconds=1), **sighting()
        )
        self.assertEqual(1, code)
        self.assertIn("standing_action_escalated", finished["failure_codes"])

    def test_one_order_resolving_does_not_touch_another_orders_clock(self):
        both = {
            "batch": batch_run(
                record("AAA001", "waiting_for_zip", "awaiting_operator_zip"),
                record("BBB002", "waiting_for_zip", "awaiting_operator_zip"),
            ),
            "completion": completion_run(waiting_order("AAA001"), waiting_order("BBB002")),
        }
        self.cycle_at(self.T0, **both)
        later = self.T0 + timedelta(days=2)

        self.cycle_at(later, **sighting("BBB002"))

        self.assertEqual(
            {("awaiting_operator_zip", "BBB002"): _canonical(self.T0)}, self.clocks()
        )


class MissedObservationTest(_StandingCase):
    """Research Pitfall 4: a step that did not finish observes nothing."""

    def test_failed_observers_carry_the_clock_and_a_later_sighting_escalates(self):
        self.cycle_at(self.T0, **sighting())

        for days in (15, 16, 17):
            with self.subTest(days=days):
                code, finished, document, _ = self.cycle_at(
                    self.T0 + timedelta(days=days), **unobserved()
                )
                self.assertEqual(1, code)
                self.assertNotIn("standing_action_escalated", finished["failure_codes"])
                self.assertEqual(
                    {("awaiting_operator_zip", "EXP001"): _canonical(self.T0)}, self.clocks()
                )
                self.assertEqual([], document["standing_actions"])

        code, finished, document, _ = self.cycle_at(
            self.T0 + timedelta(days=18), **sighting()
        )

        self.assertEqual(1, code)
        self.assertIn("standing_action_escalated", finished["failure_codes"])
        self.assertEqual(["EXP001"], finished["failed_order_ids"])
        self.assertEqual(_canonical(self.T0), document["standing_actions"][0]["first_seen"])
        self.assertTrue(document["standing_actions"][0]["escalated"])

    def test_a_skipped_batch_and_a_failed_completion_observe_nothing(self):
        self.cycle_at(self.T0, **sighting())

        self.cycle_at(
            self.T0 + timedelta(days=20),
            batch=_run(1, stderr=[failure(ReasonCode.BATCH_LOCK_HELD)]),
            completion=_run(1, stderr=[failure(ReasonCode.GRAPH_AUTH_FAILED)]),
        )

        self.assertEqual(
            {("awaiting_operator_zip", "EXP001"): _canonical(self.T0)}, self.clocks()
        )

    def test_a_killed_or_unrecognised_observer_observes_nothing(self):
        self.cycle_at(self.T0, **sighting())

        self.cycle_at(
            self.T0 + timedelta(days=20),
            batch=_run(-15),
            completion=_run(0),
        )

        self.assertEqual(
            {("awaiting_operator_zip", "EXP001"): _canonical(self.T0)}, self.clocks()
        )

    def test_the_retention_and_staging_steps_never_reset_a_clock(self):
        self.cycle_at(self.T0, **sighting())

        self.cycle_at(self.T0 + timedelta(days=20), **unobserved())

        self.assertEqual(1, len(self.clocks()))


class ScanKeyTest(_StandingCase):
    KEY = ("unclassified_mail", "scan")

    def mail(self) -> dict[str, scheduled.StepRun]:
        return {"completion": completion_run(complete_order("TRC001"), unclassified=2)}

    def test_unclassified_mail_has_a_scan_level_clock(self):
        code, finished, document, _ = self.cycle_at(self.T0, **self.mail())

        self.assertEqual(0, code)
        self.assertEqual({self.KEY: _canonical(self.T0)}, self.clocks())
        self.assertEqual(
            [
                {
                    "code": "unclassified_mail",
                    "order_id": None,
                    "first_seen": _canonical(self.T0),
                    "escalated": False,
                }
            ],
            document["standing_actions"],
        )

    def test_it_escalates_with_no_order_id(self):
        self.cycle_at(self.T0, **self.mail())

        code, finished, document, _ = self.cycle_at(
            self.T0 + timedelta(days=7, microseconds=1), **self.mail()
        )

        self.assertEqual(1, code)
        self.assertIn("standing_action_escalated", finished["failure_codes"])
        self.assertEqual([], finished["failed_order_ids"])
        self.assertTrue(document["standing_actions"][0]["escalated"])
        self.assertIsNone(document["standing_actions"][0]["order_id"])

    def test_only_a_completed_completion_check_resets_it(self):
        self.cycle_at(self.T0, **self.mail())

        # The batch completed and listed nothing, but it cannot see mail; the
        # completion check failed without a closing event.
        self.cycle_at(
            self.T0 + timedelta(days=1),
            completion=_run(1, stderr=[failure(ReasonCode.GRAPH_AUTH_FAILED)]),
        )
        self.assertEqual({self.KEY: _canonical(self.T0)}, self.clocks())

        # A completion check that finished and found no unclassified mail.
        self.cycle_at(self.T0 + timedelta(days=2))
        self.assertEqual({}, self.clocks())

    def test_the_mail_clock_and_an_order_clock_are_independent(self):
        runs = {
            "batch": batch_run(record("EXP001", "waiting_for_zip", "awaiting_operator_zip")),
            "completion": completion_run(
                complete_order("TRC001"), waiting_order("EXP001"), unclassified=1
            ),
        }
        self.cycle_at(self.T0, **runs)
        self.assertEqual(2, len(self.clocks()))

        self.cycle_at(self.T0 + timedelta(days=1), **sighting())

        self.assertEqual(
            {("awaiting_operator_zip", "EXP001"): _canonical(self.T0)}, self.clocks()
        )


class InvalidStandingFileTest(_StandingCase):
    MALFORMED = (
        b"{not json",
        b"",
        b"[]",
        b'{"schema_version":2,"conditions":[]}',
        b'{"schema_version":1}',
        b'{"schema_version":1,"conditions":[{"code":"awaiting_operator_zip","key":"scan",'
        b'"first_seen":"2026-12-01T00:00:00.000000+00:00"}]}',
        b'{"schema_version":1,"conditions":[{"code":"held_for_review","key":"EXP001",'
        b'"first_seen":"2026-12-01T00:00:00.000000+00:00"}]}',
        b'{"schema_version":1,"conditions":[{"code":"awaiting_operator_zip","key":"EXP001",'
        b'"first_seen":"2026-12-01T00:00:00"}]}',
    )

    def test_a_malformed_file_fails_the_run_but_every_step_still_runs(self):
        for payload in self.MALFORMED:
            with self.subTest(payload=payload):
                self.standing_path.write_bytes(payload)
                before = self.standing_path.read_bytes()
                stat_before = self.standing_path.stat().st_mtime_ns

                code, finished, document, runner = self.cycle_at(self.T0, **sighting())

                self.assertEqual(1, code)
                self.assertEqual("failed", finished["outcome"])
                self.assertEqual(
                    ["prune_artifacts.py", "run_baseline.py", "check_baseline.py", "prune_staging.py"],
                    runner.scripts,
                )
                self.assertIn("standing_state_invalid", finished["failure_codes"])
                self.assertIn("standing_state_invalid", document["failure_codes"])
                # The file is left exactly as found for the operator.
                self.assertEqual(before, self.standing_path.read_bytes())
                self.assertEqual(stat_before, self.standing_path.stat().st_mtime_ns)
                self.assertEqual(
                    [], [p.name for p in self.root.iterdir() if p.name.endswith(".tmp")]
                )
                # The standing action is still reported, with no clock.
                self.assertEqual(
                    [
                        {
                            "code": "awaiting_operator_zip",
                            "order_id": "EXP001",
                            "first_seen": None,
                            "escalated": False,
                        }
                    ],
                    document["standing_actions"],
                )
                self.assertEqual(["awaiting_operator_zip"], finished["standing_codes"])
                self.assertEqual(
                    ["ok", "standing", "standing", "ok"],
                    [entry["outcome"] for entry in finished["steps"]],
                )
                self.assertIsNone(document["last_success"])

    def test_an_otherwise_healthy_run_with_a_malformed_file_still_fails(self):
        self.standing_path.write_bytes(b"{not json")

        code, finished, document, runner = self.cycle_at(self.T0)

        self.assertEqual(1, code)
        self.assertEqual(4, len(runner.argv))
        self.assertEqual(["standing_state_invalid"], finished["failure_codes"])
        self.assertEqual([], finished["failed_order_ids"])
        self.assertEqual(b"{not json", self.standing_path.read_bytes())

    def test_a_hard_failure_beside_a_malformed_file_keeps_both_codes(self):
        self.standing_path.write_bytes(b"{not json")

        code, finished, *_ = self.cycle_at(
            self.T0, batch=_run(1, stderr=[failure(ReasonCode.DB_CONNECTION_FAILED)])
        )

        self.assertEqual(1, code)
        self.assertEqual(
            ["db_connection_failed", "standing_state_invalid"], finished["failure_codes"]
        )

    def test_a_standing_condition_cannot_escape_escalation_by_corrupting_the_file(self):
        self.cycle_at(self.T0, **sighting())
        self.standing_path.write_bytes(self.standing_path.read_bytes()[:20])

        code, finished, *_ = self.cycle_at(self.T0 + timedelta(days=30), **sighting())

        self.assertEqual(1, code)
        self.assertIn("standing_state_invalid", finished["failure_codes"])
        # Repairing the file by deleting it is the operator's decision (D-198).

    def test_a_file_that_cannot_be_read_is_invalid_not_empty(self):
        self.standing_path.mkdir()

        code, finished, *_ = self.cycle_at(self.T0)

        self.assertEqual(1, code)
        self.assertIn("standing_state_invalid", finished["failure_codes"])
        self.assertTrue(self.standing_path.is_dir())


class DeletedStandingFileTest(_StandingCase):
    def test_deleting_the_file_only_restarts_the_clocks(self):
        self.cycle_at(self.T0, **sighting())
        self.standing_path.unlink()
        later = self.T0 + timedelta(days=30)

        code, finished, document, _ = self.cycle_at(later, **sighting())

        self.assertEqual(0, code)
        self.assertEqual("completed_with_standing_actions", finished["outcome"])
        self.assertEqual({("awaiting_operator_zip", "EXP001"): _canonical(later)}, self.clocks())
        self.assertFalse(document["standing_actions"][0]["escalated"])


class NoStandingTouchOnStandDownTest(_StandingCase):
    SEEDED = {("awaiting_operator_zip", "EXP001"): datetime(2026, 11, 1, tzinfo=timezone.utc)}

    def assertUntouched(self, seed) -> None:
        if seed == "absent":
            self.assertFalse(self.standing_path.exists())
        else:
            self.assertEqual(seed, self.standing_path.read_bytes())
        self.assertEqual([], [p.name for p in self.root.iterdir() if p.name.endswith(".tmp")])

    def seeds(self):
        scheduled_state.write_standing(self.root, self.SEEDED)
        valid = self.standing_path.read_bytes()
        yield "absent"
        yield valid
        yield b"{not json"

    def prepare(self, seed) -> None:
        self.standing_path.unlink(missing_ok=True)
        if seed != "absent":
            self.standing_path.write_bytes(seed)

    def test_a_scheduled_lock_stand_down_leaves_the_file_alone(self):
        for seed in list(self.seeds()):
            with self.subTest(seed=seed):
                self.prepare(seed)
                stdout = io.StringIO()
                runner = self.runner(**sighting())
                held = runlock.acquire_run_lock(
                    self.root, lock_file_name=scheduled.SCHEDULED_LOCK_FILE_NAME
                )
                try:
                    code = scheduled.run_cycle(
                        self.config,
                        environ=FAKE_ENVIRON,
                        clock=self.clock,
                        runner=runner,
                        script_dir=Path("/scripts-never-run"),
                        stdout=stdout,
                        stderr=io.StringIO(),
                    )
                finally:
                    held.close()

                self.assertEqual(0, code)
                finished = json.loads(stdout.getvalue().splitlines()[-1])
                self.assertEqual("run_finished", finished["event"])
                self.assertEqual("skipped_lock_held", finished["outcome"])
                self.assertEqual([], runner.argv)
                # The holder owns last-run.json: a stand-down writes nothing.
                self.assertFalse((self.root / "last-run.json").exists())
                self.assertUntouched(seed)

    def test_a_batch_lock_stand_down_leaves_the_file_alone(self):
        for seed in list(self.seeds()):
            with self.subTest(seed=seed):
                self.prepare(seed)
                stdout = io.StringIO()
                runner = self.runner(**sighting())
                held = runlock.acquire_run_lock(self.root / "runs")
                try:
                    code = scheduled.run_cycle(
                        self.config,
                        environ=FAKE_ENVIRON,
                        clock=self.clock,
                        runner=runner,
                        script_dir=Path("/scripts-never-run"),
                        stdout=stdout,
                        stderr=io.StringIO(),
                    )
                finally:
                    held.close()

                self.assertEqual(0, code)
                finished = json.loads(stdout.getvalue().splitlines()[-1])
                self.assertEqual("run_finished", finished["event"])
                self.assertEqual("skipped_lock_held", finished["outcome"])
                self.assertEqual([], runner.argv)
                # D-230: a .batch.lock stand-down writes no last-run.json either.
                self.assertFalse((self.root / "last-run.json").exists())
                self.assertUntouched(seed)

    def test_a_preflight_failure_leaves_the_file_alone(self):
        for seed in list(self.seeds()):
            with self.subTest(seed=seed):
                self.prepare(seed)
                stdout = io.StringIO()
                environ = {k: v for k, v in FAKE_ENVIRON.items() if k != "TENANT_ID"}

                code = scheduled.run_cycle(
                    self.config,
                    environ=environ,
                    clock=self.clock,
                    runner=self.runner(**sighting()),
                    script_dir=Path("/scripts-never-run"),
                    stdout=stdout,
                    stderr=io.StringIO(),
                )

                self.assertEqual(1, code)
                self.assertEqual("preflight_failed", self.last_run()["outcome"])
                self.assertNotIn("standing_state_invalid", stdout.getvalue())
                self.assertUntouched(seed)


class ScheduledLockStandDownStateTest(_CycleCase):
    """A stand-down on the held .scheduled.lock, or on a .batch.lock found held
    at start-up (D-230), touches no state file (G-11-2a, review WR-01): only a
    cycle that ran writes last-run.json."""

    def _run_nested(self, captured: dict):
        """Wrap ``_emit_run_finished`` so a second cycle fires inside the
        holder's final emit: the holder has written last-run.json and still
        holds .scheduled.lock (run_cycle releases it after _conclude)."""

        original = scheduled._emit_run_finished
        state = {"fired": False}

        def wrapper(stdout, **fields):
            if not state["fired"]:
                state["fired"] = True
                captured["bytes"] = (self.root / "last-run.json").read_bytes()
                captured["runner"] = self.runner()
                captured["stdout"] = io.StringIO()
                captured["code"] = scheduled.run_cycle(
                    self.config,
                    environ=FAKE_ENVIRON,
                    clock=self.clock,
                    runner=captured["runner"],
                    script_dir=Path("/scripts-never-run"),
                    stdout=captured["stdout"],
                    stderr=io.StringIO(),
                )
            return original(stdout, **fields)

        return mock.patch.object(scheduled, "_emit_run_finished", wrapper)

    def _assert_nested_stood_down(self, captured: dict) -> None:
        self.assertEqual(0, captured["code"])
        lines = captured["stdout"].getvalue().splitlines()
        finished = [json.loads(line) for line in lines if '"event":"run_finished"' in line]
        self.assertEqual(1, len(finished))
        self.assertEqual(finished[0], json.loads(lines[-1]))
        self.assertEqual("skipped_lock_held", finished[0]["outcome"])
        self.assertEqual([], captured["runner"].argv)

    def test_a_stand_down_reads_and_writes_no_state_file(self):
        stdout = io.StringIO()
        runner = self.runner()
        held = runlock.acquire_run_lock(
            self.root, lock_file_name=scheduled.SCHEDULED_LOCK_FILE_NAME
        )
        try:
            with contextlib.ExitStack() as stack:
                mocks = [
                    stack.enter_context(
                        mock.patch.object(
                            scheduled_state, name, wraps=getattr(scheduled_state, name)
                        )
                    )
                    for name in (
                        "read_last_success",
                        "write_last_run",
                        "read_standing",
                        "write_standing",
                    )
                ]
                code = scheduled.run_cycle(
                    self.config,
                    environ=FAKE_ENVIRON,
                    clock=self.clock,
                    runner=runner,
                    script_dir=Path("/scripts-never-run"),
                    stdout=stdout,
                    stderr=io.StringIO(),
                )
        finally:
            held.close()

        self.assertEqual(0, code)
        for patched in mocks:
            patched.assert_not_called()
        lines = stdout.getvalue().splitlines()
        finished = [json.loads(line) for line in lines if '"event":"run_finished"' in line]
        self.assertEqual(1, len(finished))
        self.assertEqual(finished[0], json.loads(lines[-1]))
        self.assertEqual("skipped_lock_held", finished[0]["outcome"])
        self.assertEqual([], runner.argv)
        self.assertFalse((self.root / "last-run.json").exists())
        self.assertFalse((self.root / "standing.json").exists())
        self.assertEqual([], [p.name for p in self.root.iterdir() if p.name.endswith(".tmp")])

    def test_a_batch_lock_stand_down_reads_and_writes_no_state_file(self):
        # D-230: the start-up .batch.lock stand-down follows the .scheduled.lock rule.
        stdout = io.StringIO()
        runner = self.runner()
        held = runlock.acquire_run_lock(self.root / "runs")
        try:
            with contextlib.ExitStack() as stack:
                mocks = [
                    stack.enter_context(
                        mock.patch.object(
                            scheduled_state, name, wraps=getattr(scheduled_state, name)
                        )
                    )
                    for name in (
                        "read_last_success",
                        "write_last_run",
                        "read_standing",
                        "write_standing",
                    )
                ]
                code = scheduled.run_cycle(
                    self.config,
                    environ=FAKE_ENVIRON,
                    clock=self.clock,
                    runner=runner,
                    script_dir=Path("/scripts-never-run"),
                    stdout=stdout,
                    stderr=io.StringIO(),
                )
        finally:
            held.close()

        self.assertEqual(0, code)
        for patched in mocks:
            patched.assert_not_called()
        lines = stdout.getvalue().splitlines()
        finished = [json.loads(line) for line in lines if '"event":"run_finished"' in line]
        self.assertEqual(1, len(finished))
        self.assertEqual(finished[0], json.loads(lines[-1]))
        self.assertEqual("skipped_lock_held", finished[0]["outcome"])
        self.assertEqual([], runner.argv)
        self.assertFalse((self.root / "last-run.json").exists())
        self.assertFalse((self.root / "standing.json").exists())
        self.assertEqual([], [p.name for p in self.root.iterdir() if p.name.endswith(".tmp")])

    def test_a_batch_lock_stand_down_keeps_a_healthy_records_last_success(self):
        _code, _finished, seeded, _runner = self.cycle()
        self.assertIsNotNone(seeded["last_success"])
        before = (self.root / "last-run.json").read_bytes()
        stdout = io.StringIO()
        runner = self.runner()
        held = runlock.acquire_run_lock(self.root / "runs")
        try:
            code = scheduled.run_cycle(
                self.config,
                environ=FAKE_ENVIRON,
                clock=self.clock,
                runner=runner,
                script_dir=Path("/scripts-never-run"),
                stdout=stdout,
                stderr=io.StringIO(),
            )
        finally:
            held.close()

        self.assertEqual(0, code)
        self.assertEqual("skipped_lock_held", json.loads(stdout.getvalue().splitlines()[-1])["outcome"])
        self.assertEqual([], runner.argv)
        # No rewrite and no rollback of last_success.
        self.assertEqual(before, (self.root / "last-run.json").read_bytes())

    def test_a_stand_down_inside_the_holders_final_emit_keeps_the_holders_failed_record(self):
        captured: dict = {}
        with self._run_nested(captured):
            code, _finished, document, _runner = self.cycle_with(
                self.runner(batch=_run(1, stderr=[failure(ReasonCode.DB_CONNECTION_FAILED)]))
            )

        self.assertEqual(1, code)
        self._assert_nested_stood_down(captured)
        self.assertEqual(captured["bytes"], (self.root / "last-run.json").read_bytes())
        self.assertEqual("failed", document["outcome"])
        self.assertEqual(1, document["exit_code"])
        self.assertIn("db_connection_failed", document["failure_codes"])

    def test_a_stand_down_inside_a_healthy_holders_emit_keeps_the_advanced_last_success(self):
        _code, _finished, seeded, _runner = self.cycle()
        self.assertIsNotNone(seeded["last_success"])

        captured: dict = {}
        with self._run_nested(captured):
            code, _finished, document, _runner = self.cycle()

        self.assertEqual(0, code)
        self._assert_nested_stood_down(captured)
        self.assertEqual(captured["bytes"], (self.root / "last-run.json").read_bytes())
        self.assertEqual(document["finished_at"], document["last_success"])
        self.assertGreater(document["last_success"], seeded["last_success"])

    def test_a_missing_config_directory_still_attempts_its_record(self):
        stdout = io.StringIO()
        runner = self.runner()
        absent = self.root.parent / "absent"

        code = scheduled.run_cycle(
            absent / "vicmap.toml",
            environ=FAKE_ENVIRON,
            clock=self.clock,
            runner=runner,
            script_dir=Path("/scripts-never-run"),
            stdout=stdout,
            stderr=io.StringIO(),
        )

        self.assertEqual(1, code)
        finished = json.loads(stdout.getvalue().splitlines()[-1])
        self.assertEqual("failed", finished["outcome"])
        self.assertEqual(["config_invalid", "state_write_failed"], finished["failure_codes"])
        self.assertEqual([], runner.argv)
        self.assertFalse(absent.exists())


# ------------------------------------------------------------- termination


class _HookedProcess(_FakeProcess):
    def __init__(self, run, on_wait=None) -> None:
        super().__init__(run)
        self.on_wait = on_wait
        self.terminate_calls = 0

    def terminate(self) -> None:
        self.terminate_calls += 1

    def wait(self) -> scheduled.StepRun:
        if self.on_wait is not None:
            self.on_wait()
        return self._run


class _HookedRunner(_FakeRunner):
    """A fake runner with per-script hooks: ``on_start`` runs while the child
    is being started (before the cycle holds it), ``on_wait`` while the cycle
    waits for it. Hooks stand in for a SIGTERM arriving at that moment."""

    def __init__(self, runs, *, on_start=None, on_wait=None) -> None:
        super().__init__(runs)
        self.on_start = {SCRIPTS[name]: hook for name, hook in (on_start or {}).items()}
        self.on_wait = {SCRIPTS[name]: hook for name, hook in (on_wait or {}).items()}
        self.processes: dict[str, _HookedProcess] = {}

    def __call__(self, argv, env, stdout, stderr):
        self.argv.append(list(argv))
        script = Path(argv[1]).name
        if script in self.on_start:
            self.on_start[script]()
        process = _HookedProcess(self.runs[script], self.on_wait.get(script))
        self.processes[script] = process
        return process


class TerminationCycleTest(_StandingCase):
    """D-203: a SIGTERM still leaves a truthful record (the handler itself is
    tested in tests/test_run_scheduled.py; here the hooks call
    ``control.request_stop()`` exactly as the handler does)."""

    def killed_cycle(self, start, control, runner):
        self.now = start - timedelta(seconds=1)
        self._ticks = 0
        stdout = io.StringIO()
        code = scheduled.run_cycle(
            self.config,
            environ=FAKE_ENVIRON,
            clock=self.clock,
            runner=runner,
            script_dir=Path("/scripts-never-run"),
            stdout=stdout,
            stderr=io.StringIO(),
            control=control,
        )
        lines = stdout.getvalue().splitlines()
        finished = [json.loads(line) for line in lines if '"event":"run_finished"' in line]
        self.assertEqual(1, len(finished), finished)
        self.assertEqual(finished[0], json.loads(lines[-1]))
        return code, finished[0], self.last_run()

    def seed(self) -> str:
        """A healthy standing run: one clock, and a last_success to carry."""

        self.cycle_at(self.T0, **sighting())
        return self.last_run()["last_success"]

    def test_a_stop_requested_before_the_first_step_runs_nothing(self):
        last_success = self.seed()
        control = scheduled.CycleControl()
        control.request_stop()
        runner = self.runner(**sighting())

        code, finished, document = self.killed_cycle(
            self.T0 + timedelta(days=20), control, runner
        )

        self.assertEqual(143, code)
        self.assertEqual("killed", finished["outcome"])
        self.assertEqual(143, finished["exit_code"])
        self.assertEqual(["not_run"] * 4, [e["outcome"] for e in finished["steps"]])
        self.assertEqual(["step_killed"], finished["failure_codes"])
        self.assertEqual([], runner.argv)
        self.assertEqual("killed", document["outcome"])
        self.assertEqual(143, document["exit_code"])
        self.assertEqual(last_success, document["last_success"])
        self.assertEqual(["not_run"] * 4, [e["outcome"] for e in document["steps"]])
        self.assertEqual(
            {("awaiting_operator_zip", "EXP001"): _canonical(self.T0)}, self.clocks()
        )

    def test_a_stop_while_a_step_runs_kills_it_and_leaves_later_steps_not_run(self):
        last_success = self.seed()
        control = scheduled.CycleControl()
        runner = _HookedRunner(
            {**healthy_runs(), "batch": _run(-15)},
            on_wait={"batch": control.request_stop},
        )

        code, finished, document = self.killed_cycle(
            self.T0 + timedelta(days=20), control, runner
        )

        self.assertEqual(143, code)
        self.assertEqual("killed", finished["outcome"])
        self.assertEqual(
            ["ok", "killed", "not_run", "not_run"],
            [e["outcome"] for e in finished["steps"]],
        )
        self.assertIn("step_killed", finished["failure_codes"])
        self.assertEqual(
            ["prune_artifacts.py", "run_baseline.py"], runner.scripts
        )
        self.assertEqual(1, runner.processes["run_baseline.py"].terminate_calls)
        self.assertEqual(0, runner.processes["prune_artifacts.py"].terminate_calls)
        self.assertEqual(
            ["ok", "killed", "not_run", "not_run"],
            [e["outcome"] for e in document["steps"]],
        )
        self.assertEqual(last_success, document["last_success"])
        # A killed observer observes nothing: the clock is carried unchanged.
        self.assertEqual(
            {("awaiting_operator_zip", "EXP001"): _canonical(self.T0)}, self.clocks()
        )
        self.assertIsNone(control.active)

    def test_a_stop_while_the_child_is_being_started_still_terminates_it(self):
        control = scheduled.CycleControl()
        runner = _HookedRunner(
            {**healthy_runs(), "completion": _run(-15)},
            on_start={"completion": control.request_stop},
        )

        code, finished, _document = self.killed_cycle(self.T0, control, runner)

        self.assertEqual(143, code)
        self.assertEqual(
            ["ok", "ok", "killed", "not_run"], [e["outcome"] for e in finished["steps"]]
        )
        self.assertEqual(1, runner.processes["check_baseline.py"].terminate_calls)

    def test_a_stop_during_the_first_step_runs_no_later_step(self):
        control = scheduled.CycleControl()
        runner = _HookedRunner(
            healthy_runs(), on_wait={"retention": control.request_stop}
        )

        code, finished, document = self.killed_cycle(self.T0, control, runner)

        self.assertEqual(143, code)
        self.assertEqual("killed", finished["outcome"])
        self.assertEqual(["prune_artifacts.py"], runner.scripts)
        self.assertEqual(
            ["killed", "not_run", "not_run", "not_run"],
            [e["outcome"] for e in finished["steps"]],
        )

    def test_a_killed_run_never_advances_last_success(self):
        control = scheduled.CycleControl()
        control.request_stop()

        _code, _finished, document = self.killed_cycle(
            self.T0, control, self.runner()
        )

        self.assertIsNone(document["last_success"])

    def test_request_stop_marks_the_flag_and_never_raises(self):
        class Exploding:
            def terminate(self) -> None:
                raise ProcessLookupError("gone")

        control = scheduled.CycleControl()
        self.assertFalse(control.terminated)
        self.assertIsNone(control.active)
        control.active = Exploding()

        control.request_stop()
        control.request_stop()

        self.assertTrue(control.terminated)

    def test_a_cycle_with_no_control_behaves_as_before(self):
        code, finished, _document, _ = self.cycle_at(self.T0)

        self.assertEqual(0, code)
        self.assertEqual("completed", finished["outcome"])

    def test_standing_conditions_a_killed_run_still_saw_are_recorded(self):
        control = scheduled.CycleControl()
        runner = _HookedRunner(
            {**healthy_runs(), **sighting(), "completion": _run(-15)},
            on_wait={"completion": control.request_stop},
        )

        code, finished, document = self.killed_cycle(self.T0, control, runner)

        self.assertEqual(143, code)
        # The batch finished with its closing event before the kill.
        self.assertEqual(
            {("awaiting_operator_zip", "EXP001"): _canonical(self.T0)}, self.clocks()
        )
        self.assertEqual(["awaiting_operator_zip"], finished["standing_codes"])
        self.assertEqual("killed", document["outcome"])


class LeakageCanaryTest(unittest.TestCase):
    """RUN-04 through the real runner: child text is echoed but never kept."""

    HOST = "canary-host.invalid"
    URL = "https://canary.invalid/secret-path"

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

    def _stub(self, script: str, *, stdout=(), stderr=(), code: int = 0) -> None:
        text = (
            "import sys\n"
            f"for _t in {list(stdout)!r}:\n"
            "    sys.stdout.write(_t + '\\n'); sys.stdout.flush()\n"
            f"for _t in {list(stderr)!r}:\n"
            "    sys.stderr.write(_t + '\\n'); sys.stderr.flush()\n"
            f"sys.exit({code!r})\n"
        )
        (self.stub_dir / script).write_text(text, encoding="utf-8")

    def _line(self, event) -> str:
        return json.dumps(dict(event), sort_keys=True, separators=(",", ":"))

    def test_canaries_are_echoed_but_never_reach_state_or_run_finished(self):
        runs = healthy_runs()
        for name, script in SCRIPTS.items():
            self._stub(
                script, stdout=[self._line(e) for e in runs[name].stdout_events]
            )
        identity = {
            "event": "database_identity",
            "host": self.HOST,
            "port": 5432,
            "dbname": "canary",
            "role": "canary",
            "server_version": "16.1",
            "postgis_version": "3.4",
        }
        extra_key_failure = dict(failure(ReasonCode.DB_CONNECTION_FAILED))
        extra_key_failure["host"] = self.HOST
        batch_lines = [json.dumps(identity), f"not json {self.URL}"]
        self._stub(
            "run_baseline.py",
            stdout=batch_lines,
            stderr=[json.dumps(extra_key_failure)],
            code=1,
        )
        stdout, stderr = io.StringIO(), io.StringIO()

        code = scheduled.run_cycle(
            self.config,
            environ=FAKE_ENVIRON,
            clock=self.clock,
            script_dir=self.stub_dir,
            stdout=stdout,
            stderr=stderr,
        )

        self.assertEqual(1, code)
        # Pass-through: the operator's journal still shows what the child said.
        self.assertIn(self.HOST, stdout.getvalue())
        self.assertIn(self.URL, stdout.getvalue())
        self.assertIn(self.HOST, stderr.getvalue())
        # But nothing the child printed is kept in state or in run_finished.
        state_text = (self.root / "last-run.json").read_text(encoding="utf-8")
        finished_line = [
            line for line in stdout.getvalue().splitlines() if '"event":"run_finished"' in line
        ][0]
        for canary in (self.HOST, self.URL, "canary"):
            self.assertNotIn(canary, state_text)
            self.assertNotIn(canary, finished_line)
        finished = json.loads(finished_line)
        self.assertEqual("failed", finished["steps"][1]["outcome"])
        self.assertIn("step_output_unrecognised", finished["failure_codes"])
        self.assertNotIn("db_connection_failed", finished["failure_codes"])
        # The other three steps are unaffected by the noisy one.
        self.assertEqual(
            ["ok", "failed", "ok", "ok"], [entry["outcome"] for entry in finished["steps"]]
        )


if __name__ == "__main__":
    unittest.main()
