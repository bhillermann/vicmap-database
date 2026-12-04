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
    def test_last_run_keys_are_the_schema_version_1_set(self):
        self.assertEqual(
            frozenset(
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
            ),
            scheduled_state.LAST_RUN_KEYS,
        )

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


if __name__ == "__main__":
    unittest.main()
