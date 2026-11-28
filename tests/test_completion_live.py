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

import contextlib
import dataclasses
import io
import json
import os
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from pathlib import Path
from unittest import mock

import check_baseline
from vicmap_acquire import audit, completion_runtime, publish
from vicmap_acquire.graph import MessageMetadata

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
              published_at=None, recorded_at=None):
        cursor.execute(
            "INSERT INTO vicmap_audit.publication (run_ts, manifest_digest, "
            "target_table, table_oid, server_version, published_at, recorded_at) "
            "VALUES (%s, %s, %s, %s, 'livetest', %s, COALESCE(%s, now()))",
            (
                run_ts,
                digest,
                _require_livetest_target(table),
                oid,
                published_at or datetime(2000, 1, 1, tzinfo=timezone.utc),
                recorded_at,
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

    def _transaction_with_tables(self, tag, count):
        """A provisioned, rolled-back transaction holding a schema and ``count``
        small tables created inside it (nothing is committed). Returns
        (cursor, schema, names, oids); the cursor is still the superuser."""

        from psycopg import sql

        pid = os.getpid()
        schema = f"livetest_caud_{tag}_{pid}"
        connection, cursor = self._provisioned_transaction()
        cursor.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
        names, oids = [], []
        for index in range(count):
            name = f"livetest_c{tag}{index}_{pid}"
            cursor.execute(
                sql.SQL("CREATE TABLE {} (gid bigint)").format(sql.Identifier(schema, name))
            )
            names.append(name)
            oids.append(self._table_oid(cursor, schema, name))
        return cursor, schema, names, oids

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
        with self.assertRaises(publish.ReaderLoginRefused) as caught:
            publish.verify_reader_tables(
                policy, reader_password="not-the-password", tables=(names["spatial"],)
            )
        self.assertEqual("reader_role_unavailable", str(caught.exception))
        self.assertIsNone(caught.exception.__cause__)
        self.assertTrue(caught.exception.__suppress_context__)

    def test_wr03_a_missing_role_is_a_refused_login(self):
        policy, names = self._reader_fixture("h")
        missing = dataclasses.replace(policy, reader_user=policy.reader_user + "_absent")
        with self.assertRaises(publish.ReaderLoginRefused):
            publish.verify_reader_tables(
                missing, reader_password=self._READER_PASSWORD, tables=(names["spatial"],)
            )

    def test_wr03_an_unreachable_server_is_not_a_refused_login(self):
        # Port 1 on the loopback host refuses the connection outright: a
        # network fault, which must not be reported as a login the server
        # refused.
        policy, names = self._reader_fixture("i")
        unreachable = dataclasses.replace(policy, host="127.0.0.1", port=1)
        with self.assertRaises(publish.ReaderRoleUnavailable) as caught:
            publish.verify_reader_tables(
                unreachable,
                reader_password=self._READER_PASSWORD,
                tables=(names["spatial"],),
            )
        self.assertNotIsInstance(caught.exception, publish.ReaderLoginRefused)
        self.assertEqual("reader_role_unavailable", str(caught.exception))
        self.assertIsNone(caught.exception.__cause__)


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


class CompletionAuditLiveTest(_LiveCompletionMixin, unittest.TestCase):
    """read_completion_audit as the loader, in a read-only rolled-back
    transaction over tables created inside that transaction."""

    def _snapshot(self, cursor, schema, orders):
        self._read_only_as_loader(cursor)
        return audit.read_completion_audit(cursor, order_ids=orders, publish_schema=schema)

    def test_orders_and_tables_are_sorted(self):
        self._require_live()
        cursor, schema, names, oids = self._transaction_with_tables("s", 3)
        for order in ("LIV211", "LIV212"):
            self._require_order_absent(cursor, order)
            audit.record_order(cursor, order_id=order)
        # Claimed out of order: the second order's tables first, reversed.
        self._own(cursor, names[2], "LIV212")
        self._own(cursor, names[1], "LIV212")
        self._own(cursor, names[0], "LIV211")

        snapshot = self._snapshot(cursor, schema, ("LIV212", "LIV211"))

        self.assertEqual(("LIV211", "LIV212"), tuple(o.order_id for o in snapshot))
        self.assertEqual((names[0],), tuple(t.target_table for t in snapshot[0].tables))
        self.assertEqual(
            tuple(sorted((names[1], names[2]))),
            tuple(t.target_table for t in snapshot[1].tables),
        )

    def test_a_table_without_a_marker_reports_only_its_live_oid(self):
        self._require_live()
        cursor, schema, names, oids = self._transaction_with_tables("n", 1)
        self._require_order_absent(cursor, "LIV221")
        audit.record_order(cursor, order_id="LIV221")
        self._own(cursor, names[0], "LIV221")

        (order,) = self._snapshot(cursor, schema, ("LIV221",))

        self.assertEqual(
            (audit.CompletionTableAudit(names[0], "publish", oids[0], None, None, None),),
            order.tables,
        )

    def test_the_newest_marker_decides_the_oid_run_and_count(self):
        self._require_live()
        cursor, schema, names, oids = self._transaction_with_tables("m", 3)
        for order in ("LIV231", "LIV232", "LIV233"):
            self._require_order_absent(cursor, order)
            audit.record_order(cursor, order_id=order)
        older = datetime(2000, 1, 1, tzinfo=timezone.utc)
        newer = datetime(2000, 2, 1, tzinfo=timezone.utc)
        # Republished: the newer marker by published_at wins, though its run_ts
        # sorts lower.
        self._own(cursor, names[0], "LIV231")
        self._mark(cursor, names[0], 1, run_ts="20000301T000000Z", published_at=older)
        self._validated(cursor, names[0], 3, run_ts="20000301T000000Z")
        self._mark(cursor, names[0], oids[0], run_ts="20000101T000000Z", published_at=newer)
        self._validated(cursor, names[0], 9, run_ts="20000101T000000Z")
        # Same published_at: the later recorded_at wins over a larger run_ts.
        self._own(cursor, names[1], "LIV232")
        self._mark(cursor, names[1], 1, run_ts="20000302T000000Z", published_at=older,
                   recorded_at=datetime(2000, 1, 2, tzinfo=timezone.utc))
        self._validated(cursor, names[1], 5, run_ts="20000302T000000Z")
        self._mark(cursor, names[1], oids[1], run_ts="20000102T000000Z", published_at=older,
                   recorded_at=datetime(2000, 1, 3, tzinfo=timezone.utc))
        self._validated(cursor, names[1], 6, run_ts="20000102T000000Z")
        # Same published_at and recorded_at: the larger run_ts wins.
        self._own(cursor, names[2], "LIV233")
        self._mark(cursor, names[2], 1, run_ts="20000103T000000Z", published_at=older,
                   recorded_at=older)
        self._validated(cursor, names[2], 7, run_ts="20000103T000000Z")
        self._mark(cursor, names[2], oids[2], run_ts="20000104T000000Z", published_at=older,
                   recorded_at=older)
        self._validated(cursor, names[2], 8, run_ts="20000104T000000Z")

        first, second, third = self._snapshot(
            cursor, schema, ("LIV231", "LIV232", "LIV233")
        )

        (a,), (b,), (c,) = first.tables, second.tables, third.tables
        self.assertEqual((oids[0], "20000101T000000Z", 9),
                         (a.marker_oid, a.marker_run_ts, a.loaded_row_count))
        self.assertEqual((oids[1], "20000102T000000Z", 6),
                         (b.marker_oid, b.marker_run_ts, b.loaded_row_count))
        self.assertEqual((oids[2], "20000104T000000Z", 8),
                         (c.marker_oid, c.marker_run_ts, c.loaded_row_count))

    def test_an_adoption_only_table_has_no_marker(self):
        self._require_live()
        cursor, schema, names, oids = self._transaction_with_tables("a", 1)
        self._require_order_absent(cursor, "LIV241")
        audit.record_order(cursor, order_id="LIV241")
        self._own(cursor, names[0], "LIV241", source="adoption")

        (order,) = self._snapshot(cursor, schema, ("LIV241",))

        (table,) = order.tables
        self.assertEqual("adoption", table.source)
        self.assertEqual(oids[0], table.live_oid)
        self.assertIsNone(table.marker_oid)
        self.assertIsNone(table.marker_run_ts)
        self.assertIsNone(table.loaded_row_count)

    def test_a_marker_without_a_validation_row_has_no_loaded_count(self):
        self._require_live()
        cursor, schema, names, oids = self._transaction_with_tables("v", 1)
        self._require_order_absent(cursor, "LIV251")
        audit.record_order(cursor, order_id="LIV251")
        self._own(cursor, names[0], "LIV251")
        self._mark(cursor, names[0], oids[0])
        # A validation row for the same table but another run is not its count.
        self._validated(cursor, names[0], 99, run_ts="20000909T000000Z")

        (order,) = self._snapshot(cursor, schema, ("LIV251",))

        (table,) = order.tables
        self.assertEqual(oids[0], table.marker_oid)
        self.assertIsNone(table.loaded_row_count)

    def test_a_dropped_table_has_no_live_oid_and_a_replaced_one_reports_both(self):
        from psycopg import sql

        self._require_live()
        cursor, schema, names, oids = self._transaction_with_tables("d", 2)
        self._require_order_absent(cursor, "LIV261")
        audit.record_order(cursor, order_id="LIV261")
        for name, oid in ((names[0], oids[0]), (names[1], oids[0])):
            self._own(cursor, name, "LIV261")
            self._mark(cursor, name, oid)
        cursor.execute(sql.SQL("DROP TABLE {}").format(sql.Identifier(schema, names[0])))
        # names[1] still exists but carries a different OID than its marker.

        (order,) = self._snapshot(cursor, schema, ("LIV261",))

        by_name = {t.target_table: t for t in order.tables}
        self.assertIsNone(by_name[names[0]].live_oid)
        self.assertEqual(oids[0], by_name[names[0]].marker_oid)
        self.assertEqual(oids[1], by_name[names[1]].live_oid)
        self.assertEqual(oids[0], by_name[names[1]].marker_oid)
        self.assertNotEqual(by_name[names[1]].live_oid, by_name[names[1]].marker_oid)

    def test_the_last_run_and_the_last_published_delivery_are_returned(self):
        self._require_live()
        cursor, schema, names, oids = self._transaction_with_tables("l", 1)
        order = "LIV271"
        self._require_order_absent(cursor, order)
        pid = os.getpid()
        digest = f"{pid:064x}"
        fingerprint = f"{pid:016x}"
        older_run = f"20000101T000000{pid % 1000000:06d}Z"
        newer_run = f"20000102T000000{pid % 1000000:06d}Z"
        audit.record_order(cursor, order_id=order)
        audit.record_artifact(
            cursor,
            artifact_sha256=digest,
            order_id=order,
            byte_count=1,
            origin="operator_zip",
            message_fingerprint=fingerprint,
        )
        audit.record_outcome(
            cursor, order_id=order, artifact_sha256=digest, run_ts=_RUN_TS,
            status="published", reason=None,
        )
        for run_id, status, reason in (
            (older_run, "failed", "download_expired_or_missing"),
            (newer_run, "published", None),
        ):
            audit.record_run_order(
                cursor,
                audit.RunOrderRecord(
                    run_id=run_id, order_id=order, status=status, reason=reason,
                    artifact_sha256=None, message_fingerprint=None, run_ts=None,
                    review_ack=(), target_table=None, owner_order_id=None,
                    link_age_seconds=None, download_result=None,
                ),
            )
        self._own(cursor, names[0], order)
        self._mark(cursor, names[0], oids[0])

        (snapshot,) = self._snapshot(cursor, schema, (order,))

        self.assertEqual(newer_run, snapshot.last_run.run_id)
        self.assertEqual("published", snapshot.last_run.status)
        self.assertEqual(
            (digest, fingerprint, _RUN_TS, "published"),
            (snapshot.last_published.artifact_sha256,
             snapshot.last_published.message_fingerprint,
             snapshot.last_published.run_ts,
             snapshot.last_published.status),
        )

    def test_an_order_with_no_ownership_row_has_no_tables_and_no_orders_gives_none(self):
        self._require_live()
        cursor, schema, _, _ = self._transaction_with_tables("e", 0)
        self._require_order_absent(cursor, "LIV281")

        self._read_only_as_loader(cursor)
        (order,) = audit.read_completion_audit(
            cursor, order_ids=("LIV281",), publish_schema=schema
        )
        self.assertEqual((), order.tables)
        self.assertIsNone(order.last_run)
        self.assertIsNone(order.last_published)
        self.assertEqual(
            (), audit.read_completion_audit(cursor, order_ids=(), publish_schema=schema)
        )


class _CountingCursor:
    """Delegates to a real cursor and records each statement's text."""

    def __init__(self, cursor):
        self._cursor = cursor
        self.statements = []

    def execute(self, query, params=None):
        self.statements.append(query if isinstance(query, str) else query.as_string(None))
        return self._cursor.execute(query, params)

    def fetchone(self):
        return self._cursor.fetchone()

    def fetchall(self):
        return self._cursor.fetchall()


class CompletionAuditCountOracleTest(_LiveCompletionMixin, unittest.TestCase):
    """The seeded loaded count equals a superuser's exact count of the fixture,
    and the audit read returns it without issuing any counting statement."""

    def test_the_loaded_count_is_the_exact_count_and_nothing_is_counted(self):
        from psycopg import sql

        self._require_live()
        pid = os.getpid()
        order = "LIV291"
        schema = f"livetest_cpub_cnt_{pid}"
        role = f"livetest_crdr_cnt_{pid}"
        table = f"livetest_ccnt_{pid}"
        setup = self._open_superuser(autocommit=True)
        self._register_fixture_cleanup(setup, schemas=(schema,), roles=(role,))
        with setup.cursor() as cursor:
            self._create_publish_schema(cursor, schema, role)
            self._create_point_table(
                cursor, schema, table, gist_index=f"livetest_ccnt_gix_{pid}",
                points=self._VICTORIA_POINTS + (self._OUTSIDE_POINT,),
            )
            cursor.execute(
                sql.SQL("SELECT count(*) FROM {}").format(sql.Identifier(schema, table))
            )
            exact = cursor.fetchone()[0]

        connection, cursor = self._provisioned_transaction()
        self._require_order_absent(cursor, order)
        oid = self._table_oid(cursor, schema, table)
        audit.record_order(cursor, order_id=order)
        self._own(cursor, table, order)
        self._mark(cursor, table, oid)
        self._validated(cursor, table, exact)
        self._read_only_as_loader(cursor)
        recording = _CountingCursor(cursor)

        (snapshot,) = audit.read_completion_audit(
            recording, order_ids=(order,), publish_schema=schema
        )

        self.assertEqual(4, exact)
        self.assertEqual(exact, snapshot.tables[0].loaded_row_count)
        self.assertTrue(recording.statements)
        for text in recording.statements:
            self.assertNotIn("count(", text.lower())


class BatchLockProbeLiveTest(_LiveCompletionMixin, unittest.TestCase):
    """read_batch_lock_held sees a lock another session holds, without taking
    it. The key is pid-derived and never the production key."""

    _RELEASE_DEADLINE_SECONDS = 10.0

    def _policy_and_password(self):
        from psycopg.conninfo import conninfo_to_dict

        self._require_live()
        info = conninfo_to_dict(os.environ[self._DSN_ENV_VAR])
        if not info.get("host") or not info.get("user") or not info.get("dbname"):
            self.skipTest("the loader DSN does not name host, user and dbname")
        policy = audit.AuditPolicy(
            host=info["host"],
            port=int(info.get("port", 5432)),
            dbname=info["dbname"],
            user=info["user"],
            publish_schema="vicmap",
            connect_timeout_seconds=5,
            statement_timeout_seconds=60,
            lock_timeout_seconds=10,
        )
        return policy, info.get("password", "")

    def _held(self, policy, password, key):
        with audit.read_transaction(policy, password) as cursor:
            return audit.read_batch_lock_held(cursor, key=key)

    def test_the_probe_sees_a_held_key_only_while_it_is_held(self):
        policy, password = self._policy_and_password()
        pid = os.getpid()
        key = (0x4C495645, pid)
        other = (0x4C495646, pid)
        self.assertNotEqual(audit.BATCH_LOCK_KEY, key)
        self.assertNotEqual(audit.BATCH_LOCK_KEY[0], key[0])

        self.assertIs(False, self._held(policy, password, key))

        holder = audit.acquire_batch_lock(
            policy, password, key=key, application_name=f"livetest_cprobe_{pid}"
        )
        self.addCleanup(holder.close)
        self.assertIs(True, self._held(policy, password, key))
        self.assertIs(False, self._held(policy, password, other))
        # Probing took nothing: the holder still holds, and a second probe agrees.
        holder.check_alive()
        self.assertIs(True, self._held(policy, password, key))

        holder.close()
        deadline = time.monotonic() + self._RELEASE_DEADLINE_SECONDS
        while self._held(policy, password, key):
            self.assertLess(time.monotonic(), deadline, "the lock was not released")
            time.sleep(0.05)
        self.assertIs(False, self._held(policy, password, key))


_SENDER = "noreply@datashare.maps.vic.gov.au"
_MAILBOX = "automations@vegetationlink.com.au"
_AUTH_RESULTS = (
    "mx.microsoft.com 1; "
    "spf=pass smtp.mailfrom=maps.vic.gov.au;"
    "dkim=pass (signature was verified) header.d=maps.vic.gov.au;"
    "dmarc=pass action=none header.from=datashare.maps.vic.gov.au;"
    "compauth=pass reason=100"
)
_REFERENCE_TIME = datetime(2026, 9, 30, 5, 0, tzinfo=timezone.utc)
_LOADER_PASSWORD = "livetest-loader-pw-77aa"


def _config_text(*, host, port, dbname, user, publish_schema, reader_user) -> str:
    return f"""[mailbox]
address = "{_MAILBOX}"
folder = "Inbox"
allowed_senders = ["{_SENDER}"]
allowed_order_ids = ["OK0VUZ"]
lookback_days = 15
allow_order_id_mismatch = false
required_authentication_results = ["dkim", "dmarc", "compauth"]

[download]
allowed_hosts = ["s3.ap-southeast-2.amazonaws.com"]
max_bytes = 10737418240
connect_timeout_seconds = 10
read_timeout_seconds = 60
progress_interval_seconds = 5
max_redirects = 5
fingerprint_hex_chars = 16
output_dir = "artifacts"
allowed_url_prefixes = ["https://s3.ap-southeast-2.amazonaws.com/cl-isd-prd-datashare-s3-delivery/"]

[extraction]
run_dir = "runs"
max_total_bytes = 10737418240
max_member_bytes = 4294967296
max_member_count = 4096
max_compression_ratio = 200

[discovery]
supported_formats = ["OpenFileGDB"]
ogrinfo_timeout_seconds = 60

[database]
host = "{host}"
port = {port}
dbname = "{dbname}"
user = "{user}"
staging_schema = "vicmap_staging"
publish_schema = "{publish_schema}"
target_srid = 7899
index_columns = ["pfi"]
gt = 20000
connect_timeout_seconds = 10
statement_timeout_seconds = 3600
lock_timeout_seconds = 30
reader_user = "{reader_user}"

[inventory]
expiry_margin_seconds = 3600
link_retention_days = 7
report_dir = "reports"
"""


def _ready_message(order_id):
    signed_at = _REFERENCE_TIME - timedelta(hours=1)
    url = (
        "https://s3.ap-southeast-2.amazonaws.com/cl-isd-prd-datashare-s3-delivery/"
        f"test/Order_{order_id}.zip"
        "?X-Amz-Algorithm=AWS4-HMAC-SHA256"
        f"&X-Amz-Date={signed_at.strftime('%Y%m%dT%H%M%SZ')}"
        "&X-Amz-Expires=604800"
        "&X-Amz-SignedHeaders=host"
        f"&X-Amz-Signature={'ab' * 32}"
    )
    subject = f"Your DataShare Order {order_id} is ready to download"
    message = EmailMessage()
    message["From"] = _SENDER
    message["To"] = _MAILBOX
    message["Subject"] = subject
    message["Authentication-Results"] = _AUTH_RESULTS
    message.set_content(f"Your order is ready.\n\nDownload: {url}\n")
    metadata = MessageMetadata(
        graph_message_id=f"graph-id-{order_id}",
        received_datetime_utc=_REFERENCE_TIME - timedelta(hours=1),
        sender=_SENDER,
        subject=subject,
    )
    return metadata, message.as_bytes()


class _FakeInbox:
    """A fake mailbox with one fresh ready message; counts its factory calls
    and can run a hook when the scan builds its graph."""

    def __init__(self, order_id, *, on_factory=None):
        metadata, mime = _ready_message(order_id)
        self._metadata = [metadata]
        self._mime = {metadata.graph_message_id: mime}
        self._on_factory = on_factory
        self.factory_calls = 0

    def factory(self, **kwargs):
        self.factory_calls += 1
        if self._on_factory is not None:
            self._on_factory()
        return self

    def iter_message_metadata(self, cutoff_utc):
        yield from self._metadata

    def get_message_mime(self, graph_message_id):
        return self._mime[graph_message_id]


class CheckBaselineLiveTest(_LiveCompletionMixin, unittest.TestCase):
    """``check_baseline.main`` end to end over a fake inbox, the real scan, the
    real audit SQL (as the loader, in a rolled-back read-only transaction) and
    a real reader login. Only ``audit.read_transaction`` is replaced, by the
    rolled-back superuser transaction that holds the seeded audit rows."""

    _ORDER = "LIV201"

    def setUp(self):
        self._require_live()
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.pid = os.getpid()
        self.key = (0x4C495647, self.pid)
        self.assertNotEqual(audit.BATCH_LOCK_KEY, self.key)
        self.assertNotEqual(audit.BATCH_LOCK_KEY[0], self.key[0])

    def _loader_info(self):
        from psycopg.conninfo import conninfo_to_dict

        info = conninfo_to_dict(os.environ[self._DSN_ENV_VAR])
        if not info.get("host") or not info.get("user") or not info.get("dbname"):
            self.skipTest("the loader DSN does not name host, user and dbname")
        return info

    def _fixture(self, *, validated_count=4):
        """A committed pid-scoped schema, reader role and one analysed 4-row
        table, plus a rolled-back transaction holding the order's ownership
        row, marker (the real table OID) and validation row. Returns the
        cursor, already the read-only loader."""

        pid = self.pid
        self.schema = f"livetest_cpub_e2e_{pid}"
        self.role = f"livetest_crdr_e2e_{pid}"
        self.table = f"livetest_ce2e_{pid}"
        self.setup = self._open_superuser(autocommit=True)
        self._register_fixture_cleanup(
            self.setup, schemas=(self.schema,), roles=(self.role,)
        )
        with self.setup.cursor() as cursor:
            self._create_publish_schema(cursor, self.schema, self.role)
            self._create_point_table(
                cursor,
                self.schema,
                self.table,
                gist_index=f"livetest_ce2e_gix_{pid}",
                points=self._VICTORIA_POINTS + (self._OUTSIDE_POINT,),
            )
            self._grant_select(cursor, self.schema, self.table, self.role)
            self._analyse(cursor, self.schema, self.table)

        self.connection, cursor = self._provisioned_transaction()
        self._require_order_absent(cursor, self._ORDER)
        self.oid = self._table_oid(cursor, self.schema, self.table)
        audit.record_order(cursor, order_id=self._ORDER)
        self._own(cursor, self.table, self._ORDER)
        self._mark(cursor, self.table, self.oid)
        self._validated(cursor, self.table, validated_count)
        self.cursor = cursor
        return cursor

    def _audit_counts(self, cursor):
        cursor.execute(
            "SELECT tablename FROM pg_tables WHERE schemaname = 'vicmap_audit' "
            "ORDER BY tablename"
        )
        tables = [row[0] for row in cursor.fetchall()]
        counts = {}
        for name in tables:
            cursor.execute(f"SELECT count(*) FROM vicmap_audit.{name}")
            counts[name] = cursor.fetchone()[0]
        return counts

    def _schema_tables(self):
        with self.setup.cursor() as cursor:
            cursor.execute(
                "SELECT tablename FROM pg_tables WHERE schemaname = %s ORDER BY tablename",
                (self.schema,),
            )
            return [row[0] for row in cursor.fetchall()]

    def _write_config(self):
        info = self._loader_info()
        su = self._superuser_params()
        path = self.root / "vicmap.toml"
        path.write_text(
            _config_text(
                host=su["host"],
                port=su["port"],
                dbname=su["dbname"],
                user=str(info["user"]),
                publish_schema=self.schema,
                reader_user=self.role,
            ),
            encoding="utf-8",
        )
        return path

    def _runtime_factory(self):
        def build(config_path, environ, *, graph_factory, clock):
            return completion_runtime.production_completion_runtime(
                config_path,
                environ,
                graph_factory=graph_factory,
                clock=clock,
                lock_key=self.key,
            )

        return build

    def _run(self, *, reader_password=None, inbox=None):
        config = self._write_config()
        inbox = _FakeInbox(self._ORDER) if inbox is None else inbox
        self.inbox = inbox
        entered = []
        cursor = self.cursor

        @contextlib.contextmanager
        def fake_read_transaction(policy, password):
            entered.append((policy, password))
            yield cursor

        environ = {
            "VICMAP_DB_PASSWORD": _LOADER_PASSWORD,
            "VICMAP_READER_PASSWORD": (
                self._READER_PASSWORD if reader_password is None else reader_password
            ),
        }
        stdout, stderr = io.StringIO(), io.StringIO()
        with mock.patch.object(audit, "read_transaction", fake_read_transaction):
            with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                code = check_baseline.main(
                    ["--config", str(config)],
                    environ=environ,
                    graph_factory=inbox.factory,
                    clock=lambda: _REFERENCE_TIME,
                    runtime_factory=self._runtime_factory(),
                )
        self.entered = entered
        self.config_path = config
        return code, stdout.getvalue(), stderr.getvalue()

    def _completion_json(self):
        (directory,) = sorted((self.root / "reports").iterdir())
        return json.loads((directory / "completion.json").read_text("utf-8"))

    def _lines(self, text):
        return [json.loads(line) for line in text.splitlines() if line.strip()]

    def _assert_no_secret(self, *texts):
        su = self._superuser_params()
        for text in texts:
            for secret in (
                _LOADER_PASSWORD,
                self._READER_PASSWORD,
                su["host"],
                str(self.config_path),
                "://",
            ):
                self.assertNotIn(secret, text)

    def _holder(self):
        info = self._loader_info()
        policy = audit.AuditPolicy(
            host=info["host"],
            port=int(info.get("port", 5432)),
            dbname=info["dbname"],
            user=info["user"],
            publish_schema="vicmap",
            connect_timeout_seconds=5,
            statement_timeout_seconds=60,
            lock_timeout_seconds=10,
        )
        holder = audit.acquire_batch_lock(
            policy,
            info.get("password", ""),
            key=self.key,
            application_name=f"livetest_cchk_{self.pid}",
        )
        self.addCleanup(holder.close)
        return holder

    def test_a_published_readable_table_is_complete_through_the_cli(self):
        self._fixture()
        self._read_only_as_loader(self.cursor)

        code, stdout, stderr = self._run()

        self.assertEqual(("", 0), (stderr, code))
        order_line, finished_line = self._lines(stdout)
        self.assertEqual(
            {
                "event": "completion_order_checked",
                "order_id": self._ORDER,
                "scan_status": "downloadable",
                "completion": "complete",
                "reason": "complete",
                "table_count": 1,
                "readable_count": 1,
                "action": "not_applicable",
                "notes": ["delivery_comparison_unavailable"],
            },
            order_line,
        )
        self.assertEqual("complete", finished_line["result"])
        self.assertEqual(1, finished_line["complete_count"])
        document = self._completion_json()
        self.assertEqual("complete", document["result"])
        (order,) = document["orders"]
        self.assertEqual(self._ORDER, order["order_id"])
        (table,) = order["tables"]
        self.assertEqual(self.table, table["target_table"])
        self.assertEqual(
            {
                "select_ok": True,
                "failure": "not_applicable",
                "spatial": True,
                "spatial_row_count": len(self._VICTORIA_POINTS),
                "write_denied": True,
            },
            table["reader"],
        )
        self.assertEqual({"state": "matched", "reltuples": 4}, table["estimate"])
        # Two lock probes and the ledger read, each a read transaction as the
        # loader.
        self.assertEqual(3, len(self.entered))
        for policy, password in self.entered:
            self.assertEqual(self.schema, policy.publish_schema)
            self.assertEqual(_LOADER_PASSWORD, password)
        self._assert_no_secret(stdout, stderr, json.dumps(document))

    def _order_entry(self):
        (order,) = self._completion_json()["orders"]
        return order

    def test_a_revoked_table_is_published_but_not_readable(self):
        self._fixture()
        with self.setup.cursor() as cursor:
            from psycopg import sql

            cursor.execute(
                sql.SQL("REVOKE SELECT ON {} FROM {}").format(
                    sql.Identifier(self.schema, self.table), sql.Identifier(self.role)
                )
            )
        self._read_only_as_loader(self.cursor)

        code, stdout, stderr = self._run()

        self.assertEqual(("", 1), (stderr, code))
        order_line, finished_line = self._lines(stdout)
        self.assertEqual("incomplete", order_line["completion"])
        self.assertEqual("select_denied", order_line["reason"])
        self.assertEqual("check_reader_access", order_line["action"])
        self.assertEqual(0, order_line["readable_count"])
        self.assertEqual("incomplete", finished_line["result"])
        order = self._order_entry()
        self.assertEqual("incomplete", order["completion"])
        self.assertEqual("select_denied", order["reason"])
        (table,) = order["tables"]
        self.assertIs(False, table["reader"]["select_ok"])
        self.assertEqual("select_denied", table["reader"]["failure"])
        self._assert_no_secret(stdout, stderr, json.dumps(self._completion_json()))

    def test_a_wrong_reader_password_is_reader_login_failed(self):
        self._fixture()
        self._read_only_as_loader(self.cursor)

        code, stdout, stderr = self._run(reader_password="livetest-not-the-password")

        self.assertEqual(("", 1), (stderr, code))
        order_line, _ = self._lines(stdout)
        self.assertEqual("incomplete", order_line["completion"])
        self.assertEqual("reader_login_failed", order_line["reason"])
        self.assertEqual("check_reader_access", order_line["action"])
        order = self._order_entry()
        self.assertEqual("failed", order["reader_login"])
        self._assert_no_secret(stdout, stderr, json.dumps(self._completion_json()))
        self.assertNotIn("livetest-not-the-password", stdout + stderr)

    def test_a_loaded_count_far_from_the_estimate_is_a_mismatch(self):
        self._fixture(validated_count=100)
        self._read_only_as_loader(self.cursor)

        code, stdout, stderr = self._run()

        self.assertEqual(("", 1), (stderr, code))
        order_line, _ = self._lines(stdout)
        self.assertEqual("incomplete", order_line["completion"])
        self.assertEqual("row_estimate_mismatch", order_line["reason"])
        (table,) = self._order_entry()["tables"]
        self.assertEqual({"state": "mismatch", "reltuples": 4}, table["estimate"])
        self.assertEqual(100, table["loaded_row_count"])
        # The reader proof itself passed: only the estimate is off.
        self.assertIs(True, table["reader"]["select_ok"])
        self.assertIs(True, table["reader"]["write_denied"])

    def test_a_held_batch_lock_refuses_before_the_scan(self):
        self._fixture()
        self._read_only_as_loader(self.cursor)
        self._holder()

        code, stdout, stderr = self._run()

        self.assertEqual((1, ""), (code, stdout))
        self.assertEqual(
            [{"event": "failure", "reason": "batch_lock_held"}],
            [
                {k: v for k, v in line.items() if k in ("event", "reason")}
                for line in self._lines(stderr)
            ],
        )
        self.assertEqual(1, len(self._lines(stderr)))
        self.assertEqual(0, self.inbox.factory_calls)
        self.assertFalse((self.root / "reports").exists())
        self.assertEqual(1, len(self.entered))

    def test_a_lock_taken_during_the_scan_refuses_before_the_report(self):
        self._fixture()
        self._read_only_as_loader(self.cursor)
        inbox = _FakeInbox(self._ORDER, on_factory=self._holder)

        code, stdout, stderr = self._run(inbox=inbox)

        self.assertEqual((1, ""), (code, stdout))
        (line,) = self._lines(stderr)
        self.assertEqual("failure", line["event"])
        self.assertEqual("batch_lock_held", line["reason"])
        self.assertEqual(1, inbox.factory_calls)
        self.assertFalse((self.root / "reports").exists())
        # Both probes ran; the first saw nothing, the second saw the lock.
        self.assertEqual(3, len(self.entered))

    def test_the_check_changes_nothing(self):
        cursor = self._fixture()
        before_audit = self._audit_counts(cursor)
        before_tables = self._schema_tables()
        self._read_only_as_loader(cursor)

        code, stdout, stderr = self._run()

        self.assertEqual(("", 0), (stderr, code))
        # The read cursor stayed read-only for the whole run.
        cursor.execute("SHOW transaction_read_only")
        self.assertEqual("on", cursor.fetchone()[0])
        from psycopg.pq import TransactionStatus

        self.assertEqual(
            TransactionStatus.INTRANS, self.connection.info.transaction_status
        )
        cursor.execute("RESET ROLE")
        self.assertEqual(before_audit, self._audit_counts(cursor))
        self.assertEqual(before_tables, self._schema_tables())
        self.assertEqual([self.table], self._schema_tables())
        # Seeded rows live only in the rolled-back transaction: a separate
        # session sees none of them, before or after.
        with self.setup.cursor() as seen:
            seen.execute(
                "SELECT count(*) FROM vicmap_audit.order_layers WHERE order_id = %s",
                (self._ORDER,),
            )
            self.assertEqual(0, seen.fetchone()[0])


if __name__ == "__main__":
    unittest.main()
