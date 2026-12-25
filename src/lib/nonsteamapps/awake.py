"""Keep the device from falling asleep while an install or an update works.

Valve has KDE suspend a Steam Deck on battery after five minutes without a key or a touch, which cuts a long download short. KDE's
power management takes a request against that on the session bus and lets it go once the connection that made it closes, so that it
never outlasts the program. The power button and closing a lid still suspend at once.
"""

from __future__ import annotations

import contextlib
import os
from typing import Iterator, Optional

from . import appmenu

SERVICE = "org.freedesktop.PowerManagement.Inhibit"
PATH = "/org/freedesktop/PowerManagement/Inhibit"


def _ask(why: str) -> Optional[appmenu.Connection]:
    """The connection that holds the request, or ``None`` where no power management takes one, as in Game Mode or over SSH."""
    address = appmenu.session_bus(os.environ)
    if not address:
        return None
    try:
        connection = appmenu.Connection(address)
    except (OSError, *appmenu.UNREADABLE):
        return None
    try:
        connection.call(SERVICE, PATH, SERVICE, "Inhibit", "ss", "NonSteamApps", why, flags=appmenu.NO_AUTO_START)
    except (OSError, *appmenu.UNREADABLE):
        connection.close()
        return None
    return connection


@contextlib.contextmanager
def awake(why: str) -> Iterator[None]:
    """Hold the request, which says ``why``, while the block runs."""
    held = _ask(why)
    try:
        yield
    finally:
        if held:
            held.close()
