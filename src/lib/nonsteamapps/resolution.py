"""Let Steam run the apps at the TV's full resolution in Game Mode, as if chosen in each one's properties.

In Game Mode, Steam runs a game at no more than its **Maximum Game Resolution**, whose default is 1080p on a Steam
Machine, so a 4K TV shows an app enlarged and soft; **Native** is the TV's own. Steam keeps the choice, for each account,
in ``localconfig.vdf``, as ``ResolutionOverride2`` under the shortcut's app ID, and still reads ``ResolutionOverride``, where
it was kept before late 2026, while the newer is missing. NonSteamApps sets it only where neither is there, with a mark of
its own beside it, and takes back only what still carries that mark, so a resolution chosen in Steam stays.

An app that runs games keeps Steam's own choice, made for their speed (see :attr:`apps.App.runs_games`), and so does every
app on a Steam Frame, which has no TV, unless ``NATIVE_RESOLUTION`` says otherwise.

Steam keeps the file's contents in memory and writes them back, so the file is changed only while Steam is closed. The
rest of it, which holds much else of the account's, stays as it is, byte for byte, and a backup is kept.
"""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Dict, List, Mapping, Optional

from . import config, device, vdf
from .fsutil import atomic_write_bytes
from .steam import BACKUP_SUFFIX, config_dir

SETTING = "NATIVE_RESOLUTION"
SHORTCUTS = ("UserLocalConfigStore", "Software", "Valve", "Steam", "Shortcuts")
KEY, OLDER_KEY, MARKER = "ResolutionOverride2", "ResolutionOverride", "nonsteamapps"
NATIVE = "Native"


def applies(value: Optional[str], app, here: Optional[device.Device] = None) -> bool:
    """Whether ``NATIVE_RESOLUTION``'s ``value`` gives ``app`` the TV's own resolution on ``here``, this device unless given:
    ``default``, as when unset, gives it to every app that runs no games; otherwise ``all``, ``off`` or a list of app IDs."""
    here = here or device.current()
    return config.covers(value, app.id, default=here.tv and not app.runs_games)


def config_file(root: Path, account: int) -> Path:
    return config_dir(root, account) / "localconfig.vdf"


def _read(path: Path) -> str:
    return path.read_bytes().decode("utf-8", "surrogateescape")


def _chosen(entry) -> str:
    """The resolution a shortcut's ``entry`` holds, as Steam reads it, or ``""``."""
    return str(entry.get(KEY) or entry.get(OLDER_KEY) or "") if isinstance(entry, vdf.KeyValues) else ""


def _ours(entry) -> bool:
    return isinstance(entry, vdf.KeyValues) and MARKER in entry and entry.get(MARKER) == entry.get(KEY)


def assign(root: Path, account: int, wanted: Mapping[int, bool], dry_run: bool = False) -> Optional[List[int]]:
    """Give the shortcuts whose app IDs ``wanted`` maps to true the TV's own resolution, and take NonSteamApps' choice back from the rest.

    Return the app IDs that change, or ``None`` where the account's file cannot be read or written. An account that has no such file
    yet has nothing to change. ``dry_run`` writes nothing; without it, call this only while Steam is closed.
    """
    changed: List[int] = []

    def change(shortcuts: vdf.KeyValues) -> bool:
        for appid, native in wanted.items():
            entry = shortcuts.get(str(appid))
            if native and not _chosen(entry):
                entry = entry if isinstance(entry, vdf.KeyValues) else vdf.KeyValues()
                entry.set(KEY, NATIVE, vdf.STRING)
                entry.set(MARKER, NATIVE, vdf.STRING)
                shortcuts.set(str(appid), entry, vdf.MAP)
            elif not native and _ours(entry):
                entry.remove(KEY)
                entry.remove(MARKER)
                if not len(entry):
                    shortcuts.remove(str(appid))
            else:
                continue
            changed.append(appid)
        return bool(changed)

    path = config_file(root, account)
    try:
        edited = vdf.edit_block(_read(path), SHORTCUTS, change)
        if edited is not None and not dry_run:
            shutil.copy2(path, path.with_name(path.name + BACKUP_SUFFIX))
            atomic_write_bytes(path, edited.encode("utf-8", "surrogateescape"))
    except FileNotFoundError:
        return []
    except (OSError, vdf.VdfError):
        return None
    return changed


def described(root: Path, account: int) -> Dict[int, str]:
    """In words, the resolution of each shortcut that has one of its own, by app ID, or nothing where the account's file cannot be read."""
    found: Dict[int, str] = {}

    def look(shortcuts: vdf.KeyValues) -> bool:
        for appid, entry in shortcuts.items():
            if appid.isdecimal() and _chosen(entry):
                found[int(appid)] = f"{_chosen(entry)}, {'set by NonSteamApps' if _ours(entry) else 'chosen in Steam'}"
        return False

    try:
        vdf.edit_block(_read(config_file(root, account)), SHORTCUTS, look)
    except (OSError, vdf.VdfError):
        return {}
    return found
