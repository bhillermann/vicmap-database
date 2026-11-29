---
phase: 07-audit-foundation-and-legacy-adoption
plan: 05
subsystem: cli
tags: [adoption, cli, tty, interactive, postgres, live-tests, pty]

requires:
  - phase: 07-02
    provides: adoption.TableFacts, collect_manifest_evidence, read_inventory_statuses, suggest_owner
  - phase: 07-03
    provides: audit.AuditPolicy, list_unowned_tables, adopt_table, ADOPT_* reason codes, SuccessEvent.table_adopted
provides:
  - adopt_tables.py, the sixth CLI: main(argv, *, environ, stdin, stdout, stderr)
  - the TTY refusal (adopt_not_interactive) before any config, environment or database read
  - a read-only --list mode that works through pipes
  - the per-table prompt grammar (accept / reject / six-character override plus second accept)
  - outcome rendering (table_adopted on stdout; adopt_target_changed on stderr) and the summary line
affects: [07-06 D-128 operator checkpoint, Phase 9 batch]

actuals:
  tokens: 12135
  tasks: 2
  commits: 3

plan_head_before: c58443939d3c8c88d38a6b9542c825a58568650d
plan_head_after: 3fd7dfa9cb9dd380a9a250fd141db720aca4cea0
commits: 3

tech-stack:
  added: []
  patterns:
    - "refuse-first CLI guard: TTY check is the first action after argparse, before config or environ"
    - "injected stdin/stdout/stderr; a StringIO subclass whose isatty() is True drives the prompt grammar offline"
    - "real-terminal proof: os.openpty slave as child stdin/stdout, select-driven reads on the master with a 30 s deadline"

key-files:
  created:
    - adopt_tables.py
    - tests/test_adopt_tables.py
  modified: []

key-decisions:
  - "Wrong-case command words (ACCEPT, REJECT) never start an override, although they fit the [A-Z0-9]{6} order-ID shape"
  - "An override always needs a second accept, even when it equals the suggestion"
  - "A CHANGED_SINCE_SHOWN or ALREADY_OWNED table does not stop the review; the run exits 1 at the end"
  - "An audit failure while adopting stops the review and names the table in the failure line"
  - "A malformed staging_validation row still fails the whole listing closed (db_audit_read_failed); behaviour unchanged"

patterns-established:
  - "Operator-facing text prints only validated scalars: inventory status only from the closed OrderStatus set, geometry column names only as plain identifiers"

requirements-completed: []

coverage:
  - id: D1
    description: "No TTY on stdin or stdout refuses with adopt_not_interactive before any config, environment or audit call"
    requirement: "ADOPT-02"
    verification:
      - kind: unit
        ref: "tests/test_adopt_tables.py#AdoptTablesRefusalTest"
        status: pass
      - kind: integration
        ref: "tests/test_adopt_tables.py#LiveAdoptTablesListTest.test_piped_accept_without_list_is_refused_and_writes_nothing"
        status: pass
    human_judgment: false
  - id: D2
    description: "--list prints every fact and the suggestion, never calls adopt_table, and writes nothing"
    requirement: "ADOPT-01"
    verification:
      - kind: unit
        ref: "tests/test_adopt_tables.py#AdoptTablesListTest"
        status: pass
      - kind: integration
        ref: "tests/test_adopt_tables.py#LiveAdoptTablesListTest.test_list_through_pipes_names_both_tables_and_writes_nothing"
        status: pass
    human_judgment: false
  - id: D3
    description: "Only a typed accept adopts; overrides need a second accept; anything else re-prompts; three bad answers reject; EOF leaves tables unowned"
    requirement: "ADOPT-02"
    verification:
      - kind: unit
        ref: "tests/test_adopt_tables.py#AdoptTablesPromptTest"
        status: pass
    human_judgment: false
  - id: D4
    description: "In a real pty, accept writes one order_layers row (source adoption) and one adoptions row equal to the listing; reject writes nothing"
    requirement: "ADOPT-01"
    verification:
      - kind: integration
        ref: "tests/test_adopt_tables.py#LiveAdoptTablesPtyTest"
        status: pass
    human_judgment: false
  - id: D5
    description: "No bulk or auto-accept flag: only --config and --list exist (PROHIB-21)"
    requirement: "ADOPT-02"
    verification:
      - kind: unit
        ref: "tests/test_adopt_tables.py#AdoptTablesFlagSurfaceTest"
        status: pass
    human_judgment: false

duration: about 15min executor time (commits 09:27 to 09:33 +1100 on 2026-11-06; reading time before that)
completed: 2026-11-06
status: complete
---

# Phase 7 Plan 05: adopt_tables CLI Summary

**`adopt_tables.py` refuses to run without a terminal on both stdin and stdout. Its `--list` mode is read-only and works through pipes. In a terminal it adopts a table only after an explicit typed `accept` for that table. All of this is proven offline and live: in a real pseudo-terminal and through real pipes, against throwaway `livetest_*` objects only.**

## Performance

- **Tasks:** 2 of 2
- **Files:** 2 created
- **Targeted:** `tests.test_adopt_tables`: 38 tests, OK, 0 skipped. That is 35 offline tests plus 3 live ones (`LiveAdoptTablesListTest` 2, `LiveAdoptTablesPtyTest` 1).
- **Full suite:** 1201 tests, OK, no skips (1163 at c584439, plus 38).

## Accomplishments

- **`adopt_tables.py`:**
  - The TTY check comes first after argparse. A nonexistent `--config` and piped `accept` still give exactly one `adopt_not_interactive` line and exit 1.
  - Then it loads `[database]`. `[inventory] report_root` is optional and only annotates (D-130). The password comes only from `VICMAP_DB_PASSWORD`; a missing or empty value is `config_invalid`. It builds `audit.AuditPolicy`, lists, and suggests.
  - Each block shows the table, the exact rows, each geometry column's type and SRID (or `non-spatial`), the OID, a 12-hex-character schema digest prefix, the suggested owner with its strength, the competing orders and the inventory status.
  - The prompt grammar is exact and case-sensitive:
    - `accept` adopts only when there is a suggestion;
    - `reject` leaves the table unowned;
    - `[A-Z0-9]{6}` that passes `evidence._require_order_id` asks a second "Type accept to confirm" question;
    - three unrecognised answers reject the table;
    - end of input stops the review.
  - `audit.adopt_table` is called only after the answer is complete, so no lock is held while the operator types.
  - The run ends with a prose summary: adopted, rejected, unanswered and failed counts.
  - The error ladder is: AcquisitionFailure, then AuditFailure (registered reason, plus `target_table` when it happened mid-adoption), then re-raise KeyboardInterrupt/SystemExit, then `internal_failure`.
- **`tests/test_adopt_tables.py`:**
  - `AdoptTablesRefusalTest` (4)
  - `AdoptTablesListTest` (10)
  - `AdoptTablesPromptTest` (19)
  - `AdoptTablesFlagSurfaceTest` (2: the PROHIB-21 flag check, and no driver named in the CLI)
  - `LiveAdoptTablesListTest` (2)
  - `LiveAdoptTablesPtyTest` (1)

## What the Operator Sees (real database, read-only `--list`, run during this plan)

```
Unowned tables in schema vicmap: 1. Run manifests skipped as unverifiable: 0.

[1/1] vmadd_address
    rows: 4222035
    geometry: geom POINT SRID 7899
    table OID: 1560522
    schema digest: 3b009ac2e58f
    suggested owner: OK0VUZ (sequence_run_match)
    competing orders: none
    inventory status: downloadable

1 unowned table(s) listed; nothing was written.
```

The command exited 0 with empty stderr. Afterwards `order_layers` still had 0 rows. The interactive prompt for that table reads `Adopt vmadd_address? Type accept (for OK0VUZ), reject, or a six-character order ID: `.

## DB Cleanliness (as `vicmap_loader`, read-only, no DSN printed)

The same values were measured three times: before the live tests, after them, and after the full suite.
- `order_layers` 0 rows, `adoptions` 0 rows, `publication` 0 rows;
- `orders`, `messages`, `artifacts` and `outcomes` 0 rows each, `staging_validation` 2 rows (the real runs);
- the plan's acceptance command printed `livetest owner rows 0`;
- 0 `livetest%` schemas and 0 `livetest%` roles;
- `vicmap.vmadd_address` OID 1560522, unchanged.

No manual cleanup was needed.

## Task Commits

1. **Task 1 RED: failing CLI tests:** `65d6803` (test)
2. **Task 1 GREEN: adopt_tables CLI:** `058cb88` (feat)
3. **Task 2: live pty and pipe proof:** `3fd7dfa` (test)

## Deviations from Plan

### Auto-fixed Issues

**1. [Rule 1 - Bug] `ACCEPT` and `REJECT` matched the override shape**
- **Found during:** Task 1 GREEN. The first implementation let `ACCEPT` in as an order-ID override, because it fits `[A-Z0-9]{6}`, and a following `accept` then adopted the table for order "ACCEPT".
- **Issue:** the plan requires a different-case `accept` to re-prompt. D-105 confirms all-letter order IDs are real (`PFYVKJ`), so requiring a digit was not an option.
- **Fix:** an answer whose casefold is `accept` or `reject` is never an override. The tests now also cover `REJECT` and `Accept`.
- **Commit:** `058cb88`

**2. [Rule 2 - Critical] Terminal-escape safety for two printed values**
- **Issue:** `OwnerSuggestion.inventory_status` is any string from an unsigned report file, and `GeometryColumn.column` is any non-empty catalog name. Printed as they were, either could carry control or escape sequences to the operator's terminal (T-07-24).
- **Fix:** the inventory status is printed only if it is in the closed `inventory.OrderStatus` set, otherwise `unrecognised`. A column name is printed only if it is a plain identifier, otherwise `(unprintable column name)`. Tested.
- **Commit:** `058cb88`

### Choices within the plan's discretion

- **Prompt text:**
  - `Adopt <table>? Type accept (for <ORDER>), reject, or a six-character order ID: `; without a suggestion, `Adopt <table>? Type reject or a six-character order ID: `.
  - An override first shows the order's inventory status, then asks `Adopt <table> for order <ID>? Type accept to confirm: `. Any other answer cancels and re-prompts, and does not count as unrecognised.
- **A changed table does not stop the review.** After CHANGED_SINCE_SHOWN or ALREADY_OWNED, the review moves on to the next table and the run exits 1 at the end. The summary counts these tables as "failed".
- **An `AuditFailure` during adoption stops the review.** Examples are a connection failure or a failed record write. The run renders one line naming the table and exits 1.
- **The listing failure from deferred-items.md is unchanged.** One malformed `staging_validation` row still makes `list_unowned_tables` fail closed, and the CLI renders it as one `db_audit_read_failed` line with exit 1. As instructed, this plan does not change that. The real listing is unaffected (see above).
- **Extra tests beyond the behaviour list:**
  - `--list` from a TTY reads no stdin;
  - zero tables;
  - invalid config;
  - an unexpected error, whose text holds the password, becomes `internal_failure` with no leak;
  - the policy and run_root come from the config;
  - a missing inventory report;
  - KeyboardInterrupt is re-raised.

## Known Stubs

None.

## Threat Flags

None. T-07-21 to T-07-24 are mitigated as planned. T-07-24 got the extra escape-sequence hardening above. No new network endpoint, auth path or schema change: the CLI uses only the two existing audit functions.

## Requirements

ADOPT-01 and ADOPT-02 are NOT marked complete. As instructed, they complete only after 07-06, the D-128 operator adoption of `vicmap.vmadd_address` compared against QGIS. PROHIB-21 stays `unresolved` in the plan register. Its evidence:
- `AdoptTablesFlagSurfaceTest`;
- the plan's ast flag one-liner, which printed `flags ok`;
- `AdoptTablesRefusalTest`;
- the live piped refusal.

## Self-Check: PASSED

- FOUND: adopt_tables.py, tests/test_adopt_tables.py
- FOUND commits: 65d6803, 058cb88, 3fd7dfa (ancestors of HEAD on main)
- Measured: 3 commits from plan_head_before c584439 to plan_head_after 3fd7dfa
- `printf 'accept\n' | python adopt_tables.py --config /nonexistent/vicmap.toml` printed one `adopt_not_interactive` line and `exit=1`
- Targeted: 38 OK, 0 skipped. Full suite: 1201 OK.
