"""Where NonSteamApps keeps its files, its settings file and its record of installed apps."""

from __future__ import annotations

import hashlib
import os
import re
import shlex
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Iterable, List, Mapping, Optional, Set

from . import device
from .fsutil import atomic_write_json, read_json

NAME = "nonsteamapps"
SETTINGS_FILE = f"{NAME}.conf"
_KEY = re.compile(r"[A-Z][A-Z0-9_]*\Z")


def xdg_dir(environ: Mapping[str, str], variable: str, home: Path, fallback: str) -> Path:
    value = environ.get(variable, "")
    return Path(value) if os.path.isabs(value) else home / fallback


@dataclass(frozen=True)
class Paths:
    home: Path
    program: Path
    config: Path
    state: Path
    systemd: Path
    applications: Path

    @classmethod
    def detect(cls, program: Optional[Path] = None, environ: Optional[Mapping[str, str]] = None) -> "Paths":
        environ = os.environ if environ is None else environ
        home = Path(environ.get("HOME") or Path.home())
        config_home = xdg_dir(environ, "XDG_CONFIG_HOME", home, ".config")
        return cls(
            home=home,
            program=Path(program) if program else Path(__file__).resolve().parents[2],
            config=config_home / NAME,
            state=xdg_dir(environ, "XDG_STATE_HOME", home, ".local/state") / NAME,
            systemd=config_home / "systemd" / "user",
            applications=xdg_dir(environ, "XDG_DATA_HOME", home, ".local/share") / "applications",
        )

    @property
    def launcher(self) -> Path:
        return self.program / "bin" / NAME

    @property
    def command(self) -> str:
        """What to type in a terminal to run NonSteamApps: its name where the shell finds it there, otherwise its path from ``~``."""
        found = shutil.which(NAME)
        if found and os.path.realpath(found) == os.path.realpath(self.launcher):
            return NAME
        return f"~/{self.launcher.relative_to(self.home)}" if self.launcher.is_relative_to(self.home) else str(self.launcher)

    @property
    def settings(self) -> Path:
        return self.config / SETTINGS_FILE

    @property
    def record(self) -> Path:
        return self.state / "apps.json"

    @property
    def artwork_record(self) -> Path:
        """What NonSteamApps last put in Steam's grid folders, so an update keeps artwork the user chose."""
        return self.state / "artwork.json"

    @property
    def command_record(self) -> Path:
        """What NonSteamApps added to put its command on the user's ``PATH`` (see :mod:`onpath`)."""
        return self.state / "command.json"

    @property
    def taskbar_record(self) -> Path:
        """The launchers of SteamOS's own apps NonSteamApps pinned to Desktop Mode's taskbar, or found pinned (see :func:`desktop.pin_once`)."""
        return self.state / "taskbar.json"

    @property
    def source(self) -> Path:
        """Where the installer took NonSteamApps from, which updates fetch it from again."""
        return self.state / "source.json"

    @property
    def helium(self) -> Path:
        return self.program / "helium"

    @property
    def helium_key(self) -> Path:
        return self.program / "share" / "keys" / "helium.asc"

    @property
    def kyty(self) -> Path:
        """KytyPS5's builds; each Steam account's KytyPS5 data is in its profile."""
        return self.program / "kytyps5"

    @property
    def lichii(self) -> Path:
        """Lichii's AppImages; each Steam account's Lichii data is in its profile."""
        return self.program / "lichii"

    @property
    def nx2(self) -> Path:
        """Eden-NX2's source, the repository of its builds and their caches; its data is in its Flatpak's folder."""
        return self.program / "eden-nx2"

    @property
    def focus_extension(self) -> Path:
        """The Helium extension that outlines the link or button the arrow keys reach."""
        return self.extension("focus")

    def extension(self, name: str) -> Path:
        """One of NonSteamApps' Helium extensions (see :attr:`apps.Browser.extensions`)."""
        return self.program / "share" / "extensions" / name

    @property
    def userstyles(self) -> Path:
        """Style sheets that apps such as VacuumTube load from their data folder (see :attr:`apps.App.userstyles`)."""
        return self.program / "share" / "userstyles"

    @property
    def profiles(self) -> Path:
        """Helium profiles, one folder per app; kept when NonSteamApps is uninstalled without --purge."""
        return self.program / "profiles"

    def profile(self, app_id: str, account: Optional[int]) -> Path:
        return self.profiles / app_id / (str(account) if account else "shared")

    @property
    def app_links(self) -> Path:
        """This device's app links (see :func:`device.tag`). Steam derives each shortcut's app ID from its link's path,
        so a device's shortcuts have IDs of their own."""
        return self.program / "apps" / device.tag()

    def app_link(self, app_id: str) -> Path:
        return self.app_links / app_id

    def shared_app_link(self, app_id: str) -> Path:
        """The app's link before 2.52.0, the same on every device, as its shortcuts' app IDs then were."""
        return self.program / "apps" / app_id

    def artwork(self, app_id: str) -> Path:
        return self.program / "artwork" / app_id

    def desktop_entry(self, app_id: str) -> Path:
        """The app's entry in Desktop Mode's applications menu, named as its windows' class is."""
        return self.applications / f"{NAME}-{app_id}.desktop"

    @property
    def plasma_layout(self) -> Path:
        """Plasma's panels and their widgets, which it reads when it starts."""
        return self.config.parent / "plasma-org.kde.plasma.desktop-appletsrc"

    def log(self, app_id: str) -> Path:
        return self.state / f"{app_id}.log"


def parse_settings(text: str) -> Dict[str, str]:
    """Read ``KEY=value`` lines, ignoring comments, blank lines and malformed keys."""
    settings: Dict[str, str] = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        if not _KEY.match(key):
            continue
        try:
            words = shlex.split(value, comments=True)
        except ValueError:
            words = [value.strip()]
        settings[key] = " ".join(words)
    return settings


def read_settings(path: Path) -> Dict[str, str]:
    try:
        return parse_settings(Path(path).read_text(encoding="utf-8", errors="replace"))
    except OSError:
        return {}


def enabled(value: Optional[str], default: bool = False) -> bool:
    if value is None or not value.strip():
        return default
    return value.strip().lower() in ("1", "true", "yes", "on")


def covers(value: Optional[str], app_id: str, default: bool) -> bool:
    """Whether a setting that names apps covers ``app_id``: ``all``, ``off``, or a list of app IDs.

    Unset, or ``default``, it is ``default``; set but empty, it is off.
    """
    if value is None or value.strip().lower() == "default":
        return default
    text = value.strip().lower()
    if text in ("all", "1", "on", "yes", "true"):
        return True
    if text in ("", "off", "0", "no", "none", "false"):
        return False
    return app_id.lower() in text.replace(",", " ").split()


def _digest(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def install_defaults(shipped: Path, target: Path) -> str:
    """Install ``shipped`` as ``target`` without overwriting the user's edits.

    Returns a message describing anything the user should know, or ``""``.
    """
    target.parent.mkdir(parents=True, exist_ok=True)
    stamp = target.with_name(f".{target.name}.sha256")
    new = _digest(shipped)
    recorded = stamp.read_text(encoding="utf-8").strip() if stamp.is_file() else ""
    pending = target.with_name(target.name + ".default")
    message = ""
    if not target.exists():
        shutil.copyfile(shipped, target)
    else:
        current = _digest(target)
        if current == new:
            pending.unlink(missing_ok=True)
        elif current == recorded:
            shutil.copyfile(shipped, target)
            pending.unlink(missing_ok=True)
            message = f"Updated {target} to the new defaults"
        else:
            shutil.copyfile(shipped, pending)
            message = f"Kept your {target.name}; the new defaults are in {pending}"
    stamp.write_text(new + "\n", encoding="utf-8")
    return message


def set_setting(path: Path, key: str, value: str) -> None:
    """Change ``key`` in a settings file in place, appending it when absent."""
    lines = Path(path).read_text(encoding="utf-8").splitlines()
    pattern = re.compile(rf"\s*{re.escape(key)}\s*=")
    for index, line in enumerate(lines):
        if pattern.match(line):
            lines[index] = f"{key}={value}"
            break
    else:
        lines.append(f"{key}={value}")
    Path(path).write_text("\n".join(lines) + "\n", encoding="utf-8")


class Record:
    """Which apps NonSteamApps manages, the Flatpaks it installed itself, and the ports and polkit actions it added for each.

    The Flatpaks it installed are kept apart from the apps in use, so that an app taken out of Steam but kept installed
    (``remove --keep-app``) stays known as NonSteamApps' own, and is told apart at the next install from one installed
    another way, such as through Discover.
    """

    def __init__(self, path: Path, apps: Optional[Dict[str, dict]] = None, flatpaks: Iterable[str] = ()) -> None:
        self.path = Path(path)
        self.apps: Dict[str, dict] = apps or {}
        self.flatpaks: Set[str] = set(flatpaks)

    @classmethod
    def load(cls, path: Path) -> "Record":
        """Read the record; one from before 3.2.1, which kept ``installed_flatpak`` in each app's entry, is read too."""
        data = read_json(path)
        apps = data.get("apps")
        if not isinstance(apps, dict):
            return cls(path)
        entries = {key: value for key, value in apps.items() if isinstance(value, dict)}
        flatpaks = {name for name in data.get("flatpaks", []) if isinstance(name, str)} if isinstance(data.get("flatpaks"), list) else set()
        for key, entry in entries.items():
            if entry.pop("installed_flatpak", False):
                flatpaks.add(key)
        return cls(path, entries, flatpaks)

    def managed(self) -> List[str]:
        return list(self.apps)

    def owns_flatpak(self, app_id: str) -> bool:
        """Whether NonSteamApps installed the app's Flatpak itself."""
        return app_id in self.flatpaks

    def add(self, app_id: str, installed_flatpak: bool) -> None:
        self.apps.setdefault(app_id, {})
        if installed_flatpak:
            self.flatpaks.add(app_id)

    def forget_flatpak(self, app_id: str) -> None:
        """Forget that NonSteamApps installed the app's Flatpak, once it is uninstalled or found installed another way."""
        self.flatpaks.discard(app_id)

    def opened_ports(self, app_id: str) -> Dict[str, List[str]]:
        """Firewall ports NonSteamApps opened for the app, by zone."""
        ports = self.apps.get(app_id, {}).get("opened_ports")
        return {zone: list(found) for zone, found in ports.items()} if isinstance(ports, dict) else {}

    def set_opened_ports(self, app_id: str, ports: Dict[str, List[str]]) -> None:
        entry = self.apps.setdefault(app_id, {})
        if ports:
            entry["opened_ports"] = ports
        else:
            entry.pop("opened_ports", None)

    def polkit_action(self, app_id: str) -> str:
        """Where NonSteamApps installed a polkit action for the app, or nothing (see :mod:`polkit`)."""
        path = self.apps.get(app_id, {}).get("polkit_action")
        return path if isinstance(path, str) else ""

    def set_polkit_action(self, app_id: str, path: str) -> None:
        entry = self.apps.setdefault(app_id, {})
        if path:
            entry["polkit_action"] = path
        else:
            entry.pop("polkit_action", None)

    def discard(self, app_id: str) -> None:
        self.apps.pop(app_id, None)

    def save(self) -> None:
        atomic_write_json(self.path, {"version": 1, "apps": self.apps, "flatpaks": sorted(self.flatpaks)})
