"""The systemd user timer that updates the apps NonSteamApps installed every week."""

from __future__ import annotations

from . import systemd, ui
from .config import Paths

UNIT = "nonsteamapps-update"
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
    for path in files:
        path.unlink(missing_ok=True)
    systemd.succeeds("daemon-reload")


def status(paths: Paths) -> str:
    if not (paths.systemd / f"{UNIT}.timer").exists():
        return "not installed"
    return f"weekly ({systemd.state('is-enabled', f'{UNIT}.timer') or 'unknown'})"
