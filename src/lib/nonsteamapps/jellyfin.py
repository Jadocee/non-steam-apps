"""Jellyfin Desktop's settings in each Steam account's profile: playback for a TV, sound for the device on HDMI, and
the TV remote's buttons.

Jellyfin Desktop keeps a profile's settings in ``jellyfin-desktop.conf`` in the profile's folder: JSON with a
``version``, 7 in 2.1.0, and ``sections`` holding every value, defaults included. It replaces a file of another version
with its defaults, so NonSteamApps writes into the file Jellyfin made, keeping its version, and starts a missing file
at version 7, as Jellyfin's own first save would. Each value in :data:`TV` and from :func:`sound` is set where it is
missing, still Jellyfin's default, or still what NonSteamApps last wrote, which ``nonsteamapps.json`` in the profile
records; a value changed in Jellyfin's settings stays, until an install sets them all again.

Jellyfin Desktop also reads key maps from the profile's ``inputmaps`` folder besides its own, and adds a map's actions
to those of every other map whose ``idmatcher`` matches the input. Its keyboard names a key as Qt does, so the TV
remote's coloured buttons, which ``cecd`` types as ``KEY_RED`` to ``KEY_BLUE`` and X turns into ``XF86Red`` to
``XF86Blue``, arrive as ``Red`` to ``Blue``. :func:`key_map` maps them, and the channel buttons, to actions Jellyfin's
own map for HDMI-CEC remotes uses.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Dict, List, Sequence, Tuple

from .fsutil import atomic_write_json, read_json
from .hdmiaudio import Plan

SETTINGS = "jellyfin-desktop.conf"
VERSION = 7
RECORD = "nonsteamapps.json"
KEY_MAP = Path("inputmaps") / "nonsteamapps-tv-remote.json"
Value = Tuple[str, str, object, object]
TV: Tuple[Value, ...] = (
    ("subtitles", "size", 42, -1),
    ("subtitles", "border_size", 4, -1),
    ("video", "cache", 500, 75),
    ("video", "allow_transcode_to_hevc", True, False),
    ("video", "prefer_transcode_to_h265", True, False),
    ("video", "hardwareDecoding", "enabled", "copy"),
)
PASSTHROUGH = ("ac3", "dts", "eac3", "dts-hd", "truehd")
REMOTE_KEYS = (
    ("Red", "cycle_subtitles"),
    ("Green", "cycle_audio"),
    ("Yellow", "step_backward"),
    ("Blue", "step_forward"),
    ("Channel Up", "step_forward"),
    ("Channel Down", "step_backward"),
)
_MISSING = object()


def sound(plan: Plan) -> Tuple[Value, ...]:
    """Jellyfin's audio settings for ``plan``, each with Jellyfin's default."""
    values: List[Value] = [("audio", "devicetype", plan.device, "basic"), ("audio", "channels", plan.channels, "2.0")]
    values += [("audio", f"passthrough.{codec}", codec in plan.passthrough, False) for codec in PASSTHROUGH]
    return tuple(values)


def _load(path: Path) -> object:
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        return _MISSING


def apply(folder: Path, values: Sequence[Value], force: bool = False) -> List[str]:
    """Set ``values`` in the profile at ``folder``; return the settings changed, as ``section.key``.

    Without ``force``, a value is set only where it is missing, what NonSteamApps last wrote, or Jellyfin's default
    where NonSteamApps never wrote it, so that a default chosen again in Jellyfin's settings stays. A file that is not
    Jellyfin's JSON is left alone.
    """
    path, record_path = Path(folder) / SETTINGS, Path(folder) / RECORD
    data = _load(path)
    if data is None:
        data = {"version": VERSION, "sections": {}}
    if not isinstance(data, dict) or not isinstance(data.setdefault("sections", {}), dict):
        return []
    known = read_json(record_path).get("settings")
    written: Dict[str, object] = known if isinstance(known, dict) else {}
    changed = []
    for section, key, value, default in values:
        name = f"{section}.{key}"
        entries = data["sections"].setdefault(section, {})
        if not isinstance(entries, dict):
            continue
        current, recorded = entries.get(key, _MISSING), written.get(name, _MISSING)
        if current == value:
            written[name] = value
            continue
        untouched = current is _MISSING or current == recorded or (recorded is _MISSING and current == default)
        if not force and not untouched:
            continue
        entries[key] = value
        written[name] = value
        changed.append(name)
    if changed:
        atomic_write_json(path, data)
    if written:
        atomic_write_json(record_path, {"settings": written})
    return changed


def key_map() -> Dict[str, object]:
    """NonSteamApps' key map for the TV remote's buttons that Jellyfin's own keyboard map leaves out."""
    return {"name": "NonSteamApps TV remote", "idmatcher": "Keyboard.*", "mapping": dict(REMOTE_KEYS)}


def place_key_map(folder: Path) -> bool:
    """Write :func:`key_map` into the profile at ``folder``; return whether it changed."""
    return atomic_write_json(Path(folder) / KEY_MAP, key_map())
