# Phase 6 Deferred Items

Out-of-scope discoveries logged during execution. Not fixed in the plan that found them.

## From 06-01

- **v0.1 `./` path-component gap (D-99 forbids changing v0.1 loader behaviour here).** `load_config` validates `[download] output_dir` by iterating `Path(value).parts`, and `load_discovery_config` does the same for `[extraction] run_dir`. `pathlib` drops `.` components, so `./artifacts` is accepted. Commit `60b70f1` fixed the equivalent for `[inventory] report_dir` by splitting the raw string on `/`. Impact is low (the resolved path still has to sit inside the config root). Fix under a deliberate v0.1-loader change with its own regression test.
  status: acknowledged

## From code review iteration 3 (2026-11-04)

- **Phase 9 input (review IN-01):** a spoofed allowlisted-sender "ready" message that fails authentication can attach the `newer_unauthenticated_message` note and `review_newer_unauthenticated_message` action to a real order row. This fails safe. Phase 9 should treat that note as "needs operator review", not as a permanent refusal to download.
- **Info carry-overs (not fixed):** the stdout success event omits `allowlisted_unrecognised_subject`; the forbidden-module probe only checks at import time; the `inventory.py` docstring says `verify_authenticated_origin` is reused "unchanged". The iteration-1 info items are also still open: a dead symlink check, a double TOML read, duplicated validation, `internal_failure` after a successful write, no fsync of the parent directory, and no fallback for an unreadable query.
  status: acknowledged
