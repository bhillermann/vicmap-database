"""Tests for the complete batch report, batch.json (RPT-01b, RPT-02b, D-168, D-169).

Every fixture is an ``InventoryResult`` and ``BatchOrderEntry`` values built
directly from the model, so these tests do not depend on the batch
orchestration. Expected JSON values are literals. The operator-action filter
is also checked against an independent oracle written from the CONTEXT and
RESEARCH text (Pitfall 8), which imports nothing from ``report``.
"""

from __future__ import annotations

import itertools
import json
import shutil
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from vicmap_acquire import evidence, report
from vicmap_acquire.inventory import (
    InformationalReference,
    InventoryNote,
    InventoryResult,
    MessageNote,
    MessageRef,
    OrderInventory,
    OrderStatus,
)
from vicmap_acquire.report import (
    BatchOrderEntry,
    CollisionEntry,
    DropFolderSummary,
    LastPublishedEntry,
    LeftoverEntry,
)

REFERENCE_TIME = datetime(2026, 11, 23, 0, 0, tzinfo=timezone.utc)
TRUSTED_SENDER = "noreply@datashare.maps.vic.gov.au"
HEX = 16
RUN_ID = "20261123T000000000000Z"
SHA = "ab" * 32
NOT_APPLICABLE = "not_applicable"

# Canary values: none of these may ever appear in batch.json.
CANARY_GRAPH_PREFIX = "AAMkADcanary"
CANARY_HOST = "canary-host.example.internal"
CANARY_PATH = "/home/operator/vicmap-database/runs"
CANARY_TEMP = ".batch.canary.json.tmp"
CANARY_URL = f"https://{CANARY_HOST}/Order_EXP001.zip"

ALL_LOAD_STATUSES = (
    "published",
    "recognised",
    "skipped_published",
    "failed",
    "skipped_disk_space",
    "waiting_for_zip",
    "held_for_review",
    "not_processed",
    "not_selected",
    "not_run",
)

TOP_LEVEL_KEYS = {
    "report",
    "schema_version",
    "mode",
    "run_id",
    "scan_reference_time",
    "expiry_margin_seconds",
    "link_retention_days",
    "messages_scanned",
    "totals",
    "orders",
    "operator_actions",
    "informational",
    "collisions",
    "drop_folder",
    "leftovers",
    "database_free_space",
}


def _ref(name: str, days_ago: float, *, graph_prefix: str = "graph-id-") -> MessageRef:
    return MessageRef(
        graph_message_id=f"{graph_prefix}{name}",
        received_datetime_utc=REFERENCE_TIME - timedelta(days=days_ago),
        sender=TRUSTED_SENDER,
    )


def _fp(message: MessageRef) -> str:
    return evidence.fingerprint(message.graph_message_id, HEX)


def _ts(message: MessageRef) -> str:
    return evidence._require_utc_timestamp(message.received_datetime_utc)


class _Scan:
    """Five orders: one with no action, an expired order (supply_zip), an
    order with two newer unauthenticated messages (review), an order issue,
    and an expired order with an anomaly (supply_zip and anomaly review)."""

    def __init__(self, graph_prefix: str = "graph-id-") -> None:
        g = graph_prefix
        self.down = _ref("AAA111", 2, graph_prefix=g)
        self.expired = _ref("EXP001", 20, graph_prefix=g)
        self.review = _ref("REV001", 3, graph_prefix=g)
        self.flag_old = _ref("REV001-flag-old", 2, graph_prefix=g)
        self.flag_new = _ref("REV001-flag-new", 1, graph_prefix=g)
        self.other_note = _ref("REV001-other", 1.5, graph_prefix=g)
        self.issue = _ref("ISS001", 4, graph_prefix=g)
        self.anomalous = _ref("ANO001", 25, graph_prefix=g)
        self.info = _ref("INFO", 5, graph_prefix=g)
        self.orders = (
            self._order("REV001", OrderStatus.DOWNLOADABLE, self.review,
                        notes=(
                            MessageNote(InventoryNote.NEWER_UNAUTHENTICATED_MESSAGE, self.flag_old),
                            MessageNote(InventoryNote.NEWER_UNAUTHENTICATED_MESSAGE, self.flag_new),
                            # Not a flagged note: it needs no acknowledgement.
                            MessageNote(InventoryNote.EARLIER_ORDER_ISSUE, self.other_note),
                        )),
            self._order("EXP001", OrderStatus.EXPIRED, self.expired),
            self._order("AAA111", OrderStatus.DOWNLOADABLE, self.down),
            self._order("ISS001", OrderStatus.ORDER_ISSUE, self.issue, expires=False),
            self._order("ANO001", OrderStatus.EXPIRED, self.anomalous,
                        anomalies=(MessageNote(InventoryNote.CANDIDATE_AMBIGUOUS, self.anomalous),)),
        )

    @staticmethod
    def _order(order_id, status, message, *, notes=(), anomalies=(), expires=True):
        return OrderInventory(
            order_id=order_id,
            status=status,
            selected_message=message,
            link_expires_at=(
                message.received_datetime_utc + timedelta(days=15) if expires else None
            ),
            fallback_used=False,
            anomalies=anomalies,
            notes=notes,
            ready_count=1,
            confirmation_count=1,
            order_issue_count=1 if status == OrderStatus.ORDER_ISSUE else 0,
            evidence_message=message,
        )

    def result(self, orders=None) -> InventoryResult:
        return InventoryResult(
            reference_time=REFERENCE_TIME,
            expiry_margin=timedelta(seconds=3600),
            link_retention=timedelta(days=15),
            messages_scanned=9,
            orders=self.orders if orders is None else orders,
            informational=(
                InformationalReference("AAA111", InventoryNote.ORIGIN_UNAUTHENTICATED, self.info),
            ),
            allowlisted_unrecognised_subject=0,
        )


_PLANNED = {
    "AAA111": "download",
    "EXP001": "use_supplied_zip",
    "REV001": "hold_for_review",
    "ISS001": "not_processed",
    "ANO001": "hold_for_review",
}


def _entries(**overrides) -> dict[str, BatchOrderEntry]:
    """Default entries for _Scan's five orders; ``overrides`` maps an order
    ID to a dict of field overrides."""

    defaults = {
        "AAA111": dict(load_status="published", target_tables=("t_aaa",)),
        "EXP001": dict(load_status="waiting_for_zip", reason="awaiting_operator_zip"),
        "REV001": dict(load_status="held_for_review",
                       reason="needs_review_newer_unauthenticated"),
        "ISS001": dict(load_status="not_processed", reason="order_issue"),
        "ANO001": dict(load_status="held_for_review", reason="needs_review_anomaly"),
    }
    entries = {}
    for order_id, fields in defaults.items():
        fields = {**fields, **overrides.get(order_id, {})}
        entries[order_id] = BatchOrderEntry(
            order_id=order_id, planned_action=_PLANNED[order_id], **fields
        )
    return entries


def _assemble(scan=None, *, mode="batch", entries=None, result=None, **sections):
    scan = scan or _Scan()
    return report.assemble_batch_report(
        result or scan.result(),
        mode=mode,
        run_id=RUN_ID,
        entries=_entries() if entries is None else entries,
        fingerprint_hex_chars=HEX,
        **sections,
    )


def _actions(built) -> list[tuple[str, str]]:
    return [(row["action"], row["order_id"]) for row in built["operator_actions"]]


class BatchReportFieldTest(unittest.TestCase):
    def setUp(self):
        self.scan = _Scan()

    def test_top_level_keys_and_the_default_is_the_off_object(self):
        # D-263 supersedes D-169: the default is the off object, never the
        # bare scalar, and the batch report is schema version 2.
        built = _assemble(self.scan)
        self.assertEqual(TOP_LEVEL_KEYS, set(built))
        self.assertEqual({"mode": "off", "kind": "not_checked"}, built["database_free_space"])
        self.assertEqual(2, built["schema_version"])
        self.assertEqual(2, report.BATCH_REPORT_SCHEMA_VERSION)
        self.assertEqual("not_checked", report.DATABASE_FREE_SPACE_NOT_CHECKED)
        self.assertEqual("resolve_target_table_collision", report.COLLISION_ACTION)
        for row in built["orders"]:
            self.assertEqual("not_checked", row["database_space"], row["order_id"])

    def test_unsupplied_sections_stay_not_yet_known(self):
        built = _assemble(self.scan)
        for key in ("collisions", "drop_folder", "leftovers"):
            self.assertEqual("not_yet_known", built[key], key)
        self.assertEqual("not_yet_known", built["totals"]["collisions"])

    def test_collisions_render_sorted_with_owner_or_not_applicable(self):
        built = _assemble(
            self.scan,
            collisions=(
                CollisionEntry("t_zeta", "ISS001", None, "pub_target_unowned"),
                CollisionEntry("t_alpha", "REV001", "AAA111", "pub_target_owned_by_other_order"),
                CollisionEntry("t_alpha", "EXP001", "AAA111", "pub_target_owned_by_other_order"),
                CollisionEntry("t_mid", "ANO001", None, "pub_target_not_a_table"),
            ),
        )
        self.assertEqual(
            [
                {"target_table": "t_alpha", "order_id": "EXP001",
                 "owner_order_id": "AAA111", "reason": "pub_target_owned_by_other_order"},
                {"target_table": "t_alpha", "order_id": "REV001",
                 "owner_order_id": "AAA111", "reason": "pub_target_owned_by_other_order"},
                {"target_table": "t_mid", "order_id": "ANO001",
                 "owner_order_id": "not_applicable", "reason": "pub_target_not_a_table"},
                {"target_table": "t_zeta", "order_id": "ISS001",
                 "owner_order_id": "not_applicable", "reason": "pub_target_unowned"},
            ],
            built["collisions"],
        )
        self.assertEqual(4, built["totals"]["collisions"])

    def test_operator_actions_drop_stale_advice_and_append_collisions(self):
        s = self.scan
        built = _assemble(
            s,
            entries=_entries(
                # The expired order's zip was accepted and published.
                EXP001=dict(load_status="published", reason=None),
                # Both flagged messages acknowledged: the hold cleared.
                REV001=dict(load_status="published", reason=None,
                            review_ack=(_fp(s.flag_new), _fp(s.flag_old))),
            ),
            collisions=(
                CollisionEntry("t_one", "ANO001", "AAA111", "pub_target_owned_by_other_order"),
            ),
        )
        self.assertEqual(
            [
                {"action": "review_order_issue", "order_id": "ISS001",
                 "evidence_message_fingerprint": _fp(s.issue),
                 "evidence_received_at": _ts(s.issue)},
                {"action": "review_ready_message_anomaly", "order_id": "ANO001",
                 "evidence_message_fingerprint": _fp(s.anomalous),
                 "evidence_received_at": _ts(s.anomalous)},
                {"action": "supply_zip", "order_id": "ANO001",
                 "evidence_message_fingerprint": _fp(s.anomalous),
                 "evidence_received_at": _ts(s.anomalous)},
                {"action": "resolve_target_table_collision", "order_id": "ANO001",
                 "target_table": "t_one", "owner_order_id": "AAA111",
                 "reason": "pub_target_owned_by_other_order"},
            ],
            built["operator_actions"],
        )
        self.assertEqual(4, built["totals"]["operator_actions"])

    def test_without_filters_every_scan_action_is_kept(self):
        s = self.scan
        built = _assemble(s)
        self.assertEqual(
            [
                ("review_newer_unauthenticated_message", "REV001"),
                ("review_order_issue", "ISS001"),
                ("review_ready_message_anomaly", "ANO001"),
                ("supply_zip", "ANO001"),
                ("supply_zip", "EXP001"),
            ],
            _actions(built),
        )
        (review,) = [r for r in built["operator_actions"] if r["order_id"] == "REV001"]
        self.assertEqual(_fp(s.flag_new), review["evidence_message_fingerprint"])

    def test_supply_zip_is_dropped_only_for_loaded_statuses(self):
        expected_dropped = {"published", "recognised", "skipped_published"}
        for status in ALL_LOAD_STATUSES:
            with self.subTest(status=status):
                built = _assemble(
                    self.scan, entries=_entries(EXP001=dict(load_status=status, reason=None))
                )
                present = ("supply_zip", "EXP001") in _actions(built)
                self.assertEqual(status not in expected_dropped, present)

    def test_review_is_dropped_only_when_every_flagged_message_is_acknowledged(self):
        s = self.scan
        for ack, dropped in (
            ((), False),
            ((_fp(s.flag_old),), False),
            ((_fp(s.flag_new),), False),
            ((_fp(s.flag_old), _fp(s.flag_new)), True),
            ((_fp(s.flag_new), _fp(s.flag_old), _fp(s.flag_new)), True),
            ((_fp(s.review),), False),
        ):
            with self.subTest(ack=ack):
                built = _assemble(
                    s, entries=_entries(REV001=dict(load_status="published", reason=None,
                                                    review_ack=ack))
                )
                present = ("review_newer_unauthenticated_message", "REV001") in _actions(built)
                self.assertEqual(not dropped, present)

    def test_an_acknowledged_fingerprint_on_another_order_drops_nothing(self):
        s = self.scan
        built = _assemble(
            s,
            entries=_entries(AAA111=dict(load_status="published",
                                         review_ack=(_fp(s.flag_old), _fp(s.flag_new)))),
        )
        self.assertIn(("review_newer_unauthenticated_message", "REV001"), _actions(built))

    def test_download_and_review_ack_per_order(self):
        s = self.scan
        built = _assemble(
            s,
            entries=_entries(
                AAA111=dict(load_status="published", link_age_seconds=86400,
                            download_result="downloaded"),
                EXP001=dict(load_status="failed", reason="download_expired_or_missing",
                            link_age_seconds=0, download_result="download_expired_or_missing"),
                ANO001=dict(load_status="failed", reason="download_http_failed",
                            download_result="download_http_failed"),
                REV001=dict(load_status="published", reason=None,
                            review_ack=(_fp(s.flag_new), _fp(s.flag_old), _fp(s.flag_new))),
            ),
        )
        rows = {row["order_id"]: row for row in built["orders"]}
        self.assertEqual({"link_age_seconds": 86400, "result": "downloaded"},
                         rows["AAA111"]["download"])
        self.assertEqual({"link_age_seconds": 0, "result": "download_expired_or_missing"},
                         rows["EXP001"]["download"])
        self.assertEqual({"link_age_seconds": "not_applicable", "result": "download_http_failed"},
                         rows["ANO001"]["download"])
        self.assertEqual("not_applicable", rows["ISS001"]["download"])
        self.assertEqual(sorted([_fp(s.flag_new), _fp(s.flag_old)]), rows["REV001"]["review_ack"])
        for ack in ((_fp(s.flag_new), _fp(s.flag_old)), (_fp(s.flag_old), _fp(s.flag_new))):
            built = _assemble(s, entries=_entries(REV001=dict(review_ack=ack)))
            (row,) = [r for r in built["orders"] if r["order_id"] == "REV001"]
            self.assertEqual(sorted(ack), row["review_ack"])
        self.assertEqual([], rows["AAA111"]["review_ack"])

    def test_drop_folder_section(self):
        built = _assemble(
            self.scan,
            drop_folder=DropFolderSummary(
                configured=True, accepted_count=2, refused_count=1, ignored_count=3,
                not_removed_order_ids=("ZZZ999", "EXP001", "MMM555", "BBB222", "YYY888",
                                       "CCC333", "XXX777", "DDD444", "EXP001"),
                run_failed=True,
            ),
        )
        self.assertEqual(
            {"configured": True, "accepted_count": 2, "refused_count": 1,
             "ignored_count": 3,
             "not_removed_order_ids": ["BBB222", "CCC333", "DDD444", "EXP001", "MMM555",
                                       "XXX777", "YYY888", "ZZZ999"],
             "run_failed": True},
            built["drop_folder"],
        )
        built = _assemble(self.scan, drop_folder=DropFolderSummary(configured=False))
        self.assertEqual(
            {"configured": False, "accepted_count": 0, "refused_count": 0,
             "ignored_count": 0, "not_removed_order_ids": [], "run_failed": False},
            built["drop_folder"],
        )

    def test_leftovers_section_with_sizes_and_totals(self):
        built = _assemble(
            self.scan,
            leftovers=(
                LeftoverEntry("staging_table", 8192, staging_table="vmadd_address_20261101t000000z"),
                LeftoverEntry("temp", 10, order_id="EXP001", run_ts="20261102T000000Z"),
                LeftoverEntry("run", 1000, order_id="EXP001", run_ts="20261101T000000Z"),
                LeftoverEntry("run", 5, order_id="AAA111", run_ts="20261103T000000Z"),
                LeftoverEntry("staging_table", 0, staging_table="aaa_empty"),
            ),
        )
        self.assertEqual(
            {
                "run_directories": [
                    {"order_id": "AAA111", "run_ts": "20261103T000000Z", "kind": "run",
                     "byte_count": 5},
                    {"order_id": "EXP001", "run_ts": "20261101T000000Z", "kind": "run",
                     "byte_count": 1000},
                    {"order_id": "EXP001", "run_ts": "20261102T000000Z", "kind": "temp",
                     "byte_count": 10},
                ],
                "staging_tables": [
                    {"name": "aaa_empty", "byte_count": 0},
                    {"name": "vmadd_address_20261101t000000z", "byte_count": 8192},
                ],
                "totals": {"run_directories": 3, "run_directory_bytes": 1015,
                           "staging_tables": 2, "staging_table_bytes": 8192},
            },
            built["leftovers"],
        )
        built = _assemble(self.scan, leftovers=())
        self.assertEqual(
            {"run_directories": [], "staging_tables": [],
             "totals": {"run_directories": 0, "run_directory_bytes": 0,
                        "staging_tables": 0, "staging_table_bytes": 0}},
            built["leftovers"],
        )

    def test_inventory_only_report_keeps_its_not_yet_known_fields(self):
        built = report.assemble_inventory_report(self.scan.result(), fingerprint_hex_chars=HEX)
        self.assertEqual("not_yet_known", built["collisions"])
        for row in built["orders"]:
            for key in ("layers", "target_tables", "load_status", "last_published_delivery"):
                self.assertEqual("not_yet_known", row[key])
            self.assertNotIn("download", row)
            self.assertNotIn("review_ack", row)
        for key in ("drop_folder", "leftovers", "database_free_space"):
            self.assertNotIn(key, built)
        for row in built["orders"]:
            self.assertNotIn("database_space", row)
        # The inventory report keeps its own version: only batch.json bumped.
        self.assertEqual(1, built["schema_version"])
        self.assertEqual(1, report.REPORT_SCHEMA_VERSION)


class BatchDatabaseSpaceTest(unittest.TestCase):
    """D-263: batch.json's database_free_space object and the per-order
    database_space field."""

    def setUp(self):
        self.scan = _Scan()

    def _built(self, free_space=None, **overrides):
        return _assemble(
            self.scan,
            entries=_entries(**overrides) if overrides else None,
            database_free_space=free_space,
        )

    def _row(self, built, order_id):
        return next(row for row in built["orders"] if row["order_id"] == order_id)

    def test_local_mode_renders_its_floor_and_multiple(self):
        built = self._built(
            report.DatabaseFreeSpace(mode="local", multiple=6, min_free_bytes=1024)
        )
        self.assertEqual(
            {"mode": "local", "kind": "free", "multiple": 6, "min_free_bytes": 1024},
            built["database_free_space"],
        )

    def test_system_stats_mode_renders_kind_free(self):
        built = self._built(
            report.DatabaseFreeSpace(mode="system_stats", multiple=4, min_free_bytes=0)
        )
        self.assertEqual(
            {"mode": "system_stats", "kind": "free", "multiple": 4, "min_free_bytes": 0},
            built["database_free_space"],
        )

    def test_budget_mode_renders_kind_budget_never_free(self):
        built = self._built(
            report.DatabaseFreeSpace(mode="budget", multiple=6, max_database_bytes=10**9)
        )
        self.assertEqual(
            {"mode": "budget", "kind": "budget", "multiple": 6,
             "max_database_bytes": 10**9},
            built["database_free_space"],
        )

    def test_a_configured_mode_with_no_result_renders_not_reached(self):
        built = self._built(
            report.DatabaseFreeSpace(mode="local", multiple=6, min_free_bytes=1)
        )
        for row in built["orders"]:
            self.assertEqual("not_reached", row["database_space"], row["order_id"])

    def test_a_result_renders_counts_and_not_applicable(self):
        space = report.DatabaseSpaceRow(
            outcome="insufficient", kind="free",
            unpacked_bytes=100, required_bytes=600, measured_bytes=0,
        )
        unmeasured = report.DatabaseSpaceRow(
            outcome="unmeasurable", kind="free",
            unpacked_bytes=100, required_bytes=600, measured_bytes=None,
        )
        passed = report.DatabaseSpaceRow(
            outcome="passed", kind="free",
            unpacked_bytes=None, required_bytes=None, measured_bytes=7,
        )
        built = self._built(
            report.DatabaseFreeSpace(mode="local", multiple=6, min_free_bytes=1),
            AAA111=dict(load_status="skipped_disk_space",
                        reason="database_insufficient_space", database_space=space),
            EXP001=dict(load_status="skipped_disk_space",
                        reason="database_free_space_unmeasurable",
                        database_space=unmeasured),
            REV001=dict(load_status="published", database_space=passed),
        )
        self.assertEqual(
            {"outcome": "insufficient", "kind": "free", "unpacked_bytes": 100,
             "required_bytes": 600, "measured_bytes": 0},
            self._row(built, "AAA111")["database_space"],
        )
        self.assertEqual(
            {"outcome": "unmeasurable", "kind": "free", "unpacked_bytes": 100,
             "required_bytes": 600, "measured_bytes": NOT_APPLICABLE},
            self._row(built, "EXP001")["database_space"],
        )
        self.assertEqual(
            {"outcome": "passed", "kind": "free", "unpacked_bytes": NOT_APPLICABLE,
             "required_bytes": NOT_APPLICABLE, "measured_bytes": 7},
            self._row(built, "REV001")["database_space"],
        )
        self.assertEqual("not_reached", self._row(built, "ISS001")["database_space"])

    def test_an_unknown_mode_aborts_assembly(self):
        with self.assertRaises(ValueError):
            self._built(report.DatabaseFreeSpace(mode="remote", multiple=6))

    def test_a_missing_count_for_the_mode_aborts_assembly(self):
        for free_space in (
            report.DatabaseFreeSpace(mode="local", multiple=6),
            report.DatabaseFreeSpace(mode="system_stats", min_free_bytes=1),
            report.DatabaseFreeSpace(mode="budget", multiple=6),
        ):
            with self.subTest(free_space=free_space), self.assertRaises(ValueError):
                self._built(free_space)

    def test_a_negative_count_aborts_assembly(self):
        with self.assertRaises(ValueError):
            self._built(
                report.DatabaseFreeSpace(mode="local", multiple=6, min_free_bytes=-1)
            )
        bad = report.DatabaseSpaceRow(
            outcome="passed", kind="free",
            unpacked_bytes=-1, required_bytes=1, measured_bytes=1,
        )
        with self.assertRaises(ValueError):
            self._built(
                report.DatabaseFreeSpace(mode="local", multiple=6, min_free_bytes=1),
                AAA111=dict(load_status="published", database_space=bad),
            )

    def test_an_unknown_outcome_aborts_assembly(self):
        bad = report.DatabaseSpaceRow(
            outcome="full", kind="free",
            unpacked_bytes=1, required_bytes=1, measured_bytes=1,
        )
        with self.assertRaises(ValueError):
            self._built(
                report.DatabaseFreeSpace(mode="local", multiple=6, min_free_bytes=1),
                AAA111=dict(load_status="published", database_space=bad),
            )

    def test_a_kind_that_disagrees_with_the_mode_aborts_assembly(self):
        budget_row = report.DatabaseSpaceRow(
            outcome="passed", kind="budget",
            unpacked_bytes=1, required_bytes=1, measured_bytes=1,
        )
        with self.assertRaises(ValueError):
            self._built(
                report.DatabaseFreeSpace(mode="local", multiple=6, min_free_bytes=1),
                AAA111=dict(load_status="published", database_space=budget_row),
            )
        free_row = report.DatabaseSpaceRow(
            outcome="passed", kind="free",
            unpacked_bytes=1, required_bytes=1, measured_bytes=1,
        )
        with self.assertRaises(ValueError):
            self._built(
                report.DatabaseFreeSpace(mode="budget", multiple=6, max_database_bytes=1),
                AAA111=dict(load_status="published", database_space=free_row),
            )

    def test_a_row_result_with_mode_off_aborts_assembly(self):
        row = report.DatabaseSpaceRow(
            outcome="passed", kind="free",
            unpacked_bytes=1, required_bytes=1, measured_bytes=1,
        )
        with self.assertRaises(ValueError):
            self._built(None, AAA111=dict(load_status="published", database_space=row))

    def test_no_path_or_host_reaches_the_database_fields(self):
        built = self._built(
            report.DatabaseFreeSpace(mode="local", multiple=6, min_free_bytes=1)
        )
        text = json.dumps([built["database_free_space"]] + [r["database_space"] for r in built["orders"]])
        for canary in (CANARY_PATH, CANARY_HOST, "/"):
            self.assertNotIn(canary, text)


class BatchReportEdgeTest(unittest.TestCase):
    def setUp(self):
        self.scan = _Scan()

    def test_an_order_with_no_published_delivery_renders_none(self):
        built = _assemble(
            self.scan,
            entries=_entries(
                ISS001=dict(load_status="not_processed", reason="order_issue",
                            last_published=report.NONE),
                AAA111=dict(load_status="published", last_published=LastPublishedEntry(
                    artifact_sha256=SHA, message_fingerprint=_fp(self.scan.down),
                    run_ts="20261122T235959Z",
                    published_at=datetime(2026, 11, 22, 23, 59, 59, tzinfo=timezone.utc),
                    origin="email_download")),
            ),
        )
        rows = {row["order_id"]: row for row in built["orders"]}
        self.assertEqual("none", rows["ISS001"]["last_published_delivery"])
        self.assertEqual("not_yet_known", rows["EXP001"]["last_published_delivery"])
        self.assertEqual(
            {"artifact_sha256_prefix": SHA[:16], "message_fingerprint": _fp(self.scan.down),
             "run_ts": "20261122T235959Z",
             "published_at": "2026-11-22T23:59:59.000000+00:00", "origin": "email_download"},
            rows["AAA111"]["last_published_delivery"],
        )

    def test_a_run_with_no_collisions_renders_an_empty_list(self):
        built = _assemble(self.scan, collisions=())
        self.assertEqual([], built["collisions"])
        self.assertEqual(0, built["totals"]["collisions"])
        self.assertNotIn("resolve_target_table_collision",
                         [row["action"] for row in built["operator_actions"]])

    def test_two_orders_refused_on_one_table_give_two_rows(self):
        built = _assemble(
            self.scan,
            collisions=[
                CollisionEntry("t_shared", "REV001", None, "pub_target_unowned"),
                CollisionEntry("t_shared", "EXP001", None, "pub_target_unowned"),
                # An exact repeat is one row, not two.
                CollisionEntry("t_shared", "EXP001", None, "pub_target_unowned"),
            ],
        )
        self.assertEqual(
            [("t_shared", "EXP001"), ("t_shared", "REV001")],
            [(row["target_table"], row["order_id"]) for row in built["collisions"]],
        )
        self.assertEqual(2, built["totals"]["collisions"])
        collision_actions = [
            (row["order_id"], row["target_table"])
            for row in built["operator_actions"]
            if row["action"] == "resolve_target_table_collision"
        ]
        self.assertEqual([("EXP001", "t_shared"), ("REV001", "t_shared")], collision_actions)

    def test_orders_are_sorted_whatever_the_entry_and_scan_order(self):
        entries = _entries()
        reversed_entries = dict(reversed(list(entries.items())))
        built = _assemble(
            self.scan,
            entries=reversed_entries,
            result=self.scan.result(orders=tuple(reversed(self.scan.orders))),
        )
        self.assertEqual(
            ["AAA111", "ANO001", "EXP001", "ISS001", "REV001"],
            [row["order_id"] for row in built["orders"]],
        )
        self.assertEqual(_assemble(self.scan), built)

    def test_a_dry_run_keeps_every_scan_action(self):
        s = self.scan
        entries = {
            order_id: BatchOrderEntry(order_id=order_id, planned_action=_PLANNED[order_id],
                                      load_status="not_run",
                                      review_ack=(_fp(s.flag_old), _fp(s.flag_new))
                                      if order_id == "REV001" else ())
            for order_id in _PLANNED
        }
        built = _assemble(s, mode="dry_run", entries=entries)
        self.assertEqual("dry_run", built["mode"])
        self.assertEqual(
            [
                ("review_newer_unauthenticated_message", "REV001"),
                ("review_order_issue", "ISS001"),
                ("review_ready_message_anomaly", "ANO001"),
                ("supply_zip", "ANO001"),
                ("supply_zip", "EXP001"),
            ],
            _actions(built),
        )
        self.assertEqual(5, built["totals"]["not_run"])

    def test_a_dry_run_is_not_filtered_even_with_loaded_statuses(self):
        built = _assemble(
            self.scan, mode="dry_run",
            entries=_entries(EXP001=dict(load_status="published", reason=None)),
        )
        self.assertIn(("supply_zip", "EXP001"), _actions(built))


def _oracle_actions(*, mode, exp_status, rev_ack, flagged, collision):
    """Independent oracle (Pitfall 8, RPT-02b), written from the text alone.

    The scan always asks: supply a zip for EXP001 (expired), review REV001's
    newer unauthenticated messages, review ISS001's order issue, and for
    ANO001 both supply a zip and review its anomaly. In a batch (not a dry
    run) the zip request is stale once EXP001's data is loaded (published,
    recognised or skipped as already published), and the review is stale
    once every flagged message of REV001 is acknowledged. A collision adds
    one action at the end.
    """

    loaded = exp_status in ("published", "recognised", "skipped_published")
    cleared = len(flagged) > 0 and all(f in rev_ack for f in flagged)
    actions = []
    if not (mode == "batch" and cleared):
        actions.append(("review_newer_unauthenticated_message", "REV001"))
    actions.append(("review_order_issue", "ISS001"))
    actions.append(("review_ready_message_anomaly", "ANO001"))
    actions.append(("supply_zip", "ANO001"))
    if not (mode == "batch" and loaded):
        actions.append(("supply_zip", "EXP001"))
    if collision:
        actions.append(("resolve_target_table_collision", "ISS001"))
    return actions


class BatchReportActionOracleTest(unittest.TestCase):
    """Every (mode, EXP001 status, REV001 acknowledgement, collision)
    combination, compared with the independent oracle."""

    def test_report_matches_the_oracle_over_every_combination(self):
        s = _Scan()
        flagged = (_fp(s.flag_old), _fp(s.flag_new))
        ack_choices = [(), (flagged[0],), (flagged[1],), flagged, (_fp(s.review),)]
        cases = 0
        for mode, exp_status, rev_ack, collision in itertools.product(
            ("batch", "dry_run"), ALL_LOAD_STATUSES, ack_choices, (False, True)
        ):
            entries = _entries(
                EXP001=dict(load_status=exp_status, reason=None),
                REV001=dict(review_ack=rev_ack),
            )
            built = _assemble(
                s, mode=mode, entries=entries,
                collisions=(CollisionEntry("t_c", "ISS001", None, "pub_target_unowned"),)
                if collision else (),
            )
            expected = _oracle_actions(
                mode=mode, exp_status=exp_status, rev_ack=rev_ack,
                flagged=flagged, collision=collision,
            )
            self.assertEqual(expected, _actions(built), (mode, exp_status, rev_ack, collision))
            self.assertEqual(len(expected), built["totals"]["operator_actions"])
            cases += 1
        self.assertEqual(2 * len(ALL_LOAD_STATUSES) * len(ack_choices) * 2, cases)

    def test_the_oracle_imports_nothing_from_report(self):
        import ast
        import inspect

        tree = ast.parse(inspect.getsource(_oracle_actions))
        names = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}
        self.assertNotIn("report", names)
        self.assertNotIn("evidence", names)


class BatchReportCanaryTest(unittest.TestCase):
    """RPT-03 / PROHIB-38: batch.json never carries a Graph message ID, URL,
    host, path or temp-file name, and an unsafe scalar aborts assembly before
    anything is written."""

    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="batch-report-canary-"))
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.report_dir = self.root / RUN_ID
        self.report_dir.mkdir()
        # Graph IDs that look like a URL, a host, a path and a temp file.
        self.scan = _Scan(graph_prefix=f"{CANARY_GRAPH_PREFIX}{CANARY_URL}{CANARY_PATH}/{CANARY_TEMP}-")

    def _full_report(self):
        s = self.scan
        return _assemble(
            s,
            entries=_entries(
                AAA111=dict(load_status="published", target_tables=("t_aaa", "t_bbb"),
                            link_age_seconds=3600, download_result="downloaded",
                            last_published=LastPublishedEntry(
                                artifact_sha256=SHA, message_fingerprint=_fp(s.down),
                                run_ts="20261122T000000Z",
                                published_at=datetime(2026, 11, 22, tzinfo=timezone.utc),
                                origin="email_download")),
                REV001=dict(load_status="published", reason=None,
                            review_ack=(_fp(s.flag_old), _fp(s.flag_new))),
            ),
            collisions=(CollisionEntry("t_aaa", "EXP001", "AAA111",
                                       "pub_target_owned_by_other_order"),),
            drop_folder=DropFolderSummary(configured=True, accepted_count=1,
                                          not_removed_order_ids=("EXP001",)),
            leftovers=(LeftoverEntry("run", 9, order_id="EXP001", run_ts="20261101T000000Z"),
                       LeftoverEntry("staging_table", 9, staging_table="t_aaa_stage")),
        )

    def test_the_written_report_holds_no_canary(self):
        built = self._full_report()
        path = report.write_batch_report(self.report_dir, built)
        text = path.read_text(encoding="utf-8")
        self.assertEqual(built, json.loads(text))
        for canary in (
            CANARY_GRAPH_PREFIX,
            CANARY_HOST,
            CANARY_PATH,
            CANARY_TEMP,
            "://",
            "https",
            "graph-id",
            "Order_",
            ".tmp",
            "/",
            "\\",
            str(self.root),
        ):
            self.assertNotIn(canary, text)
        for order in _Scan().orders:
            self.assertNotIn(order.selected_message.graph_message_id, text)
        self.assertEqual(["batch.json"], sorted(p.name for p in self.report_dir.iterdir()))

    def _assert_rejected(self, **kwargs):
        try:
            with self.assertRaises(ValueError):
                built = _assemble(self.scan, **kwargs)
                report.write_batch_report(self.report_dir, built)
            self.assertEqual([], list(self.report_dir.iterdir()), "nothing written")
        finally:
            # Each case starts from an empty directory, so one escape cannot
            # fail the cases after it.
            for leftover in self.report_dir.iterdir():
                leftover.unlink()

    def test_unsafe_scalars_raise_before_anything_is_written(self):
        s = self.scan
        cases = {
            "target table with slash": dict(entries=_entries(
                AAA111=dict(load_status="published", target_tables=("t/aaa",)))),
            "uppercase sha": dict(entries=_entries(AAA111=dict(
                load_status="published", last_published=LastPublishedEntry(
                    artifact_sha256=SHA.upper(), message_fingerprint=_fp(s.down),
                    run_ts="20261122T000000Z",
                    published_at=datetime(2026, 11, 22, tzinfo=timezone.utc),
                    origin="email_download")))),
            "unknown load status": dict(entries=_entries(AAA111=dict(load_status="loaded"))),
            "unknown reason": dict(entries=_entries(EXP001=dict(reason="because"))),
            "unknown download result": dict(entries=_entries(
                AAA111=dict(load_status="published", download_result=CANARY_URL))),
            "negative link age": dict(entries=_entries(
                AAA111=dict(load_status="published", link_age_seconds=-1,
                            download_result="downloaded"))),
            "uppercase review ack": dict(entries=_entries(
                REV001=dict(review_ack=(_fp(s.flag_old).upper(),)))),
            "short review ack": dict(entries=_entries(
                REV001=dict(review_ack=(_fp(s.flag_old)[:8],)))),
            "review ack not a tuple": dict(entries=_entries(
                REV001=dict(review_ack=[_fp(s.flag_old)]))),
            "collision table with slash": dict(collisions=(
                CollisionEntry("t/one", "EXP001", None, "pub_target_unowned"),)),
            "collision unknown reason": dict(collisions=(
                CollisionEntry("t_one", "EXP001", None, "pub_target_weird"),)),
            "collision order not scanned": dict(collisions=(
                CollisionEntry("t_one", "ZZZ999", None, "pub_target_unowned"),)),
            "collision owner missing": dict(collisions=(
                CollisionEntry("t_one", "EXP001", None, "pub_target_owned_by_other_order"),)),
            "collision with itself": dict(collisions=(
                CollisionEntry("t_one", "EXP001", "EXP001", "pub_target_owned_by_other_order"),)),
            "unowned collision with owner": dict(collisions=(
                CollisionEntry("t_one", "EXP001", "AAA111", "pub_target_unowned"),)),
            "conflicting collisions": dict(collisions=(
                CollisionEntry("t_one", "EXP001", None, "pub_target_unowned"),
                CollisionEntry("t_one", "EXP001", None, "pub_target_not_a_table"),)),
            "collisions not a sequence": dict(collisions="t_one"),
            "collision not an entry": dict(collisions=({"target_table": "t_one"},)),
            "negative leftover bytes": dict(leftovers=(
                LeftoverEntry("run", -1, order_id="EXP001", run_ts="20261101T000000Z"),)),
            "bool leftover bytes": dict(leftovers=(
                LeftoverEntry("run", True, order_id="EXP001", run_ts="20261101T000000Z"),)),
            "unknown leftover kind": dict(leftovers=(
                LeftoverEntry("zip", 1, order_id="EXP001", run_ts="20261101T000000Z"),)),
            "temp file as staging table": dict(leftovers=(
                LeftoverEntry("staging_table", 1, staging_table=CANARY_TEMP),)),
            "path as run ts": dict(leftovers=(
                LeftoverEntry("run", 1, order_id="EXP001", run_ts=f"..{CANARY_PATH}"),)),
            "staging leftover with order": dict(leftovers=(
                LeftoverEntry("staging_table", 1, order_id="EXP001", staging_table="t_x"),)),
            "run leftover with staging table": dict(leftovers=(
                LeftoverEntry("run", 1, order_id="EXP001", run_ts="20261101T000000Z",
                              staging_table="t_x"),)),
            "run leftover without order": dict(leftovers=(
                LeftoverEntry("temp", 1, run_ts="20261101T000000Z"),)),
            "drop folder negative count": dict(drop_folder=DropFolderSummary(
                configured=True, refused_count=-1)),
            "drop folder configured not bool": dict(drop_folder=DropFolderSummary(
                configured="yes")),
            "drop folder run_failed not bool": dict(drop_folder=DropFolderSummary(
                configured=True, run_failed=1)),
            "drop folder bad order id": dict(drop_folder=DropFolderSummary(
                configured=True, not_removed_order_ids=(CANARY_PATH,))),
            "unconfigured drop folder with counts": dict(drop_folder=DropFolderSummary(
                configured=False, accepted_count=1)),
            "drop folder not a summary": dict(drop_folder={"configured": True}),
            "drop folder ids as one string": dict(drop_folder=DropFolderSummary(
                configured=True, not_removed_order_ids="EXP001")),
        }
        for name, kwargs in cases.items():
            with self.subTest(name):
                self._assert_rejected(**kwargs)


if __name__ == "__main__":
    unittest.main()
