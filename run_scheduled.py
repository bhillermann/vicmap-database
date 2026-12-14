"""The scheduled run: retention, batch, completion check, staging prune (RUN-01).

``run_scheduled.py --config <path>``

One invocation runs the four steps named in ``vicmap_acquire.scheduled.STEPS``
in order -- ``retention``, ``batch``, ``completion``, ``staging_prune`` -- each
as its own subprocess with the path given here passed on exactly as written
(D-213), so the ten existing CLIs stay unchanged and keep their own contracts
(D-195). Their output is echoed live. A failing step never stops the cycle:
every later step still runs, and the cycle exits 1.

``--config`` is required, with no default: a scheduler's unit file must name
the file it runs, and a bare run in some other working directory must not
silently pick up a different ``vicmap.toml``.

Every invocation that gets past argument parsing prints exactly one
``run_finished`` line, the last on stdout, and writes ``last-run.json`` beside
the config file (schema version 1, atomically) unless it stood down because
another run holds ``.scheduled.lock`` or a hand run holds ``.batch.lock`` at
start-up (D-230): a stand-down writes neither ``last-run.json`` nor
``standing.json``, so the holder's record is never replaced. Output is closed-vocabulary only:
no host, path, URL, sender, subject, message ID or secret is ever printed
(D-208, D-209). The exit status is the outcome's: 0 for a completed cycle or a
stand-down, 1 for a failure or a failed preflight (``vicmap_acquire.scheduled``
documents the full contract).

File modes (D-232): ``last-run.json``, ``standing.json`` and the report files
are always written with mode 0640, whatever the caller's umask, so the service
group can read them. A hand run outside the NixOS module (for example under
``umask 077``) therefore produces group-readable files, where mkstemp's 0600
used to apply. The contents are closed-vocabulary, so this is accepted rather
than made a mode parameter; on a host where the primary group is shared with
other users, run the scheduled run as a user with a private group.

There is no per-step timeout (D-203): the scheduler's ``TimeoutStartSec`` (Phase
12) is the only bound on a run. SIGTERM is forwarded to the step that is running
and the cycle still writes ``standing.json`` and ``last-run.json`` and prints its
one ``run_finished`` line, with outcome ``killed``, before exiting 143; later
steps are recorded ``not_run`` and ``last_success`` does not advance. SIGINT is
not handled specially.
"""

from __future__ import annotations

import argparse
import os
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime, timezone
from pathlib import Path

from vicmap_acquire import scheduled


def _parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run the scheduled cycle: retention, batch, completion check, staging prune"
    )
    parser.add_argument(
        "--config",
        type=Path,
        required=True,
        help="Path to vicmap.toml; passed unchanged to every step.",
    )
    return parser.parse_args(argv)


def main(
    argv: Sequence[str] | None = None,
    *,
    environ: Mapping[str, str] | None = None,
    clock: Callable[[], datetime] | None = None,
    runner: scheduled.Runner | None = None,
    steps: Sequence[scheduled.Step] | None = None,
    script_dir: Path | None = None,
) -> int:
    args = _parse_args(argv)
    control = scheduled.CycleControl()
    with scheduled.terminate_on_sigterm(control):
        return scheduled.run_cycle(
            args.config,
            environ=os.environ if environ is None else environ,
            clock=(lambda: datetime.now(timezone.utc)) if clock is None else clock,
            runner=scheduled.popen_runner if runner is None else runner,
            steps=scheduled.STEPS if steps is None else steps,
            script_dir=scheduled.SCRIPT_DIR if script_dir is None else script_dir,
            control=control,
        )


if __name__ == "__main__":
    raise SystemExit(main())
