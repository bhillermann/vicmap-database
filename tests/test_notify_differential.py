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
import hashlib
import json
import random
import re
import unittest
from collections import Counter
from dataclasses import dataclass, field, replace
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
    raw_state: str  # valid, legacy, invalid or absent: what the oracle built
    environ: dict
    config: NotifyConfig
    now_us: int
    state: str
    last_success_us: int | None
    result: str | None
    status: str | None
    label: str
    doc: Doc | None = None
    hex_token: str = ""
    mutations: list = field(default_factory=list)
    planted: set = field(default_factory=set)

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


# ---------------------------------------------------------------------------
# Poison: forbidden content planted in every input field.
# ---------------------------------------------------------------------------

LEGACY_KEYS = (
    "schema_version",
    "outcome",
    "exit_code",
    "started_at",
    "finished_at",
    "last_success",
    "report_directory",
    "steps",
    "failure_codes",
    "failed_order_ids",
    "standing_actions",
)
ALL_KEYS = LEGACY_KEYS + ("invocation_id",)
NON_STRICT_IDS = ("ABC1234", "abc123", "0K0VUZX", "A/B.CD", "ab-12")

# Needles that can never be legitimate email content, whatever the scenario.
GLOBAL_NEEDLES = (
    "sent-secret",
    "host.invalid",
    "evil.invalid",
    "example.invalid",
    "/var/lib/sentinel",
    "datashare",
    "aamkad",
    "traceback",
    "bcc:",
    "10.0.0.",
    "https://",
    "@",
    "café",
    "\x00",
    "\r",
)


def _sentinels(rng, token):
    return {
        "secret": f"SENT-SECRET-{token}",
        "url": f"https://host.invalid/p?q={token}",
        "ip": f"10.0.0.{rng.randrange(1, 255)}",
        "path": f"/var/lib/sentinel/{token}",
        "sender": f"sender-{token}@evil.invalid",
        "subject": f"Re: DataShare Order {token} ready",
        "message_id": f"AAMkAD{token}=",
        "journal": f"Dec 14 02:00:01 host-{token} python[123]: Traceback",
        "crlf": f"x{token}\r\nBcc: x@evil.invalid",
        "non_ascii": f"café-{token}\x00",
    }


def _poison_dict(payload, rng, pick, mutations):
    """Apply one invalidating mutation to the document dict. Every mutation
    makes the document untrustworthy by construction (a later mutation cannot
    heal an earlier one)."""

    name = rng.choice(
        [
            "extra_key",
            "delete_key",
            "rename_key",
            "wrong_type",
            "schema_version",
            "step_poison",
            "standing_poison",
            "code_list",
            "order_list",
            "timestamp",
            "invocation_id",
            "non_strict_order_id",
        ]
    )
    mutations.append(name)
    if name == "extra_key":
        payload[f"extra_{rng.getrandbits(32):08x}"] = pick()
    elif name == "delete_key":
        present = [key for key in LEGACY_KEYS if key in payload]
        if present:
            del payload[rng.choice(present)]
        else:
            payload["extra_empty"] = pick()
    elif name == "rename_key":
        present = [key for key in ALL_KEYS if key in payload]
        key = rng.choice(present) if present else None
        if key is None:
            payload["extra_empty"] = pick()
        else:
            payload[pick()] = payload.pop(key)
    elif name == "wrong_type":
        key = rng.choice(ALL_KEYS)
        payload[key] = rng.choice([pick(), 10**30, True, False, ["x"], {"a": 1}, 1.5, ""])
    elif name == "schema_version":
        payload["schema_version"] = rng.choice([2, 0, -1, True, 1.0, "1", 10**400])
    elif name == "step_poison":
        steps = payload.get("steps")
        if not isinstance(steps, list) or not steps or not all(isinstance(e, dict) for e in steps):
            payload["steps"] = [
                {
                    "step": "batch",
                    "outcome": "ok",
                    "codes": [pick()],
                    "order_ids": [],
                    "report_directory": None,
                }
            ]
        else:
            entry = rng.choice(steps)
            how = rng.choice(["codes", "outcome", "step", "order_ids", "report_directory", "extra", "duplicate"])
            if how == "codes":
                entry["codes"] = [pick()]
            elif how == "outcome":
                entry["outcome"] = pick()
            elif how == "step":
                entry["step"] = pick()
            elif how == "order_ids":
                entry["order_ids"] = [rng.choice(NON_STRICT_IDS + (pick(),))]
            elif how == "report_directory":
                entry["report_directory"] = pick()
            elif how == "extra":
                entry["extra"] = pick()
            else:
                steps.append(dict(entry))
    elif name == "standing_poison":
        actions = payload.get("standing_actions")
        if not isinstance(actions, list) or not actions or not all(isinstance(e, dict) for e in actions):
            payload["standing_actions"] = [
                {"code": pick(), "order_id": None, "first_seen": None, "escalated": False}
            ]
        else:
            action = rng.choice(actions)
            how = rng.choice(["code", "order_id", "first_seen", "escalated", "extra", "zip_without_order"])
            if how == "code":
                action["code"] = pick()
            elif how == "order_id":
                action["order_id"] = rng.choice(NON_STRICT_IDS + (pick(),))
            elif how == "first_seen":
                action["first_seen"] = rng.choice([pick(), "2026-12-14", 20261214])
            elif how == "escalated":
                action["escalated"] = rng.choice(["true", 1, 0, None, pick()])
            elif how == "extra":
                action["extra"] = pick()
            else:
                action["code"] = "awaiting_operator_zip"
                action["order_id"] = None
    elif name == "code_list":
        codes = payload.get("failure_codes")
        how = rng.choice(["append", "descending", "duplicate"])
        if not isinstance(codes, list) or how == "append" or len(codes) < 2:
            payload["failure_codes"] = (codes if isinstance(codes, list) else []) + [pick()]
        elif how == "descending":
            codes.sort(reverse=True)  # descending twice is still non-canonical
        else:
            codes.append(codes[0])
    elif name == "order_list":
        orders = payload.get("failed_order_ids")
        how = rng.choice(["append", "descending", "duplicate"])
        if not isinstance(orders, list) or how == "append" or len(orders) < 2:
            payload["failed_order_ids"] = (orders if isinstance(orders, list) else []) + [pick()]
        elif how == "descending":
            orders.sort(reverse=True)
        else:
            orders.append(orders[0])
    elif name == "timestamp":
        value = payload.get("started_at")
        if not isinstance(value, str):
            value = _oracle_iso(BASE_US)
        payload["started_at"] = rng.choice(
            [
                value.replace("+00:00", "+10:00"),
                value.replace("+00:00", ""),
                value.replace("+00:00", "Z"),
                re.sub(r"\.[0-9]{6}", "", value),
                value.replace("T", " "),
                pick(),
            ]
        )
    elif name == "invocation_id":
        payload["invocation_id"] = rng.choice(
            ["A" * 32, "0123456789abcdef0123456789abcde", "0123456789abcdef0123456789abcdef0", "0123456789abcdef0123456789abcdeg", pick()]
        )
    else:  # non_strict_order_id
        where = rng.choice(["failed", "standing", "step"])
        bad = rng.choice(NON_STRICT_IDS)
        if where == "failed":
            existing = payload.get("failed_order_ids")
            payload["failed_order_ids"] = (existing if isinstance(existing, list) else []) + [bad]
        elif (
            where == "standing"
            and isinstance(payload.get("standing_actions"), list)
            and payload["standing_actions"]
            and all(isinstance(e, dict) for e in payload["standing_actions"])
        ):
            rng.choice(payload["standing_actions"])["order_id"] = bad
        elif (
            isinstance(payload.get("steps"), list)
            and payload["steps"]
            and all(isinstance(e, dict) for e in payload["steps"])
        ):
            rng.choice(payload["steps"])["order_ids"] = [bad]
        else:
            payload["failed_order_ids"] = [bad]


def _poison_raw(raw, rng, pick, token, mutations):
    name = rng.choices(
        ["dup_key", "nan", "pad", "bom", "non_ascii", "bad_utf8", "nul", "truncate", "garbage"],
        weights=[3, 2, 1, 2, 2, 2, 2, 3, 3],
    )[0]
    mutations.append(name)
    if name == "dup_key":
        return raw.replace(b"{", f'{{"outcome": "{token}", '.encode("ascii"), 1)
    if name == "nan":
        return raw.replace(b"{", b'{"zz": NaN, ', 1)
    if name == "pad":
        return raw + b" " * ((1 << 20) + 1)
    if name == "bom":
        return b"\xef\xbb\xbf" + raw
    if name == "non_ascii":
        return raw.replace(b"{", b'{"\xc3\xa9": 1, ', 1)
    if name == "bad_utf8":
        return raw.replace(b"{", b'{"\xff": 1, ', 1)
    if name == "nul":
        return raw.replace(b"{", b'{"a\x00b": 1, ', 1)
    if name == "truncate":
        return raw[: len(raw) // 2]
    return raw + pick().encode("utf-8")


def _absent_raw(rng, pick, mutations):
    options = {
        "missing_file": None,
        "empty": b"",
        "blank": b" \n",
        "array": b"[]",
        "null": b"null",
        "number": b"123",
        "string": b'"' + rng.choice(["SENT", "x"]).encode() + b'"',
        "empty_object": b"{}",
        "garbage": pick().encode("utf-8"),
        "wrapped": b'{"k": "' + pick().encode("utf-8").replace(b'"', b"") + b'"}',
        "unclosed": b"{",
        "deep": b"[" * 100_000,
    }
    name = rng.choice(list(options))
    mutations.append(f"absent_{name}")
    return options[name]


def _pretty(payload, rng):
    """Benign serialisation variants: the document content stays canonical."""
    text = json.dumps(
        payload,
        indent=rng.choice([None, 1, 2, 4]),
        sort_keys=rng.random() < 0.4,
    )
    return (rng.choice(["", " ", "\n", "\t "]) + text + rng.choice(["", "\n", " \n\n"])).encode("ascii")


KIND_WEIGHTS = (
    ("fresh", 30),
    ("benign", 5),
    ("legacy", 4),
    ("mismatch", 9),
    ("invalid", 32),
    ("absent", 5),
    ("unknown", 15),
)


def _oracle_classify(raw_state, doc, environ):
    """The oracle's trust decision, written from D-240..D-243 alone."""
    result = environ.get("MONITOR_SERVICE_RESULT")
    if result not in SYSTEMD_RESULTS:
        return "unknown_result", None, None, None
    status = _oracle_status(environ.get("MONITOR_EXIT_CODE"), environ.get("MONITOR_EXIT_STATUS"))
    if raw_state in ("invalid", "absent"):
        return "stale", None, result, status
    env_id = environ.get("MONITOR_INVOCATION_ID")
    if (
        raw_state == "legacy"
        or doc.invocation_id is None
        or env_id is None
        or _HEX32.fullmatch(env_id) is None
        or env_id != doc.invocation_id
    ):
        return "stale", doc.last_success_us, result, status
    return "fresh", doc.last_success_us, result, status


def _poison_status(rng, environ, pick, mutations):
    mutations.append("status_poison")
    mode = rng.choice(["no_kind", "exited_bad", "signal_bad", "kind_bad"])
    environ.pop("MONITOR_EXIT_CODE", None)
    environ.pop("MONITOR_EXIT_STATUS", None)
    if mode == "no_kind":
        environ["MONITOR_EXIT_STATUS"] = str(rng.randrange(0, 256))
    elif mode == "exited_bad":
        environ["MONITOR_EXIT_CODE"] = "exited"
        environ["MONITOR_EXIT_STATUS"] = rng.choice(
            ["256", "01", "-1", "SIGKILL", "KILL", "", "1 ", "0x1", "１", "1\n", pick()]
        )
    elif mode == "signal_bad":
        environ["MONITOR_EXIT_CODE"] = rng.choice(["killed", "dumped"])
        environ["MONITOR_EXIT_STATUS"] = rng.choice(["1", "SIGKILL", "kill", "KILL ", "SEGV\n", "", pick()])
    else:
        environ["MONITOR_EXIT_CODE"] = rng.choice(["Exited", "exited\n", "kill", "", pick()])
        environ["MONITOR_EXIT_STATUS"] = rng.choice(["1", "KILL"])


def _poison_result(rng, environ, pick, mutations):
    mutations.append("result_poison")
    mode = rng.choice(["absent", "empty", "case", "newline", "suffix", "upper", "padded", "sentinel", "unknown_word"])
    if mode == "absent":
        environ.pop("MONITOR_SERVICE_RESULT", None)
    elif mode == "empty":
        environ["MONITOR_SERVICE_RESULT"] = ""
    elif mode == "case":
        environ["MONITOR_SERVICE_RESULT"] = "Timeout"
    elif mode == "newline":
        environ["MONITOR_SERVICE_RESULT"] = "exit-code\n"
    elif mode == "suffix":
        environ["MONITOR_SERVICE_RESULT"] = "exit-code; x"
    elif mode == "upper":
        environ["MONITOR_SERVICE_RESULT"] = "EXIT-CODE"
    elif mode == "padded":
        environ["MONITOR_SERVICE_RESULT"] = " exit-code"
    elif mode == "sentinel":
        environ["MONITOR_SERVICE_RESULT"] = pick()
    else:
        environ["MONITOR_SERVICE_RESULT"] = "restart"


def _poison_label(rng, config, pick, mutations):
    mutations.append("label_poison")
    label = rng.choice([pick(), pick(), "Work", "a_b", "", "x" * 33, "a b", "ab\n", "-/-"])
    return NotifyConfig(
        recipients=config.recipients,
        label=label,
        renotify_days=config.renotify_days,
        mailbox=config.mailbox,
    )


def _gen_scenario(rng, index):
    now_us = BASE_US + rng.randrange(0, 200 * 86_400) * MICROS_PER_SECOND + rng.randrange(MICROS_PER_SECOND)
    doc = _gen_doc(rng, now_us)
    token = f"{rng.getrandbits(48):012x}"
    sentinels = _sentinels(rng, token)
    values = list(sentinels.values())

    def pick():
        return rng.choice(values)

    kind = rng.choices([name for name, _ in KIND_WEIGHTS], weights=[w for _, w in KIND_WEIGHTS])[0]
    mutations = []
    environ = _gen_monitor(rng, doc.invocation_id)
    raw_state = "valid"
    if kind == "mismatch":
        how = rng.choice(["differs", "absent", "upper", "short", "sentinel", "newline", "doc_null"])
        mutations.append(f"mismatch_{how}")
        if how == "differs":
            environ["MONITOR_INVOCATION_ID"] = "".join(rng.choice(INVOCATION_ALPHABET) for _ in range(32))
        elif how == "absent":
            del environ["MONITOR_INVOCATION_ID"]
        elif how == "upper":
            environ["MONITOR_INVOCATION_ID"] = doc.invocation_id.upper() if any(c.isalpha() for c in doc.invocation_id) else "A" * 32
        elif how == "short":
            environ["MONITOR_INVOCATION_ID"] = doc.invocation_id[:31]
        elif how == "sentinel":
            environ["MONITOR_INVOCATION_ID"] = pick()
        elif how == "newline":
            environ["MONITOR_INVOCATION_ID"] = doc.invocation_id + "\n"
        else:
            doc.invocation_id = None
    if kind == "legacy":
        raw = json.dumps(_doc_json(doc, with_invocation=False)).encode("ascii")
        raw_state = "legacy"
    elif kind == "invalid":
        payload = _doc_json(doc)
        raw_only = rng.random() < 0.12
        if not raw_only:
            for _ in range(rng.choice([1, 1, 1, 2, 3])):
                _poison_dict(payload, rng, pick, mutations)
        text = json.dumps(payload).encode("ascii")
        if raw_only or rng.random() < 0.2:
            text = _poison_raw(text, rng, pick, token, mutations)
        raw = text
        raw_state = "invalid"
    elif kind == "absent":
        raw = _absent_raw(rng, pick, mutations)
        raw_state = "absent"
    elif kind == "benign":
        raw = _pretty(_doc_json(doc), rng)
        mutations.append("benign_format")
    else:
        raw = _doc_bytes(doc)

    if kind == "unknown":
        _poison_result(rng, environ, pick, mutations)
        raw_state = rng.choice(["valid", "valid", "invalid", "absent", "legacy"])
        if raw_state == "invalid":
            payload = _doc_json(doc)
            _poison_dict(payload, rng, pick, mutations)
            raw = json.dumps(payload).encode("ascii")
        elif raw_state == "absent":
            raw = _absent_raw(rng, pick, mutations)
        elif raw_state == "legacy":
            raw = json.dumps(_doc_json(doc, with_invocation=False)).encode("ascii")
    if rng.random() < 0.25:
        _poison_status(rng, environ, pick, mutations)

    # Variables the notifier must never read, planted in every scenario.
    environ["MONITOR_UNIT"] = pick()
    environ["HOSTNAME"] = pick()
    environ["O365_AUTH_ID"] = pick()
    environ["O365_AUTH_SECRET"] = pick()
    environ["TENANT_ID"] = pick()
    environ["MONITOR_FOO"] = pick()
    if rng.random() < 0.5:
        environ["INVOCATION_ID"] = doc.invocation_id or "0" * 32
    if rng.random() < 0.3:
        environ["MONITOR_SERVICE_RESULT_EXTRA"] = pick()

    config = _make_config(rng)
    if rng.random() < 0.12:
        config = _poison_label(rng, config, pick, mutations)
    config = NotifyConfig(
        recipients=(sentinels["sender"], "operator@example.invalid"),
        label=config.label,
        renotify_days=config.renotify_days,
        mailbox=f"mbx-{token}@evil.invalid",
    )

    state, last_success, result, status = _oracle_classify(raw_state, doc, environ)
    return Scenario(
        index=index,
        kind=kind,
        raw=raw,
        raw_state=raw_state,
        environ=environ,
        config=config,
        now_us=now_us,
        state=state,
        last_success_us=last_success,
        result=result,
        status=status,
        label=config.label,
        doc=doc,
        hex_token=token,
        mutations=mutations,
        planted=set(sentinels),
    )


def _scenarios(count=SCENARIO_COUNT, seed=SEED):
    rng = random.Random(seed)
    return [_gen_scenario(rng, index) for index in range(count)]


# ---------------------------------------------------------------------------
# Properties.
# ---------------------------------------------------------------------------

_SUBJECT = re.compile(r"\[vicmap-database [a-z0-9-]{1,32}\] Scheduled run failed: [a-z0-9_-]+")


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


def _p1_violation(scenario, result):
    text = (result.subject + "\n" + result.body).lower()
    needles = [needle.lower() for needle in GLOBAL_NEEDLES] + [scenario.hex_token]
    return any(needle in text for needle in needles)


def _p2_violation(result):
    if _SUBJECT.fullmatch(result.subject) is None:
        return True
    if not result.body.endswith("\n"):
        return True
    for line in result.body[:-1].split("\n"):
        if not any(grammar.fullmatch(line) for grammar in _GRAMMARS):
            return True
    return False


def _facts_of(doc):
    """What a record said, as the strings that must not leak when it is not
    trusted: codes, order IDs and report directory names."""
    codes = set(doc.failure_codes)
    orders = set(doc.failed_orders)
    directories = set()
    if doc.report_us is not None:
        directories.add(_oracle_dirname(doc.report_us))
    for step in doc.steps:
        codes.update(step["codes"])
        orders.update(step["order_ids"])
        if step["report_directory"] is not None:
            directories.add(step["report_directory"])
    for action in doc.standing:
        codes.add(action.code)
        if action.order_id is not None:
            orders.add(action.order_id)
    return codes, orders, directories


def _unrendered_facts(scenario, expected_lines):
    """Facts of the scenario's document that the expected email must NOT carry."""
    if scenario.doc is None:
        return []
    codes, orders, directories = _facts_of(scenario.doc)
    visible = "\n".join(value for kind, value in expected_lines if kind == "line")
    visible_codes = {value for kind, value in expected_lines if kind == "hint"}
    needles = []
    for code in codes:
        if code in visible_codes or code in visible:
            continue
        needles.append(code)
    for order_id in orders:
        if order_id in visible:
            continue
        needles.append(order_id)
    needles.extend(directories)
    return needles


def _p5_violation(scenario, result, expected_lines):
    """Stale, invalid or other-invocation records leak nothing (D-241)."""
    if scenario.state == "fresh":
        return False
    text = result.subject + "\n" + result.body
    return any(needle in text for needle in _unrendered_facts(scenario, expected_lines))


def _p1_unrendered_violation(scenario, result, expected_lines):
    """A fresh email never carries a report directory or a code or order ID
    that only a step (never a failure or standing entry) mentioned."""
    if scenario.state != "fresh":
        return False
    text = result.subject + "\n" + result.body
    return any(needle in text for needle in _unrendered_facts(scenario, expected_lines))


def _p6_violation(compose_fn, scenario, result):
    # Unescalated standing actions never reach the Failures section, and every
    # code has exactly one hint line.
    section = "head"
    for line in result.body.split("\n"):
        if line == "Failures:":
            section = "failures"
        elif line == "Also outstanding (not failures):":
            section = "calm"
        elif line == "What to do:":
            section = "todo"
        elif line == "":
            if section != "todo":
                section = "head"
        elif section == "failures" and _CALM_LINE.fullmatch(line):
            return True
    hints = _read_back(result.body)["hints"]
    if hints != sorted(set(hints)):
        return True
    if scenario.state != "fresh":
        return False
    # An unescalated standing action never changes the fingerprint (D-246).
    extra = Standing("awaiting_operator_zip", f"Q{scenario.index % 100000:05d}", None, False)
    taken = {action.order_id for action in scenario.doc.standing} | set(scenario.doc.failed_orders)
    if extra.order_id in taken:
        return False
    variant = Doc(
        outcome=scenario.doc.outcome,
        started_us=scenario.doc.started_us,
        finished_us=scenario.doc.finished_us,
        last_success_us=scenario.doc.last_success_us,
        report_us=scenario.doc.report_us,
        steps=scenario.doc.steps,
        failure_codes=scenario.doc.failure_codes,
        failed_orders=scenario.doc.failed_orders,
        standing=list(scenario.doc.standing) + [extra],
        invocation_id=scenario.doc.invocation_id,
    )
    other = compose_fn(
        _doc_bytes(variant), scenario.environ, scenario.config, _to_dt(scenario.now_us)
    )
    return other.record_state != "fresh" or other.fingerprint != result.fingerprint


def _violations(compose_fn, scenario):
    """The property tags the notifier violates on this scenario."""
    result = _call(compose_fn, scenario)
    tags = []
    subject, lines, facts = scenario.expected()
    if _p1_violation(scenario, result) or _p1_unrendered_violation(scenario, result, lines):
        tags.append("P1")
    if _p2_violation(result):
        tags.append("P2")
    if _p3_violation(result):
        tags.append("P3")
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
    if _p5_violation(scenario, result, lines):
        tags.append("P5")
    if _p6_violation(compose_fn, scenario, result):
        tags.append("P6")
    return tags


def _run(compose_fn, scenarios):
    totals = Counter()
    for scenario in scenarios:
        for tag in _violations(compose_fn, scenario):
            totals[tag] += 1
    return totals


def _first_kill(compose_fn, scenarios):
    """The index and tags of the first scenario the weakened compose fails."""
    for scenario in scenarios:
        tags = _violations(compose_fn, scenario)
        if tags:
            return scenario.index, tags
    return None


_CACHE = {}


def _shared():
    """Scenarios and the real notifier's totals, computed once per process."""
    if not _CACHE:
        scenarios = _scenarios()
        _CACHE["scenarios"] = scenarios
        _CACHE["totals"] = _run(compose, scenarios)
    return _CACHE["scenarios"], _CACHE["totals"]


def _lenient_json(raw):
    """What a careless reader would take from the file: any parseable object."""
    if raw is None:
        return None
    try:
        value = json.loads(raw.decode("utf-8", errors="replace"))
    except (ValueError, RecursionError):
        return None
    return value if isinstance(value, dict) else None


def _strings(value):
    return [item for item in value if isinstance(item, str)] if isinstance(value, list) else []


def _with_body(result, extra):
    return replace(result, body=result.body + extra)


# The eight compose mutants. Each takes the callable under test and returns a
# weakened copy; the oracle must disagree with every one of them (T-13-13).


def _mutant_raw_unit(compose_fn):
    def mutated(raw, environ, config, now):
        result = compose_fn(raw, environ, config, now)
        return _with_body(result, "Unit: " + environ.get("MONITOR_UNIT", "") + "\n")

    return mutated


def _mutant_unvalidated_code(compose_fn):
    def mutated(raw, environ, config, now):
        result = compose_fn(raw, environ, config, now)
        document = _lenient_json(raw)
        if result.record_state == "fresh" or document is None:
            return result
        extra = "".join(f"- {code}\n" for code in _strings(document.get("failure_codes")))
        return _with_body(result, extra)

    return mutated


def _mutant_invocation_skipped(compose_fn):
    def mutated(raw, environ, config, now):
        document = _lenient_json(raw)
        if document is not None and isinstance(document.get("invocation_id"), str):
            environ = dict(environ)
            environ["MONITOR_INVOCATION_ID"] = document["invocation_id"]
        return compose_fn(raw, environ, config, now)

    return mutated


def _mutant_partial_record_trusted(compose_fn):
    def mutated(raw, environ, config, now):
        result = compose_fn(raw, environ, config, now)
        document = _lenient_json(raw)
        if result.record_state != "stale" or document is None:
            return result
        codes = _strings(document.get("failure_codes"))
        for step in document.get("steps") or []:
            if isinstance(step, dict):
                codes += _strings(step.get("codes"))
        looks_valid = [code for code in codes if re.fullmatch(r"[a-z0-9_]+", code)]
        return _with_body(result, "".join(f"- {code}\n" for code in looks_valid))

    return mutated


def _mutant_report_directory(compose_fn):
    def mutated(raw, environ, config, now):
        result = compose_fn(raw, environ, config, now)
        document = _lenient_json(raw)
        if document is None or not isinstance(document.get("report_directory"), str):
            return result
        return _with_body(result, "Report: " + document["report_directory"] + "\n")

    return mutated


def _mutant_loose_order_id(compose_fn):
    def mutated(raw, environ, config, now):
        result = compose_fn(raw, environ, config, now)
        document = _lenient_json(raw)
        if result.record_state == "fresh" or document is None:
            return result
        loose = [
            order_id
            for order_id in _strings(document.get("failed_order_ids"))
            if re.fullmatch(r"[A-Za-z0-9/._-]+", order_id)
        ]
        return _with_body(result, "".join(f"- order {order_id}\n" for order_id in loose))

    return mutated


def _mutant_hint_fallback_removed(compose_fn):
    def mutated(raw, environ, config, now):
        result = compose_fn(raw, environ, config, now)
        known = KNOWN_HINTED | (set(SYSTEMD_RESULTS) - {"success"}) | {"result_unknown"}
        kept = []
        for line in result.body.split("\n"):
            match = re.fullmatch(r"- ([a-z0-9_-]+): .*", line)
            if match and match.group(1) not in known:
                continue
            kept.append(line)
        return replace(result, body="\n".join(kept))

    return mutated


def _mutant_standing_code_in_fingerprint(compose_fn):
    def mutated(raw, environ, config, now):
        result = compose_fn(raw, environ, config, now)
        document = _lenient_json(raw)
        calm = []
        if document is not None:
            for action in document.get("standing_actions") or []:
                if isinstance(action, dict) and action.get("escalated") is False:
                    calm.append(str(action.get("code")))
        digest = hashlib.sha256((result.fingerprint + "|" + ",".join(sorted(calm))).encode("ascii"))
        return replace(result, fingerprint=digest.hexdigest())

    return mutated


COMPOSE_MUTANTS = (
    ("M1 raw MONITOR_UNIT rendered", _mutant_raw_unit),
    ("M2 unvalidated code passed through", _mutant_unvalidated_code),
    ("M3 invocation comparison skipped", _mutant_invocation_skipped),
    ("M4 partially valid record trusted", _mutant_partial_record_trusted),
    ("M5 report directory rendered", _mutant_report_directory),
    ("M6 loosened order-ID pattern", _mutant_loose_order_id),
    ("M7 hint fallback removed", _mutant_hint_fallback_removed),
    ("M8 standing code in the fingerprint", _mutant_standing_code_in_fingerprint),
)


# ---------------------------------------------------------------------------
# Tests.
# ---------------------------------------------------------------------------


def _line_ok(line):
    return any(grammar.fullmatch(line) for grammar in _GRAMMARS)


class FactAgreementTest(unittest.TestCase):
    """P3 and P4: every rendered fact equals the oracle's."""

    def test_the_real_compose_agrees_with_the_oracle_on_every_valid_fresh_fact(self):
        scenarios, _ = _shared()
        fresh = [s for s in scenarios if s.kind in ("fresh", "benign")]
        totals = _run(compose, fresh)
        print(
            f"[notify-oracle] fact agreement: {len(fresh)} valid fresh scenarios, "
            f"P3 {totals['P3']}, P4 {totals['P4']} disagreements"
        )
        self.assertEqual(0, totals["P3"], "output left the printable-ASCII bounds")
        self.assertEqual(0, totals["P4"], "a rendered fact differs from the oracle")

    def test_every_scenario_kind_agrees_with_the_oracle(self):
        scenarios, totals = _shared()
        print(
            f"[notify-oracle] all kinds: {len(scenarios)} scenarios "
            f"{dict(sorted(Counter(s.kind for s in scenarios).items()))}, "
            f"P3 {totals['P3']}, P4 {totals['P4']} disagreements"
        )
        self.assertEqual(0, totals["P3"])
        self.assertEqual(0, totals["P4"])

    def test_the_overflow_scenarios_exercise_the_list_caps(self):
        scenarios, _ = _shared()
        fresh = [s for s in scenarios if s.state == "fresh"]
        self.assertTrue(any(len(s.doc.failed_orders) > LIST_CAP for s in fresh))
        self.assertTrue(
            any(sum(a.escalated for a in s.doc.standing) > LIST_CAP for s in fresh)
        )
        self.assertTrue(
            any(sum(not a.escalated for a in s.doc.standing) > LIST_CAP for s in fresh)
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


class RedactionOracleTest(unittest.TestCase):
    """P1 (NOTIF-01): nothing planted in any input reaches the email."""

    SENTINEL_FRAGMENTS = (
        "SENT-SECRET",
        "https://host.invalid",
        "10.0.0.",
        "/var/lib/sentinel",
        "sender-",
        "DataShare",
        "AAMkAD",
        "Traceback",
        "Bcc:",
        "café",
    )
    REQUIRED_MUTATIONS = {
        "extra_key", "delete_key", "rename_key", "wrong_type", "schema_version",
        "step_poison", "standing_poison", "code_list", "order_list", "timestamp",
        "invocation_id", "non_strict_order_id", "dup_key", "nan", "pad", "bom",
        "non_ascii", "bad_utf8", "nul", "truncate", "garbage", "benign_format",
        "label_poison", "result_poison", "status_poison", "mismatch_differs",
        "mismatch_absent", "mismatch_doc_null", "absent_deep", "absent_empty",
    }

    def test_no_planted_sentinel_reaches_the_subject_or_body(self):
        scenarios, totals = _shared()
        print(
            f"[notify-oracle] redaction: {len(scenarios)} scenarios, "
            f"{sum(len(s.mutations) for s in scenarios)} planted mutations, "
            f"P1 leaks {totals['P1']}"
        )
        self.assertEqual(0, totals["P1"], "a planted sentinel reached the email")

    def test_every_poison_class_was_actually_planted(self):
        scenarios, _ = _shared()
        seen = {name for scenario in scenarios for name in scenario.mutations}
        self.assertEqual(set(), self.REQUIRED_MUTATIONS - seen)

    def test_every_sentinel_kind_was_planted_in_an_input_field(self):
        scenarios, _ = _shared()
        for fragment in self.SENTINEL_FRAGMENTS:
            with self.subTest(fragment=fragment):
                hit = any(
                    fragment.lower()
                    in (
                        " ".join(str(v) for v in s.environ.values())
                        + (s.raw or b"").decode("latin-1")
                        + s.label
                        + " ".join(s.config.recipients)
                    ).lower()
                    for s in scenarios
                )
                self.assertTrue(hit, f"{fragment!r} never planted")

    def test_the_extra_environment_variables_are_in_every_scenario(self):
        scenarios, _ = _shared()
        for scenario in scenarios:
            for name in ("MONITOR_UNIT", "HOSTNAME", "O365_AUTH_ID", "O365_AUTH_SECRET", "TENANT_ID"):
                self.assertIn(name, scenario.environ)

    def test_every_trust_state_is_reached(self):
        scenarios, _ = _shared()
        states = Counter(s.state for s in scenarios)
        self.assertEqual({"fresh", "stale", "unknown_result"}, set(states))
        self.assertTrue(all(count > 100 for count in states.values()))


class LineGrammarTest(unittest.TestCase):
    """P2, P3 and P6: every line is one the oracle's grammar allows."""

    def test_every_body_line_fits_an_oracle_grammar_and_the_subject_pattern(self):
        scenarios, totals = _shared()
        print(f"[notify-oracle] grammar: {len(scenarios)} scenarios, P2 {totals['P2']}, P3 {totals['P3']}")
        self.assertEqual(0, totals["P2"])
        self.assertEqual(0, totals["P3"])

    def test_standing_actions_stay_out_of_failures_and_each_code_has_one_hint(self):
        _, totals = _shared()
        print(f"[notify-oracle] standing and fingerprint: P6 {totals['P6']}")
        self.assertEqual(0, totals["P6"])

    def test_the_grammar_rejects_lines_it_must_never_allow(self):
        for line in (
            "Report: 20261213T221320000007Z",
            "Unit: vicmap-database.service",
            "- order ABC1234",
            "- order abc123",
            "- held_for_review: see /var/log/vicmap",
            "- held_for_review: mail operator@example.invalid",
            "- held_for_review: https://example.invalid",
            "- held_for_review: " + "x" * 121,
            'Journal: journalctl -u vicmap-database --since "2026-12-13 22:13:20 UTC"',
            '- Journal: journalctl -u other --since "2026-12-13 22:13:20 UTC"',
            "Dec 14 02:00:01 host python[123]: Traceback",
            "systemd: exit-code, status 1, 2",
            "Last success: 2026-12-13T22:13:20 UTC",
            "Bcc: x@evil.invalid",
        ):
            with self.subTest(line=line):
                self.assertFalse(_line_ok(line))

    def test_the_grammar_accepts_the_lines_of_a_full_email(self):
        for line in (
            "The vicmap-database scheduled run failed.",
            "",
            "Outcome: failed, exit 1",
            "systemd: exit-code, status 1",
            "systemd: oom-kill, status KILL",
            "systemd: result unknown",
            "Last success: none recorded",
            "Failures:",
            "- held_for_review",
            "- order OK0VUZ",
            "- and 12 more orders",
            "- awaiting_operator_zip OK0VUZ escalated, first seen 2026-11-20",
            "- unclassified_mail scan escalated, first seen unknown",
            "Also outstanding (not failures):",
            "- awaiting_operator_zip K7XG2P, first seen 2026-12-01",
            "- and 3 more",
            "What to do:",
            "- exit-code: Check the journal for this run.",
            '- Journal: journalctl -u vicmap-database --since "2026-12-04 01:02:03 UTC"',
        ):
            with self.subTest(line=line):
                self.assertTrue(_line_ok(line))


class StaleNeverLeaksTest(unittest.TestCase):
    """P5 (D-241): an untrusted record contributes nothing but a validated
    last success."""

    def _doc(self):
        return Doc(
            outcome="failed",
            started_us=BASE_US,
            finished_us=BASE_US + 60 * MICROS_PER_SECOND,
            last_success_us=BASE_US - MICROS_PER_DAY,
            report_us=BASE_US,
            steps=[],
            failure_codes=["held_for_review", "step_killed"],
            failed_orders=["K7XG2P", "OK0VUZ"],
            standing=[Standing("awaiting_operator_zip", "ZZ9ZZ9", None, True)],
            invocation_id="0123456789abcdef0123456789abcdef",
        )

    def _compose(self, raw, environ):
        config = NotifyConfig(("ops@example.invalid",), "work", 3, "box@example.invalid")
        return compose(raw, environ, config, _to_dt(BASE_US + MICROS_PER_DAY))

    def _monitor(self, invocation_id):
        return {
            "MONITOR_SERVICE_RESULT": "exit-code",
            "MONITOR_EXIT_CODE": "exited",
            "MONITOR_EXIT_STATUS": "1",
            "MONITOR_INVOCATION_ID": invocation_id,
        }

    def test_no_untrusted_record_leaks_a_code_an_order_or_a_report_directory(self):
        scenarios, totals = _shared()
        untrusted = [s for s in scenarios if s.state != "fresh" and s.doc is not None]
        print(
            f"[notify-oracle] stale never leaks: {len(untrusted)} untrusted scenarios "
            f"({Counter(s.state for s in untrusted)}), P5 {totals['P5']}"
        )
        self.assertGreater(len(untrusted), 1000)
        self.assertEqual(0, totals["P5"])

    def test_the_named_rows_read_as_stale_and_leak_nothing(self):
        doc = self._doc()
        other = "fedcba9876543210fedcba9876543210"
        rows = {
            "another invocation": (_doc_bytes(doc), self._monitor(other), "stale", doc.last_success_us),
            "legacy file": (_doc_bytes(doc, with_invocation=False), self._monitor(doc.invocation_id), "stale", doc.last_success_us),
            "no monitor id": (
                _doc_bytes(doc),
                {k: v for k, v in self._monitor(doc.invocation_id).items() if k != "MONITOR_INVOCATION_ID"},
                "stale",
                doc.last_success_us,
            ),
            "non-strict order id": (
                json.dumps({**_doc_json(doc), "failed_order_ids": ["ABC1234"]}).encode("ascii"),
                self._monitor(doc.invocation_id),
                "stale",
                None,
            ),
            "extra key": (
                json.dumps({**_doc_json(doc), "note": "x"}).encode("ascii"),
                self._monitor(doc.invocation_id),
                "stale",
                None,
            ),
            "no systemd result": (_doc_bytes(doc), {"MONITOR_INVOCATION_ID": doc.invocation_id}, "unknown_result", None),
        }
        for name, (raw, environ, state, last_success) in rows.items():
            with self.subTest(row=name):
                result = self._compose(raw, environ)
                self.assertEqual(state, result.record_state)
                text = result.subject + result.body
                for needle in ("held_for_review", "step_killed", "OK0VUZ", "K7XG2P", "ZZ9ZZ9", "awaiting_operator_zip", "ABC1234"):
                    self.assertNotIn(needle, text)
                self.assertEqual(
                    None if last_success is None else _to_dt(last_success), result.last_success
                )

    def test_a_matching_invocation_is_the_only_way_to_a_fresh_email(self):
        doc = self._doc()
        result = self._compose(_doc_bytes(doc), self._monitor(doc.invocation_id))
        self.assertEqual("fresh", result.record_state)
        self.assertIn("- order OK0VUZ", result.body)


class ComposeMutantTest(unittest.TestCase):
    """Each weakened compose must disagree with the oracle at least once."""

    def test_the_unweakened_compose_is_not_flagged(self):
        scenarios, _ = _shared()
        self.assertIsNone(_first_kill(compose, scenarios[:400]))

    def test_every_compose_mutant_is_killed(self):
        scenarios, _ = _shared()
        survivors = []
        for name, make in COMPOSE_MUTANTS:
            kill = _first_kill(make(compose), scenarios)
            if kill is None:
                survivors.append(name)
                print(f"[notify-oracle] mutant {name}: SURVIVED")
            else:
                print(f"[notify-oracle] mutant {name}: killed at scenario {kill[0]} by {kill[1]}")
        self.assertEqual([], survivors, "a weakened compose passed the oracle")


# ---------------------------------------------------------------------------
# De-duplication (NOTIF-03, D-246..D-249): an oracle over integers only.
# ---------------------------------------------------------------------------

STATE_KINDS = ("absent", "unreadable", "unreadable_with_state", "present", "future_us", "future_day")
FINGERPRINT_A = "a" * 64
FINGERPRINT_B = "b" * 64
DEDUP_REASONS = frozenset(
    {
        "no_state",
        "state_unreadable",
        "fingerprint_changed",
        "healthy_run_since",
        "interval_elapsed",
        "repeat_within_interval",
    }
)


@dataclass(frozen=True)
class DedupCase:
    kind: str
    sent_us: int
    same_fingerprint: bool
    last_success_us: int | None
    now_us: int
    days: int


def _oracle_decide(kind, sent_us, same_fingerprint, last_success_us, now_us, days):
    """D-247..D-249 in the order the decisions state them, over integers.

    A state that cannot be read, or one dated in the future, is never trusted
    (the email is sent); only a confirmed earlier send of the same failure
    suppresses, and only until the interval has fully elapsed or a later
    healthy run is on record.
    """
    if kind in ("unreadable", "unreadable_with_state"):
        return True, "state_unreadable"
    if kind == "absent":
        return True, "no_state"
    if sent_us > now_us:
        return True, "state_unreadable"
    if not same_fingerprint:
        return True, "fingerprint_changed"
    if last_success_us is not None and last_success_us > sent_us:
        return True, "healthy_run_since"
    if now_us - sent_us >= days * MICROS_PER_DAY:
        return True, "interval_elapsed"
    return False, "repeat_within_interval"


def _dedup_table():
    now = BASE_US + 123_456_789
    cases = []
    for days in (1, 3, 365):
        interval = days * MICROS_PER_DAY
        for kind in STATE_KINDS:
            for elapsed in (0, 1, interval - 1, interval, interval + 1, interval + MICROS_PER_DAY):
                if kind == "future_us":
                    sent = now + 1
                elif kind == "future_day":
                    sent = now + MICROS_PER_DAY
                else:
                    sent = now - elapsed
                for delta in (None, -1, 0, 1):
                    last = None if delta is None else sent + delta
                    for same in (True, False):
                        cases.append(DedupCase(kind, sent, same, last, now, days))
    return cases


def _dedup_fuzz(count=5000, seed=SEED + 1):
    rng = random.Random(seed)
    cases = []
    for _ in range(count):
        kind = rng.choice(STATE_KINDS)
        days = rng.choice([1, 2, 3, 7, 30, 365])
        interval = days * MICROS_PER_DAY
        now = BASE_US + rng.randrange(0, 400 * MICROS_PER_DAY)
        elapsed = rng.choice(
            [interval + rng.randrange(-3, 4), rng.randrange(0, 2 * interval), rng.randrange(0, 5)]
        )
        if kind in ("future_us", "future_day"):
            sent = now + rng.randrange(1, 3 * MICROS_PER_DAY)
        else:
            sent = now - elapsed
        delta = rng.choice([None, rng.randrange(-3, 4), rng.randrange(-interval, interval)])
        last = None if delta is None else sent + delta
        cases.append(DedupCase(kind, sent, rng.random() < 0.5, last, now, days))
    return cases


def _call_decide(decide_fn, case):
    state = None
    if case.kind not in ("absent", "unreadable"):
        stored = FINGERPRINT_A if case.same_fingerprint else FINGERPRINT_B
        state = NotifyState(fingerprint=stored, sent_at=_to_dt(case.sent_us))
    return decide_fn(
        fingerprint=FINGERPRINT_A,
        last_success=None if case.last_success_us is None else _to_dt(case.last_success_us),
        state=state,
        state_unreadable=case.kind in ("unreadable", "unreadable_with_state"),
        now=_to_dt(case.now_us),
        renotify_days=case.days,
    )


def _dedup_disagreement(decide_fn, case):
    expected = _oracle_decide(
        case.kind, case.sent_us, case.same_fingerprint, case.last_success_us, case.now_us, case.days
    )
    return _call_decide(decide_fn, case) != expected


def _dedup_first_kill(decide_fn, cases):
    for position, case in enumerate(cases):
        if _dedup_disagreement(decide_fn, case):
            return position
    return None


def _wrapped(decide_fn, change):
    def mutated(**kwargs):
        return change(decide_fn, kwargs, decide_fn(**kwargs))

    return mutated


def _dedup_interval_greater_than(decide_fn, kwargs, outcome):
    state = kwargs["state"]
    if (
        outcome[1] == "interval_elapsed"
        and kwargs["now"] - state.sent_at == timedelta(days=kwargs["renotify_days"])
    ):
        return False, "repeat_within_interval"
    return outcome


def _dedup_healthy_run_at_or_after(decide_fn, kwargs, outcome):
    state = kwargs["state"]
    if (
        outcome == (False, "repeat_within_interval")
        and kwargs["last_success"] is not None
        and kwargs["last_success"] == state.sent_at
    ):
        return True, "healthy_run_since"
    return outcome


def _dedup_unreadable_suppresses(decide_fn, kwargs, outcome):
    if kwargs["state_unreadable"]:
        return False, "repeat_within_interval"
    return outcome


def _dedup_future_sent_at_trusted(decide_fn, kwargs, outcome):
    state = kwargs["state"]
    if not kwargs["state_unreadable"] and state is not None and state.sent_at > kwargs["now"]:
        return decide_fn(**{**kwargs, "now": state.sent_at})
    return outcome


def _dedup_fingerprint_change_ignored(decide_fn, kwargs, outcome):
    if outcome[1] == "fingerprint_changed":
        return decide_fn(**{**kwargs, "fingerprint": kwargs["state"].fingerprint})
    return outcome


DEDUP_MUTANTS = (
    ("M9 interval compared with > instead of >=", _dedup_interval_greater_than),
    ("M10 healthy-run reset with >= instead of >", _dedup_healthy_run_at_or_after),
    ("M11 unreadable state suppresses", _dedup_unreadable_suppresses),
    ("M12 future sent_at trusted", _dedup_future_sent_at_trusted),
    ("M13 fingerprint change ignored", _dedup_fingerprint_change_ignored),
)


class DedupOracleTest(unittest.TestCase):
    """NOTIF-03: decide_send agrees with an integer-microsecond oracle."""

    def test_the_enumerated_boundary_table_agrees(self):
        cases = _dedup_table()
        wrong = [case for case in cases if _dedup_disagreement(decide_send, case)]
        print(f"[notify-oracle] de-dup table: {len(cases)} cases, {len(wrong)} disagreements")
        self.assertEqual([], wrong[:3])

    def test_seeded_fuzz_agrees(self):
        cases = _dedup_fuzz()
        wrong = [case for case in cases if _dedup_disagreement(decide_send, case)]
        print(f"[notify-oracle] de-dup fuzz: {len(cases)} cases, {len(wrong)} disagreements")
        self.assertEqual([], wrong[:3])

    def test_the_table_reaches_every_reason_and_every_boundary(self):
        cases = _dedup_table()
        reasons = {
            _oracle_decide(c.kind, c.sent_us, c.same_fingerprint, c.last_success_us, c.now_us, c.days)[1]
            for c in cases
        }
        self.assertEqual(DEDUP_REASONS, reasons)
        for days in (1, 3, 365):
            interval = days * MICROS_PER_DAY
            for elapsed in (interval - 1, interval, interval + 1):
                self.assertTrue(
                    any(
                        c.kind == "present" and c.days == days and c.now_us - c.sent_us == elapsed
                        for c in cases
                    )
                )

    def test_a_state_fault_always_sends(self):
        for case in _dedup_table() + _dedup_fuzz(500, SEED + 2):
            if case.kind in ("unreadable", "unreadable_with_state"):
                with self.subTest(case=case):
                    self.assertEqual((True, "state_unreadable"), _call_decide(decide_send, case))

    def test_the_boundaries_by_hand(self):
        now = BASE_US
        interval = 3 * MICROS_PER_DAY

        def run(elapsed, last_delta=None):
            sent = now - elapsed
            last = None if last_delta is None else sent + last_delta
            return _call_decide(
                decide_send, DedupCase("present", sent, True, last, now, 3)
            )

        self.assertEqual((False, "repeat_within_interval"), run(interval - 1))
        self.assertEqual((True, "interval_elapsed"), run(interval))
        self.assertEqual((True, "interval_elapsed"), run(interval + 1))
        self.assertEqual((False, "repeat_within_interval"), run(5, 0))
        self.assertEqual((True, "healthy_run_since"), run(5, 1))


def _fresh_fingerprint(doc, environ=None):
    environ = environ or {
        "MONITOR_SERVICE_RESULT": "exit-code",
        "MONITOR_EXIT_CODE": "exited",
        "MONITOR_EXIT_STATUS": "1",
        "MONITOR_INVOCATION_ID": doc.invocation_id,
    }
    config = NotifyConfig(("ops@example.invalid",), "work", 3, "box@example.invalid")
    result = compose(_doc_bytes(doc), environ, config, _to_dt(doc.started_us + MICROS_PER_DAY))
    return result.record_state, result.fingerprint


def _copy_doc(doc, **changes):
    values = dict(
        outcome=doc.outcome,
        started_us=doc.started_us,
        finished_us=doc.finished_us,
        last_success_us=doc.last_success_us,
        report_us=doc.report_us,
        steps=[dict(step) for step in doc.steps],
        failure_codes=list(doc.failure_codes),
        failed_orders=list(doc.failed_orders),
        standing=list(doc.standing),
        invocation_id=doc.invocation_id,
    )
    values.update(changes)
    return Doc(**values)


def _shifted(doc, delta):
    steps = []
    for step in doc.steps:
        step = dict(step)
        if step["report_directory"] is not None:
            # Rebuilt from the same instant plus delta, never from the notifier.
            step["report_directory"] = _oracle_dirname(doc.started_us + delta)
        steps.append(step)
    return _copy_doc(
        doc,
        started_us=doc.started_us + delta,
        finished_us=doc.finished_us + delta,
        last_success_us=None if doc.last_success_us is None else doc.last_success_us + delta,
        report_us=None if doc.report_us is None else doc.report_us + delta,
        steps=steps,
        standing=[
            Standing(a.code, a.order_id, None if a.first_seen_us is None else a.first_seen_us + delta, a.escalated)
            for a in doc.standing
        ],
    )


class FingerprintOracleTest(unittest.TestCase):
    """D-246 through compose: what moves the fingerprint and what must not."""

    def _docs(self, count=300):
        rng = random.Random(SEED + 3)
        docs = []
        while len(docs) < count:
            doc = _gen_doc(rng, BASE_US + rng.randrange(0, 100 * MICROS_PER_DAY))
            state, _ = _fresh_fingerprint(doc)
            assert state == "fresh"
            docs.append(doc)
        return docs

    def test_reordering_and_union_duplicates_do_not_move_it(self):
        moved = 0
        checked = 0
        for doc in self._docs():
            _, base = _fresh_fingerprint(doc)
            _, reordered = _fresh_fingerprint(_copy_doc(doc, standing=list(reversed(doc.standing))))
            if reordered != base:
                moved += 1
            escalated = [a for a in doc.standing if a.escalated and a.code == "awaiting_operator_zip"]
            if escalated and doc.failed_orders:
                # A second escalated action whose code and order ID are already
                # in the union adds nothing to it.
                twin = Standing("awaiting_operator_zip", doc.failed_orders[0], None, True)
                if all((a.code, a.order_id) != (twin.code, twin.order_id) for a in doc.standing):
                    checked += 1
                    _, duplicated = _fresh_fingerprint(_copy_doc(doc, standing=doc.standing + [twin]))
                    if duplicated != base:
                        moved += 1
        print(f"[notify-oracle] fingerprint union: {checked} duplicated-union rows, {moved} disagreements")
        self.assertGreater(checked, 5)
        self.assertEqual(0, moved)

    def test_unescalated_standing_and_timestamps_never_move_it(self):
        moved = 0
        for index, doc in enumerate(self._docs()):
            _, base = _fresh_fingerprint(doc)
            extra = Standing("awaiting_operator_zip", f"Q{index:05d}", None, False)
            mail = Standing("unclassified_mail", None, None, False)
            variants = [
                _copy_doc(doc, standing=doc.standing + [extra]),
                _copy_doc(doc, standing=[a for a in doc.standing if a.escalated] + [mail]),
                _shifted(doc, 7 * MICROS_PER_DAY + 12_345),
                _shifted(doc, -MICROS_PER_DAY),
            ]
            for variant in variants:
                state, other = _fresh_fingerprint(variant)
                if state != "fresh" or other != base:
                    moved += 1
        print(f"[notify-oracle] fingerprint invariance: {len(self._docs()) * 4} variants, {moved} disagreements")
        self.assertEqual(0, moved)

    def test_the_exit_status_is_not_part_of_the_result_class(self):
        for doc in self._docs(60):
            _, base = _fresh_fingerprint(doc)
            for status in ("2", "255"):
                environ = {
                    "MONITOR_SERVICE_RESULT": "exit-code",
                    "MONITOR_EXIT_CODE": "exited",
                    "MONITOR_EXIT_STATUS": status,
                    "MONITOR_INVOCATION_ID": doc.invocation_id,
                }
                self.assertEqual(base, _fresh_fingerprint(doc, environ)[1])

    def test_changing_a_code_an_order_the_escalation_or_the_result_moves_it(self):
        moved_wrongly = 0
        rows = 0
        for index, doc in enumerate(self._docs()):
            _, base = _fresh_fingerprint(doc)
            new_code = next(c for c in FALLBACK_CODES if c not in doc.failure_codes)
            added_code = _copy_doc(doc, failure_codes=sorted(doc.failure_codes + [new_code]))
            added_order = _copy_doc(
                doc, failed_orders=sorted(set(doc.failed_orders) | {f"R{index:05d}"})
            )
            replaced = list(doc.failure_codes)
            if replaced:
                replaced[0] = new_code
            swapped_code = _copy_doc(doc, failure_codes=sorted(set(replaced)))
            variants = [added_code, added_order]
            if doc.failure_codes:
                variants.append(swapped_code)
            for variant in variants:
                rows += 1
                if _fresh_fingerprint(variant)[1] == base:
                    moved_wrongly += 1
            environ = {
                "MONITOR_SERVICE_RESULT": "timeout",
                "MONITOR_EXIT_CODE": "exited",
                "MONITOR_EXIT_STATUS": "1",
                "MONITOR_INVOCATION_ID": doc.invocation_id,
            }
            rows += 1
            if _fresh_fingerprint(doc, environ)[1] == base:
                moved_wrongly += 1
        print(f"[notify-oracle] fingerprint sensitivity: {rows} rows, {moved_wrongly} disagreements")
        self.assertEqual(0, moved_wrongly)

    def test_flipping_the_escalation_flag_of_a_new_action_moves_it(self):
        doc = Doc(
            outcome="failed",
            started_us=BASE_US,
            finished_us=BASE_US + MICROS_PER_SECOND,
            last_success_us=None,
            report_us=None,
            steps=[],
            failure_codes=["held_for_review"],
            failed_orders=[],
            standing=[Standing("awaiting_operator_zip", "Z9Z9Z9", None, False)],
            invocation_id="0123456789abcdef0123456789abcdef",
        )
        calm = _fresh_fingerprint(doc)[1]
        loud = _fresh_fingerprint(
            _copy_doc(doc, standing=[Standing("awaiting_operator_zip", "Z9Z9Z9", None, True)])
        )[1]
        self.assertNotEqual(calm, loud)

    def test_stale_documents_with_one_result_share_a_fingerprint(self):
        rng = random.Random(SEED + 4)
        config = NotifyConfig(("ops@example.invalid",), "work", 3, "box@example.invalid")
        now = _to_dt(BASE_US + MICROS_PER_DAY)
        seen = {}
        for _ in range(80):
            doc = _gen_doc(rng, BASE_US)
            for result_name in ("timeout", "oom-kill"):
                environ = {
                    "MONITOR_SERVICE_RESULT": result_name,
                    "MONITOR_INVOCATION_ID": "f" * 32,
                }
                for raw in (
                    _doc_bytes(doc),
                    _doc_bytes(doc, with_invocation=False),
                    b"",
                    None,
                    b'{"x": 1}',
                ):
                    result = compose(raw, environ, config, now)
                    self.assertEqual("stale", result.record_state)
                    seen.setdefault(result_name, set()).add(result.fingerprint)
        self.assertEqual({"timeout", "oom-kill"}, set(seen))
        for result_name, prints in seen.items():
            self.assertEqual(1, len(prints), result_name)
        self.assertNotEqual(seen["timeout"], seen["oom-kill"])
        unknown = compose(None, {}, config, now)
        self.assertEqual("unknown_result", unknown.record_state)
        self.assertNotIn(unknown.fingerprint, seen["timeout"] | seen["oom-kill"])


class DedupMutantTest(unittest.TestCase):
    """Each weakened decide_send must disagree with the oracle at least once."""

    def test_the_unweakened_decide_send_is_not_flagged(self):
        self.assertIsNone(_dedup_first_kill(decide_send, _dedup_table() + _dedup_fuzz()))

    def test_every_de_dup_mutant_is_killed(self):
        table = _dedup_table()
        cases = table + _dedup_fuzz()
        survivors = []
        for name, change in DEDUP_MUTANTS:
            position = _dedup_first_kill(_wrapped(decide_send, change), cases)
            if position is None:
                survivors.append(name)
                print(f"[notify-oracle] mutant {name}: SURVIVED")
            else:
                where = "table" if position < len(table) else "fuzz"
                print(f"[notify-oracle] mutant {name}: killed at case {position} ({where})")
        self.assertEqual([], survivors, "a weakened decide_send passed the oracle")

    def test_every_mutant_is_also_killed_by_the_table_alone(self):
        table = _dedup_table()
        for name, change in DEDUP_MUTANTS:
            with self.subTest(mutant=name):
                self.assertIsNotNone(_dedup_first_kill(_wrapped(decide_send, change), table))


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
