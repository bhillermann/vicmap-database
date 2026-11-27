"""Which staging tables an explicit prune may drop (review WR-03, D-168).

Every staging attempt discovers afresh and stages into
``<target>_<run_ts>`` (D-48), so a failed or interrupted run leaves its
tables in the staging schema for good; the batch only lists them (D-168).
``prune_staging.py`` is the operator's explicit, list-only-by-default tool
for removing them, and this module is its pure decision: no database, no
clock, no file.

A table is a drop candidate only when all of these hold:

1. its name is a generated staging name, ``<target>_<yyyymmdd>t<hhmmss>z``
   with a real UTC timestamp, so a table the pipeline did not name is never
   touched (``kept_not_generated``);
2. no publication marker exists for its ``(target, run_ts)``. A marked
   table that is still staged is the CONFLICTED case (D-86), which needs
   investigating, not dropping (``kept_published``);
3. its embedded timestamp is strictly older than the threshold, because a
   table staged by hand with ``stage_order.py`` may be waiting for
   ``publish_order.py`` (``kept_too_recent``).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Iterable

_GENERATED_NAME = re.compile(r"([a-z][a-z0-9_]*)_([0-9]{8}t[0-9]{6}z)")
_RUN_TS_FORMAT = "%Y%m%dT%H%M%SZ"

WOULD_DROP = "would_drop"
DROPPED = "dropped"
KEPT_NOT_GENERATED = "kept_not_generated"
KEPT_PUBLISHED = "kept_published"
KEPT_TOO_RECENT = "kept_too_recent"
KEPT_CHANGED = "kept_changed"


@dataclass(frozen=True)
class StagingTableVerdict:
    """One staging table and what the prune would do with it.

    ``target_table`` and ``run_ts`` are set only for a generated name;
    ``run_ts`` is in run-folder form (``20261124T054817Z``)."""

    staging_table: str
    byte_count: int
    target_table: str | None
    run_ts: str | None
    disposition: str

    @property
    def candidate(self) -> bool:
        return self.disposition == WOULD_DROP


def parse_generated_name(name: str) -> tuple[str, str] | None:
    """``(target_table, run_ts)`` for a generated staging name, else None.

    The timestamp must be a real date and time; ``run_ts`` comes back in
    run-folder form, which is how the publication marker stores it."""

    if not isinstance(name, str):
        return None
    match = _GENERATED_NAME.fullmatch(name)
    if match is None:
        return None
    run_ts = match.group(2).upper()
    try:
        datetime.strptime(run_ts, _RUN_TS_FORMAT)
    except ValueError:
        return None
    return match.group(1), run_ts


def run_ts_time(run_ts: str) -> datetime:
    return datetime.strptime(run_ts, _RUN_TS_FORMAT).replace(tzinfo=timezone.utc)


def plan_prune(
    tables: Iterable[tuple[str, int]],
    *,
    marked: frozenset[tuple[str, str]],
    now: datetime,
    older_than: timedelta,
) -> tuple[StagingTableVerdict, ...]:
    """One verdict per ``(name, byte_count)``, sorted by name.

    ``marked`` holds the ``(target_table, run_ts)`` pairs with a publication
    marker. A candidate's embedded time must be strictly before
    ``now - older_than``; equal is kept."""

    if not isinstance(now, datetime) or now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("now must be timezone-aware")
    if not isinstance(older_than, timedelta) or older_than <= timedelta(0):
        raise ValueError("older_than must be a positive timedelta")
    cutoff = now.astimezone(timezone.utc) - older_than
    verdicts: list[StagingTableVerdict] = []
    for name, byte_count in sorted(tables):
        parsed = parse_generated_name(name)
        if parsed is None:
            verdicts.append(
                StagingTableVerdict(name, byte_count, None, None, KEPT_NOT_GENERATED)
            )
            continue
        target_table, run_ts = parsed
        if (target_table, run_ts) in marked:
            disposition = KEPT_PUBLISHED
        elif run_ts_time(run_ts) >= cutoff:
            disposition = KEPT_TOO_RECENT
        else:
            disposition = WOULD_DROP
        verdicts.append(
            StagingTableVerdict(name, byte_count, target_table, run_ts, disposition)
        )
    return tuple(verdicts)


def marker_pairs(tables: Iterable[tuple[str, int]]) -> tuple[tuple[str, str], ...]:
    """The ``(target_table, run_ts)`` pair of every generated name, for the
    marker read."""

    pairs = []
    for name, _byte_count in sorted(tables):
        parsed = parse_generated_name(name)
        if parsed is not None:
            pairs.append(parsed)
    return tuple(pairs)
