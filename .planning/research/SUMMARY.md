# Project Research Summary

**Project:** Vicmap Database
**Milestone:** v0.3 Scheduling
**Domain:** Unattended systemd scheduling of an existing fail-closed Python/GDAL/PostGIS batch pipeline, packaged as a Nix flake and NixOS module
**Researched:** 2026-11-30
**Confidence:** MEDIUM-HIGH (HIGH for Nix/systemd integration with existing code; MEDIUM for Exchange RBAC `Mail.Send` scoping and opnix, which need live checks)

## Executive Summary

v0.3 adds no new pipeline logic. It wraps the shipped v0.2 tools (`run_baseline.py`, `check_baseline.py`, `prune_staging.py`) in a hardened NixOS service and timer, and adds the supporting pieces for unattended use. Those pieces are a flake package, a NixOS module, one orchestrating entrypoint, failure-only email, artifact retention, a DB-disk gate, operator-resolved orders and a DB bootstrap. The best-fitting pattern is copy-and-wrap packaging (`stdenvNoCC.mkDerivation` + `makeWrapper` + `python3.withPackages`, flat layout kept), a `Type=oneshot` unit under a static system user with `StateDirectory`, and failure notification through a separate `OnFailure=` unit. No new Python dependencies or flake inputs are needed. Everything is pinned to the flake's own nixpkgs (`0ae2bc1`).

The riskiest points are trust and integration, not code volume. First, `Mail.Send` as an Entra application permission means "send as anyone in the tenant". The recommended mitigation is Exchange RBAC for Applications scoped to one sender mailbox, with no Entra `Mail.Send` consent. This is MEDIUM-HIGH confidence until a live 202/403 test passes, and it needs operator sign-off and Exchange admin action with a 30 min to 2 h propagation delay. Second, the app resolves `artifacts/`, `runs/` and `reports/` against the config file's directory, so the Nix-rendered TOML must be installed into the state dir as a real file. Third, the email and status paths must stay closed-vocabulary, because email is a new off-host egress for data that was designed to stay local and redacted. Fourth, the scheduled unit must be unable to hang silently (`TimeoutStartSec`) or nag forever on standing conditions such as an expired order awaiting a zip, which is why 999.3 matters for email usefulness.

Recommended approach: build in dependency order. Package and orchestrator first, then the module, then retention and the DB-disk gate. Failure email follows, with the Exchange admin work started on day one in parallel because of the propagation delay. DB bootstrap and resolved orders come last, with resolved orders droppable. Several decisions are explicitly operator calls, listed under Gaps and Open Operator Decisions: Mail.Send topology, DB co-location, step order, and automating `prune_staging` (which reverses D-168).

## Key Findings

### Recommended Stack

Full detail in `.planning/research/STACK.md`. All changes are Nix and systemd-side plus one new Python module (`vicmap_acquire/notify.py`). The Python runtime is unchanged.

**Core technologies:**
- `stdenvNoCC.mkDerivation` + `makeWrapper` + `python3.withPackages` (`packages.default`): keeps the flat top-level-module layout (scripts import each other), bakes `PROJ_DATA` and `PATH` (gdal) into per-CLI wrappers, shares one `pythonEnv` with the devShell. Rejected: `buildPythonApplication` (needs a restructure), `-I` isolated mode (breaks sibling imports). Add `ps.requests` explicitly.
- `nixosModules.default` in flake-parts' top-level `flake = {}`: `pkgs.formats.toml` for `settings`, leaf-level `lib.mapAttrsRecursive (_: lib.mkDefault)` so a partial user override does not drop all defaults, an explicit `systemd.timers` (not `startAt`) with `Persistent=true`, build-time `systemd-analyze calendar` validation.
- Fixed static system user + `StateDirectory=vicmap-database` (0750, `UMask=0027`), not `DynamicUser`: the drop folder is operator-written and state is long-lived.
- Secrets: `environmentFile` (default, `types.str`, never a store path) and optional opnix via `LoadCredential=` plus an allow-listed wrapper exporting the five existing env var names. Do not put the unit in opnix's `services` list (change-restart would launch a batch). Do not import opnix's module from ours.
- Failure email: python-o365 2.1 `Message.send()` from a new `vicmap_acquire/notify.py` (sibling of `GraphMailbox`, which stays read-only), triggered by systemd `OnFailure=` on a separate notify unit. `Message.send()` returns `False` on 4xx/5xx instead of raising, so check the return value.
- Hardening block starting set (`ProtectSystem=strict`, `NoNewPrivileges`, empty `CapabilityBoundingSet`, `RestrictAddressFamilies` incl. `AF_UNIX`, `Nice`/`IOSchedulingClass=idle`). `MemoryDenyWriteExecute` stays OFF until a VM test proves GDAL/PROJ/pyogrio/psycopg run under it.
- DB free space: PostgreSQL has no free-space SQL function and `pg_ls_dir`/`pg_stat_file` cannot yield one. Ladder: local `statvfs` via existing `[batch] free_space_check_paths`, then the `system_stats` extension (`pg_sys_disk_info()`, `monitor_system_stats` grant) for a remote DB, then a configured size budget (`database_max_bytes` vs `pg_database_size()`) labelled `budget`, never `free`. Never `COPY FROM PROGRAM` or untrusted-language helpers.
- DB bootstrap: `ensureDatabases`/`extensions` for local NixOS PG, plus a `postgres`-user oneshot running idempotent provisioning SQL; `CREATE DATABASE` guarded with psql `\gexec`; passwords via psql variables or `\getenv`, never the store or argv.

**Version baseline** (locked nixpkgs): Python 3.14.7, GDAL 3.13.2, PROJ 9.8.1, pyproj 3.7.2, pyogrio 0.13.0, psycopg 3.3.4, PostgreSQL 18.6, systemd 261.1, python-o365 2.1, opnix locked at `0ea3a9e` (v0.12.0 available, optional).

### Expected Features

Full detail in `.planning/research/FEATURES.md`.

**Must have (table stakes):**
- `packages.default`, `nixosModules.default`, `enable`/`package`, `scheduler.{onCalendar,user,persistent}`, `settings` to TOML (no secrets in settings, enforced by assertion), StateDirectory, drop folder via tmpfiles, `environmentFile`, hardened unit, `Type=oneshot` with explicit `TimeoutStartSec`.
- One orchestrating entrypoint that runs batch, check and prune, always runs all steps after preflight, aggregates exit codes and fails the unit if any step failed.
- Failure-only email via `OnFailure=` (also catches timeout/OOM/SIGKILL), fixed-shape redacted plain-text body, `saveToSentItems=false`, send failure never masks the job failure.
- 999.6 keep-last-N superseded-zip retention (locked, strict-name matching, symlink-proof, dry-run, minimum-age floor).
- 999.5 DB-disk gate wired for the co-located case; replace the hard-coded `database_free_space: "not_checked"`.
- 999.2 DB bootstrap, two-tier: `createLocally` for a local DB plus a `--check` precondition mode for a remote or manual DB.
- 999.3 operator-resolved orders: append-only, bound to the evidence fingerprint (copy the `--accept-review ORDER:FP` precedent), closed reasons, report-only.

**Should have (differentiators):**
- Bounded in-unit retry (`Restart=on-failure`), only after a VM test proves `OnFailure=` still fires after the start limit.
- Alert de-duplication by failure fingerprint with re-notify interval (fail open), `extraNotifyUnits` passthrough, `randomizedDelaySec`, operator wrapper command (runs as the service user, shares the run lock), NixOS eval and VM `checks`, a single `run_finished` journal event.

**Defer / anti-features:**
- Success or recovery emails (out of scope by project decision), a dashboard or UI, remote-DB `plpython3u` helper, fortnightly skip guard, `DynamicUser`, secrets in `settings` or the store, emailing journal text, unattended deletion of failed-run evidence.

### Architecture Approach

Full detail in `.planning/research/ARCHITECTURE.md`. Timer starts `vicmap-database.service` (oneshot) which runs one Python orchestrator; on failure systemd starts a separate `vicmap-database-notify.service` that reads a status file and sends one email. Each existing CLI runs as a subprocess so its exit-code contract, lazy-import discipline (INV-06) and SIGTERM handling are preserved. The orchestrator forwards output to the journal and keeps only `failure` JSON lines that re-validate against the closed `Stage`/`ReasonCode` enums, which is the only content that can reach the status file or email.

**Major components:**
1. `flake.nix` (modified): shared `pythonEnv`, `packages.default`, `flake.nixosModules.default`, `checks`.
2. `nix/module.nix` (new): options, TOML rendering, timer, service, notify unit, optional bootstrap unit, hardening.
3. `run_scheduled.py` + `vicmap_acquire/scheduled.py` (new, Python orchestrator): preflight (load all configs), steps as subprocesses with injected `runner`/`clock`, `last-run.json`, aggregate exit. Testable offline, which a shell wrapper is not. Alternative (STACK): a `writeShellApplication` ~20-line script. It gives shellcheck but is untested glue for exit-code aggregation, failure-line capture and SIGTERM handling, so Python is preferred.
4. `prune_artifacts.py` + `artifact_prune.py` (new): 999.6 retention, list by default, `--yes` to act, holds the run file lock, no DB driver.
5. `notify.py` (`GraphMailer`) + `notify_failure.py` (new): closed-vocabulary email from `last-run.json`; separate credential env names.
6. `config.py`, `batch.py`, `batch_local.py`, `report.py`, `evidence.py`, `audit.py` (small additive changes): optional `[notify]`/`[retention]` sections and DB-disk keys, `db_space_ok` closure beside `extra_space_ok`, new reasons (budget them: 1-3), `order_resolutions` read/record.
7. `db/` SQL (append-only to audit v2; bootstrap script plus idempotent loader provisioning; text-pinned tests updated deliberately).

**Config path resolution (settled):** `config.py:442/513` uses `path.parent.resolve()`. Install the rendered TOML into the state dir as a real 0640 file at `ExecStartPre` and pass an absolute `--config`. A symlink would in fact resolve to the state dir at that line, so ARCHITECTURE's symlink and PITFALLS' "symlink fails" claims are both discounted. The real-file approach is robust regardless of which is right. Also `WorkingDirectory=<state>` as a guard, never `--config` into `/nix/store`.

### Critical Pitfalls

Full detail in `.planning/research/PITFALLS.md` (25 items). Top five for roadmap planning:

1. **`Mail.Send` is "send as anyone in the tenant".** Use Exchange RBAC for Applications scoped to the one sender mailbox, remove any Entra `Mail.Send` consent (Entra and RBAC grants are a union, so an Entra grant nullifies the scope), wait 30 min to 2 h for propagation, and require a live acceptance test (202 as the scoped mailbox, 403 as another). Never describe the existing Mail.Read credential as scoped (standing project rule: read-only but tenant-wide).
2. **Secrets reaching `/nix/store` or argv.** `environmentFile` typed `str` with a not-in-store assertion, no secrets in `settings` (reject key names matching secret/password/token), no `Environment=` values, no `builtins.readFile`, psql password via variable not argv. Add a flake `checks` that greps the closure and rendered TOML for planted secret values.
3. **Failure path shares fate with the failure, and a hung run never notifies.** Explicit `TimeoutStartSec` (size from a measured baseline; the first full run is ~28 GB and takes hours, so do it by hand first), email from a separate `OnFailure=` unit with its own credential and no `OnFailure=` of its own (no loop), and a `last_success` timestamp for external staleness monitoring. Failure-only email cannot detect a timer that never fired; record this as an accepted gap.
4. **Email leaks data or feeds back into the inbox scan.** Body from re-validated closed-vocabulary fields only, plain text, no host, paths, URLs, senders, subjects or message IDs, no journal text; test with an independent differential/fuzz oracle. Do not send from or to `automations@`, which the inventory scans: self-sent mail would be re-read and could create phantom order references (the SFVT7C class).
5. **Standing conditions cause permanent nagging.** An expired order with no zip makes `check_baseline` exit 1 every run. Define the exit contract before wiring email (hard failure mails; standing operator action and `batch_lock_held` do not), dedupe by fingerprint failing open, set `restartIfChanged = false` so a rebuild does not kill a multi-hour batch, order `After=` plus `Wants=` network-online, secrets and tailscale, use `EnvironmentFile` without the `-` prefix and check env content before the batch. opnix exits 0 on a missing token, so a dependent unit can start with no secrets.

Other pitfalls worth carrying into plans: retention must only touch `superseded-*`, order by parsed timestamp not mtime, delete zip+sidecar pairs under the run lock, never touch live `Order_*.zip`; every new `ReasonCode` is a deliberate three-place pin edit in `tests/test_evidence.py` plus a `_FAILURE_POLICY` row (budget 1-3); `--inventory-only` must stay DB-free (INV-06), so 999.3 annotations apply only to batch and completion reports; GDAL/PROJ only work with baked `PROJ_DATA`/`PATH`, so smoke-test with `env -i` from a non-repo cwd; journald rate limiting can drop evidence, so set `LogRateLimitIntervalSec=0` and `PYTHONUNBUFFERED=1`.

## Implications for Roadmap

Phase numbering continues from 11. The suggested structure has six phases. It follows ARCHITECTURE's build order with FEATURES' dependency notes folded in, and adds one cross-cutting instruction: start the operator-side Exchange work immediately.

### Phase 11: Package and Orchestrator Core
**Rationale:** Everything else references the package and the orchestrator's status file. Settles the biggest hidden coupling (config path) early, and proves GDAL/PROJ/psycopg resolve from a wrapper.
**Delivers:** `packages.default` with wrappers (`PROJ_DATA`, gdal on PATH), shared `pythonEnv`; `run_scheduled.py` + `scheduled.py` (preflight loading all config sections, config install, subprocess steps, validated failure-line capture, `last-run.json`, aggregate exit, `run_finished` event); offline tests with a fake runner.
**Addresses:** Orchestrating entrypoint, non-zero fails the unit, journal logging.
**Avoids:** Pitfalls 2 (store TOML), 14 (devShell-only env), 15 (vocabulary pins).

### Phase 12: NixOS Module (Timer, Service, Secrets, Hardening)
**Rationale:** Turns the package into the stated milestone goal. Delivers the unit that can run unattended with failures visible in the journal.
**Delivers:** `nixosModules.default`, `services.vicmap-database.*`, TOML rendering with `mkDefault` leaf merge, static user, StateDirectory, drop dir, `environmentFile` (and optional opnix via `LoadCredential`), explicit timer with `Persistent=true`, `TimeoutStartSec`, `restartIfChanged=false`, ordering, hardening baseline, `checks` (module eval, TOML validated by the real loaders, closure secret grep, `systemd-analyze calendar`), NixOS VM test.
**Avoids:** Pitfalls 1, 2, 9, 12, 13, 16, 19, 20, 21.

### Phase 13: Retention and DB-Disk Gate (999.6, 999.5)
**Rationale:** Reduces the failure modes that would otherwise email on day one. Independent of each other but both must exist before the unit can be trusted unattended. Share the same orchestrator step wiring and module options.
**Delivers:** `prune_artifacts.py` + orchestrator step; `[retention]` and DB-disk config keys; `db_space_ok` beside `extra_space_ok`, new reason, report `database_free_space` value; scheduled `prune_staging` step (subject to D-168 sign-off); module options.
**Avoids:** Pitfalls 7, 8, 10; ARCHITECTURE anti-pattern 6 (`statvfs` on an untraversable path).

### Phase 14: Failure Email (OPS-05)
**Rationale:** Depends on the status file (Phase 11) and units (Phase 12). Gated by operator sign-off on `Mail.Send` scoping, which should be obtained and executed in parallel from the start of the milestone because of propagation delay. Notification is also most useful after Phase 13 reduces noise sources.
**Delivers:** `notify.py` `GraphMailer`, `notify_failure.py`, `[notify]` section, notify unit with its own credential and `OnFailure=` wiring, closed-vocabulary body with differential/fuzz leak test, live 202/403 acceptance record.
**Avoids:** Pitfalls 3, 4, 5, 6, 18, 24.

### Phase 15: DB Bootstrap (999.2)
**Rationale:** Not needed for the already-provisioned work server, so it can follow the email. Needed for fresh servers and so a new audit table (999.3) deploys without a by-hand superuser step. If a fresh server is the real first target, move it ahead of Phase 13.
**Delivers:** Idempotent provisioning SQL (guarded role creation, `\gexec` for `CREATE DATABASE`, password via psql variable), optional default-off `vicmap-database-provision.service` for local PG, `--check` precondition for remote PG, updated structural SQL tests.
**Avoids:** Pitfalls 1, 17.

### Phase 16: Operator-Resolved Orders (999.3)
**Rationale:** Lowest-value, only new DDL, most independent, so schedule last and keep it droppable. It is also the release valve against permanent check failures, so if the first unattended runs show standing-condition noise, promote it ahead of Phase 14 or 15 (FEATURES argues it should land before or with email; ARCHITECTURE places it last).
**Delivers:** Append-only `vicmap_audit.order_resolutions` (appended to audit v2, `SELECT, INSERT` grants), `resolve_order.py` using a fresh authenticated scan, fingerprint-bound closed-reason resolutions, `resolved_actions` in batch and completion reports, mutant/differential tests proving no load decision or verdict denominator changes.
**Avoids:** Pitfall 11.

### Phase Ordering Rationale

- Package then orchestrator then module is forced by dependency (module references the package; notifier reads the orchestrator's status file).
- Retention and the DB-disk gate precede email so the first unattended runs do not self-inflict avoidable failures.
- Bootstrap precedes 999.3 so a new audit table can be deployed unattended.
- Exchange RBAC is an operator task with a 30 min to 2 h cache delay; start it at milestone kickoff, do not let it block Phases 11-13.
- Roadmapper decision point: Phase 16 versus 14 ordering. Recommended: keep as above, but treat the first unattended run's noise as the trigger to promote Phase 16.

### Research Flags

Phases likely needing deeper research or a spike during planning (`/gsd-plan-phase --research-phase <N>`):
- **Phase 12:** hardening against real GDAL/pyogrio/psycopg (`MemoryDenyWriteExecute`, `SystemCallFilter`, `ProtectSystem=strict` write paths), opnix `LoadCredential` wiring against the locked rev, `Restart=on-failure` with `OnFailure=` and `MONITOR_*` on systemd 261.1 (VM test).
- **Phase 13:** DB-disk gate needs a spike: measure real order sizes and swap peak, confirm whether the DB is co-located, and the real server's Postgres filesystem layout (and `system_stats` if remote). Plan the new `ReasonCode` pin edits.
- **Phase 14:** operator action plus live verification (RBAC propagation, 202/403 acceptance test, `Message.send()` behaviour with app-only auth), and the redaction fuzz oracle.
- **Phase 16:** verdict-adjacent changes need a differential oracle with mutants, as in Phases 6 to 10.

Phases with standard patterns (skip research-phase):
- **Phase 11:** copy-and-wrap packaging and an injected-seam Python CLI are established; verify with the `env -i` smoke test rather than research.
- **Phase 15:** well-understood psql idioms; the work is deliberate edits to text-pinned SQL tests.

## Confidence Assessment

| Area | Confidence | Notes |
|------|------------|-------|
| Stack | HIGH | Versions verified by offline `nix eval` against the pinned nixpkgs; module idioms read from nixpkgs source; opnix read at locked rev and `main`. RBAC `Mail.Send` scoping is MEDIUM-HIGH (official docs, one contradicting community answer, live negative test required); `system_stats` MEDIUM-HIGH. |
| Features | MEDIUM-HIGH | Repo facts first-hand; systemd/NixOS/Exchange idioms well documented; `Restart=` on oneshot and `MONITOR_*` variables flagged for VM verification. opnix integration was LOW in FEATURES but upgraded to HIGH in STACK after reading module source. |
| Architecture | HIGH for integration with existing code, MEDIUM for external systems | Code read at HEAD with file and line citations; opnix env-file format and Exchange scoping to verify in-phase. |
| Pitfalls | HIGH | Official docs fetched and repo code read; items tagged MED/LOW are marked "verify" and should become live checks or Nix `checks`. |

**Overall confidence:** MEDIUM-HIGH.

### Gaps to Address and Open Operator Decisions

Source-conflict resolutions already applied above: config path (install real 0640 file, pass absolute `--config`); orchestrator language (Python preferred, shell is the noted alternative).

**Operator decisions required (surface before or during the phase named):**

1. **Mail.Send topology (Phase 14; blocking sign-off).** Options:
   - Same app registration with RBAC-scoped `Mail.Send` (STACK's recommendation; documented model is org-wide Mail.Read in Entra plus scoped Mail.Send in RBAC; no new secret), or a separate send-only app with its own credential (ARCHITECTURE, FEATURES and PITFALLS prefer; keeps the send secret out of the batch process, which parses untrusted archives; costs one more secret and credential pair).
   - Sender: `automations@` (STACK) or a dedicated alerts or shared mailbox (PITFALLS, FEATURES). Do not send from or to the scanned inbox (self-sent mail is re-read by the inventory and can create phantom order references).
   - Do not consent `Mail.Send` in Entra under either option.
   - Acceptance: live test, 202 for the scoped mailbox and 403 for another; allow 30 min to 2 h propagation. If scoping fails, fallback is an Application Access Policy. Optionally verify a transport-rule recipient limit (MED).
   - Recommendation: separate send-only app plus dedicated alerts mailbox, as the structurally safer choice; same-app is acceptable if the operator accepts one secret for read and send.
2. **DB-disk check mechanism (Phase 13, 999.5).** Local `statvfs` on `/var/lib/postgresql` (works for the co-located case; do not stat the versioned subdirectory and do not add the service user to group `postgres`), versus remote `system_stats` extension, versus a budget ladder (`database_max_bytes`, labelled `budget`). Whether the database is co-located with the service is an open operator question; if not co-located, the local `statvfs` measures the wrong disk (PITFALLS 10). Calibrate the threshold from measured sizes (28 GB / 78 tables), not guessed.
3. **Step order (Phase 11/13).** ARCHITECTURE proposes retention first, then batch, check, staging prune (self-healing from disk-full skips). The milestone text is literally batch, check, then prune. PITFALLS argues prune only after a clean batch. Open operator question; the step list is data, so the change is one line. Note FEATURES also requires the check to run after a failed batch.
4. **Automating `prune_staging.py` (Phase 13) reverses D-168** ("never run automatically") and needs sign-off. Recommended default `--older-than 7d`, not 24h, so failure evidence survives long enough to read the email and inspect.
5. **Retention defaults (Phase 13):** `keep` (proposed 2) and whether to also age out `reports/`; leftover `runs/` folders stay report-only.
6. **Should a resolution ever exclude an order from the completion verdict?** Recommended no (report-only); doing so weakens RPT-04.

**Other gaps to handle at plan or execution time:**
- Exact CLI flags and exit-code semantics for the orchestrator (`run_baseline.py`, `check_baseline.py`, `prune_staging.py`) to be confirmed against the code at planning.
- Distinct exit status or handling for `batch_lock_held` so a manual overlap does not email as a hard failure.
- `TimeoutStartSec` and the first-run procedure: do the first baseline by hand and measure; do not let a `Persistent=true` timer trigger the first full load.
- Failure-only email cannot detect a timer that never fired; accept and document, with a `last_success` timestamp for external monitoring.
- New vocabulary: decide events, stages and reasons per phase up front (pins of 24 stages and 93 reasons, three assertions each); event-vocabulary tests also need checking for new `SuccessEvent` names.
- `report.py` `database_free_space` schema change: check whether any consumer pins the field set before deciding on a schema version bump.
- Notify-body data: a cleanly decided source (`last-run.json` preferred over journal reading, to avoid the `systemd-journal` group).
- Closure duplication: the module may bring two nixpkgs generations; document `inputs.nixpkgs.follows` as opt-in and re-run the live grid check if a consumer sets it.

## Sources

### Primary (HIGH confidence)
- Repo at HEAD: `flake.nix`, `vicmap.toml`, `vicmap_acquire/{config,graph,batch,batch_local,batch_plan,completion,completion_runtime,operator_zip,runlock,audit,report,evidence,staging}.py`, `run_baseline.py`, `check_baseline.py`, `prune_staging.py`, `db/provision_*.sql`, `tests/test_evidence.py`, `.planning/PROJECT.md`, `.planning/ROADMAP.md`
- Pinned nixpkgs source (`0ae2bc1`): postgresql module, `pkgs.formats.toml`, `system_stats` package, testers; offline `nix eval` for the version baseline
- opnix `nix/module.nix` at locked rev `0ea3a9e` and `main`
- python-o365 v2.1 `O365/message.py` (`Message.send`, `/sendMail`, `saveToSentItems`, returns `False` on error)
- Microsoft Learn, RBAC for Applications in Exchange Online (page updated 2026-10-27): replaces Application Access Policies, additive with Entra grants, 30 min to 2 h cache, `Test-ServicePrincipalAuthorization`
- Microsoft Graph `user: sendMail`
- PostgreSQL admin function and predefined-role docs (no free-space function; `pg_ls_dir`/`pg_stat_file` superuser-only)
- systemd.exec(5), systemd.timer(5): `EnvironmentFile`, `StateDirectory`, `DynamicUser`, `Persistent`

### Secondary (MEDIUM confidence)
- EnterpriseDB `system_stats` upstream README (`pg_sys_disk_info`, `monitor_system_stats`)
- NixOS RFC 42 and freeform-modules docs (settings pattern)
- opnix v0.12.0 CHANGELOG/docs (`templates`; docs lag code)
- systemd `OnFailure=` `MONITOR_*` variables (>= 249), `Restart=` on `Type=oneshot` (244+), NixOS `wantedBy = [ "timers.target" ]`, `restartIfChanged`: established behaviour, not re-fetched

### Tertiary (LOW confidence, needs validation)
- One Microsoft Q&A answer (Sept 2025) that Exchange scopes do not constrain Graph app-only calls: contradicts the official docs; the live negative probe settles it
- Transport-rule recipient limit for the sender mailbox: unofficial source, test it
- Behaviour of an `export` prefix in a systemd `EnvironmentFile`: unverified, test empirically

---
*Research completed: 2026-11-30*
*Ready for roadmap: yes*
