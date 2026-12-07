"""Contract test: the scheduled classifier against what the real CLIs print (RUN-02).

Why this exists. The classifier in ``vicmap_acquire.scheduled`` believes only
closed-vocabulary events and only the shapes it was written for. If a CLI
renames an event, a reason or a field, or changes its exit status, a classifier
tested only against hand-built events would keep passing while the real cycle
quietly mis-classified. Here the real ``run_baseline.main``,
``check_baseline.main`` and ``prune_staging.main`` are called in-process, with
injected fake runtimes, an empty or explicit fake environment and no network,
database or real credential; their captured stdout and stderr are parsed with
``scheduled.parse_event_line`` exactly as the production runner retains
events, and the resulting ``StepRun`` is classified. A drift in any CLI breaks
a test here (research, "Contract test with the real CLIs").

Every scenario also asserts the CLI's own return code, so a future change to an
existing exit status (D-195, D-196: the CLIs keep their exit codes and
``check_baseline`` keeps its verdict) shows up here as well.

The harness pieces are local, trimmed copies of those in ``tests/test_batch.py``
and ``tests/test_completion.py``: no test module imports another.
"""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import select
import shutil
import signal
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from pathlib import Path
from unittest import mock

import check_baseline
import prune_artifacts
import prune_staging
import read_mailbox
import run_baseline
from vicmap_acquire import audit, batch, batch_plan, completion, download, scheduled
from vicmap_acquire.completion import (
    LastDelivery,
    OrderLedger,
    ReaderLogin,
    ReaderOutcome,
    RunSummary,
    TableLedger,
    TableReadProof,
)
from vicmap_acquire.config import ScheduledConfig, load_inventory_config, load_scheduled_config
from vicmap_acquire.evidence import ReasonCode
from vicmap_acquire.graph import MessageMetadata
from vicmap_acquire.report import report_directory_name

PROJECT = Path(__file__).resolve().parent.parent
FIXTURE = PROJECT / "tests" / "fixtures" / "Order_TRACER1.zip"
SHIPPED_CONFIG = PROJECT / "vicmap.toml"


def _requested_closing(name: str, config: Path) -> dict:
    """What the production STEPS row asks of ``name`` under ``config``: the
    expectation a real child's closing line must echo (G-11-2b)."""

    (step,) = [row for row in scheduled.STEPS if row.name == name]
    return dict(step.closing(load_scheduled_config(config)))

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
READY_SUBJECT = "Your DataShare Order {order_id} is ready to download"
RUN_TIME = datetime(2026, 11, 18, 0, 0, tzinfo=timezone.utc)
LIVE_RECEIVED = datetime(2026, 11, 17, 0, 5, tzinfo=timezone.utc)
EXPIRED_RECEIVED = datetime(2026, 8, 19, 0, 5, tzinfo=timezone.utc)
FINGERPRINT_CHARS = 16
HOLDER_READY_SECONDS = 30.0

AWAITING = "awaiting_operator_zip"


# ----------------------------------------------------------- shared helpers


def _step_run(code: int, stdout: str, stderr: str) -> scheduled.StepRun:
    """What the production runner would retain from this child's output."""

    return scheduled.StepRun(
        returncode=code,
        stdout_events=tuple(
            event
            for event in (
                scheduled.parse_event_line(line, stream="stdout")
                for line in stdout.splitlines(keepends=True)
            )
            if event is not None
        ),
        stderr_events=tuple(
            event
            for event in (
                scheduled.parse_event_line(line, stream="stderr")
                for line in stderr.splitlines(keepends=True)
            )
            if event is not None
        ),
        overflow=False,
    )


def _lines(text: str) -> list[dict]:
    return [json.loads(line) for line in text.splitlines() if line.strip()]


def _events(text: str, name: str) -> list[dict]:
    return [line for line in _lines(text) if line.get("event") == name]


def _url(order_id: str, folder: str = "test") -> str:
    return (
        "https://s3.ap-southeast-2.amazonaws.com/cl-isd-prd-datashare-s3-delivery/"
        f"{folder}/Order_{order_id}.zip"
    )


def _ready_mime(order_id: str, url: str, auth: str) -> bytes:
    message = EmailMessage()
    message["From"] = SENDER
    message["To"] = MAILBOX
    message["Subject"] = READY_SUBJECT.format(order_id=order_id)
    message["Authentication-Results"] = auth
    message.set_content(f"Your order is ready.\n\nDownload: {url}\n")
    return message.as_bytes()


def _message(
    order_id: str,
    received: datetime,
    *,
    graph_id: str | None = None,
    auth: str = AUTH_RESULTS_PASS,
    url: str | None = None,
):
    graph_id = graph_id or f"graph-id-{order_id}"
    metadata = MessageMetadata(
        graph_message_id=graph_id,
        received_datetime_utc=received,
        sender=SENDER,
        subject=READY_SUBJECT.format(order_id=order_id),
    )
    return metadata, _ready_mime(order_id, url or _url(order_id), auth)


class _FakeGraph:
    def __init__(self, messages):
        self._metadata = [metadata for metadata, _ in messages]
        self._mime = {metadata.graph_message_id: mime for metadata, mime in messages}

    def factory(self, **kwargs):
        return self

    def iter_message_metadata(self, cutoff_utc):
        yield from self._metadata

    def get_message_mime(self, graph_message_id):
        return self._mime[graph_message_id]


def _fingerprint(order_id: str) -> str:
    return hashlib.sha256(f"graph-id-{order_id}".encode("utf-8")).hexdigest()[:16]


class _RecordingLedger:
    def __init__(self) -> None:
        self.order_results: list[batch.OrderOutcome] = []

    def begin_run(self, run_id):
        pass

    def record_intake(self, row, acquired):
        pass

    def record_published(self, order_id, acquired, discovered):
        pass

    def record_recognised(self, row, local, proof):
        pass

    def record_order_result(self, run_id, outcome):
        self.order_results.append(outcome)

    def finish_run(self, run_id, result, counts):
        pass


# ------------------------------------------------------------------- batch


class _BatchCase(unittest.TestCase):
    """The real ``run_baseline.main`` over a fake inbox and injected steps."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.config_path = self.root / "vicmap.toml"
        shutil.copyfile(SHIPPED_CONFIG, self.config_path)
        self.artifacts = self.root / "artifacts"
        self.ledger = _RecordingLedger()
        self.cleanup_error: BaseException | None = None
        self.lock_error: BaseException | None = None

    def _locks(self):
        if self.lock_error is not None:
            raise self.lock_error
        return contextlib.nullcontext()

    def _acquire(self, row, local, decision):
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

    def _cleanup(self, discovered):
        if self.cleanup_error is not None:
            raise self.cleanup_error
        return 0

    def runtime_factory(self, config_path, environ, *, graph_factory, clock):
        inventory_config = load_inventory_config(config_path)
        run_config = read_mailbox.load_discovery_config(config_path)
        discover = batch.make_discover_step(
            run_config, clock=clock, event_sink=batch.render_event
        )

        def scan():
            return run_baseline.scan_inventory(
                inventory_config, environ, graph_factory=graph_factory, clock=clock
            )

        return batch.BatchRuntime(
            scan=scan,
            fingerprint_hex_chars=inventory_config.fingerprint_hex_chars,
            report_root=inventory_config.report_root,
            locks=self._locks,
            preflight=lambda dry_run: None,
            check_alive=lambda: None,
            ledger=self.ledger,
            local_zip=lambda order_id: batch.read_local_zip(
                run_config.artifacts_dir,
                order_id,
                fingerprint_hex_chars=run_config.fingerprint_hex_chars,
            ),
            published=lambda order_id, sha: False,
            recognition=lambda order_id, local: None,
            acquire=self._acquire,
            ensure_unpack_space=lambda acquired: None,
            discover=discover,
            preflight_ownership=lambda order_id, discovered: None,
            stage=lambda discovered: None,
            publish=lambda order_id, acquired, discovered: None,
            verify_recognised=lambda proof: None,
            cleanup=self._cleanup,
        )

    def run_cli(self, messages):
        graph = _FakeGraph(messages)
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = run_baseline.main(
                ["--config", str(self.config_path)],
                graph_factory=graph.factory,
                clock=lambda: RUN_TIME,
                environ={},
                batch_runtime_factory=self.runtime_factory,
            )
        return code, stdout.getvalue(), stderr.getvalue()

    def classify(self, messages):
        code, stdout, stderr = self.run_cli(messages)
        return code, scheduled.classify_step("batch", _step_run(code, stdout, stderr)), stdout, stderr


class BatchContractTest(_BatchCase):
    def test_a_published_order_is_ok(self):
        code, result, stdout, _ = self.classify([_message("TRC001", LIVE_RECEIVED)])

        self.assertEqual(0, code)
        self.assertEqual("completed", _events(stdout, "batch_run_finished")[0]["result"])
        self.assertEqual(("ok", (), ()), (result.outcome, result.failure_codes, result.standing))

    def test_an_expired_order_with_no_zip_on_disk_is_a_standing_wait(self):
        code, result, stdout, stderr = self.classify([_message("EXP001", EXPIRED_RECEIVED)])

        # run_baseline itself exits 0 for an order that waits for a zip.
        self.assertEqual((0, ""), (code, stderr))
        (record,) = _events(stdout, "batch_order_recorded")
        self.assertEqual(
            ("EXP001", "waiting_for_zip", AWAITING),
            (record["order_id"], record["status"], record["reason"]),
        )
        self.assertEqual("standing", result.outcome)
        self.assertEqual(
            (scheduled.StandingKey(AWAITING, "EXP001"),), result.standing
        )
        self.assertEqual((), result.failure_codes)
        self.assertEqual(frozenset({AWAITING}), result.observed)
        self.assertIsNotNone(result.report_directory)

    def test_an_order_held_for_review_is_hard(self):
        held = [
            _message("HLD001", LIVE_RECEIVED),
            _message(
                "HLD001",
                LIVE_RECEIVED + timedelta(hours=1),
                graph_id="graph-id-HLD001-newer",
                auth=AUTH_RESULTS_DKIM_FAIL,
                url=_url("HLD001", folder="test/forged"),
            ),
        ]

        code, result, stdout, _ = self.classify(held)

        # The CLI exits 0 for a hold; only the scheduled classifier calls it hard.
        self.assertEqual(0, code)
        self.assertEqual(
            "held_for_review", _events(stdout, "batch_order_recorded")[0]["status"]
        )
        self.assertEqual("failed", result.outcome)
        self.assertEqual(("held_for_review",), result.failure_codes)
        self.assertEqual(("HLD001",), result.failed_order_ids)

    def test_a_cleanup_failure_after_publish_is_hard_though_the_cli_exits_zero(self):
        self.cleanup_error = OSError("busy")

        code, result, stdout, stderr = self.classify([_message("TRC001", LIVE_RECEIVED)])

        self.assertEqual(0, code)
        (failure,) = _lines(stderr)
        self.assertEqual("batch_cleanup_failed", failure["reason"])
        (record,) = _events(stdout, "batch_order_recorded")
        self.assertEqual(("published", "batch_cleanup_failed"), (record["status"], record["reason"]))
        self.assertEqual("failed", result.outcome)
        self.assertEqual(("batch_cleanup_failed",), result.failure_codes)
        self.assertEqual(("TRC001",), result.failed_order_ids)

    def test_a_held_lock_is_skipped(self):
        self.lock_error = batch_plan.RunFailure(ReasonCode.BATCH_LOCK_HELD)

        code, result, stdout, stderr = self.classify([_message("TRC001", LIVE_RECEIVED)])

        self.assertEqual((1, ""), (code, stdout))
        (failure,) = _lines(stderr)
        self.assertEqual("batch_lock_held", failure["reason"])
        self.assertEqual("skipped", result.outcome)
        self.assertEqual(("batch_lock_held",), result.skip_codes)
        self.assertEqual((), result.failure_codes)


# -------------------------------------------------------------- completion

REFERENCE_TIME = datetime(2026, 9, 30, 5, 0, tzinfo=timezone.utc)
SIGNATURE = "ab" * 32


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


def _mime(subject: str, body: str) -> bytes:
    message = EmailMessage()
    message["From"] = SENDER
    message["To"] = MAILBOX
    message["Subject"] = subject
    message["Authentication-Results"] = AUTH_RESULTS_PASS
    message.set_content(body)
    return message.as_bytes()


def _inbox_message(graph_id, order_id, received, subject, body):
    metadata = MessageMetadata(
        graph_message_id=graph_id,
        received_datetime_utc=received,
        sender=SENDER,
        subject=subject.format(order_id=order_id),
    )
    return metadata, _mime(subject.format(order_id=order_id), body)


def _ready(order_id, *, signed_hours_ago=1, received=None):
    signed_at = REFERENCE_TIME - timedelta(hours=signed_hours_ago)
    return _inbox_message(
        f"graph-id-{order_id}",
        order_id,
        received or REFERENCE_TIME - timedelta(hours=1),
        READY_SUBJECT,
        f"Your order is ready.\n\nDownload: {_presigned_url(order_id, signed_at, 604800)}\n",
    )


def _expired(order_id):
    # Signed 30 days ago with a 7 day link: past the retention window.
    return _ready(
        order_id, signed_hours_ago=24 * 30, received=REFERENCE_TIME - timedelta(days=30)
    )


def _unrecognised(order_id):
    """Allowlisted mail whose subject matches no template: the scan counts it
    and can never classify it (review WR-01)."""

    return _inbox_message(
        f"graph-id-unrecognised-{order_id}",
        order_id,
        REFERENCE_TIME - timedelta(hours=2),
        "A changed notification subject for {order_id}",
        "Your order may be ready.\n",
    )


def _completion_fingerprint(graph_id: str) -> str:
    from vicmap_acquire import evidence

    return evidence.fingerprint(graph_id, FINGERPRINT_CHARS)


def _ledger(order_id="AAA111", *, tables=None, last_run=None, last_published="default"):
    if tables is None:
        tables = (
            TableLedger(
                target_table="vmadd_address",
                source="publish",
                live_oid=1001,
                marker_oid=1001,
                marker_run_ts="20260930T040000Z",
                loaded_row_count=4,
            ),
        )
    if last_published == "default":
        last_published = LastDelivery(
            run_ts="20260930T040000Z",
            origin="email_download",
            message_fingerprint=_completion_fingerprint(f"graph-id-{order_id}"),
        )
    return OrderLedger(
        order_id=order_id,
        tables=tuple(tables),
        last_run=last_run,
        last_published=last_published,
    )


def _proof():
    return TableReadProof(
        target_table="vmadd_address",
        select_ok=True,
        failure=None,
        spatial=True,
        spatial_row_count=3,
        write_denied=True,
        reltuples=4,
    )


class _Seams:
    """Fake ledger and reader seams for ``CompletionRuntime``."""

    def __init__(self, ledgers=(), proofs=(), *, lock=(False, False)):
        self.ledgers = tuple(ledgers)
        self.proofs = tuple(proofs)
        self.lock = list(lock)

    def lock_held(self):
        return self.lock.pop(0) if self.lock else False

    def read_orders(self, order_ids):
        return tuple(ledger for ledger in self.ledgers if ledger.order_id in order_ids)

    def prove_tables(self, target_tables):
        return ReaderOutcome(
            login=ReaderLogin.OK,
            proofs=tuple(p for p in self.proofs if p.target_table in target_tables),
        )

    def factory(self):
        def build(config_path, environ, *, graph_factory, clock):
            config = load_inventory_config(config_path)

            def scan():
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


class CompletionContractTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.config_path = self.root / "vicmap.toml"
        self.config_path.write_text(_config_text(), encoding="utf-8")

    def classify(self, seams, messages):
        graph = _FakeGraph(messages)
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = check_baseline.main(
                ["--config", str(self.config_path)],
                environ={},
                graph_factory=graph.factory,
                clock=lambda: REFERENCE_TIME,
                runtime_factory=seams.factory(),
            )
        out, err = stdout.getvalue(), stderr.getvalue()
        return code, scheduled.classify_step("completion", _step_run(code, out, err)), out, err

    def test_a_complete_check_is_ok(self):
        code, result, stdout, stderr = self.classify(
            _Seams([_ledger()], [_proof()]), [_ready("AAA111")]
        )

        self.assertEqual((0, ""), (code, stderr))
        self.assertEqual("complete", _lines(stdout)[-1]["result"])
        self.assertEqual(("ok", (), ()), (result.outcome, result.failure_codes, result.standing))

    def test_an_expired_order_waiting_for_a_zip_is_standing(self):
        seams = _Seams(
            [_ledger("EXP111", tables=(), last_run=RunSummary(
                run_id="20260929T040000000000Z",
                status="waiting_for_zip",
                reason=None,
                target_table=None,
                owner_order_id=None,
            ), last_published=None)]
        )

        code, result, stdout, stderr = self.classify(seams, [_expired("EXP111")])

        # check_baseline exits 1 for any incomplete order, including this one.
        self.assertEqual((1, ""), (code, stderr))
        record = _lines(stdout)[0]
        self.assertEqual(
            ("expired", "incomplete", "waiting_for_zip", "supply_zip"),
            (record["scan_status"], record["completion"], record["reason"], record["action"]),
        )
        self.assertEqual("standing", result.outcome)
        self.assertEqual((scheduled.StandingKey(AWAITING, "EXP111"),), result.standing)
        self.assertEqual((), result.failure_codes)
        self.assertEqual(frozenset({AWAITING, "unclassified_mail"}), result.observed)

    def test_unclassified_mail_is_standing_though_check_baseline_exits_one(self):
        seams = _Seams([_ledger()], [_proof()])

        code, result, stdout, stderr = self.classify(
            seams, [_ready("AAA111"), _unrecognised("NEW999")]
        )

        # D-196: check_baseline's own verdict and exit code are unchanged.
        self.assertEqual((1, ""), (code, stderr))
        finished = _lines(stdout)[-1]
        self.assertEqual(("incomplete", 1), (finished["result"], finished["unclassified_mail_count"]))
        self.assertEqual("standing", result.outcome)
        self.assertEqual((scheduled.StandingKey("unclassified_mail", None),), result.standing)
        self.assertEqual((), result.failure_codes)

    def test_a_downloadable_never_processed_order_is_hard(self):
        seams = _Seams(
            [_ledger("AAA111", tables=(), last_run=None, last_published=None)]
        )

        code, result, stdout, stderr = self.classify(seams, [_ready("AAA111")])

        self.assertEqual((1, ""), (code, stderr))
        record = _lines(stdout)[0]
        self.assertEqual(
            ("downloadable", "never_processed", "rerun_batch"),
            (record["scan_status"], record["reason"], record["action"]),
        )
        self.assertEqual("failed", result.outcome)
        self.assertEqual(("completion_incomplete",), result.failure_codes)
        self.assertEqual(("AAA111",), result.failed_order_ids)

    def test_no_in_scope_order_is_hard_even_with_unclassified_mail(self):
        code, result, stdout, _ = self.classify(_Seams(), [_unrecognised("NEW999")])

        self.assertEqual(1, code)
        self.assertEqual(0, _lines(stdout)[-1]["order_count"])
        self.assertEqual("failed", result.outcome)
        self.assertEqual(("completion_no_orders",), result.failure_codes)
        self.assertEqual((), result.standing)

    def test_a_held_lock_is_skipped(self):
        code, result, stdout, stderr = self.classify(
            _Seams([_ledger()], [_proof()], lock=(True,)), [_ready("AAA111")]
        )

        self.assertEqual((1, ""), (code, stdout))
        (failure,) = _lines(stderr)
        self.assertEqual("batch_lock_held", failure["reason"])
        self.assertEqual("skipped", result.outcome)
        self.assertEqual(("batch_lock_held",), result.skip_codes)


# ----------------------------------------------------------- staging prune

_HOLDER_SCRIPT = (
    "import sys, time\n"
    "sys.path.insert(0, sys.argv[1])\n"
    "from pathlib import Path\n"
    "from vicmap_acquire.runlock import acquire_run_lock\n"
    "lock = acquire_run_lock(Path(sys.argv[2]))\n"
    "print('held', flush=True)\n"
    "time.sleep(600)\n"
)


class _Holder:
    """A child process that takes ``<run root>/.batch.lock`` and sleeps (a
    local copy of tests/test_runlock.py's pattern)."""

    def __init__(self, run_root: Path) -> None:
        self.process = subprocess.Popen(
            [sys.executable, "-c", _HOLDER_SCRIPT, str(PROJECT), str(run_root)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        ready, _, _ = select.select([self.process.stdout], [], [], HOLDER_READY_SECONDS)
        line = self.process.stdout.readline() if ready else ""
        if line.strip() != "held":
            self.kill()
            raise AssertionError(f"the holder never reported held: {line!r}")

    def kill(self) -> None:
        if self.process.poll() is None:
            self.process.send_signal(signal.SIGKILL)
        self.process.wait(timeout=30)
        for stream in (self.process.stdout, self.process.stderr):
            if stream is not None:
                stream.close()


class PruneStagingContractTest(unittest.TestCase):
    def test_the_requested_age_is_the_age_the_child_echoes(self):
        (row,) = [step for step in scheduled.STEPS if step.name == "staging_prune"]
        for days in (1, 14, 30, 3650):
            with self.subTest(days=days):
                cfg = ScheduledConfig(
                    keep_superseded=2,
                    report_retention_days=90,
                    staging_retention_days=days,
                    run_retention_days=14,
                    standing_escalation_days=14,
                )
                echoed = int(prune_staging._older_than(f"{days}d").total_seconds())
                self.assertEqual(days * 86400, echoed)
                self.assertEqual(echoed, row.closing(cfg)["older_than_seconds"])

    def test_a_held_run_lock_is_skipped_with_no_database_contact(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = root / "vicmap.toml"
            shutil.copyfile(SHIPPED_CONFIG, config)
            holder = _Holder(root / "runs")
            self.addCleanup(holder.kill)
            stdout, stderr = io.StringIO(), io.StringIO()

            with mock.patch.object(
                audit, "acquire_batch_lock", side_effect=AssertionError("database contact")
            ) as database, contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                code = prune_staging.main(
                    ["--config", str(config), "--older-than", "14d", "--yes"],
                    environ={"VICMAP_DB_PASSWORD": "fake"},
                )

            database.assert_not_called()
            self.assertEqual((1, ""), (code, stdout.getvalue()))
            (failure,) = _lines(stderr.getvalue())
            self.assertEqual("batch_lock_held", failure["reason"])
            result = scheduled.classify_step(
                "staging_prune",
                _step_run(code, stdout.getvalue(), stderr.getvalue()),
                expected_closing=_requested_closing("staging_prune", config),
            )
            self.assertEqual("skipped", result.outcome)
            self.assertEqual(("batch_lock_held",), result.skip_codes)
            self.assertEqual((), result.failure_codes)


class RetentionContractTest(unittest.TestCase):
    """The real ``prune_artifacts.main`` against ``classify_step("retention")``.

    Superseded directories, the lock and (11-05) ``runs/`` run directories are
    exercised: the run and temp kinds the retention plan adds must leave the
    classification of a clean run ``ok`` and of an anomaly ``retention_anomaly``.
    """

    NOW = datetime(2026, 12, 4, 3, 0, 0, 500000, tzinfo=timezone.utc)
    T1 = datetime(2026, 11, 20, 1, 2, 3, 111111, tzinfo=timezone.utc)
    T2 = datetime(2026, 11, 21, 1, 2, 3, 222222, tzinfo=timezone.utc)
    T3 = datetime(2026, 11, 22, 1, 2, 3, 333333, tzinfo=timezone.utc)

    def setUp(self) -> None:
        holder = tempfile.TemporaryDirectory()
        self.addCleanup(holder.cleanup)
        self.root = Path(holder.name).resolve()
        self.artifacts = self.root / "artifacts"
        self.runs = self.root / "runs"
        for directory in (self.artifacts, self.root / "reports", self.runs):
            directory.mkdir()
        self.config = self.root / "vicmap.toml"
        shutil.copyfile(SHIPPED_CONFIG, self.config)

    def superseded(self, moment: datetime, order: str = "A1B2C3") -> Path:
        directory = self.artifacts / f"superseded-{report_directory_name(moment)}"
        directory.mkdir()
        (directory / f"Order_{order}.zip").write_bytes(b"z" * 10)
        (directory / f"Order_{order}.provenance.json").write_bytes(b"{}")
        return directory

    def run_prune(self, *, yes: bool = True) -> tuple[int, str, str]:
        stdout, stderr = io.StringIO(), io.StringIO()
        argv = ["--config", str(self.config), *(["--yes"] if yes else [])]
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = prune_artifacts.main(argv, clock=lambda: self.NOW)
        return code, stdout.getvalue(), stderr.getvalue()

    def test_a_clean_tree_with_one_directory_beyond_keep_is_ok(self):
        oldest = self.superseded(self.T1)
        newer = [self.superseded(self.T2), self.superseded(self.T3)]

        code, stdout, stderr = self.run_prune()

        self.assertEqual((0, ""), (code, stderr))
        self.assertFalse(oldest.exists())
        self.assertTrue(all(path.is_dir() for path in newer))
        result = scheduled.classify_step(
            "retention",
            _step_run(code, stdout, stderr),
            expected_closing=_requested_closing("retention", self.config),
        )
        self.assertEqual("ok", result.outcome)
        self.assertEqual((), result.failure_codes)
        self.assertEqual((), result.skip_codes)
        self.assertEqual((), result.standing)

    def test_a_run_without_yes_classifies_failed(self):
        oldest = self.superseded(self.T1)
        self.superseded(self.T2)
        self.superseded(self.T3)

        code, stdout, stderr = self.run_prune(yes=False)

        self.assertEqual((0, ""), (code, stderr))
        (closing,) = _events(stdout, "artifact_retention_finished")
        self.assertEqual("list", closing["mode"])
        self.assertTrue(oldest.is_dir())
        result = scheduled.classify_step(
            "retention",
            _step_run(code, stdout, stderr),
            expected_closing=_requested_closing("retention", self.config),
        )
        self.assertEqual("failed", result.outcome)
        self.assertEqual(("step_output_unrecognised",), result.failure_codes)

    def test_a_superseded_directory_holding_an_extra_file_is_a_retention_anomaly(self):
        anomaly = self.superseded(self.T3)
        (anomaly / "extra.txt").write_bytes(b"x")

        code, stdout, stderr = self.run_prune()

        self.assertEqual(1, code)
        (failure,) = _lines(stderr)
        self.assertEqual("retention_anomaly", failure["reason"])
        self.assertTrue((anomaly / "extra.txt").is_file())
        result = scheduled.classify_step(
            "retention",
            _step_run(code, stdout, stderr),
            expected_closing=_requested_closing("retention", self.config),
        )
        self.assertEqual("failed", result.outcome)
        self.assertEqual(("retention_anomaly",), result.failure_codes)

    def run_directory(self, order: str, moment: datetime, *, temp: bool = False) -> Path:
        name = moment.strftime("%Y%m%dT%H%M%SZ")
        directory = self.runs / order / ((".tmp-" if temp else "") + name)
        directory.mkdir(parents=True)
        (directory / "stage.bin").write_bytes(b"x" * 10)
        return directory

    def test_old_run_and_temp_directories_are_deleted_and_the_step_is_ok(self):
        old_run = self.run_directory("A1B2C3", self.NOW - timedelta(days=30))
        old_temp = self.run_directory("A1B2C3", self.NOW - timedelta(days=20), temp=True)
        recent = self.run_directory("A1B2C3", self.NOW - timedelta(days=1))

        code, stdout, stderr = self.run_prune()

        self.assertEqual((0, ""), (code, stderr))
        self.assertFalse(old_run.exists() or old_temp.exists())
        self.assertTrue(recent.is_dir())
        result = scheduled.classify_step(
            "retention",
            _step_run(code, stdout, stderr),
            expected_closing=_requested_closing("retention", self.config),
        )
        self.assertEqual("ok", result.outcome)
        self.assertEqual((), result.failure_codes)

    def test_an_unexpected_entry_under_runs_is_a_retention_anomaly(self):
        stray = self.runs / "A1B2C3" / "scratch"
        stray.mkdir(parents=True)

        code, stdout, stderr = self.run_prune()

        self.assertEqual(1, code)
        (failure,) = _lines(stderr)
        self.assertEqual("retention_anomaly", failure["reason"])
        self.assertTrue(stray.is_dir())
        result = scheduled.classify_step(
            "retention",
            _step_run(code, stdout, stderr),
            expected_closing=_requested_closing("retention", self.config),
        )
        self.assertEqual("failed", result.outcome)
        self.assertEqual(("retention_anomaly",), result.failure_codes)

    def test_a_held_batch_lock_is_skipped(self):
        holder = _Holder(self.runs)
        self.addCleanup(holder.kill)
        survivor = self.superseded(self.T1)

        code, stdout, stderr = self.run_prune()

        self.assertEqual((1, ""), (code, stdout))
        (failure,) = _lines(stderr)
        self.assertEqual("batch_lock_held", failure["reason"])
        self.assertTrue(survivor.is_dir())
        result = scheduled.classify_step(
            "retention",
            _step_run(code, stdout, stderr),
            expected_closing=_requested_closing("retention", self.config),
        )
        self.assertEqual("skipped", result.outcome)
        self.assertEqual(("batch_lock_held",), result.skip_codes)
        self.assertEqual((), result.failure_codes)


if __name__ == "__main__":
    unittest.main()
