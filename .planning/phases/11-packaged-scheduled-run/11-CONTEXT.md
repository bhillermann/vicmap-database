# Phase 11: Packaged Scheduled Run - Context

**Gathered:** 2026-12-03
**Status:** Ready for planning

<domain>
## Phase Boundary

One packaged command, `vicmap-run-scheduled --config <path>`, performs a complete unattended cycle in a fixed order: artifact, report and run-directory retention; the batch, including the drop folder; the completion check; and the staging prune. It runs from any directory outside the dev shell, exits according to a documented exit contract, and leaves a versioned `last-run.json` and exactly one `run_finished` journal event. Packaging covers `packages.default`, where every CLI is wrapped with GDAL on PATH and `PROJ_DATA` including the ICSM grid, and one Python environment shared with the dev shell.

Not in this phase: the NixOS module, units, the `vicmap-database` operator wrapper and flake checks (Phase 12); email (Phase 13); database disk checks and bootstrap (Phase 14); resolutions (Phase 15).

Requirements: PKG-01, PKG-02, RUN-01, RUN-02, RUN-03, RUN-04, RET-01, RET-02, RET-03, plus the operator-approved addition RET-04 (runs/ retention, D-214).

</domain>

<decisions>
## Implementation Decisions

Numbering continues from v0.2 (last was D-190).

### Carried forward (operator, 2026-12-01; not re-asked)
- **D-191:** Step order: retention, then the batch (including the drop folder), then the completion check, then the staging prune. When a step fails, the later steps still run. The steps are held as data (one list) so the order can change in one line.
- **D-192:** The scheduled run prunes staging older than 14 days, an operator-approved reversal of D-168 for scheduled runs only. A hand `prune_staging` still requires an explicit `--older-than`.
- **D-193:** The orchestrator is Python (`run_scheduled.py` plus `vicmap_acquire/scheduled.py`). It runs the steps as subprocesses through an injected `runner` and `clock`, so it is testable offline with a fake runner. It is not a shell script.

### Exit contract (RUN-02)
- **D-194:** Standing conditions exit 0. They are flagged in `last-run.json` (`standing_actions`) and in `run_finished`, and they never send email. — **Reversibility:** costly — Phase 13's email trigger and Phase 15's resolution semantics both build on this contract.
- **D-195:** The orchestrator classifies outcomes by parsing each step's existing closed-vocabulary JSONL events (stdout success events, stderr `failure` events) against an explicit allowlist. The existing CLIs keep their exit codes unchanged (D-164, D-185 stay pinned). An unknown or unparseable code, or a non-zero exit with no recognisable event, is a hard failure (fail closed).
- **D-196:** The standing set is exactly: (a) an expired order awaiting an operator zip; (b) unclassified allowlisted mail (`check_baseline`'s WR-01 condition). These remain hard failures: an order held for `--accept-review`, a disk-space skip, a drop file left behind, and every other code. Reclassifying (b) happens only inside `run_scheduled`. `check_baseline`'s own verdict, exit code and the RPT-04 proof stay unchanged.
- **D-197:** Standing conditions escalate. A condition seen unresolved for more than `standing_escalation_days` (default **14**, configurable) becomes a hard failure, with a distinct closed code such as `standing_action_escalated` plus the order ID.
- **D-198:** First-seen times live in an atomic state file, `<config root>/standing.json`, keyed by (condition code, validated order ID or a scan-level key for unclassified mail). It needs no new DDL. Deleting the file only resets the clocks. The file must be validated on read; a malformed file is a hard failure, never a silent reset. — **Reversibility:** reversible.
- **D-199:** A condition's clock resets when a run no longer sees it (the zip was ingested, the mail was classified, or later a Phase 15 resolution). If it reappears, it starts again at day 0.

### Step failure and locking (RUN-01, RUN-02)
- **D-200:** A lock held at start means the cycle stands down entirely. If `.scheduled.lock` or `.batch.lock` is held when the cycle starts, no steps run, `last-run.json` records the outcome `skipped_lock_held`, the exit is 0 and `last_success` does not advance. Amended 2026-12-07 (G-11-2a, review WR-01): a cycle that finds `.scheduled.lock` held writes neither `last-run.json` nor `standing.json`; it prints its single `run_finished` line (`skipped_lock_held`, exit 0) and the holder's record stays in place. Amended 2026-12-08 (D-230, Phase 12): the same rule now covers the `.batch.lock` start-up stand-down, so both locks follow one rule. A cycle that finds either lock held at start runs nothing, prints its single `run_finished` line (`skipped_lock_held`, exit 0) and leaves `last-run.json` and `standing.json` as found; a hand run holding `.batch.lock` can no longer mask a prior failed record (resolved by `.planning/todos/completed/2026-12-07-batch-lock-standdown-can-mask-a-prior-failure.md`).
- **D-201:** `run_scheduled` holds its own `.scheduled.lock` (a flock with the same idioms as `runlock.py`: O_NOFOLLOW, O_CLOEXEC, 0o600, no stale-lock cleanup) for the whole cycle, so two scheduled cycles never overlap. Each step still takes `.batch.lock` itself as it does today. A hand `ingest_zip` between steps is accepted (it has its own guards).
- **D-202:** If preflight fails (loading all config sections, including the new `[scheduled]` section, and checking that the required env secrets are present without reading their values into output), the run is a hard failure: no steps run, a closed preflight code goes into `last-run.json`, and the exit is non-zero.
- **D-203:** There are no per-step timeouts; Phase 12's `TimeoutStartSec` bounds the whole run. On SIGTERM, `run_scheduled` forwards the signal to the running step, records `killed` for that step and `not_run` for the rest, writes `last-run.json` and exits non-zero.

### last-run.json and run_finished (RUN-03, RUN-04)
- **D-204:** `last_success` advances whenever the run exits 0 for a healthy reason, that is, no hard failures, with only unescalated standing conditions allowed. It does not advance for `skipped_lock_held` or any failure. Staleness therefore means "no completed healthy cycle".
- **D-205:** The file lives at `<config root>/last-run.json`, a fixed path at the top level next to `artifacts/`, `runs/` and `reports/` (`/var/lib/vicmap-database/last-run.json` under the module). It is written atomically: a temp file in the same directory, fsync, rename, then fsync of the directory. Adoption and retention scans must ignore it and `standing.json`, as they already ignore plain top-level files.
- **D-206:** Only the latest run is kept. The journal (`run_finished`) is the history, and the per-run detail stays in the existing `reports/<ts>/` reports. There is no per-run scheduled.json.
- **D-207:** The file carries an integer `"schema_version": 1`. Readers (Phase 13) reject an unknown version and fail closed to a generic email. Additive fields may arrive without a bump. A test pins the field set. — **Reversibility:** costly — Phase 13 and external monitoring read this contract.
- **D-208:** `run_finished` carries the overall outcome, an outcome per step, the closed failure and standing codes, validated order IDs for standing and failed orders, counts and the report directory name. It never carries secrets, hosts, paths, URLs, senders, subjects or message IDs. It is added to the closed vocabulary in `evidence.py` with the usual pin edits in `tests/test_evidence.py`.
- **D-209:** `last-run.json` holds the same class of content as `run_finished`: closed codes, validated order IDs, counts, timestamps, the report directory name and `last_success`.

### Retention and CLI shape (RET-01..03, PKG-01)
- **D-210:** A new `prune_artifacts.py` CLI handles superseded zips (RET-01), report directories (RET-02) and run directories (D-214). It is a dry run by default and deletes only with `--yes`, mirroring `prune_staging`. It runs under `.batch.lock`. The retention step in `run_scheduled` calls it with `--yes`. It is the "new retention tool" named in success criterion 1.
- **D-211:** A new `[scheduled]` TOML section, validated by a loader in `config.py` like the other sections, holds: `keep_superseded = 2`, `report_retention_days = 90`, `staging_retention_days = 14`, `run_retention_days = 14` and `standing_escalation_days = 14`. Phase 12's `settings` render straight into it. — **Reversibility:** costly — Phase 12 module option names mirror these keys.
- **D-212:** The packaged commands are prefixed with `vicmap-`: `vicmap-run-scheduled`, `vicmap-run-baseline`, `vicmap-check-baseline`, `vicmap-ingest-zip`, `vicmap-prune-staging`, `vicmap-prune-artifacts`, `vicmap-show-audit`, and the remaining repo CLIs on the same pattern. The repo scripts keep their `.py` names for the dev shell. Phase 12's `vicmap-database` wrapper dispatches to these commands.
- **D-213:** `--config` stays required, as on every existing CLI, and has no env-var default. `run_scheduled` passes the same path to every step. The config root is the directory of the given path, never its symlink target (this matters for MOD-03 in Phase 12; pin it here if it's cheap).
- **D-214 (operator-approved scope addition, proposed RET-04):** Retention also removes `runs/` directories, but only those whose names parse strictly as a run timestamp and are older than `run_retention_days` (default 14). Removal happens under the run lock and follows no symlinks. It needs no database connection.
- **D-215:** Retention anomalies are hard failures. A `superseded-*` directory with unexpected contents or an unparseable timestamp, a symlink, or a `runs/` entry that fails the strict name rule is never deleted. A closed anomaly code is recorded and the retention step fails, so the run exits non-zero, while the later steps still run. Superseded deletion follows RET-01 exactly: strictly named `superseded-<ts>` directories holding exactly the expected zip and sidecar, ordered by the parsed timestamp, never a live `Order_*.zip`.

### Claude's Discretion
- The exact closed code names (for example `standing_action_escalated`, `skipped_lock_held`, retention anomaly codes, preflight codes) and the `last-run.json` field layout within D-204..D-209.
- The step-outcome enum (for example `ok` / `standing` / `failed` / `skipped` / `killed` / `not_run`).
- How the package derivation is built (copy-and-wrap with `makeWrapper`, `writeShellApplication` or a Python `buildPythonApplication`), as long as PKG-01 and PKG-02 hold and the `env -i` smoke test proves them.
- Whether `prune_artifacts` also gets an `--only superseded|reports|runs` selector.

</decisions>

<canonical_refs>
## Canonical References

**Downstream agents MUST read these before planning or implementing.**

### Milestone scope
- `.planning/ROADMAP.md` §"Phase 11: Packaged Scheduled Run": goal, success criteria, research flag
- `.planning/REQUIREMENTS.md`: PKG-01, PKG-02, RUN-01..04, RET-01..03 (plus D-214 here as proposed RET-04)
- `.planning/PROJECT.md`: constraints (never `nix develop path:.`, closed-vocabulary output, tenant-wide credential wording)
- `.planning/STATE.md` §Decisions [v0.3]: operator decisions of 2026-12-01; the RUN-02 versus RES-03 note; the accepted gap that `last_success` is the only never-fired detector

### v0.3 research
- `.planning/research/SUMMARY.md`: Phase 11 deliverables, the step-order discussion (item 3), standing-condition nagging (pitfall 5), the reason Python is preferred over a shell wrapper
- `.planning/research/ARCHITECTURE.md`: `scheduled.py` shape, config-root resolution against the config file's directory
- `.planning/research/STACK.md`: packaging approach (copy-and-wrap, shared `pythonEnv`)
- `.planning/research/PITFALLS.md`: standing conditions, atomic status file, SIGTERM handling

### Prior decisions that constrain this phase
- `.planning/milestones/v0.2-phases/09-batch-orchestrator/`: D-164 (batch exit code), D-168 (staging prune, reversed here for scheduled runs only), D-171/D-172 (run lock)
- `.planning/milestones/v0.2-phases/10-baseline-completion-report/`: D-185, D-189 (check exit code, unclassified mail WR-01)
- `.planning/milestones/v0.2-phases/08-operator-supplied-zip-ingestion/`: D-135 (drop folder), D-137 (superseded directory naming)

</canonical_refs>

<code_context>
## Existing Code Insights

### Reusable Assets
- `vicmap_acquire/runlock.py`: the flock idioms (O_NOFOLLOW, O_CLOEXEC, 0o600, no stale cleanup) to copy for `.scheduled.lock`; `RunLockHeld.code = "batch_lock_held"`.
- `vicmap_acquire/evidence.py`: the closed `ReasonCode`, `SuccessEvent` and `render_success` / `_render_failure_safely`. New codes and `run_finished` go here, with the pin edits in `tests/test_evidence.py`.
- `vicmap_acquire/operator_zip.py:382`: `superseded-{report_directory_name(supplied_at)}` naming. The retention timestamp parser must invert `report_directory_name` exactly.
- `vicmap_acquire/staging_prune.py` and `prune_staging.py`: the dry-run/`--yes` CLI shape and `--older-than` parsing to mirror in `prune_artifacts.py`.
- `vicmap_acquire/batch_plan.py:428`: `exit_code` (D-164). Its `_FAILURE_STATUSES` show which per-order statuses the batch already treats as failures.
- `vicmap_acquire/completion.py:478`: `completion_exit_code` (D-185/D-189). It returns 1 for incomplete orders and for unclassified mail; the orchestrator must read the events to tell them apart.
- `flake.nix`: `projDataDir` (the merged PROJ_DATA with the ICSM grid symlinked under its real name) and the vendored `python-o365`. Lift both into a shared `pythonEnv` used by the dev shell and `packages.default`.

### Established Patterns
- Every CLI takes a required `--config`, emits closed-vocabulary JSON Lines (success events on stdout, `failure` on stderr) and never prints DSNs, hosts, paths, URLs or senders.
- Injected seams (`runtime_factory`, `graph_factory`, `clock`, `environ`) make CLIs testable offline. `run_scheduled` should take an injected `runner` the same way.
- Differential oracles are expected for decision logic (project rule). The standing/hard/escalation classifier is decision logic and should get an independent oracle with mutants, as in Phases 6, 9 and 10.
- Reports are written as `reports/<UTC ts>/...` through `report_directory_name`.

### Integration Points
- `run_baseline.py` exits 1 for every failure, including `batch_lock_held`, a disk skip and a drop file left behind. The classification must come from its stderr `failure` events and the batch report's per-order statuses.
- `check_baseline.py` exits 1 for incomplete orders and for unclassified mail. Its per-order completion events are on stdout.
- The config root (the directory of the `--config` path) resolves `artifacts/`, `runs/` and `reports/`. `last-run.json`, `standing.json` and `.scheduled.lock` sit beside them.

</code_context>

<specifics>
## Specific Ideas

- Standing conditions must not nag forever, but must not be forgotten either. Hence exit 0 with escalation after 14 days, rather than either extreme.
- The operator wants to preview retention by hand (`vicmap-prune-artifacts --config ...` with no `--yes`) and see exactly what the timer would delete.
- About 5 GB of leftover `runs/` folders exist today. D-214 retention will clear the ones old enough on its first scheduled run; check the dry-run output first.

</specifics>

<deferred>
## Deferred Ideas

- REQUIREMENTS.md should gain RET-04 (runs/ retention, D-214) and its traceability row for Phase 11. Do this during planning or when the phase transitions.
- Per-condition escalation thresholds. A single `standing_escalation_days` was chosen.
- A per-run `scheduled.json` history file. Rejected for now; the journal is the history.

</deferred>

---

*Phase: 11-packaged-scheduled-run*
*Context gathered: 2026-12-03*
