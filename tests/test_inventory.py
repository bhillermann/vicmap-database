"""Scan dispositions and per-order classification for ``run_inventory`` (Plan 06-05)."""

from __future__ import annotations

import dataclasses
import random
import unittest
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from urllib.parse import quote

from vicmap_acquire.graph import (
    GraphScanFailed,
    MailboxAccessFailed,
    MessageMetadata,
)
from vicmap_acquire.inventory import (
    INVENTORY_CUTOFF_UTC,
    InventoryNote,
    InventoryPolicy,
    InventoryResult,
    MessageRef,
    OperatorAction,
    OrderInventory,
    OrderStatus,
    required_actions,
    run_inventory,
)

SENDER = "noreply@datashare.maps.vic.gov.au"
UNTRUSTED_SENDER = "gis.helpdesk@deeca.vic.gov.au"
MAILBOX = "automations@vegetationlink.com.au"

# D-105 verbatim subject templates, re-declared here on purpose: the tests must
# not import the production tables they are checking.
READY = "Your DataShare Order {order_id} is ready to download"
READY_HASH = "Your order #{order_id} is ready to download"
CONFIRMATION = "Your DataShare Order {order_id} is confirmed"
ORDER_ISSUE = "There was an issue with your DataShare Order {order_id}"
DEECA = "OFFICIAL: DataShare Order ID: {first} and {second} Cancelled"

# D-106 real header shapes; IPs are RFC 5737 documentation addresses.
_BODY = (
    "spf=pass (sender IP is 192.0.2.10) smtp.mailfrom=datashare.maps.vic.gov.au; "
    "dkim=pass (signature was verified) header.d=datashare.maps.vic.gov.au;"
    "dmarc=pass action=none header.from=datashare.maps.vic.gov.au;"
    "compauth=pass reason=100"
)
TRUSTED_AUTH = "mx.microsoft.com 1; " + _BODY  # mail after 2026-09-23
LEGACY_AUTH = _BODY  # mail before 2026-09-23
DKIM_FAIL_AUTH = TRUSTED_AUTH.replace("dkim=pass", "dkim=fail")
BESTGUESS_AUTH = TRUSTED_AUTH.replace("dmarc=pass", "dmarc=bestguesspass")
OTHER_AUTHSERV_AUTH = "evil.example.net 1; " + _BODY

REFERENCE_TIME = datetime(2026, 11, 4, 0, 0, tzinfo=timezone.utc)
MARGIN = timedelta(hours=1)
RETENTION = timedelta(days=7)
T0 = datetime(2026, 10, 25, 9, 0, tzinfo=timezone.utc)


def at(minutes: int) -> datetime:
    return T0 + timedelta(minutes=minutes)


def _unsigned_url(order_id: str, *, name_id: str | None = None) -> str:
    # D-107: the real DataShare shape has no query string at all.
    return (
        "https://s3.ap-southeast-2.amazonaws.com/cl-isd-prd-datashare-s3-delivery/"
        f"test/Order_{name_id or order_id}.zip"
    )


def _sigv4_url(order_id: str, signed_at: datetime, expires_seconds: int) -> str:
    stamp = signed_at.strftime("%Y%m%dT%H%M%SZ")
    return (
        _unsigned_url(order_id)
        + "?X-Amz-Algorithm=AWS4-HMAC-SHA256"
        + f"&X-Amz-Date={stamp}&X-Amz-Expires={expires_seconds}"
        + "&X-Amz-SignedHeaders=host&X-Amz-Signature=" + "ab" * 32
    )


def _safelinks_url(wrapped: str) -> str:
    return (
        "https://aus01.safelinks.protection.outlook.com/?url="
        + quote(wrapped, safe="")
        + "&data=05%7C02%7Creserved&sdata=reserved&reserved=0"
    )


def _mime(
    subject: str,
    *,
    sender: str = SENDER,
    auth: str = TRUSTED_AUTH,
    body: str | None = None,
    charset: str | None = None,
) -> bytes:
    message = EmailMessage()
    message["From"] = sender
    message["To"] = MAILBOX
    message["Subject"] = subject
    message["Authentication-Results"] = auth
    message.set_content(body if body is not None else "Nothing to download here.\n")
    raw = message.as_bytes()
    if charset is not None:
        raw = raw.replace(b'charset="utf-8"', f'charset="{charset}"'.encode())
        raw = raw.replace(b"charset=utf-8", f"charset={charset}".encode())
    return raw


def _ready_body(url: str) -> str:
    return f"Your order is ready.\n\nDownload: {url}\n"


def msg(
    message_id: str,
    subject: str,
    received: datetime,
    *,
    sender: str = SENDER,
    auth: str = TRUSTED_AUTH,
    url: str | None = None,
    body: str | None = None,
    charset: str | None = None,
):
    """Return ``(metadata, mime)`` for one fake inbox message."""

    if body is None and url is not None:
        body = _ready_body(url)
    metadata = MessageMetadata(
        graph_message_id=message_id,
        received_datetime_utc=received,
        sender=sender,
        subject=subject,
    )
    return metadata, _mime(subject, sender=sender, auth=auth, body=body, charset=charset)


def ready(
    message_id: str,
    order_id: str,
    received: datetime,
    *,
    url: str | None = None,
    subject: str | None = None,
    **kwargs,
):
    return msg(
        message_id,
        subject or READY.format(order_id=order_id),
        received,
        url=url if url is not None else _unsigned_url(order_id),
        **kwargs,
    )


class FakeGraph:
    """Records cutoff, MIME fetches and call order; can raise at an index."""

    def __init__(self, messages, *, raise_at_iteration=None, raise_at_fetch=None):
        self._pairs = list(messages)
        self._mime = {meta.graph_message_id: mime for meta, mime in self._pairs}
        self._raise_at_iteration = raise_at_iteration
        self._raise_at_fetch = raise_at_fetch
        self.cutoffs: list[datetime] = []
        self.fetched: list[str] = []
        self.calls: list[str] = []

    def iter_message_metadata(self, cutoff_utc):
        self.cutoffs.append(cutoff_utc)
        self.calls.append("iterate")
        for index, (metadata, _mime_bytes) in enumerate(self._pairs):
            if self._raise_at_iteration is not None and index == self._raise_at_iteration[0]:
                raise self._raise_at_iteration[1]
            yield metadata
        if (
            self._raise_at_iteration is not None
            and self._raise_at_iteration[0] >= len(self._pairs)
        ):
            raise self._raise_at_iteration[1]

    def get_message_mime(self, graph_message_id):
        self.fetched.append(graph_message_id)
        self.calls.append("fetch")
        if self._raise_at_fetch is not None and len(self.fetched) == self._raise_at_fetch[0]:
            raise self._raise_at_fetch[1]
        return self._mime[graph_message_id]


def policy(**overrides) -> InventoryPolicy:
    values = dict(
        allowed_senders=(SENDER,),
        required_authentication_results=("dkim", "dmarc", "compauth"),
        allow_order_id_mismatch=False,
        expiry_margin=MARGIN,
        link_retention=RETENTION,
    )
    values.update(overrides)
    return InventoryPolicy(**values)


def scan(messages, **policy_overrides) -> tuple[InventoryResult, FakeGraph]:
    graph = FakeGraph(messages)
    result = run_inventory(
        graph, policy(**policy_overrides), reference_time=REFERENCE_TIME
    )
    return result, graph


def ref(message_id: str, received: datetime, sender: str = SENDER) -> MessageRef:
    return MessageRef(
        graph_message_id=message_id, received_datetime_utc=received, sender=sender
    )


def order_map(result: InventoryResult) -> dict[str, OrderInventory]:
    return {order.order_id: order for order in result.orders}


def three_trusted_orders():
    return [
        ready("a-1", "AAA111", at(10)),
        ready("b-1", "BBB222", at(20)),
        ready("c-1", "CCC333", at(30)),
    ]


class ScanDispositionTest(unittest.TestCase):
    def test_policy_has_no_order_allowlist_and_cutoff_is_the_constant(self):
        names = {field.name for field in dataclasses.fields(InventoryPolicy)}
        self.assertFalse({name for name in names if "order" in name and "mismatch" not in name})
        result, graph = scan(
            [ready("z-1", "ZZZ999", at(1)), ready("a-1", "AAA111", at(2))]
        )
        self.assertEqual([INVENTORY_CUTOFF_UTC], graph.cutoffs)
        self.assertEqual(["AAA111", "ZZZ999"], [o.order_id for o in result.orders])

    def test_unrecognized_allowlisted_subjects_are_ignored_and_never_fetched(self):
        ignored = [
            msg("v-1", "Your verification code", at(1), body="Code 123456\n"),
            msg("r-1", "RE: " + READY.format(order_id="AB12CD"), at(2)),
            msg("f-1", "FW: " + READY.format(order_id="AB12CD"), at(3)),
        ]
        result, graph = scan(ignored + three_trusted_orders())
        self.assertEqual(6, result.messages_scanned)
        self.assertEqual(["AAA111", "BBB222", "CCC333"], [o.order_id for o in result.orders])
        self.assertEqual((), result.informational)
        self.assertEqual(sorted(["a-1", "b-1", "c-1"]), sorted(graph.fetched))

    def test_origin_failures_are_informational_and_change_nothing(self):
        baseline, _ = scan(three_trusted_orders())
        failing = [
            ready("a-bad", "AAA111", at(500), auth=DKIM_FAIL_AUTH),
            ready("b-bad", "BBB222", at(501), auth=BESTGUESS_AUTH),
            ready("c-bad", "CCC333", at(502), auth=OTHER_AUTHSERV_AUTH),
            ready("n-bad", "NNN000", at(503), auth=DKIM_FAIL_AUTH),
        ]
        result, _ = scan(three_trusted_orders() + failing)
        self.assertEqual(baseline.orders, result.orders)
        self.assertEqual(4, len(result.informational))
        self.assertEqual(
            {InventoryNote.ORIGIN_UNAUTHENTICATED},
            {row.note for row in result.informational},
        )
        self.assertEqual(
            {"AAA111", "BBB222", "CCC333", "NNN000"},
            {row.order_id for row in result.informational},
        )
        # An order whose only mail failed authentication has no order row.
        self.assertNotIn("NNN000", order_map(result))
        self.assertEqual(
            sum(1 for _ in required_actions_all(baseline)),
            sum(1 for _ in required_actions_all(result)),
        )

    def test_trusted_and_legacy_authentication_shapes_both_join_their_order(self):
        result, _ = scan(
            [
                ready("old", "OLD111", datetime(2026, 8, 25, 1, 0, tzinfo=timezone.utc), auth=LEGACY_AUTH),
                ready("new", "NEW222", at(5), auth=TRUSTED_AUTH),
            ]
        )
        self.assertEqual(["NEW222", "OLD111"], [o.order_id for o in result.orders])
        self.assertEqual((), result.informational)

    def test_untrusted_authserv_id_and_bestguesspass_stay_unauthenticated(self):
        result, _ = scan(
            [
                ready("x-1", "XXX111", at(1), auth=OTHER_AUTHSERV_AUTH),
                ready("y-1", "YYY222", at(2), auth=BESTGUESS_AUTH),
            ]
        )
        self.assertEqual((), result.orders)
        self.assertEqual(2, len(result.informational))


def required_actions_all(result: InventoryResult):
    for order in result.orders:
        yield from required_actions(order)


class InformationalPathTest(unittest.TestCase):
    def _deeca(self, message_id="deeca-1", received=None):
        return msg(
            message_id,
            DEECA.format(first="AAA111", second="ZZZ999"),
            received or at(200),
            sender=UNTRUSTED_SENDER,
        )

    def test_deeca_notice_gives_one_informational_row_per_order_from_metadata_only(self):
        extra_untrusted = msg(
            "chatter-1", "Lunch on Friday?", at(201), sender="someone@example.com"
        )
        base = three_trusted_orders()
        baseline, _ = scan(base)
        result, graph = scan(base + [self._deeca(), extra_untrusted])

        rows = [row for row in result.informational if row.message.graph_message_id == "deeca-1"]
        self.assertEqual(["AAA111", "ZZZ999"], sorted(row.order_id for row in rows))
        self.assertEqual({InventoryNote.UNTRUSTED_SENDER}, {row.note for row in rows})
        self.assertEqual(rows[0].message, rows[1].message)
        self.assertEqual(ref("deeca-1", at(200), UNTRUSTED_SENDER), rows[0].message)
        self.assertEqual(2, len(result.informational))
        self.assertNotIn("ZZZ999", order_map(result))
        self.assertNotIn("deeca-1", graph.fetched)
        self.assertNotIn("chatter-1", graph.fetched)
        self.assertEqual(5, result.messages_scanned)
        self.assertEqual(baseline.orders, result.orders)

    def test_untrusted_sender_using_an_exact_ready_subject_changes_no_order(self):
        base = three_trusted_orders()
        baseline, _ = scan(base)
        spoof = ready(
            "spoof-1", "AAA111", at(900), sender=UNTRUSTED_SENDER, auth=TRUSTED_AUTH
        )
        spoof_new = ready(
            "spoof-2", "QQQ777", at(901), sender=UNTRUSTED_SENDER, auth=TRUSTED_AUTH
        )
        result, graph = scan(base + [spoof, spoof_new])
        self.assertEqual(baseline.orders, result.orders)
        self.assertNotIn("QQQ777", order_map(result))
        self.assertEqual(
            {("AAA111", "spoof-1"), ("QQQ777", "spoof-2")},
            {(row.order_id, row.message.graph_message_id) for row in result.informational},
        )
        self.assertEqual({InventoryNote.UNTRUSTED_SENDER}, {r.note for r in result.informational})
        self.assertNotIn("spoof-1", graph.fetched)
        self.assertNotIn("spoof-2", graph.fetched)

    def test_deeca_notice_repeating_one_id_gives_one_row(self):
        notice = msg(
            "deeca-2",
            DEECA.format(first="AAA111", second="AAA111"),
            at(300),
            sender=UNTRUSTED_SENDER,
        )
        result, _ = scan([notice])
        self.assertEqual(["AAA111"], [row.order_id for row in result.informational])

    def test_untrusted_sender_comparison_is_case_insensitive_like_the_allowlist(self):
        # An allowlisted address in a different case is still allowlisted; it is
        # never treated as untrusted just because of its case.
        result, graph = scan(
            [ready("a-1", "AAA111", at(1), sender=SENDER.upper(), auth=TRUSTED_AUTH)]
        )
        self.assertEqual((), result.informational)
        self.assertEqual(["a-1"], graph.fetched)


class ScanAbortTest(unittest.TestCase):
    def _inbox(self):
        return three_trusted_orders() + [ready("d-1", "DDD444", at(40))]

    def test_scan_failure_after_two_records_aborts_the_run(self):
        graph = FakeGraph(self._inbox(), raise_at_iteration=(2, GraphScanFailed()))
        with self.assertRaises(GraphScanFailed):
            run_inventory(graph, policy(), reference_time=REFERENCE_TIME)

    def test_scan_failure_after_the_last_record_still_aborts(self):
        inbox = self._inbox()
        graph = FakeGraph(inbox, raise_at_iteration=(len(inbox), GraphScanFailed()))
        with self.assertRaises(GraphScanFailed):
            run_inventory(graph, policy(), reference_time=REFERENCE_TIME)

    def test_mailbox_access_failure_at_the_first_step_aborts_the_run(self):
        graph = FakeGraph(self._inbox(), raise_at_iteration=(0, MailboxAccessFailed()))
        with self.assertRaises(MailboxAccessFailed):
            run_inventory(graph, policy(), reference_time=REFERENCE_TIME)

    def test_third_mime_fetch_failure_aborts_the_run_with_no_partial_result(self):
        graph = FakeGraph(self._inbox(), raise_at_fetch=(3, GraphScanFailed()))
        outcome = []
        with self.assertRaises(GraphScanFailed):
            outcome.append(run_inventory(graph, policy(), reference_time=REFERENCE_TIME))
        self.assertEqual([], outcome)
        self.assertEqual(3, len(graph.fetched))

    def test_origin_failure_does_not_stop_the_scan(self):
        inbox = [
            ready("a-bad", "AAA111", at(1), auth=DKIM_FAIL_AUTH),
            ready("b-1", "BBB222", at(2)),
        ]
        result, graph = scan(inbox)
        self.assertEqual(["BBB222"], [o.order_id for o in result.orders])
        self.assertEqual(["a-bad", "b-1"], graph.fetched)


class DuplicateMessageTest(unittest.TestCase):
    def test_identical_duplicate_records_count_once(self):
        first = ready("dup-1", "AAA111", at(10))
        again = ready("dup-1", "AAA111", at(10))
        result, graph = scan([first, again, ready("b-1", "BBB222", at(11))])
        self.assertEqual(2, result.messages_scanned)
        self.assertEqual(1, order_map(result)["AAA111"].ready_count)
        self.assertEqual(["dup-1", "b-1"], graph.fetched)

    def test_identical_untrusted_duplicate_gives_one_informational_row(self):
        notice = msg("u-1", DEECA.format(first="AAA111", second="BBB222"), at(5), sender=UNTRUSTED_SENDER)
        result, _ = scan([notice, notice])
        self.assertEqual(1, result.messages_scanned)
        self.assertEqual(2, len(result.informational))

    def test_same_id_with_a_different_subject_aborts(self):
        one = ready("dup-1", "AAA111", at(10))
        other = msg("dup-1", READY.format(order_id="BBB222"), at(10), url=_unsigned_url("BBB222"))
        with self.assertRaises(GraphScanFailed):
            scan([one, other])

    def test_same_id_with_a_different_received_time_aborts(self):
        one = ready("dup-1", "AAA111", at(10))
        other = ready("dup-1", "AAA111", at(11))
        with self.assertRaises(GraphScanFailed):
            scan([one, other])

    def test_same_id_with_a_different_sender_aborts(self):
        one = ready("dup-1", "AAA111", at(10))
        other = ready("dup-1", "AAA111", at(10), sender=UNTRUSTED_SENDER)
        with self.assertRaises(GraphScanFailed):
            scan([one, other])


if __name__ == "__main__":
    unittest.main()
