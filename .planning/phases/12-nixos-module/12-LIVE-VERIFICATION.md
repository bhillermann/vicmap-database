# Phase 12 Live Verification: SC5 on the work server

Success criterion 5 of ROADMAP Phase 12: on the real work server the wrapper
runs the CLIs as the service user against the state dir and config, shares the
lock, leaves no root-owned files, and a hand-started unit completes with journal
output and `last-run.json`, reading the inbox with the CRED-02 scoped credential.

Claude has no access to the server, its opnix token or the live tenant. The
operator runs sections 2 and 3 and pastes the output; Claude then fills section
5 from the paste only (plan 12-06 Task 3).

Recording rule for every paste and every cell below: closed-vocabulary codes,
validated order IDs, counts, exit statuses, timestamps and sha256 prefixes only.
Never a secret value, a client ID or tenant ID, a host name, a URL, a server
path beyond the fixed state-dir layout, a mail subject, sender or message ID.
`last-run.json` and `standing.json` hold only validated closed values, so they
can be pasted whole; nothing else from the journal beyond the one `run_finished`
line.

## 1. Preconditions

- [ ] The CRED-02 scoped app registration exists with `Mail.Read` granted
      through Exchange RBAC for Applications, scoped to the `automations@`
      mailbox, and the grant has propagated (30 minutes to 2 hours after the
      assignment). Phase 13 owns the formal 202/403 acceptance of the scoping;
      this run only needs the scoped registration to read the inbox (D-227).
- [ ] Its client ID, client secret and tenant ID sit in a 1Password item in the
      `nixos-services` vault that the server's opnix token can read (D-226).
- [ ] The server's local PostgreSQL already holds the vicmap baseline (D-225).
- [ ] The server already imports opnix's NixOS module and has
      `services.onepassword-secrets.enable = true` (D-226). This module never
      imports opnix itself.
- [ ] The loader and reader 1Password items at their defaults
      (`vicmap_loader_credentials`, `vicmap_reader_credentials`) exist and are
      readable by the same token.
- [ ] The nine expired orders' zips are available on the dev checkout under
      `artifacts/` (D-233).

## 2. Host configuration

In the server's own flake add this repository as an input, pinned to the rev
under test, and make it follow the server's nixpkgs only if the server already
does so for its other inputs:

```nix
inputs.vicmap-database = {
  url = "git+ssh://<this repository's git URL>?rev=<commit under test>";
};
```

In the host's NixOS configuration:

```nix
{ inputs, ... }:
{
  imports = [ inputs.vicmap-database.nixosModules.default ];

  services.vicmap-database = {
    enable = true;

    # D-226: the five secrets come from opnix files through LoadCredential=.
    # environmentFile stays unset: exactly one secret source (a module assertion
    # enforces it).
    opnix.enable = true;

    # D-227: the three O365 credentials must come from the CRED-02 SCOPED
    # registration, item `vicmap_database_365_credentials`. The module's defaults
    # (nix/secrets.nix) already point there, so no `opnix.references` override
    # is needed. The old tenant-wide item (`o365_app_credentials`) must NOT be
    # referenced. The loader and reader references are left at their defaults.
    # Override only if the scoped item lives elsewhere on this host:
    # opnix.references.vicmapDatabaseO365AuthId = "op://nixos-services/vicmap_database_365_credentials/username";

    # D-222: read last-run.json and standing.json and write drop/ without sudo.
    operators = [ "<the operator's login>" ];
  };
}
```

Notes:

- `environmentFile` is not set. Setting both it and `opnix.enable`, or neither,
  fails evaluation.
- The server already has `services.postgresql.enable = true`, so the module adds
  `After=`/`Wants=postgresql.target` to the unit by itself (D-234). Nothing to
  configure; `tailscale.enable` stays at its default `false`.
- Everything else (schedule `*-*-* 02:00:00` server local time, `Persistent=true`,
  `TimeoutStartSec=4h`, the hardening) is the module default under test.
- The operator's new group membership applies to a new login session: log out
  and in again (or use `newgrp vicmap-database`) before step 3 of the runbook.

## 3. Runbook

Do these in order, on the server. Steps 3 to 5 must finish before the timer's
first 02:00 elapse (D-225); a daytime deploy leaves hours of margin.

1. **Deploy.** `sudo nixos-rebuild switch --flake <server flake>#<host>`.
   Record the switch time: `date -u +%Y-%m-%dT%H:%M:%SZ` straight after.
2. **Timer and activation catch-up (D-225, research Pitfall 10 and A7).**
   - `systemctl list-timers vicmap-database.timer` must show the NEXT elapse at
     the coming 02:00 local time. Paste the NEXT column only.
   - `systemctl is-active vicmap-database` must print `inactive`, and
     `journalctl -u vicmap-database --since "<switch time>" -o cat | grep -c '"event":"run_finished"'`
     must print `0`. Anything else means `Persistent=true` fired a catch-up run
     at activation (A7 false): write down what you saw, then let that run end
     before step 4 and say so in the paste.
3. **D-233: seed the drop folder BEFORE the first start.** As your own login,
   with umask 022 (research Pitfall 9: under umask 0077 a dropped zip is `0600`
   and the service user, a group member and not the owner, cannot read it).
   From the dev checkout's `artifacts/` copy these nine zips into
   `/var/lib/vicmap-database/drop/`:
   `Order_1MJGW0.zip`, `Order_9MR244.zip`, `Order_AOO7CK.zip`,
   `Order_JDOV8L.zip`, `Order_L6FDRA.zip`, `Order_NV0EFW.zip`,
   `Order_RJQ9XM.zip`, `Order_RWF5Z3.zip`, `Order_ZALMZM.zip`
   (order IDs 1MJGW0, 9MR244, AOO7CK, JDOV8L, L6FDRA, NV0EFW, RJQ9XM, RWF5Z3,
   ZALMZM). Then confirm nine files, all group-readable:
   ```
   (umask 022; cp <dev checkout>/artifacts/Order_{1MJGW0,9MR244,AOO7CK,JDOV8L,L6FDRA,NV0EFW,RJQ9XM,RWF5Z3,ZALMZM}.zip /var/lib/vicmap-database/drop/)
   ls -1 /var/lib/vicmap-database/drop/
   stat -c '%a %G %n' /var/lib/vicmap-database/drop/Order_*.zip
   ```
   The `ls` must list nine `Order_*.zip` names and `stat` must show a group
   `vicmap-database` and a mode with the group-read bit (for example `644`).
4. **Hand-start the unit once.**
   ```
   START=$(date -u +%Y-%m-%dT%H:%M:%SZ); echo "start=$START"
   sudo systemctl start vicmap-database; echo "start-exit=$?"
   END=$(date -u +%Y-%m-%dT%H:%M:%SZ); echo "end=$END"
   ```
   It blocks until the cycle ends (about an hour: the first packaged cycle took
   55m41s for 4.97 GB; the unit's cap is 4 hours). Optional while it runs, see
   OBS-2 below.
5. **Evidence commands** (paste each one's output, or name the step that failed):
   - **E1 unit result:**
     `systemctl show vicmap-database -p Result,ExecMainStatus,ExecMainStartTimestamp,ExecMainExitTimestamp`
   - **E2 journal:** the count and the line itself:
     ```
     journalctl -u vicmap-database --since "$START" -o cat | grep -c '"event":"run_finished"'
     journalctl -u vicmap-database --since "$START" -o cat | grep '"event":"run_finished"'
     ```
     Paste the count and the one line (it carries closed codes and order IDs
     only). Do not paste other journal lines.
   - **E3 state files read as your own login, no sudo (D-222, D-232):**
     ```
     cat /var/lib/vicmap-database/last-run.json
     cat /var/lib/vicmap-database/standing.json
     ```
   - **E4 ownership:** `stat -c %U:%G:%a /var/lib/vicmap-database/last-run.json`
   - **E5 drop folder after the run:** `ls -1 /var/lib/vicmap-database/drop/`
   - **E6 wrapper exit statuses** (run at a terminal so the wrapper takes `--pty`):
     ```
     sudo vicmap-database show-audit; echo "show-audit=$?"
     sudo vicmap-database prune-artifacts; echo "prune-artifacts=$?"
     sudo vicmap-database show-audit --conf /etc/passwd; echo "conf-refusal=$?"
     ```
     Paste only the three `name=status` lines and the first line of any output
     (not the audit rows, which may name orders and times beyond this record's
     vocabulary). `show-audit` and `prune-artifacts` must exit with the CLI's
     own status (for a healthy run, `0`); the `--conf` refusal must exit `2`.
     (`prune-artifacts` with no flags is list mode and deletes nothing.)
   - **E7 root-owned files:**
     `sudo find /var/lib/vicmap-database -user root ! -type l`
     must print nothing. Paste "nothing" or the file names.
   - **E8 credential fingerprint (SC5-8).** Only 12 hex characters of a hash may
     leave the machine, and never the file. As root on the server, using stdin so
     the file name is not echoed:
     ```
     sudo sh -c 'tr -d "\n" < /var/lib/opnix/secrets/vicmapDatabaseO365AuthId | sha256sum | cut -c1-12'
     ```
     and, as the operator wherever the old item is readable, the same prefix of
     the OLD tenant-wide client ID (the `username` field of
     `o365_app_credentials`; `vicmap_database_365_credentials` is the NEW scoped item):
     ```
     op read "op://nixos-services/o365_app_credentials/username" | tr -d '\n' | sha256sum | cut -c1-12
     ```
     The two prefixes must differ. If the server path differs on this host,
     use the credential path `systemctl cat vicmap-database` shows in its
     `LoadCredential=` line for `vicmapDatabaseO365AuthId`, without pasting it.
   - **E9 wall time:** from `start=` and `end=` above, in minutes and seconds.
     Baseline 55m41s, cap 4h (D-224).

### Extra observations (not SC5 rows)

These close the two runtime questions plan 12-05 could not observe in the VM.
They do not decide SC5; record what you see in section 6.

- **OBS-1: address families on a transient unit** (`RestrictAddressFamilies`
  repeated as `-p` properties, research A4/Pitfall 5). After the run, at any
  terminal:
  ```
  sudo vicmap-database python -c "import socket; socket.socket(socket.AF_INET, socket.SOCK_STREAM).close(); print('AF_INET ok')"
  sudo vicmap-database python -c "import socket; socket.socket(socket.AF_NETLINK, socket.SOCK_RAW, 0)"; echo "netlink=$?"
  ```
  Expected: `AF_INET ok`, then a refusal (an `OSError` with errno 97, so a
  non-zero `netlink=` status). A successful AF_NETLINK socket means the
  transient unit's restriction is not applied and the wrapper's context drifts
  from the unit's.
- **OBS-2: real opnix rotation during a running cycle** (optional; skip if you
  are unsure). From a second terminal ten or more minutes into step 4:
  ```
  systemctl show vicmap-database -p InvocationID,ActiveState,SubState
  sudo systemctl restart opnix-secrets.service
  systemctl show vicmap-database -p InvocationID,ActiveState,SubState
  ```
  Expected: `InvocationID` and the state are identical before and after (the
  credentials were copied into the unit's private credentials directory at
  start, and the module wires no edge from opnix to the unit). A changed
  `InvocationID` or a stopped unit is a finding.

## 4. Contingencies

- **Graph authorisation codes in `failure_codes`** (`graph_auth_failed`,
  `mailbox_access_failed`, `graph_scan_failed`): Exchange RBAC propagation is
  probably incomplete (30 minutes to 2 hours). Wait and rerun
  `sudo systemctl start vicmap-database`; do not edit the unit. If it persists
  after two hours, record the codes and stop; the scoping itself is Phase 13.
- **Network or name-resolution codes while the host itself resolves
  `graph.microsoft.com`** point at `AF_NETLINK` missing from
  `RestrictAddressFamilies` (D-228, research Open Question 5, assumption A4).
  Record the codes and the host-side resolution result for a follow-up gap
  plan. Do not edit the unit by hand.
- **Wall time above about 75 minutes** points at `IOSchedulingClass=idle` with
  `Nice=10` (research A6). Record the measured time; do not retune by hand.
- **An `awaiting_operator_zip` action for an order beyond the nine** is handled
  by dropping that zip into `drop/` as well (the same umask 022 step). It only
  escalates to a hard failure after `standing_escalation_days = 14`.
- **A missing credential:** with `LoadCredential=` of a file opnix did not write
  the unit fails at credential setup (`ExecMainStatus` 243, observed in the VM,
  no `run_finished` line); an empty file records `preflight_failed` with
  `secrets_missing`. Either means the 1Password reference or the opnix token is
  wrong: check the `opnix-secrets.service` status, not the unit.
- **`skipped_lock_held`** means something else holds `runs/.batch.lock` or
  `.scheduled.lock`: wait for it to finish and rerun. It writes no state file.
- **A catch-up run at activation** (step 2): let it end, then judge SC5 from
  the next hand start or from that run if it is the only one before the 02:00.

## 5. Acceptance table (SC5)

Filled by Claude on 2026-12-11 from the operator's pasted evidence only (plan
12-06 Task 3). Times are the server's local time (AEDT, UTC+11) unless marked
UTC. Order IDs, counts and exit statuses are copied from the paste; nothing else.

| Check | Expected | Observed | Result |
|-------|----------|----------|--------|
| SC5-1 unit result and journal | `systemctl show` `Result=success` (or `ExecMainStatus=0`) with a completed outcome, and exactly one `run_finished` line since the start | `Result=success`, `ExecMainStatus=0`, start 2026-12-11 11:49:03, exit 12:15:07. `run_finished` count 1: `exit_code` 0, `outcome` `completed_with_standing_actions`, `failed_order_count` 0, `failure_codes` empty, `standing_codes` `unclassified_mail`; steps retention ok, batch ok, completion standing, staging_prune ok | PASS |
| SC5-2 last-run.json | `schema_version` 1, owner `vicmap-database`, `finished_at` after the start time | `schema_version` 1; owner:group:mode `vicmap-database:vicmap-database:644`; `started_at` 2026-12-11T00:49:03Z, `finished_at` 2026-12-11T01:15:07Z (UTC; 26m04s after the start); `exit_code` 0, `last_success` equal to `finished_at` | PASS |
| SC5-3 inbox read with the scoped credential | `failure_codes` holds no mailbox, Graph or authentication code (`graph_auth_failed`, `mailbox_access_failed`, `graph_scan_failed`) and no `secrets_missing` | `failure_codes` empty in both `run_finished` and `last-run.json`; every step's `codes` empty except the completion step's `unclassified_mail` (a standing mailbox-scan condition, not a Graph or authentication code). The batch step ended `ok` and the audit lists 22 orders published by email download on 2026-12-11 in this run, so the inbox was read and downloaded from with the credential the unit loaded | PASS |
| SC5-4 the nine expired orders | none of 1MJGW0, 9MR244, AOO7CK, JDOV8L, L6FDRA, NV0EFW, RJQ9XM, RWF5Z3, ZALMZM is an `awaiting_operator_zip` standing action and `drop/` no longer holds their zips; `ls` before the start showed nine | Before the start (11:46) `drop/` held nine `Order_*.zip` files for exactly those nine IDs, all mode 644, group `vicmap-database`. After the run `drop/` is empty. `standing_order_ids` is empty and the only standing code is `unclassified_mail`. `show-audit` lists all nine as `operator_zip` origin, `skipped_published` with reason `already_published` | PASS |
| SC5-5 wrapper | `show-audit` and `prune-artifacts` exit with the CLI's own status; `show-audit --conf /etc/passwd` exits 2 | `show-audit` exit 0; `prune-artifacts` exit 0 (list mode: `reviewed_count` 24, `candidate_count` 0, `deleted_count` 0, `anomaly_count` 0); `show-audit --conf /etc/passwd` refused by the wrapper, exit 2 | PASS |
| SC5-6 no root-owned files | `find /var/lib/vicmap-database -user root ! -type l` prints nothing | no output | PASS |
| SC5-7 operator reads without sudo | `last-run.json` and `standing.json` read as the operator's own login | both read with `cat` as the operator's login, no sudo; `standing.json` holds one condition, `unclassified_mail`, key `scan`, first seen 2026-12-11T00:49:03Z (UTC) | PASS |
| SC5-8 old credential not in use | the sha256 12-hex prefix of the server's client ID differs from the old tenant-wide client ID's | server `vicmapDatabaseO365AuthId` `765632e16fed`; old tenant-wide item `716af9f14044`; the prefixes differ. (An earlier attempt printed `e3b0c44298fc`, the hash of empty input, because `op` was not installed on the server; discarded and redone.) | PASS |

Scope of SC5-8: it proves the deployed client ID is not the old tenant-wide one.
It does not by itself prove the Exchange RBAC scoping of the new credential;
SC5-3 shows the inbox was read successfully with it, and Phase 13 owns the
formal 202/403 acceptance of the scoping (D-227).

Further observations (do not decide SC5):

| Observation | Expected | Observed |
|-------------|----------|----------|
| Wall time (E9) | near 55m41s, under 4h | 26m04s (11:49:03 to 12:15:07), about 47% of the 55m41s baseline and well inside the 4h cap (D-224). The run published 22 orders by email download; the byte volume was not recorded, so the comparison with the 4.97 GB baseline cycle is indicative |
| Catch-up at activation (A7) | none: `inactive` and zero `run_finished` lines before the hand start | None. The operator confirms `list-timers` showed the next elapse at the coming 02:00 and no run fired at activation. The `is-active` and journal-count outputs were not pasted, so this rests on the operator's confirmation. A7 holds: `Persistent=true` did not fire on first activation |
| AF_NETLINK / name resolution (A4) | no network or name-resolution failure code | None: `failure_codes` empty. The unit's `RestrictAddressFamilies` is `AF_UNIX AF_INET AF_INET6` (no `AF_NETLINK`) and both the Graph read and the 22 downloads succeeded. A4 holds on the real host |
| IOSchedulingClass=idle (A6) | wall time not much above 75 minutes | `IOSchedulingClass=idle` is in the deployed unit; wall time 26m04s, far below 75 minutes. A6 holds |
| OBS-1 address families on the transient unit | `AF_INET ok`, AF_NETLINK refused (errno 97) | `AF_INET ok`; the AF_NETLINK socket raised `OSError: [Errno 97] Address family not supported by protocol`, exit 1. The wrapper's context applies the same restriction as the unit |
| OBS-2 opnix rotation during the run | `InvocationID` unchanged (or skipped) | PARTIAL. Done after the run had ended (unit `inactive`/`dead`): the `InvocationID` was identical before and after `sudo systemctl restart opnix-secrets.service`, and the state stayed `inactive`/`dead` both times. This shows the opnix restart does not start or otherwise affect the unit. It does NOT observe rotation during a running cycle, which remains unobserved on real hardware (the VM proved the contract in 12-05) |

Also visible in the deployed unit (`systemctl cat`, relevant lines): five
`LoadCredential=` lines from the opnix secrets directory, `After=`/`Wants=`
`opnix-secrets.service`, `ProcSubset=pid`, and no `EnvironmentFile=`.

## 6. Gaps and sign-off

**Gaps:** none. All eight SC5 rows are PASS, so there is no gap-closure plan to
raise from this run, and `nix/` was not edited in plan 12-06.

**Follow-up to note (not an SC5 failure):** the run ended
`completed_with_standing_actions` because the completion scan raised the
standing condition `unclassified_mail` (first seen 2026-12-11T00:49:03Z UTC,
`escalated` false, no order ID). It is a mailbox-scan condition, not a Graph or
authentication failure. The operator should look at what the scan could not
classify; per the standing-action policy a standing condition that is not
resolved escalates after `standing_escalation_days = 14`. The mail contents are
not part of this record.

**SC5 verdict:** PASS (8 of 8). On the real work server the wrapper ran the CLIs
as the service user against the state dir and config (exit statuses passed
through, `--conf` refused with 2), left no root-owned files, and the
hand-started unit completed (`Result=success`, one `run_finished` line,
`last-run.json` written by `vicmap-database` and read by the operator without
sudo), reading the inbox with a credential that is not the old tenant-wide one.

Sign-off, 2026-12-11: the operator deployed the module to the work server,
seeded `drop/` with the nine expired orders' zips before the first start,
hand-started the unit and pasted the evidence; the operator confirmed the
timer's next elapse and that no catch-up run fired at activation. Claude
recorded the rows above from that paste only.
