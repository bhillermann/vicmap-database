# Technology Stack - v0.3 Scheduling

**Project:** Vicmap Database
**Milestone:** v0.3 Scheduling (subsequent milestone; v0.1/v0.2 stack unchanged and not re-researched)
**Researched:** 2026-11-30
**Overall confidence:** HIGH for Nix packaging and module idioms (verified against the pinned nixpkgs source), HIGH for opnix (read the module at the locked rev and at `main`), MEDIUM-HIGH for Exchange RBAC-scoped `Mail.Send` (official docs say yes; needs the live accept/deny test below), HIGH that `pg_ls_dir`/`pg_stat_file` cannot measure free space.

This file lists only what is NEW or CHANGED for v0.3. The existing runtime (Python, psycopg 3, pyogrio, pyproj, GDAL, python-o365 2.1, html5lib) stays as it is.

## Headline Decisions

1. **Package with `stdenvNoCC.mkDerivation` + `makeWrapper` + `python3.withPackages`**, not `buildPythonApplication`. The scripts import each other as top-level modules (`from read_mailbox import AcquisitionConfig`). Keeping the flat layout and wrapping `python <script>` needs no repo restructure.
2. **The TOML must be copied into `StateDirectory` as a real file, never passed from the Nix store.** `config.py` resolves `artifacts/`, `runs/`, `reports/` relative to `path.parent.resolve()` and rejects `..` and absolute paths. A store-path `--config` would resolve those directories into `/nix/store` (read-only). This is the single biggest integration trap.
3. **Fixed system user, not `DynamicUser`.** The drop folder is operator-written, the state is long-lived, and Postgres auth is by password over TCP, so there is no peer-auth reason to prefer a dynamic user.
4. **Secrets reach the process through systemd `LoadCredential=` into a wrapper that exports the existing env var names.** `environmentFile` remains the default path and maps to `EnvironmentFile=`. opnix output files are consumed as credentials. Do not put the unit in opnix's `services` list (that would restart the unit, which runs a whole batch).
5. **Failure email: python-o365 2.1 `Message.send()` from a new `vicmap_acquire/notify.py`, triggered by systemd `OnFailure=`.** No new Python dependency. Scope the `Mail.Send` grant in Exchange RBAC for Applications to the single `automations@` mailbox. Do not consent `Mail.Send` in Entra.
6. **Free disk on the DB server cannot be read with `pg_ls_dir`/`pg_stat_file`** (they return file sizes, not filesystem free space; there is no built-in free-space function, not even in PostgreSQL 19 docs). Use, in order: local `statvfs` through the already-existing `[batch] free_space_check_paths`; the `system_stats` extension for a remote DB; a configured size budget with `pg_database_size()` as a fallback.

## Version Baseline (verified against the flake's pinned nixpkgs `0ae2bc1`, nixos-unstable, offline `nix eval`)

| Component | Version | Source / confidence |
|-----------|---------|---------------------|
| Python | 3.14.7 | `python3.version`, HIGH |
| GDAL (CLI + libgdal) | 3.13.2 | `gdal.version`, HIGH |
| PROJ | 9.8.1 | `proj.version`, HIGH |
| pyproj | 3.7.2 | HIGH |
| pyogrio | 0.13.0 | HIGH |
| psycopg | 3.3.4 | HIGH |
| msal | 1.37.0 | HIGH |
| PostgreSQL (nixpkgs default `postgresql`) | 18.6 | HIGH |
| systemd | 261.1 | HIGH |
| python-o365 | 2.1 (released 2025-02-11, still the latest release) | GitHub releases, HIGH |
| opnix | locked rev `0ea3a9e` (0.11.x line); latest is **v0.12.0 (2026-11-21)** | GitHub, HIGH |
| `system_stats` (EDB PG extension) | 4.1 in nixpkgs (upstream v4.1, 2026-05-06) | nixpkgs source + GitHub, HIGH |

The package must be built from the flake's own pinned `nixpkgs`, not the host's. PROJ/pyproj grid behaviour was settled empirically on exactly this combination (see the `projDataDir` comment in `flake.nix`). Consequence: the server closure may carry two nixpkgs generations. That is acceptable. Document `inputs.nixpkgs.follows = "nixpkgs"` as an opt-in and re-run the live grid check if a consumer does it.

## 1. Nix Packaging

### Recommended: `packages.default` = flat install + `makeWrapper`

| Technology | Purpose | Why |
|------------|---------|-----|
| `pkgs.stdenvNoCC.mkDerivation` | Install scripts + `vicmap_acquire/` + `db/*.sql` flat into `$out/libexec/vicmap-database/` | Preserves `sys.path[0] == script dir`, so the cross-script imports keep working. No `pyproject.toml`, no `py-modules` list, no rename of generic module names (`read_mailbox`, `stage_order`) into site-packages. |
| `pkgs.makeWrapper` (`makeWrapper` in `nativeBuildInputs`) | One wrapper per CLI: `--set PROJ_DATA`, `--prefix PATH`, `--set PYTHONDONTWRITEBYTECODE 1` | Bakes the runtime environment into the executable. The service, an operator shell and `nix run` all behave identically. |
| `python3.withPackages (ps: [ python-o365 ps.html5lib ps.pyogrio ps.pyproj ps.psycopg ps.requests ])` | The interpreter closure | Same set as today's devShell. Add `ps.requests` explicitly: the code imports it directly (`download.py`) and today gets it only transitively from python-o365. |
| `lib.fileset.toSource` | Filter the source | Edits to `.planning/` and `tests/` no longer change the package hash. |
| `pkgs.writeShellApplication` | The thin scheduled-run orchestrator only (see section 2) | Gives shellcheck and `set -euo pipefail` for the 20-line "batch, check, prune" sequence. Do not use it to wrap the Python CLIs (PATH-only; cannot set `PROJ_DATA` cleanly alongside the interpreter). |

Why not the alternatives:

| Approach | Verdict | Reason |
|----------|---------|--------|
| `buildPythonApplication` | No | Needs a new `pyproject.toml`; 10+ top-level scripts would become `py-modules`, and each needs a `main()` entry point and a `[project.scripts]` row. It gives `pythonImportsCheck` and nothing else this milestone needs. Revisit only if the layout is ever packaged properly (new milestone). |
| `python.withPackages` + a hand-written shell wrapper | Subsumed | That is what `makeWrapper` does, with less escaping risk. |
| `poetry2nix` / `uv2nix` / pip | No | The dependency set is nixpkgs-curated and vendored by hash on purpose (supply-chain audit notes in `flake.nix`). |

### Sketch (integration point: share one `pythonEnv` between the devShell and the package so dev == prod)

```nix
# in perSystem's let-block, next to projDataDir and python-o365
pythonEnv = pkgs.python3.withPackages (ps: [
  python-o365 ps.html5lib ps.pyogrio ps.pyproj ps.psycopg ps.requests
]);

vicmapApp = pkgs.stdenvNoCC.mkDerivation {
  pname = "vicmap-database";
  version = "0.3.0";
  src = lib.fileset.toSource {
    root = ./.;
    fileset = lib.fileset.unions [
      (lib.fileset.difference (lib.fileset.fileFilter (f: f.hasExt "py") ./.) ./tests)
      ./db
      ./vicmap.toml          # shipped as an example only
    ];
  };
  nativeBuildInputs = [ pkgs.makeWrapper ];
  dontBuild = true;
  installPhase = ''
    d=$out/libexec/vicmap-database
    mkdir -p $d $out/bin $out/share/vicmap-database
    cp -r *.py vicmap_acquire db $d/
    cp vicmap.toml $out/share/vicmap-database/vicmap.example.toml
    for s in run_baseline check_baseline prune_staging ingest_zip show_audit adopt_tables; do
      makeWrapper ${pythonEnv}/bin/python $out/bin/vicmap-''${s//_/-} \
        --add-flags "$d/$s.py" \
        --set PROJ_DATA ${projDataDir} \
        --set PYTHONDONTWRITEBYTECODE 1 \
        --prefix PATH : ${lib.makeBinPath [ pkgs.gdal ]}
    done
  '';
};
```

and `packages.default = vicmapApp;` (plus `apps.default` is unnecessary).

Integration facts verified in the repo and nixpkgs:
- `ogrinfo` / `ogr2ogr` are invoked by bare name (`discovery.py:234`, `staging.py:524`), so `--prefix PATH : ${pkgs.gdal}/bin` is sufficient. The nixpkgs `gdal` CLI is an unwrapped ELF with its data directory compiled in (`share/gdal` is present, no `GDAL_DATA` wrapper needed). Same as the devShell today, where only `PROJ_DATA` is exported.
- Do NOT run the interpreter with `-I` (isolated mode drops script-dir from `sys.path` and breaks the cross-script imports).
- `psql` is not needed at runtime (the app uses psycopg). Only provisioning needs it (section 5).

### Do not run `unittest discover` as a naive Nix check
`tests/test_repository_policy.py` shells out to `git check-ignore` against a real `.git`, and the live tiers need a database. Inside the sandbox these fail or skip unpredictably. If a unit check is wanted, run a named subset of offline modules in `checks`, and keep the full suite in the dev shell (2076 tests today). Add a `checks.<system>.nixos-module-eval` and a `pkgs.testers.runNixOSTest` smoke test instead (section 2).

## 2. NixOS Module (`nixosModules.default`)

### Wiring in flake-parts
Module goes in the top-level `flake = { ... }` attribute (not `perSystem`):

```nix
flake.nixosModules.default = { pkgs, lib, ... }: {
  imports = [ ./nix/module.nix ];
  services.vicmap-database.package =
    lib.mkDefault self.packages.${pkgs.stdenv.hostPlatform.system}.default;
};
```
(`inputs@{ self, flake-parts, ... }` in `outputs`.) Use `lib.mkPackageOption`-style `package` option so consumers can override it.

**Do not `import opnix.nixosModules.default` inside our module.** If the host also imports it from a different rev, option declarations collide. The host imports opnix; our module only writes into `services.onepassword-secrets` when `opnix.enable = true`.

### Idioms (all verified present in the pinned nixpkgs)

| Need | Use | Notes |
|------|-----|-------|
| TOML settings | `pkgs.formats.toml { }`: `.type` for the option, `.generate "vicmap.toml" cfg.settings` | Uses `json2x`/remarshal; Nix has no `null`, so omit optional keys instead. Nix integers carry the 10 GiB values fine. Keep dirs as strings, not paths (paths would be copied into the store). |
| Defaults that survive a partial override | `config.services.vicmap-database.settings = lib.mapAttrsRecursive (_: lib.mkDefault) defaults;` with option `default = { }` | A plain `default = {...}` on a `types.toml`/`attrsOf` option is dropped WHOLESALE the moment a user sets any single key (default priority 1500 loses to any normal definition). Leaf-level `mkDefault` merges per key. Lists override as whole values, which is what you want for `allowed_senders`. |
| Timer | explicit `systemd.timers.vicmap-database` with `timerConfig = { OnCalendar = cfg.scheduler.onCalendar; Persistent = true; RandomizedDelaySec = ...; }` | Not `startAt` (cannot cleanly add randomized delay or accuracy). Validate the raw string at build time with a `runCommand` that runs `${pkgs.systemd}/bin/systemd-analyze calendar "$str"` so a typo fails the build, not the switch. Persistent=true gives catch-up after downtime. |
| Service type | `Type = "oneshot"`, no `Restart=`, `TimeoutStartSec = "6h"` (option) | A hung load must eventually fail and alert. Multiple `ExecStart=` would stop at the first failure and `-` prefixes discard exit codes, so use one orchestrator script. A timer firing while the unit is still active is a no-op; the app's own `flock` on `runs/.batch.lock` is the second guard. |
| Orchestration | one `writeShellApplication` `vicmap-scheduled-run`: `rc=0; vicmap-run-baseline --config "$cfg" --drop-folder ... \|\| rc=$?; vicmap-check-baseline --config "$cfg" \|\| rc=$?; vicmap-prune-staging --config "$cfg" --older-than 24h --yes \|\| rc=$?; exit $rc` | Check and prune still run after a partial batch failure; the unit fails if any step failed. Confirm the exact CLI flags against `run_baseline.py`/`prune_staging.py` at plan time. |
| State | `StateDirectory = "vicmap-database"`, `StateDirectoryMode = "0750"`, `UMask = "0027"`, `WorkingDirectory = "/var/lib/vicmap-database"` | Matches the v0.3 requirement. NixOS's own postgresql unit uses the same mode/UMask pair. |
| Config placement | in the script: `install -m 0640 ${cfgFile} "$STATE_DIRECTORY/vicmap.toml"` then `--config "$STATE_DIRECTORY/vicmap.toml"` | Real file whose parent is the state dir (see headline 2). Re-installed every run, so a rebuild is always picked up. Use `install`, never `ln -s` (`Path.resolve()` would follow the symlink back into the store). |
| Drop folder | absolute `drop_dir` default `/var/lib/vicmap-database/drop` (sibling of artifacts/runs/reports, never inside them), created by `systemd.tmpfiles.rules = [ "d ${dropDir} 2770 ${user} ${dropGroup} -" ]` | `config.py` requires an absolute path that is not, contains or sits inside the artifacts/runs/reports directories. Setgid dir with a group option lets an operator drop `Order_<ID>.zip`. If the operator points it outside the state dir, add it to `ReadWritePaths`. |
| User | fixed system user `vicmap-database` (option `scheduler.user`, default that name). Create it only when the value equals the default: `users.users.${cfg.scheduler.user} = lib.mkIf (cfg.scheduler.user == "vicmap-database") { isSystemUser = true; group = ...; }` | DynamicUser rejected: its state lives under `/var/lib/private/...` with a changing uid, which is hostile to an operator-writable drop folder and to long-lived `artifacts/`. |
| After/Wants | `after = [ "network-online.target" ] ++ lib.optional localPg "postgresql.service"`, `wants` network-online; with opnix add `after`/`wants` `opnix-secrets.service` | A Persistent timer can fire at boot before secrets are fetched. |
| DB free-space path | when the DB is local, default `settings.batch.free_space_check_paths = [ "/var/lib/postgresql" ]` and a `min_free_bytes` | See section 5 for the permission detail. |

### Hardening block (start here; every line should be confirmed by running the real batch in a VM test)

```nix
serviceConfig = {
  User = cfg.scheduler.user; Group = cfg.group;
  NoNewPrivileges = true;
  CapabilityBoundingSet = [ "" ];
  PrivateTmp = true; PrivateDevices = true;
  ProtectSystem = "strict"; ProtectHome = true;
  ProtectKernelTunables = true; ProtectKernelModules = true; ProtectKernelLogs = true;
  ProtectControlGroups = true; ProtectClock = true; ProtectHostname = true;
  ProtectProc = "invisible"; ProcSubset = "pid";
  RestrictAddressFamilies = [ "AF_INET" "AF_INET6" "AF_UNIX" ];  # AF_UNIX: local PG socket + journald
  RestrictNamespaces = true; RestrictRealtime = true; RestrictSUIDSGID = true;
  LockPersonality = true; RemoveIPC = true;
  SystemCallArchitectures = "native";
  SystemCallFilter = [ "@system-service" "~@privileged" ];
  # Be a polite neighbour on the DB host during a 28 GB reload:
  Nice = 10; IOSchedulingClass = "idle";
  # MemoryDenyWriteExecute: leave OFF until a VM test proves GDAL/PROJ/pyogrio/psycopg run under it.
};
```
NixOS's own postgresql unit (`MemoryDenyWriteExecute = mkDefault (jit == "off")`) shows the pattern; it is a known hazard for native extension stacks, so treat it as a tested opt-in, not a default. `systemd-analyze security vicmap-database.service` is the acceptance measure. `ProtectSystem=strict` means every writable path (state dir, a non-default drop dir, `RuntimeDirectory` if used) must be explicit.

### Tests for the module
- `checks.x86_64-linux.module-eval`: evaluate a minimal `nixosSystem` with the module enabled; assert the rendered TOML parses and the timer string validates.
- `pkgs.testers.runNixOSTest` (present in the pinned nixpkgs): VM with `services.postgresql` + PostGIS, the module enabled with a dummy `environmentFile`, run `vicmap-check-baseline --help`/an offline path, and assert `systemctl show vicmap-database.service` hardening properties. This is the vehicle that proves the sandbox/`ProtectSystem=strict`/write-path/`PROJ_DATA` story without touching the real server.
- A live-grid assertion (`pyproj` finds `au_icsm_GDA94_GDA2020_conformal_and_distortion.tif` under the wrapper's `PROJ_DATA`) belongs in the same test, since that is the failure that cost 03-01 a research cycle.

## 3. Secrets

### Default: `environmentFile`
`services.vicmap-database.environmentFile = "/run/keys/vicmap.env"` becomes `EnvironmentFile = cfg.environmentFile`. PID 1 reads it as root, so a `0600 root:root` file works for a non-root service user. Required keys: `O365_AUTH_ID`, `O365_AUTH_SECRET`, `TENANT_ID`, `VICMAP_DB_PASSWORD`, `VICMAP_READER_PASSWORD`. Caveat for the docs: systemd parses `KEY=value` with quote and backslash rules, so a generated password containing `"`, `\`, or a trailing space can be misparsed. Recommend alphanumeric-plus-safe-symbol generated passwords.

### Optional: opnix (`services.onepassword-secrets`)
How the module (read at the locked rev `0ea3a9e` and at `main`) behaves, and what that implies:

- Each secret becomes a **separate file** at `outputDir/<name>` (default `/var/lib/opnix/secrets/<name>`, mode `0600`, owner root). Names must match `^[a-z][a-zA-Z0-9]*$` (camelCase; the module throws otherwise). The computed `config.services.onepassword-secrets.secretPaths.<name>` gives the path.
- `opnix-secrets.service` is a root oneshot with `RemainAfterExit`, ordered after `network-online.target`. Our service must be ordered `after` and `wants` it.
- **Do NOT put our service in `secrets.<n>.services` or `systemdIntegration.services`.** With change detection (default on) opnix *restarts* listed services when a secret changes. Restarting a oneshot unit = starting a full batch. Order manually instead.
- Missing token file makes `opnix-secrets` exit 0 with a warning (so a service can start with stale or absent secrets). Make the wrapper fail loudly if a required credential file is empty or missing.

Recommended consumption: `LoadCredential=` per secret (systemd reads root-owned files and exposes them under `$CREDENTIALS_DIRECTORY`, readable only by the service user), plus a wrapper that exports the existing names:

```nix
LoadCredential = lib.mapAttrsToList (n: p: "${n}:${p}") credFiles;
# script: export O365_AUTH_SECRET="$(< "$CREDENTIALS_DIRECTORY/o365AuthSecret")"  (repeat; fail if empty)
```
This avoids EnvironmentFile quoting hazards (the file is raw), leaves the Python code untouched, and works with the opnix version already locked. The `environmentFile` and credential paths feed the same env var names, so the app has one input contract.

When opnix is enabled the module writes (only under `lib.mkIf cfg.opnix.enable`):
```nix
services.onepassword-secrets.secrets = {
  vicmapO365AuthId     = { reference = "op://nixos-services/o365_app_credentials/username"; };
  vicmapO365AuthSecret = { reference = "op://nixos-services/o365_app_credentials/password"; };
  vicmapTenantId       = { reference = "op://nixos-services/o365_app_credentials/tenant_id"; };
  vicmapDbPassword     = { reference = "op://nixos-services/vicmap_loader_credentials/password"; };
  vicmapReaderPassword = { reference = "op://nixos-services/vicmap_reader_credentials/password"; };
};
```
Move these references out of `opnixEnvConfig` into one shared attrset used by both the devShell `opnix env` call and the module, so there is one source of truth. Make the references overridable options (`opnix.references.*`).

### opnix version note (optional upgrade, not required)
opnix **v0.12.0 (2026-11-21)** adds `services.onepassword-secrets.templates` (render an env-style file from placeholders at runtime, then point `environmentFile` at `templatePaths.<name>`). Nice, but: it requires `nix flake update opnix` (the lock is pre-0.12), the substitution does no escaping (same quoting hazard as above), and `docs/configuration-reference.md` still says templates do not exist (docs lag the code). Prefer `LoadCredential` and treat templates as a later convenience.

## 4. Failure Email via Microsoft Graph `sendMail`

### Mechanism: python-o365 2.1 (no new dependency)
Checked in the v2.1 source: `Mailbox.new_message()` returns a `Message` whose `main_resource` is the mailbox, `Message.send(save_to_sent_folder=False)` POSTs to `/users/{mailbox}/sendMail` with `saveToSentItems: false`, and a falsy response is returned for 4xx/5xx. The Graph docs confirm `POST /users/{id|upn}/sendMail`, application permission `Mail.Send`, response `202 Accepted` (accepted, not delivered).

```python
account = Account((client_id, secret), auth_flow_type="credentials",
                  tenant_id=tenant_id, token_backend=MemoryTokenBackend())
account.authenticate(requested_scopes=["https://graph.microsoft.com/.default"])
msg = account.mailbox(resource="automations@vegetationlink.com.au").new_message()
msg.to.add(recipients); msg.subject = subject
msg.body_type = "Text"; msg.body = body          # default body_type is HTML; set Text explicitly
ok = msg.send(save_to_sent_folder=False)         # treat anything but True as failure
```
Do NOT set `msg.sender` (sending "from" a different address than the `/users/` resource is rejected).

Why python-o365 over raw `requests`+msal: it is already vendored and audited, reuses the exact auth path and the injectable `account_factory` test seam used by `GraphMailbox`, and adds zero closure. Raw `requests`+`msal.ConfidentialClientApplication.acquire_token_for_client` is a fine fallback if `Message.send()` error detail proves too thin; both msal 1.37.0 and requests are already in the closure.

Integration points:
- New module `vicmap_acquire/notify.py` plus a small CLI (e.g. `notify_failure.py`). Keep `GraphMailbox` read-only; do not add a send method to it (its docstring and tests assert read-only behaviour).
- `tests/` includes policy tests about who may import external SDKs and about redaction vocabulary (24 stages / 93 reasons pinned). A new importer of `O365` and any new event/reason strings must be added to those closed lists deliberately.
- Config: a `[notify]` TOML table (`to`, `sender_mailbox`) in `settings`; no secrets there.

### Trigger: systemd `OnFailure=`, not an in-script `|| notify`
`systemd.services.vicmap-database.unitConfig.OnFailure = [ "vicmap-database-notify.service" ];`. It also fires for SIGKILL, OOM and `TimeoutStartSec`, which a shell trap cannot report. The notify unit is `Type=oneshot`, gets `$MONITOR_UNIT`, `$MONITOR_SERVICE_RESULT`, `$MONITOR_EXIT_STATUS`, `$MONITOR_INVOCATION_ID` (set by systemd for `OnFailure=` units; systemd is 261.1 here, feature since 249), and uses the same hardened block and credentials. Build the body from: unit, result, exit status, invocation id, timestamp, and the latest run report's operator-action summary (already redacted). Do not tail the raw journal into email by default (it would also need `SupplementaryGroups=systemd-journal`, and subprocess stderr is not guaranteed redacted). Failure of the notifier itself is visible only in the journal; accept and document it (also: a timer that never runs sends no mail; `Persistent=true` covers missed runs, a dead-man's switch is out of scope).

### `Mail.Send` scoping decision (needs operator sign-off)
Today the app has tenant-wide read-only application permission. A plain Entra `Mail.Send` consent would let the credential send as ANY mailbox in the tenant. Do not do that.

Recommended: **Exchange Online RBAC for Applications**, which Microsoft documents as the replacement for Application Access Policies (docs page updated 2026-10-27; Microsoft Graph is a supported protocol; role `Application Mail.Send` maps to Graph `Mail.Send`). The documented model explicitly expects "organization-wide Mail.Read [in Entra] and scoped Mail.Send [in RBAC]" on one app, so the existing app registration and credentials can be reused with no new secret:

```powershell
# One-time, by an Exchange admin (Organization Management role)
New-ServicePrincipal -AppId <client-id> -ObjectId <enterprise-app-object-id> -DisplayName "vicmap-database"
New-ManagementScope -Name "vicmap-automations-mailbox" `
  -RecipientRestrictionFilter "PrimarySmtpAddress -eq 'automations@vegetationlink.com.au'"
New-ManagementRoleAssignment -App <enterprise-app-object-id> -Role "Application Mail.Send" `
  -CustomResourceScope "vicmap-automations-mailbox"
Test-ServicePrincipalAuthorization -Identity <enterprise-app-object-id> -Resource automations@vegetationlink.com.au
```
Rules that matter:
- Use the ObjectId from *Enterprise applications*, not *App registrations*.
- Do NOT add `Mail.Send` as an Entra application permission. Entra grants are unscoped and unioned with RBAC grants; an Entra `Mail.Send` would nullify the scope.
- Exchange caches role changes 30 minutes to 2 hours; the `Test-` cmdlet bypasses the cache, the real API does not. Allow for the delay when doing the live check.
- Scoping limits *which mailbox the app sends as*, not *who it sends to*. Recipients stay fixed in operator-set config, and the notify recipient should not be `automations@` itself (the pipeline reads that inbox).
- Mandatory live acceptance test for the phase: send as `automations@` returns 202; an attempt to send as another mailbox returns 403. One Microsoft Q&A answer (Sept 2025) claims Exchange scopes do not constrain Graph app-only calls and that only Application Access Policies do; this conflicts with the current official docs, which list Graph as supported. The negative test settles it empirically. Fallback if it fails: an Application Access Policy (which constrains Entra-consented `Mail.Send` to a mail-enabled security group containing only `automations@`), accepting that it is the older, being-replaced mechanism.
- A second app registration with its own credentials (send-only) is the stricter alternative if the operator does not want read and send on one secret. It costs one more opnix item (`O365_NOTIFY_AUTH_ID`/`SECRET`) and no extra code beyond a second credential pair.

## 5. PostgreSQL

### 5a. Database-server free disk (backlog 999.5)

Findings (PostgreSQL docs for the current release, 19, verified):
- There is **no built-in function that reports free filesystem space**. `pg_database_size`, `pg_tablespace_size` and friends report space *used*. A `pg_tablespace_avail()` patch exists on the mailing list/commitfest but is not in the documented function set.
- `pg_ls_dir(text,...)` and `pg_stat_file(text,...)` are superuser-only by default, grantable per signature via `GRANT EXECUTE`. They list and stat files (size, mtime). They cannot yield free space; the helper idea in the backlog note does not work. `pg_ls_waldir`/`pg_ls_tmpdir`/`pg_ls_logdir` etc. are executable by `pg_monitor`, and also only list files.
- `pg_database_size(name)` needs only `CONNECT` (default) or `pg_read_all_stats`, so the loader can call it. It is a *used* measure.

Recommended ladder (implement in the order the deployment needs):

| Deployment | Mechanism | Privilege | Notes |
|------------|-----------|-----------|-------|
| DB on the same host as the scheduler (the NixOS server default) | Existing `[batch] free_space_check_paths` + `min_free_bytes` (already implemented, `os.statvfs`-style, D-165/D-166) pointed at the DB's filesystem. The module sets it from `config.services.postgresql.dataDir`'s mount. | None | NixOS makes `/var/lib/postgresql` and `/var/lib/postgresql/<major>` mode `0750 postgres:postgres`. `statvfs` on `/var/lib/postgresql/18` therefore fails with EACCES for our user, but `statvfs("/var/lib/postgresql")` works (resolving the final component needs only search on `/var/lib`). That measures the right filesystem unless `dataDir` is its own mount. Then use the mount point (parent searchable) or document it. Do NOT add the service user to group `postgres` just to stat a path (it would expose the data directory). Still change the report's `database_free_space` from `not_checked` to the measured outcome and keep it a closed-vocabulary value. |
| DB remote or on a different volume | `system_stats` extension: `SELECT mount_point, total_space, used_space, free_space FROM pg_sys_disk_info();` Superuser runs `CREATE EXTENSION system_stats;` once and `GRANT monitor_system_stats TO vicmap_loader;`. | Grant to the loader (not superuser) | Real free bytes. In nixpkgs as `postgresqlPackages.system_stats` (4.1); on NixOS: `services.postgresql.extensions = ps: [ ps.postgis ps.system_stats ];` (`extensions` replaces the older `extraPlugins`; both exist in the pinned module). Match the mount by the configured data-directory mount point (reading `data_directory` itself needs `pg_read_all_settings`/superuser, so configure the mount, do not discover it). Treat as MEDIUM until a live run on the real server confirms the permission model. |
| Neither possible | Configured budget: new key `database_max_bytes`; gate on `database_max_bytes - pg_database_size(current_database()) >= needed`. | None beyond `CONNECT` | Not true free space; label it in the report as `budget`, never as `free`. |

Never use `COPY ... FROM PROGRAM 'df'` (needs `pg_execute_server_program`, effectively superuser-grade) or an untrusted-language (plpython3u/plperlu) SECURITY DEFINER function unless the operator explicitly accepts that trust expansion. Both are rejected for the least-privilege model (D-58/D-59). nixpkgs would also need a Python-enabled Postgres build for plpython3u, which is a bigger change than `system_stats`.

### 5b. Create/check the `vicmap` database (backlog 999.2)

Local NixOS-managed Postgres:
- `services.postgresql.ensureDatabases = [ "vicmap" ];` creates it idempotently in the unit's post-start (verified in the pinned module: `SELECT 1 FROM pg_database ... || CREATE DATABASE`).
- `services.postgresql.extensions = ps: [ ps.postgis ];` supplies PostGIS.
- `ensureUsers` can create the two login roles but **cannot set passwords** (`ensureClauses` writes its string into the Nix store; do not put `PASSWORD '...'` there).
- So add a root-free oneshot `vicmap-database-provision.service` (`User = "postgres"`, peer auth over the local socket, `after`/`requires` `postgresql.service`) that reads the two passwords from credentials and runs the repo's provisioning SQL with psql variables. Use `psql -v loader_pw=... -f provision.sql` and `ALTER ROLE vicmap_loader PASSWORD :'loader_pw'`: psql's `:'var'` literal quoting is safe, but psql does **not** interpolate variables inside dollar-quoted `DO $$ ... $$` blocks or `-c` strings, so the script must use plain statements or `\gexec`. Keep `db/provision_vicmap_loader.sql` as the single SQL source (it is idempotent only in part today: `CREATE ROLE` is not guarded, which is a SQL change for the phase, not a stack change).
- For servers the module does not manage (remote PG), add a separate `db/bootstrap_vicmap_database.sql`, run against the `postgres` maintenance database first: `SELECT 'CREATE DATABASE vicmap' WHERE NOT EXISTS (SELECT 1 FROM pg_database WHERE datname = 'vicmap') \gexec` then `\connect vicmap` and the rest. `CREATE DATABASE` cannot run in a transaction block or against the target itself, which is exactly why it must be a separate step.
- The provisioning unit needs a `psql`; take it from `config.services.postgresql.finalPackage` when local, `pkgs.postgresql` otherwise. Do not add it to `packages.default`.

## Supporting Libraries / Nix Functions

| Item | Version | Purpose | When |
|------|---------|---------|------|
| `lib.fileset` | in nixpkgs | Source filter | Always, packaging |
| `pkgs.makeWrapper` | in nixpkgs | CLI wrappers | Always, packaging |
| `pkgs.formats.toml` | in nixpkgs | Render `vicmap.toml` | Module |
| `pkgs.writeShellApplication` | in nixpkgs | Scheduled-run + provision scripts | Module |
| `pkgs.testers.runNixOSTest` | in nixpkgs | VM smoke test | `checks` |
| `systemd-analyze calendar` | systemd 261.1 | Validate `onCalendar` at build time | Module option check |
| `LoadCredential=` | systemd | Deliver opnix/other secret files | Secrets |
| `OnFailure=` + `$MONITOR_*` | systemd >= 249 | Failure-only email trigger | Notify |
| `python-o365` `Message.send()` | 2.1 (vendored, unchanged) | `sendMail` | Notify |
| `system_stats` | 4.1 | `pg_sys_disk_info()` for remote DB free space | Only if DB is not local |

## What NOT to Add

| Avoid | Why |
|-------|-----|
| `buildPythonApplication` / new `pyproject.toml` / console_scripts | Restructures a working flat layout for no v0.3 benefit; collides generic module names into site-packages. |
| `DynamicUser=true` | Operator-writable drop dir, long-lived state, uid churn. |
| Passing a Nix-store TOML to `--config` | Relative dirs resolve into `/nix/store` (see headline 2). |
| `msgraph-sdk` / `azure-identity` / any second Graph client | python-o365 2.1 already does `sendMail`; adds closure and a second auth surface. |
| Entra `Mail.Send` consent | Tenant-wide send-as-anyone. Use RBAC for Applications scope. |
| opnix `services = [ "vicmap-database" ]` | Change-detect restart would launch a batch. |
| Importing `opnix.nixosModules.default` from our module | Duplicate-declaration risk with the host's import. |
| `ensureClauses`/`initialScript` with a literal password | Secret lands in the Nix store. |
| `pg_ls_dir`/`pg_stat_file` grants for disk space | They cannot report free space. |
| `COPY FROM PROGRAM`, `pg_execute_server_program`, plpython3u helper | Privilege escalation for a trivial number. |
| `MemoryDenyWriteExecute=true` by default | Unproven for GDAL/PROJ/pyogrio/psycopg; enable only after the VM test passes. |
| `python -I` in wrappers | Drops script dir from `sys.path`; breaks cross-script imports. |
| `unittest discover` as a bare Nix check | Needs `.git` and a database; fails or skips unpredictably in the sandbox. |
| sops-nix / agenix | opnix is already the validated secrets path. |
| Success emails, journald forwarding stacks, Prometheus exporters | Out of scope per PROJECT.md; the journal is the success record. |
| `nix develop path:.` | Copies 11+ GB and has crashed WSL twice. |

## Installation / Integration Summary

Operator side (consumer flake on the server):
```nix
inputs.vicmap-database.url = "github:<owner>/vicmap-database";   # or a path/ssh URL
inputs.opnix.url = "github:brizzbuzz/opnix";                      # only if using opnix

# nixosSystem modules
modules = [
  inputs.vicmap-database.nixosModules.default
  inputs.opnix.nixosModules.default          # only if using opnix
  {
    services.vicmap-database = {
      enable = true;
      scheduler.onCalendar = "*-*-* 03:30:00";   # raw OnCalendar, Persistent=true
      environmentFile = "/run/keys/vicmap.env";   # or: opnix.enable = true;
      settings.mailbox.allowed_senders = [ "noreply@datashare.maps.vic.gov.au" ];
    };
  }
];
```
Repo side: `flake.nix` gains `packages.default`, `flake.nixosModules.default`, and `checks`; new Nix files under `nix/` (`module.nix`, optionally `package.nix`); new `vicmap_acquire/notify.py` and a notify CLI; SQL bootstrap/provision updates under `db/`. No new Python dependencies. No new flake inputs (opnix is already an input; `nix flake update opnix` is optional).

## Open Items for Phase-Level Research
- Live verification of RBAC-scoped `Mail.Send` (202 for `automations@`, 403 for another mailbox) and the propagation delay: needs the operator and an Exchange admin. Blocking for OPS-05; sign-off required.
- `statvfs` path behaviour on the real server's Postgres layout (single filesystem vs separate dataDir mount) and whether the DB is local at all.
- VM test run to settle `MemoryDenyWriteExecute`, `SystemCallFilter` and `ProtectSystem=strict` against GDAL/PROJ/pyogrio/psycopg under a real batch.
- Exact CLI flags and exit-code semantics for the orchestrator (`run_baseline.py`, `check_baseline.py`, `prune_staging.py`) to be confirmed at planning; they currently use `--config` and return 0/1.
- `systemd-analyze calendar` inside the Nix build sandbox: expected to work (no filesystem or network access needed), but confirm.

## Confidence

| Claim | Level | Basis |
|-------|-------|-------|
| Pinned versions table | HIGH | Offline `nix eval` against the locked nixpkgs |
| Flat install + makeWrapper beats buildPythonApplication here | HIGH | Read the repo's import structure and config path rules |
| TOML must be a real file under the state dir | HIGH | `config.py` resolves relative dirs against `path.parent.resolve()` |
| NixOS module idioms (formats.toml, mkDefault leaf merge, timers, hardening, ensureDatabases limits) | HIGH | Pinned nixpkgs module source read directly |
| opnix behaviour (per-secret files, camelCase names, restart-on-change, ordering) | HIGH | Module source read at locked rev and `main`; v0.12.0 templates from its CHANGELOG and docs |
| python-o365 2.1 `send()` path and 2.1 is latest | HIGH | v2.1 source and releases API |
| RBAC for Applications can scope `Mail.Send` for Graph | MEDIUM-HIGH | Official Learn page (Graph supported, role listed, same-app Entra Read + scoped Send is the documented case); one contradicting community answer; live negative test required |
| No SQL-level free-disk function; `pg_ls_dir`/`pg_stat_file` insufficient | HIGH | PostgreSQL 19 docs |
| `system_stats` `pg_sys_disk_info` + `monitor_system_stats` grant model | MEDIUM-HIGH | Upstream README and nixpkgs package; not yet run against this server |
| `MONITOR_*` variables for `OnFailure=` units | MEDIUM-HIGH | Known systemd >= 249 behaviour; not re-fetched this session |

## Sources

- Repo: `flake.nix`, `.planning/PROJECT.md`, `.planning/codebase/STACK.md`, `vicmap.toml`, `vicmap_acquire/config.py` (path resolution), `vicmap_acquire/runlock.py`, `vicmap_acquire/graph.py`, `prune_staging.py`, `run_baseline.py`, `check_baseline.py`
- nixpkgs source at the locked rev (`nixos/modules/services/databases/postgresql.nix`, `pkgs/pkgs-lib/formats.nix`, `pkgs/servers/sql/postgresql/ext/system_stats.nix`, `pkgs/build-support/testers`)
- opnix `nix/module.nix` at rev `0ea3a9e` and `main`, `docs/runtime-templates.md`, `CHANGELOG.md`: https://github.com/brizzbuzz/opnix
- python-o365 v2.1 `O365/message.py`, `O365/utils/utils.py`: https://github.com/O365/python-o365
- Microsoft Graph `user: sendMail`: https://learn.microsoft.com/en-us/graph/api/user-sendmail?view=graph-rest-1.0
- RBAC for Applications in Exchange Online: https://learn.microsoft.com/en-us/exchange/permissions-exo/application-rbac
- PostgreSQL admin functions (current/19): https://www.postgresql.org/docs/current/functions-admin.html
- PostgreSQL wiki free disk space: https://wiki.postgresql.org/wiki/Free_disk_space
- EnterpriseDB `system_stats`: https://github.com/EnterpriseDB/system_stats
