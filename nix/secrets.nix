# CRED-01: the one secret map. Each entry names an environment variable the code
# reads today, the opnix credential ID that carries it into the unit (a secret
# name for opnix: it must match ^[a-z][a-zA-Z0-9]*$), and the default op://
# reference. Both the dev shell (flake.nix, `opnix env`) and the NixOS module
# (nix/module.nix) are built from this list, so the two cannot drift apart.
#
# Only names and op:// references live here, never a value. The order is the
# order the dev shell has always used.
[
  {
    env = "O365_AUTH_ID";
    credential = "vicmapDatabaseO365AuthId";
    reference = "op://nixos-services/vicmap_database_365_credentials/username";
  }
  {
    env = "O365_AUTH_SECRET";
    credential = "vicmapDatabaseO365AuthSecret";
    reference = "op://nixos-services/vicmap_database_365_credentials/password";
  }
  {
    env = "TENANT_ID";
    credential = "vicmapDatabaseTenantId";
    reference = "op://nixos-services/vicmap_database_365_credentials/tenant_id";
  }
  # D-58/T-03-03: the vicmap_loader role's PostgreSQL password. Only an op://
  # reference lives here; the value comes from 1Password through opnix exactly
  # as O365_AUTH_SECRET does above. Never read from vicmap.toml, never appears
  # in argv. Operator must create this item (03-01-PLAN.md user_setup) --
  # see 03-01-USER-SETUP.md.
  {
    env = "VICMAP_DB_PASSWORD";
    credential = "vicmapDatabaseDbPassword";
    reference = "op://nixos-services/vicmap_loader_credentials/password";
  }
  # D-74: the vicmap_reader role's own PostgreSQL password, sourced from
  # 1Password through opnix exactly as VICMAP_DB_PASSWORD above -- never
  # from vicmap.toml, never in argv. Operator must create this item
  # (04-02-PLAN.md user_setup) before the reader-login verification
  # (04-05) can run.
  {
    env = "VICMAP_READER_PASSWORD";
    credential = "vicmapDatabaseReaderPassword";
    reference = "op://nixos-services/vicmap_reader_credentials/password";
  }
]
