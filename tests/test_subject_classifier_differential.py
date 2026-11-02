"""Differential fuzz test: subject classification vs an independently-written oracle.

CRITICAL PROPERTY OF THIS FILE (state it here so a future refactor does not
casually undo it): the oracle below (`_oracle_classify`, `_oracle_references`)
MUST stay independent of `vicmap_acquire.subjects`. It uses no regular
expression at all: it splits the subject on the single ASCII space and
compares tokens against its own locally re-typed templates, folding case with
its own A-Z-only `_ascii_lower`. That is a different mechanism from the
implementation's `re.ASCII` + scoped `(?i:...)` + `fullmatch` patterns, so a
blind spot in one (for example Unicode case folding of U+212A or U+017F) is
unlikely to be shared by the other.

If this file ever imports `SUBJECT_TEMPLATES`, `INFORMATIONAL_REFERENCE_TEMPLATES`,
`_ORDER_ID_PATTERN`, or any other pattern or helper from
`vicmap_acquire.subjects` -- even for deduplication -- it proves nothing
anymore. Only the two public functions are imported, and
`ImportIndependenceTest` enforces that. Do not make that refactor. The
template texts are re-typed here from D-105 and deliberately not imported from
tests/test_subject_classifier.py either.

Hand-written tests share the implementation author's blind spots; v0.1's
html5lib differential fuzz found 24/2000 leaks that four review passes missed.
"""

from __future__ import annotations

import ast
import random
import unittest
from pathlib import Path

from vicmap_acquire.subjects import classify_subject, extract_order_references

SEED = 20260930
SUBJECT_COUNT = 5000

# Measured at authorship: zero strand-direction disagreements for either
# function. Strands fail closed (a real notification is not recognised), so
# they are a correctness concern rather than a security one. Do not raise this
# without re-measuring and understanding why the count grew.
STRAND_BASELINE = 0

_ALLOWED_SUBJECTS_IMPORTS = {"classify_subject", "extract_order_references"}
_ALLOWED_MODULES_IN_SUBJECTS = {"__future__", "re", "dataclasses", "enum", "typing"}

_ID_ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"
_LETTERS = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
_DIGITS = "0123456789"

# Re-typed D-105 corpus shapes (a), (b), (c1), (c2). The slot is `{order_id}`,
# or `#{order_id}` for (c2).
_CLASSIFIABLE = (
    ("Your DataShare Order {order_id} is confirmed", "confirmation"),
    ("There was an issue with your DataShare Order {order_id}", "order_issue"),
    ("Your DataShare Order {order_id} is ready to download", "ready"),
    ("Your order #{order_id} is ready to download", "ready"),
)
_DEECA = "OFFICIAL: DataShare Order ID: {first} and {second} Cancelled"
_VERIFICATION_CODE = "Your verification code"

_UNRELATED_BASES = (
    _VERIFICATION_CODE,
    "Meeting notes",
    "RE: Your DataShare Order AB12CD is ready to download",
    "",
)

_SLOT = "{order_id}"
_HASH_SLOT = "#{order_id}"
_DEECA_FIRST = "{first}"
_DEECA_SECOND = "{second}"

_LOWER_TABLE = {code: code + 32 for code in range(ord("A"), ord("Z") + 1)}

_UNICODE_SWAPS = (
    "K",  # KELVIN SIGN
    "ſ",  # LATIN SMALL LETTER LONG S
    "а",  # CYRILLIC a
    "о",  # CYRILLIC o
    "е",  # CYRILLIC e
    "ı",  # dotless i
    "ß",  # sharp s
) + tuple(chr(c) for c in range(0xFF10, 0xFF1A)) + tuple(
    chr(c) for c in range(0xFF21, 0xFF3B)
)


def _ascii_lower(text: str) -> str:
    """Lower-case A-Z only; every other character, non-ASCII included, is left alone."""

    return text.translate(_LOWER_TABLE)


def _is_id(token: str) -> bool:
    if len(token) != 6:
        return False
    for char in token:
        if char not in _ID_ALPHABET:
            return False
    return True


def _tokens(template: str) -> list[str]:
    return template.split(" ")


def _match_tokens(subject_tokens: list[str], template_tokens: list[str]):
    """Return the ID tokens if the subject matches the template, else None."""

    if len(subject_tokens) != len(template_tokens):
        return None
    ids: list[str] = []
    for actual, expected in zip(subject_tokens, template_tokens):
        if expected in (_SLOT, _DEECA_FIRST, _DEECA_SECOND):
            if not _is_id(actual):
                return None
            ids.append(actual)
        elif expected == _HASH_SLOT:
            if not actual.startswith("#") or not _is_id(actual[1:]):
                return None
            ids.append(actual[1:])
        elif _ascii_lower(actual) != _ascii_lower(expected):
            return None
    return ids


def _oracle_match_indexes(subject) -> list[tuple[int, str]]:
    if not isinstance(subject, str):
        return []
    subject_tokens = _tokens(subject)
    found: list[tuple[int, str]] = []
    for index, (template, _kind) in enumerate(_CLASSIFIABLE):
        ids = _match_tokens(subject_tokens, _tokens(template))
        if ids is not None:
            found.append((index, ids[0]))
    return found


def _oracle_classify(subject) -> tuple[str, str] | None:
    found = _oracle_match_indexes(subject)
    if len(found) != 1:
        return None
    index, order_id = found[0]
    return (_CLASSIFIABLE[index][1], order_id)


def _oracle_references(subject) -> tuple[str, ...]:
    if not isinstance(subject, str):
        return ()
    classified = _oracle_classify(subject)
    if classified is not None:
        return (classified[1],)
    ids = _match_tokens(_tokens(subject), _tokens(_DEECA))
    if ids is None:
        return ()
    ordered: list[str] = []
    for order_id in ids:
        if order_id not in ordered:
            ordered.append(order_id)
    return tuple(ordered)


def _random_id(rng: random.Random) -> str:
    mode = rng.random()
    if mode < 0.2:
        alphabet = _LETTERS
    elif mode < 0.3:
        alphabet = _DIGITS
    else:
        alphabet = _ID_ALPHABET
    return "".join(rng.choice(alphabet) for _ in range(6))


def _base_subject(rng: random.Random) -> tuple[str, list[str]]:
    """Return (subject text, IDs it contains)."""

    if rng.random() < 0.7:
        pick = rng.random()
        if pick < 0.35:
            template = _CLASSIFIABLE[0][0]
        elif pick < 0.70:
            template = _CLASSIFIABLE[2][0]
        elif pick < 0.75:
            template = _CLASSIFIABLE[1][0]
        elif pick < 0.80:
            template = _CLASSIFIABLE[3][0]
        else:
            first = _random_id(rng)
            second = first if rng.random() < 0.2 else _random_id(rng)
            text = _DEECA.format(first=first, second=second)
            return text, [first, second]
        order_id = _random_id(rng)
        return template.format(order_id=order_id), [order_id]

    pick = rng.random()
    if pick < 0.6:
        return rng.choice(_UNRELATED_BASES), []
    length = rng.randint(0, 40)
    return "".join(chr(rng.randint(32, 126)) for _ in range(length)), []


def _replace_char(rng: random.Random, text: str, replacement: str) -> str:
    if not text:
        return text
    index = rng.randrange(len(text))
    return text[:index] + replacement + text[index + 1 :]


def _mut_flip_case(rng, text, ids):
    positions = [i for i, c in enumerate(text) if "a" <= c.lower() <= "z" and c.isascii()]
    if not positions:
        return text
    index = rng.choice(positions)
    return text[:index] + text[index].swapcase() + text[index + 1 :]


def _mut_lowercase_id(rng, text, ids):
    if not ids:
        return text
    order_id = rng.choice(ids)
    return text.replace(order_id, order_id.lower(), 1)


def _mut_resize_id(rng, text, ids):
    if not ids:
        return text
    order_id = rng.choice(ids)
    if rng.random() < 0.5:
        changed = order_id + rng.choice(_ID_ALPHABET)
    else:
        changed = order_id[:-1]
    return text.replace(order_id, changed, 1)


def _mut_odd_id_char(rng, text, ids):
    if not ids:
        return text
    order_id = rng.choice(ids)
    odd = rng.choice(("-", "_", rng.choice("abcdefghijklmnopqrstuvwxyz")))
    position = rng.randrange(len(order_id))
    changed = order_id[:position] + odd + order_id[position + 1 :]
    return text.replace(order_id, changed, 1)


def _mut_unicode_swap(rng, text, ids):
    return _replace_char(rng, text, rng.choice(_UNICODE_SWAPS))


# Characters whose look-alike a Unicode-aware case fold or confusable map could
# conflate with them: U+017F folds to "s", U+212A to "k", U+0131 to "i" under
# some folding rules, plus the Cyrillic and fullwidth homoglyphs.
_LOOK_ALIKES = {
    "s": ("\u017f", "\uff53"),
    "S": ("\u017f", "\uff33"),
    "k": ("\u212a",),
    "K": ("\u212a",),
    "i": ("\u0131",),
    "I": ("\u0130",),
    "a": ("\u0430", "\uff41"),
    "o": ("\u043e", "\uff4f"),
    "e": ("\u0435",),
    "A": ("\uff21",),
    "B": ("\uff22",),
    "1": ("\uff11",),
    "2": ("\uff12",),
}


def _mut_targeted_look_alike(rng, text, ids):
    positions = [i for i, c in enumerate(text) if c in _LOOK_ALIKES]
    if not positions:
        return text
    index = rng.choice(positions)
    return text[:index] + rng.choice(_LOOK_ALIKES[text[index]]) + text[index + 1 :]


def _mut_space_variant(rng, text, ids):
    positions = [i for i, c in enumerate(text) if c == " "]
    if not positions:
        return text
    index = rng.choice(positions)
    replacement = rng.choice((" ", "\t", "  "))
    return text[:index] + replacement + text[index + 1 :]


def _mut_insert_control(rng, text, ids):
    index = rng.randint(0, len(text))
    return text[:index] + rng.choice(("​", "‮", "﻿")) + text[index:]


def _mut_prefix_suffix(rng, text, ids):
    choice = rng.choice(("RE: ", "FW: ", "Fwd: ", " ", "."))
    if choice in (" ", "."):
        return text + choice
    return choice + text


def _mut_hash(rng, text, ids):
    if "#" in text:
        if rng.random() < 0.5:
            return text.replace("#", "", 1)
        return text.replace("#", "##", 1)
    return text


def _mut_truncate(rng, text, ids):
    return text[: rng.randint(0, len(text))]


_MUTATIONS = (
    _mut_flip_case,
    _mut_lowercase_id,
    _mut_resize_id,
    _mut_odd_id_char,
    _mut_unicode_swap,
    _mut_targeted_look_alike,
    _mut_space_variant,
    _mut_insert_control,
    _mut_prefix_suffix,
    _mut_hash,
    _mut_truncate,
)


def _generate_subject(rng: random.Random) -> str:
    text, ids = _base_subject(rng)
    for _ in range(rng.randint(0, 3)):
        text = rng.choice(_MUTATIONS)(rng, text, ids)
    return text


def _generate_corpus() -> list[str]:
    rng = random.Random(SEED)
    return [_generate_subject(rng) for _ in range(SUBJECT_COUNT)]


def _implementation_classify(subject: str) -> tuple[str, str] | None:
    match = classify_subject(subject)
    if match is None:
        return None
    return (match.kind.value, match.order_id)


class SubjectClassifierDifferentialTest(unittest.TestCase):
    def test_zero_leaks_and_baseline_strands_across_the_seeded_corpus(self):
        classify_leaks: list[str] = []
        reference_leaks: list[str] = []
        classify_strands = 0
        reference_strands = 0

        for subject in _generate_corpus():
            implementation = _implementation_classify(subject)
            oracle = _oracle_classify(subject)
            if implementation != oracle:
                if implementation is not None:
                    classify_leaks.append(subject)
                else:
                    classify_strands += 1

            implementation_refs = extract_order_references(subject)
            oracle_refs = _oracle_references(subject)
            if implementation_refs != oracle_refs:
                if implementation_refs:
                    reference_leaks.append(subject)
                else:
                    reference_strands += 1

        if classify_leaks:
            self.fail(
                f"{len(classify_leaks)} classify_subject leak-direction "
                f"disagreement(s) out of {SUBJECT_COUNT} subjects (seed {SEED}): "
                "the implementation recognised a subject, or returned a kind or "
                "ID, that the independent oracle rejects or disputes. First "
                f"offending subject, reproducible from the seed alone:\n"
                f"{classify_leaks[0]!r}"
            )
        if reference_leaks:
            self.fail(
                f"{len(reference_leaks)} extract_order_references leak-direction "
                f"disagreement(s) out of {SUBJECT_COUNT} subjects (seed {SEED}): "
                "the implementation yielded IDs the independent oracle rejects "
                "or disputes. First offending subject, reproducible from the "
                f"seed alone:\n{reference_leaks[0]!r}"
            )

        self.assertLessEqual(
            classify_strands,
            STRAND_BASELINE,
            f"classify_subject strands grew to {classify_strands} (recorded "
            f"baseline {STRAND_BASELINE}) across {SUBJECT_COUNT} subjects "
            f"(seed {SEED}) -- investigate before raising the baseline",
        )
        self.assertLessEqual(
            reference_strands,
            STRAND_BASELINE,
            f"extract_order_references strands grew to {reference_strands} "
            f"(recorded baseline {STRAND_BASELINE}) across {SUBJECT_COUNT} "
            f"subjects (seed {SEED}) -- investigate before raising the baseline",
        )

    def test_corpus_is_not_vacuous(self):
        corpus = _generate_corpus()
        recognised_templates: set[int] = set()
        two_id_both_sides = 0
        rejected_both_sides = 0
        verification_rejected = 0

        for subject in corpus:
            oracle_matches = _oracle_match_indexes(subject)
            implementation = _implementation_classify(subject)
            oracle = _oracle_classify(subject)
            if (
                len(oracle_matches) == 1
                and implementation is not None
                and implementation == oracle
            ):
                recognised_templates.add(oracle_matches[0][0])

            implementation_refs = extract_order_references(subject)
            oracle_refs = _oracle_references(subject)
            if len(implementation_refs) == 2 and len(oracle_refs) == 2:
                if implementation_refs == oracle_refs:
                    two_id_both_sides += 1

            if (
                implementation is None
                and oracle is None
                and not implementation_refs
                and not oracle_refs
            ):
                rejected_both_sides += 1
                if subject == _VERIFICATION_CODE:
                    verification_rejected += 1

        self.assertEqual(
            set(range(len(_CLASSIFIABLE))),
            recognised_templates,
            "every confirmed template must be recognised by both sides at "
            "least once in the corpus",
        )
        self.assertGreaterEqual(two_id_both_sides, 1)
        self.assertGreaterEqual(rejected_both_sides, 1)
        self.assertGreaterEqual(verification_rejected, 1)

    def test_classifying_the_corpus_twice_gives_identical_results(self):
        corpus = _generate_corpus()
        first = [
            (classify_subject(s), extract_order_references(s)) for s in corpus
        ]
        second = [
            (classify_subject(s), extract_order_references(s)) for s in corpus
        ]
        self.assertEqual(first, second)

    def test_oracle_itself_rejects_the_unicode_look_alikes(self):
        # Guard against the oracle quietly folding what it must not fold.
        for subject in (
            "Your DataShare Order AB12CD iſ confirmed",
            "Your Dataſhare Order AB12CD is confirmed",
            "Your DataShare Order AB12CD is confirmed ",
            "Your DataShare Order AB12CD  is confirmed",
            "Your DataShare Order AB12CD is confirmed",
            "Your DataShare Order ab12cd is confirmed",
            _VERIFICATION_CODE,
            "",
        ):
            with self.subTest(subject=subject):
                self.assertIsNone(_oracle_classify(subject))
                self.assertEqual((), _oracle_references(subject))
        self.assertEqual(
            ("AB12CD", "ZZ9999"),
            _oracle_references(
                "OFFICIAL: DataShare Order ID: AB12CD and ZZ9999 Cancelled"
            ),
        )


class SubjectClassifierPurityTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        path = Path(__file__).resolve().parent.parent / "vicmap_acquire" / "subjects.py"
        cls.tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))

    def test_imports_are_limited_to_the_pure_stdlib_modules(self):
        modules: set[str] = set()
        for node in ast.walk(self.tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    modules.add(alias.name.split(".")[0])
            elif isinstance(node, ast.ImportFrom):
                modules.add((node.module or "").split(".")[0])
        self.assertLessEqual(
            modules,
            _ALLOWED_MODULES_IN_SUBJECTS,
            f"subjects.py imports {sorted(modules - _ALLOWED_MODULES_IN_SUBJECTS)} "
            "outside the pure allow-list",
        )

    def test_no_global_statement(self):
        self.assertEqual(
            [], [n for n in ast.walk(self.tree) if isinstance(n, ast.Global)]
        )

    def test_no_module_level_mutable_container(self):
        mutable = (
            ast.List,
            ast.Dict,
            ast.Set,
            ast.ListComp,
            ast.DictComp,
            ast.SetComp,
        )
        offenders: list[str] = []
        for node in self.tree.body:
            value = None
            if isinstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
                value = node.value
            if value is not None and isinstance(value, mutable):
                offenders.append(ast.dump(node)[:80])
        self.assertEqual([], offenders)


class ImportIndependenceTest(unittest.TestCase):
    def test_only_the_allowed_names_are_imported_from_subjects(self):
        source = Path(__file__).read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(Path(__file__)))

        imported_names: set[str] = set()
        bare_imports: list[str] = []
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module == "vicmap_acquire.subjects":
                for alias in node.names:
                    imported_names.add(alias.name)
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name.startswith("vicmap_acquire"):
                        bare_imports.append(alias.name)

        self.assertEqual(
            _ALLOWED_SUBJECTS_IMPORTS,
            imported_names,
            "test_subject_classifier_differential.py must import exactly "
            f"{sorted(_ALLOWED_SUBJECTS_IMPORTS)} from vicmap_acquire.subjects -- "
            f"found {sorted(imported_names)}. Importing any template, pattern or "
            "helper defeats the independence this oracle exists to provide.",
        )
        self.assertEqual([], bare_imports)

    def test_oracle_uses_no_regular_expressions(self):
        tree = ast.parse(Path(__file__).read_text(encoding="utf-8"))
        imported = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(a.name for a in node.names)
            elif isinstance(node, ast.ImportFrom):
                imported.add(node.module)
        self.assertNotIn("re", imported)


if __name__ == "__main__":
    unittest.main()
