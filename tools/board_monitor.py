"""Single-owner host polling for a read-only board snapshot channel."""
from contextlib import contextmanager
import os
import queue
import subprocess
import time

from board_connections import ReadError, TemporaryReadError

INTERVAL = 30


@contextmanager
def exclusive(directory):
    """Release automatically if the reader crashes. Never use file existence as a lock."""
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (directory / "owner").open("a+b") as lock:
        lock.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise ReadError("Another board reader is active") from None
        stop = directory / "stop"
        if stop.exists():
            stop.unlink()
        yield stop


def wait(stop, seconds):
    deadline = time.monotonic() + seconds
    while not stop.exists():
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return
        time.sleep(min(1, remaining))


def watch(source, fetch, publish, stop):
    previous = None
    reads = changes = 0
    delay = INTERVAL
    while not stop.exists():
        try:
            current = fetch()
            if stop.exists():
                break
            changed = previous is not None and previous != current
            status = {"connection": source, "interval": INTERVAL, "reads": reads + 1,
                      "changes": changes + int(changed)}
            publish(dict(current, monitor=status))
        except (TemporaryReadError, queue.Empty, OSError, subprocess.TimeoutExpired) as error:
            delay = min(delay * 2, 300)
            print(f"Read delayed ({type(error).__name__}). Retrying in {delay}s.", flush=True)
        else:
            previous = current
            reads, changes = status["reads"], status["changes"]
            delay = INTERVAL
        wait(stop, delay)
