---
phase: "11"
slug: "packaged-scheduled-run"
status: verified
# threats_open = count of OPEN threats at or above workflow.security_block_on severity (the blocking gate)
threats_open: 0
asvs_level: 1
created: "2026-12-04"
---

# Phase 11 — Security

> Per-phase security contract: threat register, accepted risks, and audit trail.

---

## Trust Boundaries

| Boundary | Description | Data Crossing |
|----------|-------------|---------------|
| child step process to orchestrator | Child stdout/stderr lines are parsed into the exit verdict and state | Untrusted event lines (may carry hosts, URLs, secrets) |
| environment to orchestrator | Five secrets are in the environment; only their presence may be checked | Secrets (high) |
| filesystem (config root) to orchestrator | `.scheduled.lock`, `last-run.json`, `standing.json` may be planted or edited | Local state files |
| orchestrator to external monitors | last-run.json and the journal are read by Phase 13 email | Closed codes, validated order IDs, counts |
| operator/Phase 12 settings to vicmap.toml | `[scheduled]` values from a human or a rendered module option | Retention and escalation policy |
| working tree to git | Generated state at the config root could be committed | Run history |
| artifacts/, reports/, runs/ to the retention planners | Names, links and contents may be planted or half-written | Directory entries that may be deleted |
| retention to concurrent writers | Batch, ingest_zip, stage_order, publish_order write the same trees | Locked directories |
| systemd/operator signals to orchestrator | SIGTERM may arrive at any point of the cycle | Signal |
| caller environment to wrapped CLI | Shell or unit may carry PYTHONPATH, user-site or PATH entries | Code-loading paths |
| repository working tree to the Nix store | Flake source is copied world-readable into /nix/store | Source files |

---

## Threat Register

| Threat ID | Category | Component | Severity | Disposition | Mitigation | Status |
|-----------|----------|-----------|----------|-------------|------------|--------|
| T-11-01 | Information disclosure | scheduled.classify_step / run_finished / last-run.json | high | mitigate | Only rebuilt evidence events and closed codes cross (`vicmap_acquire/scheduled.py` module doc, `_STEP_UNRECOGNISED`); canary secrets test in `tests/test_run_scheduled.py` | closed |
| T-11-02 | Spoofing | scheduled.classify_step | high | mitigate | Fail closed to `step_output_unrecognised` (`vicmap_acquire/scheduled.py:189`); oracle in `tests/test_scheduled_classify_differential.py` | closed |
| T-11-03 | Tampering | .scheduled.lock | medium | mitigate | `O_NOFOLLOW`, `O_CLOEXEC`, `0o600`, kernel flock (`vicmap_acquire/runlock.py`) | closed |
| T-11-04 | Information disclosure | scheduled.preflight | high | mitigate | Presence check only `isinstance(value, str) and value.strip()` (`vicmap_acquire/scheduled.py:1212`); canary test over stdout, stderr, last-run.json | closed |
| T-11-05 | Tampering | last-run.json writer | medium | mitigate | Same-dir temp, fsync, `os.replace`, directory fsync, temp unlink, `state_write_failed` (`vicmap_acquire/scheduled_state.py`) | closed |
| T-11-06 | Elevation of privilege | tests | high | mitigate | Tests inject stub `script_dir` and `FAKE_ENVIRON` (`tests/test_run_scheduled.py:221-231`) | closed |
| T-11-07 | Tampering | load_scheduled_config | medium | mitigate | Exact key set and bounded integers (`vicmap_acquire/config.py:66+`); bounds matrix in `tests/test_scheduled_config.py` | closed |
| T-11-08 | Information disclosure | .gitignore / repository | low | mitigate | `.gitignore` lines 29-36; proven by `git check-ignore` in `tests/test_repository_policy.py` | closed |
| T-11-09 | Tampering | delete_superseded / delete_report_directory | high | mitigate | lstat decisions, `O_RDONLY\|O_DIRECTORY\|O_NOFOLLOW\|O_CLOEXEC` opens, dir_fd unlink/rmdir, re-check before delete (`vicmap_acquire/artifact_retention.py:98,168`) | closed |
| T-11-10 | Tampering | plan_superseded | high | mitigate | Strict `superseded-<ts>` regex (`artifact_retention.py:67`); live pair byte-identical test (`tests/test_artifact_retention.py:695`, `tests/test_prune_artifacts.py:302`) | closed |
| T-11-11 | Tampering | parse_report_timestamp | medium | mitigate | strptime plus exact round trip through `report_directory_name` (`artifact_retention.py:134-145`); oracle fuzz | closed |
| T-11-12 | Information disclosure | prune_artifacts output | medium | mitigate | `SuccessEvent.artifact_retention_reviewed` accepts only validated names, anomalies via `render_drop_file_name` (`vicmap_acquire/evidence.py:2080-2095`); no-path test (`tests/test_prune_artifacts.py:515`) | closed |
| T-11-13 | Denial of service | retention during a batch | medium | mitigate | `runlock.acquire_run_lock` held for the whole pass, refuses with `batch_lock_held` (`prune_artifacts.py:162-165`) | closed |
| T-11-14 | Spoofing | classify_step | high | mitigate | Rebuild re-validation, closing-event/count/rc consistency; oracle leak count 0 and mutants (`tests/test_scheduled_classify_differential.py`) | closed |
| T-11-15 | Information disclosure | last-run.json / run_finished | high | mitigate | `LeakageCanaryTest` with host, URL and extra-key canaries (`tests/test_scheduled.py:1923`) | closed |
| T-11-16 | Repudiation | exit contract drift | medium | mitigate | Contract test drives real CLIs (`tests/test_scheduled_contract.py`); `git diff 7d78f49 HEAD` over run_baseline/check_baseline/prune_staging/batch is empty | closed |
| T-11-17 | Tampering | plan_runs / delete_run_directory | high | mitigate | lstat at both levels, regex first, re-check before delete (`artifact_retention.py:448-463`) | closed |
| T-11-18 | Repudiation | runs/ evidence loss | high | mitigate | Operator decision gate recorded in 11-05; `kept_latest_proof` rule pinned by tests and mutants (`tests/test_artifact_retention_differential.py`); dry run by default | closed |
| T-11-19 | Denial of service | deleting a run directory in use | medium | mitigate | Batch lock for the whole pass; strict `older_than_days` age gate (`artifact_retention.py:330-346,577`) | closed |
| T-11-20 | Tampering | read_standing | high | mitigate | Bounded read (`_MAX_READ_BYTES`, `MAX_STANDING_CONDITIONS`), exact schema, `standing_state_invalid`, never rewritten (`vicmap_acquire/scheduled_state.py:29,314-353`) | closed |
| T-11-21 | Repudiation | advance_standing | high | mitigate | Oracle counts `missed_escalation` (must be 0) (`tests/test_scheduled_standing_differential.py:225`) | closed |
| T-11-22 | Denial of service | SIGTERM handling | medium | mitigate | `terminate_on_sigterm` forwards to the child, exit 143 (`vicmap_acquire/scheduled.py:111,268`); real-driver bounded-exit test (`tests/test_run_scheduled.py:1282+`) | closed |
| T-11-23 | Elevation of privilege | wrappers | medium | mitigate | `--unset PYTHONPATH`, `--set PYTHONNOUSERSITE 1`, `--prefix PATH` GDAL (`flake.nix:150-154`); planted-module and decoy-PATH smoke test (`tests/test_packaged_smoke.py:246-271`) | closed |
| T-11-24 | Information disclosure | packages.default / store | high | mitigate | `lib.fileset` of `*.py` only (`flake.nix:165-169`); `WrapperSetTest` asserts no secret env name (`tests/test_packaged_smoke.py:145-182`) | closed |
| T-11-25 | Denial of service | flake references | medium | mitigate | Git flake `.#default` only, never `path:` (`tests/test_packaged_smoke.py:16`; project memory prohibition) | closed |
| T-11-26 | Tampering | Python dependency set | medium | mitigate | pythonEnv packages identical to the 7d78f49 dev shell set; `ps.requests` not added (only the existing python-o365 dependency) | closed |
| T-11-SC | Tampering | npm/pip/cargo installs | high | mitigate | No new package installed in any plan (RESEARCH Package Legitimacy Audit) | closed |
| T-11-27 | Tampering | run_cycle / _conclude (last-run.json) | high | mitigate | `write_state = False` only in the `RunLockHeld` branch (`vicmap_acquire/scheduled.py:1446-1450`); `_conclude` skips `read_last_success` and the write when False (`scheduled.py:1542`); `ScheduledLockStandDownStateTest` holder-final-emit interleavings (`tests/test_scheduled.py:1880`) | closed |
| T-11-28 | Repudiation | stand-down masking a prior failure | high | mitigate | Same gate; real-holder end-to-end test keeps a prior failed record byte-identical (`tests/test_run_scheduled.py:1039`); `run_finished` still emitted | closed |
| T-11-29 | Repudiation | .batch.lock start-up stand-down | low | accept | Accepted (see Accepted Risks Log); todo `.planning/todos/pending/2026-12-07-batch-lock-standdown-can-mask-a-prior-failure.md` | closed |
| T-11-30 | Spoofing | classify_step (retention, staging_prune closing events) | high | mitigate | Field-by-field cross-check against `expected_closing` in `_output_is_inconsistent` (`scheduled.py:679`), failed + `step_output_unrecognised`; `RequestedClosingTest` (`tests/test_scheduled.py:957`) | closed |
| T-11-31 | Denial of service | retention/staging prune silently not pruning | high | mitigate | Real `prune_artifacts.main` without `--yes` classifies failed (`tests/test_scheduled_contract.py:849`); staging age echo pinned (`tests/test_scheduled_contract.py:746`); list-mode stub exits 1 (`tests/test_run_scheduled.py:544`) | closed |
| T-11-32 | Tampering | callers of classify_step omitting the expectation | medium | mitigate | `ValueError` unless key set equals `_EXPECTED_CLOSING_FIELDS[step]` (`scheduled.py:267,805-807`); `ExpectedClosingGuardTest` (`tests/test_scheduled.py:1038`) | closed |
| T-11-33 | Repudiation | classify differential oracle | medium | mitigate | `REQUEST_FLAGS` through real constructors (`tests/test_scheduled_classify_differential.py:157`); echo-back mutant test (`:1322`); `ImportIndependenceTest` | closed |

*Status: open · closed · open — below high threshold (non-blocking)*
*Severity: critical > high > medium > low — only open threats at or above workflow.security_block_on count toward threats_open*
*Disposition: mitigate (implementation required) · accept (documented risk) · transfer (third-party)*

---

## Accepted Risks Log

| Threat ID | Risk | Rationale | Accepted |
|-----------|------|-----------|----------|
| T-11-29 | A `.batch.lock` start-up stand-down (hand-started ingest holding `.batch.lock`) can still replace a prior failed `last-run.json` | Taken by the `.scheduled.lock` holder, so it cannot race another cycle; out of scope by the 11-UAT decision (G-11-2a covers only `.scheduled.lock`); tracked as a pending todo for a later decision | 2026-12-07 (11-08 plan threat register) |

*Accepted risks do not resurface in future audit runs.*

---

## Security Audit Trail

| Audit Date | Threats Total | Closed | Open | Run By |
|------------|---------------|--------|------|--------|
| 2026-12-04 | 27 | 27 | 0 | gsd-secure-phase (L1 grep-depth, register authored at plan time; auditor skipped per short-circuit rule) |
| 2026-12-07 | 34 | 34 | 0 | gsd-secure-phase re-audit after gap-closure plans 11-08..11-10 (7 new threats T-11-27..33; L1 grep-depth; auditor skipped per short-circuit rule; T-11-29 accepted low) |

Summary threat flags (11-01 to 11-10): none. Every summary states its new surface is covered by the plan register.

---

## Sign-Off

- [x] All threats have a disposition (mitigate / accept / transfer)
- [x] Accepted risks documented in Accepted Risks Log
- [x] `threats_open: 0` confirmed
- [x] `status: verified` set in frontmatter

**Approval:** verified 2026-12-04; re-verified 2026-12-07

## Security Audit 2026-12-07

| Metric | Count |
|---|---|
| Threats found | 34 |
| Closed | 34 |
| Open | 0 |

## Security Audit 2026-12-22

| Metric | Count |
|---|---|
| Threats found | 34 |
| Closed | 34 |
| Open | 0 |
