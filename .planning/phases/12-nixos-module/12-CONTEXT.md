# Phase 12: NixOS Module - Context

**Gathered:** 2026-12-08
**Status:** Ready for planning

<domain>
## Phase Boundary

The operator adds this repo as a flake input, enables `services.vicmap-database`, and gets a hardened systemd timer and `Type=oneshot` unit. The unit runs `vicmap-run-scheduled` as a static service user with state under `/var/lib/vicmap-database`, secrets kept out of the Nix store, and a `vicmap-database` operator wrapper for hand runs. Offline `nix flake check` and a NixOS VM test prove it. Requirements: PKG-03, RUN-05, MOD-01, MOD-02, MOD-03, MOD-04, MOD-05, MOD-07, CRED-01.

Two batch-behaviour todos are folded in by operator decision (see Folded Todos), because they decide whether an unattended nightly timer is effective. Phase 12 does not include failure email, `Restart=on-failure` or `OnFailure=` (Phase 13, MOD-06), the database disk check or bootstrap (Phase 14), or resolved orders (Phase 15).

</domain>

<decisions>
## Implementation Decisions

Numbering continues from Phase 11 (last was D-216).

### Carried forward (not re-asked)
- The research picked the packaging and unit patterns (`.planning/research/SUMMARY.md`): a static system user, not `DynamicUser`; `StateDirectory=vicmap-database`; an explicit `systemd.timers` entry, not `startAt`; `pkgs.formats.toml` with leaf-level `mkDefault` so overriding one key keeps every other default; `environmentFile` as `types.str`, never a store path, with no `-` prefix; and opnix through `LoadCredential=` and an allow-listed export of the five existing env var names. The module never imports opnix's module, and the unit is never in opnix's restart-on-change `services` list.
- `MemoryDenyWriteExecute` and `SystemCallFilter` stay off unless the VM test proves GDAL, PROJ, pyogrio and psycopg run under them (SCHED-F2).
- D-203: there are no per-step timeouts. `TimeoutStartSec` bounds the whole cycle, and on SIGTERM `run_scheduled` records `killed`.
- D-211: the `[scheduled]` keys (`keep_superseded`, `report_retention_days`, `staging_retention_days`, `run_retention_days`, `standing_escalation_days`) are the `settings` option names.
- D-212 and D-213: packaged commands are named `vicmap-*`. `--config` is always required with no env default, and the config root is the symlink's directory, not its target's.
- Env var names stay unchanged: `O365_AUTH_ID`, `O365_AUTH_SECRET`, `TENANT_ID`, `VICMAP_DB_PASSWORD`, `VICMAP_READER_PASSWORD`.

### Operator wrapper (RUN-05)
- **D-217:** `vicmap-database <cli> [args]` runs the CLI through `systemd-run` as a transient unit. That unit has the same `User`/`Group`, hardening block, `StateDirectory`/`WorkingDirectory` and secret source (`EnvironmentFile=` or the opnix `LoadCredential=` export) as the service, and uses `--pty --wait` with output in the terminal and the CLI's exit status passed through. Hand runs therefore behave exactly like the timer, share `.batch.lock` and `.scheduled.lock`, and cannot leave root-owned files. The hardening and secret properties must come from one Nix definition shared by the service and the wrapper, so the two cannot drift apart. — **Reversibility:** reversible.
- **D-218:** The wrapper is for root and sudo only (`sudo vicmap-database ...`). There is no polkit rule and no unprivileged path.
- **D-219:** The wrapper always injects `--config /var/lib/vicmap-database/vicmap.toml`, the symlink path, never the store target. An operator-supplied `--config` (or `--config=`) is refused with a clear message and a non-zero exit, before any unit starts.
- **D-220:** The wrapper dispatches to every packaged `vicmap-*` CLI. Its subcommand is the CLI name without the prefix (`run-baseline`, `check-baseline`, `ingest-zip`, `prune-artifacts`, `show-audit`, ...). An unknown subcommand is refused. The list comes from the same `clis` binding the package uses.

### Drop folder and state access (MOD-02)
- **D-221:** The drop folder is `/var/lib/vicmap-database/drop`, created by tmpfiles, and is always on when the module is enabled. Its path is rendered into `[operator_zips] drop_dir` automatically, so the scheduled batch's drop-folder ingest works with no extra setting. It can be overridden through an option, but it must still satisfy D-135/D-152 (absolute, no symlink, not inside `artifacts/`, `runs/` or `reports/`).
- **D-222:** An `operators` option (a list of user names) adds those users to the service group (`vicmap-database`, or the group of `scheduler.user`). The drop dir is `2770` setgid to the service group. The state dir is `0750` with `UMask=0027`, so operators can drop zips and read `reports/`, `last-run.json` and `standing.json` without sudo. Secrets never live in the state dir. The scheduled ingest must still work when a dropped zip is owned by an operator with group read (it deletes through directory write permission). — **Reversibility:** reversible.

### Schedule and timeout (MOD-01, MOD-05)
- **D-223:** `scheduler.onCalendar` defaults to `"*-*-* 02:00:00"` (server local time) and can be overridden. It is still validated by `systemd-analyze calendar` at build time.
- **D-224:** `TimeoutStartSec` defaults to 4 hours, through an option such as `scheduler.timeout`. This is about 4 times the measured 55m41s first packaged cycle, which included the re-publish churn the folded todo removes.
- **D-225:** The timer is active as soon as the module is enabled, with `Persistent=true` by default (configurable). There is no separate scheduler switch, because the work server already holds the full baseline. The SC5 acceptance run (`systemctl start vicmap-database` by hand) is done first on the real server as a human checkpoint.

### Secrets and cutover (CRED-01)
- **D-226:** The work server already runs opnix's NixOS module, so the live deployment uses `opnix.enable = true` with `LoadCredential=`. `environmentFile` stays the documented default, and the VM test covers both paths. opnix exits 0 on a missing token (PITFALLS), so the env-presence check in `run_scheduled`'s preflight (D-202) is the backstop, and ordering puts the unit after the opnix secrets unit.
- **D-227:** The scoped app registration (CRED-02) will exist before execution. SC5's live run reads the inbox with it, so the old tenant-wide credential is not used on the server. Making the old credential unused everywhere and running the 202/403 acceptance test stay in Phase 13.
- **D-228:** PostgreSQL is on the same host. The unit orders `After=`/`Wants=postgresql.service` when local PostgreSQL is enabled (`config.services.postgresql.enable`). Tailscale ordering is an option that defaults to off. `RestrictAddressFamilies` keeps `AF_UNIX`, `AF_INET` and `AF_INET6` (TCP to 127.0.0.1 today, plus Graph/S3 egress).

### Folded todos
- **D-229 (from `2026-12-07-investigate-nightly-batch-re-publishing-unchanged-orders.md`):** An order whose latest trusted ready notification is already recorded as published in `vicmap_audit` is neither downloaded nor published on a scheduled night: no S3 fetch, no `superseded-*` copy, recorded as already published or skipped. `batch_plan.py` already has `PlannedAction.SKIP_ALREADY_PUBLISHED` and `PlanReason.ALREADY_PUBLISHED`, so research must first find why 19 of 30 orders bypassed it on 2026-12-07 (compare FN31CO `superseded-20261125T064420008804Z` with `superseded-20261207T011446712868Z`) and fix the root cause, not add a parallel path. A genuinely new ready notification still loads normally. A differential oracle covers the skip decision, per project practice. — **Reversibility:** costly — it changes what the batch records per order, and the completion check and reports read that.
- **D-230 (from `2026-12-07-batch-lock-standdown-can-mask-a-prior-failure.md`):** When `run_scheduled` (holding `.scheduled.lock`) finds `.batch.lock` held at start-up, it follows the same rule as the amended D-200 `.scheduled.lock` stand-down: it prints its single `run_finished` line (`skipped_lock_held`, exit 0) and leaves `last-run.json` and `standing.json` as found. D-200 is amended again so both locks follow one rule. The interleaving and boundary tests from 11-08 are extended to the `.batch.lock` case.

### Post-research amendments (user decisions, 2026-12-08)
- **D-231 (amends D-229):** Research (12-RESEARCH.md) found no bypass bug. All 19 re-published orders had a genuinely new ready notification (fingerprint and sha256 both differ; 18 of 130 zip members changed CRC), and `decide_action` plus `DecisionOracleTest` already cover the skip. D-229 is closed as evidence only: record the evidence in the todo `2026-12-07-investigate-nightly-batch-re-publishing-unchanged-orders.md`, add no second skip path and no audit-keyed skip. — **Reversibility:** reversible.
- **D-232 (makes D-222 achievable):** Report files and `standing.json` are created `0640` (group-readable) instead of `0600`, and the test pins for those modes are updated, so operators in the service group can read `reports/`, `last-run.json` and `standing.json` without sudo. — **Reversibility:** reversible.
- **D-233 (server seeding before SC5):** No `artifacts/` seeding by rsync. The server re-downloads what it can on the first run. Before the first start, the operator puts the 9 expired orders' zips into `drop/` so they do not become `awaiting_operator_zip` standing conditions. The plan carries this as an operator runbook step in the SC5 checkpoint. — **Reversibility:** reversible.
- **D-234 (amends D-228):** The unit orders `After=`/`Wants=postgresql.target` (not `postgresql.service`) when local PostgreSQL is enabled. — **Reversibility:** reversible.
- **D-235 (amends D-220):** The wrapper also has a `python` subcommand that runs the packaged interpreter as the service user against the state dir, with no `--config` injection. It is used by the VM probes and for operator debugging. — **Reversibility:** reversible.

### Claude's Discretion
- Exact option names beyond those fixed above (`scheduler.timeout`, `operators`, `tailscale.enable`, `dropDir`, `opnix.*`, `package`).
- The `settings` defaults come from the repo's `vicmap.toml` via `builtins.fromTOML`, leaf-wise `mkDefault`, rather than a hand-copied Nix attrset, so the module and dev config cannot drift apart.
- The secret-looking-key denylist pattern for MOD-04 (e.g. `password|secret|token|auth_id|tenant`), as long as a planted key fails evaluation and real keys (`reader_user`, `fingerprint_hex_chars`, ...) do not.
- The rest of the hardening block, `ReadWritePaths`, `Nice`/`IOSchedulingClass`, `LogRateLimitIntervalSec=0`, `PYTHONUNBUFFERED=1` and `RandomizedDelaySec`, guided by research and proven in the VM test.
- How the VM test fakes Graph, S3 and PostgreSQL (e.g. a stub config or `--inventory-only`-style dry path) while still proving the user, state layout and hardening.

</decisions>

<canonical_refs>
## Canonical References

**Downstream agents MUST read these before planning or implementing.**

### Scope and requirements
- `.planning/ROADMAP.md` §Phase 12: goal, success criteria 1–5, research flag
- `.planning/REQUIREMENTS.md`: PKG-03, RUN-05, MOD-01..05, MOD-07, CRED-01 (MOD-06 and CRED-02 are Phase 13); SCHED-F1/F2 future items
- `.planning/PROJECT.md`: constraints (never `nix develop path:.`; secrets from opnix; journal logging)

### Prior decisions
- `.planning/phases/11-packaged-scheduled-run/11-CONTEXT.md`: D-191..D-215 (exit contract, locks, `last-run.json`, `[scheduled]` section, `vicmap-*` naming, `--config` rule)
- `.planning/phases/11-packaged-scheduled-run/11-08-PLAN.md`: the `.scheduled.lock` stand-down write gate that D-230 extends
- `.planning/debug/standdown-overwrites-last-run.md`: scenario B, the `.batch.lock` case folded in as D-230

### Research
- `.planning/research/SUMMARY.md`: module, secrets, hardening and VM-test recommendations; version baseline (systemd 261.1, opnix `0ea3a9e`)
- `.planning/research/STACK.md`, `.planning/research/ARCHITECTURE.md`, `.planning/research/PITFALLS.md`: module patterns, config-root coupling, opnix exit-0 pitfall, journald rate limiting

### Code
- `flake.nix`: `packages.default`, the `clis` list, `pythonEnv`, `wrapperFlags`, `projDataDir`, `opnixEnvConfig` (env var names and op:// references)
- `vicmap.toml`: shipped defaults the `settings` option mirrors; the `[operator_zips]` and `[scheduled]` comments
- `vicmap_acquire/config.py`: section loaders, `_OPTIONAL_SECTIONS`, `[operator_zips] drop_dir` validation (D-135/D-152)
- `vicmap_acquire/scheduled.py`: `preflight` (env secret presence), `_execute` lock stand-down (D-230)
- `vicmap_acquire/batch_plan.py`: `PlannedAction.SKIP_ALREADY_PUBLISHED` / `PlanReason.ALREADY_PUBLISHED` (D-229)
- `vicmap_acquire/runlock.py`: flock idioms shared by the wrapper's hand runs

</canonical_refs>

<code_context>
## Existing Code Insights

### Reusable assets
- `packages.default` in `flake.nix` already builds one `vicmap-<name>` wrapper per CLI with GDAL on PATH and the merged `PROJ_DATA`. The module's `package` option defaults to it, and the operator wrapper's dispatch list reuses `clis`.
- `opnixEnvConfig` already names the five env vars and their op:// references, a starting point for the opnix `LoadCredential` mapping.
- `run_scheduled` preflight (D-202) already fails closed with a closed code when a required secret is missing, which backs up opnix's exit-0-on-missing-token behaviour.
- `batch_plan.py` already has the skip-already-published plan action, which D-229 should repair rather than duplicate.

### Established patterns
- Config root = the directory of the `--config` path, never its symlink target (D-213). The tmpfiles `L+` symlink in MOD-03 relies on this; pin it with a regression test.
- Closed-vocabulary evidence: any new reason or stage code is a deliberate three-place pin edit in `tests/test_evidence.py`.
- Independent differential oracles for decision logic (the skip decision in D-229, the lock stand-down in D-230).
- Never run `nix develop path:.`. direnv loads the dev shell. Flake checks and the VM test run through `nix flake check` and `nix build .#checks...`.

### Integration points
- `flake.nix` gains `nixosModules.default` (flake-parts top-level `flake = {}`) and `checks.<system>.*` (module eval, TOML-by-real-loaders, `systemd-analyze calendar`, planted-secret grep, `env -i` smoke, VM test).
- The server's NixOS config imports `nixosModules.default` and sets `services.vicmap-database.{enable, opnix.enable, operators}`.

</code_context>

<specifics>
## Specific Ideas

- Hand runs should feel like the timer: `sudo vicmap-database run-baseline ...` streams output and returns the CLI's exit code.
- The operator wants to drop zips and read reports as their own login, without sudo.
- The first packaged nightly cycle (2026-12-07, report `20261207T011233223476Z`, 55m41s) is the measured baseline for the timeout and the reference case for D-229.

</specifics>

<deferred>
## Deferred Ideas

- Polkit-based unprivileged wrapper access for an operator group (D-218 chose sudo-only).
- A separate `scheduler.enable` switch for provisioning a fresh server without a baseline. Not needed for the work server, but worth revisiting alongside Phase 14's DB bootstrap.

</deferred>

---

*Phase: 12-nixos-module*
*Context gathered: 2026-12-08*
