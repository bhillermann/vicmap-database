"""Tests for ``prune_artifacts.py`` (RET-01, RET-02, RET-04, D-210, D-215, D-216).

Every tree and config lives in a temporary directory: the repository's own
``artifacts/``, ``reports/`` and ``runs/`` are never read or written. The
database is not involved. The lock holder is a separate ``sys.executable``
process, because ``flock`` is per open file description and the claim under
test is about two processes. Helpers are local copies: no test module in this
repository imports another.
"""

from __future__ import annotations

import contextlib
import hashlib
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
import tomllib
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

import prune_artifacts
from vicmap_acquire import artifact_retention, runlock
from vicmap_acquire.report import report_directory_name

REPO_ROOT = Path(__file__).resolve().parents[1]
UTC = timezone.utc
NOW = datetime(2026, 12, 4, 3, 0, 0, 500000, tzinfo=UTC)
T1 = datetime(2026, 11, 20, 1, 2, 3, 111111, tzinfo=UTC)
T2 = datetime(2026, 11, 21, 1, 2, 3, 222222, tzinfo=UTC)
T3 = datetime(2026, 11, 22, 1, 2, 3, 333333, tzinfo=UTC)

SCHEDULED_DEFAULTS = {
    "keep_superseded": 2,
    "report_retention_days": 90,
    "staging_retention_days": 14,
    "run_retention_days": 14,
    "standing_escalation_days": 14,
}
_SCHEDULED_TABLE = re.compile(r"(?ms)^\[scheduled\]\n.*?(?=^\[|\Z)")

_HOLDER_SCRIPT = (
    "import sys, time\n"
    "sys.path.insert(0, sys.argv[1])\n"
    "from pathlib import Path\n"
    "from vicmap_acquire.runlock import acquire_run_lock\n"
    "lock = acquire_run_lock(Path(sys.argv[2]))\n"
    "print('held', flush=True)\n"
    "time.sleep(600)\n"
)


class _Holder:
    """A child process that takes ``.batch.lock`` on ``run_root`` and sleeps."""

    def __init__(self, run_root: Path) -> None:
        self.process = subprocess.Popen(
            [sys.executable, "-c", _HOLDER_SCRIPT, str(REPO_ROOT), str(run_root)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        ready, _, _ = select.select([self.process.stdout], [], [], 30.0)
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


def _write_config(root: Path, **overrides: int) -> Path:
    """The repo's vicmap.toml with exactly the ``[scheduled]`` table under test."""

    text = (REPO_ROOT / "vicmap.toml").read_text(encoding="utf-8")
    values = {**SCHEDULED_DEFAULTS, **overrides}
    text = _SCHEDULED_TABLE.sub("", text)
    assert "scheduled" not in tomllib.loads(text)
    table = "\n[scheduled]\n" + "".join(f"{key} = {value}\n" for key, value in values.items())
    path = root / "vicmap.toml"
    path.write_text(text.rstrip("\n") + "\n" + table, encoding="utf-8")
    return path


def _snapshot(root: Path) -> dict:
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


def _events(text: str) -> list[dict]:
    return [json.loads(line) for line in text.splitlines() if line.strip()]


class _CliCase(unittest.TestCase):
    def setUp(self):
        holder = tempfile.TemporaryDirectory()
        self.addCleanup(holder.cleanup)
        self.root = Path(holder.name).resolve()
        self.artifacts = self.root / "artifacts"
        self.reports = self.root / "reports"
        self.runs = self.root / "runs"
        for directory in (self.artifacts, self.reports, self.runs):
            directory.mkdir()
        # The lock file persists after a run by design (runlock); pre-creating
        # it keeps the before/after snapshots about retention alone.
        (self.runs / ".batch.lock").write_bytes(b"")
        self.config = _write_config(self.root)

    # -- trees

    def pair(self, when, order="A1B2C3", *, zip_bytes=b"z" * 10, sidecar=b"{}" * 3):
        name = when if isinstance(when, str) else f"superseded-{report_directory_name(when)}"
        directory = self.artifacts / name
        directory.mkdir()
        (directory / f"Order_{order}.zip").write_bytes(zip_bytes)
        (directory / f"Order_{order}.provenance.json").write_bytes(sidecar)
        return directory

    def report(self, when):
        directory = self.reports / report_directory_name(when)
        directory.mkdir()
        (directory / "report.json").write_bytes(b"report")
        return directory

    # -- running

    def run_main(self, *extra, config=None, clock=None):
        argv = ["--config", str(self.config if config is None else config), *extra]
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = prune_artifacts.main(argv, clock=clock or (lambda: NOW))
        return code, stdout.getvalue(), stderr.getvalue()

    def proof_run(self, order, when, files=("manifest.json", "manifest.json.sha256", "summary.json")):
        directory = self.runs / order / when.strftime("%Y%m%dT%H%M%SZ")
        directory.mkdir(parents=True)
        for name in files:
            (directory / name).write_bytes(b"{}" * 4)
        return directory

    def leftover_run(self, order, when):
        directory = self.proof_run(order, when, files=("summary.json",))
        (directory / "stage").mkdir()
        (directory / "stage" / "layer.gdb").write_bytes(b"x" * 400)
        return directory

    def temp_run(self, order, when):
        directory = self.runs / order / (".tmp-" + when.strftime("%Y%m%dT%H%M%SZ"))
        directory.mkdir(parents=True)
        (directory / "extracted.bin").write_bytes(b"x" * 200)
        return directory

    def populate_runs(self):
        """Two orders: A1B2C3 holds two old proof-only runs (the newer is the
        latest proof), an old and a recent leftover and an old temp directory;
        ZZ9 holds one ancient proof-only run."""

        self.proof_old = self.proof_run("A1B2C3", NOW - timedelta(days=60))
        self.proof_latest = self.proof_run("A1B2C3", NOW - timedelta(days=40))
        self.leftover_old = self.leftover_run("A1B2C3", NOW - timedelta(days=30))
        self.leftover_recent = self.leftover_run("A1B2C3", NOW - timedelta(days=2))
        self.temp_old = self.temp_run("A1B2C3", NOW - timedelta(days=20))
        self.proof_ancient = self.proof_run("ZZ9", NOW - timedelta(days=300))

    def populate(self):
        """Three superseded directories for one order (keep 2 deletes T1), one
        old and one recent report, the live pair and the regression directory."""

        for moment in (T1, T2, T3):
            self.pair(moment)
        (self.artifacts / "Order_A1B2C3.zip").write_bytes(b"live zip")
        (self.artifacts / "Order_A1B2C3.provenance.json").write_bytes(b"live sidecar")
        (self.artifacts / "regression").mkdir()
        (self.artifacts / "regression" / "Order_A1B2C3.zip").write_bytes(b"operator copy")
        self.old_report = self.report(NOW - timedelta(days=200))
        self.recent_report = self.report(NOW - timedelta(days=3))


class ListModeTest(_CliCase):
    def test_without_yes_nothing_changes_and_every_entry_is_listed(self):
        self.populate()
        before = _snapshot(self.root)
        code, stdout, stderr = self.run_main()
        self.assertEqual(0, code)
        self.assertEqual("", stderr)
        self.assertEqual(before, _snapshot(self.root))
        events = _events(stdout)
        reviewed = [e for e in events if e["event"] == "artifact_retention_reviewed"]
        finished = [e for e in events if e["event"] == "artifact_retention_finished"]
        self.assertEqual(["artifact_retention_finished"], [e["event"] for e in events[-1:]])
        self.assertEqual(1, len(finished))
        self.assertEqual(5, len(reviewed))
        self.assertEqual(
            {
                ("superseded", "would_delete", f"superseded-{report_directory_name(T1)}"),
                ("superseded", "kept_within_keep", f"superseded-{report_directory_name(T2)}"),
                ("superseded", "kept_within_keep", f"superseded-{report_directory_name(T3)}"),
                ("report", "would_delete", self.old_report.name),
                ("report", "kept_too_recent", self.recent_report.name),
            },
            {(e["kind"], e["disposition"], e["name"]) for e in reviewed},
        )
        (summary,) = finished
        self.assertEqual("list", summary["mode"])
        self.assertEqual(5, summary["reviewed_count"])
        self.assertEqual(2, summary["candidate_count"])
        self.assertEqual(0, summary["deleted_count"])
        self.assertEqual(0, summary["deleted_bytes"])
        self.assertEqual(0, summary["anomaly_count"])

    def test_the_finished_line_carries_the_policy_from_the_config(self):
        self.config = _write_config(self.root, keep_superseded=1, report_retention_days=30, run_retention_days=7)
        self.populate()
        _code, stdout, _stderr = self.run_main()
        (summary,) = [e for e in _events(stdout) if e["event"] == "artifact_retention_finished"]
        self.assertEqual((1, 30, 7), (summary["keep_superseded"], summary["report_retention_days"], summary["run_retention_days"]))
        self.assertEqual(3, summary["candidate_count"])  # keep 1 deletes two superseded, plus the old report

    def test_a_report_older_than_the_configured_days_is_the_threshold(self):
        self.report(NOW - timedelta(days=90))  # exactly: kept
        self.report(NOW - timedelta(days=90, microseconds=1))  # older: deleted
        _code, stdout, _stderr = self.run_main()
        dispositions = sorted(e["disposition"] for e in _events(stdout) if e["event"] == "artifact_retention_reviewed")
        self.assertEqual(["kept_too_recent", "would_delete"], dispositions)

    def test_a_root_without_artifacts_or_reports_is_a_clean_empty_run(self):
        os.rmdir(self.artifacts)
        os.rmdir(self.reports)
        code, stdout, stderr = self.run_main()
        self.assertEqual(0, code)
        self.assertEqual("", stderr)
        (summary,) = _events(stdout)
        self.assertEqual("artifact_retention_finished", summary["event"])
        self.assertEqual(
            (0, 0, 0, 0, 0, 0),
            tuple(
                summary[key]
                for key in (
                    "reviewed_count",
                    "candidate_count",
                    "candidate_bytes",
                    "deleted_count",
                    "deleted_bytes",
                    "anomaly_count",
                )
            ),
        )

    def test_config_root_state_files_are_never_listed(self):
        for name in ("last-run.json", "standing.json", ".scheduled.lock"):
            (self.root / name).write_bytes(b"{}")
        self.pair(T1)
        _code, stdout, _stderr = self.run_main()
        names = [e["name"] for e in _events(stdout) if e["event"] == "artifact_retention_reviewed"]
        self.assertEqual([f"superseded-{report_directory_name(T1)}"], names)


class DeleteModeTest(_CliCase):
    def test_yes_deletes_exactly_the_would_delete_entries(self):
        self.populate()
        before = _snapshot(self.root)
        code, stdout, stderr = self.run_main("--yes")
        self.assertEqual(0, code)
        self.assertEqual("", stderr)
        after = _snapshot(self.root)
        gone = set(before) - set(after)
        self.assertEqual(set(), set(after) - set(before))
        expected_gone = {
            f"artifacts/superseded-{report_directory_name(T1)}",
            f"artifacts/superseded-{report_directory_name(T1)}/Order_A1B2C3.zip",
            f"artifacts/superseded-{report_directory_name(T1)}/Order_A1B2C3.provenance.json",
            f"reports/{self.old_report.name}",
            f"reports/{self.old_report.name}/report.json",
        }
        self.assertEqual(expected_gone, gone)
        # The live pair and the operator's regression directory are byte-identical.
        for relative in (
            "artifacts/Order_A1B2C3.zip",
            "artifacts/Order_A1B2C3.provenance.json",
            "artifacts/regression",
            "artifacts/regression/Order_A1B2C3.zip",
        ):
            self.assertEqual(before[relative], after[relative])
        events = _events(stdout)
        deleted = [e for e in events if e["event"] == "artifact_retention_reviewed" and e["disposition"] == "deleted"]
        self.assertEqual(2, len(deleted))
        (summary,) = [e for e in events if e["event"] == "artifact_retention_finished"]
        self.assertEqual("delete", summary["mode"])
        self.assertEqual((2, 2), (summary["candidate_count"], summary["deleted_count"]))
        self.assertEqual(summary["candidate_bytes"], summary["deleted_bytes"])
        self.assertEqual(sum(e["byte_count"] for e in deleted), summary["deleted_bytes"])
        self.assertEqual("artifact_retention_finished", events[-1]["event"])

    def test_a_second_run_finds_nothing_to_do(self):
        self.populate()
        self.run_main("--yes")
        code, stdout, _stderr = self.run_main("--yes")
        self.assertEqual(0, code)
        (summary,) = [e for e in _events(stdout) if e["event"] == "artifact_retention_finished"]
        self.assertEqual((0, 0), (summary["candidate_count"], summary["deleted_count"]))

    def test_an_entry_that_changed_is_kept_changed_and_not_counted_deleted(self):
        for moment in (T1, T2, T3):
            self.pair(moment)
        with mock.patch.object(artifact_retention, "delete_superseded", return_value=False):
            code, stdout, stderr = self.run_main("--yes", clock=lambda: NOW)
        self.assertEqual(0, code)
        self.assertEqual("", stderr)
        events = _events(stdout)
        (line,) = [e for e in events if e.get("disposition") in ("kept_changed", "would_delete", "deleted")]
        self.assertEqual("kept_changed", line["disposition"])
        (summary,) = [e for e in events if e["event"] == "artifact_retention_finished"]
        self.assertEqual((1, 0), (summary["candidate_count"], summary["deleted_count"]))
        self.assertTrue((self.artifacts / f"superseded-{report_directory_name(T1)}").is_dir())


class RunsRetentionTest(_CliCase):
    """RET-04, D-214, D-216: runs/<ORDER_ID>/<run_ts>/ retention."""

    EXPECTED = {
        ("run", "would_delete", "A1B2C3", "20261005T030000Z"),  # NOW - 60 days
        ("run", "kept_latest_proof", "A1B2C3", "20261025T030000Z"),  # NOW - 40 days
        ("run", "would_delete", "A1B2C3", "20261104T030000Z"),  # NOW - 30 days
        ("run", "kept_too_recent", "A1B2C3", "20261202T030000Z"),  # NOW - 2 days
        ("temp", "would_delete", "A1B2C3", ".tmp-20261114T030000Z"),  # NOW - 20 days
        ("run", "kept_latest_proof", "ZZ9", "20260207T030000Z"),  # NOW - 300 days
    }

    def runs_lines(self, stdout):
        return {
            (e["kind"], e["disposition"], e["order_id"], e["name"])
            for e in _events(stdout)
            if e["event"] == "artifact_retention_reviewed" and e["kind"] in ("run", "temp")
        }

    def test_a_dry_run_lists_every_run_with_its_disposition_and_changes_nothing(self):
        self.populate_runs()
        before = _snapshot(self.root)
        code, stdout, stderr = self.run_main()
        self.assertEqual((0, ""), (code, stderr))
        self.assertEqual(before, _snapshot(self.root))
        self.assertEqual(self.EXPECTED, self.runs_lines(stdout))
        (summary,) = [e for e in _events(stdout) if e["event"] == "artifact_retention_finished"]
        self.assertEqual(("list", 6, 3, 0, 0), tuple(summary[k] for k in ("mode", "reviewed_count", "candidate_count", "deleted_count", "anomaly_count")))
        self.assertEqual(14, summary["run_retention_days"])
        self.assertEqual("artifact_retention_finished", _events(stdout)[-1]["event"])

    def test_yes_deletes_exactly_the_would_delete_run_and_temp_directories(self):
        self.populate_runs()
        before = _snapshot(self.root)
        code, stdout, stderr = self.run_main("--yes")
        self.assertEqual((0, ""), (code, stderr))
        after = _snapshot(self.root)
        gone = set(before) - set(after)
        self.assertEqual(set(), set(after) - set(before))
        expected_gone = set()
        for directory in (self.proof_old, self.leftover_old, self.temp_old):
            relative = str(directory.relative_to(self.root))
            expected_gone |= {name for name in before if name == relative or name.startswith(relative + "/")}
        self.assertEqual(expected_gone, gone)
        for directory in (self.proof_latest, self.leftover_recent, self.proof_ancient):
            self.assertTrue(directory.is_dir())
        # The order directories and the lock file survive.
        self.assertTrue((self.runs / "A1B2C3").is_dir() and (self.runs / "ZZ9").is_dir())
        self.assertEqual(before["runs/.batch.lock"], after["runs/.batch.lock"])
        events = _events(stdout)
        deleted = {
            (e["kind"], e["name"]) for e in events
            if e["event"] == "artifact_retention_reviewed" and e["disposition"] == "deleted"
        }
        self.assertEqual(
            {("run", self.proof_old.name), ("run", self.leftover_old.name), ("temp", self.temp_old.name)}, deleted
        )
        (summary,) = [e for e in events if e["event"] == "artifact_retention_finished"]
        self.assertEqual(("delete", 3, 3), (summary["mode"], summary["candidate_count"], summary["deleted_count"]))
        self.assertEqual(summary["candidate_bytes"], summary["deleted_bytes"])

    def test_a_second_run_finds_nothing_to_do(self):
        self.populate_runs()
        self.run_main("--yes")
        code, stdout, _stderr = self.run_main("--yes")
        self.assertEqual(0, code)
        (summary,) = [e for e in _events(stdout) if e["event"] == "artifact_retention_finished"]
        self.assertEqual((0, 0), (summary["candidate_count"], summary["deleted_count"]))
        self.assertEqual(
            {line for line in self.EXPECTED if line[1] != "would_delete"}, self.runs_lines(stdout)
        )

    def test_the_configured_run_retention_days_is_the_threshold(self):
        self.config = _write_config(self.root, run_retention_days=45)
        self.populate_runs()
        _code, stdout, _stderr = self.run_main()
        self.assertEqual(
            {
                ("run", "would_delete", "A1B2C3", "20261005T030000Z"),
                ("run", "kept_latest_proof", "A1B2C3", "20261025T030000Z"),
                ("run", "kept_too_recent", "A1B2C3", "20261104T030000Z"),
                ("run", "kept_too_recent", "A1B2C3", "20261202T030000Z"),
                ("temp", "kept_too_recent", "A1B2C3", ".tmp-20261114T030000Z"),
                ("run", "kept_latest_proof", "ZZ9", "20260207T030000Z"),
            },
            self.runs_lines(stdout),
        )

    def test_a_symlinked_order_directory_is_an_anomaly_and_never_followed(self):
        self.populate_runs()
        target = self.root / "elsewhere"
        (target / "20261005T030000Z").mkdir(parents=True)
        (target / "20261005T030000Z" / "precious.txt").write_bytes(b"keep")
        os.symlink(target, self.runs / "LINKED1")
        before_target = _snapshot(target)
        code, stdout, stderr = self.run_main("--yes")
        self.assertEqual(1, code)
        (failure,) = _events(stderr)
        self.assertEqual("retention_anomaly", failure["reason"])
        self.assertEqual(before_target, _snapshot(target))
        self.assertTrue(os.path.islink(self.runs / "LINKED1"))
        anomalies = [e for e in _events(stdout) if e.get("disposition") == "anomaly"]
        self.assertEqual([("run", "LINKED1", "not_applicable")], [(e["kind"], e["name"], e["order_id"]) for e in anomalies])
        # The other candidates are still handled.
        self.assertFalse(self.proof_old.exists())
        self.assertFalse(self.temp_old.exists())
        (summary,) = [e for e in _events(stdout) if e["event"] == "artifact_retention_finished"]
        self.assertEqual((1, 3), (summary["anomaly_count"], summary["deleted_count"]))

    def test_an_anomaly_in_a_dry_run_exits_one_and_changes_nothing(self):
        self.populate_runs()
        (self.runs / "A1B2C3" / "scratch").mkdir()
        (self.runs / "not-an-order!").mkdir()
        before = _snapshot(self.root)
        code, stdout, stderr = self.run_main()
        self.assertEqual(1, code)
        self.assertEqual("retention_anomaly", _events(stderr)[0]["reason"])
        self.assertEqual(before, _snapshot(self.root))
        anomalies = {(e["order_id"], e["name"]) for e in _events(stdout) if e.get("disposition") == "anomaly"}
        self.assertEqual({("A1B2C3", "scratch"), ("not_applicable", "unrenderable_name")}, anomalies)

    def test_the_plain_lock_file_and_other_plain_files_are_not_reviewed(self):
        (self.runs / "notes.txt").write_bytes(b"x")
        code, stdout, _stderr = self.run_main()
        self.assertEqual(0, code)
        self.assertEqual([], [e for e in _events(stdout) if e["event"] == "artifact_retention_reviewed"])

    def test_a_held_lock_refuses_before_runs_is_planned_or_touched(self):
        self.populate_runs()
        holder = _Holder(self.runs)
        self.addCleanup(holder.kill)
        before = _snapshot(self.root)
        with mock.patch.object(artifact_retention, "plan_runs") as planned:
            code, stdout, stderr = self.run_main("--yes")
        self.assertEqual(1, code)
        self.assertEqual("", stdout)
        self.assertEqual("batch_lock_held", _events(stderr)[0]["reason"])
        planned.assert_not_called()
        self.assertEqual(
            {k: v for k, v in before.items() if k.startswith("runs/") and k != "runs/.batch.lock"},
            {k: v for k, v in _snapshot(self.root).items() if k.startswith("runs/") and k != "runs/.batch.lock"},
        )

    def test_a_run_directory_that_changed_is_kept_changed_and_not_counted_deleted(self):
        self.populate_runs()
        with mock.patch.object(artifact_retention, "delete_run_directory", return_value=False):
            code, stdout, stderr = self.run_main("--yes")
        self.assertEqual((0, ""), (code, stderr))
        changed = [e for e in _events(stdout) if e.get("disposition") == "kept_changed"]
        self.assertEqual(3, len(changed))
        (summary,) = [e for e in _events(stdout) if e["event"] == "artifact_retention_finished"]
        self.assertEqual((3, 0), (summary["candidate_count"], summary["deleted_count"]))
        self.assertTrue(self.proof_old.is_dir())

    def test_the_first_failed_run_delete_stops_the_run(self):
        self.populate_runs()
        with mock.patch.object(
            artifact_retention, "delete_run_directory", side_effect=artifact_retention.RetentionDeleteFailed()
        ):
            code, stdout, stderr = self.run_main("--yes")
        self.assertEqual(1, code)
        self.assertEqual("retention_delete_failed", _events(stderr)[0]["reason"])
        self.assertEqual([], [e for e in _events(stdout) if e["event"] == "artifact_retention_finished"])
        for directory in (self.proof_old, self.leftover_old, self.temp_old):
            self.assertTrue(directory.is_dir())

    def test_it_needs_no_database_connection(self):
        self.populate_runs()
        with mock.patch("socket.socket.connect", side_effect=AssertionError("network used")):
            code, _stdout, stderr = self.run_main("--yes")
        self.assertEqual((0, ""), (code, stderr))
        self.assertFalse(self.proof_old.exists())

    def test_the_run_lines_carry_no_path(self):
        self.populate_runs()
        (self.runs / "A1B2C3" / "a b").mkdir()
        for extra in ((), ("--yes",)):
            _code, stdout, stderr = self.run_main(*extra)
            for text in (stdout, stderr):
                self.assertNotIn("/", text)
                self.assertNotIn(str(self.root), text)


class AnomalyTest(_CliCase):
    def anomalous(self):
        directory = self.pair(T3)
        (directory / "extra.txt").write_bytes(b"x")
        return directory

    def test_an_anomaly_fails_the_run_but_other_candidates_are_still_deleted(self):
        self.pair(T1)
        self.pair(T2)
        anomaly = self.anomalous()
        old = self.report(NOW - timedelta(days=200))
        before_anomaly = _snapshot(anomaly)
        code, stdout, stderr = self.run_main("--yes")
        self.assertEqual(1, code)
        failures = _events(stderr)
        self.assertEqual(
            [{"event": "failure", "hint": "review_the_retention_anomalies_then_rerun", "reason": "retention_anomaly", "stage": "batch"}],
            failures,
        )
        self.assertEqual(before_anomaly, _snapshot(anomaly))
        # The anomaly takes no keep slot, so both valid directories are kept.
        for moment in (T1, T2):
            self.assertTrue((self.artifacts / f"superseded-{report_directory_name(moment)}").is_dir())
        self.assertFalse(old.exists())
        events = _events(stdout)
        (summary,) = [e for e in events if e["event"] == "artifact_retention_finished"]
        self.assertEqual(1, summary["anomaly_count"])
        self.assertEqual("artifact_retention_finished", events[-1]["event"])
        anomaly_line = [e for e in events if e.get("disposition") == "anomaly"]
        self.assertEqual([anomaly.name], [e["name"] for e in anomaly_line])
        self.assertEqual(["not_applicable"], [e["order_id"] for e in anomaly_line])

    def test_the_anomaly_counts_in_list_mode_too(self):
        self.anomalous()
        before = _snapshot(self.root)
        code, stdout, stderr = self.run_main()
        self.assertEqual(1, code)
        self.assertEqual(1, len(_events(stderr)))
        self.assertEqual("retention_anomaly", _events(stderr)[0]["reason"])
        self.assertEqual(before, _snapshot(self.root))
        (summary,) = [e for e in _events(stdout) if e["event"] == "artifact_retention_finished"]
        self.assertEqual(("list", 1), (summary["mode"], summary["anomaly_count"]))

    def test_an_unrenderable_anomalous_name_is_shown_through_render_drop_file_name(self):
        weird = self.artifacts / "superseded-weird…name"
        weird.mkdir()
        code, stdout, _stderr = self.run_main()
        self.assertEqual(1, code)
        (line,) = [e for e in _events(stdout) if e.get("disposition") == "anomaly"]
        self.assertEqual("unrenderable_name", line["name"])
        self.assertNotIn("weird", stdout)

    def test_a_symlink_named_like_a_report_is_an_anomaly_and_never_followed(self):
        target = self.root / "elsewhere"
        target.mkdir()
        (target / "precious.txt").write_bytes(b"keep")
        os.symlink(target, self.reports / report_directory_name(NOW - timedelta(days=500)))
        code, _stdout, stderr = self.run_main("--yes")
        self.assertEqual(1, code)
        self.assertEqual("retention_anomaly", _events(stderr)[0]["reason"])
        self.assertEqual(b"keep", (target / "precious.txt").read_bytes())


class LockTest(_CliCase):
    def test_a_held_batch_lock_refuses_before_anything_is_scanned_or_changed(self):
        self.populate()
        holder = _Holder(self.runs)
        self.addCleanup(holder.kill)
        before = _snapshot(self.root)
        with mock.patch.object(artifact_retention, "plan_superseded") as planned:
            code, stdout, stderr = self.run_main("--yes")
        self.assertEqual(1, code)
        self.assertEqual("", stdout)
        self.assertEqual("batch_lock_held", _events(stderr)[0]["reason"])
        planned.assert_not_called()
        self.assertEqual(
            {k: v for k, v in before.items() if not k.startswith("runs")},
            {k: v for k, v in _snapshot(self.root).items() if not k.startswith("runs")},
        )

    def test_the_lock_is_held_for_the_whole_scan_and_released_after(self):
        observed = []

        def scan(artifacts_dir, *, keep):
            try:
                runlock.acquire_run_lock(self.runs)
            except runlock.RunLockHeld:
                observed.append("held")
            return ()

        with mock.patch.object(artifact_retention, "plan_superseded", side_effect=scan):
            code, _stdout, _stderr = self.run_main()
        self.assertEqual(0, code)
        self.assertEqual(["held"], observed)
        runlock.acquire_run_lock(self.runs).close()  # released: this must not raise


class FailureTest(_CliCase):
    def test_a_missing_config_argument_is_a_usage_error(self):
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr), self.assertRaises(SystemExit) as caught:
            prune_artifacts.main([])
        self.assertEqual(2, caught.exception.code)
        self.assertIn("--config", stderr.getvalue())

    def test_help_exits_zero_and_prints_usage(self):
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout), self.assertRaises(SystemExit) as caught:
            prune_artifacts.main(["--help"])
        self.assertEqual(0, caught.exception.code)
        self.assertIn("usage:", stdout.getvalue())

    def test_the_source_has_no_default_config_and_exactly_one_required_flag(self):
        source = (REPO_ROOT / "prune_artifacts.py").read_text(encoding="utf-8")
        self.assertEqual(1, source.count("required=True"))
        self.assertNotIn('default=Path("vicmap.toml")', source)

    def test_an_unreadable_config_is_config_invalid(self):
        code, stdout, stderr = self.run_main(config=self.root / "missing.toml")
        self.assertEqual(1, code)
        self.assertEqual("", stdout)
        self.assertEqual("config_invalid", _events(stderr)[0]["reason"])

    def test_a_config_without_the_scheduled_table_is_config_invalid(self):
        text = (REPO_ROOT / "vicmap.toml").read_text(encoding="utf-8")
        path = self.root / "noscheduled.toml"
        path.write_text(_SCHEDULED_TABLE.sub("", text), encoding="utf-8")
        code, _stdout, stderr = self.run_main(config=path)
        self.assertEqual(1, code)
        self.assertEqual("config_invalid", _events(stderr)[0]["reason"])

    @unittest.skipIf(os.geteuid() == 0, "root ignores directory permissions")
    def test_an_unwritable_artifacts_directory_stops_the_run_with_no_finished_line(self):
        directory = self.pair(T1)
        self.pair(T2)
        self.pair(T3)
        self.artifacts.chmod(0o500)
        self.addCleanup(self.artifacts.chmod, 0o700)
        code, stdout, stderr = self.run_main("--yes")
        self.assertEqual(1, code)
        self.assertEqual(
            [{"event": "failure", "hint": "check_the_retention_directories_are_writable_then_rerun", "reason": "retention_delete_failed", "stage": "batch"}],
            _events(stderr),
        )
        self.assertNotIn("artifact_retention_finished", stdout)
        self.artifacts.chmod(0o700)
        self.assertEqual(
            ["Order_A1B2C3.provenance.json", "Order_A1B2C3.zip"], sorted(os.listdir(directory))
        )

    def test_an_unexpected_fault_is_internal_failure_with_no_detail(self):
        with mock.patch.object(
            artifact_retention, "plan_superseded", side_effect=RuntimeError("boom /secret/path")
        ):
            code, stdout, stderr = self.run_main()
        self.assertEqual(1, code)
        self.assertEqual("", stdout)
        self.assertEqual("internal_failure", _events(stderr)[0]["reason"])
        self.assertNotIn("secret", stderr)
        self.assertNotIn("boom", stderr)

    def test_the_first_failed_delete_stops_the_run_and_later_candidates_stay(self):
        for moment in (T1, T2, T3):
            self.pair(moment)
        self.report(NOW - timedelta(days=200))
        with mock.patch.object(
            artifact_retention, "delete_superseded", side_effect=artifact_retention.RetentionDeleteFailed()
        ) as deleter:
            code, stdout, stderr = self.run_main("--yes", clock=lambda: NOW)
        self.assertEqual(1, code)
        self.assertEqual(1, deleter.call_count)
        self.assertEqual("retention_delete_failed", _events(stderr)[0]["reason"])
        self.assertNotIn("artifact_retention_finished", stdout)


class OutputIsClosedTest(_CliCase):
    def test_no_path_and_no_slash_in_any_output(self):
        self.populate()
        self.anomaly = self.pair(T3 + timedelta(days=1))
        (self.anomaly / "extra.txt").write_bytes(b"x")
        (self.artifacts / "superseded-a b").mkdir()
        for extra in ((), ("--yes",)):
            with self.subTest(extra=extra):
                _code, stdout, stderr = self.run_main(*extra)
                for text in (stdout, stderr):
                    self.assertNotIn("/", text)
                    self.assertNotIn(str(self.root), text)

    def test_every_stdout_line_is_a_known_event(self):
        self.populate()
        _code, stdout, _stderr = self.run_main("--yes")
        for event in _events(stdout):
            self.assertIn(event["event"], {"artifact_retention_reviewed", "artifact_retention_finished"})


class SubprocessSmokeTest(_CliCase):
    def test_the_script_runs_as_a_program_and_lists(self):
        self.pair(T1)
        env = {k: v for k, v in os.environ.items() if not k.startswith(("O365", "VICMAP", "TENANT"))}
        result = subprocess.run(
            [sys.executable, str(REPO_ROOT / "prune_artifacts.py"), "--config", str(self.config)],
            cwd=self.root,
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
        )
        self.assertEqual(0, result.returncode, result.stderr)
        events = _events(result.stdout)
        self.assertEqual("artifact_retention_finished", events[-1]["event"])
        self.assertEqual("list", events[-1]["mode"])
        self.assertTrue((self.artifacts / f"superseded-{report_directory_name(T1)}").is_dir())


if __name__ == "__main__":
    unittest.main()
