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
  # D-269 / D-270 (14-05): the optional provisioning unit on a local server that
  # has PostGIS; the opnix variant swaps the secret source.
  provisionSettings = {
    services.postgresql = { enable = true; extensions = ps: [ ps.postgis ]; };
    services.vicmap-database.provision.enable = true;
  };
  provisionFixture = evalFixture [ provisionSettings ];
  provisionOpnixFixture = withOpnix [ provisionSettings ];
  provisionUnitOf = fixture: fixture.systemd.services.vicmap-database-provision;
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
  delayFixture = evalFixture [ { services.vicmap-database.scheduler.randomizedDelaySec = "45min"; } ];
  emptyCalendarFixture = evalFixture [ { services.vicmap-database.scheduler.onCalendar = ""; } ];

  # NOTIF-02 / MOD-06 fixtures (13-05). notify is never enabled in baseFixture:
  # settings-merge compares the default render with the repository vicmap.toml,
  # which keeps its [notify] table commented (13-RESEARCH Pitfall 7).
  notifyFixture = evalFixture [
    { services.vicmap-database.notify = { enable = true; recipients = [ "operator@example.invalid" ]; label = "work"; }; }
  ];
  retriesZeroFixture = evalFixture [ { services.vicmap-database.scheduler.retries = 0; } ];
  # 5 attempts of at most 4h + 10min = 20h50min, inside a 22h window that is
  # still under the default daily calendar's 24h gap (WR-01: a 1d window would
  # not be, and the build refuses it).
  retriesFixture = evalFixture [
    { services.vicmap-database.scheduler = { retries = 4; retryDelay = "10min"; retryWindow = "22h"; }; }
  ];
  withNotify = extra: evalFixture [ { services.vicmap-database.notify = { enable = true; } // extra; } ];
  notifyUnitOf = fixture: fixture.systemd.services.vicmap-database-notify;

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

  # CRED-01: the opnix path with the real opnix NixOS module (evaluated only,
  # never built: it builds its own package from a second nixpkgs import).
  opnixModule = inputs.opnix.nixosModules.default;
  opnixOnly = extra: evalFixture ([
    { services.vicmap-database = { environmentFile = lib.mkForce null; opnix.enable = true; }; }
  ] ++ extra);
  withOpnix = extra: opnixOnly ([
    opnixModule
    { services.onepassword-secrets.enable = true; }
  ] ++ extra);
  opnixFixture = withOpnix [ ];
  opnixNotifyFixture = withOpnix [
    { services.vicmap-database.notify = { enable = true; recipients = [ "operator@example.invalid" ]; }; }
  ];
  opnixOverrideFixture = withOpnix [
    { services.vicmap-database.opnix.references.vicmapDatabaseO365AuthId = "op://other-vault/scoped-app/username"; }
  ];
  # The contract, written out literally so it is independent of nix/secrets.nix.
  expectedCredentials = [
    "vicmapDatabaseO365AuthId"
    "vicmapDatabaseO365AuthSecret"
    "vicmapDatabaseTenantId"
    "vicmapDatabaseDbPassword"
    "vicmapDatabaseReaderPassword"
  ];
  secretMap = import ./secrets.nix;

  # NOTIF-02 / D-236: the notifier's own loader on the rendered [notify] table.
  # Compact separators so the output equals builtins.toJSON of the expected set.
  notifyLoaderScript = pkgs.writeText "notify-loader.py" ''
    import json
    import sys
    from pathlib import Path

    sys.path.insert(0, sys.argv[2])

    from vicmap_acquire import config

    loaded = config.load_notify_config(Path(sys.argv[1]))
    print(
        json.dumps(
            {
                "recipients": list(loaded.recipients),
                "label": loaded.label,
                "renotify_days": loaded.renotify_days,
            },
            sort_keys=True,
            separators=(",", ":"),
        )
    )
  '';
  # Sorted keys, as builtins.toJSON writes an attrset.
  expectedNotify = {
    recipients = [ "operator@example.invalid" ];
    label = "work";
    renotify_days = 3;
  };

  # PKG-03 / SC3 (store side): planted markers in every accepted input, and a
  # mutant that leaks. A pure evaluation cannot see runtime file contents, so the
  # scan is structural: where may each marker appear, and where must it not.
  plantedPath = "/run/keys/PLANTED-MARKER-PATH";
  plantedP1 = evalFixture [ { services.vicmap-database.environmentFile = lib.mkForce plantedPath; } ];
  plantedP2 = withOpnix [
    {
      services.vicmap-database.opnix.references =
        lib.genAttrs expectedCredentials (credential: "op://planted-vault/PLANTED-REF-MARKER/${credential}");
    }
  ];
  plantedMutant = evalFixture [
    {
      services.vicmap-database.environmentFile = lib.mkForce plantedPath;
      systemd.services.vicmap-database.environment.O365_AUTH_SECRET = "PLANTED-VALUE-MARKER";
    }
  ];
  plantedEntry = name: expect: fixture:
    let
      vicmap = fixture.services.vicmap-database;
      launcher = vicmap.wrapperArgs.launcher;
    in
    {
      inherit name expect;
      service = "${unitDirOf fixture}/vicmap-database.service";
      timer = "${fixture.systemd.units."vicmap-database.timer".unit}/vicmap-database.timer";
      config = "${vicmap.configFile}";
      wrapper = "${shippedWrapperOf fixture}/bin/vicmap-database";
      export = if launcher == [ ] then "" else builtins.head launcher;
      closure = "${pkgs.closureInfo { rootPaths = [ vicmap.package vicmap.configFile ]; }}/store-paths";
    };

  plantedScript = pkgs.writeText "planted-secret.py" ''
    import json
    import re
    import subprocess
    import sys

    config = json.load(open(sys.argv[1]))
    path_marker = "PLANTED-MARKER-PATH"
    ref_marker = "PLANTED-REF-MARKER"
    value_marker = "PLANTED-VALUE-MARKER"
    names = config["envNames"]
    closure_cache = {}


    def read(path):
        with open(path, errors="replace") as handle:
            return handle.read()


    def closure_hits(store_paths_file):
        # Every file of the closure, binary files included: names only.
        if store_paths_file not in closure_cache:
            paths = open(store_paths_file).read().split()
            hits = []
            for start in range(0, len(paths), 100):
                done = subprocess.run(
                    ["grep", "-rlaF", "-e", path_marker, "-e", ref_marker, "-e", value_marker, "-e", "op://"]
                    + paths[start:start + 100],
                    capture_output=True,
                    text=True,
                )
                if done.returncode not in (0, 1):
                    sys.exit("grep over the closure failed: " + done.stderr)
                hits.extend(done.stdout.split())
            closure_cache[store_paths_file] = (len(paths), hits)
        return closure_cache[store_paths_file]


    def scan(entry):
        found = []
        service = read(entry["service"])
        timer = read(entry["timer"])
        toml = read(entry["config"])
        wrapper = read(entry["wrapper"])
        export = read(entry["export"]) if entry["export"] else ""
        label = entry["name"]

        # The environment file path is allowed on the EnvironmentFile= line only.
        for line in service.splitlines():
            if path_marker in line and not line.startswith("EnvironmentFile="):
                found.append("%s: environment file marker on a unit line other than EnvironmentFile=" % label)
        if path_marker in timer:
            found.append("%s: environment file marker in the timer" % label)
        for argument in re.sub(r"EnvironmentFile=[^\s\"]*" + path_marker + r"[^\s\"]*", "", wrapper).split():
            if path_marker in argument:
                found.append("%s: environment file marker in the wrapper outside an EnvironmentFile= argument" % label)
        for what, text in (("rendered TOML", toml), ("export script", export)):
            if path_marker in text:
                found.append("%s: environment file marker in the %s" % (label, what))

        # An op:// reference never reaches a rendered text.
        for what, text in (
            ("unit", service), ("timer", timer), ("rendered TOML", toml),
            ("wrapper", wrapper), ("export script", export),
        ):
            if ref_marker in text or "op://" in text:
                found.append("%s: op:// reference in the %s" % (label, what))

        # No secret env name in the unit or the wrapper; in the export script only
        # as its file-read assignment or its export.
        for name in names:
            for what, text in (("unit", service), ("wrapper", wrapper)):
                if name in text:
                    found.append("%s: secret name %s in the %s" % (label, name, what))
            for line in export.splitlines():
                if name in line and not (
                    re.fullmatch(r"\s*" + name + r"=\$\(< \"[^\"]*\"\)", line)
                    or re.fullmatch(r"\s*export " + name, line)
                ):
                    found.append("%s: secret name %s on an unexpected export script line" % (label, name))

        # A planted value appears nowhere scanned.
        for what, text in (
            ("unit", service), ("timer", timer), ("rendered TOML", toml),
            ("wrapper", wrapper), ("export script", export),
        ):
            if value_marker in text:
                found.append("%s: planted value in the %s" % (label, what))

        count, hits = closure_hits(entry["closure"])
        if count < 100:
            found.append("%s: closure has only %d paths (vacuous scan)" % (label, count))
        for hit in hits:
            found.append("%s: marker or op:// reference in closure file %s" % (label, hit))
        return found


    wrong = []
    outcomes = []
    for entry in config["fixtures"]:
        found = scan(entry)
        outcome = "fail" if found else "pass"
        outcomes.append("%s %s" % (entry["name"], outcome))
        if outcome != entry["expect"]:
            wrong.append("%s: scan %sed, expected it to %s: %s" % (entry["name"], outcome, entry["expect"], found))
        elif found:
            print("%s violations, as the negative control requires:" % entry["name"])
            for item in found:
                print("  " + item)
    if wrong:
        sys.stderr.write("planted-secret: problems found:\n  " + "\n  ".join(wrong) + "\n")
        sys.exit(1)
    print("\n".join(outcomes))
  '';

  # RUN-05: the operator wrapper, rebuilt around a recording systemd-run. The stub
  # writes its argv NUL-separated to $STUB_LOG and exits with ${STUB_EXIT:-0}.
  recordingStub = pkgs.writeShellScript "recording-systemd-run" ''
    printf '%s\0' "$@" > "$STUB_LOG"
    exit "''${STUB_EXIT:-0}"
  '';
  wrapperOf = fixture: extra:
    import ./operator-wrapper.nix (fixture.services.vicmap-database.wrapperArgs // extra);
  checkWrapperOf = fixture:
    wrapperOf fixture { systemdRun = "${recordingStub}"; requireRoot = false; };
  shippedWrapperOf = fixture: wrapperOf fixture { };

  # What the parity check needs to know about one fixture. Everything here is
  # data rendered by the module; the Python oracle compares it with the unit.
  wrapperFixtureOf = label: mustInclude: fixture: {
    inherit label mustInclude;
    wrapper = "${checkWrapperOf fixture}/bin/vicmap-database";
    unit = "${unitDirOf fixture}/vicmap-database.service";
    sandboxKeys = builtins.attrNames fixture.services.vicmap-database.sandbox;
    package = "${fixture.services.vicmap-database.package}";
    clis = fixture.services.vicmap-database.package.passthru.clis;
    configPath = fixture.services.vicmap-database.wrapperArgs.configPath;
    launcher = fixture.services.vicmap-database.wrapperArgs.launcher;
  };
  wrapperFixtures = [
    (wrapperFixtureOf "environmentFile" [ "User" "UMask" "ProtectSystem" "EnvironmentFile" ] defaultFixture)
    (wrapperFixtureOf "opnix" [ "User" "UMask" "ProtectSystem" "LoadCredential" ] opnixFixture)
  ];

  # CRED-01 oracle: the env names come from REQUIRED_SECRET_ENV_VARS parsed with
  # ast (nothing from the Nix code), and the export script is run for real on a
  # fake credentials directory.
  opnixContractScript = pkgs.writeText "opnix-contract.py" ''
    import ast
    import json
    import os
    import re
    import subprocess
    import sys
    import tempfile

    scheduled_py, secrets_json, script, env_bin, true_bin = sys.argv[1:6]
    problems = []

    # The credential-to-env pairing, written out literally.
    pairs = {
        "vicmapDatabaseO365AuthId": "O365_AUTH_ID",
        "vicmapDatabaseO365AuthSecret": "O365_AUTH_SECRET",
        "vicmapDatabaseTenantId": "TENANT_ID",
        "vicmapDatabaseDbPassword": "VICMAP_DB_PASSWORD",
        "vicmapDatabaseReaderPassword": "VICMAP_READER_PASSWORD",
    }

    tree = ast.parse(open(scheduled_py).read())
    required = None
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
            isinstance(t, ast.Name) and t.id == "REQUIRED_SECRET_ENV_VARS" for t in node.targets
        ):
            required = [element.value for element in node.value.elts]
    if required is None or len(required) != 5:
        sys.exit("could not parse REQUIRED_SECRET_ENV_VARS from scheduled.py: %r" % (required,))

    nix_pairs = {entry["credential"]: entry["env"] for entry in json.load(open(secrets_json))}
    if nix_pairs != pairs:
        problems.append("nix/secrets.nix pairs %r, expected %r" % (nix_pairs, pairs))
    if set(nix_pairs.values()) != set(required):
        problems.append("nix/secrets.nix env names %r != REQUIRED_SECRET_ENV_VARS %r" % (sorted(nix_pairs.values()), sorted(required)))

    text = open(script).read()
    exported = re.findall(r"^\s*export ([A-Z][A-Z0-9_]*)\s*$", text, re.M)
    if sorted(exported) != sorted(required):
        problems.append("export script exports %r, expected REQUIRED_SECRET_ENV_VARS %r" % (sorted(exported), sorted(required)))


    def run_script(directory, command):
        env = {"PATH": os.environ["PATH"]}
        if directory is not None:
            env["CREDENTIALS_DIRECTORY"] = directory
        return subprocess.run([script] + command, env=env, capture_output=True, text=True)


    def environ_of(directory):
        done = run_script(directory, [env_bin, "-0"])
        if done.returncode != 0:
            problems.append("script exited %s: %r" % (done.returncode, done.stderr))
            return {}
        return dict(item.split("=", 1) for item in done.stdout.split("\0") if "=" in item)


    # Planted, distinct values, so a misaligned pair shows as the wrong value.
    # Two non-empty (one with trailing newlines), one empty, one missing, one with spaces.
    values = {
        "vicmapDatabaseO365AuthId": "planted-id-value\n",
        "vicmapDatabaseO365AuthSecret": "planted-secret value\n\n",
        "vicmapDatabaseTenantId": "",
        "vicmapDatabaseReaderPassword": "  planted-reader  ",
    }
    directory = tempfile.mkdtemp()
    for credential, value in values.items():
        with open(os.path.join(directory, credential), "w") as handle:
            handle.write(value)
    seen = environ_of(directory)
    for credential, env_name in pairs.items():
        if credential in values and values[credential] != "":
            expected = values[credential].rstrip("\n")
            if seen.get(env_name) != expected:
                problems.append("%s: exported %r, expected %r" % (env_name, seen.get(env_name), expected))
        elif env_name in seen:
            problems.append("%s is set although %s is missing or empty" % (env_name, credential))

    # With no credentials directory at all, nothing is exported and the script still runs.
    seen = environ_of(None)
    for env_name in required:
        if env_name in seen:
            problems.append("%s is set without a credentials directory" % env_name)

    # It never prints a value: running a silent command leaves stdout and stderr empty.
    done = run_script(directory, [true_bin])
    if done.stdout != "" or done.stderr != "" or done.returncode != 0:
        problems.append("script output on a silent command: %r %r exit %s" % (done.stdout, done.stderr, done.returncode))

    if problems:
        sys.stderr.write("opnix-contract: problems found:\n  " + "\n  ".join(problems) + "\n")
        sys.exit(1)
    print("opnix-contract: %d env names, pairing and export behaviour ok" % len(required))
  '';


  # The oracle for the wrapper: it drives the real script with the stub standing
  # in for systemd-run and reads the unit file as plain text.
  operatorWrapperScript = pkgs.writeText "operator-wrapper.py" ''
    import collections
    import json
    import os
    import subprocess
    import sys
    import tempfile

    config = json.load(open(sys.argv[1]))
    shipped = sys.argv[2]
    problems = []
    log_dir = tempfile.mkdtemp()
    counter = [0]


    def run(wrapper, args, stub_exit=None):
        counter[0] += 1
        log = os.path.join(log_dir, "argv-%d" % counter[0])
        env = {"PATH": os.environ["PATH"], "STUB_LOG": log}
        if stub_exit is not None:
            env["STUB_EXIT"] = str(stub_exit)
        done = subprocess.run(
            [wrapper] + args,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
            text=True,
        )
        argv = None
        if os.path.exists(log):
            argv = open(log).read().split("\0")[:-1]
        return done.returncode, argv, done.stderr


    def problem(text):
        problems.append(text)


    def called(argv):
        return "called" if argv is not None else "not called"


    prefixes = ["--c", "--co", "--con", "--conf", "--confi", "--config"]
    refused_forms = []
    for prefix in prefixes:
        refused_forms.append([prefix])
        refused_forms.append([prefix, "/x"])
        refused_forms.append([prefix + "=/x"])

    for fixture in config["fixtures"]:
        label = fixture["label"]
        wrapper = fixture["wrapper"]
        launcher = fixture["launcher"]
        subcommands = [name.replace("_", "-") for name in fixture["clis"]] + ["python"]
        if len(fixture["clis"]) != 13:
            problem("%s: expected 13 packaged CLIs, got %d" % (label, len(fixture["clis"])))

        # Dispatch: every CLI and python, by its hyphenated name.
        for sub in subcommands:
            code, argv, err = run(wrapper, [sub, "--flag", "value"])
            if code != 0 or argv is None:
                problem("%s: %s: exit %s, stderr %r" % (label, sub, code, err))
                continue
            for needed in ["--wait", "--collect", "--quiet", "--pipe"]:
                if needed not in argv:
                    problem("%s: %s: argv lacks %s" % (label, sub, needed))
            if "--pty" in argv:
                problem("%s: %s: --pty without a terminal" % (label, sub))
            if "--" not in argv:
                problem("%s: %s: no -- separator" % (label, sub))
                continue
            after = argv[argv.index("--") + 1:]
            binary = "%s/bin/vicmap-%s" % (fixture["package"], sub)
            expected = launcher + [binary]
            if sub != "python":
                expected += ["--config", fixture["configPath"]]
            expected += ["--flag", "value"]
            if after != expected:
                problem("%s: %s: command is %r, expected %r" % (label, sub, after, expected))

        # Refusals: before systemd-run is ever called.
        for sub in ["run-baseline", "python"]:
            for form in refused_forms:
                placed = {
                    "start": form + ["--flag", "v"],
                    "middle": ["--flag", "v"] + form + ["--other"],
                    "after --": ["--"] + form,
                }
                for where, args in placed.items():
                    code, argv, err = run(wrapper, [sub] + args)
                    if code != 2 or argv is not None:
                        problem(
                            "%s: %s %s %r: exit %s, stub %s"
                            % (label, sub, where, form, code, called(argv))
                        )
        for sub in ["vicmap-run-baseline", "run_baseline", "nonesuch", ""]:
            code, argv, err = run(wrapper, [sub, "--flag", "v"])
            if code != 2 or argv is not None:
                problem("%s: subcommand %r: exit %s, stub %s" % (label, sub, code, called(argv)))
        code, argv, err = run(wrapper, [])
        if code != 2 or argv is not None:
            problem("%s: no arguments: exit %s, stub %s" % (label, code, called(argv)))

        # A text that merely contains --config passes through untouched.
        code, argv, err = run(wrapper, ["python", "-c", "print('--config')"])
        if code != 0 or argv is None or argv[-2:] != ["-c", "print('--config')"]:
            problem("%s: python -c print('--config'): exit %s argv tail %r" % (label, code, argv and argv[-2:]))

        # The service's exit status is the wrapper's.
        code, argv, err = run(wrapper, ["show-audit"], stub_exit=7)
        if code != 7:
            problem("%s: STUB_EXIT=7 gave exit %s" % (label, code))

        # Parity (D-217): every sandbox key, key for key and value for value.
        unit_lines = collections.Counter()
        for line in open(fixture["unit"]).read().splitlines():
            key, sep, _ = line.partition("=")
            if not sep or key not in fixture["sandboxKeys"]:
                continue
            # NixOS adds its own quoted Environment="NAME=value" lines (PATH,
            # LOCALE_ARCHIVE, TZDIR) from the `environment` option; the sandbox
            # writes its entries unquoted.
            if key == "Environment" and line.startswith('Environment="'):
                continue
            unit_lines[line] += 1
        code, argv, err = run(wrapper, ["show-audit"])
        run_props = collections.Counter()
        if argv is not None and "--" in argv:
            head = argv[: argv.index("--")]
            for index, item in enumerate(head):
                if item == "-p":
                    run_props[head[index + 1]] += 1
        if unit_lines != run_props:
            problem(
                "%s: parity: only in unit %r, only in wrapper %r"
                % (label, sorted((unit_lines - run_props).elements()), sorted((run_props - unit_lines).elements()))
            )
        for key in fixture["mustInclude"]:
            if key not in fixture["sandboxKeys"]:
                problem("%s: sandbox has no %s (vacuous parity)" % (label, key))
            if not any(line.startswith(key + "=") for line in unit_lines.elements()):
                problem("%s: no %s= line compared" % (label, key))
        for banned in ["TimeoutStartSec", "TimeoutStopSec", "Type", "ExecStart", "SyslogIdentifier"]:
            if any(line.startswith(banned + "=") for line in run_props.elements()):
                problem("%s: the wrapper passes -p %s" % (label, banned))

    # The shipped variant refuses a non-root caller before anything starts.
    if os.getuid() == 0:
        print("shipped wrapper root refusal: skipped, the build user is root")
    else:
        done = subprocess.run(
            [shipped, "show-audit"], stdin=subprocess.DEVNULL, capture_output=True, text=True
        )
        if done.returncode != 2 or "sudo" not in done.stderr:
            problem("shipped wrapper as uid %d: exit %s, stderr %r" % (os.getuid(), done.returncode, done.stderr))
        else:
            print("shipped wrapper refused uid %d with exit 2 and a sudo message" % os.getuid())

    if problems:
        sys.stderr.write("operator-wrapper: problems found:\n  " + "\n  ".join(problems) + "\n")
        sys.exit(1)
    print("operator-wrapper: %d fixtures ok" % len(config["fixtures"]))
  '';
  # BOOT-01/02 (plan 14-02): provisioning proofs run on throwaway PostGIS
  # clusters inside the build sandbox, never on any real server (roles are
  # cluster-global). system_stats is included so the opt-in path is provable.
  pgPostgis = pkgs.postgresql.withPackages (ps: [ ps.postgis ps.system_stats ]);
  provisionDb = self.packages.${pkgs.stdenv.hostPlatform.system}.provision-db;
in
{
  # BOOT-01/BOOT-02: vicmap-provision-db against throwaway clusters inside the
  # build sandbox (roles are cluster-global, so never a real server). The main
  # cluster logs every statement (log_statement = all), so a leaked password
  # would show in server.log. Passwords hold a single quote, a double quote, a
  # backslash, a dollar sign, a hash and a space. Each scenario prints one
  # "scenario <name>: ok" line; a failed expectation prints "scenario <name>:
  # FAIL ..." and exits 1. The refusal scenarios run before the first
  # successful provision, so each also proves nothing was created.
  provision-sql = pkgs.runCommand "vicmap-provision-sql"
    {
      nativeBuildInputs = [ pgPostgis pkgs.coreutils pkgs.gnugrep pkgs.diffutils ];
    }
    ''
      set -eu
      initdb -D "$PWD/data" -U postgres --auth=trust --no-locale -E UTF8 >/dev/null
      printf '%s\n' 'local all noprivs trust' 'local all postgres trust' 'local all all scram-sha-256' > "$PWD/data/pg_hba.conf"
      mkdir "$PWD/sock"
      postgres -D "$PWD/data" -k "$PWD/sock" -c listen_addresses= \
        -c dynamic_shared_memory_type=mmap -c log_statement=all \
        -c log_min_duration_statement=0 2> "$PWD/server.log" &
      wait_ready() {
        ready=0
        for _ in $(seq 1 60); do
          if pg_isready -h "$1" -p "$2" >/dev/null 2>&1; then ready=1; break; fi
          sleep 1
        done
        if [ "$ready" != 1 ]; then cat "$3"; echo "postgres did not start"; exit 1; fi
      }
      wait_ready "$PWD/sock" 5432 "$PWD/server.log"
      export PGHOST="$PWD/sock" PGUSER=postgres

      loader_pw="L'q\"b\\s\$d#h sp"
      reader_pw="R'q\"b\\s\$d#h sp2"
      cred_loader_pw="C'q\"b\\s\$d#h sp3"
      cred_reader_pw="D'q\"b\\s\$d#h sp4"
      # What the log must never hold: each value raw, each value as a logged
      # E'...' literal (quote and backslash doubled), and the tails they share
      # after the quote in both spellings.
      printf '%s\n' "$loader_pw" "$reader_pw" "$cred_loader_pw" "$cred_reader_pw" > "$PWD/values"
      {
        cat "$PWD/values"
        sed -e "s/'/&&/g" -e 's/\\/&&/g' "$PWD/values"
        printf '%s\n' 'q"b\s$d#h sp' 'q"b\\s$d#h sp'
      } > "$PWD/planted"
      export VICMAP_DB_PASSWORD="$loader_pw" VICMAP_READER_PASSWORD="$reader_pw"
      provision=${provisionDb}/bin/vicmap-provision-db

      fail() {
        echo "scenario $1: FAIL $2"
        exit 1
      }
      snapshot() { psql -X -At -d vicmap -f ${./provision-snapshot.sql}; }
      query() { psql -X -At -d "$1" -c "$2"; }
      expect() {
        if [ "$3" != "$2" ]; then fail "$1" "want '$2', got '$3'"; fi
      }
      # run <label> <want-exit|nonzero> <stderr-fragment> <command...>: the
      # command must exit as wanted and name the fragment on stderr.
      refuses() {
        label=$1
        want=$2
        fragment=$3
        shift 3
        rc=0
        "$@" > "$PWD/out.$label" 2> "$PWD/err.$label" || rc=$?
        if [ "$want" = nonzero ]; then
          if [ "$rc" = 0 ]; then fail "$label" "exited 0"; fi
        elif [ "$rc" != "$want" ]; then
          cat "$PWD/err.$label"
          fail "$label" "exit $rc, wanted $want"
        fi
        if ! grep -q -- "$fragment" "$PWD/err.$label"; then
          cat "$PWD/err.$label"
          fail "$label" "stderr lacks '$fragment'"
        fi
      }
      no_database() {
        expect "$1" 0 "$(query postgres "select count(*) from pg_database where datname = 'vicmap'")"
      }
      hash_of() { query postgres "select rolpassword from pg_authid where rolname = '$1'"; }

      # D-264/T-14-08: refusals before the database exists.
      refuses unset 2 'precondition failed' env -u VICMAP_READER_PASSWORD "$provision"
      no_database unset
      echo "scenario unset: ok"
      refuses empty 2 'precondition failed' env VICMAP_DB_PASSWORD= "$provision"
      no_database empty
      echo "scenario empty: ok"
      # The SQL guard on its own, for a hand run: exit 3, nothing changed.
      refuses sql-empty 3 'precondition failed' env VICMAP_DB_PASSWORD= \
        psql -X -v ON_ERROR_STOP=1 -d postgres -f ${../db/provision_vicmap_loader.sql}
      expect sql-empty 0 "$(query postgres "select count(*) from pg_roles where rolname = 'vicmap_loader'")"
      echo "scenario sql-empty: ok"
      refuses bad-dbname-shell 2 'precondition failed' "$provision" --dbname Bad-Name
      refuses bad-dbname-empty 2 'precondition failed' "$provision" --dbname ""
      refuses bad-dbname-sql 3 'precondition failed' \
        psql -X -v ON_ERROR_STOP=1 -v dbname= -d postgres -f ${../db/bootstrap_vicmap_database.sql}
      expect bad-dbname 0 "$(query postgres "select count(*) from pg_database where datname = 'Bad-Name' or length(datname) = 0 or datname = 'vicmap'")"
      echo "scenario bad-dbname: ok"
      # A role with neither SUPERUSER nor CREATEDB cannot create the database.
      psql -X -At -d postgres -c 'create role noprivs login' >/dev/null
      refuses no-createdb 3 'precondition failed' env PGUSER=noprivs \
        psql -X -v ON_ERROR_STOP=1 -d postgres -f ${../db/bootstrap_vicmap_database.sql}
      no_database no-createdb
      echo "scenario no-createdb: ok"
      # A server without postgis: a second cluster from the plain package.
      ${pkgs.postgresql}/bin/initdb -D "$PWD/data2" -U postgres --auth=trust --no-locale -E UTF8 >/dev/null
      mkdir "$PWD/sock2"
      ${pkgs.postgresql}/bin/postgres -D "$PWD/data2" -k "$PWD/sock2" -p 5433 -c listen_addresses= \
        -c dynamic_shared_memory_type=mmap 2> "$PWD/server2.log" &
      wait_ready "$PWD/sock2" 5433 "$PWD/server2.log"
      refuses no-postgis 3 'precondition failed: the postgis extension' env PGHOST="$PWD/sock2" PGPORT=5433 \
        psql -X -v ON_ERROR_STOP=1 -d postgres -f ${../db/bootstrap_vicmap_database.sql}
      expect no-postgis 0 "$(PGHOST="$PWD/sock2" PGPORT=5433 psql -X -At -d postgres -c "select count(*) from pg_database where datname = 'vicmap'")"
      pg_ctl -D "$PWD/data2" -m fast stop >/dev/null
      echo "scenario no-postgis: ok"

      # BOOT-01/BOOT-02: provision twice; the second run is a no-op.
      "$provision"
      snapshot > "$PWD/snap1"
      "$provision"
      snapshot > "$PWD/snap2"
      if ! diff "$PWD/snap1" "$PWD/snap2"; then
        echo "snapshot differs"
        exit 1
      fi
      echo "scenario twice-run: ok"
      expect objects-database 1 "$(query postgres "select count(*) from pg_database where datname = 'vicmap'")"
      expect objects-postgis 1 "$(query vicmap "select count(*) from pg_extension where extname = 'postgis'")"
      expect objects-roles 2 "$(query vicmap "select count(*) from pg_roles where rolname in ('vicmap_loader', 'vicmap_reader')")"
      expect objects-schemas 3 "$(query vicmap "select count(*) from pg_namespace where nspname in ('vicmap', 'vicmap_staging', 'vicmap_audit')")"
      expect objects-audit t "$(query vicmap "select to_regclass('vicmap_audit.run_orders') is not null")"
      expect objects-no-system-stats 0 "$(query vicmap "select count(*) from pg_extension where extname = 'system_stats'")"
      echo "scenario objects: ok"
      expect login-loader 1 "$(PGPASSWORD="$loader_pw" psql -X -At -U vicmap_loader -d vicmap -c 'select 1')"
      expect login-reader 1 "$(PGPASSWORD="$reader_pw" psql -X -At -U vicmap_reader -d vicmap -c 'select 1')"
      echo "scenario login: ok"

      # D-265: the credentials directory, with a trailing newline in each file.
      mkdir "$PWD/creds"
      printf '%s\n' "$cred_loader_pw" > "$PWD/creds/vicmapDatabaseDbPassword"
      printf '%s\n' "$cred_reader_pw" > "$PWD/creds/vicmapDatabaseReaderPassword"
      env -u VICMAP_DB_PASSWORD -u VICMAP_READER_PASSWORD CREDENTIALS_DIRECTORY="$PWD/creds" "$provision"
      expect creds-loader 1 "$(PGPASSWORD="$cred_loader_pw" psql -X -At -U vicmap_loader -d vicmap -c 'select 1')"
      expect creds-reader 1 "$(PGPASSWORD="$cred_reader_pw" psql -X -At -U vicmap_reader -d vicmap -c 'select 1')"
      echo "scenario credentials-dir: ok"

      # D-266/T-14-09: drift fails closed before anything changes.
      loader_hash=$(hash_of vicmap_loader)
      psql -X -At -d postgres -c 'alter role vicmap_loader superuser' >/dev/null
      snapshot > "$PWD/snap3"
      refuses drift-superuser nonzero 'drift:' "$provision"
      grep -q 'vicmap_loader' "$PWD/err.drift-superuser" || fail drift-superuser "stderr does not name vicmap_loader"
      grep 'drift:' "$PWD/err.drift-superuser" | head -n 1
      snapshot > "$PWD/snap4"
      diff "$PWD/snap3" "$PWD/snap4" || fail drift-superuser "the snapshot changed"
      expect drift-superuser-password "$(hash_of vicmap_loader)" "$loader_hash"
      psql -X -At -d postgres -c 'alter role vicmap_loader nosuperuser' >/dev/null
      echo "scenario drift-superuser: ok"

      psql -X -At -d vicmap -c 'grant create on schema vicmap to vicmap_reader' >/dev/null
      snapshot > "$PWD/snap5"
      refuses drift-reader-create nonzero 'drift:' "$provision"
      grep 'drift:' "$PWD/err.drift-reader-create" | head -n 1
      snapshot > "$PWD/snap6"
      diff "$PWD/snap5" "$PWD/snap6" || fail drift-reader-create "the snapshot changed"
      expect drift-reader-password "$(hash_of vicmap_loader)" "$loader_hash"
      psql -X -At -d vicmap -c 'revoke create on schema vicmap from vicmap_reader' >/dev/null
      echo "scenario drift-reader-create: ok"

      # D-267: system_stats is opt-in, idempotent, and the only way to the grant.
      "$provision" --enable-system-stats
      snapshot > "$PWD/snap7"
      "$provision" --enable-system-stats
      snapshot > "$PWD/snap8"
      diff "$PWD/snap7" "$PWD/snap8" || fail opt-in "the second opt-in run changed the catalog"
      expect opt-in-extension 1 "$(query vicmap "select count(*) from pg_extension where extname = 'system_stats'")"
      expect opt-in-member t "$(query vicmap "select pg_has_role('vicmap_loader', 'monitor_system_stats', 'MEMBER')")"
      expect opt-in-disk-info t "$(PGPASSWORD="$loader_pw" psql -X -At -U vicmap_loader -d vicmap -c 'select count(*) >= 0 from pg_sys_disk_info()')"
      echo "scenario opt-in: ok"
      refuses opt-in-drift nonzero 'drift:' "$provision"
      grep -q 'monitor_system_stats' "$PWD/err.opt-in-drift" || fail opt-in-drift "stderr does not name monitor_system_stats"
      echo "scenario opt-in-drift: ok"

      # T-14-06: a server logging every statement never saw a password; the
      # positive control proves the audit session was logged.
      if grep -F -f "$PWD/planted" "$PWD/server.log"; then fail log "a password reached the server log"; fi
      grep -q 'CREATE TABLE IF NOT EXISTS vicmap_audit.orders' "$PWD/server.log" || fail log "positive control missing: log_statement = all was not on"
      echo "scenario log: ok"

      pg_ctl -D "$PWD/data" -m fast stop >/dev/null
      touch $out
    '';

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
      # load_config and preflight tolerate the optional [notify] table.
      check notify ${configOf notifyFixture}

      # NOTIF-02: the real load_notify_config, through the same symlink, returns
      # exactly the options set in the fixture.
      notify_state=$(mktemp -d)
      ln -s ${configOf notifyFixture} "$notify_state/vicmap.toml"
      notify_actual=$(env -i ${package}/bin/vicmap-python ${notifyLoaderScript} \
        "$notify_state/vicmap.toml" ${package}/lib/vicmap-database)
      notify_expected='${builtins.toJSON expectedNotify}'
      if [ "$notify_actual" != "$notify_expected" ]; then
        echo "notify: loader returned $notify_actual, expected $notify_expected" >&2
        exit 1
      fi
      echo "notify: $notify_actual"

      # The default render has no [notify] table, so the loader refuses it.
      default_state=$(mktemp -d)
      ln -s ${configOf defaultFixture} "$default_state/vicmap.toml"
      if env -i ${package}/bin/vicmap-python ${notifyLoaderScript} \
        "$default_state/vicmap.toml" ${package}/lib/vicmap-database \
        > default-notify.out 2> default-notify.err; then
        echo "default: load_notify_config accepted a config with no [notify] table" >&2
        exit 1
      fi
      grep -q "config_invalid" default-notify.err || {
        echo "default: the refusal is not config_invalid:" >&2; cat default-notify.err >&2; exit 1
      }
      touch $out
    '';

  # RUN-05 / D-217..D-220, D-235: the wrapper's dispatch, refusals, exit status and
  # sandbox parity, driven against a recording systemd-run.
  operator-wrapper = pkgs.runCommand "vicmap-operator-wrapper"
    { nativeBuildInputs = [ pkgs.python3 ]; }
    ''
      python3 ${operatorWrapperScript} \
        ${pkgs.writeText "wrapper-fixtures.json" (builtins.toJSON { fixtures = wrapperFixtures; })} \
        ${shippedWrapperOf defaultFixture}/bin/vicmap-database > $out
      cat $out
    '';

  # PKG-03 / SC3 (store side): P1 (environmentFile) and P2 (opnix) must scan clean
  # and the mutant M, which puts a value in the unit's environment, must not.
  planted-secret = pkgs.runCommand "vicmap-planted-secret"
    { nativeBuildInputs = [ pkgs.python3 pkgs.gnugrep ]; }
    ''
      python3 ${plantedScript} ${pkgs.writeText "planted-secret.json" (builtins.toJSON {
        envNames = map (entry: entry.env) secretMap;
        fixtures = [
          (plantedEntry "P1" "pass" plantedP1)
          (plantedEntry "P2" "pass" plantedP2)
          (plantedEntry "M" "fail" plantedMutant)
        ];
      })} > $out
      cat $out
    '';

  # PKG-03: the packaged CLI and interpreter run from an empty environment in a
  # fresh directory outside the repository. The probe is the one from
  # tests/test_packaged_smoke.py.
  smoke-env-i =
    let
      probe = pkgs.writeText "smoke-probe.py" ''
        import importlib, json, os, shutil, subprocess
        proj_data = os.environ.get("PROJ_DATA", "")
        ogr = subprocess.run(["ogrinfo", "--version"], capture_output=True, text=True)
        imports = {}
        for name in ("pyogrio", "pyproj", "psycopg", "O365", "html5lib"):
            try:
                importlib.import_module(name)
                imports[name] = "ok"
            except Exception as error:
                imports[name] = repr(error)
        print(json.dumps({
            "ogrinfo": shutil.which("ogrinfo"),
            "proj_data": proj_data,
            "proj_db": os.path.isfile(os.path.join(proj_data, "proj.db")),
            "grid": os.path.isfile(os.path.join(proj_data, "au_icsm_GDA94_GDA2020_conformal_and_distortion.tif")),
            "ogrinfo_returncode": ogr.returncode,
            "ogrinfo_version": ogr.stdout.strip(),
            "imports": imports,
            "pythonpath": os.environ.get("PYTHONPATH"),
        }))
      '';
      verdict = pkgs.writeText "smoke-verdict.py" ''
        import json
        import sys

        probe = json.load(sys.stdin)
        problems = []
        if probe["ogrinfo_returncode"] != 0:
            problems.append("ogrinfo exited %s" % probe["ogrinfo_returncode"])
        if probe["proj_db"] is not True:
            problems.append("proj.db is not in PROJ_DATA %s" % probe["proj_data"])
        if probe["grid"] is not True:
            problems.append("the ICSM grid is not in PROJ_DATA %s" % probe["proj_data"])
        for name, state in probe["imports"].items():
            if state != "ok":
                problems.append("import %s: %s" % (name, state))
        if len(probe["imports"]) != 5:
            problems.append("expected 5 imports, got %r" % sorted(probe["imports"]))
        if probe["pythonpath"] is not None:
            problems.append("PYTHONPATH leaked: %r" % probe["pythonpath"])
        if problems:
            sys.exit("smoke-env-i: problems found:\n  " + "\n  ".join(problems))
        print("smoke-env-i: ogrinfo %s, proj.db and grid present, 5 imports ok" % probe["ogrinfo_version"])
      '';
    in
    pkgs.runCommand "vicmap-smoke-env-i" { nativeBuildInputs = [ pkgs.python3 ]; }
      ''
        set -eu
        work=$(mktemp -d)
        cd "$work"
        help=$(env -i ${package}/bin/vicmap-run-scheduled --help)
        case "$help" in
          *--config*) ;;
          *) echo "smoke-env-i: --help output lacks --config" >&2; exit 1 ;;
        esac
        env -i ${package}/bin/vicmap-python -c "$(cat ${probe})" > probe.json
        python3 ${verdict} < probe.json > $out
        cat $out
      '';

  # CRED-01 / D-226: the real opnix module's contract with the unit, evaluated
  # only, plus the export script's behaviour and the env-name oracle.
  opnix-contract =
    let
      fx = opnixFixture;
      config = fx.services.vicmap-database;
      opnixCfg = fx.services.onepassword-secrets;
      serviceConfig = (unitOf fx).serviceConfig;
      launcher = config.wrapperArgs.launcher;
      execStart =
        "${builtins.head launcher} ${config.package}/bin/vicmap-run-scheduled "
        + "--config /var/lib/vicmap-database/vicmap.toml";
      namesIn = services: if builtins.isList services then services else builtins.attrNames services;
      ours = name: name == "vicmap-database" || name == "vicmap-database.service";
      overridden = opnixOverrideFixture.services.onepassword-secrets.secrets;
      nu = notifyUnitOf opnixNotifyFixture;
      notifyOpnix = opnixNotifyFixture.services.onepassword-secrets;
      notifyOurs = name: name == "vicmap-database-notify" || name == "vicmap-database-notify.service";
      problems =
        expect "the real opnix module is missing"
          (opnixCfg.enable && opnixCfg.secretPaths != { })
        ++ expect "LoadCredential is not exactly the five credential:path strings"
          ((serviceConfig.LoadCredential or null)
            == map (credential: "${credential}:${opnixCfg.secretPaths.${credential}}") expectedCredentials)
        ++ lib.concatMap
          (credential: expect "${credential} does not match the opnix name rule"
            (builtins.match "^[a-z][a-zA-Z0-9]*$" credential != null))
          expectedCredentials
        ++ expect "EnvironmentFile is present" (!(serviceConfig ? EnvironmentFile))
        ++ expect "the launcher is not the single vicmap-with-secrets script"
          (builtins.length launcher == 1 && lib.hasSuffix "/bin/vicmap-with-secrets" (builtins.head launcher))
        ++ expect "ExecStart is ${execStart}, got ${serviceConfig.ExecStart}" (serviceConfig.ExecStart == execStart)
        ++ lib.concatMap
          (entry: expect "secrets.${entry.credential}.reference differs from nix/secrets.nix"
            (opnixCfg.secrets.${entry.credential}.reference == entry.reference))
          secretMap
        ++ expect "opnix-secrets.service is missing from after" (has (unitOf fx).after "opnix-secrets.service")
        ++ expect "opnix-secrets.service is missing from wants" (has (unitOf fx).wants "opnix-secrets.service")
        ++ expect "vicmap-database is in systemdIntegration.services"
          (!(builtins.any ours opnixCfg.systemdIntegration.services))
        ++ lib.concatMap
          (name: expect "vicmap-database is in secrets.${name}.services"
            (!(builtins.any ours (namesIn opnixCfg.secrets.${name}.services))))
          (builtins.attrNames opnixCfg.secrets)
        ++ expect "opnix fixture has failed assertions" (failedMessages fx == [ ])
        # NOTIF-02 / D-254b: the notify unit takes the service's secret source,
        # and every O365 reference names the scoped registration.
        ++ expect "opnix notify unit LoadCredential is not the service's"
          (nu.serviceConfig.LoadCredential == serviceConfig.LoadCredential)
        ++ expect "opnix notify unit ExecStart is not the launcher then the notifier"
          (lib.hasPrefix "${builtins.head launcher} " nu.serviceConfig.ExecStart
            && lib.hasSuffix "/bin/vicmap-notify-failure --config /var/lib/vicmap-database/vicmap.toml"
              nu.serviceConfig.ExecStart
            && nu.serviceConfig.ExecStart
              == "${builtins.head launcher} ${config.package}/bin/vicmap-notify-failure --config /var/lib/vicmap-database/vicmap.toml")
        ++ expect "opnix notify unit does not order after opnix-secrets.service"
          (has nu.after "opnix-secrets.service" && has nu.wants "opnix-secrets.service")
        ++ expect "opnix notify unit has an EnvironmentFile" (!(nu.serviceConfig ? EnvironmentFile))
        ++ expect "vicmap-database-notify is in systemdIntegration.services"
          (!(builtins.any notifyOurs notifyOpnix.systemdIntegration.services))
        ++ lib.concatMap
          (name: expect "vicmap-database-notify is in secrets.${name}.services"
            (!(builtins.any notifyOurs (namesIn notifyOpnix.secrets.${name}.services))))
          (builtins.attrNames notifyOpnix.secrets)
        ++ expect "opnix notify fixture has failed assertions" (failedMessages opnixNotifyFixture == [ ])
        ++ lib.concatMap
          (entry: expect "secretMap ${entry.env} does not reference vicmap_database_365_credentials"
            (lib.hasInfix "/vicmap_database_365_credentials/" entry.reference))
          (builtins.filter (entry: has [ "O365_AUTH_ID" "O365_AUTH_SECRET" "TENANT_ID" ] entry.env) secretMap)
        ++ lib.concatMap
          (credential: expect "opnix secret ${credential} does not reference vicmap_database_365_credentials"
            (lib.hasInfix "/vicmap_database_365_credentials/" opnixCfg.secrets.${credential}.reference))
          [ "vicmapDatabaseO365AuthId" "vicmapDatabaseO365AuthSecret" "vicmapDatabaseTenantId" ]
        ++ expect "the override reference did not reach the opnix secret"
          (overridden.vicmapDatabaseO365AuthId.reference == "op://other-vault/scoped-app/username")
        ++ expect "the override changed another credential"
          (overridden.vicmapDatabaseO365AuthSecret.reference
            == "op://nixos-services/vicmap_database_365_credentials/password")
        ++ expect "references override fixture has failed assertions" (failedMessages opnixOverrideFixture == [ ]);
    in
    pkgs.runCommand "vicmap-opnix-contract"
      {
        nativeBuildInputs = [ pkgs.python3 ];
        PROBLEMS = lib.concatStringsSep "\n" problems;
      }
      ''
        if [ -n "$PROBLEMS" ]; then
          echo "opnix-contract: problems found:" >&2
          printf '%s\n' "$PROBLEMS" >&2
          exit 1
        fi
        python3 ${opnixContractScript} ${../vicmap_acquire/scheduled.py} \
          ${pkgs.writeText "secrets.json" (builtins.toJSON secretMap)} \
          ${builtins.head launcher} ${pkgs.coreutils}/bin/env ${pkgs.coreutils}/bin/true > $out
        cat $out
      '';

  # MOD-05 / T-12-08: the rendered unit file is parsed and scored by systemd
  # itself, offline, and its load-bearing lines are pinned.
  unit-verify =
    let
      notifyUnitDir = notifyFixture.systemd.units."vicmap-database-notify.service".unit;
      provisionUnitDir = provisionFixture.systemd.units."vicmap-database-provision.service".unit;
    in
    pkgs.runCommand "vicmap-unit-verify"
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
        RestrictAddressFamilies=AF_INET RestrictAddressFamilies=AF_INET6 \
        Restart=on-failure RestartMode=direct RestartSec=30min \
        "RestartPreventExitStatus=143 SIGTERM SIGKILL" StartLimitBurst=3 \
        StartLimitIntervalSec=16h; do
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
      if grep -q "^OnFailure=" "$unit"; then
        echo "default unit has an OnFailure= line" >&2; problems=1
      fi

      # NOTIF-02 / D-244: the notify fixture's two units, parsed and scored by
      # systemd itself. Both directories are on the unit path so the OnFailure=
      # reference resolves.
      mainunit=${unitDirOf notifyFixture}/vicmap-database.service
      notifyunit=${notifyUnitDir}/vicmap-database-notify.service
      test -f "$mainunit" || { echo "no unit file at $mainunit" >&2; exit 1; }
      test -f "$notifyunit" || { echo "no unit file at $notifyunit" >&2; exit 1; }
      export SYSTEMD_UNIT_PATH=${unitDirOf notifyFixture}:${notifyUnitDir}:${pkgs.systemd}/example/systemd/system
      for file in "$mainunit" "$notifyunit"; do
        if ! systemd-analyze --user verify --man=no "$file" 2> verify-notify.err; then
          echo "systemd-analyze verify failed on $file:" >&2; cat verify-notify.err >&2; problems=1
        fi
        if grep -E "Unknown key name|Unknown lvalue|Failed to parse|Unknown section" verify-notify.err; then
          echo "verify reported an unknown or unparsable key in $file" >&2; problems=1
        fi
      done
      if ! systemd-analyze --user security --offline=true --threshold=35 "$notifyunit" \
        > $out/security-notify.txt 2>&1; then
        echo "systemd-analyze security is above the threshold of 3.5 for the notify unit:" >&2
        cat $out/security-notify.txt >&2; problems=1
      fi
      grep "Overall exposure level" $out/security-notify.txt | tee $out/exposure-notify.txt
      if ! grep -qxF -- "OnFailure=vicmap-database-notify.service" "$mainunit"; then
        echo "missing unit line: OnFailure=vicmap-database-notify.service" >&2; problems=1
      fi
      for line in Type=oneshot TimeoutStartSec=2min UMask=0027 ProtectSystem=strict NoNewPrivileges=true; do
        if ! grep -qxF -- "$line" "$notifyunit"; then
          echo "missing unit line in the notify unit: $line" >&2; problems=1
        fi
      done
      for prefix in OnFailure= Restart= MemoryDenyWriteExecute= SystemCallFilter= DynamicUser=; do
        if grep -q "^$prefix" "$notifyunit"; then
          echo "forbidden line in the notify unit: $prefix" >&2; problems=1
        fi
      done

      # D-269 / research A7 (14-05): the provisioning unit, parsed and scored by
      # systemd. The main unit of the same fixture is on the path so the
      # Requires= reference resolves.
      provunit=${provisionUnitDir}/vicmap-database-provision.service
      test -f "$provunit" || { echo "no unit file at $provunit" >&2; exit 1; }
      # postgresql.target comes from the host's postgresql module, not from the
      # shipped units: give verify a stand-in (an empty file reads as masked) so only a real parse
      # problem is reported.
      mkdir stubs; printf '[Unit]\nDescription=stand-in\n' > stubs/postgresql.target
      export SYSTEMD_UNIT_PATH=${provisionUnitDir}:$PWD/stubs:${pkgs.systemd}/example/systemd/system
      if ! systemd-analyze --user verify --man=no "$provunit" 2> verify-provision.err; then
        echo "systemd-analyze verify failed on $provunit:" >&2; cat verify-provision.err >&2; problems=1
      fi
      if grep -E "Unknown key name|Unknown lvalue|Failed to parse|Unknown section" verify-provision.err; then
        echo "verify reported an unknown or unparsable key in $provunit" >&2; problems=1
      fi
      if ! systemd-analyze --user security --offline=true --threshold=35 "$provunit" \
        > $out/security-provision.txt 2>&1; then
        echo "systemd-analyze security is above the threshold of 3.5 for the provision unit:" >&2
        cat $out/security-provision.txt >&2; problems=1
      fi
      grep "Overall exposure level" $out/security-provision.txt | tee $out/exposure-provision.txt
      for line in \
        Type=oneshot User=postgres ProtectSystem=strict NoNewPrivileges=true \
        RestrictAddressFamilies=AF_UNIX \
        UnsetEnvironment=O365_AUTH_ID UnsetEnvironment=O365_AUTH_SECRET UnsetEnvironment=TENANT_ID; do
        if ! grep -qxF -- "$line" "$provunit"; then
          echo "missing unit line in the provision unit: $line" >&2; problems=1
        fi
      done
      if grep -q "^RemainAfterExit=" "$provunit"; then
        echo "the provision unit has a RemainAfterExit= line" >&2; problems=1
      fi
      if grep -E "^EnvironmentFile=.*/nix/store" "$provunit"; then
        echo "the provision unit has an EnvironmentFile naming a store path" >&2; problems=1
      fi
      if grep -qE "^(Wants|WantedBy|RequiredBy)=.*vicmap-database" "$provunit"; then
        echo "the provision unit is wanted by or wants a vicmap-database unit" >&2; problems=1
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
        ++ expect "default fixture has failed assertions" (failedMessages def == [ ])
        # D-244 / D-245: the default retry directives, and no notification unit.
        ++ expect "default Restart is not on-failure" (defUnit.serviceConfig.Restart == "on-failure")
        ++ expect "default RestartMode is not direct" (defUnit.serviceConfig.RestartMode == "direct")
        ++ expect "default RestartSec is not 30min" (defUnit.serviceConfig.RestartSec == "30min")
        ++ expect "default RestartPreventExitStatus is not 143 SIGTERM SIGKILL"
          (defUnit.serviceConfig.RestartPreventExitStatus == "143 SIGTERM SIGKILL")
        ++ expect "default StartLimitBurst is not 3" (defUnit.unitConfig.StartLimitBurst == 3)
        ++ expect "default StartLimitIntervalSec is not 16h" (defUnit.unitConfig.StartLimitIntervalSec == "16h")
        ++ expect "default unit has an OnFailure" (defUnit.onFailure == [ ])
        ++ expect "default fixture defines the notify unit" (!(def.systemd.services ? vicmap-database-notify))
        ++ expect "default fixture renders a notify table" (!(def.services.vicmap-database.settings ? notify));

      # retries = 0 renders none of the retry keys (a hand start behaves as before).
      zero = retriesZeroFixture;
      zeroUnit = unitOf zero;
      retryProblems =
        lib.concatMap
          (key: expect "retries = 0: serviceConfig sets ${key}" (!(zeroUnit.serviceConfig ? ${key})))
          [ "Restart" "RestartMode" "RestartSec" "RestartPreventExitStatus" ]
        ++ lib.concatMap
          (key: expect "retries = 0: unitConfig sets ${key}" (!(zeroUnit.unitConfig ? ${key})))
          [ "StartLimitBurst" "StartLimitIntervalSec" ]
        ++ expect "retries = 0 fixture has failed assertions" (failedMessages zero == [ ])
        ++ expect "retries 4: StartLimitBurst is not 5" ((unitOf retriesFixture).unitConfig.StartLimitBurst == 5)
        ++ expect "retries 4: RestartSec is not 10min" ((unitOf retriesFixture).serviceConfig.RestartSec == "10min")
        ++ expect "retries 4: StartLimitIntervalSec is not 22h"
          ((unitOf retriesFixture).unitConfig.StartLimitIntervalSec == "22h")
        ++ expect "retries 4 fixture has failed assertions" (failedMessages retriesFixture == [ ]);

      # NOTIF-02: the notify unit is the shared sandbox plus exactly four own keys.
      nf = notifyFixture;
      nu = notifyUnitOf nf;
      notifyOwnKeys = [ "Type" "ExecStart" "TimeoutStartSec" "SyslogIdentifier" ];
      # D-269 / D-270 / research A7 (14-05): the provisioning unit is absent by
      # default, and when enabled it is a superuser oneshot that nothing wants,
      # takes only the database passwords and leaves the timer unchanged.
      graphNames = [ "O365_AUTH_ID" "O365_AUTH_SECRET" "TENANT_ID" ];
      pf = provisionFixture;
      pu = provisionUnitOf pf;
      pou = provisionUnitOf provisionOpnixFixture;
      puOrdered = list: has list "postgresql.target";
      provisionProblems =
        expect "default fixture defines the provision unit" (!(def.systemd.services ? vicmap-database-provision))
        ++ expect "postgres fixture defines the provision unit" (!(pg.systemd.services ? vicmap-database-provision))
        ++ expect "default: the main unit requires a provision unit"
          (!(has defUnit.requires "vicmap-database-provision.service"))
        ++ expect "default: the main unit orders after a provision unit"
          (!(has defUnit.after "vicmap-database-provision.service"))
        ++ expect "postgres: the main unit requires a provision unit"
          (!(has (unitOf pg).requires "vicmap-database-provision.service"))
        ++ expect "provision unit Type is not oneshot" (pu.serviceConfig.Type == "oneshot")
        ++ expect "provision unit sets RemainAfterExit" (!(pu.serviceConfig ? RemainAfterExit))
        ++ expect "provision unit User is not postgres" (pu.serviceConfig.User == "postgres")
        ++ expect "provision unit is wanted by something" (pu.wantedBy == [ ])
        ++ expect "provision unit restartIfChanged is not false" (pu.restartIfChanged == false)
        ++ expect "provision unit does not order after postgresql.target" (puOrdered pu.after)
        ++ expect "provision unit does not require postgresql.target" (puOrdered pu.requires)
        ++ expect "provision unit ExecStart is not the packaged command"
          (lib.hasSuffix "/bin/vicmap-provision-db --dbname ${lib.escapeShellArg "vicmap"}" pu.serviceConfig.ExecStart)
        ++ expect "provision unit ExecStart is not the provision-db package"
          (lib.hasPrefix "${pf.services.vicmap-database.provision.package}/bin/" pu.serviceConfig.ExecStart)
        ++ expect "provision unit UnsetEnvironment is not the three Graph names"
          (pu.serviceConfig.UnsetEnvironment == graphNames)
        ++ expect "provision unit EnvironmentFile is not the fixture's path"
          (pu.serviceConfig.EnvironmentFile == "/run/keys/vicmap-database.env")
        ++ expect "provision unit has a LoadCredential on the environmentFile path"
          (!(pu.serviceConfig ? LoadCredential))
        ++ expect "provision unit PGPORT is not set"
          (pu.serviceConfig.Environment == [ "PGPORT=5432" ])
        ++ expect "provision unit runs as the service user (it must never use the service sandbox)"
          (pu.serviceConfig.User != pf.services.vicmap-database.sandbox.User)
        ++ expect "provision: the main unit does not require the provision unit"
          (has (unitOf pf).requires "vicmap-database-provision.service")
        ++ expect "provision: the main unit does not order after the provision unit"
          (has (unitOf pf).after "vicmap-database-provision.service")
        ++ expect "provision: the main unit's wants changed" ((unitOf pf).wants == (unitOf pg).wants)
        ++ expect "provision: the timer does not start only the main unit"
          ((timerOf pf).timerConfig.Unit == "vicmap-database.service")
        ++ expect "provision: the timer render changed" ((timerOf pf).timerConfig == (timerOf pg).timerConfig)
        ++ expect "provision opnix: LoadCredential is not exactly the two database credentials"
          (builtins.length pou.serviceConfig.LoadCredential == 2
            && lib.hasPrefix "vicmapDatabaseDbPassword:" (builtins.elemAt pou.serviceConfig.LoadCredential 0)
            && lib.hasPrefix "vicmapDatabaseReaderPassword:" (builtins.elemAt pou.serviceConfig.LoadCredential 1))
        ++ expect "provision opnix: the unit has an EnvironmentFile" (!(pou.serviceConfig ? EnvironmentFile))
        ++ expect "provision opnix: the unit orders after opnix-secrets.service" (has pou.after "opnix-secrets.service");
      notifyProblems =
        expect "notify: the scheduled unit does not name the notify unit in OnFailure"
          ((unitOf nf).onFailure == [ "vicmap-database-notify.service" ])
        ++ expect "notify unit Type is not oneshot" (nu.serviceConfig.Type == "oneshot")
        ++ expect "notify unit ExecStart is not the packaged notifier on the config symlink"
          (nu.serviceConfig.ExecStart
            == "${package}/bin/vicmap-notify-failure --config /var/lib/vicmap-database/vicmap.toml")
        ++ expect "notify unit TimeoutStartSec is not 2min" (nu.serviceConfig.TimeoutStartSec == "2min")
        ++ expect "notify unit SyslogIdentifier is wrong"
          (nu.serviceConfig.SyslogIdentifier == "vicmap-database-notify")
        ++ expect "notify unit has an OnFailure (a loop)" (nu.onFailure == [ ])
        ++ expect "notify unit is wanted by something" (nu.wantedBy == [ ])
        ++ expect "notify unit restartIfChanged is not false" (nu.restartIfChanged == false)
        ++ expect "notify unit has a Restart key" (!(nu.serviceConfig ? Restart))
        ++ expect "notify unit has a timer shortcut" (nu.startAt == [ ])
        ++ expect "notify unit lacks network-online.target in after" (has nu.after "network-online.target")
        ++ expect "notify unit orders after postgresql.target" (!(has nu.after "postgresql.target"))
        ++ expect "notify unit serviceConfig is not the shared sandbox plus its own four keys"
          (builtins.removeAttrs nu.serviceConfig notifyOwnKeys == nf.services.vicmap-database.sandbox)
        ++ expect "notify unit lacks one of its own keys"
          (builtins.all (key: nu.serviceConfig ? ${key}) notifyOwnKeys)
        ++ expect "notify: settings.notify is not the rendered table"
          (nf.services.vicmap-database.settings.notify
            == { recipients = [ "operator@example.invalid" ]; label = "work"; renotify_days = 3; })
        ++ expect "notify fixture has failed assertions" (failedMessages notifyFixture == [ ]);

      pg = postgresFixture;
      ts = tailscaleFixture;
      ops = operatorsFixture;
      override = userOverrideFixture;
      outside = outsideDropFixture;
    in
    failIfAny "vicmap-module-eval" (
      defaultProblems
      ++ retryProblems
      ++ notifyProblems
      ++ provisionProblems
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
      # CRED-01: the secret-source rules. Each fixture changes one thing.
      noSource = evalFixture [ { services.vicmap-database.environmentFile = lib.mkForce null; } ];
      bothSources = evalFixture [ { services.vicmap-database.opnix.enable = true; } ];
      opnixWithoutModule = opnixOnly [ ];
      opnixModuleDisabled = opnixOnly [ opnixModule ];
      inIntegration = withOpnix [ { services.onepassword-secrets.systemdIntegration.services = [ "vicmap-database" ]; } ];
      inSecretList = withOpnix [
        { services.onepassword-secrets.secrets.other = { reference = "op://v/i/f"; services = [ "vicmap-database" ]; }; }
      ];
      inSecretAttrs = withOpnix [
        { services.onepassword-secrets.secrets.other = { reference = "op://v/i/f"; services = { vicmap-database = { }; }; }; }
      ];
      inSecretUnitName = withOpnix [
        { services.onepassword-secrets.secrets.other = { reference = "op://v/i/f"; services = [ "vicmap-database.service" ]; }; }
      ];
      unknownReference = withOpnix [ { services.vicmap-database.opnix.references.nonesuch = "op://x/y/z"; } ];
      # NOTIF-02 / D-236: notify fixtures. A refusal must name the option or an
      # index and never carry the planted address (messages carry no values).
      validRecipient = [ "operator@example.invalid" ];
      distinctRecipients = count: map (n: "user${toString n}@example.invalid") (lib.range 1 count);
      allMessages = fixture: map (a: a.message) (anyFailed fixture);
      valueFree = label: fixture:
        expect "${label}: a message carries an address"
          (!(builtins.any (m: lib.hasInfix "example.invalid" m || lib.hasInfix "vegetationlink" m || lib.hasInfix "Work" m)
            (allMessages fixture)));
      refusedRecipients = label: needle: recipients:
        let fixture = withNotify { inherit recipients; }; in
        refused "recipients ${label}" needle fixture ++ valueFree "recipients ${label}" fixture;
      refusedLabel = label: value:
        refused "label ${label}" "notify.label" (withNotify { recipients = validRecipient; label = value; });
      sourceRule = label: fixture:
        refused label "exactly one secret source" fixture
        ++ expect "${label}: the message does not name both options"
          (builtins.any (m: lib.hasInfix "environmentFile" m && lib.hasInfix "opnix.enable" m && lib.hasInfix "exactly one" m)
            (failedMessages fixture));
    in
    failIfAny "vicmap-module-assertions" (
      accepted "default fixture" defaultFixture
      ++ accepted "dropDir /srv/vicmap-drop" (withDropDir "/srv/vicmap-drop")
      ++ accepted "dropDir /srv/nixos-drop (not under /nix)" (withDropDir "/srv/nixos-drop")
      ++ accepted "dropDir under the state dir" (withDropDir "/var/lib/vicmap-database/drop")
      ++ expect "double import does not evaluate"
        (builtins.tryEval (builtins.deepSeq (anyFailed doubleImportFixture) true)).success
      ++ accepted "double import" doubleImportFixture
      ++ planted "database.password" "database.password" { database.password = marker; }
      ++ planted "mailbox.client_secret" "mailbox.client_secret" { mailbox.client_secret = marker; }
      ++ planted "tenant_id" "tenant_id" { tenant_id = marker; }
      ++ planted "mailbox.apiKey" "mailbox.apiKey" { mailbox.apiKey = marker; }
      # WR-01: names the first denylist missed, a URL credential in a value, and
      # names that merely contain key or cert as a word part must stay accepted.
      ++ planted "database.pwd" "database.pwd" { database.pwd = marker; }
      ++ planted "database.dsn" "database.dsn" { database.dsn = marker; }
      ++ planted "database.conninfo" "database.conninfo" { database.conninfo = marker; }
      ++ planted "url credential in a value" "database.url" { database.url = "postgres://loader:${marker}@db.invalid/vicmap"; }
      ++ planted "url credential, empty user" "database.url" { database.url = "redis://:${marker}@db.invalid"; }
      ++ accepted "non-secret key names" (withSettings {
        database.primary_key = "pfi";
        database.sslrootcert = "/etc/ssl/certs/ca.pem";
        download.mirror = "https://example.invalid/data";
        # WR-05: an @ after a ? or # is a query or fragment, not userinfo.
        download.contact = "https://example.invalid:8080?contact=a@b";
        download.fragment = "https://example.invalid/#a@b";
      })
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
        "/srv/my drop"
        "/srv/100%/drop"
        "/home/alice/drop"
        "/tmp/drop"
        "/var/tmp/drop"
        "/proc/drop"
        "/sys/drop"
        "/dev/drop"
        "/nix/drop"
        "/var/lib/vicmap-database/vicmap.toml"
        "/var/lib/vicmap-database/last-run.json"
        "/var/lib/vicmap-database/standing.json"
        "/var/lib/vicmap-database/.scheduled.lock"
      ]
      ++ refused "operator_zips.drop_dir mismatch" "operator_zips.drop_dir"
        (withSettings { operator_zips.drop_dir = "/elsewhere"; })
      ++ accepted "opnix fixture" opnixFixture
      ++ accepted "opnix references override" opnixOverrideFixture
      ++ sourceRule "both sources" bothSources
      ++ sourceRule "neither source" noSource
      ++ refused "opnix.enable without the opnix module" "import it in the host" opnixWithoutModule
      ++ refused "opnix.enable with services.onepassword-secrets disabled"
        "services.onepassword-secrets.enable" opnixModuleDisabled
      ++ refused "unit in systemdIntegration.services" "systemdIntegration.services" inIntegration
      ++ refused "unit in a secret's services (list)" "secrets.<name>.services" inSecretList
      ++ refused "unit in a secret's services (attrset)" "secrets.<name>.services" inSecretAttrs
      ++ refused "unit.service in a secret's services" "secrets.<name>.services" inSecretUnitName
      ++ refused "unknown opnix.references key" "opnix.references" unknownReference
      # NOTIF-02 / D-236 / MOD-06: the notify rules and the retry fixtures.
      ++ accepted "notify fixture" notifyFixture
      ++ accepted "retries = 0 fixture" retriesZeroFixture
      ++ accepted "retries 4 fixture" retriesFixture
      ++ accepted "ten distinct recipients" (withNotify { recipients = distinctRecipients 10; })
      ++ refused "no recipients" "1 to 10" (withNotify { recipients = [ ]; })
      ++ refused "eleven recipients" "1 to 10" (withNotify { recipients = distinctRecipients 11; })
      ++ refusedRecipients "display name" "notify.recipients[0]" [ "Op <op@example.invalid>" ]
      ++ refusedRecipients "no dot in the domain" "notify.recipients[0]" [ "op@example" ]
      ++ refusedRecipients "doubled dot in the local part" "notify.recipients[0]" [ "a..b@example.invalid" ]
      ++ refusedRecipients "leading dot in the local part" "notify.recipients[0]" [ ".a@example.invalid" ]
      ++ refusedRecipients "trailing dot in the local part" "notify.recipients[0]" [ "a.@example.invalid" ]
      ++ refusedRecipients "domain label starting with a hyphen" "notify.recipients[0]" [ "a@-example.invalid" ]
      ++ refusedRecipients "domain label ending with a hyphen" "notify.recipients[0]" [ "a@example-.invalid" ]
      ++ refusedRecipients "numeric top-level label" "notify.recipients[0]" [ "a@1.2" ]
      ++ refusedRecipients "local part over 64 characters" "notify.recipients[0]"
        [ "${lib.concatStrings (lib.replicate 65 "a")}@example.invalid" ]
      ++ refusedRecipients "line break" "notify.recipients[0]" [ "op@example.invalid\nBcc: x@example.invalid" ]
      ++ refusedRecipients "over 254 characters" "notify.recipients[0]"
        [ "${lib.concatStrings (lib.replicate 60 "a")}@${lib.concatStrings (lib.replicate 63 "b")}.${lib.concatStrings (lib.replicate 63 "c")}.${lib.concatStrings (lib.replicate 63 "d")}.example.invalid" ]
      ++ refusedRecipients "second entry bad" "notify.recipients[1]" [ "a@example.invalid" "nope" ]
      ++ refusedRecipients "duplicate differing in case" "notify.recipients"
        [ "a@example.invalid" "A@Example.invalid" ]
      ++ refusedRecipients "the sending mailbox" "settings.mailbox.address" [ "automations@vegetationlink.com.au" ]
      ++ refusedRecipients "the sending mailbox in another case" "settings.mailbox.address"
        [ "Automations@VegetationLink.com.au" ]
      ++ refusedRecipients "the sending mailbox among others" "settings.mailbox.address"
        [ "a@example.invalid" "AUTOMATIONS@vegetationlink.com.au" ]
      ++ refusedLabel "capital" "Work"
      ++ refusedLabel "underscore" "a_b"
      ++ refusedLabel "empty" ""
      ++ refusedLabel "33 characters" (lib.concatStrings (lib.replicate 33 "a"))
      ++ accepted "label of 32 characters"
        (withNotify { recipients = validRecipient; label = lib.concatStrings (lib.replicate 32 "a"); })
      ++ refused "settings.notify with notify.enable false" "settings.notify"
        (withSettings { notify = { recipients = validRecipient; label = "work"; renotify_days = 3; }; })
      ++ refused "settings.notify.extra with notify.enable" "settings.notify"
        (evalFixture [
          {
            services.vicmap-database.notify = { enable = true; recipients = validRecipient; };
            services.vicmap-database.settings.notify.extra = "x";
          }
        ])
      ++ refusedDrop "/var/lib/vicmap-database/notify-state.json"
      # D-269 / D-270 / research A5 (14-05): the provisioning rules.
      ++ accepted "provision fixture" provisionFixture
      ++ accepted "provision opnix fixture" provisionOpnixFixture
      ++ refused "provision without postgres" "services.postgresql.enable"
        (evalFixture [ { services.vicmap-database.provision.enable = true; } ])
      ++ refused "provision with postgres but no PostGIS" "postgis"
        (evalFixture [ { services.postgresql.enable = true; services.vicmap-database.provision.enable = true; } ])
      ++ refused "provision with another loader name" "vicmap_loader"
        (evalFixture [ provisionSettings { services.vicmap-database.settings.database.user = "other"; } ])
      ++ refused "provision with another reader name" "vicmap_reader"
        (evalFixture [ provisionSettings { services.vicmap-database.settings.database.reader_user = "other"; } ])
      ++ refused "provision with another staging schema" "vicmap_staging"
        (evalFixture [ provisionSettings { services.vicmap-database.settings.database.staging_schema = "other"; } ])
      ++ refused "provision with another publish schema" "publish_schema"
        (evalFixture [ provisionSettings { services.vicmap-database.settings.database.publish_schema = "other"; } ])
      ++ refused "provision with ensureUsers naming the loader" "ensureUsers"
        (evalFixture [ provisionSettings { services.postgresql.ensureUsers = [ { name = "vicmap_loader"; } ]; } ])
      ++ refused "provision with ensureUsers naming the reader" "ensureUsers"
        (evalFixture [ provisionSettings { services.postgresql.ensureUsers = [ { name = "vicmap_reader"; } ]; } ])
      ++ refused "provision with ensureDatabases naming the database" "ensureDatabases"
        (evalFixture [ provisionSettings { services.postgresql.ensureDatabases = [ "vicmap" ]; } ])
      # Without provision.enable the same postgres settings stay accepted.
      ++ accepted "ensureUsers without provision"
        (evalFixture [ { services.postgresql = { enable = true; ensureDatabases = [ "vicmap" ]; ensureUsers = [ { name = "vicmap_loader"; } ]; }; } ])
    );

  # D-223: the schedule options are validated by systemd itself. Both derivations
  # must build, and the negative controls prove the parser is not a no-op.
  calendar = pkgs.runCommand "vicmap-calendar"
    {
      nativeBuildInputs = [ pkgs.systemd ];
      TZ = "UTC";
      DEFAULT_CHECK = defaultFixture.services.vicmap-database.scheduleCheck;
      CUSTOM_CHECK = calendarFixture.services.vicmap-database.scheduleCheck;
      DELAY_CHECK = delayFixture.services.vicmap-database.scheduleCheck;
      # MOD-06 (D-244): the retry window check. RETRY_CHECK is the script; the two
      # fixtures below must build (retries = 0 runs no window check at all, and
      # retries 4 with 10min and 22h fits: 5 x 4h10min = 20h50min < 22h < 24h).
      RETRY_CHECK = defaultFixture.services.vicmap-database.retryWindowCheck;
      ZERO_CHECK = retriesZeroFixture.services.vicmap-database.scheduleCheck;
      RETRIES_CHECK = retriesFixture.services.vicmap-database.scheduleCheck;
    }
    ''
      set -u
      fail() { echo "calendar: $1" >&2; exit 1; }
      grep -q "Normalized form: \*-\*-\* 02:00:00" "$DEFAULT_CHECK" || fail "default check output lacks the normalized form"
      grep -q "Normalized form: Mon\.\.Fri \*-\*-\* 03:30:00$" "$CUSTOM_CHECK" || fail "custom check output lacks the weekdays"
      # WR-02: randomizedDelaySec goes through the same timespan parser.
      # 45min appears nowhere else in the output (the default retryDelay is 30min).
      grep -q "45min" "$DELAY_CHECK" || fail "delay check output lacks the custom randomizedDelaySec"
      grep -q "Original: 16h" "$DEFAULT_CHECK" || fail "default check output lacks the retry window"
      grep -q "Original: 30min" "$DEFAULT_CHECK" || fail "default check output lacks the retry delay"
      test -f "$ZERO_CHECK" || fail "retries = 0 schedule check did not build"
      if grep -q "Original: 16h" "$ZERO_CHECK"; then fail "retries = 0 still timespan-checked the retry window"; fi
      grep -q "Original: 22h" "$RETRIES_CHECK" || fail "retries 4 check output lacks its 22h window"
      if systemd-analyze timespan abc >/dev/null 2>&1; then fail "timespan 'abc' exited zero"; fi
      if systemd-analyze calendar nonsense >/dev/null 2>&1; then fail "calendar nonsense exited zero"; fi
      if systemd-analyze calendar "" >/dev/null 2>&1; then fail "calendar with an empty argument exited zero"; fi
      if systemd-analyze timespan "four hours" >/dev/null 2>&1; then fail "timespan 'four hours' exited zero"; fi

      # MOD-06 boundaries. The bound for (2, 4h, 30min) is 3 x 4h30min = 13h30min.
      retry_check=$RETRY_CHECK/bin/vicmap-retry-window-check
      window_ok() { "$retry_check" "$@" >/dev/null 2>&1; }
      window_ok 2 4h 30min 16h || fail "a 16h window was refused for retries 2 (13h30min chain)"
      if window_ok 2 4h 30min "13h 30min"; then fail "a window exactly equal to the bound was accepted"; fi
      window_ok 2 4h 30min "13h 30min 1us" || fail "a window one microsecond over the bound was refused"
      if window_ok 2 4h 30min 5s; then fail "a 5s window was accepted"; fi
      if window_ok 5 4h 30min 16h; then fail "retries 5 (27h chain) in the default 16h window was accepted"; fi
      window_ok 2 120s 2s 15min || fail "the VM configuration (2 x 122s inside 15min) was refused"
      message=$("$retry_check" 2 4h 30min "13h 30min" 2>&1 >/dev/null) && fail "the bound case exited zero"
      case "$message" in
        *scheduler.retryWindow*) ;;
        *) fail "the refusal does not name scheduler.retryWindow: $message" ;;
      esac
      # Integer precision: 3 x 1000y is 94672800000000000 us, above 2^53, where a
      # float cannot tell this bound from one microsecond more.
      if window_ok 2 1000y 0 94672800000000000us; then fail "a window equal to a 17-digit bound was accepted"; fi
      window_ok 2 1000y 0 94672800000000001us || fail "a window one microsecond over a 17-digit bound was refused"
      # What cannot be compared exactly is refused, not wrapped.
      if window_ok 2 infinity 30min 16h; then fail "an infinite timeout was accepted"; fi

      # WR-01: the window must stay under the shortest gap between timer elapses,
      # less randomizedDelaySec. The default daily calendar has a 24h gap.
      daily="*-*-* 02:00:00"
      window_ok 2 4h 30min 16h "$daily" 0 || fail "a 16h window under a 24h gap was refused"
      window_ok 4 4h 10min 22h "$daily" 0 || fail "the 22h retries fixture under a 24h gap was refused"
      if window_ok 4 4h 10min 1d "$daily" 0; then fail "a 1d window as wide as the 24h gap was accepted"; fi
      if window_ok 4 4h 10min 25h "$daily" 0; then fail "a 25h window over the 24h gap was accepted"; fi
      window_ok 2 4h 30min 16h "$daily" 7h || fail "16h plus a 7h delay under a 24h gap was refused"
      if window_ok 2 4h 30min 16h "$daily" 9h; then fail "16h plus a 9h delay reaching the 24h gap was accepted"; fi
      # The smallest gap counts, not the first: Mon..Fri has a 24h gap and a 72h one.
      if window_ok 2 4h 30min 30h "Mon..Fri *-*-* 03:30:00" 0; then fail "a 30h window over the 24h weekday gap was accepted"; fi
      window_ok 2 4h 30min 16h "Mon..Fri *-*-* 03:30:00" 0 || fail "a 16h window under the weekday calendar was refused"
      # A weekly timer has room for a wide window.
      window_ok 2 4h 30min 3d "Sun *-*-* 02:00:00" 0 || fail "a 3d window under a weekly gap was refused"
      # A calendar with a single elapse has no following start to collide with.
      window_ok 2 4h 30min 16h "2099-01-01 00:00:00" 0 || fail "a one-off calendar was refused"
      # An unparseable calendar is an error, not a pass.
      if window_ok 2 4h 30min 16h "nonsense" 0; then fail "an unparseable calendar was accepted"; fi
      message=$("$retry_check" 4 4h 10min 1d "$daily" 0 2>&1 >/dev/null) && fail "the wide-window case exited zero"
      case "$message" in
        *scheduler.retryWindow*start-limit-hit*) ;;
        *) fail "the wide-window refusal does not explain the start limit: $message" ;;
      esac
      # WR-01: a timeout of 0 or infinity leaves the chain unbounded.
      if window_ok 2 0 30min 16h "$daily" 0; then fail "a zero timeout was accepted"; fi
      if window_ok 2 infinity 30min 16h "$daily" 0; then fail "an infinite timeout with a calendar was accepted"; fi
      message=$("$retry_check" 2 0 30min 16h 2>&1 >/dev/null) && fail "the zero-timeout case exited zero"
      case "$message" in
        *scheduler.timeout*finite*) ;;
        *) fail "the zero-timeout refusal does not name scheduler.timeout: $message" ;;
      esac
      message=$("$retry_check" 2 infinity 30min 16h 2>&1 >/dev/null) && fail "the infinite-timeout case exited zero"
      case "$message" in
        *scheduler.timeout*finite*) ;;
        *) fail "the infinite-timeout refusal is not the accurate message: $message" ;;
      esac

      # D-238: the journal pointer's time format is one systemd's own parser reads.
      systemd-analyze timestamp "2026-12-14 02:00:00 UTC" >/dev/null 2>&1 || fail "the journal pointer's timestamp format does not parse"
      if systemd-analyze timestamp "2026-12-14T02:00:00.000000+00:00 garbage" >/dev/null 2>&1; then
        fail "timestamp parser accepted trailing garbage"
      fi
      touch $out
    '';
}
// import ./vm-test.nix { inherit pkgs lib self; }
