# MOD-01 / MOD-02 / MOD-07 / PKG-03: the NixOS VM test. A function of
# { pkgs, lib, self } returning the checks that need a booted machine.
#
# The tracer: one VM imports nixosModules.default, enables the module with an
# environmentFile, and a hand-started oneshot unit runs vicmap-run-scheduled as
# the service user to a real last-run.json. Graph and S3 are faked by mapping
# their hosts to 127.0.0.1, so the batch fails fast and offline: this proves
# the user, the state layout, the store symlink, the timer and one unit run
# (never a successful inbox read or download; that is the SC5 live run, 12-06).
#
# 12-05 extends it with the research flag: probe units built from the unmodified
# shared sandbox run real GDAL, pyogrio, PROJ and psycopg against a local
# PostgreSQL, and the unit, timer, state layout and operator access are read back
# from the booted system.
{ pkgs, lib, self }:

let
  # The probe runs under vicmap-python as the service user (nix/vm-probe.py).
  probeScript = ./vm-probe.py;
  fixture = ../tests/fixtures/Order_TRACER1.zip;

  # A oneshot built from the module's own sandbox attrset (D-217): the probe
  # runs under exactly the hardening of vicmap-database.service. Started by
  # hand, never wanted by anything.
  probeUnit = { config, description, mode, out, extra ? { } }: {
    inherit description;
    wantedBy = [ ];
    serviceConfig = config.services.vicmap-database.sandbox // {
      Type = "oneshot";
      ExecStart =
        "${config.services.vicmap-database.package}/bin/vicmap-python ${probeScript} "
        + "--mode ${mode} --out ${out} --fixture ${fixture}";
    } // extra;
  };

  # D-271 / research A8: the loader's runtime preflight against the provisioned
  # server, built exactly as batch.production_runtime builds its StagingPolicy.
  # argv[1] is the package's lib/vicmap-database, put on sys.path as
  # tomlLoadersScript does (vicmap-python unsets PYTHONPATH). The password comes
  # from the unit's environment under the wrapper; it is never printed.
  provisionPreflight = pkgs.writeText "provision-preflight.py" ''
    import os
    import sys
    from pathlib import Path

    sys.path.insert(0, sys.argv[1])

    import read_mailbox
    from vicmap_acquire import staging

    database = read_mailbox.load_database_config(Path("/var/lib/vicmap-database/vicmap.toml"))
    policy = staging.StagingPolicy(
        host=database.host,
        port=database.port,
        dbname=database.dbname,
        user=database.user,
        staging_schema=database.staging_schema,
        publish_schema=database.publish_schema,
        target_srid=database.target_srid,
        index_columns=database.index_columns,
        gt=database.gt,
        connect_timeout_seconds=database.connect_timeout_seconds,
        statement_timeout_seconds=database.statement_timeout_seconds,
        lock_timeout_seconds=database.lock_timeout_seconds,
    )
    staging.preflight_staging_privileges(policy, password=os.environ["VICMAP_DB_PASSWORD"])
    print("preflight ok")
  '';

  # Test-driver helpers both checks use (json, machine and state are defined by
  # the script that interpolates this).
  commonHelpers = ''
    def show(unit, *names):
        """systemctl show of one unit as a dict, read from the booted manager."""
        text = machine.succeed(f"systemctl show {unit} -p {','.join(names)}")
        return dict(line.split("=", 1) for line in text.splitlines() if "=" in line)

    def run_finished_lines():
        return [
            json.loads(line)
            for line in machine.succeed(
                "journalctl -u vicmap-database.service -o cat --no-pager"
            ).splitlines()
            if line.startswith("{") and '"event":"run_finished"' in line
        ]

    # SC3, value level. /run/planted-values holds the five secret values, one per
    # line, written inside the VM at runtime (never in a Nix string, so a store
    # path cannot hold them). Every scan below is fixed-string, pattern-file.
    planted = "/run/planted-values"

    def cmdline_hits():
        return int(machine.succeed(
            "cat /proc/[0-9]*/cmdline 2>/dev/null | tr '\\0' '\\n'"
            f" | grep -cF -f {planted} || true"
        ))

    def planted_scan(staged):
        """No planted value in unit text, state, properties, journal or argv.

        `staged` names the places that legitimately hold the values; they are
        the positive control that the pattern file really matches.
        """
        # An empty pattern would match every line: five non-empty lines exactly.
        assert machine.succeed(f"grep -c . {planted}").strip() == "5"
        assert machine.succeed(f"grep -vc . {planted} || true").strip() == "0"
        machine.succeed(f"grep -rlF -f {planted} {' '.join(staged)}")
        # Control for the argv scan: a process carrying a value must be seen.
        machine.succeed(f"(sh -c 'sleep 20; true' \"$(head -n 1 {planted})\" > /dev/null 2>&1 &)")
        assert cmdline_hits() >= 1, "the argv scan cannot see a planted value"
        machine.wait_until_succeeds(
            "test \"$(cat /proc/[0-9]*/cmdline 2>/dev/null | tr '\\0' '\\n'"
            f" | grep -cF -f {planted})\" = 0",
            timeout=60,
        )

        found = machine.succeed(
            f"grep -rlF -f {planted} /etc/systemd/system /etc/tmpfiles.d {state} || true"
        ).strip()
        assert found == "", found
        for label, command in (
            ("systemctl show", "systemctl show vicmap-database.service"),
            ("boot journal", "journalctl -b --no-pager"),
        ):
            hits = machine.succeed(f"{command} | grep -cF -f {planted} || true").strip()
            assert hits == "0", (label, hits)

        # argv while a hand run is alive (the wrapper puts the env in the unit).
        machine.succeed(
            "(vicmap-database python -c 'import time; time.sleep(30)' > /dev/null 2>&1 &)"
        )
        machine.wait_until_succeeds(
            "systemctl list-units --type=service --state=running --no-legend --full"
            " | grep -qF 'vicmap-database python'"
        )
        assert cmdline_hits() == 0, "a planted value is in an argv"
        machine.wait_until_succeeds(
            "test \"$(systemctl list-units --type=service --all --no-legend --full"
            " | grep -cF 'vicmap-database python')\" = 0",
            timeout=90,
        )
  '';
in
{
  vm = pkgs.testers.runNixOSTest {
    name = "vicmap-database-module";

    nodes.machine = { config, ... }: {
      imports = [ self.nixosModules.default ];

      services.vicmap-database = {
        enable = true;
        # A runtime path, written by the test below: no secret value exists in
        # any store path (T-12-04).
        environmentFile = "/run/keys/vicmap-database.env";
        # 13-RESEARCH Pitfall 8: this script starts the unit several times and
        # expects each failing start to return at once, so no retry chain.
        scheduler.retries = 0;
      };

      # Graph, the token endpoint and S3 resolve to this machine, where nothing
      # listens on 443, so the batch fails with a connection error at once.
      networking.hosts."127.0.0.1" = [
        "login.microsoftonline.com"
        "graph.microsoft.com"
        "s3.ap-southeast-2.amazonaws.com"
      ];

      # A local PostgreSQL for the psycopg probe: the vicmap_loader role may
      # connect to the vicmap database over loopback without a password (the
      # probe proves the sandbox lets psycopg connect, not authentication).
      services.postgresql = {
        enable = true;
        ensureDatabases = [ "vicmap" ];
        ensureUsers = [ { name = "vicmap_loader"; } ];
        authentication = "host vicmap vicmap_loader 127.0.0.1/32 trust";
      };

      # D-222: an operator is a member of the service group.
      users.users.alice.isNormalUser = true;
      services.vicmap-database.operators = [ "alice" ];

      # SC: the probe unit is the unmodified sandbox, so it is gating.
      systemd.services.vicmap-hardening-probe = probeUnit {
        inherit config;
        description = "vicmap-database hardening probe (unmodified sandbox)";
        mode = "gating";
        out = "/var/lib/vicmap-database/probe-gating.json";
      };
      # SCHED-F2: evidence only. The module never sets either directive.
      systemd.services.vicmap-hardening-probe-mdwe = probeUnit {
        inherit config;
        description = "vicmap-database hardening probe (MDWE and SystemCallFilter, non-gating)";
        mode = "gating";
        out = "/var/lib/vicmap-database/probe-mdwe.json";
        extra = {
          MemoryDenyWriteExecute = true;
          SystemCallFilter = [ "@system-service" "~@privileged" ];
        };
      };

      # D-217: the identity probe through the unit's own sandbox; the same probe
      # runs through the vicmap-database wrapper and the two must agree.
      systemd.services.vicmap-identity-probe = probeUnit {
        inherit config;
        description = "vicmap-database identity probe (unmodified sandbox)";
        mode = "identity";
        out = "/var/lib/vicmap-database/probe-identity-unit.json";
      };

      virtualisation.memorySize = 3072;
    };

    testScript = { nodes, ... }: ''
      import json
      import shlex

      state = "/var/lib/vicmap-database"
      probe = "${probeScript}"
      package = "${nodes.machine.services.vicmap-database.package}"

      ${commonHelpers}

      machine.wait_for_unit("multi-user.target")
      machine.wait_for_unit("postgresql.target")

      # MOD-02: the static user and group exist.
      machine.succeed("id vicmap-database")
      machine.succeed("getent group vicmap-database")

      # T-12-07: owner and mode are right BEFORE the unit has ever started, so
      # the state dir was never a root-owned 0755 parent.
      layout = machine.succeed(f"stat -c '%U:%G:%a' {state}").strip()
      assert layout == "vicmap-database:vicmap-database:750", layout
      drop = machine.succeed(f"stat -c '%U:%G:%a' {state}/drop").strip()
      assert drop == "vicmap-database:vicmap-database:2770", drop

      # MOD-03: the config is an immutable store file reached through a symlink.
      target = machine.succeed(f"readlink {state}/vicmap.toml").strip()
      assert target.startswith("/nix/store/"), target

      # D-225: the timer is armed as soon as the module is enabled.
      machine.succeed("systemctl is-active vicmap-database.timer")

      # T-12-06: a rebuild must not stop or restart a running cycle.
      unit = machine.succeed("cat /etc/systemd/system/vicmap-database.service")
      assert "X-RestartIfChanged=false" in unit.splitlines(), unit
      assert "X-StopIfChanged=false" in unit.splitlines(), unit

      # The unit has not run: neither boot nor the timer started it.
      machine.fail(f"test -e {state}/last-run.json")

      # The secrets, written at runtime: five random hex values, one
      # NAME=value line per required name, root-only (T-12-04).
      machine.succeed(r"""
      mkdir -p /run/keys
      umask 077
      for name in O365_AUTH_ID O365_AUTH_SECRET TENANT_ID VICMAP_DB_PASSWORD VICMAP_READER_PASSWORD; do
        printf '%s=%s\n' "$name" "$(head -c 24 /dev/urandom | od -An -tx1 | tr -d ' \n')"
      done > /run/keys/vicmap-database.env
      """)
      assert machine.succeed("stat -c '%U:%a' /run/keys/vicmap-database.env").strip() == "root:600"

      # One hand-started cycle. Graph is unreachable, so it must end non-zero.
      status, _ = machine.execute("systemctl start vicmap-database.service")
      assert status != 0, status

      last_run = json.loads(machine.succeed(f"cat {state}/last-run.json"))
      steps = {entry["step"]: entry["outcome"] for entry in last_run["steps"]}
      print("last-run steps:", steps)
      print("last-run failure_codes:", last_run["failure_codes"])
      assert last_run["schema_version"] == 1, last_run
      assert last_run["outcome"] == "failed", last_run
      assert last_run["exit_code"] == 1, last_run
      # Preflight passed (config through the symlink, secrets through
      # EnvironmentFile), so the first step actually ran.
      assert last_run["steps"][0]["step"] == "retention", last_run["steps"]
      assert last_run["steps"][0]["outcome"] != "not_run", last_run["steps"]

      # MOD-07: the service user wrote it, not root.
      owner = machine.succeed(f"stat -c %U {state}/last-run.json").strip()
      assert owner == "vicmap-database", owner

      # Exactly one run_finished line reached the journal.
      count = machine.succeed(
          r"""journalctl -u vicmap-database.service -o cat | grep -cF '"event":"run_finished"' || true"""
      ).strip()
      assert count == "1", count

      # MOD-07 / MOD-05 / D-234: the properties PID 1 reports for the unit.
      unit_props = show(
          "vicmap-database.service",
          "Type", "User", "Group", "UMask", "ProtectSystem", "NoNewPrivileges",
          "RestrictAddressFamilies", "TimeoutStartUSec", "LogRateLimitIntervalUSec",
          "StateDirectory", "WorkingDirectory",
      )
      print("unit properties:", unit_props)
      assert unit_props["Type"] == "oneshot", unit_props
      assert unit_props["User"] == "vicmap-database", unit_props
      assert unit_props["Group"] == "vicmap-database", unit_props
      assert unit_props["UMask"] == "0027", unit_props
      assert unit_props["ProtectSystem"] == "strict", unit_props
      assert unit_props["NoNewPrivileges"] == "yes", unit_props
      assert set(unit_props["RestrictAddressFamilies"].split()) == {
          "AF_UNIX", "AF_INET", "AF_INET6"
      }, unit_props
      assert unit_props["TimeoutStartUSec"] == "4h", unit_props
      assert unit_props["LogRateLimitIntervalUSec"] == "0", unit_props
      assert unit_props["StateDirectory"] == "vicmap-database", unit_props
      assert unit_props["WorkingDirectory"] == state, unit_props
      ordering = show("vicmap-database.service", "After", "Wants")
      for key in ("After", "Wants"):
          for target in ("network-online.target", "postgresql.target"):
              assert target in ordering[key].split(), (key, target, ordering)

      timer_props = show("vicmap-database.timer", "Persistent", "TimersCalendar")
      print("timer properties:", timer_props)
      assert timer_props["Persistent"] == "yes", timer_props
      assert "*-*-* 02:00:00" in timer_props["TimersCalendar"], timer_props

      # The research flag: the unit's own sandbox, unmodified, with the real
      # GDAL, pyogrio, PROJ (vendored grid) and psycopg (local PostgreSQL).
      machine.succeed("systemctl start vicmap-hardening-probe.service")
      gating = json.loads(machine.succeed(f"cat {state}/probe-gating.json"))
      print("gating probe:", gating)
      assert gating == {name: "ok" for name in ("ogrinfo", "pyogrio", "pyproj", "psycopg")}, gating

      # SCHED-F2: the same four checks with MemoryDenyWriteExecute and a
      # SystemCallFilter. Evidence for a later decision; never asserted on.
      mdwe_status, _ = machine.execute("systemctl start vicmap-hardening-probe-mdwe.service")
      mdwe_text = machine.execute(f"cat {state}/probe-mdwe.json")[1].strip()
      mdwe_result = json.dumps(json.loads(mdwe_text), sort_keys=True) if mdwe_text else "absent"
      applied = show(
          "vicmap-hardening-probe-mdwe.service", "MemoryDenyWriteExecute", "SystemCallFilter"
      )
      print(f"SCHED-F2 probe: start status {mdwe_status}, result {mdwe_result}")
      print("SCHED-F2 probe: applied", applied["MemoryDenyWriteExecute"], applied["SystemCallFilter"][:60])
      print("SCHED-F2 probe journal:", machine.execute(
          "journalctl -u vicmap-hardening-probe-mdwe.service -o cat --no-pager | tail -n 12")[1])

      # D-232: standing.json and report files are group-readable, last-run.json
      # stays world-readable.
      assert machine.succeed(f"stat -c %a {state}/last-run.json").strip() == "644"
      assert machine.succeed(f"stat -c %a {state}/standing.json").strip() == "640"
      machine.succeed(
          f"if [ -d {state}/reports ]; then test -z \"$(find {state}/reports -type f ! -perm 0640)\"; fi"
      )

      # D-222: an operator reads the state as herself, uses the drop folder (the
      # setgid directory gives the file the service group), and cannot write to
      # the state root.
      machine.succeed(f"su alice -c 'cat {state}/last-run.json {state}/standing.json > /dev/null'")
      machine.succeed(f"su alice -c 'touch {state}/drop/alice-probe'")
      group = machine.succeed(f"stat -c %G {state}/drop/alice-probe").strip()
      assert group == "vicmap-database", group
      machine.fail(f"su alice -c 'touch {state}/alice-denied'")
      machine.succeed(f"su alice -c 'rm {state}/drop/alice-probe'")

      # MOD-03 idempotency: a second tmpfiles run changes nothing.
      def layout_snapshot():
          return machine.succeed(
              f"readlink {state}/vicmap.toml; stat -c '%n %U:%G:%a' {state} {state}/drop"
          )

      before = layout_snapshot()
      machine.succeed("systemd-tmpfiles --create")
      after = layout_snapshot()
      assert before == after, (before, after)

      # D-217: the wrapper's transient unit has the unit's security context. The
      # same identity probe runs through both; every field except the secret
      # environment entries must be equal (research A2 and Pitfall 5).
      machine.succeed("systemctl start vicmap-identity-probe.service")
      machine.succeed(
          f"vicmap-database python {probe} --mode identity --out {state}/probe-identity-wrapper.json"
      )
      by_unit = json.loads(machine.succeed(f"cat {state}/probe-identity-unit.json"))
      by_wrapper = json.loads(machine.succeed(f"cat {state}/probe-identity-wrapper.json"))
      print("identity (unit):", json.dumps(by_unit, sort_keys=True))
      print("identity (wrapper):", json.dumps(by_wrapper, sort_keys=True))
      unit_secrets = by_unit.pop("secret_env_sha256")
      wrapper_secrets = by_wrapper.pop("secret_env_sha256")
      assert by_unit == by_wrapper, (by_unit, by_wrapper)
      # Same secret source, same five values (a hash, never the value).
      assert unit_secrets == wrapper_secrets, (unit_secrets, wrapper_secrets)
      assert all(unit_secrets.values()), unit_secrets
      service_uid = int(machine.succeed("id -u vicmap-database"))
      service_gid = int(machine.succeed("id -g vicmap-database"))
      assert by_unit["uid"] == service_uid and by_unit["gid"] == service_gid, by_unit
      assert by_unit["umask"] == "0027", by_unit
      assert by_unit["NoNewPrivs"] == "1", by_unit
      assert set(by_unit[name] for name in ("CapBnd", "CapEff", "CapPrm")) == {"0" * 16}, by_unit
      assert by_unit["Seccomp"] == "2", by_unit
      assert by_unit["etc_writable"] is False and by_unit["etc_mounted_read_only"] is True, by_unit
      assert by_unit["state_dir_writable"] is True, by_unit
      assert by_unit["home_listable"] is False, by_unit
      assert by_unit["cwd"] == state, by_unit

      # D-220 / D-235: exit status passes through; the python subcommand and the
      # CLIs behave; prune-artifacts defaults to list mode.
      status, _ = machine.execute("vicmap-database python -c 'raise SystemExit(7)'")
      assert status == 7, status
      assert "--config" in machine.succeed("vicmap-database run-scheduled --help")
      pruned = machine.succeed("vicmap-database prune-artifacts 2>&1")
      retention = [
          json.loads(line)
          for line in pruned.splitlines()
          if line.startswith("{") and '"artifact_retention_finished"' in line
      ]
      assert len(retention) == 1 and retention[0]["mode"] == "list", pruned

      # D-218 / D-219: refusals start nothing. The wrapper names its transient
      # unit after the subcommand, so count the journal lines that carry it.
      def started(text):
          return int(machine.succeed(
              f"journalctl --no-pager -o cat | grep -cF {shlex.quote(text)} || true"
          ))

      before = started("vicmap-database show-audit")
      status, _ = machine.execute("vicmap-database show-audit --conf /etc/passwd")
      assert status == 2, status
      assert started("vicmap-database show-audit") == before
      status, _ = machine.execute("su alice -c 'vicmap-database show-audit'")
      assert status == 2, status
      assert started("vicmap-database show-audit") == before

      # Files made by a hand run belong to the service user, never root.
      machine.succeed(
          "vicmap-database python -c \"open('/var/lib/vicmap-database/handrun-probe', 'w').close()\""
      )
      owner = machine.succeed(f"stat -c %U:%G {state}/handrun-probe").strip()
      assert owner == "vicmap-database:vicmap-database", owner

      # D-222: the scheduled ingest reads and deletes a zip an operator dropped
      # with her default umask, as the service user, inside the sandbox.
      machine.succeed(f"su alice -c 'touch {state}/drop/Order_ABC123.zip'")
      machine.succeed(
          "vicmap-database python -c \"import os; p = '/var/lib/vicmap-database/drop/Order_ABC123.zip'; "
          "open(p, 'rb').read(); os.unlink(p)\""
      )
      machine.fail(f"test -e {state}/drop/Order_ABC123.zip")

      # RUN-05 concurrency, D-230 end to end: while a hand run holds
      # runs/.batch.lock the timer's unit stands down and touches no state file.
      holder = (
          "import pathlib, sys, time\n"
          f"sys.path.insert(0, '{package}/lib/vicmap-database')\n"
          "from vicmap_acquire.runlock import acquire_run_lock\n"
          f"lock = acquire_run_lock(pathlib.Path('{state}/runs'))\n"
          "print('held', flush=True)\n"
          "deadline = time.time() + 300\n"
          f"while time.time() < deadline and not pathlib.Path('{state}/release-holder').exists():\n"
          "    time.sleep(0.5)\n"
          "print('released', flush=True)\n"
      )
      machine.succeed(
          f"(vicmap-database python -c {shlex.quote(holder)} > /tmp/holder.log 2>&1 &)"
      )
      machine.wait_until_succeeds("grep -q held /tmp/holder.log")

      def digests():
          return machine.succeed(
              f"sha256sum {state}/last-run.json {state}/standing.json"
          )

      digests_before = digests()
      finished_before = len(run_finished_lines())
      machine.succeed("systemctl start vicmap-database.service")
      machine.wait_until_succeeds(
          f"test \"$(journalctl -u vicmap-database.service -o cat --no-pager"
          f" | grep -cF '\"event\":\"run_finished\"')\" = {finished_before + 1}"
      )
      finished_after = run_finished_lines()
      assert len(finished_after) == finished_before + 1, finished_after
      assert finished_after[-1]["outcome"] == "skipped_lock_held", finished_after[-1]
      assert digests() == digests_before, (digests_before, digests())

      # Release the holder through the wrapper, wait for it, then clean up.
      machine.succeed(
          "vicmap-database python -c \"open('/var/lib/vicmap-database/release-holder', 'w').close()\""
      )
      machine.wait_until_succeeds("grep -q released /tmp/holder.log")
      machine.wait_until_succeeds(
          "test \"$(systemctl list-units --type=service --all --no-legend --full"
          " | grep -cF 'vicmap-database python')\" = 0"
      )
      machine.succeed(
          "vicmap-database python -c \"import os; "
          "[os.unlink('/var/lib/vicmap-database/' + n) for n in ('release-holder', 'handrun-probe')]\""
      )

      # No hand run left a root-owned file; the tmpfiles symlink is the only
      # root-owned entry (and it is a link).
      roots = machine.succeed(f"find {state} -user root ! -type l").strip()
      assert roots == "", roots

      # SC3 for the default source: the five values come from the runtime
      # environment file and appear nowhere they must not.
      machine.succeed("umask 077; cut -d= -f2- /run/keys/vicmap-database.env > /run/planted-values")
      planted_scan(["/run/keys"])
    '';
  };

  # CRED-01 / D-226 at runtime: the opnix path. The stub stands in for opnix's
  # service (nix/opnix-stub.nix); the unit loads the five files through
  # LoadCredential= and vicmap-with-secrets exports the five names.
  vm-opnix = pkgs.testers.runNixOSTest {
    name = "vicmap-database-opnix";

    nodes.machine = { ... }: {
      imports = [ self.nixosModules.default ./opnix-stub.nix ];

      services.onepassword-secrets.enable = true;
      services.vicmap-database = {
        enable = true;
        opnix.enable = true;
        # 13-RESEARCH Pitfall 8: each failing start must return at once.
        scheduler.retries = 0;
      };

      networking.hosts."127.0.0.1" = [
        "login.microsoftonline.com"
        "graph.microsoft.com"
        "s3.ap-southeast-2.amazonaws.com"
      ];

      virtualisation.memorySize = 2048;
    };

    testScript = ''
      import json

      state = "/var/lib/vicmap-database"
      probe = "${probeScript}"

      ${commonHelpers}

      # The env name each credential must reach; written out here, independent
      # of nix/secrets.nix, so a misaligned pair in the module cannot hide.
      pairs = [
          ("O365_AUTH_ID", "vicmapDatabaseO365AuthId"),
          ("O365_AUTH_SECRET", "vicmapDatabaseO365AuthSecret"),
          ("TENANT_ID", "vicmapDatabaseTenantId"),
          ("VICMAP_DB_PASSWORD", "vicmapDatabaseDbPassword"),
          ("VICMAP_READER_PASSWORD", "vicmapDatabaseReaderPassword"),
      ]
      credential_ids = " ".join(credential for _, credential in pairs)

      machine.wait_for_unit("multi-user.target")
      machine.wait_for_unit("opnix-secrets.service")

      # (a) Stage five random values inside the VM. The O365_AUTH_SECRET one holds
      # a space, a double quote, a single quote and the literal text $HOME, each
      # file ends in a newline, and all five go to the pattern file for SC3.
      machine.succeed(
          "mkdir -p /run/opnix-stub; umask 077; "
          f"for id in {credential_ids}; do "
          "head -c 24 /dev/urandom | od -An -tx1 | tr -d ' \\n' > /run/opnix-stub/$id; "
          "if [ \"$id\" = vicmapDatabaseO365AuthSecret ]; then "
          "printf '%s' ' \" ' >> /run/opnix-stub/$id; printf '%s' \"'\" >> /run/opnix-stub/$id; "
          "printf '%s' ' $HOME' >> /run/opnix-stub/$id; fi; "
          "echo >> /run/opnix-stub/$id; done; "
          f"for id in {credential_ids}; do cat /run/opnix-stub/$id; done > /run/planted-values"
      )
      machine.succeed("systemctl restart opnix-secrets.service")
      machine.succeed("test \"$(stat -c %U:%a /var/lib/opnix/secrets/vicmapDatabaseTenantId)\" = root:600")

      status, _ = machine.execute("systemctl start vicmap-database.service")
      assert status != 0, status
      last_run = json.loads(machine.succeed(f"cat {state}/last-run.json"))
      steps = {entry["step"]: entry["outcome"] for entry in last_run["steps"]}
      print("opnix last-run steps:", steps)
      assert last_run["outcome"] == "failed", last_run
      assert last_run["steps"][0]["step"] == "retention", last_run["steps"]
      assert last_run["steps"][0]["outcome"] != "not_run", last_run["steps"]

      ordering = show("vicmap-database.service", "After", "Wants")
      for key in ("After", "Wants"):
          assert "opnix-secrets.service" in ordering[key].split(), (key, ordering)
      # opnix never pulls, binds or stops our unit (the reverse WantedBy/Before
      # edges exist because our unit orders after it).
      opnix_edges = show(
          "opnix-secrets.service",
          "Wants", "Requires", "Requisite", "BindsTo", "PartOf", "ConsistsOf", "Upholds",
      )
      assert not any("vicmap-database" in value for value in opnix_edges.values()), opnix_edges

      machine.succeed(
          f"vicmap-database python {probe} --mode identity --out {state}/probe-identity-wrapper.json"
      )
      hashes = json.loads(
          machine.succeed(f"cat {state}/probe-identity-wrapper.json")
      )["secret_env_sha256"]
      for env_name, credential in pairs:
          expected = machine.succeed(
              f"printf %s \"$(cat /run/opnix-stub/{credential})\" | sha256sum | cut -d' ' -f1"
          ).strip()
          assert hashes[env_name] == expected, (env_name, hashes[env_name], expected)
      print("opnix encoding: five env names equal the stripped file content")

      # (b) An empty credential file leaves its name unset: preflight fails closed.
      machine.succeed("truncate -s 0 /run/opnix-stub/vicmapDatabaseTenantId")
      machine.succeed("systemctl restart opnix-secrets.service")
      status, _ = machine.execute("systemctl start vicmap-database.service")
      assert status != 0, status
      newest = run_finished_lines()[-1]
      assert newest["outcome"] == "preflight_failed", newest
      assert newest["failure_codes"] == ["secrets_missing"], newest
      last_run = json.loads(machine.succeed(f"cat {state}/last-run.json"))
      assert last_run["outcome"] == "preflight_failed", last_run
      assert last_run["failure_codes"] == ["secrets_missing"], last_run
      print("opnix empty credential: preflight_failed with", last_run["failure_codes"])

      # (c) A missing credential file. Count first, so the (b) line cannot be
      # mistaken for a new one.
      count_before = len(run_finished_lines())
      machine.succeed(
          "rm -f /run/opnix-stub/vicmapDatabaseTenantId /var/lib/opnix/secrets/vicmapDatabaseTenantId"
      )
      machine.succeed("systemctl restart opnix-secrets.service")
      machine.fail("test -e /var/lib/opnix/secrets/vicmapDatabaseTenantId")
      status, _ = machine.execute("systemctl start vicmap-database.service")
      assert status != 0, status
      machine.sleep(2)
      props = show("vicmap-database.service", "ExecMainStatus", "Result")
      lines = run_finished_lines()
      if len(lines) == count_before and props["ExecMainStatus"] == "243":
          observed = "credential setup failed before ExecStart (ExecMainStatus 243)"
      elif (
          len(lines) == count_before + 1
          and lines[-1]["outcome"] == "preflight_failed"
          and "secrets_missing" in lines[-1]["failure_codes"]
      ):
          observed = "preflight_failed with secrets_missing"
      else:
          raise AssertionError((count_before, lines[count_before:], props))
      print("opnix missing credential: observed failure path:", observed, props)

      # Put the credential back for the value-level scan.
      machine.succeed(
          "umask 077; head -c 24 /dev/urandom | od -An -tx1 | tr -d ' \\n' > /run/opnix-stub/vicmapDatabaseTenantId;"
          " echo >> /run/opnix-stub/vicmapDatabaseTenantId;"
          f" for id in {credential_ids}; do cat /run/opnix-stub/$id; done > /run/planted-values"
      )
      machine.succeed("systemctl restart opnix-secrets.service")
      machine.execute("systemctl start vicmap-database.service")

      # (d) SC3, value level, for the opnix source.
      planted_scan(["/run/opnix-stub", "/var/lib/opnix/secrets"])
    '';
  };

  # MOD-06 / NOTIF-02 / D-244 / D-245 at runtime: bounded retries, then one
  # OnFailure= start of the real notifier on the pinned systemd. Graph is
  # unreachable, so every attempt fails fast and the send itself fails: the VM
  # proves the trigger, the single run and the failed-send path, never a
  # delivered email (that is 13-01's fake-account tests and 13-06's live send).
  vm-notify = pkgs.testers.runNixOSTest {
    name = "vicmap-database-notify";

    nodes.machine = { ... }: {
      imports = [ self.nixosModules.default ];

      services.vicmap-database = {
        enable = true;
        environmentFile = "/run/keys/vicmap-database.env";
        # The window (15 min) exceeds the chain: three fast attempts and two
        # 2 s delays (13-RESEARCH Pitfall 2).
        scheduler = {
          retries = 2;
          retryDelay = "2s";
          retryWindow = "15min";
          timeout = "120s";
        };
        notify = {
          enable = true;
          recipients = [ "operator@example.invalid" ];
          label = "vm-test";
        };
      };

      networking.hosts."127.0.0.1" = [
        "login.microsoftonline.com"
        "graph.microsoft.com"
        "s3.ap-southeast-2.amazonaws.com"
      ];

      # D-245: two test-only commands, reached only through the runtime drop-in
      # the script writes, never by the module. Both record each start.
      environment.systemPackages = [
        # Exits 143 on SIGTERM, as run_scheduled does after forwarding it.
        (pkgs.writeShellScriptBin "vicmap-test-hang-term" ''
          echo start >> /var/lib/vicmap-database/hang-starts
          trap 'exit 143' TERM
          sleep 1000 &
          wait $!
        '')
        # Ignores SIGTERM, so only SIGKILL after TimeoutStopSec ends it.
        (pkgs.writeShellScriptBin "vicmap-test-hang-ignore" ''
          echo start >> /var/lib/vicmap-database/hang-starts
          trap "" TERM
          while true; do sleep 1; done
        '')
      ];

      virtualisation.memorySize = 2048;
    };

    testScript = ''
      import json

      state = "/var/lib/vicmap-database"

      ${commonHelpers}

      def notify_lines():
          return [
              json.loads(line)
              for line in machine.succeed(
                  "journalctl -u vicmap-database-notify.service -o cat --no-pager"
              ).splitlines()
              if line.startswith("{") and '"event":"notify_finished"' in line
          ]

      machine.wait_for_unit("multi-user.target")

      machine.succeed(r"""
      mkdir -p /run/keys
      umask 077
      for name in O365_AUTH_ID O365_AUTH_SECRET TENANT_ID VICMAP_DB_PASSWORD VICMAP_READER_PASSWORD; do
        printf '%s=%s\n' "$name" "$(head -c 24 /dev/urandom | od -An -tx1 | tr -d ' \n')"
      done > /run/keys/vicmap-database.env
      """)

      unit = machine.succeed("cat /etc/systemd/system/vicmap-database.service")
      for line in (
          "OnFailure=vicmap-database-notify.service",
          "Restart=on-failure",
          "RestartMode=direct",
          "StartLimitBurst=3",
      ):
          assert line in unit.splitlines(), (line, unit)

      # Scenario A (MOD-06, D-244, D-240): three attempts, then one notification.
      machine.succeed("systemctl start --no-block vicmap-database.service")
      machine.wait_until_succeeds(
          "journalctl -u vicmap-database-notify.service -o cat --no-pager"
          " | grep -cF '\"event\":\"notify_finished\"' | grep -qx 1",
          timeout=600,
      )
      machine.sleep(10)
      lines = notify_lines()
      assert len(lines) == 1, lines
      finished = run_finished_lines()
      print("scenario A run_finished outcomes:", [entry.get("outcome") for entry in finished])
      assert len(finished) == 3, finished

      service = show("vicmap-database.service", "Result", "ActiveState")
      print("scenario A service:", service)
      assert service["Result"] == "start-limit-hit", service
      assert service["ActiveState"] == "failed", service

      notified = lines[0]
      print("scenario A notify_finished:", notified)
      assert notified["outcome"] == "failed", notified
      assert notified["failure_code"] == "notify_send_failed", notified
      assert notified["record_state"] == "fresh", notified
      assert notified["systemd_result"] == "start-limit-hit", notified

      unit_notify = show(
          "vicmap-database-notify.service", "OnFailure", "Restart", "User", "Result"
      )
      print("scenario A notify unit:", unit_notify)
      assert unit_notify["OnFailure"] == "", unit_notify
      assert unit_notify["Restart"] == "no", unit_notify
      assert unit_notify["User"] == "vicmap-database", unit_notify
      assert unit_notify["Result"] == "exit-code", unit_notify

      # D-249: only a confirmed send writes de-dup state, and none can succeed here.
      machine.succeed(f"test ! -e {state}/notify-state.json")

      last_run = json.loads(machine.succeed(f"cat {state}/last-run.json"))
      props = show("vicmap-database.service", "InvocationID", "NRestarts")
      print("scenario A last-run invocation_id:", last_run.get("invocation_id"))
      print("scenario A service InvocationID/NRestarts:", props)

      # Between scenarios: clear the failed state and the start-limit counter, forget
      # the hang starts, and replace only ExecStart and the timeouts through a
      # runtime drop-in. Restart*, StartLimit* and OnFailure stay the module's.
      dropin_dir = "/run/systemd/system/vicmap-database.service.d"

      def scenario(exec_start, timeout_start, extra=""):
          machine.succeed(
              "systemctl reset-failed vicmap-database.service vicmap-database-notify.service;"
              f" rm -f {state}/hang-starts; mkdir -p {dropin_dir}"
          )
          machine.succeed(
              f"printf '[Service]\\nExecStart=\\nExecStart={exec_start}\\n"
              f"TimeoutStartSec={timeout_start}\\n{extra}' > {dropin_dir}/50-test.conf"
          )
          machine.succeed("systemctl daemon-reload")

      def hang_starts():
          return int(machine.succeed(f"cat {state}/hang-starts | wc -l").strip())

      # Scenario B (D-245, D-241): a hang that exits 143 on SIGTERM is never retried.
      scenario("/run/current-system/sw/bin/vicmap-test-hang-term", "10s")
      machine.succeed("systemctl start --no-block vicmap-database.service")
      machine.wait_until_succeeds("test \"$(journalctl -u vicmap-database-notify.service -o cat --no-pager"
                                  " | grep -cF '\"event\":\"notify_finished\"')\" = 2", timeout=300)
      machine.sleep(10)
      assert len(notify_lines()) == 2, notify_lines()
      assert hang_starts() == 1, hang_starts()
      service = show("vicmap-database.service", "Result", "ExecMainCode", "ExecMainStatus")
      print("scenario B service:", service)
      assert service["Result"] == "timeout", service
      timeout_notice = notify_lines()[1]
      print("scenario B notify_finished:", timeout_notice)
      assert timeout_notice["systemd_result"] == "timeout", timeout_notice
      assert timeout_notice["record_state"] == "stale", timeout_notice

      # Scenario C (D-245): a hang that ignores SIGTERM is SIGKILLed and not retried.
      scenario("/run/current-system/sw/bin/vicmap-test-hang-ignore", "10s", "TimeoutStopSec=3s\\n")
      machine.succeed("systemctl start --no-block vicmap-database.service")
      machine.wait_until_succeeds("test \"$(journalctl -u vicmap-database-notify.service -o cat --no-pager"
                                  " | grep -cF '\"event\":\"notify_finished\"')\" = 3", timeout=300)
      machine.sleep(10)
      assert len(notify_lines()) == 3, notify_lines()
      assert hang_starts() == 1, hang_starts()
      service = show("vicmap-database.service", "Result", "ExecMainCode", "ExecMainStatus")
      print("scenario C service:", service)
      assert service["Result"] == "timeout", service
      killed_notice = notify_lines()[2]
      print("scenario C notify_finished:", killed_notice)
      assert killed_notice["systemd_result"] == "timeout", killed_notice
      assert killed_notice["record_state"] == "stale", killed_notice

      # Scenario D (OPS-05): a run that succeeds starts no notify unit.
      scenario("/run/current-system/sw/bin/true", "10s")
      machine.succeed("systemctl start vicmap-database.service")
      assert show("vicmap-database.service", "Result")["Result"] == "success"
      machine.sleep(10)
      assert len(notify_lines()) == 3, notify_lines()
      print("scenario D notify count unchanged:", len(notify_lines()))

      machine.succeed(f"rm -f {dropin_dir}/50-test.conf; systemctl daemon-reload")
    '';
  };

  # D-269 / D-270 / D-271 at runtime: the optional local provisioning unit on a
  # fresh PostGIS server with no ensureDatabases and no ensureUsers. Graph and S3
  # are faked as in vm-notify, so a scheduled start fails fast after provisioning.
  vm-provision = pkgs.testers.runNixOSTest {
    name = "vicmap-database-provision";

    nodes.machine = { ... }: {
      imports = [ self.nixosModules.default ];

      # D-270: no ensureDatabases or ensureUsers; the repository SQL creates
      # everything. log_statement = all makes the server log a password leak
      # visible to the scan (D-265).
      services.postgresql = {
        enable = true;
        extensions = ps: [ ps.postgis ps.system_stats ];
        settings = {
          log_statement = "all";
          log_min_duration_statement = 0;
        };
        authentication = ''
          host vicmap vicmap_loader 127.0.0.1/32 scram-sha-256
          host vicmap vicmap_reader 127.0.0.1/32 scram-sha-256
        '';
      };

      services.vicmap-database = {
        enable = true;
        environmentFile = "/run/keys/vicmap-database.env";
        provision.enable = true;
        scheduler.retries = 0;
        notify = {
          enable = true;
          recipients = [ "operator@example.invalid" ];
          label = "vm-provision";
        };
      };

      networking.hosts."127.0.0.1" = [
        "login.microsoftonline.com"
        "graph.microsoft.com"
        "s3.ap-southeast-2.amazonaws.com"
      ];

      virtualisation.memorySize = 2048;
    };

    testScript = { nodes, ... }: ''
      import json
      import shlex

      state = "/var/lib/vicmap-database"
      snapshot_sql = "${./provision-snapshot.sql}"
      package = "${nodes.machine.services.vicmap-database.package}"
      preflight = "${provisionPreflight}"

      ${commonHelpers}

      def provision_lines():
          return [
              line
              for line in machine.succeed(
                  "journalctl -u vicmap-database-provision.service -o cat --no-pager"
              ).splitlines()
              if line.startswith("vicmap-provision-db: provisioned")
          ]

      def snapshot():
          return machine.succeed(f"sudo -u postgres psql -X -At -d vicmap -f {snapshot_sql}")

      machine.wait_for_unit("multi-user.target")
      machine.wait_for_unit("postgresql.target")

      machine.succeed(r"""
      mkdir -p /run/keys
      umask 077
      for name in O365_AUTH_ID O365_AUTH_SECRET TENANT_ID VICMAP_DB_PASSWORD VICMAP_READER_PASSWORD; do
        printf '%s=%s\n' "$name" "$(head -c 24 /dev/urandom | od -An -tx1 | tr -d ' \n')"
      done > /run/keys/vicmap-database.env
      """)

      # A fresh server: no vicmap database yet (D-270).
      rows = machine.succeed(
          "sudo -u postgres psql -X -At -d postgres -c \"SELECT count(*) FROM pg_database WHERE datname = 'vicmap'\""
      ).strip()
      assert rows == "0", rows

      # D-269: the main unit requires and orders after the provision unit; the
      # timer starts only the main unit.
      unit = machine.succeed("cat /etc/systemd/system/vicmap-database.service").splitlines()
      provision = "vicmap-database-provision.service"
      for key in ("Requires", "After"):
          assert any(
              line.startswith(key + "=") and provision in line.split("=", 1)[1].split()
              for line in unit
          ), (key, unit)
      timer = machine.succeed("cat /etc/systemd/system/vicmap-database.timer")
      assert "provision" not in timer, timer
      machine.succeed("systemctl is-enabled vicmap-database.timer || systemctl is-active vicmap-database.timer")
      machine.fail("systemctl is-active vicmap-database-provision.service")

      # First run creates everything; a second run is a no-op by catalog snapshot.
      machine.succeed("systemctl start vicmap-database-provision.service")
      first = snapshot()
      assert "vicmap_loader" in first and "vicmap_audit" in first, first
      machine.succeed("systemctl start vicmap-database-provision.service")
      assert snapshot() == first
      hand_runs = len(provision_lines())
      print("provision_lines after two hand starts:", hand_runs)
      assert hand_runs == 2, hand_runs

      # Every start of the scheduled unit re-applies provisioning first. Graph is
      # offline, so the run itself fails, but it did start after provisioning.
      status, _ = machine.execute("systemctl start vicmap-database.service")
      assert status != 0, status
      service_runs = len(provision_lines())
      print("provision_lines after the service start:", service_runs)
      assert service_runs == 3, service_runs
      assert len(run_finished_lines()) == 1, run_finished_lines()
      assert snapshot() == first
      print("snapshot equal after three provision runs:", snapshot() == first)

      # D-271 / research A8: the loader's runtime preflight passes as vicmap_loader
      # over 127.0.0.1 with the provisioned password, through the wrapper under the
      # unit's sandbox; the reader logs in the same way.
      out = machine.succeed(
          f"vicmap-database python {preflight} {package}/lib/vicmap-database"
      )
      assert "preflight ok" in out, out
      reader = (
          "import os, psycopg\n"
          "c = psycopg.connect(host='127.0.0.1', dbname='vicmap', user='vicmap_reader',"
          " password=os.environ['VICMAP_READER_PASSWORD'], connect_timeout=10)\n"
          "print(c.execute('SELECT 1').fetchone()[0])\n"
      )
      assert machine.succeed(f"vicmap-database python -c {shlex.quote(reader)}").strip() == "1"

      # D-266 / D-269 / research A4: a planted drift stops provisioning before any
      # change, the scheduled run never starts and the failure email unit runs once.
      def notify_lines():
          return [
              json.loads(line)
              for line in machine.succeed(
                  "journalctl -u vicmap-database-notify.service -o cat --no-pager"
              ).splitlines()
              if line.startswith("{") and '"event":"notify_finished"' in line
          ]

      finished = len(run_finished_lines())
      notified = len(notify_lines())
      machine.succeed(
          "sudo -u postgres psql -X -At -d postgres -c 'ALTER ROLE vicmap_loader SUPERUSER'"
      )
      before_drift = snapshot()
      status, _ = machine.execute("systemctl start vicmap-database.service")
      assert status != 0, status
      provision_state = show("vicmap-database-provision.service", "Result", "ActiveState")
      print("drift: provision unit", provision_state)
      assert provision_state["Result"] == "exit-code", provision_state
      journal = machine.succeed(
          "journalctl -u vicmap-database-provision.service -o cat --no-pager"
      )
      drift_lines = [line for line in journal.splitlines() if "drift:" in line]
      print("drift journal line:", drift_lines)
      assert drift_lines and all("vicmap_loader" in line for line in drift_lines), journal
      assert snapshot() == before_drift
      assert len(run_finished_lines()) == finished, run_finished_lines()

      machine.wait_until_succeeds(
          "journalctl -u vicmap-database-notify.service -o cat --no-pager"
          f" | grep -cF '\"event\":\"notify_finished\"' | grep -qx {notified + 1}",
          timeout=120,
      )
      machine.sleep(10)
      lines = notify_lines()
      assert len(lines) == notified + 1, lines
      print("drift notify_finished:", lines[-1])
      print("drift main unit:", show("vicmap-database.service", "Result", "ActiveState"))

      machine.succeed(
          "sudo -u postgres psql -X -At -d postgres -c 'ALTER ROLE vicmap_loader NOSUPERUSER'"
      )
      machine.succeed(
          "systemctl reset-failed vicmap-database.service"
          " vicmap-database-provision.service vicmap-database-notify.service"
      )
      machine.succeed("systemctl start vicmap-database-provision.service")
      assert snapshot() == first

      # D-265 / MOD-04: no planted value in any log, argv, unit file or state file,
      # with log_statement = all on the server. The positive control: the audit v2
      # session was logged, so statement logging was really on.
      machine.succeed("umask 077; cut -d= -f2- /run/keys/vicmap-database.env > /run/planted-values")
      props = show("vicmap-database-provision.service", "UnsetEnvironment")
      for name in ("O365_AUTH_ID", "O365_AUTH_SECRET", "TENANT_ID"):
          assert name in props["UnsetEnvironment"].split(), props
      machine.succeed(
          "journalctl -u postgresql.service -o cat --no-pager"
          " | grep -F 'CREATE TABLE IF NOT EXISTS vicmap_audit.orders'"
      )
      planted_scan(["/run/keys"])
    '';
  };
}
