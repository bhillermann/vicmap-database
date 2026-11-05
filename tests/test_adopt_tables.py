"""Tests for ``adopt_tables.py``, the operator-confirmed adoption CLI (D-118..D-122).

The offline classes patch ``audit.list_unowned_tables`` and ``audit.adopt_table``
and drive ``main`` with injected streams: ``io.StringIO`` is never a TTY, and
``_Tty`` is a ``StringIO`` that says it is. Nothing here opens a database
connection unless the class name starts with ``Live``.
"""

from __future__ import annotations

import ast
import io
import json
import shutil
import tempfile
import unittest
from collections.abc import Mapping
from pathlib import Path
from unittest import mock

import adopt_tables
from vicmap_acquire import adoption, audit

REPO_ROOT = Path(__file__).resolve().parents[1]
PASSWORD = "s3cret-adopt-pw"
REFUSAL_LINE = (
    '{"event":"failure","hint":"run_adopt_tables_from_an_interactive_terminal",'
    '"reason":"adopt_not_interactive","stage":"configuration"}'
)
DIGEST_ONE = "0123456789ab" + "c" * 52
DIGEST_TWO = "fedcba987654" + "d" * 52
POINT_7899 = (adoption.GeometryColumn(column="geom", geometry_type="POINT", srid=7899),)
SEQ_RUN = "20260924T083137Z"


class _Tty(io.StringIO):
    def isatty(self) -> bool:
        return True


class _UntouchableEnviron(Mapping):
    """Fails the test if anything reads the environment."""

    def __getitem__(self, key):
        raise AssertionError(f"environment read: {key!r}")

    def __iter__(self):
        raise AssertionError("environment iterated")

    def __len__(self):
        raise AssertionError("environment sized")


def _facts(name, *, oid, rows, geometry=POINT_7899, digest=DIGEST_ONE, sequences=()):
    return adoption.TableFacts(
        target_table=name,
        table_oid=oid,
        row_count=rows,
        geometry=geometry,
        schema_digest=digest,
        sequence_names=tuple(sorted(sequences)),
    )


def _unowned(facts):
    return audit.UnownedTable(facts=facts, validations=())


def _manifest(order_id, run_ts, *tables):
    return adoption.ManifestEvidence(
        order_id=order_id,
        run_ts=run_ts,
        manifest_digest="a" * 64,
        target_tables=tuple(sorted(tables)),
    )


# t_one: OK0VUZ's run created it (sequence-run match); ABC123 also mentions it.
T_ONE = _facts(
    "t_one", oid=41001, rows=4222035, sequences=(f"t_one_{SEQ_RUN.casefold()}_gid_seq",)
)
# t_two: two orders mention it and nothing else decides: conflicting, no suggestion.
T_TWO = _facts("t_two", oid=41002, rows=12, geometry=(), digest=DIGEST_TWO)
MANIFESTS = (
    _manifest("OK0VUZ", SEQ_RUN, "t_one"),
    _manifest("ABC123", "20260901T000000Z", "t_one"),
    _manifest("AAA111", "20260902T000000Z", "t_two"),
    _manifest("BBB222", "20260903T000000Z", "t_two"),
)


class _CliHarness(unittest.TestCase):
    """A temporary copy of the repository's vicmap.toml (so the real config
    loaders run) with patched audit calls; ``runs/`` and ``reports/`` resolve
    under the temporary directory, never the repository's."""

    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="adopt-tables-"))
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.config = self.root / "vicmap.toml"
        shutil.copyfile(REPO_ROOT / "vicmap.toml", self.config)
        report_dir = self.root / "reports" / "20261105T120000000000Z"
        report_dir.mkdir(parents=True)
        (report_dir / "inventory.json").write_text(
            json.dumps({"orders": [{"order_id": "OK0VUZ", "status": "downloadable"}]}),
            encoding="utf-8",
        )
        self.listed = (_unowned(T_ONE), _unowned(T_TWO))
        self.manifests = MANIFESTS
        self.adopt_results = []

        self.list_mock = mock.Mock(side_effect=lambda policy, password: self.listed)
        self.adopt_mock = mock.Mock(side_effect=self._adopt)
        for name, replacement in (
            ("list_unowned_tables", self.list_mock),
            ("adopt_table", self.adopt_mock),
        ):
            patcher = mock.patch.object(audit, name, replacement)
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = mock.patch.object(
            adoption,
            "collect_manifest_evidence",
            side_effect=lambda run_root: (self.manifests, 1),
        )
        self.collect_mock = patcher.start()
        self.addCleanup(patcher.stop)

    def _adopt(self, policy, password, *, shown, order_id, suggested_order_id):
        if self.adopt_results:
            return self.adopt_results.pop(0)
        return audit.AdoptionResult(audit.AdoptionOutcome.ADOPTED, shown.target_table, None)

    def run_cli(self, *args, stdin, stdout=None, environ=None, config=True):
        stdout = io.StringIO() if stdout is None else stdout
        stderr = io.StringIO()
        argv = (["--config", str(self.config)] if config else []) + list(args)
        code = adopt_tables.main(
            argv,
            environ={"VICMAP_DB_PASSWORD": PASSWORD} if environ is None else environ,
            stdin=stdin,
            stdout=stdout,
            stderr=stderr,
        )
        return code, stdout.getvalue(), stderr.getvalue()

    def assert_no_secret_or_path(self, *texts):
        for text in texts:
            self.assertNotIn(PASSWORD, text)
            self.assertNotIn(str(self.root), text)


class AdoptTablesRefusalTest(_CliHarness):
    def _assert_refused(self, code, out, err):
        self.assertEqual(1, code)
        self.assertEqual(REFUSAL_LINE + "\n", err)
        self.assertEqual("", out)
        self.list_mock.assert_not_called()
        self.adopt_mock.assert_not_called()

    def test_piped_accept_with_a_tty_stdout_is_refused(self):
        stdin = io.StringIO("accept\n")
        self._assert_refused(
            *self.run_cli(stdin=stdin, stdout=_Tty(), environ=_UntouchableEnviron())
        )
        self.assertEqual(0, stdin.tell(), "stdin must not be read")

    def test_a_tty_stdin_with_a_non_tty_stdout_is_refused(self):
        self._assert_refused(
            *self.run_cli(
                stdin=_Tty("accept\n"), stdout=io.StringIO(), environ=_UntouchableEnviron()
            )
        )

    def test_no_tty_at_all_is_refused(self):
        self._assert_refused(
            *self.run_cli(stdin=io.StringIO("accept\n"), environ=_UntouchableEnviron())
        )

    def test_a_nonexistent_config_is_refused_as_not_interactive_not_config_invalid(self):
        self.config = self.root / "missing" / "vicmap.toml"
        with mock.patch("read_mailbox.load_database_config") as load:
            self._assert_refused(
                *self.run_cli(stdin=io.StringIO("accept\n"), environ=_UntouchableEnviron())
            )
        load.assert_not_called()
        self.collect_mock.assert_not_called()


class AdoptTablesListTest(_CliHarness):
    def _list(self, **kwargs):
        kwargs.setdefault("stdin", io.StringIO("accept\n"))
        return self.run_cli("--list", **kwargs)

    def test_lists_every_fact_and_writes_nothing(self):
        code, out, err = self._list()
        self.assertEqual(0, code, err)
        self.assertEqual("", err)
        self.adopt_mock.assert_not_called()
        self.list_mock.assert_called_once()
        for expected in (
            "t_one",
            "4222035",
            "POINT",
            "7899",
            "41001",
            DIGEST_ONE[:12],
            "OK0VUZ (sequence_run_match)",
            "ABC123",
            "downloadable",
            "t_two",
            "rows: 12",
            "non-spatial",
            "41002",
            DIGEST_TWO[:12],
            "conflicting_orders",
            "AAA111, BBB222",
            "skipped as unverifiable: 1",
        ):
            self.assertIn(expected, out)
        self.assertNotIn(DIGEST_ONE[:13], out)
        self.assertLess(out.index("t_one"), out.index("t_two"))
        self.assertEqual(
            "2 unowned table(s) listed; nothing was written.",
            out.rstrip("\n").splitlines()[-1],
        )
        self.assert_no_secret_or_path(out, err)

    def test_list_reads_no_answer_even_from_a_terminal(self):
        stdin = _Tty("accept\n")
        code, out, err = self._list(stdin=stdin, stdout=_Tty())
        self.assertEqual(0, code, err)
        self.assertEqual(0, stdin.tell())
        self.adopt_mock.assert_not_called()

    def test_zero_unowned_tables_still_says_nothing_was_written(self):
        self.listed = ()
        code, out, err = self._list()
        self.assertEqual(0, code, err)
        self.assertEqual(
            "0 unowned table(s) listed; nothing was written.",
            out.rstrip("\n").splitlines()[-1],
        )

    def test_a_missing_password_is_config_invalid_before_listing(self):
        for environ in ({}, {"VICMAP_DB_PASSWORD": ""}):
            code, out, err = self._list(environ=environ)
            self.assertEqual(1, code)
            self.assertEqual("config_invalid", json.loads(err)["reason"])
        self.list_mock.assert_not_called()

    def test_an_invalid_config_is_config_invalid(self):
        self.config.write_text("not toml [", encoding="utf-8")
        code, out, err = self._list()
        self.assertEqual(1, code)
        self.assertEqual("config_invalid", json.loads(err)["reason"])
        self.list_mock.assert_not_called()

    def test_an_audit_failure_renders_its_registered_reason(self):
        for failure, reason in (
            (audit.ReadFailed(), "db_audit_read_failed"),
            (audit.ConnectionFailed(), "db_connection_failed"),
            (audit.PrivilegeDenied(), "db_audit_privilege_denied"),
        ):
            self.list_mock.side_effect = failure
            code, out, err = self._list()
            self.assertEqual(1, code)
            self.assertEqual(1, len(err.splitlines()))
            self.assertEqual(reason, json.loads(err)["reason"])
            self.assert_no_secret_or_path(out, err)

    def test_an_unexpected_error_is_internal_failure(self):
        self.list_mock.side_effect = RuntimeError(f"boom {PASSWORD}")
        code, out, err = self._list()
        self.assertEqual(1, code)
        self.assertEqual("internal_failure", json.loads(err)["reason"])
        self.assert_no_secret_or_path(out, err)

    def test_policy_comes_from_the_config_and_the_password_from_the_environment(self):
        self._list()
        (policy, password), _ = self.list_mock.call_args
        self.assertEqual(PASSWORD, password)
        self.assertEqual("vicmap", policy.publish_schema)
        self.assertEqual("vicmap_loader", policy.user)
        (run_root,), _ = self.collect_mock.call_args
        self.assertEqual(self.root / "runs", Path(run_root))

    def test_a_missing_inventory_report_is_only_an_annotation(self):
        shutil.rmtree(self.root / "reports")
        code, out, err = self._list()
        self.assertEqual(0, code, err)
        self.assertIn("OK0VUZ (sequence_run_match)", out)
        self.assertNotIn("downloadable", out)

    def test_an_unprintable_inventory_status_or_column_name_is_never_echoed(self):
        report = self.root / "reports" / "20261105T120000000000Z" / "inventory.json"
        report.write_text(
            json.dumps({"orders": [{"order_id": "OK0VUZ", "status": "\x1b[31mevil"}]}),
            encoding="utf-8",
        )
        odd = _facts(
            "t_odd",
            oid=41003,
            rows=1,
            geometry=(
                adoption.GeometryColumn(column="g\x1b]0;x", geometry_type="POINT", srid=7899),
            ),
        )
        self.listed = (_unowned(T_ONE), _unowned(odd))
        code, out, err = self._list()
        self.assertEqual(0, code, err)
        self.assertNotIn("\x1b", out)
        self.assertIn("unrecognised", out)


class AdoptTablesPromptTest(_CliHarness):
    def _interactive(self, answers):
        return self.run_cli(stdin=_Tty(answers), stdout=_Tty())

    def _adopt_calls(self):
        return [call.kwargs for call in self.adopt_mock.call_args_list]

    def _success_lines(self, out):
        # A StringIO terminal does not echo the typed newline, so an event
        # follows the prompt text on the same line.
        return [
            json.loads(line[line.index('{"event"'):])
            for line in out.splitlines()
            if '{"event"' in line
        ]

    def test_accept_adopts_the_suggestion_and_prints_one_success_event(self):
        self.listed = (_unowned(T_ONE),)
        code, out, err = self._interactive("accept\n")
        self.assertEqual(0, code, err)
        self.assertEqual("", err)
        [call] = self._adopt_calls()
        self.assertEqual("OK0VUZ", call["order_id"])
        self.assertEqual("OK0VUZ", call["suggested_order_id"])
        self.assertIs(T_ONE, call["shown"])
        self.assertEqual(
            [
                {
                    "event": "table_adopted",
                    "order_id": "OK0VUZ",
                    "row_count": 4222035,
                    "table_oid": 41001,
                    "target_table": "t_one",
                }
            ],
            self._success_lines(out),
        )
        self.assertIn("1 adopted, 0 rejected, 0 unanswered, 0 failed", out)
        self.assert_no_secret_or_path(out, err)

    def test_reject_adopts_nothing(self):
        self.listed = (_unowned(T_ONE),)
        code, out, err = self._interactive("reject\n")
        self.assertEqual(0, code, err)
        self.adopt_mock.assert_not_called()
        self.assertEqual([], self._success_lines(out))
        self.assertIn("0 adopted, 1 rejected, 0 unanswered, 0 failed", out)

    def test_an_override_is_adopted_only_after_a_second_accept(self):
        self.listed = (_unowned(T_ONE),)
        code, out, err = self._interactive("ZZ9ZZ9\naccept\n")
        self.assertEqual(0, code, err)
        [call] = self._adopt_calls()
        self.assertEqual("ZZ9ZZ9", call["order_id"])
        self.assertEqual("OK0VUZ", call["suggested_order_id"])
        self.assertIn("Adopt t_one for order ZZ9ZZ9?", out)
        self.assertIn("ZZ9ZZ9", self._success_lines(out)[0]["order_id"])

    def test_an_override_without_a_suggestion_records_no_suggestion(self):
        self.listed = (_unowned(T_TWO),)
        code, out, err = self._interactive("AAA111\naccept\n")
        self.assertEqual(0, code, err)
        [call] = self._adopt_calls()
        self.assertEqual("AAA111", call["order_id"])
        self.assertIsNone(call["suggested_order_id"])

    def test_an_override_then_anything_but_accept_cancels_and_reprompts(self):
        self.listed = (_unowned(T_ONE),)
        code, out, err = self._interactive("ZZ9ZZ9\nno\nreject\n")
        self.assertEqual(0, code, err)
        self.adopt_mock.assert_not_called()
        self.assertEqual(2, out.count("Adopt t_one? "))
        self.assertIn("0 adopted, 1 rejected", out)

    def test_an_override_then_end_of_input_adopts_nothing(self):
        self.listed = (_unowned(T_ONE),)
        code, out, err = self._interactive("ZZ9ZZ9\n")
        self.assertEqual(0, code, err)
        self.adopt_mock.assert_not_called()
        self.assertIn("0 adopted, 0 rejected, 1 unanswered", out)

    def test_each_unrecognised_answer_reprompts_and_three_reject(self):
        for bad in (
            "", "ACCEPT", "REJECT", "Accept", "yes", "ok0vuz", "ZZ9ZZ", "ZZ9ZZ9Z", " accep", "y",
        ):
            with self.subTest(bad=bad):
                self.adopt_mock.reset_mock()
                self.listed = (_unowned(T_ONE),)
                code, out, err = self._interactive(f"{bad}\n{bad}\n{bad}\naccept\n")
                self.assertEqual(0, code, err)
                self.adopt_mock.assert_not_called()
                self.assertEqual(3, out.count("Adopt t_one? "))
                self.assertIn("0 adopted, 1 rejected, 0 unanswered", out)

    def test_two_unrecognised_answers_then_accept_still_adopts(self):
        self.listed = (_unowned(T_ONE),)
        code, out, err = self._interactive("\nyes\naccept\n")
        self.assertEqual(0, code, err)
        self.assertEqual(1, self.adopt_mock.call_count)

    def test_surrounding_whitespace_is_ignored(self):
        self.listed = (_unowned(T_ONE),)
        code, out, err = self._interactive("  accept \t\n")
        self.assertEqual(0, code, err)
        self.assertEqual(1, self.adopt_mock.call_count)

    def test_accept_without_a_suggestion_is_unrecognised(self):
        self.listed = (_unowned(T_TWO),)
        code, out, err = self._interactive("accept\naccept\naccept\n")
        self.assertEqual(0, code, err)
        self.adopt_mock.assert_not_called()
        self.assertIn("0 adopted, 1 rejected", out)

    def test_end_of_input_before_any_answer_adopts_nothing(self):
        code, out, err = self._interactive("")
        self.assertEqual(0, code, err)
        self.adopt_mock.assert_not_called()
        self.assertIn("0 adopted, 0 rejected, 2 unanswered, 0 failed", out)

    def test_end_of_input_stops_the_review_after_earlier_answers(self):
        code, out, err = self._interactive("accept\n")
        self.assertEqual(0, code, err)
        self.assertEqual(1, self.adopt_mock.call_count)
        self.assertIn("1 adopted, 0 rejected, 1 unanswered, 0 failed", out)

    def test_changed_since_shown_is_one_failure_line_and_exit_1(self):
        self.listed = (_unowned(T_ONE),)
        self.adopt_results = [
            audit.AdoptionResult(audit.AdoptionOutcome.CHANGED_SINCE_SHOWN, "t_one", None)
        ]
        code, out, err = self._interactive("accept\n")
        self.assertEqual(1, code)
        self.assertEqual(
            [
                {
                    "event": "failure",
                    "hint": "rerun_adopt_tables_to_review_the_current_state",
                    "reason": "adopt_target_changed",
                    "stage": "db_audit",
                    "target_table": "t_one",
                }
            ],
            [json.loads(line) for line in err.splitlines()],
        )
        self.assertEqual([], self._success_lines(out))
        self.assertIn("0 adopted, 0 rejected, 0 unanswered, 1 failed", out)

    def test_already_owned_names_the_owner(self):
        self.listed = (_unowned(T_ONE),)
        self.adopt_results = [
            audit.AdoptionResult(audit.AdoptionOutcome.ALREADY_OWNED, "t_one", "QQ1QQ1")
        ]
        code, out, err = self._interactive("accept\n")
        self.assertEqual(1, code)
        [line] = [json.loads(line) for line in err.splitlines()]
        self.assertEqual("adopt_target_changed", line["reason"])
        self.assertEqual("t_one", line["target_table"])
        self.assertEqual("QQ1QQ1", line["owner_order_id"])

    def test_a_changed_table_does_not_stop_the_next_one(self):
        self.adopt_results = [
            audit.AdoptionResult(audit.AdoptionOutcome.CHANGED_SINCE_SHOWN, "t_one", None)
        ]
        code, out, err = self._interactive("accept\nAAA111\naccept\n")
        self.assertEqual(1, code)
        self.assertEqual(2, self.adopt_mock.call_count)
        self.assertIn("1 adopted, 0 rejected, 0 unanswered, 1 failed", out)

    def test_an_audit_failure_while_adopting_names_the_table_and_stops(self):
        self.adopt_mock.side_effect = audit.RecordFailed()
        code, out, err = self._interactive("accept\nreject\n")
        self.assertEqual(1, code)
        [line] = [json.loads(line) for line in err.splitlines()]
        self.assertEqual("db_audit_record_failed", line["reason"])
        self.assertEqual("t_one", line["target_table"])
        self.assertNotIn("Adopt t_two? ", out)
        self.assert_no_secret_or_path(out, err)

    def test_two_tables_are_offered_in_sorted_order_each_with_its_own_answer(self):
        self.listed = (_unowned(T_TWO), _unowned(T_ONE))
        code, out, err = self._interactive("reject\nBBB222\naccept\n")
        self.assertEqual(0, code, err)
        self.assertLess(out.index("Adopt t_one? "), out.index("Adopt t_two? "))
        [call] = self._adopt_calls()
        self.assertEqual("t_two", call["shown"].target_table)
        self.assertEqual("BBB222", call["order_id"])
        self.assertIn("1 adopted, 1 rejected, 0 unanswered, 0 failed", out)

    def test_no_unowned_tables_prompts_for_nothing(self):
        self.listed = ()
        stdin = _Tty("accept\n")
        code, out, err = self.run_cli(stdin=stdin, stdout=_Tty())
        self.assertEqual(0, code, err)
        self.assertEqual(0, stdin.tell())
        self.adopt_mock.assert_not_called()

    def test_keyboard_interrupt_is_reraised(self):
        self.listed = (_unowned(T_ONE),)
        stdin = _Tty()
        stdin.readline = mock.Mock(side_effect=KeyboardInterrupt)
        with self.assertRaises(KeyboardInterrupt):
            self.run_cli(stdin=stdin, stdout=_Tty())
        self.adopt_mock.assert_not_called()


class AdoptTablesFlagSurfaceTest(unittest.TestCase):
    """PROHIB-21: no bulk or auto-accept flag can exist."""

    def test_only_config_and_list_flags_exist(self):
        tree = ast.parse((REPO_ROOT / "adopt_tables.py").read_text(encoding="utf-8"))
        flags = sorted(
            arg.value
            for node in ast.walk(tree)
            if isinstance(node, ast.Call)
            for arg in node.args
            if isinstance(arg, ast.Constant)
            and isinstance(arg.value, str)
            and arg.value.startswith("-")
        )
        self.assertEqual(["--config", "--list"], flags)

    def test_the_cli_names_no_database_driver(self):
        text = (REPO_ROOT / "adopt_tables.py").read_text(encoding="utf-8")
        for token in ("psycopg", "sqlalchemy", "asyncpg", "pg8000"):
            self.assertNotIn(token, text)


if __name__ == "__main__":
    unittest.main()
