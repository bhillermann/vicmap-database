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
event. Any line, code or shape the rules do not recognise makes the step a
hard failure with ``step_output_unrecognised``. Nothing a child printed as
free text is ever copied into ``run_finished`` or ``last-run.json``: only
closed codes, regex-validated order IDs, counts, UTC timestamps and the
report directory name cross over (D-208, D-209).

Exit contract as built (the full table is `_SCHEDULED_OUTCOME_EXIT_CODES` in
``vicmap_acquire.evidence``)::

    completed          0   every step ok
    skipped_lock_held  0   a stand-down: .scheduled.lock or .batch.lock is held
    failed             1   a step failed, a lock could not be taken, or
                           last-run.json could not be written
    preflight_failed   1   a config section did not load or a secret is
                           missing; no step ran

The cycle's entry runs in this order (D-200 to D-202): take
``<config root>/.scheduled.lock`` (held: stand down; unusable: fail); preflight
(every config section loads, five secret env vars present, never a value read
into any output); probe ``<run root>/.batch.lock`` and release it at once (held:
stand down; unusable: fail); then the steps. The scheduled lock is held until
``last-run.json`` is written and ``run_finished`` is emitted. A stand-down
carries the previous ``last_success`` forward and runs nothing. Every
stand-down or early failure writes ``last-run.json`` with all four steps
``not_run``. Research Pitfall 10: a stand-down caused by the scheduled lock
writes ``last-run.json`` without holding it, so the running holder's later
write wins, which is correct: the holder's result is the latest run.

``last_success`` (D-204) advances to this run's ``finished_at`` only when the
run is healthy; otherwise the previous file's value is carried forward
unchanged, and a missing or malformed previous file reads as null.

Every invocation that gets past argument parsing writes ``last-run.json``
(schema version 1, atomically) and emits exactly one ``run_finished`` line,
the last line on stdout (D-205, D-194).

This module imports no database driver and neither the staging nor the
publish module.
"""

from __future__ import annotations

import json
import subprocess
import sys
import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import IO, Protocol, TextIO

from vicmap_acquire import evidence, runlock, scheduled_state
from vicmap_acquire.config import (
    AcquisitionFailure,
    ScheduledConfig,
    load_batch_config,
    load_config,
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
    """One row of the table: the closed step name, its script and its extra
    argv (after ``--config <path>``), which may depend on the config."""

    name: str
    script: str
    args: Callable[[ScheduledConfig], tuple[str, ...]]


# D-191: the order is the order of this tuple. D-192: the 14-day staging prune
# is a scheduled-run-only reversal of D-168, passed explicitly here; a
# hand-run prune_staging.py still has no default age.
STEPS: tuple[Step, ...] = (
    Step("retention", "prune_artifacts.py", lambda cfg: ("--yes",)),
    Step("batch", "run_baseline.py", lambda cfg: ()),
    Step("completion", "check_baseline.py", lambda cfg: ()),
    Step(
        "staging_prune",
        "prune_staging.py",
        lambda cfg: ("--older-than", f"{cfg.staging_retention_days}d", "--yes"),
    ),
)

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
_FAILING_BATCH_STATUSES = frozenset({"failed", "skipped_disk_space"})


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
        self._process.terminate()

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
    """One step's verdict. ``observed`` is the set of closed event names the
    step printed and the classifier believed; ``skip_codes`` and ``standing``
    are filled by the refined tables of later plans."""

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


def _hard_failure(step: str) -> StepResult:
    return StepResult(
        step=step,
        outcome="failed",
        failure_codes=(_STEP_UNRECOGNISED,),
        failed_order_ids=(),
        standing=(),
        skip_codes=(),
        observed=frozenset(),
        report_directory=None,
    )


def classify_step(step: str, run: StepRun, *, terminated: bool = False) -> StepResult:
    """Classify one finished step from its re-validated events and return code.

    Healthy (Task 1 rows): ``retention`` ok when rc 0, no failure events and
    the finished event reports no anomaly; ``batch`` ok when rc 0, result
    ``completed``, every record is published, recognised, skipped_published
    or not_processed and none carries a failure reason; ``completion`` ok when
    rc 0 and result ``complete``; ``staging_prune`` ok when rc 0 with its
    finished event. Every other observation is ``failed`` and carries each
    believed stderr failure reason (and order ID) and, for batch records that
    failed or were skipped for disk space, the record's reason and order ID;
    with no such code it carries ``step_output_unrecognised``.
    """

    if step not in _CLOSING_EVENT:
        raise ValueError("unknown step")
    if terminated:
        return StepResult(step, "killed", ("step_killed",), (), (), (), frozenset(), None)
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

    closings = [e for e in stdout_events if e["event"] == _CLOSING_EVENT[step]]
    orders = [e for e in stdout_events if e["event"] == _ORDER_EVENT.get(step)]
    closing = closings[0] if len(closings) == 1 else None
    returncode = run.returncode

    # Facts that make the output untrustworthy: they add the unrecognised
    # code alongside whatever else is known.
    inconsistent = len(closings) > 1 or (returncode == 0 and not closings)
    if closing is not None:
        if step in _ORDER_EVENT and len(orders) != closing["order_count"]:
            inconsistent = True
        if step == "batch" and (returncode == 0) != (closing["result"] == "completed"):
            inconsistent = True
        if step == "completion" and (returncode == 0) != (closing["result"] == "complete"):
            inconsistent = True
        if step == "staging_prune" and returncode != 0:
            inconsistent = True

    failing_records = [
        record
        for record in orders
        if step == "batch" and record["status"] in _FAILING_BATCH_STATUSES
    ]
    codes: list[str] = [failure["reason"] for failure in failures]
    order_ids: list[str] = [
        failure["order_id"] for failure in failures if "order_id" in failure
    ]
    for record in failing_records:
        reason = record.get("reason")
        if reason in evidence._REASON_CODE_VALUES:
            codes.append(reason)
        order_ids.append(record["order_id"])

    report_directory = (
        closing["report_directory"]
        if closing is not None and "report_directory" in closing
        else None
    )
    observed = frozenset(event["event"] for event in stdout_events)

    healthy = (
        returncode == 0
        and not failures
        and not inconsistent
        and closing is not None
        and _step_is_healthy(step, closing, orders)
    )
    if healthy:
        return StepResult(step, "ok", (), (), (), (), observed, report_directory)

    if inconsistent or not codes:
        codes.append(_STEP_UNRECOGNISED)
    return StepResult(
        step=step,
        outcome="failed",
        failure_codes=tuple(sorted(set(codes))),
        failed_order_ids=tuple(sorted(set(order_ids))),
        standing=(),
        skip_codes=(),
        observed=observed,
        report_directory=report_directory,
    )


def _step_is_healthy(
    step: str, closing: Mapping[str, object], orders: Sequence[Mapping[str, object]]
) -> bool:
    if step == "retention":
        return closing["anomaly_count"] == 0
    if step == "batch":
        return closing["result"] == "completed" and all(
            record["status"] in _HEALTHY_BATCH_STATUSES
            and record.get("reason") not in evidence._REASON_CODE_VALUES
            for record in orders
        )
    if step == "completion":
        return closing["result"] == "complete"
    return True


# ------------------------------------------------------------- the verdict


@dataclass(frozen=True)
class CycleVerdict:
    outcome: str
    exit_code: int
    advance_last_success: bool
    failure_codes: tuple[str, ...]
    failed_order_ids: tuple[str, ...]


def aggregate(
    results: Sequence[StepResult], *, state_write_failed: bool = False
) -> CycleVerdict:
    """All steps ok gives ``completed`` and advances ``last_success``;
    anything else gives ``failed``, exit 1, and does not."""

    if not results:
        raise ValueError("a verdict needs at least one step result")
    codes: set[str] = set()
    order_ids: set[str] = set()
    for result in results:
        if result.outcome != "ok":
            codes.update(result.failure_codes)
            order_ids.update(result.failed_order_ids)
    if state_write_failed:
        codes.add("state_write_failed")
    if not codes and all(result.outcome == "ok" for result in results):
        return CycleVerdict("completed", 0, True, (), ())
    if not codes:
        codes.add(_INTERNAL_FAILURE)
    return CycleVerdict(
        outcome="failed",
        exit_code=1,
        advance_last_success=False,
        failure_codes=tuple(sorted(codes)),
        failed_order_ids=tuple(sorted(order_ids)),
    )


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
) -> StepResult:
    argv = [
        sys.executable,
        str(script_dir / step.script),
        "--config",
        str(config_path),
        *step.args(cfg),
    ]
    try:
        process = runner(argv, dict(environ), stdout, stderr)
        run = process.wait()
    except Exception:
        # A step that cannot even start is a failed step, never a stopped loop.
        return StepResult(
            step.name, "failed", (_INTERNAL_FAILURE,), (), (), (), frozenset(), None
        )
    return classify_step(step.name, run)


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
    batch tolerates it: no drop folder) and ``[scheduled]``. Any fault is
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


def _execute(
    config_path: Path,
    environ: Mapping[str, str],
    runner: Runner,
    steps: Sequence[Step],
    script_dir: Path,
    stdout: TextIO,
    stderr: TextIO,
    results: dict[str, StepResult],
) -> CycleVerdict:
    """Preflight, the ``.batch.lock`` probe (D-200), then the steps."""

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
    for step in steps:
        results[step.name] = _run_step(
            step, checked.scheduled, config_path, environ, runner, script_dir, stdout, stderr
        )
    return aggregate([results[step.name] for step in steps])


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
) -> int:
    """Run one scheduled cycle and return the process exit code."""

    out = sys.stdout if stdout is None else stdout
    err = sys.stderr if stderr is None else stderr
    started_at = clock()
    config_path = Path(config_path)
    config_root = config_path.parent.resolve()
    step_names = tuple(step.name for step in steps)

    results: dict[str, StepResult] = {}
    lock: runlock.RunLock | None = None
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
                verdict = _STOOD_DOWN
            except runlock.RunLockUnavailable:
                verdict = CycleVerdict(
                    "failed", 1, False, ("scheduled_lock_unavailable",), ()
                )
        if verdict is None:
            try:
                verdict = _execute(
                    config_path, environ, runner, steps, script_dir, out, err, results
                )
            except Exception:
                verdict = CycleVerdict("failed", 1, False, (_INTERNAL_FAILURE,), ())
        return _conclude(
            config_root,
            out,
            started_at=started_at,
            clock=clock,
            verdict=verdict,
            step_names=step_names,
            results=results,
        )
    finally:
        if lock is not None:
            lock.close()


def _conclude(
    config_root: Path,
    stdout: TextIO,
    *,
    started_at: datetime,
    clock: Callable[[], datetime],
    verdict: CycleVerdict,
    step_names: Sequence[str],
    results: Mapping[str, StepResult],
) -> int:
    """Write ``last-run.json`` and emit the one ``run_finished`` line."""

    ordered = [results.get(name) for name in step_names]
    ran = [r for r in ordered if r is not None]
    report_directory = _cycle_report_directory(ran)
    finished_at = clock()
    # D-204: only a healthy run advances last_success; every other run carries
    # the previous file's value forward, and an unreadable file reads as null.
    previous_success = scheduled_state.read_last_success(config_root)

    def write(current: CycleVerdict) -> None:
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
            standing_actions=(),
        )
        scheduled_state.write_last_run(config_root, payload)

    try:
        write(verdict)
    except scheduled_state.StateWriteFailed:
        verdict = _with_state_write_failed(verdict, ran)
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
        standing_codes=(),
        failed_order_ids=verdict.failed_order_ids,
        standing_order_ids=(),
        standing_action_count=0,
        report_directory=report_directory,
    )
    return verdict.exit_code


def _with_state_write_failed(
    verdict: CycleVerdict, ran: Sequence[StepResult]
) -> CycleVerdict:
    if ran:
        return aggregate(ran, state_write_failed=True)
    return CycleVerdict(
        "failed",
        1,
        False,
        tuple(sorted({*verdict.failure_codes, "state_write_failed"})),
        verdict.failed_order_ids,
    )
