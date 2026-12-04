"""Retention planners and guarded deleters (RET-01, RET-02, D-210, D-215).

RED-phase skeleton: the names and shapes exist so the tests load; every
behaviour raises ``NotImplementedError`` until the GREEN commit.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

SUPERSEDED_PREFIX = "superseded-"
SUPERSEDED_NAME = re.compile(r"superseded-([0-9]{8}T[0-9]{12}Z)")
REPORT_NAME = re.compile(r"[0-9]{8}T[0-9]{12}Z")
REPORT_NAME_SHAPE = re.compile(r"[0-9]{8}T")
ORDER_ID = re.compile(r"[A-Za-z0-9]+")
PROVENANCE_SUFFIX = ".provenance.json"

KIND_SUPERSEDED = "superseded"
KIND_REPORT = "report"

WOULD_DELETE = "would_delete"
DELETED = "deleted"
KEPT_WITHIN_KEEP = "kept_within_keep"
KEPT_TOO_RECENT = "kept_too_recent"
KEPT_CHANGED = "kept_changed"
ANOMALY = "anomaly"


@dataclass(frozen=True)
class RetentionItem:
    kind: str
    name: str
    order_id: str | None
    timestamp: datetime | None
    byte_count: int
    disposition: str

    @property
    def candidate(self) -> bool:
        return self.disposition == WOULD_DELETE


class RetentionDeleteFailed(RuntimeError):
    code = "retention_delete_failed"


def parse_report_timestamp(name: str) -> datetime | None:
    raise NotImplementedError


def plan_superseded(artifacts_dir: Path, *, keep: int) -> tuple[RetentionItem, ...]:
    raise NotImplementedError


def plan_reports(
    report_root: Path, *, now: datetime, older_than_days: int
) -> tuple[RetentionItem, ...]:
    raise NotImplementedError


def delete_superseded(artifacts_dir: Path, item: RetentionItem) -> bool:
    raise NotImplementedError


def delete_report_directory(report_root: Path, item: RetentionItem) -> bool:
    raise NotImplementedError
