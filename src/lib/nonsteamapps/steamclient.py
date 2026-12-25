"""Close and restart the Steam client around changes to its library files, and undo Steam's changes to an app's environment.

Steam runs in a unit of the user's service manager, and starts again there, as SteamOS starts it (:data:`SERVICES`,
:data:`AUTOSTART`). In Game Mode, and in the Steam Frame's headset, that is a service that systemd starts again as soon as
Steam ends. In Desktop Mode it is the unit systemd makes of SteamOS's autostart entry, which ends with the desktop: a Steam
that outlived the desktop would keep Game Mode's own from starting, and SteamOS takes a Steam that ends within a minute of its
start, three times in a row, for a broken one and sets it up afresh.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Dict, Iterator, List, MutableMapping, Optional, Sequence

from . import proctree, systemd, ui

SHUTDOWN_TIMEOUT = 90.0
UNIT_TIMEOUT = 10.0
SHORT_SESSION = 60
SERVICES = ("steam-launcher.service", "steam.service")
AUTOSTART = "app-steam@autostart.service"
OVERLAY_LIBRARY = "gameoverlayrenderer.so"


def leave_steam_environment(environ: MutableMapping[str, str]) -> bool:
    """Remove what Steam adds when it starts a game: its overlay library, the Steam Runtime's paths and a Proton prefix.

    With the overlay library loaded, Chromium's sandboxed zygote crashes: Steam's loading screen stays up and
    the app cannot be exited. Other preloaded libraries stay. A Proton prefix in ``STEAM_COMPAT_DATA_PATH``
    would make Protontricks change that prefix whichever game is picked. Returns whether anything changed.
    """
    before = dict(environ)
    kept = [entry for entry in re.split(r"[:\s]+", environ.get("LD_PRELOAD", "")) if entry and os.path.basename(entry) != OVERLAY_LIBRARY]
    if kept:
        environ["LD_PRELOAD"] = ":".join(kept)
    else:
        environ.pop("LD_PRELOAD", None)
    for variable, original in (("LD_LIBRARY_PATH", "SYSTEM_LD_LIBRARY_PATH"), ("PATH", "SYSTEM_PATH")):
        if environ.get(original):
            environ[variable] = environ[original]
        elif original in environ and variable != "PATH":
            environ.pop(variable, None)
    environ.pop("STEAM_COMPAT_DATA_PATH", None)
    return dict(environ) != before


def clients() -> Dict[int, str]:
    """The processes of the current user's Steam client, each with when it started (see :func:`proctree.started`)."""
    found = {pid: proctree.started(pid) for pid in proctree.named("steam")}
    return {pid: start for pid, start in found.items() if start}


def running() -> bool:
    """Whether a Steam client process runs as the current user."""
    return bool(clients())


def in_game_mode() -> bool:
    """Whether gamescope itself shows this session's windows. The desktop that the session names decides: gamescope's own
    variable reaches the desktops SteamOS opens inside Steam too, and every session of a Steam Frame."""
    desktop = os.environ.get("XDG_CURRENT_DESKTOP", "")
    return "gamescope" in desktop.split(":") if desktop else bool(os.environ.get("GAMESCOPE_WAYLAND_DISPLAY"))


def command() -> Optional[str]:
    found = shutil.which("steam")
    if found:
        return found
    script = Path.home() / ".local/share/Steam/steam.sh"
    return str(script) if os.access(script, os.X_OK) else None


def _detach(args) -> None:
    subprocess.Popen(
        args,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )


def _systemd_run() -> Optional[str]:
    """``systemd-run``, if it can start units in the user's service manager, as it can in a desktop session."""
    found = shutil.which("systemd-run")
    if not found:
        return None
    try:
        probe = subprocess.run(
            [found, "--user", "--scope", "--quiet", "--", "true"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=UNIT_TIMEOUT,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return found if probe.returncode == 0 else None


def _as_steam(args: Sequence[str]) -> List[str]:
    """Wrap ``args`` to run in a unit of their own, named as Plasma names Steam's when it starts Steam.

    xdg-desktop-portal identifies an unsandboxed app by its unit's name (``app-<ID>-<random>.scope``). Started
    from a terminal, Steam would share the terminal's unit, and its screen-sharing requests would name the
    terminal. Without a user service manager, ``args`` are returned unchanged.
    """
    systemd_run = _systemd_run()
    if not systemd_run:
        return list(args)
    unit = f"app-steam-{uuid.uuid4().hex}.scope"
    return [systemd_run, "--user", "--scope", "--quiet", f"--unit={unit}", "--slice=app.slice", "--", *args]


def _inside(steam: Sequence[int]) -> bool:
    """Whether this program runs inside Steam: in a terminal opened from Steam's library, or on a desktop Steam shows."""
    tree = proctree.parents()
    return any(proctree.descends(os.getpid(), pid, tree) for pid in steam) or proctree.unit(os.getpid()) in SERVICES


def refuse_inside(retry: str) -> None:
    """Raise :class:`ui.Abort` where Steam runs and closing it would close this program too. ``retry`` is the command to suggest."""
    steam = clients()
    if steam and (in_game_mode() or _inside(list(steam))):
        raise ui.Abort("This terminal runs inside Steam, which has to close while its library changes. Switch to Desktop Mode "
                       f"(Steam ▸ Power ▸ Switch to Desktop), then run: {retry}")


def _outlast_a_short_session(steam: Sequence[int]) -> None:
    """Wait until Steam has run for a minute, as SteamOS counts a service of Steam's that ends sooner as a failed start."""
    left = SHORT_SESSION - max(map(proctree.age, steam))
    if left > 0:
        ui.info(f"Steam has only just started; it closes in {left:.0f} seconds, as SteamOS repairs a Steam that keeps ending sooner")
        time.sleep(left)


def stop(retry: str) -> Optional[str]:
    """Close Steam if it runs, after asking; return the unit it ran in, or ``None`` if it did not run.

    Only the client that ran then is waited for, as systemd may start the next one at once. ``retry`` is the command to
    suggest where Steam stays open.
    """
    if not running():
        return None
    refuse_inside(retry)
    if not ui.confirm("Steam must close to update its library, and a game that runs in it closes too. Close Steam now?", default=True,
                      unattended=False):
        raise ui.Abort(f"Steam was left running, so its library stays as it was. Once Steam may close, run: {retry}")
    steam = clients()
    unit = next(filter(None, map(proctree.unit, steam)), "")
    if unit in SERVICES:
        _outlast_a_short_session(list(steam))
    ui.log("Closing Steam")
    client = command()
    if client:
        _detach([client, "-shutdown"])
    elif shutil.which("xdg-open"):
        _detach(["xdg-open", "steam://exit"])
    deadline = time.monotonic() + SHUTDOWN_TIMEOUT
    while any(proctree.started(pid) == start for pid, start in steam.items()):
        if time.monotonic() > deadline:
            raise ui.Abort(f"Steam did not close within {SHUTDOWN_TIMEOUT:.0f} seconds, so its library stays as it was. To try again, run: {retry}")
        time.sleep(0.1)
    return unit


def _start_unit(unit: str) -> bool:
    """Start the service ``unit`` once what is left of the last Steam in it has ended; return whether systemd took it on."""
    deadline = time.monotonic() + UNIT_TIMEOUT
    while systemd.succeeds("is-active", "--quiet", unit):
        if time.monotonic() > deadline:
            return False
        time.sleep(0.5)
    return systemd.succeeds("start", "--no-block", unit)


def start(unit: str = "") -> None:
    """Start Steam again after it ran in ``unit``: one of :data:`SERVICES` comes back by itself."""
    if unit in SERVICES:
        ui.info("Steam starts again by itself")
        return
    ui.log("Starting Steam again")
    if _start_unit(AUTOSTART):
        return
    steam = command()
    if not steam:
        ui.warn("could not find the steam command; start Steam manually")
        return
    _detach(_as_steam([steam, "-silent"]))


@contextmanager
def closed(retry: str, restart: bool = True) -> Iterator[None]:
    """Keep Steam closed for the duration of the block, then start it again if it was running."""
    unit = stop(retry)
    try:
        yield
    finally:
        if unit is not None and restart:
            start(unit)
