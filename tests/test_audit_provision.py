"""Tests for ``db/provision_vicmap_audit_v2.sql`` (D-114..D-116, D-131, D-170, D-176).

The text checks need no database. The live checks execute the repository
file's own text -- never a copy -- inside a superuser transaction that is
always rolled back, so the real database is unchanged whether or not the
operator has run the script at the D-126 checkpoint. Every live object this
file names is pid-scoped; nothing here touches ``vicmap.vmadd_address``.
"""

from __future__ import annotations

import os
import re
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT_PATH = REPO_ROOT / "db" / "provision_vicmap_audit_v2.sql"

TABLES = (
    "orders",
    "messages",
    "artifacts",
    "order_layers",
    "adoptions",
    "outcomes",
    "batch_runs",
    "run_orders",
)

# The column each table's denied-UPDATE probe sets to itself: batch_runs has
# no order_id, so the probe must be per table (RESEARCH Pattern 6).
UPDATE_PROBE_COLUMN = {table: "order_id" for table in TABLES}
UPDATE_PROBE_COLUMN["batch_runs"] = "run_id"
UPDATE_PROBE_COLUMN["run_orders"] = "run_id"


def _script_text() -> str:
    return SCRIPT_PATH.read_text(encoding="utf-8")


def _strip_comments(text: str) -> str:
    """Drop every line whose first non-blank characters are ``--``."""

    return "\n".join(
        line for line in text.splitlines() if not line.lstrip().startswith("--")
    )


class ProvisionAuditV2ScriptTest(unittest.TestCase):
    """No database. The script text alone proves the table set, the keys and
    the append-only grants."""

    def setUp(self):
        self.text = _script_text()
        self.code = _strip_comments(self.text)

    def test_exactly_eight_tables_are_created_idempotently(self):
        created = re.findall(
            r"CREATE TABLE IF NOT EXISTS vicmap_audit\.([a-z_]+)\s*\(", self.code
        )
        self.assertEqual(sorted(TABLES), sorted(created))
        self.assertEqual(
            8, len(re.findall(r"\bCREATE TABLE\b", self.code)), "no bare CREATE TABLE"
        )

    def test_batch_tables_follow_d170_d176(self):
        batch_runs = self._table_body("batch_runs")
        self.assertIn("PRIMARY KEY (run_id, phase)", batch_runs)
        self.assertIn("CHECK (phase IN ('started', 'finished'))", batch_runs)
        self.assertIn("CHECK ((phase = 'finished') = (result IS NOT NULL))", batch_runs)
        self.assertIn("CHECK (run_id ~ '^[0-9]{8}T[0-9]{12}Z$')", batch_runs)
        run_orders = self._table_body("run_orders")
        self.assertIn("PRIMARY KEY (run_id, order_id)", run_orders)
        self.assertIn("CHECK (run_id ~ '^[0-9]{8}T[0-9]{12}Z$')", run_orders)
        sha_line = next(
            line.strip()
            for line in run_orders.splitlines()
            if line.strip().startswith("artifact_sha256 ")
        )
        self.assertEqual(
            "artifact_sha256 text REFERENCES vicmap_audit.artifacts (artifact_sha256),",
            sha_line,
        )
        self.assertNotIn("NOT NULL", sha_line, "nullable: an order can fail first")
        self.assertIn(
            "CHECK (run_ts IS NULL OR run_ts ~ '^[0-9]{8}T[0-9]{6}Z$')", run_orders
        )
        for column in (
            "review_ack",
            "target_table",
            "owner_order_id",
            "link_age_seconds",
            "download_result",
        ):
            self.assertRegex(run_orders, rf"\n\s*{column} (text|bigint) CHECK")
        self.assertIn(
            "CREATE INDEX IF NOT EXISTS run_orders_order_id_idx "
            "ON vicmap_audit.run_orders (order_id, run_id);",
            self.code,
        )

    def _table_body(self, table):
        match = re.search(
            rf"CREATE TABLE IF NOT EXISTS vicmap_audit\.{table} \((.*?)\n\);",
            self.code,
            re.DOTALL,
        )
        self.assertIsNotNone(match, table)
        return match.group(1)

    def test_grants_are_select_insert_on_each_table_and_usage_on_schema(self):
        grants = [
            line.strip()
            for line in self.code.splitlines()
            if line.lstrip().upper().startswith("GRANT")
        ]
        expected = ["GRANT USAGE ON SCHEMA vicmap_audit TO vicmap_loader;"] + [
            f"GRANT SELECT, INSERT ON vicmap_audit.{t} TO vicmap_loader;"
            for t in TABLES
        ]
        self.assertEqual(sorted(expected), sorted(grants))

    def test_the_reader_role_is_never_named_and_nothing_is_revoked_or_altered(self):
        self.assertNotIn("vicmap_reader", self.code)
        for word in ("REVOKE", "ALTER", "DROP", "TRUNCATE", "DELETE", "UPDATE"):
            self.assertIsNone(
                re.search(rf"\b{word}\b", self.code, re.IGNORECASE), word
            )

    def test_no_psql_meta_command_line(self):
        for number, line in enumerate(self.text.splitlines(), start=1):
            self.assertFalse(line.startswith("\\"), f"line {number} starts with \\")
            self.assertFalse(line.lstrip().startswith("\\"), f"line {number}")

    def test_the_guard_comes_first_and_names_the_database(self):
        first = next(line for line in self.code.splitlines() if line.strip())
        self.assertTrue(first.startswith("DO $guard$"), first)
        guard_end = self.code.index("$guard$;")
        self.assertLess(guard_end, self.code.index("CREATE TABLE"))
        self.assertIn("current_database()", self.code[:guard_end])
        self.assertIn("to_regclass('vicmap_audit.publication')", self.code[:guard_end])

    def test_order_layers_key_and_adoption_and_outcome_foreign_keys(self):
        self.assertRegex(
            self.code,
            r"target_table text PRIMARY KEY CHECK \(target_table ~ '\^\[a-z\]\[a-z0-9_\]\{0,62\}\$'\)",
        )
        self.assertRegex(
            self.code,
            r"FOREIGN KEY \(target_table, order_id\) REFERENCES "
            r"vicmap_audit\.order_layers \(target_table, order_id\)",
        )
        self.assertRegex(
            self.code,
            r"artifact_sha256 text NOT NULL REFERENCES vicmap_audit\.artifacts \(artifact_sha256\)",
        )
        self.assertNotIn("REFERENCES vicmap_audit.orders", self.code)

    def test_primary_keys_follow_d116(self):
        self.assertRegex(self.code, r"order_id text PRIMARY KEY")
        self.assertRegex(self.code, r"message_fingerprint text PRIMARY KEY")
        self.assertRegex(self.code, r"artifact_sha256 text PRIMARY KEY")
        self.assertRegex(
            self.code, r"outcome_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY"
        )

    def test_publish_rows_require_run_ts_and_manifest_digest(self):
        self.assertIn(
            "CHECK (source <> 'publish' OR (run_ts IS NOT NULL AND manifest_digest IS NOT NULL))",
            self.code,
        )

    def test_the_verification_block_states_each_expected_value(self):
        comments = [
            line for line in self.text.splitlines() if line.lstrip().startswith("--")
        ]
        expects = [line for line in comments if "-- expect:" in line]
        self.assertGreaterEqual(len(expects), 6)
        self.assertTrue(any("has_schema_privilege('vicmap_reader'" in c for c in comments))


class _LiveProvisionMixin:
    """Skips -- never fails -- without psycopg, either test DSN, or a
    reachable superuser connection. The connection is not autocommit and is
    always rolled back."""

    _DSN_ENV_VAR = "VICMAP_TEST_POSTGRES_DSN"
    _SUPERUSER_DSN_ENV_VAR = "VICMAP_TEST_POSTGRES_SUPERUSER_DSN"
    _CONNECT_TIMEOUT_SECONDS = 2

    def _require_live(self):
        try:
            import psycopg  # noqa: F401 -- presence probe only
        except ImportError:
            self.skipTest("no psycopg installed -- live provision check skipped")
        if not os.environ.get(self._DSN_ENV_VAR):
            self.skipTest(f"{self._DSN_ENV_VAR} unset -- live check skipped, not failed")
        if not os.environ.get(self._SUPERUSER_DSN_ENV_VAR):
            self.skipTest(
                f"{self._SUPERUSER_DSN_ENV_VAR} unset -- live check skipped, not failed"
            )

    def _open_rolled_back_superuser(self):
        import psycopg

        self._require_live()
        try:
            connection = psycopg.connect(
                os.environ[self._SUPERUSER_DSN_ENV_VAR],
                connect_timeout=self._CONNECT_TIMEOUT_SECONDS,
            )
        except Exception as exc:  # noqa: BLE001 -- any connect failure just skips
            self.skipTest(f"no reachable PostgreSQL superuser connection: {exc}")
        connection.autocommit = False
        self.addCleanup(connection.close)
        self.addCleanup(connection.rollback)
        return connection


class LiveProvisionAuditV2Test(_LiveProvisionMixin, unittest.TestCase):
    """Executes the repository file inside one rolled-back transaction."""

    def setUp(self):
        self.pid = os.getpid()
        self.text = _script_text()
        # A run_id no real run can have: the microsecond field carries the pid.
        self.run_id = f"20000101T000000{self.pid % 1000000:06d}Z"

    def _present_before(self, connection) -> bool:
        with connection.cursor() as cursor:
            cursor.execute("SELECT to_regclass('vicmap_audit.order_layers')")
            present = cursor.fetchone()[0] is not None
        connection.rollback()
        return present

    def _run_script_twice(self, cursor):
        cursor.execute(self.text)
        cursor.execute(self.text)

    def _insert_one_valid_row_per_table(self, cursor):
        pid = self.pid
        order_id = f"LTP{pid}"
        sha = f"{pid:064x}"[-64:]
        target = f"livetest_prov_{pid}"
        statements = (
            ("orders", "INSERT INTO vicmap_audit.orders (order_id) VALUES (%s)", (order_id,)),
            (
                "messages",
                "INSERT INTO vicmap_audit.messages "
                "(message_fingerprint, order_id, classification, received_at) "
                "VALUES (%s, %s, 'data_delivery', now())",
                ("ab" * 8, order_id),
            ),
            (
                "artifacts",
                "INSERT INTO vicmap_audit.artifacts "
                "(artifact_sha256, order_id, byte_count, origin) "
                "VALUES (%s, %s, 10, 'email_download')",
                (sha, order_id),
            ),
            (
                "order_layers",
                "INSERT INTO vicmap_audit.order_layers "
                "(target_table, order_id, source, run_ts, manifest_digest) "
                "VALUES (%s, %s, 'publish', '20261105T000000Z', %s)",
                (target, order_id, "c" * 64),
            ),
            (
                "adoptions",
                "INSERT INTO vicmap_audit.adoptions "
                "(target_table, order_id, table_oid, row_count, schema_digest) "
                "VALUES (%s, %s, 1, 0, %s)",
                (target, order_id, "d" * 64),
            ),
            (
                "outcomes",
                "INSERT INTO vicmap_audit.outcomes "
                "(order_id, artifact_sha256, run_ts, status) "
                "VALUES (%s, %s, '20261105T000000Z', 'loaded')",
                (order_id, sha),
            ),
            (
                "batch_runs",
                "INSERT INTO vicmap_audit.batch_runs (run_id, phase) "
                "VALUES (%s, 'started')",
                (self.run_id,),
            ),
            (
                "run_orders",
                "INSERT INTO vicmap_audit.run_orders "
                "(run_id, order_id, status, artifact_sha256) "
                "VALUES (%s, %s, 'published', %s)",
                (self.run_id, order_id, sha),
            ),
        )
        self.assertEqual(set(TABLES), {name for name, _s, _p in statements})
        for name, statement, params in statements:
            cursor.execute(statement, params)
        return order_id, sha, target

    def test_script_runs_twice_and_loader_is_append_only(self):
        from psycopg import errors as pg_errors

        connection = self._open_rolled_back_superuser()
        was_present = self._present_before(connection)
        with connection.cursor() as cursor:
            self._run_script_twice(cursor)
            cursor.execute("SET ROLE vicmap_loader")
            order_id, _sha, target = self._insert_one_valid_row_per_table(cursor)
            for table in TABLES:
                for verb, statement in (
                    (
                        "UPDATE",
                        f"UPDATE vicmap_audit.{table} SET "
                        f"{UPDATE_PROBE_COLUMN[table]} = {UPDATE_PROBE_COLUMN[table]}",
                    ),
                    ("DELETE", f"DELETE FROM vicmap_audit.{table}"),
                    ("TRUNCATE", f"TRUNCATE vicmap_audit.{table}"),
                ):
                    cursor.execute("SAVEPOINT denied")
                    with self.assertRaises(
                        pg_errors.InsufficientPrivilege, msg=f"{verb} {table}"
                    ):
                        cursor.execute(statement)
                    cursor.execute("ROLLBACK TO SAVEPOINT denied")

            cursor.execute("SAVEPOINT dup")
            with self.assertRaises(pg_errors.UniqueViolation):
                cursor.execute(
                    "INSERT INTO vicmap_audit.order_layers "
                    "(target_table, order_id, source, run_ts, manifest_digest) "
                    "VALUES (%s, %s, 'publish', 'x', %s)",
                    (target, order_id, "c" * 64),
                )
            cursor.execute("ROLLBACK TO SAVEPOINT dup")

            cursor.execute("SAVEPOINT nocheck")
            with self.assertRaises(pg_errors.CheckViolation):
                cursor.execute(
                    "INSERT INTO vicmap_audit.order_layers "
                    "(target_table, order_id, source) "
                    "VALUES (%s, %s, 'publish')",
                    (f"livetest_prov_chk_{self.pid}", order_id),
                )
            cursor.execute("ROLLBACK TO SAVEPOINT nocheck")

            cursor.execute("SAVEPOINT adopt_mismatch")
            with self.assertRaises(pg_errors.ForeignKeyViolation):
                cursor.execute(
                    "INSERT INTO vicmap_audit.adoptions "
                    "(target_table, order_id, table_oid, row_count, schema_digest) "
                    "VALUES (%s, %s, 1, 0, %s)",
                    (f"livetest_prov_other_{self.pid}", order_id, "d" * 64),
                )
            cursor.execute("ROLLBACK TO SAVEPOINT adopt_mismatch")
        connection.rollback()

        with connection.cursor() as cursor:
            cursor.execute("SELECT to_regclass('vicmap_audit.order_layers')")
            present_after = cursor.fetchone()[0] is not None
            self.assertEqual(was_present, present_after)
            if present_after:
                cursor.execute(
                    "SELECT count(*) FROM vicmap_audit.order_layers "
                    "WHERE target_table LIKE %s",
                    (f"livetest_prov%{self.pid}",),
                )
                self.assertEqual(0, cursor.fetchone()[0])
        connection.rollback()

    def test_batch_table_constraints_fire_as_the_loader(self):
        """D-170/D-176: every CHECK, key and foreign key on the two batch
        tables rejects a bad row, and the nullable columns accept NULL."""

        from psycopg import errors as pg_errors

        pid = self.pid
        run_id = self.run_id
        order_id = f"LTC{pid}"
        sha = f"{pid:064x}"[-64:]
        absent_sha = "e" * 64
        connection = self._open_rolled_back_superuser()
        with connection.cursor() as cursor:
            self._run_script_twice(cursor)
            cursor.execute("SET ROLE vicmap_loader")
            cursor.execute(
                "INSERT INTO vicmap_audit.artifacts "
                "(artifact_sha256, order_id, byte_count, origin) "
                "VALUES (%s, %s, 10, 'email_download')",
                (sha, order_id),
            )
            cursor.execute(
                "INSERT INTO vicmap_audit.batch_runs (run_id, phase) VALUES (%s, 'started')",
                (run_id,),
            )
            cursor.execute(
                "INSERT INTO vicmap_audit.batch_runs "
                "(run_id, phase, result, order_count, published_count, failed_count) "
                "VALUES (%s, 'finished', 'completed', 2, 1, 1)",
                (run_id,),
            )
            # Every optional run_orders column NULL, artifact included.
            cursor.execute(
                "INSERT INTO vicmap_audit.run_orders (run_id, order_id, status) "
                "VALUES (%s, %s, 'waiting_for_zip')",
                (run_id, order_id),
            )

            other_run = f"20000102T000000{pid % 1000000:06d}Z"
            batch = "INSERT INTO vicmap_audit.batch_runs (run_id, phase, result, order_count) "
            rejected = (
                ("batch dup phase", pg_errors.UniqueViolation,
                 batch + "VALUES (%s, 'started', NULL, NULL)", (run_id,)),
                ("batch bad phase", pg_errors.CheckViolation,
                 batch + "VALUES (%s, 'begun', NULL, NULL)", (other_run,)),
                ("batch finished no result", pg_errors.CheckViolation,
                 batch + "VALUES (%s, 'finished', NULL, NULL)", (other_run,)),
                ("batch started with result", pg_errors.CheckViolation,
                 batch + "VALUES (%s, 'started', 'completed', NULL)", (other_run,)),
                ("batch result shape", pg_errors.CheckViolation,
                 batch + "VALUES (%s, 'finished', 'Completed', NULL)", (other_run,)),
                ("batch negative order_count", pg_errors.CheckViolation,
                 batch + "VALUES (%s, 'finished', 'completed', -1)", (other_run,)),
                ("batch negative published_count", pg_errors.CheckViolation,
                 batch.replace("order_count", "published_count")
                 + "VALUES (%s, 'finished', 'completed', -1)", (other_run,)),
                ("batch negative failed_count", pg_errors.CheckViolation,
                 batch.replace("order_count", "failed_count")
                 + "VALUES (%s, 'finished', 'completed', -1)", (other_run,)),
                ("batch run_id shape", pg_errors.CheckViolation,
                 batch + "VALUES (%s, 'started', NULL, NULL)", ("20000101T000000Z",)),
            )
            orders = "INSERT INTO vicmap_audit.run_orders (run_id, order_id, status, {}) VALUES (%s, %s, 'failed', %s)"
            for column, value, error in (
                ("artifact_sha256", absent_sha, pg_errors.ForeignKeyViolation),
                ("reason", "Bad-Reason", pg_errors.CheckViolation),
                ("message_fingerprint", "ABCDEF12", pg_errors.CheckViolation),
                ("run_ts", "20000101T000000000000Z", pg_errors.CheckViolation),
                ("review_ack", "abcdef12,", pg_errors.CheckViolation),
                ("target_table", "Bad_Table", pg_errors.CheckViolation),
                ("owner_order_id", "bad-order", pg_errors.CheckViolation),
                ("link_age_seconds", -1, pg_errors.CheckViolation),
                ("download_result", "Downloaded", pg_errors.CheckViolation),
            ):
                rejected += (
                    (f"run_orders {column}", error, orders.format(column),
                     (other_run, order_id, value)),
                )
            rejected += (
                ("run_orders dup key", pg_errors.UniqueViolation,
                 "INSERT INTO vicmap_audit.run_orders (run_id, order_id, status) "
                 "VALUES (%s, %s, 'failed')", (run_id, order_id)),
                ("run_orders status shape", pg_errors.CheckViolation,
                 "INSERT INTO vicmap_audit.run_orders (run_id, order_id, status) "
                 "VALUES (%s, %s, 'Failed')", (other_run, order_id)),
                ("run_orders order shape", pg_errors.CheckViolation,
                 "INSERT INTO vicmap_audit.run_orders (run_id, order_id, status) "
                 "VALUES (%s, 'bad-order', 'failed')", (other_run,)),
                ("run_orders run_id shape", pg_errors.CheckViolation,
                 "INSERT INTO vicmap_audit.run_orders (run_id, order_id, status) "
                 "VALUES ('20000101T000000Z', %s, 'failed')", (order_id,)),
            )
            for label, error, statement, params in rejected:
                cursor.execute("SAVEPOINT bad")
                with self.assertRaises(error, msg=label):
                    cursor.execute(statement, params)
                cursor.execute("ROLLBACK TO SAVEPOINT bad")

            # The valid shapes the rejections bracket are accepted.
            cursor.execute(
                "INSERT INTO vicmap_audit.run_orders (run_id, order_id, status, reason, "
                "artifact_sha256, message_fingerprint, run_ts, review_ack, target_table, "
                "owner_order_id, link_age_seconds, download_result) "
                "VALUES (%s, %s, 'failed', 'pub_target_owned_by_other_order', %s, "
                "'abcdef12', '20261105T000000Z', 'abcdef12,0123456789abcdef', "
                "'livetest_tbl', 'OTHER1', 0, 'downloaded')",
                (other_run, order_id, sha),
            )
            cursor.execute(
                "SELECT count(*) FROM vicmap_audit.run_orders WHERE order_id = %s",
                (order_id,),
            )
            self.assertEqual(2, cursor.fetchone()[0])
        connection.rollback()

    def test_guard_aborts_naming_the_database_when_the_precondition_is_absent(self):
        from psycopg import errors as pg_errors

        match = re.search(r"DO \$guard\$.*?\$guard\$;", self.text, re.DOTALL)
        self.assertIsNotNone(match)
        guard = match.group(0)
        self.assertIn("'vicmap_audit.publication'", guard)
        swapped = guard.replace(
            "'vicmap_audit.publication'", f"'vicmap_audit.livetest_absent_{self.pid}'"
        )

        connection = self._open_rolled_back_superuser()
        with connection.cursor() as cursor:
            cursor.execute("SELECT current_database()")
            dbname = cursor.fetchone()[0]
            cursor.execute("SAVEPOINT guard")
            with self.assertRaises(pg_errors.RaiseException) as raised:
                cursor.execute(swapped)
            self.assertIn(dbname, raised.exception.diag.message_primary)
            cursor.execute("ROLLBACK TO SAVEPOINT guard")
        connection.rollback()


if __name__ == "__main__":
    unittest.main()
