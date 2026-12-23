-- nix/provision-snapshot.sql
--
-- BOOT-02: the read-only catalog snapshot shared by the provision-sql sandbox
-- check and the VM tests. Run as a superuser against the target database:
--
--   psql -X -At -d <dbname> -f nix/provision-snapshot.sql
--
-- Two runs of vicmap-provision-db must print identical output. No password
-- column is ever read: only the password hashes differ between runs, and a
-- salted hash changes on every run.

SELECT 'role', rolname, rolsuper, rolinherit, rolcreaterole, rolcreatedb,
       rolcanlogin, rolreplication, rolbypassrls, rolconnlimit
FROM pg_roles
WHERE rolname IN ('vicmap_loader', 'vicmap_reader')
ORDER BY rolname;

SELECT 'member', granted.rolname, member.rolname, am.admin_option
FROM pg_auth_members am
JOIN pg_roles granted ON granted.oid = am.roleid
JOIN pg_roles member ON member.oid = am.member
WHERE granted.rolname IN ('vicmap_loader', 'vicmap_reader')
   OR member.rolname IN ('vicmap_loader', 'vicmap_reader')
ORDER BY granted.rolname, member.rolname;

SELECT 'database', datname, pg_get_userbyid(datdba), datacl::text
FROM pg_database
WHERE datname = current_database()
ORDER BY datname;

SELECT 'schema', nspname, pg_get_userbyid(nspowner), nspacl::text
FROM pg_namespace
WHERE nspname IN ('public', 'vicmap', 'vicmap_staging', 'vicmap_audit')
ORDER BY nspname;

SELECT 'extension', e.extname, e.extversion, n.nspname
FROM pg_extension e
JOIN pg_namespace n ON n.oid = e.extnamespace
ORDER BY e.extname;

SELECT 'audit', c.relname, c.relkind, pg_get_userbyid(c.relowner), c.relacl::text
FROM pg_class c
JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE n.nspname = 'vicmap_audit'
ORDER BY c.relname;
