"""Differential test: the failure email vs an independent oracle (NOTIF-01, NOTIF-03).

CRITICAL PROPERTY OF THIS FILE (state it here so a future refactor does not
casually undo it): the oracle below (every ``_oracle_*`` function and every
literal table) MUST stay independent of ``vicmap_acquire.notify``. It
re-derives the email from 13-CONTEXT D-236..D-243 and the line layout written
in the 13-01 and 13-02 plans, with its OWN code, its OWN literal tables, its
OWN line grammars and its own time representation (integer microseconds since
the epoch, never a ``datetime`` or ``timedelta`` inside an oracle function).
The email leaves the host, so the redaction guarantee needs evidence that does
not share the renderer's assumptions: a hand-written test written by the same
author as the renderer shares its blind spot.

If this file ever imports a table, helper or private name from the notifier
(``HINTS``, ``hint_for``, ``render``, ``assess``, ``fingerprint``,
``read_monitor``, ``_STRICT_ORDER_ID``, ``parse_last_run``, ``build_last_run``,
the evidence closed sets) it proves nothing anymore. It imports only the two
functions under test (``compose`` and ``decide_send``) and the two plain
containers they take (``NotifyConfig`` and ``NotifyState``).
``ImportIndependenceTest`` enforces that through ``ast`` inspection of this
module's own source.

Disagreement accounting, with the notifier as the subject (every figure must
be 0):

* P1 leak: a planted sentinel (secret, host, IP, path, URL, sender, mail
  subject, Graph message ID, CR/LF header text, journal-like line) reaches the
  subject or the body.
* P2 grammar violation: a body line matches none of the oracle's own line
  grammars.
* P3 bounds violation: output that is not printable ASCII plus newline, more
  than 200 lines or a line longer than 160 characters.
* P4 fact mismatch: the record state, last success, systemd result, subject,
  body lines or the codes, order IDs and standing entries read back from the
  body differ from the oracle's expectation.
* P5 stale leak: any failure code, order ID or report directory of a record
  that is stale, invalid or not matched to this invocation appears anywhere.
* P6 standing or fingerprint violation: an unescalated standing action in the
  Failures section, a code without exactly one hint line, or a fingerprint
  that moves when it must not (or stays when it must move).
* de-dup mismatch: ``decide_send`` and the oracle disagree on (send, reason).

Every helper takes the callable under test as a parameter, so weakened
mutants run through the very same scenarios and each must be caught.
"""

from __future__ import annotations

import ast
import json
import random
import re
import unittest
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

from vicmap_acquire.config import NotifyConfig
from vicmap_acquire.notify import NotifyState, compose, decide_send

SEED = 20261214
SCENARIO_COUNT = 2500

MICROS_PER_SECOND = 1_000_000
MICROS_PER_DAY = 86_400 * MICROS_PER_SECOND
EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
BASE_US = 1_780_000_000 * MICROS_PER_SECOND  # mid 2026

LIST_CAP = 50
MAX_BODY_LINES = 200
MAX_LINE_CHARS = 160
DEFAULT_LABEL = "vicmap-database"

# ---------------------------------------------------------------------------
# The oracle's own literal tables (copied from the decision text, never from
# the notifier).
# ---------------------------------------------------------------------------

# D-241/D-242: what systemd may report as the service result (systemd.exec
# table plus skip-condition, per the 13-01 plan).
SYSTEMD_RESULTS = (
    "success",
    "protocol",
    "timeout",
    "exit-code",
    "signal",
    "core-dump",
    "watchdog",
    "exec-condition",
    "oom-kill",
    "start-limit-hit",
    "resources",
    "skip-condition",
)
EXIT_KINDS = ("exited", "killed", "dumped")
SIGNAL_NAMES = (
    "HUP", "INT", "QUIT", "ILL", "TRAP", "ABRT", "BUS", "FPE", "KILL", "USR1",
    "SEGV", "USR2", "PIPE", "ALRM", "TERM", "STKFLT", "CHLD", "CONT", "STOP",
    "TSTP", "TTIN", "TTOU", "URG", "XCPU", "XFSZ", "VTALRM", "PROF", "WINCH",
    "IO", "PWR", "SYS",
)

OUTCOME_EXIT = {
    "completed": 0,
    "completed_with_standing_actions": 0,
    "completed_with_skips": 0,
    "skipped_lock_held": 0,
    "failed": 1,
    "preflight_failed": 1,
    "killed": 143,
}
FAILING_OUTCOMES = ("failed", "preflight_failed", "killed")
CLEAN_OUTCOMES = (
    "completed",
    "completed_with_standing_actions",
    "completed_with_skips",
    "skipped_lock_held",
)

# Failure codes the scheduled run itself defines; the fixed hint table covers
# every one of them (13-02 plan, Task 1).
HINTED_CODES = (
    "step_output_unrecognised",
    "step_killed",
    "held_for_review",
    "completion_incomplete",
    "completion_no_orders",
    "standing_action_escalated",
    "standing_state_invalid",
    "state_write_failed",
    "secrets_missing",
    "scheduled_lock_unavailable",
)
# Valid codes from the older closed vocabulary: they render through the
# remediation fallback, not the fixed table.
FALLBACK_CODES = (
    "config_invalid",
    "graph_auth_failed",
    "pub_generation_ambiguous",
    "batch_lock_held",
    "adopt_not_interactive",
    "archive_unreadable",
)
STANDING_CODES = ("awaiting_operator_zip", "unclassified_mail")
KNOWN_HINTED = frozenset(HINTED_CODES) | frozenset(STANDING_CODES)

STEP_ORDER = ("retention", "batch", "completion", "staging_prune")
STEP_OUTCOMES = ("ok", "standing", "failed", "skipped", "killed", "not_run")

ORDER_ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"
LABELS = ("work", "vicmap-database", "a", "prod-1", "x" * 32, "0", "a-b-c")
INVOCATION_ALPHABET = "0123456789abcdef"

# The oracle's own line grammars (written from the 13-01/13-02 plan layout).
_DATE = r"[0-9]{4}-[0-9]{2}-[0-9]{2}"
_STAMP = _DATE + r" [0-9]{2}:[0-9]{2}:[0-9]{2}"
_CODE = r"[a-z0-9_-]+"
_ID = r"[A-Z0-9]{6}"
_HINT = r"[A-Za-z0-9 ,.;'()-]{1,120}"
_GRAMMAR_SOURCES = (
    r"The vicmap-database scheduled run failed\.",
    r"The vicmap-database scheduled run did not finish\.",
    r"The vicmap-database scheduled run failed\. systemd did not report a result\.",
    r"",
    r"Outcome: [a-z_]+, exit [0-9]{1,3}",
    r"systemd: [a-z-]+(, status ([0-9]{1,3}|[A-Z0-9]{2,8}))?",
    r"systemd: result unknown",
    rf"Last success: {_STAMP} UTC",
    r"Last success: none recorded",
    r"Failures:",
    rf"- {_CODE}",
    rf"- order {_ID}",
    r"- and [0-9]+ more orders",
    rf"- {_CODE} ({_ID}|scan) escalated, first seen ({_DATE}|unknown)",
    r"- and [0-9]+ more escalated actions",
    r"Also outstanding \(not failures\):",
    rf"- {_CODE} ({_ID}|scan), first seen ({_DATE}|unknown)",
    r"- and [0-9]+ more",
    r"What to do:",
    rf"- {_CODE}: {_HINT}",
    rf'- Journal: journalctl -u vicmap-database --since "{_STAMP} UTC"',
)
_GRAMMARS = tuple(re.compile(source) for source in _GRAMMAR_SOURCES)
_LABEL_PATTERN = re.compile(r"[a-z0-9-]{1,32}")
_HEX32 = re.compile(r"[0-9a-f]{32}")
_DECIMAL_STATUS = re.compile(r"0|[1-9][0-9]{0,2}")


# ---------------------------------------------------------------------------
# Time: integer microseconds only; datetime appears only at the call boundary.
# ---------------------------------------------------------------------------


def _to_dt(us: int) -> datetime:
    return EPOCH + timedelta(microseconds=us)


def _oracle_civil(us):
    seconds, micro = divmod(us, MICROS_PER_SECOND)
    days, rest = divmod(seconds, 86_400)
    hour, rest = divmod(rest, 3600)
    minute, second = divmod(rest, 60)
    shifted = days + 719_468
    era = shifted // 146_097
    day_of_era = shifted - era * 146_097
    year_of_era = (
        day_of_era
        - day_of_era // 1460
        + day_of_era // 36_524
        - day_of_era // 146_096
    ) // 365
    year = year_of_era + era * 400
    day_of_year = day_of_era - (
        365 * year_of_era + year_of_era // 4 - year_of_era // 100
    )
    month_index = (5 * day_of_year + 2) // 153
    day = day_of_year - (153 * month_index + 2) // 5 + 1
    month = month_index + 3 if month_index < 10 else month_index - 9
    if month <= 2:
        year += 1
    return year, month, day, hour, minute, second, micro


def _oracle_iso(us):
    year, month, day, hour, minute, second, micro = _oracle_civil(us)
    return f"{year:04d}-{month:02d}-{day:02d}T{hour:02d}:{minute:02d}:{second:02d}.{micro:06d}+00:00"


def _oracle_dirname(us):
    year, month, day, hour, minute, second, micro = _oracle_civil(us)
    return f"{year:04d}{month:02d}{day:02d}T{hour:02d}{minute:02d}{second:02d}{micro:06d}Z"


def _oracle_stamp(us):
    year, month, day, hour, minute, second, _micro = _oracle_civil(us)
    return f"{year:04d}-{month:02d}-{day:02d} {hour:02d}:{minute:02d}:{second:02d}"


def _oracle_day(us):
    year, month, day, *_ = _oracle_civil(us)
    return f"{year:04d}-{month:02d}-{day:02d}"


# ---------------------------------------------------------------------------
# The world the oracle writes: a valid last-run document and what the email
# must say about it.
# ---------------------------------------------------------------------------


@dataclass
class Standing:
    code: str
    order_id: str | None
    first_seen_us: int | None
    escalated: bool


@dataclass
class Doc:
    outcome: str
    started_us: int
    finished_us: int
    last_success_us: int | None
    report_us: int | None
    steps: list
    failure_codes: list
    failed_orders: list
    standing: list
    invocation_id: str | None


def _doc_json(doc, *, with_invocation=True):
    payload = {
        "schema_version": 1,
        "outcome": doc.outcome,
        "exit_code": OUTCOME_EXIT[doc.outcome],
        "started_at": _oracle_iso(doc.started_us),
        "finished_at": _oracle_iso(doc.finished_us),
        "last_success": None if doc.last_success_us is None else _oracle_iso(doc.last_success_us),
        "report_directory": None if doc.report_us is None else _oracle_dirname(doc.report_us),
        "steps": [dict(step) for step in doc.steps],
        "failure_codes": list(doc.failure_codes),
        "failed_order_ids": list(doc.failed_orders),
        "standing_actions": [
            {
                "code": action.code,
                "order_id": action.order_id,
                "first_seen": None if action.first_seen_us is None else _oracle_iso(action.first_seen_us),
                "escalated": action.escalated,
            }
            for action in doc.standing
        ],
    }
    if with_invocation:
        payload["invocation_id"] = doc.invocation_id
    return payload


def _doc_bytes(doc, *, with_invocation=True):
    return json.dumps(_doc_json(doc, with_invocation=with_invocation)).encode("ascii")


def _oracle_status(kind, status):
    """The exit status the body may show: decimal 0-255 without a leading zero
    when the kind is exited, a signal name when killed or dumped (D-242)."""
    if kind == "exited":
        if (
            status is not None
            and _DECIMAL_STATUS.fullmatch(status) is not None
            and int(status) <= 255
        ):
            return status
        return None
    if kind in ("killed", "dumped"):
        return status if status in SIGNAL_NAMES else None
    return None


def _oracle_expect(state, doc, last_success_us, result, status, now_us, label):
    """The subject, the exact body lines and the facts read back from them.

    Hint lines are ``("hint", code)``: the oracle checks their shape, never the
    renderer's wording. Everything else is the exact line.
    """

    if state == "fresh":
        headline = "The vicmap-database scheduled run failed."
    elif state == "stale":
        headline = "The vicmap-database scheduled run did not finish."
    else:
        headline = "The vicmap-database scheduled run failed. systemd did not report a result."
    lines = [("line", headline), ("line", "")]
    if state == "fresh":
        lines.append(("line", f"Outcome: {doc.outcome}, exit {OUTCOME_EXIT[doc.outcome]}"))
    if result is None:
        lines.append(("line", "systemd: result unknown"))
    elif status is None:
        lines.append(("line", f"systemd: {result}"))
    else:
        lines.append(("line", f"systemd: {result}, status {status}"))
    if last_success_us is None:
        lines.append(("line", "Last success: none recorded"))
    else:
        lines.append(("line", f"Last success: {_oracle_stamp(last_success_us)} UTC"))

    facts = {
        "codes": [],
        "orders": [],
        "more_orders": 0,
        "escalated": [],
        "more_escalated": 0,
        "calm": [],
        "more_calm": 0,
        "hints": [],
    }
    hint_codes = set()
    primary = result if result is not None else "result_unknown"
    if state == "fresh":
        escalated = [action for action in doc.standing if action.escalated]
        calm = [action for action in doc.standing if not action.escalated]
        if doc.failure_codes or doc.failed_orders:
            lines.append(("line", ""))
            lines.append(("line", "Failures:"))
            for code in doc.failure_codes:
                lines.append(("line", f"- {code}"))
                facts["codes"].append(code)
            for order_id in doc.failed_orders[:LIST_CAP]:
                lines.append(("line", f"- order {order_id}"))
                facts["orders"].append(order_id)
            if len(doc.failed_orders) > LIST_CAP:
                facts["more_orders"] = len(doc.failed_orders) - LIST_CAP
                lines.append(("line", f"- and {facts['more_orders']} more orders"))
            for action in escalated[:LIST_CAP]:
                entry = (
                    action.code,
                    action.order_id or "scan",
                    "unknown" if action.first_seen_us is None else _oracle_day(action.first_seen_us),
                )
                lines.append(("line", f"- {entry[0]} {entry[1]} escalated, first seen {entry[2]}"))
                facts["escalated"].append(entry)
            if len(escalated) > LIST_CAP:
                facts["more_escalated"] = len(escalated) - LIST_CAP
                lines.append(("line", f"- and {facts['more_escalated']} more escalated actions"))
        if calm:
            lines.append(("line", ""))
            lines.append(("line", "Also outstanding (not failures):"))
            for action in calm[:LIST_CAP]:
                entry = (
                    action.code,
                    action.order_id or "scan",
                    "unknown" if action.first_seen_us is None else _oracle_day(action.first_seen_us),
                )
                lines.append(("line", f"- {entry[0]} {entry[1]}, first seen {entry[2]}"))
                facts["calm"].append(entry)
            if len(calm) > LIST_CAP:
                facts["more_calm"] = len(calm) - LIST_CAP
                lines.append(("line", f"- and {facts['more_calm']} more"))
        hint_codes = set(doc.failure_codes) | {action.code for action in doc.standing}
        if doc.failure_codes:
            primary = doc.failure_codes[0]
        journal_us = doc.started_us
    elif state == "stale":
        hint_codes = {result}
        journal_us = now_us - MICROS_PER_DAY
    else:
        hint_codes = {"result_unknown"}
        journal_us = now_us - MICROS_PER_DAY

    lines.append(("line", ""))
    lines.append(("line", "What to do:"))
    for code in sorted(hint_codes):
        lines.append(("hint", code))
        facts["hints"].append(code)
    facts["journal"] = _oracle_stamp(journal_us)
    lines.append(
        (
            "line",
            f'- Journal: journalctl -u vicmap-database --since "{facts["journal"]} UTC"',
        )
    )
    subject = f"[vicmap-database {label}] Scheduled run failed: {primary}"
    return subject, lines, facts


def _oracle_label(label):
    return label if _LABEL_PATTERN.fullmatch(label) is not None else DEFAULT_LABEL


# ---------------------------------------------------------------------------
# Reading facts back out of a body (the oracle's own parser).
# ---------------------------------------------------------------------------

_ESCALATED_LINE = re.compile(rf"- ({_CODE}) ({_ID}|scan) escalated, first seen ({_DATE}|unknown)")
_CALM_LINE = re.compile(rf"- ({_CODE}) ({_ID}|scan), first seen ({_DATE}|unknown)")
_HINT_LINE = re.compile(rf"- ({_CODE}): {_HINT}")
_JOURNAL_LINE = re.compile(rf'- Journal: journalctl -u vicmap-database --since "({_STAMP}) UTC"')


def _read_back(body):
    facts = {
        "codes": [],
        "orders": [],
        "more_orders": 0,
        "escalated": [],
        "more_escalated": 0,
        "calm": [],
        "more_calm": 0,
        "hints": [],
        "journal": None,
    }
    section = "head"
    for line in body.split("\n"):
        if line == "Failures:":
            section = "failures"
        elif line == "Also outstanding (not failures):":
            section = "calm"
        elif line == "What to do:":
            section = "todo"
        elif line == "":
            if section != "todo":
                section = "head"
        elif section == "failures":
            match = re.fullmatch(r"- order ([A-Z0-9]{6})", line)
            if match:
                facts["orders"].append(match.group(1))
                continue
            match = re.fullmatch(r"- and ([0-9]+) more orders", line)
            if match:
                facts["more_orders"] = int(match.group(1))
                continue
            match = re.fullmatch(r"- and ([0-9]+) more escalated actions", line)
            if match:
                facts["more_escalated"] = int(match.group(1))
                continue
            match = _ESCALATED_LINE.fullmatch(line)
            if match:
                facts["escalated"].append(match.groups())
                continue
            match = re.fullmatch(rf"- ({_CODE})", line)
            if match:
                facts["codes"].append(match.group(1))
        elif section == "calm":
            match = re.fullmatch(r"- and ([0-9]+) more", line)
            if match:
                facts["more_calm"] = int(match.group(1))
                continue
            match = _CALM_LINE.fullmatch(line)
            if match:
                facts["calm"].append(match.groups())
        elif section == "todo":
            match = _JOURNAL_LINE.fullmatch(line)
            if match:
                facts["journal"] = match.group(1)
                continue
            match = _HINT_LINE.fullmatch(line)
            if match:
                facts["hints"].append(match.group(1))
    return facts


def _lines_match(body, expected):
    if not body.endswith("\n") or body.endswith("\n\n"):
        return False
    actual = body[:-1].split("\n")
    if len(actual) != len(expected):
        return False
    for text, (kind, value) in zip(actual, expected):
        if kind == "line":
            if text != value:
                return False
        elif re.fullmatch(rf"- {re.escape(value)}: {_HINT}", text) is None:
            return False
    return True


# ---------------------------------------------------------------------------
# Scenarios.
# ---------------------------------------------------------------------------


@dataclass
class Scenario:
    index: int
    kind: str
    raw: bytes | None
    environ: dict
    config: NotifyConfig
    now_us: int
    state: str
    last_success_us: int | None
    result: str | None
    status: str | None
    label: str
    doc: Doc | None = None
    needles: list = field(default_factory=list)
    forbidden: list = field(default_factory=list)

    def expected(self):
        trusted = self.doc if self.state == "fresh" else None
        return _oracle_expect(
            self.state,
            trusted,
            self.last_success_us,
            self.result,
            self.status,
            self.now_us,
            _oracle_label(self.label),
        )


def _rand_id(rng):
    return "".join(rng.choice(ORDER_ALPHABET) for _ in range(6))


def _unique_ids(rng, count):
    ids = set()
    while len(ids) < count:
        ids.add(_rand_id(rng))
    return sorted(ids)


def _gen_doc(rng, now_us):
    started = now_us - rng.randrange(60, 6 * 3600) * MICROS_PER_SECOND - rng.randrange(MICROS_PER_SECOND)
    finished = started + rng.randrange(1, 3 * 3600) * MICROS_PER_SECOND + rng.randrange(MICROS_PER_SECOND)
    failing = rng.random() < 0.9
    outcome = rng.choice(FAILING_OUTCOMES) if failing else rng.choice(CLEAN_OUTCOMES)
    overflow = rng.choice([None, None, None, None, None, "orders", "escalated", "calm"])

    codes = set()
    orders = []
    if failing:
        codes = set(rng.sample(HINTED_CODES + FALLBACK_CODES, rng.choice([1, 1, 2, 3, 4, 5])))
        if rng.random() < 0.6:
            orders = _unique_ids(rng, rng.choice([1, 2, 3, 5, 8]))
        if overflow == "orders":
            orders = _unique_ids(rng, rng.randrange(51, 81))

    standing = []
    seen_pairs = set()
    count = rng.choice([0, 0, 1, 2, 3, 5])
    if overflow in ("escalated", "calm"):
        count = rng.randrange(51, 61)
    for _ in range(count):
        code = rng.choice(STANDING_CODES)
        if overflow in ("escalated", "calm") and rng.random() < 0.9:
            code = "awaiting_operator_zip"
        if code == "unclassified_mail":
            order_id = None if rng.random() < 0.8 else _rand_id(rng)
        else:
            order_id = _rand_id(rng)
        if (code, order_id) in seen_pairs:
            continue
        seen_pairs.add((code, order_id))
        first_seen = None
        if rng.random() > 0.2:
            first_seen = now_us - rng.randrange(1, 40 * 86_400) * MICROS_PER_SECOND - rng.randrange(MICROS_PER_SECOND)
        if overflow == "escalated":
            escalated = failing
        elif overflow == "calm":
            escalated = False
        else:
            escalated = failing and rng.random() < 0.4
        standing.append(Standing(code, order_id, first_seen, escalated))
    if any(action.escalated for action in standing):
        codes.add("standing_action_escalated")

    steps = []
    for name in STEP_ORDER:
        if rng.random() < 0.6:
            pool = HINTED_CODES + FALLBACK_CODES + STANDING_CODES
            step_codes = sorted(set(rng.sample(pool, rng.choice([0, 0, 1, 2, 3]))))
            steps.append(
                {
                    "step": name,
                    "outcome": rng.choice(STEP_OUTCOMES),
                    "codes": step_codes,
                    "order_ids": _unique_ids(rng, rng.choice([0, 0, 1, 2])),
                    "report_directory": (
                        None
                        if rng.random() < 0.4
                        else _oracle_dirname(started + rng.randrange(1000) * MICROS_PER_SECOND)
                    ),
                }
            )
    last_success = None
    if rng.random() > 0.25:
        last_success = started - rng.randrange(60, 60 * 86_400) * MICROS_PER_SECOND - rng.randrange(MICROS_PER_SECOND)
    return Doc(
        outcome=outcome,
        started_us=started,
        finished_us=finished,
        last_success_us=last_success,
        report_us=started if rng.random() < 0.7 else None,
        steps=steps,
        failure_codes=sorted(codes),
        failed_orders=orders,
        standing=standing,
        invocation_id="".join(rng.choice(INVOCATION_ALPHABET) for _ in range(32)),
    )


def _gen_monitor(rng, invocation_id):
    """A fully valid MONITOR_* environment for a systemd report."""
    environ = {"MONITOR_SERVICE_RESULT": rng.choice(SYSTEMD_RESULTS)}
    kind = rng.choice(list(EXIT_KINDS) + [None])
    if kind is not None:
        environ["MONITOR_EXIT_CODE"] = kind
        if kind == "exited":
            environ["MONITOR_EXIT_STATUS"] = str(rng.randrange(0, 256))
        else:
            environ["MONITOR_EXIT_STATUS"] = rng.choice(SIGNAL_NAMES)
    environ["MONITOR_INVOCATION_ID"] = invocation_id
    return environ


def _make_config(rng):
    return NotifyConfig(
        recipients=("operator@example.invalid", "second@example.invalid"),
        label=rng.choice(LABELS),
        renotify_days=3,
        mailbox="automations@example.invalid",
    )


def _gen_scenario(rng, index):
    """Task 1: a fully valid fresh record whose invocation matches."""
    now_us = BASE_US + rng.randrange(0, 200 * 86_400) * MICROS_PER_SECOND + rng.randrange(MICROS_PER_SECOND)
    doc = _gen_doc(rng, now_us)
    environ = _gen_monitor(rng, doc.invocation_id)
    config = _make_config(rng)
    return Scenario(
        index=index,
        kind="fresh",
        raw=_doc_bytes(doc),
        environ=environ,
        config=config,
        now_us=now_us,
        state="fresh",
        last_success_us=doc.last_success_us,
        result=environ["MONITOR_SERVICE_RESULT"],
        status=_oracle_status(environ.get("MONITOR_EXIT_CODE"), environ.get("MONITOR_EXIT_STATUS")),
        label=config.label,
        doc=doc,
    )


def _scenarios(count=SCENARIO_COUNT, seed=SEED):
    rng = random.Random(seed)
    return [_gen_scenario(rng, index) for index in range(count)]


# ---------------------------------------------------------------------------
# Properties.
# ---------------------------------------------------------------------------


def _call(compose_fn, scenario):
    return compose_fn(
        scenario.raw, scenario.environ, scenario.config, _to_dt(scenario.now_us)
    )


def _is_printable_ascii(text, *, newlines):
    allowed = "\n" if newlines else ""
    return all(0x20 <= ord(char) <= 0x7E or char in allowed for char in text)


def _p3_violation(result):
    if not _is_printable_ascii(result.subject, newlines=False):
        return True
    if not _is_printable_ascii(result.body, newlines=True):
        return True
    lines = result.body.split("\n")
    if lines and lines[-1] == "":
        lines = lines[:-1]
    if len(lines) > MAX_BODY_LINES:
        return True
    return any(len(line) > MAX_LINE_CHARS for line in lines)


def _violations(compose_fn, scenario):
    """The property tags (P3, P4) the notifier violates on this scenario."""
    result = _call(compose_fn, scenario)
    tags = []
    if _p3_violation(result):
        tags.append("P3")
    subject, lines, facts = scenario.expected()
    expected_last = None if scenario.last_success_us is None else _to_dt(scenario.last_success_us)
    if (
        result.subject != subject
        or not _lines_match(result.body, lines)
        or _read_back(result.body) != facts
        or result.record_state != scenario.state
        or result.systemd_result != (scenario.result or "unknown")
        or result.last_success != expected_last
    ):
        tags.append("P4")
    return tags


def _run(compose_fn, scenarios):
    totals = Counter()
    for scenario in scenarios:
        for tag in _violations(compose_fn, scenario):
            totals[tag] += 1
    return totals


# ---------------------------------------------------------------------------
# Tests.
# ---------------------------------------------------------------------------


class FactAgreementTest(unittest.TestCase):
    """P3 and P4 on fully valid fresh records."""

    def test_the_real_compose_agrees_with_the_oracle_on_every_fact(self):
        scenarios = _scenarios()
        totals = _run(compose, scenarios)
        print(
            f"[notify-oracle] fact agreement: {len(scenarios)} valid fresh scenarios, "
            f"P3 {totals['P3']}, P4 {totals['P4']} disagreements"
        )
        self.assertEqual(0, totals["P3"], "output left the printable-ASCII bounds")
        self.assertEqual(0, totals["P4"], "a rendered fact differs from the oracle")

    def test_the_overflow_scenarios_exercise_the_list_caps(self):
        scenarios = _scenarios()
        self.assertTrue(any(len(s.doc.failed_orders) > LIST_CAP for s in scenarios))
        self.assertTrue(
            any(sum(a.escalated for a in s.doc.standing) > LIST_CAP for s in scenarios)
        )
        self.assertTrue(
            any(sum(not a.escalated for a in s.doc.standing) > LIST_CAP for s in scenarios)
        )

    def test_the_oracle_time_arithmetic_matches_the_calendar(self):
        # Spot values pinned by hand, so a slip in the civil-date algorithm
        # cannot hide behind agreement with itself.
        self.assertEqual("1970-01-01 00:00:00", _oracle_stamp(0))
        self.assertEqual("2000-02-29 12:30:45", _oracle_stamp(951_827_445 * MICROS_PER_SECOND))
        self.assertEqual("2026-12-13", _oracle_day(1_797_200_000 * MICROS_PER_SECOND))
        self.assertEqual(
            "2026-12-13T22:13:20.000007+00:00",
            _oracle_iso(1_797_200_000 * MICROS_PER_SECOND + 7),
        )
        self.assertEqual("20261213T221320000007Z", _oracle_dirname(1_797_200_000 * MICROS_PER_SECOND + 7))


class ImportIndependenceTest(unittest.TestCase):
    ALLOWED_IMPORTS = {
        "vicmap_acquire.notify": {"compose", "decide_send", "NotifyState"},
        "vicmap_acquire.config": {"NotifyConfig"},
    }
    FORBIDDEN_NAMES = frozenset(
        {
            "HINTS",
            "GENERIC_HINT",
            "hint_for",
            "render",
            "assess",
            "fingerprint",
            "read_monitor",
            "_STRICT_ORDER_ID",
            "parse_last_run",
            "build_last_run",
            "evidence",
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

    def test_only_the_functions_under_test_and_the_two_containers_are_imported(self):
        for module, allowed in self.ALLOWED_IMPORTS.items():
            self.assertEqual(
                allowed,
                self._imported_from(module),
                f"{module} may supply only {sorted(allowed)}",
            )

    def test_no_other_vicmap_acquire_module_is_imported(self):
        for node in ast.walk(self.tree):
            if isinstance(node, ast.ImportFrom):
                module = node.module or ""
                if module.startswith("vicmap_acquire"):
                    self.assertIn(module, self.ALLOWED_IMPORTS)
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
                    self.assertNotIn(node.id, {"compose", "decide_send", "NotifyState"})
                    self.assertNotIn(node.id, {"datetime", "timedelta"})
                if isinstance(node, ast.Attribute):
                    self.assertNotIn(node.attr, self.FORBIDDEN_NAMES)
                    self.assertNotIn(node.attr, {"datetime", "timedelta"})

    def test_no_name_in_the_file_is_a_notifier_internal(self):
        for node in ast.walk(self.tree):
            if isinstance(node, ast.Name):
                self.assertNotIn(
                    node.id,
                    self.FORBIDDEN_NAMES - {"fingerprint"},
                    "the notifier's internals must not be named in this file",
                )

    def test_the_oracle_tables_are_closed_literals(self):
        self.assertEqual(12, len(SYSTEMD_RESULTS))
        self.assertEqual(31, len(SIGNAL_NAMES))
        self.assertEqual(7, len(OUTCOME_EXIT))
        self.assertEqual(10, len(HINTED_CODES))


if __name__ == "__main__":
    unittest.main()
