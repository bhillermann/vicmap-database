"""The failure notifier: one safe, closed-vocabulary plain-text email (OPS-05).

``notify_failure.py`` (``vicmap-notify-failure``) runs as the ``OnFailure=``
unit of the scheduled service. This module holds everything it decides:

* :func:`read_monitor` re-validates the ``MONITOR_*`` variables systemd sets
  for an ``OnFailure=`` unit (D-241 to D-243);
* :func:`assess` decides whether ``last-run.json`` belongs to the failed
  invocation (``fresh``), is stale or missing (``stale``), or whether systemd
  reported nothing (``unknown_result``) (D-240);
* :func:`render` and :func:`compose` build the subject and body (D-236,
  D-241 to D-243);
* :func:`decide_send` and ``notify-state.json`` (:func:`read_notify_state`,
  :func:`write_notify_state`) de-duplicate repeated failures (D-246 to D-249);
* :class:`GraphMailer` sends it, send-only, through the project-owned
  registration, with ``saveToSentItems=false`` (NOTIF-02).

NOTIF-01 content contract: the subject and body are built only from values
this module re-validated against a closed set or a fixed pattern. No
``MONITOR_UNIT``, hostname, environment value, path, URL, sender, subject,
message ID or child output ever reaches them. A stale record contributes
nothing but its ``last_success``, and only when the whole record re-validates
(D-241). The text is printable ASCII plus newline, so a length in characters
is a length in bytes.

This module has no switch that replaces the account factory or redirects the
mail: fakes enter only through the ``account_factory`` parameter that tests
pass to ``notify_failure.main``.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import MappingProxyType

from O365 import Account
from O365.utils.token import MemoryTokenBackend

from vicmap_acquire import evidence, scheduled_state
from vicmap_acquire.config import _NOTIFY_LABEL, NotifyConfig
from vicmap_acquire.graph import (
    GraphAuthenticationFailed,
    _is_nonblank,
    _suppress_provider_logging,
)
from vicmap_acquire.scheduled_state import LastRunInvalid, LastRunRecord

# The unit the journal pointer names; the notifier never reads it from
# MONITOR_UNIT (NOTIF-01).
SERVICE_UNIT = "vicmap-database"
_DEFAULT_LABEL = "vicmap-database"

_EXIT_KINDS = frozenset({"exited", "killed", "dumped"})
# Linux signal names without the SIG prefix; systemd renders a killed or
# dumped service's MONITOR_EXIT_STATUS as one of these.
_SIGNAL_NAMES = frozenset(
    (
        "HUP INT QUIT ILL TRAP ABRT BUS FPE KILL USR1 SEGV USR2 PIPE ALRM TERM "
        "STKFLT CHLD CONT STOP TSTP TTIN TTOU URG XCPU XFSZ VTALRM PROF WINCH "
        "IO PWR SYS"
    ).split()
)
_DECIMAL_STATUS = re.compile(r"0|[1-9][0-9]{0,2}")
# Research Pitfall 10: evidence accepts any [A-Za-z0-9]+ order ID, but a real
# one is exactly six characters (subjects.py), so the notifier is stricter.
_STRICT_ORDER_ID = re.compile(r"[A-Z0-9]{6}")
# NOTIF-01: how many failed orders the body lists before it summarises.
MAX_LISTED_ORDER_IDS = 50
# NOTIF-01: the body is bounded in lines and line length (subject included in
# the length bound), so a hostile or buggy record cannot make a huge email.
MAX_BODY_LINES = 200
MAX_LINE_CHARS = 160

_GRAPH_SCOPES = ["https://graph.microsoft.com/.default"]
_REQUEST_TIMEOUT_SECONDS = 30


@dataclass(frozen=True)
class SystemdReport:
    """What systemd said about the failed unit, each field ``None`` unless it
    re-validated (D-241 to D-243)."""

    result: str | None
    exit_code: str | None
    exit_status: str | None
    invocation_id: str | None


@dataclass(frozen=True)
class Assessment:
    """The trust decision: ``state`` is ``fresh``, ``stale`` or
    ``unknown_result``. ``record`` is set only for ``fresh``; ``last_success``
    is set only when a whole record re-validated."""

    state: str
    record: LastRunRecord | None
    last_success: datetime | None
    systemd: SystemdReport


@dataclass(frozen=True)
class Composition:
    subject: str
    body: str
    record_state: str
    systemd_result: str
    fingerprint: str
    last_success: datetime | None


def _closed_str(value: object, allowed: frozenset[str]) -> str | None:
    return value if isinstance(value, str) and value in allowed else None


def read_monitor(environ: Mapping[str, str]) -> SystemdReport:
    """Read and re-validate the four ``MONITOR_*`` values this module uses.

    Every other variable, ``MONITOR_UNIT`` included, is never read. A value
    outside its closed set or pattern reads as ``None``.
    """

    result = _closed_str(
        environ.get("MONITOR_SERVICE_RESULT"), evidence._NOTIFY_SYSTEMD_RESULTS
    )
    exit_code = _closed_str(environ.get("MONITOR_EXIT_CODE"), _EXIT_KINDS)
    raw_status = environ.get("MONITOR_EXIT_STATUS")
    exit_status = None
    if exit_code is not None and isinstance(raw_status, str):
        if exit_code == "exited":
            if _DECIMAL_STATUS.fullmatch(raw_status) and int(raw_status) <= 255:
                exit_status = raw_status
        elif raw_status in _SIGNAL_NAMES:
            exit_status = raw_status
    raw_invocation = environ.get("MONITOR_INVOCATION_ID")
    invocation_id = (
        raw_invocation
        if isinstance(raw_invocation, str)
        and scheduled_state.INVOCATION_ID_PATTERN.fullmatch(raw_invocation)
        else None
    )
    return SystemdReport(result, exit_code, exit_status, invocation_id)


def _order_ids_are_strict(record: LastRunRecord) -> bool:
    """Every order ID in the record is exactly ``[A-Z0-9]{6}``."""

    ids = list(record.failed_order_ids)
    ids.extend(order_id for _c, order_id, _f, _e in record.standing_actions if order_id)
    for step in record.steps:
        ids.extend(step["order_ids"])  # type: ignore[arg-type]
    return all(_STRICT_ORDER_ID.fullmatch(order_id) for order_id in ids)


def assess(record: LastRunRecord | None, systemd: SystemdReport) -> Assessment:
    """Decide whose record this is (D-240 to D-243), in this order.

    No systemd result: ``unknown_result``, and nothing from the record. No
    record, or one with an order ID that is not six characters (the whole
    record is untrusted, A6): ``stale`` with no ``last_success``. A record with
    no ``invocation_id`` or another one: ``stale``, keeping only its
    ``last_success``. Otherwise ``fresh``.
    """

    if systemd.result is None:
        return Assessment("unknown_result", None, None, systemd)
    if record is None or not _order_ids_are_strict(record):
        return Assessment("stale", None, None, systemd)
    if record.invocation_id is None or record.invocation_id != systemd.invocation_id:
        return Assessment("stale", None, record.last_success, systemd)
    return Assessment("fresh", record, record.last_success, systemd)


def fingerprint(assessment: Assessment) -> str:
    """The de-duplication fingerprint (D-246): a SHA-256 of the sorted failure
    codes (escalated standing codes included), the sorted failed order IDs
    (escalated standing order IDs included) and the systemd result.

    A stale or unknown assessment hashes the result alone. Unescalated
    standing actions and every timestamp stay out of it.
    """

    codes: set[str] = set()
    orders: set[str] = set()
    record = assessment.record
    if assessment.state == "fresh" and record is not None:
        codes.update(record.failure_codes)
        orders.update(record.failed_order_ids)
        for code, order_id, _first_seen, escalated in record.standing_actions:
            if escalated:
                codes.add(code)
                if order_id is not None:
                    orders.add(order_id)
    canonical = json.dumps(
        {
            "codes": sorted(codes),
            "orders": sorted(orders),
            "result": assessment.systemd.result or "unknown",
        },
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
    )
    return hashlib.sha256(canonical.encode("ascii")).hexdigest()


def _primary_code(assessment: Assessment) -> str:
    record = assessment.record
    if assessment.state == "fresh" and record is not None and record.failure_codes:
        return record.failure_codes[0]
    return assessment.systemd.result or "result_unknown"


def _systemd_line(systemd: SystemdReport) -> str:
    if systemd.result is None:
        return "systemd: result unknown"
    if systemd.exit_status is not None:
        return f"systemd: {systemd.result}, status {systemd.exit_status}"
    return f"systemd: {systemd.result}"


def _last_success_line(last_success: datetime | None) -> str:
    if last_success is None:
        return "Last success: none recorded"
    stamp = last_success.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    return f"Last success: {stamp} UTC"


_HEADLINES = {
    "fresh": "The vicmap-database scheduled run failed.",
    "stale": "The vicmap-database scheduled run did not finish.",
    "unknown_result": (
        "The vicmap-database scheduled run failed. systemd did not report a result."
    ),
}


# D-238 (b): one fixed sentence per closed code. Printable ASCII from a narrow
# charset, no command, path, host, URL or address; HintTableTest pins the rule.
# The keys are today's ten scheduled failure codes, the two standing codes, the
# two Phase 14 database disk codes, the systemd results other than ``success``
# and ``result_unknown``. A code a later phase adds is absent here on purpose:
# it renders GENERIC_HINT until it has an entry, so the lookup never fails.
HINTS: Mapping[str, str] = MappingProxyType(
    {
        "step_output_unrecognised": (
            "A step printed output the run did not recognise; "
            "check the journal for this run."
        ),
        "step_killed": (
            "A step was stopped before it finished; check the journal for this run."
        ),
        "held_for_review": (
            "An order is held for review; review it before the next run retries."
        ),
        "completion_incomplete": (
            "A completed order is missing expected data; "
            "check the journal for this run."
        ),
        "completion_no_orders": (
            "The completion check found no orders to verify; "
            "check the mailbox and the journal."
        ),
        "standing_action_escalated": (
            "A standing action waited too long and is now a failure; "
            "see the entries above."
        ),
        "standing_state_invalid": (
            "The standing state file could not be read; "
            "repair or remove it so the clocks restart."
        ),
        "state_write_failed": (
            "The run could not write its state file; "
            "check disk space and permissions on the state directory."
        ),
        "secrets_missing": (
            "A required credential was missing; "
            "check that the secret source is available to the service."
        ),
        "scheduled_lock_unavailable": (
            "The run lock could not be taken; "
            "check permissions on the state directory."
        ),
        "awaiting_operator_zip": (
            "Put the order's zip into the drop folder; the next run ingests it."
        ),
        "unclassified_mail": (
            "Mail arrived that the run could not classify; review the mailbox."
        ),
        "protocol": (
            "The service did not follow its start-up protocol; "
            "check the journal for this run."
        ),
        "timeout": (
            "The run exceeded its time limit; check the journal for where it stalled."
        ),
        "exit-code": "The run exited with an error; check the journal for this run.",
        "signal": "The run was ended by a signal; check the journal for this run.",
        "core-dump": "The run crashed; check the journal for this run.",
        "watchdog": (
            "The run stopped answering the service watchdog; "
            "check the journal for this run."
        ),
        "exec-condition": (
            "A start condition for the run was not met; "
            "check the service configuration."
        ),
        "oom-kill": (
            "The run was ended for lack of memory; "
            "check the journal and the host memory."
        ),
        "start-limit-hit": (
            "The service was restarted too often and was stopped; "
            "check the journal."
        ),
        "resources": (
            "The service could not get the resources it needs; "
            "check the journal for this run."
        ),
        "skip-condition": (
            "A start condition caused the run to be skipped; "
            "check the service configuration."
        ),
        "result_unknown": (
            "systemd did not report a result; check the journal for this run."
        ),
        # D-260: an unmeasurable check must read as broken, not as a full disk.
        "database_free_space_unmeasurable": (
            "The database disk check could not measure free space, "
            "so the check itself is broken; review its settings."
        ),
        "database_insufficient_space": (
            "The database disk does not have enough free space for an order; "
            "free space on the database server."
        ),
    }
)
GENERIC_HINT = "No specific hint for this code; check the journal for this run."


# WR-03: words that mark a project remediation hint as advice to run something by
# hand: the entry-point names (rendered with spaces, since the hint text has its
# underscores turned into spaces), the project and database-schema name, and
# "rerun", which is wrong for an unattended scheduled job. The email never
# renders such a hint; it falls back to :data:`GENERIC_HINT` instead.
_HAND_RUN_MARKERS = (
    "adopt tables",
    "check baseline",
    "discover order",
    "ingest zip",
    "notify failure",
    "prune artifacts",
    "prune staging",
    "publish order",
    "read mailbox",
    "run baseline",
    "run scheduled",
    "show audit",
    "stage order",
    "rerun",
    "vicmap",
)


def hint_for(code: str) -> str:
    """The hint for a closed code (D-238): the fixed table, else the project's
    own remediation hint for a ``ReasonCode`` value (underscores read as
    spaces) unless it names a hand-run command (WR-03), else
    :data:`GENERIC_HINT`. It never raises."""

    hint = HINTS.get(code)
    if hint is not None:
        return hint
    try:
        reason = evidence.ReasonCode(code)
    except ValueError:
        return GENERIC_HINT
    rendered = evidence.remediation_hint(reason).replace("_", " ")
    lowered = " ".join(rendered.lower().replace("-", " ").split())
    if any(marker in lowered for marker in _HAND_RUN_MARKERS):
        return GENERIC_HINT
    return rendered


def _date(value: datetime | None) -> str:
    if value is None:
        return "unknown"
    return value.astimezone(timezone.utc).strftime("%Y-%m-%d")


def _subject_key(order_id: str | None) -> str:
    return "scan" if order_id is None else order_id


def _hint_codes(assessment: Assessment) -> list[str]:
    record = assessment.record
    if assessment.state == "fresh" and record is not None:
        codes = set(record.failure_codes)
        codes.update(code for code, _o, _f, _e in record.standing_actions)
        return sorted(codes)
    return [assessment.systemd.result or "result_unknown"]


def _journal_line(assessment: Assessment, now: datetime) -> str:
    """D-238 (a): a fixed template filled with the unit name and a time. The
    time is the fresh record's start, or a day before ``now`` for a stale or
    unknown result (it covers a whole retry chain)."""

    record = assessment.record
    if assessment.state == "fresh" and record is not None:
        since = record.started_at
    else:
        since = now - timedelta(hours=24)
    stamp = since.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    return f'- Journal: journalctl -u {SERVICE_UNIT} --since "{stamp} UTC"'


def render(
    assessment: Assessment, config: NotifyConfig, now: datetime
) -> tuple[str, str]:
    """Build ``(subject, body)`` from an assessment (D-236, D-237, D-238,
    D-241 to D-243).

    A fresh body lists the failures (escalated standing actions included, they
    are failures, D-197), then the unescalated standing actions apart under
    "Also outstanding (not failures):" (D-237). Every body ends with "What to
    do:": one fixed hint per code and the journal pointer (D-238). No path,
    host, URL, address, report directory or hand-run command is ever rendered.
    """

    # Defence in depth: a NotifyConfig built without the loader (the oracle
    # plants values in one) never puts an unvalidated label in the subject.
    label = (
        config.label
        if isinstance(config.label, str) and _NOTIFY_LABEL.fullmatch(config.label)
        else _DEFAULT_LABEL
    )
    subject = (
        f"[vicmap-database {label}] Scheduled run failed: "
        f"{_primary_code(assessment)}"
    )
    lines = [_HEADLINES[assessment.state], ""]
    record = assessment.record
    if assessment.state == "fresh" and record is not None:
        lines.append(f"Outcome: {record.outcome}, exit {record.exit_code}")
    lines.append(_systemd_line(assessment.systemd))
    lines.append(_last_success_line(assessment.last_success))
    if assessment.state == "fresh" and record is not None:
        escalated = [entry for entry in record.standing_actions if entry[3]]
        outstanding = [entry for entry in record.standing_actions if not entry[3]]
        if record.failure_codes or record.failed_order_ids or escalated:
            lines.extend(["", "Failures:"])
            lines.extend(f"- {code}" for code in record.failure_codes)
            listed = record.failed_order_ids[:MAX_LISTED_ORDER_IDS]
            lines.extend(f"- order {order_id}" for order_id in listed)
            hidden = len(record.failed_order_ids) - len(listed)
            if hidden:
                lines.append(f"- and {hidden} more orders")
            for code, order_id, first_seen, _escalated in escalated[
                :MAX_LISTED_ORDER_IDS
            ]:
                lines.append(
                    f"- {code} {_subject_key(order_id)} escalated, "
                    f"first seen {_date(first_seen)}"
                )
            hidden = len(escalated) - MAX_LISTED_ORDER_IDS
            if hidden > 0:
                lines.append(f"- and {hidden} more escalated actions")
        if outstanding:
            lines.extend(["", "Also outstanding (not failures):"])
            for code, order_id, first_seen, _escalated in outstanding[
                :MAX_LISTED_ORDER_IDS
            ]:
                lines.append(
                    f"- {code} {_subject_key(order_id)}, "
                    f"first seen {_date(first_seen)}"
                )
            hidden = len(outstanding) - MAX_LISTED_ORDER_IDS
            if hidden > 0:
                lines.append(f"- and {hidden} more")
    lines.extend(["", "What to do:"])
    lines.extend(f"- {code}: {hint_for(code)}" for code in _hint_codes(assessment))
    lines.append(_journal_line(assessment, now))
    return subject, "\n".join(lines) + "\n"


def _is_printable_ascii(text: str, *, newlines: bool) -> bool:
    return all(
        " " <= character <= "~" or (newlines and character == "\n")
        for character in text
    )


def _within_bounds(subject: str, body: str) -> bool:
    """NOTIF-01: printable ASCII plus newline only, and bounded in lines and
    line length, so a length in characters is a length in bytes."""

    if not (
        isinstance(subject, str)
        and isinstance(body, str)
        and subject
        and body.endswith("\n")
        and _is_printable_ascii(subject, newlines=False)
        and _is_printable_ascii(body, newlines=True)
    ):
        return False
    lines = body.split("\n")[:-1]
    return (
        len(subject) <= MAX_LINE_CHARS
        and len(lines) <= MAX_BODY_LINES
        and all(len(line) <= MAX_LINE_CHARS for line in lines)
    )


def _compose_assessment(
    assessment: Assessment, config: NotifyConfig, now: datetime
) -> tuple[Composition, bool]:
    subject, body = render(assessment, config, now)
    composition = Composition(
        subject=subject,
        body=body,
        record_state=assessment.state,
        systemd_result=assessment.systemd.result or "unknown",
        fingerprint=fingerprint(assessment),
        last_success=assessment.last_success,
    )
    return composition, _within_bounds(subject, body)


def compose(
    raw_record: bytes | None,
    environ: Mapping[str, str],
    config: NotifyConfig,
    now: datetime,
) -> Composition:
    """Read, assess and render in one step. A record that does not parse reads
    as missing, so it can only ever produce the generic ``stale`` email.

    The rendered text is checked against the NOTIF-01 bounds. A violation is a
    bug in :func:`render`, and D-243 fails open: the composition is rebuilt from
    no record and no ``MONITOR_*`` value, so an email still goes out.
    """

    record = None
    if raw_record is not None:
        try:
            record = scheduled_state.parse_last_run(raw_record)
        except LastRunInvalid:
            record = None
    assessment = assess(record, read_monitor(environ))
    composition, bounded = _compose_assessment(assessment, config, now)
    if bounded:
        return composition
    nothing = assess(None, SystemdReport(None, None, None, None))
    return _compose_assessment(nothing, config, now)[0]


def read_record_bytes(config_root: Path) -> bytes | None:
    """The bytes of ``config_root/last-run.json``, bounded.

    ``None`` when the file does not exist. Up to one byte more than the reader
    accepts otherwise, so an oversize file is refused by the parser. Any other
    ``OSError`` returns ``b""``, which the parser refuses, so the record reads
    as stale rather than the notifier failing.
    """

    path = Path(config_root) / scheduled_state.LAST_RUN_FILE_NAME
    try:
        with open(path, "rb") as handle:
            return handle.read(scheduled_state._MAX_READ_BYTES + 1)
    except FileNotFoundError:
        return None
    except OSError:
        return b""


# ------------------------------------------------------------ notify-state.json

NOTIFY_STATE_FILE_NAME = "notify-state.json"
NOTIFY_STATE_SCHEMA_VERSION = 1
# D-232 precedent: 0640 so operators in the service group can read it without
# sudo; it holds one fingerprint (a hash of closed codes) and a timestamp.
NOTIFY_STATE_MODE = 0o640
NOTIFY_STATE_KEYS = frozenset({"schema_version", "fingerprint", "sent_at"})
# A state file is about 130 bytes; anything near this is not one.
_MAX_NOTIFY_STATE_BYTES = 4096
_FINGERPRINT = re.compile(r"[0-9a-f]{64}")


@dataclass(frozen=True)
class NotifyState:
    """The last confirmed send: its fingerprint and when it was confirmed."""

    fingerprint: str
    sent_at: datetime


class NotifyStateInvalid(RuntimeError):
    """``notify-state.json`` exists but cannot be trusted. Closed fault: the
    code is fixed and no path or file content rides along. The notifier treats
    it as "no usable state" and sends (NOTIF-03)."""

    code = "notify_state_invalid"

    def __init__(self) -> None:
        super().__init__(self.code)


def read_notify_state(config_root: Path) -> NotifyState | None:
    """Read ``config_root/notify-state.json``.

    ``None`` when the file is absent. Anything else that is not exactly a valid
    schema-version-1 file raises :class:`NotifyStateInvalid`: unreadable
    (including a directory in its place), over the read bound, not UTF-8 JSON,
    duplicate keys, non-finite constants, a key set other than
    ``NOTIFY_STATE_KEYS``, a version that is not the integer 1, a fingerprint
    that is not 64 lowercase hex characters, or a ``sent_at`` that is not a UTC
    ISO timestamp. It never returns a partial state.
    """

    path = Path(config_root) / NOTIFY_STATE_FILE_NAME
    try:
        with open(path, "rb") as handle:
            raw = handle.read(_MAX_NOTIFY_STATE_BYTES + 1)
    except FileNotFoundError:
        return None
    except OSError:
        raise NotifyStateInvalid() from None
    try:
        if len(raw) > _MAX_NOTIFY_STATE_BYTES:
            raise ValueError("notify state is too large")
        document = json.loads(
            raw.decode("utf-8"),
            object_pairs_hook=scheduled_state._no_duplicate_json_keys,
            parse_constant=scheduled_state._reject_constant,
        )
        if not isinstance(document, dict) or set(document) != NOTIFY_STATE_KEYS:
            raise ValueError("notify state does not have the schema-version-1 keys")
        version = document["schema_version"]
        if type(version) is not int or version != NOTIFY_STATE_SCHEMA_VERSION:
            raise ValueError("unsupported schema version")
        fingerprint_value = document["fingerprint"]
        if not isinstance(fingerprint_value, str) or not _FINGERPRINT.fullmatch(
            fingerprint_value
        ):
            raise ValueError("fingerprint is not 64 lowercase hex characters")
        sent_at = scheduled_state._parse_utc(document["sent_at"])
    except (UnicodeError, ValueError, RecursionError):
        raise NotifyStateInvalid() from None
    return NotifyState(fingerprint_value, sent_at)


def write_notify_state(config_root: Path, state: NotifyState) -> None:
    """Replace ``config_root/notify-state.json`` (mode ``NOTIFY_STATE_MODE``,
    atomic, durable). A state this module would refuse to read back raises
    ``ValueError``; a filesystem fault raises ``StateWriteFailed``."""

    if not isinstance(state.fingerprint, str) or not _FINGERPRINT.fullmatch(
        state.fingerprint
    ):
        raise ValueError("fingerprint is not 64 lowercase hex characters")
    payload = {
        "schema_version": NOTIFY_STATE_SCHEMA_VERSION,
        "fingerprint": state.fingerprint,
        "sent_at": evidence._require_utc_timestamp(state.sent_at),
    }
    scheduled_state._write_json_atomic(
        Path(config_root), NOTIFY_STATE_FILE_NAME, payload, mode=NOTIFY_STATE_MODE
    )


def decide_send(
    *,
    fingerprint: str,
    last_success: datetime | None,
    state: NotifyState | None,
    state_unreadable: bool,
    now: datetime,
    renotify_days: int,
) -> tuple[bool, str]:
    """Decide whether this failure is emailed (D-246 to D-249, NOTIF-03).

    Returns ``(send, reason)`` with a reason from the closed dedup set, applying
    these rules in order at full precision (no rounding):

    1. unreadable state: send, ``state_unreadable``;
    2. no state: send, ``no_state``;
    3. a ``sent_at`` later than ``now`` is untrustworthy (clock skew or a
       tampered file), so it fails open: send, ``state_unreadable``;
    4. another fingerprint: send, ``fingerprint_changed``;
    5. a ``last_success`` strictly later than ``sent_at``: a healthy run
       happened since, send, ``healthy_run_since`` (D-248);
    6. ``now - sent_at`` of at least ``renotify_days``: send,
       ``interval_elapsed``;
    7. otherwise suppress, ``repeat_within_interval``.
    """

    if state_unreadable:
        return True, "state_unreadable"
    if state is None:
        return True, "no_state"
    if state.sent_at > now:
        return True, "state_unreadable"
    if state.fingerprint != fingerprint:
        return True, "fingerprint_changed"
    if last_success is not None and last_success > state.sent_at:
        return True, "healthy_run_since"
    if now - state.sent_at >= timedelta(days=renotify_days):
        return True, "interval_elapsed"
    return False, "repeat_within_interval"


class GraphMailer:
    """Send-only Microsoft Graph adapter, a sibling of ``GraphMailbox``.

    It never subclasses or extends the read-only ``GraphMailbox``. Its one
    method sends a single plain-text message from the configured mailbox with
    ``saveToSentItems=false`` and reports only whether Graph accepted it.
    """

    def __init__(
        self,
        credentials: Mapping[str, str],
        mailbox_address: str,
        account_factory: Callable[..., object] = Account,
    ) -> None:
        if not isinstance(credentials, Mapping):
            raise GraphAuthenticationFailed()
        credential_pair = (
            credentials.get("O365_AUTH_ID"),
            credentials.get("O365_AUTH_SECRET"),
        )
        tenant_id = credentials.get("TENANT_ID")
        if (
            not all(_is_nonblank(value) for value in credential_pair)
            or not _is_nonblank(tenant_id)
            or not _is_nonblank(mailbox_address)
        ):
            raise GraphAuthenticationFailed()
        # O365 logs the mailbox URL at error level; mute it before the first
        # request can happen.
        _suppress_provider_logging()
        try:
            self._account = account_factory(
                credential_pair,
                auth_flow_type="credentials",
                tenant_id=tenant_id,
                token_backend=MemoryTokenBackend(),
                # Research A5: the SDK must never re-send after a 5xx.
                request_retries=0,
                timeout=_REQUEST_TIMEOUT_SECONDS,
            )
        except Exception:
            raise GraphAuthenticationFailed() from None
        self._mailbox_address = mailbox_address

    def send(self, recipients: Sequence[str], subject: str, body: str) -> bool:
        """Send one message to every recipient in ``To:`` (D-239).

        ``True`` only when the SDK's ``send`` returned exactly ``True``. A
        ``False`` (a 4xx or 5xx), ``None``, a ``RuntimeError`` *instance* (the
        SDK returns rather than raises it) or any exception is a failed send.
        """

        try:
            authenticated = bool(self._account.is_authenticated)
            if not authenticated:
                authenticated = self._account.authenticate(
                    requested_scopes=_GRAPH_SCOPES
                )
            if not authenticated:
                return False
            message = self._account.new_message(resource=self._mailbox_address)
            message.to.add(list(recipients))
            message.subject = subject
            message.body = body
            message.body_type = "Text"
            result = message.send(save_to_sent_folder=False)
        except Exception:
            return False
        return result is True
