"""End-to-end tracer for ``run_baseline.py --inventory-only`` (Plan 06-01)."""

from __future__ import annotations

import ast
import contextlib
import dataclasses
import io
import json
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from pathlib import Path
from unittest import mock
from urllib.parse import quote

import run_baseline
from vicmap_acquire.evidence import fingerprint
from vicmap_acquire.graph import (
    GraphAuthenticationFailed,
    GraphScanFailed,
    MailboxAccessFailed,
    MessageMetadata,
)
from vicmap_acquire.report import (
    InventoryReportWriteFailed,
    REPORT_FILENAME,
    report_directory_name,
)
from vicmap_acquire import inventory
from vicmap_acquire.inventory import INVENTORY_CUTOFF_UTC


SENDER = "noreply@datashare.maps.vic.gov.au"
MAILBOX = "automations@vegetationlink.com.au"
# D-112: these fixtures carry the trusted authserv-id shape. A legacy-shape
# header (no authserv-id) would count just the same on any of their dates, as
# there is no date cutoff; test_a_live_legacy_shape_header_authenticates_end_to_end
# pins that through the CLI.
AUTH_RESULTS_PASS = (
    "mx.microsoft.com 1; "
    "spf=pass smtp.mailfrom=maps.vic.gov.au;"
    "dkim=pass (signature was verified) header.d=maps.vic.gov.au;"
    "dmarc=pass action=none header.from=datashare.maps.vic.gov.au;"
    "compauth=pass reason=100"
)
AUTH_RESULTS_DKIM_FAIL = AUTH_RESULTS_PASS.replace("dkim=pass", "dkim=fail")
REFERENCE_TIME = datetime(2026, 9, 30, 5, 0, tzinfo=timezone.utc)
READY_SUBJECT = "Your DataShare Order {order_id} is ready to download"
SIGNATURE = "ab" * 32
ALLOWED_HOSTS = ("s3.ap-southeast-2.amazonaws.com",)
ALLOWED_URL_PREFIXES = (
    "https://s3.ap-southeast-2.amazonaws.com/cl-isd-prd-datashare-s3-delivery/",
)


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
        directories = self._report_dirs()
        self.assertEqual(1, len(directories))
        self.assertEqual(
            [directories[0].name],
            [json.loads(line)["report_directory"] for line in stdout.splitlines()],
        )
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

        # Review WR-07: read_mailbox binds its own download_artifact name.
        with mock.patch(
            "vicmap_acquire.download.download_artifact", side_effect=AssertionError
        ), mock.patch(
            "read_mailbox.download_artifact", side_effect=AssertionError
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

    def test_an_empty_mime_body_exits_one_and_writes_nothing(self):
        # D-102 (review WR-04): an empty fetch aborts like any failed fetch.
        self._write_config()
        graph = _FakeGraph(_three_order_inbox())
        graph._mime["graph-id-AAA111"] = b""

        code, stdout, stderr = self._run(graph)

        self.assertEqual(1, code)
        self.assertEqual("", stdout)
        lines = [line for line in stderr.splitlines() if line.strip()]
        self.assertEqual(1, len(lines))
        self.assertEqual("graph_scan_failed", json.loads(lines[0])["reason"])
        self.assertEqual([], self._report_dirs())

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

    def test_missing_inventory_only_flag_takes_the_batch_path_not_the_inventory(self):
        # 09-08: no flag is the real batch, which needs both passwords before
        # any graph call; it never silently falls back to the inventory.
        self._write_config()
        graph = _FakeGraph(_three_order_inbox())

        code, stdout, stderr = self._run(
            graph, argv=["--config", str(self.config_path)]
        )

        self.assertEqual(1, code)
        self.assertEqual("", stdout)
        self.assertEqual("config_invalid", json.loads(stderr.strip())["reason"])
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
            allowed_hosts=ALLOWED_HOSTS,
            allowed_url_prefixes=ALLOWED_URL_PREFIXES,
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
                    allowed_hosts=ALLOWED_HOSTS,
                    allowed_url_prefixes=ALLOWED_URL_PREFIXES,
                )
                with self.assertRaises(ValueError):
                    inventory.run_inventory(
                        _FakeGraph([]), policy, reference_time=SCAN_TIME
                    )


# --------------------------------------------------------------------------
# Plan 06-06: the final CLI contract, INV-06 enforcement and end-to-end
# redaction. The header, subject and link shapes below are the real ones
# (D-105, D-106, D-107, D-108) and are re-declared here on purpose.
# --------------------------------------------------------------------------

UNTRUSTED_SENDER = "gis.helpdesk@deeca.vic.gov.au"
_AUTH_BODY = (
    "spf=pass (sender IP is 192.0.2.10) smtp.mailfrom=datashare.maps.vic.gov.au; "
    "dkim=pass (signature was verified) header.d=datashare.maps.vic.gov.au;"
    "dmarc=pass action=none header.from=datashare.maps.vic.gov.au;"
    "compauth=pass reason=100"
)
TRUSTED_AUTH = "mx.microsoft.com 1; " + _AUTH_BODY
# D-112: the legacy shape seen on genuine mail at 2026-11-04 ~01:36Z, four
# seconds after a trusted-shape one; the old D-111 cutoff rejected it.
LIVE_LEGACY_AUTH = (
    "spf=pass (sender IP is 192.0.2.1) smtp.mailfrom=em418246.datashare.maps.vic.gov.au; "
    "dkim=pass (signature was verified) header.d=datashare.maps.vic.gov.au;"
    "dmarc=pass action=none header.from=datashare.maps.vic.gov.au;"
    "compauth=pass reason=100"
)
READY_HASH_SUBJECT = "Your order #{order_id} is ready to download"
CONFIRMATION_SUBJECT = "Your DataShare Order {order_id} is confirmed"
ISSUE_SUBJECT = "There was an issue with your DataShare Order {order_id}"
DEECA_SUBJECT = "OFFICIAL: DataShare Order ID: {first} and {second} Cancelled"
CANARY_SIGNATURE = "deadbeef" * 8
RUN_TIME = datetime(2026, 11, 2, 5, 0, 0, 123456, tzinfo=timezone.utc)
FORBIDDEN_TEXT = ("CANARY", "safelinks", "amazonaws", "X-Amz", "cl-isd-prd")


def _canary_url(order_id: str, tag: str) -> str:
    return (
        "https://s3.ap-southeast-2.amazonaws.com/cl-isd-prd-datashare-s3-delivery/"
        f"CANARY-PATH-{tag}/Order_{order_id}.zip"
    )


def _safelinks_wrapper(wrapped: str) -> str:
    return (
        "https://aus01.safelinks.protection.outlook.com/?url="
        + quote(wrapped, safe="")
        + "&data=05%7C02%7CCANARY-SAFELINK-DATA&sdata=CANARY-SAFELINK-SDATA&reserved=0"
    )


def _mime(subject: str, body: str, *, sender: str = SENDER, auth: str = TRUSTED_AUTH):
    message = EmailMessage()
    message["From"] = sender
    message["To"] = MAILBOX
    message["Subject"] = subject
    message["Authentication-Results"] = auth
    message.set_content(body)
    return message.as_bytes()


def _entry(graph_id, subject, received, body, *, sender=SENDER, auth=TRUSTED_AUTH):
    metadata = MessageMetadata(
        graph_message_id=graph_id,
        received_datetime_utc=received,
        sender=sender,
        subject=subject,
    )
    return metadata, _mime(subject, body, sender=sender, auth=auth)


def _ready_entry(graph_id, order_id, received, url, *, template=READY_SUBJECT):
    return _entry(
        graph_id,
        template.format(order_id=order_id),
        received,
        f"CANARY-BODY-{order_id}\n\nDownload: {url}\n",
    )


def _mixed_inbox(now: datetime = RUN_TIME):
    """Downloadable, expired, order-issue, confirmation-only, Safe Links and DEECA."""

    return [
        _ready_entry("CANARY-ID-001", "DWN001", now - timedelta(days=1), _canary_url("DWN001", "1")),
        _ready_entry(
            "CANARY-ID-002",
            "DWN002",
            now - timedelta(hours=2),
            _presigned_url_with("DWN002", now - timedelta(hours=2), 604800, CANARY_SIGNATURE),
            template=READY_HASH_SUBJECT,
        ),
        _ready_entry("CANARY-ID-003", "EXP001", now - timedelta(days=30), _canary_url("EXP001", "3")),
        _entry(
            "CANARY-ID-004",
            CONFIRMATION_SUBJECT.format(order_id="EXP002"),
            now - timedelta(days=21),
            "CANARY-BODY-confirmation\n",
        ),
        _ready_entry("CANARY-ID-005", "EXP002", now - timedelta(days=20), _canary_url("EXP002", "5")),
        _ready_entry("CANARY-ID-006", "ISS001", now - timedelta(days=3), _canary_url("ISS001", "6")),
        _entry(
            "CANARY-ID-007",
            ISSUE_SUBJECT.format(order_id="ISS001"),
            now - timedelta(days=2),
            "CANARY-BODY-issue\n",
        ),
        _entry(
            "CANARY-ID-008",
            CONFIRMATION_SUBJECT.format(order_id="CNF001"),
            now - timedelta(days=4),
            "CANARY-BODY-confirmation\n",
        ),
        _ready_entry(
            "CANARY-ID-009",
            "SAF001",
            now - timedelta(days=40),
            _safelinks_wrapper(_canary_url("SAF001", "SAFELINK-9")),
        ),
        _entry(
            "CANARY-ID-010",
            DEECA_SUBJECT.format(first="DEE001", second="DEE002"),
            now - timedelta(days=5),
            "CANARY-BODY-deeca\n",
            sender=UNTRUSTED_SENDER,
            auth=AUTH_RESULTS_PASS,
        ),
        # Unrecognised subjects are counted and never fetched or reported.
        _entry(
            "CANARY-ID-011",
            "RE: CANARY-SUBJECT-trusted",
            now - timedelta(days=6),
            "CANARY-BODY-reply\n",
        ),
        _entry(
            "CANARY-ID-012",
            "Your verification code CANARY-SUBJECT-untrusted",
            now - timedelta(days=7),
            "CANARY-BODY-code\n",
            sender=UNTRUSTED_SENDER,
            auth=AUTH_RESULTS_PASS,
        ),
    ]


def _presigned_url_with(order_id, signed_at, expires_seconds, signature):
    return _presigned_url(order_id, signed_at, expires_seconds).replace(SIGNATURE, signature)


class _CliCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.config_path = self.root / "vicmap.toml"
        self.config_path.write_text(_config_text(), encoding="utf-8")

    def _run(self, graph_factory, *, argv=None, clock=None):
        stdout, stderr = io.StringIO(), io.StringIO()
        if argv is None:
            argv = ["--config", str(self.config_path), "--inventory-only"]
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = run_baseline.main(
                argv,
                graph_factory=graph_factory,
                clock=clock or (lambda: RUN_TIME),
                environ={},
            )
        return code, stdout.getvalue(), stderr.getvalue()

    def _report_dirs(self):
        reports = self.root / "reports"
        return sorted(reports.iterdir()) if reports.exists() else []

    @staticmethod
    def _single_line(text):
        lines = [line for line in text.splitlines() if line.strip()]
        assert len(lines) == 1, lines
        return json.loads(lines[0])


def _raising_factory(**_kwargs):
    raise AssertionError("the graph factory must not be called")


class ScanInventoryExtractionTest(unittest.TestCase):
    """D-139: scan_inventory is the report-free, single-scan building block
    ingest_zip.py uses as fresh evidence; run_inventory_only delegates to it."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.config_path = self.root / "vicmap.toml"
        self.config_path.write_text(_config_text(), encoding="utf-8")
        self.config = run_baseline.load_inventory_config(self.config_path)
        self.clock_calls = 0

    def _clock(self):
        self.clock_calls += 1
        return REFERENCE_TIME

    def test_scan_inventory_matches_the_report_and_writes_nothing(self):
        environ = {}
        graph = _FakeGraph(_three_order_inbox())

        result = run_baseline.scan_inventory(
            self.config, environ, graph_factory=graph.factory, clock=self._clock
        )

        self.assertIsInstance(result, inventory.InventoryResult)
        self.assertEqual(REFERENCE_TIME, result.reference_time)
        self.assertFalse(self.config.report_root.exists())
        self.assertEqual(1, self.clock_calls)
        self.assertEqual(1, graph.factory_calls)
        self.assertEqual(
            {"credentials": environ, "mailbox_address": MAILBOX, "folder_name": "Inbox"},
            graph.factory_kwargs,
        )
        self.assertIs(environ, graph.factory_kwargs["credentials"])
        scanned = {row.order_id: row.status.value for row in result.orders}

        report_graph = _FakeGraph(_three_order_inbox())
        run_baseline.run_inventory_only(
            self.config, {}, graph_factory=report_graph.factory, clock=lambda: REFERENCE_TIME
        )
        (report_dir,) = sorted(self.config.report_root.iterdir())
        report = json.loads((report_dir / REPORT_FILENAME).read_text("utf-8"))
        reported = {row["order_id"]: row["status"] for row in report["orders"]}
        self.assertEqual(reported, scanned)
        self.assertEqual(
            {"AAA111": "downloadable", "BBB222": "expired", "CCC333": "downloadable"},
            scanned,
        )

    def test_an_invalid_config_fails_before_the_graph_is_built(self):
        config = dataclasses.replace(self.config, folder="Archive")

        with self.assertRaises(run_baseline.AcquisitionFailure) as caught:
            run_baseline.scan_inventory(
                config, {}, graph_factory=_raising_factory, clock=self._clock
            )

        self.assertEqual("config_invalid", caught.exception.code)
        self.assertEqual(0, self.clock_calls)
        self.assertFalse(self.config.report_root.exists())

    def test_run_inventory_only_calls_scan_inventory_exactly_once(self):
        real = run_baseline.scan_inventory
        calls = []

        def counting(*args, **kwargs):
            calls.append(kwargs)
            return real(*args, **kwargs)

        graph = _FakeGraph(_three_order_inbox())
        with mock.patch.object(run_baseline, "scan_inventory", counting):
            outcome = run_baseline.run_inventory_only(
                self.config, {}, graph_factory=graph.factory, clock=self._clock
            )

        self.assertEqual(1, len(calls))
        self.assertEqual(graph.factory, calls[0]["graph_factory"])
        self.assertEqual(1, self.clock_calls)
        self.assertEqual(1, graph.factory_calls)
        self.assertEqual(REFERENCE_TIME, outcome.scan_reference_time)
        self.assertEqual(report_directory_name(REFERENCE_TIME), outcome.report_path.parent.name)


class InventoryOnlyCliContractTest(_CliCase):
    def test_mixed_inbox_exits_zero_with_one_success_event_that_matches_the_report(self):
        graph = _FakeGraph(_mixed_inbox())

        code, stdout, stderr = self._run(graph.factory)

        self.assertEqual(0, code)
        self.assertEqual("", stderr)
        event = self._single_line(stdout)
        (directory,) = self._report_dirs()
        report = json.loads((directory / REPORT_FILENAME).read_text("utf-8"))
        self.assertEqual(
            {
                "event",
                "report_directory",
                "report_file",
                "order_count",
                "operator_action_count",
                "informational_count",
                "scan_reference_time",
            },
            set(event),
        )
        self.assertEqual("inventory_report_written", event["event"])
        self.assertEqual(directory.name, event["report_directory"])
        self.assertEqual("inventory.json", event["report_file"])
        self.assertEqual(report["totals"]["orders"], event["order_count"])
        self.assertEqual(report["totals"]["operator_actions"], event["operator_action_count"])
        self.assertEqual(report["totals"]["informational"], event["informational_count"])
        self.assertEqual(len(report["orders"]), event["order_count"])
        self.assertEqual(len(report["operator_actions"]), event["operator_action_count"])
        self.assertEqual(len(report["informational"]), event["informational_count"])
        # Both DEECA references count, one per named order (D-105).
        self.assertEqual(2, event["informational_count"])
        self.assertEqual(report["scan_reference_time"], event["scan_reference_time"])

    def test_mixed_inbox_classifies_every_state(self):
        graph = _FakeGraph(_mixed_inbox())
        self._run(graph.factory)

        (directory,) = self._report_dirs()
        report = json.loads((directory / REPORT_FILENAME).read_text("utf-8"))
        statuses = {row["order_id"]: row["status"] for row in report["orders"]}
        self.assertEqual(
            {
                "CNF001": "no_ready_notification",
                "DWN001": "downloadable",
                "DWN002": "downloadable",
                "EXP001": "expired",
                "EXP002": "expired",
                "ISS001": "order_issue",
                "SAF001": "no_ready_notification",
            },
            statuses,
        )
        saf = next(row for row in report["orders"] if row["order_id"] == "SAF001")
        self.assertEqual(["candidate_ambiguous"], [a["reason"] for a in saf["anomalies"]])
        self.assertEqual(
            [("DEE001", "untrusted_sender"), ("DEE002", "untrusted_sender")],
            [(row["order_id"], row["reason"]) for row in report["informational"]],
        )
        self.assertEqual(12, report["messages_scanned"])
        # Review WR-05: the trusted "RE:" reply is counted, never described.
        self.assertEqual(1, report["totals"]["allowlisted_unrecognised_subject"])

    def test_a_live_legacy_shape_header_authenticates_end_to_end(self):
        # D-112: the live 2026-11-04 pair, trusted shape then legacy shape
        # four seconds later. Both orders are downloadable; nothing is
        # reported as origin_unauthenticated.
        live = datetime(2026, 11, 4, 1, 36, 0, tzinfo=timezone.utc)
        graph = _FakeGraph(
            [
                _entry(
                    "CANARY-ID-TRS",
                    READY_SUBJECT.format(order_id="TRS001"),
                    live,
                    f"Download: {_canary_url('TRS001', 'T')}\n",
                ),
                _entry(
                    "CANARY-ID-LGC",
                    READY_SUBJECT.format(order_id="LGC001"),
                    live + timedelta(seconds=4),
                    f"Download: {_canary_url('LGC001', 'L')}\n",
                    auth=LIVE_LEGACY_AUTH,
                ),
            ]
        )

        code, _stdout, stderr = self._run(
            graph.factory, clock=lambda: live + timedelta(minutes=10)
        )

        self.assertEqual(0, code)
        self.assertEqual("", stderr)
        (directory,) = self._report_dirs()
        report = json.loads((directory / REPORT_FILENAME).read_text("utf-8"))
        self.assertEqual(
            {"LGC001": "downloadable", "TRS001": "downloadable"},
            {row["order_id"]: row["status"] for row in report["orders"]},
        )
        self.assertEqual([], report["informational"])

    def test_every_order_needing_action_still_exits_zero(self):
        old = RUN_TIME - timedelta(days=60)
        messages = [
            _ready_entry(f"graph-id-{index}", f"OLD00{index}", old, _unsigned_url(f"OLD00{index}"))
            for index in range(1, 4)
        ]
        graph = _FakeGraph(messages)

        code, stdout, stderr = self._run(graph.factory)

        self.assertEqual(0, code)
        self.assertEqual("", stderr)
        event = self._single_line(stdout)
        self.assertEqual(3, event["order_count"])
        self.assertEqual(3, event["operator_action_count"])
        report = json.loads((self._report_dirs()[0] / REPORT_FILENAME).read_text("utf-8"))
        self.assertEqual({"expired"}, {row["status"] for row in report["orders"]})

    def test_empty_inbox_exits_zero_with_an_empty_report(self):
        graph = _FakeGraph([])

        code, stdout, stderr = self._run(graph.factory)

        self.assertEqual(0, code)
        self.assertEqual("", stderr)
        event = self._single_line(stdout)
        self.assertEqual(
            (0, 0, 0),
            (event["order_count"], event["operator_action_count"], event["informational_count"]),
        )
        report = json.loads((self._report_dirs()[0] / REPORT_FILENAME).read_text("utf-8"))
        self.assertEqual(([], [], []), (report["orders"], report["operator_actions"], report["informational"]))

    def test_the_clock_is_read_exactly_once_and_feeds_report_event_and_directory(self):
        readings = []

        def clock():
            readings.append(1)
            if len(readings) > 1:
                raise AssertionError("the clock was read more than once")
            return RUN_TIME

        graph = _FakeGraph(_mixed_inbox())
        code, stdout, _stderr = self._run(graph.factory, clock=clock)

        self.assertEqual(0, code)
        self.assertEqual(1, len(readings))
        stamp = RUN_TIME.isoformat(timespec="microseconds")
        event = self._single_line(stdout)
        (directory,) = self._report_dirs()
        report = json.loads((directory / REPORT_FILENAME).read_text("utf-8"))
        self.assertEqual(stamp, report["scan_reference_time"])
        self.assertEqual(stamp, event["scan_reference_time"])
        self.assertEqual(report_directory_name(RUN_TIME), directory.name)
        self.assertEqual(directory.name, event["report_directory"])

    def _assert_fetch_failure(self, code, stdout, stderr, reason):
        self.assertEqual(1, code)
        self.assertEqual("", stdout)
        self.assertEqual(reason, self._single_line(stderr)["reason"])
        self.assertEqual([], self._report_dirs())
        self.assertFalse((self.root / "reports").exists())

    def test_graph_authentication_failure_exits_one_and_writes_nothing(self):
        def factory(**_kwargs):
            raise GraphAuthenticationFailed()

        self._assert_fetch_failure(*self._run(factory), "graph_auth_failed")

    def test_mailbox_access_failure_exits_one_and_writes_nothing(self):
        class Denied(_FakeGraph):
            def iter_message_metadata(self, cutoff_utc):
                raise MailboxAccessFailed()
                yield  # pragma: no cover

        self._assert_fetch_failure(
            *self._run(Denied(_mixed_inbox()).factory), "mailbox_access_failed"
        )

    def test_scan_failure_on_the_second_mime_fetch_exits_one_and_writes_nothing(self):
        graph = _FakeGraph(_mixed_inbox(), fail_on_fetch=2)

        self._assert_fetch_failure(*self._run(graph.factory), "graph_scan_failed")
        self.assertEqual(2, len(graph.fetched))

    def test_report_write_failure_exits_one_with_the_registered_reason(self):
        graph = _FakeGraph(_mixed_inbox())

        with mock.patch.object(
            run_baseline, "write_inventory_report", side_effect=InventoryReportWriteFailed()
        ):
            code, stdout, stderr = self._run(graph.factory)

        self.assertEqual(1, code)
        self.assertEqual("", stdout)
        self.assertEqual(
            {
                "event": "failure",
                "hint": "review_the_report_directory_then_rerun_inventory",
                "reason": "inventory_report_write_failed",
                "stage": "inventory_report",
            },
            self._single_line(stderr),
        )
        self.assertEqual([], list(self.root.rglob("inventory.json")))

    def test_a_real_write_collision_is_a_report_write_failure(self):
        # An existing directory with this run's name makes the exclusive mkdir
        # fail inside the real writer: no mocks, no overwrite.
        existing = self.root / "reports" / report_directory_name(RUN_TIME)
        existing.mkdir(parents=True)
        graph = _FakeGraph(_mixed_inbox())

        code, stdout, stderr = self._run(graph.factory)

        self.assertEqual(1, code)
        self.assertEqual("", stdout)
        self.assertEqual("inventory_report_write_failed", self._single_line(stderr)["reason"])
        self.assertEqual([], list(self.root.rglob("inventory.json")))
        self.assertEqual([existing], self._report_dirs())

    def test_an_invalid_config_exits_one_before_any_graph_is_built(self):
        for missing in (
            "expiry_margin_seconds = 3600\n",
            "link_retention_days = 7\n",
            'report_dir = "reports"\n',
        ):
            with self.subTest(missing=missing.split(" ")[0]):
                self.config_path.write_text(
                    _config_text().replace(missing, ""), encoding="utf-8"
                )
                code, stdout, stderr = self._run(_raising_factory)

                self.assertEqual(1, code)
                self.assertEqual("", stdout)
                self.assertEqual("config_invalid", self._single_line(stderr)["reason"])
                self.assertFalse((self.root / "reports").exists())

    def test_an_unexpected_exception_is_internal_failure(self):
        graph = _FakeGraph(_mixed_inbox())
        with mock.patch.object(
            run_baseline, "run_inventory", side_effect=RuntimeError("CANARY-LEAK-oops")
        ):
            code, stdout, stderr = self._run(graph.factory)

        self.assertEqual(1, code)
        self.assertEqual("", stdout)
        self.assertEqual("internal_failure", self._single_line(stderr)["reason"])
        self.assertNotIn("CANARY", stderr)

    def test_configured_retention_and_trusted_ids_still_reach_the_policy(self):
        graph = _FakeGraph([])
        captured = {}
        real = run_baseline.InventoryPolicy

        def spy(**kwargs):
            captured.update(kwargs)
            return real(**kwargs)

        with mock.patch.object(run_baseline, "InventoryPolicy", side_effect=spy):
            code, _stdout, _stderr = self._run(graph.factory)

        self.assertEqual(0, code)
        self.assertEqual(timedelta(days=7), captured["link_retention"])
        self.assertEqual(("mx.microsoft.com",), captured["trusted_authserv_ids"])

    def test_the_flag_is_optional_in_argparse(self):
        tree = ast.parse(Path(run_baseline.__file__).read_text(encoding="utf-8"))
        calls = [
            node
            for node in ast.walk(tree)
            if isinstance(node, ast.Call)
            and any(isinstance(a, ast.Constant) and a.value == "--inventory-only" for a in node.args)
        ]
        self.assertEqual(1, len(calls))
        self.assertTrue(all(k.arg != "required" for k in calls[0].keywords))


_FORBIDDEN_MODULES = (
    "read_mailbox",
    "vicmap_acquire.download",
    "vicmap_acquire.staging",
    "vicmap_acquire.publish",
    "vicmap_acquire.extraction",
    "vicmap_acquire.discovery",
    "vicmap_acquire.manifest",
    "psycopg",
    "requests",
    "subprocess",
)
_INVENTORY_PATHS = (
    "run_baseline.py",
    "vicmap_acquire/inventory.py",
    "vicmap_acquire/report.py",
    "vicmap_acquire/subjects.py",
    "vicmap_acquire/expiry.py",
    "vicmap_acquire/url_policy.py",
    "vicmap_acquire/config.py",
)
# Review WR-07: what importing run_baseline loads, transitively. "requests" is
# not here: O365, the Graph SDK graph.py needs to read mail, imports it. The
# runtime tripwire on requests.Session.request covers that path instead.
_TRANSITIVELY_FORBIDDEN = tuple(m for m in _FORBIDDEN_MODULES if m != "requests")


def _modules_loaded_by(module: str) -> set[str]:
    """Import ``module`` in a fresh isolated interpreter; return sys.modules."""

    project = Path(run_baseline.__file__).resolve().parent
    probe = (
        "import sys; sys.path.insert(0, sys.argv[1]); "
        f"import {module}; print('\\n'.join(sorted(sys.modules)))"
    )
    completed = subprocess.run(
        [sys.executable, "-I", "-c", probe, str(project)],
        capture_output=True,
        text=True,
        check=True,
        timeout=120,
    )
    return set(completed.stdout.split())


def _imported_modules(path: Path) -> set[str]:
    modules: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            modules.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            modules.add(base)
            # "from vicmap_acquire import download" imports a submodule too.
            modules.update(f"{base}.{alias.name}" for alias in node.names)
    return modules


class BatchCliFlagTest(_CliCase):
    """09-01: the batch flags (D-157). Since 09-08 a batch invocation with no
    injected runtime builds the production runtime (D-98's refusal is gone
    from the CLI)."""

    def _exit_code_of_usage_error(self, argv):
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            with self.assertRaises(SystemExit) as caught:
                run_baseline.main(
                    argv,
                    graph_factory=_raising_factory,
                    clock=lambda: RUN_TIME,
                    environ={},
                    batch_runtime_factory=_raising_factory,
                )
        self.assertEqual("", stdout.getvalue())
        return caught.exception.code

    def test_inventory_only_cannot_be_combined_with_batch_flags(self):
        for extra in (["--dry-run"], ["--order", "TRC001"]):
            with self.subTest(extra=extra):
                self.assertEqual(
                    2,
                    self._exit_code_of_usage_error(
                        ["--config", str(self.config_path), "--inventory-only", *extra]
                    ),
                )
        self.assertEqual([], self._report_dirs())

    def test_order_must_be_a_six_character_order_id(self):
        for value in ("trc001", "TRC0011", "TRC01", "TRC/01", ""):
            with self.subTest(value=value):
                self.assertEqual(
                    2,
                    self._exit_code_of_usage_error(
                        ["--config", str(self.config_path), "--order", value]
                    ),
                )

    def test_batch_flags_without_a_runtime_need_both_passwords_before_the_graph(self):
        for extra in (["--dry-run"], ["--order", "TRC001"], ["--order", "TRC001", "--dry-run"]):
            with self.subTest(extra=extra):
                graph = _FakeGraph(_mixed_inbox())
                code, stdout, stderr = self._run(
                    graph.factory, argv=["--config", str(self.config_path), *extra]
                )
                self.assertEqual(1, code)
                self.assertEqual("", stdout)
                self.assertEqual("config_invalid", self._single_line(stderr)["reason"])
                self.assertEqual(0, graph.factory_calls)
                self.assertEqual([], self._report_dirs())
                self.assertFalse((self.root / "runs").exists())

    def test_a_runtime_factory_failure_is_one_closed_failure(self):
        from vicmap_acquire.config import AcquisitionFailure

        def failing_factory(*_args, **_kwargs):
            raise AcquisitionFailure("config_invalid")

        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = run_baseline.main(
                ["--config", str(self.config_path), "--dry-run"],
                graph_factory=_raising_factory,
                clock=lambda: RUN_TIME,
                environ={},
                batch_runtime_factory=failing_factory,
            )
        self.assertEqual(1, code)
        self.assertEqual("", stdout.getvalue())
        self.assertEqual("config_invalid", self._single_line(stderr.getvalue())["reason"])

    def test_the_batch_library_is_imported_only_inside_main(self):
        tree = ast.parse(Path(run_baseline.__file__).read_text(encoding="utf-8"))
        top_level = set()
        for node in tree.body:
            if isinstance(node, ast.ImportFrom):
                top_level.add(node.module)
                top_level.update(f"{node.module}.{alias.name}" for alias in node.names)
            elif isinstance(node, ast.Import):
                top_level.update(alias.name for alias in node.names)
        self.assertNotIn("vicmap_acquire.batch", top_level)
        self.assertIn("vicmap_acquire.batch", _imported_modules(Path(run_baseline.__file__)))


class AcceptReviewFlagTest(_CliCase):
    """09-09, D-156: ``--accept-review ORDER:FP`` is strictly shaped; a bad
    value is argparse's usage error (exit 2) before any runtime is built,
    and the value is never echoed."""

    def _usage_error(self, argv):
        stdout, stderr = io.StringIO(), io.StringIO()
        built = []
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            with self.assertRaises(SystemExit) as caught:
                run_baseline.main(
                    ["--config", str(self.config_path), *argv],
                    graph_factory=_raising_factory,
                    clock=lambda: RUN_TIME,
                    environ={},
                    batch_runtime_factory=lambda *a, **k: built.append(a),
                )
        self.assertEqual("", stdout.getvalue())
        self.assertEqual([], built)
        return caught.exception.code, stderr.getvalue()

    def test_a_malformed_value_exits_2_without_echoing_it(self):
        for value in (
            "HLD001",
            "hld001:0123456789abcdef",
            "HLD001:XYZ0123456789abc",
            "HLD001:0123456789ABCDEF",
            "HLD001:0123456",
            "HLD001:" + "a" * 65,
            "HLD0011:0123456789abcdef",
            "HLD001:0123456789abcdef:00",
            "HLD001 :0123456789abcdef",
            "",
        ):
            with self.subTest(value=value):
                code, stderr = self._usage_error(["--accept-review", value])
                self.assertEqual(2, code)
                if value:
                    self.assertNotIn(value, stderr)
        self.assertEqual([], self._report_dirs())

    def test_it_cannot_be_combined_with_inventory_only(self):
        code, _stderr = self._usage_error(
            ["--inventory-only", "--accept-review", "HLD001:0123456789abcdef"]
        )
        self.assertEqual(2, code)
        self.assertEqual([], self._report_dirs())

    def test_well_shaped_values_reach_the_batch_options_in_order(self):
        seen = []

        def factory(*_args, **_kwargs):
            return "runtime"

        def run_batch(runtime, options, *, clock):
            seen.append(options)
            return 0

        from vicmap_acquire import batch

        with mock.patch.object(batch, "run_batch", side_effect=run_batch):
            code = run_baseline.main(
                [
                    "--config",
                    str(self.config_path),
                    "--accept-review",
                    "HLD001:0123456789abcdef",
                    "--accept-review",
                    "AB12CD:" + "f" * 64,
                    "--accept-review",
                    "HLD001:01234567",
                ],
                graph_factory=_raising_factory,
                clock=lambda: RUN_TIME,
                environ={},
                batch_runtime_factory=factory,
            )
        self.assertEqual(0, code)
        (options,) = seen
        self.assertEqual(
            (
                ("HLD001", "0123456789abcdef"),
                ("AB12CD", "f" * 64),
                ("HLD001", "01234567"),
            ),
            options.acknowledgements,
        )
        self.assertFalse(options.dry_run)


class ProductionCliTest(_CliCase):
    """09-08: without --inventory-only and without an injected factory the CLI
    builds ``batch.production_runtime``. Both database passwords are required
    before any lock, graph call or report (RESEARCH Pitfall 6)."""

    PASSWORDS = {"VICMAP_DB_PASSWORD": "x", "VICMAP_READER_PASSWORD": "y"}

    def setUp(self):
        super().setUp()
        self.config_path.write_text(
            _config_text() + "\n[batch]\nfree_space_multiple = 5\n", encoding="utf-8"
        )

    def _run_with(self, graph_factory, *, argv, environ):
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = run_baseline.main(
                argv, graph_factory=graph_factory, clock=lambda: RUN_TIME, environ=environ
            )
        return code, stdout.getvalue(), stderr.getvalue()

    def test_a_missing_config_is_config_invalid_with_no_graph_call(self):
        code, stdout, stderr = self._run_with(
            _raising_factory,
            argv=["--config", str(self.root / "nonexistent.toml")],
            environ=dict(self.PASSWORDS),
        )

        self.assertEqual(1, code)
        self.assertEqual("", stdout)
        self.assertEqual("config_invalid", self._single_line(stderr)["reason"])
        self.assertFalse((self.root / "reports").exists())
        self.assertFalse((self.root / "runs").exists())

    def test_a_missing_password_is_config_invalid_before_any_graph_lock_or_report(self):
        for environ in (
            {},
            {"VICMAP_DB_PASSWORD": "x"},
            {"VICMAP_READER_PASSWORD": "y"},
            {"VICMAP_DB_PASSWORD": "", "VICMAP_READER_PASSWORD": "y"},
            {"VICMAP_DB_PASSWORD": "x", "VICMAP_READER_PASSWORD": ""},
        ):
            with self.subTest(environ=sorted(environ)):
                graph = _FakeGraph(_mixed_inbox())
                code, stdout, stderr = self._run_with(
                    graph.factory, argv=["--config", str(self.config_path)], environ=environ
                )
                self.assertEqual(1, code)
                self.assertEqual("", stdout)
                self.assertEqual("config_invalid", self._single_line(stderr)["reason"])
                self.assertEqual(0, graph.factory_calls)
                self.assertFalse((self.root / "runs").exists())
                self.assertEqual([], self._report_dirs())

    def test_the_same_config_with_both_passwords_builds_a_runtime_without_contact(self):
        # The control for the test above: the password is the only thing missing.
        from vicmap_acquire import batch

        runtime = batch.production_runtime(
            self.config_path,
            dict(self.PASSWORDS),
            graph_factory=_raising_factory,
            clock=lambda: RUN_TIME,
            database=mock.NonCallableMock(spec=["ledger"]),
        )
        self.assertIsInstance(runtime, batch.BatchRuntime)
        self.assertFalse((self.root / "runs").exists())
        self.assertFalse((self.root / "reports").exists())

    def test_with_no_factory_main_builds_the_production_runtime(self):
        from vicmap_acquire import batch

        graph = _FakeGraph(_mixed_inbox())
        clock = lambda: RUN_TIME  # noqa: E731
        environ = dict(self.PASSWORDS)
        built = []
        ran = []
        sentinel = object()

        def recorder(*args, **kwargs):
            built.append((args, kwargs))
            return sentinel

        def run_batch(runtime, options, *, clock):
            ran.append((runtime, options, clock))
            return 0

        stdout, stderr = io.StringIO(), io.StringIO()
        with mock.patch.object(batch, "production_runtime", recorder), mock.patch.object(
            batch, "run_batch", run_batch
        ), contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = run_baseline.main(
                ["--config", str(self.config_path), "--order", "AAA111", "--dry-run"],
                graph_factory=graph.factory,
                clock=clock,
                environ=environ,
            )

        self.assertEqual(0, code, stderr.getvalue())
        self.assertEqual(
            [((self.config_path, environ), {"graph_factory": graph.factory, "clock": clock})],
            built,
        )
        self.assertEqual(
            [(sentinel, batch.BatchOptions(dry_run=True, order_filter=("AAA111",)), clock)],
            ran,
        )
        self.assertEqual(0, graph.factory_calls)

    def test_run_baseline_never_names_the_refusal_any_more(self):
        source = Path(run_baseline.__file__).read_text(encoding="utf-8")
        self.assertNotIn("BATCH_PROCESSING_NOT_IMPLEMENTED", source)
        self.assertNotIn("batch_processing_not_implemented", source)
        self.assertIn("production_runtime", source)


class InventoryOnlyNoSideEffectsTest(_CliCase):
    """INV-06 / PROHIB-15: no artifact request and no database connection."""

    def test_inventory_modules_import_no_download_database_or_process_code(self):
        project = Path(run_baseline.__file__).resolve().parent
        for relative in _INVENTORY_PATHS:
            imported = _imported_modules(project / relative)
            for forbidden in _FORBIDDEN_MODULES:
                with self.subTest(module=relative, forbidden=forbidden):
                    self.assertFalse(
                        any(m == forbidden or m.startswith(forbidden + ".") for m in imported),
                        f"{relative} imports {forbidden}",
                    )

    def test_the_inventory_process_loads_no_download_database_or_process_code(self):
        loaded = _modules_loaded_by("run_baseline")
        self.assertIn("vicmap_acquire.inventory", loaded)
        for forbidden in _TRANSITIVELY_FORBIDDEN:
            with self.subTest(forbidden=forbidden):
                self.assertFalse(
                    any(m == forbidden or m.startswith(forbidden + ".") for m in loaded),
                    f"importing run_baseline loads {forbidden}",
                )

    def test_the_transitive_probe_would_catch_read_mailbox(self):
        loaded = _modules_loaded_by("read_mailbox")
        self.assertIn("vicmap_acquire.download", loaded)
        self.assertIn("requests", loaded)

    def test_the_import_scanner_would_catch_a_forbidden_import(self):
        path = Path(self._tmp.name) / "probe.py"
        path.write_text(
            "import subprocess\nfrom vicmap_acquire import download\n"
            "from requests import Session\n",
            encoding="utf-8",
        )
        imported = _imported_modules(path)
        self.assertIn("subprocess", imported)
        self.assertIn("vicmap_acquire.download", imported)
        self.assertIn("requests", imported)

    def test_a_full_run_succeeds_with_every_network_database_and_process_path_tripwired(self):
        graph = _FakeGraph(_mixed_inbox())

        with mock.patch(
            "vicmap_acquire.download.download_artifact", side_effect=AssertionError
        ), mock.patch(
            "read_mailbox.download_artifact", side_effect=AssertionError
        ), mock.patch(
            "requests.Session.request", side_effect=AssertionError
        ), mock.patch(
            "psycopg.connect", side_effect=AssertionError
        ), mock.patch(
            "subprocess.run", side_effect=AssertionError
        ):
            code, stdout, stderr = self._run(graph.factory)

        self.assertEqual(0, code)
        self.assertEqual("", stderr)
        self.assertEqual("inventory_report_written", self._single_line(stdout)["event"])

    def test_the_only_artifact_urls_seen_are_message_bodies_fetched_by_id(self):
        graph = _FakeGraph(_mixed_inbox())
        self._run(graph.factory)

        # Unrecognised, untrusted and non-ready-subject mail is never fetched.
        for never_fetched in ("CANARY-ID-010", "CANARY-ID-011", "CANARY-ID-012"):
            self.assertNotIn(never_fetched, graph.fetched)


class InventoryRedactionEndToEndTest(_CliCase):
    """RPT-03: canaries planted everywhere never reach the report or a stream."""

    def test_canaries_are_present_in_the_inputs(self):
        # Guards against a vacuous pass: the planted text really is there.
        inbox = _mixed_inbox()
        mime = b"".join(raw for _metadata, raw in inbox).decode("utf-8", "replace")
        subjects = " ".join(metadata.subject for metadata, _raw in inbox)
        ids = " ".join(metadata.graph_message_id for metadata, _raw in inbox)
        for needle, haystack in (
            ("CANARY-ID-", ids),
            ("CANARY-SUBJECT-", subjects),
            ("CANARY-BODY-", mime),
            ("CANARY-PATH-", mime),
            (CANARY_SIGNATURE, mime),
            ("CANARY-SAFELINK-", mime),
            ("safelinks.protection.outlook.com", mime),
        ):
            self.assertIn(needle, haystack)

    def test_report_bytes_stdout_and_stderr_carry_no_canary_url_or_host(self):
        graph = _FakeGraph(_mixed_inbox())

        code, stdout, stderr = self._run(graph.factory)

        self.assertEqual(0, code)
        (directory,) = self._report_dirs()
        raw = (directory / REPORT_FILENAME).read_bytes()
        raw.decode("ascii")
        text = raw.decode("ascii")
        for label, haystack in (("report", text), ("stdout", stdout), ("stderr", stderr)):
            for forbidden in FORBIDDEN_TEXT + (CANARY_SIGNATURE, "http://", "https://"):
                with self.subTest(stream=label, forbidden=forbidden):
                    self.assertNotIn(forbidden, haystack)

    def test_the_safe_links_message_is_recorded_only_as_a_candidate_ambiguous_anomaly(self):
        graph = _FakeGraph(_mixed_inbox())
        self._run(graph.factory)

        (directory,) = self._report_dirs()
        report = json.loads((directory / REPORT_FILENAME).read_text("utf-8"))
        row = next(r for r in report["orders"] if r["order_id"] == "SAF001")
        self.assertEqual(["candidate_ambiguous"], [a["reason"] for a in row["anomalies"]])
        self.assertEqual(
            fingerprint("CANARY-ID-009", 16), row["anomalies"][0]["message_fingerprint"]
        )
        self.assertIn(
            ("review_ready_message_anomaly", "SAF001"),
            [(a["action"], a["order_id"]) for a in report["operator_actions"]],
        )

    def test_failure_streams_never_echo_canaries_either(self):
        graph = _FakeGraph(_mixed_inbox(), fail_on_fetch=3)

        code, stdout, stderr = self._run(graph.factory)

        self.assertEqual(1, code)
        self.assertEqual("", stdout)
        for forbidden in FORBIDDEN_TEXT:
            self.assertNotIn(forbidden, stderr)


if __name__ == "__main__":
    unittest.main()
