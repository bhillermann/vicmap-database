# Phase 6: Inbox Inventory, Classification and Report - Discussion Log

> **Audit trail only.** Do not use as input to planning, research, or execution agents.
> Decisions are captured in CONTEXT.md — this log preserves the alternatives considered.

**Date:** 2026-09-30
**Phase:** 6-Inbox Inventory, Classification and Report
**Areas discussed:** Classification edge rules, CLI shape & config, Scan failure & exit codes (Report format & location not selected; left to Claude's discretion)

---

## Classification edge rules

**Order with both an issue email and ready notifications**

| Option | Description | Selected |
|--------|-------------|----------|
| Latest event wins | Newer issue → order-issue; newer ready → classify by link, earlier issue noted | ✓ |
| Issue always wins | Any issue email → order-issue, report only | |
| Ready always wins | Classify by latest ready link; issue informational | |

**Trusted sender address failing DKIM/DMARC/compauth**

| Option | Description | Selected |
|--------|-------------|----------|
| Informational only | Treat like untrusted sender; scan continues | ✓ |
| Abort the scan | Treat as an incident | |
| Flag the order | Warning on the order row; classify from trusted mail | |

**Link near expiry**

| Option | Description | Selected |
|--------|-------------|----------|
| Configurable safety margin | Downloadable only if valid for ≥ margin (default ~1h) | ✓ |
| Strict expiry time | Downloadable until signed expiry | |
| You decide | | |

**Malformed trusted ready email (0/2+ links, ID mismatch)**

| Option | Description | Selected |
|--------|-------------|----------|
| Per-order anomaly | Mark message unusable, fall back to next-newest valid ready email, report anomaly | ✓ |
| Order blocked, no fallback | Strict v0.1 D-12 | |
| Abort the scan | | |

---

## CLI shape & config

| Question | Options | Selected |
|----------|---------|----------|
| Entry point | `run_baseline.py --inventory-only` / standalone `inventory_orders.py` | `run_baseline.py --inventory-only` |
| `lookback_days` / `allowed_order_ids` | Keep for v0.1 CLIs only / optional narrowing filters / remove | Keep for v0.1 CLIs only |
| Report location | Timestamped file per run / fixed path overwritten / stdout only | Timestamped file per run |
| Graph scan | Reuse `iter_message_metadata` / you decide | Reuse `iter_message_metadata` |

---

## Scan failure & exit codes

| Question | Options | Selected |
|----------|---------|----------|
| MIME fetch fails for one message | Abort whole scan / mark order `scan_incomplete` | Abort whole scan |
| Exit code with outstanding operator actions | 0 when scan succeeded / distinct non-zero (e.g. 2) | 0 when scan succeeded |
| Report write fails | Hard failure / you decide | Hard failure |

---

## Claude's Discretion

- Report format and field layout (area not selected)
- Subject regex templates, handling of missing expiry params (fail closed), scan reference time, flag names, event vocabulary, defaults

## Deferred Ideas

- Phase 9: whether to act on a D-97 fallback link or require a zip
- Audit persistence of inventory → Phase 7/9
