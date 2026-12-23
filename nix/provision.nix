# D-268, BOOT-01, BOOT-02: the packaged `vicmap-provision-db` command. A function
# of { pkgs, lib }; flake.nix exposes it as packages.provision-db.
#
# D-217 / research A9: this is a separate flake output and never a
# vicmap-database wrapper subcommand, so packages.default keeps its 13 CLIs and
# the FORBIDDEN_IN_WRAPPERS rule (no password name inside a packaged wrapper).
#
# It runs, in order, each with psql -X and ON_ERROR_STOP=1 (D-268):
#   1. db/bootstrap_vicmap_database.sql against postgres (never in a transaction)
#   2. db/provision_vicmap_loader.sql against the target, --single-transaction
#   3. db/provision_vicmap_audit_v2.sql (unchanged) against the target, --single-transaction
#   4. db/verify_vicmap_provisioning.sql, read-only, against the target
#
# The connection (PGHOST, PGPORT, PGUSER, a prompted password) comes from the
# caller's environment and is never stored. Passwords reach psql only through
# the environment (\getenv in the SQL): never a psql -v argument, never echoed.
{ pkgs, lib }:

let
  # The SQL holds names, never a secret, so the store copy is harmless.
  sqlDir = lib.fileset.toSource {
    root = ../db;
    fileset = lib.fileset.fileFilter (file: file.hasExt "sql") ../db;
  };
in
pkgs.writeShellApplication {
  name = "vicmap-provision-db";
  runtimeInputs = [ pkgs.postgresql pkgs.coreutils ];
  text = ''
    sql=${sqlDir}

    usage() {
      echo "usage: vicmap-provision-db [--dbname NAME] [--enable-system-stats]" >&2
      exit 2
    }

    dbname=vicmap
    flag=0
    while [ $# -gt 0 ]; do
      case "$1" in
        --dbname)
          [ $# -ge 2 ] || usage
          dbname=$2
          shift 2
          ;;
        --enable-system-stats)
          flag=1
          shift
          ;;
        *)
          usage
          ;;
      esac
    done

    # D-264: the name is validated here as well as in the SQL, before any psql,
    # so a malformed one never reaches a command line, a catalog lookup or
    # CREATE DATABASE. Empty and a leading dash fall outside the pattern.
    if ! [[ $dbname =~ ^[a-z_][a-z0-9_]{0,62}$ ]]; then
      echo 'vicmap-provision-db: precondition failed: the database name must match ^[a-z_][a-z0-9_]{0,62}$' >&2
      exit 2
    fi

    # Research A7: the Graph secrets never reach provisioning.
    unset O365_AUTH_ID O365_AUTH_SECRET TENANT_ID

    # The $CREDENTIALS_DIRECTORY idiom of withSecrets in nix/module.nix: an
    # unset or empty variable falls back to the credential file. Never printed.
    credentials=''${CREDENTIALS_DIRECTORY:-}
    if [ -z "''${VICMAP_DB_PASSWORD:-}" ] && [ -n "$credentials" ] && [ -s "$credentials/vicmapDatabaseDbPassword" ]; then
      VICMAP_DB_PASSWORD=$(< "$credentials/vicmapDatabaseDbPassword")
      export VICMAP_DB_PASSWORD
    fi
    if [ -z "''${VICMAP_READER_PASSWORD:-}" ] && [ -n "$credentials" ] && [ -s "$credentials/vicmapDatabaseReaderPassword" ]; then
      VICMAP_READER_PASSWORD=$(< "$credentials/vicmapDatabaseReaderPassword")
      export VICMAP_READER_PASSWORD
    fi
    if [ -z "''${VICMAP_DB_PASSWORD:-}" ] || [ -z "''${VICMAP_READER_PASSWORD:-}" ]; then
      echo "vicmap-provision-db: precondition failed: VICMAP_DB_PASSWORD and VICMAP_READER_PASSWORD must both be set and non-empty" >&2
      exit 2
    fi

    psql -X -v ON_ERROR_STOP=1 -v dbname="$dbname" -v enable_system_stats="$flag" -d postgres -f "$sql/bootstrap_vicmap_database.sql"
    psql -X -v ON_ERROR_STOP=1 --single-transaction -v enable_system_stats="$flag" -d "$dbname" -f "$sql/provision_vicmap_loader.sql"
    psql -X -v ON_ERROR_STOP=1 --single-transaction -d "$dbname" -f "$sql/provision_vicmap_audit_v2.sql"
    psql -X -v ON_ERROR_STOP=1 -v enable_system_stats="$flag" -d "$dbname" -f "$sql/verify_vicmap_provisioning.sql"

    echo "vicmap-provision-db: provisioned $dbname"
  '';
}
