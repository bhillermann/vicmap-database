"""Tests for ``prune_staging.py`` and ``vicmap_acquire.staging_prune`` (review WR-03).

``StagingPrunePlanTest`` and the event tests are pure. ``PruneStagingCliTest``
opens no database connection: ``psycopg.connect`` raises, and the audit
functions the CLI calls are patched. ``LiveStagingPruneTest`` runs the real
marker read and the real drop inside one superuser transaction that is always
rolled back, in a pid-scoped ``livetest_prune_*`` schema owned by the loader;
``vicmap_staging`` and ``vicmap.*`` are never touched and nothing is
committed.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

import prune_staging
from vicmap_acquire import audit, evidence, publish, runlock, staging_prune

REPO_ROOT = Path(__file__).resolve().parents[1]
PASSWORD = "s3cret-prune-pw"
CANARY_HOST = "db-canary-host.example.internal"
NOW = datetime(2026, 11, 27, 12, 0, 0, tzinfo=timezone.utc)
DAY = timedelta(days=1)

OLD = "vmprop_parcel_property_20261124t054817z"
RECENT = "vmprop_centroid_20261127t063543z"
MARKED = "vmadd_address_20261120t000000z"
FOREIGN = "someone_elses_table"


class StagingPrunePlanTest(unittest.TestCase):
    def test_generated_names_parse_to_target_and_run_folder_timestamp(self):
        self.assertEqual(
            ("vmprop_parcel_property", "20261124T054817Z"),
            staging_prune.parse_generated_name(OLD),
        )
        for name in (
            FOREIGN,
            "vmprop_20261124T054817Z",  # upper case is never generated
            "vmprop_20261324t054817z",  # month 13
            "vmprop_20261124t256000z",  # hour 25
            "_20261124t054817z",
            "20261124t054817z",
            "vmprop_20261124t054817z_extra",
            None,
        ):
            with self.subTest(name=name):
                self.assertIsNone(staging_prune.parse_generated_name(name))

    def test_each_disposition(self):
        verdicts = staging_prune.plan_prune(
            [(RECENT, 2), (OLD, 10), (MARKED, 7), (FOREIGN, 3)],
            marked=frozenset({("vmadd_address", "20261120T000000Z")}),
            now=NOW,
            older_than=DAY,
        )
        self.assertEqual(
            [
                (FOREIGN, None, "kept_not_generated"),
                (MARKED, "20261120T000000Z", "kept_published"),
                (RECENT, "20261127T063543Z", "kept_too_recent"),
                (OLD, "20261124T054817Z", "would_drop"),
            ],
            [(v.staging_table, v.run_ts, v.disposition) for v in verdicts],
        )
        self.assertEqual([OLD], [v.staging_table for v in verdicts if v.candidate])
        self.assertEqual("vmprop_parcel_property", verdicts[-1].target_table)

    def test_the_threshold_is_strict(self):
        exactly = "t_20261126t120000z"
        just_older = "t_20261126t115959z"
        verdicts = {
            v.staging_table: v.disposition
            for v in staging_prune.plan_prune(
                [(exactly, 1), (just_older, 1)], marked=frozenset(), now=NOW, older_than=DAY
            )
        }
        self.assertEqual("kept_too_recent", verdicts[exactly])
        self.assertEqual("would_drop", verdicts[just_older])

    def test_a_marker_wins_over_age(self):
        (verdict,) = staging_prune.plan_prune(
            [(OLD, 1)],
            marked=frozenset({("vmprop_parcel_property", "20261124T054817Z")}),
            now=NOW,
            older_than=DAY,
        )
        self.assertEqual("kept_published", verdict.disposition)

    def test_bad_now_or_threshold_is_a_caller_error(self):
        for kwargs in (
            dict(now=datetime(2026, 11, 27), older_than=DAY),
            dict(now=NOW, older_than=timedelta(0)),
            dict(now=NOW, older_than=-DAY),
            dict(now=NOW, older_than=24),
        ):
            with self.subTest(kwargs=kwargs):
                with self.assertRaises(ValueError):
                    staging_prune.plan_prune([], marked=frozenset(), **kwargs)

    def test_marker_pairs_cover_generated_names_only(self):
        self.assertEqual(
            (("vmadd_address", "20261120T000000Z"), ("vmprop_parcel_property", "20261124T054817Z")),
            staging_prune.marker_pairs([(OLD, 1), (FOREIGN, 1), (MARKED, 1)]),
        )

    def test_the_drop_refuses_a_name_not_generated_for_its_target(self):
        cursor = mock.Mock()
        for kwargs in (
            dict(staging_table=OLD, target_table="vmprop_other", run_ts="20261124T054817Z"),
            dict(staging_table=OLD, target_table="vmprop_parcel_property", run_ts="20261124T054818Z"),
            dict(staging_table=OLD, target_table="vmprop_parcel_property", run_ts="20261124t054817z"),
        ):
            with self.subTest(kwargs=kwargs):
                with self.assertRaises(ValueError):
                    audit.drop_stale_staging_table(
                        cursor, staging_schema="vicmap_staging", **kwargs
                    )
        cursor.execute.assert_not_called()

    def test_the_marker_table_is_the_one_publish_writes(self):
        self.assertEqual(publish.PUBLICATION_TABLE, audit._PUBLICATION_MARKER_TABLE)
        self.assertEqual(publish.AUDIT_SCHEMA, audit.AUDIT_SCHEMA)


class StagingPruneEventTest(unittest.TestCase):
    def _rendered(self, event):
        stream = io.StringIO()
        evidence.render_success(event, stream=stream)
        return json.loads(stream.getvalue())

    def test_reviewed_line_keys(self):
        self.assertEqual(
            {
                "event": "staging_table_reviewed",
                "staging_table": OLD,
                "byte_count": 10,
                "run_ts": "20261124T054817Z",
                "disposition": "would_drop",
            },
            self._rendered(
                evidence.SuccessEvent.staging_table_reviewed(
                    staging_table=OLD, byte_count=10, run_ts="20261124T054817Z",
                    disposition="would_drop",
                )
            ),
        )
        self.assertEqual(
            "not_applicable",
            evidence.SuccessEvent.staging_table_reviewed(
                staging_table=FOREIGN, byte_count=0, run_ts=None,
                disposition="kept_not_generated",
            )["run_ts"],
        )

    def test_reviewed_line_refuses_bad_values(self):
        good = dict(staging_table=OLD, byte_count=1, run_ts="20261124T054817Z",
                    disposition="dropped")
        for override in (
            {"staging_table": "Bad-Name"},
            {"staging_table": "/etc/passwd"},
            {"byte_count": -1},
            {"byte_count": True},
            {"run_ts": "20261124t054817z"},
            {"run_ts": "yesterday"},
            {"disposition": "deleted"},
        ):
            with self.subTest(override=override):
                with self.assertRaises(ValueError):
                    evidence.SuccessEvent.staging_table_reviewed(**{**good, **override})

    def test_finished_line_keys_and_consistency(self):
        self.assertEqual(
            {
                "event": "staging_prune_finished",
                "mode": "drop",
                "older_than_seconds": 86400,
                "table_count": 4,
                "candidate_count": 2,
                "candidate_bytes": 30,
                "dropped_count": 1,
                "dropped_bytes": 10,
            },
            self._rendered(
                evidence.SuccessEvent.staging_prune_finished(
                    mode="drop", older_than_seconds=86400, table_count=4,
                    candidate_count=2, candidate_bytes=30, dropped_count=1,
                    dropped_bytes=10,
                )
            ),
        )
        good = dict(mode="list", older_than_seconds=3600, table_count=2,
                    candidate_count=1, candidate_bytes=5, dropped_count=0,
                    dropped_bytes=0)
        for override in (
            {"mode": "delete"},
            {"older_than_seconds": 0},
            {"candidate_count": 3},
            {"mode": "drop", "dropped_count": 2},
            {"mode": "drop", "dropped_count": 1, "dropped_bytes": 6},
            {"dropped_count": 1, "dropped_bytes": 5},
        ):
            with self.subTest(override=override):
                with self.assertRaises(ValueError):
                    evidence.SuccessEvent.staging_prune_finished(**{**good, **override})


def _scratch_config(test) -> Path:
    """A temporary copy of vicmap.toml with a canary host, so runs/ (and its
    lock file) live in a scratch directory."""

    root = Path(tempfile.mkdtemp(prefix="prune-staging-"))
    test.addCleanup(shutil.rmtree, root, ignore_errors=True)
    text = (REPO_ROOT / "vicmap.toml").read_text(encoding="utf-8")
    replaced = text.replace('host = "127.0.0.1"', f'host = "{CANARY_HOST}"', 1)
    test.assertNotEqual(text, replaced)
    config = root / "vicmap.toml"
    config.write_text(replaced, encoding="utf-8")
    return config


class _FakeSession:
    def __init__(self, test):
        self.test = test
        self.lost_after: int | None = None
        self.checks = 0
        self.closed = 0

    def check_alive(self):
        self.checks += 1
        self.test.calls.append(("check_alive",))
        if self.lost_after is not None and self.checks > self.lost_after:
            raise audit.BatchLockLost()

    def close(self):
        self.closed += 1
        self.test.calls.append(("unlock",))

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False


class PruneStagingCliTest(unittest.TestCase):
    def setUp(self):
        self.config = _scratch_config(self)
        self.runs = self.config.parent / "runs"
        self.calls: list = []
        self.tables = [(OLD, 10), (RECENT, 2), (MARKED, 7), (FOREIGN, 3),
                       ("vmtrans_road_20261101t000000z", 20)]
        self.marked = frozenset({("vmadd_address", "20261120T000000Z")})
        self.drop_results: dict[str, object] = {}
        self.session = _FakeSession(self)
        self.lock_error: BaseException | None = None

        def acquire_batch_lock(policy, password, **kwargs):
            self.calls.append(("lock", kwargs))
            # The file lock is held while the database lock is taken.
            with self.assertRaises(runlock.RunLockHeld):
                runlock.acquire_run_lock(self.runs)
            if self.lock_error is not None:
                raise self.lock_error
            return self.session

        def read_staging_tables(cursor, *, staging_schema):
            self.calls.append(("read_staging_tables", staging_schema))
            return tuple(sorted(self.tables))

        def read_publication_markers(cursor, *, pairs):
            self.calls.append(("read_publication_markers", pairs))
            return self.marked

        def drop_stale_staging_table(cursor, **kwargs):
            self.calls.append(("drop", kwargs["staging_table"], kwargs))
            result = self.drop_results.get(kwargs["staging_table"], True)
            if isinstance(result, BaseException):
                raise result
            return result

        def transaction(kind):
            def factory(policy, password):
                self.calls.append((kind, password))
                return contextlib.nullcontext("cursor")

            return factory

        for name, replacement in (
            ("acquire_batch_lock", acquire_batch_lock),
            ("read_transaction", transaction("read_transaction")),
            ("write_transaction", transaction("write_transaction")),
            ("read_staging_tables", read_staging_tables),
            ("read_publication_markers", read_publication_markers),
            ("drop_stale_staging_table", drop_stale_staging_table),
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
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = prune_staging.main(
                ["--config", str(self.config), *extra], environ=environ, clock=lambda: NOW
            )
        for text in (stdout.getvalue(), stderr.getvalue()):
            for secret in (PASSWORD, CANARY_HOST, str(self.config.parent)):
                self.assertNotIn(secret, text)
        return code, stdout.getvalue(), stderr.getvalue()

    @staticmethod
    def _lines(text):
        return [json.loads(line) for line in text.splitlines()]

    def _names(self):
        return [call[0] for call in self.calls]

    def test_without_yes_it_only_lists(self):
        code, stdout, stderr = self._main("--older-than", "24h")

        self.assertEqual(0, code, stderr)
        self.assertEqual("", stderr)
        lines = self._lines(stdout)
        self.assertEqual(
            [
                (FOREIGN, "kept_not_generated"),
                (MARKED, "kept_published"),
                (RECENT, "kept_too_recent"),
                (OLD, "would_drop"),
                ("vmtrans_road_20261101t000000z", "would_drop"),
            ],
            [(line["staging_table"], line["disposition"]) for line in lines[:-1]],
        )
        self.assertEqual(
            {
                "event": "staging_prune_finished",
                "mode": "list",
                "older_than_seconds": 86400,
                "table_count": 5,
                "candidate_count": 2,
                "candidate_bytes": 30,
                "dropped_count": 0,
                "dropped_bytes": 0,
            },
            lines[-1],
        )
        self.assertNotIn("drop", self._names())
        self.assertNotIn("write_transaction", self._names())
        self.assertEqual(("lock", {"application_name": "vicmap_prune"}), self.calls[0])
        self.assertEqual(("read_staging_tables", "vicmap_staging"), self.calls[2])
        self.assertEqual(("unlock",), self.calls[-1])
        # Both locks are released.
        runlock.acquire_run_lock(self.runs).close()

    def test_with_yes_it_drops_only_the_candidates_each_under_a_checked_lock(self):
        self.drop_results["vmtrans_road_20261101t000000z"] = False  # changed meanwhile

        code, stdout, stderr = self._main("--older-than", "1d", "--yes")

        self.assertEqual(0, code, stderr)
        drops = [call for call in self.calls if call[0] == "drop"]
        self.assertEqual([OLD, "vmtrans_road_20261101t000000z"], [call[1] for call in drops])
        self.assertEqual(
            {
                "staging_schema": "vicmap_staging",
                "staging_table": OLD,
                "target_table": "vmprop_parcel_property",
                "run_ts": "20261124T054817Z",
            },
            drops[0][2],
        )
        for index, call in enumerate(self.calls):
            if call[0] == "drop":
                self.assertEqual(("write_transaction", PASSWORD), self.calls[index - 1])
                self.assertEqual(("check_alive",), self.calls[index - 2])
        lines = self._lines(stdout)
        dispositions = {line["staging_table"]: line["disposition"] for line in lines[:-1]}
        self.assertEqual("dropped", dispositions[OLD])
        self.assertEqual("kept_changed", dispositions["vmtrans_road_20261101t000000z"])
        self.assertEqual("kept_published", dispositions[MARKED])
        self.assertEqual("kept_too_recent", dispositions[RECENT])
        self.assertEqual("kept_not_generated", dispositions[FOREIGN])
        finished = lines[-1]
        self.assertEqual(
            ("drop", 2, 30, 1, 10),
            (finished["mode"], finished["candidate_count"], finished["candidate_bytes"],
             finished["dropped_count"], finished["dropped_bytes"]),
        )

    def test_a_failed_drop_stops_the_prune(self):
        self.drop_results[OLD] = audit.RecordFailed()

        code, stdout, stderr = self._main("--older-than", "24h", "--yes")

        self.assertEqual(1, code)
        (failure,) = self._lines(stderr)
        self.assertEqual(("db_staging_ddl_failed", OLD), (failure["reason"], failure["staging_table"]))
        self.assertEqual([OLD], [call[1] for call in self.calls if call[0] == "drop"])
        self.assertNotIn("staging_prune_finished", stdout)
        self.assertEqual(("unlock",), self.calls[-1])

    def test_a_lost_lock_stops_the_prune_before_the_next_drop(self):
        self.session.lost_after = 1

        code, stdout, stderr = self._main("--older-than", "24h", "--yes")

        self.assertEqual(1, code)
        (failure,) = self._lines(stderr)
        self.assertEqual("batch_lock_lost", failure["reason"])
        self.assertEqual([OLD], [call[1] for call in self.calls if call[0] == "drop"])

    def test_a_running_batch_stops_it_before_any_read(self):
        holder = runlock.acquire_run_lock(self.runs)
        self.addCleanup(holder.close)

        code, stdout, stderr = self._main("--older-than", "24h", "--yes")

        self.assertEqual(1, code)
        self.assertEqual("batch_lock_held", self._lines(stderr)[0]["reason"])
        self.assertEqual([], self.calls)
        self.assertEqual("", stdout)

    def test_a_held_database_lock_stops_it_before_any_read(self):
        self.lock_error = audit.BatchLockHeld()

        code, stdout, stderr = self._main("--older-than", "24h")

        self.assertEqual(1, code)
        self.assertEqual("batch_lock_held", self._lines(stderr)[0]["reason"])
        self.assertEqual(["lock"], self._names())
        runlock.acquire_run_lock(self.runs).close()

    def test_no_password_is_config_invalid_before_any_lock(self):
        code, stdout, stderr = self._main("--older-than", "24h", environ={})

        self.assertEqual(1, code)
        self.assertEqual("config_invalid", self._lines(stderr)[0]["reason"])
        self.assertEqual([], self.calls)

    def test_older_than_is_required_and_bounded(self):
        for argv in (
            [],
            ["--older-than", "24"],
            ["--older-than", "30m"],
            ["--older-than", "0h"],
            ["--older-than", "3651d"],
            ["--older-than", "-1d"],
        ):
            with self.subTest(argv=argv):
                with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                    prune_staging.main(["--config", str(self.config), *argv], environ={})
        self.assertEqual([], self.calls)


class LiveStagingPruneTest(unittest.TestCase):
    """The real marker read and drop as ``vicmap_loader``, in one rolled-back
    superuser transaction. Skips, never fails, without psycopg, either DSN,
    a reachable superuser connection or the publication marker table."""

    _DSN_ENV_VAR = "VICMAP_TEST_POSTGRES_DSN"
    _SUPERUSER_DSN_ENV_VAR = "VICMAP_TEST_POSTGRES_SUPERUSER_DSN"

    def _transaction(self):
        try:
            import psycopg
        except ImportError:
            self.skipTest("no psycopg installed -- live prune check skipped")
        for name in (self._DSN_ENV_VAR, self._SUPERUSER_DSN_ENV_VAR):
            if not os.environ.get(name):
                self.skipTest(f"{name} unset -- live check skipped, not failed")
        try:
            connection = psycopg.connect(
                os.environ[self._SUPERUSER_DSN_ENV_VAR], connect_timeout=2
            )
        except Exception as exc:  # noqa: BLE001 -- any connect failure just skips
            self.skipTest(f"no reachable PostgreSQL superuser connection: {exc}")
        self.addCleanup(connection.close)
        self.addCleanup(connection.rollback)
        cursor = connection.cursor()
        self.addCleanup(cursor.close)
        cursor.execute("SELECT to_regclass('vicmap_audit.publication')")
        if cursor.fetchone()[0] is None:
            self.skipTest("vicmap_audit.publication not provisioned -- skipped")
        return connection, cursor

    def test_the_real_marker_read_and_drop_as_the_loader(self):
        pid = os.getpid()
        schema = f"livetest_prune_{pid}"
        run_ts = "20000101T000000Z"
        stale_target = f"livetest_pt_{pid}"
        marked_target = f"livetest_pm_{pid}"
        viewed_target = f"livetest_pv_{pid}"
        stale = f"{stale_target}_{run_ts.casefold()}"
        marked = f"{marked_target}_{run_ts.casefold()}"
        viewed = f"{viewed_target}_{run_ts.casefold()}"
        connection, cursor = self._transaction()
        cursor.execute(f'CREATE SCHEMA "{schema}" AUTHORIZATION vicmap_loader')
        for name in (stale, marked, viewed):
            cursor.execute(f'CREATE TABLE "{schema}"."{name}" (id integer)')
            cursor.execute(f'ALTER TABLE "{schema}"."{name}" OWNER TO vicmap_loader')
        cursor.execute(f'CREATE VIEW "{schema}".livetest_dependent AS SELECT * FROM "{schema}"."{viewed}"')
        cursor.execute(
            "INSERT INTO vicmap_audit.publication "
            "(run_ts, manifest_digest, target_table, table_oid, server_version, published_at) "
            "VALUES (%s, %s, %s, 0, 'livetest', now())",
            (run_ts, "a" * 64, marked_target),
        )
        cursor.execute("SET ROLE vicmap_loader")

        tables = audit.read_staging_tables(cursor, staging_schema=schema)
        self.assertEqual(sorted([stale, marked, viewed]), [name for name, _ in tables])
        markers = audit.read_publication_markers(
            cursor, pairs=staging_prune.marker_pairs(tables)
        )
        self.assertEqual(frozenset({(marked_target, run_ts)}), markers)
        verdicts = {
            v.staging_table: v.disposition
            for v in staging_prune.plan_prune(tables, marked=markers, now=NOW, older_than=DAY)
        }
        self.assertEqual(
            {stale: "would_drop", marked: "kept_published", viewed: "would_drop"}, verdicts
        )

        kwargs = dict(staging_schema=schema, run_ts=run_ts)
        self.assertTrue(
            audit.drop_stale_staging_table(
                cursor, staging_table=stale, target_table=stale_target, **kwargs
            )
        )
        # The marker is re-checked under the lock: never dropped.
        self.assertFalse(
            audit.drop_stale_staging_table(
                cursor, staging_table=marked, target_table=marked_target, **kwargs
            )
        )
        # Gone already: nothing to do.
        self.assertFalse(
            audit.drop_stale_staging_table(
                cursor, staging_table=stale, target_table=stale_target, **kwargs
            )
        )
        self.assertEqual(
            sorted([marked, viewed]),
            [name for name, _ in audit.read_staging_tables(cursor, staging_schema=schema)],
        )
        # No CASCADE: a dependent view makes the drop fail, and the table stays.
        import psycopg

        cursor.execute("SAVEPOINT livetest_no_cascade")
        with self.assertRaises(psycopg.errors.DependentObjectsStillExist):
            audit.drop_stale_staging_table(
                cursor, staging_table=viewed, target_table=viewed_target, **kwargs
            )
        cursor.execute("ROLLBACK TO SAVEPOINT livetest_no_cascade")
        self.assertIn(
            viewed,
            [name for name, _ in audit.read_staging_tables(cursor, staging_schema=schema)],
        )


if __name__ == "__main__":
    unittest.main()
