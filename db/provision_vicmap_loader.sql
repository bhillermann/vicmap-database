-- db/provision_vicmap_loader.sql
--
-- D-60 history: this file was first an operator-run, by-hand superuser script
-- and the pipeline itself never executes it. The vicmap_loader role it
-- creates is deliberately weaker than the hand that runs it, and
-- vicmap_acquire.staging.preflight_staging_privileges proves that weakness at
-- runtime rather than trusting this file to have been read.
--
-- D-264, D-265, D-268: it is now re-runnable and is run by vicmap-provision-db
-- (the packaged command), after db/bootstrap_vicmap_database.sql has created
-- the database. By hand:
--
--   export VICMAP_DB_PASSWORD=... VICMAP_READER_PASSWORD=...
--   psql -X -v ON_ERROR_STOP=1 --single-transaction -d <dbname> \
--        -f db/provision_vicmap_loader.sql
--
-- Every statement is idempotent. Passwords arrive only as psql variables
-- (\getenv from the two environment names above) and are interpolated only as
-- :'loader_pw' and :'reader_pw' at top level; no password is ever written in
-- this file, passed as a psql -v argument or logged by the server.

\set ON_ERROR_STOP on

-- Only a superuser may create roles and extensions, and only a superuser may
-- set the log settings below.
SELECT rolsuper AS is_superuser FROM pg_roles WHERE rolname = current_user \gset
\if :is_superuser
\else
DO $guard$
BEGIN
    RAISE EXCEPTION 'precondition failed: run this script as a superuser';
END
$guard$;
\endif

-- Research Pitfall 5: before any statement that carries a password, keep the
-- rest of this session out of the server log. Superuser-only settings.
SET log_statement = 'none';
SET log_min_duration_statement = -1;
SET log_min_error_statement = 'panic';

\getenv loader_pw VICMAP_DB_PASSWORD
\getenv reader_pw VICMAP_READER_PASSWORD

-- Everything from here to the first CREATE or ALTER is a guard: it fails
-- closed before anything has changed.
--
-- \getenv leaves an unset variable unset, so :{?var} is the existence test.
SELECT (:{?loader_pw} AND :{?reader_pw}) AS have_vars \gset
\if :have_vars
\else
DO $guard$
BEGIN
    RAISE EXCEPTION 'precondition failed: VICMAP_DB_PASSWORD and VICMAP_READER_PASSWORD must both be set';
END
$guard$;
\endif

-- Research Pitfall 4: an empty password would clear the role's password to
-- NULL with only a NOTICE.
SELECT (length(:'loader_pw') > 0 AND length(:'reader_pw') > 0) AS pw_ok \gset
\if :pw_ok
\else
DO $guard$
BEGIN
    RAISE EXCEPTION 'precondition failed: a password value is empty';
END
$guard$;
\endif

SELECT EXISTS (SELECT FROM pg_available_extensions WHERE name = 'postgis') AS has_postgis \gset
\if :has_postgis
\else
DO $guard$
BEGIN
    RAISE EXCEPTION 'precondition failed: the postgis extension is not installed on this server (NixOS: add it to services.postgresql.extensions)';
END
$guard$;
\endif

-- D-267: system_stats is opt-in (-v enable_system_stats=1, from
-- vicmap-provision-db --enable-system-stats).
\if :{?enable_system_stats}
\else
\set enable_system_stats 0
\endif
\if :enable_system_stats
SELECT EXISTS (SELECT FROM pg_available_extensions WHERE name = 'system_stats') AS has_system_stats \gset
\if :has_system_stats
\else
DO $guard$
BEGIN
    RAISE EXCEPTION 'precondition failed: the system_stats extension is not installed on this server (NixOS: add it to services.postgresql.extensions)';
END
$guard$;
\endif
\endif

-- D-266: drift fails closed. A role, schema or table that already exists with
-- more privilege than this file would ever give it is never silently
-- rewritten; the operator fixes it by hand. The blocks below use no psql
-- variable and look every object up in the catalog, so a fresh database
-- passes them.
--
-- The two roles: no privileged attribute, and LOGIN.
DO $guard$
DECLARE
    r record;
BEGIN
    FOR r IN
        SELECT rolname FROM pg_roles
        WHERE rolname IN ('vicmap_loader', 'vicmap_reader')
          AND (rolsuper OR rolcreatedb OR rolcreaterole OR rolreplication OR rolbypassrls)
    LOOP
        RAISE EXCEPTION 'drift: role % has an attribute it must not have (SUPERUSER, CREATEDB, CREATEROLE, REPLICATION or BYPASSRLS); fix it by hand', r.rolname;
    END LOOP;
    FOR r IN
        SELECT rolname FROM pg_roles
        WHERE rolname IN ('vicmap_loader', 'vicmap_reader') AND NOT rolcanlogin
    LOOP
        RAISE EXCEPTION 'drift: role % cannot log in; fix it by hand', r.rolname;
    END LOOP;
END
$guard$;

-- D-59: the loader owns both schemas it writes to.
DO $guard$
DECLARE
    r record;
BEGIN
    FOR r IN
        SELECT n.nspname FROM pg_namespace n
        WHERE n.nspname IN ('vicmap', 'vicmap_staging')
          AND pg_get_userbyid(n.nspowner) <> 'vicmap_loader'
    LOOP
        RAISE EXCEPTION 'drift: schema % is not owned by vicmap_loader; fix it by hand', r.nspname;
    END LOOP;
END
$guard$;

-- D-69/T-04-08: the audit schema belongs to a superuser that is neither
-- pipeline role. Judged by attributes, never by CURRENT_USER (research A6):
-- the unit runs as postgres, and an operator may later run as another
-- superuser.
DO $guard$
DECLARE
    r record;
BEGIN
    FOR r IN
        SELECT o.rolname FROM pg_namespace n
        JOIN pg_roles o ON o.oid = n.nspowner
        WHERE n.nspname = 'vicmap_audit'
          AND (o.rolname IN ('vicmap_loader', 'vicmap_reader') OR NOT o.rolsuper)
    LOOP
        RAISE EXCEPTION 'drift: schema vicmap_audit is owned by % but must belong to a superuser that is neither vicmap_loader nor vicmap_reader; fix it by hand', r.rolname;
    END LOOP;
END
$guard$;

-- D-72: the reader never creates anything.
DO $guard$
BEGIN
    IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'vicmap_reader') THEN
        IF EXISTS (SELECT FROM pg_namespace WHERE nspname = 'vicmap')
           AND has_schema_privilege('vicmap_reader', 'vicmap', 'CREATE') THEN
            RAISE EXCEPTION 'drift: vicmap_reader can create in schema vicmap; fix it by hand';
        END IF;
        IF has_database_privilege('vicmap_reader', current_database(), 'CREATE') THEN
            RAISE EXCEPTION 'drift: vicmap_reader can create in the database; fix it by hand';
        END IF;
    END IF;
END
$guard$;

-- D-59/DB-05: the loader never creates in public, and the audit tables stay
-- append-only for it (T-04-08).
DO $guard$
DECLARE
    r record;
BEGIN
    IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'vicmap_loader') THEN
        IF EXISTS (SELECT FROM pg_namespace WHERE nspname = 'public')
           AND has_schema_privilege('vicmap_loader', 'public', 'CREATE') THEN
            RAISE EXCEPTION 'drift: vicmap_loader can create in schema public; fix it by hand';
        END IF;
        FOR r IN
            SELECT c.oid, c.relname FROM pg_class c
            JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = 'vicmap_audit' AND c.relkind IN ('r', 'p')
        LOOP
            IF has_table_privilege('vicmap_loader', r.oid, 'UPDATE')
               OR has_table_privilege('vicmap_loader', r.oid, 'DELETE')
               OR has_table_privilege('vicmap_loader', r.oid, 'TRUNCATE') THEN
                RAISE EXCEPTION 'drift: vicmap_loader can change or remove rows of vicmap_audit.%; fix it by hand', r.relname;
            END IF;
        END LOOP;
    END IF;
END
$guard$;

-- D-267: without the opt-in, a loader already in monitor_system_stats is
-- drift. Switching a server away from system_stats mode needs a hand REVOKE.
\if :enable_system_stats
\else
DO $guard$
BEGIN
    IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'vicmap_loader')
       AND EXISTS (SELECT FROM pg_roles WHERE rolname = 'monitor_system_stats')
       AND pg_has_role('vicmap_loader', 'monitor_system_stats', 'MEMBER') THEN
        RAISE EXCEPTION 'drift: vicmap_loader is a member of monitor_system_stats but enable_system_stats is not set; revoke it by hand or pass --enable-system-stats';
    END IF;
END
$guard$;
\endif

-- D-265: an existing role gets only its password re-set. LOGIN and every other
-- attribute are checked, never rewritten (D-266). psql never interpolates a
-- variable inside a dollar-quoted body (research Pitfall 6), so the password
-- statements stay at top level behind \if.
SELECT EXISTS (SELECT FROM pg_roles WHERE rolname = 'vicmap_loader') AS loader_exists \gset
\if :loader_exists
ALTER ROLE vicmap_loader PASSWORD :'loader_pw';
\else
CREATE ROLE vicmap_loader LOGIN PASSWORD :'loader_pw';
\endif

CREATE EXTENSION IF NOT EXISTS postgis;

-- D-267: the opt-in. Only --enable-system-stats creates system_stats and
-- grants its monitor role to the loader; the grant follows the extension
-- because the extension creates monitor_system_stats (research Spike 4).
\if :enable_system_stats
CREATE EXTENSION IF NOT EXISTS system_stats;
GRANT monitor_system_stats TO vicmap_loader;
\endif

-- D-59: vicmap_loader owns both schemas it will ever write to. Ownership
-- (not a later grant statement) is what gives it USAGE/CREATE here -- there
-- is nothing further to grant on either of these two schemas.
CREATE SCHEMA IF NOT EXISTS vicmap_staging AUTHORIZATION vicmap_loader;
CREATE SCHEMA IF NOT EXISTS vicmap AUTHORIZATION vicmap_loader;

-- Deliberately no grant statement on schema public anywhere in this script
-- (D-59, DB-05): the loader must be unable to write there, and
-- vicmap_acquire.staging.preflight_staging_privileges proves that absence
-- at runtime with a real has_schema_privilege() check rather than trusting
-- this comment.
--
-- PostgreSQL 15 and later already revoke the ability to create objects in
-- schema public from the PUBLIC pseudo-role by default, so a fresh
-- PostgreSQL 15+ database needs nothing further here. On an older server,
-- the operator must remove that ability from the PUBLIC pseudo-role
-- explicitly -- this script deliberately issues no statement that would do
-- so, because altering an existing production database's global grants is
-- not something a provisioning script should do silently.

-- ---------------------------------------------------------------------
-- D-69/D-70: the publication gate's durable record lives in a dedicated
-- vicmap_audit schema, owned by the superuser running this script -- NOT
-- by vicmap_loader (research Open Question 2's tighter model). The loader
-- is granted only SELECT+INSERT on the one table inside it: append-only,
-- no CREATE/UPDATE/DELETE, so the gate record can never be silently
-- rewritten by the pipeline that reads and writes it (T-04-08).
--
-- CURRENT_USER at script-run time is the connecting superuser, so this
-- schema is owned by whichever superuser role runs this script.
CREATE SCHEMA IF NOT EXISTS vicmap_audit AUTHORIZATION CURRENT_USER;

-- D-69: per staging run, the run_ts + frozen manifest digest + per-layer
-- verdict plus the D-56 metrics (row count, SRID, geometry type, repaired
-- count) -- nothing about mailbox state, idempotency, or history (that is
-- OPS-01's full audit subsystem, explicitly deferred).
CREATE TABLE IF NOT EXISTS vicmap_audit.staging_validation (
    run_ts text NOT NULL,
    manifest_digest text NOT NULL,
    target_table text NOT NULL,
    staging_table text NOT NULL,
    verdict text NOT NULL,
    spatial boolean NOT NULL,
    row_count bigint NOT NULL,
    srid integer,
    geometry_type text,
    repaired_count bigint,
    recorded_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (run_ts, manifest_digest, target_table)
);

GRANT USAGE ON SCHEMA vicmap_audit TO vicmap_loader;
GRANT SELECT, INSERT ON vicmap_audit.staging_validation TO vicmap_loader;

-- D-78/D-79/D-80/D-81: the publication generation marker, one row per
-- (run_ts, manifest_digest, target_table), written only inside
-- promote_order's own transaction and read by every publish_order.py run to
-- classify resumability (D-86) instead of inferring it from staging-table
-- absence alone. vicmap_loader is granted SELECT, INSERT only -- no
-- UPDATE/DELETE -- so a written marker can never be silently rewritten by
-- the pipeline that reads and writes it (T-04-08/D-88's no-backfill rule).
CREATE TABLE IF NOT EXISTS vicmap_audit.publication (
    run_ts text NOT NULL,
    manifest_digest text NOT NULL,
    target_table text NOT NULL,
    table_oid oid NOT NULL,
    server_version text NOT NULL,
    published_at timestamptz NOT NULL,
    recorded_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (run_ts, manifest_digest, target_table)
);

GRANT SELECT, INSERT ON vicmap_audit.publication TO vicmap_loader;

-- ---------------------------------------------------------------------
-- D-72: the reader role is provisioned once by hand here -- never by the
-- pipeline. LOGIN + USAGE ON SCHEMA vicmap only: no CREATE, no table
-- privileges. Per-table SELECT is granted per-publish by vicmap_loader
-- (D-73, inside the publish transaction), never here (T-04-02).
--
-- The password comes from VICMAP_READER_PASSWORD (D-74, D-265), never from
-- this file. An existing role gets only its password re-set (D-266).
SELECT EXISTS (SELECT FROM pg_roles WHERE rolname = 'vicmap_reader') AS reader_exists \gset
\if :reader_exists
ALTER ROLE vicmap_reader PASSWORD :'reader_pw';
\else
CREATE ROLE vicmap_reader LOGIN PASSWORD :'reader_pw';
\endif
GRANT USAGE ON SCHEMA vicmap TO vicmap_reader;

-- ---------------------------------------------------------------------
-- Verification (paste into psql after running the statements above,
-- connected as any role against the same database -- these checks are
-- exactly what preflight_staging_privileges proves at runtime):
--
-- SELECT rolsuper FROM pg_roles WHERE rolname = 'vicmap_loader';
--   -- expect: false
-- SELECT has_schema_privilege('vicmap_loader', 'vicmap_staging', 'USAGE');
--   -- expect: true
-- SELECT has_schema_privilege('vicmap_loader', 'vicmap_staging', 'CREATE');
--   -- expect: true
-- SELECT has_schema_privilege('vicmap_loader', 'public', 'CREATE');
--   -- expect: false
-- SELECT 1 FROM spatial_ref_sys WHERE srid = 7899;
--   -- expect: one row
-- SELECT has_table_privilege('vicmap_loader', 'vicmap_audit.staging_validation', 'INSERT');
--   -- expect: true
-- SELECT has_table_privilege('vicmap_loader', 'vicmap_audit.staging_validation', 'UPDATE');
--   -- expect: false
-- SELECT has_table_privilege('vicmap_loader', 'vicmap_audit.publication', 'INSERT');
--   -- expect: true
-- SELECT has_table_privilege('vicmap_loader', 'vicmap_audit.publication', 'SELECT');
--   -- expect: true
-- SELECT has_table_privilege('vicmap_loader', 'vicmap_audit.publication', 'UPDATE');
--   -- expect: false
-- SELECT has_table_privilege('vicmap_loader', 'vicmap_audit.publication', 'DELETE');
--   -- expect: false
-- SELECT has_schema_privilege('vicmap_reader', 'vicmap', 'USAGE');
--   -- expect: true
-- SELECT has_schema_privilege('vicmap_reader', 'vicmap', 'CREATE');
--   -- expect: false
-- ---------------------------------------------------------------------
