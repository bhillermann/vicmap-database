"""Differential test: the scheduled classifier and exit contract vs an oracle (RUN-02).

CRITICAL PROPERTY OF THIS FILE (state it here so a future refactor does not
casually undo it): the oracle below (every ``_oracle_*`` function) MUST stay
independent of ``vicmap_acquire.scheduled``. It re-derives the Phase 11
decisions from the CONTEXT and RESEARCH text alone, with its OWN code and its
OWN literal string tables:

* D-194: standing conditions exit 0 and advance ``last_success``.
* D-195: a step is judged from its closed-vocabulary events; an unknown or
  unparseable line or code, or a non-zero exit nothing explains, is hard.
* D-196: the standing set is exactly (a) an EXPIRED order awaiting an operator
  zip and (b) allowlisted mail the scan could not classify. Held for review,
  a disk-space skip, a failed order, a kept drop file, any stderr failure line
  (even at exit 0) and every other code stay hard.
* D-204: ``last_success`` advances only for a healthy exit 0.
* G-11-2b: the closing line must echo the mode and policy the cycle asked for.
  The ``wrong_*`` request flags render a retention closing in list mode or with
  another keep_superseded, report or run retention, and a staging closing in
  list mode or with another age, each through the real constructors; the
  oracle's own rule makes every one of them hard with
  ``step_output_unrecognised``. A harness mutant that echoes the child's values
  back as the expectation must produce disagreements, so a zero on the real
  classifier is agreement and not a blind comparison (review WR-02).
* Research F2/F3 and A1, A2, A3, A5: the per-step tables, a step that finds
  only ``batch_lock_held`` is skipped (the cycle exits 0 without advancing),
  ``not_processed`` is neither standing nor hard, a published order with a
  cleanup failure is hard, unclassified mail needs at least one in-scope order.

If this file ever imports a table, a helper or a private name from
``vicmap_acquire.scheduled`` -- even for deduplication -- it proves nothing
anymore. It imports only the functions under test and the ``StepRun`` input
type. ``ImportIndependenceTest`` enforces that through ``ast`` inspection of
this module's own source. Output is judged by plain strings and attributes.

The scenarios are rendered into ``StepRun`` objects with the REAL
``SuccessEvent``/``SafeFailure`` constructors and ``json.dumps``/``json.loads``
(never hand-typed JSON), with return codes chosen the way the real CLIs choose
them, so the comparison also notices a drift between this classifier and the
events the CLIs print.

Disagreement accounting, with the code as the subject:

* leak: the code reports a pass (ok or standing), a skip, exit 0 or an advance
  of ``last_success`` where the oracle does not. The dangerous direction: a
  false "healthy" hides a failed load. Must be zero.
* strand: the reverse. The fail-closed direction, bounded by
  ``STRAND_BASELINE``.
* other: the same class of verdict but different codes, order IDs, standing
  keys, observed set or report directory. Also zero.

Every ``_run_*`` helper takes the callable under test as a parameter, so a
scratch script can run weakened mutants through the very same cases.
"""

from __future__ import annotations

import ast
import dataclasses
import itertools
import json
import random
import unittest
from collections import Counter
from pathlib import Path

from vicmap_acquire.evidence import ReasonCode, SafeFailure, SuccessEvent
from vicmap_acquire.scheduled import StepRun, aggregate, classify_step

SEED = 20261204
CASE_COUNT = 5000
AGGREGATE_FUZZ_COUNT = 3000
STRAND_BASELINE = 0

STEP_NAMES = ("retention", "batch", "completion", "staging_prune")
ORDER_STEPS = ("batch", "completion")
ORDER_IDS = ("AAA001", "BBB002", "CCC003", "DDD004", "EEE005", "FFF006")
BATCH_DIRECTORY = "20261204T010203000000Z"
COMPLETION_DIRECTORY = "20261204T010204000000Z"


# ---------------------------------------------------------------------------
# The world: what a child does. Shared by the renderer and the oracle because
# it is the scenario, not the subject of the test.
# ---------------------------------------------------------------------------

# Batch order truths. ``failed:<reason>`` and ``skipped_disk_space:<reason>``
# carry the reason the record names; an empty reason is a record without one.
BATCH_STATES = (
    "published",
    "recognised",
    "skipped_published",
    "not_processed_order_issue",
    "not_processed_no_ready_notification",
    "waiting_expired_zip",
    "waiting_odd_reason",
    "held_for_review",
    "failed:db_connection_failed",
    "failed:graph_auth_failed",
    "failed:",
    "skipped_disk_space:batch_insufficient_space_for_download",
    "skipped_disk_space:batch_insufficient_space_for_unpack",
    # Phase 14 (D-196): the database disk gate's two reasons are hard failures.
    "skipped_disk_space:database_insufficient_space",
    "skipped_disk_space:database_free_space_unmeasurable",
    "skipped_disk_space:",
    "published_cleanup_failed",
    "published_cleanup_failed_silent",
    "recognised_cleanup_failed",
)

# Completion order truths: complete, an expired order waiting for a zip, the
# same waiting order still downloadable, an expired waiting order whose action
# disagrees with the table, and ``inc:<reason>:<scan status>`` for every other
# way an order can be incomplete.
_INCOMPLETE_REASONS = (
    "never_processed",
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
)
COMPLETION_STATES = (
    "complete",
    "waiting_expired",
    "waiting_downloadable",
    "waiting_expired_wrong_action",
    *(
        f"inc:{reason}:{scan}"
        for reason in _INCOMPLETE_REASONS
        for scan in ("downloadable", "expired")
    ),
)

# Step-level conditions. "Mode" flags replace the whole step output; "shape"
# flags bend the natural output of a step.
MODE_FLAGS = (
    "terminated",
    "sig9",
    "sig15",
    "rc143",
    "overflow",
    "poison_reason",
    "poison_key",
    "poison_wrong_step",
    "lock_only",
    "lock_plus_failure",
    "lock_with_records",
)
# Closing events that report another mode or policy than the cycle asked for.
REQUEST_FLAGS = (
    "wrong_mode",
    "wrong_keep_superseded",
    "wrong_report_days",
    "wrong_run_days",
    "wrong_age",
)
SHAPE_FLAGS = (
    "kept_drop_file",
    "silent_rc1",
    "no_closing",
    "double_closing",
    "rc_flip",
    "rc2",
    "drop_record",
    "swap_record",
    "anomaly",
    "anomaly_silent",
    *REQUEST_FLAGS,
)
ALL_FLAGS = MODE_FLAGS + SHAPE_FLAGS

EXTRA_FAILURE_REASONS = (
    "db_connection_failed",
    "graph_auth_failed",
    "batch_cleanup_failed",
    "zip_drop_file_not_removed",
    "retention_anomaly",
    "batch_lock_held",
)


@dataclasses.dataclass(frozen=True)
class Scenario:
    step: str
    orders: tuple[tuple[str, str], ...] = ()
    unclassified: int = 0
    flags: frozenset[str] = frozenset()
    failures: tuple[tuple[str, str | None], ...] = ()


def _base(state: str) -> str:
    return state.split(":")[0]


def _batch_status(state: str) -> str:
    base = _base(state)
    return {
        "published": "published",
        "recognised": "recognised",
        "skipped_published": "skipped_published",
        "not_processed_order_issue": "not_processed",
        "not_processed_no_ready_notification": "not_processed",
        "waiting_expired_zip": "waiting_for_zip",
        "waiting_odd_reason": "waiting_for_zip",
        "held_for_review": "held_for_review",
        "failed": "failed",
        "skipped_disk_space": "skipped_disk_space",
        "published_cleanup_failed": "published",
        "published_cleanup_failed_silent": "published",
        "recognised_cleanup_failed": "recognised",
    }[base]


def _swapped(step: str, state: str) -> str:
    if step == "batch":
        return "recognised" if _batch_status(state) == "published" else "published"
    return "inc:never_processed:downloadable" if state == "complete" else "complete"


@dataclasses.dataclass(frozen=True)
class _World:
    rc: int
    natural_rc: int
    truth: tuple[tuple[str, str], ...]
    printed: tuple[tuple[str, str], ...]
    closing_count: int
    failures: tuple[tuple[str, str | None], ...]
    anomaly_count: int


def _natural_rc(sc: Scenario) -> int:
    flags = sc.flags
    if sc.step == "batch":
        failing = any(_batch_status(s) in ("failed", "skipped_disk_space") for _, s in sc.orders)
        return 1 if failing or {"kept_drop_file", "silent_rc1"} & flags else 0
    if sc.step == "completion":
        complete = (
            bool(sc.orders)
            and all(state == "complete" for _, state in sc.orders)
            and sc.unclassified == 0
        )
        return 0 if complete else 1
    if sc.step == "retention":
        return 1 if {"anomaly", "anomaly_silent", "silent_rc1"} & flags else 0
    return 1 if "silent_rc1" in flags else 0


def _world(sc: Scenario) -> _World:
    flags = sc.flags
    failures = list(sc.failures)
    if sc.step == "batch":
        for order_id, state in sc.orders:
            if _base(state) in ("published_cleanup_failed", "recognised_cleanup_failed"):
                failures.append(("batch_cleanup_failed", order_id))
        if "kept_drop_file" in flags:
            failures.append(("zip_drop_file_not_removed", None))
    if sc.step == "retention" and "anomaly" in flags:
        failures.append(("retention_anomaly", None))
    natural = _natural_rc(sc)
    rc = natural
    if "rc_flip" in flags:
        rc = 1 - natural
    if "rc2" in flags:
        rc = 2
    for flag, code in (("sig9", -9), ("sig15", -15), ("rc143", 143)):
        if flag in flags:
            rc = code
    closing_count = 0 if "no_closing" in flags else 2 if "double_closing" in flags else 1
    printed = sc.orders
    if "drop_record" in flags:
        printed = sc.orders[1:]
    if "swap_record" in flags and sc.orders:
        first = sc.orders[0]
        printed = ((first[0], _swapped(sc.step, first[1])),) + sc.orders[1:]
    if "lock_only" in flags:
        rc, failures, closing_count, printed = 1, [("batch_lock_held", None)], 0, ()
    if "lock_plus_failure" in flags:
        rc, closing_count, printed = 1, 0, ()
        failures = [("batch_lock_held", None), ("db_connection_failed", None)]
    if "lock_with_records" in flags:
        rc, failures, closing_count, printed = 1, [("batch_lock_held", None)], 0, sc.orders
    return _World(
        rc=rc,
        natural_rc=natural,
        truth=sc.orders,
        printed=printed,
        closing_count=closing_count,
        failures=tuple(failures),
        anomaly_count=1 if {"anomaly", "anomaly_silent"} & flags else 0,
    )


def _valid(sc: Scenario) -> bool:
    flags = sc.flags
    if sc.step not in STEP_NAMES:
        return False
    if sc.step in ORDER_STEPS:
        states = BATCH_STATES if sc.step == "batch" else COMPLETION_STATES
        if any(state not in states for _, state in sc.orders):
            return False
        ids = [order_id for order_id, _ in sc.orders]
        if len(set(ids)) != len(ids):
            return False
    elif sc.orders:
        return False
    if sc.unclassified and sc.step != "completion":
        return False
    modes = flags & set(MODE_FLAGS)
    shapes = flags & set(SHAPE_FLAGS)
    if len(modes) > 1 or (modes and shapes):
        return False
    if {"no_closing", "double_closing"} <= flags or {"rc_flip", "rc2"} <= flags:
        return False
    if {"anomaly", "anomaly_silent"} <= flags:
        return False
    if flags & {"anomaly", "anomaly_silent"} and sc.step != "retention":
        return False
    if "kept_drop_file" in flags and sc.step != "batch":
        return False
    if "wrong_mode" in flags and sc.step not in ("retention", "staging_prune"):
        return False
    if flags & {"wrong_keep_superseded", "wrong_report_days", "wrong_run_days"}:
        if sc.step != "retention":
            return False
    if "wrong_age" in flags and sc.step != "staging_prune":
        return False
    if "silent_rc1" in flags and sc.step == "completion":
        return False
    if flags & {"drop_record", "swap_record", "lock_with_records"}:
        if sc.step not in ORDER_STEPS or not sc.orders:
            return False
    return True


# ---------------------------------------------------------------------------
# Renderer: the world into a StepRun, only through the real constructors.
# ---------------------------------------------------------------------------


def _wire(event) -> dict:
    return json.loads(json.dumps(dict(event), sort_keys=True, separators=(",", ":")))


def _failure_event(reason: str, order_id: str | None) -> dict:
    return _wire(SafeFailure(ReasonCode(reason), order_id=order_id))


def _batch_record(order_id: str, state: str) -> dict:
    base, _, detail = state.partition(":")
    planned, reason = {
        "published": ("download", None),
        "recognised": ("recognise_published", None),
        "skipped_published": ("skip_already_published", "already_published"),
        "not_processed_order_issue": ("not_processed", "order_issue"),
        "not_processed_no_ready_notification": ("not_processed", "no_ready_notification"),
        "waiting_expired_zip": ("wait_for_zip", "awaiting_operator_zip"),
        "waiting_odd_reason": ("wait_for_zip", "order_issue"),
        "held_for_review": ("hold_for_review", "needs_review_anomaly"),
        "failed": ("download", detail or None),
        "skipped_disk_space": ("download", detail or None),
        "published_cleanup_failed": ("download", "batch_cleanup_failed"),
        "published_cleanup_failed_silent": ("download", "batch_cleanup_failed"),
        "recognised_cleanup_failed": ("recognise_published", "batch_cleanup_failed"),
    }[base]
    return _wire(
        SuccessEvent.batch_order_recorded(
            order_id=order_id,
            planned_action=planned,
            status=_batch_status(state),
            reason=reason,
        )
    )


_COMPLETION_ACTION = {
    "never_processed": "rerun_batch",
    "blocked_by_collision": "resolve_target_table_collision",
    "failed": "rerun_batch",
    "held_for_review": "review_ready_message_anomaly",
    "skipped_disk_space": "rerun_batch",
    "ledger_published_tables_missing": "investigate_published_tables",
    "no_publication_marker": "investigate_published_tables",
    "table_missing": "investigate_published_tables",
    "table_replaced_since_publication": "investigate_published_tables",
    "reader_login_failed": "check_reader_access",
    "select_denied": "check_reader_access",
    "reader_query_failed": "check_reader_access",
    "write_not_denied": "revoke_reader_write",
    "row_estimate_mismatch": "investigate_published_tables",
}


def _completion_record(order_id: str, state: str) -> dict:
    if state == "complete":
        scan, completion, reason, action = "downloadable", "complete", "complete", None
    elif state == "waiting_expired":
        scan, completion, reason, action = "expired", "incomplete", "waiting_for_zip", "supply_zip"
    elif state == "waiting_downloadable":
        scan, completion, reason, action = (
            "downloadable", "incomplete", "waiting_for_zip", "supply_zip",
        )
    elif state == "waiting_expired_wrong_action":
        scan, completion, reason, action = "expired", "incomplete", "waiting_for_zip", "rerun_batch"
    else:
        _, reason, scan = state.split(":")
        completion, action = "incomplete", _COMPLETION_ACTION[reason]
    return _wire(
        SuccessEvent.completion_order_checked(
            order_id=order_id,
            scan_status=scan,
            completion=completion,
            reason=reason,
            table_count=0 if completion == "incomplete" else 2,
            readable_count=0 if completion == "incomplete" else 2,
            action=action,
            notes=(),
        )
    )


def _closing_event(sc: Scenario, world: _World) -> dict:
    if sc.step == "batch":
        counts = Counter(_batch_status(state) for _, state in world.truth)
        return _wire(
            SuccessEvent.batch_run_finished(
                report_directory=BATCH_DIRECTORY,
                result="completed_with_failures" if world.natural_rc == 1 else "completed",
                order_count=len(world.truth),
                published_count=counts["published"],
                recognised_count=counts["recognised"],
                skipped_published_count=counts["skipped_published"],
                failed_count=counts["failed"],
                skipped_disk_space_count=counts["skipped_disk_space"],
                waiting_for_zip_count=counts["waiting_for_zip"],
                held_for_review_count=counts["held_for_review"],
                not_processed_count=counts["not_processed"],
            )
        )
    if sc.step == "completion":
        complete = sum(1 for _, state in world.truth if state == "complete")
        return _wire(
            SuccessEvent.completion_check_finished(
                report_directory=COMPLETION_DIRECTORY,
                result="complete" if world.natural_rc == 0 else "incomplete",
                order_count=len(world.truth),
                complete_count=complete,
                incomplete_count=len(world.truth) - complete,
                informational_count=0,
                untrusted_reference_count=0,
                unclassified_mail_count=sc.unclassified,
                scan_action="review_unclassified_mail" if sc.unclassified else None,
            )
        )
    flags = sc.flags
    if sc.step == "retention":
        # list mode forbids deletions, so the wrong-mode closing deletes nothing
        listing = "wrong_mode" in flags
        return _wire(
            SuccessEvent.artifact_retention_finished(
                mode="list" if listing else "delete",
                keep_superseded=3 if "wrong_keep_superseded" in flags else 2,
                report_retention_days=91 if "wrong_report_days" in flags else 90,
                run_retention_days=31 if "wrong_run_days" in flags else 30,
                reviewed_count=3,
                candidate_count=1,
                candidate_bytes=10,
                deleted_count=0 if listing else 1,
                deleted_bytes=0 if listing else 10,
                anomaly_count=world.anomaly_count,
            )
        )
    return _wire(
        SuccessEvent.staging_prune_finished(
            mode="list" if "wrong_mode" in flags else "drop",
            older_than_seconds=3600 if "wrong_age" in flags else 14 * 86400,
            table_count=0,
            candidate_count=0,
            candidate_bytes=0,
            dropped_count=0,
            dropped_bytes=0,
        )
    )


def render(sc: Scenario) -> tuple[StepRun, bool]:
    """The ``StepRun`` the scenario's child leaves, and the ``terminated`` flag."""

    world = _world(sc)
    record = _batch_record if sc.step == "batch" else _completion_record
    stdout = [record(order_id, state) for order_id, state in world.printed]
    closing = _closing_event(sc, world)
    stdout.extend([closing] * world.closing_count)
    stderr = [_failure_event(reason, order_id) for reason, order_id in world.failures]
    flags = sc.flags
    if "poison_reason" in flags:
        forged = _failure_event("db_connection_failed", None)
        forged["reason"] = "definitely_not_a_reason"
        stderr.append(forged)
    if "poison_key" in flags:
        stdout[0] = {**stdout[0], "note": "free text from a child"}
    if "poison_wrong_step" in flags:
        other = "retention" if sc.step == "staging_prune" else "staging_prune"
        stdout.append(_closing_event(Scenario(other), _world(Scenario(other))))
    return (
        StepRun(
            returncode=world.rc,
            stdout_events=tuple(stdout),
            stderr_events=tuple(stderr),
            overflow="overflow" in flags,
        ),
        "terminated" in flags,
    )


# ---------------------------------------------------------------------------
# Independent oracle. Never calls into vicmap_acquire.scheduled.
# ---------------------------------------------------------------------------

_LOCK = "batch_lock_held"
_UNRECOGNISED = "step_output_unrecognised"
_KILLED = "step_killed"
_AWAITING = "awaiting_operator_zip"
_MAIL = "unclassified_mail"


@dataclasses.dataclass(frozen=True)
class Expect:
    outcome: str
    codes: frozenset[str] = frozenset()
    order_ids: frozenset[str] = frozenset()
    standing: frozenset[tuple[str, str | None]] = frozenset()
    skip: frozenset[str] = frozenset()
    observed: frozenset[str] = frozenset()
    report_directory: str | None = None


def _oracle_batch_order(state: str):
    """(kind, code) for one batch order truth: kind is ok, standing or hard."""

    base, _, detail = state.partition(":")
    if base in (
        "published",
        "recognised",
        "skipped_published",
        "not_processed_order_issue",
        "not_processed_no_ready_notification",
    ):
        return "ok", None
    if base == "waiting_expired_zip":
        return "standing", None
    if base == "waiting_odd_reason":
        return "hard", _UNRECOGNISED
    if base == "held_for_review":
        return "hard", "held_for_review"
    if base in ("failed", "skipped_disk_space"):
        return "hard", (detail or None)
    if base in (
        "published_cleanup_failed",
        "published_cleanup_failed_silent",
        "recognised_cleanup_failed",
    ):
        return "hard", "batch_cleanup_failed"
    raise AssertionError(state)


def _oracle_completion_order(state: str):
    if state == "complete":
        return "ok", None
    if state == "waiting_expired":
        return "standing", None
    return "hard", "completion_incomplete"


def _oracle_step(sc: Scenario, terminated_flag: bool = False) -> Expect:
    """What D-194 to D-196 and research F2 say about this world."""

    w = _world(sc)
    flags = sc.flags
    if terminated_flag or "terminated" in flags:
        return Expect("killed", codes=frozenset({_KILLED}))
    if w.rc < 0 or w.rc == 143:
        return Expect("failed", codes=frozenset({_KILLED}))
    if "overflow" in flags or flags & {"poison_reason", "poison_key", "poison_wrong_step"}:
        return Expect("failed", codes=frozenset({_UNRECOGNISED}))

    reasons = {reason for reason, _ in w.failures}
    failure_ids = {order_id for _, order_id in w.failures if order_id is not None}
    stdout_empty = w.closing_count == 0 and not w.printed
    if w.rc == 1 and stdout_empty and w.failures and reasons == {_LOCK}:
        return Expect("skipped", skip=frozenset({_LOCK}))

    # The closing line vouches for the truth and the natural exit status; it
    # contradicts the output when the printed records or the exit differ.
    contradiction = w.closing_count > 1 or w.rc not in (0, 1)
    if w.closing_count == 0 and w.rc == 0:
        contradiction = True
    if w.closing_count == 1:
        if sc.step in ORDER_STEPS and (w.printed != w.truth or w.rc != w.natural_rc):
            contradiction = True
        if sc.step == "staging_prune" and w.rc != 0:
            contradiction = True
        if flags & set(REQUEST_FLAGS):
            # The closing line must echo the mode and policy the cycle asked
            # for (G-11-2b, WR-02). A closing that reports another mode or
            # policy contradicts the request, so the step is hard with
            # step_output_unrecognised and nothing it reports is read (an
            # anomaly line on stderr still contributes its own code).
            contradiction = True
    trusted = w.closing_count == 1 and not contradiction

    codes = set(reasons)
    order_ids = set(failure_ids)
    standing: set[tuple[str, str | None]] = set()
    truth_hard = False
    observed: set[str] = set()
    if trusted:
        if sc.step == "batch":
            observed = {_AWAITING}
            for order_id, state in w.truth:
                kind, code = _oracle_batch_order(state)
                if kind == "standing":
                    standing.add((_AWAITING, order_id))
                elif kind == "hard":
                    truth_hard = True
                    order_ids.add(order_id)
                    if code is not None:
                        codes.add(code)
        elif sc.step == "completion":
            observed = {_AWAITING, _MAIL}
            if not w.truth:
                truth_hard = True
                codes.add("completion_no_orders")
            else:
                for order_id, state in w.truth:
                    kind, code = _oracle_completion_order(state)
                    if kind == "standing":
                        standing.add((_AWAITING, order_id))
                    elif kind == "hard":
                        truth_hard = True
                        order_ids.add(order_id)
                        codes.add(code)
                if sc.unclassified > 0:
                    standing.add((_MAIL, None))
        elif sc.step == "retention" and w.anomaly_count > 0:
            truth_hard = True

    # An exit of 1 needs an explanation: a failure line, or a hard record. A
    # trusted completion check explains its own exit 1 (an incomplete order,
    # unclassified mail or no orders), so it is not hard for the exit alone.
    unexplained_exit = w.rc != 0 and not (sc.step == "completion" and trusted)
    hard = (
        bool(w.failures)
        or contradiction
        or w.closing_count == 0
        or truth_hard
        or unexplained_exit
    )
    report_directory = None
    if w.closing_count == 1:
        report_directory = {"batch": BATCH_DIRECTORY, "completion": COMPLETION_DIRECTORY}.get(
            sc.step
        )
    if not hard:
        return Expect(
            "standing" if standing else "ok",
            standing=frozenset(standing),
            observed=frozenset(observed),
            report_directory=report_directory,
        )
    if contradiction or not codes:
        codes.add(_UNRECOGNISED)
    return Expect(
        "failed",
        codes=frozenset(codes),
        order_ids=frozenset(order_ids),
        standing=frozenset(standing),
        observed=frozenset(observed),
        report_directory=report_directory,
    )


# ---------------------------------------------------------------------------
# Accounting
# ---------------------------------------------------------------------------

_HARD = ("failed", "killed")
_PASS = ("ok", "standing")


def _class(outcome: str) -> str:
    if outcome in _HARD:
        return "hard"
    if outcome == "skipped":
        return "skip"
    if outcome in _PASS:
        return "pass"
    return "unknown"


def _step_details(result) -> tuple:
    return (
        result.outcome,
        frozenset(result.failure_codes),
        frozenset(result.failed_order_ids),
        frozenset((key.code, key.order_id) for key in result.standing),
        frozenset(result.skip_codes),
        frozenset(result.observed),
        result.report_directory,
    )


def _step_expected(expect: Expect) -> tuple:
    return (
        expect.outcome,
        expect.codes,
        expect.order_ids,
        expect.standing,
        expect.skip,
        expect.observed,
        expect.report_directory,
    )


def _step_disagreement(code_result, expect: Expect):
    code_class, oracle_class = _class(code_result.outcome), _class(expect.outcome)
    if code_class == oracle_class and _step_details(code_result) == _step_expected(expect):
        return None
    if (code_class in ("pass", "skip") and oracle_class == "hard") or (
        code_class == "pass" and oracle_class == "skip"
    ):
        return "leak"
    if (code_class == "hard" and oracle_class in ("pass", "skip")) or (
        code_class == "skip" and oracle_class == "pass"
    ):
        return "strand"
    return "other"


def _requested(step: str) -> dict:
    """The closing values the cycle asks of ``step``, from this oracle's own
    literals (the shipped defaults the closing events above are rendered with)."""

    if step == "retention":
        return {
            "mode": "delete",
            "keep_superseded": 2,
            "report_retention_days": 90,
            "run_retention_days": 30,
        }
    if step == "staging_prune":
        return {"mode": "drop", "older_than_seconds": 14 * 86400}
    return {}


def _run_classify_cases(cases, classify_fn):
    """(leaks, strands, others, families) over scenarios, the code under test
    being ``classify_fn``."""

    leaks, strands, others = [], [], []
    families: Counter = Counter()
    for sc in cases:
        run, terminated = render(sc)
        expect = _oracle_step(sc)
        families[expect.outcome] += 1
        got = classify_fn(
            sc.step, run, terminated=terminated, expected_closing=_requested(sc.step)
        )
        kind = _step_disagreement(got, expect)
        if kind == "leak":
            leaks.append((sc, got, expect))
        elif kind == "strand":
            strands.append((sc, got, expect))
        elif kind == "other":
            others.append((sc, got, expect))
    return leaks, strands, others, families


# ---------------------------------------------------------------------------
# Enumeration and fuzz
# ---------------------------------------------------------------------------


def _states(step: str) -> tuple[str, ...]:
    return BATCH_STATES if step == "batch" else COMPLETION_STATES


def _bases(step: str) -> list[tuple[tuple[tuple[str, str], ...], int]]:
    if step == "batch":
        return [
            ((), 0),
            ((("AAA001", "published"),), 0),
            ((("AAA001", "waiting_expired_zip"),), 0),
            ((("AAA001", "failed:db_connection_failed"),), 0),
            ((("AAA001", "published"), ("BBB002", "waiting_expired_zip")), 0),
        ]
    if step == "completion":
        return [
            ((), 0),
            ((("AAA001", "complete"),), 0),
            ((("AAA001", "complete"),), 2),
            ((("AAA001", "waiting_expired"),), 0),
            ((("AAA001", "inc:never_processed:downloadable"),), 0),
            ((("AAA001", "complete"), ("BBB002", "waiting_expired")), 1),
        ]
    return [((), 0)]


def _enumerated_cases() -> list[Scenario]:
    cases: list[Scenario] = []

    def add(sc: Scenario) -> None:
        if _valid(sc):
            cases.append(sc)

    for step in STEP_NAMES:
        add(Scenario(step))
        for flag in ALL_FLAGS:
            for orders, unclassified in _bases(step):
                add(Scenario(step, orders, unclassified, frozenset({flag})))
        for first, second in itertools.combinations(SHAPE_FLAGS, 2):
            for orders, unclassified in _bases(step):
                add(Scenario(step, orders, unclassified, frozenset({first, second})))
        for reason in EXTRA_FAILURE_REASONS:
            for order_id in (None, "ZZZ009"):
                for orders, unclassified in _bases(step):
                    add(Scenario(step, orders, unclassified, failures=((reason, order_id),)))
        if step in ORDER_STEPS:
            for state in _states(step):
                for unclassified in (0, 1) if step == "completion" else (0,):
                    add(Scenario(step, (("AAA001", state),), unclassified))
                    add(
                        Scenario(
                            step,
                            (("AAA001", state), ("BBB002", state)),
                            unclassified,
                        )
                    )
            for first, second in itertools.product(_states(step), repeat=2):
                add(Scenario(step, (("AAA001", first), ("BBB002", second))))
    for first, second in itertools.combinations(("batch_lock_held", "db_connection_failed"), 2):
        for step in STEP_NAMES:
            add(Scenario(step, failures=((first, None), (second, None))))
    return cases


def _fuzz_scenario(rng: random.Random) -> Scenario:
    while True:
        step = rng.choice(STEP_NAMES)
        orders: tuple[tuple[str, str], ...] = ()
        unclassified = 0
        if step in ORDER_STEPS:
            ids = rng.sample(ORDER_IDS, rng.randint(0, 4))
            states = _states(step)
            orders = tuple((order_id, rng.choice(states)) for order_id in ids)
            if step == "completion" and rng.random() < 0.35:
                unclassified = rng.randint(1, 3)
        flags: set[str] = set()
        roll = rng.random()
        if roll < 0.18:
            flags.add(rng.choice(MODE_FLAGS))
        elif roll < 0.38:
            flags.update(rng.sample(SHAPE_FLAGS, rng.randint(1, 2)))
        failures: tuple[tuple[str, str | None], ...] = ()
        if rng.random() < 0.18:
            failures = tuple(
                (rng.choice(EXTRA_FAILURE_REASONS), rng.choice((None, "ZZZ009")))
                for _ in range(rng.randint(1, 2))
            )
        sc = Scenario(step, orders, unclassified, frozenset(flags), failures)
        if _valid(sc):
            return sc


def _fuzz_cases(seed: int, count: int) -> list[Scenario]:
    rng = random.Random(seed)
    return [_fuzz_scenario(rng) for _ in range(count)]


def _all_classify_cases() -> list[Scenario]:
    return _enumerated_cases() + _fuzz_cases(SEED, CASE_COUNT)


# ---------------------------------------------------------------------------
# Aggregate oracle
# ---------------------------------------------------------------------------


@dataclasses.dataclass(frozen=True)
class AggregateCase:
    scenarios: tuple[Scenario, ...]
    standing_invalid: bool = False
    state_write_failed: bool = False
    internal_failure: bool = False
    terminated: bool = False
    escalate: str = "none"  # none, first, all, foreign


def _oracle_aggregate(case: AggregateCase):
    """The exit contract table of D-194, D-204 and research F3, from the
    oracle's own per-step expectations."""

    expects = [_oracle_step(sc) for sc in case.scenarios]
    hard = [e for e in expects if e.outcome in ("failed", "killed")]
    standing = {key for e in expects for key in e.standing}
    keys = sorted(standing, key=lambda key: (key[0], key[1] or ""))
    escalated: list[tuple[str, str | None]] = []
    if case.escalate == "first" and keys:
        escalated = [keys[0]]
    elif case.escalate == "all":
        escalated = list(keys)
    elif case.escalate == "foreign":
        escalated = [(_AWAITING, "ZZZ999")]
    codes: set[str] = set()
    ids: set[str] = set()
    for e in hard:
        codes |= e.codes
        ids |= e.order_ids
    if escalated:
        codes.add("standing_action_escalated")
        ids |= {order_id for _, order_id in escalated if order_id is not None}
    for flag, code in (
        (case.standing_invalid, "standing_state_invalid"),
        (case.state_write_failed, "state_write_failed"),
        (case.internal_failure, "internal_failure"),
    ):
        if flag:
            codes.add(code)
    failing = bool(hard) or bool(escalated) or case.standing_invalid
    failing = failing or case.state_write_failed or case.internal_failure
    if case.terminated:
        codes.add(_KILLED)
        return ("killed", 143, False, tuple(sorted(codes)), tuple(sorted(ids)), tuple(keys))
    if failing:
        return ("failed", 1, False, tuple(sorted(codes)), tuple(sorted(ids)), tuple(keys))
    if any(e.outcome == "skipped" for e in expects):
        return ("completed_with_skips", 0, False, (), (), tuple(keys))
    if standing:
        return ("completed_with_standing_actions", 0, True, (), (), tuple(keys))
    return ("completed", 0, True, (), (), ())


def _key_type():
    """The standing-key class, taken from the real classifier so a mutant that
    breaks standing detection cannot break the harness that is judging it."""

    run, _ = render(Scenario("batch", (("AAA001", "waiting_expired_zip"),)))
    return type(classify_step("batch", run, expected_closing=_requested("batch")).standing[0])


def _run_aggregate_cases(cases, classify_fn, aggregate_fn):
    key_type = _key_type()
    leaks, strands, others = [], [], []
    families: Counter = Counter()
    for case in cases:
        results = []
        for sc in case.scenarios:
            run, terminated = render(sc)
            results.append(
                classify_fn(
                    sc.step,
                    run,
                    terminated=terminated,
                    expected_closing=_requested(sc.step),
                )
            )
        expected = _oracle_aggregate(case)
        families[expected[0]] += 1
        standing = sorted(
            {(key.code, key.order_id) for result in results for key in result.standing},
            key=lambda key: (key[0], key[1] or ""),
        )
        escalated = []
        if case.escalate == "first" and standing:
            escalated = [key_type(*standing[0])]
        elif case.escalate == "all":
            escalated = [key_type(*key) for key in standing]
        elif case.escalate == "foreign":
            escalated = [key_type(_AWAITING, "ZZZ999")]
        got = aggregate_fn(
            results,
            standing_invalid=case.standing_invalid,
            escalated=escalated,
            state_write_failed=case.state_write_failed,
            terminated=case.terminated,
            internal_failure=case.internal_failure,
        )
        actual = (
            got.outcome,
            got.exit_code,
            got.advance_last_success,
            tuple(got.failure_codes),
            tuple(got.failed_order_ids),
            tuple((key.code, key.order_id) for key in got.standing),
        )
        if actual == expected:
            continue
        item = (case, actual, expected)
        if (actual[1] == 0 and expected[1] != 0) or (actual[2] and not expected[2]):
            leaks.append(item)
        elif (actual[1] != 0 and expected[1] == 0) or (not actual[2] and expected[2]):
            strands.append(item)
        else:
            others.append(item)
    return leaks, strands, others, families


_CATALOGUE = (
    Scenario("retention"),
    Scenario("batch", (("AAA001", "waiting_expired_zip"),)),
    Scenario("completion", (("AAA001", "complete"),), 1),
    Scenario("batch", flags=frozenset({"lock_only"})),
    Scenario("completion", (("BBB002", "inc:never_processed:downloadable"),)),
    Scenario("staging_prune", flags=frozenset({"terminated"})),
    Scenario("batch", (("CCC003", "held_for_review"),)),
)


def _enumerated_aggregate_cases() -> list[AggregateCase]:
    cases = []
    for size in range(1, 5):
        for picked in itertools.combinations(_CATALOGUE, size):
            for bits in itertools.product((False, True), repeat=4):
                for escalate in ("none", "first", "foreign"):
                    cases.append(
                        AggregateCase(picked, *bits, escalate=escalate)
                    )
    return cases


_BENIGN_STATES = {
    "batch": (
        "published",
        "recognised",
        "skipped_published",
        "not_processed_order_issue",
        "waiting_expired_zip",
    ),
    "completion": ("complete", "waiting_expired"),
}


def _benign_scenario(rng: random.Random) -> Scenario:
    """A step that is ok, standing or lock-skipped, so the cycle-level fuzz
    reaches the non-failing rows of the exit table as often as the failing."""

    step = rng.choice(STEP_NAMES)
    if rng.random() < 0.06:
        return Scenario(step, flags=frozenset({"lock_only"}))
    if step not in ORDER_STEPS:
        return Scenario(step)
    ids = rng.sample(ORDER_IDS, rng.randint(1, 3))
    orders = tuple((order_id, rng.choice(_BENIGN_STATES[step])) for order_id in ids)
    unclassified = rng.randint(0, 2) if step == "completion" and rng.random() < 0.3 else 0
    return Scenario(step, orders, unclassified)


def _fuzz_aggregate_cases(seed: int, count: int) -> list[AggregateCase]:
    rng = random.Random(seed)
    cases = []
    for _ in range(count):
        scenarios = tuple(
            _benign_scenario(rng) if rng.random() < 0.8 else _fuzz_scenario(rng)
            for _ in range(rng.randint(1, 4))
        )
        cases.append(
            AggregateCase(
                scenarios,
                standing_invalid=rng.random() < 0.03,
                state_write_failed=rng.random() < 0.03,
                internal_failure=rng.random() < 0.02,
                terminated=rng.random() < 0.03,
                escalate=rng.choice(("none", "none", "none", "first", "all", "foreign")),
            )
        )
    return cases


def _all_aggregate_cases() -> list[AggregateCase]:
    return _enumerated_aggregate_cases() + _fuzz_aggregate_cases(SEED + 1, AGGREGATE_FUZZ_COUNT)


def _disagreement_counts(classify_fn, aggregate_fn):
    """Total disagreements per area, for a scratch script running mutants."""

    classify = _run_classify_cases(_all_classify_cases(), classify_fn)[:3]
    aggregated = _run_aggregate_cases(_all_aggregate_cases(), classify_fn, aggregate_fn)[:3]
    return {
        "classify": sum(len(part) for part in classify),
        "aggregate": sum(len(part) for part in aggregated),
    }


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


class _DisagreementAssertions:
    def _assert_agreement(self, leaks, strands, others):
        self.assertEqual([], leaks[:3], f"{len(leaks)} leak(s)")
        self.assertEqual([], others[:3], f"{len(others)} other disagreement(s)")
        self.assertLessEqual(len(strands), STRAND_BASELINE, strands[:3])


class ClassifyEnumerationTest(_DisagreementAssertions, unittest.TestCase):
    def test_every_state_and_condition_agrees(self):
        cases = _enumerated_cases()

        leaks, strands, others, families = _run_classify_cases(cases, classify_step)

        self._assert_agreement(leaks, strands, others)
        # Every verdict class is drawn, so agreement is not vacuous.
        self.assertEqual({"ok", "standing", "failed", "skipped", "killed"}, set(families))
        self.assertGreaterEqual(len(cases), 2000)
        self.assertGreaterEqual(min(families.values()), 10, families)

    def test_every_flag_and_state_is_exercised(self):
        cases = _enumerated_cases()
        self.assertEqual(set(ALL_FLAGS), set().union(*(sc.flags for sc in cases)))
        seen = {state for sc in cases for _, state in sc.orders}
        self.assertEqual(set(BATCH_STATES) | set(COMPLETION_STATES), seen)


class ClassifyFuzzTest(_DisagreementAssertions, unittest.TestCase):
    def test_seeded_fuzz_agrees(self):
        cases = _fuzz_cases(SEED, CASE_COUNT)
        self.assertEqual(CASE_COUNT, len(cases))
        self.assertGreaterEqual(CASE_COUNT, 5000)

        leaks, strands, others, families = _run_classify_cases(cases, classify_step)

        self._assert_agreement(leaks, strands, others)
        self.assertEqual({"ok", "standing", "failed", "skipped", "killed"}, set(families))
        self.assertGreaterEqual(min(families.values()), 20, families)
        self.assertGreaterEqual(families["failed"], 1000, families)

    def test_the_same_seed_gives_the_same_scenarios(self):
        self.assertEqual(_fuzz_cases(SEED, 200), _fuzz_cases(SEED, 200))
        self.assertNotEqual(_fuzz_cases(SEED, 200), _fuzz_cases(SEED + 1, 200))
        self.assertEqual(
            _fuzz_aggregate_cases(SEED + 1, 50), _fuzz_aggregate_cases(SEED + 1, 50)
        )

    def test_rendered_runs_are_reproducible_json(self):
        for sc in _fuzz_cases(SEED, 50):
            first, _ = render(sc)
            second, _ = render(sc)
            self.assertEqual(first, second)
            for event in (*first.stdout_events, *first.stderr_events):
                self.assertEqual(event, json.loads(json.dumps(event)))


class AggregateOracleTest(_DisagreementAssertions, unittest.TestCase):
    def test_the_enumerated_contract_table_agrees(self):
        cases = _enumerated_aggregate_cases()

        leaks, strands, others, families = _run_aggregate_cases(cases, classify_step, aggregate)

        self._assert_agreement(leaks, strands, others)
        self.assertEqual(
            {
                "completed",
                "completed_with_standing_actions",
                "completed_with_skips",
                "failed",
                "killed",
            },
            set(families),
        )

    def test_seeded_fuzz_agrees(self):
        cases = _fuzz_aggregate_cases(SEED + 1, AGGREGATE_FUZZ_COUNT)

        leaks, strands, others, families = _run_aggregate_cases(cases, classify_step, aggregate)

        self._assert_agreement(leaks, strands, others)
        self.assertGreaterEqual(min(families.values()), 20, families)


class AnchorTest(unittest.TestCase):
    """The oracle and the code, each checked against the decision text's own
    words, so a wrong oracle cannot hide behind a matching wrong code."""

    def both(self, sc: Scenario):
        run, terminated = render(sc)
        got = classify_step(
            sc.step, run, terminated=terminated, expected_closing=_requested(sc.step)
        )
        return got, _oracle_step(sc)

    def test_d196_an_expired_order_awaiting_a_zip_is_standing(self):
        got, expect = self.both(Scenario("completion", (("AAA001", "waiting_expired"),)))
        self.assertEqual("standing", got.outcome)
        self.assertEqual("standing", expect.outcome)
        self.assertEqual({(_AWAITING, "AAA001")}, expect.standing)

    def test_d196_the_same_order_still_downloadable_is_hard(self):
        got, expect = self.both(Scenario("completion", (("AAA001", "waiting_downloadable"),)))
        self.assertEqual("failed", got.outcome)
        self.assertEqual("failed", expect.outcome)
        self.assertEqual({"completion_incomplete"}, expect.codes)

    def test_d196_held_for_review_stays_hard(self):
        got, expect = self.both(Scenario("batch", (("AAA001", "held_for_review"),)))
        self.assertEqual(("failed", ("held_for_review",)), (got.outcome, got.failure_codes))
        self.assertEqual(frozenset({"held_for_review"}), expect.codes)

    def test_d196_unclassified_mail_is_a_scan_level_standing_action(self):
        got, expect = self.both(Scenario("completion", (("AAA001", "complete"),), 3))
        self.assertEqual("standing", got.outcome)
        self.assertEqual({(_MAIL, None)}, expect.standing)

    def test_a5_unclassified_mail_with_no_orders_is_the_hard_no_orders_code(self):
        got, expect = self.both(Scenario("completion", (), 2))
        self.assertEqual(("failed", ("completion_no_orders",)), (got.outcome, got.failure_codes))
        self.assertEqual(frozenset({"completion_no_orders"}), expect.codes)

    def test_a1_a_lone_lock_failure_is_skipped_not_failed(self):
        got, expect = self.both(Scenario("batch", flags=frozenset({"lock_only"})))
        self.assertEqual(("skipped", ("batch_lock_held",)), (got.outcome, got.skip_codes))
        self.assertEqual("skipped", expect.outcome)

    def test_wr02_a_retention_list_mode_closing_is_hard(self):
        sc = Scenario("retention", flags=frozenset({"wrong_mode"}))
        run, _ = render(sc)
        self.assertEqual(0, run.returncode)
        self.assertEqual("list", run.stdout_events[-1]["mode"])
        got, expect = self.both(sc)
        self.assertEqual(("failed", (_UNRECOGNISED,)), (got.outcome, got.failure_codes))
        self.assertEqual(("failed", frozenset({_UNRECOGNISED})), (expect.outcome, expect.codes))

    def test_wr02_a_staging_closing_with_another_age_is_hard(self):
        sc = Scenario("staging_prune", flags=frozenset({"wrong_age"}))
        run, _ = render(sc)
        self.assertNotEqual(14 * 86400, run.stdout_events[-1]["older_than_seconds"])
        got, expect = self.both(sc)
        self.assertEqual(("failed", (_UNRECOGNISED,)), (got.outcome, got.failure_codes))
        self.assertEqual(("failed", frozenset({_UNRECOGNISED})), (expect.outcome, expect.codes))

    def test_wr02_each_retention_policy_field_is_checked(self):
        for flag in ("wrong_keep_superseded", "wrong_report_days", "wrong_run_days"):
            with self.subTest(flag=flag):
                got, expect = self.both(Scenario("retention", flags=frozenset({flag})))
                self.assertEqual(("failed", (_UNRECOGNISED,)), (got.outcome, got.failure_codes))
                self.assertEqual(
                    ("failed", frozenset({_UNRECOGNISED})), (expect.outcome, expect.codes)
                )

    def test_wr02_a_lock_stand_down_is_still_skipped(self):
        for step in ("retention", "staging_prune"):
            with self.subTest(step=step):
                got, expect = self.both(Scenario(step, flags=frozenset({"lock_only"})))
                self.assertEqual(("skipped", (_LOCK,)), (got.outcome, got.skip_codes))
                self.assertEqual(("skipped", frozenset({_LOCK})), (expect.outcome, expect.skip))

    def test_a2_not_processed_is_neither_standing_nor_hard(self):
        got, expect = self.both(
            Scenario("batch", (("AAA001", "not_processed_order_issue"),))
        )
        self.assertEqual("ok", got.outcome)
        self.assertEqual("ok", expect.outcome)

    def test_a3_a_published_order_with_a_cleanup_failure_is_hard_at_exit_zero(self):
        sc = Scenario("batch", (("AAA001", "published_cleanup_failed"),))
        run, _ = render(sc)
        self.assertEqual(0, run.returncode)
        got, expect = self.both(sc)
        self.assertEqual(("failed", ("batch_cleanup_failed",)), (got.outcome, got.failure_codes))
        self.assertEqual(frozenset({"batch_cleanup_failed"}), expect.codes)

    def test_a_signal_death_without_the_flag_is_step_killed_and_hard(self):
        got, expect = self.both(Scenario("completion", flags=frozenset({"sig9"})))
        self.assertEqual(("failed", ("step_killed",)), (got.outcome, got.failure_codes))
        self.assertEqual("failed", expect.outcome)

    def test_a_standing_condition_never_masks_a_hard_failure(self):
        sc = Scenario(
            "batch",
            (("AAA001", "waiting_expired_zip"), ("BBB002", "held_for_review")),
        )
        got, expect = self.both(sc)
        self.assertEqual("failed", got.outcome)
        self.assertEqual("failed", expect.outcome)
        case = AggregateCase((sc, Scenario("completion", (("AAA001", "waiting_expired"),))))
        self.assertEqual(("failed", 1, False), _oracle_aggregate(case)[:3])

    def test_d204_only_standing_or_ok_advances_last_success(self):
        standing = AggregateCase((Scenario("batch", (("AAA001", "waiting_expired_zip"),)),))
        skipped = AggregateCase((Scenario("batch", flags=frozenset({"lock_only"})),))
        self.assertEqual(
            (True, False),
            (_oracle_aggregate(standing)[2], _oracle_aggregate(skipped)[2]),
        )


class HarnessSensitivityTest(unittest.TestCase):
    """The counts function really notices a weakened classifier or aggregate,
    so a zero on the real code means agreement, not a blind harness."""

    def test_the_real_code_has_no_disagreement(self):
        self.assertEqual({"classify": 0, "aggregate": 0}, _disagreement_counts(classify_step, aggregate))

    def test_a_classifier_that_passes_a_skip_as_ok_is_caught(self):
        def weakened(step, run, *, terminated=False, expected_closing=None):
            result = classify_step(
                step, run, terminated=terminated, expected_closing=expected_closing
            )
            if result.outcome == "skipped":
                return dataclasses.replace(result, outcome="ok", skip_codes=())
            return result

        counts = _disagreement_counts(weakened, aggregate)
        self.assertGreater(counts["classify"], 0)

    def test_a_classifier_that_ignores_the_requested_mode_and_policy_is_caught(self):
        def weakened(step, run, *, terminated=False, expected_closing=None):
            echoed = dict(expected_closing or {})
            for key in echoed:
                for event in run.stdout_events:
                    if key in event:
                        echoed[key] = event[key]
                        break
            return classify_step(step, run, terminated=terminated, expected_closing=echoed)

        counts = _disagreement_counts(weakened, aggregate)
        self.assertGreater(counts["classify"], 0)

    def test_an_aggregate_that_advances_on_a_skip_is_caught(self):
        def weakened(results, **kwargs):
            verdict = aggregate(results, **kwargs)
            if verdict.outcome == "completed_with_skips":
                return dataclasses.replace(verdict, advance_last_success=True)
            return verdict

        counts = _disagreement_counts(classify_step, weakened)
        self.assertEqual(0, counts["classify"])
        self.assertGreater(counts["aggregate"], 0)


_ALLOWED_SCHEDULED_IMPORTS = {"classify_step", "aggregate", "StepRun"}
_ALLOWED_EVIDENCE_IMPORTS = {"SuccessEvent", "SafeFailure", "ReasonCode"}
_FORBIDDEN_NAMES = frozenset(
    {
        "_BATCH_COUNT_FIELD",
        "_HEALTHY_BATCH_STATUSES",
        "_CLOSING_EVENT",
        "_ORDER_EVENT",
        "_AWAITING_OPERATOR_ZIP",
        "_UNCLASSIFIED_MAIL",
        "_SIGTERM_EXIT_CODE",
        "_BATCH_LOCK_HELD",
        "_BATCH_RESULT_FOR_RETURNCODE",
        "_COMPLETION_RESULT_FOR_RETURNCODE",
        "_STEP_UNRECOGNISED",
        "_batch_findings",
        "_completion_findings",
        "_output_is_inconsistent",
        "_EXPECTED_CLOSING_FIELDS",
        "_believed",
        "_result",
        "_sorted_standing",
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

    def test_only_the_functions_under_test_and_the_input_type_come_from_scheduled(self):
        imported = self._imported_from("vicmap_acquire.scheduled")
        self.assertEqual(
            _ALLOWED_SCHEDULED_IMPORTS,
            imported,
            "test_scheduled_classify_differential.py imports only classify_step, "
            "aggregate and StepRun from vicmap_acquire.scheduled.",
        )

    def test_only_the_event_constructors_come_from_evidence(self):
        self.assertEqual(
            _ALLOWED_EVIDENCE_IMPORTS, self._imported_from("vicmap_acquire.evidence")
        )

    def test_no_other_vicmap_acquire_module_is_imported(self):
        for node in ast.walk(self.tree):
            if isinstance(node, ast.ImportFrom):
                module = node.module or ""
                if module.startswith("vicmap_acquire"):
                    self.assertIn(
                        module, {"vicmap_acquire.scheduled", "vicmap_acquire.evidence"}
                    )
                    self.assertFalse(
                        {alias.name for alias in node.names if alias.name.startswith("_")}
                    )
            if isinstance(node, ast.Import):
                for alias in node.names:
                    self.assertFalse(alias.name.startswith("vicmap_acquire"))
            if isinstance(node, ast.ImportFrom) and node.module == "vicmap_acquire":
                self.fail("import the two modules by name, never the package")

    def test_the_oracle_never_names_a_table_or_helper_of_the_classifier(self):
        for node in ast.walk(self.tree):
            if isinstance(node, ast.Name):
                self.assertNotIn(node.id, _FORBIDDEN_NAMES)
            if isinstance(node, ast.Attribute):
                self.assertNotIn(node.attr, _FORBIDDEN_NAMES)
                self.assertFalse(
                    isinstance(node.value, ast.Name)
                    and node.value.id in ("scheduled", "evidence")
                )


if __name__ == "__main__":
    unittest.main()
