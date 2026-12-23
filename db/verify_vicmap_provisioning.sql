-- db/verify_vicmap_provisioning.sql
--
-- Read-only post-check, run last by vicmap-provision-db (D-268). It asserts
-- the privileges that vicmap_acquire.staging.preflight_staging_privileges and
-- the verification comments in db/provision_vicmap_audit_v2.sql expect, and
-- raises a message starting 'verify failed:' on the first one that does not
-- hold. By hand:
--
--   psql -X -v ON_ERROR_STOP=1 -d <dbname> -f db/verify_vicmap_provisioning.sql
--
-- Optional: -v enable_system_stats=1 when the server was provisioned with the
-- opt-in (D-267). The file lives outside audit v2 because that file's text
-- test forbids the words a check needs. It changes nothing.

\set ON_ERROR_STOP on

\if :{?enable_system_stats}
\else
\set enable_system_stats 0
\endif

DO $verify$
DECLARE
    r record;
    has_srid boolean := false;
BEGIN
    IF NOT EXISTS (
        SELECT FROM pg_roles
        WHERE rolname = 'vicmap_loader' AND rolcanlogin AND NOT rolsuper
    ) THEN
        RAISE EXCEPTION 'verify failed: vicmap_loader must exist, be able to log in and not be a superuser';
    END IF;

    IF NOT (has_schema_privilege('vicmap_loader', 'vicmap_staging', 'USAGE')
            AND has_schema_privilege('vicmap_loader', 'vicmap_staging', 'CREATE')) THEN
        RAISE EXCEPTION 'verify failed: vicmap_loader needs USAGE and CREATE on schema vicmap_staging';
    END IF;

    IF NOT (has_schema_privilege('vicmap_loader', 'vicmap', 'USAGE')
            AND has_schema_privilege('vicmap_loader', 'vicmap', 'CREATE')) THEN
        RAISE EXCEPTION 'verify failed: vicmap_loader needs USAGE and CREATE on schema vicmap';
    END IF;

    IF has_schema_privilege('vicmap_loader', 'public', 'CREATE') THEN
        RAISE EXCEPTION 'verify failed: vicmap_loader must not have CREATE on schema public';
    END IF;

    IF to_regclass('spatial_ref_sys') IS NOT NULL THEN
        EXECUTE 'SELECT EXISTS (SELECT FROM spatial_ref_sys WHERE srid = 7899)' INTO has_srid;
    END IF;
    IF NOT has_srid THEN
        RAISE EXCEPTION 'verify failed: spatial_ref_sys holds no row for srid 7899';
    END IF;

    FOR r IN
        SELECT c.oid, c.relname FROM pg_class c
        JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = 'vicmap_audit' AND c.relkind IN ('r', 'p')
    LOOP
        IF NOT (has_table_privilege('vicmap_loader', r.oid, 'SELECT')
                AND has_table_privilege('vicmap_loader', r.oid, 'INSERT')) THEN
            RAISE EXCEPTION 'verify failed: vicmap_loader needs SELECT and INSERT on vicmap_audit.%', r.relname;
        END IF;
        IF has_table_privilege('vicmap_loader', r.oid, 'UPDATE')
           OR has_table_privilege('vicmap_loader', r.oid, 'DELETE')
           OR has_table_privilege('vicmap_loader', r.oid, 'TRUNCATE') THEN
            RAISE EXCEPTION 'verify failed: vicmap_loader must not change or remove rows of vicmap_audit.%', r.relname;
        END IF;
    END LOOP;

    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'vicmap_reader' AND rolcanlogin) THEN
        RAISE EXCEPTION 'verify failed: vicmap_reader must exist and be able to log in';
    END IF;
    IF NOT has_schema_privilege('vicmap_reader', 'vicmap', 'USAGE') THEN
        RAISE EXCEPTION 'verify failed: vicmap_reader needs USAGE on schema vicmap';
    END IF;
    IF has_schema_privilege('vicmap_reader', 'vicmap', 'CREATE') THEN
        RAISE EXCEPTION 'verify failed: vicmap_reader must not have CREATE on schema vicmap';
    END IF;
    IF has_schema_privilege('vicmap_reader', 'vicmap_audit', 'USAGE') THEN
        RAISE EXCEPTION 'verify failed: vicmap_reader must not have USAGE on schema vicmap_audit';
    END IF;
END
$verify$;

-- D-267: monitor_system_stats membership is required with the opt-in and
-- refused without it.
\if :enable_system_stats
DO $verify$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'monitor_system_stats')
       OR NOT pg_has_role('vicmap_loader', 'monitor_system_stats', 'MEMBER') THEN
        RAISE EXCEPTION 'verify failed: vicmap_loader must be a member of monitor_system_stats';
    END IF;
END
$verify$;
\else
DO $verify$
BEGIN
    IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'monitor_system_stats')
       AND pg_has_role('vicmap_loader', 'monitor_system_stats', 'MEMBER') THEN
        RAISE EXCEPTION 'verify failed: vicmap_loader must not be a member of monitor_system_stats without the opt-in';
    END IF;
END
$verify$;
\endif
