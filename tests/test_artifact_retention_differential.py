"""Differential test: retention eligibility vs an independent oracle (RET-01, RET-02, RET-04).

CRITICAL PROPERTY OF THIS FILE (state it here so a future refactor does not
casually undo it): the oracle below (every ``_oracle_*`` function) MUST stay
independent of ``vicmap_acquire.artifact_retention``. It re-derives the
decisions from the CONTEXT text alone, with its OWN code and its OWN literal
tables, working from an abstract description of the tree and never from the
disk the code under test reads:

* RET-01 / D-215: a ``superseded-`` entry is deletable only when it is a real
  directory named ``superseded-`` plus a real timestamp, holding exactly
  ``Order_<ID>.zip`` and ``Order_<ID>.provenance.json`` as regular files.
  Anything else under a ``superseded-`` name is an anomaly. Per order, the
  ``keep`` newest valid ones (by timestamp) are kept; anomalies never count.
  Names that do not start with ``superseded-`` are not reviewed at all.
* RET-02 / D-215: a report-named entry (eight digits, ``T``, twelve digits,
  ``Z``, and a real date and time) that is a real directory is deleted only
  when it is strictly more than ``days`` days old, kept otherwise (a future
  date included). A report-named entry that is not a real directory, a real
  timestamp that is not a real directory, and any name that starts with eight
  digits and ``T`` without being a report name, is an anomaly. Every other
  name is ignored.

* RET-04 / D-214 / D-216: ``runs/`` holds order IDs at the top level and run
  timestamps at the second level, ``runs/<ORDER>/<run_ts>/``. A plain file at
  the top level is ignored (``.batch.lock``); a directory whose name is not
  letters and digits, a symlink, or anything else that is not a real
  directory is an anomaly, and an order directory is descended only when it is
  a real directory. Inside it a real directory named ``<run_ts>`` (a real
  date, fourteen digits, ``T``, ``Z``) is a run and a real directory named
  ``.tmp-<run_ts>`` is a temp leftover; every other entry is an anomaly.
  A run or temp directory is deleted only when strictly more than ``days``
  days old; exactly that old, newer and future-dated ones are kept. The
  operator-selected proof rule (option-keep-latest-proof): among an order's
  run directories that hold only proof files (``manifest.json``,
  ``manifest.json.sha256``, ``summary.json`` and ``db_load_*.stderr``, each a
  regular file, and at least one of them), the newest by timestamp is kept
  whatever its age; the older ones and every other old run and temp
  directory are deleted. Temp directories and anomalies are never the latest
  proof.

The oracle slices digits and builds ``datetime(year, month, ...)`` itself
instead of using ``strptime`` or the module's regexes, compares contents as
sets, sorts integer tuples and measures age in integer microseconds from
``date.toordinal``. It never imports ``report_directory_name``.

If this file ever imports anything but ``plan_superseded``, ``plan_reports``,
``plan_runs``, ``parse_report_timestamp`` and ``parse_run_timestamp`` from ``artifact_retention`` -- even for
deduplication -- it proves nothing anymore. ``ImportIndependenceTest``
enforces it via ``ast`` inspection of this module's own source.

Disagreement accounting, with the code as the subject:

* leak: the code would delete (or parse as a report name) where the oracle
  keeps it, calls it an anomaly or ignores it. The dangerous direction; zero.
* strand: the code keeps where the oracle deletes. Bounded by
  ``STRAND_BASELINE``.
* other: every remaining disagreement (anomaly versus ignored, versus kept,
  or a different order, timestamp or byte count). Zero.

``_disagreement_counts`` takes the callables under test, so a scratch script
can run weakened mutants through the very same cases.
"""

from __future__ import annotations

import ast
import itertools
import os
import random
import shutil
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from vicmap_acquire.artifact_retention import (
    parse_report_timestamp,
    parse_run_timestamp,
    plan_reports,
    plan_runs,
    plan_superseded,
)

SEED = 20261204
CASE_COUNT = 3000
STRAND_BASELINE = 0

UTC = timezone.utc
_DIGITS = "0123456789"
_ALNUM = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789"
_SUPERSEDED = "superseded-"
_SUFFIX = ".provenance.json"
_ORDERS = ("A1B2C3", "ZZ9", "0ABC", "O1", "Q9Q9Q9")
_BAD_ORDERS = ("A-B", "a b", "A.B", "")


# ---------------------------------------------------------------------------
# The abstract tree description (never read by the code under test).
# An entry is (name, kind, members); members is ((name, type, size), ...).
# kind: dir | link_dir | file | link_file | link_dangling
# member type: reg | link | dir
# ---------------------------------------------------------------------------


_RUN_NOW = datetime(2026, 12, 4, 3, 0, 0, tzinfo=UTC)


class Case:
    """``runs`` is ((top name, kind, children), ...) where ``children`` are
    ((name, kind, members), ...) for a top-level ``dir`` and are ignored for
    every other kind."""

    def __init__(
        self, keep, days, now, superseded, reports, label="", runs=(), run_days=14, run_now=_RUN_NOW
    ):
        self.keep = keep
        self.days = days
        self.now = now
        self.superseded = superseded
        self.reports = reports
        self.label = label
        self.runs = runs
        self.run_days = run_days
        self.run_now = run_now


def _stamp_text(moment):
    return "%04d%02d%02dT%02d%02d%02d%06dZ" % (
        moment.year,
        moment.month,
        moment.day,
        moment.hour,
        moment.minute,
        moment.second,
        moment.microsecond,
    )


def _pair(order, *, zip_size=7, sidecar_size=3):
    return (
        ("Order_" + order + ".zip", "reg", zip_size),
        ("Order_" + order + _SUFFIX, "reg", sidecar_size),
    )


# ---------------------------------------------------------------------------
# Independent oracle. Never calls into vicmap_acquire.artifact_retention.
# ---------------------------------------------------------------------------


def _oracle_stamp(text):
    """The (y, mo, d, h, mi, s, us) tuple of a report-name text, or None."""

    if not isinstance(text, str) or len(text) != 22:
        return None
    if text[8] != "T" or text[21] != "Z":
        return None
    for character in text[:8] + text[9:21]:
        if character not in _DIGITS:
            return None
    parts = (
        int(text[0:4]),
        int(text[4:6]),
        int(text[6:8]),
        int(text[9:11]),
        int(text[11:13]),
        int(text[13:15]),
        int(text[15:21]),
    )
    try:
        datetime(*parts)
    except ValueError:
        return None
    return parts


def _oracle_micros(parts):
    year, month, day, hour, minute, second, micro = parts
    seconds = date(year, month, day).toordinal() * 86400 + hour * 3600 + minute * 60 + second
    return seconds * 1_000_000 + micro


def _oracle_pair(members):
    """(order id, bytes) when the members are exactly the two regular files."""

    if len(members) != 2:
        return None
    for _name, kind, _size in members:
        if kind != "reg":
            return None
    names = {name for name, _kind, _size in members}
    if len(names) != 2:
        return None
    for candidate in sorted(names):
        if candidate[:6] == "Order_" and candidate[-4:] == ".zip":
            order = candidate[6:-4]
            if order and all(character in _ALNUM for character in order):
                if names == {candidate, "Order_" + order + _SUFFIX}:
                    return order, sum(size for _n, _k, size in members)
    return None


def _oracle_superseded(case):
    """name -> (verdict, order, stamp-tuple, bytes); ignored names absent."""

    verdicts = {}
    valid = {}
    for name, kind, members in case.superseded:
        if name[: len(_SUPERSEDED)] != _SUPERSEDED:
            continue
        stamp = _oracle_stamp(name[len(_SUPERSEDED):])
        pair = _oracle_pair(members) if kind == "dir" else None
        if kind != "dir" or stamp is None or pair is None:
            verdicts[name] = ("anomaly", None, None, 0)
            continue
        valid.setdefault(pair[0], []).append((stamp, name, pair[1]))
    for order, entries in valid.items():
        entries.sort(reverse=True)
        for position, (stamp, name, size) in enumerate(entries):
            verdict = "keep" if position < case.keep else "delete"
            verdicts[name] = (verdict, order, stamp, size)
    return verdicts


def _oracle_reports(case):
    """name -> (verdict, None, stamp-tuple or None, None); ignored absent."""

    verdicts = {}
    now_micros = _oracle_micros(
        (
            case.now.year,
            case.now.month,
            case.now.day,
            case.now.hour,
            case.now.minute,
            case.now.second,
            case.now.microsecond,
        )
    )
    limit = case.days * 86_400 * 1_000_000
    for name, kind, _members in case.reports:
        stamp = _oracle_stamp(name)
        if stamp is not None:
            if kind != "dir":
                verdicts[name] = ("anomaly", None, None, None)
            elif now_micros - _oracle_micros(stamp) > limit:
                verdicts[name] = ("delete", None, stamp, None)
            else:
                verdicts[name] = ("keep", None, stamp, None)
            continue
        if len(name) >= 9 and name[8] == "T" and all(c in _DIGITS for c in name[:8]):
            verdicts[name] = ("anomaly", None, None, None)
    return verdicts


_ORACLE_PROOF = ("manifest.json", "manifest.json.sha256", "summary.json")


def _oracle_run_stamp(text):
    """The (y, mo, d, h, mi, s, 0) tuple of a run-name text, or None."""

    if not isinstance(text, str) or len(text) != 16:
        return None
    if text[8] != "T" or text[15] != "Z":
        return None
    for character in text[:8] + text[9:15]:
        if character not in _DIGITS:
            return None
    parts = (
        int(text[0:4]),
        int(text[4:6]),
        int(text[6:8]),
        int(text[9:11]),
        int(text[11:13]),
        int(text[13:15]),
        0,
    )
    try:
        datetime(*parts)
    except ValueError:
        return None
    return parts


def _oracle_is_order(name):
    return len(name) > 0 and all(character in _ALNUM for character in name)


def _oracle_proof_only(members):
    """True when the members are one or more regular files, all proof files."""

    if len(members) == 0:
        return False
    for member_name, member_kind, _size in members:
        if member_kind != "reg":
            return False
        if member_name in _ORACLE_PROOF:
            continue
        if len(member_name) >= 15 and member_name[:8] == "db_load_" and member_name[-7:] == ".stderr":
            continue
        return False
    return True


def _oracle_runs(case):
    """(order or None, name) -> (verdict, what, stamp-tuple); ignored absent.

    verdict: delete | keep | latest_proof | anomaly. ``what`` is run or temp
    (None for an anomaly)."""

    verdicts = {}
    now = case.run_now
    now_micros = _oracle_micros(
        (now.year, now.month, now.day, now.hour, now.minute, now.second, now.microsecond)
    )
    limit = case.run_days * 86_400 * 1_000_000
    for top, top_kind, children in case.runs:
        if top_kind == "file":
            continue
        if top_kind != "dir" or not _oracle_is_order(top):
            verdicts[(None, top)] = ("anomaly", None, None)
            continue
        found = []
        for name, kind, members in children:
            stamp = _oracle_run_stamp(name)
            what = "run"
            if stamp is None and name[:5] == ".tmp-":
                stamp = _oracle_run_stamp(name[5:])
                what = "temp"
            if kind != "dir" or stamp is None:
                verdicts[(top, name)] = ("anomaly", None, None)
                continue
            proof = what == "run" and _oracle_proof_only(members)
            found.append((stamp, name, what, proof))
        proofs = [stamp for stamp, _name, _what, proof in found if proof]
        latest = max(proofs) if proofs else None
        for stamp, name, what, proof in found:
            if proof and stamp == latest:
                verdict = "latest_proof"
            elif now_micros - _oracle_micros(stamp) > limit:
                verdict = "delete"
            else:
                verdict = "keep"
            verdicts[(top, name)] = (verdict, what, stamp)
    return verdicts


# ---------------------------------------------------------------------------
# Materialising a description on disk (for the code under test to read).
# ---------------------------------------------------------------------------


def _write(path, size):
    with open(path, "wb") as handle:
        handle.write(b"x" * size)


def _materialise(parent, name, kind, members, outside, nowhere, link_dir_target):
    path = parent / name
    if kind == "dir":
        path.mkdir()
        for member_name, member_kind, size in members:
            member = path / member_name
            if member_kind == "reg":
                _write(member, size)
            elif member_kind == "link":
                os.symlink(outside / "precious.txt", member)
            else:
                member.mkdir()
    elif kind == "link_dir":
        os.symlink(link_dir_target, path)
    elif kind == "file":
        _write(path, 5)
    elif kind == "link_file":
        os.symlink(outside / "precious.txt", path)
    else:
        os.symlink(nowhere, path)


def _build(case, root):
    artifacts = root / "artifacts"
    reports = root / "reports"
    outside = root / "outside"
    runs = root / "runs"
    for directory in (artifacts, reports, runs, outside, outside / "linkdir", outside / "reportdir"):
        directory.mkdir()
    (outside / "orderlink").mkdir()
    (outside / "orderlink" / "20261101T010203Z").mkdir()
    _write(outside / "orderlink" / "20261101T010203Z" / "stage.bin", 6)
    _write(runs / ".batch.lock", 0)
    _write(outside / "precious.txt", 4)
    for member_name, _kind, size in _pair("Q1"):
        _write(outside / "linkdir" / member_name, size)
    _write(outside / "reportdir" / "x", 4)
    nowhere = root / "nowhere"
    # Live files and the operator's regression directory sit beside every case.
    _write(artifacts / "Order_LIVE1.zip", 9)
    _write(artifacts / ("Order_LIVE1" + _SUFFIX), 2)
    (artifacts / "regression").mkdir()
    _write(artifacts / "regression" / "Order_LIVE1.zip", 3)
    for name, kind, members in case.superseded:
        _materialise(artifacts, name, kind, members, outside, nowhere, outside / "linkdir")
    for name, kind, members in case.reports:
        _materialise(reports, name, kind, members, outside, nowhere, outside / "reportdir")
    for name, kind, children in case.runs:
        if kind == "dir":
            order = runs / name
            order.mkdir()
            for child_name, child_kind, members in children:
                _materialise(order, child_name, child_kind, members, outside, nowhere, outside / "linkdir")
        else:
            _materialise(runs, name, kind, (), outside, nowhere, outside / "orderlink")
    return artifacts, reports, runs


# ---------------------------------------------------------------------------
# Case generation.
# ---------------------------------------------------------------------------

_MALFORMED_SUPERSEDED = (
    "superseded-2026112T041025612568Z",
    "superseded-20261123T0410256Z",
    "superseded-20261340T000000000000Z",
    "superseded-20260230T000000000000Z",
    "superseded-20261123T240000000000Z",
    "superseded-20261123T046000000000Z",
    "superseded-20261123T041060000000Z",
    "superseded-00000101T000000000000Z",
    "superseded-20261123T041025612568z",
    "superseded-20261123T041025612568Z ",
    "superseded-20261123T041025612568Z\n",
    "superseded- 20261123T041025612568Z",
    "superseded-20261123t041025612568Z",
    "superseded-２０２６1123T041025612568Z",
    "superseded-",
    "superseded-notatimestamp",
    "superseded-20261123T041025612568Z-extra",
    "superseded-superseded-20261123T041025612568Z",
)
_IGNORED_SUPERSEDED = (
    "superseded",
    "Superseded-20261123T041025612568Z",
    "notes.txt",
    "Order_ZZ9.zip",
    "regression2",
)
_MALFORMED_REPORTS = (
    "20261123Tbogus",
    "2026112T041025612568Z",
    "20261123T0410256Z",
    "20261340T000000000000Z",
    "20260230T000000000000Z",
    "20261123T240000000000Z",
    "20261123T041025612568z",
    "20261123T041025612568Z ",
    "20261123T041025612568Z\n",
    " 20261123T041025612568Z",
    "20261123t041025612568Z",
    "２０２６1123T041025612568Z",
    "20261123T",
    "20261123T041025612568",
    "00000101T000000000000Z",
)
_IGNORED_REPORTS = ("notes", "latest", "2026-11-23", "README.txt", "T20261123", "2026112")

_DEFECTS = (
    "extra_file",
    "missing_sidecar",
    "missing_zip",
    "other_order_sidecar",
    "zip_link",
    "sidecar_link",
    "nested_dir",
    "three_files",
    "empty",
    "bad_order",
    "dir_instead_of_zip",
    "two_zips",
)


def _defective_members(defect, order):
    zip_name, sidecar_name = "Order_" + order + ".zip", "Order_" + order + _SUFFIX
    if defect == "extra_file":
        return _pair(order) + (("notes.txt", "reg", 1),)
    if defect == "three_files":
        return _pair(order) + (("Order_" + order + ".zip.bak", "reg", 1),)
    if defect == "missing_sidecar":
        return ((zip_name, "reg", 7),)
    if defect == "missing_zip":
        return ((sidecar_name, "reg", 3),)
    if defect == "other_order_sidecar":
        return ((zip_name, "reg", 7), ("Order_OTHER9" + _SUFFIX, "reg", 3))
    if defect == "zip_link":
        return ((zip_name, "link", 0), (sidecar_name, "reg", 3))
    if defect == "sidecar_link":
        return ((zip_name, "reg", 7), (sidecar_name, "link", 0))
    if defect == "nested_dir":
        return ((zip_name, "reg", 7), (sidecar_name, "dir", 0))
    if defect == "dir_instead_of_zip":
        return ((zip_name, "dir", 0), (sidecar_name, "reg", 3))
    if defect == "two_zips":
        return ((zip_name, "reg", 7), ("Order_OTHER9.zip", "reg", 7))
    if defect == "bad_order":
        return _pair("A-B")
    return ()


def _random_stamp(rng):
    return datetime(
        2026,
        rng.randint(1, 12),
        rng.randint(1, 28),
        rng.randint(0, 23),
        rng.randint(0, 59),
        rng.randint(0, 59),
        rng.randint(0, 999_999),
    )


def _superseded_entries(rng):
    entries = {}
    for order in rng.sample(_ORDERS, rng.randint(0, 3)):
        for _ in range(rng.randint(0, 5)):
            name = _SUPERSEDED + _stamp_text(_random_stamp(rng))
            entries[name] = (name, "dir", _pair(order, zip_size=rng.randint(1, 20), sidecar_size=rng.randint(0, 9)))
    for _ in range(rng.randint(0, 3)):
        name = _SUPERSEDED + _stamp_text(_random_stamp(rng))
        order = rng.choice(_ORDERS)
        defect = rng.choice(_DEFECTS)
        entries[name] = (name, "dir", _defective_members(defect, order))
    for _ in range(rng.randint(0, 2)):
        name = _SUPERSEDED + _stamp_text(_random_stamp(rng))
        kind = rng.choice(("link_dir", "file", "link_file", "link_dangling"))
        entries[name] = (name, kind, ())
    for _ in range(rng.randint(0, 3)):
        name = rng.choice(_MALFORMED_SUPERSEDED)
        entries[name] = (name, "dir", _pair(rng.choice(_ORDERS)))
    for _ in range(rng.randint(0, 2)):
        name = rng.choice(_IGNORED_SUPERSEDED)
        entries[name] = (name, rng.choice(("dir", "file")), ())
    result = list(entries.values())
    rng.shuffle(result)
    return result


def _report_entries(rng, now, days):
    entries = {}
    boundary = now - timedelta(days=days)
    for _ in range(rng.randint(0, 6)):
        choice = rng.randint(0, 5)
        if choice == 0:
            moment = boundary + timedelta(microseconds=rng.choice((-1, 0, 1)))
        elif choice == 1:
            moment = now - timedelta(days=rng.randint(days + 1, days + 400), microseconds=rng.randint(0, 999_999))
        elif choice == 2:
            moment = now - timedelta(microseconds=rng.randint(0, days * 86_400 * 1_000_000 - 1))
        elif choice == 3:
            moment = now + timedelta(microseconds=rng.randint(1, 400 * 86_400 * 1_000_000))
        elif choice == 4:
            moment = boundary - timedelta(microseconds=rng.randint(1, 5))
        else:
            moment = boundary + timedelta(microseconds=rng.randint(1, 5))
        name = _stamp_text(moment)
        kind = rng.choice(("dir", "dir", "dir", "dir", "link_dir", "file", "link_file", "link_dangling"))
        members = (("report.json", "reg", rng.randint(1, 30)),) if kind == "dir" else ()
        entries[name] = (name, kind, members)
    for _ in range(rng.randint(0, 3)):
        name = rng.choice(_MALFORMED_REPORTS)
        entries[name] = (name, rng.choice(("dir", "dir", "file", "link_dir")), (("report.json", "reg", 2),))
    for _ in range(rng.randint(0, 2)):
        name = rng.choice(_IGNORED_REPORTS)
        entries[name] = (name, rng.choice(("dir", "file")), ())
    result = list(entries.values())
    rng.shuffle(result)
    return result


def _run_text(moment):
    return "%04d%02d%02dT%02d%02d%02dZ" % (
        moment.year,
        moment.month,
        moment.day,
        moment.hour,
        moment.minute,
        moment.second,
    )


def _members(*names, size=3):
    return tuple((name, "reg", size) for name in names)


_PROOF_SETS = (
    _members("manifest.json", "manifest.json.sha256", "summary.json"),
    _members("manifest.json", "manifest.json.sha256", "summary.json", "db_load_vmadd_address.stderr"),
    _members("summary.json"),
    _members("db_load_.stderr"),
    _members("manifest.json", "db_load_a.stderr", "db_load_b.stderr"),
)
_LEFTOVER_SETS = (
    (),
    _members("summary.json", "notes.txt"),
    _members("manifest.json", "manifest.json.bak"),
    _members("manifest.json", "db_load_x"),
    _members("manifest.json", "x.stderr"),
    _members("Manifest.json"),
    _members("summary.json") + (("stage", "dir", 0),),
    (("manifest.json", "reg", 3), ("summary.json", "link", 0)),
    (("manifest.json", "dir", 0),),
    (("manifest.json", "link", 0), ("summary.json", "reg", 3)),
    _members("db_load_x.stderr.bak"),
    _members("summary.json", "stage.bin", size=500),
)
_MALFORMED_RUN_NAMES = (
    "2026112T035401Z",
    "20261123T0354Z",
    "20261340T000000Z",
    "20260230T000000Z",
    "20261123T240000Z",
    "20261123T046000Z",
    "20261123T035460Z",
    "00000101T000000Z",
    "20261123T035401z",
    "20261123T035401Z ",
    "20261123T035401Z\n",
    " 20261123T035401Z",
    "20261123t035401Z",
    "２０２６1123T035401Z",
    "20261123T035401",
    "20261123T035401ZZ",
    "20261123T041025612568Z",
    "20261123T035401Z.bak",
    "scratch",
    "notes.txt",
    "latest",
    ".tmp-",
    ".tmp-2026112T035401Z",
    ".tmp-20261340T000000Z",
    ".tmp-20261123T035401z",
    ".tmp-scratch",
    ".TMP-20261123T035401Z",
    "tmp-20261123T035401Z",
    ".tmp-.tmp-20261123T035401Z",
    ".tmp-20261123T041025612568Z",
)
_BAD_TOPS = ("not-an-order!", "A-B", "a b", ".hidden", "A.B", "order\n", "２０２６", "A_B")
_EXTRA_ORDERS = ("ZZZ1", "Y1Y1")
_RUN_NOW_MICROS = (0, 0, 1, 999_999, 500_000)


def _run_moment(rng, base, days):
    """A whole-second moment: near the boundary, old, recent, future or random."""

    floor = base - timedelta(days=days)
    choice = rng.randint(0, 5)
    if choice == 0:
        return floor + timedelta(seconds=rng.choice((-1, 0, 1)))
    if choice == 1:
        return floor - timedelta(days=rng.randint(1, 300), seconds=rng.randint(0, 86_399))
    if choice == 2:
        return base - timedelta(seconds=rng.randint(0, days * 86_400 - 1))
    if choice == 3:
        return base + timedelta(seconds=rng.randint(1, 400 * 86_400))
    if choice == 4:
        return floor + timedelta(seconds=rng.randint(-5, 5))
    return _random_stamp(rng).replace(microsecond=0)


def _run_children(rng, base, days):
    entries = {}
    for _ in range(rng.randint(0, 6)):
        name = _run_text(_run_moment(rng, base, days))
        kind = rng.choice(("dir",) * 8 + ("link_dir", "file", "link_file", "link_dangling"))
        members = rng.choice(_PROOF_SETS + _LEFTOVER_SETS) if kind == "dir" else ()
        entries[name] = (name, kind, members)
    for _ in range(rng.randint(0, 2)):
        name = ".tmp-" + _run_text(_run_moment(rng, base, days))
        kind = rng.choice(("dir",) * 6 + ("link_dir", "file", "link_dangling"))
        members = rng.choice(_PROOF_SETS + _LEFTOVER_SETS + (_members("x.bin"),)) if kind == "dir" else ()
        entries[name] = (name, kind, members)
    for _ in range(rng.randint(0, 3)):
        name = rng.choice(_MALFORMED_RUN_NAMES)
        kind = rng.choice(("dir", "dir", "file", "link_dir"))
        entries[name] = (name, kind, rng.choice(_LEFTOVER_SETS) if kind == "dir" else ())
    result = list(entries.values())
    rng.shuffle(result)
    return tuple(result)


def _run_entries(rng, base, days):
    tops = {}
    for order in rng.sample(_ORDERS, rng.randint(0, 3)):
        tops[order] = (order, "dir", _run_children(rng, base, days))
    for _ in range(rng.randint(0, 2)):
        name = rng.choice(_BAD_TOPS)
        kind = rng.choice(("dir", "dir", "link_dir", "file", "link_file", "link_dangling"))
        tops[name] = (name, kind, _run_children(rng, base, days) if kind == "dir" else ())
    for _ in range(rng.randint(0, 2)):
        name = rng.choice(_EXTRA_ORDERS)
        kind = rng.choice(("link_dir", "file", "link_file", "link_dangling", "dir"))
        tops[name] = (name, kind, _run_children(rng, base, days) if kind == "dir" else ())
    result = list(tops.values())
    rng.shuffle(result)
    return tuple(result)


def _random_case(rng, index, run_rng):
    keep = rng.choice((0, 1, 2, 3))
    days = rng.choice((1, 90))
    now = datetime(2026, 12, 4, 3, 0, 0, rng.randint(0, 999_999), tzinfo=UTC)
    run_days = run_rng.choice((1, 14))
    run_now = _RUN_NOW.replace(microsecond=run_rng.choice(_RUN_NOW_MICROS))
    return Case(
        keep,
        days,
        now,
        _superseded_entries(rng),
        _report_entries(rng, now, days),
        label="fuzz-%d" % index,
        runs=_run_entries(run_rng, run_now.replace(microsecond=0), run_days),
        run_days=run_days,
        run_now=run_now,
    )


def _fuzz_cases(count, seed=SEED):
    rng = random.Random(seed)
    run_rng = random.Random(seed + 7919)
    return [_random_case(rng, index, run_rng) for index in range(count)]


_FIXED_NOW = datetime(2026, 12, 4, 3, 0, 0, 500_000, tzinfo=UTC)


def _ordered_stamps(count):
    base = datetime(2026, 11, 1, 1, 2, 3, 111111)
    return [base + timedelta(days=3 * index, microseconds=7 * index) for index in range(count)]


def _enumerated_cases():
    cases = []
    # Per-order counts 0..5 against every keep, in creation orders that differ.
    for count, keep in itertools.product(range(6), (0, 1, 2, 3)):
        for ordering in ("ascending", "descending"):
            stamps = _ordered_stamps(count)
            if ordering == "descending":
                stamps.reverse()
            entries = [(_SUPERSEDED + _stamp_text(s), "dir", _pair("A1B2C3")) for s in stamps]
            cases.append(Case(keep, 90, _FIXED_NOW, entries, [], "count-%d-keep-%d-%s" % (count, keep, ordering)))
    # Two orders interleaved.
    stamps = _ordered_stamps(6)
    for keep in (0, 1, 2, 3):
        entries = [
            (_SUPERSEDED + _stamp_text(s), "dir", _pair(_ORDERS[index % 2])) for index, s in enumerate(stamps)
        ]
        cases.append(Case(keep, 90, _FIXED_NOW, entries, [], "interleaved-keep-%d" % keep))
    # Each defect alone, with a newer defective dir above two valid ones.
    stamps = _ordered_stamps(4)
    for defect in _DEFECTS:
        for keep in (1, 2, 3):
            entries = [(_SUPERSEDED + _stamp_text(s), "dir", _pair("A1B2C3")) for s in stamps[:3]]
            entries.append((_SUPERSEDED + _stamp_text(stamps[3]), "dir", _defective_members(defect, "A1B2C3")))
            cases.append(Case(keep, 90, _FIXED_NOW, entries, [], "defect-%s-keep-%d" % (defect, keep)))
    # Each non-directory kind and each malformed name alone.
    for kind in ("link_dir", "file", "link_file", "link_dangling"):
        name = _SUPERSEDED + _stamp_text(_ordered_stamps(1)[0])
        cases.append(Case(0, 90, _FIXED_NOW, [(name, kind, ())], [], "kind-" + kind))
    for index, name in enumerate(_MALFORMED_SUPERSEDED):
        cases.append(Case(0, 90, _FIXED_NOW, [(name, "dir", _pair("A1B2C3"))], [], "malformed-%d" % index))
    for index, name in enumerate(_IGNORED_SUPERSEDED):
        cases.append(Case(0, 90, _FIXED_NOW, [(name, "dir", ())], [], "ignored-%d" % index))
    for order in _BAD_ORDERS:
        name = _SUPERSEDED + _stamp_text(_ordered_stamps(1)[0])
        cases.append(Case(0, 90, _FIXED_NOW, [(name, "dir", _pair(order))], [], "bad-order-%r" % order))
    # Report ages within a microsecond either side of the boundary, both limits.
    for days in (1, 90):
        boundary = _FIXED_NOW - timedelta(days=days)
        for delta in (-2, -1, 0, 1, 2):
            moment = boundary + timedelta(microseconds=delta)
            entries = [(_stamp_text(moment), "dir", (("report.json", "reg", 4),))]
            cases.append(Case(1, days, _FIXED_NOW, [], entries, "age-%d-%+d" % (days, delta)))
        for offset in (timedelta(days=3), timedelta(microseconds=1), timedelta(days=400)):
            entries = [(_stamp_text(_FIXED_NOW + offset), "dir", (("report.json", "reg", 4),))]
            cases.append(Case(1, days, _FIXED_NOW, [], entries, "future-%d-%s" % (days, offset)))
        for kind in ("link_dir", "file", "link_file", "link_dangling"):
            name = _stamp_text(boundary - timedelta(days=5))
            cases.append(Case(1, days, _FIXED_NOW, [], [(name, kind, ())], "report-kind-%d-%s" % (days, kind)))
    for index, name in enumerate(_MALFORMED_REPORTS):
        for kind in ("dir", "file", "link_dir"):
            cases.append(Case(1, 90, _FIXED_NOW, [], [(name, kind, (("report.json", "reg", 1),))], "report-malformed-%d-%s" % (index, kind)))
    for index, name in enumerate(_IGNORED_REPORTS):
        cases.append(Case(1, 90, _FIXED_NOW, [], [(name, "dir", ())], "report-ignored-%d" % index))
    return cases


def _run_case_of(label, runs, *, days=14, run_now=_RUN_NOW):
    return Case(1, 90, _FIXED_NOW, [], [], label, runs=runs, run_days=days, run_now=run_now)


def _enumerated_run_cases():
    cases = []
    origin = datetime(2026, 11, 1, 1, 2, 3, tzinfo=UTC)
    order = "A1B2C3"
    # Every age and content mix for one to three run directories of one order,
    # created in both orders.
    mixes = list(itertools.product(("old", "recent"), ("proof", "leftover")))
    for count in (1, 2, 3):
        for combo in itertools.product(mixes, repeat=count):
            children = []
            for index, (age, content) in enumerate(combo):
                if age == "old":
                    moment = _RUN_NOW - timedelta(days=30 + index, seconds=7 * index)
                else:
                    moment = _RUN_NOW - timedelta(days=2, hours=index, seconds=3 * index)
                members = _PROOF_SETS[index % len(_PROOF_SETS)] if content == "proof" else _LEFTOVER_SETS[1 + index]
                children.append((_run_text(moment), "dir", members))
            for ordering in ((children, "asc"), (list(reversed(children)), "desc")):
                cases.append(
                    _run_case_of(
                        "runs-mix-%d-%s-%s" % (count, "".join(a[0] + c[0] for a, c in combo), ordering[1]),
                        [(order, "dir", tuple(ordering[0]))],
                    )
                )
    # Ages within a microsecond either side of the boundary, both limits.
    for days in (1, 14):
        for delta in (-2, -1, 0, 1, 2):
            run_now = origin + timedelta(days=days, microseconds=delta)
            older = (_run_text(origin), "dir", _LEFTOVER_SETS[1])
            temp = (".tmp-" + _run_text(origin), "dir", _members("x.bin"))
            pair = [
                (_run_text(origin), "dir", _PROOF_SETS[0]),
                (_run_text(origin + timedelta(days=days + 5)), "dir", _PROOF_SETS[0]),
            ]
            for label, children in (("leftover", [older]), ("temp", [temp]), ("proofpair", pair)):
                cases.append(
                    _run_case_of(
                        "runs-age-%d-%+d-%s" % (days, delta, label),
                        [(order, "dir", tuple(children))],
                        days=days,
                        run_now=run_now,
                    )
                )
    # Future-dated entries.
    for offset in (timedelta(seconds=1), timedelta(days=3), timedelta(days=400)):
        for label, name, members in (
            ("leftover", _run_text(_RUN_NOW + offset), _LEFTOVER_SETS[1]),
            ("proof", _run_text(_RUN_NOW + offset), _PROOF_SETS[0]),
            ("temp", ".tmp-" + _run_text(_RUN_NOW + offset), _members("x.bin")),
        ):
            cases.append(_run_case_of("runs-future-%s-%s" % (label, offset), [(order, "dir", ((name, "dir", members),))]))
    # Every top-level kind, with a valid and with an invalid order name.
    leftover = ((_run_text(origin), "dir", _LEFTOVER_SETS[1]),)
    for kind in ("dir", "link_dir", "file", "link_file", "link_dangling"):
        for name in ("A1B2C3", "not-an-order!", "２０２６", "A_B", "order\n"):
            cases.append(
                _run_case_of("runs-top-%s-%r" % (kind, name), [(name, kind, leftover if kind == "dir" else ())])
            )
    # Every child kind, as a run name and as a temp name.
    for kind in ("dir", "link_dir", "file", "link_file", "link_dangling"):
        for name in (_run_text(origin), ".tmp-" + _run_text(origin)):
            cases.append(
                _run_case_of(
                    "runs-child-%s-%s" % (kind, name),
                    [(order, "dir", ((name, kind, _LEFTOVER_SETS[1] if kind == "dir" else ()),))],
                )
            )
    # Malformed child names, in three kinds each.
    for index, name in enumerate(_MALFORMED_RUN_NAMES):
        for kind in ("dir", "file", "link_dir"):
            cases.append(
                _run_case_of(
                    "runs-malformed-%d-%s" % (index, kind),
                    [(order, "dir", ((name, kind, _LEFTOVER_SETS[1] if kind == "dir" else ()),))],
                )
            )
    # Each content set alone, and under a newer proof-only run.
    for index, members in enumerate(_PROOF_SETS + _LEFTOVER_SETS):
        old = (_run_text(origin), "dir", members)
        newer = (_run_text(origin + timedelta(days=1)), "dir", _PROOF_SETS[0])
        cases.append(_run_case_of("runs-members-%d-alone" % index, [(order, "dir", (old,))]))
        cases.append(_run_case_of("runs-members-%d-under-proof" % index, [(order, "dir", (old, newer))]))
        newest_leftover = (_run_text(origin + timedelta(days=1)), "dir", _LEFTOVER_SETS[1])
        cases.append(_run_case_of("runs-members-%d-under-leftover" % index, [(order, "dir", (old, newest_leftover))]))
    # Two orders are independent; an empty order directory has no entries.
    cases.append(
        _run_case_of(
            "runs-two-orders",
            [
                ("A1B2C3", "dir", ((_run_text(origin), "dir", _PROOF_SETS[0]), (_run_text(origin + timedelta(days=1)), "dir", _PROOF_SETS[1]))),
                ("ZZ9", "dir", ((_run_text(origin), "dir", _LEFTOVER_SETS[1]),)),
                ("Q9Q9Q9", "dir", ()),
            ],
        )
    )
    return cases


# ---------------------------------------------------------------------------
# Running a case and accounting for disagreements.
# ---------------------------------------------------------------------------

_CODE_VERDICT = {
    "would_delete": "delete",
    "kept_within_keep": "keep",
    "kept_too_recent": "keep",
    "kept_latest_proof": "latest_proof",
    "anomaly": "anomaly",
}


def _stamp_of(moment):
    if moment is None:
        return None
    return (
        moment.year,
        moment.month,
        moment.day,
        moment.hour,
        moment.minute,
        moment.second,
        moment.microsecond,
    )


def _compare(code_items, oracle, *, check_bytes):
    """(leak, strand, other) disagreement lists for one area of one case."""

    leak, strand, other = [], [], []
    code = {item.name: item for item in code_items}
    for name in sorted(set(code) | set(oracle)):
        item = code.get(name)
        expected = oracle.get(name)
        code_verdict = _CODE_VERDICT.get(item.disposition, "?") if item is not None else "absent"
        oracle_verdict = expected[0] if expected is not None else "absent"
        if code_verdict == oracle_verdict:
            if expected is not None:
                _verdict, order, stamp, size = expected
                if item.order_id != order or _stamp_of(item.timestamp) != stamp:
                    other.append((name, "fields"))
                elif check_bytes and item.byte_count != size:
                    other.append((name, "bytes"))
            continue
        if code_verdict == "delete":
            leak.append((name, code_verdict, oracle_verdict))
        elif oracle_verdict == "delete":
            strand.append((name, code_verdict, oracle_verdict))
        else:
            other.append((name, code_verdict, oracle_verdict))
    return leak, strand, other


def _compare_runs(code_items, oracle):
    """(leak, strand, other) disagreement lists for the runs/ area of one case."""

    leak, strand, other = [], [], []
    code = {(item.order_id, item.name): item for item in code_items}
    for key in sorted(set(code) | set(oracle), key=repr):
        item = code.get(key)
        expected = oracle.get(key)
        code_verdict = _CODE_VERDICT.get(item.disposition, "?") if item is not None else "absent"
        oracle_verdict = expected[0] if expected is not None else "absent"
        if code_verdict == oracle_verdict:
            if expected is None:
                continue
            _verdict, what, stamp = expected
            if what is None:
                if item.timestamp is not None or item.byte_count != 0:
                    other.append((key, "anomaly fields"))
            elif item.kind != what or _stamp_of(item.timestamp) != stamp:
                other.append((key, "fields"))
            continue
        if code_verdict == "delete":
            leak.append((key, code_verdict, oracle_verdict))
        elif oracle_verdict == "delete":
            strand.append((key, code_verdict, oracle_verdict))
        else:
            other.append((key, code_verdict, oracle_verdict))
    return leak, strand, other


def _run_case(case, plan_superseded_fn, plan_reports_fn, root, plan_runs_fn=plan_runs):
    """((leak, strand, other) for superseded, for reports, for runs)."""

    artifacts, reports, runs = _build(case, root)
    superseded = _compare(
        plan_superseded_fn(artifacts, keep=case.keep), _oracle_superseded(case), check_bytes=True
    )
    reported = _compare(
        plan_reports_fn(reports, now=case.now, older_than_days=case.days),
        _oracle_reports(case),
        check_bytes=False,
    )
    ran = _compare_runs(
        plan_runs_fn(runs, now=case.run_now, older_than_days=case.run_days), _oracle_runs(case)
    )
    return superseded, reported, ran


def _run_cases(cases, plan_superseded_fn, plan_reports_fn, plan_runs_fn=plan_runs):
    totals = {
        "superseded": ([], [], []),
        "reports": ([], [], []),
        "runs": ([], [], []),
    }
    with tempfile.TemporaryDirectory() as holder:
        for index, case in enumerate(cases):
            root = Path(holder) / ("case-%d" % index)
            root.mkdir()
            superseded, reported, ran = _run_case(
                case, plan_superseded_fn, plan_reports_fn, root, plan_runs_fn
            )
            for area, found in (("superseded", superseded), ("reports", reported), ("runs", ran)):
                for bucket, items in zip(totals[area], found):
                    bucket.extend((case.label,) + entry for entry in items)
            shutil.rmtree(root)
    return totals


# -- the strict parser, on its own --------------------------------------------


def _single_edits(text):
    """Every one-character deletion, digit change and insertion of ``text``."""

    for index in range(len(text)):
        yield text[:index] + text[index + 1 :]
        for replacement in "0123456789TZtz -:\n":
            if replacement != text[index]:
                yield text[:index] + replacement + text[index + 1 :]
    for index in range(len(text) + 1):
        for insertion in "0Z \n":
            yield text[:index] + insertion + text[index:]


def _parse_names():
    valid = [
        "20261123T041025612568Z",
        "20260101T000000000000Z",
        "20261231T235959999999Z",
        "20240229T120000000001Z",  # a leap day
        "20250229T120000000001Z",  # not a leap year
        "20260230T000000000000Z",
        "20261123T240000000000Z",
        "20261123T041060000000Z",
        "00000101T000000000000Z",
        "00010101T000000000000Z",
        "99991231T235959999999Z",
    ]
    names = list(valid)
    for text in valid[:3]:
        names.extend(_single_edits(text))
    names.extend(_MALFORMED_REPORTS)
    names.extend(_IGNORED_REPORTS)
    rng = random.Random(SEED + 1)
    for _ in range(2000):
        digits = "".join(rng.choice(_DIGITS) for _ in range(20))
        names.append(digits[:8] + "T" + digits[8:] + "Z")
    for _ in range(500):
        digits = "".join(rng.choice(_DIGITS) for _ in range(20))
        names.append(digits[:8] + rng.choice("Tt -") + digits[8:] + rng.choice("Zz "))
    return names


def _run_names():
    valid = [
        "20261123T035401Z",
        "20260101T000000Z",
        "20261231T235959Z",
        "20240229T120000Z",  # a leap day
        "20250229T120000Z",  # not a leap year
        "20260230T000000Z",
        "20261123T240000Z",
        "20261123T046000Z",
        "20261123T035460Z",
        "00000101T000000Z",
        "00010101T000000Z",
        "99991231T235959Z",
    ]
    names = list(valid)
    for text in valid[:3]:
        names.extend(_single_edits(text))
    names.extend(_MALFORMED_RUN_NAMES)
    names.extend(_MALFORMED_REPORTS)
    rng = random.Random(SEED + 2)
    for _ in range(2000):
        digits = "".join(rng.choice(_DIGITS) for _ in range(14))
        names.append(digits[:8] + "T" + digits[8:] + "Z")
    for _ in range(500):
        digits = "".join(rng.choice(_DIGITS) for _ in range(14))
        names.append(digits[:8] + rng.choice("Tt -") + digits[8:] + rng.choice("Zz "))
    return names


def _run_parse_cases(names, parse_fn, oracle_fn=_oracle_stamp):
    leak, strand, other = [], [], []
    for name in names:
        expected = oracle_fn(name)
        got = parse_fn(name)
        got_stamp = _stamp_of(got)
        if got_stamp == expected:
            if got is not None and (got.tzinfo is None or got.utcoffset() != timedelta(0)):
                other.append((name, "not utc"))
            continue
        if expected is None:
            leak.append((name, got_stamp))
        elif got is None:
            strand.append((name, expected))
        else:
            other.append((name, got_stamp, expected))
    return leak, strand, other


def _all_cases(fuzz_cases):
    return _enumerated_cases() + _enumerated_run_cases() + _fuzz_cases(fuzz_cases)


def _disagreement_counts(
    plan_superseded_fn,
    plan_reports_fn,
    parse_fn,
    *,
    fuzz_cases=300,
    plan_runs_fn=plan_runs,
    parse_run_fn=parse_run_timestamp,
):
    """Total disagreements per area, for a scratch script running mutants."""

    totals = _run_cases(_all_cases(fuzz_cases), plan_superseded_fn, plan_reports_fn, plan_runs_fn)
    parse = _run_parse_cases(_parse_names(), parse_fn)
    parse_run = _run_parse_cases(_run_names(), parse_run_fn, _oracle_run_stamp)
    counts = {
        "superseded": sum(len(bucket) for bucket in totals["superseded"]),
        "reports": sum(len(bucket) for bucket in totals["reports"]),
        "runs": sum(len(bucket) for bucket in totals["runs"]),
        "parse": sum(len(bucket) for bucket in parse),
        "parse_run": sum(len(bucket) for bucket in parse_run),
    }
    for index, label in enumerate(("leak", "strand", "other")):
        counts[label] = (
            len(totals["superseded"][index])
            + len(totals["reports"][index])
            + len(totals["runs"][index])
            + len(parse[index])
            + len(parse_run[index])
        )
    return counts


# ---------------------------------------------------------------------------
# Anchors: the oracle itself, checked against the CONTEXT text's own words.
# ---------------------------------------------------------------------------


def _verdicts(case_or_entries, keep=2):
    case = Case(keep, 90, _FIXED_NOW, case_or_entries, [])
    return {name: value[0] for name, value in _oracle_superseded(case).items()}


class OracleAnchorTest(unittest.TestCase):
    """The oracle against hand-checked answers, so it is not trusted blindly."""

    def test_the_newest_keep_survive_by_timestamp(self):
        s = _ordered_stamps(3)
        entries = [(_SUPERSEDED + _stamp_text(x), "dir", _pair("A1B2C3")) for x in reversed(s)]
        verdicts = _verdicts(entries, keep=2)
        self.assertEqual(
            ["delete", "keep", "keep"], [verdicts[_SUPERSEDED + _stamp_text(x)] for x in s]
        )

    def test_an_anomalous_newer_directory_does_not_take_a_slot(self):
        s = _ordered_stamps(4)
        entries = [(_SUPERSEDED + _stamp_text(x), "dir", _pair("A1B2C3")) for x in s[:3]]
        entries.append((_SUPERSEDED + _stamp_text(s[3]), "dir", _pair("A1B2C3") + (("x", "reg", 1),)))
        verdicts = _verdicts(entries, keep=2)
        self.assertEqual(
            ["delete", "keep", "keep", "anomaly"],
            [verdicts[_SUPERSEDED + _stamp_text(x)] for x in s],
        )

    def test_a_symlinked_or_plain_entry_and_a_one_file_directory_are_anomalies(self):
        stamp = _stamp_text(_ordered_stamps(1)[0])
        name = _SUPERSEDED + stamp
        self.assertEqual({name: "anomaly"}, _verdicts([(name, "link_dir", ())], keep=0))
        self.assertEqual({name: "anomaly"}, _verdicts([(name, "file", ())], keep=0))
        self.assertEqual(
            {name: "anomaly"}, _verdicts([(name, "dir", (("Order_A1.zip", "reg", 1),))], keep=0)
        )

    def test_names_without_the_prefix_are_not_reviewed(self):
        self.assertEqual({}, _verdicts([("Order_A1.zip", "file", ()), ("regression", "dir", ())]))

    def test_the_report_boundary(self):
        for delta, expected in ((-1, "delete"), (0, "keep"), (1, "keep")):
            moment = _FIXED_NOW - timedelta(days=90) + timedelta(microseconds=delta)
            case = Case(1, 90, _FIXED_NOW, [], [(_stamp_text(moment), "dir", ())])
            self.assertEqual(
                {_stamp_text(moment): expected},
                {n: v[0] for n, v in _oracle_reports(case).items()},
            )

    def test_a_future_report_is_kept_and_an_odd_name_is_an_anomaly_or_ignored(self):
        future = _stamp_text(_FIXED_NOW + timedelta(days=9))
        case = Case(
            1,
            90,
            _FIXED_NOW,
            [],
            [(future, "dir", ()), ("20261123Tbogus", "dir", ()), ("notes", "dir", ()), (_stamp_text(_FIXED_NOW - timedelta(days=200)), "file", ())],
        )
        self.assertEqual(
            {
                future: "keep",
                "20261123Tbogus": "anomaly",
                _stamp_text(_FIXED_NOW - timedelta(days=200)): "anomaly",
            },
            {n: v[0] for n, v in _oracle_reports(case).items()},
        )

    def test_the_run_rules(self):
        now = _RUN_NOW
        old = _run_text(now - timedelta(days=30))
        older = _run_text(now - timedelta(days=31))
        recent = _run_text(now - timedelta(days=1))
        proof = _PROOF_SETS[0]
        leftover = _LEFTOVER_SETS[1]

        def verdicts(children, top="A1B2C3", kind="dir", days=14, run_now=now):
            case = Case(1, 90, _FIXED_NOW, [], [], runs=[(top, kind, children)], run_days=days, run_now=run_now)
            return {key: value[0] for key, value in _oracle_runs(case).items()}

        self.assertEqual(
            {("A1B2C3", old): "latest_proof", ("A1B2C3", older): "delete", ("A1B2C3", recent): "keep"},
            verdicts(((old, "dir", proof), (older, "dir", proof), (recent, "dir", leftover))),
        )
        self.assertEqual(
            {("A1B2C3", old): "delete", ("A1B2C3", older): "latest_proof"},
            verdicts(((old, "dir", leftover), (older, "dir", proof))),
        )
        self.assertEqual({("A1B2C3", old): "delete"}, verdicts(((old, "dir", ()),)))
        self.assertEqual({(None, "bad name"): "anomaly"}, verdicts((), top="bad name"))
        self.assertEqual({}, verdicts((), kind="file"))
        self.assertEqual({(None, "ZZ9"): "anomaly"}, verdicts((), top="ZZ9", kind="link_dir"))
        self.assertEqual(
            {("A1B2C3", "scratch"): "anomaly", ("A1B2C3", ".tmp-" + old): "delete"},
            verdicts((("scratch", "dir", ()), (".tmp-" + old, "dir", proof))),
        )

    def test_the_run_boundary(self):
        name = _run_text(_RUN_NOW - timedelta(days=14))
        for delta, expected in ((-1, "keep"), (0, "keep"), (1, "delete")):
            run_now = _RUN_NOW + timedelta(microseconds=delta)
            case = Case(
                1, 90, _FIXED_NOW, [], [], runs=[("A1", "dir", ((name, "dir", _LEFTOVER_SETS[1]),))], run_now=run_now
            )
            self.assertEqual(expected, _oracle_runs(case)[("A1", name)][0])

    def test_the_run_stamp_reader_agrees_with_the_context_examples(self):
        self.assertEqual((2026, 11, 23, 3, 54, 1, 0), _oracle_run_stamp("20261123T035401Z"))
        for bad in ("2026112T035401Z", "20261123T0354Z", "20261340T000000Z", "20261123T035401z", "20261123T035401Z ", "20261123T035460Z"):
            self.assertIsNone(_oracle_run_stamp(bad))

    def test_the_stamp_reader_agrees_with_the_context_examples(self):
        self.assertEqual((2026, 11, 23, 4, 10, 25, 612568), _oracle_stamp("20261123T041025612568Z"))
        for bad in ("2026112T041025612568Z", "20261123T0410256Z", "20261340T000000000000Z", "20261123T041025612568z", "20261123T041025612568Z "):
            self.assertIsNone(_oracle_stamp(bad))


# ---------------------------------------------------------------------------
# The code against the oracle.
# ---------------------------------------------------------------------------


class GeneratorCoverageTest(unittest.TestCase):
    """The cases must actually exercise what the plan lists."""

    def setUp(self):
        self.cases = _enumerated_cases() + _enumerated_run_cases() + _fuzz_cases(CASE_COUNT)

    def test_per_order_counts_zero_to_five_all_appear(self):
        seen = set()
        for case in self.cases:
            per_order = {}
            for _name, (verdict, order, _s, _b) in _oracle_superseded(case).items():
                if verdict != "anomaly":
                    per_order[order] = per_order.get(order, 0) + 1
            seen.update(per_order.values())
            if not per_order:
                seen.add(0)
        self.assertEqual({0, 1, 2, 3, 4, 5}, seen & {0, 1, 2, 3, 4, 5})

    def test_keep_and_day_dimensions_are_covered(self):
        self.assertEqual({0, 1, 2, 3}, {case.keep for case in self.cases})
        self.assertEqual({1, 90}, {case.days for case in self.cases})
        self.assertEqual({1, 14}, {case.run_days for case in self.cases})

    def test_every_entry_kind_and_defect_appears(self):
        kinds = {kind for case in self.cases for _n, kind, _m in case.superseded + case.reports}
        self.assertEqual({"dir", "link_dir", "file", "link_file", "link_dangling"}, kinds)
        member_kinds = {
            kind
            for case in self.cases
            for _n, _k, members in case.superseded + case.reports
            for _mn, kind, _s in members
        }
        self.assertEqual({"reg", "link", "dir"}, member_kinds)

    def test_boundary_and_future_ages_appear(self):
        deltas = set()
        future = False
        for case in self.cases:
            now_micros = _oracle_micros((case.now.year, case.now.month, case.now.day, case.now.hour, case.now.minute, case.now.second, case.now.microsecond))
            for name, _kind, _members in case.reports:
                stamp = _oracle_stamp(name)
                if stamp is None:
                    continue
                age = now_micros - _oracle_micros(stamp)
                if age < 0:
                    future = True
                deltas.add(age - case.days * 86_400 * 1_000_000)
        self.assertTrue({-1, 0, 1} <= deltas)
        self.assertTrue(future)

    def test_every_runs_verdict_kind_and_defect_appears(self):
        verdicts = set()
        whats = set()
        top_anomalies = order_anomalies = 0
        for case in self.cases:
            for (order, _name), (verdict, what, _stamp) in _oracle_runs(case).items():
                verdicts.add(verdict)
                whats.add(what)
                if verdict == "anomaly":
                    if order is None:
                        top_anomalies += 1
                    else:
                        order_anomalies += 1
        self.assertEqual({"delete", "keep", "latest_proof", "anomaly"}, verdicts)
        self.assertEqual({"run", "temp", None}, whats)
        self.assertTrue(top_anomalies and order_anomalies)
        run_kinds = {kind for case in self.cases for _n, kind, _c in case.runs}
        self.assertEqual({"dir", "link_dir", "file", "link_file", "link_dangling"}, run_kinds)
        child_kinds = {
            kind for case in self.cases for _n, top, children in case.runs if top == "dir" for _c, kind, _m in children
        }
        self.assertEqual({"dir", "link_dir", "file", "link_file", "link_dangling"}, child_kinds)

    def test_proof_only_and_leftover_contents_both_decide_the_latest_proof(self):
        latest_over_leftover = older_proof_deleted = leftover_newest = False
        for case in self.cases:
            verdicts = _oracle_runs(case)
            for top, top_kind, children in case.runs:
                if top_kind != "dir":
                    continue
                stamps = {name: verdicts[(top, name)] for name, kind, _m in children if (top, name) in verdicts}
                latest = [v for v in stamps.values() if v[0] == "latest_proof"]
                if latest:
                    newest_run = max(v[2] for v in stamps.values() if v[1] == "run")
                    if latest[0][2] != newest_run:
                        latest_over_leftover = True
                    if any(v[0] == "delete" and v[1] == "run" and v[2] < latest[0][2] for v in stamps.values()):
                        older_proof_deleted = True
                if any(v[0] == "delete" and v[1] == "run" for v in stamps.values()) and not latest:
                    leftover_newest = True
        self.assertTrue(latest_over_leftover and older_proof_deleted and leftover_newest)

    def test_run_boundary_and_future_ages_appear(self):
        deltas = set()
        future = False
        for case in self.cases:
            now = case.run_now
            now_micros = _oracle_micros((now.year, now.month, now.day, now.hour, now.minute, now.second, now.microsecond))
            for _top, top_kind, children in case.runs:
                if top_kind != "dir":
                    continue
                for name, _kind, _members in children:
                    stamp = _oracle_run_stamp(name) or (_oracle_run_stamp(name[5:]) if name[:5] == ".tmp-" else None)
                    if stamp is None:
                        continue
                    age = now_micros - _oracle_micros(stamp)
                    if age < 0:
                        future = True
                    deltas.add(age - case.run_days * 86_400 * 1_000_000)
        self.assertTrue({-1, 0, 1} <= deltas)
        self.assertTrue(future)

    def test_lenient_and_malformed_names_appear(self):
        names = {name for case in self.cases for name, _k, _m in case.superseded + case.reports}
        for needle in ("superseded-2026112T041025612568Z", "20261123T041025612568z", "20261340T000000000000Z"):
            self.assertIn(needle, names)
        run_names = {n for case in self.cases for _t, k, c in case.runs if k == "dir" for n, _k, _m in c}
        for needle in ("2026112T035401Z", "20261123T035401z", "20261340T000000Z", ".tmp-20261123T035401z"):
            self.assertIn(needle, run_names)


class DifferentialTest(unittest.TestCase):
    def _assert_agreement(self, totals):
        for area, (leak, strand, other) in totals.items():
            with self.subTest(area=area):
                self.assertEqual([], leak[:5], "LEAK: the code deletes what the oracle keeps")
                self.assertLessEqual(len(strand), STRAND_BASELINE, strand[:5])
                self.assertEqual([], other[:5])

    def test_the_enumerated_cases_agree(self):
        self._assert_agreement(
            _run_cases(_enumerated_cases() + _enumerated_run_cases(), plan_superseded, plan_reports, plan_runs)
        )

    def test_the_seeded_fuzz_agrees(self):
        self._assert_agreement(
            _run_cases(_fuzz_cases(CASE_COUNT), plan_superseded, plan_reports, plan_runs)
        )

    def test_the_strict_run_parser_agrees_with_the_oracle(self):
        leak, strand, other = _run_parse_cases(_run_names(), parse_run_timestamp, _oracle_run_stamp)
        self.assertEqual([], leak[:5], "LEAK: parsed a run name the oracle rejects")
        self.assertLessEqual(len(strand), STRAND_BASELINE, strand[:5])
        self.assertEqual([], other[:5])

    def test_the_strict_parser_agrees_with_the_oracle(self):
        leak, strand, other = _run_parse_cases(_parse_names(), parse_report_timestamp)
        self.assertEqual([], leak[:5], "LEAK: parsed a name the oracle rejects")
        self.assertLessEqual(len(strand), STRAND_BASELINE, strand[:5])
        self.assertEqual([], other[:5])

    def test_disagreement_counts_are_all_zero_for_the_real_code(self):
        counts = _disagreement_counts(plan_superseded, plan_reports, parse_report_timestamp)
        self.assertEqual(
            {
                "superseded": 0,
                "reports": 0,
                "runs": 0,
                "parse": 0,
                "parse_run": 0,
                "leak": 0,
                "strand": 0,
                "other": 0,
            },
            counts,
        )

    def test_the_same_seed_gives_the_same_cases(self):
        def fingerprint(cases):
            return [
                (c.keep, c.days, c.now, c.superseded, c.reports, c.runs, c.run_days, c.run_now)
                for c in cases
            ]

        self.assertEqual(fingerprint(_fuzz_cases(200)), fingerprint(_fuzz_cases(200)))
        self.assertNotEqual(fingerprint(_fuzz_cases(200)), fingerprint(_fuzz_cases(200, seed=SEED + 1)))

    def test_the_oracle_catches_a_deliberately_leaky_planner(self):
        def leaky(artifacts_dir, *, keep):
            # Marks every superseded-prefixed entry deletable, anomalies included.
            items = plan_superseded(artifacts_dir, keep=keep)
            return tuple(
                type(item)(
                    kind=item.kind,
                    name=item.name,
                    order_id=item.order_id,
                    timestamp=item.timestamp,
                    byte_count=item.byte_count,
                    disposition="would_delete",
                )
                for item in items
            )

        totals = _run_cases(_enumerated_cases(), leaky, plan_reports)
        self.assertTrue(totals["superseded"][0], "a leaky planner must be reported as a leak")

    def test_the_oracle_catches_a_leaky_runs_planner(self):
        def leaky(run_root, *, now, older_than_days):
            # Marks every item deletable, anomalies and the latest proof included.
            items = plan_runs(run_root, now=now, older_than_days=older_than_days)
            return tuple(
                type(item)(
                    kind=item.kind,
                    name=item.name,
                    order_id=item.order_id,
                    timestamp=item.timestamp,
                    byte_count=item.byte_count,
                    disposition="would_delete",
                )
                for item in items
            )

        totals = _run_cases(_enumerated_run_cases(), plan_superseded, plan_reports, leaky)
        self.assertTrue(totals["runs"][0], "a leaky runs planner must be reported as a leak")

    def test_the_oracle_catches_a_planner_that_deletes_the_latest_proof(self):
        def forgetful(run_root, *, now, older_than_days):
            items = plan_runs(run_root, now=now, older_than_days=older_than_days)
            return tuple(
                type(item)(
                    kind=item.kind,
                    name=item.name,
                    order_id=item.order_id,
                    timestamp=item.timestamp,
                    byte_count=item.byte_count,
                    disposition="would_delete" if item.disposition == "kept_latest_proof" else item.disposition,
                )
                for item in items
            )

        totals = _run_cases(_enumerated_run_cases(), plan_superseded, plan_reports, forgetful)
        self.assertTrue(totals["runs"][0], "deleting the latest proof must be reported as a leak")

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

    def test_only_the_functions_under_test_come_from_artifact_retention(self):
        imported = self._imported_from("vicmap_acquire.artifact_retention")
        self.assertEqual(
            {
                "plan_superseded",
                "plan_reports",
                "plan_runs",
                "parse_report_timestamp",
                "parse_run_timestamp",
            },
            imported,
        )
        self.assertFalse({name for name in imported if name.startswith("_")})

    def test_the_module_is_never_imported_whole_or_as_a_name(self):
        for node in ast.walk(self.tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    self.assertFalse(alias.name.startswith("vicmap_acquire"), alias.name)
            if isinstance(node, ast.ImportFrom) and node.module == "vicmap_acquire":
                self.fail("from vicmap_acquire import ... is not allowed here")

    def test_no_other_project_module_is_imported(self):
        for node in ast.walk(self.tree):
            if isinstance(node, ast.ImportFrom) and node.module is not None:
                if node.module.startswith("vicmap_acquire"):
                    self.assertEqual("vicmap_acquire.artifact_retention", node.module)

    def test_the_oracle_never_reads_the_modules_attributes(self):
        for node in ast.walk(self.tree):
            if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
                self.assertNotEqual("artifact_retention", node.value.id)

    def test_the_oracle_does_not_use_strptime_or_the_writers_formatter(self):
        source = Path(__file__).read_text(encoding="utf-8")
        oracle_start = source.index("def _oracle_stamp")
        oracle_end = source.index("# Materialising a description")
        oracle = source[oracle_start:oracle_end]
        for forbidden in ("strptime", "report_directory_name", "re.compile", "fullmatch"):
            self.assertNotIn(forbidden, oracle)


if __name__ == "__main__":
    unittest.main()
