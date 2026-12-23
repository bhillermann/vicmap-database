"""The scheduled cycle: four steps, one verdict, one state file (Phase 11).

``run_scheduled.py --config <path>`` calls :func:`run_cycle`. The cycle runs
the steps named in the single :data:`STEPS` table, in order, each as a real
subprocess (D-191, D-193)::

    [sys.executable, <script_dir>/<script>, --config, <path exactly as given>, ...]

Reordering or adding a step is a one-line change to that table. The path is
passed exactly as the operator gave it (D-213); ``last-run.json`` is written
beside it, in the directory of the given path (never the file's symlink
target, the rule the config loaders use).

A step that fails never stops the loop (RUN-01, RUN-02): every later step
still runs and the cycle exits 1. Each step's output is echoed live to this
process's own stdout and stderr, byte for byte, while a bounded allowlisted
parse retains only the closed-vocabulary events the classifier needs.

Classification fails closed (D-195). Only events that rebuild, through their
own ``SuccessEvent``/``SafeFailure`` constructor, into exactly the object
that was parsed are believed; the return code must agree with the closing
event, and a retention or staging prune closing event must also carry the mode
and policy the cycle requested (mode delete with the three [scheduled]
retention values; mode drop with older_than_seconds equal to
staging_retention_days days), so a dropped --yes or a child that read other
values is step_output_unrecognised. Any line, code or shape the rules do not recognise makes the step a
hard failure with ``step_output_unrecognised``. Nothing a child printed as
free text is ever copied into ``run_finished`` or ``last-run.json``: only
closed codes, regex-validated order IDs, counts, UTC timestamps and the
report directory name cross over (D-208, D-209).

Exit contract (RUN-02, D-194 to D-196; the closed outcome names and their exit
codes are ``_SCHEDULED_OUTCOME_EXIT_CODES`` in ``vicmap_acquire.evidence``)::

    outcome                          exit  last_success  when
    completed                          0   advances      every step ok
    completed_with_standing_actions    0   advances      no hard failure; at least
                                                         one standing condition
    completed_with_skips               0   unchanged     no hard failure; at least
                                                         one step skipped because
                                                         it found .batch.lock held
    skipped_lock_held                  0   unchanged     a stand-down at start-up:
                                                         .scheduled.lock or
                                                         .batch.lock held, no step ran;
                                                         a .scheduled.lock stand-down
                                                         writes no state file
    failed                             1   unchanged     any step failed, a lock
                                                         could not be taken, a
                                                         standing condition aged
                                                         past the escalation
                                                         window
                                                         (standing_action_escalated
                                                         with the order ID),
                                                         standing.json is
                                                         malformed
                                                         (standing_state_invalid),
                                                         a state file could not
                                                         be written, or an
                                                         internal fault
    preflight_failed                   1   unchanged     a config section did not
                                                         load or a secret is
                                                         missing; no step ran
    killed                           143   unchanged     SIGTERM was forwarded

A standing condition never masks a hard failure: with any hard condition present
the cycle is ``failed``, though the standing conditions the steps still saw are
reported so their clocks are not lost. ``last_success`` (D-204) advances only for
``completed`` and ``completed_with_standing_actions``.

The standing set is exactly two kinds (D-196): an *expired* order awaiting an
operator zip (``awaiting_operator_zip`` plus the order ID) and allowlisted mail
the scan could not classify (``unclassified_mail``, a scan-level entry with no
order ID). The same (code, order ID) seen by both the batch and the completion
check is one entry. Everything else is hard and stays hard: an order held for
review, a disk-space skip, a failed order, a kept drop file, any stderr failure
line even at exit 0 (such as ``batch_cleanup_failed``), an incomplete order for
any other reason, and every unknown or unparseable line or code. Reclassifying
unclassified mail as standing happens only here: ``check_baseline`` keeps its own
verdict and exit code.

Standing conditions do not nag forever and are not forgotten (D-197 to D-199).
``<config root>/standing.json`` keeps, per (condition code, order ID or the
scan-level key), the UTC time the run FIRST saw the condition; the file is read
after the ``.batch.lock`` probe and written after the steps, both before
``last-run.json``, and deleting it only restarts the clocks. A condition seen
for MORE than ``standing_escalation_days`` is a hard failure: the run exits 1
with ``standing_action_escalated`` and the order ID, and ``last-run.json`` marks
that standing action escalated. The comparison is a full-precision UTC
timedelta (see :func:`advance_standing`). A clock is dropped only when a step
that observes that condition finished with its closing event and did not list
it; a step that failed without its closing event, was skipped, killed or not
run observes nothing, so a flaky step can never reset a clock (research Pitfall
4). A malformed ``standing.json`` is a hard failure, ``standing_state_invalid``:
the steps still run (research A4), the file is left byte for byte as found for
the operator, and the standing actions are reported with ``first_seen`` null,
because silently resetting would let a standing condition escape escalation by
corrupting or truncating its own state.

Documented choices (research assumptions, each one row of ``classify_step`` or
``aggregate``; none is operator-confirmed):

* A1 -- a step whose only output is ``batch_lock_held`` failure lines (exit 1,
  no closing event) is ``skipped``; later steps still run; the cycle is
  ``completed_with_skips`` and ``last_success`` does not advance.
* A2 -- a batch order recorded as ``not_processed`` (order issue, no ready
  notification) is neither standing nor hard.
* A3 -- a published or recognised order carrying ``batch_cleanup_failed`` is a
  hard failure of the batch step although ``run_baseline`` exits 0.
* A5 -- unclassified mail is standing only when the completion check saw at least
  one in-scope order; zero in-scope orders is the hard ``completion_no_orders``.

A step that died by a signal this process did not send (a negative return code,
or 143) is a hard failure, ``step_killed``; only the ``terminated`` flag makes a
step ``killed`` (research Pitfall 6).

There is no per-step timeout (D-203): Phase 12's ``TimeoutStartSec`` is the only
bound on a run. When systemd (or an operator) sends SIGTERM, :func:`terminate_on_sigterm`
makes the handler set a flag and forward the signal to the step that is running;
the cycle never raises out of the handler. That step is recorded ``killed``,
every later step ``not_run``, ``standing.json`` and ``last-run.json`` are still
written, exactly one ``run_finished`` line is still emitted with outcome
``killed``, and the process exits 143. ``last_success`` does not advance. SIGINT
is not handled like SIGTERM: D-203 names SIGTERM only, and a child shares a
terminal's process group, so Ctrl-C reaches it directly.

The cycle's entry runs in this order (D-200 to D-202): take
``<config root>/.scheduled.lock`` (held: stand down; unusable: fail); preflight
(every config section loads, five secret env vars present, never a value read
into any output); probe ``<run root>/.batch.lock`` and release it at once (held:
stand down; unusable: fail); then the steps. The scheduled lock is held until
``last-run.json`` is written and ``run_finished`` is emitted. A stand-down on
a held ``.scheduled.lock`` runs nothing and writes neither ``last-run.json`` nor
``standing.json``; it only prints its ``run_finished`` line, because only the
lock holder may write those files. A prior failure therefore stays visible for
the whole of a long holder run, and the holder's final record and its
``last_success`` can never be replaced by a stale copy (G-11-2a, review WR-01,
superseding research Pitfall 10). The ``.batch.lock`` stand-down at start-up (a
hand run through the wrapper holding it) follows the same rule (D-230, D-200 as
amended): it runs nothing, writes neither file and only prints its
``run_finished`` line, so a hand run can never mask a prior failed record. Every
early failure (preflight, an unusable lock) still writes ``last-run.json`` with
all four steps ``not_run`` and ``last_success`` carried forward.

``last_success`` (D-204) advances to this run's ``finished_at`` only when the
run is healthy; otherwise the previous file's value is carried forward
unchanged, and a missing or malformed previous file reads as null.

Every invocation that gets past argument parsing emits exactly one
``run_finished`` line, the last line on stdout (D-205, D-194), and writes
``last-run.json`` (schema version 1, atomically) unless it stood down on a held
``.scheduled.lock`` or on a ``.batch.lock`` found held at start-up (D-230).

This module imports no database driver and neither the staging nor the
publish module.
"""

from __future__ import annotations

import contextlib
import json
import signal
import subprocess
import sys
import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import IO, Protocol, TextIO

from vicmap_acquire import evidence, runlock, scheduled_state
from vicmap_acquire.config import (
    AcquisitionFailure,
    ScheduledConfig,
    load_batch_config,
    load_config,
    load_database_disk_config,
    load_inventory_config,
    load_operator_zip_config,
    load_scheduled_config,
)
from vicmap_acquire.evidence import ReasonCode, SafeFailure, SuccessEvent

SCRIPT_DIR = Path(__file__).resolve().parent.parent

# Bounds on what one child can make this process hold (T-11-02): a chunk
# longer than this is echoed but never parsed, and retained events are capped.
_MAX_LINE_CHARS = 65536
_MAX_RETAINED_EVENTS = 100000

_RETAINED_STDOUT_EVENTS = frozenset(
    {
        "artifact_retention_finished",
        "batch_order_recorded",
        "batch_run_finished",
        "completion_order_checked",
        "completion_check_finished",
        "staging_prune_finished",
    }
)
_FAILURE_EVENT = "failure"

_STEP_UNRECOGNISED = "step_output_unrecognised"
_INTERNAL_FAILURE = ReasonCode.INTERNAL_FAILURE.value

# D-201: the cycle's own lock, at the config root beside last-run.json.
SCHEDULED_LOCK_FILE_NAME = ".scheduled.lock"

# D-202: the five secrets the steps read, checked for presence only. They are
# literals so this module never imports the staging or publish modules; a test
# pins them against staging.PASSWORD_ENV_VAR, publish.READER_PASSWORD_ENV_VAR
# and read_mailbox's three names.
REQUIRED_SECRET_ENV_VARS = (
    "O365_AUTH_ID",
    "O365_AUTH_SECRET",
    "TENANT_ID",
    "VICMAP_DB_PASSWORD",
    "VICMAP_READER_PASSWORD",
)


# ------------------------------------------------------------- step table


@dataclass(frozen=True)
class Step:
    """One row of the table: the closed step name, its script, its extra argv
    (after ``--config <path>``) and the closing-event values that argv requests
    (G-11-2b), all of which may depend on the config. ``closing`` stays beside
    ``args`` so one row edit changes the request and its expectation together."""

    name: str
    script: str
    args: Callable[[ScheduledConfig], tuple[str, ...]]
    closing: Callable[[ScheduledConfig], Mapping[str, object]]


# D-191: the order is the order of this tuple. D-192: the 14-day staging prune
# is a scheduled-run-only reversal of D-168, passed explicitly here; a
# hand-run prune_staging.py still has no default age. G-11-2b: the closing
# values each row requests sit beside its argv, so a prune that did not do what
# was asked (a dropped --yes, other policy values) cannot pass as ok.
STEPS: tuple[Step, ...] = (
    Step(
        "retention",
        "prune_artifacts.py",
        lambda cfg: ("--yes",),
        lambda cfg: {
            "mode": "delete",
            "keep_superseded": cfg.keep_superseded,
            "report_retention_days": cfg.report_retention_days,
            "run_retention_days": cfg.run_retention_days,
        },
    ),
    Step("batch", "run_baseline.py", lambda cfg: (), lambda cfg: {}),
    Step("completion", "check_baseline.py", lambda cfg: (), lambda cfg: {}),
    Step(
        "staging_prune",
        "prune_staging.py",
        lambda cfg: ("--older-than", f"{cfg.staging_retention_days}d", "--yes"),
        lambda cfg: {
            "mode": "drop",
            "older_than_seconds": cfg.staging_retention_days * 86400,
        },
    ),
)

# The closing fields each step must be classified with; classify_step refuses
# any other key set, so the cross-check cannot be skipped silently.
_EXPECTED_CLOSING_FIELDS: dict[str, frozenset[str]] = {
    "retention": frozenset(
        {"mode", "keep_superseded", "report_retention_days", "run_retention_days"}
    ),
    "staging_prune": frozenset({"mode", "older_than_seconds"}),
}

# What each step's closing event and per-order event are called.
_CLOSING_EVENT = {
    "retention": "artifact_retention_finished",
    "batch": "batch_run_finished",
    "completion": "completion_check_finished",
    "staging_prune": "staging_prune_finished",
}
_ORDER_EVENT = {
    "batch": "batch_order_recorded",
    "completion": "completion_order_checked",
}
_HEALTHY_BATCH_STATUSES = frozenset(
    {"published", "recognised", "skipped_published", "not_processed"}
)
# The closing event's per-status count field for each batch order status.
_BATCH_COUNT_FIELD = {
    "published": "published_count",
    "recognised": "recognised_count",
    "skipped_published": "skipped_published_count",
    "failed": "failed_count",
    "skipped_disk_space": "skipped_disk_space_count",
    "waiting_for_zip": "waiting_for_zip_count",
    "held_for_review": "held_for_review_count",
    "not_processed": "not_processed_count",
}
# rc 0 pairs with a clean result, rc 1 with the failing one; any other pairing
# is a disagreement between the child's exit status and its own closing line.
_BATCH_RESULT_FOR_RETURNCODE = {0: "completed", 1: "completed_with_failures"}
_COMPLETION_RESULT_FOR_RETURNCODE = {0: "complete", 1: "incomplete"}
_AWAITING_OPERATOR_ZIP = "awaiting_operator_zip"
_UNCLASSIFIED_MAIL = "unclassified_mail"
_BATCH_LOCK_HELD = ReasonCode.BATCH_LOCK_HELD.value
# 128 + SIGTERM, what the batch's own handler exits with (research Pitfall 6).
_SIGTERM_EXIT_CODE = 143


# ----------------------------------------------------------- subprocesses


@dataclass(frozen=True)
class StepRun:
    """What one child process left behind: its return code and the events
    the allowlisted parse retained. ``overflow`` is set when it printed more
    retained events than :data:`_MAX_RETAINED_EVENTS`."""

    returncode: int
    stdout_events: tuple[dict, ...]
    stderr_events: tuple[dict, ...]
    overflow: bool


class StepProcess(Protocol):
    def terminate(self) -> None: ...

    def wait(self) -> StepRun: ...


Runner = Callable[[Sequence[str], Mapping[str, str], TextIO, TextIO], StepProcess]


def _no_duplicate_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate key")
        result[key] = value
    return result


def parse_event_line(text: str, *, stream: str) -> dict | None:
    """The allowlisted parse: the event ``text`` carries, or ``None``.

    A chunk is accepted only when it is at most :data:`_MAX_LINE_CHARS` long,
    parses as a JSON object with no duplicate key, and its ``event`` is in
    the retained stdout set (``stream == "stdout"``) or is ``failure``
    (``stream == "stderr"``). Everything else is ``None``: it is still echoed,
    just never believed. This does not decide whether the event is well formed
    -- ``classify_step`` rebuilds it for that.
    """

    if stream not in ("stdout", "stderr"):
        raise ValueError("stream must be stdout or stderr")
    if len(text.rstrip("\r\n")) > _MAX_LINE_CHARS:
        return None
    try:
        document = json.loads(text, object_pairs_hook=_no_duplicate_keys)
    except (ValueError, RecursionError):
        return None
    if not isinstance(document, dict):
        return None
    name = document.get("event")
    allowed = _RETAINED_STDOUT_EVENTS if stream == "stdout" else {_FAILURE_EVENT}
    if not isinstance(name, str) or name not in allowed:
        return None
    return document


class _Sink:
    def __init__(self) -> None:
        self.events: list[dict] = []
        self.overflow = False


def _pump(pipe: IO[str], echo: TextIO, stream: str, sink: _Sink) -> None:
    """Echo ``pipe`` to ``echo`` verbatim and retain what parses."""

    continuation = False
    try:
        while True:
            chunk = pipe.readline(_MAX_LINE_CHARS + 1)
            if not chunk:
                return
            try:
                echo.write(chunk)
                echo.flush()
            except Exception:  # a closed or broken echo stream must not stop the drain
                pass
            # The rest of an over-long line is never parsed: its tail could
            # itself look like a JSON object.
            if not continuation:
                event = parse_event_line(chunk, stream=stream)
                if event is not None:
                    if len(sink.events) >= _MAX_RETAINED_EVENTS:
                        sink.overflow = True
                    else:
                        sink.events.append(event)
            continuation = not chunk.endswith("\n")
    finally:
        try:
            pipe.close()
        except Exception:
            pass


class _PopenProcess:
    def __init__(
        self,
        process: subprocess.Popen,
        threads: Sequence[threading.Thread],
        stdout_sink: _Sink,
        stderr_sink: _Sink,
    ) -> None:
        self._process = process
        self._threads = tuple(threads)
        self._stdout = stdout_sink
        self._stderr = stderr_sink

    def terminate(self) -> None:
        # Only a still-running child is signalled; one that has just exited is
        # not an error (a SIGTERM can land in that window).
        try:
            self._process.terminate()
        except (ProcessLookupError, OSError):
            pass

    def wait(self) -> StepRun:
        returncode = self._process.wait()
        for thread in self._threads:
            thread.join()
        return StepRun(
            returncode=returncode,
            stdout_events=tuple(self._stdout.events),
            stderr_events=tuple(self._stderr.events),
            overflow=self._stdout.overflow or self._stderr.overflow,
        )


def popen_runner(
    argv: Sequence[str], env: Mapping[str, str], stdout: TextIO, stderr: TextIO
) -> StepProcess:
    """Start ``argv`` with no timeout (D-203) and live-echo its output.

    The two daemon reader threads drain both pipes so a chatty child can never
    block on a full pipe; ``wait()`` joins them, so every echoed line is out
    before the caller goes on.
    """

    process = subprocess.Popen(
        list(argv),
        env=dict(env),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    stdout_sink, stderr_sink = _Sink(), _Sink()
    assert process.stdout is not None and process.stderr is not None
    threads = [
        threading.Thread(
            target=_pump,
            args=(process.stdout, stdout, "stdout", stdout_sink),
            daemon=True,
        ),
        threading.Thread(
            target=_pump,
            args=(process.stderr, stderr, "stderr", stderr_sink),
            daemon=True,
        ),
    ]
    for thread in threads:
        thread.start()
    return _PopenProcess(process, threads, stdout_sink, stderr_sink)


# --------------------------------------------------------- classification


@dataclass(frozen=True)
class StandingKey:
    """A standing operator action: a closed code and, when it concerns one
    order, that order's ID."""

    code: str
    order_id: str | None


@dataclass(frozen=True)
class StepResult:
    """One step's verdict. ``standing`` holds the standing conditions a trusted
    closing event listed (also for a hard step), ``skip_codes`` the closed codes
    of a skipped step, and ``observed`` the standing codes the step could see
    and did, so a later plan resets a standing clock only on a completed
    observation (research Pitfall 4)."""

    step: str
    outcome: str
    failure_codes: tuple[str, ...]
    failed_order_ids: tuple[str, ...]
    standing: tuple[StandingKey, ...]
    skip_codes: tuple[str, ...]
    observed: frozenset[str]
    report_directory: str | None


class _Unrecognised(Exception):
    pass


def _rebuild_failure(parsed: dict) -> SafeFailure:
    fingerprint = parsed.get("message_fingerprint", parsed.get("path_fingerprint"))
    return SafeFailure(
        ReasonCode(parsed["reason"]),
        order_id=parsed.get("order_id"),
        message_fingerprint=parsed.get("message_fingerprint"),
        path_fingerprint=parsed.get("path_fingerprint"),
        staging_table=parsed.get("staging_table"),
        target_table=parsed.get("target_table"),
        owner_order_id=parsed.get("owner_order_id"),
        diagnostics_file=parsed.get("diagnostics_file"),
        fingerprint_hex_chars=len(fingerprint) if isinstance(fingerprint, str) else 16,
    )


def _not_applicable_to_none(value: object) -> object:
    return None if value == evidence.NOT_APPLICABLE else value


def _rebuild_success(parsed: dict) -> Mapping[str, object]:
    name = parsed["event"]
    if name == "batch_order_recorded":
        return SuccessEvent.batch_order_recorded(
            order_id=parsed["order_id"],
            planned_action=parsed["planned_action"],
            status=parsed["status"],
            reason=parsed.get("reason"),
        )
    if name == "batch_run_finished":
        return SuccessEvent.batch_run_finished(
            report_directory=parsed["report_directory"],
            result=parsed["result"],
            order_count=parsed["order_count"],
            published_count=parsed["published_count"],
            recognised_count=parsed["recognised_count"],
            skipped_published_count=parsed["skipped_published_count"],
            failed_count=parsed["failed_count"],
            skipped_disk_space_count=parsed["skipped_disk_space_count"],
            waiting_for_zip_count=parsed["waiting_for_zip_count"],
            held_for_review_count=parsed["held_for_review_count"],
            not_processed_count=parsed["not_processed_count"],
        )
    if name == "completion_order_checked":
        notes = parsed["notes"]
        if not isinstance(notes, list):
            raise _Unrecognised
        return SuccessEvent.completion_order_checked(
            order_id=parsed["order_id"],
            scan_status=parsed["scan_status"],
            completion=parsed["completion"],
            reason=parsed["reason"],
            table_count=parsed["table_count"],
            readable_count=parsed["readable_count"],
            action=_not_applicable_to_none(parsed["action"]),
            notes=tuple(notes),
        )
    if name == "completion_check_finished":
        return SuccessEvent.completion_check_finished(
            report_directory=parsed["report_directory"],
            result=parsed["result"],
            order_count=parsed["order_count"],
            complete_count=parsed["complete_count"],
            incomplete_count=parsed["incomplete_count"],
            informational_count=parsed["informational_count"],
            untrusted_reference_count=parsed["untrusted_reference_count"],
            unclassified_mail_count=parsed["unclassified_mail_count"],
            scan_action=_not_applicable_to_none(parsed["scan_action"]),
        )
    if name == "staging_prune_finished":
        return SuccessEvent.staging_prune_finished(
            mode=parsed["mode"],
            older_than_seconds=parsed["older_than_seconds"],
            table_count=parsed["table_count"],
            candidate_count=parsed["candidate_count"],
            candidate_bytes=parsed["candidate_bytes"],
            dropped_count=parsed["dropped_count"],
            dropped_bytes=parsed["dropped_bytes"],
        )
    if name == "artifact_retention_finished":
        return SuccessEvent.artifact_retention_finished(
            mode=parsed["mode"],
            keep_superseded=parsed["keep_superseded"],
            report_retention_days=parsed["report_retention_days"],
            run_retention_days=parsed["run_retention_days"],
            reviewed_count=parsed["reviewed_count"],
            candidate_count=parsed["candidate_count"],
            candidate_bytes=parsed["candidate_bytes"],
            deleted_count=parsed["deleted_count"],
            deleted_bytes=parsed["deleted_bytes"],
            anomaly_count=parsed["anomaly_count"],
        )
    raise _Unrecognised


def _believed(parsed: dict, *, stream: str) -> Mapping[str, object]:
    """``parsed`` rebuilt through its own constructor, or ``_Unrecognised``
    unless the rebuilt event equals what was parsed exactly."""

    if stream == "stderr":
        rebuilt: Mapping[str, object] = _rebuild_failure(parsed)
    else:
        rebuilt = _rebuild_success(parsed)
    if dict(rebuilt) != parsed:
        raise _Unrecognised
    return rebuilt


def _result(
    step: str,
    outcome: str,
    *,
    codes: Sequence[str] = (),
    order_ids: Sequence[str] = (),
    standing: Sequence[StandingKey] = (),
    skip_codes: Sequence[str] = (),
    observed: frozenset[str] = frozenset(),
    report_directory: str | None = None,
) -> StepResult:
    return StepResult(
        step=step,
        outcome=outcome,
        failure_codes=tuple(sorted(set(codes))),
        failed_order_ids=tuple(sorted(set(order_ids))),
        standing=_sorted_standing(standing),
        skip_codes=tuple(sorted(set(skip_codes))),
        observed=observed,
        report_directory=report_directory,
    )


def _sorted_standing(keys: Sequence[StandingKey]) -> tuple[StandingKey, ...]:
    return tuple(sorted(set(keys), key=lambda key: (key.code, key.order_id or "")))


def _hard_failure(step: str) -> StepResult:
    return _result(step, "failed", codes=(_STEP_UNRECOGNISED,))


def _count_by(records: Sequence[Mapping[str, object]], field: str) -> dict[object, int]:
    counts: dict[object, int] = {}
    for record in records:
        counts[record[field]] = counts.get(record[field], 0) + 1
    return counts


def _output_is_inconsistent(
    step: str,
    returncode: int,
    closings: Sequence[Mapping[str, object]],
    orders: Sequence[Mapping[str, object]],
    expected: Mapping[str, object],
) -> bool:
    """Whether what the step printed contradicts itself or its return code.

    The child's own invariants (the evidence constructors already enforce the
    per-status counts adding up) are re-checked against what was actually
    retained, so a closing line cannot vouch for records that were not printed.
    ``expected`` is what the cycle requested of the step (the mode and policy of
    a prune); a closing line that echoes anything else is inconsistent.
    """

    if len(closings) > 1 or returncode not in (0, 1):
        return True
    if not closings:
        return returncode == 0
    closing = closings[0]
    if any(closing[field] != value for field, value in expected.items()):
        return True
    if step in _ORDER_EVENT and len(orders) != closing["order_count"]:
        return True
    if step == "batch":
        expected = _BATCH_RESULT_FOR_RETURNCODE[returncode]
        if closing["result"] != expected:
            return True
        counted = _count_by(orders, "status")
        if any(
            closing[field] != counted.get(status, 0)
            for status, field in _BATCH_COUNT_FIELD.items()
        ):
            return True
    if step == "completion":
        if closing["result"] != _COMPLETION_RESULT_FOR_RETURNCODE[returncode]:
            return True
        counted = _count_by(orders, "completion")
        if (
            closing["complete_count"] != counted.get("complete", 0)
            or closing["incomplete_count"] != counted.get("incomplete", 0)
        ):
            return True
    if step == "staging_prune" and returncode != 0:
        return True
    return False


@dataclass
class _Findings:
    """What the believed records of a trusted closing event add up to."""

    codes: set[str]
    order_ids: set[str]
    standing: set[StandingKey]
    hard: bool = False


def _batch_findings(
    orders: Sequence[Mapping[str, object]], findings: _Findings
) -> None:
    for record in orders:
        status, reason, order_id = record["status"], record.get("reason"), record["order_id"]
        if status in _HEALTHY_BATCH_STATUSES:
            # A3: a published order whose cleanup failed carries a ReasonCode.
            if reason in evidence._REASON_CODE_VALUES:
                findings.hard = True
                findings.codes.add(reason)
                findings.order_ids.add(order_id)
        elif status == "waiting_for_zip":
            if reason == _AWAITING_OPERATOR_ZIP:
                findings.standing.add(StandingKey(_AWAITING_OPERATOR_ZIP, order_id))
            else:
                findings.hard = True
                findings.codes.add(_STEP_UNRECOGNISED)
                findings.order_ids.add(order_id)
        elif status == "held_for_review":
            findings.hard = True
            findings.codes.add("held_for_review")
            findings.order_ids.add(order_id)
        else:  # failed, skipped_disk_space
            findings.hard = True
            findings.order_ids.add(order_id)
            if reason in evidence._REASON_CODE_VALUES:
                findings.codes.add(reason)


def _completion_findings(
    closing: Mapping[str, object],
    orders: Sequence[Mapping[str, object]],
    findings: _Findings,
) -> None:
    if closing["order_count"] == 0:
        # A5: a scan that saw no order is blind, not a standing condition.
        findings.hard = True
        findings.codes.add("completion_no_orders")
        return
    for record in orders:
        if record["completion"] != "incomplete":
            continue
        if (
            record["reason"] == "waiting_for_zip"
            and record["action"] == "supply_zip"
            and record["scan_status"] == "expired"
        ):
            findings.standing.add(StandingKey(_AWAITING_OPERATOR_ZIP, record["order_id"]))
        else:
            findings.hard = True
            findings.codes.add("completion_incomplete")
            findings.order_ids.add(record["order_id"])
    if closing["unclassified_mail_count"] > 0:
        findings.standing.add(StandingKey(_UNCLASSIFIED_MAIL, None))


def classify_step(
    step: str,
    run: StepRun,
    *,
    terminated: bool = False,
    expected_closing: Mapping[str, object] | None = None,
) -> StepResult:
    """Classify one finished step from its re-validated events and return code.

    Precedence (D-195, research F2): the ``terminated`` flag (``killed``); a
    return code that is negative or 143 without the flag (``failed``,
    ``step_killed``); overflow or any retained line that does not rebuild
    through its own constructor into exactly the parsed object, or that belongs
    to another step (``failed``, ``step_output_unrecognised``); the lock-skip
    rule (``skipped``); then the per-step rows. Every stderr failure line is
    hard on every step whatever the return code, and a closing event that
    disagrees with the return code, the records printed or the per-status
    counts, or with the mode or policy the cycle requested
    (``expected_closing``), makes the output untrustworthy:
    ``step_output_unrecognised`` joins whatever else is known and no record is
    read. ``expected_closing`` must name exactly the fields of
    ``_EXPECTED_CLOSING_FIELDS`` for the step (none for batch and completion).

    ``standing`` and ``observed`` are filled only from a trusted closing event,
    also when the step is hard, so a hard failure elsewhere in the same step
    never hides a still-standing order. ``observed`` names the standing codes
    the step can see (research Pitfall 4: a clock may be reset only by a
    completed observation).
    """

    if step not in _CLOSING_EVENT:
        raise ValueError("unknown step")
    expected = dict(expected_closing or {})
    if set(expected) != _EXPECTED_CLOSING_FIELDS.get(step, frozenset()):
        raise ValueError("expected_closing does not match the step")
    if terminated:
        return _result(step, "killed", codes=("step_killed",))
    if run.returncode < 0 or run.returncode == _SIGTERM_EXIT_CODE:
        return _result(step, "failed", codes=("step_killed",))
    if run.overflow:
        return _hard_failure(step)

    allowed_stdout = {_CLOSING_EVENT[step]}
    if step in _ORDER_EVENT:
        allowed_stdout.add(_ORDER_EVENT[step])
    try:
        stdout_events = [_believed(parsed, stream="stdout") for parsed in run.stdout_events]
        failures = [_believed(parsed, stream="stderr") for parsed in run.stderr_events]
        if any(event["event"] not in allowed_stdout for event in stdout_events):
            raise _Unrecognised
    except Exception:
        return _hard_failure(step)

    returncode = run.returncode
    # A1: only batch_lock_held, nothing else, at exit 1 -- a mid-cycle overlap.
    if (
        returncode == 1
        and not stdout_events
        and failures
        and all(failure["reason"] == _BATCH_LOCK_HELD for failure in failures)
    ):
        return _result(step, "skipped", skip_codes=(_BATCH_LOCK_HELD,))

    closings = [e for e in stdout_events if e["event"] == _CLOSING_EVENT[step]]
    orders = [e for e in stdout_events if e["event"] == _ORDER_EVENT.get(step)]
    inconsistent = _output_is_inconsistent(
        step, returncode, closings, orders, expected
    )
    closing = closings[0] if len(closings) == 1 else None
    report_directory = (
        closing["report_directory"]
        if closing is not None and "report_directory" in closing
        else None
    )

    findings = _Findings(
        codes={failure["reason"] for failure in failures},
        order_ids={failure["order_id"] for failure in failures if "order_id" in failure},
        standing=set(),
    )
    observed: frozenset[str] = frozenset()
    trusted = closing is not None and not inconsistent
    if trusted:
        if step == "batch":
            observed = frozenset({_AWAITING_OPERATOR_ZIP})
            _batch_findings(orders, findings)
        elif step == "completion":
            observed = frozenset({_AWAITING_OPERATOR_ZIP, _UNCLASSIFIED_MAIL})
            _completion_findings(closing, orders, findings)
        elif step == "retention" and closing["anomaly_count"] > 0:
            findings.hard = True

    # Exit 1 is explained, not hard in itself, only for a trusted completion
    # check: its records account for every reason it can exit 1 (an incomplete
    # order, standing or hard; unclassified mail; no orders). Any other
    # non-zero exit needs a failure line or a hard record to explain it.
    unexplained_exit = returncode != 0 and not (step == "completion" and trusted)
    hard = (
        bool(failures)
        or inconsistent
        or closing is None
        or unexplained_exit
        or findings.hard
    )
    if not hard:
        return _result(
            step,
            "standing" if findings.standing else "ok",
            standing=tuple(findings.standing),
            observed=observed,
            report_directory=report_directory,
        )
    if inconsistent or not findings.codes:
        findings.codes.add(_STEP_UNRECOGNISED)
    return _result(
        step,
        "failed",
        codes=findings.codes,
        order_ids=findings.order_ids,
        standing=tuple(findings.standing),
        observed=observed,
        report_directory=report_directory,
    )


# ------------------------------------------------------------- the verdict


@dataclass(frozen=True)
class CycleVerdict:
    outcome: str
    exit_code: int
    advance_last_success: bool
    failure_codes: tuple[str, ...]
    failed_order_ids: tuple[str, ...]
    standing: tuple[StandingKey, ...] = ()


_STEP_OUTCOMES_THAT_FAIL = frozenset({"failed", "killed"})
_STEP_OUTCOMES_THAT_PASS = frozenset({"ok", "standing", "skipped"})


def aggregate(
    results: Sequence[StepResult],
    *,
    standing_invalid: bool = False,
    escalated: Sequence[StandingKey] = (),
    state_write_failed: bool = False,
    terminated: bool = False,
    internal_failure: bool = False,
) -> CycleVerdict:
    """The cycle's verdict from the step results (the table in the module
    docstring). ``terminated`` gives ``killed``/143; any failed step, escalated
    standing key, invalid standing state, state-write failure or internal
    failure gives ``failed``/1; otherwise a skipped step gives
    ``completed_with_skips``/0 without advancing ``last_success``, a standing
    condition ``completed_with_standing_actions``/0 advancing it, and all ok
    ``completed``/0 advancing it. Code and order ID tuples are sorted and
    de-duplicated, and ``standing`` is the union across steps de-duplicated by
    (code, order ID): the same waiting order seen by two steps is one entry.
    """

    if not results:
        raise ValueError("a verdict needs at least one step result")
    codes: set[str] = set()
    order_ids: set[str] = set()
    standing: set[StandingKey] = set()
    failed = False
    skipped = False
    for result in results:
        standing.update(result.standing)
        if result.outcome in _STEP_OUTCOMES_THAT_FAIL:
            failed = True
            codes.update(result.failure_codes)
            order_ids.update(result.failed_order_ids)
        elif result.outcome == "skipped":
            skipped = True
        elif result.outcome not in _STEP_OUTCOMES_THAT_PASS:
            # not_run or an unknown word has no business in a finished cycle.
            failed = True
            codes.add(_INTERNAL_FAILURE)
    for key in escalated:
        failed = True
        codes.add("standing_action_escalated")
        if key.order_id is not None:
            order_ids.add(key.order_id)
    for flag, code in (
        (standing_invalid, "standing_state_invalid"),
        (state_write_failed, "state_write_failed"),
        (internal_failure, _INTERNAL_FAILURE),
    ):
        if flag:
            failed = True
            codes.add(code)
    ordered_standing = _sorted_standing(tuple(standing))
    if terminated:
        codes.add("step_killed")
        return CycleVerdict(
            "killed", 143, False, tuple(sorted(codes)), tuple(sorted(order_ids)),
            ordered_standing,
        )
    if failed:
        if not codes:
            codes.add(_INTERNAL_FAILURE)
        return CycleVerdict(
            "failed", 1, False, tuple(sorted(codes)), tuple(sorted(order_ids)),
            ordered_standing,
        )
    if skipped:
        return CycleVerdict("completed_with_skips", 0, False, (), (), ordered_standing)
    if standing:
        return CycleVerdict(
            "completed_with_standing_actions", 0, True, (), (), ordered_standing
        )
    return CycleVerdict("completed", 0, True, (), ())


# ------------------------------------------------------- the standing clock


@dataclass(frozen=True)
class StandingAdvance:
    """The standing clocks after one run. ``state`` is what to persist (carried
    and new keys), ``first_seen`` maps every condition seen THIS run to its
    clock, and ``escalated`` lists, sorted, the conditions seen this run that
    are older than the escalation window. Keys are plain ``(code, order ID or
    None)`` tuples, the form ``scheduled_state`` reads and writes."""

    state: dict[tuple[str, str | None], datetime]
    first_seen: dict[tuple[str, str | None], datetime]
    escalated: tuple[StandingKey, ...]


def advance_standing(
    previous: Mapping[tuple[str, str | None], datetime],
    results: Sequence[StepResult],
    *,
    now: datetime,
    escalation_days: int,
) -> StandingAdvance:
    """Advance the standing clocks by one run (D-197 to D-199, research Pitfall 4).

    * A condition a step listed keeps its first-seen time, or starts at ``now``.
    * A condition no step listed is dropped when a step that observes its code
      finished with its closing event (it was resolved: a later reappearance
      starts again at day 0), and carried unchanged when no such step did (the
      step failed, was skipped, killed or not run, so nothing was learned).
    * A condition seen this run escalates when ``now - first_seen`` is strictly
      greater than ``escalation_days`` days, compared as a full-precision
      timedelta with no rounding. A first-seen time in the future is an age of
      zero and never escalates, and a carried condition nobody saw this run
      cannot escalate.
    """

    present: set[tuple[str, str | None]] = set()
    observers: set[str] = set()
    for result in results:
        present.update((key.code, key.order_id) for key in result.standing)
        observers.update(result.observed)
    state: dict[tuple[str, str | None], datetime] = {}
    for key, first_seen in previous.items():
        if key in present or key[0] not in observers:
            state[key] = first_seen
    for key in present:
        state.setdefault(key, now)
    window = timedelta(days=escalation_days)
    escalated = [
        StandingKey(code, order_id)
        for (code, order_id) in present
        if now - state[(code, order_id)] > window
    ]
    escalated.sort(key=lambda key: (key.code, key.order_id or ""))
    return StandingAdvance(
        state=state,
        first_seen={key: state[key] for key in present},
        escalated=tuple(escalated),
    )


# ---------------------------------------------------------- termination


class CycleControl:
    """What a SIGTERM handler may touch: the stop flag and the running step.

    ``terminated`` is set by :meth:`request_stop`; ``active`` is the step
    process the cycle is waiting for (or ``None``); ``signalled`` records that
    a stop reached the CURRENT step while it was active, which is what makes
    that step ``killed`` (a stop that lands between steps leaves every finished
    step as classified and only prevents later ones from starting).
    """

    def __init__(self) -> None:
        self.terminated = False
        self.active: StepProcess | None = None
        self.signalled = False

    def request_stop(self) -> None:
        """Flag the cycle to stop and forward the signal to the running step.

        Safe to call from a signal handler: it never raises.
        """

        self.terminated = True
        active = self.active
        if active is None:
            return
        self.signalled = True
        try:
            active.terminate()
        except Exception:
            pass


@contextlib.contextmanager
def terminate_on_sigterm(control: CycleControl):
    """Install a SIGTERM handler that calls ``control.request_stop()`` and
    restore the previous one on the way out (mirrors ``batch._sigterm_as_exit``,
    but sets a flag and forwards instead of raising, so the cycle can still
    write its state). Off the main thread no handler can be installed, and
    none is."""

    def handler(signum, frame) -> None:
        control.request_stop()

    try:
        previous = signal.signal(signal.SIGTERM, handler)
    except ValueError:
        installed = False
    else:
        installed = True
    try:
        yield control
    finally:
        if installed:
            signal.signal(signal.SIGTERM, signal.SIG_DFL if previous is None else previous)


# --------------------------------------------------------------- the cycle


def _run_step(
    step: Step,
    cfg: ScheduledConfig,
    config_path: Path,
    environ: Mapping[str, str],
    runner: Runner,
    script_dir: Path,
    stdout: TextIO,
    stderr: TextIO,
    control: CycleControl,
) -> StepResult:
    argv = [
        sys.executable,
        str(script_dir / step.script),
        "--config",
        str(config_path),
        *step.args(cfg),
    ]
    # Beside the argv, outside the try: a broken row is a programming fault.
    expected = dict(step.closing(cfg))
    control.signalled = False
    try:
        process = runner(argv, dict(environ), stdout, stderr)
        control.active = process
        if control.terminated:
            # The stop arrived while the child was being started, before the
            # handler could see it: forward it now.
            control.signalled = True
            try:
                process.terminate()
            except Exception:
                pass
        run = process.wait()
    except Exception:
        # A step that cannot even start is a failed step, never a stopped loop.
        return StepResult(
            step.name, "failed", (_INTERNAL_FAILURE,), (), (), (), frozenset(), None
        )
    finally:
        control.active = None
    # Read after ``active`` is cleared: a stop landing from here on belongs to
    # no step, so a step that finished on its own keeps its classification.
    return classify_step(
        step.name, run, terminated=control.signalled, expected_closing=expected
    )


def _step_entry(
    step: str, result: StepResult | None
) -> dict[str, object]:
    if result is None:
        return {
            "step": step,
            "outcome": "not_run",
            "codes": [],
            "order_ids": [],
            "report_directory": None,
        }
    return {
        "step": step,
        "outcome": result.outcome,
        "codes": sorted(
            set(result.failure_codes)
            | set(result.skip_codes)
            | {key.code for key in result.standing}
        ),
        "order_ids": sorted(
            set(result.failed_order_ids)
            | {key.order_id for key in result.standing if key.order_id is not None}
        ),
        "report_directory": result.report_directory,
    }


def _cycle_report_directory(results: Sequence[StepResult]) -> str | None:
    found = [r.report_directory for r in results if r.report_directory is not None]
    return found[-1] if found else None


def _emit_run_finished(stdout: TextIO, **fields: object) -> None:
    """Render the one ``run_finished`` line, never letting a fault escape.

    If the full event cannot be built (a bug, not a child's doing) the
    minimal failed event is rendered instead, so there is always exactly one.
    """

    try:
        try:
            event = SuccessEvent.run_finished(**fields)  # type: ignore[arg-type]
        except Exception:
            event = SuccessEvent.run_finished(
                outcome="failed",
                exit_code=1,
                steps=tuple((name, "not_run") for name, _ in fields["steps"]),  # type: ignore[union-attr]
                failure_codes=(_INTERNAL_FAILURE,),
                standing_codes=(),
                failed_order_ids=(),
                standing_order_ids=(),
                standing_action_count=0,
                report_directory=None,
            )
        evidence.render_success(event, stream=stdout)
        stdout.flush()
    except Exception:
        pass


@dataclass(frozen=True)
class Preflight:
    scheduled: ScheduledConfig
    run_root: Path


class PreflightFailed(RuntimeError):
    """A closed preflight fault: ``code`` is ``config_invalid`` or
    ``secrets_missing`` and nothing else, so no value can ride along."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def preflight(config_path: Path, environ: Mapping[str, str]) -> Preflight:
    """Load every config section, then check the secrets are present (D-202).

    The sections are the ones the steps themselves load: the shared config,
    ``[inventory]``, the discovery and database sections, ``[batch]``, the
    optional ``[operator_zips]`` (a missing table is tolerated exactly as the
    batch tolerates it: no drop folder), the optional ``[database_disk]``
    (D-259) and ``[scheduled]``. Any fault is
    ``config_invalid``. Each secret must be a non-blank string in ``environ``
    or this raises ``secrets_missing``; a value is never read into a message,
    event or file.
    """

    # read_mailbox is a top-level script module; importing it here, at call
    # time, keeps this module's own import light (run_baseline does the same).
    import read_mailbox

    config_path = Path(config_path)
    try:
        load_config(config_path)
        inventory_config = load_inventory_config(config_path)
        discovery_config = read_mailbox.load_discovery_config(config_path)
        database_config = read_mailbox.load_database_config(config_path)
        load_batch_config(config_path)
        # D-259: a bad [database_disk] section is config_invalid here, before
        # any lock, secret read or step.
        load_database_disk_config(config_path)
        try:
            load_operator_zip_config(
                config_path,
                artifacts_dir=discovery_config.artifacts_dir,
                run_root=database_config.run_root,
                report_root=inventory_config.report_root,
            )
        except AcquisitionFailure as failure:
            if failure.failure.reason is not ReasonCode.ZIP_DROP_DIR_NOT_CONFIGURED:
                raise
        scheduled_config = load_scheduled_config(config_path)
    except AcquisitionFailure:
        raise PreflightFailed("config_invalid") from None
    for name in REQUIRED_SECRET_ENV_VARS:
        value = environ.get(name)
        if not isinstance(value, str) or not value.strip():
            raise PreflightFailed("secrets_missing")
    return Preflight(scheduled=scheduled_config, run_root=database_config.run_root)


_STOOD_DOWN = CycleVerdict("skipped_lock_held", 0, False, (), ())


@dataclass
class _CycleRecord:
    """What one cycle learned, shared between the steps and the conclusion.

    ``first_seen`` is ``None`` when the standing clocks are unknown (invalid
    file, or no standing work was done), so a standing action is then reported
    with ``first_seen`` null; ``escalated`` holds the keys that aged out.
    ``flags()`` is every input to :func:`aggregate` that is not a step result,
    so a verdict recomputed after a state-write failure keeps them all."""

    results: dict[str, StepResult] = field(default_factory=dict)
    first_seen: dict[tuple[str, str | None], datetime] | None = None
    escalated: tuple[StandingKey, ...] = ()
    standing_invalid: bool = False
    state_write_failed: bool = False
    internal_failure: bool = False
    terminated: bool = False

    def flags(self) -> dict[str, object]:
        return {
            "standing_invalid": self.standing_invalid,
            "escalated": self.escalated,
            "state_write_failed": self.state_write_failed,
            "internal_failure": self.internal_failure,
            "terminated": self.terminated,
        }


def _advance_standing_files(
    config_root: Path,
    previous: Mapping[tuple[str, str | None], datetime],
    ordered: Sequence[StepResult],
    *,
    now: datetime,
    escalation_days: int,
    record: _CycleRecord,
) -> None:
    """Advance the clocks and persist them (before ``last-run.json``)."""

    try:
        advance = advance_standing(
            previous, ordered, now=now, escalation_days=escalation_days
        )
        record.first_seen = advance.first_seen
        record.escalated = advance.escalated
        scheduled_state.write_standing(config_root, advance.state)
    except scheduled_state.StateWriteFailed:
        record.state_write_failed = True
    except Exception:
        record.first_seen = None
        record.escalated = ()
        record.internal_failure = True


def _execute(
    config_path: Path,
    config_root: Path,
    environ: Mapping[str, str],
    runner: Runner,
    steps: Sequence[Step],
    script_dir: Path,
    stdout: TextIO,
    stderr: TextIO,
    started_at: datetime,
    record: _CycleRecord,
    control: CycleControl,
) -> CycleVerdict:
    """Preflight, the ``.batch.lock`` probe (D-200), the standing clocks, then
    the steps. A stop request ends the loop: no later step is started."""

    try:
        checked = preflight(config_path, environ)
    except PreflightFailed as failed:
        return CycleVerdict("preflight_failed", 1, False, (failed.code,), ())
    try:
        probe = runlock.acquire_run_lock(checked.run_root)
    except runlock.RunLockHeld:
        return _STOOD_DOWN
    except runlock.RunLockUnavailable:
        return CycleVerdict("failed", 1, False, (runlock.RunLockUnavailable.code,), ())
    # Released at once: the batch takes the same lock itself and must find it
    # free. This only asks "is a run in progress?" before spending any effort.
    probe.close()
    previous: dict[tuple[str, str | None], datetime] | None
    try:
        previous = scheduled_state.read_standing(config_root)
    except scheduled_state.StandingStateInvalid:
        # Research A4: the steps still run; the file is never written this run.
        previous = None
        record.standing_invalid = True
    for step in steps:
        if control.terminated:
            break
        record.results[step.name] = _run_step(
            step,
            checked.scheduled,
            config_path,
            environ,
            runner,
            script_dir,
            stdout,
            stderr,
            control,
        )
    ordered = [record.results[step.name] for step in steps if step.name in record.results]
    if previous is not None:
        _advance_standing_files(
            config_root,
            previous,
            ordered,
            now=started_at,
            escalation_days=checked.scheduled.standing_escalation_days,
            record=record,
        )
    record.terminated = control.terminated
    if not ordered:
        # Stopped before the first step: nothing ran, so there is no step
        # result to aggregate. (Only a stop gets here; STEPS is never empty.)
        return CycleVerdict("killed", 143, False, ("step_killed",), ())
    return aggregate(ordered, **record.flags())


def run_cycle(
    config_path: Path,
    *,
    environ: Mapping[str, str],
    clock: Callable[[], datetime],
    runner: Runner = popen_runner,
    steps: Sequence[Step] = STEPS,
    script_dir: Path = SCRIPT_DIR,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
    control: CycleControl | None = None,
) -> int:
    """Run one scheduled cycle and return the process exit code.

    ``control`` lets the caller (``run_scheduled.main``, inside
    :func:`terminate_on_sigterm`) stop the cycle: see the module docstring
    for what a stop leaves behind.
    """

    control = CycleControl() if control is None else control
    out = sys.stdout if stdout is None else stdout
    err = sys.stderr if stderr is None else stderr
    started_at = clock()
    config_path = Path(config_path)
    config_root = config_path.parent.resolve()
    step_names = tuple(step.name for step in steps)
    # D-240: systemd's INVOCATION_ID binds last-run.json to the invocation the
    # failure notifier is told about (MONITOR_INVOCATION_ID). Anything that is
    # not 32 lowercase hex is recorded as null, never as free text.
    raw_invocation_id = environ.get("INVOCATION_ID")
    invocation_id = (
        raw_invocation_id
        if isinstance(raw_invocation_id, str)
        and scheduled_state.INVOCATION_ID_PATTERN.fullmatch(raw_invocation_id)
        else None
    )

    record = _CycleRecord()
    lock: runlock.RunLock | None = None
    write_state = True
    try:
        verdict: CycleVerdict | None = None
        if not config_root.is_dir():
            # Taking the lock would create the directory; a mistyped path must
            # not do that. Nothing can be written there either, so the state
            # write below fails and says so.
            verdict = CycleVerdict("preflight_failed", 1, False, ("config_invalid",), ())
        else:
            try:
                lock = runlock.acquire_run_lock(
                    config_root, lock_file_name=SCHEDULED_LOCK_FILE_NAME
                )
            except runlock.RunLockHeld:
                # The holder owns last-run.json: a loser touches no state file
                # (G-11-2a, review WR-01).
                verdict = _STOOD_DOWN
                write_state = False
            except runlock.RunLockUnavailable:
                verdict = CycleVerdict(
                    "failed", 1, False, ("scheduled_lock_unavailable",), ()
                )
        if verdict is None:
            try:
                verdict = _execute(
                    config_path,
                    config_root,
                    environ,
                    runner,
                    steps,
                    script_dir,
                    out,
                    err,
                    started_at,
                    record,
                    control,
                )
            except Exception:
                verdict = CycleVerdict("failed", 1, False, (_INTERNAL_FAILURE,), ())
            else:
                # D-230 (debug scenario B): a .batch.lock found held at start-up
                # follows the .scheduled.lock rule, so a hand run holding it can
                # never mask or roll back the holder-of-record's last-run.json.
                if verdict is _STOOD_DOWN:
                    write_state = False
        return _conclude(
            config_root,
            out,
            started_at=started_at,
            clock=clock,
            verdict=verdict,
            step_names=step_names,
            record=record,
            write_state=write_state,
            invocation_id=invocation_id,
        )
    finally:
        if lock is not None:
            lock.close()


def _standing_action(
    key: StandingKey, record: _CycleRecord
) -> dict[str, object]:
    first_seen = None
    if record.first_seen is not None:
        first_seen = record.first_seen.get((key.code, key.order_id))
    return {
        "code": key.code,
        "order_id": key.order_id,
        "first_seen": first_seen,
        "escalated": key in record.escalated,
    }


def _conclude(
    config_root: Path,
    stdout: TextIO,
    *,
    started_at: datetime,
    clock: Callable[[], datetime],
    verdict: CycleVerdict,
    step_names: Sequence[str],
    record: _CycleRecord,
    write_state: bool,
    invocation_id: str | None = None,
) -> int:
    """Write ``last-run.json`` and emit the one ``run_finished`` line.

    ``last-run.json`` is written only by a cycle that ran: with ``write_state``
    False (a stand-down on ``.scheduled.lock``, or on a ``.batch.lock`` found
    held at start-up, D-230) nothing is read or written and only the
    ``run_finished`` line is emitted.
    """

    results = record.results
    ordered = [results.get(name) for name in step_names]
    ran = [r for r in ordered if r is not None]
    report_directory = _cycle_report_directory(ran)
    finished_at = clock()

    def write(current: CycleVerdict, previous_success: datetime | None) -> None:
        payload = scheduled_state.build_last_run(
            outcome=current.outcome,
            exit_code=current.exit_code,
            started_at=started_at,
            finished_at=finished_at,
            last_success=(
                finished_at if current.advance_last_success else previous_success
            ),
            report_directory=report_directory,
            steps=[_step_entry(name, result) for name, result in zip(step_names, ordered)],
            failure_codes=current.failure_codes,
            failed_order_ids=current.failed_order_ids,
            standing_actions=[_standing_action(key, record) for key in current.standing],
            invocation_id=invocation_id,
        )
        scheduled_state.write_last_run(config_root, payload)

    if write_state:
        try:
            # D-204: only a healthy run advances last_success; every other run
            # carries the previous file's value forward, and an unreadable
            # file reads as null.
            write(verdict, scheduled_state.read_last_success(config_root))
        except scheduled_state.StateWriteFailed:
            verdict = _with_state_write_failed(verdict, ran, record)
        except Exception:
            verdict = CycleVerdict("failed", 1, False, (_INTERNAL_FAILURE,), ())

    _emit_run_finished(
        stdout,
        outcome=verdict.outcome,
        exit_code=verdict.exit_code,
        steps=tuple(
            (name, "not_run" if result is None else result.outcome)
            for name, result in zip(step_names, ordered)
        ),
        failure_codes=verdict.failure_codes,
        standing_codes=tuple(key.code for key in verdict.standing),
        failed_order_ids=verdict.failed_order_ids,
        standing_order_ids=tuple(
            key.order_id for key in verdict.standing if key.order_id is not None
        ),
        standing_action_count=len(verdict.standing),
        report_directory=report_directory,
    )
    return verdict.exit_code


def _with_state_write_failed(
    verdict: CycleVerdict, ran: Sequence[StepResult], record: _CycleRecord
) -> CycleVerdict:
    if ran:
        return aggregate(ran, **{**record.flags(), "state_write_failed": True})
    killed = verdict.outcome == "killed"
    return CycleVerdict(
        "killed" if killed else "failed",
        143 if killed else 1,
        False,
        tuple(sorted({*verdict.failure_codes, "state_write_failed"})),
        verdict.failed_order_ids,
        verdict.standing,
    )
