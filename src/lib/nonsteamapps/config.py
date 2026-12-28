"""Where NonSteamApps keeps its files, its settings file and its record of installed apps."""

from __future__ import annotations

import hashlib
import os
import re
import shlex
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Set, Tuple, Union

from . import device
from .fsutil import atomic_write_bytes, atomic_write_json, read_json

NAME = "nonsteamapps"
SETTINGS_FILE = f"{NAME}.conf"
_KEY = re.compile(r"[A-Z][A-Z0-9_]*\Z")
_TAG = re.compile(r"[0-9a-f]{8}")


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
        within = self.launcher.is_relative_to(self.home)
        return ("~/" if within else "") + shlex.quote(str(self.launcher.relative_to(self.home) if within else self.launcher))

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
    def recompia(self) -> Path:
        """Recompia's folder, which holds its program, the game it makes, its settings and its saves (see :mod:`recompia`)."""
        return self.profile("recompia", None)

    @property
    def longshot(self) -> Path:
        """Longshot's folder, which holds its launcher, the game it makes, its settings and its saves (see :mod:`longshot`)."""
        return self.profile("longshot", None)

    @property
    def longshot_key(self) -> Path:
        return self.program / "share" / "keys" / "longshot.pem"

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
        """The data of the Helium apps, Files, KytyPS5, Lichii, Recompia and Longshot, one folder per app, which an uninstall without --purge keeps."""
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

    def link_tag(self, exe: str, app_id: str) -> Optional[str]:
        """The tag of the device or install whose link for the app a shortcut runs as ``exe``, ``""`` for the link every device
        shared, or ``None`` where ``exe`` is no link of NonSteamApps for it.

        A device set up afresh gets a new machine ID, and so a new tag, and a home folder kept, or brought from another device,
        still lists the shortcuts of the old one, whose path can differ too.
        """
        link = Path(os.path.normpath(os.path.expanduser(exe)))
        tag = link.parent.name if _TAG.fullmatch(link.parent.name) else ""
        links = link.parent.parent if tag else link.parent
        ours = links.name == "apps" and (links.parent == self.program or links.parent.name == NAME)
        return tag if ours and link.name == app_id else None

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


ON, OFF = ("1", "true", "yes", "on"), ("0", "false", "no", "off", "none")
SWITCH, SCALE, APPS, TEXT = "switch", "scale", "apps", "text"
SETTINGS: Dict[str, Tuple[Union[str, Tuple[str, ...]], str]] = {
    "PROFILE_PER_STEAM_ACCOUNT": (SWITCH, "1"),
    "STEAM_COLLECTION": (TEXT, ""),
    "APP_ICONS": (SWITCH, "1"),
    "HELIUM_SERVICES": (SWITCH, "1"),
    "NATIVE_RESOLUTION": (APPS, "default"),
    "TV_SCALE": (SCALE, "auto"),
    "GAME_MODE_SANDBOX": (SWITCH, "0"),
    "EDEN_CONSOLE_MODE": (("auto", "docked", "handheld", "off"), "auto"),
    "INVISIBLE_WHILE_RUNNING": (APPS, "all"),
    "CLOSE_BEFORE_SLEEP": (APPS, "default"),
    "PAUSE_WHEN_TV_SWITCHES": (APPS, "default"),
    "REMOTE_KEYBOARD": (SWITCH, "on"),
}
"""The settings: what each takes and its default. The apps' own modules read them, each with the default given here."""


def enabled(value: Optional[str], default: bool = False) -> bool:
    """Whether a setting that is on or off is on; one that says neither has its default."""
    word = (value or "").strip().lower()
    return word in ON or default and word not in OFF


def scale(value: str) -> Optional[float]:
    """The number a scale is set to, ``1.5`` or ``1,5``, or ``None`` for ``auto`` and for what is no number from 0.5 to 4."""
    try:
        number = float(value.strip().replace(",", "."))
    except ValueError:
        return None
    return number if 0.5 <= number <= 4 else None


def misread(settings: Mapping[str, str], known: Iterable[str]) -> List[str]:
    """What in ``settings`` cannot be understood, each in a sentence that says what applies instead; ``known`` are the apps' IDs."""
    known = list(known)

    def nearest(word: str, words: Iterable[str]) -> str:
        import difflib
        found = difflib.get_close_matches(word, list(words), 1, 0.75)
        return f"; did you mean {found[0]}?" if found else ""

    found = []
    for name, value in settings.items():
        if name not in SETTINGS:
            found.append(f"{name} is not a setting" + (nearest(name, SETTINGS) or "."))
            continue
        takes, default = SETTINGS[name]
        word = value.strip().lower()
        if takes == TEXT or not word:
            continue
        if takes == APPS:
            wrong = [item for item in word.replace(",", " ").split() if item not in known]
            if wrong and word not in ("all", "default", *ON, *OFF):
                found.extend(f"{name} names {item}, which is not an app's ID" + (nearest(item, [*known, "default", "all", "off"]) or ".") for item in wrong)
        elif takes == SCALE:
            if word != "auto" and scale(word) is None:
                found.append(f"{name}={value} is neither auto nor a number from 0.5 to 4, so {default} applies.")
        elif takes == SWITCH:
            if word not in ON + OFF:
                on, off = ("on", "off") if default == "on" else ("1", "0")
                found.append(f"{name}={value} is neither {on} nor {off}, so {default} applies.")
        elif word not in takes:
            found.append(f"{name}={value} is none of {', '.join(takes[:-1])} and {takes[-1]}, so {default} applies.")
    return found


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
    data, held = shipped.read_bytes(), Path(os.path.realpath(target))
    new = _digest(shipped)
    recorded = stamp.read_text(encoding="utf-8").strip() if stamp.is_file() else ""
    pending = target.with_name(target.name + ".default")
    message = ""
    if not target.exists():
        atomic_write_bytes(held, data)
    else:
        current = _digest(target)
        if current == new:
            pending.unlink(missing_ok=True)
        elif current == recorded:
            atomic_write_bytes(held, data)
            pending.unlink(missing_ok=True)
            message = f"Updated {target} to the new defaults"
        elif new != recorded:
            atomic_write_bytes(pending, data)
            message = f"Kept your {target.name}; the new defaults are in {pending}"
    atomic_write_bytes(stamp, f"{new}\n".encode())
    return message


class Record:
    """Which apps NonSteamApps manages, the Flatpaks it installed itself, and the ports and polkit actions it added for each.

    What it installed and added is kept apart from the apps in use. So an app taken out of Steam but kept installed
    (``remove --keep-app``) stays known as NonSteamApps' own, told apart at the next install from one installed another way,
    such as through Discover, and its port and polkit action go once the app does.
    """

    def __init__(self, path: Path, apps: Iterable[str] = (), flatpaks: Iterable[str] = (), ports: Optional[Dict[str, Dict[str, List[str]]]] = None,
                 actions: Optional[Dict[str, str]] = None) -> None:
        self.path = Path(path)
        self.apps: Dict[str, dict] = {app_id: {} for app_id in apps}
        self.flatpaks: Set[str] = set(flatpaks)
        self.ports: Dict[str, Dict[str, List[str]]] = ports or {}
        self.actions: Dict[str, str] = actions or {}
        self._changes: List[Callable[["Record"], object]] = []

    @classmethod
    def load(cls, path: Path) -> "Record":
        """Read the record; one from before 3.5.0, which kept the ports, polkit actions and, before 3.2.1, the Flatpaks in each
        app's entry, is read too."""
        data = read_json(path)

        def section(name: str, kind: type) -> Dict[str, Any]:
            found = data.get(name)
            return {key: value for key, value in found.items() if isinstance(value, kind)} if isinstance(found, dict) else {}

        entries, ports, actions = section("apps", dict), section("opened_ports", dict), section("polkit_actions", str)
        flatpaks = {name for name in data["flatpaks"] if isinstance(name, str)} if isinstance(data.get("flatpaks"), list) else set()
        for key, entry in entries.items():
            if entry.get("installed_flatpak"):
                flatpaks.add(key)
            if isinstance(entry.get("opened_ports"), dict):
                ports.setdefault(key, entry["opened_ports"])
            if isinstance(entry.get("polkit_action"), str):
                actions.setdefault(key, entry["polkit_action"])
        return cls(path, entries, flatpaks, ports, actions)

    def owns_flatpak(self, app_id: str) -> bool:
        """Whether NonSteamApps installed the app's Flatpak itself."""
        return app_id in self.flatpaks

    def _change(self, change: Callable[["Record"], object]) -> None:
        change(self)
        self._changes.append(change)

    def add(self, app_id: str, installed_flatpak: bool) -> None:
        self._change(lambda record: record.apps.update({app_id: {}}))
        if installed_flatpak:
            self.claim_flatpak(app_id)

    def claim_flatpak(self, app_id: str) -> None:
        """Keep that NonSteamApps installs the app's Flatpak itself."""
        self._change(lambda record: record.flatpaks.add(app_id))

    def forget_flatpak(self, app_id: str) -> None:
        """Forget that NonSteamApps installed the app's Flatpak, once it is uninstalled or found installed another way."""
        self._change(lambda record: record.flatpaks.discard(app_id))

    def opened_ports(self, app_id: str) -> Dict[str, List[str]]:
        """Firewall ports NonSteamApps opened for the app, by zone."""
        return {zone: list(found) for zone, found in self.ports.get(app_id, {}).items()}

    def set_opened_ports(self, app_id: str, ports: Dict[str, List[str]]) -> None:
        self._change(lambda record: record.ports.update({app_id: ports}))

    def polkit_action(self, app_id: str) -> str:
        """Where NonSteamApps installed a polkit action for the app, or nothing (see :mod:`polkit`)."""
        return self.actions.get(app_id, "")

    def set_polkit_action(self, app_id: str, path: str) -> None:
        self._change(lambda record: record.actions.update({app_id: path}))

    def discard(self, app_id: str) -> None:
        self._change(lambda record: record.apps.pop(app_id, None))

    def save(self) -> None:
        """Make the changes made here since the last time in the record as it is now, which another command may have changed meanwhile: an
        install can take an hour."""
        now = Record.load(self.path)
        for change in self._changes:
            change(now)
        atomic_write_json(self.path, {
            "version": 1, "apps": now.apps, "flatpaks": sorted(now.flatpaks),
            "opened_ports": {key: found for key, found in now.ports.items() if found},
            "polkit_actions": {key: found for key, found in now.actions.items() if found},
        })
        self.apps, self.flatpaks, self.ports, self.actions, self._changes = now.apps, now.flatpaks, now.ports, now.actions, []
