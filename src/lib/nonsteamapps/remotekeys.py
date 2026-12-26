"""Type the TV remote's buttons on a keyboard of NonSteamApps' own, each as one short press.

On SteamOS, Valve's ``cecd`` reads the TV's remote over HDMI-CEC and types its buttons on a virtual keyboard: it presses
a key on the TV's ``<User Control Pressed>`` and lets it go on its ``<User Control Released>``, a tenth of a second or
more later. In Game Mode a key held that long can stay pressed for good. The button that ends Steam's screensaver over
an app is pressed in Steam's window; Steam puts the app back in front, and gamescope hands the keyboard to the app, on
an X server of its own, so the release goes there. Xwayland marks the key as up on Steam's server without telling
Steam's window, whose page then moves its focus on 20 times a second, with the navigation sound, until another key
reaches it. An app that repeats a held key by itself, as Jellyfin does, can be left so when Steam comes to the front.

So the user service :data:`UNIT`, which starts with ``cecd``, types the buttons itself. It follows ``cecd``'s
``ReceivedMessage`` signals, which carry the time the kernel received each message, and types the key ``cecd`` maps a
button to as pressed and let go at once (see :meth:`Keyboard.tap`), so that no key is down when the keyboard moves. A
button held on the TV types its key again and again only where that moves something (see :class:`Keys`). Meanwhile ``cecd``'s
keyboard types nothing: a fragment of its configuration maps every UI command to key 0, which the kernel never passes
on. That leaves ``cecd``'s ``uinput`` setting alone, which SteamOS Manager reads back as Steam's setting for the remote,
and writes again with each of its changes. The fragment is a link in ``cecd/config.d`` to a file in the session's
runtime folder, so that ``cecd``'s own keys come back with the next session, even if the service never stopped cleanly.
While Steam's setting leaves ``cecd`` without its keyboard, the service types nothing either.

The service also logs each press and release the TV sends, and each message that wakes, switches or turns off the TV,
with how long it took to arrive, and each ``MakeActive`` and ``Wake`` call on the session bus, which
``nonsteamapps remote-log`` shows with ``cecd``'s own log. ``cecd`` 0.3.0 reads no message for about 2 seconds while it
wakes the TV, so what the TV sends meanwhile arrives late, and lets go of its device for good once more than 16 wakes wait
(see :meth:`Remote.look_again`).
"""

from __future__ import annotations

import fcntl
import os
import select
import signal
import struct
import sys
import threading
import time
from pathlib import Path
from typing import Callable, Dict, Iterable, Mapping, Optional, Tuple

from . import __version__, appmenu, cecwatch, inputs, systemd
from .config import Paths, xdg_dir
from .fsutil import atomic_write_bytes


UNIT = "nonsteamapps-remote"
CECD_UNIT = "cecd.service"
SETTING = "REMOTE_KEYBOARD"
HELD_WITHIN = 550_000_000
STEPS_AFTER = 350_000_000
STEP = 105_000_000
SOONEST_END = 150_000_000
TAP_GAP = 0.02
PAUSE = 60_000_000_000
FOCUS_MOVES = 2.0
GONE_WITHIN = 2_000_000_000
STARTED_AGAIN_FOR = 600.0
DEV = Path("/dev")
FRAGMENT = Path("cecd") / "config.d" / "999-nonsteamapps-keyboard.toml"
RUNTIME_FILE = Path("nonsteamapps") / "cecd-keyboard.toml"
STARTED_AGAIN = Path("nonsteamapps") / "cecd-started-again"
UINPUT = Path("/dev/uinput")
DAEMON = "com.steampowered.CecDaemon1.Daemon1"
MONITORING = "org.freedesktop.DBus.Monitoring"
PROPERTIES_MATCH = (f"type='signal',sender='{cecwatch.SERVICE}',interface='{appmenu.PROPERTIES}',member='PropertiesChanged',"
                    f"path='{cecwatch.DAEMON_PATH}'")
REMOVED_MATCH = f"type='signal',sender='{cecwatch.SERVICE}',interface='org.freedesktop.DBus.ObjectManager',member='InterfacesRemoved'"
MONITORED = ("type='method_call',member='MakeActive'", f"type='method_call',interface='{DAEMON}',member='Wake'")
EV_SYN, EV_KEY, SYN_REPORT = 0, 1, 0
UI_SET_EVBIT, UI_SET_KEYBIT, UI_DEV_SETUP, UI_DEV_CREATE, UI_DEV_DESTROY = 0x40045564, 0x40045565, 0x405C5503, 0x5501, 0x5502
BUS_CEC = 0x1E
FALLBACK_NAME = "cecd remote"
EVENT = struct.Struct("llHHi")
SETUP = struct.Struct("HHHH80sI")
PRESSED, RELEASED, VENDOR_RELEASED = 0x44, 0x45, 0x8B
COMMANDS: Dict[int, Tuple[str, ...]] = {
    0x00: ("select", "ok"), 0x01: ("up",), 0x02: ("down",), 0x03: ("left",), 0x04: ("right",), 0x05: ("right-up",),
    0x06: ("right-down",), 0x07: ("left-up",), 0x08: ("left-down",), 0x09: ("device-root-menu",), 0x0A: ("device-setup-menu",),
    0x0B: ("contents-menu",), 0x0C: ("favorite-menu",), 0x0D: ("back", "exit"), 0x10: ("media-top-menu",),
    0x11: ("media-context-sensitive-menu",), 0x1D: ("number-entry-mode",), 0x1E: ("11",), 0x1F: ("12",), 0x20: ("0", "10"),
    **{0x21 + number: (str(number + 1),) for number in range(9)},
    0x2A: ("dot",), 0x2B: ("enter",), 0x2C: ("clear",), 0x2F: ("next-favorite",), 0x30: ("channel-up",),
    0x31: ("channel-down",), 0x32: ("previous-channel",), 0x33: ("sound-select",), 0x34: ("input-select",),
    0x35: ("display-information",), 0x36: ("help",), 0x37: ("page-up",), 0x38: ("page-down",), 0x40: ("power",),
    0x41: ("volume-up",), 0x42: ("volume-down",), 0x43: ("mute",), 0x44: ("play",), 0x45: ("stop",), 0x46: ("pause",),
    0x47: ("record",), 0x48: ("rewind",), 0x49: ("fast-forward",), 0x4A: ("eject",), 0x4B: ("skip-forward",),
    0x4C: ("skip-backward",), 0x4D: ("stop-record",), 0x4E: ("pause-record",), 0x50: ("angle",), 0x51: ("sub-picture",),
    0x52: ("video-on-demand",), 0x53: ("electronic-program-guide",), 0x54: ("timer-programming",),
    0x55: ("initial-configuration",), 0x56: ("select-broadcast-type",), 0x57: ("select-sound-presentation",),
    0x58: ("audio-description",), 0x59: ("internet",), 0x5A: ("3d-mode",), 0x60: ("play-function",),
    0x61: ("pause-play-function",), 0x62: ("record-function",), 0x63: ("pause-record-function",), 0x64: ("stop-function",),
    0x65: ("mute-function",), 0x66: ("restore-volume-function",), 0x67: ("tune-function",), 0x68: ("select-media-function",),
    0x69: ("select-av-input-function",), 0x6A: ("select-audio-input-function",), 0x6B: ("power-toggle-function",),
    0x6C: ("power-off-function",), 0x6D: ("power-on-function",), 0x71: ("f1", "blue"), 0x72: ("f2", "red"),
    0x73: ("f3", "green"), 0x74: ("f4", "yellow"), 0x75: ("f5",), 0x76: ("data",),
}
MOVING = frozenset({*range(0x01, 0x09), 0x37, 0x38, 0x48, 0x49})
COUNTED = frozenset({0x30, 0x31, 0x41, 0x42})
WITH_OPERANDS = frozenset({0x56, 0x57, 0x60, 0x67, 0x68, 0x69, 0x6A})
OPCODES = {
    0x04: "Image View On", 0x36: "Standby", 0x80: "Routing Change", 0x81: "Routing Information", 0x82: "Active Source",
    0x85: "Request Active Source", 0x86: "Set Stream Path", 0x8A: "Vendor Remote Button Down", 0x9D: "Inactive Source",
}
LOGGED = frozenset({PRESSED, RELEASED, VENDOR_RELEASED, *OPCODES})


def fragment() -> str:
    """The fragment of ``cecd``'s configuration that maps every UI command, by each of its names, to key 0.

    ``cecd`` merges its configuration files key by key, so a later file can change a mapping but not remove it; mapping
    every name, aliases included, leaves no file's key for any command.
    """
    lines = [f"# NonSteamApps: cecd's keyboard types nothing while {UNIT}.service types the TV remote's keys", "[mappings]"]
    lines += [f'"{name}" = 0' for names in COMMANDS.values() for name in names]
    return "\n".join(lines) + "\n"


def button(operands: bytes) -> bytes:
    """The UI command a press's ``operands`` stand for, as ``cecd`` maps it: its first byte, with the rest only for a
    command that takes an operand of its own, such as ``play-function``."""
    return bytes(operands) if operands[:1] and operands[0] in WITH_OPERANDS else bytes(operands[:1])


def command_name(pressed: bytes) -> str:
    names = COMMANDS.get(pressed[0]) if pressed else None
    return f"{names[0]}{' ' + pressed[1:].hex(' ') if len(pressed) > 1 else ''}" if names else pressed.hex(" ") or "nothing"


def _milliseconds(nanoseconds: int) -> int:
    return max(0, nanoseconds) // 1_000_000


class Keys:
    """The TV remote's buttons, typed on ``keyboard`` as whole presses, none of which is ever left down.

    While a button is held, a TV sends its press again every 80 to 570 milliseconds, and many send no release after it.
    The same button within :data:`HELD_WITHIN` of its last press, with no release between, is therefore one that is
    held, as Linux's own CEC input counts it. What a held button types depends on what it does:

    - one of :data:`MOVING`, the arrows and the like, types its key with each of the TV's presses and, once it is held
      for :data:`STEPS_AFTER`, by itself every :data:`STEP`, as a key held on a keyboard would. That lasts until its
      release, another button, or a silence longer than the TV's own pace, whichever comes first;
    - one of :data:`COUNTED`, for the volume and the channel, types its key with each of the TV's presses;
    - any other, such as OK or Back, types its key once.

    A repeat that ``cecd`` passes on too late is of a button let go long ago, and types nothing. Times are nanoseconds
    of the monotonic clock, by which the kernel times CEC messages.
    """

    def __init__(self, keyboard, mapping: Mapping[bytes, int]) -> None:
        self.keyboard, self.mapping = keyboard, dict(mapping)
        self.enabled = True
        self.last: Optional[Tuple[bytes, int]] = None
        self.since = self.typed = 0
        self.stepping: Optional[int] = None
        self.next = self.until = 0

    def press(self, operands: bytes, sent: int, now: int) -> str:
        """Type a press the TV sent at ``sent``, which arrived ``now``; return what became of it, for the log."""
        pressed = button(operands)
        pace = sent - self.last[1] if self.last is not None and self.last[0] == pressed else -1
        held = 0 <= pace <= HELD_WITHIN
        late = held and now - sent > HELD_WITHIN
        self.last = (pressed, sent)
        if not held or late or not self.enabled:
            self.stepping = None
        if not held:
            self.since, self.typed = sent, 0
        if not self.enabled:
            return "not typed, as SteamOS's setting leaves the remote's keys off"
        key = self.mapping.get(pressed)
        if not key:
            return "no key"
        if late:
            return "a repeat that came too late, so not typed"
        if held and pressed[0] not in MOVING | COUNTED:
            return "still held, so not typed again"
        if held and pressed[0] in MOVING and sent - self.since >= STEPS_AFTER:
            self.until = sent + min(HELD_WITHIN, max(SOONEST_END, pace * 13 // 10))
            if self.stepping is None:
                self.stepping, self.next = key, now + STEP
                self._tap(key)
            return f"still held, so typing key {key} until it is let go"
        self._tap(key)
        return f"typed key {key}"

    def _tap(self, key: int) -> None:
        self.keyboard.tap(key)
        self.typed += 1

    def _stop(self) -> str:
        """Stop typing the key of a held button by itself; return how often it was typed in all, for the log, or nothing."""
        key, self.stepping = self.stepping, None
        return "" if key is None else f"key {key} typed {self.typed} times in all"

    def release(self) -> str:
        """The TV's button is up again: return what :meth:`_stop` says."""
        self.last = None
        return self._stop()

    def step(self, now: int) -> str:
        """Type the key of the button held again, when it is time to, or stop once the TV has fallen silent and return
        what :meth:`_stop` says."""
        if self.stepping is None or now < min(self.next, self.until):
            return ""
        if now >= self.until:
            return self._stop()
        self.next = now + STEP
        self._tap(self.stepping)
        return ""

    def wait(self, now: int) -> Optional[float]:
        """The seconds until :meth:`step` has something to do, or ``None`` while no button is held."""
        return None if self.stepping is None else max(0, min(self.next, self.until) - now) / 1e9


def event(kind: int, code: int, value: int) -> bytes:
    """An input event, as ``uinput`` reads one; the kernel gives it its time."""
    return EVENT.pack(0, 0, kind, code, value)


def setup(name: str, ids: Tuple[int, int, int, int]) -> bytes:
    """``uinput``'s ``struct uinput_setup`` for a keyboard named ``name``, with ``ids`` (bus, vendor, product, version)."""
    return SETUP.pack(*ids, name.encode("utf-8")[:79], 0)


class Keyboard:
    """A virtual keyboard made through ``/dev/uinput``, with the keys ``codes`` and no repeat of its own, as ``cecd``'s."""

    def __init__(self, codes: Iterable[int], name: str, ids: Tuple[int, int, int, int], path: Path = UINPUT) -> None:
        self.fd = os.open(path, os.O_WRONLY | os.O_NONBLOCK | os.O_CLOEXEC)
        self.free = 0.0
        try:
            fcntl.ioctl(self.fd, UI_SET_EVBIT, EV_KEY)
            for code in sorted(set(codes)):
                fcntl.ioctl(self.fd, UI_SET_KEYBIT, code)
            fcntl.ioctl(self.fd, UI_DEV_SETUP, setup(name, ids))
            fcntl.ioctl(self.fd, UI_DEV_CREATE)
        except OSError:
            os.close(self.fd)
            raise

    def tap(self, code: int) -> None:
        """Press the key ``code`` and let it go in one write. gamescope then reads both together, before it can give the
        keyboard to another window, which would leave the key pressed for the one that had it. SDL and Qt take a press
        that follows a release of the same key at once for the key's own repeat, so taps are :data:`TAP_GAP` seconds
        apart."""
        time.sleep(max(0.0, self.free - time.monotonic()))
        sync = event(EV_SYN, SYN_REPORT, 0)
        os.write(self.fd, event(EV_KEY, code, 1) + sync + event(EV_KEY, code, 0) + sync)
        self.free = time.monotonic() + TAP_GAP

    def close(self) -> None:
        try:
            fcntl.ioctl(self.fd, UI_DEV_DESTROY)
        except OSError:
            pass
        os.close(self.fd)


def cecd_keyboard(devices: Path = inputs.DEVICES) -> Tuple[str, Tuple[int, int, int, int]]:
    """The name and IDs of ``cecd``'s keyboard, for NonSteamApps' own to copy, so that what tells the remote's keyboard
    by them still does."""
    for keyboard in inputs.keyboards(devices):
        if keyboard.name.startswith("cecd ") and keyboard.ids[0] == BUS_CEC:
            return keyboard.name, keyboard.ids
    return FALLBACK_NAME, (BUS_CEC, 0, 0, 0)


def config_home(environ: Mapping[str, str]) -> Path:
    home = Path(environ.get("HOME") or Path.home())
    return xdg_dir(environ, "XDG_CONFIG_HOME", home, ".config")


def runtime_dir(environ: Mapping[str, str]) -> Optional[Path]:
    value = environ.get("XDG_RUNTIME_DIR", "")
    return Path(value) if os.path.isabs(value) else None


def _ours(link: Path) -> bool:
    return link.is_symlink() and os.readlink(link).endswith(f"/{RUNTIME_FILE}")


def silence(home: Path, runtime: Path) -> bool:
    """Link :func:`fragment`, in ``runtime``, into ``cecd``'s configuration under ``home``; return ``False`` where a file
    that is not NonSteamApps' link is in the way."""
    link, target = Path(home) / FRAGMENT, Path(runtime) / RUNTIME_FILE
    if (link.exists() or link.is_symlink()) and not _ours(link):
        return False
    atomic_write_bytes(target, fragment().encode("utf-8"))
    target.parent.chmod(0o700)
    if _ours(link) and os.readlink(link) == str(target):
        return True
    link.parent.mkdir(parents=True, exist_ok=True)
    temporary = link.with_name(f".{link.name}.{os.getpid()}")
    temporary.unlink(missing_ok=True)
    temporary.symlink_to(target)
    os.replace(temporary, link)
    return True


def unsilence(home: Path) -> bool:
    """Remove the link :func:`silence` made and the file it leads to; return whether there was a link."""
    link = Path(home) / FRAGMENT
    if not _ours(link):
        return False
    target = Path(os.readlink(link))
    link.unlink()
    target.unlink(missing_ok=True)
    return True


def _sender(initiator: int) -> str:
    return {cecwatch.TV: "TV", cecwatch.AUDIO_SYSTEM: "audio system"}.get(initiator, f"device {initiator:x}")


def called(message: appmenu.Message) -> Optional[str]:
    """A line for the log about a ``MakeActive`` or ``Wake`` call seen on the session bus, or ``None`` for another message."""
    if message.kind != appmenu.METHOD_CALL:
        return None
    member = message.fields.get(appmenu.MEMBER)
    if member == "MakeActive":
        return "MakeActive: SteamOS Manager was asked to make the Steam Machine the TV's active source, for which it has cecd wake the TV"
    if member == "Wake" and message.fields.get(appmenu.INTERFACE) == DAEMON:
        return "Wake: cecd was asked to wake the TV, and reads no message from the TV until it is done"
    return None


def let_go(message: appmenu.Message) -> Optional[str]:
    """The object path of the HDMI-CEC device ``cecd`` says it has let go of, ``…/Devices/Cec0`` for ``/dev/cec0``, or ``None`` for
    another message."""
    if message.fields.get(appmenu.MEMBER) != "InterfacesRemoved":
        return None
    reader = appmenu.Reader(message.body)
    try:
        path, interfaces = reader.string(), reader.strings()
    except appmenu.UNREADABLE:
        return None
    return path if cecwatch.DEVICE in interfaces else None


def _call(connection: appmenu.Connection, member: str) -> appmenu.Message:
    return connection.call(cecwatch.SERVICE, cecwatch.DAEMON_PATH, cecwatch.CONFIG, member, flags=appmenu.NO_AUTO_START)


def monitor(address: str, log: Callable[[str], None]) -> Optional[appmenu.Connection]:
    """A connection that sees the ``MakeActive`` and ``Wake`` calls on the bus at ``address``, or ``None`` where the bus
    lets this program watch no calls."""
    try:
        connection = appmenu.Connection(address)
    except (OSError, *appmenu.UNREADABLE) as exc:
        log(f"cannot follow MakeActive and Wake calls: {exc}")
        return None
    try:
        connection.call(appmenu.BUS, appmenu.BUS_PATH, MONITORING, "BecomeMonitor", "asu", MONITORED, 0)
        return connection
    except (OSError, *appmenu.UNREADABLE) as exc:
        log(f"cannot follow MakeActive and Wake calls: {exc}")
        connection.close()
        return None


class Remote:
    """What the service holds while it types the remote's keys: its connection to ``cecd`` and its keyboard."""

    def __init__(self, connection: appmenu.Connection, home: Path, runtime: Path, make_keyboard: Callable[..., object],
                 devices: Path, log: Callable[[str], None]) -> None:
        self.connection, self.home, self.runtime = connection, home, runtime
        self.make_keyboard, self.devices, self.log = make_keyboard, devices, log
        self.keyboard = None
        self.keys: Optional[Keys] = None
        self.lost: Dict[str, int] = {}
        self.recheck = False
        self.heard, self.slept = time.monotonic_ns(), slept()

    def reload(self) -> None:
        _call(self.connection, "Reload")

    def take_over(self) -> bool:
        """Make a keyboard with the keys ``cecd`` maps, then silence ``cecd``'s; return whether the keys are now NonSteamApps'.

        What ``cecd`` received before it answers the reload, it has typed itself. Where it does not take the fragment, that is
        removed again and the keys stay ``cecd``'s.
        """
        mapping = {pressed: key for pressed, key in (cecwatch.mappings(self.connection) or {}).items() if key}
        if not mapping:
            self.log("cecd maps no button of the TV's remote to a key, so there is nothing to type")
            return False
        name, ids = cecd_keyboard(self.devices)
        try:
            keyboard = self.make_keyboard(mapping.values(), name, ids)
        except OSError as exc:
            self.log(f"cannot make a keyboard through {UINPUT}, so the remote's keys stay cecd's: {exc}")
            return False
        if not silence(self.home, self.runtime):
            self.log(f"{self.home / FRAGMENT} is a file of yours, not NonSteamApps' link, so the remote's keys stay cecd's")
            keyboard.close()
            return False
        try:
            self.reload()
            self.connection.pending = [message for message in self.connection.pending if not cecwatch.received(message)]
            silenced = cecwatch.mappings(self.connection)
        except (OSError, *appmenu.UNREADABLE) as exc:
            self.log(f"cecd could not read NonSteamApps' fragment: {exc}")
            silenced = None
        if not silenced or any(silenced.values()):
            self.log("cecd still types the remote's keys itself, so they stay cecd's")
            self.give_back()
            keyboard.close()
            return False
        if self.keyboard is not None:
            self.keyboard.close()
        self.keyboard, self.keys = keyboard, Keys(keyboard, mapping)
        self.keys.enabled = self._switched_on()
        self.log(f"NonSteamApps {__version__} types the TV remote's buttons on {name!r}, each pressed and let go at once; cecd's keyboard types nothing meanwhile"
                 + ("" if self.keys.enabled else ", and while SteamOS's setting leaves the remote's keys off, neither does this one"))
        return True

    def _switched_on(self) -> bool:
        try:
            return cecwatch.switched_on(self.connection) is not False
        except (OSError, *appmenu.UNREADABLE):
            return True

    def check(self) -> bool:
        """Follow a change of ``cecd``'s configuration: Steam's setting for the remote, or mappings of its own again,
        which are taken over afresh; return ``False`` once the keys are ``cecd``'s again."""
        self.recheck = False
        try:
            mapping = cecwatch.mappings(self.connection)
        except (OSError, *appmenu.UNREADABLE):
            return True
        if mapping and any(mapping.values()):
            self.log("cecd types the remote's keys itself again, as its configuration changed; taking them over afresh")
            self.give_back(reload=False)
            return self.take_over()
        enabled = self._switched_on()
        if enabled != self.keys.enabled:
            self.keys.enabled = enabled
            self.log("SteamOS's setting turned the remote's keys " + ("on" if enabled else "off"))
        return True

    def give_back(self, reload: bool = True) -> None:
        """Remove NonSteamApps' fragment where it is linked in, as one a service that never stopped cleanly left, and
        have ``cecd`` read its configuration again when ``reload``, so that its keys are its own."""
        if unsilence(self.home) and reload:
            try:
                self.reload()
            except (OSError, *appmenu.UNREADABLE) as exc:
                self.log(f"cecd could not reload: {exc}")

    def close(self) -> None:
        if self.keyboard is not None:
            self.keyboard.close()
            self.keyboard = None
        self.give_back()

    def handle(self, message: appmenu.Message, now: int) -> None:
        if message.kind != appmenu.SIGNAL:
            return
        interface, member = message.fields.get(appmenu.INTERFACE), message.fields.get(appmenu.MEMBER)
        if interface == appmenu.PROPERTIES and member == "PropertiesChanged":
            try:
                self.recheck = self.recheck or appmenu.Reader(message.body).string() == cecwatch.CONFIG
            except appmenu.UNREADABLE:
                pass
            return
        lost = let_go(message)
        if lost:
            self.lost[lost] = now + GONE_WITHIN
            return
        found = cecwatch.received(message)
        line = self.received(found[0], found[2], found[3], now) if found else None
        if line:
            self.log(line)

    def received(self, initiator: int, sent: int, data: bytes, now: int) -> Optional[str]:
        """Type what the TV sent at ``sent``, which arrived ``now``, and return a line for the log about it: about the
        remote's buttons, and the messages that wake, switch or turn off the TV, which cecd's wait can also hold back,
        but not the TV's routine questions, such as its power status every few seconds."""
        if not data or data[0] not in LOGGED:
            return None
        late = f"{_milliseconds(now - sent)} ms on the way"
        opcode = data[0]
        if opcode == PRESSED and len(data) > 1:
            done = self.keys.press(data[1:], sent, now)
            return f"{_sender(initiator)} pressed {command_name(button(data[1:]))} ({data.hex(' ')}), {late}: {done}{self._after_a_pause(sent)}"
        if opcode in (RELEASED, VENDOR_RELEASED):
            ended = self.keys.release()
            return f"{_sender(initiator)} let go ({data.hex(' ')}), {late}" + (f": {ended}" if ended else "")
        return f"{_sender(initiator)} sent {OPCODES.get(opcode, 'a message')} ({data.hex(' ')}), {late}"

    def _after_a_pause(self, sent: int) -> str:
        """For the log, about a press at ``sent`` that may wake the screen: how long the last one is ago, how long the
        machine slept meanwhile, and which keys are down on any keyboard then, as that of the Steam Machine itself can
        keep one down after a sleep."""
        sleeping = slept()
        asleep, pause = sleeping - self.slept, sent - self.heard + sleeping - self.slept
        self.heard, self.slept = sent, sleeping
        if pause < PAUSE:
            return ""
        threading.Thread(target=self._note_the_focus, daemon=True).start()
        return (f"; the first for {span(pause)}" + (f", of which the machine slept {span(asleep)}" if asleep > 1_000_000_000 else "")
                + f"; {inputs.held()}")

    def wait(self, now: int) -> Optional[float]:
        """The seconds until a held button's key is typed again or :meth:`look_again` is due, or ``None`` while neither is."""
        waits = [max(0, due - now) / 1e9 for due in self.lost.values()]
        typing = self.keys.wait(now)
        return min(waits if typing is None else [typing, *waits], default=None)

    def look_again(self, now: int) -> None:
        """Start ``cecd`` again where a device it let go of is still there :data:`GONE_WITHIN` later, and not ``cecd``'s again.

        ``cecd`` 0.3.0 does so for good once Steam has had it wake the TV too often in a row, and the TV's remote, Steam's
        waking of the TV and its volume are dead until ``cecd`` starts again. A device that was unplugged is gone by then,
        and one that came back by itself, as an adapter does after a sleep, ``cecd`` has taken again. ``cecd`` is started
        again once in :data:`STARTED_AGAIN_FOR` seconds at most; a device lost sooner waits for the rest of them. This
        service starts again with ``cecd``, and systemd counts that start as well (see :func:`install`).
        """
        for lost in [lost for lost, due in self.lost.items() if due <= now]:
            del self.lost[lost]
            device = DEV / lost.rpartition("/")[2].lower()
            if not device.exists() or cecwatch.physical_address(self.connection, lost) is not None:
                continue
            started = self.runtime / STARTED_AGAIN
            since = time.time() - started.stat().st_mtime if started.exists() else STARTED_AGAIN_FOR
            if 0 <= since < STARTED_AGAIN_FOR:
                left = int((STARTED_AGAIN_FOR - since + 1) * 1e9)
                self.lost[lost] = now + left
                self.log(f"cecd let go of {device} again, and is started again in {span(left)}. To do so now, run: systemctl --user restart {CECD_UNIT}")
                continue
            started.touch()
            self.log(f"cecd let go of {device}, though it is still there, so cecd is started again")
            systemd.succeeds("reset-failed", f"{UNIT}.service")
            systemd.succeeds("--no-block", "try-restart", CECD_UNIT)
            self.lost.clear()
            return

    def _note_the_focus(self) -> None:
        """Log what the keyboards type in just after a press that may end the screensaver, and once it is gone: Steam's
        own windows and an app's are on different displays, and gamescope moves the keyboards from one to the other."""
        before = inputs.focus(self.runtime)
        if before:
            time.sleep(FOCUS_MOVES)
            after = inputs.focus(self.runtime)
            self.log(before if after == before else f"{before}; {FOCUS_MOVES:.0f} s later, {after}")


def slept() -> int:
    """How long the machine has slept since it started, in nanoseconds."""
    return time.clock_gettime_ns(time.CLOCK_BOOTTIME) - time.clock_gettime_ns(time.CLOCK_MONOTONIC)


def span(nanoseconds: int) -> str:
    minutes, seconds = divmod(nanoseconds // 1_000_000_000, 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours} h {minutes} min" if hours else f"{minutes} min" if minutes else f"{seconds} s"


def serve(stop: int, environ: Mapping[str, str] = os.environ, log: Callable[[str], None] = print,
          make_keyboard: Callable[..., object] = Keyboard, devices: Path = inputs.DEVICES, ready: Callable[[], None] = lambda: None) -> int:
    """Type the TV remote's keys until the file descriptor ``stop`` has something to read; return the service's exit status.

    Where it cannot take the keys over, it leaves them to ``cecd`` and returns 0, so that systemd does not start it
    again; it returns 1 when it loses the bus or its keyboard, so that systemd does. ``ready()`` is called once it types
    them.
    """
    address, runtime, home = appmenu.session_bus(environ), runtime_dir(environ), config_home(environ)
    if not address or runtime is None:
        log("there is no session bus or runtime folder, so the remote's keys stay cecd's")
        return 0
    try:
        connection = appmenu.Connection(address, timeout=5.0)
    except (OSError, *appmenu.UNREADABLE) as exc:
        log(f"cannot reach the session bus: {exc}")
        return 1
    remote = Remote(connection, home, runtime, make_keyboard, devices, log)
    watcher: Optional[appmenu.Connection] = None
    try:
        for rule in (cecwatch.MATCH, PROPERTIES_MATCH, REMOVED_MATCH):
            connection.bus("AddMatch", "s", rule)
        remote.give_back()
        if not remote.take_over():
            return 0
        watcher = monitor(address, log)
        ready()
        while True:
            sockets = [connection.socket] + ([watcher.socket] if watcher else [])
            waiting = 0 if connection.pending else remote.wait(time.monotonic_ns())
            readable = select.select([stop, *sockets], [], [], waiting)[0]
            if stop in readable:
                return 0
            if connection.pending or connection.socket in readable:
                for message in connection.messages():
                    remote.handle(message, time.monotonic_ns())
            ended = remote.keys.step(time.monotonic_ns())
            if ended:
                log(f"the TV sent no more: {ended}")
            if watcher and watcher.socket in readable:
                try:
                    lines = [line for line in map(called, watcher.messages()) if line]
                except (OSError, *appmenu.UNREADABLE) as exc:
                    log(f"stopped following MakeActive and Wake calls: {exc}")
                    watcher.close()
                    watcher, lines = None, []
                for line in lines:
                    log(line)
            if remote.recheck and not remote.check():
                return 0
            remote.look_again(time.monotonic_ns())
    except (OSError, *appmenu.UNREADABLE) as exc:
        log(f"stopped typing the remote's keys: {exc}")
        return 1
    finally:
        try:
            remote.close()
        except OSError as exc:
            log(f"could not give cecd its keys back: {exc}")
        if watcher:
            watcher.close()
        connection.close()


def restore(environ: Mapping[str, str] = os.environ, log: Callable[[str], None] = print) -> int:
    """Give ``cecd`` its keys back after the service stopped, as its ``ExecStopPost`` does, in case it could not itself."""
    if not unsilence(config_home(environ)):
        return 0
    address = appmenu.session_bus(environ)
    try:
        connection = appmenu.Connection(address, timeout=5.0) if address else None
    except (OSError, *appmenu.UNREADABLE):
        connection = None
    if connection is None:
        return 0
    try:
        _call(connection, "Reload")
        log("cecd types the TV remote's keys again")
    except (OSError, *appmenu.UNREADABLE) as exc:
        log(f"cecd could not reload: {exc}")
    finally:
        connection.close()
    return 0


def main() -> int:
    """What the service runs, ``nonsteamapps remote-keys``: type the keys until systemd stops it, or with ``--restore`` give
    ``cecd`` its keys back."""
    if "--restore" in sys.argv:
        return restore()
    stop, signalled = os.pipe2(os.O_CLOEXEC | os.O_NONBLOCK)
    signal.set_wakeup_fd(signalled)
    for number in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(number, lambda received, frame: None)
    return serve(stop)


def install(paths: Paths) -> Optional[bool]:
    """Install and enable the service, which starts with ``cecd``, and start it afresh where ``cecd`` runs. Systemd counts
    these starts towards the unit's limit too, and refuses the fourth in five minutes unless its count is put back first.

    Returns whether the service is new or changed, or ``None`` when systemd could not enable it.
    """
    changed = systemd.write_unit(paths, f"{UNIT}.service")
    if not (systemd.succeeds("daemon-reload") and systemd.succeeds("enable", f"{UNIT}.service")):
        return None
    if systemd.succeeds("is-active", "--quiet", CECD_UNIT):
        systemd.succeeds("reset-failed", f"{UNIT}.service")
        systemd.succeeds("restart", f"{UNIT}.service")
    return changed


def remove(paths: Paths, environ: Mapping[str, str] = os.environ) -> bool:
    """Stop and remove the service, which gives ``cecd`` its keys back; return whether it was installed."""
    path = paths.systemd / f"{UNIT}.service"
    found = path.exists()
    if found:
        systemd.succeeds("disable", "--now", f"{UNIT}.service")
        path.unlink()
        systemd.succeeds("daemon-reload")
    restore(environ, lambda line: None)
    return found


def _state() -> str:
    return systemd.state("is-active", f"{UNIT}.service")


def running(paths: Paths) -> bool:
    """Whether the service is installed and types the remote's keys now."""
    return (paths.systemd / f"{UNIT}.service").exists() and _state() == "active"


def stopped(paths: Paths) -> bool:
    """Whether ``cecd`` runs, and types the remote's keys itself, though the service is installed to do it."""
    return (paths.systemd / f"{UNIT}.service").exists() and systemd.state("is-active", CECD_UNIT) == "active" and _state() != "active"


def status(paths: Paths) -> str:
    if not (paths.systemd / f"{UNIT}.service").exists():
        return "cecd's keyboard"
    state = _state()
    if state == "active":
        return f"NonSteamApps' keyboard, each button pressed and let go at once ({UNIT}.service)"
    return f"cecd's keyboard ({UNIT}.service {state or 'unknown'})"
