"""09-01: the batch orchestrator's skeleton, end to end and offline.

No database, no network, no real mailbox: the Inbox is a fake graph, every
database-touching step is a recording fake, and only discovery runs for
real (over a copy of tests/fixtures/Order_TRACER1.zip). Helpers are local
copies of tests/test_run_baseline.py's (no test module imports another).
"""

from __future__ import annotations

import contextlib
import functools
import hashlib
import io
import json
import re
import select
import shutil
import signal
import subprocess
import sys
import tempfile
import unittest
from collections import deque
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from pathlib import Path
from unittest import mock

import read_mailbox
import run_baseline
from vicmap_acquire import (
    audit,
    batch,
    batch_local,
    batch_plan,
    download,
    publish,
    runlock,
    staging,
)
from vicmap_acquire.config import load_inventory_config
from vicmap_acquire.evidence import ReasonCode
from vicmap_acquire.graph import MessageMetadata
from vicmap_acquire.report import InventoryReportWriteFailed, report_directory_name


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
READY_SUBJECT = "Your DataShare Order {order_id} is ready to download"
RUN_TIME = datetime(2026, 11, 18, 0, 0, tzinfo=timezone.utc)
TRC001_RECEIVED = datetime(2026, 11, 17, 0, 5, tzinfo=timezone.utc)


def _unsigned_url(order_id: str) -> str:
    return (
        "https://s3.ap-southeast-2.amazonaws.com/cl-isd-prd-datashare-s3-delivery/"
        f"test/Order_{order_id}.zip"
    )


def _ready_mime(order_id: str, url: str) -> bytes:
    message = EmailMessage()
    message["From"] = SENDER
    message["To"] = MAILBOX
    message["Subject"] = READY_SUBJECT.format(order_id=order_id)
    message["Authentication-Results"] = AUTH_RESULTS_PASS
    message.set_content(f"Your order is ready.\n\nDownload: {url}\n")
    return message.as_bytes()


def _message(order_id: str, received: datetime):
    graph_id = f"graph-id-{order_id}"
    metadata = MessageMetadata(
        graph_message_id=graph_id,
        received_datetime_utc=received,
        sender=SENDER,
        subject=READY_SUBJECT.format(order_id=order_id),
    )
    return metadata, _ready_mime(order_id, _unsigned_url(order_id))


class _FakeGraph:
    def __init__(self, messages):
        self._metadata = [metadata for metadata, _ in messages]
        self._mime = {metadata.graph_message_id: mime for metadata, mime in messages}
        self.factory_calls = 0
        self.factory_kwargs: list[dict] = []

    def factory(self, **kwargs):
        self.factory_calls += 1
        self.factory_kwargs.append(kwargs)
        return self

    def iter_message_metadata(self, cutoff_utc):
        yield from self._metadata

    def get_message_mime(self, graph_message_id):
        return self._mime[graph_message_id]


def _fingerprint(order_id: str) -> str:
    return hashlib.sha256(f"graph-id-{order_id}".encode("utf-8")).hexdigest()[:16]


class RecordingLedger:
    """Records every ledger call in order; can be told to fail one."""

    def __init__(self, calls: list):
        self.calls = calls
        self.order_results: list[batch.OrderOutcome] = []
        self.finished: list[tuple[str, str, dict]] = []
        self.fail_order_result_for: set[str] = set()
        self.fail_published_for: set[str] = set()

    def begin_run(self, run_id):
        self.calls.append(("begin_run", run_id))

    def record_intake(self, row, acquired):
        self.calls.append(("record_intake", row.order_id))

    def record_published(self, order_id, acquired, discovered):
        self.calls.append(("record_published", order_id))
        if order_id in self.fail_published_for:
            raise audit.RecordFailed()

    def record_recognised(self, row, local, proof):
        self.calls.append(("record_recognised", row.order_id))

    def record_order_result(self, run_id, outcome):
        self.calls.append(("record_order_result", outcome.order_id))
        if outcome.order_id in self.fail_order_result_for:
            raise RuntimeError("ledger down")
        self.order_results.append(outcome)

    def finish_run(self, run_id, result, counts):
        self.calls.append(("finish_run", result))
        self.finished.append((run_id, result, dict(counts)))


class _BatchCase(unittest.TestCase):
    """A temp root R with the shipped vicmap.toml and a recording runtime."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.config_path = self.root / "vicmap.toml"
        shutil.copyfile(SHIPPED_CONFIG, self.config_path)
        self.artifacts = self.root / "artifacts"
        self.calls: list = []
        self.ledger = RecordingLedger(self.calls)
        self.acquire_failures: dict[str, BaseException] = {}
        self.stage_failures: dict[str, BaseException] = {}
        self.published_answer = lambda order_id, sha: False
        self.recognition_answer = lambda order_id, local: None
        self.cleanup_error: BaseException | None = None
        self.lock_error: BaseException | None = None
        self.discover_calls: list = []
        self.clock = lambda: RUN_TIME

    # -- the injected steps -------------------------------------------

    def _locks(self):
        self.calls.append(("locks",))
        if self.lock_error is not None:
            raise self.lock_error
        return contextlib.nullcontext()

    def _acquire(self, row, local, decision):
        self.calls.append(("acquire", row.order_id))
        if row.order_id in self.acquire_failures:
            raise self.acquire_failures[row.order_id]
        self.artifacts.mkdir(exist_ok=True)
        path = self.artifacts / f"Order_{row.order_id}.zip"
        shutil.copyfile(FIXTURE, path)
        data = path.read_bytes()
        sha256 = hashlib.sha256(data).hexdigest()
        message_fingerprint = _fingerprint(row.order_id)
        download.write_provenance_sidecar(
            path,
            order_id=row.order_id,
            message_fingerprint=message_fingerprint,
            sha256=sha256,
            byte_count=len(data),
        )
        return batch_plan.AcquiredZip(
            path,
            sha256,
            len(data),
            message_fingerprint,
            source="email_download",
            link_age_seconds=86100,
            download_result="downloaded",
        )

    def _stage(self, discovered):
        order_id = discovered.manifest.order_id
        self.calls.append(("stage", order_id, discovered.run_directory))
        if order_id in self.stage_failures:
            raise self.stage_failures[order_id]

    def _publish(self, order_id, acquired, discovered):
        self.calls.append(("publish", order_id, discovered.run_directory))

    def _cleanup(self, discovered):
        self.calls.append(("cleanup", discovered.manifest.order_id))
        if self.cleanup_error is not None:
            raise self.cleanup_error
        return 0

    def runtime_factory(self, config_path, environ, *, graph_factory, clock):
        inventory_config = load_inventory_config(config_path)
        run_config = read_mailbox.load_discovery_config(config_path)
        real_discover = batch.make_discover_step(
            run_config, clock=clock, event_sink=batch.render_event
        )

        def discover(order_id, acquired):
            discovered = real_discover(order_id, acquired)
            self.discover_calls.append((order_id, discovered))
            self.calls.append(("discover", order_id))
            return discovered

        def scan():
            self.calls.append(("scan",))
            return run_baseline.scan_inventory(
                inventory_config, environ, graph_factory=graph_factory, clock=clock
            )

        return batch.BatchRuntime(
            scan=scan,
            fingerprint_hex_chars=inventory_config.fingerprint_hex_chars,
            report_root=inventory_config.report_root,
            locks=self._locks,
            preflight=lambda dry_run: self.calls.append(("preflight", dry_run)),
            check_alive=lambda: self.calls.append(("check_alive",)),
            ledger=self.ledger,
            local_zip=lambda order_id: batch.read_local_zip(
                run_config.artifacts_dir,
                order_id,
                fingerprint_hex_chars=run_config.fingerprint_hex_chars,
            ),
            published=lambda order_id, sha: (
                self.calls.append(("published", order_id))
                or self.published_answer(order_id, sha)
            ),
            recognition=lambda order_id, local: (
                self.calls.append(("recognition", order_id))
                or self.recognition_answer(order_id, local)
            ),
            acquire=self._acquire,
            ensure_unpack_space=lambda acquired: self.calls.append(("ensure_unpack_space",)),
            discover=discover,
            preflight_ownership=lambda order_id, discovered: self.calls.append(
                ("preflight_ownership", order_id)
            ),
            stage=self._stage,
            publish=self._publish,
            verify_recognised=lambda proof: self.calls.append(("verify_recognised", proof.run_ts)),
            cleanup=self._cleanup,
        )

    # -- running ------------------------------------------------------

    def _run(self, graph, *extra):
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = run_baseline.main(
                ["--config", str(self.config_path), *extra],
                graph_factory=graph.factory,
                clock=self.clock,
                environ={},
                batch_runtime_factory=self.runtime_factory,
            )
        return code, stdout.getvalue(), stderr.getvalue()

    @staticmethod
    def _lines(text):
        return [json.loads(line) for line in text.splitlines() if line.strip()]

    def _report_dir(self):
        return self.root / "reports" / report_directory_name(RUN_TIME)

    def _batch_report(self):
        return json.loads((self._report_dir() / "batch.json").read_text("utf-8"))

    def _step_names(self):
        return [call[0] for call in self.calls]


class BatchTracerTest(_BatchCase):
    """The tracer: one command, scan to batch.json, through real discovery."""

    def test_one_downloadable_order_runs_end_to_end(self):
        graph = _FakeGraph([_message("TRC001", TRC001_RECEIVED)])

        code, stdout, stderr = self._run(graph)

        self.assertEqual(0, code, stderr)
        self.assertEqual("", stderr)
        events = self._lines(stdout)
        names = [event["event"] for event in events]
        self.assertIn("manifest_completed", names)
        recorded = [event for event in events if event["event"] == "batch_order_recorded"]
        self.assertEqual(
            [
                {
                    "event": "batch_order_recorded",
                    "order_id": "TRC001",
                    "planned_action": "download",
                    "status": "published",
                }
            ],
            recorded,
        )
        self.assertEqual("batch_run_finished", names[-1])
        self.assertEqual(1, names.count("batch_run_finished"))
        finished = events[-1]
        self.assertEqual("completed", finished["result"])
        self.assertEqual(1, finished["order_count"])
        self.assertEqual(1, finished["published_count"])
        self.assertEqual(0, finished["failed_count"])
        self.assertEqual(report_directory_name(RUN_TIME), finished["report_directory"])

        # Acquire put a byte copy and an email sidecar in R/artifacts.
        zip_path = self.artifacts / "Order_TRC001.zip"
        self.assertEqual(FIXTURE.read_bytes(), zip_path.read_bytes())
        provenance = download.read_provenance_sidecar(zip_path, order_id="TRC001")
        self.assertEqual("email_download", provenance.source)

        # The REAL run_discovery wrote the manifest; stage then publish got
        # that run directory, once each.
        self.assertEqual(1, len(self.discover_calls))
        _order_id, discovered = self.discover_calls[0]
        run_directory = self.root / "runs" / "TRC001" / "20261118T000000Z"
        self.assertEqual(run_directory, discovered.run_directory)
        self.assertTrue((run_directory / "manifest.json").is_file())
        stage_calls = [call for call in self.calls if call[0] == "stage"]
        publish_calls = [call for call in self.calls if call[0] == "publish"]
        self.assertEqual([("stage", "TRC001", run_directory)], stage_calls)
        self.assertEqual([("publish", "TRC001", run_directory)], publish_calls)

        # The ledger call points, in order (RPT-01b, OPS-01).
        ledger_calls = [
            call[0]
            for call in self.calls
            if call[0]
            in {
                "begin_run",
                "record_intake",
                "record_published",
                "record_recognised",
                "record_order_result",
                "finish_run",
            }
        ]
        self.assertEqual(
            [
                "begin_run",
                "record_intake",
                "record_published",
                "record_order_result",
                "finish_run",
            ],
            ledger_calls,
        )
        self.assertEqual(("finish_run", "completed"), self.calls[-1])
        self.assertEqual(
            [(report_directory_name(RUN_TIME), "completed",
              {"order_count": 1, "published_count": 1, "failed_count": 0})],
            self.ledger.finished,
        )
        # The whole step order, locks first and the scan inside them.
        self.assertEqual(
            [
                "locks",
                "preflight",
                "begin_run",
                "scan",
                "check_alive",
                "acquire",
                "record_intake",
                "ensure_unpack_space",
                "discover",
                "preflight_ownership",
                "check_alive",
                "stage",
                "check_alive",
                "publish",
                "record_published",
                "cleanup",
                "record_order_result",
                "finish_run",
            ],
            self._step_names(),
        )
        outcome = self.ledger.order_results[0]
        self.assertEqual(provenance.sha256, outcome.artifact_sha256)
        self.assertEqual("20261118T000000Z", outcome.run_ts)
        self.assertEqual(86100, outcome.link_age_seconds)

        # D-157 report shape: inventory.json and batch.json in reports/<run_id>.
        report_dir = self._report_dir()
        self.assertEqual(
            ["batch.json", "inventory.json"], sorted(p.name for p in report_dir.iterdir())
        )
        report = self._batch_report()
        self.assertEqual("batch", report["report"])
        self.assertEqual("batch", report["mode"])
        self.assertEqual(report_directory_name(RUN_TIME), report["run_id"])
        (row,) = report["orders"]
        manifest = json.loads((run_directory / "manifest.json").read_text("utf-8"))
        manifest_tables = sorted(layer["target_table"] for layer in manifest["layers"])
        self.assertEqual("TRC001", row["order_id"])
        self.assertEqual("download", row["planned_action"])
        self.assertEqual("published", row["load_status"])
        self.assertEqual(manifest_tables, row["target_tables"])
        self.assertEqual(len(manifest_tables), row["layers"])
        self.assertEqual("not_yet_known", row["last_published_delivery"])
        self.assertEqual(1, report["totals"]["published"])

    def test_a_failing_order_is_recorded_and_the_next_order_still_runs(self):
        graph = _FakeGraph(
            [
                _message("TRC001", TRC001_RECEIVED),
                # Received earlier, so its link expires sooner: first (D-158).
                _message("AAA111", TRC001_RECEIVED - timedelta(days=1)),
            ]
        )
        self.acquire_failures["AAA111"] = batch_plan.StepFailure(
            ReasonCode.DOWNLOAD_EXPIRED_OR_MISSING
        )

        code, stdout, stderr = self._run(graph)

        self.assertEqual(1, code)
        failures = self._lines(stderr)
        self.assertEqual(1, len(failures), stderr)
        self.assertEqual("download_expired_or_missing", failures[0]["reason"])
        self.assertEqual("AAA111", failures[0]["order_id"])
        acquires = [call[1] for call in self.calls if call[0] == "acquire"]
        self.assertEqual(["AAA111", "TRC001"], acquires)
        events = self._lines(stdout)
        recorded = {
            event["order_id"]: event["status"]
            for event in events
            if event["event"] == "batch_order_recorded"
        }
        self.assertEqual({"AAA111": "failed", "TRC001": "published"}, recorded)
        finished = events[-1]
        self.assertEqual("batch_run_finished", finished["event"])
        self.assertEqual("completed_with_failures", finished["result"])
        self.assertEqual(1, finished["failed_count"])
        self.assertEqual(1, finished["published_count"])
        self.assertEqual(
            ["AAA111", "TRC001"],
            [outcome.order_id for outcome in self.ledger.order_results],
        )
        failed = self.ledger.order_results[0]
        self.assertIsNone(failed.artifact_sha256)  # never reached record_intake
        self.assertEqual(("finish_run", "completed_with_failures"), self.calls[-1])
        statuses = {row["order_id"]: row["load_status"] for row in self._batch_report()["orders"]}
        self.assertEqual({"AAA111": "failed", "TRC001": "published"}, statuses)

    def test_outputs_carry_no_graph_id_url_or_path(self):
        graph = _FakeGraph(
            [
                _message("TRC001", TRC001_RECEIVED),
                _message("AAA111", TRC001_RECEIVED - timedelta(days=1)),
            ]
        )
        self.acquire_failures["AAA111"] = batch_plan.StepFailure(
            ReasonCode.DOWNLOAD_EXPIRED_OR_MISSING
        )

        _code, stdout, stderr = self._run(graph)

        batch_json = (self._report_dir() / "batch.json").read_text("utf-8")
        for text in (stdout, stderr, batch_json):
            for forbidden in (
                "graph-id-",
                "https://",
                "amazonaws",
                "Order_TRC001.zip",
                "/runs/",
                "/artifacts/",
                str(self.root),
            ):
                with self.subTest(forbidden=forbidden):
                    self.assertNotIn(forbidden, text)



class BatchSkeletonTest(_BatchCase):
    """Dry run, --order, recognise, read failures, interrupts and edges
    (D-157, D-159, D-162, D-164, D-177)."""

    def _place_zip(self, order_id: str, *, fingerprint: str | None = None) -> str:
        """A zip and email sidecar already on disk; returns its sha256."""

        self.artifacts.mkdir(exist_ok=True)
        path = self.artifacts / f"Order_{order_id}.zip"
        shutil.copyfile(FIXTURE, path)
        data = path.read_bytes()
        sha256 = hashlib.sha256(data).hexdigest()
        download.write_provenance_sidecar(
            path,
            order_id=order_id,
            message_fingerprint=fingerprint or _fingerprint(order_id),
            sha256=sha256,
            byte_count=len(data),
        )
        return sha256

    def _no_steps_after_scan(self):
        return {
            "acquire",
            "record_intake",
            "ensure_unpack_space",
            "discover",
            "preflight_ownership",
            "stage",
            "publish",
            "record_published",
            "record_recognised",
            "verify_recognised",
            "cleanup",
        }

    # -- dry run (D-157, D-177) -----------------------------------------

    def test_dry_run_reports_the_plan_and_touches_nothing(self):
        self._place_zip("TRC001")  # matching delivery: published and recognition are read
        graph = _FakeGraph(
            [
                _message("TRC001", TRC001_RECEIVED),
                _message("AAA111", TRC001_RECEIVED - timedelta(days=1)),
                _message("EXP001", datetime(2026, 8, 19, 0, 5, tzinfo=timezone.utc)),
            ]
        )
        artifacts_before = sorted(p.name for p in self.artifacts.iterdir())

        code, stdout, stderr = self._run(graph, "--dry-run")

        self.assertEqual(0, code, stderr)
        self.assertEqual("", stderr)
        events = self._lines(stdout)
        self.assertEqual(
            [
                {"event": "batch_order_planned", "order_id": "AAA111", "planned_action": "download"},
                {
                    "event": "batch_order_planned",
                    "order_id": "TRC001",
                    "planned_action": "use_zip_on_disk",
                },
                {
                    "event": "batch_order_planned",
                    "order_id": "EXP001",
                    "planned_action": "wait_for_zip",
                    "reason": "awaiting_operator_zip",
                },
            ],
            events[:-1],
        )
        self.assertEqual(
            {
                "event": "batch_plan_written",
                "report_directory": report_directory_name(RUN_TIME),
                "report_file": "batch.json",
                "order_count": 3,
                "actionable_count": 2,
            },
            events[-1],
        )
        self.assertEqual(
            ["batch.json", "inventory.json"],
            sorted(p.name for p in self._report_dir().iterdir()),
        )
        report = self._batch_report()
        self.assertEqual("dry_run", report["mode"])
        self.assertEqual(
            {"AAA111": "not_run", "EXP001": "not_run", "TRC001": "not_run"},
            {row["order_id"]: row["load_status"] for row in report["orders"]},
        )
        names = set(self._step_names())
        self.assertLessEqual({"locks", "preflight", "scan", "published", "recognition"}, names)
        self.assertEqual(("preflight", True), [c for c in self.calls if c[0] == "preflight"][0])
        for forbidden in self._no_steps_after_scan() | {
            "begin_run",
            "record_order_result",
            "finish_run",
            "check_alive",
        }:
            with self.subTest(step=forbidden):
                self.assertNotIn(forbidden, names)
        self.assertEqual(artifacts_before, sorted(p.name for p in self.artifacts.iterdir()))
        self.assertFalse((self.root / "runs").exists())

    def test_a_dry_run_read_failure_exits_1_with_no_report(self):
        self._place_zip("TRC001")

        def failing(order_id, sha):
            raise batch_plan.StepFailure(ReasonCode.DB_AUDIT_READ_FAILED)

        self.published_answer = failing
        graph = _FakeGraph([_message("TRC001", TRC001_RECEIVED)])

        code, stdout, stderr = self._run(graph, "--dry-run")

        self.assertEqual(1, code)
        self.assertEqual("", stdout)
        (failure,) = self._lines(stderr)
        self.assertEqual("db_audit_read_failed", failure["reason"])
        self.assertEqual("TRC001", failure["order_id"])
        self.assertFalse((self.root / "reports").exists())

    # -- --order (D-157) --------------------------------------------------

    def test_order_filter_processes_and_records_only_the_named_order(self):
        graph = _FakeGraph(
            [
                _message("TRC001", TRC001_RECEIVED),
                _message("AAA111", TRC001_RECEIVED - timedelta(days=1)),
            ]
        )

        code, stdout, stderr = self._run(graph, "--order", "TRC001")

        self.assertEqual(0, code, stderr)
        self.assertEqual(["TRC001"], [c[1] for c in self.calls if c[0] == "acquire"])
        self.assertEqual(["TRC001"], [o.order_id for o in self.ledger.order_results])
        statuses = {row["order_id"]: row["load_status"] for row in self._batch_report()["orders"]}
        self.assertEqual({"AAA111": "not_selected", "TRC001": "published"}, statuses)
        finished = self._lines(stdout)[-1]
        self.assertEqual(1, finished["order_count"])

    def test_an_order_not_in_the_inbox_stops_the_run_before_any_step(self):
        graph = _FakeGraph([_message("TRC001", TRC001_RECEIVED)])

        code, stdout, stderr = self._run(graph, "--order", "ZZZ999")

        self.assertEqual(1, code)
        self.assertEqual("", stdout)
        (failure,) = self._lines(stderr)
        self.assertEqual("batch_order_not_in_inbox", failure["reason"])
        self.assertEqual("configuration", failure["stage"])
        self.assertFalse((self.root / "reports").exists())
        names = set(self._step_names())
        self.assertFalse(names & (self._no_steps_after_scan() | {"record_order_result"}))
        self.assertEqual(("finish_run", "run_failed"), self.calls[-1])

    # -- recognise and skip (D-159, D-160) -------------------------------

    def test_a_recognisable_order_is_recognised_without_a_load(self):
        self._place_zip("TRC001")
        proof = batch_plan.RecognitionProof("20261108T225016Z", "c" * 64, ("vmadd_address",))
        self.recognition_answer = lambda order_id, local: proof
        graph = _FakeGraph([_message("TRC001", TRC001_RECEIVED)])

        code, stdout, stderr = self._run(graph)

        self.assertEqual(0, code, stderr)
        names = self._step_names()
        self.assertLess(names.index("verify_recognised"), names.index("record_recognised"))
        for step in ("acquire", "discover", "stage", "publish", "cleanup"):
            self.assertNotIn(step, names)
        (outcome,) = self.ledger.order_results
        self.assertEqual("recognised", outcome.status.value)
        self.assertEqual("published_by_earlier_run", outcome.reason.value)
        self.assertEqual("20261108T225016Z", outcome.run_ts)
        self.assertIsNotNone(outcome.artifact_sha256)
        (row,) = self._batch_report()["orders"]
        self.assertEqual("recognise_published", row["planned_action"])
        self.assertEqual("recognised", row["load_status"])
        self.assertEqual(["vmadd_address"], row["target_tables"])

    def test_an_already_published_order_is_skipped_with_no_step(self):
        sha = self._place_zip("TRC001")
        self.published_answer = lambda order_id, digest: digest == sha
        graph = _FakeGraph([_message("TRC001", TRC001_RECEIVED)])

        code, stdout, stderr = self._run(graph)

        self.assertEqual(0, code, stderr)
        names = set(self._step_names())
        self.assertFalse(names & (self._no_steps_after_scan() | {"recognition"}))
        (outcome,) = self.ledger.order_results
        self.assertEqual("skipped_published", outcome.status.value)
        self.assertEqual(sha, outcome.artifact_sha256)

    def test_a_published_read_failure_fails_only_that_order(self):
        self._place_zip("AAA111")

        def failing(order_id, sha):
            raise batch_plan.StepFailure(ReasonCode.DB_AUDIT_READ_FAILED)

        self.published_answer = failing
        graph = _FakeGraph(
            [
                _message("TRC001", TRC001_RECEIVED),
                _message("AAA111", TRC001_RECEIVED - timedelta(days=1)),
            ]
        )

        code, stdout, stderr = self._run(graph)

        self.assertEqual(1, code)
        (failure,) = self._lines(stderr)
        self.assertEqual(("db_audit_read_failed", "AAA111"), (failure["reason"], failure["order_id"]))
        statuses = {o.order_id: o.status.value for o in self.ledger.order_results}
        self.assertEqual({"AAA111": "failed", "TRC001": "published"}, statuses)
        self.assertEqual(["TRC001"], [c[1] for c in self.calls if c[0] == "acquire"])

    # -- run-level failures and interrupts -------------------------------

    def test_a_held_lock_exits_1_before_the_scan(self):
        self.lock_error = batch_plan.RunFailure(ReasonCode.BATCH_LOCK_HELD)
        graph = _FakeGraph([_message("TRC001", TRC001_RECEIVED)])

        code, stdout, stderr = self._run(graph)

        self.assertEqual(1, code)
        self.assertEqual("", stdout)
        (failure,) = self._lines(stderr)
        self.assertEqual(
            {
                "event": "failure",
                "stage": "batch",
                "reason": "batch_lock_held",
                "hint": "wait_for_the_running_batch_to_finish_then_rerun",
            },
            failure,
        )
        self.assertEqual(["locks"], self._step_names())
        self.assertEqual(0, graph.factory_calls)
        self.assertFalse((self.root / "reports").exists())

    def test_a_lost_lock_stops_the_loop_and_records_run_failed(self):
        graph = _FakeGraph(
            [
                _message("TRC001", TRC001_RECEIVED),
                _message("AAA111", TRC001_RECEIVED - timedelta(days=1)),
            ]
        )
        # AAA111's boundary, pre-stage and pre-publish checks pass (CR-01).
        alive = iter([None, None, None])

        def check_alive():
            self.calls.append(("check_alive",))
            if next(alive, "lost") == "lost":
                raise batch_plan.RunFailure(ReasonCode.BATCH_LOCK_LOST)

        factory = self.runtime_factory

        def runtime_factory(*args, **kwargs):
            import dataclasses

            return dataclasses.replace(factory(*args, **kwargs), check_alive=check_alive)

        self.runtime_factory = runtime_factory
        code, stdout, stderr = self._run(graph)

        self.assertEqual(1, code)
        (failure,) = self._lines(stderr)
        self.assertEqual("batch_lock_lost", failure["reason"])
        self.assertEqual(["AAA111"], [c[1] for c in self.calls if c[0] == "acquire"])
        self.assertEqual(["AAA111"], [o.order_id for o in self.ledger.order_results])
        self.assertEqual(("finish_run", "run_failed"), self.calls[-1])
        # Review WR-01: the stopped run still writes its report; the order
        # the lost lock stopped is not_processed with that reason.
        self.assertNotIn("batch_run_finished", stdout)
        report = self._batch_report()
        self.assertEqual("batch", report["mode"])
        self.assertEqual(
            {
                "AAA111": ("published", "not_applicable"),
                "TRC001": ("not_processed", "batch_lock_lost"),
            },
            {row["order_id"]: (row["load_status"], row["reason"]) for row in report["orders"]},
        )
        self.assertEqual(1, report["totals"]["published"])
        self.assertEqual(1, report["totals"]["not_processed"])

    def test_an_interrupt_records_interrupted_and_propagates(self):
        self.stage_failures["TRC001"] = KeyboardInterrupt()
        graph = _FakeGraph([_message("TRC001", TRC001_RECEIVED)])

        with self.assertRaises(KeyboardInterrupt):
            self._run(graph)

        self.assertEqual(("finish_run", "interrupted"), self.calls[-1])
        self.assertNotIn("record_order_result", self._step_names())
        # D-25: the zip and the run directory are kept.
        self.assertTrue((self.artifacts / "Order_TRC001.zip").is_file())
        self.assertTrue((self.root / "runs" / "TRC001" / "20261118T000000Z").is_dir())

    def test_a_failed_outcome_write_after_publish_keeps_the_order_published(self):
        # Review WR-04: the publish committed, so the data is live; the
        # order is published with the audit reason, still cleaned, and the
        # run exits 1 because its outcome row is missing.
        self.ledger.fail_published_for = {"TRC001"}
        self.cleanup_error = OSError("busy")
        graph = _FakeGraph([_message("TRC001", TRC001_RECEIVED)])

        code, stdout, stderr = self._run(graph)

        self.assertEqual(1, code)
        self.assertEqual(
            [("db_audit_record_failed", "TRC001"), ("batch_cleanup_failed", "TRC001")],
            [(line["reason"], line["order_id"]) for line in self._lines(stderr)],
        )
        (outcome,) = self.ledger.order_results
        self.assertEqual(
            ("published", "db_audit_record_failed"),
            (outcome.status.value, outcome.reason.value),
        )
        self.assertIn(("cleanup", "TRC001"), self.calls)
        self.assertEqual("completed_with_failures", self._lines(stdout)[-1]["result"])
        self.assertEqual(("finish_run", "completed_with_failures"), self.calls[-1])

    def test_a_cleanup_failure_after_publish_keeps_the_order_published(self):
        self.cleanup_error = OSError("busy")
        graph = _FakeGraph([_message("TRC001", TRC001_RECEIVED)])

        code, stdout, stderr = self._run(graph)

        self.assertEqual(0, code)
        (failure,) = self._lines(stderr)
        self.assertEqual(
            ("batch_cleanup_failed", "TRC001"), (failure["reason"], failure["order_id"])
        )
        (outcome,) = self.ledger.order_results
        self.assertEqual("published", outcome.status.value)
        self.assertEqual("batch_cleanup_failed", outcome.reason.value)
        finished = self._lines(stdout)[-1]
        self.assertEqual(("completed", 1, 0), (finished["result"], finished["published_count"], finished["failed_count"]))

    def test_a_coded_library_failure_maps_to_its_reason_with_its_table(self):
        class OwnedElsewhere(RuntimeError):
            code = "pub_target_owned_by_other_order"
            target_table = "vmadd_address"
            owner_order_id = "BBB222"

        self.stage_failures["TRC001"] = OwnedElsewhere()
        graph = _FakeGraph([_message("TRC001", TRC001_RECEIVED)])

        code, stdout, stderr = self._run(graph)

        self.assertEqual(1, code)
        (failure,) = self._lines(stderr)
        self.assertEqual(
            {
                "event": "failure",
                "stage": "db_publish",
                "reason": "pub_target_owned_by_other_order",
                "hint": "resolve_target_table_ownership_before_publishing",
                "order_id": "TRC001",
                "target_table": "vmadd_address",
                "owner_order_id": "BBB222",
            },
            failure,
        )
        (outcome,) = self.ledger.order_results
        self.assertEqual(("vmadd_address", "BBB222"), (outcome.target_table, outcome.owner_order_id))
        self.assertIsNotNone(outcome.artifact_sha256)  # record_intake had returned

    def test_a_ledger_failure_on_the_order_result_forces_exit_1(self):
        self.ledger.fail_order_result_for = {"TRC001"}
        graph = _FakeGraph([_message("TRC001", TRC001_RECEIVED)])

        code, stdout, stderr = self._run(graph)

        self.assertEqual(1, code)
        (failure,) = self._lines(stderr)
        self.assertEqual(("db_audit_record_failed", "TRC001"), (failure["reason"], failure["order_id"]))
        self.assertEqual("completed_with_failures", self._lines(stdout)[-1]["result"])

    def test_a_real_discovery_failure_renders_exactly_one_failure_line(self):
        # The acquired "zip" is not an archive; its sidecar hash matches, so
        # the REAL run_discovery fails at extraction. Its own failure line is
        # not forwarded: the order renders one line, with its order ID.
        def bad_acquire(row, local, decision):
            self.calls.append(("acquire", row.order_id))
            self.artifacts.mkdir(exist_ok=True)
            path = self.artifacts / f"Order_{row.order_id}.zip"
            path.write_bytes(b"not a zip archive")
            data = path.read_bytes()
            sha256 = hashlib.sha256(data).hexdigest()
            download.write_provenance_sidecar(
                path,
                order_id=row.order_id,
                message_fingerprint=_fingerprint(row.order_id),
                sha256=sha256,
                byte_count=len(data),
            )
            return batch_plan.AcquiredZip(
                path, sha256, len(data), _fingerprint(row.order_id), "email_download"
            )

        self._acquire = bad_acquire
        graph = _FakeGraph([_message("TRC001", TRC001_RECEIVED)])

        code, stdout, stderr = self._run(graph)

        self.assertEqual(1, code)
        (failure,) = self._lines(stderr)
        self.assertEqual("TRC001", failure["order_id"])
        self.assertIn(failure["stage"], {"extraction", "artifact_verify"})
        (outcome,) = self.ledger.order_results
        self.assertEqual(("failed", failure["reason"]), (outcome.status.value, outcome.reason.value))
        self.assertNotIn("stage", [c[0] for c in self.calls])

    # -- edges ------------------------------------------------------------

    def test_an_empty_inbox_writes_an_empty_report_and_exits_0(self):
        graph = _FakeGraph([])

        code, stdout, stderr = self._run(graph)

        self.assertEqual(0, code, stderr)
        self.assertEqual("", stderr)
        report = self._batch_report()
        self.assertEqual([], report["orders"])
        self.assertEqual(0, report["totals"]["orders"])
        self.assertEqual(
            {
                "event": "batch_run_finished",
                "report_directory": report_directory_name(RUN_TIME),
                "report_file": "batch.json",
                "result": "completed",
                "order_count": 0,
                "published_count": 0,
                "recognised_count": 0,
                "skipped_published_count": 0,
                "failed_count": 0,
                "skipped_disk_space_count": 0,
                "waiting_for_zip_count": 0,
                "held_for_review_count": 0,
                "not_processed_count": 0,
            },
            self._lines(stdout)[-1],
        )
        self.assertEqual(
            ["begin_run", "finish_run"],
            [c[0] for c in self.calls if c[0] in {"begin_run", "finish_run"}],
        )
        self.assertEqual(("finish_run", "completed"), self.calls[-1])

    def test_orders_in_the_same_clock_second_get_increasing_run_timestamps(self):
        # Equal expiry (same received time): processed in order-ID order.
        graph = _FakeGraph(
            [
                _message("TRC001", TRC001_RECEIVED),
                _message("AAA111", TRC001_RECEIVED),
            ]
        )

        code, stdout, stderr = self._run(graph)

        self.assertEqual(0, code, stderr)
        self.assertEqual(["AAA111", "TRC001"], [c[1] for c in self.calls if c[0] == "acquire"])
        stamps = [discovered.run_timestamp for _, discovered in self.discover_calls]
        self.assertEqual(["20261118T000000Z", "20261118T000001Z"], stamps)
        self.assertTrue((self.root / "runs" / "AAA111" / "20261118T000000Z").is_dir())
        self.assertTrue((self.root / "runs" / "TRC001" / "20261118T000001Z").is_dir())

    def test_the_run_timestamp_never_goes_backwards(self):
        run_config = read_mailbox.load_discovery_config(self.config_path)
        readings = iter(
            [
                RUN_TIME + timedelta(seconds=5),
                RUN_TIME,  # the clock stepped back
                RUN_TIME + timedelta(seconds=6, microseconds=500),
            ]
        )
        seen = []

        def fake_discovery(config, *, event_sink):
            seen.append(config.run_timestamp)
            raise batch_plan.StepFailure(ReasonCode.INTERNAL_FAILURE)

        step = batch.make_discover_step(
            run_config, clock=lambda: next(readings), event_sink=lambda event: None
        )
        acquired = batch_plan.AcquiredZip(FIXTURE, "a" * 64, 1, "0" * 16, "email_download")
        from unittest import mock

        with mock.patch.object(batch.discover_order, "run_discovery", fake_discovery):
            for _ in range(3):
                with self.assertRaises(batch_plan.StepFailure):
                    step("TRC001", acquired)
        self.assertEqual(
            ["20261118T000005Z", "20261118T000006Z", "20261118T000007Z"], seen
        )

    def test_read_local_zip_states(self):
        self.artifacts.mkdir()
        n = 16
        self.assertEqual(
            batch_plan.LocalZipState.NONE,
            batch.read_local_zip(self.artifacts, "TRC001", fingerprint_hex_chars=n).state,
        )
        (self.artifacts / "Order_TRC001.zip").write_bytes(b"zip")
        self.assertEqual(
            batch_plan.LocalZipState.BAD,
            batch.read_local_zip(self.artifacts, "TRC001", fingerprint_hex_chars=n).state,
        )
        sha = self._place_zip("AAA111")
        local = batch.read_local_zip(self.artifacts, "AAA111", fingerprint_hex_chars=n)
        self.assertEqual(
            (batch_plan.LocalZipState.OK, sha, _fingerprint("AAA111"), "email_download"),
            (local.state, local.sha256, local.message_fingerprint, local.source),
        )
        # A fingerprint of another configured length can never match: BAD.
        self.assertEqual(
            batch_plan.LocalZipState.BAD,
            batch.read_local_zip(self.artifacts, "AAA111", fingerprint_hex_chars=8).state,
        )
        # Only a sidecar: BAD. A symlinked zip: BAD.
        (self.artifacts / "Order_AAA111.zip").unlink()
        self.assertEqual(
            batch_plan.LocalZipState.BAD,
            batch.read_local_zip(self.artifacts, "AAA111", fingerprint_hex_chars=n).state,
        )
        (self.artifacts / "Order_AAA111.zip").symlink_to(FIXTURE)
        self.assertEqual(
            batch_plan.LocalZipState.BAD,
            batch.read_local_zip(self.artifacts, "AAA111", fingerprint_hex_chars=n).state,
        )



# ======================================================================
# 09-08: the production runtime, offline. The filesystem steps (file lock,
# download into a temp artifacts/, discovery, cleanup) run for real; every
# database call goes to FakeDatabase, the BatchDatabase facade's fake.
# ======================================================================

DB_PASSWORD = "loader-secret-canary"
READER_PASSWORD = "reader-secret-canary"
PRODUCTION_ENVIRON = {
    "VICMAP_DB_PASSWORD": DB_PASSWORD,
    "VICMAP_READER_PASSWORD": READER_PASSWORD,
}
FACADE_STEPS = (
    "lock",
    "preflight",
    "begin_run",
    "record_intake",
    "record_recognised",
    "preflight_ownership",
    "stage",
    "publish",
    "verify_reader",
    "record_published",
    "record_order_result",
    "finish_run",
)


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
    """tests/test_batch_download.py's fake session, cut down: one response."""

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
    """The BatchDatabase facade with no database: records every call with its
    arguments, in order, in the same list its ledger records into."""

    def __init__(self):
        self.calls: list = []
        self.ledger = RecordingLedger(self.calls)
        self.lock_error: BaseException | None = None
        self.alive_checks_before_loss: int | None = None
        self.alive_checks = 0
        self.preflight_error: BaseException | None = None
        self.published_shas: dict[str, set[str]] = {}
        self.classification = None
        self.owner_of: dict[str, str] = {}
        self.ownership_refusal = None
        self.stage_errors: dict[str, BaseException] = {}
        self.publish_errors: dict[str, object] = {}
        self.verify_error: BaseException | None = None

    def names(self):
        return [call[0] for call in self.calls]

    def facade_steps(self):
        return [call[0] for call in self.calls if call[0] in FACADE_STEPS]

    @contextlib.contextmanager
    def lock(self):
        self.calls.append(("lock",))
        if self.lock_error is not None:
            raise self.lock_error
        try:
            yield self
        finally:
            self.calls.append(("unlock",))

    def check_alive(self):
        self.calls.append(("check_alive",))
        self.alive_checks += 1
        if (
            self.alive_checks_before_loss is not None
            and self.alive_checks > self.alive_checks_before_loss
        ):
            raise audit.BatchLockLost()

    def preflight(self, dry_run):
        self.calls.append(("preflight", dry_run))
        if self.preflight_error is not None:
            raise self.preflight_error

    def published(self, order_id, sha256):
        self.calls.append(("published", order_id, sha256))
        return sha256 in self.published_shas.get(order_id, set())

    def classify(self, run_ts, manifest_digest, target_tables):
        self.calls.append(("classify", run_ts, manifest_digest, target_tables))
        if self.classification is None:
            raise publish.PublicationAmbiguous()
        return self.classification

    def owners(self, target_tables):
        self.calls.append(("owners", target_tables))
        return {table: self.owner_of.get(table) for table in target_tables}

    def preflight_ownership(self, order_id, target_tables):
        self.calls.append(("preflight_ownership", order_id, target_tables))
        if self.ownership_refusal is not None:
            error = self.ownership_refusal(order_id, target_tables)
            if error is not None:
                raise error

    def stage(self, discovered):
        order_id = discovered.manifest.order_id
        self.calls.append(("stage", order_id, discovered.run_directory))
        # The real load leaves one ogr2ogr diagnostics log per layer.
        (discovered.run_directory / "db_load_staged_layer.stderr").write_text("", "utf-8")
        if order_id in self.stage_errors:
            raise self.stage_errors[order_id]

    def publish(self, order_id, acquired, discovered):
        self.calls.append(("publish", order_id, discovered.run_directory))
        error = self.publish_errors.get(order_id)
        if callable(error):
            error = error(discovered.target_tables)
        if error is not None:
            raise error
        # As publish_run_directory does, the summary lands in the run folder.
        (discovered.run_directory / "summary.json").write_text(
            json.dumps({"order_id": order_id}), "utf-8"
        )

    def verify_reader(self, target_tables):
        self.calls.append(("verify_reader", target_tables))
        if self.verify_error is not None:
            raise self.verify_error

    # 09-09: the report's audit-sourced reads; an empty ledger by default.

    def last_published(self, order_id):
        self.calls.append(("last_published", order_id))
        return None

    def owned_tables(self, order_id):
        self.calls.append(("owned_tables", order_id))
        return ()

    def staging_tables(self):
        self.calls.append(("staging_tables",))
        return ()


class _ProductionCase(_BatchCase):
    """R with the shipped config, FakeDatabase and a fake download session."""

    def setUp(self):
        super().setUp()
        self.database = FakeDatabase()
        self.sessions: list[_FakeSession] = []
        self.environ = dict(PRODUCTION_ENVIRON)

    def session_factory(self):
        session = _FakeSession(FIXTURE.read_bytes())
        self.sessions.append(session)
        return session

    def production_factory(self):
        return functools.partial(
            batch.production_runtime,
            database=self.database,
            session_factory=self.session_factory,
        )

    def _run_production(self, graph, *extra):
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = run_baseline.main(
                ["--config", str(self.config_path), *extra],
                graph_factory=graph.factory,
                clock=self.clock,
                environ=self.environ,
                batch_runtime_factory=self.production_factory(),
            )
        return code, stdout.getvalue(), stderr.getvalue()

    def _place_zip(self, order_id: str, *, fingerprint: str | None = None) -> str:
        """A zip and email sidecar already on disk; returns its sha256."""

        self.artifacts.mkdir(exist_ok=True)
        path = self.artifacts / f"Order_{order_id}.zip"
        shutil.copyfile(FIXTURE, path)
        data = path.read_bytes()
        sha256 = hashlib.sha256(data).hexdigest()
        download.write_provenance_sidecar(
            path,
            order_id=order_id,
            message_fingerprint=fingerprint or _fingerprint(order_id),
            sha256=sha256,
            byte_count=len(data),
        )
        return sha256

    def _lock_is_free(self):
        runlock.acquire_run_lock(self.root / "runs").close()
        return True

    def _results(self):
        return {o.order_id: o for o in self.database.ledger.order_results}


class ProductionRuntimeTracerTest(_ProductionCase):
    """BATCH-01, BATCH-06: one downloadable order through the REAL CLI, the
    real file lock, downloader, discovery and cleanup, and the facade."""

    def test_downloadable_order_through_production_runtime(self):
        graph = _FakeGraph([_message("TRC001", TRC001_RECEIVED)])

        code, stdout, stderr = self._run_production(graph)

        self.assertEqual(0, code, stderr)
        self.assertEqual("", stderr)
        # The file lock was taken on R/runs/.batch.lock and released.
        self.assertTrue((self.root / "runs" / ".batch.lock").is_file())
        self.assertTrue(self._lock_is_free())
        # One scan plus one re-fetch of the selected ready mail, both on the
        # configured mailbox and folder with the environment's credential.
        self.assertEqual(2, graph.factory_calls)
        self.assertEqual(
            [{"credentials": self.environ, "mailbox_address": MAILBOX, "folder_name": "Inbox"}] * 2,
            graph.factory_kwargs,
        )
        # The real downloader wrote the zip and its email sidecar.
        zip_path = self.artifacts / "Order_TRC001.zip"
        self.assertEqual(FIXTURE.read_bytes(), zip_path.read_bytes())
        provenance = download.read_provenance_sidecar(zip_path, order_id="TRC001")
        self.assertEqual(
            ("email_download", _fingerprint("TRC001")),
            (provenance.source, provenance.message_fingerprint),
        )
        (session,) = self.sessions
        self.assertEqual([_unsigned_url("TRC001")], session.urls)

        # The facade saw exactly this, in this order, inside the lock.
        self.assertEqual(
            [
                "lock",
                "preflight",
                "begin_run",
                "record_intake",
                "preflight_ownership",
                "stage",
                "publish",
                "record_published",
                "record_order_result",
                "finish_run",
            ],
            self.database.facade_steps(),
        )
        self.assertEqual(("lock",), self.database.calls[0])
        self.assertEqual(("unlock",), self.database.calls[-1])
        self.assertIn(("preflight", False), self.database.calls)
        self.assertEqual(("finish_run", "completed"), self.database.calls[-2])

        # Real discovery made the run directory; the facade got its targets.
        run_directory = self.root / "runs" / "TRC001" / "20261118T000000Z"
        self.assertIn(("stage", "TRC001", run_directory), self.database.calls)
        self.assertIn(("publish", "TRC001", run_directory), self.database.calls)
        manifest = json.loads((run_directory / "manifest.json").read_text("utf-8"))
        targets = tuple(layer["target_table"] for layer in manifest["layers"])
        self.assertIn(("preflight_ownership", "TRC001", targets), self.database.calls)

        # After the publish only the keep list is left (D-167, BATCH-06).
        self.assertEqual(
            [
                "db_load_staged_layer.stderr",
                "manifest.json",
                "manifest.json.sha256",
                "summary.json",
            ],
            sorted(path.name for path in run_directory.iterdir()),
        )

        outcome = self._results()["TRC001"]
        self.assertEqual("published", outcome.status.value)
        self.assertEqual(provenance.sha256, outcome.artifact_sha256)
        self.assertEqual(_fingerprint("TRC001"), outcome.message_fingerprint)
        self.assertEqual("20261118T000000Z", outcome.run_ts)
        self.assertEqual(86100, outcome.link_age_seconds)
        self.assertEqual("downloaded", outcome.download_result)

        events = self._lines(stdout)
        recorded = [e for e in events if e["event"] == "batch_order_recorded"]
        self.assertEqual(
            [("TRC001", "download", "published")],
            [(e["order_id"], e["planned_action"], e["status"]) for e in recorded],
        )
        self.assertEqual("batch_run_finished", events[-1]["event"])
        self.assertEqual("completed", events[-1]["result"])
        self.assertEqual(
            "published",
            self._batch_report()["orders"][0]["load_status"],
        )

        # No secret, URL, graph ID or path in any output.
        batch_json = (self._report_dir() / "batch.json").read_text("utf-8")
        for text in (stdout, stderr, batch_json):
            for forbidden in (
                DB_PASSWORD,
                READER_PASSWORD,
                "https://",
                "graph-id-",
                str(self.root),
            ):
                with self.subTest(forbidden=forbidden):
                    self.assertNotIn(forbidden, text)



# -- 09-08 Task 2: locks, passwords and preflight ------------------------------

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
    """tests/test_runlock.py's holder: a child process holding the file lock."""

    def __init__(self, run_root: Path) -> None:
        self.process = subprocess.Popen(
            [sys.executable, "-c", _HOLDER_SCRIPT, str(PROJECT), str(run_root)],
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


def _two_downloadable_orders():
    # AAA111 was received earlier, so its link expires sooner: first (D-158).
    return _FakeGraph(
        [
            _message("TRC001", TRC001_RECEIVED),
            _message("AAA111", TRC001_RECEIVED - timedelta(days=1)),
        ]
    )


class ProductionLockTest(_ProductionCase):
    """BATCH-03, D-171, D-177: a second run, a held database lock or a lost
    lock session each stop the batch cleanly before or between orders."""

    def test_a_held_file_lock_stops_the_run_before_the_graph_and_the_database(self):
        holder = _Holder(self.root / "runs")
        self.addCleanup(holder.kill)
        graph = _FakeGraph([_message("TRC001", TRC001_RECEIVED)])

        code, stdout, stderr = self._run_production(graph)

        self.assertEqual(1, code)
        self.assertEqual("", stdout)
        (failure,) = self._lines(stderr)
        self.assertEqual("batch_lock_held", failure["reason"])
        self.assertNotIn("order_id", failure)
        self.assertEqual(0, graph.factory_calls)
        self.assertEqual([], self.database.calls)  # the database lock never opened
        self.assertFalse((self.root / "reports").exists())
        self.assertFalse(self.artifacts.exists())
        # PROHIB-35: the holder's lock is untouched; it still holds it.
        with self.assertRaises(runlock.RunLockHeld):
            runlock.acquire_run_lock(self.root / "runs")
        self.assertIsNone(holder.process.poll())

    def test_a_held_database_lock_exits_1_and_releases_the_file_lock(self):
        for error, reason in (
            (audit.BatchLockHeld(), "batch_lock_held"),
            (batch_plan.RunFailure(ReasonCode.BATCH_LOCK_HELD), "batch_lock_held"),
            (audit.ConnectionFailed(), "db_connection_failed"),
        ):
            with self.subTest(error=type(error).__name__):
                self.database = FakeDatabase()
                self.database.lock_error = error
                graph = _FakeGraph([_message("TRC001", TRC001_RECEIVED)])

                code, stdout, stderr = self._run_production(graph)

                self.assertEqual(1, code)
                self.assertEqual("", stdout)
                (failure,) = self._lines(stderr)
                self.assertEqual(reason, failure["reason"])
                self.assertEqual(["lock"], self.database.names())
                self.assertEqual(0, graph.factory_calls)
                self.assertTrue(self._lock_is_free())
                self.assertFalse((self.root / "reports").exists())

    def test_a_lost_database_lock_stops_the_run_between_orders(self):
        # AAA111's boundary, pre-stage and pre-publish checks pass (CR-01).
        self.database.alive_checks_before_loss = 3
        graph = _two_downloadable_orders()

        code, stdout, stderr = self._run_production(graph)

        self.assertEqual(1, code)
        (failure,) = self._lines(stderr)
        self.assertEqual("batch_lock_lost", failure["reason"])
        self.assertNotIn("order_id", failure)
        # AAA111 ran; TRC001 (the order the check stopped) and the rest did not.
        self.assertEqual(["AAA111"], list(self._results()))
        self.assertEqual(1, len(self.sessions))
        self.assertEqual(
            ["AAA111"], [c[1] for c in self.database.calls if c[0] == "record_intake"]
        )
        self.assertFalse((self.artifacts / "Order_TRC001.zip").exists())
        self.assertEqual(
            ("finish_run", "run_failed"),
            [c for c in self.database.calls if c[0] == "finish_run"][-1],
        )
        self.assertEqual(("unlock",), self.database.calls[-1])
        self.assertTrue(self._lock_is_free())
        # Review WR-01: the report is written, with the leftovers read,
        # before the finish is recorded and the locks are released.
        report = self._batch_report()
        self.assertEqual(
            {
                "AAA111": ("published", "not_applicable"),
                "TRC001": ("not_processed", "batch_lock_lost"),
            },
            {row["order_id"]: (row["load_status"], row["reason"]) for row in report["orders"]},
        )
        names = self.database.names()
        self.assertLess(names.index("staging_tables"), names.index("finish_run"))

    def test_a_stopped_run_whose_report_cannot_be_written_still_fails_with_the_lost_lock(self):
        self.database.alive_checks_before_loss = 3
        graph = _two_downloadable_orders()

        with mock.patch.object(
            batch, "write_inventory_report", side_effect=InventoryReportWriteFailed()
        ):
            code, stdout, stderr = self._run_production(graph)

        self.assertEqual(1, code)
        self.assertEqual(
            ["batch_report_write_failed", "batch_lock_lost"],
            [line["reason"] for line in self._lines(stderr)],
        )
        self.assertEqual(
            ("finish_run", "run_failed"),
            [c for c in self.database.calls if c[0] == "finish_run"][-1],
        )
        self.assertTrue(self._lock_is_free())

    def test_a_lock_lost_before_stage_stops_the_run_before_any_mutation(self):
        # Review CR-01: only the order-boundary check passes; the lock is
        # gone by the time AAA111 would be staged.
        self.database.alive_checks_before_loss = 1
        graph = _two_downloadable_orders()

        code, stdout, stderr = self._run_production(graph)

        self.assertEqual(1, code)
        (failure,) = self._lines(stderr)
        self.assertEqual("batch_lock_lost", failure["reason"])
        names = self.database.names()
        self.assertIn("preflight_ownership", names)
        self.assertNotIn("stage", names)
        self.assertNotIn("publish", names)
        self.assertNotIn("record_published", names)
        self.assertEqual({}, self._results())
        self.assertEqual(
            ("finish_run", "run_failed"),
            [c for c in self.database.calls if c[0] == "finish_run"][-1],
        )
        self.assertTrue(self._lock_is_free())

    def test_a_lock_lost_after_stage_stops_the_run_before_publish(self):
        # Review CR-01: the lock is gone between the stage and the commit
        # point; the publish never runs and the staged table stays (D-168).
        self.database.alive_checks_before_loss = 2
        graph = _two_downloadable_orders()

        code, stdout, stderr = self._run_production(graph)

        self.assertEqual(1, code)
        (failure,) = self._lines(stderr)
        self.assertEqual("batch_lock_lost", failure["reason"])
        names = self.database.names()
        self.assertEqual(1, names.count("stage"))
        self.assertNotIn("publish", names)
        self.assertNotIn("record_published", names)
        self.assertEqual({}, self._results())
        # The order's unpacked delivery stays for the leftover report.
        run_directory = self.root / "runs" / "AAA111"
        self.assertTrue(any(run_directory.iterdir()))
        self.assertTrue(self._lock_is_free())

    def test_a_lock_lost_before_the_first_order_processes_nothing(self):
        self.database.alive_checks_before_loss = 0
        graph = _two_downloadable_orders()

        code, stdout, stderr = self._run_production(graph)

        self.assertEqual(1, code)
        (failure,) = self._lines(stderr)
        self.assertEqual("batch_lock_lost", failure["reason"])
        self.assertEqual({}, self._results())
        self.assertEqual([], self.sessions)
        self.assertEqual(1, graph.factory_calls)  # the scan only, no re-fetch
        self.assertEqual(
            ["lock", "preflight", "begin_run", "finish_run"], self.database.facade_steps()
        )
        self.assertEqual(("finish_run", "run_failed"), self.database.calls[-2])
        # Review WR-01: every selected order is in the report, not processed.
        report = self._batch_report()
        self.assertEqual(
            {
                "AAA111": ("not_processed", "batch_lock_lost"),
                "TRC001": ("not_processed", "batch_lock_lost"),
            },
            {row["order_id"]: (row["load_status"], row["reason"]) for row in report["orders"]},
        )


class ProductionPreflightTest(_ProductionCase):
    """D-157, D-177: the preflight runs inside both locks, before the scan."""

    def test_a_dry_run_preflights_as_a_dry_run_and_writes_nothing(self):
        graph = _FakeGraph([_message("TRC001", TRC001_RECEIVED)])

        code, stdout, stderr = self._run_production(graph, "--dry-run")

        self.assertEqual(0, code, stderr)
        # 09-09: only the read-only report reads follow the preflight (D-177).
        self.assertEqual(
            [
                ("lock",),
                ("preflight", True),
                ("last_published", "TRC001"),
                ("owned_tables", "TRC001"),
                ("staging_tables",),
                ("unlock",),
            ],
            self.database.calls,
        )
        self.assertEqual([], self.database.ledger.order_results)
        self.assertEqual([], self.sessions)
        self.assertEqual(1, graph.factory_calls)
        self.assertFalse(self.artifacts.exists())
        self.assertFalse((self.root / "runs" / "TRC001").exists())
        self.assertEqual("dry_run", self._batch_report()["mode"])
        self.assertTrue(self._lock_is_free())

    def test_a_real_run_preflights_for_real_before_begin_run(self):
        graph = _FakeGraph([_message("TRC001", TRC001_RECEIVED)])

        code, _stdout, stderr = self._run_production(graph)

        self.assertEqual(0, code, stderr)
        self.assertEqual(
            [("lock",), ("preflight", False)], self.database.calls[:2]
        )
        self.assertEqual("begin_run", self.database.calls[2][0])

    def test_a_preflight_failure_exits_1_before_the_scan(self):
        self.database.preflight_error = batch_plan.RunFailure(ReasonCode.DB_PRIVILEGE_DENIED)
        graph = _FakeGraph([_message("TRC001", TRC001_RECEIVED)])

        code, stdout, stderr = self._run_production(graph)

        self.assertEqual(1, code)
        self.assertEqual("", stdout)
        (failure,) = self._lines(stderr)
        self.assertEqual("db_privilege_denied", failure["reason"])
        self.assertEqual(0, graph.factory_calls)
        self.assertEqual([("lock",), ("preflight", False), ("unlock",)], self.database.calls)
        self.assertTrue(self._lock_is_free())
        self.assertFalse((self.root / "reports").exists())


class _FakeLockSession:
    def __init__(self):
        self.alive_error: BaseException | None = None
        self.checks = 0
        self.closed = 0

    def check_alive(self):
        self.checks += 1
        if self.alive_error is not None:
            raise self.alive_error

    def close(self):
        self.closed += 1


class ProductionDatabaseTest(unittest.TestCase):
    """Every ProductionDatabase method calls its library function, patched at
    the module attribute, with the right policy, password and arguments."""

    RUN_TS = "20261118T000000Z"
    TARGETS = ("vmadd_address", "vmprop_parcel")

    def setUp(self):
        self.config = read_mailbox.load_database_config(SHIPPED_CONFIG)
        c = self.config
        connection = dict(
            host=c.host, port=c.port, dbname=c.dbname, user=c.user,
            connect_timeout_seconds=c.connect_timeout_seconds,
            statement_timeout_seconds=c.statement_timeout_seconds,
            lock_timeout_seconds=c.lock_timeout_seconds,
        )
        self.staging_policy = staging.StagingPolicy(
            staging_schema=c.staging_schema, publish_schema=c.publish_schema,
            target_srid=c.target_srid, index_columns=c.index_columns, gt=c.gt,
            **connection,
        )
        self.publish_policy = publish.PublishPolicy(
            staging_schema=c.staging_schema, publish_schema=c.publish_schema,
            target_srid=c.target_srid, reader_user=c.reader_user, **connection,
        )
        self.audit_policy = audit.AuditPolicy(publish_schema=c.publish_schema, **connection)
        self.database = batch.ProductionDatabase(
            staging_policy=self.staging_policy,
            publish_policy=self.publish_policy,
            audit_policy=self.audit_policy,
            loader_password=DB_PASSWORD,
            reader_password=READER_PASSWORD,
            fingerprint_hex_chars=16,
        )
        self.seen: list[tuple[str, tuple, dict]] = []
        self.cursor = object()

    # -- helpers ---------------------------------------------------------

    def _recorder(self, name, result=None, error=None):
        def record(*args, **kwargs):
            self.seen.append((name, args, kwargs))
            if error is not None:
                raise error
            return result

        return record

    def _transaction(self, name, *, enter_error=None):
        @contextlib.contextmanager
        def transaction(*args, **kwargs):
            self.seen.append((name, args, kwargs))
            if enter_error is not None:
                raise enter_error
            yield self.cursor

        return transaction

    def _patch(self, target, attribute, replacement):
        patcher = mock.patch.object(target, attribute, replacement)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _names(self):
        return [name for name, _, _ in self.seen]

    def _discovered(self, tmp: Path):
        return batch.DiscoveredRun(
            run_directory=tmp / "runs" / "TRC001" / self.RUN_TS,
            run_timestamp=self.RUN_TS,
            manifest=None,
            manifest_digest="d" * 64,
            target_tables=self.TARGETS,
        )

    def _acquired(self, tmp: Path):
        return batch_plan.AcquiredZip(
            tmp / "artifacts" / "Order_TRC001.zip", "a" * 64, 10, "f" * 16, "email_download"
        )

    def _no_write_transaction(self):
        self._patch(audit, "write_transaction", self._recorder(
            "write_transaction", error=AssertionError("no write here")
        ))

    # -- lock ------------------------------------------------------------

    def test_lock_uses_the_production_key_and_closes_its_session(self):
        session = _FakeLockSession()
        self._patch(audit, "acquire_batch_lock", self._recorder("acquire_batch_lock", session))

        with self.database.lock() as held:
            held.check_alive()
            self.assertEqual((1, 0), (session.checks, session.closed))
            session.alive_error = audit.BatchLockLost()
            with self.assertRaises(batch_plan.RunFailure) as caught:
                held.check_alive()
            self.assertIs(ReasonCode.BATCH_LOCK_LOST, caught.exception.reason)

        self.assertEqual(1, session.closed)
        self.assertEqual(
            [("acquire_batch_lock", (self.audit_policy, DB_PASSWORD), {"key": audit.BATCH_LOCK_KEY})],
            self.seen,
        )
        # The body failing still closes the session.
        with self.assertRaises(RuntimeError):
            with self.database.lock():
                raise RuntimeError("body")
        self.assertEqual(2, session.closed)

    def test_lock_failures_map_to_run_failures(self):
        for error, reason in (
            (audit.BatchLockHeld(), ReasonCode.BATCH_LOCK_HELD),
            (audit.ConnectionFailed(), ReasonCode.DB_CONNECTION_FAILED),
        ):
            with self.subTest(error=type(error).__name__):
                self._patch(audit, "acquire_batch_lock", self._recorder("acquire", error=error))
                with self.assertRaises(batch_plan.RunFailure) as caught:
                    with self.database.lock():
                        self.fail("the body must not run")
                self.assertIs(reason, caught.exception.reason)

    # -- preflight -------------------------------------------------------

    def _identity(self):
        return staging.DatabaseIdentity(
            host="127.0.0.1", port=5432, dbname="vicmap", role="vicmap_loader",
            server_version="PostgreSQL 17.5", postgis_version="3.5",
        )

    def test_a_dry_run_preflight_reads_the_identity_and_probes_nothing(self):
        self._patch(staging, "read_database_identity", self._recorder("identity", self._identity()))
        self._patch(staging, "preflight_staging_privileges", self._recorder("probe"))

        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            self.database.preflight(True)

        self.assertEqual(
            [("identity", (self.staging_policy,), {"password": DB_PASSWORD})], self.seen
        )
        (event,) = [json.loads(line) for line in stdout.getvalue().splitlines()]
        self.assertEqual(
            ("database_identity", "vicmap", "vicmap_loader"),
            (event["event"], event["dbname"], event["role"]),
        )

    def test_a_real_preflight_probes_privileges_after_the_identity(self):
        self._patch(staging, "read_database_identity", self._recorder("identity", self._identity()))
        self._patch(staging, "preflight_staging_privileges", self._recorder("probe"))

        with contextlib.redirect_stdout(io.StringIO()):
            self.database.preflight(False)

        self.assertEqual(
            [
                ("identity", (self.staging_policy,), {"password": DB_PASSWORD}),
                ("probe", (self.staging_policy,), {"password": DB_PASSWORD}),
            ],
            self.seen,
        )

    def test_preflight_failures_keep_their_code_as_a_run_failure(self):
        for patched, error, reason in (
            ("read_database_identity", staging.DatabaseConnectionFailed(), ReasonCode.DB_CONNECTION_FAILED),
            ("read_database_identity", staging.PostgisUnavailable(), ReasonCode.DB_POSTGIS_UNAVAILABLE),
            ("preflight_staging_privileges", staging.PrivilegeDenied(), ReasonCode.DB_PRIVILEGE_DENIED),
        ):
            with self.subTest(error=type(error).__name__):
                self._patch(staging, "read_database_identity", self._recorder("identity", self._identity()))
                self._patch(staging, "preflight_staging_privileges", self._recorder("probe"))
                self._patch(staging, patched, self._recorder(patched, error=error))
                with contextlib.redirect_stdout(io.StringIO()):
                    with self.assertRaises(batch_plan.RunFailure) as caught:
                        self.database.preflight(False)
                self.assertIs(reason, caught.exception.reason)

    # -- reads -----------------------------------------------------------

    def test_published_reads_the_published_shas_in_a_read_transaction(self):
        self._no_write_transaction()
        self._patch(audit, "read_transaction", self._transaction("read_transaction"))
        self._patch(audit, "read_published_shas", self._recorder("shas", frozenset({"a" * 64})))

        self.assertIs(True, self.database.published("TRC001", "a" * 64))
        self.assertIs(False, self.database.published("TRC001", "b" * 64))
        self.assertEqual(
            [
                ("read_transaction", (self.audit_policy, DB_PASSWORD), {}),
                ("shas", (self.cursor,), {"order_id": "TRC001"}),
            ],
            self.seen[:2],
        )

    def test_a_published_read_failure_is_db_audit_read_failed(self):
        for enter_error, read_error in (
            (audit.ConnectionFailed(), None),
            (None, audit.ReadFailed()),
        ):
            with self.subTest(enter=enter_error, read=read_error):
                self._patch(audit, "read_transaction", self._transaction(
                    "read_transaction", enter_error=enter_error
                ))
                self._patch(audit, "read_published_shas", self._recorder(
                    "shas", frozenset(), error=read_error
                ))
                with self.assertRaises(batch_plan.StepFailure) as caught:
                    self.database.published("TRC001", "a" * 64)
                self.assertIs(ReasonCode.DB_AUDIT_READ_FAILED, caught.exception.reason)

    def test_classify_passes_the_publish_policy_and_loader_password(self):
        verdict = object()
        self._patch(publish, "classify_publication_state", self._recorder("classify", verdict))

        self.assertIs(verdict, self.database.classify(self.RUN_TS, "d" * 64, self.TARGETS))
        self.assertEqual(
            [
                (
                    "classify",
                    (self.publish_policy, DB_PASSWORD),
                    {"run_timestamp": self.RUN_TS, "manifest_digest": "d" * 64,
                     "target_tables": self.TARGETS},
                )
            ],
            self.seen,
        )

    def test_owners_reads_every_target_in_one_read_transaction(self):
        self._no_write_transaction()
        self._patch(audit, "read_transaction", self._transaction("read_transaction"))
        owners = {"vmadd_address": "TRC001", "vmprop_parcel": None}
        self._patch(audit, "read_owner", lambda cursor, *, target_table: (
            self.seen.append(("read_owner", (cursor,), {"target_table": target_table}))
            or owners[target_table]
        ))

        self.assertEqual(owners, self.database.owners(self.TARGETS))
        self.assertEqual(
            [
                ("read_transaction", (self.audit_policy, DB_PASSWORD), {}),
                ("read_owner", (self.cursor,), {"target_table": "vmadd_address"}),
                ("read_owner", (self.cursor,), {"target_table": "vmprop_parcel"}),
            ],
            self.seen,
        )

    def test_preflight_ownership_is_read_only_and_keeps_the_refusal(self):
        self._no_write_transaction()
        self._patch(audit, "read_transaction", self._transaction("read_transaction"))
        self._patch(audit, "preflight_ownership", self._recorder("preflight_ownership"))

        self.database.preflight_ownership("TRC001", self.TARGETS)

        self.assertEqual(
            [
                ("read_transaction", (self.audit_policy, DB_PASSWORD), {}),
                (
                    "preflight_ownership",
                    (self.cursor,),
                    {"order_id": "TRC001", "publish_schema": "vicmap",
                     "target_tables": self.TARGETS},
                ),
            ],
            self.seen,
        )
        refusal = audit.OwnershipRefused(
            decision=audit.OwnershipDecision.OWNED_BY_OTHER_ORDER,
            target_table="vmadd_address",
            owner_order_id="OTH001",
        )
        self._patch(audit, "preflight_ownership", self._recorder("preflight_ownership", error=refusal))
        with self.assertRaises(audit.OwnershipRefused) as caught:
            self.database.preflight_ownership("TRC001", self.TARGETS)
        self.assertIs(refusal, caught.exception)

    # -- stage, publish and the reader -----------------------------------

    def test_stage_calls_the_shared_stage_function(self):
        import stage_order

        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp)
        self._patch(stage_order, "stage_run_directory", self._recorder("stage", ()))

        self.database.stage(self._discovered(tmp))

        self.assertEqual(
            [
                (
                    "stage",
                    (tmp / "runs" / "TRC001" / self.RUN_TS,),
                    {"policy": self.staging_policy, "password": DB_PASSWORD,
                     "event_sink": batch.render_event},
                )
            ],
            self.seen,
        )
        failure = staging.LoadFailed(diagnostics_file="db_load_x.stderr")
        self._patch(stage_order, "stage_run_directory", self._recorder("stage", error=failure))
        with self.assertRaises(staging.LoadFailed) as caught:
            self.database.stage(self._discovered(tmp))
        self.assertIs(failure, caught.exception)

    def test_publish_calls_the_shared_publish_function_and_renders_its_summary(self):
        import publish_order

        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp)
        summary = {"order_id": "TRC001"}
        event = object()
        rendered = []
        self._patch(publish_order, "publish_run_directory", self._recorder("publish", summary))
        self._patch(publish, "summary_to_publication_event", self._recorder("to_event", event))
        self._patch(batch, "render_event", rendered.append)

        self.database.publish("TRC001", self._acquired(tmp), self._discovered(tmp))

        self.assertEqual(
            [
                (
                    "publish",
                    (tmp / "runs" / "TRC001" / self.RUN_TS,),
                    {
                        "order_id": "TRC001",
                        "artifact_path": tmp / "artifacts" / "Order_TRC001.zip",
                        "policy": self.publish_policy,
                        "loader_password": DB_PASSWORD,
                        "reader_password": READER_PASSWORD,
                        "fingerprint_hex_chars": 16,
                        "event_sink": rendered.append,
                    },
                ),
                ("to_event", (summary,), {}),
            ],
            self.seen,
        )
        self.assertEqual([event], rendered)

    def test_verify_reader_uses_the_reader_login(self):
        self._patch(publish, "verify_reader_access", self._recorder("verify"))

        self.database.verify_reader(self.TARGETS)

        self.assertEqual(
            [
                (
                    "verify",
                    (self.publish_policy,),
                    {"reader_password": READER_PASSWORD, "published_tables": self.TARGETS},
                )
            ],
            self.seen,
        )

    def test_the_reader_password_reaches_only_publication_and_reader_verification(self):
        import publish_order
        import stage_order

        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp)
        self._patch(audit, "acquire_batch_lock", self._recorder("acquire_batch_lock", _FakeLockSession()))
        self._patch(staging, "read_database_identity", self._recorder("identity", self._identity()))
        self._patch(staging, "preflight_staging_privileges", self._recorder("probe"))
        self._patch(audit, "read_transaction", self._transaction("read_transaction"))
        self._patch(audit, "write_transaction", self._transaction("write_transaction"))
        self._patch(audit, "read_published_shas", self._recorder("shas", frozenset()))
        self._patch(audit, "read_owner", self._recorder("read_owner", "TRC001"))
        self._patch(audit, "preflight_ownership", self._recorder("preflight_ownership"))
        self._patch(audit, "record_batch_run", self._recorder("record_batch_run"))
        self._patch(publish, "classify_publication_state", self._recorder("classify"))
        self._patch(stage_order, "stage_run_directory", self._recorder("stage"))
        self._patch(publish_order, "publish_run_directory", self._recorder("publish", {}))
        self._patch(publish, "summary_to_publication_event", self._recorder("to_event"))
        self._patch(batch, "render_event", lambda event: None)
        self._patch(publish, "verify_reader_access", self._recorder("verify"))

        with self.database.lock() as held:
            held.check_alive()
        with contextlib.redirect_stdout(io.StringIO()):
            self.database.preflight(False)
        self.database.published("TRC001", "a" * 64)
        self.database.classify(self.RUN_TS, "d" * 64, self.TARGETS)
        self.database.owners(self.TARGETS)
        self.database.preflight_ownership("TRC001", self.TARGETS)
        self.database.stage(self._discovered(tmp))
        self.database.publish("TRC001", self._acquired(tmp), self._discovered(tmp))
        self.database.verify_reader(self.TARGETS)
        self.database.ledger.begin_run("20261118T000000000000Z")

        carrying = {
            name
            for name, args, kwargs in self.seen
            if READER_PASSWORD in args or READER_PASSWORD in kwargs.values()
        }
        self.assertEqual({"publish", "verify"}, carrying)
        loader = {
            name
            for name, args, kwargs in self.seen
            if DB_PASSWORD in args or DB_PASSWORD in kwargs.values()
        }
        self.assertEqual(
            {"acquire_batch_lock", "identity", "probe", "read_transaction",
             "write_transaction", "classify", "stage", "publish"},
            loader,
        )

    def test_the_ledger_is_the_audit_ledger(self):
        self.assertIsInstance(self.database.ledger, batch.AuditLedger)

    # -- production_runtime builds the real facade -----------------------

    def test_production_runtime_builds_the_real_database_from_the_config(self):
        built = []

        class Recorder:
            def __init__(self, **kwargs):
                built.append(kwargs)
                self.ledger = object()

        self._patch(batch, "ProductionDatabase", Recorder)
        runtime = batch.production_runtime(
            SHIPPED_CONFIG,
            dict(PRODUCTION_ENVIRON),
            graph_factory=lambda **_: self.fail("no graph at build time"),
            clock=lambda: RUN_TIME,
        )

        self.assertEqual(
            [
                {
                    "staging_policy": self.staging_policy,
                    "publish_policy": self.publish_policy,
                    "audit_policy": self.audit_policy,
                    "loader_password": DB_PASSWORD,
                    "reader_password": READER_PASSWORD,
                    "fingerprint_hex_chars": 16,
                }
            ],
            built,
        )
        self.assertEqual(16, runtime.fingerprint_hex_chars)
        self.assertEqual(PROJECT / "reports", runtime.report_root)

    def test_production_runtime_requires_both_passwords_first(self):
        self._patch(batch, "ProductionDatabase", self._recorder("ProductionDatabase"))
        for environ in (
            {},
            {"VICMAP_DB_PASSWORD": DB_PASSWORD},
            {"VICMAP_READER_PASSWORD": READER_PASSWORD},
            {"VICMAP_DB_PASSWORD": "", "VICMAP_READER_PASSWORD": READER_PASSWORD},
        ):
            with self.subTest(environ=sorted(environ)):
                with self.assertRaises(batch.AcquisitionFailure) as caught:
                    batch.production_runtime(
                        SHIPPED_CONFIG, environ,
                        graph_factory=lambda **_: self.fail("no graph"),
                        clock=lambda: RUN_TIME,
                    )
                self.assertEqual("config_invalid", caught.exception.code)
                self.assertNotIn(DB_PASSWORD, str(caught.exception))
        self.assertEqual([], self.seen)



# -- 09-08 Task 3: adapters, ownership, recognition and the ledger -----------

STAGING_TABLE = "staged_layer_20261118t000000z"
OTHER_ORDER = "OTH001"


def _keep_list_only(run_directory: Path) -> bool:
    return all(
        name in batch_local.KEEP_NAMES or (name.startswith("db_load_") and name.endswith(".stderr"))
        for name in (path.name for path in run_directory.iterdir())
    )


class _FakeAuditCursor:
    """Answers the REAL audit writers' statements by verb and table."""

    _TABLE = re.compile(r"Identifier\('vicmap_audit', '(\w+)'\)")

    def __init__(self, store, record):
        self.store = store
        self.record = record
        self.pending_artifacts: dict[str, str] = {}
        self._row = None

    def execute(self, query, params=None):
        text = repr(query)
        verb = text.split("SQL('", 1)[1].split()[0]
        table = self._TABLE.search(text).group(1)
        params = tuple(params or ())
        self.record["statements"].append((verb, table, params))
        key = (verb, table)
        if key in self.store.answers:
            self._row = self.store.answers[key]
        elif key == ("INSERT", "artifacts"):
            sha, order_id = params[0], params[1]
            if sha in self.store.artifacts or sha in self.pending_artifacts:
                self._row = None  # ON CONFLICT DO NOTHING: no row returned
            else:
                self.pending_artifacts[sha] = order_id
                self._row = (sha,)
        elif key == ("SELECT", "artifacts"):
            owner = self.pending_artifacts.get(params[0], self.store.artifacts.get(params[0]))
            self._row = None if owner is None else (owner,)
        else:
            self._row = (1,)

    def fetchone(self):
        return self._row


class _FakeAuditStore:
    """Stands in for vicmap_audit behind a patched ``audit.write_transaction``:
    one record per transaction, artifacts rows kept by hash across commits,
    and nothing kept from a transaction that rolled back."""

    def __init__(self):
        self.transactions: list[dict] = []
        self.artifacts: dict[str, str] = {}
        self.answers: dict[tuple[str, str], object] = {}
        self.enter_error: BaseException | None = None

    @contextlib.contextmanager
    def write_transaction(self, policy, password):
        record = {
            "policy": policy,
            "password": password,
            "statements": [],
            "committed": False,
            "rolled_back": False,
        }
        self.transactions.append(record)
        if self.enter_error is not None:
            raise self.enter_error
        cursor = _FakeAuditCursor(self, record)
        try:
            yield cursor
        except BaseException:
            record["rolled_back"] = True
            raise
        record["committed"] = True
        self.artifacts.update(cursor.pending_artifacts)

    def statements(self, table):
        return [
            params
            for record in self.transactions
            if record["committed"]
            for verb, name, params in record["statements"]
            if name == table and verb == "INSERT"
        ]


def _shipped_audit_policy() -> audit.AuditPolicy:
    c = read_mailbox.load_database_config(SHIPPED_CONFIG)
    return audit.AuditPolicy(
        host=c.host, port=c.port, dbname=c.dbname, user=c.user,
        publish_schema=c.publish_schema,
        connect_timeout_seconds=c.connect_timeout_seconds,
        statement_timeout_seconds=c.statement_timeout_seconds,
        lock_timeout_seconds=c.lock_timeout_seconds,
    )


class ProductionAdapterTest(_ProductionCase):
    """BATCH-02, D-25, D-166, D-167: each real failure is one closed outcome,
    the next order still runs, and the zip, sidecar and run folder stay."""

    def _assert_next_order_published(self):
        outcome = self._results()["TRC001"]
        self.assertEqual("published", outcome.status.value)
        self.assertTrue(_keep_list_only(self.root / "runs" / "TRC001" / outcome.run_ts))

    def _only_failure(self, stderr, reason):
        (failure,) = self._lines(stderr)
        self.assertEqual((reason, "AAA111"), (failure["reason"], failure["order_id"]))
        return failure

    def test_a_zip_no_longer_matching_its_sidecar_fails_before_any_ledger_write(self):
        self._place_zip("AAA111")
        zip_path = self.artifacts / "Order_AAA111.zip"
        tampered = bytearray(zip_path.read_bytes())
        tampered[-1] ^= 0xFF
        zip_path.write_bytes(bytes(tampered))
        sidecar = self.artifacts / "Order_AAA111.provenance.json"
        sidecar_bytes = sidecar.read_bytes()
        graph = _two_downloadable_orders()

        code, _stdout, stderr = self._run_production(graph)

        self.assertEqual(1, code)
        self._only_failure(stderr, "artifact_checksum_mismatch")
        outcome = self._results()["AAA111"]
        self.assertEqual(("use_zip_on_disk", "failed"), (outcome.planned_action.value, outcome.status.value))
        self.assertIsNone(outcome.artifact_sha256)
        self.assertEqual(
            ["TRC001"], [c[1] for c in self.database.calls if c[0] == "record_intake"]
        )
        self.assertEqual(bytes(tampered), zip_path.read_bytes())
        self.assertEqual(sidecar_bytes, sidecar.read_bytes())
        self.assertFalse((self.root / "runs" / "AAA111").exists())
        self.assertEqual(1, len(self.sessions))  # only TRC001 downloaded
        self.assertEqual("published", self._results()["TRC001"].status.value)

    def test_not_enough_space_to_unpack_skips_the_order_and_keeps_everything(self):
        real = batch_local.unpack_space_ok
        seen = []

        def unpack_space_ok(run_root, byte_count, multiple, **kwargs):
            seen.append((run_root, byte_count, multiple))
            if len(seen) == 1:
                return real(run_root, byte_count, multiple, disk_usage=lambda _p: mock.Mock(free=0))
            return real(run_root, byte_count, multiple, **kwargs)

        graph = _two_downloadable_orders()
        with mock.patch.object(batch_local, "unpack_space_ok", unpack_space_ok):
            code, stdout, stderr = self._run_production(graph)

        self.assertEqual(1, code)
        self._only_failure(stderr, "batch_insufficient_space_for_unpack")
        outcome = self._results()["AAA111"]
        self.assertEqual(
            ("skipped_disk_space", "batch_insufficient_space_for_unpack"),
            (outcome.status.value, outcome.reason.value),
        )
        size = FIXTURE.stat().st_size
        self.assertEqual(
            [(self.root.resolve() / "runs", size, 5)] * 2, seen
        )
        # D-166: the zip, sidecar and intake rows stay; nothing was unpacked.
        self.assertTrue((self.artifacts / "Order_AAA111.zip").is_file())
        self.assertTrue((self.artifacts / "Order_AAA111.provenance.json").is_file())
        self.assertIn(("record_intake", "AAA111"), self.database.calls)
        self.assertIsNotNone(outcome.artifact_sha256)
        self.assertFalse((self.root / "runs" / "AAA111").exists())
        self.assertEqual("completed_with_failures", self._lines(stdout)[-1]["result"])
        self._assert_next_order_published()

    def test_not_enough_space_to_download_skips_the_order_before_any_contact(self):
        real = batch_local.download_space_ok
        seen = []

        def download_space_ok(path, max_bytes, **kwargs):
            seen.append((path, max_bytes))
            if len(seen) == 1:
                return real(path, max_bytes, disk_usage=lambda _p: mock.Mock(free=max_bytes - 1))
            return real(path, max_bytes, **kwargs)

        graph = _two_downloadable_orders()
        with mock.patch.object(batch_local, "download_space_ok", download_space_ok):
            code, _stdout, stderr = self._run_production(graph)

        self.assertEqual(1, code)
        self._only_failure(stderr, "batch_insufficient_space_for_download")
        outcome = self._results()["AAA111"]
        self.assertEqual(
            ("skipped_disk_space", "batch_insufficient_space_for_download"),
            (outcome.status.value, outcome.download_result),
        )
        self.assertEqual(
            [(self.root.resolve() / "artifacts", 10737418240)] * 2, seen
        )
        self.assertEqual(1, len(self.sessions))  # only TRC001 was downloaded
        self.assertFalse((self.artifacts / "Order_AAA111.zip").exists())
        self.assertNotIn(("record_intake", "AAA111"), self.database.calls)
        self._assert_next_order_published()

    def _configure_extra_space(self, minimum):
        extra = Path(tempfile.mkdtemp(prefix="batch-extra-"))
        self.addCleanup(shutil.rmtree, extra, ignore_errors=True)
        text = self.config_path.read_text("utf-8").rstrip("\n")
        self.config_path.write_text(
            text
            + f'\nfree_space_check_paths = ["{extra}"]\nmin_free_bytes = {minimum}\n',
            "utf-8",
        )
        return extra

    def test_a_short_extra_path_skips_the_download_before_any_contact(self):
        # Review WR-02: the configured mount point is short, so the first
        # order is skipped before its download, the second before its unpack.
        extra = self._configure_extra_space(1024)
        real = batch_local.extra_space_ok
        seen = []

        def extra_space_ok(paths, minimum, **kwargs):
            seen.append((paths, minimum))
            return real(paths, minimum, disk_usage=lambda _p: mock.Mock(free=minimum - 1))

        graph = _two_downloadable_orders()
        with mock.patch.object(batch_local, "extra_space_ok", extra_space_ok):
            code, stdout, stderr = self._run_production(graph)

        self.assertEqual(1, code)
        self.assertEqual(
            {"batch_insufficient_space_for_download"},
            {line["reason"] for line in self._lines(stderr)},
        )
        self.assertEqual([((extra,), 1024)] * 2, seen)
        self.assertEqual([], self.sessions)
        for order_id in ("AAA111", "TRC001"):
            self.assertEqual("skipped_disk_space", self._results()[order_id].status.value)
        self.assertNotIn("record_intake", self.database.names())

    def test_a_short_extra_path_skips_the_unpack_and_keeps_the_zip(self):
        self._configure_extra_space(1024)
        real = batch_local.extra_space_ok
        calls = []

        def extra_space_ok(paths, minimum, **kwargs):
            calls.append(paths)
            # The download check passes; the unpack check finds the disk short.
            free = minimum if len(calls) == 1 else minimum - 1
            return real(paths, minimum, disk_usage=lambda _p: mock.Mock(free=free))

        graph = _FakeGraph([_message("TRC001", TRC001_RECEIVED)])
        with mock.patch.object(batch_local, "extra_space_ok", extra_space_ok):
            code, stdout, stderr = self._run_production(graph)

        self.assertEqual(1, code)
        (failure,) = self._lines(stderr)
        self.assertEqual(
            ("batch_insufficient_space_for_unpack", "TRC001"),
            (failure["reason"], failure["order_id"]),
        )
        outcome = self._results()["TRC001"]
        self.assertEqual("skipped_disk_space", outcome.status.value)
        self.assertEqual(2, len(calls))
        self.assertTrue((self.artifacts / "Order_TRC001.zip").is_file())
        self.assertIn(("record_intake", "TRC001"), self.database.calls)
        self.assertFalse((self.root / "runs" / "TRC001").exists())

    def test_a_stage_failure_keeps_its_code_and_staging_table(self):
        failure = staging.LoadFailed(diagnostics_file="db_load_staged_layer.stderr")
        failure.staging_table = STAGING_TABLE
        self.database.stage_errors["AAA111"] = failure
        graph = _two_downloadable_orders()

        code, _stdout, stderr = self._run_production(graph)

        self.assertEqual(1, code)
        line = self._only_failure(stderr, "db_load_failed")
        self.assertEqual(STAGING_TABLE, line["staging_table"])
        self.assertEqual("db_load_failed", self._results()["AAA111"].reason.value)
        self.assertNotIn(
            "AAA111", [c[1] for c in self.database.calls if c[0] == "publish"]
        )
        run_directory = self.root / "runs" / "AAA111" / "20261118T000000Z"
        self.assertFalse(_keep_list_only(run_directory))  # D-25: kept whole
        self._assert_next_order_published()

    def test_a_reader_failure_after_a_committed_publish_is_reader_verification_failed(self):
        self.database.publish_errors["AAA111"] = publish.ReaderVerificationFailed()
        graph = _two_downloadable_orders()

        code, _stdout, stderr = self._run_production(graph)

        self.assertEqual(1, code)
        self._only_failure(stderr, "reader_verification_failed")
        outcome = self._results()["AAA111"]
        self.assertEqual(("failed", "reader_verification_failed"), (outcome.status.value, outcome.reason.value))
        self.assertNotIn(("record_published", "AAA111"), self.database.calls)
        self.assertFalse(_keep_list_only(self.root / "runs" / "AAA111" / "20261118T000000Z"))
        self._assert_next_order_published()

    def test_a_cleanup_refusal_after_a_publish_leaves_the_order_published(self):
        real = batch_local.clean_run_directory
        seen = []

        def clean_run_directory(run_root, order_id, run_timestamp):
            seen.append((run_root, order_id, run_timestamp))
            if order_id == "AAA111":
                raise batch_local.CleanupRefused()
            return real(run_root, order_id, run_timestamp)

        graph = _two_downloadable_orders()
        with mock.patch.object(batch_local, "clean_run_directory", clean_run_directory):
            code, _stdout, stderr = self._run_production(graph)

        self.assertEqual(0, code, stderr)
        self._only_failure(stderr, "batch_cleanup_failed")
        outcome = self._results()["AAA111"]
        self.assertEqual(("published", "batch_cleanup_failed"), (outcome.status.value, outcome.reason.value))
        self.assertIn(("record_published", "AAA111"), self.database.calls)
        self.assertFalse(_keep_list_only(self.root / "runs" / "AAA111" / "20261118T000000Z"))
        runs = self.root.resolve() / "runs"
        self.assertEqual(
            [(runs, "AAA111", "20261118T000000Z"), (runs, "TRC001", "20261118T000001Z")], seen
        )
        rows = {row["order_id"]: row for row in self._batch_report()["orders"]}
        self.assertEqual(("published", "batch_cleanup_failed"), (rows["AAA111"]["load_status"], rows["AAA111"]["reason"]))
        self._assert_next_order_published()

    def test_identical_zip_bytes_for_a_second_order_are_refused_by_the_real_ledger(self):
        # Both orders download the same fixture bytes, so the second order's
        # artifacts insert is a repeat under another order (RESEARCH Pitfall 7).
        store = _FakeAuditStore()
        self.database.ledger = batch.AuditLedger(_shipped_audit_policy(), DB_PASSWORD)
        graph = _two_downloadable_orders()

        with mock.patch.object(audit, "write_transaction", store.write_transaction):
            code, _stdout, stderr = self._run_production(graph)

        self.assertEqual(1, code)
        (failure,) = self._lines(stderr)
        self.assertEqual(
            ("batch_artifact_order_conflict", "TRC001"), (failure["reason"], failure["order_id"])
        )
        sha = hashlib.sha256(FIXTURE.read_bytes()).hexdigest()
        self.assertEqual({sha: "AAA111"}, store.artifacts)  # keeps its first order
        conflicted = [
            record for record in store.transactions
            if record["rolled_back"]
        ]
        self.assertEqual(1, len(conflicted))
        self.assertEqual(
            [("INSERT", "orders"), ("INSERT", "messages"), ("INSERT", "artifacts"), ("SELECT", "artifacts")],
            [(verb, table) for verb, table, _ in conflicted[0]["statements"]],
        )
        run_orders = {params[1]: params for params in store.statements("run_orders")}
        self.assertEqual("published", run_orders["AAA111"][2])
        self.assertEqual(
            ("failed", "batch_artifact_order_conflict", None),
            (run_orders["TRC001"][2], run_orders["TRC001"][3], run_orders["TRC001"][4]),
        )
        # Refused before discovery: no run folder, never staged.
        self.assertFalse((self.root / "runs" / "TRC001").exists())
        self.assertNotIn("TRC001", [c[1] for c in self.database.calls if c[0] == "stage"])
        self.assertEqual(
            ["started", "finished"], [p[1] for p in store.statements("batch_runs")]
        )


class OwnershipHardStopTest(_ProductionCase):
    """BATCH-04, D-125: a target another order owns is refused naming both
    orders, at the read-only preflight (never staged) or at promotion."""

    def _assert_named(self, stderr, targets, reason="pub_target_owned_by_other_order", owner=OTHER_ORDER):
        (failure,) = self._lines(stderr)
        self.assertEqual(reason, failure["reason"])
        self.assertEqual("TRC001", failure["order_id"])
        self.assertEqual(targets[0], failure["target_table"])
        self.assertEqual(owner, failure.get("owner_order_id"))
        outcome = self._results()["TRC001"]
        self.assertEqual(("failed", reason), (outcome.status.value, outcome.reason.value))
        self.assertEqual((targets[0], owner), (outcome.target_table, outcome.owner_order_id))
        self.assertNotIn(("record_published", "TRC001"), self.database.calls)

    def _targets(self):
        (call,) = [c for c in self.database.calls if c[0] == "preflight_ownership"]
        return call[2]

    def test_the_preflight_refusal_names_both_orders_and_nothing_is_staged(self):
        for decision, reason, owner in (
            (audit.OwnershipDecision.OWNED_BY_OTHER_ORDER, "pub_target_owned_by_other_order", OTHER_ORDER),
            (audit.OwnershipDecision.UNOWNED_LIVE, "pub_target_unowned", None),
        ):
            with self.subTest(decision=decision.value):
                self.database = FakeDatabase()
                self.database.ownership_refusal = lambda order_id, targets, d=decision, o=owner: (
                    audit.OwnershipRefused(decision=d, target_table=targets[0], owner_order_id=o)
                )
                shutil.rmtree(self.root / "runs", ignore_errors=True)
                shutil.rmtree(self.artifacts, ignore_errors=True)
                shutil.rmtree(self.root / "reports", ignore_errors=True)
                graph = _FakeGraph([_message("TRC001", TRC001_RECEIVED)])

                code, _stdout, stderr = self._run_production(graph)

                self.assertEqual(1, code)
                self._assert_named(stderr, self._targets(), reason, owner)
                names = self.database.names()
                self.assertNotIn("stage", names)
                self.assertNotIn("publish", names)
                self.assertTrue((self.root / "runs" / "TRC001" / "20261118T000000Z").is_dir())

    def test_the_promotion_guard_refusal_names_both_orders_too(self):
        self.database.publish_errors["TRC001"] = lambda targets: publish.TargetOwnedByOtherOrder(
            target_table=targets[0], owner_order_id=OTHER_ORDER
        )
        graph = _FakeGraph([_message("TRC001", TRC001_RECEIVED)])

        code, _stdout, stderr = self._run_production(graph)

        self.assertEqual(1, code)
        self._assert_named(stderr, self._targets())
        names = self.database.names()
        self.assertLess(names.index("stage"), names.index("publish"))


class RecognitionWiringTest(_ProductionCase):
    """OPS-02, D-159, D-160: the REAL recognise_published over a run folder
    real discovery made; recognised orders and published orders do no work."""

    EARLIER = datetime(2026, 11, 8, 22, 50, 16, tzinfo=timezone.utc)

    def setUp(self):
        super().setUp()
        self.sha = self._place_zip("TRC001")
        run_config = read_mailbox.load_discovery_config(self.config_path)
        step = batch.make_discover_step(
            run_config, clock=lambda: self.EARLIER, event_sink=lambda _event: None
        )
        zip_path = self.artifacts / "Order_TRC001.zip"
        self.earlier = step(
            "TRC001",
            batch_plan.AcquiredZip(
                zip_path, self.sha, zip_path.stat().st_size, _fingerprint("TRC001"),
                "email_download",
            ),
        )
        self.targets = self.earlier.target_tables
        self.before = self._snapshot()

    def _snapshot(self):
        return {
            path.relative_to(self.root): path.stat().st_mtime_ns
            for path in sorted((self.root / "runs").rglob("*"))
            if path.name != ".batch.lock"
        }

    def _resumable(self):
        return publish.PublicationClassification(
            verdict=publish.PublicationVerdict.RESUME,
            cases=(publish.LayerCase.RESUMABLE,) * len(self.targets),
            records=(),
        )

    def test_an_earlier_publication_is_recognised_without_any_load(self):
        self.database.classification = self._resumable()
        self.database.owner_of = {table: "TRC001" for table in self.targets}
        graph = _FakeGraph([_message("TRC001", TRC001_RECEIVED)])

        code, _stdout, stderr = self._run_production(graph)

        self.assertEqual(0, code, stderr)
        outcome = self._results()["TRC001"]
        self.assertEqual(
            ("recognise_published", "recognised", "published_by_earlier_run"),
            (outcome.planned_action.value, outcome.status.value, outcome.reason.value),
        )
        self.assertEqual((self.earlier.run_timestamp, self.targets), (outcome.run_ts, outcome.target_tables))
        self.assertEqual(self.sha, outcome.artifact_sha256)
        self.assertIn(
            ("classify", self.earlier.run_timestamp, self.earlier.manifest_digest, self.targets),
            self.database.calls,
        )
        self.assertIn(("owners", self.targets), self.database.calls)
        self.assertEqual(
            ["lock", "preflight", "begin_run", "verify_reader", "record_recognised",
             "record_order_result", "finish_run"],
            self.database.facade_steps(),
        )
        self.assertIn(("verify_reader", self.targets), self.database.calls)
        # No acquire (no re-fetch, no download), no discover, stage or publish.
        self.assertEqual(1, graph.factory_calls)
        self.assertEqual([], self.sessions)
        self.assertEqual("recognised", self._batch_report()["orders"][0]["load_status"])
        # Review WR-04: the earlier run never cleaned, so its unpacked
        # delivery is removed now; the proof files stay untouched, which is
        # what any later recognition reads.
        run_directory = Path(self.earlier.run_directory).resolve()
        remaining = sorted(path.name for path in run_directory.iterdir())
        self.assertTrue(remaining)
        self.assertTrue(all(batch_local._kept(name) for name in remaining), remaining)
        after = self._snapshot()
        self.assertLess(len(after), len(self.before))
        changed_directories = {
            run_directory.relative_to(self.root.resolve()),
            run_directory.parent.relative_to(self.root.resolve()),
        }
        for path, mtime in after.items():
            if path not in changed_directories:
                self.assertEqual(self.before[path], mtime, path)

    def test_a_recognised_order_whose_cleanup_fails_stays_recognised(self):
        # Review WR-04: the same failure mapping as a loading order.
        self.database.classification = self._resumable()
        self.database.owner_of = {table: "TRC001" for table in self.targets}
        graph = _FakeGraph([_message("TRC001", TRC001_RECEIVED)])

        with mock.patch.object(
            batch_local, "clean_run_directory", side_effect=batch_local.CleanupRefused()
        ):
            code, _stdout, stderr = self._run_production(graph)

        self.assertEqual(0, code, stderr)
        (failure,) = self._lines(stderr)
        self.assertEqual(
            ("batch_cleanup_failed", "TRC001"), (failure["reason"], failure["order_id"])
        )
        outcome = self._results()["TRC001"]
        self.assertEqual(
            ("recognised", "batch_cleanup_failed"),
            (outcome.status.value, outcome.reason.value),
        )
        self.assertEqual(self.before, self._snapshot())

    def test_a_publication_that_is_not_proven_is_loaded_from_the_zip_on_disk(self):
        for classification, owner in (
            (None, "TRC001"),  # PublicationAmbiguous: not recognised
            (self._resumable(), OTHER_ORDER),  # owned by another order
        ):
            with self.subTest(owner=owner, proven=classification is not None):
                self.database = FakeDatabase()
                self.database.classification = classification
                self.database.owner_of = {table: owner for table in self.targets}
                shutil.rmtree(self.root / "reports", ignore_errors=True)
                # Keep the earlier run; drop the one the previous subtest made.
                shutil.rmtree(self.root / "runs" / "TRC001" / "20261118T000000Z", ignore_errors=True)
                graph = _FakeGraph([_message("TRC001", TRC001_RECEIVED)])

                code, _stdout, stderr = self._run_production(graph)

                self.assertEqual(0, code, stderr)
                outcome = self._results()["TRC001"]
                self.assertEqual(
                    ("use_zip_on_disk", "published"),
                    (outcome.planned_action.value, outcome.status.value),
                )
                self.assertNotIn("verify_reader", self.database.names())
                self.assertIn("stage", self.database.names())
                self.assertEqual([], self.sessions)  # the zip on disk, no download

    def test_an_already_published_zip_is_skipped_with_no_step_and_no_recognition(self):
        self.database.published_shas = {"TRC001": {self.sha}}
        self.database.classification = self._resumable()
        graph = _FakeGraph([_message("TRC001", TRC001_RECEIVED)])

        code, _stdout, stderr = self._run_production(graph)

        self.assertEqual(0, code, stderr)
        outcome = self._results()["TRC001"]
        self.assertEqual(
            ("skipped_published", "already_published"),
            (outcome.status.value, outcome.reason.value),
        )
        self.assertIn(("published", "TRC001", self.sha), self.database.calls)
        names = self.database.names()
        for step in ("classify", "owners", "verify_reader", "record_intake",
                     "record_recognised", "preflight_ownership", "stage", "publish",
                     "record_published"):
            self.assertNotIn(step, names)
        self.assertEqual([], self.sessions)
        self.assertEqual(1, graph.factory_calls)
        self.assertEqual(self.before, self._snapshot())


class AuditLedgerTest(unittest.TestCase):
    """OPS-01, RESEARCH Pattern 11 and Pitfall 7: the REAL audit writers run
    against a fake cursor behind a patched ``audit.write_transaction``."""

    RUN_ID = "20261118T000000000000Z"
    RUN_TS = "20261118T000000Z"

    def setUp(self):
        self.store = _FakeAuditStore()
        patcher = mock.patch.object(audit, "write_transaction", self.store.write_transaction)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.policy = _shipped_audit_policy()
        self.ledger = batch.AuditLedger(self.policy, DB_PASSWORD)
        graph = _FakeGraph([_message("TRC001", TRC001_RECEIVED)])
        scan = run_baseline.scan_inventory(
            load_inventory_config(SHIPPED_CONFIG), {}, graph_factory=graph.factory,
            clock=lambda: RUN_TIME,
        )
        (self.row,) = scan.orders
        self.fp = _fingerprint("TRC001")
        self.sha = "e" * 64
        self.acquired = batch_plan.AcquiredZip(
            Path("Order_TRC001.zip"), self.sha, 1234, self.fp, "email_download"
        )
        self.local = batch_plan.LocalZip(
            batch_plan.LocalZipState.OK, sha256=self.sha, message_fingerprint=self.fp,
            byte_count=1234, source="operator_zip",
        )
        self.proof = batch_plan.RecognitionProof("20261108T225016Z", "d" * 64, ("vmadd_address",))

    def _only_transaction(self):
        (record,) = self.store.transactions
        self.assertEqual((self.policy, DB_PASSWORD), (record["policy"], record["password"]))
        return record

    def _delivery(self, origin):
        return [
            ("INSERT", "orders", ("TRC001",)),
            ("INSERT", "messages", (self.fp, "TRC001", "ready_notification", TRC001_RECEIVED)),
            ("INSERT", "artifacts", (self.sha, "TRC001", 1234, origin, self.fp)),
        ]

    def test_intake_writes_order_message_and_artifact_in_one_committed_transaction(self):
        self.ledger.record_intake(self.row, self.acquired)

        record = self._only_transaction()
        self.assertEqual(self._delivery("email_download"), record["statements"])
        self.assertTrue(record["committed"])

    def test_intake_records_the_origin_the_acquired_zip_carries(self):
        supplied = batch_plan.AcquiredZip(
            Path("Order_TRC001.zip"), self.sha, 1234, self.fp, "operator_zip"
        )

        self.ledger.record_intake(self.row, supplied)

        self.assertEqual(self._delivery("operator_zip"), self._only_transaction()["statements"])

    def test_identical_bytes_under_another_order_are_refused_and_rolled_back(self):
        self.store.artifacts[self.sha] = OTHER_ORDER

        with self.assertRaises(batch_plan.StepFailure) as caught:
            self.ledger.record_intake(self.row, self.acquired)

        self.assertIs(ReasonCode.BATCH_ARTIFACT_ORDER_CONFLICT, caught.exception.reason)
        record = self._only_transaction()
        self.assertEqual(
            ("SELECT", "artifacts", (self.sha,)), record["statements"][-1]
        )
        self.assertEqual((False, True), (record["committed"], record["rolled_back"]))
        self.assertEqual({self.sha: OTHER_ORDER}, self.store.artifacts)

    def test_the_same_order_repeating_its_zip_passes(self):
        self.store.artifacts[self.sha] = "TRC001"

        self.ledger.record_intake(self.row, self.acquired)

        self.assertTrue(self._only_transaction()["committed"])

    def test_the_conflict_rule_against_an_enumerated_oracle(self):
        # Oracle, written from RESEARCH Pitfall 7 and Pattern 11 alone: a new
        # hash is recorded; a repeat is accepted only when the existing row
        # already names this order; anything else (another order, or a repeat
        # whose row cannot be read back) refuses, and the transaction rolls back.
        oracle = {
            ("new", None): "accept",
            ("new", "TRC001"): "accept",
            ("new", OTHER_ORDER): "accept",
            ("repeat", None): "refuse",
            ("repeat", "TRC001"): "accept",
            ("repeat", OTHER_ORDER): "refuse",
        }
        writers = {
            "record_intake": lambda: self.ledger.record_intake(self.row, self.acquired),
            "record_recognised": lambda: self.ledger.record_recognised(self.row, self.local, self.proof),
        }
        for (insert, owner), expected in oracle.items():
            for writer, call in writers.items():
                with self.subTest(insert=insert, owner=owner, writer=writer):
                    self.store = _FakeAuditStore()
                    self.store.answers[("INSERT", "artifacts")] = (self.sha,) if insert == "new" else None
                    self.store.answers[("SELECT", "artifacts")] = None if owner is None else (owner,)
                    with mock.patch.object(audit, "write_transaction", self.store.write_transaction):
                        try:
                            call()
                            got = "accept"
                        except batch_plan.StepFailure as error:
                            self.assertIs(ReasonCode.BATCH_ARTIFACT_ORDER_CONFLICT, error.reason)
                            got = "refuse"
                    self.assertEqual(expected, got)
                    (record,) = self.store.transactions
                    self.assertEqual(expected == "accept", record["committed"])
                    self.assertEqual(expected == "refuse", record["rolled_back"])

    def test_record_published_appends_one_published_outcome(self):
        discovered = batch.DiscoveredRun(Path("run"), self.RUN_TS, None, "d" * 64, ("vmadd_address",))

        self.ledger.record_published("TRC001", self.acquired, discovered)

        record = self._only_transaction()
        self.assertEqual(
            [("INSERT", "outcomes", ("TRC001", self.sha, self.RUN_TS, "published", None))],
            record["statements"],
        )
        self.assertTrue(record["committed"])

    def test_record_recognised_writes_the_delivery_and_a_recognised_outcome_together(self):
        self.ledger.record_recognised(self.row, self.local, self.proof)

        record = self._only_transaction()
        self.assertEqual(
            self._delivery("operator_zip")
            + [
                (
                    "INSERT",
                    "outcomes",
                    ("TRC001", self.sha, "20261108T225016Z", "recognised", "published_by_earlier_run"),
                )
            ],
            record["statements"],
        )
        self.assertTrue(record["committed"])

    def test_the_run_orders_row_carries_the_outcome_exactly(self):
        outcome = batch.OrderOutcome(
            order_id="TRC001",
            planned_action=batch_plan.PlannedAction.DOWNLOAD,
            status=batch_plan.OrderRunStatus.FAILED,
            reason=ReasonCode.PUB_TARGET_OWNED_BY_OTHER_ORDER,
            failure=None,
            artifact_sha256=self.sha,
            message_fingerprint=self.fp,
            run_ts=self.RUN_TS,
            target_tables=("vmadd_address",),
            link_age_seconds=86100,
            download_result="downloaded",
            target_table="vmadd_address",
            owner_order_id=OTHER_ORDER,
            review_ack=("a" * 16, "b" * 16),
        )
        bare = batch.OrderOutcome(
            order_id="TRC001",
            planned_action=batch_plan.PlannedAction.WAIT_FOR_ZIP,
            status=batch_plan.OrderRunStatus.WAITING_FOR_ZIP,
            reason=batch_plan.PlanReason.AWAITING_OPERATOR_ZIP,
            failure=None,
        )

        self.ledger.record_order_result(self.RUN_ID, outcome)
        self.ledger.record_order_result(self.RUN_ID, bare)

        self.assertEqual(
            [
                (
                    self.RUN_ID, "TRC001", "failed", "pub_target_owned_by_other_order",
                    self.sha, self.fp, self.RUN_TS, "a" * 16 + "," + "b" * 16,
                    "vmadd_address", OTHER_ORDER, 86100, "downloaded",
                ),
                (
                    self.RUN_ID, "TRC001", "waiting_for_zip", "awaiting_operator_zip",
                    None, None, None, None, None, None, None, None,
                ),
            ],
            self.store.statements("run_orders"),
        )

    def test_begin_and_finish_record_the_two_batch_runs_rows(self):
        self.ledger.begin_run(self.RUN_ID)
        self.ledger.finish_run(
            self.RUN_ID, "completed_with_failures",
            {"order_count": 3, "published_count": 1, "failed_count": 1},
        )

        self.assertEqual(
            [
                (self.RUN_ID, "started", None, None, None, None),
                (self.RUN_ID, "finished", "completed_with_failures", 3, 1, 1),
            ],
            self.store.statements("batch_runs"),
        )

    def test_a_batch_runs_write_failure_is_a_run_failure(self):
        for setup in (
            lambda: setattr(self.store, "enter_error", audit.ConnectionFailed()),
            lambda: self.store.answers.__setitem__(("INSERT", "batch_runs"), None),
        ):
            with self.subTest(setup=setup):
                self.store.enter_error = None
                self.store.answers.clear()
                setup()
                with self.assertRaises(batch_plan.RunFailure) as caught:
                    self.ledger.begin_run(self.RUN_ID)
                self.assertIs(ReasonCode.DB_AUDIT_RECORD_FAILED, caught.exception.reason)
                with self.assertRaises(batch_plan.RunFailure):
                    self.ledger.finish_run(
                        self.RUN_ID, "run_failed",
                        {"order_count": 0, "published_count": 0, "failed_count": 0},
                    )

    def test_an_order_write_failure_keeps_its_own_code(self):
        self.store.enter_error = audit.ConnectionFailed()
        with self.assertRaises(audit.ConnectionFailed):
            self.ledger.record_intake(self.row, self.acquired)
        with self.assertRaises(audit.ConnectionFailed):
            self.ledger.record_order_result(
                self.RUN_ID,
                batch.OrderOutcome("TRC001", batch_plan.PlannedAction.NOT_PROCESSED,
                                   batch_plan.OrderRunStatus.NOT_PROCESSED, None, None),
            )


if __name__ == "__main__":
    unittest.main()
