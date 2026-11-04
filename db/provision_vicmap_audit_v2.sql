-- db/provision_vicmap_audit_v2.sql
--
-- D-114: run once, by hand, by a PostgreSQL superuser, against the database
-- named in vicmap.toml's [database] dbname. No pipeline or CLI code ever
-- executes this file. The vicmap_loader role is deliberately weaker than the
-- hand that runs it, and it never gets to create or alter anything here.
--
-- Usage:
--   psql -v ON_ERROR_STOP=1 --single-transaction -d <dbname> -f db/provision_vicmap_audit_v2.sql
--
-- Precondition: the database exists and db/provision_vicmap_loader.sql has
-- already run IN THIS DATABASE (backlog 999.2). The guard below aborts, naming
-- the connected database, before anything is created if it has not.
--
-- Every statement is idempotent (IF NOT EXISTS, or a repeatable GRANT), so the
-- script can be run again safely.
--
-- D-115: the loader is append-only. It may SELECT and INSERT on each table
-- below and nothing else; a status change is a new row, never an edit.
--
-- D-133: Phase 9 extends this schema only additively, by adding
-- ALTER TABLE ... ADD COLUMN IF NOT EXISTS statements to this same file and
-- running it once more by hand.

DO $guard$
BEGIN
    IF to_regclass('vicmap_audit.publication') IS NULL THEN
        RAISE EXCEPTION 'precondition failed: vicmap_audit.publication not found in database %; run db/provision_vicmap_loader.sql in this database first', current_database();
    END IF;
END
$guard$;

-- D-116: one row per order the pipeline has seen.
CREATE TABLE IF NOT EXISTS vicmap_audit.orders (
    order_id text PRIMARY KEY CHECK (order_id ~ '^[A-Za-z0-9]+$'),
    first_recorded_at timestamptz NOT NULL DEFAULT now()
);

-- D-116: one row per classified mailbox message, keyed by its fingerprint.
CREATE TABLE IF NOT EXISTS vicmap_audit.messages (
    message_fingerprint text PRIMARY KEY CHECK (message_fingerprint ~ '^[0-9a-f]{8,64}$'),
    order_id text CHECK (order_id IS NULL OR order_id ~ '^[A-Za-z0-9]+$'),
    classification text NOT NULL CHECK (classification ~ '^[a-z_]+$'),
    received_at timestamptz NOT NULL,
    recorded_at timestamptz NOT NULL DEFAULT now()
);

-- D-116: one row per delivery archive, keyed by its content hash. The origin
-- column keeps an email download distinct from an operator-supplied zip.
CREATE TABLE IF NOT EXISTS vicmap_audit.artifacts (
    artifact_sha256 text PRIMARY KEY CHECK (artifact_sha256 ~ '^[0-9a-f]{64}$'),
    order_id text NOT NULL CHECK (order_id ~ '^[A-Za-z0-9]+$'),
    byte_count bigint NOT NULL CHECK (byte_count >= 0),
    origin text NOT NULL CHECK (origin IN ('email_download', 'operator_zip')),
    message_fingerprint text CHECK (message_fingerprint IS NULL OR message_fingerprint ~ '^[0-9a-f]{8,64}$'),
    recorded_at timestamptz NOT NULL DEFAULT now()
);

-- D-116/D-131: table ownership. target_table is the primary key, so the
-- database itself decides which order owns a table. There is no foreign key to
-- orders (D-131): claiming a table must not force a bare orders row.
CREATE TABLE IF NOT EXISTS vicmap_audit.order_layers (
    target_table text PRIMARY KEY CHECK (target_table ~ '^[a-z][a-z0-9_]{0,62}$'),
    order_id text NOT NULL CHECK (order_id ~ '^[A-Za-z0-9]+$'),
    source text NOT NULL CHECK (source IN ('publish', 'adoption')),
    run_ts text,
    manifest_digest text CHECK (manifest_digest IS NULL OR manifest_digest ~ '^[0-9a-f]{64}$'),
    claimed_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT order_layers_target_order_key UNIQUE (target_table, order_id),
    CHECK (source <> 'publish' OR (run_ts IS NOT NULL AND manifest_digest IS NOT NULL))
);
CREATE INDEX IF NOT EXISTS order_layers_order_id_idx ON vicmap_audit.order_layers (order_id);

-- D-120/D-131: the adoption record of a legacy table. The composite foreign
-- key means an adoption row can never name a different order from the owner.
CREATE TABLE IF NOT EXISTS vicmap_audit.adoptions (
    target_table text PRIMARY KEY,
    order_id text NOT NULL CHECK (order_id ~ '^[A-Za-z0-9]+$'),
    table_oid oid NOT NULL,
    row_count bigint NOT NULL CHECK (row_count >= 0),
    schema_digest text NOT NULL CHECK (schema_digest ~ '^[0-9a-f]{64}$'),
    geometry_type text,
    srid integer,
    suggested_order_id text CHECK (suggested_order_id IS NULL OR suggested_order_id ~ '^[A-Za-z0-9]+$'),
    adopted_at timestamptz NOT NULL DEFAULT now(),
    FOREIGN KEY (target_table, order_id) REFERENCES vicmap_audit.order_layers (target_table, order_id)
);

-- D-116: one row per processing outcome of an order and archive. A later
-- outcome is a new row. The status vocabulary is closed by Phase 9, not here.
CREATE TABLE IF NOT EXISTS vicmap_audit.outcomes (
    outcome_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    order_id text NOT NULL CHECK (order_id ~ '^[A-Za-z0-9]+$'),
    artifact_sha256 text NOT NULL REFERENCES vicmap_audit.artifacts (artifact_sha256),
    run_ts text NOT NULL,
    status text NOT NULL CHECK (status ~ '^[a-z0-9_]+$'),
    reason text CHECK (reason IS NULL OR reason ~ '^[a-z0-9_]+$'),
    recorded_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS outcomes_completion_idx ON vicmap_audit.outcomes (order_id, artifact_sha256, status);

-- D-115: the loader reads and appends. One statement per table, nothing else,
-- and nothing at all for the reader role.
GRANT USAGE ON SCHEMA vicmap_audit TO vicmap_loader;
GRANT SELECT, INSERT ON vicmap_audit.orders TO vicmap_loader;
GRANT SELECT, INSERT ON vicmap_audit.messages TO vicmap_loader;
GRANT SELECT, INSERT ON vicmap_audit.artifacts TO vicmap_loader;
GRANT SELECT, INSERT ON vicmap_audit.order_layers TO vicmap_loader;
GRANT SELECT, INSERT ON vicmap_audit.adoptions TO vicmap_loader;
GRANT SELECT, INSERT ON vicmap_audit.outcomes TO vicmap_loader;

-- ---------------------------------------------------------------------
-- Verification (paste into psql after running the statements above,
-- connected as any role against the same database). Each query is
-- followed by the value it must print.
--
-- SELECT to_regclass('vicmap_audit.orders') IS NOT NULL AND to_regclass('vicmap_audit.messages') IS NOT NULL AND to_regclass('vicmap_audit.artifacts') IS NOT NULL AND to_regclass('vicmap_audit.order_layers') IS NOT NULL AND to_regclass('vicmap_audit.adoptions') IS NOT NULL AND to_regclass('vicmap_audit.outcomes') IS NOT NULL;
--   -- expect: true
-- SELECT t, has_table_privilege('vicmap_loader', 'vicmap_audit.' || t, 'INSERT') AS can_insert, has_table_privilege('vicmap_loader', 'vicmap_audit.' || t, 'SELECT') AS can_select FROM unnest(ARRAY['orders', 'messages', 'artifacts', 'order_layers', 'adoptions', 'outcomes']) AS t;
--   -- expect: six rows, can_insert true and can_select true on every row
-- SELECT t, has_table_privilege('vicmap_loader', 'vicmap_audit.' || t, 'UPDATE') AS can_update, has_table_privilege('vicmap_loader', 'vicmap_audit.' || t, 'DELETE') AS can_delete, has_table_privilege('vicmap_loader', 'vicmap_audit.' || t, 'TRUNCATE') AS can_truncate FROM unnest(ARRAY['orders', 'messages', 'artifacts', 'order_layers', 'adoptions', 'outcomes']) AS t;
--   -- expect: six rows, all three columns false on every row
-- SELECT count(*) FROM vicmap_audit.order_layers;
--   -- expect: 0
-- SELECT count(*) FROM vicmap_audit.adoptions;
--   -- expect: 0
-- SELECT has_schema_privilege('vicmap_reader', 'vicmap_audit', 'USAGE');
--   -- expect: false
-- ---------------------------------------------------------------------
