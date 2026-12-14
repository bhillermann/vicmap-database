---
status: complete
phase: 12-nixos-module
source: [12-01-SUMMARY.md, 12-02-SUMMARY.md, 12-03-SUMMARY.md, 12-04-SUMMARY.md, 12-05-SUMMARY.md, 12-06-SUMMARY.md]
started: 2026-12-14T01:17:46Z
updated: 2026-12-14T03:13:21.789Z
---

## Current Test

[testing complete]

## Tests

### 1. D-200 lock rule and folded todos documented
expected: D-200 amended so both locks follow one rule; both folded todos moved to completed/ with a Resolution; re-publish evidence recorded
result: pass

### 2. Secrets only via EnvironmentFile runtime path
expected: Secrets reach the unit only through EnvironmentFile naming a runtime path; no secret value exists in settings, the TOML, Environment= or the store (full eval-time rejection lands in 12-03)
result: pass

### 3. Rebuild never interrupts a cycle; no batch at boot
expected: A rebuild never stops or restarts a running cycle and nothing starts a full batch at boot (T-12-06)
result: pass

### 4. Timer overlap and TimeoutStartSec kill behaviour
expected: A timer elapse during an active run starts no second cycle, and a TimeoutStartSec expiry delivers SIGTERM that run_scheduled records as killed within TimeoutStopSec
result: pass

### 5. Wrapper transient unit matches service at runtime
expected: A real transient unit started by the wrapper behaves like the service unit: -p CapabilityBoundingSet= (empty) drops all capabilities, repeated -p RestrictAddressFamilies and LoadCredential accumulate rather than replace, and a real opnix rotation never stops a running cycle
result: pass

### 6. RestrictAddressFamilies on transient unit and opnix rotation
expected: Two runtime semantics of the 12-04 D8 hand-off stay unobserved: repeated -p RestrictAddressFamilies on a transient unit (the identity probe does not exercise address families), and a real opnix rotation never stopping a running cycle (the stub has no restart wiring; only the absence of any unit edge from opnix-secrets to the unit is asserted)
result: pass

### 7. Live server hand-started unit completes with scoped credential
expected: On the real work server the hand-started unit completes (Result=success, ExecMainStatus 0, exactly one run_finished line, last-run.json written by vicmap-database and read by the operator without sudo) and reads the inbox with a credential that is not the old tenant-wide one
result: pass

### 8. Nine seeded drop zips consumed as already_published
expected: The nine expired orders' zips seeded into drop/ before the first start are consumed: none is an awaiting_operator_zip standing action, drop/ is empty afterwards, and show-audit lists all nine as skipped_published with reason already_published
result: pass

### 9. Live wrapper exit passthrough, --conf refusal, no root-owned files
expected: The wrapper passes the CLI's exit status through (show-audit 0, prune-artifacts 0 in list mode with nothing deleted), refuses --conf with exit 2, and the state directory holds no root-owned files
result: pass

### 10. A .batch.lock start-up stand-down prints one run_finished line (skippe…
expected: A .batch.lock start-up stand-down prints one run_finished line (skipped_lock_held, exit 0, four not_run steps) and leaves last-run.json and standing.json byte for byte as found; an absent file stays absent with no temp file
result: pass
source: automated
coverage_id: 12-01-D1

### 11. Report files and standing.json are created 0640 under umask 000 and 07…
expected: Report files and standing.json are created 0640 under umask 000 and 077; last-run.json, lock files and download temp files keep their modes
result: pass
source: automated
coverage_id: 12-01-D2

### 12. A NixOS VM that enables services.vicmap-database with an environmentFi…
expected: A NixOS VM that enables services.vicmap-database with an environmentFile has the static user and group, a 0750 state dir and 2770 drop dir before the first start, a vicmap.toml symlink into /nix/store, an active timer and the X-RestartIfChanged/X-StopIfChanged markers in the unit
result: pass
source: automated
coverage_id: 12-02-D1

### 13. A hand-started unit run executes vicmap-run-scheduled as the service u…
expected: A hand-started unit run executes vicmap-run-scheduled as the service user past preflight, ends non-zero, writes last-run.json (schema_version 1, outcome failed, exit_code 1, retention ok) owned by vicmap-database, and leaves exactly one run_finished journal line
result: pass
source: automated
coverage_id: 12-02-D2

### 14. Overriding one settings key keeps every other repository default, a li…
expected: Overriding one settings key keeps every other repository default, a list override replaces the list whole, an explicit default value renders to the same store path, and with no overrides the render equals vicmap.toml plus operator_zips.drop_dir
result: pass
source: automated
coverage_id: 12-02-D3

### 15. The rendered TOML, reached through a symlink like the tmpfiles L+ rule…
expected: The rendered TOML, reached through a symlink like the tmpfiles L+ rule, passes scheduled.preflight and load_config, and output_dir resolves to the symlink directory's artifacts, never the store
result: pass
source: automated
coverage_id: 12-02-D4

### 16. The rendered unit verifies with no unknown-key or parse warning, score…
expected: The rendered unit verifies with no unknown-key or parse warning, scores within the 3.5 threshold, carries the pinned lines and none of MemoryDenyWriteExecute, SystemCallFilter, DynamicUser, and the hardened unit still runs the cycle past preflight in the VM
result: pass
source: automated
coverage_id: 12-03-D1

### 17. Timer, service wiring, ordering (postgresql.target not postgresql.serv…
expected: Timer, service wiring, ordering (postgresql.target not postgresql.service, tailscale opt-in), operators group, user override and an outside dropDir all render as decided
result: pass
source: automated
coverage_id: 12-03-D2

### 18. A bad OnCalendar or timeout fails the build through systemd-analyze, a…
expected: A bad OnCalendar or timeout fails the build through systemd-analyze, and nonsense calendar, empty calendar and 'four hours' timespan exit non-zero
result: pass
source: automated
coverage_id: 12-03-D3

### 19. Evaluation refuses planted secret-looking keys, store-path/relative/da…
expected: Evaluation refuses planted secret-looking keys, store-path/relative/dash-prefixed environmentFile, eight unsafe dropDir values and a drop_dir mismatch, with messages naming key paths only; the real configuration and a double import evaluate clean
result: pass
source: automated
coverage_id: 12-03-D4

### 20. vicmap-database dispatches each of the 12 packaged CLIs by hyphenated…
expected: vicmap-database dispatches each of the 12 packaged CLIs by hyphenated name and python through systemd-run (--pipe without a terminal), injects --config /var/lib/vicmap-database/vicmap.toml for CLIs only, passes the exit status through, and refuses non-root, unknown subcommands, no subcommand and every --c to --config form (alone, with a value, with =value; at the start, middle and after --) before systemd-run is called
result: pass
source: automated
coverage_id: 12-04-D1

### 21. Every -p property the wrapper passes equals, key for key and value for…
expected: Every -p property the wrapper passes equals, key for key and value for value, the rendered unit line for every key of sandbox, in the environmentFile and the opnix fixture; TimeoutStartSec, TimeoutStopSec, Type, ExecStart and SyslogIdentifier are never passed
result: pass
source: automated
coverage_id: 12-04-D2

### 22. With opnix.enable the unit has exactly the five LoadCredential strings…
expected: With opnix.enable the unit has exactly the five LoadCredential strings from the real opnix module's secretPaths, no EnvironmentFile, orders after and wants opnix-secrets.service, runs vicmap-with-secrets, and vicmap-database is in none of opnix's restart-on-change lists; the references override reaches the opnix secret
result: pass
source: automated
coverage_id: 12-04-D3

### 23. vicmap-with-secrets exports a variable only from a non-empty credentia…
expected: vicmap-with-secrets exports a variable only from a non-empty credential file (trailing newlines stripped), leaves a missing or empty one unset, exports nothing without CREDENTIALS_DIRECTORY and prints nothing; its export set and pairing equal REQUIRED_SECRET_ENV_VARS parsed with ast
result: pass
source: automated
coverage_id: 12-04-D4

### 24. Setting both secret sources or neither, opnix.enable without opnix's m…
expected: Setting both secret sources or neither, opnix.enable without opnix's module or with services.onepassword-secrets disabled, the unit in systemdIntegration.services or in a secret's services (list, attrset, .service form) and an unknown opnix.references key all fail evaluation with a services.vicmap-database: message
result: pass
source: automated
coverage_id: 12-04-D5

### 25. A planted environmentFile marker appears only as EnvironmentFile=, a p…
expected: A planted environmentFile marker appears only as EnvironmentFile=, a planted op:// reference marker appears in no unit, timer, TOML, wrapper, export script or package closure, no secret env name is assigned a literal, and a mutant that puts a value in the unit's environment makes the same scan fail
result: pass
source: automated
coverage_id: 12-04-D6

### 26. vicmap-run-scheduled --help and a vicmap-python GDAL/PROJ/import probe…
expected: vicmap-run-scheduled --help and a vicmap-python GDAL/PROJ/import probe run under env -i from a fresh non-repo directory in the build sandbox, and nix flake check passes with all 11 checks
result: pass
source: automated
coverage_id: 12-04-D7

### 27. A probe built from the unmodified shared sandbox, run as vicmap-databa…
expected: A probe built from the unmodified shared sandbox, run as vicmap-database, passes ogrinfo --version, pyogrio list_layers of VMADD.gdb through /vsizip/, a pyproj hgridshift on the vendored ICSM grid with a shift between 0 and 0.001 degrees, and psycopg SELECT 1 against the VM's PostgreSQL on 127.0.0.1
result: pass
source: automated
coverage_id: 12-05-D1

### 28. systemctl show of the booted unit and timer reports the configured Typ…
expected: systemctl show of the booted unit and timer reports the configured Type, User, Group, UMask, ProtectSystem, NoNewPrivileges, RestrictAddressFamilies, TimeoutStartUSec 4h, LogRateLimitIntervalUSec 0, StateDirectory, WorkingDirectory, After and Wants with network-online.target and postgresql.target, and Persistent=yes with OnCalendar *-*-* 02:00:00
result: pass
source: automated
coverage_id: 12-05-D2

### 29. standing.json is 0640 and last-run.json 0644; an operator in operators…
expected: standing.json is 0640 and last-run.json 0644; an operator in operators reads both as herself, creates a file in drop/ with group vicmap-database, and cannot create a file in the state root; a second systemd-tmpfiles --create changes nothing
result: pass
source: automated
coverage_id: 12-05-D3

### 30. The same identity probe through the unit and through the vicmap-databa…
expected: The same identity probe through the unit and through the vicmap-database wrapper reports identical uid, gid, umask, NoNewPrivs, CapBnd, CapEff, CapPrm, Seccomp, etc and state-dir access, /home listability and cwd, and identical secret-env hashes
result: pass
source: automated
coverage_id: 12-05-D4

### 31. Wrapper exit status passes through (7), run-scheduled --help and prune…
expected: Wrapper exit status passes through (7), run-scheduled --help and prune-artifacts (list mode) exit 0, a --conf refusal and a non-root caller exit 2 and start no transient unit, hand-run files are owned by vicmap-database, an operator's group-readable drop zip is read and unlinked by the service user inside the sandbox, and nothing under the state dir is root-owned
result: pass
source: automated
coverage_id: 12-05-D5

### 32. While a wrapper hand run holds runs/.batch.lock, systemctl start vicma…
expected: While a wrapper hand run holds runs/.batch.lock, systemctl start vicmap-database.service exits 0, exactly one new run_finished line with outcome skipped_lock_held reaches the journal, and the sha256 of last-run.json and standing.json is unchanged
result: pass
source: automated
coverage_id: 12-05-D6

### 33. With the opnix stub the unit loads the five credentials, orders after…
expected: With the opnix stub the unit loads the five credentials, orders after and wants opnix-secrets.service, reaches the retention step, and a hand run sees all five env names whose sha256 equals the stripped file content, including a value with a space, both quotes and a literal $HOME
result: pass
source: automated
coverage_id: 12-05-D7

### 34. An empty opnix credential records preflight_failed with failure_codes…
expected: An empty opnix credential records preflight_failed with failure_codes [secrets_missing]; a missing credential file fails the unit at credential setup with ExecMainStatus 243 and writes no run_finished line
result: pass
source: automated
coverage_id: 12-05-D8

### 35. No runtime-generated planted value appears under /etc/systemd/system,…
expected: No runtime-generated planted value appears under /etc/systemd/system, /etc/tmpfiles.d or the state dir, in systemctl show of the unit, the boot journal or any /proc/*/cmdline sampled during a hand run, for both the environmentFile node and the opnix node, with positive controls that the scan matches
result: pass
source: automated
coverage_id: 12-05-D9

## Summary

total: 35
passed: 35
issues: 0
pending: 0
skipped: 0
blocked: 0

## Gaps

[none yet]
