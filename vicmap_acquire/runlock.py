"""Single-run exclusion for the batch and the three single-order CLIs (D-171).

One batch run at a time holds an exclusive ``flock`` on
``<run_root>/.batch.lock``; ``ingest_zip.py``, ``stage_order.py`` and
``publish_order.py`` take the same lock and refuse with ``batch_lock_held``
while it is held (D-172).

The kernel releases a ``flock`` when the last descriptor on its open file
description closes, which includes the process dying however it dies
(``SIGKILL``, a crash, a reboot). So there is no stale-lock cleanup here, and
none must ever be added: deleting or "breaking" a lock file cannot tell a
dead holder from a live one, and a lock that frees itself needs no repair.
The lock file stays on disk after release and is harmless; adoption ignores
plain files at the run-root top level.

``run_scheduled.py`` takes a second ``flock``, ``<config root>/.scheduled.lock``
(D-201), through the same function with ``lock_file_name``: one scheduled
cycle at a time, with the same idioms and the same no-stale-cleanup promise.
The default name keeps every existing caller byte-identical.

The file is opened with ``O_NOFOLLOW`` so a symlink planted at the lock path
is refused rather than followed, ``O_CLOEXEC`` so an exec'd child (such as
staging's ``ogr2ogr``) never inherits it, and mode ``0o600``.

This module imports only the standard library, so ``ingest_zip``'s import
probe (D-145) stays clean. Neither exception carries a path or any other
text: the caller renders a closed reason code.
"""

from __future__ import annotations

import errno
import fcntl
import os
from pathlib import Path

LOCK_FILE_NAME = ".batch.lock"

# EINTR is retried; one was seen once in probing (RESEARCH Pattern 7).
_FLOCK_ATTEMPTS = 5
_HELD_ERRNOS = frozenset({errno.EAGAIN, errno.EWOULDBLOCK})


class RunLockHeld(RuntimeError):
    """Another open file description, in this or another process, holds it."""

    code = "batch_lock_held"


class RunLockUnavailable(RuntimeError):
    """The lock file could not be opened or locked (not "held")."""

    code = "batch_lock_unavailable"


class RunLock:
    """A held run lock; ``close()`` (or leaving the ``with`` block) releases it."""

    def __init__(self, descriptor: int) -> None:
        self._descriptor: int | None = descriptor

    def close(self) -> None:
        descriptor, self._descriptor = self._descriptor, None
        if descriptor is not None:
            # Closing the only descriptor on this open file description
            # releases the flock.
            os.close(descriptor)

    def __enter__(self) -> RunLock:
        return self

    def __exit__(self, *_exc_info: object) -> None:
        self.close()


def acquire_run_lock(
    run_root: Path, *, lock_file_name: str = LOCK_FILE_NAME
) -> RunLock:
    """Take the exclusive run lock on ``run_root/<lock_file_name>`` without
    waiting; the name defaults to ``.batch.lock``.

    Raises ``RunLockHeld`` when another holder has it and
    ``RunLockUnavailable`` when the file cannot be opened or locked (for
    example a symlink at the lock path, or a run root that is not a
    directory).
    """

    try:
        run_root.mkdir(parents=True, exist_ok=True)
        descriptor = os.open(
            run_root / lock_file_name,
            os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC,
            0o600,
        )
    except OSError:
        raise RunLockUnavailable() from None

    for _ in range(_FLOCK_ATTEMPTS):
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            if error.errno == errno.EINTR:
                continue
            os.close(descriptor)
            if error.errno in _HELD_ERRNOS:
                raise RunLockHeld() from None
            raise RunLockUnavailable() from None
        return RunLock(descriptor)

    os.close(descriptor)
    raise RunLockUnavailable() from None
