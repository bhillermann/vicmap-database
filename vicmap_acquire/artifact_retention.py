"""Retention planners and guarded deleters for superseded zips, reports and runs.

RET-01 keeps the newest N ``artifacts/superseded-<ts>/`` directories per
order. RET-02 removes ``reports/<ts>/`` directories more than N days old.
RET-04 removes old run directories under ``runs/``. D-210 makes the caller
list first and delete only on request; D-215 makes an anomaly something to
report, never to delete.

Filesystem only, no database. Four rules hold everywhere in this module:

* A symlink is never followed. Entries are judged by ``lstat``
  (``follow_symlinks=False``) and directories are opened with
  ``O_NOFOLLOW | O_DIRECTORY`` relative to their parent descriptor.
* A live ``artifacts/Order_<ID>.zip`` or its sidecar is never considered:
  only names starting with ``superseded-`` are reviewed in ``artifacts/``,
  and only names that look like a report timestamp in ``reports/``.
* Names are checked by regex, then by a real calendar parse, then by an exact
  round trip, before any filesystem call is made with them.
* An anomaly is reported and left alone. A superseded directory is deletable
  only when it holds exactly ``Order_<ID>.zip`` and
  ``Order_<ID>.provenance.json`` as regular files.

The ``runs/`` layout, measured on the real tree, is
``runs/<ORDER_ID>/<run_ts>/`` (the CONTEXT premise that the top level holds
timestamps was wrong; research Pitfall 3). Plain files at the top level, such
as ``runs/.batch.lock``, are not reviewed. A top-level directory that is not
an order ID, a symlink or any other non-directory is an anomaly. Inside an
order directory a real directory named ``<run_ts>`` is a run and a real
directory named ``.tmp-<run_ts>`` is an extraction leftover (kind ``temp``);
everything else is an anomaly. A run or temp directory is deletable only when
strictly more than N days old (D-214).

The proof rule (D-216, operator-selected ``option-keep-latest-proof``): a
published run directory keeps only proof files (``manifest.json``,
``manifest.json.sha256``, ``summary.json`` and ``db_load_*.stderr``, a local
copy of ``batch_local``'s keep list, pinned equal by a test) which
``batch_local.recognise_published`` and ``adopt_tables`` read as evidence.
Per order, the newest run directory that holds only proof files (at least
one, each a regular file) is ``kept_latest_proof`` whatever its age; older
proof-only run directories and old leftovers are deletable. A temp directory
or an anomaly is never the latest proof.

The deleters re-check the entry right before touching it, so a directory that
changed between the plan and the delete is left alone (``False``). A superseded
directory is emptied with two ``unlink`` calls and one ``rmdir`` on directory
descriptors, never ``rmtree``; a report directory goes to ``shutil.rmtree``,
which is descriptor-based and symlink-attack resistant on Linux, and a run
directory to ``shutil.rmtree`` on a descriptor re-opened without following
links. Any ``OSError`` becomes ``RetentionDeleteFailed``, which carries no
path.
"""

from __future__ import annotations

import errno
import os
import re
import shutil
import stat
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from vicmap_acquire.report import report_directory_name

SUPERSEDED_PREFIX = "superseded-"
SUPERSEDED_NAME = re.compile(r"superseded-([0-9]{8}T[0-9]{12}Z)")
REPORT_NAME = re.compile(r"[0-9]{8}T[0-9]{12}Z")
# A name starting this way that fails REPORT_NAME is an anomaly; any other
# name in reports/ is ignored (research Open Question 3).
REPORT_NAME_SHAPE = re.compile(r"[0-9]{8}T")
ORDER_ID = re.compile(r"[A-Za-z0-9]+")
PROVENANCE_SUFFIX = ".provenance.json"
RUN_TS = re.compile(r"[0-9]{8}T[0-9]{6}Z")
TEMP_PREFIX = ".tmp-"
# A local copy of batch_local.KEEP_NAMES and its ``db_load_*.stderr`` rule,
# so this module imports nothing from the batch; a test pins them equal.
PROOF_NAMES = frozenset({"manifest.json", "manifest.json.sha256", "summary.json"})
_PROOF_LOG_PREFIX = "db_load_"
_PROOF_LOG_SUFFIX = ".stderr"
_RUN_TS_FORMAT = "%Y%m%dT%H%M%SZ"

KIND_SUPERSEDED = "superseded"
KIND_REPORT = "report"
KIND_RUN = "run"
KIND_TEMP = "temp"

WOULD_DELETE = "would_delete"
DELETED = "deleted"
KEPT_WITHIN_KEEP = "kept_within_keep"
KEPT_TOO_RECENT = "kept_too_recent"
KEPT_CHANGED = "kept_changed"
KEPT_LATEST_PROOF = "kept_latest_proof"
ANOMALY = "anomaly"

_ZIP_PREFIX = "Order_"
_ZIP_SUFFIX = ".zip"
_O_DIRECTORY_NOFOLLOW = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0)
# An entry that vanished, or was swapped for a link or a file, since planning.
_CHANGED_ERRNOS = frozenset({errno.ENOENT, errno.ELOOP, errno.ENOTDIR})


@dataclass(frozen=True)
class RetentionItem:
    """One reviewed entry and what retention did or would do with it."""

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
    """A deletion failed. Carries no path: ``str(self)`` is the code."""

    code = "retention_delete_failed"

    def __init__(self) -> None:
        super().__init__(self.code)


# -- strict timestamps -------------------------------------------------------


def parse_report_timestamp(name: str) -> datetime | None:
    """The UTC moment a report-directory name encodes, or ``None``.

    ``strptime`` alone is lenient (it reads ``2026112T041025612568Z`` as 2
    November), so the name must first match the exact shape, then parse as a
    real date and time, then round-trip through ``report_directory_name``.
    """

    if not isinstance(name, str) or REPORT_NAME.fullmatch(name) is None:
        return None
    try:
        parsed = datetime.strptime(name, "%Y%m%dT%H%M%S%fZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return None
    if report_directory_name(parsed) != name:
        return None
    return parsed


# -- shared filesystem helpers -----------------------------------------------


def _require_count(value: object, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{label} must be a non-negative integer")
    return value


def _open_root(path: Path) -> int | None:
    """A descriptor on the directory ``path``, or ``None`` when it is missing.

    Any other fault (a symlink, a file, no permission) is raised as the
    ``OSError`` it is: a retention run that cannot see its directory must not
    look like a clean run.
    """

    try:
        return os.open(os.fspath(path), _O_DIRECTORY_NOFOLLOW)
    except FileNotFoundError:
        return None


def _is_real_directory(parent_fd: int, name: str) -> bool:
    """True only for a directory that is not a symlink (lstat, never followed)."""

    try:
        return stat.S_ISDIR(os.stat(name, dir_fd=parent_fd, follow_symlinks=False).st_mode)
    except OSError:
        return False


def _tree_bytes(path: str) -> int:
    """Summed ``lstat`` sizes of ``path`` and everything under it.

    Never follows a symlink: a link counts as the link itself. An entry that
    cannot be read is left out of the total.
    """

    total = 0
    pending = [path]
    while pending:
        current = pending.pop()
        try:
            info = os.lstat(current)
        except OSError:
            continue
        total += info.st_size
        if stat.S_ISDIR(info.st_mode):
            try:
                with os.scandir(current) as entries:
                    pending.extend(entry.path for entry in entries)
            except OSError:
                continue
    return total


# -- superseded zips (RET-01) ------------------------------------------------


@dataclass(frozen=True)
class _Inspection:
    """What was found under one ``superseded-`` name.

    ``timestamp`` is set only for a well-formed name. ``order_id`` is set when
    the contents name exactly one order. ``byte_count`` is set only when the
    contents are exactly the pair of regular files (so a symlink, a missing
    sidecar or an extra file leaves it ``None``).
    """

    name: str
    timestamp: datetime | None
    order_id: str | None
    byte_count: int | None

    @property
    def valid(self) -> bool:
        return self.timestamp is not None and self.byte_count is not None


def _read_pair(directory_fd: int) -> tuple[str | None, int | None]:
    """(order id, bytes) of a directory holding exactly the archived pair."""

    try:
        names = os.listdir(directory_fd)
    except OSError:
        return None, None
    zips = [n for n in names if n.startswith(_ZIP_PREFIX) and n.endswith(_ZIP_SUFFIX)]
    if len(zips) != 1:
        return None, None
    order_id = zips[0][len(_ZIP_PREFIX) : -len(_ZIP_SUFFIX)]
    if ORDER_ID.fullmatch(order_id) is None:
        return None, None
    expected = {
        f"{_ZIP_PREFIX}{order_id}{_ZIP_SUFFIX}",
        f"{_ZIP_PREFIX}{order_id}{PROVENANCE_SUFFIX}",
    }
    if set(names) != expected:
        return order_id, None
    total = 0
    for member in names:
        try:
            info = os.stat(member, dir_fd=directory_fd, follow_symlinks=False)
        except OSError:
            return order_id, None
        if not stat.S_ISREG(info.st_mode):
            return order_id, None
        total += info.st_size
    return order_id, total


def _inspect_superseded(parent_fd: int, name: str) -> _Inspection:
    match = SUPERSEDED_NAME.fullmatch(name)
    timestamp = parse_report_timestamp(match.group(1)) if match is not None else None
    try:
        if not stat.S_ISDIR(os.stat(name, dir_fd=parent_fd, follow_symlinks=False).st_mode):
            return _Inspection(name, timestamp, None, None)
        directory_fd = os.open(name, _O_DIRECTORY_NOFOLLOW, dir_fd=parent_fd)
    except OSError:
        return _Inspection(name, timestamp, None, None)
    try:
        order_id, byte_count = _read_pair(directory_fd)
    finally:
        os.close(directory_fd)
    return _Inspection(name, timestamp, order_id, byte_count)


def plan_superseded(artifacts_dir: Path, *, keep: int) -> tuple[RetentionItem, ...]:
    """Review every ``superseded-`` entry under ``artifacts_dir`` (RET-01).

    Per order, the ``keep`` newest valid directories (by the parsed
    timestamp) are ``kept_within_keep`` and the rest ``would_delete``. An
    entry under a ``superseded-`` name that is not a real directory with a
    strict timestamp and exactly the archived pair is an ``anomaly``, never
    counted toward ``keep`` and never a candidate. Nothing else in the
    directory is reviewed. Read-only. A missing directory gives ``()``.
    """

    keep = _require_count(keep, "keep")
    parent_fd = _open_root(artifacts_dir)
    if parent_fd is None:
        return ()
    try:
        inspections = [
            _inspect_superseded(parent_fd, name)
            for name in os.listdir(parent_fd)
            if name.startswith(SUPERSEDED_PREFIX)
        ]
    finally:
        os.close(parent_fd)

    items = [
        RetentionItem(KIND_SUPERSEDED, inspected.name, None, None, 0, ANOMALY)
        for inspected in inspections
        if not inspected.valid
    ]
    groups: dict[str, list[_Inspection]] = {}
    for inspected in inspections:
        if inspected.valid:
            groups.setdefault(inspected.order_id, []).append(inspected)
    for order_id, group in groups.items():
        group.sort(key=lambda found: found.timestamp, reverse=True)
        for position, inspected in enumerate(group):
            items.append(
                RetentionItem(
                    KIND_SUPERSEDED,
                    inspected.name,
                    order_id,
                    inspected.timestamp,
                    inspected.byte_count,
                    KEPT_WITHIN_KEEP if position < keep else WOULD_DELETE,
                )
            )
    return tuple(sorted(items, key=lambda item: (item.kind, item.order_id or "", item.name)))


# -- report directories (RET-02) ---------------------------------------------


def plan_reports(
    report_root: Path, *, now: datetime, older_than_days: int
) -> tuple[RetentionItem, ...]:
    """Review every report-named entry under ``report_root`` (RET-02).

    A report-named real directory is ``would_delete`` only when it is
    strictly more than ``older_than_days`` old at ``now``; exactly that old,
    newer, and future-dated ones are ``kept_too_recent``. A report-named
    entry that is a link or a file, a real date that is not a directory and
    any name starting with eight digits and ``T`` that is not a report name
    is an ``anomaly``. Every other name is ignored. Read-only. A missing
    directory gives ``()``.
    """

    if not isinstance(now, datetime) or now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("now must be timezone-aware")
    older_than_days = _require_count(older_than_days, "older_than_days")
    limit = timedelta(days=older_than_days)
    root_fd = _open_root(report_root)
    if root_fd is None:
        return ()
    root = os.fspath(report_root)
    try:
        items = []
        for name in os.listdir(root_fd):
            if REPORT_NAME.fullmatch(name) is None and REPORT_NAME_SHAPE.match(name) is None:
                continue
            timestamp = parse_report_timestamp(name)
            if timestamp is None or not _is_real_directory(root_fd, name):
                items.append(RetentionItem(KIND_REPORT, name, None, None, 0, ANOMALY))
                continue
            disposition = WOULD_DELETE if now - timestamp > limit else KEPT_TOO_RECENT
            items.append(
                RetentionItem(
                    KIND_REPORT,
                    name,
                    None,
                    timestamp,
                    _tree_bytes(os.path.join(root, name)),
                    disposition,
                )
            )
    finally:
        os.close(root_fd)
    return tuple(sorted(items, key=lambda item: (item.kind, item.order_id or "", item.name)))


# -- guarded deleters --------------------------------------------------------


def _superseded_candidate(item: RetentionItem) -> None:
    """Refuse an item that is not a would-delete superseded directory.

    A caller error (``ValueError``), raised before any filesystem call, so a
    forged name such as ``../x`` can never reach a path.
    """

    match = SUPERSEDED_NAME.fullmatch(item.name) if isinstance(item, RetentionItem) else None
    if (
        match is None
        or item.kind != KIND_SUPERSEDED
        or not item.candidate
        or parse_report_timestamp(match.group(1)) is None
        or not isinstance(item.order_id, str)
        or ORDER_ID.fullmatch(item.order_id) is None
    ):
        raise ValueError("not a deletable superseded directory")


def delete_superseded(artifacts_dir: Path, item: RetentionItem) -> bool:
    """Delete one planned superseded directory; ``False`` if it changed.

    Re-opens the parent and the entry without following links and re-checks
    that the directory still holds exactly the pair for the planned order. It
    then unlinks the two files and removes the directory with descriptors
    (never ``rmtree``). Returns ``False``, touching nothing, when the entry
    vanished, became a link or a file, or no longer holds exactly the pair. A
    parent that is not writable fails before anything is unlinked, so a
    directory is never left half emptied by a permission fault. An
    ``OSError`` raises ``RetentionDeleteFailed``.
    """

    _superseded_candidate(item)
    try:
        parent_fd = _open_root(artifacts_dir)
    except OSError:
        raise RetentionDeleteFailed() from None
    if parent_fd is None:
        return False
    try:
        try:
            if not stat.S_ISDIR(os.stat(item.name, dir_fd=parent_fd, follow_symlinks=False).st_mode):
                return False
            directory_fd = os.open(item.name, _O_DIRECTORY_NOFOLLOW, dir_fd=parent_fd)
        except OSError as error:
            if error.errno in _CHANGED_ERRNOS:
                return False
            raise RetentionDeleteFailed() from None
        try:
            order_id, byte_count = _read_pair(directory_fd)
            if order_id != item.order_id or byte_count is None:
                return False
            if not os.access(".", os.W_OK | os.X_OK, dir_fd=parent_fd):
                raise RetentionDeleteFailed()
            os.unlink(f"{_ZIP_PREFIX}{order_id}{_ZIP_SUFFIX}", dir_fd=directory_fd)
            os.unlink(f"{_ZIP_PREFIX}{order_id}{PROVENANCE_SUFFIX}", dir_fd=directory_fd)
            os.rmdir(item.name, dir_fd=parent_fd)
            return True
        except OSError:
            raise RetentionDeleteFailed() from None
        finally:
            os.close(directory_fd)
    finally:
        os.close(parent_fd)


def delete_report_directory(report_root: Path, item: RetentionItem) -> bool:
    """Delete one planned report directory; ``False`` if it changed.

    Re-checks the name and that the entry is still a real directory (lstat),
    then ``shutil.rmtree``. A caller passing anything but a would-delete
    report item is a ``ValueError``. An ``OSError`` raises
    ``RetentionDeleteFailed``.
    """

    if (
        not isinstance(item, RetentionItem)
        or item.kind != KIND_REPORT
        or not item.candidate
        or parse_report_timestamp(item.name) is None
    ):
        raise ValueError("not a deletable report directory")
    path = os.path.join(os.fspath(report_root), item.name)
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return False
    except OSError:
        raise RetentionDeleteFailed() from None
    if not stat.S_ISDIR(info.st_mode):
        return False
    try:
        shutil.rmtree(path)
    except OSError:
        raise RetentionDeleteFailed() from None
    return True


# -- run directories (RET-04) ------------------------------------------------


def parse_run_timestamp(name: str) -> datetime | None:
    """The UTC moment a run-directory name encodes, or ``None``.

    Same discipline as ``parse_report_timestamp``: the exact shape, then a
    real calendar parse, then an exact round trip.
    """

    if not isinstance(name, str) or RUN_TS.fullmatch(name) is None:
        return None
    try:
        parsed = datetime.strptime(name, _RUN_TS_FORMAT).replace(tzinfo=timezone.utc)
    except ValueError:
        return None
    if parsed.strftime(_RUN_TS_FORMAT) != name:
        return None
    return parsed


def _proof_name(name: str) -> bool:
    return name in PROOF_NAMES or (
        name.startswith(_PROOF_LOG_PREFIX) and name.endswith(_PROOF_LOG_SUFFIX)
    )


def _holds_only_proof(parent_fd: int, name: str) -> bool:
    """True for a real directory of one or more regular proof files."""

    try:
        directory_fd = os.open(name, _O_DIRECTORY_NOFOLLOW, dir_fd=parent_fd)
    except OSError:
        return False
    try:
        members = os.listdir(directory_fd)
        if not members:
            return False
        for member in members:
            if not _proof_name(member):
                return False
            info = os.stat(member, dir_fd=directory_fd, follow_symlinks=False)
            if not stat.S_ISREG(info.st_mode):
                return False
        return True
    except OSError:
        return False
    finally:
        os.close(directory_fd)


def _run_entry(name: str) -> tuple[str, datetime] | None:
    """``(kind, moment)`` for a strict run or temp directory name, else None."""

    moment = parse_run_timestamp(name)
    if moment is not None:
        return KIND_RUN, moment
    if name.startswith(TEMP_PREFIX):
        moment = parse_run_timestamp(name[len(TEMP_PREFIX) :])
        if moment is not None:
            return KIND_TEMP, moment
    return None


def _plan_order(
    root: str, order_fd: int, order_id: str, *, now: datetime, limit: timedelta
) -> list[RetentionItem]:
    runs = []
    items = []
    for name in os.listdir(order_fd):
        entry = _run_entry(name)
        if entry is None or not _is_real_directory(order_fd, name):
            items.append(RetentionItem(KIND_RUN, name, order_id, None, 0, ANOMALY))
            continue
        kind, moment = entry
        proof_only = kind == KIND_RUN and _holds_only_proof(order_fd, name)
        runs.append((moment, name, kind, proof_only))
    proofs = [moment for moment, _name, _kind, proof_only in runs if proof_only]
    latest_proof = max(proofs) if proofs else None
    for moment, name, kind, proof_only in runs:
        if proof_only and moment == latest_proof:
            disposition = KEPT_LATEST_PROOF
        elif now - moment > limit:
            disposition = WOULD_DELETE
        else:
            disposition = KEPT_TOO_RECENT
        items.append(
            RetentionItem(
                kind,
                name,
                order_id,
                moment,
                _tree_bytes(os.path.join(root, order_id, name)),
                disposition,
            )
        )
    return items


def plan_runs(
    run_root: Path, *, now: datetime, older_than_days: int
) -> tuple[RetentionItem, ...]:
    """Review every order and run directory under ``run_root`` (RET-04).

    A real directory named like an order ID is descended; a plain file at the
    top level is ignored (``.batch.lock``), and every other entry (a
    directory that is not an order ID, a symlink, any non-regular file) is an
    ``anomaly``. Inside an order directory a real directory named
    ``<run_ts>`` or ``.tmp-<run_ts>`` with a strict timestamp is a ``run`` or
    ``temp`` item, ``would_delete`` only when strictly more than
    ``older_than_days`` old at ``now`` and ``kept_too_recent`` otherwise
    (exactly that old and future-dated included), except that the newest
    proof-only run of each order is ``kept_latest_proof`` (D-216). Every other
    entry is an ``anomaly``. Read-only. A missing directory gives ``()``.
    """

    if not isinstance(now, datetime) or now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("now must be timezone-aware")
    older_than_days = _require_count(older_than_days, "older_than_days")
    limit = timedelta(days=older_than_days)
    root_fd = _open_root(run_root)
    if root_fd is None:
        return ()
    root = os.fspath(run_root)
    try:
        items: list[RetentionItem] = []
        for name in os.listdir(root_fd):
            try:
                mode = os.stat(name, dir_fd=root_fd, follow_symlinks=False).st_mode
            except OSError:
                items.append(RetentionItem(KIND_RUN, name, None, None, 0, ANOMALY))
                continue
            if stat.S_ISREG(mode):
                continue
            if not stat.S_ISDIR(mode) or ORDER_ID.fullmatch(name) is None:
                items.append(RetentionItem(KIND_RUN, name, None, None, 0, ANOMALY))
                continue
            try:
                order_fd = os.open(name, _O_DIRECTORY_NOFOLLOW, dir_fd=root_fd)
            except OSError as error:
                if error.errno not in _CHANGED_ERRNOS:
                    raise
                items.append(RetentionItem(KIND_RUN, name, None, None, 0, ANOMALY))
                continue
            try:
                items.extend(_plan_order(root, order_fd, name, now=now, limit=limit))
            finally:
                os.close(order_fd)
    finally:
        os.close(root_fd)
    return tuple(sorted(items, key=lambda item: (item.kind, item.order_id or "", item.name)))


def _run_candidate(item: RetentionItem) -> None:
    """Refuse an item that is not a would-delete run or temp directory.

    A caller error (``ValueError``) raised before any filesystem call, so a
    forged name or order ID such as ``../x`` can never reach a path.
    """

    if (
        not isinstance(item, RetentionItem)
        or not item.candidate
        or not isinstance(item.name, str)
        or not isinstance(item.order_id, str)
        or ORDER_ID.fullmatch(item.order_id) is None
    ):
        raise ValueError("not a deletable run directory")
    if item.kind == KIND_RUN:
        valid = parse_run_timestamp(item.name) is not None
    elif item.kind == KIND_TEMP:
        valid = item.name.startswith(TEMP_PREFIX) and (
            parse_run_timestamp(item.name[len(TEMP_PREFIX) :]) is not None
        )
    else:
        valid = False
    if not valid:
        raise ValueError("not a deletable run directory")


def delete_run_directory(run_root: Path, item: RetentionItem) -> bool:
    """Delete one planned run or temp directory; ``False`` if it changed.

    Re-checks both names and that the order directory and the run directory
    are still real directories (lstat, never followed), then
    ``shutil.rmtree`` on the run directory through a descriptor on the
    re-opened order directory, so a swap after the check cannot redirect it.
    The (possibly emptied) order directory is left in place. A caller passing
    anything but a would-delete run or temp item is a ``ValueError``. An
    ``OSError`` raises ``RetentionDeleteFailed``.
    """

    _run_candidate(item)
    try:
        root_fd = _open_root(run_root)
    except OSError:
        raise RetentionDeleteFailed() from None
    if root_fd is None:
        return False
    try:
        try:
            if not stat.S_ISDIR(
                os.stat(item.order_id, dir_fd=root_fd, follow_symlinks=False).st_mode
            ):
                return False
            order_fd = os.open(item.order_id, _O_DIRECTORY_NOFOLLOW, dir_fd=root_fd)
        except OSError as error:
            if error.errno in _CHANGED_ERRNOS:
                return False
            raise RetentionDeleteFailed() from None
        try:
            try:
                if not stat.S_ISDIR(
                    os.stat(item.name, dir_fd=order_fd, follow_symlinks=False).st_mode
                ):
                    return False
            except OSError as error:
                if error.errno in _CHANGED_ERRNOS:
                    return False
                raise RetentionDeleteFailed() from None
            try:
                shutil.rmtree(item.name, dir_fd=order_fd)
            except OSError:
                raise RetentionDeleteFailed() from None
            return True
        finally:
            os.close(order_fd)
    finally:
        os.close(root_fd)
