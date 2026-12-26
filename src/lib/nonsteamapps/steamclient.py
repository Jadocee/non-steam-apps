"""Close and restart the Steam client around changes to its library files, and undo Steam's changes to an app's environment.

Steam runs in a unit of the user's service manager, and starts again there, as SteamOS starts it (:data:`SERVICES`,
:data:`AUTOSTART`). In Game Mode, and in the Steam Frame's headset, that is a service that systemd starts again as soon as
Steam ends. In Desktop Mode it is the unit systemd makes of SteamOS's autostart entry, which ends with the desktop: a Steam
that outlived the desktop would keep Game Mode's own from starting, and SteamOS takes a Steam that ends within a minute of its
start, three times in a row, for a broken one and sets it up afresh.

On a Steam Frame, SteamVR ends too while Steam is away, and at its third failed start the headset sets Steam up afresh, which
deletes its games, sign-in and shortcuts. So Steam's service is stopped there only while the library is written, with the
count of those starts at zero (:func:`_count_afresh`), and started again before anything else. The ``steam`` command never
starts it: on a processor that is no x86-64 one, it fetches the Steam Deck's client (SteamOS #3072). A terminal in the headset
is on a desktop that Steam shows, and ends with Steam; a service of the user's manager then does the work from its start (see
:func:`_hand_over`).
"""

from __future__ import annotations

import math
import os
import re
import shlex
import shutil
import signal
import subprocess
import time
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import Dict, Iterator, List, MutableMapping, Optional, Sequence

from . import device, proctree, systemd, ui

SHUTDOWN_TIMEOUT = 90.0
UNIT_TIMEOUT = 10.0
SHORT_SESSION = 60
FRAME_SERVICE = "steam.service"
SERVICES = ("steam-launcher.service", FRAME_SERVICE)
AUTOSTART = "app-steam@autostart.service"
LIBRARY_SERVICE = "nonsteamapps-library.service"
FAILED_STARTS = "steamvr-short-session-tracker"
OVERLAY_LIBRARY = "gameoverlayrenderer.so"


class HandedOver(Exception):
    """A service of the user's manager does the rest, as Steam closes and ends this program with it (see :func:`_hand_over`)."""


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


def listens() -> bool:
    """Whether a Steam runs that the ``steam`` command can reach. With none, that command sets one up, even with ``-ifrunning``,
    and may still report success."""
    with suppress(OSError):
        os.close(os.open(Path.home() / ".steam/steam.pipe", os.O_WRONLY | os.O_NONBLOCK))
        return True
    return False


def _unit() -> str:
    """The unit of the user's service manager that Steam runs in, or ``""``."""
    return next(filter(None, map(proctree.unit, clients())), "")


def in_game_mode() -> bool:
    """Whether gamescope itself shows this session's windows. The desktop that the session names decides: gamescope's own
    variable reaches the desktops SteamOS opens inside Steam too, and every session of a Steam Frame."""
    desktop = os.environ.get("XDG_CURRENT_DESKTOP", "")
    return "gamescope" in desktop.split(":") if desktop else bool(os.environ.get("GAMESCOPE_WAYLAND_DISPLAY"))


def to_konsole() -> str:
    """How to get to a terminal from where Steam shows this session's windows, as the middle of a sentence."""
    if not in_game_mode():
        return "open Konsole"
    if device.current().frame:
        return "open the desktop (+ ▸ Desktop), start Konsole there"
    return "switch to Desktop Mode (Steam ▸ Power ▸ Switch to Desktop), open Konsole"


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
            start_new_session=True,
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
    unit = f"app-steam-{os.urandom(16).hex()}.scope"
    return [systemd_run, "--user", "--scope", "--quiet", f"--unit={unit}", "--slice=app.slice", "--", *args]


def handed_over() -> bool:
    """Whether this program is the service that :func:`_hand_over` starts."""
    return proctree.unit(os.getpid()) == LIBRARY_SERVICE


def _inside() -> bool:
    """Whether this program ends with Steam: it runs in a terminal opened from Steam's library, or on a desktop Steam shows."""
    steam = clients()
    if not steam or handed_over():
        return False
    tree = proctree.parents()
    return in_game_mode() or proctree.unit(os.getpid()) in SERVICES or any(proctree.descends(os.getpid(), pid, tree) for pid in steam)


def hands_over() -> bool:
    """Whether :func:`closed` leaves its work to a service of the user's manager, as it does for a program inside Steam on a
    Steam Frame, or on a headset this version does not know, whose Steam runs in the same service."""
    return _inside() and (device.current().frame or _unit() == FRAME_SERVICE)


def refuse_inside(retry: str) -> None:
    """Raise :class:`ui.Abort` where closing Steam would end this program, unless it hands over. ``retry`` is the command to suggest."""
    if _inside() and not hands_over():
        raise ui.Abort("This terminal runs inside Steam, which has to close while its library changes. Switch to Desktop Mode "
                       f"(Steam ▸ Power ▸ Switch to Desktop), then run: {retry}")


def game_running() -> bool:
    """Whether a game, or another app of its library, runs in Steam: each has a ``reaper`` of Steam's above it, by which
    gamescope too tells which game a window is. One above this program is that of the terminal or desktop it runs in."""
    own, tree = os.getpid(), proctree.parents()
    return any("SteamLaunch" in proctree.command_line(pid) and not proctree.descends(own, pid, tree) for pid in proctree.named("reaper"))


def may_close(when: str = "at the end") -> Optional[bool]:
    """Ask, before a long install, whether Steam may close ``when`` its library changes; ``None`` where Steam does not run now, so nothing is asked."""
    if not running():
        return None
    return ui.confirm(f"Steam must close {when} to update its library, and {'this window and ' if hands_over() else ''}a game that "
                      f"runs in it {'close' if hands_over() else 'closes'} too. May it close then?", default=True, unattended=False)


def _hand_over(retry: str) -> None:
    """Have the user's manager run the command ``retry`` in a service of its own, without questions, and raise
    :class:`HandedOver`. Steam's own unit starts again however that service ends, so that no Steam is left stopped."""
    program, *words = shlex.split(retry)
    unit = _unit()
    failure = systemd.run_apart(LIBRARY_SERVICE, [os.path.expanduser(program), *words, "--yes"], unit if unit in (*SERVICES, AUTOSTART) else "")
    if failure and systemd.succeeds("is-active", "--quiet", LIBRARY_SERVICE):
        raise ui.Abort(f"An earlier command is still at work, for which Steam closes. Once Steam is back, run: {retry}")
    if failure:
        raise ui.Abort("This terminal runs inside Steam, which has to close while its library changes, and no service could take over "
                       f"({failure}). Connect over SSH, then run: {retry}")
    ui.log("Steam closes in a moment, and this window with it. It starts again by itself, with its library up to date")
    ui.info(f"What happens meanwhile is in: journalctl --user --unit {LIBRARY_SERVICE}")
    raise HandedOver


def _outlast_a_short_session() -> None:
    """Wait until a Steam that runs in a service of its own has done so for a minute, as SteamOS counts one that ends sooner as a failed
    start. One that starts itself afresh meanwhile, as its update has it do, gets a minute of its own."""
    while _unit() in SERVICES:
        left = math.ceil(SHORT_SESSION - max(map(proctree.age, clients()), default=SHORT_SESSION))
        if left <= 0:
            return
        ui.info(f"Steam has only just started; it closes in {left} seconds, as SteamOS repairs a Steam that keeps ending sooner")
        time.sleep(left)


def _count_afresh() -> None:
    """Empty a Steam Frame's count of SteamVR's failed starts, which has Steam set up afresh at the third. SteamVR fails once or
    twice whenever the headset starts, and again while Steam is away."""
    with suppress(OSError):
        os.truncate(systemd.RUNTIME / str(os.getuid()) / FAILED_STARTS, 0)


def settle(retry: str, agreed: Optional[bool] = None) -> bool:
    """Ask whether Steam may close, and raise :class:`ui.Abort` where it may not; return whether it still runs, so that it has to.

    Where :func:`may_close` has asked before, ``agreed`` is its answer, and only a game that runs by now is asked about again.
    ``retry`` is the command that does the work from its start: the one to suggest where Steam stays open, and to hand over
    where this program would end with Steam.
    """
    if not running():
        return False
    refuse_inside(retry)
    leaving = hands_over()
    settled = agreed is False or agreed and not game_running()
    if not (agreed if settled else ui.confirm(
            f"Steam must close to update its library, and {'this window and ' if leaving else ''}a game that runs in it "
            f"{'close' if leaving else 'closes'} too. Close Steam now?", default=True, unattended=False)):
        raise ui.Abort(f"Steam was left running, so its library stays as it was. Once Steam may close, run: {retry}")
    if leaving:
        _hand_over(retry)
    _outlast_a_short_session()
    return running()


def stop(retry: str) -> Optional[str]:
    """Close Steam, and return the unit it ran in, or ``None`` where it has ended by itself. Only the client that runs now is waited
    for, as systemd may start the next one at once, and only while it runs is it told to close, as the ``steam`` command starts one
    where none runs. ``retry`` is the command to suggest where Steam does not close."""
    steam, unit = clients(), _unit()
    if not steam:
        return None
    ui.log("Closing Steam")
    if unit == FRAME_SERVICE:
        _count_afresh()
        if systemd.succeeds("stop", unit):
            return unit

    def runs() -> bool:
        return any(proctree.started(pid) == began for pid, began in steam.items())

    client = command()
    if runs() and (client or shutil.which("xdg-open")):
        _detach([client, "-shutdown"] if client else ["xdg-open", "steam://exit"])
    deadline = time.monotonic() + SHUTDOWN_TIMEOUT
    while runs():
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
    return systemd.succeeds("start", unit)


def start(unit: str = "") -> None:
    """Start Steam again after it ran in ``unit``: one of :data:`SERVICES` comes back by itself, unless it was told to stop.

    Systemd takes a start of :data:`AUTOSTART` on, and skips it, on a desktop that SteamOS's autostart entry leaves out, which is any
    but Plasma. Where Steam ran in that unit before, Game Mode has taken the desktop's place since, and starts its own.
    """
    if unit == FRAME_SERVICE:
        _count_afresh()
    if unit in SERVICES and (unit != FRAME_SERVICE or systemd.succeeds("start", "--no-block", unit)):
        ui.info("Steam starts again by itself")
        return
    ui.log("Starting Steam again")
    if unit not in SERVICES and _start_unit(AUTOSTART) and (unit == AUTOSTART or systemd.succeeds("is-active", "--quiet", AUTOSTART)):
        return
    here = device.current()
    known = here.processor == device.X86_64
    steam = command() if known else None
    if not steam:
        ui.warn("Steam could not be started again; " + ("start it yourself" if known else f"restart the {'headset' if here.frame else 'device'}"))
        return
    _detach(_as_steam([steam, "-silent"]))


@contextmanager
def closed(retry: str, restart: bool = True, agreed: Optional[bool] = None) -> Iterator[None]:
    """Keep Steam closed for the duration of the block, then start it again if it was running; :data:`SERVICES` start either way.

    A terminal that closes meanwhile, as when an SSH connection ends, stops nothing. Once Steam closes, Ctrl+C waits until the block
    has ended and Steam has started again.
    """
    with ui.put_off(signal.SIGHUP):
        runs = settle(retry, agreed)
        with ui.put_off(signal.SIGINT):
            unit = stop(retry) if runs else None
            try:
                yield
            finally:
                if unit is not None and (restart or unit in SERVICES):
                    start(unit)
