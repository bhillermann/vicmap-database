"""check_baseline.py and the completion verdict (RPT-04, Plan 10-01).

No database, mailbox or network: the scan runs for real over a fake inbox
(``run_baseline.scan_inventory`` with an injected graph), and the ledger and
reader seams of ``CompletionRuntime`` are fakes that record their calls.
Nothing here connects to a database or reads a real configuration.
"""

from __future__ import annotations

import contextlib
import io
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from pathlib import Path

import check_baseline
import run_baseline
from vicmap_acquire import completion, evidence, report
from vicmap_acquire.completion import (
    Completion,
    CompletionAction,
    CompletionNote,
    CompletionReason,
    EstimateState,
    LastDelivery,
    OrderLedger,
    ReaderLogin,
    ReaderOutcome,
    RunSummary,
    TableLedger,
    TableReadProof,
)
from vicmap_acquire.config import load_inventory_config
from vicmap_acquire.graph import MessageMetadata
from vicmap_acquire.inventory import OrderStatus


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
REFERENCE_TIME = datetime(2026, 9, 30, 5, 0, tzinfo=timezone.utc)
REPORT_DIRECTORY = report.report_directory_name(REFERENCE_TIME)
READY_SUBJECT = "Your DataShare Order {order_id} is ready to download"
CONFIRMATION_SUBJECT = "Your DataShare Order {order_id} is confirmed"
ORDER_ISSUE_SUBJECT = "There was an issue with your DataShare Order {order_id}"
SIGNATURE = "ab" * 32
FINGERPRINT_CHARS = 16


def _config_text() -> str:
    return f"""[mailbox]
address = "{MAILBOX}"
folder = "Inbox"
allowed_senders = ["{SENDER}"]
allowed_order_ids = ["OK0VUZ"]
lookback_days = 15
allow_order_id_mismatch = false
required_authentication_results = ["dkim", "dmarc", "compauth"]

[download]
allowed_hosts = ["s3.ap-southeast-2.amazonaws.com"]
max_bytes = 10737418240
connect_timeout_seconds = 10
read_timeout_seconds = 60
progress_interval_seconds = 5
max_redirects = 5
fingerprint_hex_chars = {FINGERPRINT_CHARS}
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


def _mime(subject: str, body: str, auth_results: str) -> bytes:
    message = EmailMessage()
    message["From"] = SENDER
    message["To"] = MAILBOX
    message["Subject"] = subject
    message["Authentication-Results"] = auth_results
    message.set_content(body)
    return message.as_bytes()


class _FakeGraph:
    """An inbox of (metadata, MIME) pairs; counts its factory calls."""

    def __init__(self, messages):
        self._metadata = [metadata for metadata, _ in messages]
        self._mime = {metadata.graph_message_id: mime for metadata, mime in messages}
        self.factory_calls = 0

    def factory(self, **kwargs):
        self.factory_calls += 1
        return self

    def iter_message_metadata(self, cutoff_utc):
        yield from self._metadata

    def get_message_mime(self, graph_message_id):
        return self._mime[graph_message_id]


def _message(graph_id, order_id, received, subject, body, *, auth_results=AUTH_RESULTS_PASS):
    metadata = MessageMetadata(
        graph_message_id=graph_id,
        received_datetime_utc=received,
        sender=SENDER,
        subject=subject.format(order_id=order_id),
    )
    return metadata, _mime(subject.format(order_id=order_id), body, auth_results)


def _ready(order_id, *, signed_hours_ago=1, received=None, auth_results=AUTH_RESULTS_PASS, graph_id=None):
    signed_at = REFERENCE_TIME - timedelta(hours=signed_hours_ago)
    url = _presigned_url(order_id, signed_at, 604800)
    return _message(
        graph_id or f"graph-id-{order_id}",
        order_id,
        received or REFERENCE_TIME - timedelta(hours=1),
        READY_SUBJECT,
        f"Your order is ready.\n\nDownload: {url}\n",
        auth_results=auth_results,
    )


def _expired(order_id):
    # Signed 30 days ago with a 7 day link: past the retention window.
    return _ready(
        order_id,
        signed_hours_ago=24 * 30,
        received=REFERENCE_TIME - timedelta(days=30),
    )


def _confirmation(order_id):
    return _message(
        f"graph-id-confirm-{order_id}",
        order_id,
        REFERENCE_TIME - timedelta(days=2),
        CONFIRMATION_SUBJECT,
        "Your order is confirmed.\n",
    )


def _order_issue(order_id):
    return _message(
        f"graph-id-issue-{order_id}",
        order_id,
        REFERENCE_TIME - timedelta(days=2),
        ORDER_ISSUE_SUBJECT,
        "There was an issue.\n",
    )


def _aaa111_inbox():
    return [_ready("AAA111")]


def _fingerprint(graph_id: str) -> str:
    return evidence.fingerprint(graph_id, FINGERPRINT_CHARS)


def _table(
    name="vmadd_address",
    *,
    live=1001,
    marker=1001,
    run_ts="20260930T040000Z",
    loaded=4,
    source="publish",
):
    return TableLedger(
        target_table=name,
        source=source,
        live_oid=live,
        marker_oid=marker,
        marker_run_ts=None if marker is None else run_ts,
        loaded_row_count=loaded,
    )


def _delivery(graph_id="graph-id-AAA111", *, origin="email_download", run_ts="20260930T040000Z"):
    return LastDelivery(
        run_ts=run_ts,
        origin=origin,
        message_fingerprint=None if graph_id is None else _fingerprint(graph_id),
    )


def _run(status, *, reason=None, target_table=None, owner=None, run_id="20260929T040000000000Z"):
    return RunSummary(
        run_id=run_id,
        status=status,
        reason=reason,
        target_table=target_table,
        owner_order_id=owner,
    )


def _ledger(order_id="AAA111", *, tables=None, last_run=None, last_published="default"):
    if tables is None:
        tables = (_table(),)
    if last_published == "default":
        last_published = _delivery(f"graph-id-{order_id}")
    return OrderLedger(
        order_id=order_id,
        tables=tuple(tables),
        last_run=last_run,
        last_published=last_published,
    )


def _proof(name="vmadd_address", **overrides):
    fields = dict(
        target_table=name,
        select_ok=True,
        failure=None,
        spatial=True,
        spatial_row_count=3,
        write_denied=True,
        reltuples=4,
    )
    fields.update(overrides)
    return TableReadProof(**fields)


class _Seams:
    """Fake ledger and reader seams that record every call."""

    def __init__(self, ledgers=(), proofs=(), *, login=ReaderLogin.OK, lock=(False, False)):
        self.ledgers = tuple(ledgers)
        self.proofs = tuple(proofs)
        self.login = login
        self.lock = list(lock)
        self.lock_probes = 0
        self.scan_calls = 0
        self.read_calls: list[tuple[str, ...]] = []
        self.prove_calls: list[tuple[str, ...]] = []

    def lock_held(self):
        self.lock_probes += 1
        return self.lock.pop(0) if self.lock else False

    def read_orders(self, order_ids):
        self.read_calls.append(tuple(order_ids))
        return tuple(ledger for ledger in self.ledgers if ledger.order_id in order_ids)

    def prove_tables(self, target_tables):
        self.prove_calls.append(tuple(target_tables))
        return ReaderOutcome(
            login=self.login,
            proofs=tuple(p for p in self.proofs if p.target_table in target_tables),
        )

    def factory(self):
        """A ``runtime_factory`` over the real scan and these seams."""

        def build(config_path, environ, *, graph_factory, clock):
            config = load_inventory_config(config_path)

            def scan():
                self.scan_calls += 1
                return run_baseline.scan_inventory(
                    config, environ, graph_factory=graph_factory, clock=clock
                )

            return completion.CompletionRuntime(
                report_root=config.report_root,
                fingerprint_hex_chars=config.fingerprint_hex_chars,
                lock_held=self.lock_held,
                scan=scan,
                read_orders=self.read_orders,
                prove_tables=self.prove_tables,
            )

        return build


class _CliCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.config_path = self.root / "vicmap.toml"
        self.config_path.write_text(_config_text(), encoding="utf-8")

    def _main(self, seams, messages=None, *, factory=None):
        graph = _FakeGraph(_aaa111_inbox() if messages is None else messages)
        self.graph = graph
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = check_baseline.main(
                ["--config", str(self.config_path)],
                environ={},
                graph_factory=graph.factory,
                clock=lambda: REFERENCE_TIME,
                runtime_factory=seams.factory() if factory is None else factory,
            )
        return code, stdout.getvalue(), stderr.getvalue()

    def _report_directories(self):
        reports = self.root / "reports"
        return sorted(reports.iterdir()) if reports.exists() else []

    def _completion_json(self):
        (directory,) = self._report_directories()
        return json.loads((directory / "completion.json").read_text("utf-8"))


def _lines(text):
    return [json.loads(line) for line in text.splitlines() if line.strip()]


class CompletionTracerTest(_CliCase):
    def test_one_published_readable_order_is_complete(self):
        seams = _Seams([_ledger()], [_proof()])

        code, stdout, stderr = self._main(seams)

        self.assertEqual((0, ""), (code, stderr))
        order_line, finished_line = _lines(stdout)
        self.assertEqual(
            {
                "event": "completion_order_checked",
                "order_id": "AAA111",
                "scan_status": "downloadable",
                "completion": "complete",
                "reason": "complete",
                "table_count": 1,
                "readable_count": 1,
                "action": "not_applicable",
                "notes": [],
            },
            order_line,
        )
        self.assertEqual(
            {
                "event": "completion_check_finished",
                "report_directory": REPORT_DIRECTORY,
                "report_file": "completion.json",
                "result": "complete",
                "order_count": 1,
                "complete_count": 1,
                "incomplete_count": 0,
                "informational_count": 0,
                "untrusted_reference_count": 0,
            },
            finished_line,
        )
        (directory,) = self._report_directories()
        self.assertEqual(REPORT_DIRECTORY, directory.name)
        self.assertEqual(
            ["completion.json", "inventory.json"], sorted(p.name for p in directory.iterdir())
        )
        document = self._completion_json()
        self.assertEqual("complete", document["result"])
        (order,) = document["orders"]
        self.assertEqual("AAA111", order["order_id"])
        (table,) = order["tables"]
        self.assertEqual(
            {
                "select_ok": True,
                "failure": "not_applicable",
                "spatial": True,
                "spatial_row_count": 3,
                "write_denied": True,
            },
            table["reader"],
        )
        self.assertEqual({"state": "matched", "reltuples": 4}, table["estimate"])
        self.assertEqual([("AAA111",)], seams.read_calls)
        self.assertEqual([("vmadd_address",)], seams.prove_calls)
        self.assertEqual(2, seams.lock_probes)

    def test_a_denied_select_is_published_but_not_readable(self):
        proof = _proof(select_ok=False, failure="select_denied", spatial=False,
                       spatial_row_count=None, write_denied=None, reltuples=None)
        seams = _Seams([_ledger()], [proof])

        code, stdout, stderr = self._main(seams)

        self.assertEqual((1, ""), (code, stderr))
        order_line, finished_line = _lines(stdout)
        self.assertEqual("incomplete", order_line["completion"])
        self.assertEqual("select_denied", order_line["reason"])
        self.assertEqual("check_reader_access", order_line["action"])
        self.assertEqual(0, order_line["readable_count"])
        self.assertEqual("incomplete", finished_line["result"])
        self.assertEqual("incomplete", self._completion_json()["result"])


class EstimateStateTest(unittest.TestCase):
    def test_adjacency_is_integer_only(self):
        for reltuples, expected in (
            (100, EstimateState.MATCHED),
            (105, EstimateState.MATCHED),
            (95, EstimateState.MATCHED),
            (106, EstimateState.MISMATCH),
            (94, EstimateState.MISMATCH),
        ):
            with self.subTest(reltuples=reltuples):
                self.assertEqual(expected, completion.estimate_state(reltuples, 100))

    def test_unavailable_is_never_a_failure(self):
        for reltuples, loaded in ((None, 100), (-1, 100), (100, None), (None, None), (-1, None)):
            with self.subTest(reltuples=reltuples, loaded=loaded):
                self.assertEqual(
                    EstimateState.UNAVAILABLE, completion.estimate_state(reltuples, loaded)
                )

    def test_an_empty_table_matches_only_an_empty_estimate(self):
        self.assertEqual(EstimateState.MATCHED, completion.estimate_state(0, 0))
        self.assertEqual(EstimateState.MISMATCH, completion.estimate_state(1, 0))

    def test_tolerance_is_five_percent(self):
        self.assertEqual(5, completion.ROW_ESTIMATE_TOLERANCE_PERCENT)

    def test_bool_and_float_inputs_raise(self):
        for reltuples, loaded in ((True, 100), (100.0, 100), (100, True), (100, 100.0), (100, -1)):
            with self.subTest(reltuples=reltuples, loaded=loaded):
                with self.assertRaises(ValueError):
                    completion.estimate_state(reltuples, loaded)


def _decide(ledger, reader, *, scan_status=OrderStatus.DOWNLOADABLE, fingerprint="default"):
    if fingerprint == "default":
        fingerprint = _fingerprint(f"graph-id-{ledger.order_id}")
    return completion.decide_order(
        ledger, scan_status=scan_status, selected_fingerprint=fingerprint, reader=reader
    )


def _outcome(*proofs, login=ReaderLogin.OK):
    return ReaderOutcome(login=login, proofs=tuple(proofs))


class PublishedPathTest(unittest.TestCase):
    def assertIncomplete(self, verdict, reason, action):
        self.assertEqual(Completion.INCOMPLETE, verdict.completion)
        self.assertEqual(reason, verdict.reason)
        self.assertEqual(action, verdict.action)

    def test_a_published_readable_table_is_complete(self):
        verdict = _decide(_ledger(), _outcome(_proof()))
        self.assertEqual(Completion.COMPLETE, verdict.completion)
        self.assertEqual(CompletionReason.COMPLETE, verdict.reason)
        self.assertIsNone(verdict.action)
        self.assertEqual((), verdict.notes)
        self.assertEqual(1, verdict.readable_count)

    def test_one_table_without_a_marker_names_no_publication_marker(self):
        ledger = _ledger(tables=(_table("a_table"), _table("b_table", marker=None)))
        verdict = _decide(ledger, _outcome(_proof("a_table")))
        self.assertIncomplete(
            verdict,
            CompletionReason.NO_PUBLICATION_MARKER,
            CompletionAction.INVESTIGATE_PUBLISHED_TABLES,
        )
        self.assertEqual(1, verdict.readable_count)

    def test_a_missing_live_table(self):
        verdict = _decide(_ledger(tables=(_table(live=None),)), _outcome(_proof()))
        self.assertIncomplete(
            verdict,
            CompletionReason.TABLE_MISSING,
            CompletionAction.INVESTIGATE_PUBLISHED_TABLES,
        )

    def test_a_replaced_table(self):
        verdict = _decide(_ledger(tables=(_table(live=2002, marker=1001),)), _outcome(_proof()))
        self.assertIncomplete(
            verdict,
            CompletionReason.TABLE_REPLACED_SINCE_PUBLICATION,
            CompletionAction.INVESTIGATE_PUBLISHED_TABLES,
        )
        self.assertFalse(verdict.tables[0].oid_matches)

    def test_a_failed_reader_login(self):
        verdict = _decide(_ledger(), _outcome(login=ReaderLogin.FAILED))
        self.assertIncomplete(
            verdict, CompletionReason.READER_LOGIN_FAILED, CompletionAction.CHECK_READER_ACCESS
        )
        self.assertEqual(ReaderLogin.FAILED, verdict.reader_login)

    def test_proof_failures_map_to_their_reasons(self):
        for failure, reason in (
            ("select_denied", CompletionReason.SELECT_DENIED),
            ("table_missing", CompletionReason.TABLE_MISSING),
            ("query_failed", CompletionReason.READER_QUERY_FAILED),
        ):
            with self.subTest(failure=failure):
                proof = _proof(select_ok=False, failure=failure, write_denied=None)
                verdict = _decide(_ledger(), _outcome(proof))
                self.assertEqual(Completion.INCOMPLETE, verdict.completion)
                self.assertEqual(reason, verdict.reason)

    def test_a_table_the_reader_returned_no_proof_for(self):
        verdict = _decide(_ledger(), _outcome())
        self.assertIncomplete(
            verdict, CompletionReason.READER_QUERY_FAILED, CompletionAction.CHECK_READER_ACCESS
        )

    def test_a_missing_reader_outcome_fails_closed(self):
        verdict = _decide(_ledger(), None)
        self.assertIncomplete(
            verdict, CompletionReason.READER_QUERY_FAILED, CompletionAction.CHECK_READER_ACCESS
        )

    def test_a_write_that_is_not_denied(self):
        for denied in (False, None):
            with self.subTest(write_denied=denied):
                verdict = _decide(_ledger(), _outcome(_proof(write_denied=denied)))
                self.assertIncomplete(
                    verdict,
                    CompletionReason.WRITE_NOT_DENIED,
                    CompletionAction.CHECK_READER_ACCESS,
                )

    def test_a_row_estimate_mismatch(self):
        verdict = _decide(_ledger(), _outcome(_proof(reltuples=40)))
        self.assertIncomplete(
            verdict,
            CompletionReason.ROW_ESTIMATE_MISMATCH,
            CompletionAction.INVESTIGATE_PUBLISHED_TABLES,
        )

    def test_the_first_failing_table_names_the_reason(self):
        ledger = _ledger(tables=(_table("a_table"), _table("b_table")))
        verdict = _decide(
            ledger,
            _outcome(
                _proof("a_table"),
                _proof("b_table", select_ok=False, failure="select_denied", write_denied=None),
            ),
        )
        self.assertEqual(CompletionReason.SELECT_DENIED, verdict.reason)
        self.assertEqual(
            [True, False], [table.readable for table in verdict.tables]
        )

    def test_a_ledger_that_says_published_does_not_make_a_failing_proof_complete(self):
        ledger = _ledger(last_run=_run("published"))
        verdict = _decide(ledger, _outcome(_proof(select_ok=False, failure="select_denied")))
        self.assertEqual(Completion.INCOMPLETE, verdict.completion)

    def test_the_last_run_never_decides_a_published_order(self):
        for status in ("failed", "waiting_for_zip", "held_for_review", "skipped_disk_space"):
            with self.subTest(status=status):
                verdict = _decide(_ledger(last_run=_run(status)), _outcome(_proof()))
                self.assertEqual(Completion.COMPLETE, verdict.completion)

    def test_tables_are_reported_in_target_table_order(self):
        ledger = _ledger(tables=(_table("z_table"), _table("a_table")))
        verdict = _decide(ledger, _outcome(_proof("z_table"), _proof("a_table")))
        self.assertEqual(["a_table", "z_table"], [t.target_table for t in verdict.tables])

    def test_only_downloadable_and_expired_orders_are_decided(self):
        for status in (OrderStatus.NO_READY_NOTIFICATION, OrderStatus.ORDER_ISSUE, "downloadable"):
            with self.subTest(status=status):
                with self.assertRaises(ValueError):
                    _decide(_ledger(), _outcome(_proof()), scan_status=status)

    def test_duplicate_table_names_raise(self):
        with self.assertRaises(ValueError):
            _decide(_ledger(tables=(_table("a_table"), _table("a_table"))), _outcome(_proof("a_table")))

    def test_an_order_with_no_published_delivery_is_never_processed(self):
        ledger = _ledger(tables=(), last_run=None, last_published=None)
        verdict = _decide(ledger, None)
        self.assertIncomplete(
            verdict, CompletionReason.NEVER_PROCESSED, CompletionAction.RERUN_BATCH
        )


class CompletionExitCodeTest(unittest.TestCase):
    def test_exit_code_is_zero_only_for_a_non_empty_all_complete_set(self):
        complete = _decide(_ledger(), _outcome(_proof()))
        incomplete = _decide(_ledger("BBB222", tables=()), None)
        self.assertEqual(0, completion.completion_exit_code((complete,)))
        self.assertEqual(1, completion.completion_exit_code((complete, incomplete)))
        self.assertEqual(1, completion.completion_exit_code(()))


if __name__ == "__main__":
    unittest.main()
