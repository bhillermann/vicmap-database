---
phase: 13-scoped-credential-and-failure-email
verified: 2026-12-17T05:00:00Z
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
  - tests/test_notify_recipient_pattern.py
  - vicmap_acquire/config.py
  - vicmap_acquire/evidence.py
  - vicmap_acquire/notify.py
  - vicmap_acquire/scheduled.py
  - vicmap_acquire/scheduled_state.py
covered_digest: "v4:sha256:b828f7b4fba173209df155324d9e4851402a8b1fac6326dfe7a62c4c423a5a04"
behavior_unverified: 0
overrides_applied: 0
re_verification:
  previous_status: passed
  previous_score: 5/5
  gaps_closed: []
  gaps_remaining: []
  regressions: []
advisory:
  - finding: "IN-01..IN-05 from 13-REVIEW.md remain open (info severity)"
    category: other
    reason: "Out of scope for the code-review fix pass (fix_scope critical_warning). Quality notes, not failed must-haves. Triage at the maintainer's discretion."
    evidence_status: "13-REVIEW.md, 13-REVIEW-FIX.md"
---

# Phase 13: Scoped Credential and Failure Email Verification Report

**Phase Goal:** When a scheduled run fails, the operator receives exactly one safe, closed-vocabulary email sent from `automations@` through a project-owned app registration whose mail access is scoped to that one mailbox.
**Verified:** 2026-12-17
**Status:** passed
**Re-verification:** Yes. The earlier report (2026-12-16) went stale when review fixes WR-01..WR-04 changed `nix/checks.nix`, `nix/module.nix`, `tests/test_notify.py`, `vicmap_acquire/config.py` and `vicmap_acquire/notify.py`, and `13-ACCEPTANCE.json` was refreshed. Every must-have was re-checked against the code at HEAD (1a6051d), with extra scrutiny on the changed files. The worktree was clean.

## Goal Achievement

### Observable Truths (ROADMAP success criteria, the contract)

| # | Truth | Status | Evidence |
|---|-------|--------|----------|
| 1 | Live acceptance: read and send as `automations@` succeed, as another mailbox are refused (403); no Entra Mail.* consent; old tenant-wide credential unused | VERIFIED | `13-ACCEPTANCE.json` (re-run, `recorded_at` 2026-12-17T01:12:23Z) holds `read_as_mailbox` 200, `send_as_mailbox` 202, `read_as_other_mailbox` 403, `send_as_other_mailbox` 403, `notifier_send` sent, and only placeholders (`automations`, `other-mailbox`, `recipient`). `13-UAT.md` tests 1-5 (live run, delivery, plain text, not in Sent Items, deployed unit, healthy run) are all `pass`, 39/39 with 0 issues. `nix/secrets.nix` lines 13, 18, 23 point the three O365 entries at `vicmap_database_365_credentials`. `tests/test_credential_guard.py` passes. I made no live Graph call; the live rows rest on the committed record and the operator's confirmation, as the plan specified. |
| 2 | A failing run, including timeout/OOM/kill, makes a separate `OnFailure=` unit send one plain-text email from `automations@` to `notify.recipients`; success sends nothing | VERIFIED | `nix/module.nix:914` `onFailure = lib.optional cfg.notify.enable "vicmap-database-notify.service"`; notify unit at `:955-972` is a oneshot running `vicmap-notify-failure` under `cfg.sandbox`. `GraphMailer.send` (`notify.py` ~744-775) uses `new_message(resource=mailbox_address)`, `body_type = "Text"`, `send(save_to_sent_folder=False)`, all recipients in To. User built `vm-notify` after the fixes (exit 0): timeout 143 and SIGKILL-ignoring hang each notify once; success starts no notify unit. UAT test 4 (deployed notify unit sent a real email) and test 5 (healthy run, no email) pass. |
| 3 | Body built only from re-validated closed-vocabulary codes, order IDs, counts, report dir name, last-success time and fixed pointers; no secrets/hosts/paths/URLs/senders/subjects/message IDs/journal text; proven by an independent differential/fuzz oracle | VERIFIED | I ran `tests.test_notify_differential`: 865 fresh scenarios 0 disagreements, redaction 2500 scenarios / 3387 planted mutations / 0 leaks, stale-never-leaks 1635 scenarios 0 leaks, grammar 2500 scenarios 0 violations, fingerprint invariance 1200 variants 0 disagreements. WR-03 tightened this: `hint_for` (`notify.py:361-378`) now returns `GENERIC_HINT` for any ReasonCode hint naming a hand-run command (markers include every CLI name, `rerun`, `vicmap`), and `assert_clean` in `tests/test_notify.py` checks spaced and hyphenated CLI names. The differential suite still passes after the change. |
| 4 | No loop or masking: `saveToSentItems=false`, module rejects `automations@` as recipient, notify unit has no `OnFailure=`, failed send logged without changing job status; same-fingerprint repeat suppressed until the re-notify interval, de-dup errors still send | VERIFIED | `send(save_to_sent_folder=False)` and `return result is True` in `notify.py`. Module assertion at `module.nix:~629-634` rejects `settings.mailbox.address` as a recipient in any case (pinned by `module-assertions`, built green); `load_notify_config` does the same in Python via `_notify_recipients(section["recipients"], mailbox)`. Notify unit (`:955-972`) has no onFailure/Restart/wantedBy. `decide_send` (`notify.py:668-710`) implements `>=` at the interval, fail-open for unreadable and future-dated state, reset on a later `last_success`; boundary table and fuzz agree with the oracle. VM check shows `notify_send_failed`, exit 1, job still `start-limit-hit`, no state file. |
| 5 | After bounded retries (`Restart=on-failure` plus start limit) are exhausted, the notification still fires once, proven by a VM test | VERIFIED | `module.nix:918-919, 943-946`: `StartLimitBurst = retries + 1`, `StartLimitIntervalSec = retryWindow`, `Restart = "on-failure"`, `RestartMode = "direct"`, `RestartPreventExitStatus = "143 SIGTERM SIGKILL"`, all gated on `retries > 0`. `nix/vm-test.nix:619-638` `vm-notify` (retries 2, retryDelay 2s, retryWindow 15min). The user built `vm-notify` and all other checks after WR-01 changed the window check; the new upper bound (window + randomizedDelay < shortest calendar gap) is comfortably met by the 15min VM window. |

**Score:** 5/5 roadmap truths verified. 0 present-but-behavior-unverified.

Plan-level truths (13-01..13-06 `must_haves`) were cross-checked: invocation-bound record and strict `parse_last_run` (`test_scheduled_state`, `test_run_scheduled` pass), `[notify]` loader refusals (`test_notify`), de-dup state semantics (written only after a confirmed send), retry-window check boundaries (`calendar` check, extended by WR-01 with about 25 script-level assertions and a mutation check), and the repository guard (`test_credential_guard`). The WR-01 change replaces `retryWindow = "1d"` in `retriesFixture` with `22h` (`nix/checks.nix:118-122`, assertions at `:1161-1162`), which clears the 20h50min chain and stays under the 24h gap.

### Re-verification focus: the review fixes

| Fix | What changed | Re-check |
|-----|--------------|----------|
| WR-02 | `load_notify_config` (`config.py:884-929`) reads only `[mailbox].address` and `[notify]` directly, with no `load_config` call; every fault is still `config_invalid` | Read the code. New tests prove a broken `[download]`/`[extraction]`/`[database]` still yields an email, end to end through `notify_failure.main`. Suite passes. This closes the earlier advisory that a config fault elsewhere meant no email. |
| WR-04 | Recipient pattern tightened (Python and Nix, parity-tested); 64-char local-part cap checked separately | New `tests/test_notify_recipient_pattern.py` (22,275 strings against a regex-free oracle) passes; Nix-side seven refusal rows in `module-assertions`, built green. |
| WR-03 | Hint fallback for hand-run commands, stronger `assert_clean`, mutation test | `notify.py:341-378` read; tests pass. |
| WR-01 | `retryWindow` upper bound enforced by `vicmap-retry-window-check`, finite timeout required | `calendar` and `module-eval` checks built green by the user. |

### Required Artifacts

| Artifact | Expected | Status | Details |
|----------|----------|--------|---------|
| `vicmap_acquire/notify.py` (777 lines) | compose/assess/render/fingerprint/GraphMailer/de-dup | VERIFIED | Substantive and wired from `notify_failure.py`; data flows from `last-run.json`, MONITOR_* and the state file |
| `notify_failure.py` (192 lines) | `main(...)` CLI | VERIFIED | Packaged in `flake.nix` (`"notify_failure"`), exercised by the packaged smoke test |
| `vicmap_acquire/config.py` | `NotifyConfig`, `load_notify_config` | VERIFIED | Wired from `notify_failure.py`; `toml-loaders` check passes |
| `vicmap_acquire/scheduled_state.py`, `scheduled.py` | `invocation_id`, strict `parse_last_run` | VERIFIED | Covered by passing suites |
| `nix/module.nix` (997 lines) | retries, notify options, assertions, notify unit, retry-window check | VERIFIED | Read directly |
| `nix/vm-test.nix`, `nix/checks.nix` | `vm-notify`, fixtures | VERIFIED | User built all checks after the fixes |
| `nix/secrets.nix`, `flake.nix` | scoped 365 credential item | VERIFIED | All three entries reference `vicmap_database_365_credentials` |
| `tests/test_notify_differential.py` | independent oracle and mutants | VERIFIED | Ran, 0 disagreements |
| `tests/test_notify_recipient_pattern.py` | recipient-pattern differential | VERIFIED | Ran, passes |
| `tests/test_credential_guard.py`, `tests/test_acceptance_live.py` | guard and live probe (skips by design) | VERIFIED | Pass / skip (1) |
| `13-ACCEPTANCE.json`, `13-LIVE-VERIFICATION.md` | live record | VERIFIED | 200/202/403/403, redacted |

### Key Link Verification

| From | To | Status |
|------|----|--------|
| `vicmap-database.service` `onFailure` | `vicmap-database-notify.service` | WIRED (`module.nix:914`, VM-proven) |
| notify unit | `vicmap-notify-failure --config <symlink>` with shared sandbox and secret source | WIRED (`module.nix:955-972`) |
| `notify_failure.main` | `GraphMailer.send`, `decide_send`, `write_notify_state` | WIRED, state written only after a confirmed send |
| `settings.notify` | `load_notify_config` | WIRED (`toml-loaders` check) |
| `secrets.nix` | dev shell and module | WIRED, pinned by the guard test |

### Behavioral Spot-Checks

| Behavior | Command | Result | Status |
|----------|---------|--------|--------|
| Phase 13 Python suites | `python -m unittest tests.test_notify tests.test_notify_differential tests.test_notify_recipient_pattern tests.test_scheduled_state tests.test_run_scheduled tests.test_credential_guard tests.test_acceptance_live tests.test_repository_policy` | Ran 348 tests, OK (skipped=1, the live test) | PASS |
| Full suite (run by the orchestrator, cited) | `python -m unittest discover -s tests` | 2827 tests OK (skipped=1) | PASS |
| Nix checks incl. `vm-notify`, `vm`, `vm-opnix`, `calendar`, `module-eval`, `module-assertions`, `unit-verify`, `toml-loaders`, `opnix-contract` | built by the user after the fixes | all passed | PASS (cited, not rerun; heavy builds out of scope) |

### Probe Execution

No `probe-*.sh` scripts are declared by the phase plans. SKIPPED.

### Requirements Coverage

| Requirement | Source Plans | Status | Evidence |
|-------------|--------------|--------|----------|
| CRED-02 | 13-05, 13-06 | SATISFIED | Live record 200/202/403/403, UAT tests 1-3 pass, guard test, `secrets.nix` |
| OPS-05 | 13-01, 13-02, 13-04, 13-06 | SATISFIED | OnFailure unit, one plain-text mail, VM and live send, healthy run sends nothing |
| NOTIF-01 | 13-01, 13-02, 13-03 | SATISFIED | Closed-vocabulary compose; differential oracle 0 leaks |
| NOTIF-02 | 13-01, 13-04, 13-05 | SATISFIED | `saveToSentItems=false`, recipient assertion, no OnFailure on notify unit, VM |
| NOTIF-03 | 13-02, 13-03 | SATISFIED | `decide_send`, fail-open, state after confirmed send, oracle |
| MOD-06 | 13-04, 13-05 | SATISFIED | Restart/start-limit, `vm-notify`, retry-window check with both bounds |

All six IDs in the PLAN frontmatter (`[OPS-05, NOTIF-01, NOTIF-02]`, `[NOTIF-01, NOTIF-03]`, `[MOD-06, OPS-05, NOTIF-02]`, `[MOD-06, NOTIF-02, CRED-02]`, `[CRED-02, OPS-05]`, `[NOTIF-01, NOTIF-03, OPS-05]`) are marked Complete in REQUIREMENTS.md and mapped to Phase 13. No orphaned requirements.

### Anti-Patterns Found

No `TBD`/`FIXME`/`XXX` in any file touched by the phase. No stubs: every artifact is substantive and wired.

| File | Pattern | Severity | Impact |
|------|---------|----------|--------|
| IN-01..IN-05 (13-REVIEW.md) | open info findings | Info | Advisory only |

WR-01..WR-04 from the prior report are fixed and re-verified above; they no longer appear as warnings.

### Human Verification Required

None outstanding. `13-UAT.md` is complete (39 passed, 0 issues, 0 blocked, 0 pending), including the live acceptance re-run and the deployed-unit send. `13-SECURITY.md` reports `threats_open: 0`.

### Gaps Summary

No gaps. The phase goal is achieved: the mail path (OnFailure unit, closed-vocabulary composer, Graph send from `automations@` with `saveToSentItems=false`, de-dup, retry-then-notify) exists, is wired and is exercised by passing unit, differential and VM tests. CRED-02 is evidenced by a redacted live acceptance record and operator UAT. The review fixes improved the result (the notifier no longer depends on the whole config, the retry window is bounded on both sides) without regressing any truth.

---

_Verified: 2026-12-17_
_Verifier: Claude (gsd-verifier)_
