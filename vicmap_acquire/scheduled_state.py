"""``last-run.json``: the scheduled cycle's one state file (D-205 to D-207).

``run_scheduled.py`` writes ``<config root>/last-run.json`` once per
invocation that gets past argument parsing. It is the *latest* run only
(D-206): each run replaces it, no per-run file and no history file is ever
written, and the journal's ``run_finished`` lines are the history.

The layout is schema version 1 (D-207) and is pinned by
``tests/test_scheduled_state.py``: ``LAST_RUN_KEYS``, ``STEP_ENTRY_KEYS`` and
``STANDING_ACTION_KEYS`` below are the whole contract. Phase 13's notifier
and any monitor read it. Every value is a closed code, a regex-validated
order ID, a count-free UTC timestamp or a report directory name: nothing a
child process printed can cross over as free text (D-208, D-209).

``invocation_id`` (D-240) is the one key added after Phase 11. It is additive
under D-207, so there is no schema version bump: ``run_scheduled`` writes
systemd's ``INVOCATION_ID`` (32 lowercase hex) there, or ``null`` when the
variable is absent or malformed, and the notifier treats a record as
belonging to the failed run only when it equals ``MONITOR_INVOCATION_ID``.
Both readers accept the eleven-key file Phase 11 and 12 wrote
(``LAST_RUN_LEGACY_KEYS``) as well as the twelve-key one, so the first failure
after an upgrade still finds its ``last_success``; only the writer is strict
about the new set.

The file is written with the same atomic idiom as the reports: a temp file in
the same directory, flushed, fsynced, renamed over the target, then the
directory fsynced. A failed write raises :class:`StateWriteFailed`, a closed
fault carrying no path text, and leaves no temp file behind.

Reading never raises for content: a file that is absent, unreadable, not the
schema-version-1 shape or carrying a malformed timestamp reads as "no
``last_success``", the stale direction (research Open Question 5).

``standing.json`` (D-198) beside it is the standing-condition clock: for each
standing condition, the UTC time the scheduled run first saw it. It is keyed by
(condition code, order ID) with the scan-level key ``scan`` for the one
condition that concerns no order, and it adds no database table. Deleting the
file only restarts the clocks. A file that exists but cannot be trusted is
never read as "empty" and never rewritten: :func:`read_standing` raises
:class:`StandingStateInvalid` so the run fails loudly and the file stays for the
operator, because silently restarting a clock would let a standing condition
escape escalation by corrupting or truncating its own state.

This module imports only the standard library and
``vicmap_acquire.evidence``, so importing it starts no connection, process or
filesystem work. Standing state is exchanged as plain
``(code, order ID or None)`` tuples so this module never imports
``vicmap_acquire.scheduled`` (no cycle).
"""

from __future__ import annotations

import json
import os
import re
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from vicmap_acquire import evidence

LAST_RUN_FILE_NAME = "last-run.json"
LAST_RUN_SCHEMA_VERSION = 1
# Research A7: the content is closed vocabulary meant for monitors and the
# Phase 13 notifier, which may run as another user.
LAST_RUN_MODE = 0o644
# The eleven keys Phase 11 and 12 wrote. Readers keep accepting this set (D-240).
LAST_RUN_LEGACY_KEYS = frozenset(
    {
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
    }
)
LAST_RUN_KEYS = LAST_RUN_LEGACY_KEYS | {"invocation_id"}
# systemd's $INVOCATION_ID: 128 bits as 32 lowercase hex characters.
INVOCATION_ID_PATTERN = re.compile(r"[0-9a-f]{32}")
STEP_ENTRY_KEYS = frozenset({"step", "outcome", "codes", "order_ids", "report_directory"})
STANDING_ACTION_KEYS = frozenset({"code", "order_id", "first_seen", "escalated"})

# A last-run.json is a few kilobytes; anything near this is not one.
_MAX_READ_BYTES = 1 << 20


class StateWriteFailed(RuntimeError):
    """Closed state-write failure containing no source-controlled detail."""

    code = "state_write_failed"

    def __init__(self) -> None:
        super().__init__(self.code)


def _fsync_directory(directory: Path) -> None:
    """Fsync a directory entry after an atomic replace.

    A private per-module copy, following the convention the report and
    manifest modules already use. Any ``OSError`` is swallowed: the rename
    has already happened, and this only strengthens durability.
    """

    try:
        descriptor = os.open(directory, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(descriptor)
    except OSError:
        pass
    finally:
        try:
            os.close(descriptor)
        except OSError:
            pass


def _write_json_atomic(
    directory: Path, name: str, payload: Mapping[str, object], *, mode: int
) -> None:
    """Durably write canonical JSON to ``directory/name``.

    Canonical means sorted keys, compact separators, ASCII only and a trailing
    newline. A non-ASCII value is refused with ``ValueError`` rather than
    escaped, so a leak would be visible instead of hidden. Every ``OSError``
    becomes :class:`StateWriteFailed`; the temp file is unlinked on any
    failure, including ``KeyboardInterrupt``.
    """

    canonical = json.dumps(
        payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )
    if not canonical.isascii():
        raise ValueError("state payload is not pure ASCII")
    directory = Path(directory)
    stem = name[: -len(".json")] if name.endswith(".json") else name
    temp_path: Path | None = None
    try:
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=directory,
                prefix="." + stem + ".",
                suffix=".tmp",
                delete=False,
            ) as handle:
                temp_path = Path(handle.name)
                os.fchmod(handle.fileno(), mode)
                handle.write(canonical + "\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp_path, directory / name)
            temp_path = None
            _fsync_directory(directory)
        finally:
            if temp_path is not None:
                try:
                    os.unlink(temp_path)
                except OSError:
                    pass
    except OSError:
        raise StateWriteFailed() from None


def _timestamp(value: datetime | None, *, nullable: bool) -> str | None:
    if value is None:
        if nullable:
            return None
        raise ValueError("timestamp is required")
    return evidence._require_utc_timestamp(value)


def _codes(values: object, allowed: frozenset[str], name: str) -> list[str]:
    return evidence._sorted_unique(
        values, lambda code: evidence._require_closed(code, allowed, name)
    )


_STEP_CODES = (
    evidence._REASON_CODE_VALUES
    | evidence._SCHEDULED_FAILURE_CODES
    | evidence._SCHEDULED_STANDING_CODES
)


def _step_entry(entry: Mapping[str, object]) -> dict[str, object]:
    if not isinstance(entry, Mapping) or set(entry) != STEP_ENTRY_KEYS:
        raise ValueError("step entry does not have the schema-version-1 keys")
    directory = entry["report_directory"]
    return {
        "step": evidence._require_closed(
            entry["step"], evidence._SCHEDULED_STEPS, "step"
        ),
        "outcome": evidence._require_closed(
            entry["outcome"], evidence._SCHEDULED_STEP_OUTCOMES, "step outcome"
        ),
        "codes": _codes(entry["codes"], _STEP_CODES, "step code"),
        "order_ids": evidence._sorted_unique(
            entry["order_ids"], evidence._require_order_id
        ),
        "report_directory": (
            None if directory is None else evidence._require_report_directory(directory)
        ),
    }


def _standing_action(entry: Mapping[str, object]) -> dict[str, object]:
    if not isinstance(entry, Mapping) or set(entry) != STANDING_ACTION_KEYS:
        raise ValueError("standing action does not have the schema-version-1 keys")
    code = evidence._require_closed(
        entry["code"], evidence._SCHEDULED_STANDING_CODES, "standing code"
    )
    order_id = entry["order_id"]
    if order_id is None:
        if code != "unclassified_mail":
            raise ValueError("only unclassified_mail has no order ID")
    else:
        order_id = evidence._require_order_id(order_id)
    escalated = entry["escalated"]
    if not isinstance(escalated, bool):
        raise ValueError("escalated must be a bool")
    return {
        "code": code,
        "order_id": order_id,
        "first_seen": _timestamp(entry["first_seen"], nullable=True),
        "escalated": escalated,
    }


def build_last_run(
    *,
    outcome: str,
    exit_code: int,
    started_at: datetime,
    finished_at: datetime,
    last_success: datetime | None,
    report_directory: str | None,
    steps: Sequence[Mapping[str, object]],
    failure_codes: Sequence[str],
    failed_order_ids: Sequence[str],
    standing_actions: Sequence[Mapping[str, object]],
    invocation_id: str | None = None,
) -> dict[str, object]:
    """Validate everything against the evidence closed sets and return the
    schema-version-1 payload: exactly ``LAST_RUN_KEYS``.

    Steps are kept in the order given (STEPS order); codes and order IDs are
    sorted and de-duplicated; standing actions are kept in the order given.
    ``invocation_id`` (D-240) is ``None`` or 32 lowercase hex characters.
    """

    if invocation_id is not None and (
        not isinstance(invocation_id, str)
        or INVOCATION_ID_PATTERN.fullmatch(invocation_id) is None
    ):
        raise ValueError("invocation_id is not 32 lowercase hex characters")

    outcome = evidence._require_closed(
        outcome, evidence._SCHEDULED_OUTCOMES, "outcome"
    )
    if (
        isinstance(exit_code, bool)
        or not isinstance(exit_code, int)
        or exit_code != evidence._SCHEDULED_OUTCOME_EXIT_CODES[outcome]
    ):
        raise ValueError("exit_code does not match the outcome")
    if not isinstance(steps, (tuple, list)) or not isinstance(
        standing_actions, (tuple, list)
    ):
        raise ValueError("steps and standing_actions must be sequences")
    payload: dict[str, object] = {
        "schema_version": LAST_RUN_SCHEMA_VERSION,
        "outcome": outcome,
        "exit_code": exit_code,
        "started_at": _timestamp(started_at, nullable=False),
        "finished_at": _timestamp(finished_at, nullable=False),
        "last_success": _timestamp(last_success, nullable=True),
        "report_directory": (
            None
            if report_directory is None
            else evidence._require_report_directory(report_directory)
        ),
        "steps": [_step_entry(entry) for entry in steps],
        "failure_codes": _codes(
            failure_codes,
            evidence._REASON_CODE_VALUES | evidence._SCHEDULED_FAILURE_CODES,
            "failure code",
        ),
        "failed_order_ids": evidence._sorted_unique(
            failed_order_ids, evidence._require_order_id
        ),
        "standing_actions": [_standing_action(entry) for entry in standing_actions],
        "invocation_id": invocation_id,
    }
    names = [entry["step"] for entry in payload["steps"]]  # type: ignore[index]
    if len(set(names)) != len(names):
        raise ValueError("step names must be unique")
    return payload


def write_last_run(config_root: Path, payload: Mapping[str, object]) -> None:
    """Replace ``config_root/last-run.json`` with ``payload`` (D-206).

    Nothing else is written: the previous run's file is the only thing
    replaced and no history is kept.
    """

    if set(payload) != LAST_RUN_KEYS:
        raise ValueError("payload does not have the schema-version-1 keys")
    _write_json_atomic(
        Path(config_root), LAST_RUN_FILE_NAME, payload, mode=LAST_RUN_MODE
    )



def read_last_success(config_root: Path) -> datetime | None:
    """The previous run's ``last_success``, or ``None``.

    ``None`` when the file is absent, unreadable, not valid UTF-8 JSON, not an
    object whose key set equals ``LAST_RUN_KEYS`` or ``LAST_RUN_LEGACY_KEYS``
    (the eleven-key file an earlier release wrote, Pitfall 6), carries a
    ``schema_version`` other than 1, or its ``last_success`` is neither null
    nor a timezone-aware UTC ISO timestamp. It never raises for content: a
    corrupt file reads as stale, the safe direction (research Open Question 5).
    """

    path = Path(config_root) / LAST_RUN_FILE_NAME
    try:
        with open(path, "rb") as handle:
            raw = handle.read(_MAX_READ_BYTES + 1)
        if len(raw) > _MAX_READ_BYTES:
            return None
        document = json.loads(raw.decode("utf-8"))
    except (OSError, UnicodeError, ValueError, RecursionError):
        return None
    if not isinstance(document, dict) or set(document) not in (
        LAST_RUN_KEYS,
        LAST_RUN_LEGACY_KEYS,
    ):
        return None
    version = document["schema_version"]
    if isinstance(version, bool) or version != LAST_RUN_SCHEMA_VERSION:
        return None
    value = document["last_success"]
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    if parsed.tzinfo is None or parsed.utcoffset() != timedelta(0):
        return None
    return parsed.astimezone(timezone.utc)



class LastRunInvalid(RuntimeError):
    """``last-run.json`` bytes cannot be trusted. Closed fault: the code is
    fixed and nothing from the file rides along."""

    code = "last_run_invalid"

    def __init__(self) -> None:
        super().__init__(self.code)


@dataclass(frozen=True)
class LastRunRecord:
    """One fully re-validated ``last-run.json`` (the notifier's view of it).

    Timestamps are UTC datetimes. ``steps`` holds the validated step dicts;
    ``standing_actions`` holds ``(code, order ID or None, first_seen or None,
    escalated)``. ``invocation_id`` is ``None`` for an eleven-key legacy file
    and for a run that was not started by systemd.
    """

    outcome: str
    exit_code: int
    started_at: datetime
    finished_at: datetime
    last_success: datetime | None
    report_directory: str | None
    steps: tuple[dict[str, object], ...]
    failure_codes: tuple[str, ...]
    failed_order_ids: tuple[str, ...]
    standing_actions: tuple[tuple[str, str | None, datetime | None, bool], ...]
    invocation_id: str | None


def _parse_utc(value: object) -> datetime:
    if not isinstance(value, str):
        raise ValueError("timestamp must be a string")
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None or parsed.utcoffset() != timedelta(0):
        raise ValueError("timestamp must be UTC")
    return parsed.astimezone(timezone.utc)


def parse_last_run(raw: bytes) -> LastRunRecord:
    """Parse and fully re-validate the bytes of a ``last-run.json``.

    One pass, no partial trust: the document must be bounded, pure ASCII,
    UTF-8 JSON without duplicate keys or non-finite constants, an object whose
    key set is ``LAST_RUN_KEYS`` or ``LAST_RUN_LEGACY_KEYS`` with an integer
    ``schema_version`` of 1, and every value must survive being rebuilt through
    :func:`build_last_run` into exactly the document it came from. Any fault
    raises :class:`LastRunInvalid`, so a record is either entirely trusted or
    not trusted at all (D-241: nothing is salvaged from a bad file).
    """

    try:
        if not isinstance(raw, (bytes, bytearray)):
            raise ValueError("raw record must be bytes")
        if len(raw) > _MAX_READ_BYTES:
            raise ValueError("last-run file is too large")
        if not bytes(raw).isascii():
            raise ValueError("last-run file is not pure ASCII")
        document = json.loads(
            bytes(raw).decode("utf-8"),
            object_pairs_hook=_no_duplicate_json_keys,
            parse_constant=_reject_constant,
        )
        if not isinstance(document, dict):
            raise ValueError("last-run file is not an object")
        keys = set(document)
        if keys == LAST_RUN_KEYS:
            legacy = False
        elif keys == LAST_RUN_LEGACY_KEYS:
            legacy = True
        else:
            raise ValueError("last-run file does not have the schema-version-1 keys")
        version = document["schema_version"]
        if (
            isinstance(version, bool)
            or not isinstance(version, int)
            or version != LAST_RUN_SCHEMA_VERSION
        ):
            raise ValueError("unsupported schema version")
        started_at = _parse_utc(document["started_at"])
        finished_at = _parse_utc(document["finished_at"])
        last_success = (
            None
            if document["last_success"] is None
            else _parse_utc(document["last_success"])
        )
        entries = document["standing_actions"]
        if not isinstance(entries, list):
            raise ValueError("standing_actions must be a list")
        standing_input: list[dict[str, object]] = []
        for entry in entries:
            if not isinstance(entry, dict) or set(entry) != STANDING_ACTION_KEYS:
                raise ValueError("standing action does not have the schema-version-1 keys")
            first_seen = entry["first_seen"]
            standing_input.append(
                {
                    **entry,
                    "first_seen": None if first_seen is None else _parse_utc(first_seen),
                }
            )
        invocation_id = None if legacy else document["invocation_id"]
        rebuilt = build_last_run(
            outcome=document["outcome"],
            exit_code=document["exit_code"],
            started_at=started_at,
            finished_at=finished_at,
            last_success=last_success,
            report_directory=document["report_directory"],
            steps=document["steps"],
            failure_codes=document["failure_codes"],
            failed_order_ids=document["failed_order_ids"],
            standing_actions=standing_input,
            invocation_id=invocation_id,
        )
        expected = dict(document)
        if legacy:
            expected["invocation_id"] = None
        if rebuilt != expected:
            raise ValueError("last-run file is not in canonical form")
        return LastRunRecord(
            outcome=rebuilt["outcome"],  # type: ignore[arg-type]
            exit_code=rebuilt["exit_code"],  # type: ignore[arg-type]
            started_at=started_at,
            finished_at=finished_at,
            last_success=last_success,
            report_directory=rebuilt["report_directory"],  # type: ignore[arg-type]
            steps=tuple(rebuilt["steps"]),  # type: ignore[arg-type]
            failure_codes=tuple(rebuilt["failure_codes"]),  # type: ignore[arg-type]
            failed_order_ids=tuple(rebuilt["failed_order_ids"]),  # type: ignore[arg-type]
            standing_actions=tuple(
                (
                    entry["code"],  # type: ignore[arg-type]
                    entry["order_id"],  # type: ignore[arg-type]
                    entry["first_seen"],  # type: ignore[arg-type]
                    entry["escalated"],  # type: ignore[arg-type]
                )
                for entry in standing_input
            ),
            invocation_id=invocation_id,  # type: ignore[arg-type]
        )
    except (UnicodeError, ValueError, RecursionError, KeyError, TypeError):
        raise LastRunInvalid() from None


# ------------------------------------------------------------ standing.json

STANDING_FILE_NAME = "standing.json"
STANDING_SCHEMA_VERSION = 1
# Not read by monitors: only the orchestrator's own clocks live here. D-232 (makes
# D-222 achievable): 0640 so operators in the service group can read it without
# sudo; it holds closed-vocabulary codes, validated order IDs and timestamps only.
STANDING_MODE = 0o640
STANDING_KEYS = frozenset({"schema_version", "conditions"})
CONDITION_KEYS = frozenset({"code", "key", "first_seen"})
# The key of the one standing condition that concerns no order (D-196).
SCAN_KEY = "scan"
# Bounds what a corrupted or hostile file can make this process hold.
MAX_STANDING_CONDITIONS = 10000

_AWAITING_OPERATOR_ZIP = "awaiting_operator_zip"
_UNCLASSIFIED_MAIL = "unclassified_mail"
# A condition renders to well under 200 bytes.
_MAX_STANDING_BYTES = MAX_STANDING_CONDITIONS * 256 + 4096

StandingState = Mapping[tuple[str, "str | None"], datetime]


class StandingStateInvalid(RuntimeError):
    """``standing.json`` exists but cannot be trusted. Closed fault: the code
    is fixed and no path or file content rides along."""

    code = "standing_state_invalid"

    def __init__(self) -> None:
        super().__init__(self.code)


def _no_duplicate_json_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def _reject_constant(_name: str) -> object:
    raise ValueError("non-finite JSON constant")


def _condition_key(code: str, order_id: str | None) -> str:
    """The file key for a (code, order ID) condition, or ``ValueError``."""

    evidence._require_closed(code, evidence._SCHEDULED_STANDING_CODES, "standing code")
    if code == _UNCLASSIFIED_MAIL:
        if order_id is not None:
            raise ValueError("unclassified_mail is a scan-level condition")
        return SCAN_KEY
    if order_id is None or order_id == SCAN_KEY:
        raise ValueError("an order condition needs an order ID, not the scan key")
    return evidence._require_order_id(order_id)


def _parse_condition(entry: object) -> tuple[tuple[str, str | None], datetime]:
    if not isinstance(entry, dict) or set(entry) != CONDITION_KEYS:
        raise ValueError("condition does not have the schema-version-1 keys")
    code, key, first_seen = entry["code"], entry["key"], entry["first_seen"]
    if not isinstance(code, str) or not isinstance(key, str):
        raise ValueError("code and key must be strings")
    evidence._require_closed(code, evidence._SCHEDULED_STANDING_CODES, "standing code")
    if code == _UNCLASSIFIED_MAIL:
        if key != SCAN_KEY:
            raise ValueError("unclassified_mail is keyed by the scan key only")
        order_id = None
    else:
        order_id = key
        _condition_key(code, order_id)
    if not isinstance(first_seen, str):
        raise ValueError("first_seen must be a string")
    parsed = datetime.fromisoformat(first_seen)
    if parsed.tzinfo is None or parsed.utcoffset() != timedelta(0):
        raise ValueError("first_seen must be a UTC timestamp")
    return (code, order_id), parsed.astimezone(timezone.utc)


def read_standing(config_root: Path) -> dict[tuple[str, str | None], datetime]:
    """Read ``config_root/standing.json`` into ``{(code, order ID or None): first_seen}``.

    An absent file is an empty state (the first run, or an operator deleted it
    to restart the clocks). Anything else that is not exactly a valid
    schema-version-1 file -- unreadable, not UTF-8 JSON, duplicate keys,
    unknown or extra keys, another version, a code outside the two standing
    codes, an order condition without a safe order ID, ``unclassified_mail``
    with any key but ``scan``, a naive or non-UTC timestamp, a repeated
    (code, key) or more than :data:`MAX_STANDING_CONDITIONS` entries -- raises
    :class:`StandingStateInvalid`. It never returns a partial state.
    """

    path = Path(config_root) / STANDING_FILE_NAME
    try:
        with open(path, "rb") as handle:
            raw = handle.read(_MAX_STANDING_BYTES + 1)
    except FileNotFoundError:
        return {}
    except OSError:
        raise StandingStateInvalid() from None
    try:
        if len(raw) > _MAX_STANDING_BYTES:
            raise ValueError("standing file is too large")
        document = json.loads(
            raw.decode("utf-8"),
            object_pairs_hook=_no_duplicate_json_keys,
            parse_constant=_reject_constant,
        )
        if not isinstance(document, dict) or set(document) != STANDING_KEYS:
            raise ValueError("standing file does not have the schema-version-1 keys")
        version = document["schema_version"]
        if (
            isinstance(version, bool)
            or not isinstance(version, int)
            or version != STANDING_SCHEMA_VERSION
        ):
            raise ValueError("unsupported schema version")
        conditions = document["conditions"]
        if not isinstance(conditions, list) or len(conditions) > MAX_STANDING_CONDITIONS:
            raise ValueError("conditions must be a bounded list")
        state: dict[tuple[str, str | None], datetime] = {}
        for entry in conditions:
            key, first_seen = _parse_condition(entry)
            if key in state:
                raise ValueError("duplicate condition")
            state[key] = first_seen
    except (UnicodeError, ValueError, RecursionError):
        raise StandingStateInvalid() from None
    return state


def write_standing(config_root: Path, state: StandingState) -> None:
    """Replace ``config_root/standing.json`` with ``state`` (mode ``STANDING_MODE``, 0640).

    Conditions are written sorted by (code, key) in canonical JSON, through
    the same atomic idiom as ``last-run.json``. A state this module would
    refuse to read back raises ``ValueError`` instead of being written; a
    filesystem fault raises :class:`StateWriteFailed`.
    """

    if len(state) > MAX_STANDING_CONDITIONS:
        raise ValueError("too many standing conditions")
    conditions = sorted(
        (
            {
                "code": code,
                "key": _condition_key(code, order_id),
                "first_seen": evidence._require_utc_timestamp(first_seen),
            }
            for (code, order_id), first_seen in state.items()
        ),
        key=lambda item: (item["code"], item["key"]),
    )
    payload = {"schema_version": STANDING_SCHEMA_VERSION, "conditions": conditions}
    _write_json_atomic(
        Path(config_root), STANDING_FILE_NAME, payload, mode=STANDING_MODE
    )
