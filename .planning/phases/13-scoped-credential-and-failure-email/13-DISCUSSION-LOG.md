# Phase 13: Scoped Credential and Failure Email - Discussion Log

> **Audit trail only.** Do not use as input to planning, research, or execution agents.
> Decisions are captured in CONTEXT.md — this log preserves the alternatives considered.

**Date:** 2026-12-14
**Phase:** 13-scoped-credential-and-failure-email
**Areas discussed:** Email content, Kill/timeout with stale record, Retry and de-dup policy, Credential cutover and 202/403 test

---

## Email content

| Question | Options | Selected |
|----------|---------|----------|
| Subject without hostnames | Operator label option / Fixed subject / You decide | Operator label option |
| Unescalated standing actions in failure email | Yes, separate section / Failures only | Yes, separate section |
| Fixed operator pointers (multi) | journalctl command / Report directory name / Hand-run command / Per-code hint line | journalctl command, Per-code hint line |
| Recipient addressing | All in To: / Bcc | All in To: |

**Notes:** Report directory name and hand-run command deliberately left out.

---

## Kill/timeout with stale record

| Question | Options | Selected |
|----------|---------|----------|
| Freshness check | Write the invocation ID / Timestamp comparison / You decide | Write the invocation ID |
| Stale/missing body | systemd result + last good / Also show previous run's codes / Generic only | systemd result + last good |
| systemd line on fresh body | Yes, one line / No | Yes, one line |
| MONITOR_* missing | Send a generic email anyway / Refuse to send | Send a generic email anyway |

---

## Retry and de-dup policy

| Question | Options | Selected |
|----------|---------|----------|
| Retry policy | 2 retries 30 min / 1 retry 15 min / 3 retries 15 min | 2 retries, 30 min apart |
| Retry a timeout | No, notify immediately / Yes, same as other failures | No, notify immediately |
| Fingerprint | Codes + failed order IDs / Codes only | Codes + failed order IDs |
| Re-notify default | 3 days / 1 day / 7 days | 3 days |
| Success resets de-dup | Yes / No, interval only | Yes |
| Send failure and de-dup state | Don't record it / Record the attempt | Don't record it |

---

## Credential cutover and 202/403 test

| Question | Options | Selected |
|----------|---------|----------|
| RBAC state | Read and Send both assigned / Only Mail.Read so far / Not sure | Read and Send both assigned |
| Acceptance test form | Repo live-tier test + record / One-off runbook | Repo live-tier test + record |
| 403 target mailbox | Configurable test mailbox / Dedicated canary mailbox | Configurable test mailbox |
| "Old credential unused" (multi) | Repo grep guard / Dev shell switched / Server attestation / Revoke old secret | Repo grep guard, Dev shell switched |
| Send-probe recipient | Run-time argument / notify.recipients from config | Run-time argument |

---

## Claude's Discretion

- Notify config shape (`[notify]` TOML section plus module options), de-dup state file location, closed code names, hint wording and body layout, oracle design, option names.

## Deferred Ideas

- Revoking the old `o365_app_credentials` secret (outside repo control).
- Server-side opnix attestation.
- Transient vs deterministic exit-code split to avoid pointless retries.
