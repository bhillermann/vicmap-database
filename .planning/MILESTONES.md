# Milestones

## v0.2 Load All Layers (Shipped: 2026-11-30)

**Delivered:** A verified PostGIS baseline of every Vicmap order in the `automations@` inbox. One batch command loads each trusted downloadable or expired order, operator zips complete the expired ones, and a read-only check proves all 28 in-scope orders are published and readable by `vicmap_reader` (78 tables, on the local dev copy and on the work server).

**Phases completed:** 5 phases (6-10), 34 plans, 67 tasks. 236 commits since v0.1 (2026-09-30 to 2026-11-30); 76 source files changed. About 81,400 lines of Python and SQL (about 58,100 tests); 2076 tests pass.

**Key accomplishments:**
- Inbox-wide inventory (Phase 6): classifies every order from trusted, authenticated DataShare mail, with Exchange's authserv-id pinned, expiry estimated offline, and a redacted report. Differential oracles found 0 leaks.
- Audit foundation and adoption (Phase 7): append-only `vicmap_audit`, one owning order per published table enforced inside the promotion transaction, and the legacy `vicmap.vmadd_address` adopted for `OK0VUZ` by an operator-confirmed action.
- Operator zips (Phase 8): `ingest_zip.py --file` and `--drop-folder` accept zips only for cleanly evidenced expired orders, by verified copy with SHA-256 provenance. Proven live with order 1MJGW0.
- Batch orchestrator (Phase 9): `run_baseline.py` with per-order failure isolation, file and advisory locks, collision hard-stops, free-space gates, idempotent re-runs, `show_audit.py` and `prune_staging.py`. Proven on the work server and the local dev copy.
- Baseline completion report (Phase 10): `check_baseline.py` proves each order through a real reader login. It reported 28/28 complete with exit 0, and the review fixes make unclassified mail and reader connect faults fail closed.

**Closeout:** override_closeout.
- Known verification overrides: 0 newly acknowledged, 0 carried forward.
- The Phase 6-8 verification fingerprints read stale only because Phases 9-10 extended shared files. The operator accepted this at close, with the full suite green and the milestone audit and integration check clean.
- Four deferred notes from Phases 6-7 were acknowledged (see STATE.md Deferred Items).

**Tech debt:** non-blocking; see [milestones/v0.2-MILESTONE-AUDIT.md](milestones/v0.2-MILESTONE-AUDIT.md) and backlog 999.5 (database-server disk check) and 999.6 (superseded zip retention).

---

## v0.1 End-to-End Vicmap Import Proof (Shipped: 2026-09-30)

**Delivered:** One real Vicmap ready-order email (order `OK0VUZ`) processed end to end — mailbox → checksummed artifact → immutable manifest → validated PostGIS staging → atomic publication of `vicmap.vmadd_address` (4,222,035 rows) with reader access proven and a redacted EVID-01 summary.

**Phases completed:** 6 phases (1–5, plus inserted 05.1), 40 plans, 97 tasks

**Key accomplishments:**

1. **Trusted acquisition (Phase 1)** — Memory-only Graph auth, DKIM/DMARC/compauth-bound sender trust, html5lib visibility-aware link recognition (2000-document differential fuzz, 0 leaks), and a per-hop authorized, byte-bounded, SHA-256-verified download of the real 233,089,097-byte order archive.
2. **Safe discovery (Phase 2)** — Fail-closed extraction guard chain, pyogrio profiling confirmed against an independent `ogrinfo` oracle, deterministic PostgreSQL-safe target naming with collision hard stops, and an atomic, digest-pinned `manifest.json`.
3. **Validated staging (Phase 3)** — Privilege preflight that proves capability, isolated `vicmap_staging` loads with a fail-closed transform guard, blocking DB-04 validation (counts, SRID, geometry type, counted repair, extent), and post-validation PK/GiST indexing — `public` provably untouched.
4. **Atomic publication (Phase 4)** — A D-68 PASS gate and single-transaction multi-layer promotion (shared `xmin` proven live), rollback preserving prior tables, a real reader login proving discovery/spatial query/write denial, and the EVID-02 non-zero exit-code contract.
5. **Resumable publish (Phase 05.1)** — A durable `vicmap_audit.publication` marker written inside the promotion transaction lets a re-run resume a committed promotion (WINDOWS #16 fixed) and fail closed with no DDL on every ambiguous state.
6. **Legacy cleanup closed (Phase 5)** — Live catalog inspection confirmed no abandoned WFS tables remain after operator manual cleanup; deletion tooling deferred to EXT-03.

**Stats:**

- 296 commits, 2026-08-31 → 2026-09-30 (31 days); 209 files changed, +59,973 / −407
- ~27,300 lines Python/SQL (of which ~18,300 tests); 704 tests passing, 0 skipped (live DSNs set)
- Requirements: 27/27 satisfied (MAIL, GEO, DB, PUB, EVID, CLN)
- Git range: `75cf5b2` (docs: map existing codebase) → `v0.1`

**Closeout:** override_closeout — all 6 phases verified `passed` (Phases 01–04 re-verified 2026-09-30 after later phases staled their digests; no regressions).
Known verification overrides: 1 newly acknowledged, 0 carried forward from a prior close (see STATE.md Deferred Items) — `uat_gaps` 03/03-UAT.md, a scanner false positive (`status: passed`, 0 pending).
Phase 03 verification carries one PROHIB-09 override citing the 2026-09-21 grid-vs-Helmert decision (backlog 999.1).

**Tech debt carried forward:**

- WINDOWS #2/#7 — GDA94↔GDA2020 transform selects Helmert over the ICSM grid (~2 mm) → backlog 999.1
- WINDOWS #4 — `vicmap` database must be created manually before provisioning → backlog 999.2
- `vicmap.vmadd_address` predates the publication marker, so a re-run of `OK0VUZ` classifies UNPROVEN and fails closed (by design)
- IN-01 keyword oracle opt-in; IN-02 compression-ratio headroom ~1.44×; WR-02/WR-03 (Phase 1) deferred
- No reusable WFS inventory/approval/drop tooling (EXT-03)

**Archives:** [roadmap](milestones/v0.1-ROADMAP.md) · [requirements](milestones/v0.1-REQUIREMENTS.md) · [audit](milestones/v0.1-MILESTONE-AUDIT.md) · [phases](milestones/v0.1-phases/)

---
