---
phase: 06-inbox-inventory-classification-and-report
plan: 01
subsystem: inbox-inventory
tags: [graph, inventory, report, run_baseline, subjects, expiry, config, tracer]

requires:
  - phase: 05.1
    provides: "GraphMailbox.iter_message_metadata, verify_authenticated_origin, candidates._mime_archive_links, evidence validators and fingerprint"
provides:
  - "run_baseline.py --inventory-only: whole-Inbox, read-only scan to a redacted, atomic, timestamped, git-ignored reports/<UTC>/inventory.json"
  - "vicmap_acquire/subjects.py, expiry.py, inventory.py, report.py: complete inventory data model and one-scan orchestration"
  - "Optional [inventory] config section (expiry_margin_seconds, report_dir) with InventoryRunConfig / load_inventory_config / validate_inventory_policy"
  - "Operator-confirmed subject templates and live-inbox measurements for Plans 06-02..06-06"
affects: [06-02, 06-03, 06-04, 06-05, 06-06, phase-09-processing-loop]

actuals:
  tokens: 15600
  tasks: 3
  commits: 3
plan_head_before: 3e87b287a9764c946970e5c60801b292eeabf5a6
plan_head_after: e649d64612c865be492d36f35a7a5ba143ae29f8
commits: 3

tech-stack:
  added: []
  patterns:
    - "Tracer: every layer built thinly end to end, then widened in place by later plans"
    - "Optional config section tolerated by shared loader; read only by its own loader"
    - "Report built only from validators and fingerprints; the model never holds a URL, subject or body"
    - "Per-order grouping then selection; never the global select_candidate max"

key-files:
  created:
    - run_baseline.py
    - vicmap_acquire/subjects.py
    - vicmap_acquire/expiry.py
    - vicmap_acquire/inventory.py
    - vicmap_acquire/report.py
    - tests/test_run_baseline.py
    - tests/test_inventory_config.py
  modified:
    - read_mailbox.py
    - vicmap.toml
    - .gitignore
    - tests/test_repository_policy.py

key-decisions:
  - "load_config accepts the five v0.1 sections plus an optional 'inventory' name rather than an exact six-name set (measured: 0 regressions vs 7)"
  - "report_dir is checked on the raw string split on '/', because Path.parts silently drops '.' components"
  - "Live findings recorded as D-105..D-108 in 06-CONTEXT.md (templates confirmed, origin authserv-id fix, age-based expiry, Safe Links deferred)"

patterns-established:
  - "Raw-string path-component validation for operator-supplied relative directories"
  - "Live tracer gate (checkpoint:human-verify, blocking-human) before building recognisers on assumed message shapes"

requirements-completed: []
# INV-01, INV-03, INV-04, INV-06, RPT-01 are all deliberately WITHHELD; see "Requirements Status".

duration: 50min
completed: 2026-11-02
status: complete
---

# Phase 6 Plan 01: Inventory-Only Tracer Summary

**`run_baseline.py --inventory-only` scans the whole Inbox read-only and writes a redacted, atomic, git-ignored `reports/<UTC>/inventory.json`; the live run confirmed the subject templates and refuted two plan premises (signed-URL expiry, origin parsing) that are now recorded as decisions D-106 and D-107.**

## Performance

- **Duration:** about 50 min wall clock (includes the operator checkpoint)
- **Tasks:** 3 of 3 (Task 3 was a `checkpoint:human-verify`, `gate="blocking-human"`, resolved by the operator)
- **Files:** 11 changed by Tasks 1 and 2 (1545 insertions, 1 deletion)
- **Tests:** full suite `python -m unittest discover -s tests -p 'test_*.py'` ran 726 tests, OK, after Task 2 and again at close-out

## Accomplishments

- End-to-end tracer. Config, whole-Inbox Graph scan, sender allowlist and DKIM/DMARC/compauth gating, ready-subject recognition, per-order newest-message selection, expiry, redacted report assembly and an atomic timestamped write all run through the real CLI. Exit 0 on success, exit 1 with a closed-vocabulary stderr line and no report directory on any Graph or MIME failure (D-102).
- Read-only by construction. The inventory modules do not import `read_mailbox`, `download`, `staging`, `publish`, `requests` or `psycopg`. The tracer test patches `download_artifact`, `requests.Session.request` and `psycopg.connect` to raise and still exits 0 (INV-06 boundary).
- v0.1 loaders unchanged (D-99). The shipped `vicmap.toml` now carries `[inventory]`, and `SharedConfigRegressionTest` proves `load_config`, `load_discovery_config` and `load_database_config` return identical values, still accept five-section documents, and still reject unknown top-level sections.
- The live run (below) closed the open questions that Plan 06-02 needed and, more importantly, exposed two defects in the premises of INV-04 and in v0.1 `origin.py` before the classifier was built on top of them.

## Task Commits

1. **Task 1: End-to-end `run_baseline.py --inventory-only` tracer** - `5818ee2` (feat)
2. **Task 2: Ship `[inventory]` + `reports/` ignore rule; prove v0.1 loaders unchanged** - `60b70f1` (feat)
3. **Task 3: Live read-only tracer run and subject-template confirmation** - no code commit (checkpoint). Operator decisions were recorded by the orchestrator in `e649d64` (`docs(06)`: D-105..D-108), which is not a plan code commit.

**Plan metadata:** the final `docs(06-01)` commit that adds this file, STATE.md and ROADMAP.md.

Note on `commits: 3` in the frontmatter: this is the measured `git rev-list --count 3e87b28..HEAD` at write time. It includes the orchestrator's `e649d64`. Only `5818ee2` and `60b70f1` are plan code commits.

## Confirmed Subject Templates

Source: the operator-approved subject survey over 385 messages (metadata only, no MIME fetched). Operator approved templates (a)-(f) exactly as below. Recorded as D-105 in `06-CONTEXT.md`.

| # | Template (`<ID>` = order ID) | MessageKind | Sender class | Count |
|---|------------------------------|-------------|--------------|-------|
| a | `Your DataShare Order <ID> is confirmed` | confirmation | allowlisted (`noreply@datashare.maps.vic.gov.au`) | 192 |
| b | `There was an issue with your DataShare Order <ID>` | order_issue | allowlisted | 1 |
| c1 | `Your DataShare Order <ID> is ready to download` | ready | allowlisted | 189 |
| c2 | `Your order #<ID> is ready to download` | ready | allowlisted | 1 |
| d | `OFFICIAL: DataShare Order ID: <ID> and <ID> Cancelled` | informational only (DEECA cancellation) | NOT allowlisted: `gis.helpdesk@deeca.vic.gov.au` | 1 |
| e | `Your verification code` | unrecognised (no order ID) | `gis.helpdesk@delwp.vic.gov.au`, not allowlisted | 1 |

- (c) Both ready templates already match `SUBJECT_TEMPLATES` (`datashare_order_ready`, `order_hash_ready`); Plan 06-02 only has to add (a), (b) and (d).
- (d) carries TWO order IDs in a single subject. Both are reported informationally from metadata alone; no escalation was needed and no MIME is fetched (D-101). Plan 06-02's untrusted-subject extractor must therefore return a tuple of IDs, not a single ID.
- (e) stays unrecognised and must never be treated as an order message.
- (f) Every order ID matches `[A-Z0-9]{6}`, including all-letter IDs (for example PFYVKJ and ZALMZM). `_ORDER_ID_PATTERN` needs no change; do not add a digit requirement.

## Live Tracer Measurements

Run on 2026-11-02 by the orchestrator with the operator present: `nix develop path:. -c python run_baseline.py --inventory-only`.

| Measurement | Value |
|-------------|-------|
| Exit code | 0 |
| Runtime | 57 s |
| stdout | only the nix dev-shell banner (the tracer prints nothing itself) |
| Report location | one new directory under `reports/`; `git status --porcelain` showed nothing under `reports/` (git-ignored) |
| `messages_scanned` | 385 |
| Order rows | 33 (status counts: expired 28, no_ready_notification 5) |
| Informational rows | 93, all with reason `origin_unauthenticated` |

The credential used is the O365 application credential. It is read-only but tenant-wide, not scoped to a single mailbox; the whole-Inbox scan did not change that scope (PROHIB-18, T-06-05).

### A4: far-past cutoff - CONFIRMED

Graph accepted the fixed `INVENTORY_CUTOFF_UTC` of 2000-01-01 and the paged scan completed. `graph.py` stays unchanged (D-101).

### A5: signed X-Amz parameters on real links - REFUTED

Every one of the 28 link-bearing rows reported `link_expires_at = "unparseable"`. A redacted structural inspection (scheme, host, path tail and query-key names only) showed that real DataShare archive links are unsigned S3 object URLs on `s3.ap-southeast-2.amazonaws.com` with ZERO query parameters. There is no `X-Amz-Date` and no `X-Amz-Expires`. INV-04's premise ("computed from the presigned URL's signed query parameters") is impossible against real mail.

Consequence, recorded as **D-107**: expiry is age-based. An order is `downloadable` when its latest usable ready notification was received within `[inventory] link_retention_days` of the scan reference time (less the D-96 margin), otherwise `expired`. It stays offline. Presigned parameters, if ever present, may tighten but never extend the window. The true retention period is unknown and will be measured in Phase 9; the configured default is a recorded assumption. INV-04's wording is amended accordingly. The shipped `presigned_expiry` / `link_is_downloadable` helpers remain correct as the tightening input.

Immediate effect on the tracer's output: all 28 link-bearing orders came out `expired` by the "unparseable fails closed" rule. That is a safe default, but it is not a measurement of real expiry, so the 28/5 split must not be read as the real downloadable/expired split.

### Origin finding: 92 of 93 "unauthenticated" ready mails actually pass

92 of the 93 `origin_unauthenticated` messages carry `dkim=pass`, `dmarc=pass`, `compauth=pass`. Since 2026-09-23 Exchange Online prefixes `Authentication-Results` with the RFC 8601 authserv-id `mx.microsoft.com 1;`. v0.1 `origin.parse_authentication_results` raises "token is not name=value" on that bare token and fails closed. 97 ready mails in the older header shape pass; 1 (2026-09-02) genuinely fails with `dmarc=bestguesspass`.

Consequence, recorded as **D-106**: fix `origin.py` in its own new plan (authserv-id as the leading `;` segment, optional version; trusted ids pinned as a closed list under `[mailbox]`, default `mx.microsoft.com`; legacy headers with no authserv-id segment remain accepted; `dmarc=bestguesspass` stays a failure; differential oracle; regression tests from the real header shape with IPs redacted). **This plan did not touch `origin.py`.** Until that plan lands, the tracer's `orders` list is incomplete in a dangerous way: recent orders whose newest ready mail fails the broken parse are classified from an older mail, or as `no_ready_notification`. Whether the 5 `no_ready_notification` rows are caused by this was not investigated.

### Safe Links wrapping

August-era ready mails wrap the archive link in Outlook Safe Links (`aus01.safelinks.protection.outlook.com`), so no archive link is recognised in them. Recorded as **D-108** (Claude default, not yet operator-confirmed): such messages stay unusable with a `candidate_ambiguous` anomaly and are surfaced in the report. Unwrapping is deferred.

### Prediction vs measurement

The plan expected about 32 order rows from the 34-order snapshot minus the two confirmation-only orders. Measured: 33. The difference is mail received since the 2026-09-30 snapshot; the exact split was not further investigated. The plan also expected every row to be downloadable or expired with a timestamp; that was wrong for the reason given under A5.

## Requirements Status

`requirements mark-complete` was NOT run. Each requirement in this plan's frontmatter is withheld, on purpose:

| Requirement | Reason withheld |
|-------------|-----------------|
| INV-01 | The whole-Inbox, no-lookback scan works and is live-verified, but "every order ID from trusted, authenticated mail" is not yet true: the origin parse defect (D-106) drops genuinely authentic recent mail, and confirmation-only and order-issue recognition arrives in Plans 06-02 and 06-05. |
| INV-03 | Per-order newest selection with the (received, ID) key is proven on a fake inbox, but live selection is distorted by the same origin defect, and the equal-timestamp and shuffled-order edge tests are in Plan 06-05. |
| INV-04 | The premise was refuted (A5, D-107). The requirement text itself is being amended; it cannot be marked complete against the original wording. |
| INV-06 | The inventory path never reaches download, HTTP or database code, but INV-06 also requires INV-01..05 to hold; the success event and refusal path are Plan 06-06. |
| RPT-01 | The report exists and is redacted, but the layers / target tables / last-published placeholders and the operator-action list are Plan 06-04. |

## Decisions Made

- `load_config` accepts the five v0.1 sections plus an optional `inventory` section (not an exact six-name set). Measured on a scratch copy during planning: optional name 0 regressions, exact six-name set 7. The v0.1 loaders never read `[inventory]`.
- The report model never stores a URL, subject or body. The URL is used only to compute expiry and is dropped straight after.
- `report_dir` is validated by splitting the raw string on `/`, not through `Path.parts` (see Deviations).
- Live findings D-105..D-108 are recorded in `06-CONTEXT.md` by the orchestrator, not repeated here.

## Deviations from Plan

### Auto-fixed Issues

**1. [Rule 1 - Bug] `./reports` accepted by the `report_dir` validator**
- **Found during:** Task 2 (`InventoryConfigValidationTest`, behavior bullet that requires `"./reports"` to be rejected)
- **Issue:** The plan said to apply the same relative / no `""` `.` `..` check that `load_config` applies to `output_dir`. That check runs over `Path(value).parts`, and `pathlib` silently drops `.` components, so `./reports` passed.
- **Fix:** `load_inventory_config` inspects the raw string split on `/` for `""`, `.` and `..`.
- **Files modified:** `read_mailbox.py`
- **Commit:** `60b70f1`

No other deviations in Tasks 1 and 2. Task 3 changed the plan's downstream assumptions through operator decisions (D-105..D-108) rather than through executor deviation.

## Deferred Issues

- **v0.1 `output_dir` check in `load_config` may share the `./` path-component gap fixed for `report_dir` in `60b70f1`** (`read_mailbox.py` around lines 896-900 iterates `configured_output.parts`; the `run_dir` check around line 965 in `load_discovery_config` does the same). Out of scope here because D-99 forbids changing v0.1 loader behaviour. It is low impact (`./artifacts` resolves to the same directory and still lands inside the config root), but it should be checked and fixed under a deliberate v0.1-loader change. Logged in `.planning/phases/06-inbox-inventory-classification-and-report/deferred-items.md` by the close-out.
- Two `reports/` directories from live runs exist locally (git-ignored); the executor did not remove them.

## Known Stubs

None. The `not_yet_known` placeholders for RPT-01 layers / target tables / last-published are explicitly Plan 06-04 scope and are not present in the tracer report.

## Threat Flags

None. No new network endpoint, auth path or trust-boundary file access beyond the plan's `<threat_model>`. T-06-01..T-06-04 mitigations are implemented and tested; T-06-05 accepted unchanged.

## Self-Check: PASSED

- `5818ee2`, `60b70f1`, `e649d64` all reachable from HEAD.
- Created files present: `run_baseline.py`, `vicmap_acquire/subjects.py`, `vicmap_acquire/expiry.py`, `vicmap_acquire/inventory.py`, `vicmap_acquire/report.py`, `tests/test_run_baseline.py`, `tests/test_inventory_config.py`.
- Full suite: 726 tests, OK.
- `git check-ignore reports/x` reports the path ignored.
