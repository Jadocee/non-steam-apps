"""A message on the screen for an app that cannot start.

Steam shows nothing when a shortcut's program ends at once: its loading screen goes and the library is back. The launcher's
reason would stand only in the app's log, so it also shows it in a window of ``zenity``, which SteamOS includes for Steam. In
Game Mode a layout for a gamepad types no keys, so the window closes by itself too.
"""

from __future__ import annotations

import contextlib
import os
import shutil
import subprocess

from . import display

SECONDS = 60
ENDING = "This message closes by itself after a minute."


def show(title: str, *paragraphs: str) -> None:
    """Show ``paragraphs`` in a window called ``title`` until it is closed, where there is a screen and a ``zenity``."""
    zenity = shutil.which("zenity")
    if not zenity or not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        return
    environment = {**os.environ, "GDK_SCALE": "2"} if display.tv_sized(display.screen_height()) else None
    command = [zenity, "--error", "--no-markup", "--width=560", f"--timeout={SECONDS}", "--ok-label=Close", f"--title={title}",
               "--text=" + "\n\n".join([*paragraphs, ENDING])]
    with contextlib.suppress(OSError, subprocess.TimeoutExpired):
        subprocess.run(command, env=environment, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       timeout=SECONDS + 10, check=False)
