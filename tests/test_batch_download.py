"""The batch's download step (Plan 09-05): re-fetch, re-verify, supersede, download.

Offline only: a fake graph, a fake HTTP session and temp directories. The
real mailbox, config and database are never touched.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import os
import shutil
import tempfile
import unittest
from collections import deque
from datetime import datetime, timezone
from email.message import EmailMessage
from pathlib import Path
from unittest import mock

import requests

from vicmap_acquire import batch_download, operator_zip
from vicmap_acquire.batch_plan import AcquiredZip, OrderRunStatus, StepFailure
from vicmap_acquire.config import load_config, load_inventory_config
from vicmap_acquire.download import (
    ArtifactWriteFailed,
    DownloadPolicy,
    write_provenance_sidecar,
)
from vicmap_acquire.evidence import ReasonCode
from vicmap_acquire.graph import (
    GraphAuthenticationFailed,
    GraphScanFailed,
    MailboxAccessFailed,
)
from vicmap_acquire.inventory import MessageRef, OrderInventory, OrderStatus
from vicmap_acquire.origin import OriginPolicy


REPO_ROOT = Path(__file__).resolve().parents[1]
SHIPPED_CONFIG = REPO_ROOT / "vicmap.toml"
FIXTURE_ARCHIVE = REPO_ROOT / "tests" / "fixtures" / "Order_TRACER1.zip"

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
FIRST_SUBJECT = "Your DataShare Order {order_id} is ready to download"
SECOND_SUBJECT = "Your order #{order_id} is ready to download"
ALLOWED_HOSTS = ("s3.ap-southeast-2.amazonaws.com",)
ALLOWED_URL_PREFIXES = (
    "https://s3.ap-southeast-2.amazonaws.com/cl-isd-prd-datashare-s3-delivery/",
)
ORDER = "TRC001"
GRAPH_ID = f"graph-id-{ORDER}"
RECEIVED = datetime(2026, 11, 17, 0, 5, tzinfo=timezone.utc)
STARTED = datetime(2026, 11, 18, 0, 0, tzinfo=timezone.utc)
LINK_AGE = 86100
SUPERSEDED_NAME = "superseded-20261118T000000000000Z"
ENVIRON = {"O365_AUTH_ID": "id", "O365_AUTH_SECRET": "secret", "TENANT_ID": "tenant"}
ORIGIN_POLICY = OriginPolicy(
    allowed_senders=(SENDER,),
    required_authentication_results=("dkim", "dmarc", "compauth"),
    trusted_authserv_ids=("mx.microsoft.com",),
)
OLDER_ZIP = b"older-delivery-zip-bytes"


def _url(order_id: str = ORDER, *, prefix: str = ALLOWED_URL_PREFIXES[0]) -> str:
    return f"{prefix}test/Order_{order_id}.zip"


def _ready_mime(
    urls: tuple[str, ...] = (_url(),),
    *,
    order_id: str = ORDER,
    subject: str = FIRST_SUBJECT,
    auth_results: str = AUTH_RESULTS_PASS,
) -> bytes:
    message = EmailMessage()
    message["From"] = SENDER
    message["To"] = MAILBOX
    message["Subject"] = subject.format(order_id=order_id)
    message["Authentication-Results"] = auth_results
    body = "".join(f"Download: {url}\n" for url in urls)
    message.set_content(f"Your order is ready.\n\n{body}")
    return message.as_bytes()


def _row(order_id: str = ORDER, *, received: datetime = RECEIVED) -> OrderInventory:
    message = MessageRef(
        graph_message_id=f"graph-id-{order_id}",
        received_datetime_utc=received,
        sender=SENDER,
    )
    return OrderInventory(
        order_id=order_id,
        status=OrderStatus.DOWNLOADABLE,
        selected_message=message,
        link_expires_at=datetime(2026, 11, 24, 0, 5, tzinfo=timezone.utc),
        fallback_used=False,
        anomalies=(),
        notes=(),
        ready_count=1,
        confirmation_count=1,
        order_issue_count=0,
        evidence_message=message,
    )


class _FakeGraph:
    """Serves one MIME body per Graph ID; records every factory call and fetch."""

    def __init__(self, mime_by_id=None, *, factory_error=None, fetch_error=None):
        self.mime_by_id = dict(mime_by_id or {GRAPH_ID: _ready_mime()})
        self.factory_error = factory_error
        self.fetch_error = fetch_error
        self.factory_calls: list[dict] = []
        self.fetched: list[str] = []

    def factory(self, **kwargs):
        self.factory_calls.append(kwargs)
        if self.factory_error is not None:
            raise self.factory_error
        return self

    def get_message_mime(self, graph_message_id):
        self.fetched.append(graph_message_id)
        if self.fetch_error is not None:
            raise self.fetch_error
        return self.mime_by_id[graph_message_id]


class _FakeResponse:
    def __init__(self, status_code=200, *, headers=None, chunks=(b"payload",)):
        self.status_code = status_code
        self.headers = headers or {}
        self.chunks = chunks
        self.closed = False

    def iter_content(self, chunk_size):
        yield from self.chunks

    def close(self):
        self.closed = True


class _FakeSession:
    """tests/test_download.py's fake, cut down: canned responses or one error."""

    def __init__(self, responses=(), *, request_error=None):
        self.auth = None
        self.trust_env = True
        self.cookies = mock.Mock()
        self.headers = {}
        self.responses = deque(responses)
        self.request_error = request_error
        self.urls: list[str] = []
        self.closed = False

    def get(self, url, **kwargs):
        self.urls.append(url)
        if self.request_error is not None:
            raise self.request_error
        if not self.responses:
            raise AssertionError("unexpected transport contact")
        return self.responses.popleft()

    def close(self):
        self.closed = True


def _response(payload: bytes, *, status: int = 200, headers=None) -> _FakeResponse:
    response_headers = {
        "Content-Length": str(len(payload)),
        "Content-Encoding": "identity",
    }
    if headers:
        response_headers.update(headers)
    return _FakeResponse(status, headers=response_headers, chunks=(payload,))


def _policy(**overrides) -> DownloadPolicy:
    arguments = {
        "allowed_hosts": ALLOWED_HOSTS,
        "allowed_url_prefixes": ALLOWED_URL_PREFIXES,
        "max_bytes": 10 * 1024 * 1024,
        "connect_timeout_seconds": 10,
        "stalled_read_timeout_seconds": 60,
        "progress_interval_seconds": 5,
        "max_redirects": 5,
        "fingerprint_hex_length": 16,
    }
    arguments.update(overrides)
    return DownloadPolicy(**arguments)


def _tree(root: Path) -> dict[str, object]:
    """Relative path -> 'dir' or the file's sha256, for every entry under root."""

    listing: dict[str, object] = {}
    for dirpath, dirnames, filenames in os.walk(root):
        for name in dirnames:
            listing[os.path.relpath(Path(dirpath, name), root)] = "dir"
        for name in filenames:
            path = Path(dirpath, name)
            listing[os.path.relpath(path, root)] = hashlib.sha256(
                path.read_bytes()
            ).hexdigest()
    return listing


class _Harness:
    """A temp artifacts/ directory, a fake graph and a fake session for one order."""

    def __init__(self, case: unittest.TestCase, *, older_pair: bool = True):
        temp = tempfile.TemporaryDirectory()
        case.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.artifacts = self.root / "artifacts"
        self.artifacts.mkdir()
        self.payload = FIXTURE_ARCHIVE.read_bytes()
        self.graph = _FakeGraph()
        self.session = _FakeSession((_response(self.payload),))
        self.session_factory_calls = 0
        self.policy = _policy()
        self.space = True
        self.space_calls = 0
        self.progress: list[dict] = []
        self.older_sidecar = b""
        if older_pair:
            older = self.artifacts / f"Order_{ORDER}.zip"
            older.write_bytes(OLDER_ZIP)
            write_provenance_sidecar(
                older,
                order_id=ORDER,
                message_fingerprint="0123456789abcdef",
                sha256=hashlib.sha256(OLDER_ZIP).hexdigest(),
                byte_count=len(OLDER_ZIP),
            )
            self.older_sidecar = self.sidecar_path.read_bytes()

    @property
    def zip_path(self) -> Path:
        return self.artifacts / f"Order_{ORDER}.zip"

    @property
    def sidecar_path(self) -> Path:
        return self.artifacts / f"Order_{ORDER}.provenance.json"

    def session_factory(self):
        self.session_factory_calls += 1
        return self.session

    def space_ok(self):
        self.space_calls += 1
        return self.space

    def resolve(self, row):
        return batch_download.resolve_download_target(
            row,
            graph_factory=self.graph.factory,
            environ=ENVIRON,
            mailbox=MAILBOX,
            folder="Inbox",
            origin_policy=ORIGIN_POLICY,
            allowed_hosts=ALLOWED_HOSTS,
            allowed_url_prefixes=ALLOWED_URL_PREFIXES,
            fingerprint_hex_chars=16,
        )

    def acquire(self, row=None, *, clock=None):
        return batch_download.acquire_by_download(
            row or _row(),
            resolve_target=self.resolve,
            space_ok=self.space_ok,
            artifacts_dir=self.artifacts,
            policy=self.policy,
            session_factory=self.session_factory,
            clock=clock or (lambda: STARTED),
            progress_sink=self.progress.append,
        )

    def superseded_dirs(self) -> list[Path]:
        return sorted(
            path for path in self.artifacts.iterdir() if path.name.startswith("superseded-")
        )


class BatchDownloadTracerTest(unittest.TestCase):
    """The first must_haves truth, end to end through the real downloader."""

    def _assert_new_delivery(self, harness: _Harness, acquired: AcquiredZip) -> None:
        expected_sha = hashlib.sha256(harness.payload).hexdigest()
        expected_fp = hashlib.sha256(b"graph-id-TRC001").hexdigest()[:16]
        self.assertEqual(harness.payload, harness.zip_path.read_bytes())
        sidecar = json.loads(harness.sidecar_path.read_text(encoding="utf-8"))
        self.assertEqual(
            {
                "order_id": ORDER,
                "message_fingerprint": expected_fp,
                "sha256": expected_sha,
                "byte_count": len(harness.payload),
            },
            sidecar,
        )
        self.assertEqual(
            AcquiredZip(
                path=harness.zip_path,
                sha256=expected_sha,
                byte_count=len(harness.payload),
                message_fingerprint=expected_fp,
                source="email_download",
                link_age_seconds=LINK_AGE,
                download_result="downloaded",
            ),
            acquired,
        )
        self.assertEqual([_url()], harness.session.urls)
        self.assertEqual([], [p.name for p in harness.artifacts.glob(".vicmap-download-*")])

    def test_newer_delivery_archives_then_downloads(self):
        harness = _Harness(self)

        acquired = harness.acquire()

        self._assert_new_delivery(harness, acquired)
        superseded = harness.superseded_dirs()
        self.assertEqual([SUPERSEDED_NAME], [path.name for path in superseded])
        self.assertEqual(
            {f"Order_{ORDER}.zip", f"Order_{ORDER}.provenance.json"},
            {path.name for path in superseded[0].iterdir()},
        )
        self.assertEqual(OLDER_ZIP, (superseded[0] / f"Order_{ORDER}.zip").read_bytes())
        self.assertEqual(
            harness.older_sidecar,
            (superseded[0] / f"Order_{ORDER}.provenance.json").read_bytes(),
        )
        self.assertEqual([GRAPH_ID], harness.graph.fetched)
        self.assertEqual(1, harness.space_calls)

    def test_no_older_pair_creates_no_superseded_directory(self):
        harness = _Harness(self, older_pair=False)

        acquired = harness.acquire()

        self._assert_new_delivery(harness, acquired)
        self.assertEqual([], harness.superseded_dirs())
        self.assertEqual(
            {f"Order_{ORDER}.zip", f"Order_{ORDER}.provenance.json"},
            {path.name for path in harness.artifacts.iterdir()},
        )

    def test_second_ready_subject_format_is_accepted(self):
        harness = _Harness(self)
        harness.graph.mime_by_id[GRAPH_ID] = _ready_mime(subject=SECOND_SUBJECT)
        self.assertIn(
            b"Your order #TRC001 is ready to download", harness.graph.mime_by_id[GRAPH_ID]
        )

        acquired = harness.acquire()

        self._assert_new_delivery(harness, acquired)
        self.assertEqual([SUPERSEDED_NAME], [p.name for p in harness.superseded_dirs()])

    def test_each_call_builds_a_fresh_graph(self):
        with tempfile.TemporaryDirectory() as temp:
            config_path = Path(temp) / "vicmap.toml"
            shutil.copyfile(SHIPPED_CONFIG, config_path)
            config = load_inventory_config(config_path)
        graph = _FakeGraph()
        arguments = dict(
            graph_factory=graph.factory,
            environ=ENVIRON,
            mailbox=config.mailbox,
            folder=config.folder,
            origin_policy=batch_download.origin_policy_from_config(config),
            allowed_hosts=config.allowed_hosts,
            allowed_url_prefixes=config.allowed_url_prefixes,
            fingerprint_hex_chars=config.fingerprint_hex_chars,
        )

        first = batch_download.resolve_download_target(_row(), **arguments)
        second = batch_download.resolve_download_target(_row(), **arguments)

        expected_call = {
            "credentials": ENVIRON,
            "mailbox_address": config.mailbox,
            "folder_name": config.folder,
        }
        self.assertEqual([expected_call, expected_call], graph.factory_calls)
        self.assertEqual([GRAPH_ID, GRAPH_ID], graph.fetched)
        self.assertEqual(first, second)
        self.assertEqual(ORDER, first.order_id)
        self.assertEqual(RECEIVED, first.received_at)
        self.assertNotIn("https://", repr(first))
        self.assertNotIn("amazonaws", repr(first))

    def test_origin_policy_from_config_carries_the_mailbox_policy(self):
        with tempfile.TemporaryDirectory() as temp:
            config_path = Path(temp) / "vicmap.toml"
            shutil.copyfile(SHIPPED_CONFIG, config_path)
            config = load_inventory_config(config_path)
        policy = batch_download.origin_policy_from_config(config)
        self.assertEqual(
            OriginPolicy(
                allowed_senders=config.allowed_senders,
                required_authentication_results=config.required_authentication_results,
                trusted_authserv_ids=config.trusted_authserv_ids,
            ),
            policy,
        )


class DownloadPolicyParityTest(unittest.TestCase):
    """read_mailbox.py builds DownloadPolicy field for field; so must the batch."""

    # DownloadPolicy field -> AcquisitionConfig field (read_mailbox.py:379-388).
    FIELD_TABLE = {
        "allowed_hosts": "allowed_hosts",
        "allowed_url_prefixes": "allowed_url_prefixes",
        "max_bytes": "max_bytes",
        "connect_timeout_seconds": "connect_timeout_seconds",
        "stalled_read_timeout_seconds": "read_timeout_seconds",
        "progress_interval_seconds": "progress_interval_seconds",
        "max_redirects": "max_redirects",
        "fingerprint_hex_length": "fingerprint_hex_chars",
    }

    def test_policy_matches_the_config_field_for_field(self):
        with tempfile.TemporaryDirectory() as temp:
            config_path = Path(temp) / "vicmap.toml"
            shutil.copyfile(SHIPPED_CONFIG, config_path)
            config = load_config(config_path)
        policy = batch_download.download_policy_from_config(config)

        self.assertEqual(
            set(self.FIELD_TABLE),
            {item.name for item in dataclasses.fields(DownloadPolicy)},
        )
        for policy_field, config_field in self.FIELD_TABLE.items():
            with self.subTest(field=policy_field):
                self.assertEqual(
                    getattr(config, config_field), getattr(policy, policy_field)
                )


class ArchiveWrapperTest(unittest.TestCase):
    """The public names behave exactly like the private D-137 functions."""

    def _populate(self, root: Path, *, zip_bytes=b"zip", sidecar=True) -> None:
        root.mkdir()
        (root / f"Order_{ORDER}.zip").write_bytes(zip_bytes)
        if sidecar:
            (root / f"Order_{ORDER}.provenance.json").write_bytes(b"{}\n")

    def test_wrappers_match_the_private_functions(self):
        cases = {
            "pair": dict(sidecar=True),
            "zip_only": dict(sidecar=False),
            "nothing": None,
        }
        for label, populate in cases.items():
            with self.subTest(case=label), tempfile.TemporaryDirectory() as temp:
                public_root = Path(temp) / "public"
                private_root = Path(temp) / "private"
                for root in (public_root, private_root):
                    if populate is None:
                        root.mkdir()
                    else:
                        self._populate(root, **populate)

                public = operator_zip.archive_existing_pair(public_root, ORDER, STARTED)
                private = operator_zip._archive_existing(private_root, ORDER, STARTED)
                self.assertEqual(private, public)
                self.assertEqual(_tree(private_root), _tree(public_root))

                self.assertIsNone(
                    operator_zip.restore_archived_pair(public_root, ORDER, STARTED)
                )
                operator_zip._restore_archived(private_root, ORDER, STARTED)
                self.assertEqual(_tree(private_root), _tree(public_root))

    def test_archive_dir_is_microsecond_named(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "artifacts"
            self._populate(root)
            at = datetime(2026, 11, 18, 0, 0, 0, 123456, tzinfo=timezone.utc)
            self.assertTrue(operator_zip.archive_existing_pair(root, ORDER, at))
            self.assertEqual(
                ["superseded-20261118T000000123456Z"],
                [p.name for p in root.iterdir()],
            )
            operator_zip.restore_archived_pair(root, ORDER, at)
            self.assertEqual(
                {f"Order_{ORDER}.zip", f"Order_{ORDER}.provenance.json"},
                {p.name for p in root.iterdir()},
            )


if __name__ == "__main__":
    unittest.main()
