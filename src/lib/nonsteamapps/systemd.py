"""The user's own service manager, reached with ``systemctl --user``: it runs NonSteamApps' units, SteamOS's own and Steam."""

from __future__ import annotations

import shutil
import subprocess


def available() -> bool:
    return shutil.which("systemctl") is not None


def systemctl(*args: str) -> subprocess.CompletedProcess:
    """What ``systemctl --user args`` answered; where it cannot run, the status is 127, as in a shell."""
    try:
        return subprocess.run(["systemctl", "--user", *args], stdin=subprocess.DEVNULL, capture_output=True, text=True, check=False)
    except OSError as exc:
        return subprocess.CompletedProcess(args, 127, "", str(exc))


def succeeds(*args: str) -> bool:
    return systemctl(*args).returncode == 0


def state(question: str, unit: str) -> str:
    """The word ``is-active`` or ``is-enabled`` answers about ``unit``, or ``""`` where there is no answer."""
    return systemctl(question, unit).stdout.strip()
