---
phase: 13-scoped-credential-and-failure-email
plan: 06
subsystem: credential-acceptance
tags: [exchange-rbac, graph, acceptance, credential-guard, live-verification, notify]
status: complete

requires:
  - phase: 13-03
    provides: redaction and de-dup oracles for the notifier
  - phase: 13-05
    provides: build-time notify and retry guarantees, scoped O365 references pinned in opnix-contract
provides:
  - "tests/test_credential_guard.py: OldCredentialGuardTest (os.walk scan with a two-piece needle and a positive control) and ScopedReferenceTest (the three O365 entries and both consumers read the one scoped secret map)"
  - "tests/test_acceptance_live.py: run_probes, build_record, write_record, an offline redaction test and a live test that skips unless VICMAP_ACCEPTANCE=1"
  - "13-LIVE-VERIFICATION.md: runbook, contingencies and AC-1..AC-8, all decided PASS"
  - "13-ACCEPTANCE.json: redacted record of the live run (status codes and placeholders only)"
affects: []

actuals:
  tokens: 14000
  tasks: 3
  commits: 2

plan_head_before: d897605129d4e9b3567f6d8c9f83281e3c7c95d4
plan_head_after: a861b7aaa2d49c17a23474db66d88ace97e99bdf
commits: 2

key-files:
  created:
    - tests/test_credential_guard.py
    - tests/test_acceptance_live.py
    - .planning/phases/13-scoped-credential-and-failure-email/13-LIVE-VERIFICATION.md
    - .planning/phases/13-scoped-credential-and-failure-email/13-ACCEPTANCE.json
  modified: []

key-decisions:
  - "Live acceptance writes its record before asserting, so a failing run still leaves evidence"
  - "Both probe sends, including the one aimed at the other mailbox, go only to the operator's own run-time recipient (D-253)"
  - "A refusal code other than 403 would be a FAIL row and a gap, not silently accepted (research A1); the tenant returned 403, so A1 held"

patterns-established:
  - "Live-tier tests skip, never fail, when not opted in; offline tests prove the record writer is redacted with sentinels"

requirements-completed: [CRED-02, OPS-05]

coverage:
  - id: D1
    description: "Repository guard: the old tenant-wide item name appears nowhere under nix/, flake.nix, vicmap.toml, top-level scripts, vicmap_acquire/ or tests/; sensitive to a planted file and proven by a positive control"
    requirement: CRED-02
    verification:
      - kind: unit
        ref: "python -m unittest tests.test_credential_guard"
        status: pass
    human_judgment: false
  - id: D2
    description: "The three O365 entries of nix/secrets.nix, flake.nix's opnixEnvConfig and nix/module.nix all read the scoped item vicmap_database_365_credentials"
    requirement: CRED-02
    verification:
      - kind: unit
        ref: "python -m unittest tests.test_credential_guard.ScopedReferenceTest"
        status: pass
    human_judgment: false
  - id: D3
    description: "The acceptance record holds only integer status codes, the placeholders automations, other-mailbox and recipient, notifier_send and a UTC time; no address, ID, token or URL"
    requirement: CRED-02
    verification:
      - kind: unit
        ref: "python -m unittest tests.test_acceptance_live.AcceptanceRecordOfflineTest"
        status: pass
    human_judgment: false
  - id: D4
    description: "Live after propagation: read 200 and send 202 as automations@; read 403 and send 403 on another mailbox; notifier send sent; no Entra Mail.* application permission"
    requirement: CRED-02
    verification:
      - kind: manual
        ref: "13-ACCEPTANCE.json and 13-LIVE-VERIFICATION.md AC-1..AC-4, AC-7"
        status: pass
    human_judgment: true
  - id: D5
    description: "Live: the notifier's own GraphMailer send delivered one plain-text email from automations@, neither email is in automations@ Sent Items, and the refused other-mailbox probe sent nothing"
    requirement: OPS-05
    verification:
      - kind: manual
        ref: "13-LIVE-VERIFICATION.md AC-5, AC-6 (operator confirmation 2026-12-16)"
        status: pass
    human_judgment: true

duration: operator-gated
completed: 2026-12-16
---

# Phase 13 Plan 06: Scoped Credential Acceptance Summary

**Live acceptance after Exchange propagation shows the scoped registration reads (200) and sends (202) as `automations@`, is refused (403, 403) on another mailbox, holds no Entra `Mail.*` application permission, and sends the notifier's real failure email without saving it to Sent Items; a repository guard keeps the old tenant-wide credential out of code, tests and Nix.**

## Verdict

CRED-02: all eight AC rows PASS. There are no gaps. OPS-05 live (the notifier's own Graph send): PASS.

| Row | Observed |
|-----|----------|
| AC-1 read as automations@ | 200 |
| AC-2 send as automations@ | 202 |
| AC-3 read as other mailbox | 403 |
| AC-4 send as other mailbox | 403 |
| AC-5 notifier send and arrival | sent, both emails arrived |
| AC-6 not in Sent Items | absent |
| AC-7 no Entra Mail.* application permission | none |
| AC-8 credential guard | 7 tests OK |

The refusal status was 403, so research assumption A1 (Microsoft does not document the refusal code) held for this tenant. The operator also confirmed no third email arrived from the other-mailbox probe.

## Accomplishments

- Task 1 (tracer, `05ab9a7`): the guard tests, the acceptance probe path with an offline redaction proof using sentinels, and the runbook with an empty acceptance table.
- Task 2 (operator checkpoint, no commit): the operator confirmed no Entra consent, ran the live command ("Ran 5 tests in 2.256s / OK") and checked the inbox and Sent Items.
- Task 3 (`a861b7a`): AC-1..AC-8 decided from the record and the confirmations, with the dated sign-off, and `13-ACCEPTANCE.json` committed.

## Task Commits

1. **Task 1: Tracer, guard, probe path, runbook** - `05ab9a7` (test)
2. **Task 2: Operator live acceptance** - no commit (operator run; the record is committed by Task 3)
3. **Task 3: Record live acceptance, decide rows** - `a861b7a` (test)

## Evidence

- Offline: `python -m unittest tests.test_credential_guard tests.test_acceptance_live` ran 12 tests, OK, with the live test skipped.
- Guard sensitivity, checked by hand at Task 3 and reverted: an untracked scratch file under `tests/` holding the assembled needle made `test_the_repository_never_names_the_old_credential` fail; after removal the module is OK again.
- Redaction gates on the committed files: the record has the exact key set, integer status codes and no `@`; neither the record nor the runbook contains a GUID-shaped string; the runbook has no address other than the role name `automations@`.

## Deviations from Plan

None - plan executed as written. The operator's first command attempt had a module-name typo, stopped with an ImportError before any Graph contact and wrote no record; it is noted in the runbook's run log and is not an acceptance result.

One process interruption: the orchestrator's root-pin script was missing when Task 3 began, so I halted and reported; it was restored and Task 3 resumed unchanged.

## Issues Encountered

None.

## Known Stubs

None.

## Threat Flags

None. The only new surface is the live test, which runs only when explicitly opted in and sends only to the operator's own recipient (T-13-24..T-13-27 mitigated as planned).

## Deferred

Server-side attestation and revoking the old secret remain deferred (13-CONTEXT Deferred Ideas). This plan proves only the repository and the dev shell.

## Self-Check: PASSED

- FOUND: tests/test_credential_guard.py, tests/test_acceptance_live.py, 13-LIVE-VERIFICATION.md, 13-ACCEPTANCE.json
- FOUND commits: 05ab9a7, a861b7a
