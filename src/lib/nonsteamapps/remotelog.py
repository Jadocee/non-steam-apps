"""What ``nonsteamapps remote-log`` shows, to tell one cause of a key that stays pressed from another: what this device runs,
the keys held down now, and ``cecd``'s log with that of NonSteamApps' keyboard for the remote (see :mod:`remotekeys`)."""

from __future__ import annotations

import os
import platform
import re
import subprocess
from pathlib import Path
from typing import List

from . import __version__, config, device, inputs, remotekeys, systemd

FILE = "remote-log.txt"
FIRMWARE = Path("/sys/class/dmi/id/bios_version")
PACKAGES = ("gamescope", "xorg-xwayland", "cecd", "steamos-manager", "steam-jupiter-stable")


def since(value: str) -> str:
    """When the log starts, as ``journalctl`` takes it: a time ago, such as ``10min`` or ``2h``, becomes ``-10min`` or
    ``-2h``; a time such as ``21:30``, or ``today``, stays as it is."""
    value = value.strip()
    return f"-{value}" if re.fullmatch(r"\d+ ?(s|sec|m|min|h|hours?|d|days?)", value) else value


def command(start: str, follow: bool) -> List[str]:
    """The ``journalctl`` command that shows ``cecd``'s log and the service's together, in the order they happened."""
    shown = ["journalctl", "--user", "--no-pager", "--output=short-precise", f"--unit={remotekeys.CECD_UNIT}", f"--unit={remotekeys.UNIT}.service",
             f"--since={since(start)}"]
    return shown + ["--follow"] if follow else shown


def _packages() -> str:
    try:
        return ", ".join(subprocess.run(["pacman", "-Q", *PACKAGES], stdin=subprocess.DEVNULL, capture_output=True, text=True, check=False).stdout.splitlines())
    except OSError:
        return ""


def report(paths: config.Paths) -> List[str]:
    """What this device runs, how the remote's keyboard is set up, and what is held down and in front now."""
    system = device.release()
    try:
        firmware = f", firmware {FIRMWARE.read_text().strip()}"
    except OSError:
        firmware = ""
    build = f" ({system['BUILD_ID']})" if system.get("BUILD_ID") else ""
    setting = config.read_settings(paths.settings).get(remotekeys.SETTING) or "on"
    service = dict(line.partition("=")[::2] for line in systemd.systemctl(
        "show", "--property=ActiveEnterTimestamp,NRestarts", f"{remotekeys.UNIT}.service").stdout.splitlines())
    return [line for line in (
        f"NonSteamApps {__version__}, {system.get('PRETTY_NAME') or 'an unknown system'}{build}, kernel {platform.release()}{firmware}",
        _packages(),
        f"{remotekeys.SETTING}={setting}: {remotekeys.status(paths)}, last started {service.get('ActiveEnterTimestamp') or 'never'}, "
        f"started again by itself {service.get('NRestarts') or 0} times",
        f"Now: {inputs.held()}",
        inputs.focus(remotekeys.runtime_dir(os.environ)),
    ) if line]
