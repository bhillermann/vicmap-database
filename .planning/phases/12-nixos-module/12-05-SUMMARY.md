---
phase: 12-nixos-module
plan: 05
subsystem: nixos-module
tags: [nixos, vm-test, hardening, gdal, pyogrio, proj, psycopg, opnix-stub, loadcredential, planted-secret]
status: complete

requires:
  - phase: 12-nixos-module (plan 01)
    provides: .batch.lock stand-down that writes no state file (D-230), report and standing.json modes 0640 (D-232)
  - phase: 12-nixos-module (plan 02)
    provides: the vm check, nixosModules.default, state layout
  - phase: 12-nixos-module (plan 03)
    provides: hardened sandbox attrset, operators, ordering
  - phase: 12-nixos-module (plan 04)
    provides: the vicmap-database wrapper, vicmap-with-secrets, opnix.enable and LoadCredential
provides:
  - "check vm extended: local PostgreSQL, operator alice, three probe units built from the unmodified sandbox, unit and timer property assertions, wrapper parity, refusals, ownership, shared .batch.lock, planted-value scan"
  - "check vm-opnix: the opnix path with an opnix stub, empty and missing credentials, value encoding, planted-value scan"
  - "nix/vm-probe.py: gating and identity probe modes writing JSON"
  - "nix/opnix-stub.nix: minimal services.onepassword-secrets option surface and an opnix-secrets oneshot that always exits 0"
affects: [12-06]

actuals:
  tokens: 8500
  tasks: 3
  commits: 3

plan_head_before: a0226633deb9477d90b7d2edadf5111a35b5ae53
plan_head_after: 8e8b2430bf6bef327ce77a2ee63886506892d8cd
commits: 3

tech-stack:
  added: []
  patterns:
    - "probe units are serviceConfig = sandbox // { Type, ExecStart }, so a probe runs under exactly the unit's hardening"
    - "driver helper block (commonHelpers) interpolated into both VM test scripts: show, run_finished_lines, planted_scan"
    - "value-level secret scan with positive controls: pattern file must match its staged sources and a process carrying a value in argv before the absence assertions mean anything"
    - "planted values generated inside the VM from /dev/urandom and never written in a Nix string"

key-files:
  created:
    - nix/vm-probe.py
    - nix/opnix-stub.nix
  modified:
    - nix/vm-test.nix

key-decisions:
  - "The pyproj probe sets pyproj's data directory from PROJ_DATA explicitly (the 03-06 method) because pyproj reads its own bundled directory ahead of PROJ_DATA; this is a probe fact, not a sandbox defect"
  - "The parity test also asserts the five secret-env hashes are equal between unit and wrapper in the environmentFile node, and absolute values (empty capability sets, Seccomp 2, read-only /etc, unlistable /home)"
  - "The opnix node asserts the stub never wants, requires, binds or stops the unit; the reverse WantedBy and Before edges exist by construction and are not asserted against"

requirements-completed: [MOD-07, MOD-02, MOD-05, RUN-05, CRED-01]

coverage:
  - id: D1
    description: "A probe built from the unmodified shared sandbox, run as vicmap-database, passes ogrinfo --version, pyogrio list_layers of VMADD.gdb through /vsizip/, a pyproj hgridshift on the vendored ICSM grid with a shift between 0 and 0.001 degrees, and psycopg SELECT 1 against the VM's PostgreSQL on 127.0.0.1"
    requirement: MOD-07
    verification:
      - kind: integration
        ref: "nix build .#checks.x86_64-linux.vm --no-link -L (gating probe: {'ogrinfo': 'ok', 'psycopg': 'ok', 'pyogrio': 'ok', 'pyproj': 'ok'})"
        status: pass
    human_judgment: false
  - id: D2
    description: "systemctl show of the booted unit and timer reports the configured Type, User, Group, UMask, ProtectSystem, NoNewPrivileges, RestrictAddressFamilies, TimeoutStartUSec 4h, LogRateLimitIntervalUSec 0, StateDirectory, WorkingDirectory, After and Wants with network-online.target and postgresql.target, and Persistent=yes with OnCalendar *-*-* 02:00:00"
    requirement: MOD-05
    verification:
      - kind: integration
        ref: "nix build .#checks.x86_64-linux.vm --no-link -L"
        status: pass
    human_judgment: false
  - id: D3
    description: "standing.json is 0640 and last-run.json 0644; an operator in operators reads both as herself, creates a file in drop/ with group vicmap-database, and cannot create a file in the state root; a second systemd-tmpfiles --create changes nothing"
    requirement: MOD-02
    verification:
      - kind: integration
        ref: "nix build .#checks.x86_64-linux.vm --no-link -L"
        status: pass
    human_judgment: false
  - id: D4
    description: "The same identity probe through the unit and through the vicmap-database wrapper reports identical uid, gid, umask, NoNewPrivs, CapBnd, CapEff, CapPrm, Seccomp, etc and state-dir access, /home listability and cwd, and identical secret-env hashes"
    requirement: RUN-05
    verification:
      - kind: integration
        ref: "nix build .#checks.x86_64-linux.vm --no-link -L (identity (unit) == identity (wrapper))"
        status: pass
    human_judgment: false
  - id: D5
    description: "Wrapper exit status passes through (7), run-scheduled --help and prune-artifacts (list mode) exit 0, a --conf refusal and a non-root caller exit 2 and start no transient unit, hand-run files are owned by vicmap-database, an operator's group-readable drop zip is read and unlinked by the service user inside the sandbox, and nothing under the state dir is root-owned"
    requirement: RUN-05
    verification:
      - kind: integration
        ref: "nix build .#checks.x86_64-linux.vm --no-link -L"
        status: pass
    human_judgment: false
  - id: D6
    description: "While a wrapper hand run holds runs/.batch.lock, systemctl start vicmap-database.service exits 0, exactly one new run_finished line with outcome skipped_lock_held reaches the journal, and the sha256 of last-run.json and standing.json is unchanged"
    requirement: RUN-05
    verification:
      - kind: integration
        ref: "nix build .#checks.x86_64-linux.vm --no-link -L"
        status: pass
    human_judgment: false
  - id: D7
    description: "With the opnix stub the unit loads the five credentials, orders after and wants opnix-secrets.service, reaches the retention step, and a hand run sees all five env names whose sha256 equals the stripped file content, including a value with a space, both quotes and a literal $HOME"
    requirement: CRED-01
    verification:
      - kind: integration
        ref: "nix build .#checks.x86_64-linux.vm-opnix --no-link -L"
        status: pass
    human_judgment: false
  - id: D8
    description: "An empty opnix credential records preflight_failed with failure_codes [secrets_missing]; a missing credential file fails the unit at credential setup with ExecMainStatus 243 and writes no run_finished line"
    requirement: CRED-01
    verification:
      - kind: integration
        ref: "nix build .#checks.x86_64-linux.vm-opnix --no-link -L"
        status: pass
    human_judgment: false
  - id: D9
    description: "No runtime-generated planted value appears under /etc/systemd/system, /etc/tmpfiles.d or the state dir, in systemctl show of the unit, the boot journal or any /proc/*/cmdline sampled during a hand run, for both the environmentFile node and the opnix node, with positive controls that the scan matches"
    requirement: CRED-01
    verification:
      - kind: integration
        ref: "nix build .#checks.x86_64-linux.vm .#checks.x86_64-linux.vm-opnix --no-link -L"
        status: pass
    human_judgment: false
  - id: D10
    description: "Two runtime semantics of the 12-04 D8 hand-off stay unobserved: repeated -p RestrictAddressFamilies on a transient unit (the identity probe does not exercise address families), and a real opnix rotation never stopping a running cycle (the stub has no restart wiring; only the absence of any unit edge from opnix-secrets to the unit is asserted)"
    requirement: RUN-05
    verification: []
    human_judgment: true
    rationale: "Observed in this plan: -p CapabilityBoundingSet= (empty) drops every capability on the transient unit (CapBnd, CapEff, CapPrm all zero, same as the unit) and repeated -p LoadCredential accumulates (all five names reach the hand run). Address-family restriction and real opnix rotation need the SC5 live run (12-06)"
---

# Phase 12 Plan 05: VM Test - Hardening, Wrapper Parity and Both Secret Sources Summary

**The VM test now proves by observation that the unit's own sandbox lets real GDAL, pyogrio, PROJ (vendored grid) and psycopg run, that `sudo vicmap-database` has the unit's exact security context and shares `.batch.lock`, and that both secret sources deliver the five env names with no planted value found in unit text, state, properties, journal or argv.**

## Performance

- **Duration:** about 16 min (15:03 to 15:19 AEDT; the start time was not captured at spawn, so this is from the first file's creation time)
- **Tasks:** 3
- **Files:** 3 (2 created, 1 modified); no change to `nix/module.nix` was needed

## Accomplishments

- `nix/vm-probe.py`: `--mode gating` (four checks, each `ok` or an error string) and `--mode identity` (uid, gid, umask, NoNewPrivs, CapBnd, CapEff, CapPrm, Seccomp, `/etc` writable and mounted read-only, state dir writable, `/home` listable, cwd, and a sha256 per secret env name, never a value).
- `check vm`: PostgreSQL (`vicmap` database, `vicmap_loader` trust over 127.0.0.1), operator `alice`, probe services `vicmap-hardening-probe` (gating), `vicmap-hardening-probe-mdwe` (non-gating, SCHED-F2) and `vicmap-identity-probe`, all `config.services.vicmap-database.sandbox // { Type = "oneshot"; ExecStart = ...; }`.
- `check vm-opnix` with `nix/opnix-stub.nix`: the unit with `opnix.enable`, five staged credentials, empty and missing credential cases, encoding and the value-level scan.
- A shared driver helper block (`commonHelpers`) so both checks use the same `show`, `run_finished_lines` and `planted_scan`.

## Measured Results

All three checks were built with `nix build ... --no-link -L` (exit 0 each, in a KVM VM), then `nix flake check -L` exited 0 with these derivations checked: `vm, settings-merge, toml-loaders, operator-wrapper, planted-secret, smoke-env-i, opnix-contract, unit-verify, module-eval, module-assertions, calendar, vm-opnix` (12 checks plus the package and dev shell). `python -m unittest discover -s tests -t .` printed `OK`.

Unit and timer properties (from the booted manager):

```
unit properties: {'Type': 'oneshot', 'TimeoutStartUSec': '4h', 'UMask': '0027', 'WorkingDirectory': '/var/lib/vicmap-database', 'LogRateLimitIntervalUSec': '0', 'User': 'vicmap-database', 'Group': 'vicmap-database', 'ProtectSystem': 'strict', 'NoNewPrivileges': 'yes', 'RestrictAddressFamilies': 'AF_INET AF_INET6 AF_UNIX', 'StateDirectory': 'vicmap-database'}
timer properties: {'TimersCalendar': '{ OnCalendar=*-*-* 02:00:00 ; next_elapse=Fri 2026-12-11 02:00:00 UTC }', 'Persistent': 'yes'}
```

Gating probe, as the service user in the unmodified sandbox (research A5: `ProcSubset=pid` does not break GDAL, pyogrio or psycopg):

```
gating probe: {'ogrinfo': 'ok', 'psycopg': 'ok', 'pyogrio': 'ok', 'pyproj': 'ok'}
```

SCHED-F2 probe lines from the build log (evidence only; the module still sets neither directive). MemoryDenyWriteExecute and the `@system-service ~@privileged` filter were confirmed applied (`MemoryDenyWriteExecute=yes`, a `SystemCallFilter=` list), and all four items passed under them:

```
SCHED-F2 probe: start status 0, result {"ogrinfo": "ok", "psycopg": "ok", "pyogrio": "ok", "pyproj": "ok"}
SCHED-F2 probe: applied yes _llseek _newselect accept accept4 access add_key alarm arch_
```

This is not authorisation: the fixture is tiny and the real load runs `ogr2ogr` over multi-GB data (12-RESEARCH Pattern 7). It is a reason to propose enabling both at the SC5 live run.

Identity parity (D-217; settles research A2 for a system-level manager). Unit and wrapper reported identical values for every field:

```
identity (unit):    CapBnd/CapEff/CapPrm 0000000000000000, NoNewPrivs 1, Seccomp 2, cwd /var/lib/vicmap-database,
                    etc_mounted_read_only true, etc_writable false, state_dir_writable true, home_listable false,
                    uid 996, gid 994, umask 0027
identity (wrapper): the same, field for field
```

No module change was needed for parity. The fields compared: `uid`, `gid`, `umask`, `NoNewPrivs`, `CapBnd`, `CapEff`, `CapPrm`, `Seccomp`, `etc_writable`, `etc_mounted_read_only`, `state_dir_writable`, `home_listable`, `cwd`; the secret-env hashes were compared separately and were equal too.

opnix stub node:

```
opnix last-run steps: {'retention': 'ok', 'batch': 'failed', 'completion': 'failed', 'staging_prune': 'failed'}
opnix encoding: five env names equal the stripped file content
opnix empty credential: preflight_failed with ['secrets_missing']
opnix missing credential: observed failure path: credential setup failed before ExecStart (ExecMainStatus 243) {'Result': 'exit-code', 'ExecMainStatus': '243'}
```

Research A3 is therefore settled: with `LoadCredential=` of a missing opnix file the unit fails at credential setup (ExecMainStatus 243) and no cycle starts. The `secrets_missing` preflight remains the backstop for an empty file, which the unit does start with.

Acceptance criteria as measured:

| Criterion | Result |
|-----------|--------|
| `nix build .#checks.x86_64-linux.vm --no-link` | exit 0 |
| `nix build .#checks.x86_64-linux.vm-opnix .#checks.x86_64-linux.vm --no-link` | exit 0 |
| `grep -c "vicmap-hardening-probe" nix/vm-test.nix` | 6 (baseline 0) |
| `grep -c "skipped_lock_held" nix/vm-test.nix` | 1 |
| `grep -c "probe-identity-wrapper.json" nix/vm-test.nix` | 2 |
| `grep -c "planted-values" nix/vm-test.nix` | 5 |
| `grep -c "onepassword-secrets" nix/opnix-stub.nix` | 3 |
| `nix flake check -L` | exit 0 |
| `python -m unittest discover -s tests -t .` | OK |

## Task Commits

1. **Task 1 (tracer): real GDAL, PROJ and psycopg under the unit sandbox** - `e3f671e` (feat)
2. **Task 2: the wrapper shares the unit's context and locks** - `f4c0e18` (feat)
3. **Task 3: both secret sources at runtime** - `8e8b243` (feat)

**Plan metadata:** committed separately after this summary (docs: complete plan).

Tracer gate: `type="tracer"`, `human_verify_mode` end-of-phase and an automated-only verify, so the verify was re-run end to end (the extended `vm` check, exit 0) before expanding.

## Decisions Made

- The pyproj probe sets `pyproj.datadir.set_data_dir(PROJ_DATA)` first. See Deviations.
- Parity is asserted on every identity field except the secret hashes, and then the hashes are asserted equal as well (same source in the environmentFile node), plus absolute expectations so a drift that moves both sides the same way still fails.
- The opnix node asserts the absence of any edge from `opnix-secrets.service` that wants, requires, binds, parts or upholds the unit. `WantedBy` and `Before` on `opnix-secrets.service` are not asserted against because the unit's own `After`/`Wants` creates those reverse edges.

## Deviations from Plan

### Auto-fixed Issues

**1. [Rule 1 - Bug] The plan's pyproj pipeline cannot find the vendored grid without an explicit data directory**
- **Found during:** Task 1 (first VM run: `'pyproj': 'ProjError: ... proj=hgridshift (File not found or invalid)'`)
- **Issue:** The failure was not the sandbox. Run outside any sandbox with the same packaged interpreter, the same pipeline failed the same way. pyproj reads its own data directory (`/nix/store/...-proj-9.8.1/share/proj`) ahead of `PROJ_DATA`, so the vendored `au_icsm_...tif` is invisible to it (the 03-06 finding recorded as WINDOWS.md #3).
- **Fix:** the probe calls `pyproj.datadir.set_data_dir(os.environ["PROJ_DATA"])` before building the pipeline, the method 03-06 settled on. The probe is not weakened: the same pipeline now returns a finite shift of about 6e-6 degrees, between 0 and 0.001, which only the vendored grid can produce here.
- **Files modified:** `nix/vm-probe.py`
- **Verification:** local run of the probe through the packaged `vicmap-python` printed `"pyproj": "ok"`; the VM gating probe printed all four `ok`.
- **Committed in:** `e3f671e`
- **Scope note:** production code never builds a pyproj transform (only `vicmap_acquire/discovery.py` imports pyproj); the real transforms run in `ogr2ogr`, which honours `PROJ_DATA`. Nothing in `nix/module.nix` needed to change.

**2. [Rule 3 - Blocking] The nixos test driver lints the test script**
- **Found during:** Task 3 (`vm-opnix` driver build failed on `F401` unused import `shlex` and `F541` f-string without placeholders)
- **Fix:** removed the import and the stray `f` prefix.
- **Files modified:** `nix/vm-test.nix`
- **Committed in:** `8e8b243`

---

**Total deviations:** 2 auto-fixed (1 bug in the probe's own assumption, 1 blocking lint). **Impact:** none on scope or on the module; no weakening of any gate.

## Issues Encountered

- A first draft of the opnix-node assertion expected `opnix-secrets.service` to have no `WantedBy` or `Before` involving our unit; those reverse edges are created by the unit's own ordering, so the assertion was replaced before the first build with the forward edges that matter.
- Build wall times: the extended `vm` check about 50 to 100 s of test time, `vm-opnix` 97 s.
- `nix flake check` and the builds printed "Git tree is dirty" warnings during development; no effect.

## Authentication Gates

None.

## Known Stubs

None. `nix/opnix-stub.nix` is a deliberate test double (declared by the plan); it is imported only by the `vm-opnix` check, never by the module or `nixosModules.default`.

## Threat Flags

None beyond the plan's threat model. T-12-20 (sandbox drift) is checked field by field with no difference found; T-12-21 (runtime secret leak) found nothing across all six scanned surfaces for both sources, with positive controls; T-12-22 holds (the MDWE probe is non-gating and the module sets neither directive); T-12-23 holds (an empty credential fails closed with `secrets_missing`, a missing one with ExecMainStatus 243).

## User Setup Required

None.

## Next Phase Readiness

- 12-06 (live verification) inherits two open runtime questions from this plan's D10: repeated `-p RestrictAddressFamilies` on a transient unit and a real opnix rotation during a running cycle, plus the SC5 items the VM cannot prove (Graph and S3 egress and DNS under `RestrictAddressFamilies` without `AF_NETLINK`, `IOSchedulingClass=idle` wall time against 55m41s, the real inbox and the real PostgreSQL).
- SCHED-F2: the VM shows GDAL, pyogrio, PROJ and psycopg all pass with `MemoryDenyWriteExecute=true` and `SystemCallFilter=@system-service ~@privileged`. Enabling either is a decision for after the live `ogr2ogr` run, not before.

## Self-Check: PASSED

- Files found: `nix/vm-probe.py`, `nix/opnix-stub.nix`, `nix/vm-test.nix`
- Commits found on HEAD: `e3f671e`, `f4c0e18`, `8e8b243`; `git rev-list --count a022663..HEAD` = 3
- Acceptance criteria re-run after the last commit: `nix build` of `vm` and `vm-opnix` exit 0, `nix flake check -L` exit 0, `python -m unittest discover -s tests -t .` OK

---
*Phase: 12-nixos-module*
*Completed: 2026-12-10*
