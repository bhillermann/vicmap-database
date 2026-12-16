"""Recipient-address rule: loader, module and an independent oracle agree (WR-04).

Three things are kept in step here:

* the loader's ``_notify_recipients`` (Python ``re``, ``vicmap_acquire/config.py``),
* the Nix module's ``notifyRecipientPattern`` (POSIX ERE through
  ``builtins.match``, ``nix/module.nix``), and
* an oracle in this file that never uses a regular expression: it splits the
  address with string operations and applies the rules one by one. A regex
  written and then tested with cases written by the same author shares its
  blind spot, so the oracle is deliberately a different kind of code.

The Nix side is asked directly: the pattern text is lifted verbatim from
``nix/module.nix`` into a ``nix-instantiate --eval`` expression, so Nix itself
interprets the escapes and the engine. The Nix tests skip, with a stated
reason, when ``nix-instantiate`` is not on the PATH.
"""

from __future__ import annotations

import itertools
import json
import random
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from vicmap_acquire import config as config_module
from vicmap_acquire.config import AcquisitionFailure, _notify_recipients

REPO_ROOT = Path(__file__).resolve().parent.parent
MODULE = REPO_ROOT / "nix" / "module.nix"
SENDER = "sender@sender.invalid"

_LOCAL_CHARS = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_%+-")
_ALNUM = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789")
_LETTERS = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz")


def _oracle_label(label: str, last: bool) -> bool:
    if not 1 <= len(label) <= 63:
        return False
    if label[0] not in _ALNUM or label[-1] not in _ALNUM:
        return False
    if any(ch not in _ALNUM and ch != "-" for ch in label):
        return False
    if last and (label[0] not in _LETTERS or len(label) < 2):
        return False
    return True


def _oracle_shape(address: str) -> bool:
    """The pattern's rules, without the local-part length cap."""
    parts = address.split("@")
    if len(parts) != 2:
        return False
    local, domain = parts
    atoms = local.split(".")
    if any(not atom or any(ch not in _LOCAL_CHARS for ch in atom) for atom in atoms):
        return False
    labels = domain.split(".")
    if len(labels) < 2:
        return False
    return all(
        _oracle_label(label, last=index == len(labels) - 1)
        for index, label in enumerate(labels)
    )


def _oracle_accepts(address: str) -> bool:
    return len(address) <= 254 and _oracle_shape(address) and len(address.split("@")[0]) <= 64


def _loader_accepts(address: str) -> bool:
    try:
        _notify_recipients([address], SENDER)
    except AcquisitionFailure:
        return False
    return True


ACCEPTED = (
    "a@example.com",
    "operator@example.invalid",
    "first.last@sub.example.com.au",
    "a+tag@x.io",
    "a_b%c-d@my-host.example.org",
    "A.B@EXAMPLE.COM",
    "x@a1.b2.co",
    "x@xn--p1ai.xn--p1ai",
    "a" * 64 + "@example.com",
)
# Every reviewed case from WR-04 plus the neighbours that share its blind spot.
REJECTED = (
    "a..b@x.com",
    ".a@x.com",
    "a.@x.com",
    "a@-x.com",
    "a@x-.com",
    "a@x.-com",
    "a@x.com-",
    "a@1.2",
    "a@x.1",
    "a@x.c",
    "a@x",
    "a@.x.com",
    "a@x..com",
    "a@x.com.",
    "@x.com",
    "a@",
    "a@@x.com",
    "a@b@x.com",
    "a b@x.com",
    "a@x .com",
    "a@x.com\n",
    "a@x.com\r\nBcc: z@x.com",
    "Name <a@x.com>",
    "a@x_y.com",
    "a@x.cém",
    "é@x.com",
    "a" * 65 + "@example.com",
    "a@" + "b" * 64 + ".com",
    "",
)


def _corpus() -> list[str]:
    rows = list(ACCEPTED) + list(REJECTED)
    # Exhaustive over a small alphabet that contains every boundary character:
    # a letter, a digit, a hyphen, a dot and the @ itself.
    for length in range(1, 7):
        rows.extend("".join(chars) for chars in itertools.product("a1-.@", repeat=length))
    rng = random.Random(13)
    alphabet = "aZ09-._%+@ \n"
    for _ in range(3000):
        rows.append("".join(rng.choice(alphabet) for _ in range(rng.randint(0, 24))))
    return sorted(set(rows))


def _nix_pattern_expression() -> str:
    """The ``notifyRecipientPattern`` string literals, copied verbatim."""
    text = MODULE.read_text()
    match = re.search(r"notifyRecipientPattern =\s*((?:\+?\s*\"[^\"\n]*\"\s*)+);", text)
    if match is None:
        raise AssertionError("notifyRecipientPattern not found in nix/module.nix")
    return match.group(1)


class RecipientOracleTest(unittest.TestCase):
    def test_the_oracle_agrees_with_the_documented_rows(self):
        for address in ACCEPTED:
            with self.subTest(address=address):
                self.assertTrue(_oracle_accepts(address))
        for address in REJECTED:
            with self.subTest(address=address):
                self.assertFalse(_oracle_accepts(address))

    def test_the_loader_agrees_with_the_oracle_on_every_corpus_row(self):
        disagreements = [
            address for address in _corpus() if _loader_accepts(address) != _oracle_accepts(address)
        ]
        self.assertEqual([], disagreements[:20])

    def test_the_loader_accepts_and_rejects_the_documented_rows(self):
        for address in ACCEPTED:
            with self.subTest(address=address):
                self.assertTrue(_loader_accepts(address))
        for address in REJECTED:
            with self.subTest(address=address):
                self.assertFalse(_loader_accepts(address))


@unittest.skipUnless(
    shutil.which("nix-instantiate"), "nix-instantiate is not on the PATH, so Nix cannot be asked"
)
class RecipientNixParityTest(unittest.TestCase):
    def test_the_module_pattern_text_is_the_loaders_pattern(self):
        # The Nix source escapes the backslash ("\\\\." is \\. in the file and
        # \. in the string); undo exactly that and compare the rest verbatim.
        literals = re.findall(r"\"([^\"\n]*)\"", _nix_pattern_expression())
        nix_text = "".join(literals).replace("\\\\", "\\")
        self.assertEqual(config_module._NOTIFY_RECIPIENT_PATTERN, nix_text)

    def test_nix_builtins_match_agrees_with_python_and_the_oracle(self):
        corpus = [address for address in _corpus() if len(address) <= 254]
        expression = (
            "let pattern = "
            + _nix_pattern_expression()
            + "; in builtins.map (s: builtins.match pattern s != null) (builtins.fromJSON "
            + json.dumps(json.dumps(corpus), ensure_ascii=False)
            + ")"
        )
        # The corpus is too large for one argv entry, so it goes through a file.
        with tempfile.TemporaryDirectory() as scratch:
            expression_path = Path(scratch) / "recipient-parity.nix"
            expression_path.write_text(expression, encoding="utf-8")
            result = subprocess.run(
                ["nix-instantiate", "--eval", "--json", "--strict", str(expression_path)],
                capture_output=True,
                text=True,
                timeout=120,
                cwd=scratch,
            )
        self.assertEqual(0, result.returncode, result.stderr)
        nix_verdicts = json.loads(result.stdout)
        self.assertEqual(len(corpus), len(nix_verdicts))
        disagreements = [
            address
            for address, verdict in zip(corpus, nix_verdicts)
            if verdict != _oracle_shape(address)
        ]
        self.assertEqual([], disagreements[:20])


if __name__ == "__main__":
    unittest.main()
