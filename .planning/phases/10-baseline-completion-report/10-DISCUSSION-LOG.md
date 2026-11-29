# Phase 10 Discussion Log

**Date:** 2026-11-27
**Mode:** default. The question box was dismissed, so the same four choices were asked again as a plain-text list.

## Areas presented

| # | Area | Proposal presented | Operator answer |
|---|------|--------------------|-----------------|
| 1 | How you run it | A new read-only command, `check_baseline.py`. The alternatives were a run_baseline flag or show_audit. | Accepted |
| 2 | Which orders it checks | A fresh read-only inbox scan, so new orders are not missed. The alternative was the last batch run's records only. | Accepted |
| 3 | How "readable" is proven | As the reader: read rows, a spatial query on spatial tables, and the `reltuples` estimate against the loaded count. No full count(*). | Accepted |
| 4 | What it outputs | stdout plus `reports/<ts>/completion.json`. Exit 0 only when every order is complete, 1 otherwise. | Accepted |

Operator reply: "go with your proposals".

## Claude's discretion
- Module layout, and event and reason names.
- Behaviour while a batch holds the lock: refusing is preferred.
- A differential oracle for the completion decision.
- The row-estimate tolerance.

## Deferred
- First-seen order hold.
- Backlog 999.5 and 999.6 (database-server disk check, superseded zip retention).
- OPS-05.
