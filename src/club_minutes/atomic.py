"""Write a file whole or not at all, with a temp name of its own: two writers (threads, or the website and a daily job)
never share a temp file, so one can't replace the file with the other's half-written one."""
from __future__ import annotations

import contextlib
import os
import secrets
from pathlib import Path


def write(path: Path, data: str | bytes, mode: int = 0o600) -> None:
    """Replace `path` with `data`. The temp file (same folder, so the replace is atomic) is created with `mode`
    (by default readable only by the app, which alone reads its data folder), never chmod-ed after."""
    path = Path(path)
    tmp = path.with_name(f".{path.name}.{secrets.token_hex(6)}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
    try:
        with os.fdopen(fd, "wb" if isinstance(data, bytes) else "w") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())  # on disk before the rename: after a power cut, the old file or the new, never an empty one
        tmp.replace(path)
    except BaseException:
        with contextlib.suppress(OSError):
            tmp.unlink()
        raise
