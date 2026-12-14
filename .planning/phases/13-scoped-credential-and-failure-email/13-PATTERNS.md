# Phase 13: Scoped Credential and Failure Email - Pattern Map

**Mapped:** 2026-12-14
**Files analyzed:** 20 (7 new Python/test files, 1 new CLI, 12 modified)
**Analogs found:** 20 / 20 (two are role-match only: the live acceptance test and the vm-notify test)

All analog paths below were confirmed git-tracked (`git ls-files`). None is a gitignored mirror.

## File Classification

| New/Modified File | Role | Data Flow | Closest Analog | Match |
|---|---|---|---|---|
| `vicmap_acquire/notify.py` (new: config loader, trust decision, fingerprint, decide_send, render, state r/w) | service + utility | transform / file-I/O | `vicmap_acquire/scheduled_state.py` | exact (state files, validators) |
| `vicmap_acquire/notify.py` `GraphMailer` | service (adapter) | request-response | `vicmap_acquire/graph.py` `GraphMailbox` lines 77-156 | exact (sibling) |
| `notify_failure.py` (new CLI, `vicmap-notify-failure`) | controller (CLI) | request-response | `run_scheduled.py` | exact |
| `vicmap_acquire/scheduled_state.py` (modify: `invocation_id`, legacy key set) | model / utility | file-I/O | itself, lines 52-73, 224-334 | self |
| `vicmap_acquire/scheduled.py` (modify: stamp `INVOCATION_ID`) | service | batch | itself, `run_cycle` line 1406 and `write()` lines 1534-1550 | self |
| `vicmap_acquire/config.py` (modify: `[notify]` section, `_OPTIONAL_SECTIONS` line 57) | config | transform | `load_scheduled_config` lines 771-820, `_strict_email` line 183, `_bounded_integer` line 190 | exact |
| `vicmap_acquire/evidence.py` (modify: notifier outcome/failure sets, `SuccessEvent.notify_finished`) | model | transform | `_SCHEDULED_FAILURE_CODES` line 821, `SuccessEvent.run_finished` line 1931 | exact |
| `flake.nix` `clis` list (line 126-138) | config | -- | the `"run_scheduled"` entry | exact |
| `nix/module.nix` (modify: `notify.*`, `scheduler.retries/retryDelay`, notify unit, `Restart`/`StartLimit*`, assertions) | config | event-driven | `nix/module.nix` lines 211-260 (options), 559-660 (units), 480-487 (assertions) | self |
| `nix/checks.nix` (modify: notify fixture, unit-shape checks, `toml-loaders`, `opnix-contract`, `scheduleCheck`) | test | batch | `baseFixture` line 9, `tomlLoadersScript` line 202, `opnixContractScript` line 420 | self |
| `nix/vm-test.nix` (modify: new `vm-notify`) | test | event-driven | `probeUnit` lines 25-34, `commonHelpers` lines 38-60, existing `vm` testScript line 177 | role-match |
| `tests/test_notify.py` (new) | test | request-response | `tests/test_graph.py` (fake `account_factory`) + `tests/test_scheduled_state.py` | exact |
| `tests/test_notify_differential.py` (new) | test | transform | `tests/test_scheduled_standing_differential.py` | exact |
| `tests/test_credential_guard.py` (new) | test | file-I/O | none close; use `ImportIndependenceTest` `ast`/`Path` style at standing_differential line 683 | partial |
| `tests/test_acceptance_live.py` (new) | test | request-response | `tests/test_batch_live.py` lines 60-70 (skip on unset env) | role-match |
| `tests/test_scheduled_state.py`, `tests/test_scheduled_contract.py`, `tests/test_run_scheduled.py` (modify: key-set pins) | test | -- | `test_scheduled_state.py` lines 80, 104; `test_run_scheduled.py` line 378 | self |
| `tests/test_scheduled_config.py` (modify: `_OPTIONAL_SECTIONS`) | test | -- | itself | self |
| `tests/test_packaged_smoke.py` `CLI_SCRIPTS` (line 43-56) | test | -- | the `"run_scheduled"` entry | exact |
| `tests/test_evidence.py` (modify only if `ReasonCode` changes) | test | -- | pinned `95 ==` count sites | self |

## Pattern Assignments

### `vicmap_acquire/notify.py` (state, validation, render; transform + file-I/O)

**Analog:** `vicmap_acquire/scheduled_state.py` (495 lines, read in full).

**Module header and imports** (lines 41-50): stdlib plus `from vicmap_acquire import evidence` only. Keep notify importing no `scheduled` (no cycle).
```python
from __future__ import annotations
import json, os, tempfile
from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta, timezone
from pathlib import Path
from vicmap_acquire import evidence
```

**Constants/mode for the new state file** (lines 339-348): copy the shape for `notify-state.json`.
```python
STANDING_FILE_NAME = "standing.json"
STANDING_SCHEMA_VERSION = 1
STANDING_MODE = 0o640
STANDING_KEYS = frozenset({"schema_version", "conditions"})
```

**Atomic write** (lines 111-156): `_write_json_atomic(directory, name, payload, *, mode)`. Research says promote it to a public name rather than copy it. It already fsyncs the file and directory and unlinks the temp on any failure. Call it as `_write_json_atomic(Path(config_root), STANDING_FILE_NAME, payload, mode=STANDING_MODE)` (lines 493-495).

**Fail-closed validated read** (lines 418-467, `read_standing`): the model for reading `last-run.json` and `notify-state.json`. Copy these pieces:
- bounded read: `handle.read(_MAX + 1)` then size check (lines 433-441)
- `json.loads(raw.decode("utf-8"), object_pairs_hook=_no_duplicate_json_keys, parse_constant=_reject_constant)` (lines 442-446; helpers at 370-380)
- exact key set: `set(document) != STANDING_KEYS` (line 447)
- version check rejecting bool: `isinstance(version, bool) or not isinstance(version, int) or version != ...` (lines 450-455)
- catch `(UnicodeError, ValueError, RecursionError)` and raise a closed fault (lines 465-466)
- UTC timestamp parse: `parsed.tzinfo is None or parsed.utcoffset() != timedelta(0)` (lines 412-415)

**Closed fault class** (lines 360-367):
```python
class StandingStateInvalid(RuntimeError):
    code = "standing_state_invalid"
    def __init__(self) -> None:
        super().__init__(self.code)
```

**Legacy-compatible reader (Pitfall 6).** `read_last_success` (lines 301-334) requires `set(document) != LAST_RUN_KEYS` to return None. Define `LAST_RUN_LEGACY_KEYS` (the current 11 keys) and make both `read_last_success` and the notifier's reader accept `LAST_RUN_KEYS | legacy`. `write_last_run` (lines 293-294) keeps writing only the new set.

**Re-validation of record fields:** reuse the validators `build_last_run` uses (lines 244-283): `evidence._require_closed`, `evidence._sorted_unique`, `evidence._require_order_id`, `evidence._require_utc_timestamp`, `evidence._require_report_directory`. Step-code union at lines 173-177 (`_STEP_CODES`). Add the stricter 6-char `[A-Z0-9]{6}` order-ID pattern on top (Pitfall 10).

**Closed-set results:** new notifier outcome/failure sets must be separate frozensets, disjoint from `ReasonCode`, modelled on `evidence._SCHEDULED_FAILURE_CODES` (evidence.py line 821). Do not add `ReasonCode` members (the count `95` is pinned in about 10 test sites, Pitfall 9).

---

### `vicmap_acquire/notify.py` `GraphMailer` (adapter, request-response)

**Analog:** `vicmap_acquire/graph.py` `GraphMailbox` (lines 77-156).

**Imports** (lines 1-12):
```python
from O365 import Account
from O365.utils.token import MemoryTokenBackend
```

**Closed failure hierarchy** (lines 26-48): `GraphFailure(stage, reason)` with `.code`; message is the code only.

**Credential reading + constructor guard** (lines 80-122). Copy exactly, minus folder logic:
```python
if isinstance(credentials, Mapping):
    credential_pair = (credentials.get("O365_AUTH_ID"), credentials.get("O365_AUTH_SECRET"))
    tenant_id = credentials.get("TENANT_ID", tenant_id)
...
if (not isinstance(credential_pair, tuple) or len(credential_pair) != 2
        or not all(_is_nonblank(v) for v in credential_pair)
        or not _is_nonblank(tenant_id) or not _is_nonblank(mailbox_address)):
    raise GraphAuthenticationFailed()
_suppress_provider_logging()          # mandatory: O365 logs the mailbox URL at log.error
try:
    self._account = account_factory(credential_pair, auth_flow_type="credentials",
                                    tenant_id=tenant_id, token_backend=MemoryTokenBackend())
except Exception:
    raise GraphAuthenticationFailed() from None
```
Import `_is_nonblank` and `_suppress_provider_logging` from `graph` (lines 64-74); do not subclass or extend `GraphMailbox`.

**Authenticate** (lines 134-143):
```python
authenticated = bool(self._account.is_authenticated)
if not authenticated:
    authenticated = self._account.authenticate(requested_scopes=["https://graph.microsoft.com/.default"])
```

**Send** (no in-repo analog; use RESEARCH Pattern 3). Check `result is True`; treat exceptions, `False` and non-True (including a `RuntimeError` instance) as failure. Pass `request_retries=0` if the factory accepts it (A5). `body_type = "Text"`, `send(save_to_sent_folder=False)`, one `to.add(list(recipients))`.

**Test seam:** `tests/test_graph.py` fakes `account_factory` with small stand-in classes (lines 38-60: `_LegacyAccount` with `is_authenticated`, `authenticate`, `mailbox`). Copy that style for a fake whose `new_message` returns a recording message with `send()` returning True/False/raising/returning a RuntimeError instance.

---

### `notify_failure.py` (CLI, request-response)

**Analog:** `run_scheduled.py` (91 lines).

**Structure to copy** (lines 43-91): `_parse_args(argv)` with required `--config` Path (lines 54-64); `main(argv=None, *, environ=None, clock=None, ...)` with every collaborator injected and defaulted (lines 67-87); `if __name__ == "__main__": raise SystemExit(main())`.
```python
def main(argv=None, *, environ=None, clock=None, ...):
    args = _parse_args(argv)
    return scheduled.run_cycle(args.config,
        environ=os.environ if environ is None else environ,
        clock=(lambda: datetime.now(timezone.utc)) if clock is None else clock, ...)
```
Inject `environ` (for `MONITOR_*` and the three O365 names), `clock`, and `account_factory`. A failed send logs closed `notify_send_failed` and returns non-zero. A de-dup state error still sends (D-249). The one journal line follows `scheduled._emit_run_finished` (scheduled.py line 1195) and a new `SuccessEvent.notify_finished` modelled on `SuccessEvent.run_finished` (evidence.py line 1931).

**Registration:** add `"notify_failure"` to `flake.nix` `clis` (lines 126-138, alphabetical, between `"ingest_zip"` and `"prune_artifacts"`) and to `CLI_SCRIPTS` in `tests/test_packaged_smoke.py` lines 43-56. `EXPECTED_BINARIES` derives from it.

---

### `vicmap_acquire/scheduled.py` and `scheduled_state.py` (modify, `invocation_id`, D-240)

**Analog:** the call site itself.

`run_cycle` already has `environ` (line 1409). The nested `write()` (lines 1534-1550) calls `scheduled_state.build_last_run(outcome=..., ..., standing_actions=[...])`. Add `invocation_id=` there and a matching parameter on `build_last_run` (lines 224-236). Use the RESEARCH derivation:
```python
raw = environ.get("INVOCATION_ID")
invocation_id = raw if isinstance(raw, str) and _INVOCATION.fullmatch(raw) else None  # [0-9a-f]{32}
```
Add `"invocation_id"` to `LAST_RUN_KEYS` (lines 57-71) and validate it in `build_last_run` (nullable). Update the pins at `tests/test_scheduled_state.py` lines 80 and 104 and `tests/test_run_scheduled.py` line 378 (`assertEqual(scheduled_state.LAST_RUN_KEYS, set(document))`), plus `tests/test_scheduled_contract.py`. The docstring at scheduled_state.py lines 8-13 states the contract and must be updated to say "additive, no version bump".

---

### `vicmap_acquire/config.py` (`[notify]` loader, config)

**Analog:** `load_scheduled_config` (lines 771-820).

```python
load_config(path)                       # shared contract first
try:
    raw = tomllib.loads(path.read_text(encoding="utf-8"))
    section = raw["scheduled"]
    if not isinstance(section, dict) or set(section) != _SCHEDULED_KEYS:
        raise AcquisitionFailure("config_invalid")
    return ScheduledConfig(keep_superseded=_bounded_integer(section[...], *_BOUNDS), ...)
except AcquisitionFailure:
    raise
except (OSError, UnicodeError, tomllib.TOMLDecodeError, KeyError, TypeError, ValueError):
    raise AcquisitionFailure("config_invalid") from None
```
Mirror with a frozen `NotifyConfig` dataclass (like `ScheduledConfig`, line 761): recipients (tuple, bounded count), label (`^[a-z0-9-]{1,32}$`), renotify_days. Reuse `_strict_string` (line 164), `_strict_email` (line 183, only `@` count and whitespace; add a stricter plain-address regex, no display names), and `_bounded_integer` (line 190). The loader must reject the configured mailbox as a recipient (NOTIF-02). Add `"notify"` to `_OPTIONAL_SECTIONS` (line 57, currently `frozenset({"inventory", "operator_zips", "batch", "scheduled"})`) and update `tests/test_scheduled_config.py`.

---

### `nix/module.nix` (options, units, assertions)

**Options analog:** `scheduler = { ... }` lines 211-260, e.g.
```nix
timeout = lib.mkOption {
  type = lib.types.nonEmptyStr;
  default = "4h";
  description = ''...'';
};
```
Add `scheduler.retries` (`types.ints.unsigned`, default 2), `scheduler.retryDelay` (default `"30min"`), a retry-window option (default `"16h"`), and `notify.{enable (default false), recipients, label, renotifyInterval (default 3 days)}`.

**Assertions analog:** lines 480-487 (`{ assertion = ...; message = "services.vicmap-database: ..."; }`). Add assertions for: non-empty valid recipients when `notify.enable`; recipients exclude `settings.batch`/`acquisition.mailbox`; label pattern.

**Notify unit analog:** the main service at lines 636-660 plus the shared sandbox at lines 513-563 (hardening, `StateDirectory`, `EnvironmentFile`, `LoadCredential`). Notify unit = `serviceConfig = cfg.sandbox // { Type = "oneshot"; ExecStart = launcher + "${cfg.package}/bin/vicmap-notify-failure --config ${configPath}"; TimeoutStartSec = "2min"; SyslogIdentifier = "vicmap-database-notify"; }`. No `onFailure`, no `wantedBy`, no `Restart`. The sandbox already grants write to the state dir.

**Service modifications:** inside `systemd.services.vicmap-database` (line 636) add `onFailure`, `startLimitBurst = retries + 1`, `startLimitIntervalSec` (int seconds) and in `serviceConfig` `Restart = "on-failure"; RestartMode = "direct"; RestartSec; RestartPreventExitStatus = [ "143" "SIGKILL" ];` only when `retries > 0` (Pitfall 8). Existing keys to keep: `TimeoutStartSec`, `TimeoutStopSec = "5min"`, `restartIfChanged = false`, `stopIfChanged = false`.

**Build-time window check analog:** `scheduleCheck` (lines 616-629), using `systemd-analyze timespan` and `grep -F "Original"`. Extend it with `systemd-analyze timespan` for retryDelay and the window, and a shell arithmetic check using the `μs:` output that `window > (retries+1)*(timeout+retryDelay)`.

**Rendering `[notify]` TOML:** `services.vicmap-database.configFile = tomlFormat.generate "vicmap.toml" cfg.settings` (line 492). Add `settings.notify` only under `lib.mkIf cfg.notify.enable`; keep it commented in the repository `vicmap.toml` (Pitfall 7, `repositoryDefaults` at line 24).

---

### `nix/checks.nix` (checks)

**Fixture analog:** `baseFixture` (line 9) and the eval helper at line 25 (`modules = [ self.nixosModules.default baseFixture ] ++ extraModules`). Add a separate `notifyFixture`; do not enable notify in `baseFixture` (Pitfall 7, `settings-merge` at line 685 compares defaults).
**Loader check analog:** `tomlLoadersScript` (line 202), run via `toml-loaders` (line 700). Run the real `load_notify_config` over the notify fixture's rendered TOML.
**Opnix check analog:** `opnixContractScript` (line 420) and `opnix-contract` (line 821). Extend to assert all three O365 references name `vicmap_database_365_credentials` and the notify unit takes the same source (CRED-02).
**Export:** line 1154 `// import ./vm-test.nix { inherit pkgs lib self; }` already exports VM checks; `vm-notify` needs no change there.

---

### `nix/vm-test.nix` (new `vm-notify`)

**Analog:** the existing `vm` check in the same file (role-match; none tests failure paths yet).

**Helpers to reuse** (lines 38-60, `commonHelpers`): `show(unit, *names)` returns `systemctl show` as a dict. `run_finished_lines()` parses the journal. Copy the style for a `notify_starts()` helper that counts `journalctl -u vicmap-database-notify.service` starts.
**Unit override style:** `probeUnit` (lines 25-34) shows `config.services.vicmap-database.sandbox // { Type = "oneshot"; ExecStart = ...}`. For `vm-notify`, set `retries = 2`, `retryDelay = "2s"`, a short window, and an `ExecStart` stub that exits 1 (and one that sleeps past `TimeoutStartSec`, for the timeout scenario). The notify command needs an injected fake Graph (no real network): point `account_factory` at a local stub via a test-only env, or run the CLI with a recording fake. Assert: exactly one notify start after 3 failed attempts with `MONITOR_SERVICE_RESULT=start-limit-hit`; a timeout yields one notify and no retry; notify unit has no `OnFailure=` (`show("vicmap-database-notify.service","OnFailure")`); `reset-failed` between scenarios; machine setup `machine.wait_for_unit("multi-user.target")` as in the existing script (line ~187).

---

### `tests/test_notify.py` (new, unit)

**Analog:** `tests/test_graph.py` (fake `account_factory`, `contextlib`/`tempfile`/`unittest` imports at lines 1-14) and `tests/test_scheduled_state.py` (key-set and read-fail-closed tests). Name classes per the research map: `GraphMailerTest`, `HintFallbackTest`, decision-table tests (fresh/stale/missing/unknown version/absent `MONITOR_*`).

### `tests/test_notify_differential.py` (new, oracle)

**Analog:** `tests/test_scheduled_standing_differential.py`.
- header docstring stating the independence property (lines 1-40)
- `SEED`, `HISTORY_COUNT`, microsecond integer time (`MICROS_PER_DAY`, `BASE_US`, lines 49-57)
- every helper takes the callable under test so mutants run the same cases (line 38-40)
- `class ImportIndependenceTest` (line 683): `ast.parse(Path(__file__).read_text())`, an `ALLOWED_..._IMPORTS` set and a `FORBIDDEN_NAMES` frozenset (lines 684-698), `_imported_from(module)` helper (lines 704-709). Forbid renderer internals (the HINTS table, `render_email` internals, `decide_send` helpers).
Add the nine mutants listed in RESEARCH "Oracle design" and report measured counts.

### `tests/test_credential_guard.py` (new)

No close analog. Use `os.walk` (the Nix sandbox has no `.git`, Pitfall 13), scan `nix/`, `flake.nix`, `*.py`, `vicmap_acquire/`, `tests/`, exempt `.planning/`, and build the needle by concatenation (`"o365_app" + "_credentials"`) so the file does not match itself. Source style from `ImportIndependenceTest.setUp` (`Path(__file__)` usage, line 701).

### `tests/test_acceptance_live.py` (new, live tier)

**Analog:** `tests/test_batch_live.py` lines 60-70 and `tests/test_audit.py` lines 45-49.
```python
if not os.environ.get(name):
    self.skipTest(f"{name} unset -- live lock check skipped, not failed")
```
Gate on `VICMAP_ACCEPTANCE=1` plus run-time env vars for the other mailbox and recipient (D-252, D-253). Probes use `Account(..., raise_http_errors=False)` and `account.con.get/post` (RESEARCH "Acceptance probe"); write only integer status codes and placeholders (`other-mailbox`, `recipient`) to the record (D-251). Never print mailbox addresses or O365 URLs; call `_suppress_provider_logging()`.

---

## Shared Patterns

### Closed-vocabulary validation
**Source:** `vicmap_acquire/scheduled_state.py` lines 159-221 plus `evidence._require_*`.
**Apply to:** `notify.py` (record reading, `MONITOR_*` result set), `scheduled_state.build_last_run` (`invocation_id`).
The email may only re-render values that re-validate here; one pass over the whole document, no partial trust.

### Atomic state write plus 0640
**Source:** `scheduled_state._write_json_atomic` (lines 111-156), `STANDING_MODE = 0o640` (line 344).
**Apply to:** `notify-state.json`. Written only after a confirmed send (D-249).

### Injected collaborators for testability
**Source:** `GraphMailbox(account_factory=Account)` (graph.py line 86) and `run_scheduled.main(environ, clock, runner, ...)` (lines 67-75).
**Apply to:** `GraphMailer`, `notify_failure.main`.

### Provider-log suppression
**Source:** `graph._suppress_provider_logging` (lines 68-74), called at construction (line 113).
**Apply to:** `GraphMailer`, acceptance test.

### Shared sandbox and secret source
**Source:** `services.vicmap-database.sandbox` in `nix/module.nix` lines 513-563 (D-217).
**Apply to:** the notify unit; no separate hardening or `VICMAP_NOTIFY_*` names.

### Skip-not-fail live tests
**Source:** `tests/test_batch_live.py` line 63-64.
**Apply to:** `tests/test_acceptance_live.py`.

### Pin updates (one edit, many sites)
`LAST_RUN_KEYS` (scheduled_state tests lines 80, 104; run_scheduled test line 378; scheduled_contract), `CLI_SCRIPTS` (test_packaged_smoke lines 43-56), `clis` (flake.nix lines 126-138), `_OPTIONAL_SECTIONS` (config.py line 57, test_scheduled_config). Avoid `ReasonCode` additions (count pinned in about 10 places in `tests/test_evidence.py`).

## No Analog Found

| File | Role | Data Flow | Reason |
|---|---|---|---|
| `tests/test_credential_guard.py` | test | file-I/O | No existing repo-scan guard test; build from `os.walk` plus the `ImportIndependenceTest` source-reading idiom |
| `nix/vm-test.nix` `vm-notify` failure scenarios | test | event-driven | Existing `vm` check tests success and hardening only; no failing-unit or `OnFailure=` scenario exists. Use RESEARCH Pattern 1 and Pitfalls 1, 2, 5, 8 |
| Message-render grammar (`render_email`, `HINTS`, `GENERIC_HINT`) | utility | transform | No existing plain-text renderer. The `run_finished` line renderer (`SuccessEvent.run_finished`, evidence.py line 1931) is the closest closed-vocabulary emitter; follow the D-237/238/241/242 layout from CONTEXT |

## Metadata

**Analog search scope:** `vicmap_acquire/`, repo-root CLIs, `nix/`, `tests/`, `flake.nix`
**Files read in full or targeted:** scheduled_state.py, graph.py (1-170), run_scheduled.py, config.py (160-200, 771-820), module.nix (205-262, 480-683), vm-test.nix (20-190), scheduled.py (1406-1470, 1534-1560), standing differential test (header, `ImportIndependenceTest`)
**Pattern extraction date:** 2026-12-14
