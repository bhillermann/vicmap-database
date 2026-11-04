"""Pure authenticated-origin policy over already-retrieved MIME headers.

This module has no I/O and no imports from ``candidates``, ``download``, or
``read_mailbox`` -- dependency direction stays leaf-ward. It answers exactly
one question: does this already-retrieved MIME message carry a passing
authentication verdict, recorded by the trusted receiving mail
infrastructure, that binds it to an allowlisted sender domain?
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from email import policy as email_policy
from email.parser import BytesParser


_AUTH_METHODS = frozenset(
    {"spf", "dkim", "dmarc", "compauth", "arc", "bimi", "iprev", "dkim-atps"}
)


class OriginUnauthenticated(RuntimeError):
    """Closed authenticated-origin failure containing no source-controlled values."""

    code = "origin_unauthenticated"
    stage = "candidate"

    def __init__(self) -> None:
        super().__init__(self.code)


# D-106: the RFC 8601 authserv-id Exchange Online has stamped at the start of
# every Authentication-Results header since 2026-09-23. This is the only place
# the literal may appear in Python code; every other module imports it.
DEFAULT_TRUSTED_AUTHSERV_IDS = ("mx.microsoft.com",)

# D-110 (amends D-106): a legacy-shape header (no authserv-id segment) counts
# only for mail Graph received before this instant. Exchange Online began
# stamping the authserv-id on 2026-09-23 but kept emitting the legacy shape
# intermittently until 2026-10-06 22:30Z (measured live, 2026-11-04), so the
# cutoff sits just after the last legacy header actually seen. Mail received
# on or after it must carry only headers under a trusted authserv-id.
LEGACY_AUTHENTICATION_RESULTS_CUTOFF_UTC = datetime(2026, 10, 7, tzinfo=timezone.utc)


def _legacy_shape_allowed(received_datetime_utc: object) -> bool | None:
    """D-110: True before the cutoff, False on/after it, None when unusable.

    ``None`` (not a timezone-aware ``datetime``) makes every verdict fail
    closed, whatever header shape the message carries.
    """

    if (
        not isinstance(received_datetime_utc, datetime)
        or received_datetime_utc.tzinfo is None
        or received_datetime_utc.utcoffset() is None
    ):
        return None
    return (
        received_datetime_utc.astimezone(timezone.utc)
        < LEGACY_AUTHENTICATION_RESULTS_CUTOFF_UTC
    )


@dataclass(frozen=True)
class OriginPolicy:
    allowed_senders: tuple[str, ...]
    required_authentication_results: tuple[str, ...]
    trusted_authserv_ids: tuple[str, ...] = DEFAULT_TRUSTED_AUTHSERV_IDS


def _strip_comments(value: str) -> str:
    """Remove parenthesised comment groups, honouring nesting, no backtracking."""

    result: list[str] = []
    depth = 0
    for character in value:
        if character == "(":
            depth += 1
            continue
        if character == ")":
            if depth == 0:
                raise ValueError("unbalanced parenthesised comment")
            depth -= 1
            continue
        if depth == 0:
            result.append(character)
    if depth != 0:
        raise ValueError("unterminated parenthesised comment")
    return "".join(result)


def _is_header_ascii(value: str) -> bool:
    """True when every character is TAB or printable ASCII (0x20-0x7E).

    Resolution R3: casefold() folds U+017F to "s" and U+212A to "k", and
    str.split() splits on U+00A0, so non-ASCII header text could make
    confusable verdicts or property names match. Exchange Online emits ASCII.
    """

    return all(character == "\t" or " " <= character <= "~" for character in value)


AuthenticationResult = tuple[str, str, dict[str, str]]


def parse_authentication_results_entries(
    value: str,
) -> tuple[str | None, str | None, tuple[AuthenticationResult, ...]]:
    """Return ``(authserv_id, version, results)`` for one header value.

    The leading ``;``-segment is read as an RFC 8601 authserv-id only when it
    is one bare token plus an optional all-ASCII-digit version and holds no
    ``name=value`` token. When every token of the first segment is
    ``name=value`` the header is the legacy (pre-2026-10-07) shape and
    ``authserv_id`` / ``version`` are ``None``. Anything else raises
    ``ValueError``. The id is returned ASCII-lowercased; whether it is
    trusted is the caller's decision.

    Parenthesised comments (honouring nesting) are stripped first. In each
    result segment the one ``name=value`` token whose name is a known
    authentication method is that segment's result, and every other
    ``name=value`` token whose name contains a ``.`` is a property of *that
    result only* (review WR-03). ``results`` keeps every result in header
    order as ``(method, verdict, properties)``; a later result for the same
    method never overwrites an earlier one. A segment with no recognised
    method is ignored but does not fail the parse. A token that cannot be
    tokenized as ``name=value``, a property named twice in one result, or a
    segment that names two methods (not a valid resinfo; review iteration 2
    WR-01) raises ``ValueError``.
    """

    if not isinstance(value, str):
        raise ValueError("Authentication-Results value must be a string")
    if not _is_header_ascii(value):
        raise ValueError("Authentication-Results value must be ASCII")

    stripped = _strip_comments(value)
    segments = stripped.split(";")

    first_tokens = segments[0].split()
    if not first_tokens:
        raise ValueError("first Authentication-Results segment is empty")

    authserv_id: str | None = None
    version: str | None = None
    if all("=" in token for token in first_tokens):
        result_segments = segments
    elif not any("=" in token for token in first_tokens) and len(first_tokens) <= 2:
        authserv_id = first_tokens[0].lower()
        if len(first_tokens) == 2:
            version = first_tokens[1]
            if not version or not all(c in "0123456789" for c in version):
                raise ValueError("authserv-id version must be ASCII digits")
        result_segments = segments[1:]
    else:
        raise ValueError("first segment is neither legacy nor an authserv-id")

    results: list[AuthenticationResult] = []

    for part in result_segments:
        tokens = part.split()
        if not tokens:
            continue

        parsed_tokens: list[tuple[str, str]] = []
        for token in tokens:
            if "=" not in token:
                raise ValueError(f"token is not name=value: {token!r}")
            name, _, raw_value = token.partition("=")
            name = name.strip().lower()
            raw_value = raw_value.strip()
            if not name:
                raise ValueError("token name must be non-empty")
            parsed_tokens.append((name, raw_value))

        method: str | None = None
        verdict = ""
        properties: dict[str, str] = {}
        for name, raw_value in parsed_tokens:
            if name in _AUTH_METHODS:
                # Review iteration 2 WR-01: RFC 8601 resinfo carries exactly one
                # methodspec. A second method token is not a property of the
                # first; dropping it would let ``dkim=pass ... dkim=fail`` pass.
                if method is not None:
                    raise ValueError("one result segment names two methods")
                method = name
                verdict = raw_value.strip('"').lower()
            elif "." in name:
                if name in properties:
                    raise ValueError("a result names the same property twice")
                properties[name] = raw_value.strip('"').lower()
        if method is not None:
            results.append((method, verdict, properties))

    return authserv_id, version, tuple(results)


def parse_authentication_results_field(
    value: str,
) -> tuple[str | None, str | None, dict[str, str], dict[str, str]]:
    """Return ``(authserv_id, version, verdicts, properties)`` for one header value.

    A flattened, last-wins summary of ``parse_authentication_results_entries``
    for diagnostics only. It cannot tell which result a property belongs to,
    or that an earlier result for the same method failed, so
    ``authentication_results_pass`` never uses it (review WR-03).
    """

    authserv_id, version, results = parse_authentication_results_entries(value)
    verdicts: dict[str, str] = {}
    properties: dict[str, str] = {}
    for method, verdict, result_properties in results:
        verdicts[method] = verdict
        properties.update(result_properties)
    return authserv_id, version, verdicts, properties


def parse_authentication_results(value: str) -> tuple[dict[str, str], dict[str, str]]:
    """Return ``(verdicts, properties)`` parsed from one header value.

    Accepts both the legacy shape and the authserv-id-prefixed shape; see
    ``parse_authentication_results_field``. Diagnostic only, never the verdict.
    """

    return parse_authentication_results_field(value)[2:]


def authentication_results_pass(
    header_values: tuple[str, ...],
    *,
    from_domain: str,
    required_authentication_results: tuple[str, ...],
    trusted_authserv_ids: tuple[str, ...],
    received_datetime_utc: datetime,
) -> bool:
    """Total verdict over a whole set of Authentication-Results header values.

    True only when ``received_datetime_utc`` (Graph's received time) is
    timezone-aware, there is at least one header, and every header (a)
    parses, (b) is stamped by a trusted authserv-id at version 1 -- or, only
    for mail received before ``LEGACY_AUTHENTICATION_RESULTS_CUTOFF_UTC``,
    has the legacy shape (D-110) -- and (c) carries at least one result for
    every required method, with *every* result for a required method a
    ``pass`` (review WR-03: a later pass never masks an earlier failure).
    Each dkim result's own ``header.d`` must align with ``from_domain`` and
    each dmarc result's own ``header.from`` must equal it; a property in
    another result's segment never counts.

    A header under any other authserv-id makes the result False rather than
    being skipped (resolution R1), and so does a legacy-shape header on mail
    received on or after the cutoff. The R1 rule alone cannot stop a forged
    legacy header: an attacker chooses the legacy shape, and it would be the
    only counted header on any delivery path where Exchange added none. The
    D-110 cutoff is what closes that path for current mail. Never raises.
    """

    try:
        legacy_allowed = _legacy_shape_allowed(received_datetime_utc)
        if legacy_allowed is None:
            return False
        if not isinstance(header_values, tuple) or not header_values:
            return False
        if not all(isinstance(value, str) for value in header_values):
            return False
        if not isinstance(trusted_authserv_ids, (tuple, list)):
            return False
        trusted = {
            item
            for item in trusted_authserv_ids
            if isinstance(item, str) and _is_header_ascii(item) and item == item.lower()
        }
        required = {method.casefold() for method in required_authentication_results}

        for value in header_values:
            authserv_id, version, results = parse_authentication_results_entries(value)
            if authserv_id is None:
                if not legacy_allowed:
                    return False
            else:
                if authserv_id not in trusted:
                    return False
                if version is not None and version != "1":
                    return False

            for method in required:
                method_results = [result for result in results if result[0] == method]
                if not method_results:
                    return False
                for _, verdict, properties in method_results:
                    if verdict != "pass":
                        return False
                    if method == "dkim":
                        header_d = properties.get("header.d")
                        if not header_d or not _domain_aligned(from_domain, header_d):
                            return False
                    if method == "dmarc":
                        header_from = properties.get("header.from")
                        if not header_from or header_from != from_domain:
                            return False
        return True
    except Exception:
        return False


def _domain_aligned(domain: str, header_d: str) -> bool:
    """Return True only when ``header_d`` names ``domain`` or a parent of it.

    Matches on label boundaries only: a substring suffix that does not fall
    on a ``.``-delimited boundary must not align (``evilmaps.vic.gov.au``
    must never align with ``maps.vic.gov.au``-suffixed domains it merely
    shares trailing characters with).
    """

    return domain == header_d or domain.endswith("." + header_d)


def _raw_authentication_results(mime_content: bytes) -> tuple[str, ...]:
    """Return every Authentication-Results value exactly as it is on the wire.

    Review WR-01: ``email.policy.default`` RFC 2047-decodes header values,
    even inside a token, so a sender-chosen value that Exchange reflects
    into its own trusted header (``header.d``, ``header.from``,
    ``smtp.mailfrom``, ``smtp.helo``) could decode into new ``;`` segments,
    comments or ``name=value`` tokens. RFC 8601 Authentication-Results is a
    structured field, so these values are read raw (``compat32`` never
    decodes) and a value that still holds an encoded-word marker ``=?`` is
    refused outright. A value with non-ASCII bytes comes back from
    ``compat32`` as a ``Header`` object, not a ``str``, and is refused too.
    Folding line breaks become spaces; nothing else is changed.
    """

    raw_message = BytesParser(policy=email_policy.compat32).parsebytes(
        mime_content, headersonly=True
    )
    raw_values = raw_message.get_all("Authentication-Results")
    if not raw_values:
        raise ValueError("Authentication-Results header is required")
    header_values: list[str] = []
    for raw_value in raw_values:
        if not isinstance(raw_value, str) or "=?" in raw_value:
            raise ValueError(
                "Authentication-Results must be raw ASCII without encoded-words"
            )
        header_values.append(raw_value.replace("\r", " ").replace("\n", " "))
    return tuple(header_values)


def verify_authenticated_origin(
    mime_content: bytes,
    metadata_sender: str,
    policy: OriginPolicy,
    *,
    received_datetime_utc: datetime,
) -> str:
    """Return the authenticated ``From`` address, or raise ``OriginUnauthenticated``.

    ``received_datetime_utc`` is the message's Graph received time; it
    decides whether a legacy-shape header may count (D-110), and a missing
    or naive value fails closed. Total with respect to its inputs: any
    exception raised while parsing or evaluating the message is converted to
    ``OriginUnauthenticated`` and nothing else escapes.
    """

    try:
        if not isinstance(mime_content, bytes) or not mime_content:
            raise ValueError("mime_content must be non-empty bytes")

        message = BytesParser(policy=email_policy.default).parsebytes(mime_content)

        from_headers = message.get_all("From")
        if not from_headers or len(from_headers) != 1:
            raise ValueError("exactly one From header is required")
        addresses = from_headers[0].addresses
        if len(addresses) != 1:
            raise ValueError("exactly one From address is required")
        from_address = addresses[0].addr_spec
        if not isinstance(from_address, str) or not from_address:
            raise ValueError("From address must be a non-empty address")
        from_address_cf = from_address.casefold()

        allowed = {item.strip().casefold() for item in policy.allowed_senders}
        if from_address_cf not in allowed:
            raise ValueError("From address is not allowlisted")

        if not isinstance(metadata_sender, str):
            raise ValueError("metadata_sender must be a string")
        if metadata_sender.strip().casefold() != from_address_cf:
            raise ValueError(
                "metadata sender disagrees with the authenticated From address"
            )

        from_domain = from_address_cf.rsplit("@", 1)[-1]
        if not from_domain:
            raise ValueError("From address must include a domain")

        header_values = _raw_authentication_results(mime_content)
        if not authentication_results_pass(
            header_values,
            from_domain=from_domain,
            required_authentication_results=policy.required_authentication_results,
            trusted_authserv_ids=policy.trusted_authserv_ids,
            received_datetime_utc=received_datetime_utc,
        ):
            raise ValueError(
                "Authentication-Results did not authenticate the From domain"
            )

        return from_address
    except OriginUnauthenticated:
        raise
    except Exception:
        raise OriginUnauthenticated() from None
