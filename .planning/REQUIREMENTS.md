# Requirements: Vicmap Database

**Defined:** 2026-12-01
**Milestone:** v0.3 Scheduling
**Core Value:** Vicmap updates must reach the correct PostGIS layers automatically without exposing users to partial, invalid, or duplicate data loads.

## v0.3 Requirements

Requirements for this milestone. Each maps to roadmap phases.

### Packaging

- [x] **PKG-01**: The operator can add this repo as a flake input and get a `packages.default` that runs every CLI (`run_baseline`, `check_baseline`, `ingest_zip`, `prune_staging`, `show_audit` and the new ones) outside the dev shell, from any working directory, with GDAL on PATH and `PROJ_DATA` including the vendored ICSM grid
- [x] **PKG-02**: The dev shell and the package share one Python environment, so tests in the dev shell exercise the same dependency set the service runs
- [x] **PKG-03**: `nix flake check` runs offline checks: module evaluation, the rendered TOML validated by the real config loaders, `systemd-analyze calendar` on the schedule, a planted-secret grep over the closure and rendered config, and an `env -i` smoke run of a packaged CLI from a non-repo directory

### Scheduled Run

- [x] **RUN-01**: One scheduled-run entrypoint (`run_scheduled.py`) runs the steps in order: artifact and report retention, then the batch (including the drop folder), then the completion check, then the staging prune. Later steps still run after an earlier step fails
- [x] **RUN-02**: The scheduled run exits non-zero when any step hard-fails. Standing operator conditions (an order awaiting an operator zip, or a resolved order) and an overlapping run that finds `batch_lock_held` follow a documented exit contract and do not count as hard failures
- [x] **RUN-03**: Each scheduled run that holds the scheduled lock writes an atomic `last-run.json` holding the step outcomes and only closed-vocabulary failure codes and validated order IDs, plus a `last_success` timestamp that external monitoring can read for staleness; a run that stands down because another run holds that lock writes no state file and leaves the holder's record in place
- [x] **RUN-04**: Each scheduled run emits one closed-vocabulary `run_finished` journal event summarising its outcome, with no secrets, hosts, paths, URLs or mail metadata
- [x] **RUN-05**: The operator can run any CLI by hand through a `vicmap-database` wrapper that runs as the service user against the service's state directory and config, sharing the run lock, so hand runs never leave root-owned files

### NixOS Module

- [x] **MOD-01**: The operator can enable `services.vicmap-database` from the module, and a systemd timer runs the scheduled run on `scheduler.onCalendar` (a raw OnCalendar string) with `Persistent` configurable
- [x] **MOD-02**: The operator can set `scheduler.user`. By default the module creates a static `vicmap-database` system user, and state lives under `StateDirectory=/var/lib/vicmap-database`, holding artifacts, runs, reports and an operator-writable drop folder
- [x] **MOD-03**: The operator can configure the app through `services.vicmap-database.settings`, rendered to TOML with defaults mirroring today's `vicmap.toml`. Overriding one key keeps every other default. The rendered TOML stays immutable in the Nix store, and the service reads it through a declarative symlink `/var/lib/vicmap-database/vicmap.toml` → store file (tmpfiles `L+`). Relative state dirs therefore resolve under the state dir, never into the store, and a regression test pins that the config root is the symlink's directory, not its target's
- [x] **MOD-04**: The module rejects at evaluation any secret-looking key in `settings` and any `environmentFile` that is a Nix store path, so no credential reaches `/nix/store` or argv
- [x] **MOD-05**: The service unit is a hardened `Type=oneshot` with an explicit `TimeoutStartSec`, `restartIfChanged = false` (a rebuild never kills a running batch), ordering after network-online, secrets and (optionally) Tailscale, and unthrottled journal logging
- [x] **MOD-06**: The service retries a failed run a bounded number of times (`Restart=on-failure` with a start limit), and the failure notification still fires once retries are exhausted, proven by a VM test
- [x] **MOD-07**: A NixOS VM test boots the module, starts the timer and unit, and proves the unit runs as the service user with the state layout and hardening in place

### Credentials

- [x] **CRED-01**: The service takes its secrets from `environmentFile` (default) or, when `opnix.enable` is set, from opnix secret files passed through `LoadCredential=`, exporting the same env var names the code reads today. The unit is not listed in opnix's restart-on-change services
- [x] **CRED-02**: The project uses a new dedicated app registration whose Mail.Read and Mail.Send are scoped to `automations@` by Exchange RBAC for Applications, with no Entra Mail.Read/Mail.Send consent. A live acceptance test after propagation shows read and send as `automations@` succeed and read and send as another mailbox are refused (403). The old tenant-wide credential is no longer used by this project

### Notification

- [x] **OPS-05**: When a scheduled run fails (including timeout, OOM or kill), the operator receives one failure email sent from `automations@` to the recipient addresses configured in `services.vicmap-database.notify.recipients`, triggered by a separate `OnFailure=` unit. No email is sent on success
- [x] **NOTIF-01**: The failure email is plain text built only from re-validated closed-vocabulary codes, validated order IDs, counts, the report directory name, the last-success time and fixed operator pointers. It never contains secrets, hosts, paths, URLs, senders, subjects, message IDs or journal text, proven by an independent differential/fuzz oracle
- [x] **NOTIF-02**: Sending is safe against loops and masking: `saveToSentItems=false`, the module rejects `automations@` as a recipient, the notify unit has no `OnFailure=` of its own, and a failed send is logged to the journal without changing the job's failure status
- [x] **NOTIF-03**: A repeated failure with the same fingerprint is not re-sent until a configurable re-notify interval passes, and if de-duplication itself errors, the email is still sent

### Retention

- [x] **RET-01**: The scheduled run keeps the last N superseded zips per order (default 2, configurable), deleting only strictly-named `superseded-<ts>` directories holding exactly the expected zip and sidecar, ordered by the parsed timestamp. It holds the run lock, follows no symlinks, never touches a live `Order_*.zip` and offers a dry run
- [x] **RET-02**: The scheduled run deletes report directories older than N days (default 90, configurable)
- [x] **RET-03**: The scheduled run prunes staging older than N days (default 14, configurable in the service settings). This is an operator-approved reversal of D-168 for scheduled runs only
- [x] **RET-04**: The scheduled run removes run directories `runs/<ORDER_ID>/<run_ts>/` and extraction leftovers `runs/<ORDER_ID>/.tmp-<run_ts>/` older than N days (default 14, configurable), only real directories with strict, round-tripping timestamp names, under the run lock, following no symlinks, with a dry run. The newest run directory of each order that holds only proof files is kept whatever its age (D-216, `option-keep-latest-proof`), so the latest publish of every order stays recognisable and adoptable. Anything else under `runs/` that is not a plain file at the top level is an anomaly that fails the step and is never deleted. Operator-approved scope addition D-214

### Database Disk

- [ ] **DISK-01**: For a database on the same host, the batch refuses to load an order when the database filesystem lacks configured free space (statvfs on a traversable path such as `/var/lib/postgresql`), skipping that order with a disk-space reason instead of reporting `database_free_space: not_checked`
- [x] **DISK-02**: For a remote database, the operator can choose a `system_stats` extension check (`pg_sys_disk_info` through a monitor grant) or a configured size budget (`pg_database_size` against a budget, reported as `budget`, never `free`)
- [ ] **DISK-03**: A configured disk check that cannot be measured fails closed with a distinct reason, never silently passes

### Database Bootstrap

- [x] **BOOT-01**: On a fresh server, provisioning creates or checks the `vicmap` database (`CREATE DATABASE` outside a transaction, guarded so a re-run is a no-op) or fails early with a clear precondition message
- [x] **BOOT-02**: The loader and reader role provisioning SQL is idempotent, and passwords arrive through psql variables from the credential files, never through the store, argv or rendered SQL
- [ ] **BOOT-03**: With a local PostgreSQL, the operator can enable an optional, default-off module provisioning unit that runs as `postgres` and creates the database, the PostGIS extension, the roles and the audit schema (including new audit tables) before the service runs. It is never part of the timer

### Resolved Orders

- [ ] **RES-01**: The operator can mark an inventory order resolved with a closed reason code (for example cancelled, phantom or zip already held), recorded append-only in `vicmap_audit` with author and time and bound to the order's current evidence fingerprint
- [ ] **RES-02**: A new trusted message for a resolved order changes the fingerprint and automatically re-opens the order's operator action, so an untrusted sender can never pre-resolve anything
- [ ] **RES-03**: The batch and completion reports list resolved orders in a separate `resolved_by_operator` section. A resolved standing action no longer makes the scheduled run fail, while the in-scope denominator and verdict logic stay unchanged, proven by a differential oracle with mutants

## Future Requirements

Deferred. Tracked but not in this roadmap.

- **999.1**: Force ICSM grid for GDA94↔GDA2020 transforms (all current orders are already EPSG:7899)
- **999.4**: Unwrap Outlook Safe Links archive links safely
- **EXT-03**: Reusable WFS inventory/approval/drop tooling
- **SCHED-F1**: Fortnightly skip guard (`day` + `frequency` options). A raw OnCalendar string was chosen instead
- **SCHED-F2**: `MemoryDenyWriteExecute`/`SystemCallFilter` hardening, if the VM test cannot prove GDAL/PROJ run under it in v0.3

## Out of Scope

| Feature | Reason |
|---------|--------|
| Success or recovery emails | Normal operation is visible in journald; email is reserved for failures (project decision) |
| Entra-consented Mail.Send or Mail.Read | Tenant-wide by default; scoping is done only through Exchange RBAC for Applications |
| Using the existing tenant-wide app credential | It belongs to another application that reads many mailboxes; this project moves to its own scoped registration |
| Delegated (user-scoped) Graph auth | Needs interactive sign-in, so it cannot run unattended |
| `DynamicUser` | Unstable UID and tmpfs `/tmp` clash with long-lived state, an operator drop folder and multi-GB temp files |
| Secrets in `settings`, `Environment=` or the Nix store | Would publish credentials world-readable in `/nix/store` |
| Emailing journal text or tracebacks | Email is an off-host channel; only closed-vocabulary content may leave |
| `COPY FROM PROGRAM`, superuser grants or untrusted-language helpers for disk checks | They would break the least-privilege loader boundary |
| Resolutions that drop orders out of the completion verdict | Would weaken the RPT-04 proof; resolutions are report-only |
| Dashboard or management UI | Prove further operations before adding abstractions |

## Traceability

Which phases cover which requirements. Updated during roadmap creation.

| Requirement | Phase | Status |
|-------------|-------|--------|
| PKG-01 | Phase 11 | Complete |
| PKG-02 | Phase 11 | Complete |
| PKG-03 | Phase 12 | Complete |
| RUN-01 | Phase 11 | Complete |
| RUN-02 | Phase 11 | Complete |
| RUN-03 | Phase 11 | Complete |
| RUN-04 | Phase 11 | Complete |
| RUN-05 | Phase 12 | Complete |
| MOD-01 | Phase 12 | Complete |
| MOD-02 | Phase 12 | Complete |
| MOD-03 | Phase 12 | Complete |
| MOD-04 | Phase 12 | Complete |
| MOD-05 | Phase 12 | Complete |
| MOD-06 | Phase 13 | Complete |
| MOD-07 | Phase 12 | Complete |
| CRED-01 | Phase 12 | Complete |
| CRED-02 | Phase 13 | Complete |
| OPS-05 | Phase 13 | Complete |
| NOTIF-01 | Phase 13 | Complete |
| NOTIF-02 | Phase 13 | Complete |
| NOTIF-03 | Phase 13 | Complete |
| RET-01 | Phase 11 | Complete |
| RET-02 | Phase 11 | Complete |
| RET-03 | Phase 11 | Complete |
| RET-04 | Phase 11 | Complete |
| DISK-01 | Phase 14 | Pending |
| DISK-02 | Phase 14 | Complete |
| DISK-03 | Phase 14 | Pending |
| BOOT-01 | Phase 14 | Complete |
| BOOT-02 | Phase 14 | Complete |
| BOOT-03 | Phase 14 | Pending |
| RES-01 | Phase 15 | Pending |
| RES-02 | Phase 15 | Pending |
| RES-03 | Phase 15 | Pending |

**Coverage:**
- v0.3 requirements: 34 total
- Mapped to phases: 34 (Phase 11: 10, Phase 12: 9, Phase 13: 6, Phase 14: 6, Phase 15: 3)
- Unmapped: 0 ✓

---
*Requirements defined: 2026-12-01*
*Last updated: 2026-12-04 after adding RET-04 (runs/ retention, D-214, decision D-216)*
