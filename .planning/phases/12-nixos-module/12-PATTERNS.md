# Phase 12: NixOS Module - Pattern Map

**Mapped:** 2026-12-08
**Files analyzed:** 13 (4 new Nix files, 1 modified flake, 3 modified Python sources, 4 modified/new tests, 1 todo doc)
**Analogs found:** 8 / 13 (the repo has NO existing NixOS module, check or VM test; Nix files take their patterns from `flake.nix` conventions plus 12-RESEARCH.md)

All analog paths below are git-tracked (`git ls-files` confirmed for `flake.nix`, `tests/*`; `nix/` does not exist yet). No `.gsd/capabilities` mirror paths are used.

## File Classification

| New/Modified File | Role | Data Flow | Closest Analog | Match Quality |
|-------------------|------|-----------|----------------|---------------|
| `nix/module.nix` (new) | config / module | event-driven (timer -> oneshot) + request-response (wrapper) | `flake.nix` (`opnixEnvConfig`, `clis`, `wrapperFlags`, `packages.default`) for conventions only | partial (no module analog) |
| `nix/operator-wrapper.nix` (new) | utility (shell wrapper) | request-response | `flake.nix:149-191` (`wrapperFlags`, per-CLI `makeWrapper` loop over `clis`) | partial |
| `nix/checks.nix` (new) | test (offline checks) | batch / transform | `tests/test_packaged_smoke.py` (env -i, pin set) as the behavioural spec | partial |
| `nix/vm-test.nix` (new) | test (VM) | event-driven | none in repo; `tests/test_packaged_smoke.py` `_PROBE` (line ~196) for the probe content | none |
| `flake.nix` (modify) | config | n/a | itself (`flake-parts` `mkFlake`, `perSystem`, `passthru`) | exact |
| `vicmap_acquire/scheduled.py` (modify, D-230) | service | request-response | itself: `.scheduled.lock` stand-down at 1446-1450 | exact |
| `vicmap_acquire/report.py` (modify, D-232) | service | file-I/O | `vicmap_acquire/scheduled_state.py:133-145` (`os.fchmod`) | exact |
| `vicmap_acquire/scheduled_state.py` (modify, D-232) | service | file-I/O | itself (`LAST_RUN_MODE = 0o644`, line 56) | exact |
| `tests/test_scheduled_state.py` (modify, D-232) | test | file-I/O | itself, lines 424 and 459-473 | exact |
| `tests/test_scheduled.py` / `tests/test_run_scheduled.py` (extend, D-230) | test | request-response | `test_a_batch_lock_stand_down_leaves_the_file_alone` (1842), `test_a_held_scheduled_lock_stands_the_cycle_down` | exact |
| `tests/test_batch_report.py` (modify, D-232 mode pins) | test | file-I/O | `tests/test_scheduled_state.py:459-473` | role-match |
| `.planning/todos/pending/2026-12-07-investigate-nightly-batch-re-publishing-unchanged-orders.md` (modify, D-231) | doc | n/a | sibling todo format | role-match |
| `README`/runbook step for D-233 seeding (planner's choice) | doc | n/a | none | none |

## Pattern Assignments

### `flake.nix` (modify)

**Analog:** itself.

Changes: (1) `outputs = inputs@{ self, flake-parts, opnix, ... }` (currently line 10: `inputs@{ flake-parts, opnix, ... }`); (2) add a top-level `flake = { nixosModules.default = ...; }` sibling of `perSystem` (line 14); (3) add `passthru.clis = clis` beside the existing passthru; (4) add linux-guarded `checks`; (5) hoist the op:// references so dev shell and module share one attrset.

**Existing passthru to extend** (line 189):
```nix
passthru = { inherit pythonEnv projDataDir; };
meta.mainProgram = "vicmap-run-scheduled";
```
Becomes `passthru = { inherit pythonEnv projDataDir clis; };`.

**Shared opnix references source** (lines 20-39). Keep the five env names verbatim; move `reference` strings into one attrset used by both `opnixEnvConfig` (dev shell, line 211-213 `opnix env -config-json`) and `opnix.references` defaults in the module:
```nix
opnixEnvConfig = {
  format = "shell";
  vars = [
    { name = "O365_AUTH_ID";     reference = "op://nixos-services/vicmap_database_365_credentials/username"; }
    { name = "O365_AUTH_SECRET"; reference = "op://nixos-services/vicmap_database_365_credentials/password"; }
    { name = "TENANT_ID";        reference = "op://nixos-services/vicmap_database_365_credentials/tenant_id"; }
    { name = "VICMAP_DB_PASSWORD"; reference = "op://nixos-services/vicmap_loader_credentials/password"; }
    { name = "VICMAP_READER_PASSWORD"; reference = "op://nixos-services/vicmap_reader_credentials/password"; }
  ];
};
```

**CLI list the wrapper dispatches over** (lines 131-144): the 12-name `clis` list. Binary naming is `vicmap-${lib.replaceStrings [ "_" ] [ "-" ] name}` (line 181).

**Packaging pins that MUST NOT break** (`tests/test_packaged_smoke.py`):
- exactly 13 `bin/` names (`EXPECTED_BINARIES`, `test_bin_holds_exactly_the_thirteen_expected_names`);
- no wrapper text contains any of the 5 secret env names (`FORBIDDEN_IN_WRAPPERS`);
- exactly one `withPackages`/`pythonEnv =` in flake.nix text (do not write `withPackages` in new flake.nix comments);
- `packages.default` fileset (lines 165-171) unions only `*.py`, so new `nix/*.nix` files cannot change the package hash.

**Guard for darwin systems** (line 12 lists two darwin systems): wrap checks with `lib.optionalAttrs pkgs.stdenv.hostPlatform.isLinux`.

---

### `nix/module.nix` (config/module, event-driven)

**Analog:** no in-repo NixOS module. Use 12-RESEARCH.md Patterns 1-6 verbatim; borrow only conventions from `flake.nix` (heavy rationale comments citing decision IDs D-xxx / T-xx-xx, two-space indent, `lib.concatMapStringsSep`, `lib.replaceStrings`).

**Convention to copy** (flake.nix:146-155): decision-ID comments plus explicit safety rationale on each flag:
```nix
# T-11-23: GDAL is prefixed so a planted ogrinfo cannot shadow it; ...
wrapperFlags = lib.concatStringsSep " " [
  "--prefix PATH : ${lib.makeBinPath [ pkgs.gdal ]}"
  "--set PROJ_DATA ${projDataDir}"
  ...
];
```

**Core structure to build** (all from 12-RESEARCH.md; decisions override where noted):
- Options: `enable`, `package` (default `self.packages.${system}.default`), `settings` (`(pkgs.formats.toml {}).type`), `scheduler.{user,group,onCalendar,persistent,timeout,randomizedDelaySec}`, `operators` (list of str), `dropDir`, `environmentFile` (`types.nullOr types.str`), `opnix.{enable,references}`, `tailscale.enable`.
- `settings` defaults: `lib.mapAttrsRecursive (_: lib.mkDefault) (builtins.fromTOML (builtins.readFile ../vicmap.toml))` plus `operator_zips.drop_dir = mkDefault cfg.dropDir` (D-221). Assert `settings.operator_zips.drop_dir == cfg.dropDir`. Do not default only one of `free_space_check_paths`/`min_free_bytes` (`config.py:63 _BATCH_FREE_SPACE_KEYS`).
- Shared `sandbox` attrset rendered twice (unit `serviceConfig` and `systemd-run -p` args), with `LoadCredential` emitted one `-p` per entry; `WorkingDirectory` absolute `/var/lib/vicmap-database` (`%S` rejected by `-p`). Exclude `Type`, `ExecStart`, `TimeoutStartSec`, `Restart*`, `OnFailure`, ordering from the shared set.
- Hardening block: table in 12-RESEARCH.md Pattern 6 (`UMask=0027`, `StateDirectoryMode=0750`, `ProtectSystem=strict`, `RestrictAddressFamilies = AF_UNIX AF_INET AF_INET6`, `LogRateLimitIntervalSec=0`, NO `MemoryDenyWriteExecute`/`SystemCallFilter`).
- Service: `wantedBy = [ ]`, `restartIfChanged = false`, `stopIfChanged = false`, `Type=oneshot`, explicit `TimeoutStartSec` (default `4h`, D-224), `after`+`wants` `network-online.target`. Per D-234 order after/wants `postgresql.target` when `config.services.postgresql.enable` (NOT `postgresql.service`); `opnix-secrets.service` when `opnix.enable`; `tailscaled.service` when `tailscale.enable`.
- Timer: explicit `systemd.timers.vicmap-database` with `wantedBy = [ "timers.target" ]`, `OnCalendar = "*-*-* 02:00:00"` default, `Persistent = true`. Never `startAt`.
- tmpfiles (explicit parent first so it is not root 0755):
```nix
systemd.tmpfiles.settings."10-vicmap-database" = {
  "/var/lib/vicmap-database".d        = { mode = "0750"; user = cfg.scheduler.user; group = cfg.scheduler.group; };
  "/var/lib/vicmap-database/drop".d   = { mode = "2770"; user = cfg.scheduler.user; group = cfg.scheduler.group; };
  "/var/lib/vicmap-database/vicmap.toml"."L+".argument = "${cfg.configFile}";
};
```
- Users: static `users.users.<user>` (isSystemUser, group) and `users.groups.<group>.members = cfg.operators` (D-222). Do not use `DynamicUser`.
- Assertions (read via `config.assertions` in checks): `environmentFile` absolute, no leading `-`, not a store path; secret-looking settings key denylist; `config.services.onepassword-secrets.enable` when `opnix.enable`; unit absent from opnix `secrets.<n>.services` and `systemdIntegration.services` lists.
- MOD-04 denylist (measured 0 hits on all 54 real keys):
```nix
denyRe = ".*(pass(word|wd)?|secret|token|credential|api[_-]?key|private[_-]?key|auth[_-]?id|client[_-]?id|tenant).*";
isSecretKey = k: builtins.match denyRe (lib.toLower k) != null;
```
- Credential export script (`pkgs.writeShellApplication "vicmap-with-secrets"`): reads `$CREDENTIALS_DIRECTORY/<id>` into the five env names, fails on missing or empty, then `exec "$@"`. Holds names only, never values. Lives in the module, NOT in `packages.default`. Env names verbatim from `vicmap_acquire/scheduled.py:210-216`.
- opnix secret names (must match `^[a-z][a-zA-Z0-9]*$`): `vicmapDatabaseO365AuthId`, `vicmapDatabaseO365AuthSecret`, `vicmapDatabaseTenantId`, `vicmapDatabaseDbPassword`, `vicmapDatabaseReaderPassword`.
- Never import `opnix.nixosModules.default` inside the module.

---

### `nix/operator-wrapper.nix` (utility, request-response)

**Analog:** `flake.nix:176-187` (a generated per-CLI loop over `clis`) for how names map; behaviour rules from 12-RESEARCH.md Pattern 8.

**Name mapping to copy** (flake.nix:180-183):
```nix
${lib.concatMapStringsSep "\n" (name: ''
  makeWrapper ${pythonEnv}/bin/python "$out/bin/vicmap-${lib.replaceStrings [ "_" ] [ "-" ] name}" \
    --add-flags "$out/lib/vicmap-database/${name}.py" ${wrapperFlags}
'') clis}
```
Dispatch table: subcommand = hyphenated `name` (no `vicmap-` prefix); command = `${cfg.package}/bin/vicmap-${hyphenated}`; list from `cfg.package.passthru.clis`.

**Rules** (RESEARCH Pattern 8, D-217..D-220, D-235):
- `pkgs.writeShellApplication` with `runtimeInputs = [ pkgs.systemd pkgs.coreutils ]` (shellcheck runs at build).
- Refuse any argv element matching `^--c(o(n(f(i(g)?)?)?)?)?(=.*)?$` (all argparse prefix abbreviations), scanning every argument including after `--`; refuse unknown subcommand; both before `systemd-run` starts. Non-zero exit with a clear message.
- Inject `--config /var/lib/vicmap-database/vicmap.toml` (symlink path, never store target).
- D-235: extra `python` subcommand runs `${cfg.package}/bin/vicmap-python` in the same sandbox with NO `--config` injection.
- Select `--pty` if `[ -t 0 ] && [ -t 1 ] && [ -t 2 ]` else `--pipe`; always `--wait --collect --quiet`; pass argv straight (no `sh -c`); exit status of the CLI propagates.
- Properties come from the same `toRunArgs (sandbox // secretProps)` as the unit (RESEARCH Pattern 1 snippet); do not include `TimeoutStartSec`.

---

### `nix/checks.nix` (test, batch/transform)

**Analog:** `tests/test_packaged_smoke.py` for what to prove and how (env -i from a non-repo cwd; never `path:` flake refs).

**env -i smoke convention** (test_packaged_smoke.py header docstring and `_packaged` helper): run every packaged command as `env -i <absolute binary>` from a fresh temp dir outside the repo; nothing may silently skip.

**Check set** (names from RESEARCH Validation Architecture): `module-eval`, `module-assertions`, `settings-merge`, `toml-loaders`, `calendar`, `unit-verify`, `operator-wrapper`, `opnix-contract`, `planted-secret`, `smoke-env-i`, `vm`. Key snippets are in 12-RESEARCH.md (lines ~388-428):
- `toml-loaders`: `runCommand` that symlinks the rendered TOML into a temp dir (same shape as tmpfiles `L+`), runs `env -i ${pkg}/bin/vicmap-python -c ...` calling `scheduled.preflight(cfg, env)` and `config.load_config(cfg).output_dir`, with a shell-computed independent oracle for `$state/artifacts` (differential-oracle practice).
- `calendar`: `systemd-analyze calendar ${lib.escapeShellArg cfg.scheduler.onCalendar}`.
- `planted-secret`: structural grep over `closureInfo` plus a negative-control mutant module that must make the grep fail.
- Pitfall 8: read `config.assertions` explicitly (do not build `system.build.toplevel`); `builtins.match` is anchored ERE with no `(?i)`; lowercase first.

---

### `nix/vm-test.nix` (test, event-driven)

**Analog:** none in repo (`pkgs.testers.runNixOSTest`, nixpkgs `pkgs/build-support/testers/default.nix:196`). Take the in-VM probe content from `tests/test_packaged_smoke.py` `_PROBE` (starts ~line 196: `ogrinfo --version`, import checks, `PROJ_DATA` inspection) so the hardening probe exercises the same GDAL/pyogrio/pyproj/psycopg surface.

Use a stub module with the opnix option surface in the VM (real module needs a Go build on a different nixpkgs rev); real module is only evaluated in the offline `opnix-contract` check. Observation list is RESEARCH lines 524 (state dir owner/mode BEFORE first start, `drop` 2770, `readlink` into `/nix/store`, `X-RestartIfChanged=false` in unit file, wrapper drift test comparing `CapBnd`/`NoNewPrivs`/`Seccomp`/umask/uid, exit-status passthrough, file ownership, planted-value grep of closure/`systemctl show`/`/proc/*/cmdline`/journal). Use the D-235 `python` subcommand for probes. Hardening probe service is built from the unmodified shared `sandbox`; a separate non-gating probe adds MDWE + SystemCallFilter (SCHED-F2).

---

### `vicmap_acquire/scheduled.py` (modify, D-230, service, request-response)

**Analog:** itself. The `.scheduled.lock` stand-down already sets `write_state = False`; the `.batch.lock` stand-down in `_execute` returns `_STOOD_DOWN` but `write_state` stays True, so `_conclude` rewrites `last-run.json`.

**Existing gate to mirror** (lines 1432-1450):
```python
write_state = True
try:
    verdict: CycleVerdict | None = None
    ...
        try:
            lock = runlock.acquire_run_lock(
                config_root, lock_file_name=SCHEDULED_LOCK_FILE_NAME
            )
        except runlock.RunLockHeld:
            # The holder owns last-run.json: a loser touches no state file
            # (G-11-2a, review WR-01).
            verdict = _STOOD_DOWN
            write_state = False
```

**Site to change** (`_execute`, lines 1357-1359):
```python
try:
    probe = runlock.acquire_run_lock(checked.run_root)
except runlock.RunLockHeld:
    return _STOOD_DOWN
```
and the `_conclude` call (lines 1472-1481), which passes `write_state=write_state`. Planner choice: after `_execute` returns, set `write_state = False` when `verdict is _STOOD_DOWN` (RESEARCH Wave 0 wording), or return a flag. Also update the `_conclude` docstring (lines ~1515-1518, "with ``write_state`` False (a stand-down on that lock)") and the `_STOOD_DOWN` comment at 1279, the `run_scheduled.py` docstring line, and the D-200/RUN-03 wording.

**Caution for planner:** `tests/test_scheduled.py:1842 test_a_batch_lock_stand_down_leaves_the_file_alone` already exists and asserts `assertUntouched(seed)` for the `.batch.lock` case. Read it and `assertUntouched` (and run it) before planning: it may already be covered, may be asserting weaker conditions, or may fail today. Do not assume a missing test; extend, do not duplicate. The todo (`.planning/todos/pending/2026-12-07-batch-lock-standdown-can-mask-a-prior-failure.md`) says only the `.scheduled.lock` case was fixed in 11-08.

---

### `tests/test_scheduled.py` / `tests/test_run_scheduled.py` (extend, D-230)

**Analog 1** (in-process, `tests/test_scheduled.py:1842-1855`):
```python
def test_a_batch_lock_stand_down_leaves_the_file_alone(self):
    for seed in list(self.seeds()):
        with self.subTest(seed=seed):
            self.prepare(seed)
            held = runlock.acquire_run_lock(self.root / "runs")
            try:
                code, finished, _document, runner = self.cycle_at(self.T0, **sighting())
            finally:
                held.close()

            self.assertEqual(0, code)
            self.assertEqual("skipped_lock_held", finished["outcome"])
            self.assertEqual([], runner.argv)
            self.assertUntouched(seed)
```

**Analog 2** (subprocess/real lock holder, `tests/test_run_scheduled.py:1009-1034`): `_assert_stood_down_output()` (one `run_finished`, `skipped_lock_held`, exit 0, steps all `not_run`, `report_directory == "not_applicable"`) plus byte-identical `last-run.json` and `self._tmp_names() == []` with `_Holder(self.root, ".scheduled.lock")`. Add the `.batch.lock` twin using `_Holder(self.root / "runs", ".batch.lock")` style (check the `_Holder` signature first) and a prior-failed seed so a masked failure would be detected. Also extend the boundary tests from 11-08 (`_assert_nested_stood_down`, lines 1911-1989). Use `unittest`, not pytest (not installed in dev shell).

---

### `vicmap_acquire/report.py` + `scheduled_state.py` (modify, D-232, file-I/O)

**Analog:** `vicmap_acquire/scheduled_state.py:133-145`, which already forces the mode via `fchmod` (immune to the temp file's `0600` and to umask):
```python
with tempfile.NamedTemporaryFile(
    mode="w",
    encoding="utf-8",
    dir=directory,
    prefix="." + stem + ".",
    suffix=".tmp",
    delete=False,
) as handle:
    temp_path = Path(handle.name)
    os.fchmod(handle.fileno(), mode)
    handle.write(canonical + "\n")
    handle.flush()
    os.fsync(handle.fileno())
os.replace(temp_path, directory / name)
```

**Edits:**
- `scheduled_state.py:342`: `STANDING_MODE = 0o600` -> `0o640` (line 56 `LAST_RUN_MODE = 0o644` is the precedent; 0640 per D-232, since secrets never live here).
- `report.py`: three writers each create `tempfile.NamedTemporaryFile(... dir=..., prefix=".inventory."/".batch."/".completion.", suffix=".json.tmp", delete=False)` at lines 350, 887, 1270, with no `fchmod`. Insert `os.fchmod(handle.fileno(), 0o640)` right after `temp_path = Path(handle.name)` in each (copy the scheduled_state placement). Prefer one shared module constant (e.g. `REPORT_FILE_MODE = 0o640`) mirroring `LAST_RUN_MODE`/`STANDING_MODE` naming.
- Directories follow `UMask=0027` from the unit, nothing to change in Python.

**Test pins to update** (`tests/test_scheduled_state.py`):
- line 424: `self.assertEqual(0o600, scheduled_state.STANDING_MODE)` -> `0o640`
- lines 459 and 473: test name `..._mode_0600_whatever_the_umask` and `self.assertEqual(0o600, stat.S_IMODE(...))` -> `0o640`, keep the permissive-umask setup at 460 (`os.umask(0o077 ^ 0o777)`) because it proves the mode is not widened by umask. Rename the test.
- Add report-mode assertions (inventory/batch/completion files `0o640` under a permissive and a strict umask) in `tests/test_batch_report.py` or the inventory/completion test modules; grep first for existing `0o600`/`st_mode` pins in `tests/` beyond those two lines (only `test_scheduled_state.py` hit in my grep of that file and `report.py`; extend the grep across `tests/`).

---

### `.planning/todos/pending/2026-12-07-investigate-nightly-batch-re-publishing-unchanged-orders.md` (modify, D-231)

Record evidence only (no code): 9 `skip_already_published` (expired, local zip), 21 `download`; of 19 with a prior zip all differ in both `message_fingerprint` and `sha256`; FN31CO fingerprints `dd5902565ee0e949` -> `3170051c055b6dda` -> `f748dbd6f1c53702`, 18 of 130 members changed CRC; 74GB9W and K6N7VI were first deliveries. Decision: no second skip path. Existing coverage to cite: `decide_action` (`vicmap_acquire/batch_plan.py:331-345`), `DecisionOracleTest` and `test_d159_a_zip_from_another_delivery_is_not_skipped` in `tests/test_batch_differential.py`. Follow the front-matter shape of the sibling todo (`created/title/area/severity/files` then `## Problem` / `## Solution`).

---

## Shared Patterns

### Closed secret env-name set
**Source:** `vicmap_acquire/scheduled.py:210-216` (`REQUIRED_SECRET_ENV_VARS`) and `flake.nix:20-39`
**Apply to:** `nix/module.nix` export script, `nix/checks.nix` loaders check (`scheduled.preflight(cfg, env)` with all five names), opnix mapping.
Names are `O365_AUTH_ID`, `O365_AUTH_SECRET`, `TENANT_ID`, `VICMAP_DB_PASSWORD`, `VICMAP_READER_PASSWORD`. Only names (never values) may appear in any Nix file or generated script; `tests/test_packaged_smoke.py` forbids them in package wrappers, so they must stay in the module only.

### Config root = symlink directory (D-213)
**Source:** `vicmap_acquire/scheduled.py:1428` `config_root = config_path.parent.resolve()`; regression pin `tests/test_scheduled_config.py:217-240` (`_symlinked`, `test_loaders_resolve_their_roots_beside_the_symlink_not_its_target`)
**Apply to:** module tmpfiles `L+` symlink, wrapper `--config` injection, `toml-loaders` check, VM `readlink` assertion.
```python
def _symlinked(self) -> tuple[Path, Path]:
    real = self.root / "real"
    state = self.root / "state"
    ...
    (state / "vicmap.toml").symlink_to(real / "vicmap.toml")
```
The Nix check should reproduce this shape (symlink dir vs store target) and assert `output_dir == <symlink dir>/artifacts`.

### Never `path:` flake references
**Source:** `tests/test_packaged_smoke.py` docstring ("builds the git flake (`.#default`, never a `path:` reference ...)"); PROJECT.md constraint; user memory
**Apply to:** every command, check script, plan verify step. Use `.#checks.x86_64-linux.<name>` and `nix build ... --no-link`; Python tests via `python -m unittest`.

### Closed-vocabulary evidence pin
**Source:** `tests/test_evidence.py` (three-place pin)
**Apply to:** only if D-230 introduces a new reason/stage code. The recommended change adds none (`skipped_lock_held` already exists, `scheduled.py:1279`).

### Decision-ID commenting convention
**Source:** `flake.nix:26-37`, `146-148`
**Apply to:** all new Nix: cite D-xxx / requirement IDs and threat IDs in comments above each non-obvious setting.

### Independent differential oracle for decision logic
**Source:** `tests/test_batch_differential.py` (`DecisionOracleTest`), `tests/test_scheduled_standing_differential.py`
**Apply to:** D-230 lock stand-down tests and the `toml-loaders` expected-path computation (oracle must not reuse the code under test).

## No Analog Found

| File | Role | Data Flow | Reason |
|------|------|-----------|--------|
| `nix/module.nix` | module | event-driven | No NixOS module in repo; use 12-RESEARCH.md Patterns 1-6 |
| `nix/operator-wrapper.nix` | shell wrapper | request-response | Only `makeWrapper` loop in flake.nix; no `systemd-run`/argument-refusal analog |
| `nix/checks.nix` | checks | batch | No Nix `checks` exist; Python `test_packaged_smoke.py` is the behavioural spec |
| `nix/vm-test.nix` | VM test | event-driven | No `runNixOSTest` in repo |
| Operator runbook (D-233 seeding of `drop/` with the 9 expired zips; SC5 checkpoint) | doc | n/a | No existing runbook; planner places it in the SC5 checkpoint task |

## Open items the planner should resolve from code before writing tasks

1. D-230: verify whether `tests/test_scheduled.py:1842` already fails or passes today (run `python -m unittest tests.test_scheduled -k batch_lock`), then decide whether the task is "make it pass" or "extend".
2. D-232: grep all of `tests/` for `0o600` / `S_IMODE` pins touching `reports/` files before editing, so no pin is missed (research found two in `test_scheduled_state.py`; report-file pins were not enumerated).
3. Wrapper dispatch includes `python` (D-235) but `clis` excludes `vicmap-python`; keep `EXPECTED_BINARIES` (13 names) untouched.
4. `opnix.references` default for the O365 items will change with CRED-02; leave overridable.

## Metadata

**Analog search scope:** `/home/brendon/Development/vicmap-database` (`flake.nix`, `vicmap_acquire/`, `tests/`, `.planning/todos/`); `git ls-files` for `.nix`: only `flake.nix`.
**Files scanned:** ~15 read in part (flake.nix, scheduled.py ranges, scheduled_state.py, report.py writers, 4 test files, 2 planning docs)
**Pattern extraction date:** 2026-12-08
