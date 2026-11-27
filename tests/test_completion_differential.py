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
* D-190: the operator actions (``rerun_batch``, ``check_reader_access``,
  ``investigate_published_tables``) and the reason-to-action table.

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

import itertools
import random
import unittest
from fractions import Fraction

from vicmap_acquire.completion import (
    LastDelivery,
    OrderLedger,
    ReaderLogin,
    ReaderOutcome,
    RunSummary,
    TableLedger,
    TableReadProof,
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
    "write_not_denied": "check_reader_access",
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


def _oracle_exit(completions) -> int:
    """D-185, D-189: 0 only for at least one order, every one complete."""

    completions = tuple(completions)
    if len(completions) == 0:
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


if __name__ == "__main__":
    unittest.main()
