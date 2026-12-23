# MOD-01 / MOD-02 / MOD-03: the vicmap-database NixOS module.
#
# One module renders `settings` into an immutable store TOML, links it into the
# state directory, creates the static service user and state layout, arms a
# timer and defines the oneshot unit that runs `vicmap-run-scheduled`.
#
# A function of { self } so the `package` default can name this flake's own
# packages.default; flake.nix wraps it under a fixed key.
{ self }:
{ config, lib, pkgs, options, ... }:

let
  cfg = config.services.vicmap-database;

  # One place for the state layout: tmpfiles, the unit and the loaders all
  # agree on it (D-213: the config root is this directory, via the symlink).
  stateDir = "/var/lib/vicmap-database";
  configPath = "${stateDir}/vicmap.toml";

  tomlFormat = pkgs.formats.toml { };

  # Claude's discretion (12-CONTEXT): the module reads the repository's own
  # vicmap.toml, so the module defaults and the dev config cannot drift apart.
  repositoryDefaults = builtins.fromTOML (builtins.readFile ../vicmap.toml);

  # MOD-04: the key-name denylist. 12-RESEARCH measured 0 hits on all 54 real
  # keys of vicmap.toml and hits on the planted ones. builtins.match is anchored
  # POSIX ERE with no (?i): lowercase the name and wrap the pattern in .*( ).*.
  # Short or generic words (pw, sas, cert, key) only count as a whole
  # underscore/hyphen-separated segment, and a bare `key` only counts as the
  # whole name or after a credential-ish prefix, so primary_key, sslrootcert and
  # the like are not refused (WR-01). Connection strings (dsn, conninfo) are
  # refused by name; a URL with embedded credentials is refused by value below.
  secretKeyPattern =
    ".*(pass(word|wd)?|pwd|(^|[_-])pw($|[_-])|secret|token|credential|api[_-]?key|private[_-]?key"
    + "|^key$|(access|signing|encryption|auth|license|shared|ssh|master|app|account|storage)[_-]?key"
    + "|auth[_-]?id|client[_-]?id|tenant|dsn|conninfo|connection[_-]?string|bearer"
    + "|(^|[_-])cert($|[_-])|(^|[_-])sas($|[_-])).*";
  isSecretKey = name: builtins.match secretKeyPattern (lib.toLower name) != null;

  # Dotted paths of every secret-looking attribute name at any depth, walking
  # through attrsets and lists. Names only, never a value.
  secretKeyPaths = path: value:
    if builtins.isAttrs value then
      lib.concatLists (lib.mapAttrsToList
        (name: inner:
          let here = path ++ [ name ]; in
          lib.optional (isSecretKey name) (lib.concatStringsSep "." here)
          ++ secretKeyPaths here inner)
        value)
    else if builtins.isList value then
      lib.concatMap (secretKeyPaths path) value
    else
      [ ];
  secretPaths = secretKeyPaths [ ] cfg.settings;

  # WR-01: a credential can also hide in a value, as userinfo in a URL such as
  # postgres://user:pw@host/db. Dotted paths of every string leaf that looks like
  # that; the path only, never the value.
  # WR-05: the user part may be empty (redis://:pw@host), and the userinfo
  # stops at ? and # so a query or fragment holding an @ is not read as one.
  urlCredentialPattern = "[a-zA-Z][a-zA-Z0-9+.-]*://[^/@?#[:space:]]*:[^/@?#[:space:]]+@.*";
  urlCredentialPaths = path: value:
    if builtins.isAttrs value then
      lib.concatLists (lib.mapAttrsToList
        (name: inner: urlCredentialPaths (path ++ [ name ]) inner)
        value)
    else if builtins.isList value then
      lib.concatMap (urlCredentialPaths path) value
    else if builtins.isString value && builtins.match urlCredentialPattern value != null then
      [ (lib.concatStringsSep "." path) ]
    else
      [ ];
  urlCredentialSettingPaths = urlCredentialPaths [ ] cfg.settings;

  # D-221 within D-135/D-152: path algebra on strings, mirroring the runtime
  # validator in vicmap_acquire/config.py.
  within = outer: inner: inner == outer || lib.hasPrefix "${outer}/" inner;
  dropParts = lib.splitString "/" cfg.dropDir;
  dropIsAbsolute = lib.hasPrefix "/" cfg.dropDir;
  # WR-04: the path is rendered unquoted into ReadWritePaths, where systemd
  # splits on whitespace and reads % as a specifier, so only characters that
  # systemd never reinterprets in a path are accepted.
  dropIsClean =
    dropIsAbsolute
    && builtins.match "[A-Za-z0-9._/+@=,-]+" cfg.dropDir != null
    && builtins.all (part: part != "" && part != "." && part != "..") (builtins.tail dropParts);
  pipelineDirs = map (name: "${stateDir}/${name}") [ "artifacts" "runs" "reports" ];
  # Paths the unit's sandbox hides or makes unusable: ProtectHome hides the
  # first three, PrivateTmp gives the unit its own empty /tmp and /var/tmp, and
  # /proc, /sys, /dev and /nix are read-only or private to the unit (WR-03).
  hiddenFromService = [ "/home" "/root" "/run/user" "/tmp" "/var/tmp" "/proc" "/sys" "/dev" "/nix" ];
  # The files the scheduled run and tmpfiles own directly under the state
  # directory (the config root). A dropDir equal to or inside one of them would
  # collide with its tmpfiles rule or its writer (WR-03). The names are
  # scheduled_state.py's LAST_RUN_FILE_NAME and STANDING_FILE_NAME and
  # scheduled.py's SCHEDULED_LOCK_FILE_NAME, plus the config symlink and the
  # failure notifier's de-dup state (notify_failure.py's NOTIFY_STATE_FILE_NAME).
  stateFiles = map (name: "${stateDir}/${name}") [ "vicmap.toml" "last-run.json" "standing.json" ".scheduled.lock" "notify-state.json" ];
  envFile = cfg.environmentFile;

  # NOTIF-02 / D-236: the loader's recipient rule (vicmap_acquire/config.py
  # _NOTIFY_RECIPIENT_PATTERN) as an anchored POSIX ERE for builtins.match. Plain
  # addresses only: no display name, no space, no CR or LF, one @, a dotted
  # domain, and the shape Graph's sendMail accepts (WR-04): no leading, trailing
  # or doubled dot in the local part, domain labels that start and end with a
  # letter or digit, a final label that starts with a letter. The local-part
  # length (at most 64) is checked separately below because an ERE cannot bound
  # it across the dots. tests/test_notify_recipient_pattern.py compares this text
  # with the loader's and asks Nix itself whether the two accept the same strings.
  # The messages below name indices, never an address.
  notifyRecipientPattern =
    "[A-Za-z0-9_%+-]+(\\.[A-Za-z0-9_%+-]+)*"
    + "@([A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?\\.)+"
    + "[A-Za-z][A-Za-z0-9-]{0,61}[A-Za-z0-9]";
  notifyLabelPattern = "[a-z0-9-]{1,32}";
  recipients = cfg.notify.recipients;
  lowerRecipients = map lib.toLower recipients;
  # The mailbox the notifier sends as: a failure email to it could loop.
  sendingMailbox = lib.toLower (cfg.settings.mailbox.address or "");
  # The length test comes first so the regex never runs on a very long string.
  badRecipientIndices = builtins.filter
    (index:
      let recipient = builtins.elemAt recipients index; in
      builtins.stringLength recipient > 254
      || builtins.match notifyRecipientPattern recipient == null
      || builtins.stringLength (builtins.head (lib.splitString "@" recipient)) > 64)
    (lib.range 0 (builtins.length recipients - 1));
  # What the module renders into settings.notify; the assertion below refuses any
  # other value, so a hand-set table cannot drift from the notify options.
  derivedNotify = {
    inherit recipients;
    label = cfg.notify.label;
    renotify_days = cfg.notify.renotifyDays;
  };

  # D-217: render the shared sandbox attrset into systemd-run arguments with
  # the value rules NixOS uses for unit files (nixos/lib/systemd-lib.nix
  # toOption): true/false for booleans, toString otherwise, one KEY=element per
  # list element, null skipped. So each -p value is the text of its unit line.
  toRunArgs = attrs:
    lib.concatLists (lib.mapAttrsToList
      (key: value:
        let
          render = x:
            if x == true then "true"
            else if x == false then "false"
            else toString x;
        in
        if value == null then [ ]
        else lib.concatMap (x: [ "-p" "${key}=${render x}" ]) (if builtins.isList value then value else [ value ]))
      attrs);

  # CRED-01: the one secret map (env name, opnix credential ID, op:// reference),
  # shared with the dev shell in flake.nix.
  secretMap = import ./secrets.nix;

  # The module never imports opnix's NixOS module (D-226); it only reacts to the
  # option surface when the host has imported it. Every reference to
  # services.onepassword-secrets below is guarded by this.
  hasOpnix = options.services ? "onepassword-secrets";
  opnixConfig = config.services.onepassword-secrets;

  # Where opnix writes a credential. The fallback is only reachable when an
  # assertion has already failed (no opnix module, or opnix disabled).
  credentialPath = credential:
    if hasOpnix
    then opnixConfig.secretPaths.${credential} or "${opnixConfig.outputDir}/${credential}"
    else "/var/lib/opnix/secrets/${credential}";

  # D-226: PID 1 reads each opnix file into $CREDENTIALS_DIRECTORY (LoadCredential=)
  # and this script exports the same five env names the code reads today. A
  # missing or empty credential leaves its name unset, so run_scheduled's
  # preflight fails closed with secrets_missing and still writes last-run.json
  # (D-202). It never prints a value, and it is not part of packages.default.
  withSecrets = pkgs.writeShellApplication {
    name = "vicmap-with-secrets";
    text = ''
      credentials=''${CREDENTIALS_DIRECTORY:-}
      ${lib.concatMapStringsSep "\n" (secret: ''
        if [ -n "$credentials" ] && [ -s "$credentials/${secret.credential}" ]; then
          ${secret.env}=$(< "$credentials/${secret.credential}")
          export ${secret.env}
        fi
      '') secretMap}
      exec "$@"
    '';
  };
  withSecretsBin = "${withSecrets}/bin/vicmap-with-secrets";
  launcher = lib.optional cfg.opnix.enable withSecretsBin;

  # CRED-01 concurrency: opnix restarts or reorders units named in its lists, and
  # a restart would kill a running cycle. The unit must be in none of them.
  isOurUnit = name: name == "vicmap-database" || name == "vicmap-database.service";
  opnixServiceNames = services:
    if builtins.isList services then services else builtins.attrNames services;
  inOpnixIntegration =
    hasOpnix && builtins.any isOurUnit opnixConfig.systemdIntegration.services;
  inOpnixSecrets =
    hasOpnix
    && builtins.any (secret: builtins.any isOurUnit (opnixServiceNames secret.services))
      (builtins.attrValues opnixConfig.secrets);
  unknownReferences =
    lib.subtractLists (map (secret: secret.credential) secretMap)
      (builtins.attrNames cfg.opnix.references);

  ordering =
    [ "network-online.target" ]
    ++ lib.optional cfg.opnix.enable "opnix-secrets.service"
    ++ lib.optional config.services.postgresql.enable "postgresql.target"
    ++ lib.optional cfg.tailscale.enable "tailscaled.service";

  # D-269: the unit the main service requires and orders after when local
  # provisioning is enabled; empty otherwise, so the default render is unchanged.
  provisionUnits = lib.optional cfg.provision.enable "vicmap-database-provision.service";

  # Research A7: the provisioning unit takes only the two database passwords, so
  # a Graph secret never reaches a process that runs as the PostgreSQL superuser.
  provisionSecretNames = [ "VICMAP_DB_PASSWORD" "VICMAP_READER_PASSWORD" ];
  graphSecretNames = [ "O365_AUTH_ID" "O365_AUTH_SECRET" "TENANT_ID" ];
in
{
  options.services.vicmap-database = {
    enable = lib.mkEnableOption "the scheduled Vicmap-to-PostGIS refresh (vicmap-database)";

    package = lib.mkOption {
      type = lib.types.package;
      default = self.packages.${pkgs.stdenv.hostPlatform.system}.default;
      defaultText = lib.literalExpression "self.packages.\${pkgs.stdenv.hostPlatform.system}.default";
      description = "The packaged vicmap-* commands (PKG-01) the unit runs.";
    };

    settings = lib.mkOption {
      type = tomlFormat.type;
      default = { };
      example = lib.literalExpression ''{ scheduled.keep_superseded = 5; }'';
      description = ''
        Rendered to the [section] keys of vicmap.toml (D-211: the [scheduled]
        keys are the option names). Every key of the repository's vicmap.toml is
        a default, so overriding one key keeps all the others; a list you set
        replaces that list whole. Never put a secret here (MOD-04): secrets
        come from environmentFile at runtime.
      '';
    };

    dropDir = lib.mkOption {
      type = lib.types.str;
      default = "${stateDir}/drop";
      description = ''
        The operator zip drop folder (D-221). Created by tmpfiles and rendered
        into [operator_zips] drop_dir, so the scheduled batch ingests it with no
        extra setting.
      '';
    };

    scheduler = {
      onCalendar = lib.mkOption {
        type = lib.types.nonEmptyStr;
        default = "*-*-* 02:00:00";
        description = "systemd OnCalendar expression, in the server's local time (D-223).";
      };

      persistent = lib.mkOption {
        type = lib.types.bool;
        default = true;
        description = "Run a missed elapse after downtime (D-225).";
      };

      timeout = lib.mkOption {
        type = lib.types.nonEmptyStr;
        default = "4h";
        description = ''
          TimeoutStartSec of the unit (D-224): about 4 times the measured
          55m41s first packaged cycle. It bounds the whole cycle (D-203).
        '';
      };

      randomizedDelaySec = lib.mkOption {
        type = lib.types.str;
        default = "0";
        description = "RandomizedDelaySec of the timer; 0 keeps the run time exact.";
      };

      # D-244: bounded retries on the scheduled unit.
      retries = lib.mkOption {
        type = lib.types.ints.between 0 5;
        default = 2;
        description = ''
          A failed run is retried this many times (Restart=on-failure with
          RestartMode=direct), so the failure email fires once, after the last
          attempt (D-244). A run that hit TimeoutStartSec is never retried
          (D-245). 0 turns retries off and renders no Restart or start-limit
          setting, so a hand start behaves as before. A hand-started
          systemctl start waits for the whole chain.
        '';
      };

      retryDelay = lib.mkOption {
        type = lib.types.nonEmptyStr;
        default = "30min";
        description = ''
          RestartSec between attempts (D-244). The failure email arrives about
          this long after the last attempt fails, because the start limit only
          refuses the next start when it fires.
        '';
      };

      retryWindow = lib.mkOption {
        type = lib.types.nonEmptyStr;
        default = "16h";
        description = ''
          StartLimitIntervalSec. It must exceed (retries + 1) x (timeout +
          retryDelay), 13.5 h for the defaults, or retries never exhaust and no
          email is sent. It must also stay below the timer's shortest gap
          between elapses, less randomizedDelaySec, or a following night's start
          can be refused with start-limit-hit; the build refuses a window that
          does not (the gap is read from onCalendar in UTC, so leave an hour of
          room if the host runs the timer in a local time with daylight saving).
          With retries above 0, scheduler.timeout must be finite and non-zero.
        '';
      };

      user = lib.mkOption {
        type = lib.types.str;
        default = "vicmap-database";
        description = ''
          The static service user. Never DynamicUser: the state directory
          persists. Setting it means you declare that user yourself; the module
          then declares no vicmap-database user.
        '';
      };

      group = lib.mkOption {
        type = lib.types.str;
        default =
          if cfg.scheduler.user == "vicmap-database"
          then "vicmap-database"
          else config.users.users.${cfg.scheduler.user}.group;
        defaultText = lib.literalExpression ''
          "vicmap-database" for the default user, otherwise the group of scheduler.user
        '';
        description = "The service group (D-222: the group of scheduler.user by default).";
      };
    };

    notify = {
      enable = lib.mkOption {
        type = lib.types.bool;
        default = false;
        description = ''
          Run vicmap-database-notify.service when the scheduled run fails after
          its retries (OnFailure=), emailing the recipients through the scoped
          Graph credential. Off by default: no recipient has a sensible default.
        '';
      };

      recipients = lib.mkOption {
        type = lib.types.listOf lib.types.str;
        default = [ ];
        example = [ "operator@example.com" ];
        description = ''
          Plain addresses to email on failure. Never the [mailbox] sending
          address (validated at evaluation and again by the loader).
        '';
      };

      label = lib.mkOption {
        type = lib.types.str;
        default = "vicmap-database";
        description = "Short name for this host in the email subject (D-236).";
      };

      renotifyDays = lib.mkOption {
        type = lib.types.ints.between 1 365;
        default = 3;
        description = "Days before an identical failure is emailed again (D-247).";
      };
    };

    provision = {
      # D-269: optional and default-off. It runs the repository SQL as the
      # PostgreSQL superuser over the local socket before every start of
      # vicmap-database.service and never from the timer.
      enable = lib.mkOption {
        type = lib.types.bool;
        default = false;
        description = ''
          Run vicmap-database-provision.service (vicmap-provision-db as the
          PostgreSQL superuser, over the local socket) before every start of
          vicmap-database.service, so the database, PostGIS, the roles and the
          audit tables exist and new audit tables and password rotations land
          without a hand step. Needs services.postgresql on this host with
          PostGIS; a remote database is provisioned by hand with
          vicmap-provision-db. It is never started by the timer or at boot, and
          never receives the Graph secrets.
        '';
      };

      # D-268: one code path with the hand path.
      package = lib.mkOption {
        type = lib.types.package;
        default = self.packages.${pkgs.stdenv.hostPlatform.system}.provision-db;
        defaultText = lib.literalExpression "self.packages.\${pkgs.stdenv.hostPlatform.system}.provision-db";
        description = "The packaged vicmap-provision-db command the provisioning unit runs (D-268).";
      };
    };

    operators = lib.mkOption {
      type = lib.types.listOf lib.types.str;
      default = [ ];
      example = [ "alice" ];
      description = ''
        Users made members of the service group (D-222), so they can read the
        state directory and write the drop folder. A deliberate privilege
        boundary: list only people trusted with the database.
      '';
    };

    tailscale.enable = lib.mkOption {
      type = lib.types.bool;
      default = false;
      description = "Order the unit after and want tailscaled.service (D-228); off by default.";
    };

    environmentFile = lib.mkOption {
      type = lib.types.nullOr lib.types.str;
      default = null;
      example = "/run/keys/vicmap-database.env";
      description = ''
        An absolute runtime path of NAME=value lines for the five secret names,
        read by systemd (PID 1) at start. It is never a store path and never
        read at evaluation time, so no secret reaches the store (CRED-01).
      '';
    };

    opnix = {
      enable = lib.mkOption {
        type = lib.types.bool;
        default = false;
        description = ''
          Take the five secrets from opnix files through LoadCredential= instead
          of environmentFile (D-226). Set exactly one of the two. The host must
          import opnix's NixOS module and enable services.onepassword-secrets;
          this module never imports it.
        '';
      };

      references = lib.mkOption {
        type = lib.types.attrsOf lib.types.str;
        description = ''
          The op:// reference of each credential, keyed by credential ID. Every
          default comes from nix/secrets.nix and overriding one keeps the rest
          (the scoped app registration may live in another 1Password item, D-227).
        '';
      };
    };

    scheduleCheck = lib.mkOption {
      type = lib.types.package;
      internal = true;
      readOnly = true;
      description = ''
        A derivation that runs systemd-analyze calendar and timespan on the
        schedule options. It is part of system.checks, so a bad value fails the
        operator's own nixos-rebuild build (D-223).
      '';
    };

    retryWindowCheck = lib.mkOption {
      type = lib.types.package;
      internal = true;
      readOnly = true;
      description = ''
        A script taking retries, timeout, retryDelay and retryWindow (and
        optionally onCalendar and randomizedDelaySec) that exits 1 unless the
        window exceeds (retries + 1) x (timeout + retryDelay) and, when the
        calendar is given, window + randomizedDelaySec stays below the shortest
        gap between elapses; it also refuses a timeout of 0 or infinity. It
        compares integer microseconds from systemd-analyze timespan, so the
        parser is systemd's own and nothing is converted through a float (MOD-06,
        13-RESEARCH Pitfall 2). scheduleCheck runs it.
      '';
    };

    configFile = lib.mkOption {
      type = lib.types.package;
      internal = true;
      readOnly = true;
      description = "The rendered vicmap.toml in the store (MOD-03).";
    };

    wrapperArgs = lib.mkOption {
      type = lib.types.raw;
      internal = true;
      readOnly = true;
      description = ''
        The argument set of nix/operator-wrapper.nix (RUN-05). Exposed so the
        checks can rebuild the wrapper around a recording systemd-run.
      '';
    };

    sandbox = lib.mkOption {
      type = lib.types.attrs;
      internal = true;
      readOnly = true;
      description = ''
        The systemd properties a hand run must share with the unit (D-217): one
        definition, so the unit and the operator wrapper cannot drift apart.
        Excludes Type, ExecStart and TimeoutStartSec: a hand run is not capped.
      '';
    };
  };

  config = lib.mkMerge [
    (lib.mkIf cfg.enable {
    # D-211 / D-221: repository defaults as leaf-level mkDefault, so one
    # overridden key keeps every other; drop_dir follows dropDir.
    services.vicmap-database.settings = lib.mkMerge [
      (lib.mapAttrsRecursive (_: lib.mkDefault) repositoryDefaults)
      { operator_zips.drop_dir = lib.mkDefault cfg.dropDir; }
      # Normal priority (13-RESEARCH Pitfall 7): the repository vicmap.toml keeps
      # the [notify] table commented out.
      (lib.mkIf cfg.notify.enable { notify = derivedNotify; })
    ];

    # MOD-04 / D-221: evaluation refuses secret-bearing configuration. Messages
    # name keys, never values.
    assertions = [
      {
        assertion = secretPaths == [ ];
        message =
          "services.vicmap-database: settings has secret-looking keys: "
          + lib.concatStringsSep ", " secretPaths
          + ". Secrets never go in settings (the store is world-readable); "
          + "supply them through environmentFile or opnix.";
      }
      {
        assertion = urlCredentialSettingPaths == [ ];
        message =
          "services.vicmap-database: settings has URL values with embedded "
          + "credentials (scheme://user:password@host) at: "
          + lib.concatStringsSep ", " urlCredentialSettingPaths
          + ". Secrets never go in settings (the store is world-readable); "
          + "supply them through environmentFile or opnix.";
      }
      {
        assertion =
          envFile == null
          || (lib.hasPrefix "/" envFile
            && !(builtins.hasContext envFile)
            && !(lib.hasPrefix "${builtins.storeDir}/" envFile));
        message =
          "services.vicmap-database: environmentFile must be an absolute runtime "
          + "path that is not in the Nix store (a leading dash or a relative path "
          + "is refused too), so no credential reaches the store or argv.";
      }
      {
        assertion = dropIsClean;
        message =
          "services.vicmap-database: dropDir must be an absolute path with no "
          + "empty, . or .. component (a trailing slash is refused too), made "
          + "only of the characters A-Z a-z 0-9 . _ / + @ = , - (a space or % "
          + "would be reinterpreted by systemd).";
      }
      {
        assertion = !(dropIsClean && (cfg.dropDir == stateDir || within cfg.dropDir stateDir));
        message =
          "services.vicmap-database: dropDir must not be, or contain, the state "
          + "directory ${stateDir}.";
      }
      {
        assertion =
          !(dropIsClean
            && builtins.any (dir: within dir cfg.dropDir || within cfg.dropDir dir) pipelineDirs);
        message =
          "services.vicmap-database: dropDir must not equal, sit inside or contain "
          + "artifacts/, runs/ or reports/ under ${stateDir}: files are deleted "
          + "from it after ingest (D-135/D-152).";
      }
      {
        assertion =
          !(dropIsClean
            && builtins.any (dir: within dir cfg.dropDir) hiddenFromService);
        message =
          "services.vicmap-database: dropDir must not be under /home, /root, "
          + "/run/user, /tmp, /var/tmp, /proc, /sys, /dev or /nix: the unit's "
          + "sandbox hides them (ProtectHome=true, PrivateTmp=true) or makes "
          + "them read-only or private.";
      }
      {
        assertion =
          !(dropIsClean
            && builtins.any (file: within file cfg.dropDir) stateFiles);
        message =
          "services.vicmap-database: dropDir must not be vicmap.toml, last-run.json, "
          + "standing.json, .scheduled.lock or notify-state.json under ${stateDir}: "
          + "the service and the failure notifier own those files.";
      }
      {
        assertion = (envFile != null) != cfg.opnix.enable;
        message =
          "services.vicmap-database: set exactly one secret source, either "
          + "environmentFile or opnix.enable (both or neither were set).";
      }
      {
        assertion = !cfg.opnix.enable || hasOpnix;
        message =
          "services.vicmap-database: opnix.enable needs opnix's NixOS module: "
          + "import it in the host (this module never imports it).";
      }
      {
        assertion = !cfg.opnix.enable || !hasOpnix || opnixConfig.enable;
        message =
          "services.vicmap-database: opnix.enable needs "
          + "services.onepassword-secrets.enable = true, or no credential file exists.";
      }
      {
        assertion = !inOpnixIntegration;
        message =
          "services.vicmap-database: vicmap-database must not be in "
          + "services.onepassword-secrets.systemdIntegration.services: a secret "
          + "rotation would restart or stop a running cycle.";
      }
      {
        assertion = !inOpnixSecrets;
        message =
          "services.vicmap-database: vicmap-database must not be in any "
          + "services.onepassword-secrets.secrets.<name>.services: a secret "
          + "rotation would restart or stop a running cycle.";
      }
      {
        assertion = unknownReferences == [ ];
        message =
          "services.vicmap-database: opnix.references has unknown credential IDs: "
          + lib.concatStringsSep ", " unknownReferences
          + ". The credentials are "
          + lib.concatStringsSep ", " (map (secret: secret.credential) secretMap) + ".";
      }
      {
        assertion = cfg.package ? passthru.clis;
        message =
          "services.vicmap-database: package must provide passthru.clis (the list "
          + "of CLI names the vicmap-database wrapper dispatches, D-220).";
      }
      {
        assertion = !cfg.notify.enable || (1 <= builtins.length recipients && builtins.length recipients <= 10);
        message =
          "services.vicmap-database: notify.recipients must list 1 to 10 addresses "
          + "when notify.enable is set.";
      }
      {
        assertion = badRecipientIndices == [ ];
        message =
          "services.vicmap-database: "
          + lib.concatMapStringsSep ", " (index: "notify.recipients[${toString index}]") badRecipientIndices
          + " is not a plain address: only user@domain.tld is accepted (no display "
          + "name, spaces or line breaks, at most 254 characters).";
      }
      {
        assertion = lib.unique lowerRecipients == lowerRecipients;
        message =
          "services.vicmap-database: notify.recipients lists the same address twice "
          + "(addresses are compared without regard to letter case).";
      }
      {
        assertion = !(builtins.elem sendingMailbox lowerRecipients);
        message =
          "services.vicmap-database: notify.recipients must not include the "
          + "settings.mailbox.address mailbox (in any letter case): the failure "
          + "email is sent from it, so mailing it could loop (NOTIF-02).";
      }
      {
        assertion = builtins.match notifyLabelPattern cfg.notify.label != null;
        message =
          "services.vicmap-database: notify.label must be 1 to 32 characters of "
          + "a-z, 0-9 and - (D-236).";
      }
      {
        assertion = (cfg.settings.notify or null) == (if cfg.notify.enable then derivedNotify else null);
        message =
          "services.vicmap-database: settings.notify is rendered from the notify.* "
          + "options; set notify.enable, notify.recipients, notify.label and "
          + "notify.renotifyDays, not settings.notify.";
      }
      # D-269 / D-270 / research A5 (14-05): provisioning is local-socket only and
      # runs the repository SQL, which names fixed roles and schemas. The
      # messages name options, never values.
      {
        assertion = !cfg.provision.enable || config.services.postgresql.enable;
        message =
          "services.vicmap-database: provision.enable needs services.postgresql.enable "
          + "on this host (the provisioning unit uses the local socket as the "
          + "PostgreSQL superuser); provision a remote database by hand with "
          + "vicmap-provision-db.";
      }
      {
        assertion =
          !cfg.provision.enable
          || !config.services.postgresql.enable
          || builtins.elem "postgis" (map lib.getName config.services.postgresql.finalPackage.installedExtensions);
        message =
          "services.vicmap-database: provision.enable needs postgis in "
          + "services.postgresql.extensions (the SQL creates the PostGIS extension).";
      }
      {
        assertion =
          !cfg.provision.enable
          || ((cfg.settings.database.user or null) == "vicmap_loader"
            && (cfg.settings.database.reader_user or null) == "vicmap_reader"
            && (cfg.settings.database.staging_schema or null) == "vicmap_staging"
            && (cfg.settings.database.publish_schema or null) == "vicmap");
        message =
          "services.vicmap-database: provision.enable provisions the fixed names "
          + "vicmap_loader, vicmap_reader, vicmap_staging and vicmap, so "
          + "settings.database.user, reader_user, staging_schema and publish_schema "
          + "must keep those values (only dbname and port may differ).";
      }
      {
        assertion =
          !cfg.provision.enable
          || (!(builtins.elem (cfg.settings.database.dbname or "vicmap") config.services.postgresql.ensureDatabases)
            && !(builtins.any
              (user: user.name == "vicmap_loader" || user.name == "vicmap_reader")
              config.services.postgresql.ensureUsers));
        message =
          "services.vicmap-database: with provision.enable, "
          + "services.postgresql.ensureDatabases must not name the vicmap database "
          + "and services.postgresql.ensureUsers must not name vicmap_loader or "
          + "vicmap_reader: one tested code path creates them (D-270).";
      }
      {
        assertion = (cfg.settings.operator_zips.drop_dir or cfg.dropDir) == cfg.dropDir;
        message =
          "services.vicmap-database: settings.operator_zips.drop_dir must equal "
          + "dropDir (tmpfiles, ReadWritePaths and the rendered TOML must agree); "
          + "set dropDir, not settings.operator_zips.drop_dir.";
      }
    ];

    # CRED-01: every default reference is a leaf-level mkDefault, so overriding one
    # credential keeps the other four.
    services.vicmap-database.opnix.references = lib.listToAttrs (map
      (secret: lib.nameValuePair secret.credential (lib.mkDefault secret.reference))
      secretMap);

    # MOD-03: the TOML stays an immutable store file; the unit reads it through
    # the tmpfiles L+ symlink below.
    services.vicmap-database.configFile = tomlFormat.generate "vicmap.toml" cfg.settings;

    # D-217: the properties the unit and (later) the operator wrapper share.
    services.vicmap-database.sandbox =
      {
        User = cfg.scheduler.user;
        Group = cfg.scheduler.group;
        # Group-readable on purpose (D-222); the state dir itself is 0750.
        UMask = "0027";
        StateDirectory = "vicmap-database";
        StateDirectoryMode = "0750";
        # Absolute: systemd-run -p rejects %S here (12-RESEARCH Pattern 1).
        WorkingDirectory = stateDir;
        Environment = [ "PYTHONUNBUFFERED=1" ];

        # Hardening (12-RESEARCH Pattern 6; scored 2.8 OK offline). It lives
        # only here, so the unit and the 12-04 wrapper cannot drift (D-217).
        # SCHED-F2: MemoryDenyWriteExecute and SystemCallFilter stay off until a
        # VM probe proves GDAL, PROJ, pyogrio and psycopg under them; never
        # DynamicUser (the state directory persists).
        NoNewPrivileges = true;
        CapabilityBoundingSet = "";
        PrivateTmp = true;
        PrivateDevices = true;
        ProtectSystem = "strict"; # StateDirectory stays writable
        ProtectHome = true;
        ProtectKernelTunables = true;
        ProtectKernelModules = true;
        ProtectKernelLogs = true;
        ProtectControlGroups = true;
        ProtectClock = true;
        ProtectHostname = true;
        ProtectProc = "invisible";
        ProcSubset = "pid";
        # D-228: TCP to 127.0.0.1 plus Graph and S3 egress; AF_NETLINK only if
        # the SC5 live run proves it is needed.
        RestrictAddressFamilies = [ "AF_UNIX" "AF_INET" "AF_INET6" ];
        RestrictNamespaces = true;
        RestrictRealtime = true;
        RestrictSUIDSGID = true;
        LockPersonality = true;
        RemoveIPC = true;
        SystemCallArchitectures = "native";
        # A polite neighbour (Claude's discretion); live wall time against the
        # measured 55m41s decides whether idle IO is too slow.
        Nice = 10;
        IOSchedulingClass = "idle";
        # MOD-05: journald must not drop evidence from a long cycle.
        LogRateLimitIntervalSec = 0;
      }
      # A drop folder outside the state dir is not writable under
      # ProtectSystem=strict unless named (D-221).
      // lib.optionalAttrs (!(lib.hasPrefix "${stateDir}/" cfg.dropDir)) {
        ReadWritePaths = [ cfg.dropDir ];
      }
      # No leading dash: a missing file fails the unit loudly rather than
      # running without secrets (preflight is only the backstop).
      // lib.optionalAttrs (cfg.environmentFile != null) {
        EnvironmentFile = cfg.environmentFile;
      }
      # D-226: PID 1 reads the opnix files; vicmap-with-secrets exports them.
      # Keyed by credential, so the order cannot misalign a name and a file.
      // lib.optionalAttrs cfg.opnix.enable {
        LoadCredential = map
          (secret: "${secret.credential}:${credentialPath secret.credential}")
          secretMap;
      };

    # RUN-05 / D-217: the wrapper renders the sandbox above as -p arguments.
    # The CLI list is the package's own `clis` binding (D-220).
    services.vicmap-database.wrapperArgs = {
      inherit pkgs lib configPath;
      package = cfg.package;
      clis = cfg.package.passthru.clis or [ ];
      runArgs = toRunArgs cfg.sandbox;
      inherit launcher;
    };
    environment.systemPackages = [ (import ./operator-wrapper.nix cfg.wrapperArgs) ];

    # Static user, never DynamicUser (the state outlives each run). Only when
    # the operator kept the default name; a custom user is the host's to declare.
    users.users = lib.mkIf (cfg.scheduler.user == "vicmap-database") {
      vicmap-database = {
        isSystemUser = true;
        group = cfg.scheduler.group;
        home = stateDir;
      };
    };
    # D-222: operators join the service group; lib.unique keeps the first
    # appearance order.
    users.groups.${cfg.scheduler.group}.members = lib.unique cfg.operators;

    # D-223: systemd's own parser is the only definition of a valid calendar or
    # timespan (it also reads server local time), so ask it at build time.
    #
    # MOD-06 / D-244 (13-RESEARCH Pitfall 2): with retries on, the start limit
    # window must outlast the whole retry chain, or the burst never fills and the
    # failure email is never sent. The check runs here, in system.checks, so the
    # operator's own build fails; with retries = 0 there is no chain to bound.
    services.vicmap-database.retryWindowCheck = pkgs.writeShellApplication {
      name = "vicmap-retry-window-check";
      runtimeInputs = [ pkgs.systemd pkgs.gawk pkgs.coreutils ];
      text = ''
        retries=$1
        timeout=$2
        delay=$3
        window=$4
        # WR-01: the timer's calendar and randomized delay are optional, so the
        # four-argument form still checks only the lower bound.
        calendar=''${5:-}
        randomized=''${6:-0}

        # systemd's own parser is the only definition of a timespan (D-223): its
        # line "μs: <digits>" is the exact integer microsecond value.
        raw_micros() {
          local value
          value=$(systemd-analyze timespan "$1" | awk '$1 ~ /s:$/ && $2 ~ /^[0-9]+$/ { print $2 }')
          if [ -z "$value" ]; then
            echo "services.vicmap-database: systemd-analyze gave no microsecond value for a scheduler timespan" >&2
            exit 2
          fi
          printf '%s' "$value"
        }
        # 64-bit shell arithmetic: refuse what cannot be compared exactly
        # (infinity is 2^64 - 1 microseconds) instead of letting it wrap.
        micros() {
          local value
          value=$(raw_micros "$1")
          if [ "''${#value}" -gt 17 ]; then
            echo "services.vicmap-database: a scheduler timespan is too large to compare (use a finite value below 3000 years)" >&2
            exit 1
          fi
          printf '%s' "$value"
        }

        # WR-01: TimeoutStartSec of 0 or infinity switches the timeout off, so the
        # retry chain has no upper length and no window can be shown to cover it.
        timeout_raw=$(raw_micros "$timeout")
        if [ "$timeout_raw" = 0 ] || [ "''${#timeout_raw}" -gt 17 ]; then
          echo "services.vicmap-database: scheduler.timeout must be a finite, non-zero time when scheduler.retries is above 0 (0 or infinity leaves the retry chain unbounded)" >&2
          exit 1
        fi

        timeout_us=$(micros "$timeout")
        delay_us=$(micros "$delay")
        window_us=$(micros "$window")
        bound=$(( (retries + 1) * (timeout_us + delay_us) ))

        if [ "$window_us" -le "$bound" ]; then
          echo "services.vicmap-database: scheduler.retryWindow must exceed (scheduler.retries + 1) x (scheduler.timeout + scheduler.retryDelay)" >&2
          echo "  retryWindow = $window_us us; bound = ($retries + 1) x ($timeout_us us + $delay_us us) = $bound us" >&2
          exit 1
        fi

        # WR-01: the start limit counts every start inside the window, measured
        # from the first start of a chain. A chain that spends its whole burst and
        # is followed by the next timer start inside that window gets
        # start-limit-hit, and the scheduled run is silently skipped. The first
        # start can be delayed by randomizedDelaySec, so the window plus that delay
        # must stay under the shortest gap between elapses (the calendar is read
        # in UTC here: a local-time DST change can shorten a gap by an hour).
        gap_note=""
        if [ -n "$calendar" ]; then
          randomized_us=$(micros "$randomized")
          gap_seconds=$(
            TZ=UTC systemd-analyze calendar --iterations=64 "$calendar" \
              | awk '/^ *(Next elapse|Iteration #[0-9]+):/ { sub(/^[^:]*: */, ""); print }' \
              | while IFS= read -r stamp; do date -u -d "$stamp" +%s; done \
              | awk 'NR > 1 { d = $1 - prev; if (min == "" || d < min) min = d } { prev = $1 } END { if (min != "") print min }'
          )
          if [ -n "$gap_seconds" ]; then
            gap_us=$(( gap_seconds * 1000000 ))
            if [ $(( window_us + randomized_us )) -ge "$gap_us" ]; then
              echo "services.vicmap-database: scheduler.retryWindow plus scheduler.randomizedDelaySec must stay below the shortest gap between timer elapses, or a following start can be refused with start-limit-hit" >&2
              echo "  retryWindow = $window_us us; randomizedDelaySec = $randomized_us us; shortest gap = $gap_us us" >&2
              exit 1
            fi
            gap_note=" gap_us=$gap_us"
          fi
        fi
        echo "retries=$retries timeout_us=$timeout_us retry_delay_us=$delay_us window_us=$window_us bound_us=$bound$gap_note"
      '';
    };

    services.vicmap-database.scheduleCheck =
      pkgs.runCommand "vicmap-database-schedule-check"
        {
          nativeBuildInputs = [ pkgs.systemd ];
          TZ = "UTC";
        }
        ''
          # Keep only the deterministic lines: "Next elapse" changes with time.
          systemd-analyze calendar ${lib.escapeShellArg cfg.scheduler.onCalendar} > calendar.txt
          systemd-analyze timespan ${lib.escapeShellArg cfg.scheduler.timeout} > timespan.txt
          systemd-analyze timespan ${lib.escapeShellArg cfg.scheduler.randomizedDelaySec} > delay.txt
          ${lib.optionalString (cfg.scheduler.retries > 0) ''
            systemd-analyze timespan ${lib.escapeShellArg cfg.scheduler.retryDelay} > retry-delay.txt
            systemd-analyze timespan ${lib.escapeShellArg cfg.scheduler.retryWindow} > retry-window.txt
            ${cfg.retryWindowCheck}/bin/vicmap-retry-window-check ${toString cfg.scheduler.retries} \
              ${lib.escapeShellArg cfg.scheduler.timeout} ${lib.escapeShellArg cfg.scheduler.retryDelay} \
              ${lib.escapeShellArg cfg.scheduler.retryWindow} \
              ${lib.escapeShellArg cfg.scheduler.onCalendar} \
              ${lib.escapeShellArg cfg.scheduler.randomizedDelaySec} > retry-window-check.txt
          ''}
          {
            grep -F "Normalized form" calendar.txt; grep -F "Original" timespan.txt; grep -F "Original" delay.txt
            ${lib.optionalString (cfg.scheduler.retries > 0) ''
              grep -F "Original" retry-delay.txt; grep -F "Original" retry-window.txt
            ''}
          } > $out
        '';
    system.checks = [ cfg.scheduleCheck ];

    systemd.tmpfiles.settings."10-vicmap-database" = {
      # Explicit parent: otherwise tmpfiles would create it root:root 0755 at
      # boot and it would stay world-readable until the first start
      # (12-RESEARCH Pitfall 4; threat T-12-07).
      "${stateDir}".d = {
        mode = "0750";
        user = cfg.scheduler.user;
        group = cfg.scheduler.group;
      };
      # D-221: setgid so a dropped zip lands in the service group.
      "${cfg.dropDir}".d = {
        mode = "2770";
        user = cfg.scheduler.user;
        group = cfg.scheduler.group;
      };
      # MOD-03: the config root is this symlink's directory, not the store
      # target's (D-213); L+ re-points it at every boot and switch.
      "${configPath}"."L+".argument = "${cfg.configFile}";
    };

    systemd.services.vicmap-database = {
      description = "Vicmap to PostGIS scheduled refresh";
      # T-12-06: never wantedBy anything. A boot or a rebuild must not start a
      # full batch; only the explicit timer below does.
      wantedBy = [ ];
      # MOD-05: After= alone orders but does not pull the target in, so both.
      # D-234: postgresql.target, never postgresql.service (the module may run
      # against a remote database), and Wants, never Requires or BindsTo.
      #
      # D-269: with provision.enable the unit also requires and orders after the
      # provisioning oneshot. A oneshot without RemainAfterExit is inactive again
      # once it finishes, so Requires= re-runs it on every start and every
      # retry, a failing provision fails the start, and OnFailure= still fires
      # (RESEARCH Spike 6, Pitfall 10). wants stays the ordering list (D-234).
      after = ordering ++ provisionUnits;
      requires = provisionUnits;
      wants = ordering;
      # T-12-06: a rebuild must not stop or restart a running cycle. NixOS emits
      # X-RestartIfChanged=false and X-StopIfChanged=false; the flipped L+
      # symlink is read by steps that start after the switch.
      restartIfChanged = false;
      stopIfChanged = false;
      # D-244: OnFailure= fires once, after the retries are exhausted.
      onFailure = lib.optional cfg.notify.enable "vicmap-database-notify.service";
      # D-244: the start limit counts the attempts. Timespan strings in [Unit];
      # not the integer-typed startLimit* options.
      unitConfig = lib.optionalAttrs (cfg.scheduler.retries > 0) {
        StartLimitBurst = cfg.scheduler.retries + 1;
        StartLimitIntervalSec = cfg.scheduler.retryWindow;
      };
      serviceConfig = cfg.sandbox // {
        Type = "oneshot";
        # The symlink path, never the store target (D-213, D-219).
        ExecStart =
          lib.concatMapStrings (command: "${command} ") launcher
          + "${cfg.package}/bin/vicmap-run-scheduled --config ${configPath}";
        # Type=oneshot has no start timeout by default, so set it (D-224).
        TimeoutStartSec = cfg.scheduler.timeout;
        SyslogIdentifier = "vicmap-database";
        # Service-only (never in sandbox: a hand run is not capped). Room for
        # run_scheduled to forward SIGTERM and write its killed record after a
        # TimeoutStartSec expiry (D-203, 12-RESEARCH Pitfall 11).
        TimeoutStopSec = "5min";
      }
      # Service-only, never in sandbox: a hand run through the wrapper never
      # retries. RestartMode=direct keeps OnFailure= from firing between attempts
      # (13-RESEARCH finding 1). RestartPreventExitStatus (D-245, finding 4,
      # Pitfall 5): run_scheduled exits 143 after forwarding SIGTERM, and a
      # process that dies of SIGTERM or is SIGKILLed after TimeoutStopSec is not
      # retried either, so a timeout never becomes a second 4 h run. Side effect
      # (assumption A8): a main-process OOM kill is not retried.
      // lib.optionalAttrs (cfg.scheduler.retries > 0) {
        Restart = "on-failure";
        RestartMode = "direct";
        RestartSec = cfg.scheduler.retryDelay;
        RestartPreventExitStatus = "143 SIGTERM SIGKILL";
      };
    };

    # NOTIF-02: the failure email, a separate oneshot reached only through
    # OnFailure=. Built from the shared sandbox (D-217: same user, hardening,
    # state directory and secret source), so it reads the same O365 names. It
    # has no OnFailure=, no Restart, no timer and no wantedBy, so its exit
    # status never changes the job's result.
    systemd.services.vicmap-database-notify = lib.mkIf cfg.notify.enable {
      description = "vicmap-database failure email";
      wantedBy = [ ];
      after = [ "network-online.target" ] ++ lib.optional cfg.opnix.enable "opnix-secrets.service";
      wants = [ "network-online.target" ] ++ lib.optional cfg.opnix.enable "opnix-secrets.service";
      restartIfChanged = false;
      serviceConfig = cfg.sandbox // {
        Type = "oneshot";
        ExecStart =
          lib.concatMapStrings (command: "${command} ") launcher
          + "${cfg.package}/bin/vicmap-notify-failure --config ${configPath}";
        TimeoutStartSec = "2min";
        SyslogIdentifier = "vicmap-database-notify";
      };
    };

    # D-269 / D-270: the optional local provisioning oneshot. Never wantedBy
    # anything (the timer starts only vicmap-database.service), run as the
    # PostgreSQL superuser and never through cfg.sandbox, which is the service
    # user's (D-217, D-218). Type=oneshot with no RemainAfterExit, so each start
    # of the main unit runs it again.
    systemd.services.vicmap-database-provision = lib.mkIf cfg.provision.enable {
      description = "vicmap-database database provisioning (idempotent)";
      wantedBy = [ ];
      restartIfChanged = false;
      # D-234: postgresql.target, never postgresql.service.
      after = [ "postgresql.target" ] ++ lib.optional cfg.opnix.enable "opnix-secrets.service";
      requires = [ "postgresql.target" ];
      wants = lib.optional cfg.opnix.enable "opnix-secrets.service";
      serviceConfig =
        {
          Type = "oneshot";
          User = config.services.postgresql.superUser;
          ExecStart =
            "${cfg.provision.package}/bin/vicmap-provision-db --dbname "
            + lib.escapeShellArg cfg.settings.database.dbname;
          Environment = [ "PGPORT=${toString config.services.postgresql.settings.port}" ];
          TimeoutStartSec = "10min";
          SyslogIdentifier = "vicmap-database-provision";
          UMask = "0077";

          NoNewPrivileges = true;
          PrivateTmp = true;
          PrivateDevices = true;
          ProtectSystem = "strict";
          ProtectHome = true;
          ProtectKernelTunables = true;
          ProtectKernelModules = true;
          ProtectKernelLogs = true;
          ProtectControlGroups = true;
          ProtectClock = true;
          ProtectHostname = true;
          RestrictNamespaces = true;
          RestrictRealtime = true;
          RestrictSUIDSGID = true;
          LockPersonality = true;
          SystemCallArchitectures = "native";
          CapabilityBoundingSet = "";
          # The local socket only (D-269).
          RestrictAddressFamilies = [ "AF_UNIX" ];
        }
        # Research A7: PID 1 still reads the whole environment file as root, so
        # the Graph names are dropped before the process starts.
        // lib.optionalAttrs (cfg.environmentFile != null) {
          EnvironmentFile = cfg.environmentFile;
          UnsetEnvironment = graphSecretNames;
        }
        # Only the two database passwords; vicmap-provision-db reads
        # $CREDENTIALS_DIRECTORY itself.
        // lib.optionalAttrs cfg.opnix.enable {
          LoadCredential = map
            (secret: "${secret.credential}:${credentialPath secret.credential}")
            (builtins.filter (secret: builtins.elem secret.env provisionSecretNames) secretMap);
        };
    };

    # An explicit timer, not startAt: D-225 makes it active as soon as the
    # module is enabled.
    systemd.timers.vicmap-database = {
      wantedBy = [ "timers.target" ];
      timerConfig = {
        OnCalendar = cfg.scheduler.onCalendar;
        Persistent = cfg.scheduler.persistent;
        RandomizedDelaySec = cfg.scheduler.randomizedDelaySec;
        Unit = "vicmap-database.service";
      };
    };
  })

    # CRED-01 / D-226: the opnix path asks opnix for the five secrets. Defined
    # only when the host imported opnix's module: an undeclared option is an
    # evaluation error even under mkIf, so the attrset itself is conditional.
    # The assertions explain a missing module.
    (lib.optionalAttrs hasOpnix {
      services.onepassword-secrets.secrets = lib.mkIf (cfg.enable && cfg.opnix.enable)
        (lib.listToAttrs (map
          (secret: lib.nameValuePair secret.credential {
            reference = cfg.opnix.references.${secret.credential};
          })
          secretMap));
    })
  ];
}
