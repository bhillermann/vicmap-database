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
    MessageNote,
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
# D-112: Exchange emits both shapes on any date; both count.
TRUSTED_AUTH = "mx.microsoft.com 1; " + _BODY
LEGACY_AUTH = _BODY
# The legacy shape a live run saw on genuine mail at 2026-11-04 ~01:36Z, which
# the old D-111 cutoff rejected (IP is RFC 5737).
LIVE_LEGACY_AUTH = (
    "spf=pass (sender IP is 192.0.2.1) smtp.mailfrom=em418246.datashare.maps.vic.gov.au; "
    "dkim=pass (signature was verified) header.d=datashare.maps.vic.gov.au;"
    "dmarc=pass action=none header.from=datashare.maps.vic.gov.au;"
    "compauth=pass reason=100"
)
DKIM_FAIL_AUTH = TRUSTED_AUTH.replace("dkim=pass", "dkim=fail")
BESTGUESS_AUTH = TRUSTED_AUTH.replace("dmarc=pass", "dmarc=bestguesspass")
OTHER_AUTHSERV_AUTH = "evil.example.net 1; " + _BODY

REFERENCE_TIME = datetime(2026, 11, 4, 0, 0, tzinfo=timezone.utc)
# The shipped [download] policy, re-declared (WR-06).
ALLOWED_HOSTS = ("s3.ap-southeast-2.amazonaws.com",)
ALLOWED_URL_PREFIXES = (
    "https://s3.ap-southeast-2.amazonaws.com/cl-isd-prd-datashare-s3-delivery/",
)
MARGIN = timedelta(hours=1)
RETENTION = timedelta(days=7)
T0 = datetime(2026, 11, 2, 0, 0, tzinfo=timezone.utc)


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
        allowed_hosts=ALLOWED_HOSTS,
        allowed_url_prefixes=ALLOWED_URL_PREFIXES,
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
        # Review WR-05: counted, so template drift is visible in the report.
        self.assertEqual(3, result.allowlisted_unrecognised_subject)
        self.assertEqual(["AAA111", "BBB222", "CCC333"], [o.order_id for o in result.orders])
        self.assertEqual((), result.informational)
        self.assertEqual(sorted(["a-1", "b-1", "c-1"]), sorted(graph.fetched))

    def test_origin_failures_are_informational_and_change_no_classification(self):
        baseline, _ = scan(three_trusted_orders())
        failing = [
            ready("a-bad", "AAA111", at(500), auth=DKIM_FAIL_AUTH),
            ready("b-bad", "BBB222", at(501), auth=BESTGUESS_AUTH),
            ready("c-bad", "CCC333", at(502), auth=OTHER_AUTHSERV_AUTH),
            ready("n-bad", "NNN000", at(503), auth=DKIM_FAIL_AUTH),
        ]
        result, _ = scan(three_trusted_orders() + failing)
        # Review iteration 2 WR-02: each row carries a note naming the newer
        # failed message; nothing else about the row changes (D-95).
        self.assertEqual(
            tuple(
                dataclasses.replace(
                    order,
                    notes=(
                        MessageNote(
                            InventoryNote.NEWER_UNAUTHENTICATED_MESSAGE,
                            ref(bad_id, at(minute)),
                        ),
                    ),
                )
                for order, bad_id, minute in zip(
                    baseline.orders, ("a-bad", "b-bad", "c-bad"), (500, 501, 502)
                )
            ),
            result.orders,
        )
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
            sum(1 for _ in required_actions_all(baseline)) + 3,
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

    def test_a_legacy_header_counts_whatever_the_received_time(self):
        # D-112 (supersedes D-110/D-111): no date cutoff. The live 2026-11-04
        # pair -- trusted shape, then legacy shape four seconds later -- both
        # join their orders, as does legacy mail on the old cutoff instant.
        live = datetime(2026, 11, 4, 1, 36, 0, tzinfo=timezone.utc)
        result = run_inventory(
            FakeGraph(
                [
                    ready("old", "OLD111", datetime(2026, 10, 6, 23, 59, tzinfo=timezone.utc), auth=LEGACY_AUTH),
                    ready("mid", "MID222", datetime(2026, 10, 7, 0, 0, tzinfo=timezone.utc), auth=LEGACY_AUTH),
                    ready("trs", "TRS333", live, auth=TRUSTED_AUTH),
                    ready("lgc", "LGC444", live + timedelta(seconds=4), auth=LIVE_LEGACY_AUTH),
                ]
            ),
            policy(),
            reference_time=live + timedelta(minutes=10),
        )
        self.assertEqual(
            ["LGC444", "MID222", "OLD111", "TRS333"],
            sorted(o.order_id for o in result.orders),
        )
        self.assertEqual(
            ref("lgc", live + timedelta(seconds=4)),
            order_map(result)["LGC444"].selected_message,
        )
        self.assertEqual((), order_map(result)["LGC444"].notes)
        self.assertEqual((), result.informational)

    def test_a_newer_live_legacy_header_is_selected_not_flagged(self):
        # The WR-02 note must not fire for genuine legacy-shape mail any more.
        older = datetime(2026, 11, 3, 1, 0, tzinfo=timezone.utc)
        newer = datetime(2026, 11, 4, 1, 36, 4, tzinfo=timezone.utc)
        result = run_inventory(
            FakeGraph(
                [
                    ready("r-old", "AAA111", older, auth=TRUSTED_AUTH),
                    ready("r-new", "AAA111", newer, auth=LIVE_LEGACY_AUTH),
                ]
            ),
            policy(),
            reference_time=newer + timedelta(minutes=10),
        )
        order = order_map(result)["AAA111"]
        self.assertEqual(ref("r-new", newer), order.selected_message)
        self.assertEqual(2, order.ready_count)
        self.assertEqual((), order.notes)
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


class DownloadPolicyLinkTest(unittest.TestCase):
    """Review WR-06: downloadable only for a link download.py would accept."""

    def test_the_review_example_is_an_anomaly_not_downloadable(self):
        result, _ = scan(
            [ready("r-1", "AAA111", at(1), url="http://other.example/Order_AAA111.zip")]
        )
        (order,) = result.orders
        self.assertEqual(OrderStatus.NO_READY_NOTIFICATION, order.status)
        self.assertEqual(
            (MessageNote(InventoryNote.LINK_NOT_ALLOWLISTED, ref("r-1", at(1))),),
            order.anomalies,
        )

    def test_an_allowlisted_link_stays_downloadable_including_an_explicit_443(self):
        for url in (
            _unsigned_url("AAA111"),
            "https://s3.ap-southeast-2.amazonaws.com:443" + _S3_PATH,
            "HTTPS://S3.AP-SOUTHEAST-2.AMAZONAWS.COM" + _S3_PATH,
        ):
            with self.subTest(url=url):
                result, _ = scan([ready("r-1", "AAA111", at(1), url=url)])
                (order,) = result.orders
                self.assertEqual(OrderStatus.DOWNLOADABLE, order.status)
                self.assertEqual((), order.anomalies)

    def test_the_policy_comes_from_the_inventory_policy_not_a_constant(self):
        other_policy = dict(
            allowed_hosts=("downloads.example.net",),
            allowed_url_prefixes=("https://downloads.example.net/orders/",),
        )
        result, _ = scan([ready("r-1", "AAA111", at(1))], **other_policy)
        self.assertEqual(OrderStatus.NO_READY_NOTIFICATION, result.orders[0].status)
        result, _ = scan(
            [
                ready(
                    "r-1",
                    "AAA111",
                    at(1),
                    url="https://downloads.example.net/orders/x/Order_AAA111.zip",
                )
            ],
            **other_policy,
        )
        self.assertEqual(OrderStatus.DOWNLOADABLE, result.orders[0].status)

    def test_a_missing_or_invalid_download_policy_is_refused_before_the_scan(self):
        for overrides in (
            {"allowed_hosts": ()},
            {"allowed_url_prefixes": ()},
            {"allowed_hosts": ["s3.ap-southeast-2.amazonaws.com"]},
            {"allowed_url_prefixes": ("http://s3.ap-southeast-2.amazonaws.com/x/",)},
            {"allowed_url_prefixes": ("https://s3.ap-southeast-2.amazonaws.com/",)},
        ):
            with self.subTest(overrides=overrides):
                graph = FakeGraph(three_trusted_orders())
                with self.assertRaises(ValueError):
                    run_inventory(graph, policy(**overrides), reference_time=REFERENCE_TIME)
                self.assertEqual([], graph.calls)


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

    def test_an_empty_or_non_bytes_mime_body_aborts_the_run(self):
        # D-102 (review WR-04): never an origin_unauthenticated fallback.
        for body in (b"", None, "not-bytes", bytearray(b"x")):
            with self.subTest(body=body):
                inbox = [ready("a-old", "AAA111", at(1)), ready("a-new", "AAA111", at(2))]
                graph = FakeGraph(inbox)
                graph._mime["a-new"] = body
                with self.assertRaises(GraphScanFailed):
                    run_inventory(graph, policy(), reference_time=REFERENCE_TIME)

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


def downloadable_order(order_id, selected, **overrides) -> OrderInventory:
    values = dict(
        order_id=order_id,
        status=OrderStatus.DOWNLOADABLE,
        selected_message=selected,
        link_expires_at=selected.received_datetime_utc + RETENTION,
        fallback_used=False,
        anomalies=(),
        notes=(),
        ready_count=1,
        confirmation_count=0,
        order_issue_count=0,
        evidence_message=selected,
    )
    values.update(overrides)
    return OrderInventory(**values)


class PerOrderSelectionTest(unittest.TestCase):
    def test_each_order_selects_its_own_newest_ready_message(self):
        result, _ = scan(
            [
                ready("a-old", "AAA111", at(10)),
                ready("a-new", "AAA111", at(30)),
                ready("a-mid", "AAA111", at(20)),
                ready("b-new", "BBB222", at(500)),
                ready("c-1", "CCC333", at(5)),
            ]
        )
        orders = order_map(result)
        self.assertEqual("a-new", orders["AAA111"].selected_message.graph_message_id)
        self.assertEqual(3, orders["AAA111"].ready_count)
        # BBB222's message is newer than every AAA111 message; AAA111 still
        # selects its own newest, never a global maximum.
        self.assertEqual("b-new", orders["BBB222"].selected_message.graph_message_id)
        self.assertEqual("c-1", orders["CCC333"].selected_message.graph_message_id)

    def test_equal_received_time_is_broken_by_the_greater_message_id(self):
        for first, second in (("msg-a", "msg-b"), ("msg-b", "msg-a")):
            with self.subTest(order=(first, second)):
                result, _ = scan(
                    [ready(first, "AAA111", at(10)), ready(second, "AAA111", at(10))]
                )
                self.assertEqual(
                    "msg-b",
                    order_map(result)["AAA111"].selected_message.graph_message_id,
                )

    def test_scan_order_never_changes_the_result(self):
        inbox = [
            ready("a-1", "AAA111", at(10)),
            ready("a-2", "AAA111", at(10)),
            ready("a-3", "AAA111", at(40), url=_unsigned_url("AAA111", name_id="OTHER1")),
            ready("b-1", "BBB222", at(20)),
            ready("b-2", "BBB222", at(25), url=""),
            msg("b-3", ORDER_ISSUE.format(order_id="BBB222"), at(22)),
            msg("c-1", CONFIRMATION.format(order_id="CCC333"), at(30)),
            msg("c-2", CONFIRMATION.format(order_id="CCC333"), at(30)),
            ready("d-1", "DDD444", at(50)),
            ready("d-bad", "DDD444", at(60), auth=DKIM_FAIL_AUTH),
            msg("u-1", DEECA.format(first="AAA111", second="EEE555"), at(70), sender=UNTRUSTED_SENDER),
            msg("u-2", READY.format(order_id="FFF666"), at(71), sender=UNTRUSTED_SENDER),
        ]
        self.assertEqual(12, len(inbox))
        expected, _ = scan(inbox)
        self.assertEqual(4, len(expected.orders))
        rng = random.Random(20260930)
        for _ in range(10):
            shuffled = inbox[:]
            rng.shuffle(shuffled)
            result, _ = scan(shuffled)
            self.assertEqual(expected, result)

    def test_order_with_only_untrusted_or_failed_mail_has_no_row(self):
        result, _ = scan(
            [
                ready("x-1", "XXX111", at(1), auth=DKIM_FAIL_AUTH),
                ready("y-1", "YYY222", at(2), sender=UNTRUSTED_SENDER),
            ]
        )
        self.assertEqual((), result.orders)
        self.assertEqual(2, len(result.informational))


class ClassificationRulesTest(unittest.TestCase):
    def test_confirmation_only_order_is_no_ready_notification(self):
        result, _ = scan(
            [
                msg("c-1", CONFIRMATION.format(order_id="E5H4XZ"), at(10)),
                msg("c-2", CONFIRMATION.format(order_id="E5H4XZ"), at(20)),
            ]
        )
        newest = ref("c-2", at(20))
        expected = OrderInventory(
            order_id="E5H4XZ",
            status=OrderStatus.NO_READY_NOTIFICATION,
            selected_message=None,
            link_expires_at=None,
            fallback_used=False,
            anomalies=(),
            notes=(),
            ready_count=0,
            confirmation_count=2,
            order_issue_count=0,
            evidence_message=newest,
        )
        self.assertEqual((expected,), result.orders)
        self.assertEqual(
            ((OperatorAction.FOLLOW_UP_NO_READY_NOTIFICATION, newest),),
            required_actions(expected),
        )

    def test_confirmation_never_becomes_a_delivery_even_beside_a_ready_message(self):
        result, _ = scan(
            [
                ready("r-1", "AAA111", at(10)),
                msg("c-1", CONFIRMATION.format(order_id="AAA111"), at(50)),
            ]
        )
        order = order_map(result)["AAA111"]
        self.assertEqual("r-1", order.selected_message.graph_message_id)
        self.assertEqual(1, order.ready_count)
        self.assertEqual(1, order.confirmation_count)
        self.assertEqual(ref("c-1", at(50)), order.evidence_message)

    def test_hash_format_ready_subject_is_a_delivery(self):
        result, _ = scan([ready("h-1", "HASH01", at(10), subject=READY_HASH.format(order_id="HASH01"))])
        self.assertEqual(OrderStatus.DOWNLOADABLE, order_map(result)["HASH01"].status)

    def test_issue_newer_than_ready_wins(self):
        result, _ = scan(
            [
                ready("r-1", "AAA111", at(20)),
                msg("i-1", ORDER_ISSUE.format(order_id="AAA111"), at(30)),
            ]
        )
        issue = ref("i-1", at(30))
        expected = OrderInventory(
            order_id="AAA111",
            status=OrderStatus.ORDER_ISSUE,
            selected_message=issue,
            link_expires_at=None,
            fallback_used=False,
            anomalies=(),
            notes=(),
            ready_count=1,
            confirmation_count=0,
            order_issue_count=1,
            evidence_message=issue,
        )
        self.assertEqual((expected,), result.orders)
        self.assertEqual(((OperatorAction.REVIEW_ORDER_ISSUE, issue),), required_actions(expected))

    def test_ready_newer_than_issue_wins_and_notes_the_earlier_issue(self):
        result, _ = scan(
            [
                msg("i-1", ORDER_ISSUE.format(order_id="AAA111"), at(20)),
                ready("r-1", "AAA111", at(30)),
            ]
        )
        selected = ref("r-1", at(30))
        expected = downloadable_order(
            "AAA111",
            selected,
            notes=(MessageNote(InventoryNote.EARLIER_ORDER_ISSUE, ref("i-1", at(20))),),
            order_issue_count=1,
        )
        self.assertEqual((expected,), result.orders)
        self.assertEqual((), required_actions(expected))

    def test_malformed_newer_ready_cannot_beat_an_issue(self):
        result, _ = scan(
            [
                ready("r-ok", "AAA111", at(10)),
                msg("i-1", ORDER_ISSUE.format(order_id="AAA111"), at(20)),
                ready("r-bad", "AAA111", at(30), url=""),
            ]
        )
        issue = ref("i-1", at(20))
        bad = ref("r-bad", at(30))
        expected = OrderInventory(
            order_id="AAA111",
            status=OrderStatus.ORDER_ISSUE,
            selected_message=issue,
            link_expires_at=None,
            fallback_used=False,
            anomalies=(MessageNote(InventoryNote.CANDIDATE_AMBIGUOUS, bad),),
            notes=(),
            ready_count=2,
            confirmation_count=0,
            order_issue_count=1,
            evidence_message=bad,
        )
        self.assertEqual((expected,), result.orders)
        self.assertEqual(
            (
                (OperatorAction.REVIEW_ORDER_ISSUE, issue),
                (OperatorAction.REVIEW_READY_MESSAGE_ANOMALY, bad),
            ),
            required_actions(expected),
        )

    def test_equal_time_issue_and_ready_are_ordered_by_message_id(self):
        issue_wins, _ = scan(
            [
                ready("msg-a", "AAA111", at(10)),
                msg("msg-z", ORDER_ISSUE.format(order_id="AAA111"), at(10)),
            ]
        )
        self.assertEqual(OrderStatus.ORDER_ISSUE, order_map(issue_wins)["AAA111"].status)
        ready_wins, _ = scan(
            [
                ready("msg-z", "AAA111", at(10)),
                msg("msg-a", ORDER_ISSUE.format(order_id="AAA111"), at(10)),
            ]
        )
        self.assertEqual(OrderStatus.DOWNLOADABLE, order_map(ready_wins)["AAA111"].status)

    def test_mismatch_policy_true_selects_the_message_and_notes_the_mismatch(self):
        mismatched = ready(
            "r-1", "AAA111", at(10), url=_unsigned_url("AAA111", name_id="ZZZ999")
        )
        strict, _ = scan([mismatched])
        self.assertEqual(
            OrderStatus.NO_READY_NOTIFICATION, order_map(strict)["AAA111"].status
        )
        tolerant, _ = scan([mismatched], allow_order_id_mismatch=True)
        selected = ref("r-1", at(10))
        expected = downloadable_order(
            "AAA111",
            selected,
            notes=(MessageNote(InventoryNote.ORDER_ID_MISMATCH, selected),),
        )
        self.assertEqual((expected,), tolerant.orders)
        self.assertNotIn("ZZZ999", order_map(tolerant))

    def test_unreadable_signed_query_fails_closed_even_with_zero_margin(self):
        url = _unsigned_url("AAA111") + "?X-Amz-Date=20261103T000000Z"
        result, _ = scan([ready("r-1", "AAA111", at(10), url=url)], expiry_margin=timedelta(0))
        selected = ref("r-1", at(10))
        expected = OrderInventory(
            order_id="AAA111",
            status=OrderStatus.EXPIRED,
            selected_message=selected,
            link_expires_at=None,
            fallback_used=False,
            anomalies=(MessageNote(InventoryNote.LINK_EXPIRY_UNPARSEABLE, selected),),
            notes=(),
            ready_count=1,
            confirmation_count=0,
            order_issue_count=0,
            evidence_message=selected,
        )
        self.assertEqual((expected,), result.orders)
        self.assertEqual(
            (
                (OperatorAction.REVIEW_READY_MESSAGE_ANOMALY, selected),
                (OperatorAction.SUPPLY_ZIP, selected),
            ),
            required_actions(expected),
        )

    def test_retention_boundary_is_exact(self):
        on_boundary = REFERENCE_TIME + MARGIN - RETENTION
        result, _ = scan([ready("r-1", "AAA111", on_boundary)])
        order = order_map(result)["AAA111"]
        self.assertEqual(OrderStatus.DOWNLOADABLE, order.status)
        self.assertEqual(on_boundary + RETENTION, order.link_expires_at)

        late, _ = scan([ready("r-1", "AAA111", on_boundary - timedelta(seconds=1))])
        self.assertEqual(OrderStatus.EXPIRED, order_map(late)["AAA111"].status)
        self.assertEqual(
            ((OperatorAction.SUPPLY_ZIP, ref("r-1", on_boundary - timedelta(seconds=1))),),
            required_actions(order_map(late)["AAA111"]),
        )

    def test_signed_expiry_tightens_but_never_extends(self):
        received = REFERENCE_TIME - timedelta(hours=1)
        short = _sigv4_url("AAA111", received, 600)
        result, _ = scan([ready("r-1", "AAA111", received, url=short)])
        order = order_map(result)["AAA111"]
        self.assertEqual(OrderStatus.EXPIRED, order.status)
        self.assertEqual(received + timedelta(seconds=600), order.link_expires_at)

        # Signed an hour after receipt for the longest SigV4 window (7 days):
        # the signed expiry is later than the estimate, and must not extend it.
        long_signed = _sigv4_url("AAA111", received + timedelta(hours=1), 7 * 24 * 3600)
        result, _ = scan([ready("r-1", "AAA111", received, url=long_signed)])
        order = order_map(result)["AAA111"]
        self.assertEqual(received + RETENTION, order.link_expires_at)
        self.assertEqual(OrderStatus.DOWNLOADABLE, order.status)

    def test_counts_reflect_trusted_messages_only(self):
        result, _ = scan(
            [
                ready("r-1", "AAA111", at(10)),
                ready("r-bad", "AAA111", at(20), auth=DKIM_FAIL_AUTH),
                msg("i-bad", ORDER_ISSUE.format(order_id="AAA111"), at(30), auth=DKIM_FAIL_AUTH),
                msg("c-bad", CONFIRMATION.format(order_id="AAA111"), at(40), auth=OTHER_AUTHSERV_AUTH),
            ]
        )
        selected = ref("r-1", at(10))
        # The failed ready and issue messages are noted, never counted; a
        # failed confirmation cannot change a classification and is not noted.
        self.assertEqual(
            (
                downloadable_order(
                    "AAA111",
                    selected,
                    notes=(
                        MessageNote(
                            InventoryNote.NEWER_UNAUTHENTICATED_MESSAGE, ref("r-bad", at(20))
                        ),
                        MessageNote(
                            InventoryNote.NEWER_UNAUTHENTICATED_MESSAGE, ref("i-bad", at(30))
                        ),
                    ),
                ),
            ),
            result.orders,
        )
        self.assertEqual(3, len(result.informational))

    def test_origin_failure_on_the_newest_message_falls_to_the_next_trusted_one(self):
        result, _ = scan(
            [
                ready("r-old", "AAA111", at(10)),
                ready("r-new", "AAA111", at(20), auth=OTHER_AUTHSERV_AUTH),
            ]
        )
        self.assertEqual("r-old", order_map(result)["AAA111"].selected_message.graph_message_id)
        # The auth-failed message is not a trusted ready message, so it is not
        # a D-97 fallback, but the row says a newer message was rejected.
        self.assertFalse(order_map(result)["AAA111"].fallback_used)
        self.assertEqual(
            (MessageNote(InventoryNote.NEWER_UNAUTHENTICATED_MESSAGE, ref("r-new", at(20))),),
            order_map(result)["AAA111"].notes,
        )
        self.assertEqual(
            [(InventoryNote.ORIGIN_UNAUTHENTICATED, "r-new")],
            [(row.note, row.message.graph_message_id) for row in result.informational],
        )


class NewerUnauthenticatedMessageTest(unittest.TestCase):
    """Review iteration 2 WR-02: a rejected newer message is never silent.

    D-112 removed the date cutoff, so a legacy-shape header no longer makes
    mail unauthenticated. The rejected messages below are genuinely
    unauthenticated instead: ``dmarc=bestguesspass``, an untrusted
    authserv-id (R1) or a failing dkim result.
    """

    # Two deliveries 4.5 hours apart, both inside the 7-day test retention
    # of the reference time.
    REFERENCE = datetime(2026, 10, 9, 0, 0, tzinfo=timezone.utc)
    OLDER = datetime(2026, 10, 6, 22, 30, tzinfo=timezone.utc)
    NEWER = datetime(2026, 10, 7, 3, 0, tzinfo=timezone.utc)

    def _scan(self, messages):
        return run_inventory(FakeGraph(messages), policy(), reference_time=self.REFERENCE)

    def test_an_unauthenticated_newer_ready_flags_an_in_window_fallback(self):
        for rejected_auth in (BESTGUESS_AUTH, OTHER_AUTHSERV_AUTH):
            with self.subTest(rejected_auth=rejected_auth):
                result = self._scan(
                    [
                        ready("r-old", "AAA111", self.OLDER, auth=LEGACY_AUTH),
                        ready("r-new", "AAA111", self.NEWER, auth=rejected_auth),
                    ]
                )
                order = order_map(result)["AAA111"]
                older, newer = ref("r-old", self.OLDER), ref("r-new", self.NEWER)
                # The classification is unchanged: the older delivery is in-window.
                self.assertEqual(OrderStatus.DOWNLOADABLE, order.status)
                self.assertEqual(older, order.selected_message)
                self.assertEqual(1, order.ready_count)
                self.assertEqual(older, order.evidence_message)
                # The row and the operator actions both say a newer one was rejected.
                self.assertEqual(
                    (MessageNote(InventoryNote.NEWER_UNAUTHENTICATED_MESSAGE, newer),),
                    order.notes,
                )
                self.assertEqual(
                    ((OperatorAction.REVIEW_NEWER_UNAUTHENTICATED_MESSAGE, newer),),
                    required_actions(order),
                )
                self.assertEqual(
                    [("AAA111", InventoryNote.ORIGIN_UNAUTHENTICATED, newer)],
                    [(row.order_id, row.note, row.message) for row in result.informational],
                )

    def test_an_older_rejected_message_adds_no_note(self):
        result = self._scan(
            [
                ready("r-bad", "AAA111", self.OLDER, auth=DKIM_FAIL_AUTH),
                ready("r-ok", "AAA111", self.NEWER),
            ]
        )
        order = order_map(result)["AAA111"]
        self.assertEqual((), order.notes)
        self.assertEqual((), required_actions(order))

    def test_the_action_names_the_newest_rejected_message(self):
        later = self.NEWER + timedelta(hours=2)
        result = self._scan(
            [
                ready("r-old", "AAA111", self.OLDER, auth=LEGACY_AUTH),
                ready("r-bad-1", "AAA111", self.NEWER, auth=DKIM_FAIL_AUTH),
                ready("r-bad-2", "AAA111", later, auth=OTHER_AUTHSERV_AUTH),
            ]
        )
        order = order_map(result)["AAA111"]
        self.assertEqual(
            (
                MessageNote(InventoryNote.NEWER_UNAUTHENTICATED_MESSAGE, ref("r-bad-1", self.NEWER)),
                MessageNote(InventoryNote.NEWER_UNAUTHENTICATED_MESSAGE, ref("r-bad-2", later)),
            ),
            order.notes,
        )
        self.assertEqual(
            ((OperatorAction.REVIEW_NEWER_UNAUTHENTICATED_MESSAGE, ref("r-bad-2", later)),),
            required_actions(order),
        )

    def test_a_rejected_newer_order_issue_is_flagged_but_a_confirmation_is_not(self):
        result = self._scan(
            [
                ready("r-old", "AAA111", self.OLDER, auth=LEGACY_AUTH),
                msg("i-bad", ORDER_ISSUE.format(order_id="AAA111"), self.NEWER, auth=BESTGUESS_AUTH),
                ready("b-old", "BBB222", self.OLDER, auth=LEGACY_AUTH),
                msg("c-bad", CONFIRMATION.format(order_id="BBB222"), self.NEWER, auth=BESTGUESS_AUTH),
            ]
        )
        orders = order_map(result)
        self.assertEqual(OrderStatus.DOWNLOADABLE, orders["AAA111"].status)
        self.assertEqual(
            (MessageNote(InventoryNote.NEWER_UNAUTHENTICATED_MESSAGE, ref("i-bad", self.NEWER)),),
            orders["AAA111"].notes,
        )
        self.assertEqual((), orders["BBB222"].notes)
        self.assertEqual((), required_actions(orders["BBB222"]))

    def test_a_rejected_ready_message_is_flagged_on_a_row_with_nothing_selected(self):
        result = self._scan(
            [
                msg("c-1", CONFIRMATION.format(order_id="AAA111"), self.OLDER, auth=LEGACY_AUTH),
                ready("r-bad", "AAA111", self.NEWER, auth=OTHER_AUTHSERV_AUTH),
            ]
        )
        order = order_map(result)["AAA111"]
        newer = ref("r-bad", self.NEWER)
        self.assertEqual(OrderStatus.NO_READY_NOTIFICATION, order.status)
        self.assertEqual(
            (MessageNote(InventoryNote.NEWER_UNAUTHENTICATED_MESSAGE, newer),), order.notes
        )
        self.assertIn(
            (OperatorAction.REVIEW_NEWER_UNAUTHENTICATED_MESSAGE, newer),
            required_actions(order),
        )

    def test_an_order_with_only_rejected_mail_still_has_no_row(self):
        result = self._scan([ready("r-bad", "AAA111", self.NEWER, auth=BESTGUESS_AUTH)])
        self.assertEqual((), result.orders)
        self.assertEqual(1, len(result.informational))


_S3_PATH = "/cl-isd-prd-datashare-s3-delivery/test/Order_AAA111.zip"
_OFF_POLICY_LINKS = {
    "http_scheme": "http://s3.ap-southeast-2.amazonaws.com" + _S3_PATH,
    "other_host": "https://other.example" + _S3_PATH,
    "outside_prefix": "https://s3.ap-southeast-2.amazonaws.com/other-bucket/Order_AAA111.zip",
    "non_443_port": "https://s3.ap-southeast-2.amazonaws.com:8443" + _S3_PATH,
    "userinfo": "https://user@s3.ap-southeast-2.amazonaws.com" + _S3_PATH,
    "lookalike_host": "https://s3.ap-southeast-2.amazonaws.com.evil.example" + _S3_PATH,
}
_DEFECTS = (
    "zero_links",
    "two_links",
    "unparseable_body",
    "order_id_mismatch",
    "safe_links",
) + tuple(_OFF_POLICY_LINKS)


class ReadyAnomalyFallbackTest(unittest.TestCase):
    OLD = at(10)
    NEW = at(20)

    def _defective(self, kind: str):
        if kind == "zero_links":
            return ready("r-new", "AAA111", self.NEW, url=""), InventoryNote.CANDIDATE_AMBIGUOUS
        if kind == "two_links":
            body = _ready_body(_unsigned_url("AAA111")) + _ready_body(
                _unsigned_url("AAA111").replace("/test/", "/other/")
            )
            return (
                msg("r-new", READY.format(order_id="AAA111"), self.NEW, body=body),
                InventoryNote.CANDIDATE_AMBIGUOUS,
            )
        if kind == "unparseable_body":
            return (
                msg(
                    "r-new",
                    READY.format(order_id="AAA111"),
                    self.NEW,
                    body=_ready_body(_unsigned_url("AAA111")),
                    charset="no-such-charset",
                ),
                InventoryNote.CANDIDATE_AMBIGUOUS,
            )
        if kind == "order_id_mismatch":
            return (
                ready(
                    "r-new",
                    "AAA111",
                    self.NEW,
                    url=_unsigned_url("AAA111", name_id="ZZZ999"),
                ),
                InventoryNote.ORDER_ID_MISMATCH,
            )
        if kind == "safe_links":
            return (
                ready(
                    "r-new",
                    "AAA111",
                    self.NEW,
                    url=_safelinks_url(_unsigned_url("AAA111")),
                ),
                InventoryNote.CANDIDATE_AMBIGUOUS,
            )
        if kind in _OFF_POLICY_LINKS:
            # Review WR-06: a link the [download] policy would refuse.
            return (
                ready("r-new", "AAA111", self.NEW, url=_OFF_POLICY_LINKS[kind]),
                InventoryNote.LINK_NOT_ALLOWLISTED,
            )
        raise AssertionError(kind)

    def test_each_defect_in_the_newest_message_falls_back_visibly(self):
        for kind in _DEFECTS:
            with self.subTest(defect=kind):
                defective, note = self._defective(kind)
                result, _ = scan([ready("r-old", "AAA111", self.OLD), defective])
                older = ref("r-old", self.OLD)
                newer = ref("r-new", self.NEW)
                expected = downloadable_order(
                    "AAA111",
                    older,
                    fallback_used=True,
                    anomalies=(MessageNote(note, newer),),
                    ready_count=2,
                    evidence_message=newer,
                )
                self.assertEqual((expected,), result.orders)
                self.assertEqual(
                    ((OperatorAction.REVIEW_READY_MESSAGE_ANOMALY, newer),),
                    required_actions(expected),
                )

    def test_every_ready_message_unusable_is_no_ready_notification_with_a_review_action(self):
        for kind in _DEFECTS:
            with self.subTest(defect=kind):
                defective, note = self._defective(kind)
                result, _ = scan([defective])
                newer = ref("r-new", self.NEW)
                expected = OrderInventory(
                    order_id="AAA111",
                    status=OrderStatus.NO_READY_NOTIFICATION,
                    selected_message=None,
                    link_expires_at=None,
                    fallback_used=False,
                    anomalies=(MessageNote(note, newer),),
                    notes=(),
                    ready_count=1,
                    confirmation_count=0,
                    order_issue_count=0,
                    evidence_message=newer,
                )
                self.assertEqual((expected,), result.orders)
                self.assertEqual(
                    (
                        (OperatorAction.FOLLOW_UP_NO_READY_NOTIFICATION, newer),
                        (OperatorAction.REVIEW_READY_MESSAGE_ANOMALY, newer),
                    ),
                    required_actions(expected),
                )

    def test_safe_links_wrapper_is_never_unwrapped_even_when_it_wraps_the_right_file(self):
        wrapped = _safelinks_url(_unsigned_url("AAA111"))
        self.assertIn("aus01.safelinks.protection.outlook.com", wrapped)
        result, _ = scan([ready("r-1", "AAA111", self.OLD, url=wrapped)])
        order = order_map(result)["AAA111"]
        self.assertEqual(OrderStatus.NO_READY_NOTIFICATION, order.status)
        self.assertIsNone(order.selected_message)
        self.assertEqual(
            (InventoryNote.CANDIDATE_AMBIGUOUS,), tuple(n.note for n in order.anomalies)
        )

    def test_unusable_older_message_does_not_set_fallback_used(self):
        older_bad = ready("r-bad", "AAA111", self.OLD, url="")
        newer_ok = ready("r-ok", "AAA111", self.NEW)
        result, _ = scan([older_bad, newer_ok])
        order = order_map(result)["AAA111"]
        self.assertFalse(order.fallback_used)
        self.assertEqual("r-ok", order.selected_message.graph_message_id)
        self.assertEqual(
            (MessageNote(InventoryNote.CANDIDATE_AMBIGUOUS, ref("r-bad", self.OLD)),),
            order.anomalies,
        )

    def test_fallback_to_an_expired_older_message_reports_expired_with_visible_fallback(self):
        long_ago = REFERENCE_TIME - timedelta(days=30)
        result, _ = scan(
            [
                ready("r-old", "AAA111", long_ago),
                ready("r-new", "AAA111", long_ago + timedelta(hours=1), url=""),
            ]
        )
        order = order_map(result)["AAA111"]
        self.assertEqual(OrderStatus.EXPIRED, order.status)
        self.assertTrue(order.fallback_used)
        self.assertEqual(1, len(order.anomalies))


if __name__ == "__main__":
    unittest.main()
