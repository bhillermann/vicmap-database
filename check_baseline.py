"""Read-only baseline completion check (RPT-04, D-181).

``check_baseline.py --config vicmap.toml`` scans the Inbox once, then decides,
for every order the scan classifies as downloadable or expired, whether the
order's layers are published in the ``vicmap`` schema and readable by the
reader role. It proves readability by logging in as the reader, never by
trusting the audit ledger alone. It writes ``reports/<UTC ts>/inventory.json``
and ``reports/<UTC ts>/completion.json`` and prints one closed-vocabulary line
per order plus one closing line. It exits 0 only when at least one order was
checked, every one is complete, and the scan saw no allowlisted mail it could
not classify (D-185, D-189, review WR-01).

It never downloads, stages, publishes, locks or writes an audit row. Both
database passwords (the loader's and the reader's) come only from the
environment. The O365 credential is read-only but tenant-wide, not scoped to
one mailbox, and reaches only the unchanged ``GraphMailbox``. The database and
reader work arrive through the runtime factory; the verdict itself lives in
``vicmap_acquire.completion``.

All output is closed-vocabulary and redacted: stdout carries only the
completion events and stderr only ``failure`` events. No DSN, password, host,
path, URL, sender or message ID is ever printed (RPT-03, PROHIB-38).
"""

from __future__ import annotations

import argparse
import os
from collections.abc import Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from vicmap_acquire import completion
from vicmap_acquire.config import AcquisitionFailure
from vicmap_acquire.evidence import (
    ReasonCode,
    SafeFailure,
    render_failure,
    render_success,
)
from vicmap_acquire.graph import GraphFailure, GraphMailbox


_REASON_BY_CODE = {reason.value: reason for reason in ReasonCode}


def _reason_for(code: str) -> ReasonCode:
    return _REASON_BY_CODE.get(code, ReasonCode.INTERNAL_FAILURE)


def _render_failure_safely(event: SafeFailure) -> None:
    # A rendering fault (broken pipe, closed stderr) must never escape main.
    try:
        render_failure(event)
    except (KeyboardInterrupt, SystemExit):
        raise
    except Exception:
        pass


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _parse_args(argv):
    parser = argparse.ArgumentParser(
        description="Check whether every Vicmap order in the Inbox is published "
        "and readable (read only)"
    )
    parser.add_argument("--config", type=Path, default=Path("vicmap.toml"))
    return parser.parse_args(argv)


def main(
    argv: list[str] | None = None,
    *,
    environ: Mapping[str, str] | None = None,
    graph_factory: Callable[..., object] = GraphMailbox,
    clock: Callable[[], datetime] = _utc_now,
    runtime_factory: Callable[..., completion.CompletionRuntime] | None = None,
) -> int:
    args = _parse_args(argv)
    environ = os.environ if environ is None else environ
    try:
        if runtime_factory is None:
            # Resolved lazily so --help and the tests load no database code.
            from vicmap_acquire import completion_runtime

            runtime_factory = completion_runtime.production_completion_runtime
        runtime = runtime_factory(
            args.config, environ, graph_factory=graph_factory, clock=clock
        )
        outcome = completion.run_completion_check(runtime)
        # Rendered only after both report files are durably written.
        for event in outcome.events:
            render_success(event)
    except AcquisitionFailure as error:
        _render_failure_safely(error.failure)
        return 1
    except GraphFailure as error:
        # D-102: graph_auth_failed, mailbox_access_failed or graph_scan_failed.
        _render_failure_safely(AcquisitionFailure(error.code).failure)
        return 1
    except completion.CompletionFailure as error:
        _render_failure_safely(SafeFailure(_reason_for(error.code)))
        return 1
    except (KeyboardInterrupt, SystemExit):
        raise
    except Exception:
        _render_failure_safely(SafeFailure(ReasonCode.INTERNAL_FAILURE))
        return 1
    return outcome.exit_code


if __name__ == "__main__":
    raise SystemExit(main())
