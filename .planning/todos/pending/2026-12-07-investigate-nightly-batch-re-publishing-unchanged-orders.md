---
created: 2026-12-07T02:38:54.122Z
title: Investigate nightly batch re-publishing unchanged orders
area: general
severity: minor
files:
  - run_baseline.py
  - run_scheduled.py
---

## Problem

The first live packaged scheduled cycle (2026-12-07, Phase 11 UAT test 1, batch report
20261207T011233223476Z, 55m41s, exit 0, outcome completed) created a new
`superseded-20261207*` directory for 19 of 30 orders, each with a byte count nearly
identical to that order's previous superseded copy. So each nightly run appears to
re-acquire and re-publish orders whose content has not changed. Disk use stays bounded
by `keep_superseded = 2`, but each night costs about 55 minutes and churns about 5 GB
of superseded copies. Seen in the `prune_artifacts.py` preview straight after the run.

This is batch behaviour from earlier phases, not Phase 11 scheduling.

## Solution

TBD. Check whether `run_baseline` re-publishes an order when its zip or published
content is unchanged, and whether it should skip (or only record proof for) unchanged
orders. Compare the zip hash and published content of a superseded pair for one order,
such as FN31CO `superseded-20261125T064420008804Z` against `superseded-20261207T011446712868Z`.
