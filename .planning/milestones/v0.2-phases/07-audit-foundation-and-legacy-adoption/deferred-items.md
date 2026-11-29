# Phase 7 Deferred Items

Out-of-scope discoveries logged during execution. Not fixed here.

## From 07-04

- **`audit.list_unowned_tables` fails closed on one malformed `staging_validation` row.** If any
  `staging_validation` row names a listed table and its `run_ts` is not the D-32 form
  `YYYYMMDDTHHMMSSZ` (for example the lowercase `20260928t000001z` older live tests insert), the
  whole listing raises `ReadFailed` (`db_audit_read_failed`), because `adoption.ValidationEvidence`
  rejects the timestamp. Measured live during 07-04 against a throwaway `livetest_ogb*` table. The
  two real rows (`20260921T060958Z`, `20260924T083137Z`) are canonical, so the D-128 listing is not
  affected. Failing closed may be the intended behaviour; 07-05 or 07-06 should decide whether to
  skip such rows as evidence instead of failing the whole listing.
  status: acknowledged

## From 07-06

- **`test_manifest.LiveDeliveryRegressionTest` fails after the D-129 fresh download.** The opt-in
  Phase 2 regression runs whenever `artifacts/Order_OK0VUZ.zip` and its provenance sidecar exist,
  and pins the 2026-09-09 delivery's exact facts (feature count 4222035, and more). D-129 moved that
  pair aside to `artifacts/superseded-20260909/` and downloaded the 2026-11-04 delivery
  (4232211 features) to the fixed path, so the full suite now ends `FAILED (failures=1)`:
  `AssertionError: 4222035 != 4232211`. Against the moved-aside pair, the same test, unchanged,
  passes (measured 2026-11-08T23:4xZ with a scratch runner that overrides the two path constants).
  This is a fixture/data drift, not a code regression. The fix is a choice about what the test
  means (re-pin to the new delivery, pin by sha256 to a stable fixture location, or restore the
  old pair), so it is left for the orchestrator or operator.
- **Resolved 2026-11-09 (operator chose "pin to a fixed copy"):** the 2026-09-09 pair moved from
  `artifacts/superseded-20260909/` to the git-ignored fixture folder
  `artifacts/regression/OK0VUZ-20260909/`. The test now reads only that folder and asserts the
  artifact's sha256 (`6a786809...`), so a newer delivery at the live path can no longer change it;
  pointing it at the November file fails on the sha256 assertion (measured). Full suite 1201 OK,
  0 skipped. WINDOWS #17 marked fixed.
  status: acknowledged
