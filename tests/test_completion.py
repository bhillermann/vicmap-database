"""check_baseline.py and the completion verdict (RPT-04, Plan 10-01).

No database, mailbox or network: the scan runs for real over a fake inbox
(``run_baseline.scan_inventory`` with an injected graph), and the ledger and
reader seams of ``CompletionRuntime`` are fakes that record their calls.
Nothing here connects to a database or reads a real configuration.
"""

from __future__ import annotations

import contextlib
import dataclasses
import io
import json
import re
import shutil
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from pathlib import Path
from unittest import mock

import check_baseline
import run_baseline
from vicmap_acquire import audit, completion, completion_runtime, evidence, publish, report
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
from vicmap_acquire.config import AcquisitionFailure, load_inventory_config
from vicmap_acquire.graph import (
    GraphAuthenticationFailed,
    GraphScanFailed,
    MailboxAccessFailed,
    MessageMetadata,
)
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


def _unrecognised(order_id, *, graph_id=None):
    """Mail from the allowlisted sender whose subject matches no template
    (review WR-01): the scan counts it and can never classify it."""

    return _message(
        graph_id or f"graph-id-unrecognised-{order_id}",
        order_id,
        REFERENCE_TIME - timedelta(hours=2),
        "A changed notification subject for {order_id}",
        "Your order may be ready.\n",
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

    def _main(self, seams, messages=None, *, factory=None, graph_factory=None, environ=None):
        graph = _FakeGraph(_aaa111_inbox() if messages is None else messages)
        self.graph = graph
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = check_baseline.main(
                ["--config", str(self.config_path)],
                environ={} if environ is None else environ,
                graph_factory=graph.factory if graph_factory is None else graph_factory,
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
                "unclassified_mail_count": 0,
                "scan_action": "not_applicable",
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
        self.assertEqual("not_applicable", document["scan_action"])
        self.assertEqual(0, document["totals"]["unclassified_mail"])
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


class WritableReaderActionTest(_CliCase):
    """Review WR-02: a reader that can write is the most urgent reader finding
    and its operator action is not the routine reader access check."""

    def test_a_writable_reader_names_revoke_reader_write(self):
        proof = _proof(write_denied=False)
        seams = _Seams([_ledger()], [proof])

        code, stdout, stderr = self._main(seams)

        self.assertEqual((1, ""), (code, stderr))
        order_line, finished_line = _lines(stdout)
        self.assertEqual("write_not_denied", order_line["reason"])
        self.assertEqual("revoke_reader_write", order_line["action"])
        self.assertEqual("incomplete", finished_line["result"])
        document = self._completion_json()
        self.assertEqual(
            [{"action": "revoke_reader_write", "order_id": "AAA111"}],
            document["operator_actions"],
        )

    def test_only_a_writable_reader_maps_to_revoke_reader_write(self):
        mapped = {
            reason: action
            for reason, action in completion._PUBLISHED_PATH_ACTIONS.items()
            if action is CompletionAction.REVOKE_READER_WRITE
        }
        self.assertEqual({CompletionReason.WRITE_NOT_DENIED: CompletionAction.REVOKE_READER_WRITE}, mapped)
        for reason in (
            CompletionReason.READER_LOGIN_FAILED,
            CompletionReason.SELECT_DENIED,
            CompletionReason.READER_QUERY_FAILED,
        ):
            self.assertIs(
                CompletionAction.CHECK_READER_ACCESS, completion._PUBLISHED_PATH_ACTIONS[reason]
            )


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
                    CompletionAction.REVOKE_READER_WRITE,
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
        code = completion.completion_exit_code
        self.assertEqual(0, code((complete,), unrecognised_subject=0))
        self.assertEqual(1, code((complete, incomplete), unrecognised_subject=0))
        self.assertEqual(1, code((), unrecognised_subject=0))

    def test_wr01_unrecognised_subject_mail_exits_one_even_when_all_complete(self):
        complete = _decide(_ledger(), _outcome(_proof()))
        code = completion.completion_exit_code
        self.assertEqual(1, code((complete,), unrecognised_subject=1))
        self.assertEqual(1, code((complete, complete), unrecognised_subject=40))
        self.assertEqual(1, code((), unrecognised_subject=1))

    def test_the_unrecognised_count_is_required_and_validated(self):
        complete = _decide(_ledger(), _outcome(_proof()))
        with self.assertRaises(TypeError):
            completion.completion_exit_code((complete,))
        for bad in (-1, True, 1.0, None, "0"):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    completion.completion_exit_code((complete,), unrecognised_subject=bad)


class UnrecognisedSubjectFailsClosedTest(_CliCase):
    """Review WR-01: allowlisted mail the scan could not classify means the
    check cannot vouch it saw every order, so it is never complete."""

    def test_a_clean_scan_with_one_unrecognised_subject_is_not_complete(self):
        seams = _Seams([_ledger()], [_proof()])

        code, stdout, stderr = self._main(
            seams, [_ready("AAA111"), _unrecognised("NEW999")]
        )

        self.assertEqual((1, ""), (code, stderr))
        order_line, finished_line = _lines(stdout)
        # The order itself is still judged on its own evidence.
        self.assertEqual(("complete", "complete"), (order_line["completion"], order_line["reason"]))
        self.assertEqual("incomplete", finished_line["result"])
        self.assertEqual(1, finished_line["order_count"])
        self.assertEqual(1, finished_line["complete_count"])
        self.assertEqual(0, finished_line["incomplete_count"])
        self.assertEqual(1, finished_line["unclassified_mail_count"])
        self.assertEqual("review_unclassified_mail", finished_line["scan_action"])
        document = self._completion_json()
        self.assertEqual("incomplete", document["result"])
        self.assertEqual(1, document["totals"]["unclassified_mail"])
        self.assertEqual("review_unclassified_mail", document["scan_action"])
        self.assertEqual(1, document["totals"]["complete"])
        self.assertEqual([], document["operator_actions"])
        (directory,) = self._report_directories()
        inventory = json.loads((directory / "inventory.json").read_text("utf-8"))
        self.assertEqual(1, inventory["totals"]["allowlisted_unrecognised_subject"])

    def test_the_count_is_carried_exactly(self):
        seams = _Seams([_ledger()], [_proof()])

        code, stdout, _stderr = self._main(
            seams,
            [
                _ready("AAA111"),
                _unrecognised("NEW111"),
                _unrecognised("NEW222"),
                _unrecognised("NEW333"),
            ],
        )

        self.assertEqual(1, code)
        self.assertEqual(3, _lines(stdout)[-1]["unclassified_mail_count"])
        self.assertEqual(3, self._completion_json()["totals"]["unclassified_mail"])

    def test_an_unrecognised_subject_with_no_orders_still_exits_one(self):
        code, stdout, _stderr = self._main(_Seams(), [_unrecognised("NEW999")])

        self.assertEqual(1, code)
        (finished,) = _lines(stdout)
        self.assertEqual(("incomplete", 0, 1), (finished["result"], finished["order_count"],
                                                finished["unclassified_mail_count"]))
        self.assertEqual("review_unclassified_mail", finished["scan_action"])


class NoDeliveryMappingTest(unittest.TestCase):
    """D-183, D-185, D-190: an order with no published delivery is never
    complete; its newest run_orders row names the reason and the action."""

    CASES = (
        (None, None, CompletionReason.NEVER_PROCESSED, CompletionAction.RERUN_BATCH),
        ("not_processed", None, CompletionReason.NEVER_PROCESSED, CompletionAction.RERUN_BATCH),
        ("waiting_for_zip", "awaiting_operator_zip", CompletionReason.WAITING_FOR_ZIP,
         CompletionAction.SUPPLY_ZIP),
        ("failed", "pub_target_owned_by_other_order", CompletionReason.BLOCKED_BY_COLLISION,
         CompletionAction.RESOLVE_TARGET_TABLE_COLLISION),
        ("failed", "pub_target_unowned", CompletionReason.BLOCKED_BY_COLLISION,
         CompletionAction.RESOLVE_TARGET_TABLE_COLLISION),
        ("failed", "pub_target_not_a_table", CompletionReason.BLOCKED_BY_COLLISION,
         CompletionAction.RESOLVE_TARGET_TABLE_COLLISION),
        ("failed", "db_connection_failed", CompletionReason.FAILED, CompletionAction.RERUN_BATCH),
        ("failed", None, CompletionReason.FAILED, CompletionAction.RERUN_BATCH),
        ("held_for_review", "needs_review_newer_unauthenticated",
         CompletionReason.HELD_FOR_REVIEW,
         CompletionAction.REVIEW_NEWER_UNAUTHENTICATED_MESSAGE),
        ("held_for_review", "needs_review_anomaly", CompletionReason.HELD_FOR_REVIEW,
         CompletionAction.REVIEW_READY_MESSAGE_ANOMALY),
        ("held_for_review", "needs_review_fallback", CompletionReason.HELD_FOR_REVIEW,
         CompletionAction.REVIEW_READY_MESSAGE_ANOMALY),
        ("skipped_disk_space", "batch_insufficient_space_for_download",
         CompletionReason.SKIPPED_DISK_SPACE, CompletionAction.RERUN_BATCH),
        ("published", None, CompletionReason.LEDGER_PUBLISHED_TABLES_MISSING,
         CompletionAction.INVESTIGATE_PUBLISHED_TABLES),
        ("recognised", None, CompletionReason.LEDGER_PUBLISHED_TABLES_MISSING,
         CompletionAction.INVESTIGATE_PUBLISHED_TABLES),
        ("skipped_published", "already_published",
         CompletionReason.LEDGER_PUBLISHED_TABLES_MISSING,
         CompletionAction.INVESTIGATE_PUBLISHED_TABLES),
    )

    def _verdict(self, status, reason, *, tables):
        last_run = None if status is None else _run(
            status, reason=reason, target_table="vmadd_address", owner="BBB222"
        )
        return _decide(_ledger(tables=tables, last_run=last_run, last_published=None), None)

    def test_each_run_status_maps_to_one_reason_and_action(self):
        unmarked = (_table("a_table", marker=None, live=7, source="adoption"),)
        for tables in ((), unmarked):
            for status, reason, expected_reason, expected_action in self.CASES:
                with self.subTest(status=status, reason=reason, owned=len(tables)):
                    verdict = self._verdict(status, reason, tables=tables)
                    self.assertEqual(Completion.INCOMPLETE, verdict.completion)
                    self.assertEqual(expected_reason, verdict.reason)
                    self.assertEqual(expected_action, verdict.action)
                    self.assertEqual((), verdict.notes)
                    self.assertEqual(ReaderLogin.NOT_RUN, verdict.reader_login)
                    self.assertEqual(0, verdict.readable_count)

    def test_only_a_collision_carries_its_target_table_and_owner(self):
        collision = self._verdict("failed", "pub_target_owned_by_other_order", tables=())
        self.assertEqual("vmadd_address", collision.collision_target_table)
        self.assertEqual("BBB222", collision.collision_owner_order_id)
        other = self._verdict("failed", "db_connection_failed", tables=())
        self.assertEqual((None, None), (other.collision_target_table, other.collision_owner_order_id))

    def test_an_adoption_only_table_with_no_run_is_never_processed(self):
        ledger = _ledger(
            tables=(_table("a_table", marker=None, live=7, source="adoption"),),
            last_run=None,
            last_published=None,
        )
        verdict = _decide(ledger, None)
        self.assertEqual(CompletionReason.NEVER_PROCESSED, verdict.reason)
        (table,) = verdict.tables
        self.assertEqual((False, True, False), (table.marker, table.live_table, table.readable))

    def test_an_unknown_run_status_raises(self):
        with self.assertRaises(ValueError):
            _decide(_ledger(tables=(), last_run=_run("mystery"), last_published=None), None)

    def test_a_collision_reaches_completion_json(self):
        class Case(_CliCase):
            def runTest(self):
                pass

        case = Case()
        case.setUp()
        self.addCleanup(case.doCleanups)
        ledger = _ledger(
            tables=(),
            last_run=_run("failed", reason="pub_target_owned_by_other_order",
                          target_table="vmadd_address", owner="BBB222"),
            last_published=None,
        )
        code, stdout, _stderr = case._main(_Seams([ledger]))
        self.assertEqual(1, code)
        order_line, _finished = _lines(stdout)
        self.assertEqual("blocked_by_collision", order_line["reason"])
        self.assertEqual("resolve_target_table_collision", order_line["action"])
        (order,) = case._completion_json()["orders"]
        self.assertEqual(
            {"target_table": "vmadd_address", "owner_order_id": "BBB222"}, order["collision"]
        )
        self.assertEqual(
            {"run_id": "20260929T040000000000Z", "status": "failed",
             "reason": "pub_target_owned_by_other_order"},
            order["last_run"],
        )
        self.assertEqual("none", order["last_published"])


class NotesTest(unittest.TestCase):
    def test_equal_fingerprints_give_no_delivery_note(self):
        verdict = _decide(_ledger(), _outcome(_proof()))
        self.assertEqual((), verdict.notes)

    def test_a_newer_delivery_is_a_note_and_the_order_stays_complete(self):
        verdict = _decide(
            _ledger(), _outcome(_proof()), fingerprint=_fingerprint("graph-id-newer")
        )
        self.assertEqual(Completion.COMPLETE, verdict.completion)
        self.assertEqual((CompletionNote.NEWER_DELIVERY_NOT_LOADED,), verdict.notes)

    def test_an_unknown_fingerprint_on_either_side_is_a_comparison_note(self):
        for selected, published in ((None, "graph-id-AAA111"), ("known", None), (None, None)):
            with self.subTest(selected=selected, published=published):
                ledger = _ledger(last_published=_delivery(published))
                fingerprint = None if selected is None else _fingerprint("graph-id-AAA111")
                verdict = _decide(ledger, _outcome(_proof()), fingerprint=fingerprint)
                self.assertEqual(Completion.COMPLETE, verdict.completion)
                self.assertEqual(
                    (CompletionNote.DELIVERY_COMPARISON_UNAVAILABLE,), verdict.notes
                )

    def test_no_last_published_delivery_is_a_comparison_note(self):
        verdict = _decide(_ledger(last_published=None), _outcome(_proof()))
        self.assertEqual(Completion.COMPLETE, verdict.completion)
        self.assertEqual((CompletionNote.DELIVERY_COMPARISON_UNAVAILABLE,), verdict.notes)

    def test_an_unavailable_estimate_is_a_note_and_the_order_stays_complete(self):
        for reltuples, loaded in ((-1, 4), (None, 4), (4, None)):
            with self.subTest(reltuples=reltuples, loaded=loaded):
                ledger = _ledger(tables=(_table(loaded=loaded),))
                verdict = _decide(ledger, _outcome(_proof(reltuples=reltuples)))
                self.assertEqual(Completion.COMPLETE, verdict.completion)
                self.assertEqual((CompletionNote.ESTIMATE_UNAVAILABLE,), verdict.notes)

    def test_notes_are_sorted_by_value(self):
        ledger = _ledger(tables=(_table(loaded=None),))
        verdict = _decide(ledger, _outcome(_proof()), fingerprint=None)
        self.assertEqual(
            (
                CompletionNote.DELIVERY_COMPARISON_UNAVAILABLE,
                CompletionNote.ESTIMATE_UNAVAILABLE,
            ),
            verdict.notes,
        )

    def test_notes_never_change_a_verdict(self):
        base = _decide(_ledger(), _outcome(_proof()))
        noted = _decide(
            _ledger(tables=(_table(loaded=None),)),
            _outcome(_proof()),
            fingerprint=_fingerprint("graph-id-newer"),
        )
        self.assertEqual((base.completion, base.reason, base.action),
                         (noted.completion, noted.reason, noted.action))

    def test_orders_with_no_marker_carry_no_notes(self):
        verdict = _decide(_ledger(tables=(), last_run=None, last_published=None), None,
                          fingerprint=None)
        self.assertEqual((), verdict.notes)


class InformationalAndActionsTest(_CliCase):
    def _inbox(self):
        return [
            _ready("AAA111"),
            _ready("BBB222"),
            _expired("EXP111"),
            _confirmation("NRN222"),
            _order_issue("ISS333"),
            _ready("DDD444", auth_results=AUTH_RESULTS_DKIM_FAIL),
        ]

    def test_only_downloadable_and_expired_orders_reach_the_seams(self):
        seams = _Seams(
            [
                _ledger("AAA111", tables=(), last_run=_run("failed"), last_published=None),
                _ledger("BBB222", tables=(), last_run=_run("not_processed"), last_published=None),
                _ledger("EXP111", tables=(), last_run=_run("waiting_for_zip"),
                        last_published=None),
            ]
        )

        code, stdout, stderr = self._main(seams, self._inbox())

        self.assertEqual((1, ""), (code, stderr))
        self.assertEqual([("AAA111", "BBB222", "EXP111")], seams.read_calls)
        self.assertEqual([], seams.prove_calls)
        lines = _lines(stdout)
        self.assertEqual(
            [("AAA111", "downloadable"), ("BBB222", "downloadable"), ("EXP111", "expired")],
            [(line["order_id"], line["scan_status"]) for line in lines[:-1]],
        )
        finished = lines[-1]
        self.assertEqual(
            (3, 0, 3, 2, 1),
            (
                finished["order_count"],
                finished["complete_count"],
                finished["incomplete_count"],
                finished["informational_count"],
                finished["untrusted_reference_count"],
            ),
        )
        document = self._completion_json()
        self.assertEqual(
            [
                {"order_id": "ISS333", "scan_status": "order_issue"},
                {"order_id": "NRN222", "scan_status": "no_ready_notification"},
            ],
            document["informational"]["orders"],
        )
        self.assertEqual(
            [{"order_id": "DDD444", "reason": "origin_unauthenticated"}],
            document["informational"]["untrusted_references"],
        )
        self.assertEqual(
            (3, 2, 1), (document["totals"]["orders"], document["totals"]["informational"],
                        document["totals"]["untrusted_references"])
        )
        self.assertEqual(
            [
                {"action": "rerun_batch", "order_id": "AAA111"},
                {"action": "rerun_batch", "order_id": "BBB222"},
                {"action": "supply_zip", "order_id": "EXP111"},
            ],
            document["operator_actions"],
        )
        self.assertEqual({"failed": 1, "never_processed": 1, "waiting_for_zip": 1},
                         {k: v for k, v in document["totals"]["by_reason"].items() if v})

    def test_an_inbox_with_only_informational_orders_exits_one(self):
        seams = _Seams()
        code, stdout, _stderr = self._main(seams, [_confirmation("NRN222")])
        self.assertEqual(1, code)
        self.assertEqual([], seams.read_calls)
        (finished,) = _lines(stdout)
        self.assertEqual((0, "incomplete", 1), (finished["order_count"], finished["result"],
                                                finished["informational_count"]))


def _scan(test, messages):
    root = Path(tempfile.mkdtemp(prefix="completion-scan-"))
    test.addCleanup(lambda: __import__("shutil").rmtree(root, ignore_errors=True))
    path = root / "vicmap.toml"
    path.write_text(_config_text(), encoding="utf-8")
    config = load_inventory_config(path)
    graph = _FakeGraph(messages)
    return run_baseline.scan_inventory(
        config, {}, graph_factory=graph.factory, clock=lambda: REFERENCE_TIME
    )


def _entries(*verdicts):
    return tuple(completion._entry_for(verdict) for verdict in verdicts)


class CompletionReportShapeTest(unittest.TestCase):
    def setUp(self):
        self.result = _scan(self, [_ready("AAA111"), _ready("BBB222"), _confirmation("NRN222")])
        self.a = _decide(_ledger("AAA111"), _outcome(_proof()))
        self.b = _decide(_ledger("BBB222", tables=(), last_run=None, last_published=None), None)

    def _assemble(self, entries):
        return report.assemble_completion_report(
            self.result,
            run_id=REPORT_DIRECTORY,
            entries=entries,
            tolerance_percent=completion.ROW_ESTIMATE_TOLERANCE_PERCENT,
            fingerprint_hex_chars=FINGERPRINT_CHARS,
        )

    def test_wr01_unrecognised_subject_downgrades_an_all_complete_report(self):
        result = dataclasses.replace(
            _scan(self, [_ready("AAA111")]), allowlisted_unrecognised_subject=2
        )
        entries = _entries(_decide(_ledger("AAA111"), _outcome(_proof())))
        document = report.assemble_completion_report(
            result,
            run_id=REPORT_DIRECTORY,
            entries=entries,
            tolerance_percent=completion.ROW_ESTIMATE_TOLERANCE_PERCENT,
            fingerprint_hex_chars=FINGERPRINT_CHARS,
        )
        self.assertEqual("incomplete", document["result"])
        self.assertEqual("review_unclassified_mail", document["scan_action"])
        self.assertEqual(2, document["totals"]["unclassified_mail"])
        self.assertEqual((1, 0), (document["totals"]["complete"], document["totals"]["incomplete"]))
        self.assertIn(document["scan_action"], evidence._COMPLETION_SCAN_ACTIONS)
        self.assertEqual(
            completion.SCAN_ACTION_REVIEW_UNCLASSIFIED_MAIL, document["scan_action"]
        )

    def test_a_bad_unrecognised_count_writes_nothing(self):
        for bad in (-1, True, None):
            with self.subTest(bad=bad):
                result = dataclasses.replace(
                    _scan(self, [_ready("AAA111")]), allowlisted_unrecognised_subject=bad
                )
                with self.assertRaises(ValueError):
                    report.assemble_completion_report(
                        result,
                        run_id=REPORT_DIRECTORY,
                        entries=_entries(_decide(_ledger("AAA111"), _outcome(_proof()))),
                        tolerance_percent=completion.ROW_ESTIMATE_TOLERANCE_PERCENT,
                        fingerprint_hex_chars=FINGERPRINT_CHARS,
                    )

    def test_entries_must_match_the_in_scope_orders_exactly(self):
        entries = _entries(self.a, self.b)
        self._assemble(entries)
        c = _decide(_ledger("CCC333"), _outcome(_proof()))
        for name, bad in (
            ("omitted", entries[:1]),
            ("added", entries + _entries(c)),
            ("duplicated", entries + entries[:1]),
            ("empty", ()),
        ):
            with self.subTest(name):
                with self.assertRaises(ValueError):
                    self._assemble(bad)

    def test_an_entry_whose_scan_status_disagrees_is_refused(self):
        import dataclasses

        entries = _entries(self.a, self.b)
        bad = (dataclasses.replace(entries[0], scan_status="expired"), entries[1])
        with self.assertRaises(ValueError):
            self._assemble(bad)

    def test_unsafe_scalars_raise_before_anything_is_written(self):
        import dataclasses

        entries = _entries(self.a, self.b)
        first, second = entries
        table = first.tables[0]
        reader = table.reader
        published = _entries(
            _decide(_ledger("AAA111", last_run=_run("published")), _outcome(_proof()))
        )[0]
        cases = {
            "slash in target table": dataclasses.replace(
                first, tables=(dataclasses.replace(table, target_table="a/b"),)
            ),
            "unknown reason": dataclasses.replace(first, reason="because"),
            "negative count": dataclasses.replace(
                first, tables=(dataclasses.replace(table, loaded_row_count=-1),)
            ),
            "non-hex fingerprint": dataclasses.replace(
                published, last_published_fingerprint="Z" * FINGERPRINT_CHARS
            ),
            "short fingerprint": dataclasses.replace(
                published, last_published_fingerprint="ab"
            ),
            "unknown note": dataclasses.replace(first, notes=("shrug",)),
            "complete with an action": dataclasses.replace(first, action="rerun_batch"),
            "bool count": dataclasses.replace(
                first, tables=(dataclasses.replace(table, loaded_row_count=True),)
            ),
            "non-bool proof": dataclasses.replace(
                first,
                tables=(dataclasses.replace(table, reader=dataclasses.replace(reader, select_ok=1)),),
            ),
            "unknown reader failure": dataclasses.replace(
                first,
                tables=(dataclasses.replace(table, reader=dataclasses.replace(reader, failure="boom")),),
            ),
            "unknown login": dataclasses.replace(first, reader_login="maybe"),
        }
        for name, bad in cases.items():
            with self.subTest(name):
                with self.assertRaises(ValueError):
                    self._assemble((bad, second))

    def test_orders_tables_notes_and_actions_are_sorted(self):
        ledger_a = _ledger(
            "AAA111", tables=(_table("z_table", loaded=None), _table("a_table", loaded=None))
        )
        a = _decide(ledger_a, _outcome(_proof("z_table"), _proof("a_table")), fingerprint=None)
        document = self._assemble(_entries(self.b, a))
        self.assertEqual(["AAA111", "BBB222"], [o["order_id"] for o in document["orders"]])
        self.assertEqual(
            ["a_table", "z_table"], [t["target_table"] for t in document["orders"][0]["tables"]]
        )
        self.assertEqual(
            ["delivery_comparison_unavailable", "estimate_unavailable"],
            document["orders"][0]["notes"],
        )
        self.assertEqual(
            [{"action": "rerun_batch", "order_id": "BBB222"}], document["operator_actions"]
        )
        self.assertEqual("incomplete", document["result"])

    def test_the_report_is_pure_ascii_and_never_overwritten(self):
        document = self._assemble(_entries(self.a, self.b))
        root = Path(tempfile.mkdtemp(prefix="completion-write-"))
        self.addCleanup(lambda: __import__("shutil").rmtree(root, ignore_errors=True))
        path = report.write_completion_report(root, document)
        self.assertEqual("completion.json", path.name)
        path.read_bytes().decode("ascii")
        self.assertEqual(["completion.json"], [p.name for p in root.iterdir()])
        with self.assertRaises(report.InventoryReportWriteFailed):
            report.write_completion_report(root, document)
        with self.assertRaises(report.InventoryReportWriteFailed):
            report.write_completion_report(root / "other", {"x": "caf\u00e9"})
        self.assertEqual(["completion.json"], [p.name for p in root.iterdir()])


def _with(seams, **overrides):
    """A ``runtime_factory`` building the seams' runtime with some fields replaced."""

    base = seams.factory()

    def build(config_path, environ, *, graph_factory, clock):
        return dataclasses.replace(
            base(config_path, environ, graph_factory=graph_factory, clock=clock), **overrides
        )

    return build


def _raiser(error):
    def raise_it(*args, **kwargs):
        raise error

    return raise_it


class CompletionFailurePathTest(_CliCase):
    def assertOneFailure(self, stderr, reason):
        (line,) = _lines(stderr)
        self.assertEqual("failure", line["event"])
        self.assertEqual(reason, line["reason"])
        self.assertEqual({"event", "stage", "reason", "hint"}, set(line))

    def assertNothingWritten(self):
        self.assertEqual([], self._report_directories())

    def _failing(self, seams, reason, **kwargs):
        code, stdout, stderr = self._main(seams, **kwargs)
        self.assertEqual((1, ""), (code, stdout))
        self.assertOneFailure(stderr, reason)
        self.assertNothingWritten()

    def test_the_lock_held_before_the_scan_never_reaches_the_scan(self):
        seams = _Seams([_ledger()], [_proof()], lock=(True,))
        self._failing(seams, "batch_lock_held")
        self.assertEqual(0, seams.scan_calls)
        self.assertEqual(0, self.graph.factory_calls)
        self.assertEqual(([], []), (seams.read_calls, seams.prove_calls))

    def test_the_lock_taken_during_the_check_discards_the_result(self):
        seams = _Seams([_ledger()], [_proof()], lock=(False, True))
        self._failing(seams, "batch_lock_held")
        self.assertEqual(1, seams.scan_calls)
        self.assertEqual([("vmadd_address",)], seams.prove_calls)

    def test_each_graph_failure_has_its_own_reason_and_no_ledger_read(self):
        for error, reason in (
            (GraphAuthenticationFailed(), "graph_auth_failed"),
            (MailboxAccessFailed(), "mailbox_access_failed"),
            (GraphScanFailed(), "graph_scan_failed"),
        ):
            with self.subTest(reason=reason):
                seams = _Seams([_ledger()], [_proof()])
                self._failing(seams, reason, graph_factory=_raiser(error))
                self.assertEqual(([], []), (seams.read_calls, seams.prove_calls))

    def test_a_scan_that_raises_a_closed_acquisition_failure(self):
        seams = _Seams([_ledger()], [_proof()])
        self._failing(
            seams,
            "config_invalid",
            factory=_with(seams, scan=_raiser(AcquisitionFailure("config_invalid"))),
        )
        self.assertEqual([], seams.read_calls)

    def test_a_ledger_seam_failure_is_its_own_code(self):
        seams = _Seams([_ledger()], [_proof()])
        self._failing(
            seams,
            "db_audit_read_failed",
            factory=_with(seams, read_orders=_raiser(completion.CompletionFailure("db_audit_read_failed"))),
        )
        self.assertEqual([], seams.prove_calls)

    def test_a_reader_seam_failure_is_its_own_code(self):
        seams = _Seams([_ledger()], [_proof()])
        self._failing(
            seams,
            "db_connection_failed",
            factory=_with(seams, prove_tables=_raiser(completion.CompletionFailure("db_connection_failed"))),
        )

    def test_an_unregistered_seam_code_is_internal_failure(self):
        seams = _Seams([_ledger()], [_proof()])
        self._failing(
            seams,
            "internal_failure",
            factory=_with(seams, read_orders=_raiser(completion.CompletionFailure("not_a_reason"))),
        )

    def test_a_report_root_under_a_regular_file(self):
        seams = _Seams([_ledger()], [_proof()])
        blocker = self.root / "blocker"
        blocker.write_text("x", encoding="utf-8")
        self._failing(
            seams,
            "completion_report_write_failed",
            factory=_with(seams, report_root=blocker / "reports"),
        )

    def test_a_completion_write_failure_after_inventory_json_is_written(self):
        seams = _Seams([_ledger()], [_proof()])
        with mock.patch.object(
            report, "write_completion_report", side_effect=report.InventoryReportWriteFailed()
        ):
            code, stdout, stderr = self._main(seams)
        self.assertEqual((1, ""), (code, stdout))
        self.assertOneFailure(stderr, "completion_report_write_failed")
        (directory,) = self._report_directories()
        self.assertEqual(["inventory.json"], [p.name for p in directory.iterdir()])

    def test_an_unexpected_exception_is_internal_failure(self):
        seams = _Seams([_ledger()], [_proof()])
        self._failing(
            seams,
            "internal_failure",
            factory=_with(seams, read_orders=_raiser(RuntimeError("boom /secret/path"))),
        )

    def test_an_unsafe_ledger_value_is_internal_failure_and_writes_nothing(self):
        for bad in (
            _ledger(tables=(_table("Bad/Name"),)),
            _ledger(tables=(_table(loaded=-5),)),
            _ledger(tables=(_table(source="smuggled"),)),
            _ledger(last_run=_run("published", reason="because"), tables=()),
            _ledger(tables=(_table(),), last_published=_delivery(origin="smuggled")),
        ):
            with self.subTest(ledger=bad):
                seams = _Seams([bad], [_proof("Bad/Name"), _proof()])
                self._failing(seams, "internal_failure")

    def test_a_ledger_read_for_the_wrong_orders_is_internal_failure(self):
        seams = _Seams([_ledger("ZZZ999")], [_proof()])
        self._failing(seams, "internal_failure")

    def test_keyboard_interrupt_propagates(self):
        seams = _Seams([_ledger()], [_proof()])
        with self.assertRaises(KeyboardInterrupt):
            self._main(seams, factory=_with(seams, read_orders=_raiser(KeyboardInterrupt())))

    def test_a_runtime_factory_failure_is_reported(self):
        seams = _Seams()

        def broken(config_path, environ, *, graph_factory, clock):
            raise AcquisitionFailure("config_invalid")

        self._failing(seams, "config_invalid", factory=broken)

    def test_help_loads_no_runtime_and_exits_zero(self):
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            with self.assertRaises(SystemExit) as raised:
                check_baseline.main(["--help"], environ={})
        self.assertEqual(0, raised.exception.code)
        self.assertIn("--config", stdout.getvalue())


class CompletionEdgeTest(_CliCase):
    def test_zero_in_scope_orders_writes_an_incomplete_report_and_exits_one(self):
        for messages in ([], [_confirmation("NRN222")], [_order_issue("ISS333")]):
            with self.subTest(messages=len(messages)):
                shutil.rmtree(self.root / "reports", ignore_errors=True)
                seams = _Seams()
                code, stdout, stderr = self._main(seams, messages)
                self.assertEqual((1, ""), (code, stderr))
                (finished,) = _lines(stdout)
                self.assertEqual(
                    ("incomplete", 0, 0, 0),
                    (finished["result"], finished["order_count"], finished["complete_count"],
                     finished["incomplete_count"]),
                )
                document = self._completion_json()
                self.assertEqual(([], "incomplete"), (document["orders"], document["result"]))
                self.assertEqual(([], []), (seams.read_calls, seams.prove_calls))

    def test_an_in_scope_order_owning_no_table_is_incomplete(self):
        seams = _Seams([_ledger(tables=(), last_run=None, last_published=None)])
        code, stdout, _stderr = self._main(seams)
        self.assertEqual(1, code)
        order_line, _finished = _lines(stdout)
        self.assertEqual(
            ("never_processed", "rerun_batch", 0, 0),
            (order_line["reason"], order_line["action"], order_line["table_count"],
             order_line["readable_count"]),
        )

    def test_the_row_estimate_adjacency_through_the_cli(self):
        for reltuples, expected_code, reason in (
            (100, 0, "complete"),
            (105, 0, "complete"),
            (95, 0, "complete"),
            (106, 1, "row_estimate_mismatch"),
            (94, 1, "row_estimate_mismatch"),
        ):
            with self.subTest(reltuples=reltuples):
                shutil.rmtree(self.root / "reports", ignore_errors=True)
                seams = _Seams([_ledger(tables=(_table(loaded=100),))], [_proof(reltuples=reltuples)])
                code, stdout, _stderr = self._main(seams)
                self.assertEqual(expected_code, code)
                self.assertEqual(reason, _lines(stdout)[0]["reason"])

    def test_an_unavailable_estimate_is_a_note_not_a_failure(self):
        for reltuples in (None, -1):
            with self.subTest(reltuples=reltuples):
                shutil.rmtree(self.root / "reports", ignore_errors=True)
                seams = _Seams([_ledger()], [_proof(reltuples=reltuples)])
                code, stdout, _stderr = self._main(seams)
                self.assertEqual(0, code)
                self.assertEqual(["estimate_unavailable"], _lines(stdout)[0]["notes"])
                (table,) = self._completion_json()["orders"][0]["tables"]
                self.assertEqual(
                    {"state": "unavailable", "reltuples": "not_applicable"}, table["estimate"]
                )

    def test_outputs_are_ordered_by_order_id_then_table(self):
        inbox = [_ready("CCC333"), _ready("AAA111"), _ready("BBB222")]
        ledgers = [
            _ledger("CCC333", tables=(_table("z_table"), _table("a_table"))),
            _ledger("AAA111", tables=(_table("m_table"),)),
            _ledger("BBB222", tables=(), last_run=_run("failed"), last_published=None),
        ]
        proofs = [_proof("z_table"), _proof("a_table"), _proof("m_table")]
        seams = _Seams(ledgers, proofs)

        code, stdout, _stderr = self._main(seams, inbox)

        self.assertEqual(1, code)
        lines = _lines(stdout)
        self.assertEqual(
            ["AAA111", "BBB222", "CCC333", None],
            [line.get("order_id") for line in lines],
        )
        self.assertEqual("completion_check_finished", lines[-1]["event"])
        document = self._completion_json()
        self.assertEqual(["AAA111", "BBB222", "CCC333"], [o["order_id"] for o in document["orders"]])
        self.assertEqual(
            ["a_table", "z_table"],
            [t["target_table"] for t in document["orders"][2]["tables"]],
        )
        self.assertEqual([("AAA111", "BBB222", "CCC333")], seams.read_calls)
        self.assertEqual([("a_table", "m_table", "z_table")], seams.prove_calls)


CANARY_PASSWORD = "s3cret-completion-pw"
CANARY_HOST = "db-canary-host.example.internal"


class CompletionRedactionTest(_CliCase):
    def setUp(self):
        super().setUp()
        text = self.config_path.read_text(encoding="utf-8")
        replaced = text.replace('host = "127.0.0.1"', f'host = "{CANARY_HOST}"', 1)
        self.assertNotEqual(text, replaced)
        self.config_path.write_text(replaced, encoding="utf-8")

    def _check(self, seams, *, expect_report, **kwargs):
        environ = {"VICMAP_DB_PASSWORD": CANARY_PASSWORD, "VICMAP_READER_PASSWORD": CANARY_PASSWORD}
        code, stdout, stderr = self._main(seams, environ=environ, **kwargs)
        texts = [stdout, stderr]
        directories = self._report_directories()
        if expect_report:
            (directory,) = directories
            texts.append((directory / "completion.json").read_text("utf-8"))
        else:
            self.assertEqual([], directories)
        for text in texts:
            for secret in (
                CANARY_PASSWORD,
                CANARY_HOST,
                str(self.config_path),
                str(self.root),
                "graph-id",
                "://",
                "http",
                SENDER,
                "datashare",
                "Order_",
                SIGNATURE,
            ):
                self.assertNotIn(secret, text)
        return code

    def test_a_complete_run_leaks_nothing(self):
        self.assertEqual(0, self._check(_Seams([_ledger()], [_proof()]), expect_report=True))

    def test_an_incomplete_run_leaks_nothing(self):
        seams = _Seams([_ledger(tables=(), last_run=_run("failed"), last_published=None)])
        self.assertEqual(1, self._check(seams, expect_report=True))

    def test_every_failure_leaks_nothing(self):
        host_error = RuntimeError(f"{CANARY_HOST} {CANARY_PASSWORD} {self.config_path}")
        for name, kwargs in (
            ("lock", {"seams": _Seams(lock=(True,))}),
            ("graph", {"seams": _Seams(), "graph_factory": _raiser(GraphScanFailed())}),
            ("unexpected", {"seams": _Seams([_ledger()], [_proof()]), "wrap": {"read_orders": _raiser(host_error)}}),
            ("bad ledger", {"seams": _Seams([_ledger(tables=(_table("Bad/Name"),))], [_proof()])}),
        ):
            with self.subTest(name):
                seams = kwargs.pop("seams")
                wrap = kwargs.pop("wrap", None)
                if wrap:
                    kwargs["factory"] = _with(seams, **wrap)
                self.assertEqual(1, self._check(seams, expect_report=False, **kwargs))


REPO_ROOT = Path(__file__).resolve().parent.parent


class CompletionSourceScanTest(unittest.TestCase):
    FORBIDDEN = (
        "write_transaction",
        "record_",
        "INSERT",
        "UPDATE",
        "DELETE",
        "acquire_run_lock",
        "acquire_batch_lock",
        "open(",
    )

    def test_the_cli_and_the_verdict_have_no_write_path(self):
        for relative in ("check_baseline.py", "vicmap_acquire/completion.py"):
            source = (REPO_ROOT / relative).read_text(encoding="utf-8")
            for forbidden in self.FORBIDDEN:
                with self.subTest(file=relative, forbidden=forbidden):
                    self.assertNotIn(forbidden, source)
            # A direct print call only: ``fingerprint(`` ends in the same
            # characters and is not one.
            with self.subTest(file=relative, forbidden="print call"):
                self.assertIsNone(re.search(r"(?<![A-Za-z0-9_])print\(", source))

    def test_no_driver_name_appears(self):
        for relative in ("check_baseline.py", "vicmap_acquire/completion.py"):
            source = (REPO_ROOT / relative).read_text(encoding="utf-8")
            for token in ("psycopg", "psycopg2", "sqlalchemy", "asyncpg", "pg8000"):
                with self.subTest(file=relative, token=token):
                    self.assertNotIn(token, source)


_ENVIRON = {"VICMAP_DB_PASSWORD": "loader-pw-canary", "VICMAP_READER_PASSWORD": "reader-pw-canary"}


def _audit_table(name="vmadd_address", **overrides):
    fields = dict(
        target_table=name,
        source="publish",
        live_oid=1001,
        marker_oid=1001,
        marker_run_ts="20260930T040000Z",
        loaded_row_count=4,
    )
    fields.update(overrides)
    return audit.CompletionTableAudit(**fields)


def _run_record(**overrides):
    fields = dict(
        run_id="20260929T040000000000Z",
        order_id="AAA111",
        status="skipped",
        reason="pub_target_owned_by_other_order",
        artifact_sha256=None,
        message_fingerprint=None,
        run_ts=None,
        review_ack=(),
        target_table="vmadd_other",
        owner_order_id="BBB222",
        link_age_seconds=None,
        download_result=None,
    )
    fields.update(overrides)
    return audit.RunOrderRecord(**fields)


def _published_record(**overrides):
    fields = dict(
        artifact_sha256="d" * 64,
        message_fingerprint="0123456789abcdef",
        origin="operator_zip",
        run_ts="20260928T030000Z",
        status="published",
        published_at=datetime(2026, 9, 28, 3, 5, tzinfo=timezone.utc),
    )
    fields.update(overrides)
    return audit.LastPublishedRecord(**fields)


def _reader_proof(name="vmadd_address", **overrides):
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
    return publish.ReaderTableProof(**fields)


class _CursorStub:
    """A stand-in cursor; the patched audit functions never touch it."""


class ProductionRuntimeTest(unittest.TestCase):
    """production_completion_runtime with every database function patched and
    ``psycopg.connect`` made to fail the test if anything reaches it."""

    KEY = (0x4C495648, 4242)

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.config_path = self.root / "vicmap.toml"
        self.config_path.write_text(_config_text(), encoding="utf-8")

        import psycopg

        connect = mock.patch.object(
            psycopg, "connect", side_effect=AssertionError("a connection was opened")
        )
        connect.start()
        self.addCleanup(connect.stop)

        self.entered = []
        self.cursor = _CursorStub()

        @contextlib.contextmanager
        def fake_read_transaction(policy, password):
            self.entered.append((policy, password))
            yield self.cursor

        for target, replacement in (
            (audit, ("read_transaction", fake_read_transaction)),
        ):
            patcher = mock.patch.object(target, *replacement)
            patcher.start()
            self.addCleanup(patcher.stop)

    def _build(self, environ=None, **kwargs):
        return completion_runtime.production_completion_runtime(
            self.config_path,
            _ENVIRON if environ is None else environ,
            graph_factory=lambda **kw: None,
            clock=lambda: REFERENCE_TIME,
            lock_key=self.KEY,
            **kwargs,
        )

    def test_each_password_missing_or_empty_is_config_invalid_before_the_config_is_read(self):
        for variable in ("VICMAP_DB_PASSWORD", "VICMAP_READER_PASSWORD"):
            for value in (None, ""):
                environ = dict(_ENVIRON)
                if value is None:
                    del environ[variable]
                else:
                    environ[variable] = value
                with self.subTest(variable=variable, value=value):
                    with mock.patch.object(
                        completion_runtime,
                        "load_inventory_config",
                        side_effect=AssertionError("config read"),
                    ), mock.patch.object(
                        completion_runtime.read_mailbox,
                        "load_database_config",
                        side_effect=AssertionError("config read"),
                    ):
                        with self.assertRaises(AcquisitionFailure) as raised:
                            self._build(environ)
                    self.assertEqual("config_invalid", raised.exception.code)

    def test_a_reader_equal_to_the_loader_is_config_invalid(self):
        self.config_path.write_text(
            _config_text().replace(
                'reader_user = "vicmap_reader"', 'reader_user = "vicmap_loader"'
            ),
            encoding="utf-8",
        )

        with self.assertRaises(AcquisitionFailure) as raised:
            self._build()

        self.assertEqual("config_invalid", raised.exception.code)

    def test_an_unreadable_config_is_a_closed_failure(self):
        self.config_path.unlink()

        with self.assertRaises(AcquisitionFailure):
            self._build()

    def test_building_the_runtime_contacts_nothing(self):
        with mock.patch.object(
            audit, "read_completion_audit", side_effect=AssertionError("read")
        ), mock.patch.object(
            audit, "read_batch_lock_held", side_effect=AssertionError("probe")
        ), mock.patch.object(
            publish, "verify_reader_tables", side_effect=AssertionError("proof")
        ):
            runtime = self._build()

        self.assertEqual([], self.entered)
        self.assertEqual(self.root / "reports", runtime.report_root)
        self.assertEqual(FINGERPRINT_CHARS, runtime.fingerprint_hex_chars)

    def test_lock_held_passes_the_injected_key_in_one_read_transaction(self):
        runtime = self._build()
        for answer in (True, False):
            self.entered.clear()
            with self.subTest(answer=answer), mock.patch.object(
                audit, "read_batch_lock_held", return_value=answer
            ) as probe:
                self.assertIs(answer, runtime.lock_held())
            probe.assert_called_once_with(self.cursor, key=self.KEY)
            (policy, password), = self.entered
            self.assertEqual("loader-pw-canary", password)
            self.assertEqual("vicmap", policy.publish_schema)
            self.assertEqual("vicmap_loader", policy.user)

    def test_the_default_key_is_the_production_key(self):
        runtime = completion_runtime.production_completion_runtime(
            self.config_path,
            _ENVIRON,
            graph_factory=lambda **kw: None,
            clock=lambda: REFERENCE_TIME,
        )
        with mock.patch.object(audit, "read_batch_lock_held", return_value=False) as probe:
            runtime.lock_held()
        probe.assert_called_once_with(self.cursor, key=audit.BATCH_LOCK_KEY)

    def test_read_orders_maps_every_field(self):
        records = (
            audit.CompletionOrderAudit(
                order_id="AAA111",
                tables=(
                    _audit_table("vmadd_address"),
                    _audit_table(
                        "vmadd_other",
                        source="adoption",
                        live_oid=2002,
                        marker_oid=None,
                        marker_run_ts=None,
                        loaded_row_count=None,
                    ),
                ),
                last_run=_run_record(),
                last_published=_published_record(),
            ),
            audit.CompletionOrderAudit(
                order_id="BBB222", tables=(), last_run=None, last_published=None
            ),
        )
        runtime = self._build()

        with mock.patch.object(
            audit, "read_completion_audit", return_value=records
        ) as read:
            ledgers = runtime.read_orders(("AAA111", "BBB222"))

        read.assert_called_once_with(
            self.cursor, order_ids=("AAA111", "BBB222"), publish_schema="vicmap"
        )
        self.assertEqual(1, len(self.entered))
        self.assertEqual(
            (
                OrderLedger(
                    order_id="AAA111",
                    tables=(
                        TableLedger(
                            target_table="vmadd_address",
                            source="publish",
                            live_oid=1001,
                            marker_oid=1001,
                            marker_run_ts="20260930T040000Z",
                            loaded_row_count=4,
                        ),
                        TableLedger(
                            target_table="vmadd_other",
                            source="adoption",
                            live_oid=2002,
                            marker_oid=None,
                            marker_run_ts=None,
                            loaded_row_count=None,
                        ),
                    ),
                    last_run=RunSummary(
                        run_id="20260929T040000000000Z",
                        status="skipped",
                        reason="pub_target_owned_by_other_order",
                        target_table="vmadd_other",
                        owner_order_id="BBB222",
                    ),
                    last_published=LastDelivery(
                        run_ts="20260928T030000Z",
                        origin="operator_zip",
                        message_fingerprint="0123456789abcdef",
                    ),
                ),
                OrderLedger(
                    order_id="BBB222", tables=(), last_run=None, last_published=None
                ),
            ),
            ledgers,
        )

    def test_prove_tables_maps_every_field_and_passes_the_reader_credentials(self):
        proofs = (
            _reader_proof("vmadd_address"),
            _reader_proof(
                "vmadd_other",
                select_ok=False,
                failure="select_denied",
                spatial=False,
                spatial_row_count=None,
                write_denied=None,
                reltuples=-1,
            ),
        )
        runtime = self._build()

        with mock.patch.object(
            publish, "verify_reader_tables", return_value=proofs
        ) as verify:
            outcome = runtime.prove_tables(("vmadd_address", "vmadd_other"))

        (policy,), kwargs = verify.call_args
        self.assertEqual("vicmap_reader", policy.reader_user)
        self.assertEqual("vicmap_loader", policy.user)
        self.assertEqual(
            {"reader_password": "reader-pw-canary", "tables": ("vmadd_address", "vmadd_other")},
            kwargs,
        )
        self.assertEqual(ReaderLogin.OK, outcome.login)
        self.assertEqual(
            (
                TableReadProof("vmadd_address", True, None, True, 3, True, 4),
                TableReadProof(
                    "vmadd_other", False, "select_denied", False, None, None, -1
                ),
            ),
            outcome.proofs,
        )
        self.assertEqual([], self.entered)

    def test_a_failed_reader_login_is_data_not_a_failure(self):
        runtime = self._build()

        with mock.patch.object(
            publish, "verify_reader_tables", side_effect=publish.ReaderLoginRefused()
        ):
            outcome = runtime.prove_tables(("vmadd_address",))

        self.assertEqual(ReaderOutcome(ReaderLogin.FAILED, ()), outcome)

    def test_wr03_a_connect_fault_that_is_not_a_refused_login_fails_closed(self):
        # Network, timeout and connection-slot faults reach prove_tables as the
        # plain ReaderRoleUnavailable: no reader_login_failed is ever recorded.
        runtime = self._build()

        with mock.patch.object(
            publish, "verify_reader_tables", side_effect=publish.ReaderRoleUnavailable()
        ):
            with self.assertRaises(completion.CompletionFailure) as raised:
                runtime.prove_tables(("vmadd_address",))

        self.assertEqual("db_connection_failed", raised.exception.code)
        self.assertEqual("db_connection_failed", str(raised.exception))
        self.assertIsNone(raised.exception.__cause__)

    def test_a_reader_verification_failure_is_a_closed_completion_failure(self):
        runtime = self._build()

        with mock.patch.object(
            publish, "verify_reader_tables", side_effect=publish.ReaderVerificationFailed()
        ):
            with self.assertRaises(completion.CompletionFailure) as raised:
                runtime.prove_tables(("vmadd_address",))

        self.assertEqual("reader_verification_failed", raised.exception.code)

    def test_an_audit_failure_from_any_seam_keeps_its_closed_code(self):
        runtime = self._build()
        for error in (audit.ConnectionFailed(), audit.ReadFailed()):
            with self.subTest(error=error.code, seam="lock_held"):
                with mock.patch.object(
                    audit, "read_batch_lock_held", side_effect=error
                ):
                    with self.assertRaises(completion.CompletionFailure) as raised:
                        runtime.lock_held()
                self.assertEqual(error.code, raised.exception.code)
                self.assertEqual(error.code, str(raised.exception))
            with self.subTest(error=error.code, seam="read_orders"):
                with mock.patch.object(
                    audit, "read_completion_audit", side_effect=error
                ):
                    with self.assertRaises(completion.CompletionFailure) as raised:
                        runtime.read_orders(("AAA111",))
                self.assertEqual(error.code, raised.exception.code)
                self.assertIsNone(raised.exception.__cause__)

    def test_a_connection_failure_on_entering_the_transaction_keeps_its_code(self):
        runtime = self._build()

        @contextlib.contextmanager
        def failing(policy, password):
            raise audit.ConnectionFailed()
            yield  # pragma: no cover

        with mock.patch.object(audit, "read_transaction", failing):
            for seam in (runtime.lock_held, lambda: runtime.read_orders(("AAA111",))):
                with self.assertRaises(completion.CompletionFailure) as raised:
                    seam()
                self.assertEqual("db_connection_failed", raised.exception.code)


class CheckBaselineDefaultWiringTest(_CliCase):
    """check_baseline.main with no runtime_factory reaches the production
    runtime, and its database failures end as closed lines."""

    def setUp(self):
        super().setUp()

        @contextlib.contextmanager
        def fake_read_transaction(policy, password):
            yield object()

        patcher = mock.patch.object(audit, "read_transaction", fake_read_transaction)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _default_main(self, environ=None):
        graph = _FakeGraph(_aaa111_inbox())
        self.graph = graph
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = check_baseline.main(
                ["--config", str(self.config_path)],
                environ=_ENVIRON if environ is None else environ,
                graph_factory=graph.factory,
                clock=lambda: REFERENCE_TIME,
            )
        return code, stdout.getvalue(), stderr.getvalue()

    def _ledger_records(self):
        return (
            audit.CompletionOrderAudit(
                order_id="AAA111",
                tables=(_audit_table(),),
                last_run=None,
                last_published=_published_record(),
            ),
        )

    def test_the_default_factory_is_the_production_runtime_called_once(self):
        seams = _Seams([_ledger()], [_proof()])
        graph = _FakeGraph(_aaa111_inbox())
        clock = lambda: REFERENCE_TIME  # noqa: E731
        environ = dict(_ENVIRON)

        with mock.patch.object(
            completion_runtime,
            "production_completion_runtime",
            side_effect=seams.factory(),
        ) as production:
            with contextlib.redirect_stdout(io.StringIO()):
                code = check_baseline.main(
                    ["--config", str(self.config_path)],
                    environ=environ,
                    graph_factory=graph.factory,
                    clock=clock,
                )

        self.assertEqual(0, code)
        production.assert_called_once_with(
            self.config_path, environ, graph_factory=graph.factory, clock=clock
        )

    def test_a_missing_password_is_one_config_invalid_line(self):
        code, stdout, stderr = self._default_main(environ={"VICMAP_DB_PASSWORD": "x"})

        self.assertEqual(1, code)
        self.assertEqual("", stdout)
        (line,) = _lines(stderr)
        self.assertEqual("config_invalid", line["reason"])
        self.assertEqual(0, self.graph.factory_calls)

    def test_a_read_failure_is_one_db_audit_read_failed_line_and_no_report(self):
        with mock.patch.object(audit, "read_batch_lock_held", return_value=False), \
                mock.patch.object(
                    audit, "read_completion_audit", side_effect=audit.ReadFailed()
                ):
            code, stdout, stderr = self._default_main()

        self.assertEqual(1, code)
        self.assertEqual("", stdout)
        (line,) = _lines(stderr)
        self.assertEqual("failure", line["event"])
        self.assertEqual("db_audit_read_failed", line["reason"])
        self.assertEqual([], self._report_directories())
        for secret in ("loader-pw-canary", "reader-pw-canary"):
            self.assertNotIn(secret, stderr)

    def test_a_connection_failure_on_the_first_probe_runs_no_scan(self):
        with mock.patch.object(
            audit, "read_batch_lock_held", side_effect=audit.ConnectionFailed()
        ):
            code, stdout, stderr = self._default_main()

        self.assertEqual(1, code)
        (line,) = _lines(stderr)
        self.assertEqual("db_connection_failed", line["reason"])
        self.assertEqual(0, self.graph.factory_calls)
        self.assertEqual([], self._report_directories())

    def test_a_reader_login_failure_reports_every_published_order(self):
        with mock.patch.object(audit, "read_batch_lock_held", return_value=False), \
                mock.patch.object(
                    audit, "read_completion_audit", return_value=self._ledger_records()
                ), mock.patch.object(
                    publish,
                    "verify_reader_tables",
                    side_effect=publish.ReaderLoginRefused(),
                ):
            code, stdout, stderr = self._default_main()

        self.assertEqual((1, ""), (code, stderr))
        order_line, finished_line = _lines(stdout)
        self.assertEqual("incomplete", order_line["completion"])
        self.assertEqual("reader_login_failed", order_line["reason"])
        self.assertEqual("check_reader_access", order_line["action"])
        self.assertEqual("incomplete", finished_line["result"])
        self.assertEqual("failed", self._completion_json()["orders"][0]["reader_login"])

    def test_wr03_a_reader_connect_fault_writes_no_report_and_no_login_reason(self):
        with mock.patch.object(audit, "read_batch_lock_held", return_value=False), \
                mock.patch.object(
                    audit, "read_completion_audit", return_value=self._ledger_records()
                ), mock.patch.object(
                    publish,
                    "verify_reader_tables",
                    side_effect=publish.ReaderRoleUnavailable(),
                ):
            code, stdout, stderr = self._default_main()

        self.assertEqual((1, ""), (code, stdout))
        (line,) = _lines(stderr)
        self.assertEqual("db_connection_failed", line["reason"])
        self.assertNotIn("reader_login_failed", stdout + stderr)
        self.assertEqual([], self._report_directories())

    def test_a_published_readable_order_is_complete_by_default(self):
        with mock.patch.object(audit, "read_batch_lock_held", return_value=False), \
                mock.patch.object(
                    audit, "read_completion_audit", return_value=self._ledger_records()
                ), mock.patch.object(
                    publish, "verify_reader_tables", return_value=(_reader_proof(),)
                ):
            code, stdout, stderr = self._default_main()

        self.assertEqual((0, ""), (code, stderr))
        order_line, _ = _lines(stdout)
        self.assertEqual("complete", order_line["completion"])

    def test_help_reads_no_config_and_opens_no_connection(self):
        with mock.patch.object(
            completion_runtime,
            "production_completion_runtime",
            side_effect=AssertionError("runtime built"),
        ):
            with contextlib.redirect_stdout(io.StringIO()) as out:
                with self.assertRaises(SystemExit) as raised:
                    check_baseline.main(["--help"], environ={})
        self.assertEqual(0, raised.exception.code)
        self.assertIn("--config", out.getvalue())


class CompletionRuntimeSourceScanTest(unittest.TestCase):
    FORBIDDEN = (
        "write_transaction",
        "record_",
        "INSERT",
        "UPDATE",
        "DELETE",
        "acquire_run_lock",
        "acquire_batch_lock",
        "open(",
    )
    PATH = REPO_ROOT / "vicmap_acquire" / "completion_runtime.py"

    def test_there_is_no_write_path_or_lock_acquisition(self):
        source = self.PATH.read_text(encoding="utf-8")
        for forbidden in self.FORBIDDEN:
            with self.subTest(forbidden=forbidden):
                self.assertNotIn(forbidden, source)
        self.assertIsNone(re.search(r"(?<![A-Za-z0-9_])print\(", source))

    def test_it_never_builds_the_batch_runtime_or_takes_its_locks(self):
        import ast

        names = set()
        for node in ast.walk(ast.parse(self.PATH.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Name):
                names.add(node.id)
            elif isinstance(node, ast.Attribute):
                names.add(node.attr)
            elif isinstance(node, (ast.Import, ast.ImportFrom)):
                names.update(alias.name.split(".")[-1] for alias in node.names)
        for forbidden in ("production_runtime", "_RunLocks", "batch", "BatchLockSession"):
            with self.subTest(forbidden=forbidden):
                self.assertNotIn(forbidden, names)

    def test_no_driver_name_appears(self):
        source = self.PATH.read_text(encoding="utf-8")
        for token in ("psycopg", "psycopg2", "sqlalchemy", "asyncpg", "pg8000"):
            with self.subTest(token=token):
                self.assertNotIn(token, source)


if __name__ == "__main__":
    unittest.main()
