---
created: 2026-12-07T05:03:02.000Z
title: A .batch.lock stand-down can still mask a prior failed last-run.json
area: general
severity: minor
files:
  - vicmap_acquire/scheduled.py
---

## Problem

The start-up `.batch.lock` probe stand-down in `_execute` runs as the `.scheduled.lock`
holder, so it cannot race another scheduled cycle. It still replaces `last-run.json`
with `skipped_lock_held` and exit 0 while a hand-started `ingest_zip` or `run_baseline`
holds `.batch.lock`, so a prior failed record is hidden for that time (scenario B in
`.planning/debug/standdown-overwrites-last-run.md`).

Plan 11-08 (G-11-2a, review WR-01) fixed the `.scheduled.lock` stand-down only; the
`.batch.lock` case was left out of scope by the UAT decision.

## Solution

TBD. Decide whether the `.batch.lock` start-up stand-down should leave `last-run.json`
as found, or carry the prior failure codes forward into its record.
