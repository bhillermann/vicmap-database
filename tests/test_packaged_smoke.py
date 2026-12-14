"""Smoke test of the built Nix package, run under ``env -i`` (PKG-01, PKG-02).

What this proves about ``packages.default`` in ``flake.nix``:

* one ``vicmap-<name>`` wrapper per repository CLI script plus
  ``vicmap-python``, each exec'ing the shared interpreter with its own script;
* every wrapper starts from an empty environment and a directory outside the
  repository, with the packaged GDAL first on PATH and PROJ_DATA holding both
  ``proj.db`` and the vendored ICSM grid;
* a child started as ``sys.executable <sibling script>`` inherits that
  environment, which is how ``run_scheduled`` starts its steps;
* ``vicmap-run-scheduled`` and ``vicmap-prune-artifacts`` behave from a
  non-repository directory;
* the dev shell and the package use the identical ``pythonEnv`` store path.

It needs Nix and builds the git flake (``.#default``, never a ``path:``
reference, which would copy the untracked ``artifacts/`` tree into the
store). Nothing here skips: when Nix or the build is unavailable,
``setUpModule`` raises and every test errors rather than silently passing.
Every packaged command runs as ``env -i <absolute binary>`` from a fresh
temporary directory, never with the ambient environment (the dev shell
exports live credentials).
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from vicmap_acquire.report import report_directory_name


REPO_ROOT = Path(__file__).resolve().parent.parent
BUILD_TIMEOUT_SECONDS = 1800
RUN_TIMEOUT_SECONDS = 120

CLI_SCRIPTS = (
    "adopt_tables",
    "check_baseline",
    "discover_order",
    "ingest_zip",
    "notify_failure",
    "prune_artifacts",
    "prune_staging",
    "publish_order",
    "read_mailbox",
    "run_baseline",
    "run_scheduled",
    "show_audit",
    "stage_order",
)
EXPECTED_BINARIES = tuple(
    sorted(["vicmap-python", *("vicmap-" + name.replace("_", "-") for name in CLI_SCRIPTS)])
)
FORBIDDEN_IN_WRAPPERS = (
    "O365_AUTH_ID",
    "O365_AUTH_SECRET",
    "TENANT_ID",
    "VICMAP_DB_PASSWORD",
    "VICMAP_READER_PASSWORD",
)
ICSM_GRID = "au_icsm_GDA94_GDA2020_conformal_and_distortion.tif"

_PACKAGE_OUT: Path
_SYSTEM: str
_PYTHON_ENV: Path
_PROJ_DATA_DIR: Path


def _run_nix(arguments: list[str], *, timeout: int) -> str:
    result = subprocess.run(
        ["nix", *arguments],
        cwd=REPO_ROOT,
        check=True,
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    return result.stdout.strip()


def setUpModule() -> None:
    global _PACKAGE_OUT, _SYSTEM, _PYTHON_ENV, _PROJ_DATA_DIR
    _PACKAGE_OUT = Path(
        _run_nix(
            ["build", ".#default", "--no-link", "--print-out-paths"],
            timeout=BUILD_TIMEOUT_SECONDS,
        )
    )
    _SYSTEM = _run_nix(
        ["eval", "--impure", "--raw", "--expr", "builtins.currentSystem"], timeout=300
    )
    package = f".#packages.{_SYSTEM}.default.passthru"
    _PYTHON_ENV = Path(_run_nix(["eval", "--raw", f"{package}.pythonEnv.outPath"], timeout=300))
    _PROJ_DATA_DIR = Path(
        _run_nix(["eval", "--raw", f"{package}.projDataDir.outPath"], timeout=300)
    )


def _packaged(binary: str, *arguments: str, cwd: Path) -> subprocess.CompletedProcess:
    """Run a packaged command from an empty environment, in ``cwd``."""

    return subprocess.run(
        ["env", "-i", str(_PACKAGE_OUT / "bin" / binary), *arguments],
        cwd=cwd,
        capture_output=True,
        text=True,
        timeout=RUN_TIMEOUT_SECONDS,
    )


def _gdal_bin() -> Path:
    """The GDAL bin directory, taken from the dev shell, an independent source."""

    inputs = _run_nix(
        [
            "eval",
            "--json",
            f".#devShells.{_SYSTEM}.default.nativeBuildInputs",
            "--apply",
            "map (p: p.outPath)",
        ],
        timeout=300,
    )
    (gdal,) = [p for p in json.loads(inputs) if re.search(r"-gdal-[0-9]", p)]
    return Path(gdal) / "bin"


class _TemporaryDirectoriesCase(unittest.TestCase):
    def make_dir(self) -> Path:
        holder = tempfile.TemporaryDirectory()
        self.addCleanup(holder.cleanup)
        directory = Path(holder.name).resolve()
        self.assertFalse(
            directory.is_relative_to(REPO_ROOT), "the working directory must be outside the repository"
        )
        return directory


class WrapperSetTest(_TemporaryDirectoriesCase):
    def test_bin_holds_exactly_the_fourteen_expected_names(self):
        names = sorted(path.name for path in (_PACKAGE_OUT / "bin").iterdir())
        self.assertEqual(list(EXPECTED_BINARIES), names)
        self.assertEqual(14, len(names))

    def test_the_wrapped_scripts_are_exactly_the_repository_clis(self):
        tracked = subprocess.run(
            ["git", "ls-files", "*.py"],
            cwd=REPO_ROOT,
            check=True,
            capture_output=True,
            text=True,
            timeout=30,
        ).stdout.split()
        top_level = {Path(name).stem for name in tracked if "/" not in name}
        self.assertEqual(set(CLI_SCRIPTS), top_level)
        for script in CLI_SCRIPTS:
            self.assertTrue((_PACKAGE_OUT / "lib" / "vicmap-database" / f"{script}.py").is_file())
        self.assertTrue((_PACKAGE_OUT / "lib" / "vicmap-database" / "vicmap_acquire").is_dir())

    def test_each_wrapper_execs_the_shared_interpreter_with_only_its_own_script(self):
        gdal_bin = _gdal_bin()
        lib = _PACKAGE_OUT / "lib" / "vicmap-database"
        for script in CLI_SCRIPTS:
            binary = "vicmap-" + script.replace("_", "-")
            with self.subTest(binary=binary):
                text = (_PACKAGE_OUT / "bin" / binary).read_text()
                self.assertEqual([script], re.findall(r"vicmap-database/(\w+)\.py", text))
                self.assertIn(f"{lib}/{script}.py", text)
                self.assertIn(f"{_PYTHON_ENV}/bin/python", text)
                self.assertIn(f"PROJ_DATA='{_PROJ_DATA_DIR}'", text)
                self.assertIn(str(gdal_bin), text)
                for name in FORBIDDEN_IN_WRAPPERS:
                    self.assertNotIn(name, text)
        python_text = (_PACKAGE_OUT / "bin" / "vicmap-python").read_text()
        self.assertIn(f"{_PYTHON_ENV}/bin/python", python_text)
        self.assertNotIn("vicmap-database/", python_text)


class EnvIStartupTest(_TemporaryDirectoriesCase):
    def test_every_wrapper_prints_usage_from_an_empty_environment(self):
        cwd = self.make_dir()
        for script in CLI_SCRIPTS:
            binary = "vicmap-" + script.replace("_", "-")
            with self.subTest(binary=binary):
                result = _packaged(binary, "--help", cwd=cwd)
                self.assertEqual(0, result.returncode, result.stderr)
                self.assertIn("usage:", result.stdout)


class PackagedNotifyFailureTest(_TemporaryDirectoriesCase):
    def test_without_a_notify_table_it_fails_closed_under_an_empty_environment(self):
        # OPS-05: the packaged notifier starts outside the dev shell, with no
        # environment at all, and without a [notify] table it prints one closed
        # line and exits 1 rather than sending anything.
        root = self.make_dir()
        config = root / "vicmap.toml"
        shutil.copyfile(REPO_ROOT / "vicmap.toml", config)

        result = _packaged("vicmap-notify-failure", "--config", str(config), cwd=self.make_dir())

        self.assertEqual(1, result.returncode, result.stderr)
        lines = result.stdout.splitlines()
        self.assertEqual(1, len(lines), result.stdout)
        event = json.loads(lines[-1])
        self.assertEqual("notify_finished", event["event"])
        self.assertEqual("failed", event["outcome"])
        self.assertEqual("notify_config_invalid", event["failure_code"])


_PROBE = """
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
    "grid": os.path.isfile(os.path.join(proj_data, "%s")),
    "ogrinfo_returncode": ogr.returncode,
    "ogrinfo_version": ogr.stdout.strip(),
    "imports": imports,
    "pythonpath": os.environ.get("PYTHONPATH"),
}))
""" % ICSM_GRID


class RuntimeEnvironmentTest(_TemporaryDirectoriesCase):
    def test_gdal_proj_and_every_dependency_resolve_under_env_i(self):
        result = _packaged("vicmap-python", "-c", _PROBE, cwd=self.make_dir())
        self.assertEqual(0, result.returncode, result.stderr)
        probe = json.loads(result.stdout)
        self.assertEqual(str(_PROJ_DATA_DIR), probe["proj_data"])
        self.assertTrue(probe["proj_db"], "proj.db must sit beside the grid in PROJ_DATA")
        self.assertTrue(probe["grid"], "the vendored ICSM grid must sit in PROJ_DATA")
        self.assertEqual(0, probe["ogrinfo_returncode"])
        self.assertIn("GDAL", probe["ogrinfo_version"])
        self.assertEqual(str(_gdal_bin() / "ogrinfo"), probe["ogrinfo"])
        self.assertEqual(
            {name: "ok" for name in ("pyogrio", "pyproj", "psycopg", "O365", "html5lib")},
            probe["imports"],
        )
        self.assertIsNone(probe["pythonpath"])

    def test_packaged_gdal_wins_over_an_ogrinfo_earlier_on_the_callers_path(self):
        decoy_dir = self.make_dir()
        decoy = decoy_dir / "ogrinfo"
        decoy.write_text("#!/bin/sh\necho decoy\n")
        decoy.chmod(0o755)
        result = subprocess.run(
            [
                "env",
                "-i",
                f"PATH={decoy_dir}",
                str(_PACKAGE_OUT / "bin" / "vicmap-python"),
                "-c",
                "import shutil; print(shutil.which('ogrinfo'))",
            ],
            cwd=self.make_dir(),
            capture_output=True,
            text=True,
            timeout=RUN_TIMEOUT_SECONDS,
        )
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual(str(_gdal_bin() / "ogrinfo"), result.stdout.strip())


    def test_an_ambient_pythonpath_cannot_shadow_a_packaged_module(self):
        # T-11-23: a planted module on the caller's PYTHONPATH must lose.
        planted = self.make_dir()
        (planted / "pyproj.py").write_text("PLANTED = True\n")
        result = subprocess.run(
            [
                "env",
                "-i",
                f"PYTHONPATH={planted}",
                str(_PACKAGE_OUT / "bin" / "vicmap-python"),
                "-c",
                "import pyproj, os; print(pyproj.__file__); print(os.environ.get('PYTHONPATH'))",
            ],
            cwd=self.make_dir(),
            capture_output=True,
            text=True,
            timeout=RUN_TIMEOUT_SECONDS,
        )
        self.assertEqual(0, result.returncode, result.stderr)
        module_file, pythonpath = result.stdout.split("\n")[:2]
        self.assertTrue(module_file.startswith(str(_PYTHON_ENV.parent)), module_file)
        self.assertNotIn(str(planted), module_file)
        self.assertEqual("None", pythonpath)


class SiblingSpawnTest(_TemporaryDirectoriesCase):
    def test_a_sys_executable_child_inherits_path_and_proj_data(self):
        script = _PACKAGE_OUT / "lib" / "vicmap-database" / "prune_artifacts.py"
        parent = (
            "import json, subprocess, sys\n"
            f"sibling = subprocess.run([sys.executable, {str(script)!r}, '--help'],"
            " capture_output=True, text=True)\n"
            "env_child = subprocess.run([sys.executable, '-c',"
            " 'import os, shutil; print(os.environ.get(\"PROJ_DATA\")); print(shutil.which(\"ogrinfo\"))'],"
            " capture_output=True, text=True)\n"
            "print(json.dumps({'sibling_rc': sibling.returncode, 'sibling_out': sibling.stdout,"
            " 'sibling_err': sibling.stderr, 'env_rc': env_child.returncode,"
            " 'env_out': env_child.stdout.split()}))\n"
        )
        result = _packaged("vicmap-python", "-c", parent, cwd=self.make_dir())
        self.assertEqual(0, result.returncode, result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual(0, report["sibling_rc"], report["sibling_err"])
        self.assertIn("usage:", report["sibling_out"])
        self.assertEqual(0, report["env_rc"])
        self.assertEqual(
            [str(_PROJ_DATA_DIR), str(_gdal_bin() / "ogrinfo")], report["env_out"]
        )


def _config_root(case: _TemporaryDirectoriesCase) -> Path:
    root = case.make_dir()
    shutil.copy(REPO_ROOT / "vicmap.toml", root / "vicmap.toml")
    return root


def _snapshot(root: Path) -> dict[str, tuple[str, int]]:
    entries = {}
    for path in sorted(root.rglob("*")):
        kind = "dir" if path.is_dir() else "file"
        size = path.stat().st_size if path.is_file() else 0
        entries[str(path.relative_to(root))] = (kind, size)
    return entries


class PackagedRunScheduledTest(_TemporaryDirectoriesCase):
    def test_preflight_failure_from_a_non_repository_directory(self):
        root = _config_root(self)
        result = _packaged(
            "vicmap-run-scheduled", "--config", str(root / "vicmap.toml"), cwd=self.make_dir()
        )
        self.assertEqual(1, result.returncode, result.stderr)
        finished = [
            line for line in result.stdout.splitlines() if '"event":"run_finished"' in line
        ]
        self.assertEqual(1, len(finished), result.stdout)
        self.assertEqual(finished[0], result.stdout.splitlines()[-1])
        summary = json.loads(finished[0])
        self.assertEqual("preflight_failed", summary["outcome"])
        self.assertIn("secrets_missing", summary["failure_codes"])
        last_run = json.loads((root / "last-run.json").read_text())
        self.assertEqual("preflight_failed", last_run["outcome"])
        self.assertIn("secrets_missing", last_run["failure_codes"])
        self.assertFalse((root / "reports").exists(), "no step ran, so no report directory")


class PackagedPruneArtifactsTest(_TemporaryDirectoriesCase):
    def test_list_mode_reviews_and_deletes_nothing(self):
        root = _config_root(self)
        artifacts = root / "artifacts"
        artifacts.mkdir()
        (root / "runs").mkdir()
        # The lock file persists after a run by design; pre-creating it keeps
        # the before/after snapshots about retention alone.
        (root / "runs" / ".batch.lock").write_bytes(b"")
        for day in (20, 21, 22):
            moment = datetime(2026, 11, day, 1, 2, 3, 111111, tzinfo=timezone.utc)
            directory = artifacts / f"superseded-{report_directory_name(moment)}"
            directory.mkdir()
            (directory / "Order_A1B2C3.zip").write_bytes(b"z" * 10)
            (directory / "Order_A1B2C3.provenance.json").write_bytes(b"{}")
        before = _snapshot(root)
        result = _packaged(
            "vicmap-prune-artifacts", "--config", str(root / "vicmap.toml"), cwd=self.make_dir()
        )
        self.assertEqual(0, result.returncode, result.stderr)
        events = [json.loads(line) for line in result.stdout.splitlines() if line.strip()]
        (summary,) = [e for e in events if e["event"] == "artifact_retention_finished"]
        self.assertEqual("list", summary["mode"])
        self.assertEqual(1, summary["candidate_count"])
        self.assertEqual(0, summary["deleted_count"])
        self.assertEqual(before, _snapshot(root))


class FlakeSharesEnvTest(unittest.TestCase):
    def test_the_dev_shell_and_the_package_use_the_identical_python_env(self):
        inputs = _run_nix(
            [
                "eval",
                "--json",
                f".#devShells.{_SYSTEM}.default.nativeBuildInputs",
                "--apply",
                "map (p: p.outPath)",
            ],
            timeout=300,
        )
        self.assertIn(str(_PYTHON_ENV), json.loads(inputs))
        wrapper = (_PACKAGE_OUT / "bin" / "vicmap-python").read_text()
        self.assertIn(f"{_PYTHON_ENV}/bin/python", wrapper)

    def test_flake_text_assembles_one_python_environment(self):
        text = (REPO_ROOT / "flake.nix").read_text()
        self.assertEqual(1, text.count("withPackages"))
        self.assertEqual(1, len(re.findall(r"^\s*pythonEnv = ", text, flags=re.MULTILINE)))


if __name__ == "__main__":
    unittest.main()
