"""Cross-process lock so only one pipeline process syncs shared files at a time.

The dashboard worker (app.py) and the CLI watcher (main.py) share the same
input folder, JSON store, registry, and workbook. An in-memory threading lock
cannot coordinate separate processes, so a sync cycle holds an OS-level lock
on a small lock file instead.
"""

import os
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

if os.name == "nt":
    import msvcrt
else:
    import fcntl


def _lock(handle) -> None:
    if os.name == "nt":
        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)


def _unlock(handle) -> None:
    if os.name == "nt":
        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
    else:
        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


@contextmanager
def try_process_lock(path: Path) -> Iterator[bool]:
    """Yield True when the lock is acquired, False when another holder has it.

    Never blocks: a caller that cannot acquire the lock should skip its cycle
    and retry on the next poll.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = open(path, "a+b")
    acquired = False
    try:
        try:
            _lock(handle)
            acquired = True
        except OSError:
            acquired = False
        yield acquired
    finally:
        if acquired:
            try:
                _unlock(handle)
            except OSError:
                pass
        handle.close()
