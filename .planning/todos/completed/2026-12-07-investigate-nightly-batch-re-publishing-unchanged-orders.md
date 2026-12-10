---
created: 2026-12-07T02:38:54.122Z
title: Investigate nightly batch re-publishing unchanged orders
area: general
resolved: 2026-12-08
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

See Resolution.

## Resolution

Closed 2026-12-08 as evidence only (D-231, closing D-229). No code change: there is no bypass
bug and `vicmap_acquire/batch_plan.py` is unchanged.

Evidence (data only), from the 2026-12-07 batch report `20261207T011233223476Z`:

- 9 orders were `skip_already_published` (all expired, local zip present); 21 were downloaded.
- Of the 19 downloads that had a prior zip, all 19 differ from their superseded copy in both
  `message_fingerprint` and `sha256` (0 of 19 equal).
- FN31CO: fingerprint `dd5902565ee0e949` (Nov 23), then `3170051c055b6dda` (Nov 25, the
  `superseded-20261207T011446712868Z` copy), then `f748dbd6f1c53702` (current; its ready
  message was received 2026-12-02T06:04:58). 18 of 130 zip members changed by CRC.
- 74GB9W and K6N7VI were first deliveries, not re-publishes.

So the supplier delivered new messages with changed content, and the batch correctly fetched
and published them. The earlier "nearly identical byte count" reading was a similar size, not
identical content.

Decision (D-231): `decide_action` (`vicmap_acquire/batch_plan.py:340-352`) already skips an order
whose local zip fingerprint matches and whose sha is in the audit. That is covered by
`DecisionOracleTest` and `test_d159_a_zip_from_another_delivery_is_not_skipped` in
`tests/test_batch_differential.py`. No second skip path and no audit-keyed skip are added.

The real exposure is a fresh server state directory (no local zips or sidecars), handled by
D-233 in plan 12-06.
