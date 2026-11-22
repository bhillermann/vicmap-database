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
import shutil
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

    def factory(self, **_kwargs):
        self.factory_calls += 1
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

    def begin_run(self, run_id):
        self.calls.append(("begin_run", run_id))

    def record_intake(self, row, acquired):
        self.calls.append(("record_intake", row.order_id))

    def record_published(self, order_id, acquired, discovered):
        self.calls.append(("record_published", order_id))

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
                "stage",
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
        alive = iter([None])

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
        self.assertFalse((self.root / "reports").exists())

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
        # One scan plus one re-fetch of the selected ready mail.
        self.assertEqual(2, graph.factory_calls)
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


if __name__ == "__main__":
    unittest.main()
