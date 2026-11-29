# Roadmap: Vicmap Database

## Milestones

- ✅ **v0.1 End-to-End Vicmap Import Proof** — Phases 1–5, 05.1 (shipped 2026-09-30) — [archive](milestones/v0.1-ROADMAP.md)
- ✅ **v0.2 Load All Layers** — Phases 6–10 (shipped 2026-11-30) — [archive](milestones/v0.2-ROADMAP.md)

## Phases

<details>
<summary>✅ v0.1 End-to-End Vicmap Import Proof (Phases 1–5, 05.1) — SHIPPED 2026-09-30</summary>

- [x] Phase 1: Trusted Graph Acquisition (14/14 plans) — completed 2026-09-23
- [x] Phase 2: Safe Geospatial Discovery (9/9 plans) — completed 2026-09-17
- [x] Phase 3: Validated PostGIS Staging (6/6 plans) — completed 2026-09-22
- [x] Phase 4: Transactional Publication and Access (6/6 plans) — completed 2026-09-25
- [x] Phase 5: Approved Legacy Cleanup (0/0 plans, satisfied by manual cleanup) — completed 2026-09-28
- [x] Phase 05.1: Address tech debt: publish resume path (#16) (INSERTED, 5/5 plans) — completed 2026-09-29

</details>

<details>
<summary>✅ v0.2 Load All Layers (Phases 6–10) — SHIPPED 2026-11-30</summary>

- [x] Phase 6: Inbox Inventory, Classification and Report (7/7 plans) — completed 2026-11-04
- [x] Phase 7: Audit Foundation and Legacy Adoption (6/6 plans) — completed 2026-11-09
- [x] Phase 8: Operator-Supplied Zip Ingestion (5/5 plans) — completed 2026-11-18
- [x] Phase 9: Batch Orchestrator (11/11 plans) — completed 2026-11-27
- [x] Phase 10: Baseline Completion Report (5/5 plans) — completed 2026-11-30

</details>

## Backlog

### Phase 999.1: Force ICSM grid selection for GDA94↔GDA2020 transforms (BACKLOG)

**Goal:** Staging transforms between GDA2020 and GDA94 Vicgrid use the vendored ICSM conformal+distortion grid (`+proj=hgridshift au_icsm_GDA94_GDA2020_conformal_and_distortion.tif`) rather than the grid-free Helmert 7-parameter transform.
**Source:** WINDOWS.md #2 and #7 (Phase 03, open). The two items are one defect: #2 recorded that the grid is not picked, and #7 confirmed why.
**Evidence:** With `ONLY_BEST=YES ALLOW_BALLPARK=NO`, ogr2ogr picks the Helmert transform because PROJ's accuracy metadata rates it at 0.01 m and the grid at 0.05 m. On a real ADDRESS point the two results differ by about 2 mm. See 03-01-SUMMARY.md Deviations item 3 and 03-06-SUMMARY.md.
**Open question:** Do consumers need grid-accurate coordinates? If they don't, close as accepted.
**Candidate fix:** Pass an explicit `-ct` pipeline, or a stricter operation filter, in `vicmap_acquire/staging.py`, and prove grid selection with a live transform of a known point.
**Plans:** 0 plans

Plans:
- [ ] TBD (promote with /gsd-review-backlog when ready)

### Phase 999.2: Provisioning script creates or checks the vicmap database (BACKLOG)

**Goal:** `db/provision_vicmap_loader.sql` works on a fresh server where the `vicmap` database does not exist yet, or fails early with a clear precondition message.
**Source:** WINDOWS.md #4 (Phase 03, open).
**Evidence:** The script's first statement is `CREATE ROLE`, not `CREATE DATABASE`. The operator's first provisioning run failed with `FATAL: database vicmap does not exist`, and a superuser had to run `CREATE DATABASE` by hand. See 03-04-SUMMARY.md.
**Constraint:** `CREATE DATABASE` cannot run inside a transaction block or against the target database itself. A fix probably needs a separate bootstrap step (a psql `\gexec` guard or a separate script) run against `postgres`.
**Plans:** 0 plans

Plans:
- [ ] TBD (promote with /gsd-review-backlog when ready)

### Phase 999.3: Operator can mark inventory orders as resolved (BACKLOG)

**Goal:** The operator can record that an order needs no further action, so the inventory report stops listing it under operator actions. Examples: cancelled (E5H4XZ, L8I5KJ), a phantom ID whose mail belongs to another order (SFVT7C → 93UG5K), or a zip already held (the nine 2026-08-19 one-offs).
**Source:** Phase 6 live verification, 2026-11-04 (06-CONTEXT.md D-109).
**Constraint:** Resolution must stay visible and auditable. It annotates rows and never hides or rewrites the evidence. It also must not let an untrusted sender drive processing (D-95).
**Plans:** 0 plans

Plans:
- [ ] TBD (promote with /gsd-review-backlog when ready)

### Phase 999.4: Unwrap Outlook Safe Links archive links safely (BACKLOG)

**Goal:** A ready email whose archive link is wrapped by Outlook Safe Links (`aus01.safelinks.protection.outlook.com`) is recognised by decoding the wrapped target, which must then pass the same `[download]` host, prefix and https policy, instead of being reported as a `candidate_ambiguous` anomaly.
**Source:** Phase 6 D-108 (operator-confirmed 2026-11-04 as fail-closed for now). Affects the four August one-off orders 1WE8VC, CQG0IV, EL490I and KR5EWW.
**Constraint:** Unwrapping must never widen trust. The decoded URL is untrusted input; an unwrapped link that is malformed or off-policy stays an anomaly. Covered by a differential oracle, as for the other parsers.
**Plans:** 0 plans

Plans:
- [ ] TBD (promote with /gsd-review-backlog when ready)

### Phase 999.5: Check the database server's free disk space before loading (BACKLOG)

**Goal:** The batch refuses to load an order when the PostgreSQL server's own disk would not hold it, instead of reporting `database_free_space: "not_checked"`.
**Source:** D-169 gap. Phase 9 verification item 3 (09-VERIFICATION.md). D-174 run 1 filled the host drive that holds the local database.
**Open question:** How should it be measured from a non-superuser role? Options include a `pg_ls_dir`/`pg_stat_file` helper granted by the operator, a server-side function, or an operator-configured mount path when the database is local.
**Plans:** 0 plans

Plans:
- [ ] TBD (promote with /gsd-review-backlog when ready)

### Phase 999.6: Retention for superseded artifacts (BACKLOG)

**Goal:** Superseded zips in `artifacts/superseded-<ts>/` are pruned under a "keep the last N per order" rule, so unattended runs do not grow the disk without bound.
**Source:** Phase 9 code review IN-02 (09-REVIEW-DISPOSITION.md). There were 20 folders, about 4.9 GB, after a few days of local runs. Superseding itself is by design (D-137).
**Plans:** 0 plans

Plans:
- [ ] TBD (promote with /gsd-review-backlog when ready)
