"""09-01: the batch orchestrator's skeleton, end to end and offline.

No database, no network, no real mailbox: the Inbox is a fake graph, every
database-touching step is a recording fake, and only discovery runs for
real (over a copy of tests/fixtures/Order_TRACER1.zip). Helpers are local
copies of tests/test_run_baseline.py's (no test module imports another).
"""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import shutil
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from pathlib import Path

import read_mailbox
import run_baseline
from vicmap_acquire import batch, batch_plan, download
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


if __name__ == "__main__":
    unittest.main()
