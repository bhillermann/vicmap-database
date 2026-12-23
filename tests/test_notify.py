"""Tests for the failure notifier: ``vicmap_acquire.notify`` and ``notify_failure``.

No test reaches Microsoft Graph: ``notify_failure.main`` takes an
``account_factory`` and these tests hand it a fake that records what a real
O365 account would have been asked to do (the ``tests/test_graph.py`` style).
Every config root is a temporary directory holding the repository's
``vicmap.toml`` plus a ``[notify]`` table; every ``last-run.json`` is written
through the real ``build_last_run`` and ``write_last_run``.
"""

from __future__ import annotations

import dataclasses
import io
import json
import re
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

import requests

import notify_failure
from vicmap_acquire import evidence, notify, scheduled_state
from vicmap_acquire.config import AcquisitionFailure, NotifyConfig, load_config, load_notify_config
from vicmap_acquire.graph import GraphAuthenticationFailed

REPO_ROOT = Path(__file__).resolve().parent.parent
INVOCATION = "0123456789abcdef0123456789abcdef"
OTHER_INVOCATION = "fedcba9876543210fedcba9876543210"
STARTED = datetime(2026, 12, 4, 1, 2, 3, tzinfo=timezone.utc)
FINISHED = datetime(2026, 12, 4, 1, 12, 3, tzinfo=timezone.utc)
NOW = datetime(2026, 12, 4, 1, 12, 9, tzinfo=timezone.utc)
STEP_NAMES = ("retention", "batch", "completion", "staging_prune")
RECIPIENTS = ("operator@example.invalid", "second@example.invalid")
CREDENTIALS = {
    "O365_AUTH_ID": "placeholder-auth-id",
    "O365_AUTH_SECRET": "placeholder-auth-secret",
    "TENANT_ID": "placeholder-tenant",
}
MONITOR = {
    "MONITOR_SERVICE_RESULT": "exit-code",
    "MONITOR_EXIT_CODE": "exited",
    "MONITOR_EXIT_STATUS": "1",
    "MONITOR_INVOCATION_ID": INVOCATION,
}


def notify_table(
    recipients=RECIPIENTS, label="work", renotify_days=3
) -> str:
    rendered = ", ".join(json.dumps(item) for item in recipients)
    return (
        "\n[notify]\n"
        f"recipients = [{rendered}]\n"
        f"label = {json.dumps(label)}\n"
        f"renotify_days = {renotify_days}\n"
    )


def write_config(root: Path, table: str | None = None) -> Path:
    text = (REPO_ROOT / "vicmap.toml").read_text(encoding="utf-8")
    path = root / "vicmap.toml"
    path.write_text(
        text.rstrip("\n") + "\n" + (notify_table() if table is None else table),
        encoding="utf-8",
    )
    return path


def build_record(**overrides) -> dict:
    fields = dict(
        outcome="failed",
        exit_code=1,
        started_at=STARTED,
        finished_at=FINISHED,
        last_success=None,
        report_directory="20261204T010203000000Z",
        steps=[
            {
                "step": name,
                "outcome": "not_run",
                "codes": [],
                "order_ids": [],
                "report_directory": None,
            }
            for name in STEP_NAMES
        ],
        failure_codes=("held_for_review",),
        failed_order_ids=("OK0VUZ",),
        standing_actions=(),
        invocation_id=INVOCATION,
    )
    fields.update(overrides)
    return scheduled_state.build_last_run(**fields)


class _FakeMessage:
    def __init__(self, account, resource, send_result):
        self.account = account
        self.resource = resource
        self.send_result = send_result
        self.to = _FakeRecipients()
        self.subject = None
        self.body = None
        self.body_type = None
        self.send_calls = []

    def send(self, save_to_sent_folder=True):
        self.send_calls.append(save_to_sent_folder)
        if isinstance(self.send_result, BaseException) and not isinstance(
            self.send_result, RuntimeError
        ):
            raise self.send_result
        return self.send_result


class _FakeRecipients:
    def __init__(self):
        self.add_calls = []

    def add(self, value):
        self.add_calls.append(value)


class _FakeAccount:
    is_authenticated = False

    def __init__(self, credentials, **kwargs):
        self.credentials = credentials
        self.kwargs = kwargs
        self.authenticate_calls = []
        self.messages = []
        self.send_result = True

    def authenticate(self, **kwargs):
        self.authenticate_calls.append(kwargs)
        self.is_authenticated = True
        return True

    def new_message(self, resource=None):
        message = _FakeMessage(self, resource, self.send_result)
        self.messages.append(message)
        return message


class _Factory:
    """Records every account built and lets a test choose what ``send`` returns."""

    def __init__(self, send_result=True):
        self.send_result = send_result
        self.accounts: list[_FakeAccount] = []

    def __call__(self, credentials, **kwargs):
        account = _FakeAccount(credentials, **kwargs)
        account.send_result = self.send_result
        self.accounts.append(account)
        return account


def run_main(config: Path, factory, *, environ=None, clock=None):
    stdout = io.StringIO()
    code = notify_failure.main(
        ["--config", str(config)],
        environ={**CREDENTIALS, **MONITOR} if environ is None else environ,
        clock=(lambda: NOW) if clock is None else clock,
        account_factory=factory,
        stdout=stdout,
    )
    return code, stdout.getvalue()


class NotifyTracerTest(unittest.TestCase):
    """Task 1 tracer: a fresh failed record becomes exactly one Text email."""

    def setUp(self) -> None:
        holder = tempfile.TemporaryDirectory()
        self.addCleanup(holder.cleanup)
        self.root = Path(holder.name)
        self.config = write_config(self.root)

    def write_record(self, **overrides) -> None:
        scheduled_state.write_last_run(self.root, build_record(**overrides))

    def test_a_broken_unrelated_config_section_still_sends_the_email(self):
        # WR-02: a config fault in [download] is the likeliest reason the run
        # failed, and the operator must still hear about it.
        self.config.write_text(
            self.config.read_text(encoding="utf-8").replace("[download]", "[downloadx]"),
            encoding="utf-8",
        )
        self.write_record()
        factory = _Factory()

        code, stdout = run_main(self.config, factory)

        self.assertEqual(0, code)
        self.assertEqual(1, len(factory.accounts[0].messages))
        self.assertEqual("sent", json.loads(stdout.splitlines()[-1])["outcome"])

    def test_a_fresh_failed_record_sends_one_text_email_to_every_recipient(self):
        self.write_record()
        factory = _Factory()

        code, stdout = run_main(self.config, factory)

        self.assertEqual(0, code)
        self.assertEqual(1, len(factory.accounts))
        account = factory.accounts[0]
        self.assertEqual(1, len(account.messages))
        message = account.messages[0]
        self.assertEqual([False], message.send_calls)
        self.assertEqual("Text", message.body_type)
        self.assertEqual([list(RECIPIENTS)], message.to.add_calls)
        self.assertEqual(load_config(self.config).mailbox, message.resource)
        self.assertEqual(
            "[vicmap-database work] Scheduled run failed: held_for_review",
            message.subject,
        )
        self.assertIn("systemd: exit-code, status 1\n", message.body)
        self.assertIn("- order OK0VUZ\n", message.body)
        self.assertIn("- held_for_review\n", message.body)
        last = json.loads(stdout.splitlines()[-1])
        self.assertEqual("notify_finished", last["event"])
        self.assertEqual("sent", last["outcome"])
        self.assertEqual("fresh", last["record_state"])
        self.assertEqual("exit-code", last["systemd_result"])
        self.assertEqual("not_applicable", last["failure_code"])
        self.assertEqual(1, len(stdout.splitlines()))

    def test_the_journal_line_carries_no_recipient_mailbox_label_or_url(self):
        self.write_record()

        _code, stdout = run_main(self.config, _Factory())

        mailbox = load_config(self.config).mailbox
        for secret in (*RECIPIENTS, mailbox, "work", "graph.microsoft.com", "@"):
            with self.subTest(secret=secret):
                self.assertNotIn(secret, stdout)

    def test_the_factory_gets_the_credentials_retries_and_timeout(self):
        self.write_record()
        factory = _Factory()

        run_main(self.config, factory)

        account = factory.accounts[0]
        self.assertEqual(
            (CREDENTIALS["O365_AUTH_ID"], CREDENTIALS["O365_AUTH_SECRET"]),
            account.credentials,
        )
        self.assertEqual("credentials", account.kwargs["auth_flow_type"])
        self.assertEqual(CREDENTIALS["TENANT_ID"], account.kwargs["tenant_id"])
        self.assertEqual(0, account.kwargs["request_retries"])
        self.assertEqual(30, account.kwargs["timeout"])
        self.assertEqual(
            [{"requested_scopes": ["https://graph.microsoft.com/.default"]}],
            account.authenticate_calls,
        )

    def test_a_send_that_returns_false_exits_1_with_notify_send_failed(self):
        self.write_record()

        code, stdout = run_main(self.config, _Factory(send_result=False))

        self.assertEqual(1, code)
        lines = stdout.splitlines()
        self.assertEqual(1, len(lines))
        last = json.loads(lines[-1])
        self.assertEqual("failed", last["outcome"])
        self.assertEqual("notify_send_failed", last["failure_code"])
        self.assertEqual("fresh", last["record_state"])

    def test_a_missing_notify_table_exits_1_with_notify_config_invalid(self):
        config = write_config(self.root, table="")
        factory = _Factory()

        code, stdout = run_main(config, factory)

        self.assertEqual(1, code)
        self.assertEqual([], factory.accounts)
        last = json.loads(stdout.splitlines()[-1])
        self.assertEqual("failed", last["outcome"])
        self.assertEqual("notify_config_invalid", last["failure_code"])
        self.assertEqual("not_read", last["record_state"])
        self.assertEqual("exit-code", last["systemd_result"])

    def test_missing_credentials_count_as_a_failed_send(self):
        self.write_record()
        factory = _Factory()

        code, stdout = run_main(
            self.config, factory, environ={**MONITOR}
        )

        self.assertEqual(1, code)
        self.assertEqual([], factory.accounts)
        self.assertEqual(
            "notify_send_failed", json.loads(stdout.splitlines()[-1])["failure_code"]
        )

    def test_a_factory_that_raises_counts_as_a_failed_send(self):
        self.write_record()

        def broken(*args, **kwargs):
            raise OSError("boom with https://example.invalid/secret")

        code, stdout = run_main(self.config, broken)

        self.assertEqual(1, code)
        self.assertNotIn("boom", stdout)
        self.assertEqual(
            "notify_send_failed", json.loads(stdout.splitlines()[-1])["failure_code"]
        )

    def test_a_stale_record_still_sends_a_did_not_finish_email(self):
        self.write_record(invocation_id=OTHER_INVOCATION)
        factory = _Factory()

        code, stdout = run_main(self.config, factory)

        self.assertEqual(0, code)
        message = factory.accounts[0].messages[0]
        self.assertIn("did not finish", message.body)
        self.assertNotIn("held_for_review", message.body)
        self.assertNotIn("OK0VUZ", message.body)
        self.assertEqual("stale", json.loads(stdout.splitlines()[-1])["record_state"])

    def test_absent_monitor_variables_send_a_result_unknown_email(self):
        self.write_record()
        factory = _Factory()

        code, stdout = run_main(self.config, factory, environ={**CREDENTIALS})

        self.assertEqual(0, code)
        message = factory.accounts[0].messages[0]
        self.assertEqual(
            "[vicmap-database work] Scheduled run failed: result_unknown",
            message.subject,
        )
        self.assertIn("systemd did not report a result", message.body)
        last = json.loads(stdout.splitlines()[-1])
        self.assertEqual("unknown_result", last["record_state"])
        self.assertEqual("unknown", last["systemd_result"])


class GraphMailerTest(unittest.TestCase):
    def mailer(self, send_result=True, credentials=None):
        factory = _Factory(send_result=send_result)
        mailer = notify.GraphMailer(
            CREDENTIALS if credentials is None else credentials,
            "automations@example.invalid",
            account_factory=factory,
        )
        return mailer, factory

    def test_send_returning_true_gives_true(self):
        mailer, factory = self.mailer(True)

        self.assertIs(True, mailer.send(RECIPIENTS, "subject", "body"))

        message = factory.accounts[0].messages[0]
        self.assertEqual("automations@example.invalid", message.resource)
        self.assertEqual([list(RECIPIENTS)], message.to.add_calls)
        self.assertEqual("subject", message.subject)
        self.assertEqual("body", message.body)
        self.assertEqual("Text", message.body_type)
        self.assertEqual([False], message.send_calls)

    def test_anything_but_true_is_a_failed_send(self):
        failures = {
            "False": False,
            "None": None,
            "RuntimeError instance": RuntimeError("Not possible to send"),
            "raised HTTPError": requests.HTTPError("503 Server Error"),
            "raised OSError": OSError("network down"),
            "truthy non-bool": 1,
            "truthy string": "sent",
        }
        for name, result in failures.items():
            with self.subTest(name):
                mailer, _factory = self.mailer(result)
                self.assertIs(False, mailer.send(RECIPIENTS, "subject", "body"))

    def test_a_failed_authentication_is_a_failed_send(self):
        mailer, factory = self.mailer(True)
        factory.accounts[0].authenticate = lambda **kwargs: False

        self.assertIs(False, mailer.send(RECIPIENTS, "subject", "body"))
        self.assertEqual([], factory.accounts[0].messages)

    def test_an_authenticated_account_is_not_authenticated_again(self):
        mailer, factory = self.mailer(True)
        factory.accounts[0].is_authenticated = True

        self.assertIs(True, mailer.send(RECIPIENTS, "subject", "body"))
        self.assertEqual([], factory.accounts[0].authenticate_calls)

    def test_the_factory_gets_zero_retries_a_timeout_and_the_credentials_flow(self):
        _mailer, factory = self.mailer()

        kwargs = factory.accounts[0].kwargs
        self.assertEqual(0, kwargs["request_retries"])
        self.assertEqual(30, kwargs["timeout"])
        self.assertEqual("credentials", kwargs["auth_flow_type"])

    def test_a_blank_credential_raises_before_the_factory_is_called(self):
        for name in CREDENTIALS:
            for blank in ("", "   ", None):
                with self.subTest(name=name, blank=blank):
                    factory = _Factory()
                    with self.assertRaises(GraphAuthenticationFailed):
                        notify.GraphMailer(
                            {**CREDENTIALS, name: blank},
                            "automations@example.invalid",
                            account_factory=factory,
                        )
                    self.assertEqual([], factory.accounts)

    def test_a_blank_mailbox_or_non_mapping_credentials_raise(self):
        factory = _Factory()
        with self.assertRaises(GraphAuthenticationFailed):
            notify.GraphMailer(CREDENTIALS, " ", account_factory=factory)
        with self.assertRaises(GraphAuthenticationFailed):
            notify.GraphMailer(("id", "secret"), "a@example.invalid", account_factory=factory)
        self.assertEqual([], factory.accounts)

    def test_a_factory_failure_is_an_authentication_failure_without_detail(self):
        def broken(*args, **kwargs):
            raise ValueError("secret detail https://example.invalid")

        with self.assertRaises(GraphAuthenticationFailed) as caught:
            notify.GraphMailer(CREDENTIALS, "a@example.invalid", account_factory=broken)
        self.assertNotIn("secret detail", str(caught.exception))
        self.assertIsNone(caught.exception.__cause__)

    def test_provider_logging_is_muted_before_the_account_exists(self):
        import logging

        logging.getLogger("O365").setLevel(logging.DEBUG)
        logging.getLogger("O365").propagate = True

        self.mailer()

        self.assertFalse(logging.getLogger("O365").propagate)
        self.assertGreater(logging.getLogger("O365").level, logging.CRITICAL)

    def test_graph_mailer_has_no_base_class(self):
        self.assertEqual((object,), notify.GraphMailer.__bases__)


class SenderIsMailboxTest(unittest.TestCase):
    """Assumption-delta invariant: the notifier sends as the one [mailbox]
    address CRED-02 scopes the registration to, never as a second key."""

    def test_the_send_resource_is_the_loaded_mailbox_address(self):
        with tempfile.TemporaryDirectory() as holder:
            root = Path(holder)
            config = write_config(root)
            scheduled_state.write_last_run(root, build_record())
            factory = _Factory()

            code, _stdout = run_main(config, factory)

            self.assertEqual(0, code)
            self.assertEqual(
                load_config(config).mailbox, factory.accounts[0].messages[0].resource
            )

    def test_the_notify_table_has_no_sender_key(self):
        from vicmap_acquire import config as config_module

        self.assertEqual(
            frozenset({"recipients", "label", "renotify_days"}),
            config_module._NOTIFY_KEYS,
        )
        self.assertEqual(
            ("recipients", "label", "renotify_days", "mailbox"),
            tuple(config_module.NotifyConfig.__dataclass_fields__),
        )


class NotifyVocabularyTest(unittest.TestCase):
    def test_the_five_closed_sets_are_pinned(self):
        self.assertEqual(frozenset({"sent", "suppressed", "failed"}), evidence._NOTIFY_OUTCOMES)
        self.assertEqual(
            frozenset(
                {"notify_send_failed", "notify_config_invalid", "notify_state_write_failed"}
            ),
            evidence._NOTIFY_FAILURE_CODES,
        )
        self.assertEqual(
            frozenset({"fresh", "stale", "unknown_result", "not_read"}),
            evidence._NOTIFY_RECORD_STATES,
        )
        self.assertEqual(
            frozenset(
                {
                    "success",
                    "protocol",
                    "timeout",
                    "exit-code",
                    "signal",
                    "core-dump",
                    "watchdog",
                    "exec-condition",
                    "oom-kill",
                    "start-limit-hit",
                    "resources",
                    "skip-condition",
                }
            ),
            evidence._NOTIFY_SYSTEMD_RESULTS,
        )
        self.assertEqual(
            frozenset(
                {
                    "not_checked",
                    "no_state",
                    "state_unreadable",
                    "fingerprint_changed",
                    "healthy_run_since",
                    "interval_elapsed",
                    "repeat_within_interval",
                }
            ),
            evidence._NOTIFY_DEDUP_REASONS,
        )

    def test_the_sets_are_disjoint_from_reason_codes_stages_and_scheduled_failures(self):
        reserved = (
            {reason.value for reason in evidence.ReasonCode}
            | {stage.value for stage in evidence.Stage}
            | evidence._SCHEDULED_FAILURE_CODES
        )
        for name in (
            "_NOTIFY_OUTCOMES",
            "_NOTIFY_FAILURE_CODES",
            "_NOTIFY_RECORD_STATES",
            "_NOTIFY_SYSTEMD_RESULTS",
            "_NOTIFY_DEDUP_REASONS",
        ):
            with self.subTest(name):
                self.assertEqual(frozenset(), getattr(evidence, name) & reserved)

    def test_reason_codes_are_unchanged(self):
        self.assertEqual(97, len(evidence.ReasonCode))

    def test_notify_finished_holds_exactly_its_six_keys(self):
        event = evidence.SuccessEvent.notify_finished(
            outcome="sent",
            record_state="fresh",
            systemd_result="exit-code",
            dedup="not_checked",
            failure_code=None,
        )

        self.assertEqual(
            {"event", "outcome", "record_state", "systemd_result", "dedup", "failure_code"},
            set(event),
        )
        self.assertEqual("not_applicable", event["failure_code"])

    def test_notify_finished_refuses_inconsistent_combinations(self):
        good = dict(
            outcome="sent",
            record_state="fresh",
            systemd_result="exit-code",
            dedup="not_checked",
            failure_code=None,
        )
        bad = {
            "failed without a code": dict(good, outcome="failed"),
            "failed with a state-write code": dict(
                good, outcome="failed", failure_code="notify_state_write_failed"
            ),
            "suppressed with a code": dict(
                good,
                outcome="suppressed",
                dedup="repeat_within_interval",
                failure_code="notify_send_failed",
            ),
            "suppressed with the wrong dedup": dict(good, outcome="suppressed"),
            "sent with a send failure": dict(good, failure_code="notify_send_failed"),
            "unknown outcome": dict(good, outcome="maybe"),
            "unknown record state": dict(good, record_state="old"),
            "unknown systemd result": dict(good, systemd_result="Timeout"),
            "unknown dedup": dict(good, dedup="whenever"),
            "unknown failure code": dict(good, failure_code="oops"),
        }
        for name, fields in bad.items():
            with self.subTest(name):
                with self.assertRaises(ValueError):
                    evidence.SuccessEvent.notify_finished(**fields)
        for allowed in (
            dict(good, failure_code="notify_state_write_failed"),
            dict(good, systemd_result="unknown"),
            dict(
                good,
                outcome="suppressed",
                dedup="repeat_within_interval",
            ),
            dict(good, outcome="failed", failure_code="notify_config_invalid"),
        ):
            with self.subTest(allowed=allowed):
                evidence.SuccessEvent.notify_finished(**allowed)


MAILBOX = "automations@example.invalid"
SUCCESS = datetime(2026, 12, 3, 22, 30, 5, tzinfo=timezone.utc)
SUCCESS_LINE = "Last success: 2026-12-03 22:30:05 UTC"
FAILURE_NEEDLES = ("held_for_review", "OK0VUZ", "step_killed", "EXP001")
# Pinned here as literals, not read from the module, so the bound cannot drift
# with the implementation (NOTIF-01: bounded in lines and line length).
MAX_BODY_LINES = 200
MAX_LINE_CHARS = 160


def direct_config(**overrides) -> NotifyConfig:
    fields = dict(
        recipients=RECIPIENTS, label="work", renotify_days=3, mailbox=MAILBOX
    )
    fields.update(overrides)
    return NotifyConfig(**fields)


def record_bytes(**overrides) -> bytes:
    return json.dumps(build_record(last_success=SUCCESS, **overrides)).encode()


def compose(raw, monitor=None, config=None) -> notify.Composition:
    return notify.compose(
        raw,
        MONITOR if monitor is None else monitor,
        direct_config() if config is None else config,
        NOW,
    )


def assert_bounded_ascii(case: unittest.TestCase, composition: notify.Composition) -> None:
    for name, text in (("subject", composition.subject), ("body", composition.body)):
        for character in text:
            case.assertTrue(
                character == "\n" or " " <= character <= "~",
                f"{name} holds {character!r}",
            )
        case.assertEqual(len(text), len(text.encode("ascii")))
    case.assertNotIn("\n", composition.subject)
    case.assertTrue(composition.body.endswith("\n"))
    lines = composition.body.split("\n")[:-1]
    case.assertLessEqual(len(lines), MAX_BODY_LINES)
    for line in lines:
        case.assertLessEqual(len(line), MAX_LINE_CHARS)
    case.assertLessEqual(len(composition.subject), MAX_LINE_CHARS)


class TrustDecisionTest(unittest.TestCase):
    """D-240 to D-243: the trust decision is a total function with no partial
    trust. Each row is a subTest so one failure does not hide the rest."""

    def test_an_absent_or_invalid_systemd_result_is_result_unknown(self):
        raw = record_bytes()
        for value in (None, "", "Timeout", "exit-code\n", "exit-code; x", " exit-code", "EXIT-CODE", 7):
            with self.subTest(result=value):
                monitor = dict(MONITOR)
                if value is None:
                    del monitor["MONITOR_SERVICE_RESULT"]
                else:
                    monitor["MONITOR_SERVICE_RESULT"] = value
                composition = compose(raw, monitor)

                self.assertEqual("unknown_result", composition.record_state)
                self.assertEqual("unknown", composition.systemd_result)
                self.assertEqual(
                    "[vicmap-database work] Scheduled run failed: result_unknown",
                    composition.subject,
                )
                for needle in (*FAILURE_NEEDLES, "22:30:05", "Outcome:"):
                    self.assertNotIn(needle, composition.body)
                self.assertIn("systemd did not report a result", composition.body)
                self.assertIn("systemd: result unknown\n", composition.body)
                self.assertIn("Last success: none recorded\n", composition.body)
                assert_bounded_ascii(self, composition)

    def test_an_untrustworthy_record_is_stale_with_no_last_success(self):
        good = json.loads(record_bytes())
        cases = {
            "missing file": None,
            "empty": b"",
            "oversize": b" " * ((1 << 20) + 1),
            "duplicate keys": b'{"schema_version":1,"schema_version":1}',
            "nan constant": record_bytes().replace(b'"exit_code": 1', b'"exit_code": NaN'),
            "schema version 2": json.dumps(dict(good, schema_version=2)).encode(),
            "schema version true": json.dumps(dict(good, schema_version=True)).encode(),
            "extra key": json.dumps(dict(good, extra="x")).encode(),
            "non-ascii byte": record_bytes().replace(b"failed", "fail\u00e9d".encode()),
            "one bad step code": json.dumps(
                dict(good, steps=[dict(good["steps"][0], codes=["nope"])] + good["steps"][1:])
            ).encode(),
            "not json": b"not json",
        }
        for name, raw in cases.items():
            with self.subTest(name):
                composition = compose(raw)

                self.assertEqual("stale", composition.record_state)
                self.assertIsNone(composition.last_success)
                self.assertEqual(
                    "[vicmap-database work] Scheduled run failed: exit-code",
                    composition.subject,
                )
                self.assertIn("did not finish", composition.body)
                self.assertIn("Last success: none recorded\n", composition.body)
                self.assertIn("systemd: exit-code, status 1\n", composition.body)
                for needle in (*FAILURE_NEEDLES, "22:30:05", "Outcome:"):
                    self.assertNotIn(needle, composition.body)
                assert_bounded_ascii(self, composition)

    def test_a_legacy_record_is_stale_but_keeps_its_last_success(self):
        document = json.loads(record_bytes())
        del document["invocation_id"]

        composition = compose(json.dumps(document).encode())

        self.assertEqual("stale", composition.record_state)
        self.assertEqual(SUCCESS, composition.last_success)
        self.assertIn(SUCCESS_LINE + "\n", composition.body)
        for needle in FAILURE_NEEDLES:
            self.assertNotIn(needle, composition.body)

    def test_another_invocations_record_is_stale_but_keeps_its_last_success(self):
        for other in (OTHER_INVOCATION, None):
            with self.subTest(invocation=other):
                composition = compose(record_bytes(invocation_id=other))

                self.assertEqual("stale", composition.record_state)
                self.assertIn(SUCCESS_LINE + "\n", composition.body)
                self.assertIn("did not finish", composition.body)
                for needle in FAILURE_NEEDLES:
                    self.assertNotIn(needle, composition.body)

    def test_a_missing_monitor_invocation_id_makes_every_record_stale(self):
        monitor = {k: v for k, v in MONITOR.items() if k != "MONITOR_INVOCATION_ID"}

        composition = compose(record_bytes(), monitor)

        self.assertEqual("stale", composition.record_state)

    def test_an_order_id_that_is_not_six_characters_makes_the_record_untrusted(self):
        # Pitfall 10: evidence accepts [A-Za-z0-9]+, real IDs are [A-Z0-9]{6}.
        for bad in ("ABC1234", "abc123", "0K0VUZX", "AB12", "Z9"):
            standing = (
                {
                    "code": "awaiting_operator_zip",
                    "order_id": bad,
                    "first_seen": STARTED,
                    "escalated": False,
                },
            )
            for where, overrides in (
                ("failed order", dict(failed_order_ids=(bad,))),
                ("standing order", dict(standing_actions=standing)),
            ):
                for invocation in (INVOCATION, OTHER_INVOCATION):
                    with self.subTest(bad=bad, where=where, invocation=invocation):
                        composition = compose(
                            record_bytes(invocation_id=invocation, **overrides)
                        )

                        self.assertEqual("stale", composition.record_state)
                        self.assertIsNone(composition.last_success)
                        self.assertNotIn(bad, composition.body)
                        self.assertNotIn("held_for_review", composition.body)
                        self.assertIn("Last success: none recorded\n", composition.body)

    def test_a_well_formed_standing_order_id_is_still_trusted(self):
        standing = (
            {
                "code": "awaiting_operator_zip",
                "order_id": "EXP001",
                "first_seen": STARTED,
                "escalated": False,
            },
        )

        composition = compose(record_bytes(standing_actions=standing))

        self.assertEqual("fresh", composition.record_state)

    def test_more_than_fifty_failed_orders_list_fifty_then_a_count(self):
        ids = tuple(f"A{n:05d}" for n in range(1, 61))

        composition = compose(record_bytes(failed_order_ids=ids))

        lines = composition.body.splitlines()
        listed = [line for line in lines if line.startswith("- order ")]
        self.assertEqual([f"- order {i}" for i in ids[:50]], listed)
        self.assertEqual("- and 10 more orders", lines[lines.index(listed[-1]) + 1])
        self.assertNotIn("A00051", composition.body)
        assert_bounded_ascii(self, composition)

    def test_exactly_fifty_failed_orders_are_all_listed_with_no_count_line(self):
        ids = tuple(f"A{n:05d}" for n in range(1, 51))

        composition = compose(record_bytes(failed_order_ids=ids))

        self.assertEqual(50, composition.body.count("- order "))
        self.assertNotIn("more orders", composition.body)

    def test_the_exit_status_is_rendered_only_when_it_matches_its_kind(self):
        rows = [
            ("exited", "1", ", status 1"),
            ("exited", "0", ", status 0"),
            ("exited", "255", ", status 255"),
            ("killed", "KILL", ", status KILL"),
            ("dumped", "SEGV", ", status SEGV"),
            ("exited", "256", ""),
            ("exited", "01", ""),
            ("exited", "-1", ""),
            ("exited", "1\n", ""),
            ("exited", "\u0661", ""),
            ("exited", "SIGKILL", ""),
            ("exited", "KILL", ""),
            ("killed", "1", ""),
            ("killed", "SIGKILL", ""),
            ("killed", "kill", ""),
            ("killed", "KILL ", ""),
            ("bogus", "1", ""),
            (None, "1", ""),
        ]
        for kind, status, expected in rows:
            with self.subTest(kind=kind, status=status):
                monitor = {**MONITOR, "MONITOR_EXIT_STATUS": status}
                if kind is None:
                    del monitor["MONITOR_EXIT_CODE"]
                else:
                    monitor["MONITOR_EXIT_CODE"] = kind

                composition = compose(record_bytes(), monitor)

                self.assertIn(f"systemd: exit-code{expected}\n", composition.body)

    def test_the_subject_primary_is_the_first_sorted_code_then_the_result(self):
        composition = compose(
            record_bytes(failure_codes=("step_killed", "held_for_review"))
        )
        self.assertEqual(
            "[vicmap-database work] Scheduled run failed: held_for_review",
            composition.subject,
        )
        # Edge (NOTIF-01 empty): a failed record with no failure codes.
        empty = compose(record_bytes(failure_codes=(), failed_order_ids=()))
        self.assertEqual("fresh", empty.record_state)
        self.assertEqual(
            "[vicmap-database work] Scheduled run failed: exit-code", empty.subject
        )
        self.assertNotIn("Failures:", empty.body)

    def test_a_null_last_success_reads_none_recorded(self):
        raw = json.dumps(build_record(last_success=None)).encode()

        composition = compose(raw)

        self.assertEqual("fresh", composition.record_state)
        self.assertIn("Last success: none recorded\n", composition.body)

    def test_the_label_is_revalidated_so_a_planted_one_never_reaches_the_subject(self):
        for label in ("Work", "a_b", "", "x" * 33, "work\nBcc: x", "w\u00e9", " work", "work\n"):
            with self.subTest(label=label):
                composition = compose(record_bytes(), config=direct_config(label=label))

                self.assertEqual(
                    "[vicmap-database vicmap-database] Scheduled run failed: held_for_review",
                    composition.subject,
                )
                assert_bounded_ascii(self, composition)

    def test_a_valid_label_is_used(self):
        for label in ("work", "a", "x" * 32, "a-b-1"):
            with self.subTest(label=label):
                composition = compose(record_bytes(), config=direct_config(label=label))

                self.assertTrue(composition.subject.startswith(f"[vicmap-database {label}] "))

    def test_every_case_stays_bounded_printable_ascii(self):
        many = tuple(f"B{n:05d}" for n in range(300))
        rows = {
            "fresh": record_bytes(),
            "many orders": record_bytes(failed_order_ids=many),
            "stale": record_bytes(invocation_id=OTHER_INVOCATION),
            "missing": None,
        }
        for name, raw in rows.items():
            for monitor in (MONITOR, {}):
                with self.subTest(name=name, monitor=bool(monitor)):
                    assert_bounded_ascii(self, compose(raw, monitor))

    def test_the_output_bounds_and_the_order_cap_are_pinned(self):
        self.assertEqual(MAX_BODY_LINES, notify.MAX_BODY_LINES)
        self.assertEqual(MAX_LINE_CHARS, notify.MAX_LINE_CHARS)
        self.assertEqual(50, notify.MAX_LISTED_ORDER_IDS)

    def test_an_output_that_breaks_the_bounds_falls_back_to_result_unknown(self):
        # A violation is a bug in render; D-243 fails open with the generic mail.
        real_render = notify.render
        long_line = "x" * (MAX_LINE_CHARS + 1)
        bad_outputs = {
            "non-ascii subject": ("[vicmap-database work] caf\u00e9", "ok\n"),
            "non-ascii body": ("[vicmap-database work] ok", "caf\u00e9\n"),
            "carriage return": ("[vicmap-database work] ok", "a\r\nb\n"),
            "tab": ("[vicmap-database work] ok", "a\tb\n"),
            "newline in subject": ("[vicmap-database work]\nBcc: x", "ok\n"),
            "control character": ("[vicmap-database work] ok", "a\x00b\n"),
            "line too long": ("[vicmap-database work] ok", long_line + "\n"),
            "subject too long": ("[vicmap-database work] " + long_line, "ok\n"),
            "too many lines": ("[vicmap-database work] ok", "x\n" * (MAX_BODY_LINES + 1)),
        }
        for name, output in bad_outputs.items():
            with self.subTest(name):
                calls = []

                def once_bad(assessment, config, now, _output=output):
                    calls.append(assessment.state)
                    if len(calls) == 1:
                        return _output
                    return real_render(assessment, config, now)

                with mock.patch.object(notify, "render", once_bad):
                    composition = compose(record_bytes())

                self.assertEqual(["fresh", "unknown_result"], calls)
                self.assertEqual("unknown_result", composition.record_state)
                self.assertEqual("unknown", composition.systemd_result)
                self.assertEqual(
                    "[vicmap-database work] Scheduled run failed: result_unknown",
                    composition.subject,
                )
                for needle in (*FAILURE_NEEDLES, "exit-code"):
                    self.assertNotIn(needle, composition.body)
                assert_bounded_ascii(self, composition)


class NotifyConfigTest(unittest.TestCase):
    """NOTIF-02, D-236, D-247: every bad ``[notify]`` value is config_invalid."""

    def setUp(self) -> None:
        holder = tempfile.TemporaryDirectory()
        self.addCleanup(holder.cleanup)
        self.root = Path(holder.name)
        self.mailbox = load_config(write_config(self.root, table="")).mailbox

    def load(self, table: str) -> NotifyConfig:
        return load_notify_config(write_config(self.root, table=table))

    def assert_invalid(self, table: str) -> None:
        with self.assertRaises(AcquisitionFailure) as caught:
            self.load(table)
        self.assertEqual("config_invalid", caught.exception.code)

    def test_a_valid_table_loads_with_the_mailbox_attached(self):
        config = self.load(notify_table())

        self.assertEqual(RECIPIENTS, config.recipients)
        self.assertEqual("work", config.label)
        self.assertEqual(3, config.renotify_days)
        self.assertEqual(self.mailbox, config.mailbox)

    def test_the_boundary_values_load(self):
        for table in (
            notify_table(recipients=["a@example.invalid"], label="a", renotify_days=1),
            notify_table(
                recipients=[f"r{n}@example.invalid" for n in range(10)],
                label="x" * 32,
                renotify_days=365,
            ),
        ):
            self.load(table)

    def test_a_missing_table_is_config_invalid(self):
        self.assert_invalid("")

    def test_an_extra_or_missing_key_is_config_invalid(self):
        self.assert_invalid(notify_table() + 'sender = "x@example.invalid"\n')
        self.assert_invalid(
            '\n[notify]\nrecipients = ["a@example.invalid"]\nlabel = "work"\n'
        )
        self.assert_invalid('\n[notify]\nlabel = "work"\nrenotify_days = 3\n')

    def test_a_bad_recipient_list_is_config_invalid(self):
        mixed = self.mailbox.upper()
        rows = {
            "zero recipients": [],
            "eleven recipients": [f"r{n}@example.invalid" for n in range(11)],
            "duplicate": ["a@example.invalid", "a@example.invalid"],
            "case-only duplicate": ["a@example.invalid", "A@Example.Invalid"],
            "display name": ["Op <op@example.invalid>"],
            "angle brackets": ["<op@example.invalid>"],
            "carriage return": ["op@example.invalid\r"],
            "line feed": ["op@example.invalid\nBcc: x@example.invalid"],
            "embedded space": ["op @example.invalid"],
            "no dot in domain": ["op@example"],
            "two at signs": ["a@b@example.invalid"],
            "empty string": [""],
            "leading space": [" op@example.invalid"],
            "non-ascii": ["op\u00e9@example.invalid"],
            "comma list": ["a@example.invalid,b@example.invalid"],
            "the mailbox": [self.mailbox],
            "the mailbox in upper case": [mixed],
            "the mailbox in mixed case": [self.mailbox.title()],
            "the mailbox among others": ["a@example.invalid", self.mailbox],
            "too long": ["a" * 250 + "@example.invalid"],
            "not a string": [5],
            "nested list": [["a@example.invalid"]],
        }
        for name, recipients in rows.items():
            with self.subTest(name):
                self.assert_invalid(notify_table(recipients=recipients))

    def test_recipients_that_are_not_a_list_are_config_invalid(self):
        for value in ('"a@example.invalid"', "5", "true", '{ a = "b" }'):
            with self.subTest(value=value):
                self.assert_invalid(
                    f'\n[notify]\nrecipients = {value}\nlabel = "work"\nrenotify_days = 3\n'
                )

    def test_a_bad_label_is_config_invalid(self):
        for label in ("Work", "a_b", "", "x" * 33, "a b", "w\u00e9", " work", "work\n", "a.b"):
            with self.subTest(label=label):
                self.assert_invalid(notify_table(label=label))

    def test_a_label_that_is_not_a_string_is_config_invalid(self):
        for value in ("5", "true", '["work"]'):
            with self.subTest(value=value):
                self.assert_invalid(
                    f'\n[notify]\nrecipients = ["a@example.invalid"]\nlabel = {value}\n'
                    "renotify_days = 3\n"
                )

    def test_a_bad_renotify_days_is_config_invalid(self):
        for value in ("0", "366", "-1", "true", '"3"', "3.0", "1000000"):
            with self.subTest(value=value):
                self.assert_invalid(
                    '\n[notify]\nrecipients = ["a@example.invalid"]\nlabel = "work"\n'
                    f"renotify_days = {value}\n"
                )

    def test_a_broken_unrelated_section_does_not_stop_the_notifier_loading(self):
        # WR-02: the notifier reads the sending address and [notify] only, so a
        # fault in another section must not silence the failure email.
        for name, replacement in (
            ("[download]", "[downloadx]"),
            ("[extraction]", "[extractionx]"),
            ("[database]", "[databasex]"),
        ):
            with self.subTest(section=name):
                path = write_config(self.root)
                path.write_text(
                    path.read_text(encoding="utf-8").replace(name, replacement),
                    encoding="utf-8",
                )
                with self.assertRaises(AcquisitionFailure):
                    load_config(path)  # the full contract really is broken
                config = load_notify_config(path)
                self.assertEqual(RECIPIENTS, config.recipients)
                self.assertEqual(self.mailbox, config.mailbox)

    def test_a_bad_sending_address_is_still_config_invalid(self):
        for bad in ('"no-at-sign"', '"two@@example.invalid"', '" padded@example.invalid"', "7"):
            with self.subTest(address=bad):
                path = write_config(self.root)
                text = path.read_text(encoding="utf-8")
                path.write_text(
                    re.sub(r'(?m)^address = .*$', f"address = {bad}", text, count=1),
                    encoding="utf-8",
                )
                with self.assertRaises(AcquisitionFailure) as caught:
                    load_notify_config(path)
                self.assertEqual("config_invalid", caught.exception.code)

    def test_a_missing_or_mistyped_mailbox_table_is_config_invalid(self):
        path = write_config(self.root)
        text = path.read_text(encoding="utf-8")
        for replacement in ("[mailboxx]", "[mailbox.inner]"):
            with self.subTest(replacement=replacement):
                path.write_text(text.replace("[mailbox]", replacement, 1), encoding="utf-8")
                with self.assertRaises(AcquisitionFailure):
                    load_notify_config(path)


# ---------------------------------------------------------------- Plan 13-02

FIRST_SEEN_ESCALATED = datetime(2026, 11, 20, 3, 4, 5, tzinfo=timezone.utc)
FIRST_SEEN_OUTSTANDING = datetime(2026, 12, 1, 23, 59, 59, tzinfo=timezone.utc)
REPORT_DIRECTORY = "20261204T010203000000Z"


def standing_actions():
    return [
        {
            "code": "awaiting_operator_zip",
            "order_id": "OK0VUZ",
            "first_seen": FIRST_SEEN_ESCALATED,
            "escalated": True,
        },
        {
            "code": "awaiting_operator_zip",
            "order_id": "K7XG2P",
            "first_seen": FIRST_SEEN_OUTSTANDING,
            "escalated": False,
        },
        {
            "code": "unclassified_mail",
            "order_id": None,
            "first_seen": None,
            "escalated": False,
        },
    ]


class RenderLayoutTest(unittest.TestCase):
    """Task 1 tracer: D-237 sections and D-238 pointers, through the CLI."""

    def setUp(self) -> None:
        holder = tempfile.TemporaryDirectory()
        self.addCleanup(holder.cleanup)
        self.root = Path(holder.name)
        self.config = write_config(self.root)

    def send(self, environ=None, **overrides):
        scheduled_state.write_last_run(self.root, build_record(**overrides))
        factory = _Factory()
        code, stdout = run_main(self.config, factory, environ=environ)
        self.assertEqual(0, code, stdout)
        return factory.accounts[0].messages[0]

    def test_a_fresh_failure_renders_both_sections_every_hint_and_the_journal_line(self):
        message = self.send(
            failure_codes=("held_for_review", "standing_action_escalated"),
            standing_actions=standing_actions(),
            report_directory=REPORT_DIRECTORY,
        )

        hints = notify.HINTS
        expected = "\n".join(
            [
                "The vicmap-database scheduled run failed.",
                "",
                "Outcome: failed, exit 1",
                "systemd: exit-code, status 1",
                "Last success: none recorded",
                "",
                "Failures:",
                "- held_for_review",
                "- standing_action_escalated",
                "- order OK0VUZ",
                "- awaiting_operator_zip OK0VUZ escalated, first seen 2026-11-20",
                "",
                "Also outstanding (not failures):",
                "- awaiting_operator_zip K7XG2P, first seen 2026-12-01",
                "- unclassified_mail scan, first seen unknown",
                "",
                "What to do:",
                f"- awaiting_operator_zip: {hints['awaiting_operator_zip']}",
                f"- held_for_review: {hints['held_for_review']}",
                f"- standing_action_escalated: {hints['standing_action_escalated']}",
                f"- unclassified_mail: {hints['unclassified_mail']}",
                '- Journal: journalctl -u vicmap-database --since "2026-12-04 01:02:03 UTC"',
                "",
            ]
        )
        self.assertEqual(expected, message.body)
        # D-238: no report directory name, however the record names it.
        self.assertNotIn(REPORT_DIRECTORY, message.body)
        self.assertNotIn("20261204", message.body)

    def test_an_unescalated_action_appears_only_after_the_not_failures_heading(self):
        message = self.send(
            failure_codes=("held_for_review", "standing_action_escalated"),
            standing_actions=standing_actions(),
        )

        heading = message.body.index("Also outstanding (not failures):")
        self.assertEqual(-1, message.body[:heading].find("K7XG2P"))
        self.assertGreater(message.body.index("K7XG2P"), heading)
        self.assertIn("first seen unknown", message.body[heading:])
        self.assertEqual(1, message.body.count("Failures:"))

    def test_without_unescalated_actions_there_is_no_not_failures_section(self):
        message = self.send()

        self.assertNotIn("Also outstanding", message.body)
        self.assertIn("\nWhat to do:\n- held_for_review: ", message.body)

    def test_every_line_after_what_to_do_is_a_code_hint_or_the_journal_pointer(self):
        message = self.send(
            failure_codes=("held_for_review", "standing_action_escalated"),
            standing_actions=standing_actions(),
        )

        tail = message.body.split("What to do:\n", 1)[1].splitlines()
        self.assertEqual(5, len(tail))
        for line in tail[:-1]:
            self.assertRegex(line, r"^- [a-z_]+: [A-Za-z0-9 ,.;'()-]+$")
        self.assertRegex(
            tail[-1],
            r'^- Journal: journalctl -u vicmap-database --since '
            r'"[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2}:[0-9]{2} UTC"$',
        )

    def test_more_than_fifty_escalated_or_outstanding_actions_are_summarised(self):
        many = [
            {
                "code": "awaiting_operator_zip",
                "order_id": f"E{n:05d}",
                "first_seen": FIRST_SEEN_ESCALATED,
                "escalated": True,
            }
            for n in range(52)
        ] + [
            {
                "code": "awaiting_operator_zip",
                "order_id": f"S{n:05d}",
                "first_seen": FIRST_SEEN_OUTSTANDING,
                "escalated": False,
            }
            for n in range(53)
        ]
        message = self.send(
            failure_codes=("standing_action_escalated",),
            failed_order_ids=(),
            standing_actions=many,
        )

        lines = message.body.splitlines()
        self.assertEqual(50, sum(" escalated, first seen " in line for line in lines))
        self.assertIn("- and 2 more escalated actions", lines)
        self.assertEqual(50, sum(line.startswith("- awaiting_operator_zip S") for line in lines))
        self.assertIn("- and 3 more", lines)
        self.assertLessEqual(len(lines), 200)

    def test_a_stale_result_gets_its_own_hint_and_a_journal_time_a_day_back(self):
        message = self.send(invocation_id=OTHER_INVOCATION)

        self.assertIn(f"- exit-code: {notify.HINTS['exit-code']}\n", message.body)
        self.assertTrue(
            message.body.endswith(
                '- Journal: journalctl -u vicmap-database --since '
                '"2026-12-03 01:12:09 UTC"\n'
            ),
            message.body,
        )
        self.assertNotIn("held_for_review", message.body)

    def test_an_unknown_result_gets_the_result_unknown_hint_and_a_journal_time_a_day_back(self):
        message = self.send(environ={**CREDENTIALS})

        self.assertIn(f"- result_unknown: {notify.HINTS['result_unknown']}\n", message.body)
        self.assertTrue(message.body.endswith('--since "2026-12-03 01:12:09 UTC"\n'))

    def test_the_stale_journal_time_follows_the_injected_clock_and_floors_seconds(self):
        scheduled_state.write_last_run(self.root, build_record(invocation_id=OTHER_INVOCATION))
        factory = _Factory()
        clock_value = datetime(2026, 12, 10, 8, 0, 0, 999999, tzinfo=timezone.utc)

        run_main(self.config, factory, clock=lambda: clock_value)

        body = factory.accounts[0].messages[0].body
        self.assertTrue(body.endswith('--since "2026-12-09 08:00:00 UTC"\n'), body)

    def test_a_fresh_journal_time_is_the_record_start_floored_to_whole_seconds(self):
        message = self.send(
            started_at=datetime(2026, 12, 4, 1, 2, 3, 987654, tzinfo=timezone.utc)
        )

        self.assertTrue(message.body.endswith('--since "2026-12-04 01:02:03 UTC"\n'))


class HintFallbackTest(unittest.TestCase):
    """The fallback is a property of the lookup: a code a later phase adds
    renders GENERIC_HINT until it gets an entry (assumption-delta decision)."""

    def test_a_code_outside_every_table_is_the_generic_hint(self):
        self.assertEqual(notify.GENERIC_HINT, notify.hint_for("future_phase_code"))
        self.assertEqual(notify.GENERIC_HINT, notify.hint_for(""))
        self.assertEqual(notify.GENERIC_HINT, notify.hint_for("success"))

    def test_a_reason_code_uses_its_project_remediation_hint_with_spaces(self):
        reason = next(iter(evidence.ReasonCode))
        expected = evidence.remediation_hint(reason).replace("_", " ")

        self.assertEqual(expected, notify.hint_for(reason.value))
        self.assertNotIn("_", expected)

    def test_a_table_entry_wins_over_the_remediation_hint(self):
        self.assertEqual(notify.HINTS["held_for_review"], notify.hint_for("held_for_review"))

    def test_a_new_scheduled_failure_code_renders_the_generic_hint_end_to_end(self):
        holder = tempfile.TemporaryDirectory()
        self.addCleanup(holder.cleanup)
        root = Path(holder.name)
        config = write_config(root)
        widened = evidence._SCHEDULED_FAILURE_CODES | {"future_phase_code"}
        with mock.patch.object(evidence, "_SCHEDULED_FAILURE_CODES", widened):
            scheduled_state.write_last_run(
                root,
                build_record(failure_codes=("future_phase_code",), failed_order_ids=()),
            )
            factory = _Factory()
            code, _stdout = run_main(config, factory)

        self.assertEqual(0, code)
        body = factory.accounts[0].messages[0].body
        self.assertIn(f"- future_phase_code: {notify.GENERIC_HINT}\n", body)
        self.assertIn("- future_phase_code\n", body)


_FORBIDDEN_IN_HINTS = (
    "/",
    "@",
    "://",
    "sudo",
    "systemctl",
    "journalctl",
    "http",
    "www.",
    ".com",
    ".invalid",
    "--",
)
_CLI_NAMES = (
    "adopt_tables", "check_baseline", "discover_order", "ingest_zip",
    "notify_failure", "prune_artifacts", "prune_staging", "publish_order",
    "read_mailbox", "run_baseline", "run_scheduled", "show_audit", "stage_order",
)
_HINT_CHARSET = re.compile(r"[A-Za-z0-9 ,.;'()-]+")
_FROZEN_HINT_KEYS = frozenset(
    {
        # the ten scheduled failure codes
        "step_output_unrecognised", "step_killed", "held_for_review",
        "completion_incomplete", "completion_no_orders",
        "standing_action_escalated", "standing_state_invalid",
        "state_write_failed", "secrets_missing", "scheduled_lock_unavailable",
        # the two standing codes
        "awaiting_operator_zip", "unclassified_mail",
        # the systemd results other than success
        "protocol", "timeout", "exit-code", "signal", "core-dump", "watchdog",
        "exec-condition", "oom-kill", "start-limit-hit", "resources",
        "skip-condition",
        # no systemd result at all
        "result_unknown",
        # the two Phase 14 database disk codes
        "database_free_space_unmeasurable", "database_insufficient_space",
    }
)


class HintTableTest(unittest.TestCase):
    """T-13-08: every hint is fixed text from a narrow charset with no command,
    path, host, URL or address (D-238)."""

    def assert_clean(self, code: str, hint: str) -> None:
        self.assertTrue(_HINT_CHARSET.fullmatch(hint), f"{code}: {hint!r}")
        self.assertLessEqual(len(hint), 120, code)
        lowered = hint.lower()
        # WR-03: a hint never names the project, and never advises a hand run.
        self.assertNotIn("vicmap", lowered, code)
        self.assertNotIn("rerun", lowered, code)
        for forbidden in (*_FORBIDDEN_IN_HINTS, *_CLI_NAMES):
            self.assertNotIn(forbidden, lowered, f"{code}: {hint!r}")
        for name in _CLI_NAMES:
            # The rendered text has its underscores turned into spaces, so the
            # spaced and hyphenated spellings are the ones that can occur.
            self.assertNotIn(name.replace("_", "-"), lowered, f"{code}: {hint!r}")
            self.assertNotIn(name.replace("_", " "), lowered, f"{code}: {hint!r}")

    def test_the_key_set_is_the_frozen_snapshot(self):
        self.assertEqual(_FROZEN_HINT_KEYS, frozenset(notify.HINTS))

    def test_the_database_disk_hints_tell_a_broken_check_from_a_full_disk(self):
        # D-260: an unmeasurable check must read as broken, not as a full disk.
        unmeasurable = notify.hint_for("database_free_space_unmeasurable")
        self.assertIn("check itself is broken", unmeasurable)
        self.assertNotIn("enough free space", unmeasurable)
        insufficient = notify.hint_for("database_insufficient_space")
        self.assertIn("enough free space", insufficient)
        self.assertNotIn("broken", insufficient)
        for code in ("database_free_space_unmeasurable", "database_insufficient_space"):
            with self.subTest(code=code):
                self.assertIn(code, notify.HINTS)
                self.assert_clean(code, notify.hint_for(code))

    def test_every_table_hint_follows_the_charset_and_content_rule(self):
        for code, hint in notify.HINTS.items():
            with self.subTest(code=code):
                self.assert_clean(code, hint)

    def test_every_reason_code_hint_follows_the_same_rule(self):
        generic = 0
        for reason in evidence.ReasonCode:
            with self.subTest(code=reason.value):
                hint = notify.hint_for(reason.value)
                if reason.value in notify.HINTS:
                    continue
                self.assert_clean(reason.value, hint)
                # WR-03: the expectation is derived here, from this file's own
                # name list, not from the notifier's marker tuple.
                raw = evidence.remediation_hint(reason).replace("_", " ")
                names_a_hand_run = any(
                    marker in raw.lower()
                    for marker in ("vicmap", "rerun", *(n.replace("_", " ") for n in _CLI_NAMES))
                )
                if names_a_hand_run:
                    generic += 1
                    self.assertEqual(notify.GENERIC_HINT, hint)
                else:
                    self.assertEqual(raw, hint)
        # The rule is not vacuous: at least the reviewed hints are replaced.
        self.assertGreaterEqual(generic, 5)

    def test_the_hint_check_rejects_a_hand_run_command(self):
        # Mutation test for WR-03: the check itself must fail on the rendered
        # (spaced) spelling, which the old underscore-only check could not see.
        for hint in (
            "run adopt tables from an interactive terminal",
            "rerun adopt tables to review the current state",
            "review the run directory then rerun publish to resume",
            "inspect vicmap and vicmap audit then stage a fresh run",
            "download it with read mailbox while the link is estimated live",
            "use run-scheduled by hand",
        ):
            with self.subTest(hint=hint), self.assertRaises(AssertionError):
                self.assert_clean("mutation", hint)
        self.assert_clean("control", "review non secret configuration")

    def test_hand_run_hints_render_as_the_generic_hint(self):
        for code in (
            "adopt_not_interactive",
            "adopt_target_changed",
            "pub_target_unowned",
            "pub_summary_failed",
            "pub_generation_ambiguous",
            "zip_order_downloadable",
        ):
            with self.subTest(code=code):
                self.assertEqual(notify.GENERIC_HINT, notify.hint_for(code))

    def test_the_generic_hint_follows_the_same_rule(self):
        self.assert_clean("generic", notify.GENERIC_HINT)

    def test_the_hint_table_is_read_only(self):
        with self.assertRaises(TypeError):
            notify.HINTS["x"] = "y"  # type: ignore[index]

    def test_the_journal_pointer_is_a_fixed_template(self):
        assessment = notify.assess(None, notify.read_monitor(MONITOR))
        _subject, body = notify.render(assessment, direct_config(), NOW)

        pointers = [line for line in body.splitlines() if "journalctl" in line]
        self.assertEqual(
            ['- Journal: journalctl -u vicmap-database --since "2026-12-03 01:12:09 UTC"'],
            pointers,
        )


# ------------------------------------------- Plan 13-02 task 2: de-duplication

FP_A = "a" * 64
FP_B = "b" * 64
SENT = datetime(2026, 12, 1, 0, 0, 0, tzinfo=timezone.utc)
DAY = timedelta(days=1)
MICRO = timedelta(microseconds=1)


def _decide(**overrides):
    fields = dict(
        fingerprint=FP_A,
        last_success=None,
        state=notify.NotifyState(FP_A, SENT),
        state_unreadable=False,
        now=SENT + timedelta(hours=1),
        renotify_days=3,
    )
    fields.update(overrides)
    return notify.decide_send(**fields)


class DedupDecisionTest(unittest.TestCase):
    """D-246 to D-249: the decision is a pure function of its inputs, applied
    in a fixed order, at full precision."""

    def test_the_rows_of_the_decision_table(self):
        rows = [
            ("unreadable state", dict(state=None, state_unreadable=True),
             (True, "state_unreadable")),
            ("unreadable beats a matching state", dict(state_unreadable=True),
             (True, "state_unreadable")),
            ("no state", dict(state=None), (True, "no_state")),
            ("sent_at one microsecond in the future",
             dict(now=SENT - MICRO), (True, "state_unreadable")),
            ("a future sent_at beats a changed fingerprint",
             dict(now=SENT - DAY, fingerprint=FP_B), (True, "state_unreadable")),
            ("sent_at equal to now is not the future",
             dict(now=SENT), (False, "repeat_within_interval")),
            ("different fingerprint", dict(fingerprint=FP_B),
             (True, "fingerprint_changed")),
            ("a changed fingerprint beats a healthy run",
             dict(fingerprint=FP_B, last_success=SENT + DAY),
             (True, "fingerprint_changed")),
            ("a changed fingerprint beats an elapsed interval",
             dict(fingerprint=FP_B, now=SENT + 4 * DAY),
             (True, "fingerprint_changed")),
            ("last_success one microsecond after sent_at",
             dict(last_success=SENT + MICRO), (True, "healthy_run_since")),
            ("last_success equal to sent_at does not reset",
             dict(last_success=SENT), (False, "repeat_within_interval")),
            ("last_success before sent_at does not reset",
             dict(last_success=SENT - DAY), (False, "repeat_within_interval")),
            ("a healthy run beats an elapsed interval",
             dict(last_success=SENT + DAY, now=SENT + 5 * DAY),
             (True, "healthy_run_since")),
            ("elapsed exactly the interval sends",
             dict(now=SENT + 3 * DAY), (True, "interval_elapsed")),
            ("elapsed one microsecond less suppresses",
             dict(now=SENT + 3 * DAY - MICRO), (False, "repeat_within_interval")),
            ("elapsed one microsecond more sends",
             dict(now=SENT + 3 * DAY + MICRO), (True, "interval_elapsed")),
            ("a one day interval", dict(renotify_days=1, now=SENT + DAY),
             (True, "interval_elapsed")),
            ("a one day interval, just under",
             dict(renotify_days=1, now=SENT + DAY - MICRO),
             (False, "repeat_within_interval")),
            ("a 365 day interval, just under",
             dict(renotify_days=365, now=SENT + 365 * DAY - MICRO),
             (False, "repeat_within_interval")),
            ("a 365 day interval", dict(renotify_days=365, now=SENT + 365 * DAY),
             (True, "interval_elapsed")),
        ]
        for name, overrides, expected in rows:
            with self.subTest(name):
                self.assertEqual(expected, _decide(**overrides))

    def test_every_reason_is_in_the_closed_dedup_set(self):
        for overrides in (
            dict(state_unreadable=True),
            dict(state=None),
            dict(fingerprint=FP_B),
            dict(last_success=SENT + DAY),
            dict(now=SENT + 3 * DAY),
            dict(),
        ):
            with self.subTest(overrides=overrides):
                self.assertIn(_decide(**overrides)[1], evidence._NOTIFY_DEDUP_REASONS)


class NotifyStateFileTest(unittest.TestCase):
    """The notify-state.json reader and writer (D-249, T-13-11)."""

    def setUp(self) -> None:
        holder = tempfile.TemporaryDirectory()
        self.addCleanup(holder.cleanup)
        self.root = Path(holder.name)

    def test_the_pinned_names_and_mode(self):
        self.assertEqual("notify-state.json", notify.NOTIFY_STATE_FILE_NAME)
        self.assertEqual(1, notify.NOTIFY_STATE_SCHEMA_VERSION)
        self.assertEqual(0o640, notify.NOTIFY_STATE_MODE)
        self.assertEqual(
            {"schema_version", "fingerprint", "sent_at"}, notify.NOTIFY_STATE_KEYS
        )

    def test_an_absent_file_reads_as_none(self):
        self.assertIsNone(notify.read_notify_state(self.root))

    def test_a_written_state_round_trips_in_canonical_form_at_0640(self):
        state = notify.NotifyState(FP_A, datetime(2026, 12, 4, 1, 12, 9, 5, tzinfo=timezone.utc))

        notify.write_notify_state(self.root, state)

        path = self.root / "notify-state.json"
        self.assertEqual(
            '{"fingerprint":"%s","schema_version":1,"sent_at":'
            '"2026-12-04T01:12:09.000005+00:00"}\n' % FP_A,
            path.read_text(encoding="ascii"),
        )
        self.assertEqual(0o640, path.stat().st_mode & 0o777)
        self.assertEqual(state, notify.read_notify_state(self.root))
        self.assertEqual([], list(self.root.glob(".notify-state.*")))

    def test_every_malformed_file_raises_notify_state_invalid(self):
        good = {
            "schema_version": 1,
            "fingerprint": FP_A,
            "sent_at": "2026-12-04T01:12:09.000000+00:00",
        }
        cases = {
            "not json": b"not json",
            "empty": b"",
            "oversize": b" " * 4097,
            "non utf-8": b"\xff\xfe",
            "duplicate keys": b'{"schema_version":1,"schema_version":1}',
            "nan": b'{"schema_version":NaN}',
            "not an object": b"[1]",
            "extra key": json.dumps(dict(good, extra=1)).encode(),
            "missing key": json.dumps({"schema_version": 1, "fingerprint": FP_A}).encode(),
            "version 2": json.dumps(dict(good, schema_version=2)).encode(),
            "version true": json.dumps(dict(good, schema_version=True)).encode(),
            "version float": b'{"fingerprint":"%s","schema_version":1.0,"sent_at":"x"}' % FP_A.encode(),
            "short fingerprint": json.dumps(dict(good, fingerprint="a" * 63)).encode(),
            "upper fingerprint": json.dumps(dict(good, fingerprint="A" * 64)).encode(),
            "non-hex fingerprint": json.dumps(dict(good, fingerprint="g" * 64)).encode(),
            "fingerprint not a string": json.dumps(dict(good, fingerprint=7)).encode(),
            "naive sent_at": json.dumps(dict(good, sent_at="2026-12-04T01:12:09")).encode(),
            "offset sent_at": json.dumps(
                dict(good, sent_at="2026-12-04T11:12:09+10:00")
            ).encode(),
            "garbage sent_at": json.dumps(dict(good, sent_at="yesterday")).encode(),
            "sent_at not a string": json.dumps(dict(good, sent_at=5)).encode(),
        }
        for name, raw in cases.items():
            with self.subTest(name):
                (self.root / "notify-state.json").write_bytes(raw)
                with self.assertRaises(notify.NotifyStateInvalid) as caught:
                    notify.read_notify_state(self.root)
                self.assertEqual("notify_state_invalid", caught.exception.code)
                self.assertEqual("notify_state_invalid", str(caught.exception))

    def test_a_directory_in_the_way_is_invalid_not_a_crash(self):
        (self.root / "notify-state.json").mkdir()

        with self.assertRaises(notify.NotifyStateInvalid):
            notify.read_notify_state(self.root)

    def test_a_write_to_a_missing_directory_is_a_state_write_failure(self):
        with self.assertRaises(scheduled_state.StateWriteFailed):
            notify.write_notify_state(
                self.root / "missing", notify.NotifyState(FP_A, SENT)
            )

    def test_a_naive_sent_at_is_refused_at_write(self):
        with self.assertRaises(ValueError):
            notify.write_notify_state(
                self.root, notify.NotifyState(FP_A, datetime(2026, 12, 4, 1, 0, 0))
            )
        self.assertFalse((self.root / "notify-state.json").exists())


class DedupCliTest(unittest.TestCase):
    """D-246 to D-249 and NOTIF-03 through the CLI, with a counting fake
    account factory so Graph contact is observable."""

    def setUp(self) -> None:
        holder = tempfile.TemporaryDirectory()
        self.addCleanup(holder.cleanup)
        self.root = Path(holder.name)
        self.config = write_config(self.root)
        self.state_path = self.root / "notify-state.json"

    def record(self, **overrides) -> None:
        scheduled_state.write_last_run(self.root, build_record(**overrides))

    def run_at(self, when, factory=None, environ=None):
        factory = _Factory() if factory is None else factory
        code, stdout = run_main(
            self.config, factory, environ=environ, clock=lambda: when
        )
        lines = stdout.splitlines()
        self.assertEqual(1, len(lines), stdout)
        return code, json.loads(lines[0]), factory

    def state(self) -> dict:
        return json.loads(self.state_path.read_text(encoding="ascii"))

    def write_state(self, fingerprint: str, sent_at: datetime) -> None:
        self.state_path.write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "fingerprint": fingerprint,
                    "sent_at": sent_at.isoformat(timespec="microseconds"),
                }
            ),
            encoding="ascii",
        )

    def current_fingerprint(self, environ=None) -> str:
        raw = (self.root / "last-run.json").read_bytes()
        return notify.compose(
            raw, MONITOR if environ is None else environ, direct_config(), NOW
        ).fingerprint

    # -- the first send ---------------------------------------------------

    def test_the_first_failure_sends_with_no_state_and_records_it(self):
        self.record()

        code, line, factory = self.run_at(NOW)

        self.assertEqual(0, code)
        self.assertEqual("sent", line["outcome"])
        self.assertEqual("no_state", line["dedup"])
        self.assertEqual("not_applicable", line["failure_code"])
        self.assertEqual(1, len(factory.accounts[0].messages))
        self.assertEqual(
            {
                "schema_version": 1,
                "fingerprint": self.current_fingerprint(),
                "sent_at": "2026-12-04T01:12:09.000000+00:00",
            },
            self.state(),
        )
        self.assertEqual(0o640, self.state_path.stat().st_mode & 0o777)
        self.assertRegex(self.state()["fingerprint"], r"^[0-9a-f]{64}$")
        self.assertEqual([], list(self.root.glob(".notify-state.*")))

    # -- suppression --------------------------------------------------------

    def test_a_repeat_within_the_interval_is_suppressed_with_no_graph_contact(self):
        self.record()
        self.run_at(NOW)
        before = self.state_path.read_bytes()
        factory = _Factory()

        code, line, _ = self.run_at(NOW + DAY, factory)

        self.assertEqual(0, code)
        self.assertEqual("suppressed", line["outcome"])
        self.assertEqual("repeat_within_interval", line["dedup"])
        self.assertEqual("not_applicable", line["failure_code"])
        self.assertEqual([], factory.accounts)
        self.assertEqual(before, self.state_path.read_bytes())

    def test_exactly_the_interval_sends_and_one_microsecond_less_suppresses(self):
        self.record()
        self.run_at(NOW)

        _, line, factory = self.run_at(NOW + 3 * DAY - MICRO)
        self.assertEqual(("suppressed", []), (line["outcome"], factory.accounts))

        _, line, factory = self.run_at(NOW + 3 * DAY)
        self.assertEqual(("sent", "interval_elapsed"), (line["outcome"], line["dedup"]))
        self.assertEqual(1, len(factory.accounts))
        self.assertEqual("2026-12-07T01:12:09.000000+00:00", self.state()["sent_at"])

    def test_the_interval_comes_from_the_notify_table(self):
        write_config(self.root, notify_table(renotify_days=1))
        self.record()
        self.run_at(NOW)

        _, line, _ = self.run_at(NOW + DAY - MICRO)
        self.assertEqual("suppressed", line["outcome"])
        _, line, _ = self.run_at(NOW + DAY)
        self.assertEqual("sent", line["outcome"])

    def test_an_unescalated_standing_action_never_changes_the_decision(self):
        self.record()
        self.run_at(NOW)
        self.record(standing_actions=standing_actions()[1:])

        _, line, factory = self.run_at(NOW + DAY)

        self.assertEqual("suppressed", line["outcome"])
        self.assertEqual([], factory.accounts)

    def test_new_timestamps_never_change_the_decision(self):
        self.record()
        self.run_at(NOW)
        self.record(
            started_at=STARTED + DAY,
            finished_at=FINISHED + DAY,
            report_directory="20261205T010203000000Z",
        )

        _, line, _ = self.run_at(NOW + DAY)

        self.assertEqual("suppressed", line["outcome"])

    # -- a changed failure --------------------------------------------------

    def test_a_different_failed_order_sends_at_once(self):
        self.record()
        self.run_at(NOW)
        self.record(failed_order_ids=("OK0VUZ", "EXP001"))

        _, line, factory = self.run_at(NOW + MICRO)

        self.assertEqual(("sent", "fingerprint_changed"), (line["outcome"], line["dedup"]))
        self.assertEqual(1, len(factory.accounts[0].messages))
        self.assertEqual(self.current_fingerprint(), self.state()["fingerprint"])

    def test_a_new_failure_code_or_systemd_result_sends_at_once(self):
        self.record()
        self.run_at(NOW)

        self.record(failure_codes=("held_for_review", "step_killed"))
        _, line, _ = self.run_at(NOW + MICRO)
        self.assertEqual("fingerprint_changed", line["dedup"])

        timeout = {**CREDENTIALS, **MONITOR, "MONITOR_SERVICE_RESULT": "timeout"}
        _, line, _ = self.run_at(NOW + 2 * MICRO, environ=timeout)
        self.assertEqual("fingerprint_changed", line["dedup"])

    def test_an_escalated_standing_action_changes_the_fingerprint(self):
        self.record()
        self.run_at(NOW)
        self.record(standing_actions=standing_actions()[:1])

        _, line, _ = self.run_at(NOW + MICRO)

        self.assertEqual("fingerprint_changed", line["dedup"])

    # -- a healthy run resets -----------------------------------------------

    def test_a_success_after_the_last_send_makes_the_next_failure_send_at_once(self):
        self.record()
        self.run_at(NOW)
        self.record(last_success=NOW + timedelta(minutes=30))

        _, line, factory = self.run_at(NOW + timedelta(hours=1))

        self.assertEqual(("sent", "healthy_run_since"), (line["outcome"], line["dedup"]))
        self.assertEqual(1, len(factory.accounts))

    def test_a_success_equal_to_the_last_send_does_not_reset(self):
        self.record()
        self.run_at(NOW)
        self.record(last_success=NOW)

        _, line, factory = self.run_at(NOW + timedelta(hours=1))

        self.assertEqual("suppressed", line["outcome"])
        self.assertEqual([], factory.accounts)

    def test_a_success_one_microsecond_after_the_last_send_resets(self):
        self.record()
        self.run_at(NOW)
        self.record(last_success=NOW + MICRO)

        _, line, _ = self.run_at(NOW + timedelta(hours=1))

        self.assertEqual("healthy_run_since", line["dedup"])

    # -- a stale or unknown result ----------------------------------------

    def test_two_stale_timeouts_dedup_whatever_the_stale_files_held(self):
        timeout = {**CREDENTIALS, **MONITOR, "MONITOR_SERVICE_RESULT": "timeout"}
        self.record(invocation_id=OTHER_INVOCATION)
        _, first, _ = self.run_at(NOW, environ=timeout)
        self.record(
            invocation_id=OTHER_INVOCATION,
            failure_codes=("step_killed",),
            failed_order_ids=("EXP001",),
        )

        _, second, factory = self.run_at(NOW + DAY, environ=timeout)

        self.assertEqual(("sent", "no_state"), (first["outcome"], first["dedup"]))
        self.assertEqual("stale", first["record_state"])
        self.assertEqual("suppressed", second["outcome"])
        self.assertEqual([], factory.accounts)

    def test_a_stale_fingerprint_is_the_result_class_alone(self):
        self.record(invocation_id=OTHER_INVOCATION)
        stale_a = self.current_fingerprint()
        self.record(invocation_id=OTHER_INVOCATION, failed_order_ids=("EXP001",))
        stale_b = self.current_fingerprint()
        self.record()
        fresh = self.current_fingerprint()

        self.assertEqual(stale_a, stale_b)
        self.assertNotEqual(stale_a, fresh)

    def test_an_unknown_result_dedups_too(self):
        bare = {**CREDENTIALS}
        self.record()
        self.run_at(NOW, environ=bare)

        _, line, factory = self.run_at(NOW + DAY, environ=bare)

        self.assertEqual("suppressed", line["outcome"])
        self.assertEqual([], factory.accounts)

    def test_a_stale_record_with_a_later_success_resets(self):
        self.record(invocation_id=OTHER_INVOCATION)
        self.run_at(NOW)
        self.record(
            invocation_id=OTHER_INVOCATION, last_success=NOW + timedelta(minutes=1)
        )

        _, line, _ = self.run_at(NOW + timedelta(hours=1))

        self.assertEqual("healthy_run_since", line["dedup"])

    # -- only a confirmed send writes state (D-249) --------------------------

    def test_a_failed_send_leaves_no_state_and_the_next_failure_sends(self):
        self.record()

        code, line, _ = self.run_at(NOW, _Factory(send_result=False))

        self.assertEqual(1, code)
        self.assertEqual(
            ("failed", "notify_send_failed", "no_state"),
            (line["outcome"], line["failure_code"], line["dedup"]),
        )
        self.assertFalse(self.state_path.exists())

        code, line, factory = self.run_at(NOW + MICRO)

        self.assertEqual((0, "sent"), (code, line["outcome"]))
        self.assertTrue(self.state_path.exists())

    def test_a_failed_send_leaves_an_existing_state_byte_identical(self):
        self.record()
        self.run_at(NOW)
        before = self.state_path.read_bytes()
        self.record(failed_order_ids=("EXP001",))

        code, line, _ = self.run_at(NOW + DAY, _Factory(send_result=False))

        self.assertEqual(1, code)
        self.assertEqual("fingerprint_changed", line["dedup"])
        self.assertEqual(before, self.state_path.read_bytes())

    def test_a_raising_factory_leaves_the_state_alone_too(self):
        self.record()

        def broken(*args, **kwargs):
            raise OSError("boom")

        code, line, _ = self.run_at(NOW, broken)

        self.assertEqual((1, "notify_send_failed"), (code, line["failure_code"]))
        self.assertFalse(self.state_path.exists())

    # -- a de-dup fault still sends (NOTIF-03) ------------------------------

    def test_an_unreadable_malformed_or_future_state_still_sends_and_is_repaired(self):
        self.record()
        good = {
            "schema_version": 1,
            "fingerprint": self.current_fingerprint(),
            "sent_at": NOW.isoformat(timespec="microseconds"),
        }
        cases = {
            "corrupt": b"not json",
            "oversize": b" " * 5000,
            "duplicate keys": b'{"schema_version":1,"schema_version":1}',
            "non utf-8": b"\xff\xfe",
            "extra key": json.dumps(dict(good, extra=1)).encode(),
            "version 2": json.dumps(dict(good, schema_version=2)).encode(),
            "bad fingerprint": json.dumps(dict(good, fingerprint="zz")).encode(),
            "naive time": json.dumps(dict(good, sent_at="2026-12-04T01:12:09")).encode(),
            "future dated": json.dumps(
                dict(good, sent_at=(NOW + 2 * DAY).isoformat(timespec="microseconds"))
            ).encode(),
        }
        later = NOW + timedelta(hours=1)
        for name, raw in cases.items():
            with self.subTest(name):
                self.state_path.write_bytes(raw)

                code, line, factory = self.run_at(later)

                self.assertEqual(0, code)
                self.assertEqual(("sent", "state_unreadable"), (line["outcome"], line["dedup"]))
                self.assertEqual(1, len(factory.accounts[0].messages))
                self.assertEqual(
                    later.isoformat(timespec="microseconds"), self.state()["sent_at"]
                )
                self.assertEqual(0o640, self.state_path.stat().st_mode & 0o777)

    def test_a_directory_where_the_state_file_belongs_still_sends_then_fails_the_write(self):
        self.record()
        self.state_path.mkdir()

        code, line, factory = self.run_at(NOW)

        self.assertEqual(1, len(factory.accounts[0].messages))
        self.assertEqual(
            (1, "sent", "state_unreadable", "notify_state_write_failed"),
            (code, line["outcome"], line["dedup"], line["failure_code"]),
        )

    def test_a_state_write_failure_after_a_send_exits_1_naming_it(self):
        self.record()
        with mock.patch.object(
            notify, "write_notify_state", side_effect=scheduled_state.StateWriteFailed()
        ):
            code, line, factory = self.run_at(NOW)

        self.assertEqual(1, len(factory.accounts[0].messages))
        self.assertEqual(
            (1, "sent", "no_state", "notify_state_write_failed"),
            (code, line["outcome"], line["dedup"], line["failure_code"]),
        )
        self.assertFalse(self.state_path.exists())

    def test_a_bug_in_the_decision_still_sends(self):
        self.record()
        with mock.patch.object(notify, "decide_send", side_effect=RuntimeError("bug")):
            code, line, factory = self.run_at(NOW)

        self.assertEqual(0, code)
        self.assertEqual(("sent", "state_unreadable"), (line["outcome"], line["dedup"]))
        self.assertEqual(1, len(factory.accounts[0].messages))

    # -- one clock reading ------------------------------------------------

    def test_one_clock_reading_serves_the_decision_the_render_and_sent_at(self):
        self.record(invocation_id=OTHER_INVOCATION)
        readings = [NOW, NOW + timedelta(hours=7), NOW + timedelta(hours=8)]
        calls = []

        def clock():
            calls.append(1)
            return readings[min(len(calls), len(readings)) - 1]

        factory = _Factory()
        run_main(self.config, factory, clock=clock)

        self.assertEqual(1, len(calls))
        self.assertEqual("2026-12-04T01:12:09.000000+00:00", self.state()["sent_at"])
        self.assertTrue(
            factory.accounts[0].messages[0].body.endswith(
                '--since "2026-12-03 01:12:09 UTC"\n'
            )
        )

    def test_a_config_error_touches_no_state(self):
        self.record()
        write_config(self.root, table="")

        code, line, factory = self.run_at(NOW)

        self.assertEqual(1, code)
        self.assertEqual("notify_config_invalid", line["failure_code"])
        self.assertFalse(self.state_path.exists())


def _assessment(record_overrides=None, environ=None, raw=None):
    raw = (
        json.dumps(build_record(**(record_overrides or {}))).encode()
        if raw is None
        else raw
    )
    record = scheduled_state.parse_last_run(raw)
    return notify.assess(record, notify.read_monitor(MONITOR if environ is None else environ))


def _fp(**overrides) -> str:
    return notify.fingerprint(_assessment(overrides))


class FingerprintPropertyTest(unittest.TestCase):
    """D-246 edges: the fingerprint is a function of the failure set and the
    result class, and of nothing else."""

    def test_order_and_duplication_of_codes_and_ids_do_not_matter(self):
        base = _assessment(
            dict(
                failure_codes=("held_for_review", "step_killed"),
                failed_order_ids=("OK0VUZ", "EXP001"),
            )
        )
        shuffled = dataclasses.replace(
            base,
            record=dataclasses.replace(
                base.record,
                failure_codes=("step_killed", "held_for_review", "step_killed"),
                failed_order_ids=("OK0VUZ", "EXP001", "EXP001", "OK0VUZ"),
            ),
        )

        self.assertEqual(notify.fingerprint(base), notify.fingerprint(shuffled))
        self.assertEqual(
            _fp(failure_codes=("step_killed", "held_for_review"), failed_order_ids=("EXP001", "OK0VUZ")),
            _fp(failure_codes=("held_for_review", "step_killed", "step_killed"), failed_order_ids=("OK0VUZ", "EXP001", "OK0VUZ")),
        )

    def test_the_order_of_escalated_actions_does_not_matter(self):
        escalated = [
            dict(standing_actions()[0], order_id=order_id, escalated=True)
            for order_id in ("OK0VUZ", "K7XG2P")
        ]

        self.assertEqual(
            _fp(standing_actions=escalated), _fp(standing_actions=escalated[::-1])
        )

    def test_an_unescalated_standing_action_never_changes_it(self):
        self.assertEqual(_fp(), _fp(standing_actions=standing_actions()[1:]))
        self.assertEqual(
            _fp(standing_actions=standing_actions()[:1]),
            _fp(standing_actions=standing_actions()),
        )

    def test_timestamps_and_the_report_directory_never_change_it(self):
        base = _fp()
        for name, overrides in {
            "started_at": dict(started_at=STARTED + DAY),
            "finished_at": dict(finished_at=FINISHED + DAY),
            "last_success": dict(last_success=SUCCESS),
            "report_directory": dict(report_directory="20261205T010203000000Z"),
            "first_seen": dict(
                standing_actions=[dict(standing_actions()[1], first_seen=None)]
            ),
        }.items():
            with self.subTest(name):
                self.assertEqual(base, _fp(**overrides))

    def test_a_changed_code_order_escalation_or_result_changes_it(self):
        base = _fp()
        for name, value in {
            "another code": _fp(failure_codes=("step_killed",)),
            "an extra code": _fp(failure_codes=("held_for_review", "step_killed")),
            "another order": _fp(failed_order_ids=("EXP001",)),
            "an extra order": _fp(failed_order_ids=("OK0VUZ", "EXP001")),
            "no order": _fp(failed_order_ids=()),
            "an escalated action": _fp(standing_actions=standing_actions()[:1]),
            "another result": notify.fingerprint(
                _assessment(environ={**MONITOR, "MONITOR_SERVICE_RESULT": "timeout"})
            ),
        }.items():
            with self.subTest(name):
                self.assertNotEqual(base, value)

    def test_the_escalated_order_id_is_part_of_it(self):
        one = dict(standing_actions()[0], order_id="OK0VUZ")
        two = dict(standing_actions()[0], order_id="K7XG2P")

        self.assertNotEqual(_fp(standing_actions=[one]), _fp(standing_actions=[two]))

    def test_stale_assessments_hash_the_result_class_alone(self):
        timeout = {**MONITOR, "MONITOR_SERVICE_RESULT": "timeout"}
        a = _assessment(dict(invocation_id=OTHER_INVOCATION), environ=timeout)
        b = _assessment(
            dict(
                invocation_id=OTHER_INVOCATION,
                failure_codes=("step_killed",),
                failed_order_ids=("EXP001",),
                standing_actions=standing_actions(),
            ),
            environ=timeout,
        )
        gone = notify.assess(None, notify.read_monitor(timeout))
        exit_code = _assessment(dict(invocation_id=OTHER_INVOCATION))

        self.assertEqual("stale", a.state)
        self.assertEqual(notify.fingerprint(a), notify.fingerprint(b))
        self.assertEqual(notify.fingerprint(a), notify.fingerprint(gone))
        self.assertNotEqual(notify.fingerprint(a), notify.fingerprint(exit_code))

    def test_it_is_64_lowercase_hex(self):
        self.assertRegex(_fp(), r"^[0-9a-f]{64}$")


if __name__ == "__main__":
    unittest.main()
