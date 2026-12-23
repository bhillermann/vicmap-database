"""Closed, disclosure-safe JSON Lines evidence for artifact acquisition."""

from __future__ import annotations

import hashlib
import ipaddress
import json
import math
import re
import sys
from collections.abc import Callable, Iterator, Mapping
from datetime import datetime, timezone
from enum import Enum
from types import MappingProxyType
from typing import TextIO


_HEX_LOWER = re.compile(r"[0-9a-f]+")
_HEX_64 = re.compile(r"[0-9a-f]{64}")
_ORDER_ID = re.compile(r"[A-Za-z0-9]+")
# WR-06: mirrors staging._HOSTNAME/read_mailbox._HOSTNAME exactly (253-byte
# total bound, per-label DNS structure) rather than the looser pattern this
# module used to carry -- this is the last safety net before an
# operator-facing value is written into the event stream, so it should not
# be looser than the validators that, today, are its only callers.
_HOST = re.compile(
    r"(?=.{1,253}\Z)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+"
    r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
)
# D-100: report.report_directory_name's exact shape (%Y%m%dT%H%M%S%fZ).
_REPORT_DIRECTORY_NAME = re.compile(r"[0-9]{8}T[0-9]{12}Z")
_MIN_FINGERPRINT_HEX_CHARS = 8
_MAX_FINGERPRINT_HEX_CHARS = 64

# D-61: server-controlled identity text (version(), PostGIS_Full_Version())
# rendered in clear, bounded to printable ASCII with no control characters
# so a hostile or malformed server banner cannot inject newlines into the
# JSON Lines stream or smuggle unbounded text into operator output. 1024 (not
# the original 200) is the bound: a real PostGIS_Full_Version() string on a
# live PostgreSQL 17.5/PostGIS 3.5.2 server observed during 03-04's live
# verification is 345 characters (it enumerates GEOS/PROJ/LIBXML/LIBJSON/
# LIBPROTOBUF/WAGYU versions plus PROJ's writable-directory and DB paths) --
# 200 rejected genuine server output as a raw ValueError, not a closed
# failure. 1024 stays a finite bound, just one wide enough for real banners.
_SERVER_VERSION_TEXT = re.compile(r"[ -~]{1,1024}")
_GEOMETRY_TYPE_NAME = re.compile(r"[A-Z]{1,32}")

# D-43: staging.diagnostics_path's own deterministic shape
# ("db_load_{staging_table}.stderr"), where {staging_table} is already a
# safe scalar (_TARGET_TABLE below). This is a bare file *name*, never a
# path -- SafeFailure.diagnostics_file exists precisely so the operator's
# failure line can name the file without carrying its directory or content.
_DIAGNOSTICS_FILENAME = re.compile(r"db_load_[a-z][a-z0-9_]*\.stderr")

# D-138/D-144: a drop-folder entry's bare *name* (never a path) may be shown
# only when every character is in this small printable ASCII set and it is at
# most 64 characters long; anything else renders as the literal below
# (precedent: report._render_sender and UNRENDERABLE_SENDER).
_DROP_FILE_NAME = re.compile(r"[A-Za-z0-9_.() -]{1,64}")
UNRENDERABLE_DROP_FILE_NAME = "unrenderable_name"
_DROP_IGNORE_REASONS = frozenset({"name_not_exact", "not_a_regular_file"})
_ZIP_INTAKES = frozenset({"file", "drop_folder"})


def _require_fingerprint_length(expected_length: int) -> int:
    if (
        isinstance(expected_length, bool)
        or not isinstance(expected_length, int)
        or not (_MIN_FINGERPRINT_HEX_CHARS <= expected_length <= _MAX_FINGERPRINT_HEX_CHARS)
    ):
        raise ValueError(
            "fingerprint length must be an int between "
            f"{_MIN_FINGERPRINT_HEX_CHARS} and {_MAX_FINGERPRINT_HEX_CHARS}"
        )
    return expected_length


class Stage(str, Enum):
    CONFIGURATION = "configuration"
    GRAPH_AUTHENTICATION = "graph_authentication"
    MAILBOX_ACCESS = "mailbox_access"
    SCAN = "scan"
    CANDIDATE = "candidate"
    DOWNLOAD = "download"
    ARTIFACT_WRITE = "artifact_write"
    INTERNAL = "internal"
    ARTIFACT_VERIFY = "artifact_verify"
    EXTRACTION = "extraction"
    DISCOVERY = "discovery"
    NAMING = "naming"
    MANIFEST = "manifest"
    DB_PREFLIGHT = "db_preflight"
    DB_LOAD = "db_load"
    DB_VALIDATION = "db_validation"
    DB_STAGING_DDL = "db_staging_ddl"
    DB_AUDIT = "db_audit"
    DB_PUBLISH = "db_publish"
    DB_READER_VERIFY = "db_reader_verify"
    # D-91: summary assembly and write boundary (05.1). The success event
    # SuccessEvent.publication_summary shares this string as its "event"
    # value, never its "stage" -- no literal key collision in either
    # rendered JSON object.
    PUBLICATION_SUMMARY = "publication_summary"
    # D-100/D-104: the inventory report write boundary (06). The success
    # event SuccessEvent.inventory_report_written uses a different string
    # as its "event" value, so the two never collide in a rendered object.
    INVENTORY_REPORT = "inventory_report"
    # D-140/D-146: operator-zip intake (08). The success events
    # operator_zip_ingested, zip_drop_file_ignored and
    # zip_drop_folder_processed never use this string as their "event" value.
    ZIP_INTAKE = "zip_intake"
    # Phase 9 (D-157/D-164/D-171): the batch orchestrator's run-level and
    # per-order boundaries. The batch_* and audit_* success-event values
    # never equal this string, so the two never collide in a rendered object.
    BATCH = "batch"


class ReasonCode(str, Enum):
    CONFIG_INVALID = "config_invalid"
    GRAPH_AUTH_FAILED = "graph_auth_failed"
    MAILBOX_ACCESS_FAILED = "mailbox_access_failed"
    GRAPH_SCAN_FAILED = "graph_scan_failed"
    CANDIDATE_NONE = "candidate_none"
    CANDIDATE_AMBIGUOUS = "candidate_ambiguous"
    ORDER_ID_MISMATCH = "order_id_mismatch"
    ORIGIN_UNAUTHENTICATED = "origin_unauthenticated"
    DOWNLOAD_URL_REJECTED = "download_url_rejected"
    DOWNLOAD_REDIRECT_REJECTED = "download_redirect_rejected"
    DOWNLOAD_EXPIRED_OR_MISSING = "download_expired_or_missing"
    DOWNLOAD_TIMEOUT = "download_timeout"
    DOWNLOAD_TOO_LARGE = "download_too_large"
    DOWNLOAD_HTTP_FAILED = "download_http_failed"
    ARTIFACT_WRITE_FAILED = "artifact_write_failed"
    INTERNAL_FAILURE = "internal_failure"
    ARTIFACT_CHECKSUM_MISMATCH = "artifact_checksum_mismatch"
    PROVENANCE_UNAVAILABLE = "provenance_unavailable"
    ARCHIVE_TRAVERSAL_REJECTED = "archive_traversal_rejected"
    ARCHIVE_UNSAFE_MEMBER_REJECTED = "archive_unsafe_member_rejected"
    ARCHIVE_CEILING_EXCEEDED = "archive_ceiling_exceeded"
    ARCHIVE_UNREADABLE = "archive_unreadable"
    RUN_DIRECTORY_WRITE_FAILED = "run_directory_write_failed"
    UNSUPPORTED_FORMAT = "unsupported_format"
    DELIVERY_EMPTY = "delivery_empty"
    LAYER_UNREADABLE = "layer_unreadable"
    LAYER_EMPTY = "layer_empty"
    GEOMETRY_TYPE_UNRESOLVED = "geometry_type_unresolved"
    CRS_UNRESOLVED = "crs_unresolved"
    LAYER_SCHEMA_INCOMPLETE = "layer_schema_incomplete"
    TABLE_NAME_INVALID = "table_name_invalid"
    TABLE_NAME_COLLISION = "table_name_collision"
    MANIFEST_WRITE_FAILED = "manifest_write_failed"
    MANIFEST_UNREADABLE = "manifest_unreadable"
    MANIFEST_DIGEST_MISMATCH = "manifest_digest_mismatch"
    DB_CONNECTION_FAILED = "db_connection_failed"
    DB_POSTGIS_UNAVAILABLE = "db_postgis_unavailable"
    DB_TARGET_SRID_UNRESOLVED = "db_target_srid_unresolved"
    DB_PRIVILEGE_DENIED = "db_privilege_denied"
    DB_LOAD_FAILED = "db_load_failed"
    DB_VALIDATION_QUERY_FAILED = "db_validation_query_failed"
    DB_ROW_COUNT_MISMATCH = "db_row_count_mismatch"
    DB_SRID_MISMATCH = "db_srid_mismatch"
    DB_GEOMETRY_TYPE_MISMATCH = "db_geometry_type_mismatch"
    DB_GEOMETRY_REPAIR_CHANGED_TYPE = "db_geometry_repair_changed_type"
    DB_GEOMETRY_REPAIR_INCOMPLETE = "db_geometry_repair_incomplete"
    DB_STAGING_DDL_FAILED = "db_staging_ddl_failed"
    DB_AUDIT_PRIVILEGE_DENIED = "db_audit_privilege_denied"
    DB_AUDIT_RECORD_FAILED = "db_audit_record_failed"
    PUB_VALIDATION_MISSING = "pub_validation_missing"
    PUB_PROMOTION_FAILED = "pub_promotion_failed"
    READER_ROLE_UNAVAILABLE = "reader_role_unavailable"
    READER_VERIFICATION_FAILED = "reader_verification_failed"
    READER_WRITE_NOT_DENIED = "reader_write_not_denied"
    # 05.1 (D-87/D-90/D-91): the resume-path vocabulary extension.
    PUB_GENERATION_SUPERSEDED = "pub_generation_superseded"
    PUB_GENERATION_AMBIGUOUS = "pub_generation_ambiguous"
    DB_AUDIT_READ_FAILED = "db_audit_read_failed"
    PUB_SUMMARY_FAILED = "pub_summary_failed"
    # Phase 6 (D-98/D-104): inventory-only run failures.
    INVENTORY_REPORT_WRITE_FAILED = "inventory_report_write_failed"
    BATCH_PROCESSING_NOT_IMPLEMENTED = "batch_processing_not_implemented"
    # Phase 7 (D-123/D-125/D-118/D-121): replace guard and adoption.
    PUB_TARGET_UNOWNED = "pub_target_unowned"
    PUB_TARGET_OWNED_BY_OTHER_ORDER = "pub_target_owned_by_other_order"
    ADOPT_NOT_INTERACTIVE = "adopt_not_interactive"
    ADOPT_TARGET_CHANGED = "adopt_target_changed"
    # Review WR-01: a legacy table whose geometry column has no SRID (0).
    ADOPT_GEOMETRY_UNCONSTRAINED = "adopt_geometry_unconstrained"
    # Review WR-02: the target name is held by a relation adoption can never list.
    PUB_TARGET_NOT_A_TABLE = "pub_target_not_a_table"
    # Phase 8 (D-140 to D-152): operator-zip intake.
    ZIP_ORDER_DOWNLOADABLE = "zip_order_downloadable"
    ZIP_ORDER_NO_READY_NOTIFICATION = "zip_order_no_ready_notification"
    ZIP_ORDER_ISSUE = "zip_order_issue"
    ZIP_ORDER_NOT_IN_INBOX = "zip_order_not_in_inbox"
    ZIP_ORDER_NEEDS_REVIEW = "zip_order_needs_review"
    ZIP_ORDER_NEWER_UNAUTHENTICATED = "zip_order_newer_unauthenticated"
    ZIP_FILENAME_INVALID = "zip_filename_invalid"
    ZIP_ORDER_ID_MISMATCH = "zip_order_id_mismatch"
    ZIP_SOURCE_INVALID = "zip_source_invalid"
    ZIP_NOT_A_ZIP = "zip_not_a_zip"
    ZIP_EXCEEDS_CEILINGS = "zip_exceeds_ceilings"
    ZIP_COPY_MISMATCH = "zip_copy_mismatch"
    ZIP_DROP_DIR_NOT_CONFIGURED = "zip_drop_dir_not_configured"
    ZIP_DROP_DIR_UNREADABLE = "zip_drop_dir_unreadable"
    ZIP_DROP_DIR_NOT_WRITABLE = "zip_drop_dir_not_writable"
    ZIP_DROP_FILE_NOT_REMOVED = "zip_drop_file_not_removed"
    # Phase 9 (D-154 to D-180): batch orchestrator.
    BATCH_LOCK_HELD = "batch_lock_held"
    BATCH_LOCK_UNAVAILABLE = "batch_lock_unavailable"
    BATCH_LOCK_LOST = "batch_lock_lost"
    BATCH_ORDER_NOT_IN_INBOX = "batch_order_not_in_inbox"
    BATCH_REVIEW_ACK_UNMATCHED = "batch_review_ack_unmatched"
    BATCH_REPORT_WRITE_FAILED = "batch_report_write_failed"
    BATCH_INSUFFICIENT_SPACE_FOR_DOWNLOAD = "batch_insufficient_space_for_download"
    BATCH_INSUFFICIENT_SPACE_FOR_UNPACK = "batch_insufficient_space_for_unpack"
    BATCH_ARTIFACT_ORDER_CONFLICT = "batch_artifact_order_conflict"
    BATCH_CLEANUP_FAILED = "batch_cleanup_failed"
    # Phase 14 (D-255 to D-263): the database disk gate.
    DATABASE_INSUFFICIENT_SPACE = "database_insufficient_space"
    DATABASE_FREE_SPACE_UNMEASURABLE = "database_free_space_unmeasurable"
    # Phase 10 (D-185, D-190): the baseline completion check.
    COMPLETION_REPORT_WRITE_FAILED = "completion_report_write_failed"
    # Phase 11 (D-210, D-215): artifact retention.
    RETENTION_ANOMALY = "retention_anomaly"
    RETENTION_DELETE_FAILED = "retention_delete_failed"


_FAILURE_POLICY = MappingProxyType(
    {
        ReasonCode.CONFIG_INVALID: (
            Stage.CONFIGURATION,
            "review_non_secret_configuration",
        ),
        ReasonCode.GRAPH_AUTH_FAILED: (
            Stage.GRAPH_AUTHENTICATION,
            "verify_application_credentials_and_permissions",
        ),
        ReasonCode.MAILBOX_ACCESS_FAILED: (
            Stage.MAILBOX_ACCESS,
            "verify_mailbox_identity_and_resource_scope",
        ),
        ReasonCode.GRAPH_SCAN_FAILED: (
            Stage.SCAN,
            "retry_bounded_mailbox_scan",
        ),
        ReasonCode.CANDIDATE_NONE: (
            Stage.CANDIDATE,
            "request_a_current_ready_delivery",
        ),
        ReasonCode.CANDIDATE_AMBIGUOUS: (
            Stage.CANDIDATE,
            "review_ready_message_against_policy",
        ),
        ReasonCode.ORDER_ID_MISMATCH: (
            Stage.CANDIDATE,
            "review_order_identity_without_bypassing_policy",
        ),
        ReasonCode.ORIGIN_UNAUTHENTICATED: (
            Stage.CANDIDATE,
            "review_message_authentication_without_bypassing_policy",
        ),
        ReasonCode.DOWNLOAD_URL_REJECTED: (
            Stage.DOWNLOAD,
            "review_target_without_broadening_allowlist",
        ),
        ReasonCode.DOWNLOAD_REDIRECT_REJECTED: (
            Stage.DOWNLOAD,
            "review_redirect_without_broadening_allowlist",
        ),
        ReasonCode.DOWNLOAD_EXPIRED_OR_MISSING: (
            Stage.DOWNLOAD,
            "request_a_fresh_delivery",
        ),
        ReasonCode.DOWNLOAD_TIMEOUT: (
            Stage.DOWNLOAD,
            "retry_when_transport_is_available",
        ),
        ReasonCode.DOWNLOAD_TOO_LARGE: (
            Stage.DOWNLOAD,
            "review_artifact_size_policy",
        ),
        ReasonCode.DOWNLOAD_HTTP_FAILED: (
            Stage.DOWNLOAD,
            "retry_or_request_a_fresh_delivery",
        ),
        ReasonCode.ARTIFACT_WRITE_FAILED: (
            Stage.ARTIFACT_WRITE,
            "review_destination_and_preserve_existing_artifact",
        ),
        ReasonCode.INTERNAL_FAILURE: (
            Stage.INTERNAL,
            "review_safe_diagnostics_and_retry",
        ),
        ReasonCode.ARTIFACT_CHECKSUM_MISMATCH: (
            Stage.ARTIFACT_VERIFY,
            "request_a_fresh_delivery",
        ),
        ReasonCode.PROVENANCE_UNAVAILABLE: (
            Stage.ARTIFACT_VERIFY,
            "supply_phase_one_provenance_before_retrying",
        ),
        ReasonCode.ARCHIVE_TRAVERSAL_REJECTED: (
            Stage.EXTRACTION,
            "review_delivery_without_bypassing_extraction_guards",
        ),
        ReasonCode.ARCHIVE_UNSAFE_MEMBER_REJECTED: (
            Stage.EXTRACTION,
            "review_delivery_without_bypassing_extraction_guards",
        ),
        ReasonCode.ARCHIVE_CEILING_EXCEEDED: (
            Stage.EXTRACTION,
            "review_extraction_ceiling_policy",
        ),
        ReasonCode.ARCHIVE_UNREADABLE: (
            Stage.EXTRACTION,
            "request_a_fresh_delivery",
        ),
        ReasonCode.RUN_DIRECTORY_WRITE_FAILED: (
            Stage.EXTRACTION,
            "review_run_root_and_preserve_existing_runs",
        ),
        ReasonCode.UNSUPPORTED_FORMAT: (
            Stage.DISCOVERY,
            "review_supported_formats_without_broadening_allowlist",
        ),
        ReasonCode.DELIVERY_EMPTY: (
            Stage.DISCOVERY,
            "request_a_fresh_delivery",
        ),
        ReasonCode.LAYER_UNREADABLE: (
            Stage.DISCOVERY,
            "request_a_fresh_delivery",
        ),
        ReasonCode.LAYER_EMPTY: (
            Stage.DISCOVERY,
            "request_a_fresh_delivery",
        ),
        ReasonCode.GEOMETRY_TYPE_UNRESOLVED: (
            Stage.DISCOVERY,
            "request_a_fresh_delivery",
        ),
        ReasonCode.CRS_UNRESOLVED: (
            Stage.DISCOVERY,
            "request_a_fresh_delivery",
        ),
        ReasonCode.LAYER_SCHEMA_INCOMPLETE: (
            Stage.DISCOVERY,
            "request_a_fresh_delivery",
        ),
        ReasonCode.TABLE_NAME_INVALID: (
            Stage.NAMING,
            "review_layer_and_dataset_names_without_bypassing_normalization",
        ),
        ReasonCode.TABLE_NAME_COLLISION: (
            Stage.NAMING,
            "narrow_the_order_or_configure_a_crs_format_preference",
        ),
        ReasonCode.MANIFEST_WRITE_FAILED: (
            Stage.MANIFEST,
            "review_run_directory_permissions_and_retry",
        ),
        ReasonCode.MANIFEST_UNREADABLE: (
            Stage.MANIFEST,
            "regenerate_the_order_manifest",
        ),
        ReasonCode.MANIFEST_DIGEST_MISMATCH: (
            Stage.MANIFEST,
            "regenerate_the_order_manifest",
        ),
        ReasonCode.DB_CONNECTION_FAILED: (
            Stage.DB_PREFLIGHT,
            "verify_database_service_and_non_secret_connection_policy",
        ),
        ReasonCode.DB_POSTGIS_UNAVAILABLE: (
            Stage.DB_PREFLIGHT,
            "enable_the_postgis_extension_in_the_target_database",
        ),
        ReasonCode.DB_TARGET_SRID_UNRESOLVED: (
            Stage.DB_PREFLIGHT,
            "review_configured_target_srid",
        ),
        ReasonCode.DB_PRIVILEGE_DENIED: (
            Stage.DB_PREFLIGHT,
            "run_the_documented_provisioning_script_as_superuser",
        ),
        ReasonCode.DB_LOAD_FAILED: (
            Stage.DB_LOAD,
            "review_the_named_loader_diagnostic_file",
        ),
        ReasonCode.DB_VALIDATION_QUERY_FAILED: (
            Stage.DB_VALIDATION,
            "retry_validation_or_review_staging_table_directly",
        ),
        ReasonCode.DB_ROW_COUNT_MISMATCH: (
            Stage.DB_VALIDATION,
            "recheck_source_layer_against_manifest_feature_count",
        ),
        ReasonCode.DB_SRID_MISMATCH: (
            Stage.DB_VALIDATION,
            "review_configured_target_srid",
        ),
        ReasonCode.DB_GEOMETRY_TYPE_MISMATCH: (
            Stage.DB_VALIDATION,
            "review_declared_geometry_type",
        ),
        ReasonCode.DB_GEOMETRY_REPAIR_CHANGED_TYPE: (
            Stage.DB_VALIDATION,
            "review_source_geometry_before_reloading",
        ),
        ReasonCode.DB_GEOMETRY_REPAIR_INCOMPLETE: (
            Stage.DB_VALIDATION,
            "review_source_geometry_before_reloading",
        ),
        ReasonCode.DB_STAGING_DDL_FAILED: (
            Stage.DB_STAGING_DDL,
            "review_the_named_loader_diagnostic_file",
        ),
        # D-68/D-70: the DB_AUDIT boundary covers both the Phase 3 backfill
        # write and the Phase 4 gate read against vicmap_audit.
        ReasonCode.DB_AUDIT_PRIVILEGE_DENIED: (
            Stage.DB_AUDIT,
            "run_the_documented_provisioning_script_as_superuser",
        ),
        ReasonCode.DB_AUDIT_RECORD_FAILED: (
            Stage.DB_AUDIT,
            "retry_recording_validation_or_review_audit_schema",
        ),
        ReasonCode.PUB_VALIDATION_MISSING: (
            Stage.DB_AUDIT,
            "stage_and_validate_every_order_layer_before_publishing",
        ),
        # D-77 (EVID-02): the single promote/drop/rename/grant transaction
        # boundary -- any failure inside it (DDL error, name-discovery
        # mismatch, grant failure) surfaces here.
        ReasonCode.PUB_PROMOTION_FAILED: (
            Stage.DB_PUBLISH,
            "review_the_named_publish_boundary_and_retry",
        ),
        # D-74: the DB_READER_VERIFY boundary is the post-commit reader-role
        # proof -- READER_WRITE_NOT_DENIED carries the phase's most urgent
        # hint (immediate revocation, never a routine retry) because it
        # signals a broken grant model (T-04-07).
        ReasonCode.READER_ROLE_UNAVAILABLE: (
            Stage.DB_READER_VERIFY,
            "provision_the_reader_role_and_set_its_password",
        ),
        ReasonCode.READER_VERIFICATION_FAILED: (
            Stage.DB_READER_VERIFY,
            "review_reader_grants_and_published_tables",
        ),
        ReasonCode.READER_WRITE_NOT_DENIED: (
            Stage.DB_READER_VERIFY,
            "revoke_reader_write_immediately_grant_model_is_broken",
        ),
        # D-87: order-level classification (D-86) fail-closed outcomes.
        # Superseded means this run DID publish, but the live table has
        # since been replaced; ambiguous means the live state's provenance
        # cannot be proven at all. Both stage a fresh run, never a retry.
        ReasonCode.PUB_GENERATION_SUPERSEDED: (
            Stage.DB_PUBLISH,
            "nothing_to_resume_stage_a_fresh_run",
        ),
        ReasonCode.PUB_GENERATION_AMBIGUOUS: (
            Stage.DB_PUBLISH,
            "inspect_vicmap_and_vicmap_audit_then_stage_a_fresh_run",
        ),
        # D-90: any non-privilege vicmap_audit/catalog read failure during
        # classification or a post-commit re-read -- never pub_promotion_failed.
        ReasonCode.DB_AUDIT_READ_FAILED: (
            Stage.DB_AUDIT,
            "retry_audit_read_or_review_audit_schema",
        ),
        # D-91: the summary assembly and write boundary, replacing the
        # former fall-through to internal_failure.
        ReasonCode.PUB_SUMMARY_FAILED: (
            Stage.PUBLICATION_SUMMARY,
            "review_the_run_directory_then_rerun_publish_to_resume",
        ),
        # D-104: the inventory report is the deliverable, so a failed write
        # is a hard failure of the run, never a silent skip.
        ReasonCode.INVENTORY_REPORT_WRITE_FAILED: (
            Stage.INVENTORY_REPORT,
            "review_the_report_directory_then_rerun_inventory",
        ),
        # D-98: a bare run_baseline.py invocation is refused rather than
        # silently running inventory; Phase 9 adds the processing loop.
        ReasonCode.BATCH_PROCESSING_NOT_IMPLEMENTED: (
            Stage.CONFIGURATION,
            "rerun_with_inventory_only",
        ),
        # D-123: a live table with no ownership row is legacy; the replace
        # guard refuses it until the operator adopts it.
        ReasonCode.PUB_TARGET_UNOWNED: (
            Stage.DB_PUBLISH,
            "adopt_the_live_table_with_adopt_tables_then_republish",
        ),
        # WR-02: a view, foreign table, partition or extension-owned table
        # holds the name; adopt_tables cannot list it, so it is not adoptable.
        ReasonCode.PUB_TARGET_NOT_A_TABLE: (
            Stage.DB_PUBLISH,
            "resolve_the_non_table_relation_holding_the_target_name",
        ),
        # D-125: another order owns the table; never replaced silently.
        ReasonCode.PUB_TARGET_OWNED_BY_OTHER_ORDER: (
            Stage.DB_PUBLISH,
            "resolve_target_table_ownership_before_publishing",
        ),
        # D-124: adoption needs a human at a terminal, never a pipe.
        ReasonCode.ADOPT_NOT_INTERACTIVE: (
            Stage.CONFIGURATION,
            "run_adopt_tables_from_an_interactive_terminal",
        ),
        # D-121: covers both "facts changed since shown" and "owned since
        # shown": in both, the state the operator confirmed no longer holds.
        ReasonCode.ADOPT_TARGET_CHANGED: (
            Stage.DB_AUDIT,
            "rerun_adopt_tables_to_review_the_current_state",
        ),
        # WR-01: an unconstrained geometry column has no SRID to record or
        # re-check, so that one table is shown but never adopted.
        ReasonCode.ADOPT_GEOMETRY_UNCONSTRAINED: (
            Stage.DB_AUDIT,
            "constrain_the_geometry_column_srid_then_rerun_adopt_tables",
        ),
        # Phase 8 (D-140): one closed reason per non-expired inventory status.
        # None reuses ORDER_ID_MISMATCH, ARCHIVE_UNREADABLE or
        # ARTIFACT_CHECKSUM_MISMATCH, whose hints are wrong for an operator zip.
        ReasonCode.ZIP_ORDER_DOWNLOADABLE: (
            Stage.ZIP_INTAKE,
            "download_it_with_read_mailbox_while_the_link_is_estimated_live",
        ),
        ReasonCode.ZIP_ORDER_NO_READY_NOTIFICATION: (
            Stage.ZIP_INTAKE,
            "wait_for_a_trusted_ready_notification_for_this_order",
        ),
        ReasonCode.ZIP_ORDER_ISSUE: (
            Stage.ZIP_INTAKE,
            "review_the_order_issue_before_supplying_a_zip",
        ),
        ReasonCode.ZIP_ORDER_NOT_IN_INBOX: (
            Stage.ZIP_INTAKE,
            "check_the_order_id_against_the_inventory_report",
        ),
        # D-149: any anomaly, any note outside the allowlist, or a status
        # this code does not know refuses (fail closed).
        ReasonCode.ZIP_ORDER_NEEDS_REVIEW: (
            Stage.ZIP_INTAKE,
            "review_the_order_anomalies_in_the_inventory_report",
        ),
        # D-150 (STATE IN-01): a review prompt, not a permanent refusal.
        ReasonCode.ZIP_ORDER_NEWER_UNAUTHENTICATED: (
            Stage.ZIP_INTAKE,
            "review_the_newer_message_in_the_inventory_report",
        ),
        # D-142: the file itself.
        ReasonCode.ZIP_FILENAME_INVALID: (
            Stage.ZIP_INTAKE,
            "rename_the_file_to_exactly_order_id_dot_zip",
        ),
        ReasonCode.ZIP_ORDER_ID_MISMATCH: (
            Stage.ZIP_INTAKE,
            "pass_the_order_id_named_in_the_file_name",
        ),
        ReasonCode.ZIP_SOURCE_INVALID: (
            Stage.ZIP_INTAKE,
            "supply_a_readable_regular_file_outside_artifacts",
        ),
        ReasonCode.ZIP_NOT_A_ZIP: (
            Stage.ZIP_INTAKE,
            "supply_a_complete_zip_archive",
        ),
        # D-151: central-directory totals and the archive's own byte size.
        ReasonCode.ZIP_EXCEEDS_CEILINGS: (
            Stage.ZIP_INTAKE,
            "review_the_zip_against_the_shipped_ceilings",
        ),
        # D-134/D-136: the copy did not hash to the source's digest.
        ReasonCode.ZIP_COPY_MISMATCH: (
            Stage.ZIP_INTAKE,
            "retry_once_the_source_file_has_stopped_changing",
        ),
        # D-152: --drop-folder with no [operator_zips] drop_dir configured.
        ReasonCode.ZIP_DROP_DIR_NOT_CONFIGURED: (
            Stage.CONFIGURATION,
            "add_an_operator_zips_drop_dir_to_vicmap_toml",
        ),
        ReasonCode.ZIP_DROP_DIR_UNREADABLE: (
            Stage.ZIP_INTAKE,
            "check_the_drop_folder_exists_and_is_readable",
        ),
        # WR-01: the verified move cannot delete from a folder the operator
        # account cannot write, so the run is refused before anything is read.
        ReasonCode.ZIP_DROP_DIR_NOT_WRITABLE: (
            Stage.ZIP_INTAKE,
            "make_the_drop_folder_writable_by_the_operator_account",
        ),
        # WR-02 / D-178 (review IN-06): the zip was ingested but its drop file
        # is still there, for one of two causes the code cannot tell apart:
        # the file could not be deleted (a cause os.access cannot see), or
        # the operator replaced or re-saved it during the run, so it is no
        # longer the file that was copied. The next run would ingest it
        # again, so the operator must act (D-146 run failure), but the hint
        # must never send them to delete a file that may hold new content.
        ReasonCode.ZIP_DROP_FILE_NOT_REMOVED: (
            Stage.ZIP_INTAKE,
            "check_the_drop_folder_is_writable_and_the_file_unchanged_then_rerun",
        ),
        # Phase 9 (D-171): another batch holds the single-run lock.
        ReasonCode.BATCH_LOCK_HELD: (
            Stage.BATCH,
            "wait_for_the_running_batch_to_finish_then_rerun",
        ),
        # D-171: the lock file itself could not be opened or locked.
        ReasonCode.BATCH_LOCK_UNAVAILABLE: (
            Stage.BATCH,
            "check_the_runs_directory_is_a_writable_directory",
        ),
        # D-171: the session holding the database lock went away mid-run.
        ReasonCode.BATCH_LOCK_LOST: (
            Stage.BATCH,
            "check_the_database_connection_then_rerun",
        ),
        # D-157: --order named an order the scan did not find.
        ReasonCode.BATCH_ORDER_NOT_IN_INBOX: (
            Stage.CONFIGURATION,
            "check_the_order_id_against_the_latest_report",
        ),
        # D-156: --accept-review matched no flagged message (a stale flag).
        ReasonCode.BATCH_REVIEW_ACK_UNMATCHED: (
            Stage.CONFIGURATION,
            "copy_the_order_and_fingerprint_from_the_latest_report",
        ),
        # D-104 pattern: the batch report is a deliverable too.
        ReasonCode.BATCH_REPORT_WRITE_FAILED: (
            Stage.BATCH,
            "check_the_reports_directory_is_writable_then_rerun",
        ),
        # D-166 check 1: free space before a download.
        ReasonCode.BATCH_INSUFFICIENT_SPACE_FOR_DOWNLOAD: (
            Stage.BATCH,
            "free_disk_space_for_artifacts_then_rerun",
        ),
        # D-166 check 2: free space before unpacking; the zip is kept.
        ReasonCode.BATCH_INSUFFICIENT_SPACE_FOR_UNPACK: (
            Stage.BATCH,
            "free_disk_space_for_runs_then_rerun",
        ),
        # Pitfall 7: identical zip bytes already recorded for another order.
        ReasonCode.BATCH_ARTIFACT_ORDER_CONFLICT: (
            Stage.DB_AUDIT,
            "check_which_order_the_zip_belongs_to",
        ),
        # D-167: the publish is durable; only the unpacked delivery remains.
        ReasonCode.BATCH_CLEANUP_FAILED: (
            Stage.BATCH,
            "delete_the_unpacked_delivery_left_in_the_run_folder",
        ),
        # Phase 14, D-255: the database disk cannot hold this order's load.
        ReasonCode.DATABASE_INSUFFICIENT_SPACE: (
            Stage.BATCH,
            "free_disk_space_on_the_database_server_then_rerun",
        ),
        # Phase 14, D-260: the check could not measure, so it is broken, not full.
        ReasonCode.DATABASE_FREE_SPACE_UNMEASURABLE: (
            Stage.BATCH,
            "check_the_database_disk_check_settings_then_rerun",
        ),
        # Phase 10, D-185: the completion report is the deliverable.
        ReasonCode.COMPLETION_REPORT_WRITE_FAILED: (
            Stage.BATCH,
            "check_the_reports_directory_is_writable_then_rerun",
        ),
        # Phase 11, D-215: an entry retention will not judge is reported and
        # left alone; the operator tidies it and reruns.
        ReasonCode.RETENTION_ANOMALY: (
            Stage.BATCH,
            "review_the_retention_anomalies_then_rerun",
        ),
        ReasonCode.RETENTION_DELETE_FAILED: (
            Stage.BATCH,
            "check_the_retention_directories_are_writable_then_rerun",
        ),
    }
)


# Phase 14 (D-259, D-263): the database disk gate's closed sets. The four mode
# names are fixed by D-259 (the loader accepts system_stats and budget from
# plan 14-04); a space check is a free-space or a budget measurement, or was
# not checked; one measurement either passed, fell short or could not be made.
_DATABASE_DISK_MODES = frozenset({"off", "local", "system_stats", "budget"})
_DATABASE_SPACE_KINDS = frozenset({"free", "budget", "not_checked"})
_DATABASE_SPACE_OUTCOMES = frozenset({"passed", "insufficient", "unmeasurable"})


# Phase 9 closed sets. Each is mirrored exactly by a batch_plan enum
# (PlannedAction, OrderRunStatus, PlanReason) or by an audit column's closed
# values; tests pin that the sets and the enums agree.
_BATCH_PLANNED_ACTIONS = frozenset(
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
)
_BATCH_ORDER_STATUSES = frozenset(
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
)
_BATCH_PLAN_REASONS = frozenset(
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
)
_BATCH_RUN_RESULTS = frozenset({"completed", "completed_with_failures"})
# Review WR-03: prune_staging's closed vocabulary. A table is dropped only
# when its name is generated, it has no publication marker and it is older
# than the threshold; everything else is kept with the reason.
_STAGING_PRUNE_DISPOSITIONS = frozenset(
    {
        "would_drop",
        "dropped",
        "kept_not_generated",
        "kept_published",
        "kept_too_recent",
        "kept_changed",
    }
)
_STAGING_PRUNE_MODES = frozenset({"list", "drop"})
_STAGING_RUN_TS = re.compile(r"[0-9]{8}T[0-9]{6}Z")
_ARTIFACT_ORIGINS = frozenset({"email_download", "operator_zip"})
_OWNERSHIP_SOURCES = frozenset({"publish", "adoption"})

# Phase 10 closed sets (D-185, D-190). Each is mirrored exactly by an enum in
# completion.py; tests pin that the sets and the enums agree.
_COMPLETION_RESULTS = frozenset({"complete", "incomplete"})
_COMPLETION_SCAN_STATUSES = frozenset({"downloadable", "expired"})
_COMPLETION_INFORMATIONAL_STATUSES = frozenset(
    {"no_ready_notification", "order_issue"}
)
_COMPLETION_REASONS = frozenset(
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
_COMPLETION_NOTES = frozenset(
    {
        "newer_delivery_not_loaded",
        "delivery_comparison_unavailable",
        "estimate_unavailable",
    }
)
_COMPLETION_ACTIONS = frozenset(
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
_COMPLETION_ESTIMATE_STATES = frozenset({"matched", "mismatch", "unavailable"})
# Review WR-01: the one scan-wide operator action. It is not an order action, so
# it is not in _COMPLETION_ACTIONS and can never appear on an order line. "Mail
# the scan could not classify" is the scan's allowlisted_unrecognised_subject
# count; output names say "unclassified mail" so no output key or value carries
# the word "subject" (the events' no-message-identity guard).
_COMPLETION_SCAN_ACTIONS = frozenset({"review_unclassified_mail"})
_COMPLETION_READER_FAILURES = frozenset(
    {"select_denied", "table_missing", "query_failed"}
)
_COMPLETION_READER_LOGINS = frozenset({"ok", "failed", "not_run"})

# Phase 11 closed sets (D-194 to D-209): the scheduled cycle's run_finished
# vocabulary and the retention step's closing event. The full outcome
# vocabulary is defined here once so later plans add behaviour, not words.
_SCHEDULED_STEPS = frozenset({"retention", "batch", "completion", "staging_prune"})
_SCHEDULED_STEP_OUTCOMES = frozenset(
    {"ok", "standing", "failed", "skipped", "killed", "not_run"}
)
_SCHEDULED_OUTCOMES = frozenset(
    {
        "completed",
        "completed_with_standing_actions",
        "completed_with_skips",
        "skipped_lock_held",
        "failed",
        "preflight_failed",
        "killed",
    }
)
# 143 is 128 + SIGTERM: systemd treats any non-zero exit as a failed unit.
_SCHEDULED_OUTCOME_EXIT_CODES = MappingProxyType(
    {
        "completed": 0,
        "completed_with_standing_actions": 0,
        "completed_with_skips": 0,
        "skipped_lock_held": 0,
        "failed": 1,
        "preflight_failed": 1,
        "killed": 143,
    }
)
_SCHEDULED_STANDING_CODES = frozenset({"awaiting_operator_zip", "unclassified_mail"})
_SCHEDULED_FAILURE_CODES = frozenset(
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
)
_SCHEDULED_CLEAN_OUTCOMES = frozenset(
    {
        "completed",
        "completed_with_standing_actions",
        "completed_with_skips",
        "skipped_lock_held",
    }
)
# Phase 13 closed sets (D-236 to D-249, NOTIF-01): the failure notifier's
# one journal line. They are separate from ReasonCode on purpose: the
# ReasonCode count is pinned across the test suite, and the notifier's words
# are its own, as _SCHEDULED_FAILURE_CODES are the scheduled run's.
_NOTIFY_OUTCOMES = frozenset({"sent", "suppressed", "failed"})
_NOTIFY_FAILURE_CODES = frozenset(
    {"notify_send_failed", "notify_config_invalid", "notify_state_write_failed"}
)
_NOTIFY_RECORD_STATES = frozenset({"fresh", "stale", "unknown_result", "not_read"})
# systemd.exec's service result table plus skip-condition (research Pitfall 3
# and A4); "unknown" is added by notify_finished for an absent or invalid one.
_NOTIFY_SYSTEMD_RESULTS = frozenset(
    {
        "success",
        "protocol",
        "timeout",
        "exit-code",
        "signal",
        "core-dump",
        "watchdog",
        "exec-condition",
        "oom-kill",
        "start-limit-hit",
        "resources",
        "skip-condition",
    }
)
_NOTIFY_DEDUP_REASONS = frozenset(
    {
        "not_checked",
        "no_state",
        "state_unreadable",
        "fingerprint_changed",
        "healthy_run_since",
        "interval_elapsed",
        "repeat_within_interval",
    }
)
_RETENTION_MODES = frozenset({"list", "delete"})
# 11-05 adds runs/ retention (D-214): the run and temp kinds, and the
# D-216 disposition for an order's newest proof-only run directory.
_RETENTION_KINDS = frozenset({"superseded", "report", "run", "temp"})
_RETENTION_DISPOSITIONS = frozenset(
    {
        "would_delete",
        "deleted",
        "kept_within_keep",
        "kept_too_recent",
        "kept_changed",
        "kept_latest_proof",
        "anomaly",
    }
)
_SUPERSEDED_DIRECTORY_NAME = re.compile(r"superseded-[0-9]{8}T[0-9]{12}Z")
_TEMP_DIRECTORY_NAME = re.compile(r"\.tmp-[0-9]{8}T[0-9]{6}Z")


# D-57: a non-spatial layer's geometry, SRID, and extent checks are recorded
# as this exact literal -- never as passed.
NOT_APPLICABLE = "not_applicable"


def fingerprint(value: str, expected_length: int = 16) -> str:
    """Return the ``expected_length``-hex correlation fingerprint for one value."""

    if not isinstance(value, str) or not value:
        raise ValueError("fingerprint input must be a non-empty string")
    expected_length = _require_fingerprint_length(expected_length)
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:expected_length]


def mask_sender(sender: str) -> str:
    """Mask only the local part of one syntactically bounded sender address."""

    if not isinstance(sender, str) or sender.count("@") != 1:
        raise ValueError("sender must be one email address")
    local, domain = sender.split("@", 1)
    if not local or not domain or any(character.isspace() for character in sender):
        raise ValueError("sender must be one email address")
    if len(local) <= 2:
        masked_local = local[:1] + "*" * max(1, len(local) - 1)
    else:
        masked_local = local[0] + "*" * (len(local) - 2) + local[-1]
    return f"{masked_local}@{domain.casefold()}"


def reason_stage_vocabulary() -> dict[str, str]:
    """Return a reviewable copy of the complete closed reason/stage mapping."""

    return {reason.value: stage.value for reason, (stage, _) in _FAILURE_POLICY.items()}


def remediation_hint(reason: ReasonCode) -> str:
    if not isinstance(reason, ReasonCode):
        raise TypeError("reason must be a ReasonCode")
    return _FAILURE_POLICY[reason][1]


def _require_order_id(value: str) -> str:
    if not isinstance(value, str) or _ORDER_ID.fullmatch(value) is None:
        raise ValueError("order_id is not a safe scalar")
    return value


def _require_fingerprint(value: str, expected_length: int = 16) -> str:
    expected_length = _require_fingerprint_length(expected_length)
    if (
        not isinstance(value, str)
        or len(value) != expected_length
        or _HEX_LOWER.fullmatch(value) is None
    ):
        raise ValueError(
            f"fingerprint is not a {expected_length}-character lowercase hex value"
        )
    return value


def _require_count(value: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError("byte_count must be a non-negative integer")
    return value


# WR-06: mirrors staging._identifier's 63-byte bound (PostgreSQL's own
# NAMEDATALEN-1 limit) rather than the previously unbounded pattern.
_TARGET_TABLE = re.compile(r"[a-z][a-z0-9_]{0,62}")


def _require_target_table(value: str) -> str:
    if not isinstance(value, str) or _TARGET_TABLE.fullmatch(value) is None:
        raise ValueError("target table name is not a safe scalar")
    return value


def _require_diagnostics_filename(value: str) -> str:
    if not isinstance(value, str) or _DIAGNOSTICS_FILENAME.fullmatch(value) is None:
        raise ValueError("diagnostics file name is not a safe scalar")
    return value


def _require_server_version(value: str) -> str:
    if not isinstance(value, str) or _SERVER_VERSION_TEXT.fullmatch(value) is None:
        raise ValueError("server version text is not a safe scalar")
    return value


def _require_port(value: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not (1 <= value <= 65535):
        raise ValueError("port must be an int between 1 and 65535")
    return value


def _require_database_host(value: str) -> str:
    if isinstance(value, str) and _HOST.fullmatch(value) is not None:
        return value
    try:
        ipaddress.ip_address(value)
    except (ValueError, TypeError):
        raise ValueError("host is not a safe scalar") from None
    return value


def _require_geometry_type_or_not_applicable(value: str) -> str:
    if value == NOT_APPLICABLE:
        return value
    if not isinstance(value, str) or _GEOMETRY_TYPE_NAME.fullmatch(value) is None:
        raise ValueError("geometry type is not a safe scalar")
    return value


def _require_srid_or_not_applicable(value: int | str) -> int | str:
    if value == NOT_APPLICABLE:
        return value
    if isinstance(value, bool) or not isinstance(value, int) or not (1 <= value <= 998999):
        raise ValueError("srid must be an int between 1 and 998999, or not_applicable")
    return value


def _require_count_or_not_applicable(value: int | str) -> int | str:
    if value == NOT_APPLICABLE:
        return value
    return _require_count(value)


def _require_extent_or_not_applicable(
    value: tuple[float, float, float, float] | str,
) -> tuple[float, float, float, float] | str:
    if value == NOT_APPLICABLE:
        return value
    if not isinstance(value, tuple) or len(value) != 4:
        raise ValueError("extent must be a 4-tuple, or not_applicable")
    xmin, ymin, xmax, ymax = value
    for scalar in (xmin, ymin, xmax, ymax):
        if (
            isinstance(scalar, bool)
            or not isinstance(scalar, (int, float))
            or not math.isfinite(scalar)
        ):
            raise ValueError("extent values must be finite numbers")
    if xmin > xmax or ymin > ymax:
        raise ValueError("extent must be ordered (xmin<=xmax, ymin<=ymax)")
    return (float(xmin), float(ymin), float(xmax), float(ymax))


def render_drop_file_name(raw: object) -> str:
    """Return ``raw`` only if it is a safe bare file name, else the literal.

    Never a path: ``/`` is outside the character set, as are newlines,
    control characters and non-ASCII text (D-144).
    """

    if isinstance(raw, str) and _DROP_FILE_NAME.fullmatch(raw) is not None:
        return raw
    return UNRENDERABLE_DROP_FILE_NAME


def _require_utc_timestamp(value: datetime) -> str:
    """D-84: the same timezone-aware check ``SuccessEvent.candidate_selected``
    already applies, plus a fixed-width microsecond render -- the lossless
    precision contract against PostgreSQL ``timestamptz`` -- so a whole-second
    input still renders ``.000000+00:00`` rather than losing its trailing
    zeros to ``datetime.isoformat``'s default variable-width behaviour."""

    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("timestamp must be timezone-aware")
    return value.astimezone(timezone.utc).isoformat(timespec="microseconds")


def _require_closed(value: object, allowed: frozenset[str], name: str) -> str:
    """Return ``value`` as a plain ``str`` when it is in ``allowed``.

    A str-valued Enum member is accepted by its value, so batch_plan's enums
    and plain strings render identically.
    """

    if isinstance(value, Enum):
        value = value.value
    if not isinstance(value, str) or value not in allowed:
        raise ValueError(f"{name} is not in its closed set")
    return str.__str__(value)


_REASON_CODE_VALUES = frozenset(reason.value for reason in ReasonCode)


def _require_batch_reason(value: object) -> str:
    """A batch reason is a closed plan reason or any closed ReasonCode."""

    return _require_closed(
        value, _BATCH_PLAN_REASONS | _REASON_CODE_VALUES, "reason"
    )


def _sorted_unique(values: object, validate: Callable[[object], str]) -> list[str]:
    """Validate every item, then render the set sorted and de-duplicated."""

    if not isinstance(values, (tuple, list, frozenset, set)):
        raise ValueError("expected a collection")
    return sorted({validate(value) for value in values})


def _require_report_directory(value: object) -> str:
    if not isinstance(value, str) or _REPORT_DIRECTORY_NAME.fullmatch(value) is None:
        raise ValueError("report_directory is not a report timestamp name")
    return str.__str__(value)


class _SafeEvent(Mapping[str, object]):
    __slots__ = ("_fields",)

    def __init__(self, fields: dict[str, object]) -> None:
        self._fields = MappingProxyType(dict(fields))

    def __getitem__(self, key: str) -> object:
        return self._fields[key]

    def __iter__(self) -> Iterator[str]:
        return iter(self._fields)

    def __len__(self) -> int:
        return len(self._fields)

    def __repr__(self) -> str:
        return repr(dict(self._fields))


class SuccessEvent(_SafeEvent):
    @classmethod
    def candidate_selected(
        cls,
        *,
        order_id: str,
        received_at: datetime,
        sender: str,
        graph_message_id: str,
        fingerprint_hex_chars: int = 16,
    ) -> "SuccessEvent":
        if (
            not isinstance(received_at, datetime)
            or received_at.tzinfo is None
            or received_at.utcoffset() is None
        ):
            raise ValueError("received_at must be timezone-aware")
        received_utc = received_at.astimezone(timezone.utc)
        return cls(
            {
                "event": "candidate_selected",
                "order_id": _require_order_id(order_id),
                "received_at": received_utc.isoformat(),
                "sender": mask_sender(sender),
                "message_fingerprint": fingerprint(
                    graph_message_id, fingerprint_hex_chars
                ),
            }
        )

    @classmethod
    def download_target(
        cls,
        *,
        approved_hostname: str,
        path_fingerprint: str,
        fingerprint_hex_chars: int = 16,
    ) -> "SuccessEvent":
        if (
            not isinstance(approved_hostname, str)
            or approved_hostname != approved_hostname.casefold()
            or _HOST.fullmatch(approved_hostname) is None
        ):
            raise ValueError("approved hostname is not a safe scalar")
        return cls(
            {
                "event": "download_target",
                "host": approved_hostname,
                "path_fingerprint": _require_fingerprint(
                    path_fingerprint, fingerprint_hex_chars
                ),
            }
        )

    @classmethod
    def artifact_finalized(cls, *, byte_count: int, sha256: str) -> "SuccessEvent":
        if not isinstance(sha256, str) or _HEX_64.fullmatch(sha256) is None:
            raise ValueError("sha256 is not a complete lowercase SHA-256 value")
        return cls(
            {
                "event": "artifact_finalized",
                "byte_count": _require_count(byte_count),
                "sha256": sha256,
            }
        )

    @classmethod
    def artifact_verified(
        cls, *, order_id: str, byte_count: int, sha256: str
    ) -> "SuccessEvent":
        if not isinstance(sha256, str) or _HEX_64.fullmatch(sha256) is None:
            raise ValueError("sha256 is not a complete lowercase SHA-256 value")
        return cls(
            {
                "event": "artifact_verified",
                "order_id": _require_order_id(order_id),
                "byte_count": _require_count(byte_count),
                "sha256": sha256,
            }
        )

    @classmethod
    def archive_extracted(
        cls,
        *,
        order_id: str,
        member_count: int,
        total_byte_count: int,
        run_path_fingerprint: str,
        fingerprint_hex_chars: int = 16,
    ) -> "SuccessEvent":
        return cls(
            {
                "event": "archive_extracted",
                "order_id": _require_order_id(order_id),
                "member_count": _require_count(member_count),
                "total_byte_count": _require_count(total_byte_count),
                "run_path_fingerprint": _require_fingerprint(
                    run_path_fingerprint, fingerprint_hex_chars
                ),
            }
        )

    @classmethod
    def manifest_completed(
        cls,
        *,
        order_id: str,
        layer_count: int,
        companion_count: int,
        target_tables: tuple[str, ...],
        manifest_sha256: str,
        run_path_fingerprint: str,
        fingerprint_hex_chars: int = 16,
    ) -> "SuccessEvent":
        if not isinstance(target_tables, tuple) or not all(
            isinstance(table, str) for table in target_tables
        ):
            raise ValueError("target_tables must be a tuple of strings")
        validated_tables = [_require_target_table(table) for table in target_tables]
        if not isinstance(manifest_sha256, str) or _HEX_64.fullmatch(manifest_sha256) is None:
            raise ValueError("manifest_sha256 is not a complete lowercase SHA-256 value")
        return cls(
            {
                "event": "manifest_completed",
                "order_id": _require_order_id(order_id),
                "layer_count": _require_count(layer_count),
                "companion_count": _require_count(companion_count),
                "target_tables": validated_tables,
                "manifest_sha256": manifest_sha256,
                "run_path_fingerprint": _require_fingerprint(
                    run_path_fingerprint, fingerprint_hex_chars
                ),
            }
        )

    @classmethod
    def database_identity(
        cls,
        *,
        host: str,
        port: int,
        dbname: str,
        role: str,
        server_version: str,
        postgis_version: str,
    ) -> "SuccessEvent":
        """D-61: connection identity shown in clear -- host is never fingerprinted."""

        return cls(
            {
                "event": "database_identity",
                "host": _require_database_host(host),
                "port": _require_port(port),
                "dbname": _require_target_table(dbname),
                "role": _require_target_table(role),
                "server_version": _require_server_version(server_version),
                "postgis_version": _require_server_version(postgis_version),
            }
        )

    @classmethod
    def staging_table_loaded(
        cls,
        *,
        order_id: str,
        target_table: str,
        staging_table: str,
        row_count: int,
    ) -> "SuccessEvent":
        return cls(
            {
                "event": "staging_table_loaded",
                "order_id": _require_order_id(order_id),
                "target_table": _require_target_table(target_table),
                "staging_table": _require_target_table(staging_table),
                "row_count": _require_count(row_count),
            }
        )

    @classmethod
    def staging_layer_validated(
        cls,
        *,
        order_id: str,
        staging_table: str,
        spatial: bool,
        row_count: int,
        geometry_type: str,
        srid: int | str,
        repaired_count: int | str,
        extent: tuple[float, float, float, float] | str,
        ddl_objects_created: tuple[str, ...] = (),
    ) -> "SuccessEvent":
        """D-57: a non-spatial layer reports geometry fields as ``not_applicable``,
        never as passed; a spatial layer must never carry ``not_applicable``."""

        if isinstance(spatial, bool) is False:
            raise ValueError("spatial must be a bool")
        four = (geometry_type, srid, repaired_count, extent)
        if spatial:
            if any(value == NOT_APPLICABLE for value in four):
                raise ValueError(
                    "a spatial layer cannot report not_applicable geometry fields"
                )
        else:
            if any(value != NOT_APPLICABLE for value in four):
                raise ValueError(
                    "a non-spatial layer must report not_applicable for all geometry fields"
                )

        validated_geometry_type = _require_geometry_type_or_not_applicable(geometry_type)
        validated_srid = _require_srid_or_not_applicable(srid)
        validated_repaired_count = _require_count_or_not_applicable(repaired_count)
        validated_extent = _require_extent_or_not_applicable(extent)
        rendered_extent = (
            validated_extent
            if validated_extent == NOT_APPLICABLE
            else list(validated_extent)
        )

        if not isinstance(ddl_objects_created, tuple) or not all(
            isinstance(name, str) for name in ddl_objects_created
        ):
            raise ValueError("ddl_objects_created must be a tuple of strings")
        validated_ddl_objects_created = [
            _require_target_table(name) for name in ddl_objects_created
        ]

        return cls(
            {
                "event": "staging_layer_validated",
                "order_id": _require_order_id(order_id),
                "staging_table": _require_target_table(staging_table),
                "spatial": spatial,
                "row_count": _require_count(row_count),
                "geometry_type": validated_geometry_type,
                "srid": validated_srid,
                "repaired_count": validated_repaired_count,
                "extent": rendered_extent,
                "ddl_objects_created": validated_ddl_objects_created,
            }
        )

    @classmethod
    def publication_summary(
        cls,
        *,
        order_id: str,
        message_fingerprint: str,
        artifact_sha256: str,
        manifest_sha256: str,
        layer_count: int,
        published_tables: tuple[str, ...],
        reader_tables_discovered: int,
        reader_spatial_query_row_count: int,
        reader_write_denied: bool,
        fingerprint_hex_chars: int = 16,
    ) -> "SuccessEvent":
        """D-75: the operator-visible, redacted publication summary (EVID-01).

        Links message -> checksum -> layers -> published tables -> reader
        verification through safe scalars only (fingerprints, checksums,
        counts, target-table names, booleans) -- never a raw id, path, or
        secret. The durable ``summary.json`` file assembled in 04-06 is the
        deliverable; this event is its everything-is-an-event mirror. This
        classmethod only defines and validates the vocabulary -- emitting or
        assembling the event is 04-06's job.
        """

        validated_order_id = _require_order_id(order_id)
        validated_message_fingerprint = _require_fingerprint(
            message_fingerprint, fingerprint_hex_chars
        )
        if not isinstance(artifact_sha256, str) or _HEX_64.fullmatch(artifact_sha256) is None:
            raise ValueError("artifact_sha256 is not a complete lowercase SHA-256 value")
        if not isinstance(manifest_sha256, str) or _HEX_64.fullmatch(manifest_sha256) is None:
            raise ValueError("manifest_sha256 is not a complete lowercase SHA-256 value")
        validated_layer_count = _require_count(layer_count)
        if not isinstance(published_tables, tuple) or not all(
            isinstance(table, str) for table in published_tables
        ):
            raise ValueError("published_tables must be a tuple of strings")
        validated_published_tables = [
            _require_target_table(table) for table in published_tables
        ]
        validated_reader_tables_discovered = _require_count(reader_tables_discovered)
        validated_reader_spatial_query_row_count = _require_count(
            reader_spatial_query_row_count
        )
        if isinstance(reader_write_denied, bool) is False:
            raise ValueError("reader_write_denied must be a bool")

        return cls(
            {
                "event": "publication_summary",
                "order_id": validated_order_id,
                "message_fingerprint": validated_message_fingerprint,
                "artifact_sha256": artifact_sha256,
                "manifest_sha256": manifest_sha256,
                "layer_count": validated_layer_count,
                "published_tables": validated_published_tables,
                "reader_tables_discovered": validated_reader_tables_discovered,
                "reader_spatial_query_row_count": (
                    validated_reader_spatial_query_row_count
                ),
                "reader_write_denied": reader_write_denied,
            }
        )

    @classmethod
    def inventory_report_written(
        cls,
        *,
        report_directory: str,
        order_count: int,
        operator_action_count: int,
        informational_count: int,
        scan_reference_time: datetime,
    ) -> "SuccessEvent":
        """D-100: the one stdout event that points at the written report.

        Carries only a validated timestamp directory name, the fixed report
        file name, three counts and the scan reference time. It carries no
        path, order ID, message identity or URL (D-100, RPT-03).
        """

        if (
            not isinstance(report_directory, str)
            or _REPORT_DIRECTORY_NAME.fullmatch(report_directory) is None
        ):
            raise ValueError("report_directory is not a report timestamp name")
        return cls(
            {
                "event": "inventory_report_written",
                "report_directory": report_directory,
                "report_file": "inventory.json",
                "order_count": _require_count(order_count),
                "operator_action_count": _require_count(operator_action_count),
                "informational_count": _require_count(informational_count),
                "scan_reference_time": _require_utc_timestamp(scan_reference_time),
            }
        )

    @classmethod
    def table_adopted(
        cls,
        *,
        target_table: str,
        order_id: str,
        table_oid: int,
        row_count: int,
    ) -> "SuccessEvent":
        """D-120: the one stdout event after a table is adopted.

        Carries no path, digest or suggestion text, only scalars the operator
        can compare against QGIS: the table, the order that now owns it, the
        table OID and the exact row count.
        """

        if (
            isinstance(table_oid, bool)
            or not isinstance(table_oid, int)
            or table_oid < 1
        ):
            raise ValueError("table_oid must be a positive integer")
        return cls(
            {
                "event": "table_adopted",
                "target_table": _require_target_table(target_table),
                "order_id": _require_order_id(order_id),
                "table_oid": table_oid,
                "row_count": _require_count(row_count),
            }
        )

    @classmethod
    def operator_zip_ingested(
        cls,
        *,
        order_id: str,
        byte_count: int,
        sha256: str,
        message_fingerprint: str,
        supplied_at: datetime,
        intake: str,
        archived_existing: bool,
        drop_file_removed: bool | None = None,
        fingerprint_hex_chars: int = 16,
    ) -> "SuccessEvent":
        """D-146: the one stdout event per accepted operator zip.

        Carries no path, directory, file name, URL, subject or message ID
        (D-144): only the order, the artifact's digest and size, the
        evidencing ready mail's fingerprint, the supply instant and how the
        zip arrived. ``drop_file_removed`` exists only for the drop folder.
        """

        if intake not in _ZIP_INTAKES:
            raise ValueError("intake must be file or drop_folder")
        if not isinstance(archived_existing, bool):
            raise ValueError("archived_existing must be a bool")
        if not isinstance(sha256, str) or _HEX_64.fullmatch(sha256) is None:
            raise ValueError("sha256 must be 64 lowercase hex characters")
        fields: dict[str, object] = {
            "event": "operator_zip_ingested",
            "order_id": _require_order_id(order_id),
            "byte_count": _require_count(byte_count),
            "sha256": sha256,
            "message_fingerprint": _require_fingerprint(
                message_fingerprint, fingerprint_hex_chars
            ),
            "supplied_at": _require_utc_timestamp(supplied_at),
            "source": "operator_zip",
            "intake": intake,
            "archived_existing": archived_existing,
        }
        if intake == "drop_folder":
            if not isinstance(drop_file_removed, bool):
                raise ValueError("drop_file_removed must be a bool for the drop folder")
            fields["drop_file_removed"] = drop_file_removed
        elif drop_file_removed is not None:
            raise ValueError("drop_file_removed applies only to the drop folder")
        return cls(fields)

    @classmethod
    def zip_drop_file_ignored(cls, *, reason: str, name: str) -> "SuccessEvent":
        """D-138: a drop-folder entry left untouched, with a closed reason."""

        if reason not in _DROP_IGNORE_REASONS:
            raise ValueError("reason is not a closed drop-file ignore reason")
        if not isinstance(name, str) or render_drop_file_name(name) != name:
            raise ValueError("name must already be rendered by render_drop_file_name")
        return cls({"event": "zip_drop_file_ignored", "reason": reason, "name": name})

    @classmethod
    def zip_drop_folder_processed(
        cls, *, accepted_count: int, refused_count: int, ignored_count: int
    ) -> "SuccessEvent":
        """D-146: the drop-folder run's closing counts (never names)."""

        return cls(
            {
                "event": "zip_drop_folder_processed",
                "accepted_count": _require_count(accepted_count),
                "refused_count": _require_count(refused_count),
                "ignored_count": _require_count(ignored_count),
            }
        )

    @classmethod
    def batch_order_planned(
        cls,
        *,
        order_id: str,
        planned_action: str,
        reason: str | None = None,
    ) -> "SuccessEvent":
        """D-157: one stdout line per scanned order in a ``--dry-run``.

        Carries only the order, its closed planned action and, when there is
        one, its closed reason. No path, URL, subject or message ID.
        """

        fields: dict[str, object] = {
            "event": "batch_order_planned",
            "order_id": _require_order_id(order_id),
            "planned_action": _require_closed(
                planned_action, _BATCH_PLANNED_ACTIONS, "planned_action"
            ),
        }
        if reason is not None:
            fields["reason"] = _require_batch_reason(reason)
        return cls(fields)

    @classmethod
    def batch_order_recorded(
        cls,
        *,
        order_id: str,
        planned_action: str,
        status: str,
        reason: str | None = None,
    ) -> "SuccessEvent":
        """D-164: one stdout line per order a real batch run decided on."""

        fields: dict[str, object] = {
            "event": "batch_order_recorded",
            "order_id": _require_order_id(order_id),
            "planned_action": _require_closed(
                planned_action, _BATCH_PLANNED_ACTIONS, "planned_action"
            ),
            "status": _require_closed(status, _BATCH_ORDER_STATUSES, "status"),
        }
        if reason is not None:
            fields["reason"] = _require_batch_reason(reason)
        return cls(fields)

    @classmethod
    def batch_plan_written(
        cls,
        *,
        report_directory: str,
        order_count: int,
        actionable_count: int,
    ) -> "SuccessEvent":
        """D-157: the dry run's closing line, pointing at its batch.json."""

        order_count = _require_count(order_count)
        actionable_count = _require_count(actionable_count)
        if actionable_count > order_count:
            raise ValueError("actionable_count cannot exceed order_count")
        return cls(
            {
                "event": "batch_plan_written",
                "report_directory": _require_report_directory(report_directory),
                "report_file": "batch.json",
                "order_count": order_count,
                "actionable_count": actionable_count,
            }
        )

    @classmethod
    def batch_run_finished(
        cls,
        *,
        report_directory: str,
        result: str,
        order_count: int,
        published_count: int,
        recognised_count: int,
        skipped_published_count: int,
        failed_count: int,
        skipped_disk_space_count: int,
        waiting_for_zip_count: int,
        held_for_review_count: int,
        not_processed_count: int,
    ) -> "SuccessEvent":
        """D-164: the real run's closing line. The eight per-status counts
        must add up to ``order_count``, so no order can go uncounted."""

        counts = {
            "published_count": _require_count(published_count),
            "recognised_count": _require_count(recognised_count),
            "skipped_published_count": _require_count(skipped_published_count),
            "failed_count": _require_count(failed_count),
            "skipped_disk_space_count": _require_count(skipped_disk_space_count),
            "waiting_for_zip_count": _require_count(waiting_for_zip_count),
            "held_for_review_count": _require_count(held_for_review_count),
            "not_processed_count": _require_count(not_processed_count),
        }
        order_count = _require_count(order_count)
        if sum(counts.values()) != order_count:
            raise ValueError("the per-status counts must sum to order_count")
        return cls(
            {
                "event": "batch_run_finished",
                "report_directory": _require_report_directory(report_directory),
                "report_file": "batch.json",
                "result": _require_closed(result, _BATCH_RUN_RESULTS, "result"),
                "order_count": order_count,
                **counts,
            }
        )

    @classmethod
    def audit_order_shown(
        cls,
        *,
        order_id: str,
        last_run_id: str | None,
        last_status: str | None,
        last_reason: str | None,
        artifact_sha256_prefix: str | None,
        artifact_origin: str | None,
        last_published_at: datetime | None,
        table_count: int,
        fingerprint_hex_chars: int = 16,
    ) -> "SuccessEvent":
        """D-173: one show_audit line per order. Any value the audit does not
        hold renders as ``not_applicable``; nothing is guessed."""

        def optional(value, validate):
            return NOT_APPLICABLE if value is None else validate(value)

        return cls(
            {
                "event": "audit_order_shown",
                "order_id": _require_order_id(order_id),
                "last_run_id": optional(last_run_id, _require_report_directory),
                "last_status": optional(
                    last_status,
                    lambda value: _require_closed(
                        value, _BATCH_ORDER_STATUSES, "last_status"
                    ),
                ),
                "last_reason": optional(last_reason, _require_batch_reason),
                "artifact_sha256_prefix": optional(
                    artifact_sha256_prefix,
                    lambda value: _require_fingerprint(value, fingerprint_hex_chars),
                ),
                "artifact_origin": optional(
                    artifact_origin,
                    lambda value: _require_closed(
                        value, _ARTIFACT_ORIGINS, "artifact_origin"
                    ),
                ),
                "last_published_at": optional(
                    last_published_at, _require_utc_timestamp
                ),
                "table_count": _require_count(table_count),
            }
        )

    @classmethod
    def audit_table_shown(
        cls,
        *,
        order_id: str,
        target_table: str,
        owner_order_id: str,
        source: str,
        row_count: int | None,
        published_at: datetime | None,
    ) -> "SuccessEvent":
        """D-173: one show_audit line per owned table, comparable with QGIS.
        A table that is gone has no row count and renders ``not_applicable``."""

        return cls(
            {
                "event": "audit_table_shown",
                "order_id": _require_order_id(order_id),
                "target_table": _require_target_table(target_table),
                "owner_order_id": _require_order_id(owner_order_id),
                "source": _require_closed(source, _OWNERSHIP_SOURCES, "source"),
                "row_count": (
                    NOT_APPLICABLE if row_count is None else _require_count(row_count)
                ),
                "published_at": (
                    NOT_APPLICABLE
                    if published_at is None
                    else _require_utc_timestamp(published_at)
                ),
            }
        )

    @classmethod
    def completion_order_checked(
        cls,
        *,
        order_id: str,
        scan_status: str,
        completion: str,
        reason: str,
        table_count: int,
        readable_count: int,
        action: str | None,
        notes: tuple[str, ...],
    ) -> "SuccessEvent":
        """D-185: one check_baseline line per in-scope order.

        A complete order pairs with reason ``complete`` and no action; an
        incomplete one pairs with a non-complete reason and an action, so the
        operator is never told an order is incomplete without a next step.
        """

        completion = _require_closed(completion, _COMPLETION_RESULTS, "completion")
        reason = _require_closed(reason, _COMPLETION_REASONS, "reason")
        table_count = _require_count(table_count)
        readable_count = _require_count(readable_count)
        if readable_count > table_count:
            raise ValueError("readable_count cannot exceed table_count")
        if action is not None:
            action = _require_closed(action, _COMPLETION_ACTIONS, "action")
        if completion == "complete":
            if reason != "complete" or action is not None:
                raise ValueError("a complete order has reason complete and no action")
        elif reason == "complete" or action is None:
            raise ValueError("an incomplete order needs a non-complete reason and an action")
        if not isinstance(notes, tuple):
            raise ValueError("notes must be a tuple")
        checked = [_require_closed(note, _COMPLETION_NOTES, "note") for note in notes]
        if len(set(checked)) != len(checked):
            raise ValueError("notes must be unique")
        return cls(
            {
                "event": "completion_order_checked",
                "order_id": _require_order_id(order_id),
                "scan_status": _require_closed(
                    scan_status, _COMPLETION_SCAN_STATUSES, "scan_status"
                ),
                "completion": completion,
                "reason": reason,
                "table_count": table_count,
                "readable_count": readable_count,
                "action": NOT_APPLICABLE if action is None else action,
                "notes": sorted(checked),
            }
        )

    @classmethod
    def completion_check_finished(
        cls,
        *,
        report_directory: str,
        result: str,
        order_count: int,
        complete_count: int,
        incomplete_count: int,
        informational_count: int,
        untrusted_reference_count: int,
        unclassified_mail_count: int,
        scan_action: str | None,
    ) -> "SuccessEvent":
        """D-185, D-189: the closing line. The two counts must add up to
        ``order_count`` and ``result`` is ``complete`` only when there is at
        least one in-scope order, none is incomplete and the scan saw no
        allowlisted mail it could not classify (review WR-01). A non-zero
        ``unclassified_mail_count`` pairs with the scan action and a zero
        count with none."""

        order_count = _require_count(order_count)
        complete_count = _require_count(complete_count)
        incomplete_count = _require_count(incomplete_count)
        unclassified_mail_count = _require_count(unclassified_mail_count)
        result = _require_closed(result, _COMPLETION_RESULTS, "result")
        if complete_count + incomplete_count != order_count:
            raise ValueError("complete_count plus incomplete_count must equal order_count")
        if scan_action is not None:
            scan_action = _require_closed(
                scan_action, _COMPLETION_SCAN_ACTIONS, "scan_action"
            )
        if (scan_action is not None) != (unclassified_mail_count > 0):
            raise ValueError("scan_action and unclassified_mail_count disagree")
        expected = (
            "complete"
            if order_count >= 1
            and incomplete_count == 0
            and unclassified_mail_count == 0
            else "incomplete"
        )
        if result != expected:
            raise ValueError("result disagrees with the order counts")
        return cls(
            {
                "event": "completion_check_finished",
                "report_directory": _require_report_directory(report_directory),
                "report_file": "completion.json",
                "result": result,
                "order_count": order_count,
                "complete_count": complete_count,
                "incomplete_count": incomplete_count,
                "informational_count": _require_count(informational_count),
                "untrusted_reference_count": _require_count(untrusted_reference_count),
                "unclassified_mail_count": unclassified_mail_count,
                "scan_action": NOT_APPLICABLE if scan_action is None else scan_action,
            }
        )

    @classmethod
    def staging_table_reviewed(
        cls,
        *,
        staging_table: str,
        byte_count: int,
        run_ts: str | None,
        disposition: str,
    ) -> "SuccessEvent":
        """Review WR-03: one prune_staging line per table in the staging
        schema: its name, total size, the run timestamp embedded in a
        generated name (``not_applicable`` for any other name) and what the
        prune did or would do with it."""

        if run_ts is None:
            rendered_ts: str = NOT_APPLICABLE
        elif isinstance(run_ts, str) and _STAGING_RUN_TS.fullmatch(run_ts) is not None:
            rendered_ts = str.__str__(run_ts)
        else:
            raise ValueError("run_ts is not a run-folder timestamp")
        return cls(
            {
                "event": "staging_table_reviewed",
                "staging_table": _require_target_table(staging_table),
                "byte_count": _require_count(byte_count),
                "run_ts": rendered_ts,
                "disposition": _require_closed(
                    disposition, _STAGING_PRUNE_DISPOSITIONS, "disposition"
                ),
            }
        )

    @classmethod
    def staging_prune_finished(
        cls,
        *,
        mode: str,
        older_than_seconds: int,
        table_count: int,
        candidate_count: int,
        candidate_bytes: int,
        dropped_count: int,
        dropped_bytes: int,
    ) -> "SuccessEvent":
        """Review WR-03: prune_staging's closing line. ``list`` never drops,
        so its dropped counts are zero; nothing counted can exceed what was
        reviewed."""

        mode = _require_closed(mode, _STAGING_PRUNE_MODES, "mode")
        counts = {
            "table_count": _require_count(table_count),
            "candidate_count": _require_count(candidate_count),
            "candidate_bytes": _require_count(candidate_bytes),
            "dropped_count": _require_count(dropped_count),
            "dropped_bytes": _require_count(dropped_bytes),
        }
        if (
            isinstance(older_than_seconds, bool)
            or not isinstance(older_than_seconds, int)
            or older_than_seconds <= 0
        ):
            raise ValueError("older_than_seconds must be a positive integer")
        if counts["candidate_count"] > counts["table_count"]:
            raise ValueError("candidate_count cannot exceed table_count")
        if counts["dropped_count"] > counts["candidate_count"]:
            raise ValueError("dropped_count cannot exceed candidate_count")
        if counts["dropped_bytes"] > counts["candidate_bytes"]:
            raise ValueError("dropped_bytes cannot exceed candidate_bytes")
        if mode == "list" and (counts["dropped_count"] or counts["dropped_bytes"]):
            raise ValueError("a list-only prune drops nothing")
        return cls(
            {
                "event": "staging_prune_finished",
                "mode": mode,
                "older_than_seconds": older_than_seconds,
                **counts,
            }
        )


    @classmethod
    def run_finished(
        cls,
        *,
        outcome: str,
        exit_code: int,
        steps: tuple[tuple[str, str], ...],
        failure_codes: tuple[str, ...],
        standing_codes: tuple[str, ...],
        failed_order_ids: tuple[str, ...],
        standing_order_ids: tuple[str, ...],
        standing_action_count: int,
        report_directory: str | None,
    ) -> "SuccessEvent":
        """D-194, D-208: the scheduled cycle's one closing line.

        Every value is a closed code, a regex-validated order ID, a count or
        a report directory name: nothing a child process printed can cross
        over as free text. ``exit_code`` must be the one the outcome maps to,
        so the line can never disagree with the process exit status.
        """

        outcome = _require_closed(outcome, _SCHEDULED_OUTCOMES, "outcome")
        if (
            isinstance(exit_code, bool)
            or not isinstance(exit_code, int)
            or exit_code != _SCHEDULED_OUTCOME_EXIT_CODES[outcome]
        ):
            raise ValueError("exit_code does not match the outcome")
        if not isinstance(steps, (tuple, list)):
            raise ValueError("steps must be a sequence of (step, outcome) pairs")
        rendered_steps: list[dict[str, str]] = []
        for pair in steps:
            if not isinstance(pair, (tuple, list)) or len(pair) != 2:
                raise ValueError("each step must be a (step, outcome) pair")
            rendered_steps.append(
                {
                    "step": _require_closed(pair[0], _SCHEDULED_STEPS, "step"),
                    "outcome": _require_closed(
                        pair[1], _SCHEDULED_STEP_OUTCOMES, "step outcome"
                    ),
                }
            )
        if len({entry["step"] for entry in rendered_steps}) != len(rendered_steps):
            raise ValueError("step names must be unique")
        failures = _sorted_unique(
            failure_codes,
            lambda code: _require_closed(
                code, _REASON_CODE_VALUES | _SCHEDULED_FAILURE_CODES, "failure code"
            ),
        )
        standing = _sorted_unique(
            standing_codes,
            lambda code: _require_closed(
                code, _SCHEDULED_STANDING_CODES, "standing code"
            ),
        )
        failed_ids = _sorted_unique(failed_order_ids, _require_order_id)
        standing_ids = _sorted_unique(standing_order_ids, _require_order_id)
        standing_action_count = _require_count(standing_action_count)
        if outcome in _SCHEDULED_CLEAN_OUTCOMES and failures:
            raise ValueError("a clean outcome carries no failure codes")
        if outcome in {"failed", "preflight_failed"} and not failures:
            raise ValueError("a failed outcome needs at least one failure code")
        if outcome == "completed" and standing_action_count != 0:
            raise ValueError("a completed run has no standing actions")
        if outcome == "completed_with_standing_actions" and standing_action_count < 1:
            raise ValueError("completed_with_standing_actions needs a standing action")
        return cls(
            {
                "event": "run_finished",
                "outcome": outcome,
                "exit_code": exit_code,
                "steps": rendered_steps,
                "failure_codes": failures,
                "standing_codes": standing,
                "failed_order_ids": failed_ids,
                "standing_order_ids": standing_ids,
                "failed_order_count": len(failed_ids),
                "standing_action_count": standing_action_count,
                "report_directory": (
                    NOT_APPLICABLE
                    if report_directory is None
                    else _require_report_directory(report_directory)
                ),
            }
        )

    @classmethod
    def notify_finished(
        cls,
        *,
        outcome: str,
        record_state: str,
        systemd_result: str,
        dedup: str,
        failure_code: str | None,
    ) -> "SuccessEvent":
        """D-249, NOTIF-01: the failure notifier's one closing line.

        Every value is a closed code. There is no recipient, mailbox, label,
        URL or message ID field at all, so none can leak into the journal. The
        combinations that cannot happen are refused: a failed run of the
        notifier names why it failed, a suppressed one never carries a failure
        code, and a sent one may carry only the state-write failure.
        """

        outcome = _require_closed(outcome, _NOTIFY_OUTCOMES, "outcome")
        record_state = _require_closed(
            record_state, _NOTIFY_RECORD_STATES, "record state"
        )
        systemd_result = _require_closed(
            systemd_result, _NOTIFY_SYSTEMD_RESULTS | {"unknown"}, "systemd result"
        )
        dedup = _require_closed(dedup, _NOTIFY_DEDUP_REASONS, "dedup reason")
        if failure_code is not None:
            failure_code = _require_closed(
                failure_code, _NOTIFY_FAILURE_CODES, "failure code"
            )
        if outcome == "failed" and failure_code not in {
            "notify_send_failed",
            "notify_config_invalid",
        }:
            raise ValueError("a failed notification needs its failure code")
        if outcome == "suppressed" and (
            failure_code is not None or dedup != "repeat_within_interval"
        ):
            raise ValueError("a suppressed notification is a repeat within the interval")
        if outcome == "sent" and failure_code not in {None, "notify_state_write_failed"}:
            raise ValueError("a sent notification carries no send or config failure")
        return cls(
            {
                "event": "notify_finished",
                "outcome": outcome,
                "record_state": record_state,
                "systemd_result": systemd_result,
                "dedup": dedup,
                "failure_code": NOT_APPLICABLE if failure_code is None else failure_code,
            }
        )

    @classmethod
    def artifact_retention_finished(
        cls,
        *,
        mode: str,
        keep_superseded: int,
        report_retention_days: int,
        run_retention_days: int,
        reviewed_count: int,
        candidate_count: int,
        candidate_bytes: int,
        deleted_count: int,
        deleted_bytes: int,
        anomaly_count: int,
    ) -> "SuccessEvent":
        """D-196: the retention step's closing line, the contract the
        scheduled cycle classifies on. ``list`` never deletes; nothing
        counted can exceed what was reviewed."""

        mode = _require_closed(mode, _RETENTION_MODES, "mode")
        policy = {
            "keep_superseded": _require_count(keep_superseded),
            "report_retention_days": _require_count(report_retention_days),
            "run_retention_days": _require_count(run_retention_days),
        }
        counts = {
            "reviewed_count": _require_count(reviewed_count),
            "candidate_count": _require_count(candidate_count),
            "candidate_bytes": _require_count(candidate_bytes),
            "deleted_count": _require_count(deleted_count),
            "deleted_bytes": _require_count(deleted_bytes),
            "anomaly_count": _require_count(anomaly_count),
        }
        if counts["candidate_count"] > counts["reviewed_count"]:
            raise ValueError("candidate_count cannot exceed reviewed_count")
        if counts["anomaly_count"] > counts["reviewed_count"]:
            raise ValueError("anomaly_count cannot exceed reviewed_count")
        if counts["deleted_count"] > counts["candidate_count"]:
            raise ValueError("deleted_count cannot exceed candidate_count")
        if counts["deleted_bytes"] > counts["candidate_bytes"]:
            raise ValueError("deleted_bytes cannot exceed candidate_bytes")
        if mode == "list" and (counts["deleted_count"] or counts["deleted_bytes"]):
            raise ValueError("a list-only retention run deletes nothing")
        return cls(
            {
                "event": "artifact_retention_finished",
                "mode": mode,
                **policy,
                **counts,
            }
        )

    @classmethod
    def artifact_retention_reviewed(
        cls,
        *,
        kind: str,
        disposition: str,
        name: str,
        order_id: str | None = None,
        byte_count: int,
    ) -> "SuccessEvent":
        """D-210: one prune_artifacts line per reviewed entry. The name is
        always a directory name this module validated: a strict superseded,
        report, run or temp name (a run or temp name also needs its order
        ID), or, for an anomaly only, whatever ``render_drop_file_name`` will
        safely show. Never a path."""

        kind = _require_closed(kind, _RETENTION_KINDS, "kind")
        disposition = _require_closed(disposition, _RETENTION_DISPOSITIONS, "disposition")
        if disposition == "anomaly":
            rendered_name = render_drop_file_name(name)
        elif kind == "superseded" and (
            isinstance(name, str) and _SUPERSEDED_DIRECTORY_NAME.fullmatch(name) is not None
        ):
            rendered_name = str.__str__(name)
        elif kind == "report" and (
            isinstance(name, str) and _REPORT_DIRECTORY_NAME.fullmatch(name) is not None
        ):
            rendered_name = str.__str__(name)
        elif (
            kind == "run"
            and order_id is not None
            and isinstance(name, str)
            and _STAGING_RUN_TS.fullmatch(name) is not None
        ):
            rendered_name = str.__str__(name)
        elif (
            kind == "temp"
            and order_id is not None
            and isinstance(name, str)
            and _TEMP_DIRECTORY_NAME.fullmatch(name) is not None
        ):
            rendered_name = str.__str__(name)
        else:
            raise ValueError("name is not a retention directory name")
        return cls(
            {
                "event": "artifact_retention_reviewed",
                "kind": kind,
                "disposition": disposition,
                "name": rendered_name,
                "order_id": NOT_APPLICABLE if order_id is None else _require_order_id(order_id),
                "byte_count": _require_count(byte_count),
            }
        )


class ProgressEvent(_SafeEvent):
    @classmethod
    def from_counts(cls, byte_count: int, total_bytes: int | None) -> "ProgressEvent":
        count = _require_count(byte_count)
        fields: dict[str, object] = {
            "event": "download_progress",
            "byte_count": count,
        }
        if total_bytes is not None:
            total = _require_count(total_bytes)
            if total:
                fields["percent"] = min(1000, (count * 1000) // total) / 10
        return cls(fields)

    @classmethod
    def from_download_event(cls, event: Mapping[str, object]) -> "ProgressEvent":
        if not isinstance(event, Mapping) or set(event) not in (
            {"byte_count"},
            {"byte_count", "percent"},
        ):
            raise TypeError("download progress must use the closed downloader schema")
        count = _require_count(event["byte_count"])
        fields: dict[str, object] = {
            "event": "download_progress",
            "byte_count": count,
        }
        if "percent" in event:
            percent = event["percent"]
            if (
                isinstance(percent, bool)
                or not isinstance(percent, (int, float))
                or percent < 0
                or percent > 100
                or float(percent * 10).is_integer() is False
            ):
                raise ValueError("percent must be one exact decimal")
            fields["percent"] = percent
        return cls(fields)

    @classmethod
    def staging_layer_position(cls, *, position: int, total: int) -> "ProgressEvent":
        """Per-layer granularity around each loader child-process call (Pitfall 4a).

        This module never parses a loader's own terminal progress bar --
        that is a carriage-return-driven stream, not a structured one.
        """

        if isinstance(total, bool) or not isinstance(total, int) or total <= 0:
            raise ValueError("total must be a positive integer")
        if (
            isinstance(position, bool)
            or not isinstance(position, int)
            or not (1 <= position <= total)
        ):
            raise ValueError("position must be an integer between 1 and total")
        percent = min(1000, (position * 1000) // total) / 10
        return cls(
            {
                "event": "staging_progress",
                "layer_position": position,
                "layer_total": total,
                "percent": percent,
            }
        )

    @classmethod
    def publication_resumed(
        cls, *, published_tables: tuple[str, ...], published_at: datetime
    ) -> "ProgressEvent":
        """D-84: a resumed run is visible on the JSON Lines stream. Carries
        no order id, run-directory path, or secret -- only the closed target
        table names this run resumed and the original commit's own
        ``published_at`` (D-82), rendered through ``_require_utc_timestamp``
        so a naive datetime can never reach the operator-visible stream."""

        if not isinstance(published_tables, tuple) or not published_tables:
            raise ValueError("published_tables must be a non-empty tuple of strings")
        validated_tables = [
            _require_target_table(table) for table in published_tables
        ]
        return cls(
            {
                "event": "publication_resumed",
                "published_tables": validated_tables,
                "published_at": _require_utc_timestamp(published_at),
            }
        )


class SafeFailure(_SafeEvent):
    def __init__(
        self,
        reason: ReasonCode,
        *,
        order_id: str | None = None,
        message_fingerprint: str | None = None,
        path_fingerprint: str | None = None,
        staging_table: str | None = None,
        target_table: str | None = None,
        owner_order_id: str | None = None,
        diagnostics_file: str | None = None,
        fingerprint_hex_chars: int = 16,
    ) -> None:
        if not isinstance(reason, ReasonCode):
            raise TypeError("reason must be a ReasonCode")
        stage, hint = _FAILURE_POLICY[reason]
        fields: dict[str, object] = {
            "event": "failure",
            "stage": stage.value,
            "reason": reason.value,
            "hint": hint,
        }
        if order_id is not None:
            fields["order_id"] = _require_order_id(order_id)
        if message_fingerprint is not None:
            fields["message_fingerprint"] = _require_fingerprint(
                message_fingerprint, fingerprint_hex_chars
            )
        if path_fingerprint is not None:
            fields["path_fingerprint"] = _require_fingerprint(
                path_fingerprint, fingerprint_hex_chars
            )
        if staging_table is not None:
            # D-43: names the failing layer without carrying any
            # driver/subprocess/SQL text -- the same safe-scalar pattern
            # SuccessEvent.staging_table_loaded already uses.
            fields["staging_table"] = _require_target_table(staging_table)
        if target_table is not None:
            # D-125: names the refused table and, below, the order that owns
            # it; both pass the existing validators and are emitted only when
            # given, so every other failure keeps its four-field shape.
            fields["target_table"] = _require_target_table(target_table)
        if owner_order_id is not None:
            fields["owner_order_id"] = _require_order_id(owner_order_id)
        if diagnostics_file is not None:
            fields["diagnostics_file"] = _require_diagnostics_filename(
                diagnostics_file
            )
        super().__init__(fields)

    @property
    def reason(self) -> ReasonCode:
        return ReasonCode(self._fields["reason"])


def _render(event: _SafeEvent, expected_type: type[_SafeEvent], stream: TextIO) -> None:
    if type(event) is not expected_type:
        raise TypeError(f"event must be {expected_type.__name__}")
    stream.write(json.dumps(dict(event), sort_keys=True, separators=(",", ":")))
    stream.write("\n")


def render_success(event: SuccessEvent, *, stream: TextIO | None = None) -> None:
    _render(event, SuccessEvent, sys.stdout if stream is None else stream)


def render_progress(event: ProgressEvent, *, stream: TextIO | None = None) -> None:
    _render(event, ProgressEvent, sys.stdout if stream is None else stream)


def render_failure(event: SafeFailure, *, stream: TextIO | None = None) -> None:
    _render(event, SafeFailure, sys.stderr if stream is None else stream)
