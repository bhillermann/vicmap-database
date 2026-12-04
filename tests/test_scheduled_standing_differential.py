"""Differential test: ``advance_standing`` vs an independent oracle (RUN-02).

CRITICAL PROPERTY OF THIS FILE (state it here so a future refactor does not
casually undo it): the oracle below (every ``_oracle_*`` function) MUST stay
independent of ``vicmap_acquire.scheduled``. It re-derives the standing clock
from the CONTEXT and RESEARCH text alone, with its OWN code, its OWN literal
tables and its own time representation (integer microseconds since the epoch,
never a ``datetime`` or ``timedelta`` of the module under test):

* D-197: a condition seen for MORE than ``standing_escalation_days`` days is a
  hard failure. Exactly that many days is not; one microsecond more is.
* D-198: the clock is the first time the scheduled run saw the condition.
* D-199: a clock resets when the condition is gone, and a condition that comes
  back later starts again at day 0.
* Research Pitfall 4: "gone" means a step that observes that condition finished
  with its closing event and did not list it. A step that failed without its
  closing event, was skipped, killed or not run observes nothing, so the clock
  is carried unchanged -- otherwise a flaky step would reset the clock every
  time it failed and the condition would never escalate.
* RUN-02 precision: the age is compared to the window at full precision, with
  no rounding to days, and a first-seen time in the future is an age of zero.

If this file ever imports a table, helper or private name from
``vicmap_acquire.scheduled`` it proves nothing anymore. It imports only the
function under test, the key type and the input type. ``ImportIndependenceTest``
enforces that through ``ast`` inspection of this module's own source.

Disagreement accounting, with the code as the subject (every figure must be 0):

* missed escalation: the code does not escalate a condition the oracle does.
  The dangerous direction -- a standing condition escaping its deadline.
* spurious escalation: the reverse.
* state mismatch: the carried state, or the clock of a condition seen this
  run, differs from the oracle's.

Every helper takes the callable under test as a parameter, so a scratch script
can run weakened mutants through the very same histories.
"""

from __future__ import annotations

import ast
import random
import unittest
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from vicmap_acquire.scheduled import StandingKey, StepResult, advance_standing

SEED = 20261204
HISTORY_COUNT = 3000

MICROS_PER_DAY = 86_400 * 1_000_000
EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
BASE_US = 1_780_000_000 * 1_000_000  # mid 2026

ZIP = "awaiting_operator_zip"
MAIL = "unclassified_mail"
ORDER_IDS = ("AAA001", "BBB002", "CCC003", "DDD004")
KEYS = tuple((ZIP, order_id) for order_id in ORDER_IDS) + ((MAIL, None),)
STEP_NAMES = ("retention", "batch", "completion", "staging_prune")
WINDOWS = (1, 14, 365)

# Which steps can list (and therefore observe) which standing code: the batch
# and the completion check see an expired order waiting for a zip, only the
# completion check sees unclassified mail (D-196, research F3).
_STEPS_FOR_CODE = {ZIP: ("batch", "completion"), MAIL: ("completion",)}


# ---------------------------------------------------------------------------
# The world: what each run's steps did. Shared by the renderer and the oracle
# because it is the scenario, not the subject of the test.
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class StepSpec:
    """One step of one run: the standing keys its closing event listed, and the
    standing codes it observed (it finished with its closing event, so it would
    have listed that code's conditions had any existed)."""

    step: str
    seen: frozenset
    observed: frozenset


@dataclass(frozen=True)
class RunSpec:
    at_us: int
    steps: tuple


@dataclass(frozen=True)
class History:
    escalation_days: int
    initial: tuple  # ((code, order_id or None), first_seen_us) pairs
    runs: tuple


def _datetime(us: int) -> datetime:
    return EPOCH + timedelta(microseconds=us)


def _micros(value: datetime) -> int:
    return (value - EPOCH) // timedelta(microseconds=1)


def _render_results(run: RunSpec) -> list[StepResult]:
    results = []
    for spec in run.steps:
        standing = tuple(
            StandingKey(code, order_id) for code, order_id in sorted(spec.seen, key=_sort_key)
        )
        results.append(
            StepResult(
                step=spec.step,
                outcome="standing" if standing else "ok",
                failure_codes=(),
                failed_order_ids=(),
                standing=standing,
                skip_codes=(),
                observed=frozenset(spec.observed),
                report_directory=None,
            )
        )
    return results


def _sort_key(key):
    return (key[0], key[1] or "")


# ---------------------------------------------------------------------------
# The oracle. Literal tables, integer microseconds, no datetime.
# ---------------------------------------------------------------------------

# (was known last run, seen this run, its code observed this run) -> action.
# "start": a new clock at this run's time. "keep": the old clock. "reset": the
# condition is gone, drop it. "carry": nothing was learned, keep it unchanged.
# "nothing": not known and not seen.
_ORACLE_ACTION = {
    (False, False, False): "nothing",
    (False, False, True): "nothing",
    (False, True, False): "start",
    (False, True, True): "start",
    (True, True, False): "keep",
    (True, True, True): "keep",
    (True, False, True): "reset",
    (True, False, False): "carry",
}


def _oracle_replay(history: History):
    """Replay ``history`` and return, per run, ``(state, seen_clocks,
    escalated)``: the persisted state as ``{key: first_seen_us}``, the clocks of
    the conditions seen that run, and the escalated keys."""

    window_us = history.escalation_days * MICROS_PER_DAY
    known = {key: first_seen for key, first_seen in history.initial}
    out = []
    for run in history.runs:
        seen_now = set()
        observed_codes = set()
        for spec in run.steps:
            seen_now |= set(spec.seen)
            observed_codes |= set(spec.observed)
        universe = set(known) | seen_now
        following = {}
        for key in universe:
            action = _ORACLE_ACTION[
                (key in known, key in seen_now, key[0] in observed_codes)
            ]
            if action == "start":
                following[key] = run.at_us
            elif action in ("keep", "carry"):
                following[key] = known[key]
        seen_clocks = {key: following[key] for key in seen_now}
        escalated = set()
        for key in seen_now:
            age_us = max(0, run.at_us - following[key])
            if age_us > window_us:
                escalated.add(key)
        out.append((following, seen_clocks, escalated))
        known = following
    return out


# ---------------------------------------------------------------------------
# Running the code under test over the same history.
# ---------------------------------------------------------------------------


def _code_replay(history: History, advance_fn):
    previous = {key: _datetime(us) for key, us in history.initial}
    out = []
    for run in history.runs:
        advance = advance_fn(
            previous,
            _render_results(run),
            now=_datetime(run.at_us),
            escalation_days=history.escalation_days,
        )
        state = {key: _micros(value) for key, value in advance.state.items()}
        clocks = {key: _micros(value) for key, value in advance.first_seen.items()}
        escalated = {(key.code, key.order_id) for key in advance.escalated}
        out.append((state, clocks, escalated))
        previous = dict(advance.state)
    return out


def _compare(history: History, advance_fn) -> Counter:
    counts: Counter = Counter()
    expected = _oracle_replay(history)
    try:
        actual = _code_replay(history, advance_fn)
    except Exception:
        # A mutant that crashes is still a disagreement, never a harness fault.
        counts["state_mismatch"] += len(history.runs)
        return counts
    for (want_state, want_clocks, want_escalated), (state, clocks, escalated) in zip(
        expected, actual
    ):
        counts["missed_escalation"] += len(want_escalated - escalated)
        counts["spurious_escalation"] += len(escalated - want_escalated)
        if state != want_state:
            counts["state_mismatch"] += 1
        if clocks != want_clocks:
            counts["clock_mismatch"] += 1
    return counts


def _disagreement_counts(advance_fn) -> dict[str, int]:
    """Total disagreements over every enumerated and fuzzed history, for a
    scratch script running mutants."""

    total: Counter = Counter()
    for history in _all_histories():
        total.update(_compare(history, advance_fn))
    return {
        name: total.get(name, 0)
        for name in (
            "missed_escalation",
            "spurious_escalation",
            "state_mismatch",
            "clock_mismatch",
        )
    }


# ---------------------------------------------------------------------------
# Histories: enumerated boundaries, then a seeded fuzz.
# ---------------------------------------------------------------------------


def _step(step, seen=(), observed=()):
    return StepSpec(step, frozenset(seen), frozenset(observed))


def _seen_run(at_us, *keys):
    """A run in which every key was listed by every step that can see it."""

    steps = []
    for name in STEP_NAMES:
        seen = [key for key in keys if name in _STEPS_FOR_CODE[key[0]]]
        observed = [code for code, steps_ in _STEPS_FOR_CODE.items() if name in steps_]
        steps.append(_step(name, seen, observed))
    return RunSpec(at_us, tuple(steps))


def _quiet_run(at_us, observed_codes=()):
    """A run listing nothing; the steps observing ``observed_codes`` completed."""

    steps = []
    for name in STEP_NAMES:
        observed = [
            code
            for code in observed_codes
            if name in _STEPS_FOR_CODE[code]
        ]
        steps.append(_step(name, (), observed))
    return RunSpec(at_us, tuple(steps))


def _history(days, *runs, initial=()):
    return History(days, tuple(initial), tuple(runs))


def _enumerated_histories() -> list[History]:
    found: list[History] = []
    key = (ZIP, "AAA001")
    for days in WINDOWS:
        window = days * MICROS_PER_DAY
        t0 = BASE_US + 12_345
        # First sighting: age zero, never escalated.
        found.append(_history(days, _seen_run(t0, key)))
        # The boundary: window - 1us, exactly the window, window + 1us.
        for delta in (-1, 0, 1, 2, window):
            found.append(_history(days, _seen_run(t0, key), _seen_run(t0 + window + delta, key)))
        # Sub-day precision: a rounding age would miss a microsecond over.
        found.append(
            _history(days, _seen_run(t0, key), _seen_run(t0 + window + 1, key), _seen_run(t0 + window + 2, key))
        )
        # A reset then a reappearance restarts at day 0.
        found.append(
            _history(
                days,
                _seen_run(t0, key),
                _quiet_run(t0 + window // 2, (ZIP,)),
                _seen_run(t0 + window + 5, key),
                _seen_run(t0 + 2 * window + 4, key),
                _seen_run(t0 + 2 * window + 6, key),
            )
        )
        # Pitfall 4: the observer never completed, so the clock is carried.
        found.append(
            _history(
                days,
                _seen_run(t0, key),
                _quiet_run(t0 + window + 1),
                _quiet_run(t0 + window + 2),
                _quiet_run(t0 + window + 3),
                _seen_run(t0 + window + 4, key),
            )
        )
        # The wrong observer: the scan observer does not reset an order key,
        # and the order observers do not reset the scan key.
        found.append(
            _history(
                days,
                _seen_run(t0, key, (MAIL, None)),
                _quiet_run(t0 + 1, (MAIL,)),
                _seen_run(t0 + window + 1, key),
                _quiet_run(t0 + window + 2, (ZIP,)),
                _seen_run(t0 + window + 3, (MAIL, None)),
            )
        )
        # The scan-level key has its own clock and its own escalation.
        found.append(
            _history(days, _seen_run(t0, (MAIL, None)), _seen_run(t0 + window + 1, (MAIL, None)))
        )
        # Only a condition seen this run can escalate.
        found.append(
            _history(
                days,
                _seen_run(t0, key),
                _quiet_run(t0 + 3 * window),
                _quiet_run(t0 + 4 * window),
            )
        )
        # Two keys, one a day older than the other.
        found.append(
            _history(
                days,
                _seen_run(t0, (ZIP, "AAA001")),
                _seen_run(t0 + window // 2, (ZIP, "AAA001"), (ZIP, "BBB002")),
                _seen_run(t0 + window + 1, (ZIP, "AAA001"), (ZIP, "BBB002")),
                _seen_run(t0 + window // 2 + window + 1, (ZIP, "AAA001"), (ZIP, "BBB002")),
            )
        )
        # A first-seen time in the future is an age of zero (clock skew).
        found.append(
            _history(
                days,
                _seen_run(t0, key),
                initial=(((ZIP, "AAA001"), t0 + 10 * window),),
            )
        )
        found.append(
            _history(
                days,
                _seen_run(t0, key),
                _seen_run(t0 + 11 * window, key),
                initial=(((ZIP, "AAA001"), t0 + 10 * window),),
            )
        )
        # A carried state from before the run, one old enough to escalate.
        found.append(
            _history(
                days,
                _seen_run(t0, key),
                initial=(((ZIP, "AAA001"), t0 - window - 1),),
            )
        )
        found.append(
            _history(
                days,
                _seen_run(t0, key),
                initial=(((ZIP, "AAA001"), t0 - window),),
            )
        )
    return found


def _fuzz_history(rng: random.Random) -> History:
    days = rng.choice(WINDOWS)
    window = days * MICROS_PER_DAY
    run_count = rng.randint(2, 12)
    pool = rng.sample(ORDER_IDS, rng.randint(1, len(ORDER_IDS)))
    keys = [(ZIP, order_id) for order_id in pool] + [(MAIL, None)]
    start = BASE_US + rng.randrange(0, 10**12)
    initial = ()
    if rng.random() < 0.15:
        initial = tuple(
            (key, start + rng.randint(-2 * window, 2 * window))
            for key in rng.sample(keys, rng.randint(1, len(keys)))
        )
    times = [start]
    for _ in range(run_count - 1):
        roll = rng.random()
        last = times[-1]
        if roll < 0.35:
            # The boundary against an earlier run: -1, 0 or +1 microsecond.
            candidate = rng.choice(times) + window + rng.choice((-1, 0, 1))
            times.append(max(candidate, last + rng.randint(0, 2)))
        elif roll < 0.5:
            times.append(last + window)
        elif roll < 0.6:
            times.append(last + rng.randint(0, 2))
        else:
            times.append(last + rng.randint(1, window * 3 // 2))
    runs = []
    for at_us in times:
        observed = {code for code in (ZIP, MAIL) if rng.random() < 0.7}
        seen = set()
        for key in keys:
            if key[0] in observed:
                if rng.random() < 0.5:
                    seen.add(key)
            elif rng.random() < 0.03:
                seen.add(key)  # listed although its code was not observed
        steps = {name: [set(), set()] for name in STEP_NAMES}
        for code in observed | {key[0] for key in seen}:
            owners = list(_STEPS_FOR_CODE[code])
            chosen = [name for name in owners if rng.random() < 0.6] or [rng.choice(owners)]
            if code in observed:
                for name in chosen:
                    steps[name][1].add(code)
            for key in seen:
                if key[0] == code:
                    for name in chosen:
                        steps[name][0].add(key)
        runs.append(
            RunSpec(
                at_us,
                tuple(_step(name, steps[name][0], steps[name][1]) for name in STEP_NAMES),
            )
        )
    return History(days, initial, tuple(runs))


def _fuzz_histories(seed: int, count: int) -> list[History]:
    rng = random.Random(seed)
    return [_fuzz_history(rng) for _ in range(count)]


def _all_histories() -> list[History]:
    return _enumerated_histories() + _fuzz_histories(SEED, HISTORY_COUNT)


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


class _AgreementAssertions:
    def _assert_agreement(self, histories, advance_fn=advance_standing):
        total: Counter = Counter()
        first_bad = None
        for history in histories:
            counts = _compare(history, advance_fn)
            if counts and first_bad is None:
                first_bad = history
            total.update(counts)
        self.assertEqual(0, total["missed_escalation"], f"missed escalation: {first_bad}")
        self.assertEqual(0, total["spurious_escalation"], f"spurious escalation: {first_bad}")
        self.assertEqual(0, total["state_mismatch"], f"state mismatch: {first_bad}")
        self.assertEqual(0, total["clock_mismatch"], f"clock mismatch: {first_bad}")


class EnumeratedBoundaryTest(_AgreementAssertions, unittest.TestCase):
    def test_every_enumerated_boundary_history_agrees(self):
        histories = _enumerated_histories()

        self._assert_agreement(histories)
        self.assertGreaterEqual(len(histories), 40)

    def test_the_oracle_itself_knows_the_boundary(self):
        # A sanity check of the oracle against the plain statement of D-197.
        for days in WINDOWS:
            window = days * MICROS_PER_DAY
            for delta, escalates in ((-1, False), (0, False), (1, True)):
                history = _history(
                    days,
                    _seen_run(BASE_US, (ZIP, "AAA001")),
                    _seen_run(BASE_US + window + delta, (ZIP, "AAA001")),
                )
                escalated = _oracle_replay(history)[1][2]
                self.assertEqual(escalates, bool(escalated), (days, delta))

    def test_the_oracle_carries_through_unobserved_runs_and_resets_on_observed(self):
        key = (ZIP, "AAA001")
        history = _history(
            7,
            _seen_run(BASE_US, key),
            _quiet_run(BASE_US + 1),
            _quiet_run(BASE_US + 2, (ZIP,)),
            _seen_run(BASE_US + 3, key),
        )

        replay = _oracle_replay(history)

        self.assertEqual({key: BASE_US}, replay[1][0])
        self.assertEqual({}, replay[2][0])
        self.assertEqual({key: BASE_US + 3}, replay[3][0])


class FuzzAgreementTest(_AgreementAssertions, unittest.TestCase):
    def test_seeded_histories_agree_with_zero_missed_escalations(self):
        histories = _fuzz_histories(SEED, HISTORY_COUNT)

        self._assert_agreement(histories)

    def test_the_fuzz_exercises_every_branch_of_the_oracle(self):
        actions: Counter = Counter()
        escalations = 0
        boundary_hits = 0
        for history in _fuzz_histories(SEED, HISTORY_COUNT):
            window = history.escalation_days * MICROS_PER_DAY
            known = {key for key, _ in history.initial}
            for run, (state, clocks, escalated) in zip(
                history.runs, _oracle_replay(history)
            ):
                seen = set()
                observed = set()
                for spec in run.steps:
                    seen |= set(spec.seen)
                    observed |= set(spec.observed)
                for key in known | seen:
                    actions[(key in known, key in seen, key[0] in observed)] += 1
                escalations += len(escalated)
                boundary_hits += sum(
                    1
                    for key, first in clocks.items()
                    if abs(run.at_us - first - window) <= 1
                )
                known = set(state)
        self.assertEqual(set(_oracle_action_keys()), set(actions))
        for key in _oracle_action_keys():
            self.assertGreater(actions[key], 20, key)
        self.assertGreater(escalations, 500)
        self.assertGreater(boundary_hits, 300)

    def test_the_same_seed_gives_the_same_histories_and_another_seed_does_not(self):
        self.assertEqual(_fuzz_histories(SEED, 200), _fuzz_histories(SEED, 200))
        self.assertNotEqual(_fuzz_histories(SEED, 200), _fuzz_histories(SEED + 1, 200))

    def test_the_fuzz_is_deterministic_in_its_counts(self):
        self.assertEqual(
            _disagreement_counts(advance_standing), _disagreement_counts(advance_standing)
        )
        self.assertEqual(
            {
                "missed_escalation": 0,
                "spurious_escalation": 0,
                "state_mismatch": 0,
                "clock_mismatch": 0,
            },
            _disagreement_counts(advance_standing),
        )


def _oracle_action_keys():
    return [key for key, action in _ORACLE_ACTION.items() if action != "nothing"]


class DirectBehaviourTest(unittest.TestCase):
    """Plain statements of the contract against the real function."""

    NOW = datetime(2026, 12, 4, 1, 2, 3, 456789, tzinfo=timezone.utc)

    def _result(self, step, keys=(), observed=()):
        return StepResult(
            step=step,
            outcome="standing" if keys else "ok",
            failure_codes=(),
            failed_order_ids=(),
            standing=tuple(StandingKey(code, order_id) for code, order_id in keys),
            skip_codes=(),
            observed=frozenset(observed),
            report_directory=None,
        )

    def test_a_new_key_starts_at_now_and_is_never_escalated(self):
        advance = advance_standing(
            {}, [self._result("batch", [(ZIP, "AAA001")], [ZIP])], now=self.NOW, escalation_days=1
        )

        self.assertEqual({(ZIP, "AAA001"): self.NOW}, advance.state)
        self.assertEqual({(ZIP, "AAA001"): self.NOW}, advance.first_seen)
        self.assertEqual((), advance.escalated)

    def test_the_inputs_are_not_mutated(self):
        previous = {(ZIP, "AAA001"): self.NOW - timedelta(days=30)}
        snapshot = dict(previous)

        advance_standing(
            previous, [self._result("batch", [], [ZIP])], now=self.NOW, escalation_days=7
        )

        self.assertEqual(snapshot, previous)

    def test_escalated_keys_are_sorted_standing_keys(self):
        old = self.NOW - timedelta(days=30)
        previous = {
            (ZIP, "ZZZ001"): old,
            (MAIL, None): old,
            (ZIP, "AAA001"): old,
        }
        advance = advance_standing(
            previous,
            [
                self._result(
                    "completion",
                    [(ZIP, "ZZZ001"), (MAIL, None), (ZIP, "AAA001")],
                    [ZIP, MAIL],
                )
            ],
            now=self.NOW,
            escalation_days=7,
        )

        self.assertEqual(
            (
                StandingKey(ZIP, "AAA001"),
                StandingKey(ZIP, "ZZZ001"),
                StandingKey(MAIL, None),
            ),
            advance.escalated,
        )

    def test_a_key_listed_by_two_steps_is_one_clock(self):
        advance = advance_standing(
            {},
            [
                self._result("batch", [(ZIP, "AAA001")], [ZIP]),
                self._result("completion", [(ZIP, "AAA001")], [ZIP, MAIL]),
            ],
            now=self.NOW,
            escalation_days=7,
        )

        self.assertEqual(1, len(advance.state))

    def test_a_hard_step_still_keeps_the_clock_of_what_it_listed(self):
        previous = {(ZIP, "AAA001"): self.NOW - timedelta(days=3)}
        hard = StepResult(
            step="batch",
            outcome="failed",
            failure_codes=("held_for_review",),
            failed_order_ids=("BBB002",),
            standing=(StandingKey(ZIP, "AAA001"),),
            skip_codes=(),
            observed=frozenset({ZIP}),
            report_directory=None,
        )

        advance = advance_standing(previous, [hard], now=self.NOW, escalation_days=7)

        self.assertEqual(previous, advance.state)

    def test_no_results_carry_every_clock(self):
        previous = {(ZIP, "AAA001"): self.NOW - timedelta(days=100)}

        advance = advance_standing(previous, [], now=self.NOW, escalation_days=7)

        self.assertEqual(previous, advance.state)
        self.assertEqual({}, advance.first_seen)
        self.assertEqual((), advance.escalated)


class ImportIndependenceTest(unittest.TestCase):
    ALLOWED_SCHEDULED_IMPORTS = {"advance_standing", "StandingKey", "StepResult"}
    FORBIDDEN_NAMES = frozenset(
        {
            "read_standing",
            "write_standing",
            "scheduled_state",
            "STANDING_FILE_NAME",
            "StandingAdvance",
            "StandingStateInvalid",
            "run_cycle",
            "aggregate",
            "classify_step",
            "STEPS",
        }
    )

    def setUp(self):
        source = Path(__file__).read_text(encoding="utf-8")
        self.tree = ast.parse(source, filename=str(Path(__file__)))

    def _imported_from(self, module):
        names = set()
        for node in ast.walk(self.tree):
            if isinstance(node, ast.ImportFrom) and node.module == module:
                names.update(alias.name for alias in node.names)
        return names

    def test_only_the_function_under_test_and_the_two_types_come_from_scheduled(self):
        self.assertEqual(
            self.ALLOWED_SCHEDULED_IMPORTS,
            self._imported_from("vicmap_acquire.scheduled"),
            "test_scheduled_standing_differential.py imports only advance_standing, "
            "StandingKey and StepResult from vicmap_acquire.scheduled.",
        )

    def test_no_other_vicmap_acquire_module_is_imported(self):
        for node in ast.walk(self.tree):
            if isinstance(node, ast.ImportFrom):
                module = node.module or ""
                if module.startswith("vicmap_acquire"):
                    self.assertEqual("vicmap_acquire.scheduled", module)
                self.assertNotEqual("vicmap_acquire", module)
            if isinstance(node, ast.Import):
                for alias in node.names:
                    self.assertFalse(alias.name.startswith("vicmap_acquire"))

    def test_the_oracle_never_names_the_code_under_test_or_its_tables(self):
        oracle_functions = [
            node
            for node in ast.walk(self.tree)
            if isinstance(node, ast.FunctionDef) and node.name.startswith("_oracle_")
        ]
        self.assertTrue(oracle_functions)
        for function in oracle_functions:
            for node in ast.walk(function):
                if isinstance(node, ast.Name):
                    self.assertNotIn(node.id, self.FORBIDDEN_NAMES)
                    self.assertNotIn(node.id, {"advance_standing", "StandingKey", "StepResult"})
                    self.assertNotIn(node.id, {"datetime", "timedelta"})
                if isinstance(node, ast.Attribute):
                    self.assertNotIn(node.attr, self.FORBIDDEN_NAMES)
                    self.assertFalse(
                        isinstance(node.value, ast.Name)
                        and node.value.id in ("scheduled", "scheduled_state", "evidence")
                    )

    def test_the_oracle_table_is_a_closed_literal(self):
        self.assertEqual(8, len(_ORACLE_ACTION))
        self.assertEqual(
            {"nothing", "start", "keep", "reset", "carry"}, set(_ORACLE_ACTION.values())
        )


if __name__ == "__main__":
    unittest.main()
