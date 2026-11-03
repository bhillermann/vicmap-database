"""Differential fuzz test: age-based link expiry vs an independently-written oracle.

CRITICAL PROPERTY OF THIS FILE (state it here so a future refactor does not
casually undo it): the oracle below (`_oracle_trace` / `_oracle_estimate_us`)
MUST stay independent of `vicmap_acquire.expiry`. It re-derives the whole D-107
rule from the spec with its OWN code: manual `#` / `?` / `&` / `=` splitting,
explicit ASCII character checks against a locally typed digit string,
`calendar.monthrange` and `calendar.timegm` for the calendar, and integer
microsecond arithmetic for the retention sum and the minimum. It uses no `re`,
no `datetime`, no `parse_qs` and no `urlsplit`. Its only shared dependency is
`urllib.parse.unquote_plus`, for percent-decoding, which `parse_qs` also uses.
The independent logic under test is the query-presence rule, occurrence
counting, character validation, calendar arithmetic, retention arithmetic and
the minimum.

Combining a received time, a configured retention and an attacker-influenced
query string is exactly the logic where hand-written tests share the
implementation's blind spots. If this file ever imports `presigned_expiry`,
`_is_printable_ascii`, `_AMZ_DATE` or any other parsing or decision helper from
`vicmap_acquire.expiry` -- even for deduplication -- it proves nothing anymore.
Do not make that refactor. `ImportIndependenceTest` enforces this via ``ast``
inspection of this module's own source.

Disagreement accounting, with the implementation as subject:

* leak: the implementation returns an instant when the oracle returns None, or
  any instant different from the oracle's (a later one included). This is the
  security-relevant direction and must be zero.
* strand: the implementation returns None while the oracle returns an instant.
  The fail-closed direction; bounded by ``STRAND_BASELINE``.
"""

from __future__ import annotations

import ast
import calendar
import random
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import unquote_plus

from vicmap_acquire.expiry import estimated_link_expiry

SEED = 20260930
CASE_COUNT = 5000
STRAND_BASELINE = 0
EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
MAX_EPOCH_US = calendar.timegm((9999, 12, 31, 23, 59, 59, 0, 0, 0)) * 1_000_000 + 999_999

_ALLOWED_EXPIRY_IMPORTS = frozenset({"estimated_link_expiry"})
_DIGITS = "0123456789"
_US_PER_DAY = 86_400_000_000

UNSIGNED = (
    "https://s3.ap-southeast-2.amazonaws.com/cl-isd-prd-datashare-s3-delivery/"
    "test/Order_AB12CD.zip"
)


# ---------------------------------------------------------------------------
# Independent oracle. Never calls into vicmap_acquire.expiry.
# ---------------------------------------------------------------------------


def _all_digits(text: str, low: int, high: int) -> bool:
    for index in range(low, high):
        if text[index] not in _DIGITS:
            return False
    return True


def _oracle_trace(received_us: int, url, retention_days: int):
    """Return ``(microsecond epoch or None, family)`` for one case."""

    if not isinstance(url, str):
        return None, "rejected"
    for character in url:
        if ord(character) < 0x21 or ord(character) > 0x7E:
            return None, "rejected"

    base = received_us + retention_days * _US_PER_DAY
    if base > MAX_EPOCH_US:
        return None, "rejected"

    head = url.partition("#")[0]
    if "?" not in head:
        return base, "unsigned"
    query = head.partition("?")[2]
    if query == "":
        return base, "unsigned"

    date_values = []
    expires_values = []
    for piece in query.split("&"):
        if piece == "":
            continue
        name, _, value = piece.partition("=")
        name = unquote_plus(name)
        value = unquote_plus(value)
        if name == "X-Amz-Date":
            date_values.append(value)
        elif name == "X-Amz-Expires":
            expires_values.append(value)
    if len(date_values) != 1 or len(expires_values) != 1:
        return None, "rejected"

    date_text = date_values[0]
    if len(date_text) != 16 or date_text[8] != "T" or date_text[15] != "Z":
        return None, "rejected"
    if not _all_digits(date_text, 0, 8) or not _all_digits(date_text, 9, 15):
        return None, "rejected"
    year = int(date_text[0:4])
    month = int(date_text[4:6])
    day = int(date_text[6:8])
    hour = int(date_text[9:11])
    minute = int(date_text[11:13])
    second = int(date_text[13:15])
    if year < 1 or month < 1 or month > 12:
        return None, "rejected"
    if day < 1 or day > calendar.monthrange(year, month)[1]:
        return None, "rejected"
    if hour > 23 or minute > 59 or second > 59:
        return None, "rejected"

    expires_text = expires_values[0]
    if len(expires_text) < 1 or len(expires_text) > 6:
        return None, "rejected"
    if not _all_digits(expires_text, 0, len(expires_text)):
        return None, "rejected"
    expires = int(expires_text)
    if expires < 1 or expires > 604800:
        return None, "rejected"

    signed = (calendar.timegm((year, month, day, hour, minute, second, 0, 0, 0)) + expires) * 1_000_000
    if signed > MAX_EPOCH_US:
        return None, "rejected"

    if signed < base:
        return signed, "signed_tighter"
    if signed > base:
        return base, "signed_looser"
    return base, "signed_equal"


def _oracle_estimate_us(received_us: int, url, retention_days: int):
    return _oracle_trace(received_us, url, retention_days)[0]


# ---------------------------------------------------------------------------
# Case generator
# ---------------------------------------------------------------------------


def _stamp(components) -> str:
    year, month, day, hour, minute, second = components
    return f"{year:04d}{month:02d}{day:02d}T{hour:02d}{minute:02d}{second:02d}Z"


def _components_from_us(epoch_us: int):
    """Break a microsecond epoch into UTC fields for building a query string."""

    seconds = epoch_us // 1_000_000
    days, remainder = divmod(seconds, 86400)
    hour, remainder = divmod(remainder, 3600)
    minute, second = divmod(remainder, 60)
    moment = EPOCH + timedelta(days=days)
    return (moment.year, moment.month, moment.day, hour, minute, second)


def _random_received(rng: random.Random):
    if rng.random() < 0.01:
        year, month, day = 9999, 12, rng.randint(15, 31)
    else:
        year = rng.randint(2020, 2030)
        month = rng.randint(1, 12)
        day = rng.randint(1, calendar.monthrange(year, month)[1])
    hour, minute, second = rng.randint(0, 23), rng.randint(0, 59), rng.randint(0, 59)
    micro = rng.choice((0, 1, 999_999, rng.randint(0, 999_999)))
    offset_hours = rng.choice((0, 0, 10, 11, -5))
    received_us = calendar.timegm((year, month, day, hour, minute, second, 0, 0, 0)) * 1_000_000 + micro
    received = datetime(
        year, month, day, hour, minute, second, micro, tzinfo=timezone.utc
    )
    if offset_hours:
        offset = timezone(timedelta(hours=offset_hours))
        try:
            received = received.astimezone(offset)
        except OverflowError:
            pass
    return received, received_us


def _sigv4_params(rng: random.Random, received_us: int, retention_days: int):
    kind = rng.random()
    if kind < 0.3 and retention_days < 7:
        # Signed time near received and a long lifetime: the signed expiry
        # lands after received + retention, so the estimate must win.
        delta = rng.randint(-3600, 3600)
        low = retention_days * 86400 - delta + 1
        expires = rng.randint(min(low, 604800), 604800)
    elif kind < 0.4:
        # Exactly equal to the age-based estimate where the bounds allow.
        delta = rng.randint(-3600, 0)
        expires = retention_days * 86400 - delta
        if not 1 <= expires <= 604800:
            expires = 604800
    else:
        delta = rng.choice((0, -1, -3600, rng.randint(-7 * 86400, 86400)))
        expires = rng.choice((1, 3600, 86400, 604800, rng.randint(1, 604800)))
    signed_us = received_us + delta * 1_000_000
    if signed_us < 0:
        signed_us = 0
    stamp = _stamp(_components_from_us(signed_us))
    return [
        ["X-Amz-Algorithm", "AWS4-HMAC-SHA256"],
        ["X-Amz-Credential", "AKIAEXAMPLE%2F20260819%2Fap-southeast-2%2Fs3%2Faws4_request"],
        ["X-Amz-Date", stamp],
        ["X-Amz-Expires", str(expires)],
        ["X-Amz-SignedHeaders", "host"],
        ["X-Amz-Signature", "ab" * 32],
    ]


def _find(params, name):
    for index, (candidate, _value) in enumerate(params):
        if candidate == name:
            return index
    return None


def _mutate(rng: random.Random, state) -> None:
    params = state["params"]
    choice = rng.randrange(18)
    date_index = _find(params, "X-Amz-Date")
    expires_index = _find(params, "X-Amz-Expires")

    if choice == 0 and date_index is not None:
        del params[date_index]
    elif choice == 1 and expires_index is not None:
        del params[expires_index]
    elif choice == 2 and date_index is not None:
        params.append(["X-Amz-Date", rng.choice((params[date_index][1], "20260101T000000Z"))])
    elif choice == 3 and expires_index is not None:
        params.append(["X-Amz-Expires", rng.choice((params[expires_index][1], "3600"))])
    elif choice == 4 and params:
        index = rng.randrange(len(params))
        name = params[index][0]
        params[index][0] = rng.choice((name.lower(), name.upper(), name.swapcase()))
    elif choice == 5 and params:
        index = rng.choice([i for i in (date_index, expires_index) if i is not None] or [0])
        value = params[index][1]
        positions = [i for i, character in enumerate(value) if character in _DIGITS]
        if positions:
            position = rng.choice(positions)
            digit = int(value[position])
            replacement = rng.choice(
                (chr(0x0660 + digit), chr(0xFF10 + digit), "²")
            )
            params[index][1] = value[:position] + replacement + value[position + 1 :]
    elif choice == 6 and expires_index is not None:
        value = params[expires_index][1]
        params[expires_index][1] = rng.choice(
            ("+" + value, "-" + value, value + ".0", value.zfill(6), value.zfill(7))
        )
    elif choice == 7 and expires_index is not None:
        params[expires_index][1] = rng.choice(("0", "1", "604800", "604801", "999999"))
    elif choice == 8 and date_index is not None:
        value = params[date_index][1]
        if len(value) == 16:
            params[date_index][1] = rng.choice(
                (
                    value[:4] + "13" + value[6:],
                    value[:4] + "00" + value[6:],
                    value[:6] + "00" + value[8:],
                    value[:6] + "32" + value[8:],
                    value[:4] + "0230" + value[8:],
                    value[:4] + "0229" + value[8:],
                    value[:9] + "24" + value[11:],
                    value[:11] + "60" + value[13:],
                    value[:13] + "60" + value[15:],
                    value[:13] + "61" + value[15:],
                    "0000" + value[4:],
                    value[:15] + "z",
                    value[:8] + " " + value[9:],
                    "20280229T000000Z",
                )
            )
    elif choice == 9 and params:
        index = rng.randrange(len(params))
        column = rng.choice((0, 1))
        text = params[index][column]
        if text:
            position = rng.randrange(len(text))
            params[index][column] = (
                text[:position] + "%{:02X}".format(ord(text[position])) + text[position + 1 :]
            )
    elif choice == 10:
        rng.shuffle(params)
    elif choice == 11:
        state["fragment"] = "&".join(f"{name}={value}" for name, value in params)
    elif choice == 12:
        state["question"] = False
    elif choice == 13:
        state["sep"] = ";"
    elif choice == 14:
        state["sep"] = "&&"
    elif choice == 15:
        state["inserts"].append(
            (rng.random(), rng.choice(("\t", "\n", "\x00", " ", " ")))
        )
    elif choice == 16:
        state["truncate"] = rng.random()
    elif choice == 17 and params:
        state["raw_query"] = rng.choice(("&&", ";", "&", "=", "a=b"))


def _generate_case(rng: random.Random):
    received, received_us = _random_received(rng)
    retention_days = rng.choice((rng.randint(1, 90), rng.randint(1, 7)))

    state = {
        "params": [],
        "sep": "&",
        "fragment": None,
        "question": True,
        "raw_query": None,
        "inserts": [],
        "truncate": None,
    }
    roll = rng.random()
    if roll < 0.45:
        # The real unsigned shape, with an optional fragment and bare '?'.
        state["fragment"] = rng.choice((None, None, "frag", "a=b", "X-Amz-Date=bad"))
        if rng.random() < 0.3:
            state["raw_query"] = ""
    elif roll < 0.85:
        state["params"] = _sigv4_params(rng, received_us, retention_days)
    else:
        variant = rng.choice(
            (
                [["versionId", "abc"]],
                [["x-amz-date", "20260101T000000Z"], ["x-amz-expires", "3600"]],
                [],
                [],
                [["a", "b"]],
            )
        )
        state["params"] = variant
        if not variant:
            state["raw_query"] = rng.choice(("&&", ";"))

    for _ in range(rng.choice((0, 0, 1, 1, 2, 3))):
        _mutate(rng, state)

    if state["raw_query"] is not None:
        query = state["raw_query"]
    else:
        query = state["sep"].join(f"{name}={value}" for name, value in state["params"])
    url = UNSIGNED
    if state["question"] and (query or state["raw_query"] is not None or not state["params"]):
        url += "?" + query
    elif state["question"] is False and state["raw_query"] is None:
        url += query
    if state["fragment"] is not None:
        url += "#" + state["fragment"]
    for fraction, character in state["inserts"]:
        position = int(fraction * (len(url) + 1))
        url = url[:position] + character + url[position:]
    if state["truncate"] is not None:
        url = url[: int(state["truncate"] * len(url))]
    return received, received_us, url, retention_days


class EstimatedExpiryDifferentialTest(unittest.TestCase):
    def test_implementation_agrees_with_the_independent_oracle(self):
        rng = random.Random(SEED)
        leaks: list[tuple] = []
        strands: list[tuple] = []
        families: dict[str, int] = {}
        agreed: dict[str, int] = {}

        for _ in range(CASE_COUNT):
            received, received_us, url, retention_days = _generate_case(rng)
            expected_us, family = _oracle_trace(received_us, url, retention_days)
            families[family] = families.get(family, 0) + 1

            result = estimated_link_expiry(
                received, url, retention=timedelta(days=retention_days)
            )
            if result is None:
                actual_us = None
            else:
                self.assertEqual(timedelta(0), result.utcoffset())
                actual_us = (result - EPOCH) // timedelta(microseconds=1)

            case = (received.isoformat(), url, retention_days)
            if actual_us == expected_us:
                agreed[family] = agreed.get(family, 0) + 1
            elif actual_us is None:
                strands.append(case + (expected_us,))
            else:
                leaks.append(case + (expected_us, actual_us))

        self.assertEqual(
            [],
            leaks[:1],
            f"leak-direction disagreements: {len(leaks)}; first offender above "
            f"(received, url, retention_days, oracle_us, implementation_us)",
        )
        self.assertLessEqual(
            len(strands),
            STRAND_BASELINE,
            f"strand-direction disagreements: {len(strands)}; first: {strands[:1]!r}",
        )
        for family in ("unsigned", "signed_tighter", "signed_looser", "rejected"):
            with self.subTest(family=family):
                self.assertGreaterEqual(
                    families.get(family, 0), 25, f"outcome family under-sampled: {families!r}"
                )
                self.assertEqual(families.get(family, 0), agreed.get(family, 0))


class ImportIndependenceTest(unittest.TestCase):
    def test_only_the_allowed_names_are_imported_from_expiry(self):
        source = Path(__file__).read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(Path(__file__)))

        imported_names: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module == "vicmap_acquire.expiry":
                for alias in node.names:
                    imported_names.add(alias.name)

        self.assertEqual(
            _ALLOWED_EXPIRY_IMPORTS,
            imported_names,
            "test_expiry_differential.py must import exactly "
            f"{sorted(_ALLOWED_EXPIRY_IMPORTS)} from vicmap_acquire.expiry -- "
            f"found {sorted(imported_names)}. Importing any parsing or decision "
            "helper (presigned_expiry, _is_printable_ascii, _AMZ_DATE) defeats "
            "the independence this oracle exists to provide.",
        )


if __name__ == "__main__":
    unittest.main()
