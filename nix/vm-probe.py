"""MOD-07 VM probe: what the unit's own sandbox lets the geospatial stack do.

Run by vicmap-python (the packaged interpreter), as the service user, inside the
module's shared sandbox (a probe unit or the vicmap-database wrapper). It never
prints or records a secret value: only whether a name is set and the sha256 of
its value.

  --mode gating    real GDAL, pyogrio, PROJ and psycopg, each ok or an error
  --mode identity  the security context the process actually runs in (D-217)

One JSON object goes to --out (written to a temp file in the same directory,
then renamed). The file is created with mode 0600.

This probe is for the VM tests only. Identity mode records an unsalted sha256 of
each secret, which is safe for the random values the tests generate but would
be an offline-checkable hash of low-entropy values (tenant ID, client ID, role
name) if it were run against a production host.
"""

import argparse
import hashlib
import json
import math
import os
import subprocess
import sys

SECRET_ENV_NAMES = (
    "O365_AUTH_ID",
    "O365_AUTH_SECRET",
    "TENANT_ID",
    "VICMAP_DB_PASSWORD",
    "VICMAP_READER_PASSWORD",
)
STATE_DIR = "/var/lib/vicmap-database"
GRID = "au_icsm_GDA94_GDA2020_conformal_and_distortion.tif"
GDB_IN_ZIP = "gda2020_vicgrid/filegdb/whole_of_dataset/victoria/VMADD.gdb"
PIPELINE = (
    "+proj=pipeline "
    "+step +proj=unitconvert +xy_in=deg +xy_out=rad "
    f"+step +proj=hgridshift +grids={GRID} "
    "+step +proj=unitconvert +xy_in=rad +xy_out=deg"
)
LONGITUDE, LATITUDE = 144.9631, -37.8136


def check_ogrinfo():
    result = subprocess.run(
        ["ogrinfo", "--version"], capture_output=True, text=True, check=False
    )
    if result.returncode != 0:
        return f"ogrinfo --version exited {result.returncode}: {result.stderr.strip()}"
    return "ok"


def check_pyogrio(fixture):
    import pyogrio

    layers = pyogrio.list_layers(f"/vsizip/{fixture}/{GDB_IN_ZIP}")
    if len(layers) < 1:
        return "no layer listed"
    return "ok"


def check_pyproj():
    import pyproj
    from pyproj import datadir

    # pyproj reads its own data directory ahead of PROJ_DATA (WINDOWS.md #3), so
    # the vendored grid is found only when the packaged PROJ_DATA is set
    # explicitly, the method 03-06 settled on.
    datadir.set_data_dir(os.environ["PROJ_DATA"])
    transformer = pyproj.Transformer.from_pipeline(PIPELINE)
    longitude, latitude = transformer.transform(LONGITUDE, LATITUDE)
    if not (math.isfinite(longitude) and math.isfinite(latitude)):
        return f"non-finite result {longitude!r}, {latitude!r}"
    shift = max(abs(longitude - LONGITUDE), abs(latitude - LATITUDE))
    if not 0 < shift < 0.001:
        return f"shift {shift!r} degrees is outside (0, 0.001)"
    return "ok"


def check_psycopg():
    import psycopg

    with psycopg.connect(
        "host=127.0.0.1 dbname=vicmap user=vicmap_loader connect_timeout=10"
    ) as connection:
        row = connection.execute("SELECT 1").fetchone()
    if row != (1,):
        return f"SELECT 1 returned {row!r}"
    return "ok"


def attempt(check, *arguments):
    try:
        return check(*arguments)
    except Exception as error:  # a probe records the failure, never raises it
        return f"{type(error).__name__}: {error}"


def gating(fixture):
    return {
        "ogrinfo": attempt(check_ogrinfo),
        "pyogrio": attempt(check_pyogrio, fixture),
        "pyproj": attempt(check_pyproj),
        "psycopg": attempt(check_psycopg),
    }


def status_fields():
    wanted = ("NoNewPrivs", "CapBnd", "CapEff", "CapPrm", "Seccomp")
    found = {}
    with open("/proc/self/status", encoding="ascii") as handle:
        for line in handle:
            name, _, value = line.partition(":")
            if name in wanted:
                found[name] = value.strip()
    return found


def lists_directory(path):
    try:
        os.listdir(path)
    except OSError:
        return False
    return True


def current_umask():
    previous = os.umask(0)
    os.umask(previous)
    return f"{previous:04o}"


def secret_hashes():
    hashes = {}
    for name in SECRET_ENV_NAMES:
        value = os.environ.get(name)
        hashes[name] = (
            None if value is None else hashlib.sha256(value.encode()).hexdigest()
        )
    return hashes


def identity():
    record = {
        "uid": os.getuid(),
        "gid": os.getgid(),
        "umask": current_umask(),
        "etc_writable": os.access("/etc", os.W_OK),
        "etc_mounted_read_only": bool(os.statvfs("/etc").f_flag & os.ST_RDONLY),
        "state_dir_writable": os.access(STATE_DIR, os.W_OK),
        "home_listable": lists_directory("/home"),
        "cwd": os.getcwd(),
    }
    record.update(status_fields())
    return record


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--mode", choices=("gating", "identity"), required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--fixture", default="")
    arguments = parser.parse_args()

    if arguments.mode == "gating":
        record = gating(arguments.fixture)
    else:
        record = identity()
        record["secret_env_sha256"] = secret_hashes()

    temporary = f"{arguments.out}.tmp"
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    os.fchmod(descriptor, 0o600)  # a stale temp file keeps its old mode otherwise
    with os.fdopen(descriptor, "w", encoding="ascii") as handle:
        json.dump(record, handle, sort_keys=True, indent=2)
        handle.write("\n")
    os.replace(temporary, arguments.out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
