# MOD-01 / MOD-02 / MOD-07 / PKG-03: the NixOS VM test. A function of
# { pkgs, lib, self } returning the checks that need a booted machine.
#
# The tracer: one VM imports nixosModules.default, enables the module with an
# environmentFile, and a hand-started oneshot unit runs vicmap-run-scheduled as
# the service user to a real last-run.json. Graph and S3 are faked by mapping
# their hosts to 127.0.0.1, so the batch fails fast and offline: this proves
# the user, the state layout, the store symlink, the timer and one unit run
# (never a successful inbox read or download; that is the SC5 live run, 12-06).
{ pkgs, lib, self }:

{
  vm = pkgs.testers.runNixOSTest {
    name = "vicmap-database-module";

    nodes.machine = { ... }: {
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

      virtualisation.memorySize = 2048;
    };

    testScript = ''
      import json

      state = "/var/lib/vicmap-database"

      machine.wait_for_unit("multi-user.target")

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
    '';
  };
}
