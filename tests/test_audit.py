"""Tests for ``vicmap_acquire.audit`` (D-113..D-117, D-123, D-125).

Every live test here is either rolled back or cleaned up by superuser, keyed by
a pid-scoped ``livetest_*`` target. ``vicmap.vmadd_address`` and the real
``vicmap_audit`` rows are never touched, and the live tests skip -- never
fail -- without psycopg, the two test DSNs, or (for the race) the D-126
provisioning step.
"""

from __future__ import annotations

import ast
import contextlib
import dataclasses
import os
import random
import re
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from psycopg import errors as pg_errors

from vicmap_acquire import adoption, audit, evidence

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

    def _require_provisioned(self, superuser):
        with superuser.cursor() as cursor:
            cursor.execute("SELECT to_regclass('vicmap_audit.order_layers')")
            if cursor.fetchone()[0] is None:
                self.skipTest(
                    "vicmap_audit.order_layers not provisioned yet -- the "
                    "operator runs the v2 script at the D-126 checkpoint "
                    "(Plan 07-03); skipped, not failed"
                )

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

    def test_a_live_view_or_partition_is_refused_as_not_a_table(self):
        # WR-02 against the real catalog: the guard must agree with the listing
        # about which live relations are adoptable.
        pid = os.getpid()
        publish_schema = f"livetest_ntpub_{pid}"
        view = f"livetest_ntview_{pid}"
        parent = f"livetest_ntparent_{pid}"
        part = f"livetest_ntpart_{pid}"
        table = f"livetest_nttable_{pid}"

        _connection, cursor = self._provisioned_transaction()
        cursor.execute(f'CREATE SCHEMA "{publish_schema}"')
        cursor.execute(f'CREATE TABLE "{publish_schema}"."{table}" (id integer)')
        cursor.execute(f'CREATE VIEW "{publish_schema}"."{view}" AS SELECT 1 AS id')
        cursor.execute(
            f'CREATE TABLE "{publish_schema}"."{parent}" (id integer) '
            "PARTITION BY RANGE (id)"
        )
        cursor.execute(
            f'CREATE TABLE "{publish_schema}"."{part}" '
            f'PARTITION OF "{publish_schema}"."{parent}" FOR VALUES FROM (0) TO (10)'
        )
        cursor.execute("SET ROLE vicmap_loader")

        expected = {
            view: audit.OwnershipDecision.LIVE_NOT_A_TABLE,
            part: audit.OwnershipDecision.LIVE_NOT_A_TABLE,
            table: audit.OwnershipDecision.UNOWNED_LIVE,
            # a partitioned parent is adoptable, exactly as the listing says
            parent: audit.OwnershipDecision.UNOWNED_LIVE,
        }
        for target, decision in expected.items():
            with self.subTest(target=target):
                with self.assertRaises(audit.OwnershipRefused) as refused:
                    audit.claim_targets(
                        cursor,
                        order_id=f"LTA{pid}",
                        run_ts="20261105T000000Z",
                        manifest_digest="a" * 64,
                        publish_schema=publish_schema,
                        target_tables=(target,),
                    )
                self.assertIs(decision, refused.exception.decision)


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
            {
                "claim_new",
                "owned_by_this_order",
                "unowned_live",
                "owned_by_other_order",
                "live_not_a_table",
            },
            {d.value for d in _D},
        )

    def test_a_live_relation_adoption_cannot_list_has_its_own_decision(self):
        # WR-02: only an unowned live relation is affected; an owner still wins
        # and a name nothing holds is still free.
        for live_oid, owner, adoptable, decision in (
            (7, None, False, _D.LIVE_NOT_A_TABLE),
            (7, None, True, _D.UNOWNED_LIVE),
            (7, "AAA111", False, _D.OWNED_BY_THIS_ORDER),
            (7, "BBB222", False, _D.OWNED_BY_OTHER_ORDER),
            (None, None, False, _D.CLAIM_NEW),
        ):
            with self.subTest(live_oid=live_oid, owner=owner, adoptable=adoptable):
                self.assertIs(
                    decision,
                    audit.decide_ownership(
                        live_oid=live_oid,
                        owner=owner,
                        order_id="AAA111",
                        live_is_adoptable=adoptable,
                    ),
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
        if text.startswith("WITH live AS (SELECT c.oid"):
            _schema, target, _target = params
            self._row = (
                1 if target in self._live else None,
                self._owner_of(target),
                True,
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
        if text.startswith("WITH live AS (SELECT c.oid"):
            row = self.state[params[1]]
            # (live_oid, owner) or (live_oid, owner, adoptable); adoptable
            # defaults to True so the older two-column scripts stay valid.
            self._row = row if len(row) == 3 else (*row, True)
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

    def test_a_live_non_table_is_refused_with_its_own_reason(self):
        cursor = _RecordingCursor(state={"a_t": (5, None, False)})
        with self.assertRaises(audit.OwnershipRefused) as raised:
            audit.claim_targets(cursor, target_tables=("a_t",), **_GOOD)
        self.assertIs(_D.LIVE_NOT_A_TABLE, raised.exception.decision)
        self.assertEqual("pub_target_not_a_table", str(raised.exception))
        self.assertIsNone(raised.exception.owner_order_id)
        self.assertEqual(1, len(cursor.statements))

    def test_the_state_read_uses_the_same_predicate_as_the_listing(self):
        # WR-02: the guard and the listing must agree on what is adoptable.
        text = audit._STATE_SQL
        for fragment in (
            "c.relkind IN ('r', 'p')",
            "NOT c.relispartition",
            "d.deptype = 'e'",
        ):
            self.assertIn(fragment, text)
            self.assertIn(fragment, audit._UNOWNED_SQL)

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
        not_a_table = audit.OwnershipRefused(
            decision=_D.LIVE_NOT_A_TABLE, target_table="a_t", owner_order_id=None
        )
        self.assertEqual("pub_target_not_a_table", str(not_a_table))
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



class _InsertSelectCursor:
    """Records every statement and parameter set; answers INSERT ... RETURNING
    with a scripted row and SELECT with scripted rows."""

    def __init__(self, *, returning=("x",), rows=()):
        self.returning = returning
        self.rows = list(rows)
        self.statements: list[str] = []
        self.params: list = []

    def execute(self, query, params=None):
        text = query if isinstance(query, str) else query.as_string(None)
        self.statements.append(text)
        self.params.append(params)

    def fetchone(self):
        return self.returning

    def fetchall(self):
        return list(self.rows)


_SHA = "f" * 64
_FP = "ab" * 8
_NOW = datetime(2026, 11, 5, 3, 0, tzinfo=timezone(timedelta(hours=11)))


def _call_every_helper(cursor):
    audit.record_order(cursor, order_id="ORD1")
    audit.record_message(
        cursor,
        message_fingerprint=_FP,
        order_id=None,
        classification="data_delivery",
        received_at=_NOW,
    )
    audit.record_artifact(
        cursor,
        artifact_sha256=_SHA,
        order_id="ORD1",
        byte_count=5,
        origin="operator_zip",
        message_fingerprint=None,
    )
    audit.record_outcome(
        cursor,
        order_id="ORD1",
        artifact_sha256=_SHA,
        run_ts="20261105T000000Z",
        status="loaded",
        reason=None,
    )
    audit.read_outcomes(cursor, order_id="ORD1", artifact_sha256=_SHA)
    audit.read_order_layers(cursor)


class AuditRecordCompositionTest(unittest.TestCase):
    def test_every_statement_is_insert_or_select_with_bind_parameters(self):
        cursor = _InsertSelectCursor()
        _call_every_helper(cursor)
        self.assertEqual(6, len(cursor.statements))
        for text in cursor.statements:
            self.assertTrue(text.startswith(("INSERT INTO", "SELECT")), text)
            for verb in ("UPDATE", "DELETE", "TRUNCATE", "DROP", "CREATE", "ALTER"):
                self.assertNotIn(verb, text)
        for text, params in zip(cursor.statements[:4], cursor.params[:4]):
            self.assertIn("%s", text)
            self.assertIsInstance(params, tuple)
        self.assertEqual(
            "ORD1", cursor.params[0][0], "values travel as parameters, not text"
        )
        for text in cursor.statements:
            self.assertNotIn("ORD1", text)

    def test_the_conflict_clauses_name_each_table_key(self):
        cursor = _InsertSelectCursor()
        _call_every_helper(cursor)
        orders, messages, artifacts, outcomes = cursor.statements[:4]
        self.assertIn("ON CONFLICT (order_id) DO NOTHING", orders)
        self.assertIn("ON CONFLICT (message_fingerprint) DO NOTHING", messages)
        self.assertIn("ON CONFLICT (artifact_sha256) DO NOTHING", artifacts)
        self.assertNotIn("ON CONFLICT", outcomes)
        self.assertIn("RETURNING outcome_id", outcomes)

    def test_a_repeat_returns_false_and_a_first_insert_true(self):
        self.assertTrue(
            audit.record_order(_InsertSelectCursor(returning=("ORD1",)), order_id="ORD1")
        )
        self.assertFalse(
            audit.record_order(_InsertSelectCursor(returning=None), order_id="ORD1")
        )

    def test_record_outcome_returns_the_identity_and_fails_closed_without_one(self):
        cursor = _InsertSelectCursor(returning=(41,))
        self.assertEqual(
            41,
            audit.record_outcome(
                cursor,
                order_id="ORD1",
                artifact_sha256=_SHA,
                run_ts="r",
                status="loaded",
                reason="ok",
            ),
        )
        with self.assertRaises(audit.AuditFailure):
            audit.record_outcome(
                _InsertSelectCursor(returning=None),
                order_id="ORD1",
                artifact_sha256=_SHA,
                run_ts="r",
                status="loaded",
                reason=None,
            )

    def test_message_time_is_normalised_to_utc(self):
        cursor = _InsertSelectCursor()
        audit.record_message(
            cursor,
            message_fingerprint=_FP,
            order_id="ORD1",
            classification="data_delivery",
            received_at=_NOW,
        )
        received = cursor.params[0][3]
        self.assertEqual(timedelta(0), received.utcoffset())
        self.assertEqual(_NOW, received)

    def test_read_helpers_return_frozen_records_in_utc(self):
        row = (3, "ORD1", _SHA, "r", "loaded", None, _NOW)
        records = audit.read_outcomes(
            _InsertSelectCursor(rows=[row]), order_id="ORD1", artifact_sha256=_SHA
        )
        self.assertEqual(3, records[0].outcome_id)
        self.assertEqual(timedelta(0), records[0].recorded_at.utcoffset())
        with self.assertRaises(Exception):
            records[0].status = "x"
        layers = audit.read_order_layers(
            _InsertSelectCursor(
                rows=[("t_a", "ORD1", "publish", "r", "c" * 64, _NOW)]
            )
        )
        self.assertEqual("t_a", layers[0].target_table)
        self.assertEqual(timedelta(0), layers[0].claimed_at.utcoffset())

    def test_invalid_arguments_raise_value_error_before_any_statement(self):
        calls = {
            "order id": lambda c: audit.record_order(c, order_id="bad id"),
            "short fingerprint": lambda c: audit.record_message(
                c, message_fingerprint="abc", order_id=None,
                classification="x", received_at=_NOW),
            "upper fingerprint": lambda c: audit.record_message(
                c, message_fingerprint="AB" * 8, order_id=None,
                classification="x", received_at=_NOW),
            "naive time": lambda c: audit.record_message(
                c, message_fingerprint=_FP, order_id=None,
                classification="x", received_at=datetime(2026, 11, 5)),
            "classification": lambda c: audit.record_message(
                c, message_fingerprint=_FP, order_id=None,
                classification="Not Ok", received_at=_NOW),
            "origin": lambda c: audit.record_artifact(
                c, artifact_sha256=_SHA, order_id="O1", byte_count=1,
                origin="carrier_pigeon", message_fingerprint=None),
            "negative size": lambda c: audit.record_artifact(
                c, artifact_sha256=_SHA, order_id="O1", byte_count=-1,
                origin="operator_zip", message_fingerprint=None),
            "bool size": lambda c: audit.record_artifact(
                c, artifact_sha256=_SHA, order_id="O1", byte_count=True,
                origin="operator_zip", message_fingerprint=None),
            "short sha": lambda c: audit.record_artifact(
                c, artifact_sha256="f" * 63, order_id="O1", byte_count=1,
                origin="operator_zip", message_fingerprint=None),
            "artifact fingerprint": lambda c: audit.record_artifact(
                c, artifact_sha256=_SHA, order_id="O1", byte_count=1,
                origin="operator_zip", message_fingerprint="zz"),
            "status": lambda c: audit.record_outcome(
                c, order_id="O1", artifact_sha256=_SHA, run_ts="r",
                status="Bad Status", reason=None),
            "reason": lambda c: audit.record_outcome(
                c, order_id="O1", artifact_sha256=_SHA, run_ts="r",
                status="ok", reason="bad reason!"),
            "empty run_ts": lambda c: audit.record_outcome(
                c, order_id="O1", artifact_sha256=_SHA, run_ts="",
                status="ok", reason=None),
            "read order": lambda c: audit.read_outcomes(
                c, order_id="x y", artifact_sha256=_SHA),
        }
        for name, call in calls.items():
            with self.subTest(name):
                cursor = _InsertSelectCursor()
                with self.assertRaises(ValueError):
                    call(cursor)
                self.assertEqual([], cursor.statements)

    def test_artifact_origins_keep_operator_zip_distinct(self):
        self.assertEqual(("email_download", "operator_zip"), audit.ARTIFACT_ORIGINS)


class LiveAuditRecordTest(_LiveAuditMixin, unittest.TestCase):
    """Every helper, under the real loader grants, in a rolled-back
    transaction after the v2 script text."""

    def test_round_trips_repeats_foreign_key_and_ordering(self):
        from psycopg import errors as pg_errors

        pid = os.getpid()
        order = f"LTR{pid}"
        sha = f"{pid:064x}"[-64:]
        fingerprint = f"{pid:016x}"[-16:]
        target = f"livetest_rec_{pid}"
        _connection, cursor = self._provisioned_transaction()
        cursor.execute("SET ROLE vicmap_loader")

        self.assertTrue(audit.record_order(cursor, order_id=order))
        self.assertFalse(audit.record_order(cursor, order_id=order))

        self.assertTrue(
            audit.record_message(
                cursor,
                message_fingerprint=fingerprint,
                order_id=order,
                classification="data_delivery",
                received_at=_NOW,
            )
        )
        self.assertFalse(
            audit.record_message(
                cursor,
                message_fingerprint=fingerprint,
                order_id=None,
                classification="other",
                received_at=_NOW,
            )
        )
        cursor.execute(
            "SELECT classification, order_id FROM vicmap_audit.messages "
            "WHERE message_fingerprint = %s",
            (fingerprint,),
        )
        self.assertEqual(
            [("data_delivery", order)], cursor.fetchall(), "a repeat never updates"
        )

        cursor.execute("SAVEPOINT no_artifact")
        with self.assertRaises(pg_errors.ForeignKeyViolation):
            audit.record_outcome(
                cursor,
                order_id=order,
                artifact_sha256=sha,
                run_ts="20261105T000000Z",
                status="loaded",
                reason=None,
            )
        cursor.execute("ROLLBACK TO SAVEPOINT no_artifact")

        self.assertTrue(
            audit.record_artifact(
                cursor,
                artifact_sha256=sha,
                order_id=order,
                byte_count=123,
                origin="operator_zip",
                message_fingerprint=fingerprint,
            )
        )
        self.assertFalse(
            audit.record_artifact(
                cursor,
                artifact_sha256=sha,
                order_id=order,
                byte_count=999,
                origin="email_download",
                message_fingerprint=None,
            )
        )
        cursor.execute(
            "SELECT byte_count, origin FROM vicmap_audit.artifacts "
            "WHERE artifact_sha256 = %s",
            (sha,),
        )
        self.assertEqual([(123, "operator_zip")], cursor.fetchall())

        first = audit.record_outcome(
            cursor,
            order_id=order,
            artifact_sha256=sha,
            run_ts="20261105T000000Z",
            status="failed",
            reason="load_failed",
        )
        second = audit.record_outcome(
            cursor,
            order_id=order,
            artifact_sha256=sha,
            run_ts="20261105T010000Z",
            status="loaded",
            reason=None,
        )
        self.assertLess(first, second)
        outcomes = audit.read_outcomes(cursor, order_id=order, artifact_sha256=sha)
        self.assertEqual([first, second], [o.outcome_id for o in outcomes])
        self.assertEqual(["failed", "loaded"], [o.status for o in outcomes])
        self.assertEqual("load_failed", outcomes[0].reason)
        self.assertIsNone(outcomes[1].reason)
        self.assertEqual(timedelta(0), outcomes[0].recorded_at.utcoffset())

        audit.claim_targets(
            cursor,
            order_id=order,
            run_ts="20261105T000000Z",
            manifest_digest="c" * 64,
            publish_schema=f"livetest_recpub_{pid}",
            target_tables=(target,),
        )
        mine = [r for r in audit.read_order_layers(cursor) if r.target_table == target]
        self.assertEqual(1, len(mine))
        self.assertEqual(order, mine[0].order_id)
        self.assertEqual("publish", mine[0].source)
        self.assertEqual("c" * 64, mine[0].manifest_digest)


# ---------------------------------------------------------------------------
# 09-04: the batch ledger (D-170, D-176, D-163).
# ---------------------------------------------------------------------------

_RUN_ID = "20261120T103000123456Z"
_RUN_TS = "20261120T103001Z"


def _run_order(**overrides):
    fields = dict(
        run_id=_RUN_ID,
        order_id="ORD1",
        status="failed",
        reason="pub_target_owned_by_other_order",
        artifact_sha256=_SHA,
        message_fingerprint=_FP,
        run_ts=_RUN_TS,
        review_ack=("abcdef12", "0123456789abcdef"),
        target_table="vmadd_address",
        owner_order_id="OTHER1",
        link_age_seconds=3600,
        download_result="downloaded",
    )
    fields.update(overrides)
    return audit.RunOrderRecord(**fields)


class _NoCommitCursor(_InsertSelectCursor):
    """An ``_InsertSelectCursor`` whose connection would fail the test if
    anything asked it to commit."""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.connection = mock.Mock()
        self.connection.commit.side_effect = AssertionError("a writer committed")


class BatchLedgerWriterTest(unittest.TestCase):
    """No database. Every scalar is validated before any statement; the INSERT
    names only its own table; nothing commits."""

    def test_a_started_and_a_finished_row_insert_once_each(self):
        cursor = _NoCommitCursor()
        audit.record_batch_run(cursor, run_id=_RUN_ID, phase="started")
        audit.record_batch_run(
            cursor,
            run_id=_RUN_ID,
            phase="finished",
            result="completed_with_failures",
            order_count=3,
            published_count=1,
            failed_count=2,
        )
        self.assertEqual(2, len(cursor.statements))
        for text in cursor.statements:
            self.assertTrue(text.startswith('INSERT INTO "vicmap_audit"."batch_runs"'), text)
            self.assertIn("RETURNING run_id", text)
            self.assertNotIn(_RUN_ID, text, "values travel as parameters")
        self.assertEqual((_RUN_ID, "started", None, None, None, None), cursor.params[0])
        self.assertEqual(
            (_RUN_ID, "finished", "completed_with_failures", 3, 1, 2), cursor.params[1]
        )
        cursor.connection.commit.assert_not_called()

    def test_every_invalid_batch_run_scalar_raises_before_any_statement(self):
        finished = dict(
            phase="finished",
            result="completed",
            order_count=0,
            published_count=0,
            failed_count=0,
        )
        cases = {
            "report-dir in seconds form": dict(run_id=_RUN_TS, phase="started"),
            "run_id with suffix": dict(run_id=_RUN_ID + "x", phase="started"),
            "run_id not str": dict(run_id=None, phase="started"),
            "unknown phase": dict(run_id=_RUN_ID, phase="begun"),
            "unknown phase, finished payload": {**finished, "run_id": _RUN_ID, "phase": "done"},
            "capitalised phase, finished payload": {**finished, "run_id": _RUN_ID, "phase": "Finished"},
            "started with result": dict(run_id=_RUN_ID, phase="started", result="completed"),
            "started with a count": dict(run_id=_RUN_ID, phase="started", order_count=0),
            "finished without result": {**finished, "run_id": _RUN_ID, "result": None},
            "finished, open result": {**finished, "run_id": _RUN_ID, "result": "ok"},
            "finished, negative count": {**finished, "run_id": _RUN_ID, "failed_count": -1},
            "finished, missing count": {**finished, "run_id": _RUN_ID, "published_count": None},
            "finished, bool count": {**finished, "run_id": _RUN_ID, "order_count": True},
            "finished, float count": {**finished, "run_id": _RUN_ID, "order_count": 1.0},
        }
        for label, kwargs in cases.items():
            with self.subTest(label):
                cursor = _NoCommitCursor()
                with self.assertRaises(ValueError):
                    audit.record_batch_run(cursor, **kwargs)
                self.assertEqual([], cursor.statements)

    def test_every_closed_batch_result_is_accepted(self):
        for result in ("completed", "completed_with_failures", "run_failed", "interrupted"):
            with self.subTest(result):
                cursor = _NoCommitCursor()
                audit.record_batch_run(
                    cursor,
                    run_id=_RUN_ID,
                    phase="finished",
                    result=result,
                    order_count=0,
                    published_count=0,
                    failed_count=0,
                )
                self.assertEqual(result, cursor.params[0][2])

    def test_a_run_order_row_carries_every_field_as_a_parameter(self):
        cursor = _NoCommitCursor()
        audit.record_run_order(cursor, _run_order())
        self.assertEqual(1, len(cursor.statements))
        text = cursor.statements[0]
        self.assertTrue(text.startswith('INSERT INTO "vicmap_audit"."run_orders"'), text)
        self.assertIn("RETURNING run_id", text)
        for table in ("outcomes", "batch_runs", "artifacts", "order_layers", "orders "):
            self.assertNotIn(f'"{table.strip()}"', text)
        self.assertEqual(
            (
                _RUN_ID,
                "ORD1",
                "failed",
                "pub_target_owned_by_other_order",
                _SHA,
                _FP,
                _RUN_TS,
                "abcdef12,0123456789abcdef",
                "vmadd_address",
                "OTHER1",
                3600,
                "downloaded",
            ),
            cursor.params[0],
        )
        cursor.connection.commit.assert_not_called()

    def test_optional_fields_become_null_and_an_empty_ack_is_null(self):
        cursor = _NoCommitCursor()
        audit.record_run_order(
            cursor,
            _run_order(
                status="waiting_for_zip",
                reason="awaiting_operator_zip",
                artifact_sha256=None,
                message_fingerprint=None,
                run_ts=None,
                review_ack=(),
                target_table=None,
                owner_order_id=None,
                link_age_seconds=None,
                download_result=None,
            ),
        )
        self.assertEqual(
            (_RUN_ID, "ORD1", "waiting_for_zip", "awaiting_operator_zip")
            + (None,) * 8,
            cursor.params[0],
        )

    def test_every_closed_status_and_both_reason_kinds_are_accepted(self):
        for status in sorted(evidence._BATCH_ORDER_STATUSES):
            with self.subTest(status=status):
                audit.record_run_order(_NoCommitCursor(), _run_order(status=status))
        for reason in sorted(evidence._BATCH_PLAN_REASONS) + ["batch_lock_lost", None]:
            with self.subTest(reason=reason):
                audit.record_run_order(_NoCommitCursor(), _run_order(reason=reason))
        cursor = _NoCommitCursor()
        audit.record_run_order(
            cursor, _run_order(download_result="download_expired_or_missing")
        )
        self.assertEqual("download_expired_or_missing", cursor.params[0][11])

    def test_every_invalid_run_order_scalar_raises_before_any_statement(self):
        cases = {
            "bad run_id": dict(run_id="20261120T103000Z"),
            "bad order": dict(order_id="ORD-1"),
            "open status": dict(status="loaded"),
            "open reason": dict(reason="something_else"),
            "63-char sha": dict(artifact_sha256="a" * 63),
            "uppercase sha": dict(artifact_sha256="A" * 64),
            "uppercase fingerprint": dict(message_fingerprint="ABCDEF12"),
            "run_ts in report-directory form": dict(run_ts=_RUN_ID),
            "empty review_ack element": dict(review_ack=("abcdef12", "")),
            "uppercase review_ack element": dict(review_ack=("ABCDEF12",)),
            "review_ack as a list": dict(review_ack=["abcdef12"]),
            "review_ack as a str": dict(review_ack="abcdef12"),
            "bad target": dict(target_table="Vmadd"),
            "bad owner": dict(owner_order_id="x y"),
            "negative link age": dict(link_age_seconds=-1),
            "bool link age": dict(link_age_seconds=False),
            "open download result": dict(download_result="fetched"),
        }
        for label, overrides in cases.items():
            with self.subTest(label):
                cursor = _NoCommitCursor()
                with self.assertRaises(ValueError):
                    audit.record_run_order(cursor, _run_order(**overrides))
                self.assertEqual([], cursor.statements)
        cursor = _NoCommitCursor()
        with self.assertRaises(ValueError):
            audit.record_run_order(cursor, {"run_id": _RUN_ID})
        self.assertEqual([], cursor.statements)

    def test_no_returned_row_fails_closed(self):
        with self.assertRaises(audit.AuditFailure):
            audit.record_batch_run(
                _NoCommitCursor(returning=None), run_id=_RUN_ID, phase="started"
            )
        with self.assertRaises(audit.AuditFailure):
            audit.record_run_order(_NoCommitCursor(returning=None), _run_order())

    def test_read_run_orders_filters_by_parameter_and_splits_the_ack(self):
        recorded = datetime(2026, 11, 20, 21, 30, tzinfo=timezone(timedelta(hours=11)))
        row = (
            _RUN_ID, "ORD1", "failed", None, None, None, None,
            "abcdef12,0123456789abcdef", None, None, None, None, recorded,
        )
        empty_ack = row[:7] + (None,) + row[8:]
        cursor = _NoCommitCursor(rows=[row, empty_ack])
        records = audit.read_run_orders(cursor, order_id="ORD1", run_id=_RUN_ID)
        self.assertEqual(("ORD1", "ORD1", _RUN_ID, _RUN_ID), cursor.params[0])
        text = cursor.statements[0]
        self.assertTrue(text.startswith("SELECT"), text)
        self.assertIn('FROM "vicmap_audit"."run_orders"', text)
        self.assertIn("ORDER BY run_id, order_id", text)
        self.assertEqual(("abcdef12", "0123456789abcdef"), records[0].review_ack)
        self.assertEqual((), records[1].review_ack)
        self.assertEqual(timedelta(0), records[0].recorded_at.utcoffset())
        self.assertEqual(recorded, records[0].recorded_at)

        cursor = _NoCommitCursor(rows=[])
        self.assertEqual((), audit.read_run_orders(cursor))
        self.assertEqual((None, None, None, None), cursor.params[0])
        for bad in (dict(order_id="ORD-1"), dict(run_id=_RUN_TS)):
            with self.subTest(bad):
                cursor = _NoCommitCursor()
                with self.assertRaises(ValueError):
                    audit.read_run_orders(cursor, **bad)
                self.assertEqual([], cursor.statements)


class LiveBatchLedgerTest(_LiveAuditMixin, unittest.TestCase):
    """The tracer's live half: the v2 script text, then a started row, two
    run_orders rows and a finished row written as ``vicmap_loader`` and read
    back equal, all inside one rolled-back superuser transaction. It never
    skips for want of the real tables: the script creates them in the
    transaction."""

    def test_the_loader_writes_a_run_and_reads_it_back(self):
        pid = os.getpid()
        run_id = f"20000101T000000{pid % 1000000:06d}Z"
        order_a = f"LTBA{pid}"
        order_b = f"LTBB{pid}"
        sha = f"{pid:064x}"[-64:]
        fingerprint = f"{pid:016x}"[-16:]
        _connection, cursor = self._provisioned_transaction()
        cursor.execute("SET ROLE vicmap_loader")

        audit.record_batch_run(cursor, run_id=run_id, phase="started")
        self.assertTrue(
            audit.record_artifact(
                cursor,
                artifact_sha256=sha,
                order_id=order_a,
                byte_count=10,
                origin="email_download",
                message_fingerprint=fingerprint,
            )
        )
        published = _run_order(
            run_id=run_id,
            order_id=order_a,
            status="published",
            reason=None,
            artifact_sha256=sha,
            message_fingerprint=fingerprint,
            run_ts="20000101T000000Z",
            review_ack=(fingerprint,),
            target_table=f"livetest_bl_{pid}",
            owner_order_id=None,
            link_age_seconds=42,
            download_result="downloaded",
        )
        waiting = _run_order(
            run_id=run_id,
            order_id=order_b,
            status="waiting_for_zip",
            reason="awaiting_operator_zip",
            artifact_sha256=None,
            message_fingerprint=None,
            run_ts=None,
            review_ack=(),
            target_table=None,
            owner_order_id=None,
            link_age_seconds=None,
            download_result=None,
        )
        audit.record_run_order(cursor, waiting)
        audit.record_run_order(cursor, published)
        audit.record_batch_run(
            cursor,
            run_id=run_id,
            phase="finished",
            result="completed",
            order_count=2,
            published_count=1,
            failed_count=0,
        )

        read = audit.read_run_orders(cursor, run_id=run_id)
        self.assertEqual((order_a, order_b), tuple(r.order_id for r in read))
        for expected, got in zip((published, waiting), read):
            self.assertEqual(timedelta(0), got.recorded_at.utcoffset())
            self.assertEqual(expected, dataclasses.replace(got, recorded_at=None))
        self.assertEqual(
            (read[1],), audit.read_run_orders(cursor, order_id=order_b, run_id=run_id)
        )
        cursor.execute(
            "SELECT phase, result, order_count, published_count, failed_count "
            "FROM vicmap_audit.batch_runs WHERE run_id = %s ORDER BY phase DESC",
            (run_id,),
        )
        self.assertEqual(
            [("started", None, None, None, None), ("finished", "completed", 2, 1, 0)],
            cursor.fetchall(),
        )

        cursor.execute("SAVEPOINT repeat")
        with self.assertRaises(pg_errors.UniqueViolation):
            audit.record_batch_run(cursor, run_id=run_id, phase="started")
        cursor.execute("ROLLBACK TO SAVEPOINT repeat")


# ---------------------------------------------------------------------------
# 07-03: adoption (D-118, D-120, D-121, D-122).
# ---------------------------------------------------------------------------


def _policy(**overrides):
    fields = dict(
        host="127.0.0.1",
        port=5432,
        dbname="vicmap",
        user="vicmap_loader",
        publish_schema="vicmap",
        connect_timeout_seconds=5,
        statement_timeout_seconds=60,
        lock_timeout_seconds=30,
    )
    fields.update(overrides)
    return audit.AuditPolicy(**fields)


class AuditPolicyTest(unittest.TestCase):
    def test_valid_policy_is_accepted_and_frozen(self):
        policy = _policy()
        with self.assertRaises(Exception):
            policy.port = 1

    def test_rejects_every_bad_field(self):
        for overrides in (
            {"host": ""},
            {"host": "not a host;"},
            {"port": 0},
            {"port": 65536},
            {"port": True},
            {"dbname": "Bad;name"},
            {"user": "x y"},
            {"publish_schema": "bad-schema"},
            {"publish_schema": "public"},
            {"connect_timeout_seconds": 0},
            {"statement_timeout_seconds": -1},
            {"lock_timeout_seconds": 0},
            {"lock_timeout_seconds": 61},
            {"connect_timeout_seconds": True},
        ):
            with self.subTest(overrides=overrides):
                with self.assertRaises(ValueError):
                    _policy(**overrides)

    def test_lock_timeout_equal_to_statement_timeout_is_allowed(self):
        _policy(lock_timeout_seconds=60)


class _TableState:
    """One scripted live table in the fake catalog."""

    def __init__(
        self,
        *,
        oid=4242,
        count=3,
        geometry=(("geom", "POINT", 7899),),
        columns=(("gid", "bigint", True), ("geom", "geometry(Point,7899)", False)),
        sequences=("t_gid_seq",),
    ):
        self.oid = oid
        self.count = count
        self.geometry = list(geometry)
        self.columns = list(columns)
        self.sequences = list(sequences)

    def facts(self, name):
        return adoption.TableFacts(
            target_table=name,
            table_oid=self.oid,
            row_count=self.count,
            geometry=tuple(
                adoption.GeometryColumn(column=c, geometry_type=t, srid=s)
                for c, t, s in self.geometry
            ),
            schema_digest=adoption.schema_digest(list(self.columns)),
            sequence_names=tuple(sorted(self.sequences)),
        )


class _FakeDatabase:
    """Scripted catalog plus a record of every statement and transaction
    event. ``raise_on`` maps a statement key to an exception to raise."""

    NOW = datetime(2026, 11, 5, tzinfo=timezone.utc)

    def __init__(self, tables=None, *, candidates=None):
        self.tables = dict(tables or {})
        self.candidates = candidates
        self.validations = []
        self.owner = None  # None: the ownership insert wins
        self.raise_on = {}
        self.statements = []
        self.params = []
        self.events = []

    def by_oid(self, oid):
        for name, state in self.tables.items():
            if state.oid == oid:
                return name, state
        return None, None

    def post_setup(self):
        """Statements after the session SETs."""
        return [s for s in self.statements if not s.startswith("SET ")]

    def writes(self):
        return [s for s in self.statements if s.startswith("INSERT INTO")]


class _FakeCursor:
    def __init__(self, db):
        self.db = db
        self._rows = []

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False

    def _maybe_raise(self, key):
        if key in self.db.raise_on:
            raise self.db.raise_on[key]

    def execute(self, query, params=None):
        db = self.db
        text = query if isinstance(query, str) else query.as_string(None)
        db.statements.append(text)
        db.params.append(params)
        self._rows = []
        if text.startswith("SET "):
            return
        if text.startswith("LOCK TABLE"):
            self._maybe_raise("lock")
            return
        if text.startswith("SELECT c.oid, c.relname"):
            self._maybe_raise("candidates")
            names = db.candidates if db.candidates is not None else sorted(db.tables)
            self._rows = [(db.tables[n].oid, n) for n in names]
        elif text.startswith("SELECT c.oid FROM"):
            self._maybe_raise("oid")
            state = db.tables.get(params[1])
            self._rows = [] if state is None else [(state.oid,)]
        elif text.startswith("SELECT count(*)"):
            self._maybe_raise("count")
            name = text.split('"."')[1].rstrip('"')
            self._rows = [(db.tables[name].count,)]
        elif "geometry_columns" in text:
            self._rows = list(db.tables[params[1]].geometry)
        elif "pg_attribute" in text:
            self._rows = list(db.by_oid(params[0])[1].columns)
        elif text.startswith("SELECT s.relname"):
            self._rows = [(n,) for n in db.by_oid(params[0])[1].sequences]
        elif text.startswith("SELECT run_ts, manifest_digest"):
            self._maybe_raise("validations")
            self._rows = [v for v in db.validations if v[2] in params[0]]
        elif text.startswith("INSERT INTO") and "order_layers" in text:
            self._maybe_raise("layer")
            self._rows = [(params[1],)] if db.owner is None else []
        elif text.startswith("INSERT INTO") and "adoptions" in text:
            self._maybe_raise("adoption")
            self._rows = [(db.NOW,)]
        elif text.startswith("SELECT order_id FROM"):
            self._rows = [] if db.owner is None else [(db.owner,)]
        else:
            raise AssertionError(text)

    def fetchone(self):
        return self._rows[0] if self._rows else None

    def fetchall(self):
        return list(self._rows)


class _FakeConnection:
    def __init__(self, db):
        self.db = db

    def cursor(self):
        return _FakeCursor(self.db)

    def commit(self):
        self.db.events.append("commit")

    def rollback(self):
        self.db.events.append("rollback")

    def close(self):
        self.db.events.append("close")


def _patched_connect(db):
    return mock.patch.object(
        audit.psycopg, "connect", return_value=_FakeConnection(db)
    )


class ListUnownedTablesTest(unittest.TestCase):
    def _two_tables(self):
        return _FakeDatabase(
            {
                "b_table": _TableState(oid=22, count=7, sequences=("b_table_gid_seq",)),
                "a_table": _TableState(oid=11, count=5),
            }
        )

    def test_returns_each_table_with_exact_facts_sorted_by_name(self):
        db = self._two_tables()
        db.validations = [
            ("20260921T060958Z", "a" * 64, "a_table", "pass", 5),
            ("20260924T083137Z", "b" * 64, "a_table", "pass", 5),
            ("20260924T083137Z", "b" * 64, "other", "pass", 1),
        ]
        with _patched_connect(db):
            result = audit.list_unowned_tables(_policy(), "pw")
        self.assertEqual(["a_table", "b_table"], [t.facts.target_table for t in result])
        a, b = result
        self.assertEqual(db.tables["a_table"].facts("a_table"), a.facts)
        self.assertEqual(7, b.facts.row_count)
        self.assertEqual(("b_table_gid_seq",), b.facts.sequence_names)
        self.assertEqual(
            [("20260921T060958Z", 5), ("20260924T083137Z", 5)],
            [(v.run_ts, v.row_count) for v in a.validations],
        )
        self.assertEqual((), b.validations)
        self.assertEqual("close", db.events[-1])

    def test_an_unconstrained_geometry_does_not_abort_the_listing(self):
        # WR-01: PostGIS reports srid 0 for an unconstrained column. One such
        # table must be listed (and flagged), not turn the whole read into a
        # generic db_audit_read_failed that hides every healthy table.
        db = self._two_tables()
        db.tables["b_table"] = _TableState(
            oid=22, count=7, geometry=(("geom", "GEOMETRY", 0),)
        )
        with _patched_connect(db):
            result = audit.list_unowned_tables(_policy(), "pw")
        self.assertEqual(["a_table", "b_table"], [t.facts.target_table for t in result])
        a, b = result
        self.assertFalse(a.facts.has_unconstrained_srid)
        self.assertTrue(b.facts.has_unconstrained_srid)
        self.assertEqual(0, b.facts.srid)

    def test_session_is_read_only_repeatable_read(self):
        db = self._two_tables()
        with _patched_connect(db):
            audit.list_unowned_tables(_policy(), "pw")
        self.assertIn("SET default_transaction_read_only = on", db.statements)
        self.assertIn(
            "SET default_transaction_isolation = 'repeatable read'", db.statements
        )
        self.assertIn("SET statement_timeout = 60000", db.statements)
        self.assertIn("SET lock_timeout = 30000", db.statements)

    def test_catalog_statement_filters_what_the_plan_requires(self):
        db = self._two_tables()
        with _patched_connect(db):
            audit.list_unowned_tables(_policy(publish_schema="vicmap"), "pw")
        index = next(
            i for i, s in enumerate(db.statements) if s.startswith("SELECT c.oid, c.relname")
        )
        text = db.statements[index]
        self.assertEqual(("vicmap",), db.params[index])
        for needle in (
            "c.relkind IN ('r', 'p')",
            "NOT c.relispartition",
            "d.deptype = 'e'",
            "c.relname ~ '^[a-z][a-z0-9_]{0,62}$'",
            'NOT EXISTS (SELECT 1 FROM "vicmap_audit"."order_layers" o '
            "WHERE o.target_table = c.relname)",
        ):
            with self.subTest(needle=needle):
                self.assertIn(needle, text)

    def test_facts_are_exact_and_read_from_the_catalog(self):
        db = self._two_tables()
        with _patched_connect(db):
            audit.list_unowned_tables(_policy(), "pw")
        joined = "\n".join(db.statements)
        self.assertNotIn("reltuples", joined)
        self.assertIn('SELECT count(*) FROM "vicmap"."a_table"', joined)
        for needle in (
            "geometry_columns",
            "a.attnum > 0",
            "NOT a.attisdropped",
            "ORDER BY a.attnum",
            "d.deptype IN ('a', 'i')",
            "s.relkind = 'S'",
            "staging_validation",
            "target_table = ANY(%s)",
        ):
            with self.subTest(needle=needle):
                self.assertIn(needle, joined)

    def test_issues_no_write_or_lock_statement(self):
        db = self._two_tables()
        with _patched_connect(db):
            audit.list_unowned_tables(_policy(), "pw")
        for statement in db.statements:
            with self.subTest(statement=statement[:40]):
                self.assertFalse(
                    statement.lstrip().upper().startswith(
                        ("INSERT", "LOCK", "UPDATE", "DELETE")
                    )
                )

    def test_no_candidates_returns_empty_and_skips_the_validation_read(self):
        db = _FakeDatabase({})
        with _patched_connect(db):
            self.assertEqual((), audit.list_unowned_tables(_policy(), "pw"))
        self.assertFalse(any("staging_validation" in s for s in db.statements))

    def test_connect_failure_is_closed_and_carries_no_driver_text(self):
        with mock.patch.object(
            audit.psycopg, "connect", side_effect=OSError("secret host detail")
        ):
            with self.assertRaises(audit.ConnectionFailed) as caught:
                audit.list_unowned_tables(_policy(), "pw")
        self.assertEqual("db_connection_failed", str(caught.exception))
        self.assertIsNone(caught.exception.__cause__)
        self.assertTrue(caught.exception.__suppress_context__)

    def test_insufficient_privilege_is_privilege_denied(self):
        db = self._two_tables()
        db.raise_on["count"] = pg_errors.InsufficientPrivilege("secret detail")
        with _patched_connect(db):
            with self.assertRaises(audit.PrivilegeDenied) as caught:
                audit.list_unowned_tables(_policy(), "pw")
        self.assertEqual("db_audit_privilege_denied", str(caught.exception))
        self.assertEqual("close", db.events[-1])

    def test_any_other_read_failure_is_read_failed_without_text(self):
        for key in ("candidates", "count", "validations"):
            with self.subTest(key=key):
                db = self._two_tables()
                db.validations = []
                db.raise_on[key] = RuntimeError("password=hunter2")
                with _patched_connect(db):
                    with self.assertRaises(audit.ReadFailed) as caught:
                        audit.list_unowned_tables(_policy(), "pw")
                self.assertEqual("db_audit_read_failed", str(caught.exception))
                self.assertNotIn("hunter2", repr(caught.exception))
                self.assertIsNone(caught.exception.__cause__)
                self.assertEqual("close", db.events[-1])


def _shown(name="t", **state_kwargs):
    state = _TableState(**state_kwargs)
    return state, state.facts(name)


class AdoptTableCompositionTest(unittest.TestCase):
    ORDER = "OK0VUZ"
    SUGGESTED = "SUG123"

    def _adopt(self, db, shown, **overrides):
        kwargs = dict(shown=shown, order_id=self.ORDER, suggested_order_id=self.SUGGESTED)
        kwargs.update(overrides)
        with _patched_connect(db):
            return audit.adopt_table(_policy(), "pw", **kwargs)

    def _transaction_events(self, db):
        events = [e for e in db.events if e != "close"]
        return events[1:]  # the first commit ends the session setup

    def test_lock_is_the_first_statement_after_the_session_setup(self):
        state, shown = _shown()
        db = _FakeDatabase({"t": state})
        self._adopt(db, shown)
        self.assertEqual(
            'LOCK TABLE "vicmap"."t" IN SHARE MODE', db.post_setup()[0]
        )

    def test_matching_facts_insert_ownership_then_the_adoption_and_commit_once(self):
        state, shown = _shown()
        db = _FakeDatabase({"t": state})
        result = self._adopt(db, shown)
        self.assertEqual(
            audit.AdoptionResult(audit.AdoptionOutcome.ADOPTED, "t", None), result
        )
        inserts = [
            (s, p) for s, p in zip(db.statements, db.params) if s.startswith("INSERT INTO")
        ]
        self.assertEqual(2, len(inserts))
        (layer, layer_params), (record, record_params) = inserts
        self.assertIn('"vicmap_audit"."order_layers"', layer)
        self.assertIn("'adoption'", layer)
        self.assertEqual(("t", self.ORDER), layer_params)
        self.assertIn('"vicmap_audit"."adoptions"', record)
        self.assertEqual(
            ("t", self.ORDER, 4242, 3, shown.schema_digest, "POINT", 7899, self.SUGGESTED),
            record_params,
        )
        self.assertEqual(["commit"], self._transaction_events(db))
        self.assertEqual("close", db.events[-1])

    def test_a_null_suggestion_and_a_multi_geometry_table_record_nulls(self):
        state, shown = _shown(
            geometry=(("g1", "POINT", 7899), ("g2", "POLYGON", 7899))
        )
        db = _FakeDatabase({"t": state})
        self._adopt(db, shown, suggested_order_id=None)
        record_params = db.params[
            max(i for i, s in enumerate(db.statements) if s.startswith("INSERT INTO"))
        ]
        self.assertEqual((None, None, None), (record_params[5], record_params[6], record_params[7]))

    def _assert_changed(self, db, shown):
        result = self._adopt(db, shown)
        self.assertEqual(audit.AdoptionOutcome.CHANGED_SINCE_SHOWN, result.outcome)
        self.assertEqual("t", result.target_table)
        self.assertIsNone(result.owner_order_id)
        self.assertEqual([], db.writes())
        self.assertEqual(["rollback"], self._transaction_events(db))

    def test_each_changed_fact_rolls_back_and_writes_nothing(self):
        shown_state, shown = _shown()
        for label, live in (
            ("oid", _TableState(oid=9999)),
            ("count", _TableState(count=4)),
            ("geometry", _TableState(geometry=(("geom", "POINT", 7844),))),
            (
                "digest",
                _TableState(
                    columns=(("gid", "bigint", True), ("geom", "geometry(Point,7899)", True))
                ),
            ),
        ):
            with self.subTest(changed=label):
                self._assert_changed(_FakeDatabase({"t": live}), shown)

    def test_a_table_that_is_gone_is_changed_since_shown(self):
        _state, shown = _shown()
        self._assert_changed(_FakeDatabase({}), shown)

    def test_undefined_table_on_the_lock_is_changed_since_shown(self):
        state, shown = _shown()
        db = _FakeDatabase({"t": state})
        db.raise_on["lock"] = pg_errors.UndefinedTable("secret detail")
        self._assert_changed(db, shown)

    def test_insufficient_privilege_on_the_lock_is_privilege_denied(self):
        state, shown = _shown()
        db = _FakeDatabase({"t": state})
        db.raise_on["lock"] = pg_errors.InsufficientPrivilege("secret detail")
        with _patched_connect(db):
            with self.assertRaises(audit.PrivilegeDenied) as caught:
                audit.adopt_table(
                    _policy(), "pw", shown=shown, order_id=self.ORDER, suggested_order_id=None
                )
        self.assertEqual("db_audit_privilege_denied", str(caught.exception))
        self.assertEqual([], db.writes())
        self.assertNotIn("commit", self._transaction_events(db))
        self.assertEqual("close", db.events[-1])

    def test_lock_not_available_is_read_failed(self):
        state, shown = _shown()
        db = _FakeDatabase({"t": state})
        db.raise_on["lock"] = pg_errors.LockNotAvailable("secret detail")
        with _patched_connect(db):
            with self.assertRaises(audit.ReadFailed) as caught:
                audit.adopt_table(
                    _policy(), "pw", shown=shown, order_id=self.ORDER, suggested_order_id=None
                )
        self.assertEqual("db_audit_read_failed", str(caught.exception))
        self.assertEqual([], db.writes())

    def test_a_read_failure_under_the_lock_is_read_failed(self):
        state, shown = _shown()
        db = _FakeDatabase({"t": state})
        db.raise_on["count"] = RuntimeError("password=hunter2")
        with _patched_connect(db):
            with self.assertRaises(audit.ReadFailed) as caught:
                audit.adopt_table(
                    _policy(), "pw", shown=shown, order_id=self.ORDER, suggested_order_id=None
                )
        self.assertNotIn("hunter2", repr(caught.exception))
        self.assertEqual([], db.writes())

    def test_a_lost_ownership_insert_rolls_back_and_names_the_owner(self):
        state, shown = _shown()
        db = _FakeDatabase({"t": state})
        db.owner = "OTHER9"
        result = self._adopt(db, shown)
        self.assertEqual(
            audit.AdoptionResult(audit.AdoptionOutcome.ALREADY_OWNED, "t", "OTHER9"),
            result,
        )
        self.assertEqual(1, len(db.writes()))
        self.assertEqual(["rollback"], self._transaction_events(db))

    def test_any_other_insert_failure_is_record_failed(self):
        for key, error in (
            ("layer", pg_errors.CheckViolation("secret detail")),
            ("adoption", pg_errors.UniqueViolation("secret detail")),
            ("adoption", RuntimeError("password=hunter2")),
        ):
            with self.subTest(key=key, error=type(error).__name__):
                state, shown = _shown()
                db = _FakeDatabase({"t": state})
                db.raise_on[key] = error
                with _patched_connect(db):
                    with self.assertRaises(audit.RecordFailed) as caught:
                        audit.adopt_table(
                            _policy(),
                            "pw",
                            shown=shown,
                            order_id=self.ORDER,
                            suggested_order_id=None,
                        )
                self.assertEqual("db_audit_record_failed", str(caught.exception))
                self.assertNotIn("hunter2", repr(caught.exception))
                self.assertNotIn("commit", self._transaction_events(db))
                self.assertEqual("close", db.events[-1])

    def test_an_unconstrained_geometry_is_refused_before_connecting(self):
        # WR-01: no SRID to record or re-check, so nothing is ever written.
        state, shown = _shown(geometry=(("geom", "GEOMETRY", 0),))
        with mock.patch.object(audit.psycopg, "connect") as connect:
            with self.assertRaises(audit.GeometryUnconstrained) as caught:
                audit.adopt_table(
                    _policy(), "pw", shown=shown, order_id=self.ORDER, suggested_order_id=None
                )
        connect.assert_not_called()
        self.assertEqual("adopt_geometry_unconstrained", str(caught.exception))

    def test_invalid_identifiers_raise_before_connecting(self):
        state, shown = _shown()
        for overrides in (
            {"order_id": "bad id"},
            {"order_id": ""},
            {"suggested_order_id": "bad id"},
            {"shown": "not facts"},
        ):
            with self.subTest(overrides=overrides):
                with mock.patch.object(audit.psycopg, "connect") as connect:
                    with self.assertRaises(ValueError):
                        kwargs = dict(
                            shown=shown, order_id=self.ORDER, suggested_order_id=None
                        )
                        kwargs.update(overrides)
                        audit.adopt_table(_policy(), "pw", **kwargs)
                connect.assert_not_called()

    def test_connect_failure_is_closed(self):
        _state, shown = _shown()
        with mock.patch.object(audit.psycopg, "connect", side_effect=OSError("secret")):
            with self.assertRaises(audit.ConnectionFailed):
                audit.adopt_table(
                    _policy(), "pw", shown=shown, order_id=self.ORDER, suggested_order_id=None
                )

    def test_no_executed_statement_mentions_the_publication_marker(self):
        state, shown = _shown()
        for db in (_FakeDatabase({"t": state}), _FakeDatabase({})):
            self._adopt(db, shown)
            for statement in db.statements:
                self.assertNotIn("publication", statement.lower())


def _function_defs(tree):
    return [n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)]


def _module_string_constants(tree):
    constants = {}
    for node in tree.body:
        if (
            isinstance(node, ast.Assign)
            and len(node.targets) == 1
            and isinstance(node.targets[0], ast.Name)
            and isinstance(node.value, ast.Constant)
            and isinstance(node.value.value, str)
        ):
            constants[node.targets[0].id] = node.value.value
    return constants


def _function_surface(func, constants):
    """Every string the function holds or reaches through a module-level
    constant it names (docstrings included), and every name it uses."""

    strings, names = [], set()
    for node in ast.walk(func):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            strings.append(node.value)
        elif isinstance(node, ast.Name):
            names.add(node.id)
            if node.id in constants:
                strings.append(constants[node.id])
        elif isinstance(node, ast.Attribute):
            names.add(node.attr)
    return strings, names


_INSERT_INTO = re.compile(r"INSERT\s+INTO", re.IGNORECASE)


def _writers_of(table_constant, helper_name, table_word):
    """(module, function) pairs that hold an INSERT INTO string while
    referencing the table, across every module in the package."""

    found = set()
    for path in sorted((REPO_ROOT / "vicmap_acquire").glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        constants = _module_string_constants(tree)
        for func in _function_defs(tree):
            strings, names = _function_surface(func, constants)
            references = (
                table_constant in names
                or (helper_name is not None and helper_name in names)
                or any(table_word in s.lower() for s in strings)
            )
            if references and any(_INSERT_INTO.search(s) for s in strings):
                found.add((path.name, func.name))
    return found


class AuditWriterProvenanceTest(unittest.TestCase):
    """No database. The package can write an ownership row only from
    ``claim_targets`` and ``adopt_table``, an adoption row only from
    ``adopt_table``, and adoption can never write a publication marker."""

    def test_order_layers_is_inserted_only_by_claim_targets_and_adopt_table(self):
        self.assertEqual(
            {("audit.py", "claim_targets"), ("audit.py", "adopt_table")},
            _writers_of("ORDER_LAYERS_TABLE", "_order_layers_table", "order_layers"),
        )

    def test_adoptions_is_inserted_only_by_adopt_table(self):
        self.assertEqual(
            {("audit.py", "adopt_table")},
            _writers_of("ADOPTIONS_TABLE", None, "adoptions"),
        )

    def test_adoption_reaches_no_publication_table_or_text(self):
        tree = ast.parse(Path(audit.__file__).read_text(encoding="utf-8"))
        constants = _module_string_constants(tree)
        functions = {f.name: f for f in _function_defs(tree)}
        pending, seen = ["adopt_table"], set()
        while pending:
            name = pending.pop()
            if name in seen:
                continue
            seen.add(name)
            strings, names = _function_surface(functions[name], constants)
            for string in strings:
                self.assertNotIn("publication", string.lower(), name)
            for used in names:
                self.assertNotIn("publication", used.lower(), name)
            pending.extend(n for n in names if n in functions and n not in seen)
        # the closure really did walk the helpers adoption leans on
        self.assertLessEqual(
            {"adopt_table", "_read_table_facts", "read_owner", "_connect_for_write"},
            seen,
        )


class AuditVocabularyTest(unittest.TestCase):
    def _subclasses(self, cls):
        for sub in cls.__subclasses__():
            yield sub
            yield from self._subclasses(sub)

    def test_every_audit_failure_code_is_a_registered_reason_code(self):
        registered = {reason.value for reason in evidence.ReasonCode}
        failures = list(self._subclasses(audit.AuditFailure))
        self.assertLessEqual(
            {
                audit.ConnectionFailed,
                audit.ReadFailed,
                audit.PrivilegeDenied,
                audit.RecordFailed,
                audit.OwnershipRefused,
                audit.GeometryUnconstrained,
            },
            set(failures),
        )
        for failure in failures:
            with self.subTest(failure=failure.__name__):
                self.assertIn(failure.code, registered)

    def test_every_ownership_refusal_code_is_registered(self):
        registered = {reason.value for reason in evidence.ReasonCode}
        self.assertEqual(3, len(audit._REFUSAL_CODES))
        for code in audit._REFUSAL_CODES.values():
            self.assertIn(code, registered)

    def test_a_failure_renders_exactly_its_code(self):
        for failure in (
            audit.ConnectionFailed,
            audit.ReadFailed,
            audit.PrivilegeDenied,
            audit.RecordFailed,
            audit.GeometryUnconstrained,
        ):
            self.assertEqual(failure.code, str(failure()))


class _LiveAdoptionMixin(_LiveAuditMixin):
    """A pid-scoped throwaway schema owned by the loader role, the superuser
    that arranges and inspects it, and a cleanup that deletes the adoption and
    ownership rows by target_table before dropping the schema."""

    def _loader_policy(self, schema):
        from psycopg.conninfo import conninfo_to_dict

        info = conninfo_to_dict(os.environ[self._DSN_ENV_VAR])
        if not info.get("host") or not info.get("user") or not info.get("dbname"):
            self.skipTest("the loader DSN does not name host, user and dbname")
        policy = audit.AuditPolicy(
            host=info["host"],
            port=int(info.get("port", 5432)),
            dbname=info["dbname"],
            user=info["user"],
            publish_schema=schema,
            connect_timeout_seconds=5,
            statement_timeout_seconds=120,
            lock_timeout_seconds=10,
        )
        return policy, info.get("password", ""), info["user"]

    def _arrange(self, tables):
        """Create ``livetest_adpub_<pid>`` and return (superuser, policy,
        password, loader_role, schema). ``tables`` are the target names the
        cleanup must clear."""

        from psycopg import sql

        pid = os.getpid()
        schema = f"livetest_adpub_{pid}"
        superuser = self._open_superuser(autocommit=True)
        self._require_provisioned(superuser)
        policy, password, loader = self._loader_policy(schema)

        def cleanup():
            with superuser.cursor() as cursor:
                cursor.execute(
                    "DELETE FROM vicmap_audit.adoptions WHERE target_table = ANY(%s)",
                    (list(tables),),
                )
                cursor.execute(
                    "DELETE FROM vicmap_audit.order_layers WHERE target_table = ANY(%s)",
                    (list(tables),),
                )
                cursor.execute(
                    sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(
                        sql.Identifier(schema)
                    )
                )

        cleanup()
        self.addCleanup(cleanup)
        with superuser.cursor() as cursor:
            cursor.execute(
                sql.SQL("CREATE SCHEMA {} AUTHORIZATION {}").format(
                    sql.Identifier(schema), sql.Identifier(loader)
                )
            )
        return superuser, policy, password, loader, schema

    def _create_point_table(self, superuser, schema, table, loader, *, owner=None):
        from psycopg import sql

        relation = sql.Identifier(schema, table)
        with superuser.cursor() as cursor:
            cursor.execute(
                sql.SQL(
                    "CREATE TABLE {} (gid bigserial PRIMARY KEY, name text NOT NULL, "
                    "geom geometry(Point, 7899))"
                ).format(relation)
            )
            cursor.execute(
                sql.SQL(
                    "INSERT INTO {} (name, geom) SELECT 'p' || g, "
                    "ST_SetSRID(ST_MakePoint(g, g), 7899) FROM generate_series(1, 3) g"
                ).format(relation)
            )
            cursor.execute(
                sql.SQL("CREATE INDEX ON {} USING gist (geom)").format(relation)
            )
            if owner != "superuser":
                cursor.execute(
                    sql.SQL("ALTER TABLE {} OWNER TO {}").format(
                        relation, sql.Identifier(owner or loader)
                    )
                )

    def _rows(self, superuser, query, params=()):
        with superuser.cursor() as cursor:
            cursor.execute(query, params)
            return cursor.fetchall()


class LiveListUnownedTablesTest(_LiveAdoptionMixin, unittest.TestCase):
    def test_lists_a_loader_owned_table_with_exact_live_facts(self):
        pid = os.getpid()
        table = f"livetest_ad_{pid}"
        superuser, policy, password, loader, schema = self._arrange([table])
        self._create_point_table(superuser, schema, table, loader)

        listed = audit.list_unowned_tables(policy, password)

        self.assertEqual([table], [t.facts.target_table for t in listed])
        facts = listed[0].facts
        self.assertEqual(3, facts.row_count)
        self.assertEqual(
            (adoption.GeometryColumn(column="geom", geometry_type="POINT", srid=7899),),
            facts.geometry,
        )
        [(oid,)] = self._rows(
            superuser,
            "SELECT c.oid::bigint FROM pg_class c JOIN pg_namespace n "
            "ON n.oid = c.relnamespace WHERE n.nspname = %s AND c.relname = %s",
            (schema, table),
        )
        self.assertEqual(oid, facts.table_oid)
        columns = self._rows(
            superuser,
            "SELECT a.attname, format_type(a.atttypid, a.atttypmod), a.attnotnull "
            "FROM pg_attribute a WHERE a.attrelid = %s::oid AND a.attnum > 0 "
            "AND NOT a.attisdropped ORDER BY a.attnum",
            (oid,),
        )
        self.assertEqual(adoption.schema_digest(columns), facts.schema_digest)
        self.assertEqual((f"{table}_gid_seq",), facts.sequence_names)
        self.assertEqual((), listed[0].validations)
        # a listing writes nothing
        self.assertEqual(
            [],
            self._rows(
                superuser,
                "SELECT 1 FROM vicmap_audit.order_layers WHERE target_table = %s",
                (table,),
            ),
        )

    def test_a_table_with_an_unconstrained_geometry_is_listed_with_srid_zero(self):
        from psycopg import sql

        pid = os.getpid()
        table = f"livetest_ad_{pid}"
        loose = f"livetest_ad_loose_{pid}"
        superuser, policy, password, loader, schema = self._arrange([table, loose])
        self._create_point_table(superuser, schema, table, loader)
        with superuser.cursor() as cursor:
            cursor.execute(
                sql.SQL("CREATE TABLE {} (gid integer, geom geometry)").format(
                    sql.Identifier(schema, loose)
                )
            )
            cursor.execute(
                sql.SQL("ALTER TABLE {} OWNER TO {}").format(
                    sql.Identifier(schema, loose), sql.Identifier(loader)
                )
            )

        listed = audit.list_unowned_tables(policy, password)

        self.assertEqual([table, loose], [t.facts.target_table for t in listed])
        by_name = {t.facts.target_table: t.facts for t in listed}
        self.assertTrue(by_name[loose].has_unconstrained_srid)
        self.assertEqual(0, by_name[loose].srid)
        self.assertFalse(by_name[table].has_unconstrained_srid)

    def test_an_owned_table_is_not_listed(self):
        pid = os.getpid()
        table = f"livetest_ad_{pid}"
        superuser, policy, password, loader, schema = self._arrange([table])
        self._create_point_table(superuser, schema, table, loader)
        self.assertEqual(1, len(audit.list_unowned_tables(policy, password)))
        with superuser.cursor() as cursor:
            cursor.execute(
                "INSERT INTO vicmap_audit.order_layers (target_table, order_id, source) "
                "VALUES (%s, %s, 'adoption')",
                (table, f"LAD{pid}"),
            )
        self.assertEqual((), audit.list_unowned_tables(policy, password))


class LiveAdoptTableTest(_LiveAdoptionMixin, unittest.TestCase):
    def _listed(self, policy, password, table):
        [item] = [
            t
            for t in audit.list_unowned_tables(policy, password)
            if t.facts.target_table == table
        ]
        return item.facts

    def _assert_nothing_written(self, superuser, table):
        for name in ("order_layers", "adoptions"):
            self.assertEqual(
                [],
                self._rows(
                    superuser,
                    f"SELECT 1 FROM vicmap_audit.{name} WHERE target_table = %s",
                    (table,),
                ),
                name,
            )

    def test_adopts_once_records_the_facts_and_writes_no_publication_row(self):
        pid = os.getpid()
        table = f"livetest_ad_{pid}"
        order = f"LAD{pid}"
        superuser, policy, password, loader, schema = self._arrange([table])
        self._create_point_table(superuser, schema, table, loader)
        shown = self._listed(policy, password, table)

        result = audit.adopt_table(
            policy, password, shown=shown, order_id=order, suggested_order_id=f"LSG{pid}"
        )

        self.assertEqual(
            audit.AdoptionResult(audit.AdoptionOutcome.ADOPTED, table, None), result
        )
        self.assertEqual(
            [(table, order, "adoption")],
            self._rows(
                superuser,
                "SELECT target_table, order_id, source FROM vicmap_audit.order_layers "
                "WHERE target_table = %s",
                (table,),
            ),
        )
        self.assertEqual(
            [
                (
                    table,
                    order,
                    shown.table_oid,
                    3,
                    shown.schema_digest,
                    "POINT",
                    7899,
                    f"LSG{pid}",
                )
            ],
            self._rows(
                superuser,
                "SELECT target_table, order_id, table_oid::bigint, row_count, "
                "schema_digest, geometry_type, srid, suggested_order_id "
                "FROM vicmap_audit.adoptions WHERE target_table = %s",
                (table,),
            ),
        )
        self.assertEqual(
            [],
            self._rows(
                superuser,
                "SELECT 1 FROM vicmap_audit.publication WHERE target_table = %s",
                (table,),
            ),
            "adoption must never write a publication marker",
        )
        self.assertEqual((), audit.list_unowned_tables(policy, password))

        again = audit.adopt_table(
            policy, password, shown=shown, order_id=f"LZZ{pid}", suggested_order_id=None
        )
        self.assertEqual(
            audit.AdoptionResult(audit.AdoptionOutcome.ALREADY_OWNED, table, order),
            again,
        )
        self.assertEqual(
            [(order,)],
            self._rows(
                superuser,
                "SELECT order_id FROM vicmap_audit.order_layers WHERE target_table = %s",
                (table,),
            ),
        )

    def test_a_row_inserted_after_listing_is_changed_since_shown(self):
        pid = os.getpid()
        table = f"livetest_ad_{pid}"
        superuser, policy, password, loader, schema = self._arrange([table])
        self._create_point_table(superuser, schema, table, loader)
        shown = self._listed(policy, password, table)
        with superuser.cursor() as cursor:
            cursor.execute(
                f'INSERT INTO "{schema}"."{table}" (name, geom) '
                "VALUES ('late', ST_SetSRID(ST_MakePoint(9, 9), 7899))"
            )

        result = audit.adopt_table(
            policy, password, shown=shown, order_id=f"LAD{pid}", suggested_order_id=None
        )

        self.assertEqual(audit.AdoptionOutcome.CHANGED_SINCE_SHOWN, result.outcome)
        self._assert_nothing_written(superuser, table)

    def test_a_dropped_table_is_changed_since_shown(self):
        pid = os.getpid()
        table = f"livetest_ad_{pid}"
        superuser, policy, password, loader, schema = self._arrange([table])
        self._create_point_table(superuser, schema, table, loader)
        shown = self._listed(policy, password, table)
        with superuser.cursor() as cursor:
            cursor.execute(f'DROP TABLE "{schema}"."{table}"')

        result = audit.adopt_table(
            policy, password, shown=shown, order_id=f"LAD{pid}", suggested_order_id=None
        )

        self.assertEqual(audit.AdoptionOutcome.CHANGED_SINCE_SHOWN, result.outcome)
        self._assert_nothing_written(superuser, table)

    def test_a_dropped_and_recreated_identical_table_is_changed_since_shown(self):
        pid = os.getpid()
        table = f"livetest_ad_{pid}"
        superuser, policy, password, loader, schema = self._arrange([table])
        self._create_point_table(superuser, schema, table, loader)
        shown = self._listed(policy, password, table)
        with superuser.cursor() as cursor:
            cursor.execute(f'DROP TABLE "{schema}"."{table}"')
        self._create_point_table(superuser, schema, table, loader)
        recreated = self._listed(policy, password, table)
        self.assertEqual(shown.row_count, recreated.row_count)
        self.assertEqual(shown.schema_digest, recreated.schema_digest)
        self.assertNotEqual(shown.table_oid, recreated.table_oid)

        result = audit.adopt_table(
            policy, password, shown=shown, order_id=f"LAD{pid}", suggested_order_id=None
        )

        self.assertEqual(audit.AdoptionOutcome.CHANGED_SINCE_SHOWN, result.outcome)
        self._assert_nothing_written(superuser, table)

    def test_a_table_the_loader_does_not_own_is_privilege_denied(self):
        pid = os.getpid()
        table = f"livetest_adsu_{pid}"
        superuser, policy, password, loader, schema = self._arrange([table])
        self._create_point_table(superuser, schema, table, loader, owner="superuser")
        with superuser.cursor() as cursor:
            cursor.execute(f'GRANT SELECT ON "{schema}"."{table}" TO "{loader}"')
        shown = self._listed(policy, password, table)

        with self.assertRaises(audit.PrivilegeDenied) as caught:
            audit.adopt_table(
                policy, password, shown=shown, order_id=f"LAD{pid}", suggested_order_id=None
            )

        self.assertEqual("db_audit_privilege_denied", str(caught.exception))
        self._assert_nothing_written(superuser, table)



# ---------------------------------------------------------------------------
# 09-04: transaction helpers, the batch lock, ledger readers and the
# read-only ownership preflight (D-171, D-159, D-173, BATCH-04).
# ---------------------------------------------------------------------------


class _StateCursor:
    """Answers ``_STATE_SQL`` per target from a scripted map and records every
    statement; it would answer an INSERT too, so a test can see one."""

    def __init__(self, states):
        self.states = dict(states)
        self.statements: list[str] = []
        self.params: list = []
        self._row = None

    def execute(self, query, params=None):
        text = query if isinstance(query, str) else query.as_string(None)
        self.statements.append(text)
        self.params.append(params)
        self._row = self.states.get(params[1]) if params else None

    def fetchone(self):
        return self._row


class PreflightOwnershipTest(unittest.TestCase):
    """No database. The preflight reads the claim's own snapshot statement,
    refuses exactly the three refusal decisions, and never writes."""

    def _run(self, states, targets=("b_tbl", "a_tbl"), order_id="ORD1"):
        cursor = _StateCursor(states)
        try:
            audit.preflight_ownership(
                cursor,
                order_id=order_id,
                publish_schema="vicmap",
                target_tables=targets,
            )
        finally:
            for text in cursor.statements:
                self.assertNotIn("INSERT", text.upper())
        return cursor

    def test_passing_targets_are_visited_in_sorted_order_with_the_claim_statement(self):
        cursor = self._run(
            {"a_tbl": (None, None, None), "b_tbl": (101, "ORD1", True)}
        )
        expected = audit.sql.SQL(audit._STATE_SQL).format(
            table=audit._order_layers_table()
        ).as_string(None)
        self.assertEqual([expected, expected], cursor.statements)
        self.assertEqual(
            [("vicmap", "a_tbl", "a_tbl"), ("vicmap", "b_tbl", "b_tbl")], cursor.params
        )

    def test_each_decision_gives_its_pass_or_refusal(self):
        cases = (
            ("claim_new", (None, None, None), None),
            ("owned_by_this_order", (5, "ORD1", True), None),
            ("owned, gone live", (None, "ORD1", None), None),
            ("unowned_live", (5, None, True), ("pub_target_unowned", None)),
            ("owned_by_other_order", (5, "OTHER2", True),
             ("pub_target_owned_by_other_order", "OTHER2")),
            ("other owner, not live", (None, "OTHER2", None),
             ("pub_target_owned_by_other_order", "OTHER2")),
            ("live_not_a_table", (5, None, False), ("pub_target_not_a_table", None)),
        )
        for label, state, refusal in cases:
            with self.subTest(label):
                if refusal is None:
                    self._run({"a_tbl": state}, targets=("a_tbl",))
                    continue
                with self.assertRaises(audit.OwnershipRefused) as raised:
                    self._run({"a_tbl": state}, targets=("a_tbl",))
                self.assertEqual(refusal[0], raised.exception.code)
                self.assertEqual("a_tbl", raised.exception.target_table)
                self.assertEqual(refusal[1], raised.exception.owner_order_id)

    def test_the_first_sorted_refusal_stops_the_walk(self):
        cursor = _StateCursor(
            {"a_tbl": (5, "OTHER2", True), "b_tbl": (5, None, True)}
        )
        with self.assertRaises(audit.OwnershipRefused) as raised:
            audit.preflight_ownership(
                cursor,
                order_id="ORD1",
                publish_schema="vicmap",
                target_tables=["b_tbl", "a_tbl"],
            )
        self.assertEqual("a_tbl", raised.exception.target_table)
        self.assertEqual(1, len(cursor.statements))

    def test_no_snapshot_row_fails_closed(self):
        with self.assertRaises(audit.AuditFailure):
            self._run({}, targets=("a_tbl",))

    def test_invalid_input_raises_before_any_statement(self):
        cases = {
            "bad order": dict(order_id="ORD-1"),
            "public schema": dict(publish_schema="public"),
            "bad schema": dict(publish_schema="Vic Map"),
            "empty targets": dict(target_tables=()),
            "str targets": dict(target_tables="a_tbl"),
            "duplicate targets": dict(target_tables=("a_tbl", "a_tbl")),
            "bad target": dict(target_tables=("A_tbl",)),
        }
        for label, overrides in cases.items():
            with self.subTest(label):
                kwargs = dict(
                    order_id="ORD1", publish_schema="vicmap", target_tables=("a_tbl",)
                )
                kwargs.update(overrides)
                cursor = _StateCursor({"a_tbl": (None, None, None)})
                with self.assertRaises(ValueError):
                    audit.preflight_ownership(cursor, **kwargs)
                self.assertEqual([], cursor.statements)

    def test_the_preflight_never_reaches_a_claim_or_insert(self):
        tree = ast.parse(Path(audit.__file__).read_text(encoding="utf-8"))
        function = next(
            f for f in _function_defs(tree) if f.name == "preflight_ownership"
        )
        names = {node.id for node in ast.walk(function) if isinstance(node, ast.Name)}
        self.assertNotIn("_CLAIM_SQL", names)
        self.assertNotIn("claim_targets", names)
        self.assertNotIn("_ADOPT_LAYER_SQL", names)


class _FakeTxConnection:
    def __init__(self, *, commit_error=None):
        self.events: list[str] = []
        self.commit_error = commit_error
        self.cursor_object = mock.Mock(name="cursor")

    @contextlib.contextmanager
    def cursor(self):
        self.events.append("cursor")
        yield self.cursor_object
        self.events.append("cursor_closed")

    def commit(self):
        self.events.append("commit")
        if self.commit_error is not None:
            raise self.commit_error

    def rollback(self):
        self.events.append("rollback")

    def close(self):
        self.events.append("close")


class TransactionHelperTest(unittest.TestCase):
    """No database: ``_connect_for_write`` and ``_connect_for_read`` are
    patched with a fake connection."""

    _HELPERS = (
        ("write_transaction", "_connect_for_write", "RecordFailed"),
        ("read_transaction", "_connect_for_read", "ReadFailed"),
    )

    def _each(self, **connection_kwargs):
        for helper, connect, failure in self._HELPERS:
            connection = _FakeTxConnection(**connection_kwargs)
            with self.subTest(helper), mock.patch.object(
                audit, connect, return_value=connection
            ) as opened:
                yield getattr(audit, helper), connection, getattr(audit, failure), opened

    def test_success_commits_then_closes(self):
        for helper, connection, _failure, opened in self._each():
            with helper(_policy(), "pw") as cursor:
                self.assertIs(connection.cursor_object, cursor)
            opened.assert_called_once()
            self.assertEqual(["cursor", "cursor_closed", "commit", "close"], connection.events)

    def test_a_body_exception_rolls_back_and_propagates_unchanged(self):
        for exc_type in (RuntimeError, ValueError, audit.OwnershipRefused, KeyboardInterrupt):
            for helper, connection, _failure, _opened in self._each():
                if exc_type is audit.OwnershipRefused:
                    raised = audit.OwnershipRefused(
                        decision=audit.OwnershipDecision.UNOWNED_LIVE,
                        target_table="a_tbl",
                        owner_order_id=None,
                    )
                else:
                    raised = exc_type("body")
                with self.assertRaises(exc_type) as caught:
                    with helper(_policy(), "pw"):
                        raise raised
                self.assertIs(raised, caught.exception)
                self.assertNotIn("commit", connection.events)
                self.assertEqual(["rollback", "close"], connection.events[-2:])

    def test_a_driver_error_in_the_body_becomes_the_closed_failure(self):
        for helper, connection, failure, _opened in self._each():
            with self.assertRaises(failure) as caught:
                with helper(_policy(), "pw"):
                    raise pg_errors.UniqueViolation("secret driver text DSN=x")
            self.assertEqual(failure.code, str(caught.exception))
            self.assertIsNone(caught.exception.__cause__)
            self.assertTrue(caught.exception.__suppress_context__)
            self.assertNotIn("commit", connection.events)
            self.assertEqual(["rollback", "close"], connection.events[-2:])

    def test_a_commit_failure_becomes_the_closed_failure_and_closes(self):
        for helper, connection, failure, _opened in self._each(
            commit_error=pg_errors.OperationalError("server closed the connection")
        ):
            with self.assertRaises(failure) as caught:
                with helper(_policy(), "pw"):
                    pass
            self.assertEqual(failure.code, str(caught.exception))
            self.assertEqual("close", connection.events[-1])

    def test_a_connect_failure_propagates_before_any_body(self):
        for helper, connect, _failure in self._HELPERS:
            with self.subTest(helper), mock.patch.object(
                audit, connect, side_effect=audit.ConnectionFailed()
            ):
                entered = []
                with self.assertRaises(audit.ConnectionFailed):
                    with getattr(audit, helper)(_policy(), "pw"):
                        entered.append(True)
                self.assertEqual([], entered)


class _FakeLockConnection:
    def __init__(self, *, lock_result=True, setup_error=None):
        self.lock_result = lock_result
        self.setup_error = setup_error
        self.statements: list[tuple[str, object]] = []
        self.closed = 0
        self.alive = True
        # What the pg_locks probe answers: the lock row, or no row at all.
        self.held_row = (True,)

    def execute(self, query, params=None):
        text = query if isinstance(query, str) else query.as_string(None)
        self.statements.append((text, params))
        if self.setup_error is not None and text.startswith("SET"):
            raise self.setup_error
        if "pg_locks" in text and not self.alive:
            raise pg_errors.AdminShutdown("terminating connection due to administrator command")
        result = mock.Mock()
        if "pg_try_advisory_lock" in text:
            result.fetchone.return_value = (self.lock_result,)
        elif "pg_locks" in text:
            result.fetchone.return_value = self.held_row
        else:
            result.fetchone.return_value = (1,)
        return result

    def close(self):
        self.closed += 1


class BatchLockCompositionTest(unittest.TestCase):
    """No database: ``psycopg.connect`` is patched."""

    def _acquire(self, connection, **kwargs):
        with mock.patch.object(audit.psycopg, "connect", return_value=connection) as connect:
            session = audit.acquire_batch_lock(_policy(), "pw", **kwargs)
        return session, connect

    def test_the_production_key_is_vmap_one_and_in_range(self):
        self.assertEqual((0x564D4150, 1), audit.BATCH_LOCK_KEY)
        self.assertEqual(b"VMAP", audit.BATCH_LOCK_KEY[0].to_bytes(4, "big"))
        self.assertEqual(audit.BATCH_LOCK_KEY, audit._require_lock_key(audit.BATCH_LOCK_KEY))

    def test_an_autocommit_named_session_sets_keepalives_then_tries_the_lock(self):
        connection = _FakeLockConnection()
        session, connect = self._acquire(
            connection, key=(7, -8), application_name="livetest_x"
        )
        kwargs = connect.call_args.kwargs
        self.assertIs(True, kwargs["autocommit"])
        self.assertEqual("livetest_x", kwargs["application_name"])
        self.assertEqual("pw", kwargs["password"])
        self.assertEqual(5, kwargs["connect_timeout"])
        self.assertEqual(("127.0.0.1", 5432, "vicmap", "vicmap_loader"),
                         (kwargs["host"], kwargs["port"], kwargs["dbname"], kwargs["user"]))
        # Review CR-01: client-side liveness on the lock socket, tolerant of
        # the same ~6 minutes of silence the server allows, with a dead peer
        # an error after 5 minutes rather than a ~15-minute stall.
        self.assertEqual(
            {
                "keepalives": 1,
                "keepalives_idle": 60,
                "keepalives_interval": 30,
                "keepalives_count": 10,
                "tcp_user_timeout": 300_000,
            },
            {
                name: kwargs[name]
                for name in (
                    "keepalives",
                    "keepalives_idle",
                    "keepalives_interval",
                    "keepalives_count",
                    "tcp_user_timeout",
                )
            },
        )
        self.assertEqual(
            [
                ("SET tcp_keepalives_idle = 60", None),
                ("SET tcp_keepalives_interval = 30", None),
                ("SET tcp_keepalives_count = 10", None),
                ("SELECT pg_try_advisory_lock(%s::integer, %s::integer)", (7, -8)),
            ],
            connection.statements,
        )
        self.assertEqual((7, -8), session.key)
        self.assertEqual(0, connection.closed)

    def test_the_default_key_and_name_are_the_production_ones(self):
        connection = _FakeLockConnection()
        session, connect = self._acquire(connection)
        self.assertEqual("vicmap_batch", connect.call_args.kwargs["application_name"])
        self.assertEqual(audit.BATCH_LOCK_KEY, connection.statements[-1][1])
        self.assertEqual(audit.BATCH_LOCK_KEY, session.key)

    def test_a_held_lock_closes_the_connection_and_raises_held(self):
        for result in (False, None):
            with self.subTest(result=result):
                connection = _FakeLockConnection(lock_result=result)
                with self.assertRaises(audit.BatchLockHeld) as raised:
                    self._acquire(connection, key=(1, 2))
                self.assertEqual("batch_lock_held", str(raised.exception))
                self.assertEqual(1, connection.closed)

    def test_connect_and_setup_failures_are_connection_failed_without_driver_text(self):
        with mock.patch.object(
            audit.psycopg, "connect",
            side_effect=pg_errors.OperationalError("password authentication failed"),
        ):
            with self.assertRaises(audit.ConnectionFailed) as raised:
                audit.acquire_batch_lock(_policy(), "pw", key=(1, 2))
        self.assertEqual("db_connection_failed", str(raised.exception))
        connection = _FakeLockConnection(setup_error=pg_errors.InsufficientPrivilege("x"))
        with self.assertRaises(audit.ConnectionFailed):
            self._acquire(connection, key=(1, 2))
        self.assertEqual(1, connection.closed)

    def test_invalid_key_name_or_policy_raises_before_connecting(self):
        bad = {
            "list key": dict(key=[1, 2]),
            "one part": dict(key=(1,)),
            "three parts": dict(key=(1, 2, 3)),
            "bool part": dict(key=(True, 2)),
            "float part": dict(key=(1.0, 2)),
            "classid too big": dict(key=(2**31, 1)),
            "objid too small": dict(key=(1, -(2**31) - 1)),
            "name with space": dict(application_name="vicmap batch"),
            "empty name": dict(application_name=""),
            "long name": dict(application_name="a" * 64),
        }
        for label, kwargs in bad.items():
            with self.subTest(label), mock.patch.object(audit.psycopg, "connect") as connect:
                with self.assertRaises(ValueError):
                    audit.acquire_batch_lock(_policy(), "pw", **kwargs)
                connect.assert_not_called()
        for key in ((2**31 - 1, -(2**31)),):
            self.assertEqual(key, audit._require_lock_key(key))
        with mock.patch.object(audit.psycopg, "connect") as connect:
            with self.assertRaises(ValueError):
                audit.acquire_batch_lock(object(), "pw", key=(1, 2))
            connect.assert_not_called()

    def test_server_side_keepalives_tolerate_minutes_of_silence(self):
        # Review CR-01: about 60 s of silence used to end the lock session.
        settings = dict(audit._LOCK_KEEPALIVES)
        tolerated = (
            settings["tcp_keepalives_idle"]
            + settings["tcp_keepalives_interval"] * settings["tcp_keepalives_count"]
        )
        self.assertGreaterEqual(tolerated, 300)
        client = audit._LOCK_CLIENT_KEEPALIVES
        self.assertLessEqual(client["tcp_user_timeout"], tolerated * 1000)
        self.assertGreaterEqual(client["tcp_user_timeout"], 300_000)

    def test_check_alive_reads_this_sessions_own_lock_from_pg_locks(self):
        connection = _FakeLockConnection()
        session, _connect = self._acquire(connection, key=(7, -8))
        session.check_alive()
        text, params = connection.statements[-1]
        self.assertEqual(audit._LOCK_HELD_SQL, text)
        self.assertEqual((7, -8), params)
        for fragment in (
            "locktype = 'advisory'",
            "pid = pg_backend_pid()",
            "objsubid = 2",
            "granted",
        ):
            self.assertIn(fragment, text)

    def test_a_live_session_without_the_lock_is_a_lost_lock(self):
        for row in ((False,), None, (None,)):
            with self.subTest(row=row):
                connection = _FakeLockConnection()
                session, _connect = self._acquire(connection, key=(1, 2))
                connection.held_row = row
                with self.assertRaises(audit.BatchLockLost):
                    session.check_alive()

    def test_check_alive_and_an_idempotent_close(self):
        connection = _FakeLockConnection()
        session, _connect = self._acquire(connection, key=(1, 2))
        session.check_alive()
        self.assertEqual((audit._LOCK_HELD_SQL, (1, 2)), connection.statements[-1])
        connection.alive = False
        with self.assertRaises(audit.BatchLockLost) as raised:
            session.check_alive()
        self.assertEqual("batch_lock_lost", str(raised.exception))
        with session:
            pass
        self.assertEqual(1, connection.closed, "leaving the with block closes it")
        session.close()
        self.assertEqual(1, connection.closed, "close is idempotent")
        connection.alive = True
        with self.assertRaises(audit.BatchLockLost):
            session.check_alive()


class LiveLedgerReadTest(_LiveAuditMixin, unittest.TestCase):
    """The ledger readers as ``vicmap_loader`` over pid-scoped seed rows,
    inside one rolled-back transaction after the v2 script text."""

    def test_the_skip_rule_and_report_readers(self):
        pid = os.getpid()
        order = f"LTLR{pid}"
        other = f"LTLO{pid}"
        silent = f"LTLS{pid}"
        sha_pub, sha_rec, sha_fail, sha_other = (
            f"{pid:060x}{n:04x}"[-64:] for n in (1, 2, 3, 4)
        )
        fingerprint = f"{pid:016x}"[-16:]
        run_1, run_2, run_3 = "20000101T000001Z", "20000101T000002Z", "20000101T000003Z"
        table_a = f"livetest_lr_a_{pid}"
        table_b = f"livetest_lr_b_{pid}"
        table_other = f"livetest_lr_o_{pid}"
        t0 = datetime(2000, 1, 1, 1, 0, tzinfo=timezone.utc)
        _connection, cursor = self._provisioned_transaction()
        cursor.execute("SET ROLE vicmap_loader")

        for sha, owner, origin, fp in (
            (sha_pub, order, "email_download", fingerprint),
            (sha_rec, order, "operator_zip", None),
            (sha_fail, order, "email_download", None),
            (sha_other, other, "email_download", None),
        ):
            audit.record_artifact(
                cursor,
                artifact_sha256=sha,
                order_id=owner,
                byte_count=1,
                origin=origin,
                message_fingerprint=fp,
            )
        for sha, owner, run_ts, status in (
            (sha_pub, order, run_1, "published"),
            (sha_rec, order, run_2, "recognised"),
            (sha_fail, order, run_3, "failed"),
            (sha_other, other, run_2, "published"),
        ):
            audit.record_outcome(
                cursor,
                order_id=owner,
                artifact_sha256=sha,
                run_ts=run_ts,
                status=status,
                reason=None,
            )
        for table, owner in ((table_b, order), (table_a, order), (table_other, other)):
            cursor.execute(
                "INSERT INTO vicmap_audit.order_layers "
                "(target_table, order_id, source, run_ts, manifest_digest) "
                "VALUES (%s, %s, 'publish', %s, %s)",
                (table, owner, run_2, "c" * 64),
            )
        for run_ts, table, minutes in (
            (run_1, table_a, 0),
            (run_2, table_a, 10),
            (run_2, table_b, 20),
            (run_2, table_other, 30),  # same run, a table this order does not own
            (run_3, table_a, 40),  # a later run with no published outcome
        ):
            cursor.execute(
                "INSERT INTO vicmap_audit.publication (run_ts, manifest_digest, "
                "target_table, table_oid, server_version, published_at) "
                "VALUES (%s, %s, %s, 1, 'livetest', %s)",
                (run_ts, "c" * 64, table, t0 + timedelta(minutes=minutes)),
            )

        # A non-UTC session zone, so a reader that forgot to convert is seen.
        cursor.execute("SET TIME ZONE 'Australia/Melbourne'")
        self.assertEqual(
            frozenset({sha_pub, sha_rec}), audit.read_published_shas(cursor, order_id=order)
        )
        self.assertEqual(frozenset(), audit.read_published_shas(cursor, order_id=silent))

        last = audit.read_last_published(cursor, order_id=order)
        self.assertEqual(
            audit.LastPublishedRecord(
                artifact_sha256=sha_rec,
                message_fingerprint=None,
                origin="operator_zip",
                run_ts=run_2,
                status="recognised",
                published_at=t0 + timedelta(minutes=20),
            ),
            last,
        )
        self.assertEqual(timedelta(0), last.published_at.utcoffset())
        self.assertIsNone(audit.read_last_published(cursor, order_id=silent))

        audit.record_outcome(
            cursor,
            order_id=order,
            artifact_sha256=sha_pub,
            run_ts="20000101T000009Z",
            status="published",
            reason=None,
        )
        newest = audit.read_last_published(cursor, order_id=order)
        self.assertEqual((sha_pub, fingerprint, "email_download", "20000101T000009Z"),
                         (newest.artifact_sha256, newest.message_fingerprint,
                          newest.origin, newest.run_ts))
        self.assertIsNone(newest.published_at, "no marker for that run")

        self.assertEqual(order, audit.read_artifact_order(cursor, artifact_sha256=sha_rec))
        self.assertEqual(other, audit.read_artifact_order(cursor, artifact_sha256=sha_other))
        self.assertIsNone(audit.read_artifact_order(cursor, artifact_sha256="0" * 64))
        self.assertEqual((table_a, table_b), audit.read_owned_tables(cursor, order_id=order))
        self.assertEqual((), audit.read_owned_tables(cursor, order_id=silent))


class LiveReadTransactionTest(_LiveAdoptionMixin, unittest.TestCase):
    """``read_transaction`` and ``write_transaction`` against the real server
    as the loader. The write body raises, so it rolls back and writes nothing;
    the read is read-only."""

    def test_read_is_read_only_and_a_failed_write_leaves_nothing(self):
        self._require_live()
        pid = os.getpid()
        policy, password, _loader = self._loader_policy(f"livetest_txpub_{pid}")
        with audit.read_transaction(policy, password) as cursor:
            cursor.execute("SHOW transaction_read_only")
            self.assertEqual("on", cursor.fetchone()[0])
            cursor.execute("SHOW transaction_isolation")
            self.assertEqual("repeatable read", cursor.fetchone()[0])
        with self.assertRaises(audit.ReadFailed):
            with audit.read_transaction(policy, password) as cursor:
                cursor.execute("CREATE TEMP TABLE livetest_ro (x int)")

        class _Abort(Exception):
            pass

        with self.assertRaises(_Abort):
            with audit.write_transaction(policy, password) as cursor:
                cursor.execute("SHOW transaction_read_only")
                self.assertEqual("off", cursor.fetchone()[0])
                cursor.execute("SELECT txid_current()")
                raise _Abort()
        with self.assertRaises(audit.RecordFailed) as raised:
            with audit.write_transaction(policy, password) as cursor:
                cursor.execute("SELECT 1/0")
        self.assertEqual("db_audit_record_failed", str(raised.exception))


class _CompletionScriptCursor:
    """Answers the statements read_completion_audit and read_batch_lock_held
    issue, from scripted per-order and per-table rows, and records each
    rendered statement with its parameters."""

    def __init__(self, *, owned=None, live=None, markers=None, lock_row=(False,)):
        self.owned = owned or {}
        self.live = live or {}
        self.markers = markers or {}
        self.lock_row = lock_row
        self.statements: list[str] = []
        self.params: list = []
        self._rows: list = []

    def execute(self, query, params=None):
        text = query if isinstance(query, str) else query.as_string(None)
        self.statements.append(text)
        self.params.append(params)
        if "pg_locks" in text:
            self._rows = [] if self.lock_row is None else [self.lock_row]
        elif "FROM pg_class" in text:
            oid = self.live.get(params[1])
            self._rows = [] if oid is None else [(oid,)]
        elif "staging_validation" in text:
            row = self.markers.get(params[0])
            self._rows = [] if row is None else [row]
        elif text.startswith("SELECT target_table, source"):
            self._rows = list(self.owned.get(params[0], ()))
        elif "run_orders" in text or "outcomes" in text:
            self._rows = []
        else:
            raise AssertionError(text)

    def fetchone(self):
        return self._rows[0] if self._rows else None

    def fetchall(self):
        return list(self._rows)


class CompletionAuditStatementTest(unittest.TestCase):
    """No database: what read_completion_audit and read_batch_lock_held ask
    for and refuse."""

    def _cursor(self):
        return _CompletionScriptCursor(
            owned={
                "BBB222": (("b_two", "publish"), ("b_one", "adoption")),
                "AAA111": (("a_only", "publish"),),
            },
            live={"a_only": 501, "b_two": 502},
            markers={"a_only": ("20000101T000000Z", 501, 4), "b_two": ("r2", 999, None)},
        )

    def test_it_returns_sorted_orders_and_tables_with_the_marker_facts(self):
        cursor = self._cursor()

        snapshot = audit.read_completion_audit(
            cursor, order_ids=("BBB222", "AAA111", "AAA111"), publish_schema="vicmap"
        )

        self.assertEqual(("AAA111", "BBB222"), tuple(o.order_id for o in snapshot))
        a, b = snapshot
        self.assertEqual(
            (audit.CompletionTableAudit("a_only", "publish", 501, 501,
                                        "20000101T000000Z", 4),),
            a.tables,
        )
        self.assertEqual(("b_one", "b_two"), tuple(t.target_table for t in b.tables))
        no_marker, replaced = b.tables
        self.assertEqual(
            audit.CompletionTableAudit("b_one", "adoption", None, None, None, None),
            no_marker,
        )
        # A marker with no validation row, on a replaced table: both OIDs.
        self.assertEqual(
            audit.CompletionTableAudit("b_two", "publish", 502, 999, "r2", None),
            replaced,
        )
        self.assertIsNone(a.last_run)
        self.assertIsNone(a.last_published)

    def test_it_is_select_only_and_never_counts_rows(self):
        cursor = self._cursor()

        audit.read_completion_audit(
            cursor, order_ids=("AAA111", "BBB222"), publish_schema="vicmap"
        )

        self.assertTrue(cursor.statements)
        for text in cursor.statements:
            lowered = text.lower()
            self.assertNotIn("count(", lowered)
            for verb in ("insert", "update", "delete", "create", "drop", "lock"):
                self.assertNotRegex(lowered, rf"\b{verb}\b", text)
            self.assertTrue(lowered.lstrip().startswith(("select", "with")), text)

    def test_the_marker_read_orders_newest_first_and_joins_on_the_full_key(self):
        cursor = self._cursor()
        audit.read_completion_audit(cursor, order_ids=("AAA111",), publish_schema="vicmap")
        marker = next(t for t in cursor.statements if "staging_validation" in t)
        self.assertIn("ORDER BY p.published_at DESC, p.recorded_at DESC, p.run_ts DESC", marker)
        self.assertIn("LIMIT 1", marker)
        for column in ("run_ts", "manifest_digest", "target_table"):
            self.assertIn(f"v.{column} = p.{column}", marker)

    def test_an_empty_order_list_issues_no_statement(self):
        cursor = self._cursor()
        self.assertEqual(
            (), audit.read_completion_audit(cursor, order_ids=(), publish_schema="vicmap")
        )
        self.assertEqual([], cursor.statements)

    def test_an_order_with_no_ownership_row_has_no_tables(self):
        cursor = self._cursor()
        (only,) = audit.read_completion_audit(
            cursor, order_ids=("CCC333",), publish_schema="vicmap"
        )
        self.assertEqual((), only.tables)

    def test_bad_input_raises_before_any_statement(self):
        cases = (
            (["AAA111"], "vicmap"),
            (None, "vicmap"),
            ("AAA111", "vicmap"),
            (("bad id",), "vicmap"),
            (("AAA111", "A-1"), "vicmap"),
            (("AAA111", ""), "vicmap"),
            (("AAA111",), "Bad-Schema"),
            (("AAA111",), "vicmap; drop"),
            (("AAA111",), ""),
        )
        for order_ids, schema in cases:
            with self.subTest(order_ids=order_ids, schema=schema):
                cursor = self._cursor()
                with self.assertRaises(ValueError):
                    audit.read_completion_audit(
                        cursor, order_ids=order_ids, publish_schema=schema
                    )
                self.assertEqual([], cursor.statements)

    def test_the_lock_probe_is_one_pidless_statement_with_two_integer_binds(self):
        for row, expected in (((True,), True), ((False,), False), (None, False),
                              ((1,), False), ((None,), False)):
            with self.subTest(row=row):
                cursor = _CompletionScriptCursor(lock_row=row)
                self.assertIs(
                    expected,
                    audit.read_batch_lock_held(cursor, key=(0x4C495645, 77)),
                )
                self.assertEqual(1, len(cursor.statements))
                text = cursor.statements[0]
                self.assertIn("pg_locks", text)
                self.assertIn("locktype = 'advisory'", text)
                self.assertNotIn("pg_backend_pid", text)
                self.assertNotIn("pid =", text)
                self.assertNotIn("pg_try_advisory", text)
                self.assertEqual([(0x4C495645, 77)], cursor.params)

    def test_the_probe_defaults_to_the_batch_key_and_validates_keys(self):
        cursor = _CompletionScriptCursor()
        audit.read_batch_lock_held(cursor)
        self.assertEqual([audit.BATCH_LOCK_KEY], cursor.params)
        for key in (
            [1, 2], (1,), (1, 2, 3), (True, 2), (1, 2**31), (-(2**31) - 1, 0),
            (1.0, 2), ("1", 2), None,
        ):
            with self.subTest(key=key):
                cursor = _CompletionScriptCursor()
                with self.assertRaises(ValueError):
                    audit.read_batch_lock_held(cursor, key=key)
                self.assertEqual([], cursor.statements)

    def test_the_visible_probe_text_has_no_pid_filter(self):
        self.assertNotIn("pg_backend_pid", audit._LOCK_VISIBLE_SQL)


if __name__ == "__main__":
    unittest.main()
