"""Ask for an app's windows to be full screen, which gamescope needs before it gives a window the whole screen.

In Game Mode, gamescope gives a window that Steam started the screen's size only when the window is full screen or, from
gamescope 3.17.1 on, in SteamOS 3.10, maximised. Any other window keeps the size it asked for, and is scaled to fit with
black bars; the older ones, such as the 3.16.30 of SteamOS 3.9 and of the Steam Frame, ignore requests to maximise.
Chromium makes a window one pixel smaller than the screen size it is given, but a full-screen request from another
program makes it fill the screen while it keeps its tabs and address bar. This sends that request, as a desktop's window
list would, to the windows one app may name in their ``WM_CLASS``, through libX11 with ctypes. Dialogs, windows that are
transient for another shown window, keep their own size.

A window that leaves full screen, as VLC's does when its video leaves it, is asked again where the window manager
records the state in the window's ``_NET_WM_STATE``, as gamescope does from 3.17.1 on. Before that nothing is recorded,
so there each window is asked once, and one that leaves full screen keeps the screen's size.

:class:`Selection` holds text on the clipboard, X11's ``CLIPBOARD`` selection, for another program to paste, as
the program that copied it would (see :mod:`signin`).
"""

from __future__ import annotations

import ctypes
import os
import select
import time
from typing import Callable, Collection, Iterable, List, Optional, Set, Tuple

IS_VIEWABLE = 2
CLIENT_MESSAGE = 33
SELECTION_CLEAR = 29
SELECTION_REQUEST = 30
SELECTION_NOTIFY = 31
SUBSTRUCTURE_NOTIFY = 1 << 19
PROPERTY_CHANGE = 1 << 22
SUBSTRUCTURE_REDIRECT = 1 << 20
ADD = 1
FROM_APPLICATION = 1
XA_ATOM = 4
XA_STRING = 31
SUCCESS = 0
CURRENT_TIME = 0
REPLACE = 0
PATIENCE = 60.0
TEXT_TARGETS = (b"UTF8_STRING", b"TEXT", b"text/plain;charset=utf-8", b"text/plain")

Window = Tuple[int, str, str, bool, int]


class ClientMessage(ctypes.Structure):
    _fields_ = [
        ("type", ctypes.c_int),
        ("serial", ctypes.c_ulong),
        ("send_event", ctypes.c_int),
        ("display", ctypes.c_void_p),
        ("window", ctypes.c_ulong),
        ("message_type", ctypes.c_ulong),
        ("format", ctypes.c_int),
        ("data", ctypes.c_long * 5),
    ]


class SelectionRequest(ctypes.Structure):
    _fields_ = [
        ("type", ctypes.c_int),
        ("serial", ctypes.c_ulong),
        ("send_event", ctypes.c_int),
        ("display", ctypes.c_void_p),
        ("owner", ctypes.c_ulong),
        ("requestor", ctypes.c_ulong),
        ("selection", ctypes.c_ulong),
        ("target", ctypes.c_ulong),
        ("property", ctypes.c_ulong),
        ("time", ctypes.c_ulong),
    ]


class SelectionNotify(ctypes.Structure):
    _fields_ = [
        ("type", ctypes.c_int),
        ("serial", ctypes.c_ulong),
        ("send_event", ctypes.c_int),
        ("display", ctypes.c_void_p),
        ("requestor", ctypes.c_ulong),
        ("selection", ctypes.c_ulong),
        ("target", ctypes.c_ulong),
        ("property", ctypes.c_ulong),
        ("time", ctypes.c_ulong),
    ]


class SelectionClear(ctypes.Structure):
    _fields_ = [
        ("type", ctypes.c_int),
        ("serial", ctypes.c_ulong),
        ("send_event", ctypes.c_int),
        ("display", ctypes.c_void_p),
        ("window", ctypes.c_ulong),
        ("selection", ctypes.c_ulong),
        ("time", ctypes.c_ulong),
    ]


class Event(ctypes.Union):
    _fields_ = [
        ("type", ctypes.c_int),
        ("xclient", ClientMessage),
        ("xselectionrequest", SelectionRequest),
        ("xselection", SelectionNotify),
        ("xselectionclear", SelectionClear),
        ("pad", ctypes.c_long * 24),
    ]


class ClassHint(ctypes.Structure):
    _fields_ = [("res_name", ctypes.c_void_p), ("res_class", ctypes.c_void_p)]


class Attributes(ctypes.Structure):
    _fields_ = [
        ("x", ctypes.c_int), ("y", ctypes.c_int), ("width", ctypes.c_int), ("height", ctypes.c_int),
        ("border_width", ctypes.c_int), ("depth", ctypes.c_int), ("visual", ctypes.c_void_p), ("root", ctypes.c_ulong),
        ("class_", ctypes.c_int), ("bit_gravity", ctypes.c_int), ("win_gravity", ctypes.c_int), ("backing_store", ctypes.c_int),
        ("backing_planes", ctypes.c_ulong), ("backing_pixel", ctypes.c_ulong), ("save_under", ctypes.c_int),
        ("colormap", ctypes.c_ulong), ("map_installed", ctypes.c_int), ("map_state", ctypes.c_int),
        ("all_event_masks", ctypes.c_long), ("your_event_mask", ctypes.c_long), ("do_not_propagate_mask", ctypes.c_long),
        ("override_redirect", ctypes.c_int), ("screen", ctypes.c_void_p),
    ]


ErrorHandler = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p)
_ignore_errors = ErrorHandler(lambda display, error: 0)


def library() -> Optional[ctypes.CDLL]:
    """libX11 with the functions used here, or ``None`` where it cannot be loaded."""
    try:
        lib = ctypes.CDLL("libX11.so.6")
    except OSError:
        return None
    signatures = {
        "XOpenDisplay": (ctypes.c_void_p, [ctypes.c_char_p]),
        "XCloseDisplay": (ctypes.c_int, [ctypes.c_void_p]),
        "XDefaultRootWindow": (ctypes.c_ulong, [ctypes.c_void_p]),
        "XInternAtom": (ctypes.c_ulong, [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int]),
        "XQueryTree": (ctypes.c_int, [ctypes.c_void_p, ctypes.c_ulong, ctypes.POINTER(ctypes.c_ulong), ctypes.POINTER(ctypes.c_ulong),
                                      ctypes.POINTER(ctypes.POINTER(ctypes.c_ulong)), ctypes.POINTER(ctypes.c_uint)]),
        "XGetClassHint": (ctypes.c_int, [ctypes.c_void_p, ctypes.c_ulong, ctypes.POINTER(ClassHint)]),
        "XGetWindowAttributes": (ctypes.c_int, [ctypes.c_void_p, ctypes.c_ulong, ctypes.POINTER(Attributes)]),
        "XGetTransientForHint": (ctypes.c_int, [ctypes.c_void_p, ctypes.c_ulong, ctypes.POINTER(ctypes.c_ulong)]),
        "XGetWindowProperty": (ctypes.c_int, [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_long, ctypes.c_long, ctypes.c_int,
                                              ctypes.c_ulong, ctypes.POINTER(ctypes.c_ulong), ctypes.POINTER(ctypes.c_int),
                                              ctypes.POINTER(ctypes.c_ulong), ctypes.POINTER(ctypes.c_ulong), ctypes.POINTER(ctypes.c_void_p)]),
        "XSendEvent": (ctypes.c_int, [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_int, ctypes.c_long, ctypes.POINTER(Event)]),
        "XSync": (ctypes.c_int, [ctypes.c_void_p, ctypes.c_int]),
        "XFlush": (ctypes.c_int, [ctypes.c_void_p]),
        "XCreateSimpleWindow": (ctypes.c_ulong, [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_int, ctypes.c_int, ctypes.c_uint, ctypes.c_uint,
                                                 ctypes.c_uint, ctypes.c_ulong, ctypes.c_ulong]),
        "XDestroyWindow": (ctypes.c_int, [ctypes.c_void_p, ctypes.c_ulong]),
        "XSetSelectionOwner": (ctypes.c_int, [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_ulong]),
        "XGetSelectionOwner": (ctypes.c_ulong, [ctypes.c_void_p, ctypes.c_ulong]),
        "XChangeProperty": (ctypes.c_int, [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_int, ctypes.c_int,
                                           ctypes.c_void_p, ctypes.c_int]),
        "XSelectInput": (ctypes.c_int, [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_long]),
        "XPending": (ctypes.c_int, [ctypes.c_void_p]),
        "XNextEvent": (ctypes.c_int, [ctypes.c_void_p, ctypes.POINTER(Event)]),
        "XConnectionNumber": (ctypes.c_int, [ctypes.c_void_p]),
        "XFree": (ctypes.c_int, [ctypes.c_void_p]),
        "XSetErrorHandler": (ctypes.c_void_p, [ErrorHandler]),
    }
    for name, (result, arguments) in signatures.items():
        function = getattr(lib, name)
        function.restype, function.argtypes = result, arguments
    return lib


class Display:
    """A connection to an X server, by default the one in ``DISPLAY``; use it in a ``with`` block."""

    def __init__(self, lib: ctypes.CDLL, name: Optional[str] = None) -> None:
        self.lib = lib
        lib.XSetErrorHandler(_ignore_errors)
        self.handle = lib.XOpenDisplay(name.encode() if name else None)
        if not self.handle:
            raise OSError(f"cannot open the X display {name or os.environ.get('DISPLAY', '')!r}")
        self.root = lib.XDefaultRootWindow(self.handle)
        self.state = lib.XInternAtom(self.handle, b"_NET_WM_STATE", 0)
        self.full = lib.XInternAtom(self.handle, b"_NET_WM_STATE_FULLSCREEN", 0)

    def __enter__(self) -> "Display":
        return self

    def __exit__(self, *exc) -> None:
        self.lib.XCloseDisplay(self.handle)

    def _text(self, pointer: Optional[int]) -> str:
        if not pointer:
            return ""
        text = ctypes.string_at(pointer).decode("utf-8", "replace")
        self.lib.XFree(pointer)
        return text

    def windows(self) -> List[Window]:
        """The root's child windows: their ID, ``WM_CLASS`` name and class, whether they are shown and managed, and the
        window they are transient for (0 for none). From then on, the connection is told of each change to one's properties."""
        root, parent = ctypes.c_ulong(), ctypes.c_ulong()
        children, count = ctypes.POINTER(ctypes.c_ulong)(), ctypes.c_uint()
        if not self.lib.XQueryTree(self.handle, self.root, ctypes.byref(root), ctypes.byref(parent), ctypes.byref(children), ctypes.byref(count)):
            return []
        ids = [children[index] for index in range(count.value)]
        if children:
            self.lib.XFree(children)
        found = []
        for window in ids:
            hint, attributes = ClassHint(), Attributes()
            self.lib.XSelectInput(self.handle, window, PROPERTY_CHANGE)
            if not self.lib.XGetClassHint(self.handle, window, ctypes.byref(hint)):
                continue
            name, kind = self._text(hint.res_name), self._text(hint.res_class)
            shown = bool(self.lib.XGetWindowAttributes(self.handle, window, ctypes.byref(attributes)))
            owner = ctypes.c_ulong()
            transient = owner.value if self.lib.XGetTransientForHint(self.handle, window, ctypes.byref(owner)) else 0
            found.append((window, name, kind, shown and attributes.map_state == IS_VIEWABLE and not attributes.override_redirect, transient))
        return found

    def fullscreen(self, window: int) -> None:
        """Ask the window manager to make ``window`` full screen (an EWMH ``_NET_WM_STATE`` request)."""
        event = Event()
        message = event.xclient
        message.type, message.window, message.format = CLIENT_MESSAGE, window, 32
        message.message_type = self.state
        message.data[0] = ADD
        message.data[1] = self.full
        message.data[3] = FROM_APPLICATION
        self.lib.XSendEvent(self.handle, self.root, 0, SUBSTRUCTURE_NOTIFY | SUBSTRUCTURE_REDIRECT, ctypes.byref(event))
        self.lib.XSync(self.handle, 0)

    def is_fullscreen(self, window: int) -> bool:
        """Whether ``window``'s ``_NET_WM_STATE``, where a window manager may record it, holds full screen."""
        kind, size = ctypes.c_ulong(), ctypes.c_int()
        count, rest = ctypes.c_ulong(), ctypes.c_ulong()
        data = ctypes.c_void_p()
        found = self.lib.XGetWindowProperty(self.handle, window, self.state, 0, 64, 0, XA_ATOM, ctypes.byref(kind), ctypes.byref(size),
                                            ctypes.byref(count), ctypes.byref(rest), ctypes.byref(data))
        if found != SUCCESS or not data.value:
            return False
        try:
            if kind.value != XA_ATOM or size.value != 32:
                return False
            atoms = ctypes.cast(data, ctypes.POINTER(ctypes.c_ulong))
            return any(atoms[index] == self.full for index in range(count.value))
        finally:
            self.lib.XFree(data)


class Selection:
    """``text`` on the clipboard, X11's ``CLIPBOARD`` selection, held by a window of its own as a program that copied
    it would hold it, until another program takes the clipboard or :meth:`close` lets it go.

    Programs that paste ask the holder for the text: :meth:`handle` answers each request waiting, in UTF-8 or, for
    ``STRING``, Latin-1, with the list of forms it offers for ``TARGETS``, and refuses any other form. Wait for
    requests on :meth:`fileno`. Raises :class:`OSError` where there is no X display or libX11, or the clipboard
    could not be taken.
    """

    def __init__(self, text: str, name: Optional[str] = None) -> None:
        lib = library()
        if lib is None:
            raise OSError("libX11 cannot be loaded")
        self.lib = lib
        self.display: Optional[Display] = Display(lib, name)
        handle = self.display.handle
        self.clipboard = lib.XInternAtom(handle, b"CLIPBOARD", 0)
        self.targets = lib.XInternAtom(handle, b"TARGETS", 0)
        utf8 = lib.XInternAtom(handle, b"UTF8_STRING", 0)
        encoded = text.encode("utf-8")
        self.forms = {lib.XInternAtom(handle, target, 0): (utf8, encoded) for target in TEXT_TARGETS}
        self.forms[XA_STRING] = (XA_STRING, text.encode("latin-1", "replace"))
        self.window = lib.XCreateSimpleWindow(handle, self.display.root, 0, 0, 1, 1, 0, 0, 0)
        lib.XSetSelectionOwner(handle, self.clipboard, self.window, CURRENT_TIME)
        if lib.XGetSelectionOwner(handle, self.clipboard) != self.window:
            self.close()
            raise OSError("another program kept the clipboard")
        lib.XFlush(handle)

    def fileno(self) -> int:
        if self.display is None:
            raise ValueError("the clipboard has been let go")
        return self.lib.XConnectionNumber(self.display.handle)

    def handle(self) -> bool:
        """Answer the requests waiting; return whether the text is still on the clipboard."""
        if self.display is None:
            return False
        handle, event = self.display.handle, Event()
        while self.lib.XPending(handle):
            self.lib.XNextEvent(handle, ctypes.byref(event))
            if event.type == SELECTION_CLEAR and event.xselectionclear.selection == self.clipboard:
                return False
            if event.type == SELECTION_REQUEST:
                self._answer(event.xselectionrequest)
        return True

    def _answer(self, request: SelectionRequest) -> None:
        handle = self.display.handle
        target, place = request.target, request.property or request.target
        if request.selection != self.clipboard:
            place = 0
        elif target == self.targets:
            offered = (ctypes.c_ulong * (len(self.forms) + 1))(self.targets, *self.forms)
            self.lib.XChangeProperty(handle, request.requestor, place, XA_ATOM, 32, REPLACE, ctypes.cast(offered, ctypes.c_void_p), len(offered))
        elif target in self.forms:
            kind, data = self.forms[target]
            self.lib.XChangeProperty(handle, request.requestor, place, kind, 8, REPLACE, data, len(data))
        else:
            place = 0
        reply = Event()
        notice = reply.xselection
        notice.type, notice.requestor, notice.selection = SELECTION_NOTIFY, request.requestor, request.selection
        notice.target, notice.property, notice.time = target, place, request.time
        self.lib.XSendEvent(handle, request.requestor, 0, 0, ctypes.byref(reply))
        self.lib.XFlush(handle)

    def close(self) -> None:
        """Let the clipboard go, if it is still held, and close the connection."""
        if self.display is None:
            return
        self.lib.XDestroyWindow(self.display.handle, self.window)
        self.display.__exit__()
        self.display = None


def matching(windows: Iterable[Window], names: Collection[str], done: Set[int]) -> List[int]:
    """The shown windows whose ``WM_CLASS`` name or class is one of ``names``, whatever its case, not yet made full
    screen, except dialogs.

    A dialog is transient for another shown window. A main window may be transient for a hidden one, such as the
    group leader Qt gives a dialog that is an app's main window.
    """
    windows = list(windows)
    wanted = {name.casefold() for name in names}
    visible = {window for window, _, _, shown, _ in windows if shown}
    return [
        window for window, name, kind, shown, transient in windows
        if shown and not wanted.isdisjoint((name.casefold(), kind.casefold())) and window not in done and transient not in visible
    ]


def left_fullscreen(windows: Iterable[Window], done: Set[int], seen: Set[int], is_fullscreen: Callable[[int], bool]) -> List[int]:
    """The shown windows in ``done`` that the window manager records as full screen no longer, after it did.

    ``seen`` keeps the windows it was found to record as full screen, and loses each one returned, which is to be
    asked again. Under a window manager that records no state, it stays empty, and no window is asked twice.
    """
    left = []
    for window, _, _, shown, _ in windows:
        if not shown or window not in done:
            continue
        if is_fullscreen(window):
            seen.add(window)
        elif window in seen:
            seen.discard(window)
            left.append(window)
    return left


def keep_fullscreen(names: Collection[str], app: int, display: Optional[str] = None,
                    missing: Callable[[List[str]], None] = lambda shown: None, patience: float = PATIENCE) -> int:
    """Make each new window called one of ``names`` full screen until the pidfd ``app`` says the app has ended, and again one
    that leaves it (see :func:`left_fullscreen`); return how many windows were. When none has shown after ``patience``
    seconds, ``missing`` is given what the windows shown then are called.
    """
    lib = library()
    if lib is None:
        return 0
    done: Set[int] = set()
    seen: Set[int] = set()
    event = Event()
    deadline: Optional[float] = time.monotonic() + patience
    try:
        with Display(lib, display) as connection:
            lib.XSelectInput(connection.handle, connection.root, SUBSTRUCTURE_NOTIFY)
            while True:
                windows = connection.windows()
                for window in matching(windows, names, done):
                    connection.fullscreen(window)
                    done.add(window)
                for window in left_fullscreen(windows, done, seen, connection.is_fullscreen):
                    connection.fullscreen(window)
                if deadline and (done or time.monotonic() > deadline):
                    if not done:
                        missing(sorted({kind or name for _, name, kind, shown, _ in windows if shown}))
                    deadline = None
                remaining = max(0.0, deadline - time.monotonic()) if deadline else None
                if not lib.XPending(connection.handle) and app in select.select(
                        [app, lib.XConnectionNumber(connection.handle)], [], [], remaining)[0]:
                    return len(done)
                while lib.XPending(connection.handle):
                    lib.XNextEvent(connection.handle, ctypes.byref(event))
    except OSError:
        return len(done)


def watch(names: Collection[str], pid: int) -> None:
    """Start a helper process that makes the windows called one of ``names`` full screen while ``pid`` runs, and writes to
    the app's log when there are none.

    The launcher calls it with its own ID just before it becomes the app, and for a browser it starts.
    """
    app = os.pidfd_open(pid)
    if os.fork():
        os.close(app)
        return

    def missing(shown: List[str]) -> None:
        print(f"  no window called {' or '.join(names)} has shown in {PATIENCE:.0f} seconds, so none is made full screen; "
              f"shown: {', '.join(shown) or 'none'}", flush=True)

    try:
        keep_fullscreen(names, app, missing=missing)
    finally:
        os._exit(0)
