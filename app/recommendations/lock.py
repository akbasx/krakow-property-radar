"""Cross-process delivery exclusion, compatible with the Windows launcher lock."""

import os
from contextlib import contextmanager
from pathlib import Path


@contextmanager
def delivery_lock():
    path = Path(__file__).resolve().parents[2] / "logs" / "property_radar.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    # The launcher uses FileShare.None; opening fails while it owns this file.
    with path.open("a+b") as stream:
        stream.seek(0)
        if os.name == "nt":
            import msvcrt

            msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            yield
        finally:
            stream.seek(0)
            if os.name == "nt":
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(stream.fileno(), fcntl.LOCK_UN)
