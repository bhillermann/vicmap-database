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
