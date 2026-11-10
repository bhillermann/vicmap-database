"""End-to-end tests for ``ingest_zip.py`` (Phase 8, operator-supplied zips).

Every test runs offline: the inbox is a fake graph passed through
``graph_factory``, the clock is fixed, ``environ`` is an empty mapping, and
every file lives in a temporary directory. Nothing here reads the real
mailbox, writes into the repository's ``artifacts/``, ``runs/`` or
``reports/``, or touches a database.

The helpers below are local copies of ``tests/test_run_baseline.py``'s,
because no test module in this repository imports another.
"""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import shutil
import tempfile
import unittest
from datetime import datetime, timezone
from email.message import EmailMessage
from pathlib import Path

import discover_order
import ingest_zip
from vicmap_acquire.graph import MessageMetadata


PROJECT_ROOT = Path(__file__).resolve().parent.parent
SHIPPED_CONFIG = PROJECT_ROOT / "vicmap.toml"
FIXTURE_ARCHIVE = Path(__file__).resolve().parent / "fixtures" / "Order_TRACER1.zip"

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

ORDER_ID = "TRC001"
GRAPH_ID = f"graph-id-{ORDER_ID}"
READY_RECEIVED = datetime(2026, 8, 19, 0, 5, tzinfo=timezone.utc)
# 15-day retention (shipped [inventory]) makes the link estimated dead long
# before this instant, and still estimated live at LIVE_TIME.
EXPIRED_TIME = datetime(2026, 11, 10, 0, 0, tzinfo=timezone.utc)
LIVE_TIME = datetime(2026, 8, 20, 0, 0, tzinfo=timezone.utc)


def _config_text(order_id: str) -> str:
    """The shipped vicmap.toml with exactly its allowed_order_ids line changed."""

    shipped = SHIPPED_CONFIG.read_text(encoding="utf-8")
    old_line = 'allowed_order_ids = ["OK0VUZ"]'
    if shipped.count(old_line) != 1:
        raise AssertionError("the shipped allowed_order_ids line is not unique")
    return shipped.replace(old_line, f'allowed_order_ids = ["{order_id}"]')


def _unsigned_url(order_id: str) -> str:
    """The real DataShare shape: an unsigned S3 object URL with no query."""

    return (
        "https://s3.ap-southeast-2.amazonaws.com/cl-isd-prd-datashare-s3-delivery/"
        f"test/Order_{order_id}.zip"
    )


def _ready_mime(order_id: str, url: str, *, auth_results: str = AUTH_RESULTS_PASS) -> bytes:
    message = EmailMessage()
    message["From"] = SENDER
    message["To"] = MAILBOX
    message["Subject"] = READY_SUBJECT.format(order_id=order_id)
    message["Authentication-Results"] = auth_results
    message.set_content(f"Your order is ready.\n\nDownload: {url}\n")
    return message.as_bytes()


def _message(graph_id, order_id, received, url, *, auth_results=AUTH_RESULTS_PASS):
    metadata = MessageMetadata(
        graph_message_id=graph_id,
        received_datetime_utc=received,
        sender=SENDER,
        subject=READY_SUBJECT.format(order_id=order_id),
    )
    return metadata, _ready_mime(order_id, url, auth_results=auth_results)


class _FakeGraph:
    """Records the scan cutoff and every MIME fetch."""

    def __init__(self, messages):
        self._metadata = [metadata for metadata, _ in messages]
        self._mime = {metadata.graph_message_id: mime for metadata, mime in messages}
        self.cutoffs: list[datetime] = []
        self.fetched: list[str] = []
        self.factory_calls = 0

    def factory(self, **kwargs):
        self.factory_calls += 1
        self.factory_kwargs = kwargs
        return self

    def iter_message_metadata(self, cutoff_utc):
        self.cutoffs.append(cutoff_utc)
        yield from self._metadata

    def get_message_mime(self, graph_message_id):
        self.fetched.append(graph_message_id)
        return self._mime[graph_message_id]


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


class _IngestCase(unittest.TestCase):
    def setUp(self):
        config_tmp = tempfile.TemporaryDirectory()
        self.addCleanup(config_tmp.cleanup)
        source_tmp = tempfile.TemporaryDirectory()
        self.addCleanup(source_tmp.cleanup)
        self.root = Path(config_tmp.name)
        self.config_path = self.root / "vicmap.toml"
        self.config_path.write_text(_config_text(ORDER_ID), encoding="utf-8")
        self.source = Path(source_tmp.name) / f"Order_{ORDER_ID}.zip"
        shutil.copyfile(FIXTURE_ARCHIVE, self.source)
        self.source_sha256 = _sha256(self.source)
        self.source_bytes = self.source.read_bytes()

    def _inbox(self):
        return _FakeGraph(
            [_message(GRAPH_ID, ORDER_ID, READY_RECEIVED, _unsigned_url(ORDER_ID))]
        )

    def _run(self, graph, *, clock_time, argv=None):
        stdout, stderr = io.StringIO(), io.StringIO()
        if argv is None:
            argv = [
                "--config",
                str(self.config_path),
                "--order",
                ORDER_ID,
                "--file",
                str(self.source),
            ]
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = ingest_zip.main(
                argv,
                graph_factory=graph.factory,
                clock=lambda: clock_time,
                environ={},
            )
        return code, stdout.getvalue(), stderr.getvalue()

    @staticmethod
    def _single_line(text):
        lines = text.splitlines()
        assert len(lines) == 1, lines
        return json.loads(lines[0])


class IngestFileTracerTest(_IngestCase):
    """D-134/D-139/D-143: --file through one scan to a discoverable artifact."""

    def test_expired_order_zip_is_ingested_then_discovered(self):
        graph = self._inbox()

        code, stdout, stderr = self._run(graph, clock_time=EXPIRED_TIME)

        self.assertEqual(0, code, stderr)
        self.assertEqual("", stderr)
        event = self._single_line(stdout)
        expected_fingerprint = hashlib.sha256(GRAPH_ID.encode("utf-8")).hexdigest()[:16]
        self.assertEqual(
            {
                "event": "operator_zip_ingested",
                "order_id": ORDER_ID,
                "byte_count": len(self.source_bytes),
                "sha256": self.source_sha256,
                "message_fingerprint": expected_fingerprint,
                "supplied_at": "2026-11-10T00:00:00.000000+00:00",
                "source": "operator_zip",
                "intake": "file",
                "archived_existing": False,
            },
            event,
        )
        self.assertNotIn("drop_file_removed", event)

        artifacts = self.root / "artifacts"
        artifact = artifacts / f"Order_{ORDER_ID}.zip"
        self.assertEqual(self.source_bytes, artifact.read_bytes())
        self.assertTrue(self.source.exists())
        self.assertEqual(self.source_sha256, _sha256(self.source))
        sidecar = json.loads(
            (artifacts / f"Order_{ORDER_ID}.provenance.json").read_text("utf-8")
        )
        self.assertEqual(
            {
                "byte_count": len(self.source_bytes),
                "message_fingerprint": expected_fingerprint,
                "order_id": ORDER_ID,
                "sha256": self.source_sha256,
                "source": "operator_zip",
                "supplied_at": "2026-11-10T00:00:00.000000+00:00",
            },
            sidecar,
        )
        self.assertEqual([], list(artifacts.glob(".vicmap-download-*.part")))
        self.assertEqual(1, graph.factory_calls)

        discover_stdout, discover_stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(discover_stdout), contextlib.redirect_stderr(
            discover_stderr
        ):
            discover_code = discover_order.main(["--config", str(self.config_path)])
        self.assertEqual(0, discover_code, discover_stderr.getvalue())
        discover_events = [
            json.loads(line) for line in discover_stdout.getvalue().splitlines()
        ]
        self.assertIn("manifest_completed", [e.get("event") for e in discover_events])
        manifests = list((self.root / "runs" / ORDER_ID).glob("*/manifest.json"))
        self.assertEqual(1, len(manifests))
        provenance = json.loads(manifests[0].read_text("utf-8"))["provenance"]
        self.assertEqual(event["message_fingerprint"], provenance["message_fingerprint"])
        self.assertEqual(event["sha256"], provenance["artifact_sha256"])
        self.assertEqual(event["byte_count"], provenance["artifact_byte_count"])

    def test_downloadable_order_is_refused_and_nothing_is_written(self):
        graph = self._inbox()

        code, stdout, stderr = self._run(graph, clock_time=LIVE_TIME)

        self.assertEqual(1, code)
        self.assertEqual("", stdout)
        self.assertEqual(
            {
                "event": "failure",
                "stage": "zip_intake",
                "reason": "zip_order_downloadable",
                "hint": "download_it_with_read_mailbox_while_the_link_is_estimated_live",
                "order_id": ORDER_ID,
            },
            self._single_line(stderr),
        )
        artifacts = self.root / "artifacts"
        leftovers = (
            [p.name for p in artifacts.iterdir() if p.name.startswith(f"Order_{ORDER_ID}")]
            if artifacts.exists()
            else []
        )
        self.assertEqual([], leftovers)
        self.assertEqual(self.source_bytes, self.source.read_bytes())
        self.assertEqual(1, graph.factory_calls)


if __name__ == "__main__":
    unittest.main()
