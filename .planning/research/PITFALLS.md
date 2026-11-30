# Domain Pitfalls

**Domain:** Adding unattended scheduling (NixOS module, systemd timer, secrets, failure email, retention, DB-disk check, resolved orders, DB bootstrap) to an existing Python/Nix Vicmap to PostGIS pipeline
**Milestone:** v0.3 Scheduling (supersedes the v0.1 pitfalls file; v0.1/v0.2 pitfalls are closed and archived under `.planning/milestones/`)
**Researched:** 2026-11-30
**Overall confidence:** HIGH for repo-derived and official-doc claims, MEDIUM where marked

Confidence tags: **[HIGH]** read in this repo's code or in official docs fetched this session (Microsoft Learn, PostgreSQL docs, systemd man pages, the opnix module source); **[MED]** established systemd/NixOS behaviour from experience that was not re-verified this session; **[LOW]** inference, verify empirically before relying on it. Items tagged "verify" should become a live check or a Nix `checks` derivation, not an assumption (this project's rule: measure, do not assert).

Phase labels below are suggestions. v0.3 numbering continues from 11, so "Packaging" means whichever phase builds `packages.default` plus the module skeleton.

---

## Critical Pitfalls

Mistakes that cause a rewrite, a credential exposure, or silent data loss.

### Pitfall 1: A secret reaches `/nix/store` (or argv) through a path nobody thought of
**What goes wrong:** The store is world-readable and permanent. The obvious leaks (a password in `settings`) are the least likely. The realistic ones:
- `environmentFile` typed as `lib.types.path`. In a flake, a path literal such as `./vicmap.env` is copied into the store at eval time. Use `types.str` (or `pathWith { inStore = false; absolute = true; }`) and add an assertion that the value does not start with `/nix/store`.
- `serviceConfig.Environment = [ "VICMAP_DB_PASSWORD=..." ]` or `environment.X = ...`. The values land in the unit file in the store and in `systemctl show`, which any local user can run.
- Reading a secret at eval time (`builtins.readFile`, `builtins.getEnv`). This bakes it into a derivation. From opnix, take only the *path string* (`config.services.onepassword-secrets.secretPaths.<name>`), never its contents.
- Provisioning SQL (999.2) rendered with `pkgs.writeText` and a substituted `PASSWORD '...'`. The current `db/provision_vicmap_loader.sql` literally carries `REPLACE_WITH_1PASSWORD_VALUE`, so automating it invites exactly this substitution.
- A new notify step that calls `curl -H "Authorization: Bearer $TOKEN"` or passes a client secret as an argument. argv is visible in `/proc/<pid>/cmdline`, `ps` and `systemctl status`.
- Adding a `settings.notify.client_secret` key "just for convenience".

**Why it happens:** `settings` is a free-form attrset that renders to TOML, so anything typed there is public. The repo's rule (D-58) is that no credential key exists in `vicmap.toml`, but a Nix module is a new place to break it.
**Consequences:** Tenant-wide `Mail.Read` secret, loader and reader DB passwords, or the send credential become readable by every local user and every cache that substitutes the closure. Rotation is the only fix.
**Prevention:**
- The module exposes secrets only as paths (`environmentFile`, or opnix `templates`/`secretPaths`). Give `settings` a submodule type that rejects keys matching `secret|password|token|key` rather than using an open freeform type.
- For opnix, render one KEY=VALUE env file with `services.onepassword-secrets.templates` and `placeholder`. The store only ever holds the `op://` reference and a hash placeholder. [HIGH, from the opnix module source]
- Bootstrap SQL reads the password at run time (`\getenv` in psql 15+, then `:'var'`), never `-c "...PASSWORD '...'"` and never `--set` with the value in argv. Also note PostgreSQL writes `CREATE/ALTER ROLE ... PASSWORD` statements into the server log under `log_statement = ddl/all`; prefer `\password` or a pre-hashed SCRAM verifier. [MED]
- Add a flake `checks` derivation that builds the example host config, greps the resulting unit files and rendered TOML for the high-entropy test values, and fails the build on a hit. Pair it with an assertion that no `op://` value resolved to plaintext.
**Detection:** `nix path-info -r` on the system closure, then `grep -rE 'O365_AUTH_SECRET|VICMAP_.*PASSWORD|Bearer' /nix/store/*vicmap*`; `systemctl show vicmap-database.service -p Environment` must show no secret.
**Phase:** Packaging/module (first phase). Block merge on the grep check.

### Pitfall 2: The rendered TOML lives in the store, and the app's own invariants reject it
**What goes wrong:** `vicmap_acquire/config.py` resolves `output_dir`, `run_dir` and `report_dir` against `path.parent.resolve()` and requires the result to stay **under the config file's directory** (`config_root not in output_dir.parents` raises `config_invalid`). Render the TOML with `pkgs.formats.toml` or `environment.etc."vicmap.toml"` and the config root is `/nix/store/...` (or, for an `/etc` symlink, `.resolve()` follows the symlink into the store). Every run then fails `config_invalid`, or tries to create `artifacts/` in a read-only store.
**Related traps in the same code:**
- `run_baseline.py` and `check_baseline.py` default `--config` to `Path("vicmap.toml")`, which is relative to the **cwd**. Under systemd the cwd is `/`.
- Key sets are strict (`set(inventory) != _INVENTORY_KEYS` gives `config_invalid`). A module that emits an extra default key, or omits a required one, breaks the load. `free_space_check_paths` and `min_free_bytes` must be set together or not at all. Nix drops `null`, so `null`-to-omit is fine, but a default for only one of the pair is not.
- `free_space_check_paths` and `operator_zips.drop_dir` must be absolute and existing at load time. A mount that is not ready makes the whole unit fail at config load.
**Prevention:**
- Render to the store, then have `ExecStartPre=` `install -m 0640 -o <user> <store toml> $STATE_DIRECTORY/vicmap.toml` (always overwrite, atomic via `install`), and pass an absolute `--config $STATE_DIRECTORY/vicmap.toml`. A symlink does **not** work because of `.resolve()`. Set `WorkingDirectory=` to the state directory as a second guard.
- Alternatively change the app: add one explicit absolute `state_dir` and keep the "outputs under root" check against that. This is a code change with test-vocabulary implications (Pitfall 15), so prefer the `install` approach unless it proves awkward.
- Build the module's defaults from the repo's tracked `vicmap.toml` (`builtins.fromTOML` plus `recursiveUpdate`), and add a `checks` derivation that runs the real `load_config` on the rendered TOML. This is the same "oracle independent of the code under test" rule as elsewhere in the project.
- Add `RequiresMountsFor=` for the state dir, drop folder and any `free_space_check_paths`.
**Detection:** First run exits with `config_invalid` immediately; a `find /nix/store -name 'artifacts*'` attempt; `EROFS` in the journal.
**Phase:** Packaging/module.

### Pitfall 3: `Mail.Send` as an application permission is "send as anyone in the tenant"
**What goes wrong:** Microsoft's own description of the permission is "send mail as any user without a signed-in user." The existing credential is already tenant-wide `Mail.Read` (known, accepted, recorded in the project). Granting `Mail.Send` in Entra to the same app makes that one secret able to read **and** impersonate-send from every mailbox, including the MFA inbox and the receipt-tracking inbox. A leak of the single secret then becomes a phishing and exfiltration tool.
**What is verified** (Microsoft Learn, "Role Based Access Control for Applications in Exchange Online", page updated 2026-10-27) [HIGH]:
- RBAC for Applications **replaces** Application Access Policies. App Access Policies constrain *only* permissions consented in Entra; RBAC assignments are an independent grant, and the two are **additive (a union)**. So if `Mail.Send` stays consented tenant-wide in Entra, adding a scoped RBAC `Application Mail.Send` assignment gives no scoping at all. Remove the Entra consent.
- Changes are subject to a permission cache of **30 minutes to 2 hours**, "depending on the app's recent usage"; an active app keeps its cache alive up to 2 hours. `Test-ServicePrincipalAuthorization` bypasses the cache and excludes Entra grants, so it says what Exchange will do eventually, not what the app can do now.
- "Exclusive management scopes don't restrict app access."
- Scoping is on the **mailbox the app acts as** (the sender), not on recipients. It does not stop the app mailing arbitrary external addresses. (A Microsoft Q&A answer suggests a mail-flow rule for recipient limits; that source is not official, so treat it as [MED] and test it.)
**Why it happens:** The "easy" path (add `Mail.Send` to the existing app registration in the Entra portal, grant admin consent) works instantly and is what most tutorials show. The scoped path has a multi-step Exchange PowerShell workflow and a propagation delay that makes a first test look broken.
**Prevention (recommend this to the operator for sign-off):**
1. Register a **separate app** for sending, with its own secret, so the batch process (which parses untrusted archives through GDAL) never holds a send-capable credential, and the read secret cannot send.
2. Send from a **dedicated shared mailbox** (for example an alerts mailbox), not from `automations@`. The management scope is then exactly that one mailbox, and the monitored inbox is never the sender (see Pitfall 5).
3. Grant it only via Exchange RBAC: `New-ServicePrincipal`, `New-ManagementScope` on that one mailbox, `New-ManagementRoleAssignment -Role "Application Mail.Send"`. Do **not** consent `Mail.Send` in Entra. Use the ObjectId from *Enterprise applications*, not from *App registrations* (the docs warn they differ).
4. Add an Exchange transport rule limiting that mailbox's outbound recipients to the operator's domain (verify it works; MED).
5. Do not "fix" the Mail.Read tenant-wide gap in this milestone, but note that the same RBAC mechanism could scope it later (migration steps are in the same doc). The verification record must keep saying "read-only but tenant-wide" for Mail.Read. Never write that the credential is scoped to one mailbox (standing project rule).
**Verification record, honestly:**
- Run `Test-ServicePrincipalAuthorization -Resource <other mailbox>` and expect `InScope = False`.
- After waiting out the cache, do a live negative probe: attempt a send *as* a harmless other mailbox to the operator's own address, and expect 403. A success would be a real (harmless) email and a failed gate.
- Record the Entra "API permissions" screen showing no `Mail.Send`.
- Do not mark verified on the first successful send. Success right after assignment may be Entra consent, and a 403 right after assignment may just be the cache.
**Detection:** 403 `ErrorAccessDenied` for up to 2 hours after a correct assignment (cache); a send as a *wrong* mailbox that succeeds (Entra consent still present).
**Phase:** Notification. **Needs operator sign-off and Exchange admin action; schedule it first, because of the 30 min to 2 h cache, and do not let it block packaging.**

### Pitfall 4: The failure path shares fate with the failure, and a hung run never notifies at all
**What goes wrong:**
- `Type=oneshot` has no start timeout by default. A hung download, a hung `ogr2ogr`, or a PostgreSQL lock wait leaves the unit "activating" forever. The timer then never starts another run (the start job merges with the running one), and `OnFailure=` never fires because the unit never *fails*. The pipeline silently stops, with no email. The app has per-request and per-statement timeouts (60 s reads, 3600 s statements) but no whole-run bound.
- The common failure causes (Graph outage, expired app secret, DNS or Tailscale down) are also what stops the notifier from sending. The system is quietest exactly when it is most broken.
- Email sent from inside the main process (a wrapper that catches the exception) cannot report an OOM-kill, `SIGKILL`, or a timeout. Only systemd can.
**Prevention:**
- Set `TimeoutStartSec` (generous: the first baseline is about 28 GB and takes hours; measure it, do not guess) and keep the app's lock semantics so a SIGTERM kill is clean. The `flock` is released on process death, so no stale-lock cleanup is needed.
- Use `OnFailure=vicmap-database-notify.service` as a separate unit so systemd-level failures (timeout, oom-kill, signal) are covered. systemd passes `MONITOR_SERVICE_RESULT`, `MONITOR_EXIT_CODE`, `MONITOR_EXIT_STATUS` and `MONITOR_UNIT` to the `OnFailure` unit (systemd 249+; verify on the pinned nixpkgs). Use these closed values, not journal text, as the email's cause line.
- The notify unit must **not** itself have `OnFailure=` (no loop). A failed notifier must be loud: non-zero exit, a closed-vocabulary event (`notify_failed` with a reason such as forbidden, throttled, unavailable, auth), and a visible `failed` unit state.
- Accept and document the residual risk: with failure-only email and no success email (out of scope by decision), a dead notifier plus a failing batch is silent. Cheap mitigation that does not violate "no success emails": write a `last_success` timestamp into the state directory and log it in the journal, so any monitoring the operator already has can alarm on staleness.
**Detection:** `systemctl list-timers` shows the service "activating" for many hours; `last_success` older than the schedule interval.
**Phase:** Scheduled-run unit (timeout, exit contract) and Notification (OnFailure unit).

### Pitfall 5: The failure email leaks data the redaction design exists to prevent, or feeds back into the inbox scan
**What goes wrong:**
- Building the body from `journalctl -u ... -n 50` or `systemctl status`. The journal carries ogr2ogr stderr, Python tracebacks (paths, DB host, SQL fragments), systemd lines, and argv. It is the unredacted side of the system. The evidence module (`evidence.py`, 24 stages and 93 reasons, regex-bounded safe scalars) exists precisely so *only* its events cross the boundary.
- Even the closed events render `database_identity.host` in clear. A tailnet hostname in an email that lands on phones, in Exchange retention and legal hold, and possibly gets forwarded, is a disclosure the journal does not have.
- Putting raw Graph error JSON into the email or the log. A Graph 403 body can contain tenant and app identifiers and request IDs.
- HTML bodies (injection of any untrusted text, such as an email subject, into markup).
- **Self-feeding:** the monitored inbox is `automations@`. If the failure email is sent *from* or *to* that mailbox, the inventory scan reads it back. A subject or body containing order IDs or "Order ... ready" text can create phantom order references (the project already met this class: SFVT7C was a phantom ID belonging to another order). It would be untrusted-sender, informational only, but it pollutes the report and the operator-actions list.
**Prevention:**
- Build the body from an **allow-list**: parse the invocation's JSONL events (`_SYSTEMD_INVOCATION_ID=` filter), re-validate each line with the existing `evidence.py` validators, drop anything that does not parse, and render only {run id, stage, reason code, order id, counts}. Omit host, paths and DB identity entirely. Plain text, constant subject prefix plus reason class, no order IDs in the subject.
- Graph error handling maps to closed reason codes; never log or mail the response body.
- `saveToSentItems = false`; send from the dedicated alerts mailbox to a recipient that is not the monitored mailbox, and give the sender a subject that cannot match the ready-subject parsers.
- The notifier needs journal read access (`SupplementaryGroups=systemd-journal`) if it reads the journal at all. Prefer having the main unit write its run's event lines to a state-dir file (mode 0640) that the notifier reads, which avoids the journal-group grant entirely.
- Test it like the rest of the project: a differential or fuzz test that injects secrets, paths, hostnames and tracebacks into the event stream and asserts none appear in the rendered body.
**Detection:** A planted marker string in a deliberately failing test run showing up in the mail; phantom order IDs or "untrusted reference" rows appearing in the next inventory report.
**Phase:** Notification.

### Pitfall 6: Email storms and permanent nagging from standing conditions
**What goes wrong:** A daily timer plus a persistent failure equals a daily email forever. Worse, many "failures" here are not failures but standing conditions:
- An expired order awaiting an operator zip, or a cancelled order, keeps `run_baseline.py`/`check_baseline.py` non-zero (verify the exact exit contract: they return 1 for failed or skipped orders, and likely for outstanding operator actions). That is exactly why 999.3 exists, and it means resolution and email policy are coupled.
- A manual operator run, or a stuck prior run, makes the timer's run exit with `batch_lock_held`. That is benign and must not look like a failure.
- `Persistent=true` plus a reboot at 2 am fires a catch-up run at boot, before Tailscale or opnix is ready (Pitfall 9). Every reboot then mails a bogus failure.
- The first-ever run on a fresh server downloads everything and can legitimately skip orders for disk space.
**Prevention:**
- Define an exit contract before wiring email: success; hard failure (mail); standing operator action (journal only, a once-per-N-days digest at most); lock held (distinct code such as 75/`EX_TEMPFAIL`, listed in `SuccessExitStatus=` or handled as skip, escalating only if it persists across several runs).
- Dedupe on a **fingerprint** of the failure class (stage, reason, order id set) in a state-dir file: send on first sight, on change, and again after a cool-off (for example 7 days), never every run. The dedupe state must **fail open**: unreadable or corrupt state means send.
- Rate limit sends in the notifier itself so a restart loop cannot generate a storm (Exchange Online caps messages per minute and per day per mailbox; a runaway loop hits it and blocks legitimate alerts).
- Do not run the first baseline from the timer. Do it by hand, watching it, then enable the timer. A `Persistent=true` timer that starts with no stamp file may trigger immediately on activation; verify, and gate `scheduler.enable` behind a deliberate operator step.
**Detection:** More than one email per day with the same fingerprint; an email within minutes of boot.
**Phase:** Scheduled-run unit (exit contract) before Notification; resolved-order phase (standing conditions).

### Pitfall 7: Retention deletes the only copy, or a zip that is being ingested
**What goes wrong:** 999.6 prunes `artifacts/superseded-<ts>/`. Failure modes specific to this system:
- **Only copy.** DataShare links live about 15 days (D-109). For an order whose link has expired, the zip in `artifacts/` (or in a superseded dir) may be the only surviving copy; re-download is impossible and an operator must re-supply it. "Keep the last N per order" counted wrongly, or counted by mtime, can delete the newest.
- **mtime is not identity.** Rsync, restore from backup, or a copy resets mtimes. The superseded directory name is `superseded-<supplied_at, microsecond UTC>`; order by the parsed timestamp and the order ID in the sidecar, never by file mtime.
- **Pairs.** A zip and its provenance sidecar are one unit (SHA-256, source). Deleting one half leaves a sidecar with no zip (misclassified later) or a zip with no provenance (refused by the "trusted inbox evidence plus provenance" rule).
- **Race with ingest.** `ingest_zip.py` creates the superseded directory exclusively and removes it again if empty (WR-02 rollback). A retention pass during that window deletes a directory ingest still expects or is writing into.
- **Active zip.** The current `artifacts/Order_X.zip` is what a re-run's SHA comparison and the audit rely on. It must never be a candidate, however many superseded copies exist.
**Prevention:**
- Candidates are **only** entries inside `superseded-*` directories. Never touch top-level `Order_*.zip`.
- Keep at least N per order *and* never delete the latest superseded generation of an order whose link is expired or that has no published marker.
- Take the same `.batch.lock` (`runlock.acquire_run_lock`) for the whole pass, and treat `batch_lock_held` as "skip this time", not as a failure.
- List-only by default in a new CLI (the repo's convention, see `prune_staging.py`); the scheduled unit passes the explicit flag. Delete pair-wise, sidecar last, and emit one closed-vocabulary event per deletion.
- Run only **after** a batch that exited cleanly. Never prune after a failed run, because the failed order may still need its zip.
- Verify with a fixture of real-shaped directories plus an independent oracle that recomputes the keep set, in the project's differential-testing style.
**Detection:** A report line "expired, needs operator zip" for an order that was previously loaded; sidecar-without-zip pairs.
**Phase:** Retention/pruning.

### Pitfall 8: Automating `prune_staging.py` destroys diagnostic evidence and its guarantees
**What goes wrong:** `prune_staging.py` is documented as *"It is never run automatically"* (D-168). The schedule now runs it. Each failed or interrupted run leaves `<target>_<run_ts>` staging tables on the **database server's** disk (a full copy of a layer plus indexes) — the very thing D-174 run 1 filled the drive with. But those tables are also the only evidence for why a load failed, and a table staged by hand may still be waiting for `publish_order.py`.
**Prevention:**
- Run it strictly after the batch in the same unit, as its own step. It takes the file lock, then the DB lock, and a running batch makes it refuse, so ordering within the unit matters and a concurrent manual run turns into a skip.
- Use an `--older-than` large enough (for example 7d, bounded by its existing 1h minimum) that the operator can read the failure email and inspect the table first. Never 1h.
- Emit one event per drop into the journal so "what got pruned" is auditable; keep its existing refusals (`kept_published`, `kept_not_generated`, `kept_too_recent`).
- Do not make prune a precondition of the next run's success; a prune failure should be a separate, lower-severity condition from a load failure.
**Detection:** A failure email whose referenced staging table is already gone; a prune step failing with `batch_lock_held` on every run.
**Phase:** Retention/pruning (same phase as Pitfall 7).

### Pitfall 9: Boot ordering. Secrets, network and Tailscale are not ready when the timer fires
**What goes wrong (each verified or standard):**
- **opnix does not fail when the token is missing.** In the opnix module's `opnix-secrets.service` script, a missing token file prints a warning and `exit 0` ("Using existing secrets, skipping updates"), so the unit is "active" with no secrets written. A dependent unit ordered `After=opnix-secrets.service` starts happily with no env file. [HIGH, module source on main; the locked rev may differ slightly, so verify against the locked version]
- It is `Type=oneshot`, `RemainAfterExit`, `After=network-online.target nss-lookup.target`, and on failure retries every 15 minutes with `StartLimitBurst=2` per hour; after two failures it stays failed until someone intervenes. [HIGH]
- `After=network-online.target` without `Wants=network-online.target` does nothing. You need both.
- `network-online.target` only means something if a wait-online service is enabled (systemd-networkd-wait-online or NetworkManager-wait-online). It does **not** wait for the tailnet. A MagicDNS name or a tailnet route to the DB may not exist for several seconds after `tailscaled.service` has started. The app's `connect_timeout_seconds = 10` fails fast with no retry.
- A NixOS timer needs `wantedBy = [ "timers.target" ]`; defining `systemd.timers.X` alone does not enable it across reboots. [MED]
- `Persistent=true` fires a missed run right after boot (see Pitfall 6). With an impermanent or tmpfs root, the stamp file in `/var/lib/systemd/timers/` is lost every boot, so every boot looks "missed".
**Prevention:**
- Main unit: `After=` **and** `Wants=` for `network-online.target`, `opnix-secrets.service` (when the opnix integration is on) and `tailscaled.service` (when the DB host is on the tailnet), plus `RequiresMountsFor=`.
- Use `EnvironmentFile=/path` **without** the `-` prefix, so a missing or unreadable file fails the unit loudly ("If the file does not exist, cannot be read, or contains invalid content, the service will fail to start", systemd.exec). Never `-`.
- Add a bounded `ExecStartPre=` readiness wait (poll DB reachability for up to a few minutes, then fail with a clear closed reason) instead of `Restart=on-failure`, which would re-run an hours-long batch.
- Check env file *content* too (the required variable names are present, non-empty) before the batch starts, since a present-but-empty file passes the systemd check.
- Add `RandomizedDelaySec` modestly; do not stack timers at the same minute as the opnix polling interval if polling is enabled.
**Detection:** A failure email at boot minutes; `O365_AUTH_SECRET` unset errors; journal "Token file ... does not exist" from opnix.
**Phase:** Module + scheduled-run unit.

### Pitfall 10: The DB-disk check (999.5) cannot be built the way the backlog item imagines
**What goes wrong:** The backlog suggests a `pg_ls_dir`/`pg_stat_file` helper granted by the operator. Verified against the PostgreSQL docs [HIGH]:
- **No SQL function reports filesystem free space.** `pg_ls_*` return names, sizes and mtimes; the size functions report space *used*. So `pg_ls_dir`/`pg_stat_file` cannot answer "will this order fit".
- `pg_ls_dir`, `pg_stat_file`, `pg_read_file` are superuser-only by default and need an explicit `GRANT EXECUTE`. The docs warn such grants let the grantee read what the server process can read, bypassing database checks. Granting them to `vicmap_loader` would undermine the least-privilege design the privilege preflight proves (it rejects a superuser loader).
- `pg_monitor` (= `pg_read_all_settings` + `pg_read_all_stats` + `pg_stat_scan_tables`) does **not** include `pg_ls_dir`. It does grant `pg_ls_waldir`, `pg_ls_tmpdir` and `pg_ls_logdir` by default, which is useful for measuring WAL growth, not free space. `pg_database_size()` needs only `CONNECT`.
- **A local `statvfs` of a configured path on a remote server measures the wrong disk**, a false assurance (the same trap as the WSL virtual-disk finding in review WR-02). `host = "127.0.0.1"` is not proof of locality: it can be an SSH or Tailscale forward, a WSL port-forward, or a container.
- WAL and tablespaces may live on a different filesystem from the data directory. A 28 GB COPY also writes WAL.
**Prevention (choose by measurement, not assertion):**
1. **Local server:** an explicit operator opt-in (`database_local = true` plus the data-directory and `pg_wal` mount paths), never inferred from the host string, using the existing `free_space_check_paths` machinery. `SHOW data_directory` is readable with `pg_read_all_settings`.
2. **Remote server:** pick one deliberately and document the trade-off: a budget model (`max_database_bytes` vs `pg_database_size()` plus a growth estimate; needs no new privilege but is not free space), or a tiny server-side agent/function installed by the operator (a SECURITY DEFINER function backed by an extension such as `system_stats`, or an SSH forced command running `df`). Each adds an operator step; none is free. Measure the real order sizes first: the swap holds old and new tables at once, so peak is roughly the existing published size plus the staging copy.
3. **Fail closed, but distinguish causes.** "Check enabled but unprovable" (permission denied, function missing) skips the order with its own closed reason, separate from "insufficient space", so a broken check does not email as a disk emergency every day (Pitfall 6). Keep the existing `database_free_space: "not_checked"` as the explicit disabled state.
**Detection:** Check passes while the DB server's disk is full (client-side measurement); `permission denied for function pg_ls_dir`.
**Phase:** DB-disk check. **Likely needs its own research or a spike**: the design choice is operator-visible.

### Pitfall 11: Operator-resolved annotations (999.3) hide evidence or change decisions
**What goes wrong:**
- **Keyed by order ID alone.** An order number stays stable across updates (project context). A "cancelled" order that later receives a genuine ready email would stay hidden forever. Likewise the phantom `SFVT7C` to `93UG5K` case is about *a specific message*, not an order.
- **Resolution influences behaviour.** If resolution suppresses processing, an untrusted-sender message could drive it (D-95), or a resolved order silently drops out of the denominator of `check_baseline`'s 28/28 verdict and the verdict stops proving completeness.
- **Free-text reasons.** A free-form note breaks the closed-vocabulary, redacted event design and could carry secrets or paths into reports and email.
- **Unaudited.** No who, when or why; edits live in the Nix store (needs a rebuild, no timestamp) or in a file nobody versions.
- **Hidden rather than annotated.** The backlog constraint is explicit: it "annotates rows and never hides or rewrites the evidence."
**Prevention:**
- Bind each resolution to the **evidence it resolves** (order ID plus the specific message identity or the latest-ready-notification fingerprint and received time), so newer evidence re-surfaces the order automatically. Store it in the `vicmap_audit` schema (append-only like the other audit tables) with an operator-only write path, not in the loader's batch flow.
- Closed reason vocabulary (cancelled, other-order-mail, zip-already-held, superseded, ...), plus who and when.
- Resolution is **report-only**: the batch's decide logic must never read it. The completion verdict lists resolved orders separately ("resolved: N, reasons") and is not allowed to quietly shrink its denominator. Cover it with a mutant test (the Phase 10 12-mutant style): flipping any resolution must not change any load decision.
- Failure-email gating may consult resolutions only to *quiet standing operator-action noise*, never to suppress a hard failure.
**Detection:** A resolved order that later shows a fresh ready message and stays hidden; the 28/28 count changing with no corresponding publish.
**Phase:** Resolved-orders phase; coordinate with the exit contract from Pitfall 6.

---

## Moderate Pitfalls

### Pitfall 12: `DynamicUser` vs `StateDirectory`: ownership, `/tmp` and manual runs
**What goes wrong:**
- With `DynamicUser=` the state directory is created under `/var/lib/private` with a symlink at `/var/lib/<name>`; the UID is not stable or declared, so a drop folder, an operator group, or hand-run CLIs cannot be granted access by user name. [HIGH]
- `DynamicUser` implies `ProtectSystem=strict`, `ProtectHome=read-only`, and (current systemd) **`PrivateTmp=disconnected`**, which is a fresh **tmpfs**, RAM-backed and size-limited. Large temp files then consume memory or hit `ENOSPC` while disk is free. [HIGH, systemd.exec]
- If an existing `StateDirectory` has the wrong owner, systemd changes ownership **recursively**. With `scheduler.user` pointing at an existing user, a 28 GB tree can be re-chowned on the first start. [HIGH]
- Ownership is only fixed at the top level. If an operator runs `ingest_zip.py` or `show_audit.py` as **root** or as themselves, root-owned files appear inside `artifacts/` or `runs/`. The next scheduled run then fails with `EACCES`; and the run lock (mode `0600`, `O_NOFOLLOW`) becomes `batch_lock_unavailable` (distinct from "held").
**Prevention:**
- Use a **static system user and group** created by the module (`isSystemUser`), `StateDirectory=vicmap-database`, `StateDirectoryMode=0750`, `UMask=0027`, not `DynamicUser`. Expose `scheduler.user` as that user by default and document that pointing it at a login user chowns the tree.
- Ship a wrapper for hand-run CLIs that runs as the service user with the same environment (for example through `systemd-run --pipe --wait -p User=... -p EnvironmentFile=... -p StateDirectory=...`), and document "never run these as root".
- Drop folder: make it group-writable with setgid for a `vicmap-drop` group (or an ACL) so operators can drop and the service user can read and delete (D-136 removes ingested files). Have operators write to a `.part` name and `mv` into place; a half-copied `Order_<ID>.zip` would otherwise be picked up mid-copy.
- Set `TMPDIR=$STATE_DIRECTORY/tmp` explicitly. This repo's own `tempfile` uses appear to use same-directory temp files (verify), so the larger risk is GDAL and Python defaults.
**Detection:** `EACCES` in the journal after any manual run; `df /tmp` inside the unit; `batch_lock_unavailable`.
**Phase:** Module + scheduled-run unit.

### Pitfall 13: Sandboxing breaks GDAL, PROJ or the drop folder
**What goes wrong:**
- `ProtectSystem=strict` makes everything read-only except `ReadWritePaths=` and the state dir. A drop folder, a `free_space_check_paths` mount or a report directory outside the state dir is then unwritable. [HIGH]
- `ProtectHome=true` hides `/home`; a drop folder there looks "not configured" or missing.
- A `ReadWritePaths=` entry for a path that does not exist yet fails the namespace set-up (exit 226/NAMESPACE); use the `-` prefix only for genuinely optional paths, and prefer `RequiresMountsFor=`.
- `MemoryDenyWriteExecute=true` is a common hardening default that can break Python extension and BLAS/JIT paths. Do not enable it without a full live run of the 28-order baseline. [MED]
- `RestrictAddressFamilies` must include `AF_UNIX` (a local PostgreSQL over a socket), `AF_INET`, `AF_INET6`, and, as cheap insurance for name resolution, `AF_NETLINK`. [MED]
- A too-low `MemoryMax` surfaces as an `oom-kill` of `ogr2ogr` on large layers. The loader already handles the failure path but the cause is a unit setting.
**Prevention:** Start from a modest baseline (`NoNewPrivileges`, `PrivateTmp=true`, `ProtectSystem=strict`, `ProtectHome=true`, `ProtectKernel*`, `RestrictSUIDSGID`, `LockPersonality`) and ratchet up, running the **live 28-order tier** after each tightening (not just unit tests). Check with `systemd-analyze security` for a score, but treat the score as a hint. Run one real load in the final sandbox, as the project's own live-verification rule requires.
**Detection:** `Read-only file system`, `Permission denied` on the drop folder; exit status 226.
**Phase:** Scheduled-run unit.

### Pitfall 14: GDAL, PROJ and importability only work inside the devShell
**What goes wrong:**
- `PROJ_DATA` is exported only in the devShell `shellHook` (the merged directory with `proj.db` plus the vendored ICSM grid). A systemd service has no such variable. Without it the transform may fall back to PROJ's own data (no grid) or fail, and with `OGR_CT_ONLY_BEST=YES` / `ALLOW_BALLPARK=NO` (D-51) the first mixed-CRS load hard-stops. The earlier finding stands: a colon-joined `PROJ_DATA` list does **not** work; it must be the single merged directory.
- `ogr2ogr` and `ogrinfo` are called **by name** (`staging.py`, `discovery.py`), so they must be on the unit's `PATH`. Units get a minimal `PATH`; use `systemd.services.<n>.path = [ gdal ]` or a wrapper that sets `PATH`.
- Entry points are top-level scripts that import a sibling top-level module (`prune_staging.py` does `import read_mailbox`). Tests run from the repo root, so the cwd on `sys.path` masks a packaging gap that only appears once installed.
- `GDAL_DATA` is a separate variable. Whether the nixpkgs build wraps it is unverified here; check by measurement.
**Prevention:**
- Bake the environment into `packages.default` (wrapper or `makeWrapper --set PROJ_DATA ... --prefix PATH`), so the module does not have to remember it. Expose the same merged-dir derivation to both the devShell and the package (one definition).
- Add a flake `checks` smoke test: `env -i` with a clean cwd (not the repo root), run each packaged entry point with `--help`, then run one real transform of a known GDA94 point and assert grid selection behaves as in the dev environment (this also settles the open 999.1 question once). Do this *in the sandbox* the unit will use.
**Detection:** `ModuleNotFoundError` only in the packaged build; `ogr2ogr: command not found`; transform errors naming a missing grid.
**Phase:** Packaging.

### Pitfall 15: New events, stages and reasons silently collide with the pinned vocabulary
**What goes wrong:** Evidence is a closed vocabulary pinned by tests (24 stages, 93 reasons). Notification, retention, disk-check, resolution and bootstrap all need new stages and reasons. Adding them ad hoc (free-text, or a reused wrong code) either fails the pinned tests or, worse, tempts someone to loosen the validators (the WR-06 class of bug: an under-bounded regex let unsanitized input into the event stream).
**Prevention:** Decide the new vocabulary up front per phase and update the pinned test deliberately. Every new field gets an explicit bound with a cited source (CONCERNS.md recommendation). Do not let a new notifier emit anything that bypasses `render_failure`/`render_success`.
**Phase:** every phase that adds events; call it out in each plan.

### Pitfall 16: Overlap and mid-run kills
**What goes wrong:**
- systemd will not start a `oneshot` that is already activating, so timer-vs-timer overlap is prevented; the `flock` plus the PostgreSQL advisory lock back that up. But a manual `systemctl start`, an operator CLI, or the prune step can still collide, and the loser exits non-zero (`batch_lock_held`) and looks like a failure (Pitfall 6).
- `nixos-rebuild switch` restarts a changed **running** service. For a multi-hour batch that kills it mid-load, leaves staging tables, and starts a fresh run immediately. With opnix, `services.<secret>.restart = true` (or `restartOnChange`) restarts the dependent service when a secret changes, the same hazard.
- Two hosts (dev copy and server) hitting the same DB would be covered only by the PostgreSQL advisory lock, not the file lock; keep the advisory lock mandatory.
**Prevention:** Set `restartIfChanged = false` (and `stopIfChanged = false`) on the batch service; do not list the batch unit in opnix `services` with restart on; map `batch_lock_held` to a distinct exit status; keep the unit single-instance by design; and give the operator the wrapper in Pitfall 12.
**Phase:** Scheduled-run unit.

### Pitfall 17: `CREATE DATABASE` bootstrap (999.2) specifics
**What goes wrong:**
- `CREATE DATABASE` cannot run inside a transaction block (SQLSTATE 25001), so not inside `psql --single-transaction`, not inside a `DO` block or a function, and not on a default psycopg connection (non-autocommit). It must run on a connection to `postgres` (the target does not exist yet), as a superuser or a `CREATEDB` role.
- It is not idempotent: a second run gets 42P04 (database exists). Guard it with psql's `\gexec`: `SELECT 'CREATE DATABASE vicmap OWNER ...' WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname = 'vicmap') \gexec`.
- Copying from `template1` fails if another session is connected to it.
- `CREATE EXTENSION postgis` needs superuser (or a trusted-extension setup), and `CREATE ROLE vicmap_loader` fails on re-run; the script must be idempotent without silently re-setting passwords.
- **The timer must never do this.** A bootstrap that needs a superuser credential in the unit environment widens the trust boundary of an unattended job. On a **remote** (Tailscale) DB the NixOS module on the app host cannot create the database at all.
**Prevention:** Make bootstrap an explicit, separate, operator-invoked command/unit, default off (`database.bootstrap.enable = false`). It prompts for or reads the superuser credential from a path it is given and never persists it. It is not part of `ExecStart` of the timer. Provide a precondition check (`vicmap` exists and the loader preflight passes) that fails with a clear message instead of `FATAL: database "vicmap" does not exist`. On a local NixOS PostgreSQL, `services.postgresql.ensureDatabases` is an option, but `ensureUsers` cannot set passwords, so keep password setting outside the store.
**Phase:** DB bootstrap.

### Pitfall 18: Secrets inherited by children; one env file for everything
**What goes wrong:** `staging.py` builds the `ogr2ogr` environment as `{**os.environ, "PGPASSWORD": password}`, so every secret in the process (Graph read secret, reader password) is inherited by `ogr2ogr` and `ogrinfo`, which parse untrusted archives. Adding the send credential to the same env file would put it in the same blast radius.
**Prevention:** Two env files: the batch unit gets read and DB secrets; the notify unit gets only the send credential. Optionally scrub the child environment to an allow-list in `build_ogr2ogr` (small code change). Keep `ProtectProc=invisible` and `ProcSubset=pid` so other users cannot read `/proc/<pid>/environ`. Do not add the service user to `services.onepassword-secrets.users`: that group can read the 1Password service-account token, which sees every vault item that account can (the `nixos-services` vault holds other services' secrets). [HIGH on the group behaviour; opnix module source]
**Phase:** Module/secrets and Notification.

### Pitfall 19: `EnvironmentFile` format mismatch
**What goes wrong:** systemd's `EnvironmentFile=` takes `KEY=VALUE` lines, with POSIX-like quoting; lines without `=` or starting with `#` or `;` are ignored, and the docs do not mention an `export` prefix. The devShell's `opnix env --format shell` output is `export NAME='value'`, a shell format. Reusing that file shape as a systemd env file may silently produce nothing or wrong names. (Behaviour for `export` is unverified; **verify empirically**.) The `-` prefix silently ignores *all* file errors, so a typo'd path means the unit runs without credentials (Pitfall 9). Passwords containing `$`, `\`, `#` or quotes need the right quoting.
**Prevention:** Generate the env file in `KEY=VALUE` form (opnix template), test it through a real unit that prints only variable *names and lengths*, and include a password with `$`, `#` and `\` in the test fixture.
**Phase:** Module/secrets.

### Pitfall 20: journald drops or delays the evidence
**What goes wrong:** journald rate-limits per service (default 10000 messages per 30 s). A burst of JSONL events during a big batch can be dropped with a single "Suppressed N messages" line, losing exactly the evidence the failure email is built from. Python block-buffers stdout when it is not a TTY, so a `SIGKILL` or OOM-kill loses the last events, and timestamps reflect flush time, not event time.
**Prevention:** `LogRateLimitIntervalSec=0` on the unit; `PYTHONUNBUFFERED=1` (or `flush=True` in the sink); add a `SyslogIdentifier` so the allow-list filter in Pitfall 5 is trivial; set `SystemMaxUse` for the journal if disk is a concern. Also write a per-run event file in the state dir.
**Phase:** Scheduled-run unit.

### Pitfall 21: Calendar semantics and "fortnightly"
**What goes wrong:** `scheduler.onCalendar` is a raw OnCalendar string with no skip guard. Fortnightly is not expressible directly; `*-*-01,15` is not fortnightly; time zones default to the host's, and DST shifts happen at the hour the run would be scheduled. An invalid string only fails at timer start (after deploy), not at eval.
**Prevention:** Prefer a **daily** schedule. The pipeline is idempotent (the project's stated constraint: daily retries must not duplicate completed work), so an empty run is cheap. Validate at build time (a `checks` derivation running `systemd-analyze calendar`), allow an explicit timezone suffix (for example `Australia/Melbourne`), and do not reintroduce a skip guard.
**Phase:** Module.

---

## Minor Pitfalls

### Pitfall 22: Local clutter that becomes an operational problem
**What goes wrong:** `reports/` gains a timestamped directory per run, `runs/` retains failed unpacks, `artifacts/superseded-*` grows (20 folders and about 4.9 GB after a few local days). **Prevention:** Include `reports/` in retention with a bounded age; keep failed `runs/` for diagnosis but bound them; document the expected disk budget in module docs. Note `reports/` can hold per-order data, so state-dir mode `0750` matters.

### Pitfall 23: Python bytecode, caches and `HOME`
**What goes wrong:** With no `HOME` and a read-only store, anything that tries to write a cache (`__pycache__`, PROJ user-writable directory, matplotlib-style caches) fails or warns. **Prevention:** `PYTHONDONTWRITEBYTECODE=1`; set `HOME=$STATE_DIRECTORY`; do not enable `PROJ_NETWORK` (the project vendors its grid specifically to avoid runtime outbound hosts, T-03-04).

### Pitfall 24: Graph client library vs app-only send
**What goes wrong:** Reusing `python-o365` (vendored v2.1) for sending needs the right `main_resource` for app-only auth and may carry client-side scope checks that do not match an RBAC-only grant (no Entra `Mail.Send` role in the token). **Prevention:** [LOW, verify] prefer a small direct `POST /users/{sender}/sendMail` with `requests` and an MSAL client-credential token (`.default`), which keeps the notifier tiny, independent of the read path, and easy to bound and test. Keep tokens in memory only, as the project already does for read.

### Pitfall 25: Timestamps and "first run" assumptions
**What goes wrong:** The first scheduled run after install may be the full baseline. `TimeoutStartSec` sized for a daily no-op will kill it. **Prevention:** Do the first run by hand; measure; set the timeout from a measured baseline plus margin.

---

## Phase-Specific Warnings

| Phase topic | Likely pitfall | Mitigation |
|-------------|---------------|------------|
| Packaging (`packages.default`) | `PROJ_DATA` or `PATH` missing; sibling-module import gap hidden by repo-root cwd (14) | Wrapper bakes env; `env -i` smoke test from a non-repo cwd; one transform of a known point |
| NixOS module options and settings | Secrets typed as path or put in `Environment=` (1); TOML in store vs "outputs under config root" and strict keys (2); `EnvironmentFile` shape (19) | `types.str`, assertions, install-to-state-dir, `checks` that run the real `load_config` and grep the closure |
| Secrets and opnix | Missing token exits 0 (9); service user added to opnix group (18); restart on secret change (16) | `EnvironmentFile` without `-`, content check in `ExecStartPre`, no group, no restart for the batch unit |
| Scheduled-run unit | Hung oneshot never fails (4); boot catch-up (6, 9); sandbox breakage (13); journald loss (20); mid-run restart (16); DynamicUser tmpfs (12) | `TimeoutStartSec`, `Wants`+`After`, readiness wait, `restartIfChanged=false`, `LogRateLimitIntervalSec=0`, static user, live 28-order tier in the final sandbox |
| Exit contract and standing conditions | Operator-action and lock-held look like failures (6) | Distinct exit codes, `SuccessExitStatus`, fingerprint dedupe that fails open |
| Notification (OPS-05) | Over-privileged `Mail.Send` (3); email leaks or loops into the inbox (5); notifier shares fate (4) | Separate app, dedicated shared mailbox, RBAC only with Entra consent removed, allow-list body, `OnFailure` unit, `Test-ServicePrincipalAuthorization` plus a live negative probe after the 30 min to 2 h cache |
| Retention (999.6) and staging prune | Deleting the only or active zip (7); prune erasing evidence and racing (8) | Candidates only inside `superseded-*`, pair-wise, parsed-timestamp ordering, hold the lock, run after a clean batch, 7d staging threshold |
| DB-disk check (999.5) | No SQL free-space function; grants escalate; remote statvfs lies (10) | Explicit local-or-remote mode, budget or agent for remote, fail closed with distinct reason; **spike first** |
| Resolved orders (999.3) | Hides evidence, keyed by order ID, changes verdict (11) | Evidence-bound, append-only, closed reasons, report-only, mutant test on decisions and verdict |
| DB bootstrap (999.2) | Transaction-block error, non-idempotent, superuser in timer, password in store/logs (1, 17) | Separate operator command, `\gexec` guard, `\getenv`, default off |
| Every phase adding events | Closed vocabulary pinned by tests (15) | Decide vocabulary per plan, bound every new field with a cited source |

**Research flags for the roadmap:**
- **Notification**: needs deeper research and operator action. Exchange RBAC assignment, the 30 min to 2 h cache, the transport-rule recipient limit, and the live negative probe cannot be settled from the repo.
- **DB-disk check**: needs a spike (measure what the remote and local servers can actually expose) before a plan is written.
- **Packaging and module**: standard Nix patterns, but verify empirically (`env -i` smoke test, closure grep). Little new research needed beyond the checks above.
- **Retention, resolved orders, bootstrap**: design-heavy but standard; the cautions above are the research.

## Sources

- Microsoft Learn, [Role Based Access Control for Applications in Exchange Online](https://learn.microsoft.com/en-us/exchange/permissions-exo/application-rbac) (page dated 2026-10-27): RBAC replaces Application Access Policies, additive with Entra consent, 30 min to 2 h cache, `Test-ServicePrincipalAuthorization`, exclusive scopes caveat, migration steps. HIGH.
- PostgreSQL docs, [Generic file access functions and database size functions](https://www.postgresql.org/docs/current/functions-admin.html): `pg_ls_dir`/`pg_stat_file` superuser-only, `pg_ls_waldir`/`pg_ls_tmpdir` to `pg_monitor`, no free-space function. HIGH.
- PostgreSQL docs, [Predefined roles](https://www.postgresql.org/docs/current/predefined-roles.html): `pg_monitor` membership, `pg_read_server_files` and `pg_execute_server_program` warnings. HIGH.
- systemd, [systemd.exec(5)](https://www.freedesktop.org/software/systemd/man/latest/systemd.exec.html): `EnvironmentFile` semantics, `StateDirectory` with `DynamicUser` (`/var/lib/private`, recursive chown), `DynamicUser` implications including `PrivateTmp=disconnected`, `ProtectSystem=strict` and `ReadWritePaths`. HIGH.
- opnix NixOS module (`nix/module.nix` on the `brizzbuzz/opnix` main branch, fetched with `gh`): `opnix-secrets.service` ordering, missing-token `exit 0`, retry policy, `chmod 751` output dir, token group `640 root:opnix`, `services`/`restart` options. HIGH for main; MEDIUM for the locked rev `0ea3a9e`.
- Repo: `vicmap_acquire/config.py` (config-root resolution, strict key sets), `vicmap_acquire/runlock.py`, `prune_staging.py`, `vicmap_acquire/staging_prune.py`, `vicmap_acquire/staging.py` (`PGPASSWORD`, `os.environ` inheritance), `flake.nix` (`PROJ_DATA` only in `shellHook`), `vicmap.toml`, `db/provision_vicmap_loader.sql`, `.planning/ROADMAP.md` (backlog 999.2, 999.3, 999.5, 999.6), `.planning/codebase/CONCERNS.md`, `.planning/PROJECT.md`. HIGH.
- Memory notes (`o365-credential-scope`, `measure-before-framing-options`, `differential-oracle-testing`): Mail.Read is tenant-wide and must never be described as scoped; measure before asserting; use independent oracles. HIGH (project history).
- Timer, `Persistent=`, NixOS `wantedBy = [ "timers.target" ]`, `restartIfChanged`, `OnFailure` `MONITOR_*` variables, `oneshot` timeout default, `network-online.target` semantics: established systemd/NixOS behaviour, not re-fetched this session. MEDIUM; items marked "verify" should be confirmed against the pinned nixpkgs systemd. The `gsd_run research-plan` cache seam was not used for this pass; findings came from direct doc fetches and repo reads.
