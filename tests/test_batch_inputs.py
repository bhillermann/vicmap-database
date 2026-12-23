"""09-09: the operator's inputs to the real batch, offline.

The drop folder (D-154, IN-03, IN-06), ``--accept-review`` (D-156), the
production ``--dry-run`` (D-157, D-177), the report's audit-sourced fields
(RPT-01b, RPT-02b, D-163, D-168, D-169) and SIGTERM (D-25), all through
``run_baseline.main`` and ``batch.production_runtime``.

No database, no network, no real mailbox: the Inbox is a fake graph, every
database call goes to FakeDatabase (the BatchDatabase facade's fake), and
the download session is a fake. The file lock, the downloader, the drop
folder's verified move, discovery and cleanup run for real in temp folders.
Helpers are local copies of tests/test_batch.py's (no test module imports
another).
"""

from __future__ import annotations

import contextlib
import dataclasses
import functools
import hashlib
import io
import json
import os
import shutil
import signal
import tempfile
import threading
import time
import unittest
from collections import deque
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from pathlib import Path
from unittest import mock

import run_baseline
from vicmap_acquire import (
    audit,
    batch,
    batch_plan,
    download,
    operator_zip,
    report,
    runlock,
)
from vicmap_acquire.evidence import ReasonCode
from vicmap_acquire.graph import MessageMetadata
from vicmap_acquire.report import report_directory_name


PROJECT = Path(__file__).resolve().parent.parent
FIXTURE = PROJECT / "tests" / "fixtures" / "Order_TRACER1.zip"
SHIPPED_CONFIG = PROJECT / "vicmap.toml"

SENDER = "noreply@datashare.maps.vic.gov.au"
MAILBOX = "automations@vegetationlink.com.au"
AUTH_RESULTS_PASS = (
    "mx.microsoft.com 1; "
    "spf=pass smtp.mailfrom=maps.vic.gov.au;"
    "dkim=pass (signature was verified) header.d=maps.vic.gov.au;"
    "dmarc=pass action=none header.from=datashare.maps.vic.gov.au;"
    "compauth=pass reason=100"
)
AUTH_RESULTS_DKIM_FAIL = AUTH_RESULTS_PASS.replace("dkim=pass", "dkim=fail")
READY_SUBJECT = "Your DataShare Order {order_id} is ready to download"
RUN_TIME = datetime(2026, 11, 18, 0, 0, tzinfo=timezone.utc)
# A live link: received the day before the run (link age 86100 s).
DOWNLOADABLE_RECEIVED = datetime(2026, 11, 17, 0, 5, tzinfo=timezone.utc)
# The nine expired orders' trusted ready mail arrived on 2026-08-19.
EXPIRED_RECEIVED = datetime(2026, 8, 19, 0, 5, tzinfo=timezone.utc)

DB_PASSWORD = "loader-secret-canary"
READER_PASSWORD = "reader-secret-canary"
PRODUCTION_ENVIRON = {
    "VICMAP_DB_PASSWORD": DB_PASSWORD,
    "VICMAP_READER_PASSWORD": READER_PASSWORD,
}
LEDGER_CALLS = frozenset(
    {
        "begin_run",
        "record_intake",
        "record_published",
        "record_recognised",
        "record_order_result",
        "finish_run",
    }
)
STEP_CALLS = frozenset({"stage", "publish", "verify_reader", "preflight_ownership"})
DROP_NOT_REMOVED_HINT = "check_the_drop_folder_is_writable_and_the_file_unchanged_then_rerun"


def _url(order_id: str, folder: str = "test") -> str:
    return (
        "https://s3.ap-southeast-2.amazonaws.com/cl-isd-prd-datashare-s3-delivery/"
        f"{folder}/Order_{order_id}.zip"
    )


def _ready_mime(order_id: str, url: str, auth: str) -> bytes:
    message = EmailMessage()
    message["From"] = SENDER
    message["To"] = MAILBOX
    message["Subject"] = READY_SUBJECT.format(order_id=order_id)
    message["Authentication-Results"] = auth
    message.set_content(f"Your order is ready.\n\nDownload: {url}\n")
    return message.as_bytes()


def _message(
    order_id: str,
    received: datetime,
    *,
    graph_id: str | None = None,
    auth: str = AUTH_RESULTS_PASS,
    url: str | None = None,
):
    graph_id = graph_id or f"graph-id-{order_id}"
    metadata = MessageMetadata(
        graph_message_id=graph_id,
        received_datetime_utc=received,
        sender=SENDER,
        subject=READY_SUBJECT.format(order_id=order_id),
    )
    return metadata, _ready_mime(order_id, url or _url(order_id), auth)


def _fingerprint(graph_id: str) -> str:
    return hashlib.sha256(graph_id.encode("utf-8")).hexdigest()[:16]


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


class _FakeGraph:
    def __init__(self, messages):
        self._metadata = [metadata for metadata, _ in messages]
        self._mime = {metadata.graph_message_id: mime for metadata, mime in messages}
        self.factory_calls = 0

    def factory(self, **_kwargs):
        self.factory_calls += 1
        return self

    def iter_message_metadata(self, cutoff_utc):
        yield from self._metadata

    def get_message_mime(self, graph_message_id):
        return self._mime[graph_message_id]


class RecordingLedger:
    def __init__(self, calls: list):
        self.calls = calls
        self.order_results: list[batch.OrderOutcome] = []
        self.intakes: list[batch_plan.AcquiredZip] = []

    def begin_run(self, run_id):
        self.calls.append(("begin_run", run_id))

    def record_intake(self, row, acquired):
        self.calls.append(("record_intake", row.order_id))
        self.intakes.append(acquired)

    def record_published(self, order_id, acquired, discovered):
        self.calls.append(("record_published", order_id))

    def record_recognised(self, row, local, proof):
        self.calls.append(("record_recognised", row.order_id))

    def record_order_result(self, run_id, outcome):
        self.calls.append(("record_order_result", outcome.order_id))
        self.order_results.append(outcome)

    def finish_run(self, run_id, result, counts):
        self.calls.append(("finish_run", result))


class _FakeResponse:
    def __init__(self, payload: bytes):
        self.status_code = 200
        self.headers = {"Content-Length": str(len(payload)), "Content-Encoding": "identity"}
        self._payload = payload

    def iter_content(self, chunk_size):
        yield self._payload

    def close(self):
        pass


class _FakeSession:
    def __init__(self, payload: bytes):
        self.auth = None
        self.trust_env = True
        self.cookies = mock.Mock()
        self.headers = {}
        self.responses = deque([_FakeResponse(payload)])
        self.urls: list[str] = []

    def get(self, url, **_kwargs):
        self.urls.append(url)
        if not self.responses:
            raise AssertionError("unexpected transport contact")
        return self.responses.popleft()

    def close(self):
        pass


class FakeDatabase:
    """The BatchDatabase facade with no database; records every call."""

    def __init__(self):
        self.calls: list = []
        self.ledger = RecordingLedger(self.calls)
        self.published_shas: dict[str, set[str]] = {}
        self.ownership_refusal = None
        self.last_published_records: dict[str, audit.LastPublishedRecord] = {}
        self.owned: dict[str, tuple[str, ...]] = {}
        self.staging: tuple[tuple[str, int], ...] = ()
        self.read_errors: dict[str, BaseException] = {}

    def names(self):
        return [call[0] for call in self.calls]

    def _read(self, name):
        if name in self.read_errors:
            raise self.read_errors[name]

    @contextlib.contextmanager
    def lock(self):
        self.calls.append(("lock",))
        try:
            yield self
        finally:
            self.calls.append(("unlock",))

    def check_alive(self):
        self.calls.append(("check_alive",))

    def preflight(self, dry_run):
        self.calls.append(("preflight", dry_run))

    def published(self, order_id, sha256):
        self.calls.append(("published", order_id, sha256))
        return sha256 in self.published_shas.get(order_id, set())

    def classify(self, run_ts, manifest_digest, target_tables):
        self.calls.append(("classify", run_ts))
        raise AssertionError("no classification in these tests")

    def owners(self, target_tables):
        self.calls.append(("owners", target_tables))
        return {table: None for table in target_tables}

    def preflight_ownership(self, order_id, target_tables):
        self.calls.append(("preflight_ownership", order_id, target_tables))
        if self.ownership_refusal is not None:
            error = self.ownership_refusal(order_id, target_tables)
            if error is not None:
                raise error

    def stage(self, discovered):
        self.calls.append(("stage", discovered.manifest.order_id))
        (discovered.run_directory / "db_load_staged_layer.stderr").write_text("", "utf-8")

    def publish(self, order_id, acquired, discovered):
        self.calls.append(("publish", order_id))
        (discovered.run_directory / "summary.json").write_text(
            json.dumps({"order_id": order_id}), "utf-8"
        )

    def verify_reader(self, target_tables):
        self.calls.append(("verify_reader", target_tables))

    def last_published(self, order_id):
        self.calls.append(("last_published", order_id))
        self._read("last_published")
        return self.last_published_records.get(order_id)

    def owned_tables(self, order_id):
        self.calls.append(("owned_tables", order_id))
        self._read("owned_tables")
        return self.owned.get(order_id, ())

    def staging_tables(self):
        self.calls.append(("staging_tables",))
        self._read("staging_tables")
        return self.staging


def _tree(path: Path):
    """Every entry under ``path`` with its kind, size, mtime and hash."""

    if not path.exists():
        return None
    found = {}
    for current, directories, files in os.walk(path):
        for name in directories:
            entry = Path(current, name)
            found[str(entry.relative_to(path))] = ("dir", os.lstat(entry).st_mtime_ns)
        for name in files:
            entry = Path(current, name)
            info = os.lstat(entry)
            found[str(entry.relative_to(path))] = (
                "file",
                info.st_size,
                info.st_mtime_ns,
                _sha256(entry),
            )
    return found


class _InputsCase(unittest.TestCase):
    """A temp root R with the shipped vicmap.toml, a separate drop folder,
    FakeDatabase and a fake download session."""

    def setUp(self):
        root_tmp = tempfile.TemporaryDirectory()
        self.addCleanup(root_tmp.cleanup)
        drop_tmp = tempfile.TemporaryDirectory()
        self.addCleanup(drop_tmp.cleanup)
        self.root = Path(root_tmp.name).resolve()
        self.drop_dir = Path(drop_tmp.name).resolve() / "drop"
        self.drop_dir.mkdir()
        self.config_path = self.root / "vicmap.toml"
        self.artifacts = self.root / "artifacts"
        self.runs = self.root / "runs"
        self.write_config(None)
        self.database = FakeDatabase()
        self.sessions: list[_FakeSession] = []
        self.environ = dict(PRODUCTION_ENVIRON)
        self.clock = lambda: RUN_TIME

    def write_config(self, drop_dir: Path | None) -> None:
        text = SHIPPED_CONFIG.read_text("utf-8")
        if drop_dir is not None:
            text = text.rstrip("\n") + f'\n\n[operator_zips]\ndrop_dir = "{drop_dir}"\n'
        self.config_path.write_text(text, "utf-8")

    def session_factory(self):
        session = _FakeSession(FIXTURE.read_bytes())
        self.sessions.append(session)
        return session

    def run_cli(self, graph, *extra):
        stdout, stderr = io.StringIO(), io.StringIO()
        factory = functools.partial(
            batch.production_runtime,
            database=self.database,
            session_factory=self.session_factory,
        )
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = run_baseline.main(
                ["--config", str(self.config_path), *extra],
                graph_factory=graph.factory,
                clock=self.clock,
                environ=self.environ,
                batch_runtime_factory=factory,
            )
        out, err = stdout.getvalue(), stderr.getvalue()
        # PROHIB-38: no path, secret, URL or graph ID in any output.
        for text in (out, err):
            for forbidden in (
                str(self.root),
                str(self.drop_dir),
                DB_PASSWORD,
                READER_PASSWORD,
                "https://",
                "graph-id-",
            ):
                self.assertNotIn(forbidden, text)
        return code, out, err

    @staticmethod
    def lines(text):
        return [json.loads(line) for line in text.splitlines() if line.strip()]

    def events(self, stdout, name):
        return [event for event in self.lines(stdout) if event["event"] == name]

    def report_dir(self, at: datetime = RUN_TIME) -> Path:
        return self.root / "reports" / report_directory_name(at)

    def batch_report(self, at: datetime = RUN_TIME) -> dict:
        text = (self.report_dir(at) / "batch.json").read_text("utf-8")
        for forbidden in (str(self.root), str(self.drop_dir), DB_PASSWORD, "https://", "graph-id-"):
            self.assertNotIn(forbidden, text)
        return json.loads(text)

    def row(self, built: dict, order_id: str) -> dict:
        (found,) = [row for row in built["orders"] if row["order_id"] == order_id]
        return found

    def drop(self, order_id: str) -> Path:
        path = self.drop_dir / f"Order_{order_id}.zip"
        shutil.copyfile(FIXTURE, path)
        return path

    def place_zip(self, order_id: str, graph_id: str) -> str:
        """A zip and its email sidecar already in artifacts/; returns its sha256."""

        self.artifacts.mkdir(exist_ok=True)
        path = self.artifacts / f"Order_{order_id}.zip"
        shutil.copyfile(FIXTURE, path)
        data = path.read_bytes()
        sha256 = hashlib.sha256(data).hexdigest()
        download.write_provenance_sidecar(
            path,
            order_id=order_id,
            message_fingerprint=_fingerprint(graph_id),
            sha256=sha256,
            byte_count=len(data),
        )
        return sha256

    def results(self):
        return {outcome.order_id: outcome for outcome in self.database.ledger.order_results}

    def finish(self):
        return [call for call in self.database.calls if call[0] == "finish_run"]

    def lock_is_free(self):
        runlock.acquire_run_lock(self.runs).close()
        return True


# ======================================================================
# Task 1: the drop folder inside the batch (D-154, D-164, D-175, IN-03, IN-06)
# ======================================================================


class DropFolderBatchTracerTest(_InputsCase):
    """ZIP-02 through the batch: an expired order's dropped zip is ingested
    with the run's one scan and published in the same run."""

    def setUp(self):
        super().setUp()
        self.write_config(self.drop_dir)

    def test_expired_order_from_the_drop_folder_is_published(self):
        self.drop("EXP001")
        graph = _FakeGraph([_message("EXP001", EXPIRED_RECEIVED)])

        code, stdout, stderr = self.run_cli(graph)

        self.assertEqual(0, code, stderr)
        self.assertEqual("", stderr)
        # One scan, used by the drop folder and the plan; never re-fetched.
        self.assertEqual(1, graph.factory_calls)
        self.assertEqual([], self.sessions)

        # The verified move: the zip and an operator_zip sidecar in
        # artifacts/, and the drop file gone.
        zip_path = self.artifacts / "Order_EXP001.zip"
        self.assertEqual(FIXTURE.read_bytes(), zip_path.read_bytes())
        provenance = download.read_provenance_sidecar(zip_path, order_id="EXP001")
        self.assertEqual(
            ("operator_zip", _fingerprint("graph-id-EXP001")),
            (provenance.source, provenance.message_fingerprint),
        )
        self.assertEqual([], list(self.drop_dir.iterdir()))

        events = self.lines(stdout)
        names = [event["event"] for event in events]
        (ingested,) = self.events(stdout, "operator_zip_ingested")
        self.assertEqual(
            ("EXP001", "drop_folder", True),
            (ingested["order_id"], ingested["intake"], ingested["drop_file_removed"]),
        )
        (processed,) = self.events(stdout, "zip_drop_folder_processed")
        self.assertEqual(
            (1, 0, 0),
            (processed["accepted_count"], processed["refused_count"], processed["ignored_count"]),
        )
        (recorded,) = self.events(stdout, "batch_order_recorded")
        self.assertEqual(
            ("EXP001", "use_supplied_zip", "published"),
            (recorded["order_id"], recorded["planned_action"], recorded["status"]),
        )
        # The drop folder ran once, after the scan and before any order.
        self.assertLess(names.index("operator_zip_ingested"), names.index("zip_drop_folder_processed"))
        self.assertLess(names.index("zip_drop_folder_processed"), names.index("batch_order_recorded"))
        names_db = self.database.names()
        self.assertLess(names_db.index("begin_run"), names_db.index("record_intake"))

        # The ledger got the operator zip as the intake.
        (acquired,) = self.database.ledger.intakes
        self.assertEqual(("operator_zip", provenance.sha256), (acquired.source, acquired.sha256))
        outcome = self.results()["EXP001"]
        self.assertEqual(
            (batch_plan.PlannedAction.USE_SUPPLIED_ZIP, batch_plan.OrderRunStatus.PUBLISHED),
            (outcome.planned_action, outcome.status),
        )
        self.assertEqual([("finish_run", "completed")], self.finish())

        built = self.batch_report()
        self.assertEqual(
            {
                "configured": True,
                "accepted_count": 1,
                "refused_count": 0,
                "ignored_count": 0,
                "not_removed_order_ids": [],
                "run_failed": False,
            },
            built["drop_folder"],
        )
        row = self.row(built, "EXP001")
        self.assertEqual(("use_supplied_zip", "published"), (row["planned_action"], row["load_status"]))
        # Pitfall 8: the stale supply_zip action is gone once it is loaded.
        self.assertEqual([], [a for a in built["operator_actions"] if a["order_id"] == "EXP001"])

    def test_a_kept_drop_file_is_a_run_failure_but_the_order_still_runs(self):
        self.drop("EXP001")
        graph = _FakeGraph([_message("EXP001", EXPIRED_RECEIVED)])

        with mock.patch.object(operator_zip, "_remove_drop_file", return_value=False):
            code, stdout, stderr = self.run_cli(graph)

        self.assertEqual(1, code)
        (failure,) = self.lines(stderr)
        self.assertEqual(
            {"reason": "zip_drop_file_not_removed", "order_id": "EXP001", "hint": DROP_NOT_REMOVED_HINT},
            {key: failure.get(key) for key in ("reason", "order_id", "hint")},
        )
        (ingested,) = self.events(stdout, "operator_zip_ingested")
        self.assertIs(False, ingested["drop_file_removed"])
        # IN-06: the order is still processed.
        self.assertEqual(batch_plan.OrderRunStatus.PUBLISHED, self.results()["EXP001"].status)
        self.assertTrue((self.drop_dir / "Order_EXP001.zip").is_file())
        built = self.batch_report()
        self.assertEqual(["EXP001"], built["drop_folder"]["not_removed_order_ids"])
        self.assertIs(True, built["drop_folder"]["run_failed"])
        self.assertEqual("published", self.row(built, "EXP001")["load_status"])
        self.assertEqual([("finish_run", "completed_with_failures")], self.finish())
        (finished,) = self.events(stdout, "batch_run_finished")
        self.assertEqual("completed_with_failures", finished["result"])

    def test_an_artifact_write_or_internal_failure_refusal_makes_the_run_exit_1(self):
        for reason, injected in (
            (
                "artifact_write_failed",
                {"return_value": operator_zip.ZipRefused(ReasonCode.ARTIFACT_WRITE_FAILED, "EXP001")},
            ),
            ("internal_failure", {"side_effect": RuntimeError("boom")}),
        ):
            with self.subTest(reason=reason):
                self.database = FakeDatabase()
                shutil.rmtree(self.root / "reports", ignore_errors=True)
                self.drop("EXP001")
                graph = _FakeGraph([_message("EXP001", EXPIRED_RECEIVED)])

                with mock.patch.object(operator_zip, "_ingest_drop_file", **injected):
                    code, stdout, stderr = self.run_cli(graph)

                self.assertEqual(1, code)
                (failure,) = self.lines(stderr)
                self.assertEqual((reason, "EXP001"), (failure["reason"], failure["order_id"]))
                # Nothing was supplied, so the order waits for its zip.
                self.assertEqual(
                    batch_plan.OrderRunStatus.WAITING_FOR_ZIP, self.results()["EXP001"].status
                )
                built = self.batch_report()
                self.assertEqual(
                    (0, 1, True),
                    (
                        built["drop_folder"]["accepted_count"],
                        built["drop_folder"]["refused_count"],
                        built["drop_folder"]["run_failed"],
                    ),
                )
                self.assertEqual([("finish_run", "completed_with_failures")], self.finish())

    def test_an_ordinary_refusal_alone_never_changes_the_exit_code(self):
        # An expired order held for review is refused by the drop folder
        # with a closed reason: a normal outcome of a successful run.
        self.drop("EXP001")
        graph = _FakeGraph(
            [
                _message("EXP001", EXPIRED_RECEIVED),
                _message(
                    "EXP001",
                    EXPIRED_RECEIVED + timedelta(hours=1),
                    graph_id="graph-id-EXP001-newer",
                    auth=AUTH_RESULTS_DKIM_FAIL,
                ),
            ]
        )

        code, _stdout, stderr = self.run_cli(graph)

        self.assertEqual(0, code, stderr)
        (failure,) = self.lines(stderr)
        self.assertEqual("zip_order_newer_unauthenticated", failure["reason"])
        self.assertEqual(batch_plan.OrderRunStatus.HELD_FOR_REVIEW, self.results()["EXP001"].status)
        self.assertIs(False, self.batch_report()["drop_folder"]["run_failed"])

    def test_a_drop_dir_overlapping_runs_reports_or_artifacts_is_config_invalid(self):
        for name in ("runs", "reports", "artifacts"):
            with self.subTest(overlap=name):
                self.database = FakeDatabase()
                inside = self.root / name / "drop"
                inside.mkdir(parents=True, exist_ok=True)
                dropped = inside / "Order_EXP001.zip"
                shutil.copyfile(FIXTURE, dropped)
                before = _tree(inside)
                self.write_config(inside)
                graph = _FakeGraph([_message("EXP001", EXPIRED_RECEIVED)])

                code, stdout, stderr = self.run_cli(graph)

                self.assertEqual(1, code)
                (failure,) = self.lines(stderr)
                self.assertEqual("config_invalid", failure["reason"])
                self.assertEqual([], self.events(stdout, "batch_order_recorded"))
                self.assertEqual([], self.database.ledger.order_results)
                self.assertNotIn("record_intake", self.database.names())
                self.assertEqual([("finish_run", "run_failed")], self.finish())
                # Nothing in the drop folder was touched; no order zip landed.
                self.assertEqual(before, _tree(inside))
                self.assertFalse((self.artifacts / "Order_EXP001.zip").exists())
                self.assertFalse(self.report_dir().exists())
                self.assertTrue(self.lock_is_free())
                shutil.rmtree(self.root / name)

    def test_no_operator_zips_table_skips_the_step(self):
        self.write_config(None)
        self.drop("EXP001")
        graph = _FakeGraph(
            [_message("EXP001", EXPIRED_RECEIVED), _message("DWN001", DOWNLOADABLE_RECEIVED)]
        )

        code, stdout, stderr = self.run_cli(graph)

        self.assertEqual(0, code, stderr)
        self.assertEqual("", stderr)
        self.assertEqual([], self.events(stdout, "zip_drop_folder_processed"))
        self.assertTrue((self.drop_dir / "Order_EXP001.zip").is_file())
        built = self.batch_report()
        self.assertEqual(
            {
                "configured": False,
                "accepted_count": 0,
                "refused_count": 0,
                "ignored_count": 0,
                "not_removed_order_ids": [],
                "run_failed": False,
            },
            built["drop_folder"],
        )
        self.assertEqual("waiting_for_zip", self.row(built, "EXP001")["load_status"])
        self.assertEqual("published", self.row(built, "DWN001")["load_status"])

    def test_a_downloadable_orders_zip_is_refused_left_in_place_and_downloaded(self):
        dropped = self.drop("DWN001")
        before = _tree(self.drop_dir)
        graph = _FakeGraph([_message("DWN001", DOWNLOADABLE_RECEIVED)])

        code, stdout, stderr = self.run_cli(graph)

        self.assertEqual(0, code, stderr)
        (failure,) = self.lines(stderr)
        self.assertEqual(("zip_order_downloadable", "DWN001"), (failure["reason"], failure["order_id"]))
        self.assertEqual(before, _tree(self.drop_dir))
        self.assertTrue(dropped.is_file())
        # D-175: the batch downloads it itself.
        (session,) = self.sessions
        self.assertEqual([_url("DWN001")], session.urls)
        provenance = download.read_provenance_sidecar(
            self.artifacts / "Order_DWN001.zip", order_id="DWN001"
        )
        self.assertEqual("email_download", provenance.source)
        outcome = self.results()["DWN001"]
        self.assertEqual(
            (batch_plan.PlannedAction.DOWNLOAD, batch_plan.OrderRunStatus.PUBLISHED),
            (outcome.planned_action, outcome.status),
        )
        drop_row = self.batch_report()["drop_folder"]
        self.assertEqual((0, 1, False), (drop_row["accepted_count"], drop_row["refused_count"], drop_row["run_failed"]))

    def test_only_an_operator_zip_sidecar_is_marked_supplied_this_run(self):
        # Defence in depth: a "supplied" order whose zip on disk still has
        # an email sidecar is loaded as the zip on disk, never relabelled.
        self.write_config(None)
        self.place_zip("EXP001", "graph-id-EXP001")
        graph = _FakeGraph([_message("EXP001", EXPIRED_RECEIVED)])
        runtime = batch.production_runtime(
            self.config_path,
            self.environ,
            graph_factory=graph.factory,
            clock=self.clock,
            session_factory=self.session_factory,
            database=self.database,
        )
        runtime = dataclasses.replace(
            runtime,
            drop_folder=lambda scan: batch.DropFolderStep(
                report.DropFolderSummary(configured=True, accepted_count=1),
                supplied_order_ids=frozenset({"EXP001"}),
            ),
        )
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            code = batch.run_batch(runtime, batch.BatchOptions(), clock=self.clock)

        self.assertEqual(0, code)
        self.assertEqual(
            batch_plan.PlannedAction.USE_ZIP_ON_DISK, self.results()["EXP001"].planned_action
        )

    def test_an_unwritable_drop_dir_is_a_run_failure_that_still_runs_the_orders(self):
        self.drop("EXP001")
        graph = _FakeGraph(
            [_message("EXP001", EXPIRED_RECEIVED), _message("DWN001", DOWNLOADABLE_RECEIVED)]
        )
        real_access = os.access
        drop_dir = self.drop_dir

        def access(path, mode, *args, **kwargs):
            if Path(path) == drop_dir and mode & os.W_OK:
                return False
            return real_access(path, mode, *args, **kwargs)

        with mock.patch.object(operator_zip.os, "access", side_effect=access):
            code, stdout, stderr = self.run_cli(graph)

        self.assertEqual(1, code)
        (failure,) = self.lines(stderr)
        self.assertEqual("zip_drop_dir_not_writable", failure["reason"])
        self.assertEqual("published", self.row(self.batch_report(), "DWN001")["load_status"])
        self.assertEqual("waiting_for_zip", self.row(self.batch_report(), "EXP001")["load_status"])
        self.assertIs(True, self.batch_report()["drop_folder"]["run_failed"])
        self.assertTrue((self.drop_dir / "Order_EXP001.zip").is_file())


class DropFolderRuleOracleTest(unittest.TestCase):
    """IN-06 differential oracle: the batch repeats ingest_zip's run-failure
    rule, so ingest_zip's own ``_DropFolderRenderer`` is the independent
    implementation it is checked against, over every closed refusal reason
    and every ingested and ignored shape."""

    @staticmethod
    def _ingested(removed):
        return operator_zip.ZipIngested(
            order_id="EXP001",
            sha256="c" * 64,
            byte_count=10,
            message_fingerprint="d" * 16,
            supplied_at=RUN_TIME,
            intake="drop_folder",
            archived_existing=False,
            drop_file_removed=removed,
            fingerprint_hex_chars=16,
        )

    def _cases(self):
        for reason in ReasonCode:
            yield f"refused:{reason.value}", operator_zip.ZipRefused(reason, "EXP001")
        yield "refused:no_order", operator_zip.ZipRefused(ReasonCode.ZIP_FILENAME_INVALID, None)
        yield "ingested:removed", self._ingested(True)
        yield "ingested:kept", self._ingested(False)
        for why in ("name_not_exact", "not_a_regular_file"):
            yield f"ignored:{why}", operator_zip.ZipIgnored(
                why, operator_zip.render_drop_file_name("notes.txt")
            )

    @staticmethod
    def _feed(renderer, result):
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            renderer(result)
        return stdout.getvalue(), stderr.getvalue()

    def test_the_batch_rule_matches_the_cli_rule_for_every_result(self):
        import ingest_zip

        checked = 0
        for label, result in self._cases():
            with self.subTest(case=label):
                oracle = ingest_zip._DropFolderRenderer()
                ours = batch._DropFolderRenderer()
                oracle_out = self._feed(oracle, result)
                ours_out = self._feed(ours, result)
                self.assertEqual(oracle.run_failed or oracle.render_failed, ours.run_failed)
                self.assertEqual(oracle_out, ours_out)
                checked += 1
        self.assertGreater(checked, len(ReasonCode))

    def test_an_unknown_removal_state_fails_closed_where_the_cli_would_not(self):
        # Recorded divergence: the drop-folder intake always sets a bool, so
        # None is unreachable; the batch treats it as a kept file.
        import ingest_zip

        oracle, ours = ingest_zip._DropFolderRenderer(), batch._DropFolderRenderer()
        self._feed(oracle, self._ingested(None))
        self._feed(ours, self._ingested(None))
        self.assertFalse(oracle.run_failed)
        self.assertTrue(ours.run_failed)


# ======================================================================
# Task 2: --accept-review (D-156) and the production dry run (D-157, D-177)
# ======================================================================

HELD_GRAPH_ID = "graph-id-HLD001"
NEWER_GRAPH_ID = "graph-id-HLD001-newer"
OTHER_NEWER_GRAPH_ID = "graph-id-HLD002-newer"


def _held_inbox():
    """HLD001 and HLD002 are downloadable, each with a newer unauthenticated
    ready mail whose link differs from the trusted one (IN-01)."""

    return _FakeGraph(
        [
            _message("HLD001", DOWNLOADABLE_RECEIVED, graph_id=HELD_GRAPH_ID),
            _message(
                "HLD001",
                DOWNLOADABLE_RECEIVED + timedelta(hours=1),
                graph_id=NEWER_GRAPH_ID,
                auth=AUTH_RESULTS_DKIM_FAIL,
                url=_url("HLD001", folder="test/forged"),
            ),
            _message("HLD002", DOWNLOADABLE_RECEIVED, graph_id="graph-id-HLD002"),
            _message(
                "HLD002",
                DOWNLOADABLE_RECEIVED + timedelta(hours=1),
                graph_id=OTHER_NEWER_GRAPH_ID,
                auth=AUTH_RESULTS_DKIM_FAIL,
            ),
        ]
    )


class AcceptReviewTest(_InputsCase):
    """D-156, PROHIB-36: the exact-message acknowledgement clears one hold."""

    def test_a_hold_clears_in_the_next_run_given_its_exact_fingerprint(self):
        graph = _held_inbox()
        flagged = _fingerprint(NEWER_GRAPH_ID)

        # Run 1: held, with the review action in the report.
        code, stdout, stderr = self.run_cli(graph)
        self.assertEqual(0, code, stderr)
        held = self.results()["HLD001"]
        self.assertEqual(
            (batch_plan.OrderRunStatus.HELD_FOR_REVIEW, batch_plan.PlanReason.NEEDS_REVIEW_NEWER_UNAUTHENTICATED),
            (held.status, held.reason),
        )
        self.assertEqual((), held.review_ack)
        first = self.batch_report()
        review = [
            (a["order_id"], a["action"])
            for a in first["operator_actions"]
            if a["action"] == "review_newer_unauthenticated_message"
        ]
        self.assertEqual(
            [
                ("HLD001", "review_newer_unauthenticated_message"),
                ("HLD002", "review_newer_unauthenticated_message"),
            ],
            sorted(review),
        )
        self.assertEqual([], self.row(first, "HLD001")["review_ack"])
        self.assertEqual([], self.sessions)

        # Run 2, one minute later, acknowledging HLD001's flagged message.
        later = RUN_TIME + timedelta(minutes=1)
        self.clock = lambda: later
        self.database = FakeDatabase()
        code, stdout, stderr = self.run_cli(graph, "--accept-review", f"HLD001:{flagged}")

        self.assertEqual(0, code, stderr)
        outcome = self.results()["HLD001"]
        self.assertEqual(
            (batch_plan.PlannedAction.DOWNLOAD, batch_plan.OrderRunStatus.PUBLISHED),
            (outcome.planned_action, outcome.status),
        )
        # The run_orders row carries the acknowledgement.
        self.assertEqual((flagged,), outcome.review_ack)
        # PROHIB-36: the trusted message is still the selected one; the
        # unauthenticated link was never used.
        self.assertEqual(_fingerprint(HELD_GRAPH_ID), outcome.message_fingerprint)
        (session,) = self.sessions
        self.assertEqual([_url("HLD001")], session.urls)
        # HLD002 was not acknowledged: still held, no review_ack.
        self.assertEqual(batch_plan.OrderRunStatus.HELD_FOR_REVIEW, self.results()["HLD002"].status)
        self.assertEqual((), self.results()["HLD002"].review_ack)

        second = self.batch_report(later)
        self.assertEqual([flagged], self.row(second, "HLD001")["review_ack"])
        self.assertEqual("published", self.row(second, "HLD001")["load_status"])
        review = [
            a["order_id"]
            for a in second["operator_actions"]
            if a["action"] == "review_newer_unauthenticated_message"
        ]
        self.assertEqual(["HLD002"], review)
        # The acknowledged note stays visible in both reports (original scan).
        notes = [n["note"] for n in self.row(second, "HLD001")["notes"]]
        self.assertIn("newer_unauthenticated_message", notes)
        inventory = json.loads((self.report_dir(later) / "inventory.json").read_text("utf-8"))
        (inventory_row,) = [r for r in inventory["orders"] if r["order_id"] == "HLD001"]
        self.assertIn("newer_unauthenticated_message", [n["note"] for n in inventory_row["notes"]])

    def test_an_acknowledgement_is_recorded_in_a_dry_run_entry_too(self):
        graph = _held_inbox()
        flagged = _fingerprint(NEWER_GRAPH_ID)

        code, stdout, stderr = self.run_cli(graph, "--dry-run", "--accept-review", f"HLD001:{flagged}")

        self.assertEqual(0, code, stderr)
        planned = {e["order_id"]: e["planned_action"] for e in self.events(stdout, "batch_order_planned")}
        self.assertEqual({"HLD001": "download", "HLD002": "hold_for_review"}, planned)
        self.assertEqual([flagged], self.row(self.batch_report(), "HLD001")["review_ack"])

    def test_an_unmatched_acknowledgement_stops_the_run_before_any_order(self):
        self.write_config(self.drop_dir)
        right = _fingerprint(NEWER_GRAPH_ID)
        for label, value in (
            ("matches_no_note", "HLD001:0123456789abcdef"),
            ("prefix", f"HLD001:{right[:8]}"),
            ("another_orders_fingerprint", f"HLD001:{_fingerprint(OTHER_NEWER_GRAPH_ID)}"),
            ("the_trusted_message", f"HLD001:{_fingerprint(HELD_GRAPH_ID)}"),
            ("order_not_in_the_scan", f"ZZZ999:{right}"),
        ):
            for dry_run in (False, True):
                with self.subTest(case=label, dry_run=dry_run):
                    self.database = FakeDatabase()
                    self.drop("EXP001")
                    before = _tree(self.drop_dir)
                    graph = _held_inbox()
                    extra = ["--accept-review", value, "--accept-review", f"HLD001:{right}"]
                    if dry_run:
                        extra.append("--dry-run")

                    code, stdout, stderr = self.run_cli(graph, *extra)

                    self.assertEqual(1, code)
                    (failure,) = self.lines(stderr)
                    self.assertEqual("batch_review_ack_unmatched", failure["reason"])
                    self.assertNotIn("order_id", failure)
                    self.assertEqual([], self.events(stdout, "batch_order_recorded"))
                    self.assertEqual([], self.events(stdout, "batch_order_planned"))
                    self.assertEqual([], self.events(stdout, "zip_drop_folder_processed"))
                    self.assertEqual([], self.database.ledger.order_results)
                    self.assertFalse((self.root / "reports").exists())
                    self.assertEqual(before, _tree(self.drop_dir))
                    self.assertEqual([], self.sessions)
                    self.assertEqual(
                        [] if dry_run else [("finish_run", "run_failed")], self.finish()
                    )


class ProductionDryRunTest(_InputsCase):
    """D-157, D-177, PROHIB-40: the dry run takes both locks, reads, plans
    the drop folder read-only, reports, and changes nothing."""

    def setUp(self):
        super().setUp()
        self.write_config(self.drop_dir)
        self.drop("EXP001")  # expired: acceptable
        self.drop("DWN002")  # downloadable: refused
        (self.drop_dir / "notes.txt").write_text("not a zip\n", "utf-8")  # ignored
        self.okv_sha = self.place_zip("OKV001", "graph-id-OKV001")
        self.database.published_shas["OKV001"] = {self.okv_sha}
        # Pre-create the lock file so runs/ can be compared before and after.
        runlock.acquire_run_lock(self.runs).close()

    def _graph(self):
        return _FakeGraph(
            [
                _message("DWN001", DOWNLOADABLE_RECEIVED),
                _message("DWN002", DOWNLOADABLE_RECEIVED - timedelta(hours=1)),
                _message("EXP001", EXPIRED_RECEIVED),
                _message("OKV001", EXPIRED_RECEIVED),
            ]
        )

    def test_the_dry_run_plans_everything_and_changes_nothing(self):
        before = {name: _tree(path) for name, path in self._trees().items()}
        graph = self._graph()

        code, stdout, stderr = self.run_cli(graph, "--dry-run")

        self.assertEqual(0, code, stderr)
        # The refused dropped zip prints its refusal line; nothing else fails.
        (failure,) = self.lines(stderr)
        self.assertEqual(("zip_order_downloadable", "DWN002"), (failure["reason"], failure["order_id"]))
        (ignored,) = self.events(stdout, "zip_drop_file_ignored")
        self.assertEqual("name_not_exact", ignored["reason"])
        planned = {
            e["order_id"]: e["planned_action"] for e in self.events(stdout, "batch_order_planned")
        }
        self.assertEqual(
            {
                "DWN001": "download",
                "DWN002": "download",
                "EXP001": "use_supplied_zip",
                "OKV001": "skip_already_published",
            },
            planned,
        )
        self.assertEqual([], self.events(stdout, "operator_zip_ingested"))
        self.assertEqual([], self.events(stdout, "zip_drop_folder_processed"))

        # No ledger call, no step, no privilege probe, one scan, no download.
        names = set(self.database.names())
        self.assertEqual(set(), names & LEDGER_CALLS)
        self.assertEqual(set(), names & STEP_CALLS)
        self.assertEqual(
            [("preflight", True)], [c for c in self.database.calls if c[0] == "preflight"]
        )
        self.assertEqual(("lock",), self.database.calls[0])
        self.assertEqual(("unlock",), self.database.calls[-1])
        self.assertEqual(1, graph.factory_calls)
        self.assertEqual([], self.sessions)
        # published is still read for the dropped zip a real run would ingest.
        self.assertIn(("published", "EXP001", _sha256(FIXTURE)), self.database.calls)

        # The drop folder, artifacts/ and runs/ are byte-for-byte unchanged.
        after = {name: _tree(path) for name, path in self._trees().items()}
        self.assertEqual(before, after)

        self.assertEqual(
            ["batch.json", "inventory.json"], sorted(p.name for p in self.report_dir().iterdir())
        )
        built = self.batch_report()
        self.assertEqual("dry_run", built["mode"])
        self.assertEqual(
            {
                "configured": True,
                "accepted_count": 1,
                "refused_count": 1,
                "ignored_count": 1,
                "not_removed_order_ids": [],
                "run_failed": False,
            },
            built["drop_folder"],
        )
        self.assertEqual(
            ("use_supplied_zip", "not_run"),
            (self.row(built, "EXP001")["planned_action"], self.row(built, "EXP001")["load_status"]),
        )
        self.assertEqual("not_yet_known", built["collisions"])
        self.assertTrue(self.lock_is_free())

    def test_an_unwritable_drop_dir_in_a_dry_run_is_reported_and_exits_1(self):
        before = _tree(self.drop_dir)
        real_access = os.access
        drop_dir = self.drop_dir

        def access(path, mode, *args, **kwargs):
            if Path(path) == drop_dir and mode & os.W_OK:
                return False
            return real_access(path, mode, *args, **kwargs)

        with mock.patch.object(operator_zip.os, "access", side_effect=access):
            code, stdout, stderr = self.run_cli(self._graph(), "--dry-run")

        self.assertEqual(1, code)
        (failure,) = self.lines(stderr)
        self.assertEqual("zip_drop_dir_not_writable", failure["reason"])
        self.assertEqual("wait_for_zip", self.row(self.batch_report(), "EXP001")["planned_action"])
        self.assertIs(True, self.batch_report()["drop_folder"]["run_failed"])
        self.assertEqual(before, _tree(self.drop_dir))

    def test_a_drop_dir_inside_runs_stops_the_dry_run_too(self):
        inside = self.runs / "drop"
        inside.mkdir()
        shutil.copyfile(FIXTURE, inside / "Order_EXP001.zip")
        before = _tree(inside)
        self.write_config(inside)

        code, stdout, stderr = self.run_cli(self._graph(), "--dry-run")

        self.assertEqual(1, code)
        (failure,) = self.lines(stderr)
        self.assertEqual("config_invalid", failure["reason"])
        self.assertEqual([], self.events(stdout, "batch_order_planned"))
        self.assertFalse((self.root / "reports").exists())
        self.assertEqual(before, _tree(inside))

    def test_a_dry_run_report_read_failure_exits_1(self):
        self.database.read_errors["staging_tables"] = audit.ConnectionFailed()

        code, stdout, stderr = self.run_cli(self._graph(), "--dry-run")

        self.assertEqual(1, code)
        failures = [f["reason"] for f in self.lines(stderr)]
        self.assertEqual(["zip_order_downloadable", "db_audit_read_failed"], failures)
        built = self.batch_report()
        self.assertEqual("not_yet_known", built["leftovers"])
        self.assertEqual("not_yet_known", self.row(built, "OKV001")["last_published_delivery"])
        self.assertEqual(set(), set(self.database.names()) & LEDGER_CALLS)

    def test_an_internal_failure_while_planning_a_dropped_zip_exits_1(self):
        before = _tree(self.drop_dir)
        with mock.patch.object(operator_zip, "_plan_drop_file", side_effect=RuntimeError("boom")):
            code, stdout, stderr = self.run_cli(self._graph(), "--dry-run")

        self.assertEqual(1, code)
        reasons = sorted((f["reason"], f.get("order_id")) for f in self.lines(stderr))
        self.assertEqual(
            [("internal_failure", "DWN002"), ("internal_failure", "EXP001")], reasons
        )
        drop_row = self.batch_report()["drop_folder"]
        self.assertEqual((0, 2, True), (drop_row["accepted_count"], drop_row["refused_count"], drop_row["run_failed"]))
        self.assertEqual("wait_for_zip", self.row(self.batch_report(), "EXP001")["planned_action"])
        self.assertEqual(before, _tree(self.drop_dir))

    def _trees(self):
        return {"drop": self.drop_dir, "artifacts": self.artifacts, "runs": self.runs}


# ======================================================================
# Task 3: audit-sourced report data (RPT-01b, RPT-02b, D-163, D-168, D-169)
# and SIGTERM (D-25)
# ======================================================================

OKV_TABLES = ("okv_layer_b", "okv_layer_a")
LEFTOVER_STAGING = "staged_layer_20261001t000000z"
EARLIER_RUN_TS = "20261001T000000Z"
OTHER_ORDER = "OTH001"


class BatchReportDataTest(_InputsCase):
    """batch.json's audit-sourced fields from real records, through the
    production runtime."""

    def setUp(self):
        super().setUp()
        self.okv_sha = self.place_zip("OKV001", "graph-id-OKV001")
        self.database.published_shas["OKV001"] = {self.okv_sha}
        self.database.last_published_records["OKV001"] = audit.LastPublishedRecord(
            artifact_sha256=self.okv_sha,
            message_fingerprint=_fingerprint("graph-id-OKV001"),
            origin="email_download",
            run_ts=EARLIER_RUN_TS,
            status="published",
            published_at=datetime(2026, 10, 1, 0, 10, tzinfo=timezone.utc),
        )
        self.database.owned["OKV001"] = OKV_TABLES
        self.database.staging = ((LEFTOVER_STAGING, 8192),)
        # An earlier failed run directory still holding its unpacked delivery.
        self.earlier = self.runs / "AAA111" / EARLIER_RUN_TS
        (self.earlier / "delivery").mkdir(parents=True)
        (self.earlier / "delivery" / "layer.dat").write_bytes(b"x" * 1234)

    def _earlier_bytes(self):
        # The run directory, its one sub-directory and its one file, lstat-sized.
        return (
            os.lstat(self.earlier).st_size
            + os.lstat(self.earlier / "delivery").st_size
            + 1234
        )

    def _graph(self, *extra):
        return _FakeGraph(
            [
                _message("DWN001", DOWNLOADABLE_RECEIVED),
                _message("OKV001", EXPIRED_RECEIVED),
                _message("WAI001", EXPIRED_RECEIVED),
                *extra,
            ]
        )

    def test_the_report_fields_come_from_the_audit_records(self):
        code, stdout, stderr = self.run_cli(self._graph())

        self.assertEqual(0, code, stderr)
        self.assertEqual("", stderr)
        built = self.batch_report()

        okv = self.row(built, "OKV001")
        self.assertEqual("skipped_published", okv["load_status"])
        self.assertEqual(
            {
                "artifact_sha256_prefix": self.okv_sha[:16],
                "message_fingerprint": _fingerprint("graph-id-OKV001"),
                "run_ts": "20261001T000000Z",
                "published_at": "2026-10-01T00:10:00.000000+00:00",
                "origin": "email_download",
            },
            okv["last_published_delivery"],
        )
        # Not loaded this run: the tables it owns, sorted.
        self.assertEqual(["okv_layer_a", "okv_layer_b"], okv["target_tables"])
        self.assertEqual(2, okv["layers"])
        self.assertEqual("not_applicable", okv["download"])

        dwn = self.row(built, "DWN001")
        self.assertEqual("published", dwn["load_status"])
        self.assertEqual("none", dwn["last_published_delivery"])
        self.assertEqual({"link_age_seconds": 86100, "result": "downloaded"}, dwn["download"])
        run_directory = self.runs / "DWN001" / "20261118T000000Z"
        manifest = json.loads((run_directory / "manifest.json").read_text("utf-8"))
        self.assertEqual(
            sorted(layer["target_table"] for layer in manifest["layers"]), dwn["target_tables"]
        )

        wai = self.row(built, "WAI001")
        self.assertEqual("waiting_for_zip", wai["load_status"])
        # Owning nothing says nothing about an order's tables.
        self.assertEqual("not_yet_known", wai["target_tables"])
        self.assertEqual("none", wai["last_published_delivery"])

        # Owned tables are read only for orders that did not reach discovery.
        owned_reads = sorted(c[1] for c in self.database.calls if c[0] == "owned_tables")
        self.assertEqual(["OKV001", "WAI001"], owned_reads)

        self.assertEqual(
            {
                "run_directories": [
                    {
                        "order_id": "AAA111",
                        "run_ts": "20261001T000000Z",
                        "kind": "run",
                        "byte_count": self._earlier_bytes(),
                    }
                ],
                "staging_tables": [{"name": LEFTOVER_STAGING, "byte_count": 8192}],
                "totals": {
                    "run_directories": 1,
                    "run_directory_bytes": self._earlier_bytes(),
                    "staging_tables": 1,
                    "staging_table_bytes": 8192,
                },
            },
            built["leftovers"],
        )
        self.assertEqual([], built["collisions"])
        self.assertEqual(0, built["totals"]["collisions"])
        self.assertEqual({"mode": "off", "kind": "not_checked"}, built["database_free_space"])
        # The reads came after the last order and before the finish.
        names = self.database.names()
        self.assertLess(
            max(i for i, n in enumerate(names) if n == "record_order_result"),
            names.index("staging_tables"),
        )
        self.assertLess(names.index("staging_tables"), names.index("finish_run"))

    def test_an_ownership_refusal_is_one_collision_and_one_action(self):
        def refuse(order_id, targets):
            if order_id != "TRC001":
                return None
            return audit.OwnershipRefused(
                decision=audit.OwnershipDecision.OWNED_BY_OTHER_ORDER,
                target_table=targets[0],
                owner_order_id=OTHER_ORDER,
            )

        self.database.ownership_refusal = refuse
        graph = self._graph(_message("TRC001", DOWNLOADABLE_RECEIVED + timedelta(minutes=1)))

        code, stdout, stderr = self.run_cli(graph)

        self.assertEqual(1, code)
        (call,) = [c for c in self.database.calls if c[0] == "preflight_ownership" and c[1] == "TRC001"]
        table = call[2][0]
        built = self.batch_report()
        expected = {
            "target_table": table,
            "order_id": "TRC001",
            "owner_order_id": OTHER_ORDER,
            "reason": "pub_target_owned_by_other_order",
        }
        self.assertEqual([expected], built["collisions"])
        self.assertEqual(1, built["totals"]["collisions"])
        actions = [a for a in built["operator_actions"] if a["action"] == "resolve_target_table_collision"]
        self.assertEqual([{"action": "resolve_target_table_collision", **expected}], actions)
        self.assertEqual("failed", self.row(built, "TRC001")["load_status"])
        # D-25: the refused order's run directory is kept and listed.
        listed = [
            (row["order_id"], row["kind"]) for row in built["leftovers"]["run_directories"]
        ]
        self.assertEqual([("AAA111", "run"), ("TRC001", "run")], listed)

    def test_the_unowned_and_not_a_table_refusals_name_no_owner(self):
        for decision, reason in (
            (audit.OwnershipDecision.UNOWNED_LIVE, "pub_target_unowned"),
        ):
            with self.subTest(reason=reason):
                self.database.ownership_refusal = lambda order_id, targets, d=decision: (
                    audit.OwnershipRefused(decision=d, target_table=targets[0], owner_order_id=None)
                    if order_id == "DWN001"
                    else None
                )
                code, _stdout, _stderr = self.run_cli(self._graph())
                self.assertEqual(1, code)
                (collision,) = self.batch_report()["collisions"]
                self.assertEqual(
                    ("DWN001", "not_applicable", reason),
                    (collision["order_id"], collision["owner_order_id"], collision["reason"]),
                )

    def test_a_failed_report_read_is_db_audit_read_failed_and_exit_1(self):
        for read in ("last_published", "owned_tables", "staging_tables"):
            with self.subTest(read=read):
                self.database = FakeDatabase()
                self.database.published_shas["OKV001"] = {self.okv_sha}
                self.database.read_errors[read] = audit.ConnectionFailed()
                shutil.rmtree(self.root / "reports", ignore_errors=True)
                shutil.rmtree(self.runs / "DWN001", ignore_errors=True)

                code, stdout, stderr = self.run_cli(self._graph())

                self.assertEqual(1, code)
                (failure,) = self.lines(stderr)
                self.assertEqual("db_audit_read_failed", failure["reason"])
                self.assertNotIn("order_id", failure)
                built = self.batch_report()
                for order_id in ("DWN001", "OKV001", "WAI001"):
                    self.assertEqual(
                        "not_yet_known", self.row(built, order_id)["last_published_delivery"]
                    )
                self.assertEqual("not_yet_known", self.row(built, "OKV001")["target_tables"])
                self.assertEqual("not_yet_known", built["leftovers"])
                # This run's own facts are still reported.
                self.assertEqual("published", self.row(built, "DWN001")["load_status"])
                self.assertNotEqual("not_yet_known", self.row(built, "DWN001")["target_tables"])
                self.assertEqual([], built["collisions"])
                self.assertEqual([("finish_run", "completed_with_failures")], self.finish())

    def test_a_malformed_record_is_a_failed_read_not_a_broken_report(self):
        for label, change in (
            ("bad_origin", {"last_published": "origin"}),
            ("bad_table", {"owned": ("Not A Table",)}),
        ):
            with self.subTest(case=label):
                self.database = FakeDatabase()
                self.database.published_shas["OKV001"] = {self.okv_sha}
                if "owned" in change:
                    self.database.owned["OKV001"] = change["owned"]
                else:
                    self.database.last_published_records["OKV001"] = audit.LastPublishedRecord(
                        artifact_sha256=self.okv_sha,
                        message_fingerprint=_fingerprint("graph-id-OKV001"),
                        origin="carrier_pigeon",
                        run_ts=EARLIER_RUN_TS,
                        status="published",
                        published_at=datetime(2026, 10, 1, tzinfo=timezone.utc),
                    )
                shutil.rmtree(self.root / "reports", ignore_errors=True)
                shutil.rmtree(self.runs / "DWN001", ignore_errors=True)

                code, _stdout, stderr = self.run_cli(self._graph())

                self.assertEqual(1, code)
                self.assertEqual(["db_audit_read_failed"], [f["reason"] for f in self.lines(stderr)])
                self.assertEqual("not_yet_known", self.batch_report()["leftovers"])

    def test_the_dry_run_reports_the_audit_fields_too(self):
        code, _stdout, stderr = self.run_cli(self._graph(), "--dry-run")

        self.assertEqual(0, code, stderr)
        built = self.batch_report()
        okv = self.row(built, "OKV001")
        self.assertEqual("20261001T000000Z", okv["last_published_delivery"]["run_ts"])
        self.assertEqual(["okv_layer_a", "okv_layer_b"], okv["target_tables"])
        self.assertEqual(1, built["leftovers"]["totals"]["staging_tables"])


class LastPublishedEntryTest(unittest.TestCase):
    """RPT-01b: the report's view of one audit record; nothing guessed."""

    SHA = "a" * 64

    def _record(self, **changes):
        fields = {
            "artifact_sha256": self.SHA,
            "message_fingerprint": "b" * 16,
            "origin": "operator_zip",
            "run_ts": EARLIER_RUN_TS,
            "status": "recognised",
            "published_at": datetime(2026, 10, 1, tzinfo=timezone.utc),
        }
        fields.update(changes)
        return audit.LastPublishedRecord(**fields)

    def test_no_record_is_none(self):
        self.assertEqual(report.NONE, batch._last_published_entry(None))

    def test_a_full_record_maps_field_for_field(self):
        self.assertEqual(
            report.LastPublishedEntry(
                artifact_sha256=self.SHA,
                message_fingerprint="b" * 16,
                run_ts=EARLIER_RUN_TS,
                published_at=datetime(2026, 10, 1, tzinfo=timezone.utc),
                origin="operator_zip",
            ),
            batch._last_published_entry(self._record()),
        )

    def test_a_record_with_no_time_or_fingerprint_is_not_yet_known(self):
        for change in ({"published_at": None}, {"message_fingerprint": None}):
            with self.subTest(change=change):
                self.assertEqual(
                    report.NOT_YET_KNOWN, batch._last_published_entry(self._record(**change))
                )

    def test_anything_else_is_refused(self):
        with self.assertRaises(ValueError):
            batch._last_published_entry({"artifact_sha256": self.SHA})


class ProductionReportReadsTest(unittest.TestCase):
    """Each new ProductionDatabase read is one read transaction calling its
    audit reader with the loader password and the right arguments."""

    def setUp(self):
        policy = audit.AuditPolicy(
            host="db.invalid",
            port=5432,
            dbname="gis",
            user="loader",
            publish_schema="vicmap",
            connect_timeout_seconds=5,
            statement_timeout_seconds=60,
            lock_timeout_seconds=5,
        )
        staging_policy = mock.Mock(spec=batch.staging.StagingPolicy)
        staging_policy.staging_schema = "vicmap_staging"
        publish_policy = mock.Mock(spec=batch.publish.PublishPolicy)
        self.audit_policy = policy
        with mock.patch.object(batch.staging, "StagingPolicy", mock.Mock), mock.patch.object(
            batch.publish, "PublishPolicy", mock.Mock
        ):
            self.database = batch.ProductionDatabase(
                staging_policy=staging_policy,
                publish_policy=publish_policy,
                audit_policy=policy,
                loader_password=DB_PASSWORD,
                reader_password=READER_PASSWORD,
                fingerprint_hex_chars=16,
            )
        self.cursor = object()
        self.transactions: list = []

        @contextlib.contextmanager
        def read_transaction(policy, password):
            self.transactions.append((policy, password))
            yield self.cursor

        patcher = mock.patch.object(audit, "read_transaction", side_effect=read_transaction)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_last_published(self):
        record = object()
        with mock.patch.object(audit, "read_last_published", return_value=record) as reader:
            self.assertIs(record, self.database.last_published("OKV001"))
        reader.assert_called_once_with(self.cursor, order_id="OKV001")
        self.assertEqual([(self.audit_policy, DB_PASSWORD)], self.transactions)

    def test_owned_tables(self):
        with mock.patch.object(audit, "read_owned_tables", return_value=("t_a",)) as reader:
            self.assertEqual(("t_a",), self.database.owned_tables("OKV001"))
        reader.assert_called_once_with(self.cursor, order_id="OKV001")
        self.assertEqual([(self.audit_policy, DB_PASSWORD)], self.transactions)

    def test_staging_tables(self):
        with mock.patch.object(audit, "read_staging_tables", return_value=(("s", 1),)) as reader:
            self.assertEqual((("s", 1),), self.database.staging_tables())
        reader.assert_called_once_with(self.cursor, staging_schema="vicmap_staging")
        self.assertEqual([(self.audit_policy, DB_PASSWORD)], self.transactions)


class _Terminated(Exception):
    """Raised by the test's own SIGTERM guard: reaching it means the batch
    installed no handler of its own (and the test process survives)."""


def _guard(signum, frame):
    raise _Terminated()


class _TerminatingDatabase(FakeDatabase):
    """Sends SIGTERM to this very process from inside the stage step."""

    def __init__(self):
        super().__init__()
        self.handler_during_stage = None

    def stage(self, discovered):
        super().stage(discovered)
        self.handler_during_stage = signal.getsignal(signal.SIGTERM)
        os.kill(os.getpid(), signal.SIGTERM)
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            time.sleep(0.01)  # the Python-level handler runs here
        raise AssertionError("SIGTERM was never delivered")


class SignalTest(_InputsCase):
    """D-25: a plain ``kill`` records an interrupted run and keeps its files."""

    def setUp(self):
        super().setUp()
        previous = signal.signal(signal.SIGTERM, _guard)
        self.addCleanup(signal.signal, signal.SIGTERM, previous)

    def test_sigterm_during_an_order_records_interrupted_and_keeps_the_files(self):
        self.database = _TerminatingDatabase()
        graph = _FakeGraph([_message("DWN001", DOWNLOADABLE_RECEIVED)])

        with self.assertRaises(SystemExit) as caught:
            self.run_cli(graph)

        self.assertEqual(143, caught.exception.code)
        self.assertIs(batch._raise_terminated, self.database.handler_during_stage)
        self.assertEqual([("finish_run", "interrupted")], self.finish())
        self.assertNotIn("publish", self.database.names())
        self.assertNotIn("record_order_result", self.database.names())
        # The previous handler is back.
        self.assertIs(_guard, signal.getsignal(signal.SIGTERM))
        # The zip and the whole run directory are kept.
        self.assertTrue((self.artifacts / "Order_DWN001.zip").is_file())
        run_directory = self.runs / "DWN001" / "20261118T000000Z"
        kept = {path.name for path in run_directory.iterdir()}
        self.assertTrue(kept > {"manifest.json", "manifest.json.sha256", "db_load_staged_layer.stderr"})
        self.assertEqual(("unlock",), self.database.calls[-1])
        self.assertTrue(self.lock_is_free())
        self.assertFalse((self.root / "reports").exists())

    def test_a_normal_run_and_a_failed_run_restore_the_previous_handler(self):
        for extra in ((), ("--dry-run",), ("--accept-review", "ZZZ999:0123456789abcdef")):
            with self.subTest(extra=extra):
                self.database = FakeDatabase()
                shutil.rmtree(self.root / "reports", ignore_errors=True)
                shutil.rmtree(self.runs, ignore_errors=True)
                shutil.rmtree(self.artifacts, ignore_errors=True)
                self.run_cli(_FakeGraph([_message("DWN001", DOWNLOADABLE_RECEIVED)]), *extra)
                self.assertIs(_guard, signal.getsignal(signal.SIGTERM))

    def test_off_the_main_thread_no_handler_is_installed_and_nothing_fails(self):
        seen: list = []

        def run():
            with batch._sigterm_as_exit():
                seen.append(signal.getsignal(signal.SIGTERM))

        thread = threading.Thread(target=run)
        thread.start()
        thread.join(timeout=30)
        self.assertEqual([_guard], seen)
        self.assertIs(_guard, signal.getsignal(signal.SIGTERM))


if __name__ == "__main__":
    unittest.main()
