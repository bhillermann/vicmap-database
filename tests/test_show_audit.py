"""Tests for ``show_audit.py`` and the audit read helpers behind it (D-173, D-168, OPS-01).

The live classes run inside one superuser transaction that is always rolled
back, after the repository's v2 script text, with every seeded name pid-scoped
(``livetest_*``) except the tracer's order ``LIV001``, which the test first
proves the real audit tables do not hold. ``vicmap.*`` is never touched and
nothing is committed. Reads run as ``vicmap_loader`` in a read-only state.

``ShowAuditCliTest`` opens no database connection: it patches
``audit.read_transaction`` and ``audit.read_order_audit``.
"""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import shutil
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

import show_audit
from vicmap_acquire import audit

REPO_ROOT = Path(__file__).resolve().parents[1]
V2_SCRIPT = REPO_ROOT / "db" / "provision_vicmap_audit_v2.sql"
PASSWORD = "s3cret-show-audit-pw"
CANARY_HOST = "db-canary-host.example.internal"
HEX_CHARS = 16

ORDER_EVENT_KEYS = {
    "event",
    "order_id",
    "last_run_id",
    "last_status",
    "last_reason",
    "artifact_sha256_prefix",
    "artifact_origin",
    "last_published_at",
    "table_count",
}
TABLE_EVENT_KEYS = {
    "event",
    "order_id",
    "target_table",
    "owner_order_id",
    "source",
    "row_count",
    "published_at",
}


class _LiveAuditMixin:
    """A local copy of tests/test_audit.py's mixin (no test module imports
    another). Skips, never fails, without psycopg, either DSN or a reachable
    superuser connection."""

    _DSN_ENV_VAR = "VICMAP_TEST_POSTGRES_DSN"
    _SUPERUSER_DSN_ENV_VAR = "VICMAP_TEST_POSTGRES_SUPERUSER_DSN"
    _CONNECT_TIMEOUT_SECONDS = 2

    def _require_live(self):
        try:
            import psycopg  # noqa: F401 -- presence probe only
        except ImportError:
            self.skipTest("no psycopg installed -- live audit check skipped")
        if not os.environ.get(self._DSN_ENV_VAR):
            self.skipTest(f"{self._DSN_ENV_VAR} unset -- live check skipped, not failed")
        if not os.environ.get(self._SUPERUSER_DSN_ENV_VAR):
            self.skipTest(
                f"{self._SUPERUSER_DSN_ENV_VAR} unset -- live check skipped, not failed"
            )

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

    def _provisioned_transaction(self):
        """A non-autocommit superuser cursor that has already executed the v2
        script text. Always rolled back in cleanup: nothing persists."""

        connection = self._open_superuser(autocommit=False)
        self.addCleanup(connection.rollback)
        cursor = connection.cursor()
        self.addCleanup(cursor.close)
        cursor.execute(V2_SCRIPT.read_text(encoding="utf-8"))
        return connection, cursor

    def _create_schema_and_table(self, cursor, schema, table, rows):
        """A loader-owned schema and one table with ``rows`` rows, created
        as the loader, then back to the superuser."""

        from psycopg import sql

        cursor.execute(
            sql.SQL("CREATE SCHEMA IF NOT EXISTS {} AUTHORIZATION vicmap_loader").format(
                sql.Identifier(schema)
            )
        )
        cursor.execute("SET ROLE vicmap_loader")
        relation = sql.Identifier(schema, table)
        cursor.execute(sql.SQL("CREATE TABLE {} (id integer)").format(relation))
        cursor.execute(
            sql.SQL("INSERT INTO {} SELECT g FROM generate_series(1, %s) g").format(
                relation
            ),
            (rows,),
        )
        cursor.execute("RESET ROLE")

    def _own(self, cursor, table, order_id, source, run_ts=None):
        cursor.execute(
            "INSERT INTO vicmap_audit.order_layers "
            "(target_table, order_id, source, run_ts, manifest_digest) "
            "VALUES (%s, %s, %s, %s, %s)",
            (
                table,
                order_id,
                source,
                run_ts,
                None if source == "adoption" else "c" * 64,
            ),
        )

    def _mark(self, cursor, run_ts, table, published_at):
        cursor.execute(
            "INSERT INTO vicmap_audit.publication (run_ts, manifest_digest, "
            "target_table, table_oid, server_version, published_at) "
            "VALUES (%s, %s, %s, 1, 'livetest', %s)",
            (run_ts, "c" * 64, table, published_at),
        )

    def _read_only_as_loader(self, cursor):
        """Become the loader, in a non-UTC zone (so a missing UTC conversion
        shows), in a transaction that can no longer write anything."""

        cursor.execute("SET ROLE vicmap_loader")
        cursor.execute("SET TIME ZONE 'Australia/Melbourne'")
        cursor.execute("SET transaction_read_only = on")


def _run_order(**fields):
    defaults = dict(
        reason=None,
        artifact_sha256=None,
        message_fingerprint=None,
        run_ts=None,
        review_ack=(),
        target_table=None,
        owner_order_id=None,
        link_age_seconds=None,
        download_result=None,
    )
    defaults.update(fields)
    return audit.RunOrderRecord(**defaults)


def _scratch_config(test, *, publish_schema="vicmap", host=CANARY_HOST) -> Path:
    """A temporary copy of the repository's vicmap.toml with a canary host and
    the given publish schema. Only the config loaders read it."""

    root = Path(tempfile.mkdtemp(prefix="show-audit-"))
    test.addCleanup(shutil.rmtree, root, ignore_errors=True)
    text = (REPO_ROOT / "vicmap.toml").read_text(encoding="utf-8")
    replaced = text.replace('host = "127.0.0.1"', f'host = "{host}"', 1).replace(
        'publish_schema = "vicmap"', f'publish_schema = "{publish_schema}"', 1
    )
    test.assertNotEqual(text, replaced)
    config = root / "vicmap.toml"
    config.write_text(replaced, encoding="utf-8")
    return config


def _run_main(argv, *, environ):
    stdout, stderr = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
        code = show_audit.main(argv, environ=environ)
    return code, stdout.getvalue(), stderr.getvalue()


def _lines(text):
    return [json.loads(line) for line in text.splitlines()]


class ShowAuditLiveTest(_LiveAuditMixin, unittest.TestCase):
    """The tracer: the CLI's real read path (config, password, policy,
    read_order_audit, rendering) against real tables, with only the
    connection replaced by a rolled-back superuser transaction acting as the
    loader."""

    def test_one_order_is_shown(self):
        pid = os.getpid()
        order = "LIV001"
        schema = f"livetest_showpub_{pid}"
        table = f"livetest_show_{pid}"
        sha = hashlib.sha256(f"livetest-show-{pid}".encode()).hexdigest()
        fingerprint = hashlib.sha256(f"livetest-fp-{pid}".encode()).hexdigest()[:16]
        run_ts = "20000101T000000Z"
        older_run = f"20000101T000000{pid % 1000000:06d}Z"
        newer_run = f"20000102T000000{pid % 1000000:06d}Z"
        published_at = datetime(2000, 1, 1, 1, 2, 3, 456789, tzinfo=timezone.utc)

        connection, cursor = self._provisioned_transaction()
        for relation, column in (
            ("orders", "order_id"),
            ("run_orders", "order_id"),
            ("outcomes", "order_id"),
            ("order_layers", "order_id"),
            ("artifacts", "order_id"),
        ):
            cursor.execute(
                f"SELECT count(*) FROM vicmap_audit.{relation} WHERE {column} = %s",
                (order,),
            )
            self.assertEqual(
                0, cursor.fetchone()[0], f"the real vicmap_audit.{relation} holds {order}"
            )

        self._create_schema_and_table(cursor, schema, table, 3)
        audit.record_order(cursor, order_id=order)
        audit.record_artifact(
            cursor,
            artifact_sha256=sha,
            order_id=order,
            byte_count=123,
            origin="operator_zip",
            message_fingerprint=fingerprint,
        )
        audit.record_outcome(
            cursor,
            order_id=order,
            artifact_sha256=sha,
            run_ts=run_ts,
            status="published",
            reason=None,
        )
        audit.record_run_order(
            cursor,
            _run_order(
                run_id=older_run,
                order_id=order,
                status="failed",
                reason="download_expired_or_missing",
            ),
        )
        audit.record_run_order(
            cursor,
            _run_order(
                run_id=newer_run,
                order_id=order,
                status="published",
                artifact_sha256=sha,
                message_fingerprint=fingerprint,
                run_ts=run_ts,
            ),
        )
        self._own(cursor, table, order, "publish", run_ts)
        self._mark(cursor, run_ts, table, published_at)
        self._read_only_as_loader(cursor)

        config = _scratch_config(self, publish_schema=schema)
        entered = []

        @contextlib.contextmanager
        def fake_read_transaction(policy, password):
            entered.append((policy, password))
            yield cursor

        with mock.patch.object(audit, "read_transaction", fake_read_transaction):
            code, stdout, stderr = _run_main(
                ["--config", str(config), "--order", order],
                environ={"VICMAP_DB_PASSWORD": PASSWORD},
            )

        self.assertEqual("", stderr)
        self.assertEqual(0, code)
        self.assertEqual(1, len(entered))
        policy, password = entered[0]
        self.assertEqual(PASSWORD, password)
        self.assertEqual(schema, policy.publish_schema)
        self.assertEqual("vicmap_loader", policy.user)
        self.assertEqual(
            [
                {
                    "event": "audit_order_shown",
                    "order_id": order,
                    "last_run_id": newer_run,
                    "last_status": "published",
                    "last_reason": "not_applicable",
                    "artifact_sha256_prefix": sha[:16],
                    "artifact_origin": "operator_zip",
                    "last_published_at": "2000-01-01T01:02:03.456789+00:00",
                    "table_count": 1,
                },
                {
                    "event": "audit_table_shown",
                    "order_id": order,
                    "target_table": table,
                    "owner_order_id": order,
                    "source": "publish",
                    "row_count": 3,
                    "published_at": "2000-01-01T01:02:03.456789+00:00",
                },
            ],
            _lines(stdout),
        )
        for text in (stdout, stderr):
            for secret in (PASSWORD, CANARY_HOST, str(config), sha, "://"):
                self.assertNotIn(secret, text)
        # Still inside the one uncommitted, read-only transaction.
        cursor.execute("SHOW transaction_read_only")
        self.assertEqual("on", cursor.fetchone()[0])
        from psycopg.pq import TransactionStatus

        self.assertEqual(TransactionStatus.INTRANS, connection.info.transaction_status)


class ReadOrderAuditLiveTest(_LiveAuditMixin, unittest.TestCase):
    """``read_order_audit`` and ``read_staging_tables`` as the loader over
    pid-scoped seeds, in one rolled-back transaction."""

    def setUp(self):
        pid = os.getpid()
        self.pid = pid
        self.order_a = f"LSA{pid}"
        self.order_b = f"LSB{pid}"
        self.order_c = f"LSC{pid}"
        self.missing = f"LSZ{pid}"
        self.schema = f"livetest_showpub_{pid}"
        self.gone = f"livetest_show_gone_{pid}"
        self.kept = f"livetest_show_kept_{pid}"
        self.adopted = f"livetest_show_adopt_{pid}"
        self.run_1 = f"20000101T000000{pid % 1000000:06d}Z"
        self.run_2 = f"20000102T000000{pid % 1000000:06d}Z"
        self.t0 = datetime(2000, 1, 1, 1, 0, tzinfo=timezone.utc)

        self.connection, cursor = self._provisioned_transaction()
        self.cursor = cursor
        self._create_schema_and_table(cursor, self.schema, self.gone, 1)
        self._create_schema_and_table(cursor, self.schema, self.kept, 4)
        self._create_schema_and_table(cursor, self.schema, self.adopted, 2)
        for order in (self.order_b, self.order_a, self.order_c):
            audit.record_order(cursor, order_id=order)
        self.a_run_1 = _run_order(
            run_id=self.run_1, order_id=self.order_a, status="published", run_ts="20000101T000000Z"
        )
        self.b_run_1 = _run_order(
            run_id=self.run_1,
            order_id=self.order_b,
            status="waiting_for_zip",
            reason="awaiting_operator_zip",
        )
        self.b_run_2 = _run_order(
            run_id=self.run_2,
            order_id=self.order_b,
            status="failed",
            reason="pub_target_owned_by_other_order",
            target_table=self.kept,
            owner_order_id=self.order_a,
        )
        for record in (self.b_run_2, self.a_run_1, self.b_run_1):
            audit.record_run_order(cursor, record)
        self._own(cursor, self.kept, self.order_a, "publish", "20000101T000000Z")
        self._own(cursor, self.gone, self.order_a, "publish", "20000101T000000Z")
        self._own(cursor, self.adopted, self.order_c, "adoption")
        self._mark(cursor, "20000101T000000Z", self.kept, self.t0)
        # The adopted table was later republished: its newest marker counts.
        self._mark(cursor, "20000101T000001Z", self.adopted, self.t0 + timedelta(minutes=5))
        self._mark(cursor, "20000101T000002Z", self.adopted, self.t0 + timedelta(minutes=9))
        cursor.execute(f'DROP TABLE "{self.schema}"."{self.gone}"')
        self._read_only_as_loader(cursor)

    def _read(self, **kwargs):
        kwargs.setdefault("order_ids", None)
        kwargs.setdefault("run_id", None)
        return audit.read_order_audit(self.cursor, publish_schema=self.schema, **kwargs)

    @staticmethod
    def _bare(record):
        return None if record is None else _strip_time(record)

    def test_no_filter_lists_every_audited_order_sorted(self):
        views = self._read()
        ids = [view.order_id for view in views]
        self.assertEqual(sorted(ids), ids)
        self.assertEqual(len(set(ids)), len(ids))
        mine = [i for i in ids if i in (self.order_a, self.order_b, self.order_c)]
        self.assertEqual([self.order_a, self.order_b, self.order_c], mine)
        by_id = {view.order_id: view for view in views}
        self.assertEqual(self.b_run_2, self._bare(by_id[self.order_b].last_run))
        self.assertEqual(self.a_run_1, self._bare(by_id[self.order_a].last_run))
        self.assertIsNone(by_id[self.order_c].last_run)
        self.assertIsNone(by_id[self.order_a].last_published)

    def test_a_run_filter_lists_only_that_runs_orders_and_rows(self):
        run_1 = self._read(run_id=self.run_1)
        self.assertEqual([self.order_a, self.order_b], [v.order_id for v in run_1])
        self.assertEqual(
            [self.a_run_1, self.b_run_1], [self._bare(v.last_run) for v in run_1]
        )
        run_2 = self._read(run_id=self.run_2)
        self.assertEqual([self.order_b], [v.order_id for v in run_2])
        self.assertEqual(self.b_run_2, self._bare(run_2[0].last_run))
        # An order filter with a run: that run's row, or none.
        both = self._read(order_ids=(self.order_a, self.order_b), run_id=self.run_2)
        self.assertEqual(
            [None, self.b_run_2], [self._bare(v.last_run) for v in both]
        )

    def test_tables_carry_live_counts_and_newest_markers(self):
        (view_a,) = self._read(order_ids=(self.order_a,))
        self.assertEqual(
            (
                audit.TableAuditView(
                    target_table=self.gone,
                    owner_order_id=self.order_a,
                    source="publish",
                    row_count=None,
                    published_at=None,
                ),
                audit.TableAuditView(
                    target_table=self.kept,
                    owner_order_id=self.order_a,
                    source="publish",
                    row_count=4,
                    published_at=self.t0,
                ),
            ),
            view_a.tables,
        )
        self.assertEqual(timedelta(0), view_a.tables[1].published_at.utcoffset())
        (view_c,) = self._read(order_ids=(self.order_c,))
        self.assertEqual(
            (
                audit.TableAuditView(
                    target_table=self.adopted,
                    owner_order_id=self.order_c,
                    source="adoption",
                    row_count=2,
                    published_at=self.t0 + timedelta(minutes=9),
                ),
            ),
            view_c.tables,
        )

    def test_an_unknown_order_has_nothing_and_filters_are_sorted_and_unique(self):
        views = self._read(order_ids=(self.missing, self.order_c, self.missing))
        self.assertEqual([self.order_c, self.missing], [v.order_id for v in views])
        self.assertEqual(
            audit.OrderAuditView(
                order_id=self.missing, last_run=None, last_published=None, tables=()
            ),
            views[1],
        )

    def test_read_staging_tables_lists_ordinary_tables_with_sizes(self):
        from psycopg import sql

        # setUp's schema, read as the loader: the dropped table is gone.
        cursor = self.cursor
        listed = audit.read_staging_tables(cursor, staging_schema=self.schema)
        self.assertEqual(
            [self.adopted, self.kept], [name for name, _ in listed]
        )
        for name, size in listed:
            cursor.execute(
                sql.SQL("SELECT pg_total_relation_size({}::regclass)").format(
                    sql.Literal(f'"{self.schema}"."{name}"')
                )
            )
            self.assertEqual(cursor.fetchone()[0], size)
            self.assertIsInstance(size, int)
            self.assertGreater(size, 0)


class StagingTablesLiveTest(_LiveAuditMixin, unittest.TestCase):
    """``read_staging_tables`` skips views, partitions' parents, sequences and
    names no report validator accepts."""

    def test_only_ordinary_target_shaped_tables_sorted(self):
        pid = os.getpid()
        schema = f"livetest_showstg_{pid}"
        _connection, cursor = self._provisioned_transaction()
        # Created out of name order, so an unsorted catalog read shows.
        names = [f"{prefix}_stage_{pid}" for prefix in ("mm", "zz", "aa", "bb")]
        for count, name in enumerate(names):
            self._create_schema_and_table(cursor, schema, name, count + 1)
        indexed = names[1]
        cursor.execute(f'CREATE INDEX ON "{schema}"."{indexed}" (id)')
        cursor.execute(f'CREATE TABLE "{schema}"."Upper_{pid}" (id integer)')
        cursor.execute(f'CREATE VIEW "{schema}".v_stage AS SELECT 1 AS x')
        cursor.execute(f'CREATE SEQUENCE "{schema}".s_stage')
        cursor.execute(
            f'CREATE TABLE "{schema}".p_stage (id integer) PARTITION BY RANGE (id)'
        )
        self._read_only_as_loader(cursor)
        listed = audit.read_staging_tables(cursor, staging_schema=schema)
        self.assertEqual(sorted(names), [name for name, _ in listed])
        expected = {}
        for name in names:
            cursor.execute(
                "SELECT pg_total_relation_size(c.oid), pg_relation_size(c.oid) "
                "FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
                "WHERE n.nspname = %s AND c.relname = %s",
                (schema, name),
            )
            total, main_fork = cursor.fetchone()
            expected[name] = total
            if name == indexed:
                self.assertGreater(total, main_fork, "the index counts toward the size")
        self.assertEqual(expected, dict(listed))
        self.assertTrue(all(type(size) is int and size > 0 for _, size in listed))
        self.assertEqual((), audit.read_staging_tables(cursor, staging_schema=f"livetest_none_{pid}"))


def _strip_time(record):
    from dataclasses import replace

    return replace(record, recorded_at=None)


# ---------------------------------------------------------------------------
# No database: patched reads.
# ---------------------------------------------------------------------------

SHA = "ab" * 32
FP = "0123456789abcdef"
RUN_ID = "20261123T010203000004Z"
PUBLISHED = datetime(2026, 11, 23, 1, 2, 3, tzinfo=timezone.utc)


def _view(order_id, *, run=None, published=None, tables=()):
    return audit.OrderAuditView(
        order_id=order_id, last_run=run, last_published=published, tables=tables
    )


def _published(**overrides):
    fields = dict(
        artifact_sha256=SHA,
        message_fingerprint=FP,
        origin="email_download",
        run_ts="20261123T010203Z",
        status="published",
        published_at=PUBLISHED,
    )
    fields.update(overrides)
    return audit.LastPublishedRecord(**fields)


def _table(name, *, owner="ABC123", source="publish", rows=7, at=PUBLISHED):
    return audit.TableAuditView(
        target_table=name, owner_order_id=owner, source=source, row_count=rows, published_at=at
    )


class ShowAuditCliTest(unittest.TestCase):
    def setUp(self):
        self.config = _scratch_config(self)
        self.views = ()
        self.entered = []
        self.read_calls = []

        @contextlib.contextmanager
        def fake_read_transaction(policy, password):
            self.entered.append((policy, password))
            yield "cursor-sentinel"

        def fake_read_order_audit(cursor, **kwargs):
            self.read_calls.append((cursor, kwargs))
            if isinstance(self.views, BaseException):
                raise self.views
            return self.views

        for name, replacement in (
            ("read_transaction", fake_read_transaction),
            ("read_order_audit", fake_read_order_audit),
        ):
            patcher = mock.patch.object(audit, name, replacement)
            patcher.start()
            self.addCleanup(patcher.stop)
        import psycopg

        patcher = mock.patch.object(
            psycopg, "connect", side_effect=AssertionError("no connection in CLI tests")
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def _main(self, *extra, environ=None):
        environ = {"VICMAP_DB_PASSWORD": PASSWORD} if environ is None else environ
        code, stdout, stderr = _run_main(
            ["--config", str(self.config), *extra], environ=environ
        )
        for text in (stdout, stderr):
            for secret in (PASSWORD, CANARY_HOST, str(self.config), SHA, "://", "graph-id"):
                self.assertNotIn(secret, text)
        return code, stdout, stderr

    def _failure(self, stderr, reason):
        (line,) = _lines(stderr)
        self.assertEqual("failure", line["event"])
        self.assertEqual(reason, line["reason"])
        self.assertEqual({"event", "stage", "reason", "hint"}, set(line))

    def test_renders_each_order_then_its_tables_with_exact_keys(self):
        run = _run_order(
            run_id=RUN_ID,
            order_id="ABC123",
            status="failed",
            reason="pub_target_owned_by_other_order",
            target_table="t_one",
            owner_order_id="XYZ999",
        )
        self.views = (
            _view(
                "ABC123",
                run=run,
                published=_published(),
                tables=(_table("t_one"), _table("t_two", source="adoption", rows=None, at=None)),
            ),
            _view("DEF456"),
        )
        code, stdout, stderr = self._main()
        self.assertEqual((0, ""), (code, stderr))
        lines = _lines(stdout)
        self.assertEqual(
            [
                {
                    "event": "audit_order_shown",
                    "order_id": "ABC123",
                    "last_run_id": RUN_ID,
                    "last_status": "failed",
                    "last_reason": "pub_target_owned_by_other_order",
                    "artifact_sha256_prefix": SHA[:16],
                    "artifact_origin": "email_download",
                    "last_published_at": "2026-11-23T01:02:03.000000+00:00",
                    "table_count": 2,
                },
                {
                    "event": "audit_table_shown",
                    "order_id": "ABC123",
                    "target_table": "t_one",
                    "owner_order_id": "ABC123",
                    "source": "publish",
                    "row_count": 7,
                    "published_at": "2026-11-23T01:02:03.000000+00:00",
                },
                {
                    "event": "audit_table_shown",
                    "order_id": "ABC123",
                    "target_table": "t_two",
                    "owner_order_id": "ABC123",
                    "source": "adoption",
                    "row_count": "not_applicable",
                    "published_at": "not_applicable",
                },
                {
                    "event": "audit_order_shown",
                    "order_id": "DEF456",
                    "last_run_id": "not_applicable",
                    "last_status": "not_applicable",
                    "last_reason": "not_applicable",
                    "artifact_sha256_prefix": "not_applicable",
                    "artifact_origin": "not_applicable",
                    "last_published_at": "not_applicable",
                    "table_count": 0,
                },
            ],
            lines,
        )
        self.assertEqual(ORDER_EVENT_KEYS, set(lines[0]))
        self.assertEqual(TABLE_EVENT_KEYS, set(lines[1]))
        self.assertEqual(ORDER_EVENT_KEYS, set(lines[3]))

    def test_the_prefix_follows_the_configured_fingerprint_length(self):
        text = self.config.read_text(encoding="utf-8")
        self.config.write_text(
            text.replace("fingerprint_hex_chars = 16", "fingerprint_hex_chars = 12", 1),
            encoding="utf-8",
        )
        self.views = (_view("ABC123", published=_published(published_at=None)),)
        code, stdout, _ = self._main()
        self.assertEqual(0, code)
        (line,) = _lines(stdout)
        self.assertEqual(SHA[:12], line["artifact_sha256_prefix"])
        self.assertEqual("not_applicable", line["last_published_at"])

    def test_policy_password_and_filters_reach_the_read(self):
        self.views = ()
        code, stdout, stderr = self._main(
            "--order", "ZZZ999", "--order", "ABC123", "--run", RUN_ID
        )
        self.assertEqual((0, "", ""), (code, stdout, stderr))
        ((policy, password),) = self.entered
        self.assertEqual(PASSWORD, password)
        self.assertEqual(
            (CANARY_HOST, 5432, "vicmap", "vicmap_loader", "vicmap"),
            (policy.host, policy.port, policy.dbname, policy.user, policy.publish_schema),
        )
        ((cursor, kwargs),) = self.read_calls
        self.assertEqual("cursor-sentinel", cursor)
        self.assertEqual(
            {"order_ids": ("ZZZ999", "ABC123"), "run_id": RUN_ID, "publish_schema": "vicmap"},
            kwargs,
        )
        self.read_calls.clear()
        self._main()
        self.assertEqual(
            {"order_ids": None, "run_id": None, "publish_schema": "vicmap"},
            self.read_calls[0][1],
        )

    def test_malformed_order_or_run_exits_2_before_any_read(self):
        for extra in (
            ["--order", "abc123"],
            ["--order", "ABC12"],
            ["--order", "ABC1234"],
            ["--order", "ABC12!"],
            ["--order", "ABC123", "--order", "AB 123"],
            ["--order", "ABC123\n"],
            ["--run", "20261123T010203Z"],
            ["--run", "20261123T010203000004"],
            ["--run", "x20261123T010203000004Z"],
            ["--run", "../20261123T010203000004Z"],
        ):
            with self.subTest(extra=extra):
                stdout, stderr = io.StringIO(), io.StringIO()
                with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                    with self.assertRaises(SystemExit) as raised:
                        show_audit.main(
                            ["--config", str(self.config), *extra],
                            environ={"VICMAP_DB_PASSWORD": PASSWORD},
                        )
                self.assertEqual(2, raised.exception.code)
                self.assertEqual("", stdout.getvalue())
                self.assertNotIn(PASSWORD, stderr.getvalue())
        self.assertEqual([], self.entered)
        self.assertEqual([], self.read_calls)

    def test_missing_password_is_config_invalid_with_no_connection(self):
        for environ in ({}, {"VICMAP_DB_PASSWORD": ""}, {"PGPASSWORD": PASSWORD}):
            with self.subTest(environ=sorted(environ)):
                code, stdout, stderr = self._main(environ=environ)
                self.assertEqual((1, ""), (code, stdout))
                self._failure(stderr, "config_invalid")
        self.assertEqual([], self.entered)

    def test_unreadable_config_is_config_invalid(self):
        self.config.write_text("[database]\n", encoding="utf-8")
        code, stdout, stderr = self._main()
        self.assertEqual((1, ""), (code, stdout))
        self._failure(stderr, "config_invalid")
        self.assertEqual([], self.entered)

    def test_audit_failures_map_to_their_closed_reason(self):
        for error, reason in (
            (audit.ConnectionFailed(), "db_connection_failed"),
            (audit.ReadFailed(), "db_audit_read_failed"),
            (audit.AuditFailure(), "db_audit_read_failed"),
        ):
            with self.subTest(reason=reason):
                self.views = error
                code, stdout, stderr = self._main()
                self.assertEqual((1, ""), (code, stdout))
                self._failure(stderr, reason)

    def test_a_connection_failure_from_the_real_helper(self):
        # The real read_transaction, with a connect that fails with secret text.
        import psycopg

        mock.patch.stopall()
        self.addCleanup(mock.patch.stopall)
        with mock.patch.object(
            psycopg, "connect", side_effect=psycopg.OperationalError(f"{CANARY_HOST} {PASSWORD}")
        ):
            code, stdout, stderr = self._main()
        self.assertEqual((1, ""), (code, stdout))
        self._failure(stderr, "db_connection_failed")

    def test_unexpected_errors_and_unsafe_values_are_internal_failure(self):
        for views in (
            RuntimeError(f"{CANARY_HOST} {PASSWORD} /home/x https://h/"),
            (_view("ABC123", run=_run_order(run_id=RUN_ID, order_id="ABC123", status="weird")),),
            (_view("ABC123", tables=(_table("Bad/Name"),)),),
            (_view("ABC123", published=_published(origin="smuggled")),),
            (_view("ABC123", tables=(_table("t_one", rows=-1),)),),
        ):
            with self.subTest(views=type(views).__name__):
                self.views = views
                code, stdout, stderr = self._main()
                self.assertEqual((1, ""), (code, stdout), "nothing printed before a failure")
                self._failure(stderr, "internal_failure")

    def test_keyboard_interrupt_propagates(self):
        self.views = KeyboardInterrupt()
        with self.assertRaises(KeyboardInterrupt):
            self._main()

    def test_help_reads_no_config_and_opens_nothing(self):
        stdout = io.StringIO()
        with mock.patch("read_mailbox.load_database_config") as loader:
            with contextlib.redirect_stdout(stdout):
                with self.assertRaises(SystemExit) as raised:
                    show_audit.main(["--help"], environ={})
        self.assertEqual(0, raised.exception.code)
        self.assertIn("--order", stdout.getvalue())
        self.assertIn("--run", stdout.getvalue())
        loader.assert_not_called()
        self.assertEqual([], self.entered)

    def test_source_has_no_write_path(self):
        source = (REPO_ROOT / "show_audit.py").read_text(encoding="utf-8")
        for forbidden in (
            "write_transaction",
            "record_",
            "INSERT",
            "UPDATE",
            "DELETE",
            "acquire_run_lock",
            "acquire_batch_lock",
            "print(",
            "open(",
        ):
            self.assertNotIn(forbidden, source)


if __name__ == "__main__":
    unittest.main()
