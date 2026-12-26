"""The user's own service manager, reached with ``systemctl --user``: it runs NonSteamApps' units, SteamOS's own and Steam."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from typing import Dict, Sequence

from .config import Paths
from .fsutil import atomic_write_bytes

RUNTIME = Path("/run/user")


def environment() -> Dict[str, str]:
    """This program's environment, for a program that is to reach the user's manager. The desktop SteamOS shows inside Steam
    has a runtime folder and a session bus of its own, on which no manager listens; there, the user's own are named instead."""
    environ = dict(os.environ)
    runtime = RUNTIME / str(os.getuid())
    if environ.get("XDG_RUNTIME_DIR") != str(runtime) and (runtime / "systemd" / "private").is_socket():
        environ.update(XDG_RUNTIME_DIR=str(runtime), DBUS_SESSION_BUS_ADDRESS=f"unix:path={runtime / 'bus'}")
    return environ


def _run(command: str, *args: str) -> subprocess.CompletedProcess:
    """What ``command --user args`` answered; where it cannot run, the status is 127, as in a shell. In a session of its own, neither
    Ctrl+C nor a terminal that closes, as when an SSH connection ends, stops it halfway."""
    try:
        return subprocess.run([command, "--user", *args], stdin=subprocess.DEVNULL, capture_output=True, text=True, env=environment(),
                              start_new_session=True, check=False)
    except OSError as exc:
        return subprocess.CompletedProcess(args, 127, "", str(exc))


def systemctl(*args: str) -> subprocess.CompletedProcess:
    return _run("systemctl", *args)


def run_apart(unit: str, command: Sequence[str], then: str = "") -> str:
    """Have the user's manager run ``command`` in a service of its own, called ``unit``, which ends with nothing but itself and
    prints to the journal; return why it could not start, or ``""``. The folders this program's data is in are the service's
    too. The unit ``then`` is started once the service has ended, also where it was killed."""
    folders = [f"--setenv={name}={os.environ[name]}" for name in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME") if os.environ.get(name)]
    last = [f"--property=ExecStopPost=systemctl --user start --no-block {then}"] if then else []
    result = _run("systemd-run", "--collect", "--quiet", f"--unit={unit}", *folders, *last, "--", *command)
    return (result.stderr.strip().splitlines() or [f"exit status {result.returncode}"])[-1] if result.returncode else ""


def succeeds(*args: str) -> bool:
    return systemctl(*args).returncode == 0


def state(question: str, unit: str) -> str:
    """The word that ``question``, as ``is-active``, answers about ``unit``, or ``""`` where there is no answer."""
    return systemctl(question, unit).stdout.strip()


def write_unit(paths: Paths, name: str) -> bool:
    """Write the unit ``name`` as NonSteamApps ships it, for this launcher; return whether it changed."""
    shipped = (paths.program / "share" / "systemd" / name).read_text(encoding="utf-8")
    return atomic_write_bytes(paths.systemd / name, shipped.replace("@LAUNCHER@", str(paths.launcher)).encode("utf-8"))
