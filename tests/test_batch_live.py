"""Live tests of the batch's database lock (D-171, BATCH-03).

They run against the test DSN, which is the REAL database, so the lock key is
pid-derived (classid "LIVE", objid the pid) and asserted unequal to
``audit.BATCH_LOCK_KEY``: a test can never contend with, release or steal a
real run's lock (PROHIB-35). A session advisory lock leaves no row behind. The
only thing the superuser does is read ``pg_stat_activity`` and end the test's
own lock session, matched by a test-unique ``application_name``. No table is
read or written. They skip -- never fail -- without psycopg or either DSN.
"""

from __future__ import annotations

import os
import select
import signal
import subprocess
import sys
import time
import unittest
from pathlib import Path

from vicmap_acquire import audit

REPO_ROOT = Path(__file__).resolve().parents[1]

_DSN_ENV_VAR = "VICMAP_TEST_POSTGRES_DSN"
_SUPERUSER_DSN_ENV_VAR = "VICMAP_TEST_POSTGRES_SUPERUSER_DSN"
_CHILD_DSN_ENV_VAR = "VICMAP_LIVETEST_LOCK_DSN"
_RELEASE_DEADLINE_SECONDS = 10.0
_POLL_SECONDS = 0.05

# The SIGKILL holder. The DSN arrives through the environment, never argv; the
# key and application name are not secrets.
_CHILD_SCRIPT = """
import os, sys, time
from psycopg.conninfo import conninfo_to_dict
from vicmap_acquire import audit
info = conninfo_to_dict(os.environ[%r])
policy = audit.AuditPolicy(
    host=info["host"], port=int(info.get("port", 5432)), dbname=info["dbname"],
    user=info["user"], publish_schema="vicmap", connect_timeout_seconds=5,
    statement_timeout_seconds=60, lock_timeout_seconds=10,
)
session = audit.acquire_batch_lock(
    policy, info.get("password", ""), key=(int(sys.argv[1]), int(sys.argv[2])),
    application_name=sys.argv[3],
)
print("held", flush=True)
time.sleep(120)
""" % _CHILD_DSN_ENV_VAR


class LiveBatchLockTest(unittest.TestCase):
    """The fourth must-have of Plan 09-04, against the real server."""

    def setUp(self):
        try:
            import psycopg  # noqa: F401 -- presence probe only
        except ImportError:
            self.skipTest("no psycopg installed -- live lock check skipped")
        for name in (_DSN_ENV_VAR, _SUPERUSER_DSN_ENV_VAR):
            if not os.environ.get(name):
                self.skipTest(f"{name} unset -- live lock check skipped, not failed")
        from psycopg.conninfo import conninfo_to_dict

        info = conninfo_to_dict(os.environ[_DSN_ENV_VAR])
        if not info.get("host") or not info.get("user") or not info.get("dbname"):
            self.skipTest("the loader DSN does not name host, user and dbname")
        self.policy = audit.AuditPolicy(
            host=info["host"],
            port=int(info.get("port", 5432)),
            dbname=info["dbname"],
            user=info["user"],
            publish_schema="vicmap",
            connect_timeout_seconds=5,
            statement_timeout_seconds=60,
            lock_timeout_seconds=10,
        )
        self.password = info.get("password", "")
        self.loader = info["user"]
        self.pid = os.getpid()
        # classid is the ASCII bytes "LIVE"; the production classid is "VMAP".
        self.key = (0x4C495645, self.pid)
        self.assertNotEqual(audit.BATCH_LOCK_KEY, self.key)
        self.assertNotEqual(audit.BATCH_LOCK_KEY[0], self.key[0])

    def _name(self, suffix):
        return f"livetest_lock_{self.pid}_{suffix}"

    def _acquire(self, name):
        session = audit.acquire_batch_lock(
            self.policy, self.password, key=self.key, application_name=name
        )
        self.addCleanup(session.close)
        return session

    def _superuser(self):
        import psycopg

        connection = psycopg.connect(
            os.environ[_SUPERUSER_DSN_ENV_VAR], connect_timeout=5, autocommit=True
        )
        self.addCleanup(connection.close)
        return connection

    def _sessions(self, superuser, name):
        return superuser.execute(
            "SELECT pid, state FROM pg_stat_activity "
            "WHERE application_name = %s AND usename = %s",
            (name, self.loader),
        ).fetchall()

    def _poll_acquire(self, name):
        """Acquire within the deadline; release is asynchronous, so it is
        polled and never asserted to be instant."""

        deadline = time.monotonic() + _RELEASE_DEADLINE_SECONDS
        while True:
            try:
                return self._acquire(name), time.monotonic()
            except audit.BatchLockHeld:
                if time.monotonic() >= deadline:
                    self.fail("the lock was not released within the deadline")
                time.sleep(_POLL_SECONDS)

    def test_a_second_session_is_refused_and_the_holder_idles_outside_a_transaction(self):
        name = self._name("holder")
        holder = self._acquire(name)
        with self.assertRaises(audit.BatchLockHeld) as raised:
            self._acquire(self._name("second"))
        self.assertEqual("batch_lock_held", str(raised.exception))
        holder.check_alive()

        superuser = self._superuser()
        sessions = self._sessions(superuser, name)
        self.assertEqual(1, len(sessions), "exactly one holder session")
        self.assertEqual("idle", sessions[0][1])
        self.assertEqual([], self._sessions(superuser, self._name("second")),
                         "the refused session was closed")
        locks = superuser.execute(
            "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' "
            "AND classid = %s::integer::oid AND objid = %s::integer::oid "
            "AND objsubid = 2 AND pid = %s AND granted",
            (self.key[0], self.key[1], sessions[0][0]),
        ).fetchone()[0]
        self.assertEqual(1, locks, "the holder owns the two-int advisory lock")

        holder.close()
        holder.close()
        again, _at = self._poll_acquire(self._name("after_close"))
        again.check_alive()

    def test_a_sigkilled_holder_releases_the_lock(self):
        name = self._name("child")
        env = dict(os.environ)
        env[_CHILD_DSN_ENV_VAR] = os.environ[_DSN_ENV_VAR]
        child = subprocess.Popen(
            [sys.executable, "-c", _CHILD_SCRIPT, str(self.key[0]), str(self.key[1]), name],
            cwd=REPO_ROOT,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
        )

        def reap():
            if child.poll() is None:
                child.kill()
            child.wait(timeout=10)
            child.stdout.close()

        self.addCleanup(reap)
        ready, _w, _x = select.select([child.stdout], [], [], 20)
        line = child.stdout.readline() if ready else ""
        self.assertEqual("held", line.strip(), f"child exit status {child.poll()}")

        with self.assertRaises(audit.BatchLockHeld):
            self._acquire(self._name("blocked"))

        child.send_signal(signal.SIGKILL)
        killed_at = time.monotonic()
        child.wait(timeout=10)
        self.assertEqual(-signal.SIGKILL, child.returncode)
        session, acquired_at = self._poll_acquire(self._name("after_kill"))
        session.check_alive()
        self.assertLess(acquired_at - killed_at, _RELEASE_DEADLINE_SECONDS)

    def test_check_alive_raises_lost_once_the_server_ends_the_session(self):
        name = self._name("terminated")
        session = self._acquire(name)
        session.check_alive()
        superuser = self._superuser()
        sessions = self._sessions(superuser, name)
        self.assertEqual(1, len(sessions), "exactly one session to end")
        ended = superuser.execute(
            "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
            "WHERE pid = %s AND application_name = %s AND usename = %s",
            (sessions[0][0], name, self.loader),
        ).fetchall()
        self.assertEqual([(True,)], ended)
        deadline = time.monotonic() + _RELEASE_DEADLINE_SECONDS
        while self._sessions(superuser, name):
            if time.monotonic() >= deadline:
                self.fail("the terminated session did not go away")
            time.sleep(_POLL_SECONDS)
        with self.assertRaises(audit.BatchLockLost) as raised:
            session.check_alive()
        self.assertEqual("batch_lock_lost", str(raised.exception))
        replacement, _at = self._poll_acquire(self._name("replacement"))
        replacement.check_alive()

    def test_check_alive_raises_lost_when_the_live_session_no_longer_holds_the_lock(self):
        # Review CR-01: a live socket is not a held lock. The test releases
        # its own pid-derived lock on its own session; no other lock is read
        # or touched.
        session = self._acquire(self._name("released"))
        session.check_alive()
        released = session._connection.execute(
            "SELECT pg_advisory_unlock(%s::integer, %s::integer)", self.key
        ).fetchone()
        self.assertEqual((True,), released)
        with self.assertRaises(audit.BatchLockLost):
            session.check_alive()

    def test_check_alive_sees_a_negative_key_part(self):
        # The int4-to-oid cast keeps the bit pattern pg_locks shows.
        self.key = (0x4C495645, -self.pid)
        session = self._acquire(self._name("negative"))
        session.check_alive()


if __name__ == "__main__":
    unittest.main()
