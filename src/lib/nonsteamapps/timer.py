"""The systemd user timer that updates the apps NonSteamApps installed every week."""

from __future__ import annotations

import contextlib
import time
from typing import List, Sequence, Tuple

from . import systemd, ui
from .config import Paths
from .fsutil import atomic_write_json, read_json

UNIT = "nonsteamapps-update"
RECORD = "updates.json"
OVERDUE = 21 * 24 * 60 * 60
UNITS = (f"{UNIT}.service", f"{UNIT}.timer")


def install(paths: Paths) -> None:
    for name in UNITS:
        systemd.write_unit(paths, name)
    if systemd.succeeds("daemon-reload") and systemd.succeeds("enable", "--now", f"{UNIT}.timer"):
        ui.ok(f"Enabled weekly app updates ({UNIT}.timer)")
    else:
        ui.warn(f"Weekly app updates could not be switched on, as this session has no service manager; now and then, run: {paths.command} update")


def refresh(paths: Paths) -> None:
    """Bring the timer's units up to date when it is installed, leaving it on or off as it is."""
    if (paths.systemd / f"{UNIT}.timer").exists() and any([systemd.write_unit(paths, name) for name in UNITS]):
        systemd.succeeds("daemon-reload")


def remove(paths: Paths) -> None:
    files = [paths.systemd / name for name in UNITS]
    if not any(path.exists() for path in files):
        return
    systemd.succeeds("disable", "--now", f"{UNIT}.timer")
    systemd.succeeds("stop", f"{UNIT}.service")
    for path in files:
        path.unlink(missing_ok=True)
    systemd.succeeds("daemon-reload")


def note(paths: Paths, failed: Sequence[str]) -> None:
    """Keep when an update ran, what it could not update, and since when that has been so, for :func:`status`; a disk too full for it
    costs the update nothing."""
    now = int(time.time())
    with contextlib.suppress(OSError):
        atomic_write_json(paths.state / RECORD, {"tried": now, "failed": list(failed), "since": (_last(paths)[1] or now) if failed else 0})


def _last(paths: Paths) -> Tuple[int, int, List[str]]:
    """When an update last ran, since when none has updated everything, each 0 for never, and what the last one could not update."""
    found = read_json(paths.state / RECORD)
    tried, since = (value if isinstance(value, int) and value > 0 else 0 for value in (found.get("tried"), found.get("since")))
    failed = found.get("failed")
    return tried, since, [line for line in failed if isinstance(line, str)] if isinstance(failed, list) else []


def _when(seconds: int) -> str:
    return time.strftime("%A %-d %B at %H:%M", time.localtime(seconds))


def overdue(paths: Paths) -> str:
    """Why the apps have not all been updated for three weeks, or ``""`` where they have."""
    _, since, failed = _last(paths)
    if not failed or not since or time.time() - since < OVERDUE:
        return ""
    return f"The apps have not all been updated since {_when(since)}: {'; '.join(failed)}"


def status(paths: Paths) -> str:
    """How the apps are updated, when they last were and what failed then. Where systemd gives no answer, the timer counts as on, as the
    install turned it on."""
    tried, since, failed = _last(paths)
    weekly = (paths.systemd / f"{UNIT}.timer").exists() and systemd.state("is-enabled", f"{UNIT}.timer") in ("enabled", "")
    how = "every week" if weekly else "by hand only"
    if not tried:
        return f"{how}; none noted yet"
    if not failed:
        return f"{how}; last on {_when(tried)}, all up to date"
    return f"{how}; last on {_when(tried)}, but not all" + (f", as since {_when(since)}" if 0 < since < tried else "") + f": {'; '.join(failed)}"
