"""Tests for ``publish_order.py`` -- the fourth one-CLI-per-phase entry point.

Mirrors ``test_publish.py``'s offline-only shape: every test here patches the
library seams ``publish_order.main`` composes (``read_mailbox``'s config
loaders, the run-directory/manifest reads, and ``publish``'s
gate+promote/reader-verify/summary functions) so no test in this file ever
touches a real filesystem run directory or a real database connection.
EVID-02's contract is what is under test: every failure boundary returns a
non-zero exit, names its stage/reason via one rendered ``SafeFailure`` line,
and leaks no secret, path, or driver text; the success path returns 0 and
renders exactly one ``publication_summary`` success event.
"""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import select
import signal
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import publish_order
import read_mailbox
from vicmap_acquire import publish, staging
from vicmap_acquire.manifest import ManifestUnreadable
from vicmap_acquire.runlock import RunLockHeld, acquire_run_lock


_ORDER_ID = "ORD123"
_LOADER_PASSWORD = "sentinel-loader-secret"
_READER_PASSWORD = "sentinel-reader-secret"
_RUN_DIRECTORY = Path("/fake/runs") / _ORDER_ID / "20260918t041500z"


def _discovery_config(**overrides) -> read_mailbox.DiscoveryRunConfig:
    kwargs = dict(
        artifacts_dir=Path("/fake/artifacts"),
        run_root=Path("/fake/runs"),
        fingerprint_hex_chars=16,
        allowed_order_ids=(_ORDER_ID,),
        max_total_bytes=10**12,
        max_member_bytes=10**11,
        max_member_count=1000,
        max_compression_ratio=100,
        supported_formats=("FileGDB",),
        ogrinfo_timeout_seconds=60,
    )
    kwargs.update(overrides)
    return read_mailbox.DiscoveryRunConfig(**kwargs)


def _database_config(**overrides) -> read_mailbox.DatabaseRunConfig:
    kwargs = dict(
        run_root=Path("/fake/runs"),
        fingerprint_hex_chars=16,
        allowed_order_ids=(_ORDER_ID,),
        host="127.0.0.1",
        port=5432,
        dbname="vicmap",
        user="vicmap_loader",
        staging_schema="vicmap_staging",
        publish_schema="vicmap",
        target_srid=7899,
        index_columns=("geom",),
        gt=65536,
        connect_timeout_seconds=5,
        statement_timeout_seconds=3600,
        lock_timeout_seconds=30,
        reader_user="vicmap_reader",
    )
    kwargs.update(overrides)
    return read_mailbox.DatabaseRunConfig(**kwargs)


class _FakeManifestLayer:
    def __init__(self, target_table: str) -> None:
        self.target_table = target_table


class _FakeManifest:
    def __init__(self, target_tables=("vmadd_address",)) -> None:
        # D-123: the promotion claims targets for the manifest's own order.
        self.order_id = _ORDER_ID
        self.layers = tuple(_FakeManifestLayer(table) for table in target_tables)


_FIXED_PUBLISHED_AT = datetime(2026, 9, 24, 7, 9, 27, 495000, tzinfo=timezone.utc)


def _promotion_result(**overrides) -> publish.PromotionResult:
    kwargs = dict(
        server_version="PostgreSQL 18.6 (fake build)",
        published_tables=("vmadd_address",),
        published_at=_FIXED_PUBLISHED_AT,
        promotion=publish.PROMOTION_PERFORMED,
    )
    kwargs.update(overrides)
    return publish.PromotionResult(**kwargs)


def _reader_verification(**overrides) -> publish.ReaderVerification:
    kwargs = dict(
        tables_discovered=("vmadd_address",),
        spatial_query_row_count=2,
        write_denied=True,
    )
    kwargs.update(overrides)
    return publish.ReaderVerification(**kwargs)


def _validation_records(**overrides):
    kwargs = dict(
        target_table="vmadd_address",
        verdict="pass",
        spatial=True,
        row_count=4222035,
        srid=7899,
        geometry_type="POINT",
        repaired_count=0,
    )
    kwargs.update(overrides)
    return (publish.LayerValidationRecord(**kwargs),)


def _fixed_summary() -> dict:
    return {
        "order_id": _ORDER_ID,
        "message_fingerprint": "a" * 16,
        "artifact_sha256": "b" * 64,
        "manifest_sha256": "c" * 64,
        "layer_count": 1,
        "published_tables": ["vmadd_address"],
        "server_version": "PostgreSQL 18.6 (fake build)",
        "staging_validation": [
            {
                "target_table": "vmadd_address",
                "spatial": True,
                "row_count": 4222035,
                "srid": 7899,
                "geometry_type": "POINT",
                "repaired_count": 0,
            }
        ],
        "reader": {
            "tables_discovered": ["vmadd_address"],
            "tables_discovered_count": 1,
            "spatial_query_row_count": 2,
            "write_denied": True,
        },
    }


@contextlib.contextmanager
def _patched_pipeline(**overrides):
    """Patch every seam ``publish_order.main`` composes with a working
    default, so a single ``overrides`` entry (a callable side_effect, or a
    replacement return value) is enough to isolate exactly one failure
    boundary at a time -- never a real filesystem or database touch."""

    defaults = dict(
        load_discovery_config=lambda path: _discovery_config(),
        load_database_config=lambda path: _database_config(),
        most_recent_run_directory=lambda run_root, order_id: _RUN_DIRECTORY,
        read_manifest=lambda run_directory: _FakeManifest(),
        manifest_digest=lambda run_directory: "c" * 64,
        promote_or_resume=lambda *a, **k: _promotion_result(),
        verify_reader_access=lambda *a, **k: _reader_verification(),
        read_layer_validations=lambda *a, **k: _validation_records(),
        assemble_summary=lambda **k: _fixed_summary(),
        write_summary=lambda run_directory, summary: Path(run_directory) / "summary.json",
        summary_to_publication_event=lambda summary: publish.SuccessEvent.publication_summary(
            order_id=summary["order_id"],
            message_fingerprint=summary["message_fingerprint"],
            artifact_sha256=summary["artifact_sha256"],
            manifest_sha256=summary["manifest_sha256"],
            layer_count=summary["layer_count"],
            published_tables=tuple(summary["published_tables"]),
            reader_tables_discovered=summary["reader"]["tables_discovered_count"],
            reader_spatial_query_row_count=summary["reader"]["spatial_query_row_count"],
            reader_write_denied=summary["reader"]["write_denied"],
        ),
    )
    defaults.update(overrides)

    with contextlib.ExitStack() as stack:
        stack.enter_context(
            patch.object(read_mailbox, "load_discovery_config", defaults["load_discovery_config"])
        )
        stack.enter_context(
            patch.object(read_mailbox, "load_database_config", defaults["load_database_config"])
        )
        stack.enter_context(
            patch.object(
                publish_order,
                "_most_recent_run_directory",
                defaults["most_recent_run_directory"],
            )
        )
        stack.enter_context(
            patch.object(publish_order, "read_manifest", defaults["read_manifest"])
        )
        stack.enter_context(
            patch.object(publish_order, "manifest_digest", defaults["manifest_digest"])
        )
        stack.enter_context(
            patch.object(publish, "promote_or_resume", defaults["promote_or_resume"])
        )
        stack.enter_context(
            patch.object(publish, "verify_reader_access", defaults["verify_reader_access"])
        )
        stack.enter_context(
            patch.object(
                publish, "read_layer_validations", defaults["read_layer_validations"]
            )
        )
        stack.enter_context(
            patch.object(publish, "assemble_summary", defaults["assemble_summary"])
        )
        stack.enter_context(
            patch.object(publish, "write_summary", defaults["write_summary"])
        )
        stack.enter_context(
            patch.object(
                publish,
                "summary_to_publication_event",
                defaults["summary_to_publication_event"],
            )
        )
        yield


def _run_main_capturing_output(**env_overrides) -> tuple[int, str, str]:
    env = {
        staging.PASSWORD_ENV_VAR: _LOADER_PASSWORD,
        publish.READER_PASSWORD_ENV_VAR: _READER_PASSWORD,
    }
    env.update(env_overrides)
    # A missing key (rather than an empty string) means "truly unset" --
    # patch.dict can only set values, so pop unwanted keys after entering.
    unset = [key for key, value in env.items() if value is None]
    for key in unset:
        del env[key]
    stdout = io.StringIO()
    stderr = io.StringIO()
    # D-172: main takes the batch's file lock on run_root, which here is the
    # non-existent /fake/runs; CliLockTest proves the real lock separately.
    with patch.dict(os.environ, env, clear=False), patch.object(
        publish_order, "acquire_run_lock", lambda run_root: contextlib.nullcontext()
    ):
        for key in unset:
            os.environ.pop(key, None)
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            exit_code = publish_order.main([])
    return exit_code, stdout.getvalue(), stderr.getvalue()


def _forbidden_text_absent(test: unittest.TestCase, *texts: str) -> None:
    for text in texts:
        for forbidden in (_LOADER_PASSWORD, _READER_PASSWORD, "psycopg", "Traceback"):
            test.assertNotIn(forbidden, text)


class SuccessPathTest(unittest.TestCase):
    """No database. A fully successful run returns 0, renders exactly one
    ``publication_summary`` success event, and leaks no secret."""

    def test_successful_run_returns_zero_and_renders_the_summary_event(self):
        with _patched_pipeline():
            exit_code, stdout, stderr = _run_main_capturing_output()
        self.assertEqual(0, exit_code)
        self.assertEqual("", stderr)
        payload = json.loads(stdout.strip())
        self.assertEqual("publication_summary", payload["event"])
        self.assertEqual(_ORDER_ID, payload["order_id"])
        _forbidden_text_absent(self, stdout, stderr)


class ResumeBranchTest(unittest.TestCase):
    """No database. A resumed promotion result (D-83) renders the new D-84
    ``publication_resumed`` event on the JSON Lines stream before the
    ``publication_summary`` mirror, and otherwise completes the same full
    pipeline as a fresh promotion; a performed result renders only the
    summary event, exactly as before."""

    def test_resumed_promotion_exits_zero_with_two_events_in_order(self):
        with _patched_pipeline(
            promote_or_resume=lambda *a, **k: _promotion_result(
                promotion=publish.PROMOTION_RESUMED
            )
        ):
            exit_code, stdout, stderr = _run_main_capturing_output()
        self.assertEqual(0, exit_code)
        self.assertEqual("", stderr)
        events = [json.loads(line) for line in stdout.splitlines() if line]
        self.assertEqual(
            ["publication_resumed", "publication_summary"],
            [e.get("event") for e in events],
        )
        self.assertEqual(["vmadd_address"], events[0]["published_tables"])
        _forbidden_text_absent(self, stdout, stderr)

    def test_performed_promotion_exits_zero_with_only_the_summary_event(self):
        with _patched_pipeline(
            promote_or_resume=lambda *a, **k: _promotion_result(
                promotion=publish.PROMOTION_PERFORMED
            )
        ):
            exit_code, stdout, stderr = _run_main_capturing_output()
        self.assertEqual(0, exit_code)
        self.assertEqual("", stderr)
        events = [json.loads(line) for line in stdout.splitlines() if line]
        self.assertEqual(["publication_summary"], [e.get("event") for e in events])
        _forbidden_text_absent(self, stdout, stderr)


class PromoteOrResumeSeamTest(unittest.TestCase):
    """No database. ``main``'s one publication seam (D-83) passes the
    manifest, policy, the loader password, the run directory name as
    ``run_timestamp``, and the manifest digest to ``promote_or_resume``."""

    def test_main_passes_loader_password_run_timestamp_and_digest(self):
        captured: dict[str, object] = {}

        def _capture(manifest, policy, password, run_timestamp, manifest_digest):
            captured["manifest"] = manifest
            captured["policy"] = policy
            captured["password"] = password
            captured["run_timestamp"] = run_timestamp
            captured["manifest_digest"] = manifest_digest
            return _promotion_result()

        with _patched_pipeline(
            promote_or_resume=_capture,
            manifest_digest=lambda run_directory: "c" * 64,
        ):
            exit_code, _stdout, _stderr = _run_main_capturing_output()

        self.assertEqual(0, exit_code)
        self.assertEqual(_LOADER_PASSWORD, captured["password"])
        self.assertEqual(_RUN_DIRECTORY.name, captured["run_timestamp"])
        self.assertEqual("c" * 64, captured["manifest_digest"])
        self.assertIsInstance(captured["policy"], publish.PublishPolicy)


class ConfigInvalidTest(unittest.TestCase):
    """No database. A missing loader password fails closed as
    ``config_invalid`` before any connection is attempted."""

    def test_missing_loader_password_is_config_invalid(self):
        with _patched_pipeline():
            exit_code, stdout, stderr = _run_main_capturing_output(
                **{staging.PASSWORD_ENV_VAR: None}
            )
        self.assertEqual(1, exit_code)
        failure = json.loads(stderr.strip())
        self.assertEqual("configuration", failure["stage"])
        self.assertEqual("config_invalid", failure["reason"])
        _forbidden_text_absent(self, stdout, stderr)

    def test_more_than_one_allowed_order_id_is_config_invalid(self):
        with _patched_pipeline(
            load_database_config=lambda path: _database_config(
                allowed_order_ids=(_ORDER_ID, "ORD456")
            )
        ):
            exit_code, stdout, stderr = _run_main_capturing_output()
        self.assertEqual(1, exit_code)
        failure = json.loads(stderr.strip())
        self.assertEqual("config_invalid", failure["reason"])


class ManifestFailureTest(unittest.TestCase):
    """No database. A manifest read failure maps to the manifest stage."""

    def test_manifest_unreadable_maps_to_manifest_stage(self):
        def _raise(run_directory):
            raise ManifestUnreadable()

        with _patched_pipeline(read_manifest=_raise):
            exit_code, stdout, stderr = _run_main_capturing_output()
        self.assertEqual(1, exit_code)
        failure = json.loads(stderr.strip())
        self.assertEqual("manifest", failure["stage"])
        self.assertEqual("manifest_unreadable", failure["reason"])
        _forbidden_text_absent(self, stdout, stderr)

    def test_no_run_directory_maps_to_manifest_stage(self):
        def _raise(run_root, order_id):
            raise ManifestUnreadable()

        with _patched_pipeline(most_recent_run_directory=_raise):
            exit_code, stdout, stderr = _run_main_capturing_output()
        self.assertEqual(1, exit_code)
        failure = json.loads(stderr.strip())
        self.assertEqual("manifest_unreadable", failure["reason"])


class PublicationGateFailureTest(unittest.TestCase):
    """No database. The D-68 gate's own failures surface via DB_AUDIT."""

    def test_publication_validation_missing_maps_to_db_audit_stage(self):
        def _raise(*a, **k):
            raise publish.PublicationValidationMissing()

        with _patched_pipeline(promote_or_resume=_raise):
            exit_code, stdout, stderr = _run_main_capturing_output()
        self.assertEqual(1, exit_code)
        failure = json.loads(stderr.strip())
        self.assertEqual("db_audit", failure["stage"])
        self.assertEqual("pub_validation_missing", failure["reason"])
        _forbidden_text_absent(self, stdout, stderr)

    def test_audit_privilege_denied_maps_to_db_audit_stage(self):
        def _raise(*a, **k):
            raise staging.AuditPrivilegeDenied()

        with _patched_pipeline(promote_or_resume=_raise):
            exit_code, stdout, stderr = _run_main_capturing_output()
        self.assertEqual(1, exit_code)
        failure = json.loads(stderr.strip())
        self.assertEqual("db_audit", failure["stage"])
        self.assertEqual("db_audit_privilege_denied", failure["reason"])

    def test_read_layer_validations_audit_privilege_denied_maps_to_db_audit_stage(self):
        def _raise(*a, **k):
            raise staging.AuditPrivilegeDenied()

        with _patched_pipeline(read_layer_validations=_raise):
            exit_code, stdout, stderr = _run_main_capturing_output()
        self.assertEqual(1, exit_code)
        failure = json.loads(stderr.strip())
        self.assertEqual("db_audit_privilege_denied", failure["reason"])


class AuditReadBoundaryTest(unittest.TestCase):
    """No database. A failed ``vicmap_audit`` read, before or after
    promotion has committed, reports ``db_audit_read_failed`` end to end
    through the real ``publish`` functions and this CLI -- never
    ``pub_promotion_failed`` (D-90/D-92)."""

    def test_pre_commit_connect_failure_reports_db_audit_read_failed(self):
        # promote_or_resume is the real function: its own first action is
        # the D-68 gate, which now runs on _connect_for_audit_read. A
        # connect failure here happens before any DDL and before commit.
        with _patched_pipeline(promote_or_resume=publish.promote_or_resume):
            with patch.object(
                publish.psycopg,
                "connect",
                side_effect=publish.psycopg.OperationalError(
                    f"boom {_LOADER_PASSWORD}"
                ),
            ):
                exit_code, stdout, stderr = _run_main_capturing_output()
        self.assertEqual(1, exit_code)
        failure = json.loads(stderr.strip())
        self.assertEqual("db_audit", failure["stage"])
        self.assertEqual("db_audit_read_failed", failure["reason"])
        self.assertNotIn("boom", stderr)
        _forbidden_text_absent(self, stdout, stderr)

    def test_post_commit_connect_failure_reports_db_audit_read_failed(self):
        # promote_or_resume stays the default stand-in (promotion has
        # already "committed"); only read_layer_validations is real, so its
        # own connect failure is the one under test here -- it must never
        # surface as pub_promotion_failed even though it runs after the
        # promotion this CLI believes already succeeded.
        with _patched_pipeline(
            read_layer_validations=publish.read_layer_validations,
        ):
            with patch.object(
                publish.psycopg,
                "connect",
                side_effect=publish.psycopg.OperationalError(
                    f"boom {_LOADER_PASSWORD}"
                ),
            ):
                exit_code, stdout, stderr = _run_main_capturing_output()
        self.assertEqual(1, exit_code)
        failure = json.loads(stderr.strip())
        self.assertEqual("db_audit_read_failed", failure["reason"])
        self.assertNotEqual("pub_promotion_failed", failure["reason"])
        self.assertNotIn("boom", stderr)
        _forbidden_text_absent(self, stdout, stderr)


class PromotionFailureTest(unittest.TestCase):
    """No database. A mid-promotion failure surfaces via DB_PUBLISH; the
    prior published tables are untouched by construction (PUB-03), which is
    ``promote_order``'s own contract, not this CLI's -- only the exit-code
    mapping is under test here."""

    def test_promotion_failed_maps_to_db_publish_stage(self):
        def _raise(*a, **k):
            raise publish.PromotionFailed()

        with _patched_pipeline(promote_or_resume=_raise):
            exit_code, stdout, stderr = _run_main_capturing_output()
        self.assertEqual(1, exit_code)
        failure = json.loads(stderr.strip())
        self.assertEqual("db_publish", failure["stage"])
        self.assertEqual("pub_promotion_failed", failure["reason"])
        _forbidden_text_absent(self, stdout, stderr)


class OwnershipRefusalRenderingTest(unittest.TestCase):
    """No database. D-124/D-125: an ownership refusal renders as one stderr
    line naming the target table and both orders -- ``order_id`` is this
    run's order, ``owner_order_id`` the owner -- and exits 1. Every other
    publish failure still renders exactly the base key set."""

    def _render(self, error):
        def _raise(*a, **k):
            raise error

        with _patched_pipeline(promote_or_resume=_raise):
            exit_code, stdout, stderr = _run_main_capturing_output()
        self.assertEqual(1, exit_code)
        lines = [line for line in stderr.splitlines() if line]
        self.assertEqual(1, len(lines), stderr)
        self.assertEqual("", stdout)
        _forbidden_text_absent(self, stdout, stderr)
        return json.loads(lines[0])

    def test_owned_by_other_order_names_both_orders_and_the_table(self):
        failure = self._render(
            publish.TargetOwnedByOtherOrder(
                target_table="vmadd_address", owner_order_id="OTHER1"
            )
        )
        self.assertEqual(
            {
                "event": "failure",
                "hint": failure["hint"],
                "order_id": _ORDER_ID,
                "owner_order_id": "OTHER1",
                "reason": "pub_target_owned_by_other_order",
                "stage": "db_publish",
                "target_table": "vmadd_address",
            },
            failure,
        )
        self.assertTrue(failure["hint"])

    def test_unowned_target_names_the_table_and_no_owner(self):
        failure = self._render(publish.TargetUnowned(target_table="vmadd_address"))
        self.assertEqual(
            {"event", "hint", "order_id", "reason", "stage", "target_table"},
            set(failure),
        )
        self.assertEqual("pub_target_unowned", failure["reason"])
        self.assertEqual("db_publish", failure["stage"])
        self.assertEqual("vmadd_address", failure["target_table"])
        self.assertEqual(_ORDER_ID, failure["order_id"])

    def test_a_non_table_target_names_the_table_and_no_owner(self):
        failure = self._render(publish.TargetNotATable(target_table="vmadd_address"))
        self.assertEqual(
            {"event", "hint", "order_id", "reason", "stage", "target_table"},
            set(failure),
        )
        self.assertEqual("pub_target_not_a_table", failure["reason"])
        self.assertEqual("db_publish", failure["stage"])
        self.assertEqual("vmadd_address", failure["target_table"])
        self.assertEqual(
            "resolve_the_non_table_relation_holding_the_target_name", failure["hint"]
        )

    def test_other_publish_failures_render_exactly_as_before(self):
        for error in (
            publish.PromotionFailed(),
            publish.PublicationAmbiguous(),
            publish.PublicationSuperseded(),
            publish.AuditReadFailed(),
        ):
            with self.subTest(error=type(error).__name__):
                failure = self._render(error)
                self.assertEqual(
                    {"event", "hint", "order_id", "reason", "stage"}, set(failure)
                )
                self.assertEqual(error.code, failure["reason"])


class ReaderVerificationFailureTest(unittest.TestCase):
    """No database. Every reader-verification failure surfaces via
    DB_READER_VERIFY -- promotion has already committed by the time any of
    these can be raised (D-74)."""

    def test_reader_role_unavailable_maps_to_db_reader_verify_stage(self):
        def _raise(*a, **k):
            raise publish.ReaderRoleUnavailable()

        with _patched_pipeline(verify_reader_access=_raise):
            exit_code, stdout, stderr = _run_main_capturing_output()
        self.assertEqual(1, exit_code)
        failure = json.loads(stderr.strip())
        self.assertEqual("db_reader_verify", failure["stage"])
        self.assertEqual("reader_role_unavailable", failure["reason"])
        _forbidden_text_absent(self, stdout, stderr)

    def test_missing_reader_password_reaches_reader_role_unavailable(self):
        # The real verify_reader_access (not a stand-in raiser) proves the
        # "unset reader password" path this CLI deliberately leaves to
        # publish.verify_reader_access's own guard (D-74).
        with _patched_pipeline(
            verify_reader_access=publish.verify_reader_access,
        ):
            exit_code, stdout, stderr = _run_main_capturing_output(
                **{publish.READER_PASSWORD_ENV_VAR: None}
            )
        self.assertEqual(1, exit_code)
        failure = json.loads(stderr.strip())
        self.assertEqual("reader_role_unavailable", failure["reason"])
        _forbidden_text_absent(self, stdout, stderr)

    def test_reader_verification_failed_maps_to_db_reader_verify_stage(self):
        def _raise(*a, **k):
            raise publish.ReaderVerificationFailed()

        with _patched_pipeline(verify_reader_access=_raise):
            exit_code, stdout, stderr = _run_main_capturing_output()
        self.assertEqual(1, exit_code)
        failure = json.loads(stderr.strip())
        self.assertEqual("reader_verification_failed", failure["reason"])

    def test_reader_write_not_denied_maps_to_db_reader_verify_stage(self):
        # T-04-02, security-critical: this must surface as a hard failure,
        # never a downgraded warning or a silent pass.
        def _raise(*a, **k):
            raise publish.ReaderWriteNotDenied()

        with _patched_pipeline(verify_reader_access=_raise):
            exit_code, stdout, stderr = _run_main_capturing_output()
        self.assertEqual(1, exit_code)
        failure = json.loads(stderr.strip())
        self.assertEqual("db_reader_verify", failure["stage"])
        self.assertEqual("reader_write_not_denied", failure["reason"])
        _forbidden_text_absent(self, stdout, stderr)


class _NonSpatialReaderCursor:
    """The reader login's view of an order whose only published table has
    no geometry column: the catalogue lookup finds no ``geom`` column, a
    plain read returns rows, any GiST query raises as the real server does
    (``column "geom" does not exist``), and the write probe is denied."""

    def __init__(self, connection):
        self._connection = connection
        self._rows = []

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        return False

    def execute(self, query, params=None):
        text = query if isinstance(query, str) else query.as_string(None)
        self._connection.executed.append(text)
        self._rows = []
        if "INSERT INTO" in text:
            raise publish.pg_errors.InsufficientPrivilege("denied")
        if "geom &&" in text:
            raise publish.pg_errors.UndefinedColumn('column "geom" does not exist')
        if "information_schema.tables" in text:
            self._rows = [("vmadd_address",)]
        elif "LIMIT 10" in text:
            self._rows = [(1,), (2,)]

    def fetchall(self):
        return list(self._rows)


class _NonSpatialReaderConnection:
    def __init__(self):
        self.executed = []
        self.closed = False

    def cursor(self):
        return _NonSpatialReaderCursor(self)

    def rollback(self):
        pass

    def commit(self):
        pass

    def close(self):
        self.closed = True


class NonSpatialReaderVerificationTest(unittest.TestCase):
    """No database. 09-11 Rule 1 (D-174 run 1): ``publish_order.main``
    composes the REAL ``verify_reader_access``; an order whose only
    published table is non-spatial now publishes (exit 0) instead of
    failing ``reader_verification_failed`` on a GiST query against a table
    with no ``geom`` column."""

    def test_non_spatial_only_order_publishes(self):
        connection = _NonSpatialReaderConnection()
        with _patched_pipeline(verify_reader_access=publish.verify_reader_access), patch.object(
            publish.psycopg, "connect", return_value=connection
        ):
            exit_code, stdout, stderr = _run_main_capturing_output()
        self.assertEqual(0, exit_code, stderr)
        self.assertEqual("", stderr)
        self.assertFalse([s for s in connection.executed if "geom &&" in s])
        self.assertTrue(connection.closed)


class InternalFailureTest(unittest.TestCase):
    """No database. Any unanticipated exception -- never a typed closed
    failure -- maps to the one fixed ``INTERNAL_FAILURE``, with no
    interpolated exception text ever reaching the operator. Proven on
    ``read_manifest``, a seam with no dedicated closed-failure boundary of
    its own (D-91 gave ``assemble_summary``/``write_summary`` their own
    ``publication_summary`` boundary, so the catch-all is proven elsewhere)."""

    def test_unexpected_exception_maps_to_internal_failure(self):
        def _raise(run_directory):
            raise RuntimeError("a raw driver/subprocess detail that must never leak")

        with _patched_pipeline(read_manifest=_raise):
            exit_code, stdout, stderr = _run_main_capturing_output()
        self.assertEqual(1, exit_code)
        failure = json.loads(stderr.strip())
        self.assertEqual("internal", failure["stage"])
        self.assertEqual("internal_failure", failure["reason"])
        self.assertNotIn("raw driver", stderr)
        _forbidden_text_absent(self, stdout, stderr)

    def test_summary_write_failure_maps_to_pub_summary_failed(self):
        # The real write_summary against the fake, nonexistent run directory
        # every other seam in _patched_pipeline uses (D-91).
        with _patched_pipeline(write_summary=publish.write_summary):
            exit_code, stdout, stderr = _run_main_capturing_output()
        self.assertEqual(1, exit_code)
        failure = json.loads(stderr.strip())
        self.assertEqual("publication_summary", failure["stage"])
        self.assertEqual("pub_summary_failed", failure["reason"])
        _forbidden_text_absent(self, stdout, stderr)

        # A follow-up run whose run directory really exists completes the
        # summary with a plain re-run (D-91/ROADMAP SC3).
        with tempfile.TemporaryDirectory() as tmp_dir:
            real_run_directory = Path(tmp_dir)
            with _patched_pipeline(
                write_summary=publish.write_summary,
                most_recent_run_directory=lambda run_root, order_id: real_run_directory,
            ):
                exit_code, stdout, stderr = _run_main_capturing_output()
            self.assertEqual(0, exit_code, stdout + stderr)
            self.assertTrue((real_run_directory / "summary.json").exists())


class ResumeVocabularyBoundaryTest(unittest.TestCase):
    """No database. The three ``promote_or_resume`` raisers this plan closes
    the vocabulary for (D-87), plus an ``assemble_summary`` raiser of the new
    D-91 ``PublicationSummaryFailed`` -- each surfaces at its own named
    boundary, never ``pub_promotion_failed`` or ``internal_failure``."""

    def test_publication_ambiguous_maps_to_db_publish_stage(self):
        def _raise(*a, **k):
            raise publish.PublicationAmbiguous()

        with _patched_pipeline(promote_or_resume=_raise):
            exit_code, stdout, stderr = _run_main_capturing_output()
        self.assertEqual(1, exit_code)
        failure = json.loads(stderr.strip())
        self.assertEqual("db_publish", failure["stage"])
        self.assertEqual("pub_generation_ambiguous", failure["reason"])
        _forbidden_text_absent(self, stdout, stderr)

    def test_publication_superseded_maps_to_db_publish_stage(self):
        def _raise(*a, **k):
            raise publish.PublicationSuperseded()

        with _patched_pipeline(promote_or_resume=_raise):
            exit_code, stdout, stderr = _run_main_capturing_output()
        self.assertEqual(1, exit_code)
        failure = json.loads(stderr.strip())
        self.assertEqual("db_publish", failure["stage"])
        self.assertEqual("pub_generation_superseded", failure["reason"])
        _forbidden_text_absent(self, stdout, stderr)

    def test_audit_read_failed_maps_to_db_audit_stage(self):
        def _raise(*a, **k):
            raise publish.AuditReadFailed()

        with _patched_pipeline(promote_or_resume=_raise):
            exit_code, stdout, stderr = _run_main_capturing_output()
        self.assertEqual(1, exit_code)
        failure = json.loads(stderr.strip())
        self.assertEqual("db_audit", failure["stage"])
        self.assertEqual("db_audit_read_failed", failure["reason"])
        _forbidden_text_absent(self, stdout, stderr)

    def test_publication_summary_failed_maps_to_publication_summary_stage(self):
        def _raise(**k):
            raise publish.PublicationSummaryFailed()

        with _patched_pipeline(assemble_summary=_raise):
            exit_code, stdout, stderr = _run_main_capturing_output()
        self.assertEqual(1, exit_code)
        failure = json.loads(stderr.strip())
        self.assertEqual("publication_summary", failure["stage"])
        self.assertEqual("pub_summary_failed", failure["reason"])
        _forbidden_text_absent(self, stdout, stderr)


class ExitContractShapeTest(unittest.TestCase):
    """No database. Structural pin of ``main``'s own exception ladder, so a
    future refactor cannot silently drop a mapped boundary or the catch-all
    (mirrors ``test_publish.py``'s ``ClosedFailureVocabularyTest`` shape)."""

    def test_every_failure_case_returns_exactly_one(self):
        for override in (
            {"read_manifest": lambda run_directory: (_ for _ in ()).throw(ManifestUnreadable())},
            {"promote_or_resume": lambda *a, **k: (_ for _ in ()).throw(publish.PromotionFailed())},
            {
                "verify_reader_access": lambda *a, **k: (_ for _ in ()).throw(
                    publish.ReaderRoleUnavailable()
                )
            },
        ):
            with _patched_pipeline(**override):
                exit_code, _stdout, _stderr = _run_main_capturing_output()
            self.assertEqual(1, exit_code)



class PublishRunDirectoryTest(unittest.TestCase):
    """No database. ``publish_order.publish_run_directory`` is the one
    publication call sequence main used to run inline, shared with the batch."""

    def _policy(self) -> publish.PublishPolicy:
        config = _database_config()
        return publish.PublishPolicy(
            host=config.host,
            port=config.port,
            dbname=config.dbname,
            user=config.user,
            staging_schema=config.staging_schema,
            publish_schema=config.publish_schema,
            target_srid=config.target_srid,
            reader_user=config.reader_user,
            connect_timeout_seconds=config.connect_timeout_seconds,
            statement_timeout_seconds=config.statement_timeout_seconds,
            lock_timeout_seconds=config.lock_timeout_seconds,
        )

    def _run(self, promotion):
        calls: list[tuple] = []
        manifest = _FakeManifest(target_tables=("vmadd_address", "vmadd_parcel"))
        result = _promotion_result(promotion=promotion)
        verification = _reader_verification()
        rows = _validation_records()
        summary = _fixed_summary()
        policy = self._policy()
        artifact_path = Path("/fake/artifacts") / f"Order_{_ORDER_ID}.zip"

        def record(name, value):
            def fake(*args, **kwargs):
                calls.append((name, args, kwargs))
                return value

            return fake

        def sink(event):
            calls.append(("event", (event,), {}))

        with patch.object(publish_order, "read_manifest", record("read_manifest", manifest)), \
                patch.object(publish_order, "manifest_digest", record("manifest_digest", "c" * 64)), \
                patch.object(publish, "promote_or_resume", record("promote_or_resume", result)), \
                patch.object(
                    publish, "verify_reader_access", record("verify_reader_access", verification)
                ), \
                patch.object(
                    publish, "read_layer_validations", record("read_layer_validations", rows)
                ), \
                patch.object(publish, "assemble_summary", record("assemble_summary", summary)), \
                patch.object(publish, "write_summary", record("write_summary", None)), \
                patch.object(
                    publish,
                    "summary_to_publication_event",
                    side_effect=AssertionError("main renders the summary event"),
                ):
            returned = publish_order.publish_run_directory(
                _RUN_DIRECTORY,
                order_id=_ORDER_ID,
                artifact_path=artifact_path,
                policy=policy,
                loader_password=_LOADER_PASSWORD,
                reader_password=_READER_PASSWORD,
                # Not the config's 16, so a hard-coded width cannot pass.
                fingerprint_hex_chars=12,
                event_sink=sink,
            )
        return returned, calls, dict(
            manifest=manifest,
            result=result,
            verification=verification,
            rows=rows,
            summary=summary,
            policy=policy,
            artifact_path=artifact_path,
        )

    def test_a_resumed_run_calls_the_sequence_in_order_and_returns_the_summary(self):
        returned, calls, made = self._run(publish.PROMOTION_RESUMED)

        self.assertIs(made["summary"], returned)
        self.assertEqual(
            [
                "read_manifest",
                "manifest_digest",
                "promote_or_resume",
                "event",
                "verify_reader_access",
                "read_layer_validations",
                "assemble_summary",
                "write_summary",
            ],
            [call[0] for call in calls],
        )
        by_name = {name: (args, kwargs) for name, args, kwargs in calls}
        self.assertEqual(((_RUN_DIRECTORY,), {}), by_name["read_manifest"])
        self.assertEqual(((_RUN_DIRECTORY,), {}), by_name["manifest_digest"])
        self.assertEqual(
            (
                (
                    made["manifest"],
                    made["policy"],
                    _LOADER_PASSWORD,
                    _RUN_DIRECTORY.name,
                    "c" * 64,
                ),
                {},
            ),
            by_name["promote_or_resume"],
        )
        event = by_name["event"][0][0]
        self.assertIsInstance(event, publish_order.ProgressEvent)
        self.assertEqual("publication_resumed", event["event"])
        self.assertEqual(["vmadd_address"], list(event["published_tables"]))
        self.assertEqual(
            ((made["policy"],), {
                "reader_password": _READER_PASSWORD,
                "published_tables": made["result"].published_tables,
            }),
            by_name["verify_reader_access"],
        )
        self.assertEqual(
            ((made["policy"], _LOADER_PASSWORD), {
                "run_timestamp": _RUN_DIRECTORY.name,
                "manifest_digest": "c" * 64,
                "target_tables": ("vmadd_address", "vmadd_parcel"),
            }),
            by_name["read_layer_validations"],
        )
        self.assertEqual(
            ((), {
                "order_id": _ORDER_ID,
                "artifact_path": made["artifact_path"],
                "manifest": made["manifest"],
                "manifest_digest": "c" * 64,
                "validation_rows": made["rows"],
                "publication_result": made["result"],
                "reader_verification": made["verification"],
                "fingerprint_hex_chars": 12,
            }),
            by_name["assemble_summary"],
        )
        self.assertEqual(((_RUN_DIRECTORY, made["summary"]), {}), by_name["write_summary"])

    def test_a_performed_run_emits_no_event(self):
        returned, calls, made = self._run(publish.PROMOTION_PERFORMED)

        self.assertIs(made["summary"], returned)
        self.assertNotIn("event", [call[0] for call in calls])
        self.assertEqual(7, len(calls))

    def test_main_renders_the_summary_event_of_the_returned_dict(self):
        calls = []
        summary = _fixed_summary()

        def fake_publish_run_directory(run_directory, **kwargs):
            calls.append((run_directory, kwargs))
            return summary

        rendered = []

        def summary_to_event(value):
            rendered.append(value)
            return publish.SuccessEvent.publication_summary(
                order_id=value["order_id"],
                message_fingerprint=value["message_fingerprint"],
                artifact_sha256=value["artifact_sha256"],
                manifest_sha256=value["manifest_sha256"],
                layer_count=value["layer_count"],
                published_tables=tuple(value["published_tables"]),
                reader_tables_discovered=value["reader"]["tables_discovered_count"],
                reader_spatial_query_row_count=value["reader"]["spatial_query_row_count"],
                reader_write_denied=value["reader"]["write_denied"],
            )

        with _patched_pipeline(
            promote_or_resume=lambda *a, **k: (_ for _ in ()).throw(
                AssertionError("main must not publish inline")
            ),
            summary_to_publication_event=summary_to_event,
        ), patch.object(publish_order, "publish_run_directory", fake_publish_run_directory):
            exit_code, stdout, stderr = _run_main_capturing_output()

        self.assertEqual(0, exit_code, stderr)
        self.assertEqual(1, len(calls))
        run_directory, kwargs = calls[0]
        self.assertEqual(_RUN_DIRECTORY, run_directory)
        self.assertEqual(_ORDER_ID, kwargs["order_id"])
        self.assertEqual(Path("/fake/artifacts") / f"Order_{_ORDER_ID}.zip", kwargs["artifact_path"])
        self.assertEqual(_LOADER_PASSWORD, kwargs["loader_password"])
        self.assertEqual(_READER_PASSWORD, kwargs["reader_password"])
        self.assertEqual(16, kwargs["fingerprint_hex_chars"])
        self.assertIsInstance(kwargs["policy"], publish.PublishPolicy)
        self.assertTrue(callable(kwargs["event_sink"]))
        self.assertEqual([summary], rendered)
        self.assertIs(summary, rendered[0])
        self.assertEqual("publication_summary", json.loads(stdout)["event"])

    def test_main_still_tolerates_a_missing_reader_password(self):
        calls = []

        def fake_publish_run_directory(run_directory, **kwargs):
            calls.append(kwargs["reader_password"])
            return _fixed_summary()

        with _patched_pipeline(), patch.object(
            publish_order, "publish_run_directory", fake_publish_run_directory
        ):
            exit_code, _stdout, stderr = _run_main_capturing_output(
                **{publish.READER_PASSWORD_ENV_VAR: None}
            )

        self.assertEqual(0, exit_code, stderr)
        self.assertEqual([None], calls)


# D-171/D-172: a local copy of tests/test_runlock.py's holder (no test module
# imports another). The holder takes the batch's file lock in its own process.
_LOCK_HOLDER_SCRIPT = (
    "import sys, time\n"
    "sys.path.insert(0, sys.argv[1])\n"
    "from pathlib import Path\n"
    "from vicmap_acquire.runlock import acquire_run_lock\n"
    "lock = acquire_run_lock(Path(sys.argv[2]))\n"
    "print('held', flush=True)\n"
    "time.sleep(600)\n"
)
_PROJECT_ROOT = Path(__file__).resolve().parent.parent


def _hold_run_lock(test: unittest.TestCase, run_root: Path) -> subprocess.Popen:
    """Start a child that holds ``run_root``'s lock; killed at test cleanup."""

    process = subprocess.Popen(
        [sys.executable, "-c", _LOCK_HOLDER_SCRIPT, str(_PROJECT_ROOT), str(run_root)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )

    def kill():
        if process.poll() is None:
            process.send_signal(signal.SIGKILL)
        process.wait(timeout=30)
        process.stdout.close()
        process.stderr.close()

    test.addCleanup(kill)
    ready, _, _ = select.select([process.stdout], [], [], 30)
    line = process.stdout.readline() if ready else ""
    if line.strip() != "held":
        raise AssertionError(f"the lock holder never reported held: {line!r}")
    return process


def _tree(root: Path) -> dict[str, tuple[str, str]]:
    """{relative path: (kind, sha256 or link target)} under root, never following."""

    entries: dict[str, tuple[str, str]] = {}
    for path in sorted(root.rglob("*")):
        name = str(path.relative_to(root))
        if path.is_symlink():
            entries[name] = ("symlink", str(path.readlink()))
        elif path.is_dir():
            entries[name] = ("directory", "")
        else:
            entries[name] = ("file", hashlib.sha256(path.read_bytes()).hexdigest())
    return entries


def _database_must_not_be_called(*_args, **_kwargs):
    raise AssertionError("no database function may be called while the lock is held")


class CliLockTest(unittest.TestCase):
    """No database. D-172: while a batch holds runs/.batch.lock,
    ``publish_order.main`` exits 1 with one ``batch_lock_held`` line, before
    reading either password, touching run directories or any database call.
    Only this class uses a real temporary run root instead of /fake/runs."""

    def setUp(self):
        holder = tempfile.TemporaryDirectory()
        self.addCleanup(holder.cleanup)
        self.root = Path(holder.name)
        self.run_root = self.root / "runs"
        self.artifacts = self.root / "artifacts"
        self.run_directory = self.run_root / _ORDER_ID / "20260918t041500z"
        self.run_directory.mkdir(parents=True)
        (self.run_directory / "manifest.json").write_text("{}\n", encoding="utf-8")
        self.artifacts.mkdir()
        (self.artifacts / f"Order_{_ORDER_ID}.zip").write_bytes(b"zip")

    def _main(self, env):
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.ExitStack() as stack:
            stack.enter_context(
                _patched_pipeline(
                    load_discovery_config=lambda path: _discovery_config(
                        run_root=self.run_root, artifacts_dir=self.artifacts
                    ),
                    load_database_config=lambda path: _database_config(run_root=self.run_root),
                    most_recent_run_directory=_database_must_not_be_called,
                    read_manifest=_database_must_not_be_called,
                    manifest_digest=_database_must_not_be_called,
                    promote_or_resume=_database_must_not_be_called,
                    verify_reader_access=_database_must_not_be_called,
                    read_layer_validations=_database_must_not_be_called,
                    assemble_summary=_database_must_not_be_called,
                    write_summary=_database_must_not_be_called,
                    summary_to_publication_event=_database_must_not_be_called,
                )
            )
            stack.enter_context(patch.dict(os.environ, env))
            for key in (staging.PASSWORD_ENV_VAR, publish.READER_PASSWORD_ENV_VAR):
                if key not in env:
                    os.environ.pop(key, None)
            stack.enter_context(contextlib.redirect_stdout(stdout))
            stack.enter_context(contextlib.redirect_stderr(stderr))
            code = publish_order.main(["--config", str(self.root / "vicmap.toml")])
        return code, stdout.getvalue(), stderr.getvalue()

    def test_a_held_lock_refuses_with_one_line_and_touches_nothing(self):
        _hold_run_lock(self, self.run_root)
        both = {
            staging.PASSWORD_ENV_VAR: _LOADER_PASSWORD,
            publish.READER_PASSWORD_ENV_VAR: _READER_PASSWORD,
        }
        # The lock comes before either password is read.
        for name, env in (("passwords_set", both), ("no_passwords", {})):
            with self.subTest(case=name):
                before = _tree(self.root)

                code, stdout, stderr = self._main(env)

                self.assertEqual(1, code)
                self.assertEqual("", stdout)
                self.assertEqual(1, len(stderr.splitlines()), stderr)
                self.assertEqual(
                    {
                        "event": "failure",
                        "stage": "batch",
                        "reason": "batch_lock_held",
                        "hint": "wait_for_the_running_batch_to_finish_then_rerun",
                        "order_id": _ORDER_ID,
                    },
                    json.loads(stderr),
                )
                self.assertEqual(before, _tree(self.root))
                _forbidden_text_absent(self, stdout, stderr)

    def test_an_unopenable_lock_file_is_batch_lock_unavailable(self):
        os.symlink(self.root / "elsewhere", self.run_root / ".batch.lock")

        code, stdout, stderr = self._main({staging.PASSWORD_ENV_VAR: _LOADER_PASSWORD})

        self.assertEqual(1, code)
        self.assertEqual("", stdout)
        failure = json.loads(stderr)
        self.assertEqual("batch_lock_unavailable", failure["reason"])
        self.assertEqual(_ORDER_ID, failure["order_id"])
        self.assertFalse((self.root / "elsewhere").exists())

    def test_the_lock_is_held_until_the_summary_event_and_released_after(self):
        observed = []

        def summary_to_event(summary):
            try:
                acquire_run_lock(self.run_root).close()
                observed.append("free")
            except RunLockHeld:
                observed.append("held")
            return publish.SuccessEvent.publication_summary(
                order_id=summary["order_id"],
                message_fingerprint=summary["message_fingerprint"],
                artifact_sha256=summary["artifact_sha256"],
                manifest_sha256=summary["manifest_sha256"],
                layer_count=summary["layer_count"],
                published_tables=tuple(summary["published_tables"]),
                reader_tables_discovered=summary["reader"]["tables_discovered_count"],
                reader_spatial_query_row_count=summary["reader"]["spatial_query_row_count"],
                reader_write_denied=summary["reader"]["write_denied"],
            )

        stdout, stderr = io.StringIO(), io.StringIO()
        with _patched_pipeline(
            load_discovery_config=lambda path: _discovery_config(run_root=self.run_root),
            load_database_config=lambda path: _database_config(run_root=self.run_root),
            most_recent_run_directory=lambda run_root, order_id: self.run_directory,
            write_summary=lambda run_directory, summary: None,
            summary_to_publication_event=summary_to_event,
        ), patch.dict(
            os.environ,
            {
                staging.PASSWORD_ENV_VAR: _LOADER_PASSWORD,
                publish.READER_PASSWORD_ENV_VAR: _READER_PASSWORD,
            },
        ), contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = publish_order.main(["--config", str(self.root / "vicmap.toml")])

        self.assertEqual(0, code, stderr.getvalue())
        self.assertEqual(["held"], observed)
        acquire_run_lock(self.run_root).close()


if __name__ == "__main__":
    unittest.main()
