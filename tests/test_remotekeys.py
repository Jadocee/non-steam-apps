import os
import select
import shutil
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import tomllib
import unittest
from pathlib import Path
from unittest import mock

import _fakes
import _paths
from _fakes import cec_mappings, cec_message, wait_for
from nonsteamapps import appmenu, cecwatch, inputs, remote, remotekeys, remotelog

DEVICE_PATH = "/com/steampowered/CecDaemon1/Devices/cec0"
LOST_PATH = "/com/steampowered/CecDaemon1/Devices/Cec0"
MANAGER = "com.steampowered.SteamOSManager1"
MAPPED = {b"\x00": 28, b"\x01": 103, b"\x02": 108, b"\x0d": 1, b"\x60": 207}
MS = 1_000_000
DEVICES = """I: Bus=0003 Vendor=046d Product=c52b Version=0111
N: Name="Logitech USB Receiver"
H: Handlers=sysrq kbd event3

I: Bus=001e Vendor=0000 Product=0000 Version=0000
N: Name="cecd DP-1"
P: Phys=
H: Handlers=kbd event9
"""


class FakeKeyboard:
    made = []

    def __init__(self, codes, name, ids):
        self.codes, self.name, self.ids = sorted(set(codes)), name, ids
        self.typed, self.closed = [], False
        FakeKeyboard.made.append(self)

    def tap(self, code):
        self.typed.append(code)

    def close(self):
        self.closed = True


class FragmentTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.home = self.tmp / "config"
        self.runtime = self.tmp / "run"
        self.link = self.home / remotekeys.FRAGMENT

    def test_every_name_cecd_knows_maps_to_key_0_after_every_other_file(self):
        mapped = tomllib.loads(remotekeys.fragment())["mappings"]
        self.assertEqual(set(mapped.values()), {0})
        self.assertEqual(len(mapped), 95)
        for alias in ("select", "ok", "back", "exit", "0", "10", "f1", "blue", "f4", "yellow", "3d-mode", "f5"):
            self.assertIn(alias, mapped)
        self.assertLessEqual({name for name, _ in remote.CECD_MAPPINGS} | set(_fakes.CECD_LEFT_OUT), set(mapped))
        order = sorted(["999-nonsteamapps-keyboard.toml", "99-steamos-manager.toml", "50-nonsteamapps.toml", "00-steamos-manager.toml"])
        self.assertEqual(order[-1], remotekeys.FRAGMENT.name)

    def test_the_fragment_is_a_link_into_the_runtime_folder_and_goes_with_it(self):
        self.assertTrue(remotekeys.silence(self.home, self.runtime))
        target = self.runtime / remotekeys.RUNTIME_FILE
        self.assertEqual(os.readlink(self.link), str(target))
        self.assertEqual(self.link.read_text(), remotekeys.fragment())
        self.assertEqual(target.parent.stat().st_mode & 0o777, 0o700)
        self.assertTrue(remotekeys.silence(self.home, self.runtime))
        target.unlink()
        self.assertFalse(self.link.exists())
        self.assertTrue(remotekeys.unsilence(self.home))
        self.assertFalse(self.link.is_symlink())
        self.assertFalse(remotekeys.unsilence(self.home))

    def test_a_file_of_the_users_stays_as_it_is(self):
        self.link.parent.mkdir(parents=True)
        self.link.write_text('[mappings]\n"up" = 103\n')
        self.assertFalse(remotekeys.silence(self.home, self.runtime))
        self.assertFalse(remotekeys.unsilence(self.home))
        self.assertEqual(self.link.read_text(), '[mappings]\n"up" = 103\n')
        self.link.unlink()
        self.link.symlink_to(self.tmp / "elsewhere.toml")
        self.assertFalse(remotekeys.silence(self.home, self.runtime))
        self.assertFalse(remotekeys.unsilence(self.home))
        self.assertTrue(self.link.is_symlink())


class KeysTests(unittest.TestCase):
    def setUp(self):
        self.keyboard = FakeKeyboard([], "cecd DP-1", (0x1E, 0, 0, 0))
        self.keys = remotekeys.Keys(self.keyboard, MAPPED)

    def play(self, messages, until=9000):
        """Send the TV's messages at their times in milliseconds, each a press's operands or ``None`` for a release, with
        the steps between them as the service takes them; return the times at which a key was typed."""
        times, now = [], 0

        def note():
            times.extend([now // MS] * (len(self.keyboard.typed) - len(times)))

        self.keyboard.typed.clear()
        for at, operands in [*messages, (until, b"")]:
            while (waiting := self.keys.wait(now)) is not None and now + round(waiting * 1e9) <= at * MS:
                now += round(waiting * 1e9)
                self.keys.step(now)
                note()
            now = at * MS
            if operands is None:
                self.keys.release()
            elif operands:
                self.keys.press(operands, now, now)
                note()
        self.assertIsNone(self.keys.stepping)
        return times

    def test_each_press_types_its_key_once_and_its_release_nothing(self):
        for start in (1000, 1200):
            self.assertEqual(self.keys.press(b"\x00", start * MS, (start + 3) * MS), "typed key 28")
            self.keys.release()
        self.assertEqual(self.keyboard.typed, [28, 28])

    def test_a_held_arrow_steps_at_the_tvs_pace_and_then_as_a_held_key_does_until_it_is_let_go(self):
        samsung = [(at, b"\x02") for at in range(0, 1000, 152)] + [(1066, None)]
        self.assertEqual(self.play(samsung), [0, 152, 304, 456, 561, 666, 771, 876, 981])

    def test_a_tv_that_sends_no_release_after_a_held_arrow_stops_it_with_its_silence(self):
        philips = [(at, b"\x02") for at in range(0, 2000, 460)]
        times = self.play(philips)
        self.assertEqual(times[:4], [0, 460, 565, 670])
        self.assertLessEqual(times[-1], 1840 + 550)
        self.assertEqual({later - sooner for sooner, later in zip(times[1:], times[2:])}, {105})
        quick = [(at, b"\x02") for at in range(0, 1000, 100)]
        self.assertLessEqual(self.play(quick)[-1], 900 + 150)

    def test_nothing_is_typed_for_a_held_arrow_while_cecd_passes_nothing_on(self):
        self.assertLessEqual(self.play([(0, b"\x02"), (450, b"\x02")])[-1], 1000)
        self.assertEqual(self.keys.press(b"\x02", 900 * MS, 3000 * MS), "a repeat that came too late, so not typed")
        self.assertIsNone(self.keys.wait(3000 * MS))

    def test_another_button_ends_a_held_arrow(self):
        times = self.play([(0, b"\x02"), (450, b"\x02"), (500, b"\x00"), (580, None)])
        self.assertEqual((times, self.keyboard.typed), ([0, 450, 500], [108, 108, 28]))

    def test_a_held_ok_or_back_is_typed_once(self):
        for pressed, key in ((b"\x00", 28), (b"\x0d", 1)):
            with self.subTest(key=key):
                self.keyboard.typed.clear()
                self.assertEqual(self.keys.press(pressed, 1000 * MS, 1003 * MS), f"typed key {key}")
                for sent in (1400, 1700, 2000):
                    self.assertEqual(self.keys.press(pressed, sent * MS, (sent + 3) * MS), "still held, so not typed again")
                self.keys.release()
                self.assertEqual(self.keys.press(pressed, 2100 * MS, 2103 * MS), f"typed key {key}")
                self.keys.release()
                self.assertEqual(self.keyboard.typed, [key, key])

    def test_on_measured_tvs_a_held_arrow_steps_on_and_a_held_ok_is_one_press(self):
        """When each TV sent its press again for a button held, and when the button was let go, in milliseconds."""
        for tv, presses, release, lifted, steps, late in (
                ("Samsung EU50NU7405", range(0, 961, 160), 1066, 1066, 9, 0), ("LG OLED55BX", (0, 262, 651, 1050), 1540, 1540, 11, 0),
                ("Philips 47PFL4007K", (0, 465, 928, 1385, 1844, 2305, 2767, 3224, 3686, 4146), None, 4300, 42, 4),
                ("Google TV", (0, *range(395, 2000, 300)), 2000, 2000, 17, 0)):
            for pressed, wanted in ((b"\x01", steps), (b"\x00", 1)):
                with self.subTest(tv=tv, pressed=pressed):
                    times = self.play([(at, pressed) for at in presses] + ([(release, None)] if release else []))
                    self.assertEqual((len(times), sum(at > lifted for at in times)), (wanted, late if wanted > 1 else 0))

    def test_the_end_of_a_held_arrow_says_how_often_it_was_typed(self):
        for at in (0, 200, 400):
            self.keys.press(b"\x01", at * MS, at * MS)
        self.assertEqual(self.keys.step(505 * MS), "")
        self.assertEqual(self.keys.release(), "key 103 typed 4 times in all")
        self.assertEqual(self.keys.release(), "")
        self.play([])
        for at in (5000, 5400):
            self.keys.press(b"\x01", at * MS, at * MS)
        self.assertEqual(self.keys.step(5950 * MS), "key 103 typed 2 times in all")

    def test_the_volume_changes_with_each_of_the_tvs_presses(self):
        self.keys.mapping[b"\x41"] = 115
        self.assertEqual(self.play([(at, b"\x41") for at in range(0, 1000, 200)]), [0, 200, 400, 600, 800])

    def test_the_same_button_much_later_is_a_press_of_its_own_even_without_a_release(self):
        self.keys.press(b"\x00", 1000 * MS, 1003 * MS)
        self.assertEqual(self.keys.press(b"\x00", 1551 * MS, 1553 * MS), "typed key 28")

    def test_what_arrives_after_cecd_woke_the_tv_is_typed_once_for_each_button_pressed(self):
        self.assertEqual(self.keys.press(b"\x01", 1000 * MS, 3100 * MS), "typed key 103")
        for sent in (1300, 1600, 1900):
            self.assertEqual(self.keys.press(b"\x01", sent * MS, 3100 * MS), "a repeat that came too late, so not typed")
        self.keys.release()
        self.assertEqual(self.keys.press(b"\x01", 2200 * MS, 3101 * MS), "typed key 103")
        self.assertEqual(self.keyboard.typed, [103, 103])

    def test_a_button_without_a_key_types_nothing_and_ends_the_one_before(self):
        self.keys.press(b"\x00", 1000 * MS, 1001 * MS)
        self.assertEqual(self.keys.press(b"\x09", 1100 * MS, 1101 * MS), "no key")
        self.assertEqual(self.keys.press(b"\x00", 1200 * MS, 1201 * MS), "typed key 28")
        self.assertEqual(self.keyboard.typed, [28, 28])

    def test_operands_count_only_for_the_commands_that_take_them(self):
        self.assertEqual(remotekeys.button(b"\x00\xff"), b"\x00")
        self.assertEqual(remotekeys.button(b"\x60\x24"), b"\x60\x24")
        self.assertEqual(self.keys.press(b"\x60\x24", 1000 * MS, 1001 * MS), "no key")
        self.assertEqual(self.keys.press(b"\x60", 1100 * MS, 1101 * MS), "typed key 207")
        self.assertEqual(remotekeys.command_name(b"\x60\x24"), "play-function 24")
        self.assertEqual(remotekeys.command_name(b"\x99"), "99")

    def test_the_first_press_after_a_pause_or_a_sleep_says_so_with_the_keys_held_down(self):
        service = remotekeys.Remote(None, Path(), Path(), FakeKeyboard, Path(), print)
        service.keys, service.heard, service.slept = self.keys, 0, 0
        seconds = 1000 * MS
        with mock.patch("nonsteamapps.inputs.held", return_value="no key held down"), \
                mock.patch("nonsteamapps.remotekeys.slept", side_effect=[0, 0, 7800 * seconds, 7800 * seconds]):
            lines = [service.received(0, sent * seconds, b"\x44\x01", sent * seconds) for sent in (59, 200, 1400, 1401)]
        self.assertEqual([line.partition("typed key 103")[2] for line in lines],
                         ["", "; the first for 2 min; no key held down",
                          "; the first for 2 h 30 min, of which the machine slept 2 h 10 min; no key held down", ""])

    def test_the_log_says_when_the_keyboards_move_from_steam_to_the_app(self):
        lines = []
        service = remotekeys.Remote(None, Path(), Path(), FakeKeyboard, Path(), lines.append)
        steam, app = "Steam is in front, and the keyboards type on display :0", "app 3000000001 is in front, and the keyboards type on display :1"
        for seen in ([steam, app], [steam, steam], [""]):
            with mock.patch("nonsteamapps.inputs.focus", side_effect=seen), mock.patch("nonsteamapps.remotekeys.time.sleep"):
                service._note_the_focus()
        self.assertEqual(lines, [f"{steam}; 2 s later, {app}", steam])

    def test_only_buttons_that_move_or_change_something_step_by_step_repeat(self):
        self.assertEqual([remotekeys.COMMANDS[command][0] for command in sorted(remotekeys.MOVING)],
                         ["up", "down", "left", "right", "right-up", "right-down", "left-up", "left-down", "page-up", "page-down",
                          "rewind", "fast-forward"])
        self.assertEqual([remotekeys.COMMANDS[command][0] for command in sorted(remotekeys.COUNTED)],
                         ["channel-up", "channel-down", "volume-up", "volume-down"])

    def test_while_steams_setting_is_off_nothing_is_typed(self):
        self.keys.press(b"\x01", 0, 0)
        self.keys.press(b"\x01", 450 * MS, 450 * MS)
        self.keys.enabled = False
        self.assertIn("SteamOS's setting", self.keys.press(b"\x01", 500 * MS, 500 * MS))
        self.assertIsNone(self.keys.wait(500 * MS))
        self.assertEqual(self.keyboard.typed, [103, 103])


class KeyboardTests(unittest.TestCase):
    def test_uinputs_structures(self):
        setup = remotekeys.setup("cecd DP-1", (0x1E, 1, 2, 3))
        self.assertEqual(len(setup), 92)
        self.assertEqual(struct.unpack_from("HHHH", setup), (0x1E, 1, 2, 3))
        self.assertEqual(setup[8:88].rstrip(b"\0"), b"cecd DP-1")
        self.assertEqual(len(remotekeys.setup("x" * 200, (0, 0, 0, 0))[8:88].rstrip(b"\0")), 79)
        self.assertEqual(remotekeys.event(1, 103, 1), struct.pack("llHHi", 0, 0, 1, 103, 1))

    def test_a_tap_is_one_write_so_that_the_key_is_up_again_before_the_keyboard_can_move(self):
        reader, writer = socket.socketpair(socket.AF_UNIX, socket.SOCK_DGRAM)
        self.addCleanup(reader.close)
        self.addCleanup(writer.close)
        keyboard = object.__new__(remotekeys.Keyboard)
        keyboard.fd, keyboard.free = writer.fileno(), 0.0
        started = time.monotonic()
        for _ in range(3):
            keyboard.tap(106)
        self.assertGreaterEqual(time.monotonic() - started, 2 * remotekeys.TAP_GAP)
        for _ in range(3):
            events = [fields[2:] for fields in struct.iter_unpack("llHHi", reader.recv(4096))]
            self.assertEqual(events, [(1, 106, 1), (0, 0, 0), (1, 106, 0), (0, 0, 0)])

    def test_a_file_that_is_not_uinput_makes_no_keyboard(self):
        with tempfile.NamedTemporaryFile() as handle:
            opened = len(os.listdir("/proc/self/fd"))
            with self.assertRaises(OSError):
                remotekeys.Keyboard([103], "cecd", (0x1E, 0, 0, 0), Path(handle.name))
            self.assertEqual(len(os.listdir("/proc/self/fd")), opened)

    def test_cecds_keyboard_is_found_by_its_name_and_bus(self):
        with tempfile.TemporaryDirectory() as folder:
            devices = Path(folder) / "devices"
            devices.write_text(DEVICES)
            self.assertEqual(remotekeys.cecd_keyboard(devices), ("cecd DP-1", (0x1E, 0, 0, 0)))
            devices.write_text(DEVICES.replace("001e", "0003"))
            self.assertEqual(remotekeys.cecd_keyboard(devices), (remotekeys.FALLBACK_NAME, (0x1E, 0, 0, 0)))
            self.assertEqual(remotekeys.cecd_keyboard(Path(folder) / "missing"), (remotekeys.FALLBACK_NAME, (0x1E, 0, 0, 0)))

    def test_a_key_held_down_on_any_keyboard_is_named_with_the_keyboards_that_may_not_be_read(self):
        with tempfile.TemporaryDirectory() as folder:
            devices, events = Path(folder) / "devices", Path(folder) / "input"
            events.mkdir()
            (events / "event9").touch()
            devices.write_text(DEVICES + '\nI: Bus=0019 Vendor=0000 Product=0001 Version=0000\nN: Name="Power Button"\nH: Handlers=event1\n')
            self.assertEqual([(keyboard.name, keyboard.event) for keyboard in inputs.keyboards(devices)],
                             [("Logitech USB Receiver", "event3"), ("cecd DP-1", "event9")])
            keys = bytearray(inputs.KEY_BYTES)
            with mock.patch("nonsteamapps.inputs.fcntl.ioctl", return_value=keys):
                self.assertEqual(inputs.held(devices, events), "no key held down, as far as can be told without Logitech USB Receiver")
                keys[106 // 8] |= 1 << 106 % 8
                self.assertEqual(inputs.held(devices, events), "held down: key 106 of cecd DP-1, as far as can be told without Logitech USB Receiver")
            self.assertEqual(inputs.held(devices, events), "no key held down, as far as can be told without Logitech USB Receiver, cecd DP-1")
            self.assertEqual(inputs.held(Path(folder) / "missing", events), "no key held down")


class FakeCecd(_fakes.BusService):
    """Owns cecd's and SteamOS Manager's names on a test bus, maps keys as cecd does with the fragment in place or not,
    and sends the signals a test asks for."""

    def __init__(self, address, home, mapped=MAPPED, keyboard=True, takes_fragment=True):
        super().__init__(address, cecwatch.SERVICE, MANAGER)
        self.home, self.mapped, self.keyboard, self.takes_fragment = home, mapped, keyboard, takes_fragment
        self.calls, self.has_device = [], False

    @property
    def reloads(self):
        return sum(1 for member in self.calls if member == "Reload")

    def current(self):
        if self.takes_fragment and (self.home / remotekeys.FRAGMENT).exists():
            return {pressed: 0 for pressed in self.mapped}
        return self.mapped

    def receive(self, data, sent):
        self.signal(DEVICE_PATH, cecwatch.DEVICE, "ReceivedMessage", "yytay", cec_message(0, 4, sent, data))

    def let_go(self, *interfaces):
        body = appmenu.Writer().string(LOST_PATH).value("as", interfaces)
        self.signal("/com/steampowered/CecDaemon1", "org.freedesktop.DBus.ObjectManager", "InterfacesRemoved", "oas", bytes(body.data))

    def changed(self):
        body = appmenu.Writer().string(cecwatch.CONFIG).uint32(0)
        body.pad(8)
        body.uint32(0)
        self.signal(cecwatch.DAEMON_PATH, appmenu.PROPERTIES, "PropertiesChanged", "sa{sv}as", bytes(body.data))

    def answer(self, call):
        member = call.fields.get(appmenu.MEMBER)
        self.calls.append(member)
        asked = appmenu.Reader(call.body)
        wanted = (asked.string(), asked.string()) if member == "Get" else None
        if member in ("Reload", "Wake", "MakeActive"):
            self.reply(call)
            if member == "Reload":
                self.changed()
        elif wanted == (cecwatch.CONFIG, "Mappings"):
            self.reply(call, "v", cec_mappings(self.current().items()))
        elif wanted == (cecwatch.CONFIG, "Uinput"):
            self.reply(call, "v", b"\x01b\x00\x00" + struct.pack("<I", self.keyboard))
        elif wanted == (cecwatch.DEVICE, "PhysicalAddress") and call.fields.get(appmenu.PATH) == LOST_PATH and self.has_device:
            self.reply(call, "v", b"\x01q\x00\x00" + struct.pack("<H", 0x1000))
        else:
            self.refuse(call)


class ServiceTests(unittest.TestCase):
    def setUp(self):
        FakeKeyboard.made = []
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.address = _fakes.bus(self, self.folder)
        self.home = self.folder / "config"
        self.devices = self.folder / "devices"
        self.devices.write_text(DEVICES)
        self.environ = {"DBUS_SESSION_BUS_ADDRESS": f"unix:path={self.address}", "HOME": str(self.folder),
                        "XDG_CONFIG_HOME": str(self.home), "XDG_RUNTIME_DIR": str(self.folder / "run")}
        self.link = self.home / remotekeys.FRAGMENT

    def cecd(self, **options):
        fake = FakeCecd(self.address, self.home, **options)
        fake.start()
        self.addCleanup(fake.stop)
        return fake

    def serve(self, make_keyboard=FakeKeyboard, expect_ready=True):
        stopping, asked = os.pipe()
        ready, lines, result = threading.Event(), [], []
        thread = threading.Thread(target=lambda: result.append(remotekeys.serve(
            stopping, self.environ, lines.append, make_keyboard, self.devices, ready.set)))
        thread.start()

        def stop():
            os.write(asked, b"\0")
            thread.join(10)
            return result

        for fd in (stopping, asked):
            self.addCleanup(os.close, fd)
        self.addCleanup(stop)
        if expect_ready:
            self.assertTrue(ready.wait(10), lines)

        return lines, stop, thread

    def test_the_keys_are_typed_on_a_copy_of_cecds_keyboard_while_cecds_types_nothing(self):
        cecd = self.cecd()
        lines, stop, _ = self.serve()
        keyboard = FakeKeyboard.made[-1]
        self.assertEqual((keyboard.codes, keyboard.name, keyboard.ids), ([1, 28, 103, 108, 207], "cecd DP-1", (0x1E, 0, 0, 0)))
        self.assertTrue(self.link.is_symlink())
        self.assertEqual(cecd.reloads, 1)
        cecd.receive(b"\x44\x01", time.monotonic_ns())
        self.assertTrue(wait_for(lambda: keyboard.typed == [103]), keyboard.typed)
        self.assertTrue(wait_for(lambda: any(line.startswith("TV pressed up (44 01), ") and line.endswith(": typed key 103") for line in lines)), lines)
        cecd.receive(b"\x44\x00", time.monotonic_ns() - 2_000 * MS)
        self.assertTrue(wait_for(lambda: keyboard.typed[1:] == [28]), keyboard.typed)
        cecd.receive(b"\x45", time.monotonic_ns())
        cecd.receive(b"\x8f", time.monotonic_ns())
        cecd.receive(b"\x80\x10\x00\x20\x00", time.monotonic_ns())
        self.assertTrue(wait_for(lambda: any(line.startswith("TV sent Routing Change (80 10 00 20 00)") for line in lines)), lines)
        self.assertEqual(stop(), [0])
        self.assertTrue(keyboard.closed)
        self.assertFalse(self.link.is_symlink())
        self.assertFalse((self.folder / "run" / remotekeys.RUNTIME_FILE).exists())
        self.assertEqual(cecd.reloads, 2)
        self.assertTrue(any(line.startswith("TV let go (45), ") for line in lines), lines)
        self.assertFalse(any("(8f)" in line for line in lines), lines)

    def test_a_held_arrow_goes_on_between_the_tvs_messages_until_the_tv_lets_go(self):
        for release in (b"\x45", b"\x8b\x01"):
            with self.subTest(release=release.hex(" ")):
                cecd = self.cecd()
                lines, stop, _ = self.serve()
                keyboard = FakeKeyboard.made[-1]
                now = time.monotonic_ns()
                cecd.receive(b"\x44\x02", now - 500 * MS)
                cecd.receive(b"\x44\x02", now)
                self.assertTrue(wait_for(lambda: len(keyboard.typed) >= 4), keyboard.typed)
                cecd.receive(release, time.monotonic_ns())
                self.assertTrue(wait_for(lambda: any(line.startswith("TV let go ") for line in lines)), lines)
                typed = len(keyboard.typed)
                time.sleep(0.25)
                self.assertEqual(keyboard.typed, [108] * typed)
                stop()
                cecd.stop()

    def test_makeactive_and_wake_are_logged(self):
        self.cecd()
        lines, stop, _ = self.serve()
        caller = appmenu.Connection(self.address)
        self.addCleanup(caller.close)
        caller.call(MANAGER, "/com/steampowered/SteamOSManager1", "com.steampowered.SteamOSManager1.HdmiCec2", "MakeActive")
        caller.call(cecwatch.SERVICE, cecwatch.DAEMON_PATH, remotekeys.DAEMON, "Wake")
        self.assertTrue(wait_for(lambda: any(line.startswith("MakeActive: ") for line in lines)
                                 and any(line.startswith("Wake: cecd was asked to wake the TV") for line in lines)), lines)
        stop()

    def test_steams_setting_turns_the_keys_off_and_on(self):
        cecd = self.cecd(keyboard=False)
        lines, stop, _ = self.serve()
        keyboard = FakeKeyboard.made[-1]
        self.assertIn("neither does this one", lines[-1])
        cecd.receive(b"\x44\x01", time.monotonic_ns())
        self.assertTrue(wait_for(lambda: any("SteamOS's setting leaves" in line for line in lines)), lines)
        cecd.keyboard = True
        cecd.changed()
        self.assertTrue(wait_for(lambda: "SteamOS's setting turned the remote's keys on" in lines), lines)
        cecd.receive(b"\x44\x01", time.monotonic_ns())
        self.assertTrue(wait_for(lambda: keyboard.typed == [103]), keyboard.typed)
        stop()

    def test_a_cecd_that_lets_go_of_a_device_still_there_is_started_again(self):
        self.enterContext(mock.patch.multiple(remotekeys, DEV=self.folder, GONE_WITHIN=50 * MS))
        asked = self.enterContext(mock.patch.object(remotekeys.systemd, "systemctl", return_value=mock.Mock(returncode=0)))
        cecd = self.cecd()
        lines, stop, _ = self.serve()
        node = self.folder / "cec0"
        cecd.let_go(cecwatch.DEVICE)
        time.sleep(0.2)
        asked.assert_not_called()
        node.touch()
        cecd.let_go("com.steampowered.CecDaemon1.MessageHandler1")
        cecd.has_device = True
        cecd.let_go(cecwatch.DEVICE)
        time.sleep(0.2)
        asked.assert_not_called()
        cecd.has_device = False
        cecd.let_go(cecwatch.DEVICE)
        self.assertTrue(wait_for(lambda: asked.call_count == 2), lines)
        self.assertEqual(asked.call_args_list, [mock.call("reset-failed", "nonsteamapps-remote.service"),
                                                mock.call("--no-block", "try-restart", "cecd.service")])
        self.assertIn(f"cecd let go of {node}, though it is still there, so cecd is started again", lines)
        self.assertEqual(stop(), [0])

    def test_a_cecd_that_keeps_its_keys_is_left_with_them(self):
        cecd = self.cecd(takes_fragment=False)
        lines, stop, thread = self.serve(expect_ready=False)
        thread.join(10)
        self.assertEqual(stop(), [0])
        self.assertIn("cecd still types the remote's keys itself, so they stay cecd's", lines)
        self.assertFalse(self.link.is_symlink())
        self.assertEqual(cecd.reloads, 2)
        self.assertTrue(FakeKeyboard.made[-1].closed)

    def test_a_press_cecd_typed_itself_before_it_fell_silent_is_not_typed_again(self):
        cecd, answer = self.cecd(), FakeCecd.answer

        def answer_after_a_press(fake, call):
            if call.fields.get(appmenu.MEMBER) == "Reload":
                fake.receive(b"\x44\x00", time.monotonic_ns())
                fake.connection.send(appmenu.SIGNAL, *fake.outbox.get())
            answer(fake, call)

        with mock.patch.object(FakeCecd, "answer", answer_after_a_press):
            self.serve()
        cecd.receive(b"\x44\x01", time.monotonic_ns())
        self.assertTrue(wait_for(lambda: FakeKeyboard.made[-1].typed))
        self.assertEqual(FakeKeyboard.made[-1].typed, [103])

    def test_a_fragment_left_from_before_is_taken_away_first(self):
        remotekeys.silence(self.home, self.folder / "run")
        cecd = self.cecd()
        cecd.mapped = {b"\x01": 103}
        _, stop, _ = self.serve()
        self.assertEqual(cecd.reloads, 2)
        self.assertEqual(FakeKeyboard.made[-1].codes, [103])
        stop()

    def test_without_uinput_the_keys_stay_cecds(self):
        cecd = self.cecd()

        def refuse(codes, name, ids):
            raise PermissionError(13, "Permission denied", "/dev/uinput")

        lines, stop, thread = self.serve(refuse, expect_ready=False)
        thread.join(10)
        self.assertEqual(stop(), [0])
        self.assertTrue(any(line.startswith("cannot make a keyboard through /dev/uinput") for line in lines), lines)
        self.assertFalse(self.link.exists())
        self.assertEqual(cecd.reloads, 0)

    def test_restoring_gives_cecd_its_keys_back_only_where_the_fragment_is_linked(self):
        cecd = self.cecd()
        lines = []
        self.assertEqual(remotekeys.restore(self.environ, lines.append), 0)
        self.assertEqual((cecd.reloads, lines), (0, []))
        remotekeys.silence(self.home, self.folder / "run")
        self.assertEqual(remotekeys.restore(self.environ, lines.append), 0)
        self.assertFalse(self.link.is_symlink())
        self.assertTrue(wait_for(lambda: cecd.reloads == 1))
        self.assertEqual(lines, ["cecd types the TV remote's keys again"])

    def test_systemd_stops_the_service_at_once_and_cecd_gets_its_keys_back(self):
        cecd = self.cecd()
        program = ("import functools, runpy, sys\n"
                   "library = sys.argv.pop(1)\n"
                   "sys.path.insert(0, library)\n"
                   "from nonsteamapps import remotekeys\n"
                   "class Silent:\n"
                   "    def __init__(self, *details): pass\n"
                   "    def close(self): pass\n"
                   "remotekeys.serve = functools.partial(remotekeys.serve, make_keyboard=Silent)\n"
                   "runpy.run_path(f'{library}/nonsteamapps-cli', run_name='__main__')\n")
        service = subprocess.Popen([sys.executable, "-I", "-S", "-B", "-c", program, str(_paths.LIB), "remote-keys"],
                                   env={**os.environ, **self.environ}, stdout=subprocess.PIPE, text=True)
        self.addCleanup(service.stdout.close)
        self.addCleanup(service.kill)
        self.assertTrue(select.select([service.stdout], [], [], 10)[0], "the service's first line stays in its buffer")
        self.assertIn("types the TV remote's buttons", service.stdout.readline())
        self.assertTrue(self.link.is_symlink())
        service.send_signal(signal.SIGTERM)
        self.assertEqual(service.wait(10), 0)
        self.assertFalse(self.link.is_symlink())
        self.assertEqual(cecd.reloads, 2)

    def test_without_a_runtime_folder_nothing_is_taken_over(self):
        environ = {key: value for key, value in self.environ.items() if key != "XDG_RUNTIME_DIR"}
        lines = []
        self.assertEqual(remotekeys.serve(0, environ, lines.append, FakeKeyboard, self.devices), 0)
        self.assertEqual(lines, ["there is no session bus or runtime folder, so the remote's keys stay cecd's"])


class LostDeviceTests(unittest.TestCase):
    """When cecd is started again for a device it let go of, by a clock the test sets."""

    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.started = self.folder / remotekeys.STARTED_AGAIN
        self.started.parent.mkdir()
        (self.folder / "cec0").touch()
        self.enterContext(mock.patch.object(remotekeys, "DEV", self.folder))
        self.enterContext(mock.patch.object(cecwatch, "physical_address", return_value=None))
        self.systemctl = self.enterContext(mock.patch.object(remotekeys.systemd, "systemctl", return_value=mock.Mock(returncode=0)))
        self.lines = []
        self.remote = remotekeys.Remote(None, self.folder, self.folder, None, None, self.lines.append)
        self.remote.keys = remotekeys.Keys(None, {})

    def restarts(self):
        return self.systemctl.call_args_list.count(mock.call("--no-block", "try-restart", "cecd.service"))

    def test_a_device_lost_again_within_ten_minutes_waits_for_the_rest_of_them(self):
        self.started.touch()
        os.utime(self.started, (time.time() - 240,) * 2)
        self.assertIsNone(self.remote.wait(0))
        self.remote.lost[LOST_PATH] = remotekeys.GONE_WITHIN
        self.assertEqual(self.remote.wait(500 * MS), 1.5)
        self.remote.look_again(remotekeys.GONE_WITHIN - 1)
        self.assertEqual(self.lines, [])
        self.remote.look_again(remotekeys.GONE_WITHIN)
        self.assertEqual(self.restarts(), 0)
        self.assertEqual(self.lines, [f"cecd let go of {self.folder / 'cec0'} again, and is started again in 6 min. To do so now, run: "
                                      "systemctl --user restart cecd.service"])
        left = self.remote.wait(remotekeys.GONE_WITHIN)
        self.assertAlmostEqual(left, 361, delta=2)
        os.utime(self.started, (time.time() - remotekeys.STARTED_AGAIN_FOR,) * 2)
        self.remote.look_again(remotekeys.GONE_WITHIN + int(left * 1e9) + 1)
        self.assertEqual(self.restarts(), 1)
        self.assertLess(time.time() - self.started.stat().st_mtime, 60)
        self.assertIsNone(self.remote.wait(0))

    def test_two_devices_lost_together_start_cecd_again_once(self):
        (self.folder / "cec1").touch()
        self.remote.lost = {LOST_PATH: 1, LOST_PATH.replace("Cec0", "Cec1"): 2}
        self.remote.look_again(remotekeys.GONE_WITHIN)
        self.assertEqual((self.restarts(), len(self.lines), self.remote.lost), (1, 1, {}))


class UnitTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.paths = _fakes.make_paths(self.tmp / "home")
        program = self.paths.program / "share" / "systemd"
        program.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(Path(__file__).resolve().parents[1] / "src" / "share" / "systemd" / f"{remotekeys.UNIT}.service",
                        program / f"{remotekeys.UNIT}.service")
        self.calls, self.cecd_running = [], False
        patches = [mock.patch("nonsteamapps.systemd.systemctl", side_effect=self.systemctl)]
        for patch in patches:
            self.enterContext(patch)

    def systemctl(self, *args):
        self.calls.append(list(args))
        if args[0] == "is-active":
            active = self.cecd_running if remotekeys.CECD_UNIT in args else (self.tmp / "active").exists()
            return subprocess.CompletedProcess(args, 0 if active else 3, "active\n" if active else "inactive\n", "")
        return subprocess.CompletedProcess(args, 0, "ActiveEnterTimestamp=Fri 2026-12-25 21:00:00 AEDT\nNRestarts=2\n" if args[0] == "show" else "", "")

    def test_the_service_starts_with_cecd_and_afresh_with_each_install(self):
        unit = self.paths.systemd / f"{remotekeys.UNIT}.service"
        self.assertTrue(remotekeys.install(self.paths))
        self.assertIn(f'ExecStart="{self.paths.launcher}" remote-keys\n', unit.read_text())
        self.assertIn(f'ExecStopPost="{self.paths.launcher}" remote-keys --restore\n', unit.read_text())
        self.assertIn("WantedBy=cecd.service\n", unit.read_text())
        self.assertIn("SyslogIdentifier=nonsteamapps-remote\n", unit.read_text())
        self.assertEqual(self.calls, [["daemon-reload"], ["enable", "nonsteamapps-remote.service"], ["is-active", "--quiet", "cecd.service"]])
        self.cecd_running = True
        self.calls.clear()
        self.assertFalse(remotekeys.install(self.paths))
        self.assertEqual(self.calls[-2:], [["reset-failed", "nonsteamapps-remote.service"], ["restart", "nonsteamapps-remote.service"]])
        self.assertEqual(remotekeys.status(self.paths), "cecd's keyboard (nonsteamapps-remote.service inactive)")
        (self.tmp / "active").touch()
        self.assertTrue(remotekeys.running(self.paths))
        self.assertIn("NonSteamApps' keyboard", remotekeys.status(self.paths))
        self.calls.clear()
        self.assertTrue(remotekeys.remove(self.paths, {}))
        self.assertEqual(self.calls, [["disable", "--now", "nonsteamapps-remote.service"], ["daemon-reload"]])
        self.assertFalse(unit.exists())
        self.assertFalse(remotekeys.remove(self.paths, {}))
        self.assertEqual(remotekeys.status(self.paths), "cecd's keyboard")

    def test_without_systemd_the_service_is_reported_missing(self):
        with mock.patch("nonsteamapps.systemd.systemctl", side_effect=lambda *args: subprocess.CompletedProcess(args, 127, "", "")):
            self.assertIsNone(remotekeys.install(self.paths))

    def test_the_log_starts_with_what_this_device_runs_and_what_is_in_front(self):
        runtime = self.tmp / "run"
        runtime.mkdir()
        (runtime / "gamescope-environment").write_text("DISPLAY=:0\nHOME=/home/deck\n")
        said = {"pacman": "gamescope 3.16.30.2-2\ncecd 0.3.0-2\n",
                "xprop": "GAMESCOPE_FOCUSED_APP(CARDINAL) = 769\nGAMESCOPE_KEYBOARD_FOCUS_DISPLAY(CARDINAL) = 12346, 0, 0\n"}
        ran = []

        def answer(command, **kwargs):
            ran.append(command)
            return subprocess.CompletedProcess(command, 0, said[command[0]], "")

        with mock.patch("subprocess.run", side_effect=answer), mock.patch.dict(os.environ, {"XDG_RUNTIME_DIR": str(runtime)}), \
                mock.patch("nonsteamapps.device.release", return_value={"PRETTY_NAME": "SteamOS 3.9.10", "BUILD_ID": "20261218.1"}), \
                mock.patch("nonsteamapps.inputs.held", return_value="no key held down"):
            lines = remotelog.report(self.paths)
            said["xprop"] = 'xprop:  unable to open display ":0"\n'
            self.assertEqual(inputs.focus(runtime), "")
            self.assertEqual(inputs.focus(runtime / "missing"), "")
        self.assertRegex(lines[0], r"^NonSteamApps [\d.]+, SteamOS 3\.9\.10 \(20261218\.1\), kernel ")
        self.assertEqual(lines[1:], ["gamescope 3.16.30.2-2, cecd 0.3.0-2",
                                     "REMOTE_KEYBOARD=on: cecd's keyboard, last started Fri 2026-12-25 21:00:00 AEDT, started again by itself 2 times",
                                     "Now: no key held down", "Steam is in front, and the keyboards type on display :0"])
        self.assertIn(["xprop", "-root", "-display", ":0"], [list(command[:4]) for command in ran])

    def test_the_log_shows_cecd_and_the_service_together(self):
        self.assertEqual(remotelog.command("1h", False),
                         ["journalctl", "--user", "--no-pager", "--output=short-precise", "--unit=cecd.service",
                          "--unit=nonsteamapps-remote.service", "--since=-1h"])
        self.assertEqual(remotelog.command("21:30", True)[-2:], ["--since=21:30", "--follow"])
        for value, wanted in (("1h", "-1h"), ("10min", "-10min"), ("2 days", "-2 days"), ("today", "today"), ("-5min", "-5min"),
                              ("2026-11-30 21:30", "2026-11-30 21:30")):
            self.assertEqual(remotelog.since(value), wanted)
