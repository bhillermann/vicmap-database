"""Guard tests for CRED-02: the old tenant-wide 1Password item is not used (D-254).

``OldCredentialGuardTest`` scans the code, the Nix files and the tests for the
old item's name. The needle is assembled from two pieces so this file never
contains it whole (research Pitfall 13: a guard that names its needle would
trip itself). The scan walks the tree with ``os.walk`` because the Nix build
sandbox has no ``.git`` to ask. Planning documents are exempt: they may name
the old item to explain the migration.

``ScopedReferenceTest`` pins the positive side: the three O365 entries of the
secret map read the scoped item, and both the dev shell and the NixOS module
are built from that one file, so neither can read anything else (D-254b).
"""

from __future__ import annotations

import os
import re
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]

# The old item name, in two pieces. Never write the whole name in this file.
_NEEDLE = ("o365_app" + "_credentials").encode("ascii")

_SCOPED_ITEM = "/vicmap_database_365_credentials/"
_O365_ENV_NAMES = ("O365_AUTH_ID", "O365_AUTH_SECRET", "TENANT_ID")

_SCANNED_DIRECTORIES = ("nix", "vicmap_acquire", "tests")
_SCANNED_FILES = ("flake.nix", "vicmap.toml")
_SKIPPED_DIRECTORY_NAMES = frozenset({"__pycache__"})


def _candidate_files(root: Path) -> list[Path]:
    """The files the guard covers, found without git."""

    found: list[Path] = []
    for name in _SCANNED_FILES:
        path = root / name
        if path.is_file():
            found.append(path)
    found.extend(sorted(path for path in root.glob("*.py") if path.is_file()))
    for directory in _SCANNED_DIRECTORIES:
        for current, subdirectories, filenames in os.walk(root / directory):
            subdirectories[:] = sorted(
                name for name in subdirectories if name not in _SKIPPED_DIRECTORY_NAMES
            )
            for filename in sorted(filenames):
                found.append(Path(current) / filename)
    return found


def scan_for_needle(root: Path) -> list[str]:
    """Relative paths under ``root`` whose bytes contain the old item name.

    Paths only: a hit's content is never returned, so a failure message cannot
    leak anything but a file name.
    """

    hits: list[str] = []
    for path in _candidate_files(root):
        try:
            data = path.read_bytes()
        except OSError:
            continue
        if _NEEDLE in data:
            hits.append(path.relative_to(root).as_posix())
    return hits


class OldCredentialGuardTest(unittest.TestCase):
    def test_the_repository_never_names_the_old_credential(self):
        self.assertEqual(scan_for_needle(REPO_ROOT), [])

    def test_the_scan_covers_the_expected_files(self):
        # Not a no-op: the scan must actually reach each kind of file.
        relative = {
            path.relative_to(REPO_ROOT).as_posix()
            for path in _candidate_files(REPO_ROOT)
        }
        for expected in (
            "flake.nix",
            "vicmap.toml",
            "nix/secrets.nix",
            "nix/module.nix",
            "vicmap_acquire/notify.py",
            "tests/test_credential_guard.py",
        ):
            self.assertIn(expected, relative)
        self.assertTrue(any(name.endswith(".py") and "/" not in name for name in relative))

    def test_positive_control_finds_the_needle(self):
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch)
            (root / "tests").mkdir()
            (root / "tests" / "planted.py").write_bytes(
                b"ITEM = 'op://vault/" + _NEEDLE + b"/password'\n"
            )
            (root / "tests" / "clean.py").write_bytes(b"ITEM = 'op://vault/other'\n")
            (root / "flake.nix").write_bytes(b"{ }\n")
            self.assertEqual(scan_for_needle(root), ["tests/planted.py"])

    def test_positive_control_covers_nix_and_top_level_scripts(self):
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch)
            (root / "nix").mkdir()
            (root / "nix" / "secrets.nix").write_bytes(b"x = \"" + _NEEDLE + b"\";\n")
            (root / "tool.py").write_bytes(b"# " + _NEEDLE + b"\n")
            self.assertEqual(sorted(scan_for_needle(root)), ["nix/secrets.nix", "tool.py"])


class ScopedReferenceTest(unittest.TestCase):
    def test_the_three_o365_entries_read_the_scoped_item(self):
        text = (REPO_ROOT / "nix" / "secrets.nix").read_text(encoding="utf-8")
        entries = re.findall(
            r'env\s*=\s*"([^"]+)";\s*credential\s*=\s*"([^"]+)";\s*'
            r'reference\s*=\s*"([^"]+)";',
            text,
        )
        references = {env: reference for env, _credential, reference in entries}
        for name in _O365_ENV_NAMES:
            self.assertIn(name, references)
            self.assertIn(_SCOPED_ITEM, references[name], name)

    def test_the_dev_shell_is_built_from_the_one_secret_map(self):
        text = (REPO_ROOT / "flake.nix").read_text(encoding="utf-8")
        match = re.search(r"opnixEnvConfig\s*=\s*\{.*?\};\s*\n\s*\n", text, re.DOTALL)
        self.assertIsNotNone(match)
        self.assertIn("import ./nix/secrets.nix", match.group(0))

    def test_the_module_is_built_from_the_one_secret_map(self):
        text = (REPO_ROOT / "nix" / "module.nix").read_text(encoding="utf-8")
        self.assertRegex(text, r"secretMap\s*=\s*import \./secrets\.nix;")


if __name__ == "__main__":
    unittest.main()
