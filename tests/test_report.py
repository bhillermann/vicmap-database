"""Shape, operator-action, determinism, redaction and write tests for the
Phase 6 inventory report (RPT-01..RPT-03, D-100, D-104, D-107, D-108).

Every fixture is an ``InventoryResult`` built directly from the model, so
these tests do not depend on the scan orchestration.
"""

from __future__ import annotations

import json
import os
import tempfile
import unittest
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from vicmap_acquire import evidence, inventory, report
from vicmap_acquire.inventory import (
    InformationalReference,
    InventoryNote,
    InventoryResult,
    MessageNote,
    MessageRef,
    OperatorAction,
    OrderInventory,
    OrderStatus,
)

REFERENCE_TIME = datetime(2026, 11, 4, 0, 0, tzinfo=timezone.utc)
TRUSTED_SENDER = "noreply@datashare.maps.vic.gov.au"
HEX_CHARS = 16

TOP_LEVEL_KEYS = {
    "report",
    "schema_version",
    "mode",
    "scan_reference_time",
    "expiry_margin_seconds",
    "link_retention_days",
    "messages_scanned",
    "totals",
    "orders",
    "operator_actions",
    "informational",
    "collisions",
}
ORDER_ROW_KEYS = {
    "order_id",
    "status",
    "selected_message",
    "link_expires_at",
    "fallback_used",
    "anomalies",
    "notes",
    "message_counts",
    "evidence_message",
    "layers",
    "target_tables",
    "load_status",
    "last_published_delivery",
}


def _ref(suffix: str, received: datetime, sender: str = TRUSTED_SENDER) -> MessageRef:
    return MessageRef(
        graph_message_id=f"graph-id-{suffix}",
        received_datetime_utc=received,
        sender=sender,
    )


def _fp(message: MessageRef) -> str:
    return evidence.fingerprint(message.graph_message_id, HEX_CHARS)


def _ts(value: datetime) -> str:
    return evidence._require_utc_timestamp(value)


def _order(
    order_id: str,
    status: OrderStatus,
    *,
    selected: MessageRef | None,
    link_expires_at: datetime | None,
    evidence_message: MessageRef,
    anomalies: tuple[MessageNote, ...] = (),
    notes: tuple[MessageNote, ...] = (),
    counts: tuple[int, int, int] = (1, 1, 0),
    fallback_used: bool = False,
) -> OrderInventory:
    return OrderInventory(
        order_id=order_id,
        status=status,
        selected_message=selected,
        link_expires_at=link_expires_at,
        fallback_used=fallback_used,
        anomalies=anomalies,
        notes=notes,
        ready_count=counts[0],
        confirmation_count=counts[1],
        order_issue_count=counts[2],
        evidence_message=evidence_message,
    )


class _Fixture:
    """Six orders and two informational references (retention 7 days)."""

    def __init__(self) -> None:
        r = REFERENCE_TIME
        self.down = _ref("AAA111", r - timedelta(days=2))
        self.expired = _ref("BBB222", r - timedelta(days=8))
        self.unparse = _ref("CCC333", r - timedelta(days=3))
        self.issue = _ref("DDD444", r - timedelta(days=1))
        self.issue_ready = _ref("DDD444-ready", r - timedelta(days=5))
        self.confirm_only = _ref("EEE555-confirm", r - timedelta(days=4))
        self.safelinks = _ref("FFF666-safelinks", r - timedelta(days=6))

        self.orders = (
            _order(
                "AAA111",
                OrderStatus.DOWNLOADABLE,
                selected=self.down,
                link_expires_at=self.down.received_datetime_utc + timedelta(days=7),
                evidence_message=self.down,
            ),
            _order(
                "BBB222",
                OrderStatus.EXPIRED,
                selected=self.expired,
                link_expires_at=self.expired.received_datetime_utc + timedelta(days=7),
                evidence_message=self.expired,
                counts=(2, 1, 0),
            ),
            _order(
                "CCC333",
                OrderStatus.EXPIRED,
                selected=self.unparse,
                link_expires_at=None,
                evidence_message=self.unparse,
                anomalies=(
                    MessageNote(InventoryNote.LINK_EXPIRY_UNPARSEABLE, self.unparse),
                ),
            ),
            _order(
                "DDD444",
                OrderStatus.ORDER_ISSUE,
                selected=self.issue,
                link_expires_at=None,
                evidence_message=self.issue_ready,
                notes=(MessageNote(InventoryNote.EARLIER_ORDER_ISSUE, self.issue_ready),),
                counts=(1, 1, 1),
            ),
            _order(
                "EEE555",
                OrderStatus.NO_READY_NOTIFICATION,
                selected=None,
                link_expires_at=None,
                evidence_message=self.confirm_only,
                counts=(0, 1, 0),
            ),
            _order(
                "FFF666",
                OrderStatus.NO_READY_NOTIFICATION,
                selected=None,
                link_expires_at=None,
                evidence_message=self.safelinks,
                anomalies=(
                    MessageNote(InventoryNote.CANDIDATE_AMBIGUOUS, self.safelinks),
                ),
                counts=(1, 1, 0),
            ),
        )
        self.info_trusted = _ref("INFO-1", r - timedelta(days=9))
        self.info_other = _ref("INFO-2", r - timedelta(days=10), "x@example.com")
        self.informational = (
            InformationalReference(
                "AAA111", InventoryNote.ORIGIN_UNAUTHENTICATED, self.info_trusted
            ),
            InformationalReference(
                "ZZZ999", InventoryNote.UNTRUSTED_SENDER, self.info_other
            ),
        )

    def result(
        self,
        *,
        orders: tuple[OrderInventory, ...] | None = None,
        informational: tuple[InformationalReference, ...] | None = None,
        link_retention: timedelta = timedelta(days=7),
        allowlisted_unrecognised_subject: int = 3,
    ) -> InventoryResult:
        return InventoryResult(
            reference_time=REFERENCE_TIME,
            expiry_margin=timedelta(seconds=3600),
            link_retention=link_retention,
            messages_scanned=42,
            orders=self.orders if orders is None else orders,
            informational=self.informational if informational is None else informational,
            allowlisted_unrecognised_subject=allowlisted_unrecognised_subject,
        )


def _assemble(result: InventoryResult) -> dict:
    return report.assemble_inventory_report(result, fingerprint_hex_chars=HEX_CHARS)


class ReportShapeTest(unittest.TestCase):
    def setUp(self) -> None:
        self.fx = _Fixture()
        self.doc = _assemble(self.fx.result())
        self.rows = {row["order_id"]: row for row in self.doc["orders"]}

    def test_top_level_and_row_key_sets_are_exact(self):
        self.assertEqual(TOP_LEVEL_KEYS, set(self.doc))
        for row in self.doc["orders"]:
            self.assertEqual(ORDER_ROW_KEYS, set(row))

    def test_header_values_state_the_assumptions(self):
        self.assertEqual("inventory", self.doc["report"])
        self.assertEqual(7, self.doc["link_retention_days"])
        self.assertEqual(3600, self.doc["expiry_margin_seconds"])
        self.assertEqual(42, self.doc["messages_scanned"])
        self.assertEqual(_ts(REFERENCE_TIME), self.doc["scan_reference_time"])

    def test_non_whole_day_retention_is_refused(self):
        with self.assertRaises(ValueError):
            _assemble(self.fx.result(link_retention=timedelta(hours=36)))

    def test_non_positive_or_non_timedelta_retention_is_refused(self):
        with self.assertRaises(ValueError):
            _assemble(self.fx.result(link_retention=timedelta(0)))
        with self.assertRaises(ValueError):
            _assemble(self.fx.result(link_retention=7))  # type: ignore[arg-type]

    def test_link_expires_at_estimate_unparseable_and_not_applicable(self):
        fx = self.fx
        self.assertEqual(
            _ts(fx.down.received_datetime_utc + timedelta(days=7)),
            self.rows["AAA111"]["link_expires_at"],
        )
        self.assertEqual(
            _ts(fx.expired.received_datetime_utc + timedelta(days=7)),
            self.rows["BBB222"]["link_expires_at"],
        )
        self.assertEqual("unparseable", self.rows["CCC333"]["link_expires_at"])
        for order_id in ("DDD444", "EEE555", "FFF666"):
            self.assertEqual("not_applicable", self.rows[order_id]["link_expires_at"])

    def test_downloadable_without_an_expiry_is_an_inconsistent_model(self):
        broken = _order(
            "AAA111",
            OrderStatus.DOWNLOADABLE,
            selected=self.fx.down,
            link_expires_at=None,
            evidence_message=self.fx.down,
        )
        with self.assertRaises(ValueError):
            _assemble(self.fx.result(orders=(broken,)))

    def test_safe_links_ready_message_stays_visible_as_an_anomaly(self):
        row = self.rows["FFF666"]
        self.assertEqual("no_ready_notification", row["status"])
        self.assertEqual("not_applicable", row["selected_message"])
        self.assertEqual(
            [
                {
                    "reason": "candidate_ambiguous",
                    "message_fingerprint": _fp(self.fx.safelinks),
                    "received_at": _ts(self.fx.safelinks.received_datetime_utc),
                }
            ],
            row["anomalies"],
        )
        actions = {
            (a["action"], a["order_id"]): a for a in self.doc["operator_actions"]
        }
        follow = actions[("follow_up_no_ready_notification", "FFF666")]
        review = actions[("review_ready_message_anomaly", "FFF666")]
        self.assertEqual(_fp(self.fx.safelinks), follow["evidence_message_fingerprint"])
        self.assertEqual(_fp(self.fx.safelinks), review["evidence_message_fingerprint"])

    def test_selected_message_row_carries_fingerprint_time_and_masked_sender(self):
        selected = self.rows["BBB222"]["selected_message"]
        self.assertEqual({"message_fingerprint", "received_at", "sender"}, set(selected))
        self.assertEqual(_fp(self.fx.expired), selected["message_fingerprint"])
        self.assertEqual(
            _ts(self.fx.expired.received_datetime_utc), selected["received_at"]
        )
        self.assertEqual(evidence.mask_sender(TRUSTED_SENDER), selected["sender"])

    def test_message_counts_come_from_the_order_counts(self):
        self.assertEqual(
            {"ready": 2, "confirmation": 1, "order_issue": 0},
            self.rows["BBB222"]["message_counts"],
        )
        self.assertEqual(
            {"ready": 1, "confirmation": 1, "order_issue": 1},
            self.rows["DDD444"]["message_counts"],
        )

    def test_evidence_message_and_notes_render_without_a_sender(self):
        row = self.rows["DDD444"]
        self.assertEqual(
            {
                "message_fingerprint": _fp(self.fx.issue_ready),
                "received_at": _ts(self.fx.issue_ready.received_datetime_utc),
            },
            row["evidence_message"],
        )
        self.assertEqual(
            [
                {
                    "note": "earlier_order_issue",
                    "message_fingerprint": _fp(self.fx.issue_ready),
                    "received_at": _ts(self.fx.issue_ready.received_datetime_utc),
                }
            ],
            row["notes"],
        )
        self.assertIs(False, row["fallback_used"])

    def test_later_phase_fields_and_collisions_are_not_yet_known(self):
        self.assertEqual("not_yet_known", self.doc["collisions"])
        for row in self.doc["orders"]:
            for key in ("layers", "target_tables", "load_status", "last_published_delivery"):
                self.assertEqual("not_yet_known", row[key])

    def test_totals_count_statuses_actions_and_informational(self):
        self.assertEqual(
            {
                "orders": 6,
                "downloadable": 1,
                "expired": 2,
                "no_ready_notification": 2,
                "order_issue": 1,
                "operator_actions": len(self.doc["operator_actions"]),
                "informational": 2,
                "allowlisted_unrecognised_subject": 3,
            },
            self.doc["totals"],
        )

    def test_empty_result_keeps_lists_and_zero_totals(self):
        doc = _assemble(
            self.fx.result(orders=(), informational=(), allowlisted_unrecognised_subject=0)
        )
        self.assertEqual([], doc["orders"])
        self.assertEqual([], doc["operator_actions"])
        self.assertEqual([], doc["informational"])
        self.assertEqual(
            {
                "orders": 0,
                "downloadable": 0,
                "expired": 0,
                "no_ready_notification": 0,
                "order_issue": 0,
                "operator_actions": 0,
                "informational": 0,
                "allowlisted_unrecognised_subject": 0,
            },
            doc["totals"],
        )
        self.assertEqual(TOP_LEVEL_KEYS, set(doc))

    def test_order_with_an_informational_reference_appears_once_in_each(self):
        order_ids = [row["order_id"] for row in self.doc["orders"]]
        self.assertEqual(1, order_ids.count("AAA111"))
        self.assertEqual(len(self.fx.orders), len(self.doc["orders"]))
        self.assertEqual(
            1, [row["order_id"] for row in self.doc["informational"]].count("AAA111")
        )

    def test_informational_rows_have_exact_keys_and_masked_sender(self):
        for row in self.doc["informational"]:
            self.assertEqual(
                {"order_id", "reason", "sender", "received_at", "message_fingerprint"},
                set(row),
            )
        by_order = {row["order_id"]: row for row in self.doc["informational"]}
        self.assertEqual(evidence.mask_sender("x@example.com"), by_order["ZZZ999"]["sender"])


class OperatorActionsTest(unittest.TestCase):
    def setUp(self) -> None:
        self.fx = _Fixture()
        self.doc = _assemble(self.fx.result())
        self.actions = self.doc["operator_actions"]

    def _pairs(self) -> list[tuple[str, str]]:
        return [(a["action"], a["order_id"]) for a in self.actions]

    def test_entries_match_required_actions_exactly(self):
        expected = {
            (action.value, order.order_id)
            for order in self.fx.orders
            for action, _ in inventory.required_actions(order)
        }
        self.assertEqual(expected, set(self._pairs()))

    def test_no_duplicates_and_sorted_by_action_then_order(self):
        pairs = self._pairs()
        self.assertEqual(len(pairs), len(set(pairs)))
        self.assertEqual(sorted(pairs), pairs)

    def test_every_expired_order_has_supply_zip_with_its_evidence(self):
        by_pair = {(a["action"], a["order_id"]): a for a in self.actions}
        for order_id, ref in (("BBB222", self.fx.expired), ("CCC333", self.fx.unparse)):
            entry = by_pair[("supply_zip", order_id)]
            self.assertEqual(_fp(ref), entry["evidence_message_fingerprint"])
            self.assertEqual(_ts(ref.received_datetime_utc), entry["evidence_received_at"])
            self.assertEqual(
                {"action", "order_id", "evidence_message_fingerprint", "evidence_received_at"},
                set(entry),
            )

    def test_unparseable_expiry_order_has_both_actions(self):
        pairs = set(self._pairs())
        self.assertIn(("supply_zip", "CCC333"), pairs)
        self.assertIn(("review_ready_message_anomaly", "CCC333"), pairs)

    def test_status_specific_actions(self):
        pairs = set(self._pairs())
        self.assertIn(("review_order_issue", "DDD444"), pairs)
        self.assertIn(("follow_up_no_ready_notification", "EEE555"), pairs)
        self.assertNotIn(("supply_zip", "AAA111"), pairs)
        self.assertEqual(0, sum(1 for a, o in pairs if o == "AAA111"))

    def test_action_vocabulary_is_closed(self):
        allowed = {action.value for action in OperatorAction}
        self.assertTrue({a for a, _ in self._pairs()} <= allowed)

    def test_total_matches_the_list(self):
        self.assertEqual(len(self.actions), self.doc["totals"]["operator_actions"])


class NewerUnauthenticatedMessageReportTest(unittest.TestCase):
    """Review iteration 2 WR-02: the row and the action list both carry it."""

    def setUp(self) -> None:
        r = REFERENCE_TIME
        self.selected = _ref("AAA111-older", r - timedelta(days=3))
        # An auth-failed message: its id and claimed sender must never leak.
        self.rejected = MessageRef(
            "CANARY-ID-" + uuid.uuid4().hex,
            r - timedelta(days=1),
            "canarylocalpart@datashare.maps.vic.gov.au",
        )
        self.order = _order(
            "AAA111",
            OrderStatus.DOWNLOADABLE,
            selected=self.selected,
            link_expires_at=self.selected.received_datetime_utc + timedelta(days=7),
            evidence_message=self.selected,
            notes=(
                MessageNote(InventoryNote.NEWER_UNAUTHENTICATED_MESSAGE, self.rejected),
            ),
        )
        self.result = _Fixture().result(
            orders=(self.order,),
            informational=(
                InformationalReference(
                    "AAA111", InventoryNote.ORIGIN_UNAUTHENTICATED, self.rejected
                ),
            ),
        )
        self.doc = _assemble(self.result)

    def test_the_row_notes_it_by_fingerprint_and_time_only(self):
        (row,) = self.doc["orders"]
        self.assertEqual("downloadable", row["status"])
        self.assertEqual(
            [
                {
                    "note": "newer_unauthenticated_message",
                    "message_fingerprint": _fp(self.rejected),
                    "received_at": _ts(self.rejected.received_datetime_utc),
                }
            ],
            row["notes"],
        )

    def test_an_operator_action_names_the_rejected_message(self):
        self.assertEqual(
            [
                {
                    "action": "review_newer_unauthenticated_message",
                    "order_id": "AAA111",
                    "evidence_message_fingerprint": _fp(self.rejected),
                    "evidence_received_at": _ts(self.rejected.received_datetime_utc),
                }
            ],
            self.doc["operator_actions"],
        )
        self.assertEqual(1, self.doc["totals"]["operator_actions"])

    def test_the_rejected_message_id_and_sender_never_reach_the_bytes(self):
        with tempfile.TemporaryDirectory() as root:
            data = report.write_inventory_report(
                Path(root) / "reports", self.doc, reference_time=REFERENCE_TIME
            ).read_bytes()
        self.assertNotIn(b"CANARY-ID-", data)
        self.assertNotIn(b"canarylocalpart", data)
        self.assertTrue(data.isascii())


class ClosedVocabularyTest(unittest.TestCase):
    """The report writes these enum values verbatim, so pin the exact sets."""

    def test_note_vocabulary(self):
        self.assertEqual(
            {
                "untrusted_sender",
                "origin_unauthenticated",
                "candidate_ambiguous",
                "order_id_mismatch",
                "link_expiry_unparseable",
                "earlier_order_issue",
                "link_not_allowlisted",
                "newer_unauthenticated_message",
            },
            {note.value for note in InventoryNote},
        )

    def test_operator_action_vocabulary(self):
        self.assertEqual(
            {
                "supply_zip",
                "review_ready_message_anomaly",
                "review_order_issue",
                "follow_up_no_ready_notification",
                "review_newer_unauthenticated_message",
            },
            {action.value for action in OperatorAction},
        )


class ReportDeterminismTest(unittest.TestCase):
    def _write(self, doc: dict) -> bytes:
        with tempfile.TemporaryDirectory() as root:
            path = report.write_inventory_report(
                Path(root) / "reports", doc, reference_time=REFERENCE_TIME
            )
            return path.read_bytes()

    def test_identical_results_write_identical_bytes(self):
        first = self._write(_assemble(_Fixture().result()))
        second = self._write(_assemble(_Fixture().result()))
        self.assertEqual(first, second)

    def test_input_order_does_not_change_the_bytes(self):
        fx = _Fixture()
        forward = self._write(_assemble(fx.result()))
        reverse = self._write(
            _assemble(
                fx.result(
                    orders=tuple(reversed(fx.orders)),
                    informational=tuple(reversed(fx.informational)),
                )
            )
        )
        self.assertEqual(forward, reverse)

    def test_orders_are_sorted_by_order_id(self):
        fx = _Fixture()
        doc = _assemble(fx.result(orders=tuple(reversed(fx.orders))))
        ids = [row["order_id"] for row in doc["orders"]]
        self.assertEqual(sorted(ids), ids)

    def test_informational_and_anomaly_ordering(self):
        r = REFERENCE_TIME
        early = _ref("A", r - timedelta(days=9))
        late = _ref("B", r - timedelta(days=1))
        info = (
            InformationalReference("QQQ111", InventoryNote.UNTRUSTED_SENDER, late),
            InformationalReference("PPP111", InventoryNote.ORIGIN_UNAUTHENTICATED, early),
        )
        order = _order(
            "AAA111",
            OrderStatus.NO_READY_NOTIFICATION,
            selected=None,
            link_expires_at=None,
            evidence_message=late,
            anomalies=(
                MessageNote(InventoryNote.CANDIDATE_AMBIGUOUS, late),
                MessageNote(InventoryNote.ORDER_ID_MISMATCH, early),
            ),
        )
        doc = _assemble(_Fixture().result(orders=(order,), informational=info))
        self.assertEqual(
            ["PPP111", "QQQ111"], [row["order_id"] for row in doc["informational"]]
        )
        received = [a["received_at"] for a in doc["orders"][0]["anomalies"]]
        self.assertEqual(sorted(received), received)


class ReportRedactionTest(unittest.TestCase):
    def _write_text(self, result: InventoryResult) -> bytes:
        with tempfile.TemporaryDirectory() as root:
            path = report.write_inventory_report(
                Path(root) / "reports", _assemble(result), reference_time=REFERENCE_TIME
            )
            return path.read_bytes()

    def test_canary_ids_and_local_parts_never_reach_the_bytes(self):
        canary_id = "CANARY-ID-" + uuid.uuid4().hex
        r = REFERENCE_TIME
        sender = "canarylocalpart@datashare.maps.vic.gov.au"
        ref = _ref(canary_id, r - timedelta(days=2), sender)
        other = MessageRef(
            "CANARY-ID-" + uuid.uuid4().hex, r - timedelta(days=3), sender
        )
        order = _order(
            "AAA111",
            OrderStatus.EXPIRED,
            selected=ref,
            link_expires_at=None,
            evidence_message=ref,
            anomalies=(MessageNote(InventoryNote.LINK_EXPIRY_UNPARSEABLE, ref),),
        )
        info = (
            InformationalReference("BBB222", InventoryNote.UNTRUSTED_SENDER, other),
        )
        data = self._write_text(_Fixture().result(orders=(order,), informational=info))
        self.assertNotIn(b"CANARY-ID-", data)
        self.assertNotIn(b"canarylocalpart", data)
        self.assertNotIn(b"http", data)
        self.assertTrue(data.isascii())

    def test_fixture_report_is_pure_ascii_without_urls_or_raw_ids(self):
        data = self._write_text(_Fixture().result())
        self.assertTrue(data.isascii())
        for forbidden in (b"graph-id-", b"http", b"Your DataShare", b"amazonaws"):
            self.assertNotIn(forbidden, data)

    def test_fingerprints_are_exact_length_lowercase_hex(self):
        doc = _assemble(_Fixture().result())
        texts = json.dumps(doc)
        found = 0
        for row in doc["informational"]:
            evidence._require_fingerprint(row["message_fingerprint"], HEX_CHARS)
            found += 1
        for action in doc["operator_actions"]:
            evidence._require_fingerprint(action["evidence_message_fingerprint"], HEX_CHARS)
            found += 1
        self.assertGreater(found, 0)
        self.assertNotIn("graph-id", texts)

    def test_sender_rendering(self):
        trusted = "noreply@datashare.maps.vic.gov.au"
        self.assertEqual(evidence.mask_sender(trusted), report._render_sender(f"  {trusted}  "))
        self.assertEqual(
            "x*@example.com", report._render_sender("x@Example.COM")
        )
        bad_domain_long_s = "noreply@datashare.maps.vic.gov.au".replace("s", "ſ", 1)
        for value in (
            bad_domain_long_s,
            "x@exаmple.com",
            "x@example.com‮",
            "",
            "   ",
            "no-at-sign",
            "a@b@c",
            "a b@example.com",
            "x@EXAMPLE.COM.",
            "x@localhost",
            "@example.com",
            None,
            b"x@example.com",
        ):
            with self.subTest(value=value):
                self.assertEqual("unrenderable_sender", report._render_sender(value))

    def test_unrenderable_sender_lands_in_the_report_as_the_literal(self):
        r = REFERENCE_TIME
        spoof = _ref("SPOOF", r - timedelta(days=2), "noreply@datashare.maps.vic.gov.aſ")
        info = (InformationalReference("AAA111", InventoryNote.UNTRUSTED_SENDER, spoof),)
        doc = _assemble(_Fixture().result(orders=(), informational=info))
        self.assertEqual("unrenderable_sender", doc["informational"][0]["sender"])

    def test_unsafe_order_id_aborts_assembly(self):
        fx = _Fixture()
        bad = _order(
            "AB-12",
            OrderStatus.DOWNLOADABLE,
            selected=fx.down,
            link_expires_at=fx.down.received_datetime_utc + timedelta(days=7),
            evidence_message=fx.down,
        )
        with self.assertRaises(ValueError):
            _assemble(fx.result(orders=(bad,)))
        info = (InformationalReference("AB 12", InventoryNote.UNTRUSTED_SENDER, fx.down),)
        with self.assertRaises(ValueError):
            _assemble(fx.result(orders=(), informational=info))

    def test_naive_timestamp_aborts_assembly(self):
        fx = _Fixture()
        naive = MessageRef("graph-id-NAIVE", datetime(2026, 11, 1), TRUSTED_SENDER)
        bad = _order(
            "AAA111",
            OrderStatus.NO_READY_NOTIFICATION,
            selected=None,
            link_expires_at=None,
            evidence_message=naive,
        )
        with self.assertRaises(ValueError):
            _assemble(fx.result(orders=(bad,)))

    def test_non_ascii_content_is_refused_at_write_time(self):
        with tempfile.TemporaryDirectory() as root:
            reports = Path(root) / "reports"
            with self.assertRaises(report.InventoryReportWriteFailed):
                report.write_inventory_report(
                    reports, {"x": "café"}, reference_time=REFERENCE_TIME
                )
            # Refused before any filesystem change.
            self.assertFalse(reports.exists())


class ReportWriteTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name) / "reports"
        self.doc = _assemble(_Fixture().result())
        self.later = REFERENCE_TIME + timedelta(hours=1)

    def _snapshot(self, directory: Path) -> dict[str, bytes]:
        return {
            str(path.relative_to(directory)): path.read_bytes()
            for path in sorted(directory.rglob("*"))
            if path.is_file()
        }

    def test_successful_write_creates_one_file_and_nothing_else(self):
        path = report.write_inventory_report(
            self.root, self.doc, reference_time=REFERENCE_TIME
        )
        self.assertEqual("inventory.json", path.name)
        self.assertEqual(
            report.report_directory_name(REFERENCE_TIME), path.parent.name
        )
        self.assertEqual(["inventory.json"], [p.name for p in path.parent.iterdir()])
        self.assertEqual(self.doc, json.loads(path.read_text("utf-8")))

    def test_report_root_that_is_a_regular_file_fails_closed(self):
        self.root.parent.mkdir(parents=True, exist_ok=True)
        self.root.write_text("not a directory")
        with self.assertRaises(report.InventoryReportWriteFailed):
            report.write_inventory_report(
                self.root, self.doc, reference_time=REFERENCE_TIME
            )
        self.assertEqual("not a directory", self.root.read_text())

    def test_failed_replace_leaves_no_temp_file_and_removes_the_new_directory(self):
        with mock.patch("vicmap_acquire.report.os.replace", side_effect=OSError("boom")):
            with self.assertRaises(report.InventoryReportWriteFailed) as caught:
                report.write_inventory_report(
                    self.root, self.doc, reference_time=REFERENCE_TIME
                )
        self.assertEqual("inventory_report_write_failed", str(caught.exception))
        self.assertEqual([], list(self.root.iterdir()))

    def test_existing_timestamp_directory_is_left_unmodified(self):
        directory = self.root / report.report_directory_name(REFERENCE_TIME)
        directory.mkdir(parents=True)
        sentinel = directory / "sentinel.txt"
        sentinel.write_text("keep me")
        with self.assertRaises(report.InventoryReportWriteFailed):
            report.write_inventory_report(
                self.root, self.doc, reference_time=REFERENCE_TIME
            )
        self.assertEqual("keep me", sentinel.read_text())
        self.assertEqual(["sentinel.txt"], [p.name for p in directory.iterdir()])

    def test_earlier_report_survives_later_success_and_later_failure(self):
        first = report.write_inventory_report(
            self.root, self.doc, reference_time=REFERENCE_TIME
        )
        before = self._snapshot(first.parent)
        report.write_inventory_report(self.root, self.doc, reference_time=self.later)
        self.assertEqual(before, self._snapshot(first.parent))
        with mock.patch("vicmap_acquire.report.os.replace", side_effect=OSError("boom")):
            with self.assertRaises(report.InventoryReportWriteFailed):
                report.write_inventory_report(
                    self.root,
                    self.doc,
                    reference_time=self.later + timedelta(hours=1),
                )
        self.assertEqual(before, self._snapshot(first.parent))
        self.assertEqual(2, len(list(self.root.iterdir())))

    def test_failed_temp_write_cleans_up(self):
        real = tempfile.NamedTemporaryFile

        def failing(*args, **kwargs):
            handle = real(*args, **kwargs)
            handle.write = mock.Mock(side_effect=OSError("disk full"))
            return handle

        with mock.patch("vicmap_acquire.report.tempfile.NamedTemporaryFile", failing):
            with self.assertRaises(report.InventoryReportWriteFailed):
                report.write_inventory_report(
                    self.root, self.doc, reference_time=REFERENCE_TIME
                )
        self.assertEqual([], list(self.root.iterdir()))

    def test_keyboard_interrupt_propagates_and_leaves_no_temp_file(self):
        real = tempfile.NamedTemporaryFile

        def interrupting(*args, **kwargs):
            handle = real(*args, **kwargs)
            handle.write = mock.Mock(side_effect=KeyboardInterrupt())
            return handle

        with mock.patch("vicmap_acquire.report.tempfile.NamedTemporaryFile", interrupting):
            with self.assertRaises(KeyboardInterrupt):
                report.write_inventory_report(
                    self.root, self.doc, reference_time=REFERENCE_TIME
                )
        leftovers = [p for p in self.root.rglob("*") if p.is_file()]
        self.assertEqual([], leftovers)

    def test_no_inventory_json_after_failure(self):
        with mock.patch("vicmap_acquire.report.os.replace", side_effect=OSError("boom")):
            with self.assertRaises(report.InventoryReportWriteFailed):
                report.write_inventory_report(
                    self.root, self.doc, reference_time=REFERENCE_TIME
                )
        self.assertEqual([], [p for p in self.root.rglob("inventory.json")])
        self.assertEqual([], [p for p in self.root.rglob(".inventory.*.json.tmp")])


if __name__ == "__main__":
    unittest.main()
