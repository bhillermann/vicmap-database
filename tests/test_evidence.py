from __future__ import annotations

import contextlib
import hashlib
import importlib
import io
import json
import tempfile
import unicodedata
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch


try:
    evidence = importlib.import_module("vicmap_acquire.evidence")
except ModuleNotFoundError:
    evidence = None


AUTH_RESULTS_PASS = (
    "spf=pass smtp.mailfrom=maps.vic.gov.au;"
    "dkim=pass (signature was verified) header.d=maps.vic.gov.au;"
    "dmarc=pass action=none header.from=datashare.maps.vic.gov.au;"
    "compauth=pass reason=100"
)
AUTH_RESULTS_DKIM_FAIL = (
    "spf=pass smtp.mailfrom=maps.vic.gov.au;"
    "dkim=fail (signature verification failed) header.d=maps.vic.gov.au;"
    "dmarc=pass action=none header.from=datashare.maps.vic.gov.au;"
    "compauth=pass reason=100"
)


def _policy_kwargs(output_dir: Path, **overrides: object) -> dict[str, object]:
    """Build a complete, valid ``AcquisitionConfig`` kwargs mapping.

    ``overrides`` replaces individual fields so malformed-policy tests can
    mutate exactly one field while every other field remains valid.
    """

    base: dict[str, object] = dict(
        mailbox="automations@vegetationlink.com.au",
        folder="Inbox",
        allowed_senders=("noreply@datashare.maps.vic.gov.au",),
        allowed_order_ids=("OK0VUZ",),
        allowed_hosts=("s3.ap-southeast-2.amazonaws.com",),
        lookback_days=15,
        max_bytes=10 * 1024**3,
        connect_timeout_seconds=10,
        read_timeout_seconds=60,
        progress_interval_seconds=5,
        max_redirects=5,
        fingerprint_hex_chars=16,
        allow_order_id_mismatch=False,
        output_dir=output_dir,
        required_authentication_results=("dkim", "dmarc", "compauth"),
        allowed_url_prefixes=("https://s3.ap-southeast-2.amazonaws.com/private/",),
    )
    base.update(overrides)
    return base


def _toml_scalar(value: object) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, str):
        return json.dumps(value)
    raise TypeError(f"unsupported TOML scalar: {value!r}")


def _toml_list(values) -> str:
    return "[" + ", ".join(_toml_scalar(value) for value in values) + "]"


def _render_policy_toml(kwargs: dict[str, object], output_value: str) -> str:
    """Render the exact TOML shape ``load_config`` expects from ``kwargs``."""

    return (
        "[mailbox]\n"
        f'address = {_toml_scalar(kwargs["mailbox"])}\n'
        f'folder = {_toml_scalar(kwargs["folder"])}\n'
        f'allowed_senders = {_toml_list(kwargs["allowed_senders"])}\n'
        f'allowed_order_ids = {_toml_list(kwargs["allowed_order_ids"])}\n'
        f'lookback_days = {_toml_scalar(kwargs["lookback_days"])}\n'
        f'allow_order_id_mismatch = {_toml_scalar(kwargs["allow_order_id_mismatch"])}\n'
        "required_authentication_results = "
        f'{_toml_list(kwargs["required_authentication_results"])}\n'
        "\n"
        "[download]\n"
        f'allowed_hosts = {_toml_list(kwargs["allowed_hosts"])}\n'
        f'max_bytes = {_toml_scalar(kwargs["max_bytes"])}\n'
        f'connect_timeout_seconds = {_toml_scalar(kwargs["connect_timeout_seconds"])}\n'
        f'read_timeout_seconds = {_toml_scalar(kwargs["read_timeout_seconds"])}\n'
        "progress_interval_seconds = "
        f'{_toml_scalar(kwargs["progress_interval_seconds"])}\n'
        f'max_redirects = {_toml_scalar(kwargs["max_redirects"])}\n'
        f'fingerprint_hex_chars = {_toml_scalar(kwargs["fingerprint_hex_chars"])}\n'
        f'output_dir = {_toml_scalar(output_value)}\n'
        f'allowed_url_prefixes = {_toml_list(kwargs["allowed_url_prefixes"])}\n'
    )


# Each case overrides exactly one policy field (or, for the last case, only
# the TOML-only ``output_dir`` string) and must be rejected as
# ``config_invalid`` through both ``load_config`` and a direct
# ``AcquisitionConfig`` passed to ``run_acquisition`` -- the "one complete
# policy validator used by both" requirement from verification gap G-02.
_POLICY_MALFORMED_CASES: dict[str, tuple[dict[str, object], str | None]] = {
    "non-inbox folder": ({"folder": "Archive"}, None),
    "sender missing exactly one at-sign": (
        {"allowed_senders": ("not-an-email",)},
        None,
    ),
    "order id has a non-alphanumeric character": (
        {"allowed_order_ids": ("OK-0VUZ",)},
        None,
    ),
    "host has an uppercase letter": (
        {"allowed_hosts": ("S3.ap-southeast-2.amazonaws.com",)},
        None,
    ),
    "host contains a scheme": (
        {"allowed_hosts": ("https://s3.ap-southeast-2.amazonaws.com",)},
        None,
    ),
    "url prefix hostname is not allowlisted": (
        {"allowed_url_prefixes": ("https://attacker.example/private/",)},
        None,
    ),
    "duplicate sender entry": (
        {
            "allowed_senders": (
                "noreply@datashare.maps.vic.gov.au",
                "noreply@datashare.maps.vic.gov.au",
            )
        },
        None,
    ),
    "empty sender allowlist": ({"allowed_senders": ()}, None),
    "authentication method outside the closed set": (
        {"required_authentication_results": ("dkim", "not-a-real-method")},
        None,
    ),
    "authentication methods missing dkim": (
        {"required_authentication_results": ("dmarc", "compauth")},
        None,
    ),
    "non-bool order id mismatch flag": ({"allow_order_id_mismatch": 1}, None),
    "output directory name is not recognised": ({}, "nested/mydir"),
}


def _e2e_mime(
    *,
    artifact_url: str,
    from_header: str = "noreply@datashare.maps.vic.gov.au",
    auth_results: tuple[str, ...] = (AUTH_RESULTS_PASS,),
) -> bytes:
    lines = [
        f"From: {from_header}",
        "To: automations@vegetationlink.com.au",
        "Subject: Your DataShare Order OK0VUZ is ready to download",
    ]
    for value in auth_results:
        lines.append(f"Authentication-Results: {value}")
    lines.extend(
        [
            "MIME-Version: 1.0",
            "Content-Type: text/plain; charset=utf-8",
            "",
            f"Download: {artifact_url}",
        ]
    )
    return ("\r\n".join(lines) + "\r\n").encode()


class _E2EResponse:
    status_code = 200

    def __init__(self, payload: bytes) -> None:
        self.headers = {
            "Content-Length": str(len(payload)),
            "Content-Encoding": "identity",
        }
        self._payload = payload
        self.closed = False

    def iter_content(self, chunk_size: int):
        yield self._payload

    def close(self) -> None:
        self.closed = True


class _E2ESession:
    def __init__(self, payload: bytes = b"authentic-artifact-bytes") -> None:
        self.auth = ("ambient", "must-be-cleared")
        self.cookies = SimpleNamespace(clear=lambda: None)
        self.headers = {}
        self.trust_env = True
        self.calls: list[str] = []
        self.response = _E2EResponse(payload)

    def get(self, url: str, **kwargs):
        self.calls.append(url)
        return self.response


class _E2EGraph:
    def __init__(self, metadata, mime_by_id, **kwargs) -> None:
        self._metadata = metadata
        self._mime_by_id = mime_by_id
        self.mime_requests: list[str] = []

    def iter_metadata(self, cutoff_utc):
        return iter(self._metadata)

    def get_mime_content(self, graph_message_id):
        self.mime_requests.append(graph_message_id)
        return self._mime_by_id[graph_message_id]


class EvidenceContractTest(unittest.TestCase):
    def setUp(self):
        self.assertIsNotNone(
            evidence,
            "the planned closed evidence module must exist before its contract can pass",
        )

    def _json_line(self, renderer, event):
        stream = io.StringIO()
        renderer(event, stream=stream)
        rendered = stream.getvalue()
        self.assertTrue(rendered.endswith("\n"))
        self.assertEqual(1, rendered.count("\n"))
        self.assertNotIn(" ", rendered)
        return json.loads(rendered)

    def test_every_reason_has_one_fixed_stage_and_remediation_hint(self):
        expected = {
            "config_invalid": "configuration",
            "graph_auth_failed": "graph_authentication",
            "mailbox_access_failed": "mailbox_access",
            "graph_scan_failed": "scan",
            "candidate_none": "candidate",
            "candidate_ambiguous": "candidate",
            "order_id_mismatch": "candidate",
            "origin_unauthenticated": "candidate",
            "download_url_rejected": "download",
            "download_redirect_rejected": "download",
            "download_expired_or_missing": "download",
            "download_timeout": "download",
            "download_too_large": "download",
            "download_http_failed": "download",
            "artifact_write_failed": "artifact_write",
            "internal_failure": "internal",
            "artifact_checksum_mismatch": "artifact_verify",
            "provenance_unavailable": "artifact_verify",
            "archive_traversal_rejected": "extraction",
            "archive_unsafe_member_rejected": "extraction",
            "archive_ceiling_exceeded": "extraction",
            "archive_unreadable": "extraction",
            "run_directory_write_failed": "extraction",
            "unsupported_format": "discovery",
            "delivery_empty": "discovery",
            "layer_unreadable": "discovery",
            "layer_empty": "discovery",
            "geometry_type_unresolved": "discovery",
            "crs_unresolved": "discovery",
            "layer_schema_incomplete": "discovery",
            "table_name_invalid": "naming",
            "table_name_collision": "naming",
            "manifest_write_failed": "manifest",
            "manifest_unreadable": "manifest",
            "manifest_digest_mismatch": "manifest",
            "db_connection_failed": "db_preflight",
            "db_postgis_unavailable": "db_preflight",
            "db_target_srid_unresolved": "db_preflight",
            "db_privilege_denied": "db_preflight",
            "db_load_failed": "db_load",
            "db_validation_query_failed": "db_validation",
            "db_row_count_mismatch": "db_validation",
            "db_srid_mismatch": "db_validation",
            "db_geometry_type_mismatch": "db_validation",
            "db_geometry_repair_changed_type": "db_validation",
            "db_geometry_repair_incomplete": "db_validation",
            "db_staging_ddl_failed": "db_staging_ddl",
            "db_audit_privilege_denied": "db_audit",
            "db_audit_record_failed": "db_audit",
            "pub_validation_missing": "db_audit",
            "pub_promotion_failed": "db_publish",
            "reader_role_unavailable": "db_reader_verify",
            "reader_verification_failed": "db_reader_verify",
            "reader_write_not_denied": "db_reader_verify",
            "pub_generation_superseded": "db_publish",
            "pub_generation_ambiguous": "db_publish",
            "db_audit_read_failed": "db_audit",
            "pub_summary_failed": "publication_summary",
            "inventory_report_write_failed": "inventory_report",
            "batch_processing_not_implemented": "configuration",
            "pub_target_unowned": "db_publish",
            "pub_target_owned_by_other_order": "db_publish",
            "adopt_not_interactive": "configuration",
            "adopt_target_changed": "db_audit",
            "adopt_geometry_unconstrained": "db_audit",
            "pub_target_not_a_table": "db_publish",
            "zip_order_downloadable": "zip_intake",
            "zip_order_no_ready_notification": "zip_intake",
            "zip_order_issue": "zip_intake",
            "zip_order_not_in_inbox": "zip_intake",
            "zip_order_needs_review": "zip_intake",
            "zip_order_newer_unauthenticated": "zip_intake",
            "zip_filename_invalid": "zip_intake",
            "zip_order_id_mismatch": "zip_intake",
            "zip_source_invalid": "zip_intake",
            "zip_not_a_zip": "zip_intake",
            "zip_exceeds_ceilings": "zip_intake",
            "zip_copy_mismatch": "zip_intake",
            "zip_drop_dir_not_configured": "configuration",
            "zip_drop_dir_unreadable": "zip_intake",
            "zip_drop_dir_not_writable": "zip_intake",
            "zip_drop_file_not_removed": "zip_intake",
            "batch_lock_held": "batch",
            "batch_lock_unavailable": "batch",
            "batch_lock_lost": "batch",
            "batch_order_not_in_inbox": "configuration",
            "batch_review_ack_unmatched": "configuration",
            "batch_report_write_failed": "batch",
            "batch_insufficient_space_for_download": "batch",
            "batch_insufficient_space_for_unpack": "batch",
            "batch_artifact_order_conflict": "db_audit",
            "batch_cleanup_failed": "batch",
            "database_insufficient_space": "batch",
            "database_free_space_unmeasurable": "batch",
            "completion_report_write_failed": "batch",
            "retention_anomaly": "batch",
            "retention_delete_failed": "batch",
        }
        self.assertEqual(expected, evidence.reason_stage_vocabulary())
        self.assertEqual(set(expected.values()), {stage.value for stage in evidence.Stage})

        hints = {}
        for reason in evidence.ReasonCode:
            safe = evidence.SafeFailure(reason)
            payload = self._json_line(evidence.render_failure, safe)
            self.assertEqual(
                {"event", "hint", "reason", "stage"}, set(payload)
            )
            self.assertEqual(expected[reason.value], payload["stage"])
            self.assertRegex(payload["hint"], r"^[a-z0-9_]+$")
            hints[reason] = payload["hint"]
        self.assertEqual(len(evidence.ReasonCode), len(hints))

    def test_candidate_success_identity_is_exact_and_redacted(self):
        complete_id = "opaque-complete-graph-message-id/private"
        sender = "noreply@datashare.maps.vic.gov.au"
        received = datetime(2026, 9, 7, 1, 2, 3, tzinfo=timezone.utc)
        event = evidence.SuccessEvent.candidate_selected(
            order_id="OK0VUZ",
            received_at=received,
            sender=sender,
            graph_message_id=complete_id,
        )
        payload = self._json_line(evidence.render_success, event)
        self.assertEqual(
            {
                "event": "candidate_selected",
                "message_fingerprint": hashlib.sha256(
                    complete_id.encode("utf-8")
                ).hexdigest()[:16],
                "order_id": "OK0VUZ",
                "received_at": "2026-09-07T01:02:03+00:00",
                "sender": "n*****y@datashare.maps.vic.gov.au",
            },
            payload,
        )
        rendered = json.dumps(payload)
        self.assertNotIn(complete_id, rendered)
        self.assertNotIn(sender, rendered)
        self.assertNotIn("subject", rendered)
        self.assertNotIn("body", rendered)

    def test_target_and_final_success_use_only_downloader_provenance(self):
        complete_url = (
            "https://s3.ap-southeast-2.amazonaws.com/private/Order_OK0VUZ.zip"
            "?X-Amz-Credential=secret-query"
        )
        complete_path = "/private/Order_OK0VUZ.zip"
        path_fingerprint = hashlib.sha256(complete_path.encode("utf-8")).hexdigest()[:16]

        target = evidence.SuccessEvent.download_target(
            approved_hostname="s3.ap-southeast-2.amazonaws.com",
            path_fingerprint=path_fingerprint,
        )
        target_payload = self._json_line(evidence.render_success, target)
        self.assertEqual(
            {
                "event": "download_target",
                "host": "s3.ap-southeast-2.amazonaws.com",
                "path_fingerprint": path_fingerprint,
            },
            target_payload,
        )

        checksum = hashlib.sha256(b"archive bytes").hexdigest()
        final = evidence.SuccessEvent.artifact_finalized(
            byte_count=13, sha256=checksum
        )
        final_payload = self._json_line(evidence.render_success, final)
        self.assertEqual(
            {"event": "artifact_finalized", "byte_count": 13, "sha256": checksum},
            final_payload,
        )
        rendered = json.dumps((target_payload, final_payload))
        self.assertNotIn(complete_url, rendered)
        self.assertNotIn(complete_path, rendered)
        self.assertNotIn("secret-query", rendered)

    def test_progress_uses_exact_integer_tenths_or_omits_percentage(self):
        known = evidence.ProgressEvent.from_counts(1999, 2000)
        self.assertEqual(
            {"event": "download_progress", "byte_count": 1999, "percent": 99.9},
            self._json_line(evidence.render_progress, known),
        )
        unknown = evidence.ProgressEvent.from_counts(1999, None)
        self.assertEqual(
            {"event": "download_progress", "byte_count": 1999},
            self._json_line(evidence.render_progress, unknown),
        )

    def test_renderer_rejects_raw_mapping_exception_and_source_text(self):
        unsafe_inputs = (
            {"event": "failure", "reason": "provider said bearer-token"},
            RuntimeError("bearer-token raw-exception response-body"),
            "complete-presigned-url?secret=query",
        )
        for unsafe in unsafe_inputs:
            with self.subTest(unsafe=type(unsafe).__name__):
                with self.assertRaises(TypeError):
                    evidence.render_failure(unsafe, stream=io.StringIO())

    def test_fingerprint_length_is_configurable_within_bounds(self):
        for length in (8, 16, 64):
            with self.subTest(length=length):
                value = evidence.fingerprint("opaque-value", length)
                self.assertEqual(length, len(value))
                self.assertRegex(value, r"^[0-9a-f]+$")
        for length in (7, 65):
            with self.subTest(length=length):
                with self.assertRaises(ValueError):
                    evidence.fingerprint("opaque-value", length)

    def test_download_target_fingerprint_length_is_configurable(self):
        short = "a" * 8
        event = evidence.SuccessEvent.download_target(
            approved_hostname="s3.ap-southeast-2.amazonaws.com",
            path_fingerprint=short,
            fingerprint_hex_chars=8,
        )
        self.assertEqual(short, dict(event)["path_fingerprint"])
        with self.assertRaises(ValueError):
            evidence.SuccessEvent.download_target(
                approved_hostname="s3.ap-southeast-2.amazonaws.com",
                path_fingerprint="a" * 16,
                fingerprint_hex_chars=8,
            )

        long = "b" * 16
        event16 = evidence.SuccessEvent.download_target(
            approved_hostname="s3.ap-southeast-2.amazonaws.com",
            path_fingerprint=long,
            fingerprint_hex_chars=16,
        )
        self.assertEqual(long, dict(event16)["path_fingerprint"])
        with self.assertRaises(ValueError):
            evidence.SuccessEvent.download_target(
                approved_hostname="s3.ap-southeast-2.amazonaws.com",
                path_fingerprint="a" * 8,
                fingerprint_hex_chars=16,
            )

    def test_candidate_selected_message_fingerprint_length_is_configurable(self):
        received = datetime(2026, 9, 7, tzinfo=timezone.utc)
        for length in (8, 16, 64):
            with self.subTest(length=length):
                event = evidence.SuccessEvent.candidate_selected(
                    order_id="OK0VUZ",
                    received_at=received,
                    sender="noreply@datashare.maps.vic.gov.au",
                    graph_message_id="opaque-id",
                    fingerprint_hex_chars=length,
                )
                self.assertEqual(length, len(dict(event)["message_fingerprint"]))

    def test_safe_failure_fingerprint_length_is_configurable(self):
        failure = evidence.SafeFailure(
            evidence.ReasonCode.DOWNLOAD_EXPIRED_OR_MISSING,
            message_fingerprint="a" * 8,
            path_fingerprint="b" * 8,
            fingerprint_hex_chars=8,
        )
        payload = dict(failure)
        self.assertEqual("a" * 8, payload["message_fingerprint"])
        self.assertEqual("b" * 8, payload["path_fingerprint"])
        with self.assertRaises(ValueError):
            evidence.SafeFailure(
                evidence.ReasonCode.DOWNLOAD_EXPIRED_OR_MISSING,
                message_fingerprint="a" * 16,
                fingerprint_hex_chars=8,
            )

    def test_phase_2_reason_codes_extend_the_closed_vocabulary(self):
        expected_additions = {
            "artifact_checksum_mismatch": "artifact_verify",
            "provenance_unavailable": "artifact_verify",
            "archive_traversal_rejected": "extraction",
            "archive_unsafe_member_rejected": "extraction",
            "archive_ceiling_exceeded": "extraction",
            "archive_unreadable": "extraction",
            "run_directory_write_failed": "extraction",
            "unsupported_format": "discovery",
            "delivery_empty": "discovery",
            "layer_unreadable": "discovery",
            "layer_empty": "discovery",
            "geometry_type_unresolved": "discovery",
            "crs_unresolved": "discovery",
            "layer_schema_incomplete": "discovery",
            "table_name_invalid": "naming",
            "table_name_collision": "naming",
            "manifest_write_failed": "manifest",
        }
        vocabulary = evidence.reason_stage_vocabulary()
        for reason, stage in expected_additions.items():
            with self.subTest(reason=reason):
                self.assertEqual(stage, vocabulary.get(reason))
        self.assertEqual(len(expected_additions), 17)
        self.assertLessEqual(set(expected_additions), set(vocabulary))

    def test_artifact_verified_rejects_unsafe_scalars(self):
        valid_sha256 = hashlib.sha256(b"tracer").hexdigest()
        event = evidence.SuccessEvent.artifact_verified(
            order_id="TRACER1", byte_count=12345, sha256=valid_sha256
        )
        self.assertEqual(
            {
                "event": "artifact_verified",
                "order_id": "TRACER1",
                "byte_count": 12345,
                "sha256": valid_sha256,
            },
            dict(event),
        )
        with self.assertRaises(ValueError):
            evidence.SuccessEvent.artifact_verified(
                order_id="TRACER1", byte_count=12345, sha256="not-a-digest"
            )
        with self.assertRaises(ValueError):
            evidence.SuccessEvent.artifact_verified(
                order_id="TRACER1", byte_count=-1, sha256=valid_sha256
            )
        with self.assertRaises(ValueError):
            evidence.SuccessEvent.artifact_verified(
                order_id="not a safe order id!", byte_count=1, sha256=valid_sha256
            )

    def test_archive_extracted_rejects_unsafe_scalars(self):
        event = evidence.SuccessEvent.archive_extracted(
            order_id="TRACER1",
            member_count=3,
            total_byte_count=4096,
            run_path_fingerprint="a" * 16,
        )
        self.assertEqual(
            {
                "event": "archive_extracted",
                "order_id": "TRACER1",
                "member_count": 3,
                "total_byte_count": 4096,
                "run_path_fingerprint": "a" * 16,
            },
            dict(event),
        )
        with self.assertRaises(ValueError):
            evidence.SuccessEvent.archive_extracted(
                order_id="TRACER1",
                member_count=-1,
                total_byte_count=4096,
                run_path_fingerprint="a" * 16,
            )
        with self.assertRaises(ValueError):
            evidence.SuccessEvent.archive_extracted(
                order_id="TRACER1",
                member_count=3,
                total_byte_count=4096,
                run_path_fingerprint="not-hex!!",
            )

    def test_manifest_completed_rejects_unsafe_scalars(self):
        manifest_sha256 = hashlib.sha256(b"manifest").hexdigest()
        event = evidence.SuccessEvent.manifest_completed(
            order_id="TRACER1",
            layer_count=1,
            companion_count=2,
            target_tables=("vmadd_address",),
            manifest_sha256=manifest_sha256,
            run_path_fingerprint="b" * 16,
        )
        self.assertEqual(
            {
                "event": "manifest_completed",
                "order_id": "TRACER1",
                "layer_count": 1,
                "companion_count": 2,
                "target_tables": ["vmadd_address"],
                "manifest_sha256": manifest_sha256,
                "run_path_fingerprint": "b" * 16,
            },
            dict(event),
        )
        with self.assertRaises(ValueError):
            evidence.SuccessEvent.manifest_completed(
                order_id="TRACER1",
                layer_count=1,
                companion_count=2,
                target_tables=("Not-Safe!",),
                manifest_sha256=manifest_sha256,
                run_path_fingerprint="b" * 16,
            )
        with self.assertRaises(ValueError):
            evidence.SuccessEvent.manifest_completed(
                order_id="TRACER1",
                layer_count=1,
                companion_count=2,
                target_tables=("vmadd_address",),
                manifest_sha256="not-a-digest",
                run_path_fingerprint="b" * 16,
            )

    def test_failure_optional_identifiers_are_allowlisted_and_redacted(self):
        failure = evidence.SafeFailure(
            evidence.ReasonCode.DOWNLOAD_EXPIRED_OR_MISSING,
            order_id="OK0VUZ",
            message_fingerprint="0123456789abcdef",
            path_fingerprint="fedcba9876543210",
        )
        payload = self._json_line(evidence.render_failure, failure)
        self.assertEqual(
            {
                "event": "failure",
                "hint": evidence.remediation_hint(
                    evidence.ReasonCode.DOWNLOAD_EXPIRED_OR_MISSING
                ),
                "message_fingerprint": "0123456789abcdef",
                "order_id": "OK0VUZ",
                "path_fingerprint": "fedcba9876543210",
                "reason": "download_expired_or_missing",
                "stage": "download",
            },
            payload,
        )


class ControllerDisclosureTest(unittest.TestCase):
    def setUp(self):
        self.assertIsNotNone(
            evidence,
            "the planned closed evidence module must exist before controller output can pass",
        )

    def test_unexpected_exception_becomes_fixed_internal_failure_without_raw_text(self):
        import read_mailbox

        raw_exception = "bearer-token complete-message-id private-response-body"

        class ExplodingGraph:
            def __init__(self, **kwargs):
                pass

            def iter_metadata(self, cutoff_utc):
                raise RuntimeError(raw_exception)

        with tempfile.TemporaryDirectory() as directory:
            config = read_mailbox.AcquisitionConfig(
                mailbox="automations@vegetationlink.com.au",
                folder="Inbox",
                allowed_senders=("noreply@datashare.maps.vic.gov.au",),
                allowed_order_ids=("OK0VUZ",),
                allowed_hosts=("s3.ap-southeast-2.amazonaws.com",),
                lookback_days=15,
                max_bytes=1024,
                connect_timeout_seconds=10,
                read_timeout_seconds=60,
                progress_interval_seconds=5,
                max_redirects=5,
                fingerprint_hex_chars=16,
                allow_order_id_mismatch=False,
                output_dir=Path(directory) / "artifacts",
                required_authentication_results=("dkim", "dmarc", "compauth"),
                allowed_url_prefixes=("https://s3.ap-southeast-2.amazonaws.com/private/",),
            )
            stderr = io.StringIO()
            with (
                patch.object(read_mailbox, "load_config", return_value=config),
                patch.object(read_mailbox, "GraphMailbox", ExplodingGraph),
                patch.dict(
                    read_mailbox.os.environ,
                    {
                        "O365_AUTH_ID": "private-client-id",
                        "O365_AUTH_SECRET": "private-client-secret",
                        "TENANT_ID": "private-tenant-id",
                    },
                    clear=True,
                ),
                contextlib.redirect_stderr(stderr),
                contextlib.redirect_stdout(io.StringIO()),
            ):
                exit_code = read_mailbox.main(["--config", "ignored.toml"])

        self.assertNotEqual(0, exit_code)
        payload = json.loads(stderr.getvalue())
        self.assertEqual("internal_failure", payload["reason"])
        self.assertEqual("internal", payload["stage"])
        rendered = stderr.getvalue()
        for forbidden in (
            raw_exception,
            "bearer-token",
            "complete-message-id",
            "private-response-body",
            "private-client-id",
            "private-client-secret",
            "private-tenant-id",
            "Traceback",
        ):
            self.assertNotIn(forbidden, rendered)


class ControllerCompositionTest(unittest.TestCase):
    @staticmethod
    def _config(
        output_dir: Path,
        *,
        allowed_senders: tuple[str, ...] = ("noreply@datashare.maps.vic.gov.au",),
        fingerprint_hex_chars: int = 16,
    ):
        import read_mailbox

        return read_mailbox.AcquisitionConfig(
            mailbox="automations@vegetationlink.com.au",
            folder="Inbox",
            allowed_senders=allowed_senders,
            allowed_order_ids=("OK0VUZ",),
            allowed_hosts=("s3.ap-southeast-2.amazonaws.com",),
            lookback_days=15,
            max_bytes=987654,
            connect_timeout_seconds=17,
            read_timeout_seconds=23,
            progress_interval_seconds=29,
            max_redirects=3,
            fingerprint_hex_chars=fingerprint_hex_chars,
            allow_order_id_mismatch=False,
            output_dir=output_dir,
            required_authentication_results=("dkim", "dmarc", "compauth"),
            allowed_url_prefixes=("https://s3.ap-southeast-2.amazonaws.com/private/",),
        )

    @staticmethod
    def _credentials():
        return {
            "O365_AUTH_ID": "private-client-id",
            "O365_AUTH_SECRET": "private-client-secret",
            "TENANT_ID": "private-tenant-id",
        }

    @staticmethod
    def _candidate(message_id: str, received_at: datetime, artifact_url: str):
        from vicmap_acquire.candidates import Candidate

        return Candidate(
            order_id="OK0VUZ",
            received_datetime_utc=received_at,
            graph_message_id=message_id,
            sender="noreply@datashare.maps.vic.gov.au",
            artifact_url=artifact_url,
        )

    def test_authenticated_origin_completes_end_to_end_with_expected_events(self):
        import read_mailbox
        from vicmap_acquire.graph import MessageMetadata

        message_id = "opaque-e2e-message-id"
        artifact_url = (
            "https://s3.ap-southeast-2.amazonaws.com/private/Order_OK0VUZ.zip"
        )
        payload = b"authentic-artifact-bytes"
        metadata = [
            MessageMetadata(
                graph_message_id=message_id,
                received_datetime_utc=datetime(2026, 9, 7, tzinfo=timezone.utc),
                sender="noreply@datashare.maps.vic.gov.au",
                subject="Your DataShare Order OK0VUZ is ready to download",
            )
        ]
        graph = _E2EGraph(metadata, {message_id: _e2e_mime(artifact_url=artifact_url)})
        session = _E2ESession(payload)
        events = []

        with tempfile.TemporaryDirectory() as directory:
            output_dir = Path(directory) / "artifacts"
            config = self._config(output_dir)
            result = read_mailbox.run_acquisition(
                config,
                self._credentials(),
                graph_factory=lambda **kwargs: graph,
                session_factory=lambda: session,
                event_sink=events.append,
            )

        self.assertEqual(len(payload), result.byte_count)
        self.assertEqual(hashlib.sha256(payload).hexdigest(), result.sha256)
        self.assertEqual(
            [
                "candidate_selected",
                "artifact_verified",
                "download_target",
                "artifact_finalized",
            ],
            [event["event"] for event in events],
        )
        self.assertEqual(1, len(session.calls))

    def test_end_to_end_fingerprint_length_is_threaded_through_evidence(self):
        import read_mailbox
        from vicmap_acquire.graph import MessageMetadata

        for length in (8, 16, 64):
            with self.subTest(fingerprint_hex_chars=length):
                message_id = f"opaque-length-{length}-message-id"
                artifact_url = (
                    "https://s3.ap-southeast-2.amazonaws.com/private/Order_OK0VUZ.zip"
                )
                payload = b"authentic-artifact-bytes"
                metadata = [
                    MessageMetadata(
                        graph_message_id=message_id,
                        received_datetime_utc=datetime(2026, 9, 7, tzinfo=timezone.utc),
                        sender="noreply@datashare.maps.vic.gov.au",
                        subject="Your DataShare Order OK0VUZ is ready to download",
                    )
                ]
                graph = _E2EGraph(
                    metadata, {message_id: _e2e_mime(artifact_url=artifact_url)}
                )
                session = _E2ESession(payload)
                events = []

                with tempfile.TemporaryDirectory() as directory:
                    output_dir = Path(directory) / "artifacts"
                    config = self._config(output_dir, fingerprint_hex_chars=length)
                    result = read_mailbox.run_acquisition(
                        config,
                        self._credentials(),
                        graph_factory=lambda **kwargs: graph,
                        session_factory=lambda: session,
                        event_sink=events.append,
                    )

                self.assertEqual(len(payload), result.byte_count)
                by_event = {event["event"]: event for event in events}
                self.assertEqual(
                    length, len(by_event["candidate_selected"]["message_fingerprint"])
                )
                self.assertEqual(
                    length, len(by_event["download_target"]["path_fingerprint"])
                )

    def test_fingerprint_length_outside_bounds_is_rejected_pre_adapter(self):
        import read_mailbox

        for length in (7, 65):
            with self.subTest(fingerprint_hex_chars=length):
                with tempfile.TemporaryDirectory() as directory:
                    config = self._config(
                        Path(directory) / "artifacts", fingerprint_hex_chars=length
                    )
                    graph_factory = Mock()
                    session_factory = Mock()
                    with self.assertRaises(read_mailbox.AcquisitionFailure) as caught:
                        read_mailbox.run_acquisition(
                            config,
                            self._credentials(),
                            graph_factory=graph_factory,
                            session_factory=session_factory,
                        )
                    self.assertEqual("config_invalid", caught.exception.code)
                    graph_factory.assert_not_called()
                    session_factory.assert_not_called()
                    self.assertEqual([], list(Path(directory).iterdir()))

    def test_matching_message_pointing_outside_the_configured_prefix_is_rejected(self):
        import read_mailbox
        from vicmap_acquire.graph import MessageMetadata

        message_id = "opaque-wrong-bucket-message-id"
        artifact_url = "https://s3.ap-southeast-2.amazonaws.com/other/Order_OK0VUZ.zip"
        metadata = [
            MessageMetadata(
                graph_message_id=message_id,
                received_datetime_utc=datetime(2026, 9, 7, tzinfo=timezone.utc),
                sender="noreply@datashare.maps.vic.gov.au",
                subject="Your DataShare Order OK0VUZ is ready to download",
            )
        ]
        graph = _E2EGraph(metadata, {message_id: _e2e_mime(artifact_url=artifact_url)})
        session = _E2ESession()
        events = []

        with tempfile.TemporaryDirectory() as directory:
            output_dir = Path(directory) / "artifacts"
            config = self._config(output_dir)
            with self.assertRaises(read_mailbox.AcquisitionFailure) as caught:
                read_mailbox.run_acquisition(
                    config,
                    self._credentials(),
                    graph_factory=lambda **kwargs: graph,
                    session_factory=lambda: session,
                    event_sink=events.append,
                )
            self.assertFalse(output_dir.exists())

        self.assertEqual("download_url_rejected", caught.exception.code)
        self.assertEqual([], session.calls)
        self.assertEqual("download_url_rejected", events[-1]["reason"])

    def test_unauthenticated_dkim_verdict_is_rejected_before_any_download_contact(self):
        import read_mailbox
        from vicmap_acquire.graph import MessageMetadata

        message_id = "opaque-dkim-fail-message-id"
        artifact_url = "https://s3.ap-southeast-2.amazonaws.com/private/Order_OK0VUZ.zip"
        metadata = [
            MessageMetadata(
                graph_message_id=message_id,
                received_datetime_utc=datetime(2026, 9, 7, tzinfo=timezone.utc),
                sender="noreply@datashare.maps.vic.gov.au",
                subject="Your DataShare Order OK0VUZ is ready to download",
            )
        ]
        graph = _E2EGraph(
            metadata,
            {
                message_id: _e2e_mime(
                    artifact_url=artifact_url,
                    auth_results=(AUTH_RESULTS_DKIM_FAIL,),
                )
            },
        )
        session = _E2ESession()
        events = []

        with tempfile.TemporaryDirectory() as directory:
            output_dir = Path(directory) / "artifacts"
            config = self._config(output_dir)
            with self.assertRaises(read_mailbox.AcquisitionFailure) as caught:
                read_mailbox.run_acquisition(
                    config,
                    self._credentials(),
                    graph_factory=lambda **kwargs: graph,
                    session_factory=lambda: session,
                    event_sink=events.append,
                )

        self.assertEqual("origin_unauthenticated", caught.exception.code)
        self.assertEqual([message_id], graph.mime_requests)
        self.assertEqual([], session.calls)
        self.assertEqual("origin_unauthenticated", events[-1]["reason"])

    def test_injected_passing_header_cannot_rescue_a_genuine_failing_verdict(self):
        import read_mailbox
        from vicmap_acquire.graph import MessageMetadata

        message_id = "opaque-injected-header-message-id"
        artifact_url = "https://s3.ap-southeast-2.amazonaws.com/private/Order_OK0VUZ.zip"
        metadata = [
            MessageMetadata(
                graph_message_id=message_id,
                received_datetime_utc=datetime(2026, 9, 7, tzinfo=timezone.utc),
                sender="noreply@datashare.maps.vic.gov.au",
                subject="Your DataShare Order OK0VUZ is ready to download",
            )
        ]
        graph = _E2EGraph(
            metadata,
            {
                message_id: _e2e_mime(
                    artifact_url=artifact_url,
                    auth_results=(AUTH_RESULTS_PASS, AUTH_RESULTS_DKIM_FAIL),
                )
            },
        )
        session = _E2ESession()
        events = []

        with tempfile.TemporaryDirectory() as directory:
            output_dir = Path(directory) / "artifacts"
            config = self._config(output_dir)
            with self.assertRaises(read_mailbox.AcquisitionFailure) as caught:
                read_mailbox.run_acquisition(
                    config,
                    self._credentials(),
                    graph_factory=lambda **kwargs: graph,
                    session_factory=lambda: session,
                    event_sink=events.append,
                )

        self.assertEqual("origin_unauthenticated", caught.exception.code)
        self.assertEqual([], session.calls)

    def test_from_header_disagreeing_with_graph_metadata_sender_is_rejected(self):
        import read_mailbox
        from vicmap_acquire.graph import MessageMetadata

        message_id = "opaque-sender-mismatch-message-id"
        artifact_url = "https://s3.ap-southeast-2.amazonaws.com/private/Order_OK0VUZ.zip"
        graph_sender = "noreply@datashare.maps.vic.gov.au"
        from_sender = "reports@datashare.maps.vic.gov.au"
        metadata = [
            MessageMetadata(
                graph_message_id=message_id,
                received_datetime_utc=datetime(2026, 9, 7, tzinfo=timezone.utc),
                sender=graph_sender,
                subject="Your DataShare Order OK0VUZ is ready to download",
            )
        ]
        graph = _E2EGraph(
            metadata,
            {
                message_id: _e2e_mime(
                    artifact_url=artifact_url, from_header=from_sender
                )
            },
        )
        session = _E2ESession()
        events = []

        with tempfile.TemporaryDirectory() as directory:
            output_dir = Path(directory) / "artifacts"
            config = self._config(
                output_dir, allowed_senders=(graph_sender, from_sender)
            )
            with self.assertRaises(read_mailbox.AcquisitionFailure) as caught:
                read_mailbox.run_acquisition(
                    config,
                    self._credentials(),
                    graph_factory=lambda **kwargs: graph,
                    session_factory=lambda: session,
                    event_sink=events.append,
                )

        self.assertEqual("origin_unauthenticated", caught.exception.code)
        self.assertEqual([], session.calls)

    def test_controller_passes_complete_policy_to_one_newest_download(self):
        import read_mailbox
        from vicmap_acquire.download import DownloadPolicy, DownloadResult
        from vicmap_acquire.graph import MessageMetadata

        older_id = "older-complete-graph-id"
        newest_id = "newest-complete-graph-id"
        older_url = (
            "https://s3.ap-southeast-2.amazonaws.com/private/older/"
            "Order_OK0VUZ.zip?signature=older-private-query"
        )
        newest_url = (
            "https://s3.ap-southeast-2.amazonaws.com/private/newest/"
            "Order_OK0VUZ.zip?signature=newest-private-query"
        )
        older_at = datetime(2026, 9, 7, 1, tzinfo=timezone.utc)
        newest_at = datetime(2026, 9, 7, 2, tzinfo=timezone.utc)
        metadata = [
            MessageMetadata(older_id, older_at, "ignored@example.test", "ignored"),
            MessageMetadata(newest_id, newest_at, "ignored@example.test", "ignored"),
        ]

        class Graph:
            def __init__(self, **kwargs):
                pass

            def iter_metadata(self, cutoff_utc):
                return iter(metadata)

            def get_mime_content(self, graph_message_id):
                raise AssertionError("recognition is isolated by this controller test")

        with tempfile.TemporaryDirectory() as directory:
            output_dir = Path(directory) / "artifacts"
            # download_artifact is fully mocked below (no real file write), but
            # 02-02's run_acquisition now writes a provenance sidecar beside the
            # published artifact after download_artifact returns, so the
            # directory must exist for that write to land.
            output_dir.mkdir(parents=True, exist_ok=True)
            config = self._config(output_dir)
            final_path = output_dir / "Order_OK0VUZ.zip"
            result = DownloadResult(
                path=final_path,
                byte_count=13,
                sha256=hashlib.sha256(b"archive bytes").hexdigest(),
                approved_hostname="s3.ap-southeast-2.amazonaws.com",
                path_fingerprint="0123456789abcdef",
            )
            with (
                patch.object(
                    read_mailbox,
                    "recognize_candidate",
                    side_effect=(
                        self._candidate(older_id, older_at, older_url),
                        self._candidate(newest_id, newest_at, newest_url),
                    ),
                ),
                patch.object(
                    read_mailbox, "download_artifact", return_value=result
                ) as downloader,
            ):
                actual = read_mailbox.run_acquisition(
                    config,
                    self._credentials(),
                    graph_factory=Graph,
                    session_factory=lambda: object(),
                    event_sink=lambda event: None,
                )

        self.assertEqual(result, actual)
        downloader.assert_called_once()
        args, kwargs = downloader.call_args
        self.assertEqual((newest_url,), args)
        self.assertIsInstance(
            kwargs.get("policy"),
            DownloadPolicy,
            "the final controller must pass the complete configured DownloadPolicy",
        )
        policy = kwargs["policy"]
        self.assertEqual(987654, policy.max_bytes)
        self.assertEqual(17, policy.connect_timeout_seconds)
        self.assertEqual(23, policy.stalled_read_timeout_seconds)
        self.assertEqual(29, policy.progress_interval_seconds)
        self.assertEqual(3, policy.max_redirects)
        self.assertEqual(16, policy.fingerprint_hex_length)
        self.assertEqual(final_path, kwargs["final_path"])
        self.assertNotIn("session", kwargs)

    def test_empty_complete_scan_fails_candidate_stage_without_download(self):
        import read_mailbox

        class EmptyGraph:
            def __init__(self, **kwargs):
                pass

            def iter_metadata(self, cutoff_utc):
                return iter(())

        events = []
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(read_mailbox, "download_artifact") as downloader:
                with self.assertRaises(read_mailbox.AcquisitionFailure) as caught:
                    read_mailbox.run_acquisition(
                        self._config(Path(directory) / "artifacts"),
                        self._credentials(),
                        graph_factory=EmptyGraph,
                        event_sink=events.append,
                    )

        self.assertEqual("candidate_none", caught.exception.code)
        downloader.assert_not_called()
        self.assertEqual("candidate", events[-1]["stage"])
        self.assertEqual("candidate_none", events[-1]["reason"])

    def test_expired_newest_download_stops_after_one_attempt_without_fallback(self):
        import read_mailbox
        from vicmap_acquire.download import DownloadExpiredOrMissing
        from vicmap_acquire.graph import MessageMetadata

        older_id = "older-complete-graph-id"
        newest_id = "newest-complete-graph-id"
        older_url = "https://s3.ap-southeast-2.amazonaws.com/a/Order_OK0VUZ.zip"
        newest_url = "https://s3.ap-southeast-2.amazonaws.com/b/Order_OK0VUZ.zip"
        older_at = datetime(2026, 9, 7, 1, tzinfo=timezone.utc)
        newest_at = datetime(2026, 9, 7, 2, tzinfo=timezone.utc)
        metadata = [
            MessageMetadata(older_id, older_at, "ignored@example.test", "ignored"),
            MessageMetadata(newest_id, newest_at, "ignored@example.test", "ignored"),
        ]

        class Graph:
            def __init__(self, **kwargs):
                pass

            def iter_metadata(self, cutoff_utc):
                return iter(metadata)

        events = []
        with tempfile.TemporaryDirectory() as directory:
            with (
                patch.object(
                    read_mailbox,
                    "recognize_candidate",
                    side_effect=(
                        self._candidate(older_id, older_at, older_url),
                        self._candidate(newest_id, newest_at, newest_url),
                    ),
                ),
                patch.object(
                    read_mailbox,
                    "download_artifact",
                    side_effect=DownloadExpiredOrMissing(),
                ) as downloader,
            ):
                with self.assertRaises(read_mailbox.AcquisitionFailure) as caught:
                    read_mailbox.run_acquisition(
                        self._config(Path(directory) / "artifacts"),
                        self._credentials(),
                        graph_factory=Graph,
                        event_sink=events.append,
                    )

        self.assertEqual("download_expired_or_missing", caught.exception.code)
        downloader.assert_called_once()
        self.assertEqual(newest_url, downloader.call_args.args[0])
        self.assertEqual("download", events[-1]["stage"])
        self.assertEqual("download_expired_or_missing", events[-1]["reason"])


class ControllerPolicyContractTest(unittest.TestCase):
    """Closes verification gap G-02: one complete policy validator.

    Every case here must be rejected identically -- same ``config_invalid``
    code, zero adapter calls, zero filesystem writes -- whether the malformed
    policy arrives through the TOML loader or a directly constructed
    ``AcquisitionConfig`` passed straight to ``run_acquisition``.
    """

    def test_malformed_policy_is_rejected_identically_by_both_entry_points(self):
        import read_mailbox

        for label, (overrides, output_value) in _POLICY_MALFORMED_CASES.items():
            resolved_output_value = "artifacts" if output_value is None else output_value

            with self.subTest(entry_point="load_config", label=label):
                with tempfile.TemporaryDirectory() as directory:
                    kwargs = _policy_kwargs(Path(directory), **overrides)
                    toml_text = _render_policy_toml(kwargs, resolved_output_value)
                    policy_path = Path(directory) / "policy.toml"
                    policy_path.write_text(toml_text, encoding="utf-8")

                    with self.assertRaises(read_mailbox.AcquisitionFailure) as caught:
                        read_mailbox.load_config(policy_path)
                    self.assertEqual("config_invalid", caught.exception.code)
                    self.assertEqual(
                        [policy_path],
                        list(Path(directory).iterdir()),
                        "malformed policy must create no directory or file",
                    )

            with self.subTest(entry_point="run_acquisition", label=label):
                with tempfile.TemporaryDirectory() as directory:
                    output_dir = Path(directory) / resolved_output_value
                    kwargs = _policy_kwargs(output_dir, **overrides)
                    config = read_mailbox.AcquisitionConfig(**kwargs)
                    graph_factory = Mock()
                    session_factory = Mock()

                    with self.assertRaises(read_mailbox.AcquisitionFailure) as caught:
                        read_mailbox.run_acquisition(
                            config,
                            {
                                "O365_AUTH_ID": "private-client-id",
                                "O365_AUTH_SECRET": "private-client-secret",
                                "TENANT_ID": "private-tenant-id",
                            },
                            graph_factory=graph_factory,
                            session_factory=session_factory,
                        )
                    self.assertEqual("config_invalid", caught.exception.code)
                    graph_factory.assert_not_called()
                    session_factory.assert_not_called()
                    self.assertEqual(
                        [],
                        list(Path(directory).iterdir()),
                        "malformed policy must create no directory or file",
                    )

    def test_single_element_allowlists_are_valid(self):
        import read_mailbox

        with tempfile.TemporaryDirectory() as directory:
            config = read_mailbox.AcquisitionConfig(
                **_policy_kwargs(Path(directory) / "artifacts")
            )
            read_mailbox.validate_acquisition_policy(config)  # must not raise
            self.assertEqual(1, len(config.allowed_senders))
            self.assertEqual(1, len(config.allowed_order_ids))
            self.assertEqual(1, len(config.allowed_hosts))
            self.assertEqual(1, len(config.allowed_url_prefixes))

    def test_nfc_equivalent_but_code_point_different_senders_are_both_accepted(self):
        import read_mailbox

        composed = "user-caf\u00e9@example.test"
        decomposed = "user-cafe\u0301@example.test"
        self.assertNotEqual(composed, decomposed)
        self.assertEqual(
            unicodedata.normalize("NFC", composed),
            unicodedata.normalize("NFC", decomposed),
        )

        with tempfile.TemporaryDirectory() as directory:
            config = read_mailbox.AcquisitionConfig(
                **_policy_kwargs(
                    Path(directory) / "artifacts",
                    allowed_senders=(composed, decomposed),
                )
            )
            read_mailbox.validate_acquisition_policy(config)  # must not raise

    def test_ascii_case_variant_sender_is_treated_as_a_duplicate(self):
        import read_mailbox

        with tempfile.TemporaryDirectory() as directory:
            config = read_mailbox.AcquisitionConfig(
                **_policy_kwargs(
                    Path(directory) / "artifacts",
                    allowed_senders=(
                        "Noreply@Datashare.Maps.Vic.Gov.Au",
                        "noreply@datashare.maps.vic.gov.au",
                    ),
                )
            )
            with self.assertRaises(read_mailbox.AcquisitionFailure) as caught:
                read_mailbox.validate_acquisition_policy(config)
        self.assertEqual("config_invalid", caught.exception.code)


class ControllerCredentialContractTest(unittest.TestCase):
    def test_missing_blank_and_non_string_credentials_are_rejected_pre_adapter(self):
        import read_mailbox

        valid_credentials = {
            "O365_AUTH_ID": "private-client-id",
            "O365_AUTH_SECRET": "private-client-secret",
            "TENANT_ID": "private-tenant-id",
        }
        malformed_values = ("", "   ", None, 12345)
        for name in ("O365_AUTH_ID", "O365_AUTH_SECRET", "TENANT_ID"):
            for malformed in malformed_values:
                with self.subTest(name=name, malformed=repr(malformed)):
                    credentials = dict(valid_credentials)
                    credentials[name] = malformed
                    graph_factory = Mock()
                    session_factory = Mock()
                    with tempfile.TemporaryDirectory() as directory:
                        config = ControllerCompositionTest._config(
                            Path(directory) / "artifacts"
                        )
                        with self.assertRaises(read_mailbox.AcquisitionFailure) as caught:
                            read_mailbox.run_acquisition(
                                config,
                                credentials,
                                graph_factory=graph_factory,
                                session_factory=session_factory,
                            )
                    self.assertEqual("config_invalid", caught.exception.code)
                    graph_factory.assert_not_called()
                    session_factory.assert_not_called()

            with self.subTest(name=name, malformed="missing key"):
                credentials = dict(valid_credentials)
                del credentials[name]
                graph_factory = Mock()
                session_factory = Mock()
                with tempfile.TemporaryDirectory() as directory:
                    config = ControllerCompositionTest._config(
                        Path(directory) / "artifacts"
                    )
                    with self.assertRaises(read_mailbox.AcquisitionFailure) as caught:
                        read_mailbox.run_acquisition(
                            config,
                            credentials,
                            graph_factory=graph_factory,
                            session_factory=session_factory,
                        )
                self.assertEqual("config_invalid", caught.exception.code)
                graph_factory.assert_not_called()
                session_factory.assert_not_called()


class ControllerSinkFailureTest(unittest.TestCase):
    """Closes verification gap G-05: evidence delivery cannot leak into control flow.

    Whatever the caller-supplied sink does, ``run_acquisition`` and ``main``
    must always end in the closed vocabulary and a non-zero result -- never
    a raw exception, never a sink invoked twice for the same failure.
    """

    def test_emit_once_exposes_emit_and_emit_failure(self):
        import read_mailbox

        self.assertTrue(hasattr(read_mailbox, "_EmitOnce"))
        self.assertTrue(callable(getattr(read_mailbox._EmitOnce, "emit", None)))
        self.assertTrue(
            callable(getattr(read_mailbox._EmitOnce, "emit_failure", None))
        )

    def test_emit_once_swallows_sink_faults_for_any_event_without_retry(self):
        import read_mailbox

        calls = []

        def raising_sink(event):
            calls.append(event)
            raise RuntimeError("guard-swallow-private-marker")

        guard = read_mailbox._EmitOnce(raising_sink)
        self.assertFalse(guard.failed)

        guard.emit({"event": "download_progress", "byte_count": 1})
        self.assertTrue(guard.failed)
        self.assertEqual(1, len(calls))

        # The guard must never retry a sink that has already failed.
        guard.emit({"event": "download_progress", "byte_count": 2})
        self.assertEqual(1, len(calls))

    def test_sink_failing_on_candidate_selected_yields_internal_failure(self):
        import read_mailbox
        from vicmap_acquire.graph import MessageMetadata

        marker = "candidate-sink-private-marker"
        message_id = "opaque-sink-candidate-message-id"
        artifact_url = (
            "https://s3.ap-southeast-2.amazonaws.com/private/Order_OK0VUZ.zip"
        )
        metadata = [
            MessageMetadata(
                graph_message_id=message_id,
                received_datetime_utc=datetime(2026, 9, 7, tzinfo=timezone.utc),
                sender="noreply@datashare.maps.vic.gov.au",
                subject="Your DataShare Order OK0VUZ is ready to download",
            )
        ]
        graph = _E2EGraph(metadata, {message_id: _e2e_mime(artifact_url=artifact_url)})
        session = _E2ESession()

        def failing_sink(event):
            if event["event"] == "candidate_selected":
                raise RuntimeError(marker)

        with tempfile.TemporaryDirectory() as directory:
            config = ControllerCompositionTest._config(Path(directory) / "artifacts")
            with self.assertRaises(read_mailbox.AcquisitionFailure) as caught:
                read_mailbox.run_acquisition(
                    config,
                    ControllerCompositionTest._credentials(),
                    graph_factory=lambda **kwargs: graph,
                    session_factory=lambda: session,
                    event_sink=failing_sink,
                )

        self.assertEqual("internal_failure", caught.exception.code)
        self.assertNotIn(marker, str(caught.exception))
        self.assertNotIn(marker, repr(caught.exception.failure))

    def test_sink_failing_on_progress_completes_transfer_then_fails_closed(self):
        import read_mailbox
        from vicmap_acquire.download import DownloadResult
        from vicmap_acquire.graph import MessageMetadata

        message_id = "opaque-sink-progress-message-id"
        artifact_url = (
            "https://s3.ap-southeast-2.amazonaws.com/private/Order_OK0VUZ.zip"
        )
        metadata = [
            MessageMetadata(
                graph_message_id=message_id,
                received_datetime_utc=datetime(2026, 9, 7, tzinfo=timezone.utc),
                sender="noreply@datashare.maps.vic.gov.au",
                subject="Your DataShare Order OK0VUZ is ready to download",
            )
        ]
        graph = _E2EGraph(metadata, {message_id: _e2e_mime(artifact_url=artifact_url)})
        events_seen = []

        def failing_on_progress_sink(event):
            events_seen.append(event["event"])
            if event["event"] == "download_progress":
                raise RuntimeError("progress-sink-private-marker")

        def fake_download_artifact(url, final_path, policy, session_factory, progress_sink):
            # Simulate a real transfer that emits one progress tick, then
            # completes and publishes the artifact -- proving that a guarded
            # progress-sink fault no longer aborts the transfer.
            progress_sink({"byte_count": 5})
            final_path.parent.mkdir(parents=True, exist_ok=True)
            final_path.write_bytes(b"authentic-artifact-bytes")
            return DownloadResult(
                path=final_path,
                byte_count=25,
                sha256=hashlib.sha256(b"authentic-artifact-bytes").hexdigest(),
                approved_hostname="s3.ap-southeast-2.amazonaws.com",
                path_fingerprint="0123456789abcdef",
            )

        with tempfile.TemporaryDirectory() as directory:
            output_dir = Path(directory) / "artifacts"
            config = ControllerCompositionTest._config(output_dir)
            with patch.object(
                read_mailbox, "download_artifact", side_effect=fake_download_artifact
            ):
                with self.assertRaises(read_mailbox.AcquisitionFailure) as caught:
                    read_mailbox.run_acquisition(
                        config,
                        ControllerCompositionTest._credentials(),
                        graph_factory=lambda **kwargs: graph,
                        session_factory=lambda: object(),
                        event_sink=failing_on_progress_sink,
                    )
            final_path = output_dir / "Order_OK0VUZ.zip"
            self.assertTrue(
                final_path.exists(), "the completed transfer must not be undone"
            )

        self.assertEqual("internal_failure", caught.exception.code)
        self.assertEqual(["candidate_selected", "download_progress"], events_seen)

    def test_sink_failing_on_a_late_success_event_does_not_delete_the_artifact(self):
        import read_mailbox
        from vicmap_acquire.graph import MessageMetadata

        for failing_event in ("download_target", "artifact_finalized"):
            with self.subTest(failing_event=failing_event):
                message_id = f"opaque-sink-{failing_event}-message-id"
                artifact_url = (
                    "https://s3.ap-southeast-2.amazonaws.com/private/Order_OK0VUZ.zip"
                )
                payload = b"authentic-artifact-bytes"
                metadata = [
                    MessageMetadata(
                        graph_message_id=message_id,
                        received_datetime_utc=datetime(2026, 9, 7, tzinfo=timezone.utc),
                        sender="noreply@datashare.maps.vic.gov.au",
                        subject="Your DataShare Order OK0VUZ is ready to download",
                    )
                ]
                graph = _E2EGraph(
                    metadata, {message_id: _e2e_mime(artifact_url=artifact_url)}
                )
                session = _E2ESession(payload)

                def failing_sink(event, failing_event=failing_event):
                    if event["event"] == failing_event:
                        raise RuntimeError(f"{failing_event}-sink-private-marker")

                with tempfile.TemporaryDirectory() as directory:
                    output_dir = Path(directory) / "artifacts"
                    config = ControllerCompositionTest._config(output_dir)
                    with self.assertRaises(read_mailbox.AcquisitionFailure) as caught:
                        read_mailbox.run_acquisition(
                            config,
                            ControllerCompositionTest._credentials(),
                            graph_factory=lambda **kwargs: graph,
                            session_factory=lambda: session,
                            event_sink=failing_sink,
                        )
                    final_path = output_dir / "Order_OK0VUZ.zip"
                    self.assertTrue(final_path.exists())
                    self.assertEqual(payload, final_path.read_bytes())

                self.assertEqual("internal_failure", caught.exception.code)

    def test_sink_failing_on_the_failure_event_preserves_the_original_reason(self):
        import read_mailbox

        class EmptyGraph:
            def __init__(self, **kwargs):
                pass

            def iter_metadata(self, cutoff_utc):
                return iter(())

        calls = []

        def failing_only_on_failure(event):
            calls.append(event["event"])
            if event["event"] == "failure":
                raise RuntimeError("failure-sink-private-marker")

        with tempfile.TemporaryDirectory() as directory:
            config = ControllerCompositionTest._config(Path(directory) / "artifacts")
            with self.assertRaises(read_mailbox.AcquisitionFailure) as caught:
                read_mailbox.run_acquisition(
                    config,
                    ControllerCompositionTest._credentials(),
                    graph_factory=EmptyGraph,
                    event_sink=failing_only_on_failure,
                )

        self.assertEqual("candidate_none", caught.exception.code)
        self.assertEqual(["failure"], calls)

    def test_counting_sink_receives_at_most_one_failure_event(self):
        import read_mailbox

        class EmptyGraph:
            def __init__(self, **kwargs):
                pass

            def iter_metadata(self, cutoff_utc):
                return iter(())

        failure_count = 0

        def counting_sink(event):
            nonlocal failure_count
            if event["event"] == "failure":
                failure_count += 1
            raise RuntimeError("counting-sink-private-marker")

        with tempfile.TemporaryDirectory() as directory:
            config = ControllerCompositionTest._config(Path(directory) / "artifacts")
            with self.assertRaises(read_mailbox.AcquisitionFailure):
                read_mailbox.run_acquisition(
                    config,
                    ControllerCompositionTest._credentials(),
                    graph_factory=EmptyGraph,
                    event_sink=counting_sink,
                )

        self.assertLessEqual(failure_count, 1)

    def test_sink_failing_on_every_call_still_returns_a_clean_cli_result(self):
        import read_mailbox

        class EmptyGraph:
            def __init__(self, **kwargs):
                pass

            def iter_metadata(self, cutoff_utc):
                return iter(())

        marker = "always-failing-sink-private-marker"

        def always_failing(event):
            raise RuntimeError(marker)

        with tempfile.TemporaryDirectory() as directory:
            config = ControllerCompositionTest._config(Path(directory) / "artifacts")
            stdout = io.StringIO()
            stderr = io.StringIO()
            with (
                patch.object(read_mailbox, "load_config", return_value=config),
                patch.object(read_mailbox, "GraphMailbox", EmptyGraph),
                patch.dict(
                    read_mailbox.os.environ,
                    {
                        "O365_AUTH_ID": "private-client-id",
                        "O365_AUTH_SECRET": "private-client-secret",
                        "TENANT_ID": "private-tenant-id",
                    },
                    clear=True,
                ),
                patch.object(read_mailbox, "render_success", always_failing),
                patch.object(read_mailbox, "render_progress", always_failing),
                patch.object(read_mailbox, "render_failure", always_failing),
                contextlib.redirect_stdout(stdout),
                contextlib.redirect_stderr(stderr),
            ):
                exit_code = read_mailbox.main(["--config", "ignored.toml"])

        self.assertNotEqual(0, exit_code)
        rendered = stdout.getvalue() + stderr.getvalue()
        self.assertNotIn(marker, rendered)
        self.assertNotIn("Traceback", rendered)

    def test_main_survives_a_render_failure_fault_reporting_an_unreported_failure(self):
        import read_mailbox

        marker = "main-render-failure-private-marker"

        def exploding_render_failure(event):
            raise RuntimeError(marker)

        with tempfile.TemporaryDirectory() as directory:
            policy_path = Path(directory) / "policy.toml"
            policy_path.write_text("not valid toml [[[", encoding="utf-8")
            stdout = io.StringIO()
            stderr = io.StringIO()
            with (
                patch.object(read_mailbox, "render_failure", exploding_render_failure),
                contextlib.redirect_stdout(stdout),
                contextlib.redirect_stderr(stderr),
            ):
                exit_code = read_mailbox.main(["--config", str(policy_path)])

        self.assertEqual(1, exit_code)
        rendered = stdout.getvalue() + stderr.getvalue()
        self.assertNotIn(marker, rendered)
        self.assertNotIn("Traceback", rendered)


class Phase3VocabularyTest(unittest.TestCase):
    def test_phase_3_reason_codes_extend_the_closed_vocabulary(self):
        expected_additions = {
            "manifest_unreadable": "manifest",
            "manifest_digest_mismatch": "manifest",
            "db_connection_failed": "db_preflight",
            "db_postgis_unavailable": "db_preflight",
            "db_target_srid_unresolved": "db_preflight",
            "db_privilege_denied": "db_preflight",
            "db_load_failed": "db_load",
            "db_row_count_mismatch": "db_validation",
            "db_srid_mismatch": "db_validation",
            "db_geometry_type_mismatch": "db_validation",
            "db_geometry_repair_changed_type": "db_validation",
            "db_geometry_repair_incomplete": "db_validation",
            "db_staging_ddl_failed": "db_staging_ddl",
        }
        vocabulary = evidence.reason_stage_vocabulary()
        for reason, stage in expected_additions.items():
            with self.subTest(reason=reason):
                self.assertEqual(stage, vocabulary.get(reason))
        self.assertEqual(len(expected_additions), 13)
        self.assertLessEqual(set(expected_additions), set(vocabulary))

    def test_every_reason_code_has_a_failure_policy_entry(self):
        for reason in evidence.ReasonCode:
            with self.subTest(reason=reason.value):
                evidence.SafeFailure(reason)  # must not raise KeyError


class Phase4VocabularyTest(unittest.TestCase):
    """04-01: the Phase 4 evidence vocabulary extension (EVID-01/EVID-02).

    Mirrors Phase3VocabularyTest's shape -- a subset check against the
    closed reason/stage mapping, plus the generic "every reason constructs
    a SafeFailure" and "vocabulary stays total" guarantees already proven
    by EvidenceContractTest's exact-equality test.
    """

    def test_db_publish_stage_and_pub_promotion_failed_reason(self):
        self.assertEqual("db_publish", evidence.Stage.DB_PUBLISH.value)
        self.assertEqual(
            "pub_promotion_failed", evidence.ReasonCode.PUB_PROMOTION_FAILED.value
        )
        stage, hint = evidence._FAILURE_POLICY[evidence.ReasonCode.PUB_PROMOTION_FAILED]
        self.assertIs(evidence.Stage.DB_PUBLISH, stage)
        self.assertEqual("review_the_named_publish_boundary_and_retry", hint)

        stream = io.StringIO()
        evidence.render_failure(
            evidence.SafeFailure(evidence.ReasonCode.PUB_PROMOTION_FAILED),
            stream=stream,
        )
        rendered = stream.getvalue()
        self.assertEqual(1, rendered.count("\n"))
        payload = json.loads(rendered)
        self.assertEqual(
            {
                "event": "failure",
                "stage": "db_publish",
                "reason": "pub_promotion_failed",
                "hint": "review_the_named_publish_boundary_and_retry",
            },
            payload,
        )

    def test_reason_stage_vocabulary_stays_total_after_the_extension(self):
        vocabulary = evidence.reason_stage_vocabulary()
        for reason in evidence.ReasonCode:
            with self.subTest(reason=reason.value):
                self.assertIn(reason.value, vocabulary)

    def test_phase_4_reason_codes_extend_the_closed_vocabulary(self):
        expected_additions = {
            "pub_promotion_failed": "db_publish",
            "db_audit_privilege_denied": "db_audit",
            "db_audit_record_failed": "db_audit",
            "pub_validation_missing": "db_audit",
            "reader_role_unavailable": "db_reader_verify",
            "reader_verification_failed": "db_reader_verify",
            "reader_write_not_denied": "db_reader_verify",
        }
        vocabulary = evidence.reason_stage_vocabulary()
        for reason, stage in expected_additions.items():
            with self.subTest(reason=reason):
                self.assertEqual(stage, vocabulary.get(reason))
        self.assertEqual(len(expected_additions), 7)
        self.assertLessEqual(set(expected_additions), set(vocabulary))

    def test_every_stage_is_reachable_from_at_least_one_reason(self):
        used_stages = {stage.value for stage, _ in evidence._FAILURE_POLICY.values()}
        self.assertEqual({stage.value for stage in evidence.Stage}, used_stages)

    def test_safe_failure_constructs_for_every_new_reason(self):
        for reason in (
            evidence.ReasonCode.DB_AUDIT_PRIVILEGE_DENIED,
            evidence.ReasonCode.DB_AUDIT_RECORD_FAILED,
            evidence.ReasonCode.PUB_VALIDATION_MISSING,
            evidence.ReasonCode.PUB_PROMOTION_FAILED,
            evidence.ReasonCode.READER_ROLE_UNAVAILABLE,
            evidence.ReasonCode.READER_VERIFICATION_FAILED,
            evidence.ReasonCode.READER_WRITE_NOT_DENIED,
        ):
            with self.subTest(reason=reason.value):
                evidence.SafeFailure(reason)  # must not raise KeyError

    def test_reader_write_not_denied_hint_is_the_urgent_revoke_hint(self):
        hint = evidence.remediation_hint(evidence.ReasonCode.READER_WRITE_NOT_DENIED)
        self.assertIn("revoke", hint)
        self.assertNotIn("retry", hint)
        self.assertNotIn("review", hint)

        other_reader_verify_hints = (
            evidence.remediation_hint(evidence.ReasonCode.READER_ROLE_UNAVAILABLE),
            evidence.remediation_hint(evidence.ReasonCode.READER_VERIFICATION_FAILED),
        )
        for other_hint in other_reader_verify_hints:
            with self.subTest(hint=other_hint):
                self.assertNotEqual(hint, other_hint)


class Phase051VocabularyTest(unittest.TestCase):
    """05.1-01: the resume-path evidence vocabulary extension (D-87/D-90/
    D-91). Mirrors Phase4VocabularyTest's shape -- a subset check against
    the closed reason/stage mapping, plus the new Stage member and event
    classmethod this plan adds."""

    def test_05_1_reason_codes_extend_the_closed_vocabulary(self):
        expected_additions = {
            "pub_generation_superseded": "db_publish",
            "pub_generation_ambiguous": "db_publish",
            "db_audit_read_failed": "db_audit",
            "pub_summary_failed": "publication_summary",
        }
        vocabulary = evidence.reason_stage_vocabulary()
        for reason, stage in expected_additions.items():
            with self.subTest(reason=reason):
                self.assertEqual(stage, vocabulary.get(reason))
        self.assertEqual(4, len(expected_additions))
        self.assertLessEqual(set(expected_additions), set(vocabulary))

    def test_every_stage_is_reachable_from_at_least_one_reason(self):
        used_stages = {stage.value for stage, _ in evidence._FAILURE_POLICY.values()}
        self.assertEqual({stage.value for stage in evidence.Stage}, used_stages)

    def test_publication_summary_stage_value(self):
        self.assertEqual(
            "publication_summary", evidence.Stage.PUBLICATION_SUMMARY.value
        )

    def test_totals_are_24_stages_and_97_reasons(self):
        self.assertEqual(24, len(list(evidence.Stage)))
        self.assertEqual(97, len(list(evidence.ReasonCode)))

    def test_each_new_reason_renders_exactly_event_stage_reason_hint(self):
        for reason in (
            evidence.ReasonCode.PUB_GENERATION_SUPERSEDED,
            evidence.ReasonCode.PUB_GENERATION_AMBIGUOUS,
            evidence.ReasonCode.DB_AUDIT_READ_FAILED,
            evidence.ReasonCode.PUB_SUMMARY_FAILED,
        ):
            with self.subTest(reason=reason.value):
                stream = io.StringIO()
                evidence.render_failure(evidence.SafeFailure(reason), stream=stream)
                payload = json.loads(stream.getvalue())
                self.assertEqual({"event", "stage", "reason", "hint"}, set(payload))

    def test_superseded_and_ambiguous_hints_differ_but_both_stage_a_fresh_run(self):
        superseded_hint = evidence.remediation_hint(
            evidence.ReasonCode.PUB_GENERATION_SUPERSEDED
        )
        ambiguous_hint = evidence.remediation_hint(
            evidence.ReasonCode.PUB_GENERATION_AMBIGUOUS
        )
        self.assertNotEqual(superseded_hint, ambiguous_hint)
        self.assertTrue(superseded_hint.endswith("stage_a_fresh_run"))
        self.assertTrue(ambiguous_hint.endswith("stage_a_fresh_run"))


class Phase07VocabularyTest(unittest.TestCase):
    """07-03: the replace-guard and adoption vocabulary (D-118, D-121, D-123,
    D-125). Mirrors Phase06VocabularyTest's shape."""

    NEW_REASONS = {
        "pub_target_unowned": (
            "db_publish",
            "adopt_the_live_table_with_adopt_tables_then_republish",
        ),
        "pub_target_owned_by_other_order": (
            "db_publish",
            "resolve_target_table_ownership_before_publishing",
        ),
        "adopt_not_interactive": (
            "configuration",
            "run_adopt_tables_from_an_interactive_terminal",
        ),
        "adopt_target_changed": (
            "db_audit",
            "rerun_adopt_tables_to_review_the_current_state",
        ),
        "adopt_geometry_unconstrained": (
            "db_audit",
            "constrain_the_geometry_column_srid_then_rerun_adopt_tables",
        ),
        "pub_target_not_a_table": (
            "db_publish",
            "resolve_the_non_table_relation_holding_the_target_name",
        ),
    }

    def _rendered(self, event):
        stream = io.StringIO()
        evidence.render_failure(event, stream=stream)
        return json.loads(stream.getvalue())

    def test_phase_7_reason_codes_extend_the_closed_vocabulary(self):
        vocabulary = evidence.reason_stage_vocabulary()
        for reason, (stage, _hint) in self.NEW_REASONS.items():
            with self.subTest(reason=reason):
                self.assertEqual(stage, vocabulary.get(reason))
        self.assertLessEqual(set(self.NEW_REASONS), set(vocabulary))

    def test_every_stage_is_reachable_and_the_vocabulary_is_total(self):
        used_stages = {stage.value for stage, _ in evidence._FAILURE_POLICY.values()}
        self.assertEqual({stage.value for stage in evidence.Stage}, used_stages)
        self.assertEqual(
            {reason for reason in evidence.ReasonCode}, set(evidence._FAILURE_POLICY)
        )

    def test_each_new_reason_renders_exactly_event_stage_reason_hint(self):
        for reason, (stage, hint) in self.NEW_REASONS.items():
            with self.subTest(reason=reason):
                self.assertRegex(hint, r"^[a-z0-9_]+$")
                self.assertEqual(
                    {"event": "failure", "hint": hint, "reason": reason, "stage": stage},
                    self._rendered(evidence.SafeFailure(evidence.ReasonCode(reason))),
                )

    def test_totals_are_24_stages_and_97_reasons(self):
        self.assertEqual(24, len(list(evidence.Stage)))
        self.assertEqual(97, len(list(evidence.ReasonCode)))

    def test_safe_failure_names_the_table_and_its_owner(self):
        payload = self._rendered(
            evidence.SafeFailure(
                evidence.ReasonCode.PUB_TARGET_OWNED_BY_OTHER_ORDER,
                order_id="AAA111",
                target_table="vmadd_address",
                owner_order_id="BBB222",
            )
        )
        self.assertEqual(
            {
                "event": "failure",
                "hint": "resolve_target_table_ownership_before_publishing",
                "reason": "pub_target_owned_by_other_order",
                "stage": "db_publish",
                "order_id": "AAA111",
                "target_table": "vmadd_address",
                "owner_order_id": "BBB222",
            },
            payload,
        )

    def test_safe_failure_fields_are_optional_and_independent(self):
        payload = self._rendered(
            evidence.SafeFailure(
                evidence.ReasonCode.PUB_TARGET_UNOWNED, target_table="vmadd_address"
            )
        )
        self.assertEqual("vmadd_address", payload["target_table"])
        self.assertNotIn("owner_order_id", payload)
        payload = self._rendered(
            evidence.SafeFailure(
                evidence.ReasonCode.ADOPT_TARGET_CHANGED, owner_order_id="OK0VUZ"
            )
        )
        self.assertEqual("OK0VUZ", payload["owner_order_id"])
        self.assertNotIn("target_table", payload)

    def test_safe_failure_rejects_unsafe_table_and_owner(self):
        for kwargs in (
            {"owner_order_id": "bad id"},
            {"owner_order_id": ""},
            {"owner_order_id": "AB\n"},
            {"target_table": "Bad"},
            {"target_table": "a/b"},
            {"target_table": ""},
        ):
            with self.subTest(kwargs=kwargs):
                with self.assertRaises(ValueError):
                    evidence.SafeFailure(
                        evidence.ReasonCode.PUB_TARGET_UNOWNED, **kwargs
                    )

    def _adopted(self, **overrides):
        fields = dict(
            target_table="vmadd_address",
            order_id="OK0VUZ",
            table_oid=1560522,
            row_count=4222035,
        )
        fields.update(overrides)
        return evidence.SuccessEvent.table_adopted(**fields)

    def test_table_adopted_renders_exactly_the_documented_keys(self):
        stream = io.StringIO()
        evidence.render_success(self._adopted(), stream=stream)
        self.assertEqual(
            {
                "event": "table_adopted",
                "target_table": "vmadd_address",
                "order_id": "OK0VUZ",
                "table_oid": 1560522,
                "row_count": 4222035,
            },
            json.loads(stream.getvalue()),
        )
        self.assertEqual(1, stream.getvalue().count("\n"))

    def test_table_adopted_accepts_a_zero_row_count(self):
        self.assertEqual(0, dict(self._adopted(row_count=0))["row_count"])

    def test_table_adopted_rejects_unsafe_scalars(self):
        for overrides in (
            {"table_oid": 0},
            {"table_oid": -1},
            {"table_oid": True},
            {"table_oid": "1560522"},
            {"table_oid": None},
            {"row_count": -1},
            {"row_count": True},
            {"target_table": "Bad"},
            {"order_id": "bad id"},
        ):
            with self.subTest(overrides=overrides):
                with self.assertRaises(ValueError):
                    self._adopted(**overrides)


class Phase06VocabularyTest(unittest.TestCase):
    """06-06: the inventory-only run-failure vocabulary and success event
    (D-98, D-100, D-104). Mirrors Phase051VocabularyTest's shape."""

    NEW_REASONS = {
        "inventory_report_write_failed": ("inventory_report", "review_the_report_directory_then_rerun_inventory"),
        "batch_processing_not_implemented": ("configuration", "rerun_with_inventory_only"),
    }
    DIRECTORY = "20260930T050000000000Z"
    STAMP = datetime(2026, 9, 30, 5, tzinfo=timezone.utc)

    def _event(self, **overrides):
        fields = dict(
            report_directory=self.DIRECTORY,
            order_count=34,
            operator_action_count=15,
            informational_count=1,
            scan_reference_time=self.STAMP,
        )
        fields.update(overrides)
        return evidence.SuccessEvent.inventory_report_written(**fields)

    def test_phase_6_reason_codes_extend_the_closed_vocabulary(self):
        vocabulary = evidence.reason_stage_vocabulary()
        for reason, (stage, _hint) in self.NEW_REASONS.items():
            with self.subTest(reason=reason):
                self.assertEqual(stage, vocabulary.get(reason))
        self.assertLessEqual(set(self.NEW_REASONS), set(vocabulary))

    def test_every_stage_is_reachable_and_the_vocabulary_is_total(self):
        used_stages = {stage.value for stage, _ in evidence._FAILURE_POLICY.values()}
        self.assertEqual({stage.value for stage in evidence.Stage}, used_stages)
        self.assertEqual(
            {reason for reason in evidence.ReasonCode}, set(evidence._FAILURE_POLICY)
        )

    def test_each_new_reason_renders_exactly_event_stage_reason_hint(self):
        for reason, (stage, hint) in self.NEW_REASONS.items():
            with self.subTest(reason=reason):
                stream = io.StringIO()
                evidence.render_failure(
                    evidence.SafeFailure(evidence.ReasonCode(reason)), stream=stream
                )
                self.assertEqual(
                    {"event": "failure", "hint": hint, "reason": reason, "stage": stage},
                    json.loads(stream.getvalue()),
                )

    def test_write_failure_renders_the_exact_line(self):
        stream = io.StringIO()
        evidence.render_failure(
            evidence.SafeFailure(evidence.ReasonCode.INVENTORY_REPORT_WRITE_FAILED),
            stream=stream,
        )
        self.assertEqual(
            '{"event":"failure","hint":"review_the_report_directory_then_rerun_inventory",'
            '"reason":"inventory_report_write_failed","stage":"inventory_report"}\n',
            stream.getvalue(),
        )

    def test_totals_are_24_stages_and_97_reasons(self):
        self.assertEqual(24, len(list(evidence.Stage)))
        self.assertEqual(97, len(list(evidence.ReasonCode)))

    def test_success_event_renders_exactly_the_documented_keys(self):
        stream = io.StringIO()
        evidence.render_success(self._event(), stream=stream)
        self.assertEqual(
            {
                "event": "inventory_report_written",
                "report_directory": self.DIRECTORY,
                "report_file": "inventory.json",
                "order_count": 34,
                "operator_action_count": 15,
                "informational_count": 1,
                "scan_reference_time": "2026-09-30T05:00:00.000000+00:00",
            },
            json.loads(stream.getvalue()),
        )
        self.assertEqual(1, stream.getvalue().count("\n"))

    def test_success_event_rejects_unsafe_report_directories(self):
        for value in (
            "../x",
            "20260930T050000Z",
            "/abs",
            self.DIRECTORY + "/inventory.json",
            self.DIRECTORY + "\n",
            "２０２６０９３０T050000000000Z",
            "",
            None,
            20260930,
        ):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    self._event(report_directory=value)

    def test_success_event_rejects_bad_counts_and_naive_time(self):
        for key in ("order_count", "operator_action_count", "informational_count"):
            for value in (-1, True, 1.0, "3", None):
                with self.subTest(key=key, value=value):
                    with self.assertRaises(ValueError):
                        self._event(**{key: value})
        with self.assertRaises(ValueError):
            self._event(scan_reference_time=datetime(2026, 9, 30, 5))
        with self.assertRaises(ValueError):
            self._event(scan_reference_time="2026-09-30T05:00:00+00:00")

    def test_success_event_normalises_a_non_utc_time(self):
        event = self._event(
            scan_reference_time=datetime(
                2026, 9, 30, 15, tzinfo=timezone(timedelta(hours=10))
            )
        )
        self.assertEqual("2026-09-30T05:00:00.000000+00:00", event["scan_reference_time"])

    def test_inventory_notes_equal_their_reason_code_values(self):
        from vicmap_acquire import inventory

        for note, reason in (
            (inventory.InventoryNote.ORIGIN_UNAUTHENTICATED, evidence.ReasonCode.ORIGIN_UNAUTHENTICATED),
            (inventory.InventoryNote.CANDIDATE_AMBIGUOUS, evidence.ReasonCode.CANDIDATE_AMBIGUOUS),
            (inventory.InventoryNote.ORDER_ID_MISMATCH, evidence.ReasonCode.ORDER_ID_MISMATCH),
        ):
            with self.subTest(note=note.value):
                self.assertEqual(reason.value, note.value)

    def test_report_write_failure_code_equals_the_registered_reason(self):
        from vicmap_acquire import report

        self.assertEqual(
            evidence.ReasonCode.INVENTORY_REPORT_WRITE_FAILED.value,
            report.InventoryReportWriteFailed.code,
        )

    def test_report_directory_name_always_satisfies_the_event_pattern(self):
        from vicmap_acquire import report

        for moment in (
            self.STAMP,
            datetime(2026, 11, 2, 5, 0, 0, 123456, tzinfo=timezone.utc),
            datetime(2026, 11, 2, 15, 0, tzinfo=timezone(timedelta(hours=10))),
        ):
            with self.subTest(moment=moment):
                self._event(report_directory=report.report_directory_name(moment))


class PublicationResumedEventTest(unittest.TestCase):
    """D-84: ``ProgressEvent.publication_resumed`` -- a resumed run's own
    JSON Lines event, carrying no order id, path, or secret."""

    def test_happy_path_renders_utc_normalized_timestamp(self):
        published_at = datetime(
            2026, 9, 24, 17, 9, 27, 495000, tzinfo=timezone(timedelta(hours=10))
        )
        event = evidence.ProgressEvent.publication_resumed(
            published_tables=("vmadd_address",), published_at=published_at
        )
        self.assertEqual(
            {"event", "published_tables", "published_at"}, set(event)
        )
        self.assertEqual("publication_resumed", event["event"])
        self.assertEqual(["vmadd_address"], event["published_tables"])
        self.assertEqual("2026-09-24T07:09:27.495000+00:00", event["published_at"])

    def test_whole_second_input_renders_six_zero_microseconds(self):
        event = evidence.ProgressEvent.publication_resumed(
            published_tables=("vmadd_address",),
            published_at=datetime(2026, 9, 24, 7, 9, 27, tzinfo=timezone.utc),
        )
        self.assertEqual("2026-09-24T07:09:27.000000+00:00", event["published_at"])

    def test_naive_datetime_is_rejected(self):
        with self.assertRaises(ValueError):
            evidence.ProgressEvent.publication_resumed(
                published_tables=("vmadd_address",),
                published_at=datetime(2026, 9, 24, 7, 9, 27),
            )

    def test_empty_published_tables_is_rejected(self):
        with self.assertRaises(ValueError):
            evidence.ProgressEvent.publication_resumed(
                published_tables=(),
                published_at=datetime(2026, 9, 24, 7, 9, 27, tzinfo=timezone.utc),
            )

    def test_list_published_tables_is_rejected(self):
        with self.assertRaises(ValueError):
            evidence.ProgressEvent.publication_resumed(
                published_tables=["vmadd_address"],
                published_at=datetime(2026, 9, 24, 7, 9, 27, tzinfo=timezone.utc),
            )

    def test_unsafe_table_name_is_rejected(self):
        with self.assertRaises(ValueError):
            evidence.ProgressEvent.publication_resumed(
                published_tables=("Robert'); DROP",),
                published_at=datetime(2026, 9, 24, 7, 9, 27, tzinfo=timezone.utc),
            )


class DatabaseIdentityEventTest(unittest.TestCase):
    def _kwargs(self, **overrides: object) -> dict[str, object]:
        base: dict[str, object] = dict(
            host="127.0.0.1",
            port=5432,
            dbname="vicmap",
            role="vicmap_loader",
            server_version="PostgreSQL 18.6 on x86_64-pc-linux-gnu",
            postgis_version="POSTGIS=\"3.5.0\"",
        )
        base.update(overrides)
        return base

    def test_happy_path_renders_all_six_fields_in_clear(self):
        event = evidence.SuccessEvent.database_identity(**self._kwargs())
        self.assertEqual(
            {
                "event": "database_identity",
                "host": "127.0.0.1",
                "port": 5432,
                "dbname": "vicmap",
                "role": "vicmap_loader",
                "server_version": "PostgreSQL 18.6 on x86_64-pc-linux-gnu",
                "postgis_version": "POSTGIS=\"3.5.0\"",
            },
            dict(event),
        )

    def test_server_version_with_newline_is_rejected(self):
        with self.assertRaises(ValueError):
            evidence.SuccessEvent.database_identity(
                **self._kwargs(server_version="PostgreSQL\n18.6")
            )

    def test_server_version_over_the_bound_is_rejected(self):
        with self.assertRaises(ValueError):
            evidence.SuccessEvent.database_identity(
                **self._kwargs(server_version="x" * 1025)
            )

    def test_postgis_version_at_real_world_length_is_accepted(self):
        # 03-04's live verification observed a real PostGIS_Full_Version()
        # string of 345 characters against PostgreSQL 17.5/PostGIS 3.5.2 --
        # the original 200-character bound rejected genuine server output as
        # a raw ValueError. This pins the regression: a string in that shape
        # and length must be accepted, not just anything under the new cap.
        real_world_postgis_version = (
            'POSTGIS="3.5.2 dea6d0a" [EXTENSION] PGSQL="170" '
            'GEOS="3.9.0-CAPI-1.16.2" PROJ="7.2.1 NETWORK_ENABLED=OFF '
            "URL_ENDPOINT=https://cdn.proj.org "
            "USER_WRITABLE_DIRECTORY=/var/lib/postgresql/.local/share/proj "
            'DATABASE_PATH=/usr/share/proj/proj.db" (compiled against PROJ '
            '7.2.1) LIBXML="2.9.10" LIBJSON="0.15" LIBPROTOBUF="1.3.3" '
            'WAGYU="0.5.0 (Internal)"'
        )
        self.assertEqual(345, len(real_world_postgis_version))
        event = evidence.SuccessEvent.database_identity(
            **self._kwargs(postgis_version=real_world_postgis_version)
        )
        self.assertEqual(real_world_postgis_version, dict(event)["postgis_version"])

    def test_port_zero_is_rejected(self):
        with self.assertRaises(ValueError):
            evidence.SuccessEvent.database_identity(**self._kwargs(port=0))

    def test_port_true_is_rejected(self):
        with self.assertRaises(ValueError):
            evidence.SuccessEvent.database_identity(**self._kwargs(port=True))

    def test_dbname_with_uppercase_letter_is_rejected(self):
        with self.assertRaises(ValueError):
            evidence.SuccessEvent.database_identity(**self._kwargs(dbname="Vicmap"))


class StagingEventRedactionTest(unittest.TestCase):
    def _kwargs(self, **overrides: object) -> dict[str, object]:
        base: dict[str, object] = dict(
            order_id="OK0VUZ",
            staging_table="vmadd_address_20260921t000000z",
            spatial=True,
            row_count=100,
            geometry_type="POINT",
            srid=7899,
            repaired_count=0,
            extent=(0.0, 0.0, 1.0, 1.0),
        )
        base.update(overrides)
        return base

    def test_non_spatial_with_real_geometry_type_raises(self):
        with self.assertRaises(ValueError):
            evidence.SuccessEvent.staging_layer_validated(
                **self._kwargs(
                    spatial=False,
                    geometry_type="POINT",
                    srid=evidence.NOT_APPLICABLE,
                    repaired_count=evidence.NOT_APPLICABLE,
                    extent=evidence.NOT_APPLICABLE,
                )
            )

    def test_non_spatial_with_all_not_applicable_renders_the_literal(self):
        event = evidence.SuccessEvent.staging_layer_validated(
            **self._kwargs(
                spatial=False,
                geometry_type=evidence.NOT_APPLICABLE,
                srid=evidence.NOT_APPLICABLE,
                repaired_count=evidence.NOT_APPLICABLE,
                extent=evidence.NOT_APPLICABLE,
            )
        )
        rendered = json.dumps(dict(event))
        self.assertEqual(4, rendered.count("not_applicable"))

    def test_spatial_with_any_not_applicable_field_raises(self):
        for field in ("geometry_type", "srid", "repaired_count", "extent"):
            with self.subTest(field=field):
                with self.assertRaises(ValueError):
                    evidence.SuccessEvent.staging_layer_validated(
                        **self._kwargs(**{field: evidence.NOT_APPLICABLE})
                    )

    def test_non_finite_extent_value_raises(self):
        with self.assertRaises(ValueError):
            evidence.SuccessEvent.staging_layer_validated(
                **self._kwargs(extent=(0.0, 0.0, float("nan"), 0.0))
            )

    def test_extent_with_xmin_greater_than_xmax_raises(self):
        with self.assertRaises(ValueError):
            evidence.SuccessEvent.staging_layer_validated(
                **self._kwargs(extent=(2.0, 0.0, 1.0, 1.0))
            )


class PublicationSummaryEventTest(unittest.TestCase):
    """04-01 Task 3: the redacted publication_summary success event (EVID-01).

    This classmethod only defines and tests the vocabulary -- emitting or
    assembling the event is 04-06's job (per the plan's action block).
    """

    def _kwargs(self, **overrides: object) -> dict[str, object]:
        base: dict[str, object] = dict(
            order_id="OK0VUZ",
            message_fingerprint="a" * 16,
            artifact_sha256="b" * 64,
            manifest_sha256="c" * 64,
            layer_count=1,
            published_tables=("vmadd_address",),
            reader_tables_discovered=1,
            reader_spatial_query_row_count=10,
            reader_write_denied=True,
        )
        base.update(overrides)
        return base

    def test_happy_path_pins_the_redacted_field_set(self):
        event = evidence.SuccessEvent.publication_summary(**self._kwargs())
        self.assertEqual(
            {
                "event": "publication_summary",
                "order_id": "OK0VUZ",
                "message_fingerprint": "a" * 16,
                "artifact_sha256": "b" * 64,
                "manifest_sha256": "c" * 64,
                "layer_count": 1,
                "published_tables": ["vmadd_address"],
                "reader_tables_discovered": 1,
                "reader_spatial_query_row_count": 10,
                "reader_write_denied": True,
            },
            dict(event),
        )

    def test_no_key_carries_a_raw_path_password_dsn_or_message_id(self):
        event = evidence.SuccessEvent.publication_summary(**self._kwargs())
        rendered = json.dumps(dict(event))
        for forbidden in ("dsn=", "password", "/home", "message_id", "graph_message"):
            self.assertNotIn(forbidden, rendered)

    def test_order_id_with_a_space_is_rejected(self):
        with self.assertRaises(ValueError):
            evidence.SuccessEvent.publication_summary(
                **self._kwargs(order_id="bad id")
            )

    def test_message_fingerprint_wrong_length_is_rejected(self):
        with self.assertRaises(ValueError):
            evidence.SuccessEvent.publication_summary(
                **self._kwargs(message_fingerprint="a" * 8)
            )

    def test_artifact_sha256_not_a_complete_hex_digest_is_rejected(self):
        with self.assertRaises(ValueError):
            evidence.SuccessEvent.publication_summary(
                **self._kwargs(artifact_sha256="xyz")
            )

    def test_manifest_sha256_not_a_complete_hex_digest_is_rejected(self):
        with self.assertRaises(ValueError):
            evidence.SuccessEvent.publication_summary(
                **self._kwargs(manifest_sha256="not-a-digest")
            )

    def test_negative_layer_count_is_rejected(self):
        with self.assertRaises(ValueError):
            evidence.SuccessEvent.publication_summary(
                **self._kwargs(layer_count=-1)
            )

    def test_unsafe_published_table_name_is_rejected(self):
        with self.assertRaises(ValueError):
            evidence.SuccessEvent.publication_summary(
                **self._kwargs(published_tables=("Not-Safe!",))
            )

    def test_negative_reader_tables_discovered_is_rejected(self):
        with self.assertRaises(ValueError):
            evidence.SuccessEvent.publication_summary(
                **self._kwargs(reader_tables_discovered=-1)
            )

    def test_negative_reader_spatial_query_row_count_is_rejected(self):
        with self.assertRaises(ValueError):
            evidence.SuccessEvent.publication_summary(
                **self._kwargs(reader_spatial_query_row_count=-1)
            )

    def test_non_bool_reader_write_denied_is_rejected(self):
        for bad in (1, 0, "true", None):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    evidence.SuccessEvent.publication_summary(
                        **self._kwargs(reader_write_denied=bad)
                    )

    def test_fingerprint_hex_chars_is_configurable(self):
        event = evidence.SuccessEvent.publication_summary(
            **self._kwargs(message_fingerprint="d" * 8, fingerprint_hex_chars=8)
        )
        self.assertEqual("d" * 8, dict(event)["message_fingerprint"])



class Phase08VocabularyTest(unittest.TestCase):
    """08-01: the operator-zip intake vocabulary (D-140, D-146, D-150, D-152).
    Mirrors Phase07VocabularyTest's shape."""

    NEW_REASONS = {
        "zip_order_downloadable": (
            "zip_intake",
            "download_it_with_read_mailbox_while_the_link_is_estimated_live",
        ),
        "zip_order_no_ready_notification": (
            "zip_intake",
            "wait_for_a_trusted_ready_notification_for_this_order",
        ),
        "zip_order_issue": (
            "zip_intake",
            "review_the_order_issue_before_supplying_a_zip",
        ),
        "zip_order_not_in_inbox": (
            "zip_intake",
            "check_the_order_id_against_the_inventory_report",
        ),
        "zip_order_needs_review": (
            "zip_intake",
            "review_the_order_anomalies_in_the_inventory_report",
        ),
        "zip_order_newer_unauthenticated": (
            "zip_intake",
            "review_the_newer_message_in_the_inventory_report",
        ),
        "zip_filename_invalid": (
            "zip_intake",
            "rename_the_file_to_exactly_order_id_dot_zip",
        ),
        "zip_order_id_mismatch": (
            "zip_intake",
            "pass_the_order_id_named_in_the_file_name",
        ),
        "zip_source_invalid": (
            "zip_intake",
            "supply_a_readable_regular_file_outside_artifacts",
        ),
        "zip_not_a_zip": ("zip_intake", "supply_a_complete_zip_archive"),
        "zip_exceeds_ceilings": (
            "zip_intake",
            "review_the_zip_against_the_shipped_ceilings",
        ),
        "zip_copy_mismatch": (
            "zip_intake",
            "retry_once_the_source_file_has_stopped_changing",
        ),
        "zip_drop_dir_not_configured": (
            "configuration",
            "add_an_operator_zips_drop_dir_to_vicmap_toml",
        ),
        "zip_drop_dir_unreadable": (
            "zip_intake",
            "check_the_drop_folder_exists_and_is_readable",
        ),
        "zip_drop_dir_not_writable": (
            "zip_intake",
            "make_the_drop_folder_writable_by_the_operator_account",
        ),
        "zip_drop_file_not_removed": (
            "zip_intake",
            "check_the_drop_folder_is_writable_and_the_file_unchanged_then_rerun",
        ),
    }

    def _rendered(self, event):
        stream = io.StringIO()
        evidence.render_failure(event, stream=stream)
        return json.loads(stream.getvalue())

    def test_there_are_exactly_sixteen_new_reasons(self):
        self.assertEqual(16, len(self.NEW_REASONS))

    def test_phase_8_reason_codes_extend_the_closed_vocabulary(self):
        vocabulary = evidence.reason_stage_vocabulary()
        for reason, (stage, _hint) in self.NEW_REASONS.items():
            with self.subTest(reason=reason):
                self.assertEqual(stage, vocabulary.get(reason))
        self.assertLessEqual(set(self.NEW_REASONS), set(vocabulary))

    def test_zip_intake_stage_value(self):
        self.assertEqual("zip_intake", evidence.Stage.ZIP_INTAKE.value)

    def test_every_stage_is_reachable_and_the_vocabulary_is_total(self):
        used_stages = {stage.value for stage, _ in evidence._FAILURE_POLICY.values()}
        self.assertEqual({stage.value for stage in evidence.Stage}, used_stages)
        self.assertEqual(
            {reason for reason in evidence.ReasonCode}, set(evidence._FAILURE_POLICY)
        )

    def test_each_new_reason_renders_exactly_event_stage_reason_hint(self):
        for reason, (stage, hint) in self.NEW_REASONS.items():
            with self.subTest(reason=reason):
                self.assertRegex(hint, r"^[a-z0-9_]+$")
                self.assertEqual(
                    {"event": "failure", "hint": hint, "reason": reason, "stage": stage},
                    self._rendered(evidence.SafeFailure(evidence.ReasonCode(reason))),
                )

    def test_totals_are_24_stages_and_97_reasons(self):
        self.assertEqual(24, len(list(evidence.Stage)))
        self.assertEqual(97, len(list(evidence.ReasonCode)))

    def test_success_event_values_are_never_stage_values(self):
        stages = {stage.value for stage in evidence.Stage}
        for value in (
            "operator_zip_ingested",
            "zip_drop_file_ignored",
            "zip_drop_folder_processed",
        ):
            with self.subTest(value=value):
                self.assertNotIn(value, stages)


class OperatorZipEventTest(unittest.TestCase):
    """08-01: the three operator-zip success events (D-138, D-144, D-146)."""

    SHA = "a" * 64
    FINGERPRINT = "0123456789abcdef"
    SUPPLIED_AT = datetime(2026, 11, 10, 0, 0, tzinfo=timezone.utc)

    def _kwargs(self, **overrides):
        kwargs = {
            "order_id": "TRC001",
            "byte_count": 1234,
            "sha256": self.SHA,
            "message_fingerprint": self.FINGERPRINT,
            "supplied_at": self.SUPPLIED_AT,
            "intake": "file",
            "archived_existing": False,
        }
        kwargs.update(overrides)
        return kwargs

    def _rendered(self, event):
        stream = io.StringIO()
        evidence.render_success(event, stream=stream)
        return json.loads(stream.getvalue())

    def test_file_intake_renders_exactly_the_nine_documented_keys(self):
        self.assertEqual(
            {
                "event": "operator_zip_ingested",
                "order_id": "TRC001",
                "byte_count": 1234,
                "sha256": self.SHA,
                "message_fingerprint": self.FINGERPRINT,
                "supplied_at": "2026-11-10T00:00:00.000000+00:00",
                "source": "operator_zip",
                "intake": "file",
                "archived_existing": False,
            },
            self._rendered(evidence.SuccessEvent.operator_zip_ingested(**self._kwargs())),
        )

    def test_drop_folder_intake_adds_drop_file_removed(self):
        payload = self._rendered(
            evidence.SuccessEvent.operator_zip_ingested(
                **self._kwargs(
                    intake="drop_folder", archived_existing=True, drop_file_removed=False
                )
            )
        )
        self.assertEqual(
            {
                "event": "operator_zip_ingested",
                "order_id": "TRC001",
                "byte_count": 1234,
                "sha256": self.SHA,
                "message_fingerprint": self.FINGERPRINT,
                "supplied_at": "2026-11-10T00:00:00.000000+00:00",
                "source": "operator_zip",
                "intake": "drop_folder",
                "archived_existing": True,
                "drop_file_removed": False,
            },
            payload,
        )

    def test_supplied_at_is_rendered_in_utc(self):
        plus_ten = timezone(timedelta(hours=10))
        payload = self._rendered(
            evidence.SuccessEvent.operator_zip_ingested(
                **self._kwargs(supplied_at=datetime(2026, 11, 10, 10, 0, tzinfo=plus_ten))
            )
        )
        self.assertEqual("2026-11-10T00:00:00.000000+00:00", payload["supplied_at"])

    def test_invalid_operator_zip_arguments_raise(self):
        cases = {
            "unknown intake": self._kwargs(intake="email"),
            "empty intake": self._kwargs(intake=""),
            "drop_file_removed with file": self._kwargs(drop_file_removed=True),
            "drop_folder without drop_file_removed": self._kwargs(intake="drop_folder"),
            "int archived_existing": self._kwargs(archived_existing=0),
            "str archived_existing": self._kwargs(archived_existing="false"),
            "int drop_file_removed": self._kwargs(intake="drop_folder", drop_file_removed=1),
            "uppercase sha256": self._kwargs(sha256="A" * 64),
            "short sha256": self._kwargs(sha256="a" * 63),
            "long sha256": self._kwargs(sha256="a" * 65),
            "sha256 newline": self._kwargs(sha256="a" * 64 + "\n"),
            "short fingerprint": self._kwargs(message_fingerprint="0123456789abcde"),
            "long fingerprint": self._kwargs(message_fingerprint="0123456789abcdef0"),
            "naive supplied_at": self._kwargs(supplied_at=datetime(2026, 11, 10)),
            "negative byte_count": self._kwargs(byte_count=-1),
            "unsafe order_id": self._kwargs(order_id="TRC/01"),
        }
        for label, kwargs in cases.items():
            with self.subTest(case=label):
                with self.assertRaises(ValueError):
                    evidence.SuccessEvent.operator_zip_ingested(**kwargs)

    def test_fingerprint_length_follows_fingerprint_hex_chars(self):
        event = evidence.SuccessEvent.operator_zip_ingested(
            **self._kwargs(message_fingerprint="d" * 8), fingerprint_hex_chars=8
        )
        self.assertEqual("d" * 8, dict(event)["message_fingerprint"])

    def test_render_drop_file_name(self):
        self.assertEqual(
            "Order_93UG5K (1).zip", evidence.render_drop_file_name("Order_93UG5K (1).zip")
        )
        self.assertEqual("order_93ug5k.zip", evidence.render_drop_file_name("order_93ug5k.zip"))
        self.assertEqual("x" * 64, evidence.render_drop_file_name("x" * 64))
        for raw in (
            "dir/Order_AAAAAA.zip",
            "Order_AAAAAA.zip\n",
            "Order_ÄAAAAA.zip",
            "",
            "x" * 65,
            None,
            b"Order_AAAAAA.zip",
        ):
            with self.subTest(raw=raw):
                self.assertEqual("unrenderable_name", evidence.render_drop_file_name(raw))
        self.assertEqual("unrenderable_name", evidence.UNRENDERABLE_DROP_FILE_NAME)

    def test_zip_drop_file_ignored(self):
        for reason in ("name_not_exact", "not_a_regular_file"):
            with self.subTest(reason=reason):
                self.assertEqual(
                    {
                        "event": "zip_drop_file_ignored",
                        "reason": reason,
                        "name": "Order_93UG5K (1).zip",
                    },
                    self._rendered(
                        evidence.SuccessEvent.zip_drop_file_ignored(
                            reason=reason, name="Order_93UG5K (1).zip"
                        )
                    ),
                )
        self.assertEqual(
            "unrenderable_name",
            dict(
                evidence.SuccessEvent.zip_drop_file_ignored(
                    reason="name_not_exact", name="unrenderable_name"
                )
            )["name"],
        )
        for reason, name in (
            ("symlink", "Order_AAAAAA.zip"),
            ("", "Order_AAAAAA.zip"),
            ("name_not_exact", "dir/Order_AAAAAA.zip"),
            ("name_not_exact", "x" * 65),
            ("name_not_exact", ""),
            ("name_not_exact", None),
        ):
            with self.subTest(reason=reason, name=name):
                with self.assertRaises(ValueError):
                    evidence.SuccessEvent.zip_drop_file_ignored(reason=reason, name=name)

    def test_zip_drop_folder_processed(self):
        self.assertEqual(
            {
                "event": "zip_drop_folder_processed",
                "accepted_count": 1,
                "refused_count": 0,
                "ignored_count": 2,
            },
            self._rendered(
                evidence.SuccessEvent.zip_drop_folder_processed(
                    accepted_count=1, refused_count=0, ignored_count=2
                )
            ),
        )
        for bad in (-1, True, 1.0, "1", None):
            for field in ("accepted_count", "refused_count", "ignored_count"):
                kwargs = {"accepted_count": 0, "refused_count": 0, "ignored_count": 0}
                kwargs[field] = bad
                with self.subTest(field=field, bad=bad):
                    with self.assertRaises(ValueError):
                        evidence.SuccessEvent.zip_drop_folder_processed(**kwargs)


class Phase09VocabularyTest(unittest.TestCase):
    """09-01: the batch orchestrator vocabulary (D-157, D-164, D-170, D-171,
    D-173, D-178). Mirrors Phase08VocabularyTest's shape; every expectation
    is a literal taken from the CONTEXT text, never from the module."""

    NEW_REASONS = {
        "batch_lock_held": (
            "batch",
            "wait_for_the_running_batch_to_finish_then_rerun",
        ),
        "batch_lock_unavailable": (
            "batch",
            "check_the_runs_directory_is_a_writable_directory",
        ),
        "batch_lock_lost": ("batch", "check_the_database_connection_then_rerun"),
        "batch_order_not_in_inbox": (
            "configuration",
            "check_the_order_id_against_the_latest_report",
        ),
        "batch_review_ack_unmatched": (
            "configuration",
            "copy_the_order_and_fingerprint_from_the_latest_report",
        ),
        "batch_report_write_failed": (
            "batch",
            "check_the_reports_directory_is_writable_then_rerun",
        ),
        "batch_insufficient_space_for_download": (
            "batch",
            "free_disk_space_for_artifacts_then_rerun",
        ),
        "batch_insufficient_space_for_unpack": (
            "batch",
            "free_disk_space_for_runs_then_rerun",
        ),
        "batch_artifact_order_conflict": (
            "db_audit",
            "check_which_order_the_zip_belongs_to",
        ),
        "batch_cleanup_failed": (
            "batch",
            "delete_the_unpacked_delivery_left_in_the_run_folder",
        ),
    }

    NEW_EVENTS = (
        "batch_order_planned",
        "batch_order_recorded",
        "batch_plan_written",
        "batch_run_finished",
        "audit_order_shown",
        "audit_table_shown",
    )

    def _rendered(self, event):
        stream = io.StringIO()
        evidence.render_failure(event, stream=stream)
        return json.loads(stream.getvalue())

    def test_there_are_exactly_ten_new_reasons(self):
        self.assertEqual(10, len(self.NEW_REASONS))

    def test_phase_9_reason_codes_extend_the_closed_vocabulary(self):
        vocabulary = evidence.reason_stage_vocabulary()
        for reason, (stage, _hint) in self.NEW_REASONS.items():
            with self.subTest(reason=reason):
                self.assertEqual(stage, vocabulary.get(reason))

    def test_batch_stage_value(self):
        self.assertEqual("batch", evidence.Stage.BATCH.value)

    def test_every_stage_is_reachable_and_the_vocabulary_is_total(self):
        used_stages = {stage.value for stage, _ in evidence._FAILURE_POLICY.values()}
        self.assertEqual({stage.value for stage in evidence.Stage}, used_stages)
        self.assertEqual(set(evidence.ReasonCode), set(evidence._FAILURE_POLICY))

    def test_each_new_reason_renders_exactly_event_stage_reason_hint(self):
        for reason, (stage, hint) in self.NEW_REASONS.items():
            with self.subTest(reason=reason):
                self.assertRegex(hint, r"^[a-z0-9_]+$")
                self.assertEqual(
                    {"event": "failure", "hint": hint, "reason": reason, "stage": stage},
                    self._rendered(evidence.SafeFailure(evidence.ReasonCode(reason))),
                )

    def test_totals_are_24_stages_and_97_reasons(self):
        self.assertEqual(24, len(list(evidence.Stage)))
        self.assertEqual(97, len(list(evidence.ReasonCode)))

    def test_success_event_values_are_never_stage_values(self):
        stages = {stage.value for stage in evidence.Stage}
        for value in self.NEW_EVENTS:
            with self.subTest(value=value):
                self.assertNotIn(value, stages)

    def test_the_processing_refusal_reason_is_kept(self):
        # RESEARCH Pitfall 1: Plan 09-08 removes only its CLI use.
        self.assertEqual(
            {
                "event": "failure",
                "hint": "rerun_with_inventory_only",
                "reason": "batch_processing_not_implemented",
                "stage": "configuration",
            },
            self._rendered(
                evidence.SafeFailure(evidence.ReasonCode.BATCH_PROCESSING_NOT_IMPLEMENTED)
            ),
        )

    def test_the_drop_file_hint_fits_both_causes(self):
        # D-178 (review IN-06): never tell the operator to delete by hand a
        # file that may hold content they re-saved during the run.
        hint = self._rendered(
            evidence.SafeFailure(evidence.ReasonCode.ZIP_DROP_FILE_NOT_REMOVED)
        )["hint"]
        self.assertEqual(
            "check_the_drop_folder_is_writable_and_the_file_unchanged_then_rerun", hint
        )
        self.assertNotIn("remove", hint)
        self.assertNotIn("by_hand", hint)

    def test_closed_sets_are_the_documented_literals(self):
        self.assertEqual(
            frozenset(
                {
                    "download",
                    "use_supplied_zip",
                    "use_zip_on_disk",
                    "skip_already_published",
                    "recognise_published",
                    "hold_for_review",
                    "wait_for_zip",
                    "not_processed",
                }
            ),
            evidence._BATCH_PLANNED_ACTIONS,
        )
        self.assertEqual(
            frozenset(
                {
                    "published",
                    "recognised",
                    "skipped_published",
                    "failed",
                    "skipped_disk_space",
                    "waiting_for_zip",
                    "held_for_review",
                    "not_processed",
                }
            ),
            evidence._BATCH_ORDER_STATUSES,
        )
        self.assertEqual(
            frozenset(
                {
                    "order_issue",
                    "no_ready_notification",
                    "needs_review_anomaly",
                    "needs_review_fallback",
                    "needs_review_newer_unauthenticated",
                    "awaiting_operator_zip",
                    "already_published",
                    "published_by_earlier_run",
                }
            ),
            evidence._BATCH_PLAN_REASONS,
        )
        self.assertEqual(
            frozenset({"completed", "completed_with_failures"}),
            evidence._BATCH_RUN_RESULTS,
        )
        self.assertEqual(
            frozenset({"email_download", "operator_zip"}), evidence._ARTIFACT_ORIGINS
        )
        self.assertEqual(frozenset({"publish", "adoption"}), evidence._OWNERSHIP_SOURCES)


class BatchEventTest(unittest.TestCase):
    """09-01: the six Phase 9 success events (D-157, D-164, D-173). Each
    renders exactly its documented keys and refuses any value outside its
    closed set or validator."""

    RUN_ID = "20261118T000000000000Z"
    PUBLISHED_AT = datetime(2026, 11, 18, 1, 2, 3, tzinfo=timezone.utc)

    def _rendered(self, event):
        stream = io.StringIO()
        evidence.render_success(event, stream=stream)
        rendered = stream.getvalue()
        self.assertEqual(1, rendered.count("\n"))
        return json.loads(rendered)

    def _finished_kwargs(self, **overrides):
        kwargs = {
            "report_directory": self.RUN_ID,
            "result": "completed",
            "order_count": 8,
            "published_count": 1,
            "recognised_count": 1,
            "skipped_published_count": 1,
            "failed_count": 1,
            "skipped_disk_space_count": 1,
            "waiting_for_zip_count": 1,
            "held_for_review_count": 1,
            "not_processed_count": 1,
        }
        kwargs.update(overrides)
        return kwargs

    def _order_shown_kwargs(self, **overrides):
        kwargs = {
            "order_id": "LIV001",
            "last_run_id": self.RUN_ID,
            "last_status": "published",
            "last_reason": None,
            "artifact_sha256_prefix": "0123456789abcdef",
            "artifact_origin": "email_download",
            "last_published_at": self.PUBLISHED_AT,
            "table_count": 1,
        }
        kwargs.update(overrides)
        return kwargs

    def _table_shown_kwargs(self, **overrides):
        kwargs = {
            "order_id": "LIV001",
            "target_table": "vmadd_address",
            "owner_order_id": "LIV001",
            "source": "publish",
            "row_count": 3,
            "published_at": self.PUBLISHED_AT,
        }
        kwargs.update(overrides)
        return kwargs

    def test_batch_order_planned_keys(self):
        self.assertEqual(
            {"event": "batch_order_planned", "order_id": "TRC001", "planned_action": "download"},
            self._rendered(
                evidence.SuccessEvent.batch_order_planned(
                    order_id="TRC001", planned_action="download"
                )
            ),
        )
        self.assertEqual(
            {
                "event": "batch_order_planned",
                "order_id": "TRC001",
                "planned_action": "hold_for_review",
                "reason": "needs_review_fallback",
            },
            self._rendered(
                evidence.SuccessEvent.batch_order_planned(
                    order_id="TRC001",
                    planned_action="hold_for_review",
                    reason="needs_review_fallback",
                )
            ),
        )

    def test_batch_order_planned_refuses_values_outside_the_closed_sets(self):
        for kwargs in (
            {"order_id": "TRC001", "planned_action": "publish"},
            {"order_id": "TRC001", "planned_action": "download", "reason": "because"},
            {"order_id": "TRC/01", "planned_action": "download"},
            {"order_id": "", "planned_action": "download"},
            {"order_id": "TRC001", "planned_action": None},
        ):
            with self.subTest(kwargs=kwargs):
                with self.assertRaises(ValueError):
                    evidence.SuccessEvent.batch_order_planned(**kwargs)

    def test_batch_order_recorded_keys_and_reason_codes(self):
        self.assertEqual(
            {
                "event": "batch_order_recorded",
                "order_id": "TRC001",
                "planned_action": "download",
                "status": "published",
            },
            self._rendered(
                evidence.SuccessEvent.batch_order_recorded(
                    order_id="TRC001", planned_action="download", status="published"
                )
            ),
        )
        # Any closed ReasonCode is a valid reason, as well as a plan reason.
        self.assertEqual(
            "download_expired_or_missing",
            self._rendered(
                evidence.SuccessEvent.batch_order_recorded(
                    order_id="AAA111",
                    planned_action="download",
                    status="failed",
                    reason="download_expired_or_missing",
                )
            )["reason"],
        )

    def test_batch_order_recorded_refuses_values_outside_the_closed_sets(self):
        base = {"order_id": "TRC001", "planned_action": "download", "status": "published"}
        for override in (
            {"status": "done"},
            {"status": "download"},
            {"planned_action": "published"},
            {"reason": "not_a_reason"},
            {"order_id": "TRC 01"},
        ):
            with self.subTest(override=override):
                with self.assertRaises(ValueError):
                    evidence.SuccessEvent.batch_order_recorded(**{**base, **override})

    def test_batch_plan_written_keys(self):
        self.assertEqual(
            {
                "event": "batch_plan_written",
                "report_directory": self.RUN_ID,
                "report_file": "batch.json",
                "order_count": 3,
                "actionable_count": 1,
            },
            self._rendered(
                evidence.SuccessEvent.batch_plan_written(
                    report_directory=self.RUN_ID, order_count=3, actionable_count=1
                )
            ),
        )

    def test_batch_plan_written_refuses_bad_values(self):
        for kwargs in (
            {"report_directory": "20261118T000000Z", "order_count": 1, "actionable_count": 0},
            {"report_directory": "../x", "order_count": 1, "actionable_count": 0},
            {"report_directory": self.RUN_ID, "order_count": -1, "actionable_count": 0},
            {"report_directory": self.RUN_ID, "order_count": 1, "actionable_count": True},
            {"report_directory": self.RUN_ID, "order_count": 1, "actionable_count": 2},
        ):
            with self.subTest(kwargs=kwargs):
                with self.assertRaises(ValueError):
                    evidence.SuccessEvent.batch_plan_written(**kwargs)

    def test_batch_run_finished_keys(self):
        self.assertEqual(
            {
                "event": "batch_run_finished",
                "report_directory": self.RUN_ID,
                "report_file": "batch.json",
                "result": "completed",
                "order_count": 8,
                "published_count": 1,
                "recognised_count": 1,
                "skipped_published_count": 1,
                "failed_count": 1,
                "skipped_disk_space_count": 1,
                "waiting_for_zip_count": 1,
                "held_for_review_count": 1,
                "not_processed_count": 1,
            },
            self._rendered(evidence.SuccessEvent.batch_run_finished(**self._finished_kwargs())),
        )

    def test_batch_run_finished_counts_must_sum_to_order_count(self):
        for override in (
            {"order_count": 7},
            {"order_count": 9},
            {"failed_count": 2},
            {"order_count": 0, "published_count": 0},
        ):
            with self.subTest(override=override):
                with self.assertRaises(ValueError):
                    evidence.SuccessEvent.batch_run_finished(**self._finished_kwargs(**override))

    def test_batch_run_finished_refuses_bad_values(self):
        for override in (
            {"result": "run_failed"},
            {"result": "interrupted"},
            {"report_directory": "x"},
            {"failed_count": -1, "published_count": 3},
            {"failed_count": True, "published_count": 1},
        ):
            with self.subTest(override=override):
                with self.assertRaises(ValueError):
                    evidence.SuccessEvent.batch_run_finished(**self._finished_kwargs(**override))

    def test_audit_order_shown_keys(self):
        self.assertEqual(
            {
                "event": "audit_order_shown",
                "order_id": "LIV001",
                "last_run_id": self.RUN_ID,
                "last_status": "published",
                "last_reason": "not_applicable",
                "artifact_sha256_prefix": "0123456789abcdef",
                "artifact_origin": "email_download",
                "last_published_at": "2026-11-18T01:02:03.000000+00:00",
                "table_count": 1,
            },
            self._rendered(evidence.SuccessEvent.audit_order_shown(**self._order_shown_kwargs())),
        )

    def test_audit_order_shown_renders_missing_values_as_not_applicable(self):
        payload = self._rendered(
            evidence.SuccessEvent.audit_order_shown(
                **self._order_shown_kwargs(
                    last_run_id=None,
                    last_status=None,
                    last_reason=None,
                    artifact_sha256_prefix=None,
                    artifact_origin=None,
                    last_published_at=None,
                    table_count=0,
                )
            )
        )
        for key in (
            "last_run_id",
            "last_status",
            "last_reason",
            "artifact_sha256_prefix",
            "artifact_origin",
            "last_published_at",
        ):
            with self.subTest(key=key):
                self.assertEqual("not_applicable", payload[key])

    def test_audit_order_shown_refuses_bad_values(self):
        naive = datetime(2026, 11, 18, 1, 2, 3)
        for override in (
            {"last_run_id": "20261118T000000Z"},
            {"last_status": "done"},
            {"last_reason": "because"},
            {"artifact_sha256_prefix": "0123456789ABCDEF"},
            {"artifact_sha256_prefix": "0123456789abcde"},
            {"artifact_sha256_prefix": "a" * 64},
            {"artifact_origin": "drop_folder"},
            {"last_published_at": naive},
            {"table_count": -1},
            {"order_id": "LIV/01"},
        ):
            with self.subTest(override=override):
                with self.assertRaises(ValueError):
                    evidence.SuccessEvent.audit_order_shown(**self._order_shown_kwargs(**override))

    def test_audit_order_shown_prefix_length_follows_the_configuration(self):
        payload = self._rendered(
            evidence.SuccessEvent.audit_order_shown(
                **self._order_shown_kwargs(artifact_sha256_prefix="abcdef01"),
                fingerprint_hex_chars=8,
            )
        )
        self.assertEqual("abcdef01", payload["artifact_sha256_prefix"])

    def test_audit_table_shown_keys(self):
        self.assertEqual(
            {
                "event": "audit_table_shown",
                "order_id": "LIV001",
                "target_table": "vmadd_address",
                "owner_order_id": "LIV001",
                "source": "publish",
                "row_count": 3,
                "published_at": "2026-11-18T01:02:03.000000+00:00",
            },
            self._rendered(evidence.SuccessEvent.audit_table_shown(**self._table_shown_kwargs())),
        )
        payload = self._rendered(
            evidence.SuccessEvent.audit_table_shown(
                **self._table_shown_kwargs(published_at=None, row_count=None)
            )
        )
        self.assertEqual("not_applicable", payload["published_at"])
        self.assertEqual("not_applicable", payload["row_count"])

    def test_audit_table_shown_refuses_bad_values(self):
        naive = datetime(2026, 11, 18, 1, 2, 3)
        for override in (
            {"source": "manual"},
            {"target_table": "Vmadd"},
            {"target_table": "vicmap.vmadd_address"},
            {"owner_order_id": "LIV 01"},
            {"row_count": -1},
            {"published_at": naive},
        ):
            with self.subTest(override=override):
                with self.assertRaises(ValueError):
                    evidence.SuccessEvent.audit_table_shown(**self._table_shown_kwargs(**override))

    def test_events_carry_no_path_url_or_message_identity(self):
        events = (
            evidence.SuccessEvent.batch_order_planned(
                order_id="TRC001", planned_action="download"
            ),
            evidence.SuccessEvent.batch_order_recorded(
                order_id="TRC001", planned_action="download", status="published"
            ),
            evidence.SuccessEvent.batch_plan_written(
                report_directory=self.RUN_ID, order_count=1, actionable_count=1
            ),
            evidence.SuccessEvent.batch_run_finished(**self._finished_kwargs()),
            evidence.SuccessEvent.audit_order_shown(**self._order_shown_kwargs()),
            evidence.SuccessEvent.audit_table_shown(**self._table_shown_kwargs()),
        )
        for event in events:
            with self.subTest(event=dict(event)["event"]):
                rendered = json.dumps(dict(event))
                for forbidden in ("/", "http", "graph_message_id", "subject", "url"):
                    self.assertNotIn(forbidden, rendered)


class Phase10VocabularyTest(unittest.TestCase):
    """10-01: the one Phase 10 failure reason and the completion closed sets,
    pinned as literals so a drift in either module breaks a test."""

    NEW_REASONS = {
        "completion_report_write_failed": (
            "batch",
            "check_the_reports_directory_is_writable_then_rerun",
        ),
    }
    NEW_EVENTS = ("completion_order_checked", "completion_check_finished")

    def _rendered(self, event):
        stream = io.StringIO()
        evidence.render_failure(event, stream=stream)
        return json.loads(stream.getvalue())

    def test_there_is_exactly_one_new_reason(self):
        self.assertEqual(1, len(self.NEW_REASONS))

    def test_the_new_reason_extends_the_closed_vocabulary(self):
        vocabulary = evidence.reason_stage_vocabulary()
        for reason, (stage, _hint) in self.NEW_REASONS.items():
            self.assertEqual(stage, vocabulary.get(reason))

    def test_the_new_reason_renders_exactly_event_stage_reason_hint(self):
        for reason, (stage, hint) in self.NEW_REASONS.items():
            self.assertEqual(
                {"event": "failure", "hint": hint, "reason": reason, "stage": stage},
                self._rendered(evidence.SafeFailure(evidence.ReasonCode(reason))),
            )

    def test_every_stage_is_reachable_and_the_vocabulary_is_total(self):
        used_stages = {stage.value for stage, _ in evidence._FAILURE_POLICY.values()}
        self.assertEqual({stage.value for stage in evidence.Stage}, used_stages)
        self.assertEqual(set(evidence.ReasonCode), set(evidence._FAILURE_POLICY))

    def test_totals_are_24_stages_and_97_reasons(self):
        self.assertEqual(24, len(list(evidence.Stage)))
        self.assertEqual(97, len(list(evidence.ReasonCode)))

    def test_success_event_values_are_never_stage_values(self):
        stages = {stage.value for stage in evidence.Stage}
        for value in self.NEW_EVENTS:
            with self.subTest(value=value):
                self.assertNotIn(value, stages)

    def test_closed_sets_are_the_documented_literals(self):
        reasons = frozenset(
            {
                "complete",
                "never_processed",
                "waiting_for_zip",
                "blocked_by_collision",
                "failed",
                "held_for_review",
                "skipped_disk_space",
                "ledger_published_tables_missing",
                "no_publication_marker",
                "table_missing",
                "table_replaced_since_publication",
                "reader_login_failed",
                "select_denied",
                "reader_query_failed",
                "write_not_denied",
                "row_estimate_mismatch",
            }
        )
        notes = frozenset(
            {
                "newer_delivery_not_loaded",
                "delivery_comparison_unavailable",
                "estimate_unavailable",
            }
        )
        actions = frozenset(
            {
                "supply_zip",
                "resolve_target_table_collision",
                "review_ready_message_anomaly",
                "review_newer_unauthenticated_message",
                "rerun_batch",
                "check_reader_access",
                "revoke_reader_write",
                "investigate_published_tables",
            }
        )
        pinned = (
            (frozenset({"complete", "incomplete"}), evidence._COMPLETION_RESULTS, None),
            (
                frozenset({"downloadable", "expired"}),
                evidence._COMPLETION_SCAN_STATUSES,
                None,
            ),
            (
                frozenset({"no_ready_notification", "order_issue"}),
                evidence._COMPLETION_INFORMATIONAL_STATUSES,
                None,
            ),
            (
                frozenset({"review_unclassified_mail"}),
                evidence._COMPLETION_SCAN_ACTIONS,
                None,
            ),
            (reasons, evidence._COMPLETION_REASONS, "CompletionReason"),
            (notes, evidence._COMPLETION_NOTES, "CompletionNote"),
            (actions, evidence._COMPLETION_ACTIONS, "CompletionAction"),
            (
                frozenset({"matched", "mismatch", "unavailable"}),
                evidence._COMPLETION_ESTIMATE_STATES,
                "EstimateState",
            ),
            (
                frozenset({"select_denied", "table_missing", "query_failed"}),
                evidence._COMPLETION_READER_FAILURES,
                None,
            ),
            (
                frozenset({"ok", "failed", "not_run"}),
                evidence._COMPLETION_READER_LOGINS,
                "ReaderLogin",
            ),
        )
        from vicmap_acquire import completion

        for literal, actual, enum_name in pinned:
            with self.subTest(enum=enum_name, size=len(literal)):
                self.assertEqual(literal, actual)
                if enum_name is not None:
                    enum = getattr(completion, enum_name)
                    self.assertEqual(literal, frozenset(member.value for member in enum))
        self.assertEqual(
            frozenset({"complete", "incomplete"}),
            frozenset(member.value for member in completion.Completion),
        )
        self.assertEqual(
            evidence._COMPLETION_SCAN_ACTIONS,
            frozenset({completion.SCAN_ACTION_REVIEW_UNCLASSIFIED_MAIL}),
        )
        # The scan action is not an order action.
        self.assertFalse(evidence._COMPLETION_SCAN_ACTIONS & evidence._COMPLETION_ACTIONS)


class CompletionEventTest(unittest.TestCase):
    """10-01: the two completion success events (D-185, D-189)."""

    RUN_ID = "20260930T050000000000Z"

    def _rendered(self, event):
        stream = io.StringIO()
        evidence.render_success(event, stream=stream)
        rendered = stream.getvalue()
        self.assertEqual(1, rendered.count("\n"))
        return json.loads(rendered)

    def _checked(self, **overrides):
        kwargs = {
            "order_id": "AAA111",
            "scan_status": "downloadable",
            "completion": "complete",
            "reason": "complete",
            "table_count": 2,
            "readable_count": 2,
            "action": None,
            "notes": (),
        }
        kwargs.update(overrides)
        return kwargs

    def _finished(self, **overrides):
        kwargs = {
            "report_directory": self.RUN_ID,
            "result": "complete",
            "order_count": 3,
            "complete_count": 3,
            "incomplete_count": 0,
            "informational_count": 2,
            "untrusted_reference_count": 1,
            "unclassified_mail_count": 0,
            "scan_action": None,
        }
        kwargs.update(overrides)
        return kwargs

    def test_completion_order_checked_keys(self):
        self.assertEqual(
            {
                "event": "completion_order_checked",
                "order_id": "AAA111",
                "scan_status": "downloadable",
                "completion": "complete",
                "reason": "complete",
                "table_count": 2,
                "readable_count": 2,
                "action": "not_applicable",
                "notes": [],
            },
            self._rendered(evidence.SuccessEvent.completion_order_checked(**self._checked())),
        )
        self.assertEqual(
            {
                "event": "completion_order_checked",
                "order_id": "BBB222",
                "scan_status": "expired",
                "completion": "incomplete",
                "reason": "select_denied",
                "table_count": 2,
                "readable_count": 1,
                "action": "check_reader_access",
                "notes": ["estimate_unavailable", "newer_delivery_not_loaded"],
            },
            self._rendered(
                evidence.SuccessEvent.completion_order_checked(
                    **self._checked(
                        order_id="BBB222",
                        scan_status="expired",
                        completion="incomplete",
                        reason="select_denied",
                        readable_count=1,
                        action="check_reader_access",
                        notes=("newer_delivery_not_loaded", "estimate_unavailable"),
                    )
                )
            ),
        )

    def test_completion_order_checked_refuses_bad_values(self):
        incomplete = {
            "completion": "incomplete",
            "reason": "failed",
            "action": "rerun_batch",
        }
        for override in (
            {"order_id": "AAA/11"},
            {"order_id": ""},
            {"scan_status": "no_ready_notification"},
            {"scan_status": None},
            {"completion": "partial"},
            {"reason": "because"},
            {"table_count": True},
            {"table_count": -1},
            {"table_count": "2"},
            {"readable_count": True},
            {"readable_count": -1},
            {"readable_count": 3},
            {"action": "supply_zip"},
            {"reason": "failed"},
            {"completion": "incomplete"},
            {**incomplete, "action": None},
            {**incomplete, "reason": "complete"},
            {**incomplete, "action": "shrug"},
            {"notes": ["estimate_unavailable"]},
            {"notes": ("shrug",)},
            {"notes": ("estimate_unavailable", "estimate_unavailable")},
            {"notes": None},
        ):
            with self.subTest(override=override):
                with self.assertRaises(ValueError):
                    evidence.SuccessEvent.completion_order_checked(**self._checked(**override))

    def test_completion_check_finished_keys(self):
        self.assertEqual(
            {
                "event": "completion_check_finished",
                "report_directory": self.RUN_ID,
                "report_file": "completion.json",
                "result": "complete",
                "order_count": 3,
                "complete_count": 3,
                "incomplete_count": 0,
                "informational_count": 2,
                "untrusted_reference_count": 1,
                "unclassified_mail_count": 0,
                "scan_action": "not_applicable",
            },
            self._rendered(evidence.SuccessEvent.completion_check_finished(**self._finished())),
        )

    def test_wr01_unrecognised_mail_makes_the_closing_line_incomplete(self):
        event = evidence.SuccessEvent.completion_check_finished(
            **self._finished(
                result="incomplete",
                unclassified_mail_count=2,
                scan_action="review_unclassified_mail",
            )
        )
        rendered = self._rendered(event)
        self.assertEqual("incomplete", rendered["result"])
        self.assertEqual(2, rendered["unclassified_mail_count"])
        self.assertEqual("review_unclassified_mail", rendered["scan_action"])
        self.assertEqual(3, rendered["complete_count"])
        for override in (
            # complete while unrecognised mail was counted
            {"unclassified_mail_count": 2, "scan_action": "review_unclassified_mail"},
            # a count without its action, an action without a count
            {"result": "incomplete", "unclassified_mail_count": 2},
            {"result": "incomplete", "scan_action": "review_unclassified_mail"},
            # an action outside the closed scan set
            {"result": "incomplete", "unclassified_mail_count": 2, "scan_action": "check_reader_access"},
            {"unclassified_mail_count": -1},
            {"unclassified_mail_count": True},
        ):
            with self.subTest(override=override):
                with self.assertRaises(ValueError):
                    evidence.SuccessEvent.completion_check_finished(**self._finished(**override))

    def test_completion_check_finished_refuses_bad_values(self):
        for override in (
            {"report_directory": "reports/x"},
            {"report_directory": "20260930T050000Z"},
            {"result": "done"},
            {"order_count": True},
            {"order_count": -1},
            {"complete_count": 2},
            {"incomplete_count": 1},
            {"informational_count": -1},
            {"informational_count": True},
            {"untrusted_reference_count": "1"},
            {"unclassified_mail_count": "1"},
            {"result": "incomplete"},
            {"order_count": 0, "complete_count": 0, "incomplete_count": 0},
            {"order_count": 3, "complete_count": 2, "incomplete_count": 1},
        ):
            with self.subTest(override=override):
                with self.assertRaises(ValueError):
                    evidence.SuccessEvent.completion_check_finished(**self._finished(**override))

    def test_zero_orders_is_incomplete(self):
        event = evidence.SuccessEvent.completion_check_finished(
            **self._finished(
                result="incomplete", order_count=0, complete_count=0, incomplete_count=0
            )
        )
        self.assertEqual("incomplete", self._rendered(event)["result"])
        self.assertEqual(0, self._rendered(event)["order_count"])

    def test_events_carry_no_path_url_or_message_identity(self):
        events = (
            evidence.SuccessEvent.completion_order_checked(**self._checked()),
            evidence.SuccessEvent.completion_check_finished(**self._finished()),
        )
        for event in events:
            with self.subTest(event=dict(event)["event"]):
                rendered = json.dumps(dict(event))
                for forbidden in ("/", "http", "graph_message_id", "subject", "url"):
                    self.assertNotIn(forbidden, rendered)


class Phase11VocabularyTest(unittest.TestCase):
    """11-03: the two Phase 11 retention reasons, the three Phase 11 events
    and every Phase 11 closed set, pinned as literals so a drift in this
    module breaks a test."""

    NEW_REASONS = {
        "retention_anomaly": (
            "batch",
            "review_the_retention_anomalies_then_rerun",
        ),
        "retention_delete_failed": (
            "batch",
            "check_the_retention_directories_are_writable_then_rerun",
        ),
    }
    NEW_EVENTS = ("run_finished", "artifact_retention_finished", "artifact_retention_reviewed")
    SUPERSEDED = "superseded-20261123T041025612568Z"
    REPORT = "20261123T041025612568Z"
    RUN = "20261123T035401Z"
    TEMP = ".tmp-20261123T035401Z"

    def _failure(self, event):
        stream = io.StringIO()
        evidence.render_failure(event, stream=stream)
        return json.loads(stream.getvalue())

    def _success(self, event):
        stream = io.StringIO()
        evidence.render_success(event, stream=stream)
        return json.loads(stream.getvalue())

    def _run_finished(self, **overrides):
        values = dict(
            outcome="completed",
            exit_code=0,
            steps=(("retention", "ok"), ("batch", "ok"), ("completion", "ok"), ("staging_prune", "ok")),
            failure_codes=(),
            standing_codes=(),
            failed_order_ids=(),
            standing_order_ids=(),
            standing_action_count=0,
            report_directory=None,
        )
        values.update(overrides)
        return evidence.SuccessEvent.run_finished(**values)

    def _finished(self, **overrides):
        values = dict(
            mode="list",
            keep_superseded=2,
            report_retention_days=90,
            run_retention_days=30,
            reviewed_count=4,
            candidate_count=2,
            candidate_bytes=300,
            deleted_count=0,
            deleted_bytes=0,
            anomaly_count=1,
        )
        values.update(overrides)
        return evidence.SuccessEvent.artifact_retention_finished(**values)

    def _reviewed(self, **overrides):
        values = dict(
            kind="superseded",
            disposition="would_delete",
            name=self.SUPERSEDED,
            order_id="A1B2C3",
            byte_count=120,
        )
        values.update(overrides)
        return evidence.SuccessEvent.artifact_retention_reviewed(**values)

    # -- the two reasons

    def test_there_are_exactly_two_new_reasons(self):
        self.assertEqual(2, len(self.NEW_REASONS))

    def test_the_new_reasons_extend_the_closed_vocabulary(self):
        vocabulary = evidence.reason_stage_vocabulary()
        for reason, (stage, _hint) in self.NEW_REASONS.items():
            self.assertEqual(stage, vocabulary.get(reason))

    def test_each_new_reason_renders_exactly_event_stage_reason_hint(self):
        for reason, (stage, hint) in self.NEW_REASONS.items():
            self.assertEqual(
                {"event": "failure", "hint": hint, "reason": reason, "stage": stage},
                self._failure(evidence.SafeFailure(evidence.ReasonCode(reason))),
            )

    def test_every_stage_is_reachable_and_the_vocabulary_is_total(self):
        used_stages = {stage.value for stage, _ in evidence._FAILURE_POLICY.values()}
        self.assertEqual({stage.value for stage in evidence.Stage}, used_stages)
        self.assertEqual(set(evidence.ReasonCode), set(evidence._FAILURE_POLICY))

    def test_the_vocabulary_totals_are_24_stages_and_97_reasons(self):
        self.assertEqual(24, len(list(evidence.Stage)))
        self.assertEqual(97, len(list(evidence.ReasonCode)))

    def test_success_event_names_are_never_stage_values(self):
        stages = {stage.value for stage in evidence.Stage}
        for value in self.NEW_EVENTS:
            with self.subTest(value=value):
                self.assertNotIn(value, stages)

    # -- the closed sets, as literals

    def test_the_phase_11_closed_sets_are_pinned(self):
        self.assertEqual(
            frozenset({"retention", "batch", "completion", "staging_prune"}),
            evidence._SCHEDULED_STEPS,
        )
        self.assertEqual(
            frozenset({"ok", "standing", "failed", "skipped", "killed", "not_run"}),
            evidence._SCHEDULED_STEP_OUTCOMES,
        )
        self.assertEqual(
            frozenset(
                {
                    "completed",
                    "completed_with_standing_actions",
                    "completed_with_skips",
                    "skipped_lock_held",
                    "failed",
                    "preflight_failed",
                    "killed",
                }
            ),
            evidence._SCHEDULED_OUTCOMES,
        )
        self.assertEqual(
            {
                "completed": 0,
                "completed_with_standing_actions": 0,
                "completed_with_skips": 0,
                "skipped_lock_held": 0,
                "failed": 1,
                "preflight_failed": 1,
                "killed": 143,
            },
            dict(evidence._SCHEDULED_OUTCOME_EXIT_CODES),
        )
        self.assertEqual(
            frozenset({"awaiting_operator_zip", "unclassified_mail"}),
            evidence._SCHEDULED_STANDING_CODES,
        )
        self.assertEqual(
            frozenset(
                {
                    "step_output_unrecognised",
                    "step_killed",
                    "held_for_review",
                    "completion_incomplete",
                    "completion_no_orders",
                    "standing_action_escalated",
                    "standing_state_invalid",
                    "state_write_failed",
                    "secrets_missing",
                    "scheduled_lock_unavailable",
                }
            ),
            evidence._SCHEDULED_FAILURE_CODES,
        )
        self.assertEqual(frozenset({"list", "delete"}), evidence._RETENTION_MODES)
        self.assertEqual(frozenset({"superseded", "report", "run", "temp"}), evidence._RETENTION_KINDS)
        self.assertEqual(
            frozenset(
                {
                    "would_delete",
                    "deleted",
                    "kept_within_keep",
                    "kept_too_recent",
                    "kept_changed",
                    "kept_latest_proof",
                    "anomaly",
                }
            ),
            evidence._RETENTION_DISPOSITIONS,
        )

    def test_the_scheduled_failure_codes_are_disjoint_from_reasons_and_stages(self):
        reasons = {reason.value for reason in evidence.ReasonCode}
        stages = {stage.value for stage in evidence.Stage}
        self.assertEqual(set(), evidence._SCHEDULED_FAILURE_CODES & reasons)
        self.assertEqual(set(), evidence._SCHEDULED_FAILURE_CODES & stages)

    # -- run_finished

    def test_run_finished_renders_the_pinned_keys(self):
        self.assertEqual(
            {
                "event",
                "outcome",
                "exit_code",
                "steps",
                "failure_codes",
                "standing_codes",
                "failed_order_ids",
                "standing_order_ids",
                "failed_order_count",
                "standing_action_count",
                "report_directory",
            },
            set(self._success(self._run_finished())),
        )

    def test_run_finished_exit_code_must_match_the_outcome(self):
        for outcome, code in evidence._SCHEDULED_OUTCOME_EXIT_CODES.items():
            wrong = code + 1
            with self.subTest(outcome=outcome):
                with self.assertRaises(ValueError):
                    self._run_finished(
                        outcome=outcome,
                        exit_code=wrong,
                        failure_codes=("step_killed",),
                        standing_action_count=1,
                    )

    def test_run_finished_refuses_unknown_codes_and_outcomes(self):
        for overrides in (
            {"failure_codes": ("not_a_code",), "outcome": "failed", "exit_code": 1},
            {"standing_codes": ("not_a_standing_code",)},
            {"steps": (("retention", "exploded"),)},
            {"steps": (("not_a_step", "ok"),)},
            {"outcome": "not_an_outcome"},
        ):
            with self.subTest(overrides=overrides):
                with self.assertRaises(ValueError):
                    self._run_finished(**overrides)

    def test_run_finished_completed_cannot_carry_a_failure_code_or_standing_count(self):
        with self.assertRaises(ValueError):
            self._run_finished(failure_codes=("step_killed",))
        with self.assertRaises(ValueError):
            self._run_finished(standing_action_count=1)

    def test_run_finished_failed_needs_a_failure_code(self):
        with self.assertRaises(ValueError):
            self._run_finished(outcome="failed", exit_code=1)
        rendered = self._success(
            self._run_finished(outcome="failed", exit_code=1, failure_codes=("retention_anomaly",))
        )
        self.assertEqual(["retention_anomaly"], rendered["failure_codes"])

    def test_run_finished_lists_come_back_sorted_and_deduplicated(self):
        rendered = self._success(
            self._run_finished(
                outcome="failed",
                exit_code=1,
                failure_codes=("step_killed", "held_for_review", "step_killed"),
                failed_order_ids=("ZZ9", "A1", "ZZ9"),
            )
        )
        self.assertEqual(["held_for_review", "step_killed"], rendered["failure_codes"])
        self.assertEqual(["A1", "ZZ9"], rendered["failed_order_ids"])
        self.assertEqual(2, rendered["failed_order_count"])

    def test_run_finished_report_directory_none_renders_not_applicable(self):
        self.assertEqual("not_applicable", self._success(self._run_finished())["report_directory"])
        self.assertEqual(
            self.REPORT,
            self._success(self._run_finished(report_directory=self.REPORT))["report_directory"],
        )

    # -- artifact_retention_finished

    def test_retention_finished_renders_the_pinned_keys(self):
        self.assertEqual(
            {
                "event",
                "mode",
                "keep_superseded",
                "report_retention_days",
                "run_retention_days",
                "reviewed_count",
                "candidate_count",
                "candidate_bytes",
                "deleted_count",
                "deleted_bytes",
                "anomaly_count",
            },
            set(self._success(self._finished())),
        )

    def test_retention_finished_count_orderings(self):
        for overrides in (
            {"candidate_count": 5},  # more candidates than reviewed
            {"anomaly_count": 5},
            {"mode": "delete", "deleted_count": 3},  # more deleted than candidates
            {"mode": "delete", "deleted_bytes": 301},
            {"mode": "list", "deleted_count": 1},  # a list run deletes nothing
            {"mode": "list", "deleted_bytes": 1},
            {"mode": "unknown"},
            {"reviewed_count": -1},
            {"keep_superseded": True},
        ):
            with self.subTest(overrides=overrides):
                with self.assertRaises(ValueError):
                    self._finished(**overrides)
        self.assertEqual(
            2,
            self._success(self._finished(mode="delete", deleted_count=2, deleted_bytes=300))[
                "deleted_count"
            ],
        )

    # -- artifact_retention_reviewed

    def test_retention_reviewed_renders_the_pinned_keys(self):
        self.assertEqual(
            {
                "event": "artifact_retention_reviewed",
                "kind": "superseded",
                "disposition": "would_delete",
                "name": self.SUPERSEDED,
                "order_id": "A1B2C3",
                "byte_count": 120,
            },
            self._success(self._reviewed()),
        )
        self.assertEqual(
            {
                "event": "artifact_retention_reviewed",
                "kind": "report",
                "disposition": "kept_too_recent",
                "name": self.REPORT,
                "order_id": "not_applicable",
                "byte_count": 7,
            },
            self._success(
                self._reviewed(
                    kind="report",
                    disposition="kept_too_recent",
                    name=self.REPORT,
                    order_id=None,
                    byte_count=7,
                )
            ),
        )

    def test_retention_reviewed_renders_run_and_temp_lines(self):
        self.assertEqual(
            {
                "event": "artifact_retention_reviewed",
                "kind": "run",
                "disposition": "kept_latest_proof",
                "name": self.RUN,
                "order_id": "A1B2C3",
                "byte_count": 12,
            },
            self._success(
                self._reviewed(kind="run", disposition="kept_latest_proof", name=self.RUN, byte_count=12)
            ),
        )
        self.assertEqual(
            {
                "event": "artifact_retention_reviewed",
                "kind": "temp",
                "disposition": "would_delete",
                "name": self.TEMP,
                "order_id": "ZZ9",
                "byte_count": 300,
            },
            self._success(
                self._reviewed(kind="temp", name=self.TEMP, order_id="ZZ9", byte_count=300)
            ),
        )

    def test_run_and_temp_lines_refuse_bad_values(self):
        for overrides in (
            {"kind": "run", "order_id": None},  # a run needs its order
            {"kind": "temp", "name": self.TEMP, "order_id": None},
            {"kind": "run", "name": "2026112T035401Z"},  # not strict, not an anomaly
            {"kind": "run", "name": "20261123T035401z"},
            {"kind": "run", "name": self.REPORT},  # a report name under the run kind
            {"kind": "run", "name": self.TEMP},  # a temp name under the run kind
            {"kind": "temp", "name": self.RUN},  # a run name under the temp kind
            {"kind": "temp", "name": ".tmp-2026112T035401Z"},
            {"kind": "temp", "name": ".tmp-20261123T035401Z/.."},
            {"kind": "run", "name": "../20261123T035401Z"},
            {"kind": "run", "name": self.RUN + "\n"},
            {"kind": "run", "name": self.RUN, "order_id": "A-B"},
            {"kind": "superseded", "name": self.RUN},
            {"kind": "report", "name": self.TEMP, "order_id": None},
        ):
            with self.subTest(overrides=overrides):
                with self.assertRaises(ValueError):
                    self._reviewed(**{**{"name": self.RUN}, **overrides})

    def test_an_anomalous_run_or_temp_name_needs_no_order_and_is_rendered_safely(self):
        for kind in ("run", "temp"):
            for raw, rendered in (
                ("scratch", "scratch"),
                ("not-an-order!", "unrenderable_name"),
                (".tmp-2026112T035401Z", ".tmp-2026112T035401Z"),
                ("a/b", "unrenderable_name"),
            ):
                with self.subTest(kind=kind, raw=raw):
                    event = self._success(
                        self._reviewed(kind=kind, disposition="anomaly", name=raw, order_id=None, byte_count=0)
                    )
                    self.assertEqual((rendered, "anomaly", "not_applicable"), (event["name"], event["disposition"], event["order_id"]))

    def test_retention_reviewed_refuses_bad_values(self):
        for overrides in (
            {"kind": "runs"},
            {"disposition": "vanished"},
            {"name": "superseded-2026112T041025612568Z"},  # not strict, not an anomaly
            {"name": self.REPORT},  # a report name under the superseded kind
            {"name": "../superseded-20261123T041025612568Z"},
            {"order_id": "A-B"},
            {"order_id": "a/b"},
            {"byte_count": -1},
            {"byte_count": True},
            {"kind": "report", "name": self.SUPERSEDED, "order_id": None},
        ):
            with self.subTest(overrides=overrides):
                with self.assertRaises(ValueError):
                    self._reviewed(**overrides)

    def test_an_anomalous_name_goes_through_render_drop_file_name(self):
        for raw, rendered in (
            ("superseded-20261123T0410256Z", "superseded-20261123T0410256Z"),
            ("superseded-2026/../etc", "unrenderable_name"),
            ("superseded-\n", "unrenderable_name"),
            ("superseded-\u2026", "unrenderable_name"),
            ("x" * 65, "unrenderable_name"),
            ("", "unrenderable_name"),
        ):
            with self.subTest(raw=raw):
                event = self._success(
                    self._reviewed(disposition="anomaly", name=raw, order_id=None, byte_count=0)
                )
                self.assertEqual(rendered, event["name"])
                self.assertEqual("anomaly", event["disposition"])

    # -- nothing the three new events print can carry a path, URL or identity

    def test_the_three_new_events_carry_no_forbidden_text(self):
        events = (
            self._run_finished(),
            self._run_finished(
                outcome="failed",
                exit_code=1,
                failure_codes=("retention_anomaly", "step_killed"),
                failed_order_ids=("A1B2C3",),
                report_directory=self.REPORT,
            ),
            self._finished(),
            self._reviewed(),
            self._reviewed(kind="report", disposition="deleted", name=self.REPORT, order_id=None),
            self._reviewed(disposition="anomaly", name="a/b", order_id=None, byte_count=0),
            self._reviewed(kind="run", disposition="kept_latest_proof", name=self.RUN),
            self._reviewed(kind="temp", name=self.TEMP, order_id="ZZ9"),
        )
        for event in events:
            rendered = json.dumps(dict(event))
            with self.subTest(event=dict(event)["event"]):
                for forbidden in ("/", "http", "graph_message_id", "subject", "url"):
                    self.assertNotIn(forbidden, rendered)


class Phase14VocabularyTest(unittest.TestCase):
    """14-01: the two database disk reasons and the gate's closed sets,
    pinned as literals so a drift in this module breaks a test."""

    NEW_REASONS = {
        "database_insufficient_space": (
            "batch",
            "free_disk_space_on_the_database_server_then_rerun",
        ),
        "database_free_space_unmeasurable": (
            "batch",
            "check_the_database_disk_check_settings_then_rerun",
        ),
    }

    def _failure(self, event):
        stream = io.StringIO()
        evidence.render_failure(event, stream=stream)
        return json.loads(stream.getvalue())

    def test_there_are_exactly_two_new_reasons(self):
        self.assertEqual(2, len(self.NEW_REASONS))

    def test_the_new_reasons_extend_the_closed_vocabulary(self):
        vocabulary = evidence.reason_stage_vocabulary()
        for reason, (stage, _hint) in self.NEW_REASONS.items():
            self.assertEqual(stage, vocabulary.get(reason))

    def test_each_new_reason_renders_exactly_event_stage_reason_hint(self):
        for reason, (stage, hint) in self.NEW_REASONS.items():
            self.assertEqual(
                {"event": "failure", "hint": hint, "reason": reason, "stage": stage},
                self._failure(evidence.SafeFailure(evidence.ReasonCode(reason))),
            )

    def test_the_vocabulary_totals_are_24_stages_and_97_reasons(self):
        self.assertEqual(24, len(list(evidence.Stage)))
        self.assertEqual(97, len(list(evidence.ReasonCode)))

    def test_the_database_disk_closed_sets_are_pinned(self):
        self.assertEqual(
            frozenset({"off", "local", "system_stats", "budget"}),
            evidence._DATABASE_DISK_MODES,
        )
        self.assertEqual(
            frozenset({"free", "budget", "not_checked"}),
            evidence._DATABASE_SPACE_KINDS,
        )
        self.assertEqual(
            frozenset({"passed", "insufficient", "unmeasurable"}),
            evidence._DATABASE_SPACE_OUTCOMES,
        )


if __name__ == "__main__":
    unittest.main()
