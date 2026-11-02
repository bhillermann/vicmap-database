"""Pure subject-line recognition for DataShare order emails.

Sibling to ``vicmap_acquire.candidates``, not a modification of it: the
frozen v0.1 ``Candidate``/``_subject_order_id`` contract stays untouched, and
the four v0.1 CLIs keep using ``_subject_order_id`` unchanged (D-99). This
module answers a different question -- "what kind of message is this, and
what order does it name" -- for *any* subject, not "does this subject
exactly match the one known template for a pre-known order ID."

Imports only stdlib: no I/O, no email parsing, no network.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import Enum


class MessageKind(str, Enum):
    READY = "ready"
    CONFIRMATION = "confirmation"
    ORDER_ISSUE = "order_issue"


@dataclass(frozen=True)
class SubjectMatch:
    kind: MessageKind
    order_id: str
    template_id: str


# The shape of a real order ID observed in the live inbox: six characters,
# upper-case letters and digits, all-letter IDs included (PFYVKJ, ZALMZM).
# Confirmed by the operator-approved 385-message survey (D-105(f)); do not add
# a digit requirement.
_ORDER_ID_PATTERN = "[A-Z0-9]{6}"

# The closed set of operator-confirmed subject templates (D-105 (a), (b), (c1),
# (c2)). Every pattern is compiled with ``re.ASCII`` so case folding can never
# reach U+212A (KELVIN SIGN) or U+017F (LONG S); the ``(?i:...)`` scope covers
# only the literal words, so the ID class stays case-sensitive; spaces are
# single literal spaces; and matching uses ``fullmatch``. ``Your verification
# code`` is deliberately absent (D-105(e)).
SUBJECT_TEMPLATES: tuple[tuple[str, MessageKind, "re.Pattern[str]"], ...] = (
    (
        "datashare_order_ready",
        MessageKind.READY,
        re.compile(
            rf"(?i:Your DataShare Order) ({_ORDER_ID_PATTERN}) (?i:is ready to download)",
            re.ASCII,
        ),
    ),
    (
        "order_hash_ready",
        MessageKind.READY,
        re.compile(
            rf"(?i:Your order) #({_ORDER_ID_PATTERN}) (?i:is ready to download)",
            re.ASCII,
        ),
    ),
    (
        "confirmation",
        MessageKind.CONFIRMATION,
        re.compile(
            rf"(?i:Your DataShare Order) ({_ORDER_ID_PATTERN}) (?i:is confirmed)",
            re.ASCII,
        ),
    ),
    (
        "order_issue",
        MessageKind.ORDER_ISSUE,
        re.compile(
            rf"(?i:There was an issue with your DataShare Order) ({_ORDER_ID_PATTERN})",
            re.ASCII,
        ),
    ),
)

# Subjects that name orders but are never deliveries (D-105(d)): the DEECA
# cancellation notice arrives from a non-allowlisted sender and names TWO
# orders. These feed the report's informational section only (D-95, INV-05).
INFORMATIONAL_REFERENCE_TEMPLATES: tuple[tuple[str, "re.Pattern[str]"], ...] = (
    (
        "deeca_cancellation",
        re.compile(
            rf"(?i:OFFICIAL: DataShare Order ID:) ({_ORDER_ID_PATTERN}) (?i:and) "
            rf"({_ORDER_ID_PATTERN}) (?i:Cancelled)",
            re.ASCII,
        ),
    ),
)


def classify_subject(subject: str) -> SubjectMatch | None:
    """Return the one matching template's classification, or ``None``.

    Returns ``None`` for a non-``str`` subject. Applies ``fullmatch`` for
    every template in ``SUBJECT_TEMPLATES``: exactly one match returns a
    ``SubjectMatch``; zero or more than one match fails closed and returns
    ``None`` -- an ambiguous subject is never silently classified.
    """

    if not isinstance(subject, str):
        return None

    matches: list[SubjectMatch] = []
    for template_id, kind, pattern in SUBJECT_TEMPLATES:
        match = pattern.fullmatch(subject)
        if match is not None:
            matches.append(
                SubjectMatch(kind=kind, order_id=match.group(1), template_id=template_id)
            )
    if len(matches) != 1:
        return None
    return matches[0]


def extract_order_references(subject: str) -> tuple[str, ...]:
    """Return the order IDs a subject names, for display only.

    The result is informational (D-95, INV-05): it must never drive
    classification or make a message a delivery. A subject may name more than
    one order (the DEECA cancellation names two, D-105(d)), so the result is a
    tuple, de-duplicated in subject order.

    1. A non-``str`` returns ``()``.
    2. A subject that ``classify_subject`` recognises returns its one ID. This
       covers an untrusted sender reusing a DataShare template.
    3. Otherwise the first ``INFORMATIONAL_REFERENCE_TEMPLATES`` ``fullmatch``
       returns its ID groups, de-duplicated preserving first occurrence.
    4. Anything else, ``Your verification code`` included, returns ``()``.
    """

    if not isinstance(subject, str):
        return ()

    match = classify_subject(subject)
    if match is not None:
        return (match.order_id,)

    for _template_id, pattern in INFORMATIONAL_REFERENCE_TEMPLATES:
        informational = pattern.fullmatch(subject)
        if informational is not None:
            return tuple(dict.fromkeys(informational.groups()))
    return ()
