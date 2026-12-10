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

      virtualisation.memorySize = 3072;
    };

    testScript = ''
      import json

      state = "/var/lib/vicmap-database"

      machine.wait_for_unit("multi-user.target")
      machine.wait_for_unit("postgresql.target")

      def show(unit, *names):
          """systemctl show of one unit as a dict, read from the booted manager."""
          text = machine.succeed(f"systemctl show {unit} -p {','.join(names)}")
          return dict(line.split("=", 1) for line in text.splitlines() if "=" in line)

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
    '';
  };
}
