"""The systemd user timer that keeps the apps NonSteamApps installed up to date."""

from __future__ import annotations

from pathlib import Path
from typing import Dict

from . import systemd, ui
from .config import Paths
from .fsutil import atomic_write_bytes

UNIT = "nonsteamapps-update"


def _units(paths: Paths) -> Dict[Path, bytes]:
    templates = paths.program / "share" / "systemd"
    service = (templates / f"{UNIT}.service").read_text(encoding="utf-8").replace("@LAUNCHER@", str(paths.launcher))
    return {
        paths.systemd / f"{UNIT}.service": service.encode("utf-8"),
        paths.systemd / f"{UNIT}.timer": (templates / f"{UNIT}.timer").read_bytes(),
    }


def _write_units(paths: Paths) -> bool:
    return any([atomic_write_bytes(path, content) for path, content in _units(paths).items()])


def install(paths: Paths) -> None:
    if systemd.available():
        _write_units(paths)
        if systemd.succeeds("daemon-reload") and systemd.succeeds("enable", "--now", f"{UNIT}.timer"):
            ui.ok(f"Enabled weekly app updates ({UNIT}.timer)")
            return
    ui.warn(f"Weekly app updates could not be switched on, as this session has no service manager; now and then, run: {paths.command} update")


def refresh(paths: Paths) -> None:
    """Bring the timer's units up to date when it is installed, leaving it on or off as it is."""
    if (paths.systemd / f"{UNIT}.timer").exists() and _write_units(paths):
        systemd.succeeds("daemon-reload")


def remove(paths: Paths) -> None:
    files = [paths.systemd / f"{UNIT}.service", paths.systemd / f"{UNIT}.timer"]
    if not any(path.exists() for path in files):
        return
    systemd.succeeds("disable", "--now", f"{UNIT}.timer")
    for path in files:
        path.unlink(missing_ok=True)
    systemd.succeeds("daemon-reload")


def status(paths: Paths) -> str:
    if not (paths.systemd / f"{UNIT}.timer").exists():
        return "not installed"
    return f"weekly ({systemd.state('is-enabled', f'{UNIT}.timer') or 'unknown'})"
