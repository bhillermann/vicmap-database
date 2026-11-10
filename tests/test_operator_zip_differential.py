"""Differential test: the operator-zip accept/refuse decision vs an independent oracle.

CRITICAL PROPERTY OF THIS FILE (state it here so a future refactor does not
casually undo it): the oracle below (`_oracle` and `_oracle_order_id`) MUST
stay independent of `vicmap_acquire.operator_zip`. It re-derives the ZIP-03
decision from the Phase 8 CONTEXT text alone, with its OWN code:

* D-142 / D-105: the file name is exactly ``Order_<ID>.zip`` with a
  six-character ``[A-Z0-9]`` ID. The oracle checks it by length, slicing and
  membership in a literal 36-character ASCII alphabet. It uses no ``re``, no
  ``str.isalnum``/``isupper``/``isdigit`` and no case folding.
* D-142: with ``--file``, the requested order ID must equal the file name's ID.
* D-140: only an ``expired`` row is eligible; ``downloadable``,
  ``no_ready_notification``, ``order_issue`` and an absent order each refuse
  with their own reason. Statuses and notes are judged by
  ``type(x) is OrderStatus`` / ``type(x) is InventoryNote`` and their
  ``.value`` strings against literal string tables, so a plain ``str`` that
  merely compares equal to an enum member is not trusted.
* D-149: accept only with a selected message, a link expiry, no anomalies,
  and notes drawn only from the allowlist ``{"earlier_order_issue"}``.
* D-150: a ``newer_unauthenticated_message`` note refuses with its own reason
  (when nothing else already demands review).

If this file ever imports ``parse_zip_filename``, ``zip_name_refusal``,
``ALLOWED_EXPIRED_NOTES``, ``subjects._ORDER_ID_PATTERN`` or any other parsing
or decision helper -- even for deduplication -- it proves nothing anymore.
Do not make that refactor. ``ImportIndependenceTest`` enforces it via ``ast``
inspection of this module's own source.

Disagreement accounting, with ``decide`` as the subject:

* leak: ``decide`` accepts where the oracle refuses, or the two verdicts differ
  in any other way (reason, order_id, archive flags, carried ready message).
  This is the security-relevant direction and must be zero.
* strand: ``decide`` refuses where the oracle accepts. The fail-closed
  direction; bounded by ``STRAND_BASELINE``.

``_run_cases`` takes the decide callable as a parameter so a scratch script
can run weakened mutants through the very same cases (D-148).
"""

from __future__ import annotations

import ast
import contextlib
import hashlib
import io
import itertools
import json
import random
import shutil
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from pathlib import Path

import ingest_zip
import run_baseline
from vicmap_acquire.graph import MessageMetadata
from vicmap_acquire.inventory import (
    InventoryNote,
    MessageNote,
    MessageRef,
    OrderInventory,
    OrderStatus,
)
from vicmap_acquire.operator_zip import decide

SEED = 20261110
CASE_COUNT = 5000
STRAND_BASELINE = 0

_ALLOWED_OPERATOR_ZIP_IMPORTS = frozenset({"decide"})
_ALLOWED_INVENTORY_IMPORTS = frozenset(
    {"InventoryNote", "MessageNote", "MessageRef", "OrderInventory", "OrderStatus"}
)

FAMILIES = (
    "accept",
    "zip_filename_invalid",
    "zip_order_id_mismatch",
    "zip_order_not_in_inbox",
    "zip_order_downloadable",
    "zip_order_no_ready_notification",
    "zip_order_issue",
    "zip_order_needs_review",
    "zip_order_newer_unauthenticated",
)


# ---------------------------------------------------------------------------
# Independent oracle. Never calls into vicmap_acquire.operator_zip.
# ---------------------------------------------------------------------------

_ID_ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"
_NON_EXPIRED_STATUS_REASONS = {
    "downloadable": "zip_order_downloadable",
    "no_ready_notification": "zip_order_no_ready_notification",
    "order_issue": "zip_order_issue",
}
_NOTE_ALLOWLIST = ("earlier_order_issue",)
_NOTE_OWN_REASON = "newer_unauthenticated_message"


def _oracle_order_id(filename):
    """The six-character order ID of an exact ``Order_<ID>.zip`` name, else None."""

    if not isinstance(filename, str):
        return None
    if len(filename) != 16:
        return None
    if filename[0:6] != "Order_" or filename[12:16] != ".zip":
        return None
    middle = filename[6:12]
    for character in middle:
        if character not in _ID_ALPHABET:
            return None
    return middle


def _oracle(rows, filename, requested, existing_zip, existing_sidecar):
    order_id = _oracle_order_id(filename)
    if order_id is None:
        return ("refuse", "zip_filename_invalid", None)
    if requested is not None and requested != order_id:
        return ("refuse", "zip_order_id_mismatch", order_id)

    matching = [row for row in rows if row.order_id == order_id]
    if not matching:
        return ("refuse", "zip_order_not_in_inbox", order_id)
    if len(matching) > 1:
        return ("refuse", "zip_order_needs_review", order_id)
    (row,) = matching

    status = row.status
    if type(status) is not OrderStatus:
        return ("refuse", "zip_order_needs_review", order_id)
    if status.value in _NON_EXPIRED_STATUS_REASONS:
        return ("refuse", _NON_EXPIRED_STATUS_REASONS[status.value], order_id)
    if status.value != "expired":
        return ("refuse", "zip_order_needs_review", order_id)

    if row.selected_message is None or row.link_expires_at is None:
        return ("refuse", "zip_order_needs_review", order_id)
    if len(row.anomalies) != 0:
        return ("refuse", "zip_order_needs_review", order_id)
    own_reason = False
    for entry in row.notes:
        note = entry.note
        if type(note) is not InventoryNote:
            return ("refuse", "zip_order_needs_review", order_id)
        if note.value == _NOTE_OWN_REASON:
            own_reason = True
        elif note.value not in _NOTE_ALLOWLIST:
            return ("refuse", "zip_order_needs_review", order_id)
    if own_reason:
        return ("refuse", "zip_order_newer_unauthenticated", order_id)
    return (
        "accept",
        order_id,
        existing_zip,
        existing_sidecar,
        row.selected_message.graph_message_id,
    )


# ---------------------------------------------------------------------------
# Comparison. The decide callable is a parameter so scratch mutants run
# through identical cases.
# ---------------------------------------------------------------------------


def _verdict(result):
    reason = getattr(result, "reason", None)
    if reason is not None:
        return ("refuse", reason.value, result.order_id)
    return (
        "accept",
        result.order_id,
        result.archive_zip,
        result.archive_sidecar,
        # getattr: a weakened decide may carry no ready message at all.
        getattr(result.ready_message, "graph_message_id", None),
    )


def _family(verdict) -> str:
    return "accept" if verdict[0] == "accept" else verdict[1]


def _run_cases(cases, decide_fn):
    """Return ``(leaks, strands, families)`` for ``decide_fn`` over ``cases``.

    Each case is ``(rows, filename, requested, existing_zip, existing_sidecar)``.
    ``families`` counts the oracle's verdict family per case.
    """

    leaks = []
    strands = []
    families: dict[str, int] = {}
    for case in cases:
        rows, filename, requested, existing_zip, existing_sidecar = case
        expected = _oracle(rows, filename, requested, existing_zip, existing_sidecar)
        family = _family(expected)
        families[family] = families.get(family, 0) + 1
        actual = _verdict(
            decide_fn(
                rows,
                filename=filename,
                requested_order_id=requested,
                existing_zip=existing_zip,
                existing_sidecar=existing_sidecar,
            )
        )
        if actual == expected:
            continue
        if actual[0] == "refuse" and expected[0] == "accept":
            strands.append((case, expected, actual))
        else:
            leaks.append((case, expected, actual))
    return leaks, strands, families


# ---------------------------------------------------------------------------
# Case construction.
# ---------------------------------------------------------------------------

BASE_TIME = datetime(2026, 8, 19, 0, 5, tzinfo=timezone.utc)
LINK_EXPIRES = datetime(2026, 9, 3, 0, 5, tzinfo=timezone.utc)
VALID_NAME = "Order_93UG5K.zip"
VALID_ID = "93UG5K"
OTHER_ID = "AB12CD"
ALL_NOTES = tuple(InventoryNote)

ADVERSARIAL_FILENAMES = (
    "Order_93UG5K.zip",
    "order_93UG5K.zip",
    "ORDER_93UG5K.zip",
    "Order_93ug5k.zip",
    "Order_93UG5K.ZIP",
    "Order_93UG5K.Zip",
    "Order_93UG5K.zip\n",
    "Order_93UG5K.zip ",
    " Order_93UG5K.zip",
    "Order_93UG5K (1).zip",
    "Order_93UG5.zip",
    "Order_93UG5K7.zip",
    "Order_９３UG5K.zip",  # fullwidth digits
    "Order_٩٣UG5K.zip",  # Arabic-Indic digits
    "Order_93UG5K.zip",  # KELVIN SIGN, which IGNORECASE folds to k/K
    "Order_93UG5K.zip.zip",
    "Order-93UG5K.zip",
    "Order_93UG5K",
    "",
    "Order_93UG5K/.zip",
    "Order_93 G5K.zip",
    "Order_93UG5K.zi",
    "Order__93UG5K.zip",
    "Order_93UG5K\n.zip",
    "Order_93UG5Kzip",
)


def _ref(graph_id: str, offset_days: int = 0) -> MessageRef:
    return MessageRef(
        graph_message_id=graph_id,
        received_datetime_utc=BASE_TIME + timedelta(days=offset_days),
        sender="noreply@datashare.maps.vic.gov.au",
    )


SELECTED = _ref("graph-selected", 0)
NOTE_REFS = tuple(_ref(f"graph-note-{index}", index - 4) for index in range(8))


def _row(
    order_id: str = VALID_ID,
    status=OrderStatus.EXPIRED,
    selected=SELECTED,
    expires=LINK_EXPIRES,
    anomalies=(),
    notes=(),
):
    return OrderInventory(
        order_id=order_id,
        status=status,
        selected_message=selected,
        link_expires_at=expires,
        fallback_used=False,
        anomalies=tuple(anomalies),
        notes=tuple(notes),
        ready_count=1,
        confirmation_count=0,
        order_issue_count=0,
        evidence_message=selected if selected is not None else NOTE_REFS[0],
    )


def _placements():
    """Every note value placed in ``anomalies`` or ``notes``: 16 placements."""

    return [
        (where, index, note)
        for index, note in enumerate(ALL_NOTES)
        for where in ("anomalies", "notes")
    ]


def _note_sets():
    """Empty, every single placement and every pair: 1 + 16 + 120 = 137."""

    placements = _placements()
    sets = [()]
    sets.extend((placement,) for placement in placements)
    sets.extend(itertools.combinations(placements, 2))
    return sets


def _split(note_set):
    anomalies, notes = [], []
    for where, index, note in note_set:
        entry = MessageNote(note=note, message=NOTE_REFS[index])
        (anomalies if where == "anomalies" else notes).append(entry)
    return anomalies, notes


STATUSES = (
    OrderStatus.DOWNLOADABLE,
    OrderStatus.EXPIRED,
    OrderStatus.NO_READY_NOTIFICATION,
    OrderStatus.ORDER_ISSUE,
    "expired",
    None,
)


def _structured_cases():
    cases = []
    counter = 0
    for status in STATUSES:
        for selected in (SELECTED, None):
            for expires in (LINK_EXPIRES, None):
                for note_set in _note_sets():
                    anomalies, notes = _split(note_set)
                    row = _row(
                        status=status,
                        selected=selected,
                        expires=expires,
                        anomalies=anomalies,
                        notes=notes,
                    )
                    existing_zip = bool(counter & 1)
                    existing_sidecar = bool(counter & 2)
                    counter += 1
                    cases.append(((row,), VALID_NAME, None, existing_zip, existing_sidecar))
    return cases


def _filename_cases():
    clean = (_row(),)
    requested_values = (None, VALID_ID, OTHER_ID, VALID_ID.lower(), VALID_ID + " ")
    return [
        (clean, name, requested, False, False)
        for name in ADVERSARIAL_FILENAMES
        for requested in requested_values
    ]


def _edge_cases():
    plain_note = MessageNote(note="earlier_order_issue", message=NOTE_REFS[5])
    return [
        ((), VALID_NAME, None, False, False),
        ((_row(order_id=OTHER_ID),), VALID_NAME, None, False, False),
        ((_row(), _row()), VALID_NAME, None, False, False),
        ((_row(), _row(order_id=OTHER_ID)), VALID_NAME, VALID_ID, True, True),
        ((_row(notes=[plain_note]),), VALID_NAME, None, False, False),
        ((_row(status="downloadable"),), VALID_NAME, None, False, False),
        ((_row(status="EXPIRED"),), VALID_NAME, None, False, False),
        ((_row(),), b"Order_93UG5K.zip", None, False, False),
        ((_row(),), None, None, False, False),
        ((_row(),), Path(VALID_NAME), None, False, False),
        # D-137: the existing-artifact flags pass through on every accept.
        ((_row(),), VALID_NAME, VALID_ID, True, False),
        ((_row(),), VALID_NAME, VALID_ID, False, True),
        ((_row(),), VALID_NAME, None, True, True),
    ]


class _DisagreementAssertions:
    def _assert_agreement(self, leaks, strands, families):
        self.assertEqual(
            [],
            leaks[:1],
            f"leak-direction disagreements: {len(leaks)}; first offender above "
            "(case, oracle verdict, decide verdict)",
        )
        self.assertLessEqual(
            len(strands),
            STRAND_BASELINE,
            f"strand-direction disagreements: {len(strands)}; first: {strands[:1]!r}",
        )
        for family in FAMILIES:
            with self.subTest(family=family):
                self.assertGreaterEqual(
                    families.get(family, 0), 1, f"verdict family never produced: {families!r}"
                )
        self.assertEqual(set(FAMILIES), set(families), families)


class DecideOracleExhaustiveTest(_DisagreementAssertions, unittest.TestCase):
    """D-140/D-142/D-149/D-150 over every structured status x note placement."""

    def test_structured_enumeration_has_3288_cases(self):
        self.assertEqual(137, len(_note_sets()))
        self.assertEqual(3288, len(_structured_cases()))

    def test_decide_agrees_with_the_oracle_on_every_enumerated_case(self):
        cases = _structured_cases() + _filename_cases() + _edge_cases()

        leaks, strands, families = _run_cases(cases, decide)

        self._assert_agreement(leaks, strands, families)

    def test_the_oracle_states_the_literal_spec_on_anchor_cases(self):
        # Anchors written as literals, so a drifting oracle cannot silently
        # agree with a drifting implementation.
        clean = (_row(),)
        self.assertEqual(
            ("accept", VALID_ID, True, False, "graph-selected"),
            _oracle(clean, VALID_NAME, VALID_ID, True, False),
        )
        issue = MessageNote(note=InventoryNote.EARLIER_ORDER_ISSUE, message=NOTE_REFS[0])
        self.assertEqual("accept", _oracle((_row(notes=[issue]),), VALID_NAME, None, False, False)[0])
        newer = MessageNote(
            note=InventoryNote.NEWER_UNAUTHENTICATED_MESSAGE, message=NOTE_REFS[7]
        )
        self.assertEqual(
            ("refuse", "zip_order_newer_unauthenticated", VALID_ID),
            _oracle((_row(notes=[issue, newer]),), VALID_NAME, None, False, False),
        )
        tolerated = MessageNote(note=InventoryNote.ORDER_ID_MISMATCH, message=SELECTED)
        self.assertEqual(
            ("refuse", "zip_order_needs_review", VALID_ID),
            _oracle((_row(notes=[newer, tolerated]),), VALID_NAME, None, False, False),
        )
        self.assertEqual(
            ("refuse", "zip_filename_invalid", None),
            _oracle(clean, "Order_93UG5K.zip\n", None, False, False),
        )
        self.assertEqual(
            ("refuse", "zip_order_id_mismatch", VALID_ID),
            _oracle(clean, VALID_NAME, "93ug5k", False, False),
        )


# ---------------------------------------------------------------------------
# Seeded fuzz.
# ---------------------------------------------------------------------------

_ID_POOL = (VALID_ID, OTHER_ID, "TRC001", "ZZZ999")
_FUZZ_STATUSES = STATUSES + ("operator_resolved", "EXPIRED", "downloadable", 0)
_UPPER = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
_LOWER = "abcdefghijklmnopqrstuvwxyz"
_DIGITS = "0123456789"
_FULLWIDTH = "".join(chr(0xFF10 + offset) for offset in range(10))
_ARABIC_INDIC = "".join(chr(0x0660 + offset) for offset in range(10))
_FUZZ_CHARS = (_UPPER, _LOWER, _DIGITS, _FULLWIDTH, _ARABIC_INDIC, " ", "K")


def _random_name(rng: random.Random) -> str:
    prefix = rng.choice(("Order_", "order_", "ORDER_", "Order_", "Order-"))
    middle = "".join(
        rng.choice(rng.choice(_FUZZ_CHARS)) for _ in range(rng.randint(5, 7))
    )
    ending = rng.choice((".zip", ".ZIP", ".zip\n", ".zip ", ".zip"))
    return prefix + middle + ending


def _fuzz_filename(rng: random.Random) -> str:
    roll = rng.random()
    if roll < 0.55:
        return f"Order_{rng.choice(_ID_POOL)}.zip"
    if roll < 0.75:
        return rng.choice(ADVERSARIAL_FILENAMES)
    return _random_name(rng)


def _fuzz_note(rng: random.Random):
    if rng.random() < 0.08:
        value = rng.choice(("earlier_order_issue", "newer_unauthenticated_message", None))
    else:
        value = rng.choice(ALL_NOTES)
    return MessageNote(note=value, message=rng.choice(NOTE_REFS))


def _fuzz_notes(rng: random.Random, weight: float):
    if rng.random() < weight:
        return []
    return [_fuzz_note(rng) for _ in range(rng.randint(1, 3))]


def _fuzz_row(rng: random.Random, order_id: str):
    status = (
        OrderStatus.EXPIRED if rng.random() < 0.5 else rng.choice(_FUZZ_STATUSES)
    )
    if rng.random() < 0.4:
        notes = [
            MessageNote(note=InventoryNote.EARLIER_ORDER_ISSUE, message=rng.choice(NOTE_REFS))
            for _ in range(rng.randint(0, 2))
        ]
        if rng.random() < 0.3:
            notes.append(
                MessageNote(
                    note=InventoryNote.NEWER_UNAUTHENTICATED_MESSAGE,
                    message=rng.choice(NOTE_REFS),
                )
            )
    else:
        notes = _fuzz_notes(rng, 0.3)
    return _row(
        order_id=order_id,
        status=status,
        selected=rng.choice((SELECTED, SELECTED, SELECTED, None, rng.choice(NOTE_REFS))),
        expires=rng.choice((LINK_EXPIRES, LINK_EXPIRES, LINK_EXPIRES, None)),
        anomalies=_fuzz_notes(rng, 0.7),
        notes=notes,
    )


def _fuzz_case(rng: random.Random):
    filename = _fuzz_filename(rng)
    file_id = _oracle_order_id(filename) or VALID_ID
    rows = []
    for _ in range(rng.choice((0, 1, 1, 1, 1, 2, 3))):
        if rng.random() < 0.7:
            order_id = file_id
        else:
            order_id = rng.choice(_ID_POOL)
        rows.append(_fuzz_row(rng, order_id))
    rng.shuffle(rows)
    requested = rng.choice(
        (None, None, file_id, file_id, rng.choice(_ID_POOL), file_id.lower(), file_id + " ")
    )
    return (tuple(rows), filename, requested, rng.random() < 0.5, rng.random() < 0.5)


def _fuzz_cases():
    rng = random.Random(SEED)
    return [_fuzz_case(rng) for _ in range(CASE_COUNT)]


class DecideOracleFuzzTest(_DisagreementAssertions, unittest.TestCase):
    """Seeded fuzz: random rows, adversarial names, requested IDs and flags."""

    def test_decide_agrees_with_the_oracle_on_seeded_fuzz(self):
        cases = _fuzz_cases()
        self.assertEqual(CASE_COUNT, len(cases))

        leaks, strands, families = _run_cases(cases, decide)

        self._assert_agreement(leaks, strands, families)



# ---------------------------------------------------------------------------
# Real classification: inboxes go through the unchanged inventory code, then
# through ingest_zip.main. Helpers are local copies of tests/test_run_baseline.py.
# ---------------------------------------------------------------------------

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SHIPPED_CONFIG = PROJECT_ROOT / "vicmap.toml"
FIXTURE_ARCHIVE = Path(__file__).resolve().parent / "fixtures" / "Order_TRACER1.zip"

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
CONFIRMATION_SUBJECT = "Your DataShare Order {order_id} is confirmed"
ISSUE_SUBJECT = "There was an issue with your DataShare Order {order_id}"

FAMILY_ORDER = "TRC001"
FAMILY_FILENAME = f"Order_{FAMILY_ORDER}.zip"
FAMILY_CLOCK = datetime(2026, 11, 10, 0, 0, tzinfo=timezone.utc)
_DELIVERY = "https://s3.ap-southeast-2.amazonaws.com/cl-isd-prd-datashare-s3-delivery/"


def _at(month: int, day: int) -> datetime:
    return datetime(2026, month, day, 0, 5, tzinfo=timezone.utc)


def _link(order_id: str = FAMILY_ORDER, folder: str = "test") -> str:
    return f"{_DELIVERY}{folder}/Order_{order_id}.zip"


def _mime(subject: str, body: str, *, auth: str = AUTH_RESULTS_PASS) -> bytes:
    message = EmailMessage()
    message["From"] = SENDER
    message["To"] = MAILBOX
    message["Subject"] = subject
    message["Authentication-Results"] = auth
    message.set_content(body)
    return message.as_bytes()


def _entry(graph_id, subject, received, body, *, auth=AUTH_RESULTS_PASS):
    metadata = MessageMetadata(
        graph_message_id=graph_id,
        received_datetime_utc=received,
        sender=SENDER,
        subject=subject,
    )
    return metadata, _mime(subject, body, auth=auth)


def _ready(graph_id, received, *urls, order_id=FAMILY_ORDER, auth=AUTH_RESULTS_PASS):
    body = "Your order is ready.\n\n" + "".join(f"Download: {url}\n" for url in urls)
    return _entry(graph_id, READY_SUBJECT.format(order_id=order_id), received, body, auth=auth)


def _issue(graph_id, received, order_id=FAMILY_ORDER):
    return _entry(
        graph_id,
        ISSUE_SUBJECT.format(order_id=order_id),
        received,
        "There was an issue with your order.\n",
    )


def _confirmation(graph_id, received, order_id=FAMILY_ORDER):
    return _entry(
        graph_id,
        CONFIRMATION_SUBJECT.format(order_id=order_id),
        received,
        "Your order is confirmed.\n",
    )


class _FakeGraph:
    """Records every MIME fetch."""

    def __init__(self, messages):
        self._metadata = [metadata for metadata, _ in messages]
        self._mime = {metadata.graph_message_id: mime for metadata, mime in messages}
        self.fetched: list[str] = []
        self.factory_calls = 0

    def factory(self, **_kwargs):
        self.factory_calls += 1
        return self

    def iter_message_metadata(self, cutoff_utc):
        yield from self._metadata

    def get_message_mime(self, graph_message_id):
        self.fetched.append(graph_message_id)
        return self._mime[graph_message_id]


def _f1_ready():
    return _ready("g-ready-0819", _at(8, 19), _link())


# (name, inbox builder, allow_order_id_mismatch, expected family,
#  (where, note value) the real row must carry, or None)
REAL_FAMILIES = (
    ("F1_clean_expired", lambda: [_f1_ready()], False, "accept", None),
    (
        "F2_newer_ambiguous",
        lambda: [_f1_ready(), _ready("g-amb-0825", _at(8, 25), _link(), _link(folder="again"))],
        False,
        "zip_order_needs_review",
        ("anomalies", "candidate_ambiguous", "g-amb-0825"),
    ),
    (
        "F3_older_ambiguous",
        lambda: [_ready("g-amb-0818", _at(8, 18), _link(), _link(folder="again")), _f1_ready()],
        False,
        "zip_order_needs_review",
        ("anomalies", "candidate_ambiguous", "g-amb-0818"),
    ),
    (
        "F4_newer_not_allowlisted",
        lambda: [
            _f1_ready(),
            _ready(
                "g-off-0825",
                _at(8, 25),
                "https://s3.ap-southeast-2.amazonaws.com/another-bucket/test/Order_TRC001.zip",
            ),
        ],
        False,
        "zip_order_needs_review",
        ("anomalies", "link_not_allowlisted", "g-off-0825"),
    ),
    (
        "F5_newer_strict_mismatch",
        lambda: [_f1_ready(), _ready("g-mis-0825", _at(8, 25), _link("ZZZ999"))],
        False,
        "zip_order_needs_review",
        ("anomalies", "order_id_mismatch", "g-mis-0825"),
    ),
    (
        "F6_tolerated_mismatch",
        lambda: [_ready("g-tol-0819", _at(8, 19), _link("ZZZ999"))],
        True,
        "zip_order_needs_review",
        ("notes", "order_id_mismatch", "g-tol-0819"),
    ),
    (
        "F7_unparseable_expiry",
        lambda: [_ready("g-unp-1109", _at(11, 9), _link() + "?unexpected=1")],
        False,
        "zip_order_needs_review",
        ("anomalies", "link_expiry_unparseable", "g-unp-1109"),
    ),
    (
        "F8_earlier_order_issue",
        lambda: [_issue("g-issue-0818", _at(8, 18)), _f1_ready()],
        False,
        "accept",
        ("notes", "earlier_order_issue", "g-issue-0818"),
    ),
    (
        "F9_newer_unauthenticated",
        lambda: [
            _f1_ready(),
            _ready("g-dkim-0825", _at(8, 25), _link(), auth=AUTH_RESULTS_DKIM_FAIL),
        ],
        False,
        "zip_order_newer_unauthenticated",
        ("notes", "newer_unauthenticated_message", "g-dkim-0825"),
    ),
    (
        "F10_downloadable",
        lambda: [_ready("g-ready-1109", _at(11, 9), _link())],
        False,
        "zip_order_downloadable",
        None,
    ),
    (
        "F11_order_issue_newest",
        lambda: [_f1_ready(), _issue("g-issue-0820", _at(8, 20))],
        False,
        "zip_order_issue",
        None,
    ),
    (
        "F12_confirmation_only",
        lambda: [_confirmation("g-conf-0818", _at(8, 18))],
        False,
        "zip_order_no_ready_notification",
        None,
    ),
    (
        "F13_absent",
        lambda: [_ready("g-other-0819", _at(8, 19), _link("ZZZ999"), order_id="ZZZ999")],
        False,
        "zip_order_not_in_inbox",
        None,
    ),
)

_EXPECTED_STATUS = {
    "accept": "expired",
    "zip_order_needs_review": "expired",
    "zip_order_newer_unauthenticated": "expired",
    "zip_order_downloadable": "downloadable",
    "zip_order_issue": "order_issue",
    "zip_order_no_ready_notification": "no_ready_notification",
}


def _family_config_text(allow_mismatch: bool) -> str:
    shipped = SHIPPED_CONFIG.read_text(encoding="utf-8")
    for old, new in (
        ('allowed_order_ids = ["OK0VUZ"]', f'allowed_order_ids = ["{FAMILY_ORDER}"]'),
        (
            "allow_order_id_mismatch = false",
            f"allow_order_id_mismatch = {'true' if allow_mismatch else 'false'}",
        ),
    ):
        if shipped.count(old) != 1:
            raise AssertionError(f"the shipped line {old!r} is not unique")
        shipped = shipped.replace(old, new)
    return shipped


class RealClassificationFamiliesTest(unittest.TestCase):
    """D-140/D-141/D-149/D-150: real rows, the oracle and the CLI agree."""

    def _workspace(self, allow_mismatch: bool):
        config_tmp = tempfile.TemporaryDirectory()
        self.addCleanup(config_tmp.cleanup)
        source_tmp = tempfile.TemporaryDirectory()
        self.addCleanup(source_tmp.cleanup)
        root = Path(config_tmp.name)
        config_path = root / "vicmap.toml"
        config_path.write_text(_family_config_text(allow_mismatch), encoding="utf-8")
        source = Path(source_tmp.name) / FAMILY_FILENAME
        shutil.copyfile(FIXTURE_ARCHIVE, source)
        return root, config_path, source

    def _cli(self, config_path, source, inbox):
        graph = _FakeGraph(inbox)
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = ingest_zip.main(
                [
                    "--config",
                    str(config_path),
                    "--order",
                    FAMILY_ORDER,
                    "--file",
                    str(source),
                ],
                graph_factory=graph.factory,
                clock=lambda: FAMILY_CLOCK,
                environ={},
            )
        return code, stdout.getvalue(), stderr.getvalue(), graph

    def test_each_family_decides_as_the_oracle_and_the_literal_expectation(self):
        for name, build, allow_mismatch, expected, carried in REAL_FAMILIES:
            with self.subTest(family=name):
                root, config_path, source = self._workspace(allow_mismatch)
                source_bytes = source.read_bytes()

                config = run_baseline.load_inventory_config(config_path)
                scan_graph = _FakeGraph(build())
                result = run_baseline.scan_inventory(
                    config, {}, graph_factory=scan_graph.factory, clock=lambda: FAMILY_CLOCK
                )
                rows = result.orders
                oracle = _oracle(rows, FAMILY_FILENAME, FAMILY_ORDER, False, False)
                self.assertEqual(expected, _family(oracle), rows)

                trc = [row for row in rows if row.order_id == FAMILY_ORDER]
                if expected == "zip_order_not_in_inbox":
                    self.assertEqual([], trc)
                else:
                    (row,) = trc
                    self.assertIs(OrderStatus, type(row.status))
                    self.assertEqual(_EXPECTED_STATUS[expected], row.status.value)
                if carried is not None:
                    where, value, graph_id = carried
                    entries = getattr(row, where)
                    self.assertIn(
                        (value, graph_id),
                        [(e.note.value, e.message.graph_message_id) for e in entries],
                        f"{name}: the fixture no longer produces its note: {row!r}",
                    )
                if name == "F6_tolerated_mismatch":
                    self.assertEqual("g-tol-0819", row.selected_message.graph_message_id)

                code, stdout, stderr, cli_graph = self._cli(config_path, source, build())
                self.assertEqual(1, cli_graph.factory_calls)
                artifacts = root / "artifacts"
                written = (
                    sorted(p.name for p in artifacts.iterdir() if p.name.startswith("Order_"))
                    if artifacts.exists()
                    else []
                )
                if expected == "accept":
                    self.assertEqual(0, code, stderr)
                    self.assertEqual("", stderr)
                    lines = stdout.splitlines()
                    self.assertEqual(1, len(lines), lines)
                    event = json.loads(lines[0])
                    self.assertEqual("operator_zip_ingested", event["event"])
                    self.assertEqual(FAMILY_ORDER, event["order_id"])
                    self.assertEqual(("accept", FAMILY_ORDER, False, False), oracle[:4])
                    self.assertEqual(
                        hashlib.sha256(oracle[4].encode("utf-8")).hexdigest()[:16],
                        event["message_fingerprint"],
                    )
                    self.assertEqual(
                        [f"Order_{FAMILY_ORDER}.provenance.json", FAMILY_FILENAME], written
                    )
                    cli_family = "accept"
                else:
                    self.assertEqual(1, code)
                    self.assertEqual("", stdout)
                    lines = stderr.splitlines()
                    self.assertEqual(1, len(lines), lines)
                    failure = json.loads(lines[0])
                    self.assertEqual("failure", failure["event"])
                    self.assertEqual(FAMILY_ORDER, failure["order_id"])
                    self.assertEqual(("refuse", expected, FAMILY_ORDER), oracle)
                    self.assertEqual([], written)
                    cli_family = failure["reason"]
                self.assertEqual(expected, cli_family)
                self.assertEqual(source_bytes, source.read_bytes())

    def test_the_families_cover_every_decision_family_but_the_name_checks(self):
        produced = {expected for _, _, _, expected, _ in REAL_FAMILIES}
        self.assertEqual(
            set(FAMILIES) - {"zip_filename_invalid", "zip_order_id_mismatch"}, produced
        )
        self.assertEqual(13, len(REAL_FAMILIES))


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

    def test_only_decide_is_imported_from_operator_zip(self):
        self.assertEqual(
            _ALLOWED_OPERATOR_ZIP_IMPORTS,
            self._imported_from("vicmap_acquire.operator_zip"),
            "test_operator_zip_differential.py must import exactly ['decide'] from "
            "vicmap_acquire.operator_zip. Importing parse_zip_filename, "
            "zip_name_refusal or ALLOWED_EXPIRED_NOTES defeats the oracle.",
        )
        for node in ast.walk(self.tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    self.assertNotEqual("vicmap_acquire.operator_zip", alias.name)

    def test_subjects_is_never_imported(self):
        for node in ast.walk(self.tree):
            if isinstance(node, ast.ImportFrom):
                self.assertNotEqual("vicmap_acquire.subjects", node.module)
                if node.module == "vicmap_acquire":
                    self.assertNotIn("subjects", {alias.name for alias in node.names})
            if isinstance(node, ast.Import):
                for alias in node.names:
                    self.assertNotEqual("vicmap_acquire.subjects", alias.name)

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
