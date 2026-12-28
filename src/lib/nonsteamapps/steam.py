"""Steam library integration: locate the client, manage non-Steam shortcuts and artwork."""

from __future__ import annotations

import dataclasses
import hashlib
import json
import os
import re
import zlib
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Iterable, List, Mapping, Optional, Sequence, Set, Tuple

from . import device, vdf
from .fsutil import atomic_write_bytes, atomic_write_json, back_up, read_json

STEAM_ID64_BASE = 76561197960265728
MAX_ACCOUNT_ID = 0xFFFFFFFF
ABOVE_STEAM_APPS = 0x800000
BACKUP_SUFFIX = ".nonsteamapps.bak"

ARTWORK_SLOTS = {
    "capsule": "{appid}p",
    "wide": "{appid}",
    "hero": "{appid}_hero",
    "logo": "{appid}_logo",
    "icon": "{appid}_icon",
}
ARTWORK_EXTENSIONS = (".png", ".jpg", ".jpeg", ".webp", ".ico")
ACCOUNT_PLACEHOLDER = "{account}"
_ACCOUNT_OPTION = re.compile(r"(?:^|\s)--steam-account(?:=|\s+)\d+(?=\s|$)")


class SteamError(RuntimeError):
    """Raised for Steam-related problems that should be reported to the user."""


@dataclass
class ShortcutSpec:
    name: str
    exe: str
    start_dir: str
    launch_options: str = ""


@dataclass
class ShortcutResult:
    account: int
    appid: int
    name: str
    created: bool = False
    changed: bool = True


def shortcut_appid(exe: str, name: str) -> int:
    """Return the unsigned 32-bit ID Steam derives for a non-Steam shortcut.

    A Steam Frame's gets :data:`ABOVE_STEAM_APPS` too, so that the number Steam cuts it to there (see :func:`cut_appid`)
    is no Steam game's.
    """
    return zlib.crc32((exe + name).encode("utf-8")) | 0x80000000 | (ABOVE_STEAM_APPS if device.current().frame else 0)


def cut_appid(appid: int) -> Optional[int]:
    """The number by which a Steam Frame's Steam looks up the controller layout of the shortcut ``appid``, whose lower 24 bits
    are all it goes by (steam-for-linux #13851), or ``None`` on another device or where a Steam game could have that number."""
    return appid & 0xFFFFFF if device.current().frame and appid & ABOVE_STEAM_APPS else None


def to_signed32(value: int) -> int:
    value &= 0xFFFFFFFF
    return value - (1 << 32) if value >= (1 << 31) else value


def to_unsigned32(value: int) -> int:
    return value & 0xFFFFFFFF


def to_account_id(steam_id: int) -> int:
    return steam_id - STEAM_ID64_BASE if steam_id >= STEAM_ID64_BASE else steam_id


def quote(path: str) -> str:
    return path if len(path) >= 2 and path[0] == path[-1] == '"' else f'"{path}"'


def unquote(value: str) -> str:
    value = value.strip()
    return value[1:-1] if len(value) >= 2 and value[0] == value[-1] == '"' else value


def _same_path(left: str, right: str) -> bool:
    return os.path.normpath(os.path.expanduser(left)) == os.path.normpath(os.path.expanduser(right))


def steam_root_candidates(home: Optional[Path] = None) -> List[Path]:
    home = Path(home) if home else Path.home()
    return [home / ".local/share/Steam", home / ".steam/steam", home / ".steam/root"]


def find_steam_root(home: Optional[Path] = None) -> Optional[Path]:
    """Locate the native Steam installation that owns ``userdata``."""
    return next((candidate.resolve() for candidate in steam_root_candidates(home) if (candidate / "userdata").is_dir()), None)


def library_folders(root: Path) -> List[Path]:
    """The folders of Steam's game libraries, as ``steamapps/libraryfolders.vdf`` lists them."""
    try:
        data = vdf.loads_text((Path(root) / "steamapps" / "libraryfolders.vdf").read_text(encoding="utf-8", errors="replace"))
    except (OSError, vdf.VdfError):
        return []
    folders = data.get("libraryfolders")
    entries = folders.values() if isinstance(folders, vdf.KeyValues) else []
    return [Path(entry.get("path")) for entry in entries if isinstance(entry, vdf.KeyValues) and isinstance(entry.get("path"), str)]


def account_ids(root: Path) -> List[int]:
    userdata = Path(root) / "userdata"
    if not userdata.is_dir():
        return []
    return sorted(
        int(child.name)
        for child in userdata.iterdir()
        if child.is_dir() and child.name.isdecimal() and int(child.name) > 0
    )


def _login_users(root: Path) -> List[Tuple[int, vdf.KeyValues]]:
    path = Path(root) / "config" / "loginusers.vdf"
    try:
        data = vdf.loads_text(path.read_text(encoding="utf-8", errors="replace"))
    except (OSError, vdf.VdfError):
        return []
    users = data.get("users")
    if not isinstance(users, vdf.KeyValues):
        return []
    return [
        (to_account_id(int(steam_id)), info)
        for steam_id, info in users.items()
        if steam_id.isdecimal() and isinstance(info, vdf.KeyValues)
    ]


def most_recent_account(root: Path) -> Optional[int]:
    """Return the account ID of the user Steam marks as most recently signed in."""
    best, best_stamp = None, -1
    for account, info in _login_users(root):
        if str(info.get("MostRecent", "0")) == "1":
            return account
        stamp = str(info.get("Timestamp", "0"))
        if stamp.isdecimal() and int(stamp) > best_stamp:
            best, best_stamp = account, int(stamp)
    return best


def account_names(root: Path) -> Dict[int, str]:
    """Map account IDs to the display names Steam remembers for them."""
    return {
        account: str(info.get("PersonaName") or info.get("AccountName") or "")
        for account, info in _login_users(root)
    }


def launch_account(root: Optional[Path], hint: Optional[str] = None) -> Optional[int]:
    """Steam account a launch belongs to.

    Each account's shortcut passes its own ``--steam-account``; launches from
    elsewhere (Desktop Mode, a terminal) fall back to the most recent sign-in.
    """
    hint = str(hint or "").strip()
    account = to_account_id(int(hint)) if hint.isdecimal() else 0
    if 0 < account <= MAX_ACCOUNT_ID:
        return account
    if root is None:
        return None
    recent = most_recent_account(root)
    if recent:
        return recent
    accounts = account_ids(root)
    return accounts[0] if len(accounts) == 1 else None


def merge_launch_options(existing: str, managed: str) -> str:
    """Put ``managed`` options into a shortcut's launch options, keeping anything else the user added."""
    remainder = _ACCOUNT_OPTION.sub("", existing or "").strip()
    if not managed:
        return remainder
    if "%command%" in remainder:
        return remainder.replace("%command%", f"%command% {managed}", 1)
    return f"{managed} {remainder}".strip()


def select_accounts(root: Path, selector: Optional[str] = "auto") -> List[int]:
    """Resolve ``auto``, ``all`` or an account/SteamID64 into account IDs."""
    available = account_ids(root)
    selector = (selector or "auto").strip().lower()
    if selector == "all":
        return available
    if selector == "auto":
        recent = most_recent_account(root)
        return [recent] if recent in available else available
    if selector.isdecimal():
        account = to_account_id(int(selector))
        if account in available:
            return [account]
        raise SteamError(f"Steam account {selector} has no userdata directory in {root}")
    raise SteamError(f"invalid Steam user selector {selector!r}; use auto, all or an account ID")


def config_dir(root: Path, account: int) -> Path:
    return Path(root) / "userdata" / str(account) / "config"


def _new_entry(appid: int, spec: ShortcutSpec) -> vdf.KeyValues:
    entry = vdf.KeyValues()
    entry.set("appid", to_signed32(appid), vdf.INT32)
    entry.set("AppName", spec.name, vdf.STRING)
    entry.set("Exe", quote(spec.exe), vdf.STRING)
    entry.set("StartDir", quote(spec.start_dir), vdf.STRING)
    entry.set("icon", "", vdf.STRING)
    entry.set("ShortcutPath", "", vdf.STRING)
    entry.set("LaunchOptions", spec.launch_options, vdf.STRING)
    entry.set("IsHidden", 0, vdf.INT32)
    entry.set("AllowDesktopConfig", 1, vdf.INT32)
    entry.set("AllowOverlay", 0, vdf.INT32)
    entry.set("OpenVR", 0, vdf.INT32)
    entry.set("Devkit", 0, vdf.INT32)
    entry.set("DevkitGameID", "", vdf.STRING)
    entry.set("DevkitOverrideAppID", 0, vdf.INT32)
    entry.set("LastPlayTime", 0, vdf.INT32)
    entry.set("FlatpakAppID", "", vdf.STRING)
    entry.set("sortas", "", vdf.STRING)
    entry.set("tags", vdf.KeyValues(), vdf.MAP)
    return entry


class ShortcutsFile:
    """A user's ``shortcuts.vdf`` with helpers to add, update and remove entries."""

    def __init__(self, path: Path, root: vdf.KeyValues) -> None:
        self.path = Path(path)
        self.root = root
        if not isinstance(self.root.get("shortcuts"), vdf.KeyValues):
            self.root.set("shortcuts", vdf.KeyValues(), vdf.MAP)
        self.saved, self.listed = self.dumps(), bool(self.entries())

    @classmethod
    def load(cls, path: Path) -> "ShortcutsFile":
        path = Path(path)
        data = path.read_bytes() if path.exists() else b""
        try:
            root = vdf.loads_binary(data) if data.strip(b"\x00\x08") else vdf.KeyValues()
        except vdf.VdfError as exc:
            raise SteamError(f"{path} is not a valid shortcuts file: {exc}") from exc
        return cls(path, root)

    @property
    def grid(self) -> Path:
        """The folder of the account's own artwork."""
        return self.path.with_name("grid")

    @property
    def changed(self) -> bool:
        return self.dumps() != self.saved

    @property
    def shortcuts(self) -> vdf.KeyValues:
        return self.root.get("shortcuts")

    def entries(self) -> List[vdf.KeyValues]:
        return [value for value in self.shortcuts.values() if isinstance(value, vdf.KeyValues)]

    def dumps(self) -> bytes:
        return vdf.dumps_binary(self.root)

    def find(self, exe: str) -> List[vdf.KeyValues]:
        return [entry for entry in self.entries() if _same_path(self.entry_exe(entry), exe)]

    @staticmethod
    def entry_exe(entry: vdf.KeyValues) -> str:
        return unquote(str(entry.get("Exe", "")))

    @staticmethod
    def entry_appid(entry: vdf.KeyValues) -> Optional[int]:
        value = entry.get("appid")
        return to_unsigned32(value) if isinstance(value, int) else None

    def appids(self) -> Set[int]:
        """The app IDs of all the account's shortcuts, those NonSteamApps did not add too."""
        return {appid for appid in map(self.entry_appid, self.entries()) if appid is not None}

    def upsert(self, spec: ShortcutSpec, overwrite: bool = True) -> Tuple[vdf.KeyValues, int, bool]:
        """Add or refresh the shortcut whose executable is ``spec.exe``.

        ``overwrite`` sets the name and launch options back to ``spec``; without it, a name
        the user gave and options they added stay. Steam's overlay is always turned off.
        """
        matches = self.find(spec.exe)
        if not matches:
            appid = shortcut_appid(quote(spec.exe), spec.name)
            entry = _new_entry(appid, spec)
            self.shortcuts.set(f"new-{len(self.shortcuts)}", entry, vdf.MAP)
            self._renumber()
            return entry, appid, True
        entry = matches[0]
        for duplicate in matches[1:]:
            self._renumber(without=duplicate)
        if overwrite or not entry.get("AppName"):
            entry.set("AppName", spec.name)
        entry.set("Exe", quote(spec.exe))
        entry.set("StartDir", quote(spec.start_dir))
        options = spec.launch_options if overwrite else merge_launch_options(str(entry.get("LaunchOptions", "")), spec.launch_options)
        entry.set("LaunchOptions", options)
        entry.set("AllowOverlay", 0, vdf.INT32)
        appid = self.entry_appid(entry)
        if appid is None:
            appid = shortcut_appid(quote(spec.exe), str(entry.get("AppName", spec.name)))
            entry.set("appid", to_signed32(appid), vdf.INT32)
        self._renumber()
        return entry, appid, False

    def remove(self, exe: str) -> List[int]:
        removed = []
        for entry in self.find(exe):
            appid = self.entry_appid(entry)
            if appid is not None:
                removed.append(appid)
            self._renumber(without=entry)
        return removed

    def _renumber(self, without: Optional[vdf.KeyValues] = None) -> None:
        """Number the shortcuts from 0, leaving out ``without``; in a list another program wrote, several can share a number."""
        entries = [entry for entry in self.entries() if entry is not without]
        self.shortcuts.clear()
        for index, entry in enumerate(entries):
            self.shortcuts.set(str(index), entry, vdf.MAP)

    def save(self) -> None:
        """Write the file, if anything in it changed, with a backup of the file as it was, unless that listed nothing: the backup of a
        list that a crash emptied since then stays."""
        if self.changed:
            if self.listed and self.path.exists():
                back_up(self.path, BACKUP_SUFFIX)
            self.saved, self.listed = self.dumps(), bool(self.entries())
            atomic_write_bytes(self.path, self.saved)


def shortcuts_path(root: Path, account: int) -> Path:
    """The file that holds the account's non-Steam games."""
    return config_dir(root, account) / "shortcuts.vdf"


def open_shortcuts(root: Path, accounts: Iterable[int]) -> Dict[int, ShortcutsFile]:
    """Each account's shortcuts, read once, to change with the functions below and then to save."""
    return {account: ShortcutsFile.load(shortcuts_path(root, account)) for account in accounts}


def artwork_targets(grid_dir: Path, appid: int) -> Iterable[Path]:
    appid = to_unsigned32(appid)
    for template in ARTWORK_SLOTS.values():
        stem = template.format(appid=appid)
        for extension in ARTWORK_EXTENSIONS:
            yield Path(grid_dir) / f"{stem}{extension}"
    yield Path(grid_dir) / f"{appid}.json"


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class ArtworkRecord:
    """What NonSteamApps last wrote into Steam's grid folders, by file, to tell its artwork from artwork chosen since."""

    def __init__(self, path: Optional[Path] = None) -> None:
        self.path = path
        self.files: Dict[str, str] = read_json(path) if path else {}

    def write(self, path: Path, data: bytes) -> None:
        atomic_write_bytes(path, data)
        self.files[str(path)] = _digest(data)

    def custom(self, path: Path, wanted: Optional[bytes] = None) -> bool:
        """Whether ``path`` holds something NonSteamApps neither wrote nor would write now (``wanted``)."""
        if not path.is_file():
            return False
        held = path.read_bytes()
        return held != wanted and _digest(held) != self.files.get(str(path))

    def moved(self, old: Path, new: Path) -> None:
        """Follow a file NonSteamApps wrote from ``old`` to ``new``."""
        if str(old) in self.files:
            self.files[str(new)] = self.files.pop(str(old))

    def save(self) -> None:
        if self.path:
            atomic_write_json(self.path, {name: digest for name, digest in sorted(self.files.items()) if Path(name).is_file()})


def install_artwork(
    grid_dir: Path,
    appid: int,
    sources: Dict[str, Path],
    logo_size: Optional[Tuple[float, float]] = None,
    record: Optional[ArtworkRecord] = None,
    keep_custom: bool = False,
    dry_run: bool = False,
) -> Dict[str, Path]:
    """Put artwork into Steam's grid folder under the names Steam looks up, and note it in ``record``; return where, by slot.

    ``logo_size`` is how much of the hero's width and height the logo may take, in per cent, from its bottom left.
    With ``keep_custom``, a slot, or the logo's size, holding what the user chose since stays as it is. With ``dry_run``
    nothing is written.
    """
    appid = to_unsigned32(appid)
    record = record if record is not None else ArtworkRecord()
    installed: Dict[str, Path] = {}
    for slot, source in sources.items():
        data = source.read_bytes()
        stem = ARTWORK_SLOTS[slot].format(appid=appid)
        destination = grid_dir / f"{stem}{source.suffix}"
        others = [path for extension in ARTWORK_EXTENSIONS if (path := grid_dir / f"{stem}{extension}") != destination and path.exists()]
        if keep_custom and (record.custom(destination, data) or any(map(record.custom, others))):
            continue
        installed[slot] = destination
        if not dry_run:
            for stale in others:
                stale.unlink()
            record.write(destination, data)
    if logo_size and not dry_run:
        destination = grid_dir / f"{appid}.json"
        place = {"pinnedPosition": "BottomLeft", "nWidthPct": logo_size[0], "nHeightPct": logo_size[1]}
        content = json.dumps({"nVersion": 1, "logoPosition": place}, separators=(",", ":")).encode("utf-8")
        if not (keep_custom and record.custom(destination, content)):
            record.write(destination, content)
            installed["logo_position"] = destination
    return installed


def move_artwork(grid_dir: Path, old: int, new: int, record: Optional[ArtworkRecord] = None) -> None:
    """Give the artwork in ``grid_dir`` for the app ID ``old``, whoever chose it, the names Steam looks up for ``new``."""
    for source, destination in zip(artwork_targets(grid_dir, old), artwork_targets(grid_dir, new)):
        if source.is_file():
            os.replace(source, destination)
            if record is not None:
                record.moved(source, destination)


def remove_artwork(grid_dir: Path, appid: int) -> None:
    for path in artwork_targets(grid_dir, appid):
        if path.is_file():
            path.unlink()


def collect_artwork(directory: Path) -> Dict[str, Path]:
    """Map artwork slots to files named ``capsule``, ``wide``, ``hero``, ``logo`` or ``icon``."""
    directory = Path(directory)
    found: Dict[str, Path] = {}
    for slot in ARTWORK_SLOTS:
        for extension in ARTWORK_EXTENSIONS:
            candidate = directory / f"{slot}{extension}"
            if candidate.is_file():
                found[slot] = candidate
                break
    return found


def add_shortcut(
    files: Mapping[int, ShortcutsFile],
    spec: ShortcutSpec,
    artwork: Optional[Dict[str, Path]] = None,
    logo_size: Optional[Tuple[float, float]] = None,
    overwrite: bool = True,
    record: Optional[ArtworkRecord] = None,
    create: bool = True,
    dry_run: bool = False,
) -> List[ShortcutResult]:
    """Create or refresh the shortcut and its artwork for every account in ``files``, whose files the caller saves.

    ``overwrite`` makes the shortcut, its icon and its artwork NonSteamApps' again. Without it, what the
    user changed stays (see :meth:`ShortcutsFile.upsert` and :func:`install_artwork`), and without ``create``
    an account that lacks the shortcut is skipped. With ``dry_run`` the artwork is not written; each result says
    whether the shortcut itself changed.
    """
    results = []
    record = record if record is not None else ArtworkRecord()
    for account, shortcuts in files.items():
        if not create and not shortcuts.find(spec.exe):
            continue
        before = shortcuts.dumps()
        options = spec.launch_options.replace(ACCOUNT_PLACEHOLDER, str(account))
        entry, appid, created = shortcuts.upsert(dataclasses.replace(spec, launch_options=options), overwrite=overwrite)
        wanted = {slot: path for slot, path in (artwork or {}).items() if slot == "icon" or not dry_run}
        installed = install_artwork(shortcuts.grid, appid, wanted, logo_size, record, keep_custom=not overwrite, dry_run=dry_run)
        icon = installed.get("icon")
        if icon and (overwrite or str(entry.get("icon", "")) in ("", str(icon))):
            entry.set("icon", str(icon))
        results.append(ShortcutResult(account, appid, str(entry.get("AppName", spec.name)), created, shortcuts.dumps() != before))
    return results


def move_shortcut(files: Mapping[int, ShortcutsFile], old: Sequence[str], spec: ShortcutSpec,
                  record: Optional[ArtworkRecord] = None) -> List[Tuple[int, int, int]]:
    """Point each account's shortcut whose executable is one of ``old`` at ``spec.exe``, under the app ID Steam derives
    from it, with its artwork, so that it stays as it was but for the play time Steam counted under the old ID.

    A name the user gave stays, and so does artwork chosen in Steam. Where the account already has a shortcut for
    ``spec.exe``, or more than one for ``old``, the others go, with their artwork. Returns ``(account, old app ID,
    new app ID)`` for each shortcut moved.
    """
    moved = []
    for account, shortcuts in files.items():
        found = [entry for exe in old for entry in shortcuts.find(exe)]
        if not found:
            continue
        grid = shortcuts.grid
        keep = None if shortcuts.find(spec.exe) else found[0]
        for entry in found:
            before = shortcuts.entry_appid(entry)
            if entry is not keep:
                shortcuts._renumber(without=entry)
                if before is not None:
                    remove_artwork(grid, before)
                continue
            after = shortcut_appid(quote(spec.exe), str(entry.get("AppName", spec.name)))
            entry.set("Exe", quote(spec.exe))
            entry.set("appid", to_signed32(after), vdf.INT32)
            if before is not None:
                icons = dict(zip(map(str, artwork_targets(grid, before)), map(str, artwork_targets(grid, after))))
                move_artwork(grid, before, after, record)
                icon = str(entry.get("icon", ""))
                if icon in icons:
                    entry.set("icon", icons[icon])
                moved.append((account, before, after))
        shortcuts._renumber()
    return moved


def remove_shortcut(files: Mapping[int, ShortcutsFile], exe: str) -> List[ShortcutResult]:
    """Take the shortcut out of every account's list; the caller saves the lists, and only then deletes the artwork."""
    results = []
    for account, shortcuts in files.items():
        names = {shortcuts.entry_appid(entry): str(entry.get("AppName", "")) for entry in shortcuts.find(exe)}
        results += [ShortcutResult(account, appid, names[appid]) for appid in shortcuts.remove(exe)]
    return results


def shortcut_status(files: Mapping[int, ShortcutsFile], exe: str) -> List[ShortcutResult]:
    return [ShortcutResult(account, appid, str(entry.get("AppName", ""))) for account, shortcuts in files.items() for entry in shortcuts.find(exe)
            if (appid := shortcuts.entry_appid(entry)) is not None]
