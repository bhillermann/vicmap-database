# CRED-01 / MOD-07: a VM-test stand-in for opnix's NixOS module.
#
# The real module needs the 1Password service-account token and the network, and
# its package is a Go build the VM test has no use for. This stub declares only
# the services.onepassword-secrets options that nix/module.nix and the checks
# read, and defines `opnix-secrets`, a oneshot that mimics what opnix does for
# vicmap-database: it writes one file per declared secret into outputDir.
#
# The VM test stages "retrieved" values under /run/opnix-stub/<name>; the unit
# copies those that exist to outputDir/<name> (root, 0600) and skips the rest. It
# always exits 0, as opnix does without a token (12-RESEARCH Pitfall 6), so a
# missing credential file is a state the vicmap-database unit must fail closed on.
{ config, lib, pkgs, ... }:

let
  cfg = config.services.onepassword-secrets;
in
{
  options.services.onepassword-secrets = {
    enable = lib.mkEnableOption "the opnix stub";

    outputDir = lib.mkOption {
      type = lib.types.str;
      default = "/var/lib/opnix/secrets";
      description = "Directory the stub writes credential files into.";
    };

    secrets = lib.mkOption {
      type = lib.types.attrsOf (lib.types.submodule {
        options = {
          reference = lib.mkOption {
            type = lib.types.str;
            description = "The op:// reference (ignored by the stub).";
          };
          services = lib.mkOption {
            type = lib.types.either
              (lib.types.listOf lib.types.str)
              (lib.types.attrsOf lib.types.raw);
            default = [ ];
            description = "Units opnix would restart on rotation.";
          };
          owner = lib.mkOption {
            type = lib.types.str;
            default = "root";
          };
          group = lib.mkOption {
            type = lib.types.str;
            default = "root";
          };
          mode = lib.mkOption {
            type = lib.types.str;
            default = "0600";
          };
        };
      });
      default = { };
      description = "The credentials to deliver, keyed by credential ID.";
    };

    systemdIntegration = {
      enable = lib.mkOption {
        type = lib.types.bool;
        default = false;
      };
      services = lib.mkOption {
        type = lib.types.listOf lib.types.str;
        default = [ ];
      };
    };

    secretPaths = lib.mkOption {
      type = lib.types.attrsOf lib.types.str;
      readOnly = true;
      default = lib.mapAttrs (name: _: "${cfg.outputDir}/${name}") cfg.secrets;
      description = "Where each credential file lives.";
    };
  };

  config = lib.mkIf cfg.enable {
    systemd.services.opnix-secrets = {
      description = "opnix stub: install staged credentials";
      wantedBy = [ "multi-user.target" ];
      serviceConfig = {
        Type = "oneshot";
        RemainAfterExit = true;
      };
      script = ''
        mkdir -p ${lib.escapeShellArg cfg.outputDir}
        ${lib.concatMapStringsSep "\n" (name: ''
          if [ -e /run/opnix-stub/${name} ]; then
            install -m 0600 -o root -g root /run/opnix-stub/${name} ${lib.escapeShellArg "${cfg.outputDir}/${name}"}
          fi
        '') (builtins.attrNames cfg.secrets)}
        # opnix exits 0 whatever it could or could not write.
        exit 0
      '';
    };
  };
}
