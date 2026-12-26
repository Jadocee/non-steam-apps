import ctypes
import os
import queue
import shutil
import subprocess
import sys
import threading
import time
import unittest

import _paths
from nonsteamapps import x11

LIB = x11.library()
WATCH = """
import functools, os, sys
sys.path.insert(0, sys.argv[1])
from nonsteamapps import x11
x11.keep_fullscreen = functools.partial(x11.keep_fullscreen, patience=0.05)
x11.watch(["im.riot.Riot", "Element"], os.getpid())
os.execvp("sleep", ["sleep", "30"])
"""


class MatchingTests(unittest.TestCase):
    def test_only_shown_windows_of_the_class_are_made_full_screen_once(self):
        windows = [
            (1, "nonsteamapps-helium", "Nonsteamapps-helium", True, 0),
            (2, "helium", "nonsteamapps-helium", True, 0),
            (3, "nonsteamapps-helium", "x", False, 0),
            (4, "element", "Element", True, 0),
        ]
        self.assertEqual(x11.matching(windows, ("nonsteamapps-helium",), set()), [1, 2])
        self.assertEqual(x11.matching(windows, ("nonsteamapps-helium",), {1}), [2])

    def test_an_apps_windows_are_found_under_either_name_whatever_its_case(self):
        names = ("element", "im.riot.Riot")
        for name, kind in (("im.riot.riot", "im.riot.Riot"), ("element", "Element"), ("x", "ELEMENT")):
            with self.subTest(kind):
                self.assertEqual(x11.matching([(4, name, kind, True, 0)], names, set()), [4])
        self.assertEqual(x11.matching([(4, "zenity", "Zenity", True, 0), (5, "", "", True, 0)], names, set()), [])

    def test_dialogs_keep_their_size_but_a_main_window_transient_for_a_hidden_leader_does_not(self):
        windows = [
            (10, "leader", "nonsteamapps-kytyps5", False, 0),
            (11, "nonsteamapps-kytyps5", "Kyty_launcher", True, 10),
            (12, "nonsteamapps-kytyps5", "Kyty_launcher", True, 11),
            (13, "nonsteamapps-kytyps5", "nonsteamapps-kytyps5", True, 0),
        ]
        self.assertEqual(x11.matching(windows, ("nonsteamapps-kytyps5",), set()), [11, 13])

    def test_a_window_the_window_manager_records_leaving_full_screen_is_asked_again_once(self):
        windows = [(1, "vlc", "vlc", True, 0), (2, "vlc", "vlc", True, 0), (3, "vlc", "vlc", False, 0), (4, "vlc", "vlc", True, 0)]
        recorded = {1: True, 2: False, 3: True, 4: True}
        done, seen = {1, 2, 3}, set()
        self.assertEqual(x11.left_fullscreen(windows, done, seen, recorded.get), [])
        self.assertEqual(seen, {1})
        recorded[1] = False
        self.assertEqual(x11.left_fullscreen(windows, done, seen, recorded.get), [1])
        self.assertEqual(x11.left_fullscreen(windows, done, seen, recorded.get), [])
        self.assertEqual(seen, set())

    @unittest.skipUnless(ctypes.sizeof(ctypes.c_void_p) == 8, "Xlib's 64-bit layout")
    def test_structures_match_xlibs_layout(self):
        self.assertEqual((ctypes.sizeof(x11.Attributes), ctypes.sizeof(x11.Event), ctypes.sizeof(x11.ClientMessage)), (136, 192, 96))
        self.assertEqual((ctypes.sizeof(x11.SelectionRequest), ctypes.sizeof(x11.SelectionNotify), ctypes.sizeof(x11.SelectionClear)), (80, 72, 56))

    def test_without_libx11_or_a_display_nothing_happens(self):
        self.assertEqual(x11.keep_fullscreen(("nonsteamapps-helium",), -1, ":424242"), 0)
        with self.assertRaises(OSError):
            x11.Selection("text", ":424242")


class SetClassHint(ctypes.Structure):
    _fields_ = [("res_name", ctypes.c_char_p), ("res_class", ctypes.c_char_p)]


@unittest.skipUnless(LIB and shutil.which("Xvfb"), "needs libX11 and Xvfb")
class XServerTests(unittest.TestCase):
    def setUp(self):
        self.server = subprocess.Popen(["Xvfb", "-displayfd", "1", "-nolisten", "tcp", "-screen", "0", "1280x720x24"],
                                       stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        self.addCleanup(self.stop_server)
        self.name = f":{self.server.stdout.readline().strip()}"
        LIB.XOpenDisplay.restype = ctypes.c_void_p
        self.display = LIB.XOpenDisplay(self.name.encode())
        self.assertTrue(self.display, "Xvfb did not start")
        self.addCleanup(LIB.XCloseDisplay, self.display)
        self.root = LIB.XDefaultRootWindow(self.display)

    def stop_server(self):
        self.server.terminate()
        self.server.communicate(timeout=10)

    def make_window(self, name, kind, transient_for=0):
        LIB.XCreateSimpleWindow.restype = ctypes.c_ulong
        LIB.XCreateSimpleWindow.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_int, ctypes.c_int, ctypes.c_uint, ctypes.c_uint,
                                            ctypes.c_uint, ctypes.c_ulong, ctypes.c_ulong]
        LIB.XSetClassHint.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.POINTER(SetClassHint)]
        LIB.XSetTransientForHint.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_ulong]
        LIB.XMapWindow.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
        window = LIB.XCreateSimpleWindow(self.display, self.root, 0, 0, 640, 360, 0, 0, 0)
        LIB.XSetClassHint(self.display, window, ctypes.byref(SetClassHint(name.encode(), kind.encode())))
        if transient_for:
            LIB.XSetTransientForHint(self.display, window, transient_for)
        LIB.XMapWindow(self.display, window)
        LIB.XSync(self.display, 0)
        return window

    def requests(self, awaited=0):
        """The full-screen requests sent to the root window since :meth:`listen` or the last call, once there are ``awaited``, as
        ``(window, type, format, data)``."""
        found, event, deadline = [], x11.Event(), time.monotonic() + 10
        while True:
            LIB.XSync(self.display, 0)
            while LIB.XPending(self.display):
                LIB.XNextEvent(self.display, ctypes.byref(event))
                if event.type == x11.CLIENT_MESSAGE:
                    message = event.xclient
                    found.append((message.window, message.message_type, message.format, list(message.data)[:4]))
            if len(found) >= awaited or time.monotonic() > deadline:
                return found
            time.sleep(0.01)

    def listen(self):
        LIB.XSelectInput.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_long]
        LIB.XPending.argtypes = [ctypes.c_void_p]
        LIB.XNextEvent.argtypes = [ctypes.c_void_p, ctypes.POINTER(x11.Event)]
        LIB.XSelectInput(self.display, self.root, x11.SUBSTRUCTURE_NOTIFY)

    def keep_fullscreen(self, *names, **options):
        """Run the helper's loop in a thread; what is returned ends it and gives what it returned."""
        app, ending = os.pipe()
        self.addCleanup(os.close, app)
        result = []
        thread = threading.Thread(target=lambda: result.append(x11.keep_fullscreen(names, app, self.name, **options)))
        thread.start()

        def end():
            if thread.is_alive():
                os.close(ending)
                thread.join(10)
            return result

        self.addCleanup(end)
        return end

    def atoms(self):
        return LIB.XInternAtom(self.display, b"_NET_WM_STATE", 0), LIB.XInternAtom(self.display, b"_NET_WM_STATE_FULLSCREEN", 0)

    def atom(self, name):
        return LIB.XInternAtom(self.display, name, 0)

    def paste(self, selection, target):
        """Ask for the clipboard as ``target``, as a program that pastes does, and let ``selection`` answer; return the answer's
        type, format and data, or ``None`` where it refuses."""
        LIB.XConvertSelection.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_ulong]
        window = self.make_window("paster", "Paster")
        place = self.atom(b"NONSTEAMAPPS_PASTED")
        LIB.XConvertSelection(self.display, self.atom(b"CLIPBOARD"), self.atom(target), place, window, 0)
        LIB.XSync(self.display, 0)
        event = x11.Event()
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            selection.handle()
            LIB.XSync(self.display, 0)
            while LIB.XPending(self.display):
                LIB.XNextEvent(self.display, ctypes.byref(event))
                if event.type == x11.SELECTION_NOTIFY and event.xselection.requestor == window:
                    return self.read(window, place) if event.xselection.property else None
            time.sleep(0.01)
        self.fail("the clipboard's holder did not answer")

    def read(self, window, place):
        kind, size, count, rest, data = ctypes.c_ulong(), ctypes.c_int(), ctypes.c_ulong(), ctypes.c_ulong(), ctypes.c_void_p()
        LIB.XGetWindowProperty(self.display, window, place, 0, 1 << 16, 1, 0, ctypes.byref(kind), ctypes.byref(size), ctypes.byref(count),
                               ctypes.byref(rest), ctypes.byref(data))
        try:
            if size.value == 32:
                values = ctypes.cast(data, ctypes.POINTER(ctypes.c_ulong))
                return kind.value, 32, [values[index] for index in range(count.value)]
            return kind.value, size.value, ctypes.string_at(data, count.value)
        finally:
            if data.value:
                LIB.XFree(data)

    def test_text_on_the_clipboard_is_pasted_in_each_form_until_another_program_takes_the_clipboard(self):
        address = "https://remoteplay.dl.playstation.net/remoteplay/redirect?code=v3.abc&cid=1"
        selection = x11.Selection(address, self.name)
        self.addCleanup(selection.close)
        self.assertEqual(LIB.XGetSelectionOwner(self.display, self.atom(b"CLIPBOARD")), selection.window)
        utf8 = self.atom(b"UTF8_STRING")
        for target, kind in ((b"UTF8_STRING", utf8), (b"STRING", x11.XA_STRING), (b"TEXT", utf8), (b"text/plain;charset=utf-8", utf8)):
            with self.subTest(target):
                self.assertEqual(self.paste(selection, target), (kind, 8, address.encode()))
        kind, size, offered = self.paste(selection, b"TARGETS")
        self.assertEqual((kind, size), (x11.XA_ATOM, 32))
        forms = (b"TARGETS", b"UTF8_STRING", b"TEXT", b"text/plain;charset=utf-8", b"text/plain", b"STRING")
        self.assertEqual(sorted(offered), sorted(self.atom(name) for name in forms))
        self.assertIsNone(self.paste(selection, b"image/png"))
        LIB.XSetSelectionOwner(self.display, self.atom(b"CLIPBOARD"), self.make_window("copier", "Copier"), 0)
        LIB.XSync(self.display, 0)
        deadline = time.monotonic() + 10
        while selection.handle() and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertLess(time.monotonic(), deadline, "the holder did not see the clipboard taken")
        selection.close()
        self.assertFalse(selection.handle())
        with self.assertRaises(ValueError):
            selection.fileno()

    def test_letting_the_clipboard_go_empties_it(self):
        selection = x11.Selection("text", self.name)
        self.assertGreater(selection.fileno(), 2)
        selection.close()
        selection.close()
        LIB.XSync(self.display, 0)
        self.assertEqual(LIB.XGetSelectionOwner(self.display, self.atom(b"CLIPBOARD")), 0)

    def test_each_window_of_the_class_is_asked_once_to_go_full_screen(self):
        self.listen()
        end = self.keep_fullscreen("nonsteamapps-helium")
        browser = self.make_window("nonsteamapps-helium", "Nonsteamapps-helium")
        self.make_window("element", "Element")
        self.make_window("nonsteamapps-helium", "Nonsteamapps-helium", transient_for=browser)
        request = self.requests(1)
        self.assertEqual((end(), self.requests()), ([1], []))
        state, fullscreen = self.atoms()
        self.assertEqual(request, [(browser, state, 32, [x11.ADD, fullscreen, 0, x11.FROM_APPLICATION])])

    def test_a_window_named_only_once_it_is_shown_is_made_full_screen_too(self):
        self.listen()
        end = self.keep_fullscreen("vlc")
        for name in ("", "splash"):
            with self.subTest(name):
                window = self.make_window(name, name)
                time.sleep(0.2)
                LIB.XSetClassHint(self.display, window, ctypes.byref(SetClassHint(b"vlc", b"vlc")))
                self.assertEqual([found[0] for found in self.requests(1)], [window])
        self.assertEqual(end(), [2])

    def test_what_shows_instead_is_reported_once_when_no_window_has_the_apps_name(self):
        self.listen()
        self.make_window("zenity", "Zenity")
        reports = queue.Queue()
        end = self.keep_fullscreen("im.riot.Riot", missing=reports.put, patience=0.05)
        self.assertIn("Zenity", reports.get(timeout=10))
        window = self.make_window("im.riot.riot", "im.riot.Riot")
        self.assertEqual([found[0] for found in self.requests(1)], [window])
        self.assertEqual(end(), [1])
        end = self.keep_fullscreen("im.riot.Riot", missing=reports.put, patience=0.05)
        self.assertEqual(len(self.requests(1)), 1)
        time.sleep(0.1)
        self.assertEqual((end(), reports.empty()), ([1], True))

    def test_the_launchers_helper_reports_to_the_log_keeps_watching_and_ends_with_the_app(self):
        self.listen()
        self.make_window("zenity", "Zenity")
        app = subprocess.Popen([sys.executable, "-B", "-c", WATCH, str(_paths.LIB)], env={**os.environ, "DISPLAY": self.name},
                               stdout=subprocess.PIPE, text=True)
        self.addCleanup(app.stdout.close)
        self.addCleanup(app.wait)
        self.addCleanup(app.kill)
        self.assertEqual(app.stdout.readline(), "  no window called im.riot.Riot or Element has shown in 60 seconds, so none is made "
                                                "full screen; shown: Zenity\n")
        window = self.make_window("im.riot.riot", "im.riot.Riot")
        self.assertEqual([found[0] for found in self.requests(1)], [window])
        app.kill()
        self.assertEqual(app.communicate(timeout=10)[0], "")

    def test_a_window_is_asked_again_when_the_window_manager_records_that_it_left_full_screen(self):
        LIB.XChangeProperty.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_int, ctypes.c_int,
                                        ctypes.c_void_p, ctypes.c_int]
        LIB.XDeleteProperty.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_ulong]
        self.listen()
        player = self.make_window("vlc", "vlc")
        state, fullscreen = self.atoms()
        recorded = (ctypes.c_ulong * 1)(fullscreen)

        request = (player, state, 32, [x11.ADD, fullscreen, 0, x11.FROM_APPLICATION])
        end = self.keep_fullscreen("vlc")
        self.assertEqual(self.requests(1), [request])
        LIB.XChangeProperty(self.display, player, state, x11.XA_ATOM, 32, 0, ctypes.cast(recorded, ctypes.c_void_p), 1)
        LIB.XSync(self.display, 0)
        time.sleep(0.2)
        LIB.XDeleteProperty(self.display, player, state)
        self.assertEqual(self.requests(1), [request])
        self.assertEqual((end(), self.requests()), ([1], []))
