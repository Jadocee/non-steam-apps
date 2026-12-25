"""Install, update, remove and run apps from Flathub with the ``flatpak`` command."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

from . import ui

REMOTE = "flathub"
REMOTE_URL = "https://dl.flathub.org/repo/flathub.flatpakrepo"
SYSTEM = Path("/var/lib/flatpak")

_COUNTS = re.compile(r"(\d+)\s*/\s*(\d+)")
_PERCENT = re.compile(r"(\d{1,3})\s?%|%\s?(\d{1,3})")
_DURATION = re.compile(r"\d+(?::\d\d)+")
_LABEL = re.compile(r"^\w+: ")
X11 = ("--nosocket=fallback-x11", "--socket=x11")
"""``flatpak run`` options that give an app X11 where Flatpak finds a Wayland display too. An app may ask for X11 only where
there is none (``fallback-x11``). Flatpak 1.16, the Steam Frame's, keeps to that beside ``--socket=x11``, and takes X11 away
as well where the fallback is turned off after it, so the order counts."""


class FlatpakError(RuntimeError):
    """A ``flatpak`` command failed."""


def installations(home: Path) -> List[Path]:
    """The folders of Flatpak's per-user and system-wide installations."""
    user = os.environ.get("FLATPAK_USER_DIR") or str(Path(home) / ".local" / "share" / "flatpak")
    return [Path(user), Path(os.environ.get("FLATPAK_SYSTEM_DIR") or SYSTEM)]


class Progress:
    """Reads the progress that ``flatpak install`` or ``update`` prints without ``--noninteractive`` when its output is not a terminal.

    As each operation starts, such as a runtime or the app, Flatpak prints a line like ``Installing 2/4…`` or
    ``Updating 1/3…``, and then, as it goes on, that line again with a bar, a percentage and the speed after it (as
    Flatpak 1.14 to 1.18 do). Only that shape is relied on, not the words, which are in the user's language.
    """

    def __init__(self) -> None:
        self.previous = ""
        self.heading = ""
        self.operation = 0
        self.operations = 0

    def read(self, line: str) -> Optional[Tuple[float, str]]:
        """How far the whole install or update has got, from 0 to 1, and what it is doing, when ``line`` says so."""
        line = line.rstrip("\r\n")
        if not (self.heading and line.startswith(self.heading + " ")):
            if not (self.previous and line.startswith(self.previous + " ")):
                self.previous = line
                return None
            self._start(self.previous)
        found = _PERCENT.search(line, len(self.heading) + 1)
        if not found:
            return None
        percent = min(int(found.group(1) or found.group(2)), 100)
        operations = max(self.operations, self.operation)
        words = [f"part {self.operation} of {operations}"] if operations > 1 else []
        words.append(f"{percent}%")
        speed = " ".join(word for word in line[found.end():].split() if not _DURATION.fullmatch(word))
        if speed:
            words.append(speed)
        return min((self.operation - 1 + percent / 100) / operations, 1.0), ", ".join(words)

    def _start(self, heading: str) -> None:
        self.heading = heading
        counts = _COUNTS.search(heading)
        if counts:
            self.operation, self.operations = int(counts.group(1)), int(counts.group(2))
        else:
            self.operation += 1


@dataclass(frozen=True)
class Installed:
    version: str
    installation: str


class Flatpak:
    """Thin wrapper around the ``flatpak`` command; apps NonSteamApps installs go into the user installation."""

    def __init__(self, command: str = "flatpak") -> None:
        self.command = command

    def available(self) -> bool:
        return shutil.which(self.command) is not None

    def _call(self, *args: str, quiet: bool = False) -> None:
        """Run ``flatpak args``, or while a progress bar is shown, follow it on the bar (see :meth:`_follow`), where the
        error says why Flatpak failed, in Flatpak's own words."""
        if ui.progressing():
            self._follow(*args)
            return
        stream = subprocess.DEVNULL if quiet else None
        try:
            result = subprocess.run([self.command, *args], stdin=subprocess.DEVNULL, stdout=stream, check=False)
        except OSError as exc:
            raise FlatpakError(f"could not run {ui.reason(exc)}") from exc
        if result.returncode != 0:
            raise FlatpakError(f"'flatpak {' '.join(args)}' failed with exit status {result.returncode}")

    def _follow(self, *args: str) -> None:
        """Run ``flatpak args`` with its progress on the progress bar, and print what it says on stderr above the bar."""
        reader = Progress()
        with tempfile.TemporaryFile() as said:
            try:
                process = subprocess.Popen([self.command, *args], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=said,
                                           env={**os.environ, "FLATPAK_FANCY_OUTPUT": "0"}, encoding="utf-8", errors="replace")
            except OSError as exc:
                raise FlatpakError(f"could not run {ui.reason(exc)}") from exc
            with process:
                for line in process.stdout:
                    found = reader.read(line)
                    if found:
                        ui.advance(*found)
            said.seek(0)
            lines = [line.strip() for line in said.read().decode("utf-8", "replace").splitlines() if line.strip()]
        failed = process.returncode != 0
        for line in lines[:-1] if failed else lines:
            ui.info(line)
        if failed:
            raise FlatpakError(_LABEL.sub("", lines[-1]) if lines else f"'flatpak {' '.join(args)}' failed with exit status {process.returncode}")

    def installed(self) -> Dict[str, Installed]:
        """What :meth:`listed` says, or, where Flatpak cannot say, as with one damaged installation among them, what its folders show, which
        name no version."""
        try:
            return self.listed()
        except FlatpakError:
            user, system = installations(Path.home())
            return {active.parents[1].name: Installed("", name) for name, folder in (("system", system), ("user", user))
                    for active in folder.glob("app/*/current/active")}

    def present(self, app_id: str, home: Path) -> bool:
        """Whether ``app_id`` is installed, as Flatpak's own folders show, or else as Flatpak says; where that cannot be told, it is."""
        if any((folder / "app" / app_id / "current" / "active").exists() for folder in installations(home)):
            return True
        try:
            return app_id in self.listed()
        except FlatpakError:
            return True

    def listed(self) -> Dict[str, Installed]:
        """Map installed app IDs to their version and installation, preferring the user installation."""
        try:
            output = subprocess.run(
                [self.command, "list", "--app", "--columns=application,version,installation"],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                check=True,
            ).stdout
        except OSError as exc:
            raise FlatpakError(f"could not run {ui.reason(exc)}") from exc
        except subprocess.CalledProcessError as exc:
            raise FlatpakError(f"Flatpak could not list its apps: {exc.stderr.strip() or f'exit status {exc.returncode}'}") from exc
        apps: Dict[str, Installed] = {}
        for line in output.splitlines():
            app_id, version, installation = line.split("\t")
            if app_id not in apps or installation == "user":
                apps[app_id] = Installed(version, installation)
        return apps

    @staticmethod
    def _noninteractive() -> Tuple[str, ...]:
        """``--noninteractive``, unless a progress bar is shown (see :func:`ui.progress`).

        ``--noninteractive`` prints no progress, so under a bar it is left out and Flatpak's progress goes to the bar
        (see :class:`Progress`); ``-y``, which ``--noninteractive`` implies, answers Flatpak's questions as it does.
        """
        return () if ui.progressing() else ("--noninteractive",)

    def install(self, app_id: str) -> None:
        """Install ``app_id`` from Flathub into the user installation."""
        self._call("remote-add", "--user", "--if-not-exists", REMOTE, REMOTE_URL)
        self._call("install", "--user", *self._noninteractive(), "-y", REMOTE, app_id)

    def update(self, app_ids: Sequence[str], quiet: bool = False) -> None:
        """Update ``app_ids`` in the user installation."""
        if app_ids:
            self._call("update", "--user", *self._noninteractive(), "-y", *app_ids, quiet=quiet)

    def uninstall(self, app_id: str) -> None:
        self._call("uninstall", "--user", "--noninteractive", "-y", app_id)

    def remove_unused(self) -> None:
        self._call("uninstall", "--user", "--unused", "--noninteractive", "-y", quiet=True)

    def run_args(self, app_id: str, args: Sequence[str] = (), options: Sequence[str] = ()) -> List[str]:
        return [self.command, "run", *options, app_id, *args]

    def run_quietly(self, app_id: str, args: Sequence[str]) -> int:
        """Run the app to completion with ``args`` (for its own maintenance options) and return its status."""
        try:
            return subprocess.run(
                self.run_args(app_id, args),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=120,
                check=False,
            ).returncode
        except (OSError, subprocess.TimeoutExpired):
            return -1
