"""Live tests of the completion check's two database reads (D-183, D-184, D-186, D-187, D-190).

They run against the local dev database named by ``VICMAP_TEST_POSTGRES_DSN``
(the loader) and ``VICMAP_TEST_POSTGRES_SUPERUSER_DSN``, and skip -- never
fail -- without psycopg or either DSN. Isolation rules:

- The only committed objects are pid-scoped ``livetest_*`` schemas, tables and
  roles. They are dropped in cleanup, and once before setup for the leftovers
  of a crashed run with the same pid. ``vicmap.*`` and every existing role are
  never touched.
- Audit rows (ownership, markers, validation rows) exist only inside a
  superuser transaction that is always rolled back; every ownership target
  passes ``_require_livetest_target``.
- Lock tests use a pid-derived key asserted unequal to ``audit.BATCH_LOCK_KEY``.
- No test module imports another, so the mixin helpers are local copies.
"""

from __future__ import annotations

import os
import unittest
from datetime import datetime, timezone

from vicmap_acquire import audit, publish

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
V2_SCRIPT = os.path.join(REPO_ROOT, "db", "provision_vicmap_audit_v2.sql")

_RUN_TS = "20000101T000000Z"
_DIGEST = "c" * 64


def _require_livetest_target(target: str) -> str:
    """A live test may only ever name a pid-scoped ``livetest_*`` target in the
    shared, schema-agnostic ``vicmap_audit.order_layers``."""

    if not target.startswith("livetest_") or target == "vmadd_address":
        raise AssertionError(f"live ownership target must be livetest_*: {target!r}")
    return target


class _LiveCompletionMixin:
    """Skips, never fails, without psycopg, either DSN or a reachable
    superuser connection."""

    _DSN_ENV_VAR = "VICMAP_TEST_POSTGRES_DSN"
    _SUPERUSER_DSN_ENV_VAR = "VICMAP_TEST_POSTGRES_SUPERUSER_DSN"
    _CONNECT_TIMEOUT_SECONDS = 2
    _READER_PASSWORD = "livetest-reader-pw-c0e1"

    # Three points inside Victoria's WGS84 extent and one far outside it, so
    # the spatial probe's row count proves the envelope filters.
    _VICTORIA_POINTS = ((145.0, -37.0), (144.96, -37.81), (147.0, -36.5))
    _OUTSIDE_POINT = (115.86, -31.95)

    def _require_live(self):
        try:
            import psycopg  # noqa: F401 -- presence probe only
        except ImportError:
            self.skipTest("no psycopg installed -- live completion check skipped")
        if not os.environ.get(self._DSN_ENV_VAR):
            self.skipTest(f"{self._DSN_ENV_VAR} unset -- live check skipped, not failed")
        if not os.environ.get(self._SUPERUSER_DSN_ENV_VAR):
            self.skipTest(
                f"{self._SUPERUSER_DSN_ENV_VAR} unset -- live check skipped, not failed"
            )

    def _superuser_params(self) -> dict:
        from psycopg.conninfo import conninfo_to_dict

        parsed = conninfo_to_dict(os.environ[self._SUPERUSER_DSN_ENV_VAR])
        return {
            "host": str(parsed.get("host") or "127.0.0.1"),
            "port": int(parsed.get("port") or 5432),
            "dbname": str(parsed.get("dbname") or "vicmap"),
            "user": str(parsed.get("user") or "postgres"),
            "password": str(parsed.get("password") or ""),
        }

    def _open_superuser(self, *, autocommit: bool):
        import psycopg

        self._require_live()
        try:
            connection = psycopg.connect(
                os.environ[self._SUPERUSER_DSN_ENV_VAR],
                connect_timeout=self._CONNECT_TIMEOUT_SECONDS,
            )
        except Exception as exc:  # noqa: BLE001 -- any connect failure just skips
            self.skipTest(f"no reachable PostgreSQL superuser connection: {type(exc).__name__}")
        connection.autocommit = autocommit
        self.addCleanup(connection.close)
        return connection

    def _register_fixture_cleanup(self, connection, *, schemas=(), roles=()):
        """Drop exactly the schemas and roles this test made, once now (leftovers
        of a crashed run with the same pid) and again at cleanup."""

        from psycopg import sql

        def _cleanup():
            with connection.cursor() as cur:
                for schema in schemas:
                    cur.execute(
                        sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(
                            sql.Identifier(schema)
                        )
                    )
                for role in roles:
                    cur.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,))
                    if cur.fetchone() is not None:
                        cur.execute(sql.SQL("DROP OWNED BY {}").format(sql.Identifier(role)))
                        cur.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(role)))

        _cleanup()
        self.addCleanup(_cleanup)

    def _create_publish_schema(self, cursor, schema, role):
        """A fresh schema and a LOGIN reader role holding only schema USAGE."""

        from psycopg import sql

        cursor.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
        cursor.execute(
            sql.SQL("CREATE ROLE {} LOGIN PASSWORD {}").format(
                sql.Identifier(role), sql.Literal(self._READER_PASSWORD)
            )
        )
        cursor.execute(
            sql.SQL("GRANT USAGE ON SCHEMA {} TO {}").format(
                sql.Identifier(schema), sql.Identifier(role)
            )
        )

    def _create_point_table(self, cursor, schema, table, *, gist_index, points):
        """A ``(gid bigint PRIMARY KEY, geom geometry(Point, 7899))`` table with
        a GiST index, holding one row per WGS84 point."""

        from psycopg import sql

        cursor.execute(
            sql.SQL(
                "CREATE TABLE {} (gid bigint PRIMARY KEY, geom geometry(Point, 7899))"
            ).format(sql.Identifier(schema, table))
        )
        cursor.execute(
            sql.SQL("CREATE INDEX {} ON {} USING gist (geom)").format(
                sql.Identifier(gist_index), sql.Identifier(schema, table)
            )
        )
        for gid, (lon, lat) in enumerate(points, start=1):
            cursor.execute(
                sql.SQL(
                    "INSERT INTO {} (gid, geom) VALUES (%s, "
                    "ST_Transform(ST_SetSRID(ST_MakePoint(%s, %s), 4326), 7899))"
                ).format(sql.Identifier(schema, table)),
                (gid, lon, lat),
            )

    def _grant_select(self, cursor, schema, table, role):
        from psycopg import sql

        cursor.execute(
            sql.SQL("GRANT SELECT ON {} TO {}").format(
                sql.Identifier(schema, table), sql.Identifier(role)
            )
        )

    def _analyse(self, cursor, schema, table):
        """A fixture step (never the code under test): the planner's estimate
        for the table is its exact row count afterwards."""

        from psycopg import sql

        cursor.execute(sql.SQL("ANALYZE {}").format(sql.Identifier(schema, table)))

    def _policy(self, *, pub_schema, reader_role) -> publish.PublishPolicy:
        """A policy whose loader is the superuser itself, so fixtures need no
        ownership transfers. The reader is the pid-scoped throwaway role."""

        su = self._superuser_params()
        return publish.PublishPolicy(
            host=su["host"],
            port=su["port"],
            dbname=su["dbname"],
            user=su["user"],
            staging_schema=pub_schema.replace("pub", "stg", 1),
            publish_schema=pub_schema,
            target_srid=7899,
            reader_user=reader_role,
            connect_timeout_seconds=self._CONNECT_TIMEOUT_SECONDS,
            statement_timeout_seconds=60,
            lock_timeout_seconds=10,
        )

    def _reader_fixture(self, tag):
        """Committed pid-scoped fixtures for the reader proof: a schema and
        reader role, and six tables -- granted spatial, granted non-spatial,
        revoked (granted, then revoked), dropped after setup, INSERT-granted,
        and a second granted spatial one. Returns (policy, tables) with the
        table names under the keys spatial, plain, revoked, dropped, writable
        and other."""

        from psycopg import sql

        self._require_live()
        pid = os.getpid()
        schema = f"livetest_cpub_{tag}_{pid}"
        role = f"livetest_crdr_{tag}_{pid}"
        names = {
            key: f"livetest_c{tag}{key[:3]}_{pid}"
            for key in ("spatial", "plain", "revoked", "dropped", "writable", "other")
        }
        setup = self._open_superuser(autocommit=True)
        self._register_fixture_cleanup(setup, schemas=(schema,), roles=(role,))
        points = self._VICTORIA_POINTS + (self._OUTSIDE_POINT,)
        with setup.cursor() as cursor:
            self._create_publish_schema(cursor, schema, role)
            for key in ("spatial", "revoked", "dropped", "writable", "other"):
                self._create_point_table(
                    cursor,
                    schema,
                    names[key],
                    gist_index=f"livetest_c{tag}{key[:3]}_gix_{pid}",
                    points=points,
                )
            cursor.execute(
                sql.SQL("CREATE TABLE {} (gid bigint PRIMARY KEY, name text)").format(
                    sql.Identifier(schema, names["plain"])
                )
            )
            cursor.execute(
                sql.SQL("INSERT INTO {} VALUES (1, 'a'), (2, 'b')").format(
                    sql.Identifier(schema, names["plain"])
                )
            )
            for key in ("spatial", "plain", "revoked", "dropped", "writable", "other"):
                self._grant_select(cursor, schema, names[key], role)
                self._analyse(cursor, schema, names[key])
            cursor.execute(
                sql.SQL("REVOKE SELECT ON {} FROM {}").format(
                    sql.Identifier(schema, names["revoked"]), sql.Identifier(role)
                )
            )
            cursor.execute(
                sql.SQL("GRANT INSERT ON {} TO {}").format(
                    sql.Identifier(schema, names["writable"]), sql.Identifier(role)
                )
            )
            cursor.execute(
                sql.SQL("DROP TABLE {}").format(sql.Identifier(schema, names["dropped"]))
            )
        self._fixture_setup = setup
        self._fixture_schema = schema
        self._fixture_role = role
        return self._policy(pub_schema=schema, reader_role=role), names

    def _catalogue_privilege(self, table, privilege):
        """The superuser's own answer: does the reader hold ``privilege`` on
        the table (``None`` when the table does not exist)?"""

        with self._fixture_setup.cursor() as cursor:
            cursor.execute(
                "SELECT to_regclass(%s) IS NOT NULL",
                (f'"{self._fixture_schema}"."{table}"',),
            )
            if cursor.fetchone()[0] is not True:
                return None
            cursor.execute(
                "SELECT has_table_privilege(%s, %s, %s)",
                (self._fixture_role, f'"{self._fixture_schema}"."{table}"', privilege),
            )
            return cursor.fetchone()[0]

    def _provisioned_transaction(self):
        """A non-autocommit superuser cursor that has already executed the v2
        script text. Always rolled back in cleanup: nothing persists."""

        connection = self._open_superuser(autocommit=False)
        self.addCleanup(connection.rollback)
        cursor = connection.cursor()
        self.addCleanup(cursor.close)
        with open(V2_SCRIPT, encoding="utf-8") as handle:
            cursor.execute(handle.read())
        return connection, cursor

    def _require_order_absent(self, cursor, order):
        for relation in ("orders", "run_orders", "outcomes", "order_layers", "artifacts"):
            cursor.execute(
                f"SELECT count(*) FROM vicmap_audit.{relation} WHERE order_id = %s",
                (order,),
            )
            self.assertEqual(
                0, cursor.fetchone()[0], f"the real vicmap_audit.{relation} holds {order}"
            )

    def _own(self, cursor, table, order_id, source="publish", run_ts=_RUN_TS):
        cursor.execute(
            "INSERT INTO vicmap_audit.order_layers "
            "(target_table, order_id, source, run_ts, manifest_digest) "
            "VALUES (%s, %s, %s, %s, %s)",
            (
                _require_livetest_target(table),
                order_id,
                source,
                None if source == "adoption" else run_ts,
                None if source == "adoption" else _DIGEST,
            ),
        )

    def _mark(self, cursor, table, oid, *, run_ts=_RUN_TS, digest=_DIGEST,
              published_at=None):
        cursor.execute(
            "INSERT INTO vicmap_audit.publication (run_ts, manifest_digest, "
            "target_table, table_oid, server_version, published_at) "
            "VALUES (%s, %s, %s, %s, 'livetest', %s)",
            (
                run_ts,
                digest,
                _require_livetest_target(table),
                oid,
                published_at or datetime(2000, 1, 1, tzinfo=timezone.utc),
            ),
        )

    def _validated(self, cursor, table, row_count, *, run_ts=_RUN_TS, digest=_DIGEST):
        cursor.execute(
            "INSERT INTO vicmap_audit.staging_validation "
            "(run_ts, manifest_digest, target_table, staging_table, verdict, "
            "spatial, row_count) VALUES (%s, %s, %s, %s, 'pass', true, %s)",
            (run_ts, digest, _require_livetest_target(table), f"stg_{table}", row_count),
        )

    def _read_only_as_loader(self, cursor):
        """Become the loader, in a non-UTC zone (so a missing UTC conversion
        shows), in a transaction that can no longer write anything."""

        cursor.execute("SET ROLE vicmap_loader")
        cursor.execute("SET TIME ZONE 'Australia/Melbourne'")
        cursor.execute("SET transaction_read_only = on")

    def _table_oid(self, cursor, schema, table):
        cursor.execute("SELECT %s::regclass::oid", (f"{schema}.{table}",))
        return cursor.fetchone()[0]


class CompletionSeamsTracerTest(_LiveCompletionMixin, unittest.TestCase):
    """The tracer: one published table, owned and marked inside a rolled-back
    transaction, reads back as the loader with its OID and loaded count, and a
    real reader login proves it readable with the write denied."""

    def test_one_published_table_is_marked_loaded_and_readable(self):
        self._require_live()
        pid = os.getpid()
        order = "LIV101"
        schema = f"livetest_cpub_{pid}"
        role = f"livetest_crdr_{pid}"
        table = f"livetest_c1_{pid}"

        setup = self._open_superuser(autocommit=True)
        self._register_fixture_cleanup(setup, schemas=(schema,), roles=(role,))
        with setup.cursor() as cursor:
            self._create_publish_schema(cursor, schema, role)
            self._create_point_table(
                cursor,
                schema,
                table,
                gist_index=f"livetest_c1_gix_{pid}",
                points=self._VICTORIA_POINTS + (self._OUTSIDE_POINT,),
            )
            self._grant_select(cursor, schema, table, role)
            self._analyse(cursor, schema, table)

        connection, cursor = self._provisioned_transaction()
        self._require_order_absent(cursor, order)
        oid = self._table_oid(cursor, schema, table)
        audit.record_order(cursor, order_id=order)
        self._own(cursor, table, order)
        self._mark(cursor, table, oid)
        self._validated(cursor, table, 4)
        self._read_only_as_loader(cursor)

        snapshot = audit.read_completion_audit(
            cursor, order_ids=(order,), publish_schema=schema
        )

        self.assertEqual(1, len(snapshot))
        self.assertEqual(order, snapshot[0].order_id)
        self.assertEqual(1, len(snapshot[0].tables))
        owned = snapshot[0].tables[0]
        self.assertEqual(table, owned.target_table)
        self.assertEqual("publish", owned.source)
        self.assertEqual(oid, owned.live_oid)
        self.assertEqual(oid, owned.marker_oid)
        self.assertEqual(_RUN_TS, owned.marker_run_ts)
        self.assertEqual(4, owned.loaded_row_count)

        policy = self._policy(pub_schema=schema, reader_role=role)
        proofs = publish.verify_reader_tables(
            policy, reader_password=self._READER_PASSWORD, tables=(table,)
        )

        self.assertEqual(1, len(proofs))
        proof = proofs[0]
        self.assertEqual(table, proof.target_table)
        self.assertIs(True, proof.select_ok)
        self.assertIsNone(proof.failure)
        self.assertIs(True, proof.spatial)
        self.assertEqual(len(self._VICTORIA_POINTS), proof.spatial_row_count)
        self.assertIs(True, proof.write_denied)
        self.assertEqual(4, proof.reltuples)


class ReaderTablesLiveTest(_LiveCompletionMixin, unittest.TestCase):
    """verify_reader_tables from a real reader login against committed
    pid-scoped fixtures."""

    def _prove(self, tag, keys):
        policy, names = self._reader_fixture(tag)
        proofs = publish.verify_reader_tables(
            policy,
            reader_password=self._READER_PASSWORD,
            tables=tuple(names[key] for key in keys),
        )
        return names, proofs

    def test_granted_spatial_table(self):
        names, (proof,) = self._prove("a", ("spatial",))
        self.assertEqual(names["spatial"], proof.target_table)
        self.assertIs(True, proof.select_ok)
        self.assertIsNone(proof.failure)
        self.assertIs(True, proof.spatial)
        self.assertEqual(len(self._VICTORIA_POINTS), proof.spatial_row_count)
        self.assertIs(True, proof.write_denied)
        self.assertEqual(4, proof.reltuples)

    def test_granted_non_spatial_table(self):
        _, (proof,) = self._prove("b", ("plain",))
        self.assertIs(True, proof.select_ok)
        self.assertIsNone(proof.failure)
        self.assertIs(False, proof.spatial)
        self.assertIsNone(proof.spatial_row_count)
        self.assertIs(True, proof.write_denied)
        self.assertEqual(2, proof.reltuples)

    def test_revoked_table_is_select_denied(self):
        _, (proof,) = self._prove("c", ("revoked",))
        self.assertIs(False, proof.select_ok)
        self.assertEqual("select_denied", proof.failure)
        self.assertIs(False, proof.spatial)
        self.assertIsNone(proof.spatial_row_count)
        self.assertIsNone(proof.write_denied)
        # The catalogue is world readable, so the estimate is still there.
        self.assertEqual(4, proof.reltuples)

    def test_dropped_table_is_table_missing(self):
        _, (proof,) = self._prove("d", ("dropped",))
        self.assertIs(False, proof.select_ok)
        self.assertEqual("table_missing", proof.failure)
        self.assertIsNone(proof.write_denied)
        self.assertIsNone(proof.reltuples)

    def test_insert_granted_reader_is_recorded_not_raised(self):
        names, (proof,) = self._prove("e", ("writable",))
        self.assertIs(True, proof.select_ok)
        self.assertIsNone(proof.failure)
        self.assertIs(False, proof.write_denied)
        # The zero-row probe left the table exactly as it was.
        with self._fixture_setup.cursor() as cursor:
            cursor.execute(
                f'SELECT count(*) FROM "{self._fixture_schema}"."{names["writable"]}"'
            )
            self.assertEqual(4, cursor.fetchone()[0])

    def test_a_revoked_middle_table_does_not_poison_its_neighbours(self):
        names, proofs = self._prove("f", ("spatial", "revoked", "plain"))
        self.assertEqual(
            (names["spatial"], names["revoked"], names["plain"]),
            tuple(proof.target_table for proof in proofs),
        )
        first, middle, last = proofs
        self.assertIs(True, first.select_ok)
        self.assertEqual(len(self._VICTORIA_POINTS), first.spatial_row_count)
        self.assertIs(True, first.write_denied)
        self.assertEqual("select_denied", middle.failure)
        self.assertIs(True, last.select_ok)
        self.assertIsNone(last.failure)
        self.assertIs(True, last.write_denied)

    def test_a_wrong_password_is_reader_role_unavailable_without_driver_text(self):
        policy, names = self._reader_fixture("g")
        with self.assertRaises(publish.ReaderRoleUnavailable) as caught:
            publish.verify_reader_tables(
                policy, reader_password="not-the-password", tables=(names["spatial"],)
            )
        self.assertEqual("reader_role_unavailable", str(caught.exception))
        self.assertIsNone(caught.exception.__cause__)
        self.assertTrue(caught.exception.__suppress_context__)


class ReaderTablesPrivilegeOracleTest(_LiveCompletionMixin, unittest.TestCase):
    """Every proof from one call over all six fixtures agrees with the
    superuser's own has_table_privilege answers."""

    def test_every_proof_matches_the_catalogue(self):
        policy, names = self._reader_fixture("o")
        order = tuple(names[key] for key in sorted(names))
        proofs = publish.verify_reader_tables(
            policy, reader_password=self._READER_PASSWORD, tables=order
        )

        self.assertEqual(order, tuple(proof.target_table for proof in proofs))
        seen_denied = seen_missing = seen_writable = 0
        for proof in proofs:
            can_select = self._catalogue_privilege(proof.target_table, "SELECT")
            if can_select is None:
                seen_missing += 1
                self.assertIs(False, proof.select_ok, proof.target_table)
                self.assertEqual("table_missing", proof.failure)
                continue
            self.assertIs(can_select, proof.select_ok, proof.target_table)
            if not can_select:
                seen_denied += 1
                self.assertEqual("select_denied", proof.failure)
                self.assertIsNone(proof.write_denied)
                continue
            can_insert = self._catalogue_privilege(proof.target_table, "INSERT")
            seen_writable += can_insert
            self.assertIs(not can_insert, proof.write_denied, proof.target_table)
        self.assertEqual((1, 1, 1), (seen_denied, seen_missing, seen_writable))


if __name__ == "__main__":
    unittest.main()
