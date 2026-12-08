# Phase 12: NixOS Module - Research

**Researched:** 2026-12-08
**Domain:** NixOS module + systemd hardening for an existing Python/GDAL/PostGIS batch, secrets handling (environmentFile / opnix LoadCredential), flake `checks`, NixOS VM test
**Confidence:** MEDIUM-HIGH (Nix/systemd idioms and repo facts verified first-hand; the `systemd-run` property parity, GDAL under the final sandbox and opnix on the live server can only be settled by the VM test and the SC5 live run)

<user_constraints>
## User Constraints (from CONTEXT.md)

### Locked Decisions

Numbering continues from Phase 11 (last was D-216).

#### Carried forward (not re-asked)
- The research picked the packaging and unit patterns (`.planning/research/SUMMARY.md`): a static system user, not `DynamicUser`; `StateDirectory=vicmap-database`; an explicit `systemd.timers` entry, not `startAt`; `pkgs.formats.toml` with leaf-level `mkDefault` so overriding one key keeps every other default; `environmentFile` as `types.str`, never a store path, with no `-` prefix; and opnix through `LoadCredential=` and an allow-listed export of the five existing env var names. The module never imports opnix's module, and the unit is never in opnix's restart-on-change `services` list.
- `MemoryDenyWriteExecute` and `SystemCallFilter` stay off unless the VM test proves GDAL, PROJ, pyogrio and psycopg run under them (SCHED-F2).
- D-203: there are no per-step timeouts. `TimeoutStartSec` bounds the whole cycle, and on SIGTERM `run_scheduled` records `killed`.
- D-211: the `[scheduled]` keys (`keep_superseded`, `report_retention_days`, `staging_retention_days`, `run_retention_days`, `standing_escalation_days`) are the `settings` option names.
- D-212 and D-213: packaged commands are named `vicmap-*`. `--config` is always required with no env default, and the config root is the symlink's directory, not its target's.
- Env var names stay unchanged: `O365_AUTH_ID`, `O365_AUTH_SECRET`, `TENANT_ID`, `VICMAP_DB_PASSWORD`, `VICMAP_READER_PASSWORD`.

#### Operator wrapper (RUN-05)
- **D-217:** `vicmap-database <cli> [args]` runs the CLI through `systemd-run` as a transient unit. That unit has the same `User`/`Group`, hardening block, `StateDirectory`/`WorkingDirectory` and secret source (`EnvironmentFile=` or the opnix `LoadCredential=` export) as the service, and uses `--pty --wait` with output in the terminal and the CLI's exit status passed through. Hand runs therefore behave exactly like the timer, share `.batch.lock` and `.scheduled.lock`, and cannot leave root-owned files. The hardening and secret properties must come from one Nix definition shared by the service and the wrapper, so the two cannot drift apart. — **Reversibility:** reversible.
- **D-218:** The wrapper is for root and sudo only (`sudo vicmap-database ...`). There is no polkit rule and no unprivileged path.
- **D-219:** The wrapper always injects `--config /var/lib/vicmap-database/vicmap.toml`, the symlink path, never the store target. An operator-supplied `--config` (or `--config=`) is refused with a clear message and a non-zero exit, before any unit starts.
- **D-220:** The wrapper dispatches to every packaged `vicmap-*` CLI. Its subcommand is the CLI name without the prefix (`run-baseline`, `check-baseline`, `ingest-zip`, `prune-artifacts`, `show-audit`, ...). An unknown subcommand is refused. The list comes from the same `clis` binding the package uses.

#### Drop folder and state access (MOD-02)
- **D-221:** The drop folder is `/var/lib/vicmap-database/drop`, created by tmpfiles, and is always on when the module is enabled. Its path is rendered into `[operator_zips] drop_dir` automatically, so the scheduled batch's drop-folder ingest works with no extra setting. It can be overridden through an option, but it must still satisfy D-135/D-152 (absolute, no symlink, not inside `artifacts/`, `runs/` or `reports/`).
- **D-222:** An `operators` option (a list of user names) adds those users to the service group (`vicmap-database`, or the group of `scheduler.user`). The drop dir is `2770` setgid to the service group. The state dir is `0750` with `UMask=0027`, so operators can drop zips and read `reports/`, `last-run.json` and `standing.json` without sudo. Secrets never live in the state dir. The scheduled ingest must still work when a dropped zip is owned by an operator with group read (it deletes through directory write permission). — **Reversibility:** reversible.

#### Schedule and timeout (MOD-01, MOD-05)
- **D-223:** `scheduler.onCalendar` defaults to `"*-*-* 02:00:00"` (server local time) and can be overridden. It is still validated by `systemd-analyze calendar` at build time.
- **D-224:** `TimeoutStartSec` defaults to 4 hours, through an option such as `scheduler.timeout`. This is about 4 times the measured 55m41s first packaged cycle, which included the re-publish churn the folded todo removes.
- **D-225:** The timer is active as soon as the module is enabled, with `Persistent=true` by default (configurable). There is no separate scheduler switch, because the work server already holds the full baseline. The SC5 acceptance run (`systemctl start vicmap-database` by hand) is done first on the real server as a human checkpoint.

#### Secrets and cutover (CRED-01)
- **D-226:** The work server already runs opnix's NixOS module, so the live deployment uses `opnix.enable = true` with `LoadCredential=`. `environmentFile` stays the documented default, and the VM test covers both paths. opnix exits 0 on a missing token (PITFALLS), so the env-presence check in `run_scheduled`'s preflight (D-202) is the backstop, and ordering puts the unit after the opnix secrets unit.
- **D-227:** The scoped app registration (CRED-02) will exist before execution. SC5's live run reads the inbox with it, so the old tenant-wide credential is not used on the server. Making the old credential unused everywhere and running the 202/403 acceptance test stay in Phase 13.
- **D-228:** PostgreSQL is on the same host. The unit orders `After=`/`Wants=postgresql.service` when local PostgreSQL is enabled (`config.services.postgresql.enable`). Tailscale ordering is an option that defaults to off. `RestrictAddressFamilies` keeps `AF_UNIX`, `AF_INET` and `AF_INET6` (TCP to 127.0.0.1 today, plus Graph/S3 egress).

#### Folded todos
- **D-229 (from `2026-12-07-investigate-nightly-batch-re-publishing-unchanged-orders.md`):** An order whose latest trusted ready notification is already recorded as published in `vicmap_audit` is neither downloaded nor published on a scheduled night: no S3 fetch, no `superseded-*` copy, recorded as already published or skipped. `batch_plan.py` already has `PlannedAction.SKIP_ALREADY_PUBLISHED` and `PlanReason.ALREADY_PUBLISHED`, so research must first find why 19 of 30 orders bypassed it on 2026-12-07 (compare FN31CO `superseded-20261125T064420008804Z` with `superseded-20261207T011446712868Z`) and fix the root cause, not add a parallel path. A genuinely new ready notification still loads normally. A differential oracle covers the skip decision, per project practice. — **Reversibility:** costly — it changes what the batch records per order, and the completion check and reports read that.
- **D-230 (from `2026-12-07-batch-lock-standdown-can-mask-a-prior-failure.md`):** When `run_scheduled` (holding `.scheduled.lock`) finds `.batch.lock` held at start-up, it follows the same rule as the amended D-200 `.scheduled.lock` stand-down: it prints its single `run_finished` line (`skipped_lock_held`, exit 0) and leaves `last-run.json` and `standing.json` as found. D-200 is amended again so both locks follow one rule. The interleaving and boundary tests from 11-08 are extended to the `.batch.lock` case.

### Claude's Discretion
- Exact option names beyond those fixed above (`scheduler.timeout`, `operators`, `tailscale.enable`, `dropDir`, `opnix.*`, `package`).
- The `settings` defaults come from the repo's `vicmap.toml` via `builtins.fromTOML`, leaf-wise `mkDefault`, rather than a hand-copied Nix attrset, so the module and dev config cannot drift apart.
- The secret-looking-key denylist pattern for MOD-04 (e.g. `password|secret|token|auth_id|tenant`), as long as a planted key fails evaluation and real keys (`reader_user`, `fingerprint_hex_chars`, ...) do not.
- The rest of the hardening block, `ReadWritePaths`, `Nice`/`IOSchedulingClass`, `LogRateLimitIntervalSec=0`, `PYTHONUNBUFFERED=1` and `RandomizedDelaySec`, guided by research and proven in the VM test.
- How the VM test fakes Graph, S3 and PostgreSQL (e.g. a stub config or `--inventory-only`-style dry path) while still proving the user, state layout and hardening.

### Deferred Ideas (OUT OF SCOPE)
- Polkit-based unprivileged wrapper access for an operator group (D-218 chose sudo-only).
- A separate `scheduler.enable` switch for provisioning a fresh server without a baseline. Not needed for the work server, but worth revisiting alongside Phase 14's DB bootstrap.
</user_constraints>

<phase_requirements>
## Phase Requirements

| ID | Description | Research Support |
|----|-------------|------------------|
| PKG-03 | `nix flake check` runs offline checks: module evaluation, rendered TOML validated by the real config loaders, `systemd-analyze calendar`, planted-secret grep, `env -i` smoke run | Check set in Validation Architecture; real loaders reachable via `vicmap-python` + `scheduled.preflight` (see Code Examples); `systemd-analyze calendar/verify/security --offline` all verified to run without a live systemd (measured) |
| RUN-05 | `vicmap-database` wrapper runs any CLI as the service user, shares the run lock, no root-owned files | `systemd-run --wait` propagates exit status (verified locally); shared-attrset pattern; argparse prefix-abbreviation bypass of `--config` refusal (verified); `%S` unusable in `-p WorkingDirectory=` (verified) |
| MOD-01 | `services.vicmap-database` enable + timer on raw `scheduler.onCalendar`, `Persistent` configurable | Explicit `systemd.timers`, `wantedBy = ["timers.target"]`; `systemd-analyze calendar` check; nothing wires the service to `multi-user.target` |
| MOD-02 | static `vicmap-database` user / `scheduler.user`, state under `/var/lib/vicmap-database`, operator-writable drop folder | `users.users`/`users.groups.<g>.members`; tmpfiles `d` 0750 + `d` 2770; `StateDirectory` chown semantics; D-222 file-mode gap (reports/standing.json are 0600) |
| MOD-03 | `settings` -> TOML with leaf `mkDefault`; store file reached via tmpfiles `L+` symlink; config-root regression pinned | `types.toml` merge semantics read from nixpkgs source; `builtins.fromTOML` of repo `vicmap.toml`; real-loader check through a symlink; existing Python D-213 tests |
| MOD-04 | eval rejects secret-looking `settings` key and store-path `environmentFile` | Denylist regex measured against all 54 real keys (0 hits) and planted keys; Nix `match` is ERE with no `(?i)`; `tryEval` negative checks |
| MOD-05 | hardened `Type=oneshot`, explicit `TimeoutStartSec`, `restartIfChanged=false`, ordering, unthrottled journal | Hardening block scored with `systemd-analyze security --offline` (2.8 OK); `X-RestartIfChanged=false` emission verified in nixpkgs; `postgresql.target` exists; measured baseline for timeout |
| MOD-07 | NixOS VM test proves service user, state layout, hardening | VM design: real package, real unit, expected structured failure at Graph; hardening probe service built from the same shared attrset; wrapper drift test |
| CRED-01 | secrets from `environmentFile` or opnix files via `LoadCredential=`, same env names; unit not in opnix restart list | opnix module read at locked rev (line-cited); stub-module VM path + real-module offline eval check; allow-listed export script |
</phase_requirements>

## Summary

Phase 12 is almost entirely Nix and systemd work on top of a finished Phase 11 package, and every pattern it needs is established and checkable offline. The module belongs in a new `nix/module.nix`, exposed through flake-parts' top-level `flake.nixosModules.default`. It renders `settings` with `pkgs.formats.toml`, links the immutable store file to `/var/lib/vicmap-database/vicmap.toml` with a tmpfiles `L+` rule, and defines one explicit timer plus a hardened `Type=oneshot` service. The same hardening and secret-source attrset is rendered twice: into `serviceConfig`, and into `systemd-run -p` arguments for the operator wrapper. There are no new packages, flake inputs or Python dependencies.

Four findings change the plan relative to CONTEXT.md and need a decision before or during planning (details in Open Questions). (1) **D-229's premise did not reproduce.** All 19 orders that got a new `superseded-20261207*` directory had a genuinely new ready notification: every one has a different message fingerprint and sha256 from the zip it superseded, and the two orders with no superseded copy were first deliveries. The 9 expired orders were correctly `skip_already_published`. There is no bypass bug to fix; the real exposure is a fresh state directory on the server (published in the audit, no zip on disk). (2) **D-222 is not achievable with current file modes.** `last-run.json` is `0644`, but `standing.json` is `0600` and every report file is created `0600` by `tempfile`, so operators in the group cannot read them. (3) **The wrapper's `--config` refusal must also refuse argparse prefix abbreviations** (`--conf`, `--co`, `--c`), which verifiably override an earlier injected `--config`. (4) A fresh `/var/lib/vicmap-database` has no `artifacts/`, so the 9 expired orders would become `awaiting_operator_zip` standing conditions that escalate to hard failures after 14 days unless the state is seeded.

The measured baseline supports D-224: the first packaged cycle took 55m41s for 4.97 GB across 21 downloaded orders (0.089 GB/min), projecting about 66 minutes for all 30 current zips (5.92 GB); 4 hours is about 3.6x that worst case. D-230 is a small, well-located Python change (`write_state = False` when `_execute` returns the stand-down verdict).

**Primary recommendation:** Build `nix/module.nix` around one shared `sandbox` attrset (hardening + state + secret source) rendered into both the unit and the `systemd-run` wrapper, prove drift-freedom with a behavioural probe in the VM test, keep the operator wrapper and credential-export script in the module (never in `packages.default`, whose 13-binary set and secret-name-free wrappers are pinned by `tests/test_packaged_smoke.py`), and re-scope D-229 to evidence plus a decision rather than a code change.

## Architectural Responsibility Map

| Capability | Primary Tier | Secondary Tier | Rationale |
|------------|-------------|----------------|-----------|
| Scheduling (timer, calendar validation) | systemd (timer unit) | Nix module (renders it) | `OnCalendar`/`Persistent` are systemd concerns; Nix only renders and build-validates the string |
| Orchestration of the nightly cycle | Packaged Python (`vicmap-run-scheduled`, Phase 11) | systemd (`TimeoutStartSec`, SIGTERM) | Exit contract and `last-run.json` already live in Python; the unit only bounds and starts it |
| Sandboxing / hardening | systemd unit properties | Nix module (single shared attrset) | Enforced by PID 1; one Nix definition feeds both service and wrapper |
| Config rendering and immutability | Nix store (`pkgs.formats.toml`) | tmpfiles `L+` symlink | Store file stays immutable; symlink dir is the config root (D-213) |
| Secret delivery | systemd (`EnvironmentFile=` / `LoadCredential=`) | opnix (writes root-owned files) | Secrets never enter Nix; PID 1 reads root-owned sources |
| Secret presence backstop | Python `scheduled.preflight` | export script (fails on empty file) | opnix exits 0 on missing token; preflight fails closed with `secrets_missing` |
| Operator hand runs | Nix-built shell wrapper + `systemd-run` | sudo | Same sandbox, user, locks; root/sudo only (D-218) |
| State layout and permissions | tmpfiles + `StateDirectory=` | Python (file creation modes) | Directory modes from systemd; file modes are set by the Python writers |
| Drop folder ingest | Python (`operator_zip.process_drop_folder`) | Filesystem perms (setgid 2770) | Group-writable dir lets operators drop; service user reads and unlinks |
| Offline verification | Nix `checks` (runCommand, eval) | Python unittest (existing) | Sandboxed builds prove eval, TOML, calendar, grep, `env -i` |
| Behavioural verification | NixOS VM test | Live SC5 run (human) | VM proves user/state/hardening; real Graph/S3/opnix only on the server |

## Standard Stack

### Core
| Library | Version | Purpose | Why Standard |
|---------|---------|---------|--------------|
| nixpkgs (flake input, locked) | rev `0ae2bc1419c3f345984c2629e72e7a631820fa4d`, lib `26.11.20260818` | NixOS module system, `pkgs.formats.toml`, `testers.runNixOSTest`, `systemd.tmpfiles.settings` | [VERIFIED: flake.lock `nixpkgs` rev; `nix eval` of `p.lib.version` -> `26.11.20260818.0ae2bc1`] |
| systemd | 261.1 (pinned); host dev machine has 260.5 | Timer, oneshot unit, `systemd-analyze calendar/verify/security`, `systemd-run`, tmpfiles | [VERIFIED: `nix eval` of `p.systemd.version` -> `261.1`; `systemd-analyze` on host reports `systemd 260 (260.5)`] |
| `pkgs.formats.toml` / `types.toml` | in pinned nixpkgs | `settings` option type and TOML rendering | [VERIFIED: nixpkgs `pkgs/pkgs-lib/formats.nix:472-492`, `lib/types.nix:1627-1653`] |
| flake-parts | rev `427bf4b...` (locked) | `flake.nixosModules`, `perSystem.checks` | [VERIFIED: flake.lock] already the flake's structure |
| `packages.default` (Phase 11) | 0.3.0 | The module's `package` default; `passthru.clis` to be added | [VERIFIED: flake.nix:159-191] |
| opnix | 0.11.0 at locked rev `0ea3a9e6a94fdd0c444aa7729b98e568a0588222` | Secret files (`services.onepassword-secrets`), imported by the HOST, never by this module | [VERIFIED: flake.lock; `nix/package.nix` `version = "0.11.0"`; module read at `/nix/store/hkbyfrlyxg6qfw7yd9cbq0nplc8db8s3-source/nix/module.nix`] |

### Supporting
| Library | Version | Purpose | When to Use |
|---------|---------|---------|-------------|
| `pkgs.writeShellApplication` | nixpkgs | Operator wrapper and credential-export script (runs shellcheck at build) | Both scripts; `runtimeInputs = [ pkgs.systemd pkgs.coreutils ]` |
| `pkgs.runCommand` | nixpkgs | Offline `checks` derivations | Every PKG-03 check |
| `pkgs.closureInfo` | nixpkgs | Enumerate the store closure for the planted-secret grep | Planted-secret check |
| `pkgs.testers.runNixOSTest` | nixpkgs | VM test | MOD-07; defined at `pkgs/build-support/testers/default.nix:196` [VERIFIED] |
| `systemd-analyze` (`calendar`, `verify`, `security --offline`) | 261.1 | Build-time schedule, unit and exposure checks | Offline checks |
| Python `unittest` | repo dev shell | D-230 tests; D-229 anchors | pytest is not installed in the dev shell [CITED: `.planning/debug/standdown-overwrites-last-run.md`: "pytest is not installed in the dev shell; use unittest"] |

### Alternatives Considered
| Instead of | Could Use | Tradeoff |
|------------|-----------|----------|
| tmpfiles `L+` symlink to the store file | `install` the TOML into the state dir each start | Rejected by CONTEXT/REQUIREMENTS (MOD-03); symlink keeps the store file immutable and `config_path.parent.resolve()` still yields the state dir because only the *parent* is resolved |
| Real opnix module in the VM test | Stub module with the same option surface | Real module builds opnix (Go) against a different nixpkgs rev (`nixpkgs_2` d233902...), likely needing network; use a stub in the VM and the real module in an offline eval-only check |
| `DynamicUser` | static user | Rejected (CONTEXT): state under `/var/lib/private`, symlink target resolution, operator group access |
| `After=postgresql.service` (D-228 wording) | `After=`/`Wants=postgresql.target` | The pinned module defines `postgresql.target` requiring both `postgresql.service` and `postgresql-setup.service` [VERIFIED: `nixos/modules/services/databases/postgresql.nix:743-750`]; the target is the stronger "database ready" signal. Recommend it; still `Wants`, never `Requires`/`BindsTo` |

**Installation:** none. No new flake inputs, no new Python packages. `flake.lock` stays unchanged.

**Version verification:** versions above were read from the lock file and from offline `nix eval` against the git flake (`builtins.getFlake "git+file://..."`, never `path:`): systemd 261.1, gdal 3.13.2, proj 9.8.1, python 3.14.7, postgresql 18.6.

## Package Legitimacy Audit

No external packages are installed by this phase: no PyPI/npm/crates dependencies, no new flake inputs, no `flake.lock` change. Everything used (`nixpkgs`, `flake-parts`, `opnix`) is already locked and was audited in earlier phases. The package-legitimacy gate is therefore not applicable.

**Packages removed due to [SLOP] verdict:** none
**Packages flagged as suspicious [SUS]:** none (the pre-existing `pyogrio`/`pyproj`/`psycopg` flags are documented and waived in `flake.nix` comments, unchanged by this phase)

## Architecture Patterns

### System Architecture Diagram

```
                    nixos-rebuild switch
                           |
   host config: services.vicmap-database.{enable,operators,opnix.enable|environmentFile}
                           |
        +------------------v------------------+
        |        nix/module.nix (eval)        |
        |  settings(mkDefault leaves) --> toml (store, immutable)
        |  sandbox attrset (User, hardening, StateDirectory, secret source)
        +----+----------------+-------------+-+
             |                |             |
   tmpfiles rules        systemd.timers   systemd.services.vicmap-database
   d state 0750          vicmap-database  (Type=oneshot, TimeoutStartSec,
   d drop 2770           OnCalendar,       restartIfChanged=false,
   L+ vicmap.toml->store Persistent        After/Wants network-online,
                                           opnix-secrets|postgresql.target|tailscaled)
                              |                    |
        02:00 elapse -------->+--------------------+  ExecStart = [launcher] vicmap-run-scheduled
                                                       --config /var/lib/vicmap-database/vicmap.toml
                                                              |
      EnvironmentFile=/path  --or-->  LoadCredential= + export script (5 env names)
                                                              |
                                          run_scheduled: preflight (config + secrets) ->
                                          .scheduled.lock -> .batch.lock probe ->
                                          retention, batch, completion, staging_prune
                                                              |
                          stdout JSON lines -> journal (LogRateLimitIntervalSec=0)
                          state -> /var/lib/vicmap-database/{artifacts,runs,reports,last-run.json,standing.json}

   operator (sudo) --> vicmap-database <cli> args
        refuse --config / abbreviations / unknown cli
        systemd-run --wait --collect --quiet (--pty|--pipe) -p <same sandbox attrset> -p <same secret source>
                    -- <launcher> <pkg>/bin/vicmap-<cli> --config /var/lib/vicmap-database/vicmap.toml args
        exit status of the CLI passed through

   operator (own login, group member) --> drops Order_<ID>.zip into /var/lib/vicmap-database/drop (2770 setgid)
```

### Recommended Project Structure
```
flake.nix                 # inputs@{ self, ... }; flake.nixosModules.default; perSystem.checks (linux only); packages.default gains passthru.clis
nix/
├── module.nix            # options, assertions, shared sandbox attrset, unit, timer, tmpfiles, users, wrapper
├── operator-wrapper.nix  # writeShellApplication "vicmap-database" (takes cfg + sandbox args)
├── checks.nix            # offline PKG-03 checks (functions of pkgs, self)
└── vm-test.nix           # runNixOSTest definition(s)
tests/
└── (existing) test_scheduled*.py, test_run_scheduled.py   # D-230 additions
```
Keep every new Nix file out of `packages.default`'s `fileset` (it only unions `*.py` under `vicmap_acquire` and the CLI scripts, so no package hash change) [VERIFIED: flake.nix:165-171].

### Pattern 1: One shared sandbox attrset, two renderers (D-217)
**What:** Build `sandbox` (everything the hand run must share) and `serviceOnly` (`Type`, `ExecStart`, `TimeoutStartSec`, ordering) separately. The unit gets `serviceConfig = sandbox // secretProps // serviceOnly`; the wrapper gets `-p` arguments rendered from `sandbox // secretProps` by a pure Nix function.
**When to use:** always; this is what makes D-217's "cannot drift" provable.
**Rules found by measurement:**
- `-p WorkingDirectory=%S/...` is rejected: `Failed to start transient service unit: WorkingDirectory= expects an absolute path or '~'` [VERIFIED: local `systemd-run --user` probe]. Use the absolute `/var/lib/vicmap-database`.
- `-p` accepted every other directive in the candidate block (NoNewPrivileges, PrivateTmp, ProtectSystem=strict, ProtectHome, space-joined RestrictAddressFamilies, LogRateLimitIntervalSec=0, UMask, StateDirectory, StateDirectoryMode, repeated LoadCredential, Nice, IOSchedulingClass, Environment) [VERIFIED: same probe, user manager, systemd 260.5].
- The user manager is NOT a valid proxy for capability/seccomp semantics (it ignored `CapabilityBoundingSet=` and printed `RestrictAddressFamilies=~` for a one-family list), so whether `-p CapabilityBoundingSet=` (empty) means "no capabilities" the way the unit-file `CapabilityBoundingSet=` does is **unverified** [ASSUMED]. The VM drift test below settles it by comparing `/proc/self/status` `CapBnd`/`NoNewPrivs`/`Seccomp` between the unit and the wrapper.
- `systemd-run --wait` returns the service's exit status [CITED: freedesktop.org systemd-run(1): "If systemd-run waits for the service to terminate, the return value will be propagated from the service."] and [VERIFIED: local probe, service `exit 7` -> `exit=7`].
- `--pty` needs a terminal; the doc says that with both `--pty` and `--pipe` given the choice is automatic by whether stdin/stdout/stderr are TTYs [CITED: same page]. Recommend an explicit shell test (`[ -t 0 ] && [ -t 1 ] && [ -t 2 ]` selects `--pty`, else `--pipe`) so `sudo vicmap-database ... | tee` also works.
- Exclude from the shared set: `Type`, `ExecStart`, `TimeoutStartSec`, `Restart*`, `OnFailure`, ordering. A hand run must not inherit the 4-hour cap.

```nix
# Source: pattern; property names verified accepted by systemd-run -p (see rules above)
renderProp = v:
  if builtins.isBool v then (if v then "yes" else "no")
  else if builtins.isList v then lib.concatStringsSep " " (map toString v)
  else toString v;
toRunArgs = attrs: lib.concatLists (lib.mapAttrsToList
  (k: v: if k == "LoadCredential"
         then lib.concatMap (c: [ "-p" "LoadCredential=${c}" ]) v   # one -p per entry
         else [ "-p" "${k}=${renderProp v}" ]) attrs);
```
(Exact helper is the planner's; the point is one attrset, two renderers, LoadCredential emitted one `-p` per entry.)

### Pattern 2: `settings` with leaf-level `mkDefault`
**What:** `options.settings = mkOption { type = (pkgs.formats.toml {}).type; default = {}; }` and `config.services.vicmap-database.settings = lib.mapAttrsRecursive (_: lib.mkDefault) (builtins.fromTOML (builtins.readFile ../vicmap.toml)) // operator_zips default`. The module reads the repo's own `vicmap.toml` so module defaults and dev config cannot drift (Claude's discretion item).
**Why it works:** `types.toml` is `oneOf [bool int float str path (attrsOf valueType) (listOf valueType)]` [VERIFIED: `lib/types.nix:1627-1653`], so each attribute is merged per key with priority filtering and a user's list replaces the default list whole. [ASSUMED: leaf-priority behaviour inferred from the type definition and the established RFC 42 idiom; the "override one key keeps others" eval check below is what proves it.]
**Gotchas:**
- `vicmap.toml` ships no `[operator_zips]`; inject `operator_zips.drop_dir = mkDefault cfg.dropDir` (D-221) and add an assertion `settings.operator_zips.drop_dir == cfg.dropDir` so tmpfiles, `ReadWritePaths` and the TOML cannot disagree.
- `[batch] free_space_check_paths` and `min_free_bytes` must come together (`_BATCH_FREE_SPACE_KEYS`); do not default only one [VERIFIED: vicmap_acquire/config.py:63].
- Nix integers carry the 10 GiB values (`max_bytes = 10737418240`) [VERIFIED: vicmap.toml:24].

### Pattern 3: Config symlink and config root
`systemd.tmpfiles.settings."10-vicmap-database"."/var/lib/vicmap-database/vicmap.toml"."L+".argument = "${cfg.configFile}"` [VERIFIED: tmpfiles.nix:32-140 option shape]. NixOS re-runs tmpfiles on switch through `systemd-tmpfiles-resetup` with `restartTriggers` on the tmpfiles.d tree [VERIFIED: `nixos/modules/system/boot/systemd/tmpfiles.nix:255-269`], so a config change takes effect at the next run. The loaders resolve only the parent: `config_root = path.parent.resolve()` [VERIFIED: vicmap_acquire/config.py:459, 530; read_mailbox.py:602; scheduled.py:1428], and Python tests already pin D-213 in-process (`tests/test_scheduled_config.py` "D-213: the config root is the directory of the path as given."). Phase 12 adds the packaged/real-tmpfiles analogues (offline check through a symlink; VM check on the real symlink).

Also create the state directory explicitly so it is never a root-owned 0755 parent created implicitly by a tmpfiles child rule:
```
d /var/lib/vicmap-database       0750 <user> <group> -
d /var/lib/vicmap-database/drop  2770 <user> <group> -
```
`StateDirectory=` still runs at start; systemd only chowns recursively when the owner differs, and skips below-top-level files when already correctly owned [CITED: systemd.exec(5) StateDirectory=]. `StateDirectoryMode` defaults to `0755`, so set `0750` explicitly [CITED: same].

### Pattern 4: Timer and service wiring
- `systemd.timers.vicmap-database = { wantedBy = [ "timers.target" ]; timerConfig = { OnCalendar = cfg.scheduler.onCalendar; Persistent = cfg.scheduler.persistent; RandomizedDelaySec = ...; }; }`. Do NOT use `startAt` [CITED: `.planning/research/STACK.md`, nixpkgs `systemd.nix:792-796` generates timers from `startAt`].
- Service: `wantedBy = [ ]` (never `multi-user.target`: a boot would start a full batch), `restartIfChanged = false`, `stopIfChanged = false`. NixOS emits `X-RestartIfChanged=false` and `X-StopIfChanged=false` into `[Service]` [VERIFIED: `nixos/lib/systemd-lib.nix:798-808`]; the VM test greps for them in `/etc/systemd/system/vicmap-database.service`.
- `Type=oneshot` disables the start timeout by default, so `TimeoutStartSec` must be explicit [CITED: systemd.service(5): "except when `Type=oneshot` is used, in which case the timeout is disabled by default"].
- Ordering: `after`+`wants` `network-online.target` (both; `After=` alone does nothing); `postgresql.target` when `config.services.postgresql.enable`; `opnix-secrets.service` when `opnix.enable`; `tailscaled.service` when `tailscale.enable` (default off, D-228).
- `EnvironmentFile=/path` with no `-` prefix so a missing file fails the unit loudly [CITED: `.planning/research/PITFALLS.md` Pitfall 9 quoting systemd.exec]. An absolute-path assertion excludes a leading `-`.

### Pattern 5: Secrets from opnix via LoadCredential (CRED-01)
Verified at the locked rev (`nix/module.nix` of opnix):
- Secret names must match `^[a-z][a-zA-Z0-9]*$` (line 13), else eval throws (lines 16-21).
- Default file path is `"${cfg.outputDir}/${name}"` (line 344), default `outputDir = "/var/lib/opnix/secrets"` (line 63), default `owner = "root"`, `mode = "0600"` (lines 114-133).
- `secretPaths` is populated only when `cfg.enable && cfg.secrets != {}` (line 338). Therefore assert `config.services.onepassword-secrets.enable` when our `opnix.enable` is set.
- A missing token file prints a warning and `exit 0` (lines 411-417): `echo "WARNING: Token file ${cfg.tokenFile} does not exist!" >&2` ... `exit 0`. A dependent unit still starts. The Python preflight (D-202) fails closed with `secrets_missing`.
- `opnix-secrets` is `Type=oneshot`, `RemainAfterExit = true`, `Restart = "on-failure"`, `RestartSec = "15min"`, `After`/`Wants` `network-online.target` (lines 510-532).
- The restart-on-change wiring attaches only to units listed in `secrets.<n>.services` or `systemdIntegration.services` (lines 536-559). Our unit must never appear there; add a module assertion that checks both lists (accepting list or attrset forms) when the opnix module is present.

Name the secrets with a namespace to avoid collisions with the host's own `secrets` attrset: `vicmapDatabaseO365AuthId`, `vicmapDatabaseO365AuthSecret`, `vicmapDatabaseTenantId`, `vicmapDatabaseDbPassword`, `vicmapDatabaseReaderPassword` (all match the regex). The references default to the existing `op://` strings in `flake.nix:20-38` moved into one shared attrset used by both the dev shell `opnix env` call and the module, and are overridable (`opnix.references.*`), because CRED-02's new app registration will change the O365 item (Open Question 4).

Export script (shared by service and wrapper, lives in the module):
```nix
# Source: pattern; env names verbatim from vicmap_acquire/scheduled.py:210-216
withSecrets = pkgs.writeShellApplication {
  name = "vicmap-with-secrets";
  text = ''
    ${lib.concatMapStringsSep "\n" (m: ''
      [ -s "$CREDENTIALS_DIRECTORY/${m.credential}" ] || { echo "credential ${m.credential} missing or empty" >&2; exit 1; }
      ${m.env}="$(< "$CREDENTIALS_DIRECTORY/${m.credential}")"; export ${m.env}
    '') secretMap}
    exec "$@"
  '';
};
```
The script text holds only env var NAMES and credential IDs, never values. It must NOT be added to `packages.default` (see Pitfall 7).

### Pattern 6: Shared hardening block (measured)
Starting block, scored by `systemd-analyze security --offline=true` on a hand-written unit (host systemd 260.5): **2.8 OK** with a non-root `User=` and without `MemoryDenyWriteExecute`/`SystemCallFilter`; **1.4 OK** with both added [VERIFIED: local run in this session]. `systemd-analyze verify --man=no` printed no unknown-key warnings for the block (incl. `LogRateLimitIntervalSec=0`).

| Directive | Value | Note |
|-----------|-------|------|
| `User`/`Group` | `scheduler.user` / `scheduler.group` | static user |
| `UMask` | `0027` | intentional group-readable (the one "UMask" exposure line, 0.1) |
| `StateDirectory`, `StateDirectoryMode`, `WorkingDirectory` | `vicmap-database`, `0750`, `/var/lib/vicmap-database` | absolute WorkingDirectory (Pattern 1) |
| `NoNewPrivileges`, `CapabilityBoundingSet` (empty), `PrivateTmp`, `PrivateDevices` | true | |
| `ProtectSystem=strict`, `ProtectHome=true`, `ProtectKernelTunables/Modules/Logs`, `ProtectControlGroups`, `ProtectClock`, `ProtectHostname` | true | state dir stays writable [CITED: systemd.exec(5)] |
| `ProtectProc=invisible`, `ProcSubset=pid` | | `ProcSubset=pid` hides `/proc/meminfo` and `/proc/cpuinfo`; GDAL/OpenBLAS probing of those is a risk the VM probe must cover [ASSUMED] |
| `RestrictAddressFamilies` | `AF_UNIX AF_INET AF_INET6` | D-228 as decided; `AF_NETLINK` is not required for plain getaddrinfo on glibc in my understanding [ASSUMED], settled by the SC5 live run (Graph and S3 DNS) |
| `RestrictNamespaces`, `RestrictRealtime`, `RestrictSUIDSGID`, `LockPersonality`, `RemoveIPC` | true | |
| `SystemCallArchitectures` | `native` | |
| `Nice` | `10` | [ASSUMED] polite neighbour; live wall time vs 55m41s is the acceptance measure |
| `IOSchedulingClass` | `idle` | [ASSUMED] risk: idle class on a 5 GB unzip may slow the run; fall back to `best-effort` if the SC5 run exceeds roughly 75 minutes |
| `LogRateLimitIntervalSec` | `0` | journald would otherwise drop evidence [CITED: PITFALLS 20] |
| service-only: `SyslogIdentifier=vicmap-database`, `Environment=PYTHONUNBUFFERED=1` | | no secret ever goes in `Environment=` |
| `MemoryDenyWriteExecute`, `SystemCallFilter` | NOT set | SCHED-F2; see Pattern 7 |

`ReadWritePaths`: not needed while `dropDir` is under the state dir (state dir is implicitly writable). If `dropDir` is overridden outside it, add it plus `RequiresMountsFor`. `free_space_check_paths` are only stat'ed. `MemoryToken` backend is in-memory so there is no token file to write [VERIFIED: vicmap_acquire/graph.py:12,119 `MemoryTokenBackend()`]; all `tempfile` writes in the repo pass a same-directory `dir=` (report.py, download.py, operator_zip.py, publish.py, scheduled_state.py) [VERIFIED by grep; arguments are on following lines, spot-checked for report.py:350-355], so `ProtectSystem=strict`+`PrivateTmp` is expected to hold.

### Pattern 7: Proving or refusing MDWE/SystemCallFilter (SCHED-F2)
Do not enable either in the module. In the VM test, add a **non-gating probe**: define `systemd.services.vicmap-hardening-probe` with `serviceConfig = sandbox // { MemoryDenyWriteExecute = true; SystemCallFilter = [ "@system-service" "~@privileged" ]; ExecStart = probe; }` and record pass/fail of: `ogrinfo --version`, `pyogrio` read of the repo fixture, a `pyproj` GDA94->GDA2020 transform needing the vendored grid, a `psycopg` connect to the local PostgreSQL. Treat a pass as evidence to propose enabling, not as authorisation: the real load runs `ogr2ogr` on multi-GB data, which a tiny fixture does not prove. A separate always-on probe service built from the *unmodified* `sandbox` is gating (this is the "hardening against real GDAL, pyogrio and psycopg" research flag).

### Pattern 8: Operator wrapper rules (D-217..D-220)
- Dispatch list from `cfg.package.passthru.clis` (add `passthru.clis = clis` to `packages.default`, next to the existing `passthru = { inherit pythonEnv projDataDir; }` [VERIFIED: flake.nix:189]); command = `${cfg.package}/bin/vicmap-${replaceStrings ["_"] ["-"] name}`; subcommand shown to the operator = hyphenated name without the prefix.
- Refuse any argument matching `^--c(o(n(f(i(g)?)?)?)?)?(=.*)?$`. Verified: with `--config /inject` first, `--conf /evil`, `--co=/evil2` and `--c /e3` all override it, because no CLI sets `allow_abbrev=False` [VERIFIED: grep of all 12 `ArgumentParser(` calls shows none; local argparse probe printed `/evil`, `/evil2`, `/e3`]. Scan every argument, including after `--`. No other CLI option starts with `--c` [VERIFIED: grep of `"--c` finds only `--config`].
- Do not exec through `sh -c`; pass argv straight to `systemd-run` so arguments stay verbatim.
- `vicmap-python` is not in `clis`. The VM test needs it (probe). Either add a documented `python` subcommand that skips `--config` injection, or have the test build its probe from the exported shared attrset. See Open Question 6.

### Anti-Patterns to Avoid
- **Putting the wrapper, export script or secret names in `packages.default`.** `tests/test_packaged_smoke.py` pins exactly 13 `bin/` names and asserts none of the five secret names appears in any wrapper text [VERIFIED: tests/test_packaged_smoke.py `EXPECTED_BINARIES`, `FORBIDDEN_IN_WRAPPERS`, `test_bin_holds_exactly_the_thirteen_expected_names`].
- **A second `withPackages` or `pythonEnv =` in `flake.nix`.** `test_flake_text_assembles_one_python_environment` asserts exactly one of each [VERIFIED: same file]. Put new code in `nix/*.nix` and avoid the string `withPackages` in flake.nix comments.
- **`wantedBy = multi-user.target` on the service**, `startAt`, `DynamicUser`, `Environment=` for any secret-adjacent value, `builtins.readFile` of anything secret, `-` prefix on `EnvironmentFile`.
- **Importing `opnix.nixosModules.default` inside the module.**
- **Running `nix develop path:.` or any `path:.` flake reference** (11+ GB copy; crashed WSL twice) [CITED: user memory + PROJECT.md constraint]. Always use the git flake (`.#...`).
- **Running the full suite or a VM test during planning-time research.**

## Don't Hand-Roll

| Problem | Don't Build | Use Instead | Why |
|---------|-------------|-------------|-----|
| TOML rendering | string templating of `vicmap.toml` | `pkgs.formats.toml { }` `.generate` | quoting, integer fidelity, tested format |
| Defaults that survive partial override | hand-copied Nix attrset | `mapAttrsRecursive (_: mkDefault)` over `builtins.fromTOML` of the repo file | module cannot drift from the dev config |
| Calendar validation | regex on `OnCalendar` | `systemd-analyze calendar` in a `runCommand` | same parser as PID 1; measured: `*-*-* 02:00:00` normalises, `nonsense` exits non-zero ("Failed to parse calendar specification 'nonsense': Invalid argument") |
| Unit syntax and exposure checks | grep of unit text | `systemd-analyze verify --man=no` and `security --offline=true --threshold` | runs on a rendered unit file without a live systemd |
| Hand runs as the service user | `sudo -u` + manual env | `systemd-run` with the shared sandbox attrset | same sandbox, locks, no root-owned files |
| Credential injection | writing secrets into a state-dir file | `EnvironmentFile=` / `LoadCredential=` | PID 1 reads root-owned sources; nothing enters the store or argv |
| Group membership for operators | `users.users.<op>.extraGroups` | `users.groups.<group>.members = cfg.operators` | no need for the user to be declared in the module's scope; `members` exists [VERIFIED: users-groups.nix:526] |
| Ordering on local PostgreSQL | `After=postgresql.service` only | `postgresql.target` | includes `postgresql-setup.service` |
| Skip-already-published decision | a parallel "audit says published" path | the existing `decide_action` (see D-229 finding) | evidence shows the existing path works |

**Key insight:** every part of this phase has an upstream mechanism; the risk is parity between two consumers of the same definition (unit vs wrapper) and secret hygiene, so the effort goes into drift tests, not features.

## Common Pitfalls

### Pitfall 1: `--config` override by argparse abbreviation
**What goes wrong:** the wrapper refuses `--config` and `--config=` but `--conf /evil` or `--co=/evil` slips through and, appearing after the injected `--config`, wins.
**Why:** argparse `allow_abbrev` defaults to true and none of the 12 CLIs disables it.
**How to avoid:** refuse the whole prefix family (Pattern 8); test each of `--c`, `--co`, `--con`, `--conf`, `--confi`, `--config`, each also as `--x=value`.
**Warning signs:** a hand run reading a config outside the state dir; root-owned files elsewhere.

### Pitfall 2: Reports and `standing.json` are not group-readable (D-222)
**What goes wrong:** operators in the service group can `cd` into `reports/<ts>/` (directories follow `UMask=0027`) but cannot read `batch.json`, `inventory.json`, `completion.json` or `standing.json`.
**Why:** report files come from `tempfile.NamedTemporaryFile` (mkstemp creates `0600`) with no `fchmod` [VERIFIED: vicmap_acquire/report.py:350-361, 887-897, 1270+]; `STANDING_MODE = 0o600` [VERIFIED: vicmap_acquire/scheduled_state.py:342], pinned by `tests/test_scheduled_state.py` lines 424 and 473. Only `LAST_RUN_MODE = 0o644` (scheduled_state.py:56) works. A default ACL does not help: mkstemp's requested `0600` zeroes the ACL mask.
**How to avoid:** decide first (Open Question 2). Either a small code change (`os.fchmod(handle.fileno(), 0o640)` in three report writers, and the standing mode pin) with test updates, or amend D-222 to "operators read `last-run.json`; reports need sudo".
**Evidence on disk:** `reports/20261207T011233223476Z/batch.json` is `-rw-------`.

### Pitfall 3: Fresh state directory on the server
**What goes wrong:** `/var/lib/vicmap-database/artifacts` is empty on the work server. `decide_action` only skips when a local zip is OK, its fingerprint matches, and the sha is in the audit. With no zip, downloadable orders are re-downloaded (about 21 of 30 today, 4.97 GB) and expired orders become `WAIT_FOR_ZIP` / `awaiting_operator_zip` standing conditions that escalate to hard failure after `standing_escalation_days = 14`.
**Why:** `read_local_zip` returns NONE when neither zip nor sidecar exists; `decide_action` then routes to DOWNLOAD or WAIT_FOR_ZIP [VERIFIED: vicmap_acquire/batch.py:305-350, batch_plan.py:331-345].
**How to avoid:** seed `artifacts/` (zips plus sidecars, 5.92 GB for the 30 current deliveries) as part of the SC5 checkpoint, or accept one night of downloads plus 9 supplied zips via the drop folder (Open Question 3). The sha in the server DB's audit must match the seeded zips or the order reloads.

### Pitfall 4: tmpfiles creates the state dir first, root-owned
**What goes wrong:** only a child tmpfiles rule exists, so tmpfiles creates `/var/lib/vicmap-database` as `root:root 0755` at boot, readable by everyone until the service first starts and `StateDirectory` fixes it.
**How to avoid:** an explicit `d ... 0750 <user> <group>` for the parent (Pattern 3). VM check: owner/mode of the state dir BEFORE the first unit start.

### Pitfall 5: Transient-unit property semantics differ from unit files
**What goes wrong:** `-p WorkingDirectory=%S/...` is rejected; an empty `-p CapabilityBoundingSet=` may not mean "drop all capabilities" (unverified); list-typed directives may append rather than replace across repeated `-p`.
**How to avoid:** absolute paths only; behavioural drift test in the VM (compare `CapBnd`, `NoNewPrivs`, `Seccomp`, `/proc/self/mountinfo` ro flags, `umask`, `id`, credential dir listing) between the real unit and a wrapper run; only trust `systemctl show` output from a system-level manager.

### Pitfall 6: opnix exits 0, then the unit starts with no secrets
**What goes wrong:** missing token -> opnix-secrets succeeds, credential files absent or stale.
**How to avoid:** `Wants`+`After` `opnix-secrets.service`; `LoadCredential=` of a missing file should fail the unit at credential setup (VM subtest with a stub that exits 0 without writing; observe and record the exact status rather than predicting it [ASSUMED]); the export script fails on empty/missing; Python preflight fails closed with `secrets_missing`.

### Pitfall 7: Breaking the existing packaging pins
**What goes wrong:** adding the wrapper to `packages.default/bin`, adding secret names to a package wrapper, or a second `withPackages` fails `tests/test_packaged_smoke.py`.
**How to avoid:** all new Nix lives in the module and `nix/*.nix`; run `python -m unittest tests.test_packaged_smoke` as a phase-gate (it builds `.#default` via the git flake).

### Pitfall 8: `nix flake check` pitfalls
- `systems` includes two darwin systems; guard linux-only checks with `lib.optionalAttrs pkgs.stdenv.hostPlatform.isLinux` so evaluation on darwin does not break.
- Assertions are not forced by evaluating `config.systemd.services...`; read `config.assertions` explicitly (failed ones) in checks. `system.build.toplevel` forces them but also forces a full system build; avoid it.
- Nix `builtins.match` is POSIX ERE, anchored to the whole string, with no `(?i)`; lowercase the key first and wrap the pattern as `.*(...).*`.
- Use `builtins.tryEval` only on values that throw; a failed assertion is data, not an exception.

### Pitfall 9: Drop-folder file modes and the operator umask
**What goes wrong:** an operator with umask `0077` drops a `0600` zip; the service user (group member, not owner) cannot read it. Group read works with the usual `0022` umask. `_check_drop_dir` needs `os.access(drop_dir, W_OK | X_OK)`, satisfied by `2770` [VERIFIED: vicmap_acquire/operator_zip.py:799-860 `_check_drop_dir`, `_remove_drop_file`]. Document; do not try to fix with ACLs.

### Pitfall 10: Timer starts the moment the module is enabled
`Persistent=true` without a stamp file does not catch up on first activation [ASSUMED], but the 02:00 elapse arrives hours after a daytime deploy. The SC5 hand run must happen right after `switch`, before the first 02:00 (D-225 ordering); there is no separate switch (deferred idea).

### Pitfall 11: stop/timeout path
On `TimeoutStartSec` expiry systemd sends SIGTERM then SIGKILL after the stop timeout [CITED: systemd.service(5)]; `run_scheduled` needs time to forward SIGTERM and write `last-run.json` (D-203). Consider `TimeoutStopSec` above the 90 s default (for example `5min`) [ASSUMED]; verify on the live run.

## Code Examples

### Verbatim in-repo values this phase depends on
- Five env names, `vicmap_acquire/scheduled.py:210-216`: `REQUIRED_SECRET_ENV_VARS = ("O365_AUTH_ID", "O365_AUTH_SECRET", "TENANT_ID", "VICMAP_DB_PASSWORD", "VICMAP_READER_PASSWORD",)`
- Lock files: `vicmap_acquire/runlock.py:37` `LOCK_FILE_NAME = ".batch.lock"`; `vicmap_acquire/scheduled.py:204` `SCHEDULED_LOCK_FILE_NAME = ".scheduled.lock"`. Both are created `0o600` with `O_NOFOLLOW` (runlock.py `acquire_run_lock`), so a non-service user gets `batch_lock_unavailable`, which is why hand runs go through the wrapper.
- State files: `scheduled_state.py:52` `LAST_RUN_FILE_NAME = "last-run.json"`, `:56` `LAST_RUN_MODE = 0o644`, `:339` `STANDING_FILE_NAME = "standing.json"`, `:342` `STANDING_MODE = 0o600`.
- `[scheduled]` keys, `vicmap.toml:106-111`: `keep_superseded = 2`, `report_retention_days = 90`, `staging_retention_days = 14`, `run_retention_days = 14`, `standing_escalation_days = 14`.
- CLI list, `flake.nix:131-144`: `"adopt_tables" "check_baseline" "discover_order" "ingest_zip" "prune_artifacts" "prune_staging" "publish_order" "read_mailbox" "run_baseline" "run_scheduled" "show_audit" "stage_order"`.
- Existing opnix references, `flake.nix:23-37`: `op://nixos-services/vicmap_database_365_credentials/username` (`O365_AUTH_ID`), `.../password` (`O365_AUTH_SECRET`), `.../tenant_id` (`TENANT_ID`), `op://nixos-services/vicmap_loader_credentials/password` (`VICMAP_DB_PASSWORD`), `op://nixos-services/vicmap_reader_credentials/password` (`VICMAP_READER_PASSWORD`).
- `[database]` defaults relevant to the VM: `host = "127.0.0.1"`, `port = 5432`, `dbname = "vicmap"`, `user = "vicmap_loader"`, `reader_user = "vicmap_reader"` (vicmap.toml:45-58).

### Real-loader check on the rendered TOML (PKG-03, MOD-03)
```nix
# Source: pattern. vicmap-python's wrapper unsets PYTHONPATH, so insert the lib dir explicitly.
pkgs.runCommand "vicmap-toml-loaders" { nativeBuildInputs = [ ]; } ''
  state=$(mktemp -d); ln -s ${configFile} "$state/vicmap.toml"      # same shape as the tmpfiles L+ link
  env -i ${pkg}/bin/vicmap-python -c '
  import sys; sys.path.insert(0, "${pkg}/lib/vicmap-database")
  from pathlib import Path; from vicmap_acquire import scheduled, config
  root = Path(sys.argv[1]); cfg = root / "vicmap.toml"
  env = {n: "planted-value" for n in scheduled.REQUIRED_SECRET_ENV_VARS}
  scheduled.preflight(cfg, env)                                       # every section loader + secret presence
  out = config.load_config(cfg).output_dir
  assert out == root.resolve() / "artifacts", out                    # config root = symlink dir, not /nix/store
  assert not str(out).startswith("/nix/store")
  ' "$state"
  touch $out
''
```
`scheduled.preflight` loads `load_config`, `load_inventory_config`, discovery and database configs, `load_batch_config`, the optional operator-zip config and `load_scheduled_config` [VERIFIED: vicmap_acquire/scheduled.py:1236-1276]. Add an independent assertion computed in shell (not by the code under test) that the expected output path is `$state/artifacts`, per the differential-oracle practice. `drop_dir` need not exist in the sandbox (only `exists()` -> `is_dir()` is checked) [VERIFIED: config.py:576-600].

### MOD-04 negative evaluations
```nix
# Source: pattern. Denylist verified: 0 hits on all 54 keys of vicmap.toml; hits on planted keys.
denyRe = ".*(pass(word|wd)?|secret|token|credential|api[_-]?key|private[_-]?key|auth[_-]?id|client[_-]?id|tenant).*";
isSecretKey = k: builtins.match denyRe (lib.toLower k) != null;
# recurse over all attribute names (sections and keys) of settings
```
Planted checks: `settings.database.password`, `settings.mailbox.client_secret`, `settings.tenant_id`, `settings.mailbox.apiKey` must each appear in the failed-assertion list; `environmentFile = "${pkgs.writeText "e" "x"}"` (a store path) must fail; relative path and `-/run/keys/x` must fail. The seven real section names and 54 keys must all pass (a data-driven check over `builtins.fromTOML` of the repo file).

### Offline calendar check
```nix
pkgs.runCommand "vicmap-calendar" { nativeBuildInputs = [ pkgs.systemd ]; } ''
  systemd-analyze calendar ${lib.escapeShellArg cfg.scheduler.onCalendar} > $out
''
```
Measured here: `*-*-* 02:00:00` -> `Normalized form: *-*-* 02:00:00`; `nonsense` -> non-zero.

### Planted-secret check design (PKG-03, SC3)
A pure evaluation cannot see runtime file contents, so a grep for a planted *value* offline is vacuous. Do two things:
1. **Offline (structural, non-vacuous):** plant markers in every *accepted* input (`environmentFile = "/run/keys/PLANTED-MARKER-PATH"`, opnix `references` containing an `op://` string) and in every *forbidden* input (must be rejected at eval). Then `closureInfo` the unit, TOML, export script, operator wrapper and `package`, and assert the marker path appears ONLY on the `EnvironmentFile=` line, never in `ExecStart`, `Environment=`, the TOML or any script, and that no assignment of the five names to a literal value exists. Add a **negative control**: a mutant fixture module that leaks (`environment.PLANTED = "marker"` or a literal export) must make the same grep fail, proving sensitivity (the project's mutant practice).
2. **VM (value-level, SC3):** write a planted env file at runtime, start the unit, then grep the store closure, `/etc/systemd/system`, the rendered TOML, `systemctl show vicmap-database.service` (all properties), `/proc/<pid>/cmdline` of the running process tree, and the journal for each planted value; all must be absent. Also run it with the opnix stub path.

## State of the Art

| Old Approach | Current Approach | When Changed | Impact |
|--------------|------------------|--------------|--------|
| Application Access Policy | Exchange RBAC for Applications | documented in `.planning/research` (page updated 2026-10-27) | CRED-02, Phase 13, not here |
| `startAt` for timers | explicit `systemd.timers` | established | randomized delay, `Persistent`, accuracy control |
| opnix env-file shape (`export NAME=...` via `opnix env --format shell`) | per-secret files via `LoadCredential=` | locked rev 0.11.0 | systemd `EnvironmentFile` does not document an `export` prefix [CITED: PITFALLS 19; unverified empirically] |
| `Persistent=true` + stamp-less timers | unchanged | | see Pitfall 10 |

**Deprecated/outdated:** opnix `templates` (v0.12.0) is not in the locked rev; do not rely on it. `DynamicUser` is rejected for this service.

## Runtime State Inventory

Not a rename/refactor phase. The one migration-like concern (seeding `/var/lib/vicmap-database` on the work server) is covered by Pitfall 3 and Open Question 3.

## Assumptions Log

| # | Claim | Section | Risk if Wrong |
|---|-------|---------|---------------|
| A1 | Leaf-level `mkDefault` merges per key through `types.toml` (priority filtering on attrsOf/listOf) | Pattern 2 | If a user override still drops defaults, MOD-03 fails; the "override one key" eval check catches it |
| A2 | `-p CapabilityBoundingSet=` (empty) on a system-level transient unit means "no capabilities" | Pattern 1, Pitfall 5 | Hand runs would have more privileges than the timer; VM drift test catches it |
| A3 | `LoadCredential=` of a missing source file fails the unit at start | Pitfall 6 | A missing opnix file might not fail loudly; export script + preflight are the backstop |
| A4 | `RestrictAddressFamilies` without `AF_NETLINK` does not break glibc name resolution to Graph/S3 | Pattern 6 | Live DNS failure on the server; SC5 run catches it; fix is adding `AF_NETLINK` |
| A5 | `ProcSubset=pid` does not break GDAL/OpenBLAS/psycopg | Pattern 6 | VM probe fails; drop `ProcSubset` |
| A6 | `Nice=10` + `IOSchedulingClass=idle` keeps wall time near 55m41s | Pattern 6 | Slower run; switch to best-effort; 4 h cap still leaves ample margin |
| A7 | `Persistent=true` does not fire on first activation of a new timer (no stamp) | Pitfall 10 | A catch-up run right after deploy before SC5 |
| A8 | Raising `TimeoutStopSec` to 5 min is enough for orderly SIGTERM handling | Pitfall 11 | `killed` record lost under SIGKILL |
| A9 | DataShare re-delivers recurring orders on roughly a weekly cadence (the 19 notifications were received 2026-11-30..2026-12-03) | Open Question 1 | If cadence differs, nightly cost differs; does not change the finding |
| A10 | The work server has no existing artifacts for the current deliveries under `/var/lib/vicmap-database` | Pitfall 3 | If it does, seeding is unnecessary |
| A11 | Real opnix would need a rebuild of its Go package inside the VM test (different nixpkgs rev) | Alternatives | If cached, the real module could be used; stub plus eval check is still safe |

## Open Questions (RESOLVED)

All seven questions are closed: Q1-3, 6 and 7 by the post-research decisions D-231 to D-235 in `12-CONTEXT.md`, Q4 and Q5 by plan 12-06's SC5 runbook. The analysis below is kept as the evidence record; each item ends with its resolution.

1. **D-229: what to do about a premise that did not reproduce?**
   - What we know (measured, local data): the 2026-12-07 batch report `reports/20261207T011233223476Z/batch.json` has 9 orders `skip_already_published` (all expired, local zip present) and 21 `download`. Of the 21 downloaded, 19 had a prior zip. For all 19, the superseded sidecar and the current sidecar differ in BOTH `message_fingerprint` and `sha256` (0 of 19 equal). FN31CO: Nov 23 zip fp `dd5902565ee0e949` (98,887,111 B), Nov 25 zip (the `superseded-20261207T011446712868Z` copy) fp `3170051c055b6dda` sha `dd7e6e6f...` (98,886,165 B), current fp `f748dbd6f1c53702` sha `49b27963...` (98,884,972 B), selected message received `2026-12-02T06:04:58`. The two orders with no superseded copy (74GB9W, K6N7VI) had `ready: 1` and received `2026-11-30`: first deliveries. Zip content for FN31CO is not identical: 18 of 130 members differ by CRC (including `a00000016.gdbtable`, 25,865,984 -> 25,864,098 bytes). `decide_action` skips only when a local zip is OK, its fingerprint equals the selected message's, and the sha is in the audit [VERIFIED: batch_plan.py:331-345]; none of the 19 satisfied the fingerprint test because the inbox contained a newer ready notification.
   - What's unclear: whether the operator wants any change at all, given there is no bypass.
   - Recommendation: record the evidence in the todo and do not add a second skip path. Keep the existing decision, which already has an independent differential oracle (`DecisionOracleTest`, D-159 anchors in `tests/test_batch_differential.py`) and a "different delivery is not skipped" anchor (`test_d159_a_zip_from_another_delivery_is_not_skipped`). If the operator still wants the audit-keyed rule, scope it explicitly as a new behaviour (skip when the audit's last published delivery fingerprint equals the selected one even with no local zip); that choice interacts with Pitfall 3 and is costly to reverse, so it needs an explicit decision, not a silent fold-in.
   - **RESOLVED (D-231):** D-229 is closed as evidence only. Plan 12-01 Task 3 records this evidence and the decision in the todo `2026-12-07-investigate-nightly-batch-re-publishing-unchanged-orders.md`; no second skip path, no audit-keyed skip, no change to `batch_plan.py` or `decide_action`.

2. **D-222: reports and `standing.json` are `0600`.** Change code (three report writers to `0640`, `STANDING_MODE`, and the two test pins) or amend D-222 so operators read `last-run.json` directly and use sudo for the rest. Recommend the small code change only if the operator confirms they want reports readable without sudo; either way it must be a deliberate task with test edits.
   - **RESOLVED (D-232):** the code change was chosen. Plan 12-01 Task 2 creates report files and `standing.json` `0640` whatever the umask (`REPORT_FILE_MODE`, `STANDING_MODE`) and updates the test pins; 12-05 (VM) and 12-06 (SC5) confirm that an operator in the service group reads them without sudo.

3. **State seeding on the work server (Pitfall 3).** Seed `artifacts/` from the previous checkout/dev copy before the first run, or accept re-download plus 9 awaiting-zip conditions? Needs an operator answer before SC5.
   - **RESOLVED (D-233):** no `artifacts/` seeding by rsync; the server re-downloads what it can on the first run. Plan 12-06's SC5 runbook has the operator copy the 9 expired orders' zips into `drop/` before the first start, so they do not become `awaiting_operator_zip` standing conditions (checked by SC5-4).

4. **Which 1Password item/vault holds the new scoped app registration (CRED-02)?** `opnix.references` must default to something; the current O365 references point at `vicmap_database_365_credentials`. D-227 says the new registration exists before execution.
   - **RESOLVED (plan 12-06 runbook, D-227):** no item name is hard-coded in the module. Plan 12-04 keeps `opnix.references` defaulting to the current item (`nix/secrets.nix`) and overridable; plan 12-06 lists the scoped registration's 1Password item as operator `user_setup` (vault `nixos-services`), its host snippet sets the three O365 references to that item as placeholders the operator fills, and SC5-8 compares sha256 prefixes to prove the server is not reading the old tenant-wide credential.

5. **`AF_NETLINK`.** D-228 fixes three families. Keep as decided and let SC5 decide, or add `AF_NETLINK` now as insurance (PITFALLS suggests it)? Recommend following D-228 and fixing only on evidence.
   - **RESOLVED (D-228 kept; decided on SC5 evidence in plan 12-06):** plan 12-03 pins `RestrictAddressFamilies` to exactly `AF_UNIX`, `AF_INET`, `AF_INET6`, with no `AF_NETLINK` insurance. Plan 12-06's runbook contingency treats network or name-resolution failure codes, while the host itself resolves `graph.microsoft.com`, as `AF_NETLINK` evidence (assumption A4) to record for a follow-up gap plan, with no hand edit of the unit.

6. **`python` dispatch in the wrapper.** D-220 limits dispatch to the `clis` binding. The VM probe and operator debugging want `vicmap-python`. Recommend a documented `python` subcommand without `--config` injection (still sudo-only, same sandbox), or export the shared attrset for the test only.
   - **RESOLVED (D-235):** the wrapper gets a `python` subcommand that runs `vicmap-python` as the service user against the state dir with no `--config` injection, sudo-only and in the same sandbox (plan 12-04); plan 12-05's VM probes use it.

7. **D-228 wording `After=postgresql.service`.** Recommend `postgresql.target` (Standard Stack, Alternatives).
   - **RESOLVED (D-234):** the unit orders `After=`/`Wants=postgresql.target` when `services.postgresql.enable`; plan 12-03 implements it and its module-eval check pins that `postgresql.service` appears in neither list.

## Environment Availability

| Dependency | Required By | Available | Version | Fallback |
|------------|------------|-----------|---------|----------|
| Nix | all checks | yes | 2.35.6 | none needed |
| `/dev/kvm` | VM test | yes (`crw-rw-rw-`, system-features include `kvm nixos-test`) | n/a | TCG (slow) |
| `systemd-analyze` (host) | local probing only | yes | 260.5 (pinned module/tests use 261.1 from nixpkgs) | n/a |
| Passwordless sudo | not required; not used | present but unused | n/a | n/a |
| RAM | VM test | 15 GB total, 13 GB free | n/a | reduce VM memory |
| opnix locked module source | offline eval check | yes (`/nix/store/hkbyfrlyxg6qfw7yd9cbq0nplc8db8s3-source`) | 0.11.0 | n/a |
| Network at check time | none (offline) | not needed | n/a | n/a |
| Real Graph/S3/opnix/PostgreSQL with data | SC5 | only on the server | n/a | human checkpoint |

**Missing dependencies with no fallback:** none for planning. SC5 requires the real server and the CRED-02 registration (operator prerequisite).
**Missing dependencies with fallback:** real opnix in the VM -> stub module plus an offline eval check against the real module.

## Validation Architecture

### Test Framework
| Property | Value |
|----------|-------|
| Framework | Nix `checks` (runCommand, eval), `pkgs.testers.runNixOSTest`; Python `unittest` (existing 2076 tests) for D-229/D-230 |
| Config file | none - see Wave 0 (`nix/checks.nix`, `nix/vm-test.nix`) |
| Quick run command | `nix build .#checks.x86_64-linux.<name> --no-link` (git flake, never `path:`) |
| Full suite command | `nix flake check` (offline) plus `nix build .#checks.x86_64-linux.vm --no-link` for the VM test |

### Phase Requirements -> Test Map
| Req ID | Behavior | Test Type | Automated Command | File Exists? |
|--------|----------|-----------|-------------------|-------------|
| PKG-03 | flake check passes offline with module eval, TOML loaders, calendar, planted-secret grep, `env -i` smoke | check | `nix flake check` | Wave 0 |
| PKG-03 | `env -i` smoke of a packaged CLI from a non-repo cwd | check | `nix build .#checks.x86_64-linux.smoke-env-i --no-link` | Wave 0 |
| RUN-05 | wrapper refuses `--config` family and unknown CLI; no unit started | check (script run with stub `systemd-run`) | `nix build .#checks.x86_64-linux.operator-wrapper --no-link` | Wave 0 |
| RUN-05 | wrapper runs CLI as service user, passes exit status, shares locks, leaves no root-owned files | VM | `nix build .#checks.x86_64-linux.vm --no-link` | Wave 0 |
| MOD-01 | timer exists, `Persistent` configurable, calendar valid, service not wanted by multi-user | eval + check + VM | `nix build .#checks.x86_64-linux.module-eval --no-link`; `.#checks.x86_64-linux.calendar` | Wave 0 |
| MOD-02 | static user, group, state layout, drop dir `2770`, operators in group | VM | `nix build .#checks.x86_64-linux.vm --no-link` | Wave 0 |
| MOD-03 | override one key keeps others; TOML valid by real loaders; config root is the symlink dir | eval + check + Python | `.#checks.x86_64-linux.settings-merge`; `.#checks.x86_64-linux.toml-loaders`; `python -m unittest tests.test_scheduled_config` | check Wave 0 / Python exists |
| MOD-04 | planted secret-looking key and store-path `environmentFile` rejected; real keys accepted | eval | `nix build .#checks.x86_64-linux.module-assertions --no-link` | Wave 0 |
| MOD-05 | oneshot, `TimeoutStartSec`, `X-RestartIfChanged=false`, ordering, `LogRateLimitIntervalSec=0`, hardening | check + VM | `.#checks.x86_64-linux.unit-verify` (systemd-analyze verify + security threshold); VM `systemctl show` assertions | Wave 0 |
| MOD-07 | VM boots, timer active, unit runs as service user with state layout and hardening, structured failure at Graph, `last-run.json` present | VM | `nix build .#checks.x86_64-linux.vm --no-link` | Wave 0 |
| CRED-01 | `environmentFile` path and opnix `LoadCredential` path produce the same 5 env names; unit not in opnix lists; secret absent from closure/argv | eval + VM | `.#checks.x86_64-linux.opnix-contract`; `.#checks.x86_64-linux.planted-secret`; VM | Wave 0 |
| D-230 | `.batch.lock` stand-down leaves `last-run.json`/`standing.json` byte-identical, one `run_finished` | Python | `python -m unittest tests.test_run_scheduled tests.test_scheduled tests.test_scheduled_state` | exists; extend |
| D-229 | skip decision unchanged and covered by the existing oracle | Python | `python -m unittest tests.test_batch_differential tests.test_batch_plan` | exists |
| (pins) | packaging pins unbroken | Python | `python -m unittest tests.test_packaged_smoke` | exists |

VM-test assertions to include (each an observation, not a prediction): user and group exist (`id vicmap-database`); state dir owner/group/mode `0750` BEFORE first start; `drop` is `2770` with the service group; `vicmap.toml` is a symlink into `/nix/store` (`readlink`) and `config_root` resolves to the state dir; timer `is-active`, `systemctl show -p Persistent,OnCalendar`; `X-RestartIfChanged=false` and `X-StopIfChanged=false` in the unit file; `TimeoutStartUSec` = 4 h; `Type=oneshot`, `User`, `UMask`, `ProtectSystem`, `NoNewPrivileges`, `RestrictAddressFamilies`; planted env file -> start unit -> expect non-zero (Graph unreachable; point `login.microsoftonline.com`/`graph.microsoft.com` at 127.0.0.1 via `networking.hosts` so it fails fast [ASSUMED]) -> `last-run.json` exists, outcome `failed`, `retention` step `ok`, closed-vocabulary codes only, exactly one `run_finished` line in `journalctl -u vicmap-database`; hardening probe (always-on, from the unmodified `sandbox`): `ogrinfo --version`, pyogrio read of the repo fixture, pyproj grid transform, psycopg connect to local PostgreSQL; non-gating probe with MDWE+SystemCallFilter; wrapper drift test (same probe under unit vs wrapper identical on `NoNewPrivs`, `CapBnd`, `Seccomp`, mountinfo ro flags, umask, uid/gid); wrapper exit-status pass-through (a CLI that exits non-zero); a file created by a wrapper run is owned by the service user; operator in `operators` can write to `drop` as themselves; opnix stub: files present -> same five names exported; stub exits 0 with no files -> unit fails closed; planted-secret grep over closure, unit text, TOML, `systemctl show`, `/proc/<pid>/cmdline`, journal.

### Sampling Rate
- **Per task commit:** the single relevant `nix build .#checks.x86_64-linux.<name> --no-link` or `python -m unittest <module>` (all under 30 s except VM)
- **Per wave merge:** `nix flake check` plus `python -m unittest tests.test_packaged_smoke tests.test_scheduled tests.test_run_scheduled tests.test_scheduled_state`
- **Phase gate:** `nix flake check` green, VM check green, full Python unittest suite green before `/gsd-verify-work`; SC5 live run recorded by the operator

### Wave 0 Gaps
- [ ] `nix/module.nix`, `nix/operator-wrapper.nix`, `nix/checks.nix`, `nix/vm-test.nix` - new
- [ ] `flake.nix`: `inputs@{ self, ... }`, `flake.nixosModules.default`, `perSystem.checks` (linux-only), `passthru.clis`, shared opnix references attrset
- [ ] Python: D-230 gate (`write_state = False` when `_execute` returns `_STOOD_DOWN`; extend the 11-08 interleaving/boundary tests; amend D-200 text, `run_scheduled.py` docstring line about writing state, RUN-03 wording)
- [ ] Decision-dependent: report/standing modes (Open Question 2)

## Security Domain

### Applicable ASVS Categories

| ASVS Category | Applies | Standard Control |
|---------------|---------|-----------------|
| V2 Authentication | no (no interactive auth); service credentials only | secrets via `EnvironmentFile=`/`LoadCredential=`, never store/argv |
| V3 Session Management | no | n/a |
| V4 Access Control | yes | static user, `0750` state, `2770` drop with group, sudo-only wrapper (D-218), group membership via `users.groups.<g>.members`, opnix `onepassword-secrets` group NOT granted to the service user |
| V5 Input Validation | yes | wrapper refuses `--config` family and unknown CLIs; settings key denylist and store-path assertion at eval; argv passed without a shell |
| V6 Cryptography | no new cryptography | never hand-roll; secrets handled by systemd/opnix |
| V12/V14 Configuration | yes | hardening block, `systemd-analyze security --offline` threshold in checks, `ProtectProc=invisible` so `/proc/<pid>/environ` is not exposed to other users |

### Known Threat Patterns for this stack

| Pattern | STRIDE | Standard Mitigation |
|---------|--------|---------------------|
| Secret reaches `/nix/store` (settings key, store-path `environmentFile`, `Environment=`, `builtins.readFile`) | Information disclosure | eval assertions, `types.str` + not-store-path + absolute check, planted-marker and VM value-level grep with a negative control |
| Secret in argv / `systemctl show` | Information disclosure | export script reads credential files into env, no `Environment=` values; VM greps `systemctl show` and `/proc/*/cmdline` |
| Wrapper `--config` override by abbreviation | Tampering | refuse the whole prefix family, test each form |
| Operator (group member) drops a hostile zip | Tampering / DoS | existing extraction limits (`max_total_bytes`, `max_member_count`, `max_compression_ratio`), drop-dir symlink refusal and `_same_file` checks; group access is the operator's own privilege boundary |
| Root-owned files from hand runs | Elevation / DoS | wrapper runs as service user through `systemd-run`; VM asserts ownership |
| opnix silent success with no secrets | Spoofing / DoS | preflight `secrets_missing`, export script empty-file check, ordering after `opnix-secrets.service` |
| Restart-on-change killing a multi-hour batch | DoS | `restartIfChanged = false`, `stopIfChanged = false`, assertion that the unit is not in opnix `services` lists |
| Child processes inherit all secrets (`ogr2ogr` env) | Information disclosure | known (`staging.py` passes `{**os.environ, "PGPASSWORD": ...}`); Phase 12 does not widen it; note for Phase 13's separate notify credential |

## Sources

### Primary (HIGH confidence)
- Repo files read this session: `flake.nix`, `vicmap.toml`, `vicmap_acquire/config.py` (loaders, key sets, drop-dir validation), `vicmap_acquire/scheduled.py` (preflight, `_execute`, `run_cycle`), `vicmap_acquire/scheduled_state.py` (modes), `vicmap_acquire/runlock.py`, `vicmap_acquire/batch_plan.py`, `vicmap_acquire/batch.py` (`read_local_zip`, `_gather`), `vicmap_acquire/operator_zip.py` (`_check_drop_dir`, `_remove_drop_file`), `vicmap_acquire/report.py` (writers), `vicmap_acquire/graph.py`, `run_scheduled.py`, `tests/test_packaged_smoke.py`
- opnix module at locked rev: `/nix/store/hkbyfrlyxg6qfw7yd9cbq0nplc8db8s3-source/nix/module.nix` (631 lines, read in full) and `nix/package.nix`
- Pinned nixpkgs source `/nix/store/wswvrdgsdx3zq9gy1mqnbqnvdh087bbn-source`: `nixos/lib/systemd-lib.nix:798-808`, `nixos/lib/systemd-unit-options.nix:546-586`, `nixos/modules/system/boot/systemd/tmpfiles.nix`, `nixos/modules/services/databases/postgresql.nix:743-763`, `lib/types.nix:1627-1653`, `pkgs/pkgs-lib/formats.nix:472-492`, `nixos/modules/config/users-groups.nix:526`, `pkgs/build-support/testers/default.nix:196`
- Local measurements: `reports/20261207T011233223476Z/batch.json`, `reports/20261207T020612481849Z/completion.json`, `last-run.json`, `artifacts/**/*.provenance.json` and zip member CRCs (Python `-I`), `systemd-analyze calendar/verify/security --offline`, `systemd-run --user` property probes, argparse abbreviation probe
- freedesktop.org systemd-run(1), systemd.service(5), systemd.exec(5) (fetched; exec page truncated before LoadCredential/EnvironmentFile/MDWE, which therefore rest on the research files)

### Secondary (MEDIUM confidence)
- `.planning/research/SUMMARY.md`, `STACK.md`, `PITFALLS.md` (v0.3 research, 2026-11-30): hardening starting set, opnix pattern, journald, `EnvironmentFile` caveats

### Tertiary (LOW confidence, needs validation)
- Behaviour of `-p CapabilityBoundingSet=` on a system manager; `LoadCredential=` on a missing source; `AF_NETLINK` need; `ProcSubset=pid` vs GDAL; `Persistent=true` first-activation; `export` prefix in a systemd `EnvironmentFile`

## Metadata

**Confidence breakdown:**
- Standard stack: HIGH - all versions read from the lock and offline eval; no new dependencies
- Architecture: MEDIUM-HIGH - module/timer/tmpfiles idioms verified in nixpkgs source; shared-attrset parity for `systemd-run` needs the VM drift test
- Pitfalls: HIGH for items marked VERIFIED (argparse abbreviation, report modes, packaging pins, D-229 evidence); MEDIUM for sandbox/GDAL items until the VM and SC5 runs

**Research date:** 2026-12-08
**Valid until:** 2026-12-22 for the flake-pinned facts (nixpkgs/opnix are locked, so stable until `nix flake update`); the D-229 evidence is a snapshot of the local `artifacts/` and `reports/` trees
