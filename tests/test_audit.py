"""Tests for ``vicmap_acquire.audit`` (D-113..D-117, D-123, D-125).

Every live test here is either rolled back or cleaned up by superuser, keyed by
a pid-scoped ``livetest_*`` target. ``vicmap.vmadd_address`` and the real
``vicmap_audit`` rows are never touched, and the live tests skip -- never
fail -- without psycopg, the two test DSNs, or (for the race) the D-126
provisioning step.
"""

from __future__ import annotations

import os
import random
import threading
import time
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



_D = audit.OwnershipDecision


class OwnershipDecisionTest(unittest.TestCase):
    """The pure decision against a literal table written from the D-123 and
    D-125 text, not derived from the implementation."""

    def test_the_six_row_table_for_order_aaa111(self):
        expected = {
            # (live_oid, owner): decision for order "AAA111"
            (None, None): _D.CLAIM_NEW,
            (7, None): _D.UNOWNED_LIVE,
            (None, "AAA111"): _D.OWNED_BY_THIS_ORDER,
            (7, "AAA111"): _D.OWNED_BY_THIS_ORDER,
            (None, "BBB222"): _D.OWNED_BY_OTHER_ORDER,
            (7, "BBB222"): _D.OWNED_BY_OTHER_ORDER,
        }
        self.assertEqual(6, len(expected))
        for (live_oid, owner), decision in expected.items():
            with self.subTest(live_oid=live_oid, owner=owner):
                self.assertIs(
                    decision,
                    audit.decide_ownership(
                        live_oid=live_oid, owner=owner, order_id="AAA111"
                    ),
                )

    def test_an_owner_equal_to_the_order_wins_over_live_presence(self):
        for live_oid in (None, 7):
            self.assertIs(
                _D.OWNED_BY_THIS_ORDER,
                audit.decide_ownership(live_oid=live_oid, owner="Z9", order_id="Z9"),
            )

    def test_decision_values_are_closed_strings(self):
        self.assertEqual(
            {"claim_new", "owned_by_this_order", "unowned_live", "owned_by_other_order"},
            {d.value for d in _D},
        )


class _ModelCursor:
    """An in-memory stand-in for one transaction against ``order_layers`` and
    the live catalog. It dispatches on statement text (state read, claim
    INSERT, owner re-read) and emulates ``ON CONFLICT DO NOTHING RETURNING``.
    Pending claims become committed only when the model commits them."""

    def __init__(self, owners, live):
        self._owners = owners
        self._live = live
        self.pending: dict[str, str] = {}
        self.statements: list[str] = []
        self._row = None

    def _owner_of(self, target):
        if target in self.pending:
            return self.pending[target]
        return self._owners.get(target)

    def execute(self, query, params=None):
        text = query if isinstance(query, str) else query.as_string(None)
        self.statements.append(text)
        if text.startswith("SELECT (SELECT c.oid FROM pg_class c"):
            _schema, target, _target = params
            self._row = (
                1 if target in self._live else None,
                self._owner_of(target),
            )
        elif text.startswith("INSERT INTO"):
            target, order_id, _run_ts, _digest = params
            if self._owner_of(target) is not None:
                self._row = None
            else:
                self.pending[target] = order_id
                self._row = (order_id,)
        elif text.startswith("SELECT order_id FROM"):
            self._row = (self._owner_of(params[0]),)
        else:
            raise AssertionError(f"unexpected statement: {text}")

    def fetchone(self):
        return self._row


def _expected_publish(order_id, tables, owners, live):
    """The independent expected outcome, written from the decision text and not
    by calling ``decide_ownership``: refuse, naming the first table in sorted
    order that is owned by another order or is live without an owner."""

    for table in sorted(tables):
        owner = owners.get(table)
        if owner is not None and owner != order_id:
            return ("refused", table, "other")
        if owner is None and table in live:
            return ("refused", table, "unowned")
    return ("ok", None, None)


EPOCH_LENGTH = 20


def run_ownership_model(operations=5000, seed=20261105):
    """Drive ``claim_targets`` through ``operations`` random publish, adopt and
    legacy-create operations against the model. Returns a list of
    disagreements and invariant violations; empty means none."""

    rng = random.Random(seed)
    orders = ["AAA1", "BBB2", "CCC3", "DDD4"]
    tables = [f"livetest_m{i}" for i in range(6)]
    owners: dict[str, str] = {}
    live: set[str] = set()
    problems: list[str] = []
    for step in range(operations):
        if step % EPOCH_LENGTH == 0:
            # Operations only ever add state, so a long run saturates (every
            # table owned) and stops reaching the refusal paths. A fresh
            # database every EPOCH_LENGTH operations keeps them all reachable.
            owners.clear()
            live.clear()
        kind = rng.choices(("publish", "adopt", "legacy"), weights=(60, 20, 20))[0]
        before_owners = dict(owners)
        before_live = set(live)
        if kind == "legacy":
            table = rng.choice(tables)
            if table not in owners:
                live.add(table)
        elif kind == "adopt":
            order, table = rng.choice(orders), rng.choice(tables)
            if table in live and table not in owners:
                owners[table] = order
        else:
            order = rng.choice(orders)
            chosen = tuple(rng.sample(tables, rng.randint(1, 3)))
            cursor = _ModelCursor(owners, live)
            expected = _expected_publish(order, chosen, owners, live)
            try:
                audit.claim_targets(
                    cursor,
                    order_id=order,
                    run_ts="20261105T000000Z",
                    manifest_digest="a" * 64,
                    publish_schema="livetest_pub",
                    target_tables=chosen,
                )
                actual = ("ok", None, None)
            except audit.OwnershipRefused as refusal:
                kind_name = (
                    "other"
                    if refusal.decision is _D.OWNED_BY_OTHER_ORDER
                    else "unowned"
                )
                actual = ("refused", refusal.target_table, kind_name)
            if actual != expected:
                problems.append(f"step {step}: expected {expected}, got {actual}")
            if actual[0] == "ok":
                owners.update(cursor.pending)
                live.update(chosen)
            if actual[0] == "refused" and (
                owners != before_owners or live != before_live
            ):
                problems.append(f"step {step}: a refused publish changed state")
            for table in chosen:
                if (
                    before_owners.get(table) is None
                    and table in before_live
                    and owners.get(table) is not None
                ):
                    problems.append(f"step {step}: a publish owned a live unowned table")
        for table, owner in before_owners.items():
            if owners.get(table) != owner:
                problems.append(f"step {step}: owner of {table} changed")
    return problems


class OwnershipModelOracleTest(unittest.TestCase):
    """5000 random operations, seed 20261105, over 4 orders and 6 tables."""

    def test_zero_disagreements_and_no_invariant_violation(self):
        self.assertEqual([], run_ownership_model(5000, 20261105)[:5])

    def test_the_model_exercises_every_outcome(self):
        # Guard against a vacuous zero: the run must see ownership, refusal of
        # live unowned tables, and refusal of foreign-owned tables.
        rng_seen = {"ok": 0, "other": 0, "unowned": 0}
        original = audit.claim_targets

        def counting(cursor, **kwargs):
            try:
                result = original(cursor, **kwargs)
            except audit.OwnershipRefused as refusal:
                rng_seen[
                    "other"
                    if refusal.decision is _D.OWNED_BY_OTHER_ORDER
                    else "unowned"
                ] += 1
                raise
            rng_seen["ok"] += 1
            return result

        audit.claim_targets = counting
        try:
            run_ownership_model(5000, 20261105)
        finally:
            audit.claim_targets = original
        self.assertGreater(rng_seen["ok"], 100)
        self.assertGreater(rng_seen["other"], 100)
        self.assertGreater(rng_seen["unowned"], 100)


class _RecordingCursor:
    """Scripted per-target answers; records every executed statement."""

    def __init__(self, *, state=None, claim=None, reread=None):
        self.state = state or {}
        self.claim = claim or {}
        self.reread = reread or {}
        self.statements: list[str] = []
        self.params: list = []
        self._row = None

    def execute(self, query, params=None):
        text = query if isinstance(query, str) else query.as_string(None)
        self.statements.append(text)
        self.params.append(params)
        if text.startswith("SELECT (SELECT c.oid FROM pg_class c"):
            self._row = self.state[params[1]]
        elif text.startswith("INSERT INTO"):
            self._row = self.claim.get(params[0], (params[1],))
        elif text.startswith("SELECT order_id FROM"):
            self._row = (self.reread[params[0]],)
        else:
            raise AssertionError(text)

    def fetchone(self):
        return self._row


_GOOD = dict(
    order_id="AAA111",
    run_ts="20261105T000000Z",
    manifest_digest="b" * 64,
    publish_schema="vicmap",
)


class ClaimTargetsCompositionTest(unittest.TestCase):
    def test_targets_are_processed_in_sorted_order_with_one_state_statement_each(self):
        cursor = _RecordingCursor(state={"a_t": (None, None), "b_t": (None, None)})
        result = audit.claim_targets(cursor, target_tables=("b_t", "a_t"), **_GOOD)
        self.assertEqual(
            (("a_t", _D.CLAIM_NEW), ("b_t", _D.CLAIM_NEW)), result
        )
        states = [
            (text, params)
            for text, params in zip(cursor.statements, cursor.params)
            if "pg_class" in text
        ]
        self.assertEqual(["a_t", "b_t"], [params[1] for _text, params in states])
        for text, params in states:
            self.assertIn("order_layers", text)
            self.assertNotIn("SELECT t.oid FROM pg_class", text)
            self.assertEqual(("vicmap", params[1], params[1]), params)

    def test_a_claim_insert_is_issued_only_for_claim_new(self):
        cursor = _RecordingCursor(
            state={"a_t": (None, "AAA111"), "b_t": (None, None)}
        )
        audit.claim_targets(cursor, target_tables=("a_t", "b_t"), **_GOOD)
        inserts = [t for t in cursor.statements if t.startswith("INSERT INTO")]
        self.assertEqual(1, len(inserts))
        self.assertIn("ON CONFLICT (target_table) DO NOTHING RETURNING", inserts[0])
        self.assertIn('"vicmap_audit"."order_layers"', inserts[0])

    def test_a_lost_race_to_another_order_is_refused(self):
        cursor = _RecordingCursor(
            state={"a_t": (None, None)}, claim={"a_t": None}, reread={"a_t": "BBB222"}
        )
        with self.assertRaises(audit.OwnershipRefused) as raised:
            audit.claim_targets(cursor, target_tables=("a_t",), **_GOOD)
        self.assertIs(_D.OWNED_BY_OTHER_ORDER, raised.exception.decision)
        self.assertEqual("BBB222", raised.exception.owner_order_id)

    def test_a_lost_race_to_the_same_order_proceeds(self):
        cursor = _RecordingCursor(
            state={"a_t": (None, None)}, claim={"a_t": None}, reread={"a_t": "AAA111"}
        )
        result = audit.claim_targets(cursor, target_tables=("a_t",), **_GOOD)
        self.assertEqual((("a_t", _D.OWNED_BY_THIS_ORDER),), result)

    def test_after_a_refusal_no_further_statement_is_executed(self):
        cursor = _RecordingCursor(
            state={"a_t": (5, None), "b_t": (None, None)}
        )
        with self.assertRaises(audit.OwnershipRefused) as raised:
            audit.claim_targets(cursor, target_tables=("b_t", "a_t"), **_GOOD)
        self.assertIs(_D.UNOWNED_LIVE, raised.exception.decision)
        self.assertEqual(1, len(cursor.statements))

    def test_invalid_arguments_raise_value_error_with_zero_statements(self):
        bad_cases = {
            "duplicate": dict(target_tables=("a_t", "a_t")),
            "empty": dict(target_tables=()),
            "bad order id": dict(target_tables=("a_t",), order_id="bad id"),
            "short digest": dict(target_tables=("a_t",), manifest_digest="b" * 63),
            "upper digest": dict(target_tables=("a_t",), manifest_digest="B" * 64),
            "public schema": dict(target_tables=("a_t",), publish_schema="public"),
            "bad schema": dict(target_tables=("a_t",), publish_schema="a;b"),
            "bad target": dict(target_tables=("A-T",)),
            "empty run_ts": dict(target_tables=("a_t",), run_ts=""),
        }
        for name, override in bad_cases.items():
            with self.subTest(name):
                cursor = _RecordingCursor(state={"a_t": (None, None)})
                kwargs = {**_GOOD, **override}
                with self.assertRaises(ValueError):
                    audit.claim_targets(cursor, **kwargs)
                self.assertEqual([], cursor.statements)

    def test_a_refusal_str_is_its_closed_code(self):
        unowned = audit.OwnershipRefused(
            decision=_D.UNOWNED_LIVE, target_table="a_t", owner_order_id=None
        )
        other = audit.OwnershipRefused(
            decision=_D.OWNED_BY_OTHER_ORDER, target_table="a_t", owner_order_id="BBB2"
        )
        self.assertEqual("pub_target_unowned", str(unowned))
        self.assertEqual("pub_target_owned_by_other_order", str(other))
        self.assertEqual(unowned.code, str(unowned))
        for bad in (_D.CLAIM_NEW, _D.OWNED_BY_THIS_ORDER):
            with self.assertRaises(ValueError):
                audit.OwnershipRefused(
                    decision=bad, target_table="a_t", owner_order_id=None
                )
        with self.assertRaises(ValueError):
            audit.OwnershipRefused(
                decision=_D.UNOWNED_LIVE, target_table="A T", owner_order_id=None
            )
        self.assertIsInstance(unowned, audit.AuditFailure)


class LiveClaimRaceTest(_LiveAuditMixin, unittest.TestCase):
    """Two real loader transactions race to claim one new target. The unique
    key arbitrates: the second blocks until the first finishes."""

    def _require_provisioned(self, superuser):
        with superuser.cursor() as cursor:
            cursor.execute("SELECT to_regclass('vicmap_audit.order_layers')")
            if cursor.fetchone()[0] is None:
                self.skipTest(
                    "vicmap_audit.order_layers not provisioned yet -- the "
                    "operator runs the v2 script at the D-126 checkpoint "
                    "(Plan 07-03); skipped, not failed"
                )

    def _race(self, *, first_commits: bool):
        import psycopg

        pid = os.getpid()
        target = f"livetest_race_{pid}"
        order_a, order_b = f"LRA{pid}", f"LRB{pid}"
        superuser = self._open_superuser(autocommit=True)
        self._require_provisioned(superuser)

        def cleanup():
            with superuser.cursor() as cursor:
                cursor.execute(
                    "DELETE FROM vicmap_audit.order_layers WHERE target_table = %s",
                    (target,),
                )

        cleanup()
        self.addCleanup(cleanup)

        a_claimed = threading.Event()
        b_started = threading.Event()
        outcome: dict = {}

        def connect():
            connection = psycopg.connect(
                os.environ[self._DSN_ENV_VAR],
                connect_timeout=self._CONNECT_TIMEOUT_SECONDS,
            )
            connection.autocommit = False
            with connection.cursor() as cursor:
                cursor.execute("SET lock_timeout = '10s'")
            return connection

        def claim(connection, order_id):
            with connection.cursor() as cursor:
                return audit.claim_targets(
                    cursor,
                    order_id=order_id,
                    run_ts="20261105T000000Z",
                    manifest_digest="e" * 64,
                    publish_schema=f"livetest_racepub_{pid}",
                    target_tables=(target,),
                )

        def run_a():
            connection = connect()
            try:
                outcome["a"] = claim(connection, order_a)
                a_claimed.set()
                b_started.wait(timeout=10)
                time.sleep(1.0)
                if first_commits:
                    connection.commit()
                else:
                    connection.rollback()
            except BaseException as exc:  # noqa: BLE001 -- surfaced to the test
                outcome["a_error"] = exc
                a_claimed.set()
            finally:
                connection.close()

        def run_b():
            connection = connect()
            try:
                a_claimed.wait(timeout=10)
                b_started.set()
                started = time.monotonic()
                try:
                    outcome["b"] = claim(connection, order_b)
                except audit.OwnershipRefused as refusal:
                    outcome["b_refused"] = refusal
                outcome["b_seconds"] = time.monotonic() - started
                connection.rollback()
            except BaseException as exc:  # noqa: BLE001 -- surfaced to the test
                outcome["b_error"] = exc
            finally:
                connection.close()

        threads = [threading.Thread(target=run_a), threading.Thread(target=run_b)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=30)
            self.assertFalse(thread.is_alive())
        self.assertNotIn("a_error", outcome, outcome.get("a_error"))
        self.assertNotIn("b_error", outcome, outcome.get("b_error"))
        return outcome, target, order_a, superuser

    def test_the_second_claimer_is_refused_after_the_first_commits(self):
        outcome, target, order_a, superuser = self._race(first_commits=True)
        self.assertEqual(((target, _D.CLAIM_NEW),), outcome["a"])
        refusal = outcome["b_refused"]
        self.assertIs(_D.OWNED_BY_OTHER_ORDER, refusal.decision)
        self.assertEqual(order_a, refusal.owner_order_id)
        self.assertGreaterEqual(outcome["b_seconds"], 0.5)
        with superuser.cursor() as cursor:
            cursor.execute(
                "SELECT order_id FROM vicmap_audit.order_layers WHERE target_table = %s",
                (target,),
            )
            self.assertEqual([(order_a,)], cursor.fetchall())

    def test_the_second_claimer_wins_when_the_first_rolls_back(self):
        outcome, target, _order_a, superuser = self._race(first_commits=False)
        self.assertEqual(((target, _D.CLAIM_NEW),), outcome["b"])
        self.assertGreaterEqual(outcome["b_seconds"], 0.5)
        with superuser.cursor() as cursor:
            cursor.execute(
                "SELECT count(*) FROM vicmap_audit.order_layers WHERE target_table = %s",
                (target,),
            )
            self.assertEqual(0, cursor.fetchone()[0])


if __name__ == "__main__":
    unittest.main()
