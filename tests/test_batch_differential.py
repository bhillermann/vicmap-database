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
import dataclasses
import hashlib
import itertools
import random
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from vicmap_acquire.batch_plan import (
    Decision,
    LocalZip,
    LocalZipState,
    OrderRunStatus,
    PlannedAction,
    RunFailure,
    apply_acknowledgements,
    decide_action,
    exit_code,
    order_plan,
    run_result,
    select_orders,
)
from vicmap_acquire.inventory import (
    InventoryNote,
    InventoryResult,
    MessageNote,
    MessageRef,
    OrderInventory,
    OrderStatus,
)

SEED = 20261118
CASE_COUNT = 5000
STRAND_BASELINE = 0
STRUCTURED_CASE_COUNT = 59200

_ALLOWED_BATCH_PLAN_IMPORTS = frozenset(
    {
        # The functions under test (run_result is exit_code's report word).
        "decide_action",
        "order_plan",
        "select_orders",
        "exit_code",
        "run_result",
        "apply_acknowledgements",
        # Data types needed to build inputs and read failures.
        "Decision",
        "LocalZip",
        "LocalZipState",
        "OrderRunStatus",
        "PlannedAction",
        "RunFailure",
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
# Independent oracle for D-158 (order), D-157 (--order), D-164 (exit code)
# and D-156 (acknowledgement). Never calls into vicmap_acquire.batch_plan.
# ---------------------------------------------------------------------------

_LOADING_ACTION_VALUES = ("download", "use_supplied_zip", "use_zip_on_disk")
_FAILURE_STATUS_VALUES = ("failed", "skipped_disk_space")
_ORDER_NOT_IN_INBOX = "batch_order_not_in_inbox"
_ACK_UNMATCHED = "batch_review_ack_unmatched"
_LOWER_HEX = "0123456789abcdef"


def _status_value(row):
    return row.status.value if type(row.status) is OrderStatus else None


def _oracle_order(planned):
    """D-158: downloadable orders first, soonest link first (ties by order
    ID); expired orders with a zip next, by order ID; every row that runs no
    step last, by order ID."""

    downloadable = []
    expired = []
    rest = []
    for item in planned:
        row, decision = item
        loading = decision.action.value in _LOADING_ACTION_VALUES
        if loading and _status_value(row) == "downloadable":
            downloadable.append(item)
        elif loading and _status_value(row) == "expired":
            expired.append(item)
        elif loading:
            raise AssertionError("out of domain: a loading action on an unprocessable row")
        else:
            rest.append(item)
    downloadable.sort(key=lambda item: (item[0].link_expires_at, item[0].order_id))
    expired.sort(key=lambda item: item[0].order_id)
    rest.sort(key=lambda item: item[0].order_id)
    return tuple(downloadable + expired + rest)


def _oracle_select(planned, order_filter):
    """D-157: --order only removes rows; a name the scan lacks stops the run."""

    if len(order_filter) == 0:
        return ("rows", tuple(planned))
    scanned = [row.order_id for row, _ in planned]
    for name in order_filter:
        if name not in scanned:
            return ("raise", _ORDER_NOT_IN_INBOX)
    return ("rows", tuple(item for item in planned if item[0].order_id in order_filter))


def _oracle_exit(statuses, drop_folder_failed):
    """D-164: non-zero for a failure, a disk-space skip or a drop file left;
    0 for waiting, held, already published and every other outcome."""

    failed = drop_folder_failed is True
    for status in statuses:
        if status.value in _FAILURE_STATUS_VALUES:
            failed = True
    if failed:
        return (1, "completed_with_failures")
    return (0, "completed")


def _is_in01(entry):
    return (
        type(entry) is MessageNote
        and type(entry.note) is InventoryNote
        and entry.note.value == _IN01_NOTE_VALUE
    )


def _oracle_acknowledge(result, acknowledgements, length):
    """D-156: clear an IN-01 hold only for the exact flagged messages.

    Returns ``("raise", reason)`` or ``("ok", rows, matched)``.
    """

    requested: dict = {}
    for acknowledgement in acknowledgements:
        if type(acknowledgement) is not tuple or len(acknowledgement) != 2:
            return ("raise", _ACK_UNMATCHED)
        order_id, flagged = acknowledgement
        if type(order_id) is not str or type(flagged) is not str or len(flagged) != length:
            return ("raise", _ACK_UNMATCHED)
        for character in flagged:
            if character not in _LOWER_HEX:
                return ("raise", _ACK_UNMATCHED)
        bucket = requested.setdefault(order_id, [])
        if flagged not in bucket:
            bucket.append(flagged)

    rows = list(result.orders)
    matched = {}
    for order_id, wanted in requested.items():
        indexes = [index for index, row in enumerate(rows) if row.order_id == order_id]
        if len(indexes) != 1:
            return ("raise", _ACK_UNMATCHED)
        row = rows[indexes[0]]
        on_row = [
            _sha_fp(entry.message.graph_message_id, length)
            for entry in row.notes
            if _is_in01(entry)
        ]
        for flagged in wanted:
            if flagged not in on_row:
                return ("raise", _ACK_UNMATCHED)
        matched[order_id] = tuple(sorted(wanted))
        if all(fingerprint in wanted for fingerprint in on_row):
            rows[indexes[0]] = dataclasses.replace(
                row, notes=tuple(entry for entry in row.notes if not _is_in01(entry))
            )
    return ("ok", tuple(rows), matched)


def _same_items(left, right):
    """Element-wise identity of (row, decision) items: decisions unchanged."""

    return len(left) == len(right) and all(
        a[0] is b[0] and a[1] is b[1] for a, b in zip(left, right)
    )


def _run_order_cases(cases, order_fn):
    """Every disagreement in order is a leak: there is no fail-closed order."""

    leaks = []
    for planned in cases:
        expected = _oracle_order(planned)
        actual = tuple(order_fn(planned))
        if not _same_items(expected, actual):
            leaks.append((planned, expected, actual))
    return leaks, []


def _run_select_cases(cases, select_fn):
    """leak: the code keeps an unnamed row, changes a decision or runs where
    the oracle stops; strand: it stops or drops a named row instead."""

    leaks = []
    strands = []
    for planned, order_filter in cases:
        expected = _oracle_select(planned, order_filter)
        try:
            actual = ("rows", tuple(select_fn(planned, order_filter)))
        except RunFailure as failure:
            actual = ("raise", failure.reason.value)
        if expected[0] == "raise" and actual == expected:
            continue
        if expected[0] == "rows" and actual[0] == "rows" and _same_items(expected[1], actual[1]):
            continue
        dropped_only = (
            expected[0] == "rows"
            and actual[0] == "rows"
            and all(
                any(a[0] is e[0] and a[1] is e[1] for e in expected[1]) for a in actual[1]
            )
        )
        if (expected[0] == "rows" and actual[0] == "raise") or dropped_only:
            strands.append(((planned, order_filter), expected, actual))
        else:
            leaks.append(((planned, order_filter), expected, actual))
    return leaks, strands


def _run_exit_cases(cases, exit_fn, result_fn):
    """leak: the code reports success where the oracle reports a failure (or
    the two words disagree with the code); strand: the reverse."""

    leaks = []
    strands = []
    for statuses, drop_folder_failed in cases:
        expected = _oracle_exit(statuses, drop_folder_failed)
        actual = (
            exit_fn(list(statuses), drop_folder_failed=drop_folder_failed),
            result_fn(list(statuses), drop_folder_failed=drop_folder_failed),
        )
        if actual == expected:
            continue
        if actual[0] == 1 and expected[0] == 0:
            strands.append(((statuses, drop_folder_failed), expected, actual))
        else:
            leaks.append(((statuses, drop_folder_failed), expected, actual))
    return leaks, strands


_RESULT_FIELDS = (
    "reference_time",
    "expiry_margin",
    "link_retention",
    "messages_scanned",
    "informational",
    "allowlisted_unrecognised_subject",
)
_ROW_FIELDS = (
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
)


def _note_ids(row):
    return [id(entry) for entry in row.notes]


def _ack_agrees(result, expected, actual_result, actual_matched):
    if any(getattr(result, name) is not getattr(actual_result, name) for name in _RESULT_FIELDS):
        return False
    if len(expected[1]) != len(actual_result.orders):
        return False
    for want, got in zip(expected[1], actual_result.orders):
        # Identity, not ==: a str lookalike note compares equal to the enum.
        if any(getattr(want, name) is not getattr(got, name) for name in _ROW_FIELDS):
            return False
        if _note_ids(want) != _note_ids(got):
            return False
    return dict(actual_matched) == expected[2]


def _run_ack_cases(cases, ack_fn):
    """leak: the code clears more than the oracle (or accepts a flag the
    oracle refuses, or differs any other way); strand: the code refuses a
    flag the oracle accepts, or keeps a hold the oracle clears."""

    leaks = []
    strands = []
    for case in cases:
        result, acknowledgements, length = case
        expected = _oracle_acknowledge(result, acknowledgements, length)
        try:
            actual_result, actual_matched = ack_fn(
                result, acknowledgements, fingerprint_hex_chars=length
            )
            actual = "ok"
        except RunFailure as failure:
            actual = ("raise", failure.reason.value)
        if expected[0] == "raise":
            if actual != expected:
                leaks.append((case, expected, actual))
            continue
        if actual != "ok":
            strands.append((case, expected, actual))
            continue
        if _ack_agrees(result, expected, actual_result, actual_matched):
            continue
        kept_more = len(expected[1]) == len(actual_result.orders) and all(
            set(_note_ids(want)) <= set(_note_ids(got))
            for want, got in zip(expected[1], actual_result.orders)
        )
        if kept_more:
            strands.append((case, expected, (actual_result, actual_matched)))
        else:
            leaks.append((case, expected, (actual_result, actual_matched)))
    return leaks, strands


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


# Weighted toward the two processable statuses so every acting family is
# drawn often; impostors and report-only statuses still appear.
_FUZZ_STATUSES = (
    (OrderStatus.DOWNLOADABLE,) * 5
    + (OrderStatus.EXPIRED,) * 5
    + (OrderStatus.NO_READY_NOTIFICATION, OrderStatus.ORDER_ISSUE)
    + ("downloadable", "expired", "order_issue", None)
)
_FUZZ_FALLBACKS = (False,) * 12 + (True, True, None, 0)
_FUZZ_LOCALS = STRUCTURED_LOCALS + ("ok_equal", "ok_supplied")
_ID_POOL = tuple(f"FZ{index:04d}" for index in range(40))


def _fuzz_entry(rng, index):
    roll = rng.random()
    graph_id = f"graph-id-fuzz-note-{index}"
    if roll < 0.90:
        # Weight the two notes the decision treats specially.
        note = rng.choice(
            ALL_NOTES
            + (InventoryNote.EARLIER_ORDER_ISSUE,) * 12
            + (InventoryNote.NEWER_UNAUTHENTICATED_MESSAGE,) * 4
        )
        return _note(note, graph_id)
    if roll < 0.96:
        # A lookalike: a plain str equal to a real note's value.
        return _note(rng.choice(ALL_NOTES).value, graph_id)
    return rng.choice(ALL_NOTES).value  # not a MessageNote at all


def _fuzz_decide_case(rng):
    order_id = rng.choice(_ID_POOL)
    selected = rng.random() < 0.92
    anomaly_count = rng.choice((0, 0, 0, 0, 0, 0, 1, 2))
    anomalies = tuple(
        _note(rng.choice(ALL_NOTES), f"graph-id-fuzz-anomaly-{index}")
        for index in range(anomaly_count)
    )
    if rng.random() < 0.03:
        anomalies = list(anomalies)  # not a tuple: never trusted
    notes = tuple(_fuzz_entry(rng, index) for index in range(rng.choice((0, 0, 0, 1, 1, 2, 3, 4))))
    if rng.random() < 0.03:
        notes = list(notes)
    row = _row(
        order_id,
        status=rng.choice(_FUZZ_STATUSES),
        selected=selected,
        expires=EXPIRES if rng.random() < 0.92 else None,
        fallback=rng.choice(_FUZZ_FALLBACKS),
        anomalies=anomalies,
        notes=notes,
    )
    fp_selected = _sha_fp(f"graph-id-{order_id}") if selected else None
    roll = rng.random()
    if roll < 0.05:
        fp_selected = None
    elif roll < 0.10:
        fp_selected = _sha_fp(f"graph-id-{rng.choice(_ID_POOL)}")
    local = _local(rng.choice(_FUZZ_LOCALS), order_id)
    return (row, fp_selected, local, rng.random() < 0.5, rng.random() < 0.5)


def _fuzz_decide_cases():
    rng = random.Random(SEED)
    return [_fuzz_decide_case(rng) for _ in range(CASE_COUNT)]


_EXPIRY_POOL = (EXPIRES - timedelta(days=2), EXPIRES - timedelta(hours=5), EXPIRES)
_LOADABLE_ACTIONS = tuple(PlannedAction)
_NO_OP_ACTIONS = tuple(
    action for action in PlannedAction if action.value not in _LOADING_ACTION_VALUES
)


def _planned_item(rng, order_id):
    status = rng.choice(tuple(OrderStatus))
    processable = status.value in _PROCESSABLE
    expires = rng.choice(_EXPIRY_POOL) if processable or rng.random() < 0.5 else None
    row = _row(
        order_id,
        status=status,
        selected=processable,
        expires=expires,
        fallback=False,
        anomalies=(),
        notes=(),
    )
    action = rng.choice(_LOADABLE_ACTIONS if processable else _NO_OP_ACTIONS)
    return (row, Decision(action, None))


def _planned(rng):
    order_ids = rng.sample(_ID_POOL, rng.randint(0, 9))
    return tuple(_planned_item(rng, order_id) for order_id in order_ids)


def _order_cases():
    rng = random.Random(SEED + 1)
    return [_planned(rng) for _ in range(CASE_COUNT)]


def _select_cases():
    rng = random.Random(SEED + 2)
    cases = []
    for _ in range(CASE_COUNT):
        planned = _planned(rng)
        scanned = [row.order_id for row, _ in planned]
        named = set(rng.sample(scanned, rng.randint(0, len(scanned))))
        if rng.random() < 0.15:
            named.add(rng.choice(_ID_POOL))  # may or may not be in the scan
        if rng.random() < 0.05 and scanned:
            named.add(rng.choice(scanned).lower())
        cases.append((planned, frozenset(named)))
    return cases


def _exit_cases():
    members = tuple(OrderRunStatus)
    cases = []
    for size in range(len(members) + 1):
        for subset in itertools.combinations(members, size):
            for drop_folder_failed in (False, True):
                cases.append((subset, drop_folder_failed))
                # Order and repetition never change the answer.
                cases.append((tuple(reversed(subset)) * 2, drop_folder_failed))
    return cases


def _ack_row(rng, order_id):
    entries = []
    for index in range(rng.choice((0, 1, 1, 2, 2, 3))):
        entries.append(
            _note(InventoryNote.NEWER_UNAUTHENTICATED_MESSAGE, f"graph-id-{order_id}-newer-{index}")
        )
    for index in range(rng.choice((0, 0, 1, 2))):
        entries.append(_note(rng.choice(ALL_NOTES), f"graph-id-{order_id}-other-{index}"))
    if rng.random() < 0.1:
        entries.append(
            _note(_IN01_NOTE_VALUE, f"graph-id-{order_id}-lookalike")  # str lookalike
        )
    if rng.random() < 0.05 and entries:
        entries.append(entries[0])  # the same flagged message noted twice
    rng.shuffle(entries)
    return _row(
        order_id,
        status=rng.choice(tuple(OrderStatus)),
        selected=True,
        expires=EXPIRES,
        fallback=False,
        anomalies=(),
        notes=tuple(entries),
    )


def _inventory_result(rows):
    return InventoryResult(
        reference_time=RECEIVED,
        expiry_margin=timedelta(hours=2),
        link_retention=timedelta(days=14),
        messages_scanned=len(rows),
        orders=tuple(rows),
        informational=(),
        allowlisted_unrecognised_subject=0,
    )


def _ack_candidate(rng, rows, length):
    row = rng.choice(rows)
    graph_ids = [entry.message.graph_message_id for entry in row.notes if type(entry) is MessageNote]
    graph_id = rng.choice(graph_ids) if graph_ids else f"graph-id-{row.order_id}"
    full = _sha_fp(graph_id, 64)
    roll = rng.random()
    if roll < 0.55:
        return (row.order_id, full[:length])  # exact (matches only a real IN-01 note)
    if roll < 0.65:
        return (row.order_id, full[: rng.randint(8, length - 1)])  # a prefix
    if roll < 0.70:
        return (row.order_id, full[: rng.randint(length + 1, length + 4)])  # too long
    if roll < 0.78:
        other = rng.choice(rows)
        return (other.order_id, full[:length])  # possibly another order's message
    if roll < 0.83:
        return (row.order_id, _sha_fp(f"graph-id-{row.order_id}", length))  # the selected one
    if roll < 0.88:
        return (rng.choice(_ID_POOL), full[:length])  # possibly not in the scan
    if roll < 0.92:
        return (row.order_id, full[:length].upper())
    if roll < 0.96:
        return (row.order_id, full[: length - 1] + "z")
    return rng.choice(((row.order_id,), (row.order_id, None), [row.order_id, full[:length]]))


def _ack_cases():
    rng = random.Random(SEED + 3)
    cases = []
    for _ in range(CASE_COUNT):
        length = rng.choice((16, 16, 16, 12))
        rows = [_ack_row(rng, order_id) for order_id in rng.sample(_ID_POOL, rng.randint(1, 4))]
        result = _inventory_result(rows)
        # Mostly acknowledge every flagged message on one row, so the
        # all-acknowledged path (and the hold clearing) is exercised often.
        acknowledgements = []
        if rng.random() < 0.4:
            target = rng.choice(rows)
            for entry in target.notes:
                if _is_in01(entry):
                    acknowledgements.append(
                        (target.order_id, _sha_fp(entry.message.graph_message_id, length))
                    )
        acknowledgements.extend(
            _ack_candidate(rng, rows, length) for _ in range(rng.choice((0, 1, 1, 2, 3)))
        )
        if rng.random() < 0.1 and acknowledgements:
            acknowledgements.append(acknowledgements[0])
        rng.shuffle(acknowledgements)
        cases.append((result, acknowledgements, length))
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

    def test_seeded_fuzz_agrees(self):
        cases = _fuzz_decide_cases()
        self.assertEqual(CASE_COUNT, len(cases))

        leaks, strands, families = _run_decide_cases(cases, decide_action)

        self._assert_agreement(leaks, strands)
        self.assertEqual(ORACLE_FAMILIES, set(families), families)
        # Measured floor: every verdict family is drawn at least 50 times.
        self.assertGreaterEqual(min(families.values()), 50, families)


class OrderingOracleTest(_DisagreementAssertions, unittest.TestCase):
    """order_plan (D-158) and select_orders (D-157) vs the oracle."""

    def test_order_plan_agrees(self):
        cases = _order_cases()
        self.assertEqual(CASE_COUNT, len(cases))
        # The cases must contain expiry ties among downloadable loading rows.
        ties = 0
        for planned in cases:
            expiries = [
                row.link_expires_at
                for row, decision in planned
                if decision.action.value in _LOADING_ACTION_VALUES
                and _status_value(row) == "downloadable"
            ]
            ties += len(expiries) != len(set(expiries))
        self.assertGreater(ties, 100)

        leaks, strands = _run_order_cases(cases, order_plan)

        self._assert_agreement(leaks, strands)

    def test_select_orders_agrees(self):
        cases = _select_cases()
        self.assertEqual(CASE_COUNT, len(cases))
        verdicts = {_oracle_select(planned, named)[0] for planned, named in cases}
        self.assertEqual({"rows", "raise"}, verdicts)

        leaks, strands = _run_select_cases(cases, select_orders)

        self._assert_agreement(leaks, strands)


class ExitCodeOracleTest(_DisagreementAssertions, unittest.TestCase):
    """exit_code and run_result (D-164) over every subset of the statuses."""

    def test_every_status_subset_agrees(self):
        cases = _exit_cases()
        self.assertEqual(2 ** len(OrderRunStatus) * 2 * 2, len(cases))

        leaks, strands = _run_exit_cases(cases, exit_code, run_result)

        self._assert_agreement(leaks, strands)


class AcknowledgementOracleTest(_DisagreementAssertions, unittest.TestCase):
    """apply_acknowledgements (D-156, IN-01) vs the oracle."""

    def test_seeded_acknowledgements_agree(self):
        cases = _ack_cases()
        self.assertEqual(CASE_COUNT, len(cases))
        cleared = partial = refused = 0
        for result, acknowledgements, length in cases:
            expected = _oracle_acknowledge(result, acknowledgements, length)
            if expected[0] == "raise":
                refused += 1
                continue
            for before, after in zip(result.orders, expected[1]):
                flagged = [entry for entry in before.notes if _is_in01(entry)]
                if before.order_id not in expected[2] or not flagged:
                    continue
                if len(after.notes) < len(before.notes):
                    cleared += 1
                else:
                    partial += 1
        # Every branch the oracle knows is exercised many times.
        self.assertGreater(cleared, 200)
        self.assertGreater(partial, 100)
        self.assertGreater(refused, 500)

        leaks, strands = _run_ack_cases(cases, apply_acknowledgements)

        self._assert_agreement(leaks, strands)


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


def _plan_item(order_id, status, action, expires=EXPIRES):
    row = _row(
        order_id,
        status=status,
        selected=True,
        expires=expires,
        fallback=False,
        anomalies=(),
        notes=(),
    )
    return (row, Decision(PlannedAction(action), None))


class OtherOracleAnchorTest(unittest.TestCase):
    def test_d158_downloadable_soonest_first_then_expired_by_id_then_the_rest(self):
        soon = EXPIRES - timedelta(days=1)
        planned = (
            _plan_item("ZZZ999", OrderStatus.EXPIRED, "wait_for_zip"),
            _plan_item("EXP002", OrderStatus.EXPIRED, "use_supplied_zip"),
            _plan_item("DL0002", OrderStatus.DOWNLOADABLE, "download"),
            _plan_item("EXP001", OrderStatus.EXPIRED, "use_zip_on_disk"),
            _plan_item("DL0003", OrderStatus.DOWNLOADABLE, "download", soon),
            _plan_item("AAA000", OrderStatus.ORDER_ISSUE, "not_processed"),
            _plan_item("DL0001", OrderStatus.DOWNLOADABLE, "use_zip_on_disk"),
            _plan_item("DL0000", OrderStatus.DOWNLOADABLE, "skip_already_published", soon),
        )
        self.assertEqual(
            ["DL0003", "DL0001", "DL0002", "EXP001", "EXP002", "AAA000", "DL0000", "ZZZ999"],
            [row.order_id for row, _ in _oracle_order(planned)],
        )

    def test_d157_the_filter_only_removes_rows(self):
        planned = (
            _plan_item("HLD001", OrderStatus.DOWNLOADABLE, "hold_for_review"),
            _plan_item("DL0001", OrderStatus.DOWNLOADABLE, "download"),
        )
        verdict = _oracle_select(planned, frozenset({"HLD001"}))
        self.assertEqual("rows", verdict[0])
        self.assertIs(planned[0], verdict[1][0])
        self.assertEqual(1, len(verdict[1]))
        self.assertEqual(
            ("raise", "batch_order_not_in_inbox"), _oracle_select(planned, frozenset({"NOPE01"}))
        )
        self.assertEqual(("rows", planned), _oracle_select(planned, frozenset()))

    def test_d164_exit_codes_as_the_context_states_them(self):
        def status(value):
            return OrderRunStatus(value)

        for value in ("failed", "skipped_disk_space"):
            self.assertEqual(1, _oracle_exit([status(value)], False)[0], value)
        for value in (
            "waiting_for_zip",
            "held_for_review",
            "skipped_published",
            "published",
            "recognised",
            "not_processed",
        ):
            self.assertEqual((0, "completed"), _oracle_exit([status(value)], False), value)
        self.assertEqual((1, "completed_with_failures"), _oracle_exit([], True))

    def test_d156_each_newer_message_needs_its_own_acknowledgement(self):
        first = _note(InventoryNote.NEWER_UNAUTHENTICATED_MESSAGE, "graph-id-newer-1")
        second = _note(InventoryNote.NEWER_UNAUTHENTICATED_MESSAGE, "graph-id-newer-2")
        row = _anchor_row(notes=(first, second))
        result = _inventory_result([row])
        one = [("ANCH01", _sha_fp("graph-id-newer-1"))]
        verdict = _oracle_acknowledge(result, one, 16)
        self.assertEqual("ok", verdict[0])
        self.assertIs(row, verdict[1][0])
        both = one + [("ANCH01", _sha_fp("graph-id-newer-2"))]
        self.assertEqual((), _oracle_acknowledge(result, both, 16)[1][0].notes)

    def test_d156_a_stale_or_partial_flag_never_passes(self):
        row = _anchor_row(
            notes=(_note(InventoryNote.NEWER_UNAUTHENTICATED_MESSAGE, "graph-id-newer-1"),)
        )
        result = _inventory_result([row])
        for flag in (
            ("ANCH01", _sha_fp("graph-id-newer-1")[:12]),
            ("ANCH01", _sha_fp("graph-id-other")),
            ("NOPE01", _sha_fp("graph-id-newer-1")),
        ):
            self.assertEqual(
                ("raise", "batch_review_ack_unmatched"),
                _oracle_acknowledge(result, [flag], 16),
                flag,
            )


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
