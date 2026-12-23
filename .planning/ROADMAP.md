# Roadmap: Vicmap Database

## Milestones

- ✅ **v0.1 End-to-End Vicmap Import Proof** — Phases 1–5, 05.1 (shipped 2026-09-30) — [archive](milestones/v0.1-ROADMAP.md)
- ✅ **v0.2 Load All Layers** — Phases 6–10 (shipped 2026-11-30) — [archive](milestones/v0.2-ROADMAP.md)
- 🚧 **v0.3 Scheduling** — Phases 11–15 (in progress)

## Phases

<details>
<summary>✅ v0.1 End-to-End Vicmap Import Proof (Phases 1–5, 05.1) — SHIPPED 2026-09-30</summary>

- [x] Phase 1: Trusted Graph Acquisition (14/14 plans) — completed 2026-09-23
- [x] Phase 2: Safe Geospatial Discovery (9/9 plans) — completed 2026-09-17
- [x] Phase 3: Validated PostGIS Staging (6/6 plans) — completed 2026-09-22
- [x] Phase 4: Transactional Publication and Access (6/6 plans) — completed 2026-09-25
- [x] Phase 5: Approved Legacy Cleanup (0/0 plans, satisfied by manual cleanup) — completed 2026-09-28
- [x] Phase 05.1: Address tech debt: publish resume path (#16) (INSERTED, 5/5 plans) — completed 2026-09-29

</details>

<details>
<summary>✅ v0.2 Load All Layers (Phases 6–10) — SHIPPED 2026-11-30</summary>

- [x] Phase 6: Inbox Inventory, Classification and Report (7/7 plans) — completed 2026-11-04
- [x] Phase 7: Audit Foundation and Legacy Adoption (6/6 plans) — completed 2026-11-09
- [x] Phase 8: Operator-Supplied Zip Ingestion (5/5 plans) — completed 2026-11-18
- [x] Phase 9: Batch Orchestrator (11/11 plans) — completed 2026-11-27
- [x] Phase 10: Baseline Completion Report (5/5 plans) — completed 2026-11-30

</details>

### 🚧 v0.3 Scheduling (In Progress)

**Milestone Goal:** The repo can be added as a flake input on the server, where `services.vicmap-database` options produce a hardened systemd timer. The timer runs retention, the batch, the completion check and the staging prune unattended, and failures arrive by email.

- [x] **Phase 11: Packaged Scheduled Run** - One packaged `run_scheduled` command runs retention, the batch, the completion check and the staging prune outside the dev shell, with a documented exit contract, `last-run.json` and a `run_finished` event (completed 2026-12-07)
- [x] **Phase 12: NixOS Module** - `services.vicmap-database` produces a hardened timer and oneshot service under a static user, with TOML settings, secrets kept out of the store, an operator wrapper, offline flake checks and a VM test (completed 2026-12-11)
- [x] **Phase 13: Scoped Credential and Failure Email** - A project-owned app registration scoped to `automations@` by Exchange RBAC sends exactly one safe, closed-vocabulary failure email per failed run (completed 2026-12-16)
- [ ] **Phase 14: Database Server Readiness** - The batch refuses to load into a database whose disk cannot hold the order (same-host or remote), and a fresh server can be provisioned idempotently
- [ ] **Phase 15: Operator-Resolved Orders** - Operator can mark inventory orders resolved (auditable, evidence-bound, report-only), so a resolved standing action stops failing the scheduled run

## Phase Details

### Phase 11: Packaged Scheduled Run

**Goal**: The operator can run one packaged command that performs a complete unattended cycle (artifact and report retention, batch, completion check, staging prune) from any directory outside the dev shell, and gets a correct exit status and a machine-readable outcome.
**Depends on**: Nothing (first phase of v0.3; builds on the shipped v0.2 CLIs)
**Requirements**: PKG-01, PKG-02, RUN-01, RUN-02, RUN-03, RUN-04, RET-01, RET-02, RET-03, RET-04
**Success Criteria** (what must be TRUE):
  1. From a non-repo directory under `env -i`, every packaged CLI (`run_baseline`, `check_baseline`, `ingest_zip`, `prune_staging`, `show_audit`, `run_scheduled` and the new retention tool) starts with GDAL on PATH and `PROJ_DATA` including the vendored ICSM grid. The dev shell and the package share one Python environment, so the tests exercise the dependency set the service runs
  2. `run_scheduled` runs retention, then the batch (including the drop folder), then the completion check, then the staging prune, in that order. When a step hard-fails, the later steps still run and the command exits non-zero
  3. An order awaiting an operator zip and an overlapping run that finds `batch_lock_held` follow a documented exit contract and are not reported as hard failures, while an injected hard failure in any step exits non-zero
  4. Every run that holds the scheduled lock leaves an atomic `last-run.json` (a run standing down on that lock leaves the holder's file untouched) with per-step outcomes, only closed-vocabulary failure codes and validated order IDs, and a `last_success` timestamp that external monitoring can read for staleness. The journal gets exactly one closed-vocabulary `run_finished` event carrying no secrets, hosts, paths, URLs or mail metadata
  5. The run keeps only the last N superseded zips per order (default 2). It deletes only strictly-named `superseded-<ts>` directories holding exactly the expected zip and sidecar, never a live `Order_*.zip`, never through a symlink, under the run lock, with a dry run available. It deletes report directories older than N days (default 90) and prunes staging older than N days (default 14, an operator-approved reversal of D-168 for scheduled runs only)

**Plans**: 10/10 plans complete

Plans:
**Wave 1**
- [x] 11-01-PLAN.md — Tracer: run_scheduled end to end (step table, live runner, fail-closed classifier, last-run.json, run_finished), then locks, preflight and last_success carry-forward (wave 1)

**Wave 2** *(blocked on Wave 1 completion)*
- [x] 11-02-PLAN.md — Ship the [scheduled] defaults in vicmap.toml, pin the loader contract and the symlinked config root, git-ignore the state files (wave 2)
- [x] 11-03-PLAN.md — prune_artifacts: superseded-zip and report retention with an independent oracle, retention vocabulary and reason-code pins (wave 2)
- [x] 11-04-PLAN.md — Exit contract: complete classification tables and aggregate, differential oracle with mutants, real-CLI contract tests (wave 2)

**Wave 3** *(blocked on Wave 2 completion)*
- [x] 11-05-PLAN.md — runs/ retention (D-214) behind an operator decision on run-directory evidence; record the new requirement (wave 3, checkpoint)
- [x] 11-06-PLAN.md — Standing-condition clocks and escalation (standing.json) with an oracle; SIGTERM forwarding and the killed outcome (wave 3)
- [x] 11-07-PLAN.md — packages.default: shared pythonEnv, one vicmap- wrapper per CLI, env -i smoke test (wave 3)

**Wave 4** *(gap closure, UAT test 2: G-11-2a / review WR-01)*
- [x] 11-08-PLAN.md — Only the .scheduled.lock holder writes last-run.json: stand-down write gate, interleaving and boundary tests, D-200/RUN-03/SC4 amended, WR-01 fixed (wave 4)

**Wave 5** *(blocked on Wave 4 completion; G-11-2b / review WR-02)*
- [x] 11-09-PLAN.md — Classifier checks retention and staging closing mode and policy against the STEPS row (Step.closing, expected_closing); cycle, stub and real-CLI tests (wave 5)

**Wave 6** *(blocked on Wave 5 completion; G-11-2b / review WR-02)*
- [x] 11-10-PLAN.md — Differential oracle gains wrong-request scenarios, an echo-back mutant and anchors; F2 row amended, WR-02 fixed (wave 6)
**Research flag**: No. Copy-and-wrap packaging and an injected-seam Python CLI are established; prove them with the `env -i` smoke test. Settle in discuss-phase: the standing-condition exit contract (does an awaiting-zip order exit 0, or a distinct code mapped to success, so Phase 15's resolved orders have something to remove), the step list as data, and the `last-run.json` schema (versioned, because Phase 13 reads it).

### Phase 12: NixOS Module

**Goal**: The operator can add this repo as a flake input, enable `services.vicmap-database`, and get a hardened systemd timer that runs the scheduled run as a dedicated service user, with secrets kept out of the Nix store, proven by offline checks and a VM test.
**Depends on**: Phase 11. Operator prerequisite: the new app registration from CRED-02 exists with Mail.Read granted by Exchange RBAC (start at milestone kickoff; 30 min to 2 h propagation), so the first live run on the server does not use the old tenant-wide credential
**Requirements**: PKG-03, RUN-05, MOD-01, MOD-02, MOD-03, MOD-04, MOD-05, MOD-07, CRED-01
**Success Criteria** (what must be TRUE):
  1. Enabling `services.vicmap-database` with a raw `scheduler.onCalendar` yields a timer (`Persistent` configurable) and a hardened `Type=oneshot` unit with an explicit `TimeoutStartSec`, `restartIfChanged = false`, ordering after network-online, secrets and (optionally) Tailscale, and unthrottled journal logging. It runs as the static `vicmap-database` user (or `scheduler.user`) with state under `/var/lib/vicmap-database`, including an operator-writable drop folder
  2. Overriding one `settings` key keeps every other default. The rendered TOML stays immutable in the Nix store and is reached through the `/var/lib/vicmap-database/vicmap.toml` symlink, so relative state directories resolve under the state directory, pinned by a regression test. Evaluation rejects a secret-looking `settings` key and an `environmentFile` that is a store path
  3. Secrets come from `environmentFile` by default, or from opnix secret files through `LoadCredential=` when `opnix.enable` is set, under the same env var names the code reads today. The unit is not in opnix's restart-on-change list, and a planted secret value never appears in the closure, the rendered config or argv
  4. `nix flake check` passes offline (module evaluation, rendered TOML validated by the real config loaders, `systemd-analyze calendar`, planted-secret grep, `env -i` smoke run of a packaged CLI). A NixOS VM test boots the module, starts the timer and the unit, and proves the service user, the state layout and the hardening
  5. On the real server, the `vicmap-database` wrapper runs any CLI as the service user against the service's state directory and config, shares the run lock and leaves no root-owned files. A hand-started `systemctl start vicmap-database` completes with journal output and `last-run.json`, reading the inbox with the new scoped credential

**Plans**: 6/6 plans complete

Plans:
**Wave 1**
- [x] 12-01-PLAN.md — Python: `.batch.lock` stand-down leaves state as found (D-230), report files and `standing.json` 0640 (D-232), D-229 closed as evidence (D-231) (wave 1)
- [x] 12-02-PLAN.md — Tracer: `nixosModules.default` end to end in a VM (user, state, `L+` symlink, timer, one unit run to `last-run.json`), plus settings-merge and real-loader TOML checks (wave 1)

**Wave 2** *(blocked on 12-02)*
- [x] 12-03-PLAN.md — Hardened shared sandbox, scheduling/ordering/state options, build-time calendar check, MOD-04 assertions, with unit-verify, module-eval, calendar and module-assertions checks (wave 2)

**Wave 3** *(blocked on 12-03)*
- [x] 12-04-PLAN.md — Operator wrapper (RUN-05), opnix `LoadCredential` secret source (CRED-01), planted-secret scan, `env -i` smoke, `nix flake check` (wave 3)

**Wave 4** *(blocked on 12-01 and 12-04)*
- [x] 12-05-PLAN.md — VM test: real GDAL/pyogrio/PROJ/psycopg under the sandbox, operator access, wrapper parity and shared lock, opnix stub, planted-value absence (wave 4)

**Wave 5** *(blocked on 12-05; operator checkpoint)*
- [x] 12-06-PLAN.md — SC5 live run on the work server: runbook with the D-233 drop step, hand-started unit with the scoped credential, evidence (wave 5, checkpoint)
**Research flag**: Yes. Hardening against real GDAL, pyogrio and psycopg (`MemoryDenyWriteExecute` and `SystemCallFilter` stay off unless the VM test proves them, per SCHED-F2); `ProtectSystem=strict` write paths; opnix `LoadCredential` wiring against the locked rev `0ea3a9e`; sizing `TimeoutStartSec` from a measured baseline runtime.

### Phase 13: Scoped Credential and Failure Email

**Goal**: When a scheduled run fails, the operator receives exactly one safe, closed-vocabulary email sent from `automations@` through a project-owned app registration whose mail access is scoped to that one mailbox.
**Depends on**: Phase 11 (exit contract and `last-run.json`), Phase 12 (units and state directory). Operator prerequisite: Exchange RBAC for Applications scoped to `automations@` for Mail.Read and Mail.Send, with no Entra consent, in place before the live acceptance test (30 min to 2 h propagation)
**Requirements**: CRED-02, OPS-05, NOTIF-01, NOTIF-02, NOTIF-03, MOD-06
**Success Criteria** (what must be TRUE):
  1. A live acceptance test, run after propagation, shows that with the new app registration read and send as `automations@` succeed, and read and send as another mailbox are refused (403). No Entra Mail.Read or Mail.Send consent exists, and the old tenant-wide credential is no longer used by this project
  2. A failing scheduled run, including a timeout, OOM or kill, makes a separate `OnFailure=` unit send one plain-text email from `automations@` to `services.vicmap-database.notify.recipients`. A successful run sends nothing
  3. The email is built only from re-validated closed-vocabulary codes, validated order IDs, counts, the report directory name, the last-success time and fixed operator pointers. It never contains secrets, hosts, paths, URLs, senders, subjects, message IDs or journal text, proven by an independent differential/fuzz oracle
  4. Sending cannot loop or mask a failure: `saveToSentItems=false`, the module rejects `automations@` as a recipient, the notify unit has no `OnFailure=` of its own, and a failed send is logged without changing the job's failure status. A repeated failure with the same fingerprint is not re-sent until the re-notify interval passes, and if de-duplication itself errors the email is still sent
  5. After the bounded retries (`Restart=on-failure` with a start limit) are exhausted, the failure notification still fires once, proven by a VM test

**Plans**: 6/6 plans complete

Plans:
**Wave 1**
- [x] 13-01-PLAN.md — Tracer: `invocation_id` in `last-run.json` (D-240), `vicmap-notify-failure` sends one Text email through `GraphMailer` with `saveToSentItems=false`, fresh/stale/unknown trust decision, `[notify]` loader, packaging (wave 1)

**Wave 2** *(blocked on 13-01)*
- [x] 13-02-PLAN.md — Standing section, per-code hints with generic fallback and journal pointer (D-237, D-238); fingerprint de-dup with `notify-state.json` (D-246..D-249) (wave 2)
- [x] 13-04-PLAN.md — Tracer: `Restart=on-failure` + `RestartMode=direct`, timeout not retried, `vicmap-database-notify.service` via `OnFailure=`; `vm-notify` VM test (MOD-06) (wave 2)

**Wave 3** *(blocked on Wave 2 completion)*
- [x] 13-03-PLAN.md — Independent redaction fuzz oracle and de-dup oracle with mutants (NOTIF-01, NOTIF-03) (wave 3)
- [x] 13-05-PLAN.md — Evaluation assertions (mailbox never a recipient), unit/loader/opnix checks, build-time retry-window check (wave 3)

**Wave 4** *(blocked on 13-03 and 13-05; operator checkpoint)*
- [x] 13-06-PLAN.md — Old-credential guard, live 202/403 acceptance with a redacted record, operator run (CRED-02) (wave 4, checkpoint)
**Research flag**: Yes. Operator action plus live verification (RBAC propagation, the 202/403 acceptance record, `Message.send()` behaviour with app-only auth and its `False`-on-error return); `Restart=on-failure` with `OnFailure=` on systemd 261.1 (VM test); the redaction fuzz oracle design. The body must tolerate reason codes added later by Phases 14 and 15 (generic fallback pointer, pinned by a test).

### Phase 14: Database Server Readiness

**Goal**: The batch refuses to load an order into a database whose disk cannot hold it (database on the same host or remote), and a fresh server can be provisioned idempotently, without by-hand superuser steps or secrets in the Nix store.
**Depends on**: Phase 12 (module options and hardening). Phase 13 is not required, but ordering it after email keeps the closed vocabulary stable for the notify body
**Requirements**: DISK-01, DISK-02, DISK-03, BOOT-01, BOOT-02, BOOT-03
**Success Criteria** (what must be TRUE):
  1. For a database on the same host, the batch skips an order with a disk-space reason when the database filesystem lacks the configured free space, measured on a traversable path such as `/var/lib/postgresql` that is reachable under the unit's hardening. The report no longer says `database_free_space: not_checked`
  2. For a remote database, the operator can choose a `system_stats` check (`pg_sys_disk_info` through a monitor grant) or a configured size budget. A budget result is reported as `budget`, never as `free`
  3. A configured disk check that cannot be measured fails closed with a distinct reason and never silently passes
  4. On a fresh server, provisioning creates or checks the `vicmap` database (a re-run is a no-op) or fails early with a clear precondition message. The loader and reader role SQL is idempotent, with passwords arriving through psql variables from the credential files and never through the store, argv or rendered SQL
  5. With a local PostgreSQL, the operator can enable an optional, default-off provisioning unit that runs as `postgres` and creates the database, the PostGIS extension, the roles and the audit schema (including new audit tables) before the service runs. It is never part of the timer

**Plans**: 2/7 plans executed

Plans:
**Wave 1**
- [x] 14-01-PLAN.md — Tracer: `[database_disk]` local mode skips an order after unpack and before staging; two closed reasons (97 codes); strict loader; preflight; D-256 kept (wave 1)
- [x] 14-02-PLAN.md — Tracer: bootstrap `\gexec`, idempotent loader SQL with `\getenv` passwords, drift and precondition guards, verify SQL, packaged `vicmap-provision-db`, `provision-sql` sandbox check (wave 1)
- [ ] 14-03-PLAN.md — Work-server facts: layout (A2), K re-measure (A1), audit owner rule (A6); decided defaults record (wave 1, operator checkpoints)

**Wave 2** *(blocked on Wave 1 completion)*
- [ ] 14-04-PLAN.md — Tracer: budget mode end to end; system_stats mode; probes in `audit.py`; every probe fault unmeasurable (wave 2)
- [ ] 14-05-PLAN.md — Tracer: default-off `vicmap-database-provision.service` with `Requires=`/`After=`; assertions; `vm-provision` VM (fresh server, no-op re-run, drift, failure email, no password in logs) (wave 2)

**Wave 3** *(blocked on Wave 2 completion)*
- [ ] 14-06-PLAN.md — Tracer: batch.json `database_free_space` object and per-order gate rows (schema 2); classifier oracle; email hints (wave 3)
- [ ] 14-07-PLAN.md — Tracer: `databaseDisk.*` module options with the mode decided at evaluation; assertions; VM gate traversability and live system_stats (wave 3)
**Research flag**: Yes, for the disk gate. Spike first: measure real order sizes and swap peak, confirm whether the real database is co-located with the service and its Postgres filesystem layout, and check `system_stats` availability if it is remote. Plan the one to three new `ReasonCode` pin edits (three assertions each in `tests/test_evidence.py`, plus a failure-policy row). Bootstrap uses well-understood psql idioms (`\gexec`, psql variables) and needs no research, only deliberate edits to the text-pinned SQL tests.

### Phase 15: Operator-Resolved Orders

**Goal**: The operator can record that an inventory order needs no further action, auditably and bound to the evidence, without weakening the completion proof or letting an untrusted sender drive processing.
**Depends on**: Phase 11 (the exit contract that a resolved standing action leaves), Phase 14 (a provisioning path that deploys the new audit table)
**Requirements**: RES-01, RES-02, RES-03
**Success Criteria** (what must be TRUE):
  1. The operator can mark an inventory order resolved with a closed reason code (for example cancelled, phantom or zip already held). The resolution is recorded append-only in `vicmap_audit` with author and time, bound to the order's current evidence fingerprint
  2. A new trusted message for a resolved order changes the fingerprint and automatically re-opens the order's operator action, and an untrusted sender can never pre-resolve anything
  3. The batch and completion reports list resolved orders in a separate `resolved_by_operator` section, while the in-scope denominator and the verdict logic stay unchanged, proven by a differential oracle with mutants
  4. A resolved standing action no longer makes the scheduled run fail, while an unresolved one still follows the Phase 11 exit contract

**Plans**: TBD
**Research flag**: No external research. The change is verdict-adjacent, so plan a differential oracle with mutants as in Phases 6 to 10. `--inventory-only` must stay DB-free (INV-06), so resolutions annotate only the batch and completion reports. This phase is the most independent and can be dropped or promoted: if the first unattended runs show standing-condition noise that the Phase 11 exit contract does not absorb, promote it ahead of Phase 13 or 14.

## Progress

**Execution Order:**
Phases execute in numeric order: 11 → 12 → 13 → 14 → 15

| Phase | Milestone | Plans Complete | Status | Completed |
|-------|-----------|----------------|--------|-----------|
| 11. Packaged Scheduled Run | v0.3 | 10/10 | Complete    | 2026-12-07 |
| 12. NixOS Module | v0.3 | 6/6 | Complete    | 2026-12-11 |
| 13. Scoped Credential and Failure Email | v0.3 | 6/6 | Complete    | 2026-12-16 |
| 14. Database Server Readiness | v0.3 | 2/7 | In Progress | - |
| 15. Operator-Resolved Orders | v0.3 | 0/TBD | Not started | - |

## Backlog

### Phase 999.1: Force ICSM grid selection for GDA94↔GDA2020 transforms (BACKLOG)

**Goal:** Staging transforms between GDA2020 and GDA94 Vicgrid use the vendored ICSM conformal+distortion grid (`+proj=hgridshift au_icsm_GDA94_GDA2020_conformal_and_distortion.tif`) rather than the grid-free Helmert 7-parameter transform.
**Source:** WINDOWS.md #2 and #7 (Phase 03, open). The two items are one defect: #2 recorded that the grid is not picked, and #7 confirmed why.
**Evidence:** With `ONLY_BEST=YES ALLOW_BALLPARK=NO`, ogr2ogr picks the Helmert transform because PROJ's accuracy metadata rates it at 0.01 m and the grid at 0.05 m. On a real ADDRESS point the two results differ by about 2 mm. See 03-01-SUMMARY.md Deviations item 3 and 03-06-SUMMARY.md.
**Open question:** Do consumers need grid-accurate coordinates? If they don't, close as accepted.
**Candidate fix:** Pass an explicit `-ct` pipeline, or a stricter operation filter, in `vicmap_acquire/staging.py`, and prove grid selection with a live transform of a known point.
**Plans:** 0 plans

Plans:
- [ ] TBD (promote with /gsd-review-backlog when ready)

### Phase 999.2: Provisioning script creates or checks the vicmap database (BACKLOG)

**Goal:** `db/provision_vicmap_loader.sql` works on a fresh server where the `vicmap` database does not exist yet, or fails early with a clear precondition message.
**Source:** WINDOWS.md #4 (Phase 03, open).
**Evidence:** The script's first statement is `CREATE ROLE`, not `CREATE DATABASE`. The operator's first provisioning run failed with `FATAL: database vicmap does not exist`, and a superuser had to run `CREATE DATABASE` by hand. See 03-04-SUMMARY.md.
**Constraint:** `CREATE DATABASE` cannot run inside a transaction block or against the target database itself. A fix probably needs a separate bootstrap step (a psql `\gexec` guard or a separate script) run against `postgres`.
**Promoted:** Folded into v0.3 Phase 14 (BOOT-01..03).
**Plans:** 0 plans

Plans:
- [ ] TBD (promote with /gsd-review-backlog when ready)

### Phase 999.3: Operator can mark inventory orders as resolved (BACKLOG)

**Goal:** The operator can record that an order needs no further action, so the inventory report stops listing it under operator actions. Examples: cancelled (E5H4XZ, L8I5KJ), a phantom ID whose mail belongs to another order (SFVT7C → 93UG5K), or a zip already held (the nine 2026-08-19 one-offs).
**Source:** Phase 6 live verification, 2026-11-04 (06-CONTEXT.md D-109).
**Constraint:** Resolution must stay visible and auditable. It annotates rows and never hides or rewrites the evidence. It also must not let an untrusted sender drive processing (D-95).
**Promoted:** Folded into v0.3 Phase 15 (RES-01..03).
**Plans:** 0 plans

Plans:
- [ ] TBD (promote with /gsd-review-backlog when ready)

### Phase 999.4: Unwrap Outlook Safe Links archive links safely (BACKLOG)

**Goal:** A ready email whose archive link is wrapped by Outlook Safe Links (`aus01.safelinks.protection.outlook.com`) is recognised by decoding the wrapped target, which must then pass the same `[download]` host, prefix and https policy, instead of being reported as a `candidate_ambiguous` anomaly.
**Source:** Phase 6 D-108 (operator-confirmed 2026-11-04 as fail-closed for now). Affects the four August one-off orders 1WE8VC, CQG0IV, EL490I and KR5EWW.
**Constraint:** Unwrapping must never widen trust. The decoded URL is untrusted input; an unwrapped link that is malformed or off-policy stays an anomaly. Covered by a differential oracle, as for the other parsers.
**Plans:** 0 plans

Plans:
- [ ] TBD (promote with /gsd-review-backlog when ready)

### Phase 999.5: Check the database server's free disk space before loading (BACKLOG)

**Goal:** The batch refuses to load an order when the PostgreSQL server's own disk would not hold it, instead of reporting `database_free_space: "not_checked"`.
**Source:** D-169 gap. Phase 9 verification item 3 (09-VERIFICATION.md). D-174 run 1 filled the host drive that holds the local database.
**Open question:** How should it be measured from a non-superuser role? Options include a `pg_ls_dir`/`pg_stat_file` helper granted by the operator, a server-side function, or an operator-configured mount path when the database is local.
**Promoted:** Folded into v0.3 Phase 14 (DISK-01..03).
**Plans:** 0 plans

Plans:
- [ ] TBD (promote with /gsd-review-backlog when ready)

### Phase 999.6: Retention for superseded artifacts (BACKLOG)

**Goal:** Superseded zips in `artifacts/superseded-<ts>/` are pruned under a "keep the last N per order" rule, so unattended runs do not grow the disk without bound.
**Source:** Phase 9 code review IN-02 (09-REVIEW-DISPOSITION.md). There were 20 folders, about 4.9 GB, after a few days of local runs. Superseding itself is by design (D-137).
**Promoted:** Folded into v0.3 Phase 11 (RET-01..03).
**Plans:** 0 plans

Plans:
- [ ] TBD (promote with /gsd-review-backlog when ready)
