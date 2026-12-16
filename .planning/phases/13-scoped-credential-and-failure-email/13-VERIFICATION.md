---
phase: 13-scoped-credential-and-failure-email
verified: 2026-12-16T08:00:00Z
status: passed
score: 5/5 roadmap success criteria verified (plus all plan-level truths)
covered_files:
  - .planning/phases/13-scoped-credential-and-failure-email/13-01-PLAN.md
  - .planning/phases/13-scoped-credential-and-failure-email/13-01-SUMMARY.md
  - .planning/phases/13-scoped-credential-and-failure-email/13-02-PLAN.md
  - .planning/phases/13-scoped-credential-and-failure-email/13-02-SUMMARY.md
  - .planning/phases/13-scoped-credential-and-failure-email/13-03-PLAN.md
  - .planning/phases/13-scoped-credential-and-failure-email/13-03-SUMMARY.md
  - .planning/phases/13-scoped-credential-and-failure-email/13-04-PLAN.md
  - .planning/phases/13-scoped-credential-and-failure-email/13-04-SUMMARY.md
  - .planning/phases/13-scoped-credential-and-failure-email/13-05-PLAN.md
  - .planning/phases/13-scoped-credential-and-failure-email/13-05-SUMMARY.md
  - .planning/phases/13-scoped-credential-and-failure-email/13-06-PLAN.md
  - .planning/phases/13-scoped-credential-and-failure-email/13-06-SUMMARY.md
  - .planning/phases/13-scoped-credential-and-failure-email/13-ACCEPTANCE.json
  - flake.nix
  - nix/checks.nix
  - nix/module.nix
  - nix/secrets.nix
  - nix/vm-test.nix
  - notify_failure.py
  - tests/test_acceptance_live.py
  - tests/test_credential_guard.py
  - tests/test_notify.py
  - tests/test_notify_differential.py
  - vicmap_acquire/config.py
  - vicmap_acquire/evidence.py
  - vicmap_acquire/notify.py
  - vicmap_acquire/scheduled.py
  - vicmap_acquire/scheduled_state.py
covered_digest: "v4:sha256:69b4776c6acb83a32183d7e9ac455c1b89431addf047e9d9fc7cd9454d89be90"
behavior_unverified: 0
overrides_applied: 0
re_verification: null
advisory:
  - finding: "WR-02: the notifier loads the whole vicmap.toml through load_config, so a config fault in an unrelated section yields notify_config_invalid and no email"
    category: architectural
    reason: "Review finding, open. Narrow gap on the one failure class (broken config) the email cannot report; the plan's own truth pins notify_config_invalid exit 1, so it matches the plan, not a regression. Triage recommended."
    evidence_status: "13-REVIEW.md, reproduced by reading vicmap_acquire/config.py load_notify_config"
  - finding: "WR-01: retryWindow upper bound is not enforced; shipped retriesFixture uses a 1d window"
    category: other
    reason: "Review finding, open. Operational hazard (a next-night start can be refused as start-limit-hit); defaults (16h window) are safe. The lower bound the plan promised is enforced and tested at microsecond precision."
    evidence_status: "13-REVIEW.md"
  - finding: "WR-03 / WR-04: hint check cannot detect spaced CLI names; recipient pattern accepts some addresses Graph rejects"
    category: other
    reason: "Review findings, open. Quality gaps in test strength and input strictness, not a failed must-have."
    evidence_status: "13-REVIEW.md"
---

# Phase 13: Scoped Credential and Failure Email Verification Report

**Phase Goal:** When a scheduled run fails, the operator receives exactly one safe, closed-vocabulary email sent from `automations@` through a project-owned app registration whose mail access is scoped to that one mailbox.
**Verified:** 2026-12-16
**Status:** passed
**Re-verification:** No, initial verification

Evidence was gathered from the code at HEAD (61b975a; no implementation file has changed since 4abe850), not from the SUMMARY files. The worktree was clean.

## Goal Achievement

### Observable Truths (ROADMAP success criteria, the contract)

| # | Truth | Status | Evidence |
|---|-------|--------|----------|
| 1 | Live acceptance: read and send as `automations@` succeed, as another mailbox are refused (403); no Entra Mail.* consent; old tenant-wide credential unused | VERIFIED | `13-ACCEPTANCE.json` holds 200 / 202 / 403 / 403 and `notifier_send: sent`, no address, ID or URL (grep for `@` returns nothing). `13-LIVE-VERIFICATION.md` AC-1..AC-8 all PASS, 2026-12-16, operator-attested for the no-consent check and the Sent Items check. `tests/test_credential_guard.py` passed in my run (7 tests). `nix/secrets.nix` points all three O365 entries at `vicmap_database_365_credentials`; `flake.nix` and `nix/module.nix` both build from that file. I made no live Graph call; the live rows rest on the committed record and the operator's confirmations, which is the evidence design the plan specified. |
| 2 | A failing run, including timeout/OOM/kill, makes a separate `OnFailure=` unit send one plain-text email from `automations@` to `notify.recipients`; success sends nothing | VERIFIED | `nix/module.nix:853` `onFailure = optional notify.enable "vicmap-database-notify.service"`; the notify unit (`:894-908`) is a oneshot using the packaged `vicmap-notify-failure`. `GraphMailer` (`notify.py:680-748`) sends from `new_message(resource=mailbox)`, `body_type = "Text"`, all recipients in To. `vm-notify` flake check built green: timeout exit 143 and SIGKILL-ignoring hang each give one notification, success starts none. |
| 3 | Body built only from re-validated closed-vocabulary codes, validated order IDs, counts, report directory name, last-success time and fixed pointers; no secrets, hosts, paths, URLs, senders, subjects, message IDs, journal text; proven by an independent differential/fuzz oracle | VERIFIED | `read_monitor` reads four MONITOR_* values only, each re-validated (MONITOR_UNIT never read); `assess` rejects any record with a non-strict order ID wholesale. `tests/test_notify_differential.py` ran: 865 fresh scenarios 0 disagreements, redaction 2500 scenarios / 3387 planted mutations / 0 leaks, stale-never-leaks 1635 scenarios 0 leaks, grammar 2500 scenarios 0 violations; 8 compose and 5 de-dup mutants killed; an `ast` ImportIndependenceTest enforces oracle independence. |
| 4 | No loop or masking: `saveToSentItems=false`, module rejects `automations@` as recipient, notify unit has no `OnFailure=`, failed send logged without changing job status; same-fingerprint repeat suppressed until the re-notify interval, de-dup errors still send | VERIFIED | `send(save_to_sent_folder=False)` and `result is True` at `notify.py:745-748`. Module assertion rejects the `settings.mailbox.address` as recipient in any case (`module.nix:616`, pinned in `module-assertions`, built green). Notify unit has no onFailure/Restart/wantedBy (`:894-908`). `notify_failure.main` wraps the de-dup path in `try/except -> send` and writes `notify-state.json` only after a confirmed send. `decide_send` implements the interval with `>=` and a fail-open future-dated state; microsecond boundaries are covered by the differential de-dup oracle (agrees on the enumerated table and seeded fuzz). VM check shows `notify_send_failed`, exit 1, job still `start-limit-hit`, no state file, notify unit OnFailure empty. |
| 5 | After bounded retries (`Restart=on-failure` plus start limit) are exhausted, the notification still fires once, proven by a VM test | VERIFIED | `module.nix:853-886`: `Restart=on-failure`, `RestartMode=direct`, `StartLimitBurst=retries+1`, `StartLimitIntervalSec=retryWindow`, `RestartPreventExitStatus=143 SIGTERM SIGKILL`. `nix/vm-test.nix` `vm-notify` asserts three `run_finished` lines, `Result == start-limit-hit`, one notify start with `record_state fresh`. `nix build .#checks.x86_64-linux.vm-notify` (with `vm`, `vm-opnix`, `module-eval`, `module-assertions`, `unit-verify`, `toml-loaders`, `opnix-contract`, `calendar`) completed with no failure. |

**Score:** 5/5 roadmap truths verified; the plan-level truths (invocation-bound record, strict `parse_last_run`, de-dup state semantics, `[notify]` loader, retry-window check, guard test) are each exercised by passing tests (see below). 0 present-but-behavior-unverified.

Behavior-dependent truths (cancellation, retry-then-notify, de-dup state transitions, send-failure handling) each have a behavioral test: the VM checks for retry/timeout/SIGKILL/success ordering and `tests.test_notify` + the differential suite for de-dup and send-result handling.

### Required Artifacts

| Artifact | Expected | Status | Details |
|----------|----------|--------|---------|
| `vicmap_acquire/notify.py` (748 lines) | compose/assess/render/fingerprint/GraphMailer/de-dup | VERIFIED | Substantive, wired from `notify_failure.py`, data flows from `last-run.json`, MONITOR_* and state file |
| `notify_failure.py` | `main(...)` CLI | VERIFIED | Packaged in `flake.nix` (`"notify_failure"`), exercised under env -i by `test_packaged_smoke` |
| `vicmap_acquire/scheduled_state.py` | `invocation_id`, strict `parse_last_run` | VERIFIED | Covered by `test_scheduled_state`, `test_run_scheduled` (passed) |
| `vicmap_acquire/config.py` | `NotifyConfig`, `load_notify_config` | VERIFIED | Wired from `notify_failure.py`; `toml-loaders` check passed on the rendered TOML |
| `nix/module.nix` | retries, notify options, assertions, notify unit, `retryWindowCheck` | VERIFIED | Lines 853-908 and assertions 594-630 read directly |
| `nix/vm-test.nix`, `nix/checks.nix` | `vm-notify`, fixtures | VERIFIED | Built green |
| `tests/test_notify_differential.py` | independent oracle and mutants | VERIFIED | Ran, 0 disagreements |
| `tests/test_credential_guard.py`, `tests/test_acceptance_live.py` | guard and live probe (skips by design) | VERIFIED | Passed / skipped (1) |
| `13-LIVE-VERIFICATION.md`, `13-ACCEPTANCE.json` | live record | VERIFIED | 8/8 PASS; record redacted |

### Key Link Verification

| From | To | Status |
|------|----|--------|
| `vicmap-database.service` `onFailure` | `vicmap-database-notify.service` | WIRED (module.nix:853, VM-proven) |
| notify unit | `vicmap-notify-failure --config <symlink>` with shared sandbox and secret source | WIRED (module.nix:900-904, `cfg.sandbox //`) |
| `notify_failure.main` | `GraphMailer.send`, `decide_send`, `write_notify_state` | WIRED, write only after confirmed send |
| `settings.notify` | `load_notify_config` | WIRED (`toml-loaders` check) |
| `secrets.nix` | dev shell and module | WIRED, pinned by `ScopedReferenceTest` |

### Behavioral Spot-Checks

| Behavior | Command | Result | Status |
|----------|---------|--------|--------|
| Phase 13 Python suites | `python -m unittest tests.test_notify tests.test_notify_differential tests.test_scheduled_state tests.test_run_scheduled tests.test_graph tests.test_evidence tests.test_packaged_smoke tests.test_repository_policy tests.test_credential_guard tests.test_acceptance_live` | Ran 560 tests, OK (skipped=1, the live test) | PASS |
| Nix checks (vm-notify, vm, vm-opnix, module-eval, module-assertions, unit-verify, toml-loaders, opnix-contract, calendar) | `nix build .#checks.x86_64-linux.<name> ... --no-link` | exit 0, no output | PASS |

### Requirements Coverage

| Requirement | Source Plans | Status | Evidence |
|-------------|--------------|--------|----------|
| CRED-02 | 13-05, 13-06 | SATISFIED | Live record 200/202/403/403, AC-1..8 PASS, guard test, `secrets.nix` |
| OPS-05 | 13-01, 13-02, 13-04, 13-06 | SATISFIED | OnFailure unit, one plain-text mail, VM and live send |
| NOTIF-01 | 13-01, 13-02, 13-03 | SATISFIED | Closed-vocabulary compose, differential oracle 0 leaks |
| NOTIF-02 | 13-01, 13-04, 13-05 | SATISFIED | `saveToSentItems=false`, recipient assertion, no OnFailure on notify unit, VM |
| NOTIF-03 | 13-02, 13-03 | SATISFIED | `decide_send`, fail-open, state written after confirmed send, oracle |
| MOD-06 | 13-04, 13-05 | SATISFIED | Restart/start-limit, `vm-notify`, retry-window check |

All six requirement IDs appear in PLAN frontmatter and in REQUIREMENTS.md (checked, mapped to Phase 13). No orphaned requirements.

### Anti-Patterns Found

No TBD/FIXME/XXX markers in files touched by the phase; no TODO/HACK in `notify.py` or `notify_failure.py`. No stubs: every artifact is substantive and wired.

| File | Pattern | Severity | Impact |
|------|---------|----------|--------|
| `vicmap_acquire/config.py:868` | notifier depends on whole-file `load_config` (WR-02) | Warning | A broken unrelated config section means no email |
| `nix/module.nix` retryWindowCheck | upper bound unenforced (WR-01) | Warning | Misconfigured wide window can refuse the next night's start; defaults safe |
| `tests/test_notify.py:1320` | vacuous CLI-name hint check (WR-03) | Warning | Some ReasonCode hints could render "run adopt tables" |
| `config.py:96`, `module.nix:104` | recipient pattern too loose (WR-04) | Warning | Typo address fails silently at send time |
| IN-01..IN-05 | see 13-REVIEW.md | Info | Advisory |

The review (0 critical, 4 warning, 5 info, all dispositions `open`) is advisory and does not falsify any must-have. None was introduced as a fix for a failing truth; they are listed above under `advisory` for triage.

### Human Verification Required

None outstanding. The operator-run live items were already performed and recorded on 2026-12-16 (13-LIVE-VERIFICATION.md section 6 and sign-off). Out of scope per 13-CONTEXT: server-side attestation and revoking the old secret.

### Gaps Summary

No gaps. The phase goal is achieved: the mail path (OnFailure unit, closed-vocabulary composer, Graph send from `automations@` with `saveToSentItems=false`, de-dup, retry-then-notify) exists, is wired and is exercised by passing unit, differential and VM tests, and CRED-02 is evidenced by a redacted live acceptance record. Recommended follow-up (not blocking): triage WR-02 first, since it limits the email in the config-fault case, then WR-01 and WR-03/WR-04.

---

_Verified: 2026-12-16_
_Verifier: Claude (gsd-verifier)_
