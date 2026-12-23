-- db/bootstrap_vicmap_database.sql
--
-- D-264, BOOT-01: create the vicmap database if it is absent, or leave it
-- alone if it exists. Run by vicmap-provision-db (D-268) against the
-- `postgres` maintenance database, first of the provisioning steps. By hand:
--
--   psql -X -v ON_ERROR_STOP=1 -d postgres -f db/bootstrap_vicmap_database.sql
--
-- Optional: -v dbname=NAME (default vicmap; the name must match
-- ^[a-z_][a-z0-9_]{0,62}$) and -v enable_system_stats=1 (D-267, checks that
-- the server offers system_stats). Neither is a secret, so argv is fine.
--
-- NEVER run this file with --single-transaction: CREATE DATABASE cannot run
-- inside a transaction block (research Pitfall 7). It is atomic by itself, so
-- two concurrent runs leave exactly one database and the loser fails with
-- duplicate_database.
--
-- Preconditions raise from a DO block, never \quit with a status: psql's
-- \quit ignores a status argument and exits 0 (research Pitfall 3), while a
-- raised exception under ON_ERROR_STOP exits 3.

\set ON_ERROR_STOP on

\if :{?dbname}
\else
\set dbname vicmap
\endif

\if :{?enable_system_stats}
\else
\set enable_system_stats 0
\endif

-- Database-name equality is exact catalog equality: only a name this closed
-- shape is accepted, so the NOT EXISTS test on pg_database.datname below and
-- the %I-quoted CREATE DATABASE always name the same database. An empty name
-- is refused here too, before anything is created.
SELECT (:'dbname' ~ '^[a-z_][a-z0-9_]{0,62}$') AS dbname_ok \gset
\if :dbname_ok
\else
DO $guard$
BEGIN
    RAISE EXCEPTION 'precondition failed: the database name must match ^[a-z_][a-z0-9_]{0,62}$';
END
$guard$;
\endif

-- The connecting role must be able to create a database.
SELECT (rolsuper OR rolcreatedb) AS can_create FROM pg_roles WHERE rolname = current_user \gset
\if :can_create
\else
DO $guard$
BEGIN
    RAISE EXCEPTION 'precondition failed: role % needs SUPERUSER or CREATEDB to create the database', current_user;
END
$guard$;
\endif

-- The server must offer postgis, or the loader file fails after the
-- database already exists.
SELECT EXISTS (SELECT FROM pg_available_extensions WHERE name = 'postgis') AS has_postgis \gset
\if :has_postgis
\else
DO $guard$
BEGIN
    RAISE EXCEPTION 'precondition failed: the postgis extension is not installed on this server (NixOS: add it to services.postgresql.extensions)';
END
$guard$;
\endif

-- D-267: system_stats is opt-in; when asked for, the server must offer it.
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

-- format('%I') quotes the identifier; the NOT EXISTS test makes a second run
-- print nothing. \gexec output cannot carry psql variables, which is why the
-- name is spliced by format() inside the query, not afterwards.
SELECT format('CREATE DATABASE %I', :'dbname')
WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname = :'dbname') \gexec
