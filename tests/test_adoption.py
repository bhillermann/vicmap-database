"""Tests for ``vicmap_acquire.adoption`` (D-118, D-120, D-130).

The schema digest is proven against the server's own SQL on a throwaway
``livetest_*`` table. Nothing here touches schema ``vicmap``, the table
``vmadd_address``, or the repository's real ``runs/`` and ``reports/``: every
fixture lives under a temporary directory or a pid-scoped throwaway schema.
"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from vicmap_acquire import adoption, discovery, manifest

_DIGEST = "ab" * 32


def _facts(**overrides):
    fields = dict(
        target_table="vmadd_address",
        table_oid=1560522,
        row_count=4222035,
        geometry=(adoption.GeometryColumn("geom", "POINT", 7899),),
        schema_digest=_DIGEST,
        sequence_names=("vmadd_address_20260924t083137z_gid_seq",),
    )
    fields.update(overrides)
    return adoption.TableFacts(**fields)


class SchemaDigestTest(unittest.TestCase):
    def test_digest_is_sha256_over_pipe_lines_with_t_and_f(self):
        expected = hashlib.sha256(
            "gid|integer|t\ngeom|geometry(Point,7899)|t".encode("utf-8")
        ).hexdigest()
        self.assertEqual(
            expected,
            adoption.schema_digest(
                [("gid", "integer", True), ("geom", "geometry(Point,7899)", True)]
            ),
        )

    def test_nullable_renders_as_f(self):
        self.assertEqual(
            hashlib.sha256(b"note|text|f").hexdigest(),
            adoption.schema_digest([("note", "text", False)]),
        )

    def test_single_column_has_no_trailing_newline(self):
        self.assertEqual(
            hashlib.sha256(b"gid|integer|t").hexdigest(),
            adoption.schema_digest([("gid", "integer", True)]),
        )

    def test_order_matters(self):
        forward = [("a", "integer", True), ("b", "text", False)]
        self.assertNotEqual(
            adoption.schema_digest(forward), adoption.schema_digest(forward[::-1])
        )

    def test_every_field_matters(self):
        base = adoption.schema_digest([("a", "integer", True)])
        for changed in (
            [("b", "integer", True)],
            [("a", "bigint", True)],
            [("a", "integer", False)],
        ):
            self.assertNotEqual(base, adoption.schema_digest(changed))

    def test_non_ascii_names_are_hashed_as_utf8(self):
        self.assertEqual(
            hashlib.sha256("straße|text|f".encode("utf-8")).hexdigest(),
            adoption.schema_digest([("straße", "text", False)]),
        )

    def test_malformed_input_is_rejected(self):
        for bad in (
            [],
            (),
            "gid|integer|t",
            [("gid", "integer", 1)],
            [("gid", "integer", "t")],
            [("gid", "integer", None)],
            [(1, "integer", True)],
            [("gid", 4, True)],
            [("gid", "integer")],
            [("gid", "integer", True, "extra")],
            [["gid", "integer", True]],
            None,
        ):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    adoption.schema_digest(bad)


class GeometryColumnTest(unittest.TestCase):
    def test_valid_and_frozen(self):
        column = adoption.GeometryColumn("geom", "MULTIPOLYGON", 7899)
        with self.assertRaises(Exception):
            column.srid = 4326  # type: ignore[misc]

    def test_invalid_values_are_rejected(self):
        for args in (
            ("", "POINT", 7899),
            (5, "POINT", 7899),
            ("geom", "Point", 7899),
            ("geom", "", 7899),
            ("geom", "P" * 33, 7899),
            ("geom", "POINT", -1),
            ("geom", "POINT", 999000),
            ("geom", "POINT", True),
            ("geom", "POINT", "7899"),
        ):
            with self.subTest(args=args):
                with self.assertRaises(ValueError):
                    adoption.GeometryColumn(*args)

    def test_srid_bounds_are_inclusive(self):
        adoption.GeometryColumn("geom", "POINT", 0)
        adoption.GeometryColumn("geom", "POINT", 1)
        adoption.GeometryColumn("geom", "POINT", 998999)

    def test_unconstrained_srid_is_representable_not_an_error(self):
        # WR-01: PostGIS reports srid 0 for an unconstrained column, which a
        # legacy table can have; the model must hold it so the listing survives.
        column = adoption.GeometryColumn("geom", "GEOMETRY", 0)
        self.assertEqual(0, column.srid)


class TableFactsTest(unittest.TestCase):
    def test_valid_facts_expose_single_geometry_properties(self):
        facts = _facts()
        self.assertEqual("POINT", facts.geometry_type)
        self.assertEqual(7899, facts.srid)

    def test_properties_are_none_without_exactly_one_geometry_column(self):
        for geometry in (
            (),
            (
                adoption.GeometryColumn("a", "POINT", 7899),
                adoption.GeometryColumn("b", "POINT", 7899),
            ),
        ):
            with self.subTest(columns=len(geometry)):
                facts = _facts(geometry=geometry)
                self.assertIsNone(facts.geometry_type)
                self.assertIsNone(facts.srid)

    def test_unconstrained_srid_is_flagged_and_a_constrained_one_is_not(self):
        self.assertFalse(_facts().has_unconstrained_srid)
        self.assertFalse(_facts(geometry=()).has_unconstrained_srid)
        loose = _facts(
            geometry=(
                adoption.GeometryColumn("a", "POINT", 7899),
                adoption.GeometryColumn("b", "GEOMETRY", 0),
            )
        )
        self.assertTrue(loose.has_unconstrained_srid)

    def test_facts_are_frozen(self):
        with self.assertRaises(Exception):
            _facts().row_count = 1  # type: ignore[misc]

    def test_zero_rows_is_valid(self):
        self.assertEqual(0, _facts(row_count=0).row_count)

    def test_invalid_fields_are_rejected(self):
        for name, value in (
            ("target_table", "Bad-Name"),
            ("target_table", ""),
            ("target_table", 5),
            ("table_oid", 0),
            ("table_oid", -1),
            ("table_oid", True),
            ("table_oid", "1"),
            ("row_count", -1),
            ("row_count", True),
            ("row_count", 1.0),
            ("geometry", [adoption.GeometryColumn("geom", "POINT", 7899)]),
            ("geometry", ("geom",)),
            (
                "geometry",
                (
                    adoption.GeometryColumn("b", "POINT", 7899),
                    adoption.GeometryColumn("a", "POINT", 7899),
                ),
            ),
            ("schema_digest", "AB" * 32),
            ("schema_digest", "ab" * 31),
            ("schema_digest", 5),
            ("sequence_names", ["s"]),
            ("sequence_names", ("b_seq", "a_seq")),
            ("sequence_names", ("",)),
            ("sequence_names", (5,)),
        ):
            with self.subTest(name=name, value=value):
                with self.assertRaises(ValueError):
                    _facts(**{name: value})


class _LiveSchemaMixin:
    """Skips -- never fails -- without psycopg, either test DSN, or a
    reachable superuser connection."""

    _DSN_ENV_VAR = "VICMAP_TEST_POSTGRES_DSN"
    _SUPERUSER_DSN_ENV_VAR = "VICMAP_TEST_POSTGRES_SUPERUSER_DSN"
    _CONNECT_TIMEOUT_SECONDS = 2

    def _open_superuser_autocommit(self):
        try:
            import psycopg
        except ImportError:
            self.skipTest("no psycopg installed -- live digest check skipped")
        if not os.environ.get(self._DSN_ENV_VAR):
            self.skipTest(f"{self._DSN_ENV_VAR} unset -- live check skipped, not failed")
        if not os.environ.get(self._SUPERUSER_DSN_ENV_VAR):
            self.skipTest(
                f"{self._SUPERUSER_DSN_ENV_VAR} unset -- live check skipped, not failed"
            )
        try:
            connection = psycopg.connect(
                os.environ[self._SUPERUSER_DSN_ENV_VAR],
                connect_timeout=self._CONNECT_TIMEOUT_SECONDS,
            )
        except Exception as exc:  # noqa: BLE001 -- any connect failure just skips
            self.skipTest(f"no reachable PostgreSQL superuser connection: {exc}")
        connection.autocommit = True
        self.addCleanup(connection.close)
        return connection


class LiveSchemaDigestOracleTest(_LiveSchemaMixin, unittest.TestCase):
    """The server's own ``sha256(string_agg(format(...)))`` is the oracle: this
    test never computes the digest a second way in Python and calls it one."""

    # ``%%s`` is the driver's escape for a literal ``%s`` inside the server's
    # ``format`` template; the only real placeholder is the trailing regclass.
    _SERVER_DIGEST_SQL = """
        SELECT encode(sha256(convert_to(string_agg(
                   format('%%s|%%s|%%s', a.attname,
                          format_type(a.atttypid, a.atttypmod), a.attnotnull),
                   E'\\n' ORDER BY a.attnum), 'UTF8')), 'hex')
        FROM pg_attribute a
        WHERE a.attrelid = %s::regclass AND a.attnum > 0 AND NOT a.attisdropped
    """

    _ROWS_SQL = """
        SELECT a.attname, format_type(a.atttypid, a.atttypmod), a.attnotnull
        FROM pg_attribute a
        WHERE a.attrelid = %s::regclass AND a.attnum > 0 AND NOT a.attisdropped
        ORDER BY a.attnum
    """

    def test_python_digest_equals_the_server_expression_on_an_awkward_table(self):
        connection = self._open_superuser_autocommit()
        schema = f"livetest_dgpub_{os.getpid()}"
        qualified = f'"{schema}".livetest_digest'
        with connection.cursor() as cursor:
            cursor.execute(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
            cursor.execute(f'CREATE SCHEMA "{schema}"')
        self.addCleanup(
            lambda: connection.execute(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
        )
        with connection.cursor() as cursor:
            cursor.execute(
                f"""CREATE TABLE {qualified} (
                        gid integer NOT NULL,
                        amount numeric(10,2),
                        label varchar(50) NOT NULL,
                        note text,
                        seen timestamptz)"""
            )
            # A dropped column sits between live ones: attnum has a gap that
            # the digest must skip exactly as the server expression does.
            cursor.execute(f"ALTER TABLE {qualified} ADD COLUMN gone integer")
            cursor.execute(f"ALTER TABLE {qualified} DROP COLUMN gone")
            cursor.execute(f'ALTER TABLE {qualified} ADD COLUMN "MixedCase" integer')
            cursor.execute(f'ALTER TABLE {qualified} ADD COLUMN "straße" text')
            cursor.execute(
                f"ALTER TABLE {qualified} ADD COLUMN geom geometry(Point,7899) NOT NULL"
            )
            cursor.execute(self._ROWS_SQL, (qualified,))
            rows = [(name, type_text, not_null) for name, type_text, not_null in cursor]
            cursor.execute(self._SERVER_DIGEST_SQL, (qualified,))
            (server_digest,) = cursor.fetchone()

        names = [name for name, _, _ in rows]
        self.assertEqual(
            ["gid", "amount", "label", "note", "seen", "MixedCase", "straße", "geom"],
            names,
            "the fixture must hold the awkward columns and no dropped one",
        )
        self.assertIn(("geom", "geometry(Point,7899)", True), rows)
        self.assertIn(("label", "character varying(50)", True), rows)
        self.assertIn(("amount", "numeric(10,2)", False), rows)
        self.assertEqual(server_digest, adoption.schema_digest(rows))


def _write_run(run_root: Path, order_id: str, run_ts: str, tables, *, directory=None):
    """A real manifest + sidecar via the repository's own writer (the writer
    is not under test here). ``directory`` overrides the order directory name
    the run is written under."""

    run_directory = run_root / (directory or order_id) / run_ts
    run_directory.mkdir(parents=True)
    layers = tuple(
        manifest.ManifestLayer(
            profile=discovery.LayerProfile(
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
            ),
            target_table=table,
        )
        for table in tables
    )
    loaded = manifest.build_manifest(
        order_id=order_id,
        run_timestamp=run_ts,
        run_directory=run_directory,
        artifact_sha256="c" * 64,
        artifact_byte_count=10,
        message_fingerprint="d" * 16,
        layers=layers,
        companions=(),
    )
    manifest.write_manifest(loaded, run_directory)
    return run_directory


class ManifestEvidenceTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name) / "runs"
        self.root.mkdir()

    def test_collects_verified_runs_in_sorted_order(self):
        _write_run(self.root, "ZZZ111", "20260901T000000Z", ["tbl_b", "tbl_a"])
        _write_run(self.root, "AAA111", "20260902T000000Z", ["tbl_a"])
        _write_run(self.root, "AAA111", "20260801T000000Z", ["tbl_c"])
        found, skipped = adoption.collect_manifest_evidence(self.root)
        self.assertEqual(0, skipped)
        self.assertEqual(
            [
                ("AAA111", "20260801T000000Z", ("tbl_c",)),
                ("AAA111", "20260902T000000Z", ("tbl_a",)),
                ("ZZZ111", "20260901T000000Z", ("tbl_a", "tbl_b")),
            ],
            [(e.order_id, e.run_ts, e.target_tables) for e in found],
        )
        written = (self.root / "AAA111" / "20260801T000000Z" / "manifest.json.sha256")
        self.assertEqual(written.read_text().strip(), found[0].manifest_digest)

    def test_missing_run_root_is_no_evidence_and_zero_skipped(self):
        self.assertEqual(((), 0), adoption.collect_manifest_evidence(self.root / "absent"))

    def test_a_file_as_run_root_is_no_evidence(self):
        plain = self.root / "plain"
        plain.write_text("x")
        self.assertEqual(((), 0), adoption.collect_manifest_evidence(plain))

    def test_plain_files_are_ignored_and_not_counted(self):
        (self.root / "stray.txt").write_text("x")
        (self.root / "OK0VUZ").mkdir()
        (self.root / "OK0VUZ" / "notes.txt").write_text("x")
        self.assertEqual(((), 0), adoption.collect_manifest_evidence(self.root))

    def test_tampered_manifest_is_skipped_and_counted(self):
        run = _write_run(self.root, "OK0VUZ", "20260924T083137Z", ["vmadd_address"])
        path = run / "manifest.json"
        raw = bytearray(path.read_bytes())
        raw[len(raw) // 2] ^= 0x01
        path.write_bytes(bytes(raw))
        self.assertEqual(((), 1), adoption.collect_manifest_evidence(self.root))

    def test_a_valid_but_edited_manifest_with_a_stale_sidecar_is_skipped(self):
        run = _write_run(self.root, "OK0VUZ", "20260924T083137Z", ["vmadd_address"])
        path = run / "manifest.json"
        path.write_text(path.read_text().replace("vmadd_address", "other_table"))
        json.loads(path.read_text())  # still valid JSON: only the digest catches it
        self.assertEqual(((), 1), adoption.collect_manifest_evidence(self.root))

    def test_missing_and_malformed_sidecar_are_skipped(self):
        first = _write_run(self.root, "OK0VUZ", "20260924T083137Z", ["a_tbl"])
        second = _write_run(self.root, "OK0VUZ", "20260925T083137Z", ["a_tbl"])
        (first / "manifest.json.sha256").unlink()
        (second / "manifest.json.sha256").write_text("not-a-digest\n")
        self.assertEqual(((), 2), adoption.collect_manifest_evidence(self.root))

    def test_missing_manifest_is_skipped(self):
        (self.root / "OK0VUZ" / "20260924T083137Z").mkdir(parents=True)
        self.assertEqual(((), 1), adoption.collect_manifest_evidence(self.root))

    def test_non_json_manifest_with_a_matching_sidecar_is_skipped(self):
        run = self.root / "OK0VUZ" / "20260924T083137Z"
        run.mkdir(parents=True)
        body = "{not json"
        (run / "manifest.json").write_text(body + "\n")
        (run / "manifest.json.sha256").write_text(
            hashlib.sha256(body.encode()).hexdigest() + "\n"
        )
        self.assertEqual(((), 1), adoption.collect_manifest_evidence(self.root))

    def _digest_matching_manifest(self, body, order="OK0VUZ", run_ts="20260924T083137Z"):
        run = self.root / order / run_ts
        run.mkdir(parents=True)
        (run / "manifest.json").write_text(body + "\n")
        (run / "manifest.json.sha256").write_text(
            hashlib.sha256(body.encode()).hexdigest() + "\n"
        )
        return run

    def test_a_deeply_nested_manifest_with_a_matching_sidecar_is_skipped(self):
        # WR-04: json.loads raises RecursionError here, which is neither a
        # ValueError nor a ManifestFailure; it must count as one skipped run,
        # never abort the whole review.
        self._digest_matching_manifest("[" * 200000 + "]" * 200000)
        _write_run(self.root, "AAA111", "20260901T000000Z", ["tbl_a"])
        found, skipped = adoption.collect_manifest_evidence(self.root)
        self.assertEqual(1, skipped)
        self.assertEqual(["AAA111"], [e.order_id for e in found])

    def test_a_manifest_that_exhausts_memory_is_skipped(self):
        self._digest_matching_manifest('{"schema_version": 1}')
        with mock.patch.object(
            adoption.manifest, "read_manifest", side_effect=MemoryError
        ):
            self.assertEqual(((), 1), adoption.collect_manifest_evidence(self.root))

    def test_run_directory_name_must_equal_the_manifest_timestamp(self):
        run = _write_run(self.root, "OK0VUZ", "20260924T083137Z", ["a_tbl"])
        run.rename(run.parent / "20260925T083137Z")
        self.assertEqual(((), 1), adoption.collect_manifest_evidence(self.root))

    def test_order_directory_name_must_equal_the_manifest_order(self):
        _write_run(self.root, "OK0VUZ", "20260924T083137Z", ["a_tbl"], directory="OTHER1")
        self.assertEqual(((), 1), adoption.collect_manifest_evidence(self.root))

    def test_unsafe_order_directory_name_never_contributes(self):
        _write_run(self.root, "OK0VUZ", "20260924T083137Z", ["a_tbl"], directory="bad-name")
        self.assertEqual(((), 1), adoption.collect_manifest_evidence(self.root))

    def test_a_good_run_survives_beside_bad_ones(self):
        _write_run(self.root, "OK0VUZ", "20260924T083137Z", ["a_tbl"])
        broken = _write_run(self.root, "OK0VUZ", "20260925T083137Z", ["a_tbl"])
        (broken / "manifest.json.sha256").unlink()
        found, skipped = adoption.collect_manifest_evidence(self.root)
        self.assertEqual(1, skipped)
        self.assertEqual(["20260924T083137Z"], [e.run_ts for e in found])

    def test_a_manifest_naming_an_unsafe_target_table_is_skipped(self):
        _write_run(self.root, "OK0VUZ", "20260924T083137Z", ["Bad-Table"])
        self.assertEqual(((), 1), adoption.collect_manifest_evidence(self.root))

    def test_evidence_dataclasses_validate(self):
        for args in (
            ("bad-id", "20260924T083137Z", "a" * 64, ("t",)),
            ("OK0VUZ", "2026", "a" * 64, ("t",)),
            ("OK0VUZ", "20260924T083137Z", "A" * 64, ("t",)),
            ("OK0VUZ", "20260924T083137Z", "a" * 64, ("T",)),
            ("OK0VUZ", "20260924T083137Z", "a" * 64, ("b", "a")),
            ("OK0VUZ", "20260924T083137Z", "a" * 64, ["a"]),
        ):
            with self.subTest(args=args):
                with self.assertRaises(ValueError):
                    adoption.ManifestEvidence(*args)
        for args in (
            ("2026", "a" * 64, "t", "pass", 1),
            ("20260924T083137Z", "a" * 63, "t", "pass", 1),
            ("20260924T083137Z", "a" * 64, "T", "pass", 1),
            ("20260924T083137Z", "a" * 64, "t", "", 1),
            ("20260924T083137Z", "a" * 64, "t", "pass", -1),
            ("20260924T083137Z", "a" * 64, "t", "pass", True),
        ):
            with self.subTest(args=args):
                with self.assertRaises(ValueError):
                    adoption.ValidationEvidence(*args)


class InventoryStatusTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name) / "reports"
        self.root.mkdir()

    def _report(self, name, payload):
        directory = self.root / name
        directory.mkdir()
        text = payload if isinstance(payload, str) else json.dumps(payload)
        (directory / "inventory.json").write_text(text)

    def test_reads_the_newest_report_only(self):
        self._report("20261103T000000000000Z", {"orders": [{"order_id": "OLD111", "status": "x"}]})
        self._report(
            "20261104T020319380902Z",
            {"orders": [{"order_id": "OK0VUZ", "status": "downloadable"}]},
        )
        self.assertEqual({"OK0VUZ": "downloadable"}, dict(adoption.read_inventory_statuses(self.root)))

    def test_newest_malformed_does_not_fall_back_to_an_older_report(self):
        self._report("20261103T000000000000Z", {"orders": [{"order_id": "OLD111", "status": "x"}]})
        self._report("20261104T020319380902Z", "{not json")
        self.assertIsNone(adoption.read_inventory_statuses(self.root))

    def test_a_deeply_nested_inventory_is_none(self):
        # json.loads raises RecursionError, which is not a ValueError; an
        # annotation file must never abort the review.
        self._report("20261104T020319380902Z", "[" * 200000 + "]" * 200000)
        self.assertIsNone(adoption.read_inventory_statuses(self.root))

    def test_an_inventory_that_exhausts_memory_is_none(self):
        self._report("20261104T020319380902Z", '{"orders": []}')
        with mock.patch.object(Path, "read_text", side_effect=MemoryError):
            self.assertIsNone(adoption.read_inventory_statuses(self.root))

    def test_missing_root_and_no_matching_directory_are_none(self):
        self.assertIsNone(adoption.read_inventory_statuses(self.root / "absent"))
        (self.root / "not-a-report").mkdir()
        (self.root / "20261104T02031938090Z").mkdir()  # one digit short
        self.assertIsNone(adoption.read_inventory_statuses(self.root))

    def test_newest_directory_without_inventory_is_none(self):
        self._report("20261103T000000000000Z", {"orders": []})
        (self.root / "20261104T020319380902Z").mkdir()
        self.assertIsNone(adoption.read_inventory_statuses(self.root))

    def test_empty_orders_list_is_an_empty_mapping(self):
        self._report("20261104T020319380902Z", {"orders": []})
        self.assertEqual({}, dict(adoption.read_inventory_statuses(self.root)))

    def test_malformed_shapes_are_none(self):
        good = {"order_id": "OK0VUZ", "status": "ready"}
        for payload in (
            "[]",
            "null",
            "{}",
            {"orders": "x"},
            {"orders": [1]},
            {"orders": [good, {"order_id": "bad-id", "status": "ready"}]},
            {"orders": [{"order_id": 5, "status": "ready"}]},
            {"orders": [{"order_id": "OK0VUZ", "status": None}]},
            {"orders": [{"status": "ready"}]},
            {"orders": [good, good]},
        ):
            with self.subTest(payload=payload):
                directory = self.root / "20261104T020319380902Z"
                directory.mkdir(exist_ok=True)
                text = payload if isinstance(payload, str) else json.dumps(payload)
                (directory / "inventory.json").write_text(text)
                self.assertIsNone(adoption.read_inventory_statuses(self.root))

    def test_the_real_not_yet_known_shape_still_yields_statuses(self):
        self._report(
            "20261104T020319380902Z",
            {
                "collisions": "not_yet_known",
                "orders": [
                    {
                        "order_id": "OK0VUZ",
                        "status": "downloadable",
                        "target_tables": "not_yet_known",
                    }
                ],
            },
        )
        self.assertEqual({"OK0VUZ": "downloadable"}, dict(adoption.read_inventory_statuses(self.root)))


_RUN_A = "20260921T060958Z"
_RUN_B = "20260924T083137Z"
_DIG_A = "a1" * 32
_DIG_B = "b2" * 32


def _me(order, run_ts, digest, *tables):
    return adoption.ManifestEvidence(order, run_ts, digest, tuple(sorted(tables)))


def _ve(run_ts, digest, table, verdict="pass", row_count=100):
    return adoption.ValidationEvidence(run_ts, digest, table, verdict, row_count)


class SuggestOwnerTableTest(unittest.TestCase):
    S = adoption.SuggestionStrength

    def _suggest(self, *, manifests=(), validations=(), inventory=None, sequences=(), rows=100,
                 target="vmadd_address"):
        return adoption.suggest_owner(
            facts=_facts(
                target_table=target,
                row_count=rows,
                sequence_names=tuple(sorted(sequences)),
            ),
            manifests=manifests,
            validations=validations,
            inventory=inventory,
        )

    def test_sequence_run_match_is_the_strongest_tier(self):
        result = self._suggest(
            manifests=[_me("AAA111", _RUN_A, _DIG_A, "vmadd_address")],
            sequences=["vmadd_address_20260921t060958z_gid_seq"],
        )
        self.assertEqual(("AAA111", self.S.SEQUENCE_RUN_MATCH, ()), (
            result.order_id, result.strength, result.competing_order_ids))

    def test_validated_row_count_match(self):
        result = self._suggest(
            manifests=[_me("AAA111", _RUN_A, _DIG_A, "vmadd_address")],
            validations=[_ve(_RUN_A, _DIG_A, "vmadd_address")],
        )
        self.assertEqual(("AAA111", self.S.VALIDATED_ROW_COUNT_MATCH), (result.order_id, result.strength))

    def test_manifest_mentions_table(self):
        result = self._suggest(manifests=[_me("AAA111", _RUN_A, _DIG_A, "vmadd_address")])
        self.assertEqual(("AAA111", self.S.MANIFEST_MENTIONS_TABLE), (result.order_id, result.strength))

    def test_no_evidence_has_no_order_and_no_competitors(self):
        result = self._suggest(manifests=[_me("AAA111", _RUN_A, _DIG_A, "other_table")])
        self.assertEqual((None, self.S.NO_EVIDENCE, ()), (
            result.order_id, result.strength, result.competing_order_ids))
        empty = self._suggest()
        self.assertEqual(self.S.NO_EVIDENCE, empty.strength)

    def test_conflict_at_the_sequence_tier(self):
        # Two orders ran in the same second, so both match the sequence run.
        result = self._suggest(
            manifests=[
                _me("BBB222", _RUN_A, _DIG_B, "vmadd_address"),
                _me("AAA111", _RUN_A, _DIG_A, "vmadd_address"),
            ],
            sequences=["vmadd_address_20260921t060958z_gid_seq"],
        )
        self.assertEqual((None, self.S.CONFLICTING_ORDERS, ("AAA111", "BBB222")), (
            result.order_id, result.strength, result.competing_order_ids))

    def test_conflict_at_the_validation_tier(self):
        result = self._suggest(
            manifests=[
                _me("AAA111", _RUN_A, _DIG_A, "vmadd_address"),
                _me("BBB222", _RUN_B, _DIG_B, "vmadd_address"),
            ],
            validations=[
                _ve(_RUN_A, _DIG_A, "vmadd_address"),
                _ve(_RUN_B, _DIG_B, "vmadd_address"),
            ],
        )
        self.assertEqual((None, self.S.CONFLICTING_ORDERS, ("AAA111", "BBB222")), (
            result.order_id, result.strength, result.competing_order_ids))

    def test_conflict_at_the_manifest_tier(self):
        result = self._suggest(
            manifests=[
                _me("AAA111", _RUN_A, _DIG_A, "vmadd_address"),
                _me("BBB222", _RUN_B, _DIG_B, "vmadd_address"),
            ],
        )
        self.assertEqual((None, self.S.CONFLICTING_ORDERS, ("AAA111", "BBB222")), (
            result.order_id, result.strength, result.competing_order_ids))

    def test_one_order_with_two_runs_is_not_a_conflict(self):
        result = self._suggest(
            manifests=[
                _me("AAA111", _RUN_A, _DIG_A, "vmadd_address"),
                _me("AAA111", _RUN_B, _DIG_B, "vmadd_address"),
            ],
        )
        self.assertEqual(("AAA111", self.S.MANIFEST_MENTIONS_TABLE, ()), (
            result.order_id, result.strength, result.competing_order_ids))

    def test_lower_tier_disagreement_is_listed_as_competing_not_chosen(self):
        result = self._suggest(
            manifests=[
                _me("AAA111", _RUN_A, _DIG_A, "vmadd_address"),
                _me("BBB222", _RUN_B, _DIG_B, "vmadd_address"),
            ],
            sequences=["vmadd_address_20260924t083137z_gid_seq"],
            validations=[_ve(_RUN_A, _DIG_A, "vmadd_address")],
        )
        self.assertEqual(("BBB222", self.S.SEQUENCE_RUN_MATCH, ("AAA111",)), (
            result.order_id, result.strength, result.competing_order_ids))

    def test_sequence_beats_validation_beats_manifest(self):
        manifests = [
            _me("AAA111", _RUN_A, _DIG_A, "vmadd_address"),
            _me("BBB222", _RUN_B, _DIG_B, "vmadd_address"),
        ]
        validations = [_ve(_RUN_A, _DIG_A, "vmadd_address")]
        by_validation = self._suggest(manifests=manifests, validations=validations)
        self.assertEqual(("AAA111", self.S.VALIDATED_ROW_COUNT_MATCH, ("BBB222",)), (
            by_validation.order_id, by_validation.strength, by_validation.competing_order_ids))

    def test_validation_must_match_run_digest_target_verdict_and_count(self):
        manifests = [_me("AAA111", _RUN_A, _DIG_A, "vmadd_address")]
        for label, validation in (
            ("other run", _ve(_RUN_B, _DIG_A, "vmadd_address")),
            ("other digest", _ve(_RUN_A, _DIG_B, "vmadd_address")),
            ("other table", _ve(_RUN_A, _DIG_A, "other_table")),
            ("fail verdict", _ve(_RUN_A, _DIG_A, "vmadd_address", verdict="fail")),
            ("other count", _ve(_RUN_A, _DIG_A, "vmadd_address", row_count=99)),
        ):
            with self.subTest(label):
                result = self._suggest(manifests=manifests, validations=[validation])
                self.assertEqual(self.S.MANIFEST_MENTIONS_TABLE, result.strength)

    def test_sequence_must_match_target_run_and_prefix_exactly(self):
        manifests = [_me("AAA111", _RUN_A, _DIG_A, "vmadd_address")]
        for sequence in (
            "vmadd_address_20260924t083137z_gid_seq",  # another run
            "vmadd_20260921t060958z_gid_seq",  # another table
            "x_vmadd_address_20260921t060958z_gid_seq",  # not a prefix
            "vmadd_address_20260921T060958Z_gid_seq",  # not casefolded
            "vmadd_address_20260921t060958z",  # no trailing underscore
        ):
            with self.subTest(sequence):
                result = self._suggest(manifests=manifests, sequences=[sequence])
                self.assertEqual(self.S.MANIFEST_MENTIONS_TABLE, result.strength)

    def test_inventory_annotation_present_absent_and_none(self):
        manifests = [_me("OK0VUZ", _RUN_B, _DIG_B, "vmadd_address")]
        self.assertEqual(
            "downloadable",
            self._suggest(manifests=manifests, inventory={"OK0VUZ": "downloadable"}).inventory_status,
        )
        self.assertIsNone(self._suggest(manifests=manifests, inventory={"OTHER1": "x"}).inventory_status)
        self.assertIsNone(self._suggest(manifests=manifests, inventory=None).inventory_status)
        self.assertIsNone(self._suggest(inventory={"OK0VUZ": "x"}).inventory_status)

    def test_the_inventory_never_changes_the_chosen_order(self):
        manifests = [_me("OK0VUZ", _RUN_B, _DIG_B, "vmadd_address")]
        base = self._suggest(manifests=manifests)
        annotated = self._suggest(manifests=manifests, inventory={"ZZZ999": "ready"})
        self.assertEqual((base.order_id, base.strength), (annotated.order_id, annotated.strength))

    def test_real_shape_case_reproduces_the_measured_live_evidence(self):
        # A synthetic fixture of the 2026-11-05 measurements: never the live table.
        digest = "3c98fabaacab211a8b91f83631585e9642c1816d0c6322dc137a4146e9b3c62a"
        result = self._suggest(
            rows=4222035,
            manifests=[_me("OK0VUZ", _RUN_B, digest, "vmadd_address")],
            validations=[
                _ve("20260921T060958Z", "e" * 64, "vmadd_address", row_count=4222035),
                _ve(_RUN_B, digest, "vmadd_address", row_count=4222035),
            ],
            sequences=["vmadd_address_20260924t083137z_gid_seq"],
            inventory={"OK0VUZ": "downloadable"},
        )
        self.assertEqual(
            ("OK0VUZ", self.S.SEQUENCE_RUN_MATCH, (), "downloadable"),
            (result.order_id, result.strength, result.competing_order_ids, result.inventory_status),
        )

    def test_suggestion_values_are_validated(self):
        S = self.S
        for args in (
            (None, S.SEQUENCE_RUN_MATCH, (), None),
            ("AAA111", S.NO_EVIDENCE, (), None),
            ("AAA111", S.CONFLICTING_ORDERS, (), None),
            ("AAA111", S.SEQUENCE_RUN_MATCH, ("AAA111",), None),
            ("AAA111", S.SEQUENCE_RUN_MATCH, ("BBB222", "AAA222"), None),
            ("AAA111", "sequence_run_match", (), None),
            ("bad-id", S.SEQUENCE_RUN_MATCH, (), None),
            ("AAA111", S.SEQUENCE_RUN_MATCH, (), 5),
        ):
            with self.subTest(args=args):
                with self.assertRaises(ValueError):
                    adoption.OwnerSuggestion(*args)

    def test_strength_vocabulary_is_closed(self):
        self.assertEqual(
            ["conflicting_orders", "manifest_mentions_table", "no_evidence",
             "sequence_run_match", "validated_row_count_match"],
            sorted(s.value for s in adoption.SuggestionStrength),
        )


if __name__ == "__main__":
    unittest.main()
