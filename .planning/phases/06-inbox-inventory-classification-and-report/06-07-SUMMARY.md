---
phase: 06-inbox-inventory-classification-and-report
plan: 07
subsystem: inbox-inventory
tags: [origin, authentication-results, rfc8601, authserv-id, differential-oracle, fail-closed, v0.1-fix]

requires:
  - phase: 06-01
    provides: "run_baseline.py --inventory-only tracer and the live measurement that exposed the origin defect (92 of 93 origin_unauthenticated ready mails actually pass)"
provides:
  - "origin.parse_authentication_results_field: RFC 8601 authserv-id and optional version read from the leading segment"
  - "origin.authentication_results_pass: total header-set verdict with a pinned, closed trusted-id list; untrusted ids fail the whole verification closed"
  - "[mailbox] trusted_authserv_ids: optional closed list, default and shipped value mx.microsoft.com, validated in both policy validators and threaded into every OriginPolicy"
  - "tests/test_origin_differential.py: 5000-case regex-free oracle for the header-set verdict under three trusted-list policies"
affects: [06-03, 06-05, 06-06]

actuals:
  tokens: 16600
  tasks: 3
  commits: 3
plan_head_before: a6ce782f3901fa2dba8a8307f341397ede37a8a0
plan_head_after: 6f84c0cbad1136e1afa037d5946d2ab205540364
commits: 3

tech-stack:
  added: []
  patterns:
    - "Closed trusted-id list: an Authentication-Results header under any id outside the list fails the whole verification closed; it is never skipped"
    - "ASCII-only header text (TAB and 0x20-0x7E) so casefold and Unicode-whitespace confusables cannot match"
    - "Optional config key with a closed default, shipped explicitly in vicmap.toml so it is reviewable, validated in both policy validators"

key-files:
  created:
    - tests/test_origin_differential.py
    - tests/test_origin_config.py
  modified:
    - vicmap_acquire/origin.py
    - vicmap_acquire/candidates.py
    - vicmap_acquire/inventory.py
    - read_mailbox.py
    - run_baseline.py
    - vicmap.toml
    - tests/test_origin.py

key-decisions:
  - "R1 (operator CONFIRMED 2026-11-02): a header carrying an untrusted authserv-id fails the whole verification closed rather than being skipped"
  - "R2: trusted_authserv_ids is an optional [mailbox] key with the closed default mx.microsoft.com, shipped explicitly in vicmap.toml (0 regressions measured, against 13 for a required key)"
  - "R3: Authentication-Results text must be ASCII, because casefold folds U+017F to s and U+212A to k and split() splits on U+00A0"
  - "R4: within one header the last verdict for a method and the last value of a property still win (unchanged v0.1 behaviour); AND across headers means an injected header cannot rescue a failing genuine one"

patterns-established:
  - "Pin trust to the receiving infrastructure's own identifier, and treat any other identifier as a reason to fail rather than a header to ignore"

requirements-completed: []
# INV-01 and INV-05 are deliberately WITHHELD; see "Requirements Status".

duration: about 25min (task commits 16:54-17:00, plus the live re-measure and close-out)
completed: 2026-11-02
status: complete
---

# Phase 6 Plan 07: RFC 8601 Authserv-ID Fix and Pinned Trusted IDs Summary

**`origin.py` now reads Exchange Online's RFC 8601 `mx.microsoft.com 1;` prefix, pins it to a closed `[mailbox] trusted_authserv_ids` list, and fails closed on every other id, malformed first segment or non-ASCII byte. The live inventory fell from 93 `origin_unauthenticated` rows to exactly 1, the genuine `dmarc=bestguesspass` message, with 0 genuine messages stranded. A 5000-case independent oracle finds 0 leaks and 0 strands under three trusted-list policies.**

## Performance

- **Duration:** about 25 min including the live re-measure (task commits 16:54 to 17:00 on 2026-11-02).
- **Tasks:** 3 of 3, all `type="auto"` with `tdd="true"`. Task 3 carried a live human-check, resolved by the operator and orchestrator in this continuation.
- **Files:** 7 modified, 2 created. 1366 insertions, 48 deletions.
- **Tests:** full suite `python -m unittest discover -s tests -p 'test_*.py'` ran 786 tests, OK (755 before this plan, so 31 new).

## Accomplishments

- **The defect.** Since 2026-09-23 Exchange Online prefixes every `Authentication-Results` header with the authserv-id `mx.microsoft.com 1;`. v0.1 `parse_authentication_results` raised "token is not name=value" on that bare token and failed closed on every delivery since. `parse_authentication_results_field` now reads the leading segment as an authserv-id only when it is one bare token plus an optional all-ASCII-digit version with no `name=value` token. Legacy headers with no id segment still parse, so earlier passing mail does not regress.
- **Pinning (T-06-20).** `authentication_results_pass` counts a header only when it is legacy or carries an id equal (ASCII-case-insensitively) to an entry in the closed list with version absent or `1`. Any other id fails the whole set. Look-alikes (`mx.microsoft.com.evil.example`, `mx.microsoft.co`, `mx.microsoft.com.`, a U+017F look-alike, a quoted id) cannot help an attacker.
- **Config (T-06-23).** `[mailbox] trusted_authserv_ids` is optional, defaults to `DEFAULT_TRUSTED_AUTHSERV_IDS = ("mx.microsoft.com",)`, and is shipped explicitly in `vicmap.toml`. When present it must be a non-empty list of distinct lowercase hostnames with no wildcard and no trailing dot. `_validate_trusted_authserv_ids` runs in both `validate_acquisition_policy` and `validate_inventory_policy`, so `dataclasses.replace` bypasses are rejected.
- **Threading.** The list reaches `run_acquisition` and `run_provenance` (then `recognize_candidate` and `CandidatePolicy`) and `load_inventory_config` (then `run_baseline`, `InventoryPolicy` and `run_inventory`). Tests prove a config of `["mx.example.net"]` rejects a real-shape `mx.microsoft.com` ready mail on both paths, and the default accepts it.
- **This also fixes v0.1 `read_mailbox.py`.** The four v0.1 CLIs (acquisition, provenance and their siblings) have been rejecting every DataShare delivery since 2026-09-23 because they share `verify_authenticated_origin`. They now authenticate post-2026-09-23 mail again, with no change to any other v0.1 rule (D-99).

## Task Commits

1. **Task 1: Parse RFC 8601 authserv-id, pin trusted ids, thread through OriginPolicy builders** - `56bbf66` (fix)
2. **Task 2: Differential oracle, purity check and import independence** - `ada8de7` (test)
3. **Task 3: Configure and thread `[mailbox] trusted_authserv_ids`** - `6f84c0c` (feat)

**Plan metadata:** the final `docs(06-07)` commit that adds this file, STATE.md, ROADMAP.md and the phase deferred-items file if changed.

## Differential Results

Seed 20260930, 5000 header sets, each evaluated under one of three trusted-list policies chosen by the rng (`("mx.microsoft.com",)`, `("mx.example.net",)`, `()`). The oracle imports nothing from `origin.py` except the function under test, and uses no `re`, no `email`, and no casefold, lower, isascii or isspace.

| Measure | Result |
|---------|--------|
| Leak-direction disagreements (implementation passes, oracle fails) | 0 |
| Strand-direction disagreements (baseline 0) | 0 |

Verdicts reached per policy (accepted / rejected):

| Policy | Accepted | Rejected |
|--------|----------|----------|
| `mx.microsoft.com` | 136 | 1543 |
| `mx.example.net` | 111 | 1601 |
| empty | 69 | 1540 |

Non-vacuity: the corpus accepted 89 cases whose first value carries a trusted id and 225 legacy-only cases. Rejections by generator label: `bestguesspass` 615, untrusted id 1127, bad version 456, non-ASCII 1649. Both verdicts occur under every policy.

No real leak was found, so `origin.py` needed no fix from Task 2.

### Oracle sensitivity (measured, not asserted)

A zero-leak result only means something if the corpus can produce leaks. Against deliberately weakened copies of the implementation (scratch interpreter, not committed):

| Mutant | Leaks reported |
|--------|----------------|
| untrusted-id check skipped | 296 |
| any version accepted | 7 |
| ASCII rule dropped | 21 |

## Live Origin Measurement (Task 3 human-check)

Run on 2026-11-02 by the orchestrator with the operator present: `nix develop path:. -c python run_baseline.py --inventory-only`. The credential (O365_AUTH_ID, O365_AUTH_SECRET, TENANT_ID) is read-only but tenant-wide, not scoped to a single mailbox. Nothing was downloaded.

| Measure | Value |
|---------|-------|
| Exit code | 0 |
| Runtime | 97 s |
| New output | one git-ignored `reports/<UTC>/` directory; `git status --porcelain` clean |
| messages_scanned | 385 |
| order rows | 33 (expired 28, no_ready_notification 5) |
| informational rows | exactly 1: reason `origin_unauthenticated`, received 2026-09-02, the `dmarc=bestguesspass` message |
| informational before this plan (06-01 run) | 93 |
| T-06-24 strands (genuine message rejected under R1) | 0 |

The 33 order rows all still have `link_expires_at` "unparseable". That is expected: the D-107 age rule lands in Plan 06-03, not here. The 5 `no_ready_notification` rows are unchanged, so those are not caused by the origin defect (the question 06-01 left open).

### Operator decision on resolution R1

**R1 CONFIRMED.** A header carrying an untrusted authserv-id fails the whole verification closed rather than being skipped. The live run produced no stranded genuine message, so the stranding cost anticipated in T-06-24 did not materialise on today's mailbox.

## Decisions Made

- R1 to R4 as listed in the frontmatter. R1 is operator-confirmed; R2 to R4 were planner resolutions within D-106 and held without change.
- The default trusted id lives in exactly one place in Python (`DEFAULT_TRUSTED_AUTHSERV_IDS` in `origin.py`); `candidates.py`, `inventory.py` and `read_mailbox.py` import it.

## Deviations from Plan

None - plan executed exactly as written.

## Requirements Status

`requirements mark-complete` was NOT run. Each requirement in this plan's frontmatter is withheld, consistent with 06-01 and 06-02:

| Requirement | Reason withheld |
|-------------|-----------------|
| INV-01 | The authentic-origin half is now true and live-verified: genuine post-2026-09-23 mail authenticates, and informational fell from 93 to 1. But "every order ID from trusted, authenticated mail" also needs confirmation-only and order-issue recognition wired into per-message dispositions, which is Plan 06-05. |
| INV-05 | An auth-failed or untrusted-id message is no longer promoted (only the one genuinely failing message lands in informational). But the informational section that consumes order references, and its `InformationalPathTest`, is Plan 06-05; T-06-07 is only fully closed there. |

## Deferred Issues

None from this plan. The `./` path-component question on the v0.1 `output_dir` check is already logged in the phase `deferred-items.md` from 06-01.

## Known Stubs

None.

## Threat Flags

None. No new endpoint, auth path or file access beyond what the plan's threat model covers. Dispositions:

| Threat | Disposition | Evidence |
|--------|-------------|----------|
| T-06-20 authserv-id spoofing | mitigated | `AuthservIdRegressionTest`; 5000-case oracle, 0 leaks; sensitivity run shows 296 leaks if the check is skipped |
| T-06-21 legacy header acceptance | mitigated | `test_injected_passing_header_cannot_rescue_a_genuine_failing_verdict` kept green; (trusted fail, legacy pass) header-set test |
| T-06-22 header text confusables | mitigated | ASCII-only rule (R3); sensitivity run shows 21 leaks if dropped; oracle uses no casefold or regex |
| T-06-23 config tampering | mitigated | `TrustedAuthservConfigTest`; validation in both policy validators |
| T-06-24 genuine mail stranded | accepted, measured | live run: 0 strands |
| T-06-SC package installs | accepted | stdlib only |

## Self-Check: PASSED

- Commits `56bbf66`, `ada8de7`, `6f84c0c` reachable from HEAD; ledger base `a6ce782` matches `.git/gsd-plan-head-before-06-07`; `git rev-list --count` over the ledger range is 3.
- Created files present: `tests/test_origin_differential.py`, `tests/test_origin_config.py`; modified files present.
- Full suite re-run before writing this file: 786 tests, OK.
- Working tree clean before this file was written; the live run left nothing tracked under `reports/`.
