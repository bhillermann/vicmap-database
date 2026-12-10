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
}
// import ./vm-test.nix { inherit pkgs lib self; }
