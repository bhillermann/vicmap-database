# Phase 13: Scoped Credential and Failure Email - Context

**Gathered:** 2026-12-14
**Status:** Ready for planning

<domain>
## Phase Boundary

When a scheduled run fails (including timeout, OOM or kill), the operator receives exactly one safe, closed-vocabulary plain-text email. It is sent from `automations@` by a separate `OnFailure=` notify unit through the project-owned app registration (`vicmap_database_365_credentials`), whose Mail.Read and Mail.Send are scoped to that one mailbox by Exchange RBAC for Applications. The phase also adds bounded retries on the service (MOD-06), fingerprint de-duplication with a re-notify interval (NOTIF-03), a live 202/403 acceptance test (CRED-02), and proof that the old tenant-wide credential is no longer used by this project.

Requirements: CRED-02, OPS-05, NOTIF-01, NOTIF-02, NOTIF-03, MOD-06. Success emails, recovery emails and other notification channels are out of scope.

</domain>

<decisions>
## Implementation Decisions

Numbering continues from Phase 12 (last was D-235).

### Carried forward (not re-asked)
- CRED-02 locks the topology: **one** new app registration for both read and send. Its Mail.Read and Mail.Send come only from Exchange RBAC on `automations@`, with no Entra consent. The research's alternative (a separate send-only app) is superseded. Because the batch and the notify unit share this credential, the notify unit takes the same three env names (`O365_AUTH_ID`, `O365_AUTH_SECRET`, `TENANT_ID`) from the same secret source (environmentFile or opnix `LoadCredential=`, D-226), and needs no new `VICMAP_NOTIFY_*` names.
- D-194/D-196/D-197: standing conditions exit 0 and never email on their own. Escalated standing conditions are hard failures and do email.
- D-207: the notifier reads `last-run.json`. Schema v1 is checked against the exact key set, and an unknown version or malformed file fails closed to a generic email. D-208/D-209 limit the content class.
- Research: `GraphMailbox` stays read-only and closed. Send through a sibling (`GraphMailer` in `vicmap_acquire/notify.py`) using O365 `Message.send(save_to_sent_folder=False)`. It returns `False` on 4xx/5xx instead of raising, so the return value must be checked. Inject an `account_factory` as `GraphMailbox` does.
- NOTIF-02: `saveToSentItems=false`; the module rejects `automations@` (the configured mailbox) as a recipient at evaluation; the notify unit has no `OnFailure=` of its own; a failed send is logged and never changes the job's failure status.

### Email content (OPS-05, NOTIF-01)
- **D-236:** The subject names the deployment with an operator-chosen label, never anything read from the host. Add a module option such as `notify.label`, validated against a strict pattern (e.g. `^[a-z0-9-]{1,32}$`), default `vicmap-database`. Example subject: `[vicmap-database work] Scheduled run failed: <primary closed code>`.
- **D-237:** The body lists failures first. Unescalated standing actions follow in a separate, clearly labelled section ("Also outstanding (not failures)") with code, order ID and first-seen date. They never trigger an email on their own (D-194).
- **D-238:** The body carries only two kinds of operator pointer: (a) a fixed `journalctl -u vicmap-database --since <started_at>` template filled with the unit name and a validated timestamp; (b) a fixed one-line hint per known closed code (e.g. `awaiting_operator_zip`: drop the zip into the drop folder). A **generic fallback pointer** covers any code without a hint, so codes added later by Phases 14 and 15 render safely, and a test pins this. The report directory name and hand-run commands are **not** included, although NOTIF-01 would allow the report directory name.
- **D-239:** All recipients go in `To:` on one message, sent in a single `sendMail` call, so each failure produces exactly one email.

### Stale record after a kill or timeout (OPS-05)
- **D-240:** `run_scheduled` writes systemd's `$INVOCATION_ID` into `last-run.json` as an additive field (D-207 allows additive fields without a version bump; update the pinned key-set test). The notifier treats the record as belonging to the failed run only if that field equals `MONITOR_INVOCATION_ID`. Any mismatch or absence is treated as stale. — **Reversibility:** costly — it extends the `last-run.json` contract that external monitoring and the notifier read.
- **D-241:** If the record is stale or missing (a timeout, OOM or SIGKILL before the write), the email says the run did not finish and gives systemd's result (`MONITOR_SERVICE_RESULT`, e.g. `timeout`, `oom-kill`, `signal`, validated against a closed set). It adds `last_success` from the stale record only if that record is otherwise valid, plus the journal pointer. **Nothing** from the stale run's failure codes or order IDs appears.
- **D-242:** If the record is fresh, the body also carries one systemd line, e.g. `systemd: exit-code, status 1` (`MONITOR_SERVICE_RESULT` plus `MONITOR_EXIT_STATUS`, both validated).
- **D-243:** If the `MONITOR_*` variables are absent (an older systemd, or a hand start of the notify unit), the notifier still sends a generic email ("result unknown", journal pointer). It fails open rather than going silent.

### Retry and de-duplication (MOD-06, NOTIF-03)
- **D-244:** The service uses `Restart=on-failure`, `RestartSec=30min`, at most 2 retries (`StartLimitBurst=3` with a `StartLimitIntervalSec` long enough to contain them), configurable through module options such as `scheduler.retries` and `scheduler.retryDelay`. `OnFailure=` must fire exactly once, after the retries are exhausted, proven by a VM test (SC5). Research must also confirm how `INVOCATION_ID` behaves across auto-restarts, so that D-240 matches the final attempt.
- **D-245:** A timeout is **not** retried: it notifies immediately. A 4 h hang must not turn into 12 h or overlap the next night's timer. Research picks the mechanism (e.g. a restart condition that excludes timeouts) and the VM test proves it.
- **D-246:** The de-dup fingerprint is a hash of the sorted failure codes (escalated standing codes included), the sorted failed order IDs and the systemd result class. Unescalated standing actions and timestamps are excluded. On a stale record it is the systemd result class alone.
- **D-247:** The default re-notify interval is **3 days**, configurable (e.g. `notify.renotifyInterval`).
- **D-248:** A healthy run in between resets de-dup. If `last_success` in the record is later than the last confirmed send, the failure emails immediately whatever the interval. No success or recovery email is ever sent.
- **D-249:** Only a confirmed send (a successful `Message.send()`, i.e. HTTP 202) updates the de-dup state. A failed send logs a closed `notify_send_failed` line to the journal, exits non-zero, and leaves the state untouched, so the next failure tries again. If de-dup itself errors (an unreadable or malformed state file), the email is still sent (NOTIF-03).

### Credential cutover and acceptance (CRED-02)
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

</decisions>

<canonical_refs>
## Canonical References

**Downstream agents MUST read these before planning or implementing.**

### Phase scope and requirements
- `.planning/ROADMAP.md` §"Phase 13: Scoped Credential and Failure Email": goal, five success criteria, research flag
- `.planning/REQUIREMENTS.md`: CRED-02, OPS-05, NOTIF-01, NOTIF-02, NOTIF-03, MOD-06; Out of Scope rows (success emails, tenant-wide credential, journal text in email)
- `.planning/PROJECT.md`: Constraints and Key Decisions (D-226 opnix, failure-only email)

### Prior phase contracts
- `.planning/phases/11-packaged-scheduled-run/11-CONTEXT.md`: D-194..D-209 (exit contract, standing set, `last-run.json` schema v1, `run_finished` content class)
- `.planning/phases/12-nixos-module/12-CONTEXT.md`: D-217..D-235 (unit, wrapper, secrets, timeout 4 h, `postgresql.target`, 0640 modes)

### Research
- `.planning/research/SUMMARY.md`: Mail.Send topology (superseded by CRED-02's single registration), notify-unit pattern, confidence notes
- `.planning/research/ARCHITECTURE.md` §2 "Failure email": `OnFailure=` vs in-process, `GraphMailer` sibling, `Message.send()` behaviour
- `.planning/research/FEATURES.md`: `Restart=on-failure` on oneshot, de-dup, `MONITOR_*`, RBAC propagation
- `.planning/research/PITFALLS.md` Pitfall 3: Entra and RBAC grants are a union; never describe the old credential as scoped
- Microsoft Learn, "Role Based Access Control for Applications in Exchange Online" (https://learn.microsoft.com/en-gb/graph/auth-limit-mailbox-access): `Test-ServicePrincipalAuthorization`, propagation delay

</canonical_refs>

<code_context>
## Existing Code Insights

### Reusable Assets
- `vicmap_acquire/graph.py` (`GraphMailbox`): credential env reading, `account_factory` injection, mailbox pinned from `vicmap.toml`. Reuse the pieces; do not extend or subclass it.
- `vicmap_acquire/scheduled_state.py`: `LAST_RUN_KEYS`, `build_last_run`/`write_last_run`, `_write_json_atomic`, `read_last_success`, and the validated `standing.json` reader. These are the model for both the invocation-ID field and the de-dup state file.
- `vicmap_acquire/evidence.py`: closed `Stage`/`ReasonCode` enums, `_require_closed`, `_sorted_unique`, `_require_utc_timestamp`. The email may only re-render values that re-validate here.
- `vicmap_acquire/config.py`: `_strict_email`, the exact-key section loaders and `_OPTIONAL_SECTIONS` for an optional `[notify]` section.
- `nix/secrets.nix`: the single secret map, already pointing at `vicmap_database_365_credentials`. A grep on 2026-12-14 found no `o365_app_credentials` in `nix/`, `flake.nix`, `*.py`, `vicmap_acquire/` or `tests/`.

### Established Patterns
- Differential/fuzz oracles for any visibility or redaction logic (project Key Decision; see the Phase 6, 9 and 10 oracles).
- Atomic writes (temp file, fsync, rename, then fsync of the directory) and fail-closed validated reads for state files.
- Live tests skip, never fail, when their env is unset (`tests/test_batch_live.py`, `tests/test_audit.py`).
- One Nix definition shared by the service and the wrapper (D-217), so the notify unit should take its hardening and secret source from the same definition.

### Integration Points
- `nix/module.nix`: add the notify unit, `onFailure` on the service, `Restart`/`StartLimit*`, the recipients assertion that rejects the mailbox address, and `notify.*` options.
- `nix/vm-test.nix` / `nix/checks.nix`: VM proof for MOD-06 (`OnFailure=` fires once after retries; a timeout does not retry) and for the notify unit without real Graph.
- `run_scheduled.py` / `vicmap_acquire/scheduled.py`: write `INVOCATION_ID` into `last-run.json` (D-240).
- New `notify_failure.py` CLI (packaged as `vicmap-notify-failure`, D-212 naming) plus `vicmap_acquire/notify.py`.

</code_context>

<specifics>
## Specific Ideas

- Example subject: `[vicmap-database work] Scheduled run failed: step_failed`.
- Example systemd line: `systemd: exit-code, status 1`.
- The standing-actions section heading should make clear these are not failures, e.g. "Also outstanding (not failures)".

</specifics>

<deferred>
## Deferred Ideas

- Revoking or retiring the old `o365_app_credentials` secret: outside this repo's control, because the registration belongs to another application.
- Server-side attestation that the work server's opnix config references only the new item: not chosen as a requirement here.
- Splitting `run_scheduled`'s exit codes into transient and deterministic classes so that systemd skips pointless retries. Not discussed; possible future refinement.

</deferred>

---

*Phase: 13-scoped-credential-and-failure-email*
*Context gathered: 2026-12-14*
