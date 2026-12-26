"""Files read and written so that a crash, a full disk or a damaged file costs no more than the change at hand."""

from __future__ import annotations

import json
import os
import tempfile
from contextlib import suppress
from pathlib import Path
from typing import Optional


def read_json(path: Path) -> dict:
    """The JSON object in ``path``, or an empty one where the file is missing or holds anything else."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def atomic_write_bytes(path: Path, data: bytes, mode: Optional[int] = None) -> bool:
    """Replace ``path`` with ``data`` without ever leaving a partial file behind, unless it holds that already; return whether it changed.

    The file keeps its mode, unless ``mode`` gives it another. An error names ``path``, not the file beside it that the data goes to first.
    """
    path = Path(path)
    try:
        if path.read_bytes() == data:
            return False
    except OSError:
        pass
    path.parent.mkdir(parents=True, exist_ok=True)
    if mode is None:
        mode = path.stat().st_mode & 0o7777 if path.exists() else 0o644
    tmp = ""
    try:
        fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException as exc:
        if isinstance(exc, OSError):
            exc.filename, exc.filename2 = str(path), None
        with suppress(FileNotFoundError):
            os.unlink(tmp)
        raise
    return True


def back_up(path: Path, suffix: str) -> None:
    """Keep a copy of ``path``, with its mode, beside it under its name and ``suffix``; the copy before goes only once this one is whole."""
    path = Path(path)
    atomic_write_bytes(path.with_name(path.name + suffix), path.read_bytes(), path.stat().st_mode & 0o7777)


def atomic_write_json(path: Path, value, compact: bool = False) -> bool:
    if compact:
        text = json.dumps(value, separators=(",", ":"), ensure_ascii=False)
    else:
        text = json.dumps(value, indent=2, ensure_ascii=False) + "\n"
    return atomic_write_bytes(path, text.encode("utf-8"))
