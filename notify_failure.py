"""The failure notifier: one plain-text email when a scheduled run fails (OPS-05).

``notify_failure.py --config <path>``

Run by the ``OnFailure=`` unit of the scheduled service (packaged as
``vicmap-notify-failure``). It reads the ``[notify]`` table of the given
``vicmap.toml`` (D-236), the ``last-run.json`` beside it and the ``MONITOR_*``
variables systemd sets, decides whether the record belongs to the failed run,
and sends exactly one message from the ``[mailbox]`` address to every
configured recipient through the project-owned registration, with
``saveToSentItems=false`` (NOTIF-02). ``vicmap_acquire.notify`` documents the
content contract (NOTIF-01): only values re-validated against a closed set or
a fixed pattern reach the subject or body.

The three credential names are the ones the batch reads (``O365_AUTH_ID``,
``O365_AUTH_SECRET``, ``TENANT_ID``), from the same secret source.

Exactly one ``notify_finished`` line is printed on stdout and the exit status
is its outcome's: 0 when the message was sent, 1 when the configuration was
invalid or Graph did not confirm the send (a ``notify_send_failed`` line). A
failed send never changes the failed job's own status; this process is a
separate unit with no ``OnFailure=`` of its own. The line carries no recipient,
mailbox, label or URL.
"""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import TextIO

from O365 import Account

from vicmap_acquire import evidence, notify
from vicmap_acquire.config import NotifyConfig, load_notify_config
from vicmap_acquire.evidence import SuccessEvent

_CREDENTIAL_NAMES = ("O365_AUTH_ID", "O365_AUTH_SECRET", "TENANT_ID")


def _parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Email the operator that a scheduled run failed"
    )
    parser.add_argument(
        "--config",
        type=Path,
        required=True,
        help="Path to vicmap.toml; last-run.json is read from the same directory.",
    )
    return parser.parse_args(argv)


def _emit(stdout: TextIO, **fields: str | None) -> None:
    evidence.render_success(SuccessEvent.notify_finished(**fields), stream=stdout)  # type: ignore[arg-type]
    stdout.flush()


def _compose(
    config: NotifyConfig,
    config_root: Path,
    environ: Mapping[str, str],
    now: datetime,
) -> notify.Composition:
    try:
        return notify.compose(notify.read_record_bytes(config_root), environ, config, now)
    except Exception:
        # A bug in the composition must not silence the email (D-243).
        return notify.compose(None, {}, config, now)


def main(
    argv: Sequence[str] | None = None,
    *,
    environ: Mapping[str, str] | None = None,
    clock: Callable[[], datetime] | None = None,
    account_factory: Callable[..., object] | None = None,
    stdout: TextIO | None = None,
) -> int:
    args = _parse_args(argv)
    env = os.environ if environ is None else environ
    now_clock = (lambda: datetime.now(timezone.utc)) if clock is None else clock
    out = sys.stdout if stdout is None else stdout

    try:
        config = load_notify_config(args.config)
    except Exception:
        _emit(
            out,
            outcome="failed",
            record_state="not_read",
            systemd_result=notify.read_monitor(env).result or "unknown",
            dedup="not_checked",
            failure_code="notify_config_invalid",
        )
        return 1

    config_root = Path(args.config).parent.resolve()  # D-213
    composition = _compose(config, config_root, env, now_clock())

    sent = False
    try:
        mailer = notify.GraphMailer(
            {name: env.get(name) for name in _CREDENTIAL_NAMES},  # type: ignore[misc]
            config.mailbox,
            account_factory=Account if account_factory is None else account_factory,
        )
        sent = mailer.send(config.recipients, composition.subject, composition.body)
    except Exception:
        sent = False

    if not sent:
        _emit(
            out,
            outcome="failed",
            record_state=composition.record_state,
            systemd_result=composition.systemd_result,
            dedup="not_checked",
            failure_code="notify_send_failed",
        )
        return 1
    _emit(
        out,
        outcome="sent",
        record_state=composition.record_state,
        systemd_result=composition.systemd_result,
        dedup="not_checked",
        failure_code=None,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
