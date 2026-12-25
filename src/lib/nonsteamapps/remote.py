"""The TV's remote: keep the daemon that reads it over HDMI-CEC from typing more than the remote means.

SteamOS reads the remote with Valve's ``cecd``, which presses a key of its virtual keyboard on each
``<User Control Pressed>`` from the TV and lets it go on ``<User Control Released>``. It waits for that release
however long it takes, where the kernel's own CEC input lets a key go 550 milliseconds after its last press.
TVs send the commands of their own menus, such as Home's "device root menu", and then show that menu without
sending the release, so the key stays down. NonSteamApps gives ``cecd`` its own key mappings without those menus,
in ``cecd/config.d`` under ``$XDG_CONFIG_HOME``, where SteamOS Manager keeps its settings for ``cecd`` too, and asks
the running ``cecd`` to read them again. A record of what was written lets a file the user has since changed or
removed stay as they left it, until the next install.

SteamOS before SteamOS Manager 26.2, older than any SteamOS NonSteamApps supports, started KDE's Plasma Remote
Controllers instead, and NonSteamApps up to 2.52.0 turned off its controller backends (``EnableJoystick`` and
``EnableEvdev`` in ``plasma-remotecontrollersrc``) wherever its service was installed, as SteamOS 3.9 still installs it.
:func:`restore` puts back what it replaced, which NonSteamApps kept in its state.
"""
from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Dict, List, Optional, Sequence

from . import systemd
from .fsutil import atomic_write_bytes, atomic_write_json, read_json

FILE = "plasma-remotecontrollersrc"
GROUP = "General"
BACKENDS = ("EnableJoystick", "EnableEvdev")
UNIT_DIRS = (Path("/usr/lib/systemd/user"), Path("/etc/systemd/user"), Path("/usr/local/lib/systemd/user"))
RECORD = "remote-controllers.json"
CECD_UNIT = "cecd.service"
CECD_FRAGMENT = Path("cecd") / "config.d" / "50-nonsteamapps.toml"
CECD_RECORD = "cecd-mappings.json"
CECD_MAPPINGS = (
    ("select", 28), ("up", 103), ("down", 108), ("left", 105), ("right", 106), ("right-up", 614),
    ("right-down", 615), ("left-up", 616), ("left-down", 617), ("back", 1), ("number-entry-mode", 413),
    ("11", 620), ("12", 621), ("0", 11), ("1", 2), ("2", 3), ("3", 4), ("4", 5), ("5", 6), ("6", 7), ("7", 8),
    ("8", 9), ("9", 10), ("dot", 52), ("enter", 28), ("clear", 355), ("next-favorite", 624), ("channel-up", 402),
    ("channel-down", 403), ("previous-channel", 412), ("sound-select", 213), ("page-up", 104),
    ("page-down", 109), ("power", 116), ("volume-up", 115), ("volume-down", 114), ("mute", 113), ("play", 200),
    ("stop", 166), ("pause", 201), ("record", 167), ("rewind", 168), ("fast-forward", 208), ("eject", 161),
    ("skip-forward", 163), ("skip-backward", 165), ("stop-record", 625), ("pause-record", 626), ("angle", 371),
    ("audio-description", 622), ("3d-mode", 623), ("restore-volume-function", 628),
    ("power-toggle-function", 116), ("power-off-function", 142), ("power-on-function", 143), ("f1", 401),
    ("f2", 398), ("f3", 399), ("f4", 400), ("f5", 63),
)
CECD_LEFT_OUT = (
    "device-root-menu", "device-setup-menu", "contents-menu", "favorite-menu", "media-top-menu",
    "media-context-sensitive-menu", "display-information", "help", "electronic-program-guide",
    "initial-configuration", "internet", "video-on-demand", "timer-programming", "data",
)


def cecd_present(unit_dirs: Optional[Sequence[Path]] = None) -> bool:
    """Whether Valve's ``cecd`` is installed as a user service, as on SteamOS."""
    return any((Path(folder) / CECD_UNIT).is_file() for folder in (UNIT_DIRS if unit_dirs is None else unit_dirs))


def cecd_fragment() -> str:
    """The configuration fragment of ``cecd`` key mappings that leaves out the commands of the TV's own menus."""
    lines = ["# NonSteamApps: cecd's own key mappings, without the TV's menus, whose keys TVs leave pressed", "[mappings]"]
    lines += [f'"{name}" = {code}' for name, code in CECD_MAPPINGS]
    return "\n".join(lines) + "\n"


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _recorded(record: Path) -> Optional[str]:
    return read_json(record).get("sha256")


def leave_out_tv_menus(config_home: Path, record: Path, force: bool) -> bool:
    """Write :func:`cecd_fragment` into ``cecd``'s user configuration; return whether the file changed.

    Without ``force``, as at an update, a fragment the user changed or removed after NonSteamApps wrote it stays as
    it is; an install, with ``force``, writes it again. ``record`` keeps the SHA-256 of what was written.
    """
    target = Path(config_home) / CECD_FRAGMENT
    text = cecd_fragment()
    try:
        current: Optional[str] = target.read_text(encoding="utf-8")
    except FileNotFoundError:
        current = None
    except (OSError, UnicodeDecodeError):
        return False
    written = _recorded(record)
    if current == text:
        if written != _digest(text):
            atomic_write_json(record, {"sha256": _digest(text)})
        return False
    if not force and written is not None and (current is None or _digest(current) != written):
        return False
    if not force and written is None and current is not None:
        return False
    atomic_write_bytes(target, text.encode("utf-8"))
    atomic_write_json(record, {"sha256": _digest(text)})
    return True


def restore_cecd(config_home: Path, record: Path) -> bool:
    """Remove the fragment :func:`leave_out_tv_menus` wrote, where it is unchanged; return whether it was removed."""
    target = Path(config_home) / CECD_FRAGMENT
    written = _recorded(record)
    Path(record).unlink(missing_ok=True)
    try:
        current = target.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return False
    if _digest(current) not in (written, _digest(cecd_fragment())):
        return False
    target.unlink(missing_ok=True)
    return True


def reload_cecd() -> bool:
    """Have a running ``cecd`` read its configuration again, as SteamOS Manager does; return whether ``systemctl`` succeeded."""
    return systemd.succeeds("try-reload-or-restart", CECD_UNIT)


def restore(settings: Path, record: Path) -> bool:
    """Put back the values NonSteamApps up to 2.52.0 replaced in Plasma Remote Controllers' ``settings``, as ``record`` keeps
    them, where they are still NonSteamApps'; return whether the file changed."""
    kept = _load(record)
    if not kept:
        return False
    try:
        lines = Path(settings).read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        lines = None
    except (OSError, UnicodeDecodeError):
        return False
    changed = False
    if lines is not None:
        for key, value in kept.items():
            changed = _put_back(lines, key, value) or changed
        if changed:
            atomic_write_bytes(Path(settings), ("\n".join(lines) + "\n").encode("utf-8"))
    Path(record).unlink(missing_ok=True)
    return changed


def _put_back(lines: List[str], key: str, value: Optional[str]) -> bool:
    """Set ``key`` in ``[General]`` back to ``value``, or remove it for ``None``, where it still reads ``false``."""
    group = None
    for index, line in enumerate(lines):
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            group = stripped[1:-1]
            continue
        name, separator, current = stripped.partition("=")
        if group == GROUP and separator and name.strip() == key and current.strip().lower() == "false":
            if value is None:
                del lines[index]
            else:
                lines[index] = f"{key}={value}"
            return True
    return False


def _load(record: Path) -> Dict[str, Optional[str]]:
    return {key: (value if isinstance(value, str) else None) for key, value in read_json(record).items() if key in BACKENDS}
