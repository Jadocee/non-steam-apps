"""The ``nonsteamapps`` command. Steam starts each app through ``nonsteamapps launch <app>``."""

from __future__ import annotations

import argparse
import os
import platform
import shutil
import signal
import subprocess
import sys
import tempfile
import urllib.parse
from pathlib import Path
from typing import Callable, Dict, List, Mapping, Optional, Sequence, Tuple, Union

from . import (
    __version__, appmenu, apps, artwork, browser, cecwatch, collection, compat, config, controllers, desktop, device, devtools, display,
    hdmiaudio, jellyfin, kyty, layouts, lichii, links, nx2, onpath, polkit, presence, remote, remotekeys, remotelog, selfupdate, signin, sleepwatch, steam,
    steamclient, timer, ui, x11,
)
from . import account as accounts
from .apps import App
from .builds import BuildError, Builds
from .config import Paths, Record
from .firewall import Firewall, FirewallError
from .flatpak import X11, Flatpak, FlatpakError, Installed
from .fsutil import atomic_write_json, read_json
from .helium import Runtime
from .polkit import PolkitError

EXIT_ERROR = 1
EXIT_INTERRUPTED = 130
PER_ACCOUNT = "PROFILE_PER_STEAM_ACCOUNT"
HELIUM_SERVICES = "HELIUM_SERVICES"
WIDEVINE_RECORD = "widevine.json"
TV_SCALE = "TV_SCALE"
HELIUM_SCALE = "HELIUM_SCALE"
GAME_MODE_SANDBOX = "GAME_MODE_SANDBOX"
EDEN_CONSOLE_MODE = "EDEN_CONSOLE_MODE"
COLLECTION = "STEAM_COLLECTION"
DEFAULT_COLLECTION = "NonSteamApps"
APP_ICONS = "APP_ICONS"
SYSTEM_FLATPAK = Path("/var/lib/flatpak")
APPLICATION_DIRS = (Path("/usr/share/applications"), Path("/usr/local/share/applications"))
KONSOLE = "org.kde.konsole.desktop"
ICON_THEMES = (Path("/usr/share/icons/breeze"), Path("/usr/share/icons/hicolor"), Path("/usr/share/pixmaps"))
RESOLUTION_HINT = "⚙ ▸ Properties ▸ Shortcut ▸ Maximum Game Resolution ▸ Native"
Engine = Union[Builds, nx2.Builder]


def _refuse_root() -> None:
    if os.getuid() == 0 and os.environ.get("NONSTEAMAPPS_ALLOW_ROOT") != "1":
        raise ui.Abort("run nonsteamapps as your normal user (for example 'deck'), not as root")


def _choose(names: Sequence[str]) -> List[App]:
    chosen: List[App] = []
    for name in names:
        try:
            app = apps.by_id(name)
        except KeyError:
            raise ui.Abort(f"unknown app {name!r}; choose from: {', '.join(apps.ids())}") from None
        if app not in chosen:
            chosen.append(app)
    return chosen


def _managed(record: Record) -> List[App]:
    return [app for app in apps.APPS if app.id in record.apps]


def _names(chosen: Sequence[App]) -> str:
    names = [app.name for app in chosen]
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"


def _ids(chosen: Sequence[App]) -> str:
    """The apps' IDs, as a command takes them."""
    return " ".join(app.id for app in chosen)


def _apart(paths: Paths, chosen: Sequence[App]) -> str:
    """The apps' IDs for a command that takes every app in use where it names none, so ``""`` where ``chosen`` are all of them."""
    return "" if {app.id for app in chosen} == {app.id for app in _managed(Record.load(paths.record))} else f" {_ids(chosen)}"


def _listing(chosen: Sequence[App]) -> str:
    names = [f"{app.name} ({app.client})" if app.name != app.client else app.name for app in chosen]
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"


def _no_build(foreign: Sequence[App], here: device.Device) -> str:
    """That ``foreign`` have no build for the processor ``here`` has, in words."""
    return f"{_names(foreign)} {'has' if len(foreign) == 1 else 'have'} no build for this {here.name}'s {here.processor_name} processor"


def _runtime(paths: Paths) -> Runtime:
    return Runtime(paths.helium, paths.helium_key)


def _kyty(paths: Paths) -> kyty.Runtime:
    return kyty.Runtime(paths.kyty)


def _lichii(paths: Paths) -> lichii.Runtime:
    return lichii.Runtime(paths.lichii)


def _nx2(paths: Paths, flatpak: Flatpak) -> nx2.Builder:
    return nx2.Builder(paths.nx2, flatpak.command)


def _engines(paths: Paths, flatpak: Flatpak) -> Dict[str, Engine]:
    """What NonSteamApps installs itself, by the name :attr:`App.engine` has for it."""
    return {"helium": _runtime(paths), "kytyps5": _kyty(paths), "lichii": _lichii(paths), "edennx2": _nx2(paths, flatpak)}


def _app_home(paths: Paths, app: App) -> Path:
    """The folder that holds the app's data: its Flatpak's, or for an AppImage its folder among NonSteamApps' profiles."""
    return paths.profiles / app.id if app.appimage else app.home(paths.home)


def _firewall() -> Firewall:
    return Firewall()


def _account() -> accounts.Account:
    return accounts.Account(accounts.name())


def _sudo_failed(what: str, error: str, commands: Sequence[str], who: accounts.Account) -> None:
    """Say that ``what`` failed through sudo with ``error``, why sudo took no password when that was it, and the commands to run."""
    advice = f" {who.advice()}" if accounts.refused(error) else ""
    ui.warn(f"Could not {what} ({error}).{advice} To do it yourself, run:")
    for command in commands:
        ui.info(f"  {command}")


def _describe_ports(ports: Sequence[str]) -> str:
    protocols: Dict[str, List[str]] = {}
    for port in ports:
        number, _, protocol = port.partition("/")
        protocols.setdefault(number, []).append(protocol.upper())
    return ", ".join(f"{number} ({' and '.join(names)})" for number, names in protocols.items())


def _open_ports(record: Record, chosen: Sequence[App]) -> None:
    """Let other devices reach the apps that need it, when SteamOS's firewall is running."""
    wanted = [app for app in chosen if app.ports]
    wall = _firewall()
    if not wanted or not wall.running():
        return
    who = _account()
    for app in wanted:
        closed = wall.closed(app.ports)
        if not closed:
            continue
        ports = _describe_ports(app.ports)
        blocked = who.blocker()
        if blocked:
            ui.info(f"Port {ports} stays closed, so other devices cannot reach {app.client}: {blocked}, then run the installer again")
            continue
        if not ui.confirm(f"Open port {ports} in the firewall, so other devices can reach {app.client}? sudo asks for the password of "
                          f"your account, {who.user}", default=True):
            ui.info(f"{app.client} cannot be reached while the firewall blocks port {ports}; to open it, run the installer again")
            continue
        try:
            with ui.paused():
                wall.change("add", closed)
        except FirewallError as error:
            _sudo_failed(f"open port {ports} for {app.client}", str(error), error.commands, who)
            continue
        opened = record.opened_ports(app.id)
        for zone, found in closed.items():
            opened[zone] = sorted(set(opened.get(zone, [])) | set(found))
        record.set_opened_ports(app.id, opened)
        ui.ok(f"Opened port {ports} in the firewall for {app.client}")


def _close_ports(record: Record, chosen: Sequence[App]) -> None:
    """Close the firewall ports NonSteamApps opened for these apps."""
    for app in chosen:
        opened = record.opened_ports(app.id)
        if not opened:
            continue
        ports = _describe_ports(sorted({port for found in opened.values() for port in found}))
        try:
            _firewall().change("remove", opened)
        except FirewallError as error:
            _sudo_failed(f"close port {ports}, which NonSteamApps opened for {app.client}", str(error), error.commands, _account())
        else:
            ui.ok(f"Closed port {ports}, which NonSteamApps opened for {app.client}")
        record.set_opened_ports(app.id, {})


def _polkit(policy: Path) -> polkit.Polkit:
    return polkit.Polkit(policy)


def _unlocking(paths: Paths, chosen: Sequence[App]) -> List[Tuple[App, polkit.Polkit]]:
    """The apps among ``chosen`` that need a polkit action to unlock, with it (see :attr:`apps.NativeHost.policy`)."""
    return [(app, _polkit(paths.program / "share" / app.native_host.policy)) for app in chosen if app.native_host and app.native_host.policy]


def _add_polkit_actions(paths: Paths, record: Record, chosen: Sequence[App]) -> None:
    """Add the polkit action an app needs to unlock with the account's password, as Bitwarden's "Unlock with system
    authentication" does, and its extension in Helium through it, where the system lacks it (see :mod:`polkit`)."""
    who = _account()
    for app, action in _unlocking(paths, chosen):
        if action.present():
            continue
        blocked = who.blocker()
        if blocked:
            ui.info(f"{app.client} unlocks with its master password or PIN, as its polkit action needs sudo: {blocked}, then run the "
                    f"installer again")
            continue
        if not ui.confirm(f"Add {app.client}'s polkit action, so that {app.client} and its extension in Helium can unlock with your password "
                          f"in Desktop Mode? sudo asks for the password of your account, {who.user}", default=True):
            ui.info(f"{app.client} unlocks with its master password or PIN; to add the action, run the installer again")
            continue
        try:
            with ui.paused():
                action.install()
        except PolkitError as error:
            _sudo_failed(f"add {app.client}'s polkit action", str(error), error.commands, who)
            continue
        record.set_polkit_action(app.id, str(action.path))
        ui.ok(f"Added {app.client}'s polkit action, so that {app.client} can unlock with your password in Desktop Mode")


def _remove_polkit_actions(paths: Paths, record: Record, chosen: Sequence[App]) -> None:
    """Remove the polkit actions NonSteamApps added for these apps."""
    for app, action in _unlocking(paths, chosen):
        added = record.polkit_action(app.id)
        if not added:
            continue
        try:
            action.remove(Path(added))
        except PolkitError as error:
            _sudo_failed(f"remove {app.client}'s polkit action, which NonSteamApps added", str(error), error.commands, _account())
        else:
            ui.ok(f"Removed {app.client}'s polkit action, which NonSteamApps added")
        record.set_polkit_action(app.id, "")


def _polkit_status(paths: Paths, record: Record) -> str:
    found = []
    for app, action in _unlocking(paths, [app for app in apps.APPS if app.id in record.apps]):
        state = "present" if action.present() else "missing; run the installer again to add it"
        found.append(f"{app.client}'s {polkit.action_id(action.policy)} {state}")
    return "; ".join(found) or "none needed"


def _firewall_status(record: Record) -> str:
    wall = _firewall()
    if not wall.running():
        return "not running"
    found = []
    for app in apps.APPS:
        if app.ports and app.id in record.apps:
            closed = wall.closed(app.ports)
            state = "open" if not closed else f"closed in {', '.join(closed)}; run the installer again to open it"
            found.append(f"{app.client}'s port {_describe_ports(app.ports)} {state}")
    return "; ".join(["firewalld running", *found])


def _steam_root() -> Optional[Path]:
    try:
        return steam.find_steam_root()
    except steam.SteamError:
        return None


def _is_steamos() -> bool:
    try:
        text = Path("/etc/os-release").read_text(encoding="utf-8").lower()
    except OSError:
        return False
    return any(line.startswith(("id=", "id_like=")) and "steamos" in line for line in text.splitlines())


def _account_label(account: int, names: Dict[int, str]) -> str:
    name = names.get(account)
    return f"Steam account {name} ({account})" if name else f"Steam account {account}"


def _report(result: steam.ShortcutResult, verb: str, names: Dict[int, str]) -> str:
    return f"{_account_label(result.account, names)}: {verb} \"{result.name}\" (app ID {result.appid})"


def _spec(paths: Paths, app: App) -> steam.ShortcutSpec:
    return steam.ShortcutSpec(
        name=app.name,
        exe=str(paths.app_link(app.id)),
        start_dir=str(paths.program),
        launch_options=f"--steam-account {steam.ACCOUNT_PLACEHOLDER}",
    )


def _link(paths: Paths, app: App) -> None:
    """Point ``apps/<id>`` at the launcher; Steam runs that link, and the launcher reads the app from its name."""
    link = paths.app_link(app.id)
    link.parent.mkdir(parents=True, exist_ok=True)
    target = os.path.relpath(paths.launcher, link.parent)
    if link.is_symlink() and os.readlink(link) == target:
        return
    if link.is_symlink() or link.exists():
        link.unlink()
    link.symlink_to(target)


def _collection_name(paths: Paths) -> str:
    """The collection the apps go in; empty for none."""
    return config.read_settings(paths.settings).get(COLLECTION, DEFAULT_COLLECTION).strip()


def _collection_id() -> str:
    """This device's collection (see :mod:`collection`)."""
    return collection.collection_id(device.tag())


def _collection_label(name: str) -> str:
    """The name this device's collection shows: ``name`` and the device's, as Steam Cloud shows each device's collection on all of them."""
    return f"{name} ({device.current().name})"


def _exes(paths: Paths, app: App) -> List[str]:
    """What the app's shortcuts run: its link on this device, and the link every device shared before 2.52.0."""
    return [str(paths.app_link(app.id)), str(paths.shared_app_link(app.id))]


def _shortcuts(files: Mapping[int, steam.ShortcutsFile], paths: Paths, app: App) -> List[steam.ShortcutResult]:
    return [result for exe in _exes(paths, app) for result in steam.shortcut_status(files, exe)]


Work = Tuple[App, steam.ShortcutSpec, Dict[str, Path]]


def _studio(paths: Paths) -> artwork.Studio:
    """Where the artwork drawn around the apps' own icons is kept, and the Helium that draws it (see :mod:`artwork`)."""
    return artwork.Studio(paths.state / "artwork", paths.program / "share" / "artwork", lambda: artwork.Browser(_runtime(paths).executable))


def _own_icons(paths: Paths) -> bool:
    return config.enabled(config.read_settings(paths.settings).get(APP_ICONS), default=True)


def _flatpak_installations(paths: Paths) -> List[Path]:
    user = os.environ.get("FLATPAK_USER_DIR") or str(paths.home / ".local" / "share" / "flatpak")
    return [Path(user), Path(os.environ.get("FLATPAK_SYSTEM_DIR") or SYSTEM_FLATPAK)]


def _icon_source(paths: Paths, app: App) -> Optional[artwork.Source]:
    """Where the app's own icon is: its Flatpak's, its release's or the icon theme's on this machine, its project's, or its site's,
    where the site's makers publish it elsewhere for a site a headless browser cannot read."""
    if app.browser and app.browser.kiosk:
        if app.browser.icon:
            return artwork.Source("url", app.browser.icon)
        return artwork.Source("site", app.browser.url, app.browser.manifest)
    if app.release or app.appimage:
        url = (_kyty(paths) if app.release else _lichii(paths)).urls().get("icon")
        return artwork.Source("url", url) if url else None
    if app.browser:
        found: Optional[Path] = _runtime(paths).root / "current" / "product_logo_256.png"
    elif app.system:
        found = artwork.desktop_icon(app.system.command, APPLICATION_DIRS, ICON_THEMES)
    else:
        found = artwork.flatpak_icon(app.flatpak, _flatpak_installations(paths), app.icon) if app.flatpak else None
    return artwork.Source("file", str(found)) if found and found.is_file() else None


def _official_art(paths: Paths, app: App, installed: Dict[str, Installed]) -> Dict[str, str]:
    """The artwork for Steam's library that the app's project publishes itself, by slot, at the release installed, which
    for a Flathub app is the version in ``installed``."""
    if app.release:
        return {}
    if app.appimage:
        return {slot: url for slot, url in _lichii(paths).urls().items() if slot != "icon"}
    found = installed.get(app.flatpak) if app.library else None
    return app.library.urls(found.version) if app.library and found else {}


def _draw_artwork(paths: Paths, chosen: Sequence[App], refresh: bool, flatpak: Optional[Flatpak] = None) -> None:
    """Draw each app's Steam artwork around its own icon, with NonSteamApps' Helium; an app without one keeps NonSteamApps' artwork."""
    if not chosen or not _own_icons(paths):
        return
    if not _runtime(paths).current():
        ui.info("The apps keep NonSteamApps' artwork: Helium, which draws artwork around each app's own icon, is not installed")
        return
    installed = flatpak.installed() if flatpak and any(app.library for app in chosen) else {}
    made: List[App] = []
    without: List[str] = []
    with _studio(paths) as studio:
        for app in chosen:
            source = _icon_source(paths, app)
            if source is None:
                without.append(app.name)
                continue
            try:
                if studio.make(app.id, app.name, source, refresh=refresh, official=_official_art(paths, app, installed)) == "made":
                    made.append(app)
            except artwork.BrowserError as exc:
                ui.warn(f"Helium could not draw artwork around the apps' own icons, so the rest keep what they had: {exc}")
                break
            except (artwork.ArtworkError, OSError) as exc:
                kept = "the artwork drawn before" if studio.files(app.id) else "NonSteamApps' artwork"
                ui.info(f"{app.name} keeps {kept}: {exc}")
    if made:
        ui.ok(f"Drew Steam artwork around each app's own icon: {', '.join(app.name for app in made)}")
    if without:
        ui.info(f"Kept NonSteamApps' artwork where no icon of the app's own was found: {', '.join(without)}")


def _artwork(paths: Paths, app: App) -> Dict[str, Path]:
    """The artwork Steam gets for the app: drawn around its own icon where that was done, otherwise NonSteamApps' own."""
    shipped = steam.collect_artwork(paths.artwork(app.id))
    return {**shipped, **_studio(paths).files(app.id)} if _own_icons(paths) else shipped


def _library_changes(root: Path, files: Mapping[int, steam.ShortcutsFile], work: Sequence[Work], found: Dict[str, Dict[str, str]],
                     record: steam.ArtworkRecord) -> bool:
    """Whether refreshing the shortcuts already there, keeping what the user changed, would change Steam's own files.

    A Steam Play tool forced on one of them counts: none of the apps runs under one (see :mod:`compat`).
    """
    appids = []
    wanted: Dict[int, Dict[str, Dict[str, str]]] = {}
    for app, spec, art in work:
        for result in steam.add_shortcut(files, spec, art, overwrite=False, record=record, create=False, dry_run=True):
            wanted.setdefault(result.account, {})[result.name] = found.get(app.controller, {})
            appids.append(result.appid)
    return (any(shortcuts.changed for shortcuts in files.values())
            or any(controllers.assign(root, account, titles, dry_run=True) for account, titles in wanted.items())
            or bool(compat.forced(root, appids)))


def steam_add(paths: Paths, chosen: Sequence[App], user: str = "all", restart: bool = True, overwrite: bool = True,
              flatpak: Optional[Flatpak] = None) -> None:
    """Add the apps to the Steam library of each account ``user`` selects, with ``flatpak`` telling which version of each
    Flathub app is installed, for the artwork its project publishes with it.

    With ``overwrite``, as install and ``steam add`` do, each shortcut, its artwork and its controller layout
    become NonSteamApps' again and the apps join the collection. Without it, as update does, only shortcuts
    already there are refreshed and what the user changed stays; Steam is closed only when its own files must
    change. Either way, the shortcuts keep Steam's overlay off and no Steam Play tool stays forced on them.
    """
    root = _steam_root()
    if root is None:
        ui.warn(f"Steam was not found; sign in to Steam once, then run: {paths.command} steam add")
        return
    accounts = steam.select_accounts(root, user)
    if not accounts:
        ui.warn(f"no Steam account was found; sign in to Steam once, then run: {paths.command} steam add")
        return
    names = steam.account_names(root)
    _draw_artwork(paths, chosen, refresh=overwrite, flatpak=flatpak)
    record = steam.ArtworkRecord(paths.artwork_record)
    found_layouts, _ = layouts.install(root, layouts.used_by(app.controller for app in chosen))
    work: List[Work] = [
        (app, _spec(paths, app), _artwork(paths, app)) for app in chosen
    ]
    files = steam.open_shortcuts(root, accounts)
    moving = any(steam.shortcut_status(files, str(paths.shared_app_link(app.id))) for app in chosen)
    if not overwrite and not moving and not _library_changes(root, files, work, found_layouts, record):
        for app, spec, art in work:
            steam.add_shortcut(files, spec, art, app.logo_size, overwrite=False, record=record, create=False)
        record.save()
        ui.ok("The Steam library is up to date")
        return
    ui.log(f"Adding {_listing(chosen)} to your Steam library" if overwrite else f"Refreshing {_listing(chosen)} in your Steam library")
    added: Dict[int, List[int]] = {}
    moved: Dict[int, List[int]] = {}
    retired: List[int] = []
    owners: Dict[int, App] = {}
    native: Dict[int, str] = {}
    waiting: List[str] = []
    name = _collection_name(paths)
    ident = _collection_id()
    wanted: Dict[int, Dict[str, Dict[str, str]]] = {}
    retry = "steam add" + _apart(paths, chosen) + (f" --user {user}" if user != "all" else "") if overwrite else "update"
    with steamclient.closed(f"{paths.command} {retry}", restart):
        files = steam.open_shortcuts(root, accounts)
        for app, spec, art in work:
            for account, before, after in steam.move_shortcut(files, [str(paths.shared_app_link(app.id))], spec, record):
                moved.setdefault(account, []).append(after)
                retired.append(before)
            for result in steam.add_shortcut(files, spec, art, app.logo_size, overwrite=overwrite, record=record, create=overwrite):
                if overwrite or result.changed:
                    ui.ok(_report(result, "added" if result.created else "updated", names))
                added.setdefault(result.account, []).append(result.appid)
                owners[result.appid] = app
                wanted.setdefault(result.account, {})[result.name] = found_layouts.get(app.controller, {})
        for account, shortcuts in files.items():
            shortcuts.save()
            controllers.assign(root, account, wanted.get(account, {}), force=overwrite)
        for account in sorted(set(added) | set(moved) if overwrite else set(moved)):
            path = collection.storage_file(root, account)
            if path is None:
                waiting.append(names.get(account, str(account)))
                continue
            if moved.get(account):
                collection.delete(path, collection.SHARED_ID)
            if name:
                collection.update(path, ident, _collection_label(name), add=added.get(account, []) if overwrite else moved[account])
            else:
                collection.delete(path, ident)
        native = compat.clear(root, owners)
        compat.clear(root, retired, everything=True)
    record.save()
    for appid, tool in sorted(native.items()):
        ui.ok(f"{owners[appid].name} no longer forces the Steam Play tool {tool}: like every NonSteamApps app, it runs natively")
    if moved:
        ui.ok(f"Gave this {device.current().name}'s shortcuts app IDs of their own, so that Steam plays them here rather than offering to "
              f"stream them from another device of the account")
    if not overwrite:
        return
    if name and len(waiting) < len(added):
        ui.ok(f'Put {_listing(chosen)} in the "{_collection_label(name)}" collection')
    if name and waiting:
        ui.info(f"Steam has not set up collections for {', '.join(waiting)} yet; open Steam with that account once, then run: {paths.command} steam add")
    for title, found in found_layouts.items():
        if found:
            ui.ok(f"Gave {_listing([app for app in chosen if app.controller == title])} the {title} controller layout")
        else:
            ui.info(f"The {title} controller layout was not found; pick a layout for these apps in Steam")


def _in_library(paths: Paths, chosen: Sequence[App], user: str = "all") -> List[App]:
    """The apps of ``chosen`` with a shortcut in the library of a Steam account that ``user`` selects."""
    root = _steam_root()
    files = steam.open_shortcuts(root, steam.select_accounts(root, user)) if root else {}
    return [app for app in chosen if _shortcuts(files, paths, app)]


def steam_remove(paths: Paths, chosen: Sequence[App], user: str = "all", restart: bool = True, retry: str = "") -> None:
    """Take the apps out of the Steam library of each account ``user`` selects. ``retry`` is the command to suggest where
    Steam stays open, by default the one that does just this."""
    present = _in_library(paths, chosen, user)
    if not present:
        return
    root = _steam_root()
    names = steam.account_names(root)
    name = _collection_name(paths) or DEFAULT_COLLECTION
    removed: Dict[str, List[int]] = {}
    with steamclient.closed(retry or f"{paths.command} steam remove{_apart(paths, chosen)}" + (f" --user {user}" if user != "all" else ""), restart):
        files = steam.open_shortcuts(root, steam.select_accounts(root, user))
        for app in present:
            for result in (result for exe in _exes(paths, app) for result in steam.remove_shortcut(files, exe)):
                ui.ok(_report(result, "removed", names))
                removed.setdefault(app.id, []).append(result.appid)
                path = collection.storage_file(root, result.account)
                if path is not None:
                    collection.update(path, _collection_id(), _collection_label(name), remove=[result.appid])
                    collection.update(path, collection.SHARED_ID, name, remove=[result.appid])
                if app.controller:
                    controllers.release(root, result.account, result.name)
        for shortcuts in files.values():
            shortcuts.save()
        everyone = steam.open_shortcuts(root, steam.account_ids(root))
        gone = [app for app in present if not _shortcuts(everyone, paths, app)]
        compat.clear(root, [appid for app in gone for appid in removed.get(app.id, [])], everything=True)
        for layout in layouts.used_by(app.controller for app in present):
            users = [app for app in apps.APPS if app.controller == layout.title]
            if not any(_shortcuts(everyone, paths, app) for app in users):
                layouts.remove(root, layout)


def _widevine_answer(paths: Paths) -> Optional[bool]:
    """Whether the owner accepted Widevine's terms for the streaming apps, or ``None`` when they were never asked."""
    answer = read_json(paths.state / WIDEVINE_RECORD).get("accepted")
    return answer if isinstance(answer, bool) else None


def _ask_widevine(paths: Paths, chosen: Sequence[App], install: bool) -> None:
    """Ask once whether the owner accepts Widevine's terms, which Helium needs before it plays protected video.

    An install asks again after a no; an update asks only when nobody was asked. Unattended, nothing is asked or
    recorded, and with ``--yes`` the terms are accepted. The answer is kept in the state folder.
    """
    playing = [app for app in chosen if app.browser and app.browser.drm]
    answer = _widevine_answer(paths)
    if not playing or answer is True or (answer is False and not install):
        return
    names, one = _names(playing), len(playing) == 1
    if not ui.interactive() and not ui.assume_yes:
        ui.info(f"{names} {'needs' if one else 'need'} Widevine, whose terms Helium asks you to accept first; to accept them, "
                f"run {paths.command} update in Konsole")
        return
    accepted = ui.confirm(f"{names} {'plays' if one else 'play'} protected video through Google's Widevine, which Helium downloads "
                          f"and uses only once you accept its terms. Accept them, for {'its' if one else 'these apps\''} own "
                          f"site{'' if one else 's'}?", default=False)
    paths.state.mkdir(parents=True, exist_ok=True)
    atomic_write_json(paths.state / WIDEVINE_RECORD, {"accepted": accepted})
    if accepted:
        ui.ok(f"Widevine's terms accepted: {names} {'plays' if one else 'play'} protected video")
    else:
        ui.info(f"{names} will not play protected video; to accept Widevine's terms later, run "
                f"{paths.command} install {' '.join(app.id for app in playing)}")


def _streaming(record: Record) -> List[App]:
    """The apps in use that play protected video through Widevine."""
    return [app for app in _managed(record) if app.browser and app.browser.drm]


def _widevine_status(paths: Paths) -> str:
    answer = _widevine_answer(paths)
    if answer:
        return "terms accepted, so the streaming apps play protected video"
    state = "declined" if answer is False else "not yet accepted"
    return f"terms {state}, so the streaming apps play no protected video; to accept them: {paths.command} install APP"


def _install_engine(paths: Paths, engine: Engine, source: Optional[str], verify: bool) -> None:
    """Install ``engine`` from the archive ``source``, or for Eden-NX2 build the commit ``source``, or else its newest build unless it has one."""
    current = engine.current()
    if current and (not source or engine.label == nx2.NAME and source == current.commit):
        ui.ok(f"{engine.label} {engine.describe(current)} is installed; {paths.command} update installs a newer build")
        return
    if engine.label == nx2.NAME:
        ui.log(f"Building {nx2.NAME} from its source, " + (f"commit {source}" if source else f"the {nx2.BRANCH} branch") + f" of {nx2.REPOSITORY}")
        build = engine.build(source or engine.latest())
    else:
        ui.log(f"Installing {engine.label} from {source or 'its GitHub releases'}")
        build = engine.install(Path(source) if source else None, verify=verify)
    ui.ok(f"Installed {engine.label} {engine.describe(build)}")


def _install_app(paths: Paths, flatpak: Flatpak, record: Record, app: App, found: Optional[Installed]) -> None:
    if app.system:
        command = shutil.which(app.system.command)
        if command:
            ui.ok(f"{app.client} is part of the system ({command})")
        else:
            ui.warn(f"{app.client} ({app.system.command}) was not found; SteamOS includes it, other systems install it from their own packages")
        record.add(app.id, installed_flatpak=False)
    elif app.browser or app.release or app.appimage:
        record.add(app.id, installed_flatpak=False)
    elif app.from_source:
        record.add(app.id, installed_flatpak=True)
    elif found:
        version = f" {found.version}" if found.version else ""
        if record.owns_flatpak(app.id) and found.installation == "user":
            ui.ok(f"{app.client}{version} is installed; NonSteamApps installed it from Flathub, so removing the app uninstalls it")
        else:
            record.forget_flatpak(app.id)
            ui.ok(f"{app.client}{version} is installed, not by NonSteamApps ({_where(found)}), so it stays installed if the app is removed")
        record.add(app.id, installed_flatpak=False)
    else:
        ui.log(f"Installing {app.client} from Flathub ({app.ref})")
        flatpak.install(app.ref)
        record.add(app.id, installed_flatpak=True)
        ui.ok(f"Installed {app.client}")
    _link(paths, app)


def _where(found: Installed) -> str:
    """Which of Flatpak's installations holds an app, in words: ``user`` is Flatpak's name for the per-user one, which says
    nothing of who installed the app."""
    return {"user": "per-user Flatpak", "system": "system-wide Flatpak"}.get(found.installation, f"Flatpak installation {found.installation}")


def _installed_version(flatpak: Flatpak, app: App) -> str:
    """The version of the app's Flatpak that is installed, or ``""`` where it cannot be told."""
    found = flatpak.installed().get(app.flatpak) if app.flatpak else None
    return found.version if found else ""


def _reset(paths: Paths, app: App, separate: bool, version: str = "") -> int:
    """Put NonSteamApps' TV settings back in the app's existing data, keeping sign-ins; return the data folders changed."""
    if app.browser:
        handheld = device.current().steam_deck
        return sum(browser.reset(folder, app.browser.kiosk, handheld) for folder in sorted((paths.profiles / app.profiles_name).glob("*"))
                   if folder.is_dir())
    if app.system:
        return int(app.system.reset(paths.profile(app.id, None)))
    if app.release:
        homes = sorted(folder for folder in (paths.profiles / app.id).glob("*") if folder.is_dir() and folder.name != kyty.GAMES)
        return sum(any([wanted.apply(home) for wanted in app.release.settings]) for home in homes)
    home = _app_home(paths, app)
    count = len(app.profile.reset(home, shared=not separate)) if app.profile else 0
    if app.settings and home.is_dir() and any([apps.seen_as(wanted, version).apply(home) for wanted in app.settings]):
        count += 1
    return count


def _purge(paths: Paths, app: App, remaining: Sequence[App] = ()) -> None:
    """Delete the app's data for every Steam account, but not Helium profiles it shares with an app in ``remaining``."""
    if app.browser or app.system or app.release or app.appimage:
        folders = [folder for folder in dict.fromkeys((paths.profiles / app.profiles_name, paths.profiles / app.id)) if folder.is_dir()]
        sharing = [other for other in apps.sharing_profiles(app) if other in remaining]
        if sharing and paths.profiles / app.profiles_name in folders:
            folders.remove(paths.profiles / app.profiles_name)
            ui.info(f"{app.name}'s sign-ins stay, as {_names(sharing)} {'shares' if len(sharing) == 1 else 'share'} them")
    else:
        folders = app.profile.existing(app.home(paths.home)) if app.profile else []
        if app.callbacks and (paths.profiles / app.id).is_dir():
            folders.append(paths.profiles / app.id)
    kind = "file" if folders and all(folder.is_file() for folder in folders) else "folder"
    for folder in folders:
        if folder.is_dir() and not folder.is_symlink():
            shutil.rmtree(folder)
        else:
            folder.unlink()
    if folders:
        ui.ok(f"Deleted {app.name}'s data for each Steam account ({len(folders)} {kind}{'s' if len(folders) > 1 else ''})")


def _uninstall_flatpaks(flatpak: Flatpak, record: Record, chosen: Sequence[App]) -> None:
    listed = flatpak.available()
    installed = flatpak.installed() if listed else {}
    removed = False
    for app in chosen:
        found = installed.get(app.flatpak)
        if found is not None and record.owns_flatpak(app.id) and found.installation == "user":
            ui.log(f"Uninstalling {app.client}")
            flatpak.uninstall(app.ref)
            removed = True
        elif found is not None:
            ui.info(f"{app.client} stays installed: NonSteamApps did not install it")
        if found is not None or listed:
            record.forget_flatpak(app.id)
    if removed:
        flatpak.remove_unused()


def _summary(paths: Paths, managed: Sequence[App], separate: bool, todo: Sequence[str] = ()) -> None:
    """Say where the apps are and how they are set up, and last, where it is still on the screen, what is left to do."""
    ui.log("Installed, with something left to do" if todo else "Done")
    width = max([len("Sign-ins:")] + [len(app.name) + 1 for app in managed]) + 1
    for app in managed:
        client = f" ({app.client})" if app.client != app.name else ""
        ui.info(f"{app.name + ':':<{width}}Steam ▸ Library ▸ Non-Steam ▸ {app.name}{client}")
    ui.info(f"{'Sign-ins:':<{width}}{'separate for each Steam account' if separate else 'shared by all Steam accounts'}")
    for app in managed:
        if app.notice:
            ui.info(f"{'Note:':<{width}}{app.notice}")
    if device.current().tv:
        ui.info(f"{'TV:':<{width}}for an app's full resolution, open it in Game Mode: {RESOLUTION_HINT}")
    ui.info(f"{'Settings:':<{width}}{paths.settings}")
    for line in todo:
        ui.warn(line)


def cmd_install(args, paths: Paths, flatpak: Flatpak) -> int:
    _refuse_root()
    if not _is_steamos():
        ui.warn("this does not look like SteamOS; continuing anyway")
    record = Record.load(paths.record)
    here = device.current()
    chosen = _choose(args.apps) or _ask_each(record, here)
    if not chosen:
        raise ui.Abort(f"nothing installed; pick apps with: {paths.command} install APP..., or update the apps you have with: {paths.command} update")
    foreign = [app for app in chosen if not app.runs_on(here)]
    if foreign:
        chosen = [app for app in chosen if app not in foreign]
        if not chosen:
            raise ui.Abort(f"nothing installed: {_no_build(foreign, here)}")
        ui.warn(f"Left out: {_no_build(foreign, here)}")
    for app in chosen:
        if here.steam_deck and app.needs and app.id not in record.apps:
            ui.warn(f"{app.name} needs more than a Steam Deck has, so the installer does not offer it here: {app.needs}")
    if any(app.flatpak for app in chosen) and not flatpak.available():
        raise ui.Abort(f"flatpak is not installed; NonSteamApps installs {_listing([a for a in chosen if a.flatpak])} from Flathub")

    ui.log(f"Installing NonSteamApps {__version__} into {paths.program}, for this {here.name}")
    paths.state.mkdir(parents=True, exist_ok=True)
    selfupdate.remember(paths, os.environ)
    message = config.install_defaults(paths.program / "share" / "config" / config.SETTINGS_FILE, paths.settings)
    if message:
        ui.info(message)
    separate = config.enabled(config.read_settings(paths.settings).get(PER_ACCOUNT), default=True)

    left_out: List[App] = []
    todo: List[str] = []

    def attempt(name: str, needing: Sequence[App], install: Callable[[], None]) -> bool:
        """Run ``install``, without which the apps in ``needing`` cannot run; where it fails, go on without them."""
        nonlocal chosen
        ui.step(name)
        try:
            install()
        except (FlatpakError, BuildError, OSError) as exc:
            chosen = [app for app in chosen if app not in needing]
            if not chosen:
                raise ui.Abort(f"{name} was not installed: {exc}") from exc
            left_out.extend(needing)
            gone = "it is" if [app.name for app in needing] == [name] else f"{_names(needing)} {'is' if len(needing) == 1 else 'are'}"
            ui.warn(f"{name} was not installed, so {gone} left out: {exc}")
            return False
        return True

    sources = {"helium": args.helium_archive, "kytyps5": args.kytyps5_archive, "lichii": args.lichii_archive, "edennx2": args.eden_nx2_commit}
    engines = [(engine, sources[name], users) for name, engine in _engines(paths, flatpak).items()
               if (users := [app for app in chosen if app.engine == name])]
    with ui.progress(len(engines) + len(chosen) + 1 + bool(args.steam)):
        for engine, source, users in engines:
            if not attempt(engine.label, users, lambda: _install_engine(paths, engine, source, not args.skip_verify)):
                ui.skip(len(users))
        if any(app.browser for app in chosen):
            _ask_widevine(paths, chosen, install=True)
        installed = flatpak.installed() if any(app.flatpak for app in chosen) else {}
        for app in list(chosen):
            if attempt(app.name, [app], lambda: _install_app(paths, flatpak, record, app, installed.get(app.flatpak))):
                record.save()
                _set_up(paths, flatpak, app, separate)
        ui.step("Firewall, TV remote and updates")
        _open_ports(record, chosen)
        _add_polkit_actions(paths, record, chosen)
        record.save()
        for line in _link_hosts(paths, record):
            ui.ok(line)
        _remote_only(paths, force=True)
        _pin_konsole(paths)
        _add_command(paths)

        if args.auto_update:
            timer.install(paths)
        else:
            timer.remove(paths)
        managed = _managed(record)
        if left_out:
            todo.append(f"{_names(left_out)} {'was' if len(left_out) == 1 else 'were'} left out. To try again, run: "
                        f"{paths.command} install {_ids(left_out)}")
        if args.steam:
            ui.step("Steam library")
            try:
                steam_add(paths, chosen, args.steam_user, args.restart_steam, flatpak=flatpak)
            except ui.Abort as exc:
                todo.append(str(exc))
    _summary(paths, managed, separate, todo)
    return EXIT_ERROR if todo else 0


def _set_up(paths: Paths, flatpak: Flatpak, app: App, separate: bool) -> None:
    """Put NonSteamApps' TV settings back in the data the app already has, and add it to Desktop Mode where it belongs there."""
    try:
        reset = _reset(paths, app, separate, _installed_version(flatpak, app) if any(map(apps.wants_version, app.settings)) else "")
    except OSError as exc:
        ui.warn(f"{app.name}'s TV settings could not be put back: {exc}")
    else:
        if reset:
            ui.ok(f"Put back {app.name}'s TV settings ({reset} data folder{'s' if reset > 1 else ''}); sign-ins are kept")
    if app.desktop:
        _add_to_desktop(paths, app)


def _question(record: Record, group: Optional[apps.Group], members: Sequence[App]) -> str:
    """The install question about ``members``: one app, or the apps of ``group``."""
    installed = [app for app in members if app.id in record.apps]
    if group is None:
        app = members[0]
        if installed:
            return f"Set up {_listing([app])} again? It stays installed either way, with its sign-ins and data."
        built = " It is built here from its source, which can take an hour." if app.from_source else ""
        return f"Install {_listing([app])}, {app.summary}?{built}"
    if len(installed) == len(members):
        return f"Set up {group.name} again: {_names(members)}? They stay installed either way, with their sign-ins and data."
    summary = group.summary if len(members) == len(group.ids) else " ".join(f"{app.name}: {app.summary}." for app in members)
    question = f"Install {group.name}: {_names(members)}? {summary}"
    if installed:
        question += f" {_names(installed)}, already installed, {'is' if len(installed) == 1 else 'are'} set up again."
    return question


def _ask_each(record: Record, here: device.Device) -> List[App]:
    """Ask about each app in turn, and about the apps of a group together (see :data:`apps.GROUPS`); return those to
    install, or to set up again, in the order of :data:`apps.APPS`, whatever the order of the questions.

    An app already installed stays installed either way: yes puts NonSteamApps' set-up back, keeping its sign-ins
    and data, and no leaves it as it is. Enter answers yes. An app with no build for the device's processor is named and
    not offered (see :meth:`App.runs_on`), and on a Steam Deck neither is one that needs more than it has, unless it is
    installed (see :attr:`App.needs`).
    """
    offered = [app for app in apps.APPS if app.runs_on(here) and (app.id in record.apps or not (here.steam_deck and app.needs))]
    questions = apps.asked_together(offered)
    ui.info(f"NonSteamApps asks {len(questions)} questions about its apps for this {here.name}; Enter answers yes")
    foreign = [app for app in apps.APPS if not app.runs_on(here)]
    if foreign:
        ui.info(f"Not offered: {_no_build(foreign, here)}")
    chosen: List[App] = []
    for group, members in questions:
        if ui.confirm(_question(record, group, members), default=True):
            chosen.extend(members)
    return [app for app in offered if app in chosen]


def _ask_remove(record: Record) -> List[App]:
    """Ask which installed apps to remove: each app alone, and the apps of a group first together, then one by one;
    return those chosen, in the order of :data:`apps.APPS`. Enter keeps an app."""
    managed = _managed(record)
    ui.info("Choose the apps to remove; Enter keeps an app")
    chosen: List[App] = []
    for group, members in apps.asked_together(managed):
        if group is None:
            if ui.confirm(f"Remove {members[0].name}?", default=False):
                chosen.append(members[0])
        elif ui.confirm(f"Remove any of {group.name}: {_names(members)}?", default=False):
            chosen.extend(member for member in members if ui.confirm(f"Remove {member.name}?", default=True))
    return [app for app in managed if app in chosen]


def _purge_wanted(purge: bool, chosen: Sequence[App]) -> bool:
    """Whether to delete the sign-ins and data of ``chosen`` too: as ``--purge`` says, or, where someone is asked, as they answer."""
    if purge or not ui.interactive():
        return purge
    return ui.confirm(f"Also delete {'its' if len(chosen) == 1 else 'their'} sign-ins and data for every Steam account?", default=False)


def cmd_remove(args, paths: Paths, flatpak: Flatpak) -> int:
    _refuse_root()
    record = Record.load(paths.record)
    options = "".join([" --purge" if args.purge else "", " --keep-app" if args.keep_app else ""])
    if args.apps:
        chosen = _choose(args.apps)
        _refuse_inside_steam(paths, chosen, f"{paths.command} remove {_ids(chosen)}{options}")
        question = f"Remove {_listing(chosen)} from Steam"
        question += f" and delete {'its' if len(chosen) == 1 else 'their'} data for every Steam account?" if args.purge else "? Sign-ins are kept."
        if not ui.confirm(question, default=not args.purge):
            ui.info("Nothing was removed")
            return EXIT_ERROR
        purge = args.purge
    else:
        if not ui.interactive():
            raise ui.Abort(f"name the apps to remove, for example: {config.NAME} remove youtube")
        if not _managed(record):
            ui.info("NonSteamApps has installed no apps, so there is nothing to remove")
            return 0
        _refuse_inside_steam(paths, _managed(record), f"{paths.command} remove{options}")
        chosen = _ask_remove(record)
        if not chosen:
            ui.info("Nothing was removed")
            return 0
        purge = _purge_wanted(args.purge, chosen)
    return _remove_apps(paths, flatpak, record, chosen, purge, args.keep_app, args.restart_steam)


def _refuse_inside_steam(paths: Paths, chosen: Sequence[App], retry: str) -> None:
    """Refuse at once, before any question, to take apps out of a Steam that this program runs inside (see :mod:`steamclient`)."""
    if _in_library(paths, chosen):
        steamclient.refuse_inside(retry)


def _remove_apps(paths: Paths, flatpak: Flatpak, record: Record, chosen: Sequence[App], purge: bool, keep_app: bool,
                 restart: bool) -> int:
    """Remove ``chosen`` from Steam and, unless ``keep_app``, uninstall those NonSteamApps installed, with what nothing else uses."""
    options = "".join([" --purge" if purge else "", " --keep-app" if keep_app else ""])
    steam_remove(paths, chosen, "all", restart, f"{paths.command} remove {_ids(chosen)}{options}")
    remaining = [app for app in _managed(record) if app not in chosen]
    for app in chosen:
        for link in (paths.app_link(app.id), paths.shared_app_link(app.id)):
            link.unlink(missing_ok=True)
        _remove_from_desktop(paths, app)
        _studio(paths).forget(app.id)
        if purge:
            _purge(paths, app, remaining)
    if not keep_app:
        _close_ports(record, chosen)
        _remove_polkit_actions(paths, record, chosen)
        _uninstall_flatpaks(flatpak, record, chosen)
        if any(isinstance(app.profile, apps.JellyfinProfile) for app in chosen):
            _restore_sound(paths)
    for app in chosen:
        record.discard(app.id)
    record.save()
    for line in _link_hosts(paths, record):
        ui.ok(line)
    left = {app.engine for app in _managed(record)}
    for name, engine in _engines(paths, flatpak).items():
        if keep_app or name in left or not engine.root.exists():
            continue
        if name == "kytyps5":
            _unlink_kyty_homes(paths)
        engine.remove()
        data = paths.profiles / name
        ui.ok(f"Removed {engine.label}'s builds" + (f"; each Steam account's saves and settings stay in {data}" if data.is_dir() else ""))
    ui.ok(f"Removed {_listing(chosen)}")
    return 0


def _desktop_text(paths: Paths, app: App, entry: Path) -> str:
    """The app's desktop file: for a Helium app with an ``own`` entry, Helium's, starting the Helium that is installed.

    Helium's release ships its menu entry and icon; without them, NonSteamApps writes an entry that still starts
    Helium itself. Any other app's entry starts NonSteamApps' launcher.
    """
    if not app.desktop.own:
        return desktop.entry_text(app.name, app.summary, paths.app_link(app.id), paths.artwork(app.id) / "icon.png", entry.stem,
                                  app.desktop.generic, app.desktop.categories)
    program = _runtime(paths).executable
    shipped = program.parent / app.desktop.icon
    icon = shipped if app.desktop.icon and shipped.is_file() else paths.artwork(app.id) / "icon.png"
    try:
        return desktop.program_entry((program.parent / app.desktop.own).read_text(encoding="utf-8"), program, icon, entry.stem)
    except (OSError, UnicodeDecodeError):
        return desktop.entry_text(app.name, app.summary, program, icon, entry.stem, app.desktop.generic, app.desktop.categories,
                                  arguments=(f"--class={entry.stem}",))


def _refresh_desktop(paths: Paths, app: App) -> None:
    """Write the app's menu entry again where it is, as the release it starts may have changed, leaving the taskbar as it is."""
    entry = paths.desktop_entry(app.id)
    if not entry.is_file():
        return
    try:
        if desktop.write_entry(entry, _desktop_text(paths, app, entry)):
            ui.ok(f"Refreshed {app.name}'s entry in Desktop Mode's applications menu")
    except OSError as exc:
        ui.warn(f"could not refresh {app.name}'s entry in Desktop Mode's applications menu: {exc}")


def _add_to_desktop(paths: Paths, app: App) -> None:
    """Add the app to Desktop Mode's applications menu and pin it to Plasma's taskbar (see :mod:`desktop`)."""
    entry = paths.desktop_entry(app.id)
    text = _desktop_text(paths, app, entry)
    try:
        desktop.write_entry(entry, text)
    except OSError as exc:
        ui.warn(f"could not add {app.name} to Desktop Mode's applications menu: {exc}")
        return
    pinned = desktop.pin(desktop.launcher(entry), paths.plasma_layout)
    if pinned is None:
        ui.info(f"Added {app.name} to Desktop Mode's applications menu; Plasma's taskbar could not be changed, so pin it from the menu")
    else:
        ui.ok(f"Added {app.name} to Desktop Mode's applications menu and taskbar")


def _remove_from_desktop(paths: Paths, app: App) -> None:
    """Take the app off Plasma's taskbar and out of Desktop Mode's applications menu, where NonSteamApps put it."""
    entry = paths.desktop_entry(app.id)
    if not entry.exists():
        return
    if desktop.unpin(desktop.launcher(entry), paths.plasma_layout):
        ui.ok(f"Took {app.name} off Desktop Mode's taskbar")
    entry.unlink(missing_ok=True)


def _add_command(paths: Paths) -> None:
    """Put ``nonsteamapps`` on the user's ``PATH``, once (see :mod:`onpath`)."""
    found = onpath.add_once(paths.launcher, paths.home, paths.command_record)
    if "link" in found or "bashrc" in found:
        ui.ok(f"Added the {config.NAME} command; in a new Konsole window, run it by its name, for example: {config.NAME} remove")
    if "taken" in found:
        ui.info(f"{onpath.link_path(paths.home)} is not NonSteamApps', so it stays; run NonSteamApps as {paths.launcher}")


def _remove_command(paths: Paths) -> None:
    if onpath.remove(paths.launcher, paths.home):
        ui.ok(f"Took the {config.NAME} command off your PATH")


def _pin_konsole(paths: Paths) -> None:
    """Pin SteamOS's Konsole to Desktop Mode's taskbar, once, where it is installed (see :func:`desktop.pin_once`)."""
    if not any((folder / KONSOLE).is_file() for folder in APPLICATION_DIRS):
        return
    pinned = desktop.pin_once(desktop.launcher(Path(KONSOLE)), paths.plasma_layout, paths.taskbar_record)
    if pinned:
        ui.ok("Pinned Konsole to Desktop Mode's taskbar")
    elif pinned is None:
        ui.info("Konsole could not be pinned to Desktop Mode's taskbar yet; the next install or update tries again")


def _unpin_konsole(paths: Paths) -> None:
    """Take Konsole off Desktop Mode's taskbar if NonSteamApps pinned it."""
    if desktop.unpin_recorded(paths.plasma_layout, paths.taskbar_record):
        ui.ok("Took Konsole off Desktop Mode's taskbar, where NonSteamApps pinned it")


def _remote_only(paths: Paths, force: bool) -> None:
    """Keep ``cecd``, which reads the TV's remote, to what the remote means, have NonSteamApps' own keyboard type the
    remote's keys unless ``REMOTE_KEYBOARD`` says otherwise (see :mod:`remotekeys`), and put back what NonSteamApps up
    to 2.52.0 changed in Plasma Remote Controllers' settings, which SteamOS no longer uses (see :mod:`remote`)."""
    if remote.cecd_present():
        if remote.leave_out_tv_menus(paths.config.parent, paths.state / remote.CECD_RECORD, force):
            remote.reload_cecd()
            ui.ok("cecd, which reads the TV's remote, no longer presses keys for the TV's own menus, which TVs leave pressed")
        _remote_keyboard(paths)
    _restore_remote_controllers(paths)


def _remote_keyboard(paths: Paths) -> None:
    if not config.enabled(config.read_settings(paths.settings).get(remotekeys.SETTING), default=True):
        if remotekeys.remove(paths):
            ui.ok(f"cecd types the TV remote's keys itself again, as {remotekeys.SETTING}=off asks")
        return
    installed = remotekeys.install(paths)
    if installed is None:
        ui.warn(f"could not start {remotekeys.UNIT}.service (no systemd user session?), so cecd types the TV remote's keys itself")
    elif installed:
        ui.ok("NonSteamApps types the TV remote's buttons, each key pressed and let go at once, so none stays down when a button ends the screensaver")


def _restore_remote_controllers(paths: Paths) -> None:
    if remote.restore(paths.config.parent / remote.FILE, paths.state / remote.RECORD):
        ui.ok("Put back Plasma Remote Controllers' own settings for controllers, which SteamOS no longer uses")


def _restore_remote(paths: Paths) -> None:
    """Put back what :func:`_remote_only` changed in the settings of the daemon that reads the TV's remote."""
    if remotekeys.remove(paths):
        ui.ok("cecd types the TV remote's keys itself again")
    if remote.restore_cecd(paths.config.parent, paths.state / remote.CECD_RECORD):
        remote.reload_cecd()
        ui.ok("Put back cecd's own key mappings for the TV's remote")
    _restore_remote_controllers(paths)


def _unlink_kyty_homes(paths: Paths) -> None:
    """Remove the links to KytyPS5's programs from each account's folder, which keeps only KytyPS5's data."""
    for home in sorted((paths.profiles / "kytyps5").glob("*")):
        if home.is_dir() and home.name != kyty.GAMES:
            kyty.unlink_home(home)


def _parse_launch(argv: Sequence[str]) -> Tuple[str, str, bool, List[str]]:
    if not argv or argv[0].startswith("-"):
        raise ui.Abort(f"launch needs an app: {', '.join(apps.ids())}")
    app_id, rest = argv[0], list(argv[1:])
    account, verbose, extra = "", False, []
    while rest:
        argument = rest.pop(0)
        if argument == "--":
            extra += rest
            break
        if argument == "--verbose":
            verbose = True
        elif argument == "--steam-account":
            account = rest.pop(0) if rest else ""
        elif argument.startswith("--steam-account="):
            account = argument.split("=", 1)[1]
        else:
            extra.append(argument)
    return app_id, account, verbose, extra


def _redirect(log: Path) -> None:
    previous = log.with_name(log.name + ".1")
    if log.exists():
        os.replace(log, previous)
    sys.stdout.flush()
    sys.stderr.flush()
    descriptor = os.open(log, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o644)
    os.dup2(descriptor, 1)
    os.dup2(descriptor, 2)
    os.close(descriptor)


def _scale_setting(settings: Dict[str, str]) -> str:
    return settings.get(TV_SCALE) or settings.get(HELIUM_SCALE) or "auto"


def _app_scale(settings: Dict[str, str], game_mode: bool, app: App) -> Optional[float]:
    """An app's interface scale: in Game Mode a TV's, and on a Steam Deck's own screen the handheld one, for an app laid out for a
    desktop's screen (see :attr:`apps.TvScale.handheld` and :func:`display.scale`)."""
    if not app.tv_scale:
        return None
    handheld = app.tv_scale.handheld and device.current().steam_deck
    return display.scale(_scale_setting(settings), game_mode, layout=app.tv_scale.layout, handheld=handheld)


def _helium_scale(settings: Dict[str, str], game_mode: bool) -> Optional[float]:
    """Helium's interface scale: in Game Mode a TV's, as for every app, and on a Steam Deck's own screen the handheld one (see :func:`display.scale`)."""
    return display.scale(_scale_setting(settings), game_mode, handheld=device.current().steam_deck)


def cmd_launch(argv: Sequence[str], paths: Paths, flatpak: Flatpak) -> int:
    app_id, hint, verbose, extra = _parse_launch(argv)
    app = _choose([app_id])[0]
    settings = config.read_settings(paths.settings)
    account = None
    if config.enabled(settings.get(PER_ACCOUNT), default=True):
        account = steam.launch_account(_steam_root(), hint)
    paths.state.mkdir(parents=True, exist_ok=True)
    if not verbose:
        _redirect(paths.log(app.id))
    print(f"nonsteamapps {__version__}: starting {_listing([app])} for {f'Steam account {account}' if account else 'all accounts'}")
    if steamclient.leave_steam_environment(os.environ):
        print("  without Steam's overlay library and Steam Runtime paths")
    _hide_from_friends(paths, app, settings, hint)
    _follow_remote(app, settings)
    _close_before_sleep(app, settings, flatpak)
    if app.browser:
        return _launch_helium(paths, app, account, extra)
    if app.system:
        return _launch_system(paths, app, extra)
    if app.release:
        return _launch_kyty(paths, app, account, extra)
    if app.appimage:
        return _launch_lichii(paths, app, account, extra)
    if account and app.profile:
        ready = app.profile.prepare(app.home(paths.home), account, lambda options: flatpak.run_quietly(app.flatpak, options))
        if not ready:
            print(f"warning: could not create {app.client}'s data for Steam account {account}; using its shared data")
            account = None
    if not account and app.profile:
        app.profile.prepare_shared(app.home(paths.home))
    _jellyfin(paths, app, account)
    for wanted in app.settings:
        if not wanted.target(app.home(paths.home)).exists():
            apps.seen_as(wanted, _installed_version(flatpak, app) if apps.wants_version(wanted) else "").apply(app.home(paths.home))
    _share_keys(paths, app)
    _share_firmware(paths, app)
    _graphics(paths, app, account)
    _place_userstyles(paths, app, account)
    games = _games_folder(paths, app, account)
    game_mode = steamclient.in_game_mode()
    _console_mode(paths, app, account, settings, game_mode)
    factor = _app_scale(settings, game_mode, app)
    scale, scale_options = app.tv_scale.apply(factor) if app.tv_scale and factor else ([], [])
    required = app.tv_scale.requires if app.tv_scale and factor else None
    folder = app.profile.data_folder(app.home(paths.home), account) if required and app.profile else None
    if folder and required.apply(folder):
        print(f"  set {', '.join(key for key, _ in required.values)} in {required.file}, which the TV scale needs")
    options = [*app.run_options(paths.home, account), *games, *scale_options, *_environment(app, game_mode), *_libraries(app)]
    channel = _link_channel(paths, app, game_mode)
    if channel:
        options += links.sandbox_options(paths.program / "share" / "sandbox", channel[0], app.callbacks)
        if app.portal_links:
            options += links.without_portal()
    command = flatpak.run_args(app.flatpak, [*app.arguments(paths.home, account), *scale, *_qt_window(app, game_mode, factor), *extra], options)
    hidden = [variable for variable in app.sandbox_off_when if variable in os.environ]
    if hidden and config.enabled(settings.get(GAME_MODE_SANDBOX)):
        for variable in hidden:
            del os.environ[variable]
        print(f"  keeping {app.client}'s sandbox on: hid {', '.join(hidden)} ({GAME_MODE_SANDBOX}=1)")
    print("  " + " ".join(command), flush=True)
    if game_mode:
        _tidy_window(app)
    if channel:
        return _serve_links(paths, app, account, command, settings, game_mode, channel)
    os.execvp(command[0], command)
    return EXIT_ERROR


def _jellyfin(paths: Paths, app: App, account: Optional[int]) -> None:
    """Set Jellyfin's playback, sound and TV remote buttons in the Steam account's profile, where they are untouched, with
    the sound chosen for the device on HDMI now (see :mod:`jellyfin` and :mod:`hdmiaudio`)."""
    if not isinstance(app.profile, apps.JellyfinProfile) or not account:
        return
    folder = app.profile.account_folder(app.home(paths.home), account)
    if folder is None:
        return
    plan, line = hdmiaudio.choose(paths.state / hdmiaudio.RECORD)
    print(f"  {line}")
    changed = jellyfin.apply(folder, [*jellyfin.TV, *jellyfin.sound(plan)])
    if jellyfin.place_key_map(folder):
        changed.append("the TV remote's buttons")
    if changed:
        print(f"  set {', '.join(changed)} in the profile")


def _restore_sound(paths: Paths) -> None:
    """Put back the formats HDMI outputs allowed before Jellyfin's sound needed more."""
    if hdmiaudio.restore(paths.state / hdmiaudio.RECORD):
        ui.ok("Put back the sound formats the HDMI output allowed before NonSteamApps set it up for Jellyfin")


def _follow_remote(app: App, settings: Dict[str, str]) -> None:
    """In Game Mode, where ``cecd`` reads the TV's remote, follow the TV's messages while the app runs: let go of a key the
    TV leaves pressed, and pause the app when the TV switches away or turns off, as ``PAUSE_WHEN_TV_SWITCHES`` says
    (see :mod:`cecwatch`)."""
    if steamclient.in_game_mode() and remote.cecd_present():
        pausing = cecwatch.pauses(settings.get(cecwatch.SETTING), app)
        cecwatch.watch(os.getpid(), pausing=app.name if pausing else None)


def _close_before_sleep(app: App, settings: Dict[str, str], flatpak: Flatpak) -> None:
    """In Game Mode, close the app before the device sleeps or shuts down, as ``CLOSE_BEFORE_SLEEP`` says (see :mod:`sleepwatch`)."""
    if steamclient.in_game_mode() and sleepwatch.applies(settings.get(sleepwatch.SETTING), app):
        sleepwatch.watch(os.getpid(), app, flatpak.command)


def _hide_from_friends(paths: Paths, app: App, settings: Dict[str, str], hint: Optional[str]) -> None:
    """Keep an app that Steam started out of the status friends see, as ``INVISIBLE_WHILE_RUNNING`` says (see :mod:`presence`).

    Steam's shortcuts pass ``--steam-account``; an app started from elsewhere, such as the applications menu,
    is not one Steam shows, so the status stays as it is.
    """
    if not hint or not presence.applies(settings.get(presence.SETTING), app.id):
        return
    root = _steam_root()
    account = steam.launch_account(root, hint) if root else None
    localconfig = steam.config_dir(root, account) / "localconfig.vdf" if root and account else None
    keeper = presence.Presence(paths.state, localconfig)
    invisible, message = keeper.hide(os.getpid())
    if message:
        print(f"  {message}", flush=True)
    keeper.watch(os.getpid(), invisible)


def _games_folder(paths: Paths, app: App, account: Optional[int]) -> List[str]:
    """Create the app's games folders, add them to the game list as :func:`apps.add_game_folder` says, and open them to the sandbox for this run."""
    settings = app.profile.settings_file(_app_home(paths, app), account) if isinstance(app.profile, apps.PortableProfile) else None
    options = []
    for name in app.games:
        games = paths.home / name
        try:
            games.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            print(f"  {app.client} starts without {games}: {exc}")
            continue
        if settings and apps.add_game_folder(settings, games, always=app.games_listed):
            print(f"  added {games} to {app.client}'s game list: copy your games there", flush=True)
        options.append(f"--filesystem={games}:ro")
    return options


def _console_mode(paths: Paths, app: App, account: Optional[int], settings: Dict[str, str], game_mode: bool) -> None:
    """Run the emulated console docked or handheld, as ``EDEN_CONSOLE_MODE`` says.

    With ``auto``, it runs docked in Game Mode when Steam runs it at a TV's size, and handheld below that, as on a
    Steam Deck's screen; outside Game Mode, the emulator keeps its own choice.
    """
    if not app.console_mode or not isinstance(app.profile, apps.PortableProfile):
        return
    choice = (settings.get(EDEN_CONSOLE_MODE) or "auto").strip().lower()
    if choice == "auto":
        height = display.screen_height() if game_mode else None
        if not height:
            return
        docked, reason = display.tv_sized(height), f"Steam runs it {height} pixels tall"
    elif choice in ("docked", "handheld"):
        docked, reason = choice == "docked", f"{EDEN_CONSOLE_MODE}={choice}"
    else:
        return
    settings_file = app.profile.settings_file(_app_home(paths, app), account)
    if settings_file and apps.set_console_mode(settings_file, docked):
        print(f"  {app.client} runs {'docked' if docked else 'handheld'}: {reason}", flush=True)


def _graphics(paths: Paths, app: App, account: Optional[int]) -> None:
    """Write the emulator's graphics settings for SteamOS's hardware, such as Vulkan, in case it saved another after a failed start."""
    if not app.graphics or not isinstance(app.profile, apps.PortableProfile):
        return
    settings_file = app.profile.settings_file(_app_home(paths, app), account)
    if settings_file and apps.write_eden_settings(settings_file, app.graphics):
        chosen = ", ".join(f"{key}={value}" for _, key, value in app.graphics if not key.endswith("\\default"))
        print(f"  set {app.client}'s graphics: {chosen}", flush=True)


def _share_keys(paths: Paths, app: App) -> None:
    """Give the emulator the decryption keys installed in the one ``keys_from`` names, so that it does not ask for them at every start."""
    origin = apps.by_id(app.keys_from) if app.keys_from else None
    if not origin or not isinstance(app.profile, apps.PortableProfile) or not isinstance(origin.profile, apps.PortableProfile):
        return
    source = origin.profile.shared_path(_app_home(paths, origin), apps.EDEN_KEYS)
    copied = apps.copy_keys(source, app.profile.shared_path(_app_home(paths, app), apps.EDEN_KEYS))
    if copied:
        print(f"  gave {app.client} the keys installed in {origin.client}: {', '.join(copied)}", flush=True)


def _share_firmware(paths: Paths, app: App) -> None:
    """Give the emulator the firmware installed in the one ``firmware_from`` names, while it has none of its own (see :func:`apps.share_firmware`)."""
    origin = apps.by_id(app.firmware_from) if app.firmware_from else None
    if not origin or not isinstance(app.profile, apps.PortableProfile) or not isinstance(origin.profile, apps.PortableProfile):
        return
    source = origin.profile.shared_path(_app_home(paths, origin), apps.EDEN_FIRMWARE)
    given = apps.share_firmware(source, app.profile.shared_path(_app_home(paths, app), apps.EDEN_FIRMWARE))
    if given:
        print(f"  gave {app.client} the firmware installed in {origin.client}: {given} files", flush=True)


def _place_userstyles(paths: Paths, app: App, account: Optional[int]) -> None:
    folder = app.profile.data_folder(app.home(paths.home), account) if app.userstyles and app.profile else None
    if not folder:
        return
    try:
        written = apps.place_userstyles(paths.userstyles, folder, app.userstyles)
    except OSError as exc:
        print(f"  could not add NonSteamApps' styles to {app.client}: {exc}")
        return
    if written:
        print(f"  added {', '.join(written)} to {app.client}'s userstyles", flush=True)


def _tidy_window(app: App) -> None:
    """In Game Mode, before the app starts: ask for its windows to be full screen, and hide an Electron app's menu bar."""
    if app.window_names:
        x11.watch(app.window_names, os.getpid())
    if app.hide_menu_bar:
        if appmenu.watch(os.getpid()):
            print(f"  hiding {app.client}'s menu bar: NonSteamApps stands in for the desktop's global menu", flush=True)
        else:
            print(f"  {app.client} keeps its menu bar: the session bus is out of reach, or another program owns the global menu", flush=True)


def _qt_window(app: App, game_mode: bool, factor: Optional[float]) -> List[str]:
    """Give a Qt app's first window the screen's size in Game Mode, where it would otherwise keep its own and get black bars."""
    size = display.window_size(factor) if app.qt_window and game_mode else None
    return ["-qwindowgeometry", f"{size[0]}x{size[1]}+0+0"] if size else []


def _link_channel(paths: Paths, app: App, game_mode: bool) -> Optional[Tuple[Path, int]]:
    """In Game Mode, the pipe through which an app with sign-in callbacks, or a sign-in that ends on a web page, passes its links to Helium."""
    if not ((app.callbacks or app.sign_in_ends) and game_mode):
        return None
    if not _runtime(paths).current():
        print(f"  Helium is not installed, so {app.client}'s links open in Steam's browser, from which a sign-in cannot return")
        return None
    try:
        return links.open_channel(links.channel_dir(app.flatpak, os.environ))
    except OSError as exc:
        print(f"  {app.client}'s links open in Steam's browser: {exc}")
        return None


def _sign_in_profile(paths: Paths, app: App, account: Optional[int]) -> Path:
    """The Helium profile for a sign-in that ends on a web page: the Helium app's, with the sign-ins and the password
    manager's extension saved there, where that app is installed and its profile is not open; otherwise the app's own."""
    if "helium" in Record.load(paths.record).apps:
        shared = paths.profile("helium", account)
        if not browser.in_use(shared):
            return shared
    return paths.profile(app.id, account)


def _serve_links(paths: Paths, app: App, account: Optional[int], command: List[str], settings: Dict[str, str], game_mode: bool,
                 channel: Tuple[Path, int]) -> int:
    """Run the app as a child, open its links in Helium in front of it, and hand its sign-ins back to it (see :mod:`links`
    and :mod:`signin`)."""
    pipe, fd = channel
    runtime = _runtime(paths)
    services = config.enabled(settings.get(HELIUM_SERVICES), default=True)
    handheld = device.current().steam_deck
    factor = _helium_scale(settings, game_mode)
    environment = links.browser_environment(os.environ, paths.program / "share" / "sandbox", pipe, app.callbacks)
    browser.single_keystrokes(environment)
    browsers: List[subprocess.Popen] = []
    relays: List[subprocess.Popen] = []
    sources: List[links.Source] = []

    def signed_in(address: str) -> bool:
        try:
            sources.append(x11.Selection(address))
        except OSError as exc:
            print(f"  the sign-in has ended, but its address could not go on the clipboard ({exc}): copy it from Helium's address bar", flush=True)
            return False
        print(f"  the sign-in has ended: its address is on the clipboard for {app.client} to paste", flush=True)
        return True

    def open_web(url: str) -> None:
        ends = signin.starts(url, app.sign_in_ends)
        profile = _sign_in_profile(paths, app, account) if ends else paths.profile(app.id, account)
        browser.prepare(profile, services, False, runtime.widevine, handheld)
        signing_in = ends or bool(browser.allow_callbacks(profile, url, app.callbacks))
        print(f"  opening {'the sign-in page at ' if signing_in else ''}{urllib.parse.urlsplit(url).netloc} in Helium", flush=True)
        name = f"nonsteamapps-{app.id}"
        arguments = browser.flags(profile, url, False, game_mode, factor, name, display.window_size(factor), [paths.focus_extension], handheld)
        if not ends:
            browsers.append(subprocess.Popen([str(runtime.executable), *arguments], env=environment, start_new_session=True))
        else:
            try:
                started, reader, writer = devtools.spawn(runtime.executable, [devtools.SWITCH, *arguments], environment)
            except OSError as exc:
                print(f"  could not start Helium: {exc}", flush=True)
                return
            browsers.append(started)
            sources.append(signin.Watch(reader, writer, app.sign_in_ends, signed_in))
        x11.watch((name,), browsers[-1].pid)

    def deliver(url: str) -> None:
        print(f"  handing the sign-in back to {app.client}", flush=True)
        relays.append(subprocess.Popen([*command, url]))
        links.stop(browsers)

    child = subprocess.Popen(command)
    previous = signal.signal(signal.SIGTERM, lambda *_: child.terminate())
    try:
        return links.serve(child, fd, app.callbacks, open_web, deliver, sources)
    finally:
        signal.signal(signal.SIGTERM, previous)
        for source in sources:
            source.close()
        links.stop(browsers)
        links.reap(relays)
        os.close(fd)
        pipe.unlink(missing_ok=True)


def _environment(app: App, game_mode: bool) -> List[str]:
    """``flatpak run`` options for the display, the global menu NonSteamApps stands in for, and the variables the app is started with from Steam."""
    display_options = X11 if app.x11 else ()
    menu = [f"--talk-name={appmenu.REGISTRAR}"] if app.hide_menu_bar and game_mode else []
    return [*display_options, *menu, *(f"--env={name}={value}" for name, value in (*app.env, *(app.game_mode_env if game_mode else ())))]


def _libraries(app: App) -> List[str]:
    """``flatpak run`` options that let the app's sandbox reach every Steam library folder."""
    root = _steam_root() if app.libraries else None
    folders = steam.library_folders(root) if root else []
    return [f"--filesystem={folder}" for folder in folders if folder.is_dir() and ":" not in str(folder)]


def _launch_helium(paths: Paths, app: App, account: Optional[int], extra: Sequence[str]) -> int:
    runtime = _runtime(paths)
    if not runtime.current():
        raise ui.Abort(f"Helium is not installed; run: {paths.command} install {app.id}")
    settings = config.read_settings(paths.settings)
    game_mode = steamclient.in_game_mode()
    profile = paths.profile(app.profiles_name, account)
    services = config.enabled(settings.get(HELIUM_SERVICES), default=True)
    handheld = device.current().steam_deck
    answer = _widevine_answer(paths)
    drm = app.browser.drm if answer else ()
    if app.browser.drm and not drm:
        how = f"install {app.id}" if answer is False else "update"
        print(f"  {app.name} plays no protected video until Widevine's terms are accepted: run {paths.command} {how} in Konsole", flush=True)
    browser.prepare(profile, services, app.browser.kiosk, runtime.widevine, handheld, drm)
    if not app.browser.kiosk:
        _offer_extensions(paths, profile, services)
        for line in _link_hosts(paths, Record.load(paths.record), [profile]):
            print(f"  {line}", flush=True)
    factor = _helium_scale(settings, game_mode)
    name = f"nonsteamapps-{app.id}"
    window = display.window_size(factor) if game_mode and not app.browser.kiosk else None
    url = app.browser.start_url(account)
    extensions = [paths.focus_extension, *(paths.extension(folder) for folder in app.browser.extensions)]
    command = [str(runtime.executable), *browser.flags(profile, url, app.browser.kiosk, game_mode, factor, name, window, extensions, handheld), *extra]
    print(f"  Helium {runtime.current()}: " + " ".join(command), flush=True)
    if browser.single_keystrokes(os.environ):
        print(f"  typing through GTK's simple input method, as {browser.STEAM_INPUT_METHOD}'s types each key twice in Helium", flush=True)
    if window:
        x11.watch((name,), os.getpid())
    os.execv(command[0], command)
    return EXIT_ERROR


def _offer_extensions(paths: Paths, profile: Path, services: bool) -> None:
    """Give a Helium browser the extensions of the apps installed that have one, such as Bitwarden's, and take back those of apps
    no longer installed (see :func:`browser.offer_extensions`)."""
    owners = {app.helium_extension: app for app in apps.APPS if app.helium_extension}
    installed = Record.load(paths.record).apps
    wanted = [extension for extension, owner in owners.items() if owner.id in installed]
    offered, withdrawn = browser.offer_extensions(profile, wanted, list(owners))
    for extension in offered:
        print(f"  Helium installs {owners[extension].name}'s extension from the Chrome Web Store, as {owners[extension].name} is installed", flush=True)
    for extension in withdrawn:
        print(f"  Helium removes {owners[extension].name}'s extension, as {owners[extension].name} is no longer installed", flush=True)
    if wanted and not services:
        print(f"  Helium cannot download {_names([owners[extension] for extension in wanted])}'s extension while its services are off "
              f"({HELIUM_SERVICES}=0)", flush=True)


def _helium_folders(paths: Paths) -> List[Path]:
    """The user data folders of the Helium browser: each Steam account's profile, and Helium's own, which Desktop Mode's
    applications menu starts (see :class:`apps.DesktopEntry`), whether or not it has started from there yet."""
    accounts = sorted(folder for folder in (paths.profiles / "helium").glob("*") if folder.is_dir())
    return [*accounts, paths.config.parent / "net.imput.helium"]


def _link_hosts(paths: Paths, record: Record, folders: Optional[Sequence[Path]] = None) -> List[str]:
    """Let the extensions in the Helium browser reach the apps installed with an extension and a native messaging host,
    as Bitwarden's reaches Bitwarden's desktop app, while the Helium browser is installed, and take NonSteamApps' hosts
    away otherwise; ``folders`` are the browser's user data folders, all of them by default (see
    :func:`browser.offer_native_hosts`). Return what changed, to say."""
    owners = [app for app in apps.APPS if app.native_host and app.helium_extension]
    hosts = {
        app.native_host.name: browser.native_host(app.native_host.name, f"{app.client}'s desktop app, through NonSteamApps",
                                                  paths.program / "share" / app.native_host.script, app.helium_extension)
        for app in owners
    }
    wanted = [app.native_host.name for app in owners if app.id in record.apps and "helium" in record.apps]
    changed: Dict[str, str] = {}
    for folder in _helium_folders(paths) if folders is None else folders:
        written, withdrawn = browser.offer_native_hosts(folder, hosts, wanted)
        for app in owners:
            if app.native_host.name in written:
                changed[app.id] = f"{app.client}'s extension in Helium can reach {app.client}'s desktop app"
            elif app.native_host.name in withdrawn:
                changed.setdefault(app.id, f"{app.client}'s extension in Helium no longer reaches {app.client}'s desktop app")
    return list(changed.values())


def _launch_kyty(paths: Paths, app: App, account: Optional[int], extra: Sequence[str]) -> int:
    """Start KytyPS5's launcher in the account's folder, which holds its settings and saves (see :mod:`kyty`).

    The launcher runs a game through the program in ``$TERMINAL``; NonSteamApps' own runs it without a window.
    """
    runtime = _kyty(paths)
    if not runtime.current():
        raise ui.Abort(f"KytyPS5 is not installed; run: {paths.command} install {app.id}")
    settings = config.read_settings(paths.settings)
    home = paths.profile(app.id, account)
    fresh = not (home / kyty.SETTINGS_FILE).exists()
    launcher = runtime.prepare_home(home)
    for name in kyty.share_game_data(home, paths.profiles / app.id / kyty.GAMES):
        print(f"  {home / name} stays as it is: it holds what the shared folder already has")
    for wanted in app.release.settings:
        if not wanted.target(home).exists():
            wanted.apply(home)
    apps.apply_changes(home, app.release.changes)
    if fresh:
        others = [path for path in sorted((paths.profiles / app.id).glob(f"*/{kyty.SETTINGS_FILE}")) if path.parent != home]
        folders = kyty.game_folders(others)
        if folders:
            apps.IniSettings(kyty.SETTINGS_FILE, (("Launcher", "game_dirs", folders),)).apply(home)
            print(f"  starting with the game folders another account set up: {folders}")
    listed = kyty.listed_game_folders(home / kyty.SETTINGS_FILE)
    if not any(Path(folder).is_dir() for folder in listed):
        games = paths.home / kyty.DEFAULT_GAMES
        games.mkdir(parents=True, exist_ok=True)
        folders = listed if str(games) in listed else [*listed, str(games)]
        apps.IniSettings(kyty.SETTINGS_FILE, (("Launcher", "game_dirs", kyty.game_folders_value(folders)),)).apply(home)
        reason = "none of the game folders KytyPS5 lists exists" if listed else "KytyPS5 lists no game folder"
        print(f"  {reason}, so it has {games}: copy your games there, or add folders in its global settings")
    game_mode = steamclient.in_game_mode()
    factor = _app_scale(settings, game_mode, app)
    variables = {"TERMINAL": str(paths.program / "share" / "kytyps5" / "terminal")}
    if factor:
        variables.update(app.tv_scale.variables(factor))
    if game_mode:
        variables.update(app.game_mode_env)
        variables.update(RESOURCE_NAME=app.fullscreen_class, SDL_APP_ID=app.fullscreen_class)
    os.environ.update(variables)
    os.chdir(home)
    argv = [str(launcher), *extra]
    print(f"  KytyPS5 {runtime.describe(runtime.current() or '')} in {home}: "
          + " ".join([*(f"{name}={value}" for name, value in variables.items()), *argv]), flush=True)
    if game_mode:
        _tidy_window(app)
    os.execv(argv[0], argv)
    return EXIT_ERROR


def _launch_lichii(paths: Paths, app: App, account: Optional[int], extra: Sequence[str]) -> int:
    """Start Lichii's AppImage in the account's folder, or the shared one, whose ``user`` folder holds all its data (see :mod:`lichii`)."""
    runtime = _lichii(paths)
    if not runtime.current():
        raise ui.Abort(f"Lichii is not installed; run: {paths.command} install {app.id}")
    settings = config.read_settings(paths.settings)
    home = _app_home(paths, app)
    if account:
        app.profile.prepare(home, account, lambda options: 0)
        folder = app.profile.path(home, account)
    else:
        app.profile.prepare_shared(home)
        folder = app.profile.data_folder(home, None).parent
    _share_keys(paths, app)
    _share_firmware(paths, app)
    _graphics(paths, app, account)
    _games_folder(paths, app, account)
    game_mode = steamclient.in_game_mode()
    _console_mode(paths, app, account, settings, game_mode)
    build = lichii.build_number(runtime.current() or "")
    if apps.lichii_seen(build).apply(folder):
        print("  recorded Lichii's question about crash reports as asked" + (f" and build {build}'s news as seen" if build else "")
              + ", so that it opens on the games")
    factor = _app_scale(settings, game_mode, app)
    variables = dict(app.env)
    if factor:
        variables.update(app.tv_scale.variables(factor))
    if game_mode:
        variables.update(app.game_mode_env)
    os.environ.update(variables)
    os.chdir(folder)
    argv = [str(runtime.program), *app.args, *_qt_window(app, game_mode, factor), *extra]
    print(f"  Lichii {runtime.describe(runtime.current() or '')} in {folder}: "
          + " ".join([*(f"{name}={value}" for name, value in variables.items()), *argv]), flush=True)
    os.execv(argv[0], argv)
    return EXIT_ERROR


def _launch_system(paths: Paths, app: App, extra: Sequence[str]) -> int:
    command = shutil.which(app.system.command)
    if not command:
        raise ui.Abort(f"{app.client} ({app.system.command}) is not installed; SteamOS includes it")
    settings = config.read_settings(paths.settings)
    game_mode = steamclient.in_game_mode()
    profile = paths.profile(app.id, None)
    desktop = config.xdg_dir(os.environ, "XDG_CONFIG_HOME", paths.home, ".config")
    if desktop == profile / "config":
        desktop = paths.home / ".config"
    app.system.prepare(profile, desktop)
    variables = app.system.environment(profile, desktop, os.environ, game_mode)
    factor = _app_scale(settings, game_mode, app)
    scale = app.tv_scale.apply(factor)[0] if factor else []
    if factor:
        variables.update(app.tv_scale.variables(factor))
    os.environ.update(variables)
    argv = [command, *app.args, *scale, *_qt_window(app, game_mode, factor), *extra]
    print("  " + " ".join([*(f"{name}={value}" for name, value in variables.items()), *argv]), flush=True)
    os.execv(command, argv)
    return EXIT_ERROR


def _update_program(args, paths: Paths) -> bool:
    """Replace NonSteamApps with the latest version from where it was installed, which then updates the apps.

    Returns only in the version that has just replaced the one before, with ``True``, or when no new version can be had,
    with ``False``.
    """
    previous = os.environ.pop(selfupdate.UPDATED_FROM_VARIABLE, None)
    if previous is not None:
        ui.ok(f"Updated NonSteamApps from {previous} to {__version__}" if previous != __version__ else f"NonSteamApps {__version__} is up to date")
        return True
    source = selfupdate.source(paths)
    ui.log(f"Updating NonSteamApps from {source}")
    try:
        with tempfile.TemporaryDirectory(prefix="nonsteamapps-update.") as work:
            selfupdate.copy(selfupdate.fetch(source, Path(work)), paths.program, os.environ)
    except (selfupdate.UpdateError, OSError) as exc:
        ui.warn(f"NonSteamApps itself was not updated, so version {__version__} updates the apps: {exc}")
        return False
    os.environ[selfupdate.UPDATED_FROM_VARIABLE] = __version__
    argv = [str(paths.launcher), "update", *(["--yes"] if args.yes else []), *(["--quiet"] if args.quiet else [])]
    if not args.restart_steam:
        argv.append("--no-restart-steam")
    with ui.paused():
        sys.stdout.flush()
        sys.stderr.flush()
        os.execv(str(paths.launcher), argv)


def _update_apps(paths: Paths, flatpak: Flatpak, record: Record, managed: Sequence[App], manual: bool = True) -> bool:
    """Update the programs the apps run in, unless they wait for a ``manual`` update, then the apps NonSteamApps installed from
    Flathub; return whether all of it worked."""
    own_layouts = layouts.used_by(app.controller for app in managed)
    root = _steam_root() if own_layouts else None
    for title in layouts.install(root, own_layouts)[1] if root else []:
        ui.ok(f"Refreshed the {title} controller layout")
    complete = True
    for engine in _engines_to_update(paths, flatpak, managed, manual):
        ui.step(engine.label)
        try:
            build = engine.update(asked=manual)
        except (BuildError, OSError) as exc:
            ui.warn(f"{engine.label} was not updated, so the version installed stays: {exc}")
            complete = False
        else:
            ui.ok(f"Updated {engine.label} to {engine.describe(build)}" if build else f"{engine.label} is up to date")
    flathub = _flathub_apps(managed)
    if flathub:
        ui.step("Flathub apps")
        try:
            _update_flathub(paths, flatpak, record, flathub)
        except FlatpakError as exc:
            ui.warn(f"The Flathub apps were not all updated: {exc}")
            complete = False
    return complete


def _update_flathub(paths: Paths, flatpak: Flatpak, record: Record, flathub: Sequence[App]) -> None:
    """Update the apps of ``flathub`` that NonSteamApps installed itself, and say which are gone from Flatpak though in use."""
    installed = flatpak.listed()
    for app in flathub:
        if app.flatpak not in installed:
            ui.warn(f"{app.name}'s program, {app.client}, is no longer installed, so its shortcut opens nothing. To install it again, "
                    f"run: {paths.command} install {app.id}. To take it out of Steam, run: {paths.command} remove {app.id}")
    ours = [app for app in flathub if record.owns_flatpak(app.id) and getattr(installed.get(app.flatpak), "installation", "") == "user"]
    if not ours:
        ui.info("Discover updates the Flathub apps in use, as NonSteamApps installed none of them")
        return
    ui.log(f"Updating {_listing(ours)}")
    flatpak.update([app.flatpak for app in ours], quiet=ui.quiet)
    ui.ok("The Flathub apps are up to date")


def cmd_update(args, paths: Paths, flatpak: Flatpak) -> int:
    """Update NonSteamApps, unless ``--apps-only``, then the apps, keeping which apps are installed and how they are set up."""
    record = Record.load(paths.record)
    managed = _managed(record)
    manual = not args.apps_only
    steps = manual + len(_engines_to_update(paths, flatpak, managed, manual)) + bool(_flathub_apps(managed)) + 2 * (manual and bool(managed))
    with ui.progress(steps):
        complete = True
        if manual:
            ui.step("NonSteamApps")
            complete = _update_program(args, paths)
        complete = _update_apps(paths, flatpak, record, managed, manual) and complete
        if not managed:
            ui.info(f"No apps are installed yet; install some with: {paths.command} install")
        elif manual:
            ui.step("Settings, TV remote and Desktop Mode")
            message = config.install_defaults(paths.program / "share" / "config" / config.SETTINGS_FILE, paths.settings)
            if message:
                ui.info(message)
            _ask_widevine(paths, managed, install=False)
            timer.refresh(paths)
            _remote_only(paths, force=False)
            _pin_konsole(paths)
            _add_command(paths)
            for app in managed:
                _link(paths, app)
                if app.desktop:
                    _refresh_desktop(paths, app)
            for line in _link_hosts(paths, record):
                ui.ok(line)
            ui.step("Steam library")
            try:
                steam_add(paths, managed, "all", args.restart_steam, overwrite=False, flatpak=flatpak)
            except ui.Abort as exc:
                ui.warn(str(exc))
                complete = False
    return 0 if complete else EXIT_ERROR


def _engines_to_update(paths: Paths, flatpak: Flatpak, managed: Sequence[App], manual: bool) -> List[Engine]:
    used = {app.engine for app in managed}
    return [engine for name, engine in _engines(paths, flatpak).items() if name in used and (manual or engine.weekly)]


def _flathub_apps(managed: Sequence[App]) -> List[App]:
    return [app for app in managed if app.flatpak and not app.from_source]


def cmd_rollback(args, paths: Paths, flatpak: Flatpak) -> int:
    engine = _engines(paths, flatpak)[args.app]
    version = engine.describe(engine.rollback())
    ui.ok(f"Switched {engine.label} back to {version}" + (", which the weekly update keeps until a newer one is out" if engine.weekly else "")
          + f"; {paths.command} update switches to the newest again")
    return 0


def cmd_steam(args, paths: Paths, flatpak: Flatpak) -> int:
    _refuse_root()
    chosen = _choose(args.apps) or _managed(Record.load(paths.record))
    if not chosen:
        raise ui.Abort(f"no apps are installed; install some with: {paths.command} install")
    if args.action == "add":
        steam_add(paths, chosen, args.user or "all", args.restart_steam, flatpak=flatpak)
    elif args.action == "remove":
        steam_remove(paths, chosen, args.user or "all", args.restart_steam)
    else:
        root = _steam_root()
        if root is None:
            raise ui.Abort("Steam was not found")
        files = steam.open_shortcuts(root, steam.select_accounts(root, args.user or "all"))
        names = steam.account_names(root)
        for app in chosen:
            results = _shortcuts(files, paths, app)
            for result in results:
                print(_report(result, "present", names))
            if not results:
                print(f"{app.name}: not in the Steam library (add it with: {paths.command} steam add {app.id})")
    return 0


def _describe(app: App, record: Record, found: Optional[Installed], engine: Optional[Engine] = None) -> str:
    if engine:
        build = engine.current() if found or app.id in record.apps else None
        if not build or app.browser:
            return f"in Helium {build}" if build else "not installed"
        return f"{app.client} {engine.describe(build)}, " + (f"built here from its source ({_where(found)})" if found else "from its GitHub releases")
    if app.system:
        command = shutil.which(app.system.command)
        return f"{app.client} from the system ({command})" if command else f"not found ({app.system.command})"
    if found is None:
        return "not installed"
    version = f" {found.version}" if found.version else ""
    origin = "installed by NonSteamApps" if record.owns_flatpak(app.id) and found.installation == "user" else "installed another way"
    return f"{app.client}{version} ({_where(found)}, {origin})"


def cmd_list(args, paths: Paths, flatpak: Flatpak) -> int:
    record = Record.load(paths.record)
    installed = flatpak.installed() if flatpak.available() else {}
    engines = _engines(paths, flatpak)
    for app in apps.APPS:
        status = _describe(app, record, installed.get(app.flatpak), engines.get(app.engine))
        managed = "in use" if app.id in record.apps else "available"
        print(f"{app.id:<10}{managed:<11}{status}")
        print(f"{'':<21}{app.summary}")
    return 0


def _size(path: Path) -> str:
    """The size of what is only in ``path``: links, hard ones included, are not counted."""
    entries = [path] if path.is_file() else path.rglob("*")
    total = sum(entry.stat().st_size for entry in entries if entry.is_file() and not entry.is_symlink() and entry.stat().st_nlink == 1)
    for unit in ("B", "KB", "MB", "GB"):
        if total < 1024 or unit == "GB":
            return f"{total:.0f} {unit}" if unit == "B" else f"{total:.1f} {unit}"
        total /= 1024
    return ""


def _helium_status(paths: Paths, settings: Dict[str, str]) -> str:
    runtime = _runtime(paths)
    current = runtime.current()
    if not current:
        return "not installed"
    others = [version for version in runtime.versions() if version != current]
    services = "on" if config.enabled(settings.get(HELIUM_SERVICES), default=True) else "off"
    widevine = "downloaded" if any(runtime.widevine.glob("*/manifest.json")) else "not downloaded yet"
    return (f"{current}" + (f" (also {', '.join(others)})" if others else "")
            + f"; services {services}; Widevine {widevine}")


def _build_status(paths: Paths, runtime: Builds) -> str:
    current = runtime.current()
    if not current:
        return "not installed"
    others = [runtime.describe(tag) for tag in runtime.versions() if tag != current]
    return runtime.describe(current) + (f" (also {', '.join(others)})" if others else "") + f"; newer builds with: {paths.command} update"


def _nx2_status(paths: Paths, flatpak: Flatpak) -> str:
    builder = _nx2(paths, flatpak)
    current = builder.current()
    if not current:
        return "not installed" + (f"; the last build's log is {builder.log}" if builder.log.is_file() else "")
    others = [nx2.describe(build) for build in builder.builds() if build.flatpak != current.flatpak]
    return (nx2.describe(current) + (f" (also {', '.join(others)})" if others else "")
            + f"; build log {builder.log}; its newest source with: {paths.command} update")


def cmd_doctor(args, paths: Paths, flatpak: Flatpak) -> int:
    try:
        release = dict(
            line.split("=", 1) for line in Path("/etc/os-release").read_text(encoding="utf-8").splitlines() if "=" in line
        ).get("PRETTY_NAME", "unknown").strip('"')
    except OSError:
        release = "unknown"
    settings = config.read_settings(paths.settings)
    separate = config.enabled(settings.get(PER_ACCOUNT), default=True)
    print(ui.bold(f"NonSteamApps {__version__}"))
    rows = [
        ("System", f"{release} ({platform.machine()}, kernel {platform.release()})"),
        ("Session", "Game Mode (gamescope)" if steamclient.in_game_mode() else f"{os.environ.get('XDG_SESSION_TYPE', 'unknown')} desktop"),
        ("Program", str(paths.program)),
        ("Settings", f"{paths.settings} (sign-ins {'separate for each Steam account' if separate else 'shared'})"),
        ("Python", platform.python_version()),
        ("Flatpak", "available" if flatpak.available() else "not installed"),
        ("Helium", _helium_status(paths, settings)),
        *([("Widevine", _widevine_status(paths))] if _streaming(Record.load(paths.record)) else []),
        ("KytyPS5", _build_status(paths, _kyty(paths))),
        ("Lichii", _build_status(paths, _lichii(paths))),
        ("Eden-NX2", _nx2_status(paths, flatpak)),
        ("Firewall", _firewall_status(Record.load(paths.record))),
        ("polkit", _polkit_status(paths, Record.load(paths.record))),
        ("sudo", _account().status()),
        ("TV scale", f"{_scale_setting(settings)} (Helium apps, {_names([app for app in apps.APPS if app.tv_scale])})"),
        ("Updates", timer.status(paths)),
    ]
    if remote.cecd_present():
        rows.append(("TV remote", f"{remotekeys.status(paths)}; see what it sent with: {paths.command} remote-log"))
    root = _steam_root()
    rows.append(("Steam", f"{root} ({'running' if steamclient.running() else 'not running'})" if root else "not found"))
    for label, value in rows:
        print(f"  {label:<10} {value}")
    record = Record.load(paths.record)
    installed = flatpak.installed() if flatpak.available() else {}
    files = steam.open_shortcuts(root, steam.account_ids(root)) if root else {}
    names = steam.account_names(root) if root else {}
    print(ui.bold("Apps"))
    engines = _engines(paths, flatpak)
    for app in apps.APPS:
        if app.id not in record.apps and (not app.flatpak or app.flatpak not in installed):
            continue
        print(f"  {app.id:<10} {_describe(app, record, installed.get(app.flatpak), engines.get(app.engine))}")
        if root:
            results = _shortcuts(files, paths, app)
            for result in results:
                print(f"  {'':<10} {_report(result, 'in the library as', names)}")
            for tool in sorted(set(compat.forced(root, [result.appid for result in results]).values())):
                print(f"  {'':<10} forced to the Steam Play tool {tool}, so it may not start; run: {paths.command} steam add {app.id}")
        if app.browser or app.system or app.release or app.appimage:
            folders = sorted(path for name in dict.fromkeys((app.profiles_name, app.id)) for path in (paths.profiles / name).glob("*") if path.is_dir())
        else:
            folders = app.profile.existing(app.home(paths.home)) if app.profile else []
        for folder in folders:
            print(f"  {'':<10} data: {folder} ({_size(folder)})")
            playback = apps.playback_report(app.playback, folder) if app.playback else None
            if playback:
                print(f"  {'':<12} playback: {playback}")
        origin = _studio(paths).origin(app.id) if _own_icons(paths) else ""
        print(f"  {'':<10} artwork: " + (f"drawn around its own icon, {origin}" if origin else "NonSteamApps' own"))
        log = paths.log(app.id)
        if log.is_file():
            lines = log.read_text(encoding="utf-8", errors="replace").splitlines()
            print(f"  {'':<10} last launch log ({log}):")
            for line in lines[-8:]:
                print(f"  {'':<12} {line}")
    return 0


def cmd_remote_keys(args, paths: Paths, flatpak: Flatpak) -> int:
    return remotekeys.run(args.restore)


def cmd_remote_log(args, paths: Paths, flatpak: Flatpak) -> int:
    """Show what this device runs, ``cecd``'s log and what NonSteamApps' keyboard wrote, and keep a copy in the state folder."""
    if not shutil.which("journalctl"):
        raise ui.Abort("journalctl is not available, so there is no log to show")
    if not remote.cecd_present():
        ui.warn("cecd is not installed here, so there is nothing to show")
    elif not remotekeys.running(paths):
        ui.warn(f"{remotekeys.UNIT}.service is not running, so only cecd's own lines are shown")
    ui.info(f"What the TV's remote sent, since {remotelog.since(args.since)}: lines from {remotekeys.UNIT} give each message, how long it took "
            "to arrive and the key typed for it; cecd's say when it woke the TV")
    log = paths.state / remotelog.FILE
    log.parent.mkdir(parents=True, exist_ok=True)
    process = subprocess.Popen(remotelog.command(args.since, args.follow), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, text=True, errors="replace")
    header = [f"{line}\n" for line in remotelog.report(paths)]
    sys.stdout.writelines(header)
    copy = None
    try:
        for line in process.stdout:
            sys.stdout.write(line)
            sys.stdout.flush()
            if copy is None:
                copy = log.open("w", encoding="utf-8")
                copy.writelines(header)
            copy.write(line)
            copy.flush()
    except KeyboardInterrupt:
        process.terminate()
    finally:
        process.stdout.close()
        status = process.wait()
        if copy is not None:
            copy.close()
    if copy is not None:
        ui.info(f"Saved to {log}")
    return 0 if status in (0, -signal.SIGTERM, -signal.SIGINT) else EXIT_ERROR


def cmd_uninstall(args, paths: Paths, flatpak: Flatpak) -> int:
    _refuse_root()
    if not (paths.program / "lib" / config.NAME / "__init__.py").is_file():
        raise ui.Abort(f"refusing to remove unexpected directory {paths.program}")
    record = Record.load(paths.record)
    managed = _managed(record)
    purge = args.purge
    retry = f"{paths.command} uninstall" + (" --purge" if purge else "") + (" --keep-apps" if args.keep_apps else "")
    _refuse_inside_steam(paths, managed, retry)
    if managed and ui.interactive():
        whole = (f"Remove all of NonSteamApps and its Steam shortcuts, keeping {_listing(managed)} installed" if args.keep_apps
                 else f"Remove all of NonSteamApps: its Steam shortcuts and {_listing(managed)}")
        if not ui.confirm(f"{whole}? Answer no to choose apps to remove instead", default=False):
            chosen = _ask_remove(record)
            if not chosen:
                ui.info("Nothing was removed")
                return 0
            return _remove_apps(paths, flatpak, record, chosen, _purge_wanted(args.purge, chosen), args.keep_apps, args.restart_steam)
        purge = purge or ui.confirm("Also delete every app's sign-ins and your settings?", default=False)
    else:
        question = "Remove NonSteamApps and its Steam shortcuts"
        if managed and not args.keep_apps:
            question += f", and uninstall {_listing(managed)}"
        question += ", deleting every app's sign-ins and your settings?" if purge else "? Sign-ins and settings are kept."
        if not ui.confirm(question, default=not purge):
            ui.info("Nothing was removed")
            return EXIT_ERROR
    ui.log("Removing NonSteamApps")
    steam_remove(paths, managed, "all", args.restart_steam, retry)
    for app in apps.APPS:
        _remove_from_desktop(paths, app)
    _unpin_konsole(paths)
    _remove_command(paths)
    if purge:
        for app in managed:
            _purge(paths, app)
    for line in _link_hosts(paths, Record(paths.record)):
        ui.ok(line)
    if not args.keep_apps:
        _close_ports(record, managed)
        _remove_polkit_actions(paths, record, managed)
        _uninstall_flatpaks(flatpak, record, managed)
    if paths.nx2.exists():
        _nx2(paths, flatpak).remove()
    _restore_remote(paths)
    _restore_sound(paths)
    timer.remove(paths)
    shutil.rmtree(paths.state, ignore_errors=True)
    _unlink_kyty_homes(paths)
    if purge:
        shutil.rmtree(paths.config, ignore_errors=True)
        shutil.rmtree(paths.program)
        ui.ok("Removed NonSteamApps")
        return 0
    for child in paths.program.iterdir():
        if child == paths.profiles:
            continue
        if child.is_dir() and not child.is_symlink():
            shutil.rmtree(child)
        else:
            child.unlink()
    kept = f", {paths.profiles}" if paths.profiles.exists() else ""
    if not any(paths.program.iterdir()):
        paths.program.rmdir()
    ui.ok(f"Removed NonSteamApps; sign-ins stay in ~/.var/app{kept} and settings in {paths.config}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=config.NAME,
        description="Install apps from Flathub, or in NonSteamApps' own Helium, and add them to the Steam library "
                    "with separate sign-ins per Steam account.",
        epilog=f"Apps: {', '.join(apps.ids())}. Steam starts each one with: {config.NAME} launch APP [--steam-account ID] [-- ARGS]",
    )
    parser.add_argument("--version", action="version", version=f"{config.NAME} {__version__}")
    commands = parser.add_subparsers(dest="command", metavar="command")
    commands.required = True

    def common(sub: argparse.ArgumentParser) -> None:
        sub.add_argument("-y", "--yes", action="store_true", help="answer yes to every question")
        sub.add_argument("-q", "--quiet", action="store_true", help="only print warnings and errors")

    def restart(sub: argparse.ArgumentParser) -> None:
        sub.add_argument("--no-restart-steam", dest="restart_steam", action="store_false",
                         help="leave Steam closed after changing its library")

    sub = commands.add_parser("install", help="install apps, or set them up again, and add them to Steam (default: ask about each app)")
    sub.add_argument("apps", nargs="*", metavar="APP")
    sub.add_argument("--steam-user", default="all", help="Steam accounts that get shortcuts: all (default), auto or an account ID")
    sub.add_argument("--no-steam", dest="steam", action="store_false", help="do not change the Steam library")
    sub.add_argument("--no-auto-update", dest="auto_update", action="store_false", help="do not install the weekly update timer")
    sub.add_argument("--helium-archive", metavar="FILE", help="install Helium from a release archive (its .asc signature beside it)")
    sub.add_argument("--kytyps5-archive", metavar="FILE",
                     help="install KytyPS5 from a Linux build archive, named as its releases name them (KytyPS5-DATE-COMMIT-Linux-x86_64.tar.gz)")
    sub.add_argument("--lichii-archive", metavar="FILE",
                     help=f"install Lichii from its AppImage ({' or '.join(lichii.ASSETS.values())}), found among its releases by its SHA-256")
    sub.add_argument("--eden-nx2-commit", metavar="COMMIT",
                     help="build Eden-NX2 from this commit of its source, all 40 characters, rather than its branch's newest")
    sub.add_argument("--skip-verify", action="store_true",
                     help="install Helium without checking its signature, or KytyPS5 or Lichii without checking it against GitHub (not recommended)")
    restart(sub)
    common(sub)
    sub.set_defaults(func=cmd_install)

    sub = commands.add_parser("remove", help="remove apps from Steam and uninstall the ones NonSteamApps installed")
    sub.add_argument("apps", nargs="*", metavar="APP", help="the apps to remove; without any, asks about each installed app")
    sub.add_argument("--purge", action="store_true", help="also delete the apps' data for every Steam account")
    sub.add_argument("--keep-app", action="store_true", help="only remove the Steam shortcut; keep the app installed")
    restart(sub)
    common(sub)
    sub.set_defaults(func=cmd_remove)

    sub = commands.add_parser("list", help="show every app and whether it is installed")
    sub.set_defaults(func=cmd_list)

    sub = commands.add_parser("update", help="update NonSteamApps and the apps it installed, keeping your apps and their settings")
    sub.add_argument("--apps-only", action="store_true",
                     help="update only the apps and Helium, as the weekly timer does; KytyPS5, Lichii and Eden-NX2 stay as they are")
    restart(sub)
    common(sub)
    sub.set_defaults(func=cmd_update)

    sub = commands.add_parser("rollback", help="switch Helium, KytyPS5, Lichii or Eden-NX2 back to the version installed before")
    sub.add_argument("app", nargs="?", choices=("helium", "kytyps5", "lichii", "edennx2"), default="helium")
    common(sub)
    sub.set_defaults(func=cmd_rollback)

    sub = commands.add_parser("steam", help="add, remove or show Steam shortcuts (default: every app in use)")
    sub.add_argument("action", choices=("add", "remove", "status"))
    sub.add_argument("apps", nargs="*", metavar="APP")
    sub.add_argument("--user", help="all (default), auto (the most recent sign-in) or an account ID")
    restart(sub)
    common(sub)
    sub.set_defaults(func=cmd_steam)

    sub = commands.add_parser("doctor", help="show diagnostics for troubleshooting")
    sub.set_defaults(func=cmd_doctor)

    sub = commands.add_parser("uninstall", help="remove NonSteamApps, its shortcuts and the apps it installed")
    sub.add_argument("--purge", action="store_true", help="also delete every app's data and your settings")
    sub.add_argument("--keep-apps", action="store_true", help="keep the apps installed")
    restart(sub)
    common(sub)
    sub.set_defaults(func=cmd_uninstall)

    sub = commands.add_parser("remote-log", help="show what the TV's remote sent and when, to troubleshoot a key that stays pressed")
    sub.add_argument("--since", default="1h", help="how long ago to start, such as 10min or 2h, or a time, such as 21:30 (default: 1h)")
    sub.add_argument("-f", "--follow", action="store_true", help="keep showing new lines until Ctrl+C")
    sub.set_defaults(func=cmd_remote_log)

    sub = commands.add_parser("remote-keys")
    sub.add_argument("--restore", action="store_true")
    sub.set_defaults(func=cmd_remote_keys)

    sub = commands.add_parser("launch", help="start an app (what Steam runs)")
    sub.add_argument("app", metavar="APP")
    return parser


def main(argv: Optional[Sequence[str]] = None, paths: Optional[Paths] = None, flatpak: Optional[Flatpak] = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    paths = paths or Paths.detect()
    flatpak = flatpak or Flatpak()
    try:
        if argv and argv[0] == "launch":
            return cmd_launch(argv[1:], paths, flatpak)
        args = build_parser().parse_args(argv)
        ui.quiet = getattr(args, "quiet", False)
        ui.assume_yes = getattr(args, "yes", False)
        return args.func(args, paths, flatpak)
    except ui.Abort as exc:
        ui.error(str(exc))
    except (steam.SteamError, FlatpakError, BuildError, OSError) as exc:
        ui.error(str(exc))
    except KeyboardInterrupt:
        return EXIT_INTERRUPTED
    return EXIT_ERROR
