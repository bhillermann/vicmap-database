"""Guarded Phase 3 CLI: read policy, prove identity/privilege, stage one manifest.

Modeled on ``discover_order.py``'s shape -- a frozen policy loaded from
``vicmap.toml``, one ordered orchestration seam, and the same
deliberately-unguarded ``render_event`` idiom (``run_staging`` wraps every
call to this sink in its own ``read_mailbox._EmitOnce`` guard -- the one
emit-once isolation boundary -- so a rendering fault must be visible to that
guard, not silently absorbed a second time here). ``--preflight-only`` stops
after reporting the connection identity and proving the loader's staging
privileges, before any manifest is read or any layer is loaded.

D-172 amends this v0.1 CLI, as D-124 amended ``publish_order.py``: after the
config loads it takes the batch's run-root file lock, before reading the
password or opening any connection, and refuses with one ``batch_lock_held``
line while a batch run holds it. The staging call sequence lives in
``stage_run_directory`` so the batch shares this exact order.
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path

import read_mailbox
from vicmap_acquire import staging
from vicmap_acquire.evidence import (
    ProgressEvent,
    ReasonCode,
    SafeFailure,
    SuccessEvent,
    render_failure,
    render_progress,
    render_success,
)
from vicmap_acquire.manifest import (
    ManifestFailure,
    ManifestUnreadable,
    manifest_digest,
    read_manifest,
)
from vicmap_acquire.runlock import RunLockHeld, RunLockUnavailable, acquire_run_lock


_REASON_BY_CODE = {reason.value: reason for reason in ReasonCode}


def _reason_for(code: str) -> ReasonCode:
    return _REASON_BY_CODE.get(code, ReasonCode.INTERNAL_FAILURE)


def _most_recent_run_directory(run_root: Path, order_id: str) -> Path:
    """Return the lexicographically greatest (D-32's ``%Y%m%dT%H%M%SZ``
    timestamp sorts chronologically) run subdirectory for ``order_id`` --
    the same directory ``extract_artifact`` created and ``manifest.json``
    lives in. No such directory is the closed ``manifest_unreadable``
    failure, not a configuration error: the order's Phase 2 run is simply
    missing, not misconfigured."""

    order_root = run_root / order_id
    try:
        candidates = sorted(
            (path for path in order_root.iterdir() if path.is_dir()),
            key=lambda path: path.name,
        )
    except OSError:
        raise ManifestUnreadable() from None
    if not candidates:
        raise ManifestUnreadable()
    return candidates[-1]


def stage_run_directory(
    run_directory: Path,
    *,
    policy: staging.StagingPolicy,
    password: str,
    event_sink,
) -> tuple[staging.LayerValidation, ...]:
    """Stage one discovery run directory's manifest and record its PASS rows.

    The one staging call sequence, shared by ``main`` and the batch: read the
    manifest, ``run_staging`` every layer, then one ``record_validation`` per
    layer. Every name is called through this module's own bindings so a test
    patching ``stage_order.read_manifest`` (or ``staging.*``) still applies.
    """

    manifest = read_manifest(run_directory)
    # D-48's suffix names the *discovery* run the manifest came from --
    # the run directory's own timestamp component -- rather than the
    # moment staging happened. Two staging attempts over the same
    # manifest then reuse the same staging table name, and the second
    # fails loudly on an existing table (ogr2ogr rejects a layer that
    # already exists without -overwrite/-append) rather than silently
    # creating a near-duplicate under a fresh now() timestamp.
    run_timestamp = run_directory.name

    validations = staging.run_staging(
        manifest,
        policy,
        password=password,
        run_timestamp=run_timestamp,
        diagnostics_dir=run_directory,
        event_sink=event_sink,
    )

    # D-68/D-70's Phase 3 back-fill: persist one durable PASS row per
    # layer only now -- run_staging above has already returned every
    # manifest layer's LayerValidation without raising, which is
    # exactly the all-layers-validated precondition a PASS set
    # requires. A failed run_staging call raises before this line is
    # ever reached, so a failed layer leaves no audit row (T-04-06).
    # zip pairs the manifest's own layer order with run_staging's
    # returned validations, which run_staging preserves in that same
    # order (D-42).
    digest = manifest_digest(run_directory)
    for layer, validation in zip(manifest.layers, validations):
        staging.record_validation(
            policy,
            password,
            run_timestamp=run_timestamp,
            manifest_digest=digest,
            target_table=layer.target_table,
            validation=validation,
        )
    return validations


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Stage one Vicmap order's manifest layers")
    parser.add_argument("--config", type=Path, default=Path("vicmap.toml"))
    parser.add_argument(
        "--preflight-only",
        action="store_true",
        help=(
            "Report connection identity and prove staging privileges, then "
            "exit without reading a manifest or loading anything."
        ),
    )
    args = parser.parse_args(argv)

    def render_event(event: object) -> None:
        if isinstance(event, SuccessEvent):
            render_success(event)
        elif isinstance(event, ProgressEvent):
            render_progress(event)
        elif isinstance(event, SafeFailure):
            render_failure(event)
        else:
            render_failure(SafeFailure(ReasonCode.INTERNAL_FAILURE))

    order_id: str | None = None
    try:
        run_config = read_mailbox.load_database_config(args.config)
        if len(run_config.allowed_order_ids) != 1:
            raise read_mailbox.AcquisitionFailure("config_invalid")
        order_id = run_config.allowed_order_ids[0]

        # D-172: refuse while a batch run holds the lock, before reading the
        # password or opening any connection; held until main returns.
        with acquire_run_lock(run_config.run_root):
            password = os.environ.get(staging.PASSWORD_ENV_VAR)
            if not password:
                raise read_mailbox.AcquisitionFailure("config_invalid")

            policy = staging.StagingPolicy(
                host=run_config.host,
                port=run_config.port,
                dbname=run_config.dbname,
                user=run_config.user,
                staging_schema=run_config.staging_schema,
                publish_schema=run_config.publish_schema,
                target_srid=run_config.target_srid,
                index_columns=run_config.index_columns,
                gt=run_config.gt,
                connect_timeout_seconds=run_config.connect_timeout_seconds,
                statement_timeout_seconds=run_config.statement_timeout_seconds,
                lock_timeout_seconds=run_config.lock_timeout_seconds,
            )

            identity = staging.read_database_identity(policy, password=password)
            render_event(
                SuccessEvent.database_identity(
                    host=identity.host,
                    port=identity.port,
                    dbname=identity.dbname,
                    role=identity.role,
                    server_version=identity.server_version,
                    postgis_version=identity.postgis_version,
                )
            )
            staging.preflight_staging_privileges(policy, password=password)

            if args.preflight_only:
                return 0

            run_directory = _most_recent_run_directory(run_config.run_root, order_id)
            stage_run_directory(
                run_directory,
                policy=policy,
                password=password,
                event_sink=render_event,
            )
    except read_mailbox.AcquisitionFailure as error:
        try:
            render_failure(SafeFailure(error.failure.reason, order_id=order_id))
        except (KeyboardInterrupt, SystemExit):
            raise
        except Exception:
            pass
        return 1
    except (RunLockHeld, RunLockUnavailable) as error:
        reason = (
            ReasonCode.BATCH_LOCK_HELD
            if isinstance(error, RunLockHeld)
            else ReasonCode.BATCH_LOCK_UNAVAILABLE
        )
        try:
            render_failure(SafeFailure(reason, order_id=order_id))
        except (KeyboardInterrupt, SystemExit):
            raise
        except Exception:
            pass
        return 1
    except staging.StagingFailure as error:
        try:
            render_failure(
                SafeFailure(
                    _reason_for(error.code),
                    order_id=order_id,
                    staging_table=getattr(error, "staging_table", None),
                    diagnostics_file=getattr(error, "diagnostics_file", None),
                )
            )
        except (KeyboardInterrupt, SystemExit):
            raise
        except Exception:
            pass
        return 1
    except ManifestFailure as error:
        try:
            render_failure(SafeFailure(_reason_for(error.code), order_id=order_id))
        except (KeyboardInterrupt, SystemExit):
            raise
        except Exception:
            pass
        return 1
    except (KeyboardInterrupt, SystemExit):
        raise
    except Exception:
        try:
            render_failure(SafeFailure(ReasonCode.INTERNAL_FAILURE, order_id=order_id))
        except (KeyboardInterrupt, SystemExit):
            raise
        except Exception:
            pass
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
