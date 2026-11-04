"""Guarded CLI and orchestration for trusted Vicmap artifact acquisition."""

from __future__ import annotations

import argparse
import hashlib
import ipaddress
import logging
import os
import re
import sys
import tomllib
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Mapping

import requests

from vicmap_acquire.candidates import CandidateError, recognize_candidate, select_candidate
from vicmap_acquire.download import (
    ArtifactProvenance,
    DownloadError,
    DownloadPolicy,
    DownloadResult,
    download_artifact,
    write_provenance_sidecar,
)
# Review WR-07: the shared config contract lives in vicmap_acquire.config so
# the inventory CLI can load it without importing this module; the names are
# re-exported here unchanged for the v0.1 CLIs and their callers.
from vicmap_acquire.config import (  # noqa: F401 - re-exports
    AcquisitionConfig,
    AcquisitionFailure,
    InventoryRunConfig,
    load_config,
    load_inventory_config,
    validate_acquisition_policy,
    validate_inventory_policy,
    _bounded_integer,
    _HOSTNAME,
    _reason_code,
    _strict_string,
    _string_list,
)
from vicmap_acquire.graph import GraphError, GraphMailbox
from vicmap_acquire.origin import OriginUnauthenticated
from vicmap_acquire.evidence import (
    ProgressEvent,
    ReasonCode,
    SafeFailure,
    SuccessEvent,
    fingerprint,
    render_failure,
    render_progress,
    render_success,
)


EventSink = Callable[[object], None]

_EXTRACTION_KEYS = {
    "run_dir",
    "max_total_bytes",
    "max_member_bytes",
    "max_member_count",
    "max_compression_ratio",
}
_DISCOVERY_KEYS = {
    "supported_formats",
    "ogrinfo_timeout_seconds",
}
_DATABASE_KEYS = {
    "host",
    "port",
    "dbname",
    "user",
    "staging_schema",
    "publish_schema",
    "target_srid",
    "index_columns",
    "gt",
    "connect_timeout_seconds",
    "statement_timeout_seconds",
    "lock_timeout_seconds",
    "reader_user",
}
_ALLOWED_RUN_DIR_NAMES = frozenset({"runs"})
# The 63-byte bound matches naming.py's _MAX_NAME_BYTES; the leading-letter
# rule matches naming.py's leading-digit rejection. naming.py is a pure leaf
# with an ast self-check proving it imports nothing, so this module does not
# import it -- the dependency must not run the other way either.
_PG_IDENTIFIER = re.compile(r"[a-z][a-z0-9_]{0,62}")
_FORBIDDEN_SCHEMA_NAMES = frozenset({"public"})
# D-34's initial single-entry format allowlist. Widening is a one-line change.
_RECOGNIZED_DISCOVERY_FORMATS = frozenset({"OpenFileGDB"})


@dataclass(frozen=True)
class DiscoveryRunConfig:
    """Complete non-secret Phase 2 policy, reviewable in ``vicmap.toml``."""

    artifacts_dir: Path
    run_root: Path
    fingerprint_hex_chars: int
    allowed_order_ids: tuple[str, ...]
    max_total_bytes: int
    max_member_bytes: int
    max_member_count: int
    max_compression_ratio: int
    supported_formats: tuple[str, ...]
    ogrinfo_timeout_seconds: int


@dataclass(frozen=True)
class DatabaseRunConfig:
    """Complete non-secret Phase 3/4 policy, reviewable in ``vicmap.toml``."""

    run_root: Path
    fingerprint_hex_chars: int
    allowed_order_ids: tuple[str, ...]
    host: str
    port: int
    dbname: str
    user: str
    staging_schema: str
    publish_schema: str
    target_srid: int
    index_columns: tuple[str, ...]
    gt: int
    connect_timeout_seconds: int
    statement_timeout_seconds: int
    lock_timeout_seconds: int
    # D-72: the reader role's name, reviewable non-secret config. Consumed
    # only by the Phase 4 publish path (04-04/04-05); StagingPolicy never
    # sees it -- staging never grants.
    reader_user: str


class _EmitOnce:
    """Isolate evidence-sink I/O from acquisition control flow.

    ``emit`` returns immediately once the sink has failed -- a failed sink is
    never retried -- and otherwise calls the sink inside a guard that catches
    every exception except ``KeyboardInterrupt``/``SystemExit``, marking
    ``failed`` without inspecting or interpolating the caught exception's
    text. ``emit_failure`` delivers at most one failure event per run.
    """

    def __init__(self, sink: EventSink) -> None:
        self._sink = sink
        self.failed = False
        self.emitted_failure = False

    def emit(self, event: object) -> None:
        if self.failed:
            return
        try:
            self._sink(event)
        except (KeyboardInterrupt, SystemExit):
            raise
        except Exception:
            self.failed = True

    def emit_failure(self, failure: SafeFailure) -> None:
        if self.emitted_failure:
            return
        self.emitted_failure = True
        self.emit(failure)


def _emit_failure(
    guard: "_EmitOnce",
    reason: ReasonCode | str,
    *,
    fingerprint_hex_chars: int = 16,
) -> SafeFailure:
    failure = SafeFailure(
        _reason_code(reason), fingerprint_hex_chars=fingerprint_hex_chars
    )
    guard.emit_failure(failure)
    return failure


def _require_credentials(credentials: Mapping[str, str]) -> None:
    for name in ("O365_AUTH_ID", "O365_AUTH_SECRET", "TENANT_ID"):
        value = credentials.get(name)
        if not isinstance(value, str) or not value.strip():
            raise AcquisitionFailure("config_invalid")


def _suppress_dependency_logs() -> None:
    for logger_name in ("O365", "msal", "requests", "urllib3"):
        logging.getLogger(logger_name).setLevel(logging.CRITICAL + 1)


def _positive_bounded_integer(value: object, minimum: int, maximum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise AcquisitionFailure("config_invalid")
    if value < minimum or value > maximum:
        raise AcquisitionFailure("config_invalid")
    return value


def validate_discovery_policy(config: DiscoveryRunConfig) -> None:
    """The one semantic contract for Phase 2's ceilings and format allowlist.

    Mirrors ``validate_acquisition_policy``: every check here runs before any
    archive is opened or any subprocess is spawned, so a directly constructed
    ``DiscoveryRunConfig`` cannot bypass a rule the TOML loader would have
    enforced.
    """

    if not isinstance(config.artifacts_dir, Path) or not config.artifacts_dir.is_absolute():
        raise AcquisitionFailure("config_invalid")

    if (
        not isinstance(config.run_root, Path)
        or not config.run_root.is_absolute()
        or config.run_root.name not in _ALLOWED_RUN_DIR_NAMES
    ):
        raise AcquisitionFailure("config_invalid")

    _positive_bounded_integer(config.fingerprint_hex_chars, 8, 64)

    if not isinstance(config.allowed_order_ids, tuple) or not config.allowed_order_ids:
        raise AcquisitionFailure("config_invalid")

    _positive_bounded_integer(config.max_total_bytes, 1, 10 * 1024**4)
    _positive_bounded_integer(config.max_member_bytes, 1, 10 * 1024**4)
    if config.max_member_bytes > config.max_total_bytes:
        raise AcquisitionFailure("config_invalid")
    _positive_bounded_integer(config.max_member_count, 1, 10_000_000)
    _positive_bounded_integer(config.max_compression_ratio, 1, 10_000)

    if (
        not isinstance(config.supported_formats, tuple)
        or not config.supported_formats
    ):
        raise AcquisitionFailure("config_invalid")
    for fmt in config.supported_formats:
        if not isinstance(fmt, str) or fmt not in _RECOGNIZED_DISCOVERY_FORMATS:
            raise AcquisitionFailure("config_invalid")
    if len(set(config.supported_formats)) != len(config.supported_formats):
        raise AcquisitionFailure("config_invalid")

    _positive_bounded_integer(config.ogrinfo_timeout_seconds, 1, 3600)


def validate_database_policy(config: DatabaseRunConfig) -> None:
    """The single semantic contract for Phase 3's database boundary.

    Mirrors ``validate_discovery_policy``: every check here runs before any
    connection is opened, so a directly constructed ``DatabaseRunConfig``
    cannot bypass a rule the TOML loader would have enforced.
    """

    if (
        not isinstance(config.run_root, Path)
        or not config.run_root.is_absolute()
        or config.run_root.name not in _ALLOWED_RUN_DIR_NAMES
    ):
        raise AcquisitionFailure("config_invalid")
    _positive_bounded_integer(config.fingerprint_hex_chars, 8, 64)
    if not isinstance(config.allowed_order_ids, tuple) or not config.allowed_order_ids:
        raise AcquisitionFailure("config_invalid")

    if not isinstance(config.host, str) or not config.host.strip():
        raise AcquisitionFailure("config_invalid")
    try:
        ipaddress.ip_address(config.host)
    except ValueError:
        if _HOSTNAME.fullmatch(config.host) is None:
            raise AcquisitionFailure("config_invalid") from None

    _bounded_integer(config.port, 1, 65535)

    for identifier in (
        config.dbname,
        config.user,
        config.staging_schema,
        config.publish_schema,
        config.reader_user,
    ):
        if not isinstance(identifier, str) or _PG_IDENTIFIER.fullmatch(identifier) is None:
            raise AcquisitionFailure("config_invalid")

    if (
        config.staging_schema in _FORBIDDEN_SCHEMA_NAMES
        or config.publish_schema in _FORBIDDEN_SCHEMA_NAMES
        or config.reader_user in _FORBIDDEN_SCHEMA_NAMES
    ):
        raise AcquisitionFailure("config_invalid")

    if config.staging_schema == config.publish_schema:
        raise AcquisitionFailure("config_invalid")

    # D-72/T-04-09: the reader can never be the loader -- reader_user is
    # granted read-only SELECT (04-04), never the owning role.
    if config.reader_user == config.user:
        raise AcquisitionFailure("config_invalid")

    _bounded_integer(config.target_srid, 1024, 998999)

    if not isinstance(config.index_columns, tuple) or not config.index_columns:
        raise AcquisitionFailure("config_invalid")
    for column in config.index_columns:
        if not isinstance(column, str) or _PG_IDENTIFIER.fullmatch(column) is None:
            raise AcquisitionFailure("config_invalid")
    if len(set(config.index_columns)) != len(config.index_columns):
        raise AcquisitionFailure("config_invalid")

    _positive_bounded_integer(config.gt, 1, 1_000_000)

    _positive_bounded_integer(config.connect_timeout_seconds, 1, 300)
    _positive_bounded_integer(config.statement_timeout_seconds, 1, 86400)
    _positive_bounded_integer(config.lock_timeout_seconds, 1, 3600)
    if config.lock_timeout_seconds > config.statement_timeout_seconds:
        raise AcquisitionFailure("config_invalid")


def run_acquisition(
    config: AcquisitionConfig,
    credentials: Mapping[str, str],
    graph_factory=None,
    session_factory=None,
    event_sink: EventSink = lambda event: None,
) -> DownloadResult:
    """Run the ordered Graph-to-artifact path through injectable I/O seams.

    Every event -- success, progress, and failure -- is routed through an
    ``_EmitOnce`` guard so a faulty ``event_sink`` can never turn a closed
    failure into a raw exception, and is never retried once it has failed.
    A sink fault on a success event means the operator saw nothing, so a
    guard failure detected after the final emission converts an otherwise
    successful run into ``AcquisitionFailure(INTERNAL_FAILURE)`` without
    touching the already-published artifact.
    """

    guard = _EmitOnce(event_sink)

    try:
        validate_acquisition_policy(config)
        _require_credentials(credentials)
        _suppress_dependency_logs()
        graph_factory = GraphMailbox if graph_factory is None else graph_factory
        session_factory = requests.Session if session_factory is None else session_factory
        graph = graph_factory(config=config, credentials=credentials)
        cutoff_utc = datetime.now(timezone.utc) - timedelta(days=config.lookback_days)
        candidates = []
        for metadata in graph.iter_metadata(cutoff_utc):
            candidate = recognize_candidate(
                metadata,
                lambda message_id=metadata.graph_message_id: graph.get_mime_content(
                    message_id
                ),
                allowed_senders=config.allowed_senders,
                allowed_order_ids=config.allowed_order_ids,
                allow_order_id_mismatch=config.allow_order_id_mismatch,
                required_authentication_results=config.required_authentication_results,
                trusted_authserv_ids=config.trusted_authserv_ids,
            )
            if candidate is not None:
                candidates.append(candidate)
        selected = select_candidate(candidates)
        message_fingerprint = fingerprint(
            selected.graph_message_id, config.fingerprint_hex_chars
        )
        guard.emit(
            SuccessEvent.candidate_selected(
                order_id=selected.order_id,
                received_at=selected.received_datetime_utc,
                sender=selected.sender,
                graph_message_id=selected.graph_message_id,
                fingerprint_hex_chars=config.fingerprint_hex_chars,
            )
        )

        download_policy = DownloadPolicy(
            allowed_hosts=config.allowed_hosts,
            allowed_url_prefixes=config.allowed_url_prefixes,
            max_bytes=config.max_bytes,
            connect_timeout_seconds=config.connect_timeout_seconds,
            stalled_read_timeout_seconds=config.read_timeout_seconds,
            progress_interval_seconds=config.progress_interval_seconds,
            max_redirects=config.max_redirects,
            fingerprint_hex_length=config.fingerprint_hex_chars,
        )
        result = download_artifact(
            selected.artifact_url,
            final_path=config.output_dir / f"Order_{selected.order_id}.zip",
            policy=download_policy,
            session_factory=session_factory,
            progress_sink=lambda progress: guard.emit(
                ProgressEvent.from_download_event(progress)
            ),
        )
        write_provenance_sidecar(
            result.path,
            order_id=selected.order_id,
            message_fingerprint=message_fingerprint,
            sha256=result.sha256,
            byte_count=result.byte_count,
        )
        guard.emit(
            SuccessEvent.artifact_verified(
                order_id=selected.order_id,
                byte_count=result.byte_count,
                sha256=result.sha256,
            )
        )
        guard.emit(
            SuccessEvent.download_target(
                approved_hostname=result.approved_hostname,
                path_fingerprint=result.path_fingerprint,
                fingerprint_hex_chars=config.fingerprint_hex_chars,
            )
        )
        guard.emit(
            SuccessEvent.artifact_finalized(
                byte_count=result.byte_count,
                sha256=result.sha256,
            )
        )
        if guard.failed:
            raise AcquisitionFailure(ReasonCode.INTERNAL_FAILURE)
        return result
    except AcquisitionFailure as error:
        if error.reported:
            raise
        failure = _emit_failure(
            guard,
            error.failure.reason,
            fingerprint_hex_chars=getattr(config, "fingerprint_hex_chars", 16),
        )
        raise AcquisitionFailure(failure.reason, reported=True) from None
    except (GraphError, CandidateError, DownloadError, OriginUnauthenticated) as error:
        failure = _emit_failure(
            guard,
            error.code,
            fingerprint_hex_chars=getattr(config, "fingerprint_hex_chars", 16),
        )
        raise AcquisitionFailure(failure.reason, reported=True) from None
    except Exception:
        failure = _emit_failure(
            guard,
            ReasonCode.INTERNAL_FAILURE,
            fingerprint_hex_chars=getattr(config, "fingerprint_hex_chars", 16),
        )
        raise AcquisitionFailure(failure.reason, reported=True) from None


def run_provenance(
    config: AcquisitionConfig,
    credentials: Mapping[str, str],
    graph_factory=None,
    event_sink: EventSink = lambda event: None,
) -> ArtifactProvenance:
    """Backfill a durable provenance sidecar for an artifact already on disk.

    Selects exactly as ``run_acquisition`` does -- identical authentication,
    bounded mailbox scan, candidate recognition, and exactly-one selection --
    but never constructs a ``DownloadPolicy`` and never calls
    ``download_artifact``. The artifact named by the selected order must
    already exist at ``config.output_dir / f"Order_{selected.order_id}.zip"``;
    this streams it in 1 MiB chunks to derive the true digest and byte count
    before writing the sidecar, so an operator holding an artifact acquired
    before this existed can produce one without re-downloading it.
    """

    guard = _EmitOnce(event_sink)

    try:
        validate_acquisition_policy(config)
        _require_credentials(credentials)
        _suppress_dependency_logs()
        graph_factory = GraphMailbox if graph_factory is None else graph_factory
        graph = graph_factory(config=config, credentials=credentials)
        cutoff_utc = datetime.now(timezone.utc) - timedelta(days=config.lookback_days)
        candidates = []
        for metadata in graph.iter_metadata(cutoff_utc):
            candidate = recognize_candidate(
                metadata,
                lambda message_id=metadata.graph_message_id: graph.get_mime_content(
                    message_id
                ),
                allowed_senders=config.allowed_senders,
                allowed_order_ids=config.allowed_order_ids,
                allow_order_id_mismatch=config.allow_order_id_mismatch,
                required_authentication_results=config.required_authentication_results,
                trusted_authserv_ids=config.trusted_authserv_ids,
            )
            if candidate is not None:
                candidates.append(candidate)
        selected = select_candidate(candidates)
        message_fingerprint = fingerprint(
            selected.graph_message_id, config.fingerprint_hex_chars
        )
        guard.emit(
            SuccessEvent.candidate_selected(
                order_id=selected.order_id,
                received_at=selected.received_datetime_utc,
                sender=selected.sender,
                graph_message_id=selected.graph_message_id,
                fingerprint_hex_chars=config.fingerprint_hex_chars,
            )
        )

        artifact_path = config.output_dir / f"Order_{selected.order_id}.zip"
        if not artifact_path.is_file():
            raise AcquisitionFailure(ReasonCode.PROVENANCE_UNAVAILABLE)

        digest = hashlib.sha256()
        byte_count = 0
        try:
            with open(artifact_path, "rb") as source:
                while True:
                    chunk = source.read(1024 * 1024)
                    if not chunk:
                        break
                    digest.update(chunk)
                    byte_count += len(chunk)
        except OSError:
            raise AcquisitionFailure(ReasonCode.PROVENANCE_UNAVAILABLE) from None

        provenance = ArtifactProvenance(
            order_id=selected.order_id,
            message_fingerprint=message_fingerprint,
            sha256=digest.hexdigest(),
            byte_count=byte_count,
        )
        write_provenance_sidecar(
            artifact_path,
            order_id=provenance.order_id,
            message_fingerprint=provenance.message_fingerprint,
            sha256=provenance.sha256,
            byte_count=provenance.byte_count,
        )
        guard.emit(
            SuccessEvent.artifact_verified(
                order_id=provenance.order_id,
                byte_count=provenance.byte_count,
                sha256=provenance.sha256,
            )
        )
        if guard.failed:
            raise AcquisitionFailure(ReasonCode.INTERNAL_FAILURE)
        return provenance
    except AcquisitionFailure as error:
        if error.reported:
            raise
        failure = _emit_failure(
            guard,
            error.failure.reason,
            fingerprint_hex_chars=getattr(config, "fingerprint_hex_chars", 16),
        )
        raise AcquisitionFailure(failure.reason, reported=True) from None
    except (GraphError, CandidateError, DownloadError, OriginUnauthenticated) as error:
        failure = _emit_failure(
            guard,
            error.code,
            fingerprint_hex_chars=getattr(config, "fingerprint_hex_chars", 16),
        )
        raise AcquisitionFailure(failure.reason, reported=True) from None
    except Exception:
        failure = _emit_failure(
            guard,
            ReasonCode.INTERNAL_FAILURE,
            fingerprint_hex_chars=getattr(config, "fingerprint_hex_chars", 16),
        )
        raise AcquisitionFailure(failure.reason, reported=True) from None


def load_discovery_config(path: Path) -> DiscoveryRunConfig:
    """Load Phase 2's complete non-secret policy, then apply its contract.

    Reuses ``load_config`` for the shared TOML shape work and mailbox/download
    semantics (including the complete five-section key-set check), then
    performs only TOML shape work for ``[extraction]``/``[discovery]`` --
    key-set equality, type extraction, ``Path`` construction, and run-root
    resolution against the config file's parent -- before delegating every
    semantic check to ``validate_discovery_policy``, exactly as ``load_config``
    delegates to ``validate_acquisition_policy``.
    """

    acquisition_config = load_config(path)
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
        extraction = raw["extraction"]
        discovery = raw["discovery"]
        if not isinstance(extraction, dict) or set(extraction) != _EXTRACTION_KEYS:
            raise AcquisitionFailure("config_invalid")
        if not isinstance(discovery, dict) or set(discovery) != _DISCOVERY_KEYS:
            raise AcquisitionFailure("config_invalid")

        run_dir_value = _strict_string(extraction["run_dir"])
        configured_run_dir = Path(run_dir_value)
        if configured_run_dir.is_absolute() or any(
            part in {"", ".", ".."} for part in configured_run_dir.parts
        ):
            raise AcquisitionFailure("config_invalid")
        config_root = path.parent.resolve()
        run_root = (config_root / configured_run_dir).resolve()
        if run_root != config_root and config_root not in run_root.parents:
            raise AcquisitionFailure("config_invalid")

        supported_formats = _string_list(discovery["supported_formats"])

        config = DiscoveryRunConfig(
            artifacts_dir=acquisition_config.output_dir,
            run_root=run_root,
            fingerprint_hex_chars=acquisition_config.fingerprint_hex_chars,
            allowed_order_ids=acquisition_config.allowed_order_ids,
            max_total_bytes=_bounded_integer(
                extraction["max_total_bytes"], 1, 10 * 1024**4
            ),
            max_member_bytes=_bounded_integer(
                extraction["max_member_bytes"], 1, 10 * 1024**4
            ),
            max_member_count=_bounded_integer(
                extraction["max_member_count"], 1, 10_000_000
            ),
            max_compression_ratio=_bounded_integer(
                extraction["max_compression_ratio"], 1, 10_000
            ),
            supported_formats=supported_formats,
            ogrinfo_timeout_seconds=_bounded_integer(
                discovery["ogrinfo_timeout_seconds"], 1, 3600
            ),
        )
        validate_discovery_policy(config)
        return config
    except AcquisitionFailure:
        raise
    except (OSError, UnicodeError, tomllib.TOMLDecodeError, KeyError, TypeError):
        raise AcquisitionFailure("config_invalid") from None


def load_database_config(path: Path) -> DatabaseRunConfig:
    """Load Phase 3's complete non-secret policy, then apply its contract.

    Reuses ``load_discovery_config`` for the shared TOML shape work and every
    Phase 1/Phase 2 semantic check (including the complete five-section
    key-set check), then performs only TOML shape work for ``[database]`` --
    key-set equality and type extraction -- before delegating every semantic
    check to ``validate_database_policy``, exactly as ``load_discovery_config``
    delegates to ``validate_discovery_policy``. There is deliberately no
    password field on ``DatabaseRunConfig``: the one secret in this phase
    reaches the process only through the ``VICMAP_DB_PASSWORD`` environment
    variable, read separately by the caller.
    """

    discovery_config = load_discovery_config(path)
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
        database = raw["database"]
        if not isinstance(database, dict) or set(database) != _DATABASE_KEYS:
            raise AcquisitionFailure("config_invalid")

        index_columns = _string_list(database["index_columns"])

        config = DatabaseRunConfig(
            run_root=discovery_config.run_root,
            fingerprint_hex_chars=discovery_config.fingerprint_hex_chars,
            allowed_order_ids=discovery_config.allowed_order_ids,
            host=_strict_string(database["host"]),
            port=_bounded_integer(database["port"], 1, 65535),
            dbname=_strict_string(database["dbname"]),
            user=_strict_string(database["user"]),
            staging_schema=_strict_string(database["staging_schema"]),
            publish_schema=_strict_string(database["publish_schema"]),
            target_srid=_bounded_integer(database["target_srid"], 1024, 998999),
            index_columns=index_columns,
            gt=_bounded_integer(database["gt"], 1, 1_000_000),
            connect_timeout_seconds=_bounded_integer(
                database["connect_timeout_seconds"], 1, 300
            ),
            statement_timeout_seconds=_bounded_integer(
                database["statement_timeout_seconds"], 1, 86400
            ),
            lock_timeout_seconds=_bounded_integer(
                database["lock_timeout_seconds"], 1, 3600
            ),
            reader_user=_strict_string(database["reader_user"]),
        )
        validate_database_policy(config)
        return config
    except AcquisitionFailure:
        raise
    except (OSError, UnicodeError, tomllib.TOMLDecodeError, KeyError, TypeError):
        raise AcquisitionFailure("config_invalid") from None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Acquire one trusted Vicmap artifact")
    parser.add_argument("--config", type=Path, default=Path("vicmap.toml"))
    parser.add_argument(
        "--provenance-only",
        action="store_true",
        help=(
            "Backfill the provenance sidecar for an artifact already on disk "
            "instead of downloading a new one."
        ),
    )
    args = parser.parse_args(argv)

    def render_event(event: object) -> None:
        # A rendering fault (broken pipe, malformed event) must never escape
        # main -- run_acquisition's _EmitOnce guard already isolates this,
        # but this is defense in depth for any other caller of render_event.
        try:
            if isinstance(event, SuccessEvent):
                render_success(event)
            elif isinstance(event, ProgressEvent):
                render_progress(event)
            elif isinstance(event, SafeFailure):
                render_failure(event)
            else:
                render_failure(SafeFailure(ReasonCode.INTERNAL_FAILURE))
        except (KeyboardInterrupt, SystemExit):
            raise
        except Exception:
            pass

    try:
        config = load_config(args.config)
        if args.provenance_only:
            run_provenance(config, os.environ, event_sink=render_event)
        else:
            run_acquisition(config, os.environ, event_sink=render_event)
    except AcquisitionFailure as error:
        if not error.reported:
            try:
                render_failure(error.failure)
            except (KeyboardInterrupt, SystemExit):
                raise
            except Exception:
                pass
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
