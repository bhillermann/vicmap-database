"""End-to-end tracer for ``run_baseline.py --inventory-only`` (Plan 06-01)."""

from __future__ import annotations

import contextlib
import io
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from pathlib import Path
from unittest import mock

import run_baseline
from vicmap_acquire.evidence import fingerprint
from vicmap_acquire.graph import GraphScanFailed, MessageMetadata
from vicmap_acquire import inventory
from vicmap_acquire.inventory import INVENTORY_CUTOFF_UTC


SENDER = "noreply@datashare.maps.vic.gov.au"
MAILBOX = "automations@vegetationlink.com.au"
AUTH_RESULTS_PASS = (
    "spf=pass smtp.mailfrom=maps.vic.gov.au;"
    "dkim=pass (signature was verified) header.d=maps.vic.gov.au;"
    "dmarc=pass action=none header.from=datashare.maps.vic.gov.au;"
    "compauth=pass reason=100"
)
AUTH_RESULTS_DKIM_FAIL = AUTH_RESULTS_PASS.replace("dkim=pass", "dkim=fail")
REFERENCE_TIME = datetime(2026, 9, 30, 5, 0, tzinfo=timezone.utc)
READY_SUBJECT = "Your DataShare Order {order_id} is ready to download"
SIGNATURE = "ab" * 32


def _config_text(*, lookback_days: int = 15, allowed_order_ids: str = '["OK0VUZ"]') -> str:
    return f"""[mailbox]
address = "{MAILBOX}"
folder = "Inbox"
allowed_senders = ["{SENDER}"]
allowed_order_ids = {allowed_order_ids}
lookback_days = {lookback_days}
allow_order_id_mismatch = false
required_authentication_results = ["dkim", "dmarc", "compauth"]

[download]
allowed_hosts = ["s3.ap-southeast-2.amazonaws.com"]
max_bytes = 10737418240
connect_timeout_seconds = 10
read_timeout_seconds = 60
progress_interval_seconds = 5
max_redirects = 5
fingerprint_hex_chars = 16
output_dir = "artifacts"
allowed_url_prefixes = ["https://s3.ap-southeast-2.amazonaws.com/cl-isd-prd-datashare-s3-delivery/"]

[extraction]
run_dir = "runs"
max_total_bytes = 10737418240
max_member_bytes = 4294967296
max_member_count = 4096
max_compression_ratio = 200

[discovery]
supported_formats = ["OpenFileGDB"]
ogrinfo_timeout_seconds = 60

[database]
host = "127.0.0.1"
port = 5432
dbname = "vicmap"
user = "vicmap_loader"
staging_schema = "vicmap_staging"
publish_schema = "vicmap"
target_srid = 7899
index_columns = ["pfi"]
gt = 20000
connect_timeout_seconds = 10
statement_timeout_seconds = 3600
lock_timeout_seconds = 30
reader_user = "vicmap_reader"

[inventory]
expiry_margin_seconds = 3600
link_retention_days = 7
report_dir = "reports"
"""


def _presigned_url(order_id: str, signed_at: datetime, expires_seconds: int) -> str:
    stamp = signed_at.strftime("%Y%m%dT%H%M%SZ")
    return (
        "https://s3.ap-southeast-2.amazonaws.com/cl-isd-prd-datashare-s3-delivery/"
        f"test/Order_{order_id}.zip"
        "?X-Amz-Algorithm=AWS4-HMAC-SHA256"
        f"&X-Amz-Date={stamp}"
        f"&X-Amz-Expires={expires_seconds}"
        "&X-Amz-SignedHeaders=host"
        f"&X-Amz-Signature={SIGNATURE}"
    )


def _ready_mime(order_id: str, url: str, *, auth_results: str = AUTH_RESULTS_PASS) -> bytes:
    message = EmailMessage()
    message["From"] = SENDER
    message["To"] = MAILBOX
    message["Subject"] = READY_SUBJECT.format(order_id=order_id)
    message["Authentication-Results"] = auth_results
    message.set_content(f"Your order is ready.\n\nDownload: {url}\n")
    return message.as_bytes()


class _FakeGraph:
    """Records the scan cutoff and every MIME fetch; can fail on the Nth fetch."""

    def __init__(self, messages, *, fail_on_fetch: int | None = None):
        # messages: list of (metadata, mime bytes)
        self._metadata = [metadata for metadata, _ in messages]
        self._mime = {metadata.graph_message_id: mime for metadata, mime in messages}
        self._fail_on_fetch = fail_on_fetch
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
        if self._fail_on_fetch is not None and len(self.fetched) == self._fail_on_fetch:
            raise GraphScanFailed()
        return self._mime[graph_message_id]


def _message(graph_id, order_id, received, url, *, auth_results=AUTH_RESULTS_PASS):
    metadata = MessageMetadata(
        graph_message_id=graph_id,
        received_datetime_utc=received,
        sender=SENDER,
        subject=READY_SUBJECT.format(order_id=order_id),
    )
    return metadata, _ready_mime(order_id, url, auth_results=auth_results)


def _three_order_inbox():
    old_signed = datetime(2026, 8, 19, 0, 0, tzinfo=timezone.utc)
    fresh_signed = REFERENCE_TIME - timedelta(hours=1)
    return [
        _message(
            "graph-id-AAA111",
            "AAA111",
            datetime(2026, 9, 30, 4, 0, tzinfo=timezone.utc),
            _presigned_url("AAA111", fresh_signed, 604800),
        ),
        _message(
            "graph-id-BBB222",
            "BBB222",
            datetime(2026, 8, 19, 0, 5, tzinfo=timezone.utc),
            _presigned_url("BBB222", old_signed, 604800),
        ),
        _message(
            "graph-id-CCC333-older",
            "CCC333",
            datetime(2026, 8, 20, 0, 0, tzinfo=timezone.utc),
            _presigned_url("CCC333", old_signed, 604800),
        ),
        _message(
            "graph-id-CCC333-newer",
            "CCC333",
            datetime(2026, 9, 29, 23, 0, tzinfo=timezone.utc),
            _presigned_url("CCC333", fresh_signed, 604800),
        ),
    ]


class InventoryTracerEndToEndTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.config_path = self.root / "vicmap.toml"

    def _write_config(self, **kwargs):
        self.config_path.write_text(_config_text(**kwargs), encoding="utf-8")

    def _run(self, graph, argv=None):
        stdout, stderr = io.StringIO(), io.StringIO()
        if argv is None:
            argv = ["--config", str(self.config_path), "--inventory-only"]
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = run_baseline.main(
                argv,
                graph_factory=graph.factory,
                clock=lambda: REFERENCE_TIME,
                environ={},
            )
        return code, stdout.getvalue(), stderr.getvalue()

    def _report_dirs(self):
        reports = self.root / "reports"
        return sorted(reports.iterdir()) if reports.exists() else []

    def test_three_order_inbox_writes_one_report_and_exits_zero(self):
        self._write_config()
        graph = _FakeGraph(_three_order_inbox())

        code, stdout, _stderr = self._run(graph)

        self.assertEqual(0, code)
        self.assertEqual("", stdout)
        directories = self._report_dirs()
        self.assertEqual(1, len(directories))
        report = json.loads((directories[0] / "inventory.json").read_text("utf-8"))
        self.assertEqual(
            ["AAA111", "BBB222", "CCC333"], [row["order_id"] for row in report["orders"]]
        )
        self.assertEqual(
            ["downloadable", "expired", "downloadable"],
            [row["status"] for row in report["orders"]],
        )
        self.assertEqual(
            fingerprint("graph-id-CCC333-newer", 16),
            report["orders"][2]["selected_message"]["message_fingerprint"],
        )
        self.assertEqual("2026-09-30T05:00:00.000000+00:00", report["scan_reference_time"])
        self.assertEqual(4, report["messages_scanned"])
        self.assertEqual([], report["informational"])

    def test_scan_uses_fixed_cutoff_whatever_the_config_lookback_says(self):
        self._write_config(lookback_days=1, allowed_order_ids='["OK0VUZ"]')
        graph = _FakeGraph(_three_order_inbox())

        code, _stdout, _stderr = self._run(graph)

        self.assertEqual(0, code)
        self.assertEqual([INVENTORY_CUTOFF_UTC], graph.cutoffs)

    def test_download_http_and_database_paths_are_unreachable(self):
        self._write_config()
        graph = _FakeGraph(_three_order_inbox())

        with mock.patch(
            "vicmap_acquire.download.download_artifact", side_effect=AssertionError
        ), mock.patch(
            "requests.Session.request", side_effect=AssertionError
        ), mock.patch("psycopg.connect", side_effect=AssertionError):
            code, _stdout, _stderr = self._run(graph)

        self.assertEqual(0, code)

    def test_auth_failed_message_becomes_informational_and_scan_continues(self):
        self._write_config()
        messages = _three_order_inbox()
        messages.append(
            _message(
                "graph-id-DDD444",
                "DDD444",
                datetime(2026, 9, 30, 3, 0, tzinfo=timezone.utc),
                _presigned_url("DDD444", REFERENCE_TIME - timedelta(hours=2), 604800),
                auth_results=AUTH_RESULTS_DKIM_FAIL,
            )
        )
        graph = _FakeGraph(messages)

        code, _stdout, _stderr = self._run(graph)

        self.assertEqual(0, code)
        report = json.loads(
            (self._report_dirs()[0] / "inventory.json").read_text("utf-8")
        )
        self.assertEqual(
            ["AAA111", "BBB222", "CCC333"], [row["order_id"] for row in report["orders"]]
        )
        self.assertEqual(1, len(report["informational"]))
        row = report["informational"][0]
        self.assertEqual("DDD444", row["order_id"])
        self.assertEqual("origin_unauthenticated", row["reason"])

    def test_graph_failure_during_mime_fetch_exits_one_and_writes_nothing(self):
        self._write_config()
        graph = _FakeGraph(_three_order_inbox(), fail_on_fetch=2)

        code, stdout, stderr = self._run(graph)

        self.assertEqual(1, code)
        self.assertEqual("", stdout)
        lines = [line for line in stderr.splitlines() if line.strip()]
        self.assertEqual(1, len(lines))
        self.assertEqual("graph_scan_failed", json.loads(lines[0])["reason"])
        self.assertEqual([], self._report_dirs())
        self.assertFalse((self.root / "reports").exists() and any((self.root / "reports").iterdir()))

    def test_report_bytes_carry_no_message_id_subject_url_or_signature(self):
        self._write_config()
        graph = _FakeGraph(_three_order_inbox())

        self._run(graph)

        text = (self._report_dirs()[0] / "inventory.json").read_text("utf-8")
        for forbidden in (
            "graph-id-",
            "is ready to download",
            "Your DataShare Order",
            "cl-isd-prd-datashare-s3-delivery",
            "Order_AAA111.zip",
            "X-Amz-",
            SIGNATURE,
            "amazonaws.com",
        ):
            self.assertNotIn(forbidden, text)

    def test_missing_inventory_only_flag_is_refused_before_any_graph_call(self):
        self._write_config()
        graph = _FakeGraph(_three_order_inbox())

        with self.assertRaises(SystemExit) as raised:
            self._run(graph, argv=["--config", str(self.config_path)])

        self.assertEqual(2, raised.exception.code)
        self.assertEqual(0, graph.factory_calls)
        self.assertEqual([], self._report_dirs())


SCAN_TIME = datetime(2026, 11, 2, 5, 0, tzinfo=timezone.utc)


def _unsigned_url(order_id: str) -> str:
    """The real DataShare shape: an unsigned S3 object URL with no query."""

    return (
        "https://s3.ap-southeast-2.amazonaws.com/cl-isd-prd-datashare-s3-delivery/"
        f"test/Order_{order_id}.zip"
    )


class AgeBasedExpiryEndToEndTest(unittest.TestCase):
    """D-107: downloadable/expired comes from received time plus retention."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.config_path = self.root / "vicmap.toml"

    def _report(self, messages, *, retention_days: int = 7) -> dict:
        # A fresh directory per call: the stubbed clock gives every run the
        # same report timestamp.
        self.runs = getattr(self, "runs", 0) + 1
        self.root = Path(self._tmp.name) / f"run{self.runs}"
        self.root.mkdir()
        self.config_path = self.root / "vicmap.toml"
        text = _config_text().replace(
            "link_retention_days = 7", f"link_retention_days = {retention_days}"
        )
        self.config_path.write_text(text, encoding="utf-8")
        graph = _FakeGraph(messages)
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(
            io.StringIO()
        ):
            code = run_baseline.main(
                ["--config", str(self.config_path), "--inventory-only"],
                graph_factory=graph.factory,
                clock=lambda: SCAN_TIME,
                environ={},
            )
        self.assertEqual(0, code)
        (directory,) = sorted((self.root / "reports").iterdir())
        return json.loads((directory / "inventory.json").read_text("utf-8"))

    def _single(self, received, url, **kwargs) -> dict:
        report = self._report([_message("graph-id-AAA111", "AAA111", received, url)], **kwargs)
        (row,) = report["orders"]
        return row

    @staticmethod
    def _stamp(moment: datetime) -> str:
        return moment.isoformat(timespec="microseconds")

    def test_link_received_six_days_ago_is_downloadable(self):
        received = SCAN_TIME - timedelta(days=6)
        row = self._single(received, _unsigned_url("AAA111"))
        self.assertEqual("downloadable", row["status"])
        self.assertEqual(self._stamp(received + timedelta(days=7)), row["link_expires_at"])

    def test_link_received_eight_days_ago_is_expired(self):
        received = SCAN_TIME - timedelta(days=8)
        row = self._single(received, _unsigned_url("AAA111"))
        self.assertEqual("expired", row["status"])
        self.assertEqual(self._stamp(received + timedelta(days=7)), row["link_expires_at"])

    def test_the_margin_boundary_is_exact_to_the_microsecond(self):
        boundary = SCAN_TIME + timedelta(seconds=3600) - timedelta(days=7)
        self.assertEqual(
            "downloadable", self._single(boundary, _unsigned_url("AAA111"))["status"]
        )
        self.assertEqual(
            "expired",
            self._single(boundary - timedelta(microseconds=1), _unsigned_url("AAA111"))[
                "status"
            ],
        )

    def test_configured_retention_reaches_classification(self):
        received = SCAN_TIME - timedelta(days=8)
        self.assertEqual(
            "expired", self._single(received, _unsigned_url("AAA111"))["status"]
        )
        row = self._single(received, _unsigned_url("AAA111"), retention_days=10)
        self.assertEqual("downloadable", row["status"])
        self.assertEqual(self._stamp(received + timedelta(days=10)), row["link_expires_at"])

    def test_signed_expiry_earlier_than_the_estimate_tightens(self):
        received = SCAN_TIME - timedelta(hours=1)
        url = _presigned_url("AAA111", received, 5400)  # signed expiry T + 30 min
        row = self._single(received, url)
        self.assertEqual("expired", row["status"])
        self.assertEqual(
            self._stamp(received + timedelta(seconds=5400)), row["link_expires_at"]
        )

    def test_signed_expiry_later_than_the_estimate_never_extends(self):
        received = SCAN_TIME - timedelta(days=8)
        # Signed one day before the scan for 7 days: expires at T + 6 d.
        url = _presigned_url("AAA111", SCAN_TIME - timedelta(days=1), 604800)
        row = self._single(received, url)
        self.assertEqual("expired", row["status"])
        self.assertEqual(self._stamp(received + timedelta(days=7)), row["link_expires_at"])

    def test_unreadable_query_is_expired_and_reported_unparseable(self):
        received = SCAN_TIME - timedelta(hours=1)
        row = self._single(received, _unsigned_url("AAA111") + "?versionId=abc")
        self.assertEqual("expired", row["status"])
        self.assertEqual("unparseable", row["link_expires_at"])

    def test_inventory_result_records_the_configured_retention(self):
        policy = inventory.InventoryPolicy(
            allowed_senders=(SENDER,),
            required_authentication_results=("dkim", "dmarc", "compauth"),
            allow_order_id_mismatch=False,
            expiry_margin=timedelta(hours=1),
            link_retention=timedelta(days=10),
        )
        graph = _FakeGraph(
            [
                _message(
                    "graph-id-AAA111",
                    "AAA111",
                    SCAN_TIME - timedelta(days=1),
                    _unsigned_url("AAA111"),
                )
            ]
        )
        result = inventory.run_inventory(graph, policy, reference_time=SCAN_TIME)
        self.assertEqual(timedelta(days=10), result.link_retention)

    def test_run_inventory_rejects_a_bad_retention(self):
        for retention in (timedelta(0), timedelta(days=-1), 7, 604800.0, None):
            with self.subTest(retention=retention):
                policy = inventory.InventoryPolicy(
                    allowed_senders=(SENDER,),
                    required_authentication_results=("dkim", "dmarc", "compauth"),
                    allow_order_id_mismatch=False,
                    expiry_margin=timedelta(hours=1),
                    link_retention=retention,
                )
                with self.assertRaises(ValueError):
                    inventory.run_inventory(
                        _FakeGraph([]), policy, reference_time=SCAN_TIME
                    )


if __name__ == "__main__":
    unittest.main()
