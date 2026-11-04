"""Tests for ``vicmap_acquire.audit`` (D-113..D-117, D-123, D-125).

Every live test here is either rolled back or cleaned up by superuser, keyed by
a pid-scoped ``livetest_*`` target. ``vicmap.vmadd_address`` and the real
``vicmap_audit`` rows are never touched, and the live tests skip -- never
fail -- without psycopg, the two test DSNs, or (for the race) the D-126
provisioning step.
"""

from __future__ import annotations

import os
import unittest
from pathlib import Path

from vicmap_acquire import audit

REPO_ROOT = Path(__file__).resolve().parents[1]
V2_SCRIPT = REPO_ROOT / "db" / "provision_vicmap_audit_v2.sql"


class _LiveAuditMixin:
    """Skips -- never fails -- without psycopg, either test DSN, or a
    reachable superuser connection."""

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
            self.skipTest(f"no reachable PostgreSQL superuser connection: {exc}")
        connection.autocommit = autocommit
        self.addCleanup(connection.close)
        return connection

    def _provisioned_transaction(self):
        """A non-autocommit superuser cursor that has already executed the v2
        script text. The transaction is always rolled back in cleanup, so
        nothing the test or the script creates persists."""

        connection = self._open_superuser(autocommit=False)
        self.addCleanup(connection.rollback)
        cursor = connection.cursor()
        self.addCleanup(cursor.close)
        cursor.execute(V2_SCRIPT.read_text(encoding="utf-8"))
        return connection, cursor


class LiveOwnershipTracerTest(_LiveAuditMixin, unittest.TestCase):
    """The tracer: the v2 DDL, then ``claim_targets`` as ``vicmap_loader``,
    then an ownership row and the refusals, inside one rolled-back live
    transaction."""

    def test_claim_reclaim_and_refusals_as_the_loader_role(self):
        pid = os.getpid()
        order_a = f"LTA{pid}"
        order_b = f"LTB{pid}"
        publish_schema = f"livetest_otpub_{pid}"
        target = f"livetest_ot_{pid}"
        live_unowned = f"livetest_otlive_{pid}"
        digest = "a" * 64
        run_ts = "20261105T000000Z"

        _connection, cursor = self._provisioned_transaction()
        cursor.execute(f'CREATE SCHEMA "{publish_schema}"')
        cursor.execute(f'CREATE TABLE "{publish_schema}"."{live_unowned}" (id integer)')
        cursor.execute("SET ROLE vicmap_loader")

        claimed = audit.claim_targets(
            cursor,
            order_id=order_a,
            run_ts=run_ts,
            manifest_digest=digest,
            publish_schema=publish_schema,
            target_tables=(target,),
        )
        self.assertEqual(((target, audit.OwnershipDecision.CLAIM_NEW),), claimed)
        cursor.execute(
            "SELECT order_id, source FROM vicmap_audit.order_layers "
            "WHERE target_table = %s",
            (target,),
        )
        self.assertEqual([(order_a, "publish")], cursor.fetchall())

        again = audit.claim_targets(
            cursor,
            order_id=order_a,
            run_ts=run_ts,
            manifest_digest=digest,
            publish_schema=publish_schema,
            target_tables=(target,),
        )
        self.assertEqual(
            ((target, audit.OwnershipDecision.OWNED_BY_THIS_ORDER),), again
        )
        cursor.execute(
            "SELECT count(*) FROM vicmap_audit.order_layers WHERE target_table = %s",
            (target,),
        )
        self.assertEqual(1, cursor.fetchone()[0])

        with self.assertRaises(audit.OwnershipRefused) as other:
            audit.claim_targets(
                cursor,
                order_id=order_b,
                run_ts=run_ts,
                manifest_digest=digest,
                publish_schema=publish_schema,
                target_tables=(target,),
            )
        self.assertEqual(
            audit.OwnershipDecision.OWNED_BY_OTHER_ORDER, other.exception.decision
        )
        self.assertEqual(order_a, other.exception.owner_order_id)
        self.assertEqual(target, other.exception.target_table)
        self.assertEqual("pub_target_owned_by_other_order", str(other.exception))

        with self.assertRaises(audit.OwnershipRefused) as unowned:
            audit.claim_targets(
                cursor,
                order_id=order_a,
                run_ts=run_ts,
                manifest_digest=digest,
                publish_schema=publish_schema,
                target_tables=(live_unowned,),
            )
        self.assertEqual(
            audit.OwnershipDecision.UNOWNED_LIVE, unowned.exception.decision
        )
        self.assertIsNone(unowned.exception.owner_order_id)
        self.assertEqual("pub_target_unowned", str(unowned.exception))
        cursor.execute(
            "SELECT count(*) FROM vicmap_audit.order_layers WHERE target_table = %s",
            (live_unowned,),
        )
        self.assertEqual(0, cursor.fetchone()[0])


if __name__ == "__main__":
    unittest.main()
