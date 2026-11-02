"""Offline S3 SigV4 presigned-URL expiry parsing.

Pure function over an already-signed, already-public query string -- no
network call, no I/O, no session, no credential. This module never verifies
or re-derives the SigV4 signature; it only reads the already-public
``X-Amz-Date``/``X-Amz-Expires`` query parameters a presigned URL already
carries in clear text, exactly the way the caller reads any other
already-public metadata.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlsplit


# AWS-documented bound on a presigned URL's lifetime (SigV4 query-string
# auth: 1..604800 seconds). Also D-96's expiry-margin ceiling.
MAX_PRESIGNED_EXPIRES_SECONDS = 604800

_AMZ_DATE = re.compile(r"[0-9]{8}T[0-9]{6}Z")
_AMZ_EXPIRES = re.compile(r"[0-9]{1,6}")


def presigned_expiry(url: str) -> datetime | None:
    """Return the presigned URL's computed expiry instant, or ``None``.

    Never raises for any ``str`` input; returns ``None`` for a non-``str``.
    Fails closed (returns ``None``, never raises) for any absent, duplicate,
    or malformed ``X-Amz-Date``/``X-Amz-Expires`` query parameter -- the
    caller (``vicmap_acquire.inventory``) treats ``None`` as "never
    downloadable, report the anomaly."
    """

    if not isinstance(url, str):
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

    date_value = date_values[0]
    if not isinstance(date_value, str) or _AMZ_DATE.fullmatch(date_value) is None:
        return None
    try:
        signed_at = datetime.strptime(date_value, "%Y%m%dT%H%M%SZ")
    except ValueError:
        return None

    expires_value = expires_values[0]
    if not isinstance(expires_value, str) or _AMZ_EXPIRES.fullmatch(expires_value) is None:
        return None
    expires_seconds = int(expires_value)
    if not (1 <= expires_seconds <= MAX_PRESIGNED_EXPIRES_SECONDS):
        return None

    return signed_at.replace(tzinfo=timezone.utc) + timedelta(seconds=expires_seconds)


def link_is_downloadable(
    expires_at: datetime | None,
    *,
    reference_time: datetime,
    margin: timedelta,
) -> bool:
    """Return True only when ``expires_at`` is at least ``margin`` past ``reference_time``.

    Returns ``False`` for ``expires_at is None`` (an unparseable or absent
    expiry, D-96's fail-closed rule). A naive ``expires_at`` raises
    ``ValueError``. Exact equality (``expires_at == reference_time +
    margin``) counts as downloadable -- D-96 says "at least."
    """

    if expires_at is None:
        return False
    if (
        not isinstance(expires_at, datetime)
        or expires_at.tzinfo is None
        or expires_at.utcoffset() is None
    ):
        raise ValueError("expires_at must be timezone-aware")
    return expires_at >= reference_time + margin
