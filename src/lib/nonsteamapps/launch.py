"""Start an app: what Steam runs, through ``nonsteamapps launch <app>``, with only the modules a start needs."""

import io
import os
import select
import shutil
import signal
import subprocess
import sys
import time
import urllib.parse
from pathlib import Path
from typing import Dict, List, Mapping, NoReturn, Optional, Sequence, Tuple

from . import __version__, appmenu, apps, beside, browser, cecwatch, config, device, display, mpris, presence, remote, sleepwatch, steam, steamclient, ui
from .apps import App
from .config import Paths, Record
from .flatpak import X11, Flatpak, FlatpakError
from .fsutil import read_json
from .proctree import command_line

EXIT_ERROR = 1
PER_ACCOUNT = "PROFILE_PER_STEAM_ACCOUNT"
HELIUM_SERVICES = "HELIUM_SERVICES"
WIDEVINE_RECORD = "widevine.json"
TV_SCALE = "TV_SCALE"
GAME_MODE_SANDBOX = "GAME_MODE_SANDBOX"
EDEN_CONSOLE_MODE = "EDEN_CONSOLE_MODE"


def _choose(names: Sequence[str], command: str = config.NAME) -> List[App]:
    chosen: List[App] = []
    for name in names:
        try:
            app = apps.by_id(name)
        except KeyError:
            nearest = apps.nearest(name)
            raise ui.Abort(f"unknown app {name!r}{f'; did you mean {nearest}?' if nearest else '.'} "
                           f"To see every app, run: {command} list") from None
        if app not in chosen:
            chosen.append(app)
    return chosen


def _joined(names: Sequence[str]) -> str:
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"


def _names(chosen: Sequence[App]) -> str:
    return _joined([app.name for app in chosen])


def _listing(chosen: Sequence[App]) -> str:
    return _joined([f"{app.name} ({app.client})" if app.name != app.client else app.name for app in chosen])


def _no_build(foreign: Sequence[App], here: device.Device) -> str:
    """That ``foreign`` have no build for the processor ``here`` has, or none that NonSteamApps installs there, in words."""
    unbuilt, others = [app for app in foreign if not app.arm_build], [app for app in foreign if app.arm_build]
    parts = [f"{_names(unbuilt)} {'has' if len(unbuilt) == 1 else 'have'} no build for this {here.name}'s {here.processor_name} processor"] if unbuilt else []
    if others:
        parts.append(f"NonSteamApps installs {_names(others)} only on a Steam Machine, a Steam Deck or another x86-64 PC")
    return "; ".join(parts)


def _runtime(paths: Paths):
    from .helium import Runtime
    return Runtime(paths.helium, paths.helium_key)


def _kyty(paths: Paths):
    from . import kyty
    return kyty.Runtime(paths.kyty)


def _lichii(paths: Paths):
    from . import lichii
    return lichii.Runtime(paths.lichii)


def _recompia(paths: Paths):
    from . import recompia
    return recompia.Runtime(paths.recompia)


def _longshot(paths: Paths):
    from . import longshot
    return longshot.Runtime(paths.longshot, paths.longshot_key)


def _kept(paths: Paths, app: App):
    """The app that keeps itself in a folder of its own (see :mod:`kept`)."""
    return {"recompia": _recompia, "longshot": _longshot}[app.id](paths)


def _app_home(paths: Paths, app: App) -> Path:
    """The folder that holds the app's data: its Flatpak's, or for an AppImage its folder among NonSteamApps' profiles."""
    return paths.profiles / app.id if app.appimage else app.home(paths.home)


def _widevine_answer(paths: Paths) -> Optional[bool]:
    """Whether the owner accepted Widevine's terms for the streaming apps, or ``None`` when they were never asked."""
    answer = read_json(paths.state / WIDEVINE_RECORD).get("accepted")
    return answer if isinstance(answer, bool) else None


def _installed_version(flatpak: Flatpak, app: App) -> str:
    """The version of the app's Flatpak that is installed, or ``""`` where it cannot be told."""
    found = flatpak.installed().get(app.flatpak) if app.flatpak else None
    return found.version if found else ""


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


class Log(io.FileIO):
    """Where the launcher prints. A line that a full disk has no room for is left out, so that the app starts all the same."""

    def write(self, data) -> int:
        try:
            return super().write(data)
        except OSError:
            return len(data)


def _redirect(log: Path) -> None:
    """Send what the launcher and the app print to ``log``, keeping the last start's beside it, or nowhere if it cannot be written."""
    try:
        log.parent.mkdir(parents=True, exist_ok=True)
        if log.exists():
            os.replace(log, log.with_name(f"{log.name}.1"))
        descriptor = os.open(log, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o644)
    except OSError:
        descriptor = os.open(os.devnull, os.O_WRONLY)
    for stream in (sys.stdout, sys.stderr):
        stream.flush()
        os.dup2(descriptor, stream.fileno())
    os.close(descriptor)
    sys.stdout = sys.stderr = io.TextIOWrapper(io.BufferedWriter(Log(1, "w", closefd=False)), encoding="utf-8", errors="replace", line_buffering=True)


def _scale_setting(settings: Dict[str, str]) -> str:
    return settings.get(TV_SCALE) or "auto"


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


class Missing(ui.Abort):
    """What an app needs to start is not there, for ``reason``; ``command``, where there is one, brings it back."""

    def __init__(self, reason: str, command: str = "") -> None:
        super().__init__(f"{reason} To install it again, run: {command}" if command else reason)
        self.reason, self.command = reason, command


def _typed(paths: Paths) -> str:
    """The command as it is typed in Konsole: its name where the installer put it on ``PATH``, which Game Mode's own ``PATH`` lacks."""
    from . import onpath
    return config.NAME if onpath.ours(onpath.link_path(paths.home), paths.launcher) else paths.command


def _check(paths: Paths, flatpak: Flatpak, app: App) -> None:
    """Raise :class:`Missing` where the program the app runs in is gone, as after an uninstall in Discover."""
    system = "SteamOS includes it, so a system update may put it back."
    if app.system:
        if not shutil.which(app.system.command):
            raise Missing(f"{app.client} is not installed. {system}")
    elif app.flatpak:
        if not flatpak.available():
            raise Missing(f"Flatpak, which runs {app.client}, is not installed. {system}")
        if not flatpak.present(app.flatpak, paths.home):
            what = app.client if app.client == app.name else f"{app.client}, the program {app.name} runs in,"
            raise Missing(f"{what} is no longer installed. Discover may have removed it.", f"{_typed(paths)} install {app.id}")
    else:
        name, runtime = (("Helium", _runtime) if app.browser else ("KytyPS5", _kyty) if app.release else
                         (app.name, lambda paths: _kept(paths, app)) if app.updates_itself else ("Lichii", _lichii))
        if not runtime(paths).current():
            what = name if name == app.name else f"{name}, the browser {app.name} runs in,"
            raise Missing(f"{what} is not installed.", f"{_typed(paths)} update")


def cmd_launch(argv: Sequence[str], paths: Paths, flatpak: Flatpak) -> int:
    """Start the app; where it cannot start, say why in its log and, unless ``--verbose``, on the screen, as Steam shows nothing."""
    app_id, hint, verbose, extra = _parse_launch(argv)
    app = _choose([app_id], paths.command)[0]
    try:
        return _start(paths, flatpak, app, hint, verbose, extra)
    except Exception as exc:
        if not isinstance(exc, (ui.Abort, steam.SteamError, FlatpakError, RuntimeError, OSError)):
            sys.excepthook(type(exc), exc, exc.__traceback__)
        ui.error(ui.reason(exc))
        if not verbose:
            from . import notice
            reason, purpose, command = ui.reason(exc), "To see more", f"{_typed(paths)} doctor {app.id}"
            if isinstance(exc, Missing):
                reason, purpose, command = exc.reason, "To install it again", exc.command
            steps = [f"{purpose}, {steamclient.to_konsole()} and run:", f"    {command}"] if command else []
            notice.show(f"{app.name} cannot start", reason, *steps)
    return EXIT_ERROR


def _wait_for_network() -> None:
    """Wait for a way out of the device's own network, which a device just woken has only after some seconds, and say how long it took."""
    from . import route
    waited = route.wait()
    if not route.ready():
        print(f"  no network after {waited:.0f} seconds; starting without one")
    elif waited >= 1:
        print(f"  waited {waited:.0f} seconds for the network")


def _start(paths: Paths, flatpak: Flatpak, app: App, hint: str, verbose: bool, extra: Sequence[str]) -> int:
    settings, game_mode = config.read_settings(paths.settings), steamclient.in_game_mode()
    account = None
    if config.enabled(settings.get(PER_ACCOUNT), default=True):
        account = steam.launch_account(steam.find_steam_root(), hint)
    if not verbose:
        _redirect(paths.log(app.id))
    print(f"nonsteamapps {__version__}: starting {_listing([app])} for {f'Steam account {account}' if account else 'all accounts'}, "
          f"{time.strftime('%A %-d %B at %H:%M')}")
    for line in config.misread(settings, apps.ids()):
        print(f"warning: {line}")
    if steamclient.leave_steam_environment(os.environ):
        print("  without Steam's overlay library and Steam Runtime paths")
    if not app.runs_on(device.current()):
        raise ui.Abort(_no_build([app], device.current()))
    _check(paths, flatpak, app)
    if app.waits_for_network:
        _wait_for_network()
    menu = _start_helper(paths, app, settings, hint, flatpak, game_mode)
    if app.browser:
        _launch_helium(paths, app, account, settings, game_mode, extra)
    if app.system:
        _launch_system(paths, app, settings, game_mode, extra)
    if app.release:
        _launch_kyty(paths, app, account, settings, game_mode, extra)
    if app.appimage:
        _launch_lichii(paths, app, account, settings, game_mode, extra)
    if app.updates_itself:
        _launch_kept(paths, app, game_mode, extra)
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
    _console_mode(paths, app, account, settings, game_mode)
    factor = _app_scale(settings, game_mode, app)
    scale, scale_options = app.tv_scale.apply(factor) if app.tv_scale and factor else ([], [])
    required = app.tv_scale.requires if app.tv_scale else None
    folder = app.profile.data_folder(app.home(paths.home), account) if required and app.profile else None
    if folder and apps.switch(folder, required, on=bool(factor)):
        print(f"  turned {', '.join(key for key, _ in required.values)} {'on' if factor else 'off again'} in {required.file}, which only the TV scale needs")
    options = [*app.run_options(paths.home, account), *games, *scale_options, *_environment(app, game_mode), *_libraries(app)]
    channel = _link_channel(paths, app, game_mode)
    if channel:
        from . import links
        options += links.sandbox_options(paths.program / "share" / "sandbox", channel[0], app.callbacks)
        if app.portal_links:
            options += links.without_portal()
    command = flatpak.run_args(app.flatpak, [*app.arguments(paths.home, account), *scale, *_qt_window(app, game_mode, factor), *extra], options)
    hidden = [variable for variable in app.sandbox_off_when if variable in os.environ]
    if hidden and config.enabled(settings.get(GAME_MODE_SANDBOX)):
        for variable in hidden:
            del os.environ[variable]
        print(f"  keeping {app.client}'s sandbox on: hid {', '.join(hidden)} ({GAME_MODE_SANDBOX}=1)")
    if channel:
        print("  " + " ".join(command))
        _tidy_window(app, menu)
        return _serve_links(paths, app, account, command, settings, game_mode, channel)
    _become(app, command, game_mode=game_mode, menu=menu)


def _become(app: App, argv: List[str], variables: Mapping[str, str] = {}, game_mode: bool = False, menu: Optional[int] = None,
            what: str = "") -> NoReturn:
    """Turn this process into the app, with ``variables`` added to its environment, and write how it starts to the log."""
    os.environ.update(variables)
    print(f"  {what}" + " ".join([*(f"{name}={value}" for name, value in variables.items()), *argv]))
    if game_mode:
        _tidy_window(app, menu)
    os.execvp(argv[0], argv)


def _jellyfin(paths: Paths, app: App, account: Optional[int]) -> None:
    """Set Jellyfin's playback, sound and TV remote buttons in the Steam account's profile, where they are untouched, with
    the sound chosen for the device on HDMI now (see :mod:`jellyfin` and :mod:`hdmiaudio`)."""
    from . import hdmiaudio, jellyfin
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


def _start_helper(paths: Paths, app: App, settings: Dict[str, str], hint: str, flatpak: Flatpak, game_mode: bool) -> Optional[int]:
    """Start what stays beside the app (see :mod:`beside`): the status friends see, and in Game Mode the TV's messages, closing
    before sleep and the stand-in for the global menu; return the pipe through which that last says it is ready."""
    pid, jobs, ready = os.getpid(), [], None
    if game_mode and remote.cecd_present():
        players = mpris.Players(pid, app.name) if cecwatch.pauses(settings.get(cecwatch.SETTING), app) else None
        jobs.append(lambda ended: cecwatch.follow(ended, players=players))
    if game_mode and sleepwatch.applies(settings.get(sleepwatch.SETTING), app):
        own = command_line(pid)
        jobs.append(lambda ended: sleepwatch.follow(ended, pid, app.flatpak, app.client, own, flatpak=flatpak.command, log=beside.log))
    if game_mode and app.hide_menu_bar:
        ready, writer = os.pipe()
        jobs.append(lambda ended: appmenu.stand_in(ended, writer))
    keeper, invisible = None, False
    if hint and presence.applies(settings.get(presence.SETTING), app.id):
        root = steam.find_steam_root()
        account = steam.launch_account(root, hint) if root else None
        keeper = presence.Presence(paths.state, account, steam.config_dir(root, account) / "localconfig.vdf" if root and account else None)
        try:
            invisible, message = keeper.hide(pid)
        except OSError as exc:
            keeper, message = None, f"friends see the app, as its state could not be kept: {exc}"
        if message:
            print(f"  {message}")
    if not (jobs or keeper):
        return None

    def first() -> None:
        if invisible and not keeper.send("invisible"):
            beside.log("  could not reach Steam to make the account invisible; friends see the app")

    def last() -> None:
        message = keeper.release(pid) if keeper else None
        if message:
            beside.log(f"  {message}")

    beside.start(jobs, first, last)
    if ready is not None:
        os.close(writer)
    return ready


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
            print(f"  added {games} to {app.client}'s game list: copy your games there")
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
        print(f"  {app.client} runs {'docked' if docked else 'handheld'}: {reason}")


def _graphics(paths: Paths, app: App, account: Optional[int]) -> None:
    """Write the emulator's graphics settings for SteamOS's hardware, such as Vulkan, in case it saved another after a failed start."""
    if not app.graphics or not isinstance(app.profile, apps.PortableProfile):
        return
    settings_file = app.profile.settings_file(_app_home(paths, app), account)
    if settings_file and apps.write_eden_settings(settings_file, app.graphics):
        chosen = ", ".join(f"{key}={value}" for _, key, value in app.graphics if not key.endswith("\\default"))
        print(f"  set {app.client}'s graphics: {chosen}")


def _share_keys(paths: Paths, app: App) -> None:
    """Give the emulator the decryption keys installed in the one ``keys_from`` names, so that it does not ask for them at every start."""
    origin = apps.by_id(app.keys_from) if app.keys_from else None
    if not origin or not isinstance(app.profile, apps.PortableProfile) or not isinstance(origin.profile, apps.PortableProfile):
        return
    source = origin.profile.shared_path(_app_home(paths, origin), apps.EDEN_KEYS)
    copied = apps.copy_keys(source, app.profile.shared_path(_app_home(paths, app), apps.EDEN_KEYS))
    if copied:
        print(f"  gave {app.client} the keys installed in {origin.client}: {', '.join(copied)}")


def _share_firmware(paths: Paths, app: App) -> None:
    """Give the emulator the firmware installed in the one ``firmware_from`` names, while it has none of its own (see :func:`apps.share_firmware`)."""
    origin = apps.by_id(app.firmware_from) if app.firmware_from else None
    if not origin or not isinstance(app.profile, apps.PortableProfile) or not isinstance(origin.profile, apps.PortableProfile):
        return
    source = origin.profile.shared_path(_app_home(paths, origin), apps.EDEN_FIRMWARE)
    given = apps.share_firmware(source, app.profile.shared_path(_app_home(paths, app), apps.EDEN_FIRMWARE))
    if given:
        print(f"  gave {app.client} the firmware installed in {origin.client}: {given} files")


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
        print(f"  added {', '.join(written)} to {app.client}'s userstyles")


def _tidy_window(app: App, ready: Optional[int] = None) -> None:
    """In Game Mode, before the app starts: ask for its windows to be full screen, and hide an Electron app's menu bar."""
    if app.window_names:
        from . import x11
        x11.watch(app.window_names, os.getpid())
    if app.hide_menu_bar:
        if select.select([ready], [], [], 2)[0] and os.read(ready, 1):
            print(f"  hiding {app.client}'s menu bar: NonSteamApps stands in for the desktop's global menu")
        else:
            print(f"  {app.client} keeps its menu bar: the session bus is out of reach, or another program owns the global menu")


def _qt_window(app: App, game_mode: bool, factor: Optional[float]) -> List[str]:
    """Give a Qt app's first window the screen's size in Game Mode, where it would otherwise keep its own and get black bars."""
    size = display.window_size(factor) if app.qt_window and game_mode else None
    return ["-qwindowgeometry", f"{size[0]}x{size[1]}+0+0"] if size else []


def _link_channel(paths: Paths, app: App, game_mode: bool) -> Optional[Tuple[Path, int]]:
    """In Game Mode, the pipe through which an app with sign-in callbacks, or a sign-in that ends on a web page, passes its links to Helium."""
    from . import links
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
    from . import devtools, links, signin, x11
    pipe, fd = channel
    runtime = _runtime(paths)
    services = config.enabled(settings.get(HELIUM_SERVICES), default=True)
    handheld = device.current().steam_deck
    factor = _helium_scale(settings, game_mode)
    environment = links.browser_environment(os.environ, paths.program / "share" / "sandbox", pipe, app.callbacks)
    browser.single_keystrokes(environment)
    browsers: List[subprocess.Popen] = []
    relays: List[subprocess.Popen] = []
    sources: list = []

    def signed_in(address: str) -> bool:
        try:
            sources.append(x11.Selection(address))
        except OSError as exc:
            print(f"  the sign-in has ended, but its address could not go on the clipboard ({exc}): copy it from Helium's address bar")
            return False
        print(f"  the sign-in has ended: its address is on the clipboard for {app.client} to paste")
        return True

    def open_web(url: str) -> None:
        ends = signin.starts(url, app.sign_in_ends)
        profile = _sign_in_profile(paths, app, account) if ends else paths.profile(app.id, account)
        name = f"nonsteamapps-{app.id}"
        arguments = browser.flags(profile, url, False, game_mode, factor, name, display.window_size(factor), [paths.focus_extension], handheld)
        try:
            browser.prepare(profile, services, False, runtime.widevine, handheld)
            signing_in = ends or bool(browser.allow_callbacks(profile, url, app.callbacks))
            print(f"  opening {'the sign-in page at ' if signing_in else ''}{urllib.parse.urlsplit(url).netloc} in Helium")
            if ends:
                started, reader, writer = devtools.spawn(runtime.executable, [devtools.SWITCH, *arguments], environment)
                sources.append(signin.Watch(reader, writer, app.sign_in_ends, signed_in))
            else:
                started = subprocess.Popen([str(runtime.executable), *arguments], env=environment, start_new_session=True)
        except OSError as exc:
            print(f"  could not start Helium: {exc}")
            return
        browsers.append(started)
        x11.watch((name,), started.pid)

    def deliver(url: str) -> None:
        print(f"  handing the sign-in back to {app.client}")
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
    """``flatpak run`` options for the display, the global menu NonSteamApps stands in for, and the variables the app is started with from Steam.

    On a Steam Frame, Steam names KDE's theme for Qt, with which a Qt app in a Flatpak asks the headset's portal for KDE's
    settings until the portal, or the whole session, ends (SteamOS #2904 and #3073).
    """
    display_options = X11 if app.x11 else ()
    menu = [f"--talk-name={appmenu.REGISTRAR}"] if app.hide_menu_bar and game_mode else []
    frame = device.current().frame
    unset = ["--unset-env=QT_QPA_PLATFORMTHEME"] if frame else []
    variables = (*app.env, *(app.game_mode_env if game_mode else ()), *(app.frame_env if frame else ()))
    return [*display_options, *menu, *unset, *(f"--env={name}={value}" for name, value in variables)]


def _libraries(app: App) -> List[str]:
    """``flatpak run`` options that let the app's sandbox reach every Steam library folder."""
    root = steam.find_steam_root() if app.libraries else None
    folders = steam.library_folders(root) if root else []
    return [f"--filesystem={folder}" for folder in folders if folder.is_dir() and ":" not in str(folder)]


def _launch_helium(paths: Paths, app: App, account: Optional[int], settings: Dict[str, str], game_mode: bool, extra: Sequence[str]) -> NoReturn:
    runtime = _runtime(paths)
    profile = paths.profile(app.profiles_name, account)
    services = config.enabled(settings.get(HELIUM_SERVICES), default=True)
    handheld = device.current().steam_deck
    answer = _widevine_answer(paths)
    drm = app.browser.drm if answer else ()
    if app.browser.drm and not drm:
        how = f"install {app.id}" if answer is False else "update"
        print(f"  {app.name} plays no protected video until Widevine's terms are accepted. To accept them, open Konsole and run: {_typed(paths)} {how}")
    browser.prepare(profile, services, app.browser.kiosk, runtime.widevine, handheld, drm)
    if not app.browser.kiosk:
        _offer_extensions(paths, profile, services)
        for line in _link_hosts(paths, Record.load(paths.record), [profile]):
            print(f"  {line}")
    factor = _helium_scale(settings, game_mode)
    name = f"nonsteamapps-{app.id}"
    window = display.window_size(factor) if game_mode and not app.browser.kiosk else None
    url = app.browser.start_url(account)
    extensions = [paths.focus_extension, *(paths.extension(folder) for folder in app.browser.extensions)]
    command = [str(runtime.executable), *browser.flags(profile, url, app.browser.kiosk, game_mode, factor, name, window, extensions, handheld), *extra]
    if browser.single_keystrokes(os.environ):
        print(f"  typing through GTK's simple input method, as {browser.STEAM_INPUT_METHOD}'s types each key twice in Helium")
    if window:
        from . import x11
        x11.watch((name,), os.getpid())
    _become(app, command, what=f"Helium {runtime.current()}: ")


def _offer_extensions(paths: Paths, profile: Path, services: bool) -> None:
    """Give a Helium browser the extensions of the apps installed that have one, such as Bitwarden's, and take back those of apps
    no longer installed (see :func:`browser.offer_extensions`)."""
    owners = {app.helium_extension: app for app in apps.APPS if app.helium_extension}
    installed = Record.load(paths.record).apps
    wanted = [extension for extension, owner in owners.items() if owner.id in installed]
    offered, withdrawn = browser.offer_extensions(profile, wanted, list(owners))
    for extension in offered:
        print(f"  Helium installs {owners[extension].name}'s extension from the Chrome Web Store, as {owners[extension].name} is installed")
    for extension in withdrawn:
        print(f"  Helium removes {owners[extension].name}'s extension, as {owners[extension].name} is no longer installed")
    if wanted and not services:
        print(f"  Helium cannot download {_names([owners[extension] for extension in wanted])}'s extension while its services are off "
              f"({HELIUM_SERVICES}=0)")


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


def _launch_kyty(paths: Paths, app: App, account: Optional[int], settings: Dict[str, str], game_mode: bool, extra: Sequence[str]) -> NoReturn:
    """Start KytyPS5's launcher in the account's folder, which holds its settings and saves (see :mod:`kyty`).

    The launcher runs a game through the program in ``$TERMINAL``; NonSteamApps' own runs it without a window.
    """
    from . import kyty
    runtime = _kyty(paths)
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
    factor = _app_scale(settings, game_mode, app)
    variables = {"TERMINAL": str(paths.program / "share" / "kytyps5" / "terminal")}
    if factor:
        variables.update(app.tv_scale.variables(factor))
    if game_mode:
        variables.update(app.game_mode_env)
        variables.update(RESOURCE_NAME=app.fullscreen_class, SDL_APP_ID=app.fullscreen_class)
    os.chdir(home)
    _become(app, [str(launcher), *extra], variables, game_mode, what=f"KytyPS5 {runtime.describe(runtime.current() or '')} in {home}: ")


def _launch_lichii(paths: Paths, app: App, account: Optional[int], settings: Dict[str, str], game_mode: bool, extra: Sequence[str]) -> NoReturn:
    """Start Lichii's AppImage in the account's folder, or the shared one, whose ``user`` folder holds all its data (see :mod:`lichii`)."""
    from . import lichii
    runtime = _lichii(paths)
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
    os.chdir(folder)
    _become(app, [str(runtime.program), *app.args, *_qt_window(app, game_mode, factor), *extra], variables, game_mode,
            what=f"Lichii {runtime.describe(runtime.current() or '')} in {folder}: ")


def _launch_kept(paths: Paths, app: App, game_mode: bool, extra: Sequence[str]) -> NoReturn:
    """Start an app that keeps itself, in its folder, which every Steam account shares (see :mod:`kept`)."""
    runtime = _kept(paths, app)
    os.chdir(runtime.root)
    _become(app, [str(runtime.program), *app.args, *extra], dict(app.game_mode_env) if game_mode else {}, game_mode,
            what=f"{app.name} {runtime.describe(runtime.current() or '')} in {runtime.root}: ")


def _launch_system(paths: Paths, app: App, settings: Dict[str, str], game_mode: bool, extra: Sequence[str]) -> NoReturn:
    command = shutil.which(app.system.command) or app.system.command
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
    _become(app, [command, *app.args, *scale, *_qt_window(app, game_mode, factor), *extra], variables, game_mode)


def main(argv: Optional[Sequence[str]] = None, paths: Optional[Paths] = None, flatpak: Optional[Flatpak] = None) -> int:
    try:
        return cmd_launch(sys.argv[2:] if argv is None else argv, paths or Paths.detect(), flatpak or Flatpak())
    except ui.Abort as exc:
        ui.error(str(exc))
    except KeyboardInterrupt:
        return 130
    return EXIT_ERROR
