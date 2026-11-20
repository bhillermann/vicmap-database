"""Tests for ``vicmap_acquire.runlock``, the single-run file lock (D-171).

Every lock here lives in a temporary directory; nothing touches the
repository's own ``runs/`` directory. The holder is a separate
``sys.executable`` process, because ``flock`` is per open file description
and the claim under test is about two processes. Release after ``SIGKILL``
is polled with a bound, never asserted to be instant.

The subprocess helpers are local copies, because no test module in this
repository imports another.
"""

from __future__ import annotations

import ast
import errno
import os
import select
import signal
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from vicmap_acquire import runlock
from vicmap_acquire.runlock import (
    LOCK_FILE_NAME,
    RunLock,
    RunLockHeld,
    RunLockUnavailable,
    acquire_run_lock,
)


PROJECT_ROOT = Path(__file__).resolve().parent.parent
RUNLOCK_SOURCE = PROJECT_ROOT / "vicmap_acquire" / "runlock.py"

RELEASE_POLL_SECONDS = 0.05
RELEASE_BOUND_SECONDS = 5.0
HOLDER_READY_SECONDS = 30.0

_HOLDER_SCRIPT = (
    "import sys, time\n"
    "sys.path.insert(0, sys.argv[1])\n"
    "from pathlib import Path\n"
    "from vicmap_acquire.runlock import acquire_run_lock\n"
    "lock = acquire_run_lock(Path(sys.argv[2]))\n"
    "print('held', flush=True)\n"
    "time.sleep(600)\n"
)


class _Holder:
    """A child process that takes the lock on ``run_root`` and sleeps."""

    def __init__(self, run_root: Path) -> None:
        self.process = subprocess.Popen(
            [sys.executable, "-c", _HOLDER_SCRIPT, str(PROJECT_ROOT), str(run_root)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        ready, _, _ = select.select([self.process.stdout], [], [], HOLDER_READY_SECONDS)
        line = self.process.stdout.readline() if ready else ""
        if line.strip() != "held":
            self.kill()
            raise AssertionError(f"the holder never reported held: {line!r}")

    def kill(self) -> None:
        if self.process.poll() is None:
            self.process.send_signal(signal.SIGKILL)
        self.process.wait(timeout=30)
        for stream in (self.process.stdout, self.process.stderr):
            if stream is not None:
                stream.close()


def _acquire_within_bound(run_root: Path) -> RunLock:
    deadline = time.monotonic() + RELEASE_BOUND_SECONDS
    while True:
        try:
            return acquire_run_lock(run_root)
        except RunLockHeld:
            if time.monotonic() >= deadline:
                raise
            time.sleep(RELEASE_POLL_SECONDS)


class _TempRunRoot(unittest.TestCase):
    def setUp(self):
        holder = tempfile.TemporaryDirectory()
        self.addCleanup(holder.cleanup)
        self.base = Path(holder.name)
        self.run_root = self.base / "runs"
        self.run_root.mkdir()
        self.lock_path = self.run_root / LOCK_FILE_NAME


class RunLockTest(_TempRunRoot):
    """D-171/BATCH-03: one holder at a time, released by the kernel on death."""

    def test_a_second_process_is_refused_then_acquires_after_the_holder_is_killed(self):
        holder = _Holder(self.run_root)
        self.addCleanup(holder.kill)

        with self.assertRaises(RunLockHeld) as caught:
            acquire_run_lock(self.run_root)
        self.assertEqual("batch_lock_held", caught.exception.code)

        holder.process.send_signal(signal.SIGKILL)
        holder.process.wait(timeout=30)
        self.assertEqual(-signal.SIGKILL, holder.process.returncode)

        lock = _acquire_within_bound(self.run_root)
        self.addCleanup(lock.close)
        # No stale-lock cleanup: the file the dead holder created is still there.
        self.assertTrue(self.lock_path.is_file())

    def test_a_process_waiting_on_a_live_holder_is_refused_every_time(self):
        holder = _Holder(self.run_root)
        self.addCleanup(holder.kill)

        for _ in range(3):
            with self.assertRaises(RunLockHeld):
                acquire_run_lock(self.run_root)
        self.assertIsNone(holder.process.poll())

    def test_two_acquires_in_one_process_cannot_both_succeed(self):
        first = acquire_run_lock(self.run_root)
        self.addCleanup(first.close)

        with self.assertRaises(RunLockHeld) as caught:
            acquire_run_lock(self.run_root)
        self.assertEqual("batch_lock_held", caught.exception.code)

        first.close()
        second = acquire_run_lock(self.run_root)
        second.close()

    def test_the_context_manager_releases_on_exit_and_on_error(self):
        with acquire_run_lock(self.run_root) as lock:
            self.assertIsInstance(lock, RunLock)
            with self.assertRaises(RunLockHeld):
                acquire_run_lock(self.run_root)
        acquire_run_lock(self.run_root).close()

        with self.assertRaises(ValueError):
            with acquire_run_lock(self.run_root):
                raise ValueError("inside the lock")
        acquire_run_lock(self.run_root).close()

    def test_close_is_idempotent(self):
        lock = acquire_run_lock(self.run_root)
        lock.close()
        lock.close()
        acquire_run_lock(self.run_root).close()

    def test_the_lock_file_is_private_and_survives_release(self):
        acquire_run_lock(self.run_root).close()

        info = self.lock_path.lstat()
        self.assertTrue(stat.S_ISREG(info.st_mode))
        self.assertEqual(0o600, stat.S_IMODE(info.st_mode))
        self.assertEqual(0, info.st_size)

    def test_a_missing_run_root_is_created(self):
        run_root = self.base / "fresh" / "runs"

        with acquire_run_lock(run_root):
            self.assertTrue((run_root / LOCK_FILE_NAME).is_file())

    def test_the_descriptor_is_not_inherited_by_an_exec(self):
        with acquire_run_lock(self.run_root) as lock:
            self.assertFalse(os.get_inheritable(lock._descriptor))
            flags = runlock.fcntl.fcntl(lock._descriptor, runlock.fcntl.F_GETFD)
            self.assertTrue(flags & runlock.fcntl.FD_CLOEXEC)

    def test_a_planted_symlink_is_refused_and_its_target_untouched(self):
        target = self.base / "target.txt"
        target.write_text("keep me\n", encoding="utf-8")
        target.chmod(0o644)
        os.symlink(target, self.lock_path)

        with self.assertRaises(RunLockUnavailable) as caught:
            acquire_run_lock(self.run_root)

        self.assertEqual("batch_lock_unavailable", caught.exception.code)
        self.assertEqual("keep me\n", target.read_text(encoding="utf-8"))
        self.assertEqual(0o644, stat.S_IMODE(target.stat().st_mode))
        self.assertTrue(self.lock_path.is_symlink())

    def test_a_dangling_symlink_is_refused_and_creates_nothing(self):
        target = self.base / "absent.txt"
        os.symlink(target, self.lock_path)

        with self.assertRaises(RunLockUnavailable):
            acquire_run_lock(self.run_root)

        self.assertFalse(target.exists())
        self.assertTrue(self.lock_path.is_symlink())

    def test_a_run_root_that_is_a_file_is_unavailable(self):
        run_root = self.base / "not-a-directory"
        run_root.write_text("", encoding="utf-8")

        with self.assertRaises(RunLockUnavailable):
            acquire_run_lock(run_root)

    def test_eintr_is_retried(self):
        real_flock = runlock.fcntl.flock
        calls = []

        def flock(descriptor, operation):
            calls.append(operation)
            if len(calls) == 1:
                raise InterruptedError(errno.EINTR, "interrupted")
            return real_flock(descriptor, operation)

        with mock.patch.object(runlock.fcntl, "flock", side_effect=flock):
            lock = acquire_run_lock(self.run_root)
        self.addCleanup(lock.close)

        self.assertEqual(2, len(calls))
        expected = runlock.fcntl.LOCK_EX | runlock.fcntl.LOCK_NB
        self.assertEqual([expected, expected], calls)
        with self.assertRaises(RunLockHeld):
            acquire_run_lock(self.run_root)

    def test_endless_eintr_is_unavailable_and_closes_the_descriptor(self):
        opened = []
        real_open = runlock.os.open

        def recording_open(*args, **kwargs):
            descriptor = real_open(*args, **kwargs)
            opened.append(descriptor)
            return descriptor

        interrupted = OSError(errno.EINTR, "interrupted")
        with mock.patch.object(runlock.os, "open", side_effect=recording_open), \
                mock.patch.object(runlock.fcntl, "flock", side_effect=interrupted) as flock:
            with self.assertRaises(RunLockUnavailable):
                acquire_run_lock(self.run_root)

        self.assertEqual(5, flock.call_count)
        self._assert_closed(opened)

    def test_only_eagain_and_ewouldblock_mean_held(self):
        # EAGAIN and EWOULDBLOCK are the same number on Linux; both are named.
        cases = (
            ("EAGAIN", errno.EAGAIN, RunLockHeld),
            ("EWOULDBLOCK", errno.EWOULDBLOCK, RunLockHeld),
            ("ENOLCK", errno.ENOLCK, RunLockUnavailable),
            ("EBADF", errno.EBADF, RunLockUnavailable),
        )
        for name, code, expected in cases:
            with self.subTest(errno=name):
                opened = []
                real_open = runlock.os.open

                def recording_open(*args, **kwargs):
                    descriptor = real_open(*args, **kwargs)
                    opened.append(descriptor)
                    return descriptor

                with mock.patch.object(runlock.os, "open", side_effect=recording_open), \
                        mock.patch.object(
                            runlock.fcntl, "flock", side_effect=OSError(code, "injected")
                        ):
                    with self.assertRaises(expected):
                        acquire_run_lock(self.run_root)
                self._assert_closed(opened)

    def test_failures_carry_no_path_text(self):
        holder = _Holder(self.run_root)
        self.addCleanup(holder.kill)
        with self.assertRaises(RunLockHeld) as held:
            acquire_run_lock(self.run_root)

        planted = self.base / "planted"
        planted.mkdir()
        os.symlink(self.base / "elsewhere", planted / LOCK_FILE_NAME)
        with self.assertRaises(RunLockUnavailable) as unavailable:
            acquire_run_lock(planted)

        for error in (held.exception, unavailable.exception):
            with self.subTest(error=type(error).__name__):
                self.assertNotIn(str(self.base), str(error))
                self.assertNotIn(str(self.base), repr(error))
                self.assertEqual((), error.args)
                self.assertIsNone(error.__cause__)
                self.assertTrue(error.__suppress_context__)

    def _assert_closed(self, descriptors):
        self.assertEqual(1, len(descriptors))
        with self.assertRaises(OSError) as caught:
            os.fstat(descriptors[0])
        self.assertEqual(errno.EBADF, caught.exception.errno)


# Mirrors tests/test_operator_zip_cli.py's tuple of the same name, which must
# never be trimmed. RunLockImportTest proves the two copies are equal.
_INGEST_FORBIDDEN_MODULES = (
    "psycopg",
    "subprocess",
    "vicmap_acquire.staging",
    "vicmap_acquire.publish",
    "vicmap_acquire.audit",
    "vicmap_acquire.adoption",
    "vicmap_acquire.extraction",
    "vicmap_acquire.discovery",
    "vicmap_acquire.manifest",
)

_ALLOWED_RUNLOCK_IMPORTS = {"__future__", "errno", "fcntl", "os", "pathlib", "typing"}
_DATABASE_DRIVER_WORDS = ("psycopg", "psycopg2", "sqlalchemy", "asyncpg", "pg8000")


def _modules_loaded_by(module: str) -> set[str]:
    """Import ``module`` in a fresh interpreter; return its sys.modules."""

    probe = (
        "import sys; sys.path.insert(0, sys.argv[1]); "
        f"import {module}; print('\\n'.join(sorted(sys.modules)))"
    )
    completed = subprocess.run(
        [sys.executable, "-c", probe, str(PROJECT_ROOT)],
        capture_output=True,
        text=True,
        check=True,
        timeout=120,
        cwd=PROJECT_ROOT,
    )
    return set(completed.stdout.split())


def _top_level_imports(path: Path) -> set[str]:
    modules: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            modules.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                modules.add("." * node.level + (node.module or ""))
            elif node.module is not None:
                modules.add(node.module.split(".")[0])
    return modules


def _forbidden_tuple_in(path: Path) -> tuple[str, ...]:
    for node in ast.parse(path.read_text(encoding="utf-8")).body:
        if (
            isinstance(node, ast.Assign)
            and len(node.targets) == 1
            and isinstance(node.targets[0], ast.Name)
            and node.targets[0].id == "_INGEST_FORBIDDEN_MODULES"
        ):
            return tuple(ast.literal_eval(node.value))
    raise AssertionError(f"no _INGEST_FORBIDDEN_MODULES in {path.name}")


class RunLockImportTest(unittest.TestCase):
    """runlock.py is stdlib-only, so ingest_zip's import probe stays clean."""

    def test_runlock_imports_only_the_standard_library_it_needs(self):
        imported = _top_level_imports(RUNLOCK_SOURCE)
        self.assertLessEqual(imported, _ALLOWED_RUNLOCK_IMPORTS)
        self.assertIn("fcntl", imported)

    def test_runlock_names_no_database_driver(self):
        text = RUNLOCK_SOURCE.read_text(encoding="utf-8").lower()
        for word in _DATABASE_DRIVER_WORDS:
            with self.subTest(word=word):
                self.assertNotIn(word, text)

    def test_the_forbidden_tuple_matches_the_ingest_probe(self):
        original = _forbidden_tuple_in(PROJECT_ROOT / "tests" / "test_operator_zip_cli.py")
        self.assertEqual(original, _INGEST_FORBIDDEN_MODULES)

    def test_importing_runlock_or_ingest_zip_loads_no_forbidden_module(self):
        for module in ("vicmap_acquire.runlock", "ingest_zip"):
            loaded = _modules_loaded_by(module)
            self.assertIn(module, loaded)
            self.assertIn("vicmap_acquire.runlock", loaded)
            for forbidden in _INGEST_FORBIDDEN_MODULES:
                with self.subTest(module=module, forbidden=forbidden):
                    self.assertFalse(
                        any(m == forbidden or m.startswith(forbidden + ".") for m in loaded),
                        f"importing {module} loads {forbidden}",
                    )

    def test_the_import_scanner_would_catch_a_forbidden_import(self):
        with tempfile.TemporaryDirectory() as holder:
            path = Path(holder) / "probe.py"
            path.write_text(
                "from __future__ import annotations\nimport subprocess\n"
                "from vicmap_acquire import audit\nfrom . import sibling\n",
                "utf-8",
            )
            imported = _top_level_imports(path)
        self.assertFalse(imported <= _ALLOWED_RUNLOCK_IMPORTS)
        self.assertIn("subprocess", imported)
        self.assertIn("vicmap_acquire", imported)
        self.assertIn(".", imported)


if __name__ == "__main__":
    unittest.main()
