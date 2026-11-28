"""Differential test: the completion verdict vs an independent oracle (RPT-04).

CRITICAL PROPERTY OF THIS FILE (state it here so a future refactor does not
casually undo it): the oracle below (every ``_oracle_*`` function) MUST stay
independent of ``vicmap_acquire.completion``. It re-derives the Phase 10
decisions from the CONTEXT text alone, with its OWN code and its OWN literal
string tables:

* D-182: only an order whose scan status is exactly ``downloadable`` or
  ``expired`` is decided; the status is judged by ``type(x) is OrderStatus``
  and its ``.value`` string.
* D-183: an order is complete only when it has at least one published table
  and every table it owns, in target-table order, has a publication marker,
  exists in ``vicmap``, and passes the reader proof. A newer ready delivery
  that is not loaded yet is a note and never changes a complete verdict. An
  order with no published delivery is incomplete, and the reason comes from
  its newest ``run_orders`` row (collision refusal, waiting for a zip, failed,
  held for review, skipped for disk space), or "never processed".
* D-184: the proof is a real reader login that can select, whose write is
  denied (exactly ``True``), and whose row estimate is not a mismatch. An
  unavailable estimate (``reltuples`` -1 or ``None``, or an unknown loaded
  count) is not a failure.
* D-186: the row-estimate tolerance is 5 percent relative to the loaded count.
  The oracle uses exact ``Fraction`` arithmetic, not the code's integer form.
* D-187: a live table whose OID differs from its newest marker's OID is not
  complete.
* D-189: zero verdicts is not complete and exits 1.
* Review WR-01: a scan that counted allowlisted mail it could not classify
  (an unrecognised subject) cannot vouch it saw every order, so the run exits 1
  whatever the verdicts say, even when every order is complete.
* D-190: the operator actions (``rerun_batch``, ``check_reader_access``,
  ``revoke_reader_write``, ``investigate_published_tables``) and the
  reason-to-action table. Review WR-02: a reader whose write is not denied
  names ``revoke_reader_write``, never the routine ``check_reader_access``.

If this file ever imports ``ROW_ESTIMATE_TOLERANCE_PERCENT``, the output enums,
``in_scope_orders``, ``run_completion_check`` or any underscore helper from
``completion`` -- even for deduplication -- it proves nothing anymore. It
imports only the functions under test and the input record types. Do not make
that refactor. ``ImportIndependenceTest`` enforces it via ``ast`` inspection of
this module's own source, and outputs are judged by ``.value`` strings.

Disagreement accounting, with the code as the subject:

* leak: the code says complete (or exit 0) where the oracle does not. This is
  the dangerous direction (PROHIB-43: a false "complete") and must be zero.
* strand: the code says incomplete (or exit 1) where the oracle says complete.
  The fail-closed direction, bounded by ``STRAND_BASELINE``.
* other: both say the same completion, but the reason, action, notes, table
  reasons, collision fields or any other compared field differ. Also zero.

Every ``_run_*`` helper takes the callable under test as a parameter, so a
scratch script can run weakened mutants through the very same cases (D-148).
"""

from __future__ import annotations

import ast
import dataclasses
import itertools
import random
import unittest
from fractions import Fraction
from pathlib import Path

from vicmap_acquire.completion import (
    LastDelivery,
    OrderLedger,
    ReaderLogin,
    ReaderOutcome,
    RunSummary,
    TableLedger,
    TableReadProof,
    completion_exit_code,
    decide_order,
    estimate_state,
)
from vicmap_acquire.inventory import OrderStatus

SEED = 20261127
CASE_COUNT = 5000
STRAND_BASELINE = 0


# ---------------------------------------------------------------------------
# Independent oracle. Never calls into vicmap_acquire.completion.
# ---------------------------------------------------------------------------

_IN_SCOPE_STATUS_VALUES = ("downloadable", "expired")
_TOLERANCE_PERCENT = 5
_COLLISION_REFUSALS = (
    "pub_target_owned_by_other_order",
    "pub_target_unowned",
    "pub_target_not_a_table",
)
_HOLD_NEWER_UNAUTHENTICATED = "needs_review_newer_unauthenticated"

# D-183 / D-190: a run row's status -> (reason, action) for an order with no
# published delivery. ``failed`` and ``held_for_review`` depend on the row's
# reason and are handled in ``_oracle_no_delivery``.
_NO_DELIVERY_BY_STATUS = {
    "not_processed": ("never_processed", "rerun_batch"),
    "waiting_for_zip": ("waiting_for_zip", "supply_zip"),
    "skipped_disk_space": ("skipped_disk_space", "rerun_batch"),
    "published": ("ledger_published_tables_missing", "investigate_published_tables"),
    "recognised": ("ledger_published_tables_missing", "investigate_published_tables"),
    "skipped_published": ("ledger_published_tables_missing", "investigate_published_tables"),
}

# D-184 / D-190: the first failing check of a published-path table -> action.
_PUBLISHED_ACTION = {
    "no_publication_marker": "investigate_published_tables",
    "table_missing": "investigate_published_tables",
    "table_replaced_since_publication": "investigate_published_tables",
    "row_estimate_mismatch": "investigate_published_tables",
    "reader_login_failed": "check_reader_access",
    "select_denied": "check_reader_access",
    "reader_query_failed": "check_reader_access",
    # Review WR-02: a writable reader gets its own, more urgent action.
    "write_not_denied": "revoke_reader_write",
}

# D-184: a failure the reader proof reports -> the reason it gives.
_PROOF_FAILURE_REASON = {
    "select_denied": "select_denied",
    "table_missing": "table_missing",
    "query_failed": "reader_query_failed",
}


def _oracle_in_scope(status) -> bool:
    """D-182: judged by exact type and value, never by string equality."""

    return type(status) is OrderStatus and status.value in _IN_SCOPE_STATUS_VALUES


def _oracle_estimate(reltuples, loaded) -> str:
    """D-184, D-186: ``matched``, ``mismatch`` or ``unavailable``.

    An unavailable estimate (never analysed, missing, or no loaded count to
    compare against) is not a failure. Otherwise the estimate matches when it
    is within 5 percent of the loaded count, measured exactly.
    """

    if reltuples is None or loaded is None:
        return "unavailable"
    if reltuples < 0:
        return "unavailable"
    allowed_difference = Fraction(_TOLERANCE_PERCENT, 100) * loaded
    if abs(reltuples - loaded) <= allowed_difference:
        return "matched"
    return "mismatch"


def _oracle_has_marker(table) -> bool:
    """D-183: a marker is a recorded publication with the OID it published."""

    return table.marker_run_ts is not None and table.marker_oid is not None


def _oracle_table_reason(table, proof, login):
    """The first failing check of one published-path table, or ``None``.

    D-183 / D-184 / D-187: marker, then the live table, then the live OID
    against the marker's OID, then the reader (login, proof, select, write
    denied exactly True, estimate).
    """

    if not _oracle_has_marker(table):
        return "no_publication_marker"
    if table.live_oid is None:
        return "table_missing"
    if table.live_oid != table.marker_oid:
        return "table_replaced_since_publication"
    if login == "failed":
        return "reader_login_failed"
    if proof is None:
        return "reader_query_failed"
    if proof.failure is not None:
        return _PROOF_FAILURE_REASON.get(proof.failure, "reader_query_failed")
    if proof.select_ok is not True:
        return "reader_query_failed"
    if proof.write_denied is not True:
        return "write_not_denied"
    if _oracle_estimate(proof.reltuples, table.loaded_row_count) == "mismatch":
        return "row_estimate_mismatch"
    return None


def _oracle_no_delivery(last_run):
    """D-183: ``(reason, action, collision_table, collision_owner)``."""

    if last_run is None:
        return ("never_processed", "rerun_batch", None, None)
    if last_run.status == "failed":
        if last_run.reason in _COLLISION_REFUSALS:
            return (
                "blocked_by_collision",
                "resolve_target_table_collision",
                last_run.target_table,
                last_run.owner_order_id,
            )
        return ("failed", "rerun_batch", None, None)
    if last_run.status == "held_for_review":
        if last_run.reason == _HOLD_NEWER_UNAUTHENTICATED:
            return ("held_for_review", "review_newer_unauthenticated_message", None, None)
        return ("held_for_review", "review_ready_message_anomaly", None, None)
    reason, action = _NO_DELIVERY_BY_STATUS[last_run.status]
    return (reason, action, None, None)


def _oracle_decide(ledger, scan_status, selected_fingerprint, reader):
    """The expected verdict as a plain tuple (see ``_verdict_tuple``).

    ``reader`` is ``None`` or a ``ReaderOutcome`` whose login is ``ok`` or
    ``failed`` (a login that was never run is covered by its own test).
    """

    assert _oracle_in_scope(scan_status), "only in-scope orders are decided"
    tables = sorted(ledger.tables, key=lambda table: table.target_table)

    if not any(_oracle_has_marker(table) for table in tables):
        reason, action, collision_table, collision_owner = _oracle_no_delivery(
            ledger.last_run
        )
        return (
            "incomplete",
            reason,
            action,
            (),
            tuple((table.target_table, "no_publication_marker") for table in tables),
            0,
            collision_table,
            collision_owner,
            scan_status.value,
            "not_run",
        )

    login = "not_run" if reader is None else reader.login.value
    proofs = {} if reader is None else {p.target_table: p for p in reader.proofs}
    table_reasons = [
        (table.target_table, _oracle_table_reason(table, proofs.get(table.target_table), login))
        for table in tables
    ]
    failures = [reason for _, reason in table_reasons if reason is not None]

    notes = set()
    published = ledger.last_published
    if selected_fingerprint is None or published is None or published.message_fingerprint is None:
        notes.add("delivery_comparison_unavailable")
    elif selected_fingerprint != published.message_fingerprint:
        notes.add("newer_delivery_not_loaded")
    for table in tables:
        proof = proofs.get(table.target_table)
        if proof is None or _oracle_estimate(proof.reltuples, table.loaded_row_count) == "unavailable":
            notes.add("estimate_unavailable")

    if failures:
        completion, reason = "incomplete", failures[0]
        action = _PUBLISHED_ACTION[reason]
    else:
        completion, reason, action = "complete", "complete", None
    return (
        completion,
        reason,
        action,
        tuple(sorted(notes)),
        tuple(table_reasons),
        len(tables) - len(failures),
        None,
        None,
        scan_status.value,
        login,
    )


def _oracle_exit(completions, unrecognised: int = 0) -> int:
    """D-185, D-189, review WR-01: 0 only for at least one order, every one
    complete and no allowlisted mail the scan could not classify."""

    completions = tuple(completions)
    if len(completions) == 0 or unrecognised > 0:
        return 1
    return 0 if all(value == "complete" for value in completions) else 1


# ---------------------------------------------------------------------------
# Comparison. The callable is a parameter so scratch mutants run through
# identical cases.
# ---------------------------------------------------------------------------


def _verdict_tuple(verdict):
    """The code's verdict as the oracle's plain tuple, judged by ``.value``."""

    return (
        verdict.completion.value,
        verdict.reason.value,
        None if verdict.action is None else verdict.action.value,
        tuple(note.value for note in verdict.notes),
        tuple(
            (table.target_table, None if table.reason is None else table.reason.value)
            for table in verdict.tables
        ),
        verdict.readable_count,
        verdict.collision_target_table,
        verdict.collision_owner_order_id,
        verdict.scan_status,
        verdict.reader_login.value,
    )


def _classify(case, expected, actual, leaks, strands, others):
    if actual == expected:
        return
    if actual[0] == "complete" and expected[0] != "complete":
        leaks.append((case, expected, actual))
    elif actual[0] != "complete" and expected[0] == "complete":
        strands.append((case, expected, actual))
    else:
        others.append((case, expected, actual))


def _run_decide_cases(cases, decide_fn):
    """Return ``(leaks, strands, others, families)`` for ``decide_fn``.

    Each case is ``(ledger, scan_status, selected_fingerprint, reader)``.
    ``families`` counts the oracle's reason per case.
    """

    leaks, strands, others = [], [], []
    families: dict[str, int] = {}
    for case in cases:
        ledger, scan_status, selected_fingerprint, reader = case
        expected = _oracle_decide(ledger, scan_status, selected_fingerprint, reader)
        families[expected[1]] = families.get(expected[1], 0) + 1
        actual = _verdict_tuple(
            decide_fn(
                ledger,
                scan_status=scan_status,
                selected_fingerprint=selected_fingerprint,
                reader=reader,
            )
        )
        _classify(case, expected, actual, leaks, strands, others)
    return leaks, strands, others, families


def _run_estimate_cases(cases, estimate_fn):
    """Return ``(leaks, strands, others)`` for ``estimate_fn``.

    Each case is ``(reltuples, loaded)``. ``mismatch`` fails an order and the
    other two states do not, so a code ``matched`` or ``unavailable`` where
    the oracle says ``mismatch`` is a leak and the reverse is a strand.
    """

    leaks, strands, others = [], [], []
    for case in cases:
        reltuples, loaded = case
        expected = _oracle_estimate(reltuples, loaded)
        actual = estimate_fn(reltuples, loaded).value
        if actual == expected:
            continue
        if expected == "mismatch":
            leaks.append((case, expected, actual))
        elif actual == "mismatch":
            strands.append((case, expected, actual))
        else:
            others.append((case, expected, actual))
    return leaks, strands, others


# ---------------------------------------------------------------------------
# Input builders. Only the code's record constructors and OrderStatus.
# ---------------------------------------------------------------------------

OID_MARKER = 16384
OID_OTHER = 16999
LOADED = 100
FP_A = "0123456789abcdef"
FP_B = "fedcba9876543210"
RUN_TS = "20261101T000000000000Z"


def _table(
    name,
    *,
    marker=True,
    live="same",
    loaded=LOADED,
    source="publication",
):
    live_oid = {"same": OID_MARKER, "other": OID_OTHER, "none": None}[live]
    return TableLedger(
        target_table=name,
        source=source,
        live_oid=live_oid,
        marker_oid=OID_MARKER if marker else None,
        marker_run_ts=RUN_TS if marker else None,
        loaded_row_count=loaded,
    )


def _proof(name, *, kind="ok", write_denied=True, reltuples=LOADED, spatial=True):
    if kind == "ok":
        return TableReadProof(name, True, None, spatial, 5 if spatial else None, write_denied, reltuples)
    return TableReadProof(name, False, kind, spatial, None, write_denied, reltuples)


def _run(status, reason=None, target=None, owner=None):
    return RunSummary("run-0001", status, reason, target, owner)


def _delivery(fingerprint):
    return LastDelivery(RUN_TS, "email", fingerprint)


def _ledger(tables, *, order_id="ORD001", last_run=None, fingerprint=FP_A, delivery=True):
    return OrderLedger(
        order_id=order_id,
        tables=tuple(tables),
        last_run=last_run,
        last_published=_delivery(fingerprint) if delivery else None,
    )


def _reader(proofs, login=ReaderLogin.OK):
    return ReaderOutcome(login, tuple(proofs))


# D-184 / D-186 estimate cases as (reltuples, loaded), loaded fixed at 100.
_ESTIMATE_CASES = (
    (100, 100),
    (105, 100),
    (106, 100),
    (95, 100),
    (94, 100),
    (-1, 100),
    (None, 100),
    (100, None),
)
_LIVE_STATES = ("same", "other", "none")
_PROOF_KINDS = ("ok", "select_denied", "table_missing", "query_failed", "absent")
_WRITE_STATES = (True, False, None)
# (selected fingerprint, last published delivery's fingerprint)
_DELIVERY_VARIANTS = ((FP_A, FP_A), (FP_A, FP_B), (None, FP_A), (FP_A, None))
_LAST_RUNS = (None, _run("failed", "download_failed"))
STRUCTURED_PUBLISHED_COUNT = (
    len(_LIVE_STATES)
    * len(_PROOF_KINDS)
    * len(_WRITE_STATES)
    * len(_ESTIMATE_CASES)
    * len(_DELIVERY_VARIANTS)
    * len(_LAST_RUNS)
    + len(_LIVE_STATES) * len(_DELIVERY_VARIANTS) * len(_LAST_RUNS)  # login failed
    + len(_LIVE_STATES) * len(_DELIVERY_VARIANTS) * 3  # no marker
)


def _structured_published_cases():
    """Every one-table order on the published path (D-183, D-184, D-187)."""

    name = "vmtest_one"
    cases = []
    for (selected, last_fp), last_run in itertools.product(_DELIVERY_VARIANTS, _LAST_RUNS):
        # Reader login ok: every proof, write, estimate and live-table state.
        for live, kind, write, (reltuples, loaded) in itertools.product(
            _LIVE_STATES, _PROOF_KINDS, _WRITE_STATES, _ESTIMATE_CASES
        ):
            ledger = _ledger(
                [_table(name, live=live, loaded=loaded)],
                last_run=last_run,
                fingerprint=last_fp,
            )
            proofs = (
                ()
                if kind == "absent"
                else (_proof(name, kind=kind, write_denied=write, reltuples=reltuples),)
            )
            cases.append((ledger, OrderStatus.DOWNLOADABLE, selected, _reader(proofs)))
        # Reader login failed: no proof can exist.
        for live in _LIVE_STATES:
            ledger = _ledger(
                [_table(name, live=live)], last_run=last_run, fingerprint=last_fp
            )
            cases.append(
                (ledger, OrderStatus.EXPIRED, selected, _reader((), ReaderLogin.FAILED))
            )
    # No marker on the only table: no published delivery, so the order is
    # decided from its run row, never from the reader.
    for (selected, last_fp), live in itertools.product(_DELIVERY_VARIANTS, _LIVE_STATES):
        for last_run in (None, _run("published"), _run("failed", "download_failed")):
            ledger = _ledger(
                [_table(name, marker=False, live=live)], last_run=last_run, fingerprint=last_fp
            )
            cases.append(
                (ledger, OrderStatus.DOWNLOADABLE, selected, _reader((), ReaderLogin.NOT_RUN))
            )
    return cases


# D-186 boundary cases for estimate_state: reltuples around every loaded value.
_ESTIMATE_LOADED = (None, 0, 1, 7, 100, 4234793)


def _estimate_boundary_cases():
    cases = set()
    for loaded in _ESTIMATE_LOADED:
        base = 0 if loaded is None else loaded
        tolerance = base * _TOLERANCE_PERCENT // 100
        offsets = {-6, -5, 0, 5, 6, -tolerance, tolerance, -(tolerance + 1), tolerance + 1}
        for reltuples in {None, -1, 0, *(base + offset for offset in offsets)}:
            cases.add((reltuples, loaded))
    return sorted(cases, key=lambda case: (case[1] is None, case[1] or 0, case[0] is None, case[0] or 0))


class _DisagreementAssertions:
    def _assert_agreement(self, leaks, strands, others):
        self.assertEqual([], leaks[:3], f"{len(leaks)} leak(s)")
        self.assertEqual([], others[:3], f"{len(others)} other disagreement(s)")
        self.assertLessEqual(len(strands), STRAND_BASELINE, strands[:3])


class DecisionOracleTest(_DisagreementAssertions, unittest.TestCase):
    """decide_order vs the oracle (D-183, D-184, D-187)."""

    def test_one_table_published_path_enumeration_agrees(self):
        cases = _structured_published_cases()
        self.assertEqual(STRUCTURED_PUBLISHED_COUNT, len(cases))

        leaks, strands, others, families = _run_decide_cases(cases, decide_order)

        self._assert_agreement(leaks, strands, others)
        # The enumeration reaches every one-table reason; it is not vacuous.
        self.assertEqual(
            {
                "complete",
                "table_missing",
                "table_replaced_since_publication",
                "reader_login_failed",
                "select_denied",
                "reader_query_failed",
                "write_not_denied",
                "row_estimate_mismatch",
                "never_processed",
                "failed",
                "ledger_published_tables_missing",
            },
            set(families),
            families,
        )
        # Six of the eight estimate states pass, on four delivery variants and
        # two last-run variants.
        self.assertEqual(6 * 4 * 2, families["complete"])


class EstimateOracleTest(_DisagreementAssertions, unittest.TestCase):
    """estimate_state vs the oracle over every boundary (D-184, D-186)."""

    def test_boundaries_agree(self):
        cases = _estimate_boundary_cases()
        states = {_oracle_estimate(*case) for case in cases}
        self.assertEqual({"matched", "mismatch", "unavailable"}, states)

        leaks, strands, others = _run_estimate_cases(cases, estimate_state)

        self._assert_agreement(leaks, strands, others)


# ---------------------------------------------------------------------------
# Orders with no published delivery (D-183, D-190).
# ---------------------------------------------------------------------------

_COLLISION_TABLE = "vmtest_target"
_NO_DELIVERY_RUNS = (
    None,
    _run("not_processed"),
    _run("waiting_for_zip", "awaiting_operator_zip"),
    _run("failed"),
    _run("failed", "download_failed"),
    *(
        _run("failed", refusal, _COLLISION_TABLE, owner)
        for refusal in _COLLISION_REFUSALS
        for owner in ("OWN001", None)
    ),
    *(_run("failed", refusal) for refusal in _COLLISION_REFUSALS),
    _run("held_for_review", "needs_review_anomaly"),
    _run("held_for_review", "needs_review_fallback"),
    _run("held_for_review", "needs_review_newer_unauthenticated"),
    _run("held_for_review"),
    _run("skipped_disk_space", "insufficient_disk_space"),
    _run("published"),
    _run("recognised", "published_by_earlier_run"),
    _run("skipped_published", "already_published"),
    # A collision reason only means a collision on a failed row.
    _run("waiting_for_zip", "pub_target_unowned", _COLLISION_TABLE, "OWN001"),
    _run("held_for_review", "pub_target_unowned", _COLLISION_TABLE, "OWN001"),
    _run("skipped_disk_space", "pub_target_not_a_table", _COLLISION_TABLE, "OWN001"),
    _run("published", "pub_target_owned_by_other_order", _COLLISION_TABLE, "OWN001"),
)


def _half_marked(name, *, ts_only):
    table = _table(name)
    if ts_only:
        return dataclasses.replace(table, marker_oid=None)
    return dataclasses.replace(table, marker_run_ts=None)


def _no_marker_table_sets():
    return (
        (),
        (_table("vmtest_a", marker=False),),
        (_table("vmtest_a", marker=False, live="none"), _table("vmtest_b", marker=False)),
        (_half_marked("vmtest_a", ts_only=True),),
        (_half_marked("vmtest_a", ts_only=False), _table("vmtest_b", marker=False)),
    )


def _structured_no_delivery_cases():
    cases = []
    for run, tables, delivery, status, reader in itertools.product(
        _NO_DELIVERY_RUNS,
        _no_marker_table_sets(),
        (True, False),
        (OrderStatus.DOWNLOADABLE, OrderStatus.EXPIRED),
        (None, _reader((), ReaderLogin.NOT_RUN)),
    ):
        cases.append(
            (_ledger(tables, last_run=run, delivery=delivery), status, FP_B, reader)
        )
    return cases


class NoDeliveryOracleTest(_DisagreementAssertions, unittest.TestCase):
    """Orders with no published delivery, across every run row (D-183, D-190)."""

    def test_every_run_status_and_reason_agrees(self):
        cases = _structured_no_delivery_cases()
        self.assertEqual(
            len(_NO_DELIVERY_RUNS) * 5 * 2 * 2 * 2,
            len(cases),
        )

        leaks, strands, others, families = _run_decide_cases(cases, decide_order)

        self._assert_agreement(leaks, strands, others)
        self.assertEqual(
            {
                "never_processed",
                "waiting_for_zip",
                "blocked_by_collision",
                "failed",
                "held_for_review",
                "skipped_disk_space",
                "ledger_published_tables_missing",
            },
            set(families),
            families,
        )
        self.assertNotIn("complete", families)

    def test_collision_carries_its_table_and_owner(self):
        cases = [
            case
            for case in _structured_no_delivery_cases()
            if _oracle_decide(*case)[1] == "blocked_by_collision"
        ]
        self.assertTrue(cases)
        carried = {(_oracle_decide(*case)[6], _oracle_decide(*case)[7]) for case in cases}
        self.assertEqual({(_COLLISION_TABLE, "OWN001"), (_COLLISION_TABLE, None), (None, None)}, carried)
        for ledger, status, fingerprint, reader in cases:
            verdict = decide_order(
                ledger, scan_status=status, selected_fingerprint=fingerprint, reader=reader
            )
            self.assertEqual(ledger.last_run.target_table, verdict.collision_target_table)
            self.assertEqual(ledger.last_run.owner_order_id, verdict.collision_owner_order_id)


# ---------------------------------------------------------------------------
# Two- and three-table orders (D-183: every owned table, first failing table).
# ---------------------------------------------------------------------------

_TABLE_STATES = (
    "good",
    "no_marker",
    "missing",
    "replaced",
    "select_denied",
    "write_open",
    "write_unknown",
    "estimate_mismatch",
    "no_proof",
    "estimate_unavailable",
)
_MULTI_NAMES = ("vmtest_a", "vmtest_b", "vmtest_c")


def _build_table(name, state):
    """One owned table in a named state, with the proof a reader would return."""

    if state == "good":
        return _table(name), _proof(name)
    if state == "no_marker":
        return _table(name, marker=False), None
    if state == "missing":
        return _table(name, live="none"), None
    if state == "replaced":
        return _table(name, live="other"), _proof(name)
    if state == "select_denied":
        return _table(name), _proof(name, kind="select_denied")
    if state == "write_open":
        return _table(name), _proof(name, write_denied=False)
    if state == "write_unknown":
        return _table(name), _proof(name, write_denied=None)
    if state == "estimate_mismatch":
        return _table(name), _proof(name, reltuples=2 * LOADED)
    if state == "no_proof":
        return _table(name), None
    if state == "estimate_unavailable":
        return _table(name), _proof(name, reltuples=-1)
    raise AssertionError(state)


def _multi_case(states, names, login, selected, order_of, rng):
    built = [_build_table(name, state) for name, state in zip(names, states)]
    tables = [table for table, _ in built]
    proofs = [] if login is ReaderLogin.FAILED else [p for _, p in built if p is not None]
    if order_of == "reversed":
        tables.reverse()
        proofs.reverse()
    elif order_of == "shuffled":
        rng.shuffle(tables)
        rng.shuffle(proofs)
    last_run = None if selected == FP_A else _run("failed", "download_failed")
    ledger = _ledger(tables, last_run=last_run, fingerprint=FP_A)
    return (ledger, OrderStatus.DOWNLOADABLE, selected, _reader(proofs, login))


def _structured_multi_table_cases():
    rng = random.Random(SEED)
    cases = []
    for size in (2, 3):
        slots = _MULTI_NAMES[:size]
        permutations = list(itertools.permutations(slots))
        if size == 2:
            variants = [
                (names, login, selected)
                for names in permutations
                for login in (ReaderLogin.OK, ReaderLogin.FAILED)
                for selected in (FP_A, FP_B)
            ]
        else:
            variants = (
                [(names, ReaderLogin.OK, FP_A) for names in permutations]
                + [(permutations[0], ReaderLogin.FAILED, FP_A)]
                + [(permutations[0], ReaderLogin.OK, FP_B)]
            )
        for states in itertools.product(_TABLE_STATES, repeat=size):
            for names, login, selected in variants:
                for order_of in ("sorted", "reversed", "shuffled"):
                    cases.append(_multi_case(states, names, login, selected, order_of, rng))
    return cases


MULTI_TABLE_COUNT = (
    len(_TABLE_STATES) ** 2 * 2 * 2 * 2 * 3 + len(_TABLE_STATES) ** 3 * (6 + 1 + 1) * 3
)


class MultiTableOracleTest(_DisagreementAssertions, unittest.TestCase):
    """Orders owning two or three tables, in every ledger listing order."""

    def test_two_and_three_table_orders_agree(self):
        cases = _structured_multi_table_cases()
        self.assertEqual(MULTI_TABLE_COUNT, len(cases))

        leaks, strands, others, families = _run_decide_cases(cases, decide_order)

        self._assert_agreement(leaks, strands, others)
        self.assertEqual(
            {
                "complete",
                "never_processed",
                "failed",
                "no_publication_marker",
                "table_missing",
                "table_replaced_since_publication",
                "reader_login_failed",
                "select_denied",
                "reader_query_failed",
                "write_not_denied",
                "row_estimate_mismatch",
            },
            set(families),
            families,
        )

    def test_the_first_failing_table_in_target_table_order_names_the_reason(self):
        # vmtest_b fails first by name; vmtest_a is fine; vmtest_c fails too.
        tables = {
            "vmtest_a": "good",
            "vmtest_b": "select_denied",
            "vmtest_c": "write_open",
        }
        for order_of in ("sorted", "reversed", "shuffled"):
            ledger, status, selected, reader = _multi_case(
                tuple(tables.values()),
                tuple(tables),
                ReaderLogin.OK,
                FP_A,
                order_of,
                random.Random(7),
            )
            verdict = decide_order(
                ledger, scan_status=status, selected_fingerprint=selected, reader=reader
            )
            self.assertEqual("select_denied", verdict.reason.value, order_of)
            self.assertEqual(
                ("vmtest_a", "vmtest_b", "vmtest_c"),
                tuple(table.target_table for table in verdict.tables),
            )
            self.assertEqual(1, verdict.readable_count)


# ---------------------------------------------------------------------------
# Exit code (D-185, D-189).
# ---------------------------------------------------------------------------


def _exit_pool():
    name = "vmtest_one"
    complete_a = (_ledger([_table(name)]), OrderStatus.DOWNLOADABLE, FP_A, _reader([_proof(name)]))
    complete_b = (
        _ledger([_table(name)]),
        OrderStatus.EXPIRED,
        FP_B,
        _reader([_proof(name, reltuples=-1)]),
    )
    denied = (
        _ledger([_table(name)]),
        OrderStatus.DOWNLOADABLE,
        FP_A,
        _reader([_proof(name, kind="select_denied")]),
    )
    never = (_ledger([]), OrderStatus.DOWNLOADABLE, FP_A, None)
    login_failed = (
        _ledger([_table(name)]),
        OrderStatus.EXPIRED,
        FP_A,
        _reader((), ReaderLogin.FAILED),
    )
    collision = (
        _ledger(
            [_table(name, marker=False)],
            last_run=_run("failed", "pub_target_unowned", name, "OWN001"),
        ),
        OrderStatus.DOWNLOADABLE,
        FP_A,
        _reader((), ReaderLogin.NOT_RUN),
    )
    return (complete_a, complete_b, denied, never, login_failed, collision)


def _exit_cases():
    pool = _exit_pool()
    cases = []
    for length in range(5):
        cases.extend(itertools.product(pool, repeat=length))
    return cases


_UNRECOGNISED_COUNTS = (0, 1, 7)


def _run_exit_cases(cases, decide_fn, exit_fn):
    """Return ``(leaks, strands, others)`` for ``exit_fn`` over verdict tuples.

    Each case is a tuple of zero or more decide cases, paired with each of
    ``_UNRECOGNISED_COUNTS``. The code's exit code is judged against
    ``_oracle_exit`` over the oracle's completion values and the same count: an
    exit 0 where the oracle says 1 is a leak, the reverse a strand.
    """

    leaks, strands, others = [], [], []
    for case in cases:
        verdicts = tuple(
            decide_fn(
                ledger,
                scan_status=status,
                selected_fingerprint=selected,
                reader=reader,
            )
            for ledger, status, selected, reader in case
        )
        completions = tuple(_oracle_decide(*decide_case)[0] for decide_case in case)
        for unrecognised in _UNRECOGNISED_COUNTS:
            expected = _oracle_exit(completions, unrecognised)
            actual = exit_fn(verdicts, unrecognised_subject=unrecognised)
            if actual == expected:
                continue
            if actual == 0 and expected == 1:
                leaks.append((case, unrecognised, expected, actual))
            elif actual == 1 and expected == 0:
                strands.append((case, unrecognised, expected, actual))
            else:
                others.append((case, unrecognised, expected, actual))
    return leaks, strands, others


class ExitCodeOracleTest(_DisagreementAssertions, unittest.TestCase):
    """completion_exit_code over every tuple of zero to four verdicts."""

    def test_every_verdict_tuple_agrees(self):
        cases = _exit_cases()
        self.assertEqual(sum(6**length for length in range(5)), len(cases))
        expected = {
            _oracle_exit(_oracle_decide(*decide_case)[0] for decide_case in case)
            for case in cases
        }
        self.assertEqual({0, 1}, expected)
        # The WR-01 rule must bite: some all-complete tuple exits 1 only
        # because the scan counted unrecognised mail.
        self.assertTrue(
            any(
                _oracle_exit(completions) == 0 and _oracle_exit(completions, 1) == 1
                for completions in (
                    tuple(_oracle_decide(*decide_case)[0] for decide_case in case)
                    for case in cases
                )
            )
        )

        leaks, strands, others = _run_exit_cases(cases, decide_order, completion_exit_code)

        self._assert_agreement(leaks, strands, others)


# ---------------------------------------------------------------------------
# Seeded fuzz.
# ---------------------------------------------------------------------------

_FUZZ_NAMES = ("vm_zeta", "vm_alpha", "vm_mid", "vm_beta", "vm_omega", "vm_gamma")
_FUZZ_RUNS = (None, *_NO_DELIVERY_RUNS[1:])


def _fuzz_reltuples(rng, loaded, noisy):
    base = rng.choice((0, 1, 7, LOADED, 4234793)) if loaded is None else loaded
    tolerance = base * _TOLERANCE_PERCENT // 100
    roll = rng.random()
    if not noisy:
        if roll < 0.5:
            return base
        if roll < 0.8:
            return base + rng.choice((-tolerance, tolerance))
        return rng.choice((-1, None))
    if roll < 0.35:
        return base
    if roll < 0.5:
        return base + rng.choice((-tolerance, tolerance))
    if roll < 0.62:
        return base + rng.choice((-(tolerance + 1), tolerance + 1))
    if roll < 0.74:
        return rng.randrange(0, base * 2 + 10)
    if roll < 0.84:
        return -1
    if roll < 0.92:
        return None
    return rng.randrange(-5, 0)


def _fuzz_published_order(rng, names, noisy):
    rate = 0.12 if noisy else 0.0
    tables, proofs = [], []
    login = ReaderLogin.FAILED if noisy and rng.random() < 0.1 else ReaderLogin.OK
    for name in names:
        marker_roll = rng.random()
        marker = "full"
        if marker_roll < rate / 2:
            marker = "none"
        elif marker_roll < rate * 0.75:
            marker = rng.choice(("ts_only", "oid_only"))
        live_roll = rng.random()
        live = "same"
        if live_roll < rate / 2:
            live = "other"
        elif live_roll < rate:
            live = "none"
        loaded = rng.choice((LOADED, LOADED, LOADED, None) if not noisy else (LOADED, 0, 1, 7, 4234793, None))
        table = _table(name, marker=marker != "none", live=live, loaded=loaded)
        if marker == "ts_only":
            table = dataclasses.replace(table, marker_oid=None)
        elif marker == "oid_only":
            table = dataclasses.replace(table, marker_run_ts=None)
        tables.append(table)

        proof_roll = rng.random()
        if proof_roll < rate / 2:
            continue
        reltuples = _fuzz_reltuples(rng, loaded, noisy)
        write_denied = True
        write_roll = rng.random()
        if write_roll < rate / 2:
            write_denied = False
        elif write_roll < rate * 0.75:
            write_denied = None
        if proof_roll < rate:
            proofs.append(
                _proof(
                    name,
                    kind=rng.choice(("select_denied", "table_missing", "query_failed")),
                    write_denied=write_denied,
                    reltuples=reltuples,
                )
            )
        elif proof_roll < rate * 1.2:
            # A read that did not succeed and was not classified.
            proofs.append(
                TableReadProof(name, False, None, True, None, write_denied, reltuples)
            )
        else:
            proofs.append(_proof(name, write_denied=write_denied, reltuples=reltuples))
    if login is ReaderLogin.FAILED:
        proofs = []
    if not any(_oracle_has_marker(table) for table in tables):
        tables[0] = _table(tables[0].target_table, live="same", loaded=tables[0].loaded_row_count)
    return tables, _reader(proofs, login)


def _fuzz_case(rng):
    status = rng.choice((OrderStatus.DOWNLOADABLE, OrderStatus.EXPIRED))
    selected = rng.choice((None, FP_A, FP_A, FP_B))
    last_fp = rng.choice((None, FP_A, FP_A, FP_B))
    delivery = rng.random() < 0.9
    run = rng.choice(_FUZZ_RUNS)
    names = rng.sample(_FUZZ_NAMES, rng.randint(1, 4))
    if rng.random() < 0.15:
        tables = [
            rng.choice(
                (
                    _table(name, marker=False, live=rng.choice(_LIVE_STATES)),
                    _half_marked(name, ts_only=rng.random() < 0.5),
                )
            )
            for name in names[: rng.randint(0, len(names))]
        ]
        reader = rng.choice((None, _reader((), ReaderLogin.NOT_RUN)))
    else:
        tables, reader = _fuzz_published_order(rng, names, rng.random() < 0.5)
    ledger = _ledger(tables, last_run=run, fingerprint=last_fp, delivery=delivery)
    return (ledger, status, selected, reader)


def _fuzz_cases(seed, count):
    rng = random.Random(seed)
    return [_fuzz_case(rng) for _ in range(count)]


class FuzzOracleTest(_DisagreementAssertions, unittest.TestCase):
    """Seeded random orders: leak 0 and strand at most the baseline."""

    def test_seeded_fuzz_agrees(self):
        cases = _fuzz_cases(SEED, CASE_COUNT)
        self.assertEqual(CASE_COUNT, len(cases))

        leaks, strands, others, families = _run_decide_cases(cases, decide_order)

        self._assert_agreement(leaks, strands, others)
        # Measured floors: every reason is drawn often, and the verdict the
        # operator cares about most is neither rare nor the only one.
        self.assertEqual(FUZZ_REASONS, set(families), families)
        self.assertGreaterEqual(families["complete"], 400, families)
        self.assertGreaterEqual(min(families.values()), 20, families)

    def test_the_same_seed_gives_the_same_cases(self):
        self.assertEqual(_fuzz_cases(SEED, 200), _fuzz_cases(SEED, 200))
        self.assertNotEqual(_fuzz_cases(SEED, 200), _fuzz_cases(SEED + 1, 200))


FUZZ_REASONS = {
    "complete",
    "never_processed",
    "waiting_for_zip",
    "blocked_by_collision",
    "failed",
    "held_for_review",
    "skipped_disk_space",
    "ledger_published_tables_missing",
    "no_publication_marker",
    "table_missing",
    "table_replaced_since_publication",
    "reader_login_failed",
    "select_denied",
    "reader_query_failed",
    "write_not_denied",
    "row_estimate_mismatch",
}


def _all_decide_cases():
    return (
        _structured_published_cases()
        + _structured_no_delivery_cases()
        + _structured_multi_table_cases()
        + _fuzz_cases(SEED, CASE_COUNT)
    )


def _disagreement_counts(decide_fn, estimate_fn, exit_fn):
    """Total disagreements per area, for a scratch script running mutants."""

    decide = _run_decide_cases(_all_decide_cases(), decide_fn)[:3]
    estimate = _run_estimate_cases(_estimate_boundary_cases(), estimate_fn)
    exits = _run_exit_cases(_exit_cases(), decide_fn, exit_fn)
    return {
        "decide": sum(len(part) for part in decide),
        "estimate": sum(len(part) for part in estimate),
        "exit": sum(len(part) for part in exits),
    }


# ---------------------------------------------------------------------------
# Anchors: the oracle itself, checked against the CONTEXT text's own words,
# for both the code and the oracle.
# ---------------------------------------------------------------------------

ONE = "vmtest_one"


def _both(
    tables,
    proofs,
    *,
    login=ReaderLogin.OK,
    selected=FP_A,
    last_run=None,
    fingerprint=FP_A,
    delivery=True,
    status=OrderStatus.DOWNLOADABLE,
):
    """The code's verdict tuple and the oracle's, for one order."""

    ledger = _ledger(
        tables, last_run=last_run, fingerprint=fingerprint, delivery=delivery
    )
    reader = _reader(proofs, login)
    code = _verdict_tuple(
        decide_order(ledger, scan_status=status, selected_fingerprint=selected, reader=reader)
    )
    return code, _oracle_decide(ledger, status, selected, reader)


class DecisionOracleAnchorTest(unittest.TestCase):
    def assertBoth(self, expected_prefix, tables, proofs, **kwargs):
        code, oracle = _both(tables, proofs, **kwargs)
        self.assertEqual(oracle, code)
        self.assertEqual(expected_prefix, oracle[: len(expected_prefix)])
        return oracle

    # Adjacency (D-186): exactly 5 percent is matched, one row over is not.

    def test_d186_the_tolerance_edges_for_loaded_100(self):
        for reltuples, expected in (
            (105, "matched"),
            (95, "matched"),
            (100, "matched"),
            (106, "mismatch"),
            (94, "mismatch"),
        ):
            self.assertEqual(expected, _oracle_estimate(reltuples, 100), reltuples)
            self.assertEqual(expected, estimate_state(reltuples, 100).value, reltuples)

    def test_d186_an_order_at_105_is_complete_and_at_106_is_not(self):
        for reltuples, completion, reason, action in (
            (105, "complete", "complete", None),
            (95, "complete", "complete", None),
            (106, "incomplete", "row_estimate_mismatch", "investigate_published_tables"),
            (94, "incomplete", "row_estimate_mismatch", "investigate_published_tables"),
        ):
            oracle = self.assertBoth(
                (completion, reason, action),
                [_table(ONE)],
                [_proof(ONE, reltuples=reltuples)],
            )
            self.assertEqual((completion, reason, action), oracle[:3], reltuples)

    # Empty (D-183, D-184, D-189).

    def test_an_order_owning_no_table_is_never_complete(self):
        for run in _NO_DELIVERY_RUNS:
            for reader in ((), (_proof(ONE),)):
                code, oracle = _both([], reader, last_run=run)
                self.assertEqual(oracle, code)
                self.assertEqual("incomplete", oracle[0], run)
                self.assertEqual(0, oracle[5])

    def test_d184_an_unavailable_estimate_is_not_a_failure(self):
        for reltuples, loaded in ((-1, 100), (None, 100), (100, None)):
            self.assertEqual("unavailable", _oracle_estimate(reltuples, loaded))
            self.assertEqual("unavailable", estimate_state(reltuples, loaded).value)
            oracle = self.assertBoth(
                ("complete", "complete", None, ("estimate_unavailable",)),
                [_table(ONE, loaded=loaded)],
                [_proof(ONE, reltuples=reltuples)],
            )
            self.assertEqual(("complete", "complete", None), oracle[:3])
            self.assertEqual(("estimate_unavailable",), oracle[3])

    def test_d189_an_empty_verdict_tuple_exits_1(self):
        self.assertEqual(1, _oracle_exit(()))
        self.assertEqual(1, completion_exit_code((), unrecognised_subject=0))
        self.assertEqual(0, _oracle_exit(("complete",)))
        self.assertEqual(1, _oracle_exit(("complete", "incomplete")))
        self.assertEqual(1, _oracle_exit(("incomplete",)))

    def test_wr01_unrecognised_subject_mail_exits_1_even_when_all_complete(self):
        self.assertEqual(1, _oracle_exit(("complete",), 1))
        self.assertEqual(1, _oracle_exit(("complete", "complete"), 7))
        self.assertEqual(0, _oracle_exit(("complete",), 0))
        self.assertEqual(1, _oracle_exit((), 3))

    # Ordering.

    def test_a_ledger_listing_tables_out_of_order_gives_the_sorted_verdict(self):
        states = (("vmtest_a", "write_open"), ("vmtest_b", "no_proof"), ("vmtest_c", "good"))
        built = [_build_table(name, state) for name, state in states]
        tables = [table for table, _ in built]
        proofs = [proof for _, proof in built if proof is not None]
        sorted_code, sorted_oracle = _both(tables, proofs)
        reversed_code, reversed_oracle = _both(tables[::-1], proofs[::-1])
        self.assertEqual(sorted_code, reversed_code)
        self.assertEqual(sorted_oracle, reversed_oracle)
        self.assertEqual(sorted_oracle, sorted_code)
        self.assertEqual("write_not_denied", sorted_oracle[1])
        self.assertEqual(
            (("vmtest_a", "write_not_denied"), ("vmtest_b", "reader_query_failed"), ("vmtest_c", None)),
            sorted_oracle[4],
        )

    def test_notes_are_returned_sorted(self):
        for selected, last_fp, reltuples, expected in (
            (None, FP_A, -1, ("delivery_comparison_unavailable", "estimate_unavailable")),
            (FP_B, FP_A, -1, ("estimate_unavailable", "newer_delivery_not_loaded")),
            (FP_B, FP_A, 100, ("newer_delivery_not_loaded",)),
            (FP_A, FP_A, 100, ()),
            (FP_A, None, 100, ("delivery_comparison_unavailable",)),
        ):
            code, oracle = _both(
                [_table(ONE)],
                [_proof(ONE, reltuples=reltuples)],
                selected=selected,
                fingerprint=last_fp,
            )
            self.assertEqual(oracle, code)
            self.assertEqual(expected, oracle[3])
            self.assertEqual("complete", oracle[0])

    # The CONTEXT text, one sentence per test.

    def test_d183_a_newer_delivery_not_yet_loaded_leaves_the_order_complete(self):
        oracle = self.assertBoth(
            ("complete", "complete", None, ("newer_delivery_not_loaded",)),
            [_table(ONE)],
            [_proof(ONE)],
            selected=FP_B,
            last_run=_run("waiting_for_zip", "awaiting_operator_zip"),
        )
        self.assertEqual(("complete", "complete", None), oracle[:3])

    def test_d183_a_table_without_a_marker_is_never_complete(self):
        # Even with a perfect reader proof for it, and a "published" ledger row.
        oracle = self.assertBoth(
            ("incomplete", "ledger_published_tables_missing", "investigate_published_tables"),
            [_table(ONE, marker=False)],
            [_proof(ONE)],
            last_run=_run("published"),
        )
        self.assertEqual("incomplete", oracle[0])
        oracle = self.assertBoth(
            ("incomplete", "no_publication_marker", "investigate_published_tables"),
            [_table("vmtest_a"), _table("vmtest_b", marker=False)],
            [_proof("vmtest_a"), _proof("vmtest_b")],
        )
        self.assertEqual("incomplete", oracle[0])

    def test_d187_a_live_table_with_another_oid_is_not_complete(self):
        self.assertBoth(
            ("incomplete", "table_replaced_since_publication", "investigate_published_tables"),
            [_table(ONE, live="other")],
            [_proof(ONE)],
        )

    def test_d183_a_missing_table_is_not_complete(self):
        self.assertBoth(
            ("incomplete", "table_missing", "investigate_published_tables"),
            [_table(ONE, live="none")],
            [],
        )

    def test_d184_a_reader_login_failure_is_not_complete(self):
        self.assertBoth(
            ("incomplete", "reader_login_failed", "check_reader_access"),
            [_table(ONE)],
            [],
            login=ReaderLogin.FAILED,
        )

    def test_d184_a_write_that_is_not_denied_is_not_complete(self):
        for write_denied in (False, None):
            self.assertBoth(
                ("incomplete", "write_not_denied", "revoke_reader_write"),
                [_table(ONE)],
                [_proof(ONE, write_denied=write_denied)],
            )

    def test_d184_a_denied_select_is_published_but_not_readable(self):
        for kind, reason, action in (
            ("select_denied", "select_denied", "check_reader_access"),
            ("query_failed", "reader_query_failed", "check_reader_access"),
            ("table_missing", "table_missing", "investigate_published_tables"),
        ):
            self.assertBoth(
                ("incomplete", reason, action),
                [_table(ONE)],
                [_proof(ONE, kind=kind)],
            )

    def test_d183_the_last_run_never_overrides_a_readable_published_order(self):
        for run in _NO_DELIVERY_RUNS:
            code, oracle = _both([_table(ONE)], [_proof(ONE)], last_run=run)
            self.assertEqual(oracle, code)
            self.assertEqual("complete", oracle[0], run)

    def test_d183_the_collision_reason_carries_the_table_and_owner(self):
        oracle = self.assertBoth(
            ("incomplete", "blocked_by_collision", "resolve_target_table_collision"),
            [],
            [],
            last_run=_run("failed", "pub_target_owned_by_other_order", "vmtest_x", "OWN009"),
        )
        self.assertEqual(("vmtest_x", "OWN009"), (oracle[6], oracle[7]))

    def test_d182_only_downloadable_and_expired_orders_are_decided(self):
        ledger = _ledger([_table(ONE)])
        reader = _reader([_proof(ONE)])
        for status, in_scope in (
            (OrderStatus.DOWNLOADABLE, True),
            (OrderStatus.EXPIRED, True),
            (OrderStatus.NO_READY_NOTIFICATION, False),
            (OrderStatus.ORDER_ISSUE, False),
            ("downloadable", False),
            ("expired", False),
            (None, False),
        ):
            self.assertEqual(in_scope, _oracle_in_scope(status), status)
            if in_scope:
                decide_order(ledger, scan_status=status, selected_fingerprint=FP_A, reader=reader)
                continue
            with self.assertRaises(ValueError, msg=repr(status)):
                decide_order(ledger, scan_status=status, selected_fingerprint=FP_A, reader=reader)


class ReaderNotRunTest(unittest.TestCase):
    """A reader login that never happened proves nothing (D-183, PROHIB-43).

    The text says complete needs a reader proof from a real login. A proof
    record handed over without a successful login is not that, so the order is
    never complete; the reason is a reader failure and the action is to check
    reader access.
    """

    def _decide(self, reader):
        return decide_order(
            _ledger([_table(ONE)]),
            scan_status=OrderStatus.DOWNLOADABLE,
            selected_fingerprint=FP_A,
            reader=reader,
        )

    def test_no_reader_outcome_is_never_complete(self):
        verdict = self._decide(None)
        self.assertEqual("incomplete", verdict.completion.value)
        self.assertEqual("check_reader_access", verdict.action.value)
        self.assertEqual(0, verdict.readable_count)

    def test_proofs_without_a_successful_login_are_never_complete(self):
        for login in (ReaderLogin.NOT_RUN, ReaderLogin.FAILED):
            verdict = self._decide(_reader([_proof(ONE)], login))
            self.assertEqual("incomplete", verdict.completion.value, login)
            self.assertEqual("check_reader_access", verdict.action.value, login)
            self.assertEqual(0, verdict.readable_count, login)


# ---------------------------------------------------------------------------
# Independence of this file from the code under test.
# ---------------------------------------------------------------------------

_ALLOWED_COMPLETION_IMPORTS = frozenset(
    {
        # The functions under test.
        "decide_order",
        "estimate_state",
        "completion_exit_code",
        # The input record types.
        "TableLedger",
        "RunSummary",
        "LastDelivery",
        "OrderLedger",
        "TableReadProof",
        "ReaderOutcome",
        "ReaderLogin",
    }
)
_FORBIDDEN_COMPLETION_NAMES = frozenset(
    {
        "ROW_ESTIMATE_TOLERANCE_PERCENT",
        "Completion",
        "CompletionReason",
        "CompletionNote",
        "CompletionAction",
        "EstimateState",
        "TableVerdict",
        "OrderVerdict",
        "in_scope_orders",
        "run_completion_check",
        "CompletionRuntime",
        "_COLLISION_REASONS",
        "_PUBLISHED_PATH_ACTIONS",
        "_no_delivery_outcome",
        "_table_reason",
        "_has_marker",
    }
)


class ImportIndependenceTest(unittest.TestCase):
    def setUp(self):
        source = Path(__file__).read_text(encoding="utf-8")
        self.tree = ast.parse(source, filename=str(Path(__file__)))

    def _imported_from(self, module):
        names = set()
        for node in ast.walk(self.tree):
            if isinstance(node, ast.ImportFrom) and node.module == module:
                names.update(alias.name for alias in node.names)
        return names

    def test_only_the_functions_under_test_and_input_types_come_from_completion(self):
        imported = self._imported_from("vicmap_acquire.completion")
        self.assertEqual(
            _ALLOWED_COMPLETION_IMPORTS,
            imported,
            "test_completion_differential.py imports only the functions under "
            "test and the input record types from vicmap_acquire.completion.",
        )
        self.assertFalse(imported & _FORBIDDEN_COMPLETION_NAMES)
        self.assertFalse({name for name in imported if name.startswith("_")})

    def test_completion_is_never_imported_as_a_module(self):
        for node in ast.walk(self.tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    self.assertFalse(alias.name.startswith("vicmap_acquire.completion"))
            if isinstance(node, ast.ImportFrom) and node.module == "vicmap_acquire":
                self.assertNotIn("completion", {alias.name for alias in node.names})

    def test_the_oracle_keeps_its_own_tables_and_never_reads_completions_enums(self):
        for node in ast.walk(self.tree):
            if isinstance(node, ast.ImportFrom):
                self.assertNotEqual("vicmap_acquire.batch_plan", node.module)
                self.assertNotEqual("vicmap_acquire.evidence", node.module)
                self.assertNotEqual("vicmap_acquire.report", node.module)
        # No attribute access on a completion module object: the module is
        # never bound, so nothing like ``completion.X`` can appear.
        for node in ast.walk(self.tree):
            if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
                self.assertNotEqual("completion", node.value.id)

    def test_only_the_order_status_type_comes_from_inventory(self):
        self.assertEqual({"OrderStatus"}, self._imported_from("vicmap_acquire.inventory"))


if __name__ == "__main__":
    unittest.main()
