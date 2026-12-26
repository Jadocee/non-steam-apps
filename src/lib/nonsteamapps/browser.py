"""Console set-up for the apps that run in Helium.

Each app keeps one Helium profile per Steam account. Before every start, the
profile is told it closed cleanly (Steam ends apps by signalling them) and that
first-run pages are done. Arrow keys move between links and buttons (spatial
navigation), with a clear outline around the one they reach, Helium and sites
that offer a dark theme start dark (Helium's Mode setting can still choose
light), and in Game Mode the interface scales with the screen, so a TV reads
like a TV app. Ctrl+Shift+Q runs Helium's Exit, which no page can intercept,
not even in a full-screen app, for the controller's long press on Menu.

Helium already blocks ads (uBlock Origin), third-party cookies and WebRTC's
local addresses, adds fingerprinting noise and keeps background mode, link
auditing and preloading off; new profiles also send Global Privacy Control
and do not keep crash reports to offer for upload.

On a Steam Deck, whose 7-inch screen is also a touchscreen, profiles start with
Helium's Spacious interface density, whose taller tabs, toolbar buttons and
address bar are easier to touch, and pages get overlay scrollbars, which take
no room from them and show while they scroll. Helium turns off Chromium's own
touch interface, so Spacious is its nearest. Steam's layout for the Deck passes
touches to Helium as touches (see :mod:`layouts`), so a finger taps, scrolls
and, in the Helium browser, zooms a page.
"""

from __future__ import annotations

import copy
import json
import os
import urllib.parse
from pathlib import Path
from typing import Collection, List, Mapping, MutableMapping, Optional, Sequence, Tuple

from .fsutil import atomic_write_bytes, atomic_write_json

ALLOW, BLOCK = 1, 2
SCHEMA_VERSION = 3
DRM_SETTING = "helium-drm"
WIDEVINE_CONSENT = "widevine_consent"
CRASH_REPORTS_OFF = -1
LOCAL_STATE = {"helium": {"crash_reporting": {"mode": CRASH_REPORTS_OFF}}}
SPACIOUS = 1
FEATURES = "AcceleratedVideoDecodeLinuxGL"
OVERLAY_SCROLLBARS = "OverlayScrollbar:mode/overlay"
EXTERNAL_EXTENSIONS = "External Extensions"
NATIVE_HOSTS = "NativeMessagingHosts"
WEB_STORE_UPDATES = "https://clients2.google.com/service/update2/crx"
RETURN_KEYS = ("redirect_uri", "redirecturi", "redirecturl")
EXIT_COMMAND = "34031"
EXIT_SHORTCUT = "Control+Shift+KeyQ"
BROWSER_BINARIES = ("helium", "chrome", "chromium")
STEAM_INPUT_METHOD = "Steam"
SIMPLE_INPUT_METHOD = "simple"


def single_keystrokes(environ: MutableMapping[str, str]) -> bool:
    """Have Helium take each key of Steam's on-screen keyboard once; return whether ``environ`` changed.

    Steam's Game Mode starts games with ``GTK_IM_MODULE=Steam``, its own GTK input method, which can deliver the same
    text twice to a Chromium-based program that, like Helium, runs on SteamOS itself and can load it; an app in a
    Flatpak cannot. Helium then gets GTK's simple input method instead. Another input method, such as one chosen
    for Desktop Mode, stays.
    """
    if environ.get("GTK_IM_MODULE", "").strip().lower() != STEAM_INPUT_METHOD.lower():
        return False
    environ["GTK_IM_MODULE"] = SIMPLE_INPUT_METHOD
    return True


def deep_merge(base: dict, overlay: dict) -> dict:
    for key, value in overlay.items():
        if isinstance(value, dict) and isinstance(base.get(key), dict):
            deep_merge(base[key], value)
        else:
            base[key] = value
    return base


def first_run_preferences(kiosk: bool) -> dict:
    """Written once, into a new profile: Global Privacy Control, no notification requests, and for full-screen apps no other prompts."""
    preferences: dict = {
        "helium": {"global_privacy_control": True},
        "browser": {"has_seen_welcome_page": True},
        "profile": {"default_content_setting_values": {"notifications": BLOCK}},
    }
    if kiosk:
        deep_merge(preferences, {
            "translate": {"enabled": False},
            "credentials_enable_service": False,
            "credentials_enable_autosignin": False,
            "autofill": {"profile_enabled": False, "credit_card_enabled": False},
            "profile": {"password_manager_enabled": False, "default_content_setting_values": {"geolocation": BLOCK}},
        })
    return preferences


def launch_preferences(services: bool) -> dict:
    """Applied before every start: onboarding done, the services choice, and a clean last exit."""
    helium: dict = {"completed_onboarding": True, "services": {"enabled": services}}
    if services:
        helium["services"]["user_consented"] = True
    return {
        "helium": helium,
        "browser": {"has_seen_welcome_page": True},
        "profile": {"exit_type": "Normal", "exited_cleanly": True},
    }


def add_exit_shortcut(preferences: dict) -> None:
    """Add Ctrl+Shift+Q to Helium's own shortcuts for Exit (Chromium's ``IDC_EXIT``), keeping any the user added."""
    deep_merge(preferences, {"helium": {"browser": {"custom_accelerators": {}}}})
    commands = preferences["helium"]["browser"]["custom_accelerators"]
    entry = commands.get(EXIT_COMMAND) if isinstance(commands.get(EXIT_COMMAND), dict) else {}

    def others(name: str) -> List[str]:
        keys = entry.get(name)
        return [key for key in keys if isinstance(key, str) and key != EXIT_SHORTCUT] if isinstance(keys, list) else []

    removed = others("removed")
    commands[EXIT_COMMAND] = {"added": [*others("added"), EXIT_SHORTCUT], **({"removed": removed} if removed else {})}


def _load(path: Path) -> Optional[dict]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def drm_patterns(domains: Sequence[str]) -> List[str]:
    """Chromium's content setting patterns for every page of ``domains``' sites over HTTPS, embedded anywhere."""
    return [f"https://[*.]{domain},*" for domain in domains]


def _on_domains(pattern: str, domains: Sequence[str]) -> bool:
    host = pattern.split(",", 1)[0].split("://", 1)[-1].split(":", 1)[0].removeprefix("[*.]")
    return any(host == domain or host.endswith(f".{domain}") for domain in domains)


def allow_drm(preferences: dict, domains: Sequence[str]) -> None:
    """Allow Widevine on ``domains``' sites through Helium's ``helium-drm`` permission, dropping what Helium stored for
    their pages before, such as the block it keeps after a prompt ``--deny-permission-prompts`` turned down, which,
    being for one page, would outrank the sites' own setting."""
    deep_merge(preferences, {"profile": {"content_settings": {"exceptions": {DRM_SETTING: {}}}}})
    exceptions = preferences["profile"]["content_settings"]["exceptions"][DRM_SETTING]
    for pattern in [pattern for pattern in exceptions if _on_domains(pattern, domains)]:
        del exceptions[pattern]
    for pattern in drm_patterns(domains):
        exceptions[pattern] = {"setting": ALLOW}


def write_preferences(profile: Path, services: bool, kiosk: bool, drm: Sequence[str] = ()) -> Path:
    """Write the profile's preferences before a start; with ``drm``, sites on which Widevine may play (see :func:`allow_drm`)."""
    path = Path(profile) / "Default" / "Preferences"
    fresh = not path.exists()
    data = _load(path)
    if data is None:
        atomic_write_bytes(path.with_name("Preferences.corrupt"), path.read_bytes())
        data, fresh = {}, True
    if fresh:
        deep_merge(data, first_run_preferences(kiosk))
    deep_merge(data, launch_preferences(services))
    add_exit_shortcut(data)
    if drm:
        allow_drm(data, drm)
    if services:
        settings = data["helium"]["services"]
        if not isinstance(settings.get("schema_version"), int) or settings["schema_version"] < SCHEMA_VERSION:
            settings["schema_version"] = SCHEMA_VERSION
    atomic_write_json(path, data, compact=True)
    return path


def local_state(handheld: bool = False) -> dict:
    """A new profile's ``Local State``: crash reports off, so no upload question follows a crash, and on a ``handheld``
    Steam Deck Helium's Spacious interface density (``helium.browser.ui_density``), which Helium reads as it starts."""
    state = copy.deepcopy(LOCAL_STATE)
    if handheld:
        deep_merge(state, {"helium": {"browser": {"ui_density": SPACIOUS}}})
    return state


def write_local_state(profile: Path, handheld: bool = False, widevine: bool = False) -> Path:
    """Start a new profile with :func:`local_state`; later starts keep the user's choices.

    With ``widevine``, the owner's acceptance of Widevine's terms is recorded as Helium's consent
    (``helium.widevine_consent``) at every start, without which Helium removes Widevine and plays no protected content.
    """
    path = Path(profile) / "Local State"
    if not path.exists():
        atomic_write_json(path, local_state(handheld), compact=True)
    if widevine:
        data = _load(path)
        helium = data.get("helium") if data is not None else None
        if data is not None and not (isinstance(helium, dict) and helium.get(WIDEVINE_CONSENT) is True):
            atomic_write_json(path, deep_merge(data, {"helium": {WIDEVINE_CONSENT: True}}), compact=True)
    return path


def reset(profile: Path, kiosk: bool, handheld: bool = False) -> bool:
    """Put a new profile's settings back into an existing one, as an install does; return whether it changed.

    A missing or damaged file is left for Helium, which writes a new one.
    """
    changed = False
    for path, wanted in ((Path(profile) / "Default" / "Preferences", first_run_preferences(kiosk)),
                         (Path(profile) / "Local State", local_state(handheld))):
        data = _load(path) if path.is_file() else None
        if not data:
            continue
        merged = deep_merge(copy.deepcopy(data), wanted)
        if merged != data:
            atomic_write_json(path, merged, compact=True)
            changed = True
    return changed


def return_addresses(url: str) -> List[str]:
    """The addresses a sign-in page at ``url`` names to return to, in its query or its fragment's, as OAuth's ``redirect_uri``."""
    parts = urllib.parse.urlsplit(url)
    if parts.scheme != "https" or not parts.netloc:
        return []
    return [
        value
        for query in (parts.query, parts.fragment.partition("?")[2])
        for key, value in urllib.parse.parse_qsl(query)
        if key.lower() in RETURN_KEYS
    ]


def allow_callbacks(profile: Path, url: str, schemes: Sequence[str]) -> List[str]:
    """Let the sign-in page at ``url`` open the app's callback without asking, when it names one of ``schemes`` as its return address.

    Chromium asks before a page opens a link that only another app handles, unless the page's origin may open
    that kind of link, as ticking "Always allow" records. Returns the schemes allowed.
    """
    parts = urllib.parse.urlsplit(url)
    returns = return_addresses(url)
    allowed = [scheme for scheme in schemes if any(value.lower().startswith(f"{scheme.lower()}:") for value in returns)]
    path = Path(profile) / "Default" / "Preferences"
    data = _load(path) if allowed else None
    if data is None:
        return []
    origin = f"https://{parts.netloc}"
    deep_merge(data, {"protocol_handler": {"allowed_origin_protocol_pairs": {origin: {scheme: True for scheme in allowed}}}})
    atomic_write_json(path, data, compact=True)
    return allowed


def _lock(profile: Path) -> Optional[str]:
    """Where the profile's ``SingletonLock`` points, ``<host>-<process ID>``, or ``None`` when it has none."""
    try:
        return os.readlink(Path(profile) / "SingletonLock")
    except OSError:
        return None


def _browser_running(lock: str) -> bool:
    pid = lock.rsplit("-", 1)[-1]
    if not pid.isdecimal():
        return False
    try:
        exe = os.path.basename(os.readlink(f"/proc/{pid}/exe")).replace(" (deleted)", "")
    except OSError:
        return False
    return exe in BROWSER_BINARIES


def in_use(profile: Path) -> bool:
    """Whether a running Helium has ``profile`` open: its ``SingletonLock`` names a process that is a Chromium browser."""
    lock = _lock(profile)
    return lock is not None and _browser_running(lock)


def clear_stale_lock(profile: Path) -> bool:
    """Remove a lock left by a Helium that is no longer running, which would block the next start."""
    lock = _lock(profile)
    if lock is None or _browser_running(lock):
        return False
    for name in ("SingletonLock", "SingletonSocket", "SingletonCookie"):
        path = Path(profile) / name
        if path.is_symlink() or path.exists():
            path.unlink()
    return True


def link_widevine(profile: Path, shared: Path) -> None:
    """Point the profile's Widevine folder at one shared by every profile, so one download serves them all."""
    Path(shared).mkdir(parents=True, exist_ok=True)
    link = Path(profile) / "WidevineCdm"
    if link.is_symlink() and not link.exists():
        link.unlink()
    if not link.exists():
        link.symlink_to(shared, target_is_directory=True)


def prepare(profile: Path, services: bool, kiosk: bool, widevine: Path, handheld: bool = False, drm: Sequence[str] = ()) -> None:
    """Make the profile ready to start; with ``drm``, the domains on which the owner accepted that Widevine plays."""
    Path(profile).mkdir(parents=True, exist_ok=True)
    write_preferences(profile, services, kiosk, drm)
    write_local_state(profile, handheld, bool(drm))
    clear_stale_lock(profile)
    link_widevine(profile, widevine)


def offer_extensions(profile: Path, wanted: Sequence[str], managed: Sequence[str]) -> Tuple[List[str], List[str]]:
    """Have Helium install the Chrome Web Store extensions ``wanted`` into ``profile``, and remove those of ``managed`` that are
    not; return the extensions newly offered and those withdrawn.

    At every start, Chromium installs each extension that the profile's ``External Extensions`` folder names with a
    file ``<ID>.json``, from the update address in it, here the Web Store's, which Helium fetches through its
    services, and it uninstalls the extension once the file has gone. An extension offered for the first time is
    pinned to the toolbar, where a controller reaches it; one the user then unpins stays unpinned. Files for other
    extensions are left alone.
    """
    folder = Path(profile) / EXTERNAL_EXTENSIONS
    offered, withdrawn = [], []
    for extension in managed:
        path = folder / f"{extension}.json"
        if extension in wanted and not path.exists():
            atomic_write_json(path, {"external_update_url": WEB_STORE_UPDATES})
            offered.append(extension)
        elif extension not in wanted and path.exists():
            path.unlink()
            withdrawn.append(extension)
    path = Path(profile) / "Default" / "Preferences"
    data = _load(path) if offered else None
    if data is not None:
        deep_merge(data, {"extensions": {}})
        pinned = data["extensions"].get("pinned_extensions")
        pinned = [extension for extension in pinned if isinstance(extension, str)] if isinstance(pinned, list) else []
        data["extensions"]["pinned_extensions"] = [*pinned, *(extension for extension in offered if extension not in pinned)]
        atomic_write_json(path, data, compact=True)
    return offered, withdrawn


def native_host(name: str, description: str, program: Path, extension: str) -> dict:
    """The manifest of the native messaging host ``name``, which runs ``program`` for the Chrome Web Store extension ``extension``."""
    return {"name": name, "description": description, "path": str(program), "type": "stdio",
            "allowed_origins": [f"chrome-extension://{extension}/"]}


def offer_native_hosts(profile: Path, hosts: Mapping[str, dict], wanted: Collection[str]) -> Tuple[List[str], List[str]]:
    """Let the extensions in ``profile`` reach those of the native messaging hosts ``hosts``, NonSteamApps' manifests by
    name, that are ``wanted``, and take the others away; return the hosts newly written and those withdrawn.

    Chromium on Linux finds a user data folder's own hosts in its ``NativeMessagingHosts`` folder, a manifest
    ``<name>.json`` for each, whose program it starts when an extension the manifest allows connects. A manifest
    that differs from the one wanted is written again. One that runs another program, as an app installed some
    other way writes, is taken away only by being replaced, and manifests of other hosts are left alone.
    """
    folder = Path(profile) / NATIVE_HOSTS
    written, withdrawn = [], []
    for name, manifest in hosts.items():
        path = folder / f"{name}.json"
        found = _load(path)
        if name in wanted:
            if found != manifest:
                atomic_write_json(path, manifest)
                written.append(name)
        elif found and found.get("path") == manifest["path"]:
            path.unlink()
            withdrawn.append(name)
    return written, withdrawn


def flags(profile: Path, url: str, kiosk: bool, game_mode: bool, factor: Optional[float], name: str, window: Optional[Tuple[int, int]] = None,
          extensions: Sequence[Path] = (), handheld: bool = False) -> List[str]:
    """Helium's arguments. ``window`` is the size, in device-independent pixels, that a browser window takes instead of
    being maximised, which gamescope ignores before 3.17.1, in SteamOS 3.10. ``extensions`` are folders of NonSteamApps' extensions, such as the
    focus outline, each loaded when present. On a ``handheld`` Steam Deck, pages get overlay scrollbars.
    """
    arguments = [
        f"--user-data-dir={profile}",
        f"--class={name}",
        "--no-first-run",
        "--no-default-browser-check",
        "--password-store=basic",
        "--hide-crash-restore-bubble",
        "--noerrdialogs",
        "--hide-fullscreen-exit-ui",
        "--enable-spatial-navigation",
        "--force-dark-mode",
        f"--enable-features={FEATURES},{OVERLAY_SCROLLBARS}" if handheld else f"--enable-features={FEATURES}",
        "--ozone-platform=x11" if game_mode else "--ozone-platform-hint=auto",
    ]
    if factor:
        arguments.append(f"--force-device-scale-factor={factor:g}")
    present = [str(folder) for folder in extensions if (Path(folder) / "manifest.json").is_file()]
    if present:
        arguments.append(f"--load-extension={','.join(present)}")
    if kiosk:
        arguments += [
            "--kiosk",
            "--autoplay-policy=no-user-gesture-required",
            "--deny-permission-prompts",
            "--disable-pinch",
            "--overscroll-history-navigation=0",
        ]
    elif window:
        arguments += ["--window-position=0,0", f"--window-size={window[0]},{window[1]}"]
    else:
        arguments.append("--start-maximized")
    return arguments + ([url] if url else [])
