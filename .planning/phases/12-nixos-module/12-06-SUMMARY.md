---
phase: 12-nixos-module
plan: 06
subsystem: nixos-module
tags: [live-verification, sc5, work-server, opnix, exchange-rbac, systemd, operator-checkpoint]
status: complete

requires:
  - phase: 12-nixos-module (plans 01-05)
    provides: the module, wrapper, opnix secret source, hardening and the VM checks that this plan proves on real hardware
provides:
  - "12-LIVE-VERIFICATION.md: host configuration, operator runbook (D-233 drop step), evidence commands and the acceptance table SC5-1..SC5-8 decided from real work-server evidence"
  - "SC5 verdict: PASS, 8 of 8 rows, no gaps"
  - "Real-host answers to the three flagged assumptions: A4 (no AF_NETLINK needed for Graph or S3 DNS), A6 (idle I/O class costs no wall time), A7 (Persistent=true does not fire on first activation)"
affects: [phase-12-verification, 13-scoped-credential-and-failure-email, 14-database-server-readiness]

actuals:
  tokens: 6500
  tasks: 3
  commits: 3

plan_head_before: dd534d5841e8ef29868766624b55a46aa803e2dd
plan_head_after: d15f4dfeda10781cf2488b9dc14933c1e4f8d5bc
commits: 3

tech-stack:
  added: []
  patterns:
    - "Operator-gated live verification: Claude writes the runbook and an empty acceptance table, the operator runs it and pastes closed-vocabulary evidence, Claude fills the rows from the paste only"
    - "Credential identity proved by sha256 12-hex prefix comparison, never by value"

key-files:
  created:
    - .planning/phases/12-nixos-module/12-LIVE-VERIFICATION.md
  modified: []

key-decisions:
  - "SC5 is decided PASS on 8 of 8 rows; the unclassified_mail standing condition that ended the run as completed_with_standing_actions is a completion-scan mailbox condition, not a Graph or authentication failure, so it does not fail SC5-3"
  - "SC5-8 is recorded as proof that the deployed client ID is not the old tenant-wide one, not as proof of the Exchange RBAC scoping, which Phase 13 owns (D-227)"
  - "OBS-2 is recorded as partial: the opnix restart was done after the run ended, so rotation during a running cycle stays unobserved on real hardware"

requirements-completed: [RUN-05, CRED-01, MOD-01, MOD-02, MOD-05]

coverage:
  - id: D1
    description: "On the real work server the hand-started unit completes (Result=success, ExecMainStatus 0, exactly one run_finished line, last-run.json written by vicmap-database and read by the operator without sudo) and reads the inbox with a credential that is not the old tenant-wide one"
    requirement: RUN-05
    verification: []
    human_judgment: true
    rationale: "Evidence is the operator's paste from a server and tenant Claude cannot reach; the operator confirmed the deployment and the evidence"
  - id: D2
    description: "The nine expired orders' zips seeded into drop/ before the first start are consumed: none is an awaiting_operator_zip standing action, drop/ is empty afterwards, and show-audit lists all nine as skipped_published with reason already_published"
    requirement: MOD-05
    verification: []
    human_judgment: true
    rationale: "Live server state observed by the operator only"
  - id: D3
    description: "The wrapper passes the CLI's exit status through (show-audit 0, prune-artifacts 0 in list mode with nothing deleted), refuses --conf with exit 2, and the state directory holds no root-owned files"
    requirement: RUN-05
    verification: []
    human_judgment: true
    rationale: "Live server state observed by the operator only; the offline and VM equivalents are covered by the 12-04 and 12-05 checks"

duration: operator-gated
completed: 2026-12-11
---

# Phase 12 Plan 06: Live SC5 Verification on the Work Server Summary

**SC5 verdict: PASS on all eight rows. The packaged unit, deployed with opnix and the CRED-02 credential, ran a full cycle on the real work server in 26m04s with no failure code, no root-owned file and one `run_finished` line.**

## Performance

- **Duration:** operator-gated (executor work in two short sessions around the operator's deployment and run)
- **Completed:** 2026-12-11
- **Tasks:** 3 (one operator checkpoint)
- **Files modified:** 1 (`12-LIVE-VERIFICATION.md`)

## SC5 verdict

All eight rows PASS. There are no gaps, so no `/gsd-plan-phase --gaps` input results from this plan.

| Row | Result | Evidence in brief |
|-----|--------|-------------------|
| SC5-1 unit result and journal | PASS | `Result=success`, `ExecMainStatus=0`, one `run_finished` line, outcome `completed_with_standing_actions`, `exit_code` 0 |
| SC5-2 last-run.json | PASS | `schema_version` 1, owner `vicmap-database:vicmap-database:644`, `finished_at` after the start |
| SC5-3 inbox read | PASS | `failure_codes` empty; batch step ok; 22 orders published by email download in the run |
| SC5-4 nine expired orders | PASS | nine zips present before the start, `drop/` empty after, no `awaiting_operator_zip`, all nine `skipped_published` |
| SC5-5 wrapper | PASS | `show-audit` 0, `prune-artifacts` 0, `--conf /etc/passwd` refused with 2 |
| SC5-6 no root-owned files | PASS | `find ... -user root ! -type l` printed nothing |
| SC5-7 operator reads without sudo | PASS | `last-run.json` and `standing.json` read with `cat` as the operator |
| SC5-8 old credential not in use | PASS | server client ID prefix `765632e16fed`, old tenant-wide `716af9f14044`: differ |

Further observations, none of which decide SC5:

- **Wall time:** 26m04s against the 55m41s baseline and the 4h cap (D-224). The byte volume of this cycle was not recorded, so the comparison is indicative.
- **A7 (catch-up at activation):** none. The operator confirmed the next elapse was the coming 02:00 and no run fired. The `is-active` and journal-count outputs were not pasted, so this rests on that confirmation.
- **A4 (AF_NETLINK):** no network or name-resolution failure code; the deployed `RestrictAddressFamilies` is `AF_UNIX AF_INET AF_INET6` and both Graph and the downloads worked.
- **A6 (IOSchedulingClass=idle):** 26m04s is far below the 75-minute concern line.
- **OBS-1:** on the wrapper's transient unit `AF_INET ok` and `AF_NETLINK` raised errno 97, so the wrapper context carries the same restriction as the unit.
- **OBS-2 (partial):** performed after the run ended. `InvocationID` was identical before and after `sudo systemctl restart opnix-secrets.service` and the unit stayed `inactive`/`dead`; this shows the restart does not touch the unit, but rotation during a running cycle is still unobserved on real hardware.

## Accomplishments

- Wrote the runbook, host configuration and empty acceptance table the operator ran on the work server (Task 1), with the credential-item wording corrected afterwards so `vicmap_database_365_credentials` is the new scoped CRED-02 item and `o365_app_credentials` the old tenant-wide one.
- Decided SC5-1 to SC5-8 from the operator's pasted evidence only, using closed-vocabulary values, counts, exit statuses, timestamps and sha256 prefixes (Task 3).
- Settled the three research assumptions the offline checks and the VM could not (A4, A6, A7) with observations from the real host.

## Task Commits

1. **Task 1: SC5 runbook, host configuration and evidence template** - `68492c9` (docs), with the credential-item wording correction `7c0d72d`
2. **Task 2: Operator deploys, seeds drop/, hand-starts the unit and collects evidence** - human action, no commit
3. **Task 3: Record the live evidence and decide each SC5 row** - `d15f4df` (docs)

**Plan metadata:** the commit that adds this file, STATE.md, ROADMAP.md and REQUIREMENTS.md.

## Files Created/Modified

- `.planning/phases/12-nixos-module/12-LIVE-VERIFICATION.md` - preconditions, host configuration, runbook, contingencies, the decided acceptance table, further observations, gaps and sign-off

## Decisions Made

- The `unclassified_mail` standing condition (first seen 2026-12-11T00:49:03Z UTC, `escalated` false, no order ID) is a completion-scan mailbox condition, not a Graph or authentication failure code, so SC5-3 stays PASS. It is flagged for the operator as a follow-up: something in the mailbox was not classified, and a standing condition that stays unresolved can escalate after `standing_escalation_days = 14`. The mail contents are deliberately not in the record.
- SC5-8 is worded as "the deployed client ID is not the old tenant-wide one". It does not prove the Exchange RBAC scoping by itself; SC5-3 shows the inbox was read successfully with the new credential, and Phase 13 owns the formal 202/403 acceptance.
- OBS-2 is recorded honestly as partial rather than as a pass.

## Deviations from Plan

None - plan executed exactly as written. The operator's first fingerprint attempt printed the hash of empty input (`op` was not installed on the server); the operator redid it and the discarded value is noted in the record, not treated as evidence.

**Total deviations:** 0
**Impact on plan:** none.

## Issues Encountered

None blocking. The operator's paste carried more than the plan's vocabulary allows (audit rows with order IDs and publish dates); only counts and the validated order IDs the plan names were copied into the record. The GUID-shape grep on `12-LIVE-VERIFICATION.md` returns 0.

## Authentication Gates

None. The credential gate was handled by the operator's deployment (opnix with the scoped item) before the first start.

## User Setup Required

The plan's `user_setup` (the CRED-02 scoped app registration with Exchange RBAC and its 1Password item) was already in place; the live run confirmed it works for reading the inbox. Phase 13 still owns the formal scoping acceptance.

## Known Stubs

None.

## Threat Flags

None. No new network endpoint, auth path or file-access pattern was introduced; this plan only added a documentation file. T-12-24 (old credential in use) is mitigated and evidenced by SC5-8; T-12-25 (leak into the record) by the closed-vocabulary rule and the GUID-shape grep returning 0; T-12-26 by the D-233 drop step and SC5-4; T-12-27 by the hand run happening before the first 02:00 elapse and the A7 observation.

## Next Phase Readiness

Phase 12 has all six plans summarised and SC5 decided PASS. The phase is ready for verification. Carried forward: the `unclassified_mail` standing condition on the work server (operator to look at the mailbox), the still-unobserved opnix rotation during a running cycle, and Phase 13's formal RBAC 202/403 acceptance of the scoped credential.

## Self-Check: PASSED

- `12-LIVE-VERIFICATION.md` exists; 8 SC5 rows end in PASS; GUID-shape grep 0; `ZALMZM` and `opnix.references` present
- Commits `68492c9`, `7c0d72d` and `d15f4df` are ancestors of HEAD; `git rev-list --count dd534d5..HEAD` was 3 before this summary
