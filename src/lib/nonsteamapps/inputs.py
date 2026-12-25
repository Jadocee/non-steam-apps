"""The keyboards the kernel knows, the keys each holds down, and what Game Mode gives them to."""

from __future__ import annotations

import fcntl
import os
import re
import subprocess
from pathlib import Path
from typing import List, NamedTuple, Optional, Tuple

from . import config

DEVICES = Path("/proc/bus/input/devices")
EVENTS = Path("/dev/input")
KEY_BYTES = 96
EVIOCGKEY = 0x80004518 | KEY_BYTES << 16
STEAM_ITSELF = "769"


class Keyboard(NamedTuple):
    """An input device the kernel takes keys from: its name, its IDs (bus, vendor, product, version) and its file in
    :data:`EVENTS`."""

    name: str
    ids: Tuple[int, int, int, int]
    event: str


def keyboards(devices: Path = DEVICES) -> List[Keyboard]:
    """The keyboards in the kernel's list of input devices."""
    try:
        text = Path(devices).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    found = []
    for block in text.split("\n\n"):
        fields = {line[0]: line[3:] for line in block.splitlines() if line[1:3] == ": "}
        ids = dict(part.partition("=")[::2] for part in fields.get("I", "").split())
        handlers = fields.get("H", "").removeprefix("Handlers=").split()
        event = next((handler for handler in handlers if handler.startswith("event")), "")
        if "kbd" in handlers and event:
            name = fields.get("N", "").removeprefix('Name="').rstrip().removesuffix('"')
            found.append(Keyboard(name, tuple(int(ids.get(key, "0"), 16) for key in ("Bus", "Vendor", "Product", "Version")), event))
    return found


def held(devices: Path = DEVICES, events: Path = EVENTS) -> str:
    """The keys any keyboard holds down now, in words, with the keyboards this user may not read."""
    down, closed = [], []
    for keyboard in keyboards(devices):
        try:
            device = os.open(Path(events) / keyboard.event, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC)
        except OSError:
            closed.append(keyboard.name)
            continue
        try:
            keys = fcntl.ioctl(device, EVIOCGKEY, bytes(KEY_BYTES))
            down += [f"key {code} of {keyboard.name}" for code in range(8 * KEY_BYTES) if keys[code // 8] >> code % 8 & 1]
        except OSError:
            closed.append(keyboard.name)
        finally:
            os.close(device)
    return (f"held down: {', '.join(down)}" if down else "no key held down") + (f", as far as can be told without {', '.join(closed)}" if closed else "")


def focus(runtime: Optional[Path]) -> str:
    """Which app Game Mode has in front and which X display it gives the keyboards to, in words, from what gamescope keeps on
    its first display, named in the session's ``runtime`` folder; ``""`` where Game Mode does not run."""
    first = config.read_settings(Path(runtime) / "gamescope-environment").get("DISPLAY") if runtime else None
    if not first:
        return ""
    try:
        said = subprocess.run(["xprop", "-root", "-display", first, "GAMESCOPE_FOCUSED_APP", "GAMESCOPE_KEYBOARD_FOCUS_DISPLAY"],
                              stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=5, check=False).stdout
    except (OSError, subprocess.TimeoutExpired):
        return ""
    app, display = (re.search(rf"^{name}\(CARDINAL\) = (\d+)", said, re.M) for name in ("GAMESCOPE_FOCUSED_APP", "GAMESCOPE_KEYBOARD_FOCUS_DISPLAY"))
    if not app or not display:
        return ""
    name = int(display[1]).to_bytes(4, "little").rstrip(b"\0").decode("ascii", "replace")
    return f"{'Steam' if app[1] == STEAM_ITSELF else f'app {app[1]}'} is in front, and the keyboards type on display {name}"
