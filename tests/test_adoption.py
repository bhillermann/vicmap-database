"""Tests for ``vicmap_acquire.adoption`` (D-118, D-120, D-130).

The schema digest is proven against the server's own SQL on a throwaway
``livetest_*`` table. Nothing here touches schema ``vicmap``, the table
``vmadd_address``, or the repository's real ``runs/`` and ``reports/``: every
fixture lives under a temporary directory or a pid-scoped throwaway schema.
"""

from __future__ import annotations

import hashlib
import os
import unittest

from vicmap_acquire import adoption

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
            ("geom", "POINT", 0),
            ("geom", "POINT", 999000),
            ("geom", "POINT", True),
            ("geom", "POINT", "7899"),
        ):
            with self.subTest(args=args):
                with self.assertRaises(ValueError):
                    adoption.GeometryColumn(*args)

    def test_srid_bounds_are_inclusive(self):
        adoption.GeometryColumn("geom", "POINT", 1)
        adoption.GeometryColumn("geom", "POINT", 998999)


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


if __name__ == "__main__":
    unittest.main()
