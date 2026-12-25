"""Wait for the network before an app that loads its page only once."""

from __future__ import annotations

import time
from pathlib import Path

IPV4 = Path("/proc/net/route")
IPV6 = Path("/proc/net/ipv6_route")
SECONDS = 20.0
_UP, _REJECT = 0x1, 0x200


def ready() -> bool:
    """Whether the kernel has a default route, the way out of the device's own network, for IPv4 or IPv6; in doubt, yes."""
    try:
        for line in IPV4.read_text().splitlines()[1:]:
            _, destination, _, flags, _, _, _, mask = line.split()[:8]
            if not int(destination, 16) and not int(mask, 16) and int(flags, 16) & (_UP | _REJECT) == _UP:
                return True
        for line in IPV6.read_text().splitlines() if IPV6.exists() else ():
            destination, length, _, _, _, _, _, _, flags, interface = line.split()
            if not int(destination, 16) and not int(length, 16) and interface != "lo" and int(flags, 16) & (_UP | _REJECT) == _UP:
                return True
    except (OSError, ValueError):
        return True
    return False


def wait(seconds: float = SECONDS, pause: float = 0.25) -> float:
    """Wait until :func:`ready`, for at most ``seconds``, and return how long that took."""
    started = time.monotonic()
    while not ready() and time.monotonic() - started < seconds:
        time.sleep(pause)
    return time.monotonic() - started
