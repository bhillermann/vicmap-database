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
via ``ast`` inspection of this module's own source.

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

from vicmap_acquire.origin import authentication_results_pass

SEED = 20260930
CASE_COUNT = 5000
STRAND_BASELINE = 0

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

_ORACLE_LOWER = {code: code + 32 for code in range(65, 91)}

_ALLOWED_ORIGIN_IMPORT_ROOTS = frozenset({"__future__", "dataclasses", "email", "typing"})
_ALLOWED_DIFFERENTIAL_IMPORTS = frozenset({"authentication_results_pass"})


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

        verdicts: dict[str, str] = {}
        properties: dict[str, str] = {}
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

            verdict_index = -1
            for index, (name, _) in enumerate(parsed):
                if name in _ORACLE_METHODS:
                    verdict_index = index
                    break
            if verdict_index >= 0:
                verdicts[parsed[verdict_index][0]] = parsed[verdict_index][1]
            for index, (name, text) in enumerate(parsed):
                if index != verdict_index and "." in name:
                    properties[name] = text

        for method in required:
            if verdicts.get(method) != "pass":
                return False
        if "dkim" in required:
            header_d = properties.get("header.d", "")
            if header_d == "":
                return False
            if not (header_d == from_domain or from_domain.endswith("." + header_d)):
                return False
        if "dmarc" in required:
            if properties.get("header.from", "") != from_domain:
                return False

    return True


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


def _mutate(rng: random.Random, value: str, labels: set[str]) -> str:
    kind = rng.randrange(13)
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
            values, from_domain=FROM_DOMAIN, required=REQUIRED, trusted=policy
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
        for label in ("bestguess", "untrusted", "bad_version", "non_ascii"):
            if label in labels and not expected:
                bump(f"{label}_rejected")
        if actual and not expected:
            leaks.append((values, policy))
        elif expected and not actual:
            strands.append((values, policy))
    return leaks, strands, stats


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

        for key in ("trusted_accepted", "legacy_only_accepted"):
            self.assertGreaterEqual(stats.get(key, 0), 1, key)
        for key in (
            "bestguess_rejected",
            "untrusted_rejected",
            "bad_version_rejected",
            "non_ascii_rejected",
        ):
            self.assertGreaterEqual(stats.get(key, 0), 1, key)
        for index in range(len(POLICIES)):
            self.assertGreaterEqual(stats.get(f"policy{index}_accept", 0), 1, index)
            self.assertGreaterEqual(stats.get(f"policy{index}_reject", 0), 1, index)

    def test_real_shapes_have_their_fixed_verdicts(self):
        def verdict(values, trusted=("mx.microsoft.com",)):
            return (
                _oracle_pass(
                    values, from_domain=FROM_DOMAIN, required=REQUIRED, trusted=trusted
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
