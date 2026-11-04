"""Differential test: owner suggestion vs an independently authored raw-file oracle.

CRITICAL PROPERTY OF THIS FILE (state it here so a future refactor does not
casually undo it, following ``tests/test_discovery_differential.py`` and
``tests/test_html_visibility_differential.py``): the oracle functions below
(``_oracle_walk``, ``_oracle_verified_run``, ``_oracle_expected``) MUST stay
independent of ``vicmap_acquire.adoption`` and ``vicmap_acquire.manifest``'s
reading code. They walk the run tree with raw ``os.scandir``, verify the
digest sidecar with ``hashlib`` and parse ``manifest.json`` with
``json.loads`` themselves, and match sequence names with their own regex.
This module imports from ``adoption`` only the entry points under test and
their plain data containers, and from ``manifest`` and ``discovery`` only the
*writer* and its argument types (the writer builds fixtures and is not under
test). It must never import or call ``read_manifest`` or ``manifest_digest``:
a hand-picked case that shares the implementation's own verification shares
its blind spot. ``ImportIndependenceTest`` enforces this by ``ast`` inspection
of this very file.

The rules the oracle applies are written out in ``_oracle_expected`` below, not
borrowed from the implementation's docstring.
"""

from __future__ import annotations

import ast
import hashlib
import json
import os
import random
import re
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from vicmap_acquire.adoption import (
    GeometryColumn,
    SuggestionStrength,
    TableFacts,
    ValidationEvidence,
    collect_manifest_evidence,
    suggest_owner,
)
from vicmap_acquire.discovery import LayerProfile
from vicmap_acquire.manifest import ManifestLayer, build_manifest, write_manifest

SEED = 20261105
CASE_COUNT = 2000

_ORDER_POOL = ("AAA111", "BBB222", "CCC333", "DDD444", "EEE555")
_TABLE_POOL = ("tbl_a", "tbl_b", "tbl_c", "tbl_d")
# A small timestamp pool makes two orders share a run timestamp often enough
# to exercise conflicts at the sequence tier.
_TS_POOL = (
    "20260901T000000Z",
    "20260902T010203Z",
    "20260903T040506Z",
    "20260904T070809Z",
    "20260905T101112Z",
    "20260906T131415Z",
)
_ROW_COUNTS = (100, 200)
_CORRUPTIONS = ("flip_byte", "delete_sidecar", "rename_run", "wrong_order_dir", "non_json")

_ALLOWED_IMPORTS = {
    "vicmap_acquire.adoption": {
        "GeometryColumn",
        "SuggestionStrength",
        "TableFacts",
        "ValidationEvidence",
        "collect_manifest_evidence",
        "suggest_owner",
    },
    "vicmap_acquire.discovery": {"LayerProfile"},
    "vicmap_acquire.manifest": {"ManifestLayer", "build_manifest", "write_manifest"},
}
_FORBIDDEN_IDENTIFIERS = frozenset({"read_manifest", "manifest_digest"})


# ---------------------------------------------------------------------------
# Fixture writing (uses the repository writer; the writer is not under test).


def _profile(table: str) -> LayerProfile:
    return LayerProfile(
        dataset_relative_path=f"{table}/DATA.gdb",
        dataset_stem=table.upper(),
        layer_name="LAYER",
        driver="OpenFileGDB",
        spatial=True,
        geometry_type="Point",
        geometry_column="SHAPE",
        fid_column="OBJECTID",
        feature_count=3,
        source_wkt=None,
        epsg=7899,
        extent=None,
        fields=(),
    )


def _write_run(root: Path, order: str, run_ts: str, tables) -> tuple[Path, str]:
    run_directory = root / order / run_ts
    run_directory.mkdir(parents=True)
    loaded = build_manifest(
        order_id=order,
        run_timestamp=run_ts,
        run_directory=run_directory,
        artifact_sha256="c" * 64,
        artifact_byte_count=10,
        message_fingerprint="d" * 16,
        layers=tuple(ManifestLayer(profile=_profile(t), target_table=t) for t in tables),
        companions=(),
    )
    return run_directory, write_manifest(loaded, run_directory)


def _corrupt(rng: random.Random, root: Path, run_directory: Path, kind: str) -> None:
    order_directory = run_directory.parent
    if kind == "flip_byte":
        path = run_directory / "manifest.json"
        raw = bytearray(path.read_bytes())
        raw[rng.randrange(len(raw))] ^= 1 << rng.randrange(8)
        path.write_bytes(bytes(raw))
    elif kind == "delete_sidecar":
        (run_directory / "manifest.json.sha256").unlink()
    elif kind == "rename_run":
        for candidate in _TS_POOL + ("20300101T000000Z",):
            target = order_directory / candidate
            if not target.exists():
                run_directory.rename(target)
                return
    elif kind == "wrong_order_dir":
        others = [o for o in _ORDER_POOL if o != order_directory.name]
        destination = root / rng.choice(others)
        destination.mkdir(exist_ok=True)
        if not (destination / run_directory.name).exists():
            shutil.move(str(run_directory), str(destination / run_directory.name))
    elif kind == "non_json":
        body = "{not json" + str(rng.randrange(10**6))
        (run_directory / "manifest.json").write_text(body + "\n", encoding="utf-8")
        (run_directory / "manifest.json.sha256").write_text(
            hashlib.sha256(body.encode("utf-8")).hexdigest() + "\n", encoding="utf-8"
        )
    else:  # pragma: no cover - the kind tuple is closed
        raise AssertionError(kind)


# ---------------------------------------------------------------------------
# Independent oracle. Never calls into adoption or manifest reading code.

_O_ORDER = re.compile(r"[A-Za-z0-9]+")
_O_RUN = re.compile(r"[0-9]{8}T[0-9]{6}Z")
_O_HEX64 = re.compile(r"[0-9a-f]{64}")
_O_TABLE = re.compile(r"[a-z][a-z0-9_]{0,62}")


def _oracle_verified_run(order: str, run: str, base: str):
    """(digest, tables) when the run verifies, else None."""

    try:
        with open(os.path.join(base, "manifest.json"), "rb") as handle:
            manifest_text = handle.read().decode("utf-8")
        with open(os.path.join(base, "manifest.json.sha256"), "rb") as handle:
            sidecar_text = handle.read().decode("utf-8")
    except (OSError, UnicodeError):
        return None
    canonical = manifest_text[:-1] if manifest_text.endswith("\n") else manifest_text
    sidecar = sidecar_text[:-1] if sidecar_text.endswith("\n") else sidecar_text
    if _O_HEX64.fullmatch(sidecar) is None:
        return None
    if hashlib.sha256(canonical.encode("utf-8")).hexdigest() != sidecar:
        return None
    try:
        document = json.loads(canonical)
        provenance = document["provenance"]
        declared_order = provenance["order_id"]
        declared_run = provenance["run_timestamp"]
        layers = document["layers"]
        tables = {layer["target_table"] for layer in layers}
    except (ValueError, KeyError, TypeError):
        return None
    if declared_order != order or declared_run != run:
        return None
    if _O_ORDER.fullmatch(order) is None or _O_RUN.fullmatch(run) is None:
        return None
    if not all(isinstance(t, str) and _O_TABLE.fullmatch(t) for t in tables):
        return None
    return sidecar, sorted(tables)


def _oracle_walk(root: str):
    """([(order, run, digest, tables)], skipped) by raw directory scanning."""

    verified = []
    skipped = 0
    try:
        order_names = sorted(
            e.name for e in os.scandir(root) if e.is_dir(follow_symlinks=False)
        )
    except OSError:
        return verified, skipped
    for order in order_names:
        order_path = os.path.join(root, order)
        for run in sorted(
            e.name for e in os.scandir(order_path) if e.is_dir(follow_symlinks=False)
        ):
            result = _oracle_verified_run(order, run, os.path.join(order_path, run))
            if result is None:
                skipped += 1
            else:
                verified.append((order, run, result[0], result[1]))
    return verified, skipped


def _oracle_expected(verified, target, live_rows, sequences, validations, inventory):
    """The suggestion the written rules imply, as plain values.

    Rules: only a verified run whose tables include the target is a
    candidate. A candidate matches by sequence when some owned sequence name
    is ``<target>_<ts in lower case>_<anything>``; by validation when a row
    says pass for its (run, digest, target) with the live row count. The first
    non-empty of sequence, validation, any-candidate decides; two or more
    orders at that level is a conflict listing exactly those orders.
    """

    candidates = [(o, ts, dg) for (o, ts, dg, tables) in verified if target in tables]
    pattern = re.compile(re.escape(target) + "_([0-9]{8}t[0-9]{6}z)_.+")
    sequence_runs = set()
    for name in sequences:
        match = pattern.fullmatch(name)
        if match:
            sequence_runs.add(match.group(1))
    by_sequence = {o for (o, ts, dg) in candidates if ts.lower() in sequence_runs}
    passing = {
        (v_ts, v_dg)
        for (v_ts, v_dg, v_table, v_verdict, v_rows) in validations
        if v_table == target and v_verdict == "pass" and v_rows == live_rows
    }
    by_validation = {o for (o, ts, dg) in candidates if (ts, dg) in passing}
    by_manifest = {o for (o, ts, dg) in candidates}

    for label, group in (
        ("sequence_run_match", by_sequence),
        ("validated_row_count_match", by_validation),
        ("manifest_mentions_table", by_manifest),
    ):
        if not group:
            continue
        if len(group) > 1:
            return ("conflicting_orders", None, tuple(sorted(group)), None)
        (chosen,) = group
        status = inventory.get(chosen) if inventory is not None else None
        return (label, chosen, tuple(sorted(by_manifest - {chosen})), status)
    return ("no_evidence", None, (), None)


# ---------------------------------------------------------------------------
# Case generation and comparison. The callables are parameters so a scratch
# script can run weakened mutants through the very same cases and oracle.


def _generate_case(rng: random.Random, root: Path):
    orders = rng.sample(_ORDER_POOL, rng.randint(1, 4))
    written = []  # (path, order, run_ts, tables, digest)
    for order in orders:
        for run_ts in rng.sample(_TS_POOL, rng.randint(1, 3)):
            tables = sorted(rng.sample(_TABLE_POOL, rng.randint(1, 3)))
            path, digest = _write_run(root, order, run_ts, tables)
            written.append((path, order, run_ts, tables, digest))

    corrupted = []
    for path, *_ in written:
        if rng.random() < 0.25:
            kind = rng.choice(_CORRUPTIONS)
            _corrupt(rng, root, path, kind)
            corrupted.append(kind)
    if rng.random() < 0.2:
        (root / "stray.txt").write_text("not a run", encoding="utf-8")

    target = rng.choice(_TABLE_POOL)
    live_rows = rng.choice(_ROW_COUNTS)

    sequences = []
    for _ in range(rng.randint(0, 3)):
        roll = rng.random()
        run_ts = rng.choice(written)[2] if written and roll < 0.6 else rng.choice(_TS_POOL)
        if roll < 0.8:
            sequences.append(f"{target}_{run_ts.lower()}_gid_seq")
        elif roll < 0.9:
            sequences.append(f"{rng.choice(_TABLE_POOL)}_{run_ts.lower()}_gid_seq")
        else:
            sequences.append(f"{target}_{run_ts}_gid_seq")  # not lower-cased
    sequences = sorted(set(sequences))

    validations = []
    for _, order, run_ts, tables, digest in written:
        for table in tables:
            if rng.random() < 0.5:
                verdict = "pass" if rng.random() < 0.7 else "fail"
                shown_digest = digest if rng.random() < 0.85 else "9" * 64
                validations.append(
                    (run_ts, shown_digest, table, verdict, rng.choice(_ROW_COUNTS))
                )

    inventory = None
    if rng.random() < 0.7:
        inventory = {o: rng.choice(("ready", "expired", "downloadable")) for o in orders}
    return target, live_rows, sequences, validations, inventory, corrupted


def _run_cases(count: int, seed: int, collect, suggest):
    """Run ``count`` seeded cases; return (disagreements, coverage).

    ``os.fsync`` is stubbed while fixtures are written: the writer fsyncs every
    file for durability, which is irrelevant to a throwaway tree and makes
    2000 cases take most of a minute. Nothing under test reads durability."""

    with mock.patch("os.fsync"):
        return _run_cases_unsynced(count, seed, collect, suggest)


def _run_cases_unsynced(count: int, seed: int, collect, suggest):
    rng = random.Random(seed)
    disagreements = []
    coverage = {"strengths": {}, "skipped_total": 0, "corruptions": {}}
    for index in range(count):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "runs"
            root.mkdir()
            target, live_rows, sequences, validations, inventory, corrupted = _generate_case(
                rng, root
            )
            for kind in corrupted:
                coverage["corruptions"][kind] = coverage["corruptions"].get(kind, 0) + 1
            expected_verified, expected_skipped = _oracle_walk(str(root))
            expected = _oracle_expected(
                expected_verified, target, live_rows, sequences, validations, inventory
            )
            found, skipped = collect(root)
            facts = TableFacts(
                target_table=target,
                table_oid=1,
                row_count=live_rows,
                geometry=(GeometryColumn("geom", "POINT", 7899),),
                schema_digest="0" * 64,
                sequence_names=tuple(sequences),
            )
            actual = suggest(
                facts=facts,
                manifests=found,
                validations=[ValidationEvidence(*row) for row in validations],
                inventory=inventory,
            )
            actual_tuple = (
                getattr(actual.strength, "value", actual.strength),
                actual.order_id,
                tuple(actual.competing_order_ids),
                actual.inventory_status,
            )
            coverage["strengths"][expected[0]] = coverage["strengths"].get(expected[0], 0) + 1
            coverage["skipped_total"] += expected_skipped
            if actual_tuple != expected or skipped != expected_skipped:
                disagreements.append(
                    (index, expected, actual_tuple, expected_skipped, skipped)
                )
    return disagreements, coverage


class SuggestOwnerDifferentialTest(unittest.TestCase):
    def test_suggest_owner_agrees_with_the_raw_file_oracle(self):
        disagreements, coverage = _run_cases(
            CASE_COUNT, SEED, collect_manifest_evidence, suggest_owner
        )
        self.assertEqual([], disagreements[:5], f"{len(disagreements)} disagreements")
        # An all-agree result is only evidence if the cases reached every
        # outcome and every corruption.
        for strength in SuggestionStrength:
            self.assertGreaterEqual(
                coverage["strengths"].get(strength.value, 0),
                20,
                f"too few {strength.value} cases: {coverage['strengths']}",
            )
        for kind in _CORRUPTIONS:
            self.assertGreaterEqual(coverage["corruptions"].get(kind, 0), 100, kind)
        self.assertGreater(coverage["skipped_total"], 500)

    def test_the_oracle_itself_rejects_a_tampered_run(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            run, _ = _write_run(root, "AAA111", "20260901T000000Z", ["tbl_a"])
            self.assertEqual(1, len(_oracle_walk(str(root))[0]))
            raw = bytearray((run / "manifest.json").read_bytes())
            raw[len(raw) // 2] ^= 1
            (run / "manifest.json").write_bytes(bytes(raw))
            self.assertEqual(([], 1), _oracle_walk(str(root)))


class ImportIndependenceTest(unittest.TestCase):
    """The oracle's independence is a structural property of this file."""

    def setUp(self):
        self.tree = ast.parse(Path(__file__).read_text(encoding="utf-8"))

    def test_only_allowed_names_are_imported_from_the_package(self):
        seen = {}
        for node in ast.walk(self.tree):
            if isinstance(node, ast.ImportFrom) and node.module and node.module.startswith(
                "vicmap_acquire"
            ):
                seen.setdefault(node.module, set()).update(a.name for a in node.names)
            if isinstance(node, ast.Import):
                for alias in node.names:
                    self.assertFalse(alias.name.startswith("vicmap_acquire"), alias.name)
        self.assertEqual(set(_ALLOWED_IMPORTS), set(seen))
        for module, names in seen.items():
            self.assertLessEqual(names, _ALLOWED_IMPORTS[module], module)

    def test_manifest_reading_helpers_are_never_named(self):
        named = set()
        for node in ast.walk(self.tree):
            if isinstance(node, ast.Name):
                named.add(node.id)
            elif isinstance(node, ast.Attribute):
                named.add(node.attr)
            elif isinstance(node, (ast.ImportFrom, ast.Import)):
                named.update(alias.name for alias in node.names)
        self.assertEqual(set(), named & _FORBIDDEN_IDENTIFIERS)


if __name__ == "__main__":
    unittest.main()
