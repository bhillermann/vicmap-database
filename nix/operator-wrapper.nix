# RUN-05: the operator wrapper `vicmap-database`.
#
#   sudo vicmap-database <subcommand> [args]
#
# runs one packaged CLI through `systemd-run` as a transient unit that carries
# exactly the service unit's sandbox and secret source (D-217: `runArgs` is
# rendered from the same attrset the unit renders), as the service user, against
# the symlinked config (D-219). The wrapper is root-only (D-218).
#
# It lives in the module and never in packages.default (the package pins exactly
# 13 binaries and no secret name).
#
# `systemdRun` is a parameter only so a check can substitute a recording stub;
# the shipped wrapper calls pkgs.systemd by absolute path.
{ pkgs
, lib
, package
, clis
, runArgs
, launcher ? [ ]
, configPath
, systemdRun ? "${pkgs.systemd}/bin/systemd-run"
, requireRoot ? true
}:

let
  hyphenated = name: lib.replaceStrings [ "_" ] [ "-" ] name;

  # D-220 / D-235: the table is generated from `clis`, the same binding the
  # package builds its wrappers from, plus `python` (no --config injected).
  subcommands =
    (map
      (name: {
        arm = hyphenated name;
        command = [ "${package}/bin/vicmap-${hyphenated name}" "--config" configPath ];
      })
      clis)
    ++ [
      {
        arm = "python";
        command = [ "${package}/bin/vicmap-python" ];
      }
    ];

  arms = lib.concatMapStringsSep "\n"
    (s: "    ${lib.escapeShellArg s.arm}) command=(${lib.escapeShellArgs (launcher ++ s.command)}) ;;")
    subcommands;

  names = lib.concatMapStringsSep " " (s: s.arm) subcommands;
in
pkgs.writeShellApplication {
  name = "vicmap-database";
  runtimeInputs = [ pkgs.coreutils ];
  text = ''
    usage() {
      echo "usage: sudo vicmap-database <subcommand> [args]" >&2
      echo "subcommands: ${names}" >&2
    }

    ${lib.optionalString requireRoot ''
      # D-218: root or sudo only; there is no polkit path.
      if [ "$(id -u)" != 0 ]; then
        echo "vicmap-database: this command must run as root; use: sudo vicmap-database $*" >&2
        exit 2
      fi
    ''}

    if [ "$#" -lt 1 ]; then
      usage
      exit 2
    fi

    subcommand=$1
    shift

    command=()
    case "$subcommand" in
    ${arms}
      *)
        echo "vicmap-database: unknown subcommand '$subcommand'" >&2
        usage
        exit 2
        ;;
    esac

    # D-219: the config is always the symlinked one. argparse accepts any prefix
    # of --config (--c, --co, --con, --conf, --confi), and one placed after the
    # injected --config would win (12-RESEARCH Pitfall 1), so refuse the whole
    # family, with or without =value, in every position including after --.
    # An argument that merely contains the text passes through.
    for argument in "$@"; do
      case "$argument" in
        --c | --co | --con | --conf | --confi | --config | \
        --c=* | --co=* | --con=* | --conf=* | --confi=* | --config=*)
          echo "vicmap-database: refusing '$argument': the wrapper always supplies --config ${configPath}" >&2
          exit 2
          ;;
        *) ;;
      esac
    done

    # A terminal on all three streams gets a pty; a pipe or a file gets --pipe,
    # so `sudo vicmap-database ... | tee log` works too.
    if [ -t 0 ] && [ -t 1 ] && [ -t 2 ]; then
      io=--pty
    else
      io=--pipe
    fi

    # argv goes straight to systemd-run, never through sh -c, so operator
    # arguments stay verbatim. --wait propagates the service's exit status.
    exec ${lib.escapeShellArg systemdRun} --quiet --wait --collect "$io" \
      "--description=vicmap-database $subcommand" \
      ${lib.escapeShellArgs runArgs} \
      -- "''${command[@]}" "$@"
  '';
}
