"""The ``nonsteamapps`` command. Steam starts each app through ``nonsteamapps launch <app>``."""

from __future__ import annotations

import argparse
import contextlib
import os
import platform
import shlex
import shutil
import signal
import stat
import subprocess
import sys
from pathlib import Path
from typing import Callable, Dict, Iterable, Iterator, List, Mapping, NamedTuple, Optional, Sequence, Set, Tuple, Union

from . import (
    __version__, apps, artwork, awake, browser, collection, compat, config, controllers, desktop, device, hdmiaudio, kyty, layouts, lichii, nx2,
    onpath, polkit, remote, remotekeys, remotelog, resolution, selfupdate, steam, steamclient, timer, ui,
)
from . import account as accounts
from .apps import App
from .builds import BuildError, Builds
from .config import Paths, Record
from .firewall import Firewall
from .flatpak import Flatpak, FlatpakError, Installed, installations
from .fsutil import atomic_write_json, read_json
from .launch import (
    EXIT_ERROR, HELIUM_SERVICES, PER_ACCOUNT, WIDEVINE_RECORD, _app_home, _choose, _installed_version, _joined, _kyty, _lichii, _link_hosts,
    _listing, _longshot, _names, _no_build, _recompia, _runtime, _scale_setting, _widevine_answer,
)

EXIT_INTERRUPTED = 130
COLLECTION = "STEAM_COLLECTION"
DEFAULT_COLLECTION = "NonSteamApps"
APP_ICONS = "APP_ICONS"
APPLICATION_DIRS = (Path("/usr/share/applications"), Path("/usr/local/share/applications"))
KONSOLE = "org.kde.konsole.desktop"
ICON_THEMES = (Path("/usr/share/icons/breeze"), Path("/usr/share/icons/hicolor"), Path("/usr/share/pixmaps"))
RESOLUTION_HINT = "⚙ ▸ Properties ▸ Shortcut ▸ Maximum Game Resolution ▸ Native"
LOG_START, LOG_END = 15, 8
Engine = Union[Builds, nx2.Builder]


def _refuse_root() -> None:
    if os.getuid() == 0 and os.environ.get("NONSTEAMAPPS_ALLOW_ROOT") != "1":
        raise ui.Abort("run this without sudo: NonSteamApps asks for your password itself where it needs it")


def _managed(record: Record) -> List[App]:
    return [app for app in apps.APPS if app.id in record.apps]


def _ids(chosen: Sequence[App]) -> str:
    """The apps' IDs, as a command takes them."""
    return " ".join(app.id for app in chosen)


def _apart(paths: Paths, chosen: Sequence[App]) -> str:
    """The apps' IDs for a command that takes every app in use where it names none, so ``""`` where ``chosen`` are all of them."""
    return "" if {app.id for app in chosen} == {app.id for app in _managed(Record.load(paths.record))} else f" {_ids(chosen)}"


def _nx2(paths: Paths, flatpak: Flatpak) -> nx2.Builder:
    return nx2.Builder(paths.nx2, flatpak.command)


def _engines(paths: Paths, flatpak: Flatpak) -> Dict[str, Engine]:
    """What NonSteamApps installs itself, by the name :attr:`App.engine` has for it."""
    return {"helium": _runtime(paths), "kytyps5": _kyty(paths), "lichii": _lichii(paths), "recompia": _recompia(paths),
            "longshot": _longshot(paths), "edennx2": _nx2(paths, flatpak)}


def _firewall() -> Firewall:
    return Firewall()


def _account() -> accounts.Account:
    return accounts.Account(accounts.name())


def _sudo_failed(what: str, error: accounts.SudoError, who: accounts.Account) -> None:
    """Say that ``what`` failed through sudo, why sudo took no password when that was it, and the commands to run."""
    advice = f" {who.advice()}" if accounts.refused(str(error)) else ""
    ui.warn(f"Could not {what} ({error}).{advice} To do it yourself, run:")
    for command in error.commands:
        ui.info(f"  {command}")


def _as_root(who: accounts.Account, question: str, otherwise: str, what: str, change: Callable[[], None], again: str,
             todo: List[str]) -> bool:
    """Make ``change`` through sudo once the user agrees, saying ``otherwise``, and that the command ``again`` offers it once more, when it
    cannot or may not be made, and where it cannot, also in ``todo``; return whether it was."""
    blocked = who.blocker()
    asks = "" if who.password() == "NP" else f" sudo asks for the password of your account, {who.user}"
    if blocked:
        todo.append(f"{otherwise}: {blocked}. After that, run: {again}")
        ui.info(todo[-1])
    elif not ui.confirm(f"{question}?{asks}", default=True):
        ui.info(f"{otherwise}. To change that, run: {again}")
    else:
        try:
            with ui.paused():
                change()
            return True
        except accounts.SudoError as error:
            _sudo_failed(what, error, who)
            todo.append(f"{otherwise}. To try again, run: {again}")
    return False


def _describe_ports(ports: Sequence[str]) -> str:
    protocols: Dict[str, List[str]] = {}
    for port in ports:
        number, _, protocol = port.partition("/")
        protocols.setdefault(number, []).append(protocol.upper())
    return ", ".join(f"{number} ({' and '.join(names)})" for number, names in protocols.items())


def _open_ports(paths: Paths, record: Record, chosen: Sequence[App], options: str, todo: List[str]) -> None:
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
        if not _as_root(who, f"Open port {ports} in the firewall, so other devices can reach {app.client}",
                        f"Port {ports} stays closed, so other devices cannot reach {app.client}", f"open port {ports} for {app.client}",
                        lambda: wall.change("add", closed), f"{paths.command} install {app.id}{options}", todo):
            continue
        opened = record.opened_ports(app.id)
        for zone, found in closed.items():
            opened[zone] = sorted(set(opened.get(zone, [])) | set(found))
        record.set_opened_ports(app.id, opened)
        record.save()
        ui.ok(f"Opened port {ports} in the firewall for {app.client}")


def _sudo_for(what: str) -> None:
    """Say what the password is for that sudo may ask for next."""
    ui.info(f"sudo may ask for the password of your account, {_account().user}, to {what}")


def _close_ports(record: Record, chosen: Sequence[App]) -> None:
    """Close the firewall ports NonSteamApps opened for these apps."""
    for app in chosen:
        opened = record.opened_ports(app.id)
        if not opened:
            continue
        ports = _describe_ports(sorted({port for found in opened.values() for port in found}))
        _sudo_for(f"close port {ports}, which NonSteamApps opened for {app.client}")
        try:
            _firewall().change("remove", opened)
        except accounts.SudoError as error:
            _sudo_failed(f"close port {ports}, which NonSteamApps opened for {app.client}", error, _account())
        else:
            ui.ok(f"Closed port {ports}, which NonSteamApps opened for {app.client}")
            record.set_opened_ports(app.id, {})


def _polkit(policy: Path) -> polkit.Polkit:
    return polkit.Polkit(policy)


def _unlocking(paths: Paths, chosen: Sequence[App]) -> List[Tuple[App, polkit.Polkit]]:
    """The apps among ``chosen`` that need a polkit action to unlock, with it (see :attr:`apps.NativeHost.policy`)."""
    return [(app, _polkit(paths.program / "share" / app.native_host.policy)) for app in chosen if app.native_host and app.native_host.policy]


def _add_polkit_actions(paths: Paths, record: Record, chosen: Sequence[App], options: str, todo: List[str]) -> None:
    """Add the polkit action an app needs to unlock with the account's password, as Bitwarden's "Unlock with system
    authentication" does, and its extension in Helium through it, where the system lacks it (see :mod:`polkit`)."""
    who = _account()
    for app, action in _unlocking(paths, chosen):
        if action.present():
            continue
        if not _as_root(who, f"Add {app.client}'s polkit action, so that {app.client} and its extension in Helium can unlock with your password in "
                             f"Desktop Mode", f"Without its polkit action, {app.client} unlocks with its master password or PIN",
                        f"add {app.client}'s polkit action", action.install, f"{paths.command} install {app.id}{options}", todo):
            continue
        record.set_polkit_action(app.id, str(action.path))
        record.save()
        ui.ok(f"Added {app.client}'s polkit action, so that {app.client} can unlock with your password in Desktop Mode")


def _remove_polkit_actions(paths: Paths, record: Record, chosen: Sequence[App]) -> None:
    """Remove the polkit actions NonSteamApps added for these apps."""
    for app, action in _unlocking(paths, chosen):
        added = record.polkit_action(app.id)
        if not added:
            continue
        _sudo_for(f"remove {app.client}'s polkit action, which NonSteamApps added")
        try:
            action.remove(Path(added))
        except accounts.SudoError as error:
            _sudo_failed(f"remove {app.client}'s polkit action, which NonSteamApps added", error, _account())
        else:
            ui.ok(f"Removed {app.client}'s polkit action, which NonSteamApps added")
            record.set_polkit_action(app.id, "")


def _polkit_status(paths: Paths, record: Record) -> str:
    found = []
    for app, action in _unlocking(paths, [app for app in apps.APPS if app.id in record.apps]):
        state = "present" if action.present() else f"missing; to add it, run: {paths.command} install {app.id}"
        found.append(f"{app.client}'s {polkit.action_id(action.policy)} {state}")
    return "; ".join(found) or "none needed"


def _firewall_status(paths: Paths, record: Record) -> str:
    wall = _firewall()
    if not wall.running():
        return "not running"
    found = []
    for app in apps.APPS:
        if app.ports and app.id in record.apps:
            closed = wall.closed(app.ports)
            state = "open" if not closed else f"closed in {', '.join(closed)}; to open it, run: {paths.command} install {app.id}"
            found.append(f"{app.client}'s port {_describe_ports(app.ports)} {state}")
    return "; ".join(["firewalld running", *found])


def _is_steamos() -> bool:
    release = device.release()
    return "steamos" in f"{release.get('ID', '')} {release.get('ID_LIKE', '')}".split()


def _account_label(account: int, names: Dict[int, str]) -> str:
    name = names.get(account)
    return f"Steam account {name} ({account})" if name else f"Steam account {account}"


def _it(chosen: Sequence[object], one: str = "it", more: str = "them") -> str:
    return one if len(chosen) == 1 else more


def _apps_counted(found: Sequence[Union[App, steam.ShortcutResult]]) -> str:
    """The apps' names where there are up to three, else how many they are."""
    return _joined([app.name for app in found]) if len(found) <= 3 else f"{len(found)} apps"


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


def _former_exes(files: Mapping[int, steam.ShortcutsFile], paths: Paths, app: App) -> Dict[str, str]:
    """The links of NonSteamApps other than this device's own that shortcuts of the app run, each with its tag (see :meth:`Paths.link_tag`)."""
    own = str(paths.app_link(app.id))
    exes = {shortcuts.entry_exe(entry) for shortcuts in files.values() for entry in shortcuts.entries()}
    found = {exe: paths.link_tag(exe, app.id) for exe in sorted(exes) if os.path.normpath(os.path.expanduser(exe)) != own}
    return {exe: tag for exe, tag in found.items() if tag is not None}


def _exes(files: Mapping[int, steam.ShortcutsFile], paths: Paths, app: App) -> List[str]:
    """What the app's shortcuts run: its link on this device, and those from before (see :func:`_former_exes`)."""
    return [str(paths.app_link(app.id)), *_former_exes(files, paths, app)]


def _shortcuts(files: Mapping[int, steam.ShortcutsFile], paths: Paths, app: App) -> List[steam.ShortcutResult]:
    return [result for exe in _exes(files, paths, app) for result in steam.shortcut_status(files, exe)]


def _layout_names(result: steam.ShortcutResult) -> List[str]:
    """What Steam looks up the shortcut's controller layout by: its name and, on a Steam Frame, a number (see :func:`steam.cut_appid`)."""
    number = steam.cut_appid(result.appid)
    return [result.name] if number is None else [result.name, str(number)]


Work = Tuple[App, steam.ShortcutSpec, Dict[str, Path]]


def _studio(paths: Paths) -> artwork.Studio:
    """Where the artwork drawn around the apps' own icons is kept, and the Helium that draws it (see :mod:`artwork`)."""
    return artwork.Studio(paths.state / "artwork", paths.program / "share" / "artwork", lambda: artwork.Browser(_runtime(paths).executable))


def _own_icons(paths: Paths) -> bool:
    return config.enabled(config.read_settings(paths.settings).get(APP_ICONS), default=True)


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
        found = artwork.flatpak_icon(app.flatpak, installations(paths.home), app.icon) if app.flatpak else None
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
    without: List[App] = []
    with _studio(paths) as studio:
        for app in chosen:
            source = _icon_source(paths, app)
            if source is None:
                without.append(app)
                continue
            try:
                if studio.make(app.id, app.name, source, refresh=refresh, official=_official_art(paths, app, installed)) == "made":
                    made.append(app)
            except artwork.BrowserError as exc:
                ui.warn(f"Helium could not draw artwork around the apps' own icons, so the rest keep what they had: {exc}")
                break
            except (artwork.ArtworkError, OSError) as exc:
                kept = "the artwork drawn before" if studio.files(app.id) else "NonSteamApps' artwork"
                ui.info(f"{app.name} keeps {kept}: {ui.reason(exc)}")
    if made:
        ui.ok(f"Drew Steam artwork for {_apps_counted(made)} around {_it(made, 'its', "each app's")} own icon")
    if without:
        ui.info(f"{_names(without)} {_it(without, 'keeps', 'keep')} NonSteamApps' artwork, as no icon of {_it(without, 'its', 'their')} own was found")


def _artwork(paths: Paths, app: App) -> Dict[str, Path]:
    """The artwork Steam gets for the app: drawn around its own icon where that was done, otherwise NonSteamApps' own."""
    shipped = steam.collect_artwork(paths.artwork(app.id))
    return {**shipped, **_studio(paths).files(app.id)} if _own_icons(paths) else shipped


def _library_changes(root: Path, files: Mapping[int, steam.ShortcutsFile], work: Sequence[Work], found: Dict[str, Dict[str, str]],
                     native: Mapping[str, bool], record: steam.ArtworkRecord) -> bool:
    """Whether refreshing the shortcuts already there, keeping what the user changed, would change Steam's own files.

    A Steam Play tool forced on one of them counts: none of the apps runs under one (see :mod:`compat`).
    """
    appids = []
    wanted: Dict[int, Dict[str, Dict[str, str]]] = {}
    sizes: Dict[int, Dict[int, bool]] = {}
    for app, spec, art in work:
        for result in steam.add_shortcut(files, spec, art, overwrite=False, record=record, create=False, dry_run=True):
            wanted.setdefault(result.account, {}).update(dict.fromkeys(_layout_names(result), found.get(app.controller, {})))
            sizes.setdefault(result.account, {})[result.appid] = native[app.id]
            appids.append(result.appid)
    return (any(shortcuts.changed for shortcuts in files.values())
            or any(controllers.assign(root, account, titles, dry_run=True) for account, titles in wanted.items())
            or bool(compat.forced(root, appids))
            or any(resolution.assign(root, account, shortcuts, dry_run=True) for account, shortcuts in sizes.items()))


def steam_add(paths: Paths, chosen: Sequence[App], user: str = "all", restart: bool = True, overwrite: bool = True,
              flatpak: Optional[Flatpak] = None, drawn: bool = False, agreed: Optional[bool] = None) -> None:
    """Add the apps to the Steam library of each account ``user`` selects, with ``flatpak`` telling which version of each
    Flathub app is installed, for the artwork its project publishes with it, unless their artwork was ``drawn`` just before.

    With ``overwrite``, as install and ``steam add`` do, each shortcut, its artwork and its controller layout
    become NonSteamApps' again and the apps join the collection. Without it, as update does, only shortcuts
    already there are refreshed and what the user changed stays; Steam is closed only when its own files must
    change. Either way, the shortcuts keep Steam's overlay off, no Steam Play tool stays forced on them, and a
    resolution chosen in Steam stays (see :mod:`resolution`). The artwork, by far the most to write, goes last: over
    SSH in Game Mode, the next Steam starts meanwhile, and what it has read by then it writes back.
    """
    root = steam.find_steam_root()
    if root is None:
        raise ui.Abort(f"Steam was not found, so the apps are not in its library yet. Sign in to Steam once, then run: {paths.command} steam add")
    accounts = steam.select_accounts(root, user)
    if not accounts:
        raise ui.Abort(f"No Steam account was found, so the apps are in no library yet. Sign in to Steam once, then run: {paths.command} steam add")
    names = steam.account_names(root)
    if not drawn:
        _draw_artwork(paths, chosen, refresh=overwrite, flatpak=flatpak)
    record = steam.ArtworkRecord(paths.artwork_record)
    found_layouts, _ = layouts.install(root, layouts.used_by(app.controller for app in chosen))
    work: List[Work] = [
        (app, _spec(paths, app), _artwork(paths, app)) for app in chosen
    ]
    native = {app.id: resolution.applies(config.read_settings(paths.settings).get(resolution.SETTING), app) for app in chosen}
    files = steam.open_shortcuts(root, accounts)
    moving = any(_former_exes(files, paths, app) for app in chosen)
    if not overwrite and not moving and not _library_changes(root, files, work, found_layouts, native, record):
        for app, spec, art in work:
            steam.add_shortcut(files, spec, art, app.logo_size, overwrite=False, record=record, create=False)
        record.save()
        ui.ok("The Steam library is up to date")
        return
    ui.log(f"Adding {_apps_counted(chosen)} to your Steam library" if overwrite else f"Refreshing {_apps_counted(chosen)} in your Steam library")
    added: Dict[int, List[int]] = {}
    moved: Dict[int, Dict[int, int]] = {}
    former: Dict[int, Dict[str, List[int]]] = {}
    owners: Dict[int, App] = {}
    freed: Dict[int, str] = {}
    waiting: List[str] = []
    resized: Set[str] = set()
    unsized: List[str] = []
    name = _collection_name(paths)
    ident = _collection_id()
    wanted: Dict[int, Dict[str, Dict[str, str]]] = {}
    sizes: Dict[int, Dict[int, bool]] = {}
    results: List[steam.ShortcutResult] = []
    retry = ("steam add" if overwrite else "steam refresh") + _apart(paths, chosen) + (f" --user {user}" if user != "all" else "")
    with steamclient.closed(f"{paths.command} {retry}", restart, agreed):
        files = steam.open_shortcuts(root, accounts)
        for app, spec, art in work:
            old = _former_exes(files, paths, app)
            for exe, tag in old.items():
                for result in steam.shortcut_status(files, exe):
                    former.setdefault(result.account, {}).setdefault(tag, []).append(result.appid)
            for account, before, after in steam.move_shortcut(files, list(old), spec, record):
                moved.setdefault(account, {})[before] = after
            for result in steam.add_shortcut(files, spec, art, overwrite=overwrite, record=record, create=overwrite, dry_run=True):
                results.append(result)
                added.setdefault(result.account, []).append(result.appid)
                owners[result.appid] = app
                wanted.setdefault(result.account, {}).update(dict.fromkeys(_layout_names(result), found_layouts.get(app.controller, {})))
                sizes.setdefault(result.account, {})[result.appid] = native[app.id]
        for account, shortcuts in files.items():
            shortcuts.save()
            controllers.assign(root, account, wanted.get(account, {}), force=overwrite)
            changed = resolution.assign(root, account, sizes.get(account, {}), there=shortcuts.appids(), moved=moved.get(account, {}))
            resized.update(owners[appid].id for appid in changed or ())
            if changed is None and any(sizes.get(account, {}).values()):
                unsized.append(names.get(account) or str(account))
        for account in files:
            created = [result for result in results if result.account == account and result.created]
            changed = [result for result in results if result.account == account and not result.created and (overwrite or result.changed)]
            counts = [f"added {_apps_counted(created)}"] if created else []
            if changed:
                counts.append(f"set {_apps_counted(changed)} up again" if overwrite else f"updated {_apps_counted(changed)}")
            if counts:
                ui.ok(f"{_account_label(account, names)}: {' and '.join(counts)}")
        for account in sorted(set(added) | set(former) if overwrite else set(former)):
            path = collection.storage_file(root, account)
            if path is None:
                waiting.append(names.get(account, str(account)))
                continue
            for tag, appids in former.get(account, {}).items():
                if not tag:
                    collection.delete(path, collection.SHARED_ID)
                elif name and collection.called(path, collection.collection_id(tag)) == _collection_label(name):
                    collection.update(path, collection.collection_id(tag), _collection_label(name), remove=appids)
            if name:
                collection.update(path, ident, _collection_label(name), add=added.get(account, []) if overwrite else moved.get(account, {}).values())
            else:
                collection.delete(path, ident)
        freed = compat.clear(root, owners, [appid for tags in former.values() for appids in tags.values() for appid in appids])
        for app, spec, art in work:
            steam.add_shortcut(files, spec, art, app.logo_size, overwrite=overwrite, record=record, create=False)
        record.save()
    for appid, tool in sorted(freed.items()):
        ui.ok(f"{owners[appid].name} no longer forces the Steam Play tool {tool}: like every NonSteamApps app, it runs natively")
    for given, at in ((True, "now runs {} at its full resolution"), (False, "again runs {} at the resolution Steam chooses")):
        those = [app for app in chosen if app.id in resized and native[app.id] == given]
        if those:
            ui.ok(f"On a TV, Game Mode {at.format(_apps_counted(those))}")
    if unsized:
        ui.info(f"Steam's settings for {_joined(unsized)} could not be changed, so there, an app's full resolution on a TV takes "
                f"{RESOLUTION_HINT}")
    for account, tags in sorted(former.items()):
        count = sum(map(len, tags.values())) - len(moved.get(account, {}))
        if count:
            ui.ok(f"{_account_label(account, names)}: removed {count} duplicate shortcut{'' if count == 1 else 's'}, left from before this "
                  f"{device.current().name}'s own")
    if moved:
        ui.ok(f"Gave this {device.current().name}'s shortcuts app IDs of their own, so that Steam plays them here rather than offering to "
              f"stream them from another device of the account")
    if not overwrite:
        return
    if name and len(waiting) < len(added):
        ui.ok(f'Put {_apps_counted(chosen)} in the "{_collection_label(name)}" collection')
    if name and waiting:
        ui.info(f"Steam's collections for {_joined(waiting)} are not there yet, or cannot be read; open Steam with "
                f"{_it(waiting, 'that account', 'each of these accounts')} once, then run: {paths.command} steam add")
    without = [app for app in chosen if app.controller and not found_layouts.get(app.controller)]
    if any(found_layouts.values()):
        ui.ok("Gave each app its controller layout" + (f", apart from {_names(without)}" if without else ""))
    if without:
        ui.info(f"No controller layout could be made for {_names(without)}; pick one for {_it(without)} in Steam")


def _steam_failed(paths: Paths, what: str, exc: BaseException) -> str:
    """What to say where the library's step ended with ``exc``: its own words, or else ``what`` failed, why, and the command that says more."""
    return str(exc) if isinstance(exc, ui.Abort) else f"{what}: {ui.reason(exc)}. To see what is wrong, run: {paths.command} doctor"


def _libraries(root: Path, accounts: Iterable[int]) -> Tuple[Dict[int, steam.ShortcutsFile], Dict[int, Exception]]:
    """The shortcuts of each of ``accounts``, and why not for those whose list cannot be read."""
    files: Dict[int, steam.ShortcutsFile] = {}
    unread: Dict[int, Exception] = {}
    for account in accounts:
        try:
            files.update(steam.open_shortcuts(root, [account]))
        except (steam.SteamError, OSError) as exc:
            unread[account] = exc
    return files, unread


def _in_library(paths: Paths, chosen: Sequence[App]) -> List[App]:
    """The apps of ``chosen`` with a shortcut in the library of a Steam account."""
    root = steam.find_steam_root()
    files = _libraries(root, steam.account_ids(root))[0] if root else {}
    return [app for app in chosen if _shortcuts(files, paths, app)]


def steam_remove(paths: Paths, chosen: Sequence[App], user: str = "all", restart: bool = True, retry: str = "") -> None:
    """Take the apps out of the Steam library of each account ``user`` selects, but for one whose list cannot be read. Their shortcuts
    go last, so that running this again finishes a removal cut short, and whatever else fails. ``retry`` is the command to suggest
    where Steam stays open, by default the one that does just this."""
    root = steam.find_steam_root()
    if root is None:
        return
    accounts = steam.select_accounts(root, user)
    names = steam.account_names(root)
    files, unread = _libraries(root, accounts)
    for account, exc in unread.items():
        ui.warn(f"{_account_label(account, names)}: its library cannot be read, so it stays as it is: {ui.reason(exc)}")
    present = [app for app in chosen if _shortcuts(files, paths, app)]
    if not present:
        return
    name = _collection_name(paths) or DEFAULT_COLLECTION
    with steamclient.closed(retry or f"{paths.command} steam remove{_apart(paths, chosen)}" + (f" --user {user}" if user != "all" else ""), restart):
        files = steam.open_shortcuts(root, files)
        removed = [(app, result) for app in present for exe in _exes(files, paths, app) for result in steam.remove_shortcut(files, exe)]
        try:
            for account in files:
                mine = [(app, result) for app, result in removed if result.account == account]
                path = collection.storage_file(root, account)
                if path is not None:
                    for ident, label in ((_collection_id(), _collection_label(name)), (collection.SHARED_ID, name)):
                        collection.update(path, ident, label, remove=[result.appid for _, result in mine])
                controllers.release(root, account, [title for app, result in mine if app.controller for title in _layout_names(result)])
                resolution.assign(root, account, {}, there=files[account].appids())
            everyone = {**_libraries(root, steam.account_ids(root))[0], **files}
            gone = [app for app in present if not _shortcuts(everyone, paths, app)]
            compat.clear(root, gone=[result.appid for app, result in removed if app in gone])
            for layout in layouts.used_by(app.controller for app in present):
                users = [app for app in apps.APPS if app.controller == layout.title]
                if not any(_shortcuts(everyone, paths, app) for app in users):
                    layouts.remove(root, layout)
        finally:
            for account, shortcuts in files.items():
                shortcuts.save()
                for result in [result for _, result in removed if result.account == account]:
                    steam.remove_artwork(shortcuts.grid, result.appid)
                    ui.ok(_report(result, "removed", names))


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
        ui.info(f"{names} {'needs' if one else 'need'} Widevine, whose terms Helium asks you to accept first. To accept them, "
                f"open Konsole and run: {paths.command} update")
        return
    accepted = ui.confirm(f"{names} {'plays' if one else 'play'} protected video through Google's Widevine, which Helium downloads "
                          f"and uses only once you accept its terms. Accept them, for {'its' if one else 'these apps\''} own "
                          f"site{'' if one else 's'}?", default=False)
    paths.state.mkdir(parents=True, exist_ok=True)
    atomic_write_json(paths.state / WIDEVINE_RECORD, {"accepted": accepted})
    if accepted:
        ui.ok(f"Widevine's terms accepted: {names} {'plays' if one else 'play'} protected video")
    else:
        ui.info(f"{names} will not play protected video")


def _streaming(record: Record) -> List[App]:
    """The apps in use that play protected video through Widevine."""
    return [app for app in _managed(record) if app.browser and app.browser.drm]


def _widevine_status(paths: Paths, playing: Sequence[App]) -> str:
    answer = _widevine_answer(paths)
    if answer:
        return "terms accepted, so the streaming apps play protected video"
    state = "declined" if answer is False else "not yet accepted"
    return f"terms {state}, so the streaming apps play no protected video; to accept them, run: {paths.command} install {_ids(playing)}"


def _install_engine(paths: Paths, engine: Engine, source: Optional[str], verify: bool) -> None:
    """Install ``engine`` from the archive ``source``, or for Eden-NX2 build the commit ``source``, or else its newest build unless it has one."""
    current = engine.current()
    if current and (not source or engine.label == nx2.NAME and source == current.commit):
        ui.ok(f"{engine.label} {engine.describe(current)} is installed; "
              + ("its own launcher updates it" if engine.updates_itself else f"for a newer build, run: {paths.command} update"))
        return
    if engine.label == nx2.NAME:
        ui.log(f"Building {nx2.NAME} from its source, " + (f"commit {source}" if source else f"the {nx2.BRANCH} branch") + f" of {nx2.REPOSITORY}")
        build = engine.build(source or engine.latest())
    else:
        ui.log(f"Installing {engine.label} from {source or engine.origin}")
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
    elif app.in_profiles:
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
        record.claim_flatpak(app.id)
        record.save()
        try:
            flatpak.install(app.ref)
        except BaseException:
            if not flatpak.present(app.flatpak, paths.home):
                record.forget_flatpak(app.id)
                record.save()
            raise
        record.add(app.id, installed_flatpak=True)
        ui.ok(f"Installed {app.client}")
    _link(paths, app)


def _where(found: Installed) -> str:
    """Which of Flatpak's installations holds an app, in words: ``user`` is Flatpak's name for the per-user one, which says
    nothing of who installed the app."""
    return {"user": "per-user Flatpak", "system": "system-wide Flatpak"}.get(found.installation, f"Flatpak installation {found.installation}")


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


def _delete(path: Path) -> None:
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path)
    else:
        path.unlink()


def _purge(paths: Paths, app: App, remaining: Sequence[App] = ()) -> None:
    """Delete the app's data for every Steam account, but not Helium profiles it shares with an app in ``remaining``."""
    if app.in_profiles:
        folders = [folder for folder in dict.fromkeys((paths.profiles / app.profiles_name, paths.profiles / app.id)) if folder.is_dir()]
        sharing = [other for other in apps.sharing_profiles(app) if other in remaining]
        if sharing and paths.profiles / app.profiles_name in folders:
            folders.remove(paths.profiles / app.profiles_name)
            ui.info(f"{app.name}'s sign-ins stay, as {_names(sharing)} {'shares' if len(sharing) == 1 else 'share'} them")
    else:
        folders = app.profile.existing(app.home(paths.home)) if app.profile else []
        if app.callbacks and (paths.profiles / app.id).is_dir():
            folders.append(paths.profiles / app.id)
        if not app.profile and app.home(paths.home).is_dir():
            ui.info(f"The data of {app.name} stays in {app.home(paths.home)}, as every Steam account shares it")
    kind = "file" if folders and all(folder.is_file() for folder in folders) else "folder"
    for folder in folders:
        _delete(folder)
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


def _summary(paths: Paths, managed: Sequence[App], new: Sequence[App], separate: bool, args, added: bool, todo: Sequence[str]) -> None:
    """Say what the apps that are new need, where the apps are and how they are set up, and last, where it stays on the screen, what is
    left to do."""
    notes = [app for app in new if app.notice]
    if notes:
        ui.log("Before you use the apps")
        for app in notes:
            ui.info(app.notice)
    ui.log("Installed, with something left to do" if todo else "Done")
    row = lambda label, text: ui.info(f"{label + ':':<11}{text}", hang=11)
    names = _names(managed) if len(managed) <= 5 else str(len(managed))
    row("Apps", names + (", in Steam ▸ Library ▸ Non-Steam" if added else "" if args.steam else ", not added to Steam, as --no-steam asks"))
    row("Sign-ins", "separate for each Steam account" if separate else "shared by all Steam accounts")
    playing = [app for app in managed if app.browser and app.browser.drm]
    if playing and not _widevine_answer(paths):
        row("Films", f"none in {_names(playing)} until you accept Widevine's terms. To do so, run: "
                     f"{paths.command} install {_ids(playing)}{args.options}")
    elif playing and not any(_runtime(paths).widevine.glob("*/manifest.json")):
        row("Films", "if the first one does not play, close the app after a minute and open it again, as Helium downloads Widevine meanwhile")
    row("Updates", ("every week by themselves. To update at once" if timer.on(paths) else "by hand only. To update")
        + f", run: {paths.command} update")
    row("Settings", str(paths.settings))
    for line in todo:
        ui.warn(line)


@contextlib.contextmanager
def _to_go_on(command: Callable[[], str]) -> Iterator[None]:
    """Where Ctrl+C stops the block, say which ``command`` goes on from there."""
    try:
        yield
    except KeyboardInterrupt:
        ui.log(f"Stopped. To go on, run: {command()}")
        raise


def _warn_of_settings(paths: Paths) -> None:
    """Say which settings cannot be understood, and what applies in their place."""
    for line in config.misread(config.read_settings(paths.settings), apps.ids()):
        ui.warn(f"{line} To change it, edit: {paths.settings}")


def _ask_first(args, paths: Paths, record: Record, chosen: Sequence[App], built: Sequence[App], todo: List[str]) -> Optional[bool]:
    """Settle, before the downloads, all that an install asks or needs a password for, so that it then runs to its end by itself, with what
    is left of it in ``todo``; return whether Steam may close at the end, or ``None`` where that was not asked."""
    if any(app.browser for app in chosen):
        _ask_widevine(paths, chosen, install=True)
    _open_ports(paths, record, chosen, args.options, todo)
    _add_polkit_actions(paths, record, chosen, args.options, todo)
    when = f"once the apps are installed, and again once {_names(built)} is built," if built else "at the end"
    agreed = steamclient.may_close(when) if args.steam and steam.find_steam_root() else None
    if ui.interactive():
        ui.info("No more questions: the install now runs to its end by itself")
    return agreed


def cmd_install(args, paths: Paths, flatpak: Flatpak) -> int:
    _refuse_root()
    root = steam.find_steam_root() if args.steam else None
    if root:
        steam.select_accounts(root, args.steam_user)
        steamclient.refuse_inside(" ".join([f"{paths.command} install", *map(shlex.quote, args.apps)]) + args.options)
    if not _is_steamos():
        ui.warn("this does not look like SteamOS; continuing anyway")
    record = Record.load(paths.record)
    selfupdate.remember(paths, os.environ)
    if _update_instead(args, record):
        if os.environ.get(selfupdate.SOURCE_VARIABLE):
            os.environ[selfupdate.UPDATED_FROM_VARIABLE] = __version__
        return cmd_update(argparse.Namespace(apps_only=False, yes=False, quiet=False, restart_steam=True, options=""), paths, flatpak)
    here = device.current()
    chosen = _choose(args.apps, paths.command) or _ask_each(record, here)
    if not chosen:
        ui.info(f"No app was installed or changed. To update the apps, run: {paths.command} update" if _managed(record) else
                f"No app was installed. To choose apps later, run: {paths.command} install")
        return 0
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
        raise ui.Abort(f"Flatpak is not installed, and NonSteamApps installs {_listing([a for a in chosen if a.flatpak])} with it. SteamOS includes it, "
                       "so a system update may put it back.")

    left = list(chosen)
    with _to_go_on(lambda: f"{paths.command} install {_ids(left)}{args.options}"), awake.awake("Installing apps"):
        return _install(args, paths, flatpak, record, chosen, left)


def _update_instead(args, record: Record) -> bool:
    """Whether someone who has apps already, and named neither an app nor an option, wants those updated and kept as they are, rather than
    to be asked about each app. The installer's own copy of NonSteamApps then counts as the new version."""
    managed = _managed(record)
    if args.apps or args.options or not managed or not ui.interactive():
        return False
    found = _names(managed) if len(managed) <= 3 else f"{len(managed)} apps"
    return ui.confirm(f"NonSteamApps is installed already, with {found}. Update {_it(managed)}, and keep how {_it(managed, 'it is', 'they are')} set up? "
                      "Answer no to choose apps to add or to set up again.", default=True)


def _install(args, paths: Paths, flatpak: Flatpak, record: Record, chosen: List[App], left: List[App]) -> int:
    """Install ``chosen``, or set them up again, keeping in ``left`` what is still to do; where one fails, the others go on, and the
    summary says how to try it again. What has to be built comes last, once the others are in Steam."""
    ui.log(f"Installing NonSteamApps {__version__} into {paths.program}, for this {device.current().name}")
    paths.state.mkdir(parents=True, exist_ok=True)
    message = config.install_defaults(paths.program / "share" / "config" / config.SETTINGS_FILE, paths.settings)
    if message:
        ui.info(message)
    todo = _add_command(paths)
    separate = config.enabled(config.read_settings(paths.settings).get(PER_ACCOUNT), default=True)
    new = [app for app in chosen if app.id not in record.apps]
    again = lambda wanted: f"{paths.command} install {_ids(wanted)}{args.options}"

    left_out: List[App] = []

    def attempt(name: str, needing: Sequence[App], install: Callable[[], None]) -> bool:
        """Run ``install``, without which the apps in ``needing`` cannot run; where it fails, go on without them."""
        nonlocal chosen
        ui.step(name)
        try:
            install()
        except (FlatpakError, BuildError, OSError) as exc:
            chosen = [app for app in chosen if app not in needing]
            left_out.extend(needing)
            gone = "it is" if [app.name for app in needing] == [name] else f"{_names(needing)} {'is' if len(needing) == 1 else 'are'}"
            ui.warn(f"{name} was not installed, so {gone} left out: {ui.reason(exc)}")
            if not chosen:
                raise ui.Abort(f"No app was installed. To try again, run: {again(left_out)}") from exc
            return False
        return True

    sources = {"helium": args.helium_archive, "kytyps5": args.kytyps5_archive, "lichii": args.lichii_archive,
               "recompia": args.recompia_archive, "longshot": args.longshot_archive, "edennx2": args.eden_nx2_commit}
    engines = [(engine, sources[name], users) for name, engine in _engines(paths, flatpak).items()
               if (users := [app for app in chosen if app.engine == name])]
    last, added = args.steam and steamclient.hands_over(), False
    built = [app for engine, source, users in engines for app in users if app.from_source and (source or not engine.current())]
    if last or len(built) == len(chosen):
        built = []
    agreed = _ask_first(args, paths, record, chosen, built, todo)
    last = last and agreed is not False
    twice = bool(built) and args.steam and agreed is not False

    def add(batch: Sequence[App]) -> None:
        """Install the programs of ``batch``, and each of its apps."""
        for engine, source, users in engines:
            if users[0] in batch and not attempt(engine.label, users, lambda: _install_engine(paths, engine, source, not args.skip_verify)):
                ui.skip(len(users))
        installed = flatpak.installed() if any(app.flatpak for app in batch) else {}
        for app in [app for app in batch if app in chosen]:
            if attempt(app.name, [app], lambda: _install_app(paths, flatpak, record, app, installed.get(app.flatpak))):
                record.save()
                _set_up(paths, flatpak, app, separate)

    def into_steam(batch: Sequence[App]) -> str:
        """Add ``batch`` to Steam, or where this window ends with Steam, only draw its artwork; return why not, where that failed."""
        ui.step("Steam library")
        try:
            if last:
                _draw_artwork(paths, batch, refresh=True, flatpak=flatpak)
            else:
                steam_add(paths, batch, args.steam_user, args.restart_steam, flatpak=flatpak, agreed=agreed)
        except (ui.Abort, steam.SteamError, OSError) as exc:
            return _steam_failed(paths, "The apps could not be fully added to Steam", exc)
        return ""

    with ui.progress(len(engines) + len(chosen) + 1 + bool(args.steam) + twice):
        add([app for app in chosen if app not in built])
        ui.step(("TV remote, " if device.current().tv else "") + "Desktop Mode and updates")
        for line in _link_hosts(paths, record):
            ui.ok(line)
        todo += _set_up_around(paths, timer.install if args.auto_update else timer.remove, force=True)
        if built:
            ready = [app for app in chosen if app not in built]
            if twice and ready:
                added = not into_steam(ready)
            left[:] = left_out + (built if added else chosen)
            there = f"{_apps_counted(ready)} {'is' if len(ready) == 1 else 'are'} ready in Steam; " if added else ""
            ui.log(f"{there}{_names(built)} is built last, which can take an hour")
            ui.info(f"Keep Konsole open until it is done. To build it later instead, press Ctrl+C, then run: {again(left)}")
            add(built)
        managed = _managed(record)
        if left_out:
            todo.append(f"{_names(left_out)} {'was' if len(left_out) == 1 else 'were'} left out. To try again, run: {again(left_out)}")
        waiting = [app for app in chosen if app in built] if added else chosen
        if args.steam and waiting:
            problem = into_steam(waiting)
            added = not problem
            todo += [problem] if problem else []
    _summary(paths, managed, [app for app in new if app in managed], separate, args, added, todo)
    _warn_of_settings(paths)
    if last:
        with contextlib.suppress(steamclient.HandedOver):
            steam_add(paths, chosen, args.steam_user, flatpak=flatpak, drawn=True, agreed=agreed)
    return EXIT_ERROR if todo else 0


def _set_up(paths: Paths, flatpak: Flatpak, app: App, separate: bool) -> None:
    """Put NonSteamApps' TV settings back in the data the app already has, and add it to Desktop Mode where it belongs there."""
    try:
        reset = _reset(paths, app, separate, _installed_version(flatpak, app) if any(map(apps.wants_version, app.settings)) else "")
    except OSError as exc:
        ui.warn(f"{app.name}'s TV settings could not be put back: {ui.reason(exc)}")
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
        return f"Install {_listing([app])}? {app.summary}." + (" The build can take an hour." if app.from_source else "")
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
    and data, and no leaves it as it is. Enter answers yes, or no for an optional app not in use, which ``--yes`` leaves
    out (see :attr:`App.optional`). An app with no build for the device's processor is named and
    not offered (see :meth:`App.runs_on`), and on a Steam Deck neither is one that needs more than it has, unless it is
    installed (see :attr:`App.needs`).
    """
    offered = [app for app in apps.APPS if app.runs_on(here) and (app.id in record.apps or not (here.steam_deck and app.needs))]
    questions = apps.asked_together(offered)
    extra = [app for app in offered if app.optional and app.id not in record.apps]
    ui.info(f"NonSteamApps asks {len(questions)} questions about its apps for this {here.name}; Enter answers yes"
            + (f", but no for {_names(extra)}" if extra else ""))
    foreign = [app for app in apps.APPS if not app.runs_on(here)]
    if foreign:
        ui.info(f"Not offered: {_no_build(foreign, here)}")
    chosen: List[App] = []
    for group, members in questions:
        wanted = not members[0].optional or members[0].id in record.apps
        if (wanted or not ui.assume_yes) and ui.confirm(_question(record, group, members), default=wanted):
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
            chosen.extend(member for member in members if ui.confirm(f"Remove {member.name}?", default=False))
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
        chosen = _choose(args.apps, paths.command)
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
                 restart: bool, retry: str = "", everything: bool = False) -> int:
    """Remove ``chosen`` from Steam and, unless ``keep_app``, uninstall those NonSteamApps installed, with what nothing else uses.
    ``retry`` is the command that would do all of this again, by default ``remove``. With ``everything``, the shortcuts of apps not
    installed, and what NonSteamApps changed in the system for apps removed earlier, go too."""
    options = "".join([" --purge" if purge else "", " --keep-app" if keep_app else ""])
    changed = apps.APPS if everything else chosen
    if not keep_app and steamclient.hands_over():
        _close_ports(record, changed)
        _remove_polkit_actions(paths, record, changed)
        record.save()
    steam_remove(paths, changed, "all", restart, retry or f"{paths.command} remove {_ids(chosen)}{options}")
    remaining = [app for app in _managed(record) if app not in chosen]
    for app in chosen:
        for link in (paths.shared_app_link(app.id), *paths.shared_app_link(app.id).parent.glob(f"*/{app.id}")):
            link.unlink(missing_ok=True)
        _remove_from_desktop(paths, app)
        _studio(paths).forget(app.id)
        if purge:
            _purge(paths, app, remaining)
    if not keep_app:
        _close_ports(record, changed)
        _remove_polkit_actions(paths, record, changed)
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
        if keep_app or name in left or not engine.present():
            continue
        if name == "kytyps5":
            _unlink_kyty_homes(paths)
        engine.remove()
        data = paths.profiles / name
        if engine.updates_itself and data.is_dir() and not any(data.iterdir()):
            data.rmdir()
        kept = f"what it keeps, such as its saves, stays in {data} ({_size(data)})" if engine.updates_itself else f"each Steam account's data stays in {data}"
        ui.ok(f"Removed {engine.label}'s builds" + (f"; {kept}" if data.is_dir() else ""))
    if chosen:
        ui.ok(f"Removed {_listing(chosen)} from Steam")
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
        ui.warn(f"could not refresh {app.name}'s entry in Desktop Mode's applications menu: {ui.reason(exc)}")


def _add_to_desktop(paths: Paths, app: App) -> None:
    """Add the app to Desktop Mode's applications menu and pin it to Plasma's taskbar (see :mod:`desktop`)."""
    entry = paths.desktop_entry(app.id)
    text = _desktop_text(paths, app, entry)
    try:
        desktop.write_entry(entry, text)
    except OSError as exc:
        ui.warn(f"could not add {app.name} to Desktop Mode's applications menu: {ui.reason(exc)}")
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


def _set_up_around(paths: Paths, timed: Callable[[Paths], None], force: bool) -> List[str]:
    """Set up what no app needs to run, the TV's remote, Konsole's place on the taskbar and, with ``timed``, the weekly update; return what
    to say of each that failed, as Steam's library comes after them."""
    failed: List[str] = []
    for what, change in (("The TV remote could not be set up", lambda: _remote_only(paths, force)),
                         ("Konsole could not be pinned to Desktop Mode's taskbar", lambda: _pin_konsole(paths)),
                         ("The weekly update could not be set up", lambda: timed(paths))):
        try:
            change()
        except OSError as exc:
            failed.append(f"{what}: {ui.reason(exc)}")
    return failed


def _add_command(paths: Paths) -> List[str]:
    """Put ``nonsteamapps`` on the user's ``PATH``, once (see :mod:`onpath`); return what to say where that failed."""
    try:
        found = onpath.add_once(paths.launcher, paths.home, paths.command_record)
    except OSError as exc:
        return [f"The {config.NAME} command could not be added, so run NonSteamApps as {paths.launcher}: {ui.reason(exc)}"]
    if "link" in found or "bashrc" in found:
        ui.ok(f"Added the {config.NAME} command. To see what it does, open a new Konsole window and run: {config.NAME}")
    if "taken" in found:
        ui.info(f"{onpath.link_path(paths.home)} is not NonSteamApps', so it stays; run NonSteamApps as {paths.launcher}")
    return []


def _remove_command(paths: Paths) -> None:
    try:
        if onpath.remove(paths.launcher, paths.home):
            ui.ok(f"Took the {config.NAME} command off your PATH")
    except OSError as exc:
        ui.warn(f"The {config.NAME} command could not be taken off your PATH: {ui.reason(exc)}")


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
        raise OSError(f"this session has no service manager to run {remotekeys.UNIT}.service, so cecd types its keys itself")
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


def _restore_sound(paths: Paths) -> None:
    """Put back the formats HDMI outputs allowed before Jellyfin's sound needed more."""
    if hdmiaudio.restore(paths.state / hdmiaudio.RECORD):
        ui.ok("Put back the sound formats the HDMI output allowed before NonSteamApps set it up for Jellyfin")


def _update_program(args, paths: Paths) -> List[str]:
    """Replace NonSteamApps with the latest version from where it was installed, which then updates the apps.

    Returns only in the version that has just replaced the one before, or when no new version can be had, with what failed.
    """
    previous = os.environ.pop(selfupdate.UPDATED_FROM_VARIABLE, None)
    if previous is not None:
        ui.ok(f"Updated NonSteamApps from {previous} to {__version__}" if previous != __version__ else f"NonSteamApps {__version__} is up to date")
        return []
    source = selfupdate.source(paths)
    ui.log(f"Updating NonSteamApps from {source}")
    try:
        if not selfupdate.update(paths, source, os.environ):
            ui.ok(f"NonSteamApps {__version__} is up to date")
            return []
    except (selfupdate.UpdateError, OSError) as exc:
        ui.warn(f"NonSteamApps itself was not updated, so version {__version__} updates the apps: {ui.reason(exc)}")
        return [f"NonSteamApps was not updated: {ui.reason(exc)}"]
    os.environ[selfupdate.UPDATED_FROM_VARIABLE] = __version__
    argv = [str(paths.launcher), "update", *(["--yes"] if args.yes else []), *(["--quiet"] if args.quiet else [])]
    if not args.restart_steam:
        argv.append("--no-restart-steam")
    with ui.paused():
        sys.stdout.flush()
        sys.stderr.flush()
        os.execv(str(paths.launcher), argv)


def _update_apps(paths: Paths, flatpak: Flatpak, record: Record, managed: Sequence[App], manual: bool = True) -> List[str]:
    """Update the programs the apps run in, unless they wait for a ``manual`` update, then the apps NonSteamApps installed from
    Flathub; return what failed."""
    own_layouts = layouts.used_by(app.controller for app in managed)
    root = steam.find_steam_root() if own_layouts else None
    for title in layouts.install(root, own_layouts)[1] if root else []:
        ui.ok(f"Refreshed the {title} controller layout")
    failed: List[str] = []
    for engine in _engines_to_update(paths, flatpak, managed, manual):
        ui.step(engine.label)
        current = engine.current()
        try:
            build = engine.update(asked=manual)
        except (BuildError, OSError) as exc:
            ui.warn(f"{engine.label} was not updated, so the version installed stays: {ui.reason(exc)}")
            failed.append(f"{engine.label} was not updated: {ui.reason(exc)}")
        else:
            before = f" from {engine.describe(current)}" if current else ""
            ui.ok(f"Updated {engine.label}{before} to {engine.describe(build)}" if build else f"{engine.label} is up to date")
    flathub = _flathub_apps(managed)
    if flathub:
        ui.step("Flathub apps")
        try:
            _update_flathub(paths, flatpak, record, flathub)
        except FlatpakError as exc:
            ui.warn(f"The Flathub apps were not all updated: {exc}")
            failed.append(f"the Flathub apps were not all updated: {exc}")
    return failed


def _update_flathub(paths: Paths, flatpak: Flatpak, record: Record, flathub: Sequence[App]) -> None:
    """Update the apps of ``flathub`` that NonSteamApps installed itself, and say which are gone from Flatpak though in use."""
    installed = flatpak.listed()
    for app in flathub:
        if app.flatpak not in installed:
            ui.warn(f"{app.name}'s program, {app.client}, is no longer installed, so its shortcut opens nothing. To install it again, "
                    f"run: {paths.command} install {app.id}. To take it out of Steam, run: {paths.command} remove {app.id}")
    ours = [app for app in flathub if record.owns_flatpak(app.id) and getattr(installed.get(app.flatpak), "installation", "") == "user"]
    if not ours:
        ui.info("Discover updates the Flathub apps that are installed, as NonSteamApps installed none of them")
        return
    ui.log(f"Updating {_apps_counted(ours)} from Flathub")
    flatpak.update([app.flatpak for app in ours], quiet=ui.quiet)
    now = flatpak.installed()
    for app in ours:
        before, after = installed[app.flatpak].version, now[app.flatpak].version if app.flatpak in now else ""
        if after and after != before:
            ui.ok(f"Updated {app.client}" + (f" from {before}" if before else "") + f" to {after}")
    ui.ok("The Flathub apps are up to date")


def cmd_update(args, paths: Paths, flatpak: Flatpak) -> int:
    """Update NonSteamApps, unless ``--apps-only``, then the apps, keeping which apps are installed and how they are set up."""
    _refuse_root()
    if args.apps_only:
        return _update(args, paths, flatpak)
    with _to_go_on(lambda: f"{paths.command} update{args.options}"), awake.awake("Updating apps"):
        return _update(args, paths, flatpak)


def _update(args, paths: Paths, flatpak: Flatpak) -> int:
    record = Record.load(paths.record)
    managed = _managed(record)
    manual, complete = not args.apps_only, True
    failed: List[str] = []
    steps = manual + len(_engines_to_update(paths, flatpak, managed, manual)) + bool(_flathub_apps(managed)) + 2 * (manual and bool(managed))
    with ui.progress(steps):
        if manual:
            ui.step("NonSteamApps")
            failed += _update_program(args, paths)
            _ask_widevine(paths, managed, install=False)
        failed += _update_apps(paths, flatpak, record, managed, manual)
        if not managed:
            ui.info(f"No apps are installed yet; install some with: {paths.command} install")
        else:
            timer.note(paths, failed)
        if managed and manual:
            ui.step("Settings, TV remote and Desktop Mode" if device.current().tv else "Settings and Desktop Mode")
            message = config.install_defaults(paths.program / "share" / "config" / config.SETTINGS_FILE, paths.settings)
            if message:
                ui.info(message)
            around = _set_up_around(paths, timer.refresh, force=False)
            for line in around + _add_command(paths):
                ui.warn(line)
            failed += around
            for app in managed:
                _link(paths, app)
                if app.desktop:
                    _refresh_desktop(paths, app)
            for line in _link_hosts(paths, record):
                ui.ok(line)
            ui.step("Steam library")
            try:
                steam_add(paths, managed, "all", args.restart_steam, overwrite=False, flatpak=flatpak)
                there = _in_library(paths, managed)
                absent = [app for app in managed if app not in there]
                if absent:
                    ui.warn(f"{_apps_counted(absent)} {_it(absent, 'is', 'are')} installed, but in no Steam library. To add {_it(absent)}, "
                            f"run: {paths.command} steam add{_apart(paths, absent)}")
                for line in _empty_accounts(paths, managed):
                    ui.info(line)
            except steamclient.HandedOver:
                pass
            except (ui.Abort, steam.SteamError, OSError) as exc:
                ui.warn(_steam_failed(paths, "The Steam library was not fully updated", exc))
                complete = False
    if manual:
        _warn_of_settings(paths)
    if manual and failed:
        ui.warn(f"Not everything was updated. To try again, run: {paths.command} update")
    elif manual and complete and managed:
        ui.log("Everything is up to date")
    return EXIT_ERROR if failed or not complete else 0


def _empty_accounts(paths: Paths, managed: Sequence[App], files: Optional[Mapping[int, steam.ShortcutsFile]] = None) -> List[str]:
    """A line for each Steam account whose library has none of the apps while another's has some, as one that came after them."""
    root = steam.find_steam_root()
    if root is None:
        return []
    if files is None:
        files = steam.open_shortcuts(root, steam.account_ids(root))
    names = steam.account_names(root)
    holding = {result.account for app in managed for result in _shortcuts(files, paths, app)}
    return [f"{names.get(account) or account}'s Steam library has none of the apps. To add them, run: {paths.command} steam add --user {account}"
            for account in files if holding and account not in holding]


def _engines_to_update(paths: Paths, flatpak: Flatpak, managed: Sequence[App], manual: bool) -> List[Engine]:
    used = {app.engine for app in managed}
    return [engine for name, engine in _engines(paths, flatpak).items()
            if name in used and (manual and not engine.current() if engine.updates_itself else manual or engine.weekly)]


def _flathub_apps(managed: Sequence[App]) -> List[App]:
    return [app for app in managed if app.flatpak and not app.from_source]


def cmd_rollback(args, paths: Paths, flatpak: Flatpak) -> int:
    _refuse_root()
    engine = _engines(paths, flatpak)[args.app]
    version = engine.describe(engine.rollback())
    ui.ok(f"Switched {engine.label} back to {version}" + (", which the weekly update keeps until a newer one is out" if engine.weekly else "")
          + f". To switch to the newest again, run: {paths.command} update")
    return 0


def cmd_steam(args, paths: Paths, flatpak: Flatpak) -> int:
    _refuse_root()
    managed = _managed(Record.load(paths.record))
    chosen = _choose(args.apps, paths.command) or managed
    if not chosen:
        raise ui.Abort(f"no apps are installed; install some with: {paths.command} install")
    if args.action in ("add", "refresh"):
        absent = [app for app in chosen if app not in managed]
        if absent:
            line = (f"{_names(absent)} {_it(absent, 'is', 'are')} not in use, so {_it(absent, 'it was', 'they were')} not added to Steam. "
                    f"To install {_it(absent)}, run: {paths.command} install {_ids(absent)}")
            chosen = [app for app in chosen if app in managed]
            if not chosen:
                raise ui.Abort(line)
            ui.warn(line)
        steam_add(paths, chosen, args.user or "all", args.restart_steam, args.action == "add", flatpak, steamclient.handed_over())
    elif args.action == "remove":
        steam_remove(paths, chosen, args.user or "all", args.restart_steam)
    else:
        root = steam.find_steam_root()
        if root is None:
            raise ui.Abort(f"Steam was not found. Sign in to Steam once, then run: {paths.command} steam add")
        files = steam.open_shortcuts(root, steam.select_accounts(root, args.user or "all"))
        names = steam.account_names(root)
        for app in chosen:
            results = _shortcuts(files, paths, app)
            for result in results:
                print(_report(result, "present", names))
            if not results:
                command = "steam add" if app in managed else "install"
                print(f"{app.name}: not in the Steam library. To add it, run: {paths.command} {command} {app.id}")
    return 0


def _describe(app: App, record: Record, found: Optional[Installed], engine: Optional[Engine] = None) -> str:
    if engine:
        build = engine.current() if found or app.id in record.apps else None
        if not build or app.browser:
            return f"in Helium {build}" if build else "not installed"
        return f"{app.client} {engine.describe(build)}, " + (f"built here from its source ({_where(found)})" if found else f"from {engine.origin}")
    if app.system:
        command = shutil.which(app.system.command)
        return f"{app.client} from the system ({command})" if command else f"not found ({app.system.command})"
    if found is None:
        return "not installed"
    version = f" {found.version}" if found.version else ""
    origin = "installed by NonSteamApps" if record.owns_flatpak(app.id) and found.installation == "user" else "installed another way"
    return f"{app.client}{version} ({_where(found)}, {origin})"


def cmd_list(args, paths: Paths, flatpak: Flatpak) -> int:
    """Show the apps in use, each with its program, and those to be had, a line for each."""
    record, here = Record.load(paths.record), device.current()
    installed = flatpak.installed() if flatpak.available() else {}
    engines = _engines(paths, flatpak)
    width = max(map(len, apps.ids())) + 2
    managed = _managed(record)
    available = [app for app in apps.APPS if app not in managed and app.runs_on(here)]

    def line(app: App, text: str) -> None:
        print(f"  {app.id:<{width}}" + "\n".join(ui.fit(text, sys.stdout, width + 2, " " * (width + 2))))

    if managed:
        print(ui.bold("In use"))
    for app in managed:
        line(app, _describe(app, record, installed.get(app.flatpak), engines.get(app.engine))
             + ("" if _has_program(paths, flatpak, app, engines) else f". To install it again, run: {paths.command} {_back(app)}"))
    if available:
        print(ui.bold("Available") + f", each with: {paths.command} install APP")
    for app in available:
        found = installed.get(app.flatpak) if app.flatpak else None
        line(app, app.summary + (f" ({_describe(app, record, found)})" if found else ""))
    foreign = [app for app in apps.APPS if app not in managed and app not in available]
    if foreign:
        print(f"{_no_build(foreign, here)}")
    return 0


def _has_program(paths: Paths, flatpak: Flatpak, app: App, engines: Mapping[str, Engine]) -> bool:
    """Whether the program the app runs in is there."""
    if app.system:
        return True
    return flatpak.present(app.flatpak, paths.home) if app.flatpak else bool(engines[app.engine].current())


def _back(app: App) -> str:
    """The command that brings the app's program back where it is gone: an update does for what NonSteamApps itself keeps."""
    return f"install {app.id}" if app.flatpak else "update"


def _overview(paths: Paths) -> None:
    """Say what the command is for, and the few ways to use it that most need."""
    count = len(_managed(Record.load(paths.record)))
    print(f"NonSteamApps {__version__}, with {count or 'no'} app{'' if count == 1 else 's'} in use on this {device.current().name}\n")
    for command, purpose in (("update", "update NonSteamApps and your apps, keeping how they are set up"), ("install", "add apps, or set them up again"),
                             ("remove", "remove apps"), ("list", "show every app there is"), ("doctor", "find what is wrong, and what puts it right"),
                             ("uninstall", "remove NonSteamApps, its shortcuts and the apps it installed")):
        print(f"  {config.NAME} {command:<11}{purpose}")
    print(f"\nFor every command and option, run: {config.NAME} --help")


def _size(path: Path) -> str:
    """The size of what is only in ``path``: links, hard ones included, are not counted."""
    total = path.stat().st_size if path.is_file() else 0
    for folder, _, names in os.walk(path):
        for name in names:
            with contextlib.suppress(OSError):
                found = os.lstat(os.path.join(folder, name))
                total += found.st_size if stat.S_ISREG(found.st_mode) and found.st_nlink == 1 else 0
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


def _build_status(paths: Paths, engine: Engine) -> str:
    current = engine.current()
    log = engine.log if isinstance(engine, nx2.Builder) and engine.log.is_file() else None
    if not current:
        return "not installed" + (f"; the last build's log is {log}" if log else "")
    others = [engine.describe(version) for version in engine.versions() if version != current]
    return (engine.describe(current) + (f" (also {', '.join(others)})" if others else "") + (f"; build log {log}" if log else "")
            + ("; its own launcher updates it" if engine.updates_itself else f"; newer builds with: {paths.command} update"))


class Problem(NamedTuple):
    """Something wrong with NonSteamApps on this device, with its cause, and what puts it right: each step's purpose and its command."""

    what: str
    steps: Tuple[Tuple[str, str], ...] = ()


def _missing_programs(paths: Paths, flatpak: Flatpak, managed: Sequence[App]) -> Iterator[Problem]:
    system = "SteamOS includes it, so a system update may put it back."
    flathub = [app for app in managed if app.flatpak]
    if flathub and not flatpak.available():
        yield Problem(f"{_names(flathub)} cannot start: Flatpak, which runs {_it(flathub)}, is not installed. {system}")
        flathub = []
    for app in managed:
        if app in flathub and not flatpak.present(app.flatpak, paths.home):
            what = app.client if app.client == app.name else f"{app.client}, the program it runs in,"
            yield Problem(f"{app.name} cannot start: {what} is no longer installed. Discover may have removed it.",
                          (("To install it again, run", f"{paths.command} install {app.id}"),
                           ("To take it out of Steam, run", f"{paths.command} remove {app.id}")))
        if app.system and not shutil.which(app.system.command):
            yield Problem(f"{app.name} cannot start: {app.client} is not installed. {system}")
    for name, engine in _engines(paths, flatpak).items():
        users = [app for app in managed if app.engine == name and not app.flatpak]
        if users and not engine.current():
            what = engine.label if engine.label == _names(users) else f"{engine.label}, the browser {_it(users, 'it runs', 'they run')} in,"
            yield Problem(f"{_names(users)} cannot start: {what} is not installed.", (("To install it again, run", f"{paths.command} update"),))
    unlinked = [app for app in managed if not paths.app_link(app.id).exists()]
    if unlinked:
        yield Problem(f"{_names(unlinked)} cannot start from Steam: what {_it(unlinked, 'its shortcut runs', 'their shortcuts run')}, in "
                      f"{paths.app_links}, is gone.", (("To put that right, run", f"{paths.command} update"),))


def _library_problems(paths: Paths, managed: Sequence[App], root: Path, files: Mapping[int, steam.ShortcutsFile]) -> Iterator[Problem]:
    found = {app.id: _shortcuts(files, paths, app) for app in managed}
    update = (("To put that right, run", f"{paths.command} update"),)
    forced = compat.forced(root, [result.appid for results in found.values() for result in results])
    for app in managed:
        for tool in sorted({forced[result.appid] for result in found[app.id] if result.appid in forced}):
            yield Problem(f"{app.name} may not start: Steam runs it with {tool}, as its Properties ▸ Compatibility says, and it needs no such tool.", update)
    shared = [app for app in managed if steam.shortcut_status(files, str(paths.shared_app_link(app.id)))]
    left = [app for app in managed if set(_former_exes(files, paths, app)) - {str(paths.shared_app_link(app.id))}]
    if left:
        yield Problem(f"{_names(left)} {_it(left, 'has a shortcut', 'have shortcuts')} in Steam from before this {device.current().name} was set up "
                      f"afresh, or from another device's home folder, so {_it(left, 'it', 'they')} may be listed twice.", update)
    if shared:
        yield Problem(f"Steam may offer to stream {_names(shared)} from another device rather than start {_it(shared)} here: "
                      f"{_it(shared, 'its shortcut is', 'their shortcuts are')} from before NonSteamApps 2.52, when an app had the same ID on "
                      f"every device.", update)
    absent = [app for app in managed if not found[app.id]]
    if absent and files and len(files) == len(steam.account_ids(root)):
        yield Problem(f"{_names(absent)} {_it(absent, 'is', 'are')} installed, but in no Steam library on this {device.current().name}.",
                      ((f"To add {_it(absent)}, run", f"{paths.command} steam add{_apart(paths, absent)}"),
                       (f"To remove {_it(absent)}, run", f"{paths.command} remove {_ids(absent)}")))


def _problems(paths: Paths, flatpak: Flatpak, record: Record, settings: Dict[str, str], root: Optional[Path],
              files: Mapping[int, steam.ShortcutsFile]) -> Iterator[Problem]:
    managed = _managed(record)
    if paths.record.exists() and not read_json(paths.record):
        yield Problem(f"NonSteamApps' list of your apps, {paths.record}, cannot be read, so doctor cannot say which are in use.",
                      (("To set your apps up again, run", f"{paths.command} install"),))
    yield from _missing_programs(paths, flatpak, managed)
    if root:
        yield from _library_problems(paths, managed, root, files)
    for line in config.misread(settings, apps.ids()):
        yield Problem(line, (("To change it, edit", str(paths.settings)),))
    overdue = timer.overdue(paths)
    if overdue:
        yield Problem(overdue, (("To update now, run", f"{paths.command} update"),))
    if remotekeys.stopped(paths):
        yield Problem("The TV remote's keys can stay pressed: NonSteamApps' keyboard, which lets each go at once, does not run.",
                      (("To start it, run", f"{paths.command} update"), ("To see why it stopped, run", f"{paths.command} remote-log")))
    free = shutil.disk_usage(paths.home).free
    if free < 1 << 30:
        yield Problem(f"The disk is nearly full, with {free >> 20} MB free, so apps may not start or keep what you change. "
                      "Steam ▸ Settings ▸ Storage shows what takes the space.")


def _app_details(paths: Paths, app: App, status: str, results: Sequence[steam.ShortcutResult], names: Dict[int, str],
                 sizes: Mapping[int, Mapping[int, str]]) -> None:
    """Print what doctor knows of ``app``: its ``status``, its shortcuts, each with its resolution in ``sizes``, its data, its artwork
    and its last launch log, of a long one the start, which says what NonSteamApps did, and the end."""
    print(f"  {app.id:<10} {status}")
    for result in results:
        print(f"  {'':<10} {_report(result, 'in the library as', names)}")
        size = sizes[result.account].get(result.appid, "as Steam chooses" if device.current().tv else "")
        if size:
            print(f"  {'':<12} resolution on a TV: {size}")
    if app.in_profiles:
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
        left = len(lines) - LOG_START - LOG_END
        if left > 1:
            lines[LOG_START:-LOG_END] = [f"… {left} more lines …"]
        print(f"  {'':<10} last launch log ({log}):")
        for line in lines:
            print(f"  {'':<12} {line}")


def _system_rows(paths: Paths, flatpak: Flatpak, record: Record, settings: Dict[str, str], engines: Dict[str, Engine], root: Optional[Path]) -> List[Tuple[str, str]]:
    release, here = device.release(), device.current()
    system = " ".join(filter(None, (release.get("PRETTY_NAME", "an unknown system"), release.get("VERSION_ID", ""))))
    separate = config.enabled(settings.get(PER_ACCOUNT), default=True)
    rows = [
        ("System", f"{system} on a {here.name} ({here.processor_name}, kernel {platform.release()})"),
        ("Session", "Game Mode (gamescope)" if steamclient.in_game_mode() else f"{os.environ.get('XDG_SESSION_TYPE', 'unknown')} desktop"),
        ("Program", str(paths.program)),
        ("Settings", f"{paths.settings} (sign-ins {'separate for each Steam account' if separate else 'shared'})"),
        ("Python", platform.python_version()),
        ("Flatpak", "available" if flatpak.available() else "not installed"),
        ("Helium", _helium_status(paths, settings)),
        *([("Widevine", _widevine_status(paths, _streaming(record)))] if _streaming(record) else []),
        *((engine.label, _build_status(paths, engine)) for name, engine in engines.items() if name != "helium" and engine.present()),
        ("Firewall", _firewall_status(paths, record)),
        ("polkit", _polkit_status(paths, record)),
        ("sudo", _account().status()),
        ("TV scale", _scale_setting(settings)),
        ("Updates", timer.status(paths)),
    ]
    if remote.cecd_present():
        rows.append(("TV remote", f"{remotekeys.status(paths)}; see what it sent with: {paths.command} remote-log"))
    rows.append(("Steam", f"{root} ({'running' if steamclient.running() else 'not running'})" if root else "not found"))
    rows.append(("Apps", f"{len(_managed(record))} in use; one app's data and its last launch log: {paths.command} doctor APP"))
    return rows


def cmd_doctor(args, paths: Paths, flatpak: Flatpak) -> int:
    """Show the system, or the details of the apps named, and then each problem with its cause and the command that puts it right."""
    asked = _choose(args.apps, paths.command)
    settings, record, engines = config.read_settings(paths.settings), Record.load(paths.record), _engines(paths, flatpak)
    root = steam.find_steam_root()
    names = steam.account_names(root) if root else {}
    files, unread = _libraries(root, steam.account_ids(root)) if root else ({}, {})
    problems: List[Problem] = []
    for account, exc in unread.items():
        path = steam.shortcuts_path(root, account)
        backup = path.with_name(path.name + steam.BACKUP_SUFFIX)
        back = ("To go back to the list from before NonSteamApps' last change, close Steam and run",
                shlex.join(["cp", str(backup), str(path)]))
        problems.append(Problem(f"Steam's list of non-Steam games for {names.get(account) or account} cannot be read, so doctor cannot say "
                                f"which apps are in it: {ui.reason(exc)}.", (back,) if backup.is_file() else ()))
    if not asked:
        print(ui.bold(f"NonSteamApps {__version__}"))
        for label, value in _system_rows(paths, flatpak, record, settings, engines, root):
            print(f"  {label:<10} {value}")
        for line in _empty_accounts(paths, _managed(record), files):
            print(f"  {'':<10} {line}")
    installed = flatpak.installed() if flatpak.available() else {}
    shown = asked or [app for app in apps.APPS if args.all and (app.id in record.apps or app.flatpak and app.flatpak in installed)]
    sizes = {account: resolution.described(root, account) for account in files} if root and shown else {}
    if shown:
        print(ui.bold("Apps"))
    for app in shown:
        _app_details(paths, app, _describe(app, record, installed.get(app.flatpak), engines.get(app.engine)), _shortcuts(files, paths, app), names,
                     sizes)
    problems += _problems(paths, flatpak, record, settings, root, files)
    if not problems:
        print("\n ✓  Nothing that doctor checks is wrong")
        return 0
    print("\n" + ui.bold(f"{len(problems)} problem{'s' if len(problems) > 1 else ''}"))
    for number, problem in enumerate(problems, 1):
        print("\n" + f"{number:>2}. " + "\n".join(ui.fit(problem.what, sys.stdout)))
        for purpose, command in problem.steps:
            print(f"    {purpose}: {command}")
    return 0


def cmd_remote_log(args, paths: Paths, flatpak: Flatpak) -> int:
    """Show what this device runs, ``cecd``'s log and what NonSteamApps' keyboard wrote, and keep a copy in the state folder."""
    if not shutil.which("journalctl"):
        raise ui.Abort("journalctl is not available, so there is no log to show")
    if not remote.cecd_present():
        ui.warn("cecd is not installed here, so there is nothing to show")
    elif not remotekeys.running(paths):
        ui.warn(f"{remotekeys.UNIT}.service is not running, so only cecd's own lines are shown")
    start = remotelog.since(args.since)
    when = f"in the last {start[1:]}" if start.startswith("-") else f"since {start}"
    ui.info(f"What the TV's remote sent {when}: lines from {remotekeys.UNIT} give each message, how long it took to arrive and the "
            "key typed for it; cecd's say when it woke the TV")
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
    _refuse_inside_steam(paths, apps.APPS, retry)
    keeping = [app for app in managed if app.system or app.flatpak and (args.keep_apps or not record.owns_flatpak(app.id))]
    going = [app for app in managed if app not in keeping]
    if managed and ui.interactive():
        whole = (f"Remove all of NonSteamApps: its Steam shortcuts{f' and {_listing(going)}' if going else ''}"
                 + (f", keeping {_listing(keeping)} installed" if keeping else ""))
        if not ui.confirm(f"{whole}? Answer no to choose apps to remove instead", default=False):
            chosen = _ask_remove(record)
            if not chosen:
                ui.info("Nothing was removed")
                return 0
            return _remove_apps(paths, flatpak, record, chosen, _purge_wanted(args.purge, chosen), args.keep_apps, args.restart_steam)
        purge = purge or ui.confirm("Also delete every app's sign-ins and your settings?", default=False)
    else:
        question = "Remove NonSteamApps and its Steam shortcuts"
        if going:
            question += f", and uninstall {_listing(going)}"
        question += ", deleting every app's sign-ins and your settings?" if purge else "? Sign-ins and settings are kept."
        if not ui.confirm(question, default=not purge):
            ui.info("Nothing was removed")
            return EXIT_ERROR
    ui.log("Removing NonSteamApps")
    _remove_apps(paths, flatpak, record, managed, purge, args.keep_apps, args.restart_steam, retry + (" --purge" if purge and not args.purge else ""), True)
    for app in apps.APPS:
        _remove_from_desktop(paths, app)
    _unpin_konsole(paths)
    _remove_command(paths)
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
        if child != paths.profiles:
            _delete(child)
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
                         help="leave Steam closed after changing its library, except on a Steam Frame and over SSH in Game Mode")

    sub = commands.add_parser("install", help="install apps, or set them up again, and add them to Steam (default: offer to update those "
                                                   "there, or ask about each app)")
    sub.add_argument("apps", nargs="*", metavar="APP")
    sub.add_argument("--steam-user", default="all", help="Steam accounts that get shortcuts: all (default), auto or an account ID")
    sub.add_argument("--no-steam", dest="steam", action="store_false", help="do not change the Steam library")
    sub.add_argument("--no-auto-update", dest="auto_update", action="store_false", help="do not install the weekly update timer")
    sub.add_argument("--helium-archive", metavar="FILE", help="install Helium from a release archive (its .asc signature beside it)")
    sub.add_argument("--kytyps5-archive", metavar="FILE",
                     help="install KytyPS5 from a Linux build archive, named as its releases name them (KytyPS5-DATE-COMMIT-Linux-x86_64.tar.gz)")
    sub.add_argument("--lichii-archive", metavar="FILE",
                     help=f"install Lichii from its AppImage ({' or '.join(lichii.ASSETS.values())}), found among its releases by its SHA-256")
    sub.add_argument("--recompia-archive", metavar="FILE",
                     help="install Recompia from its Linux build, named as its releases name it (Recompia-VERSION-linux-x86_64.tar.gz)")
    sub.add_argument("--longshot-archive", metavar="FILE",
                     help="install Longshot from its launcher (LongshotLauncher-VERSION-linux-x64.AppImage), with its release's SHA256SUMS and "
                          "SHA256SUMS.sig beside it")
    sub.add_argument("--eden-nx2-commit", metavar="COMMIT",
                     help="build Eden-NX2 from this commit of its source, all 40 characters, rather than its branch's newest")
    sub.add_argument("--skip-verify", action="store_true",
                     help="install Helium or Longshot without checking its signature, or KytyPS5, Lichii or Recompia without checking it against GitHub (not recommended)")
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

    sub = commands.add_parser("steam", help="add, remove or show Steam shortcuts, or refresh them as an update does (default: every app in use)")
    sub.add_argument("action", choices=("add", "refresh", "remove", "status"))
    sub.add_argument("apps", nargs="*", metavar="APP")
    sub.add_argument("--user", help="all (default), auto (the most recent sign-in) or an account ID")
    restart(sub)
    common(sub)
    sub.set_defaults(func=cmd_steam)

    sub = commands.add_parser("doctor", help="show what is wrong and the command that puts it right, or one app's details and last launch log")
    sub.add_argument("apps", nargs="*", metavar="APP", help="the apps to show, each with its data and its last launch log")
    sub.add_argument("--all", action="store_true", help="show every app's details too")
    sub.set_defaults(func=cmd_doctor)

    sub = commands.add_parser("uninstall", help="remove NonSteamApps, its shortcuts and the apps it installed")
    sub.add_argument("--purge", action="store_true", help="also delete every app's data and your settings")
    sub.add_argument("--keep-apps", action="store_true", help="keep the apps installed, but for Helium, KytyPS5 and Lichii")
    restart(sub)
    common(sub)
    sub.set_defaults(func=cmd_uninstall)

    sub = commands.add_parser("remote-log", help="show what the TV's remote sent and when, to troubleshoot a key that stays pressed")
    sub.add_argument("--since", default="1h", help="how long ago to start, such as 10min or 2h, or a time, such as 21:30 (default: 1h)")
    sub.add_argument("-f", "--follow", action="store_true", help="keep showing new lines until Ctrl+C")
    sub.set_defaults(func=cmd_remote_log)

    sub = commands.add_parser("launch", help="start an app (what Steam runs)")
    sub.add_argument("app", metavar="APP")
    return parser


def main(argv: Optional[Sequence[str]] = None, paths: Optional[Paths] = None, flatpak: Optional[Flatpak] = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    paths = paths or Paths.detect()
    flatpak = flatpak or Flatpak()
    try:
        if not argv:
            _overview(paths)
            return 0
        args = build_parser().parse_args(argv)
        ui.quiet = getattr(args, "quiet", False)
        ui.assume_yes = getattr(args, "yes", False)
        args.options = "".join(f" {shlex.quote(word)}" for word in argv[1:] if word not in getattr(args, "apps", ()))
        return args.func(args, paths, flatpak)
    except steamclient.HandedOver:
        return 0
    except BrokenPipeError:
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
    except (ui.Abort, steam.SteamError, FlatpakError, BuildError, OSError) as exc:
        ui.error(ui.reason(exc))
    except KeyboardInterrupt:
        return EXIT_INTERRUPTED
    return EXIT_ERROR
