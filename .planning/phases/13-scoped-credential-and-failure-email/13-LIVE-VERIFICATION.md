# Phase 13 Live Verification: CRED-02 scoping and the notifier's real send

Success criterion 1 of ROADMAP Phase 13: after propagation, the scoped
registration reads and sends as `automations@`, is refused on any other
mailbox, holds no Entra `Mail.*` application permission, and the old
tenant-wide credential is no longer used by this project. This run also proves
the notifier's own Graph send (OPS-05), which the VM cannot do.

Claude has no access to the tenant, the Entra admin center or any mailbox, and
must never hold the other mailbox or the recipient address (D-252, D-253). The
operator runs sections 2 to 4 and pastes the result; Claude then decides
section 6 from the record and the pasted confirmations only (plan 13-06 Task 3).

Recording rule for every paste and every cell below: integer status codes, the
placeholders `automations`, `other-mailbox` and `recipient`, the words `sent`
and `failed`, yes/no answers and UTC timestamps only. Never a secret value, a
client ID or tenant ID, a token, a URL, a message ID, or any mailbox address
beyond the role name `automations@`.

## 1. Preconditions

- [ ] D-250: the Exchange RBAC is already in place. The registration holds
      Application `Mail.Read` and Application `Mail.Send` through a management
      scope covering `automations@` only, and there is no Entra consent.
- [ ] No RBAC change to the registration or the management scope in the last 2
      hours. Exchange propagation takes 30 minutes to 2 hours (research
      Pitfall 12); a run inside that window can fail for the wrong reason.
- [ ] The repository dev shell's opnix env exports `O365_AUTH_ID`,
      `O365_AUTH_SECRET` and `TENANT_ID` from the 1Password item
      `vicmap_database_365_credentials` (check with
      `python -m unittest tests.test_credential_guard`, which pins the
      references; do not print the values).
- [ ] You have a real mailbox in the tenant that is outside the management
      scope, and your own address to receive the probe mail. Neither is ever
      committed.

## 2. No-consent check (Pitfall 11)

Entra grants and Exchange RBAC are a union: a consented `Mail.*` application
permission would let the registration reach every mailbox regardless of the
management scope, and the live 403 probe would then show 200 or 202.

1. Entra admin center, App registrations, the vicmap-database registration,
   API permissions: confirm there is no Microsoft Graph Application permission
   `Mail.Read`, `Mail.ReadBasic`, `Mail.ReadWrite` or `Mail.Send`, consented or
   not.
2. Entra admin center, Enterprise applications, the same application,
   Permissions: confirm the same, in the granted list.
3. Optional, Exchange Online PowerShell: `Test-ServicePrincipalAuthorization`
   for the registration against `automations@` (expect in scope) and against
   the other mailbox (expect not in scope).

Answer yes or no: "no `Mail.*` application permission exists".

## 3. The run

In the repository dev shell, with the two run-time variables set for this one
command only:

```
VICMAP_ACCEPTANCE=1 VICMAP_ACCEPTANCE_OTHER_MAILBOX=<chosen at run time> VICMAP_ACCEPTANCE_RECIPIENT=<your address> python -m unittest tests.test_acceptance_live -v
cat .planning/phases/13-scoped-credential-and-failure-email/13-ACCEPTANCE.json
```

The two variables are never committed and never written anywhere. The record
holds only status codes, the three placeholders, `notifier_send`, a UTC time
and a schema version. The test writes the record before it asserts, so a
failing run still leaves it. To write elsewhere, set `VICMAP_ACCEPTANCE_RECORD`
to a path; Claude copies that file to the default path unchanged.

Expected record: `read_as_mailbox` 200, `send_as_mailbox` 202,
`read_as_other_mailbox` 403, `send_as_other_mailbox` 403, `notifier_send`
`sent`.

## 4. What to confirm by eye

- Two emails arrived at your address: the probe ("CRED-02 acceptance probe")
  and the notifier's generic "Scheduled run failed: result_unknown" email.
- Both are plain text and come from `automations@`.
- Neither is in the `automations@` Sent Items folder.
- No third email arrived from the other-mailbox probe (it was refused, so
  nothing should be sent).

Answer yes or no for each.

## 5. Contingencies

- 401 or 403 on `automations@` (read or send): propagation is incomplete. Wait
  and rerun.
- 200 or 202 on the other mailbox: the scoping is not holding. Check the Entra
  consent first (Pitfall 11), then the management scope. The row is FAIL.
- A refusal code other than 403 on the other mailbox (for example 404): this is
  research assumption A1 (Microsoft does not document the refusal status).
  Record the observed code, mark the row FAIL and raise it as a gap with that
  code.
- `notifier_send` `failed` with 202 on the probe send: record it as a FAIL for
  AC-5 and raise a gap; do not edit code in this plan.

## 6. Acceptance

Decided 2026-12-16 from the record `13-ACCEPTANCE.json` (recorded_at
2026-12-16T06:33:59Z) and the operator's confirmations. The live run reported
"Ran 5 tests in 2.256s / OK".

| Check | Expected | Observed | Result |
|-------|----------|----------|--------|
| AC-1 read as automations@ | 200 | 200 | PASS |
| AC-2 send as automations@ | 202 | 202 | PASS |
| AC-3 read as other mailbox | 403 | 403 | PASS |
| AC-4 send as other mailbox | 403 | 403 | PASS |
| AC-5 notifier send, one plain-text email from automations@ arrived (OPS-05 live) | sent, arrived | notifier_send sent; probe and notifier emails both arrived (yes) | PASS |
| AC-6 neither email in automations@ Sent Items (NOTIF-02 saveToSentItems false) | absent | absent in Sent Items (yes) | PASS |
| AC-7 no Entra Mail.* application permission (SC1) | none | none on API permissions or Enterprise applications (yes) | PASS |
| AC-8 python -m unittest tests.test_credential_guard passes (D-254) | ok | Ran 7 tests, OK | PASS |

Also confirmed by the operator: no third email arrived from the other-mailbox
probe (the refusal sent nothing).

## Run log

- First attempt: a typo in the module name stopped the run with an ImportError
  before any Graph contact. It wrote no record and is not an acceptance result.
- Second attempt: the full run above, 5 tests OK, record written.

## Gaps

None. Every row is PASS, including the refusal status on the other mailbox
(403, so research assumption A1 held for this tenant).

## Sign-off

2026-12-16: the operator confirmed the no-consent check, both emails arrived,
neither is in automations@ Sent Items, and no third email arrived. Claude decided
AC-1..AC-8 from the record and those confirmations. CRED-02 and the live half of
OPS-05 are accepted. Out of scope here (13-CONTEXT Deferred Ideas): server-side
attestation and revoking the old secret.
