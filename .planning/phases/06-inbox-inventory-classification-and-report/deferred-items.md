# Phase 6 Deferred Items

Out-of-scope discoveries logged during execution. Not fixed in the plan that found them.

## From 06-01

- **v0.1 `./` path-component gap (D-99 forbids changing v0.1 loader behaviour here).** `load_config` validates `[download] output_dir` by iterating `Path(value).parts`, and `load_discovery_config` does the same for `[extraction] run_dir`. `pathlib` drops `.` components, so `./artifacts` is accepted. Commit `60b70f1` fixed the equivalent for `[inventory] report_dir` by splitting the raw string on `/`. Impact is low (the resolved path still has to sit inside the config root). Fix under a deliberate v0.1-loader change with its own regression test.
