"""09-10: fault injection through the production runtime, offline.

Every fault here is injected into the REAL batch: ``run_baseline.main`` over
``batch.production_runtime``, with the real file lock, the real
re-verification and downloader, the real drop folder, real discovery over
copies of tests/fixtures/Order_TRACER1.zip, the real
``batch_local.recognise_published`` and the real cleanup. Only three things
are fakes: the Inbox (a fake graph), the download transport (a fake
session) and the database. The database is ``StatefulFakeDatabase``, an
in-memory ``BatchDatabase`` whose ledger keeps its artifacts, outcomes,
run_orders and batch_runs rows across runs, so a second run sees what the
first committed, exactly as the real audit schema would let it (OPS-02,
D-159, D-160, D-162, RESEARCH Pattern 11).

Faults go in only through that facade, the fake graph and session, and the
module attributes the batch reaches its collaborators through (for example
``discover_order.run_discovery`` or ``batch_local.unpack_space_ok``); no
production code is edited for a test. Nothing touches the real mailbox,
config, database, runs/, artifacts/ or reports/. Helpers are local copies of
tests/test_batch.py's and tests/test_batch_inputs.py's (no test module
imports another).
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
import tempfile
import unittest
import zipfile
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from pathlib import Path
from typing import Callable
from unittest import mock

import requests

import discover_order
import run_baseline
from vicmap_acquire import (
    audit,
    batch,
    batch_download,
    batch_local,
    batch_plan,
    download,
    extraction,
    manifest,
    naming,
    publish,
    runlock,
    staging,
)
from vicmap_acquire.batch_plan import OrderRunStatus, PlannedAction
from vicmap_acquire.evidence import ReasonCode
from vicmap_acquire.graph import (
    GraphAuthenticationFailed,
    GraphScanFailed,
    MailboxAccessFailed,
    MessageMetadata,
)
from vicmap_acquire.report import report_directory_name


PROJECT = Path(__file__).resolve().parent.parent
FIXTURE = PROJECT / "tests" / "fixtures" / "Order_TRACER1.zip"
SHIPPED_CONFIG = PROJECT / "vicmap.toml"

SENDER = "noreply@datashare.maps.vic.gov.au"
MAILBOX = "automations@vegetationlink.com.au"
HOST = "s3.ap-southeast-2.amazonaws.com"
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
# A live link: received the day before the first run.
DOWNLOADABLE_RECEIVED = datetime(2026, 11, 17, 0, 5, tzinfo=timezone.utc)
# An expired link: its order needs an operator-supplied zip.
EXPIRED_RECEIVED = datetime(2026, 8, 19, 0, 5, tzinfo=timezone.utc)

DB_PASSWORD = "loader-secret-canary"
READER_PASSWORD = "reader-secret-canary"
PRODUCTION_ENVIRON = {
    "VICMAP_DB_PASSWORD": DB_PASSWORD,
    "VICMAP_READER_PASSWORD": READER_PASSWORD,
}
KEEP_NAMES = frozenset({"manifest.json", "manifest.json.sha256", "summary.json"})
STEP_CALLS = ("record_intake", "preflight_ownership", "stage", "publish", "record_published")
OTHER_ORDER = "OTH001"


# ------------------------------------------------------------------ inbox


def _url(order_id: str, folder: str = "test", host: str = HOST) -> str:
    return f"https://{host}/cl-isd-prd-datashare-s3-delivery/{folder}/Order_{order_id}.zip"


def _ready_mime(order_id: str, body: str, auth: str = AUTH_RESULTS_PASS) -> bytes:
    message = EmailMessage()
    message["From"] = SENDER
    message["To"] = MAILBOX
    message["Subject"] = READY_SUBJECT.format(order_id=order_id)
    message["Authentication-Results"] = auth
    message.set_content(body)
    return message.as_bytes()


def _link_body(*urls: str) -> str:
    links = "".join(f"\nDownload: {url}\n" for url in urls)
    return f"Your order is ready.\n{links}"


def _message(order_id: str, received: datetime):
    graph_id = f"graph-id-{order_id}"
    metadata = MessageMetadata(
        graph_message_id=graph_id,
        received_datetime_utc=received,
        sender=SENDER,
        subject=READY_SUBJECT.format(order_id=order_id),
    )
    return metadata, _ready_mime(order_id, _link_body(_url(order_id)))


def _fingerprint(graph_id: str) -> str:
    return hashlib.sha256(graph_id.encode("utf-8")).hexdigest()[:16]


class _FakeGraph:
    """The Inbox. Factory call 1 is the run's scan; every later call is one
    order's re-fetch, whose MIME ``refetch`` can replace (or fail) per Graph
    ID. ``factory_errors`` fails a numbered factory call."""

    def __init__(self, messages):
        self.metadata = [metadata for metadata, _ in messages]
        self.mime = {metadata.graph_message_id: mime for metadata, mime in messages}
        self.factory_calls = 0
        self.factory_errors: dict[int, BaseException] = {}
        self.refetch: dict[str, object] = {}
        self.scan_error: BaseException | None = None

    def factory(self, **_kwargs):
        self.factory_calls += 1
        error = self.factory_errors.get(self.factory_calls)
        if error is not None:
            raise error
        return _GraphHandle(self, is_refetch=self.factory_calls > 1)


class _GraphHandle:
    def __init__(self, graph: _FakeGraph, *, is_refetch: bool) -> None:
        self._graph = graph
        self._is_refetch = is_refetch

    def iter_message_metadata(self, cutoff_utc):
        if self._graph.scan_error is not None and not self._is_refetch:
            raise self._graph.scan_error
        yield from self._graph.metadata

    def get_message_mime(self, graph_message_id):
        if self._is_refetch and graph_message_id in self._graph.refetch:
            value = self._graph.refetch[graph_message_id]
            if isinstance(value, BaseException):
                raise value
            return value
        return self._graph.mime[graph_message_id]


# --------------------------------------------------------------- deliveries


@functools.lru_cache(maxsize=None)
def _order_zip(order_id: str) -> bytes:
    """The fixture delivery with the order ID as its zip comment, so every
    order's archive has its own SHA-256 (the artifacts key) and still
    discovers to the same real layer."""

    buffer = io.BytesIO(FIXTURE.read_bytes())
    with zipfile.ZipFile(buffer, "a") as archive:
        archive.comment = order_id.encode("ascii")
    return buffer.getvalue()


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _crafted_zip(members: list[tuple[str, bytes]]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, data in members:
            archive.writestr(zipfile.ZipInfo(name), data)
    return buffer.getvalue()


def _order_from_url(url: str) -> str:
    return url.rsplit("Order_", 1)[1][:6]


class _FakeResponse:
    def __init__(self, payload: bytes, *, status_code: int = 200, length: str | None = None):
        self.status_code = status_code
        self.headers = {
            "Content-Length": str(len(payload)) if length is None else length,
            "Content-Encoding": "identity",
        }
        self._payload = payload

    def iter_content(self, chunk_size):
        yield self._payload

    def close(self):
        pass


class _FakeSession:
    """One download's transport. Serves each order's own archive; a test's
    ``download_faults[order_id](url)`` may return another response or raise."""

    def __init__(self, faults: dict, payloads: dict) -> None:
        self.auth = None
        self.trust_env = True
        self.cookies = mock.Mock()
        self.headers = {}
        self.urls: list[str] = []
        self._faults = faults
        self._payloads = payloads

    def get(self, url, **_kwargs):
        self.urls.append(url)
        order_id = _order_from_url(url)
        fault = self._faults.get(order_id)
        if fault is not None:
            return fault(url)
        return _FakeResponse(self._payloads.get(order_id) or _order_zip(order_id))

    def close(self):
        pass


# ----------------------------------------------------------- the database


_PUBLISHED_STATUSES = frozenset({"published", "recognised"})


class StatefulLedger:
    """The ledger's rows, kept across runs. Each call is one committed
    transaction: a fault raised before the change leaves nothing behind,
    as a rolled-back transaction would. Identical bytes under another order
    are refused like the real ``AuditLedger`` does (RESEARCH Pitfall 7)."""

    def __init__(self, database: "StatefulFakeDatabase") -> None:
        self._db = database
        self.artifacts: dict[str, str] = {}
        self.outcomes: list[tuple[str, str, str, str]] = []
        self.run_orders: list[tuple[str, batch.OrderOutcome]] = []
        self.batch_runs: list[tuple[str, str, str | None]] = []

    def begin_run(self, run_id):
        self._db.record("begin_run", run_id)
        self._db.fault("begin_run", None)
        self.batch_runs.append((run_id, "started", None))

    def _delivery(self, order_id, sha256):
        owner = self.artifacts.get(sha256)
        if owner is not None and owner != order_id:
            raise batch_plan.StepFailure(ReasonCode.BATCH_ARTIFACT_ORDER_CONFLICT)
        self.artifacts[sha256] = order_id

    def record_intake(self, row, acquired):
        self._db.record("record_intake", row.order_id)
        self._db.fault("record_intake", row.order_id)
        self._delivery(row.order_id, acquired.sha256)

    def record_published(self, order_id, acquired, discovered):
        self._db.record("record_published", order_id)
        self._db.fault("record_published", order_id)
        self.outcomes.append((order_id, acquired.sha256, discovered.run_timestamp, "published"))

    def record_recognised(self, row, local, proof):
        self._db.record("record_recognised", row.order_id)
        self._db.fault("record_recognised", row.order_id)
        self._delivery(row.order_id, local.sha256)
        self.outcomes.append((row.order_id, local.sha256, proof.run_ts, "recognised"))

    def record_order_result(self, run_id, outcome):
        self._db.record("record_order_result", outcome.order_id)
        self._db.fault("record_order_result", outcome.order_id)
        self.run_orders.append((run_id, outcome))

    def finish_run(self, run_id, result, counts):
        self._db.record("finish_run", result)
        self.batch_runs.append((run_id, "finished", result))

    # -- reading it back ----------------------------------------------

    def rows(self, run_id: str) -> dict[str, batch.OrderOutcome]:
        found = [outcome for rid, outcome in self.run_orders if rid == run_id]
        ids = [outcome.order_id for outcome in found]
        if len(ids) != len(set(ids)):
            raise AssertionError(f"an order has two run_orders rows in one run: {ids}")
        return {outcome.order_id: outcome for outcome in found}

    def finishes(self, run_id: str) -> list[str | None]:
        return [result for rid, phase, result in self.batch_runs if rid == run_id and phase == "finished"]

    def published_outcomes(self, order_id: str) -> list[tuple[str, str, str]]:
        return [
            (sha, run_ts, status)
            for oid, sha, run_ts, status in self.outcomes
            if oid == order_id
        ]


class StatefulFakeDatabase:
    """The BatchDatabase facade backed by state that survives across runs.

    ``published()`` answers from the ledger's outcomes. ``publish`` commits
    the promotion (the run becomes RESUME to ``classify``, and its tables
    become the order's) and only then can fail as the reader proof or the
    summary would; ``classify`` returns RESUME only for a committed run and
    treats any other as ambiguous, which recognition never accepts. Faults
    are one-shot: ``faults[(call, order_id)]`` is an exception, or a callable
    returning one, raised the first time that call is made for that order.
    """

    def __init__(self) -> None:
        self.calls: list[tuple] = []
        self.ledger = StatefulLedger(self)
        self.faults: dict[tuple[str, str | None], object] = {}
        self.committed: dict[tuple[str, str], tuple[str, tuple[str, ...]]] = {}
        self.owner_of: dict[str, str] = {}

    def record(self, *call) -> None:
        self.calls.append(call)

    def fault(self, name: str, key: str | None, *args) -> None:
        error = self.faults.pop((name, key), None)
        if error is None:
            return
        if not isinstance(error, BaseException):
            error = error(*args)
        raise error

    def names(self, since: int = 0) -> list[str]:
        return [call[0] for call in self.calls[since:]]

    def order_calls(self, name: str, since: int = 0) -> list[str]:
        return [call[1] for call in self.calls[since:] if call[0] == name]

    @contextlib.contextmanager
    def lock(self):
        self.record("lock")
        self.fault("lock", None)
        try:
            yield self
        finally:
            self.record("unlock")

    def check_alive(self):
        self.record("check_alive")

    def preflight(self, dry_run):
        self.record("preflight", dry_run)

    def published(self, order_id, sha256):
        self.record("published", order_id, sha256)
        self.fault("published", order_id)
        return any(
            sha == sha256 and status in _PUBLISHED_STATUSES
            for sha, _run_ts, status in self.ledger.published_outcomes(order_id)
        )

    def classify(self, run_ts, manifest_digest, target_tables):
        self.record("classify", run_ts, manifest_digest, target_tables)
        if (run_ts, manifest_digest) not in self.committed:
            raise publish.PublicationAmbiguous()
        return publish.PublicationClassification(
            verdict=publish.PublicationVerdict.RESUME,
            cases=(publish.LayerCase.RESUMABLE,) * len(target_tables),
            records=(),
        )

    def owners(self, target_tables):
        self.record("owners", target_tables)
        return {table: self.owner_of.get(table) for table in target_tables}

    def preflight_ownership(self, order_id, target_tables):
        self.record("preflight_ownership", order_id, target_tables)
        self.fault("preflight_ownership", order_id, target_tables)

    def stage(self, discovered):
        order_id = discovered.manifest.order_id
        self.record("stage", order_id, discovered.run_timestamp)
        # The real load leaves one ogr2ogr diagnostics log per layer.
        (discovered.run_directory / "db_load_staged_layer.stderr").write_text("", "utf-8")
        self.fault("stage", order_id, discovered)

    def publish(self, order_id, acquired, discovered):
        self.record("publish", order_id, discovered.run_timestamp)
        self.fault("publish", order_id, discovered.target_tables)
        # The promotion commits here, independent of what follows.
        self.committed[(discovered.run_timestamp, discovered.manifest_digest)] = (
            order_id,
            discovered.target_tables,
        )
        for table in discovered.target_tables:
            self.owner_of[table] = order_id
        self.fault("publish_after_commit", order_id, discovered.target_tables)
        (discovered.run_directory / "summary.json").write_text(
            json.dumps({"order_id": order_id}), "utf-8"
        )

    def verify_reader(self, target_tables):
        self.record("verify_reader", target_tables)
        self.fault("verify_reader", None)

    def last_published(self, order_id):
        self.record("last_published", order_id)
        return None

    def owned_tables(self, order_id):
        self.record("owned_tables", order_id)
        return tuple(sorted(t for t, owner in self.owner_of.items() if owner == order_id))

    def staging_tables(self):
        self.record("staging_tables")
        return ()


# --------------------------------------------------------------- the case


def _keep_list_only(run_directory: Path) -> bool:
    return all(
        path.name in KEEP_NAMES
        or (path.name.startswith("db_load_") and path.name.endswith(".stderr"))
        for path in run_directory.iterdir()
    )


class _FaultCase(unittest.TestCase):
    """A temp root R with the shipped vicmap.toml, a separate drop folder,
    StatefulFakeDatabase and fake download sessions."""

    def setUp(self):
        self.fresh()

    def fresh(self) -> None:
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
        self.database = StatefulFakeDatabase()
        self.sessions: list[_FakeSession] = []
        self.download_faults: dict[str, Callable[[str], object]] = {}
        self.payloads: dict[str, bytes] = {}
        self.environ = dict(PRODUCTION_ENVIRON)

    def write_config(self, drop_dir: Path | None) -> None:
        text = SHIPPED_CONFIG.read_text("utf-8")
        if drop_dir is not None:
            text = text.rstrip("\n") + f'\n\n[operator_zips]\ndrop_dir = "{drop_dir}"\n'
        self.config_path.write_text(text, "utf-8")

    def session_factory(self):
        session = _FakeSession(self.download_faults, self.payloads)
        self.sessions.append(session)
        return session

    def canaries(self) -> tuple[str, ...]:
        return (
            "graph-id-",
            "https://",
            HOST,
            str(self.root),
            str(self.drop_dir),
            tempfile.gettempdir(),
            DB_PASSWORD,
            READER_PASSWORD,
        )

    def assert_redacted(self, text: str) -> None:
        for forbidden in self.canaries():
            self.assertNotIn(forbidden, text)

    def run_cli(self, graph, *extra, at: datetime = RUN_TIME):
        """One run of the REAL CLI at ``at``; stdout and stderr are always
        scanned for the canaries, also when the run raises."""

        stdout, stderr = io.StringIO(), io.StringIO()
        factory = functools.partial(
            batch.production_runtime,
            database=self.database,
            session_factory=self.session_factory,
        )
        try:
            with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                code = run_baseline.main(
                    ["--config", str(self.config_path), *extra],
                    graph_factory=graph.factory,
                    clock=lambda: at,
                    environ=self.environ,
                    batch_runtime_factory=factory,
                )
        finally:
            self.out, self.err = stdout.getvalue(), stderr.getvalue()
            self.assert_redacted(self.out)
            self.assert_redacted(self.err)
        return code, self.out, self.err

    @staticmethod
    def lines(text: str) -> list[dict]:
        return [json.loads(line) for line in text.splitlines() if line.strip()]

    def report_dir(self, at: datetime = RUN_TIME) -> Path:
        return self.root / "reports" / report_directory_name(at)

    def batch_report(self, at: datetime = RUN_TIME) -> dict:
        text = (self.report_dir(at) / "batch.json").read_text("utf-8")
        self.assert_redacted(text)
        return json.loads(text)

    def report_row(self, built: dict, order_id: str) -> dict:
        (found,) = [row for row in built["orders"] if row["order_id"] == order_id]
        return found

    def rows(self, at: datetime = RUN_TIME) -> dict[str, batch.OrderOutcome]:
        return self.database.ledger.rows(report_directory_name(at))

    def summary(self, at: datetime = RUN_TIME) -> dict[str, tuple]:
        return {
            order_id: (
                outcome.planned_action.value,
                outcome.status.value,
                None if outcome.reason is None else outcome.reason.value,
            )
            for order_id, outcome in self.rows(at).items()
        }

    def expected_exit(self, at: datetime = RUN_TIME) -> int:
        return batch_plan.exit_code([outcome.status for outcome in self.rows(at).values()])

    def run_directories(self, order_id: str) -> list[Path]:
        base = self.runs / order_id
        if not base.is_dir():
            return []
        return sorted(path for path in base.iterdir() if path.is_dir())

    def zip_path(self, order_id: str) -> Path:
        return self.artifacts / f"Order_{order_id}.zip"

    def sidecar_path(self, order_id: str) -> Path:
        return self.artifacts / f"Order_{order_id}{download.PROVENANCE_SIDECAR_SUFFIX}"

    def requests_made(self) -> int:
        return sum(len(session.urls) for session in self.sessions)

    def lock_is_free(self) -> bool:
        runlock.acquire_run_lock(self.runs).close()
        return True

    def runs_snapshot(self) -> dict:
        return {
            str(path.relative_to(self.runs)): path.stat().st_mtime_ns
            for path in sorted(self.runs.rglob("*"))
            if path.name != ".batch.lock"
        }


# ======================================================================
# Task 1 (tracer): two-run recovery (OPS-02, D-159, D-162, D-164)
# ======================================================================

FIRST = RUN_TIME
SECOND = RUN_TIME + timedelta(hours=1)
THIRD = RUN_TIME + timedelta(hours=2)


class RecoveryTracerTest(_FaultCase):
    """A re-run skips what is published, retries what failed from the zip on
    disk and keeps waiting for a missing zip; nothing is retried inside a
    run (D-162)."""

    def _inbox(self):
        return _FakeGraph(
            [
                _message("AAA111", DOWNLOADABLE_RECEIVED - timedelta(hours=2)),
                _message("BBB222", DOWNLOADABLE_RECEIVED),
                _message("CCC333", EXPIRED_RECEIVED),
            ]
        )

    def _once_per_order(self, since: int) -> None:
        # D-162: no order reaches any step twice inside one run.
        for name in STEP_CALLS:
            seen = self.database.order_calls(name, since)
            self.assertEqual(len(seen), len(set(seen)), name)

    def test_rerun_skips_published_and_retries_failed(self):
        self.write_config(self.drop_dir)
        graph = self._inbox()
        failure = staging.LoadFailed(diagnostics_file="db_load_staged_layer.stderr")
        failure.staging_table = "vmadd_address_20261118t000001z"
        self.database.faults[("stage", "BBB222")] = failure
        db = self.database

        # -- run 1: A published, B fails at its stage step, C waits ------
        mark, graph_before, requests_before = len(db.calls), graph.factory_calls, 0
        code, stdout, stderr = self.run_cli(graph, at=FIRST)

        self.assertEqual(
            {
                "AAA111": ("download", "published", None),
                "BBB222": ("download", "failed", "db_load_failed"),
                "CCC333": ("wait_for_zip", "waiting_for_zip", "awaiting_operator_zip"),
            },
            self.summary(FIRST),
        )
        self.assertEqual(1, code)
        self.assertEqual(self.expected_exit(FIRST), code)
        (line,) = self.lines(stderr)
        self.assertEqual(("db_load_failed", "BBB222"), (line["reason"], line["order_id"]))
        # One scan plus one re-fetch per downloadable order; two downloads.
        self.assertEqual(3, graph.factory_calls - graph_before)
        self.assertEqual(2, self.requests_made() - requests_before)
        self.assertEqual(["AAA111", "BBB222"], db.order_calls("record_intake", mark))
        self.assertEqual(["AAA111", "BBB222"], db.order_calls("stage", mark))
        self.assertEqual(["AAA111"], db.order_calls("publish", mark))
        self.assertEqual(["AAA111"], db.order_calls("record_published", mark))
        self._once_per_order(mark)
        self.assertEqual(["completed_with_failures"], db.ledger.finishes(report_directory_name(FIRST)))
        # B's zip, sidecar and whole run directory stay (D-25).
        self.assertTrue(self.zip_path("BBB222").is_file())
        self.assertTrue(self.sidecar_path("BBB222").is_file())
        (b_first,) = self.run_directories("BBB222")
        self.assertFalse(_keep_list_only(b_first))
        (a_first,) = self.run_directories("AAA111")
        self.assertTrue(_keep_list_only(a_first))
        self.assertFalse(self.zip_path("CCC333").exists())
        self.batch_report(FIRST)

        # -- run 2: A skipped, B retried from the zip on disk, C waits ----
        b_zip = self.zip_path("BBB222").read_bytes()
        mark, graph_before, requests_before = len(db.calls), graph.factory_calls, self.requests_made()
        code, stdout, stderr = self.run_cli(graph, at=SECOND)

        self.assertEqual(
            {
                "AAA111": ("skip_already_published", "skipped_published", "already_published"),
                "BBB222": ("use_zip_on_disk", "published", None),
                "CCC333": ("wait_for_zip", "waiting_for_zip", "awaiting_operator_zip"),
            },
            self.summary(SECOND),
        )
        self.assertEqual(0, code, stderr)
        self.assertEqual(self.expected_exit(SECOND), code)
        self.assertEqual("", stderr)
        # The scan only: no re-fetch, no download.
        self.assertEqual(1, graph.factory_calls - graph_before)
        self.assertEqual(0, self.requests_made() - requests_before)
        self.assertEqual(b_zip, self.zip_path("BBB222").read_bytes())
        # A did no work at all; B was not recognised (its run 1 never
        # committed) and loaded once from the zip on disk.
        for name in STEP_CALLS:
            self.assertNotIn("AAA111", db.order_calls(name, mark), name)
        self.assertEqual(["BBB222"], db.order_calls("stage", mark))
        self.assertEqual(["BBB222"], db.order_calls("publish", mark))
        self.assertEqual(["BBB222"], db.order_calls("record_published", mark))
        self.assertIn(
            b_first.name, [call[1] for call in db.calls[mark:] if call[0] == "classify"]
        )
        self.assertNotIn("verify_reader", db.names(mark))
        self._once_per_order(mark)
        b_second = self.rows(SECOND)["BBB222"]
        self.assertNotEqual(b_first.name, b_second.run_ts)
        self.assertTrue(_keep_list_only(self.runs / "BBB222" / b_second.run_ts))
        self.assertEqual(["completed"], db.ledger.finishes(report_directory_name(SECOND)))
        built = self.batch_report(SECOND)
        self.assertEqual(
            ("skipped_published", "published", "waiting_for_zip"),
            tuple(self.report_row(built, o)["load_status"] for o in ("AAA111", "BBB222", "CCC333")),
        )

        # -- run 3: C's zip arrives in the drop folder and is published ---
        (self.drop_dir / "Order_CCC333.zip").write_bytes(_order_zip("CCC333"))
        mark, graph_before, requests_before = len(db.calls), graph.factory_calls, self.requests_made()
        code, stdout, stderr = self.run_cli(graph, at=THIRD)

        self.assertEqual(
            {
                "AAA111": ("skip_already_published", "skipped_published", "already_published"),
                "BBB222": ("skip_already_published", "skipped_published", "already_published"),
                "CCC333": ("use_supplied_zip", "published", None),
            },
            self.summary(THIRD),
        )
        self.assertEqual(0, code, stderr)
        self.assertEqual(self.expected_exit(THIRD), code)
        self.assertEqual(1, graph.factory_calls - graph_before)
        self.assertEqual(0, self.requests_made() - requests_before)
        self.assertEqual(["CCC333"], db.order_calls("stage", mark))
        self.assertEqual(["CCC333"], db.order_calls("record_published", mark))
        self._once_per_order(mark)
        self.assertEqual([], list(self.drop_dir.iterdir()))
        self.assertEqual(
            {"AAA111": 1, "BBB222": 1, "CCC333": 1},
            {o: len(db.ledger.published_outcomes(o)) for o in ("AAA111", "BBB222", "CCC333")},
        )
        self.batch_report(THIRD)
        self.assertTrue(self.lock_is_free())


# ======================================================================
# Task 2: the three crash windows (OPS-02, D-160, RESEARCH Pattern 11)
# ======================================================================


class CrashWindowTest(_FaultCase):
    """A crash between intake and the last ledger row is recovered by the
    next run, and a committed promotion is never reloaded (PROHIB-33).

    Each window is two runs over the same root, inbox and ledger: the crash
    run is interrupted by a KeyboardInterrupt raised inside one facade call
    (the call's transaction never commits), and the recovery run is a plain
    re-run."""

    def setUp(self):
        super().setUp()
        self.graph = _FakeGraph([_message("BBB222", DOWNLOADABLE_RECEIVED)])

    def _crash(self, call: str) -> Path:
        """Run 1, interrupted in ``call`` for BBB222; returns its run folder."""

        self.database.faults[(call, "BBB222")] = KeyboardInterrupt()
        with self.assertRaises(KeyboardInterrupt):
            self.run_cli(self.graph, at=FIRST)
        run_id = report_directory_name(FIRST)
        self.assertEqual(["interrupted"], self.database.ledger.finishes(run_id))
        self.assertEqual({}, self.database.ledger.rows(run_id))
        self.assertEqual(("unlock",), self.database.calls[-1])
        self.assertTrue(self.lock_is_free())
        self.assertFalse((self.root / "reports").exists())
        # The intake rows were committed before the crash; the zip, its
        # sidecar and the run folder are all still there.
        sha = _sha256(_order_zip("BBB222"))
        self.assertEqual({sha: "BBB222"}, self.database.ledger.artifacts)
        self.assertEqual(_order_zip("BBB222"), self.zip_path("BBB222").read_bytes())
        self.assertTrue(self.sidecar_path("BBB222").is_file())
        (run_directory,) = self.run_directories("BBB222")
        return run_directory

    def _recover(self):
        self.mark = len(self.database.calls)
        self.graph_before = self.graph.factory_calls
        self.requests_before = self.requests_made()
        code, _stdout, stderr = self.run_cli(self.graph, at=SECOND)
        self.assertEqual(0, code, stderr)
        self.assertEqual("", stderr)
        self.assertEqual(self.expected_exit(SECOND), code)
        self.assertEqual(["completed"], self.database.ledger.finishes(report_directory_name(SECOND)))
        return self.rows(SECOND)["BBB222"]

    def _no_work_in_recovery(self):
        self.assertEqual(1, self.graph.factory_calls - self.graph_before)
        self.assertEqual(0, self.requests_made() - self.requests_before)
        names = self.database.names(self.mark)
        for name in STEP_CALLS:
            self.assertNotIn(name, names)

    def test_window_a_interrupt_after_intake_retries_from_the_zip_on_disk(self):
        crashed = self._crash("stage")

        # Nothing was published: no outcome, no committed promotion.
        self.assertEqual([], self.database.ledger.published_outcomes("BBB222"))
        self.assertEqual({}, self.database.committed)
        self.assertNotIn("publish", self.database.names())
        self.assertFalse(_keep_list_only(crashed))

        outcome = self._recover()

        self.assertEqual(
            (PlannedAction.USE_ZIP_ON_DISK, OrderRunStatus.PUBLISHED, None),
            (outcome.planned_action, outcome.status, outcome.reason),
        )
        # The zip on disk, not a new download; the scan only.
        self.assertEqual(1, self.graph.factory_calls - self.graph_before)
        self.assertEqual(0, self.requests_made() - self.requests_before)
        self.assertIn(("classify", crashed.name), [c[:2] for c in self.database.calls[self.mark:]])
        self.assertEqual(["BBB222"], self.database.order_calls("stage", self.mark))
        self.assertEqual(["BBB222"], self.database.order_calls("publish", self.mark))
        self.assertNotEqual(crashed.name, outcome.run_ts)
        self.assertEqual(
            [(_sha256(_order_zip("BBB222")), outcome.run_ts, "published")],
            self.database.ledger.published_outcomes("BBB222"),
        )
        # Kept until the order's success: run 1's folder is still whole.
        self.assertFalse(_keep_list_only(crashed))
        self.assertTrue(_keep_list_only(self.runs / "BBB222" / outcome.run_ts))
        self.assertTrue(self.zip_path("BBB222").is_file())
        self.assertTrue(self.sidecar_path("BBB222").is_file())

    def test_window_b_committed_promotion_is_recognised_without_a_reload(self):
        crashed = self._crash("record_published")

        # The promotion committed; the outcome row did not.
        self.assertEqual(["BBB222"], [order for order, _ in self.database.committed.values()])
        self.assertEqual([], self.database.ledger.published_outcomes("BBB222"))
        self.assertEqual(["BBB222"], self.database.order_calls("record_published"))
        self.assertFalse(_keep_list_only(crashed))  # cleanup never ran
        before = self.runs_snapshot()
        targets = tuple(
            layer["target_table"]
            for layer in json.loads((crashed / "manifest.json").read_text("utf-8"))["layers"]
        )

        outcome = self._recover()

        # D-160 generalised: the REAL recognise_published over run 1's REAL
        # run folder proved the publication; nothing was loaded again.
        self.assertEqual(
            (
                PlannedAction.RECOGNISE_PUBLISHED,
                OrderRunStatus.RECOGNISED,
                batch_plan.PlanReason.PUBLISHED_BY_EARLIER_RUN,
            ),
            (outcome.planned_action, outcome.status, outcome.reason),
        )
        self.assertEqual((crashed.name, targets), (outcome.run_ts, outcome.target_tables))
        calls = self.database.calls[self.mark:]
        self.assertIn(("classify", crashed.name), [c[:2] for c in calls])
        self.assertIn(("owners", targets), calls)
        self.assertIn(("verify_reader", targets), calls)
        self.assertEqual(["BBB222"], self.database.order_calls("record_recognised", self.mark))
        self._no_work_in_recovery()
        self.assertEqual(before, self.runs_snapshot())  # no discovery, no cleanup
        self.assertEqual(
            [(_sha256(_order_zip("BBB222")), crashed.name, "recognised")],
            self.database.ledger.published_outcomes("BBB222"),
        )
        self.assertTrue(self.zip_path("BBB222").is_file())
        self.assertTrue(self.sidecar_path("BBB222").is_file())
        built = self.batch_report(SECOND)
        self.assertEqual("recognised", self.report_row(built, "BBB222")["load_status"])

    def test_window_c_outcome_written_but_run_orders_row_lost_is_skipped(self):
        crashed = self._crash("record_order_result")

        # The order published and was cleaned; only its run_orders row is missing.
        self.assertEqual(
            [(_sha256(_order_zip("BBB222")), crashed.name, "published")],
            self.database.ledger.published_outcomes("BBB222"),
        )
        self.assertTrue(_keep_list_only(crashed))
        before = self.runs_snapshot()

        outcome = self._recover()

        self.assertEqual(
            (
                PlannedAction.SKIP_ALREADY_PUBLISHED,
                OrderRunStatus.SKIPPED_PUBLISHED,
                batch_plan.PlanReason.ALREADY_PUBLISHED,
            ),
            (outcome.planned_action, outcome.status, outcome.reason),
        )
        self._no_work_in_recovery()
        self.assertNotIn("classify", self.database.names(self.mark))
        self.assertNotIn("verify_reader", self.database.names(self.mark))
        self.assertEqual(before, self.runs_snapshot())
        self.assertEqual(1, len(self.database.ledger.published_outcomes("BBB222")))
        self.assertTrue(self.zip_path("BBB222").is_file())


if __name__ == "__main__":
    unittest.main()
