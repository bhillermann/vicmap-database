"""D-106 config contract for ``[mailbox] trusted_authserv_ids`` and its threading.

Every config here is built from the shipped ``vicmap.toml`` text with
single-anchor replacements, never an inline copy, so keys added to other
sections by later plans cannot break this file.
"""

from __future__ import annotations

import contextlib
import dataclasses
import io
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from pathlib import Path
from unittest import mock

import read_mailbox
import run_baseline
from read_mailbox import AcquisitionFailure
from vicmap_acquire.candidates import Candidate, recognize_candidate
from vicmap_acquire.graph import MessageMetadata
from vicmap_acquire.origin import DEFAULT_TRUSTED_AUTHSERV_IDS, OriginUnauthenticated


REPO_ROOT = Path(__file__).resolve().parent.parent
SHIPPED = (REPO_ROOT / "vicmap.toml").read_text(encoding="utf-8")

_IDS_LINE = 'trusted_authserv_ids = ["mx.microsoft.com"]'
SENDER = "noreply@datashare.maps.vic.gov.au"
MAILBOX = "automations@vegetationlink.com.au"
REFERENCE_TIME = datetime(2026, 9, 30, 5, 0, tzinfo=timezone.utc)
SIGNATURE = "ab" * 32
FAKE_CREDENTIALS = {
    "O365_AUTH_ID": "fake-id",
    "O365_AUTH_SECRET": "fake-secret",
    "TENANT_ID": "fake-tenant",
}

# D-106 real post-2026-09-23 header shape; IPs are RFC 5737.
TRUSTED_REAL_SHAPE = (
    "mx.microsoft.com 1; "
    "spf=pass (sender IP is 192.0.2.10) smtp.mailfrom=datashare.maps.vic.gov.au; "
    "dkim=pass (signature was verified) header.d=datashare.maps.vic.gov.au;"
    "dmarc=pass action=none header.from=datashare.maps.vic.gov.au;"
    "compauth=pass reason=100"
)

_V01_LOADERS = (
    read_mailbox.load_config,
    read_mailbox.load_discovery_config,
    read_mailbox.load_database_config,
)
_ALL_LOADERS = (*_V01_LOADERS, read_mailbox.load_inventory_config)


def _replace_once(text: str, old: str, new: str) -> str:
    """Single replacement that fails loudly if vicmap.toml has drifted."""

    if text.count(old) != 1:
        raise AssertionError(f"anchor must occur exactly once: {old!r}")
    return text.replace(old, new)


def _with_ids(raw_toml_value: str) -> str:
    return _replace_once(SHIPPED, _IDS_LINE, f"trusted_authserv_ids = {raw_toml_value}")


def _without_ids() -> str:
    # The shipped comment precedes the line; removing the line alone is enough.
    return _replace_once(SHIPPED, _IDS_LINE + "\n", "")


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


def _ready_mime(order_id: str, url: str) -> bytes:
    message = EmailMessage()
    message["From"] = SENDER
    message["To"] = MAILBOX
    message["Subject"] = f"Your DataShare Order {order_id} is ready to download"
    message["Authentication-Results"] = TRUSTED_REAL_SHAPE
    message.set_content(f"Your order is ready.\n\nDownload: {url}\n")
    return message.as_bytes()


def _metadata(graph_id: str, order_id: str, received: datetime) -> MessageMetadata:
    return MessageMetadata(
        graph_message_id=graph_id,
        received_datetime_utc=received,
        sender=SENDER,
        subject=f"Your DataShare Order {order_id} is ready to download",
    )


class _V01FakeGraph:
    """v0.1 surface: ``iter_metadata`` and ``get_mime_content``."""

    def __init__(self, order_id: str = "OK0VUZ"):
        received = REFERENCE_TIME - timedelta(hours=2)
        self._metadata = _metadata("graph-id-1", order_id, received)
        self._mime = _ready_mime(
            order_id, _presigned_url(order_id, REFERENCE_TIME - timedelta(hours=3), 604800)
        )

    def factory(self, **kwargs):
        return self

    def iter_metadata(self, cutoff_utc):
        yield self._metadata

    def get_mime_content(self, graph_message_id):
        return self._mime


class _InventoryFakeGraph:
    """Inventory surface: ``iter_message_metadata`` and ``get_message_mime``."""

    def __init__(self, order_id: str = "AAA111"):
        received = REFERENCE_TIME - timedelta(hours=2)
        self._metadata = _metadata("graph-id-AAA111", order_id, received)
        self._mime = _ready_mime(
            order_id, _presigned_url(order_id, REFERENCE_TIME - timedelta(hours=1), 604800)
        )

    def factory(self, **kwargs):
        return self

    def iter_message_metadata(self, cutoff_utc):
        yield self._metadata

    def get_message_mime(self, graph_message_id):
        return self._mime


class _ConfigCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.path = self.root / "vicmap.toml"

    def write(self, text: str) -> Path:
        self.path.write_text(text, encoding="utf-8")
        return self.path

    def assertConfigInvalid(self, loader, text: str) -> None:
        path = self.write(text)
        with self.assertRaises(AcquisitionFailure) as caught:
            loader(path)
        self.assertEqual("config_invalid", caught.exception.code)


class TrustedAuthservConfigTest(_ConfigCase):
    def test_shipped_vicmap_toml_pins_the_default_on_both_config_types(self):
        path = REPO_ROOT / "vicmap.toml"

        for loader in _ALL_LOADERS:
            loader(path)
        self.assertEqual(
            ("mx.microsoft.com",), read_mailbox.load_config(path).trusted_authserv_ids
        )
        self.assertEqual(
            ("mx.microsoft.com",),
            read_mailbox.load_inventory_config(path).trusted_authserv_ids,
        )
        self.assertEqual(("mx.microsoft.com",), DEFAULT_TRUSTED_AUTHSERV_IDS)

    def test_removing_the_shipped_line_leaves_all_four_loaders_unchanged(self):
        shipped = [loader(self.write(SHIPPED)) for loader in _ALL_LOADERS]
        without = [loader(self.write(_without_ids())) for loader in _ALL_LOADERS]

        self.assertEqual(shipped, without)

    def test_invalid_values_are_config_invalid_through_both_loaders(self):
        invalid = (
            "[]",
            '"mx.microsoft.com"',
            '["MX.MICROSOFT.COM"]',
            '["mx.microsoft.com."]',
            '["mx.microsoft.com", "mx.microsoft.com"]',
            '[""]',
            '[" mx.microsoft.com"]',
            '["mx.microſoft.com"]',
            "[1]",
            '["localhost"]',
            '["*.microsoft.com"]',
        )
        for value in invalid:
            for loader in (read_mailbox.load_config, read_mailbox.load_inventory_config):
                with self.subTest(value=value, loader=loader.__name__):
                    self.assertConfigInvalid(loader, _with_ids(value))

    def test_a_valid_override_is_accepted_and_shared_by_both_config_types(self):
        text = _with_ids('["mx.example.net", "mx.microsoft.com"]')
        path = self.write(text)

        expected = ("mx.example.net", "mx.microsoft.com")
        self.assertEqual(expected, read_mailbox.load_config(path).trusted_authserv_ids)
        self.assertEqual(
            expected, read_mailbox.load_inventory_config(path).trusted_authserv_ids
        )

    def test_unknown_mailbox_key_is_still_rejected(self):
        text = _replace_once(SHIPPED, _IDS_LINE, 'trusted_authserv_id = ["mx.microsoft.com"]')
        for loader in _ALL_LOADERS:
            with self.subTest(loader=loader.__name__):
                self.assertConfigInvalid(loader, text)

    def test_direct_construction_cannot_bypass_either_validator(self):
        path = self.write(SHIPPED)
        acquisition = read_mailbox.load_config(path)
        inventory = read_mailbox.load_inventory_config(path)
        bypasses = (
            (),
            ("MX.MICROSOFT.COM",),
            ("mx.microsoft.com", "mx.microsoft.com"),
            ["mx.microsoft.com"],
            ("mx.microsoft.com.",),
            ("localhost",),
            (5,),
        )
        for value in bypasses:
            with self.subTest(value=value):
                for config, validator in (
                    (acquisition, read_mailbox.validate_acquisition_policy),
                    (inventory, read_mailbox.validate_inventory_policy),
                ):
                    broken = dataclasses.replace(config, trusted_authserv_ids=value)
                    with self.assertRaises(AcquisitionFailure) as caught:
                        validator(broken)
                    self.assertEqual("config_invalid", caught.exception.code)
        # The unmodified configs are valid.
        read_mailbox.validate_acquisition_policy(acquisition)
        read_mailbox.validate_inventory_policy(inventory)


class TrustedAuthservThreadingTest(_ConfigCase):
    def _config(self, ids: str | None):
        text = SHIPPED if ids is None else _with_ids(ids)
        return read_mailbox.load_config(self.write(text))

    def test_run_acquisition_and_run_provenance_pass_the_configured_ids(self):
        config = self._config('["mx.example.net"]')
        for runner in (read_mailbox.run_acquisition, read_mailbox.run_provenance):
            with self.subTest(runner=runner.__name__):
                calls: list[dict] = []

                def recorder(metadata, mime_content, **kwargs):
                    calls.append(kwargs)
                    return None

                with mock.patch.object(read_mailbox, "recognize_candidate", recorder):
                    with self.assertRaises(AcquisitionFailure) as caught:
                        runner(config, FAKE_CREDENTIALS, graph_factory=_V01FakeGraph().factory)

                self.assertEqual("candidate_none", caught.exception.code)
                self.assertEqual(1, len(calls))
                self.assertEqual(("mx.example.net",), calls[0]["trusted_authserv_ids"])

    def test_recognize_candidate_accepts_real_shape_by_default_and_rejects_when_pinned_elsewhere(self):
        graph = _V01FakeGraph()
        metadata = graph._metadata

        candidate = recognize_candidate(
            metadata,
            graph._mime,
            allowed_senders=(SENDER,),
            allowed_order_ids=("OK0VUZ",),
        )
        self.assertIsInstance(candidate, Candidate)
        self.assertEqual("OK0VUZ", candidate.order_id)

        with self.assertRaises(OriginUnauthenticated):
            recognize_candidate(
                metadata,
                graph._mime,
                allowed_senders=(SENDER,),
                allowed_order_ids=("OK0VUZ",),
                trusted_authserv_ids=("mx.example.net",),
            )

    def test_the_shipped_default_reaches_the_v01_recognizer(self):
        config = self._config(None)
        seen: list[tuple[str, ...]] = []

        def recorder(metadata, mime_content, **kwargs):
            seen.append(kwargs["trusted_authserv_ids"])
            return None

        with mock.patch.object(read_mailbox, "recognize_candidate", recorder):
            with self.assertRaises(AcquisitionFailure):
                read_mailbox.run_acquisition(
                    config, FAKE_CREDENTIALS, graph_factory=_V01FakeGraph().factory
                )

        self.assertEqual([("mx.microsoft.com",)], seen)


class TrustedAuthservInventoryTest(_ConfigCase):
    def _run_baseline(self, text: str):
        self.write(text)
        graph = _InventoryFakeGraph()
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = run_baseline.main(
                ["--config", str(self.path), "--inventory-only"],
                graph_factory=graph.factory,
                clock=lambda: REFERENCE_TIME,
                environ={},
            )
        self.assertEqual(0, code, stderr.getvalue())
        reports = sorted((self.root / "reports").iterdir())
        self.assertEqual(1, len(reports))
        return json.loads((reports[0] / "inventory.json").read_text("utf-8"))

    def test_default_pin_accepts_the_real_shape_ready_mail(self):
        for text in (SHIPPED, _without_ids()):
            with self.subTest(shipped=text is SHIPPED):
                report = self._run_baseline(text)
                self.assertEqual(["AAA111"], [row["order_id"] for row in report["orders"]])
                self.assertEqual([], report["informational"])
                # Fresh directory for the next subtest's single-report assertion.
                for child in (self.root / "reports").iterdir():
                    for item in child.iterdir():
                        item.unlink()
                    child.rmdir()

    def test_pinning_another_id_strands_the_same_mail_into_informational(self):
        report = self._run_baseline(_with_ids('["mx.example.net"]'))

        self.assertEqual([], report["orders"])
        self.assertEqual(1, len(report["informational"]))
        row = report["informational"][0]
        self.assertEqual("AAA111", row["order_id"])
        self.assertEqual("origin_unauthenticated", row["reason"])

    def test_inventory_config_carries_the_ids_into_the_inventory_policy(self):
        config = read_mailbox.load_inventory_config(
            self.write(_with_ids('["mx.example.net"]'))
        )
        captured: list = []
        real = run_baseline.InventoryPolicy

        def spy(*args, **kwargs):
            policy = real(*args, **kwargs)
            captured.append(policy)
            return policy

        with mock.patch.object(run_baseline, "InventoryPolicy", spy):
            run_baseline.run_inventory_only(
                config,
                {},
                graph_factory=_InventoryFakeGraph().factory,
                clock=lambda: REFERENCE_TIME,
            )

        self.assertEqual(1, len(captured))
        self.assertEqual(("mx.example.net",), captured[0].trusted_authserv_ids)


if __name__ == "__main__":
    unittest.main()
