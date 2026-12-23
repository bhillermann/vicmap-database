"""Text pins for the provisioning SQL and the packaged command (plan 14-02).

No database and no Nix: these read ``db/bootstrap_vicmap_database.sql``,
``db/provision_vicmap_loader.sql``, ``db/verify_vicmap_provisioning.sql`` and
``nix/provision.nix`` as text, comment-stripped the way
``tests/test_audit_provision.py`` does. The behavior itself (a fresh PostGIS
cluster provisioned twice, every guard failing closed, a server log free of
passwords) is proven by the ``provision-sql`` flake check.
"""

from __future__ import annotations

import re
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
BOOTSTRAP_PATH = REPO_ROOT / "db" / "bootstrap_vicmap_database.sql"
LOADER_PATH = REPO_ROOT / "db" / "provision_vicmap_loader.sql"
VERIFY_PATH = REPO_ROOT / "db" / "verify_vicmap_provisioning.sql"
COMMAND_PATH = REPO_ROOT / "nix" / "provision.nix"

# The statements that change the catalog; each must come after every guard.
_FIRST_CHANGE = re.compile(
    r"^\s*(CREATE ROLE|ALTER ROLE|CREATE EXTENSION|CREATE SCHEMA|GRANT)\b",
    re.MULTILINE,
)
_DOLLAR_BODY = re.compile(r"\$([A-Za-z_]*)\$(.*?)\$\1\$", re.DOTALL)


def _read(path: Path) -> str:
    """The file's text, or empty when it does not exist yet."""

    return path.read_text(encoding="utf-8") if path.exists() else ""


def _strip_comments(text: str) -> str:
    """Drop every line whose first non-blank characters are ``--``."""

    return "\n".join(
        line for line in text.splitlines() if not line.lstrip().startswith("--")
    )


def _outside_dollar_bodies(code: str) -> str:
    return _DOLLAR_BODY.sub("", code)


def _first(pattern: re.Pattern, code: str) -> int:
    match = pattern.search(code)
    return match.start() if match else -1


class BootstrapSqlTest(unittest.TestCase):
    def setUp(self):
        self.code = _strip_comments(_read(BOOTSTRAP_PATH))

    def test_database_is_created_through_a_guarded_gexec(self):
        self.assertIn("\\gexec", self.code)
        self.assertIn("format('CREATE DATABASE %I'", self.code)
        self.assertIn("WHERE NOT EXISTS (SELECT FROM pg_database", self.code)

    def test_no_transaction_statement_and_no_quit(self):
        self.assertIsNone(
            re.search(
                r"^\s*(BEGIN|COMMIT|START\s+TRANSACTION)\s*;",
                self.code,
                re.MULTILINE | re.IGNORECASE,
            ),
            "CREATE DATABASE cannot run in a transaction block",
        )
        self.assertNotIn("\\quit", self.code)

    def test_every_precondition_is_named(self):
        for fragment in (
            "precondition failed: role % needs SUPERUSER or CREATEDB",
            "precondition failed: the postgis extension is not installed",
            "precondition failed: the database name must match",
            "precondition failed: the system_stats extension is not installed",
        ):
            with self.subTest(fragment=fragment):
                self.assertIn(fragment, self.code)

    def test_database_name_shape_is_the_closed_pattern(self):
        self.assertIn("^[a-z_][a-z0-9_]{0,62}$", self.code)

    def test_every_guard_precedes_the_create(self):
        create = self.code.index("\\gexec")
        guards = [m.start() for m in re.finditer(r"precondition failed:", self.code)]
        self.assertGreaterEqual(len(guards), 4)
        for position in guards:
            self.assertLess(position, create)


class LoaderSqlTest(unittest.TestCase):
    def setUp(self):
        self.text = _read(LOADER_PATH)
        self.code = _strip_comments(self.text)

    def test_no_password_literal_remains(self):
        self.assertNotIn("REPLACE_WITH", self.text)
        self.assertIsNone(
            re.search(r"PASSWORD\s+'", self.code, re.IGNORECASE),
            "a role password must never be a quoted literal",
        )

    def test_both_passwords_are_psql_variables_in_alter_and_create(self):
        for role, variable in (("vicmap_loader", "loader_pw"), ("vicmap_reader", "reader_pw")):
            with self.subTest(role=role):
                self.assertRegex(
                    self.code, rf"ALTER ROLE {role} PASSWORD :'{variable}';"
                )
                self.assertRegex(
                    self.code, rf"CREATE ROLE {role} LOGIN PASSWORD :'{variable}';"
                )

    def test_log_settings_precede_the_first_getenv(self):
        first_getenv = self.code.index("\\getenv")
        for setting in (
            "SET log_statement = 'none';",
            "SET log_min_duration_statement = -1;",
            "SET log_min_error_statement = 'panic';",
        ):
            with self.subTest(setting=setting):
                self.assertIn(setting, self.code)
                self.assertLess(self.code.index(setting), first_getenv)

    def test_password_guards_precede_every_change(self):
        first_change = _first(_FIRST_CHANGE, self.code)
        self.assertGreater(first_change, 0)
        for fragment in (
            "precondition failed: run this script as a superuser",
            "precondition failed: VICMAP_DB_PASSWORD and VICMAP_READER_PASSWORD must both be set",
            "precondition failed: a password value is empty",
        ):
            with self.subTest(fragment=fragment):
                self.assertIn(fragment, self.code)
                self.assertLess(self.code.index(fragment), first_change)

    def test_every_drift_guard_precedes_the_first_change(self):
        first_change = _first(_FIRST_CHANGE, self.code)
        drift = [m.start() for m in re.finditer(r"'drift:", self.code)]
        self.assertGreaterEqual(len(drift), 6)
        for position in drift:
            self.assertLess(position, first_change)

    def test_drift_messages_name_each_guarded_condition(self):
        for fragment in (
            "drift: role % has an attribute",
            "drift: role % cannot log in",
            "drift: schema % is not owned by vicmap_loader",
            "drift: schema vicmap_audit is owned by",
            "drift: vicmap_reader can create in schema vicmap",
            "drift: vicmap_reader can create in the database",
            "drift: vicmap_loader can create in schema public",
            "drift: vicmap_loader can change or remove rows of",
            "drift: vicmap_loader is a member of monitor_system_stats",
        ):
            with self.subTest(fragment=fragment):
                self.assertIn(fragment, self.code)

    def test_no_psql_variable_inside_a_dollar_quoted_body(self):
        bodies = _DOLLAR_BODY.findall(self.code)
        self.assertGreaterEqual(len(bodies), 8)
        for _tag, body in bodies:
            self.assertNotIn(":'", body)
            self.assertNotIn(':"', body)

    def test_system_stats_changes_only_inside_the_opt_in_branch(self):
        stack: list[list] = []
        seen = 0
        for line in self.code.splitlines():
            stripped = line.strip()
            if stripped.startswith("\\if "):
                stack.append([stripped, False])
            elif stripped == "\\else":
                stack[-1][1] = True
            elif stripped == "\\endif":
                stack.pop()
            elif re.match(
                r"(GRANT\s+monitor_system_stats|CREATE EXTENSION IF NOT EXISTS system_stats)",
                stripped,
            ):
                seen += 1
                opted_in = [
                    entry
                    for entry in stack
                    if entry[0] == "\\if :enable_system_stats" and not entry[1]
                ]
                self.assertTrue(opted_in, f"outside the opt-in branch: {stripped}")
        self.assertEqual(2, seen, "one extension statement and one grant")

    def test_opt_in_grant_follows_the_extension(self):
        extension = self.code.find("CREATE EXTENSION IF NOT EXISTS system_stats")
        grant = self.code.find("GRANT monitor_system_stats TO vicmap_loader")
        self.assertNotEqual(-1, extension, "the opt-in extension statement is missing")
        self.assertNotEqual(-1, grant, "the opt-in grant is missing")
        self.assertLess(extension, grant)

    def test_publication_ddl_still_matches_the_fixture_regex(self):
        # tests/test_publish.py extracts the publication DDL with this regex.
        pattern = re.compile(
            r"CREATE TABLE IF NOT EXISTS vicmap_audit\.publication \(.*?\);", re.DOTALL
        )
        self.assertIsNotNone(pattern.search(self.text))


class VerifySqlTest(unittest.TestCase):
    def setUp(self):
        self.text = _read(VERIFY_PATH)
        self.code = _strip_comments(self.text)

    def test_file_exists(self):
        self.assertTrue(VERIFY_PATH.exists())

    def test_every_check_raises_verify_failed(self):
        self.assertGreaterEqual(self.code.count("verify failed:"), 5)

    def test_no_statement_writes(self):
        outside = _outside_dollar_bodies(self.code)
        self.assertIsNone(
            re.search(
                r"^\s*(CREATE|ALTER|GRANT|REVOKE|DROP|INSERT|UPDATE|DELETE|TRUNCATE)\b",
                outside,
                re.MULTILINE | re.IGNORECASE,
            ),
            "the verify file is read-only",
        )
        for _tag, body in _DOLLAR_BODY.findall(self.code):
            self.assertIsNone(
                re.search(
                    r"^\s*(CREATE|ALTER|GRANT|REVOKE|DROP|INSERT|UPDATE|DELETE|TRUNCATE)\b",
                    body,
                    re.MULTILINE,
                )
            )

    def test_password_names_never_appear(self):
        self.assertNotIn("getenv", self.code)
        self.assertNotIn("PASSWORD", self.code)


class CommandTest(unittest.TestCase):
    def setUp(self):
        self.text = _read(COMMAND_PATH)
        self.psql_lines = [
            line.strip()
            for line in self.text.splitlines()
            if line.strip().startswith("psql ")
        ]

    def test_four_psql_calls_each_with_x_and_on_error_stop(self):
        self.assertEqual(4, len(self.psql_lines), self.psql_lines)
        for line in self.psql_lines:
            with self.subTest(line=line):
                self.assertIn(" -X ", line)
                self.assertIn("ON_ERROR_STOP=1", line)

    def test_files_run_in_order(self):
        names = [
            "bootstrap_vicmap_database.sql",
            "provision_vicmap_loader.sql",
            "provision_vicmap_audit_v2.sql",
            "verify_vicmap_provisioning.sql",
        ]
        positions = []
        for name in names:
            matches = [i for i, line in enumerate(self.psql_lines) if name in line]
            self.assertEqual(1, len(matches), name)
            positions.append(matches[0])
        self.assertEqual(sorted(positions), positions)

    def test_transaction_flags(self):
        by_file = {
            name: next(line for line in self.psql_lines if name in line)
            for name in (
                "bootstrap_vicmap_database.sql",
                "provision_vicmap_loader.sql",
                "provision_vicmap_audit_v2.sql",
            )
        }
        self.assertNotIn("--single-transaction", by_file["bootstrap_vicmap_database.sql"])
        self.assertIn("--single-transaction", by_file["provision_vicmap_loader.sql"])
        self.assertIn("--single-transaction", by_file["provision_vicmap_audit_v2.sql"])

    def test_no_password_travels_as_a_psql_variable(self):
        for line in self.psql_lines:
            with self.subTest(line=line):
                self.assertIsNone(
                    re.search(r"-v\s+\S*(loader_pw|reader_pw|PASSWORD)", line, re.IGNORECASE)
                )

    def test_graph_secrets_are_unset(self):
        self.assertIn("unset O365_AUTH_ID O365_AUTH_SECRET TENANT_ID", self.text)

    def test_dbname_is_validated_in_shell_before_any_psql(self):
        shape = "^[a-z_][a-z0-9_]{0,62}$"
        self.assertIn(shape, self.text)
        self.assertLess(self.text.index(shape), self.text.index(self.psql_lines[0]))

    def test_never_traces_or_echoes_a_password(self):
        self.assertNotIn("set -x", self.text)
        self.assertIsNone(
            re.search(r"echo[^\n]*\$\{?VICMAP_(DB|READER)_PASSWORD", self.text)
        )


if __name__ == "__main__":
    unittest.main()
