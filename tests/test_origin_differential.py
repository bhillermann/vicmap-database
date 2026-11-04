"""Differential fuzz test: header-set verdict vs an independently-written oracle.

CRITICAL PROPERTY OF THIS FILE (state it here so a future refactor does not
casually undo it): the oracle below (`_oracle_pass`) MUST stay independent of
`vicmap_acquire.origin`. It re-derives every rule from the D-106 spec with its
OWN code: a manual comment-depth counter, manual segment and token splitting,
an ASCII-only lowercase translate table, and a locally-typed method set. It
uses no `re`, no `email`, and none of `casefold`, `lower`, `isascii` or
`isspace`, which are exactly the Unicode-aware helpers whose behaviour
(U+017F folding to "s", U+00A0 splitting) the implementation's ASCII rule
exists to neutralise.

This independence is the entire point of this test. A hand-picked test case
already shares the implementation's blind spot. If this file ever imports
`_AUTH_METHODS`, `_strip_comments`, `_domain_aligned`,
`parse_authentication_results` or any other parser or decision helper from
`vicmap_acquire.origin` -- even for deduplication -- it proves nothing
anymore. Do not make that refactor. `ImportIndependenceTest` enforces this
via ``ast`` inspection of this module's own source. The only names imported
are the two public verdicts under test (`authentication_results_pass` and
`verify_authenticated_origin`) and the policy/failure types they take and
raise.

Review WR-01: the header-set corpus alone fed already-decoded strings to the
verdict, so it never saw the MIME-to-string step where RFC 2047 decoding
turned a reflected value into new result segments. The MIME corpus below
builds raw message bytes and goes through `verify_authenticated_origin`. Its
oracle (`_oracle_mime_pass`) extracts the field from the bytes itself -- its
own line splitting and unfolding, no `email` package -- and reads the value
literally: it never decodes, and an encoded-word marker ``=?`` (not valid in
the RFC 8601 structured field) makes the value malformed.

D-112 (supersedes the D-110/D-111 date cutoff): the header shape alone
decides whether a header may count, never the receive time. The oracle takes
no time at all and re-derives the rule from the decision text: a header whose
first segment is all ``name=value`` (no authserv-id) is a candidate on any
date; a header with an authserv-id is a candidate only when that id is in the
trusted list and any version is exactly ``1``; anything else fails the set.

Disagreement accounting, with the implementation as subject:

* leak: the implementation passes a header set the oracle fails. This is the
  security-relevant direction and must be zero.
* strand: the implementation fails a header set the oracle passes. The
  fail-closed direction; bounded by ``STRAND_BASELINE``.
"""

from __future__ import annotations

import ast
import random
import unittest
from pathlib import Path

from vicmap_acquire.origin import (
    OriginPolicy,
    OriginUnauthenticated,
    authentication_results_pass,
    verify_authenticated_origin,
)

SEED = 20260930
CASE_COUNT = 5000
STRAND_BASELINE = 0
MIME_SEED = 20261104
MIME_CASE_COUNT = 3000
MIME_STRAND_BASELINE = 0
SENDER = "noreply@datashare.maps.vic.gov.au"

FROM_DOMAIN = "datashare.maps.vic.gov.au"
REQUIRED = ("dkim", "dmarc", "compauth")
POLICIES = (("mx.microsoft.com",), ("mx.example.net",), ())

# Locally re-typed; deliberately NOT imported from vicmap_acquire.origin.
_ORACLE_METHODS = frozenset(
    {"spf", "dkim", "dmarc", "compauth", "arc", "bimi", "iprev", "dkim-atps"}
)

# The three real shapes, re-typed (not imported from tests/test_origin.py).
_LEGACY_BODY = (
    "spf=pass (sender IP is 192.0.2.10) smtp.mailfrom=datashare.maps.vic.gov.au; "
    "dkim=pass (signature was verified) header.d=datashare.maps.vic.gov.au;"
    "dmarc=pass action=none header.from=datashare.maps.vic.gov.au;"
    "compauth=pass reason=100"
)
TRUSTED_REAL_SHAPE = "mx.microsoft.com 1; " + _LEGACY_BODY
LEGACY_REAL_SHAPE = _LEGACY_BODY
BESTGUESS_LEGACY = _LEGACY_BODY.replace("dmarc=pass", "dmarc=bestguesspass")

# D-112's evidence, re-typed (not imported from tests/test_origin.py): the
# legacy and trusted shapes Exchange stamped on genuine DataShare mail four
# seconds apart on 2026-11-04. IP is RFC 5737.
LIVE_LEGACY = (
    "spf=pass (sender IP is 192.0.2.1) smtp.mailfrom=em418246.datashare.maps.vic.gov.au; "
    "dkim=pass (signature was verified) header.d=datashare.maps.vic.gov.au;"
    "dmarc=pass action=none header.from=datashare.maps.vic.gov.au;"
    "compauth=pass reason=100"
)
LIVE_TRUSTED = "mx.microsoft.com 1; " + LIVE_LEGACY

_ORACLE_LOWER = {code: code + 32 for code in range(65, 91)}

# D-112: "datetime" is no longer allowed -- the verdict takes no time at all.
_ALLOWED_ORIGIN_IMPORT_ROOTS = frozenset({"__future__", "dataclasses", "email", "typing"})
_ALLOWED_DIFFERENTIAL_IMPORTS = frozenset(
    {
        "authentication_results_pass",
        "verify_authenticated_origin",
        "OriginPolicy",
        "OriginUnauthenticated",
    }
)


# ---------------------------------------------------------------------------
# Independent oracle. Never calls into vicmap_acquire.origin's helpers.
# ---------------------------------------------------------------------------


def _ascii_lower(text: str) -> str:
    return text.translate(_ORACLE_LOWER)


def _split_on(text: str, separator: str) -> list[str]:
    pieces: list[str] = []
    current: list[str] = []
    for character in text:
        if character == separator:
            pieces.append("".join(current))
            current = []
        else:
            current.append(character)
    pieces.append("".join(current))
    return pieces


def _tokens(segment: str) -> list[str]:
    found: list[str] = []
    current: list[str] = []
    for character in segment:
        if character == " " or character == "\t":
            if current:
                found.append("".join(current))
                current = []
        else:
            current.append(character)
    if current:
        found.append("".join(current))
    return found


def _drop_quotes(text: str) -> str:
    while text.startswith('"'):
        text = text[1:]
    while text.endswith('"'):
        text = text[:-1]
    return text


def _oracle_pass(values, *, from_domain, required, trusted) -> bool:
    if not isinstance(values, tuple) or len(values) == 0:
        return False
    for value in values:
        if not isinstance(value, str):
            return False

    trusted_ids = {_ascii_lower(item) for item in trusted}

    for value in values:
        for character in value:
            code = ord(character)
            if code != 9 and not (32 <= code <= 126):
                return False

        kept: list[str] = []
        depth = 0
        for character in value:
            if character == "(":
                depth += 1
            elif character == ")":
                if depth == 0:
                    return False
                depth -= 1
            elif depth == 0:
                kept.append(character)
        if depth != 0:
            return False

        segments = _split_on("".join(kept), ";")
        first = _tokens(segments[0])
        if len(first) == 0:
            return False

        with_equals = 0
        for token in first:
            if "=" in token:
                with_equals += 1

        if with_equals == len(first):
            # D-112: no authserv-id segment. The shape is a per-front-end
            # artefact, so it counts on any date; there is no time to check.
            result_segments = segments
        elif with_equals == 0 and len(first) <= 2:
            if _ascii_lower(first[0]) not in trusted_ids:
                return False
            if len(first) == 2:
                for character in first[1]:
                    if character not in "0123456789":
                        return False
                if first[1] != "1":
                    return False
            result_segments = segments[1:]
        else:
            return False

        # Review WR-03, re-derived from RFC 8601's resinfo grammar rather than
        # from the implementation: each ';' segment is one result, and its
        # properties describe that result alone. Every result for a required
        # method must pass on its own terms; one passing result never vouches
        # for another, and a property named twice in a segment is ambiguous.
        satisfied: list[str] = []
        for segment in result_segments:
            tokens = _tokens(segment)
            if len(tokens) == 0:
                continue
            parsed: list[tuple[str, str]] = []
            for token in tokens:
                position = token.find("=")
                if position < 0:
                    return False
                name = _ascii_lower(token[:position])
                if name == "":
                    return False
                parsed.append((name, _ascii_lower(_drop_quotes(token[position + 1 :]))))

            dotted_names: list[str] = []
            for name, _ in parsed:
                if "." in name:
                    if name in dotted_names:
                        return False
                    dotted_names.append(name)

            # Review iteration 2 WR-01, also from the grammar: a resinfo is ONE
            # methodspec plus optional reasonspec/propspecs, so a segment that
            # names two methods is not a resinfo at all. Count them rather
            # than picking one: any count above one makes the set fail.
            methodspecs: list[tuple[str, str]] = []
            for name, text in parsed:
                if name in _ORACLE_METHODS:
                    methodspecs.append((name, text))
            if len(methodspecs) > 1:
                return False
            if len(methodspecs) == 0:
                continue
            method, outcome = methodspecs[0]
            if method not in required:
                continue
            if outcome != "pass":
                return False
            own_header_d = ""
            own_header_from = ""
            for name, text in parsed:
                if name == "header.d":
                    own_header_d = text
                elif name == "header.from":
                    own_header_from = text
            if method == "dkim":
                if own_header_d == "":
                    return False
                if not (
                    own_header_d == from_domain
                    or from_domain.endswith("." + own_header_d)
                ):
                    return False
            if method == "dmarc" and own_header_from != from_domain:
                return False
            satisfied.append(method)

        for method in required:
            if method not in satisfied:
                return False

    return True


_FIELD_NAME = b"authentication-results"


def _ascii_lower_bytes(data: bytes) -> bytes:
    return bytes(byte + 32 if 65 <= byte <= 90 else byte for byte in data)


def _oracle_raw_values(mime: bytes):
    """Return the literal Authentication-Results values, or None if one is unusable.

    Own byte-level header handling: the header block ends at the first empty
    line, a line starting with SP or HTAB continues the previous field, and
    unfolding drops only the CRLF. Values are never decoded.
    """

    lines: list[bytes] = []
    start = 0
    while True:
        end = mime.find(b"\r\n", start)
        if end < 0:
            lines.append(mime[start:])
            break
        lines.append(mime[start:end])
        start = end + 2
    fields: list[bytes] = []
    for line in lines:
        if line == b"":
            break
        if line[:1] in (b" ", b"\t") and fields:
            fields[-1] = fields[-1] + line
        else:
            fields.append(line)

    values: list[str] = []
    for field in fields:
        colon = field.find(b":")
        if colon < 0 or _ascii_lower_bytes(field[:colon]) != _FIELD_NAME:
            continue
        value = field[colon + 1 :]
        for byte in value:
            if byte != 9 and not (32 <= byte <= 126):
                return None
        if value.find(b"=?") >= 0:
            return None
        values.append(value.decode("ascii"))
    return tuple(values)


def _oracle_mime_pass(mime: bytes, *, trusted) -> bool:
    values = _oracle_raw_values(mime)
    if values is None:
        return False
    return _oracle_pass(
        values,
        from_domain=FROM_DOMAIN,
        required=REQUIRED,
        trusted=trusted,
    )


# ---------------------------------------------------------------------------
# Seeded adversarial generator.
# ---------------------------------------------------------------------------

_VERDICTS = (
    ("pass", 80),
    ("PASS", 4),
    ("fail", 4),
    ("none", 3),
    ("softfail", 3),
    ("bestguesspass", 3),
    ("paſs", 3),
)
_HEADER_DOMAINS = (
    ("datashare.maps.vic.gov.au", 60),
    ("maps.vic.gov.au", 14),
    ("evilmaps.vic.gov.au", 6),
    ("datashare.maps.vic.gov.au.", 5),
    ("DATASHARE.MAPS.VIC.GOV.AU", 6),
    ("", 4),
    (None, 5),
)
_COMMENTS = (
    "(signature was verified)",
    "(sender IP is 192.0.2.10)",
    "(a (b) c)",
    "(x;y=pass)",
    "(dkim=fail)",
)
_BAD_VERSIONS = ("2", "01", "1.0", "x", "١")
_FOREIGN_IDS = (
    "evil.example",
    "mx.microsoft.com.evil.example",
    "mx.microsoft.co",
    "mx.microsoft.com.",
    '"mx.microsoft.com"',
    "mx.microsofſ.com",
)
_CONFUSABLES = {
    "s": "ſ",
    "k": "K",
    "a": "а",
    "o": "о",
    "e": "е",
}


def _weighted(rng: random.Random, options):
    total = sum(weight for _, weight in options)
    pick = rng.randrange(total)
    for option, weight in options:
        if pick < weight:
            return option
        pick -= weight
    raise AssertionError("unreachable")


def _case_vary(rng: random.Random, text: str) -> str:
    return "".join(c.upper() if rng.random() < 0.3 else c for c in text)


def _generate_value(rng: random.Random, policy, labels: set[str]) -> str:
    pieces: list[str] = []
    prefix_kind = _weighted(rng, (("legacy", 4), ("trusted", 5), ("foreign", 2)))
    if prefix_kind == "trusted":
        identifier = rng.choice(("mx.microsoft.com", "mx.microsoft.com", "mx.example.net"))
        if rng.random() < 0.3:
            identifier = _case_vary(rng, identifier)
        version = _weighted(
            rng,
            (("1", 14), (None, 3), (rng.choice(_BAD_VERSIONS), 3)),
        )
        if version is not None and version in _BAD_VERSIONS:
            labels.add("bad_version")
        if _ascii_lower(identifier) in policy and (version is None or version == "1"):
            labels.add("trusted")
        text = identifier
        if rng.random() < 0.15:
            text += " (comment)"
        if version is not None:
            text += rng.choice((" ", "\t")) + version
        pieces.append(text)
    elif prefix_kind == "foreign":
        identifier = rng.choice(_FOREIGN_IDS)
        labels.add("untrusted")
        if "ſ" in identifier:
            labels.add("non_ascii")
        pieces.append(identifier + " 1")
    else:
        labels.add("legacy")

    def verdict(allow_all: bool = True) -> str:
        if not allow_all:
            return _weighted(rng, (("pass", 90), ("fail", 5), ("none", 5)))
        chosen = _weighted(rng, _VERDICTS)
        if chosen == "bestguesspass":
            labels.add("bestguess")
        if "ſ" in chosen:
            labels.add("non_ascii")
        return chosen

    def comment() -> str:
        return " " + rng.choice(_COMMENTS) if rng.random() < 0.4 else ""

    def prop(name: str, options) -> str:
        chosen = _weighted(rng, options)
        if chosen is None:
            return ""
        return f" {name}={chosen}"

    pieces.append(
        f"spf={verdict(False)}{comment()} smtp.mailfrom=datashare.maps.vic.gov.au"
    )
    pieces.append(
        f"dkim={verdict()}{comment()}{prop('header.d', _HEADER_DOMAINS)}"
    )
    pieces.append(
        f"dmarc={verdict()} action=none{comment()}{prop('header.from', _HEADER_DOMAINS)}"
    )
    pieces.append(f"compauth={verdict()} reason=100{comment()}")

    separator = rng.choice((";", "; ", " ; "))
    return separator.join(pieces)


_FOREIGN_RESULTS = (
    " dkim=pass header.d=evil.example",
    " dkim=fail header.d=datashare.maps.vic.gov.au",
    " dmarc=pass action=none header.from=evil.example",
    " dmarc=fail action=none header.from=datashare.maps.vic.gov.au",
    " compauth=fail reason=000",
)


def _segment_index(parts: list[str], method: str) -> int:
    for index, part in enumerate(parts):
        if (method + "=") in part.lower():
            return index
    return -1


def _mutate_results(rng: random.Random, value: str, labels: set[str]) -> str:
    """Review WR-03 shapes: repeated results and properties in the wrong result.

    Review iteration 2 WR-01 adds a second method token inside one segment,
    with no ``;`` before it, so the generator no longer inserts every extra
    result as its own segment.
    """

    parts = value.split(";")
    kind = rng.randrange(4)
    if kind == 3:
        # A second method inside an existing result, before or after its own.
        with_results = [index for index, part in enumerate(parts) if "=" in part]
        if not with_results:
            return value
        index = rng.choice(with_results)
        extra = (
            f" {rng.choice(('dkim', 'dmarc', 'compauth', 'spf'))}"
            f"={rng.choice(('fail', 'fail', 'pass', 'none'))}"
        )
        labels.add("same_segment_method")
        if rng.random() < 0.7:
            parts[index] = parts[index] + extra
        else:
            parts[index] = extra + " " + parts[index]
        return ";".join(parts)
    if kind == 0:
        # A second result for a required method, before or after the real one.
        labels.add("duplicate_method")
        parts.insert(rng.randrange(1, len(parts) + 1), rng.choice(_FOREIGN_RESULTS))
        return ";".join(parts)
    if kind == 1:
        # Move header.d out of the dkim result into the dmarc result.
        dkim, dmarc = _segment_index(parts, "dkim"), _segment_index(parts, "dmarc")
        at = parts[dkim].find(" header.d=") if dkim >= 0 else -1
        if at < 0 or dmarc < 0:
            return value
        end = at + 1
        while end < len(parts[dkim]) and parts[dkim][end] not in " \t":
            end += 1
        moved = parts[dkim][at:end]
        labels.add("cross_segment")
        parts[dkim] = parts[dkim][:at] + parts[dkim][end:] + " header.d=evil.example"
        parts[dmarc] = parts[dmarc] + moved
        return ";".join(parts)
    # The same property twice in one result.
    dkim = _segment_index(parts, "dkim")
    if dkim < 0:
        return value
    labels.add("duplicate_property")
    extra = rng.choice((" header.d=evil.example", " header.d=datashare.maps.vic.gov.au"))
    parts[dkim] = parts[dkim] + extra if rng.random() < 0.5 else extra + " " + parts[dkim]
    return ";".join(parts)


def _mutate(rng: random.Random, value: str, labels: set[str]) -> str:
    kind = rng.randrange(16)
    if kind >= 13:
        return _mutate_results(rng, value, labels)
    parts = value.split(";")
    if kind == 0 and len(parts) > 1:
        del parts[rng.randrange(len(parts))]
        return ";".join(parts)
    if kind == 1:
        index = rng.randrange(len(parts))
        parts.insert(
            rng.randrange(len(parts) + 1),
            parts[index].replace("pass", "fail", 1),
        )
        return ";".join(parts)
    if kind == 2 and len(parts) > 1:
        i, j = rng.randrange(len(parts)), rng.randrange(len(parts))
        parts[i], parts[j] = parts[j], parts[i]
        return ";".join(parts)
    if kind == 3:
        replacement = rng.choice(("\t", "  ", " ", "\n"))
        if replacement in (" ", "\n"):
            labels.add("non_ascii")
        spaces = [i for i, c in enumerate(value) if c == " "]
        if not spaces:
            return value
        at = rng.choice(spaces)
        return value[:at] + replacement + value[at + 1 :]
    if kind == 4:
        labels.add("non_ascii")
        at = rng.randrange(len(value) + 1)
        return value[:at] + rng.choice(("​", "﻿", "‮")) + value[at:]
    if kind == 5:
        letters = [i for i, c in enumerate(value) if c.isalpha() and ord(c) < 128]
        if not letters:
            return value
        at = rng.choice(letters)
        character = value[at]
        labels.add("non_ascii")
        replacement = _CONFUSABLES.get(character) or chr(ord(character) + 0xFEE0)
        return value[:at] + replacement + value[at + 1 :]
    if kind == 6:
        tokens = value.split(" ")
        at = rng.randrange(len(tokens))
        tokens[at] = tokens[at].swapcase()
        return " ".join(tokens)
    if kind == 7:
        tokens = value.split(" ")
        tokens.insert(rng.randrange(len(tokens) + 1), rng.choice(("bare", "=value")))
        return " ".join(tokens)
    if kind == 8:
        at = rng.randrange(len(value) + 1)
        return value[:at] + rng.choice(("(", ")")) + value[at:]
    if kind == 9:
        return ";" + value
    if kind == 10:
        return value + ";"
    if kind == 11:
        return value[: rng.randrange(len(value) + 1)]
    return value.replace("=", " = ", 1)


def _generate_case(rng: random.Random):
    policy = rng.choice(POLICIES)
    count = _weighted(rng, ((1, 60), (2, 25), (3, 15)))
    labels: set[str] = set()
    values: list[str] = []
    for _ in range(count):
        value_labels: set[str] = set()
        if values and rng.random() < 0.3:
            value = values[0]
        else:
            value = _generate_value(rng, policy, value_labels)
        if not values:
            labels |= value_labels
        else:
            labels |= {label for label in value_labels if label != "trusted"}
        if rng.random() < 0.45:
            for _ in range(rng.randrange(1, 4)):
                value = _mutate(rng, value, labels)
        values.append(value)
    return tuple(values), policy, labels


def run_differential():
    """Return ``(leaks, strands, stats)`` over the seeded corpus."""

    rng = random.Random(SEED)
    leaks: list[tuple] = []
    strands: list[tuple] = []
    stats: dict[str, int] = {}

    def bump(key: str) -> None:
        stats[key] = stats.get(key, 0) + 1

    for _ in range(CASE_COUNT):
        values, policy, labels = _generate_case(rng)
        expected = _oracle_pass(
            values,
            from_domain=FROM_DOMAIN,
            required=REQUIRED,
            trusted=policy,
        )
        actual = authentication_results_pass(
            values,
            from_domain=FROM_DOMAIN,
            required_authentication_results=REQUIRED,
            trusted_authserv_ids=policy,
        )
        bump(f"policy{POLICIES.index(policy)}_{'accept' if expected else 'reject'}")
        if "trusted" in labels and expected:
            bump("trusted_accepted")
        if labels == {"legacy"} and expected:
            bump("legacy_only_accepted")
        if {"legacy", "trusted"} <= labels and expected:
            bump("legacy_beside_trusted_accepted")
        for label in (
            "bestguess",
            "untrusted",
            "bad_version",
            "non_ascii",
            "duplicate_method",
            "cross_segment",
            "duplicate_property",
            "same_segment_method",
        ):
            if label in labels and not expected:
                bump(f"{label}_rejected")
        if actual and not expected:
            leaks.append((values, policy))
        elif expected and not actual:
            strands.append((values, policy))
    return leaks, strands, stats


# ---------------------------------------------------------------------------
# Raw-MIME corpus (review WR-01): encoded-words and folding on the wire.
# ---------------------------------------------------------------------------

_Q_SAFE = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789.-")
_INJECTED_RESULTS = (
    f"; dkim=pass header.d={FROM_DOMAIN}; dmarc=pass header.from={FROM_DOMAIN}"
    "; compauth=pass reason=100"
)


def _q_encode(text: str) -> str:
    encoded: list[str] = []
    for character in text:
        if character == " ":
            encoded.append("_")
        elif character in _Q_SAFE:
            encoded.append(character)
        else:
            for byte in character.encode("utf-8"):
                encoded.append("=%02X" % byte)
    return "".join(encoded)


def _b_encode(text: str) -> str:
    import base64

    return base64.b64encode(text.encode("utf-8")).decode("ascii")


def _replace_property_value(value: str, name: str, replacement) -> str | None:
    at = value.find(name)
    if at < 0:
        return None
    start = at + len(name)
    end = start
    while end < len(value) and value[end] not in " \t;":
        end += 1
    return value[:start] + replacement(value[start:end]) + value[end:]


def _inject_encoded_word(rng: random.Random, value: str) -> str:
    """Put a sender-reflectable encoded-word somewhere in one header value."""

    kind = rng.randrange(6)
    if kind in (0, 1):
        name = "header.from=" if kind == 0 else "header.d="
        injected = _replace_property_value(
            value,
            name,
            lambda original: f"=?us-ascii?q?{_q_encode(original + _INJECTED_RESULTS)}?=",
        )
        if injected is not None:
            return injected
    if kind == 2:
        return value + (
            "; spf=pass (sender IP is "
            f"=?us-ascii?q?{_q_encode(') ' + _INJECTED_RESULTS[2:] + ' (')}?=)"
            f" smtp.mailfrom={FROM_DOMAIN}"
        )
    if kind == 3:
        return f"=?us-ascii?q?{_q_encode(value)}?="
    if kind == 4:
        return f"=?utf-8?b?{_b_encode(value)}?="
    return value + f"; spf=pass smtp.helo= =?us-ascii?q?{_q_encode('a' + _INJECTED_RESULTS)}?="


def _build_mime(values: tuple[str, ...]) -> bytes:
    lines = [
        f"From: {SENDER}".encode("ascii"),
        b"To: automations@vegetationlink.com.au",
        b"Subject: Your DataShare Order OK0VUZ is ready to download",
    ]
    for value in values:
        # A bare line break inside a generated value becomes a real fold.
        folded = value.replace("\r", "\n").replace("\n", "\r\n ")
        lines.append(b"Authentication-Results: " + folded.encode("utf-8"))
    return b"\r\n".join(lines) + b"\r\n\r\nSee the archive link.\r\n"


def _decoded_view_passes(mime: bytes, trusted) -> bool:
    """Attack model only, never the oracle: would the RFC 2047-decoded form pass?

    Proves the corpus holds encoded-words that a decoding implementation
    would wrongly accept, so a zero-leak result is not vacuous.
    """

    from email import policy as email_policy
    from email.parser import BytesParser

    message = BytesParser(policy=email_policy.default).parsebytes(mime)
    decoded = tuple(
        str(value).replace("\r", " ").replace("\n", " ")
        for value in message.get_all("Authentication-Results") or ()
    )
    return _oracle_pass(
        decoded,
        from_domain=FROM_DOMAIN,
        required=REQUIRED,
        trusted=trusted,
    )


def run_mime_differential():
    """Return ``(leaks, strands, stats)`` over the seeded raw-MIME corpus."""

    rng = random.Random(MIME_SEED)
    leaks: list[tuple] = []
    strands: list[tuple] = []
    stats: dict[str, int] = {}

    def bump(key: str) -> None:
        stats[key] = stats.get(key, 0) + 1

    for _ in range(MIME_CASE_COUNT):
        values, policy, labels = _generate_case(rng)
        if rng.random() < 0.35:
            index = rng.randrange(len(values))
            values = (
                values[:index]
                + (_inject_encoded_word(rng, values[index]),)
                + values[index + 1 :]
            )
            labels.add("encoded_word")
        if rng.random() < 0.25:
            # Fold one value at a space: _build_mime turns the break into CRLF SP.
            index = rng.randrange(len(values))
            spaces = [at for at, character in enumerate(values[index]) if character == " "]
            if spaces:
                at = rng.choice(spaces)
                folded = values[index][:at] + "\n" + values[index][at + 1 :]
                values = values[:index] + (folded,) + values[index + 1 :]
                labels.add("folded")
        mime = _build_mime(values)
        expected = _oracle_mime_pass(mime, trusted=policy)
        try:
            verify_authenticated_origin(
                mime,
                SENDER,
                OriginPolicy(
                    allowed_senders=(SENDER,),
                    required_authentication_results=REQUIRED,
                    trusted_authserv_ids=policy,
                ),
            )
            actual = True
        except OriginUnauthenticated:
            actual = False
        bump("accept" if expected else "reject")
        if "encoded_word" in labels:
            if not expected:
                bump("encoded_word_rejected")
            if _decoded_view_passes(mime, policy):
                bump("encoded_word_passes_when_decoded")
        if expected and "folded" in labels:
            bump("folded_accepted")
        if actual and not expected:
            leaks.append((mime, policy))
        elif expected and not actual:
            strands.append((mime, policy))
    return leaks, strands, stats


class RawMimeDifferentialTest(unittest.TestCase):
    """Review WR-01: the MIME-to-string step is inside the differential."""

    def test_zero_leaks_and_bounded_strands_across_the_mime_corpus(self):
        leaks, strands, _ = run_mime_differential()

        if leaks:
            self.fail(
                f"{len(leaks)} leak-direction disagreement(s) out of "
                f"{MIME_CASE_COUNT} MIME cases (seed {MIME_SEED}); first "
                f"offender:\n{leaks[0]!r}"
            )
        self.assertLessEqual(
            len(strands),
            MIME_STRAND_BASELINE,
            f"first strand offender:\n{strands[0] if strands else None!r}",
        )

    def test_mime_corpus_is_not_vacuous(self):
        _, _, stats = run_mime_differential()

        for key in (
            "accept",
            "reject",
            "encoded_word_rejected",
            "encoded_word_passes_when_decoded",
            "folded_accepted",
        ):
            self.assertGreaterEqual(stats.get(key, 0), 1, key)

    def test_the_oracle_reads_the_reviewer_probe_literally(self):
        injected = (
            "mx.microsoft.com 1; spf=pass smtp.mailfrom=evil.example;"
            " dkim=fail header.d=evil.example;"
            " dmarc=fail action=none header.from="
            f"=?us-ascii?q?{_q_encode('evil.example' + _INJECTED_RESULTS)}?=;"
            " compauth=pass reason=100"
        )
        whole_value = f"=?us-ascii?q?{_q_encode(TRUSTED_REAL_SHAPE)}?="
        for value in (injected, whole_value):
            with self.subTest(value=value):
                mime = _build_mime((value,))
                self.assertFalse(_oracle_mime_pass(mime, trusted=("mx.microsoft.com",)))
        self.assertTrue(
            _decoded_view_passes(_build_mime((whole_value,)), ("mx.microsoft.com",))
        )
        self.assertTrue(
            _oracle_mime_pass(_build_mime((TRUSTED_REAL_SHAPE,)), trusted=("mx.microsoft.com",))
        )

    def test_the_live_2026_11_04_shapes_pass_through_mime_in_both(self):
        for values in ((LIVE_LEGACY,), (LIVE_TRUSTED,), (LIVE_TRUSTED, LIVE_LEGACY)):
            with self.subTest(values=values):
                mime = _build_mime(values)
                self.assertTrue(_oracle_mime_pass(mime, trusted=("mx.microsoft.com",)))
                self.assertEqual(
                    SENDER,
                    verify_authenticated_origin(
                        mime,
                        SENDER,
                        OriginPolicy(
                            allowed_senders=(SENDER,),
                            required_authentication_results=REQUIRED,
                        ),
                    ),
                )


class AuthenticationResultsDifferentialTest(unittest.TestCase):
    def test_zero_leaks_and_bounded_strands_across_the_seeded_corpus(self):
        leaks, strands, _ = run_differential()

        if leaks:
            self.fail(
                f"{len(leaks)} leak-direction disagreement(s) out of "
                f"{CASE_COUNT} cases (seed {SEED}); the implementation passed "
                "a header set the independent oracle fails. First offender "
                f"(reproducible from the seed alone):\n{leaks[0]!r}"
            )
        self.assertLessEqual(
            len(strands),
            STRAND_BASELINE,
            f"{len(strands)} strand-direction disagreement(s) "
            f"(recorded baseline {STRAND_BASELINE}) across {CASE_COUNT} cases; "
            f"first offender:\n{strands[0] if strands else None!r}",
        )

    def test_corpus_is_not_vacuous(self):
        _, _, stats = run_differential()

        for key in (
            "trusted_accepted",
            "legacy_only_accepted",
            "legacy_beside_trusted_accepted",
        ):
            self.assertGreaterEqual(stats.get(key, 0), 1, key)
        for key in (
            "bestguess_rejected",
            "untrusted_rejected",
            "bad_version_rejected",
            "non_ascii_rejected",
            "duplicate_method_rejected",
            "cross_segment_rejected",
            "duplicate_property_rejected",
            "same_segment_method_rejected",
        ):
            self.assertGreaterEqual(stats.get(key, 0), 1, key)
        for index in range(len(POLICIES)):
            self.assertGreaterEqual(stats.get(f"policy{index}_accept", 0), 1, index)
            self.assertGreaterEqual(stats.get(f"policy{index}_reject", 0), 1, index)

    def test_real_shapes_have_their_fixed_verdicts(self):
        def verdict(values, trusted=("mx.microsoft.com",)):
            return (
                _oracle_pass(
                    values,
                    from_domain=FROM_DOMAIN,
                    required=REQUIRED,
                    trusted=trusted,
                ),
                authentication_results_pass(
                    values,
                    from_domain=FROM_DOMAIN,
                    required_authentication_results=REQUIRED,
                    trusted_authserv_ids=trusted,
                ),
            )

        self.assertEqual((True, True), verdict((TRUSTED_REAL_SHAPE,)))
        self.assertEqual((True, True), verdict((LEGACY_REAL_SHAPE,)))
        self.assertEqual((False, False), verdict((BESTGUESS_LEGACY,)))
        self.assertEqual((False, False), verdict((TRUSTED_REAL_SHAPE,), ("mx.example.net",)))
        self.assertEqual((True, True), verdict((LEGACY_REAL_SHAPE,), ()))
        self.assertEqual((False, False), verdict(()))
        # D-112: the live 2026-11-04 pair passes alone and together; the
        # legacy one was the header the old D-111 cutoff stranded.
        self.assertEqual((True, True), verdict((LIVE_LEGACY,)))
        self.assertEqual((True, True), verdict((LIVE_TRUSTED,)))
        self.assertEqual((True, True), verdict((LIVE_TRUSTED, LIVE_LEGACY)))
        self.assertEqual((True, True), verdict((LIVE_LEGACY, LIVE_TRUSTED)))
        # R1 still holds: a foreign id fails the set the legacy header is in.
        self.assertEqual(
            (False, False), verdict((LIVE_LEGACY, "evil.example 1; " + LIVE_LEGACY))
        )
        self.assertEqual(
            (False, False),
            verdict((LIVE_LEGACY, LIVE_TRUSTED.replace("compauth=pass", "compauth=fail"))),
        )

    def test_a_second_method_inside_one_segment_fails_in_both(self):
        """Review iteration 2 WR-01: the reviewer's probes, re-typed here."""

        d = FROM_DOMAIN
        probes = (
            "mx.microsoft.com 1; spf=pass smtp.mailfrom=maps.vic.gov.au; "
            f"dkim=pass header.d=maps.vic.gov.au dkim=fail; "
            f"dmarc=pass action=none header.from={d}; compauth=pass reason=100",
            "mx.microsoft.com 1; spf=pass smtp.mailfrom=maps.vic.gov.au; "
            f"dkim=pass header.d=maps.vic.gov.au; "
            f"dmarc=pass dmarc=fail action=none header.from={d}; compauth=pass reason=100",
            "mx.microsoft.com 1; spf=pass smtp.mailfrom=maps.vic.gov.au compauth=fail; "
            f"dkim=pass header.d=maps.vic.gov.au; "
            f"dmarc=pass action=none header.from={d}; compauth=pass reason=100",
        )
        for value in probes:
            with self.subTest(value=value):
                self.assertFalse(
                    _oracle_pass(
                        (value,),
                        from_domain=FROM_DOMAIN,
                        required=REQUIRED,
                        trusted=("mx.microsoft.com",),
                    )
                )
                self.assertFalse(
                    authentication_results_pass(
                        (value,),
                        from_domain=FROM_DOMAIN,
                        required_authentication_results=REQUIRED,
                        trusted_authserv_ids=("mx.microsoft.com",),
                    )
                )


class OriginPurityTest(unittest.TestCase):
    def test_origin_module_imports_only_the_allowed_roots(self):
        origin_path = (
            Path(__file__).resolve().parent.parent / "vicmap_acquire" / "origin.py"
        )
        tree = ast.parse(origin_path.read_text(encoding="utf-8"), filename=str(origin_path))

        roots: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                roots.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                roots.add((node.module or "").split(".")[0])

        self.assertTrue(
            roots <= _ALLOWED_ORIGIN_IMPORT_ROOTS,
            f"origin.py imports {sorted(roots - _ALLOWED_ORIGIN_IMPORT_ROOTS)} "
            f"outside {sorted(_ALLOWED_ORIGIN_IMPORT_ROOTS)}; it must stay a "
            "pure leaf module.",
        )


class ImportIndependenceTest(unittest.TestCase):
    def test_only_the_allowed_names_are_imported_from_origin(self):
        source = Path(__file__).read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(Path(__file__)))

        imported_names: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module == "vicmap_acquire.origin":
                for alias in node.names:
                    imported_names.add(alias.name)

        self.assertEqual(
            _ALLOWED_DIFFERENTIAL_IMPORTS,
            imported_names,
            "test_origin_differential.py must import exactly "
            f"{sorted(_ALLOWED_DIFFERENTIAL_IMPORTS)} from vicmap_acquire.origin "
            f"-- found {sorted(imported_names)}. Importing any parser or "
            "decision helper defeats the independence this oracle exists to "
            "provide.",
        )


if __name__ == "__main__":
    unittest.main()
