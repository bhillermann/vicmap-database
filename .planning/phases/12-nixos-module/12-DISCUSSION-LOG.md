# Phase 12: NixOS Module - Discussion Log

> **Audit trail only.** Do not use as input to planning, research, or execution agents.
> Decisions are captured in CONTEXT.md — this log preserves the alternatives considered.

**Date:** 2026-12-08
**Phase:** 12-nixos-module
**Areas discussed:** Todos, Operator wrapper, Drop folder & access, Schedule & timeout, Secrets & cutover, Folded todo behaviour

---

## Todos

| Option | Description | Selected |
|--------|-------------|----------|
| Fold neither | Keep both as pending todos | |
| Fold re-publish todo | Nightly re-publish of unchanged orders | ✓ |
| Fold lock stand-down todo | `.batch.lock` stand-down masks a prior failure | ✓ |

**User's choice:** Fold both.
**Notes:** "Need to fold them both because they affect the effectiveness of the module setting up scheduled tasks via systemd."

## Operator wrapper

| Question | Options | Selected |
|----------|---------|----------|
| Elevation | systemd-run (same sandbox + secrets) / sudo -u + env file | systemd-run |
| Who | Root/sudo only / operator group via polkit | Root/sudo only |
| --config | Always inject, refuse override / inject unless given | Always inject, refuse override |
| CLIs | All vicmap-* CLIs / batch-era only | All vicmap-* CLIs |

## Drop folder & access

| Question | Options | Selected |
|----------|---------|----------|
| Drop path | /var/lib/vicmap-database/drop / separate path such as /srv/vicmap-drop | /var/lib/vicmap-database/drop |
| Access | Operators group with state read / group writes drop only / sudo for everything | Operators group with state read |
| Drop on? | On by default / opt-in | On by default |

## Schedule & timeout

| Question | Options | Selected |
|----------|---------|----------|
| onCalendar | Default daily 02:00 / required, no default | Default daily 02:00 |
| Timeout | 4 h / 2 h / 8 h | 4 h |
| First run | Timer active, Persistent=true / separate scheduler.enable / Persistent=false | Timer active, Persistent=true |

## Secrets & cutover

| Question | Options | Selected |
|----------|---------|----------|
| Secret path | opnix (server runs it) / environmentFile / not sure | opnix |
| CRED-02 | Ready before execution / not yet, gate SC5 / accept old credential for 12 | Ready before execution |
| DB location | Same host / remote over Tailscale / not sure | Same host |

## Folded todo behaviour

| Question | Options | Selected |
|----------|---------|----------|
| Re-publish | Skip if already published (by notification) / download and skip publish on same hash / both layers | Skip if already published |
| Lock skip | Leave last-run.json as found / carry prior failures forward | Leave last-run.json as found |

## Claude's Discretion

- Option names beyond those fixed; `settings` defaults sourced through `fromTOML` of `vicmap.toml`; the secret-key denylist pattern; the rest of the hardening block; the VM test's fakes for Graph, S3 and PostgreSQL.

## Deferred Ideas

- Polkit-based unprivileged wrapper access.
- A separate `scheduler.enable` switch for fresh servers (revisit with Phase 14 bootstrap).
