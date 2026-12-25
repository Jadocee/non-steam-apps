"""Give shortcuts one of Valve's controller layouts, as if chosen in Steam.

Steam keeps a non-Steam shortcut's layout per Steam account and controller type in
``steamapps/common/Steam Controller Configs/<account>/config/configset_<type>.vdf``,
under the shortcut's lower-cased name; this is the format Steam ROM Manager writes.
Valve's layouts live in ``controller_base/templates``. An entry is only written
where the user has not picked a layout, unless an install puts NonSteamApps'
layouts back, and only removed where it is still ours.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Dict, Iterable, List, Mapping

from . import vdf
from .fsutil import atomic_write_bytes

MARKER = "nonsteamapps"
_UNSAFE = re.compile(r'[/\\?%*:|"<>.]')


def entry_name(title: str) -> str:
    """The key Steam files a shortcut's layout under."""
    return _UNSAFE.sub("", (title or "").lower())


def templates_dir(root: Path) -> Path:
    return Path(root) / "controller_base" / "templates"


def config_dir(root: Path, account: int) -> Path:
    return Path(root) / "steamapps" / "common" / "Steam Controller Configs" / str(account) / "config"


def _title(mappings: vdf.KeyValues) -> str:
    localization = mappings.get("localization")
    english = localization.get("english") if isinstance(localization, vdf.KeyValues) else None
    title = english.get("title") if isinstance(english, vdf.KeyValues) else None
    return str(title or mappings.get("title") or "")


def find_templates(root: Path, title: str) -> Dict[str, str]:
    """Map each controller type to Valve's layout file called ``title`` (in English) for it.

    Where Valve has two files with one title for a controller, the plain ``_joystick`` one is chosen.
    """
    found: Dict[str, str] = {}
    directory = templates_dir(root)
    if not directory.is_dir():
        return found
    for path in sorted(directory.glob("*.vdf"), key=lambda path: ("_joystick" not in path.name, path.name)):
        if MARKER in path.name:
            continue
        try:
            mappings = vdf.loads_text(path.read_text(encoding="utf-8", errors="replace")).get("controller_mappings")
        except (OSError, vdf.VdfError):
            continue
        if not isinstance(mappings, vdf.KeyValues):
            continue
        kind = str(mappings.get("controller_type") or "")
        if kind.startswith("controller_") and _title(mappings).strip().lower() == title.strip().lower():
            found.setdefault(kind, path.name)
    return found


def _load(path: Path) -> vdf.KeyValues:
    try:
        return vdf.loads_text(path.read_text(encoding="utf-8", errors="surrogateescape"))
    except FileNotFoundError:
        return vdf.KeyValues()


def _save(path: Path, data: vdf.KeyValues) -> None:
    atomic_write_bytes(path, vdf.dumps_text(data).encode("utf-8", "surrogateescape"))


def _section(root: vdf.KeyValues) -> vdf.KeyValues:
    section = root.get("controller_config")
    if not isinstance(section, vdf.KeyValues):
        section = vdf.KeyValues()
        root.set("controller_config", section, vdf.MAP)
    return section


def _state(entry, template: str) -> str:
    """``missing``, ``user`` (a layout the user picked), ``current`` (ours, this template) or ``ours`` (another of ours)."""
    if not isinstance(entry, vdf.KeyValues) or not len(entry):
        return "missing"
    if entry.get(MARKER) is None:
        return "user"
    return "current" if entry.get("template") == template else "ours"


def assign(root: Path, account: int, wanted: Mapping[str, Mapping[str, str]], force: bool = False, dry_run: bool = False) -> List[str]:
    """Give each shortcut in ``wanted`` its layouts, by controller type; return the controller types whose file changes.

    A layout the user picked stays, unless ``force``. ``dry_run`` writes nothing.
    """
    changed = []
    for kind in sorted({kind for layouts in wanted.values() for kind in layouts}):
        path = config_dir(root, account) / f"configset_{kind}.vdf"
        try:
            data = _load(path)
        except (OSError, vdf.VdfError):
            continue
        section = _section(data)
        stale = [(entry_name(title), layouts[kind]) for title, layouts in wanted.items() if kind in layouts
                 and _state(section.get(entry_name(title)), layouts[kind]) in ("missing", "ours", *(["user"] if force else []))]
        for name, template in stale:
            fresh = vdf.KeyValues()
            fresh.set("template", template, vdf.STRING)
            fresh.set(MARKER, "1", vdf.STRING)
            section.set(name, fresh, vdf.MAP)
        if stale:
            changed.append(kind)
            if not dry_run:
                _save(path, data)
    return changed


def release(root: Path, account: int, titles: Iterable[str]) -> List[str]:
    """Remove the layouts NonSteamApps gave the shortcuts called ``titles``; return the controller types changed."""
    names = {entry_name(title) for title in titles}
    released = []
    for path in sorted(config_dir(root, account).glob("configset_controller_*.vdf")):
        try:
            data = _load(path)
        except (OSError, vdf.VdfError):
            continue
        section = data.get("controller_config")
        ours = [name for name in names if isinstance(section, vdf.KeyValues) and _state(section.get(name), "") == "ours"]
        for name in ours:
            section.remove(name)
        if ours:
            _save(path, data)
            released.append(path.stem[len("configset_"):])
    return released
