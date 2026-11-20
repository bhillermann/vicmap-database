"""09-01: literal anchors for the pure batch decision module (D-154, D-155,
D-157, D-158, D-159, D-164).

Every expected value is written out from the CONTEXT text, never derived
from ``batch_plan``'s own constants. Plan 09-02 adds the independent
differential oracle; these anchors pin one hand-made row per table row.
"""

from __future__ import annotations

import ast
import hashlib
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from vicmap_acquire import batch_plan, evidence
from vicmap_acquire.inventory import (
    InventoryNote,
    InventoryResult,
    MessageNote,
    MessageRef,
    OrderInventory,
    OrderStatus,
)


RECEIVED = datetime(2026, 11, 17, 0, 5, tzinfo=timezone.utc)
EXPIRES = datetime(2026, 11, 20, 0, 0, tzinfo=timezone.utc)
SHA = "a" * 64
OTHER_SHA = "b" * 64


def _message(graph_id: str, received: datetime = RECEIVED) -> MessageRef:
    return MessageRef(
        graph_message_id=graph_id,
        received_datetime_utc=received,
        sender="noreply@example.test",
    )


def _row(
    order_id: str = "TRC001",
    *,
    status=OrderStatus.DOWNLOADABLE,
    selected: MessageRef | None | str = "default",
    link_expires_at: datetime | None | str = "default",
    fallback_used: bool = False,
    anomalies: tuple = (),
    notes: tuple = (),
) -> OrderInventory:
    if selected == "default":
        selected = _message(f"graph-id-{order_id}")
    if link_expires_at == "default":
        link_expires_at = EXPIRES
    evidence_message = selected if isinstance(selected, MessageRef) else _message(
        f"graph-id-evidence-{order_id}"
    )
    return OrderInventory(
        order_id=order_id,
        status=status,
        selected_message=selected,
        link_expires_at=link_expires_at,
        fallback_used=fallback_used,
        anomalies=anomalies,
        notes=notes,
        ready_count=1,
        confirmation_count=0,
        order_issue_count=0,
        evidence_message=evidence_message,
    )


def _fp(order_id: str = "TRC001") -> str:
    return evidence.fingerprint(f"graph-id-{order_id}", 16)


def _ok(fingerprint: str, *, sha: str = SHA, supplied: bool = False, source="email_download"):
    return batch_plan.LocalZip(
        batch_plan.LocalZipState.OK,
        sha256=sha,
        message_fingerprint=fingerprint,
        byte_count=1234,
        source=source,
        supplied_this_run=supplied,
    )


def _none():
    return batch_plan.LocalZip(batch_plan.LocalZipState.NONE)


def _bad():
    return batch_plan.LocalZip(batch_plan.LocalZipState.BAD)


def _decide(row, *, local=None, published=False, recognisable=False, fp_selected="row"):
    if fp_selected == "row":
        fp_selected = (
            evidence.fingerprint(row.selected_message.graph_message_id, 16)
            if isinstance(row.selected_message, MessageRef)
            else None
        )
    decision = batch_plan.decide_action(
        row,
        fp_selected=fp_selected,
        local=_none() if local is None else local,
        published=published,
        recognisable=recognisable,
    )
    reason = None if decision.reason is None else decision.reason.value
    return (decision.action.value, reason)


def _note(note: InventoryNote, graph_id: str = "graph-id-note") -> MessageNote:
    return MessageNote(note, _message(graph_id, RECEIVED + timedelta(hours=1)))


class DecisionTableAnchorTest(unittest.TestCase):
    """One literal anchor per decision-table row (RESEARCH Pattern 3), first
    match wins."""

    def test_row_1_order_issue_is_not_processed(self):
        row = _row(status=OrderStatus.ORDER_ISSUE, link_expires_at=None)
        self.assertEqual(("not_processed", "order_issue"), _decide(row))

    def test_row_2_no_ready_notification_is_not_processed(self):
        row = _row(
            status=OrderStatus.NO_READY_NOTIFICATION, selected=None, link_expires_at=None
        )
        self.assertEqual(("not_processed", "no_ready_notification"), _decide(row))

    def test_row_3_missing_selected_message_holds(self):
        row = _row(selected=None)
        self.assertEqual(("hold_for_review", "needs_review_anomaly"), _decide(row))

    def test_row_3_missing_link_expiry_holds(self):
        row = _row(status=OrderStatus.EXPIRED, link_expires_at=None)
        self.assertEqual(("hold_for_review", "needs_review_anomaly"), _decide(row))

    def test_row_4_an_anomaly_holds(self):
        row = _row(anomalies=(_note(InventoryNote.UNTRUSTED_SENDER),))
        self.assertEqual(("hold_for_review", "needs_review_anomaly"), _decide(row))

    def test_row_4_a_note_outside_the_allowlist_holds(self):
        row = _row(notes=(_note(InventoryNote.LINK_NOT_ALLOWLISTED),))
        self.assertEqual(("hold_for_review", "needs_review_anomaly"), _decide(row))

    def test_row_4_an_anomaly_with_fallback_holds_as_fallback(self):
        # D-155: never use an older link when the newest ready email is unusable.
        row = _row(
            fallback_used=True,
            anomalies=(_note(InventoryNote.CANDIDATE_AMBIGUOUS),),
        )
        self.assertEqual(("hold_for_review", "needs_review_fallback"), _decide(row))

    def test_row_4_fallback_without_a_listed_anomaly_still_holds(self):
        # D-155 fail-closed: a row that says it fell back is never loaded,
        # even if its anomaly list were empty.
        row = _row(fallback_used=True)
        self.assertEqual(("hold_for_review", "needs_review_fallback"), _decide(row))

    def test_row_5_newer_unauthenticated_message_holds(self):
        row = _row(notes=(_note(InventoryNote.NEWER_UNAUTHENTICATED_MESSAGE),))
        self.assertEqual(
            ("hold_for_review", "needs_review_newer_unauthenticated"), _decide(row)
        )

    def test_row_5_is_checked_after_row_4(self):
        row = _row(
            notes=(
                _note(InventoryNote.NEWER_UNAUTHENTICATED_MESSAGE),
                _note(InventoryNote.ORDER_ID_MISMATCH, "graph-id-other"),
            )
        )
        self.assertEqual(("hold_for_review", "needs_review_anomaly"), _decide(row))

    def test_row_6_matching_zip_already_published_skips(self):
        self.assertEqual(
            ("skip_already_published", "already_published"),
            _decide(_row(), local=_ok(_fp()), published=True),
        )

    def test_row_7_matching_zip_recognisable_is_recognised(self):
        self.assertEqual(
            ("recognise_published", "published_by_earlier_run"),
            _decide(_row(), local=_ok(_fp()), recognisable=True),
        )

    def test_row_8_matching_zip_on_disk_is_used(self):
        self.assertEqual(("use_zip_on_disk", None), _decide(_row(), local=_ok(_fp())))

    def test_row_8_a_zip_supplied_this_run_is_used_as_supplied(self):
        self.assertEqual(
            ("use_supplied_zip", None),
            _decide(
                _row(status=OrderStatus.EXPIRED),
                local=_ok(_fp(), supplied=True, source="operator_zip"),
            ),
        )

    def test_row_9_downloadable_with_no_zip_downloads(self):
        self.assertEqual(("download", None), _decide(_row()))

    def test_row_10_expired_with_no_zip_waits(self):
        self.assertEqual(
            ("wait_for_zip", "awaiting_operator_zip"),
            _decide(_row(status=OrderStatus.EXPIRED)),
        )

    def test_an_earlier_order_issue_note_alone_is_clean(self):
        row = _row(notes=(_note(InventoryNote.EARLIER_ORDER_ISSUE),))
        self.assertEqual(("download", None), _decide(row))

    def test_published_wins_over_recognisable(self):
        self.assertEqual(
            ("skip_already_published", "already_published"),
            _decide(_row(), local=_ok(_fp()), published=True, recognisable=True),
        )

    def test_a_zip_from_a_different_delivery_downloads_when_downloadable(self):
        self.assertEqual(
            ("download", None),
            _decide(_row(), local=_ok("0" * 16), published=True, recognisable=True),
        )

    def test_a_zip_from_a_different_delivery_waits_when_expired(self):
        self.assertEqual(
            ("wait_for_zip", "awaiting_operator_zip"),
            _decide(
                _row(status=OrderStatus.EXPIRED),
                local=_ok("0" * 16),
                published=True,
                recognisable=True,
            ),
        )

    def test_a_bad_local_zip_downloads_when_downloadable(self):
        self.assertEqual(("download", None), _decide(_row(), local=_bad()))

    def test_a_bad_local_zip_waits_when_expired(self):
        self.assertEqual(
            ("wait_for_zip", "awaiting_operator_zip"),
            _decide(_row(status=OrderStatus.EXPIRED), local=_bad()),
        )

    def test_a_plain_string_status_holds(self):
        # Type check: a lookalike str is not an OrderStatus.
        self.assertEqual(
            ("hold_for_review", "needs_review_anomaly"), _decide(_row(status="downloadable"))
        )
        self.assertEqual(
            ("hold_for_review", "needs_review_anomaly"), _decide(_row(status="order_issue"))
        )

    def test_a_plain_string_note_holds(self):
        row = _row(
            notes=(MessageNote("earlier_order_issue", _message("graph-id-x")),),
        )
        self.assertEqual(("hold_for_review", "needs_review_anomaly"), _decide(row))

    def test_the_fingerprint_must_be_the_selected_messages(self):
        # No fingerprint for the selected message means no match.
        self.assertEqual(
            ("download", None),
            _decide(_row(), local=_ok(_fp()), published=True, fp_selected=None),
        )


class OrderingTest(unittest.TestCase):
    """D-158 order, D-157 filter, D-164 exit code, and value validation."""

    def _planned(self, rows_and_locals):
        planned = []
        for row, local in rows_and_locals:
            fp = (
                evidence.fingerprint(row.selected_message.graph_message_id, 16)
                if isinstance(row.selected_message, MessageRef)
                else None
            )
            planned.append(
                (
                    row,
                    batch_plan.decide_action(
                        row, fp_selected=fp, local=local, published=False, recognisable=False
                    ),
                )
            )
        return tuple(planned)

    def test_d158_downloadable_by_expiry_then_expired_by_id_then_no_ops(self):
        soon = EXPIRES - timedelta(days=1)
        planned = self._planned(
            [
                (_row("ZZZ999", status=OrderStatus.EXPIRED), _none()),  # wait
                (_row("EXP002", status=OrderStatus.EXPIRED), _ok(_fp("EXP002"))),
                (_row("DL0002", link_expires_at=EXPIRES), _none()),
                (_row("EXP001", status=OrderStatus.EXPIRED), _ok(_fp("EXP001"))),
                (_row("DL0003", link_expires_at=soon), _none()),
                (_row("AAA000", status=OrderStatus.ORDER_ISSUE), _none()),  # no-op
                (_row("DL0001", link_expires_at=EXPIRES), _ok(_fp("DL0001"))),
                (_row("HLD001", fallback_used=True), _none()),  # hold
            ]
        )
        ordered = [row.order_id for row, _ in batch_plan.order_plan(planned)]
        self.assertEqual(
            [
                "DL0003",
                "DL0001",
                "DL0002",
                "EXP001",
                "EXP002",
                "AAA000",
                "HLD001",
                "ZZZ999",
            ],
            ordered,
        )

    def test_equal_expiry_ties_break_by_order_id(self):
        planned = self._planned(
            [
                (_row("CCC333"), _none()),
                (_row("AAA111"), _none()),
                (_row("BBB222"), _none()),
            ]
        )
        self.assertEqual(
            ["AAA111", "BBB222", "CCC333"],
            [row.order_id for row, _ in batch_plan.order_plan(planned)],
        )

    def test_order_plan_keeps_every_decision(self):
        planned = self._planned(
            [(_row("BBB222"), _none()), (_row("AAA111", status=OrderStatus.EXPIRED), _none())]
        )
        self.assertEqual(
            sorted((row.order_id, decision) for row, decision in planned),
            sorted(
                (row.order_id, decision) for row, decision in batch_plan.order_plan(planned)
            ),
        )

    def test_select_orders_with_no_filter_returns_the_plan_unchanged(self):
        planned = self._planned([(_row("BBB222"), _none()), (_row("AAA111"), _none())])
        self.assertEqual(planned, batch_plan.select_orders(planned, frozenset()))

    def test_select_orders_keeps_only_named_rows_and_their_decisions(self):
        planned = self._planned(
            [
                (_row("AAA111"), _none()),
                (_row("BBB222", status=OrderStatus.EXPIRED), _none()),
                (_row("CCC333"), _none()),
            ]
        )
        selected = batch_plan.select_orders(planned, frozenset({"BBB222", "CCC333"}))
        self.assertEqual(
            [
                ("BBB222", ("wait_for_zip", "awaiting_operator_zip")),
                ("CCC333", ("download", None)),
            ],
            [
                (
                    row.order_id,
                    (
                        decision.action.value,
                        None if decision.reason is None else decision.reason.value,
                    ),
                )
                for row, decision in selected
            ],
        )

    def test_select_orders_refuses_an_order_not_in_the_scan(self):
        planned = self._planned([(_row("AAA111"), _none())])
        with self.assertRaises(batch_plan.RunFailure) as caught:
            batch_plan.select_orders(planned, frozenset({"AAA111", "ZZZ999"}))
        self.assertEqual("batch_order_not_in_inbox", str(caught.exception))
        self.assertEqual(
            {
                "event": "failure",
                "stage": "configuration",
                "reason": "batch_order_not_in_inbox",
                "hint": "check_the_order_id_against_the_latest_report",
            },
            dict(caught.exception.failure()),
        )

    def test_exit_code_and_run_result_over_every_status(self):
        expected = {
            "published": (0, "completed"),
            "recognised": (0, "completed"),
            "skipped_published": (0, "completed"),
            "failed": (1, "completed_with_failures"),
            "skipped_disk_space": (1, "completed_with_failures"),
            "waiting_for_zip": (0, "completed"),
            "held_for_review": (0, "completed"),
            "not_processed": (0, "completed"),
        }
        self.assertEqual(set(expected), {status.value for status in batch_plan.OrderRunStatus})
        for status in batch_plan.OrderRunStatus:
            with self.subTest(status=status.value):
                self.assertEqual(
                    expected[status.value],
                    (batch_plan.exit_code([status]), batch_plan.run_result([status])),
                )

    def test_exit_code_over_mixes_and_the_drop_folder_flag(self):
        S = batch_plan.OrderRunStatus
        self.assertEqual(0, batch_plan.exit_code([]))
        self.assertEqual("completed", batch_plan.run_result([]))
        self.assertEqual(0, batch_plan.exit_code([S.PUBLISHED, S.WAITING_FOR_ZIP, S.HELD_FOR_REVIEW]))
        self.assertEqual(1, batch_plan.exit_code([S.PUBLISHED, S.FAILED, S.PUBLISHED]))
        self.assertEqual(1, batch_plan.exit_code([S.NOT_PROCESSED, S.SKIPPED_DISK_SPACE]))
        self.assertEqual(1, batch_plan.exit_code([], drop_folder_failed=True))
        self.assertEqual(1, batch_plan.exit_code([S.PUBLISHED], drop_folder_failed=True))
        self.assertEqual(
            "completed_with_failures",
            batch_plan.run_result([S.PUBLISHED], drop_folder_failed=True),
        )

    def test_exit_code_refuses_unknown_values(self):
        for statuses, flag in (
            (["failed"], False),
            ([None], False),
            ([], 1),
            ([], "yes"),
        ):
            with self.subTest(statuses=statuses, flag=flag):
                with self.assertRaises((TypeError, ValueError)):
                    batch_plan.exit_code(statuses, drop_folder_failed=flag)

    def test_no_op_outcome(self):
        expected = {
            ("skip_already_published", "already_published"): (
                "skipped_published",
                "already_published",
            ),
            ("hold_for_review", "needs_review_fallback"): (
                "held_for_review",
                "needs_review_fallback",
            ),
            ("wait_for_zip", "awaiting_operator_zip"): (
                "waiting_for_zip",
                "awaiting_operator_zip",
            ),
            ("not_processed", "order_issue"): ("not_processed", "order_issue"),
        }
        for (action, reason), (status, out_reason) in expected.items():
            with self.subTest(action=action):
                got_status, got_reason = batch_plan.no_op_outcome(
                    batch_plan.Decision(
                        batch_plan.PlannedAction(action), batch_plan.PlanReason(reason)
                    )
                )
                self.assertEqual((status, out_reason), (got_status.value, got_reason.value))
        for action in ("download", "use_supplied_zip", "use_zip_on_disk", "recognise_published"):
            with self.subTest(action=action):
                with self.assertRaises(ValueError):
                    batch_plan.no_op_outcome(
                        batch_plan.Decision(batch_plan.PlannedAction(action), None)
                    )

    def test_local_zip_validation(self):
        OK = batch_plan.LocalZipState.OK
        _ok("0123456789abcdef")  # valid
        for kwargs in (
            {"sha256": "A" * 64},
            {"sha256": "a" * 63},
            {"message_fingerprint": "0123456"},
            {"message_fingerprint": "0123456789ABCDEF"},
            {"message_fingerprint": "a" * 65},
            {"byte_count": -1},
            {"byte_count": True},
            {"source": "drop_folder"},
        ):
            values = {
                "sha256": SHA,
                "message_fingerprint": "0123456789abcdef",
                "byte_count": 1,
                "source": "email_download",
                **kwargs,
            }
            with self.subTest(kwargs=kwargs):
                with self.assertRaises(ValueError):
                    batch_plan.LocalZip(OK, **values)
        for state in (batch_plan.LocalZipState.NONE, batch_plan.LocalZipState.BAD):
            with self.subTest(state=state.value):
                with self.assertRaises(ValueError):
                    batch_plan.LocalZip(state, sha256=SHA)
                with self.assertRaises(ValueError):
                    batch_plan.LocalZip(state, supplied_this_run=True)
        with self.assertRaises(ValueError):
            batch_plan.LocalZip("ok", sha256=SHA, message_fingerprint="0" * 16, byte_count=1, source="email_download")

    def test_recognition_proof_validation(self):
        batch_plan.RecognitionProof("20261108T225016Z", SHA, ("vmadd_address",))
        for args in (
            ("20261108T225016", SHA, ("vmadd_address",)),
            ("2026110xT225016Z", SHA, ("vmadd_address",)),
            ("20261108T225016Z", "A" * 64, ("vmadd_address",)),
            ("20261108T225016Z", SHA, ()),
            ("20261108T225016Z", SHA, ("Vmadd",)),
            ("20261108T225016Z", SHA, ["vmadd_address"]),
        ):
            with self.subTest(args=args):
                with self.assertRaises(ValueError):
                    batch_plan.RecognitionProof(*args)

    def test_step_failure(self):
        failure = batch_plan.StepFailure(
            evidence.ReasonCode.PUB_TARGET_OWNED_BY_OTHER_ORDER,
            target_table="vmadd_address",
            owner_order_id="BBB222",
        )
        self.assertEqual("pub_target_owned_by_other_order", str(failure))
        self.assertIs(batch_plan.OrderRunStatus.FAILED, failure.status)
        self.assertEqual(
            {
                "event": "failure",
                "stage": "db_publish",
                "reason": "pub_target_owned_by_other_order",
                "hint": "resolve_target_table_ownership_before_publishing",
                "order_id": "AAA111",
                "target_table": "vmadd_address",
                "owner_order_id": "BBB222",
            },
            dict(failure.failure("AAA111")),
        )
        disk = batch_plan.StepFailure(
            evidence.ReasonCode.BATCH_INSUFFICIENT_SPACE_FOR_UNPACK,
            status=batch_plan.OrderRunStatus.SKIPPED_DISK_SPACE,
        )
        self.assertIs(batch_plan.OrderRunStatus.SKIPPED_DISK_SPACE, disk.status)
        for kwargs in (
            {"status": batch_plan.OrderRunStatus.PUBLISHED},
            {"status": "failed"},
            {"target_table": "Bad Name"},
            {"owner_order_id": "BB/22"},
        ):
            with self.subTest(kwargs=kwargs):
                with self.assertRaises((TypeError, ValueError)):
                    batch_plan.StepFailure(evidence.ReasonCode.DB_LOAD_FAILED, **kwargs)
        with self.assertRaises(TypeError):
            batch_plan.StepFailure("db_load_failed")

    def test_acquired_zip_validation(self):
        batch_plan.AcquiredZip(Path("x.zip"), SHA, 1, "0" * 16, "email_download")
        for args in (
            (Path("x.zip"), "A" * 64, 1, "0" * 16, "email_download"),
            (Path("x.zip"), SHA, -1, "0" * 16, "email_download"),
            (Path("x.zip"), SHA, 1, "0" * 16, "drop_folder"),
            ("x.zip", SHA, 1, "0" * 16, "email_download"),
        ):
            with self.subTest(args=args):
                with self.assertRaises((TypeError, ValueError)):
                    batch_plan.AcquiredZip(*args)

    def test_enum_values_equal_the_evidence_closed_sets(self):
        self.assertEqual(
            evidence._BATCH_PLANNED_ACTIONS,
            frozenset(action.value for action in batch_plan.PlannedAction),
        )
        self.assertEqual(
            evidence._BATCH_ORDER_STATUSES,
            frozenset(status.value for status in batch_plan.OrderRunStatus),
        )
        self.assertEqual(
            evidence._BATCH_PLAN_REASONS,
            frozenset(reason.value for reason in batch_plan.PlanReason),
        )
        self.assertEqual(
            frozenset({"none", "bad", "ok"}),
            frozenset(state.value for state in batch_plan.LocalZipState),
        )
        self.assertEqual(
            frozenset({"download", "use_supplied_zip", "use_zip_on_disk"}),
            frozenset(action.value for action in batch_plan.LOADING_ACTIONS),
        )
        self.assertEqual(
            frozenset({"earlier_order_issue"}),
            frozenset(note.value for note in batch_plan.CLEAN_NOTES),
        )

    def test_the_module_never_imports_the_drop_folder_decision(self):
        # Plan 09-02's oracle proves nothing if the two share logic.
        source = Path(batch_plan.__file__).read_text(encoding="utf-8")
        imported = set()
        for node in ast.walk(ast.parse(source)):
            if isinstance(node, ast.Import):
                imported.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                imported.add(node.module)
                imported.update(f"{node.module}.{alias.name}" for alias in node.names)
        self.assertEqual(
            {
                "__future__",
                "__future__.annotations",
                "dataclasses",
                "dataclasses.dataclass",
                "dataclasses.replace",
                "datetime",
                "datetime.datetime",
                "enum",
                "enum.Enum",
                "pathlib",
                "pathlib.Path",
                "typing",
                "typing.Iterable",
                "typing.Mapping",
                "vicmap_acquire",
                "vicmap_acquire.evidence",
                "vicmap_acquire.inventory",
                "vicmap_acquire.inventory.InventoryNote",
                "vicmap_acquire.inventory.InventoryResult",
                "vicmap_acquire.inventory.MessageNote",
                "vicmap_acquire.inventory.OrderInventory",
                "vicmap_acquire.inventory.OrderStatus",
            },
            imported,
        )
        for word in ("psycopg", "sqlalchemy", "asyncpg", "pg8000"):
            self.assertNotIn(word, source)


def _sha_fp(graph_id: str, length: int = 16) -> str:
    """The D-156 message fingerprint, written out with hashlib (not evidence)."""

    return hashlib.sha256(graph_id.encode("utf-8")).hexdigest()[:length]


def _result(*rows: OrderInventory) -> InventoryResult:
    return InventoryResult(
        reference_time=RECEIVED,
        expiry_margin=timedelta(hours=2),
        link_retention=timedelta(days=14),
        messages_scanned=7,
        orders=tuple(rows),
        informational=(),
        allowlisted_unrecognised_subject=0,
    )


class AcknowledgementTest(unittest.TestCase):
    """D-156 / IN-01: ``--accept-review ORDER:FP`` clears a hold only for that
    exact flagged message, and a stale or partial flag is a run failure."""

    def setUp(self):
        self.newer = _note(InventoryNote.NEWER_UNAUTHENTICATED_MESSAGE, "graph-id-newer-1")
        self.newer_2 = _note(InventoryNote.NEWER_UNAUTHENTICATED_MESSAGE, "graph-id-newer-2")
        self.earlier = _note(InventoryNote.EARLIER_ORDER_ISSUE, "graph-id-earlier")
        self.held = _row("HLD001", notes=(self.earlier, self.newer))
        self.other = _row("OTH001")
        self.result = _result(self.held, self.other)

    def _ack(self, acknowledgements, result=None, length=16):
        return batch_plan.apply_acknowledgements(
            self.result if result is None else result,
            acknowledgements,
            fingerprint_hex_chars=length,
        )

    def _assert_unmatched(self, acknowledgements, result=None, length=16):
        with self.assertRaises(batch_plan.RunFailure) as caught:
            self._ack(acknowledgements, result, length)
        self.assertEqual("batch_review_ack_unmatched", caught.exception.reason.value)

    def test_the_exact_fingerprint_strips_only_that_note(self):
        stripped, matched = self._ack([("HLD001", _sha_fp("graph-id-newer-1"))])

        self.assertEqual({"HLD001": (_sha_fp("graph-id-newer-1"),)}, dict(matched))
        row = stripped.orders[0]
        self.assertEqual((self.earlier,), row.notes)
        # Everything else on the row and in the result is unchanged (PROHIB-36).
        for name in (
            "order_id",
            "status",
            "selected_message",
            "link_expires_at",
            "fallback_used",
            "anomalies",
            "ready_count",
            "confirmation_count",
            "order_issue_count",
            "evidence_message",
        ):
            self.assertEqual(getattr(self.held, name), getattr(row, name), name)
        self.assertIs(self.other, stripped.orders[1])
        for name in (
            "reference_time",
            "expiry_margin",
            "link_retention",
            "messages_scanned",
            "informational",
            "allowlisted_unrecognised_subject",
        ):
            self.assertEqual(getattr(self.result, name), getattr(stripped, name), name)
        # The input is never mutated.
        self.assertEqual((self.earlier, self.newer), self.held.notes)

    def test_the_cleared_row_then_downloads_and_the_selection_is_unchanged(self):
        stripped, _ = self._ack([("HLD001", _sha_fp("graph-id-newer-1"))])
        self.assertEqual(
            ("hold_for_review", "needs_review_newer_unauthenticated"), _decide(self.held)
        )
        self.assertEqual(("download", None), _decide(stripped.orders[0]))
        self.assertEqual("graph-id-HLD001", stripped.orders[0].selected_message.graph_message_id)

    def test_an_order_not_in_the_scan_is_unmatched(self):
        self._assert_unmatched([("NOPE01", _sha_fp("graph-id-newer-1"))])

    def test_a_fingerprint_matching_no_note_is_unmatched(self):
        self._assert_unmatched([("HLD001", _sha_fp("graph-id-somewhere-else"))])
        # The selected message's fingerprint is not a flagged message.
        self._assert_unmatched([("HLD001", _sha_fp("graph-id-HLD001"))])
        # Another order's flagged message does not clear this one.
        self._assert_unmatched([("OTH001", _sha_fp("graph-id-newer-1"))])

    def test_a_prefix_or_a_longer_fingerprint_never_matches(self):
        full = _sha_fp("graph-id-newer-1", 64)
        for length in (8, 12, 15, 17, 20, 64):
            with self.subTest(length=length):
                self._assert_unmatched([("HLD001", full[:length])])
        # The same prefix is the fingerprint when the configured length agrees.
        stripped, _ = self._ack([("HLD001", full[:12])], length=12)
        self.assertEqual((self.earlier,), stripped.orders[0].notes)

    def test_a_fingerprint_that_is_not_lowercase_hex_is_unmatched(self):
        exact = _sha_fp("graph-id-newer-1")
        for bad in (exact.upper(), " " + exact[1:], exact[:-1] + "g", exact[:-1] + "\n", ""):
            with self.subTest(bad=bad):
                self._assert_unmatched([("HLD001", bad)])

    def test_each_newer_message_needs_its_own_acknowledgement(self):
        row = _row("HLD002", notes=(self.newer, self.earlier, self.newer_2))
        result = _result(row)

        stripped, matched = self._ack([("HLD002", _sha_fp("graph-id-newer-1"))], result)
        self.assertEqual({"HLD002": (_sha_fp("graph-id-newer-1"),)}, dict(matched))
        self.assertEqual(row.notes, stripped.orders[0].notes)
        self.assertEqual(
            ("hold_for_review", "needs_review_newer_unauthenticated"),
            _decide(stripped.orders[0]),
        )

        both = [
            ("HLD002", _sha_fp("graph-id-newer-2")),
            ("HLD002", _sha_fp("graph-id-newer-1")),
        ]
        stripped, matched = self._ack(both, result)
        self.assertEqual(
            {"HLD002": tuple(sorted([_sha_fp("graph-id-newer-1"), _sha_fp("graph-id-newer-2")]))},
            dict(matched),
        )
        self.assertEqual((self.earlier,), stripped.orders[0].notes)
        self.assertEqual(("download", None), _decide(stripped.orders[0]))

    def test_no_acknowledgements_returns_the_result_unchanged(self):
        stripped, matched = self._ack([])
        self.assertEqual({}, dict(matched))
        self.assertIs(self.held, stripped.orders[0])
        self.assertIs(self.other, stripped.orders[1])
        self.assertEqual(self.result, stripped)

    def test_the_same_acknowledgement_twice_is_accepted_once(self):
        exact = _sha_fp("graph-id-newer-1")
        stripped, matched = self._ack([("HLD001", exact), ("HLD001", exact)])
        self.assertEqual({"HLD001": (exact,)}, dict(matched))
        self.assertEqual((self.earlier,), stripped.orders[0].notes)

    def test_a_row_with_no_newer_unauthenticated_note_is_unmatched(self):
        # The row's earlier_order_issue note is not a flagged message.
        self._assert_unmatched([("HLD001", _sha_fp("graph-id-earlier"))])
        self._assert_unmatched([("OTH001", _sha_fp("graph-id-OTH001"))])

    def test_a_lookalike_note_is_never_acknowledged(self):
        lookalike = MessageNote(
            "newer_unauthenticated_message", _message("graph-id-lookalike")
        )
        row = _row("LOOK01", notes=(lookalike,))
        self._assert_unmatched([("LOOK01", _sha_fp("graph-id-lookalike"))], _result(row))

    def test_an_order_listed_twice_in_the_scan_is_unmatched(self):
        twice = _result(self.held, _row("HLD001", notes=(self.newer,)))
        self._assert_unmatched([("HLD001", _sha_fp("graph-id-newer-1"))], twice)

    def test_malformed_acknowledgements_are_unmatched(self):
        exact = _sha_fp("graph-id-newer-1")
        for bad in (("HLD001",), ("HLD001", exact, "x"), (None, exact), ("HLD001", None), "HLD001"):
            with self.subTest(bad=bad):
                self._assert_unmatched([bad])

    def test_the_fingerprint_length_is_validated(self):
        for length in (7, 65, True, "16"):
            with self.subTest(length=length):
                with self.assertRaises(ValueError):
                    self._ack([], length=length)


if __name__ == "__main__":
    unittest.main()
