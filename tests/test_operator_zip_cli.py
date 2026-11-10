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

import ast
import contextlib
import hashlib
import io
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
import uuid
from datetime import datetime, timezone
from email.message import EmailMessage
from pathlib import Path
from unittest import mock

import discover_order
import ingest_zip
from vicmap_acquire.graph import (
    GraphAuthenticationFailed,
    GraphScanFailed,
    MailboxAccessFailed,
    MessageMetadata,
)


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
    """Records the scan cutoff and every MIME fetch; can fail on the Nth fetch."""

    def __init__(self, messages, *, fail_on_fetch: int | None = None):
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
        return self._run_factory(graph.factory, clock_time=clock_time, argv=argv)

    def _run_factory(self, factory, *, clock_time, argv=None):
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
                graph_factory=factory,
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


def _raising_factory(**_kwargs):
    raise AssertionError("the graph factory must not be called")


def _factory_raising(error):
    def factory(**_kwargs):
        raise error

    return factory


FORBIDDEN_OUTPUT = ("CANARY", "amazonaws", "cl-isd-prd", ".zip")
CANARY_GRAPH_ID = f"CANARY-GRAPH-ID-{ORDER_ID}"


def _canary_url(order_id: str) -> str:
    return (
        "https://s3.ap-southeast-2.amazonaws.com/cl-isd-prd-datashare-s3-delivery/"
        f"CANARY-URL-{order_id}/Order_{order_id}.zip"
    )


class IngestFileCliContractTest(_IngestCase):
    """D-144/D-146: exit codes, one line per outcome, and redaction."""

    def setUp(self):
        super().setUp()
        holder = tempfile.TemporaryDirectory()
        self.addCleanup(holder.cleanup)
        self.canary_dir = Path(holder.name) / f"CANARY-PATH-{uuid.uuid4().hex}"
        self.canary_dir.mkdir()
        self.canary_source = self.canary_dir / f"Order_{ORDER_ID}.zip"
        shutil.copyfile(FIXTURE_ARCHIVE, self.canary_source)

    def _argv(self, source=None, *, order=ORDER_ID, config=None):
        return [
            "--config",
            str(config or self.config_path),
            "--order",
            order,
            "--file",
            str(source or self.source),
        ]

    def _usage(self, argv):
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            with self.assertRaises(SystemExit) as caught:
                ingest_zip.main(
                    argv,
                    graph_factory=_raising_factory,
                    clock=lambda: EXPIRED_TIME,
                    environ={},
                )
        return caught.exception.code, stdout.getvalue(), stderr.getvalue()

    def _assert_one_failure(self, code, stdout, stderr, reason):
        self.assertEqual(1, code)
        self.assertEqual("", stdout)
        failure = self._single_line(stderr)
        self.assertEqual("failure", failure["event"])
        self.assertEqual(reason, failure["reason"])
        return failure

    def _artifact_entries(self):
        artifacts = self.root / "artifacts"
        if not artifacts.exists():
            return []
        return sorted(
            p.name
            for p in artifacts.iterdir()
            if p.name.startswith("Order_") or p.name.startswith(".vicmap-download-")
        )

    def test_file_or_order_alone_is_a_usage_error(self):
        for argv in (
            ["--config", str(self.config_path), "--file", str(self.canary_source)],
            ["--config", str(self.config_path), "--order", ORDER_ID],
        ):
            with self.subTest(argv=argv[2]):
                code, stdout, stderr = self._usage(argv)

                self.assertEqual(2, code)
                self.assertEqual("", stdout)
                self.assertNotIn("CANARY", stderr)
                self.assertNotIn(str(self.canary_dir), stderr)

    def test_help_exits_zero_and_names_both_options(self):
        code, stdout, _stderr = self._usage(["--help"])

        self.assertEqual(0, code)
        self.assertIn("--order", stdout)
        self.assertIn("--file", stdout)

    def test_a_missing_config_refuses_before_any_scan(self):
        code, stdout, stderr = self._run_factory(
            _raising_factory,
            clock_time=EXPIRED_TIME,
            argv=self._argv(config=self.root / "absent.toml"),
        )

        self._assert_one_failure(code, stdout, stderr, "config_invalid")
        self.assertEqual([], self._artifact_entries())

    def test_an_inexact_file_name_refuses_before_any_scan(self):
        lowercase = self.canary_dir / f"order_{ORDER_ID.lower()}.zip"
        shutil.copyfile(FIXTURE_ARCHIVE, lowercase)

        code, stdout, stderr = self._run_factory(
            _raising_factory, clock_time=EXPIRED_TIME, argv=self._argv(lowercase)
        )

        failure = self._assert_one_failure(code, stdout, stderr, "zip_filename_invalid")
        self.assertNotIn("order_id", failure)
        for token in ("CANARY", ".zip", ORDER_ID.lower()):
            self.assertNotIn(token, stderr)

    def test_an_order_mismatch_refuses_without_echoing_the_requested_value(self):
        code, stdout, stderr = self._run_factory(
            _raising_factory, clock_time=EXPIRED_TIME, argv=self._argv(order="TRC002")
        )

        failure = self._assert_one_failure(code, stdout, stderr, "zip_order_id_mismatch")
        self.assertEqual(ORDER_ID, failure["order_id"])
        self.assertNotIn("TRC002", stdout + stderr)

    def test_a_file_that_is_not_a_zip_refuses_before_any_scan(self):
        self.source.write_bytes(b"this is plain text, not a zip archive\n")

        code, stdout, stderr = self._run_factory(
            _raising_factory, clock_time=EXPIRED_TIME, argv=self._argv()
        )

        failure = self._assert_one_failure(code, stdout, stderr, "zip_not_a_zip")
        self.assertEqual(ORDER_ID, failure["order_id"])
        self.assertEqual([], self._artifact_entries())

    def test_graph_failures_are_run_failures_that_write_nothing(self):
        failing_scan = _FakeGraph(
            [_message(GRAPH_ID, ORDER_ID, READY_RECEIVED, _unsigned_url(ORDER_ID))],
            fail_on_fetch=1,
        )
        for factory, reason in (
            (_factory_raising(GraphAuthenticationFailed()), "graph_auth_failed"),
            (_factory_raising(MailboxAccessFailed()), "mailbox_access_failed"),
            (failing_scan.factory, "graph_scan_failed"),
        ):
            with self.subTest(reason=reason):
                code, stdout, stderr = self._run_factory(
                    factory, clock_time=EXPIRED_TIME, argv=self._argv()
                )

                self._assert_one_failure(code, stdout, stderr, reason)
                self.assertEqual([], self._artifact_entries())
                self.assertEqual(self.source_bytes, self.source.read_bytes())
        self.assertEqual([GRAPH_ID], failing_scan.fetched)

    def test_an_unexpected_exception_is_internal_failure_without_its_text(self):
        code, stdout, stderr = self._run_factory(
            _factory_raising(RuntimeError("CANARY-SECRET")),
            clock_time=EXPIRED_TIME,
            argv=self._argv(),
        )

        self._assert_one_failure(code, stdout, stderr, "internal_failure")
        self.assertNotIn("CANARY", stdout + stderr)
        self.assertEqual([], self._artifact_entries())

    def test_a_failing_failure_renderer_never_escapes_main(self):
        with mock.patch.object(ingest_zip, "render_failure", side_effect=OSError("closed")):
            refused = self._run(self._inbox(), clock_time=LIVE_TIME)
            pre_scan = self._run_factory(
                _raising_factory, clock_time=EXPIRED_TIME, argv=self._argv(order="TRC002")
            )
            run_failure = self._run_factory(
                _factory_raising(GraphAuthenticationFailed()),
                clock_time=EXPIRED_TIME,
                argv=self._argv(),
            )

        for code, stdout, _stderr in (refused, pre_scan, run_failure):
            self.assertEqual(1, code)
            self.assertEqual("", stdout)
        self.assertEqual([], self._artifact_entries())

    def test_a_failing_success_renderer_returns_one_and_keeps_the_artifact(self):
        with mock.patch.object(ingest_zip, "render_success", side_effect=OSError("closed")):
            code, stdout, _stderr = self._run(self._inbox(), clock_time=EXPIRED_TIME)

        self.assertEqual(1, code)
        self.assertEqual("", stdout)
        artifacts = self.root / "artifacts"
        self.assertEqual(
            [f"Order_{ORDER_ID}.provenance.json", f"Order_{ORDER_ID}.zip"],
            self._artifact_entries(),
        )
        self.assertEqual(self.source_bytes, (artifacts / f"Order_{ORDER_ID}.zip").read_bytes())
        self.assertEqual(self.source_bytes, self.source.read_bytes())

    def test_no_path_url_graph_id_or_file_name_reaches_output_or_the_sidecar(self):
        def canary_inbox():
            return _FakeGraph(
                [
                    _message(
                        CANARY_GRAPH_ID, ORDER_ID, READY_RECEIVED, _canary_url(ORDER_ID)
                    )
                ]
            )

        accept = self._run(
            canary_inbox(),
            clock_time=EXPIRED_TIME,
            argv=self._argv(self.canary_source),
        )
        refuse_root = tempfile.TemporaryDirectory()
        self.addCleanup(refuse_root.cleanup)
        refuse_config = Path(refuse_root.name) / "vicmap.toml"
        refuse_config.write_text(_config_text(ORDER_ID), encoding="utf-8")
        refuse = self._run(
            canary_inbox(),
            clock_time=LIVE_TIME,
            argv=self._argv(self.canary_source, config=refuse_config),
        )

        self.assertEqual(0, accept[0], accept[2])
        self.assertEqual(1, refuse[0])
        self.assertEqual("zip_order_downloadable", self._single_line(refuse[2])["reason"])
        for label, (_code, stdout, stderr) in (("accept", accept), ("refuse", refuse)):
            combined = stdout + stderr
            for token in FORBIDDEN_OUTPUT + (
                str(self.canary_dir),
                str(self.root),
                refuse_root.name,
            ):
                with self.subTest(run=label, token=token):
                    self.assertNotIn(token, combined)
        sidecar = (self.root / "artifacts" / f"Order_{ORDER_ID}.provenance.json").read_text(
            "utf-8"
        )
        for token in ("CANARY", "/", ".zip", "amazonaws", "cl-isd-prd"):
            with self.subTest(sidecar=token):
                self.assertNotIn(token, sidecar)
        self.assertEqual(
            hashlib.sha256(CANARY_GRAPH_ID.encode("utf-8")).hexdigest()[:16],
            json.loads(sidecar)["message_fingerprint"],
        )


# D-145: the planning measurement found none of these in the import set of
# ingest_zip or vicmap_acquire.operator_zip. Never trim this tuple; if an
# import legitimately needs one, escalate.
_INGEST_FORBIDDEN_MODULES = (
    "psycopg",
    "subprocess",
    "vicmap_acquire.staging",
    "vicmap_acquire.publish",
    "vicmap_acquire.audit",
    "vicmap_acquire.adoption",
    "vicmap_acquire.extraction",
    "vicmap_acquire.discovery",
    "vicmap_acquire.manifest",
)


def _modules_loaded_by(module: str) -> set[str]:
    """Import ``module`` in a fresh isolated interpreter; return sys.modules."""

    probe = (
        "import sys; sys.path.insert(0, sys.argv[1]); "
        f"import {module}; print('\\n'.join(sorted(sys.modules)))"
    )
    completed = subprocess.run(
        [sys.executable, "-I", "-c", probe, str(PROJECT_ROOT)],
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
        elif isinstance(node, ast.ImportFrom) and node.module is not None:
            modules.add(node.module)
            modules.update(f"{node.module}.{alias.name}" for alias in node.names)
    return modules


class IngestImportPolicyTest(unittest.TestCase):
    """D-145: no database driver, staging, publish, audit or process module."""

    def test_isolated_imports_load_no_forbidden_module(self):
        for module, expected in (
            ("ingest_zip", "run_baseline"),
            ("vicmap_acquire.operator_zip", "vicmap_acquire.inventory"),
        ):
            loaded = _modules_loaded_by(module)
            # The probe really imported the module and its dependencies.
            self.assertIn(module, loaded)
            self.assertIn(expected, loaded)
            for forbidden in _INGEST_FORBIDDEN_MODULES:
                with self.subTest(module=module, forbidden=forbidden):
                    self.assertFalse(
                        any(m == forbidden or m.startswith(forbidden + ".") for m in loaded),
                        f"importing {module} loads {forbidden}",
                    )

    def test_the_library_takes_its_scan_from_the_caller(self):
        imported = _imported_modules(PROJECT_ROOT / "vicmap_acquire" / "operator_zip.py")
        self.assertIn("vicmap_acquire.inventory", imported)
        for cli in ("read_mailbox", "run_baseline", "ingest_zip"):
            with self.subTest(cli=cli):
                self.assertNotIn(cli, imported)

    def test_the_import_scanner_would_catch_a_cli_import(self):
        with tempfile.TemporaryDirectory() as holder:
            path = Path(holder) / "probe.py"
            path.write_text("import run_baseline\nfrom read_mailbox import main\n", "utf-8")
            imported = _imported_modules(path)
        self.assertIn("run_baseline", imported)
        self.assertIn("read_mailbox", imported)


if __name__ == "__main__":
    unittest.main()
