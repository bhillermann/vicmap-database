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


# The shape of a real order ID observed in the live inbox (OK0VUZ, E5H4XZ,
# L8I5KJ): six characters, upper-case letters and digits. Task 3 confirms or
# corrects this against the live inbox before Plan 06-02 widens
# SUBJECT_TEMPLATES with the confirmation and order-issue templates.
_ORDER_ID_PATTERN = "[A-Z0-9]{6}"

# Only the two known ready-subject formats exist today. Plan 06-02 adds the
# operator-confirmed confirmation and order-issue templates once Task 3
# closes Research Open Question 1 -- MessageKind already declares all three
# kinds so the model is complete now.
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
