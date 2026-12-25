"""The device's processes, as ``/proc`` shows them: each one's parent, command line, program, start and systemd unit.

A process's name is whatever it calls itself, and Linux cuts it at 15 bytes, which can fall inside a character, so names
are read with the bytes that are no character replaced.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Dict, List, Mapping, Optional

PROC = Path("/proc")
ENDED = ("Z", "X")


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def _fields(pid: int, proc: Path) -> List[str]:
    """The fields of the process's ``stat`` after its name: its state, its parent and so on; none once it is gone."""
    return _read(proc / str(pid) / "stat").rpartition(")")[2].split()


def _all(proc: Path) -> List[int]:
    try:
        return [int(entry.name) for entry in proc.iterdir() if entry.name.isdecimal()]
    except OSError:
        return []


def parents(proc: Path = PROC) -> Dict[int, int]:
    """Each process's parent."""
    found: Dict[int, int] = {}
    for pid in _all(proc):
        fields = _fields(pid, proc)
        if len(fields) > 1 and fields[1].isdigit():
            found[pid] = int(fields[1])
    return found


def command_line(pid: int, proc: Path = PROC) -> List[str]:
    try:
        return (proc / str(pid) / "cmdline").read_bytes().decode("utf-8", "replace").split("\0")[:-1]
    except OSError:
        return []


def program(pid: int, proc: Path = PROC) -> str:
    """The program ``pid`` runs, by the name it was started with, which for a script is its interpreter."""
    argv = command_line(pid, proc)
    return os.path.basename(argv[0]) if argv else _read(proc / str(pid) / "comm").strip()


def named(name: str, proc: Path = PROC) -> List[int]:
    """This user's processes that call themselves ``name``."""
    uid = os.getuid()
    found = []
    for pid in _all(proc):
        try:
            if (proc / str(pid)).stat().st_uid == uid and _read(proc / str(pid) / "comm").strip() == name:
                found.append(pid)
        except OSError:
            continue
    return found


def started(pid: int, proc: Path = PROC) -> Optional[str]:
    """When process ``pid`` started, in clock ticks since boot, or ``None`` once it has ended."""
    fields = _fields(pid, proc)
    return None if len(fields) < 20 or fields[0] in ENDED else fields[19]


def age(pid: int, proc: Path = PROC) -> float:
    """How many seconds ago process ``pid`` started, or 0 once it has ended."""
    start, uptime = started(pid, proc), _read(proc / "uptime").split()
    return max(float(uptime[0]) - int(start) / os.sysconf("SC_CLK_TCK"), 0.0) if start and uptime else 0.0


def unit(pid: int, proc: Path = PROC) -> str:
    """The systemd service or scope that process ``pid`` runs in, such as ``steam-launcher.service``, or ``""``."""
    folders = _read(proc / str(pid) / "cgroup").strip().split("/")
    return next((name for name in reversed(folders) if name.endswith((".service", ".scope"))), "")


def running(pid: int, proc: Path = PROC) -> bool:
    """Whether the process ``pid`` exists and has not exited."""
    fields = _fields(pid, proc)
    return bool(fields) and fields[0] not in ENDED


def descends(pid: int, ancestor: int, tree: Mapping[int, int]) -> bool:
    """Whether ``pid`` is ``ancestor`` or one of the processes under it, by ``tree``, each process's parent."""
    seen = set()
    while pid and pid not in seen:
        if pid == ancestor:
            return True
        seen.add(pid)
        pid = tree.get(pid, 0)
    return False
