# API Coverage - Microsoft Graph mail (app-only, through the vendored O365 2.1.0 SDK)

> Full coverage by default. Opt-outs are explicit, reasoned decisions.
> Phase 13 adds a send-only sibling (`GraphMailer`) beside the read-only `GraphMailbox` (Phase 1)
> and a live acceptance probe. The capability surface below is the Graph mail surface an
> app-only registration scoped by Exchange RBAC to one mailbox could use.

| capability | decision | reason |
|---|---|---|
| sendMail (POST users/{mailbox}/sendMail) | INTEGRATE | |
| saveToSentItems=false on sendMail | INTEGRATE | |
| plain-text body (contentType Text) | INTEGRATE | |
| toRecipients (all recipients on one message) | INTEGRATE | |
| list Inbox messages (GET users/{mailbox}/mailFolders/inbox/messages) | INTEGRATE | |
| client-credentials token (.default scope) | INTEGRATE | |
| raw status codes for the 202/403 acceptance probes (raise_http_errors=False) | INTEGRATE | |
| HTML body | OPT-OUT | explicitly out of scope - NOTIF-01 requires plain text |
| attachments | OPT-OUT | explicitly out of scope - closed-vocabulary text only (NOTIF-01) |
| ccRecipients / bccRecipients | OPT-OUT | not needed - D-239 puts every recipient in To on one message |
| saveToSentItems=true | OPT-OUT | explicitly out of scope - NOTIF-02 requires false |
| createDraft then send (two-step send) | OPT-OUT | not needed - one sendMail call per failure (D-239) |
| reply / replyAll / forward | OPT-OUT | not needed - the notifier only originates one failure email |
| delete / move / update / flag messages | OPT-OUT | explicitly out of scope - the mailbox adapter stays read-only (PROHIB-01) |
| mailbox settings, rules, categories | OPT-OUT | not needed - no mailbox configuration is changed by this project |
| subscriptions / change notifications (webhooks) | OPT-OUT | not needed - the scheduled run polls; no inbound endpoint exists |
| delegated (user) auth | OPT-OUT | explicitly out of scope - REQUIREMENTS Out of Scope (needs interactive sign-in) |
| Exchange RBAC management (New-ManagementRoleAssignment, Test-ServicePrincipalAuthorization) | OPT-OUT | not needed in code - operator-side tenant configuration, already in place (D-250) |
