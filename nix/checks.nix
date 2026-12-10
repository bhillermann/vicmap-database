# PKG-03: the flake checks. A function of { pkgs, lib, self, inputs }; flake.nix
# imports it only on Linux, so the darwin systems evaluate to no checks.
{ pkgs, lib, self, inputs }:

let
  # What every offline fixture shares. nixpkgs.pkgs reuses the perSystem package
  # set so package hashes match; boot.isContainer removes the bootloader and
  # root-filesystem assertions that a bare evaluation would otherwise trip.
  baseFixture = { ... }: {
    nixpkgs.pkgs = pkgs;
    boot.isContainer = true;
    system.stateVersion = "26.11";
    services.vicmap-database = {
      enable = true;
      environmentFile = "/run/keys/vicmap-database.env";
    };
  };

  # Evaluate a NixOS configuration holding the module plus the fixture modules
  # and return its config. Read values only: never build system.build.toplevel,
  # which forces a whole system build (12-RESEARCH Pitfall 8). Later plans reuse
  # this helper.
  evalFixture = extraModules:
    (inputs.nixpkgs.lib.nixosSystem {
      modules = [ self.nixosModules.default baseFixture ] ++ extraModules;
    }).config;

  defaultFixture = evalFixture [ ];

  # MOD-03: one key of a whole section, and one list. The list must replace the
  # default list whole while every other key survives.
  overrideFixture = evalFixture [
    {
      services.vicmap-database.settings = {
        scheduled.keep_superseded = 5;
        download.allowed_hosts = [ "example.invalid" ];
      };
    }
  ];

  # The real loaders refuse overrideFixture: allowed_url_prefixes still names
  # s3.ap-southeast-2.amazonaws.com, which its replaced allowed_hosts list no
  # longer holds (config_invalid, the loaders doing their job). So toml-loaders
  # gets a one-key override plus a replaced list that is also a valid policy.
  loaderOverrideFixture = evalFixture [
    {
      services.vicmap-database.settings = {
        scheduled.keep_superseded = 5;
        download.allowed_hosts = [ "s3.ap-southeast-2.amazonaws.com" "example.invalid" ];
      };
    }
  ];

  # MOD-03 adjacency: exactly the default value, set explicitly.
  sameValueFixture = evalFixture [
    { services.vicmap-database.settings.scheduled.keep_superseded = 2; }
  ];

  # The directory holding the rendered vicmap-database.service for a fixture.
  unitDirOf = fixture: fixture.systemd.units."vicmap-database.service".unit;

  # Helpers for the eval-level checks: a check is a list of problem strings, and
  # an empty list passes. The list is computed in Nix and only printed by the
  # builder, so no import-from-derivation is needed.
  expect = label: condition: lib.optional (!condition) label;
  failIfAny = name: problems:
    pkgs.runCommand name { PROBLEMS = lib.concatStringsSep "\n" problems; } ''
      if [ -n "$PROBLEMS" ]; then
        echo "${name}: problems found:" >&2
        printf '%s\n' "$PROBLEMS" >&2
        exit 1
      fi
      touch $out
    '';
  # Messages of failed assertions that carry the module's prefix (data, not a
  # throw: 12-RESEARCH Pitfall 8).
  failedMessages = fixture:
    map (a: a.message) (builtins.filter
      (a: a.assertion == false && lib.hasPrefix "services.vicmap-database: " a.message)
      fixture.assertions);
  has = list: item: builtins.elem item list;
  unitOf = fixture: fixture.systemd.services.vicmap-database;
  timerOf = fixture: fixture.systemd.timers.vicmap-database;
  tmpfilesOf = fixture: fixture.systemd.tmpfiles.settings."10-vicmap-database";

  # MOD-01 / MOD-02 / MOD-05 fixtures: one option set each.
  persistentFixture = evalFixture [ { services.vicmap-database.scheduler.persistent = false; } ];
  customCalendar = "Mon..Fri *-*-* 03:30:00";
  calendarFixture = evalFixture [ { services.vicmap-database.scheduler.onCalendar = customCalendar; } ];
  timeoutFixture = evalFixture [ { services.vicmap-database.scheduler.timeout = "90min"; } ];
  postgresFixture = evalFixture [ { services.postgresql.enable = true; } ];
  tailscaleFixture = evalFixture [ { services.vicmap-database.tailscale.enable = true; } ];
  operatorsFixture = evalFixture [
    {
      users.users.alice.isNormalUser = true;
      users.users.bob.isNormalUser = true;
      services.vicmap-database.operators = [ "alice" "alice" "bob" ];
    }
  ];
  userOverrideFixture = evalFixture [
    {
      users.users.svc = { isSystemUser = true; group = "svcgroup"; };
      users.groups.svcgroup = { };
      services.vicmap-database.scheduler.user = "svc";
    }
  ];
  outsideDropFixture = evalFixture [ { services.vicmap-database.dropDir = "/srv/vicmap-drop"; } ];
  emptyCalendarFixture = evalFixture [ { services.vicmap-database.scheduler.onCalendar = ""; } ];

  # MOD-04 fixtures. A planted value must never surface in a message.
  marker = "PLANTED-VALUE-MARKER";
  withSettings = settings: evalFixture [ { services.vicmap-database.settings = settings; } ];
  withEnvFile = path: evalFixture [ { services.vicmap-database.environmentFile = lib.mkForce path; } ];
  withDropDir = path: evalFixture [ { services.vicmap-database.dropDir = path; } ];
  doubleImportFixture = evalFixture [ self.nixosModules.default ];

  configOf = fixture: fixture.services.vicmap-database.configFile;
  package = defaultFixture.services.vicmap-database.package;

  # The oracle: Python's tomllib parses the rendered files, so it is independent
  # of the module's own builtins.fromTOML. It names the key on any mismatch.
  settingsMergeScript = pkgs.writeText "settings-merge.py" ''
    import copy
    import os
    import sys
    import tomllib


    def load(name):
        with open(os.environ[name], "rb") as handle:
            return tomllib.load(handle)


    def differences(expected, actual, path=""):
        found = []
        for key in sorted(set(expected) | set(actual)):
            where = path + "." + key if path else key
            if key not in actual:
                found.append(where + ": missing from the render")
            elif key not in expected:
                found.append(where + ": unexpected in the render")
            elif isinstance(expected[key], dict) and isinstance(actual[key], dict):
                found.extend(differences(expected[key], actual[key], where))
            elif expected[key] != actual[key]:
                found.append(
                    where + ": expected " + repr(expected[key]) + ", got " + repr(actual[key])
                )
        return found


    def require(label, found):
        if found:
            sys.exit(label + ":\n  " + "\n  ".join(found))


    repository = load("REPOSITORY_TOML")
    default = load("DEFAULT_TOML")
    override = load("OVERRIDE_TOML")
    same_value = load("SAME_VALUE_TOML")

    # Edge (MOD-03 empty), D-221: no overrides renders the repository data plus
    # operator_zips.drop_dir, key for key.
    expected = copy.deepcopy(repository)
    expected["operator_zips"] = {"drop_dir": "/var/lib/vicmap-database/drop"}
    require("default render", differences(expected, default))

    # One overridden key and one overridden list took effect ...
    require(
        "override render",
        differences(
            {"scheduled.keep_superseded": 5, "download.allowed_hosts": ["example.invalid"]},
            {
                "scheduled.keep_superseded": override["scheduled"]["keep_superseded"],
                "download.allowed_hosts": override["download"]["allowed_hosts"],
            },
        ),
    )

    # ... and every other key survived: put those two back and it is the default.
    restored = copy.deepcopy(override)
    restored["scheduled"]["keep_superseded"] = default["scheduled"]["keep_superseded"]
    restored["download"]["allowed_hosts"] = default["download"]["allowed_hosts"]
    require("override render with its two keys restored", differences(default, restored))

    # Edge (MOD-03 adjacency): an explicit default value renders byte-identically,
    # so the store path is the same.
    if os.environ["SAME_VALUE_PATH"] != os.environ["DEFAULT_PATH"]:
        sys.exit(
            "same-value render has another store path: "
            + os.environ["SAME_VALUE_PATH"]
            + " != "
            + os.environ["DEFAULT_PATH"]
        )
    require("same-value render", differences(default, same_value))
  '';

  # The real loaders, reached through a symlink exactly like the tmpfiles L+
  # rule (MOD-03, D-213). vicmap-python unsets PYTHONPATH, so the package's lib
  # directory goes on sys.path explicitly. The expected output_dir is computed in
  # shell, not by the code under test.
  tomlLoadersScript = pkgs.writeText "toml-loaders.py" ''
    import sys
    from pathlib import Path

    sys.path.insert(0, sys.argv[2])

    from vicmap_acquire import config, scheduled

    config_path = Path(sys.argv[1])
    # A fake environ, never os.environ: the five names with placeholder values.
    environ = {name: "planted-placeholder-value" for name in scheduled.REQUIRED_SECRET_ENV_VARS}
    scheduled.preflight(config_path, environ)
    print(config.load_config(config_path).output_dir)
  '';
in
{
  settings-merge = pkgs.runCommand "vicmap-settings-merge"
    {
      nativeBuildInputs = [ pkgs.python3 ];
      REPOSITORY_TOML = ../vicmap.toml;
      DEFAULT_TOML = configOf defaultFixture;
      OVERRIDE_TOML = configOf overrideFixture;
      SAME_VALUE_TOML = configOf sameValueFixture;
      DEFAULT_PATH = "${configOf defaultFixture}";
      SAME_VALUE_PATH = "${configOf sameValueFixture}";
    }
    ''
      python3 ${settingsMergeScript}
      touch $out
    '';

  toml-loaders = pkgs.runCommand "vicmap-toml-loaders" { }
    ''
      set -eu
      check() {
        label=$1
        toml=$2
        state=$(mktemp -d)
        ln -s "$toml" "$state/vicmap.toml"
        # D-213: the config root is the symlink's directory.
        expected="$(cd "$state" && pwd -P)/artifacts"
        actual=$(env -i ${package}/bin/vicmap-python ${tomlLoadersScript} \
          "$state/vicmap.toml" ${package}/lib/vicmap-database)
        if [ "$actual" != "$expected" ]; then
          echo "$label: output_dir is $actual, expected $expected" >&2
          exit 1
        fi
        case "$actual" in
          /nix/store/*) echo "$label: output_dir is under the store: $actual" >&2; exit 1 ;;
        esac
        echo "$label: $actual"
      }
      check default ${configOf defaultFixture}
      check override ${configOf loaderOverrideFixture}
      touch $out
    '';

  # MOD-05 / T-12-08: the rendered unit file is parsed and scored by systemd
  # itself, offline, and its load-bearing lines are pinned.
  unit-verify = pkgs.runCommand "vicmap-unit-verify"
    { nativeBuildInputs = [ pkgs.systemd pkgs.gnugrep ]; }
    ''
      set -u
      unitdir=${unitDirOf defaultFixture}
      unit=$unitdir/vicmap-database.service
      test -f "$unit" || { echo "no unit file at $unit" >&2; exit 1; }

      # The build sandbox has no /run, which the system scope mkdirs and
      # cannot create; the user scope uses XDG_RUNTIME_DIR instead. It parses
      # the same unit text and scores a little stricter (3.0 here against 2.8
      # in the system scope on the host), so it is the conservative gate.
      # Ordering units are absent from the sandbox: give verify the shipped
      # ones so only a real parse problem is reported.
      export SYSTEMD_UNIT_PATH=$unitdir:${pkgs.systemd}/example/systemd/system
      export XDG_RUNTIME_DIR=$PWD/xdg; mkdir -m 0700 $XDG_RUNTIME_DIR
      problems=0
      if ! systemd-analyze --user verify --man=no "$unit" 2> verify.err; then
        echo "systemd-analyze verify failed:" >&2; cat verify.err >&2; problems=1
      fi
      if grep -E "Unknown key name|Unknown lvalue|Failed to parse|Unknown section" verify.err; then
        echo "verify reported an unknown or unparsable key" >&2; problems=1
      fi

      mkdir -p $out
      if ! systemd-analyze --user security --offline=true --threshold=35 "$unit" > $out/security.txt 2>&1; then
        echo "systemd-analyze security is above the threshold of 3.5:" >&2
        cat $out/security.txt >&2; problems=1
      fi
      grep "Overall exposure level" $out/security.txt | tee $out/exposure.txt

      for line in \
        Type=oneshot TimeoutStartSec=4h X-RestartIfChanged=false X-StopIfChanged=false \
        LogRateLimitIntervalSec=0 UMask=0027 ProtectSystem=strict NoNewPrivileges=true \
        CapabilityBoundingSet= RestrictAddressFamilies=AF_UNIX \
        RestrictAddressFamilies=AF_INET RestrictAddressFamilies=AF_INET6; do
        if ! grep -qxF -- "$line" "$unit"; then
          echo "missing unit line: $line" >&2; problems=1
        fi
      done
      for prefix in MemoryDenyWriteExecute= SystemCallFilter= DynamicUser=; do
        if grep -q "^$prefix" "$unit"; then
          echo "forbidden unit line: $prefix" >&2; problems=1
        fi
      done
      # Exactly the three families, no fourth (D-228).
      count=$(grep -c "^RestrictAddressFamilies=" "$unit" || true)
      if [ "$count" != 3 ]; then
        echo "expected 3 RestrictAddressFamilies lines, got $count" >&2; problems=1
      fi
      exit $problems
    '';

  # MOD-01 / MOD-02 / MOD-05 and D-203, D-222..D-225, D-228, D-234 pinned at
  # evaluation level: values are read from fixtures, never built.
  module-eval =
    let
      def = defaultFixture;
      defUnit = unitOf def;
      defTimer = timerOf def;
      afterDef = defUnit.after;
      winsDef = defUnit.wants;
      none = list: forbidden: lib.concatMap (name: expect "unexpected ordering ${name}" (!(has list name))) forbidden;
      defaultProblems =
        expect "timer not wanted by timers.target" (has defTimer.wantedBy "timers.target")
        ++ expect "OnCalendar is not the default" (defTimer.timerConfig.OnCalendar == "*-*-* 02:00:00")
        ++ expect "Persistent is not true" (defTimer.timerConfig.Persistent == true)
        ++ expect "RandomizedDelaySec is not 0" (defTimer.timerConfig.RandomizedDelaySec == "0")
        ++ expect "service is wanted by something" (defUnit.wantedBy == [ ])
        ++ expect "service has a startAt timer shortcut" (defUnit.startAt == [ ])
        ++ expect "restartIfChanged is not false" (defUnit.restartIfChanged == false)
        ++ expect "stopIfChanged is not false" (defUnit.stopIfChanged == false)
        ++ expect "Type is not oneshot" (defUnit.serviceConfig.Type == "oneshot")
        ++ expect "TimeoutStartSec is not 4h" (defUnit.serviceConfig.TimeoutStartSec == "4h")
        ++ expect "TimeoutStopSec is not 5min" (defUnit.serviceConfig.TimeoutStopSec == "5min")
        ++ expect "User is not vicmap-database" (defUnit.serviceConfig.User == "vicmap-database")
        ++ expect "Group is not vicmap-database" (defUnit.serviceConfig.Group == "vicmap-database")
        ++ expect "after lacks network-online.target" (has afterDef "network-online.target")
        ++ expect "wants lacks network-online.target" (has winsDef "network-online.target")
        ++ none afterDef [ "postgresql.target" "postgresql.service" "tailscaled.service" ]
        ++ none winsDef [ "postgresql.target" "postgresql.service" "tailscaled.service" ]
        ++ lib.concatMap
          (key: expect "serviceConfig sets ${key}" (!(defUnit.serviceConfig ? ${key})))
          [ "MemoryDenyWriteExecute" "SystemCallFilter" "DynamicUser" ]
        ++ expect "RestrictAddressFamilies is not exactly the three families"
          (defUnit.serviceConfig.RestrictAddressFamilies == [ "AF_UNIX" "AF_INET" "AF_INET6" ])
        ++ expect "vicmap-database is not a system user" def.users.users.vicmap-database.isSystemUser
        ++ expect "service group has members" (def.users.groups.vicmap-database.members == [ ])
        ++ expect "state dir is not d 0750" ((tmpfilesOf def)."/var/lib/vicmap-database".d.mode == "0750")
        ++ expect "drop dir is not d 2770" ((tmpfilesOf def)."/var/lib/vicmap-database/drop".d.mode == "2770")
        ++ expect "config symlink does not point at configFile"
          ((tmpfilesOf def)."/var/lib/vicmap-database/vicmap.toml"."L+".argument == toString (configOf def))
        ++ expect "dropDir inside the state dir got ReadWritePaths" (!(defUnit.serviceConfig ? ReadWritePaths))
        ++ expect "default fixture has failed assertions" (failedMessages def == [ ]);

      pg = postgresFixture;
      ts = tailscaleFixture;
      ops = operatorsFixture;
      override = userOverrideFixture;
      outside = outsideDropFixture;
    in
    failIfAny "vicmap-module-eval" (
      defaultProblems
      ++ expect "persistent = false did not give Persistent false"
        ((timerOf persistentFixture).timerConfig.Persistent == false)
      ++ expect "custom OnCalendar did not arrive unchanged"
        ((timerOf calendarFixture).timerConfig.OnCalendar == customCalendar)
      ++ expect "scheduler.timeout 90min did not reach TimeoutStartSec"
        ((unitOf timeoutFixture).serviceConfig.TimeoutStartSec == "90min")
      ++ expect "postgres: postgresql.target missing from after" (has (unitOf pg).after "postgresql.target")
      ++ expect "postgres: postgresql.target missing from wants" (has (unitOf pg).wants "postgresql.target")
      ++ expect "postgres: postgresql.service is in after" (!(has (unitOf pg).after "postgresql.service"))
      ++ expect "postgres: postgresql.service is in wants" (!(has (unitOf pg).wants "postgresql.service"))
      ++ expect "tailscale: tailscaled.service missing from after" (has (unitOf ts).after "tailscaled.service")
      ++ expect "tailscale: tailscaled.service missing from wants" (has (unitOf ts).wants "tailscaled.service")
      ++ expect "operators: members are not [ alice bob ]"
        (ops.users.groups.vicmap-database.members == [ "alice" "bob" ])
      ++ expect "operators fixture has failed assertions" (failedMessages ops == [ ])
      ++ expect "user override: User is not svc" ((unitOf override).serviceConfig.User == "svc")
      ++ expect "user override: Group is not svcgroup" ((unitOf override).serviceConfig.Group == "svcgroup")
      ++ expect "user override: module still declares vicmap-database"
        (!(override.users.users ? vicmap-database))
      ++ expect "outside drop: ReadWritePaths lacks it"
        (has (unitOf outside).serviceConfig.ReadWritePaths "/srv/vicmap-drop")
      ++ expect "outside drop: no d 2770 rule"
        ((tmpfilesOf outside)."/srv/vicmap-drop".d.mode == "2770")
      ++ expect "outside drop: operator_zips.drop_dir did not follow"
        (outside.services.vicmap-database.settings.operator_zips.drop_dir == "/srv/vicmap-drop")
      ++ expect "empty onCalendar evaluated instead of failing"
        (!(builtins.tryEval (timerOf emptyCalendarFixture).timerConfig.OnCalendar).success)
    );

  # MOD-04 / D-221: each unsafe configuration fails evaluation with a message
  # that names the key; every safe one, and a double import, evaluates clean.
  module-assertions =
    let
      anyFailed = fixture: builtins.filter (a: a.assertion == false) fixture.assertions;
      accepted = label: fixture:
        expect "${label}: expected no failed assertion, got ${toString (map (a: a.message) (anyFailed fixture))}"
          (anyFailed fixture == [ ]);
      refused = label: needle: fixture:
        let messages = failedMessages fixture; in
        expect "${label}: no failed assertion mentions ${needle}"
          (builtins.any (m: lib.hasInfix needle m) messages);
      planted = label: needle: settings:
        let
          fixture = withSettings settings;
        in
        refused label needle fixture
        ++ expect "${label}: a message carries the planted value"
          (!(builtins.any (m: lib.hasInfix marker m) (failedMessages fixture)));
      refusedDrop = value: refused "dropDir ${value}" "dropDir" (withDropDir value);
      refusedEnv = label: value: refused "environmentFile ${label}" "environmentFile" (withEnvFile value);
    in
    failIfAny "vicmap-module-assertions" (
      accepted "default fixture" defaultFixture
      ++ accepted "dropDir /srv/vicmap-drop" (withDropDir "/srv/vicmap-drop")
      ++ expect "double import does not evaluate"
        (builtins.tryEval (builtins.deepSeq (anyFailed doubleImportFixture) true)).success
      ++ accepted "double import" doubleImportFixture
      ++ planted "database.password" "database.password" { database.password = marker; }
      ++ planted "mailbox.client_secret" "mailbox.client_secret" { mailbox.client_secret = marker; }
      ++ planted "tenant_id" "tenant_id" { tenant_id = marker; }
      ++ planted "mailbox.apiKey" "mailbox.apiKey" { mailbox.apiKey = marker; }
      ++ refusedEnv "store path" "${pkgs.writeText "e" "x"}"
      ++ refusedEnv "relative" "relative/env"
      ++ refusedEnv "dash prefix" "-/run/keys/x"
      ++ lib.concatMap refusedDrop [
        "drop"
        "/var/lib/vicmap-database"
        "/var/lib"
        "/var/lib/vicmap-database/artifacts/drop"
        "/var/lib/vicmap-database/runs"
        "/srv/a/../b"
        "/srv/x/"
        "/home/alice/drop"
      ]
      ++ refused "operator_zips.drop_dir mismatch" "operator_zips.drop_dir"
        (withSettings { operator_zips.drop_dir = "/elsewhere"; })
    );

  # D-223: the schedule options are validated by systemd itself. Both derivations
  # must build, and the negative controls prove the parser is not a no-op.
  calendar = pkgs.runCommand "vicmap-calendar"
    {
      nativeBuildInputs = [ pkgs.systemd ];
      TZ = "UTC";
      DEFAULT_CHECK = defaultFixture.services.vicmap-database.scheduleCheck;
      CUSTOM_CHECK = calendarFixture.services.vicmap-database.scheduleCheck;
    }
    ''
      set -u
      fail() { echo "calendar: $1" >&2; exit 1; }
      grep -q "Normalized form: \*-\*-\* 02:00:00" "$DEFAULT_CHECK" || fail "default check output lacks the normalized form"
      grep -q "Mon..Fri" "$CUSTOM_CHECK" || grep -q "Mon" "$CUSTOM_CHECK" || fail "custom check output lacks the weekdays"
      if systemd-analyze calendar nonsense >/dev/null 2>&1; then fail "calendar nonsense exited zero"; fi
      if systemd-analyze calendar "" >/dev/null 2>&1; then fail "calendar with an empty argument exited zero"; fi
      if systemd-analyze timespan "four hours" >/dev/null 2>&1; then fail "timespan 'four hours' exited zero"; fi
      touch $out
    '';
}
// import ./vm-test.nix { inherit pkgs lib self; }
