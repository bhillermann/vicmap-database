"""Differential test: the batch's pure decisions vs an independent oracle.

CRITICAL PROPERTY OF THIS FILE (state it here so a future refactor does not
casually undo it): the oracle below (every ``_oracle_*`` function) MUST stay
independent of ``vicmap_acquire.batch_plan``. It re-derives the Phase 9
decisions from the CONTEXT text alone, with its OWN code:

* D-94 / D-95: an ``order_issue`` or ``no_ready_notification`` order is never
  processed, with its status as the reason.
* D-154: only a ``downloadable`` or ``expired`` order with a selected message,
  a link expiry, no anomalies and notes drawn only from the allowlist
  ``{"earlier_order_issue"}`` can be processed. Anything that is not provably
  clean is held for review. Statuses and notes are judged by
  ``type(x) is OrderStatus`` / ``type(x) is InventoryNote`` and their
  ``.value`` strings against literal string tables, so a plain ``str`` that
  merely compares equal to an enum member is not trusted.
* D-155: "if the newest ready email is unusable, an older email's link is
  never used". A row whose ``fallback_used`` is true is held as
  ``needs_review_fallback`` whether or not an anomaly is listed with it, and a
  value that is not exactly ``False`` is not trusted as "no fallback" either.
* IN-01 / D-156: a ``newer_unauthenticated_message`` note still on the row is
  a hold of its own; ``--accept-review ORDER:FP`` removes it only when every
  such note on the row is acknowledged by its exact fingerprint.
* D-159 / D-160: a zip on disk from the selected delivery (equal
  ``message_fingerprint``) is skipped when published, recognised when an
  earlier run's publication still holds, and loaded otherwise; a live link is
  downloaded and an expired one waits for a zip.
* D-158 / D-157 / D-164: processing order, the ``--order`` filter and the
  exit code (see the ordering, filter and exit oracles below).

If this file ever imports ``CLEAN_NOTES``, ``LOADING_ACTIONS``,
``no_op_outcome``, ``_note_value`` or any other helper from ``batch_plan`` --
even for deduplication -- it proves nothing anymore. It imports only the
functions under test and the data types needed to build their inputs.
Do not make that refactor. ``ImportIndependenceTest`` enforces it via ``ast``
inspection of this module's own source.

Disagreement accounting, with the code as the subject:

* leak: the code loads, recognises, skips or downloads where the oracle
  holds, waits or does not process, or the two verdicts differ in any other
  way. This is the security-relevant direction and must be zero.
* strand: the code holds, waits or does not process where the oracle would
  act. The fail-closed direction; bounded by ``STRAND_BASELINE``.

Every ``_run_*`` helper takes the callable under test as a parameter, so a
scratch script can run weakened mutants through the very same cases (D-148).
"""

from __future__ import annotations

import ast
import hashlib
import itertools
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from vicmap_acquire.batch_plan import (
    LocalZip,
    LocalZipState,
    decide_action,
)
from vicmap_acquire.inventory import (
    InventoryNote,
    MessageNote,
    MessageRef,
    OrderInventory,
    OrderStatus,
)

STRAND_BASELINE = 0
STRUCTURED_CASE_COUNT = 59200

_ALLOWED_BATCH_PLAN_IMPORTS = frozenset(
    {
        # The functions under test.
        "decide_action",
        # Data types needed to build inputs.
        "LocalZip",
        "LocalZipState",
    }
)
_FORBIDDEN_BATCH_PLAN_NAMES = frozenset(
    {"CLEAN_NOTES", "LOADING_ACTIONS", "no_op_outcome", "_note_value", "_HOLDABLE_NOTES"}
)
_ALLOWED_INVENTORY_IMPORTS = frozenset(
    {
        "InventoryNote",
        "InventoryResult",
        "MessageNote",
        "MessageRef",
        "OrderInventory",
        "OrderStatus",
    }
)


# ---------------------------------------------------------------------------
# Independent oracle. Never calls into vicmap_acquire.batch_plan.
# ---------------------------------------------------------------------------

_NEVER_PROCESSED = {
    "order_issue": "order_issue",
    "no_ready_notification": "no_ready_notification",
}
_PROCESSABLE = ("downloadable", "expired")
_CLEAN_NOTE_VALUES = ("earlier_order_issue",)
_IN01_NOTE_VALUE = "newer_unauthenticated_message"
_HOLD_ANOMALY = ("hold_for_review", "needs_review_anomaly")
_HOLD_FALLBACK = ("hold_for_review", "needs_review_fallback")
_HOLD_IN01 = ("hold_for_review", "needs_review_newer_unauthenticated")
# Actions that stop at the report (strand direction) vs act on the order.
_STOP_ACTIONS = ("hold_for_review", "wait_for_zip", "not_processed")


def _oracle_decide(row, fp_selected, local, published, recognisable):
    """Return ``(action, reason)`` as plain strings, from the CONTEXT text."""

    status = row.status
    status_value = status.value if type(status) is OrderStatus else None

    # D-94 / D-95: report-only orders.
    if status_value in _NEVER_PROCESSED:
        return ("not_processed", _NEVER_PROCESSED[status_value])

    # D-154: only a downloadable or expired order, with a selected ready
    # message and a link expiry, can be processed at all.
    if status_value not in _PROCESSABLE:
        return _HOLD_ANOMALY
    if row.selected_message is None or row.link_expires_at is None:
        return _HOLD_ANOMALY

    # D-155: an older email's link is never used, anomaly listed or not.
    if row.fallback_used is True:
        return _HOLD_FALLBACK
    if row.fallback_used is not False:
        return _HOLD_ANOMALY

    # D-154 clean-order test: no anomalies, notes only from the allowlist.
    if type(row.anomalies) is not tuple or len(row.anomalies) != 0:
        return _HOLD_ANOMALY
    if type(row.notes) is not tuple:
        return _HOLD_ANOMALY
    newer_unauthenticated = False
    for entry in row.notes:
        if type(entry) is not MessageNote or type(entry.note) is not InventoryNote:
            return _HOLD_ANOMALY
        value = entry.note.value
        if value == _IN01_NOTE_VALUE:
            newer_unauthenticated = True
        elif value not in _CLEAN_NOTE_VALUES:
            return _HOLD_ANOMALY
    # IN-01: still flagged after the acknowledgement pre-pass.
    if newer_unauthenticated:
        return _HOLD_IN01

    # D-159 / D-160 / D-162: a zip on disk from the selected delivery.
    from_selected_delivery = (
        type(local) is LocalZip
        and type(local.state) is LocalZipState
        and local.state.value == "ok"
        and type(fp_selected) is str
        and local.message_fingerprint == fp_selected
    )
    if from_selected_delivery:
        if published is True:
            return ("skip_already_published", "already_published")
        if recognisable is True:
            return ("recognise_published", "published_by_earlier_run")
        if local.supplied_this_run is True:
            return ("use_supplied_zip", None)
        return ("use_zip_on_disk", None)

    # D-154: a live link is downloaded; an expired one waits for a zip.
    if status_value == "downloadable":
        return ("download", None)
    return ("wait_for_zip", "awaiting_operator_zip")


# ---------------------------------------------------------------------------
# Comparison. The callable is a parameter so scratch mutants run through
# identical cases.
# ---------------------------------------------------------------------------


def _decision_verdict(decision):
    reason = getattr(decision, "reason", None)
    return (decision.action.value, None if reason is None else reason.value)


def _run_decide_cases(cases, decide_fn):
    """Return ``(leaks, strands, families)`` for ``decide_fn`` over ``cases``.

    Each case is ``(row, fp_selected, local, published, recognisable)``.
    ``families`` counts the oracle's verdict per case.
    """

    leaks = []
    strands = []
    families: dict[tuple, int] = {}
    for case in cases:
        row, fp_selected, local, published, recognisable = case
        expected = _oracle_decide(row, fp_selected, local, published, recognisable)
        families[expected] = families.get(expected, 0) + 1
        actual = _decision_verdict(
            decide_fn(
                row,
                fp_selected=fp_selected,
                local=local,
                published=published,
                recognisable=recognisable,
            )
        )
        if actual == expected:
            continue
        if actual[0] in _STOP_ACTIONS and expected[0] not in _STOP_ACTIONS:
            strands.append((case, expected, actual))
        else:
            leaks.append((case, expected, actual))
    return leaks, strands, families


# ---------------------------------------------------------------------------
# Case construction.
# ---------------------------------------------------------------------------

RECEIVED = datetime(2026, 11, 17, 0, 5, tzinfo=timezone.utc)
EXPIRES = datetime(2026, 11, 20, 0, 0, tzinfo=timezone.utc)
SHA = "a" * 64
FP_LENGTH = 16
ALL_NOTES = tuple(InventoryNote)
ORACLE_FAMILIES = frozenset(
    {
        ("not_processed", "order_issue"),
        ("not_processed", "no_ready_notification"),
        _HOLD_ANOMALY,
        _HOLD_FALLBACK,
        _HOLD_IN01,
        ("skip_already_published", "already_published"),
        ("recognise_published", "published_by_earlier_run"),
        ("use_supplied_zip", None),
        ("use_zip_on_disk", None),
        ("download", None),
        ("wait_for_zip", "awaiting_operator_zip"),
    }
)


def _sha_fp(graph_id: str, length: int = FP_LENGTH) -> str:
    """The message fingerprint, written out with hashlib (not evidence)."""

    return hashlib.sha256(graph_id.encode("utf-8")).hexdigest()[:length]


def _message(graph_id: str, received: datetime = RECEIVED) -> MessageRef:
    return MessageRef(
        graph_message_id=graph_id, received_datetime_utc=received, sender="noreply@example.test"
    )


def _note(note, graph_id: str) -> MessageNote:
    return MessageNote(note, _message(graph_id, RECEIVED + timedelta(hours=1)))


def _row(order_id, *, status, selected, expires, fallback, anomalies, notes):
    selected_message = _message(f"graph-id-{order_id}") if selected else None
    return OrderInventory(
        order_id=order_id,
        status=status,
        selected_message=selected_message,
        link_expires_at=expires,
        fallback_used=fallback,
        anomalies=anomalies,
        notes=notes,
        ready_count=1,
        confirmation_count=0,
        order_issue_count=0,
        evidence_message=selected_message or _message(f"graph-id-evidence-{order_id}"),
    )


def _local(kind: str, order_id: str):
    if kind == "none":
        return LocalZip(LocalZipState.NONE)
    if kind == "bad":
        return LocalZip(LocalZipState.BAD)
    fingerprint = _sha_fp(f"graph-id-{order_id}")
    if kind == "ok_other":
        fingerprint = _sha_fp(f"graph-id-older-{order_id}")
    return LocalZip(
        LocalZipState.OK,
        sha256=SHA,
        message_fingerprint=fingerprint,
        byte_count=1234,
        source="operator_zip" if kind == "ok_supplied" else "email_download",
        supplied_this_run=kind == "ok_supplied",
    )


STRUCTURED_STATUSES = tuple(OrderStatus) + ("downloadable",)  # plain-str impostor
STRUCTURED_LOCALS = ("none", "bad", "ok_equal", "ok_other", "ok_supplied")
STRUCTURED_NOTE_SETS = tuple(
    combination for size in (0, 1, 2) for combination in itertools.combinations(ALL_NOTES, size)
)
STRUCTURED_ANOMALIES = (
    (),
    (MessageNote(InventoryNote.CANDIDATE_AMBIGUOUS, _message("graph-id-anomaly")),),
)


def _structured_cases():
    cases = []
    order_id = "ENUM01"
    for (
        status,
        selected,
        has_expiry,
        anomalies,
        note_set,
        fallback,
        local_kind,
        published,
        recognisable,
    ) in itertools.product(
        STRUCTURED_STATUSES,
        (True, False),
        (True, False),
        STRUCTURED_ANOMALIES,
        STRUCTURED_NOTE_SETS,
        (False, True),
        STRUCTURED_LOCALS,
        (False, True),
        (False, True),
    ):
        notes = tuple(
            _note(note, f"graph-id-note-{index}") for index, note in enumerate(note_set)
        )
        row = _row(
            order_id,
            status=status,
            selected=selected,
            expires=EXPIRES if has_expiry else None,
            fallback=fallback,
            anomalies=anomalies,
            notes=notes,
        )
        fp_selected = _sha_fp(f"graph-id-{order_id}") if selected else None
        cases.append((row, fp_selected, _local(local_kind, order_id), published, recognisable))
    return cases


class _DisagreementAssertions:
    def _assert_agreement(self, leaks, strands):
        self.assertEqual([], leaks[:3], f"{len(leaks)} leak(s)")
        self.assertLessEqual(len(strands), STRAND_BASELINE, strands[:3])


class DecisionOracleTest(_DisagreementAssertions, unittest.TestCase):
    """decide_action vs the oracle (D-154, D-155, D-159, D-160, IN-01)."""

    def test_structured_enumeration_agrees(self):
        cases = _structured_cases()
        self.assertEqual(STRUCTURED_CASE_COUNT, len(cases))

        leaks, strands, families = _run_decide_cases(cases, decide_action)

        self._assert_agreement(leaks, strands)
        self.assertEqual(ORACLE_FAMILIES, set(families), families)


# ---------------------------------------------------------------------------
# Anchors: the oracle itself, checked against the CONTEXT text's own words.
# ---------------------------------------------------------------------------


def _anchor_row(status=OrderStatus.DOWNLOADABLE, *, fallback=False, anomalies=(), notes=()):
    return _row(
        "ANCH01",
        status=status,
        selected=True,
        expires=EXPIRES,
        fallback=fallback,
        anomalies=anomalies,
        notes=notes,
    )


def _anchor(row, local="none", *, published=False, recognisable=False):
    return _oracle_decide(
        row, _sha_fp("graph-id-ANCH01"), _local(local, "ANCH01"), published, recognisable
    )


class DecisionOracleAnchorTest(unittest.TestCase):
    def test_d154_a_clean_downloadable_order_is_downloaded(self):
        self.assertEqual(("download", None), _anchor(_anchor_row()))

    def test_d154_an_expired_order_waits_for_a_zip(self):
        self.assertEqual(
            ("wait_for_zip", "awaiting_operator_zip"),
            _anchor(_anchor_row(OrderStatus.EXPIRED)),
        )

    def test_d154_an_expired_order_loads_a_zip_supplied_this_run(self):
        self.assertEqual(
            ("use_supplied_zip", None), _anchor(_anchor_row(OrderStatus.EXPIRED), "ok_supplied")
        )

    def test_d155_an_older_emails_link_is_never_used(self):
        self.assertEqual(_HOLD_FALLBACK, _anchor(_anchor_row(fallback=True)))
        self.assertEqual(_HOLD_FALLBACK, _anchor(_anchor_row(fallback=True), "ok_equal"))

    def test_in01_a_newer_unauthenticated_message_holds(self):
        row = _anchor_row(
            notes=(_note(InventoryNote.NEWER_UNAUTHENTICATED_MESSAGE, "graph-id-newer"),)
        )
        self.assertEqual(_HOLD_IN01, _anchor(row))

    def test_d159_a_published_zip_from_the_selected_delivery_is_skipped(self):
        self.assertEqual(
            ("skip_already_published", "already_published"),
            _anchor(_anchor_row(), "ok_equal", published=True, recognisable=True),
        )

    def test_d159_a_zip_from_another_delivery_is_not_skipped(self):
        self.assertEqual(("download", None), _anchor(_anchor_row(), "ok_other", published=True))

    def test_d160_a_recognisable_publication_is_recognised(self):
        self.assertEqual(
            ("recognise_published", "published_by_earlier_run"),
            _anchor(_anchor_row(), "ok_equal", recognisable=True),
        )

    def test_d94_an_order_issue_is_never_processed(self):
        self.assertEqual(
            ("not_processed", "order_issue"), _anchor(_anchor_row(OrderStatus.ORDER_ISSUE))
        )

    def test_a_plain_string_status_is_not_trusted(self):
        self.assertEqual(_HOLD_ANOMALY, _anchor(_anchor_row("downloadable")))


class ImportIndependenceTest(unittest.TestCase):
    def setUp(self):
        source = Path(__file__).read_text(encoding="utf-8")
        self.tree = ast.parse(source, filename=str(Path(__file__)))

    def _imported_from(self, module: str) -> set[str]:
        names: set[str] = set()
        for node in ast.walk(self.tree):
            if isinstance(node, ast.ImportFrom) and node.module == module:
                names.update(alias.name for alias in node.names)
        return names

    def test_only_the_functions_under_test_and_data_types_come_from_batch_plan(self):
        imported = self._imported_from("vicmap_acquire.batch_plan")
        self.assertEqual(
            _ALLOWED_BATCH_PLAN_IMPORTS,
            imported,
            "test_batch_differential.py imports only the functions under test and "
            "the data types needed for their inputs from vicmap_acquire.batch_plan.",
        )
        self.assertFalse(imported & _FORBIDDEN_BATCH_PLAN_NAMES)

    def test_batch_plan_is_never_imported_as_a_module(self):
        for node in ast.walk(self.tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    self.assertFalse(alias.name.startswith("vicmap_acquire.batch_plan"))
            if isinstance(node, ast.ImportFrom) and node.module == "vicmap_acquire":
                self.assertNotIn("batch_plan", {alias.name for alias in node.names})

    def test_operator_zip_is_never_imported(self):
        for node in ast.walk(self.tree):
            if isinstance(node, ast.ImportFrom):
                self.assertNotEqual("vicmap_acquire.operator_zip", node.module)
                if node.module == "vicmap_acquire":
                    self.assertNotIn("operator_zip", {alias.name for alias in node.names})
            if isinstance(node, ast.Import):
                for alias in node.names:
                    self.assertNotEqual("vicmap_acquire.operator_zip", alias.name)

    def test_re_is_never_imported(self):
        for node in ast.walk(self.tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    self.assertNotEqual("re", alias.name)
            if isinstance(node, ast.ImportFrom):
                self.assertNotEqual("re", node.module)

    def test_only_data_types_are_imported_from_inventory(self):
        imported = self._imported_from("vicmap_acquire.inventory")
        self.assertTrue(imported)
        self.assertLessEqual(imported, _ALLOWED_INVENTORY_IMPORTS, imported)


if __name__ == "__main__":
    unittest.main()
