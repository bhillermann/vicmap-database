"""Tests for ``vicmap_acquire.scheduled_state``: the ``last-run.json`` contract.

The three key sets are pinned here as literals, because Phase 13's notifier and
any monitor read this file: a drift in the module must break a test, not a
reader (D-207). Every file lives in a temporary directory.
"""

from __future__ import annotations

import json
import os
import stat
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from vicmap_acquire import scheduled_state
from vicmap_acquire.scheduled_state import (
    LAST_RUN_FILE_NAME,
    StateWriteFailed,
    build_last_run,
    write_last_run,
)

STARTED = datetime(2026, 12, 4, 1, 2, 3, tzinfo=timezone.utc)
FINISHED = datetime(2026, 12, 4, 1, 12, 3, tzinfo=timezone.utc)
STEP_NAMES = ("retention", "batch", "completion", "staging_prune")


def _steps(outcome: str = "ok") -> list[dict]:
    return [
        {
            "step": name,
            "outcome": outcome,
            "codes": [],
            "order_ids": [],
            "report_directory": None,
        }
        for name in STEP_NAMES
    ]


def _payload(**overrides) -> dict:
    fields = dict(
        outcome="completed",
        exit_code=0,
        started_at=STARTED,
        finished_at=FINISHED,
        last_success=FINISHED,
        report_directory="20261204T010203000000Z",
        steps=_steps(),
        failure_codes=(),
        failed_order_ids=(),
        standing_actions=(),
    )
    fields.update(overrides)
    return build_last_run(**fields)


class KeySetPinTest(unittest.TestCase):
    LEGACY_KEYS = frozenset(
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

    def test_last_run_legacy_keys_are_the_eleven_phase_11_keys(self):
        self.assertEqual(self.LEGACY_KEYS, scheduled_state.LAST_RUN_LEGACY_KEYS)
        self.assertEqual(11, len(scheduled_state.LAST_RUN_LEGACY_KEYS))

    def test_last_run_keys_are_the_legacy_keys_plus_invocation_id(self):
        # D-240: additive under D-207, so the schema version stays 1.
        self.assertEqual(
            self.LEGACY_KEYS | {"invocation_id"}, scheduled_state.LAST_RUN_KEYS
        )
        self.assertEqual(12, len(scheduled_state.LAST_RUN_KEYS))
        self.assertEqual(1, scheduled_state.LAST_RUN_SCHEMA_VERSION)

    def test_the_invocation_id_pattern_is_32_lowercase_hex(self):
        self.assertEqual("[0-9a-f]{32}", scheduled_state.INVOCATION_ID_PATTERN.pattern)

    def test_step_entry_keys_are_pinned(self):
        self.assertEqual(
            frozenset({"step", "outcome", "codes", "order_ids", "report_directory"}),
            scheduled_state.STEP_ENTRY_KEYS,
        )

    def test_standing_action_keys_are_pinned(self):
        self.assertEqual(
            frozenset({"code", "order_id", "first_seen", "escalated"}),
            scheduled_state.STANDING_ACTION_KEYS,
        )

    def test_the_file_name_version_and_mode_are_pinned(self):
        self.assertEqual("last-run.json", LAST_RUN_FILE_NAME)
        self.assertEqual(1, scheduled_state.LAST_RUN_SCHEMA_VERSION)
        self.assertEqual(0o644, scheduled_state.LAST_RUN_MODE)


class BuildLastRunTest(unittest.TestCase):
    def test_a_valid_payload_has_exactly_the_key_set(self):
        payload = _payload()
        self.assertEqual(scheduled_state.LAST_RUN_KEYS, set(payload))
        self.assertEqual(1, payload["schema_version"])
        self.assertEqual("2026-12-04T01:12:03.000000+00:00", payload["last_success"])
        self.assertEqual(list(STEP_NAMES), [entry["step"] for entry in payload["steps"]])

    def test_a_null_last_success_and_report_directory_are_allowed(self):
        payload = _payload(last_success=None, report_directory=None)
        self.assertIsNone(payload["last_success"])
        self.assertIsNone(payload["report_directory"])

    def test_codes_and_order_ids_are_sorted_and_unique(self):
        payload = _payload(
            outcome="failed",
            exit_code=1,
            failure_codes=("db_connection_failed", "config_invalid", "config_invalid"),
            failed_order_ids=("B2", "A1", "A1"),
        )
        self.assertEqual(["config_invalid", "db_connection_failed"], payload["failure_codes"])
        self.assertEqual(["A1", "B2"], payload["failed_order_ids"])

    def test_a_standing_action_without_an_order_is_only_for_unclassified_mail(self):
        mail = {
            "code": "unclassified_mail",
            "order_id": None,
            "first_seen": STARTED,
            "escalated": False,
        }
        payload = _payload(standing_actions=[mail])
        self.assertEqual(
            [
                {
                    "code": "unclassified_mail",
                    "order_id": None,
                    "first_seen": "2026-12-04T01:02:03.000000+00:00",
                    "escalated": False,
                }
            ],
            payload["standing_actions"],
        )
        with self.assertRaises(ValueError):
            _payload(standing_actions=[{**mail, "code": "awaiting_operator_zip"}])

    def test_each_invalid_input_is_refused(self):
        bad_steps = _steps()
        bad_steps[0]["outcome"] = "great"
        extra_key = _steps()
        extra_key[0]["note"] = "x"
        cases = {
            "unknown outcome": dict(outcome="fine"),
            "exit code disagrees with the outcome": dict(exit_code=1),
            "bool exit code": dict(outcome="failed", exit_code=True, failure_codes=("config_invalid",)),
            "naive started_at": dict(started_at=datetime(2026, 12, 4, 1, 2, 3)),
            "naive finished_at": dict(finished_at=datetime(2026, 12, 4, 1, 2, 3)),
            "naive last_success": dict(last_success=datetime(2026, 12, 4, 1, 2, 3)),
            "bad order id": dict(failed_order_ids=("../etc",)),
            "bad report directory": dict(report_directory="reports/20261204"),
            "unknown failure code": dict(failure_codes=("free text from a child",)),
            "unknown step outcome": dict(steps=bad_steps),
            "extra step key": dict(steps=extra_key),
            "unknown step name": dict(steps=[{**_steps()[0], "step": "other"}]),
            "duplicate step": dict(steps=[_steps()[0], _steps()[0]]),
            "step code outside the vocabulary": dict(
                steps=[{**_steps()[0], "codes": ["host db.internal"]}]
            ),
            "non bool escalated": dict(
                standing_actions=[
                    {
                        "code": "awaiting_operator_zip",
                        "order_id": "TRC001",
                        "first_seen": STARTED,
                        "escalated": "yes",
                    }
                ]
            ),
        }
        for name, overrides in cases.items():
            with self.subTest(name):
                with self.assertRaises(ValueError):
                    _payload(**overrides)


class WriteLastRunTest(unittest.TestCase):
    def setUp(self) -> None:
        holder = tempfile.TemporaryDirectory()
        self.addCleanup(holder.cleanup)
        self.root = Path(holder.name)
        self.path = self.root / LAST_RUN_FILE_NAME

    def names(self) -> list[str]:
        return sorted(path.name for path in self.root.iterdir())

    def test_a_write_leaves_only_canonical_bytes_and_no_temp_file(self):
        payload = _payload()

        write_last_run(self.root, payload)

        self.assertEqual([LAST_RUN_FILE_NAME], self.names())
        expected = (
            json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
            + "\n"
        )
        self.assertEqual(expected, self.path.read_text(encoding="utf-8"))
        self.assertTrue(self.path.read_bytes().isascii())
        self.assertTrue(self.path.read_bytes().endswith(b"\n"))

    def test_the_file_mode_is_0644_whatever_the_umask(self):
        previous = os.umask(0o077)
        try:
            write_last_run(self.root, _payload())
        finally:
            os.umask(previous)

        self.assertEqual(0o644, stat.S_IMODE(self.path.stat().st_mode))

    def test_each_write_replaces_the_previous_file_and_keeps_no_history(self):
        write_last_run(self.root, _payload(outcome="completed"))
        write_last_run(
            self.root,
            _payload(
                outcome="failed",
                exit_code=1,
                last_success=None,
                failure_codes=("config_invalid",),
            ),
        )

        self.assertEqual([LAST_RUN_FILE_NAME], self.names())
        self.assertEqual("failed", json.loads(self.path.read_text(encoding="utf-8"))["outcome"])

    def test_a_failed_replace_raises_state_write_failed_and_leaves_no_temp_file(self):
        write_last_run(self.root, _payload(outcome="completed"))
        before = self.path.read_bytes()

        with mock.patch("vicmap_acquire.scheduled_state.os.replace", side_effect=OSError("boom")):
            with self.assertRaises(StateWriteFailed) as caught:
                write_last_run(self.root, _payload(outcome="skipped_lock_held"))

        self.assertEqual("state_write_failed", caught.exception.code)
        self.assertNotIn(str(self.root), str(caught.exception))
        self.assertEqual([LAST_RUN_FILE_NAME], self.names())
        self.assertEqual(before, self.path.read_bytes())

    def test_an_interrupt_during_the_write_leaves_no_temp_file(self):
        with mock.patch(
            "vicmap_acquire.scheduled_state.os.replace", side_effect=KeyboardInterrupt
        ):
            with self.assertRaises(KeyboardInterrupt):
                write_last_run(self.root, _payload())

        self.assertEqual([], self.names())

    def test_a_directory_at_the_target_path_is_a_state_write_failure(self):
        self.path.mkdir()

        with self.assertRaises(StateWriteFailed):
            write_last_run(self.root, _payload())

        self.assertEqual([LAST_RUN_FILE_NAME], self.names())

    def test_a_missing_directory_is_a_state_write_failure(self):
        with self.assertRaises(StateWriteFailed):
            write_last_run(self.root / "absent", _payload())

    def test_a_payload_without_the_key_set_is_refused_before_anything_is_written(self):
        with self.assertRaises(ValueError):
            write_last_run(self.root, {"schema_version": 1})
        self.assertEqual([], self.names())

    def test_non_ascii_content_is_refused_before_anything_is_written(self):
        payload = _payload()
        payload["outcome"] = "café"

        with self.assertRaises(ValueError):
            write_last_run(self.root, payload)

        self.assertEqual([], self.names())

    def test_invocation_id_defaults_to_null_and_accepts_none(self):
        self.assertIsNone(_payload()["invocation_id"])
        self.assertIsNone(_payload(invocation_id=None)["invocation_id"])

    def test_a_32_hex_invocation_id_is_written(self):
        self.assertEqual(
            "0123456789abcdef0123456789abcdef",
            _payload(invocation_id="0123456789abcdef0123456789abcdef")["invocation_id"],
        )

    def test_a_malformed_invocation_id_is_refused(self):
        for value in (
            "0123456789abcdef0123456789abcde",  # 31 hex
            "0123456789abcdef0123456789abcdef0",  # 33 hex
            "0123456789ABCDEF0123456789ABCDEF",  # uppercase
            "0123456789abcdef0123456789abcde\n",
            "",
            12345,
            b"0123456789abcdef0123456789abcdef",
            True,
        ):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    _payload(invocation_id=value)

    def test_the_module_never_names_a_database_driver(self):
        text = Path(scheduled_state.__file__).read_text(encoding="utf-8")
        for token in ("psycopg", "sqlalchemy", "asyncpg", "pg8000"):
            self.assertNotIn(token, text)


class ReadLastSuccessTest(unittest.TestCase):
    """``read_last_success`` never raises for content: a file that is absent,
    unreadable or not the schema-version-1 shape reads as stale (``None``)."""

    def setUp(self) -> None:
        holder = tempfile.TemporaryDirectory()
        self.addCleanup(holder.cleanup)
        self.root = Path(holder.name)
        self.path = self.root / LAST_RUN_FILE_NAME

    def _write_document(self, **changes) -> None:
        document = _payload()
        document.update(changes)
        self.path.write_text(json.dumps(document), encoding="utf-8")

    def test_a_valid_file_returns_its_last_success(self):
        write_last_run(self.root, _payload(last_success=FINISHED))

        self.assertEqual(FINISHED, scheduled_state.read_last_success(self.root))
        self.assertEqual(timedelta(0), scheduled_state.read_last_success(self.root).utcoffset())

    def test_a_legacy_eleven_key_file_still_returns_its_last_success(self):
        document = _payload(last_success=FINISHED)
        del document["invocation_id"]
        self.assertEqual(scheduled_state.LAST_RUN_LEGACY_KEYS, set(document))
        self.path.write_text(json.dumps(document), encoding="utf-8")

        self.assertEqual(FINISHED, scheduled_state.read_last_success(self.root))

    def test_a_twelve_key_file_returns_its_last_success(self):
        write_last_run(
            self.root,
            _payload(last_success=FINISHED, invocation_id="a" * 32),
        )

        self.assertEqual(FINISHED, scheduled_state.read_last_success(self.root))

    def test_write_last_run_still_requires_exactly_the_twelve_keys(self):
        legacy = _payload()
        del legacy["invocation_id"]
        with self.assertRaises(ValueError):
            write_last_run(self.root, legacy)
        self.assertFalse(self.path.exists())

    def test_a_null_last_success_reads_as_none(self):
        write_last_run(self.root, _payload(last_success=None))

        self.assertIsNone(scheduled_state.read_last_success(self.root))

    def test_an_absent_file_reads_as_none(self):
        self.assertIsNone(scheduled_state.read_last_success(self.root))

    def test_a_directory_at_the_path_reads_as_none(self):
        self.path.mkdir()

        self.assertIsNone(scheduled_state.read_last_success(self.root))

    def test_non_json_and_non_utf8_content_read_as_none(self):
        for content in (b"not json", b"", b"\xff\xfe\x00", b"[1,2,3]", b'"text"', b"null"):
            with self.subTest(content=content):
                self.path.write_bytes(content)
                self.assertIsNone(scheduled_state.read_last_success(self.root))

    def test_an_oversized_file_reads_as_none(self):
        self.path.write_bytes(b" " * (2 << 20))

        self.assertIsNone(scheduled_state.read_last_success(self.root))

    def test_a_deeply_nested_document_reads_as_none(self):
        self.path.write_bytes(b"[" * 100000 + b"]" * 100000)

        self.assertIsNone(scheduled_state.read_last_success(self.root))

    def test_schema_version_2_reads_as_none(self):
        self._write_document(schema_version=2)

        self.assertIsNone(scheduled_state.read_last_success(self.root))

    def test_a_bool_schema_version_reads_as_none(self):
        self._write_document(schema_version=True)

        self.assertIsNone(scheduled_state.read_last_success(self.root))

    def test_an_extra_key_reads_as_none(self):
        self._write_document(extra="x")

        self.assertIsNone(scheduled_state.read_last_success(self.root))

    def test_a_missing_key_reads_as_none(self):
        document = _payload()
        del document["standing_actions"]
        self.path.write_text(json.dumps(document), encoding="utf-8")

        self.assertIsNone(scheduled_state.read_last_success(self.root))

    def test_a_naive_or_garbled_last_success_reads_as_none(self):
        for value in ("2026-12-04T01:12:03", "yesterday", "", 5, True, ["x"]):
            with self.subTest(value=value):
                self._write_document(last_success=value)
                self.assertIsNone(scheduled_state.read_last_success(self.root))

    def test_a_last_success_in_another_offset_reads_as_none(self):
        self._write_document(last_success="2026-12-04T11:12:03+10:00")

        self.assertIsNone(scheduled_state.read_last_success(self.root))

    def test_a_z_suffixed_utc_timestamp_is_accepted(self):
        self._write_document(last_success="2026-12-04T01:12:03Z")

        self.assertEqual(FINISHED, scheduled_state.read_last_success(self.root))


class ParseLastRunTest(unittest.TestCase):
    """``parse_last_run`` is the notifier's strict reader: one pass, no
    partial trust, every fault the same closed ``LastRunInvalid``."""

    INVOCATION = "0123456789abcdef0123456789abcdef"

    def setUp(self) -> None:
        holder = tempfile.TemporaryDirectory()
        self.addCleanup(holder.cleanup)
        self.root = Path(holder.name)

    def _bytes(self, **changes) -> bytes:
        document = _payload(invocation_id=self.INVOCATION)
        document.update(changes)
        return json.dumps(document, sort_keys=True, separators=(",", ":")).encode()

    def test_a_written_file_round_trips(self):
        payload = _payload(
            outcome="failed",
            exit_code=1,
            failure_codes=("held_for_review",),
            failed_order_ids=("OK0VUZ",),
            last_success=FINISHED,
            standing_actions=(
                {
                    "code": "awaiting_operator_zip",
                    "order_id": "EXP001",
                    "first_seen": STARTED,
                    "escalated": True,
                },
            ),
            invocation_id=self.INVOCATION,
        )
        write_last_run(self.root, payload)

        record = scheduled_state.parse_last_run(
            (self.root / LAST_RUN_FILE_NAME).read_bytes()
        )

        self.assertEqual("failed", record.outcome)
        self.assertEqual(1, record.exit_code)
        self.assertEqual(STARTED, record.started_at)
        self.assertEqual(FINISHED, record.finished_at)
        self.assertEqual(FINISHED, record.last_success)
        self.assertEqual(("held_for_review",), record.failure_codes)
        self.assertEqual(("OK0VUZ",), record.failed_order_ids)
        self.assertEqual(
            (("awaiting_operator_zip", "EXP001", STARTED, True),),
            record.standing_actions,
        )
        self.assertEqual(self.INVOCATION, record.invocation_id)
        self.assertEqual(STEP_NAMES, tuple(step["step"] for step in record.steps))

    def test_a_null_invocation_id_and_last_success_round_trip(self):
        record = scheduled_state.parse_last_run(self._bytes(
            invocation_id=None, last_success=None, report_directory=None
        ))

        self.assertIsNone(record.invocation_id)
        self.assertIsNone(record.last_success)
        self.assertIsNone(record.report_directory)

    def test_a_legacy_eleven_key_file_parses_with_no_invocation_id(self):
        document = _payload()
        del document["invocation_id"]

        record = scheduled_state.parse_last_run(json.dumps(document).encode())

        self.assertIsNone(record.invocation_id)
        self.assertEqual(FINISHED, record.last_success)

    def test_an_eleven_plus_one_unknown_key_document_is_refused(self):
        document = _payload()
        del document["invocation_id"]
        document["extra"] = "x"

        with self.assertRaises(scheduled_state.LastRunInvalid):
            scheduled_state.parse_last_run(json.dumps(document).encode())

    def test_every_untrustworthy_document_raises_the_one_closed_fault(self):
        good = json.loads(self._bytes())
        cases = {
            "empty": b"",
            "not json": b"not json",
            "not an object": b"[1,2,3]",
            "oversized": b" " * ((1 << 20) + 1),
            "non-ascii": self._bytes().replace(b"completed", "complete\u00e9".encode()),
            "duplicate key": b'{"schema_version":1,"schema_version":1}',
            "nan constant": self._bytes().replace(b'"exit_code":0', b'"exit_code":NaN'),
            "deeply nested": b"[" * 100000 + b"]" * 100000,
            "schema 2": self._bytes(schema_version=2),
            "bool schema": self._bytes(schema_version=True),
            "unknown outcome": self._bytes(outcome="exploded"),
            "exit code mismatch": self._bytes(exit_code=1),
            "bool exit code": self._bytes(exit_code=False),
            "naive timestamp": self._bytes(started_at="2026-12-04T01:02:03"),
            "z timestamp": self._bytes(started_at="2026-12-04T01:02:03Z"),
            "non-canonical offset": self._bytes(
                started_at="2026-12-04T11:02:03.000000+10:00"
            ),
            "bad code": self._bytes(failure_codes=["not_a_code"]),
            "unsorted codes": self._bytes(
                failure_codes=["step_killed", "held_for_review"]
            ),
            "string codes": self._bytes(failure_codes="held_for_review"),
            "unsafe order id": self._bytes(failed_order_ids=["../etc"]),
            "bad hex id": self._bytes(invocation_id="ABC"),
            "int invocation": self._bytes(invocation_id=7),
            "bad report dir": self._bytes(report_directory="reports/x"),
            "step with extra key": self._bytes(
                steps=[dict(good["steps"][0], extra=1)] + good["steps"][1:]
            ),
            "one bad step code": self._bytes(
                steps=[dict(good["steps"][0], codes=["nope"])] + good["steps"][1:]
            ),
            "duplicate steps": self._bytes(steps=[good["steps"][0]] * 4),
            "standing not list": self._bytes(standing_actions={}),
            "standing bad entry": self._bytes(standing_actions=[1]),
            "bool escalated as int": self._bytes(
                standing_actions=[
                    {
                        "code": "awaiting_operator_zip",
                        "order_id": "EXP001",
                        "first_seen": None,
                        "escalated": 1,
                    }
                ]
            ),
        }
        for name, raw in cases.items():
            with self.subTest(name):
                with self.assertRaises(scheduled_state.LastRunInvalid) as caught:
                    scheduled_state.parse_last_run(raw)
                self.assertEqual("last_run_invalid", caught.exception.code)
                self.assertEqual("last_run_invalid", str(caught.exception))

    def test_a_non_bytes_input_is_refused(self):
        for value in (None, "text", 5):
            with self.subTest(value=value):
                with self.assertRaises(scheduled_state.LastRunInvalid):
                    scheduled_state.parse_last_run(value)  # type: ignore[arg-type]


class StandingStateTest(unittest.TestCase):
    """standing.json (D-198): the first-seen clock of each standing condition."""

    ZIP_KEY = ("awaiting_operator_zip", "EXP001")
    SCAN_KEY = ("unclassified_mail", None)

    def setUp(self) -> None:
        holder = tempfile.TemporaryDirectory()
        self.addCleanup(holder.cleanup)
        self.root = Path(holder.name)
        self.path = self.root / "standing.json"

    def put(self, text: str | bytes) -> None:
        data = text.encode("utf-8") if isinstance(text, str) else text
        self.path.write_bytes(data)

    def document(self, conditions=None, **overrides) -> str:
        if conditions is None:
            conditions = [
                {
                    "code": "awaiting_operator_zip",
                    "key": "EXP001",
                    "first_seen": "2026-12-01T00:00:00.000000+00:00",
                }
            ]
        fields = {"schema_version": 1, "conditions": conditions}
        fields.update(overrides)
        return json.dumps(fields)

    def condition(self, **overrides) -> dict:
        fields = {
            "code": "awaiting_operator_zip",
            "key": "EXP001",
            "first_seen": "2026-12-01T00:00:00.000000+00:00",
        }
        fields.update(overrides)
        return fields

    def assertInvalid(self, text: str | bytes) -> None:
        self.put(text)
        before = self.path.read_bytes()
        with self.assertRaises(scheduled_state.StandingStateInvalid):
            scheduled_state.read_standing(self.root)
        self.assertEqual(before, self.path.read_bytes())

    def test_the_constants_are_the_contract(self):
        self.assertEqual("standing.json", scheduled_state.STANDING_FILE_NAME)
        self.assertEqual(1, scheduled_state.STANDING_SCHEMA_VERSION)
        self.assertEqual(0o640, scheduled_state.STANDING_MODE)
        self.assertEqual(
            frozenset({"schema_version", "conditions"}), scheduled_state.STANDING_KEYS
        )
        self.assertEqual(
            frozenset({"code", "key", "first_seen"}), scheduled_state.CONDITION_KEYS
        )
        self.assertEqual("scan", scheduled_state.SCAN_KEY)
        self.assertEqual(10000, scheduled_state.MAX_STANDING_CONDITIONS)

    def test_an_absent_file_is_an_empty_state(self):
        self.assertEqual({}, scheduled_state.read_standing(self.root))
        self.assertFalse(self.path.exists())

    def test_a_state_round_trips_including_the_scan_level_key(self):
        state = {
            self.ZIP_KEY: datetime(2026, 12, 1, 0, 0, 0, 123456, tzinfo=timezone.utc),
            ("awaiting_operator_zip", "ABC9"): STARTED,
            self.SCAN_KEY: FINISHED,
        }

        scheduled_state.write_standing(self.root, state)

        self.assertEqual(state, scheduled_state.read_standing(self.root))

    def test_a_non_utc_aware_datetime_is_stored_as_the_same_instant_in_utc(self):
        local = datetime(2026, 12, 4, 11, 0, 0, tzinfo=timezone(timedelta(hours=10)))

        scheduled_state.write_standing(self.root, {self.ZIP_KEY: local})

        self.assertEqual(
            "2026-12-04T01:00:00.000000+00:00",
            json.loads(self.path.read_text(encoding="utf-8"))["conditions"][0]["first_seen"],
        )

    def test_the_file_is_canonical_sorted_json_with_mode_0640_whatever_the_umask(self):
        previous = os.umask(0o077 ^ 0o777)  # a permissive umask must not widen it
        try:
            scheduled_state.write_standing(
                self.root,
                {
                    ("unclassified_mail", None): STARTED,
                    ("awaiting_operator_zip", "ZZZ9"): STARTED,
                    ("awaiting_operator_zip", "AAA1"): FINISHED,
                },
            )
        finally:
            os.umask(previous)

        self.assertEqual(0o640, stat.S_IMODE(self.path.stat().st_mode))
        document = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual({"schema_version", "conditions"}, set(document))
        self.assertEqual(
            [
                ("awaiting_operator_zip", "AAA1"),
                ("awaiting_operator_zip", "ZZZ9"),
                ("unclassified_mail", "scan"),
            ],
            [(item["code"], item["key"]) for item in document["conditions"]],
        )
        self.assertEqual(
            json.dumps(document, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
            + "\n",
            self.path.read_text(encoding="utf-8"),
        )

    def test_the_file_is_0640_under_a_strict_umask_too(self):
        previous = os.umask(0o077)  # a strict umask must not narrow it
        try:
            scheduled_state.write_standing(self.root, {("unclassified_mail", None): STARTED})
        finally:
            os.umask(previous)

        self.assertEqual(0o640, stat.S_IMODE(self.path.stat().st_mode))

    def test_a_write_leaves_no_temp_file_and_a_failed_write_leaves_none_either(self):
        scheduled_state.write_standing(self.root, {self.ZIP_KEY: STARTED})
        self.assertEqual(["standing.json"], sorted(p.name for p in self.root.iterdir()))

        with mock.patch.object(scheduled_state.os, "replace", side_effect=OSError("nope")):
            with self.assertRaises(StateWriteFailed):
                scheduled_state.write_standing(self.root, {self.ZIP_KEY: FINISHED})

        self.assertEqual(["standing.json"], sorted(p.name for p in self.root.iterdir()))
        self.assertEqual({self.ZIP_KEY: STARTED}, scheduled_state.read_standing(self.root))

    def test_an_empty_state_writes_a_valid_empty_file(self):
        scheduled_state.write_standing(self.root, {})

        self.assertEqual({}, scheduled_state.read_standing(self.root))
        self.assertTrue(self.path.is_file())

    def test_a_valid_hand_written_file_is_accepted(self):
        self.put(self.document([self.condition(), self.condition(code="unclassified_mail", key="scan")]))

        state = scheduled_state.read_standing(self.root)

        self.assertEqual({self.ZIP_KEY, self.SCAN_KEY}, set(state))
        self.assertEqual(
            datetime(2026, 12, 1, tzinfo=timezone.utc), state[self.ZIP_KEY]
        )

    def test_garbage_and_non_json_are_invalid(self):
        for text in (
            "",
            "{not json",
            "null",
            "[]",
            '"standing"',
            "\ufeff{}",
            b"\xff\xfe\x00",
            '{"schema_version":1,"conditions":[]} trailing',
            '{"schema_version":1,"conditions":[],"conditions":[]}',
            '{"schema_version":NaN,"conditions":[]}',
        ):
            with self.subTest(text=text):
                self.assertInvalid(text)

    def test_the_top_level_keys_must_be_exactly_the_two(self):
        self.assertInvalid(json.dumps({"schema_version": 1}))
        self.assertInvalid(json.dumps({"conditions": []}))
        self.assertInvalid(self.document(extra=1))
        self.assertInvalid(json.dumps({"schema_version": 1, "conditions": [], "other": 1}))

    def test_another_schema_version_is_invalid(self):
        for version in (2, 0, "1", 1.0, True, None):
            with self.subTest(version=version):
                self.assertInvalid(self.document(schema_version=version))

    def test_conditions_must_be_a_list(self):
        for value in ({}, "x", None, 3):
            with self.subTest(value=value):
                self.assertInvalid(
                    json.dumps({"schema_version": 1, "conditions": value})
                )

    def test_a_condition_needs_exactly_its_three_keys(self):
        self.assertInvalid(self.document([{"code": "awaiting_operator_zip", "key": "EXP001"}]))
        self.assertInvalid(self.document([self.condition(extra=1)]))
        self.assertInvalid(self.document(["EXP001"]))

    def test_an_unknown_code_is_invalid(self):
        for code in ("held_for_review", "standing_action_escalated", "", None, 7):
            with self.subTest(code=code):
                self.assertInvalid(self.document([self.condition(code=code)]))

    def test_awaiting_operator_zip_needs_an_order_id_key(self):
        for key in ("scan", "", "bad key", "a/b", "EXP-001", None, 5, "EXP001\n"):
            with self.subTest(key=key):
                self.assertInvalid(self.document([self.condition(key=key)]))

    def test_unclassified_mail_is_keyed_by_scan_only(self):
        for key in ("EXP001", "SCAN", "", None):
            with self.subTest(key=key):
                self.assertInvalid(
                    self.document([self.condition(code="unclassified_mail", key=key)])
                )

    def test_a_first_seen_must_be_a_utc_timestamp(self):
        for value in (
            "2026-12-01T00:00:00",
            "2026-12-01",
            "2026-12-01T10:00:00+10:00",
            "yesterday",
            "",
            None,
            1764547200,
            True,
        ):
            with self.subTest(value=value):
                self.assertInvalid(self.document([self.condition(first_seen=value)]))

    def test_a_z_suffixed_utc_timestamp_is_accepted(self):
        self.put(self.document([self.condition(first_seen="2026-12-01T00:00:00Z")]))

        self.assertEqual(
            {self.ZIP_KEY: datetime(2026, 12, 1, tzinfo=timezone.utc)},
            scheduled_state.read_standing(self.root),
        )

    def test_a_repeated_code_and_key_is_invalid(self):
        self.assertInvalid(self.document([self.condition(), self.condition()]))
        self.assertInvalid(
            self.document(
                [
                    self.condition(first_seen="2026-12-01T00:00:00Z"),
                    self.condition(first_seen="2026-12-02T00:00:00Z"),
                ]
            )
        )

    def test_more_than_the_bound_is_invalid_and_exactly_the_bound_is_valid(self):
        def many(count):
            return [
                self.condition(key=f"ORD{index:05d}") for index in range(count)
            ]

        limit = scheduled_state.MAX_STANDING_CONDITIONS
        self.put(self.document(many(limit)))
        self.assertEqual(limit, len(scheduled_state.read_standing(self.root)))

        self.assertInvalid(self.document(many(limit + 1)))

    def test_an_oversized_file_is_invalid_without_being_parsed(self):
        self.assertInvalid(b" " * (4 * 1024 * 1024))

    def test_an_unreadable_path_is_invalid_not_empty(self):
        self.path.mkdir()

        with self.assertRaises(scheduled_state.StandingStateInvalid):
            scheduled_state.read_standing(self.root)
        self.assertTrue(self.path.is_dir())

    def test_the_invalid_fault_carries_no_path_or_content(self):
        self.put('{"secret": "TOPSECRET-VALUE"}')

        with self.assertRaises(scheduled_state.StandingStateInvalid) as caught:
            scheduled_state.read_standing(self.root)

        self.assertEqual("standing_state_invalid", caught.exception.code)
        self.assertEqual("standing_state_invalid", str(caught.exception))
        self.assertNotIn("TOPSECRET", repr(caught.exception))
        self.assertNotIn(str(self.root), repr(caught.exception))
        self.assertIsNone(caught.exception.__cause__)

    def test_a_state_the_reader_would_refuse_is_never_written(self):
        for state in (
            {("awaiting_operator_zip", None): STARTED},
            {("awaiting_operator_zip", "scan"): STARTED},
            {("awaiting_operator_zip", "bad key"): STARTED},
            {("unclassified_mail", "EXP001"): STARTED},
            {("held_for_review", "EXP001"): STARTED},
        ):
            with self.subTest(state=state):
                with self.assertRaises(ValueError):
                    scheduled_state.write_standing(self.root, state)
                self.assertEqual([], list(self.root.iterdir()))

    def test_a_naive_datetime_is_never_written(self):
        with self.assertRaises(ValueError):
            scheduled_state.write_standing(
                self.root, {self.ZIP_KEY: datetime(2026, 12, 1)}
            )
        self.assertEqual([], list(self.root.iterdir()))

    def test_the_state_module_does_not_import_the_cycle_module(self):
        source = Path(scheduled_state.__file__).read_text(encoding="utf-8")
        self.assertNotIn("from vicmap_acquire.scheduled import", source)
        self.assertNotIn("from vicmap_acquire import scheduled\n", source)
        self.assertNotIn("import vicmap_acquire.scheduled\n", source)


if __name__ == "__main__":
    unittest.main()
