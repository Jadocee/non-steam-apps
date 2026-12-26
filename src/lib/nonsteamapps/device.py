"""Which device NonSteamApps runs on: a Steam Machine, a Steam Deck, a Steam Frame or another PC.

They are told apart as SteamOS Manager tells them apart. Most have DMI tables from their firmware, which name the maker
and the board: with ``Valve`` as the maker, the Steam Machine's board is ``Fremont``, and the Steam Deck's ``Jupiter``,
the LCD model, or ``Galileo``, the OLED one. The Steam Frame has a device tree instead, which names its processor and
holds Valve's board revision, and its SteamOS calls itself the ``vr`` variant, by which Valve's development kit knows it.
Any other machine is a PC, which NonSteamApps treats as it treats the Steam Machine.

On a Steam Deck and a Steam Frame, which run on a battery and sleep whenever they are put down, the apps stay open while
it sleeps, unless ``CLOSE_BEFORE_SLEEP`` names them (see :mod:`sleepwatch`).

A Steam Frame's processor is an ARM64 one, so an app that is built only for x86-64 is not for it (see
:meth:`apps.App.runs_on`).

On a Steam Deck:

- an app that needs more than a Steam Deck has, as Eden-NX2 does, is not offered by the installer (see
  :attr:`apps.App.needs`);
- KytyPS5 keeps its own 1280×720, which runs faster there than the 1080p it gets on a TV (see :class:`apps.KytyGlobal`);
- Helium is scaled for its screen in Game Mode (see :func:`display.scale`), with Spacious controls and overlay
  scrollbars for its touchscreen (see :mod:`browser`), and so are the other apps laid out for a desktop's
  screen, such as Element, VLC, Files and the emulators' windows (see :attr:`apps.TvScale.handheld`).

chiaki-ng streams in HDR on a device whose screen can show it (see :attr:`Device.hdr`).

Each device also has a tag of its own (see :func:`tag`), which puts its apps' links, and so their shortcuts' app
IDs, apart from another device's: Steam treats shortcuts with the same app ID on two devices of one account as one
app, which it may then offer only to stream from the other device.
"""

from __future__ import annotations

import functools
import hashlib
import hmac
import os
import platform
import socket
from dataclasses import dataclass
from pathlib import Path
from typing import Dict

DMI = Path("/sys/class/dmi/id")
DEVICE_TREE = Path("/proc/device-tree")
VARIABLE = "NONSTEAMAPPS_DMI"
DEVICE_TREE_VARIABLE = "NONSTEAMAPPS_DEVICE_TREE"
PROCESSOR_VARIABLE = "NONSTEAMAPPS_PROCESSOR"
MACHINE_ID = Path("/etc/machine-id")
MACHINE_ID_VARIABLE = "NONSTEAMAPPS_MACHINE_ID"
TAG_KEY = b"nonsteamapps device tag"
VALVE = "Valve"
STEAM_MACHINE = "Steam Machine"
STEAM_DECK = "Steam Deck"
STEAM_FRAME = "Steam Frame"
FRAME_BOARD = "Deckard"
FRAME_PROCESSOR = "qcom,sm8650"
FRAME_VARIANT = "vr"
BOARDS = {"Fremont": STEAM_MACHINE, "Jupiter": STEAM_DECK, "Galileo": STEAM_DECK, FRAME_BOARD: STEAM_FRAME}
HDR_BOARDS = ("Fremont", "Galileo")
X86_64, ARM64 = "x86_64", "aarch64"
PROCESSORS = {X86_64: "x86-64", ARM64: "ARM64"}


@dataclass(frozen=True)
class Device:
    """The device, by the ``board`` its firmware names, where Valve makes it, empty for any other PC, and its kind of
    ``processor``, as Linux names it."""

    board: str = ""
    processor: str = X86_64

    @property
    def name(self) -> str:
        return BOARDS.get(self.board, "PC")

    @property
    def processor_name(self) -> str:
        return PROCESSORS.get(self.processor, self.processor)

    @property
    def steam_deck(self) -> bool:
        return self.name == STEAM_DECK

    @property
    def frame(self) -> bool:
        return self.name == STEAM_FRAME

    @property
    def portable(self) -> bool:
        """Whether the device runs on a battery and sleeps whenever it is put down."""
        return self.steam_deck or self.frame

    @property
    def tv(self) -> bool:
        """Whether the device can show its picture on a TV, as all but the Steam Frame can."""
        return not self.frame

    @property
    def hdr(self) -> bool:
        """Whether the device can show HDR: the Steam Deck OLED on its own screen, and the Steam Machine on a TV that can.

        A screen that cannot still shows an HDR stream, which the app then maps to its range.
        """
        return self.board in HDR_BOARDS


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return ""


def release() -> Dict[str, str]:
    """What the system says of itself in ``/etc/os-release``, or nothing where it says nothing."""
    try:
        return platform.freedesktop_os_release()
    except OSError:
        return {}


def _board(dmi: Path, tree: Path) -> str:
    """The name of the board, where it is one of Valve's, or ``""``."""
    if (dmi / "sys_vendor").exists():
        named = [_read(dmi / name) for name in ("board_name", "product_name")] if _read(dmi / "sys_vendor") == VALVE else []
        return next((board for board in named if board in BOARDS), "")
    frame = FRAME_PROCESSOR in _read(tree / "compatible").split("\0") and (tree / "board-info" / "board_revision").exists()
    return FRAME_BOARD if frame or release().get("VARIANT_ID") == FRAME_VARIANT else ""


def detect(dmi: Path = DMI, tree: Path = DEVICE_TREE, processor: str = "") -> Device:
    """The device, as the DMI tables in the folder ``dmi`` describe it, or the device tree in ``tree`` where there are none."""
    processor = (processor or platform.machine()).lower()
    return Device(_board(Path(dmi), Path(tree)), {"amd64": X86_64, "arm64": ARM64}.get(processor, processor))


@functools.lru_cache(maxsize=None)
def current() -> Device:
    """This device, read once; ``NONSTEAMAPPS_DMI`` and ``NONSTEAMAPPS_DEVICE_TREE`` name other folders to read, and
    ``NONSTEAMAPPS_PROCESSOR`` another processor, as the tests do."""
    return detect(Path(os.environ.get(VARIABLE) or DMI), Path(os.environ.get(DEVICE_TREE_VARIABLE) or DEVICE_TREE),
                  os.environ.get(PROCESSOR_VARIABLE, ""))


def device_tag(identity: str) -> str:
    """Eight hexadecimal digits for the device ``identity`` names, from a hash keyed for NonSteamApps alone, as systemd asks
    of a stable ID taken from its machine ID: the link's path, which holds it, reaches the account's other devices."""
    return hmac.new(TAG_KEY, identity.encode("utf-8"), hashlib.sha256).hexdigest()[:8]


def tag() -> str:
    """This device's tag (see :func:`device_tag`), from systemd's machine ID, which is set once, as the system is
    installed or first starts, so that NonSteamApps' reinstalls keep it, or from the host name where it cannot be read;
    ``NONSTEAMAPPS_MACHINE_ID`` names another file to read the machine ID from, as the tests do."""
    identity = _read(Path(os.environ.get(MACHINE_ID_VARIABLE) or MACHINE_ID))
    return device_tag(identity or f"host:{socket.gethostname()}")
