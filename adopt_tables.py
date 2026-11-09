"""Sixth CLI: adopt published tables that no order owns, one confirmed table at a time.

``adopt_tables.py --config vicmap.toml`` runs as the loader role named in
``[database] user`` (``vicmap_loader``), never as a superuser. It lists every
table in ``[database] publish_schema`` that has no ``vicmap_audit.order_layers``
row and, for each one, shows what the operator can check against QGIS: the
table name, its exact row count, each geometry column's type and SRID, the
live OID, the first 12 hex characters of its column-schema digest, and a
suggested owning order with the strength of its evidence (D-118, D-119 as
D-130). The suggestion is advisory only.

Interactive mode refuses unless both stdin and stdout are terminals. That
check comes first, before any config, environment or database read, so a
script, pipe or scheduler can never adopt anything (``adopt_not_interactive``).
Each table needs its own explicit typed ``accept``; a typed six-character order
ID needs a second ``accept`` naming it. An empty line, end of input, any other
word, or three unrecognised answers never adopt (D-122). There is no bulk,
wildcard or default-yes option.

``--list`` works with or without a terminal, prints the same facts, and
writes nothing: it only calls the read-only ``audit.list_unowned_tables``.

Adopting a table writes one ownership row and one adoption record in one
transaction, after re-checking the shown facts under a lock (D-120, D-121). It
never writes a publication marker, so no run provenance is asserted that
cannot be proven (v0.1 D-88). New orders never need adopting: publishing a
new table records its owner in the same transaction (D-123).

The one secret, the loader password, comes only from ``VICMAP_DB_PASSWORD``.
Stdout carries the listing, the prompts and ``table_adopted`` success events;
stderr carries only closed-vocabulary failure events.
"""

from __future__ import annotations

import argparse
import os
import re
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import TextIO

try:  # POSIX terminals only; elsewhere there is no queue to discard
    import termios
except ImportError:  # pragma: no cover - not reachable on the supported platform
    termios = None  # type: ignore[assignment]

import read_mailbox
from vicmap_acquire import adoption, audit, config, evidence, staging
from vicmap_acquire.evidence import (
    ReasonCode,
    SafeFailure,
    SuccessEvent,
    render_failure,
    render_success,
)
from vicmap_acquire.inventory import OrderStatus


ACCEPT = "accept"
REJECT = "reject"
_COMMAND_WORDS = frozenset({ACCEPT, REJECT})
MAX_UNRECOGNISED = 3
DIGEST_PREFIX_CHARS = 12
# D-105: the measured DataShare order-ID shape. Stricter than the event
# validator, which it must also pass.
_ORDER_ID_ANSWER = re.compile(r"[A-Z0-9]{6}")
# Catalog column names reach the terminal only when they are plain identifiers,
# so no control or escape sequence can be echoed.
_PRINTABLE_COLUMN = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,62}")
_INVENTORY_STATUSES = frozenset(status.value for status in OrderStatus)
_REASON_BY_CODE = {reason.value: reason for reason in ReasonCode}


def _reason_for(code: str) -> ReasonCode:
    return _REASON_BY_CODE.get(code, ReasonCode.INTERNAL_FAILURE)


def _is_tty(stream: object) -> bool:
    try:
        return bool(stream.isatty())
    except Exception:
        return False


def _render_failure_safely(event: SafeFailure, stream: TextIO) -> None:
    # A rendering fault (broken pipe, closed stderr) must never escape main.
    try:
        render_failure(event, stream=stream)
    except (KeyboardInterrupt, SystemExit):
        raise
    except Exception:
        pass


def _geometry_text(facts: adoption.TableFacts) -> str:
    if not facts.geometry:
        return "non-spatial"
    parts = []
    for column in facts.geometry:
        name = (
            column.column
            if _PRINTABLE_COLUMN.fullmatch(column.column) is not None
            else "(unprintable column name)"
        )
        srid = "unconstrained" if column.srid == 0 else column.srid
        parts.append(f"{name} {column.geometry_type} SRID {srid}")
    return "; ".join(parts)


def _inventory_text(order_id: str | None, inventory: Mapping[str, str] | None) -> str:
    if order_id is None:
        return "n/a (no suggested order)"
    if inventory is None:
        return "no readable inventory report"
    status = inventory.get(order_id)
    if status is None:
        return "not in the latest inventory report"
    if status not in _INVENTORY_STATUSES:
        return "unrecognised"
    return status


def _table_block(
    index: int,
    total: int,
    facts: adoption.TableFacts,
    suggestion: adoption.OwnerSuggestion,
    inventory: Mapping[str, str] | None,
) -> str:
    suggested = suggestion.order_id if suggestion.order_id is not None else "none"
    competing = ", ".join(suggestion.competing_order_ids) or "none"
    return (
        f"[{index}/{total}] {facts.target_table}\n"
        f"    rows: {facts.row_count}\n"
        f"    geometry: {_geometry_text(facts)}\n"
        f"    table OID: {facts.table_oid}\n"
        f"    schema digest: {facts.schema_digest[:DIGEST_PREFIX_CHARS]}\n"
        f"    suggested owner: {suggested} ({suggestion.strength.value})\n"
        f"    competing orders: {competing}\n"
        f"    inventory status: {_inventory_text(suggestion.order_id, inventory)}\n"
    )


def _say(stdout: TextIO, text: str) -> None:
    stdout.write(text)
    stdout.flush()


def _flush_pending_input(stdin: TextIO) -> None:
    """Discard whatever the terminal has already queued for this process.

    D-122 needs each table's own typed ``accept``, given after its facts were
    shown. The adoption of the previous table (a lock wait plus an exact count)
    leaves a window in which a paste or a held Enter key queues answers that
    ``readline`` would then take for a table the operator has not seen. A
    stream that is not a real terminal (the tests' ``StringIO``) has nothing
    to discard and is left alone."""

    if termios is None:
        return
    try:
        termios.tcflush(stdin.fileno(), termios.TCIFLUSH)
    except (OSError, ValueError, AttributeError, termios.error):
        pass


def _ask(stdin: TextIO, stdout: TextIO, prompt: str) -> str | None:
    """One answer, stripped; None at end of input. Input typed ahead of the
    prompt is discarded first (WR-03), so an answer is always an answer to
    the prompt on screen."""

    _flush_pending_input(stdin)
    _say(stdout, prompt)
    line = stdin.readline()
    if line == "":
        _say(stdout, "\n")
        return None
    return line.strip()


def _override_order(answer: str) -> str | None:
    # "ACCEPT" and "REJECT" have the order-ID shape too. A wrong-case command
    # word must re-prompt, never start an override (D-122).
    if _ORDER_ID_ANSWER.fullmatch(answer) is None or answer.casefold() in _COMMAND_WORDS:
        return None
    try:
        return evidence._require_order_id(answer)
    except ValueError:
        return None


class _EndOfInput(Exception):
    pass


def _choose_order(
    facts: adoption.TableFacts,
    suggestion: adoption.OwnerSuggestion,
    inventory: Mapping[str, str] | None,
    stdin: TextIO,
    stdout: TextIO,
) -> str | None:
    """The order the operator confirmed for this table, or None if rejected.
    Raises ``_EndOfInput`` at end of input. Nothing is written here: the
    answer is complete before any transaction opens (research Pitfall 5)."""

    table = facts.target_table
    if suggestion.order_id is not None:
        prompt = (
            f"Adopt {table}? Type accept (for {suggestion.order_id}), reject, "
            "or a six-character order ID: "
        )
    else:
        prompt = f"Adopt {table}? Type reject or a six-character order ID: "
    unrecognised = 0
    while True:
        answer = _ask(stdin, stdout, prompt)
        if answer is None:
            raise _EndOfInput()
        if answer == REJECT:
            return None
        if answer == ACCEPT and suggestion.order_id is not None:
            return suggestion.order_id
        override = _override_order(answer)
        if override is not None:
            confirm = _ask(
                stdin,
                stdout,
                f"Order {override}, inventory status: "
                f"{_inventory_text(override, inventory)}.\n"
                f"Adopt {table} for order {override}? Type accept to confirm: ",
            )
            if confirm is None:
                raise _EndOfInput()
            if confirm == ACCEPT:
                return override
            _say(stdout, f"Not adopted for {override}.\n")
            continue
        unrecognised += 1
        if unrecognised >= MAX_UNRECOGNISED:
            _say(stdout, f"Not recognised {MAX_UNRECOGNISED} times; {table} stays unowned.\n")
            return None
        if answer == ACCEPT:
            _say(stdout, "There is no suggested order to accept.\n")
        _say(
            stdout,
            f"Not recognised ({unrecognised} of {MAX_UNRECOGNISED}); "
            "answers are exact and case-sensitive.\n",
        )


def main(
    argv: list[str] | None = None,
    *,
    environ: Mapping[str, str] | None = None,
    stdin: TextIO | None = None,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
) -> int:
    stdin = sys.stdin if stdin is None else stdin
    stdout = sys.stdout if stdout is None else stdout
    stderr = sys.stderr if stderr is None else stderr

    parser = argparse.ArgumentParser(
        description="Adopt published Vicmap tables that no order owns (interactive)"
    )
    parser.add_argument("--config", type=Path, default=Path("vicmap.toml"))
    parser.add_argument(
        "--list",
        action="store_true",
        help="Print the unowned tables and suggested owners; write nothing.",
    )
    args = parser.parse_args(argv)

    if not args.list and not (_is_tty(stdin) and _is_tty(stdout)):
        # D-118: refuse before any config read, environment read or
        # connection. A pipe or script never reaches a prompt.
        _render_failure_safely(SafeFailure(ReasonCode.ADOPT_NOT_INTERACTIVE), stderr)
        return 1

    environ = os.environ if environ is None else environ
    current_table: str | None = None
    try:
        run_config = read_mailbox.load_database_config(args.config)
        try:
            report_root = config.load_inventory_config(args.config).report_root
        except config.AcquisitionFailure:
            report_root = None  # D-130: the inventory only annotates

        password = environ.get(staging.PASSWORD_ENV_VAR)
        if not password:
            raise read_mailbox.AcquisitionFailure("config_invalid")

        policy = audit.AuditPolicy(
            host=run_config.host,
            port=run_config.port,
            dbname=run_config.dbname,
            user=run_config.user,
            publish_schema=run_config.publish_schema,
            connect_timeout_seconds=run_config.connect_timeout_seconds,
            statement_timeout_seconds=run_config.statement_timeout_seconds,
            lock_timeout_seconds=run_config.lock_timeout_seconds,
        )

        unowned = sorted(
            audit.list_unowned_tables(policy, password),
            key=lambda item: item.facts.target_table,
        )
        manifests, skipped = adoption.collect_manifest_evidence(run_config.run_root)
        inventory = (
            adoption.read_inventory_statuses(report_root)
            if report_root is not None
            else None
        )
        reviewed = [
            (
                item.facts,
                adoption.suggest_owner(
                    facts=item.facts,
                    manifests=manifests,
                    validations=item.validations,
                    inventory=inventory,
                ),
            )
            for item in unowned
        ]

        _say(
            stdout,
            f"Unowned tables in schema {policy.publish_schema}: {len(reviewed)}. "
            f"Run manifests skipped as unverifiable: {skipped}.\n",
        )
        total = len(reviewed)

        if args.list:
            for index, (facts, suggestion) in enumerate(reviewed, start=1):
                _say(stdout, "\n" + _table_block(index, total, facts, suggestion, inventory))
            _say(stdout, f"\n{total} unowned table(s) listed; nothing was written.\n")
            return 0

        adopted = rejected = failed = 0
        answered = 0
        for index, (facts, suggestion) in enumerate(reviewed, start=1):
            current_table = facts.target_table
            _say(stdout, "\n" + _table_block(index, total, facts, suggestion, inventory))
            if facts.has_unconstrained_srid:
                # WR-01: shown, never offered. One such table must not stop the
                # healthy ones; it counts as handled and failed, not unanswered.
                answered += 1
                failed += 1
                _render_failure_safely(
                    SafeFailure(
                        ReasonCode.ADOPT_GEOMETRY_UNCONSTRAINED,
                        target_table=facts.target_table,
                    ),
                    stderr,
                )
                continue
            try:
                order_id = _choose_order(facts, suggestion, inventory, stdin, stdout)
            except _EndOfInput:
                _say(stdout, "End of input: the review stops here.\n")
                break
            answered += 1
            if order_id is None:
                rejected += 1
                _say(stdout, f"{facts.target_table} stays unowned.\n")
                continue

            # The answer is in; only now does the write transaction open.
            result = audit.adopt_table(
                policy,
                password,
                shown=facts,
                order_id=order_id,
                suggested_order_id=suggestion.order_id,
            )
            if result.outcome is audit.AdoptionOutcome.ADOPTED:
                adopted += 1
                render_success(
                    SuccessEvent.table_adopted(
                        target_table=facts.target_table,
                        order_id=order_id,
                        table_oid=facts.table_oid,
                        row_count=facts.row_count,
                    ),
                    stream=stdout,
                )
                stdout.flush()
            else:
                failed += 1
                owner = (
                    result.owner_order_id
                    if result.outcome is audit.AdoptionOutcome.ALREADY_OWNED
                    else None
                )
                _render_failure_safely(
                    SafeFailure(
                        ReasonCode.ADOPT_TARGET_CHANGED,
                        target_table=facts.target_table,
                        owner_order_id=owner,
                    ),
                    stderr,
                )
        current_table = None

        _say(
            stdout,
            f"\nAdoption review finished: {adopted} adopted, {rejected} rejected, "
            f"{total - answered} unanswered, {failed} failed.\n",
        )
        return 1 if failed else 0
    except read_mailbox.AcquisitionFailure as error:
        _render_failure_safely(error.failure, stderr)
        return 1
    except audit.AuditFailure as error:
        try:
            event = SafeFailure(_reason_for(error.code), target_table=current_table)
        except (KeyboardInterrupt, SystemExit):
            raise
        except Exception:
            event = SafeFailure(ReasonCode.INTERNAL_FAILURE)
        _render_failure_safely(event, stderr)
        return 1
    except (KeyboardInterrupt, SystemExit):
        raise
    except Exception:
        _render_failure_safely(SafeFailure(ReasonCode.INTERNAL_FAILURE), stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
