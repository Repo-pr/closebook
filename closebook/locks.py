"""One writer at a time for the Razorpay files, across processes.

`closebook sync`, the web app and the webhook server can run at once and all
rewrite files in data/razorpay/. Each read-modify-write holds this lock: a
lock file created with O_EXCL, which every OS makes atomic. A lock older than
STALE seconds (a crashed process) is broken. Writes go to a temporary file and
are renamed into place, so a reader never sees half a file.
"""

from __future__ import annotations

import os
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

STALE = 120.0     # no holder keeps it this long: locks only wrap reading and writing files, never network calls
WAIT = 15.0


@contextmanager
def folder_lock(folder: Path):
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    lock = folder / ".closebook.lock"
    mine = f"{os.getpid()}-{uuid.uuid4().hex}"
    deadline = time.monotonic() + WAIT
    while True:
        try:
            fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.write(fd, mine.encode())
            os.close(fd)
            break
        except FileExistsError:
            try:
                if time.time() - lock.stat().st_mtime > STALE:
                    lock.unlink(missing_ok=True)
                    continue
            except FileNotFoundError:
                continue
            if time.monotonic() > deadline:
                raise TimeoutError(f"{folder} is busy: another Closebook process holds {lock.name}")
            time.sleep(0.05)
    try:
        yield
    finally:
        try:                       # release only our own lock, never one another process took over
            if lock.read_text() == mine:
                lock.unlink(missing_ok=True)
        except FileNotFoundError:
            pass


def write_atomic(path: Path, text: str) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + f".{os.getpid()}.tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)
