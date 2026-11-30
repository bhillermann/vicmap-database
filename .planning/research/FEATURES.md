# Feature Research

**Domain:** Unattended scheduling of an existing batch pipeline on NixOS (flake input + NixOS module, systemd timer, failure-only email, retention, operator-resolve workflow, DB bootstrap and disk checks)
**Milestone:** v0.3 Scheduling (supersedes the v0.1 FEATURES.md)
**Researched:** 2026-11-30
**Confidence:** MEDIUM-HIGH. NixOS module idioms, systemd semantics and Exchange RBAC are well documented. The opnix integration and a few systemd edge cases (Restart on oneshot, `MONITOR_*` variables) are not verified here and are flagged for phase research.

Scope note: this covers only the v0.3 features. The v0.1/v0.2 pipeline (inventory, batch, completion check, audit schema, run lock, redacted closed-vocabulary events) is treated as an existing dependency, not re-researched.

## Existing Facts That Shape These Features

These were read from the repo and constrain what "standard" means here.

| Fact | Source | Consequence for v0.3 |
|------|--------|----------------------|
| `run_baseline.py` exits 1 when any order failed, was skipped for disk space, or a drop file was left behind (D-164) | `vicmap_acquire/batch_plan.py::exit_code` | Partial batch failure already maps to a non-zero exit. The unit fails loudly with no new logic. |
| `check_baseline.py` exits 0 only when at least one order was checked, all are complete, and no allowlisted mail was unclassified | `check_baseline.py` docstring | A permanently unresolvable order (cancelled, no zip) makes the check fail every day. This is the main alert-fatigue risk and is why 999.3 is a hard dependency of useful email. |
| Config-relative paths: `artifacts`, `runs`, `reports` resolve against `path.parent.resolve()` of the TOML and must stay relative, without `..` (WR-02) | `vicmap_acquire/config.py` lines 442-443, 513-514 | A TOML in `/nix/store` would put run state in the read-only store. The module must place the rendered TOML inside `/var/lib/vicmap-database`, or the app needs a state-root option. **Biggest hidden coupling in the milestone.** |
| `drop_dir` must be absolute and must not be, contain or sit inside artifacts/runs/reports | `vicmap.toml` comments, `config.py` | The drop folder cannot be a subdirectory of those; `${stateDir}/drop` as a sibling is fine. |
| Secrets come only from env vars: `O365_AUTH_ID`, `O365_AUTH_SECRET`, `TENANT_ID`, `VICMAP_DB_PASSWORD`, `VICMAP_READER_PASSWORD` | `flake.nix` `opnixEnvConfig` | `settings` TOML must never hold secrets. The module needs an env-file or credential path for them. |
| Single-run `flock` on `<run_root>/.batch.lock`, shared by `ingest_zip`, `stage_order`, `publish_order`, `prune_staging` (D-171/D-172) | `vicmap_acquire/runlock.py` | Overlap with a manual operator run is already refused (`batch_lock_held`). Manual commands must run as the same user against the same state dir to share the lock. |
| `prune_staging.py` exists, drops only unmarked stale staging tables, takes both locks, and is documented as "never run automatically" (D-168) | `prune_staging.py` docstring | Scheduling it reverses a recorded decision. Operator sign-off is required. |
| `report.py` hard-codes `database_free_space: "not_checked"` (D-169). `free_space_check_paths` and `min_free_bytes` already exist as optional absolute-path checks | `report.py:428`, `vicmap.toml` | For a database on the same host as the app, 999.5 is mostly wiring and defaults, not a new measurement mechanism. |
| `provision_vicmap_loader.sql` starts with `CREATE ROLE ... PASSWORD 'REPLACE_...'`, assumes the database exists, and is run by hand as superuser | `db/provision_vicmap_loader.sql` | The bootstrap must handle the password without placing it in a store path, argv or committed file. |
| Superseded zips live in `artifacts/superseded-<UTC ts>/` and are created by `operator_zip._archive_existing` (D-137) | `operator_zip.py:382-421` | One directory per supersede event. Retention groups by order via the zip name or sidecar inside, and must be implemented under the run lock. |

## Feature Landscape

### Table Stakes (the operator will consider v0.3 broken without these)

#### A. Flake input and NixOS module

| Feature | Why Expected | Complexity | Notes |
|---------|--------------|------------|-------|
| `nixosModules.default` (plus `nixosModules.vicmap-database` alias) and `packages.default` | The stated goal: add the repo as a flake input and set `services.vicmap-database.enable = true` | MEDIUM | Module must reference its own flake's package via `self`, not `pkgs`. `defaultText` must be set because the default is a flake output. |
| `enable` and `package` options | Universal nixpkgs convention. `package` lets the host override or pin. | LOW | Plain `mkOption { type = types.package; default = self.packages.${pkgs.stdenv.hostPlatform.system}.default; }`. `mkPackageOption` only works for `pkgs.*` attributes. |
| `scheduler.onCalendar` as a raw systemd calendar string, plus `scheduler.persistent` (default `true`) | The feature spec calls for a raw OnCalendar, and `Persistent=true` is the cron-catch-up behaviour people expect from a timer | LOW | `onCalendar = null` should create the service with no timer, so `systemctl start` still works for manual or one-off runs. Persistent only applies to `OnCalendar=` timers and stores the last trigger on disk under `/var/lib/systemd/timers`. |
| `scheduler.user` (and `group`), default a module-created static system user `vicmap` | The feature spec names `scheduler.user`. A static user is needed so the drop folder and state dir have stable ownership that operators can be added to. | LOW | Create the user and group only when the value is the default (the `services.*.user` idiom). Do not use `DynamicUser`: the drop folder and manual operator commands need a stable uid. |
| `settings` rendered to TOML, typed as a freeform attrset on `(pkgs.formats.toml {}).type` | RFC 42 pattern: the config file is a structured Nix value, not a raw `extraConfig` string. Freeform fits because the app's keys are already stable and documented in `vicmap.toml`. | MEDIUM | Keep the freeform type for pass-through. Declare typed sub-options only for what the module must know: database host/port/name/user (for `createLocally`), `drop_dir`, and the free-space paths. Add assertions that no key name matches `password\|secret\|token`. The RFC 42 guidance also suggests a `configFile` escape hatch (LOW cost). |
| State under `StateDirectory=vicmap-database`, with the rendered config placed in it (copied, not a store path) | `artifacts/`, `runs/` and `reports/` must be writable and, per WR-02, config-relative | MEDIUM | Copy the TOML into the state dir in `ExecStartPre` (or `tmpfiles` `C`), or add an app-side `--state-dir` option. See Dependencies. Needs a decision in the first phase. |
| Drop folder option (`scheduler.dropDir`, default `${stateDir}/drop`) with `tmpfiles` creating it `2770 vicmap vicmap` | The spec says the run includes the drop folder. Operators must be able to place zips there, and the app requires it be absolute and outside artifacts/runs/reports. | LOW | If the operator points it elsewhere, add it to `ReadWritePaths`. |
| Secrets: `environmentFile` (default path, `types.str`, not copied to the store) | Spec default. Every nixpkgs service with secrets does this. | LOW | Assert the value does not start with `builtins.storeDir`. Document the required variable names and a template. |
| Secret mapping by credential file (`secretFiles = { VICMAP_DB_PASSWORD = "/run/secrets/x"; ... }` via `LoadCredential=`) as the opnix/sops/agenix path | opnix writes one value per file, not an env file (shell-format env export is a devshell feature). `LoadCredential=` keeps the secret out of `/proc/<pid>/environ` of other units and works with any secret manager. | MEDIUM | Needs a small wrapper that exports `$CREDENTIALS_DIRECTORY/<name>` into env vars before exec, since the app reads env only. Opnix specifics (`services.onepassword-secrets.secrets.<n>.{reference,owner,services}`, `opnix-secrets.service` ordering) are only partly documented. **LOW confidence, verify against opnix docs in the phase.** |
| Non-secret `environment` pass-through, and `PROJ_DATA` baked into the package wrapper | The package already needs the merged proj-data directory with the ICSM grid. Operators should not have to set it. | LOW | Reuse `projDataDir` from `flake.nix`. |
| Hardened service unit, validated with `systemd-analyze security` | Spec says "hardened". Standard set: `ProtectSystem=strict`, `ProtectHome`, `PrivateTmp`, `PrivateDevices`, `NoNewPrivileges`, `ProtectKernel*`, `ProtectControlGroups`, `RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6`, `RestrictNamespaces`, `LockPersonality`, `SystemCallFilter=@system-service`, empty `CapabilityBoundingSet`, `UMask=0027`, `ReadWritePaths=` limited to state and drop dir | MEDIUM | `MemoryDenyWriteExecute` may break GDAL/numpy/pyogrio, so test before adopting. Add `Nice`, `IOSchedulingClass=idle` so a 28 GB load does not starve the DB host. |
| `Type=oneshot`, a high explicit `TimeoutStartSec`, and journal logging | Oneshot units default to no start timeout, so a hung download or `ogr2ogr` would sit forever and never email. A timeout turns a hang into a failure. | LOW | The existing closed-vocabulary JSON Lines already go to stdout/stderr, so the journal is the log. No `StandardOutput` change needed. |
| Overlap prevention by layering: systemd's own single-instance semantics for the unit, plus the existing app `flock` | A timer firing while the service is still active does not start a second instance of the same unit. The `flock` protects against manual runs and the staging prune. | LOW | No new code. Document that manual runs must use the service user and the same state dir, or the lock is not shared. |
| One orchestrating entrypoint for the sequence (batch, then check, then prune) that aggregates exit codes | Multiple `ExecStart=` lines abort at the first failure, and `-` prefixes swallow failures, so neither gives "run all, fail if any failed". `ExecStartPost` runs only after a successful `ExecStart`. | MEDIUM | A Python or shell entrypoint that runs each step, records which step returned what, always runs the read-only check even after a batch failure, and exits non-zero if any step failed. This is also where the notify context comes from. |
| Non-zero exit fails the unit | Spec | LOW | Falls out of the entrypoint above. |

#### B. What counts as failure (decisions the roadmap should lock)

| Condition | Treat as failure? | Rationale |
|-----------|-------------------|-----------|
| Batch exit 1 (any order failed, disk-skipped, or drop file left) | Yes | Silent partial success is the worst outcome. The other orders still publish and the run continues, and the unit goes red at the end. Re-runs are idempotent, so next run retries. |
| `check_baseline.py` non-zero (incomplete order, unreadable table, unclassified mail, zero orders checked) | Yes | The check is the proof the data is usable. Run it even when the batch failed so the email carries complete diagnostics. |
| Graph auth or scan failure (`graph_auth_failed`, `graph_scan_failed`) | Yes | Both steps fail on the same cause. The email must show one root cause, not two. |
| Prune step failure | Yes, but listed as "maintenance" in the email | No data risk, but silent failure leads to disk exhaustion, which the free-space gate then turns into skipped orders. |
| `batch_lock_held` at scheduled time | Yes | systemd already prevents unit overlap, so a held lock means a manual or hung process. Loud is better than skipping silently, and a fortnightly schedule with 15-day links leaves little slack. |
| Timeout, OOM kill, SIGKILL of the entrypoint | Yes (systemd handles it) | Only `OnFailure=` sees these, which is why email must hang off `OnFailure=` and not only the in-process path. |
| Resolved orders (999.3) | No | Counted separately and shown in the report. See D. |

#### C. Failure-only email through Microsoft Graph (OPS-05)

| Feature | Why Expected | Complexity | Notes |
|---------|--------------|------------|-------|
| Email sent only when the unit fails, triggered by `OnFailure=` on a separate notify oneshot | Project decision: failure-only, no success mail. `OnFailure=` also catches timeouts and kills that in-process handlers miss. | MEDIUM | Do **not** set `OnFailure=` on the notify unit itself (loop). A notify failure goes to the journal only. |
| Graph `sendMail` as the app, `saveToSentItems: false`, plain-text body | The only transport already authorized. Sent Items would otherwise accumulate in the same mailbox the scanner reads. | MEDIUM | `POST /users/{from}/sendMail`. The O365 library in the flake already supports `new_message().send()`, but verify it works with the client-credentials flow and an app-only `from`. |
| Separate Entra app registration and secret for sending, with Mail.Send scoped by **Exchange RBAC for Applications** to one mailbox | The existing credential is read-only but tenant-wide. `Mail.Send` as an application permission means "send as any user". Microsoft documents RBAC for Applications as the replacement for Application Access Policies, with a Management Scope or Admin Unit limiting the target mailboxes. | MEDIUM (config, not code) | Needs operator sign-off (PROJECT.md says so). A dedicated sender mailbox (shared mailbox, no read permission needed) gives the smallest blast radius. Grant propagation takes 30 minutes to 2 hours. Verify with `Test-ServicePrincipalAuthorization -Resource <mailbox>`. Permissions are additive: an unscoped Entra consent of the same permission voids the scoping. Moving the existing Mail.Read grant to a scoped RBAC assignment would also fix the "tenant-wide read" caveat as a bonus. |
| Recipients, sender and subject prefix as options (`notifications.email.{enable, from, to, subjectPrefix}`) | Basic expectation. These are not secrets, but the send credentials are. | LOW | Send credentials only via env or credential file, separate variable names from the read credential. |
| Redacted, fixed-shape content (below) | The project redacts DSNs, passwords, hosts, paths, URLs, senders and message IDs from all output (RPT-03, PROHIB-38). Email is a new, off-host egress path for the same data. | MEDIUM | Build the body only from closed-vocabulary enums and validated order IDs, never from raw exception text or journal text. Fuzz it with an independent oracle as in Phases 6 to 10. |
| Send failure never masks the job failure | If Graph is the thing that broke, the email cannot be delivered | LOW | Log `notify_failed` to the journal (closed reason). The unit stays `failed`, which `systemctl --failed` and any host monitoring still show. |

**Email must contain** (all from existing redacted artefacts):
- Host name, unit name, UTC and local timestamps, run duration.
- Result class: failed step(s) (`batch`, `check`, `prune`), exit code or `timeout` / `signal` / `oom-kill` from the unit's result.
- Counts: orders published, failed, skipped (disk), resolved, and operator actions outstanding.
- Per failing order: the 6-character order ID plus the closed-vocabulary status and reason code (e.g. `pub_generation_superseded`).
- Report directory **name** (the timestamp), not its path.
- Time of last successful run from the audit ledger (staleness), and consecutive-failure count if kept.
- Investigation pointers as fixed text: `journalctl -u vicmap-database.service`, `show_audit.py`, `check_baseline.py`.

**Email must not contain:** access tokens or any credential, DSN/host/port, file-system paths, URLs (DataShare S3 links, Safe Links wrappers), sender or recipient addresses from inbox mail, message IDs or subjects (attacker-controlled input from a mailbox), tracebacks or raw exception strings, unfiltered journal text, table contents. Plain text only, so there is no HTML-injection surface.

#### D. Retention, disk, bootstrap

| Feature (backlog) | Why Expected | Complexity | Notes |
|-------------------|--------------|------------|-------|
| **999.6** Keep the last N `superseded-*` directories per order, delete older (`[retention] keep_superseded`, default small, e.g. 2) | Standard "keep N" rule. Unattended runs must not grow the disk without bound (20 folders, about 4.9 GB seen after a few days). | MEDIUM | Standard good-practice constraints: match only `superseded-<strict ts>` names; `lstat` and refuse symlinks; never touch live artifacts; run under the existing run lock so it cannot race `ingest_zip`; one closed-vocabulary event per deletion with bytes freed; `--dry-run`; a minimum-age floor so nothing from the last few days goes even if over N. Grouping by order needs the order ID read from the zip name or sidecar inside the directory. Verify no code path reads superseded folders (provenance lives in `vicmap_audit`, so deleting bytes should not break idempotency). |
| Scheduled stale-staging prune (existing `prune_staging.py --older-than ... --yes`) | Failed runs leave full staging copies on the DB server. Without it the DB disk fills, which is the 999.5 failure mode. | LOW (code exists) / needs decision | Reverses D-168 ("never run automatically"), so operator sign-off. Use a generous `--older-than` (e.g. 7 days) so the evidence from a failure stays available for investigation. The tool already skips tables with publication markers and refuses while the batch lock is held. |
| **999.5** DB-server free-disk gate, wired for the common case: DB on the same host | The batch must refuse an order the DB disk cannot hold. | LOW-MEDIUM | PostgreSQL has no SQL function for filesystem free space. For a local DB the existing `free_space_check_paths` plus `min_free_bytes` already work; the module can default the path to `config.services.postgresql.dataDir` when `services.postgresql.enable`. If a configured path cannot be measured, fail closed with a reason instead of `not_checked`. Replace the report's hard-coded `not_checked` with the measured result. Peak need while swapping is roughly old table plus new table plus indexes plus WAL, so the threshold should be calibrated from measurement (28 GB for 78 tables is the real data point), not guessed. |
| **999.2** Provisioning that creates or checks the vicmap database | `CREATE DATABASE` cannot run in a transaction or against the target. A fresh server currently fails at first connect with `FATAL: database vicmap does not exist`. | MEDIUM | See the two-tier approach below. |

**Provisioning approach.** Two tiers, both idempotent:
1. `database.createLocally` (the established nixpkgs idiom used by e.g. Nextcloud and Gitea modules): sets `services.postgresql.ensureDatabases = [ "vicmap" ]`, adds `postgis` to `services.postgresql.extensions`, and a oneshot `vicmap-database-provision.service` ordered after `postgresql.service`, run as the `postgres` user over peer auth. That unit applies the provisioning SQL (roles, extension, schemas, grants). Passwords reach psql through a variable (`\set`, `:'pw'`), never argv or the store. Roles are never inferred from names, matching the project's ownership stance.
2. For a remote or manually managed DB: a precondition **check mode** (`--check`) that verifies database, extension, roles and grants and fails early with a clear message. Also usable as `ExecStartPre` in the scheduled unit.

#### E. Operator-resolved orders (999.3)

| Feature | Why Expected | Complexity | Notes |
|---------|--------------|------------|-------|
| `resolve_order.py` (or a `show_audit.py` subcommand) to record "no further action" for an order, with a closed-vocabulary reason and who/when | The report must stop listing cancelled, phantom and already-held orders as outstanding. Matches how Alertmanager silences, Dependabot dismissals and `.trivyignore` entries work: reason, author, timestamp, optionally an expiry. | MEDIUM-HIGH | Touches the audit schema, inventory/report and the completion verdict. |
| Append-only audit table, never an update or delete; revoke is a new row | The backlog constraint: it annotates and never hides or rewrites evidence. Fits the existing insert-only `vicmap_audit` style. | MEDIUM | New table in `provision_vicmap_audit_v3` style migration. |
| Resolution bound to the order's current evidence fingerprint | The existing `--accept-review ORDER:FP` already binds an acknowledgement to a fingerprint (D-156). The same pattern means a new trusted message for the order changes the fingerprint and re-opens it automatically. This is what stops a stale resolution from hiding a real update. | MEDIUM | Reuse the fingerprint code, do not invent a second one. |
| Report shows resolved orders in their own section with reason, by, at, and a separate count; `operator_action_count` excludes them | Visible and auditable, per the backlog | MEDIUM | Inventory classification is unchanged. Only the action list and counts move. |
| Completion check treats a resolved order as satisfied, but lists it explicitly as `resolved_by_operator` (not as `complete`) | Without this, a cancelled order fails the daily check forever, which makes failure-only email noise. | MEDIUM-HIGH | Verdict logic is the area where the project has used independent differential oracles; do that again, with mutants. |
| Closed reason vocabulary (cancelled, phantom id pointing to canonical order, zip held, other) with validated short note | Bounded input into the redacted event system | LOW | Free text, if allowed at all, must pass a strict character allowlist and never reach email or events unvalidated. |
| Only operator action can resolve; an untrusted sender can never drive it (D-95); resolving a downloadable order that is still eligible is refused | Preserves the trust boundary and stops resolve from becoming "skip this order" | LOW | CLI authorization is loader-role DB access plus the OS user. |

### Differentiators (valuable, not required for v0.3 to work)

| Feature | Value Proposition | Complexity | Notes |
|---------|-------------------|------------|-------|
| Bounded in-unit retry: `Restart=on-failure`, `RestartSec=15min`, `StartLimitBurst=3` on the oneshot | Transient Graph, network or DB faults never email. `OnFailure=` fires only after retries are exhausted. Matters because the batch is idempotent and DataShare links last 15 days. | MEDIUM | Restart on `Type=oneshot` has been allowed since systemd 244. **MEDIUM confidence; prove with a VM test** that `OnFailure=` still fires after the limit. Deterministic failures retry pointlessly, but cheaply. |
| Alert de-duplication by failure fingerprint, with a re-notify interval (e.g. daily to every N days) | Avoids a daily identical email for a condition the operator already knows about | MEDIUM | Needs small persistent state in the state dir. Do **not** add recovery or "all clear" email: that is a success notification, which is out of scope. |
| Passthrough `onFailure` and `onSuccess` unit lists, or `extraNotifyUnits` | Lets the host wire ntfy, Healthchecks or a dead-man's switch. Also covers the case where Graph itself is down and email cannot report it. | LOW | Plain `systemd.services.<n>.onFailure = cfg.onFailure ++ [ notify ]`. |
| `scheduler.randomizedDelaySec` (default a few minutes) and `scheduler.extraArgs` for the batch (for example `--accept-review`) | Jitter is minor for one host, but costs one line. Extra args cover operator needs without forking the module. | LOW | `accept-review` should not be a default, since it is an operator acknowledgement. |
| Auto-derived defaults when `services.postgresql.enable`: free-space path, `createLocally`, service ordering `after`/`wants postgresql.service` | Zero-config correct behaviour for the single-host deployment | LOW | |
| Remote-DB free-space helper: a SECURITY DEFINER function in the DB host (for example PL/Python `os.statvfs`), granted EXECUTE to the loader | Closes 999.5 for a database on a different host | MEDIUM-HIGH | Needs a superuser to create, and an untrusted-language extension. Defer unless the DB moves off the app host. Avoid `COPY ... FROM PROGRAM`. |
| Operator wrapper command (`vicmap-database <script> ...`) that runs a script as the service user with the unit's environment and config | Makes manual runs share the lock, the state dir and the hardening. Also prevents "ran it as root, now files are root-owned". | MEDIUM | Likely via `systemd-run` with the same properties, or `sudo -u`. |
| Expiry on resolutions (`--until`) and `list`/`unresolve` subcommands | Silences with expiry force periodic re-review | LOW-MEDIUM | `unresolve` is an appended revoke row. |
| NixOS checks: eval-level test of rendered unit, timer and TOML, plus a small VM test with PostgreSQL | Proves the module without touching the server | MEDIUM (eval) / HIGH (VM with PostGIS and a mock Graph) | Start with eval-level checks. Add `systemd-analyze security` and `verify` as build checks. |
| Per-run summary line in the journal (one closed-vocabulary `run_finished` event with step results and durations) | Gives `journalctl` a single grep target and feeds the email | LOW | |
| Dry-run retention (`prune --dry-run`) reporting bytes that would be freed | Safe first run on the real server | LOW | Part of 999.6 above. |

### Anti-Features (do not build)

| Feature | Why Requested | Why Problematic | Alternative |
|---------|---------------|-----------------|-------------|
| Success or "all clear" emails | Reassurance that the job ran | Explicit project decision (Out of Scope). Noise trains operators to ignore mail. | Journal events; optional external dead-man's switch through the `onSuccess` passthrough |
| Secrets in `settings` or in the Nix store (including `builtins.readFile` of a secret file) | Convenient single config | World-readable store, and it breaks the app's rule that only env vars carry secrets | `environmentFile`, or `LoadCredential=` via `secretFiles` |
| A fortnightly skip guard or day/frequency options | Mirrors an older design | Already decided: single raw OnCalendar. A daily idempotent run is safer than a fortnightly one given 15-day links. | `OnCalendar` string, plus retry |
| Reusing the read-only tenant-wide credential for `Mail.Send` | One app, one secret | Mail.Send (application) can send as any mailbox in the tenant | Separate registration, RBAC-for-Applications scoping, sign-off |
| `COPY ... FROM PROGRAM 'df'`, `pg_execute_server_program`, or granting superuser to the loader for disk checks | Gets free space from SQL | Gives the loader arbitrary command execution on the DB host, which breaks the least-privilege design proven in v0.1 | Configured mount path (local DB) or a narrow SECURITY DEFINER function |
| Resolve that deletes, hides or rewrites inventory rows, or that skips a genuine trusted downloadable order | "Just make it quiet" | Violates 999.3 (auditable, never hides evidence) and the trust boundary | Append-only annotation bound to a fingerprint |
| Free-text reasons and notes copied into email or events | Context for the next operator | Unvalidated text defeats the redaction guarantees | Closed reason code plus a strictly validated short note, kept in the audit table only |
| Pruning the current (live) artifact zips, or deleting superseded zips by size or age alone | Reclaim more space | Risks removing the only copy of an expired-link order's evidence | Keep-last-N per order, with a minimum-age floor |
| Running `prune_staging.py` with a short `--older-than`, or without the lock | Faster cleanup | May drop a table an operator-staged `publish_order.py` is waiting for | Generous age (7 days); the tool already takes both locks |
| `DynamicUser=true` for the service | Standard hardening shortcut | Drop folder ownership, group-writable drop access and manual runs need a stable uid | Static system user plus the sandbox directives |
| Emailing journal excerpts or the full report JSON | Richer diagnostics | Off-host egress of data designed for local, redacted viewing | Fixed-shape summary and pointers to `journalctl` |
| A management UI or dashboard for status | Visibility | Out of Scope (no UI) | Journal, `show_audit.py`, `check_baseline.py` |

## Feature Dependencies

```
Rendered TOML placed in StateDirectory (or app --state-dir)   [WR-02 coupling]
    └──required by──> every scheduled step (batch, check, prune)

Static service user + StateDirectory + drop dir tmpfiles
    └──required by──> manual operator runs sharing the run lock
    └──required by──> superseded-zip retention (writes under artifacts/)

Orchestrating entrypoint (aggregates step exit codes)
    └──required by──> "non-zero fails unit" semantics
    └──feeds──> failure email content (which step, which orders)

Notify oneshot via OnFailure=
    └──requires──> separate Graph send credential + Exchange RBAC scoping (operator sign-off)
    └──requires──> redacted summary builder (differentially fuzzed)

Operator-resolved orders (999.3)
    └──enhances──> check_baseline exit code  (without it, permanent no-op failures spam email)
    └──requires──> audit schema migration + fingerprint reuse + report/completion changes

DB bootstrap (999.2) createLocally
    └──requires──> services.postgresql module integration (ensureDatabases, postgis extension)
    └──feeds──> DB free-space path default (999.5)

DB free-space gate (999.5)
    └──requires──> measured threshold (28 GB / 78 tables data point)
    └──changes──> report.py "not_checked" contract

Superseded-zip retention (999.6) ──requires──> run lock + strict-name matcher
Scheduled staging prune ──requires──> operator sign-off reversing D-168

Retry (Restart=on-failure) ──conflicts──> OnFailure timing unless verified (OnFailure fires only after limit)
Success/recovery email ──conflicts──> project Out of Scope
```

### Dependency Notes

- **Config location is the first blocker.** The WR-02 check ties `artifacts/`, `runs/` and `reports/` to the config file's directory. A store-resident TOML breaks every step, so the module-and-config phase must settle "copy into state dir" versus an app-side state-root option before anything else.
- **999.3 should land before, or with, the email.** Check failure is a failure condition, and a cancelled order with no zip would make the check fail daily. Resolve is the release valve that keeps failure-only email meaningful.
- **Entrypoint before email.** The notify content depends on the step results, so the orchestration entrypoint and its closed-vocabulary `run_finished` event come first.
- **Exchange RBAC is an operator task with a propagation delay** (30 minutes to 2 hours per the Microsoft docs), so it should start early and in parallel with code.
- **999.5 and 999.2 share the NixOS PostgreSQL integration.** Build them together when `createLocally` is added, so the free-space default and the bootstrap use the same view of the local database.
- **Retention needs the lock.** `ingest_zip` takes the same lock, so deleting under it removes the race with a drop-folder ingest.

## Timer Semantics (reference for the module)

| Setting | Recommendation | Reason |
|---------|----------------|--------|
| `OnCalendar` | Raw user string; suggested example daily at a quiet hour. Timezone suffix optional. | The batch is idempotent, so daily is safe and gives retry inside the 15-day link window. |
| `Persistent=true` | Default on | Runs once on boot if a trigger was missed while the machine was off. Does not re-run on a plain `nixos-rebuild switch`. |
| `RandomizedDelaySec` | Small default (a few minutes), exposed | Cheap jitter. Also delays the Persistent catch-up run. |
| `AccuracySec` | Leave at default or set to `1min` | Not worth tuning for one job. |
| Service `Type=oneshot` | Yes | Timer sees the unit active until it ends. A second trigger while active is a no-op for the same unit. |
| `TimeoutStartSec` | Explicit, several hours | A oneshot has none by default, so a hang is otherwise invisible. |
| `Restart=on-failure` + `RestartSec` + `StartLimitBurst` | Optional differentiator | See above, verify in a VM test. |
| `OnFailure=` | Notify oneshot | Catches timeout, OOM and kill as well as ordinary exit codes. |

## MVP Recommendation

Prioritize, in dependency order:

1. **Config-in-state-dir decision, module skeleton, `packages.default`, static user, StateDirectory, drop dir, `environmentFile`, hardening.** Resolve the WR-02 coupling here.
2. **Orchestrating entrypoint with aggregated exit codes and a `run_finished` event, timer with `Persistent=true`, `TimeoutStartSec`.** This is the core "runs unattended" slice.
3. **999.2 and 999.5 together**, through `createLocally`, `--check`, and the free-space default.
4. **999.6 retention, and the scheduled staging prune** (after D-168 sign-off).
5. **999.3 operator-resolved orders** (audit migration, fingerprint-bound, report and completion changes).
6. **OPS-05 email:** `OnFailure=` notify unit, Graph send, redacted fixed-shape body, RBAC sign-off done in parallel from the start.

Defer: retry/Restart (verify first), de-duplication, remote-DB free-space helper, operator wrapper, VM test beyond eval-level checks.

Rationale: the email is last because it depends on step results, the redaction oracle and the sign-off, and is far less useful before 999.3 prevents permanent-failure noise.

## Phase-Level Research Flags

| Area | Flag | Why |
|------|------|-----|
| opnix integration (`LoadCredential` mapping, ordering on `opnix-secrets.service`) | Needs research | The README did not document secret file paths, modes or service ordering. |
| WR-02 config-relative paths vs store TOML | Needs a design spike | Might need an app-side change plus tests. |
| `Restart=on-failure` on oneshot with `OnFailure=`, and `MONITOR_*` variables in the notify unit | Verify in a VM test | Behaviour depends on the systemd version in the pinned nixpkgs. |
| Exchange RBAC for Applications grant and O365 library `sendMail` with app-only auth | Needs research plus operator action | Operator sign-off, plus the library's app-only send path. |
| 999.3 completion-verdict change | Needs a plan with a differential oracle | The verdict logic is the project's most heavily verified area. |
| Hardening with GDAL/pyogrio (`MemoryDenyWriteExecute`, `SystemCallFilter`) | Test empirically | Native libraries may trip filters. |
| 999.5 threshold calibration | Measure first | Use the 28 GB / 78 table baseline and real peak usage during a swap. |

## Sources

- [Microsoft Learn: Role Based Access Control for Applications in Exchange Online](https://learn.microsoft.com/en-gb/graph/auth-limit-mailbox-access) (fetched, page updated 2026-10-27). HIGH. Source for scoping `Application Mail.Send` to a Management Scope or Admin Unit, "replaces Application Access Policies", the additive-permission FAQ, the 30-minute to 2-hour cache delay, and `Test-ServicePrincipalAuthorization`.
- [systemd.timer manual (freedesktop.org, 258)](https://www.freedesktop.org/software/systemd/man/258/systemd.timer.html) and [ArchWiki: systemd/Timers](https://wiki.archlinux.org/title/Systemd_timer). HIGH for `Persistent=`, `RandomizedDelaySec=`, `AccuracySec=`; the ArchWiki notes there is no built-in `MAILTO` equivalent and shows the `OnFailure=` pattern.
- [NixOS RFC 42 (settings options)](https://github.com/NixOS/rfcs/pull/42), [NixOS manual: freeform modules](https://alpha.tangled.sh/pyrox.dev/nixpkgs/blob/master/nixos/doc/manual/development/freeform-modules.section.md), and [numtide settings write-up](https://hackmd.io/@numtide/H18Horrjo). MEDIUM-HIGH for the `settings` freeform pattern, the `configFile` escape hatch and the "no secrets in settings" guidance.
- [opnix README](https://github.com/brizzbuzz/opnix). LOW for module integration. Only `services.onepassword-secrets.{enable,tokenFile,secrets.<n>.{reference,owner,services}}` and `opnix-secrets.service` were confirmed.
- Repo reads (HIGH, first-hand): `.planning/PROJECT.md`, `.planning/ROADMAP.md`, `vicmap.toml`, `flake.nix`, `check_baseline.py`, `run_baseline.py`, `prune_staging.py`, `vicmap_acquire/{batch_plan,runlock,config,operator_zip,report}.py`, `db/provision_vicmap_loader.sql`.
- Training-knowledge items marked MEDIUM above: `Restart=` on `Type=oneshot` (systemd 244+), `createLocally` and `ensureDatabases` idioms in nixpkgs service modules, `saveToSentItems` on Graph `sendMail`, the absence of a PostgreSQL SQL function for filesystem free space.
