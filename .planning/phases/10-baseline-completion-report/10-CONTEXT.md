# Phase 10: Baseline Completion Report - Context

**Gathered:** 2026-11-27
**Status:** Ready for planning

<domain>
## Phase Boundary

This phase adds one read-only check that tells the operator whether the baseline is complete (RPT-04). It covers every order that the inbox shows as `downloadable` or `expired`. For each one, the check states one of two things:
- that the order's layers are published in `vicmap` and readable by `vicmap_reader`, which the check proves by logging in as the reader, not by trusting the audit ledger; or
- that the order is not complete yet, and why: waiting for a zip, blocked by a collision, failed, never loaded, or published but not readable.

The check never downloads, stages, publishes, or writes any audit or table row.

Not in this phase:
- the systemd timer and failure email (OPS-05);
- checking the database server's free disk space (backlog 999.2);
- retention for superseded zips (backlog 999.3);
- any change to how the batch loads orders.

</domain>

<decisions>
## Implementation Decisions

The operator accepted every proposal ("go with your proposals"). Decisions continue from Phase 9's D-180.

### How the check is run
- **D-181 — A new, separate read-only command:** `check_baseline.py --config <toml>`, a thin CLI over a library module. It is not a flag on `run_baseline.py` and not part of `show_audit.py`.
  - The check never downloads, stages, publishes, or writes audit rows.
  - Database access goes through read-only transactions: `audit.read_transaction` for the loader-side audit reads, and a separate reader-role login for the readability proof.
  - It works against any config. The operator runs it against `vicmap.dev.toml` (local dev copy) and `vicmap.local.toml` (work server over Tailscale).

### Which orders are checked
- **D-182 — Order set from a fresh read-only inbox scan:** use the same scan and classification the batch uses (`run_baseline.scan_inventory`, D-101/D-139). That way an order that arrived after the last batch run shows as "not yet loaded" instead of being invisible.
  - **In scope for completion:** every order the scan classifies as `downloadable` or `expired`.
  - **Listed for information only, never counted against completion:** orders with `no_ready_notification`, `order_issue`, or untrusted/unauthenticated evidence (INV-05). They appear in the report.
  - If the scan fails, the check aborts before checking any order (the D-102 pattern) and exits non-zero.
  - The O365 credential is read-only but tenant-wide (never describe it as mailbox-scoped). It goes through the unchanged `GraphMailbox`.
- **D-183 — What "complete" means for one order:** every target table the order owns (`order_layers`) exists in `vicmap`, has a publication marker for this order, and passes the reader proof (D-184).
  - Sometimes the inbox has a newer ready delivery whose zip has not been published yet. The order still counts as complete if its published tables pass. The report adds the note "newer delivery not yet loaded", and the order stays complete. — **Reversibility:** reversible — this is one predicate in a pure decision function.
  - An order with no published delivery at all is reported as not complete. The reason comes from the latest `run_orders` status for that order (`waiting_for_zip`, collision refusal, `failed`, `held_for_review`, `skipped_disk_space`), or is "never processed" when no run has touched it.

### How "readable" is proven
- **D-184 — Reader proof, logged in as `vicmap_reader`:** for each owned table:
  1. read a few rows (`SELECT … LIMIT n`);
  2. run a spatial query on tables that have a `geom` column (the GiST probe pattern from `publish.verify_reader_access`, as fixed in 09-11);
  3. compare the database's quick row estimate (`pg_class.reltuples`, which the reader can see) against the row count recorded at load time.

  There is no full `count(*)`; exact counts on the 16.8M-row tables are too slow for a routine check.
  - An estimate that is unavailable (for example `reltuples = -1`, never analysed) is reported as "estimate unavailable". It is not a failure.
  - An estimate that differs from the loaded count beyond a tolerance is a failure. The planner or researcher sets the exact tolerance, based on how `reltuples` behaves after `ANALYZE` on these tables.
  - A reader login failure, a missing table, or a denied SELECT makes the order "published but not readable", which is not complete.
  - The reader proof also re-confirms that a write is denied (PUB-05), as `verify_reader_access` does, so a broken grant model is never reported as complete.

### What the check outputs
- **D-185 — Output and exit code:**
  - The check prints redacted closed-vocabulary lines on stdout, through the `evidence.py` event and validator conventions (RPT-03, PROHIB-38 style).
  - It writes a report file at `reports/<UTC ts>/completion.json` with the per-order status and reason, the tables, and the reader-proof results. Any human-readable summary comes from that file.
  - **Exit 0 only when every in-scope order is complete. Exit 1 when anything remains**, or when the check itself could not run (scan, config, or database failure). The exit code is meant to be usable later from systemd (OPS-05).
  - The report names exactly what remains, per order, with an operator action. The action vocabulary reuses the batch report's: supply zip, resolve collision, review hold, rerun batch.

### Claude's Discretion
- Module name and layout, for example `vicmap_acquire/completion.py` plus `check_baseline.py`. Event and reason names must follow the closed-vocabulary rules, with the vocabulary pins updated in the same commit.
- **Concurrency with a running batch:** the check does not need the batch lock to stay safe, because it is read-only. It must not report a mid-publish state as final. Either refuse with `batch_lock_held` while the batch advisory lock is held, or mark the result provisional. Pick one and test it. Refusing is preferred for simplicity.
- Whether the "complete" decision lives in a pure function with an independent differential oracle (the project rule for decision logic, D-148 pattern). Expected yes.
- The tolerance for the row-estimate comparison (D-184).

</decisions>

<canonical_refs>
## Canonical References

**Downstream agents MUST read these before planning or implementing.**

### Requirement and roadmap
- `.planning/REQUIREMENTS.md`: RPT-04 (this phase), plus RPT-03 (redaction) and PUB-04/PUB-05 (the reader contract).
- `.planning/ROADMAP.md` §Phase 10: the goal and three success criteria. Backlog 999.2 and 999.3 are explicitly out of scope.

### Prior decisions this phase builds on
- `.planning/phases/09-batch-orchestrator/09-CONTEXT.md`: D-158..D-180. Covers the batch statuses and reasons, the `run_orders` and `outcomes` meaning, `show_audit.py` (D-173), the locks (D-171), and the D-169 gap.
- `.planning/phases/09-batch-orchestrator/09-11-SUMMARY.md`: the reader-proof fix for non-spatial orders (spatial probe on the first `geom` table).
- `.planning/phases/09-batch-orchestrator/09-VERIFICATION.md`: what was proven live, and the operator results.
- `.planning/phases/07-audit-foundation-and-legacy-adoption/07-CONTEXT.md`: ownership (`order_layers`), the adoption model, and audit grants (D-115: the reader has no audit access).
- `.planning/phases/06-inbox-inventory-classification-and-report/06-CONTEXT.md`: the inventory statuses, D-99..D-112 (scan and authentication rules), and report conventions.

### Project rules
- Differential oracle for decision logic: see the project memory note and the D-148 pattern in Phase 8 and Phase 9 (`tests/test_batch_differential.py`).

</canonical_refs>

<code_context>
## Existing Code Insights

### Reusable Assets
- `run_baseline.scan_inventory` (run_baseline.py:78): one read-only scan plus classification, giving the order statuses.
- `vicmap_acquire/audit.py`: `read_transaction` (read-only, repeatable read). Also `read_order_audit` / `OrderAuditView` / `TableAuditView`, `read_owned_tables`, `read_last_published`, `read_run_orders`, `read_publication_markers` and `read_outcomes`.
- `vicmap_acquire/publish.py`: `verify_reader_access` / `ReaderVerification` (lines 182 and 1296). Covers reader login, table discovery, the GiST probe on the first spatial table, and the denied write. Its failure classes are `ReaderVerificationFailed` and `ReaderWriteNotDenied`.
- `show_audit.py`: the closest existing CLI shape (read-only, loader-side audit reads, redacted events).
- `vicmap_acquire/report.py` plus `evidence.py`: report assembly with validated scalars, the ASCII-only writer, the closed reason and event vocabulary, and operator action names.
- `vicmap_acquire/batch.py` `production_runtime` / `_RunLocks`: how passwords are required up front, and how the batch advisory lock is checked (relevant to the concurrency discretion item).

### Established Patterns
- Thin CLI over a library module, closed-vocabulary output only, and no `print` of untrusted data.
- Live tests run against the local dev database at 127.0.0.1 (`VICMAP_TEST_POSTGRES_DSN`), inside rolled-back transactions with pid-scoped `livetest_*` names. Never against the work server.
- Tests run with `python -m unittest discover -s tests -p 'test_*.py'` (1880 OK at the end of Phase 9). **Never use `nix develop`** in any form.

### Integration Points
- It reads the same config (`[database]`, `[mailbox]`, `[inventory]`) and the same `reports/` directory as the batch.
- `VICMAP_DB_PASSWORD` (loader) and the reader password environment variable are both required, as in `production_runtime`.

</code_context>

<specifics>
## Specific Ideas

- Live proof: the operator runs the check against the local dev copy, which should report all 28 in-scope orders complete and exit 0. The 7 informational orders are listed but not counted. The operator may also run it against the work server.
- A useful negative check, if cheap: on the dev copy, revoke or drop one table in a scratch setting (rolled back in tests, never on real data) to show the check reports "published but not readable" and exits 1.

</specifics>

<deferred>
## Deferred Ideas

- First-seen order approval hold: the operator chose automatic loading of genuine DataShare orders. Could return with OPS-05.
- Database server disk check: backlog 999.2.
- Superseded zip retention: backlog 999.3.
- Systemd timer and failure-only email: OPS-05, a future milestone.

</deferred>

## Research-time resolutions (orchestrator defaults, 2026-11-27)

These answer the questions 10-RESEARCH.md left open, using the recommended option, in the same way as Phase 9's D-175..D-180. The operator may override any of them.
- **D-186 (refines D-184):** the row-estimate tolerance is **5% relative**, using integer arithmetic, with no absolute floor and one code constant (not a config key). This is based on a measured max deviation of 0.68% across the 78 dev tables. `reltuples = -1`, a missing estimate or an unknown loaded count is "estimate unavailable", which is not a failure. The loaded count comes from `vicmap_audit.staging_validation.row_count`, joined to the newest publication marker.
- **D-187 (refines D-183):** a table whose live OID differs from its newest publication marker's OID counts as not complete (`table_replaced_since_publication`).
- **D-188 (refines D-185):** the check writes `inventory.json` next to `completion.json` in the same `reports/<ts>/` folder, as the batch does, because `adoption.read_inventory_statuses` reads the newest folder's `inventory.json`.
- **D-189 (refines D-185):** zero in-scope orders is **not** complete and exits 1, so a vacuous success is impossible.
- **D-190 (Claude's discretion settled):** the check refuses with the existing `batch_lock_held` reason when the batch advisory lock is visible. It uses a passive `pg_locks` probe that takes no lock, and runs it before the scan and again after the reader proof. New operator actions are `rerun_batch`, `check_reader_access` and `investigate_published_tables`. The one new failure reason is `completion_report_write_failed`.

## Review-time refinements (2026-11-28)

- **D-189 (amended by review WR-01):** exit 0 also requires that the fresh scan found no allowlisted mail it could not classify. A non-zero count makes the result incomplete, exits 1, and adds the scan-wide action `review_unclassified_mail`.
- **D-190 (amended by review WR-02, WR-03):** a writable reader gets the action `revoke_reader_write`. `reader_login_failed` is recorded only for a refused login (`ReaderLoginRefused`). Any other reader connect fault aborts with `db_connection_failed`: exit 1, no report.
