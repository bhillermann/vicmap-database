# Architecture Patterns: v0.3 Scheduling

**Domain:** Unattended, systemd-scheduled operation of an existing fail-closed Vicmap -> PostGIS pipeline (NixOS module, failure-only Graph email, retention, disk gates)
**Researched:** 2026-11-30
**Scope:** Integration of the v0.3 features with the shipped v0.2 code. Everything about the existing code is read from the repository at HEAD (file and function names cited). Statements about NixOS, systemd, opnix and Exchange are from documentation and are marked with a confidence level.
**Overall confidence:** HIGH for integration with existing code; MEDIUM for opnix env-file format and Exchange Mail.Send scoping (verify in the phase that builds them).

## Existing Facts That Constrain The Design

These were checked in the code and drive every recommendation below.

| Fact | Where | Consequence for v0.3 |
|------|-------|----------------------|
| `output_dir`, `run_dir`, `report_dir` are resolved against the **config file's parent directory**, not CWD: `config_root = path.parent.resolve()`. They must be relative, contain no `.`/`..`, and stay under `config_root`. | `config.py` `load_config` (l.437-445), `load_inventory_config` (l.506-516), `read_mailbox.load_discovery_config` (l.592-604) | The TOML must sit **inside** the StateDirectory. A config path in `/nix/store` would put artifacts/runs/reports in the store. `.parent.resolve()` resolves the *directory*, not the file, so a symlink `/var/lib/vicmap-database/vicmap.toml -> /nix/store/...-vicmap.toml` works and needs no core code change. |
| Every loader enforces **exact key sets** per section; unknown top-level sections other than `inventory`, `operator_zips`, `batch` fail with `config_invalid`. | `config.py` `_OPTIONAL_SECTIONS`, `_INVENTORY_KEYS`, `_BATCH_*_KEYS` | `settings` -> TOML cannot be a free-for-all. Any new section (`notify`, `retention`) or key must be added to `config.py` first, additively and optional, as `[batch]` did for the WR-02 keys. |
| `drop_dir` must be absolute, not a symlink, and must not equal, contain or sit inside artifacts/runs/reports. Ingested files are **deleted** from it (D-136). | `config.validate_operator_zip_policy` | Default `<state>/drop` is legal (sibling, not inside). It must be writable by the service user (`ReadWritePaths` if outside the StateDirectory). |
| Secrets are **env vars only**: `O365_AUTH_ID`, `O365_AUTH_SECRET`, `TENANT_ID` (read in `GraphMailbox.__init__`), `VICMAP_DB_PASSWORD`, `VICMAP_READER_PASSWORD` (read in `batch.production_runtime` and `completion_runtime.production_completion_runtime`; both raise `config_invalid` before any other work if missing). | `graph.py` l.94-99, `batch.py` l.2025-2026, `completion_runtime.py` l.109-110 | systemd `EnvironmentFile=` (KEY=VALUE, not the dev shell's `export` shell format) satisfies the contract with zero code change. |
| Exit codes: `run_baseline.py` batch returns 1 iff any order `failed`/`skipped_disk_space` or the drop folder failed (`batch_plan.exit_code`); `check_baseline.py` returns 0 only when >=1 order checked, all complete, and `unrecognised_subject == 0` (`completion.completion_exit_code`); `prune_staging.py` returns 1 on the first failed drop; argparse usage is 2. `waiting_for_zip` and `held_for_review` are **not** batch failures, but they **do** make the completion check exit 1. | `batch_plan.py` l.428-442, `completion.py` l.478-497, `prune_staging.py` | The scheduled unit's verdict is `check_baseline`'s. An expired order with no operator zip will fail every run (and send email every run) until someone acts. That is correct, but 999.3 and the email body must make it legible. |
| Stdout carries success events, stderr carries `failure` JSON lines. A failure line is `{"event":"failure","stage":...,"reason":...,"hint":...}` plus optional `order_id`, `target_table`, etc. All values pass project validators (closed `Stage` and `ReasonCode`). | `evidence.SafeFailure`, `render_failure` | Failure lines are already redaction-safe. They can be parsed and put into the email body with no new redaction layer, **if** re-validated against the closed enums first. |
| Vocabulary pins: `len(Stage) == 24`, `len(ReasonCode) == 93` asserted in three places in `tests/test_evidence.py` (l.1859-1860, 1947-1948, 2109-2110), and a totality test over `_FAILURE_POLICY`. | `evidence.py`, `tests/test_evidence.py` | Every new `ReasonCode` is a deliberate test edit in three places plus a `_FAILURE_POLICY` entry. Budget for it; keep new codes few. |
| Single-run exclusion: `runlock.acquire_run_lock(run_root)` is a non-blocking `flock` on `<run_root>/.batch.lock` (stdlib only, `O_NOFOLLOW`, `O_CLOEXEC`), plus a Postgres advisory lock (`audit.BATCH_LOCK_KEY`). `ingest_zip.py`, `stage_order.py`, `publish_order.py`, `prune_staging.py` refuse with `batch_lock_held`. `check_baseline` fails if the advisory lock is held. | `runlock.py`, `audit.py` l.1381+ | Anything that mutates `artifacts/` (retention) must take the file lock. Sequential steps in one unit never contend; a manual run overlapping the timer fails closed, as designed. |
| SIGTERM inside the batch raises `SystemExit` so the run records `interrupted` and keeps its zip and run folder (D-25). | `batch._sigterm_as_exit` | The unit needs a generous `TimeoutStopSec` and the orchestrator must not SIGKILL or race its children. |
| D-137: an existing `Order_<ID>.zip` + `.provenance.json` are **renamed** into an exclusively created `artifacts/superseded-<%Y%m%dT%H%M%S%fZ>/` (one order per directory). **Nothing in `artifacts/` is ever unlinked today.** Nothing in the code reads `superseded-*` (only `operator_zip.py` creates them; `read_local_zip` looks only at the top level; `leftover_run_directories` scans `runs/`). | `operator_zip._archive_existing`, `archive_existing_pair`, `restore_archived_pair`; `batch.read_local_zip` | Retention is safe with respect to every reader. It is the first code that deletes under `artifacts/`, so it must be narrow, locked and symlink-proof. |
| Free-space gates: `batch_local.download_space_ok` (>= `[download] max_bytes` free where the zip lands), `unpack_space_ok` (>= `free_space_multiple` x zip size on the `runs/` filesystem), `extra_space_ok` (every `[batch] free_space_check_paths` dir >= `min_free_bytes`, as-configured, OSError = fail). Wired in `batch.production_runtime` as `acquire`'s `space_ok` and `ensure_unpack_space`. Report field `database_free_space` is the constant `"not_checked"` (`report.DATABASE_FREE_SPACE_NOT_CHECKED`, D-169). | `batch_local.py` l.409-470, `batch.py` l.2150-2195, `report.py` l.428, 862 | DB-disk gate = one more closure in the same two places, plus one report-field value and one skip reason. |
| The audit schema is created **by hand by a superuser** from `db/provision_vicmap_loader.sql` then `db/provision_vicmap_audit_v2.sql`. The loader holds `SELECT, INSERT` only on each audit table. The v2 file has a text test that forbids `REVOKE`, `ALTER`, `DROP`, `TRUNCATE`, `DELETE`, `UPDATE`; D-170 says extend only by **appending new tables**. `provision_vicmap_loader.sql` starts with a non-idempotent `CREATE ROLE ... PASSWORD 'REPLACE_WITH_1PASSWORD_VALUE'` and is structurally text-tested in `tests/test_staging.py`. | `db/*.sql`, `tests/test_audit_provision.py` l.126 | 999.2 (bootstrap) is a prerequisite for any new audit table (999.3) being deployed unattended. |
| `run_baseline.py --inventory-only` must load no database code (INV-06, WR-07, checked transitively by `tests/test_run_baseline.py`). The batch path imports `vicmap_acquire.batch` lazily. | `run_baseline.py` | A DB-backed annotation (999.3) can never be applied to `--inventory-only` output. It applies to the batch and completion reports, which already hold DB sessions. |
| The root scripts are **top-level modules**, not a package: `vicmap_acquire/batch.py` does `import run_baseline`, `read_mailbox` etc. There is no `pyproject.toml`. | `batch.py` l.2020, `completion_runtime.py` | `packages.default` is a copy-and-wrap derivation (`lib/vicmap-database/{*.py,vicmap_acquire/}` + `makeWrapper`), not `buildPythonPackage`. The script directory is `sys.path[0]` automatically. |

## Recommended Architecture

```
 systemd timer  vicmap-database.timer  (OnCalendar raw string, Persistent=true, RandomizedDelaySec)
        |
        v
 vicmap-database.service   Type=oneshot, User=scheduler.user, StateDirectory=vicmap-database
   EnvironmentFile=<environmentFile>   (O365_*, TENANT_ID, VICMAP_DB_PASSWORD, VICMAP_READER_PASSWORD)
   OnFailure=vicmap-database-notify.service
   ExecStart=vicmap-run-scheduled --config <store toml> --state-dir $STATE_DIRECTORY     [NEW]
        |
        |  step 0  preflight (in-process): link <state>/vicmap.toml -> store toml, load_* all configs,
        |          secrets present, write last-run.json {state: "running"}
        |  step 1  prune_artifacts.py   --keep N --yes                                  [NEW CLI, 999.6]
        |  step 2  run_baseline.py      --config <state>/vicmap.toml   (drop folder inside batch)
        |  step 3  check_baseline.py    --config <state>/vicmap.toml
        |  step 4  prune_staging.py     --older-than 7d --yes                          [existing CLI, first automated use]
        |  (each is a subprocess; stdout/stderr forwarded to journal; failure lines captured)
        |  final   last-run.json {state: "finished", steps: [...], failures: [...]}; exit 0 or 1
        v
 on non-zero / timeout / signal / exec failure
 vicmap-database-notify.service   Type=oneshot, separate EnvironmentFile (Mail.Send credential only)
   ExecStart=vicmap-notify-failure --config <state>/vicmap.toml                        [NEW CLI]
        -> reads last-run.json (and the unit result systemd passes via %n / MONITOR_* env) -> Graph sendMail

 Optional, off by default:
 vicmap-database-bootstrap.service  Type=oneshot, User=postgres, Before=vicmap-database.service     [NEW, 999.2]
   CREATE DATABASE guard, provision SQL, audit v2 SQL (idempotent)
```

### Component Boundaries

| Component | New / Modified | Responsibility | Communicates With |
|-----------|----------------|----------------|-------------------|
| `flake.nix` | **Modified** | Share one `pythonEnv` between devShell and `packages.default`; add `packages.default`; add `flake.nixosModules.default`; optional `checks`. | nixpkgs, existing `python-o365`, `projDataDir` |
| `nix/module.nix` (new file) | **New** | Options, TOML rendering (`pkgs.formats.toml`), timer, service, notify unit, optional bootstrap unit, hardening. | `self.packages` |
| `run_scheduled.py` + `vicmap_acquire/scheduled.py` | **New** | Sequence the steps, own the config symlink, capture failure lines, write `last-run.json`, aggregate exit code. Thin CLI + library with injected `runner`/`clock` (house style). | The four existing CLIs as subprocesses; `config.load_*` in-process |
| `prune_artifacts.py` + `vicmap_acquire/artifact_prune.py` | **New** | List-by-default, `--yes` to delete: superseded-zip retention (and optionally old `reports/`). Takes the run lock. No DB driver. | `runlock`, `config`, `evidence` |
| `notify_failure.py` + `vicmap_acquire/notify.py` | **New** | Build a closed-vocabulary email from `last-run.json`; send via Graph. | `graph` (shared credential helpers), `evidence` enums |
| `vicmap_acquire/config.py` | **Modified (additive)** | Optional `[notify]`, `[retention]` sections and optional `[batch]` DB-disk keys, each with its own loader and `_OPTIONAL_SECTIONS` entry. | `read_mailbox`, new loaders |
| `vicmap_acquire/batch.py` (`production_runtime`) | **Modified (small)** | One `db_space_ok` closure wired beside `extra_space_ok`; read resolutions once for the report (999.3). | `batch_local`, `audit` |
| `vicmap_acquire/batch_local.py` | **Modified (small)** | `db_space_ok(path, minimum)` (same shape as `extra_space_ok`). | none |
| `vicmap_acquire/report.py` | **Modified** | `database_free_space` value set; `resolved_actions` + `totals.resolved_actions` for batch and completion reports. Both are schema-visible changes with test updates. | `audit` read model |
| `vicmap_acquire/evidence.py` | **Modified (additive)** | New `ReasonCode`s (target: 1-3), `_FAILURE_POLICY` rows, pin edits. | everything |
| `vicmap_acquire/audit.py` | **Modified (additive)** | `read_order_resolutions`, `record_order_resolution` (SELECT/INSERT only). | `db/provision_vicmap_audit_v2.sql` |
| `db/provision_vicmap_audit_v2.sql` | **Modified (append only)** | `vicmap_audit.order_resolutions` table + `GRANT SELECT, INSERT` to the loader. | provisioning |
| `db/bootstrap_vicmap_database.*` + loader SQL guard | **New / Modified** | 999.2, see below. | postgres superuser (peer auth) |
| `resolve_order.py` | **New** | Operator CLI that records a resolution (999.3). | `audit`, `run_baseline.scan_inventory` |
| `read_mailbox.py`, `discover_order.py`, `stage_order.py`, `publish_order.py`, `ingest_zip.py`, `run_baseline.py`, `check_baseline.py`, `prune_staging.py`, `graph.py` read path | **Unchanged** | The scheduled run composes them as they are. | |

### Data Flow

1. Timer fires; systemd starts `vicmap-database.service` with `StateDirectory` created and owned by the scheduler user, secrets in the environment.
2. `run_scheduled.py` links `<state>/vicmap.toml` to the store TOML (atomic `symlink` + `os.replace`), then loads every config section (`load_config`, `load_inventory_config`, `read_mailbox.load_discovery_config`/`load_database_config`, `load_batch_config`, the new loaders) so a bad `settings` fails in seconds with `config_invalid`, before Graph or Postgres are touched.
3. Each step runs as `sys.executable <script>.py --config <state>/vicmap.toml`. The orchestrator forwards both streams line by line to its own stdout/stderr (journal) and keeps the last few **valid** `failure` lines per step. Validity means: parses as a JSON object, `event == "failure"`, `reason` in `{r.value for r in ReasonCode}`, `stage` in `{s.value for s in Stage}`; only those keys are kept. Anything else is journaled but never reaches the status file or email.
4. All steps always run once preflight passes (a failed batch must still get a completion verdict and staging prune). Exit code is 1 if any step is non-zero.
5. `last-run.json` is written `running` at the start and `finished` at the end (atomic temp + rename, mode 0600), holding step names, exit codes, durations, report directory names and the captured failure lines. No paths other than bare report directory names.
6. systemd evaluates the unit result. On failure it starts the notify unit, which reads `last-run.json` and sends one email. A `running` state or a missing/stale file is itself diagnostic: "unit failed before the orchestrator finished (timeout, kill, exec failure); see `journalctl -u vicmap-database`".

## Decisions On The Specific Questions

### 1. Single entrypoint: a new Python orchestrator, not a shell wrapper

**Recommendation: `run_scheduled.py` (+ `vicmap_acquire/scheduled.py`), invoking the existing CLIs as subprocesses.**

Why not shell:
- The project rule is that **every behaviour is pinned by tests with injected seams** (2076 tests, differential oracles). A bash wrapper is untested glue at exactly the place where exit-code aggregation, "run all steps then fail" and failure-line capture live. In Python it is a small library with a `runner` seam.
- It must do things shell does badly and safely: validate captured stderr lines against the closed enums, write an atomic status file, and honour SIGTERM without killing a batch that is recording `interrupted`.
- It needs the config-loading preflight (a Python call, not a CLI), and the config symlink step.

Why subprocess rather than calling `main()` in-process:
- Preserves each CLI's own exit-code contract, lazy-import discipline (INV-06) and SIGTERM handler without sharing process state. The batch holds `flock` and an advisory-lock session; `O_CLOEXEC` already keeps `ogr2ogr` from inheriting it.
- Per-step timeouts and stream capture are one `subprocess` argument.
- Tests inject a fake runner returning `(exit_code, stderr_lines)`; nothing needs a database.

Rules for the orchestrator:
- No secrets handling beyond passing `os.environ` through. It never prints, logs or stores env values.
- On SIGTERM: set a flag, **forward nothing extra** (systemd already signals the whole cgroup), wait for the current child, skip remaining steps, write `finished` with `interrupted`, exit 1. Module sets `TimeoutStopSec = "10min"` so the batch can record its finish.
- Exit codes: 0 all steps 0; 1 any step non-zero or orchestrator fault; 2 usage. No new numeric vocabulary; the per-step detail is in `last-run.json`.
- Step list is data (an ordered tuple), so a future phase can add a step without restructuring.

Step order and the one deliberate deviation from the milestone text: put **zip retention first**, then batch, check, staging prune. Reason: the free-space gates fail an order with `skipped_disk_space` (exit 1). With a fortnightly schedule, pruning *after* the batch means a disk-full skip persists for two weeks; pruning before lets the run self-heal. Retention before the batch costs nothing (it only touches `superseded-*`, and the batch will add at most one new directory per updated order, so the steady state is `keep + 1`). If the operator prefers the literal order, it is a one-line change in the step tuple.

Staging prune automation is a **decision change**: `prune_staging.py`'s docstring says "It is never run automatically" (D-168). Automating a `DROP TABLE` needs operator sign-off. Mitigations already in the tool: no CASCADE, per-table transaction, marker re-check under the table lock, strict `--older-than`. Recommend `7d` (not `24h`) as the module default and an option `retention.stagingOlderThan`, because a hand-staged table may be waiting on `publish_order.py`.

### 2. Failure email: `OnFailure=` unit, fed by a status file (not in-process)

**Recommendation: a separate `vicmap-database-notify.service` triggered by `OnFailure=`, running `notify_failure.py`, which reads `last-run.json`.** The orchestrator never sends mail.

| Concern | In-process at end of run | `OnFailure=` + notifier (recommended) |
|---------|--------------------------|----------------------------------------|
| Missing `EnvironmentFile`, `StateDirectory` fault, exec failure | Never sent (Python did not start) | Sent |
| `TimeoutStartSec` kill, OOM-kill, SIGKILL, node crash mid-run | Never sent | Sent (unit result is failure) |
| Mail.Send credential exposure | Lives in the process that unzips untrusted archives and drives GDAL | Lives only in the notify unit's environment |
| Per-run context | Native | Needs a status file (small, closed vocabulary) |
| Mail failure masks run failure | Possible | Independent; notify unit failing is separately visible, and it has **no** `OnFailure=` (no loops) |

The Mail.Send credential is the strongest reason. PROJECT.md already flags that Mail.Send changes the trust posture of a read-only-but-tenant-wide credential. Keeping the send credential out of the batch process is the one structural mitigation available inside this repo; Exchange-side scoping (below) is the other.

Notify unit details:
- Same user as the scheduler (it must read `last-run.json`), its own `EnvironmentFile` (`notify.environmentFile`) holding **only** the mail credential, `ReadOnlyPaths=<state>`, no `StateDirectory` write needs.
- Non-secret mail settings (`sender`, `recipients`) go in an optional `[notify]` section of `vicmap.toml` (additive in `config.py`, own loader, keys exact, recipients validated as plain addresses, bounded count). This keeps the "one toml is the whole non-secret policy" convention (D-152) instead of inventing a second config file.
- Email content is **closed**: subject `vicmap-database: run failed (<step> <reason>)`, body = step table (name, exit code, duration), the validated failure lines (`stage`, `reason`, `hint`, optional `order_id`), report directory names, counts from `batch.json`/`completion.json` totals if readable, and the pointer `journalctl -u vicmap-database`. No paths, URLs, senders, subjects or message IDs (PROHIB-38, RPT-03).
- Failure-only (project decision). One known blind spot to record, not solve: failure-only email cannot detect that the timer **never fired** (host off beyond Persistent catch-up, unit disabled). Note for the roadmap as an accepted gap.

Exchange-side scoping (MEDIUM confidence, from Microsoft Learn: "Role Based Access Control for Applications in Exchange Online"): application `Mail.Send` granted in Entra is tenant-wide. Microsoft documents RBAC for Applications as the replacement for Application Access Policies, assigning the "Application Mail.Send" role to a service principal with a custom management scope limited to the sending mailbox. The Mail.ReadWrite application role does not include send. Use a **second app registration** for notification (separate secret, only Mail.Send, scoped to one sender mailbox) rather than adding Mail.Send to the existing read credential. Whether an Entra-level `Mail.Send` grant overrides the RBAC scope must be confirmed in the tenant before sign-off; this is the operator decision the milestone already reserves.

### 3. Config and state paths under StateDirectory

Facts: paths resolve from the config file's directory; dirs are relative; the config root must be where state lives.

**Recommendation: no change to path resolution. The orchestrator maintains `<state>/vicmap.toml` as a symlink to the Nix-rendered file and passes that path as `--config` to every child.**

- Module: `settings` rendered with `pkgs.formats.toml` into the store. Defaults mirror the tracked `vicmap.toml` for every required key (`[mailbox]`, `[download]`, `[extraction]`, `[discovery]`, `[database]`, `[inventory]`, `[batch]`). Relative dirs stay `artifacts`, `runs`, `reports`, so `<state>/artifacts`, `<state>/runs`, `<state>/reports`.
- `StateDirectory=vicmap-database`, `StateDirectoryMode=0750`, `UMask=0077`. `WorkingDirectory=<state>` is set for tidiness only; nothing depends on CWD.
- `drop_dir` defaults to `<state>/drop` (legal: sibling of artifacts/runs/reports). Option `dropFolder` accepts another absolute path; the module then adds it to `ReadWritePaths`. It must not be a symlink and the service user must be able to write it (the drop-folder step refuses otherwise, `ingest_zip.py` exit 1 semantics).
- The symlink is refreshed on every run (atomic `os.symlink` to a temp name + `os.replace`). Operators can run the CLIs by hand with `--config /var/lib/vicmap-database/vicmap.toml` as the same user (e.g. `sudo -u <user> vicmap-run-baseline ...`), seeing exactly what the timer sees.
- Do **not** add a `--state-dir` override to `config.py`. It would touch three loaders and the containment tests for no gain.
- Do not use `DynamicUser=` (the option set names a `scheduler.user`, and `/var/lib/private` indirection plus opnix file ownership make it awkward). `.parent.resolve()` would still work, but the benefit is not there.

Validation: a Nix `checks` derivation that renders the default `settings` and runs the five `load_*` functions against it in a temp dir (needs the free-space paths to exist if set; keep them unset in the check). This catches a mis-typed default at `nix flake check` instead of at 03:00. The runtime preflight (step 0) is the second net.

Secrets (default path): `environmentFile` (KEY=VALUE) -> `EnvironmentFile=`. systemd reads it as root, so the service user needs no read access.

opnix (MEDIUM/LOW; verify in the module phase): the opnix README documents `services.onepassword-secrets` with `secrets.<name>.{reference, owner, services}` producing per-secret **files**, and does not document a dotenv or `EnvironmentFile` output (its env export is for devshells). So the optional opnix integration should use per-secret files and systemd `LoadCredential=NAME:/path`, and the orchestrator should copy `$CREDENTIALS_DIRECTORY/<NAME>` into the child environment for the five known names (about 15 lines, allow-listed, in `scheduled.py`; no change to the env-var contract in `graph.py`/`batch.py`). Do not make the module import opnix; gate on `config.services ? onepassword-secrets` or just accept paths.

### 4. Reusing the Graph auth module for sending

`GraphMailbox` is deliberately read-only and closed: it rejects any folder but `Inbox`, never exposes SDK message objects, and its tests expect GETs only. **Do not extend or subclass it.** Add a sibling `GraphMailer` in `vicmap_acquire/notify.py` that reuses the same *pieces*:

- the same `Account(credential_pair, auth_flow_type="credentials", tenant_id=..., token_backend=MemoryTokenBackend())` construction and the same `.default` scope request;
- `graph._suppress_provider_logging()` (dependency logs stay silenced) and `graph._is_nonblank`;
- the same `GraphAuthenticationFailed`/`GraphFailure` family so authentication faults keep the existing closed reasons (`authentication_failed`, `graph_auth_failed`).

If the duplication of ~10 lines of credential parsing bothers review, extract a private `_build_account(credentials, tenant_id, account_factory)` in `graph.py` used by both, with the existing graph tests as the regression net. Either is fine; extracting touches a hot, heavily tested file, so prefer the sibling.

Sending via O365 2.1: `account.new_message(resource=<sender>)`, set `.to`, `.subject`, `.body` (plain text), then `message.send(save_to_sent_folder=False)`. Verified in the installed `O365/message.py`: a new (draft-with-no-id) message posts to `/sendMail` with `saveToSentItems=false` and **returns `False` on a 4xx/5xx response rather than raising**, so the caller must check the return value and map it to a closed failure (`notify_send_failed`). Inject an `account_factory` exactly as `GraphMailbox` does so tests never touch the network.

New credential env var names (distinct from the read credential so the two can never be confused): `VICMAP_NOTIFY_AUTH_ID`, `VICMAP_NOTIFY_AUTH_SECRET`, `VICMAP_NOTIFY_TENANT_ID`. Closed failure reasons to add (keep to the minimum): `notify_config_invalid`/reuse `config_invalid`, `notify_send_failed`. The notifier's own failure is rendered as one stderr failure line and exit 1, visible in the journal and in the notify unit's failed state.

### 5. Where resolved-order annotations live (999.3)

**Recommendation: a new append-only table `vicmap_audit.order_resolutions`, read by the batch and completion runtimes and applied as an annotation in their reports. Report-only: it changes no exit code and no processing decision.**

Why the audit table and not `settings`/TOML:
- The 999.3 contract is "visible and auditable; annotate, never hide or rewrite; untrusted sender must not drive processing (D-95)". A table gives who, when, why and the evidence it was bound to, append-only (loader has `SELECT, INSERT` only; "unresolve" is a later row, latest wins). A Nix list loses timestamps and can be edited silently.
- It follows D-170 exactly (append a table and a grant to `provision_vicmap_audit_v2.sql`; no column added to an existing table; the text test forbids `ALTER`/`DROP`/`UPDATE`/`DELETE`/`REVOKE`/`TRUNCATE`).

Shape (columns validated like their neighbours): `order_id` (`^[A-Za-z0-9]+$`), `message_fingerprint` (`^[0-9a-f]{8,64}$`, the **evidence message being resolved**), `action` (the `OperatorAction` value, closed `^[a-z_]+$`), `resolution` (closed set, e.g. `cancelled`, `belongs_to_other_order`, `zip_already_held`, `not_needed`), `resolved_by` (short token `^[a-z0-9_-]{1,32}$`), `recorded_at`. Primary key `(order_id, message_fingerprint, action, recorded_at)`; read = latest row per `(order_id, message_fingerprint, action)`.

Binding to the message fingerprint is the safety property: a **new** message for that order (including one from an untrusted sender) has a different fingerprint and therefore re-opens the action; an attacker cannot pre-resolve anything, and a resolution can never cause a download or load. This mirrors the existing `--accept-review ORDER:FP` identity (`run_baseline._accept_review`), which is the precedent to copy.

Write path: new `resolve_order.py --order ID --message-fp FP --action A --reason R`, run by the operator as the loader role (`VICMAP_DB_PASSWORD`). It must take the evidence from a **fresh authenticated scan** (`run_baseline.scan_inventory`, as `ingest_zip.py` does, D-139) and refuse a pair that is not a currently reported operator action. This is the same "never trust a report file on disk" rule.

Read path: `batch.production_runtime` already holds an audit policy; read resolutions once and hand them to `report._batch_operator_actions` (and the completion report's equivalent). Matching actions move from `operator_actions` to a new `resolved_actions` list carrying resolution, resolver and time, so nothing is hidden; `totals.operator_actions` counts open actions only and `totals.resolved_actions` is added. `run_baseline.py --inventory-only` stays unannotated (INV-06 forbids DB access there); document this.

Why report-only: the exit code of `check_baseline` depends on in-scope (downloadable/expired) orders being published, not on operator actions. The examples in the backlog item (cancelled, phantom, held zips) are not blockers of that verdict. If the operator later wants a resolution to exclude an order from the completion verdict, that is a separate, riskier decision (it weakens RPT-04) and should be a new requirement, not a side effect.

This is the lowest-value, most independent item in the milestone. It adds the only new DDL, so schedule it last and make it droppable.

### 6. Retention vs the D-137 supersede logic (999.6)

**Recommendation: `prune_artifacts.py --keep N [--yes]` (list by default, like `prune_staging.py`), holding the run file lock, deleting only whole `superseded-*` directories that fall outside "newest N per order".**

Behaviour:
- Take `runlock.acquire_run_lock(run_root)`. Held -> `batch_lock_held`, exit 1 (the existing code). The file lock alone is sufficient: retention touches only the filesystem, and every `artifacts/` mutator (batch, `ingest_zip.py`) takes this lock. No DB lock, no psycopg import (keeps the D-41 driver rule trivially true).
- Enumerate `artifacts/` with `os.scandir`, `follow_symlinks=False`. Candidate = a real directory matching `^superseded-[0-9]{8}T[0-9]{12}Z$` (the exact shape `report_directory_name` produces). Inside, accept only the two exact names `Order_<ID>.zip` and `Order_<ID>.provenance.json` as regular files (`lstat`, never follow). Anything else in the directory makes that directory **skipped and reported**, not deleted.
- Group by order ID from the file names (one order per directory by construction). Sort by directory name (fixed-width timestamp, so lexicographic = chronological). Keep the newest `N` per order, delete older ones: zip first, then sidecar, then `rmdir`, mirroring D-137's "zip first" ordering. A crash between steps leaves a sidecar-only or empty directory, which the next run completes (the same "and/or" tolerance `_archive_existing` already has).
- Never touch top-level `Order_<ID>.zip`/sidecar, `runs/`, the drop folder or anything not matching the exact shape. Never use `shutil.rmtree` on a path derived from a listing; delete the two named files and `rmdir`.
- Output: closed-vocabulary success lines (`artifact_pruned`, `artifact_prune_finished` with counts and byte totals, order ID, directory name only). Success events need new `SuccessEvent` constructors; that adds an event name (the pins are on Stage/ReasonCode counts, but there are event-vocabulary tests too, check in the phase).
- Idempotent and safe to re-run; no audit row needed. `artifacts` rows in Postgres key on SHA-256 and byte count, not paths, so deleting an old file loses no ledger fact. Record that in the CLI docstring because D-137's "nothing is ever unlinked" is being deliberately narrowed.

Race analysis: `_archive_existing` creates `superseded-<ts>` exclusively under the same lock; `_restore_archived` operates only on the directory it just created. Retention cannot interleave with either because all three hold the run lock. A pre-existing half-state (a crash that left an archived pair) is just another candidate.

Default `keep`: 2 (rollback + one more). 28 orders at about 250 MB is the order of 14 GB at most. Operator decision; the backlog item's "keep the last N per order" leaves N open.

Adjacent growth to flag, not necessarily build: `reports/<ts>/` accumulates two directories per scheduled run (small JSON, but unbounded); leftover `runs/<order>/<ts>/` from failed orders (the STATE.md follow-up cites 7 folders, about 5 GB) are intentionally kept as evidence. Recommend an optional `--reports-keep-days` in the same CLI and **report-only** treatment for leftover run folders (they are already listed in `batch.json` `leftovers`). Deleting failed-run evidence unattended is a separate decision.

### 7. DB-disk check placement (999.5)

**Recommendation: a new `db_space_ok` closure beside `extra_space_ok` in `batch.production_runtime`, called inside `ensure_unpack_space`, backed by two new optional `[batch]` keys.**

- Keys (optional, together or not at all, same pattern as the WR-02 pair): `db_free_space_path` (absolute existing directory, validated at config load exactly like `_free_space_check_paths`) and `db_min_free_bytes`. Config-load validation matters: `is_dir()` needs search permission on the whole path.
- Placement: `ensure_unpack_space` is the last order-specific gate before discovery and staging, i.e. immediately before any database work, and is where `batch_local.extra_space_ok` already sits. A download gate is the wrong place (the download never touches the database). Skip semantics are unchanged: `StepFailure(..., status=OrderRunStatus.SKIPPED_DISK_SPACE)`; zip and sidecar stay; exit 1; the order retries next run.
- New reason `batch_insufficient_space_for_database` (+1 on the `ReasonCode` pin, update the three assertions and `_FAILURE_POLICY`). Reusing `..._FOR_UNPACK` would make the report lie about which disk is short.
- Report: `database_free_space` changes from the constant `"not_checked"` to a closed set `{"not_checked", "checked"}` (`checked` when the keys are configured). Update `report.py` and its tests; `REPORT_SCHEMA_VERSION` stays 1 only if no consumer pins the field set, otherwise bump it. Check `test_batch_report.py`.
- Peak DB usage during a swap is old table + new table + indexes (promotion drops the old one inside the same transaction), so the floor must be at least the largest layer set. A pure floor is what WR-02 chose and what proved enough for D-174; a per-order multiple would need the extracted size, which is only known after unpacking. Start with the floor.

Two honest limits to put in the roadmap:
1. **Remote database:** PostgreSQL has no non-superuser free-disk function, so a remote DB cannot be measured from the loader role (D-169 stands). The check is for a DB co-located with the service (the NixOS-server case). For a remote DB the report keeps `not_checked`. Confirm that the deployment target is DB-local.
2. **Permissions pitfall:** `/var/lib/postgresql/<ver>` is typically `0700 postgres`, so `statvfs` from the scheduler user fails with EACCES, and `extra_space_ok` treats `OSError` as "fail", which would skip *every* order. Point the key at a directory the scheduler user can stat on the same filesystem (often `/var/lib/vicmap-database` itself, which makes the new check redundant with D-165 when everything shares one disk), or at the mount point of a separate data volume. Config-load validation turns this into an immediate `config_invalid` rather than a silent skip-all.

### 8. DB bootstrap (999.2)

**Recommendation: an optional, off-by-default `vicmap-database-bootstrap.service` that runs as `postgres` (peer auth), idempotently, ordered `Before=vicmap-database.service`. It is not part of the scheduled run.**

Constraints discovered:
- `CREATE DATABASE` cannot run in a transaction or against the target database, so it is a separate statement run against `postgres` (psql `SELECT 'CREATE DATABASE vicmap' WHERE NOT EXISTS (...) \gexec`).
- `provision_vicmap_loader.sql` is not re-runnable (`CREATE ROLE`, placeholder passwords) and is text-pinned by `tests/test_staging.py`. Make it re-runnable with `DO` blocks guarded on `pg_roles`, take the passwords as psql variables read from credential files, and update the structural tests deliberately. Keep a `provision_vicmap_audit_v2.sql` pass last; it is already idempotent and has its own precondition guard.
- Passwords must come from the same secret store as the runtime ones (`LoadCredential=`), never the repo.
- Value beyond fresh installs: re-running the audit SQL on deploy is how a new audit table (999.3) reaches the server without a by-hand superuser step. That is why this ships before 999.3.

Risk: this is the only component that runs with superuser authority. Keep it a separate unit, `Type=oneshot`, no network, `RemainAfterExit`, `NoNewPrivileges`, reading only its own credentials and the SQL files from the store. Default `enable = false`; the existing work server is already provisioned.

## Patterns to Follow

### Pattern 1: Thin CLI over an injected-seam library
**What:** Root `verb_noun.py` parses args, builds a runtime from `config.load_*` and the environment, calls a library function, renders closed events, returns an int. Tests inject factories (`graph_factory`, `runtime_factory`, `batch_runtime_factory`, `clock`, `environ`).
**When:** All new CLIs (`run_scheduled`, `prune_artifacts`, `notify_failure`, `resolve_order`).
**Example:**
```python
def main(argv=None, *, environ=None, runner=run_subprocess, clock=_utc_now) -> int:
    args = _parse_args(argv)
    try:
        outcome = scheduled.run(args.config, args.state_dir, environ or os.environ, runner=runner, clock=clock)
    except AcquisitionFailure as error:
        _render_failure_safely(error.failure)
        return 1
    return outcome.exit_code
```

### Pattern 2: Closed-vocabulary status artifacts
**What:** Anything crossing a process or trust boundary (status file, email) is built from validated enums and bare scalars, never from raw text. Captured child output is parsed and re-validated against `Stage`/`ReasonCode`; non-conforming lines are journaled only.
**When:** `last-run.json`, notification body.

### Pattern 3: List by default, `--yes` to act, lock first
**What:** The `prune_staging.py` shape: dry listing, explicit `--yes`, locks taken before any change, first failure stops with exit 1.
**When:** `prune_artifacts.py`.

### Pattern 4: Append-only audit extension
**What:** New table appended to `provision_vicmap_audit_v2.sql`, `GRANT SELECT, INSERT` only, status changes are new rows, readers take the latest.
**When:** `order_resolutions`.

### Pattern 5: Optional additive config
**What:** New keys or sections are optional so an existing `vicmap.toml` keeps loading (precedent: `trusted_authserv_ids`, the WR-02 pair). Add to `_OPTIONAL_SECTIONS`, give each its own loader, call `load_config` first.
**When:** `[notify]`, `[retention]`, DB-disk keys.

## Anti-Patterns to Avoid

### Anti-Pattern 1: A shell wrapper owning the exit-code and failure semantics
**What:** `run_baseline && check_baseline; prune` in bash, with `set -e` or `|| true`.
**Why bad:** `set -e` skips the completion check and staging prune after a batch failure; `|| true` swallows failures. Neither is testable in the existing harness.
**Instead:** The Python orchestrator, all steps run, aggregate exit.

### Anti-Pattern 2: Mail.Send on the existing read credential
**What:** Adding `Mail.Send` to the current app registration and sending from the batch process.
**Why bad:** Widens a tenant-wide credential that already sits in a process handling downloaded archives.
**Instead:** Second app registration, Exchange RBAC scoped to one sender mailbox, secret present only in the notify unit.

### Anti-Pattern 3: Pointing `--config` at the store TOML
**What:** `ExecStart=... --config /nix/store/...-vicmap.toml`.
**Why bad:** `config_root` becomes the store directory; artifacts, runs and reports would resolve under it (read-only) and the containment check is satisfied trivially, so it fails late and confusingly.
**Instead:** Symlink into the StateDirectory and pass that path.

### Anti-Pattern 4: Raw child output in email or status file
**What:** Forwarding stderr/journal text to the mail body.
**Why bad:** Breaks the redaction contract if any child ever emits unvalidated text (a traceback, a library warning).
**Instead:** Only re-validated `failure` fields.

### Anti-Pattern 5: Suppressing operator actions by editing evidence
**What:** Deleting or rewriting inventory rows to "resolve" an order.
**Why bad:** Violates 999.3's own constraint and D-115 append-only.
**Instead:** Annotate with a fingerprint-bound resolution row; show it under `resolved_actions`.

### Anti-Pattern 6: `statvfs` on a path the service user cannot traverse
**What:** `db_free_space_path = services.postgresql.dataDir`.
**Why bad:** EACCES makes the gate skip every order.
**Instead:** A traversable directory on the same filesystem or the mount point; validate at config load.

## Module Surface (what `services.vicmap-database` should expose)

| Option | Notes |
|--------|-------|
| `enable`, `package` | `package` defaults to `self.packages.${system}.default` |
| `settings` | Typed submodule or freeform attrs with defaults for all required sections; rendered with `pkgs.formats.toml`; invalid keys surface via the preflight and the `checks` derivation |
| `scheduler.onCalendar` | Raw string, required (no default guess); `Persistent = true`; optional `randomizedDelaySec` |
| `scheduler.user` / `group` | Static user; module creates it if it does not exist and option says so |
| `scheduler.timeout` | `TimeoutStartSec`, default about 12h; oneshot otherwise has no start timeout, so a hung download would block forever |
| `environmentFile` | Path (KEY=VALUE) |
| `dropFolder` | Nullable absolute path, default `<state>/drop` |
| `retention.supersededKeep`, `retention.stagingOlderThan`, `retention.reportsKeepDays` | Feed the orchestrator and `[retention]` |
| `notify.enable`, `notify.sender`, `notify.recipients`, `notify.environmentFile` | Renders `[notify]`; wires `OnFailure=` |
| `database.bootstrap.enable` | Default false |
| `database.freeSpacePath`, `database.minFreeBytes` | Render the optional `[batch]` keys; leave unset for a remote DB |

Hardening for the main unit (a starting set; GDAL/numpy behaviour under filters must be proven on the real server, not assumed): `NoNewPrivileges`, `PrivateTmp`, `ProtectSystem=strict` with `ReadWritePaths` for the drop folder, `ProtectHome`, `PrivateDevices`, `RestrictAddressFamilies=AF_INET AF_INET6 AF_UNIX`, `CapabilityBoundingSet=`, `LockPersonality`, `RestrictNamespaces`, `SystemCallArchitectures=native`. Defer `MemoryDenyWriteExecute` and `SystemCallFilter` until verified against pyogrio/ogr2ogr. Network must stay open (Graph, S3, Postgres, `ProtectKernel*` fine).

`packages.default`: `stdenv.mkDerivation` that installs `*.py` and `vicmap_acquire/` under `$out/lib/vicmap-database`, and `makeWrapper`s `bin/vicmap-{run-scheduled,run-baseline,check-baseline,prune-staging,prune-artifacts,ingest-zip,notify-failure,show-audit,resolve-order}` around `python3.withPackages [python-o365 html5lib pyogrio pyproj psycopg]` with `PATH` prefixed by `gdal` and `PROJ_DATA=${projDataDir}`. This needs the existing `python-o365` and `projDataDir` hoisted out of the devShell `let` so both outputs share them (modification of `flake.nix` only). Exclude `tests/` and the planning tree from the install. Systems list includes darwin; `nixosModules` should only claim linux.

## Scalability Considerations

| Concern | Today (28 orders, ~28 GB) | Next | Note |
|---------|---------------------------|------|------|
| Disk under `artifacts/` | Live zips + superseded dirs | Superseded bounded by `keep` per order | Retention before the batch |
| Disk under `reports/` | 2 small dirs per run | Unbounded but tiny | Optional keep-days |
| Leftover `runs/` | Evidence from failed orders | Grows on repeated failures | Report-only, operator decision |
| Run duration | Hours on a first load, short on no-op runs | Fixed fortnight cadence | `TimeoutStartSec` is a hang guard, not a target |
| Mail volume | Failure-only | An outstanding expired order mails every run | Accepted; 999.3 improves legibility, not frequency |

## Suggested Build Order

Dependencies drive the order: the package must exist before a module can reference it; the orchestrator and its status file must exist before the notifier can consume it; the DB bootstrap must exist before a new audit table can be deployed unattended; the DB-disk gate and retention are independent but both must exist before the unit can be trusted to run unattended.

| Order | Phase theme | Delivers | Depends on | Risk / research |
|-------|-------------|----------|------------|-----------------|
| 1 | **Package + orchestrator core** | `flake.nix` hoists shared `pythonEnv`, `packages.default` with wrappers and `PROJ_DATA`; `run_scheduled.py` + `scheduled.py` (preflight, config symlink, subprocess steps, failure-line capture, `last-run.json`, aggregate exit) running the existing three steps. Offline tests with a fake runner. | none | MEDIUM. Packaging copy-and-wrap is standard; prove on the real server that GDAL, PROJ grid and psycopg resolve from the wrapper. |
| 2 | **NixOS module (timer + service + secrets)** | `nixosModules.default`, `services.vicmap-database.*`, TOML rendering, StateDirectory, hardening, `environmentFile`, `scheduler.*`, `checks` that validate the rendered TOML with the five loaders. | 1 | HIGH research flag for the hardening set under GDAL and for opnix `LoadCredential` wiring. |
| 3 | **Retention + DB-disk gate** (999.6, 999.5) | `prune_artifacts.py`; orchestrator step 1; `[retention]` and DB-disk config keys; `db_space_ok`, new reason, report field; module options. | 1, 2 (step wiring and options) | Standard patterns; test-pin edits for the new reason; confirm DB is local. |
| 4 | **Failure email** (OPS-05) | `notify.py` `GraphMailer`, `notify_failure.py`, `[notify]` section, notify unit with separate credential, `OnFailure=` wiring, status-file consumer. | 1 (status file), 2 (units) | **Operator sign-off on Mail.Send scoping first.** Confirm Exchange RBAC for Applications behaviour in the tenant. Real send test against a sandbox recipient. |
| 5 | **DB bootstrap** (999.2) | Idempotent provisioning SQL, bootstrap unit, text-test updates. | 2 | Touches text-pinned SQL; superuser-run unit, review its hardening. |
| 6 | **Resolved orders** (999.3) | `order_resolutions` DDL (append to v2 file), `audit` read/record, `resolve_order.py`, report annotation, completion report parity. | 5 (so the new table deploys without a by-hand step); otherwise independent | Lowest value, only new DDL; droppable. |

Why email is 4 and not 3: the retention and DB-disk gates reduce the failure modes that would otherwise generate email on day one, and the sign-off for Mail.Send can be obtained in parallel while 1-3 are built. Why bootstrap is after the email: it is only needed for fresh servers and for deploying new tables, neither blocks the first unattended run on the already-provisioned work server. If a fresh server is the real first target, swap 5 earlier.

The first end-to-end unattended run is possible after phase 3 (timer + retention + gates, failures visible in the journal). Phase 4 turns that into the milestone goal.

## Open Questions For The Operator (decisions, not research gaps)

1. Mail.Send: a second app registration scoped by Exchange RBAC to one sender mailbox, and the recipient list (sign-off, as already planned).
2. Automating `prune_staging.py --yes` (reverses D-168's "never automatic"): default `7d`? 
3. Zip retention default `keep` (proposed 2) and whether to also prune `reports/`.
4. Is the target database co-located with the service on the NixOS server? If not, 999.5 stays `not_checked`.
5. Should a resolved order ever exclude an order from the completion verdict? Recommended no (report-only).
6. Step order: retention before the batch (recommended) or after (literal milestone text).

## Sources

- Repository code at HEAD: `run_baseline.py`, `check_baseline.py`, `prune_staging.py`, `flake.nix`, `vicmap.toml`, `vicmap_acquire/{config,graph,batch,batch_local,batch_plan,completion,completion_runtime,operator_zip,runlock,audit,report,evidence}.py`, `db/provision_vicmap_loader.sql`, `db/provision_vicmap_audit_v2.sql`, `tests/test_audit_provision.py`, `tests/test_evidence.py` pins. HIGH.
- Installed O365 2.1 `O365/message.py` `Message.send` (`/sendMail`, `saveToSentItems`, returns `False` on HTTP error). HIGH (read from the Nix store).
- opnix README (github.com/brizzbuzz/opnix): `services.onepassword-secrets` `secrets.<name>.{reference, owner, services}`; no documented env-file output for systemd units. MEDIUM (README only; full option reference not read).
- Microsoft Learn, "Role Based Access Control for Applications in Exchange Online" (learn.microsoft.com/Exchange/permissions-exo/application-rbac) and related community write-ups: RBAC for Applications replaces Application Access Policies and can scope application `Mail.Send` to specific mailboxes; Entra-level consent can supersede the scope. MEDIUM (secondary summaries; verify in the tenant).
- systemd behaviour (`Type=oneshot` has no default start timeout, `OnFailure=`, `StateDirectory=`, `LoadCredential=`): standard systemd documentation knowledge, not re-fetched this session. MEDIUM.
