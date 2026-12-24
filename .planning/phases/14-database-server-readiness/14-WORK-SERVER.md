# Phase 14: Work Server Record (plan 14-03)

Operator-measured facts about the work server, recorded for plan 14-07. Numbers, booleans, versions, counts and decided values only: no host name, address, device name, user name (other than the fixed role names) or password.

**Environment correction (found during the operator checkpoint, contradicts research A2).** On the work server PostgreSQL runs inside a rootless container owned by the operator's own account, not as a NixOS `services.postgresql` service. There is no `postgres` OS user, no `/var/lib/postgresql` on the host and no PostgreSQL systemd unit. The host's port 5432 is forwarded into the container by the rootless container runtime's user-mode networking, and the vicmap service's `[database]` host is a loopback address on that port. The container's data directory is a bind mount of a directory under the operator's home directory (path omitted) onto `/var/lib/postgresql/data` inside the container. Every command below was therefore run through the container's own `psql` with the container's superuser role instead of `sudo -u postgres psql`.

Consequences for D-228 ("PostgreSQL on the same host"): true in network and filesystem terms, false in the NixOS sense. `services.postgresql.enable` is false on the work server, so the 14-05 provisioning unit does not apply there (the remote `vicmap-provision-db` path is used) and the 14-07 default `databaseDisk.mode` (local only when `services.postgresql.enable` is true) resolves to `off` there. See "Plan 14-07 assumptions this invalidates" at the end.

## Layout (A2)

| Item | Question | Answer |
|------|----------|--------|
| 1 | Container data bind mount and `/var/lib/vicmap-database` on the same filesystem (checked with `df -P` on the host directory behind the bind mount) | yes |
| 1 | Available bytes on that filesystem | 685187375104 |
| 2 | `data_directory` starts with `/var/lib/postgresql/` | yes, but inside the container's own namespace (value `/var/lib/postgresql/data`); the host has no such path |
| 2 | `server_version_num` | 170005 (PostgreSQL 17.5, not the 18.6 the research assumed) |
| 3 | `pg_wal` is a symlink | no (a plain directory inside the data directory) |
| 3 | `pg_wal` target on another filesystem | not applicable |
| 4 | Extra tablespaces (outside `pg_default` and `pg_global`) | 0 |
| extra | `pg_available_extensions` rows named `system_stats` | 0 (the extension is not available in the container image) |

An earlier reading of 675329396 available bytes was taken against a path that did not exist on the host and is discarded; 685187375104 is the measurement.

### Paths decision

The plan's rule gives `["/var/lib/postgresql"]` when the data directory is under it, `pg_wal` is not on another filesystem and there are no tablespaces. All three conditions hold as reported, so the literal output of the rule is `["/var/lib/postgresql"]`. That output cannot be used on this host: `/var/lib/postgresql` is a path inside the container, not on the host, and the gate measures the host's filesystems with `statvfs` on the path exactly as given (D-258, no nearest-ancestor fallback). `["/var/lib/postgresql"]` would raise `FileNotFoundError` on every scheduled run and the gate would report the database space as unmeasurable (D-260), failing every order closed.

The rule's purpose is to name a traversable path on the filesystem that holds the database's data and WAL. The operator verified that the container's data bind mount shares a filesystem with `/var/lib/vicmap-database`. D-258 already says paths on the same filesystem are counted once and each is measured as given, so `/var/lib/vicmap-database` (the service's own state directory, always traversable under its hardening) measures exactly the filesystem the database grows on. `pg_wal` is inside the data directory and there are no tablespaces, so no extra mount point is needed.

For the work server's host configuration (not the module default): `services.vicmap-database.databaseDisk.paths = [ "/var/lib/vicmap-database" ]` and `services.vicmap-database.databaseDisk.mode = "local"` set explicitly. This is an application of D-258 to the container discovery, not a new rule, and is flagged for the orchestrator because it departs from the literal rule output.

One caveat the operator should keep in mind: "same filesystem" was established with `df`, which compares mounts. If the home directory and `/var/lib` were ever different subvolumes of one filesystem (for example btrfs), `statvfs` would still report the shared pool, but `st_dev` could differ and the gate would count them separately; that is harmless here because only one path is listed.

## Roles and owners (A6)

Schema owners (item 5; columns: schema, owner is `vicmap_loader` or `vicmap_reader`, owner is a superuser):

| Schema | Owner is loader or reader | Owner is superuser |
|--------|---------------------------|--------------------|
| vicmap | true | false |
| vicmap_staging | true | false |
| vicmap_audit | false | true |

Role attributes (item 6):

| Role | rolsuper | rolcreatedb | rolcreaterole | rolreplication | rolbypassrls | rolcanlogin |
|------|----------|-------------|---------------|----------------|--------------|-------------|
| vicmap_loader | false | false | false | false | false | true |
| vicmap_reader | false | false | false | false | false | true |

Privileges (item 7):

| Check | Result |
|-------|--------|
| `vicmap_reader` has CREATE on schema `vicmap` | false |
| `vicmap_reader` has CREATE on the database | false |
| `vicmap_loader` has CREATE on schema `public` | false |

Item 8: tables in `vicmap` the loader could not SELECT: 0.

**A6 verdict: pass.** `vicmap` and `vicmap_staging` are owned by `vicmap_loader`; `vicmap_audit` is owned by a superuser that is neither role; both roles carry none of SUPERUSER, CREATEDB, CREATEROLE, REPLICATION, BYPASSRLS and can log in; the reader has no CREATE on `vicmap` or the database; the loader has no CREATE on `public`; item 8 is 0. A provisioning run on this server would therefore not fail closed on drift (D-266), provided it connects as the container's superuser.

## K re-measure (A1)

Source: output 1 (unpacked bytes from each zip's member sizes) joined to output 2 (`sum(pg_total_relation_size)` of the order's tables) on order ID. All 31 orders with a zip on disk appear in both lists, so none is "not paired". Sorted by ratio, worst first. Ratio is live bytes divided by unpacked bytes.

| Order | Unpacked bytes | Live bytes | Live / unpacked |
|-------|----------------|------------|-----------------|
| H05IWG | 178889197 | 2183823360 | 12.21 |
| FN31CO | 111787328 | 1337163776 | 11.96 |
| 4GIQ8P | 420182535 | 4839473152 | 11.52 |
| L58GWV | 97106935 | 981958656 | 10.11 |
| OE8FWD | 616190477 | 6061654016 | 9.84 |
| D0TXIT | 671251903 | 6477611008 | 9.65 |
| 3PVF04 | 675188936 | 6272909312 | 9.29 |
| PFYVKJ | 270045152 | 2499346432 | 9.26 |
| 2LOGVX | 661509445 | 6073909248 | 9.18 |
| FGR5VO | 1162642886 | 10321231872 | 8.88 |
| C7K9XG | 1155954068 | 10245505024 | 8.86 |
| 29HCC2 | 251162410 | 2213216256 | 8.81 |
| D0DKRL | 137619528 | 1204813824 | 8.75 |
| S57L1Q | 619593451 | 5112594432 | 8.25 |
| J4DHTP | 9897376 | 71835648 | 7.26 |
| AB34GQ | 543010567 | 3744825344 | 6.90 |
| OK0VUZ | 978859612 | 6252593152 | 6.39 |
| L6FDRA | 669445225 | 3769778176 | 5.63 |
| A90ZDU | 2852656002 | 15874744320 | 5.56 |
| 93UG5K | 1595664953 | 8625291264 | 5.41 |
| NV0EFW | 73176057 | 287031296 | 3.92 |
| 5Y6O5K | 1027124033 | 2839609344 | 2.76 |
| 1MJGW0 | 1851263 | 4866048 | 2.63 |
| AOO7CK | 43782730 | 112738304 | 2.57 |
| RJQ9XM | 389642718 | 997670912 | 2.56 |
| RWF5Z3 | 1933049 | 4833280 | 2.50 |
| 9MR244 | 1266031 | 3153920 | 2.49 |
| ZALMZM | 611799 | 1482752 | 2.42 |
| 74GB9W | 25904084 | 58892288 | 2.27 |
| K6N7VI | 92615776 | 182673408 | 1.97 |
| JDOV8L | 271649 | 434176 | 1.60 |

Arithmetic (fixed rule, no judgment):

- worst ratio = 2183823360 / 178889197 = 12.21 (order H05IWG)
- K_needed = 2 x 12.21 = 24.42 (two copies coexist until the swap)
- decided multiple = max(6, ceil(24.42 x 1.15)) = max(6, ceil(28.08)) = max(6, 29) = **29**

Dev comparison (research Spike 1): worst ratio 2.32 (PFYVKJ), K_needed 4.64, multiple 6, leaving 29 percent headroom. The work server's worst ratio is 5.3 times the dev worst, and the same order PFYVKJ measures 9.26 here against 2.32 on dev, a factor of 4. Research A1 is therefore refuted: the dev defaults of 6 would have been too low by a factor of about 5 and a swap would have run a disk full. The gate with multiple 29 requires about 82.7 GB free for the largest order on disk (A90ZDU, 2852656002 unpacked bytes), against 685187375104 bytes available.

Unexplained, flagged for the operator and not blocking: a 4x gap on the same order between two servers on the same PostgreSQL major version points to something in the work server's live sizes that the dev database lacks. Candidates are table or index bloat after repeated republishes, extra indexes, or target tables shared between orders being counted once per order by the measurement join. The decided multiple follows the plan's rule on the measured worst ratio regardless; if the cause is found and removed, the multiple can be lowered by re-running this measurement.

## WAL (Pitfall 1)

| Setting | Value |
|---------|-------|
| max_wal_size (bytes) | 1073741824 |
| archive_mode | off |
| replication slots | 0 |

Decided floor = max(21474836480, 10 x 1073741824) = max(21474836480, 10737418240) = **21474836480** (20 GiB). The 20 GiB constant dominates because max_wal_size is the PostgreSQL default.

Open risk: none recorded. archive_mode is off and there are no replication slots, so pg_wal is bounded by max_wal_size plus the transient overshoot measured in research Spike 2 (peak 1.17 GB on the 1 GB default), which the floor covers. If archiving or a replication slot is added later, pg_wal can grow without bound and the gate cannot see it.

## Co-location and leftovers (D-256)

Item 1 is yes: the database's filesystem is the same one that holds `/var/lib/vicmap-database`, so leftover unpacked run folders from gate skips (14-01 Open Question 1 decision) compete directly with the database for the same free space.

The plan's literal recommendation is to add `/var/lib/postgresql` to `[batch] free_space_check_paths` with `min_free_bytes` at the floor. That path does not exist on the host here, and listing it would make the batch's pre-download and pre-unpack checks fail on a missing path (the loader checks existing directories, measured as given). The substance of the recommendation, a pre-unpack check that measures the database's filesystem so a re-unpack stops before it eats the database's headroom, is met by listing the state directory instead:

- `[batch] free_space_check_paths = ["/var/lib/vicmap-database"]`
- `[batch] min_free_bytes = 21474836480` (the decided floor)

Configuration only, no code change. These keys are set together or not at all (the loader refuses one without the other).

## Decided values

| Value | Decided |
|-------|---------|
| multiple | 29 |
| min_free_bytes | 21474836480 |
| paths | ["/var/lib/vicmap-database"] |
| audit_owner_rule | pass |

Notes on the table:

- `multiple` and `min_free_bytes` are what plan 14-07 uses for the module defaults (`databaseDisk.multiple` and `databaseDisk.minFreeBytes`). Both are by the plan's fixed rule from measured data.
- `paths` is the work server's host-configuration value, not the module default. The module default stays `["/var/lib/postgresql"]` for NixOS hosts with a local `services.postgresql` (14-07 truth). The literal rule output for the work server is also `["/var/lib/postgresql"]` but is unusable on this host, as explained under "Paths decision".
- `audit_owner_rule` is the A6 verdict.

Source: operator pastes for checkpoint Task 1 (layout, roles, owners) and checkpoint Task 2 (unpacked bytes, live bytes, WAL settings), received 2026-12-24.

## Plan 14-07 assumptions this invalidates

1. Default `multiple` and `minFreeBytes`: 14-07 says "6 and 21474836480 unless that record says otherwise". This record says otherwise for `multiple` (29). The 14-07 expected-JSON in the `toml-loaders` check, the rendered-default assertions and the `vicmap.toml` recommended-values comment block must use 29, and 14-07's own rule that `vicmap.toml` is updated "only if the Decided values differ from 6 and 21474836480" now fires. The `multiple` option's bound (1 to 100) still holds. VM fixtures that hard-code `multiple 6` for probes (the system-stats probe uses `multiple 6, min_free_bytes 1`) are probe inputs and need no change.
2. `services.postgresql` on the work server: 14-07 defaults `databaseDisk.mode` to `local` only when `services.postgresql.enable` is true and the host is loopback. On the work server `services.postgresql.enable` is false, so the default is `off`. The host configuration must set `databaseDisk.mode = "local"` explicitly with the paths above. 14-07 treats an explicit local mode without a local loopback `services.postgresql` as a warning, not an error, so this evaluates; the warning text applies and is expected here.
3. `postgresql.target` ordering and a `postgres` OS user (D-228/D-234): not present on the work server. The unit ordering on `postgresql.target` does not occur, and nothing on the host runs as `postgres`. The 14-05 provisioning unit (`provision.enable`) is not usable there, because it runs as `services.postgresql.superUser` over the local socket. Provisioning on this host is the remote `vicmap-provision-db` path against the container's superuser over the forwarded port.
4. system_stats: the extension is not available in the container image (0 rows in `pg_available_extensions`). `system_stats` mode cannot be used on the work server, and 14-07's assertion (f) and Task 3's live `system_stats` proof must stay a VM-only proof (with `provision.enable` and a VM PostgreSQL that has the extension). The work server's usable modes are `local` (same filesystem, as decided here) or `budget`.
5. The 14-07 VM tracer's `statvfs("/var/lib/postgresql")` proof remains valid for NixOS hosts with `services.postgresql`; it is not evidence about the work server's layout, which is the container case recorded above.
6. Versions: the research assumed PostgreSQL 18.6 on the work server; it is 17.5 (170005). The A1 ratios therefore compare like with like on major version, which makes the 4x gap on the same order more notable.
