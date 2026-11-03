"""Offline, age-based link expiry (D-107) with SigV4 query tightening.

The 06-01 live tracer refuted the premise that DataShare links are presigned:
every real link-bearing row is an unsigned S3 object URL with no query
parameters. D-107 therefore estimates a link's expiry from the age of the
message that carried it: ``received_at + retention``. Signed ``X-Amz-*``
parameters, if a link ever carries them, can only tighten that window.

Everything here is a pure function over text and datetimes -- no network
call, no I/O, no session, no credential. This module never verifies or
re-derives a SigV4 signature; it only reads the already-public
``X-Amz-Date``/``X-Amz-Expires`` query parameters a presigned URL carries in
clear text. A HEAD or GET probe is deliberately impossible here (T-06-09).
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlsplit


# AWS-documented bound on a presigned URL's lifetime (SigV4 query-string
# auth: 1..604800 seconds). Also D-96's expiry-margin ceiling.
MAX_PRESIGNED_EXPIRES_SECONDS = 604800

_AMZ_DATE = re.compile(r"([0-9]{4})([0-9]{2})([0-9]{2})T([0-9]{2})([0-9]{2})([0-9]{2})Z")
_AMZ_EXPIRES = re.compile(r"[0-9]{1,6}")


def _is_printable_ascii(text: str) -> bool:
    """True only when every character lies in 0x21-0x7E.

    ``urllib.parse.urlsplit`` silently deletes tab, CR and LF anywhere in its
    input, so a URL is checked here, before parsing, rather than after.
    """

    return all(0x21 <= ord(character) <= 0x7E for character in text)


def presigned_expiry(url: str) -> datetime | None:
    """Return the presigned URL's computed expiry instant, or ``None``.

    Total: never raises for any input. Returns ``None`` for a non-``str``,
    for any character outside printable ASCII (0x21-0x7E), and for any
    absent, duplicate or malformed ``X-Amz-Date``/``X-Amz-Expires`` query
    parameter. Names are matched exactly (case-sensitive), each must occur
    exactly once, ``X-Amz-Expires`` must be 1..604800 ASCII digits, and the
    date must be a real calendar instant. Parameter order is irrelevant.

    This is the tightening input to :func:`estimated_link_expiry`; ``None``
    there means "never downloadable".
    """

    if not isinstance(url, str) or not _is_printable_ascii(url):
        return None

    try:
        query = urlsplit(url).query
    except ValueError:
        return None

    parsed = parse_qs(query, keep_blank_values=True)

    date_values = parsed.get("X-Amz-Date")
    if date_values is None or len(date_values) != 1:
        return None
    expires_values = parsed.get("X-Amz-Expires")
    if expires_values is None or len(expires_values) != 1:
        return None

    date_match = _AMZ_DATE.fullmatch(date_values[0])
    if date_match is None:
        return None
    expires_value = expires_values[0]
    if _AMZ_EXPIRES.fullmatch(expires_value) is None:
        return None
    expires_seconds = int(expires_value)
    if not (1 <= expires_seconds <= MAX_PRESIGNED_EXPIRES_SECONDS):
        return None

    year, month, day, hour, minute, second = (int(part) for part in date_match.groups())
    try:
        signed_at = datetime(
            year, month, day, hour, minute, second, tzinfo=timezone.utc
        )
        return signed_at + timedelta(seconds=expires_seconds)
    except (ValueError, OverflowError):
        return None


def estimated_link_expiry(
    received_at: datetime,
    url: str,
    *,
    retention: timedelta,
) -> datetime | None:
    """Estimate when a ready-mail link stops working (D-107). Offline.

    The rule: ``received_at`` (as UTC) plus ``retention``. A link whose query
    string (between the first ``?`` and the first ``#``) is empty carries no
    signed constraint -- the real DataShare shape -- and gets exactly that
    estimate. A link with a non-empty query must be a well-formed SigV4 query
    (:func:`presigned_expiry`); the result is then the *earlier* of the
    estimate and the signed expiry, so a signed parameter can only tighten the
    window and never extend it.

    ``None`` means "never downloadable, report ``link_expiry_unparseable``".
    It is returned for a non-``str`` url, any character outside printable
    ASCII, a non-empty query that is not a well-formed SigV4 query (an
    unfamiliar parameter might encode an expiry we cannot read), and any sum
    beyond ``datetime``'s range.

    Raises ``ValueError`` for a naive ``received_at`` or a ``retention`` that
    is not a positive ``timedelta``: those are caller-contract violations, not
    mail content.
    """

    if (
        not isinstance(received_at, datetime)
        or received_at.tzinfo is None
        or received_at.utcoffset() is None
    ):
        raise ValueError("received_at must be timezone-aware")
    if not isinstance(retention, timedelta) or retention <= timedelta(0):
        raise ValueError("retention must be a positive timedelta")

    if not isinstance(url, str) or not _is_printable_ascii(url):
        return None

    try:
        base = received_at.astimezone(timezone.utc) + retention
    except (OverflowError, ValueError):
        return None

    try:
        query = urlsplit(url).query
    except ValueError:
        return None
    if query == "":
        return base

    signed = presigned_expiry(url)
    if signed is None:
        return None
    return min(base, signed)


def link_is_downloadable(
    expires_at: datetime | None,
    *,
    reference_time: datetime,
    margin: timedelta,
) -> bool:
    """Return True only when ``expires_at`` is at least ``margin`` past ``reference_time``.

    Returns ``False`` for ``expires_at is None`` (an unparseable or absent
    expiry, D-96's fail-closed rule). A naive ``expires_at`` or
    ``reference_time`` raises ``ValueError``. Exact equality
    (``expires_at == reference_time + margin``) counts as downloadable --
    D-96 says "at least."
    """

    if expires_at is None:
        return False
    if (
        not isinstance(expires_at, datetime)
        or expires_at.tzinfo is None
        or expires_at.utcoffset() is None
    ):
        raise ValueError("expires_at must be timezone-aware")
    if (
        not isinstance(reference_time, datetime)
        or reference_time.tzinfo is None
        or reference_time.utcoffset() is None
    ):
        raise ValueError("reference_time must be timezone-aware")
    return expires_at >= reference_time + margin
