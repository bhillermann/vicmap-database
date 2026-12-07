# Phase 11: Packaged Scheduled Run - Research

**Researched:** 2026-12-04
**Domain:** Nix copy-and-wrap packaging of a flat Python CLI repo; a subprocess-orchestrating Python CLI with an exit contract, an atomic status file, a closed-vocabulary journal event, and filesystem retention under a lock
**Confidence:** HIGH (every integration fact below was read in the code or measured this session; the few judgement calls are listed in the Assumptions Log and Open Questions)

<user_constraints>
## User Constraints (from CONTEXT.md)

### Locked Decisions

Numbering continues from v0.2 (last was D-190).

**Carried forward (operator, 2026-12-01; not re-asked)**
- **D-191:** Step order: retention, then the batch (including the drop folder), then the completion check, then the staging prune. When a step fails, the later steps still run. The steps are held as data (one list) so the order can change in one line.
- **D-192:** The scheduled run prunes staging older than 14 days, an operator-approved reversal of D-168 for scheduled runs only. A hand `prune_staging` still requires an explicit `--older-than`.
- **D-193:** The orchestrator is Python (`run_scheduled.py` plus `vicmap_acquire/scheduled.py`). It runs the steps as subprocesses through an injected `runner` and `clock`, so it is testable offline with a fake runner. It is not a shell script.

**Exit contract (RUN-02)**
- **D-194:** Standing conditions exit 0. They are flagged in `last-run.json` (`standing_actions`) and in `run_finished`, and they never send email. — **Reversibility:** costly — Phase 13's email trigger and Phase 15's resolution semantics both build on this contract.
- **D-195:** The orchestrator classifies outcomes by parsing each step's existing closed-vocabulary JSONL events (stdout success events, stderr `failure` events) against an explicit allowlist. The existing CLIs keep their exit codes unchanged (D-164, D-185 stay pinned). An unknown or unparseable code, or a non-zero exit with no recognisable event, is a hard failure (fail closed).
- **D-196:** The standing set is exactly: (a) an expired order awaiting an operator zip; (b) unclassified allowlisted mail (`check_baseline`'s WR-01 condition). These remain hard failures: an order held for `--accept-review`, a disk-space skip, a drop file left behind, and every other code. Reclassifying (b) happens only inside `run_scheduled`. `check_baseline`'s own verdict, exit code and the RPT-04 proof stay unchanged.
- **D-197:** Standing conditions escalate. A condition seen unresolved for more than `standing_escalation_days` (default **14**, configurable) becomes a hard failure, with a distinct closed code such as `standing_action_escalated` plus the order ID.
- **D-198:** First-seen times live in an atomic state file, `<config root>/standing.json`, keyed by (condition code, validated order ID or a scan-level key for unclassified mail). It needs no new DDL. Deleting the file only resets the clocks. The file must be validated on read; a malformed file is a hard failure, never a silent reset. — **Reversibility:** reversible.
- **D-199:** A condition's clock resets when a run no longer sees it (the zip was ingested, the mail was classified, or later a Phase 15 resolution). If it reappears, it starts again at day 0.

**Step failure and locking (RUN-01, RUN-02)**
- **D-200:** A lock held at start means the cycle stands down entirely. If `.scheduled.lock` or `.batch.lock` is held when the cycle starts, no steps run, `last-run.json` records the outcome `skipped_lock_held`, the exit is 0 and `last_success` does not advance.
- **D-201:** `run_scheduled` holds its own `.scheduled.lock` (a flock with the same idioms as `runlock.py`: O_NOFOLLOW, O_CLOEXEC, 0o600, no stale-lock cleanup) for the whole cycle, so two scheduled cycles never overlap. Each step still takes `.batch.lock` itself as it does today. A hand `ingest_zip` between steps is accepted (it has its own guards).
- **D-202:** If preflight fails (loading all config sections, including the new `[scheduled]` section, and checking that the required env secrets are present without reading their values into output), the run is a hard failure: no steps run, a closed preflight code goes into `last-run.json`, and the exit is non-zero.
- **D-203:** There are no per-step timeouts; Phase 12's `TimeoutStartSec` bounds the whole run. On SIGTERM, `run_scheduled` forwards the signal to the running step, records `killed` for that step and `not_run` for the rest, writes `last-run.json` and exits non-zero.

**last-run.json and run_finished (RUN-03, RUN-04)**
- **D-204:** `last_success` advances whenever the run exits 0 for a healthy reason, that is, no hard failures, with only unescalated standing conditions allowed. It does not advance for `skipped_lock_held` or any failure. Staleness therefore means "no completed healthy cycle".
- **D-205:** The file lives at `<config root>/last-run.json`, a fixed path at the top level next to `artifacts/`, `runs/` and `reports/` (`/var/lib/vicmap-database/last-run.json` under the module). It is written atomically: a temp file in the same directory, fsync, rename, then fsync of the directory. Adoption and retention scans must ignore it and `standing.json`, as they already ignore plain top-level files.
- **D-206:** Only the latest run is kept. The journal (`run_finished`) is the history, and the per-run detail stays in the existing `reports/<ts>/` reports. There is no per-run scheduled.json.
- **D-207:** The file carries an integer `"schema_version": 1`. Readers (Phase 13) reject an unknown version and fail closed to a generic email. Additive fields may arrive without a bump. A test pins the field set. — **Reversibility:** costly — Phase 13 and external monitoring read this contract.
- **D-208:** `run_finished` carries the overall outcome, an outcome per step, the closed failure and standing codes, validated order IDs for standing and failed orders, counts and the report directory name. It never carries secrets, hosts, paths, URLs, senders, subjects or message IDs. It is added to the closed vocabulary in `evidence.py` with the usual pin edits in `tests/test_evidence.py`.
- **D-209:** `last-run.json` holds the same class of content as `run_finished`: closed codes, validated order IDs, counts, timestamps, the report directory name and `last_success`.

**Retention and CLI shape (RET-01..03, PKG-01)**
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

### Deferred Ideas (OUT OF SCOPE)
- REQUIREMENTS.md should gain RET-04 (runs/ retention, D-214) and its traceability row for Phase 11. Do this during planning or when the phase transitions.
- Per-condition escalation thresholds. A single `standing_escalation_days` was chosen.
- A per-run `scheduled.json` history file. Rejected for now; the journal is the history.
</user_constraints>

<phase_requirements>
## Phase Requirements

| ID | Description | Research Support |
|----|-------------|------------------|
| PKG-01 | `packages.default` runs every CLI outside the dev shell from any cwd with GDAL on PATH and `PROJ_DATA` incl. ICSM grid | Copy-and-wrap spike measured under `env -i` from `/` (section "Packaging, measured"); fileset-filtered `src`; wrapper list; `vicmap-python` probe wrapper for the smoke test |
| PKG-02 | Dev shell and package share one Python environment | Hoist `pythonEnv` and `projDataDir` into the flake `let`; devShell and wrappers reference the same derivation |
| RUN-01 | `run_scheduled` runs retention, batch, completion check, staging prune in order; later steps run after a failure | Step table as data; exact argv per step; runner seam; SIGTERM semantics |
| RUN-02 | Non-zero on hard failure; standing conditions and `batch_lock_held` follow a documented exit contract | Per-step classifier derived from real emitted events (tables below); standing state machine; exit table |
| RUN-03 | Atomic `last-run.json` with closed codes, validated order IDs, `last_success` | Proposed schema v1; atomic-write idiom already used in the repo; carry-forward rule for `last_success` |
| RUN-04 | One closed-vocabulary `run_finished` event | `SuccessEvent.run_finished` in `evidence.py`; closed sets; pin-edit inventory for `tests/test_evidence.py` |
| RET-01 | Keep last N superseded zips per order; strict name; exact contents; live zip never touched; lock; symlink-safe; dry run | `artifact_retention.py` design; on-disk shapes measured in the real `artifacts/` tree |
| RET-02 | Delete report dirs older than N days (default 90) | Strict timestamp parser (regex first, then round-trip); measured `strptime` leniency |
| RET-03 | Prune staging older than N days (default 14) in the scheduled run | Step argv `prune_staging.py --config C --older-than <N>d --yes`; `--older-than` grammar and bounds read from source |
| RET-04 (proposed, D-214) | `runs/` retention | Layout finding: timestamps are second-level dirs, `runs/<ORDER_ID>/<run_ts>/`, not top-level; adoption-evidence interaction flagged |
</phase_requirements>

## Project Constraints (from CLAUDE.md)

No `./CLAUDE.md` or `./.claude/CLAUDE.md` exists and there is no `.claude/skills/` or `.agents/skills/` directory [VERIFIED: `cat CLAUDE.md .claude/CLAUDE.md` returned nothing; `ls .claude/skills .agents/skills` returned nothing]. The binding constraints come from the operator's memory and PROJECT.md:

- **Never run `nix develop path:.`.** direnv already loads the dev shell; run `python` directly. `path:.` copied 11+ GB per call (the untracked `artifacts/` alone is 11 GB here) and crashed WSL twice. A plain `nix build .#default` on this git checkout uses the git-tracked file set only; the tracked tree is 9.2 MB [VERIFIED: `git ls-files | xargs du -ch | tail -1` gave `9.2M total`; `du -sh artifacts` gave `11G`]. Consumers must reference the flake as `github:`/`git+file:`, never `path:`.
- **Measure before framing options.** Numbers in this document were measured this session.
- **Differential oracle for decision logic.** The standing/hard/escalation classifier, the retention eligibility rules and the strict timestamp parser each need an independent oracle with mutants (same pattern as `tests/test_completion_differential.py`).
- **Closed-vocabulary output, no secrets/hosts/paths/URLs/senders/subjects/message IDs.** Never write that the O365 credential is scoped to one mailbox; it is read-only but tenant-wide.
- **Frontmatter and numbering hygiene** (memory): anchor VALIDATION.md edits to `^key:`; 999.x numbers must be checked for freedom.

## Summary

Phase 11 adds no pipeline logic. It adds (1) a `packages.default` that wraps every repo CLI, (2) a retention CLI, and (3) an orchestrator that runs four existing/new CLIs as subprocesses, classifies each by parsing the closed-vocabulary events they already print, aggregates an exit contract, and writes `last-run.json`, `standing.json` and one `run_finished` event. The packaging approach was spiked and measured: a `stdenvNoCC.mkDerivation` that copies the scripts and runs `makeWrapper ${pythonEnv}/bin/python --add-flags <script> --prefix PATH : gdal/bin --set PROJ_DATA <merged dir>` produced a wrapper that, run as `env -i` from `/`, resolved `pyogrio`, `pyproj`, `psycopg` and `O365`, found `ogrinfo` on PATH, set `PROJ_DATA` to a directory that contains the ICSM grid, and could re-spawn `sys.executable <sibling script>` with the same environment inherited [VERIFIED: spike built and run this session; output quoted in "Packaging, measured"].

The hard part is the classifier, and the code reading turned up several facts that the context decisions do not spell out and the planner must design around. The existing CLIs do **not** exit non-zero for every condition D-196 calls hard: `run_baseline` exits 0 for an order `held_for_review`, and for a `published` order whose reason is `batch_cleanup_failed`, so classification must come from the events, not the exit code (D-195 already says so, but the hard-failure side needs it too). `check_baseline` exits 1 for an expired order awaiting a zip because that order is `incomplete` with reason `waiting_for_zip`, action `supply_zip`. Conversely `run_baseline` exits 0 for a `waiting_for_zip` order. Every one of these is derivable from `batch_order_recorded`, `batch_run_finished`, `completion_order_checked`, `completion_check_finished` and stderr `failure` events.

Two premises in CONTEXT.md are factually off and should be corrected in the plan. First, D-214's "`runs/` directories whose names parse strictly as a run timestamp" does not match the on-disk layout: top-level `runs/` entries are order IDs and the timestamps are the second level, `runs/<ORDER_ID>/<run_ts>/`. Second, D-213 says `--config` is already required on every CLI; all ten existing CLIs actually default it to `Path("vicmap.toml")`, resolved against the cwd. `run_scheduled` and `prune_artifacts` should make it `required=True`; the existing ten should stay unchanged (Phase 12's wrapper always passes it).

**Primary recommendation:** Build in this order: config `[scheduled]` loader (and add `"scheduled"` to `_OPTIONAL_SECTIONS`, otherwise every existing loader rejects the new section), evidence vocabulary + pin edits, `artifact_retention.py` + `prune_artifacts.py`, `scheduled.py` + `run_scheduled.py` with pure classifier/standing/state functions each backed by an independent oracle, then flake packaging and the `env -i` smoke test last (new files must be `git add`-ed before `nix build` can see them).

## Architectural Responsibility Map

This is a single-host CLI/batch system with no browser, SSR or CDN tier. The tiers below are the ones that exist here.

| Capability | Primary Tier | Secondary Tier | Rationale |
|------------|-------------|----------------|-----------|
| Runtime environment (GDAL PATH, PROJ_DATA, Python deps) | Nix package wrappers (build time) | Phase 12 service unit | Baked into each wrapper so the service, an operator shell and `nix run` behave identically |
| Cycle orchestration, step order, exit contract | `vicmap_acquire/scheduled.py` (pure functions + injected runner) | `run_scheduled.py` (thin CLI) | Testable offline with a fake runner (D-193) |
| Per-step outcome classification | `scheduled.py` classifier (pure) | `evidence.py` closed sets | Decision logic gets an independent oracle |
| Cycle mutual exclusion | `.scheduled.lock` flock at config root (`runlock` idiom) | `.batch.lock` at `runs/` taken by each step | Two scheduled cycles never overlap; steps keep their own lock |
| Status contract for monitors/email | `last-run.json` (atomic, schema v1) | journal `run_finished` | File is state (staleness); journal is history |
| Standing-condition clocks | `standing.json` (atomic, validated) | none | No DDL needed; reset by deleting |
| Artifact/report/run retention | `vicmap_acquire/artifact_retention.py` + `prune_artifacts.py` | `.batch.lock` | Filesystem-only, no DB; deletion safety is local |
| Staging prune | existing `prune_staging.py` (DB, both locks) | `[scheduled] staging_retention_days` | Unchanged CLI; orchestrator supplies `--older-than` |

## Standard Stack

### Core
| Library | Version | Purpose | Why Standard |
|---------|---------|---------|--------------|
| Python stdlib only for new code (`subprocess`, `threading`, `signal`, `json`, `fcntl`, `os`, `tempfile`, `re`, `datetime`, `shutil`) | Python 3.14.7 [VERIFIED: `python --version` in the dev shell] | Orchestrator, retention, state files | Matches every existing module; `runlock.py` is explicitly stdlib-only |
| `unittest` (stdlib) | 3.14.7 | Test framework | The repo uses `unittest`; `pytest` is not installed [VERIFIED: `python -c "import pytest"` -> `ModuleNotFoundError`] |
| `pkgs.stdenvNoCC.mkDerivation` + `pkgs.makeWrapper` | nixpkgs rev `0ae2bc1419c3f345984c2629e72e7a631820fa4d` (the flake.lock pin) [VERIFIED: flake.lock node `nixpkgs`] | `packages.default` | Spike built and ran under `env -i` |
| `pkgs.python3.withPackages (...)` as one shared `pythonEnv` | python3 3.14.7 at that rev [VERIFIED: `nix eval ... python3.version` -> `3.14.7`] | Dev shell and wrappers share it (PKG-02) | Same derivation = same dependency set |
| `pkgs.lib.fileset` | in nixpkgs lib | Select only `*.py` + `vicmap_acquire/*.py` into `src` | Excludes `tests/`, `.planning/`, `__pycache__`, and anything untracked/large from the store copy [ASSUMED: standard nixpkgs lib API; not exercised in the spike, which used `src = ./src`] |

### Supporting
| Library | Version | Purpose | When to Use |
|---------|---------|---------|-------------|
| `ps.requests` | already present transitively via `python-o365` [VERIFIED: `python -I -c "import requests"` OK in the dev env] | Explicit dependency for `read_mailbox`/`download` which `import requests` | Optional hygiene (STACK.md recommends it); see Package Legitimacy Audit |

### Alternatives Considered
| Instead of | Could Use | Tradeoff |
|------------|-----------|----------|
| copy-and-wrap | `buildPythonApplication` | Needs a `pyproject.toml` and a restructure of 10+ top-level scripts that import each other by bare name (`import read_mailbox`, `import run_baseline`); no benefit this phase. Decision is Claude's discretion and STACK.md already recommends copy-and-wrap [CITED: .planning/research/STACK.md section 1] |
| Python orchestrator | `writeShellApplication` | Locked out by D-193 |
| `Popen` + reader threads | `subprocess.run(capture_output=True)` | `run` buffers everything and shows nothing in the journal until the step ends; a multi-hour batch needs live pass-through |

**Installation:** none (no new packages). Flake edit only.

**Version verification:** nixpkgs pin `0ae2bc1419c3f345984c2629e72e7a631820fa4d` evaluates `python3.version` as `3.14.7`; GDAL in the dev shell is 3.13.2 and `proj` 9.8.1 [VERIFIED: `ogrinfo` path `.../gdal-3.13.2/bin/ogrinfo`; pyproj data dir `.../proj-9.8.1/share/proj`].

## Package Legitimacy Audit

No new external package is installed by this phase. The one optional addition is making an already-present dependency explicit.

| Package | Registry | Age | Downloads | Source Repo | Verdict | Disposition |
|---------|----------|-----|-----------|-------------|---------|-------------|
| requests | PyPI (nixpkgs attribute `python3Packages.requests`) | long-established | unknown to the seam (`weeklyDownloads: null`) | github.com/psf/requests | SUS (reason `unknown-downloads` only) | Already present in the env as a propagated input of `python-o365`; **no new install**. Adding `ps.requests` is optional. If the planner adds it, insert a `checkpoint:human-verify` per the protocol. Same lookup-artifact class as the pyogrio/pyproj/psycopg flags the operator already waived. [VERIFIED: `gsd-tools query package-legitimacy check --ecosystem pypi requests` -> `SUS`, `unknown-downloads`] |

**Packages removed due to [SLOP] verdict:** none
**Packages flagged as suspicious [SUS]:** `requests` (optional addition only; planner may simply not add it)

## Architecture Patterns

### System Architecture Diagram

```
 systemd timer / operator
        |  vicmap-run-scheduled --config <root>/vicmap.toml   (wrapper: python + PATH(gdal) + PROJ_DATA)
        v
 run_scheduled.py  -> scheduled.run_cycle(config_path, runner, clock, environ, steps=STEPS)
        |
        |-- argparse (--config required) ; derive config_root = config.parent.resolve()
        |
        |-- acquire <root>/.scheduled.lock (NOFOLLOW|CLOEXEC|0600, no wait) --held--> outcome skipped_lock_held
        |-- probe  <root>/runs/.batch.lock (acquire+release)               --held--> outcome skipped_lock_held
        |        (both: no steps, last-run.json written, last_success NOT advanced, exit 0, one run_finished)
        |
        |-- preflight: load ALL config sections (+[scheduled]) ; check 5 env secrets present
        |        fail --> outcome preflight_failed, code config_invalid, no steps, exit 1, one run_finished
        |
        |-- read standing.json (validate)                       invalid --> hard code, steps still run (A4)
        |
        |-- for step in STEPS (data):   retention -> batch -> completion -> staging_prune
        |        runner(argv=[sys.executable, <script>.py, --config, C, ...step args])
        |          |-- child stdout/stderr lines -> echoed verbatim to our stdout/stderr (live journal)
        |          |                              -> parsed against the event allowlist (closed shapes only)
        |          |-- SIGTERM to us -> forwarded to child -> step=killed, rest=not_run
        |        classify(step, returncode, events) -> StepResult{outcome, codes, order_ids, standing[], counts, report_dir}
        |        (a failed step never stops the loop)
        |
        |-- advance standing.json (only observed-and-absent keys reset; escalate > standing_escalation_days)
        |-- aggregate: overall outcome + exit code (0 / 1 / 143)
        |-- write last-run.json atomically (carry forward prior last_success; advance only on healthy exit 0)
        |-- emit exactly one run_finished SuccessEvent on stdout
        v
   exit code  ---> systemd (Phase 12) ; last-run.json ---> external monitor / Phase 13 email
```

### Recommended Project Structure
```
run_scheduled.py                     # thin CLI: argparse, seams, SIGTERM install, main()
prune_artifacts.py                   # thin CLI mirroring prune_staging.py (dry run default, --yes)
vicmap_acquire/
  scheduled.py                       # STEPS table, runner protocol, classifier, aggregate, run_cycle
  scheduled_state.py                 # last-run.json + standing.json: schema, validate-on-read, atomic write
  artifact_retention.py              # pure planners + guarded deleters for superseded/reports/runs
  runlock.py                         # add keyword `lock_file_name=LOCK_FILE_NAME` (no behaviour change)
  config.py                          # ScheduledConfig + load_scheduled_config; add "scheduled" to _OPTIONAL_SECTIONS
  evidence.py                        # run_finished + retention events + closed sets (+ few ReasonCodes)
flake.nix                            # hoist pythonEnv/projDataDir; packages.default with wrappers
vicmap.toml                          # add documented [scheduled] defaults
tests/
  test_scheduled.py                  # fake-runner cycle tests
  test_scheduled_classify_differential.py   # independent oracle + mutants
  test_scheduled_state.py            # schema pin, atomicity, malformed-file refusal
  test_run_scheduled.py              # CLI: exit codes, SIGTERM, one run_finished, no leakage
  test_artifact_retention.py         # planners and deleters on tmp trees incl. symlinks
  test_artifact_retention_differential.py   # oracle for eligibility + strict timestamp parse
  test_prune_artifacts.py            # CLI dry-run/--yes, lock held
  test_scheduled_config.py           # [scheduled] loader
  test_packaged_smoke.py             # env -i smoke (see Validation Architecture)
```

### Pattern 1: Exact step table (data, one list) [D-191]
**What:** A tuple of frozen `Step(name, script, args)` records; `args` is a function of the loaded `ScheduledConfig`.
**Argv for each step** (`C` = the `--config` path exactly as given, passed unchanged to every step, D-213):

| Step name | Script | Args |
|-----------|--------|------|
| `retention` | `prune_artifacts.py` | `--config C --yes` |
| `batch` | `run_baseline.py` | `--config C` (no `--dry-run`, no `--inventory-only`; the drop folder is already inside the batch, see below) |
| `completion` | `check_baseline.py` | `--config C` |
| `staging_prune` | `prune_staging.py` | `--config C --older-than <staging_retention_days>d --yes` |

The batch includes the drop folder: `_run_recorded` calls `runtime.drop_folder(acknowledged)` once after the scan and before any order, and `ingest_zip.py --drop-folder` is **not** a separate step [VERIFIED: batch.py:1100-1102 `# D-154: the drop folder once, after the scan and before any order` / `drop = runtime.drop_folder(acknowledged)`]. `prune_staging`'s `--older-than` grammar is `([1-9][0-9]{0,5})([hd])` with bounds 1h..3650d, so `staging_retention_days` must be bounded 1..3650 [VERIFIED: prune_staging.py:53-55 `_OLDER_THAN = re.compile(r"([1-9][0-9]{0,5})([hd])")`, `_MIN_OLDER_THAN = timedelta(hours=1)`, `_MAX_OLDER_THAN = timedelta(days=3650)`].

Scripts are located as siblings of `scheduled.py`'s parent: `Path(__file__).resolve().parent.parent / "<script>.py"` and launched as `[sys.executable, script, ...]`. Measured: under the package wrapper at `env -i`, a child started with `sys.executable <sibling script>` imported `pyogrio`, `psycopg` and `O365`, saw `ogrinfo` and `PROJ_DATA`, and inherited the cwd [VERIFIED: spike output `{"child_ok": true, "ogrinfo": ".../gdal-3.13.2/bin/ogrinfo", "proj": ".../proj-data-with-icsm-grid", "cwd": "/"}`]. Do not shell out to `vicmap-run-baseline` by name: it would need the wrapper dir on PATH.

### Pattern 2: Injected runner with live pass-through
**What:** `runner(argv) -> StepRun` where a `StepRun` has `terminate()`, `wait() -> StepResultRaw(returncode, events)`. The production runner uses `subprocess.Popen(argv, stdout=PIPE, stderr=PIPE, text=True, errors="replace")` and two daemon threads that read line by line, **echo each line verbatim** to our own stdout/stderr (so journald sees the step's events live, as it does today), and parse only lines that are JSON objects with an `event` key into the allowlist. Retain only allowlisted event shapes (bounded memory); ignore the rest (download/staging progress). A fake runner returns canned lines + returncode so the whole cycle is testable offline (D-193).
**Why threads, not `communicate()`:** a baseline run takes hours (PITFALLS: "first baseline is about 28 GB") and `communicate()` would show nothing until exit [CITED: .planning/research/PITFALLS.md line 79]. Keep the child in our process group (default) so a terminal Ctrl-C and systemd's cgroup SIGTERM reach it too; still forward SIGTERM explicitly (KillMode may send it only to the main process).

### Pattern 3: Pure, independently-testable decision functions
Three pure functions carry all decision logic; everything else is I/O glue:
1. `classify_step(step_name, returncode, events) -> StepOutcome` (outcome, hard codes, standing keys, failed/standing order IDs, counts, report directory).
2. `advance_standing(previous, observed, *, now, escalation_days) -> (new_state, escalated_keys)`.
3. `aggregate(step_outcomes, standing_state_error, lock_skip) -> (overall_outcome, exit_code, advance_last_success)`.

### Pattern 4: Atomic JSON write (reuse the repo idiom)
Same-directory `tempfile.NamedTemporaryFile` -> `write` -> `flush` -> `os.fsync` -> `os.replace` -> fsync the directory, serialising with `sort_keys=True, separators=(",", ":")` and refusing non-ASCII. This is exactly `report.write_inventory_report`'s idiom [VERIFIED: report.py:317-372 read; lines 350-364 `NamedTemporaryFile(... dir=run_directory, prefix=".inventory.", suffix=".json.tmp", delete=False)`, `handle.flush()`, `os.fsync(handle.fileno())`, `os.replace(temp_path, report_path)`, `_fsync_directory(run_directory)`]. Each module keeps its own `_fsync_directory` copy by convention (`download.py:216`, `manifest.py:182`, `report.py:291`, `publish.py:1968`); add one more private copy rather than a cross-import.

### Pattern 5: Lock reuse
`.scheduled.lock` is a second flock with the same idioms. Parameterise `runlock.acquire_run_lock(run_root, *, lock_file_name=LOCK_FILE_NAME)` rather than copy the 40 lines. [VERIFIED: runlock.py:32 `LOCK_FILE_NAME = ".batch.lock"`; the function opens `run_root / LOCK_FILE_NAME` with `os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600` and retries `_FLOCK_ATTEMPTS = 5` on EINTR.] Lock placement: `.scheduled.lock` at the config root; `.batch.lock` is at `runs/.batch.lock` (the run root), not the config root. "Probe `.batch.lock`" = acquire then immediately close.

### Anti-Patterns to Avoid
- **Deriving the verdict from exit codes.** `run_baseline` returns 0 for `held_for_review` and for a published-with-cleanup-failure order; `check_baseline` returns 1 for a standing order. Parse events.
- **Echoing child text into `last-run.json`/`run_finished`.** Only closed-set values and regex-validated IDs may be copied across. The child `database_identity` event carries `host` and `port`; it is passed through to the journal by the echo (existing behaviour) but must never be parsed into state.
- **`shutil.rmtree` on a `superseded-*` directory.** Contents are verified exact (two regular files), so unlink those two names and `rmdir`; any extra entry means anomaly, not delete.
- **Resetting standing clocks when a step produced no observation.** See Pitfall 4.
- **`datetime.strptime` as the strictness gate.** See Pitfall 2.

## Don't Hand-Roll

| Problem | Don't Build | Use Instead | Why |
|---------|-------------|-------------|-----|
| flock lock file | a new lock module | `runlock.acquire_run_lock` + one keyword param | Idioms already reviewed: NOFOLLOW, CLOEXEC, 0600, EINTR retry, no stale cleanup, typed errors with no path text |
| Atomic file write | ad-hoc `open(...,"w")` | the NamedTemporaryFile/fsync/replace/dir-fsync idiom in `report.py:317-372` | Crash-safe; no partial `last-run.json` |
| Event rendering/validation | `print(json.dumps(...))` | `evidence.SuccessEvent` classmethods + `render_success` (`sort_keys`, compact separators) | One closed vocabulary, validated constructors, existing no-leak tests |
| Report-directory timestamp | `strftime` in a new place | `report.report_directory_name` (`%Y%m%dT%H%M%S%fZ`) | The retention parser must **invert** it exactly (CONTEXT code_context) |
| Run-folder timestamp/order-ID regexes | new regexes | `batch_local._RUN_TS = [0-9]{8}T[0-9]{6}Z`, `_ORDER_ID = [A-Za-z0-9]+` (or expose public aliases) | Same shape the extractor writes (`runs/<ORDER_ID>/<run_ts>`) |
| Real-directory/symlink-safe checks | `os.path.isdir` | `lstat`+`S_ISDIR` as in `batch_local._real_directory`, `shutil.rmtree` for run dirs as in `clean_run_directory` | `isdir` follows symlinks; rmtree on Linux is fd-based and symlink-attack resistant (precedent: batch_local.py:263-300) |
| Config loading | re-parse TOML in the orchestrator | the existing loaders + `load_scheduled_config` | Preflight must run exactly what the children run, or it drifts |
| Differential testing | hand-written expectations only | the independent-oracle pattern of `tests/test_completion_differential.py` | Project rule; hand tests share the code's blind spot |

**Key insight:** every dangerous operation here (deleting files, deciding "this is only a standing condition") has already been given a pattern in this repo. The risk is not missing a library; it is writing a second, slightly different version of a validated idiom.

## Runtime State Inventory

Not a rename/refactor phase. Omitted. (One adjacent note: `runs/<ORDER_ID>/<run_ts>/manifest.json` is read by `adopt_tables.py` as adoption evidence, so run-directory retention removes that evidence for old runs; see Open Question 2.)

## Findings the Planner Must Design Around

### F1. What each step actually emits and returns (read in source)

**`run_baseline.py` (batch, real run).**
- stdout success events: `batch_order_recorded` (`order_id`, `planned_action`, `status`, optional `reason`), one closing `batch_run_finished` (`report_directory`, `report_file`, `result` in `{completed, completed_with_failures}`, `order_count`, eight `*_count` fields summing to `order_count`), plus drop-folder events `operator_zip_ingested`, `zip_drop_file_ignored`, `zip_drop_folder_processed`, plus progress/other events (`download_progress`, `staging_progress`, `publication_resumed`, `candidate_selected`, `download_target`, `artifact_finalized`, `artifact_verified`, `archive_extracted`, `manifest_completed`, `database_identity`, `staging_table_loaded`, `staging_layer_validated`, `publication_summary`) [VERIFIED: evidence.py event-name grep and constructors read at 1375-1565].
- Closed status set `_BATCH_ORDER_STATUSES`: `published, recognised, skipped_published, failed, skipped_disk_space, waiting_for_zip, held_for_review, not_processed` [VERIFIED: evidence.py:676-685].
- Exit code: `batch_plan.exit_code` returns 1 only for `_FAILURE_STATUSES = frozenset({OrderRunStatus.FAILED, OrderRunStatus.SKIPPED_DISK_SPACE})` or a drop-folder failure [VERIFIED: batch_plan.py:77 and 428-442]. `_run_recorded` additionally forces 1 when a success line could not be rendered, a `db_audit_record_failed` outcome occurred, or the report data could not be read (`if forced_failure or data.failed: code = 1`) [VERIFIED: batch.py:1201-1202]. **So `held_for_review` and `waiting_for_zip` exit 0.**
- `published` orders can carry `reason = batch_cleanup_failed` with a stderr `failure` line and exit 0 [VERIFIED: batch.py:595-598 `cleanup_failure = SafeFailure(ReasonCode.BATCH_CLEANUP_FAILED, order_id=order_id)` ... `status=OrderRunStatus.PUBLISHED`].
- A held lock: `RunFailure(BATCH_LOCK_HELD)` -> one stderr `failure` line, exit 1, no `batch_run_finished`.
- SIGTERM: `_sigterm_as_exit` raises `SystemExit(143)` for the run's duration so the ledger records `interrupted` [VERIFIED: batch.py:964-965 `def _raise_terminated(signum, frame): raise SystemExit(143)`].

**`check_baseline.py`.**
- stdout: one `completion_order_checked` per in-scope order (`order_id`, `scan_status`, `completion`, `reason`, `table_count`, `readable_count`, `action`, `notes`), then `completion_check_finished` (`report_directory`, `report_file`, `result` in `{complete, incomplete}`, `order_count`, `complete_count`, `incomplete_count`, `informational_count`, `untrusted_reference_count`, `unclassified_mail_count`, `scan_action`) [VERIFIED: evidence.py:1645-1756].
- Exit 1 when there are no verdicts, when any order is incomplete, or when `unclassified_mail_count > 0` [VERIFIED: completion.py:490-492 `if not verdicts or unrecognised_subject > 0: return 1` / `return 0 if all(v.completion is Completion.COMPLETE for v in verdicts) else 1`].
- An order awaiting a zip is `completion=incomplete`, `reason=waiting_for_zip`, `action=supply_zip` [VERIFIED: completion.py:60, 83, 320-321 `if status is OrderRunStatus.WAITING_FOR_ZIP: return CompletionReason.WAITING_FOR_ZIP, CompletionAction.SUPPLY_ZIP`]. WR-01 mail shows as `unclassified_mail_count > 0` with `scan_action = review_unclassified_mail`; a `complete` order set can still exit 1 for that alone.
- Lock held: `CompletionFailure("batch_lock_held")` -> stderr failure, exit 1, no report.

**`prune_staging.py`** (`--yes`): stdout `staging_table_reviewed` lines + `staging_prune_finished`; exit 1 on any `_PruneStopped`/`AcquisitionFailure`/unexpected error; `batch_lock_held` / `batch_lock_unavailable` / `db_connection_failed` on stderr [VERIFIED: prune_staging.py:100-258 read]. It takes `.batch.lock` then the DB lock; `.scheduled.lock` is a different file, so no self-deadlock.

### F2. Proposed classification tables (the oracle's specification)

`C` = classified from events only; `rc` = child return code; `fin` = the step's closing event was seen.

**batch**
| Observation | Step outcome | Codes / IDs |
|-------------|--------------|-------------|
| `fin` (result `completed`), rc 0, all order records in `{published, recognised, skipped_published, not_processed}` | `ok` | counts |
| same, plus records `status=waiting_for_zip` with `reason=awaiting_operator_zip` | `standing` (if nothing hard) | standing `awaiting_operator_zip` + order_id |
| any record `status=held_for_review` | `failed` | code `held_for_review` + order_id (D-196: stays hard) |
| any record `status in {failed, skipped_disk_space}` | `failed` | code from the record's `reason` if it is a ReasonCode value, else `step_failed`; order_id |
| any stderr `failure` event, even at rc 0 (e.g. `batch_cleanup_failed`) | `failed` | its `reason` if in `ReasonCode` values; order_id if present |
| rc != 0 and the **only** failure event is `batch_lock_held` and no `fin` | `skipped` (lock) | code `batch_lock_held` (see Open Question 1) |
| rc != 0 (anything else), or rc 0 with no `fin`, or an unparseable/unknown event/code | `failed` | `step_output_unrecognised` or the known code; fail closed |
| rc < 0 or rc == 143 and a SIGTERM was forwarded | `killed` | `step_killed` |

**completion**
| Observation | Step outcome | Codes / IDs |
|-------------|--------------|-------------|
| `fin.result=complete`, rc 0 | `ok` | counts |
| rc 1, `fin` present, every `completion=incomplete` order has `reason=waiting_for_zip` AND `action=supply_zip` AND `scan_status=expired`, `order_count >= 1`, `incomplete_count == number of such orders` | `standing` | standing `awaiting_operator_zip` per order; plus `unclassified_mail` if `unclassified_mail_count > 0` |
| rc 1, `fin` present, `incomplete_count == 0`, `order_count >= 1`, `unclassified_mail_count > 0` | `standing` | standing `unclassified_mail` (scan-level key) |
| any other incomplete order (any other reason) | `failed` | code `completion_incomplete` + order_id (closed reason value may be carried) |
| `order_count == 0` | `failed` | `completion_no_orders` (a blind scan is not a standing condition; mirrors D-189) |
| rc 1 with only `batch_lock_held` and no `fin` | `skipped` | as batch |
| anything unrecognised | `failed` | `step_output_unrecognised` |

**retention / staging_prune**: rc 0 + closing event (`artifact_retention_finished` / `staging_prune_finished`) and no failure event -> `ok`; a `failure` event -> `failed` with its code; `batch_lock_held` only -> `skipped`; unrecognised -> `failed`. Amended 2026-12-07 (G-11-2b, review WR-02): the closing event must also carry the mode and policy the cycle requested: retention mode `delete` with `keep_superseded`, `report_retention_days` and `run_retention_days` equal to the loaded `[scheduled]` values; staging_prune mode `drop` with `older_than_seconds` equal to `staging_retention_days` times 86400. Any other value is `failed` with `step_output_unrecognised` (no new reason code); the values are declared beside the argv in the `STEPS` row (`Step.closing`) and `classify_step` refuses to classify these two steps without them.

The same (condition, order_id) seen by both batch and completion is **one** standing entry.

### F3. Exit contract (proposal, to be documented in the module docstring and a test table)

| Overall outcome | When | Exit | `last_success` |
|-----------------|------|------|----------------|
| `completed` | every step `ok` | 0 | advances |
| `completed_with_standing_actions` | no hard failure; at least one unescalated standing condition | 0 | advances (D-204) |
| `skipped_lock_held` | `.scheduled.lock` or `.batch.lock` held at start (D-200); also any step `skipped` mid-cycle (A2) | 0 | **does not** advance |
| `failed` | any step `failed`, a retention anomaly, an escalated standing condition, or invalid `standing.json` | 1 | does not advance |
| `preflight_failed` | config/secrets preflight failed (D-202) | 1 | does not advance |
| `killed` | SIGTERM forwarded (D-203) | 143 | does not advance |
| (argparse usage error) | missing `--config` | 2 (argparse default) | n/a, nothing is written |

### F4. Standing-condition state machine (D-197..D-199)
- `standing.json`: `{"schema_version": 1, "conditions": [{"code": "awaiting_operator_zip", "key": "<ORDER_ID>", "first_seen": "<UTC iso>"}, {"code": "unclassified_mail", "key": "scan", ...}]}`. Validate on read: exact key sets, `code` in the closed standing set, `key` matches the order-ID regex (or the literal scan key for `unclassified_mail`), `first_seen` a UTC timestamp not after `now` by more than a small skew (treat a future time as age 0, do not crash), no duplicates, bounded entry count.
- Per run: for each observed standing key not in state -> add with `first_seen = now`; for each observed key in state -> keep `first_seen`; escalate when `now - first_seen > escalation_days` (strictly greater, "more than 14 days"). **Reset (remove) a key only when the step that can observe that condition completed with its closing event and did not list it** (batch or completion for `awaiting_operator_zip`; completion only for `unclassified_mail`). A step that failed, was skipped, killed or not run observes nothing, so its keys are carried over unchanged.
- An escalated condition is a hard failure with closed code `standing_action_escalated` plus the order ID; it keeps appearing every run until resolved.

### F5. Packaging, measured

Spike (scratch, not in the repo): a `stdenvNoCC.mkDerivation` with `nativeBuildInputs = [ pkgs.makeWrapper ]` that copied a probe script to `$out/lib/vicmap-database/` and ran
`makeWrapper ${pythonEnv}/bin/python $out/bin/vicmap-probe --add-flags $out/lib/vicmap-database/probe.py --prefix PATH : ${pkgs.lib.makeBinPath [ pkgs.gdal ]} --set PROJ_DATA ${projData}`.
Run as `cd /; env -i $P/bin/vicmap-probe --config x`, exit 0, output:
`{"exe": ".../python3-3.14.7-env/bin/python", "ogrinfo": "/nix/store/1s8y110s9kac2v59vsin6q1i7g18zsnl-gdal-3.13.2/bin/ogrinfo", "proj_data": "/nix/store/iswg25yi6hq7lajk5rl7vfmpjlv847x1-h2n8lwflgxmx8hrap6ziy6a3cin5ynl1-proj-data-with-icsm-grid", "grid_present": true, ... "argv": ["--config", "x"]}` with `import pyogrio, pyproj, psycopg, O365` succeeding [VERIFIED: run this session]. The generated wrapper is a bash script that exports `PATH` with the gdal bin prefixed and `PROJ_DATA`, then `exec`s the python env with the script and `"$@"` [VERIFIED: wrapper text read]. A child spawned with `sys.executable` from inside it inherited all of that [VERIFIED: see Pattern 1].

Caveat on proof strength: `Transformer.from_crs("EPSG:3111","EPSG:7899", only_best=True)` also succeeds **without** `PROJ_DATA` (it picked the non-grid "GDA94 to GDA2020 (1)" operation), so a pyproj call does not discriminate; do not use it as the smoke assertion [VERIFIED: negative control run this session]. Assert instead that `PROJ_DATA` names a directory containing both `proj.db` and `au_icsm_GDA94_GDA2020_conformal_and_distortion.tif`, and that `ogrinfo --version` runs, both from inside the wrapped environment.

Flake changes: hoist `python-o365`, `projDataDir` and a new `pythonEnv = pkgs.python3.withPackages (ps: [ python-o365 ps.html5lib ps.pyogrio ps.pyproj ps.psycopg ])` (optionally `ps.requests`) into the `let`; `devShells.default` uses `pythonEnv` and keeps `gdal`, `postgresql`, `git`, `buildOpnix`; `packages.default` wraps one binary per CLI named `vicmap-` + script name with `_` -> `-` (D-212). The ten existing root scripts plus the two new ones are `adopt_tables check_baseline discover_order ingest_zip prune_artifacts prune_staging publish_order read_mailbox run_baseline run_scheduled show_audit stage_order`; the package directory `vicmap_acquire/` must be copied too, and `read_mailbox.py` must be in the copy because `prune_staging`, `batch` and `completion_runtime` import it by bare name [VERIFIED: `git ls-files` listing; imports read in prune_staging.py:44 `import read_mailbox`, batch.py `import run_baseline`]. `systems` includes darwin; `packages.default` for all systems is fine (nothing here is Linux-only except `fcntl`-based locking, which also exists on macOS).

New files are invisible to a git-flake `nix build` until `git add` (a git flake copies tracked files only). Plan the packaging task after the new modules are staged.

### F6. Real-tree measurements for retention (this machine, 2026-12-04)

- `artifacts/`: 20 `superseded-*` dirs, all matching `superseded-[0-9]{8}T[0-9]{12}Z`, each containing exactly `Order_<ID>.zip` + `Order_<ID>.provenance.json`; only one order has more than one superseded dir and none has more than 2, so a default dry run would delete **0** of them today. There is also an operator-made non-`superseded-` directory `regression/` (it holds `OK0VUZ-20260909`) which retention must **ignore**, not treat as an anomaly [VERIFIED: Python scan of the real tree this session].
- `reports/`: 23 dirs, all matching the microsecond shape; none older than 90 days.
- `runs/`: 28 order directories (+ the plain file `.batch.lock`), 93 run directories, all matching `[0-9]{8}T[0-9]{6}Z`, oldest `20261123T035401Z` (11 days old on 2026-12-04), so **0** are older than 14 days today. `batch_local.leftover_run_directories` reports 3 leftover `run`-kind dirs totalling 1.649 GB (CONTEXT says "about 5 GB" which may describe the production host; here `runs/` is 1.6 GB in total) [VERIFIED: Python scan + `du -sh runs` -> `1.6G`; `leftover_run_directories(Path('runs'))` -> `3 1.649...`].
- Superseded naming is `superseded-` + `report_directory_name(supplied_at)` (microsecond), one order per directory because the timestamp is exclusive per archive [VERIFIED: operator_zip.py:382-384 `return artifacts_dir / f"superseded-{report_directory_name(supplied_at)}"`, and the zip/sidecar names at operator_zip.py:400-401 `f"Order_{order_id}.zip"`, `f"Order_{order_id}{PROVENANCE_SIDECAR_SUFFIX}"`; `PROVENANCE_SIDECAR_SUFFIX = ".provenance.json"` at download.py:29]. The batch's download path archives through the same `archive_existing_pair`, so both writers produce this shape [VERIFIED: operator_zip.py:460-461 `archive_existing_pair` docstring "public for its second caller, D-161's download"].
- A crash can leave a superseded dir with only one of the two files ("and/or": `_archive_existing` docstring). Under D-215 that is an anomaly and is never deleted, and it will fail the retention step on every run until the operator tidies it. This is by design but worth a documented operator note.

## Common Pitfalls

### Pitfall 1: `[scheduled]` breaks every existing config loader
**What goes wrong:** adding a `[scheduled]` table to `vicmap.toml` makes `load_config` raise `config_invalid` for all ten CLIs.
**Why:** `load_config` requires `set(raw) - _OPTIONAL_SECTIONS == {mailbox, download, extraction, discovery, database}` and `_OPTIONAL_SECTIONS = frozenset({"inventory", "operator_zips", "batch"})` [VERIFIED: config.py:57 and 372-380]. Measured: the repo `vicmap.toml` plus a `[scheduled]` table -> `config_invalid` [VERIFIED: run this session].
**How to avoid:** add `"scheduled"` to `_OPTIONAL_SECTIONS` in the same commit that adds the section to `vicmap.toml`; add a test that every existing loader still loads a file containing `[scheduled]`.
**Warning signs:** `config_invalid` from `check_baseline`/`run_baseline` right after the config edit.

### Pitfall 2: `strptime` is not a strict parser
**What goes wrong:** `datetime.strptime("2026112T041025612568Z", "%Y%m%dT%H%M%S%fZ")` returns 2026-11-02, and `"20261123T0410256Z"` parses with a 6-digit-padded fraction; a "parse then compare" gate would delete or keep the wrong directory [VERIFIED: run this session, both lines parsed without error].
**How to avoid:** regex first (`superseded-[0-9]{8}T[0-9]{12}Z`, `[0-9]{8}T[0-9]{12}Z`, `[0-9]{8}T[0-9]{6}Z`), then `strptime`, then require `report_directory_name(parsed) == name` (round-trip). That also rejects impossible dates. A name dated in the future is never "older than N days": keep it (and it is not an anomaly unless operator wants one).
**Warning signs:** a differential oracle with a hand-rolled `datetime(year, month, ...)` parse disagrees on malformed names; make the fuzz generator produce them.

### Pitfall 3: `runs/` retention targets the wrong level
**What goes wrong:** applying D-214's strict timestamp rule to top-level `runs/` entries matches nothing (they are order IDs) and silently deletes nothing, or worse, a naive implementation treats every order-ID directory as an anomaly and fails every run.
**How to avoid:** iterate `runs/<ORDER_ID>/<name>`: order dir must be a real directory matching the order-ID regex (otherwise ignore plain files like `.batch.lock`; a non-matching *directory* is an anomaly per D-215), run dir name must match `_RUN_TS` and be a real directory and older than `run_retention_days`; `.tmp-<ts>` directories are extraction leftovers (see Open Question 2). Then remove the run dir with `shutil.rmtree`, and leave the (possibly now empty) order dir.
**Warning signs:** dry run lists nothing despite old run dirs.

### Pitfall 4: Resetting standing clocks on a failed observation
**What goes wrong:** if the batch fails with `graph_auth_failed` for a week, no step lists the standing orders; a naive "absent means resolved" reset wipes `standing.json`, the 14-day escalation never fires, and the operator is never told.
**How to avoid:** only reset keys that a completed observing step (see F4) did not list. Test with a scenario: standing for 20 days, then three failed runs, then a clean run still listing it -> escalated, not reset.

### Pitfall 5: Existing CLIs default `--config` to the cwd
**What goes wrong:** D-213 states `--config` is required "as on every existing CLI". All ten define `parser.add_argument("--config", type=Path, default=Path("vicmap.toml"))` [VERIFIED: grep of `"--config"` across the root scripts: read_mailbox.py:696, prune_staging.py:91, adopt_tables.py:269, check_baseline.py:71, run_baseline.py:178, publish_order.py:190, show_audit.py:67, ingest_zip.py:160, discover_order.py:238, stage_order.py:131]. Run from the wrong directory a packaged CLI would read some other `vicmap.toml`.
**How to avoid:** `required=True` on `run_scheduled` and `prune_artifacts`; always pass `--config` to children; leave the ten alone (changing them is out of scope and Phase 12's `vicmap-database` wrapper supplies it).

### Pitfall 6: SIGTERM lands in different shapes
**What goes wrong:** the batch converts SIGTERM to `SystemExit(143)` (returncode 143), but `check_baseline`, `prune_staging` and `prune_artifacts` have no handler, so the child dies by signal (`returncode == -15`). Under systemd's default cgroup kill the children also get SIGTERM directly, before or after we forward.
**How to avoid:** treat `rc < 0` or `rc == 143` as `killed` only when our SIGTERM flag is set; a negative return code without our flag (OOM `-9`, external kill) is `failed` with `step_killed`. Install the handler on the main thread only; forward with `proc.terminate()`; after the child exits, mark remaining steps `not_run`, write both files, emit `run_finished`, exit 143. Test the handler in-process with `os.kill(os.getpid(), signal.SIGTERM)` fired from the fake runner.

### Pitfall 7: Generated files leaking into scans
**What goes wrong:** retention or adoption scans trip over `last-run.json`, `standing.json`, `.scheduled.lock` at the config root.
**How to avoid:** retention scans only `artifacts/`, `runs/`, `reports/`, never the root. `adopt_tables` scans `runs/` only, and `batch_local.leftover_run_directories` skips non-directories [VERIFIED: adoption.py:255-300 reads `run_root`; batch_local.py:364-403 skips non-order directories]. Add a test that places the three files at the root and confirms no scan reports them.

### Pitfall 8: Reason-code pin churn
**What goes wrong:** every new `ReasonCode` changes literal totals asserted in six older test classes (`93` reasons, `24` stages) plus the big `expected` dict in `test_evidence.py`.
**How to avoid:** minimise `ReasonCode` additions (retention anomaly/delete failure only, 2-3 codes, reuse `Stage.BATCH` as `completion_report_write_failed` does) and keep orchestrator-only codes (`skipped_lock_held`, `standing_action_escalated`, `step_*`, outcomes) in new closed `frozenset`s in `evidence.py` rather than `ReasonCode`. Edit every pin in one task [VERIFIED: test_evidence.py asserts `93` and `24` at lines 1859/1860, 1947/1948, 2109/2110, 2597/2598, 2878/2879, 3338/3339; the `expected` dict ends at line 339].

### Pitfall 9: Child stdout is data, not text to trust
Child lines may be huge or non-JSON (a Python traceback if a module import fails). Cap line length before `json.loads`, treat non-JSON lines as unrecognised noise (echo them, do not parse), and make `rc != 0` with no recognised event a hard failure with a closed code. Decode with `errors="replace"`.

### Pitfall 10: Two writers racing on `last-run.json`
A cycle that stands down because `.scheduled.lock` is held writes `skipped_lock_held` while the holder is mid-run; the holder writes later and wins. The reverse (loser writes after the holder finishes) cannot happen because the loser's write happens right after its failed lock attempt. Accept it, and note it in the code comment. The loser must read the prior `last_success` and carry it forward.

Superseded 2026-12-07 (G-11-2a, review WR-01): the acceptance covered only the interleaving where the loser writes first. The reverse happens: the holder may have written and not yet released the lock, and during a long holder run (no per-step timeout, D-203) the loser's exit-0 record hides a prior failure; the loser's stale `last_success` read can also roll back the holder's. Resolution: a process that fails to take `.scheduled.lock` reads and writes no state file.

## Code Examples

### Strict timestamp parse (inverts `report_directory_name`)
```python
# Source: pattern for D-215/RET-02; report_directory_name verified at report.py:54-57:
#   return reference_time.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
import re
from datetime import datetime, timezone

_REPORT_NAME = re.compile(r"[0-9]{8}T[0-9]{12}Z")
_SUPERSEDED_NAME = re.compile(r"superseded-([0-9]{8}T[0-9]{12}Z)")
_RUN_TS = re.compile(r"[0-9]{8}T[0-9]{6}Z")  # same literal as batch_local.py:50

def parse_report_name(name: str) -> datetime | None:
    if _REPORT_NAME.fullmatch(name) is None:
        return None
    try:
        parsed = datetime.strptime(name, "%Y%m%dT%H%M%S%fZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return None
    # round trip: rejects anything strptime was lenient about
    return parsed if parsed.strftime("%Y%m%dT%H%M%S%fZ") == name else None
```

### Superseded eligibility (never through a symlink, exact contents)
```python
# Source: shapes verified in operator_zip.py:382-401 and download.py:29
import os, re, stat

_ORDER = re.compile(r"[A-Za-z0-9]+")

def superseded_contents(parent_fd: int, dirname: str):
    """Return the order ID when the directory holds exactly the expected pair
    of regular files, else None (an anomaly; never delete)."""
    try:
        dfd = os.open(dirname, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent_fd)
    except OSError:
        return None
    try:
        names = sorted(os.listdir(dfd))
        if len(names) != 2:
            return None
        zips = [n for n in names if n.endswith(".zip")]
        if len(zips) != 1 or not zips[0].startswith("Order_"):
            return None
        order_id = zips[0][len("Order_"):-len(".zip")]
        if _ORDER.fullmatch(order_id) is None:
            return None
        if names != sorted([f"Order_{order_id}.zip", f"Order_{order_id}.provenance.json"]):
            return None
        for n in names:
            if not stat.S_ISREG(os.stat(n, dir_fd=dfd, follow_symlinks=False).st_mode):
                return None
        return order_id
    finally:
        os.close(dfd)
```
Deletion then unlinks the two names with `os.unlink(name, dir_fd=dfd)` and `os.rmdir(dirname, dir_fd=parent_fd)`. Keep the N newest per order by **parsed** timestamp; never consider top-level `Order_*.zip`/`.provenance.json` files or non-`superseded-` names (e.g. `regression/`).

### Wrapper derivation (shape proven in the spike)
```nix
# Source: spike built and run this session; PKG-02 wiring is the planner's edit
let
  pythonEnv = pkgs.python3.withPackages (ps: [ python-o365 ps.html5lib ps.pyogrio ps.pyproj ps.psycopg ]);
  clis = [ "adopt_tables" "check_baseline" "discover_order" "ingest_zip" "prune_artifacts"
           "prune_staging" "publish_order" "read_mailbox" "run_baseline" "run_scheduled"
           "show_audit" "stage_order" ];
in pkgs.stdenvNoCC.mkDerivation {
  pname = "vicmap-database"; version = "0.3";
  src = pkgs.lib.fileset.toSource {
    root = ./.;
    fileset = pkgs.lib.fileset.unions [
      (pkgs.lib.fileset.fileFilter (f: f.hasExt "py") ./vicmap_acquire)
      (pkgs.lib.fileset.unions (map (n: ./. + "/${n}.py") clis))
    ];
  };
  nativeBuildInputs = [ pkgs.makeWrapper ];
  dontBuild = true;
  installPhase = ''
    mkdir -p $out/lib/vicmap-database $out/bin
    cp -r . $out/lib/vicmap-database/
    for s in ${pkgs.lib.concatStringsSep " " clis}; do
      makeWrapper ${pythonEnv}/bin/python $out/bin/vicmap-''${s//_/-} \
        --add-flags $out/lib/vicmap-database/$s.py \
        --prefix PATH : ${pkgs.lib.makeBinPath [ pkgs.gdal ]} \
        --set PROJ_DATA ${projDataDir} \
        --set PYTHONDONTWRITEBYTECODE 1
    done
    makeWrapper ${pythonEnv}/bin/python $out/bin/vicmap-python \
      --prefix PATH : ${pkgs.lib.makeBinPath [ pkgs.gdal ]} --set PROJ_DATA ${projDataDir}
  '';
}
```
`vicmap-python` is an optional smoke-test hook (a wrapped interpreter with the same environment, no script) that lets the test assert PATH/`PROJ_DATA` behaviourally under `env -i`.

### Atomic state write skeleton
```python
# Source: idiom verified at report.py:350-364
import json, os, tempfile
def write_json_atomic(directory, name, payload) -> None:
    text = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    if not text.isascii():
        raise ValueError("state is not pure ASCII")
    temp = None
    try:
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=directory,
                                         prefix=f".{name}.", suffix=".tmp", delete=False) as h:
            temp = h.name
            h.write(text + "\n"); h.flush(); os.fsync(h.fileno())
        os.replace(temp, os.path.join(directory, name)); temp = None
        fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
        try: os.fsync(fd)
        finally: os.close(fd)
    finally:
        if temp is not None:
            try: os.unlink(temp)
            except OSError: pass
```

### Proposed `last-run.json` v1 layout (planner may rename within D-204..D-209)
```json
{
  "schema_version": 1,
  "outcome": "completed|completed_with_standing_actions|failed|skipped_lock_held|preflight_failed|killed",
  "exit_code": 0,
  "started_at": "2026-12-04T01:00:00.000000+00:00",
  "finished_at": "2026-12-04T01:42:11.000000+00:00",
  "last_success": "2026-12-04T01:42:11.000000+00:00",
  "report_directory": "20261204T010003112233Z",
  "steps": [
    {"step": "retention", "outcome": "ok", "failure_codes": [], "order_ids": [], "counts": {}},
    {"step": "batch", "outcome": "standing", "failure_codes": [], "order_ids": ["ABC123"], "report_directory": "20261204T0100..."}
  ],
  "standing_actions": [{"code": "awaiting_operator_zip", "order_id": "ABC123", "first_seen": "2026-12-01T01:00:03.000000+00:00"}],
  "failure_codes": [],
  "failed_order_ids": []
}
```
Timestamps use `evidence._require_utc_timestamp` form (`isoformat(timespec="microseconds")`, `+00:00`) [VERIFIED: evidence.py:937-946]. `report_directory` must satisfy `evidence._REPORT_DIRECTORY_NAME` [VERIFIED: evidence.py:31 `_REPORT_DIRECTORY_NAME = re.compile(r"[0-9]{8}T[0-9]{12}Z")`]. Carry `last_success` forward from the previous file; if the previous file is missing or invalid use `null` (reads as stale, the safe direction).

### New evidence surface (all additive; closed sets in `evidence.py`)
- `SuccessEvent.run_finished(...)` with `outcome`, `exit_code`, `steps` (list of `{step, outcome}`), `failure_codes`, `standing_codes`, `failed_order_ids`, `standing_order_ids`, counts, optional `report_directory`; every value validated by `_require_closed` / `_require_order_id` / `_require_count`. Keep key and code names free of the words `url`, `subject`, `path`, `host`, `message` so the repo's forbidden-substring tests (`"/", "http", "graph_message_id", "subject", "url"`, test_evidence.py:3296 and 3644) keep passing; this is why the existing code says "unclassified mail" instead of "unrecognised subject" [CITED: evidence.py comment above `_COMPLETION_SCAN_ACTIONS`].
- Retention events: `artifact_retention_reviewed` (kind in `{superseded, report, run}`, validated `name` or `order_id`+`run_ts`, `byte_count`, `disposition` in a closed set such as `would_delete, deleted, kept_recent, kept_within_keep, anomaly`) and `artifact_retention_finished` (mode `list|delete`, counts, bytes). Mirror `staging_table_reviewed` / `staging_prune_finished` [VERIFIED: evidence.py:1758-1835].
- New `ReasonCode`s only for what `prune_artifacts` renders on stderr: e.g. `retention_anomaly`, `retention_delete_failed` (both `Stage.BATCH`, hint like `review_the_artifacts_directory_then_rerun`). Reuse `BATCH_LOCK_HELD` / `BATCH_LOCK_UNAVAILABLE` for lock outcomes.

## State of the Art

| Old Approach | Current Approach | When Changed | Impact |
|--------------|------------------|--------------|--------|
| v0.2: hand-run CLIs inside `nix develop` | v0.3: wrapped CLIs in `packages.default` + `vicmap-run-scheduled` | this milestone | CLIs run from any cwd outside the dev shell |
| v0.2 D-168: staging is never pruned automatically | D-192: scheduled run prunes staging older than 14d | operator approval 2026-12-01 | `prune_staging` hand use still needs `--older-than` |
| PITFALLS.md: "a symlinked config does not work because of `.resolve()`" | the loaders use `path.parent.resolve()`, so a symlinked config file resolves to the symlink's own directory | measured now | MOD-03's symlink design works today; pin it with a cheap test |

**Config-root pin (D-213), measured:** a `vicmap.toml` symlink in `<tmp>/state/` pointing at `<tmp>/real/vicmap.toml`, loaded via the `state/` path, gave `output_dir == <tmp>/state/artifacts` [VERIFIED: run this session]. Source: `config_root = path.parent.resolve()` at config.py:442, 513 and read_mailbox.py:602. A `runs`/`artifacts`/`reports` directory that is itself a symlink to elsewhere fails `config_invalid` (resolved path leaves the root), so state subdirectories must be real directories.

**Deprecated/outdated:** the PITFALLS.md claim that symlinks do not work (and its `ExecStartPre=install` workaround) is superseded by the measurement above for the current code; Phase 12 may keep either approach.

## Assumptions Log

| # | Claim | Section | Risk if Wrong |
|---|-------|---------|---------------|
| A1 | A step reporting only `batch_lock_held` mid-cycle is outcome `skipped`, the cycle exits 0 (unless something else is hard) and `last_success` does not advance | F2, F3 | If the operator wants a mid-cycle lock collision to be a hard failure, change one table row; wrong choice either hides a stuck hand-run or nags on a harmless overlap |
| A2 | `batch_order_recorded` status `not_processed` (order issue / no ready notification) counts as `ok`, not hard and not standing | F2 | If wrong, every run with a cancelled/odd order fails; if right but undocumented, a future reader may "fix" it |
| A3 | A `published` order with `batch_cleanup_failed` (stderr `failure`, exit 0) is a hard failure of the batch step | F2 | One non-zero run per leftover delivery; otherwise it would only be reaped silently after 14 days. D-196 says "every other code" is hard, so this follows the letter |
| A4 | A malformed `standing.json` is a hard failure that does **not** block the steps (steps still run, the file is left untouched for inspection, exit non-zero) | F4 | D-198 says "hard failure" but not whether steps run; blocking all processing for a bookkeeping file is worse. Needs operator confirmation |
| A5 | `unclassified_mail` is standing only when `order_count >= 1` and `incomplete_count == 0`; zero in-scope orders is a hard `completion_no_orders` | F2 | A mailbox with no downloadable/expired orders would fail every run; D-189 already treats zero verdicts as not complete |
| A6 | `lib.fileset.toSource` + `fileFilter` works as shown for `src` in this flake context | F5 code | Build error; fallback is `builtins.path` with a filter or `cleanSourceWith`. Not exercised in the spike (the spike used `src = ./src`) |
| A7 | `last-run.json`/`standing.json` file mode: default `0600` from `NamedTemporaryFile` means an external monitor under another user cannot read `last_success` | Security | Phase 12 monitoring (and Phase 13 email unit) may run as another user; decide `0640`/group or `0644` (contents are closed vocabulary only) |
| A8 | Exit code 143 for a forwarded SIGTERM (vs plain 1) | F3 | Cosmetic for systemd (any non-zero fails the unit); Phase 13 should not depend on it |
| A9 | `keep_superseded` lower bound 0 and the other `[scheduled]` bounds (days 1..3650, `standing_escalation_days` 1..365) | Config | Typo-guard bounds only; wrong bounds reject a legitimate value or accept a destructive typo |
| A10 | Run directories (including the kept `manifest.json`/`summary.json`) are deleted whole after `run_retention_days` | Open Q2 | Loses adoption evidence for old runs |

## Open Questions

1. **Mid-cycle `batch_lock_held` (A1).**
   - What we know: D-200 covers a lock held *at start*; success criterion 3 says an overlapping run that "finds `batch_lock_held`" is not a hard failure. A hand `ingest_zip` between steps is accepted (D-201), so a step can find `.batch.lock` held.
   - What's unclear: whether the later steps should still run and whether the cycle is `skipped_lock_held` or a completed cycle with a skipped step.
   - Recommendation: step outcome `skipped` (code `batch_lock_held`), later steps still run, exit 0, `last_success` not advanced, overall outcome `skipped_lock_held` only if *no* step ran (start-up probe), otherwise `completed_with_skips`; fold `completed_with_skips` into the closed overall-outcome set. Confirm with the operator, one table row.

2. **What D-214 deletes inside a run directory.**
   - What we know: top-level `runs/` entries are order IDs; run dirs are `runs/<ORDER>/<run_ts>/`. After a successful publish the batch already deletes the unpacked delivery and keeps `manifest.json`, `manifest.json.sha256`, `summary.json` and `db_load_*.stderr` (`KEEP_NAMES`, batch_local.py:209). `adopt_tables.py` reads `manifest.json` from these directories as adoption evidence (adoption.py:255-300). Leftover (failed-run) directories are where the GBs are (3 dirs, 1.649 GB here).
   - What's unclear: whether the operator wants the proof-only directories deleted after 14 days (and `.tmp-<ts>` dirs, which fail the "strict run timestamp" name rule).
   - Recommendation: implement the literal D-214 (delete whole `runs/<ORDER>/<run_ts>/` older than N days, strict name, real dir), treat `.tmp-<ts>` older than N days as deletable too (they match `_TEMP_PREFIX + _RUN_TS`, extraction leftovers) rather than anomalies, and state in the plan that adoption evidence for runs older than 14 days is deliberately discarded. Confirm; if not, restrict to `leftover_run_directories` kinds.

3. **Non-`superseded-` entries and reports with odd names.** Recommend: in `artifacts/`, anything not named `superseded-*` is ignored (covers `Order_*` files and the operator's `regression/`); a `superseded-*` name failing the strict rule is an anomaly. In `reports/`, a name that fails the strict timestamp rule is an anomaly only if it starts with a digit-and-`T` shape; otherwise ignored. (None exist today.)

4. **File mode and ownership of `last-run.json` (A7).** Decide before Phase 12/13 consume it.

5. **`last_success` when the previous file is corrupt.** Recommendation: carry `null`, not a hard failure.

## Environment Availability

| Dependency | Required By | Available | Version | Fallback |
|------------|------------|-----------|---------|----------|
| Python | tests, orchestrator | yes | 3.14.7 | none needed |
| `unittest` | tests | yes (stdlib) | 3.14.7 | `pytest` absent, not needed |
| Nix | packaging, smoke test | yes | 2.35.6 | none; packaging tasks need it |
| nixpkgs at the pinned rev | `packages.default` | yes (cached; `nix eval` succeeded offline-fast) | `0ae2bc1` | none |
| GDAL (`ogrinfo`) | discovery, smoke test | yes | 3.13.2 | none |
| Merged PROJ data with ICSM grid | smoke test | yes | proj 9.8.1 | none |
| PostgreSQL / live DB | live tests only | not needed here | n/a | live tests already skip or are gated; orchestrator tests use a fake runner |
| `psql`, `systemd-analyze` | Phase 12/14 | not needed | n/a | n/a |

**Missing dependencies with no fallback:** none.
**Missing dependencies with fallback:** none. Note: `nix build .#default` copies only git-tracked files (9.2 MB measured) but a `path:` flake reference copies untracked data (11 GB `artifacts/`); never use `path:` (operator rule).

## Validation Architecture

### Test Framework
| Property | Value |
|----------|-------|
| Framework | `unittest` (stdlib), Python 3.14.7 |
| Config file | none (discovery by `-s tests -t .`) |
| Quick run command | `python -m unittest tests.test_scheduled tests.test_scheduled_state tests.test_run_scheduled tests.test_artifact_retention tests.test_prune_artifacts tests.test_scheduled_config tests.test_evidence` |
| Full suite command | `python -m unittest discover -s tests -t .` |

Measured baseline: full suite 2072 tests, `OK` in 95.4 s wall-clock; the `test_runlock`+`test_staging_prune`+`test_evidence` trio ran 200 tests in 0.43 s [VERIFIED: runs this session]. Keep each new module fast (no real sleeps beyond a polled bound; the real-subprocess SIGTERM test should use a stub child and a bounded poll like `test_runlock`'s holder pattern).

### Phase Requirements -> Test Map
| Req ID | Behavior | Test Type | Automated Command | File Exists? |
|--------|----------|-----------|-------------------|-------------|
| PKG-01 | every wrapper runs under `env -i` from a non-repo cwd; `ogrinfo` on PATH; `PROJ_DATA` dir holds `proj.db` + ICSM tif | integration (needs `nix build`) | `python -m unittest tests.test_packaged_smoke` | Wave 0 |
| PKG-02 | devShell and wrappers reference the same `pythonEnv` derivation | static check of `flake.nix` text (one `pythonEnv` binding, used by both) + smoke imports | `python -m unittest tests.test_packaged_smoke.FlakeSharesEnvTest` | Wave 0 |
| RUN-01 | order retention, batch, completion, staging prune; later steps run after a failure; exact argv incl. `--older-than 14d --yes` | unit, fake runner | `python -m unittest tests.test_scheduled` | Wave 0 |
| RUN-02 | classifier + exit table; standing, escalation, fail-closed unknowns | unit + **differential oracle + mutants** | `python -m unittest tests.test_scheduled_classify_differential` | Wave 0 |
| RUN-02 | injected hard failure in each of the four steps exits non-zero | unit, fake runner, 4 subtests | `python -m unittest tests.test_scheduled.HardFailureTest` | Wave 0 |
| RUN-03 | schema v1 field set pinned; atomic write leaves no temp file; `last_success` carry/advance rules; malformed prior file | unit | `python -m unittest tests.test_scheduled_state` | Wave 0 |
| RUN-04 | exactly one `run_finished` per path (ok, standing, failed, skipped, preflight, killed); no forbidden substrings; sentinel canaries for host/path/URL/secret never appear | unit | `python -m unittest tests.test_run_scheduled tests.test_evidence` | Wave 0 / extend |
| RET-01 | keep N per order by parsed ts; exact-contents; symlink, extra file, bad name -> anomaly and untouched; live `Order_*.zip` never touched; dry run deletes nothing; lock held refuses | unit on tmp trees + **differential oracle** | `python -m unittest tests.test_artifact_retention tests.test_artifact_retention_differential` | Wave 0 |
| RET-02 | reports older than N days only, strict name, boundary at exactly N days | unit + oracle (shared) | same | Wave 0 |
| RET-03 | staging step argv uses `staging_retention_days` | unit, fake runner | `python -m unittest tests.test_scheduled` | Wave 0 |
| RET-04 | `runs/<ORDER>/<ts>` older than N days only; order-dir name rule; `.batch.lock` ignored; symlinked order/run dir never followed | unit on tmp trees | `python -m unittest tests.test_artifact_retention` | Wave 0 |
| D-213 | config root is the symlink's directory, not its target's | unit | `python -m unittest tests.test_scheduled_config` | Wave 0 |
| D-211 | `[scheduled]` loads; every pre-existing loader still loads a file that contains it | unit | `python -m unittest tests.test_scheduled_config` | Wave 0 |

### The independent oracles (project rule)
- **Classifier oracle.** Generate scenarios (a scenario = set of orders each with a ground-truth state, plus step-level conditions: lock held, disk skip, held for review, unclassified mail, drop file left behind, unknown code, killed). Produce the child's lines with the **real** `evidence.SuccessEvent` / `SafeFailure` constructors and `render_*` (never hand-typed JSON), derive the expected `{outcome, standing set, hard set}` from the scenario ground truth with separate code and its own literal tables, and compare to `classify_step`. This also guards drift between the orchestrator and the CLIs' real event shapes. Accounting as in `test_completion_differential.py`: *leak* (code says healthy where the oracle says hard; must be 0), *strand* (code says hard where the oracle says healthy; bounded baseline 0), *other*. Add an `ImportIndependenceTest` (ast) forbidding the oracle from importing the classifier's tables. Run weakened mutants through the same cases (drop the `scan_status == expired` test; treat `held_for_review` as standing; allow `order_count == 0`; ignore a stderr failure at rc 0; reset a key on a failed observation; `>=` instead of `>` for escalation) and require each to be caught.
- **Retention oracle.** Independent re-derivation of "what is deletable" from a generated tree description (names including malformed/lenient-`strptime` ones, symlinks, extra files, missing sidecar, equal timestamps, future dates, `N` and `days` boundaries). Mutants: sort by name instead of parsed ts, `<=` vs `<` at the age boundary, follow symlinks, accept a one-file directory, count anomalous dirs toward keep-N.
- **Contract test with the real CLIs.** At least one test drives the real `check_baseline.main` and `run_baseline.main` with injected fake runtimes (patterns already exist in `tests/test_completion.py` and `tests/test_batch.py`) and feeds their captured stdout/stderr/returncode to `classify_step`, so a renamed event or reason in a CLI breaks a test here.

### Sampling Rate
- **Per task commit:** the quick command above (target under 30 s).
- **Per wave merge:** full suite (about 95 s measured, plus the new modules).
- **Phase gate:** full suite green plus the packaged smoke test green before `/gsd-verify-work`.

### Wave 0 Gaps
- [ ] `tests/test_scheduled.py`, `test_scheduled_classify_differential.py`, `test_scheduled_state.py`, `test_run_scheduled.py` — RUN-01..04
- [ ] `tests/test_artifact_retention.py`, `test_artifact_retention_differential.py`, `test_prune_artifacts.py` — RET-01, RET-02, RET-04
- [ ] `tests/test_scheduled_config.py` — D-211, D-213, loader regression
- [ ] `tests/test_packaged_smoke.py` — PKG-01/PKG-02. It must fail (not skip) when the package cannot be built, matching `test_repository_policy.py`'s "Nothing here skips" rule. Recommended shape: `subprocess.run(["nix","build",".#default","--no-link","--print-out-paths"], cwd=REPO_ROOT)`, then for every `vicmap-*` binary `env -i <bin> --help` from `tempfile.mkdtemp()` asserting exit 0, and `env -i <pkg>/bin/vicmap-python -c ...` asserting `shutil.which("ogrinfo")` and the `PROJ_DATA` directory contents. It is slow and needs Nix, so give it its own run command rather than the quick set. Remember `git add` of the new files first.
- [ ] Pin edits in `tests/test_evidence.py` (the six `93`/`24` literals, the `expected` dict, a new Phase 11 vocabulary class modelled on `Phase10VocabularyTest` at line ~3299) for every new `ReasonCode`/`Stage`.
- Framework install: none.

## Security Domain

`security_enforcement` is not set in `.planning/config.json` (absent = enabled) [VERIFIED: config.json read].

### Applicable ASVS Categories

| ASVS Category | Applies | Standard Control |
|---------------|---------|-----------------|
| V2 Authentication | no (no new auth; the O365/DB secrets are only *presence-checked* in preflight, never read into output) | env-only secrets; `if not value` check, never echo |
| V3 Session Management | no | n/a |
| V4 Access Control | yes | state files 0600 by default (A7); lock files 0600; services run as the service user (Phase 12) |
| V5 Input Validation | yes | regex-validated order IDs and timestamp names (round-trip), closed-set validation of every event field before it is stored, child output treated as untrusted data (Pitfall 9) |
| V6 Cryptography | no | none introduced |
| V12 Files and Resources | yes | `O_NOFOLLOW`, `lstat`/`S_ISREG` checks, `dir_fd` operations for deletion, `shutil.rmtree` only for run/report dirs after verifying the top is a real dir, never delete outside the configured roots |
| V7 Logging and Error Handling | yes | closed-vocabulary only; no DSN/host/path/URL/sender/subject/message ID in `run_finished`, `last-run.json`, stderr |

### Known Threat Patterns for this stack

| Pattern | STRIDE | Standard Mitigation |
|---------|--------|---------------------|
| Symlink planted in `artifacts/`, `runs/` or `reports/` to redirect a delete | Tampering / Elevation | `lstat` before every decision, `O_NOFOLLOW|O_DIRECTORY` opens, never `os.path.isdir`; D-215 anomaly instead of delete |
| Retention deleting a live zip or a still-needed delivery | Tampering | exact-contents + strict-name rule; only `superseded-*`/timestamp-named dirs considered; under `.batch.lock` so no batch is mid-write |
| Information disclosure through the journal or status file | Information disclosure | only closed codes + validated IDs copied across; canary tests with host/path/URL/secret strings; the child `database_identity` event stays in the journal only as already shipped |
| Forged or hostile child output steering the classifier toward "healthy" | Spoofing | unknown/unparseable -> hard; classification requires the closing event; an event that contradicts the return code (rc 0 + failure event) is hard |
| Corrupted `standing.json`/`last-run.json` hiding a failure | Tampering / Repudiation | validate on read; invalid standing file -> hard failure, never silent reset; corrupt `last-run.json` carries `last_success=null` (reads stale) |
| Overlapping cycles corrupting state | Tampering | `.scheduled.lock`; atomic replace for both files |
| DoS by an unbounded child stream | Denial of service | cap line length, retain only allowlisted event shapes, echo-through rather than buffer |

## Sources

### Primary (HIGH confidence)
- Repository source read this session: `flake.nix`, `vicmap.toml`, `vicmap_acquire/runlock.py`, `config.py`, `evidence.py` (vocabulary and the batch/completion/prune event constructors), `batch.py` (run loop, cleanup, lock, SIGTERM, drop folder, runtime preflight), `batch_plan.py` (`_FAILURE_STATUSES`, `exit_code`), `completion.py` (`completion_exit_code`, run flow), `batch_local.py`, `operator_zip.py` (superseded naming), `report.py` (atomic write), `adoption.py`, `prune_staging.py`, `run_baseline.py`, `check_baseline.py`, all `--config` declarations.
- Measurements this session: spike derivation under `env -i`; real-tree scans of `artifacts/`, `reports/`, `runs/`; `strptime` leniency; `[scheduled]` rejection by `load_config`; symlinked-config resolution; full test suite timing (2072 tests, 95.4 s).
- `gsd-tools query package-legitimacy check --ecosystem pypi requests`.

### Secondary (MEDIUM confidence)
- `.planning/research/STACK.md`, `SUMMARY.md`, `ARCHITECTURE.md`, `PITFALLS.md` (copy-and-wrap rationale, systemd kill behaviour, baseline duration) [CITED].

### Tertiary (LOW confidence)
- `lib.fileset` usage in `src` (A6) and file-mode choice (A7) are not exercised here.

## Metadata

**Confidence breakdown:**
- Standard stack: HIGH, packaging spiked and run under `env -i`; stdlib-only code; the only unproven nix detail is the `lib.fileset` source filter (A6).
- Architecture: HIGH for step argv, event shapes, exit behaviour and lock placement (all read in source); MEDIUM for the classification edge rows flagged A1-A5, which are judgement calls the operator should confirm.
- Pitfalls: HIGH, each backed by a measurement or a source line.

**Research date:** 2026-12-04
**Valid until:** 2026-12-18 for the nixpkgs/flake facts (fast-moving pin); the in-repo facts hold until the Phase 9/10 modules change.
