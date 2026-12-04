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

The file is written with the same atomic idiom as the reports: a temp file in
the same directory, flushed, fsynced, renamed over the target, then the
directory fsynced. A failed write raises :class:`StateWriteFailed`, a closed
fault carrying no path text, and leaves no temp file behind.

Reading never raises for content: a file that is absent, unreadable, not the
schema-version-1 shape or carrying a malformed timestamp reads as "no
``last_success``", the stale direction (research Open Question 5).

This module imports only the standard library and
``vicmap_acquire.evidence``, so importing it starts no connection, process or
filesystem work.
"""

from __future__ import annotations

import json
import os
import tempfile
from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta, timezone
from pathlib import Path

from vicmap_acquire import evidence

LAST_RUN_FILE_NAME = "last-run.json"
LAST_RUN_SCHEMA_VERSION = 1
# Research A7: the content is closed vocabulary meant for monitors and the
# Phase 13 notifier, which may run as another user.
LAST_RUN_MODE = 0o644
LAST_RUN_KEYS = frozenset(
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
) -> dict[str, object]:
    """Validate everything against the evidence closed sets and return the
    schema-version-1 payload: exactly ``LAST_RUN_KEYS``.

    Steps are kept in the order given (STEPS order); codes and order IDs are
    sorted and de-duplicated; standing actions are kept in the order given.
    """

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
    object whose key set equals ``LAST_RUN_KEYS``, carries a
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
    if not isinstance(document, dict) or set(document) != LAST_RUN_KEYS:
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
