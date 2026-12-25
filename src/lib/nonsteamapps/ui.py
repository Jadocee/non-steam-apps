"""Terminal output and prompts shared by the commands.

While a long command shows a progress bar (see :func:`progress`), the messages are printed above it.
"""

from __future__ import annotations

import contextlib
import errno
import os
import re
import signal
import sys
from typing import Iterator, List, Optional, TextIO

from .progress import Bar, columns, wanted

quiet = False
assume_yes = False

MEGABYTE = 1 << 20
NARROWEST, WIDEST = 40, 100
_INDENT = " " * 4
_NO_BREAK = "\u00a0"
_COMMAND = re.compile(r"\S*\bnonsteamapps(?: -{0,2}[a-z0-9][a-z0-9-]*)+")

_COLOUR = sys.stderr.isatty() and not os.environ.get("NO_COLOR")
_bar: Optional[Bar] = None


def _paint(code: str, text: str) -> str:
    return f"\033[{code}m{text}\033[0m" if _COLOUR else text


class Abort(RuntimeError):
    """A failure to report as ``error: <message>`` before exiting."""


def reason(exc: BaseException) -> str:
    """Why something failed, in words: the system's own error without its number, also where urllib wraps it, and a full disk by name. Of two
    files, as in a copy or a link, the second is the one that could not be written."""
    cause = getattr(exc, "reason", None)
    if isinstance(cause, OSError):
        return reason(cause)
    if not isinstance(exc, OSError) or not exc.strerror:
        return str(exc)
    what = "the disk is full" if exc.errno == errno.ENOSPC else f"{exc.strerror[0].lower()}{exc.strerror[1:]}"
    path = exc.filename2 or exc.filename
    return f"{path}: {what}" if path else what


def fit(message: str, stream: TextIO, taken: int = len(_INDENT), indent: str = _INDENT) -> List[str]:
    """``message`` in lines that fit the terminal ``stream`` writes to, broken between words, the first after ``taken`` columns
    and each other after ``indent``; as it is where it goes elsewhere, or starts with a space, as commands to copy do.

    A command of NonSteamApps' stays whole on one line, so that it can be copied. What follows a message's first line, such as the end
    of a log, stays as it is.
    """
    if not wanted(stream) or message.startswith(" "):
        return [message]
    import textwrap
    message, *more = message.split("\n")
    whole = _COMMAND.sub(lambda found: found.group().replace(" ", _NO_BREAK), message)
    width = min(max(columns(stream) or 80, NARROWEST), WIDEST)
    lines = textwrap.wrap(whole, width - 1, initial_indent=" " * taken, subsequent_indent=indent,
                          break_long_words=False, break_on_hyphens=False)
    return [*(line.replace(_NO_BREAK, " ") for line in ([lines[0][taken:], *lines[1:]] if lines else [message])), *more]


def _say(mark: str, message: str, colour: str = "", bright: bool = False, hang: int = 0) -> None:
    """Print ``message`` after ``mark`` above the progress bar. Where the terminal has gone, as with an SSH connection that ended,
    the work goes on without it."""
    lines = fit(message, sys.stderr, len(mark), _INDENT + " " * hang)
    if bright:
        lines = [_paint("1", line) for line in lines]
    lead = mark if not colour else mark.replace(mark.rstrip(), _paint(colour, mark.rstrip()), 1)
    with contextlib.suppress(OSError), paused():
        print(lead + "\n".join(lines), file=sys.stderr)


def log(message: str) -> None:
    if not quiet:
        _say("==> ", message, "34", bright=True)


def info(message: str, hang: int = 0) -> None:
    """Print ``message``, whose further lines, where it needs any, start ``hang`` columns further in."""
    if not quiet:
        _say(_INDENT, message, hang=hang)


def ok(message: str) -> None:
    if not quiet:
        _say(" ✓  ", message, "32")


def warn(message: str) -> None:
    _say("warning: ", message, "33")


def error(message: str) -> None:
    _say("error: ", message, "31")


def bold(text: str) -> str:
    """``text`` in bold, for standard output."""
    return f"\033[1m{text}\033[0m" if sys.stdout.isatty() and not os.environ.get("NO_COLOR") else text


def interactive() -> bool:
    """Whether a question reaches someone: there is a terminal to ask on, and ``--yes`` does not answer for them."""
    if assume_yes:
        return False
    try:
        with open("/dev/tty", encoding="utf-8"):
            return True
    except OSError:
        return False


def confirm(question: str, default: bool = False, unattended: Optional[bool] = None) -> bool:
    """Ask a yes/no question on the terminal; without one, return ``unattended``, or else ``default``.

    Enter answers ``default``, and anything but y, yes, n or no is asked about again. What was typed before the question is not
    its answer. An end of input, as by Ctrl+D or a terminal that closes, is a no.
    """
    if assume_yes:
        return True
    import termios
    try:
        with paused(), open("/dev/tty", "w", encoding="utf-8") as output, open("/dev/tty", encoding="utf-8", errors="replace") as answers:
            asked = f"{question} {'[Y/n]' if default else '[y/N]'}"
            while True:
                output.write(f"{_paint('33', '?')} " + "\n".join(fit(asked, output, 2)) + " ")
                output.flush()
                with contextlib.suppress(termios.error, OSError):
                    termios.tcflush(answers.fileno(), termios.TCIFLUSH)
                answer = answers.readline()
                reply = answer.strip().lower()
                if not answer:
                    output.write("\n")
                    return False
                if reply in ("", "y", "yes", "n", "no"):
                    return default if not reply else reply.startswith("y")
                asked = f"Please answer y for yes or n for no. {'[Y/n]' if default else '[y/N]'}"
    except OSError:
        return default if unattended is None else unattended


@contextlib.contextmanager
def put_off(number: int) -> Iterator[None]:
    """Let the signal ``number`` end nothing while the block runs: a terminal that closes, as when an SSH connection ends, never does, and
    Ctrl+C stops the program once the block has ended."""
    came: List[int] = []
    before = signal.signal(number, lambda found, frame: came.append(found))
    try:
        yield
    finally:
        signal.signal(number, before)
        if signal.SIGINT in came:
            signal.raise_signal(signal.SIGINT)


@contextlib.contextmanager
def progress(total: int) -> Iterator[None]:
    """Show a progress bar of ``total`` steps beneath the messages while the block runs, when stderr is a terminal.

    :func:`step` starts each step and :func:`advance` says how far it has got. Without a bar, as when the output
    goes to a file or ``quiet`` is set, they do nothing, and the output is what it would be without them.
    """
    global _bar
    if quiet or _bar is not None or not wanted(sys.stderr):
        yield
        return
    _bar = Bar(sys.stderr, total, colour=_COLOUR)
    try:
        yield
    finally:
        _bar.clear()
        _bar = None


def progressing() -> bool:
    """Whether a progress bar is shown, so that a program's own progress can go to it instead of the terminal."""
    return _bar is not None


def step(label: str) -> None:
    """Start the next step of the progress bar, called ``label``."""
    if _bar is not None:
        _bar.step(label)


def advance(fraction: float, detail: str = "") -> None:
    """Say how far the progress bar's step under way has got, from 0 to 1, and what it is doing."""
    if _bar is not None:
        _bar.update(fraction, detail)


def downloaded(received: int, size: int) -> None:
    """Show a download's progress on the progress bar: ``received`` bytes of ``size``, which is 0 when unknown.

    Under 10 MB, the megabytes have one decimal place.
    """
    if _bar is not None:
        places = 0 if max(received, size) >= 10 * MEGABYTE else 1
        got = f"{received / MEGABYTE:.{places}f}"
        _bar.update(received / size if size else 0.0, f"{got} of {size / MEGABYTE:.{places}f} MB" if size else f"{got} MB")


def skip(count: int) -> None:
    """Leave ``count`` of the progress bar's steps still to come out."""
    if _bar is not None:
        _bar.skip(count)


@contextlib.contextmanager
def paused() -> Iterator[None]:
    """Keep the progress bar off the terminal while the block uses it, such as a program asking for a password."""
    bar = _bar
    if bar is None:
        yield
        return
    bar.hide()
    try:
        yield
    finally:
        bar.show()
