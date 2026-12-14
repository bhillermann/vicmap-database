# Phase 13: Scoped Credential and Failure Email - Research

**Researched:** 2026-12-14
**Domain:** systemd failure supervision (`Restart=` + `OnFailure=` on a oneshot), Microsoft Graph app-only `sendMail` through the vendored O365 SDK, closed-vocabulary email rendering, Exchange RBAC for Applications acceptance
**Confidence:** HIGH on systemd and O365 behaviour (measured this session), MEDIUM on Exchange 403 semantics (documented scoping, status code not stated by Microsoft), HIGH on in-repo contracts (files read this session)

<user_constraints>
## User Constraints (from CONTEXT.md)

### Locked Decisions

Numbering continues from Phase 12 (last was D-235).

#### Carried forward (not re-asked)
- CRED-02 locks the topology: **one** new app registration for both read and send. Its Mail.Read and Mail.Send come only from Exchange RBAC on `automations@`, with no Entra consent. The research's alternative (a separate send-only app) is superseded. Because the batch and the notify unit share this credential, the notify unit takes the same three env names (`O365_AUTH_ID`, `O365_AUTH_SECRET`, `TENANT_ID`) from the same secret source (environmentFile or opnix `LoadCredential=`, D-226), and needs no new `VICMAP_NOTIFY_*` names.
- D-194/D-196/D-197: standing conditions exit 0 and never email on their own. Escalated standing conditions are hard failures and do email.
- D-207: the notifier reads `last-run.json`. Schema v1 is checked against the exact key set, and an unknown version or malformed file fails closed to a generic email. D-208/D-209 limit the content class.
- Research: `GraphMailbox` stays read-only and closed. Send through a sibling (`GraphMailer` in `vicmap_acquire/notify.py`) using O365 `Message.send(save_to_sent_folder=False)`. It returns `False` on 4xx/5xx instead of raising, so the return value must be checked. Inject an `account_factory` as `GraphMailbox` does.
- NOTIF-02: `saveToSentItems=false`; the module rejects `automations@` (the configured mailbox) as a recipient at evaluation; the notify unit has no `OnFailure=` of its own; a failed send is logged and never changes the job's failure status.

#### Email content (OPS-05, NOTIF-01)
- **D-236:** The subject names the deployment with an operator-chosen label, never anything read from the host. Add a module option such as `notify.label`, validated against a strict pattern (e.g. `^[a-z0-9-]{1,32}$`), default `vicmap-database`. Example subject: `[vicmap-database work] Scheduled run failed: <primary closed code>`.
- **D-237:** The body lists failures first. Unescalated standing actions follow in a separate, clearly labelled section ("Also outstanding (not failures)") with code, order ID and first-seen date. They never trigger an email on their own (D-194).
- **D-238:** The body carries only two kinds of operator pointer: (a) a fixed `journalctl -u vicmap-database --since <started_at>` template filled with the unit name and a validated timestamp; (b) a fixed one-line hint per known closed code (e.g. `awaiting_operator_zip`: drop the zip into the drop folder). A **generic fallback pointer** covers any code without a hint, so codes added later by Phases 14 and 15 render safely, and a test pins this. The report directory name and hand-run commands are **not** included, although NOTIF-01 would allow the report directory name.
- **D-239:** All recipients go in `To:` on one message, sent in a single `sendMail` call, so each failure produces exactly one email.

#### Stale record after a kill or timeout (OPS-05)
- **D-240:** `run_scheduled` writes systemd's `$INVOCATION_ID` into `last-run.json` as an additive field (D-207 allows additive fields without a version bump; update the pinned key-set test). The notifier treats the record as belonging to the failed run only if that field equals `MONITOR_INVOCATION_ID`. Any mismatch or absence is treated as stale. - **Reversibility:** costly - it extends the `last-run.json` contract that external monitoring and the notifier read.
- **D-241:** If the record is stale or missing (a timeout, OOM or SIGKILL before the write), the email says the run did not finish and gives systemd's result (`MONITOR_SERVICE_RESULT`, e.g. `timeout`, `oom-kill`, `signal`, validated against a closed set). It adds `last_success` from the stale record only if that record is otherwise valid, plus the journal pointer. **Nothing** from the stale run's failure codes or order IDs appears.
- **D-242:** If the record is fresh, the body also carries one systemd line, e.g. `systemd: exit-code, status 1` (`MONITOR_SERVICE_RESULT` plus `MONITOR_EXIT_STATUS`, both validated).
- **D-243:** If the `MONITOR_*` variables are absent (an older systemd, or a hand start of the notify unit), the notifier still sends a generic email ("result unknown", journal pointer). It fails open rather than going silent.

#### Retry and de-duplication (MOD-06, NOTIF-03)
- **D-244:** The service uses `Restart=on-failure`, `RestartSec=30min`, at most 2 retries (`StartLimitBurst=3` with a `StartLimitIntervalSec` long enough to contain them), configurable through module options such as `scheduler.retries` and `scheduler.retryDelay`. `OnFailure=` must fire exactly once, after the retries are exhausted, proven by a VM test (SC5). Research must also confirm how `INVOCATION_ID` behaves across auto-restarts, so that D-240 matches the final attempt.
- **D-245:** A timeout is **not** retried: it notifies immediately. A 4 h hang must not turn into 12 h or overlap the next night's timer. Research picks the mechanism (e.g. a restart condition that excludes timeouts) and the VM test proves it.
- **D-246:** The de-dup fingerprint is a hash of the sorted failure codes (escalated standing codes included), the sorted failed order IDs and the systemd result class. Unescalated standing actions and timestamps are excluded. On a stale record it is the systemd result class alone.
- **D-247:** The default re-notify interval is **3 days**, configurable (e.g. `notify.renotifyInterval`).
- **D-248:** A healthy run in between resets de-dup. If `last_success` in the record is later than the last confirmed send, the failure emails immediately whatever the interval. No success or recovery email is ever sent.
- **D-249:** Only a confirmed send (a successful `Message.send()`, i.e. HTTP 202) updates the de-dup state. A failed send logs a closed `notify_send_failed` line to the journal, exits non-zero, and leaves the state untouched, so the next failure tries again. If de-dup itself errors (an unreadable or malformed state file), the email is still sent (NOTIF-03).

#### Credential cutover and acceptance (CRED-02)
- **D-250:** The operator confirms that RBAC is **already in place**: Application Mail.Read and Application Mail.Send are assigned to the new registration's service principal through a management scope on `automations@`, with no Entra consent. No assignment runbook step is needed. The plan goes straight to the live acceptance test.
- **D-251:** The acceptance test is a repo live-tier test, skipped unless explicitly enabled, like the existing live tests that skip on unset env. It runs four probes: read as `automations@` (expect success), send as `automations@` (expect 202), read as the other mailbox (expect 403), send as the other mailbox (expect 403). It writes a redacted acceptance record holding status codes only. It can be re-run after future tenant changes.
- **D-252:** The "other mailbox" for the 403 probes is supplied at run time (argument or env var), never committed, and is redacted to a placeholder such as `other-mailbox` in the record.
- **D-253:** The send probes go to a recipient supplied at run time, never committed and redacted in the record. The "send as other mailbox" probe uses the same recipient, so if scoping were ever broken the leaked mail lands with the operator.
- **D-254:** "Old credential no longer used" means: (a) a repo guard test fails if `o365_app_credentials` appears in `nix/`, `flake.nix`, Python code or tests (planning docs are exempt); (b) the dev shell's opnix env is confirmed to read only `vicmap_database_365_credentials`, since it shares `nix/secrets.nix`. Server-side attestation and revoking the old secret are not required here; the old registration belongs to another application.

### Claude's Discretion
- Notify config shape: research suggested an optional `[notify]` TOML section (exact keys, own loader, `_OPTIONAL_SECTIONS` entry) next to module options `notify.{enable, recipients, label, renotifyInterval}`. Keep one TOML as the whole non-secret policy (D-152) where practical. Validate recipients as strict plain addresses with a bounded count.
- Where the de-dup state lives (e.g. `<state>/notify-state.json`, written atomically like `standing.json`, validated on read), and the notify unit's write access to just that file.
- Exact closed code names (`notify_send_failed`, notify config codes) and their `evidence.py` pin edits. Keep the new reasons to a minimum.
- The per-code hint table's wording and the exact body layout and line order within D-237/D-238/D-241/D-242.
- The NOTIF-01 differential/fuzz oracle design. It must be independent of the renderer (project practice) and plant secrets, hosts, paths, URLs, senders, subjects, message IDs and journal-like text in every input field.
- Option names for retries and the interval (`scheduler.retries`, `scheduler.retryDelay`, `notify.renotifyInterval`).

### Deferred Ideas (OUT OF SCOPE)
- Revoking or retiring the old `o365_app_credentials` secret: outside this repo's control, because the registration belongs to another application.
- Server-side attestation that the work server's opnix config references only the new item: not chosen as a requirement here.
- Splitting `run_scheduled`'s exit codes into transient and deterministic classes so that systemd skips pointless retries. Not discussed; possible future refinement.
</user_constraints>

<phase_requirements>
## Phase Requirements

| ID | Description | Research Support |
|----|-------------|------------------|
| CRED-02 | New scoped app registration; live 202/403 acceptance; old credential unused | Acceptance probe design (raw status via `raise_http_errors=False`), RBAC doc facts (30 min to 2 h cache), guard-test design, Pitfall: Entra/RBAC union |
| OPS-05 | One failure email from `automations@` via separate `OnFailure=` unit, none on success, covers timeout/OOM/kill | Measured `RestartMode=direct` + `RestartPreventExitStatus` wiring, `MONITOR_*` semantics, stale-record decision table (D-240/241) |
| NOTIF-01 | Plain text from re-validated closed vocabulary only, proven by independent fuzz oracle | Render grammar, stricter order-ID pattern, oracle design with planted sentinels and mutants |
| NOTIF-02 | `saveToSentItems=false`, mailbox rejected as recipient, no `OnFailure=` on notify unit, failed send logged only | Measured O365 send behaviour (raises by default, `False` only with `raise_http_errors=False`), module assertions, VM assertions |
| NOTIF-03 | De-dup by fingerprint with re-notify interval; de-dup error still sends | State file design, decision function and its oracle |
| MOD-06 | Bounded retries; notification fires once after exhaustion; VM test | Measured: plain `Restart=on-failure` fires `OnFailure=` on EVERY attempt for oneshot; `RestartMode=direct` fires once; start-limit window pitfall |
</phase_requirements>

## Summary

Phase 13 has five moving parts: (1) systemd wiring on `vicmap-database.service` (`Restart=on-failure`, a start limit, `OnFailure=`), (2) a new oneshot `vicmap-database-notify.service` that runs a new `vicmap-notify-failure` CLI, (3) a pure, closed-vocabulary renderer plus a de-dup state file, (4) a send-only Graph sibling `GraphMailer`, and (5) a live acceptance test and a repo guard for the old credential. No new external package is needed: O365 2.1.0 is already vendored and `hashlib`/`json`/`re` are stdlib.

Five findings from measurement this session change what CONTEXT assumed, and the planner must build on them rather than on the CONTEXT text:

1. **`OnFailure=` does NOT fire once after retries on a oneshot with plain `Restart=on-failure`.** Measured on systemd 260.5 with `StartLimitBurst=3`: it fired after every failed attempt (3) and once more on `start-limit-hit` (4 triggers). `RestartMode=direct` (systemd >= 254; the VM pins 261.1) skips `OnFailure=` during auto-restarts and fires it exactly once, with `MONITOR_SERVICE_RESULT=start-limit-hit`, `MONITOR_EXIT_STATUS` of the last attempt and `MONITOR_INVOCATION_ID` equal to the last attempt's `INVOCATION_ID`. This is the SC5 mechanism.
2. **O365 `Message.send()` raises `requests.HTTPError` on 4xx/5xx under the default `Account`** (`raise_http_errors=True`); it returns `False` only when the connection is built with `raise_http_errors=False`. The notifier must treat an exception, `False` and any non-`True` value as a failed send (the SDK even returns a `RuntimeError` *instance*, which is truthy, in one branch).
3. **A start-limit window shorter than the retry chain makes retries never exhaust**: measured 5 attempts in 14 s, 0 notifications, with a 5 s window. `StartLimitIntervalSec` must exceed `(retries+1) * (TimeoutStartSec + RestartSec)` and be shorter than the timer period.
4. **A timeout is excluded from retry with `RestartPreventExitStatus=143` (plus `SIGKILL` for a hung process)**; measured one notification with `MONITOR_SERVICE_RESULT=timeout`. Without it a timeout was retried three times.
5. **Adding `invocation_id` to `last-run.json` breaks `read_last_success` for every existing file** (exact key-set equality returns `None`), so the first post-upgrade failure would lose `last_success`. The reader and the notifier's reader must accept both key sets.

**Primary recommendation:** Wire `Restart=on-failure` + `RestartMode=direct` + `RestartPreventExitStatus=143 SIGKILL` + a computed start-limit window on the service, `OnFailure=` to a notify oneshot that reuses the shared sandbox, and build the notifier as pure functions (trust decision, fingerprint, de-dup decision, render) proven by independent differential oracles with mutants, with the send isolated behind an injected `account_factory`.

## Architectural Responsibility Map

| Capability | Primary Tier | Secondary Tier | Rationale |
|------------|-------------|----------------|-----------|
| Retry, timeout exclusion, start limit, "notify once" | systemd (PID 1 supervision) | Nix module (renders directives) | Only the manager knows attempts, results and the rate limiter; the app cannot see its own restarts |
| Decide whether and what to send (trust, stale, fingerprint, de-dup) | Python notifier (`vicmap_acquire/notify.py`) | State file in state dir | Pure logic over validated inputs, unit-testable with oracles |
| Render plain-text body | Python notifier (pure function) | -- | Redaction guarantee lives in one pure function with a fuzz oracle |
| Send mail as `automations@` | Microsoft Graph via O365 (`GraphMailer`) | Exchange RBAC scope | Graph does the send; Exchange RBAC (tenant) enforces which mailboxes the app may touch |
| Scoping of the credential | Exchange Online RBAC for Applications (tenant) | -- | Not code: proven only by the live 202/403 acceptance run |
| Record that a failed run belongs to this invocation | `run_scheduled` writes `invocation_id` | Notifier compares to `MONITOR_INVOCATION_ID` | Only the run can stamp its record; only systemd knows which invocation failed |
| Policy surface (recipients, label, interval, retries) | NixOS module options | Rendered `[notify]` TOML section | One non-secret TOML (D-152); evaluation-time rejection of bad values |
| Old-credential guard | Repo test (file scan) + `nix/checks.nix` | -- | Static; cannot attest the server side (deferred) |

## Standard Stack

### Core
| Library | Version | Purpose | Why Standard |
|---------|---------|---------|--------------|
| O365 (python-o365) | 2.1.0 | `Account`, `new_message`, `Message.send` for app-only Graph `sendMail` | Already the project's Graph client, vendored by pinned hash in `flake.nix` [VERIFIED: `python -c "import O365"` printed `2.1.0` this session] |
| systemd | 261.1 in the VM (nixpkgs pin `0ae2bc14`), 260.5 on this host | `Restart=`, `RestartMode=direct`, `OnFailure=`, `StartLimit*`, `MONITOR_*` | Native supervisor; version read via `nix eval --offline` of the pinned nixpkgs [VERIFIED: nix eval printed `261.1`] |
| Python stdlib (`hashlib`, `json`, `re`, `datetime`) | 3.14.7 | Fingerprint, state file, validators | No dependency; matches `scheduled_state.py` style |
| `unittest` | stdlib | All tests | Project standard (`python -m unittest ...`) |

### Supporting
| Library | Version | Purpose | When to Use |
|---------|---------|---------|-------------|
| NixOS `testers.runNixOSTest` | pinned nixpkgs | New `vm-notify` check for SC5 and the timeout path | MOD-06 proof; `/dev/kvm` exists on this host [VERIFIED: `ls -la /dev/kvm`] |
| `systemd-analyze timespan` | systemd | Build-time check of retry window vs timeout and delay | Extends the existing `scheduleCheck` derivation; prints `μs:` per value [VERIFIED: ran `systemd-analyze timespan 4h 30min 16h`] |

### Alternatives Considered
| Instead of | Could Use | Tradeoff |
|------------|-----------|----------|
| `RestartMode=direct` | Plain `Restart=on-failure`; notifier filters on `MONITOR_SERVICE_RESULT=start-limit-hit` | Filtering works for retried failures but cannot tell a final `exit-code` from an intermediate one when retries are 0 or when a non-restartable result occurs; four triggers instead of one; rejected |
| `Type=oneshot` | `Type=exec` (skips `failed` between attempts) | Would break `TimeoutStartSec` as a whole-run bound (MOD-05, D-224); rejected |
| Hand-rolled Graph REST (`requests`) | O365 `Message.send` | O365 is the established adapter and the acceptance probe needs raw status codes anyway; use O365's `account.con` for probes |

**Installation:** none. No new packages. `[VERIFIED: nix/ and flake.nix already pin O365 2.1 via fetchFromGitHub]`

**Version verification:** O365 2.1.0 and systemd 261.1 verified this session as above. No registry lookups are needed because nothing is added.

## Package Legitimacy Audit

No external packages are installed by this phase (O365 is already vendored by hash in `flake.nix`; everything else is stdlib or systemd). The audit table is therefore not applicable.

| Package | Registry | Age | Downloads | Source Repo | Verdict | Disposition |
|---------|----------|-----|-----------|-------------|---------|-------------|
| (none added) | -- | -- | -- | -- | -- | -- |

**Packages removed due to [SLOP] verdict:** none
**Packages flagged as suspicious [SUS]:** none

## Architecture Patterns

### System Architecture Diagram

```
  timer (OnCalendar)                                   operator hand-run
        |                                              `vicmap-database run-scheduled`
        v                                                        |
 vicmap-database.service  (Type=oneshot, TimeoutStartSec, Restart=on-failure,
        |                  RestartMode=direct, RestartPreventExitStatus=143 SIGKILL,
        |                  StartLimitBurst=retries+1, StartLimitIntervalSec=window)
        |  attempt N: run_scheduled writes last-run.json {.., invocation_id=$INVOCATION_ID}
        |
        +-- exit 0 -----------------------------------------> (nothing; no mail on success)
        |
        +-- exit != 0, restart allowed (e.g. exit 1) --RestartSec--> attempt N+1  (OnFailure skipped)
        |
        +-- retries exhausted  -> failed, MONITOR_SERVICE_RESULT=start-limit-hit  \
        +-- timeout (exit 143 / SIGKILL: restart prevented) -> failed, result=timeout  } OnFailure=
        +-- OOM/kill of main process (SIGKILL) -> failed                              /
                                          |
                                          v   (env: MONITOR_SERVICE_RESULT, MONITOR_EXIT_CODE,
                                          |         MONITOR_EXIT_STATUS, MONITOR_INVOCATION_ID, MONITOR_UNIT)
              vicmap-database-notify.service  (Type=oneshot, shared sandbox, NO OnFailure=)
                                          |
                      vicmap-notify-failure --config <state>/vicmap.toml
                                          |
        load [notify] config (recipients, label, renotify_days; reject mailbox address)
                                          |
        read <state>/last-run.json  --validate--> fresh? (invocation_id == MONITOR_INVOCATION_ID)
                                          |  fresh -> failures first + "also outstanding" + systemd line
                                          |  stale/missing/malformed/unknown version -> generic "did not finish" body
                                          |  MONITOR_* absent -> "result unknown" generic body (fail open)
                                          v
        fingerprint = sha256(sorted codes | sorted order ids | result class)    (stale: class only)
                                          |
        read <state>/notify-state.json (error -> treat as no state, STILL SEND)
                                          |
        decide: send if no state | fingerprint differs | last_success > sent_at | now-sent_at >= interval
                                          |  suppress -> log notify_finished outcome=suppressed, exit 0
                                          v
        GraphMailer.send(To=all recipients, saveToSentItems=false, contentType Text) -- ONE sendMail --> Graph
                                          |
              True  -> atomic write notify-state.json {fingerprint, sent_at}; log outcome=sent; exit 0
              False / exception -> log notify_send_failed; state untouched; exit 1
              (main service stays failed either way; notify unit has no OnFailure=)
```

### Recommended Project Structure
```
vicmap_acquire/
├── notify.py            # pure: load_notify_config, read_failure_record, trust decision, fingerprint,
│                        #   decide_send, render_email, HINTS + GENERIC_HINT, state read/write; GraphMailer
├── scheduled_state.py   # + invocation_id key; reader accepts legacy key set
├── scheduled.py         # + capture INVOCATION_ID from environ into build_last_run
├── config.py            # + "notify" in _OPTIONAL_SECTIONS (line 57)
├── evidence.py          # + minimal closed sets for the notifier's own log line (see Pitfall 9)
notify_failure.py        # thin CLI (packaged as vicmap-notify-failure); add to flake.nix `clis`
nix/module.nix           # notify.* options, notify unit, Restart/StartLimit, assertions
nix/checks.nix           # unit-shape checks, notify fixture, toml-loaders for [notify]
nix/vm-test.nix          # new vm-notify check (SC5, timeout path, no OnFailure on notify)
tests/
├── test_notify.py                    # unit tests, fake account_factory
├── test_notify_differential.py       # redaction/fuzz oracle + de-dup oracle + mutants
├── test_credential_guard.py          # D-254a
└── test_acceptance_live.py           # D-251 live tier, skipped unless enabled
```

### Pattern 1: Service and notify unit wiring (measured)
**What:** The directive set that produced exactly one `OnFailure=` trigger after exhaustion and one on timeout.
**When to use:** `nix/module.nix`, applied to `systemd.services.vicmap-database`.
**Example:**
```nix
# Source: probe units run on the host user manager (systemd 260.5) this session;
# the VM test must re-prove it on 261.1.
systemd.services.vicmap-database = {
  onFailure = [ "vicmap-database-notify.service" ];     # [Unit] OnFailure=
  startLimitBurst = cfg.scheduler.retries + 1;          # types.int
  startLimitIntervalSec = retryWindowSeconds;           # types.int (seconds), NOT a timespan string
  serviceConfig = {
    Restart = "on-failure";
    RestartMode = "direct";                             # skip failed state + OnFailure= between attempts
    RestartSec = cfg.scheduler.retryDelay;              # default "30min"
    RestartPreventExitStatus = [ "143" "SIGKILL" ];     # a timeout is never retried (D-245)
  };
};
```
Only when `scheduler.retries > 0`; with `retries = 0` render `Restart=no` and leave `StartLimit*` at systemd defaults (see Pitfall 8). `startLimitIntervalSec`/`startLimitBurst` are `types.int` options in the pinned nixpkgs [VERIFIED: nixos/lib/systemd-unit-options.nix lines 288-304 read this session]; `onFailure` exists at line 270 of the same file.

### Pattern 2: Notify unit reuses the one sandbox
**What:** The notify unit takes `cfg.sandbox` (user, group, StateDirectory, hardening, EnvironmentFile or LoadCredential) exactly like `probeUnit` in `nix/vm-test.nix`, adds `Type = "oneshot"`, its own `ExecStart` (launcher + `vicmap-notify-failure --config <configPath>`), a short `TimeoutStartSec`, `SyslogIdentifier`, and **no** `onFailure`, no `wantedBy`, no `Restart`.
**Why:** D-217 (one definition) and CONTEXT "same three env names, same secret source". The sandbox already grants write access to the state directory, so `notify-state.json` needs no extra `ReadWritePaths`. [VERIFIED: nix/module.nix lines 500-563 define `sandbox` with `StateDirectory`, `ProtectSystem = "strict"`, `EnvironmentFile`/`LoadCredential`]

### Pattern 3: `GraphMailer` (send-only sibling)
**What:** Same constructor contract as `GraphMailbox` (credential mapping, `account_factory`, `_suppress_provider_logging`, `MemoryTokenBackend`, authenticate with the `.default` scope), then `account.new_message(resource=<mailbox>)`, `to.add(list)`, `subject`, `body`, `body_type = "Text"`, `send(save_to_sent_folder=False)`.
**Example:**
```python
# Source: O365 2.1.0 message.py (printed this session) + graph.py lines 113-143 (read this session).
def send(self, recipients, subject, body) -> bool:
    try:
        message = self._account.new_message(resource=self._mailbox_address)
        message.to.add(list(recipients))        # one message, all recipients in To (D-239)
        message.subject = subject
        message.body = body
        message.body_type = "Text"               # default is "HTML"
        result = message.send(save_to_sent_folder=False)
    except Exception:                            # HTTPError (default Account) and anything else
        return False
    return result is True                        # False, RuntimeError instance, None -> failure
```
Measured payload for that call: `{'message': {... 'body': {'contentType': 'Text', 'content': 'b'}, ... 'toRecipients': [...]}, 'saveToSentItems': False}` and POST path `/v1.0/users/<mailbox>/sendMail` with no `from` key. O365 logs 4xx at `log.error` including the URL (mailbox address), so `_suppress_provider_logging()` is mandatory in the notifier, as in `GraphMailbox` [VERIFIED: graph.py lines 68-74, 113].

### Pattern 4: Trust decision as a small total function
Inputs: parsed record or `None`/`INVALID`, `MONITOR_*` mapping, config. Output: one of `FRESH(record)`, `STALE(last_success or None)`, `UNKNOWN_RESULT`. Rules from D-240..D-243, in order:
1. `MONITOR_SERVICE_RESULT` absent or outside the closed set -> `UNKNOWN_RESULT` (generic "result unknown" email, journal pointer, no record content).
2. Record missing/unreadable/over-size/not exact key set/unknown `schema_version`/any value failing re-validation -> `STALE(None)`.
3. `record.invocation_id` is `None` or `!= MONITOR_INVOCATION_ID` -> `STALE(record.last_success if record fully valid)`.
4. Else `FRESH`.
"Fully valid" must be one pass over the whole document: partial trust is the failure the oracle must forbid.

### Pattern 5: De-dup state and decision
`<state>/notify-state.json`, schema `{"schema_version":1,"fingerprint":"<64 hex>","sent_at":"<UTC ts>"}`, mode 0640, written with the same atomic idiom as `standing.json` [VERIFIED: scheduled_state.py `_write_json_atomic`, `STANDING_MODE = 0o640`]. Decision `send` when any of: no readable state (including an error: NOTIF-03), fingerprint differs, record `last_success` > `sent_at` (D-248), `now - sent_at >= interval`; else suppress. Only a confirmed send writes the file (D-249).

### Pattern 6: Acceptance probes return raw status
Build the account with `raise_http_errors=False` so `con.get/post` return the `Response`; assert on `status_code` only and write only integers to the record. Probes: `GET users/{mbx}/mailFolders/inbox/messages?$top=1&$select=id` and `POST users/{mbx}/sendMail` with a fixed body and `saveToSentItems:false`, for `automations@` and the run-time "other mailbox" [probe approach verified against a local fake server this session; real Graph status is the live run's job].

### Anti-Patterns to Avoid
- **Reading `Message.send()`'s return as truthy/falsy:** use `is True`; the SDK returns a `RuntimeError` instance (truthy) in one branch.
- **Filtering intermediate triggers inside the notifier** (counting attempts, querying `systemctl show`): racy and unnecessary with `RestartMode=direct`.
- **Putting `[notify]` active in the committed `vicmap.toml`:** the module takes `repositoryDefaults` from that file, so every host would render placeholder recipients and `settings-merge` would change. Keep it a commented block and render `settings.notify` only when `notify.enable` (see Pitfall 7).
- **Emitting `MONITOR_UNIT`, exit status text or any env value raw:** every value is re-validated against a closed set or a fixed pattern, then rendered through a template.
- **Rendering the standing section as a reason to email:** the decision uses failures only (D-194).

## Don't Hand-Roll

| Problem | Don't Build | Use Instead | Why |
|---------|-------------|-------------|-----|
| "Fire once after N retries" | Attempt counting in the notifier, a counter file, or `systemctl show` polling | `RestartMode=direct` + `StartLimitBurst` | Measured: one trigger; the counter approach races the state change |
| Timeout exclusion from retry | Custom watchdog or a wrapper that rewrites exit codes | `RestartPreventExitStatus=143 SIGKILL` | Measured: one `timeout` notification, no retry |
| Atomic state file | New write helper | `scheduled_state._write_json_atomic` (promote to a public name) | Already fsyncs file and directory, unlinks the temp on any failure |
| Closed-set validation | Ad-hoc regexes | `evidence._require_closed`, `_sorted_unique`, `_require_utc_timestamp`, `_require_report_directory`, `_require_order_id` | One contract; the email may only re-render what re-validates here |
| Graph auth and client | New `requests`/MSAL code | The `GraphMailbox` credential/`account_factory`/`MemoryTokenBackend` pattern | Proven fake-injection seam (`tests/test_graph.py`) |
| Per-code operator text | Ad-hoc strings in the renderer | One `HINTS` table keyed by closed code + one `GENERIC_HINT` | Phases 14/15 add codes; the fallback test pins safe rendering |
| Retry window arithmetic at eval time | Parsing "4h"/"30min" in Nix | `systemd-analyze timespan` in the existing `scheduleCheck` derivation | systemd's own parser is the only definition (D-223 precedent) |

**Key insight:** every guarantee here (once, never loop, never leak) is either a systemd directive proven by a VM test or a pure function proven by an oracle. Hand-rolled state around either is where the bugs are.

## Runtime State Inventory

Not a rename or migration phase. One adjacent runtime-state item matters and is recorded explicitly:

| Category | Items Found | Action Required |
|----------|-------------|------------------|
| Stored data | Existing `last-run.json` on the work server lacks `invocation_id` | Code edit: the reader (and `read_last_success`) must accept the legacy 11-key set, or the first post-upgrade failing run writes `last_success: null` |
| Live service config | Exchange RBAC assignment and management scope on `automations@` (D-250: already in place) | None here; the live acceptance run records it |
| OS-registered state | The timer and unit already exist (Phase 12); this phase adds one unit and changes the service directives | `nixos-rebuild switch`; unit is `restartIfChanged = false` so a running cycle is untouched |
| Secrets/env vars | Same five names; notify uses the same three O365 names from the same source | None |
| Build artifacts | None | None |

## Common Pitfalls

### Pitfall 1: `OnFailure=` fires on every attempt (oneshot + `Restart=on-failure`)
**What goes wrong:** Three failing attempts produced four notifications (3 failures + `start-limit-hit`), contradicting D-244's premise.
**Why it happens:** A oneshot's failed start job puts the unit through `failed` before `auto-restart`.
**How to avoid:** `RestartMode=direct` (systemd >= 254). Measured: exactly one notification after the third attempt. Keep `Type=oneshot`.
**Warning signs:** More than one `vicmap-database-notify` start per failing night in the journal. The VM test must count starts.

### Pitfall 2: Start-limit window shorter than the chain: retries never exhaust
**What goes wrong:** With `StartLimitIntervalSec=5`, `RestartSec=3`, burst 3, the unit restarted 5 times in 14 s and never notified.
**Why it happens:** The refused (burst+1)th start only occurs if all earlier starts are still inside the window when that request arrives.
**How to avoid:** window > `(retries+1) * (TimeoutStartSec + RestartSec)` (default `3 * (4h + 30min) = 13.5h`) and window < the timer period (the next night's start must not count the previous chain; default window `16h` fits a 24 h period). Enforce the lower bound in the build-time check; document the upper bound.
**Warning signs:** `NRestarts` growing without `Result=start-limit-hit`.

### Pitfall 3: After exhaustion `MONITOR_SERVICE_RESULT` is `start-limit-hit`
**What goes wrong:** The original cause (`exit-code`, `signal`) is gone from the result; only `MONITOR_EXIT_CODE`/`MONITOR_EXIT_STATUS` (last attempt) remain (measured: `start-limit-hit`, `exited`, `1`).
**How to avoid:** Put `start-limit-hit` in the closed result set; the D-242 line renders `systemd: start-limit-hit, status 1`; the fingerprint's "result class" is the validated literal (for a fresh record the codes carry the real cause). Closed set from systemd.exec Table 7: `success protocol timeout exit-code signal core-dump watchdog exec-condition oom-kill start-limit-hit resources` (plus source-level `skip-condition`, [ASSUMED] not in the man table).

### Pitfall 4: Email arrives `RestartSec` after the last failure
The start-limit refusal happens when the restart job fires, so with the default 30 min the operator is mailed about 30 min after the third failure (measured: refusal at failure + `RestartSec`). Expected, not a bug; state it in the module option description.

### Pitfall 5: A hung process that ignores SIGTERM is retried
Measured: with only `RestartPreventExitStatus=143` a `SIGKILL`-ed timeout was retried three times (12 h of hang in the real unit). Include `SIGKILL`. Side effect: a main-process OOM kill (`SIGKILL`) is also not retried and notifies immediately; D-245 only requires timeouts excluded, so this is a small, deliberate widening to flag in the plan.

### Pitfall 6: `read_last_success` returns `None` for old files
It requires `set(document) == LAST_RUN_KEYS` [VERIFIED: scheduled_state.py `read_last_success`, shown in the read of lines 56-71 and the module text]. Adding `invocation_id` to `LAST_RUN_KEYS` strands every Phase 11/12 file. Define the 11-key legacy set and accept either set in both readers; `write_last_run` writes only the new set.

### Pitfall 7: `[notify]` in `vicmap.toml` and `settings-merge`
`repositoryDefaults` is `builtins.fromTOML (builtins.readFile ../vicmap.toml)` [VERIFIED: module.nix line 24], and `settings-merge` compares the default TOML to the repository TOML. Enabling notify in `baseFixture` would add a `notify` table and break that comparison. Use a separate `notifyFixture` for the new checks and run the real `load_notify_config` over its rendered TOML in `toml-loaders`.

### Pitfall 8: Start limit also governs hand starts
`StartLimitBurst` counts every start, including `systemctl start` by the operator and the existing VM test (it starts the unit 4+ times). Burst 3 would refuse the fourth. When `retries = 0` set no `StartLimit*` (systemd defaults); the existing `vm` test then needs no change. The new `vm-notify` test uses `retries = 2` and `retryDelay = "2s"` and `reset-failed` between scenarios. Note also `systemctl start` now blocks for the whole retry chain (measured 6.6 s with `RestartSec=2`), and returns non-zero at the end.

### Pitfall 9: ReasonCode count is pinned in ~10 places
`tests/test_evidence.py` asserts `95 == len(list(evidence.ReasonCode))` at multiple sites and `set(ReasonCode) == set(_FAILURE_POLICY)` [VERIFIED: grep output this session]. Prefer new, separate closed sets for the notifier's own log line (an outcome set and a small failure-code set, disjoint from `ReasonCode` as `_SCHEDULED_FAILURE_CODES` is) and one new `SuccessEvent.notify_finished`, rather than new `ReasonCode` members. Reuse `config_invalid` and `graph_auth_failed` where they fit.

### Pitfall 10: Order IDs are looser in `evidence` than in reality
`evidence._ORDER_ID` is `[A-Za-z0-9]+` (any length) [VERIFIED: evidence.py line 20], but real IDs are `[A-Z0-9]{6}` [VERIFIED: subjects.py line 37 `_ORDER_ID_PATTERN = "[A-Z0-9]{6}"`]. An unbounded alphanumeric field is a channel a secret could occupy and still validate. The notifier applies the stricter 6-char pattern on top of `_require_order_id` and fails closed (generic email) on a mismatch; it also caps list lengths (e.g. 50 IDs, then a count).

### Pitfall 11: Entra consent and RBAC are a union
If any tenant-wide Mail.Read/Mail.Send consent still exists on the new registration, the 403 probes fail even though RBAC is correct, and the doc says the grants are additive. A failing 403 probe means "check Entra consent first", not "RBAC broken". [CITED: learn.microsoft.com/en-gb/graph/auth-limit-mailbox-access, FAQ "Why does my application still have access..."]

### Pitfall 12: RBAC cache
Changes take 30 min to 2 h to propagate; an active app's cache can last up to 2 h. Re-run the acceptance test rather than diagnosing early. [CITED: same page, "Limitations"]

### Pitfall 13: The guard test must not match itself
`o365_app_credentials` appears in `.planning/` only today [VERIFIED: `grep -rIl` this session, no hit outside `.planning/`]. The guard test's own source will contain the needle, so build it by concatenation or exclude its own path, and walk with `os.walk` (not `git ls-files`: the Nix build sandbox has no `.git`).

## Code Examples

### Fingerprint (D-246)
```python
# Source: stdlib; shape per D-246.
def fingerprint(failure_codes, failed_order_ids, result_class) -> str:
    material = json.dumps(
        {"codes": sorted(set(failure_codes)),
         "orders": sorted(set(failed_order_ids)),
         "result": result_class},
        sort_keys=True, separators=(",", ":"),
    )
    return hashlib.sha256(material.encode("ascii")).hexdigest()
# stale record: failure_codes=(), failed_order_ids=() so only result_class contributes.
```

### Stamp the invocation ID (D-240)
```python
# In run_cycle (environ is already a parameter) -> build_last_run(..., invocation_id=...)
_INVOCATION = re.compile(r"[0-9a-f]{32}")   # observed shape: 32 lowercase hex chars (probe output)
raw = environ.get("INVOCATION_ID")
invocation_id = raw if isinstance(raw, str) and _INVOCATION.fullmatch(raw) else None
```
`$INVOCATION_ID` is set for every service unit and `$MONITOR_INVOCATION_ID` is the failed unit's invocation ID [CITED: systemd.exec(5), $MONITOR_* section, quoted in the man page read this session]. Across auto-restarts every attempt gets a new `INVOCATION_ID` and `MONITOR_INVOCATION_ID` equals the **last** attempt's (measured: attempts `361bcb29...`, `bf2f8555...`, `2ff7ad33...`; notifier saw `MONITOR_INVOCATION_ID=2ff7ad33...`). `last-run.json` is replaced by each attempt, so the final record matches the final attempt, and a final attempt killed before writing leaves attempt 2's ID in the file: correctly stale.

### Acceptance probe (status codes only)
```python
# Source: O365 2.1.0 Connection (raise_http_errors) read this session.
account = Account((client_id, secret), auth_flow_type="credentials", tenant_id=tenant,
                  token_backend=MemoryTokenBackend(), raise_http_errors=False)
account.authenticate(requested_scopes=["https://graph.microsoft.com/.default"])
base = account.protocol.service_url                       # https://graph.microsoft.com/v1.0/
read = account.con.get(f"{base}users/{mailbox}/mailFolders/inbox/messages?$top=1&$select=id")
send = account.con.post(f"{base}users/{mailbox}/sendMail",
                        data={"message": {...fixed text, one recipient...}, "saveToSentItems": False})
record = {"read_as_automations": read.status_code, ...}   # integers only; mailbox names redacted
```

## State of the Art

| Old Approach | Current Approach | When Changed | Impact |
|--------------|------------------|--------------|--------|
| Application Access Policies | RBAC for Applications in Exchange Online | Microsoft: "replaces Application Access Policies" | Scoping is a management scope + role assignment, not an Entra policy |
| `OnFailure=` after restarts (assumed) | `RestartMode=direct` to suppress intermediate `OnFailure=` | systemd 254 | The only way to get one trigger on a oneshot |
| Bare `$EXIT_STATUS` in a unit | `MONITOR_*` for `OnFailure=` handlers | systemd 251 | Notify unit can see result, exit, invocation ID without querying the manager |

**Deprecated/outdated:** the CONTEXT claim that `Message.send()` "returns `False` on 4xx/5xx instead of raising" holds only with `raise_http_errors=False`; the project's `Account` construction (copied from `GraphMailbox`) raises.

## Assumptions Log

| # | Claim | Section | Risk if Wrong |
|---|-------|---------|---------------|
| A1 | Graph returns HTTP 403 for read/send on a mailbox outside the RBAC scope (Microsoft's page does not state the status; only a community thread reports 403) | Acceptance, Pitfall 11 | The acceptance record shows another code (e.g. 404); criterion text says 403, so the test would fail and need a documented decision |
| A2 | `RestartMode=direct` behaves on 261.1 as measured on 260.5 | Pattern 1 | VM test (mandatory) would catch it; fallback is notifier-side filtering on `start-limit-hit` |
| A3 | A manual `systemctl stop` of a running cycle (run exits 143) sends one email | Pitfalls | Minor extra email; confirm in the VM or accept |
| A4 | `skip-condition` is a possible `MONITOR_SERVICE_RESULT` (in source, absent from the man table) | Pitfall 3 | If the closed set omits it, that result renders as "unknown result" generic email; harmless |
| A5 | urllib3 `Retry` does not re-POST on a 5xx (default allowed methods exclude POST), so no duplicate send from SDK retries | GraphMailer | A duplicate email on a flaky 5xx; pass `request_retries=0` to remove the doubt |
| A6 | Real order IDs are always `[A-Z0-9]{6}` | Pitfall 10 | A legitimately different ID would be rejected and the email would degrade to generic; the fail direction is safe |
| A7 | Default `retryWindow = 16h` and `retryDelay = 30min` suit the operator's 24 h timer | Pitfall 2 | Window too small silently disables notification; the build-time check guards the lower bound |
| A8 | `RestartPreventExitStatus=SIGKILL` (also no retry for main-process OOM) is acceptable | Pitfall 5 | OOM of the main process notifies at once instead of retrying; flagged for the planner/user |

## Open Questions

1. **Is also excluding `SIGKILL` from retries acceptable?**
   - What we know: needed so a hung process killed after `TimeoutStopSec` is not retried (measured); it also covers main-process OOM kills.
   - What's unclear: whether the operator wants OOM retried.
   - Recommendation: include `SIGKILL`; record as a plan decision (A8).
2. **Upper bound for the retry window.**
   - What we know: must be below the timer period or the next night's start can be refused.
   - What's unclear: whether to compute the minimum gap from `systemd-analyze calendar --iterations`.
   - Recommendation: enforce the lower bound at build time; document the upper bound; compute it only if cheap.
3. **Where the acceptance record is written.**
   - Recommendation: a path from an env var, defaulting under `.planning/phases/13-scoped-credential-and-failure-email/`, status codes and placeholders only.
4. **`notify.enable` default.** Recommendation: `false` with an assertion requiring non-empty valid recipients when true, so existing hosts keep evaluating.

## Environment Availability

| Dependency | Required By | Available | Version | Fallback |
|------------|------------|-----------|---------|----------|
| systemd (user manager, probes) | Measuring restart semantics | yes | 260.5 | -- |
| Nix + flakes | checks, VM test | yes | 2.35.6 | -- |
| `/dev/kvm` | `nix build .#checks.x86_64-linux.vm*` | yes | -- | TCG (very slow) |
| Python | tests | yes | 3.14.7 | -- |
| O365 SDK | `GraphMailer` | yes | 2.1.0 | -- |
| Live Graph + opnix creds | D-251 acceptance run | operator-side (dev shell `opnix env`) | -- | Test skips; plan needs a `checkpoint:human-verify` for the live run |
| Exchange RBAC propagation | live run | in place per D-250 | -- | Re-run later; 30 min to 2 h after any change |

**Missing dependencies with no fallback:** none for coding; the live acceptance run needs the operator's credentials, run-time "other mailbox" and recipient.

## Validation Architecture

### Test Framework
| Property | Value |
|----------|-------|
| Framework | `unittest` (stdlib); Nix checks and `runNixOSTest` for module/VM |
| Config file | none (modules under `tests/`) |
| Quick run command | `python -m unittest tests.test_notify tests.test_scheduled_state tests.test_run_scheduled tests.test_scheduled_contract tests.test_scheduled_config` |
| Full suite command | `python -m unittest tests.test_run_scheduled tests.test_scheduled tests.test_scheduled_state tests.test_runlock tests.test_scheduled_contract tests.test_scheduled_classify_differential tests.test_scheduled_standing_differential tests.test_scheduled_config tests.test_notify tests.test_notify_differential tests.test_credential_guard tests.test_graph` plus `git add nix/module.nix nix/checks.nix nix/vm-test.nix && nix build .#checks.x86_64-linux.vm --no-link -L` (and the new `vm-notify`) plus `python -m unittest tests.test_packaged_smoke` |

Measured baselines this session: `tests.test_scheduled_state tests.test_scheduled_contract tests.test_scheduled_config tests.test_graph` = 120 tests, 0.8 s; the two existing differential files = 47 tests, 10.5 s.

### Phase Requirements -> Test Map
| Req ID | Behavior | Test Type | Automated Command | File Exists? |
|--------|----------|-----------|-------------------|-------------|
| CRED-02 | 202/403 four probes, status codes only | live (skipped unless enabled) | `VICMAP_ACCEPTANCE=1 python -m unittest tests.test_acceptance_live` | Wave 0 |
| CRED-02 | Old credential name absent from `nix/`, `flake.nix`, `*.py`, `tests/` | unit | `python -m unittest tests.test_credential_guard` | Wave 0 |
| CRED-02 | All three O365 references name `vicmap_database_365_credentials` | nix check | `nix build .#checks.x86_64-linux.<opnix-contract> --no-link` (extend, `checks.nix` line ~865) | extend |
| OPS-05 | Fresh/stale/missing/unknown/absent-MONITOR decision table | unit | `python -m unittest tests.test_notify` | Wave 0 |
| OPS-05 | `last-run.json` carries `invocation_id`; legacy files still read | unit | `python -m unittest tests.test_scheduled_state tests.test_run_scheduled` | extend |
| OPS-05 | Failure triggers notify once; success sends nothing | VM | `nix build .#checks.x86_64-linux.vm-notify --no-link -L` | Wave 0 |
| NOTIF-01 | No planted secret/host/path/URL/sender/subject/message ID/journal text in subject or body | differential/fuzz + mutants | `python -m unittest tests.test_notify_differential` | Wave 0 |
| NOTIF-01 | Unknown future code renders the generic hint | unit | `python -m unittest tests.test_notify.HintFallbackTest` | Wave 0 |
| NOTIF-02 | `saveToSentItems` false, one message, Text body, failure on raise/False/non-True | unit (fake account) | `python -m unittest tests.test_notify.GraphMailerTest` | Wave 0 |
| NOTIF-02 | Mailbox rejected as recipient (module eval and loader); notify unit has no `OnFailure=`; failed send leaves job status | nix check + VM | `nix build .#checks.x86_64-linux.<module-checks>`; `vm-notify` | extend / Wave 0 |
| NOTIF-03 | De-dup decision and de-dup-error-still-sends | differential oracle + unit | `python -m unittest tests.test_notify_differential tests.test_notify` | Wave 0 |
| MOD-06 | Exactly one notify after exhaustion; timeout not retried and notifies once; window arithmetic rejected when too small | VM + nix check | `nix build .#checks.x86_64-linux.vm-notify --no-link -L` | Wave 0 |

### Sampling Rate
- **Per task commit:** the quick command above (a few seconds).
- **Per wave merge:** full Python suite, plus `nix build .#checks.x86_64-linux.vm --no-link -L` when `nix/` changed (stage first: `git add nix/module.nix nix/checks.nix nix/vm-test.nix`).
- **Phase gate:** everything green, `vm-notify` green, `python -m unittest tests.test_packaged_smoke` green, live acceptance record present, before `/gsd-verify-work`.

### Wave 0 Gaps
- [ ] `tests/test_notify.py`, `tests/test_notify_differential.py`, `tests/test_credential_guard.py`, `tests/test_acceptance_live.py`
- [ ] `vm-notify` in `nix/vm-test.nix` exported through `nix/checks.nix`
- [ ] Update pins: `LAST_RUN_KEYS`/`STEP`-related tests in `tests/test_scheduled_state.py`, `tests/test_scheduled_contract.py`; `CLI_SCRIPTS` in `tests/test_packaged_smoke.py` and `clis` in `flake.nix`; `_OPTIONAL_SECTIONS` expectations in `tests/test_scheduled_config.py`

### Oracle design for NOTIF-01 (independent of the renderer)
Follow `tests/test_scheduled_standing_differential.py`: its own literal tables, its own representation, an `ImportIndependenceTest` that parses the file's source with `ast` and forbids importing renderer internals, seeded RNG (`SEED`), a history count, disagreement accounting that must be 0, and every helper taking the callable under test so mutants run through the same cases.
1. **Scenario generator** builds structured inputs: a `last-run.json` document, `MONITOR_*` env, config, state file. For every field it can draw a *valid* value, a *boundary* value, or a *poisoned* value: sentinel tokens (`SENT-SECRET-xxxx`, `https://host.invalid/p?q`, `/var/lib/x/y`, `user@evil.invalid`, `Re: DataShare Order ...`, `AAMkAD...` message IDs, `Dec 14 02:00:01 host python[123]: ...`), plus structural faults (extra/missing/renamed keys, wrong types, huge ints, non-ASCII, NUL, CR/LF, duplicate keys, unknown version, oversize file).
2. **Properties**: (P1) no sentinel substring in subject or body; (P2) every body line matches one of a short list of line grammars written in the oracle from the decisions (not imported); (P3) output is printable ASCII only and bounded; (P4) with fully valid input, the facts extracted from the body (codes, IDs, dates) equal the oracle's own expected set, in the right sections; (P5) any invalid field or stale invocation ID yields the generic body and none of the stale record's codes or IDs; (P6) standing actions never appear in the failures section and never change `decide_send`.
3. **Mutants** (each must be killed, as in Phases 9-11): include raw `MONITOR_UNIT`; pass an unvalidated code through; skip the invocation-ID comparison; trust a partially valid record; render the report directory; render a path-like order ID (regex loosened); remove the generic hint fallback; include a standing code in the fingerprint; compare `>` instead of `>=` at the interval boundary.
4. **De-dup oracle** (integer microseconds, no `datetime` of the module under test): decision table over (state present/absent/unreadable, fingerprint equal/different, `last_success` vs `sent_at` strict inequality, elapsed vs interval at the exact boundary), plus "state error still sends".
Report measured counts (cases, mutants killed) in the plan summary, per the project's measure-first practice.

## Security Domain

### Applicable ASVS Categories

| ASVS Category | Applies | Standard Control |
|---------------|---------|-----------------|
| V2 Authentication | yes | Client-credentials flow with the scoped registration; secrets only via `EnvironmentFile`/`LoadCredential`, never argv or store (CRED-01) |
| V3 Session Management | no | No sessions; token held in `MemoryTokenBackend` only |
| V4 Access Control | yes | Exchange RBAC for Applications scope on one mailbox (tenant); live 403 proof; no Entra consent |
| V5 Input Validation | yes | Re-validate every field with `evidence._require_*` plus stricter notifier patterns; strict recipient regex and bounded count; label pattern `^[a-z0-9-]{1,32}$` |
| V6 Cryptography | partial | `hashlib.sha256` for the fingerprint (not a secret); TLS handled by `requests`/MSAL; never hand-roll |
| V7 Error Handling and Logging | yes | Closed-vocabulary journal lines only; `_suppress_provider_logging()` so O365 URLs and mailbox addresses never reach the journal |
| V8 Data Protection | yes | Off-host email channel carries only closed content; ASCII-only, bounded body |
| V9 Communication | yes | HTTPS to Graph and the token endpoint only; `RestrictAddressFamilies` unchanged |

### Known Threat Patterns for this stack

| Pattern | STRIDE | Standard Mitigation |
|---------|--------|---------------------|
| Secret/host/path/URL/journal text exfiltration through the email | Information disclosure | Template-only rendering from re-validated closed sets; fuzz oracle with planted sentinels and mutants |
| Poisoned `last-run.json` or state file (stale or forged) | Tampering | Exact key-set and type validation, fail closed to generic email; invocation-ID binding; state in a 0750 directory owned by the service user |
| Notification loop or masking of the job failure | Denial of service / Repudiation | Notify unit has no `OnFailure=`, `saveToSentItems=false`, recipient cannot be `automations@` (module and loader), notify exit status never changes the service's |
| Mail bomb via repeated triggers | Denial of service | `RestartMode=direct` (one trigger per exhausted chain) + fingerprint de-dup + 3-day interval |
| Credential broader than intended (consent union) | Elevation of privilege | Live 403 probes; operator checks no Entra consent; guard test for the old reference |
| Header/recipient injection | Tampering | Graph JSON API (no raw headers); strict address regex, no display names, bounded count |
| Silent never-notify (window too small, send failure swallowed) | Repudiation | Build-time window check; failed send exits non-zero and leaves state so the next failure retries |

## Sources

### Primary (HIGH confidence)
- Local measurement this session: systemd 260.5 user-manager probes (restart/OnFailure/timeout/window) and a local fake-HTTP probe of O365 2.1.0 `Message.send`; scratch scripts under the session scratchpad.
- `man systemd.service` (Restart table, `RestartMode=`, `RestartPreventExitStatus=`) and `man systemd.exec` (`$MONITOR_*`, Table 7 result values), read this session.
- In-repo files read this session: `vicmap_acquire/scheduled_state.py`, `graph.py`, `evidence.py` (lines 18-33, 793-836), `config.py` (line 57), `subjects.py` (line 37), `nix/module.nix`, `nix/vm-test.nix`, O365 `message.py`/`connection.py` source.
- nixpkgs pin `0ae2bc1419c3f345984c2629e72e7a631820fa4d` (`systemd.version` = 261.1; `nixos/lib/systemd-unit-options.nix`).

### Secondary (MEDIUM confidence)
- https://learn.microsoft.com/en-gb/graph/auth-limit-mailbox-access - role names (`Application Mail.Read`, `Application Mail.Send`), `Test-ServicePrincipalAuthorization`, 30 min to 2 h cache, Entra/RBAC union.

### Tertiary (LOW confidence)
- Community report that out-of-scope mailboxes return 403 (Microsoft Tech Community thread surfaced by search); no official statement of the status code for `sendMail`.

## Metadata

**Confidence breakdown:**
- Standard stack: HIGH - nothing new; versions measured.
- Architecture: HIGH - the central systemd behaviour was measured, with 261.1 to be re-proved by the VM test.
- Pitfalls: HIGH for systemd/O365 (measured), MEDIUM for Exchange status codes.

**Research date:** 2026-12-14
**Valid until:** 2027-01-13 (systemd and O365 are stable; re-check if the nixpkgs pin or O365 version moves)
