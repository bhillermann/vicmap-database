"""CRED-02 live acceptance: the scoped registration reads and sends as the one
mailbox and is refused on any other (D-251..D-253).

``LiveAcceptanceTest`` talks to the real tenant. It skips -- never fails --
unless ``VICMAP_ACCEPTANCE=1`` and every run-time variable is set. The other
mailbox and the recipient arrive only through the environment: they are never
committed, printed or recorded (D-252, D-253). Every probe and the notifier
send go to the operator's own recipient, so a scoping failure lands with the
operator and nobody else.

The record holds integer HTTP status codes, fixed placeholders, a closed
``notifier_send`` word, a UTC time and a schema version. It is written before
the assertions run, so a failing run still leaves its evidence.
``AcceptanceRecordOfflineTest`` proves the redaction against a fake Graph
whose responses carry sentinels.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]

_RUN_FLAG = "VICMAP_ACCEPTANCE"
_OTHER_MAILBOX_VAR = "VICMAP_ACCEPTANCE_OTHER_MAILBOX"
_RECIPIENT_VAR = "VICMAP_ACCEPTANCE_RECIPIENT"
_RECORD_VAR = "VICMAP_ACCEPTANCE_RECORD"
_CREDENTIAL_VARS = ("O365_AUTH_ID", "O365_AUTH_SECRET", "TENANT_ID")
_DEFAULT_RECORD = (
    REPO_ROOT
    / ".planning"
    / "phases"
    / "13-scoped-credential-and-failure-email"
    / "13-ACCEPTANCE.json"
)

_SCHEMA_VERSION = 1
_PROBE_SUBJECT = "CRED-02 acceptance probe"
_PROBE_BODY = (
    "This is a probe from the CRED-02 live acceptance test of the vicmap "
    "scheduled run. It carries no data. It may be deleted."
)
_STATUS_KEYS = (
    "read_as_mailbox",
    "send_as_mailbox",
    "read_as_other_mailbox",
    "send_as_other_mailbox",
)
_RECORD_KEYS = frozenset(
    {
        "schema_version",
        "recorded_at",
        "mailbox",
        "other_mailbox",
        "recipient",
        "notifier_send",
    }
    | set(_STATUS_KEYS)
)


def _read_url(base: str, mailbox: str) -> str:
    return f"{base}users/{mailbox}/mailFolders/inbox/messages?$top=1&$select=id"


def _send_url(base: str, mailbox: str) -> str:
    return f"{base}users/{mailbox}/sendMail"


def _send_payload(recipient: str) -> dict:
    return {
        "message": {
            "subject": _PROBE_SUBJECT,
            "body": {"contentType": "Text", "content": _PROBE_BODY},
            "toRecipients": [{"emailAddress": {"address": recipient}}],
        },
        "saveToSentItems": False,
    }


def run_probes(con, base: str, mailbox: str, other_mailbox: str, recipient: str) -> dict:
    """Four raw requests; only the integer status of each response is kept.

    ``con`` must not raise on an HTTP error status (``raise_http_errors=False``
    in the SDK). Response text, headers and URLs are never read.
    """

    statuses = {}
    for label, address in (("mailbox", mailbox), ("other_mailbox", other_mailbox)):
        statuses[f"read_as_{label}"] = int(con.get(_read_url(base, address)).status_code)
        statuses[f"send_as_{label}"] = int(
            con.post(_send_url(base, address), data=_send_payload(recipient)).status_code
        )
    return statuses


def build_record(statuses: dict, notifier_sent: bool, recorded_at: datetime) -> dict:
    record = {
        "schema_version": _SCHEMA_VERSION,
        "recorded_at": recorded_at.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "mailbox": "automations",
        "other_mailbox": "other-mailbox",
        "recipient": "recipient",
        "notifier_send": "sent" if notifier_sent else "failed",
    }
    for key in _STATUS_KEYS:
        record[key] = int(statuses[key])
    return record


def write_record(path: Path, record: dict) -> None:
    text = json.dumps(record, sort_keys=True, indent=2, ensure_ascii=True) + "\n"
    Path(path).write_text(text, encoding="ascii")


class _FakeResponse:
    def __init__(self, status_code: int, text: str, url: str) -> None:
        self.status_code = status_code
        self.text = text
        self.url = url
        self.headers = {"x-sentinel": text}

    def json(self):  # pragma: no cover - the code under test must not call this
        raise AssertionError("the probe must not read the response body")


class _FakeConnection:
    """Records every request and answers 200, 202, 403, 403 in order."""

    def __init__(self, sentinel: str) -> None:
        self.requests: list[tuple[str, str, object]] = []
        self._codes = iter((200, 202, 403, 403))
        self._sentinel = sentinel

    def _answer(self, method: str, url: str, data) -> _FakeResponse:
        self.requests.append((method, url, data))
        return _FakeResponse(next(self._codes), self._sentinel, self._sentinel + url)

    def get(self, url, params=None, **kwargs):
        return self._answer("get", url, None)

    def post(self, url, data=None, **kwargs):
        return self._answer("post", url, data)


class AcceptanceRecordOfflineTest(unittest.TestCase):
    """Always runs: the probe shape and the record's redaction, no network."""

    # Not real: an address, a GUID-shaped id and a token-like string.
    SENTINEL = (
        "sentinel.person@example.invalid "
        "123e4567-e89b-12d3-a456-426614174000 "
        "eyJhbGciOiJSUzI1NiJ9.sentinelpayload.sentinelsignature"
    )
    MAILBOX = "role.mailbox@example.invalid"
    OTHER = "someone.else@example.invalid"
    RECIPIENT = "operator@example.invalid"
    BASE = "https://graph.example.invalid/v1.0/"

    def _probe(self):
        con = _FakeConnection(self.SENTINEL)
        statuses = run_probes(con, self.BASE, self.MAILBOX, self.OTHER, self.RECIPIENT)
        return con, statuses

    def test_statuses_are_integers_in_the_expected_order(self):
        _con, statuses = self._probe()
        self.assertEqual(
            statuses,
            {
                "read_as_mailbox": 200,
                "send_as_mailbox": 202,
                "read_as_other_mailbox": 403,
                "send_as_other_mailbox": 403,
            },
        )
        for value in statuses.values():
            self.assertIs(type(value), int)

    def test_requests_use_each_mailbox_and_only_the_one_recipient(self):
        con, _statuses = self._probe()
        self.assertEqual(
            [(method, url) for method, url, _ in con.requests],
            [
                ("get", _read_url(self.BASE, self.MAILBOX)),
                ("post", _send_url(self.BASE, self.MAILBOX)),
                ("get", _read_url(self.BASE, self.OTHER)),
                ("post", _send_url(self.BASE, self.OTHER)),
            ],
        )
        sends = [data for method, _url, data in con.requests if method == "post"]
        self.assertEqual(len(sends), 2)
        for data in sends:
            self.assertIs(data["saveToSentItems"], False)
            self.assertEqual(
                data["message"]["toRecipients"],
                [{"emailAddress": {"address": self.RECIPIENT}}],
            )
            self.assertEqual(data["message"]["body"]["contentType"], "Text")

    def test_the_record_holds_only_codes_and_placeholders(self):
        _con, statuses = self._probe()
        record = build_record(
            statuses, True, datetime(2026, 12, 14, 9, 30, 15, tzinfo=timezone.utc)
        )
        with tempfile.TemporaryDirectory() as scratch:
            path = Path(scratch) / "record.json"
            write_record(path, record)
            text = path.read_text(encoding="ascii")
        loaded = json.loads(text)
        self.assertEqual(set(loaded), _RECORD_KEYS)
        for key in _STATUS_KEYS:
            self.assertIs(type(loaded[key]), int)
        self.assertEqual(loaded["schema_version"], 1)
        self.assertEqual(loaded["recorded_at"], "2026-12-14T09:30:15Z")
        self.assertEqual(loaded["mailbox"], "automations")
        self.assertEqual(loaded["other_mailbox"], "other-mailbox")
        self.assertEqual(loaded["recipient"], "recipient")
        self.assertEqual(loaded["notifier_send"], "sent")
        self.assertNotIn("@", text)
        self.assertNotIn("sentinel", text.lower())
        self.assertNotIn("example.invalid", text)
        self.assertIsNone(re.search(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-", text))
        self.assertTrue(text.endswith("\n"))

    def test_a_failed_notifier_send_is_recorded_as_failed(self):
        _con, statuses = self._probe()
        record = build_record(statuses, False, datetime.now(timezone.utc))
        self.assertEqual(record["notifier_send"], "failed")


class LiveAcceptanceTest(unittest.TestCase):
    """CRED-02 and OPS-05 against the real tenant, run by the operator."""

    def setUp(self):
        if os.environ.get(_RUN_FLAG) != "1":
            self.skipTest(f"{_RUN_FLAG} is not 1 -- live acceptance skipped, not failed")
        for name in (*_CREDENTIAL_VARS, _OTHER_MAILBOX_VAR, _RECIPIENT_VAR):
            if not os.environ.get(name):
                self.skipTest(f"{name} unset -- live acceptance skipped, not failed")

    def test_scoped_registration_reads_sends_and_is_refused_elsewhere(self):
        from O365 import Account
        from O365.utils.token import MemoryTokenBackend

        from vicmap_acquire import config, graph
        from vicmap_acquire.config import NotifyConfig
        from vicmap_acquire.notify import GraphMailer, compose

        mailbox = config.load_config(REPO_ROOT / "vicmap.toml").mailbox
        other_mailbox = os.environ[_OTHER_MAILBOX_VAR]
        recipient = os.environ[_RECIPIENT_VAR]

        graph._suppress_provider_logging()
        account = Account(
            (os.environ["O365_AUTH_ID"], os.environ["O365_AUTH_SECRET"]),
            auth_flow_type="credentials",
            tenant_id=os.environ["TENANT_ID"],
            token_backend=MemoryTokenBackend(),
            request_retries=0,
            timeout=30,
            raise_http_errors=False,
        )
        if not account.authenticate(
            requested_scopes=["https://graph.microsoft.com/.default"]
        ):
            self.fail("authentication failed: no probe could run")

        statuses = run_probes(
            account.con,
            account.protocol.service_url,
            mailbox,
            other_mailbox,
            recipient,
        )

        # The notifier's own send path, live: the generic "result unknown" email.
        now = datetime.now(timezone.utc)
        composition = compose(None, {}, NotifyConfig((recipient,), "acceptance", 3, mailbox), now)
        notifier_sent = GraphMailer(os.environ, mailbox).send(
            [recipient], composition.subject, composition.body
        )

        record = build_record(statuses, notifier_sent, now)
        record_path = Path(os.environ.get(_RECORD_VAR) or _DEFAULT_RECORD)
        write_record(record_path, record)  # before asserting: failures keep evidence

        expected = {
            "read_as_mailbox": 200,
            "send_as_mailbox": 202,
            "read_as_other_mailbox": 403,
            "send_as_other_mailbox": 403,
            "notifier_send": "sent",
        }
        observed = {key: record[key] for key in expected}
        self.assertEqual(observed, expected, f"record: {record}")


if __name__ == "__main__":
    unittest.main()
