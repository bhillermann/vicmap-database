---
phase: 07-audit-foundation-and-legacy-adoption
plan: 06
subsystem: database
tags: [adoption, operator-checkpoint, ownership, publish, live-database, ok0vuz]

requires:
  - phase: 07-04
    provides: the D-123/D-125 replace guard in the shared promote path (pub_target_unowned until an owner exists)
  - phase: 07-05
    provides: adopt_tables.py (read-only --list, TTY refusal, typed accept)
provides:
  - the real ownership row vicmap_audit.order_layers (vmadd_address, OK0VUZ, adoption)
  - the real adoption record vicmap_audit.adoptions for vmadd_address (OID 1560522, 4222035 rows, POINT/7899, digest 3b009ac2e58f...)
  - the recorded D-129 decision (publish-now) and outcome (published)
  - a refreshed vicmap.vmadd_address (OID 1620821, 4232211 rows) with one publication marker for run 20261108T225016Z
affects: [Phase 8 operator zip ingestion, Phase 9 batch (owner already recorded for vmadd_address), Phase 10 baseline report]

actuals:
  tokens: 4700
  tasks: 3
  commits: 0

plan_head_before: 8cbdba0b44a2b11430baa1e68c8d186dfed7a26f
plan_head_after: 8cbdba0b44a2b11430baa1e68c8d186dfed7a26f
commits: 0

tech-stack:
  added: []
  patterns:
    - "operator-only acts (typed accept, real-database publish) run by the operator; the executor and orchestrator only read and verify"

key-files:
  created:
    - .planning/phases/07-audit-foundation-and-legacy-adoption/07-06-SUMMARY.md
  modified:
    - .planning/phases/07-audit-foundation-and-legacy-adoption/deferred-items.md
    - .planning/WINDOWS.md

key-decisions:
  - "D-128: the operator adopted vicmap.vmadd_address for OK0VUZ after comparing name, Point geometry and EPSG:7899 in QGIS; the QGIS row estimate (4184877, from an older copy) was accepted as an approximate match for the exact 4222035"
  - "D-129: the operator chose publish-now before the 2026-11-12T11:09:22Z deadline; the fresh OK0VUZ delivery published under the adopted owner without a new ownership claim"
  - "The superseded 2026-09-09 artifact pair was moved aside to artifacts/superseded-20260909/, not deleted"

patterns-established:
  - "An adopted owner publishes through the OWNED_BY_THIS_ORDER path: order_layers keeps its adoption row and publication gains the marker"

requirements-completed: [ADOPT-01, ADOPT-02]

coverage:
  - id: D1
    description: "The live facts listed by adopt_tables.py --list were compared by the operator against QGIS before a typed accept"
    requirement: "ADOPT-01"
    verification:
      - kind: manual
        ref: "07-06-SUMMARY.md#D-128 Adoption (operator QGIS comparison, typed accept)"
        status: pass
    human_judgment: true
  - id: D2
    description: "After accept: exactly one order_layers row (vmadd_address, OK0VUZ, adoption), an adoptions row equal to the live OID, exact count and server-side digest, and publication still 0"
    requirement: "ADOPT-01"
    verification:
      - kind: integration
        ref: "07-06-PLAN.md Task 1 automated verify (printed d128 adoption ok at the D-128 checkpoint)"
        status: pass
    human_judgment: false
  - id: D3
    description: "The dead v0.1 run still fails closed as pub_generation_ambiguous after adoption; the live OID is unchanged (no provenance asserted)"
    requirement: "ADOPT-02"
    verification:
      - kind: manual
        ref: "07-06-SUMMARY.md#D-128 Adoption step 5 (operator-run publish_order.py, exit 1)"
        status: pass
    human_judgment: false
  - id: D4
    description: "A fresh OK0VUZ publish succeeds under the adopted owner: one marker whose table_oid is the new live OID, owner row unchanged, reader verification passes"
    requirement: "ADOPT-02"
    verification:
      - kind: integration
        ref: "07-06-PLAN.md Task 3 automated verify (printed d129 published ok)"
        status: pass
    human_judgment: false

duration: about 3 days elapsed (2026-11-06 to 2026-11-09), almost all of it operator checkpoint time
completed: 2026-11-09
status: complete
---

# Phase 7 Plan 06: Real Adoption of vmadd_address and the D-129 Fresh Publish Summary

**The operator adopted the legacy `vicmap.vmadd_address` (4,222,035 rows, POINT/7899) for order OK0VUZ after checking it against QGIS. The adoption wrote one ownership row and one adoption record, and no publication marker. The dead v0.1 run still fails closed. The operator then chose to publish a fresh OK0VUZ delivery. It replaced the table with 4,232,211 rows (new OID 1620821) under the adopted owner, without making a new ownership claim, and reader verification passed.**

## Performance

- **Tasks:** 3 of 3. All three were `blocking-human` checkpoints, completed by the operator and verified read-only.
- **Repository files:** no code or test file changed (files_modified is empty). Only planning files are written: this SUMMARY, deferred-items.md, WINDOWS.md and the state files.
- **Real database:** 1 `order_layers` row, 1 `adoptions` row, 1 `publication` row, and a refreshed `vicmap.vmadd_address`.

## D-128 Adoption

### Step 1: read-only listing before adoption

The orchestrator ran `nix develop path:. -c python adopt_tables.py --list` read-only before the adoption. The scratchpad capture file was gone when this SUMMARY was written, so its first-line timestamp is not recorded here. The block below rebuilds that output from the values the orchestrator passed on, in the CLI's fixed output format (07-05). Every value is as reported:

```
Unowned tables in schema vicmap: 1. Run manifests skipped as unverifiable: 0.

[1/1] vmadd_address
    rows: 4222035
    geometry: geom POINT SRID 7899
    table OID: 1560522
    schema digest: 3b009ac2e58f
    suggested owner: OK0VUZ (sequence_run_match)
    competing orders: none
    inventory status: downloadable

1 unowned table(s) listed; nothing was written.
```

The listing showed exactly one unowned table, and the suggestion was OK0VUZ with `sequence_run_match`, so there was nothing to escalate.

### Step 2: operator comparison against QGIS

| Fact | `--list` (live, exact) | QGIS | Result |
|------|------------------------|------|--------|
| Table name | vmadd_address | vmadd_address | match |
| Rows | 4222035 | "Rows (estimation): 4184877" (Database Manager) | approximate match, accepted |
| Geometry type | POINT | Point | match |
| CRS | SRID 7899 | EPSG:7899 (GDA2020 / Vicgrid) | match |

The QGIS row figure is a planner estimate, and the operator read it against an older copy of the package. It is about 0.9% below the exact live count, so the two were never expected to be equal. The operator accepted it as an approximate match.

### Step 3: the operator's typed accept

The operator ran `adopt_tables.py` in a real terminal and typed `accept` at the vmadd_address prompt. They confirmed explicitly that they typed `accept` only after checking QGIS. Terminal output:

```
{"event":"table_adopted","order_id":"OK0VUZ","row_count":4222035,"table_oid":1560522,"target_table":"vmadd_address"}
Adoption review finished: 1 adopted, 0 rejected, 0 unanswered, 0 failed.
```

### Step 4: read-only checks as vicmap_loader afterwards

- `order_layers`: `[(vmadd_address, OK0VUZ, adoption)]`, exactly one row.
- `adoptions`:
  - table_oid 1560522, equal to the live OID at that time;
  - row_count 4222035, equal to step 1's count;
  - schema_digest `3b009ac2e58f2daba8b17005f7a919c1c0dd51085b50a2c36563d112a87138d2`;
  - geometry POINT, srid 7899;
  - suggested_order_id OK0VUZ.
- The server-side digest expression on `vicmap.vmadd_address` equalled the adoption digest: True (07-02 truth 1).
- `publication`: 0 rows. No marker was written (D-120).
- `adopt_tables.py --list` afterwards: 0 unowned tables.
- The plan's Task 1 automated verify printed `d128 adoption ok` at that checkpoint. It is not re-run now, because the D-129 publish has since changed the live OID, as expected.

### Step 5: the dead v0.1 run still fails closed (D-120, v0.1 D-88)

The permission classifier blocked the orchestrator from running `publish_order.py` against the real database, so the operator ran it:

```
{"event":"failure","hint":"inspect_vicmap_and_vicmap_audit_then_stage_a_fresh_run","order_id":"OK0VUZ","reason":"pub_generation_ambiguous","stage":"db_publish"}
```

It exited 1. Afterwards the OID was still 1560522, the owner row was unchanged and `publication` was still 0. Adoption asserted no provenance, and classification failed before any DDL.

## D-129 Decision

- **Decision:** `publish-now`, typed by the operator on 2026-11-06 at about 06:0x UTC.
- **Deadline stated at the decision (D-132):** 2026-11-12T11:09:22Z, the estimated expiry of the then-selected OK0VUZ link (15-day rule).
- **Later inventory reading:** a fresh read-only inventory run at 2026-11-06T06:09:38Z (report `reports/20261106T060952501615Z`) showed OK0VUZ `downloadable` with a newer ready mail. Its `link_expires_at` is 2026-11-19T11:16:24Z. The fresh publish ran well before both deadlines.

## D-129 Fresh Publish

D-129 outcome: published

### Precondition and before state

- All five environment variables (O365_AUTH_ID, O365_AUTH_SECRET, TENANT_ID, VICMAP_DB_PASSWORD, VICMAP_READER_PASSWORD) were present. The check printed only `set`, never a value. The check ran at 2026-11-06T06:09:38Z, before the deadline.
- **Before OID:** 1560522. `order_layers`: `(vmadd_address, OK0VUZ, adoption)`.
- The old artifact pair was moved aside to `artifacts/superseded-20260909/` and not deleted: `Order_OK0VUZ.zip` (2026-09-09) and `Order_OK0VUZ.provenance.json`. `artifacts/` is git-ignored.

### The four CLIs (run by the operator on 2026-11-09 local, about 2026-11-08T22:50Z; each exited 0)

`read_mailbox.py` uses the O365 application credential. That credential is read-only but tenant-wide: it can read any mailbox in the tenant, not just the configured one (PROHIB-25). No URL, message ID or credential is recorded here. Only fingerprints and digests are.

| CLI | Result | Runtime |
|-----|--------|---------|
| `read_mailbox.py` | `candidate_selected`: message_fingerprint `1b2479b901be77cd`, received_at 2026-11-04T11:16:24Z. `artifact_verified`/finalized: 233740027 bytes, sha256 `e87d1392e4fd3982b48c35c76cf7cbaaf490e27d2f1c594eddf114ed1cd8e7f6` | ~9 s |
| `discover_order.py` | 46 members, 977076754 bytes extracted. manifest_sha256 `97cbf419f0be75b0216e345c2d86bf85dbfe80784e4173cb6501527dc7708591`. 1 layer, target_tables `[vmadd_address]` | ~4 s |
| `stage_order.py` | staging table `vmadd_address_20261108t225016z`: row_count 4232211, POINT, SRID 7899, repaired 0, spatial true | ~47 s |
| `publish_order.py` | one `publication_summary` event: published_tables `[vmadd_address]`, reader_spatial_query_row_count 10, reader_tables_discovered 1, reader_write_denied true | (not timed) |

### After state (read-only checks)

- **After OID:** 1620821, which differs from the before OID 1560522. Live count: 4232211.
- `publication` has exactly one row:
  - run_ts 20261108T225016Z;
  - manifest_digest `97cbf419…`;
  - target_table vmadd_address;
  - table_oid 1620821;
  - published_at 2026-11-08T23:17:50Z.
- The marker matches the live OID: 1.
- `order_layers` is still exactly `[(vmadd_address, OK0VUZ, adoption)]`. The adopted owner published without a new claim, through the guard's OWNED_BY_THIS_ORDER path.
- `adoptions`: 1 row, unchanged.
- `runs/OK0VUZ/20261108T225016Z/summary.json` exists. Its `reader` block, read again for this SUMMARY: write_denied true, tables_discovered `[vmadd_address]` (count 1), spatial_query_row_count 10. published_tables `[vmadd_address]`, layer_count 1, published_at 2026-11-08T23:17:50.380063+00:00.
- **QGIS refresh:** waiting for the operator to confirm. The operator was asked to refresh QGIS, and no confirmation has been recorded yet.

## Verification

Run on 2026-11-08T23:36Z to 23:45Z (2026-11-09 local). No CLI that acts on the database was re-run.

- **Task 1 automated verify:** printed `d128 adoption ok` at the D-128 checkpoint. It is deliberately not re-run, because the live OID has since changed by design.
- **Task 3 automated verify:** printed `d129 published ok` and exited 0. The SUMMARY holds exactly one `D-129 outcome:` line and no URL.
- **summary.json (read-only, selected keys only):** `reader.write_denied` true.
- **Full suite** (`nix develop path:. -c python -m unittest discover -s tests -p 'test_*.py'`): **Ran 1201 tests in 35.0 s, FAILED (failures=1), 0 skipped.**
  - The one failure is `test_manifest.LiveDeliveryRegressionTest.test_real_delivery_produces_the_pinned_manifest`: `AssertionError: 4222035 != 4232211`.
  - It is caused by this plan's D-129 action, not by any code change. The opt-in Phase 2 regression pins the facts of the 2026-09-09 delivery at the fixed path `artifacts/Order_OK0VUZ.zip`. D-129 legitimately replaced that path with the 2026-11-04 delivery, which has 4232211 features.
  - **Proof that there is no code regression:** a scratch runner set the test module's `REAL_ARTIFACT`/`REAL_PROVENANCE_SIDECAR` to the moved-aside pair in `artifacts/superseded-20260909/` and ran the same test unchanged. Result: `Ran 1 test in 4.004s, OK`, 0 skipped.
  - Not fixed here; see Deferred Issues.
- **Read-only database state after the suite** (as vicmap_loader, no DSN printed):
  - `order_layers` `[(vmadd_address, OK0VUZ, adoption)]`, the only row;
  - `adoptions` 1 row (vmadd_address, OK0VUZ, 1560522, 4222035);
  - `publication` 1 row (20261108T225016Z, vmadd_address, 1620821);
  - `orders`/`messages`/`artifacts`/`outcomes` 0 rows each;
  - `staging_validation` 3 rows (the two v0.1 runs plus 20261108T225016Z);
  - 0 `livetest%` schemas and 0 `livetest%` roles;
  - live OID 1620821, live count 4232211, and `vicmap` holds only `vmadd_address`.
  - The live tests did not touch vmadd_address or the real ownership row.

## Deferred Issues

**`LiveDeliveryRegressionTest` pins a delivery that no longer sits at the fixed artifact path.**
- The test runs whenever `artifacts/Order_OK0VUZ.zip` and its sidecar exist, then asserts the 2026-09-09 delivery's exact facts (feature count 4222035 and others).
- After D-129 that path holds the 2026-11-04 delivery, so the suite has 1 failure. The same test passes against the moved-aside 2026-09-09 pair.
- Choosing a fix changes what the test means, so it is left to the orchestrator or operator, not auto-fixed. The options are:
  - (a) re-pin the test to the new delivery's facts, which breaks again at the next delivery;
  - (b) pin the test to the expected artifact sha256 and point it at a stable, git-ignored fixture location;
  - (c) restore the 2026-09-09 pair to the fixed path (this changes what the next download expects).
- Also logged in deferred-items.md.

## Deviations from Plan

### Execution adjustments

**1. Step 5 (the dead-run publish) was run by the operator, not the executor**
- **Found during:** Task 1, step 5.
- **Issue:** the permission classifier blocked the orchestrator from running `publish_order.py` against the real database.
- **Fix:** the operator ran the same command. The result is as expected (`pub_generation_ambiguous`, exit 1, OID, owner and marker count unchanged). The orchestrator then confirmed the after state read-only.
- **Files modified:** none.

**2. The step 1 listing is rebuilt, not a byte copy**
- **Issue:** the orchestrator's scratchpad capture of the pre-adoption `--list` output was no longer on disk when this SUMMARY was written.
- **Fix:** the block was rebuilt from the values the orchestrator passed on (table, rows, geometry, OID, digest prefix, suggestion and strength, competing orders, inventory status), in the CLI's fixed format. The same values appear in 07-05-SUMMARY's listing. Its capture timestamp is not recorded.

**3. The D-129 runs happened about three days after the decision**
- The decision and precondition check were on 2026-11-06. The four CLIs ran on 2026-11-08T22:50Z, still before the stated deadline of 2026-11-12T11:09:22Z. They read the newer ready mail of 2026-11-04, whose link expires 2026-11-19T11:16:24Z.

## Known Stubs

None. No code was written.

## Threat Flags

None. T-07-25 to T-07-28 were handled as planned:
- the facts were re-read live and compared against QGIS, and only a typed accept adopted;
- the operator made an explicit decision against a stated deadline, and the old artifact was moved aside;
- the credential is described as read-only but tenant-wide;
- the adoption record is append-only.

No new surface.

## Requirements

ADOPT-01 and ADOPT-02 are complete. ROADMAP success criterion 1 holds on the real table: there is an owner and an adoption record, made after the operator confirmed the live facts and the facts were re-checked under the lock, and there is no marker. The optional half of criterion 4 (D-129) is done: the fresh publish succeeded under the adopted owner.

PROHIB-25 stays `unresolved` in the plan register (no wired check). Its evidence is the credential wording above. The flagged-assumption probe items for ADOPT-01/ADOPT-02 stay open for manual review, as the plan requires.

## Self-Check: PASSED

- FOUND: .planning/phases/07-audit-foundation-and-legacy-adoption/07-06-SUMMARY.md
- FOUND: runs/OK0VUZ/20261108T225016Z/summary.json, artifacts/superseded-20260909/Order_OK0VUZ.zip and its provenance sidecar
- Commits: 0 measured from plan_head_before 8cbdba0 to plan_head_after 8cbdba0. That is correct for this plan, which changes no code; only the closing docs commit follows.
- `D-129 outcome:` lines: exactly 1. The credential wording contains "read-only" and "tenant-wide". There is no "mailbox-scoped", "per-mailbox" or URL text.
- Task 3 verify: `d129 published ok`. Full suite: 1201 run, 1 failure (the documented fixture drift), 0 skipped.

## Post-plan fix (2026-11-09)

- The operator chose to pin `test_manifest.LiveDeliveryRegressionTest` to a fixed copy. The 2026-09-09 artifact pair was moved again, from `artifacts/superseded-20260909/` to `artifacts/regression/OK0VUZ-20260909/` (git-ignored). The test now reads only that folder and asserts the artifact sha256 `6a7868094ccab5b01fed11aec34587bd7e92bacdc35935b3c2835df21665411b`.
- Measured: pointed at the November delivery, the test fails on that assertion. Full suite: 1201 tests, OK, 0 skipped. WINDOWS #17 is fixed.
