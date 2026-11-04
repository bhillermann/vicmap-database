"""Pure artifact-URL policy shared by the downloader and the inventory.

One rule, two callers: ``download.validate_https_target`` refuses a transfer
with it, and ``inventory`` marks a ready link unusable with it (review
WR-06), so the inventory never calls a link ``downloadable`` that the
downloader would refuse. This module does no I/O and imports only
``urllib.parse`` -- importing it never loads ``download`` or ``requests``
(INV-06).
"""

from __future__ import annotations

from urllib.parse import SplitResult, urlsplit


def normalize_allowed_host(value: object) -> str:
    """Return one exact hostname casefolded, or raise ``ValueError``."""

    if not isinstance(value, str) or not value or value != value.strip():
        raise ValueError("allowed hosts must be exact hostnames")
    normalized = value.casefold()
    if (
        normalized.endswith(".")
        or any(character in normalized for character in "/\\@:#?[]")
        or any(character.isspace() or ord(character) < 32 for character in normalized)
    ):
        raise ValueError("allowed hosts must be exact hostnames")
    parsed = urlsplit(f"https://{normalized}/")
    if parsed.hostname != normalized or parsed.netloc != normalized:
        raise ValueError("allowed hosts must be exact hostnames")
    return normalized


def normalize_url_prefix(value: object) -> str:
    """Validate and normalize one exact HTTPS URL prefix.

    Requires an exact ``https://`` scheme, no userinfo, no query, no
    fragment, no control characters, no whitespace, a hostname that is a
    valid exact hostname by the ``normalize_allowed_host`` rules, and a
    path that starts with ``/``, contains at least one non-empty segment,
    and ends with ``/``. Returns the value with scheme and authority
    casefolded and the path left byte-exact.
    """

    if (
        not isinstance(value, str)
        or not value
        or value != value.strip()
        or any(ord(character) < 32 for character in value)
        or any(character.isspace() for character in value)
    ):
        raise ValueError("allowed_url_prefixes entries must be safe scalar strings")
    if value[:8].casefold() != "https://":
        raise ValueError("allowed_url_prefixes entries must use https")

    parsed = urlsplit(value)
    if (
        parsed.scheme.casefold() != "https"
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError(
            "allowed_url_prefixes entries must be a bare https authority and path"
        )

    hostname = parsed.hostname
    if hostname is None or parsed.netloc.casefold() != hostname.casefold():
        raise ValueError(
            "allowed_url_prefixes entries must name an exact host with no port"
        )
    normalized_host = normalize_allowed_host(hostname)

    path = parsed.path
    segments = [segment for segment in path.split("/") if segment]
    if not path.startswith("/") or not path.endswith("/") or not segments:
        raise ValueError(
            "allowed_url_prefixes path must be a non-root directory prefix"
        )

    return f"https://{normalized_host}{path}"


def allowed_https_target(
    url: object, allowed_hosts: tuple[str, ...], allowed_url_prefixes: tuple[str, ...]
) -> SplitResult | None:
    """Return the parsed target when ``url`` meets the policy, else ``None``.

    The URL must be a clean ``https`` URL on an allowed host, with no
    userinfo, no port other than 443, no fragment, and a path under one of
    the normalized ``allowed_url_prefixes``. Never raises for any ``url``.
    A policy entry that is not a ``str`` does raise (``AttributeError`` or
    ``TypeError``), as the old ``download.validate_https_target`` did, so
    callers pass the normalized tuples from ``normalize_allowed_host`` and
    ``normalize_url_prefix``.
    """

    try:
        if (
            not isinstance(url, str)
            or not url
            or url != url.strip()
            or any(ord(character) < 32 for character in url)
        ):
            return None
        target = urlsplit(url)
        port = target.port
        hostname = target.hostname
    except (TypeError, ValueError):
        return None

    allowed = {host.casefold() for host in allowed_hosts}
    authority = target.netloc.casefold()
    normalized_hostname = hostname.casefold() if hostname else ""
    permitted_authorities = {normalized_hostname, f"{normalized_hostname}:443"}
    if (
        target.scheme.casefold() != "https"
        or not hostname
        or normalized_hostname not in allowed
        or target.username is not None
        or target.password is not None
        or port not in (None, 443)
        or authority not in permitted_authorities
        or not target.path.startswith("/")
        or bool(target.fragment)
    ):
        return None

    normalized_target = f"{target.scheme.casefold()}://{normalized_hostname}{target.path}"
    if not any(
        normalized_target.startswith(prefix) for prefix in allowed_url_prefixes
    ):
        return None

    return target
